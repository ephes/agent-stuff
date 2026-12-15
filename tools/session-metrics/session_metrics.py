"""Weekly key figures of the agent sessions on this host (ops-meta reviews/session-patterns-20261215.md,
proposal 10): the numbers that report was built on, computed the same way every week, so the next
review takes minutes and shows whether the changes of 2026-12-15 work.

Read-only and local: the shared review ledger, agent-run's attempt folders (attempt.json, result.json,
brief.md, logs/problems.jsonl) and heavy-slot's admission log. It reads no transcript store. The output
is counts and ratios only (no brief or report text, no command lines), written as JSON to
``--out-dir`` (``<day>.json`` and ``latest.json``), from where Daybook Sessions ships it to the
agent-sessions bucket next to the transcripts.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import socket
import statistics
import sys
import tempfile
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

HOME = Path.home()
DEFAULTS = {
    "ledger": HOME / ".cache/review-loop/ledger",
    "agent_run": HOME / ".local/state/agent-run",
    "heavy_slot": HOME / ".cache/heavy-slot/log",
    "out": HOME / ".local/state/session-metrics",
}
MAX_FILE = 8 << 20  # bytes read from one file at most; a larger file is skipped and counted

# Harness problem classes, first match wins (the table "Wiederkehrende Harness-Probleme" of the report).
PROBLEM_CLASSES = (
    ("uv_tool_dir", r"uv[- ]tool|UV_TOOL|uvx|\bprek\b"),
    ("claude_login", r"login|logged in|anmeld|\b401\b|setup-token|oauth"),
    ("sandbox_ps_nice", r"\bps\b|\bnice\b|setpriority"),
    ("relay_reviewer_bash", r"(relay|reviewer).*(bash|pytest)|(bash|pytest).*(relay|reviewer)"),
    ("check_push_remote", r"check-push-remote"),
    ("review_loop_traps", r"--run-dir|--baseline-ref|slots? (are )?(busy|belegt)|exit 3"),
    ("review_invalid", r"INVALID|outside the (review )?copy|au(ß|ss)erhalb der (review-)?kopie"),
    ("inventory_clone", r"inventory|inventar"),
    ("python_315", r"3\.15"),
    ("bash_time_limit", r"10[- ]?min|zeitlimit|time limit|timed out"),
    ("auto_mode_refused", r"auto[- ]?mod|classifier|klassifiz|sicherheitspr|permission"),
    ("sandbox_other", r"sandbox"),
)
STALE_REVIEW_RULE = re.compile(r"(?<!nicht )bis sauber(?! dauert)|(?<!not )until (the last round is )?clean"
                               r"|nach zwei runden parken", re.I)
# When the round gate of codex-review-loop and pi-review-loop went live (agent-stuff 478db68, pushed
# 2026-12-15 16:48 +01:00; the hosts run the tools from their ~/projects checkout). Slices are split by
# their first round: before it, or at and after it.
ROUND_GATE_SINCE = "2026-12-15T15:48:35Z"
# Reasons the gate takes without a finding (claude_review_loop/ledger.py, PROCEDURAL_REASONS).
PROCEDURAL_REASONS = ("rebase delta", "red gate repair", "pre-action check")
# Line numbers after a finding's path, as the gate ignores them (ledger.py, _PATH_LINES).
PATH_LINES = re.compile(r":\d+(?:-\d+)?(?:,\s*:?\d+(?:-\d+)?)*$")
HAND_BLOCK = re.compile(r"^Arbeitsweise:\s*$", re.M)
BRIEF_KIND = re.compile(r"^brief-kind:([^\n]*)$", re.M)  # one line, never the next
KNOWN_KINDS = ("report", "code", "deploy")
# Where agent-run's own additions to a brief begin (tools/agent-run/agent_run/launch.py): only the
# coordinator's text before them is judged, the runner's overrides quote old rules on purpose.
RUNNER_PARTS = re.compile(r"^(# Codex rules|## Closing \(runner|## Arbeitsweise \(Runner|## Deploy \(Runner"
                          r"|Runner note:|Previous attempt \(runner\)|Clock: this attempt)", re.M)


def coordinator_part(brief: str) -> str:
    m = RUNNER_PARTS.search(brief)
    return brief[:m.start()] if m else brief


def inside(path: Path, root: Path) -> bool:
    """True when ``path`` resolves below ``root`` (no symlinked folder or file leads elsewhere)."""
    try:
        return os.path.realpath(path).startswith(os.path.realpath(root) + os.sep)
    except OSError:
        return False


def count(value) -> int:
    """A count from a ledger field: a non-negative integer, else 0 (a damaged row costs its field)."""
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0


def file_of(finding: dict) -> str | None:
    """A finding's path without the line numbers some rounds add to it."""
    path = finding.get("path")
    return PATH_LINES.sub("", path.strip()) if isinstance(path, str) else None


def read_text(path: Path, skipped: Counter, root: Path | None = None) -> str | None:
    try:
        if not path.exists():
            return None
        if path.is_symlink() or (root is not None and not inside(path, root)):
            skipped["symlink"] += 1
            return None
        if not path.is_file():
            return None
        if path.stat().st_size > MAX_FILE:
            skipped["too_large"] += 1
            return None
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        skipped["unreadable"] += 1
        return None


def json_lines(text: str):
    for line in text.splitlines():
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if isinstance(record, dict):
            yield record


def instant(value) -> float | None:
    """Seconds since the epoch from a number or an ISO time stamp, None when unreadable."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    if not isinstance(value, str):
        return None
    text = value.strip().replace("Z", "+00:00")
    text = re.sub(r"([+-]\d\d)(\d\d)$", r"\1:\2", text)  # heavy-slot writes +0100
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.timestamp()


def median(values):
    return round(statistics.median(values), 2) if values else None


def share(part, whole):
    return round(part / whole, 3) if whole else None


def reviews(ledger: Path, since: float, skipped: Counter) -> dict:
    """Per reviewer model of a slice's first round (every figure about the same slices: the ones that
    model opened, with all their rounds): slices whose first round lies in the window, their rounds,
    Critical plus Warning per round index, first rounds without either, rounds beyond the third,
    slices that ended with a Critical or Warning, the share of round-4+ findings on files already
    flagged before, and how many of those rounds another model reviewed."""
    by_model = defaultdict(lambda: {"slices": 0, "rounds": 0, "cw_by_round": defaultdict(list),
                                    "r1_clean": 0, "rounds_after_3": 0, "ended_with_cw": 0,
                                    "late_findings": 0, "late_on_flagged_files": 0, "other_model": 0,
                                    "verdicts": Counter(),
                                    "gate": {side: Counter() for side in ("before", "after")}})
    gate_since = instant(ROUND_GATE_SINCE)
    if not ledger.is_dir():
        return {}
    for path in sorted(ledger.glob("*.jsonl")):
        text = read_text(path, skipped, ledger)
        if text is None:
            continue
        records = list(json_lines(text))
        # Round lines carry no `kind`; `"kind": "verdicts"` lines judge findings of a round.
        rounds = [r for r in records if "kind" not in r and instant(r.get("at")) is not None]
        rounds.sort(key=lambda r: instant(r["at"]))
        if not rounds or instant(rounds[0]["at"]) < since:
            continue
        first = str(rounds[0].get("model") or "unknown")
        m = by_model[first]
        m["slices"] += 1
        flagged = set()
        for index, r in enumerate(rounds, 1):
            m["rounds"] += 1
            m["other_model"] += str(r.get("model") or "unknown") != first
            counts = r.get("counts") if isinstance(r.get("counts"), dict) else {}
            cw = sum(count(counts.get(k)) for k in ("Critical", "Warning"))
            m["cw_by_round"][min(index, 6)].append(cw)
            if index == 1 and cw == 0:
                m["r1_clean"] += 1
            if index > 3:
                m["rounds_after_3"] += 1
            for f in r.get("findings") or []:
                if not isinstance(f, dict) or f.get("severity") not in ("Critical", "Warning"):
                    continue
                if index > 3:
                    m["late_findings"] += 1
                    m["late_on_flagged_files"] += file_of(f) in flagged
            flagged.update(file_of(f) for f in r.get("findings") or [] if isinstance(f, dict))
        judged = {}  # (round, finding) -> the verdict of the last line in the file
        for v in (r for r in records if r.get("kind") == "verdicts"):
            for e in v.get("verdicts") if isinstance(v.get("verdicts"), list) else []:
                if isinstance(e, dict) and e.get("verdict") in ("accepted", "rejected"):
                    judged[(str(v.get("round")), str(e.get("finding")))] = e["verdict"]
        m["verdicts"].update(judged.values())
        side = m["gate"]["after" if instant(rounds[0]["at"]) >= gate_since else "before"]
        side["slices"] += 1
        side["rounds"] += len(rounds)
        side["slices_beyond_third_round"] += len(rounds) > 3
        for r in rounds[3:]:
            reason = r.get("continue_after")
            if isinstance(reason, str) and reason.strip():
                procedural = reason.strip().casefold().startswith(PROCEDURAL_REASONS)
                side["continue_after_procedural" if procedural else "continue_after_other"] += 1
            else:
                side["rounds_beyond_third_without_reason"] += 1
        last = rounds[-1].get("counts")
        if isinstance(last, dict) and (count(last.get("Critical")) or count(last.get("Warning"))):
            m["ended_with_cw"] += 1
    out = {}
    for model, m in sorted(by_model.items()):
        out[model] = {
            "slices": m["slices"], "rounds": m["rounds"],
            "rounds_per_slice": round(m["rounds"] / m["slices"], 2),
            "rounds_by_another_model": m["other_model"],
            "critical_warning_per_round": {("6+" if k == 6 else str(k)): round(sum(v) / len(v), 2)
                                           for k, v in sorted(m["cw_by_round"].items())},
            # zero Critical and Warning; a Suggestion-only first round counts too
            "first_round_without_critical_or_warning": share(m["r1_clean"], m["slices"]),
            "rounds_after_third": share(m["rounds_after_3"], m["rounds"]),
            "slices_ending_with_critical_or_warning": m["ended_with_cw"],
            "late_findings_on_flagged_files": share(m["late_on_flagged_files"], m["late_findings"]),
            "finding_verdicts": {k: m["verdicts"][k] for k in ("accepted", "rejected")},
            # Review rounds per slice after the round gate went live, beside the slices of the same
            # window opened before it: whether the gate shortens the loops.
            "round_gate": {"since": ROUND_GATE_SINCE,
                           **{f"{side}_gate": gate_side(m["gate"][side]) for side in ("before", "after")}},
        }
    return out


def gate_side(c: Counter) -> dict:
    """Slices opened on one side of ROUND_GATE_SINCE: rounds per slice, slices with a fourth round,
    and the reasons their rounds beyond the third gave: `rebase delta`/`red gate repair`/`pre-action check`, another
    stated reason (the gate checks it against the ledger only since 2026-12-15 evening; earlier ones
    are unchecked), none (a harness without the gate, such as claude-review-loop)."""
    return {"slices": c["slices"], "rounds": c["rounds"],
            "rounds_per_slice": round(c["rounds"] / c["slices"], 2) if c["slices"] else None,
            "slices_beyond_third_round": c["slices_beyond_third_round"],
            "rounds_beyond_third": {k: c[k] for k in ("continue_after_other", "continue_after_procedural",
                                                       "rounds_beyond_third_without_reason")}}


def classify(text: str) -> str:
    for name, pattern in PROBLEM_CLASSES:
        if re.search(pattern, text, re.I):
            return name
    return "other"


def agent_runs(root: Path, since: float, skipped: Counter) -> dict:
    """Attempts started in the window: per pool, end states, median minutes per provider, harness
    problems by class, and how the briefs state their working rules."""
    pools, states, minutes = Counter(), Counter(), defaultdict(list)
    problems, problem_runs = Counter(), set()
    briefs = {"count": 0, "with_brief_kind": Counter(), "hand_copied_block": 0,
              "stale_review_rule": 0, "lengths": []}
    if not root.is_dir():
        return {}
    for attempt_json in sorted(root.glob("*/*/attempt.json")):
        adir = attempt_json.parent
        if adir.is_symlink() or adir.parent.is_symlink():  # an alias would count an attempt twice
            skipped["symlink"] += 1
            continue
        text = read_text(attempt_json, skipped, root)
        try:
            attempt = json.loads(text) if text else None
        except ValueError:
            attempt = None
        if not isinstance(attempt, dict):
            continue
        # Only starts the work app confirmed (a spool entry of a lost start answer has created_at only).
        started = instant(attempt.get("started_at"))
        if started is None or started < since:
            continue
        dispatch = attempt.get("dispatch") if isinstance(attempt.get("dispatch"), dict) else {}
        pool = str(dispatch.get("pool") or "unknown")
        pools[pool] += 1
        result_text = read_text(adir / "result.json", skipped, root)
        try:
            result = json.loads(result_text) if result_text else {}
        except ValueError:
            result = {}
        result = result if isinstance(result, dict) else {}
        states[str(result.get("state") or "no_result")] += 1
        ended = instant(result.get("written_at"))
        if ended is not None and result.get("model_ran"):
            minutes["codex" if pool.startswith("codex") else "claude"].append((ended - started) / 60)
        ptext = read_text(adir / "logs" / "problems.jsonl", skipped, root)
        for record in json_lines(ptext or ""):
            if isinstance(record.get("text"), str):
                problems[classify(record["text"])] += 1
                problem_runs.add(adir.parent.name)
        brief = read_text(adir / "brief.md", skipped, root)
        if brief is None:  # a start the runner refused (e.g. a bad brief-kind) writes no brief.md
            run = attempt.get("run") if isinstance(attempt.get("run"), dict) else {}
            brief = run.get("brief") if isinstance(run.get("brief"), str) else None
        if brief is not None:
            brief = coordinator_part(brief)
            briefs["count"] += 1
            briefs["lengths"].append(len(brief))
            head = "\n".join(brief.splitlines()[:15])
            kinds = {m.group(1).strip() for m in BRIEF_KIND.finditer(head)}
            if kinds:  # as agent-run judges them; only the known kinds become keys, never brief text
                kind = kinds.pop() if len(kinds) == 1 else "invalid"
                briefs["with_brief_kind"][kind if kind in KNOWN_KINDS else "invalid"] += 1
            briefs["hand_copied_block"] += bool(HAND_BLOCK.search(brief))
            briefs["stale_review_rule"] += bool(STALE_REVIEW_RULE.search(brief))
    return {
        "attempts": sum(pools.values()), "by_pool": dict(sorted(pools.items())),
        "end_states": dict(sorted(states.items())),
        "median_minutes": {k: median(v) for k, v in sorted(minutes.items())},
        "harness_problems": {"lines": sum(problems.values()), "runs": len(problem_runs),
                             "by_class": dict(problems.most_common())},
        "briefs": {"count": briefs["count"], "median_chars": median(briefs["lengths"]),
                   "with_brief_kind": dict(sorted(briefs["with_brief_kind"].items())),
                   "hand_copied_block": briefs["hand_copied_block"],
                   "stale_review_rule": briefs["stale_review_rule"]},
    }


def heavy_slot(log: Path, since: float, now: float, skipped: Counter) -> dict:
    """Admissions in the window, how many have no end line (an admission of the last two hours may
    still run and is not counted as missing), give-ups, waits, slot hours, and commands that one run
    started three times or more."""
    starts, ends, gave_up, waits, held = {}, set(), 0, [], 0.0
    per_run_cmd = Counter()
    if not log.is_dir():
        return {}
    for path in sorted(log.glob("*.jsonl")):
        text = read_text(path, skipped, log)
        for r in json_lines(text or ""):
            t = instant(r.get("started") if r.get("event") == "end" else r.get("t"))
            if t is None or t < since:
                continue
            key = (r.get("host"), r.get("pid"), t)
            if r.get("event") == "start":
                starts[key] = r
                if isinstance(r.get("waited_s"), (int, float)):
                    waits.append(float(r["waited_s"]))
                if r.get("run"):
                    per_run_cmd[(r["run"], r.get("cmd"))] += 1
            elif r.get("event") == "end":
                ends.add(key)
                if isinstance(r.get("held_s"), (int, float)):
                    held += float(r["held_s"])
            elif r.get("event") == "gave_up":
                gave_up += 1
    settled = [k for k in starts if k[2] < now - 7200]
    return {
        "admissions": len(starts), "gave_up": gave_up,
        "without_end_line": sum(k not in ends for k in settled), "settled_admissions": len(settled),
        "median_wait_s": median(waits), "waits_over_5_min": sum(w > 300 for w in waits),
        "slot_hours": round(held / 3600, 1),
        "same_command_3_or_more_in_a_run": sum(1 for n in per_run_cmd.values() if n >= 3),
    }


def collect(days: int, ledger: Path, agent_run: Path, heavy: Path, now: float | None = None) -> dict:
    now = time.time() if now is None else now
    since = now - days * 86400
    skipped = Counter()
    return {
        "schema": 1, "host": socket.gethostname().split(".")[0],
        "generated_at": datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "window_days": days,
        "reviews": reviews(ledger, since, skipped),
        "agent_run": agent_runs(agent_run, since, skipped),
        "heavy_slot": heavy_slot(heavy, since, now, skipped),
        "skipped_files": dict(skipped),
    }


def write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="session-metrics", description=__doc__.split("\n\n")[0])
    p.add_argument("--days", type=int, default=7, help="window in days (default 7)")
    p.add_argument("--ledger-dir", type=Path, default=DEFAULTS["ledger"])
    p.add_argument("--agent-run-dir", type=Path, default=DEFAULTS["agent_run"])
    p.add_argument("--heavy-slot-log", type=Path, default=DEFAULTS["heavy_slot"])
    p.add_argument("--out-dir", type=Path,
                   help=f"write <day>.json and latest.json there (e.g. {DEFAULTS['out']}); else print")
    return p


def main(argv=None) -> int:
    args = parser().parse_args(argv)
    if not 1 <= args.days <= 366:
        parser().error("--days must be between 1 and 366")
    report = collect(args.days, args.ledger_dir, args.agent_run_dir, args.heavy_slot_log)
    text = json.dumps(report, indent=1, sort_keys=True) + "\n"
    if args.out_dir is None:
        sys.stdout.write(text)
        return 0
    day = report["generated_at"][:10]
    write_atomic(args.out_dir / f"{day}.json", text)
    write_atomic(args.out_dir / "latest.json", text)
    print(f"session-metrics: wrote {args.out_dir / (day + '.json')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
