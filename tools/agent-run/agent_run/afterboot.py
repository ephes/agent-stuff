"""``agent-run after-boot``: requeue and start the runs a shutdown, reboot or logout of this host killed.

``deliver`` settles an attempt created before the host's last boot at once (no process outlives a
reboot) and leaves ``rebooted.json`` in its directory. A runner that gets SIGTERM/SIGHUP (an orderly
shutdown, a logout) writes the same file itself and ends the attempt as ``failed``, never as
``cancelled``: that state is left to a cancel in the work app and is never restarted. Such a signal
counts here once the login session it came in is over. ``after-boot`` (run by the after-reboot
LaunchAgent right after the login, tools/after-reboot) settles such attempts first, then restarts
each run whose newest attempt is that one with the coordinator token, the same call as
``work run restart <name>`` (the work app keeps its rules: no active attempt, state failed,
cancelled, unknown or finished, no final handoff), unless the coordinator already restarted,
cancelled, acknowledged or released it, and starts it here as the coordinator would
(``agent-run <name>`` detached; the work app may still block the start, then the normal ticks or
the coordinator start it later). Each marker is handled once: its outcome is written back into
``rebooted.json``. Attempts from before the boot that are not settled and delivered yet are
reported as ``pending`` (the caller tries again).

Runs that ran as the agent account (``run_as: vibe``) are left to the coordinator: a bare restart
could start them as the owner.
"""
from __future__ import annotations

import time

from . import api, proc, runner, store, ticks

RESTARTABLE = ("unknown", "failed")


def _scan(boot, login):
    """(name, aid, adir, marker or None) of every attempt with an unhandled marker (a signal counts
    only when the login session it came in is over, and only when it ended the worker), and of every
    attempt from before ``boot`` that is not delivered yet (marker None: still pending)."""
    for name, aid, adir in store.attempts():
        # The receipt first: deliver writes the marker before the result and the receipt, so a
        # receipt seen here means a marker, if there is one, is readable now.
        delivered = (adir / "delivered.json").exists()
        try:
            marker = store.read_json(adir / ticks.REBOOTED)
            due = (isinstance(marker, dict)
                   and (marker.get("restart") in ("requested", "restarting")  # not started yet
                        or (marker.get("restart") is None and ticks.session_ended(marker, boot, login)
                            and ticks.interrupted(adir, marker))))
        except (OSError, ValueError, AttributeError):
            marker = None
        if isinstance(marker, dict):
            if due:
                yield name, aid, adir, marker
            continue
        if delivered:
            continue
        try:
            att = ticks._read_attempt(adir)
        except ticks.SpoolError:
            continue  # deliver logs it; nothing this command can do
        if ticks.before_boot(att, boot):
            yield name, aid, adir, None


def _decide(coord, name, aid, att, requested):
    """(outcome, detail) before any change: restart, or why not. ``requested``: an earlier call asked
    for the restart and got no answer; a queued run only needs its start then."""
    if "vibe" in (att.get("run_as"), att.get("requested_run_as"), (att.get("dispatch") or {}).get("run_as")):
        return "skipped", "ran as vibe; the coordinator restarts it"
    if "requested_run_as" not in att and "dispatch" not in att:
        # written before this version, interrupted before the start answer: the account is unknown
        return "skipped", "account of the start unknown; the coordinator restarts it"
    try:
        run = coord.get_run(name)
    except api.ApiError as exc:
        if exc.status in (401, 403):
            raise  # the token, not the run: the marker stays for a later call
        return "skipped", f"run not readable ({exc})"
    state = run.get("state")
    if run.get("current_attempt"):
        return "skipped", "the run has an active attempt"
    if (run.get("last_attempt") or {}).get("attempt_id") != aid:
        return "skipped", "a newer attempt exists"
    if run.get("acknowledged_attempt") == aid:
        return "skipped", "already acknowledged"
    if run.get("cleanup") == "released":
        return "skipped", "already released"
    if requested and state == "queued":
        return "restarting", ""
    if state not in RESTARTABLE:
        return "skipped", f"the run is {state}"
    return "restart", ""


def _lock_free(name, wait_s):
    """The run lock is free now or within ``wait_s`` (``gc`` holds it for a moment)."""
    end = time.monotonic() + wait_s
    while ticks.lock_busy(name):
        if time.monotonic() >= end:
            return False
        time.sleep(1)
    return True


def after_boot(runner_client, coord, dry_run=False, spawn=None, wait_s=30):
    """Returns a list of {"run", "attempt", "outcome", "detail"}. Raises api.Unreachable when the
    work app is away (markers stay for the next call); once it goes away in between, the outcomes so
    far are returned, because each is reported only once, and the attempt in hand is ``pending``."""
    spawn = spawn or ticks.spawn
    if not dry_run:
        ticks.deliver(runner_client, start_assigned=False)
    boot = proc.boot_time()
    done = []
    for name, aid, adir, marker in _scan(boot, proc.login_time()):
        if marker is None or not (adir / "delivered.json").exists():
            done.append({"run": name, "attempt": aid, "outcome": "pending",
                         "detail": "not settled and delivered yet"})
            continue
        att = store.read_json(adir / "attempt.json", {}) or {}
        try:
            if marker.get("restart") == "restarting":
                outcome, detail = "restarting", ""  # restarted by an earlier call that did not start it
            else:
                outcome, detail = _decide(coord, name, aid, att, marker.get("restart") == "requested")
            if outcome == "restart" and dry_run:
                outcome = "would-restart"
            elif outcome == "restart":
                store.update_json(adir / ticks.REBOOTED, restart="requested", handled_at=store.iso())
                try:
                    coord.restart(name)
                except api.ApiError as exc:
                    if exc.status in (401, 403):
                        raise
                    outcome, detail = "refused", str(exc)[:300]
                else:
                    outcome = "restarting"
                    store.update_json(adir / ticks.REBOOTED, restart=outcome, handled_at=store.iso())
        except api.Unreachable as exc:
            if not done:
                raise
            done.append({"run": name, "attempt": aid, "outcome": "pending", "detail": f"work app unreachable ({exc})"})
            break
        if outcome == "restarting" and not dry_run:
            if _lock_free(name, wait_s):
                # Also within the local cooldown: no tick starts a worker or scout, and a blocked
                # start is recorded by the runner as usual.
                outcome, detail = "restarted", f"started here (pid {spawn(name)})"
            else:
                outcome, detail = "queued", "restarted, but its run lock stayed busy: not started here"
        if not dry_run:
            store.update_json(adir / ticks.REBOOTED, restart=outcome, detail=detail, handled_at=store.iso())
            runner.log(f"after-boot {name}/{aid}: {outcome} {detail}".rstrip())
        done.append({"run": name, "attempt": aid, "outcome": outcome, "detail": detail})
    return done
