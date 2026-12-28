"""Workers as the agent account ``vibe`` through the root-owned starter ``agent-run-vibe``
(ops-deploy ``agent_run_vibe``, ops-meta reviews/agent-run-vibe-starter-plan-20261216.md, step 1).

The runner stays the owner. It hands the job to the starter on stdin (``sudo -n <starter> start``,
one sudoers rule, no further argument), reads the worker's event stream from the starter's
stdout into worker.log, and uses ``status``, ``stop``, ``collect`` and ``cleanup`` with the
attempt id on stdin. It never opens a path in the account's home: the final message comes back
through ``collect``.
"""
from __future__ import annotations

import json
import math
import os
import shlex
import subprocess
import time

from . import store

DEFAULT_STARTER = "/usr/local/libexec/agent-run-vibe/agent-run-vibe"
# Read-only scouts only: Codex in its read-only sandbox, Claude with web search and page fetch.
PROFILES = {"codex": "codex-scout", "claude": "claude-scout"}
# The starter's token store uses agent-auth's account names.
CLAUDE_ACCOUNTS = {"claude": "claude-main", "claude-katharina": "claude-katharina"}
COLLECT_LIMIT = 8 << 20
CALL_TIMEOUT_S = 120
# Written into the attempt directory once report.out holds the collected final message, before
# the starter's cleanup: the only proof that the message is safe on the runner's side.
COLLECTED = "vibe-collected.json"


def _setting(name, default, cast, minimum):
    try:
        value = cast(os.environ.get(name, default))
    except (ValueError, OverflowError):
        value = cast(default)
    if not math.isfinite(value):
        value = cast(default)
    return max(minimum, value)


TRIES = _setting("AGENT_RUN_VIBE_TRIES", "3", int, 1)
RETRY_S = _setting("AGENT_RUN_VIBE_RETRY", "10", float, 0.0)
TOOLS = {"codex": "in a read-only Codex sandbox, in a throwaway workspace that is removed after you exit. You cannot"
                  " write files, and the",
         "claude": "with two tools: web search and page fetch. You have no shell and no files, and the"}
NOTE = ("\n\nRunner note (run as vibe): you run as the agent account `vibe` {tools} "
        "owner's files, `~/projects`, `agent-run`, `heavy-slot` and the review relay are out of your "
        "reach. Your final message is the report: put everything the brief asks for into it.\n")


class StarterError(Exception):
    pass


def starter():
    return os.environ.get("AGENT_RUN_VIBE_STARTER") or DEFAULT_STARTER


def command(verb):
    """argv of one starter call. ``AGENT_RUN_VIBE_SUDO`` replaces the ``sudo -n`` prefix (tests:
    empty, the fake starter runs directly)."""
    prefix = os.environ.get("AGENT_RUN_VIBE_SUDO")
    prefix = ["/usr/bin/sudo", "-n"] if prefix is None else shlex.split(prefix)
    return [*prefix, starter(), verb]


def installed():
    return os.path.isfile(starter()) and os.access(starter(), os.X_OK)


def start_job(attempt_id, run_name, provider, model, effort, brief, account=None):
    job = {"attempt": attempt_id, "run": run_name, "profile": PROFILES[provider], "model": model,
           "effort": effort, "brief": brief}
    if account:
        job["account"] = account
    return json.dumps(job).encode()


def call(verb, attempt_id, timeout=CALL_TIMEOUT_S):
    try:
        done = subprocess.run(command(verb), input=(attempt_id + "\n").encode(), capture_output=True,
                              timeout=timeout, env=env(), cwd="/")
    except (OSError, subprocess.SubprocessError) as exc:
        raise StarterError(f"{verb}: {exc}") from None
    if done.returncode != 0:
        tail = done.stderr.decode("utf-8", "replace").strip().splitlines()[-1:] or [""]
        raise StarterError(f"{verb} exit {done.returncode}: {tail[0][:300]}")
    return done.stdout


def env():
    """The environment of every starter call: a fixed one through sudo (which resets it anyway),
    the runner's own when ``AGENT_RUN_VIBE_SUDO`` replaces sudo (tests)."""
    if os.environ.get("AGENT_RUN_VIBE_SUDO") is not None:
        return dict(os.environ)
    return {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "LANG": "en_US.UTF-8"}


def status_or_raise(attempt_id):
    """The starter's record of the attempt: ``state`` (running, exited, lost, unknown), ``exit``,
    ``worker_started``, ``processes``, ``cpu_seconds``. Raises StarterError when it cannot be
    read: only an answer ``unknown`` means the starter has no such attempt."""
    try:
        data = json.loads(call("status", attempt_id, timeout=60)[:65536])
    except (ValueError, RecursionError):
        raise StarterError("status is not JSON") from None
    if not isinstance(data, dict) or not isinstance(data.get("state"), str):
        raise StarterError("status is not a JSON object with a state")
    return data


def status(attempt_id):
    """``status_or_raise``, None when it cannot be read."""
    try:
        return status_or_raise(attempt_id)
    except StarterError:
        return None


def stop(attempt_id):
    try:
        call("stop", attempt_id)
        return True
    except StarterError:
        return False


def cleanup(attempt_id):
    call("cleanup", attempt_id)


def collect(attempt_id):
    """The final message as text (``truncated`` noted), '' when the starter says there is none
    (``skipped``: missing, not a regular file, a link). Raises StarterError when the starter
    cannot deliver it or its answer has another shape."""
    raw = call("collect", attempt_id)
    if len(raw) > COLLECT_LIMIT:
        raise StarterError("collect output too large")
    try:
        files = json.loads(raw.decode("utf-8"))["files"]
    except (ValueError, KeyError, TypeError, RecursionError):
        raise StarterError("collect output is not the expected JSON") from None
    if files == {}:
        return ""  # the starter never made a workspace
    report = files.get("report.out") if isinstance(files, dict) else None
    if isinstance(report, dict) and set(report) == {"skipped"} and isinstance(report["skipped"], str):
        return ""
    if (not isinstance(report, dict) or set(report) != {"text", "truncated"}
            or not isinstance(report["text"], str) or not isinstance(report["truncated"], bool)):
        raise StarterError("collect output is not the expected JSON")
    text = report["text"]
    if report["truncated"]:
        text += "\n(runner: the final message was cut at the starter's size limit)\n"
    return text


def secure_report(adir, tries=1):
    """Bring the final message of the attempt in ``adir`` to ``adir/report.out`` and only then
    let the starter remove the workspace. Returns (outcome, detail):

    - ``saved``: report.out holds the collected message (``COLLECTED`` is written); the
      starter's cleanup was asked for (a failed cleanup is only logged by the caller via detail)
    - ``refused``: the starter never had the attempt (it refused the job before anything ran)
    - ``running``: the starter still runs the worker
    - ``unreadable`` / ``stranded``: no status, or the message could not be collected; the
      workspace stays
    Each starter call is tried ``tries`` times."""
    aid = adir.name
    marker = adir / COLLECTED

    def tried(fn):
        for n in range(tries):
            try:
                return fn()
            except StarterError:
                if n == tries - 1:
                    raise
                time.sleep(RETRY_S)

    if not marker.exists():
        try:
            state = tried(lambda: status_or_raise(aid))
        except StarterError as exc:
            return "unreadable", str(exc)
        if state["state"] == "unknown":
            return "refused", "the starter has no record of the attempt"
        if state["state"] in ("starting", "running"):
            return "running", "the starter still runs the worker"
        if state["state"] not in ("exited", "failed", "lost"):
            return "unreadable", f"unexpected state {state['state'][:40]!r}"
        try:
            text = tried(lambda: collect(aid))
        except StarterError as exc:
            return "stranded", str(exc)
        store.atomic_write(adir / "report.out", text.encode("utf-8", "replace"))
        store.write_json(marker, {"at": store.iso()})
    try:
        cleanup(aid)
    except StarterError as exc:
        return "saved", f"workspace not removed: {exc}"
    return "saved", ""


def stranded_note(attempt_id, detail):
    return ("\n\nRunner: the worker ran as vibe, but its final message could not be collected"
            f" ({detail}). It stays in vibe's workspace: `echo {attempt_id} | sudo -n"
            f" {starter()} collect`; `deliver` does not retry it.\n")


def progress(attempt_id):
    data = status(attempt_id) or {}
    return data.get("cpu_seconds")
