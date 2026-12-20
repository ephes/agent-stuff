#!/usr/bin/env python3
"""Add or correct bullets in the owner's daily note in the Obsidian vault.

Used by the [Journal] session (skill `journal`). Stdlib only, Python 3.9+.

    journal_note.py path   [--date YYYY-MM-DD]
    journal_note.py status [--date YYYY-MM-DD] [--json]
    journal_note.py add    [--date YYYY-MM-DD] [--before | --after] --from FILE|-
    journal_note.py replace [--date YYYY-MM-DD] --from FILE|-

For a positioned add, supply the exact anchor bullet first, followed by the
new bullets. For replace, supply the exact old and new bullet on separate
lines, including indentation. Both require one unique match above ## Todo.

`add` inserts the given bullet lines above the note's `## Todo` block (the
vault's daily template), or at the end when the note has none, and creates a
missing note from the vault's daily template (no template: no note). An entry
whose lines are already there is skipped. It refuses while the note is being edited: changed within the last QUIET_SECONDS
(typing in Obsidian, a sync that just landed), judged on the same snapshot it
merges into. One [Journal] process writes at a time (a lock in the state
folder). The write is atomic (a hidden temporary file in the same folder, then
a link for a new note or a rename) and is redone on the new text when the file
changed between reading and writing.

Exit codes: 0 written or already there, 1 error, 2 bad input, 3 busy (try
again later), 64 usage error.
"""

from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import fcntl
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import List, Optional

DEFAULT_VAULT = "~/vaults/Weeknotes"
TEMPLATE = "templates/daily.md"
TODO_HEADING = "## Todo"
QUIET_SECONDS = 120
RETRIES = 3

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_INPUT = 2
EXIT_BUSY = 3
EXIT_USAGE = 64


class InputError(Exception):
    pass


class Busy(Exception):
    pass


def vault_dir() -> Path:
    return Path(os.path.expanduser(os.environ.get("JOURNAL_VAULT", DEFAULT_VAULT)))


def state_file() -> Path:
    base = os.environ.get("JOURNAL_STATE", "~/.local/state/journal")
    return Path(os.path.expanduser(base)) / "last-write.json"


def remember_write(path: Path, st: os.stat_result, digest: str) -> None:
    """Record the version this tool published, so it does not count as someone editing."""
    try:
        record = {"path": str(path), "mark": _content_mark(st), "sha256": digest}
        target = state_file()
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(target.name + ".tmp")
        tmp.write_text(json.dumps(record), encoding="utf-8")
        os.replace(tmp, target)
    except OSError:
        pass


def own_last_write(path: Path, st: os.stat_result, digest: str) -> bool:
    try:
        record = json.loads(state_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return (
        isinstance(record, dict)
        and record.get("path") == str(path)
        and record.get("mark") == _content_mark(st)
        and record.get("sha256") == digest
    )


def parse_day(text: Optional[str]) -> dt.date:
    if not text:
        return dt.date.today()
    try:
        return dt.date.fromisoformat(text)
    except ValueError:
        raise InputError("--date must be YYYY-MM-DD, got %r" % text)


def relative_note(day: dt.date) -> str:
    return "%04d/%02d/%04d-%02d-%02d.md" % (day.year, day.month, day.year, day.month, day.day)


def note_path(vault: Path, day: dt.date) -> Path:
    return vault / relative_note(day)


def obsidian_running() -> Optional[bool]:
    if os.environ.get("JOURNAL_OBSIDIAN_RUNNING") in ("0", "1"):
        return os.environ["JOURNAL_OBSIDIAN_RUNNING"] == "1"
    try:
        proc = subprocess.run(
            ["pgrep", "-x", "Obsidian"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return proc.returncode == 0


def _leaves(node: object):
    if isinstance(node, dict):
        if node.get("type") == "leaf":
            yield node
        for child in node.get("children", []) or []:
            yield from _leaves(child)


def open_in_obsidian(vault: Path, rel: str) -> dict:
    """Whether Obsidian's saved layout shows the note open, and active."""
    result = {"open": False, "active": False, "layout_read": False}
    try:
        layout = json.loads((vault / ".obsidian" / "workspace.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return result
    if not isinstance(layout, dict):
        return result
    result["layout_read"] = True
    active = layout.get("active")
    for leaf in _leaves(layout.get("main")):
        state = leaf.get("state") or {}
        inner = state.get("state") or {}
        if isinstance(inner, dict) and inner.get("file") == rel:
            result["open"] = True
            if leaf.get("id") == active:
                result["active"] = True
    return result


def _fingerprint(st: os.stat_result) -> tuple:
    """Identity and content markers of one version of the note."""
    return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)


def _content_mark(st: os.stat_result) -> list:
    """What a link or rename keeps of a file: an own write is recognised by it."""
    return [st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns]


def _snapshot(path: Path):
    """(stat, bytes) of the note read in one consistent pass, or (None, None)."""
    for _ in range(RETRIES):
        try:
            first = os.stat(path)
            data = path.read_bytes()
            second = os.stat(path)
        except FileNotFoundError:
            return None, None
        if _fingerprint(first) == _fingerprint(second) and second.st_size == len(data):
            return second, data
    raise Busy("the note kept changing while reading; try again in a few minutes")


def _info(vault: Path, day: dt.date, st: Optional[os.stat_result], data: Optional[bytes]) -> dict:
    rel = relative_note(day)
    path = vault / rel
    layout = open_in_obsidian(vault, rel)
    info = {
        "date": day.isoformat(),
        "path": str(path),
        "exists": st is not None,
        "seconds_since_change": None,
        "sha256": None,
        "has_todo_block": False,
        "last_change_was_journal": False,
        "obsidian_running": obsidian_running(),
        "open_in_obsidian": layout["open"],
        "active_in_obsidian": layout["active"],
    }
    if st is not None and data is not None:
        info["sha256"] = hashlib.sha256(data).hexdigest()
        info["seconds_since_change"] = max(0, int(time.time() - st.st_mtime))
        info["has_todo_block"] = _todo_index(data.decode("utf-8").split("\n")) is not None
        info["last_change_was_journal"] = own_last_write(path, st, info["sha256"])
    busy = busy_reason(info)
    info["safe_to_write"] = busy is None
    info["busy_reason"] = busy
    return info


def status(vault: Path, day: dt.date) -> dict:
    st, data = _snapshot(note_path(vault, day))
    return _info(vault, day, st, data)


def busy_reason(info: dict) -> Optional[str]:
    age = info.get("seconds_since_change")
    if age is not None and age < QUIET_SECONDS and not info.get("last_change_was_journal"):
        where = " and open in Obsidian" if info.get("open_in_obsidian") and info.get("obsidian_running") else ""
        return "changed %ds ago%s; wait until it has been quiet for %ds" % (age, where, QUIET_SECONDS)
    return None


def _todo_index(lines: List[str]) -> Optional[int]:
    for index, line in enumerate(lines):
        if line.rstrip() == TODO_HEADING:
            return index
    return None


def check_entry(text: str, *, allow_indented: bool = False) -> List[str]:
    lines = [line.rstrip() for line in text.replace("\r\n", "\n").split("\n")]
    while lines and not lines[-1]:
        lines.pop()
    while lines and not lines[0]:
        lines.pop(0)
    if not lines:
        raise InputError("nothing to add")
    for line in lines:
        if not line:
            raise InputError("no empty lines inside an entry: the note is one bullet list")
        body = line.lstrip("\t")
        if line.startswith(" "):
            raise InputError("indent sub-points with tabs, not spaces: %r" % line)
        if not body.startswith("- "):
            raise InputError("every line is a bullet ('- ' or tab-indented '- '): %r" % line)
        if body.startswith(("- [ ]", "- [x]", "- [X]")):
            raise InputError("no tasks in the daily note, they go to the work app: %r" % line)
    if not allow_indented and lines[0].startswith("\t"):
        raise InputError("the first line of an entry is a top-level bullet")
    return lines


def _contains_lines(lines: List[str], entry: List[str]) -> bool:
    stripped = [line.rstrip() for line in lines]
    size = len(entry)
    return any(stripped[i : i + size] == entry for i in range(len(stripped) - size + 1))


def merge(existing: Optional[str], entry: List[str], template: Optional[str]) -> Optional[str]:
    """The new note text, or None when the entry's lines are already in it."""
    block = "\n".join(entry)
    if existing is None:
        if template is None:
            raise InputError("the vault template %s cannot be read; not creating the note without it" % TEMPLATE)
        tail = template.lstrip("\n")
        return block + "\n" + (tail if tail.endswith("\n") or not tail else tail + "\n")
    lines = existing.split("\n")
    if _contains_lines(lines, entry):
        return None
    todo = _todo_index(lines)
    if todo is None:
        head = existing.rstrip("\n")
        return (head + "\n" if head else "") + block + "\n"
    before = lines[:todo]
    while before and not before[-1].strip():
        before.pop()
    rest = "\n".join(lines[todo:])
    return "\n".join(before + entry) + "\n" + rest


def positioned(existing: str | None, text: str, action: str) -> str | None:
    """Apply one edit against a unique, literal line in this snapshot."""
    if existing is None:
        raise InputError("a positioned edit needs an existing note")
    request = text.splitlines()
    if len(request) < 2 or (action == "replace" and len(request) != 2):
        raise InputError("supply the original bullet, then the new text on separate lines")
    anchor = request[0]
    check_entry(anchor, allow_indented=True)
    entry = check_entry("\n".join(request[1:]), allow_indented=True)
    lines = existing.splitlines(keepends=True)
    bodies = [line.rstrip("\r\n") for line in lines]
    if bodies.count(anchor) != 1:
        raise InputError("the original bullet must occur exactly once")
    index = bodies.index(anchor)
    todo = _todo_index(bodies)
    if todo is not None and index >= todo:
        raise InputError("cannot edit the template")
    if action == "replace":
        if anchor.index("-") != entry[0].index("-"):
            raise InputError("keep the original indentation")
        if entry[0] == anchor:
            return None
        lines[index] = entry[0] + lines[index][len(anchor):]
        del bodies[index]
    else:
        # A retry succeeds only next to the anchor, on the requested side.
        if action == "after":
            index += 1
            adjacent = bodies[index : index + len(entry)]
        else:
            adjacent = bodies[max(0, index - len(entry)) : index]
        if [line.rstrip() for line in adjacent] == entry:
            return None
        newline = "\r\n" if "\r\n" in existing else "\n"
        if index and not lines[index - 1].endswith(("\r", "\n")):
            lines[index - 1] += newline
        lines.insert(index, newline.join(entry) + newline)
    if len(set(entry)) != len(entry) or set(entry).intersection(line.rstrip() for line in bodies):
        raise InputError("would duplicate a bullet")
    return "".join(lines)


def read_template(vault: Path) -> Optional[str]:
    try:
        return (vault / TEMPLATE).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def atomic_write(path: Path, text: str, expected: Optional[os.stat_result]) -> Optional[os.stat_result]:
    """Write text to path via a hidden temp file; the published version's stat,
    or None when path changed meanwhile.

    A new note is linked into place, which fails when the file appeared in the
    meantime. An existing note is replaced by a rename right after checking that
    it is unchanged; a save by another program within that instant is the one
    window no file system call closes (there is no compare-and-swap rename).
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".journal-", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        if expected is None:
            os.chmod(tmp, 0o666 & ~_umask())
            published = os.stat(tmp)
            try:
                os.link(tmp, path)
            except FileExistsError:
                return None
            return published
        os.chmod(tmp, expected.st_mode & 0o7777)
        published = os.stat(tmp)
        try:
            now = os.stat(path)
        except FileNotFoundError:
            return None
        if _fingerprint(now) != _fingerprint(expected):
            return None
        os.replace(tmp, path)
        tmp = ""
        return published
    finally:
        if tmp:
            try:
                os.unlink(tmp)
            except OSError:
                pass


def _umask() -> int:
    mask = os.umask(0o077)
    os.umask(mask)
    return mask


@contextlib.contextmanager
def journal_lock():
    """One writer among [Journal] processes (Desktop and Happy may both run)."""
    target = state_file().with_name("write.lock")
    target.parent.mkdir(parents=True, exist_ok=True)
    with open(target, "a") as handle:
        deadline = time.time() + 30
        while True:
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.time() > deadline:
                    raise Busy("another [Journal] write holds the lock")
                time.sleep(0.2)
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def edit(vault: Path, day: dt.date, text: str, action: str) -> str:
    path = note_path(vault, day)
    with journal_lock():
        for _ in range(RETRIES):
            before, data = _snapshot(path)
            info = _info(vault, day, before, data)
            if not info["safe_to_write"]:
                raise Busy(info["busy_reason"])
            existing = None if data is None else data.decode("utf-8")
            if action == "add":
                new = merge(existing, check_entry(text), read_template(vault) if existing is None else "")
            else:
                new = positioned(existing, text, action)
            if new is None:
                return "unchanged: already in %s" % path
            published = atomic_write(path, new, before)
            if published is not None:
                remember_write(path, published, hashlib.sha256(new.encode("utf-8")).hexdigest())
                if action == "replace":
                    return "replaced in " + str(path)
                return ("created " if before is None else "added to ") + str(path)
    raise Busy("the note kept changing while writing; try again in a few minutes")


def add(vault: Path, day: dt.date, text: str) -> str:
    return edit(vault, day, text, "add")


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command")
    for name in ("path", "status", "add", "replace"):
        cmd = sub.add_parser(name)
        cmd.add_argument("--date", help="YYYY-MM-DD (default: today, local time)")
        if name == "status":
            cmd.add_argument("--json", action="store_true")
        if name == "add":
            position = cmd.add_mutually_exclusive_group()
            for flag in ("before", "after"):
                position.add_argument("--" + flag, dest="action", action="store_const", const=flag)
        if name in ("add", "replace"):
            cmd.set_defaults(action=name)
            cmd.add_argument("--from", dest="source", required=True, help="file with the bullet lines, '-' for stdin")
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return EXIT_USAGE if exc.code else EXIT_OK
    if not args.command:
        parser.print_usage(sys.stderr)
        return EXIT_USAGE
    try:
        day = parse_day(args.date)
        vault = vault_dir()
        if args.command == "path":
            print(note_path(vault, day))
        elif args.command == "status":
            info = status(vault, day)
            if args.json:
                print(json.dumps(info, indent=2))
            else:
                for key, value in info.items():
                    print("%s: %s" % (key, value))
        else:
            if not vault.is_dir():
                raise InputError("vault not found: %s" % vault)
            if args.source == "-":
                text = sys.stdin.read()
            else:
                text = Path(args.source).read_text(encoding="utf-8")
            print(edit(vault, day, text, args.action))
    except InputError as exc:
        print("journal-note: %s" % exc, file=sys.stderr)
        return EXIT_INPUT
    except Busy as exc:
        print("journal-note: busy: %s" % exc, file=sys.stderr)
        return EXIT_BUSY
    except (OSError, UnicodeDecodeError) as exc:
        print("journal-note: %s" % exc, file=sys.stderr)
        return EXIT_ERROR
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
