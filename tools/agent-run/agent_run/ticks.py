"""``agent-run deliver | resync | gc``: spool delivery, dead-attempt detection, restore, retention."""
from __future__ import annotations

import datetime as dt
import os
import shutil
import subprocess
import sys
import time

from . import api, claudecheck, problems, proc, relay, runner, store, vibe

SPAWN_MAX = int(os.environ.get("AGENT_RUN_SPAWN_MAX", "3"))
COOLDOWN_S = 600
STARTING_GRACE_S = 600   # attempts younger than this in "starting" are left alone
GC_DAILY_ENV = "AGENT_RUN_GC_DAILY"   # "1": this host's deliver tick runs gc once a day
GC_STAMP = ".gc.json"   # no run name starts with a dot


def _runner_dead(att):
    """Proven only: when ``ps`` gives no answer, a runner whose pid exists counts as alive, unless
    the host was rebooted since."""
    gone = proc.gone(att.get("runner_pid"), att.get("runner_start"))
    return bool(before_boot(att)) if gone is None else gone


REBOOTED = runner.REBOOTED
SESSION_GRACE_S = 900  # a logout can wait this long for an app after it ended the runner's parent


def session_ended(marker, boot, login):
    """The attempt ended with the host or with the user's login session: settled after a reboot, or
    signalled before the last boot or the current console login (which ``who`` names to the minute)."""
    if "signal" not in marker or "boot" in marker:
        return True
    at = store.parse_iso(marker.get("signal_at")).timestamp()
    return (boot is not None and at < boot) or (login is not None and at < login + 60)


def interrupted(adir, marker):
    """False when the attempt ended by itself or by a cancel and the signal came on top."""
    if "signal" not in marker or "boot" in marker:
        return True
    return (store.read_json(adir / "result.json") or {"interrupted": True}).get("interrupted") is True


def drop_stray_signals():
    """A signal in a login session that went on for SESSION_GRACE_S was no shutdown and no logout
    (somebody ended the runner by hand): the coordinator decides about that run, not after-boot."""
    boot = login = None
    for name, aid, adir in store.attempts():
        if not (adir / REBOOTED).exists():
            continue
        try:
            marker = store.read_json(adir / REBOOTED) or {}
            if "signal" not in marker or marker.get("restart") or store.age_s(marker.get("signal_at")) < SESSION_GRACE_S:
                continue
            boot, login = boot or proc.boot_time(), login or proc.login_time()
            if login is None or session_ended(marker, boot, login):
                continue
            store.update_json(adir / REBOOTED, restart="skipped", handled_at=store.iso(),
                              detail="the login session went on after the signal")
        except (OSError, ValueError, AttributeError) as exc:
            runner.log(f"{name}/{aid}: {REBOOTED}: {exc}")


def before_boot(att, boot=None):
    """The boot time (epoch seconds) when ``att`` was created before this host's last boot, else
    None. Such an attempt is dead for sure: no process outlives a reboot, so neither its process
    group nor a relay review can still run (a reused pgid would otherwise keep it pending)."""
    boot = proc.boot_time() if boot is None else boot
    try:
        created = store.parse_iso(att.get("created_at"))
    except (TypeError, ValueError):
        return None
    if boot is None or created is None or created.tzinfo is None:
        return None
    return boot if created.timestamp() < boot else None


def boot_iso(boot):
    return store.iso(dt.datetime.fromtimestamp(boot, dt.timezone.utc))


def dead_attempt_result(adir, att, model_ran=True, rebooted=None):
    """result.json for an attempt whose runner died. Before the worker was spawned nothing ran:
    failed with model_ran=false (the reservation is released). Afterwards: unknown, with the
    log tail, and the reservation is completed (a model may have run). ``rebooted`` (the boot
    time) names the host's reboot as the cause."""
    why = (f"host rebooted at {boot_iso(rebooted)} (the attempt started before the boot); "
           if rebooted else "")
    # the marker: a reboot or a signal ended the runner (deliver then looks for a cancel first)
    extra = {"interrupted": True} if (adir / REBOOTED).exists() else {}
    if att.get("phase") in ("starting", "started") or not model_ran:
        return runner.write_result(adir, runner.make_result(
            "failed", None, why + ("runner ended before the worker was launched; nothing ran"
            if model_ran else "runner ended; the starter had refused the job before anything ran"), False,
            **extra))
    report = (f"({why}runner ended without a result; state unknown)\n--- log tail ---\n"
              + problems.neutralize(store.tail(adir / "worker.log")))
    text = (adir / "report.out").read_text(errors="replace") if (adir / "report.out").is_file() else ""
    if text.strip():  # the worker was done (or got this far) before the runner died
        report += "\n--- final message ---\n" + problems.neutralize(text)
    report += problems.section(adir)
    if (adir / vibe.BUNDLE).exists():
        report += f"\n\nRunner: its commits are in {adir / vibe.BUNDLE} (not handed off, not checked).\n"
    report += vibe.kept_commits(adir)
    return runner.write_result(adir, runner.make_result("unknown", None, report, True, **extra))


def spawn(name, log_dir=None):
    """Start ``agent-run <name>`` detached (own session; it outlives this tick). A start asked for
    with ``--run-as vibe`` and put off keeps that account: without it the owner would run the work."""
    blocked = store.read_json(store.state_dir() / name / "blocked.json") or {}
    argv = [name, "--run-as", "vibe"] if blocked.get("run_as") == "vibe" else [name]
    log_dir = log_dir or store.run_dir(name)
    out = open(os.path.join(log_dir, "spawn.log"), "ab")
    bin_ = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "bin",
                        "agent-run")
    try:
        p = subprocess.Popen([sys.executable, bin_, *argv], stdin=subprocess.DEVNULL, stdout=out,
                             stderr=out, start_new_session=True, close_fds=True)
    finally:
        out.close()
    return p.pid


def lock_busy(name):
    fh = runner.lock(name)
    if fh is None:
        return True
    fh.close()
    return False


def can_start(name):
    return not lock_busy(name) and not runner.recently_blocked(name, COOLDOWN_S)


class SpoolError(Exception):
    """Only the filename is safe to log."""


def _read_record(path, *, optional=False):
    missing = object()
    try:
        record = store.read_json(path, missing)
    except (OSError, ValueError, RecursionError):
        raise SpoolError(path.name) from None
    if optional and record is missing:
        return None  # no result yet; JSON null is a damaged result
    if not isinstance(record, dict):
        raise SpoolError(path.name)
    return record


def _valid_time(value):
    try:
        return isinstance(value, str) and bool(value) and store.parse_iso(value).tzinfo is not None
    except ValueError:
        return False


def _read_attempt(adir):
    att = _read_record(adir / "attempt.json")
    if (att.get("name") != adir.parent.name or att.get("attempt_id") != adir.name
            or att.get("phase") not in ("starting", "started", "spawned", "running", "ended")
            or not _valid_time(att.get("created_at"))
            or not isinstance(att.get("run", {}), dict)
            or ("attempt" in att and not isinstance(att["attempt"], dict))):
        raise SpoolError("attempt.json")
    run = att.get("run", {})
    if "attempt" in att and (run.get("name") != adir.parent.name or not isinstance(run.get("kind"), str)):
        raise SpoolError("attempt.json")
    for key in ("runner_pid", "worker_pid", "pgid"):
        pid = att.get(key)
        if pid is not None and (type(pid) is not int or not 0 < pid < 2**31):
            raise SpoolError("attempt.json")
    return att


def _read_result(adir, att):
    res = _read_record(adir / "result.json", optional=True)
    if res is None:
        return None
    ho = res.get("handoff")
    integ = res.get("integration", {})
    if (res.get("state") not in ("finished", "failed", "cancelled", "unknown")
            or not isinstance(res.get("report"), str)
            or not isinstance(res.get("model_ran"), bool)
            or (res.get("exit_code") is not None and type(res["exit_code"]) is not int)
            or not isinstance(integ, dict)
            or (res.get("restore_intent") and integ.get("outcome") != "merged")
            or (integ.get("outcome") == "merged" and not isinstance(integ.get("sha"), str))
            or (ho is not None and (not isinstance(ho, dict)
                                    or ho.get("state") not in ("bundle", "blocked", "none")))):
        raise SpoolError("result.json")
    if ho and ho["state"] == "bundle":
        if (any(not isinstance(ho.get(k), str) or not ho[k]
                for k in ("bundle", "head", "base", "sha256", "branch"))
                or ho.get("proof") not in (None, "ok", "failed")
                or not isinstance(ho.get("uploaded", False), bool)
                or (ho.get("proof") == "ok" and not ho.get("uploaded"))
                or type(ho.get("pending_tries", 0)) is not int
                or ("pending_since" in ho and not _valid_time(ho["pending_since"]))):
            raise SpoolError("result.json")
        if not isinstance(att.get("run", {}).get("repo"), str):
            raise SpoolError("attempt.json")
    return res


def _deliver_attempt(client, adir, deadline=None):
    """False counts as pending. Live attempts are the runner's responsibility."""
    if (adir / "delivered.json").exists():
        return True
    att = _read_attempt(adir)
    if not _runner_dead(att):
        return True
    held = runner.delivery_lock(adir)
    if held is None:
        return False
    with held:
        if (adir / "delivered.json").exists():
            return True
        res = _read_result(adir, att)
        if res is None:
            rebooted = before_boot(att)
            if not rebooted:
                if att.get("pgid") and not proc.group_empty(att["pgid"]):
                    return True
                if relay.live_review_group(adir):
                    return True
                if att["phase"] == "starting" and store.age_s(att["created_at"]) < STARTING_GRACE_S:
                    return True
            model_ran = True
            if att.get("run_as") == "vibe" and att["phase"] not in ("starting", "started"):
                try:
                    outcome, detail = vibe.secure_report(adir)
                except OSError as exc:
                    runner.log(f"{adir.parent.name}/{adir.name}: run as vibe: report not saved ({exc}); pending")
                    return False
                if outcome == "running":
                    return True  # the starter still runs the worker
                if outcome in ("unreadable", "stranded"):
                    runner.log(f"{adir.parent.name}/{adir.name}: run as vibe: {detail}; pending")
                    return False
                if detail:
                    runner.log(f"{adir.parent.name}/{adir.name}: run as vibe: {detail}")
                model_ran = outcome != "refused"
            # A start answer may have been lost. A 404 settles the spool in that case.
            try:
                vibe.drop_source(adir)
                if rebooted:
                    store.update_json(adir / REBOOTED, boot=boot_iso(rebooted), at=store.iso())
                res = dead_attempt_result(adir, att, model_ran, rebooted)
                if rebooted:
                    runner.log(f"{adir.parent.name}/{adir.name}: host rebooted after the start;"
                               f" settled as {res['state']}")
            except OSError as exc:
                runner.log(f"{adir.parent.name}/{adir.name}: result not written ({exc}); pending")
                return False
        return runner.deliver_locked(client, adir, att, res, deadline)


def deliver(client, start_assigned=True):
    """One tick: deliver spooled results, settle dead attempts, start runs assigned to this host.
    Returns the number of attempts still pending."""
    pending, deadline = 0, None
    drop_stray_signals()
    for name, aid, adir in store.attempts():
        try:
            if not _deliver_attempt(client, adir, deadline):
                pending += 1
        except SpoolError as exc:
            runner.log(f"deliver {name}/{aid}: unreadable or invalid {exc}")
            pending += 1
        except api.ServerError as exc:
            # Perhaps the app fails on this one result only: it must not hold up the others. They get
            # one try each, so that an app that is away behind its proxy does not cost a deadline each.
            runner.log(f"deliver {name}/{aid}: no usable answer ({exc}); delivery stays pending")
            pending, deadline = pending + 1, 0
        except api.Unreachable as exc:
            runner.log(f"deliver {name}/{aid}: work app unreachable ({exc})")
            return pending + 1  # the app is away: the rest waits for the next tick
    if start_assigned:
        host = store.host()
        try:
            down = claudecheck.refresh(client, runner.log)
        except (api.Unreachable, api.ApiError) as exc:
            runner.log(f"deliver: the work app could not be told that claude does not answer ({exc})")
            down = True
        try:
            try:
                queued = client.list_runs(state="queued", host=host)
            except api.Unreachable as exc:
                # One more try at once: on atlas single calls time out now and then (2026-12-04, 08
                # and 09), and a run placed there then waited a whole tick for its start.
                runner.log(f"deliver: listing runs assigned to {host} failed ({exc}); trying once more")
                queued = client.list_runs(state="queued", host=host)
        except (api.Unreachable, api.ApiError) as exc:
            runner.log(f"deliver: cannot list runs assigned to {host} ({exc})")
            queued = []
        if down:  # the waiting Claude runs must not take the few starts of a tick from Codex runs
            queued = sorted(queued, key=claudecheck.may_use_claude)
        spawned = 0
        for run in queued:
            if spawned >= SPAWN_MAX:
                break
            if run.get("assigned_host") == host and can_start(run["name"]):
                runner.log(f"deliver: starting {run['name']} (assigned to {host})")
                spawn(run["name"])
                spawned += 1
    return pending


CREATE_FIELDS = ("name", "kind", "item", "parent", "campaign", "rules_ref", "repo",
                 "host_requirement", "account", "model", "effort", "task_hours",
                 "implementer_pool", "integrates", "run_as", "brief")


def create_fields(run):
    """The create payload of a run, from the full run record of the start answer."""
    out = {k: run[k] for k in CREATE_FIELDS if run.get(k) not in (None, "")}
    if "integrates" in run:
        out["integrates"] = bool(run["integrates"])
    return out


def resync(client):
    """Return the number of successfully restored attempts."""
    return resync_counts(client)[0]


def _start_order(entry):
    """Oldest attempt first. The work app takes a clerk only after its job, and no earlier attempt
    of a job whose handoff a later one has stored."""
    try:
        att = _read_attempt(entry[2])
    except SpoolError:
        return 0.0, False  # reported when its turn comes
    return store.parse_iso(att["created_at"]).timestamp(), att.get("run", {}).get("kind") == "clerk"


def resync_counts(client):
    """After a work-app restore: re-create missing runs/attempts from local attempt.json files of
    the last 14 days, deliver results, report running attempts as running. Returns the numbers of
    attempts restored, with damaged files, and refused or not delivered completely."""
    done = damaged = missing = 0
    for name, aid, adir in sorted(store.attempts(), key=_start_order):
        held = runner.delivery_lock(adir, wait=True)
        if held is not None:
            with held:
                try:
                    restored = _resync_attempt(client, name, aid, adir)
                    done += restored is True
                    missing += restored is False
                except SpoolError as exc:
                    damaged += 1
                    runner.log(f"resync {name}/{aid}: unreadable or invalid {exc}")
    return done, damaged, missing


def _refusal(adir):
    """Why the work app refused the finish of this attempt, or None."""
    try:
        receipt = store.read_json(adir / "delivered.json", {})
    except (ValueError, OSError):
        return None
    return receipt.get("refused") if isinstance(receipt, dict) else None


def _resync_attempt(client, name, aid, adir):
    """True: restored. False: refused or not delivered (the reason is logged). None: nothing to restore."""
    att = _read_attempt(adir)
    if store.age_s(att.get("created_at")) > store.RETENTION_DAYS * 86400:
        return None
    if "attempt" not in att:
        return None  # never started on the server
    res = _read_result(adir, att)
    live = res is None and not _runner_dead(att)
    running = att.get("phase") in ("running", "ended") or bool(att.get("pgid"))
    record = {"run": create_fields(att.get("run") or {}),
              "attempt": {"attempt_id": aid, "host": att.get("host"),
                          "state": "running" if running else "starting",
                          "pid": att.get("worker_pid"), "pgid": att.get("pgid"),
                          "process_start_time": att.get("worker_start"),
                          "started_at": att.get("started_at")}}
    try:
        answer = client.resync(record) or {}
    except api.ApiError as exc:
        # 409: the restored run has another kind/item, or another active attempt: the
        # coordinator decides (its local data stay); nothing is redelivered.
        runner.log(f"resync {name}/{aid}: {exc}")
        return False
    # {"run", "attempt"}: 201 recreated (active), 200 the attempt the app still has. Without
    # an attempt state, deliver again: a repeated upload/finish is a replay on the server.
    state = (answer.get("attempt") or {}).get("state")
    active = state is None or state in ("starting", "running")
    if active and record["run"].get("kind") == "clerk" and not (
            res is not None and res["state"] == "finished"
            and (res.get("integration") or {}).get("outcome") == "merged"):
        # The restored app may not know its integration intent; without it nothing locks the repository.
        store.atomic_write(adir / runner.RESTORE_INTENT, b"")
        if res is None:
            try:
                runner.restore_open_intent(client, adir)
            except (ValueError, OSError, api.ApiError) as exc:
                runner.log(f"resync {name}/{aid}: open integration not restored: {exc}")
                return False
    elif not active:
        (adir / runner.RESTORE_INTENT).unlink(missing_ok=True)
    if res is not None:
        if active:
            # the restored app lost the result (and maybe the bundle): upload (a replay if
            # it is there), prove again and send the finish again
            if (record["run"].get("kind") == "clerk" and res["state"] == "finished"
                    and (res.get("integration") or {}).get("outcome") == "merged"):
                res["restore_intent"] = True
                runner.write_result(adir, res)
            ho = res.get("handoff")
            if ho and ho.get("state") == "bundle":
                for key in ("pending_since", "pending_tries", "pending_reason"):
                    ho.pop(key, None)
                ho.update(uploaded=False, proof=None)
                runner.write_result(adir, res)
            (adir / "delivered.json").unlink(missing_ok=True)
        elif res.pop("restore_intent", False):
            # The restored app already has the finish; only its delivery receipt may be missing.
            runner.write_result(adir, res)
        if (adir / "delivered.json").exists():
            refusal = _refusal(adir)
            if refusal:
                runner.log(f"resync {name}/{aid}: ended in the work app, which refused the local result: {refusal}")
            return not refusal
        ho = res.get("handoff") or {}
        had_bundle = ho.get("state") == "bundle"
        if not runner.deliver_locked(client, adir, att, res) or _refusal(adir):
            return False
        if had_bundle and ho.get("state") == "blocked":
            runner.log(f"resync {name}/{aid}: handoff blocked: {ho.get('reason')}")
            return False
        return True
    elif live and att.get("pgid"):
        client.running(aid, att.get("worker_pid"), att["pgid"], att.get("worker_start"))
    return True


def _receipt_expired(adir, limit):
    missing = object()
    try:
        receipt = store.read_json(adir / "delivered.json", missing)
        if receipt is missing:
            return False  # a pending attempt
        at = store.parse_iso(receipt.get("at")) if isinstance(receipt, dict) else None
        if at is None or at.tzinfo is None:
            raise ValueError
        age = (store.now() - at).total_seconds()
    except (ValueError, TypeError, OSError, RecursionError):
        reason = "unreadable receipt or missing timezone-aware timestamp"
    else:
        if age >= 0:
            return age > limit
        reason = "future timestamp"
    runner.log(f"gc {adir.parent.name}/{adir.name}: retaining attempt: delivered.json: {reason}")
    return False


def _remove_tomb(path):
    """Delete an attempt GC moved out of the spool; report what could not be deleted. Entries
    another GC removed meanwhile (the tombstone itself or a child) do not stop the deletion."""
    failures = []

    def note(_func, failed, exc):
        if not isinstance(exc, FileNotFoundError):
            failures.append(f"{failed}: {exc}")

    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=note)
    else:  # Python 3.9 on atlas
        shutil.rmtree(path, onerror=lambda func, failed, info: note(func, failed, info[1]))
    if failures:
        runner.log(f"gc {path.parent.name}/{path.name}: could not delete: {'; '.join(failures)}")


def _hold_reason(adir):
    """Why an attempt with an expired receipt stays all the same, else None: it still runs, the work
    app did not take its result, or it holds work that is not known to be saved elsewhere."""
    try:
        att = _read_attempt(adir)
        if not _runner_dead(att) or not (before_boot(att) or proc.group_empty(att.get("pgid"))):
            return "still running"
        if "refused" in _read_record(adir / "delivered.json"):
            return "the work app refused its result"
        res = _read_result(adir, att) or {}
        if runner.shortened(res):
            return "the work app holds only a shortened report"
        out = adir / "report.out"
        final = out.read_text(errors="replace").strip() if out.is_file() else ""
        report = res.get("report") or ""
        if final not in report and problems.neutralize(final) not in report:
            return "its final message is not in the delivered report"  # the runner died before that
        # The runner's own bundle is saved once the work app proved it, and with it the one it came from
        # (vibe.bundle, the same commits); a clerk's is a download.
        saved = (att.get("run", {}).get("kind") == "clerk"
                 or (res.get("handoff") or {}).get("proof") == "ok")
        for root, dirs, files in os.walk(adir, onerror=_raise):
            here = os.path.relpath(root, adir)
            if here == os.path.join(relay.RESULTS, "snap"):
                dirs[:] = []  # checked below
                continue
            # uv marks its caches with an empty .git file.
            if ".git" in dirs or (".git" in files and os.path.getsize(os.path.join(root, ".git"))):
                return f"git checkout {here}"
            for name in files:
                path = os.path.normpath(os.path.join(here, name))
                if name.endswith(".bundle") and not (saved and path in ("handoff.bundle", vibe.BUNDLE)):
                    return f"unsaved bundle {path}"
                if path.startswith("logs" + os.sep) and not _runner_log(adir, path) \
                        and os.lstat(os.path.join(root, name)).st_size:
                    return f"loose file {path}"
        return relay.unpublished(adir)
    except SpoolError as exc:
        return f"unreadable or invalid {exc}"
    except (OSError, ValueError, RecursionError, subprocess.SubprocessError) as exc:
        return f"could not be checked ({type(exc).__name__})"


def _runner_log(adir, path):
    """Whether the runner itself writes the file ``path`` (relative to ``adir``) under ``logs``."""
    if adir / path in (problems.path(adir), store.clerk_journal(adir)):
        return True
    folder, name = os.path.split(path)
    return (folder == os.path.join("logs", relay.REQUESTS) and name.endswith(".json")
            and relay.ID_RE.match(name[:-len(".json")]) is not None)


def _raise(exc):
    raise exc


def _size(path):
    """Allocated bytes under ``path`` (as ``du``; links are not followed)."""
    total = 0
    for root, dirs, files in os.walk(path):
        for name in dirs + files:
            try:
                total += os.lstat(os.path.join(root, name)).st_blocks * 512
            except OSError:
                pass
    return total


def _empty_run_dir(rd, limit, gone=()):
    """Nothing but housekeeping files (and the attempts ``gone``), the last start or refused start longer ago than ``limit``
    (``blocked.json`` is the cool-down of a run that is still queued)."""
    for p in rd.iterdir():
        if str(p) in gone:
            continue
        if p.name not in (".lock", "spawn.log", "blocked.json"):
            return False
        if p.name != ".lock" and time.time() - p.lstat().st_mtime <= limit:
            return False
    return True


def gc_rows(days=store.RETENTION_DAYS, dry_run=False):
    """Remove attempts whose finish the work app confirmed more than ``days`` days ago, and empty run
    directories. Returns one dict per expired attempt and empty run directory: ``path``, ``age``
    (days since the delivery, None for a run directory), ``size`` (bytes) and ``keep`` (why it
    stays, else None). ``dry_run`` only looks."""
    rows = []
    limit = days * 86400
    for _, _, adir in store.attempts():
        if adir.is_symlink() or adir.parent.is_symlink() or not _receipt_expired(adir, limit):
            continue  # a link may lead out of the state directory
        held = None if dry_run else runner.delivery_lock(adir)
        if held is None and not dry_run:
            continue
        tomb = None
        try:
            if not dry_run and not _receipt_expired(adir, limit):
                continue
            row = {"path": str(adir), "keep": _hold_reason(adir), "size": _size(adir),
                   "age": store.age_s(store.read_json(adir / "delivered.json")["at"]) / 86400}
            rows.append(row)
            if not dry_run and not row["keep"]:
                # Leave the spool atomically under the lock: once the path is gone,
                # no resync or delivery can open a fresh lock file in it.
                tomb = adir.with_name(".gc-" + adir.name)
                _remove_tomb(tomb)  # an earlier, interrupted removal
                os.rename(adir, tomb)
        finally:
            if held is not None:
                held.close()
        if tomb is not None:
            _remove_tomb(tomb)
    gone = {r["path"] for r in rows if not r["keep"]}
    base = store.state_dir()
    for rd in (sorted(base.iterdir()) if base.is_dir() else []):
        if rd.is_symlink() or not rd.is_dir() or not store.NAME_RE.match(rd.name):
            continue
        if dry_run:
            # The real pass also deletes what an interrupted removal left.
            if _empty_run_dir(rd, limit, gone | {str(p) for p in rd.glob(".gc-*")}):
                size = _size(rd) - sum(r["size"] for r in rows if r["path"].startswith(f"{rd}{os.sep}"))
                rows.append({"path": str(rd), "keep": None, "size": max(size, 0), "age": None})
            continue
        held = runner.lock(rd.name)  # held across the check and the removal
        if held is None:
            continue
        try:
            for p in rd.iterdir():
                if p.name.startswith(".gc-"):
                    _remove_tomb(p)  # an interrupted attempt removal
            if _empty_run_dir(rd, limit):
                rows.append({"path": str(rd), "keep": None, "size": _size(rd), "age": None})
                shutil.rmtree(rd)
        finally:
            held.close()
    return rows


def gc(days=store.RETENTION_DAYS):
    """``gc_rows`` for real, noted for ``daily_gc``. Return the removed attempt paths."""
    return [r["path"] for r in run_gc(days) if r["age"] is not None and not r["keep"]]


def run_gc(days=store.RETENTION_DAYS):
    store.write_json(store.ensure_dir(store.state_dir()) / GC_STAMP, {"at": store.iso()})
    return gc_rows(days)


def gc_summary(rows, dry_run=False):
    gone, kept = [r for r in rows if not r["keep"]], [r for r in rows if r["keep"]]
    attempts = sum(r["age"] is not None for r in gone)
    return (f"{'would remove' if dry_run else 'removed'} {attempts} attempts and"
            f" {len(gone) - attempts} empty run directories ({sum(r['size'] for r in gone) / 1e6:.1f} MB),"
            f" keeps {len(kept)} expired attempts ({sum(r['size'] for r in kept) / 1e6:.1f} MB)")


def daily_gc():
    """``gc`` once a day from the ``deliver`` tick, only on a host that sets AGENT_RUN_GC_DAILY=1."""
    if os.environ.get(GC_DAILY_ENV) != "1":
        return
    try:
        try:
            last = store.age_s((store.read_json(store.state_dir() / GC_STAMP) or {}).get("at"))
        except (ValueError, TypeError, AttributeError):
            last = float("inf")  # a damaged stamp: due, and written anew
        if 0 <= last < 86400:
            return
        runner.log(f"gc: {gc_summary(run_gc())} (reasons: agent-run gc --dry-run)")
    except OSError as exc:
        runner.log(f"gc: stopped ({exc}); next try in a day")
