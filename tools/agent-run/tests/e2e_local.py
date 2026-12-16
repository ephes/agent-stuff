#!/usr/bin/env python3
"""End-to-end test of agent-run against a LOCAL dev instance of the work app (never the live one).

usage: python3 tests/e2e_local.py --work-ledger <worktree of work-ledger origin/main> [--real-claude]
       python3 tests/e2e_local.py --work-ledger <worktree> --real-vibe

Runs the work app from that worktree (`uv run python manage.py`, config.settings.local, SQLite in a
fresh scratch directory, port 127.0.0.1:<free>), seeds three usage pools with synthetic readings,
an item and two tokens (coordinator; runner+scheduler), and then drives the real `agent-run` CLI:

1. worker run: create -> start -> running -> heartbeat -> finish -> ack (attempt-exact). With
   --real-claude the worker is a real `claude -p` on the main `claude` pool (a one-line answer,
   effort low): the host probe of plan Phase 2. Otherwise a fake binary.
2. Codex-style handoff: an implement run on the codex pool (fake `codex` binary, real
   codex-quota-guard) commits on impl/<job> in a clone of a local bare remote; the runner bundles,
   scans, uploads, proves from a fresh clone and finishes -> handoff stored.
3. Clerk: `agent-run schedule` creates merge-<job> and spawns it; the (fake) clerk fetches the
   bundle the runner downloaded from the work app, merges, records the intent, pushes to the bare
   remote, records `integrated`; finish -> parent merged.
4. Outage: a worker runs while the app is stopped; its result is spooled; after the restart
   `agent-run deliver` delivers it exactly once.
With --real-vibe only one scenario runs instead: a read-only Codex scout as the agent account `vibe`
(`agent-run <name> --run-as vibe`) through the installed root-owned starter (ops-deploy
agent_run_vibe, `sudo -n`), the real `codex` and the real codex-quota-guard: the worker must report
that it runs as vibe and cannot list the owner's home; the report comes back through `collect` and
the workspace is gone afterwards.
The scratch directory is created under $TMPDIR. Exit 0 when every scenario passed. Tokens stay in
files (mode 600) in the scratch directory and are never printed.
"""
import argparse
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

TOOL = Path(__file__).resolve().parents[1]
BIN = TOOL / "bin" / "agent-run"
FAKE = TOOL / "tests" / "fake_agent.py"
sys.path.insert(0, str(TOOL))
from agent_run import api  # noqa: E402

SEED = r'''
import os
from datetime import timedelta
from django.utils import timezone
from apps.work.models import ApiToken, DispatchLock, Item, Stage, UsageLimit, UsagePool, UsageSnapshot
DispatchLock.objects.get_or_create(pk=1)
UsagePool.objects.all().delete()
now = timezone.now()
for slug, provider, account, used, hours in [("claude", "claude", "main", 10, 72),
        ("claude-katharina", "claude", "katharina", 10, 48), ("codex", "codex", "main", 10, 10)]:
    pool = UsagePool.objects.create(slug=slug, provider=provider, account=account,
        worker_model="claude-opus-5-5" if provider == "claude" else "gpt-6.2-sol",
        review_model="claude-opus-5-5" if provider == "claude" else "gpt-6.2-sol")
    UsageLimit.objects.create(pool=pool, window_label="Weekly", worker_cost=1, review_cost=1)
    UsageSnapshot.objects.create(provider=provider, account=account, window_label="Weekly",
        percent_used=used, resets_at=now + timedelta(hours=hours), observed_at=now - timedelta(minutes=1))
Item.objects.create(slug="e2e-item", title="agent-run e2e", project="agent-stuff", stage=Stage.IMPLEMENTING,
    owner="claude", next_action="e2e", checked_at=now)
for scopes, fname in (("coordinator", "coord.token"), ("runner scheduler", "runner.token")):
    t = ApiToken(name="e2e-" + scopes.replace(" ", "-"), scopes=scopes)
    raw = t.set_new_token(); t.save()
    p = os.path.join(os.environ["E2E_DIR"], fname)
    fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    os.write(fd, raw.encode()); os.close(fd)
'''

GIT_ENV = {"GIT_AUTHOR_NAME": "e2e", "GIT_AUTHOR_EMAIL": "e2e@example.invalid",
           "GIT_COMMITTER_NAME": "e2e", "GIT_COMMITTER_EMAIL": "e2e@example.invalid"}


class E2E:
    def __init__(self, wl, real_claude, host):
        self.wl, self.real_claude, self.host = Path(wl), real_claude, host
        self.dir = Path(tempfile.mkdtemp(prefix="agent-run-e2e-")).resolve()
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self.server = None
        self.denv = dict(os.environ, DJANGO_SETTINGS_MODULE="config.settings.local",
                         DATABASE_URL=f"sqlite:///{self.dir}/db.sqlite3", E2E_DIR=str(self.dir),
                         RUNS_PAUSE_MARKER=str(self.dir / "paused-marker"))
        self.results = []

    def manage(self, *args, **kw):
        return subprocess.run(["uv", "run", "python", "manage.py", *args], cwd=self.wl,
                              env=self.denv, check=True, capture_output=True, text=True, **kw)

    def setup(self):
        self.manage("migrate", "--noinput")
        self.manage("shell", "-c", SEED)
        self.coord = api.Client(self.url, (self.dir / "coord.token").read_text().strip(), "e2e")
        self.runner_token = (self.dir / "runner.token").read_text().strip()
        bare = self.dir / "remotes" / "ephes" / "demo.git"
        bare.parent.mkdir(parents=True)
        self.git("init", "-q", "--bare", "-b", "main", str(bare))
        seed = self.dir / "seed"
        self.git("clone", "-q", str(bare), str(seed))
        (seed / "README").write_text("e2e\n")
        self.git("add", "-A", cwd=seed)
        self.git("commit", "-qm", "init", cwd=seed)
        self.git("push", "-q", "origin", "HEAD:main", cwd=seed)
        self.bare = bare

    def git(self, *args, cwd=None):
        return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True,
                              env=dict(os.environ, **GIT_ENV)).stdout.strip()

    def start_server(self):
        log = open(self.dir / "server.log", "ab")
        self.server = subprocess.Popen(
            ["uv", "run", "python", "manage.py", "runserver", "--noreload", f"127.0.0.1:{self.port}"],
            cwd=self.wl, env=self.denv, stdout=log, stderr=log)
        for _ in range(120):
            try:
                self.coord.call("GET", "/api/flags")
                return
            except api.Unreachable:
                time.sleep(0.5)
        raise SystemExit("work app did not come up; see " + str(self.dir / "server.log"))

    def stop_server(self):
        if self.server and self.server.poll() is None:
            self.server.terminate()  # our own child (recorded Popen), never a pattern kill
            self.server.wait(timeout=30)
        self.server = None

    def env(self, **extra):
        e = {k: v for k, v in os.environ.items() if not k.startswith(("AGENT_RUN", "WORK_"))}
        e.update(GIT_ENV)
        e.update(WORK_API_URL=self.url, WORK_API_TOKEN=self.runner_token, AGENT_RUN_ENV=os.devnull,
                 AGENT_RUN_STATE=str(self.dir / "state"), AGENT_RUN_WORKSPACES=str(self.dir / "ws"),
                 AGENT_RUN_HOST=self.host, AGENT_RUN_CODEX=str(FAKE),
                 AGENT_RUN_GIT_URL=f"file://{self.dir}/remotes/{{repo}}.git",
                 AGENT_RUN_PROJECTS=str(self.dir / "projects"), AGENT_RUN_HEARTBEAT="2",
                 AGENT_RUN_RETRY_DELAY="1", AGENT_RUN_DELIVER_DEADLINE="5", WORK_AGENT="e2e",
                 U=str(self.bare))
        if not self.real_claude:
            e["AGENT_RUN_CLAUDE"] = str(FAKE)
        e.update(extra)
        return e

    def agent_run(self, *args, **extra):
        return subprocess.run([sys.executable, str(BIN), *args], env=self.env(**extra),
                              capture_output=True, text=True, timeout=1800)

    def run(self, name):
        return self.coord.get_run(name)

    def check(self, label, ok, detail=""):
        self.results.append((label, bool(ok)))
        print(f"{'PASS' if ok else 'FAIL'} {label}{(': ' + detail) if detail and not ok else ''}",
              flush=True)

    # scenarios -----------------------------------------------------------------------------
    def worker(self):
        brief = ("Reply with exactly the text `agent-run e2e probe ok` and nothing else. Do not use"
                 " any tools.\n") if self.real_claude else "FAKE: sleep 3\n"
        self.coord.create_run({"name": "e2e-worker", "kind": "worker", "item": "e2e-item",
                               "integrates": False, "brief": brief, "account": "claude",
                               "model": "claude-opus-5-5", "effort": "low"})
        r = self.agent_run("e2e-worker")
        run = self.run("e2e-worker")
        att = run.get("last_attempt") or {}
        self.check("worker: runner exit 0", r.returncode == 0, r.stderr[-800:])
        self.check("worker: run finished", run.get("state") == "finished", run.get("state"))
        self.check("worker: process group registered", att.get("pgid") and att.get("process_start_time"))
        report = next((a.get("report", "") for a in run.get("attempts", [])
                       if a.get("attempt_id") == att.get("attempt_id")), "")
        if self.real_claude:
            self.check("worker: real claude answered", "agent-run e2e probe ok" in report, report[:300])
        self.coord.call("POST", "/api/runs/e2e-worker/ack", {"attempt_id": att.get("attempt_id")})
        run = self.run("e2e-worker")
        self.check("worker: acknowledged (attempt-exact)",
                   not run.get("unacknowledged") and run.get("acknowledged_attempt"), json.dumps(run)[:300])

    def vibe_scout(self):
        """A real read-only Codex scout as the agent account through the installed starter."""
        brief = ("Read-only check, no file changes. Run exactly: `id -un; pwd; ls /Users/jochen 2>&1 | head -1`."
                 " Then answer with three lines: `user=<output of id -un>`, `dir=<output of pwd>` and"
                 " `owner-home=<listed or denied>`.\n")
        self.coord.create_run({"name": "e2e-vibe-scout", "kind": "scout", "item": "e2e-item",
                               "integrates": False, "brief": brief, "account": "codex",
                               "model": "gpt-6.2-sol", "effort": "medium"})
        env = {k: v for k, v in self.env().items() if k != "AGENT_RUN_CODEX"}
        r = subprocess.run([sys.executable, str(BIN), "e2e-vibe-scout", "--run-as", "vibe"], env=env,
                           capture_output=True, text=True, timeout=1800)
        run = self.run("e2e-vibe-scout")
        att = run.get("last_attempt") or {}
        report = next((a.get("report", "") for a in run.get("attempts", [])
                       if a.get("attempt_id") == att.get("attempt_id")), "")
        print(r.stderr.strip(), flush=True)
        self.check("vibe: runner exit 0", r.returncode == 0, r.stderr[-800:])
        self.check("vibe: run finished on the codex pool",
                   run.get("state") == "finished" and att.get("pool") == "codex", f"{run.get('state')} {att}")
        self.check("vibe: started through the starter", "run-as=vibe profile=codex-scout" in r.stderr)
        self.check("vibe: worker ran as vibe", "user=vibe" in report, report[:500])
        self.check("vibe: owner home denied", "denied" in report.lower(), report[:500])
        ws = [line for line in report.splitlines() if line.startswith("dir=")]
        self.check("vibe: workspace below /Users/vibe/workspaces",
                   bool(ws) and ws[0].startswith("dir=/Users/vibe/workspaces/ws-e2e-vibe-scout-"), report[:500])
        state_dir = self.dir / "state" / "e2e-vibe-scout"
        adir = next(d for d in state_dir.iterdir() if d.is_dir())
        log = (adir / "worker.log").read_text(errors="replace")
        self.check("vibe: event stream in worker.log", '"type":"turn.completed"' in log.replace(" ", ""),
                   log[-500:])
        status = subprocess.run(["/usr/bin/sudo", "-n", "/usr/local/libexec/agent-run-vibe/agent-run-vibe",
                                 "status"], input=adir.name + "\n", capture_output=True, text=True)
        self.check("vibe: run record removed by cleanup", '"unknown"' in status.stdout, status.stdout)
        print("vibe report:\n" + report.strip(), flush=True)

    def handoff_and_clerk(self):
        ws = '"$AGENT_RUN_WORKSPACES/ws-e2e-impl"'
        brief = (f"FAKE: mkdir -p {ws} && cd {ws} && git clone -q \"$U\" demo && cd demo && "
                 "git switch -q -c impl/e2e-impl && echo feature > feature.txt && git add feature.txt"
                 " && git commit -qm 'Add feature'\n")
        self.coord.create_run({"name": "e2e-impl", "kind": "implement", "item": "e2e-item",
                               "repo": "ephes/demo", "integrates": False, "brief": brief})
        r = self.agent_run("e2e-impl")
        run = self.run("e2e-impl")
        self.check("implement: runner exit 0", r.returncode == 0, r.stderr[-800:])
        self.check("implement: codex pool", (run.get("last_attempt") or {}).get("pool") == "codex",
                   str(run.get("last_attempt"))[:300])
        self.check("implement: handoff stored", run.get("handoff_state") == "stored",
                   f"{run.get('handoff_state')} {run.get('handoff_detail')}")
        # the clerk through the planner tick (scheduler_host = this host)
        self.coord.call("PUT", "/api/flags/scheduler_host", {"value": self.host, "reason": "e2e"})
        steps = ["c=\"$AGENT_RUN_WORKSPACES/ws-merge-e2e-impl\" && git clone -q \"$U\" \"$c\"",
                 "cd \"$c\" && git fetch -q \"$AGENT_RUN_DIR/handoff.bundle\" impl/e2e-impl",
                 "git merge -q --ff-only FETCH_HEAD",
                 f"{BIN} intent --sha $(git rev-parse HEAD) --branch main --deploy-target none",
                 "git push -q origin HEAD:main",
                 f"{BIN} integrated --sha $(git rev-parse HEAD) --deploy none"]
        r = self.agent_run("schedule", AGENT_RUN_CLAUDE=str(FAKE))
        self.check("schedule: tick ran", r.returncode == 0, r.stderr[-500:])
        try:
            clerk = self.run("merge-e2e-impl")
        except api.ApiError as exc:
            self.check("schedule: clerk run created", False, str(exc))
            return
        self.check("schedule: clerk run created", clerk.get("parent") == "e2e-impl")
        # The scheduled clerk has the template brief; the fake model runs no merge, so the clerk
        # ends without an intent: failed, and the handoff stays with it (no_intent path).
        deadline = time.time() + 300
        while time.time() < deadline and self.run("merge-e2e-impl").get("state") in ("queued", "running"):
            time.sleep(2)
        clerk = self.run("merge-e2e-impl")
        self.check("clerk (template brief, no merge): failed and handoff kept",
                   clerk.get("state") == "failed" and self.run("e2e-impl").get("handoff_state") == "integrating",
                   f"{clerk.get('state')} {self.run('e2e-impl').get('handoff_state')}")
        # The merge path: a second job whose clerk brief scripts fetch, merge, intent, push and
        # integrated (a run's brief is fixed at create, so this is a separate job).
        self.scripted_clerk(steps)

    def scripted_clerk(self, steps):
        ws = '"$AGENT_RUN_WORKSPACES/ws-e2e-impl2"'
        brief = (f"FAKE: mkdir -p {ws} && cd {ws} && git clone -q \"$U\" demo && cd demo && "
                 "git switch -q -c impl/e2e-impl2 && echo two > two.txt && git add two.txt"
                 " && git commit -qm 'Add two'\n")
        self.coord.create_run({"name": "e2e-impl2", "kind": "implement", "item": "e2e-item",
                               "repo": "ephes/demo2", "integrates": False, "brief": brief})
        bare2 = self.dir / "remotes" / "ephes" / "demo2.git"
        self.git("clone", "-q", "--bare", str(self.bare), str(bare2))
        r = self.agent_run("e2e-impl2", U=str(bare2))
        self.check("implement 2: handoff stored", self.run("e2e-impl2").get("handoff_state") == "stored",
                   r.stderr[-500:])
        steps = [s.replace("e2e-impl", "e2e-impl2") for s in steps]
        self.coord.create_run({"name": "merge-e2e-impl2", "kind": "clerk", "parent": "e2e-impl2",
                               "item": "e2e-item", "repo": "ephes/demo2", "integrates": True,
                               "brief": "FAKE: " + " && ".join(steps) + "\n"})
        r = self.agent_run("merge-e2e-impl2", U=str(bare2), AGENT_RUN_CLAUDE=str(FAKE))
        clerk, job = self.run("merge-e2e-impl2"), self.run("e2e-impl2")
        head = self.git("rev-parse", "main", cwd=bare2)
        self.check("clerk: runner exit 0", r.returncode == 0, r.stderr[-800:])
        self.check("clerk: finished with merge sha", clerk.get("state") == "finished", clerk.get("state"))
        self.check("clerk: parent merged at the pushed head",
                   job.get("handoff_state") == "merged" and job.get("handoff_detail") == head,
                   f"{job.get('handoff_state')} {job.get('handoff_detail')} {head}")
        self.check("clerk: parent released", job.get("cleanup") == "released", job.get("cleanup"))

    def outage(self):
        self.coord.create_run({"name": "e2e-outage", "kind": "worker", "item": "e2e-item",
                               "integrates": False, "brief": "FAKE: sleep 15\n",
                               "account": "claude", "model": "claude-opus-5-5",
                               "effort": "low"})
        p = subprocess.Popen([sys.executable, str(BIN), "e2e-outage"],
                             env=self.env(AGENT_RUN_CLAUDE=str(FAKE)),
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        deadline = time.time() + 60
        while time.time() < deadline and self.run("e2e-outage").get("state") != "running":
            time.sleep(0.5)
        time.sleep(2)
        self.stop_server()
        out, err = p.communicate(timeout=600)
        state_dir = self.dir / "state" / "e2e-outage"
        adirs = [d for d in state_dir.iterdir() if d.is_dir()]
        spooled = len(adirs) == 1 and (adirs[0] / "result.json").exists() and \
            not (adirs[0] / "delivered.json").exists()
        self.check("outage: result spooled while the app is away", spooled and p.returncode == 1,
                   err[-500:])
        self.start_server()
        r = self.agent_run("deliver", "--no-start")
        r2 = self.agent_run("deliver", "--no-start")
        run = self.run("e2e-outage")
        self.check("outage: delivered after restart", run.get("state") == "finished" and
                   (adirs[0] / "delivered.json").exists(), r.stderr[-500:] + r2.stderr[-300:])
        attempts = run.get("attempts", [])
        self.check("outage: exactly one attempt, one result", len(attempts) == 1, str(len(attempts)))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--work-ledger", required=True)
    ap.add_argument("--real-claude", action="store_true")
    ap.add_argument("--real-vibe", action="store_true",
                    help="only a real read-only Codex scout as vibe through the installed starter")
    ap.add_argument("--host", default=socket.gethostname().split(".")[0].lower())
    a = ap.parse_args()
    e = E2E(a.work_ledger, a.real_claude, a.host)
    print(f"scratch: {e.dir}", flush=True)
    try:
        e.setup()
        e.start_server()
        if a.real_vibe:
            e.vibe_scout()
        else:
            e.worker()
            e.handoff_and_clerk()
            e.outage()
    finally:
        e.stop_server()
    failed = [label for label, ok in e.results if not ok]
    print(f"{len(e.results) - len(failed)}/{len(e.results)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
