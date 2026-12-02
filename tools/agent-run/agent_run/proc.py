"""Process groups, liveness by (pid, start time), held start of a worker."""
from __future__ import annotations

import errno
import os
import signal
import subprocess
import sys
import time

TRAMPOLINE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "trampoline.py")


def start_time(pid):
    """The kernel's start time of ``pid`` as text (stable for the process' life), or None."""
    if not pid:
        return None
    try:
        out = subprocess.run(["ps", "-o", "lstart=", "-p", str(int(pid))], capture_output=True,
                             text=True, env=dict(os.environ, LC_ALL="C", TZ="UTC"), timeout=20)
    except (OSError, subprocess.SubprocessError):
        return None
    text = " ".join(out.stdout.split())
    return text or None


def alive(pid, started):
    """True while ``pid`` runs and is the same process (start time matches)."""
    return bool(pid) and started is not None and start_time(pid) == started


def group_empty(pgid):
    if not pgid:
        return True
    try:
        os.killpg(int(pgid), 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        return False  # a member exists (owned by someone else): not empty
    return False


def signal_group(pgid, sig):
    try:
        os.killpg(int(pgid), sig)
        return True
    except (ProcessLookupError, PermissionError):
        return False


def stop_group(pgid, grace=30.0, reap=None, sleep=time.sleep):
    """TERM the whole group (created by us with setsid), KILL what is left after ``grace``.
    ``reap`` (e.g. Popen.poll of our direct child) collects its zombie, which would otherwise
    keep the group non-empty."""
    signal_group(pgid, signal.SIGTERM)
    end = time.monotonic() + grace
    while time.monotonic() < end:
        if reap:
            reap()
        if group_empty(pgid):
            return
        sleep(0.2)
    signal_group(pgid, signal.SIGKILL)


def spawn_held(argv, *, env, cwd, stdin, stdout, stderr, nice=5):
    """Start ``argv`` through the trampoline in a new session (pgid = pid); it waits for go().
    Returns (Popen, write end of the go pipe)."""
    r, w = os.pipe()
    try:
        proc = subprocess.Popen(
            [sys.executable, "-I", TRAMPOLINE, str(r), str(int(nice)), "--", *argv],
            env=env, cwd=cwd, stdin=stdin, stdout=stdout, stderr=stderr,
            pass_fds=(r,), start_new_session=True)
    except BaseException:
        os.close(w)
        raise
    finally:
        os.close(r)
    return proc, w


def go(w):
    try:
        os.write(w, b"go\n")
    finally:
        os.close(w)


def abort(w):
    """Close the pipe without "go": the trampoline exits 70 and nothing ran."""
    try:
        os.close(w)
    except OSError as exc:
        if exc.errno != errno.EBADF:
            raise
