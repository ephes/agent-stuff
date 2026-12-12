"""``agent-run deliver | resync | gc``: spool delivery, dead-attempt detection, restore, retention."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys

from . import api, problems, proc, relay, runner, store

SPAWN_MAX = int(os.environ.get("AGENT_RUN_SPAWN_MAX", "3"))
COOLDOWN_S = 600
STARTING_GRACE_S = 600   # attempts younger than this in "starting" are left alone


def _runner_dead(att):
    return not proc.alive(att.get("runner_pid"), att.get("runner_start"))


def dead_attempt_result(adir, att):
    """result.json for an attempt whose runner died. Before the worker was spawned nothing ran:
    failed with model_ran=false (the reservation is released). Afterwards: unknown, with the
    log tail, and the reservation is completed (a model may have run)."""
    if att.get("phase") in ("starting", "started"):
        return runner.write_result(adir, runner.make_result(
            "failed", None, "runner ended before the worker was launched; nothing ran", False))
    report = ("(runner ended without a result; state unknown)\n--- log tail ---\n"
              + problems.neutralize(store.tail(adir / "worker.log")) + problems.section(adir))
    return runner.write_result(adir, runner.make_result("unknown", None, report, True))


def spawn(name, log_dir=None):
    """Start ``agent-run <name>`` detached (own session; it outlives this tick)."""
    log_dir = log_dir or store.run_dir(name)
    out = open(os.path.join(log_dir, "spawn.log"), "ab")
    bin_ = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "bin",
                        "agent-run")
    try:
        p = subprocess.Popen([sys.executable, bin_, name], stdin=subprocess.DEVNULL, stdout=out,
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


def deliver(client, start_assigned=True):
    """One tick: deliver spooled results, settle dead attempts, start runs assigned to this host.
    Returns the number of attempts still pending."""
    pending = 0
    for name, aid, adir in store.attempts():
        if (adir / "delivered.json").exists():
            continue
        att = store.read_json(adir / "attempt.json", {})
        phase = att.get("phase")
        if not _runner_dead(att):
            continue  # its runner still runs (and delivers itself)
        if not (adir / "result.json").exists():
            if att.get("pgid") and not proc.group_empty(att["pgid"]):
                continue  # runner gone, worker still busy: not ours to judge yet
            if relay.live_review_group(adir):
                continue  # runner gone, a relay review it started still runs
            if phase == "starting" and store.age_s(att.get("created_at")) < STARTING_GRACE_S:
                continue
            # also a start that was never confirmed: the server may hold the attempt (lost
            # answer); finish(unknown) settles it, a 404 marks the spool as delivered
            dead_attempt_result(adir, att)
        try:
            if not runner.deliver_attempt(client, adir):
                pending += 1
        except api.Unreachable as exc:
            runner.log(f"deliver {name}/{aid}: work app unreachable ({exc})")
            return pending + 1  # the app is away: the rest waits for the next tick
    if start_assigned:
        host = store.host()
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
                 "implementer_pool", "integrates", "brief")


def create_fields(run):
    """The create payload of a run, from the full run record of the start answer."""
    out = {k: run[k] for k in CREATE_FIELDS if run.get(k) not in (None, "")}
    if "integrates" in run:
        out["integrates"] = bool(run["integrates"])
    return out


def resync(client):
    """After a work-app restore: re-create missing runs/attempts from local attempt.json files of
    the last 14 days, deliver results, report running attempts as running."""
    done = 0
    for name, aid, adir in store.attempts():
        held = runner.delivery_lock(adir, wait=True)
        if held is not None:
            with held:
                if _resync_attempt(client, name, aid, adir):
                    done += 1
    return done


def _resync_attempt(client, name, aid, adir):
    att = store.read_json(adir / "attempt.json", {})
    if store.age_s(att.get("created_at")) > store.RETENTION_DAYS * 86400:
        return False
    if "attempt" not in att:
        return False  # never started on the server
    res = store.read_json(adir / "result.json")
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
        return runner.deliver_locked(client, adir)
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


def gc(days=store.RETENTION_DAYS):
    """Remove expired delivered attempts and empty run directories. Return removed attempt paths."""
    removed = []
    limit = days * 86400
    for _, _, adir in store.attempts():
        if _receipt_expired(adir, limit):
            held = runner.delivery_lock(adir)
            if held is None:
                continue
            tomb = None
            with held:
                if _receipt_expired(adir, limit):
                    # Leave the spool atomically under the lock: once the path is gone,
                    # no resync or delivery can open a fresh lock file in it.
                    tomb = adir.with_name(".gc-" + adir.name)
                    _remove_tomb(tomb)  # an earlier, interrupted removal
                    os.rename(adir, tomb)
                    removed.append(str(adir))
            if tomb is not None:
                _remove_tomb(tomb)
    base = store.state_dir()
    for rd in (base.iterdir() if base.is_dir() else []):
        if rd.is_dir() and store.NAME_RE.match(rd.name):
            held = runner.lock(rd.name)  # held across the check and the removal
            if held is None:
                continue
            try:
                for p in rd.iterdir():
                    if p.name.startswith(".gc-"):
                        _remove_tomb(p)  # an interrupted attempt removal
                rest = [p for p in rd.iterdir()
                        if p.name not in (".lock", "spawn.log", "blocked.json")]
                if not rest:
                    shutil.rmtree(rd)
            finally:
                held.close()
    return removed
