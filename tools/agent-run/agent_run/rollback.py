"""Rollback window (plan coord-state-work-app, Phase 3 "Rückweg"): hand a stored implementation
handoff from the work app back to the old file-based pipeline.

The old automerge (``katharina/automerge.sh``) starts a clerk for a ``codex/parked.txt`` line
``<job>\\t<repo>\\t<branch>`` once ``codex/<job>.out`` holds "## Runner closeout" and the clone
``<ws-base>/ws-cx-<job>/<repo>`` has the branch. A handoff made after the cutover exists only as a
bundle in the work app, so this writes exactly that: a fresh clone of the remote with the bundle's
head on ``codex-q/<job>``, ``<job>.md`` (the run's brief), ``<job>.out`` (its report plus a closeout
with HANDOFF/CLONE lines) and, last, the parked line. Dry run by default; nothing in the work app
changes."""
from __future__ import annotations

import fcntl
import os
import tempfile
from contextlib import ExitStack
from pathlib import Path

from . import api, handoff, store

RESTORABLE = ("stored",)


def plan(client, name, coord_dir, ws_base):
    """What a restore of ``name`` would write, or the reason it cannot. Returns (steps, error)."""
    store.check_name(name)
    run = client.get_run(name)
    if run.get("kind") != "implement":
        return run, None, f"{name} is a {run.get('kind')} run; only implementation handoffs are restored"
    state = run.get("handoff_state")
    if state not in RESTORABLE:
        hint = " (cancel its clerk first: work run cancel merge-" + name + ")" if state == "integrating" else ""
        return run, None, f"{name}: handoff is {state}, only a stored handoff is restored{hint}"
    bundle = run.get("bundle") or {}
    if not bundle.get("verified"):
        return run, None, f"{name}: no verified bundle in the work app"
    repo = run.get("repo") or ""
    short = repo.rstrip("/").split("/")[-1].removesuffix(".git")
    if not short:
        return run, None, f"{name}: the run names no repository"
    cx = Path(coord_dir) / "codex"
    if not cx.is_dir():
        return run, None, f"{cx} is not a directory (rename the frozen directory back first)"
    clone = Path(ws_base) / f"ws-cx-{name}" / short
    branch = f"codex-q/{name}"
    parked = cx / "parked.txt"
    lines = parked.read_text().splitlines() if parked.exists() else []
    if any(line.split("\t")[0] == name for line in lines):
        return run, None, f"{name} is already in {parked}"
    for f in ("merged.txt", "dropped.txt"):
        p = cx / f
        if p.exists() and any(line.split("\t")[0] == name for line in p.read_text().splitlines()):
            return run, None, f"{name} is already closed in {p}"
    attempt = next((a for a in run.get("attempts", []) if a.get("attempt_id") == bundle["attempt_id"]), None)
    if attempt is None:
        return run, None, f"{name}: bundle attempt missing from run detail"
    steps = {"repo": repo, "short": short, "clone": clone, "branch": branch, "head": bundle["head"],
             "attempt_id": bundle["attempt_id"], "sha256": bundle["sha256"],
             "md": cx / f"{name}.md", "out": cx / f"{name}.out", "parked": parked,
             "parked_line": f"{name}\t{short}\t{branch}"}
    report = (attempt.get("report") or "").rstrip("\n")
    steps["files"] = {
        steps["md"]: (run.get("brief") or "").encode(),
        steps["out"]: (f"{report}\n\n## Runner closeout\n"
                       f"restored from work app attempt {steps['attempt_id']} by agent-run rollback-handoff\n"
                       f"HANDOFF {clone} {branch} {steps['head']}\n"
                       f"CLONE {clone} {branch} {steps['head']}\n").encode(),
    }
    check_partial(steps)
    return run, steps, None


def identity(steps):
    return {**{k: steps[k] for k in ("repo", "attempt_id", "head", "sha256", "branch")},
            "clone": str(steps["clone"].absolute()), "coord": str(steps["parked"].parent.resolve())}


def local_refs(clone):
    """Every ref that can hold local work (branches, stash, tags, notes); a fetch may move refs/remotes."""
    refs = handoff.git("for-each-ref", "--format=%(refname) %(objectname)", cwd=clone).stdout
    return "".join(line for line in refs.splitlines(True) if not line.startswith("refs/remotes/"))


def append_row(path, row):
    """Append ``row`` in one write; undo a partial one (full disk), which a retry would take for the entry.
    Not a file replacement: that could drop a row another writer appends meanwhile."""
    data = (row + "\n").encode()
    with open(path, "a+b", buffering=0) as fh:
        start = fh.seek(0, os.SEEK_END)
        if start:
            fh.seek(start - 1)
            if fh.read(1) != b"\n":
                data = b"\n" + data
        written = fh.write(data)
        if written != len(data):
            if os.fstat(fh.fileno()).st_size == start + written:
                fh.truncate(start)
            raise OSError(f"{path}: incomplete write, row not added")
        os.fsync(fh.fileno())


def check_partial(steps, *, complete=False):
    clone = steps["clone"]
    if complete or os.path.lexists(clone):
        marker = clone / ".git" / "rollback-handoff.json"
        if (clone.is_symlink() or not (clone / ".git").is_dir() or (clone / ".git").is_symlink()
                or not marker.is_file() or marker.is_symlink()):
            raise handoff.HandoffError(f"{clone}: existing clone has no rollback provenance")
        saved = store.read_json(marker)
        if (not isinstance(saved, dict) or saved.get("identity") != identity(steps)
                or saved.get("refs") != local_refs(clone)
                or saved.get("checkout") != handoff.git("symbolic-ref", "-q", "HEAD", cwd=clone).stdout.strip()
                or handoff.git("config", "--get", "remote.origin.url", cwd=clone).stdout.strip()
                != handoff.remote_url(steps["repo"])
                or handoff.git("status", "--porcelain", "--untracked-files=all", cwd=clone).stdout):
            raise handoff.HandoffError(f"{clone}: rollback identity, refs or working tree changed")
    for path, data in steps["files"].items():
        if (complete or os.path.lexists(path)) and (path.is_symlink() or not path.is_file() or path.read_bytes() != data
                                    or (path == steps["out"] and not clone.exists())):
            raise handoff.HandoffError(f"{path}: conflicting handoff file")


def prepare_clone(client, name, steps):
    final = steps["clone"]
    head, branch = steps["head"], steps["branch"]
    final.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".rollback-", dir=final.parent) as tmp:
        clone = Path(tmp) / "clone"
        dest = Path(tmp) / "handoff.bundle"
        digest, meta = client.download_bundle(name, steps["attempt_id"], dest)
        if digest != steps["sha256"] or meta.get("head") != head:
            raise handoff.HandoffError(f"{name}: downloaded bundle does not match the stored hash/head")
        handoff.git("clone", "--quiet", "--no-tags", handoff.remote_url(steps["repo"]), str(clone),
                    timeout=1800)
        handoff.git("bundle", "verify", "--quiet", str(dest), cwd=clone)
        heads = handoff.git("bundle", "list-heads", str(dest), cwd=clone).stdout.split("\n")
        refs = [ref for sha, _, ref in (line.partition(" ") for line in heads if line)
                if sha == head and ref.startswith("refs/heads/")]
        if not refs:
            raise handoff.HandoffError(f"{name}: the bundle has no branch at {head[:12]}")
        handoff.git("fetch", "--quiet", str(dest), f"{refs[0]}:refs/heads/{branch}", cwd=clone)
        if handoff.git("rev-parse", f"refs/heads/{branch}", cwd=clone).stdout.strip() != head:
            raise handoff.HandoffError(f"{name}: restored branch does not match bundle head")
        store.write_json(clone / ".git" / "rollback-handoff.json", {
            "identity": identity(steps), "refs": local_refs(clone),
            "checkout": handoff.git("symbolic-ref", "HEAD", cwd=clone).stdout.strip(),
        })
        clone.rename(final)


def restore(client, name, steps, log=print):
    clone, head, branch = steps["clone"], steps["head"], steps["branch"]
    if not steps["clone"].exists():
        prepare_clone(client, name, steps)
    for path, data in steps["files"].items():
        if not path.exists():
            store.atomic_write(path, data)
    check_partial(steps, complete=True)
    append_row(steps["parked"], steps["parked_line"])
    log(f"restored {name}: {clone} {branch} {head[:12]}; parked line appended")


def main(args, client, out=print):
    coord_dir = Path(args.coord_dir).expanduser()
    ws_base = Path(args.ws_base or store.workspaces()).expanduser()
    failed = 0
    for name in args.names:
        try:
            with ExitStack() as stack:
                if args.apply and (coord_dir / "codex").is_dir():
                    lock = stack.enter_context((coord_dir / "codex" / ".rollback-handoff.lock").open("a"))
                    fcntl.flock(lock, fcntl.LOCK_EX)
                _, steps, error = plan(client, name, coord_dir, ws_base)
                if error:
                    out(f"REFUSED {error}")
                    failed += 1
                    continue
                out(f"{name}: restore {steps['repo']} into {steps['clone']}, {steps['branch']} at "
                    f"{steps['head'][:12]}, write {steps['md'].name} and {steps['out'].name}, "
                    f"append '{steps['parked_line']}' to {steps['parked']}")
                if args.apply:
                    restore(client, name, steps, out)
        except (api.DownloadInterrupted, handoff.HandoffError, OSError, ValueError) as exc:
            out(f"FAILED {name}: {exc}")
            failed += 1
    if not args.apply and not failed:
        out("dry run: nothing written (--apply restores)")
    return 1 if failed else 0
