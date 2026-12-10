"""The Claude app's side-session notes folder, emptied of old files.

The Claude desktop app writes the notes of side sessions to
`~/Library/Application Support/Claude/side-session-notes/<session family>/`
and never cleans that folder up. It is only a pass-through: results that
matter go into a repository before a side session ends (agent-stuff
coordination rules). So every run removes each file in it and its
subdirectories (limits below) whose modification time is older than
`--notes-max-age-days` (default 14), and then each subdirectory that is empty afterwards and either lost something in this
run or was itself last changed before that age. The folder itself always
stays, and a young empty subdirectory (a new session family) stays too.

The walk goes through directory descriptors opened with O_NOFOLLOW and never
follows a symlink: a symlink is removed like a file (by its own modification
time), never its target, and a configured folder that is itself a symlink
(also spelled `dir/` or `dir/.`) is not touched. It stays on the folder's file
system and above MAX_DEPTH levels (what lies beyond is reported as an error).
Removal is `unlink` and `rmdir`, and a
directory goes only while it is still the one that was swept, so a directory
that gained content or was put in its place in the meantime stays.
"""

from __future__ import annotations

import errno
import os
import stat
import time
from dataclasses import asdict, dataclass, field
from typing import Callable

from .budget import TIME_LIMIT

HOME = os.path.expanduser("~")
DEFAULT_DIR = os.path.join(HOME, "Library", "Application Support", "Claude", "side-session-notes")
ENV_DIR = "WORKSPACE_GC_NOTES_DIR"
DEFAULT_MAX_AGE_DAYS = 14.0


def default_dir() -> str:
    """The folder: $WORKSPACE_GC_NOTES_DIR when set and not empty, else the
    Claude app's folder in the home directory."""
    return os.environ.get(ENV_DIR) or DEFAULT_DIR


@dataclass
class NotesSweep:
    path: str
    max_age_days: float
    applied: bool = False       # True: files were removed; False: counted only
    status: str = ""            # "" (swept) or why not: "disabled", "missing", "symlink, not followed", ...
    files: int = 0              # old files removed, or removable in a dry run
    kb: int = 0                 # their size
    dirs: int = 0               # empty subdirectories removed, or removable
    kept: int = 0               # younger files left in place
    errors: list[str] = field(default_factory=list)
    stopped: str = ""           # TIME_LIMIT when the run ran out of time half-way

    def to_dict(self) -> dict:
        return asdict(self)


def _now() -> float:
    return time.time()


MAX_DEPTH = 64   # deeper subdirectories are reported as errors, not swept


def _strip(path: str) -> str:
    """`path` absolute, without trailing `/` or `/.` (so a symlink spelled
    `link/` is judged as the link), and otherwise as given: no `..` is
    collapsed, which could name another directory than the system resolves."""
    if not os.path.isabs(path):
        path = os.path.join(os.getcwd(), path)
    while len(path) > 1 and (path.endswith("/") or path.endswith("/.")):
        path = path[:-2] if path.endswith("/.") else path[:-1]
    return path or "/"


def _open_dir(name: str, dir_fd: int | None = None) -> int:
    """A descriptor for a real directory; a symlink or anything else raises."""
    return os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=dir_fd)


def _same(a: os.stat_result, b: os.stat_result) -> bool:
    return (a.st_dev, a.st_ino) == (b.st_dev, b.st_ino)


def sweep(path: str, max_age_days: float, *, apply: bool,
          expired: Callable[[], bool] | None = None) -> NotesSweep:
    """Count (apply=False) or remove (apply=True) the files in `path` older
    than `max_age_days` and the subdirectories left empty. `max_age_days` 0
    disables the sweep. `expired` is asked before every entry; when it says
    yes, the walk stops and the rest waits for the next run."""
    path = _strip(path)
    result = NotesSweep(path=path, max_age_days=max_age_days, applied=apply)
    if max_age_days <= 0:
        result.status, result.applied = "disabled", False
        return result
    try:
        top = os.lstat(path)
    except FileNotFoundError:
        result.status, result.applied = "missing", False
        return result
    except OSError as exc:
        result.applied = False
        result.errors.append(f"{path}: {exc.strerror or exc}")
        return result
    if stat.S_ISLNK(top.st_mode):
        result.status, result.applied = "symlink, not followed", False
        return result
    if not stat.S_ISDIR(top.st_mode):
        result.status, result.applied = "not a directory", False
        return result
    if expired is not None and expired():
        result.stopped, result.applied = TIME_LIMIT, False
        return result
    cutoff = _now() - max_age_days * 86400

    def error(where: str, exc: OSError) -> None:
        result.errors.append(f"{where}: {exc.strerror or exc}")

    def walk(dir_fd: int, where: str, depth: int) -> tuple[bool, bool]:
        """Sweep one directory; (empty afterwards, something in it removed)."""
        left = removed = False
        try:
            with os.scandir(dir_fd) as it:
                names = [entry.name for entry in it]
        except OSError as exc:
            error(where, exc)
            return False, False
        for name in names:
            if expired is not None and expired():
                result.stopped = TIME_LIMIT
                return False, removed
            here = os.path.join(where, name)
            try:
                st = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
            except FileNotFoundError:
                continue
            except OSError as exc:
                error(here, exc)
                left = True
                continue
            if not stat.S_ISDIR(st.st_mode):
                # A file, or a symlink (to a directory too): judged by its own mtime.
                if st.st_mtime >= cutoff:
                    result.kept += 1
                    left = True
                    continue
                if apply:
                    try:
                        os.unlink(name, dir_fd=dir_fd)
                    except FileNotFoundError:
                        continue
                    except OSError as exc:
                        error(here, exc)
                        left = True
                        continue
                result.files += 1
                result.kb += (st.st_size + 1023) // 1024
                removed = True
                continue
            if st.st_dev != top.st_dev or depth >= MAX_DEPTH:
                result.errors.append(f"{here}: not swept (" + (
                    "another file system" if st.st_dev != top.st_dev
                    else f"deeper than {MAX_DEPTH} levels") + ")")
                left = True
                continue
            try:
                child_fd = _open_dir(name, dir_fd)
            except OSError as exc:
                error(here, exc)
                left = True
                continue
            try:
                if not _same(os.fstat(child_fd), st):
                    left = True     # replaced between the stat and the open
                    continue
                empty, touched = walk(child_fd, here, depth + 1)
            finally:
                os.close(child_fd)
            if result.stopped:
                return False, removed
            if not empty or not (touched or st.st_mtime < cutoff):
                left = True
                continue
            if expired is not None and expired():
                result.stopped = TIME_LIMIT
                return False, removed
            if apply:
                try:
                    # Only the directory that was swept, not one put in its place.
                    if not _same(os.stat(name, dir_fd=dir_fd, follow_symlinks=False), st):
                        left = True
                        continue
                    os.rmdir(name, dir_fd=dir_fd)
                except FileNotFoundError:
                    pass
                except OSError as exc:
                    left = True
                    if exc.errno not in (errno.ENOTEMPTY, errno.EEXIST):
                        error(here, exc)
                    continue
            result.dirs += 1
            removed = True
        return not left, removed

    try:
        root_fd = _open_dir(path)
    except OSError as exc:
        error(path, exc)
        result.applied = False
        return result
    try:
        if not _same(os.fstat(root_fd), top):
            result.status, result.applied = "replaced while opening, not swept", False
            return result
        walk(root_fd, path, 0)
    finally:
        os.close(root_fd)
    return result
