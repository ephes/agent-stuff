"""Local bundles of class-B checkouts (`remove --apply --bundle`).

A class B checkout holds commits that are on no network branch or tag. They
are never pushed anywhere to make the checkout removable (a cleanup on
2026-12-15 pushed 592 `wsarchive/...` branches to GitHub and set off failing
CI runs). Instead they are written to a full git bundle under the local
archive, `~/workspaces-archive/<YYYYMMDD>/bundles/<path below the root>.bundle`,
with a `.refs.txt` (ref -> sha) next to it, and the removal re-checks that the
checkout's refs are still exactly the bundled ones.

The bundle is self-contained (no prerequisites): it restores without the
network remote. Before it is moved into place it is verified in a fresh empty
scratch repository: `git bundle verify`, a fetch of every bundled ref
(index-pack and the connectivity check read every object), and the bundled
refs must equal the refs the checkout had when the bundle was written. An
existing bundle is never overwritten; a second bundle of the same path on the
same day gets `.2.bundle`, `.3.bundle`, ...
"""

from __future__ import annotations

import os
import shutil
import stat
import tempfile
import time
from dataclasses import dataclass, field

from . import git

HOME = os.path.expanduser("~")
DEFAULT_ARCHIVE_ROOT = os.path.join(HOME, "workspaces-archive")
BUNDLE_TIMEOUT = 3600   # seconds per git call; bundling runs outside the step budget
MAX_SUFFIX = 100


class BundleError(Exception):
    pass


@dataclass
class Bundle:
    path: str
    refs: dict[str, str] = field(default_factory=dict)   # "HEAD" and full ref names -> object
    identity: tuple[int, ...] = ()   # device, inode, size, mtime of the verified file
    forbidden: list[str] = field(default_factory=list)

    def still_safe(self) -> str:
        """'' while the bundle is the file that was written and verified and
        still lies outside the checkout and the roots; else why not."""
        try:
            st = os.lstat(self.path)
            if not stat.S_ISREG(st.st_mode) or _identity(st) != self.identity:
                return f"bundle {self.path} was replaced"
            check_destination(os.path.dirname(self.path), self.forbidden)
        except (OSError, BundleError) as exc:
            return f"bundle {self.path} no longer safe: {exc}"
        return ""

    @property
    def head(self) -> str:
        return self.refs.get("HEAD", "")


def _identity(st: os.stat_result) -> tuple[int, ...]:
    return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns)


def default_root() -> str:
    return os.path.expanduser(os.environ.get("WORKSPACE_GC_ARCHIVE_DIR") or DEFAULT_ARCHIVE_ROOT)


def bundle_dir(archive_root: str, day: str | None = None) -> str:
    return os.path.join(archive_root, day or time.strftime("%Y%m%d"), "bundles")


def bundle_base(archive_root: str, path: str, root: str, day: str | None = None) -> str:
    """The bundle path of checkout `path` without `.bundle`; the dry run and
    the write use the same one."""
    rel = os.path.relpath(path, root)
    if rel.startswith("..") or os.path.isabs(rel) or rel == ".":
        raise BundleError(f"{path} is not below {root}")
    return os.path.join(bundle_dir(archive_root, day), rel)


def local_refs(path: str, kind: str) -> dict[str, str]:
    """What a removal of this checkout would lose: HEAD, plus every local
    branch and tag of a clone, or the checked-out branch of a worktree (its
    other branches belong to the owning repository and stay)."""
    head = git.out(["rev-parse", "--verify", "HEAD"], path).strip()
    refs = {"HEAD": head}
    if kind == "clone":
        for line in git.out(["for-each-ref", "--format=%(refname) %(objectname)",
                             "refs/heads", "refs/tags"], path).split("\n"):
            name, _, obj = line.partition(" ")
            if name and obj:
                refs[name] = obj
    else:
        branch = git.run(["symbolic-ref", "-q", "HEAD"], path,
                         check=False).stdout.removesuffix("\n")
        if branch.startswith("refs/heads/"):
            refs[branch] = head
    return refs


def _list_heads(bundle: str, cwd: str) -> dict[str, str]:
    heads = {}
    for line in git.out(["bundle", "list-heads", bundle], cwd,
                        timeout=BUNDLE_TIMEOUT).split("\n"):
        obj, _, name = line.partition(" ")
        if obj and name:
            heads[name] = obj
    return heads


def verify(bundle: str, expected: dict[str, str], object_format: str = "sha1") -> None:
    """Raise BundleError unless `bundle` restores exactly `expected` on its
    own: checked in a fresh empty repository (same object format as the
    source), every object read once. Git output is split at LF only: a ref
    name may contain other line separators."""
    scratch = tempfile.mkdtemp(prefix="workspace-gc-bundle-")
    try:
        git.out(["init", "-q", "--bare", f"--object-format={object_format}", scratch])
        git.out(["bundle", "verify", "-q", bundle], scratch, timeout=BUNDLE_TIMEOUT)
        heads = _list_heads(bundle, scratch)
        if heads != expected:
            raise BundleError(f"bundle heads differ from the checkout's refs: {heads} != {expected}")
        git.out(["fetch", "-q", "--no-tags", bundle, "HEAD:refs/bundle-head",
                 "refs/*:refs/bundle/*"], scratch, timeout=BUNDLE_TIMEOUT)
        got = {}
        for line in git.out(["for-each-ref", "--format=%(refname) %(objectname)"],
                            scratch).split("\n"):
            name, _, obj = line.partition(" ")
            if not name:
                continue
            got["HEAD" if name == "refs/bundle-head" else "refs/" + name[len("refs/bundle/"):]] = obj
        if got != expected:
            raise BundleError(f"refs restored from the bundle differ: {got} != {expected}")
    except git.GitError as exc:
        raise BundleError(f"bundle verification failed: {exc}") from exc
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def _existing_ancestor(path: str) -> str:
    p = os.path.abspath(path)
    while not os.path.lexists(p) and os.path.dirname(p) != p:
        p = os.path.dirname(p)
    return p


def _identities(path: str) -> set[tuple[int, int]]:
    """(device, inode) of `path` resolved and of every directory above it."""
    out = set()
    p = os.path.realpath(path)
    while True:
        try:
            st = os.stat(p)
            out.add((st.st_dev, st.st_ino))
        except OSError:
            pass
        if os.path.dirname(p) == p:
            return out
        p = os.path.dirname(p)


def check_destination(dest_dir: str, forbidden: list[str]) -> None:
    """Raise BundleError when `dest_dir` (or, while it does not exist yet, its
    nearest existing ancestor) lies inside one of `forbidden`. Compared by
    file system identity, so symlinks and case aliases on a case-insensitive
    file system resolve to what they are."""
    ids = _identities(_existing_ancestor(dest_dir))
    for bad in forbidden:
        try:
            st = os.stat(bad)
        except OSError:
            continue
        if (st.st_dev, st.st_ino) in ids:
            raise BundleError(f"archive directory {dest_dir} lies inside {bad}")


def _sync_ancestors(final: str, archive_root: str) -> None:
    """fsync the bundle's directory and every directory above it, along the
    path as given and as resolved, so no new entry on the way (also one left
    by an earlier, failed write) can be lost in a crash. Up to the archive
    root a failed sync fails the write; above it (directories that existed
    long before, possibly not readable) it is best effort."""
    root_ids = _identities(archive_root)
    for start in (os.path.dirname(os.path.abspath(final)),
                  os.path.dirname(os.path.realpath(final))):
        d, required = start, True
        while True:
            required_here = required
            try:
                st = os.stat(d)
                if (st.st_dev, st.st_ino) in root_ids:
                    required = False   # the archive root itself is still required
                _fsync(d)
            except OSError:
                if required_here:
                    raise
            if os.path.dirname(d) == d:
                break
            d = os.path.dirname(d)


def _fsync(path: str) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write(path: str, root: str, kind: str, expected_head: str, archive_root: str,
          day: str | None = None, forbidden: list[str] | None = None) -> Bundle:
    """Bundle the checkout at `path` (below `root`) into the archive and
    return the verified bundle. Raises BundleError. The resolved destination
    directory must not lie inside `path` or any of `forbidden` (the cleanup
    roots), so a symlink in the archive cannot put the bundle where a
    removal deletes it."""
    base = bundle_base(archive_root, path, root, day)
    rel = os.path.relpath(path, root)
    try:
        refs = local_refs(path, kind)
    except git.GitError as exc:
        raise BundleError(f"cannot read refs: {exc}") from exc
    if refs["HEAD"] != expected_head:
        raise BundleError("HEAD moved since the inventory")
    forbidden = [path] + list(forbidden or [])
    check_destination(os.path.dirname(base), forbidden)
    try:
        os.makedirs(os.path.dirname(base), exist_ok=True)
    except OSError as exc:
        raise BundleError(f"cannot create the archive directory: {exc}") from exc
    check_destination(os.path.dirname(base), forbidden)
    try:
        object_format = git.out(["rev-parse", "--show-object-format"], path).strip() or "sha1"
    except git.GitError as exc:
        raise BundleError(f"cannot read the object format: {exc}") from exc
    tmp = os.path.join(os.path.dirname(base),
                       f".{os.path.basename(base)}.tmp-{os.getpid()}.bundle")
    revs = ["HEAD"] + [name for name in refs if name != "HEAD"]
    try:
        git.out(["bundle", "create", "-q", tmp, *revs], path, timeout=BUNDLE_TIMEOUT)
        verify(tmp, refs, object_format)
        _fsync(tmp)
        identity = _identity(os.lstat(tmp))   # os.link keeps it; checked before deletion
        final = ""
        for n in range(1, MAX_SUFFIX + 1):
            candidate = base + (".bundle" if n == 1 else f".{n}.bundle")
            try:
                os.link(tmp, candidate)   # never replaces an existing bundle
            except FileExistsError:
                continue
            final = candidate
            break
        if not final:
            raise BundleError(f"{MAX_SUFFIX} bundles of {rel} exist already")
        check_destination(os.path.dirname(final), forbidden)
    except git.GitError as exc:
        raise BundleError(f"git bundle create failed: {exc}") from exc
    except OSError as exc:
        raise BundleError(f"cannot write the bundle: {exc}") from exc
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass
    listing = final[:-len(".bundle")] + ".refs.txt"
    try:
        with open(listing, "x", encoding="utf-8") as fh:
            fh.write(f"# {path} ({kind}), bundled {time.strftime('%Y-%m-%d %H:%M:%S %z')}\n")
            fh.writelines(f"{name} {obj}\n" for name, obj in refs.items())
            fh.flush()
            os.fsync(fh.fileno())
    except OSError as exc:
        raise BundleError(f"bundle written to {final}, but not its ref list: {exc}") from exc
    try:
        _sync_ancestors(final, archive_root)
    except OSError as exc:
        raise BundleError(f"bundle written to {final}, but its directories not synced: "
                          f"{exc}") from exc
    bundle = Bundle(final, refs, identity, forbidden)
    unsafe = bundle.still_safe()
    if unsafe:
        raise BundleError(unsafe)
    return bundle
