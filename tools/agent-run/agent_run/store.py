"""Local state under ~/.local/state/agent-run (0700 dirs, 0600 files, atomic writes)."""
from __future__ import annotations

import datetime as dt
import fcntl
import json
import os
import re
import socket
import tempfile
from pathlib import Path

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,149}$")  # the server's run-name rule
ATTEMPT_RE = re.compile(r"^[0-9a-f-]{32,36}$")
RETENTION_DAYS = 14


def state_dir():
    return Path(os.environ.get("AGENT_RUN_STATE") or "~/.local/state/agent-run").expanduser()


def workspaces():
    return Path(os.environ.get("AGENT_RUN_WORKSPACES") or "~/workspaces").expanduser()


def projects():
    return Path(os.environ.get("AGENT_RUN_PROJECTS") or "~/projects").expanduser()


def host():
    return (os.environ.get("AGENT_RUN_HOST") or socket.gethostname().split(".")[0]).lower()


def now():
    return dt.datetime.now(dt.timezone.utc)


def age_s(text):
    """Seconds since an ISO time stamp (infinite when missing or unreadable)."""
    t = parse_iso(text)
    return (now() - t).total_seconds() if t else float("inf")


def iso(t=None):
    return (t or now()).isoformat(timespec="seconds")


def parse_iso(text):
    return dt.datetime.fromisoformat(text) if text else None


def check_name(name):
    if not NAME_RE.match(name or "") or ".." in name:
        raise ValueError(f"invalid run name {name!r}")
    return name


def ensure_dir(path):
    path = Path(path)
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(path, 0o700)
    return path


def run_dir(name):
    return ensure_dir(state_dir() / check_name(name))


def attempt_dir(name, attempt_id):
    if not ATTEMPT_RE.match(attempt_id or ""):
        raise ValueError(f"invalid attempt id {attempt_id!r}")
    return ensure_dir(run_dir(name) / attempt_id)


def _fsync_dir(path):
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _write_all(fd, data):
    remaining = memoryview(data)
    while remaining:
        written = os.write(fd, remaining)
        if written == 0:
            raise OSError("write made no progress")
        remaining = remaining[written:]


def atomic_write(path, data):
    """Write bytes to a temp file in the same directory, fsync, rename, fsync the directory."""
    path = Path(path)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        try:
            _write_all(fd, data)
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(tmp, path)
    except BaseException:
        os.unlink(tmp)
        raise
    _fsync_dir(path.parent)


def write_json(path, obj):
    atomic_write(path, (json.dumps(obj, indent=2, sort_keys=True) + "\n").encode())


def read_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except FileNotFoundError:
        return default


def update_json(path, **changes):
    data = read_json(path, {}) or {}
    data.update(changes)
    write_json(path, data)
    return data


def clerk_journal(adir):
    """Codex clerks write under logs. Earlier attempts keep the journal used by their runner."""
    adir = Path(adir)
    if read_json(adir / "attempt.json", {}).get("clerk_journal_in_logs"):
        return adir / "logs" / "journal.jsonl"
    return adir / "journal.jsonl"


def journal_append(path, record):
    """Append one JSON line and fsync before returning (the clerk's integration journal)."""
    line = (json.dumps(dict(record, at=iso()), sort_keys=True) + "\n").encode()
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        size = os.fstat(fd).st_size
        if size and os.pread(fd, 1, size - 1) != b"\n":
            line = b"\n" + line
        try:
            _write_all(fd, line)
            os.fsync(fd)
        except OSError:
            os.ftruncate(fd, size)
            raise
    finally:
        os.close(fd)


def read_journal(path):
    out = []
    try:
        with open(path, "rb") as fh:
            fcntl.flock(fh, fcntl.LOCK_SH)
            for line in fh:
                line = line.strip()
                if line:
                    try:
                        out.append(json.loads(line.decode("utf-8")))
                    except ValueError:
                        continue  # a torn last line after a crash
    except FileNotFoundError:
        pass
    return out


def attempts():
    """Every local attempt directory: (name, attempt_id, path)."""
    base = state_dir()
    if not base.is_dir():
        return []
    out = []
    for rd in sorted(base.iterdir()):
        if not rd.is_dir() or not NAME_RE.match(rd.name):
            continue
        for ad in sorted(rd.iterdir()):
            # ".gc-*": an attempt GC already took out of the spool.
            if ad.is_dir() and not ad.name.startswith(".") and (ad / "attempt.json").exists():
                out.append((rd.name, ad.name, ad))
    return out


def tail(path, limit=4000):
    try:
        with open(path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            fh.seek(max(0, size - limit))
            return fh.read().decode("utf-8", errors="replace")
    except FileNotFoundError:
        return ""
