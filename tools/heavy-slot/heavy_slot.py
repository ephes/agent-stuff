"""heavy-slot: run a heavy command (full test suite, cold build) only while one of N shared slots is free.

Every worker on a machine (Codex jobs, merge clerks, Claude workers) wraps its heavy steps in
``heavy-slot -- <command>``. The slots are ``slot-<k>.lock`` files in one shared directory. heavy-slot
takes a free one with ``flock`` and then *becomes* the command (``exec``), passing the locked file
descriptor on. The command therefore has heavy-slot's pid, gets every signal directly and exits with
its own status, and the slot stays taken as long as any process holding that descriptor lives (the
command and the children it starts without closing inherited descriptors). The kernel releases the
lock when the last of them exits in any way, so a slot can never stay stale. A command that is already
inside a slot can run at once when it requests the same pool and still holds the slot descriptor.

Load gate: a slot is only taken while the host's 1-minute load average is below ``max_load`` (per-host
config file, default: the CPU count), except when no slot of the pool is held at all (the load then does
not come from heavy steps, and holding back would only starve the queue). ``--exclusive`` (load tests)
takes the pool's exclusive lock and then every slot, so no other heavy step runs beside it. Waiters
register in ``waiting/``, so ``--status`` (and ``--status --json`` for the watchdog heartbeat) shows the
queue next to the load and the threshold.

Python 3 stdlib only (3.9+). See README.md.
"""

from __future__ import annotations

import argparse
import errno
import json
import fcntl
import math
import os
import resource
import signal
import socket
import stat
import subprocess
import sys
import time
from pathlib import Path

DEFAULT_DIR = "~/.cache/heavy-slot"
DEFAULT_CONFIG = "~/.config/heavy-slot/config"
WAITING = "waiting"  # waiter registry (one locked file per waiting caller)
EXCLUSIVE = "exclusive.lock"  # serializes --exclusive callers (their own pool of one)
DEFAULT_SLOTS = 3
MAX_SLOTS = 64
DEFAULT_MAX_WAIT = 7200.0
POLL = 2.0
EX_TEMPFAIL = 75  # no slot within --max-wait
EX_USAGE = 2
EX_NOEXEC = 127
LOCK_FD_MIN = 200  # the inherited lock lives on a high descriptor, out of the way of `exec 3>&1` & co.
UNGUARDED = "none"


def slot_count(text: str) -> int:
    value = int(text)
    if not 1 <= value <= MAX_SLOTS:
        raise argparse.ArgumentTypeError(f"must be between 1 and {MAX_SLOTS}")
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
                   help="take a slot only while the 1-minute load average is below this (unless no slot is "
                        "held); 0 disables the gate (HEAVY_SLOT_MAX_LOAD, config max_load, default: CPU count)")
    p.add_argument("--exclusive", action="store_true",
                   help="hold every slot of the pool (load tests): no other heavy step runs beside COMMAND")
    p.add_argument("--label", default="", help="shown to waiting callers (default: executable basename)")
    p.add_argument("--status", action="store_true",
                   help="show load, threshold, slots, holders and waiters, then exit")
    p.add_argument("--json", action="store_true", help="with --status: one JSON object")
    p.add_argument("command", nargs=argparse.REMAINDER, help="-- COMMAND [ARGS...]")
    return p


def usage_error(text: str):
    warn(text)
    raise SystemExit(EX_USAGE)


def read_config(path: Path) -> dict[str, str]:
    """``key = value`` lines of the per-host config file (``#`` comments). A missing or unreadable file
    is no config; an unknown key is a usage error (a typo must not silently fall back to defaults)."""

    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeDecodeError) as exc:
        warn(f"heavy-slot: WARNING cannot read {path}: {exc}; using defaults")
        return {}
    values = {}
    for number, raw in enumerate(text.splitlines(), 1):
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        key, sep, value = (part.strip() for part in line.partition("="))
        if not sep or key not in ("slots", "max_load") or not value:
            usage_error(f"heavy-slot: {path}:{number}: expected 'slots = N' or 'max_load = LOAD'")
        values[key] = value
    return values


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


def load1() -> float | None:
    try:
        return os.getloadavg()[0]
    except (OSError, AttributeError):
        return None


def gate_state(max_load: float) -> tuple[str, float | None]:
    """``off`` (no threshold), ``open`` (load below it or unreadable) or ``closed``, and the load."""
    load = load1()
    if not max_load:
        return "off", load
    return ("open" if load is None or load < max_load else "closed"), load


def slot_paths(directory: Path, slots: int) -> list[Path]:
    return [directory / f"slot-{k}.lock" for k in range(slots)]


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


def zombies(pids: list[int]) -> set[int]:
    """The pids among ``pids`` that have exited but are not reaped yet (``ps`` state Z); empty when ``ps``
    cannot tell."""
    if not pids:
        return set()
    try:
        out = subprocess.run(["ps", "-o", "pid=,stat=", "-p", ",".join(map(str, pids))],
                             capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return set()
    found = set()
    for line in out.splitlines():
        fields = line.split()
        if len(fields) >= 2 and fields[0].isdigit() and fields[1].startswith("Z"):
            found.add(int(fields[0]))
    return found


def waiters(directory: Path, check_zombies: bool = True) -> list[str]:
    """Holder lines of live waiters (entry ``<pid>-<ns>.wait``); entries whose process is gone are removed.
    A waiter holds no descriptor for its entry, so the registry can never cost a caller its admission.
    ``check_zombies=False`` leaves out the ``ps`` probe for waiters that exited but are not reaped yet
    (the waiting message: nothing slow belongs on the retry path)."""
    lines = []
    try:
        entries = sorted((directory / WAITING).glob("*.wait"))
    except OSError:
        return lines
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
    dead = zombies([pid for pid, _ in live]) if check_zombies else set()
    for pid, path in live:
        try:
            if pid in dead:  # exited, not reaped yet: no longer waiting
                path.unlink()
                continue
            fd = open_slot(path, os.O_RDONLY)
        except OSError:
            continue
        try:
            with open(fd, encoding="utf-8", errors="replace", closefd=False) as stream:
                lines.append(single_line(stream.read(200)))
        except OSError:
            pass
        finally:
            os.close(fd)
    return lines


def register_waiter(directory: Path, label: str) -> Path | None:
    """An entry in ``waiting/`` while this caller waits (information only: every failure is ignored).
    Written under a draft name and published by rename, so --status never reads a partial entry."""
    name = f"{os.getpid()}-{time.time_ns()}"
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


def unregister_waiter(entry: Path | None) -> None:
    if entry is not None:
        try:
            entry.unlink()
        except OSError:
            pass


def snapshot(directory: Path, paths: list[Path], max_load: float) -> dict:
    """Load, threshold, slots, holders and waiters of one pool (``--status``; the watchdog heartbeat)."""
    gate, load = gate_state(max_load)
    slots = []
    for path in paths:
        try:
            held, line = slot_state(path, read_holder=True)
        except OSError:
            slots.append({"slot": path.name, "state": "unavailable"})
        else:
            slots.append({"slot": path.name, "state": "held" if held else "free", **({"holder": line} if held else {})})
    try:
        exclusive = slot_state(directory / EXCLUSIVE, read_holder=True)
    except OSError:
        exclusive = (False, "")
    waiting = waiters(directory)
    return {
        "host": socket.gethostname().split(".")[0],
        "cores": os.cpu_count() or 1,
        "load1": None if load is None else round(load, 2),
        "max_load": max_load,
        "gate": gate,
        "slots": len(paths),
        "held": sum(s["state"] == "held" for s in slots),
        "waiting": len(waiting),
        "exclusive": exclusive[1] if exclusive[0] else None,
        "slot_states": slots,
        "waiters": waiting,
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
    if snap["exclusive"]:
        print(f"exclusive\theld\t{snap['exclusive']}")
    for line in snap["waiters"]:
        print(f"waiting\t{line}")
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
           extra: list[int] = ()) -> int:
    """Replace this process with ``command`` (returns only when it cannot be started). ``extra``: further
    lock descriptors the command keeps (--exclusive: the exclusive lock and the other slots)."""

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
    for fd, _ in held:
        os.close(fd)
    held.clear()


def draining(directory: Path) -> bool:
    """An exclusive caller holds ``exclusive.lock`` (it drains the pool or runs). Probed by name each time
    (a replaced file is seen); a probe that fails for any reason counts as free (fail-open: the cap is a
    load brake, an unusable part of the pool never stops a command)."""
    try:
        return slot_state(directory / EXCLUSIVE)[0]
    except OSError:
        return False


def take(paths: list[Path], directory: Path, exclusive: bool, max_load: float,
         mine: list[tuple[int, Path]]) -> bool:
    """One acquisition attempt. Adds what it locked to ``mine`` (for --exclusive the exclusive lock
    first, then the slots one by one, kept while waiting for the rest). True once done. Raises OSError
    when the pool cannot be used (the caller runs unguarded)."""

    if not exclusive:
        if draining(directory):
            return False  # an exclusive run drains or holds the pool: freed slots are its
        candidates = paths
        if gate_state(max_load)[0] == "closed":
            if any_held(paths):
                return False  # above max_load only an idle pool admits (else the queue could starve)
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
        if got and draining(directory):
            os.close(got[0])  # an exclusive run began draining meanwhile: the slot is its
            return False
        if got:
            mine.append(got)
        return bool(got)
    if not mine:
        got = try_acquire([directory / EXCLUSIVE])
        if not got:
            return False
        mine.append(got)
    taken = {path for _, path in mine}
    for path in paths:
        if path not in taken:
            got = try_acquire([path])  # any error (unusable slot, no descriptor left): unguarded
            if got:
                mine.append(got)
    return len(mine) == len(paths) + 1


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    config = read_config(Path(os.environ.get("HEAVY_SLOT_CONFIG") or DEFAULT_CONFIG).expanduser())
    slots = setting(args.slots, "HEAVY_SLOTS", DEFAULT_SLOTS, slot_count, config, "slots")
    max_wait = setting(args.max_wait, "HEAVY_SLOT_MAX_WAIT", DEFAULT_MAX_WAIT, nonnegative_finite_float)
    max_load = setting(args.max_load, "HEAVY_SLOT_MAX_LOAD", float(os.cpu_count() or 1),
                       nonnegative_finite_float, config, "max_load")
    directory = Path(setting(args.dir, "HEAVY_SLOT_DIR", DEFAULT_DIR, str)).expanduser()
    if args.json and not args.status:
        warn("heavy-slot: --json needs --status")
        return EX_USAGE
    if not args.status and not command:
        warn("heavy-slot: no command (usage: heavy-slot [options] -- COMMAND [ARGS...])")
        return EX_USAGE
    paths = slot_paths(directory, slots)
    if args.status:
        return status(directory, paths, max_load, args.json)
    pool = os.path.realpath(directory)
    held = os.environ.get("HEAVY_SLOT_HELD")
    if args.exclusive and os.environ.get("HEAVY_SLOT_HELD_DIR") == pool:
        # Inside an admission of this pool an exclusive call would wait for its own parent's locks.
        warn("heavy-slot: --exclusive inside a heavy-slot command of the same pool; give the outer "
             "command --exclusive and run this one directly")
        return EX_USAGE
    if held and os.environ.get("HEAVY_SLOT_HELD_DIR") == pool:
        path = directory / held
        if path in paths:
            fd = inherited_slot_fd(path)
            if fd is not None:
                return become(command, path.name, pool, fd)
    try:
        directory.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return unguarded(command, f"cannot create {directory}: {exc}")

    label = single_line((args.label or os.path.basename(command[0]))[:120])
    if args.exclusive:
        label = single_line(f"{label} [exclusive]")[:120]
    # Use the full budget if dividing a tiny positive wait rounds down to zero.
    interval = min(POLL, max_wait / 4 or max_wait) if max_wait else POLL
    started = time.monotonic()
    announced = False
    waiter = None
    mine: list[tuple[int, Path]] = []
    try:
        while True:
            try:
                done = take(paths, directory, args.exclusive, max_load, mine)
            except OSError as exc:
                release(mine)
                waited = time.monotonic() - started
                if max_wait and waited > max_wait:
                    warn(f"heavy-slot: no slot after {waited:.0f} s; not run: {label}")
                    return EX_TEMPFAIL
                unregister_waiter(waiter)  # the command replaces this process: no waiter entry may stay
                waiter = None
                return unguarded(command, f"cannot use {directory}: {exc}")
            waited = time.monotonic() - started
            if done and max_wait and waited > max_wait:
                release(mine)  # acquired, but only after the deadline: too late
                done = False
            if done:
                break
            if max_wait and waited >= max_wait:
                release(mine)
                warn(f"heavy-slot: no free slot after {waited:.0f} s; not run: {label}")
                return EX_TEMPFAIL
            if not announced:
                holders = "; ".join(h for h in (holder(p) for p in paths) if h)
                gate, load = gate_state(max_load)
                why = ("exclusive run" if args.exclusive or draining(directory)
                       else f"load {load:.2f} >= max_load {max_load:g}" if gate == "closed" and load is not None
                       else "no free slot")
                warn(f"heavy-slot: {why}, waiting (holders: {holders or 'unknown'})")
                others = len(waiters(directory, check_zombies=False))
                warn(f"heavy-slot: {others} other caller(s) waiting. The wait counts against "
                     "every time limit around this call: put a limit inside (heavy-slot -- timeout SECONDS "
                     "COMMAND) and start a long run in the background")
                waiter = register_waiter(directory, label)
                announced = True
            if max_wait:
                remaining = max_wait - (time.monotonic() - started)
                if remaining > 0:
                    time.sleep(min(interval, remaining))
            else:
                time.sleep(interval)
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
    if announced:
        warn(f"heavy-slot: got {path.name if not args.exclusive else 'every slot'} after "
             f"{time.monotonic() - started:.0f} s")
    try:
        return become(command, path.name, pool, fd, extra=[f for f, _ in parked if f != fd])
    finally:
        release(parked)


if __name__ == "__main__":
    raise SystemExit(main())
