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

import os
import tempfile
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
    if clone.exists():
        return run, None, f"{clone} exists already"
    if (cx / f"{name}.out").exists():
        return run, None, f"{cx / (name + '.out')} exists already"
    steps = {"repo": repo, "short": short, "clone": clone, "branch": branch, "head": bundle["head"],
             "attempt_id": bundle["attempt_id"], "sha256": bundle["sha256"],
             "md": cx / f"{name}.md", "out": cx / f"{name}.out", "parked": parked,
             "parked_line": f"{name}\t{short}\t{branch}"}
    return run, steps, None


def restore(client, name, run, steps, log=print):
    """Clone, fetch the bundle's head onto codex-q/<job>, write .md/.out, append the parked line."""
    clone, head, branch = steps["clone"], steps["head"], steps["branch"]
    with tempfile.TemporaryDirectory(prefix="agent-run-rollback-") as tmp:
        dest = Path(tmp) / "handoff.bundle"
        digest, meta = client.download_bundle(name, steps["attempt_id"], dest)
        if digest != steps["sha256"] or meta.get("head") != head:
            raise handoff.HandoffError(f"{name}: downloaded bundle does not match the stored hash/head")
        clone.parent.mkdir(parents=True, exist_ok=True)
        handoff.git("clone", "--quiet", "--no-tags", handoff.remote_url(steps["repo"]), str(clone),
                    timeout=1800)
        handoff.git("bundle", "verify", "--quiet", str(dest), cwd=clone)
        heads = handoff.git("bundle", "list-heads", str(dest), cwd=clone).stdout.split("\n")
        refs = [ref for sha, _, ref in (line.partition(" ") for line in heads if line)
                if sha == head and ref.startswith("refs/heads/")]
        if not refs:
            raise handoff.HandoffError(f"{name}: the bundle has no branch at {head[:12]}")
        handoff.git("fetch", "--quiet", str(dest), f"{refs[0]}:refs/heads/{branch}", cwd=clone)
    got = handoff.git("rev-parse", f"refs/heads/{branch}", cwd=clone).stdout.strip()
    if got != head:
        raise handoff.HandoffError(f"{name}: {branch} is at {got[:12]}, expected {head[:12]}")
    attempts = run.get("attempts") or []
    report = next((a.get("report") for a in reversed(attempts) if a.get("report")), "") or ""
    store.atomic_write(steps["md"], (run.get("brief") or "").encode())
    out = (report.rstrip("\n") + "\n\n## Runner closeout\n"
           f"restored from the work app by agent-run rollback-handoff at {store.iso()}\n"
           f"HANDOFF {clone} {branch} {head}\n"
           f"CLONE {clone} {branch} {head}\n")
    store.atomic_write(steps["out"], out.encode())
    with open(steps["parked"], "a", encoding="utf-8") as fh:
        fh.write(steps["parked_line"] + "\n")
        fh.flush()
        os.fsync(fh.fileno())
    log(f"restored {name}: {clone} {branch} {head[:12]}; parked line appended")


def main(args, client, out=print):
    coord_dir = Path(args.coord_dir).expanduser()
    ws_base = Path(args.ws_base or store.workspaces()).expanduser()
    failed = 0
    for name in args.names:
        try:
            run, steps, error = plan(client, name, coord_dir, ws_base)
        except ValueError as exc:
            out(f"{name}: {exc}")
            failed += 1
            continue
        if error:
            out(f"REFUSED {error}")
            failed += 1
            continue
        out(f"{name}: clone {steps['repo']} into {steps['clone']}, {steps['branch']} at "
            f"{steps['head'][:12]}, write {steps['md'].name} and {steps['out'].name}, "
            f"append '{steps['parked_line']}' to {steps['parked']}")
        if not args.apply:
            continue
        try:
            restore(client, name, run, steps, out)
        except (api.DownloadInterrupted, handoff.HandoffError, OSError, ValueError) as exc:
            out(f"FAILED {name}: {exc}")
            failed += 1
    if not args.apply and not failed:
        out("dry run: nothing written (--apply restores)")
    return 1 if failed else 0
