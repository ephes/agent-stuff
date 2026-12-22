"""Harness problems a worker records while its attempt runs (``agent-run problem``).

Each call appends one checked line to ``<attempt>/logs/problems.jsonl`` (the log directory is
writable also from the Codex sandbox). When the attempt ends, the runner adds them to the report
under its own heading, in the order they were recorded. The file is worker data: it is read again
with the same checks (size, shape, secret check), so a line written past the command never carries
a secret or a second heading into the report.
"""
from __future__ import annotations

import fcntl
import json
import os
import re
import stat
import sys
from pathlib import Path

from . import secretscan, store

FILE = "problems.jsonl"
HEADING = "## Runner: harness problems"
MAX_TEXT = 500        # characters of one problem
MAX_ENTRIES = 50      # per attempt
# Bytes of the file the runner reads. Room for every entry the command accepts, also in the worst
# JSON escaping (an astral character becomes 12 bytes); the command refuses a line beyond it.
MAX_FILE = MAX_ENTRIES * (12 * MAX_TEXT + 200)
ACTIVE_PHASES = ("spawned", "running")
NOTE = ("Harness problems: when the harness itself gets in your way (the runner, a review harness or"
        " relay, heavy-slot, the sandbox, a tool that fails or misbehaves), record each one when it"
        " happens with `agent-run problem \"<one line: what failed, where, what you did instead>\"`"
        " (on your PATH; at most 500 characters, no secret values: a line that looks like one is"
        " refused). The runner adds them to your final report under its own heading.")


def path(adir):
    return Path(adir) / "logs" / FILE


def _one_line(text):
    return re.sub(r"\s+", " ", str(text)).strip()


def _inactive(adir, aid):
    """Why there is no active attempt to record into, or None."""
    if not adir or not aid:
        return ("no active attempt: AGENT_RUN_DIR and AGENT_RUN_ATTEMPT are set only inside a run"
                " that agent-run started")
    adir = Path(adir)
    try:
        att = store.read_json(adir / "attempt.json")
    except (OSError, ValueError):
        att = None
    if not isinstance(att, dict) or att.get("attempt_id") != aid:
        return f"no active attempt: {adir} is not the directory of attempt {aid}"
    if (adir / "result.json").exists() or att.get("phase") not in ACTIVE_PHASES:
        return f"no active attempt: attempt {aid} is {att.get('phase') or 'not running'}"
    return None


def _open(adir, flags):
    """A descriptor of ``logs/problems.jsonl`` (worker-writable): neither the directory nor the file
    is followed through a link, the open never blocks (a FIFO), and only a regular file is kept.
    None when there is no such file."""
    try:
        dfd = os.open(Path(adir) / "logs", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError:
        return None
    try:
        try:
            fd = os.open(FILE, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=dfd)
        except FileNotFoundError:
            if not flags & os.O_CREAT:
                raise
            # macOS: of several processes that create one file below a folder descriptor at the same
            # moment, all but one may be told that there is no such file. It is there on the next try.
            fd = os.open(FILE, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=dfd)
    except OSError:
        return None
    finally:
        os.close(dfd)
    try:
        if stat.S_ISREG(os.fstat(fd).st_mode):
            return fd
    except OSError:
        pass
    os.close(fd)
    return None


def _read_fd(fd):
    """At most MAX_FILE + 1 bytes from the start of the file."""
    chunks, offset = [], 0
    while offset <= MAX_FILE:
        chunk = os.pread(fd, min(MAX_FILE + 1 - offset, 1 << 16), offset)
        if not chunk:
            break
        chunks.append(chunk)
        offset += len(chunk)
    return b"".join(chunks)


def _read(adir):
    fd = _open(adir, os.O_RDONLY)
    if fd is None:
        return None
    try:
        return _read_fd(fd)
    except OSError:
        return None
    finally:
        os.close(fd)


def _entries(adir):
    """The recorded lines, checked again: (text or None for a dropped line, why dropped)."""
    data = _read(adir)
    return [] if data is None else _parse(data)


def _parse(data):
    cut = len(data) > MAX_FILE
    lines = data[:MAX_FILE].decode("utf-8", errors="replace").split("\n")
    if cut:
        lines = lines[:-1]  # the last line is cut off
    out = []
    for line in lines:
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
        except (ValueError, RecursionError):  # a deeply nested line is just a bad line
            out.append((None, "not a recorded line"))
            continue
        text = rec.get("text") if isinstance(rec, dict) else None
        if not isinstance(text, str) or not _one_line(text):
            out.append((None, "not a recorded line"))
            continue
        text = _one_line(text)
        if len(text) > MAX_TEXT:
            out.append((None, f"longer than {MAX_TEXT} characters"))
            continue
        kinds = sorted({f.kind for f in secretscan.scan_text(text)})
        if kinds:
            out.append((None, "secret-check finding: " + ", ".join(kinds)))
            continue
        out.append((text, None))
    if cut:
        out.append((None, f"file larger than {MAX_FILE} bytes: the rest is not read"))
    return out


def record(adir, aid, words):
    """``agent-run problem <text>``: append one checked line. Returns the exit status."""
    why = _inactive(adir, aid)
    if why:
        print(f"agent-run problem: {why}; nothing recorded", file=sys.stderr)
        return 2
    text = _one_line(" ".join(words))
    if not text:
        print("agent-run problem: empty text; nothing recorded", file=sys.stderr)
        return 2
    if len(text) > MAX_TEXT:
        print(f"agent-run problem: {len(text)} characters, at most {MAX_TEXT}; shorten it, nothing"
              " recorded", file=sys.stderr)
        return 2
    kinds = sorted({f.kind for f in secretscan.scan_text(text)})
    if kinds:
        print("agent-run problem: the text has a secret-check finding (" + ", ".join(kinds)
              + "); describe the problem without the value. Nothing recorded", file=sys.stderr)
        return 1
    fd = _open(adir, os.O_RDWR | os.O_CREAT | os.O_APPEND)
    if fd is None:
        print(f"agent-run problem: {path(adir)} cannot be opened as a regular file; nothing recorded",
              file=sys.stderr)
        return 2
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)  # count, size and append as one step (concurrent calls)
        current = _read_fd(fd)
        tail = b"" if not current or current.endswith(b"\n") else b"\n"  # a torn last line stays apart
        line = (json.dumps({"at": store.iso(), "text": text}, sort_keys=True) + "\n").encode()
        if len(_parse(current)) >= MAX_ENTRIES or len(current) + len(tail) + len(line) > MAX_FILE:
            print(f"agent-run problem: {MAX_ENTRIES} problems (or their size) already recorded for"
                  " this attempt; put the rest in your final message. Nothing recorded", file=sys.stderr)
            return 2
        data, size = tail + line, os.fstat(fd).st_size
        try:
            while data:  # a short write is continued, never reported as recorded
                data = data[os.write(fd, data):]
            os.fsync(fd)
        except OSError as exc:
            try:
                os.ftruncate(fd, size)  # what was written of it goes again (still under the lock)
                outcome = "not recorded"
            except OSError:
                outcome = "it may be recorded all the same: check the file before you call again"
            print(f"agent-run problem: could not write ({exc.strerror}); {outcome}", file=sys.stderr)
            return 1
        count = len(_parse(current + tail + line))
    finally:
        os.close(fd)
    print(f"problem recorded ({count} in this attempt)")
    return 0


def neutralize(report):
    """Worker text cannot carry the runner's heading. NUL goes first: ``finish`` drops it too
    (runner.fit), which would turn ``## \\0Runner …`` into the heading."""
    return "\n".join(("## (worker text) " + line[3:]) if line.startswith(HEADING) else line
                     for line in report.replace("\0", "").split("\n"))


def section(adir):
    """The report section with the recorded problems, in their order, or ''."""
    entries = _entries(adir)
    if not entries:
        return ""
    rows = []
    for no, (text, dropped) in enumerate(entries[:MAX_ENTRIES], 1):
        rows.append(f"{no}. {text}" if text is not None else f"{no}. (line dropped: {dropped})")
    if len(entries) > MAX_ENTRIES:
        rows.append(f"({len(entries) - MAX_ENTRIES} more lines not shown)")
    return (f"\n\n{HEADING}\nRecorded by the worker with `agent-run problem` during this attempt,"
            f" in that order (worker text, checked for secrets; file {path(adir)}):\n"
            + "\n".join(rows) + "\n")

