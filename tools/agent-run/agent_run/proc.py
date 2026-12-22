"""Process groups, liveness by (pid, start time), held start of a worker."""
from __future__ import annotations

import errno
import getpass
import os
import re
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
    return text if text and out.returncode == 0 else None


def boot_time():
    """This host's boot time (epoch seconds), or None when unknown. ``AGENT_RUN_BOOT_TIME`` (epoch
    seconds) overrides it for tests and the simulation of a reboot."""
    forced = os.environ.get("AGENT_RUN_BOOT_TIME")
    if forced:
        try:
            return float(forced)
        except ValueError:
            return None
    try:
        out = subprocess.run(["sysctl", "-n", "kern.boottime"], capture_output=True, text=True,
                             timeout=10).stdout
        m = re.search(r"sec = (\d+)", out)
        if m:
            return float(m.group(1))
    except (OSError, subprocess.SubprocessError):
        pass
    try:  # Linux
        with open("/proc/stat") as fh:
            for line in fh:
                if line.startswith("btime "):
                    return float(line.split()[1])
    except (OSError, ValueError, IndexError):
        pass
    return None


def login_time():
    """When the user's current session at the console began (epoch seconds, to the minute as ``who``
    prints it), or None without one. ``AGENT_RUN_LOGIN_TIME`` (epoch seconds, empty: no session)
    overrides it for tests."""
    forced = os.environ.get("AGENT_RUN_LOGIN_TIME")
    if forced is not None:
        try:
            return float(forced)
        except ValueError:
            return None
    try:
        out = subprocess.run(["who"], capture_output=True, text=True, timeout=10,
                             env=dict(os.environ, LC_ALL="C")).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    return parse_who(out, getpass.getuser(), time.time())


def parse_who(text, user, now):
    """The newest console login of ``user`` in ``who`` output, which names no year."""
    logins = []
    for line in text.splitlines():
        parts = line.split()
        if len(parts) < 5 or parts[:2] != [user, "console"]:
            continue
        year = time.localtime(now).tm_year
        for y in (year, year - 1):  # a login of last December read in January
            try:
                at = time.mktime(time.strptime(f"{y} {' '.join(parts[2:5])}", "%Y %b %d %H:%M"))
            except ValueError:
                continue
            if at <= now + 86400:
                logins.append(at)
                break
    return max(logins, default=None)


def gone(pid, started):
    """Has the process ``pid`` that began at ``started`` ended? True when there is no such pid or it
    began at another time, False when it runs, None when nobody knows: the pid exists, but ``ps``
    failed, now or when ``started`` was recorded (None)."""
    if not pid:
        return True
    now = start_time(pid)
    if now and started:
        return now != started
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        return True  # another user's process: the pid was reused
    return None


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
