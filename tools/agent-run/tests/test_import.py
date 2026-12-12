"""Cutover import (plan § 4 Phase 3 steps 2-3) and the rollback restore of a handoff, against a
synthetic old coordination directory, local bare remotes and a recording fake client."""
import hashlib
import json
import os
import resource
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

TOOL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOL))

from agent_run import api, handoff, importer, rollback  # noqa: E402
from tests.test_agent_run import GIT_ENV, git  # noqa: E402

SHA = "a" * 40


class FakeClient:
    """Records import calls; keeps bundles per job like the work app."""

    def __init__(self):
        self.imported, self.uploads, self.proofs, self.flags, self.runs, self.gets = [], {}, [], [], {}, []

    def import_run(self, record):
        self.imported.append(record)
        name = record["run"]["name"]
        handoff_state = (record.get("handoff") or {}).get("state")
        run = {"name": name, "kind": record["run"]["kind"], "handoff_state": handoff_state,
               "bundle": None, "repo": record["run"].get("repo", "")}
        self.runs[name] = run
        return run

    def upload_bundle(self, attempt_id, path, head, base, sha256):
        self.uploads[attempt_id] = (Path(path).read_bytes(), head, base, sha256)

    def download_bundle(self, job, attempt_id, dest):
        data, head, base, sha256 = self.uploads[attempt_id]
        Path(dest).write_bytes(data)
        return hashlib.sha256(data).hexdigest(), {"sha256": sha256, "head": head, "base": base}

    def import_proof(self, name, fetched_head):
        self.proofs.append((name, fetched_head))
        self.runs[name]["handoff_state"] = "stored"

    def call(self, method, path, payload=None):
        if method == "GET":
            self.gets.append(path)
            return {}
        self.flags.append((method, path, payload))

    def flag(self, name):
        return next((p["value"] for m, path, p in reversed(self.flags) if path == f"/api/flags/{name}"), None)

    def get_run(self, name):
        return self.runs[name]


class ImportBase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="agent-run-import-test-")).resolve()
        env = {k: v for k, v in os.environ.items() if not k.startswith(("AGENT_RUN", "WORK_"))}
        env.update(GIT_ENV, AGENT_RUN_GIT_URL=f"file://{self.tmp}/remotes/{{repo}}.git",
                   AGENT_RUN_PROJECTS=str(self.tmp / "projects"), AGENT_RUN_WORKSPACES=str(self.tmp / "ws"),
                   AGENT_RUN_STATE=str(self.tmp / "state"))
        self.patch_env = mock.patch.dict(os.environ, env, clear=True)
        self.patch_env.start()
        self.coord = self.tmp / "coordination"
        self.ws = self.tmp / "ws"
        bare = self.tmp / "remotes" / "ephes" / "demo.git"
        bare.parent.mkdir(parents=True)
        git("init", "-q", "--bare", "-b", "main", str(bare))
        seed = self.tmp / "projects" / "demo"
        git("clone", "-q", str(bare), str(seed))
        (seed / "README").write_text("hello\n")
        git("add", "-A", cwd=seed)
        git("commit", "-qm", "init", cwd=seed)
        git("push", "-q", "origin", "HEAD:main", cwd=seed)
        self.bare, self.main_sha = bare, git("rev-parse", "HEAD", cwd=seed)
        self.build()

    def tearDown(self):
        self.patch_env.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write(self, rel, text, mtime=None):
        p = self.coord / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
        if mtime is not None:
            os.utime(p, (mtime, mtime))
        return p

    def clone(self, job, branch, commit=True, dirty=False):
        c = self.ws / f"ws-cx-{job}" / "demo"
        git("clone", "-q", str(self.bare), str(c))
        git("checkout", "-q", "-b", branch, cwd=c)
        if commit:
            (c / f"{job}.txt").write_text("work\n")
            git("add", "-A", cwd=c)
            git("commit", "-qm", f"work of {job}", cwd=c)
        if dirty:
            (c / "scratch.txt").write_text("uncommitted\n")
        return c, git("rev-parse", "HEAD", cwd=c)

    def build(self):
        t = time.time() - 3600
        closeout = "\n## Runner closeout\nexit 0\n"
        self.write("codex/merged.txt", f"cx-r1-demo\tdemo\t{SHA}\n")
        self.write("codex/dropped.txt", "cx-r2-demo\tdemo\tno gain over main\n")
        self.write("codex/parked.txt", "".join(f"cx-r{n}-demo\tdemo\tcodex-q/r{n}-demo\n" for n in (1, 2, 3, 4)))
        self.write("codex/started.txt", "cx-r5-demo\n")
        for n in (1, 2, 3, 4, 5, 6):
            self.write(f"codex/cx-r{n}-demo.md", f"brief {n}, ledger item `demo-item`\n", t)
        self.write("codex/cx-r1-demo.out", "done" + closeout, t + 60)
        self.write("codex/cx-r2-demo.out", "done" + closeout, t + 60)
        c3, self.head3 = self.clone("cx-r3-demo", "codex-q/r3-demo")
        self.write("codex/cx-r3-demo.out", f"done\nHANDOFF {c3} codex-q/r3-demo {self.head3}" + closeout, t + 60)
        self.clone("cx-r4-demo", "codex-q/r4-demo", dirty=True)
        self.write("codex/cx-r4-demo.out", "done" + closeout, t + 60)
        self.write("codex/cx-r5-demo.log", "started\n", t + 30)
        self.write("codex/round-tpl.md", "template\n")
        self.write("codex/scout7.md", "scout brief\n", t)
        self.write("codex/scout7.out", "bundles" + closeout, t + 60)
        self.write("katharina/merge-cx-r1-demo.md", "clerk\n", t + 100)
        self.write("katharina/merge-cx-r1-demo.out", "merged\n", t + 200)
        self.write("katharina/logs/merge-cx-r1-demo.runner", "exit 0\n", t + 200)
        self.write("katharina/logs/accounts.log", "2026-12-01 merge-cx-r1-demo on main\n")
        self.write("acks/merge-cx-r1-demo", "", t + 150)  # older than the report: unacknowledged
        self.write("katharina/merge-cx-r3-demo.md", "old clerk that parked\n", t + 100)
        self.write("katharina/merge-cx-r3-demo.out", "parked: tests fail\n", t + 200)
        self.write("katharina/logs/merge-cx-r3-demo.runner", "exit 0\n", t + 200)
        self.write("katharina/w1.md", "worker, item `other-item`\n", t)
        self.write("katharina/w1.out", "half a report\n", t + 50)
        self.write("katharina/logs/w1.log", "log\n", t + 50)
        self.write("katharina/w2.md", "atlas worker\n", t)
        self.write("katharina/w2.out", "report\n", t + 50)
        self.write("katharina/logs/w2.nohup", "atlas run w2 finished\n", t + 50)
        self.write("acks/w2", "", t + 300)
        self.write("katharina/R9-Upper.md", "old name\n", t)
        self.write("katharina/R9-Upper.out", "report\n", t + 10)
        self.write("katharina/logs/R9-Upper.runner", "exit 0\n", t + 10)
        self.write("katharina/_rules-common.txt", "rules\n")

    def scan(self, workdir=None):
        jobs = importer.scan(self.coord, self.ws)
        importer.check_handoffs(jobs, self.ws, workdir or self.tmp / "bundles")
        importer.detach_open_clerks(jobs)
        return {j.name: j for j in jobs}

    def args(self, **kw):
        base = dict(coord_dir=str(self.coord), ws_base=str(self.ws), workdir=str(self.tmp / "bundles"),
                    proof=False, hosts="studio,atlas", no_process_check=False, check_processes=False,
                    list=False, apply=False, item="coord-import", env_file=os.devnull)
        base.update(kw)
        return SimpleNamespace(**base)

    def main(self, client=None, **kw):
        lines = []
        rc = importer.main(self.args(**kw), lambda: client, lines.append)
        return rc, lines


class ScanTests(ImportBase):
    def test_ambiguous_workspace_stays_unresolved(self):
        ws = self.ws / "ws-cx-cx-r4-demo"
        git("clone", "-q", str(self.bare), str(ws / "duplicate"))
        job = self.scan()["cx-r4-demo"]
        self.assertIn(f"multiple matching checkouts in {ws}", job.unresolved)
        self.assertEqual("held", job.cleanup)


    def test_missing_branch_with_detached_work_stays_unresolved(self):
        clone = self.ws / "ws-cx-cx-r4-demo" / "demo"
        (clone / "scratch.txt").unlink()
        sha = git("rev-parse", "HEAD", cwd=clone)
        git("switch", "--detach", cwd=clone)
        git("branch", "-D", "codex-q/r4-demo", cwd=clone)
        job = self.scan()["cx-r4-demo"]
        self.assertEqual("held", job.cleanup)
        self.assertIn(sha, job.unresolved[0])
        self.assertIn(str(clone), job.unresolved[0])

    def test_classes_follow_the_precedence(self):
        jobs = self.scan()
        r1, r2, r3, r4, r5, r6 = (jobs[f"cx-r{n}-demo"] for n in range(1, 7))
        self.assertEqual(("merged", "finished", "released", f"merged {SHA}"),
                         (r1.cls, r1.state, r1.cleanup, r1.released_reason))
        self.assertEqual({"state": "merged", "detail": SHA}, r1.handoff)
        self.assertEqual(("dropped", "released", "dropped no gain over main"), (r2.cls, r2.cleanup, r2.released_reason))
        self.assertEqual(("report", "finished", "held", "pending"), (r3.cls, r3.state, r3.cleanup, r3.handoff["state"]))
        self.assertEqual(self.head3, r3.bundle["head"])
        # The bundle carries impl/<job> (what the new clerk fetches), the clone is left as it was.
        heads = git("bundle", "list-heads", r3.bundle["bundle"], cwd=self.ws / "ws-cx-cx-r3-demo" / "demo")
        self.assertEqual(f"{self.head3} refs/heads/impl/cx-r3-demo", heads)
        self.assertEqual(("impl/cx-r3-demo", "codex-q/r3-demo"), (r3.branch, r3.bundle["source_branch"]))
        refs = git("for-each-ref", "--format=%(refname)", cwd=self.ws / "ws-cx-cx-r3-demo" / "demo")
        self.assertNotIn("impl/", refs)
        self.assertIn("uncommitted changes", r4.unresolved[0])  # dirty clone = finding
        self.assertEqual(("unknown", "unknown"), (r5.cls, r5.state))  # started, no report
        self.assertEqual("ephes/demo", r5.repo)  # repo from the name (projects/demo exists)
        self.assertEqual("never-started", r6.cls)
        self.assertNotIn("round-tpl", jobs)
        self.assertEqual(("demo-item", "implement", "codex"), (r1.item, r1.kind, r1.pool))
        self.assertEqual("scout", jobs["scout7"].kind)

    def test_katharina_runs_clerks_acks_and_names(self):
        jobs = self.scan()
        clerk = jobs["merge-cx-r1-demo"]
        self.assertEqual(("clerk", "cx-r1-demo", "ephes/demo", "released", f"merged {SHA}", "claude"),
                         (clerk.kind, clerk.parent, clerk.repo, clerk.cleanup, clerk.released_reason, clerk.pool))
        self.assertIsNone(clerk.ack_at)  # ack older than the report
        w1, w2 = jobs["w1"], jobs["w2"]
        # Plan rule: a non-empty report and no live process = finished, even without an end line.
        self.assertEqual(("report", "finished", "other-item"), (w1.cls, w1.state, w1.item))
        self.assertIn("report without an end line in the runner log", w1.notes)
        self.assertEqual(("report", "atlas", "claude-katharina"), (w2.cls, w2.host, w2.pool))
        self.assertIsNotNone(w2.ack_at)
        self.assertIn("old name R9-Upper", jobs["r9-upper"].notes[0])
        self.assertNotIn("_rules-common", jobs)
        # The old clerk of an open handoff steps aside for the new clerk merge-cx-r3-demo.
        old = jobs["merge-cx-r3-demo-old"]
        self.assertEqual(("worker", "", "held"), (old.kind, old.parent, old.cleanup))
        self.assertNotIn("merge-cx-r3-demo", jobs)

    def test_payload_and_summary(self):
        jobs = self.scan()
        body = importer.payload(jobs["merge-cx-r1-demo"], "coord-import")
        self.assertEqual(("cx-r1-demo", True, "demo-item"),  # the parent's item
                         (body["run"]["parent"], body["run"]["integrates"], body["run"]["item"]))
        self.assertEqual(importer.attempt_id("merge-cx-r1-demo"), body["attempt"]["attempt_id"])
        stats = importer.summary(list(jobs.values()))
        self.assertEqual(1, stats["unresolved"])
        self.assertEqual(1, stats["never_started"])
        self.assertEqual({"merged": 1, "dropped": 1, "pending": 1}, stats["handoffs"])


class ApplyTests(ImportBase):
    def test_dry_run_and_refusals(self):
        rc, lines = self.main()
        self.assertEqual(0, rc)
        stats = json.loads(lines[0])
        self.assertEqual(1, stats["unresolved"])
        self.assertTrue(any(line.startswith("UNRESOLVED cx-r4-demo") for line in lines))
        rc, lines = self.main(apply=True, no_process_check=True)
        self.assertEqual(2, rc)
        self.assertIn("refused: 1 unresolved cases", lines)
        # A clean clone settles it; a live old runner still refuses.
        (self.ws / "ws-cx-cx-r4-demo" / "demo" / "scratch.txt").unlink()
        with mock.patch.object(importer, "old_processes", return_value={"atlas": ["77 bash ./run.sh x"]}):
            rc, lines = self.main(apply=True)
        self.assertEqual(2, rc)
        self.assertTrue(any(line.startswith("refused: old run processes") for line in lines))

    def test_apply_imports_parents_first_and_proves_pending_handoffs(self):
        (self.ws / "ws-cx-cx-r4-demo" / "demo" / "scratch.txt").unlink()
        self.write("katharina/account.main", str(int(time.time()) + 3600))
        client = FakeClient()
        with mock.patch.object(importer, "old_processes", return_value={}):
            rc, lines = self.main(client, apply=True)
        self.assertEqual(0, rc, lines)
        names = [r["run"]["name"] for r in client.imported]
        self.assertLess(names.index("cx-r1-demo"), names.index("merge-cx-r1-demo"))
        self.assertNotIn("cx-r6-demo", names)
        head4 = git("rev-parse", "codex-q/r4-demo", cwd=self.ws / "ws-cx-cx-r4-demo" / "demo")
        self.assertEqual({("cx-r3-demo", self.head3), ("cx-r4-demo", head4)}, set(client.proofs))
        self.assertEqual("stored", client.runs["cx-r3-demo"]["handoff_state"])
        self.assertEqual("/api/items/coord-import", client.gets[0])
        paths = [path for _, path, _ in client.flags]
        self.assertEqual(["/api/flags/cutover_at", "/api/flags/account_override"], paths)
        self.assertEqual("claude", client.flags[1][2]["value"])
        cutover = client.flags[0][2]["value"]
        with mock.patch.object(importer, "old_processes", return_value={}):
            self.assertEqual(0, self.main(client, apply=True)[0])  # idempotent: only replays
        self.assertEqual(cutover, client.flags[-2][2]["value"])  # the first cutover time stays

    def test_interrupted_import_proof_stays_pending(self):
        client = FakeClient()
        job = self.scan()["cx-r3-demo"]
        with mock.patch.object(client, "download_bundle", side_effect=api.DownloadInterrupted("reset")):
            self.assertFalse(importer.prove(client, job, {}, lambda line: None))
        self.assertEqual([], client.proofs)

    def test_account_override_only_in_the_future(self):
        self.write("katharina/account.main", "0")
        self.assertIsNone(importer.account_override(self.coord))
        self.write("katharina/account.main", str(int(time.time()) + 60))
        self.assertEqual("claude", importer.account_override(self.coord)["value"])

    def test_old_processes(self):
        ps = ["sh", "-c", "printf '11 /bin/bash ./run.sh cx-r1-demo\\n12 /usr/bin/vim notes\\n'"]
        self.assertEqual({"atlas": ["11 /bin/bash ./run.sh cx-r1-demo"]},
                         importer.old_processes(("atlas",), local="studio", ssh=ps))
        self.assertEqual({}, importer.old_processes(("atlas",), local="studio",
                                                    ssh=["sh", "-c", "printf '12 vim\\n'"]))
        self.assertIn("unreadable", importer.old_processes(("atlas",), local="studio", ssh=["false"])["atlas"][0])


class RollbackTests(ImportBase):
    def stored(self):
        """A stored handoff in the (fake) work app, made from the r3 clone's bundle."""
        info = handoff.prepare_bundle(self.ws / "ws-cx-cx-r3-demo" / "demo", "codex-q/r3-demo",
                                      self.tmp / "r3.bundle", fetch=False)
        client = FakeClient()
        client.uploads["att-1"] = (Path(info["bundle"]).read_bytes(), info["head"], info["base"], info["sha256"])
        client.runs["impl-r9-demo"] = {
            "name": "impl-r9-demo", "kind": "implement", "repo": "ephes/demo", "handoff_state": "stored",
            "brief": "the brief\n", "attempts": [{"attempt_id": "att-1", "report": "the report"},
                                                  {"attempt_id": "att-2", "report": "later report"}],
            "bundle": {"attempt_id": "att-1", "head": info["head"], "sha256": info["sha256"], "verified": True}}
        return client, info["head"]

    def run_cli(self, client, *names, apply=False):
        lines = []
        args = SimpleNamespace(coord_dir=str(self.coord), ws_base=str(self.tmp / "rws"), names=list(names),
                               apply=apply)
        return rollback.main(args, client, lines.append), lines

    def test_restore_writes_what_the_old_automerge_reads(self):
        client, head = self.stored()
        rc, lines = self.run_cli(client, "impl-r9-demo")
        self.assertEqual(0, rc, lines)
        self.assertFalse((self.tmp / "rws").exists())  # dry run writes nothing
        rc, lines = self.run_cli(client, "impl-r9-demo", apply=True)
        self.assertEqual(0, rc, lines)
        clone = self.tmp / "rws" / "ws-cx-impl-r9-demo" / "demo"
        self.assertEqual(head, git("rev-parse", "refs/heads/codex-q/impl-r9-demo", cwd=clone))
        out = (self.coord / "codex" / "impl-r9-demo.out").read_text()
        self.assertTrue(out.startswith("the report\n\n## Runner closeout"))
        self.assertNotIn("later report", out)
        self.assertIn(f"CLONE {clone} codex-q/impl-r9-demo {head}", out)
        self.assertEqual("the brief\n", (self.coord / "codex" / "impl-r9-demo.md").read_text())
        parked = (self.coord / "codex" / "parked.txt").read_text().splitlines()
        self.assertEqual("impl-r9-demo\tdemo\tcodex-q/impl-r9-demo", parked[-1])
        rc, lines = self.run_cli(client, "impl-r9-demo", apply=True)  # never twice
        self.assertEqual(1, rc)
        self.assertIn("already in", lines[0])

    def interrupt(self, client, after_report=False):
        name = "impl-r9-demo"
        cx = self.coord / "codex"
        write = rollback.store.atomic_write

        def interrupted(path, data):
            if path == cx / f"{name}.md" and not after_report:
                raise OSError("interrupted after clone")
            write(path, data)
            if path == cx / f"{name}.out":
                raise OSError("interrupted after report")

        with mock.patch.object(rollback.store, "atomic_write", interrupted):
            rc, lines = self.run_cli(client, name, apply=True)
        self.assertEqual(1, rc, lines)
        self.assertNotIn(name, (cx / "parked.txt").read_text())
        self.assertEqual(after_report, (cx / f"{name}.out").exists())
        return self.tmp / "rws" / f"ws-cx-{name}" / "demo"

    def resume(self, after_report):
        client, head = self.stored()
        clone = self.interrupt(client, after_report)
        with mock.patch.object(client, "download_bundle", side_effect=AssertionError("unexpected download")):
            rc, lines = self.run_cli(client, "impl-r9-demo", apply=True)
        self.assertEqual(0, rc, lines)
        self.assertEqual(head, git("rev-parse", "codex-q/impl-r9-demo", cwd=clone))
        self.assertTrue((self.coord / "codex/impl-r9-demo.out").read_text().startswith("the report\n"))
        self.assertEqual(1, self.run_cli(client, "impl-r9-demo", apply=True)[0])
        self.assertEqual(1, (self.coord / "codex/parked.txt").read_text().splitlines().count(
            "impl-r9-demo\tdemo\tcodex-q/impl-r9-demo"))

    def test_resume_after_clone(self):
        self.resume(after_report=False)

    def test_resume_with_git_url_rewrite(self):
        env = {"AGENT_RUN_GIT_URL": "git@github.com:{repo}.git", "GIT_CONFIG_COUNT": "1",
               "GIT_CONFIG_KEY_0": f"url.file://{self.tmp}/remotes/.insteadOf",
               "GIT_CONFIG_VALUE_0": "git@github.com:"}
        with mock.patch.dict(os.environ, env):
            self.resume(after_report=False)

    def test_local_refs_ignore_remote_names_and_keep_odd_local_ones(self):
        client, _ = self.stored()
        clone = self.interrupt(client)
        head = git("rev-parse", "HEAD", cwd=clone)
        before = rollback.local_refs(clone)
        with open(clone / ".git/packed-refs", "ab") as fh:
            fh.write(f"{head} refs/remotes/origin/zz-".encode() + b"\xff\n")
        self.assertEqual(before, rollback.local_refs(clone))
        odd = "refs/heads/a\u2028refs/remotes/x"
        git("update-ref", odd, head, cwd=clone)
        self.assertIn(f"{odd} {head}", rollback.local_refs(clone))

    def test_resume_after_report(self):
        self.resume(after_report=True)

    def test_changed_clone_remains_unpublished(self):
        client, _ = self.stored()
        clone = self.interrupt(client)
        git("commit", "--allow-empty", "-qm", "local work", cwd=clone)
        local_head = git("rev-parse", "HEAD", cwd=clone)
        self.assertEqual(1, self.run_cli(client, "impl-r9-demo", apply=True)[0])
        self.assertEqual(local_head, git("rev-parse", "HEAD", cwd=clone))
        self.assertNotIn("impl-r9-demo", (self.coord / "codex/parked.txt").read_text())

    def test_stashed_work_remains_unpublished(self):
        client, _ = self.stored()
        clone = self.interrupt(client)
        tracked = clone / git("ls-files", cwd=clone).splitlines()[0]
        tracked.write_text("operator edit\n")
        git("stash", "-q", cwd=clone)
        self.assertEqual(1, self.run_cli(client, "impl-r9-demo", apply=True)[0])
        self.assertTrue(git("stash", "list", cwd=clone))
        self.assertNotIn("impl-r9-demo", (self.coord / "codex/parked.txt").read_text())

    def test_tagged_work_remains_unpublished(self):
        client, _ = self.stored()
        clone = self.interrupt(client)
        before = git("rev-parse", "HEAD", cwd=clone)
        git("commit", "--allow-empty", "-qm", "local work", cwd=clone)
        git("tag", "keep", cwd=clone)
        git("reset", "-q", "--hard", before, cwd=clone)
        self.assertEqual(1, self.run_cli(client, "impl-r9-demo", apply=True)[0])
        self.assertNotIn("impl-r9-demo", (self.coord / "codex/parked.txt").read_text())

    def test_partial_parked_row_is_undone(self):
        parked = self.tmp / "rows.txt"
        parked.write_text("first\tdemo\tb")
        soft, hard = resource.getrlimit(resource.RLIMIT_FSIZE)
        resource.setrlimit(resource.RLIMIT_FSIZE, (parked.stat().st_size + 5, hard))
        try:
            with self.assertRaises(OSError):
                rollback.append_row(parked, "second\tdemo\tb")
        finally:
            resource.setrlimit(resource.RLIMIT_FSIZE, (soft, hard))
        self.assertEqual("first\tdemo\tb", parked.read_text())
        rollback.append_row(parked, "second\tdemo\tb")
        self.assertEqual("first\tdemo\tb\nsecond\tdemo\tb\n", parked.read_text())

    def test_changed_attempt_or_report_remains_unpublished(self):
        client, _ = self.stored()
        self.interrupt(client, after_report=True)
        bundle = client.runs["impl-r9-demo"]["bundle"]
        bundle["attempt_id"] = "att-2"
        self.assertEqual(1, self.run_cli(client, "impl-r9-demo", apply=True)[0])
        bundle["attempt_id"] = "att-1"
        report = self.write("codex/impl-r9-demo.out", "operator report")
        self.assertEqual(1, self.run_cli(client, "impl-r9-demo", apply=True)[0])
        self.assertEqual("operator report", report.read_text())
        self.assertNotIn("impl-r9-demo", (self.coord / "codex/parked.txt").read_text())

    def test_interrupted_restore_continues_with_next_name(self):
        client, _ = self.stored()
        client.runs["second"] = client.runs["impl-r9-demo"]
        download = client.download_bundle

        def interrupt_first(job, aid, dest):
            if job == "impl-r9-demo":
                raise api.DownloadInterrupted("reset")
            return download(job, aid, dest)

        with mock.patch.object(client, "download_bundle", interrupt_first):
            rc, lines = self.run_cli(client, "impl-r9-demo", "second", apply=True)
        self.assertEqual(1, rc)
        self.assertIn("FAILED impl-r9-demo: reset", lines)
        self.assertTrue((self.coord / "codex" / "second.out").exists())

    def test_refusals(self):
        client, _ = self.stored()
        client.runs["impl-r9-demo"]["handoff_state"] = "integrating"
        self.assertIn("cancel its clerk first", self.run_cli(client, "impl-r9-demo")[1][0])
        client.runs["impl-r9-demo"]["handoff_state"] = "stored"
        client.runs["w"] = {"name": "w", "kind": "worker"}
        self.assertIn("only implementation handoffs", self.run_cli(client, "w")[1][0])
        self.write("codex/merged.txt", f"impl-r9-demo\tdemo\t{SHA}\n")
        self.assertIn("already closed", self.run_cli(client, "impl-r9-demo")[1][0])
        self.assertFalse((self.tmp / "rws").exists())


if __name__ == "__main__":
    unittest.main()
