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
import os
import shlex
import subprocess

DEFAULT_STARTER = "/usr/local/libexec/agent-run-vibe/agent-run-vibe"
PROFILE = "codex-scout"  # step 1: read-only Codex scouts only
COLLECT_LIMIT = 8 << 20
CALL_TIMEOUT_S = 120
NOTE = ("\n\nRunner note (run as vibe): you run as the agent account `vibe` in a read-only Codex sandbox, "
        "in a throwaway workspace that is removed after you exit. You cannot write files, and the "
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


def start_job(attempt_id, run_name, model, effort, brief):
    return json.dumps({"attempt": attempt_id, "run": run_name, "profile": PROFILE, "model": model,
                       "effort": effort, "brief": brief}).encode()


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
    except ValueError:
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
    """The final message as text (``truncated`` noted), '' when there is none. Raises
    StarterError when the starter cannot deliver it."""
    raw = call("collect", attempt_id)
    if len(raw) > COLLECT_LIMIT:
        raise StarterError("collect output too large")
    try:
        files = json.loads(raw.decode("utf-8"))["files"]
    except (ValueError, KeyError, TypeError):
        raise StarterError("collect output is not the expected JSON") from None
    report = files.get("report.out") if isinstance(files, dict) else None
    if not isinstance(report, dict) or not isinstance(report.get("text"), str):
        return ""
    text = report["text"]
    if report.get("truncated"):
        text += "\n(runner: the final message was cut at the starter's size limit)\n"
    return text


def progress(attempt_id):
    data = status(attempt_id) or {}
    return data.get("cpu_seconds")
