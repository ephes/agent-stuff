"""Guarded removal of class-A checkouts, and of class-B checkouts whose
unpushed commits were first written to a verified local bundle (`bundle_to`,
see archive.py; never pushed anywhere).

Nothing here deletes a checkout that the inventory did not classify A in the
same run, and every removal re-checks the facts that make it safe right before
acting:

* the path is a real directory (not a symlink) strictly inside a root and
  still the top level of a git checkout;
* `git status` is empty (no changes, no untracked files);
* every commit is contained in a network remote, checked with a fresh
  `git ls-remote` (no cached answer); remote tips missing locally are fetched
  into a fresh private scratch repository, never into the checkout;
* no index entries flagged assume-unchanged/skip-worktree, no submodules,
  no grafts, no non-regenerable ignored files, and an exhaustive walk of the
  tree finds every directory readable and writable (read-only directories
  inside a Go module cache excepted: they get u+w right before the delete)
  and no device backups;
* for standalone clones additionally: no stash, no linked worktrees, and no
  repository under the roots or main roots borrows its objects.

Any git error, unreachable remote or missing remote tip refuses the removal.

Worktrees go through `git worktree remove` without --force, so git itself
refuses one that gained changes in between. Standalone clones are emptied through inspected directory descriptors, then
removed by name after an identity check. Local safety checks run again after
remote and ownership verification.
"""

from __future__ import annotations

import os
import shutil
import stat

from . import archive
from . import budget
from . import git
from . import readonly
from . import signals as sig_mod
from .husks import _fd_path
from .git import GitError
from .inventory import (Checkout, Inspector, LendingCache, _is_under, borrowers_of,
                        codex_job, deletion_scan, hidden_state, keep_match, lending_scope,
                        project_names, ref_snapshot, scan_ignored, scout_round)


class Refused(Exception):
    pass


def _recheck_local(co: Checkout, roots: list[str], main_roots: list[str],
             keep_patterns: list[str], regenerable: list[str],
             unlockable: list[str] | None = None) -> str:
    path = co.path
    if keep_match(path, keep_patterns) or (co.owner_repo and keep_match(co.owner_repo,
                                                                         keep_patterns)):
        raise Refused("keep-listed")
    if os.path.islink(path) or not os.path.isdir(path):
        raise Refused("path is gone or a symlink")
    real = os.path.realpath(path)
    if real != path:
        raise Refused("path is not canonical")
    if not any(_is_under(real, r) and real != r for r in roots):
        raise Refused("path is not inside a root")
    if any(_is_under(real, m) for m in main_roots):
        raise Refused("path is inside a main-checkout root")
    if os.path.islink(os.path.join(path, ".git")):
        raise Refused(".git is a symlink")
    top = os.path.realpath(git.out(["rev-parse", "--show-toplevel"], path).strip())
    if top != real:
        raise Refused(f"git toplevel is {top}")
    if git.out(["status", "--porcelain=v1", "-uall", "--ignore-submodules=none"], path).strip():
        raise Refused("checkout is dirty now")
    gdir = git.out(["rev-parse", "--path-format=absolute", "--git-dir"], path).strip()
    common = git.out(["rev-parse", "--path-format=absolute", "--git-common-dir"], path).strip()
    hidden = hidden_state(path, gdir, common)
    if hidden:
        raise Refused(hidden[0])
    blockers = deletion_scan(path, unlockable)
    if blockers:
        raise Refused("; ".join(blockers[:3]))
    head = git.out(["rev-parse", "--verify", "HEAD"], path).strip()
    if head != co.head:
        raise Refused("HEAD moved since the inventory")
    _check_payload_state(co, path, real, regenerable, co.network_remotes)
    return real


def _check_payload_state(co, path, real, regenerable, urls):
    _, unique = scan_ignored(path, regenerable, project_names(urls))
    if unique:
        raise Refused("ignored files that are not regenerable: " + ", ".join(unique[:3]))
    if co.kind == "clone":
        if git.out(["stash", "list"], path).strip():
            raise Refused("stash present")
        listed = git.out(["worktree", "list", "--porcelain"], path)
        if any(block.strip() and os.path.realpath(block.splitlines()[0].split(" ", 1)[-1]) != real
               and "\nprunable" not in "\n" + block for block in listed.split("\n\n")):
            raise Refused("clone owns linked worktrees")


def _refs(path):
    return ref_snapshot(path)


def _recheck(co: Checkout, roots: list[str], main_roots: list[str],
             keep_patterns: list[str], regenerable: list[str], fetch: bool = True,
             lending: LendingCache | None = None, run_deadline: float | None = None,
             bundled: archive.Bundle | None = None) -> str | None:
    real = _recheck_local(co, roots, main_roots, keep_patterns, regenerable)
    refs = _refs(co.path) if co.kind == "clone" else None
    path = co.path
    fresh = Inspector(main_roots, use_cache=False, keep_patterns=keep_patterns, fetch=fetch,
                      run_deadline=run_deadline)
    try:
        _recheck_remote(co, path, real, fresh, roots, main_roots, keep_patterns, regenerable,
                        lending, bundled)
    finally:
        fresh.close()

    return refs


def _recheck_remote(co: Checkout, path: str, real: str, fresh: Inspector, roots: list[str],
                    main_roots: list[str], keep_patterns: list[str],
                    regenerable: list[str], lending: LendingCache | None = None,
                    bundled: archive.Bundle | None = None) -> None:
    urls, alternates, _ = fresh.resolve_remotes(path)
    for u in co.network_remotes:
        if u not in urls:
            urls.append(u)
    if not urls:
        raise Refused("no network remote")
    _check_payload_state(co, path, real, regenerable, urls)
    if co.kind == "clone":
        lenders, unreadable = lending.get() if lending is not None \
            else lending_scope(roots, main_roots, keep_patterns)
        if unreadable:
            raise Refused("cannot tell who borrows its objects: " + unreadable[0])
        borrowers = borrowers_of(path, lenders)
        if borrowers:
            raise Refused("objects borrowed (alternates) by " + ", ".join(borrowers))
        revs = ["HEAD", "--branches", "--tags"]
    elif co.kind == "worktree":
        revs = ["HEAD"]
    else:
        raise Refused(f"kind {co.kind} is never removed")
    # A clone resolved through a same-root sibling borrows that sibling's objects.
    alternates = list(dict.fromkeys(alternates + co.alternates))
    count, _, errors, missing, added = fresh.unpushed(path, revs, urls, alternates)
    if errors:
        raise Refused("remote check failed: " + errors[0])
    if count and co.superseded:
        if missing:
            raise Refused(f"{count} commit(s) not on a network remote ({missing} remote tip(s) "
                          "missing locally, containment unknown)")
        if count != co.unpushed or _refs(path) != co.codex_refs:
            raise Refused("branches, tags or commits on no remote changed since the inventory")
        _recheck_codex(co, path, urls, list(dict.fromkeys(alternates + added)), fresh, count)
    elif co.merged_superseded:
        if missing:
            raise Refused(f"{count} commit(s) not on a network remote ({missing} remote tip(s) "
                          "missing locally, containment unknown)")
        if count != co.unpushed or (co.kind == "clone" and _refs(path) != co.merged_refs):
            raise Refused("branches, tags or commits on no remote changed since the inventory")
        blocker, merged_on = fresh.merged_facts(path, revs, urls,
                                                list(dict.fromkeys(alternates + added)))
        if blocker or not merged_on:
            raise Refused("no longer merged: "
                          + (blocker or "a file the local commits change differs on the "
                             "integration branch"))
    elif count and bundled is not None:
        # Commits on no remote are fine when every ref that holds them is in
        # the verified bundle, unchanged. Missing remote tips would make the
        # checkout class C (containment unknown): keep it then.
        if missing:
            raise Refused(f"{count} commit(s) not on a network remote ({missing} remote tip(s) "
                          "missing locally, containment unknown)")
        if archive.local_refs(path, co.kind) != bundled.refs:
            raise Refused("refs changed since they were bundled to " + bundled.path)
    elif count:
        why = f"{missing} remote tip(s) missing locally, containment unknown" if missing \
            else (errors[0] if errors else "")
        raise Refused(f"{count} commit(s) not on a network remote" + (f" ({why})" if why else ""))
    if co.scout_round and (scout_round(co) != co.scout_round
                           or not fresh.scout_done(co.scout_round)):
        raise Refused(f"scout round {co.scout_round} has no runner closeout now")
    if co.codex_job and co.codex_closed and not count:
        # The close record may have given this clone the shorter Codex idle
        # threshold (--codex-idle-hours): it must still close the job now.
        if codex_job(co) != co.codex_job or not fresh.codex_closed(co.codex_job, urls)[0]:
            raise Refused(f"Codex job {co.codex_job} is no longer closed (merged.txt/dropped.txt)")


def _recheck_codex(co: Checkout, path: str, urls: list[str], alternates: list[str],
                   fresh: Inspector, count: int) -> None:
    """Re-establish the Codex job clone rule (inventory.codex_superseded) that
    made `co` class A despite commits on no remote: merged.txt or dropped.txt
    still close its job (read again), or, for a legacy clone, the branch is
    still gone from the remote and every patch is on the integration branch
    (fresh ls-remote and cherry)."""
    if codex_job(co) != co.codex_job or not co.codex_job:
        raise Refused("not a Codex job clone any more")
    closed, blocker = fresh.codex_closed(co.codex_job, urls)
    if closed:
        if fresh.unpushed(path, ["HEAD"], urls, alternates, fetch_missing=False)[0] != count:
            raise Refused("local commits on no network branch or tag outside HEAD")
        return
    if co.codex_closed:
        raise Refused(f"Codex job no longer closed: {blocker}")
    branch = git.run(["symbolic-ref", "-q", "--short", "HEAD"], path, check=False).stdout.strip()
    blocker, patches_on = fresh.legacy_codex_facts(path, branch, urls, alternates)
    if blocker or not patches_on:
        raise Refused("legacy Codex job clone no longer superseded: "
                      + (blocker or "not every patch is on the integration branch"))


def _delete_clone(path, expected, unlock=False):
    if not shutil.rmtree.avoids_symlink_attacks:
        raise Refused("descriptor-safe deletion unavailable")
    parent, name = os.path.split(path)
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    parent_fd = os.open(parent, flags)
    try:
        if _fd_path(parent_fd) != parent:
            raise Refused("parent changed since inspection")
        child_fd = os.open(name, flags, dir_fd=parent_fd)
        try:
            current = os.fstat(child_fd)
            if (current.st_dev, current.st_ino) != expected:
                raise Refused("clone replaced since inspection")
            if unlock:
                readonly.unlock(child_fd)
            for entry in os.listdir(child_fd):
                if stat.S_ISDIR(os.stat(entry, dir_fd=child_fd, follow_symlinks=False).st_mode):
                    shutil.rmtree(entry, dir_fd=child_fd)
                else:
                    os.unlink(entry, dir_fd=child_fd)
            current = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
            if (current.st_dev, current.st_ino) != expected:
                raise Refused("clone replaced during deletion")
            os.rmdir(name, dir_fd=parent_fd)
        finally:
            os.close(child_fd)
    finally:
        os.close(parent_fd)


def _unlock_worktree(path, expected):
    """chmod u+w the read-only Go module cache directories of the worktree
    that was inspected (same device and inode), so `git worktree remove`
    does not stop half-way. If git then refuses the removal, those
    directories stay writable (harmless for Go, which only reads them)."""
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        current = os.fstat(fd)
        if (current.st_dev, current.st_ino) != expected:
            raise Refused("worktree replaced since inspection")
        readonly.unlock(fd)
    finally:
        os.close(fd)


def remove_checkout(co: Checkout, roots: list[str], main_roots: list[str],
                    keep_patterns: list[str], regenerable: list[str] | None = None,
                    fetch: bool = True, signals: sig_mod.Signals | None = None,
                    lending: LendingCache | None = None, step_timeout: float | None = None,
                    run_deadline: float | None = None, bundle_to: str | None = None) -> str:
    """Remove one class-A checkout. Returns a one-line outcome; raises Refused.

    With `bundle_to` (an archive root such as ~/workspaces-archive) a class-B
    checkout is removed too: after the local re-checks its HEAD (and, for a
    clone, every branch and tag) is written to a verified full bundle in
    `<bundle_to>/<YYYYMMDD>/bundles/`, and the removal goes on only while the
    checkout's refs are exactly the bundled ones. A bundle that was written
    stays, also when a later re-check refuses the removal (the message names
    it). Class A ignores `bundle_to`.

    All re-checks together are one step of at most `step_timeout` seconds,
    never past `run_deadline` (monotonic); running out of time refuses the
    removal. The deletion itself runs without a deadline, so a budget never
    stops it half-way. `lending` shares the borrowed-objects walk between the
    removals of one run (see LendingCache); without it every clone removal
    walks the roots itself."""
    if co.cls != "A" and not (co.cls == "B" and bundle_to):
        raise Refused(f"class {co.cls}, only class A is removed"
                      + (" (class B with --bundle)" if co.cls == "B" else ""))
    bundled = None
    try:
        initial = os.stat(co.path, follow_symlinks=False)
        expected = (initial.st_dev, initial.st_ino)
        if co.cls == "B":
            try:
                with budget.step(step_timeout, run_deadline):
                    _recheck_local(co, roots, main_roots, keep_patterns, regenerable or [])
            except budget.StepTimeout as exc:
                raise Refused(f"re-checks ran out of time ({exc})") from exc
            try:
                with budget.unbounded():
                    bundled = archive.write(co.path, co.root, co.kind, co.head, bundle_to,
                                            forbidden=roots + main_roots)
            except archive.BundleError as exc:
                raise Refused(f"bundle not written: {exc}") from exc
        try:
            with budget.step(step_timeout, run_deadline):
                refs = _recheck(co, roots, main_roots, keep_patterns, regenerable or [], fetch,
                                lending, run_deadline, bundled)
                live = sig_mod.refresh(signals or sig_mod.Signals())
                blockers = live.apply_blockers()
                if blockers:
                    raise Refused("in-use signals incomplete now: " + "; ".join(blockers))
                reason = sig_mod.protection_reason(co.workspace, live, work_path=co.path)
                if reason:
                    raise Refused(reason)
                if co.kind == "clone" and _refs(co.path) != refs:
                    raise Refused("refs moved during remote or ownership verification")
                unlockable: list[str] = []
                _recheck_local(co, roots, main_roots, keep_patterns, regenerable or [],
                               unlockable)
                if bundled is not None:
                    if archive.local_refs(co.path, co.kind) != bundled.refs:
                        raise Refused("refs changed since they were bundled to " + bundled.path)
                    unsafe = bundled.still_safe()
                    if unsafe:
                        raise Refused(unsafe)
        except budget.StepTimeout as exc:
            raise Refused(f"re-checks ran out of time ({exc})") from exc
        with budget.unbounded():
            if co.kind == "worktree":
                if unlockable:
                    _unlock_worktree(co.path, expected)
                git.out(["worktree", "remove", co.path], co.owner_repo)
                return f"removed worktree {co.path} (git worktree remove)" + _bundled_note(bundled)
            _delete_clone(co.path, expected, bool(unlockable))
            return f"removed clone {co.path}" + _bundled_note(bundled)
    except Refused as exc:
        raise Refused(f"{exc}{_kept_note(bundled)}") from exc
    except GitError as exc:
        raise Refused(f"{exc}{_kept_note(bundled)}") from exc
    except OSError as exc:
        raise Refused(f"delete failed: {exc}{_kept_note(bundled)}") from exc


def _bundled_note(bundled: archive.Bundle | None) -> str:
    return f"; bundled to {bundled.path}" if bundled is not None else ""


def _kept_note(bundled: archive.Bundle | None) -> str:
    """Where the bundle of a refused removal is, said only while it is the
    verified file."""
    if bundled is None:
        return ""
    unsafe = bundled.still_safe()
    return f"; {unsafe}" if unsafe else f"; bundle kept at {bundled.path}"


def prune(repo: str) -> list[str]:
    proc = git.run(["worktree", "prune", "-v"], repo)
    return [ln for ln in (proc.stdout + proc.stderr).splitlines() if ln.strip()]
