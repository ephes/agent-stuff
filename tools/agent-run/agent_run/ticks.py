"""``agent-run deliver | resync | gc``: spool delivery, dead-attempt detection, restore, retention."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys

from . import api, proc, runner, store

STARTING_GRACE_S = 600   # attempts younger than this in "starting" are left alone


def _age_s(text):
    t = store.parse_iso(text)
    return (store.now() - t).total_seconds() if t else float("inf")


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
              + store.tail(adir / "worker.log"))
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


def deliver(client, start_assigned=True):
    """One tick: deliver spooled results, settle dead attempts, start runs assigned to this host.
    Returns the number of attempts still pending."""
    pending = 0
    for name, aid, adir in store.attempts():
        if (adir / "delivered.json").exists():
            continue
        att = store.read_json(adir / "attempt.json", {})
        phase = att.get("phase")
        if phase in ("refused", "blocked"):
            continue
        if not (adir / "result.json").exists():
            if not _runner_dead(att):
                continue
            if att.get("pgid") and not proc.group_empty(att["pgid"]):
                continue  # runner gone, worker still busy: not ours to judge yet
            if phase == "starting" and _age_s(att.get("created_at")) < STARTING_GRACE_S:
                continue
            # also a start that was never confirmed: the server may hold the attempt (lost
            # answer); finish(unknown) settles it, a 404 marks the spool as delivered
            dead_attempt_result(adir, att)
        try:
            runner.deliver_attempt(client, adir)
        except api.Unreachable as exc:
            runner.log(f"deliver {name}/{aid}: work app unreachable ({exc})")
            return pending + 1  # the app is away: the rest waits for the next tick
    if start_assigned:
        host = store.host()
        try:
            queued = client.list_runs(state="queued", host=host)
        except (api.Unreachable, api.ApiError) as exc:
            runner.log(f"deliver: cannot list runs assigned to {host} ({exc})")
            queued = []
        for run in queued:
            if run.get("assigned_host") == host and not lock_busy(run["name"]):
                runner.log(f"deliver: starting {run['name']} (assigned to {host})")
                spawn(run["name"])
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
        att = store.read_json(adir / "attempt.json", {})
        if _age_s(att.get("created_at")) > store.RETENTION_DAYS * 86400:
            continue
        if "attempt" not in att:
            continue  # never started on the server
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
            client.resync(record)
        except api.ApiError as exc:
            runner.log(f"resync {name}/{aid}: {exc}")
            if exc.status != 409:
                continue
        if res is not None:
            (adir / "delivered.json").unlink(missing_ok=True)
            runner.deliver_attempt(client, adir)
        elif live and att.get("pgid"):
            client.running(aid, att.get("worker_pid"), att["pgid"], att.get("worker_start"))
        done += 1
    return done


def gc(days=store.RETENTION_DAYS):
    """Remove attempt directories 14 days after the confirmed finish (never before), and those of
    attempts that never started. Returns the removed paths."""
    removed = []
    limit = days * 86400
    for name, aid, adir in store.attempts():
        delivered = store.read_json(adir / "delivered.json")
        att = store.read_json(adir / "attempt.json", {})
        never = att.get("phase") in ("refused", "blocked")
        if delivered and _age_s(delivered.get("at")) > limit:
            pass
        elif never and _age_s(att.get("created_at")) > limit:
            pass
        else:
            continue
        shutil.rmtree(adir)
        removed.append(str(adir))
    base = store.state_dir()
    for rd in (base.iterdir() if base.is_dir() else []):
        if rd.is_dir() and store.NAME_RE.match(rd.name):
            rest = [p for p in rd.iterdir() if p.name not in (".lock", "spawn.log")]
            if not rest and not lock_busy(rd.name):
                shutil.rmtree(rd)
    return removed
