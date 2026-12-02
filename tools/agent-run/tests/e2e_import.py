#!/usr/bin/env python3
"""Cutover import against a LOCAL dev instance of the work app (never the live one).

usage: python3 tests/e2e_import.py --work-ledger <work-ledger worktree> --coord-dir <COPY of the
       coordination directory> [--ws-base ~/workspaces]

Starts the work app from the worktree (scratch SQLite, 127.0.0.1:<free>, as tests/e2e_local.py), runs
`agent-run import --apply` against the copy twice and checks: the first run imports every importable
job, the second only replays (idempotent by name), the counts in the app match the dry-run summary,
and every open handoff with a bundle ended `stored` (fetch proof from a fresh clone of the real
remote). Then the rollback probe: `agent-run rollback-handoff` restores every stored handoff from
the app into a scratch copy of the directory's codex/ lists and scratch clones (never --ws-base) and
checks the branch head. The clones under --ws-base are only read. Exit 0 when everything matched.
"""
import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

TOOL = Path(__file__).resolve().parents[1]
BIN = TOOL / "bin" / "agent-run"
sys.path.insert(0, str(TOOL))
sys.path.insert(0, str(TOOL / "tests"))
from e2e_local import E2E  # noqa: E402

ITEM = r'''
from django.utils import timezone
from apps.work.models import Item, Stage
Item.objects.get_or_create(slug="coord-state-work-app", defaults=dict(title="import", project="work-ledger",
    stage=Stage.IMPLEMENTING, owner="claude", next_action="cutover", checked_at=timezone.now()))
'''


def summary_of(text):
    start = 0 if text.startswith("{") else text.index("\n{") + 1
    depth = 0
    for i, ch in enumerate(text[start:], start):
        depth += ch == "{"
        depth -= ch == "}"
        if depth == 0:
            return json.loads(text[start:i + 1])
    raise ValueError("no summary")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--work-ledger", required=True)
    ap.add_argument("--coord-dir", required=True)
    ap.add_argument("--ws-base", default=str(Path("~/workspaces").expanduser()))
    a = ap.parse_args()
    e = E2E(a.work_ledger, False, "studio")
    e.manage("migrate", "--noinput")
    e.manage("shell", "-c", __import__("e2e_local").SEED)
    e.manage("shell", "-c", ITEM)
    token = (e.dir / "coord.token").read_text().strip()
    e.coord = __import__("agent_run.api", fromlist=["Client"]).Client(e.url, token, "e2e-import")
    env = {k: v for k, v in os.environ.items() if not k.startswith(("AGENT_RUN", "WORK_"))}
    env.update(WORK_API_URL=e.url, WORK_API_TOKEN=token, WORK_AGENT="e2e-import")
    cmd = [sys.executable, str(BIN), "import", "--coord-dir", a.coord_dir, "--ws-base", a.ws_base,
           "--workdir", str(e.dir / "bundles"), "--no-process-check", "--env-file", os.devnull,
           "--item", "coord-state-work-app"]
    failures = []
    e.start_server()
    try:
        runs = []
        for label in ("first", "second"):
            p = subprocess.run(cmd + ["--apply"], env=env, capture_output=True, text=True, timeout=7200)
            (e.dir / f"apply-{label}.log").write_text(p.stdout + p.stderr)
            print(f"apply {label}: exit {p.returncode}; log {e.dir}/apply-{label}.log")
            if p.returncode != 0:
                failures.append(f"apply {label} exit {p.returncode}")
            runs.append(p.stdout)
        stats = summary_of(runs[0])
        listed = e.coord.list_runs(limit=500)
        by_state, by_kind, ack = {}, {}, 0
        for r in listed:
            by_state[r["state"]] = by_state.get(r["state"], 0) + 1
            by_kind[r["kind"]] = by_kind.get(r["kind"], 0) + 1
            ack += not r["unacknowledged"]
        checks = {"runs": (len(listed), stats["import"]), "states": (by_state, stats["states"]),
                  "kinds": (by_kind, stats["kinds"]), "acknowledged": (ack, stats["acknowledged"]),
                  "sources": ({r["source"] for r in listed}, {"import"})}
        stored = [r["name"] for r in e.coord.list_runs(kind="implement", handoff_state="stored")]
        pending = [r["name"] for r in e.coord.list_runs(kind="implement", handoff_state="pending")]
        checks["pending handoffs"] = (len(pending), 0)
        checks["stored handoffs"] = (len(stored), stats["handoffs"].get("pending", 0))
        # agent-run schedule creates merge-<job> only for a stored handoff without a clerk.
        checks["stored handoffs without clerk"] = (
            [n for n in stored if not e.coord.list_runs(kind="clerk", parent=n)], stored)
        second = runs[1].splitlines()[-1] if runs[1] else ""
        print(f"second run: {second}")
        for name, (got, want) in checks.items():
            ok = got == want
            print(f"{'ok  ' if ok else 'FAIL'} {name}: {got}" + ("" if ok else f" (expected {want})"))
            if not ok:
                failures.append(name)
        print(f"stored handoffs: {stored}")
        # Rollback probe: into scratch copies only.
        probe = e.dir / "rollback" / "coordination"
        (probe / "codex").mkdir(parents=True)
        for f in ("parked.txt", "merged.txt", "dropped.txt"):
            src = Path(a.coord_dir) / "codex" / f
            if src.exists():
                (probe / "codex" / f).write_bytes(src.read_bytes())
        if stored:
            # An imported handoff is already in the copied parked.txt; drop its line so the probe
            # exercises the restore path for it (the real rollback restores only post-cutover runs).
            parked = probe / "codex" / "parked.txt"
            keep = [ln for ln in parked.read_text().splitlines() if ln.split("\t")[0] not in stored]
            parked.write_text("".join(ln + "\n" for ln in keep))
            p = subprocess.run([sys.executable, str(BIN), "rollback-handoff", *stored, "--coord-dir", str(probe),
                                "--ws-base", str(e.dir / "rollback" / "ws"), "--env-file", os.devnull,
                                "--apply"], env=env, capture_output=True, text=True, timeout=3600)
            (e.dir / "rollback.log").write_text(p.stdout + p.stderr)
            print(f"rollback probe: exit {p.returncode}; log {e.dir}/rollback.log")
            if p.returncode != 0:
                failures.append("rollback probe")
            for name in stored:
                run = e.coord.get_run(name)
                clone = next((e.dir / "rollback" / "ws" / f"ws-cx-{name}").glob("*/.git"), None)
                head = subprocess.run(["git", "rev-parse", f"refs/heads/codex-q/{name}"], cwd=clone.parent,
                                      capture_output=True, text=True).stdout.strip() if clone else ""
                ok = head == run["bundle"]["head"] and "## Runner closeout" in (
                    probe / "codex" / f"{name}.out").read_text()
                print(f"{'ok  ' if ok else 'FAIL'} rollback {name}: codex-q/{name} at {head[:12] or '-'}")
                if not ok:
                    failures.append(f"rollback {name}")
    finally:
        e.stop_server()
    print("PASS" if not failures else f"FAILED: {failures}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
