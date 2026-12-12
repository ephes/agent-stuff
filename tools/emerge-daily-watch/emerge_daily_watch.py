"""emerge-daily-watch: notice a red scheduled emerge pipeline before anyone tells us.

Runs from launchd on the Studio after the nightly scheduled pipeline (03:13 UTC,
about 40 minutes). Reads the newest scheduled pipeline through glab, collects the
failing tests of its ``frontend*`` jobs from the job logs, compares them with the
previous scheduled pipelines (new or recurring; crash, timeout, error or
assertion) and keeps one standing work item (``emerge-daily-run``) current:

- frontend jobs failed, or did not all finish: stage ``blocked``, owner
  ``claude`` (the coordinator starts a fix session; commit and push only after
  the owner's yes),
- otherwise: stage ``installed``, owner ``emerge-daily-watch``.

Every outcome also gets one ``work note`` (with a revision key) and a Markdown
report under the state directory: once when the pipeline is first judged, again
when a frontend job changes state later. No LLM, no repository writes.
Backend jobs are only counted: frontend work never changes the backend.

Python 3 stdlib only. See README.md.
"""

from __future__ import annotations

import argparse
import datetime as dt
import fcntl
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable
from zoneinfo import ZoneInfo

PROJECT = "it/dd/dev/apps/python/emerge/emerge"
API_PROJECT = "projects/" + urllib.parse.quote(PROJECT, safe="")
GITLAB_HOST = "git.coreso.eu"
PROXY = "socks5://127.0.0.1:21443"
ITEM = "emerge-daily-run"
AGENT = "emerge-daily-watch"
HISTORY = 7  # earlier scheduled pipelines compared against
STUDIO = ZoneInfo("Europe/Berlin")
SCHEDULE_UTC = dt.time(3, 13)
FINAL_HOUR = 7  # Studio local time
REQUIRED_JOBS = {"frontend-daily-full-test", "frontend-random-order-test"}
# "manual": the pipeline waits on a manual job; its frontend jobs are judged as they are.
FINISHED = {"success", "failed", "canceled", "skipped", "manual"}
GITLAB_STATUSES = FINISHED | {
    "canceling", "created", "pending", "preparing", "running", "scheduled",
    "waiting_for_callback", "waiting_for_resource",
}
CACHE_VERSION = 3  # bump when parse_trace changes, so cached results are read again
SUMMARY = (
    "Der nächtliche Testlauf von emerge wird jeden Morgen automatisch geprüft. "
    "Schlagen Frontend-Tests fehl, startet der Koordinator eine Fix-Session; "
    "Commit und Push nur nach Jochens Ja. Nutzen: Fehler fallen auf, bevor jemand sie meldet."
)

ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]|\x1b\][^\x07]*\x07")
FAILED_LINE = re.compile(r"^(FAILED|ERROR) (tests/.*)$")
TOTALS = re.compile(
    r"^=*\s*\d+ (?:failed|passed|errors?|skipped|deselected|xfailed|xpassed|warnings?)\b.*\bin [\d.]+s\b")


class ReadError(Exception):
    pass


@dataclass
class Failure:
    test: str
    reason: str
    jobs: list[str] = field(default_factory=list)
    kind: str = "assertion"  # crash | timeout | error | assertion
    seen_before: int = 0  # earlier pipelines in which the test also failed


@dataclass
class Deps:
    glab: Callable[[str], str]
    work: Callable[[list[str]], tuple[int, str, str]]
    now: Callable[[], dt.datetime]
    state_dir: Path


# --- reading ----------------------------------------------------------------


def _glab(path: str) -> str:
    env = dict(os.environ, GITLAB_HOST=GITLAB_HOST, HTTPS_PROXY=PROXY, NO_COLOR="1")
    try:
        proc = subprocess.run(["glab", "api", path], capture_output=True, text=True,
                              timeout=120, env=env, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ReadError(f"glab api {path}: {exc}") from exc
    if proc.returncode != 0:
        raise ReadError(f"glab api {path}: exit {proc.returncode}: {proc.stderr.strip()[:300]}")
    return proc.stdout


def _work(args: list[str]) -> tuple[int, str, str]:
    try:
        proc = subprocess.run(["work", args[0], "--agent", AGENT, *args[1:]],
                              capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 1, "", str(exc)
    return proc.returncode, proc.stdout, proc.stderr.strip()


def _json(deps: Deps, path: str):
    raw = deps.glab(path)
    try:
        return json.loads(raw)
    except ValueError as exc:
        raise ReadError(f"{path}: not JSON: {raw[:200]!r}") from exc


def _write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w") as fh:
            fh.write(text)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _read_json(path: Path):
    """The JSON in ``path``, or None when it is missing or unreadable."""
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


def parse_trace(text: str) -> tuple[list[Failure], str]:
    """The failing tests of one pytest job log and its totals line."""
    failures: dict[str, Failure] = {}
    totals = ""
    crashed = "Fatal Python error" in text
    for raw in text.splitlines():
        line = ANSI.sub("", raw).rstrip()
        m = FAILED_LINE.match(line)
        if m:
            word = m.group(1)
            test, reason = split_node_id(m.group(2))
            if test not in failures:
                failures[test] = Failure(test, reason[:200], kind=_kind(word, reason, crashed))
            continue
        if TOTALS.match(line):
            totals = line.strip("= ").strip()
    return list(failures.values()), totals


def split_node_id(rest: str) -> tuple[str, str]:
    """``node id - reason`` split at the first " - " outside parameter brackets.

    Parameters may hold spaces, nested brackets and " - "; a file name may hold
    spaces too, so only the bracket depth decides.
    """
    depth = 0
    for i, ch in enumerate(rest):
        if ch == "[":
            depth += 1
        elif ch == "]" and depth:
            depth -= 1
        elif depth == 0 and rest.startswith(" - ", i):
            return rest[:i], rest[i + 3:].strip()
    return rest, ""


def _kind(word: str, reason: str, crashed: bool) -> str:
    if "crashed while running" in reason or (crashed and "worker" in reason):
        return "crash"
    if "Timeout" in reason or "timed out" in reason:
        return "timeout"
    if word == "ERROR":
        return "error"
    return "assertion"


def _cached(data) -> tuple[list[Failure], str] | None:
    """A cache entry of this parser version with sound types, else None."""
    if not isinstance(data, dict) or data.get("v") != CACHE_VERSION:
        return None
    failures, totals = data.get("failures"), data.get("totals")
    if not isinstance(failures, list) or not isinstance(totals, str):
        return None
    out = []
    for f in failures:
        if not (isinstance(f, dict) and isinstance(f.get("test"), str) and isinstance(f.get("reason"), str)
                and isinstance(f.get("kind"), str)):
            return None
        out.append(Failure(f["test"], f["reason"], kind=f["kind"]))
    return out, totals


def _job_failures(deps: Deps, job: dict) -> tuple[list[Failure], str]:
    cache = deps.state_dir / "jobs" / f"{job['id']}.json"
    hit = _cached(_read_json(cache))
    if hit is not None:
        return hit
    failures, totals = parse_trace(deps.glab(f"{API_PROJECT}/jobs/{job['id']}/trace"))
    _write_atomic(cache, json.dumps({
        "v": CACHE_VERSION, "totals": totals,
        "failures": [{"test": f.test, "reason": f.reason, "kind": f.kind} for f in failures]}))
    return failures, totals


def _check_text(value, context: str) -> None:
    if not isinstance(value, str) or not value.strip() or "\0" in value:
        raise ReadError(f"{context}: expected nonempty text without NUL")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise ReadError(f"{context}: invalid Unicode") from exc


def _check_entry(entry, context: str, *text_fields: str) -> None:
    if not isinstance(entry, dict):
        raise ReadError(f"{context}: expected an object")
    if type(entry.get("id")) is not int or not 0 < entry["id"] < 2**63:
        raise ReadError(f"{context}: expected a positive 64-bit integer id")
    for field in text_fields:
        value = entry.get(field)
        _check_text(value, f"{context}.{field}")
        if field == "status" and value not in GITLAB_STATUSES:
            raise ReadError(f"{context}: unknown GitLab status")


def _jobs(deps: Deps, pipeline_id: int) -> list[dict]:
    page_size = 100
    max_pages = 50
    base = f"{API_PROJECT}/pipelines/{pipeline_id}/jobs?per_page={page_size}"
    path = base
    page_number = 1
    jobs = []
    seen = set()
    while True:
        page = _json(deps, path)
        if not isinstance(page, list):
            raise ReadError(f"{path}: expected a list of jobs")
        for index, job in enumerate(page):
            _check_entry(job, f"{path}: job[{index}]", "name", "status")
        new = [job for job in page if job["id"] not in seen]
        if len(page) >= page_size and not new:
            raise ReadError(f"{path}: page repeats earlier jobs")
        seen.update(job["id"] for job in new)
        jobs.extend(new)
        if len(page) < page_size:
            return jobs
        if page_number >= max_pages:
            raise ReadError(f"{path}: {max_pages} full pages of jobs, stopped reading")
        page_number += 1
        path = f"{base}&page={page_number}"


def _frontend(job: dict) -> bool:
    return job.get("name", "").startswith("frontend")


# --- one run ------------------------------------------------------------------


@dataclass
class Outcome:
    pipeline: dict
    failures: list[Failure]
    frontend_jobs: list[tuple[str, str]]  # failed frontend jobs: (name, totals)
    unparsed_jobs: list[str]
    unfinished_jobs: list[str]  # frontend jobs that neither passed nor failed: "name (status)"
    backend_failed: list[str]
    history_read: int = 0
    history_unreadable: int = 0

    @property
    def red(self) -> bool:
        return bool(self.frontend_jobs)

    @property
    def incomplete(self) -> bool:
        return bool(self.unfinished_jobs)


def frontend_signature(jobs: list[dict]) -> list[str]:
    """The frontend jobs and their states; a change means the outcome may have changed."""
    return sorted(f"{j.get('id')}:{j.get('status')}" for j in jobs if _frontend(j))


def examine(deps: Deps, pipelines: list[dict], jobs: list[dict]) -> Outcome:
    latest = pipelines[0]
    merged: dict[str, Failure] = {}
    fe_jobs, unparsed, unfinished, be = [], [], [], []
    for job in jobs:
        name, status = job.get("name", "?"), job.get("status")
        if not _frontend(job):
            if status == "failed":
                be.append(name)
            continue
        if status == "success":
            continue
        if status != "failed":
            unfinished.append(f"{name} ({status})")
            continue
        failures, totals = _job_failures(deps, job)
        fe_jobs.append((name, totals))
        if not failures:
            unparsed.append(name)
        for f in failures:
            merged.setdefault(f.test, Failure(f.test, f.reason, kind=f.kind)).jobs.append(name)
    out = Outcome(latest, list(merged.values()), fe_jobs, unparsed, unfinished, be)
    for index, earlier in enumerate(pipelines[1:HISTORY + 1], start=1):
        try:
            _check_entry(earlier, f"pipeline[{index}]", "status")
            seen: set[str] = set()
            for job in _jobs(deps, earlier["id"]):
                if _frontend(job) and job.get("status") == "failed":
                    seen.update(f.test for f in _job_failures(deps, job)[0])
        except ReadError as exc:
            print(f"history: pipeline[{index}] unreadable: {exc}", file=sys.stderr)
            out.history_unreadable += 1
            continue
        out.history_read += 1
        for test in seen & merged.keys():
            merged[test].seen_before += 1
    return out


def report_markdown(out: Outcome) -> str:
    p = out.pipeline
    lines = [f"# Daily-Run {p['id']} ({p['created_at'][:10]}, {p['status']}, {p['sha'][:9]})", "",
             p.get("web_url", ""), ""]
    if not out.red and not out.incomplete:
        lines.append("Keine Frontend-Jobs fehlgeschlagen.")
    for name, totals in out.frontend_jobs:
        lines.append(f"- Job `{name}`: {totals or 'keine pytest-Zusammenfassung gefunden'}")
    if out.unparsed_jobs:
        lines.append(f"- Ohne erkannte Testfehler (Log selbst lesen): {', '.join(out.unparsed_jobs)}")
    if out.unfinished_jobs:
        lines.append(f"- Nicht durchgelaufen: {', '.join(out.unfinished_jobs)}")
    if out.failures:
        compared = f"Vergleich mit {out.history_read} früheren Läufen"
        if out.history_unreadable:
            compared += f"; {out.history_unreadable} nicht lesbar, Vergleich unvollständig"
        lines += ["", f"## Fehlgeschlagene Tests ({compared})", ""]
        rank = {"crash": 0, "timeout": 1, "error": 2, "assertion": 3}
        for f in sorted(out.failures, key=lambda f: (f.seen_before > 0, rank.get(f.kind, 9), f.test)):
            when = f"auch in {f.seen_before} früheren" if f.seen_before else "neu"
            lines.append(f"- `{f.test}` [{f.kind}, {when}; {', '.join(f.jobs)}]")
            if f.reason:
                lines.append(f"  - {f.reason}")
    if out.backend_failed:
        lines += ["", f"Backend-Jobs rot (nur zur Info): {', '.join(out.backend_failed)}"]
    if p["status"] not in FINISHED:
        lines += ["", "Die Pipeline lief beim Prüfen noch (Backend bis etwa 06:30); "
                      "die Backend-Angaben sind vorläufig."]
    return "\n".join(lines) + "\n"


def headline(out: Outcome) -> str:
    p = out.pipeline
    head = f"Daily-Run {p['id']} ({p['created_at'][:10]}): "
    if not out.red and not out.incomplete:
        be = f"; Backend rot: {', '.join(out.backend_failed)}" if out.backend_failed else ""
        if p["status"] not in FINISHED:
            be += " (Backend lief noch)"
        return head + "Frontend grün" + be
    parts = []
    if out.red:
        new = sum(1 for f in out.failures if not f.seen_before)
        crash = sum(1 for f in out.failures if f.kind == "crash")
        parts += [f"{len(out.failures)} Frontend-Testfehler", f"neu {new}",
                  f"wiederkehrend {len(out.failures) - new}"]
        if crash:
            parts.append(f"Absturz {crash}")
        if out.unparsed_jobs:
            parts.append(f"{len(out.unparsed_jobs)} Job(s) ohne erkannte Tests")
        if out.history_unreadable:
            parts.append("Historie unvollständig")
    if out.incomplete:
        parts.append("Frontend nicht durchgelaufen: " + ", ".join(out.unfinished_jobs))
    return head + ", ".join(parts)


def item_fields(out: Outcome, report: Path) -> list[str]:
    p = out.pipeline
    evidence = ["--evidence", f"Pipeline={p['web_url']}"] if p.get("web_url") else []
    if out.red or out.incomplete:
        action = ("Fix-Session starten (Repro, Fix im Frontend, Review; Commit/Push nur nach Jochens Ja)"
                  if out.red else "Prüfen, warum der Frontend-Lauf nicht durchlief")
        return ["--stage", "blocked", "--owner", "claude", "--blocked-reason", headline(out),
                "--next-action", f"{action}. Bericht: {report}", *evidence]
    return ["--stage", "installed", "--owner", AGENT, "--blocked-reason", "",
            "--next-action", "Nichts zu tun; nächster Lauf morgen früh", *evidence]


def _upsert(deps: Deps, fields: list[str]) -> str | None:
    """None on success, else the error."""
    code, _, err = deps.work(["upsert", ITEM, "--title", "emerge: nächtlicher Testlauf",
                              "--summary", SUMMARY, "--project", "emerge",
                              "--repo-url", f"https://{GITLAB_HOST}/{PROJECT}",
                              *fields, "--checked-at", "now"])
    return None if code == 0 else f"item upsert failed (exit {code}: {err[:200]})"


def _note(deps: Deps, text: str, link: str = "") -> str | None:
    code, _, err = deps.work(["note", ITEM, text] + (["--link", link] if link else []))
    return None if code == 0 else f"note failed (exit {code}: {err[:200]})"


def _record(state: Path, pipeline_id: int) -> Path:
    return state / "handled" / f"{pipeline_id}.json"


def _note_exists(deps: Deps, text: str) -> bool | None:
    """Whether the item already has a note with exactly ``text``; None when unknown."""
    code, out, warn = deps.work(["notes", ITEM, "--json"])
    if code != 0:
        return None
    try:
        data = json.loads(out)
        notes = data["notes"]
        if not isinstance(notes, list):
            return None
        if any(isinstance(n, dict) and n.get("text") == text for n in notes):
            return True  # a match proves delivery, complete listing or not
        # Only an explicitly complete listing of readable notes proves absence.
        count = data.get("count")
        # The CLI also reports an incomplete read on stderr ("showing N of M").
        complete = (not warn and data.get("truncated") is False and "next_cursor" in data
                    and data["next_cursor"] is None
                    and type(count) is int and count == len(notes)
                    and all(isinstance(n, dict) and isinstance(n.get("text"), str) for n in notes))
        return False if complete else None
    except (ValueError, KeyError, TypeError, AttributeError):
        return None


def _pipeline_url(pipeline_id: int) -> str:
    return f"https://{GITLAB_HOST}/{PROJECT}/-/pipelines/{pipeline_id}"


def publish(deps: Deps, rec_path: Path, rec: dict, *, upsert: bool = True) -> str | None:
    """Write the item, then the note, the note at most once per outcome revision.

    The record is saved around each step, so a rerun repeats only what did not
    finish: an upsert again (it is idempotent), a note only after the ledger
    shows that an earlier attempt did not land. ``upsert=False`` only
    completes the note (an older pipeline must not overwrite the item).
    """
    state = deps.state_dir
    active = state / "alert-active"
    if upsert and not rec.get("upserted"):
        # This write may land and still fail here. The old alert is then gone
        # from the item, so it no longer counts as reported.
        if active.exists() and active.read_text().startswith("Nachtlauf"):
            _write_atomic(active, "Nachtlauf: ausstehend")
        if err := _upsert(deps, rec["fields"]):
            return err
        rec["upserted"] = True
        _write_atomic(rec_path, json.dumps(rec))
        active.unlink(missing_ok=True)
    if rec.get("upserted") and not rec.get("noted"):
        if rec.get("note_attempted"):
            landed = _note_exists(deps, rec["line"])
            if landed is None:
                return "note state unknown (work notes failed); retry later"
        else:
            landed = False
        if not landed:
            rec["note_attempted"] = True
            _write_atomic(rec_path, json.dumps(rec))
            if err := _note(deps, rec["line"], rec.get("link", "")):
                return err
        rec["noted"] = True
        _write_atomic(rec_path, json.dumps(rec))
    return None


def _complete_older_notes(deps: Deps, latest_id: int | None) -> None:
    for path in sorted((deps.state_dir / "handled").glob("*.json")):
        if path.stem == str(latest_id):
            continue
        rec = _read_json(path)
        if isinstance(rec, dict) and rec.get("upserted") and not rec.get("noted") and rec.get("line"):
            err = publish(deps, path, rec, upsert=False)
            print(f"older pipeline {path.stem}: {err or 'note completed'}")


class DayChanged(Exception):
    """The evidence belongs to a day that ended while it was being read."""


def _decision_time(deps: Deps, day: dt.date) -> dt.datetime:
    now = deps.now().astimezone(STUDIO)
    if now.date() != day:
        raise DayChanged
    return now


def _missing(deps: Deps, day: dt.date, reason: str, dry_run: bool,
             pipeline_id: int | None = None) -> int:
    print(reason)
    if not dry_run:
        _complete_older_notes(deps, pipeline_id)
    now = _decision_time(deps, day)
    if now.hour < FINAL_HOUR or dry_run:
        return 0
    active = deps.state_dir / "alert-active"
    if active.exists() and active.read_text() == reason:
        return 0
    # Keep an uncertain write recoverable and retry it until acknowledged.
    _write_atomic(active, "Nachtlauf: ausstehend")
    err = _upsert(deps, ["--stage", "blocked", "--owner", "claude",
                         "--blocked-reason", reason, "--next-action",
                         "GitLab-Zeitplan und Frontend-Testjobs prüfen, dann den Wächter erneut starten"])
    if err:
        print(err, file=sys.stderr)
        return 1
    _write_atomic(active, reason)
    return 0


def run(deps: Deps, dry_run: bool = False) -> int:
    state = deps.state_dir
    state.mkdir(parents=True, exist_ok=True)
    now = deps.now().astimezone(STUDIO)
    scheduled = dt.datetime.combine(now.date(), SCHEDULE_UTC, dt.timezone.utc)
    if now < scheduled:
        print(f"{now:%FT%T} waiting for today's scheduled pipeline")
        return 0
    missing_run = f"Nachtlauf vom {scheduled:%F} ({scheduled:%H:%M} UTC) fehlt"
    try:
        pipelines = _json(deps, f"{API_PROJECT}/pipelines?source=schedule&per_page={HISTORY + 1}")
        # A late run can be created while GitLab is answering the request.
        now = _decision_time(deps, scheduled.date())
        if not isinstance(pipelines, list):
            raise ReadError("expected a list of scheduled pipelines")
        if not pipelines:
            return _missing(deps, scheduled.date(), missing_run, dry_run)
        latest = pipelines[0]
        _check_entry(latest, "latest pipeline", "status", "created_at", "sha")
        try:
            created = dt.datetime.fromisoformat(latest["created_at"].replace("Z", "+00:00"))
            if created.tzinfo is None:
                raise ValueError
            created = created.astimezone(dt.timezone.utc)
        except (ValueError, OverflowError) as exc:
            raise ReadError("latest pipeline: invalid created_at timestamp") from exc
        if not scheduled <= created <= now:
            return _missing(deps, scheduled.date(), missing_run, dry_run)
        latest["created_at"] = created.isoformat()
        latest["web_url"] = _pipeline_url(latest["id"])
        jobs = _jobs(deps, latest["id"])
        rec_path = _record(state, latest["id"])
        rec = None if dry_run else _read_json(rec_path)
        handled = isinstance(rec, dict) and bool(rec.get("fields")) and bool(rec.get("line"))
        missing = REQUIRED_JOBS.difference(j["name"] for j in jobs)
        if missing:
            reason = f"Nachtlauf vom {scheduled:%F}, Pipeline {latest['id']}: Fehlende Jobs: " + ", ".join(sorted(missing))
            return _missing(deps, scheduled.date(), reason, dry_run, latest["id"])
        if not dry_run:
            _complete_older_notes(deps, latest["id"])
        ready = all(j["status"] in FINISHED for j in jobs if _frontend(j))
        signature = frontend_signature(jobs)
        # A record without a signature, or one whose frontend jobs changed
        # state since (a manual job started later, a retry), is stale.
        current = handled and rec.get("fe_sig") == signature
        active = state / "alert-active"
        now = _decision_time(deps, scheduled.date())
        if handled and active.exists() and (current or (not ready and not active.read_text().startswith("Nachtlauf"))):
            # An unreadable alert overwrote this pipeline's outcome: restore it
            # while it is still the best known one (also while a retry runs).
            rec["upserted"] = False
            if err := publish(deps, rec_path, rec):
                print(f"{now:%FT%T} restoring {rec['line']}: {err}")
                return 1
            print(f"{now:%FT%T} restored {rec['line']}")
        if not ready:
            print(f"{now:%FT%T} pipeline {latest['id']} {latest['status']}, "
                  "frontend jobs not finished; later run")
            return 0
        if current:
            err = publish(deps, rec_path, rec)  # completes what did not finish
            print(f"{now:%FT%T} pipeline {latest['id']} handled; {err or 'nothing to do'}")
            return 1 if err else 0
        out = examine(deps, pipelines, jobs)
        now = _decision_time(deps, scheduled.date())
    except DayChanged:
        print("The scheduled day ended during the check; waiting for the next scheduled run")
        return 0
    except ReadError as exc:
        now = deps.now().astimezone(STUDIO)
        print(f"{now:%FT%T} read failed: {exc}", file=sys.stderr)
        if now.date() != scheduled.date():
            return 0  # An error from yesterday cannot block today's run.
        marker = state / f"unreadable-{now:%F}"
        if now.hour >= FINAL_HOUR and not marker.exists() and not dry_run:
            # Before the upsert: should it land but the run stop or time out,
            # a later readable run still restores the outcome.
            active = state / "alert-active"
            # A read error cannot resolve an earlier missing-run/job alert.
            if not active.exists() or not active.read_text().startswith("Nachtlauf"):
                _write_atomic(active, "unreadable")
            else:
                _write_atomic(active, "Nachtlauf: ausstehend")
            err = _upsert(deps, ["--stage", "blocked", "--owner", "claude",
                                 "--blocked-reason",
                                 f"Pipeline nicht lesbar ({now:%F %H:%M}): {str(exc)[:200]}",
                                 "--next-action", "Proxy :21443 und glab-Login auf studio prüfen, "
                                 "dann emerge-daily-watch run von Hand starten"])
            if err is None:
                marker.write_text(str(exc))
            print(err or "unreadable alert written")
        return 1

    text = report_markdown(out)
    p = out.pipeline
    report = state / "reports" / f"{p['id']}.md"
    if dry_run:
        print(text)
        return 0
    _write_atomic(report, text)
    # The item state is what the coordinator acts on; notes are only its
    # history. A stale outcome's unsent note never holds up the current
    # outcome: replacing its record below drops it.
    dropped = rec["line"] if handled and not rec.get("noted") else None
    revision = rec.get("rev", 1) + 1 if handled else 1
    line = ("Aktualisiert: " if handled else "") + headline(out)
    # The revision key makes every note text unique, so a retry can tell
    # this note from an earlier one with the same headline.
    rec = {"fields": item_fields(out, report),
           "line": f"{line}. Bericht: {report} [emerge-daily-watch {p['id']}.{revision}]",
           "link": p.get("web_url", ""), "fe_sig": signature, "rev": revision,
           "upserted": False, "noted": False}
    _write_atomic(rec_path, json.dumps(rec))
    if dropped:
        print(f"{now:%FT%T} dropped the unsent note of a stale outcome: {dropped}")
    err = publish(deps, rec_path, rec)
    print(f"{now:%FT%T} {line}; {err or 'item updated'}")
    return 1 if err else 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="emerge-daily-watch", description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="check the newest scheduled pipeline")
    r.add_argument("--dry-run", action="store_true",
                   help="print the report; no work item, the pipeline stays unhandled")
    ap.add_argument("--state-dir", default=os.environ.get(
        "EMERGE_DAILY_WATCH_STATE", str(Path.home() / ".local/state/emerge-daily-watch")))
    a = ap.parse_args(argv)
    state = Path(a.state_dir)
    state.mkdir(parents=True, exist_ok=True)
    with open(state / "run.lock", "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            print("another run holds the lock", file=sys.stderr)
            return 1
        deps = Deps(_glab, _work, lambda: dt.datetime.now(STUDIO), state)
        return run(deps, dry_run=a.dry_run)
