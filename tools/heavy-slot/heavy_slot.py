"""heavy-slot: run a heavy command (full test suite, cold build) only while one of N shared slots is free.

Every worker on a machine (Codex jobs, merge clerks, Claude workers) wraps its heavy steps in
``heavy-slot -- <command>``. The slots are ``slot-<k>.lock`` files in one shared directory. heavy-slot
takes a free one with ``flock`` and then *becomes* the command (``exec``), passing the locked file
descriptor on. The command therefore has heavy-slot's pid, gets every signal directly and exits with
its own status, and the slot stays taken as long as any process holding that descriptor lives (the
command and the children it starts without closing inherited descriptors). On macOS a detached
process holds it too until the command has ended, for commands that close inherited descriptors
(ssh). The kernel releases the lock when the last of them exits in any way, so a slot can never
stay stale. A command that is already
inside a slot can run at once when it requests the same pool and still holds the slot descriptor.

Load gate: a slot is only taken while the host's load, the number of CPUs that were busy over the last
seconds (``CpuMeter``), is below ``max_load`` (per-host config file, default: the CPU count less one slot's
width), except when no slot of the pool is held at all (the load then does
not come from heavy steps, and holding back would only starve the queue). A caller that waits reads a
changed config file again, so a raised ``slots`` or ``max_load`` reaches it without a restart. A slot
stands for SLOT_WIDTH CPUs: the admitted command is told so through its environment (pytest-xdist's ``-n auto`` and Python's
``os.cpu_count()`` then answer with it). ``--exclusive`` (load tests, benchmarks) takes the pool's
exclusive lock and then a slot like every other caller: one such run per pool at a time, and the
other heavy steps go on beside it. Waiters register in ``waiting/`` and are served oldest first
(``Turn``), and ``--status`` (and
``--status --json`` for the watchdog heartbeat) shows the queue next to the load and the threshold.
On macOS every admission is one line in ``log/<day>.jsonl`` (who, what, how long it waited),
appended by a detached process so that no caller waits for the log.
A second detached process waits for the command to end and appends a line with the time in between;
``--stats`` sums the last days up.

Python 3 stdlib only (3.9+). See README.md.
"""

from __future__ import annotations

import argparse
import datetime
import errno
import json
import fcntl
import math
import os
import re
import resource
import select
import signal
import socket
import stat
import statistics
import subprocess
import sys
import time
from pathlib import Path

DEFAULT_DIR = "~/.cache/heavy-slot"
DEFAULT_CONFIG = "~/.config/heavy-slot/config"
WAITING = "waiting"  # waiter registry (one locked file per waiting caller)
EXCLUSIVE = "exclusive.lock"  # one --exclusive run at a time: held with a slot, never while waiting
ADMISSION = "admission.lock"  # held for the moment in which a caller looks at the slots and takes one
LOG = "log"  # admission log: one JSON line per admitted command, one file per day
LOG_WRITER_LIMIT = 10  # seconds a detached process of the log may take for writing one line
# What ends a process group politely (Ctrl-C, a tool's time limit, a closed terminal). The detached
# processes of the log are in the command's group and let these pass, so that a run that was cut off
# has its lines too.
GROUP_SIGNALS = ("SIGINT", "SIGTERM", "SIGHUP", "SIGQUIT")
ACL_TYPE_EXTENDED = 0x100  # macOS <sys/acl.h>
DEFAULT_STATS_DAYS = 7
WAIT_REASONS = ("load", "slots", "exclusive")  # what keeps a caller waiting (``take``)
MAX_STATS_DAYS = 366
ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=")
CONFIG_MAX = 1 << 16  # bytes of a config file read at most
SLOT_NAME = re.compile(r"slot-(0|[1-9][0-9]?)\.lock")  # MAX_SLOTS has two digits
DECODER = json.JSONDecoder()
# Longer than any record: its text fields are cut to 400, 400, 120 and 120 characters, a host name has
# at most 255, and a character takes at most 12 in the file.
RECORD_MAX = 1 << 16
DEFAULT_SLOTS = 3
MAX_SLOTS = 64
DEFAULT_MAX_WAIT = 7200.0
POLL = 2.0
ADMISSION_WAIT = 1.0  # seconds to wait for the admission lock, which is held for milliseconds
WINDOW = 5.0  # seconds the load is measured over, and how long a new holder's CPUs may take to show in it
STATUS_WINDOW = 1.0  # the same for ``--status``, which waits for it
# A waiter refreshes its entry with every attempt. One not refreshed for this long (stopped, or a
# version from before the order) has no place in the order. Longer than POLL for a host under load.
ENTRY_FRESH = 5 * POLL
# How long a caller leaves a free slot to the older waiters. Each of them has asked at least twice by
# then: whatever keeps them from taking it (other settings, just stopped), it stops nobody else.
# With several older waiters it is longer by QUEUE_STEP for each further one, at most QUEUE_STEPS times:
# so behind one that does not take the slot the next in line comes first.
QUEUE_GRACE = 2.5 * POLL
QUEUE_STEP = 2 * POLL
QUEUE_STEPS = 5
EXCLUSIVE_MARK = " [exclusive]"  # ends the label, and so the waiter entry, of an --exclusive caller
EX_TEMPFAIL = 75  # no slot within --max-wait
EX_USAGE = 2
EX_NOEXEC = 127
LOCK_FD_MIN = 200  # the inherited lock lives on a high descriptor, out of the way of `exec 3>&1` & co.
UNGUARDED = "none"
SLOT_WIDTH = 4  # CPUs one slot stands for (coordination rules: a test run has at most 4 parallel workers)
# How an admitted command learns the width: pytest-xdist takes the first for `-n auto`, and Python 3.13+
# answers os.cpu_count() and os.process_cpu_count() with the second.
WIDTH_ENV = ("PYTEST_XDIST_AUTO_NUM_WORKERS", "PYTHON_CPU_COUNT")


def slot_count(text: str) -> int:
    value = int(text)
    if not 1 <= value <= MAX_SLOTS:
        raise argparse.ArgumentTypeError(f"must be between 1 and {MAX_SLOTS}")
    return value


def stats_days(text: str) -> int:
    value = int(text)
    if not 1 <= value <= MAX_STATS_DAYS:
        raise argparse.ArgumentTypeError(f"must be between 1 and {MAX_STATS_DAYS}")
    return value


def nonnegative_finite_float(text: str) -> float:
    value = float(text)
    if not math.isfinite(value) or value < 0:
        raise argparse.ArgumentTypeError("must be a finite, nonnegative number")
    return value


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="heavy-slot",
        description="Run COMMAND once one of N machine-wide slots is free (cap for parallel heavy runs).",
    )
    p.add_argument("--slots", type=slot_count, default=None,
                   help=f"number of slots, 1 to {MAX_SLOTS} (HEAVY_SLOTS, default {DEFAULT_SLOTS})")
    p.add_argument("--dir", default=None, help=f"slot directory (HEAVY_SLOT_DIR, default {DEFAULT_DIR})")
    p.add_argument("--max-wait", type=nonnegative_finite_float, default=None,
                   help=f"seconds to wait for a slot, then exit {EX_TEMPFAIL}; 0 waits forever "
                        f"(HEAVY_SLOT_MAX_WAIT, default {DEFAULT_MAX_WAIT:.0f})")
    p.add_argument("--max-load", type=nonnegative_finite_float, default=None,
                   help="take a slot only while fewer CPUs than this are busy (unless no slot is held); 0 disables "
                        f"the gate (HEAVY_SLOT_MAX_LOAD, config max_load, default: CPU count less {SLOT_WIDTH})")
    p.add_argument("--exclusive", action="store_true",
                   help="one exclusive COMMAND per pool at a time (load tests, benchmarks), in a slot like any other")
    p.add_argument("--label", default="", help="shown to waiting callers (default: executable basename)")
    p.add_argument("--status", action="store_true",
                   help="show load, threshold, slots, holders and waiters, then exit")
    p.add_argument("--stats", type=stats_days, nargs="?", const=DEFAULT_STATS_DAYS, default=None, metavar="DAYS",
                   help=f"sum up the admission log of the last DAYS days (default {DEFAULT_STATS_DAYS}), then exit")
    p.add_argument("--json", action="store_true", help="with --status or --stats: one JSON object")
    p.add_argument("command", nargs=argparse.REMAINDER, help="-- COMMAND [ARGS...]")
    return p


def usage_error(text: str):
    warn(text)
    raise SystemExit(EX_USAGE)


def parse_config(path: Path, text: str) -> dict[str, str]:
    """The ``key = value`` lines of a config file's text (``#`` comments). ValueError for a line that is
    not ``slots = N`` or ``max_load = LOAD``."""
    values = {}
    for number, raw in enumerate(text.splitlines(), 1):
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        key, sep, value = (part.strip() for part in line.partition("="))
        if not sep or key not in ("slots", "max_load") or not value:
            raise ValueError(f"{path}:{number}: expected 'slots = N' or 'max_load = LOAD'")
        values[key] = value
    return values


def config_text(path: Path) -> str:
    """The text of the config file. OSError unless it is a regular file (a FIFO must not block the
    open or the read), UnicodeDecodeError for text that is not UTF-8."""
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError(errno.EINVAL, "not a regular file", str(path))
        data = b""
        while len(data) <= CONFIG_MAX:
            chunk = os.read(fd, CONFIG_MAX + 1 - len(data))
            if not chunk:
                break
            data += chunk
        if len(data) > CONFIG_MAX:
            raise OSError(errno.EFBIG, f"larger than {CONFIG_MAX} bytes", str(path))
    finally:
        os.close(fd)
    return data.decode("utf-8")


def read_config(path: Path) -> dict[str, str]:
    """The per-host config file (``parse_config``). A missing or unreadable file is no config; an unknown
    key is a usage error (a typo must not silently fall back to defaults)."""

    try:
        text = config_text(path)
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeDecodeError) as exc:
        warn(f"heavy-slot: WARNING cannot read {path}: {exc}; using defaults")
        return {}
    try:
        return parse_config(path, text)
    except ValueError as exc:
        usage_error(f"heavy-slot: {exc}")


def config_signature(path: Path):
    """What tells a changed config file: inode, size and times, None for no file, the error number for a
    file that cannot be looked at."""
    try:
        info = os.stat(path)
    except FileNotFoundError:
        return None
    except OSError as exc:
        return ("error", exc.errno)
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


class FollowedConfig:
    """The settings of a waiting caller that come from the per-host config file (no option, no
    environment variable): ``slots`` and ``max_load``. ``changed()`` reads the file again when it is
    not the one read last, so a caller that already waits takes on a raised (or lowered) count or
    threshold without a restart. A file that cannot be used then (unreadable, a bad line, an invalid
    value) costs a warning, once per version of the file, and the values stay; it never ends the
    caller. A file that is gone gives the defaults, as for a new caller."""

    def __init__(self, path: Path, signature, slots: int, max_load: float, follow_slots: bool,
                 follow_load: bool):
        self.path, self.signature = path, signature
        self.slots, self.max_load = slots, max_load
        self.follow_slots, self.follow_load = follow_slots, follow_load

    def changed(self) -> bool:
        """True when ``slots`` or ``max_load`` is new."""
        if not (self.follow_slots or self.follow_load):
            return False
        try:
            signature = config_signature(self.path)
            if signature == self.signature:
                return False
            self.signature = signature  # taken before the read: a change during it is seen next time
            text = "" if signature is None else config_text(self.path)
            values = parse_config(self.path, text)
            slots = slot_count(values["slots"]) if self.follow_slots and "slots" in values else DEFAULT_SLOTS
            max_load = (nonnegative_finite_float(values["max_load"]) if self.follow_load and "max_load" in values
                        else default_max_load())
        except Exception as exc:  # whatever the file holds: the caller keeps waiting with what it has
            warn(f"heavy-slot: WARNING {self.path} changed but cannot be used ({exc}); "
                 f"still slots {self.slots}, max_load {self.max_load:g}")
            return False
        if not self.follow_slots:
            slots = self.slots
        if not self.follow_load:
            max_load = self.max_load
        if (slots, max_load) == (self.slots, self.max_load):
            return False
        self.slots, self.max_load = slots, max_load
        warn(f"heavy-slot: {self.path} changed: slots {slots}, max_load {max_load:g}")
        return True


def setting(value, env: str, default, kind, config: dict | None = None, key: str = ""):
    """The command-line value, else the environment, else the config file, else the default."""
    if value is not None:
        return value
    raw, source = os.environ.get(env, ""), env
    if raw == "" and config and key in config:
        raw, source = config[key], f"config {key}"
    if raw == "":
        return default
    try:
        return kind(raw)
    except (ValueError, argparse.ArgumentTypeError):
        usage_error(f"heavy-slot: {source}={raw!r} is not valid")


def cores() -> int:
    """The machine's CPUs. Not ``os.cpu_count()``: inside a slot Python answers that with the slot's
    width (``PYTHON_CPU_COUNT``), and the load threshold and ``--status`` are about the machine."""
    try:
        count = os.sysconf("SC_NPROCESSORS_ONLN")
    except (AttributeError, OSError, ValueError):
        count = 0
    return count if count > 0 else os.cpu_count() or 1


def default_max_load() -> float:
    """Room for one more slot: the CPU count less the width of a slot."""
    return float(max(1, cores() - SLOT_WIDTH))


def cpu_ticks() -> list[int]:
    """The machine's CPU time since boot in ticks, all CPUs together: idle first, then the busy kinds."""
    if sys.platform == "darwin":
        import ctypes
        lib = ctypes.CDLL(None)
        lib.mach_host_self.restype = ctypes.c_uint32
        info, count = (ctypes.c_uint32 * 4)(), ctypes.c_uint32(4)
        rc = lib.host_statistics(ctypes.c_uint32(lib.mach_host_self()), 3, info, ctypes.byref(count))  # HOST_CPU_LOAD_INFO
        if rc:
            raise OSError(errno.EIO, f"host_statistics: {rc}")
        user, system, idle, nice = info
        return [idle, user, system, nice]
    with open("/proc/stat", encoding="ascii") as stream:
        user, nice, system, idle, iowait, irq, softirq, steal = map(int, stream.readline().split()[1:9])
    return [idle + iowait, user, nice, system, irq, softirq, steal]


class CpuMeter:
    """The load as heavy-slot means it: how many CPUs were busy on average over the last ``window``
    seconds. Not the load average: that also counts threads that wait, on macOS above all background
    work queued for the efficiency cores, and stood at 100 with half of the Studio's CPUs idle
    (ops-meta ``reviews/flaschenhaelse-macs-20261228.md``)."""

    def __init__(self) -> None:
        self.window = WINDOW
        self.readings: list[tuple[float, list[int]]] = []

    def busy(self) -> float | None:
        """None until the readings of this process span ``window`` seconds. Raises OSError or
        ValueError when the ticks cannot be read."""
        now = time.monotonic()
        self.readings.append((now, cpu_ticks()))
        while len(self.readings) > 1 and now - self.readings[1][0] >= self.window:
            self.readings.pop(0)
        since, before = self.readings[0]
        if now - since < self.window:
            return None
        # A counter of the Mach interface has 32 bits.
        idle, *used = ((new - old) % 2**32 for new, old in zip(self.readings[-1][1], before))
        total = idle + sum(used)
        return cores() * sum(used) / total if total else None


METER = CpuMeter()


def gate_state(max_load: float) -> tuple[str, float | None]:
    """``off`` (no threshold), ``open`` (load below it or unreadable) or ``closed``, and the load. Closed
    without a load: still measuring."""
    if not max_load:
        return "off", None
    try:
        load = METER.busy()
    except (OSError, ValueError):
        return "open", None
    return ("open" if load is not None and load < max_load else "closed"), load


def just_taken(paths: list[Path]) -> bool:
    """Whether one of these slots is held since less than the measuring window (the holder line is
    written on admission): the load does not show that command yet."""
    for path in paths:
        try:
            if 0 <= time.time() - path.stat().st_mtime < METER.window and is_held(path):
                return True
        except OSError:
            continue
    return False


def slot_paths(directory: Path, slots: int) -> list[Path]:
    return [directory / f"slot-{k}.lock" for k in range(slots)]


def slot_index(name: str) -> int | None:
    """k of a slot file name ``slot-<k>.lock`` (0 <= k < MAX_SLOTS), else None."""
    match = SLOT_NAME.fullmatch(name)
    return int(match.group(1)) if match and int(match.group(1)) < MAX_SLOTS else None


def above(directory: Path, slots: int) -> list[Path]:
    """The regular slot files of the pool above the first ``slots``: left from a larger count. Nobody
    is admitted to one of them any more, but a command admitted before the count was lowered may
    still hold one: such a slot counts for the load gate (the pool is not idle). Each possible name
    is looked up by itself (at most MAX_SLOTS), so a pool that may be entered but not listed is no
    different; a name that cannot be looked up for another reason than its absence is kept (the
    lock attempt on it then decides)."""
    found = []
    for k in range(slots, MAX_SLOTS):
        path = directory / f"slot-{k}.lock"
        try:
            if stat.S_ISREG(path.lstat().st_mode):
                found.append(path)
        except FileNotFoundError:
            continue
        except OSError:
            found.append(path)
    return found


def open_slot(path: Path, flags: int) -> int:
    # A FIFO must not block open before its type can be checked.
    fd = os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o644)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise OSError(errno.EINVAL, "slot requires a regular file with one link", str(path))
    except BaseException:
        os.close(fd)
        raise
    return fd


def slot_matches(fd: int, path: Path) -> bool:
    """Check that the descriptor still names the pool's regular single-link file."""
    opened = os.fstat(fd)
    try:
        current = path.lstat()
    except FileNotFoundError:
        return False
    return stat.S_ISREG(current.st_mode) and current.st_nlink == 1 and os.path.samestat(opened, current)


def try_acquire(paths: list[Path]) -> tuple[int, Path] | None:
    """Lock the first free usable slot, retry contention or replacement, or raise on storage failure."""

    retry = False
    unavailable = None
    for path in paths:
        try:
            fd = open_slot(path, os.O_RDWR | os.O_CREAT)
        except OSError as exc:
            unavailable = exc
            continue
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            matches = slot_matches(fd, path)
        except BlockingIOError:
            retry = True
        except OSError as exc:
            unavailable = exc
        except BaseException:
            os.close(fd)
            raise
        else:
            if matches:
                return fd, path
            retry = True
        os.close(fd)
    if not retry and unavailable is not None:
        raise unavailable
    return None


def slot_state(path: Path, *, read_holder: bool = False) -> tuple[bool, str]:
    try:
        fd = open_slot(path, os.O_RDONLY)
    except FileNotFoundError:
        return False, ""
    held = False
    line = ""
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            held = True
            if read_holder:
                try:
                    with open(fd, encoding="utf-8", errors="replace", closefd=False) as stream:
                        line = single_line(stream.read(200))
                except OSError:
                    pass  # The lock probe succeeded even if the holder line is unreadable.
        if not slot_matches(fd, path):
            raise OSError(errno.ESTALE, "slot changed during probe", str(path))
        return held, line
    finally:
        os.close(fd)


def is_held(path: Path) -> bool:
    return slot_state(path)[0]


def single_line(text: str) -> str:
    return "".join(char if char.isprintable() else " " for char in text).strip()


def holder(path: Path) -> str:
    """The holder line of a held slot (a free slot's file may still name its last holder)."""

    try:
        return slot_state(path, read_holder=True)[1]
    except OSError:
        return ""


def any_held(paths: list[Path]) -> bool:
    for path in paths:
        try:
            if slot_state(path)[0]:
                return True
        except OSError:
            continue
    return False


def pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True  # exists, owned by someone else
    return True


def process_states(pids: list[int]) -> dict[int, str] | None:
    """The ``ps`` state of each pid in ``pids`` that ``ps`` lists, as its first letter only (the rest of the
    field differs between platforms): ``Z`` exited but not reaped yet, ``T`` stopped (``kill -STOP``,
    Ctrl-Z). None when ``ps`` cannot be asked, or fails and lists none of them (it also exits 1 when
    every pid has ended meanwhile: unknown is the safe reading of that too)."""
    if not pids:
        return {}
    try:
        done = subprocess.run(["ps", "-o", "pid=,stat=", "-p", ",".join(map(str, pids))],
                              capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    found = {}
    for line in done.stdout.splitlines():
        fields = line.split()
        if len(fields) >= 2 and fields[0].isdigit():
            found[int(fields[0])] = fields[1][0]
    return found if found or done.returncode == 0 else None


def waiters(directory: Path, check_states: bool = True) -> list[str]:
    """Holder lines of the callers that wait (``queue``) and are not stopped."""
    return queue(directory, check_states)[0]


def queue(directory: Path, check_states: bool = True) -> tuple[list[str], list[str] | None]:
    """Holder lines of live waiters (entry ``<pid>-<ns>.wait``), as (waiting, stopped); entries whose
    process is gone are removed. A stopped waiter (``ps`` state ``T``) is listed apart: it keeps its
    entry but asks for no slot while it is stopped, so counting it as waiting would overstate the
    demand. A waiter holds no descriptor for its entry, so the registry can never cost a caller its
    admission. ``stopped`` is None when the ``ps`` probe was left out or failed: every live waiter then
    counts as waiting, one that exited but is not reaped yet too (``check_states=False``: the waiting
    message, nothing slow belongs on the retry path)."""
    waiting: list[str] = []
    stopped: list[str] = []
    try:
        entries = sorted((directory / WAITING).glob("*.wait"))
    except OSError:
        return waiting, stopped
    live = []
    for path in entries:
        head = path.name.split("-", 1)[0]
        if not (head.isascii() and head.isdigit()) or not 0 < int(head) < 2**31:
            continue  # not an entry heavy-slot writes
        pid = int(head)
        if pid_alive(pid):
            live.append((pid, path))
        else:
            try:
                path.unlink()
            except OSError:
                pass
    states = process_states([pid for pid, _ in live]) if check_states else None
    known = states is not None
    states = states or {}
    for pid, path in live:
        try:
            if states.get(pid) == "Z":  # exited, not reaped yet: no longer waiting
                path.unlink()
                continue
            fd = open_slot(path, os.O_RDONLY)
        except OSError:
            continue
        try:
            with open(fd, encoding="utf-8", errors="replace", closefd=False) as stream:
                (stopped if states.get(pid) == "T" else waiting).append(single_line(stream.read(200)))
        except OSError:
            pass
        finally:
            os.close(fd)
    return waiting, stopped if known else None


class Turn:
    """Oldest first: whether a caller that arrived at ``arrived`` (``time.time_ns``) has to leave the
    free slots to callers that wait longer. Decided by each caller for itself from the entries in
    ``waiting/``; nobody hands a slot over and no lock is involved, so a mistake costs order or a few
    seconds, never the cap."""

    def __init__(self, directory: Path, arrived: int):
        self.directory, self.me = directory, (arrived, os.getpid())
        self.seen: dict[str, bool] = {}  # the older waiters that held this caller back last time
        self.since = 0.0  # since when these same ones do

    def ahead(self) -> dict[str, bool]:
        """The older waiters that still ask for a slot (entry name -> is it an --exclusive one)."""
        found = {}
        for path in (self.directory / WAITING).glob("*.wait"):
            pid, _, arrived = path.name[:-len(".wait")].partition("-")
            try:
                key = (int(arrived), int(pid))
                if key >= self.me or not 0 < key[1] < 2**31:
                    continue
                fd = open_slot(path, os.O_RDONLY)
            except (OSError, ValueError):
                continue
            try:
                if abs(time.time() - os.fstat(fd).st_mtime) < ENTRY_FRESH and pid_alive(key[1]):
                    line = os.read(fd, 1000).decode("utf-8", "replace").rstrip("\n")
                    found[path.name] = line.endswith(EXCLUSIVE_MARK)
            except OSError:
                pass
            finally:
                os.close(fd)
        return found

    def blocked(self, paths: list[Path], exclusive: bool, max_load: float) -> str | None:
        """The wait reason (WAIT_REASONS) when only older waiters keep this caller from a slot, else
        None: then it tries, and ``take`` says what else is in the way."""
        try:
            ahead = self.ahead()
        except OSError:
            return None
        reason = self.behind(ahead, paths, exclusive, max_load) if ahead else None
        if reason is None:
            self.seen = {}
            return None
        now = time.monotonic()
        if ahead != self.seen:  # one of them was served or gave up: the others get their time again
            self.seen, self.since = ahead, now
        grace = QUEUE_GRACE + QUEUE_STEP * min(len(ahead) - 1, QUEUE_STEPS)
        return reason if now - self.since < grace else None

    def behind(self, ahead: dict[str, bool], paths: list[Path], exclusive: bool, max_load: float) -> str | None:
        states = []
        for path in paths:
            try:
                states.append(slot_state(path)[0])
            except OSError:
                continue  # unusable: nobody gets it
        held = paths + above(self.directory, len(paths))
        if max_load and just_taken(held):
            return None  # the gate's wait, like the next one
        if gate_state(max_load)[0] == "closed":
            if any(states) or any_held(above(self.directory, len(paths))):
                return None  # the gate's wait
            free = min(1, len(states))  # behind a closed gate one slot is eligible (``take_slot``)
        else:
            free = states.count(False)
            if max_load:
                free = min(1, free)  # one admission per measurement (``take_slot``)
        if not free:
            return None
        ordinary = sum(not is_exclusive for is_exclusive in ahead.values())
        if len(ahead) > ordinary and not any_held([self.directory / EXCLUSIVE]):
            # Of the waiting exclusive callers one can start. While an exclusive run is in progress none
            # can, and they hold nobody back.
            if exclusive:
                return "exclusive"
            ordinary += 1
        return "slots" if ordinary >= free else None


def register_waiter(directory: Path, label: str, arrived: int | None = None) -> Path | None:
    """An entry in ``waiting/`` while this caller waits, named after its pid and its arrival
    (``time.time_ns``): its place in the order (``Turn``). Every failure is ignored. Written under a draft name and published by rename, so --status never reads a partial entry."""
    name = f"{os.getpid()}-{time.time_ns() if arrived is None else arrived}"
    draft = directory / WAITING / f".{name}.draft"
    path = directory / WAITING / f"{name}.wait"
    try:
        (directory / WAITING).mkdir(exist_ok=True)
        fd = os.open(draft, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
        try:
            os.write(fd, f"pid {os.getpid()} since {time.strftime('%H:%M:%S')}: {label}\n".encode("utf-8", "replace"))
        finally:
            os.close(fd)
        os.rename(draft, path)
    except OSError:
        try:
            draft.unlink()
        except OSError:
            pass
        return None
    return path


def refresh_waiter(entry: Path | None) -> None:
    """Say that this caller still asks for a slot (``ENTRY_FRESH``)."""
    if entry is not None:
        try:
            os.utime(entry, follow_symlinks=False)
        except OSError:
            pass


def unregister_waiter(entry: Path | None) -> None:
    if entry is not None:
        try:
            entry.unlink()
        except OSError:
            pass


def snapshot(directory: Path, paths: list[Path], max_load: float) -> dict:
    """Load, threshold, slots, holders and waiters of one pool (``--status``; the watchdog heartbeat)."""
    METER.window = STATUS_WINDOW
    try:
        METER.busy()
        time.sleep(STATUS_WINDOW)
        load = METER.busy()
    except (OSError, ValueError):
        load = None
    gate = "off" if not max_load else "open" if load is None or load < max_load else "closed"
    slots = []
    for path in paths:
        try:
            held, line = slot_state(path, read_holder=True)
        except OSError:
            slots.append({"slot": path.name, "state": "unavailable"})
        else:
            slots.append({"slot": path.name, "state": "held" if held else "free", **({"holder": line} if held else {})})
    for path in above(directory, len(paths)):  # held from before the count was lowered: shown while held
        try:
            held, line = slot_state(path, read_holder=True)
        except OSError:
            continue
        if held:
            slots.append({"slot": path.name, "state": "held", "holder": line, "above": True})
    try:
        exclusive = slot_state(directory / EXCLUSIVE, read_holder=True)
    except OSError:
        exclusive = (False, "")
    waiting, stopped = queue(directory)
    return {
        "host": socket.gethostname().split(".")[0],
        "cores": cores(),
        "load1": None if load is None else round(load, 2),  # busy CPUs; the name is from the load average
        "max_load": max_load,
        "gate": gate,
        "slots": len(paths),
        "held": sum(s["state"] == "held" for s in slots),  # every real holder, those above the count too
        # Of ``held``: slots above the count (left from a larger one) that a command still holds.
        "held_above": sum(s["state"] == "held" and s.get("above", False) for s in slots),
        "waiting": len(waiting),
        # Of ``waiting``: --exclusive callers. Only one of them can run at a time.
        "waiting_exclusive": sum(line.endswith(EXCLUSIVE_MARK) for line in waiting),
        # Waiters stopped by a signal (``ps`` state T): not part of ``waiting``, they ask for no slot until
        # continued. None (and ``stopped_waiters`` None) when ``ps`` gave no answer.
        "stopped": None if stopped is None else len(stopped),
        "exclusive": exclusive[1] if exclusive[0] else None,
        "slot_states": slots,
        "waiters": waiting,
        "stopped_waiters": stopped,
    }


def status(directory: Path, paths: list[Path], max_load: float, as_json: bool = False) -> int:
    snap = snapshot(directory, paths, max_load)
    if as_json:
        print(json.dumps(snap, sort_keys=True))
        return 0
    load = "unknown" if snap["load1"] is None else f"{snap['load1']:.2f}"
    print(f"load\t{load}\tmax_load {snap['max_load']:g}\tgate {snap['gate']}\tcores {snap['cores']}")
    for slot in snap["slot_states"]:
        print(f"{slot['slot']}\t{slot['state']}" + (f"\t{slot['holder']}" if "holder" in slot else ""))
    if snap["held_above"]:
        print(f"held_above\t{snap['held_above']}\theld above the count of {snap['slots']}"
              " (slot files left from a larger count)")
    if snap["exclusive"]:
        print(f"exclusive\theld\t{snap['exclusive']}")
    for line in snap["waiters"]:
        print(f"waiting\t{line}")
    if snap["stopped_waiters"] is None:
        print("stopped\tunknown\tps gave no answer: stopped waiters count as waiting")
    for line in snap["stopped_waiters"] or []:
        print(f"stopped\t{line}")
    return 0


def shown_command(command: list[str]) -> str:
    """The command as the admission log keeps it: the value of every ``NAME=value`` word is left out
    (an environment assignment is where a secret would sit), long words and the whole are shortened."""
    words = []
    for word in command[:40]:
        assignment = ASSIGNMENT.match(word)
        if assignment:
            word = word[:assignment.end()] + "..."
        words.append(word if len(word) <= 80 else word[:77] + "...")
    return single_line(" ".join(words))[:400]


def has_acl(fd: int) -> bool:
    """Whether the open file or folder carries a macOS ACL, which can give other accounts access that
    the mode bits do not show. Anything unclear counts as one: no log line is the safe side. Other
    systems: False (a POSIX ACL shows in the group bits, which ``private`` checks)."""
    if sys.platform != "darwin":
        return False
    try:
        import ctypes  # only here: the import takes about two milliseconds
        libc = ctypes.CDLL(None, use_errno=True)
        libc.acl_get_fd_np.restype = ctypes.c_void_p
        libc.acl_get_fd_np.argtypes = [ctypes.c_int, ctypes.c_int]
        libc.acl_free.restype = ctypes.c_int
        libc.acl_free.argtypes = [ctypes.c_void_p]
        ctypes.set_errno(0)
        acl = libc.acl_get_fd_np(fd, ACL_TYPE_EXTENDED)
        if acl:
            libc.acl_free(acl)
            return True
        return ctypes.get_errno() != errno.ENOENT  # ENOENT: no ACL
    except Exception:  # no ctypes, no libc, no such function
        return True


def private(fd: int, info: os.stat_result) -> bool:
    """What the log folder and its files must look like: owned by this user, the mode bits give group
    and others nothing, and no ACL (``has_acl``)."""
    return info.st_uid == os.geteuid() and not stat.S_IMODE(info.st_mode) & 0o077 and not has_acl(fd)


def record_line(event: str, **fields) -> tuple[str, bytes]:
    """One record of the admission log, as its day and its JSON line: time, event, host, pid, agent-run
    name and working directory of this process, and ``fields``."""
    now = time.localtime()
    try:
        cwd = os.getcwd()
    except OSError:
        cwd = ""
    record = {"t": time.strftime("%Y-%m-%dT%H:%M:%S%z", now), "event": event,
              "host": socket.gethostname().split(".")[0], "pid": os.getpid(),
              "run": single_line(os.environ.get("AGENT_RUN_NAME", ""))[:120],
              "cwd": single_line(cwd)[:400], **fields}
    return time.strftime("%Y-%m-%d", now), (json.dumps(record, sort_keys=True) + "\n").encode("ascii")


def end_line(start: bytes, held: float) -> tuple[str, bytes]:
    """The record that closes an admission, as its day and its JSON line: the fields of the admission's
    line ``start``, with the time of the end as ``t``, the admission's own time as ``started`` and the
    seconds in between as ``held_s``."""
    record = json.loads(start)
    now = time.localtime()
    record.update(event="end", started=record.get("t"), t=time.strftime("%Y-%m-%dT%H:%M:%S%z", now),
                  held_s=round(held, 1))
    return time.strftime("%Y-%m-%d", now), (json.dumps(record, sort_keys=True) + "\n").encode("ascii")


def await_end(pid: int) -> None:
    """Return when process ``pid`` has ended: at once when there is no such process (any more). The
    kernel tells (kqueue), so nothing is polled and no pid is asked about twice. OSError when the
    process cannot be watched."""
    queue = select.kqueue()
    try:
        try:
            queue.control([select.kevent(pid, select.KQ_FILTER_PROC, select.KQ_EV_ADD, select.KQ_NOTE_EXIT)], 0)
        except ProcessLookupError:
            return
        queue.control(None, 1)
    finally:
        queue.close()


def log_end(directory: Path, pool: os.stat_result, command: int, start: bytes, admitted: float,
            locks: list[int] = ()) -> None:
    """Wait until the command (process ``command``, admitted at ``admitted`` on the monotonic clock) has
    ended, then close the lock descriptors ``locks`` (the slot is free unless a child of the command
    still holds one) and append the end line to the log. The work of the second detached process of an admission
    (``note``). No alarm runs while it waits, a command may run for hours; writing the end line has
    LOG_WRITER_LIMIT seconds like every line. For those hours it leaves the caller's working directory,
    so that it keeps no folder or volume busy that the command itself has left, unless the pool is
    given by a relative path: then that directory is where the pool is found."""
    if directory.is_absolute():
        os.chdir("/")
    await_end(command)
    held = time.monotonic() - admitted
    for fd in locks:  # before the log, which may hang
        os.close(fd)
    end_after(LOG_WRITER_LIMIT)
    write_line(directory, pool, *end_line(start, held))


def log_folder(directory: Path, pool: os.stat_result) -> int | None:
    """The log folder of the pool ``pool`` as an open descriptor, or None when it is not to be used.

    ``pool`` is what ``directory`` named when the line was built. The writer opens ``directory`` some
    milliseconds later: when that is another directory by then (a symlink in the path was pointed
    elsewhere), nothing is created or written anywhere. The folder is created and opened below the
    descriptor that was checked, so no later change of the path matters.

    The lines name working directories and command lines, so the log is kept like a shell history
    file: the folder is created with mode 700, and nothing in it is written unless it is private
    (``private``)."""
    try:
        base = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    except OSError:
        return None
    try:
        if not os.path.samestat(os.fstat(base), pool):
            return None
        try:
            os.mkdir(LOG, 0o700, dir_fd=base)
        except FileExistsError:
            pass
        folder = os.open(LOG, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=base)
    except OSError:
        return None
    finally:
        os.close(base)
    try:
        if private(folder, os.fstat(folder)):
            return folder
    except OSError:
        pass
    os.close(folder)
    return None


def write_line(directory: Path, pool: os.stat_result, day: str, line: bytes) -> None:
    """Append ``line`` to the admission log ``log/<day>.jsonl`` of the pool ``pool`` (``log_folder``),
    created with mode 600. Only a regular file that is private (``private``) and has one link is
    written to; any other is left as it is. Every failure is ignored. The work of the detached writer
    (``note``); the writers of several admissions may run at the same moment."""
    folder = log_folder(directory, pool)
    if folder is None:
        return
    try:
        # O_NONBLOCK: a FIFO under that name must not block the open.
        flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK
        try:
            fd = os.open(day + ".jsonl", flags, 0o600, dir_fd=folder)
        except FileNotFoundError:
            # macOS: of several processes that create one file below a folder descriptor at the same
            # moment, all but one are told that there is no such file. It is there on the next try.
            fd = os.open(day + ".jsonl", flags, 0o600, dir_fd=folder)
        try:
            info = os.fstat(fd)
            # A second link would put the record under another name too.
            if stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and private(fd, info):
                os.write(fd, line)
        finally:
            os.close(fd)
    except OSError:
        pass
    finally:
        os.close(folder)


def end_after(seconds: int) -> None:
    """Let SIGALRM end this process after ``seconds``, whatever the caller did with that signal."""
    signal.signal(signal.SIGALRM, signal.SIG_DFL)
    signal.pthread_sigmask(signal.SIG_UNBLOCK, [signal.SIGALRM])
    signal.alarm(seconds)


def detach(keep: list[int] = ()) -> None:
    """Give up everything this process inherited: close every descriptor (the caller's pipes and
    terminal, the slot locks except those in ``keep``, all above 2) and put /dev/null on the standard ones. Raises OSError when the descriptors
    cannot be listed: then nobody can say that all of them are closed."""
    for fd in [int(name) for name in os.listdir("/dev/fd")]:
        if fd in keep:
            continue
        try:
            os.close(fd)
        except OSError:
            pass
    null = os.open(os.devnull, os.O_RDWR)
    for fd in (0, 1, 2):
        if fd != null:
            os.dup2(null, fd)
    if null > 2:
        os.close(null)


def leave_group() -> None:
    """Move the process that waits for the end of the command into a session of its own, so that a
    kill of the command's process group (SIGKILL from a tool or a sandbox that cleans up after the
    command) does not take it along: it still sees the command end and writes the end line, then
    goes. Not possible (a sandbox refuses it): it stays in the group as before."""
    try:
        os.setsid()
    except OSError:
        pass


def note(directory: Path, event: str, locks: list[int] = (), **fields) -> None:
    """Record an admission or a give-up in the admission log (macOS only) without waiting for the log.

    The line is built here, and a detached process appends it (``write_line``): a first child gives
    up everything it inherited (``detach``), starts the writer and exits, and the caller waits only
    for that child. So the writer holds no slot lock and none of the caller's pipes, and it is an
    orphan. On macOS an orphan belongs to launchd, so the command that this process becomes never
    sees it. Elsewhere it can come back to the caller and be a child of the command (process 1 of a
    container, a Linux child subreaper), and asking the kernel about that is a system call a
    sandbox may answer with a signal: no log there.

    For an admission the first child starts a second process beside the writer, detached like it:
    it waits until the command has ended and appends the end line (``log_end``). The caller is
    the process that becomes the command, so its pid is the command's. That process does not wait
    for the writer, so a line that is slow to write neither delays the end line nor counts as time
    the command ran. Asleep in the kernel meanwhile, it costs a process and no CPU. It also keeps
    the admission's lock descriptors ``locks`` open until then: a command that closes what it
    inherited (ssh does, and its slot was free at once) keeps its slot all the same.

    Both find the pool by its path again, so the caller notes which directory that path names now
    (one ``stat``), and they write below that directory or not at all.

    A log that hangs costs that line and nothing else: an alarm ends the first child, and each of
    the two processes while it writes, after LOG_WRITER_LIMIT seconds (SIGALRM). The first child and
    the writer stay in the caller's process group, and a kill of that group ends them at once. What
    ends the group politely (GROUP_SIGNALS) they let pass, from the first child on, so a run that is
    cut off has both of its lines; the writer is done within its time limit. The process that waits
    for the end leaves the group (``leave_group``): a kill of the whole group (Codex cleans up the
    group of a command it ran this way; 102 of 197 Codex runs on 2026-12-10 to 15 had no end line)
    ends the command, and the end line is written all the same. It goes as soon as the command has
    gone. No process to be had, or no list of the descriptors the first child
    inherited: no line."""
    if sys.platform != "darwin":
        return
    caller = os.getpid()
    try:
        admitted = time.monotonic()
        day, line = record_line(event, **fields)
        pool = os.stat(directory)
        child = os.fork()
        if child:
            os.waitpid(child, 0)
        else:
            end_after(LOG_WRITER_LIMIT)
            detach(locks)
            for name in GROUP_SIGNALS:
                signal.signal(getattr(signal, name), signal.SIG_IGN)
            if os.fork() == 0:
                end_after(LOG_WRITER_LIMIT)
                for fd in locks:
                    os.close(fd)
                write_line(directory, pool, day, line)
            elif event == "start" and os.fork() == 0:
                leave_group()
                log_end(directory, pool, caller, line, admitted, locks)
    except Exception:  # information only: whatever goes wrong here must not stop the command
        pass
    finally:
        if os.getpid() != caller:
            os._exit(0)  # the first child and the detached processes end here, whatever happened


def who(record: dict) -> str:
    """Whose admission: the agent-run name, else the ``ws-*`` folder of the working directory, else its
    last part."""
    run = record.get("run")
    if isinstance(run, str) and run:
        return run[:120]
    cwd = record.get("cwd")
    parts = [part for part in cwd.split("/") if part] if isinstance(cwd, str) else []
    for part in parts:
        if part.startswith("ws-"):
            return part[:120]
    return parts[-1][:120] if parts else "unknown"


def seconds(value) -> float:
    """A wait from a log line: 0 for anything that is not a finite number of at least 0, at most a year."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0.0
    try:
        number = float(value)
    except OverflowError:
        return 0.0
    return min(number, 366 * 86400.0) if math.isfinite(number) and number >= 0 else 0.0


def salvage(line: str) -> list:
    """The JSON values that start with ``{"`` inside a line that is not JSON as a whole. A write that
    was cut short (disk full) leaves a record without its newline, and the next record follows on the
    same line: this finds every whole record of such a line, the cut one too when only its newline is
    missing. Each start is tried on the RECORD_MAX characters behind it, so a line of any length costs
    time in proportion to its length."""
    found = []
    index = line.find('{"')
    while index >= 0:
        try:
            value, length = DECODER.raw_decode(line[index:index + RECORD_MAX])
        except (ValueError, RecursionError):
            length = 1
        else:
            found.append(value)
        index = line.find('{"', index + length)
    return found


def day_records(path: Path) -> list[dict] | None:
    """The JSON objects of one day file; None when it is not a readable regular file."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return None
    records = []
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        with open(fd, encoding="utf-8", errors="replace", closefd=False) as stream:
            for line in stream:
                try:
                    values = [json.loads(line)]
                except (ValueError, RecursionError):
                    values = salvage(line)
                records.extend(value for value in values if isinstance(value, dict))
    except OSError:
        return None
    finally:
        os.close(fd)
    return records


def summary(directory: Path, days: int) -> list[dict]:
    """Per day with a readable log file (newest first): admissions, give-ups, the median and the longest
    wait of the admissions, all waiting of the day (give-ups included) in all and per reason
    (WAIT_REASONS, and ``unknown`` for lines that do not split their wait up), admissions per run, and of the
    commands that ended that day their number and the time between admission and end, in all and per
    run."""
    out = []
    today = datetime.date.today()
    for back in range(days):
        day = (today - datetime.timedelta(days=back)).isoformat()
        records = day_records(directory / LOG / f"{day}.jsonl")
        if records is None:
            continue
        admitted = [record for record in records if record.get("event") == "start"]
        waits = sorted(seconds(record.get("waited_s")) for record in admitted)
        lost = [seconds(record.get("waited_s")) for record in records if record.get("event") == "gave_up"]
        by_run = {}
        for record in admitted:
            by_run[who(record)] = by_run.get(who(record), 0) + 1
        by_reason = dict.fromkeys(WAIT_REASONS + ("unknown",), 0.0)
        for record in admitted + [record for record in records if record.get("event") == "gave_up"]:
            parts = record.get("waited_by")
            if isinstance(parts, dict) and parts:  # lines from before 2026-12-10 have none
                for name in WAIT_REASONS:
                    by_reason[name] += seconds(parts.get(name))
            else:
                by_reason["unknown"] += seconds(record.get("waited_s"))
        ended = [record for record in records if record.get("event") == "end"]
        held = {}
        for record in ended:
            held[who(record)] = held.get(who(record), 0.0) + seconds(record.get("held_s"))
        out.append({"day": day, "runs": len(waits), "gave_up": len(lost),
                    "wait_median_s": round(statistics.median(waits), 1) if waits else 0.0,
                    "wait_max_s": round(waits[-1], 1) if waits else 0.0,
                    "waited_s": round(sum(waits) + sum(lost), 1),
                    "waited_by_s": {name: round(value, 1) for name, value in by_reason.items()},
                    "by_run": by_run,
                    "ended": len(ended), "held_s": round(sum(held.values()), 1),
                    "held_by_run": {name: round(value, 1) for name, value in held.items()}})
    return out


def top_five(values: dict, shown) -> str:
    """The five names with the largest values, each with ``shown(value)``, and how many more there are."""
    top = sorted(values.items(), key=lambda item: (-item[1], item[0]))
    text = ", ".join(f"{single_line(name)[:40]} {shown(value)}" for name, value in top[:5])
    return text + (f", +{len(top) - 5} more" if len(top) > 5 else "")


def stats(directory: Path, days: int, as_json: bool = False) -> int:
    """``--stats``: the admission log of the last ``days`` days, one line (or object) per day."""
    rows = summary(directory, days)
    if as_json:
        print(json.dumps({"host": socket.gethostname().split(".")[0], "days": rows}, sort_keys=True))
        return 0
    print("day\truns\tgave_up\twait_median_s\twait_max_s\twaited_h\theld_h\tmost admissions\tmost slot time\t"
          "waited by reason")
    for row in rows:
        reasons = ", ".join(f"{name} {value / 60:.1f} min" for name, value in row["waited_by_s"].items() if value)
        print(f"{row['day']}\t{row['runs']}\t{row['gave_up']}\t{row['wait_median_s']:.0f}\t"
              f"{row['wait_max_s']:.0f}\t{row['waited_s'] / 3600:.1f}\t{row['held_s'] / 3600:.1f}\t"
              f"{top_five(row['by_run'], str)}\t"
              f"{top_five(row['held_by_run'], lambda held: f'{held / 3600:.1f} h')}\t{reasons or '-'}")
    return 0


def inherited_slot_fd(path: Path) -> int | None:
    try:
        fd = int(os.environ.get("HEAVY_SLOT_HELD_FD", ""))
        if fd <= 2:
            return None
        if not slot_matches(fd, path):
            return None
        # A separately opened descriptor to the same inode does not share an existing lock.
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return fd if slot_matches(fd, path) else None
    except (OSError, ValueError, OverflowError):
        return None


def become(command: list[str], held: str, pool: str | None = None, fd: int | None = None,
           extra: list[int] = (), width: bool = False) -> int:
    """Replace this process with ``command`` (returns only when it cannot be started). ``extra``: further
    lock descriptors the command keeps (--exclusive: the exclusive lock).
    ``width``: tell the command that it has SLOT_WIDTH CPUs, where the caller did not say otherwise."""

    for keep in ([fd] if fd is not None else []) + list(extra):
        try:
            os.set_inheritable(keep, True)
        except OSError as exc:
            warn(f"heavy-slot: cannot run {command[0]}: cannot preserve slot lock: {exc}")
            return EX_NOEXEC
    os.environ["HEAVY_SLOT_HELD"] = held
    if pool is None:
        os.environ.pop("HEAVY_SLOT_HELD_DIR", None)
        os.environ.pop("HEAVY_SLOT_HELD_FD", None)
    else:
        os.environ["HEAVY_SLOT_HELD_DIR"] = pool
        os.environ["HEAVY_SLOT_HELD_FD"] = str(fd)
    if width:
        for name in WIDTH_ENV:
            os.environ.setdefault(name, str(SLOT_WIDTH))  # a value the caller set, also an empty one, stays
    for stream in (sys.stdout, sys.stderr):  # None when the caller closed that descriptor
        if stream is not None:
            try:
                stream.flush()
            except (OSError, ValueError):
                pass
    # Python ignores SIGPIPE and SIGXFSZ, and exec keeps ignored dispositions: restore the defaults
    # the command would have had without heavy-slot.
    restore = {}
    for name in ("SIGPIPE", "SIGXFSZ"):
        if hasattr(signal, name):
            restore[name] = signal.signal(getattr(signal, name), signal.SIG_DFL)
    try:
        os.execvp(command[0], command)
    except OSError as exc:
        for name, handler in restore.items():  # back to Python's own, so the diagnostic cannot die of SIGPIPE
            signal.signal(getattr(signal, name), handler)
        warn(f"heavy-slot: cannot run {command[0]}: {exc}")
    return EX_NOEXEC


def warn(text: str) -> None:
    """One line straight to fd 2: no Python buffer is left that could fail at exit and change the code."""

    try:
        os.write(2, (text + "\n").encode("utf-8", "backslashreplace"))
    except OSError:
        pass


def park(fd: int) -> int | None:
    """A duplicate of ``fd`` (sharing its lock) on fd >= LOCK_FD_MIN, else on the highest free fd > 2."""

    soft = resource.getrlimit(resource.RLIMIT_NOFILE)[0]
    top = LOCK_FD_MIN if soft == resource.RLIM_INFINITY else min(LOCK_FD_MIN, soft - 1)
    for start in [LOCK_FD_MIN] + list(range(top, 2, -1)):
        try:
            return fcntl.fcntl(fd, fcntl.F_DUPFD, start)
        except OSError:
            continue
    return None


def unguarded(command: list[str], reason: str) -> int:
    """The slot directory is unusable (e.g. not writable in a sandbox): run without a slot.

    The cap is a load brake, not a correctness guard; a worker that could not run its tests at all
    would be worse. The warning names the cause so the runner configuration can be fixed."""

    warn(f"heavy-slot: WARNING {reason}; running WITHOUT a slot")
    return become(command, UNGUARDED)


def release(held: list[tuple[int, Path]]) -> None:
    """Give the locks back, also when the process that waits for the command's end has a copy of the
    descriptors (``note``; the command could not be started)."""
    for fd, _ in held:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass
        os.close(fd)
    held.clear()


def rounded(waited_by: dict[str, float]) -> dict[str, float]:
    """The seconds per reason of a log line, to a tenth."""
    return {name: round(value, 1) for name, value in waited_by.items()}


def take(paths: list[Path], directory: Path, exclusive: bool, max_load: float,
         mine: list[tuple[int, Path]]) -> str | None:
    """One acquisition attempt. Adds what it locked to ``mine``: for --exclusive the pool's exclusive
    lock, then for every caller one slot. None once done, else what holds the caller back
    (WAIT_REASONS), and ``mine`` is empty again, so a caller that waits holds no lock: ``exclusive``
    (another exclusive run has the exclusive lock), ``load`` (the load gate is closed or still
    measuring and the pool busy, or a slot was just taken) or ``slots`` (no free slot). Raises OSError when the pool cannot be used (the caller
    releases ``mine`` and runs unguarded)."""

    if exclusive:
        got = try_acquire([directory / EXCLUSIVE])
        if not got:
            return "exclusive"
        mine.append(got)
    # One caller at a time: two at the same moment would both find that no slot was just taken.
    admission = lock_admission(directory) if max_load else None
    try:
        blocked = take_slot(paths, directory, max_load, mine)
    finally:
        if admission:
            os.close(admission[0])
    if blocked:
        release(mine)
    return blocked


def lock_admission(directory: Path) -> tuple[int, Path] | None:
    """The admission lock. None when the file cannot be used or its holder does not let go (it was
    stopped): the caller goes on without it, and at worst two start in one measurement."""
    end = time.monotonic() + ADMISSION_WAIT
    while True:
        try:
            got = try_acquire([directory / ADMISSION])
        except OSError:
            return None
        if got or time.monotonic() >= end:
            return got
        time.sleep(0.01)


def take_slot(paths: list[Path], directory: Path, max_load: float,
              mine: list[tuple[int, Path]]) -> str | None:
    """The slot of one acquisition attempt (``take``): added to ``mine``, else ``load`` or ``slots``."""

    candidates = paths
    gated = gate_state(max_load)[0] == "closed"
    if not gated and max_load and just_taken(paths + above(directory, len(paths))):
        return "load"  # one admission per measurement: else every waiter would take the same idle CPUs
    if gated:
        if any_held(paths + above(directory, len(paths))):
            return "load"  # above max_load only an idle pool admits (else the queue could starve)
        # One admission at a time while the gate is closed: everyone competes for the same slot,
        # the first usable one, so two callers that both saw an idle pool cannot both start.
        candidates = []
        for path in paths:
            try:
                os.close(open_slot(path, os.O_RDWR | os.O_CREAT))
            except OSError:
                continue
            candidates = [path]
            break
    got = try_acquire(candidates or paths)
    if not got:
        # Behind a closed gate only one slot is eligible: losing it to another caller is the gate's.
        return "load" if gated and candidates else "slots"
    mine.append(got)
    try:
        os.utime(got[0])  # for ``just_taken`` of the next caller; the holder line is written later
    except OSError:
        pass
    return None


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    config_path = Path(os.environ.get("HEAVY_SLOT_CONFIG") or DEFAULT_CONFIG).expanduser()
    signature = config_signature(config_path)  # before the read: a change during it is seen while waiting
    config = read_config(config_path)
    slots = setting(args.slots, "HEAVY_SLOTS", DEFAULT_SLOTS, slot_count, config, "slots")
    max_wait = setting(args.max_wait, "HEAVY_SLOT_MAX_WAIT", DEFAULT_MAX_WAIT, nonnegative_finite_float)
    max_load = setting(args.max_load, "HEAVY_SLOT_MAX_LOAD", default_max_load(),
                       nonnegative_finite_float, config, "max_load")
    directory = Path(setting(args.dir, "HEAVY_SLOT_DIR", DEFAULT_DIR, str)).expanduser()
    if args.status and args.stats is not None:
        warn("heavy-slot: --status and --stats do not go together")
        return EX_USAGE
    if args.json and not args.status and args.stats is None:
        warn("heavy-slot: --json needs --status or --stats")
        return EX_USAGE
    if args.stats is not None:
        return stats(directory, args.stats, args.json)
    if not args.status and not command:
        warn("heavy-slot: no command (usage: heavy-slot [options] -- COMMAND [ARGS...])")
        return EX_USAGE
    paths = slot_paths(directory, slots)
    if args.status:
        return status(directory, paths, max_load, args.json)
    pool = os.path.realpath(directory)
    held = os.environ.get("HEAVY_SLOT_HELD")
    if args.exclusive and os.environ.get("HEAVY_SLOT_HELD_DIR") == pool:
        # Inside an exclusive command of this pool the call would wait for its own parent's exclusive
        # lock, inside an ordinary one for a second slot while its parent keeps the first.
        warn("heavy-slot: --exclusive inside a heavy-slot command of the same pool; give the outer "
             "command --exclusive and run this one directly")
        return EX_USAGE
    if held and os.environ.get("HEAVY_SLOT_HELD_DIR") == pool:
        path = directory / held
        if slot_index(held) is not None:  # also a slot above a count lowered since the outer admission
            fd = inherited_slot_fd(path)
            if fd is not None:
                return become(command, path.name, pool, fd)
    try:
        directory.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return unguarded(command, f"cannot create {directory}: {exc}")

    label = single_line((args.label or os.path.basename(command[0]))[:120])
    if args.exclusive:
        label = label[:120 - len(EXCLUSIVE_MARK)] + EXCLUSIVE_MARK
    # Use the full budget if dividing a tiny positive wait rounds down to zero.
    interval = min(POLL, max_wait / 4 or max_wait) if max_wait else POLL
    if max_wait:
        METER.window = min(WINDOW, max_wait / 2)  # a short wait must be able to end in an admission
    started = time.monotonic()
    arrived = time.time_ns()
    turn = Turn(directory, arrived)
    # Seconds of waiting per reason (WAIT_REASONS): the time from one attempt to the next counts for
    # the reason the earlier one gave. In the start and gave_up lines of the log.
    waited_by = dict.fromkeys(WAIT_REASONS, 0.0)
    reason = None
    attempted = started
    announced = False
    waiter = None
    mine: list[tuple[int, Path]] = []
    followed = FollowedConfig(config_path, signature, slots, max_load,
                              follow_slots=args.slots is None and os.environ.get("HEAVY_SLOTS", "") == "",
                              follow_load=args.max_load is None and os.environ.get("HEAVY_SLOT_MAX_LOAD", "") == "")
    try:
        while True:
            refresh_waiter(waiter)
            try:
                behind = turn.blocked(paths, args.exclusive, max_load)
                blocked = behind or take(paths, directory, args.exclusive, max_load, mine)
            except OSError as exc:
                release(mine)
                now = time.monotonic()
                if reason is not None:
                    waited_by[reason] += now - attempted
                waited = now - started
                if max_wait and waited > max_wait:
                    warn(f"heavy-slot: no slot after {waited:.0f} s; not run: {label}")
                    note(directory, "gave_up", waited_s=round(waited, 1), waited_by=rounded(waited_by),
                         label=label, cmd=shown_command(command), exclusive=args.exclusive)
                    return EX_TEMPFAIL
                unregister_waiter(waiter)  # the command replaces this process: no waiter entry may stay
                waiter = None
                return unguarded(command, f"cannot use {directory}: {exc}")
            now = time.monotonic()
            if reason is not None:
                waited_by[reason] += now - attempted
            attempted, reason = now, blocked
            waited = now - started
            done = blocked is None
            if done and max_wait and waited > max_wait:
                release(mine)  # acquired, but only after the deadline: too late
                done = False
            if done:
                break
            if max_wait and waited >= max_wait:
                release(mine)
                warn(f"heavy-slot: no free slot after {waited:.0f} s; not run: {label}")
                note(directory, "gave_up", waited_s=round(waited, 1), waited_by=rounded(waited_by),
                     label=label, cmd=shown_command(command), exclusive=args.exclusive)
                return EX_TEMPFAIL
            gate, load = gate_state(max_load)
            measuring = blocked == "load" and gate == "closed" and load is None  # nothing to say yet
            if not announced and not measuring:
                holders = "; ".join(h for h in (holder(p) for p in paths) if h)
                why = ("older callers first" if behind
                       else "exclusive run" if blocked == "exclusive"
                       else f"load {load:.2f} >= max_load {max_load:g}" if blocked == "load" and gate == "closed"
                       else "a slot was just taken" if blocked == "load"
                       else "no free slot")
                warn(f"heavy-slot: {why}, waiting (holders: {holders or 'unknown'})")
                others = len(waiters(directory, check_states=False))
                warn(f"heavy-slot: {others} other caller(s) waiting. The wait counts against "
                     "every time limit around this call: put a limit inside (heavy-slot -- timeout SECONDS "
                     "COMMAND) and start a long run in the background")
                waiter = register_waiter(directory, label, arrived)
                announced = True
            if max_wait:
                remaining = max_wait - (time.monotonic() - started)
                if remaining > 0:
                    time.sleep(min(interval, remaining))
            else:
                time.sleep(interval)
            if followed.changed():
                slots, max_load = followed.slots, followed.max_load
                paths = slot_paths(directory, slots)
    finally:
        unregister_waiter(waiter)
    # First move the locks off standard descriptors they may have taken (a closed stdin/stdout/stderr),
    # before anything is written, so no diagnostic or command output can land in a lock file.
    parked = []
    for index, (fd, path) in enumerate(mine):
        high = park(fd)
        if high is None and fd <= 2:
            release(parked)  # gives the slots back; a closed standard stream stays closed
            release(mine[index:])
            return unguarded(command, "no free descriptor above 2 for the lock")
        if high is None:
            high = fd
        else:
            os.close(fd)  # a closed standard stream the lock file had taken stays closed
        parked.append((high, path))
    line = f"pid {os.getpid()} since {time.strftime('%H:%M:%S')}: {label}\n"
    for high, _ in parked:
        try:  # the holder line is only information: failing to write it must not stop the command
            os.ftruncate(high, 0)
            os.write(high, line.encode("utf-8", "backslashreplace"))
        except OSError:
            pass
    slot_fds = [(fd, path) for fd, path in parked if path.name != EXCLUSIVE]
    fd, path = slot_fds[0]
    waited = time.monotonic() - started
    if announced:
        warn(f"heavy-slot: got {path.name} after {waited:.0f} s")
    note(directory, "start", locks=[f for f, _ in parked], slot=path.name, waited_s=round(waited, 1),
         waited_by=rounded(waited_by), label=label, cmd=shown_command(command), exclusive=args.exclusive)
    try:
        # One slot is SLOT_WIDTH CPUs wide, for an exclusive run too.
        return become(command, path.name, pool, fd, extra=[f for f, _ in parked if f != fd], width=True)
    finally:
        release(parked)


if __name__ == "__main__":
    raise SystemExit(main())
