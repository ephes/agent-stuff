"""agent-run against a fake work app (tests/fake_server.py): runs, spool, deliver, handoff."""
import atexit
import base64
import datetime as dt
import hashlib
import http.client
import io
import json
import os
import re
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

TOOL = Path(__file__).resolve().parents[1]
BIN = TOOL / "bin" / "agent-run"
QUICK = TOOL / "tests" / "quick_agent_run.py"  # the same program with short pauses
FAKE = TOOL / "tests" / "fake_agent.py"
FAKE_STARTER = TOOL / "tests" / "fake_starter.py"
sys.path.insert(0, str(TOOL))
sys.path.insert(0, str(TOOL.parent / "testkit"))

from agent_run import afterboot, api, cli, handoff, launch, problems, proc, rules, runner, schedule, secretscan, store, ticks, vibe  # noqa: E402
from stubs import write_stub  # noqa: E402
from tests import fake_server  # noqa: E402

GIT_ENV = {"GIT_AUTHOR_NAME": "T", "GIT_AUTHOR_EMAIL": "t@example.invalid",
           "GIT_COMMITTER_NAME": "T", "GIT_COMMITTER_EMAIL": "t@example.invalid",
           "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}


def git(*args, cwd=None):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True,
                          env=dict(os.environ, **GIT_ENV)).stdout.strip()


_remotes = {}  # the files of a remote -> a bare repository with them, built once and then copied


def bare_remote(files):
    key = tuple(sorted(files.items()))
    if key not in _remotes:
        home = Path(tempfile.mkdtemp(prefix="agent-run-remote-"))
        atexit.register(shutil.rmtree, home, True)
        git("init", "-q", "--bare", "-b", "main", str(home / "bare.git"))
        git("clone", "-q", str(home / "bare.git"), str(home / "seed"))
        for name, text in files.items():
            (home / "seed" / name).write_text(text)
        git("add", "-A", cwd=home / "seed")
        git("commit", "-qm", "init", cwd=home / "seed")
        git("push", "-q", "origin", "HEAD:main", cwd=home / "seed")
        _remotes[key] = home / "bare.git"
    return _remotes[key]


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="agent-run-test-")).resolve()
        self.srv, self.st, self.url = fake_server.serve()
        home = self.tmp / "home"
        (home / ".claude-katharina").mkdir(parents=True)
        guard = write_stub(self.tmp / "guard", "#!/bin/sh\n[ -n \"$FAKE_GUARD_MSG\" ] && echo \"$FAKE_GUARD_MSG\" >&2\n"
                                               "exit ${FAKE_GUARD_RC:-0}\n")
        self.env = {k: v for k, v in os.environ.items()
                    if not k.startswith(("AGENT_RUN", "WORK_", "CLAUDE"))}
        self.env.update(GIT_ENV)
        self.env.update(
            HOME=str(home), AGENT_RUN_STATE=str(self.tmp / "state"),
            AGENT_RUN_WORKSPACES=str(self.tmp / "ws"), AGENT_RUN_HOST="studio",
            WORK_API_URL=self.url, WORK_API_TOKEN="test-token", AGENT_RUN_ENV=os.devnull,
            AGENT_RUN_CLAUDE=str(FAKE), AGENT_RUN_CODEX=str(FAKE), AGENT_RUN_QUOTA_GUARD=str(guard),
            AGENT_RUN_HEARTBEAT="0.3", AGENT_RUN_RETRY_DELAY="0.2", AGENT_RUN_START_DEADLINE="2",
            AGENT_RUN_DELIVER_DEADLINE="1", AGENT_RUN_GROUP_GRACE="3", AGENT_RUN_SIGNAL_LAG="0.5",
            AGENT_RUN_LOGIN_TIME="",
            AGENT_RUN_GIT_URL=f"file://{self.tmp}/remotes/{{repo}}.git",
            AGENT_RUN_PROJECTS=str(self.tmp / "projects"), AGENT_STUFF_SITE_ENV=os.devnull)
        self.patch_env = mock.patch.dict(os.environ, self.env, clear=True)
        self.patch_env.start()
        self.patch_mod = [mock.patch.object(runner, "RETRY_DELAY_S", 0.2),
                          mock.patch.object(runner, "DELIVER_DEADLINE_S", 1.0)]
        for p in self.patch_mod:
            p.start()
        self.client = api.Client(self.url, "test-token")

    def tearDown(self):
        for p in self.patch_mod:
            p.stop()
        self.patch_env.stop()
        self.srv.shutdown()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def agent_run(self, *args, timeout=60, **env):
        return subprocess.run([sys.executable, str(QUICK), *args], env=dict(self.env, **env),
                              capture_output=True, text=True, timeout=timeout)

    def attempt_dirs(self, name):
        d = self.tmp / "state" / name
        return sorted(p for p in d.iterdir() if p.is_dir()) if d.is_dir() else []

    def only_attempt(self, name):
        dirs = self.attempt_dirs(name)
        self.assertEqual(1, len(dirs), dirs)
        return dirs[0]

    def remote(self, name="demo", files=None):
        """A bare 'GitHub' repo ephes/<name> with one commit on main."""
        bare = self.tmp / "remotes" / "ephes" / f"{name}.git"
        bare.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(bare_remote(files or {"README": "hello\n"}), bare, copy_function=shutil.copyfile)
        return bare

    def seed(self, name="demo"):
        """A clone of that remote for the test to push from."""
        work = self.tmp / f"seed-{name}"
        if not work.exists():
            git("clone", "-q", str(self.tmp / "remotes" / "ephes" / f"{name}.git"), str(work))
        return work

    def released(self, go):
        """The end of a worker's shell line that lasts until the test creates ``go`` (or removes its folder)."""
        return f"while [ -e {self.tmp} ] && [ ! -e {go} ]; do sleep 0.05; done"


class SecretScanTests(unittest.TestCase):
    def kinds(self, text):
        return [f.kind for f in secretscan.scan_text(text)]

    def test_kinds(self):
        self.assertEqual(["telegram-bot-token"],
                         self.kinds("bot " + "123456789" + ":" + "AAH-abcdefghijklmnopqrstuvwxyz01234"))
        self.assertEqual(["sops-ciphertext"], self.kinds("pw: ENC[AES256_GCM,data:abc=,iv:x"))
        self.assertIn("age-key", self.kinds("AGE-SECRET-KEY-1" + "Q" * 58))
        self.assertIn("private-key", self.kinds("-----BEGIN OPENSSH PRIVATE KEY-----\nb3Bl\n"))
        self.assertEqual(["token"], self.kinds("Authorization: Bearer abcdefghijklmnop0123"))
        self.assertEqual([], self.kinds("SOPS_AGE_KEY_FILE=~/.config/sops/age/keys.txt"))

    def test_binary_and_long_lines(self):
        data = b"\x00\x01PK\xff" + b"A" * 150_000 + b" ghp_abcdefghijklmnopqrstuvwxyz0123 "
        self.assertEqual(["token"], [f.kind for f in secretscan.scan_bytes(data)])

    def test_finding_never_contains_the_value(self):
        f = secretscan.scan_text("token ghp_abcdefghijklmnopqrstuvwxyz0123", "x")[0]
        self.assertNotIn("ghp_", str(f))

    def test_cli_exit_status(self):
        with tempfile.TemporaryDirectory() as d:
            Path(d, "ok.md").write_text("nothing here\n")
            self.assertEqual(0, secretscan.main([d]))
            Path(d, "bad.md").write_text("x = 'sk-ant-abcdefghijklmnopqrstuvwxyz'\n")
            self.assertEqual(1, secretscan.main([d]))


class StoreWriteTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name)

    def test_short_state_writes(self):
        path = self.directory / "result.json"
        write = os.write
        with mock.patch.object(os, "write", lambda fd, data: write(fd, data[:3])):
            store.write_json(path, {"state": "finished"})
        self.assertEqual({"state": "finished"}, store.read_json(path))

    def test_stalled_state_write_keeps_previous_result_and_other_temp(self):
        path = self.directory / "result.json"
        store.write_json(path, {"state": "old"})
        other = self.directory / f".result.json.{os.getpid()}.tmp"
        other.write_bytes(b"other writer")
        write = os.write
        calls = iter((3, 0))

        def stall(fd, data):
            return write(fd, data[:next(calls)])

        with mock.patch.object(os, "write", stall), self.assertRaises(OSError):
            store.write_json(path, {"state": "new"})
        self.assertEqual({"state": "old"}, store.read_json(path))
        self.assertEqual(b"other writer", other.read_bytes())
        self.assertEqual({path, other}, set(self.directory.iterdir()))

    def test_clerk_receipt_after_torn_line(self):
        path = self.directory / "journal.jsonl"
        for sha in ("first", "next"):
            store.journal_append(path, {"type": "intent", "sha": sha})
        before = path.read_bytes()
        with path.open("ab") as fh:
            fh.write(b'{"type":"unfinished\xc3')
        with mock.patch.object(os, "write", side_effect=[0]), self.assertRaises(OSError):
            store.journal_append(path, {"type": "intent_accepted", "sha": "first"})
        store.journal_append(path, {"type": "intent_accepted", "sha": "next"})
        self.assertTrue(path.read_bytes().startswith(before))
        journal = store.read_journal(path)
        self.assertEqual(["first", "next", "next"], [r["sha"] for r in journal])
        self.assertEqual(["next"], [r["sha"] for r in runner.accepted_intents(journal)])

    def test_concurrent_short_journal_writes(self):
        path = self.directory / "journal.jsonl"
        write = os.write
        start = threading.Barrier(4)

        def short_write(fd, data):
            count = write(fd, data[:5])
            time.sleep(0.001)
            return count

        def append(worker):
            start.wait(timeout=5)
            for seq in range(2):
                store.journal_append(path, {"worker": worker, "seq": seq})

        with mock.patch.object(os, "write", short_write), ThreadPoolExecutor(4) as pool:
            list(pool.map(append, range(4)))
        records = store.read_journal(path)
        for worker in range(4):
            self.assertEqual([0, 1], [r["seq"] for r in records if r["worker"] == worker])


class StoreAndProcTests(Base):
    def test_atomic_json_modes(self):
        adir = store.attempt_dir("demo-run", "0" * 8 + "-0000-4000-8000-" + "0" * 12)
        store.write_json(adir / "x.json", {"a": 1})
        self.assertEqual({"a": 1}, store.read_json(adir / "x.json"))
        self.assertEqual(0o600, (adir / "x.json").stat().st_mode & 0o777)
        self.assertEqual(0o700, adir.stat().st_mode & 0o777)
        self.assertEqual([], [p for p in adir.iterdir() if p.name.endswith(".tmp")])

    def test_names_are_checked(self):
        for bad in ("../x", "Upper", "", "a/b"):
            with self.assertRaises(ValueError):
                store.check_name(bad)
        with self.assertRaises(ValueError):
            store.attempt_dir("ok", "../../etc")

    def test_held_start_runs_only_after_go(self):
        marker = self.tmp / "ran"
        p, w = proc.spawn_held(["sh", "-c", f"touch {marker}"], env=os.environ.copy(), cwd="/",
                               stdin=subprocess.DEVNULL, stdout=None, stderr=None)
        self.assertEqual(p.pid, os.getpgid(p.pid))  # own process group before any work
        time.sleep(0.3)
        self.assertFalse(marker.exists())
        proc.abort(w)
        self.assertEqual(70, p.wait())
        self.assertFalse(marker.exists())

    def test_nice_level_is_absolute_also_when_niced(self):
        for outer in (0, 15):
            out = subprocess.run(
                ["nice", "-n", str(outer), sys.executable, "-c",
                 "import os, subprocess, sys; sys.path.insert(0, sys.argv[1]);"
                 "from agent_run import proc;"
                 "p, w = proc.spawn_held(['sh', '-c', 'ps -o nice= -p $$'], env=os.environ.copy(),"
                 " cwd='/', stdin=None, stdout=None, stderr=None); proc.go(w); sys.exit(p.wait())",
                 str(TOOL)], capture_output=True, text=True)
            self.assertEqual(0, out.returncode, out.stderr)
            base = os.getpriority(os.PRIO_PROCESS, 0)
            cap = 20 if sys.platform == "darwin" else 19   # highest nice value
            self.assertEqual(str(max(5, min(cap, base + outer))), out.stdout.strip())

    def test_lock_on_a_removed_file_is_taken_again(self):
        import fcntl
        real = fcntl.flock
        calls = []

        def flock_then_gc(fh, op):  # gc removes the run directory between open and flock
            real(fh, op)
            if not calls:
                calls.append(1)
                shutil.rmtree(store.run_dir("lk"))
        with mock.patch.object(runner.fcntl, "flock", flock_then_gc):
            fh = runner.lock("lk")
        self.assertIsNotNone(fh)
        path = store.run_dir("lk") / ".lock"
        self.assertEqual(os.stat(path).st_ino, os.fstat(fh.fileno()).st_ino)
        self.assertIsNone(runner.lock("lk"))
        fh.close()

    def test_lock_retries_when_the_directory_vanishes_before_open(self):
        real = store.run_dir
        calls = []

        def run_dir_then_gc(name):
            d = real(name)
            if not calls:
                calls.append(1)
                shutil.rmtree(d)
            return d
        with mock.patch.object(runner.store, "run_dir", run_dir_then_gc):
            fh = runner.lock("lk2")
        self.assertIsNotNone(fh)
        fh.close()

    def test_stop_group_kills_grandchildren(self):
        p, w = proc.spawn_held(["sh", "-c", "sleep 60 & sleep 60"], env=os.environ.copy(),
                               cwd="/", stdin=subprocess.DEVNULL, stdout=None, stderr=None)
        proc.go(w)
        time.sleep(0.3)
        self.assertFalse(proc.group_empty(p.pid))
        proc.stop_group(p.pid, grace=5, reap=p.poll)
        p.wait()
        deadline = time.time() + 5
        while not proc.group_empty(p.pid) and time.time() < deadline:
            time.sleep(0.1)
        self.assertTrue(proc.group_empty(p.pid))

    def test_gone_needs_proof(self):
        me, dead = os.getpid(), dead_pgid()
        started = proc.start_time(me)
        self.assertIs(False, proc.gone(me, started))
        self.assertTrue(proc.gone(me, "Thu Jan 1 00:00:00 1970"))
        self.assertTrue(proc.gone(None, started))
        self.assertTrue(proc.gone(dead, started))
        self.assertIsNone(proc.gone(me, None))  # ps failed when the runner recorded itself
        for error in (OSError("no ps"), subprocess.TimeoutExpired("ps", 20)):
            with mock.patch.object(proc.subprocess, "run", side_effect=error):
                self.assertIsNone(proc.gone(me, started))
                self.assertTrue(proc.gone(dead, started))
        failed = subprocess.CompletedProcess("ps", 1, stdout="Thu Jan\n", stderr="")
        with mock.patch.object(proc.subprocess, "run", return_value=failed):
            self.assertIsNone(proc.gone(me, started))


class RunTests(Base):
    def test_account_override_logs_and_launches_the_admitted_provider(self):
        note = "account_override: claude → codex"
        self.st.add_run(name="redirected", account="claude", model="claude-opus-5-5", effort="medium")
        self.st.dispatch.update(pool="codex", provider="codex", model="gpt-6.2-sol", effort="high")
        original = self.client.start

        def admitted(*args):
            answer = original(*args)
            answer["attempt"]["account_override"] = note
            return answer

        with (mock.patch.object(self.client, "start", side_effect=admitted),
              mock.patch.object(proc, "start_time", return_value="start"),
              mock.patch.object(runner, "log") as log,
              mock.patch.object(runner, "_run_worker", return_value=0) as worker):
            self.assertEqual(0, runner.run_attempt("redirected", self.client))
        self.assertIn(note, " ".join(call.args[0] for call in log.call_args_list))
        spec = worker.call_args.args[5]
        self.assertEqual("gpt-6.2-sol", spec.argv[spec.argv.index("-m") + 1])
        self.assertIn("model_reasoning_effort=high", spec.argv)
        self.assertTrue(spec.relay)

    def test_full_run_create_start_running_heartbeat_finish(self):
        started = self.tmp / "started"
        self.st.add_run(name="w1", brief="FAKE: sleep 1\n")
        r = self.agent_run("w1", FAKE_STARTED=str(started))
        self.assertEqual(0, r.returncode, r.stderr)
        adir = self.only_attempt("w1")
        att = store.read_json(adir / "attempt.json")
        a = self.st.attempts[att["attempt_id"]]
        self.assertEqual("done", a["state"])
        self.assertEqual(att["pgid"], a["pgid"])
        self.assertTrue(a.get("progress", "").startswith("cpu="))
        calls = [c[1].rsplit("/", 1)[-1] for c in self.st.calls if c[0] == "POST"]
        self.assertEqual("start", calls[0])
        self.assertEqual("running", calls[1])
        self.assertEqual("finish", calls[-1])
        res = store.read_json(adir / "result.json")
        self.assertEqual("finished", res["state"])
        self.assertIn("final message", res["report"])
        self.assertTrue((adir / "delivered.json").exists())
        body = self.st.finish_bodies[-1]
        self.assertEqual({"state", "report", "model_ran", "exit_code"}, set(body))
        brief = (adir / "brief.md").read_text()
        self.assertIn("Runner note: you run headless", brief)
        self.assertRegex(brief, r"Clock: this attempt started at \d{4}-\d\d-\d\d \d\d:\d\d \(UTC\)")
        self.assertIn(f"started at {launch.clock(att['started_at'])} (UTC)", brief)
        argv = self.st.calls  # noqa: F841

    def test_second_runner_same_name_stops_before_any_call(self):
        lockf = runner.lock("w2")
        self.assertIsNotNone(lockf)
        self.st.add_run(name="w2")
        r = self.agent_run("w2")
        self.assertEqual(runner.EX_BUSY, r.returncode)
        self.assertEqual([], self.st.calls)
        lockf.close()

    def test_blocked_start_creates_nothing(self):
        self.st.block = "quota: no admissible pool"
        self.st.add_run(name="w3", brief="FAKE: touch $HOME/ran\n")
        r = self.agent_run("w3")
        self.assertEqual(runner.EX_BUSY, r.returncode)
        self.assertEqual({}, self.st.attempts)
        self.assertFalse((self.tmp / "home" / "ran").exists())
        self.assertEqual([], self.attempt_dirs("w3"))  # no pile of empty attempts
        self.assertTrue(runner.recently_blocked("w3", 600))
        self.assertFalse(runner.recently_blocked("w3", 0))

    def test_katharina_pool_config_dir_and_heavy_slot_on_path(self):
        # Owner 2026-12-09: a run on the claude-katharina pool runs Claude with that account's config
        # directory; every worker finds `heavy-slot` by name.
        self.st.dispatch = {"pool": "claude-katharina", "provider": "claude", "model": "claude-opus-5-5",
                            "effort": ""}
        self.st.add_run(name="k1", account="claude-katharina",
                        brief='FAKE: echo "$CLAUDE_CONFIG_DIR" > $HOME/cfg; command -v heavy-slot > $HOME/hs;'
                              ' command -v check-push-remote > $HOME/cpr\n')
        r = self.agent_run("k1")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("claude pool=claude-katharina", r.stderr)
        home = self.tmp / "home"
        self.assertEqual(str(home / ".claude-katharina"), (home / "cfg").read_text().strip())
        self.assertEqual(str(launch.HEAVY_SLOT_BIN / "heavy-slot"), (home / "hs").read_text().strip())
        # 47 harness problems "check-push-remote not on PATH" (ops-meta session-patterns-20261215)
        self.assertEqual(str(launch.GUARD_BIN / "check-push-remote"), (home / "cpr").read_text().strip())

    def test_brief_kind_appends_the_working_rules(self):
        # ops-meta session-patterns-20261215, proposal 2: the working rules come from
        # coordination/rules instead of a block copied into every brief by hand.
        def brief(kind_line, provider="claude"):
            run = {"name": "x", "kind": "worker", "brief": f"# x\n{kind_line}\nDo the thing.\n"}
            return launch.compose_brief(run, provider, Path("/ws/ws-x"), Path("/logs"))
        report, code, deploy = (brief(f"brief-kind: {k}") for k in ("report", "code", "deploy"))
        self.assertIn("`brief-kind: report`", report)
        self.assertNotIn("`brief-kind: code`", report)
        self.assertIn("`brief-kind: code`", code)
        self.assertNotIn("## Deploy (Runner", code)
        self.assertIn("`brief-kind: code`", deploy)
        self.assertIn("## Deploy (Runner", deploy)
        for text in (report, code, deploy):
            self.assertNotIn("__W__", text)
            self.assertIn("/ws/ws-x/", text)
            # the rules come before the runner's own notes, which win where they say more
            self.assertLess(text.index("## Arbeitsweise"), text.index("Runner note"))
        self.assertNotIn("## Arbeitsweise", brief(""))  # no header: the brief as it is
        self.assertNotIn("## Arbeitsweise", brief("brief-kind: code", "codex"))  # codex-common.md covers it
        codex_deploy = brief("brief-kind: deploy", "codex")
        self.assertIn("## Deploy (Runner", codex_deploy)
        self.assertIn("/ws/ws-x/ops-control", codex_deploy)
        self.assertNotIn("## Deploy (Runner", brief("brief-kind: code", "codex"))
        for bad in ("brief-kind: review", "brief-kind: review now", "brief-kind:",
                    "brief-kind: code\nbrief-kind:", "brief-kind: code\nbrief-kind: deploy"):
            with self.assertRaises(launch.LaunchRefused) as refused:
                brief(bad)
            self.assertEqual(2, refused.exception.code)

    def test_brief_carries_the_state_of_its_item(self):
        # Owner 2026-12-28: a worker missed what its item already said.
        class App:
            _q = staticmethod(launch.api.Client._q)

            def __init__(self, error=None):
                self.error, self.paths = error, []

            def call(self, method, path):
                self.paths.append((method, path))
                if self.error:
                    raise self.error
                if "/notes" in path:
                    return {"notes": [{"created_at": "2026-12-28T17:12:43+00:00", "text": "Verworfen.\n" + "x" * 900}]}
                return {"item": {"slug": "a-b", "stage": "dropped", "title": "Theme", "decision": "",
                                 "next_action": "Nichts mehr"}}
        app = App()
        state = launch.item_state({"item": "a-b"}, app)
        self.assertEqual([("GET", "/api/items/a-b"), ("GET", "/api/items/a-b/notes?limit=3")], app.paths)
        for part in ("a-b [dropped]: Theme", "Next step: Nichts mehr", "Note 2026-12-28T17:12Z: Verworfen. x",
                     "`work notes a-b`", "this brief takes precedence"):
            self.assertIn(part, state)
        self.assertNotIn("Decision", state)
        self.assertLess(len(state), 1300)
        run = {"name": "x", "kind": "worker", "item": "a-b", "brief": "B"}
        for provider in ("claude", "codex"):
            self.assertIn(state, launch.compose_brief(run, provider, Path("/ws"), Path("/logs"), state=state))
        for error in (launch.api.Unreachable("down"), launch.api.ApiError(404, {}, True), KeyError("item")):
            self.assertEqual("", launch.item_state({"item": "a-b"}, App(error)))
        self.assertEqual("", launch.item_state({}, app))

    def test_a_started_run_gets_the_state_of_its_item(self):
        self.st.items["a-b"] = {"slug": "a-b", "stage": "dropped", "title": "Theme", "next_action": "Nichts mehr",
                                "notes": [{"created_at": "2026-12-28T17:12:43+00:00", "text": "Verworfen."}]}
        for name, item, provider in (("claude-run", "a-b", "claude"), ("codex-run", "a-b", "codex"),
                                     ("lost-item", "gone", "claude")):
            with self.subTest(name):
                self.st.add_run(name=name, item=item)
                self.st.dispatch.update(pool=provider, provider=provider,
                                        model="gpt-6.3-astra" if provider == "codex" else "claude-opus-5-6")
                r = self.agent_run(name)
                self.assertEqual(0, r.returncode, r.stderr)
                brief = (self.only_attempt(name) / "brief.md").read_text()
                for part in ("a-b [dropped]: Theme", "Next step: Nichts mehr", "Note 2026-12-28T17:12Z: Verworfen."):
                    (self.assertIn if item == "a-b" else self.assertNotIn)(part, brief)

    def test_claude_brief_names_the_direct_review_path(self):
        # 9 harness problems 2026-12-16 to 22: Claude runs were sent to the Codex runs' review relay.
        for kind in ("worker", "implement"):
            run = {"name": "x", "kind": kind, "repo": "ephes/demo",
                   "brief": "# x\nReview: agent-run review --reviewer codex\n"}
            text = launch.compose_brief(run, "claude", Path("/ws/ws-x"), Path("/logs"))
            note = text[text.index("Review path (runner"):]
            first = f"python3 {launch.CLAUDE_REVIEW_LOOP} --model claude-opus-5-6 --effort high"
            self.assertIn("no review relay", note)
            self.assertLess(note.index(first), note.index("a second attempt fails too"))
            self.assertGreater(note.index(f"python3 {launch.REVIEW_LOOP}"), note.index("a second attempt fails too"))
            codex = launch.compose_brief(run, "codex", Path("/ws/ws-x"), Path("/logs"))
            self.assertNotIn("Review path (runner", codex)
        self.assertTrue(launch.REVIEW_LOOP.is_file())
        self.assertTrue(launch.CLAUDE_REVIEW_LOOP.is_file())

    def test_xcode_brief_never_starts_on_codex(self):
        # 10 harness problems 2026-12-16 to 22: Swift starts its own sandbox, which the Codex sandbox refuses.
        self.st.dispatch = {"pool": "codex", "provider": "codex", "model": "gpt-6.3-astra", "effort": "high"}
        argv_file = self.tmp / "argv"
        self.st.add_run(name="ios1", kind="scout", brief="brief-needs: xcode\nFAKE: true\n")
        r = self.agent_run("ios1", FAKE_ARGV_FILE=str(argv_file))
        self.assertEqual(2, r.returncode)
        self.assertFalse(argv_file.exists())
        self.assertFalse(self.st.finish_bodies[-1]["model_ran"])
        self.assertIn("needs a Claude account", json.dumps(self.st.finish_bodies[-1]))
        launch.check_needs({"brief": "brief-needs: xcode\n"}, "claude", "studio")
        launch.check_needs({"brief": "Do the thing.\n"}, "codex", "atlas")
        for bad in ("brief-needs: xcod", "brief-needs:"):
            with self.assertRaises(launch.LaunchRefused):
                launch.check_needs({"brief": bad + "\n"}, "claude", "studio")

    def test_xcode_brief_goes_to_the_host_with_xcode(self):
        # 2026-12-29: two iOS runs were placed on atlas, which has no Xcode, and built over ssh on studio.
        brief = "# App\nbrief-needs: xcode\nFAKE: true\n"
        for name, assigned in (("ios2", ""), ("ios3", "atlas")):  # started there by hand, or placed there
            self.st.add_run(name=name, brief=brief, assigned_host=assigned)
            r = self.agent_run(name, AGENT_RUN_HOST="atlas")
            self.assertEqual(75, r.returncode, r.stderr)
            self.assertIn("assigned to studio", r.stderr)
            self.assertEqual([], self.attempt_dirs(name))
            run = self.st.runs[name]
            self.assertEqual(("queued", "studio"), (run["state"], run["assigned_host"]))
            r = self.agent_run(name)  # as the deliver tick of studio starts it
            self.assertEqual(0, r.returncode, r.stderr)
            self.assertEqual("finished", run["state"])
        self.st.add_run(name="plain", brief="FAKE: true\n")
        self.assertEqual(0, self.agent_run("plain", AGENT_RUN_HOST="atlas").returncode)

    def test_xcode_run_is_bound_before_the_work_app_places_it(self):
        self.st.add_run(name="ios4", brief="brief-needs: xcode\nFAKE: true\n")
        seen, real = [], self.client.start

        def start(name, *args):
            seen.append(self.st.runs[name]["assigned_host"])
            return real(name, *args)
        with mock.patch.object(self.client, "start", start), redirect_stderr(io.StringIO()):
            self.assertEqual(0, runner.run_attempt("ios4", self.client))
        self.assertEqual(["studio"], seen)

    def test_xcode_run_that_cannot_be_assigned_does_not_start(self):
        for exc, code in ((api.ApiError(403, "scope"), 75), (api.Unreachable("away"), 69)):
            for host in ("studio", "atlas"):
                name = f"ios5-{host}-{code}"
                self.st.add_run(name=name, brief="brief-needs: xcode\nFAKE: true\n")
                with mock.patch.object(self.client, "assign", side_effect=exc), \
                        mock.patch.object(runner, "START_DEADLINE_S", 0), \
                        mock.patch.dict(os.environ, AGENT_RUN_HOST=host), redirect_stderr(io.StringIO()):
                    self.assertEqual(code, runner.run_attempt(name, self.client))
                self.assertEqual("queued", self.st.runs[name]["state"])
                self.assertTrue(runner.recently_blocked(name, 600))

    def test_xcode_run_fixed_to_a_host_without_it_is_refused(self):
        self.st.add_run(name="ios6", brief="brief-needs: xcode\nFAKE: true\n", host_requirement="atlas")
        r = self.agent_run("ios6", AGENT_RUN_HOST="atlas")
        self.assertEqual(2, r.returncode)
        self.assertFalse(self.st.finish_bodies[-1]["model_ran"])
        self.assertIn("needs host studio", json.dumps(self.st.finish_bodies[-1]))

    def test_xcode_run_asked_for_as_vibe_never_reaches_a_tick_as_the_owner(self):
        for name, assigned in (("ios7", ""), ("ios8", "atlas")):
            self.st.add_run(name=name, kind="scout", brief="brief-needs: xcode\nFAKE: true\n", assigned_host=assigned)
            r = self.agent_run(name, "--run-as", "vibe", AGENT_RUN_HOST="atlas")
            self.assertEqual(78, r.returncode, r.stderr)
            self.assertEqual(("queued", assigned), (self.st.runs[name]["state"], self.st.runs[name]["assigned_host"]))
            # the tick of a host it is assigned to asks for the same account again
            self.assertEqual("vibe", store.read_json(self.tmp / "state" / name / "blocked.json")["run_as"])
        # on studio a start that ends early must not leave it assigned: that tick would start it
        self.st.add_run(name="ios9", kind="scout", brief="brief-needs: xcode\nFAKE: true\n")
        with mock.patch.object(rules, "secret_findings", return_value=["finding"]), redirect_stderr(io.StringIO()):
            self.assertEqual(78, runner.run_attempt("ios9", self.client, "vibe"))
        self.assertEqual("", self.st.runs["ios9"]["assigned_host"])

    def test_claude_brief_carries_the_load_cap_rule(self):
        for kind in ("worker", "implement"):
            brief = launch.compose_brief({"name": "x", "kind": kind, "repo": "ephes/demo", "brief": "B"},
                                         "claude", Path("/ws"), Path("/logs"))
            self.assertIn("`heavy-slot -- <command>`", brief)
            self.assertIn("`heavy-slot --exclusive -- <command>`", brief)
            # Owner 2026-12-09 (too many heavy test runs): the budget reaches every Claude worker.
            self.assertIn("`heavy-slot -- timeout 3600 <command>`", brief)
        codex = launch.compose_brief({"name": "x", "kind": "worker", "brief": "B"}, "codex",
                                     Path("/ws"), Path("/logs"))
        self.assertNotIn(launch.LOAD_NOTE, codex)  # Codex has the rule in codex-common.md
        self.assertIn("heavy-slot --exclusive", codex)
        self.assertIn("- Test budget (owner 2026-12-09", codex)
        # What affected tests are, what runs when, what the gate before the merge is, what "the gates"
        # in a brief means and how simulator, GUI and browser suites start read the same
        # wherever a worker meets them (rules file, Codex rules, Claude brief): restatements in other
        # words kept contradicting each other in a detail.
        shared = (
            "Affected tests are the test files of the code you touched, of the code that uses what you "
            "changed, and the test files you edited; they stay affected tests where they add up to a whole "
            "directory or most of a suite.",
            "While you implement, before review round 1, between review rounds and before the merge, run "
            "the static checks (lint, types) and the affected tests and nothing beyond them.",
            "A whole suite, a whole test directory or a gate chain that contains one runs only when your "
            "brief names that run, or once before the merge when the effect of your change cannot be "
            "narrowed (shared test fixtures or conftest, the configuration of the test runner or the build, "
            "dependency versions): then the suite that depends on what you changed.",
            "The gate before the merge: the static checks, the affected tests of the whole change and, where "
            "the effect cannot be narrowed, that suite must have run green on the tree that gets pushed.",
            # A brief queued before this rule, or written from habit, says "run the full gates".
            "A brief names a whole-suite run only by telling you to run it and naming the suite, the test "
            "directory or the command; \"the gates\", \"the full gates\" or \"the repo's local gates\" mean this "
            "gate.",
            # The lane of one only works when every worker knows it.
            "Simulator, GUI and browser suites (`xcodebuild test`, Qt or Playwright end-to-end runs) fill a host "
            "on their own: one per host at a time. Start the whole heavy step that contains one (the suite, or "
            "the gate chain it belongs to) through a lane of one and then a normal slot: `heavy-slot --dir "
            "~/.cache/heavy-slot/gui --slots 1 --max-load 0 -- heavy-slot -- <command>`. Only from outside any "
            "slot: inside a command that already holds a slot the same line waits for a second slot while it "
            "keeps the first.",
        )
        for sentence in shared:
            for text in (brief, codex, rules.read("rules", "common.md")):
                self.assertIn(sentence, text)

    def test_late_start_answer_never_launches(self):
        self.st.launch = False
        self.st.add_run(name="w4", brief="FAKE: touch $HOME/ran\n")
        r = self.agent_run("w4")
        self.assertEqual(4, r.returncode, r.stderr)
        self.assertFalse((self.tmp / "home" / "ran").exists())
        self.assertEqual({"state": "failed", "report": mock.ANY, "model_ran": False,
                          "exit_code": 4}, self.st.finish_bodies[-1])

    def test_work_app_down_means_no_start(self):
        self.st.down = True
        self.st.add_run(name="w5")
        r = self.agent_run("w5")
        self.assertEqual(runner.EX_NOAPP, r.returncode)
        self.assertEqual([], self.attempt_dirs("w5"))

    def test_host_requirement_checked_locally(self):
        self.st.add_run(name="w6", host_requirement="atlas")
        r = self.agent_run("w6")
        self.assertEqual(runner.EX_CONFIG, r.returncode)
        self.assertNotIn("start", " ".join(c[1] for c in self.st.calls))

    def test_rule_file_secret_refuses_start(self):
        self.st.add_run(name="w7")
        bad = secretscan.Finding("rules/x.md", 3, "token")
        client = api.Client(self.url, "test-token")
        with mock.patch.object(rules, "secret_findings", return_value=[bad]):
            self.assertEqual(runner.EX_CONFIG, runner.run_attempt("w7", client))
        self.assertEqual({}, self.st.attempts)

    def test_cancel_stops_the_group(self):
        self.st.add_run(name="w8", brief="FAKE: sleep 60 & sleep 60\n")
        self.st.cancel.add("w8")
        t = time.time()
        r = self.agent_run("w8")
        self.assertLess(time.time() - t, 30)
        self.assertEqual(1, r.returncode, r.stderr)
        self.assertEqual("cancelled", self.st.finish_bodies[-1]["state"])
        att = store.read_json(self.only_attempt("w8") / "attempt.json")
        self.assertTrue(proc.group_empty(att["pgid"]))

    def test_waits_for_background_children_then_stops_them(self):
        self.st.add_run(name="w9", brief="FAKE: (sleep 60 &) ; true\n")
        r = self.agent_run("w9", AGENT_RUN_GROUP_GRACE="0.5")
        self.assertEqual(0, r.returncode, r.stderr)
        att = store.read_json(self.only_attempt("w9") / "attempt.json")
        self.assertTrue(proc.group_empty(att["pgid"]))

    def test_not_logged_in_releases(self):
        self.st.add_run(name="w10")
        r = self.agent_run("w10", FAKE_LOGGED_IN="false")
        self.assertEqual(3, r.returncode)
        self.assertFalse(self.st.finish_bodies[-1]["model_ran"])
        self.assertIn("is not logged in", json.dumps(self.st.finish_bodies[-1]))

    def test_run_waits_while_claude_does_not_answer_and_starts_afterwards(self):
        # atlas 2026-12-22 and 23: three runs ended as failed while macOS held `claude` after an update.
        claude = self.tmp / "claude"
        self.st.add_run(name="w10b")
        r = self.agent_run("w10b", AGENT_RUN_CLAUDE=str(claude))
        self.assertEqual(runner.EX_BUSY, r.returncode, r.stderr)
        self.assertEqual("queued", self.st.runs["w10b"]["state"])
        self.assertEqual([], self.st.finish_bodies)
        self.assertEqual([], self.attempt_dirs("w10b"))
        self.assertIn("the claude program does not start (No such file or directory)",
                      self.st.claude_down["studio"])
        self.assertIn("confirmation on the screen", self.st.claude_down["studio"])
        # The next tick still gets no answer; the run is offered again, but nothing starts.
        with mock.patch.dict(os.environ, AGENT_RUN_CLAUDE=str(claude)), \
                mock.patch.object(ticks, "spawn") as spawn, mock.patch.object(ticks, "COOLDOWN_S", 0):
            ticks.deliver(self.client)
            self.assertIn("studio", self.st.claude_down)
            # It answers again: the tick takes the report back and starts the run.
            claude.symlink_to(FAKE)
            spawn.reset_mock()
            ticks.deliver(self.client)
            spawn.assert_called_once_with("w10b")
        self.assertEqual({}, self.st.claude_down)
        self.assertEqual(0, self.agent_run("w10b").returncode)

    def test_codex_run_does_not_ask_claude(self):
        self.st.dispatch = {"pool": "codex", "provider": "codex", "model": "gpt-6.3-astra", "effort": "high"}
        self.st.add_run(name="w10c", account="codex")
        self.assertEqual(0, self.agent_run("w10c", AGENT_RUN_CLAUDE=str(self.tmp / "absent")).returncode)
        self.assertEqual({}, self.st.claude_down)

    def test_no_start_while_the_missing_answer_cannot_be_reported(self):
        self.st.add_run(name="w10d")
        self.st.answers.append(("/claude", 404, b'{"error": "not found"}'))
        r = self.agent_run("w10d", AGENT_RUN_CLAUDE=str(self.tmp / "absent"))
        self.assertEqual(runner.EX_BUSY, r.returncode, r.stderr)
        self.assertNotIn("/api/runs/w10d/start", [path for _, path in self.st.calls])
        self.assertTrue(runner.recently_blocked("w10d", 600))

    def test_a_lost_report_is_repeated_before_the_start(self):
        self.st.add_run(name="w10e")
        self.st.answers.append(("/claude", 503, b"away"))
        r = self.agent_run("w10e", AGENT_RUN_CLAUDE=str(self.tmp / "absent"), AGENT_RUN_START_DEADLINE="20")
        self.assertEqual(runner.EX_BUSY, r.returncode, r.stderr)
        self.assertEqual("studio", self.st.runs["w10e"]["assigned_host"])

    def test_waiting_claude_runs_leave_the_starts_of_a_tick_to_codex(self):
        for i in range(ticks.SPAWN_MAX):
            self.st.add_run(name=f"a-claude-{i}", assigned_host="studio")
        self.st.add_run(name="z-codex", account="codex", assigned_host="studio")
        with mock.patch.dict(os.environ, AGENT_RUN_CLAUDE=str(self.tmp / "absent")), \
                mock.patch.object(ticks, "spawn") as spawn:
            ticks.deliver(self.client)
        self.assertEqual(mock.call("z-codex"), spawn.call_args_list[0])

    def test_a_tick_with_a_working_claude_reports_nothing(self):
        ticks.deliver(self.client)
        self.assertFalse([path for _, path in self.st.calls if path.endswith("/claude")])

    def test_missing_claude_behind_the_token_shim_is_not_a_missing_login(self):
        token = self.tmp / "home/.config/claude-main/oauth-token"
        token.parent.mkdir(parents=True)
        token.write_text("fake\n")
        env = launch.claude_env("claude", self.tmp, {"HOME": str(self.tmp / "home"), "PATH": "/usr/bin:/bin"})
        with self.assertRaises(launch.LaunchRefused) as refused:
            launch.check_login("claude", "claude", env)
        self.assertEqual(3, refused.exception.code)
        self.assertIn("does not start (missing or not executable, exit 127)", str(refused.exception))

    def test_claude_that_hangs_or_is_killed_is_not_a_missing_login(self):
        # atlas 2026-12-22: macOS held `claude` for a confirmation after a Homebrew update.
        claude = self.tmp / "claude"
        for script, text in (("exec sleep 60", "does not respond"), ("kill -9 $$", "killed by signal 9")):
            write_stub(claude, f"#!/bin/sh\n{script}\n")
            limit = 1 if "sleep" in script else 30
            with mock.patch.object(launch, "AUTH_STATUS_TIMEOUT_S", limit), \
                    self.assertRaises(launch.LaunchRefused) as refused:
                launch.check_login(str(claude), "claude", dict(os.environ))
            self.assertEqual(3, refused.exception.code)
            self.assertIn(text, str(refused.exception))
            self.assertIn("confirmation on the screen", str(refused.exception))
            self.assertNotIn("not logged in", str(refused.exception))

    def test_codex_quota_guard_and_sandbox_flags(self):
        self.st.dispatch = {"pool": "codex", "provider": "codex", "model": "gpt-6.2-sol",
                            "effort": "medium"}
        argv_file = self.tmp / "argv"
        self.st.add_run(name="cx1", kind="scout", brief="FAKE: true\n")
        r = self.agent_run("cx1", FAKE_GUARD_RC="3", FAKE_ARGV_FILE=str(argv_file),
                           FAKE_GUARD_MSG="codex-quota-guard: Codex weekly limit is at 100% until"
                           " 2026-12-10 02:00 UTC (reading from 2026-12-09 09:00 UTC); a Codex run now"
                           " would spend paid credits. Set CODEX_QUOTA_ALLOW_CREDITS=1 to run anyway.")
        self.assertEqual(3, r.returncode)
        self.assertFalse(argv_file.exists())
        self.assertFalse(self.st.finish_bodies[-1]["model_ran"])
        # The refusal names the guard's reason, not only its exit code.
        self.assertIn("Codex weekly limit is at 100% until 2026-12-10 02:00 UTC (reading from"
                      " 2026-12-09 09:00 UTC)", json.dumps(self.st.finish_bodies[-1]))
        self.st.add_run(name="cx2", kind="scout",
                        brief='FAKE: echo "$UV_TOOL_DIR $UV_TOOL_BIN_DIR $PREK_HOME $PATH" > $HOME/tooldirs\n')
        r = self.agent_run("cx2", FAKE_ARGV_FILE=str(argv_file))
        self.assertEqual(0, r.returncode, r.stderr)
        argv = argv_file.read_text().splitlines()
        for flag in ("exec", "--skip-git-repo-check", "workspace-write", "approval_policy=never",
                     "sandbox_workspace_write.network_access=true", "model_reasoning_effort=medium"):
            self.assertIn(flag, argv)
        self.assertEqual("gpt-6.2-sol", argv[argv.index("-m") + 1])
        # The sandbox cannot write uv's tool directories or prek's home: the runner points them at
        # writable places (ops-meta session-patterns-20261215, proposal 3).
        prek = str(self.tmp / "home" / ".cache/prek")
        self.assertEqual("--add-dir", argv[argv.index(prek) - 1])
        # Two caches the affected tests and audits write, and only these folders: not their parents,
        # and not workspace-gc's state (a removal from inside a run is refused anyway).
        home = self.tmp / "home"
        added = [path for option, path in zip(argv, argv[1:]) if option == "--add-dir"]
        for cache in (home / ".cache/daybook-tests", home / "Library/Caches/pip-audit"):
            self.assertIn(str(cache), added)
            self.assertTrue(cache.is_dir())
        self.assertEqual(0o700, (home / ".cache/daybook-tests").stat().st_mode & 0o777)
        for wide in (home, home / ".cache", home / "Library/Caches", home / ".local/state/workspace-gc"):
            self.assertNotIn(str(wide), added)
        ws = Path(argv[argv.index("-C") + 1])
        self.assertEqual([str(ws / ".cache/uv-tools"), str(ws / ".cache/uv-tool-bin"), prek],
                         (self.tmp / "home" / "tooldirs").read_text().split()[:3])
        # The worker-writable bin directory is not on the launcher's PATH: what a worker leaves there
        # must not stand in for `codex` or the quota guard of the next attempt outside the sandbox.
        self.assertNotIn(".cache/uv-tool-bin", (self.tmp / "home" / "tooldirs").read_text().split()[3])
        brief = (self.only_attempt("cx2") / "brief.md").read_text()
        self.assertIn("# Codex rules (all runs)", brief)
        self.assertNotIn("__W__", brief)
        self.assertNotIn("Runner note", brief)
        self.assertIn("Clock: this attempt started at", brief)

    def test_guard_reason_passes_only_the_quota_block_line(self):
        block = ("codex-quota-guard: Codex 5-hour limit is at 100% until 2026-12-10 02:00 UTC"
                 " (reading from 2026-12-09 09:00 UTC); a Codex run now would spend paid credits.")
        self.assertEqual("Codex 5-hour limit is at 100% until 2026-12-10 02:00 UTC (reading from"
                         " 2026-12-09 09:00 UTC)", launch.guard_reason(3, "noise\n" + block + "\n"))
        tiny = block.replace("at 100%", "at 1e-05%")
        self.assertIn("at 1e-05% until 2026-12-10 02:00 UTC", launch.guard_reason(3, tiny))
        # Any other failure may echo an arbitrary environment value: never passed on.
        bad = "codex-quota-guard: CODEX_QUOTA_MAX_PERCENT must be a number, not 'not-a-number'"
        self.assertNotIn("not-a-number", launch.guard_reason(2, bad))
        self.assertNotIn("not-a-number", launch.guard_reason(3, bad))
        self.assertNotIn("Codex", launch.guard_reason(2, block))
        unknown = ("codex-quota-guard: Codex limits unknown: the newest reading is from 2026-12-09 09:00 UTC, not from"
                   " the last 30 minutes (live reading failed: secret); a Codex run now could spend paid credits.")
        self.assertEqual("Codex limits unknown: the newest reading is from 2026-12-09 09:00 UTC",
                         launch.guard_reason(3, unknown))

    def test_guard_reason_reads_the_real_guards_live_and_fallback_blocks(self):
        # The guard in this repository, with a fake `codex app-server`: the live block line and
        # the session-record fallback (live read refused) both keep the shape agent-run passes on.
        guard = TOOL.parent / "codex-quota-guard" / "bin" / "codex-quota-guard"
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            resets = int(time.time()) + 3600
            fake = tmp / "codex"
            fake.write_text(
                f"#!{sys.executable}\nimport json, sys\n"
                "for line in sys.stdin:\n"
                "    if json.loads(line).get('id') == 2:\n"
                f"        reply = json.loads(open({str(tmp / 'reply.json')!r}).read())\n"
                "        print(json.dumps(dict(id=2, **reply)), flush=True)\n")
            fake.chmod(0o755)
            sessions = tmp / "sessions"
            sessions.mkdir()
            now = dt.datetime.now(dt.timezone.utc)

            def record(used, at):
                (sessions / "rollout-a.jsonl").write_text(json.dumps({
                    "timestamp": at.isoformat(), "payload": {"rate_limits": {"primary": {
                        "used_percent": used, "window_minutes": 300, "resets_at": resets}}}}) + "\n")
            live = {"result": {"rateLimits": {"primary": {
                "usedPercent": 100, "windowDurationMins": 10080, "resetsAt": resets}}}}
            refused = {"error": {"message": "not logged in"}}
            full = r"^Codex {} limit is at 100% until .+ UTC \(reading from .+ UTC\)$"
            for reply, used, at, shape in (
                    (live, 100, now, full.format("weekly")), (refused, 100, now, full.format("5-hour")),
                    (refused, 40, now - dt.timedelta(hours=1),
                     r"^Codex limits unknown: the newest reading is from [\d-]+ [\d:]+ UTC$")):
                record(used, at)
                (tmp / "reply.json").write_text(json.dumps(reply))
                env = {"PATH": "", "HOME": str(tmp), "CODEX_HOME": str(tmp),
                       "CODEX_QUOTA_CODEX_BIN": str(fake)}
                r = subprocess.run([sys.executable, str(guard), "--quiet"], env=env, check=False,
                                   capture_output=True, text=True, timeout=60)
                self.assertEqual(3, r.returncode, r.stderr)
                self.assertRegex(launch.guard_reason(r.returncode, r.stderr), shape)

    def test_clock_uses_the_recorded_start(self):
        self.assertEqual("2026-12-09 08:15", launch.clock("2026-12-09T09:15:30+01:00"))
        self.assertEqual("2026-12-09 08:15", launch.clock("2026-12-09T08:15:00"))
        self.assertRegex(launch.clock(None), r"^\d{4}-\d\d-\d\d \d\d:\d\d$")
        self.assertRegex(launch.clock("garbage"), r"^\d{4}-\d\d-\d\d \d\d:\d\d$")

    def test_effort_from_attempt_when_dispatch_has_none(self):
        # Older work-app answers: dispatch carries the pool default (empty worker effort), the
        # run's own effort is on the attempt only.
        self.st.dispatch = {"pool": "claude", "provider": "claude", "model": "claude-opus-5-5",
                            "effort": ""}
        argv_file = self.tmp / "argv"
        self.st.add_run(name="ef1", account="claude", effort="medium", brief="FAKE: true\n")
        r = self.agent_run("ef1", FAKE_ARGV_FILE=str(argv_file))
        self.assertEqual(0, r.returncode, r.stderr)
        argv = argv_file.read_text().splitlines()
        self.assertEqual("medium", argv[argv.index("--effort") + 1])
        self.assertIn("effort=medium", r.stderr)
        # Codex: the attempt's effort wins over the brief header and the medium default.
        self.st.dispatch = {"pool": "codex", "provider": "codex", "model": "gpt-6.2-sol",
                            "effort": ""}
        self.st.add_run(name="ef2", kind="scout", account="codex", effort="xhigh",
                        brief="codex-effort: high\nFAKE: true\n")
        r = self.agent_run("ef2", FAKE_ARGV_FILE=str(argv_file))
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("model_reasoning_effort=xhigh", argv_file.read_text().splitlines())
        # Without any effort the Claude argv has no --effort (provider default).
        self.st.dispatch = {"pool": "claude", "provider": "claude", "model": "claude-opus-5-5",
                            "effort": ""}
        self.st.add_run(name="ef3", brief="FAKE: true\n")
        r = self.agent_run("ef3", FAKE_ARGV_FILE=str(argv_file))
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertNotIn("--effort", argv_file.read_text().splitlines())

    def test_implementation_effort_defaults_to_high_unless_requested(self):
        run = {"kind": "implement"}
        self.assertEqual(("gpt-6.3-astra", "high"), launch.codex_model(run, {"effort": ""}))
        run["brief"] = "codex-effort: medium\n"
        self.assertEqual("medium", launch.codex_model(run, {})[1])
        self.assertEqual("xhigh", launch.codex_model(run, {"effort": "xhigh"})[1])

    def test_codex_model_floor(self):
        self.assertEqual(("gpt-6.3-astra", "medium"), launch.codex_model({}, {}))
        with self.assertRaises(launch.LaunchRefused):
            launch.codex_model({"brief": "codex-model: other-model\n"}, {})
        for model in ("gpt-6.2-astra", "gpt-6.3-astra"):
            with self.subTest(model=model):
                self.assertEqual((model, "high"), launch.codex_model(
                    {"brief": f"codex-model: {model}\ncodex-effort: high\n"}, {}))
        self.assertEqual(("gpt-6.3-astra", "medium"), launch.codex_model({}, {"model": "gpt-6.3-astra"}))

    def test_codex_worker_launches_astra_from_dispatch(self):
        self.st.dispatch = {"pool": "codex", "provider": "codex", "model": "gpt-6.3-astra",
                            "effort": "high"}
        argv_file = self.tmp / "argv"
        # A nonempty admission wins even when the attempt names different settings.
        self.st.add_run(name="astra", account="codex", model="gpt-6.2-sol", effort="medium",
                        brief="FAKE: true\n")
        result = self.agent_run("astra", FAKE_ARGV_FILE=str(argv_file))
        self.assertEqual(0, result.returncode, result.stderr)
        argv = argv_file.read_text().splitlines()
        self.assertEqual("gpt-6.3-astra", argv[argv.index("-m") + 1])
        self.assertIn("model_reasoning_effort=high", argv)

    def test_atlas_token_shim(self):
        home = self.tmp / "home"
        tokf = home / ".config/claude-katharina/oauth-token"
        tokf.parent.mkdir(parents=True)
        tokf.write_text("tok-value-123\n")
        adir = store.attempt_dir("x", "0" * 8 + "-0000-4000-8000-" + "0" * 12)
        env = launch.claude_env("claude-katharina", adir, dict(os.environ))
        self.assertEqual("tok-value-123", env["CLAUDE_CODE_OAUTH_TOKEN"])
        self.assertTrue(env["PATH"].startswith(str(adir / "shim")))
        self.assertNotIn("tok-value-123", (adir / "shim" / "claude").read_text())
        main = launch.claude_env("claude", adir, dict(env, CLAUDE_CONFIG_DIR="x", HOME=str(home)))
        self.assertNotIn("CLAUDE_CONFIG_DIR", main)
        self.assertNotIn("CLAUDE_CODE_OAUTH_TOKEN", main)  # no main token file: keychain login

    def test_main_account_token_shim(self):
        home = self.tmp / "home"
        tokf = home / ".config/claude-main/oauth-token"
        tokf.parent.mkdir(parents=True)
        tokf.write_text("main-tok-456\n")
        adir = store.attempt_dir("y", "1" * 8 + "-0000-4000-8000-" + "0" * 12)
        env = launch.claude_env("claude", adir, dict(os.environ, HOME=str(home), CLAUDE_CONFIG_DIR="x"))
        self.assertEqual("main-tok-456", env["CLAUDE_CODE_OAUTH_TOKEN"])
        self.assertNotIn("CLAUDE_CONFIG_DIR", env)
        shim = (adir / "shim" / "claude").read_text()
        self.assertIn("unset CLAUDE_CONFIG_DIR", shim)
        self.assertNotIn("main-tok-456", shim)


FAKE_SECRET = "ghp_" + "abcdefghijklmnopqrstuvwxyz0123"  # secret-shaped, not a secret


class PreviousReportTests(Base):
    """Scout E 1209, bundle 6: a new attempt of the same run on the same host is pointed at the
    final message of its latest ended attempt."""

    def run_once(self, name):
        before = set(self.attempt_dirs(name))
        run = self.st.runs[name]
        run["state"], run["current_attempt"] = "queued", None
        r = self.agent_run(name)
        self.assertEqual(0, r.returncode, r.stderr)
        new = set(self.attempt_dirs(name)) - before
        self.assertEqual(1, len(new), new)
        adir = new.pop()
        return adir, (adir / "brief.md").read_text(), r.stderr

    def test_third_attempt_points_to_the_latest_ended_attempt(self):
        self.st.add_run(name="other", repo="ephes/demo", brief="FAKE: true\n")
        self.run_once("other")  # same repo, another run: never a pointer for p1
        self.st.add_run(name="p1", repo="ephes/demo", brief="FAKE: true\n")
        first, brief1, err1 = self.run_once("p1")
        self.assertNotIn("Previous attempt", brief1)
        self.assertIn("no previous report", err1)
        second, brief2, _ = self.run_once("p1")
        self.assertIn(f"is in {first / 'report.out'}.", brief2)
        self.assertIn(f"({first.name}, done, exit 0, ended ", brief2)
        third, brief3, err3 = self.run_once("p1")
        self.assertIn(f"is in {second / 'report.out'}.", brief3)
        self.assertNotIn(str(first), brief3)
        self.assertIn(f"previous report {second.name}", err3)
        # The pointer comes before the clock line, after the runner's notes.
        self.assertLess(brief3.index("Previous attempt (runner)"), brief3.index("Clock: this attempt"))
        self.assertLess(brief3.index("Runner note: you run headless"), brief3.index("Previous attempt (runner)"))
        # Without the latest attempt's final message here (another host, gc) no older one stands in.
        (third / "report.out").unlink()
        _, brief4, _ = self.run_once("p1")
        self.assertNotIn("Previous attempt", brief4)

    def test_the_work_apps_history_decides_which_attempt_is_the_latest(self):
        name = "p2"
        current = store.attempt_dir(name, "c" * 8 + "-0000-4000-8000-" + "c" * 12)

        def aid(ch):
            return ch * 8 + "-0000-4000-8000-" + ch * 12

        def local(ch, report="done\n"):
            adir = store.attempt_dir(name, aid(ch))
            store.write_json(adir / "attempt.json", {"name": name, "attempt_id": aid(ch)})
            if report is not None:
                (adir / "report.out").write_text(report)
            return adir

        def server(ch, hour, host="studio", model_ran=True, finished=True):
            return {"attempt_id": aid(ch), "host": host, "state": "failed", "model_ran": model_ran,
                    "exit_code": 1, "finished_at": f"2026-12-09T{hour:02d}:00:00+00:00" if finished else None}

        def pick(*history):
            got = launch.previous_report(current, {"name": name, "attempts": list(history)}, "studio")
            return got and Path(got["path"]).parent.name

        old = local("a")
        local("d")  # a local directory the history does not name as the latest
        self.assertEqual(aid("a"), pick(server("a", 10), server("b", 11, model_ran=False)))
        self.assertIn("(" + aid("a") + ", failed, exit 1, ended 2026-12-09 10:00 UTC)",
                      launch.PREVIOUS_NOTE.format(**launch.previous_report(
                          current, {"name": name, "attempts": [server("a", 10)]}, "studio")))
        # studio, then atlas, then studio again: the atlas attempt is the latest, its report is not here
        self.assertIsNone(pick(server("a", 10), server("b", 11, host="atlas")))
        self.assertIsNone(pick(server("a", 10), server("e", 12)))  # latest has no directory here
        local("e", report="")
        self.assertIsNone(pick(server("a", 10), server("e", 12)))  # latest without a final message
        self.assertEqual(aid("a"), pick(server("a", 10), server("f", 13, finished=False)))  # not ended
        # finished_at compared as instants, not as text (".5" sorts before "Z" in text)
        b, a = server("b", 10), server("a", 10)
        b["finished_at"], a["finished_at"] = "2026-12-09T10:00:00.500000+00:00", "2026-12-09T10:00:00Z"
        local("b")
        self.assertEqual(aid("b"), pick(a, b))
        # After `resync` the run has a new id; the attempt id from the run's own history still names
        # its local directory.
        store.update_json(old / "attempt.json", run={"name": name, "id": 99})
        got = launch.previous_report(current, {"name": name, "id": 7, "attempts": [server("a", 10)]}, "studio")
        self.assertEqual(str(old / "report.out"), got["path"])
        # Any ISO form of the end works (one fraction digit, Z); one that cannot be ordered: no pointer.
        a["finished_at"], b["finished_at"] = "2026-12-09t10:00:00.6z", "2026-12-09T10:00:00.5+00:00"
        self.assertEqual(aid("a"), pick(a, b))
        self.assertIn("ended 2026-12-09 10:00 UTC", launch.PREVIOUS_NOTE.format(
            **launch.previous_report(current, {"name": name, "attempts": [a]}, "studio")))
        b["finished_at"] = "yesterday"
        self.assertIsNone(pick(a, b))
        self.assertIsNone(pick())  # first start
        self.assertIsNone(launch.previous_report(current, {"name": name}, "studio"))  # no history
        self.assertTrue(old.is_dir())


class ProblemTests(Base):
    """Scout E 1209, bundle 7: ``agent-run problem`` in the active attempt, added to the report."""

    def test_problems_reach_the_report_once_and_in_order_without_secrets(self):
        home = self.tmp / "home"
        brief = ("FAKE: agent-run problem 'first: relay  timed out' > $HOME/p1 2>&1\n"
                 "FAKE: agent-run problem second one\n"
                 f"FAKE: agent-run problem 'value {FAKE_SECRET} leaked' > $HOME/p3 2>&1; echo $? > $HOME/p3rc\n"
                 "FAKE: cp \"$AGENT_RUN_DIR/logs/problems.jsonl\" $HOME/after-cli\n"
                 # past the command: the runner checks the file again
                 f"FAKE: echo '{{\"text\": \"direct {FAKE_SECRET}\"}}' >> \"$AGENT_RUN_DIR/logs/problems.jsonl\"\n")
        self.st.add_run(name="pr1", brief=brief)
        r = self.agent_run("pr1", FAKE_REPORT_APPEND=f"{problems.HEADING}\n1. forged\n")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("problem recorded (1 in this attempt)", (home / "p1").read_text())
        self.assertEqual("1", (home / "p3rc").read_text().strip())
        self.assertIn("secret-check finding (token)", (home / "p3").read_text())
        self.assertNotIn(FAKE_SECRET, (home / "p3").read_text())
        self.assertNotIn(FAKE_SECRET, (home / "after-cli").read_text())
        self.assertEqual(2, len((home / "after-cli").read_text().splitlines()))
        adir = self.only_attempt("pr1")
        report = store.read_json(adir / "result.json")["report"]
        self.assertNotIn(FAKE_SECRET, report)
        self.assertEqual(1, report.count(f"\n{problems.HEADING}\n"))
        self.assertIn("## (worker text) Runner: harness problems", report)
        section = report.split(f"\n{problems.HEADING}\n", 1)[1]
        self.assertIn("1. first: relay timed out\n2. second one\n3. (line dropped: secret-check finding: token)",
                      section)
        self.assertEqual(1, section.count("second one"))
        body = self.st.finish_bodies[-1]
        self.assertEqual(report, body["report"])
        # Repeating the completion sends nothing new, and the same body.
        n = len(self.st.finish_bodies)
        self.assertTrue(runner.deliver_attempt(self.client, adir))
        ticks.deliver(self.client, start_assigned=False)
        self.assertEqual(n, len(self.st.finish_bodies))
        self.assertEqual(report, store.read_json(adir / "result.json")["report"])
        self.assertIn(problems.NOTE, (adir / "brief.md").read_text())
        codex = launch.compose_brief({"name": "x", "kind": "worker", "brief": "B"}, "codex",
                                     Path("/ws"), Path("/logs"))
        self.assertEqual(1, codex.count(problems.NOTE))

    def test_without_an_active_attempt_the_command_says_so(self):
        err = io.StringIO()
        with mock.patch.dict(os.environ, {}, clear=True), redirect_stderr(err):
            self.assertEqual(2, cli.main(["problem", "x"]))
        self.assertIn("no active attempt", err.getvalue())
        self.assertIn("nothing recorded", err.getvalue())
        aid = "f" * 8 + "-0000-4000-8000-" + "f" * 12
        adir = store.attempt_dir("pr2", aid)
        store.write_json(adir / "attempt.json", {"name": "pr2", "attempt_id": aid, "phase": "ended"})
        store.write_json(adir / "result.json", runner.make_result("finished", 0, "r", True))
        err = io.StringIO()
        with mock.patch.dict(os.environ, {"AGENT_RUN_DIR": str(adir), "AGENT_RUN_ATTEMPT": aid}), \
                redirect_stderr(err):
            self.assertEqual(2, cli.main(["problem", "x"]))
        self.assertIn(f"attempt {aid} is ended", err.getvalue())
        self.assertFalse(problems.path(adir).exists())
        self.assertEqual("", problems.section(adir))

    def test_every_accepted_problem_reaches_the_report(self):
        aid = "d" * 8 + "-0000-4000-8000-" + "d" * 12
        adir = store.attempt_dir("pr4", aid)
        (adir / "logs").mkdir()
        store.write_json(adir / "attempt.json", {"name": "pr4", "attempt_id": aid, "phase": "running"})
        text = "\U0001F600" * problems.MAX_TEXT  # the worst JSON escaping
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            for _ in range(problems.MAX_ENTRIES):
                self.assertEqual(0, problems.record(adir, aid, [text]))
            self.assertEqual(2, problems.record(adir, aid, ["one more"]))
        section = problems.section(adir)
        self.assertEqual(problems.MAX_ENTRIES, section.count(text))
        self.assertNotIn("dropped", section)

    def test_a_torn_last_line_and_concurrent_calls(self):
        aid = "a" * 8 + "-0000-4000-8000-" + "a" * 12
        adir = store.attempt_dir("pr6", aid)
        store.write_json(adir / "attempt.json", {"name": "pr6", "attempt_id": aid, "phase": "running"})
        (adir / "logs").mkdir()
        problems.path(adir).write_text('{"text": "torn')  # a write cut off without its newline
        with redirect_stdout(io.StringIO()):
            self.assertEqual(0, problems.record(adir, aid, ["next"]))
        self.assertIn("1. (line dropped: not a recorded line)\n2. next\n", problems.section(adir))
        real_write = os.write

        def short_write(fd, data):  # one byte at a time: still recorded whole
            return real_write(fd, data[:1])

        with mock.patch.object(problems.os, "write", short_write), redirect_stdout(io.StringIO()):
            self.assertEqual(0, problems.record(adir, aid, ["slow disk"]))
        self.assertIn("3. slow disk\n", problems.section(adir))
        before = problems.path(adir).read_bytes()

        def part_then_full(fd, data):  # some bytes land, then the disk is full
            if len(data) > 5:
                return real_write(fd, data[:-5])
            raise OSError(28, "No space left on device")

        with mock.patch.object(problems.os, "write", part_then_full), \
                redirect_stderr(io.StringIO()) as err:
            self.assertEqual(1, problems.record(adir, aid, ["full disk"]))
        self.assertIn("not recorded", err.getvalue())
        self.assertEqual(before, problems.path(adir).read_bytes())
        with mock.patch.object(problems.os, "fsync", side_effect=OSError(5, "I/O error")), \
                redirect_stderr(io.StringIO()):
            self.assertEqual(1, problems.record(adir, aid, ["no sync"]))
        self.assertEqual(before, problems.path(adir).read_bytes())
        with mock.patch.object(problems.os, "fsync", side_effect=OSError(5, "I/O error")), \
                mock.patch.object(problems.os, "ftruncate", side_effect=OSError(5, "I/O error")), \
                redirect_stderr(io.StringIO()) as err:
            self.assertEqual(1, problems.record(adir, aid, ["no way back"]))
        self.assertIn("it may be recorded all the same", err.getvalue())
        self.assertNotIn("not recorded", err.getvalue())
        self.assertIn("4. no way back\n", problems.section(adir))  # it is, here
        with redirect_stdout(io.StringIO()):
            for n in range(problems.MAX_ENTRIES - 5):
                self.assertEqual(0, problems.record(adir, aid, [f"p{n}"]))
        results = []

        def call(n):
            results.append(problems.record(adir, aid, [f"race {n}"]))

        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            threads = [threading.Thread(target=call, args=(n,)) for n in range(2)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
        self.assertEqual([0, 2], sorted(results))
        section = problems.section(adir)
        self.assertEqual(1, section.count("race "))
        self.assertIn(f"{problems.MAX_ENTRIES}. race ", section)

    def test_a_hostile_problems_file_never_stalls_or_breaks_the_report(self):
        aid = "b" * 8 + "-0000-4000-8000-" + "b" * 12
        adir = store.attempt_dir("pr5", aid)
        store.write_json(adir / "attempt.json", {"name": "pr5", "attempt_id": aid, "phase": "running"})
        target = problems.path(adir)
        target.parent.mkdir(parents=True, exist_ok=True)
        os.mkfifo(target)  # a blocking open would hang here
        self.assertEqual("", problems.section(adir))
        with redirect_stderr(io.StringIO()) as err:
            self.assertEqual(2, problems.record(adir, aid, ["x"]))
        self.assertIn("cannot be opened as a regular file", err.getvalue())
        target.unlink()
        outside = self.tmp / "outside.jsonl"
        outside.write_text('{"text": "read through a link"}\n')
        target.symlink_to(outside)
        self.assertEqual("", problems.section(adir))
        with redirect_stderr(io.StringIO()):
            self.assertEqual(2, problems.record(adir, aid, ["x"]))
        self.assertEqual('{"text": "read through a link"}\n', outside.read_text())
        target.unlink()
        logs = target.parent
        logs.rename(self.tmp / "real-logs")
        (self.tmp / "real-logs" / problems.FILE).write_text('{"text": "through a linked directory"}\n')
        logs.symlink_to(self.tmp / "real-logs")
        self.assertEqual("", problems.section(adir))
        with redirect_stderr(io.StringIO()):
            self.assertEqual(2, problems.record(adir, aid, ["x"]))
        logs.unlink()
        logs.mkdir()
        target.write_text("[" * 100_000 + "\n" + json.dumps({"text": "after"}) + "\n")
        self.assertIn("1. (line dropped: not a recorded line)\n2. after\n", problems.section(adir))

    def test_limits_and_a_dead_runner_keeps_the_problems(self):
        aid = "e" * 8 + "-0000-4000-8000-" + "e" * 12
        adir = store.attempt_dir("pr3", aid)
        (adir / "logs").mkdir()
        store.write_json(adir / "attempt.json", {"name": "pr3", "attempt_id": aid, "phase": "running"})
        self.assertEqual(2, problems.record(adir, aid, ["x" * (problems.MAX_TEXT + 1)]))
        self.assertEqual(2, problems.record(adir, aid, ["  "]))
        self.assertEqual(2, problems.record(adir, "0" * 8 + "-0000-4000-8000-" + "0" * 12, ["x"]))
        with redirect_stdout(io.StringIO()):
            self.assertEqual(0, problems.record(adir, aid, ["only", "one"]))
        self.assertIn("1. only one\n", problems.section(adir))
        # a runner that died: deliver settles the attempt as unknown, with the problems
        dead = subprocess.Popen(["true"])
        dead.wait()
        self.st.add_run(name="pr3", state="running", current_attempt=aid)
        self.st.attempts[aid] = {"attempt_id": aid, "run": "pr3", "state": "running", "pool": "claude",
                                 "result": None}
        store.update_json(adir / "attempt.json", runner_pid=dead.pid, runner_start="Thu Jan 1 00:00:00 1970",
                          created_at=store.iso(), pgid=dead_pgid(), run={"name": "pr3", "kind": "worker"})
        ticks.deliver(self.client, start_assigned=False)
        body = self.st.finish_bodies[-1]
        self.assertEqual("unknown", body["state"])
        self.assertIn(f"{problems.HEADING}\n", body["report"])
        self.assertIn("1. only one", body["report"])


    def test_problem_retries_a_create_that_finds_no_file_once(self):
        # macOS can answer ENOENT to an O_CREAT below a folder descriptor while another process
        # creates the same file (heavy-tests 1209): the second open finds it.
        aid = "f" * 8 + "-0000-4000-8000-" + "f" * 12
        adir = store.attempt_dir("pr4", aid)
        (adir / "logs").mkdir()
        store.write_json(adir / "attempt.json", {"name": "pr4", "attempt_id": aid, "phase": "running"})
        real, calls = os.open, []

        def first_create_fails(name, flags, *args, **kwargs):
            if name == problems.FILE:
                calls.append(flags)
                if len(calls) == 1:
                    raise FileNotFoundError(2, "No such file or directory")
            return real(name, flags, *args, **kwargs)

        with mock.patch.object(problems.os, "open", side_effect=first_create_fails), \
                redirect_stdout(io.StringIO()) as out:
            self.assertEqual(0, problems.record(adir, aid, ["raced"]))
        self.assertEqual(len(calls), 2)
        self.assertIn("problem recorded (1 in this attempt)", out.getvalue())
        self.assertIn("1. raced", problems.section(adir))
        # twice in a row: refused as before, nothing else tried; a read never retries
        def every_create_fails(name, flags, *args, **kwargs):
            if name == problems.FILE:
                calls.append(flags)
                raise FileNotFoundError(2, "No such file or directory")
            return real(name, flags, *args, **kwargs)

        calls.clear()
        with mock.patch.object(problems.os, "open", side_effect=every_create_fails), \
                redirect_stderr(io.StringIO()) as err:
            self.assertEqual(2, problems.record(adir, aid, ["again"]))
        self.assertEqual(len(calls), 2)
        self.assertIn("cannot be opened as a regular file", err.getvalue())
        with mock.patch.object(problems.os, "open", side_effect=first_create_fails):
            calls.clear()
            self.assertIsNone(problems._open(adir, os.O_RDONLY))
        self.assertEqual(len(calls), 1)


class DeliverTests(Base):
    def test_outage_at_finish_spools_and_deliver_sends_once(self):
        go = self.tmp / "go"
        self.st.add_run(name="d1", brief=f"FAKE: {self.released(go)}\n")
        p = subprocess.Popen([sys.executable, str(BIN), "d1"], env=self.env,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        deadline = time.time() + 20
        while not any(a["state"] == "running" for a in self.st.attempts.values()):
            self.assertLess(time.time(), deadline)
            time.sleep(0.05)
        self.st.down = True          # the app goes away while the worker runs
        go.touch()
        out, err = p.communicate(timeout=60)
        self.assertEqual(1, p.returncode, err)  # finished locally, delivery pending
        adir = self.only_attempt("d1")
        self.assertTrue((adir / "result.json").exists())
        self.assertFalse((adir / "delivered.json").exists())
        self.assertEqual(1, ticks.deliver(self.client, start_assigned=False))
        self.st.down = False
        self.assertEqual(0, ticks.deliver(self.client, start_assigned=False))
        self.assertTrue((adir / "delivered.json").exists())
        aid = adir.name
        self.assertEqual("done", self.st.attempts[aid]["state"])
        n = len(self.st.finish_bodies)
        ticks.deliver(self.client, start_assigned=False)
        self.assertEqual(n, len(self.st.finish_bodies))

    def test_a_report_the_app_would_refuse_is_cleaned_and_shortened(self):
        self.st.add_run(name="d1", brief="FAKE: printf 'begin\\000 of it\\n'; yes x | head -c 250000; echo the end\n")
        p = self.agent_run("d1")
        self.assertEqual(0, p.returncode, p.stderr)
        report = self.st.finish_bodies[-1]["report"]
        self.assertTrue(report.startswith("begin of it\n"))
        self.assertIn("the end\n", report[-200:])
        self.assertIn("characters left out by the runner", report)
        self.assertEqual(200_000, len(report))
        self.assertEqual("finished", self.st.runs["d1"]["state"])
        self.assertIsNone(self.st.runs["d1"]["current_attempt"])
        # the spool keeps the whole text
        self.assertGreater(len(store.read_json(self.only_attempt("d1") / "result.json")["report"]), 250_000)

    def test_finish_payload_fits_every_free_text(self):
        res = runner.make_result("finished", 0, "ok", True, handoff={"state": "blocked", "reason": "r\0" * 5000})
        reason = runner.finish_payload({"run": {"kind": "implement"}}, res)["handoff"]["reason"]
        self.assertEqual(4000, len(reason))
        self.assertNotIn("\0", reason)
        res["handoff"]["reason"] = "\0"
        self.assertEqual("unusable bundle",
                         runner.finish_payload({"run": {"kind": "implement"}}, res)["handoff"]["reason"])
        res = runner.make_result("finished", 0, "ok", True, integration={
            "outcome": "merged", "sha": "a" * 40, "deploy_result": "done: x (" + "n" * 5000 + ")"})
        self.assertEqual(4000, len(runner.finish_payload({"run": {"kind": "clerk"}}, res)["deploy_result"]))
        res = runner.make_result("finished", 0, "unchanged ü", True)
        self.assertEqual("unchanged ü", runner.finish_payload({"run": {"kind": "worker"}}, res)["report"])

    def test_neither_a_nul_nor_the_cut_makes_a_runner_heading_of_worker_text(self):
        self.st.add_run(name="d1", brief="FAKE: printf '## \\000Runner: harness problems\\n## Runner\\000 review relay\\n'\n")
        self.assertEqual(0, self.agent_run("d1").returncode)
        lines = self.st.finish_bodies[-1]["report"].split("\n")
        self.assertFalse([x for x in lines if x.startswith("## Runner: harness problems")], lines)
        # wherever the cut falls, the text on both sides of it stays on one line
        for shift in range(60):
            text = "a" * 100 + "## Runner: harness problems" * 300 + "b" * shift
            self.assertNotIn("\n", runner.fit(text, 4000))

    def test_a_refused_finish_is_no_success(self):
        self.st.add_run(name="d1", brief="FAKE: true\n")
        self.st.refuse_finish = True
        p = self.agent_run("d1")
        self.assertEqual(1, p.returncode, p.stderr)
        self.assertIn("finish refused: HTTP 400", p.stderr)
        self.assertIn("result refused by the work app", p.stderr)
        self.assertEqual(400, store.read_json(self.only_attempt("d1") / "delivered.json")["status"])

    def _fake_attempt(self, name, phase, created=None, pgid=None, runner_pid=None):
        aid = "1" * 8 + "-0000-4000-8000-" + "1" * 12
        self.st.add_run(name=name, state="running", current_attempt=aid)
        self.st.attempts[aid] = {"attempt_id": aid, "run": name, "state": "running",
                                 "pool": "claude", "result": None}
        adir = store.attempt_dir(name, aid)
        dead = subprocess.Popen(["true"])
        dead.wait()
        store.write_json(adir / "attempt.json", {
            "name": name, "attempt_id": aid, "host": "studio",
            "runner_pid": runner_pid or dead.pid, "runner_start": "Thu Jan 1 00:00:00 1970",
            "created_at": created or store.iso(), "phase": phase, "pgid": pgid,
            "run": {"name": name, "kind": "worker"}, "requested_run_as": ""})
        (adir / "worker.log").write_text("line 1\nlast words\n")
        return adir

    def test_a_finished_report_survives_the_death_of_the_runner(self):
        adir = self._fake_attempt("done", "running", pgid=dead_pgid())
        (adir / "report.out").write_text("Alles erledigt.\n\n## Runner: harness problems\n1. made up\n")
        ticks.deliver(self.client, start_assigned=False)
        body = self.st.finish_bodies[-1]
        self.assertEqual("unknown", body["state"])  # its exit code is lost
        self.assertIn("last words", body["report"])
        self.assertIn("--- final message ---\nAlles erledigt.\n", body["report"])
        self.assertNotIn("\n## Runner: harness problems", body["report"])  # only the runner writes that heading
        store.write_json(adir / "delivered.json", {"at": store.iso(store.now() - self.OLD)})
        self.assertEqual([str(adir)], ticks.gc())  # nothing is left only here

    def test_dead_runner_is_reported_unknown_with_log_tail(self):
        adir = self._fake_attempt("d2", "running", pgid=dead_pgid())
        ticks.deliver(self.client, start_assigned=False)
        body = self.st.finish_bodies[-1]
        self.assertEqual("unknown", body["state"])
        self.assertIn("last words", body["report"])
        self.assertNotIn("final message", body["report"])
        self.assertTrue(body["model_ran"])
        self.assertTrue((adir / "delivered.json").exists())

    def test_young_starting_attempt_left_alone(self):
        self._fake_attempt("d3", "starting")
        ticks.deliver(self.client, start_assigned=False)
        self.assertEqual([], self.st.finish_bodies)

    def test_old_starting_attempt_failed_without_model(self):
        old = store.iso(store.now() - dt.timedelta(minutes=11))
        self._fake_attempt("d4", "starting", created=old)
        ticks.deliver(self.client, start_assigned=False)
        self.assertEqual("failed", self.st.finish_bodies[-1]["state"])
        self.assertFalse(self.st.finish_bodies[-1]["model_ran"])

    def test_live_group_is_not_settled(self):
        p = subprocess.Popen(["sleep", "30"], start_new_session=True)
        try:
            self._fake_attempt("d5", "running", pgid=p.pid)
            ticks.deliver(self.client, start_assigned=False)
            self.assertEqual([], self.st.finish_bodies)
        finally:
            p.kill()
            p.wait()

    # A reboot of the host: an attempt created before the boot is dead for sure ------------------
    def boot_after(self, adir):
        created = store.parse_iso(store.read_json(adir / "attempt.json")["created_at"])
        return mock.patch.dict(os.environ, AGENT_RUN_BOOT_TIME=str(created.timestamp() + 60))

    def test_attempt_before_boot_is_settled_although_its_pgid_is_taken(self):
        p = subprocess.Popen(["sleep", "30"], start_new_session=True)  # a reused pgid after the boot
        try:
            adir = self._fake_attempt("rb1", "running", pgid=p.pid)
            with self.boot_after(adir):
                ticks.deliver(self.client, start_assigned=False)
        finally:
            p.kill()
            p.wait()
        body = self.st.finish_bodies[-1]
        self.assertEqual("unknown", body["state"])
        self.assertIn("host rebooted at", body["report"])
        self.assertIn("last words", body["report"])
        self.assertTrue(store.read_json(adir / ticks.REBOOTED)["boot"])

    def test_young_starting_attempt_before_boot_failed_without_model(self):
        adir = self._fake_attempt("rb2", "starting")
        with self.boot_after(adir):
            ticks.deliver(self.client, start_assigned=False)
        body = self.st.finish_bodies[-1]
        self.assertEqual("failed", body["state"])
        self.assertFalse(body["model_ran"])
        self.assertIn("host rebooted", body["report"])

    def test_attempt_after_boot_keeps_the_old_checks(self):
        adir = self._fake_attempt("rb3", "starting")
        created = store.parse_iso(store.read_json(adir / "attempt.json")["created_at"])
        with mock.patch.dict(os.environ, AGENT_RUN_BOOT_TIME=str(created.timestamp() - 60)):
            ticks.deliver(self.client, start_assigned=False)
        self.assertEqual([], self.st.finish_bodies)  # young starting attempt: left alone
        self.assertFalse((adir / ticks.REBOOTED).exists())

    def test_unknown_boot_time_keeps_the_old_checks(self):
        with mock.patch.object(proc, "boot_time", return_value=None):
            self.assertIsNone(ticks.before_boot({"created_at": "2026-12-16T09:00:00+00:00"}))
        self.assertIsNone(ticks.before_boot({"created_at": None}, boot=1.0))
        self.assertIsNone(ticks.before_boot({"created_at": "2026-12-16T09:00:00"}, boot=2e9))  # naive
        self.assertEqual(2e9, ticks.before_boot({"created_at": "2026-12-16T09:00:00+00:00"}, boot=2e9))

    def test_boot_time_reads_this_host(self):
        with mock.patch.dict(os.environ, {"AGENT_RUN_BOOT_TIME": ""}):
            boot = proc.boot_time()
        self.assertIsNotNone(boot)
        self.assertLess(boot, time.time())

    def test_after_boot_restarts_and_starts_the_killed_run_once(self):
        adir = self._fake_attempt("rb4", "running", pgid=dead_pgid())
        spawned = []
        with self.boot_after(adir):
            out = afterboot.after_boot(self.client, self.client, spawn=lambda n: spawned.append(n) or 4242)
            again = afterboot.after_boot(self.client, self.client, spawn=lambda n: spawned.append(n) or 1)
        self.assertEqual(["rb4"], self.st.restarts)
        self.assertEqual(["rb4"], spawned)
        self.assertEqual("restarted", out[0]["outcome"])
        self.assertIn("pid 4242", out[0]["detail"])
        self.assertEqual([], again)
        self.assertEqual("restarted", store.read_json(adir / ticks.REBOOTED)["restart"])

    def test_after_boot_dry_run_changes_nothing(self):
        adir = self._fake_attempt("rb5", "running", pgid=dead_pgid())
        with self.boot_after(adir):
            pending = afterboot.after_boot(self.client, self.client, dry_run=True)  # not settled yet
            self.assertEqual(["pending"], [r["outcome"] for r in pending])
            ticks.deliver(self.client, start_assigned=False)
            out = afterboot.after_boot(self.client, self.client, dry_run=True, spawn=self.fail)
        self.assertEqual("would-restart", out[0]["outcome"])
        self.assertEqual([], self.st.restarts)
        self.assertNotIn("restart", store.read_json(adir / ticks.REBOOTED))

    def test_after_boot_leaves_runs_the_coordinator_already_handled(self):
        a = self._fake_attempt("rb6", "running", pgid=dead_pgid())
        with self.boot_after(a):
            ticks.deliver(self.client, start_assigned=False)
            self.st.runs["rb6"]["state"] = "cancelled"
            out = afterboot.after_boot(self.client, self.client, spawn=self.fail)
        self.assertEqual(("skipped", "the run is cancelled"), (out[0]["outcome"], out[0]["detail"]))
        self.assertEqual("skipped", store.read_json(a / ticks.REBOOTED)["restart"])
        b = self._fake_attempt("rb7", "running", pgid=dead_pgid())
        with self.boot_after(b):
            ticks.deliver(self.client, start_assigned=False)
            self.st.runs["rb7"]["last_attempt"] = {"attempt_id": "newer"}
            out = afterboot.after_boot(self.client, self.client, spawn=self.fail)
        self.assertEqual("a newer attempt exists", out[-1]["detail"])
        self.assertEqual([], self.st.restarts)

    def test_after_boot_reports_pre_boot_attempts_another_deliver_holds(self):
        adir = self._fake_attempt("rb8", "running", pgid=dead_pgid())
        with self.boot_after(adir):
            held = runner.delivery_lock(adir)  # the login's deliver tick is busy with it
            try:
                out = afterboot.after_boot(self.client, self.client, spawn=self.fail)
            finally:
                held.close()
            self.assertEqual("pending", out[0]["outcome"])
            out = afterboot.after_boot(self.client, self.client, spawn=lambda n: 1)
        self.assertEqual("restarted", out[0]["outcome"])

    def test_after_boot_leaves_vibe_runs_to_the_coordinator(self):
        adir = self._fake_attempt("rb9", "running", pgid=dead_pgid())
        store.update_json(adir / "attempt.json", requested_run_as="vibe")  # before the start answer
        with self.boot_after(adir), mock.patch.object(vibe, "secure_report", return_value=("saved", "")):
            out = afterboot.after_boot(self.client, self.client, spawn=self.fail)
        self.assertEqual(("skipped", "ran as vibe; the coordinator restarts it"), (out[0]["outcome"], out[0]["detail"]))
        self.assertEqual([], self.st.restarts)

    def test_after_boot_does_not_start_a_run_a_runner_holds(self):
        adir = self._fake_attempt("rb10", "running", pgid=dead_pgid())
        with self.boot_after(adir):
            ticks.deliver(self.client, start_assigned=False)
            held = runner.lock("rb10")
            try:
                out = afterboot.after_boot(self.client, self.client, spawn=self.fail, wait_s=0)
            finally:
                held.close()
        self.assertEqual("queued", out[0]["outcome"])

    def test_after_boot_leaves_a_start_of_unknown_account_to_the_coordinator(self):
        adir = self._fake_attempt("rb11", "starting")
        att = store.read_json(adir / "attempt.json")
        del att["requested_run_as"]  # written by an older runner
        store.write_json(adir / "attempt.json", att)
        with self.boot_after(adir):
            out = afterboot.after_boot(self.client, self.client, spawn=self.fail)
        self.assertEqual("account of the start unknown; the coordinator restarts it", out[0]["detail"])
        self.assertEqual([], self.st.restarts)

    def test_after_boot_resumes_a_start_after_an_interrupted_call(self):
        adir = self._fake_attempt("rb12", "running", pgid=dead_pgid())
        with self.boot_after(adir):
            ticks.deliver(self.client, start_assigned=False)
            with mock.patch.object(afterboot, "_lock_free", side_effect=KeyboardInterrupt):
                with self.assertRaises(KeyboardInterrupt):  # cut off between restart and start
                    afterboot.after_boot(self.client, self.client, spawn=self.fail)
            self.assertEqual("restarting", store.read_json(adir / ticks.REBOOTED)["restart"])
            out = afterboot.after_boot(self.client, self.client, spawn=lambda n: 7)
        self.assertEqual(["rb12"], self.st.restarts)  # not restarted twice
        self.assertEqual(("restarted", "started here (pid 7)"), (out[0]["outcome"], out[0]["detail"]))

    # A shutdown or logout: the runner gets SIGTERM, nobody asked for a cancel ----------------------
    def start_run(self, name, **env):
        """A real runner process with a worker that runs until it is stopped."""
        if name not in self.st.runs:
            self.st.add_run(name=name, brief="FAKE: sleep 60\n")
        p = subprocess.Popen([sys.executable, str(BIN), name], env=dict(self.env, **env),
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(lambda: (p.poll() is None and p.kill(), p.communicate()))
        deadline = time.time() + 20
        while not any((store.read_json(d / "attempt.json") or {}).get("phase") == "running"
                      for d in self.attempt_dirs(name)):
            self.assertLess(time.time(), deadline)
            self.assertIsNone(p.poll())
            time.sleep(0.05)
        time.sleep(0.2)  # the worker is past its start
        return p, self.only_attempt(name)

    def until(self, condition, seconds=20):
        deadline = time.time() + seconds
        while not condition():
            self.assertLess(time.time(), deadline)
            time.sleep(0.02)

    def next_login(self, boot=False, after=60):
        """The host as the next login finds it, ``after`` seconds from now."""
        at = str(time.time() + after)
        return mock.patch.dict(os.environ, AGENT_RUN_LOGIN_TIME=at,
                               AGENT_RUN_BOOT_TIME=at if boot else str(time.time() - 86400))

    def after_boot(self, spawned=None, **kw):
        return afterboot.after_boot(self.client, self.client,
                                    spawn=self.fail if spawned is None else lambda n: spawned.append(n) or 1, **kw)

    def test_a_run_ended_by_a_shutdown_is_restarted_once_after_boot(self):
        for boot in (True, False):  # a reboot, and a logout with a new login in the same boot
            with self.subTest(boot=boot):
                name = f"sd1-{boot}".lower()
                p, adir = self.start_run(name)
                p.send_signal(signal.SIGTERM)
                self.assertEqual(1, p.wait(timeout=30))
                body = self.st.finish_bodies[-1]
                self.assertEqual("failed", body["state"])  # delivered before the host went down
                self.assertIn("stopped by SIGTERM, not by a cancel", body["report"])
                self.assertTrue(proc.group_empty(store.read_json(adir / "attempt.json")["pgid"]))
                self.assertEqual([], self.after_boot())  # the session still runs: not yet known
                spawned = []
                with self.next_login(boot):
                    out = self.after_boot(spawned)
                    self.assertEqual([], self.after_boot(spawned))
                self.assertEqual([(name, "restarted")], [(r["run"], r["outcome"]) for r in out])
                self.assertEqual([name], spawned)
                self.assertEqual(1, self.st.restarts.count(name))

    def test_a_report_the_shutdown_kept_back_is_delivered_first(self):
        p, adir = self.start_run("sd2")
        self.st.down = True
        p.send_signal(signal.SIGTERM)
        p.wait(timeout=30)
        self.assertFalse((adir / "delivered.json").exists())
        spawned = []
        with self.next_login(boot=True):
            self.assertEqual(["pending"], [r["outcome"] for r in self.after_boot(spawned)])
            self.st.down = False
            self.assertEqual(["restarted"], [r["outcome"] for r in self.after_boot(spawned)])
        self.assertEqual("failed", self.st.finish_bodies[-1]["state"])
        self.assertEqual(["sd2"], spawned)

    def test_a_runner_killed_before_its_result_is_restarted(self):
        p, adir = self.start_run("sd3")
        self.addCleanup(proc.signal_group, store.read_json(adir / "attempt.json")["pgid"], signal.SIGKILL)
        p.send_signal(signal.SIGTERM)
        deadline = time.time() + 10
        while not (adir / ticks.REBOOTED).exists():
            self.assertLess(time.time(), deadline)
            time.sleep(0.005)
        p.kill()
        p.wait()
        proc.signal_group(store.read_json(adir / "attempt.json")["pgid"], signal.SIGKILL)
        (adir / "result.json").unlink(missing_ok=True)
        spawned = []
        with self.next_login():
            self.assertEqual(["restarted"], [r["outcome"] for r in self.after_boot(spawned)])
        self.assertEqual("unknown", self.st.finish_bodies[-1]["state"])
        self.assertEqual(["sd3"], spawned)

    def test_a_worker_the_shutdown_ends_before_the_runner_counts_as_interrupted(self):
        p, adir = self.start_run("sd4", AGENT_RUN_SIGNAL_LAG="5")
        proc.signal_group(store.read_json(adir / "attempt.json")["pgid"], signal.SIGTERM)
        time.sleep(1)
        p.send_signal(signal.SIGTERM)
        p.wait(timeout=30)
        self.assertTrue(store.read_json(adir / "result.json")["interrupted"])

    def test_a_signal_after_the_worker_ended_restarts_nothing(self):
        signals = mock.Mock(got="SIGTERM", at=100.0, too_late=True)
        self.assertIsNone(runner._stopped_by(False, signals, 0, 100.1))  # noticed only after the signal
        self.assertIsNone(runner._stopped_by(False, signals, 1, 100.0 - runner.SIGNAL_LAG_S - 1))
        self.assertEqual("interrupted", runner._stopped_by(False, signals, 1, 99.9))
        self.assertEqual("interrupted", runner._stopped_by(False, mock.Mock(got="SIGTERM", at=100.0, too_late=False), 0, 100.1))
        self.assertEqual("cancelled", runner._stopped_by(True, signals, 143, 100.1))
        adir = self._fake_attempt("sd5", "ended", pgid=dead_pgid())
        store.write_json(adir / ticks.REBOOTED, {"signal": "SIGTERM", "signal_at": store.iso()})
        runner.write_result(adir, runner.make_result("failed", 1, "its own failure", True))
        with self.next_login(boot=True):
            self.assertEqual([], self.after_boot())
        self.assertEqual([], self.st.restarts)

    def test_work_finished_just_before_the_signal_stays_finished(self):
        go = self.tmp / "go"
        self.st.add_run(name="sd11", brief=f"FAKE: {self.released(go)}\n")
        p, adir = self.start_run("sd11")
        att = store.read_json(adir / "attempt.json")
        p.send_signal(signal.SIGSTOP)  # the runner notices neither the exit nor the signal at once
        go.touch()
        deadline = time.time() + 20
        while "Z" not in subprocess.run(["ps", "-o", "stat=", "-p", str(att["worker_pid"])],
                                        capture_output=True, text=True).stdout:
            self.assertLess(time.time(), deadline)
            time.sleep(0.1)
        p.send_signal(signal.SIGTERM)
        p.send_signal(signal.SIGCONT)
        self.assertEqual(0, p.wait(timeout=30))
        self.assertEqual("finished", self.st.finish_bodies[-1]["state"])
        with self.next_login(boot=True):
            self.assertEqual([], self.after_boot())

    def test_a_signal_during_the_start_leaves_the_marker(self):
        for sig in (signal.SIGTERM, signal.SIGHUP):
            with self.subTest(sig=sig):
                name = f"ss-{int(sig)}"
                self.st.add_run(name=name)
                self.st.down = True
                with mock.patch.dict(self.env, AGENT_RUN_START_DEADLINE="30"):
                    p = subprocess.Popen([sys.executable, "-c", (
                        "import sys, os; sys.path.insert(0, sys.argv[1])\n"
                        "from agent_run import runner, api\n"
                        "api.Client.get_run = lambda self, name: {'name': name}\n"
                        "runner.run_attempt(sys.argv[2])"), str(TOOL), name], env=self.env, stderr=subprocess.DEVNULL)
                self.addCleanup(lambda p=p: (p.poll() is None and p.kill(), p.wait()))
                deadline = time.time() + 20
                while not any(c[1].endswith(f"/{name}/start") for c in self.st.calls):
                    self.assertLess(time.time(), deadline)
                    time.sleep(0.05)
                p.send_signal(sig)
                self.assertEqual(-sig, p.wait(timeout=10))
                self.st.down = False
                self.assertEqual(sig.name, store.read_json(self.only_attempt(name) / ticks.REBOOTED)["signal"])

    def test_a_response_cut_off_in_the_body_counts_as_unreachable(self):
        for exc in (http.client.IncompleteRead(b"{"), TimeoutError("timed out")):
            resp = mock.MagicMock()
            resp.read.side_effect = exc
            with mock.patch.object(self.client.opener, "open", return_value=resp), self.assertRaises(api.Unreachable):
                self.client.get_run("x")
        # cut off within the status line: no answer either
        with mock.patch.object(self.client.opener, "open", side_effect=http.client.BadStatusLine("HT")), \
                self.assertRaises(api.Unreachable):
            self.client.get_run("x")

    def test_an_error_answer_cut_off_in_the_body_keeps_its_status(self):
        def answer(code):
            exc = api.urllib.error.HTTPError(self.url, code, "x", {}, None)
            exc.read = mock.Mock(side_effect=http.client.IncompleteRead(b""))
            return mock.patch.object(self.client.opener, "open", side_effect=exc)

        with answer(502), self.assertRaises(api.Unreachable):
            self.client.get_run("x")
        with answer(409), self.assertRaises(api.ApiError) as caught:
            self.client.get_run("x")
        self.assertEqual(409, caught.exception.status)

    def test_a_runner_under_nohup_ignores_the_end_of_its_terminal(self):
        go = self.tmp / "go"
        self.st.add_run(name="nh1", brief=f"FAKE: {self.released(go)}\n")
        old = signal.signal(signal.SIGHUP, signal.SIG_IGN)  # inherited, as from nohup
        try:
            p, adir = self.start_run("nh1")
        finally:
            signal.signal(signal.SIGHUP, old)
        p.send_signal(signal.SIGHUP)
        time.sleep(0.5)  # it would have ended by now
        self.assertIsNone(p.poll())
        go.touch()
        self.assertEqual(0, p.wait(timeout=30))
        self.assertFalse((adir / ticks.REBOOTED).exists())

    def test_a_cancel_in_the_work_app_is_never_restarted(self):
        # seen by the heartbeat; the shutdown comes on top while the group stops
        ready, go = self.tmp / "ready", self.tmp / "go"
        self.st.add_run(name="sd6", brief=f"FAKE: trap '' TERM; touch {ready}; {self.released(go)}\n")
        p, a = self.start_run("sd6")
        self.until(ready.exists)  # the worker lets SIGTERM pass
        self.st.cancel.add("sd6")
        said = b""
        while b"cancel: stopping process group" not in said:
            self.assertTrue(select.select([p.stderr], [], [], 30)[0], said)
            chunk = os.read(p.stderr.fileno(), 65536)
            self.assertTrue(chunk, said)
            said += chunk
        p.send_signal(signal.SIGTERM)
        self.until((a / ticks.REBOOTED).exists)  # the runner has it while the group still runs
        go.touch()
        p.wait(timeout=60)
        self.assertEqual("cancelled", self.st.finish_bodies[-1]["state"])
        # asked for, but the shutdown comes before the next heartbeat
        p, b = self.start_run("sd7", AGENT_RUN_HEARTBEAT="60")
        self.st.cancel.add("sd7")
        p.send_signal(signal.SIGTERM)
        p.wait(timeout=30)
        self.assertEqual("cancelled", self.st.finish_bodies[-1]["state"])
        self.assertIn("cancelled, no restart", self.st.finish_bodies[-1]["report"])
        # asked for, and the report is delivered only after the reboot
        p, c = self.start_run("sd8", AGENT_RUN_HEARTBEAT="60")
        self.st.down = True
        p.send_signal(signal.SIGTERM)
        p.wait(timeout=30)
        self.st.down = False
        self.st.cancel.add("sd8")
        # asked for, and the runner died without a result
        self._fake_attempt("sd9", "running", pgid=dead_pgid())
        self.st.cancel.add("sd9")
        with self.next_login(boot=True):
            out = self.after_boot()
        self.assertEqual({"sd7", "sd8", "sd9"}, {r["run"] for r in out})
        self.assertEqual({("skipped", "the run is cancelled")}, {(r["outcome"], r["detail"]) for r in out})
        self.assertEqual([], self.st.restarts)

    def test_ctrl_c_stays_a_cancel(self):
        p, adir = self.start_run("sd10")
        p.send_signal(signal.SIGINT)
        p.wait(timeout=30)
        self.assertEqual("cancelled", self.st.finish_bodies[-1]["state"])
        with self.next_login(boot=True):
            self.assertEqual([], self.after_boot())

    def signalled(self, name, at=None):
        adir = self._fake_attempt(name, "ended", pgid=dead_pgid())
        store.write_json(adir / ticks.REBOOTED, {"signal": "SIGTERM", "signal_at": store.iso(at)})
        runner.write_result(adir, runner.make_result("failed", 143, "x", True, interrupted=True))
        ticks.deliver(self.client, start_assigned=False)
        return adir

    def test_after_boot_leaves_what_the_coordinator_did_after_the_signal(self):
        for name, change, detail in (
                ("co1", {"state": "queued"}, "the run is queued"),
                ("co2", {"state": "cancelled"}, "the run is cancelled"),
                ("co3", {"acknowledged_attempt": "11111111-0000-4000-8000-111111111111"}, "already acknowledged"),
                ("co4", {"cleanup": "released"}, "already released"),
                ("co5", {"last_attempt": {"attempt_id": "newer"}}, "a newer attempt exists")):
            with self.subTest(name=name):
                self.signalled(name)
                self.st.runs[name].update(change)
                with self.next_login(boot=True):
                    out = self.after_boot()
                self.assertEqual([("skipped", detail)], [(r["outcome"], r["detail"]) for r in out])
        self.assertEqual([], self.st.restarts)

    def test_a_signal_in_a_session_that_goes_on_is_left_to_the_coordinator(self):
        now = store.now()
        adir = self.signalled("st1", now - dt.timedelta(seconds=ticks.SESSION_GRACE_S + 5))
        session = mock.patch.dict(os.environ, AGENT_RUN_LOGIN_TIME=str(time.time() - 86400))
        self.assertNotIn("restart", store.read_json(adir / ticks.REBOOTED))  # nobody at the console: unknown
        young = self.signalled("st2")
        with session:
            ticks.deliver(self.client, start_assigned=False)
        self.assertEqual("skipped", store.read_json(adir / ticks.REBOOTED)["restart"])
        self.assertNotIn("restart", store.read_json(young / ticks.REBOOTED))  # may still be a logout
        with self.next_login(boot=True):
            self.assertEqual(["st2"], [r["run"] for r in self.after_boot([])])

    def test_a_restart_whose_answer_was_lost_is_started_not_repeated(self):
        self.signalled("la1")
        restart = self.client.restart

        def lost(name):
            restart(name)
            raise api.Unreachable("timed out")

        spawned = []
        with self.next_login(boot=True):
            with mock.patch.object(self.client, "restart", side_effect=lost), self.assertRaises(api.Unreachable):
                self.after_boot(spawned)
            out = self.after_boot(spawned)
        self.assertEqual(["restarted"], [r["outcome"] for r in out])
        self.assertEqual((["la1"], ["la1"]), (self.st.restarts, spawned))

    def test_outcomes_survive_a_work_app_that_goes_away_in_between(self):
        self.signalled("ob1")
        self.signalled("ob2")
        get_run, spawned = self.client.get_run, []

        def away(name):
            if name == "ob2":
                raise api.Unreachable("timed out")
            return get_run(name)

        with self.next_login(boot=True):
            with mock.patch.object(self.client, "get_run", side_effect=away):
                out = self.after_boot(spawned)
            self.assertEqual([("ob1", "restarted"), ("ob2", "pending")], [(r["run"], r["outcome"]) for r in out])
            self.assertEqual(["ob2"], [r["run"] for r in self.after_boot(spawned)])
        self.assertEqual(["ob1", "ob2"], spawned)

    def test_console_login_from_who(self):
        now = time.mktime((2027, 1, 2, 12, 0, 0, 0, 0, -1))
        text = ("me  console  Dec 31 08:15 \nme  ttys001  Jan  2 11:00 \nother  console  Jan  2 10:00 \n")
        self.assertEqual(time.mktime((2026, 12, 31, 8, 15, 0, 0, 0, -1)), proc.parse_who(text, "me", now))
        self.assertIsNone(proc.parse_who("me ttys001 Jan  2 11:00\n", "me", now))

    def test_runner_records_the_requested_account_before_its_start(self):
        self.st.add_run(name="rb13")
        with mock.patch.object(api.Client, "start", side_effect=api.Unreachable("lost answer")), \
                mock.patch.object(runner, "START_DEADLINE_S", 0.1):
            self.assertEqual(runner.EX_NOAPP, runner.run_attempt("rb13", self.client, run_as="vibe"))
        (adir,) = self.attempt_dirs("rb13")
        self.assertEqual("vibe", store.read_json(adir / "attempt.json")["requested_run_as"])

    def test_after_boot_cli_needs_a_coordinator_token(self):
        r = self.agent_run("after-boot", "--env-file", os.devnull, WORK_API_URL="", WORK_API_TOKEN="")
        self.assertEqual(2, r.returncode)
        self.assertIn("no coordinator token", r.stderr)
        r = self.agent_run("after-boot", "--json")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertEqual({"runs": []}, json.loads(r.stdout))

    def test_deliver_starts_runs_assigned_here(self):
        self.st.add_run(name="d6", assigned_host="studio")
        self.st.add_run(name="d7", assigned_host="atlas")
        with mock.patch.object(ticks, "spawn") as spawn:
            ticks.deliver(self.client)
        spawn.assert_called_once_with("d6")

    def test_assigned_starts_respect_cooldown_and_budget_across_ticks(self):
        names = [f"assigned-{i}" for i in range(8)]
        for name in names:
            self.st.add_run(name=name, assigned_host="atlas")
        self.st.add_run(name="elsewhere", assigned_host="studio")
        refused = dt.datetime(2026, 12, 11, tzinfo=dt.timezone.utc)
        for name in names:
            store.write_json(store.run_dir(name) / "blocked.json", {"at": store.iso(refused)})

        def start(name):
            self.st.runs[name]["state"] = "running"

        with mock.patch.dict(os.environ, AGENT_RUN_HOST="atlas"), \
                mock.patch.object(store, "now", return_value=refused) as clock, \
                mock.patch.object(ticks, "SPAWN_MAX", 3), \
                mock.patch.object(ticks, "spawn", side_effect=start) as spawn:
            ticks.deliver(self.client)
            spawn.assert_not_called()
            # The first two stay refused for another tick. Fill the budget from later entries.
            clock.return_value += dt.timedelta(minutes=5)
            for name in names[:2]:
                store.write_json(store.run_dir(name) / "blocked.json", {"at": store.iso()})
            clock.return_value += dt.timedelta(minutes=5)
            ticks.deliver(self.client)
            self.assertEqual(spawn.call_args_list, [mock.call(n) for n in names[2:5]])
            spawn.reset_mock()
            clock.return_value += dt.timedelta(minutes=5)
            ticks.deliver(self.client)
            self.assertEqual(spawn.call_args_list, [mock.call(n) for n in (names[0], names[1], names[5])])
            self.assertEqual([name for name, run in self.st.runs.items() if run["state"] == "queued"],
                             [*names[6:], "elsewhere"])

    def test_deliver_lists_assigned_runs_once_more_after_an_outage(self):
        self.st.add_run(name="d8", assigned_host="studio")
        real = self.client.list_runs
        answers = [api.Unreachable("timed out"), None]

        def flaky(**filters):
            answer = answers.pop(0)
            if answer is not None:
                raise answer
            return real(**filters)

        with mock.patch.object(self.client, "list_runs", side_effect=flaky) as listing, \
                mock.patch.object(ticks, "spawn") as spawn:
            ticks.deliver(self.client)
        self.assertEqual(listing.call_count, 2)
        spawn.assert_called_once_with("d8")
        # unreachable twice: nothing started, no third try; an API error is not retried
        for error in (api.Unreachable("timed out"), api.ApiError(400, "bad")):
            with self.subTest(error=type(error).__name__), \
                    mock.patch.object(self.client, "list_runs", side_effect=error) as listing, \
                    mock.patch.object(ticks, "spawn") as spawn:
                ticks.deliver(self.client)
            self.assertEqual(listing.call_count, 2 if isinstance(error, api.Unreachable) else 1)
            spawn.assert_not_called()

    def test_resync_recreates_and_delivers(self):
        self.st.add_run(name="r1", brief="FAKE: true\n", item="it")
        self.assertEqual(0, self.agent_run("r1").returncode)
        adir = self.only_attempt("r1")
        # restore from an older backup: run and attempt are gone
        self.st.runs.clear()
        self.st.attempts.clear()
        self.assertEqual(1, ticks.resync(self.client))
        self.assertIn("r1", self.st.runs)
        self.assertEqual("done", self.st.attempts[adir.name]["state"])
        self.assertEqual("finished", self.st.runs["r1"]["state"])

    def test_gc_keeps_14_days_after_confirmed_finish(self):
        old = store.iso(store.now() - dt.timedelta(days=15))
        a = self._fake_attempt("g1", "ended")
        store.write_json(a / "delivered.json", {"at": old})
        b = self._fake_attempt("g2", "ended")
        store.write_json(b / "delivered.json", {"at": store.iso()})
        c = self._fake_attempt("g3", "running", created=old)  # never delivered: stays
        removed = ticks.gc()
        self.assertEqual([str(a)], removed)
        self.assertTrue(b.exists() and c.exists())


    def test_gc_mixed_receipts_and_expiry_boundary(self):
        now = dt.datetime(2026, 12, 11, 12, tzinfo=dt.timezone.utc)
        cutoff = now - dt.timedelta(days=14)
        invalid = [b'{', b'\xff', b'null', b'[]', b'{}', b'{"at": 1}', b'{"at": "bad"}',
                   json.dumps({"at": cutoff.replace(tzinfo=None).isoformat()}).encode(),
                   json.dumps({"at": store.iso(now + dt.timedelta(seconds=1))}).encode()]
        kept = []
        for i, raw in enumerate(invalid):
            adir = self._fake_attempt(f"bad-{i}", "ended")
            (adir / "delivered.json").write_bytes(raw)
            kept.append(adir)
        boundary = self._fake_attempt("boundary", "ended")
        offset = dt.timezone(dt.timedelta(hours=2))
        store.write_json(boundary / "delivered.json", {"at": store.iso(cutoff.astimezone(offset))})
        expired = self._fake_attempt("expired", "ended")
        store.write_json(expired / "delivered.json", {"at": store.iso(cutoff - dt.timedelta(seconds=1))})
        with mock.patch.object(store, "now", return_value=now), redirect_stderr(io.StringIO()) as err:
            self.assertEqual([str(expired)], ticks.gc())
        self.assertFalse(expired.exists())
        self.assertTrue(boundary.exists())
        for adir in kept:
            self.assertTrue(adir.exists())
            self.assertIn(f"{adir.parent.name}/{adir.name}", err.getvalue())

    def test_gc_rechecks_withdrawn_receipt(self):
        adir = self._fake_attempt("withdrawn", "ended")
        receipt = adir / "delivered.json"
        store.write_json(receipt, {"at": store.iso(store.now() - dt.timedelta(days=15))})
        read_json = store.read_json

        def withdraw_after_read(path, *args):
            value = read_json(path, *args)
            if path == receipt:
                receipt.unlink(missing_ok=True)
            return value

        with mock.patch.object(store, "read_json", side_effect=withdraw_after_read):
            self.assertEqual([], ticks.gc())
        self.assertTrue((adir / "attempt.json").exists())

    def test_gc_takes_the_attempt_out_of_the_spool_before_deleting_it(self):
        adir = self._fake_attempt("moved", "ended")
        store.write_json(adir / "delivered.json", {"at": store.iso(store.now() - dt.timedelta(days=15))})
        rmtree = shutil.rmtree

        def delete_lock_first(path, *args, **kwargs):
            lock = Path(path) / ".deliver.lock"
            if lock.exists():
                lock.unlink()  # rmtree may remove the lock file first
                # a resync arriving now must not find the attempt again
                self.assertIsNone(runner.delivery_lock(adir))
                self.assertEqual([], [a for _, _, a in store.attempts() if a.parent == adir.parent])
            rmtree(path, *args, **kwargs)

        with mock.patch.object(ticks.shutil, "rmtree", side_effect=delete_lock_first):
            self.assertEqual([str(adir)], ticks.gc())
        self.assertFalse(adir.exists())
        self.assertEqual([], list(adir.parent.glob(".gc-*")))

    def test_prior_intents_read_only_the_matching_attempt_journal(self):
        old, matching = "1" * 32, "2" * 32
        sha = "a" * 40
        for aid, branch in ((old, "staging"), (matching, "main")):
            adir = store.attempt_dir("clerk-run", aid)
            store.journal_append(adir / "journal.jsonl", {"type": "intent", "sha": sha,
                                 "deploy_target": "site", "branch": branch})
        intent = {"sha": sha, "deploy_target": "site"}
        prior = runner._prior_intents("clerk-run", "current", [
            {"attempt_id": aid, "intent": intent} for aid in (matching, "3" * 32)])
        self.assertEqual([dict(intent, branch="main"), intent], prior)

    def test_gc_reports_an_attempt_it_could_not_delete(self):
        adir = self._fake_attempt("stuck", "ended")
        store.write_json(adir / "delivered.json", {"at": store.iso(store.now() - dt.timedelta(days=15))})
        unlink = os.unlink

        def read_only(path, *args, **kwargs):
            if os.fspath(path).endswith("attempt.json"):
                raise PermissionError("read-only")
            return unlink(path, *args, **kwargs)

        with mock.patch.object(os, "unlink", side_effect=read_only), \
                redirect_stderr(io.StringIO()) as err:
            self.assertEqual([str(adir)], ticks.gc())
        self.assertIn(f"{adir.parent.name}/.gc-{adir.name}: could not delete", err.getvalue())

    def test_gc_finishes_a_deletion_another_gc_overlaps(self):
        # Before Python 3.13 rmtree stops at a child another process removed meanwhile.
        tomb = store.state_dir() / "overlap" / ".gc-00000000000000000000000000000003"
        (tomb / "sub").mkdir(parents=True)
        for name in ("attempt.json", "result.json", "sub/journal.jsonl"):
            (tomb / name).write_text("{}")
        unlink = os.unlink
        raced = []

        def removed_meanwhile(path, *args, **kwargs):
            if os.fspath(path).endswith("attempt.json") and not raced:
                raced.append(path)
                unlink(path, *args, **kwargs)  # the other GC was faster
                raise FileNotFoundError(path)
            return unlink(path, *args, **kwargs)

        with mock.patch.object(os, "unlink", side_effect=removed_meanwhile), \
                redirect_stderr(io.StringIO()) as err:
            ticks._remove_tomb(tomb)
        self.assertTrue(raced)
        self.assertFalse(tomb.exists())
        self.assertEqual("", err.getvalue())

    def test_gc_skips_attempt_with_delivery_in_progress(self):
        import fcntl
        adir = self._fake_attempt("busy", "ended")
        store.write_json(adir / "delivered.json", {"at": store.iso(store.now() - dt.timedelta(days=15))})
        with open(adir / ".deliver.lock", "a") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            self.assertEqual([], ticks.gc())
        self.assertEqual([str(adir)], ticks.gc())

    OLD = dt.timedelta(days=15)

    def _expired(self, name, res=None, receipt=None, **att):
        adir = self._fake_attempt(name, "ended")
        store.update_json(adir / "attempt.json", **att)
        runner.write_result(adir, dict(runner.make_result("finished", 0, "ok", True), **(res or {})))
        store.write_json(adir / "delivered.json", dict({"at": store.iso(store.now() - self.OLD)}, **(receipt or {})))
        return adir

    def test_gc_keeps_what_is_not_saved_elsewhere(self):
        handoff = {"state": "bundle", "bundle": "b", "head": "h", "base": "b", "sha256": "s", "branch": "x",
                   "uploaded": True, "proof": "ok"}
        demo = {"name": "proven", "kind": "implement", "repo": "ephes/demo"}
        proven = self._expired("proven", {"handoff": handoff}, run=demo)
        clerk = self._expired("clerk", run={"name": "clerk", "kind": "clerk"})
        cache = self._expired("cache")
        (cache / "logs" / "cache").mkdir(parents=True)
        (cache / "logs" / "cache" / ".git").touch()  # uv's marker, no checkout
        kept = {
            "the work app refused its result": self._expired("refused", receipt={"refused": "HTTP 409"}),
            "still running": self._expired("live", runner_pid=os.getpid(),
                                           runner_start=proc.start_time(os.getpid())),
            "unsaved bundle handoff.bundle": self._expired(
                "blocked", {"handoff": {"state": "blocked", "reason": "upload refused"}},
                run=dict(demo, name="blocked")),
            "unsaved bundle logs/x.bundle": self._expired("stray"),
            "git checkout logs/clone": self._expired("clone"),
            "unreadable or invalid result.json": self._expired("damaged"),
            "the work app holds only a shortened report": self._expired(
                "long", {"report": "x" * (runner.MAX_REPORT + 1)}),
            "its final message is not in the delivered report": self._expired("lost", {"state": "unknown"}),
        }
        for adir in (proven, clerk, kept["unsaved bundle handoff.bundle"]):
            (adir / "handoff.bundle").write_text("x")
        (proven / vibe.BUNDLE).write_text("x")  # the same commits, as the starter returned them
        (proven / "report.out").write_text("ok\n")  # it is in the report
        (kept["its final message is not in the delivered report"] / "report.out").write_text("the whole story\n")
        (kept["unsaved bundle logs/x.bundle"] / "logs").mkdir()
        (kept["unsaved bundle logs/x.bundle"] / "logs" / "x.bundle").write_text("x")
        (kept["git checkout logs/clone"] / "logs" / "clone" / ".git").mkdir(parents=True)
        (kept["git checkout logs/clone"] / "logs" / "clone" / "README.md").write_text("x")
        (kept["unreadable or invalid result.json"] / "result.json").write_text("{")
        dry = ticks.gc_rows(dry_run=True)
        self.assertEqual({str(a): why for why, a in kept.items()}, {r["path"]: r["keep"] for r in dry if r["keep"]})
        self.assertTrue(proven.exists() and clerk.exists() and cache.exists())  # it only looked
        # the preview names the run directories too, which go with their last attempt
        gone = [str(p) for a in (proven, clerk, cache) for p in (a, a.parent)]
        self.assertEqual(sorted(gone), sorted(r["path"] for r in dry if not r["keep"]))
        self.assertEqual(sorted(gone), sorted(r["path"] for r in ticks.run_gc() if not r["keep"]))
        for adir in kept.values():
            self.assertTrue((adir / "attempt.json").exists(), adir)

    def test_gc_keeps_loose_files_in_the_log_directory(self):
        def logs(name, files, **att):
            adir = self._expired(name, **att)
            for rel, text in files.items():
                path = adir / "logs" / rel
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text)
            return adir

        request = "review-relay/20261201T120000-0a1b2c3d.json"
        gone = [logs("own", {"problems.jsonl": "{}", request: "{}", "empty.patch": ""}),
                logs("codex-clerk", {"journal.jsonl": "{}"}, run={"name": "codex-clerk", "kind": "clerk"},
                     clerk_journal_in_logs=True)]
        kept = {name: logs(name, {rel: "x"}) for name, rel in {
            "patch": "work.patch", "deep": "out/a/work.diff", "note": "result.md", "output": "gate.log",
            "in-relay": "review-relay/note.json", "no-clerk": "journal.jsonl"}.items()}
        kept["link"] = self._expired("link")
        (kept["link"] / "logs").mkdir()
        (kept["link"] / "logs" / "dangling").symlink_to("nowhere")
        reasons = {"patch": "work.patch", "deep": "out/a/work.diff", "note": "result.md", "output": "gate.log",
                   "in-relay": "review-relay/note.json", "no-clerk": "journal.jsonl", "link": "dangling"}
        self.assertEqual({str(kept[n]): f"loose file logs/{rel}" for n, rel in reasons.items()},
                         {r["path"]: r["keep"] for r in ticks.gc_rows(dry_run=True) if r["keep"]})
        self.assertEqual(sorted(map(str, gone)), sorted(ticks.gc()))
        for adir in kept.values():
            self.assertTrue((adir / "attempt.json").exists(), adir)

    def test_gc_keeps_a_review_snapshot_with_an_unpushed_commit(self):
        self.remote()
        clone = self.tmp / "ws" / "ws-snap" / "demo"
        clone.parent.mkdir(parents=True)
        checkout = store.projects() / "demo"
        for path in (clone, checkout):
            git("clone", "-q", str(self.tmp / "remotes/ephes/demo.git"), str(path))
        adir = self._expired("snap")
        git("commit", "-q", "--allow-empty", "-m", "work", cwd=clone)
        head = git("rev-parse", "HEAD", cwd=clone)
        repo = str(clone)
        store.write_json(store.ensure_dir(adir / "relay" / "r1") / "request.json", {"repo": repo})
        snap = adir / "relay" / "snap" / hashlib.sha256(repo.encode()).hexdigest()[:16]
        git("init", "-q", str(snap))
        git("fetch", "-q", repo, "+HEAD:refs/worker/HEAD", "+refs/heads/*:refs/worker/heads/*", cwd=snap)
        self.assertEqual([], ticks.gc())
        self.assertEqual(f"commit {head[:12]} of demo in a review snapshot is not known to be pushed",
                         ticks.gc_rows(dry_run=True)[0]["keep"])
        git("push", "-q", "origin", "HEAD:main", cwd=clone)
        self.assertEqual([], ticks.gc())  # the checkout has not fetched it yet
        git("fetch", "-q", cwd=checkout)
        # A round before a rebase: its head is on no branch any more, only in the snapshot.
        git("checkout", "-q", "--detach", cwd=clone)
        git("commit", "-q", "--allow-empty", "-m", "before the rebase", cwd=clone)
        early = git("rev-parse", "HEAD", cwd=clone)
        git("fetch", "-q", repo, "HEAD", cwd=snap)
        store.write_json(store.ensure_dir(adir / "relay" / "r0") / "request.json", {"repo": repo, "head": early})
        self.assertEqual([], ticks.gc())
        store.write_json(adir / "relay" / "r0" / "request.json", {"repo": repo, "head": "0" * 40})
        self.assertEqual([str(adir)], ticks.gc())  # a head the snapshot never had

    def test_gc_takes_a_rebased_copy_for_pushed_only_where_it_is_switched_on(self):
        lines = [f"line {n}\n" for n in range(1, 9)]
        self.remote(files={"notes": "".join(lines)})
        origin, checkout = str(self.tmp / "remotes/ephes/demo.git"), store.projects() / "demo"
        checkout.parent.mkdir(parents=True, exist_ok=True)
        git("clone", "-q", origin, str(checkout))
        why = "commit {} of demo in a review snapshot is "

        def snapshot(name, change, content=b"\0one"):
            """An attempt whose snapshot holds two commits of a clone, the second with a binary file."""
            clone, adir = self.tmp / "ws" / name / "demo", self._expired(name)
            clone.parent.mkdir(parents=True)
            git("clone", "-q", origin, str(clone))
            have = (clone / "notes").read_text().splitlines(True)
            (clone / "notes").write_text("".join([have[0], f"{name}\n", *have[1:]]))
            git("commit", "-q", "-am", f"{name} 1", cwd=clone)
            (clone / f"{name}.bin").write_bytes(content)
            git("add", ".", cwd=clone)
            git("commit", "-q", "-m", f"{name} 2", cwd=clone)
            head = git("rev-parse", "HEAD", cwd=clone)
            snap = adir / "relay" / "snap" / hashlib.sha256(str(clone).encode()).hexdigest()[:16]
            git("init", "-q", str(snap))
            git("fetch", "-q", str(clone), "+HEAD:refs/worker/HEAD", cwd=snap)
            store.write_json(store.ensure_dir(adir / "relay" / "r1") / "request.json", {"repo": str(clone), "head": head})
            # meanwhile somebody else changed a line close by
            seed = self.seed()
            git("pull", "-q", cwd=seed)
            now = (seed / "notes").read_text().splitlines(True)
            at = now.index("line 3\n")
            (seed / "notes").write_text("".join([*now[:at], f"before {name}\n", *now[at:]]))
            git("commit", "-q", "-am", f"other {name}", cwd=seed)
            git("push", "-q", "origin", "HEAD:main", cwd=seed)
            change(clone)
            git("pull", "-q", "--rebase", "origin", "main", cwd=clone)
            git("push", "-q", "origin", "HEAD:main", cwd=clone)
            self.assertNotEqual(head, git("rev-parse", "HEAD", cwd=clone))
            return adir, head[:12]

        def other_bytes(clone):
            binary = clone / (clone.parent.name + ".bin")
            binary.write_bytes(binary.read_bytes().replace(b"one", b"two"))
            git("commit", "-q", "-a", "--amend", "--no-edit", cwd=clone)

        same, same_head = snapshot("same", lambda clone: None)
        # The pushed version differs from the reviewed one, though only in a binary file.
        fixed, fixed_head = snapshot("fixed", other_bytes)
        # git takes this one for text, and patch-id reads the changed line only up to the NUL byte.
        late, late_head = snapshot("late", other_bytes, b"x\n" * 5000 + b"\0one")
        held = {name: why.format(head) + "not known to be pushed"
                for name, head in (("fixed", fixed_head), ("late", late_head))}

        def keep():
            return {Path(r["path"]).parent.name: r["keep"] for r in ticks.gc_rows(dry_run=True) if r["age"] is not None}

        self.assertEqual({"same": why.format(same_head) + "not known to be pushed", **held}, keep())
        git("fetch", "-q", cwd=checkout)
        self.assertEqual({"same": why.format(same_head) + "pushed only as a rebased copy (AGENT_RUN_GC_REBASED=1 lets it go)",
                          **held}, keep())
        self.assertEqual([], ticks.gc())  # off by default
        with mock.patch.dict(os.environ, AGENT_RUN_GC_REBASED="1"):
            self.assertEqual({"same": None, **held}, keep())
            self.assertEqual([str(same)], ticks.gc())
        self.assertTrue(fixed.exists() and late.exists())

    def test_gc_stays_inside_the_state_directory(self):
        outside = self.tmp / "outside"
        self._expired("real").parent.rename(outside)
        (store.state_dir() / "real").symlink_to(outside)
        before = sorted(outside.rglob("*"))
        self.assertEqual([], ticks.gc())
        self.assertEqual(before, sorted(outside.rglob("*")))

    def test_gc_keeps_the_cool_down_of_a_queued_run(self):
        fresh, old = (store.run_dir(n) for n in ("fresh", "old"))
        for rd in (fresh, old):
            store.write_json(rd / "blocked.json", {"at": store.iso()})
        then = time.time() - self.OLD.total_seconds()
        os.utime(old / "blocked.json", (then, then))
        ticks.gc()
        self.assertTrue((fresh / "blocked.json").exists())
        self.assertFalse(old.exists())

    def test_gc_dry_run_counts_the_leftover_of_an_interrupted_removal(self):
        rd = store.run_dir("cut-off")
        (rd / ".gc-1").mkdir()
        (rd / ".gc-1" / "worker.log").write_bytes(b"x" * 3_000_000)
        row, = ticks.gc_rows(dry_run=True)
        self.assertEqual((str(rd), None), (row["path"], row["keep"]))
        self.assertGreaterEqual(row["size"], 3_000_000)
        self.assertEqual([str(rd)], [r["path"] for r in ticks.run_gc()])
        self.assertFalse(rd.exists())

    def test_gc_dry_run_names_directory_age_and_size(self):
        adir = self._expired("due")
        (adir / "worker.log").write_bytes(b"x" * 3_000_000)
        r = self.agent_run("gc", "--dry-run")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertRegex(r.stdout, rf"(?m)^would remove\t15\.0 days\t3\.\d\d MB\t{re.escape(str(adir))}$")
        self.assertIn("would remove 1 attempts", r.stdout)
        self.assertTrue(adir.exists())
        self.assertFalse((store.state_dir() / ".gc.json").exists())

    def test_deliver_runs_gc_once_a_day_only_where_it_is_switched_on(self):
        first = self._expired("first")
        self.assertEqual(0, self.agent_run("deliver").returncode)
        self.assertTrue(first.exists())  # off by default
        on = {"AGENT_RUN_GC_DAILY": "1"}
        r = self.agent_run("deliver", **on)
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertFalse(first.exists())
        self.assertIn("gc: removed 1 attempts", r.stderr)
        second = self._expired("second")
        self.agent_run("deliver", **on)
        self.assertTrue(second.exists())  # not again within a day
        for stamp in ({"at": store.iso(store.now() - dt.timedelta(days=1))}, ["damaged"]):
            adir = self._expired("later")
            store.write_json(store.state_dir() / ".gc.json", stamp)
            self.agent_run("deliver", **on)
            self.assertFalse(adir.exists(), stamp)

    def test_one_deliverer_per_attempt(self):
        import fcntl
        adir = self._fake_attempt("d8", "ended")
        runner.write_result(adir, runner.make_result("finished", 0, "ok", True))
        with open(adir / ".deliver.lock", "a") as fh:
            fcntl.flock(fh, fcntl.LOCK_EX)
            self.assertFalse(runner.deliver_attempt(self.client, adir))
            self.assertEqual(1, ticks.deliver(self.client, start_assigned=False))
        self.assertEqual([], self.st.finish_bodies)
        self.assertTrue(runner.deliver_attempt(self.client, adir))
        self.assertEqual(1, len(self.st.finish_bodies))

    def test_a_result_the_app_cannot_store_does_not_hold_up_the_others(self):
        for name, aid in (("p1", "a" * 32), ("p2", "b" * 32)):
            adir = self._fake_attempt(name, "ended")
            os.rename(adir, adir.with_name(aid))
            self.st.attempts[aid] = dict(self.st.attempts.pop(adir.name), attempt_id=aid)
            adir = adir.with_name(aid)
            store.update_json(adir / "attempt.json", attempt_id=aid)
            runner.write_result(adir, runner.make_result("finished", 0, name, True))
        self.st.add_run(name="q1", assigned_host="studio")
        for status in (500, 502, 200):
            self.st.answers = [("a" * 32 + "/finish", status, b"<h1>error</h1>")] * 50
            with mock.patch.object(ticks, "spawn") as spawn, mock.patch.object(runner, "DELIVER_DEADLINE_S", 0.1):
                self.assertEqual(1, ticks.deliver(self.client))
            spawn.assert_called_once_with("q1")
        self.assertEqual(["p2"], [b["report"] for b in self.st.finish_bodies])
        self.st.answers = []
        self.assertEqual(0, ticks.deliver(self.client, start_assigned=False))
        self.assertEqual(["p2", "p1"], [b["report"] for b in self.st.finish_bodies])

    def test_half_a_character_in_a_recorded_problem_is_replaced(self):
        adir = self._fake_attempt("p3", "running")
        store.ensure_dir(adir / "logs")
        cut = "Gerät".encode()[:4].decode("utf-8", "surrogateescape")  # as `head -c 4` in the shell
        self.assertEqual(0, problems.record(adir, adir.name, [cut]))
        runner.write_result(adir, runner.make_result("finished", 0, "ok" + problems.section(adir), True))
        self.assertEqual(0, ticks.deliver(self.client, start_assigned=False))
        self.assertIn("1. Ger\ufffd\n", self.st.finish_bodies[-1]["report"])

    def test_token_and_proxy_errors_are_no_refusal(self):
        page, answer = b"<h1>no route</h1>", b'{"error": "not now"}'
        for n, (status, body) in enumerate([(401, answer), (403, answer), (408, page), (429, page),
                                            (404, page), (404, b""), (404, b"[]"), (302, b"")]):
            with self.subTest(status=status, body=body):
                adir = self._fake_attempt(f"r{n}", "ended")
                runner.write_result(adir, runner.make_result("finished", 0, "ok", True))
                self.st.answers = [("/finish", status, body)]
                self.assertEqual(1, ticks.deliver(self.client, start_assigned=False))
                self.assertFalse((adir / "delivered.json").exists())
                self.assertEqual(0, ticks.deliver(self.client, start_assigned=False))
                self.assertEqual("finished", self.st.runs[f"r{n}"]["state"])
        # the work app's own 404: it does not know the attempt, a final answer
        adir = self._fake_attempt("r9", "ended")
        runner.write_result(adir, runner.make_result("finished", 0, "ok", True))
        self.st.attempts.clear()
        self.assertEqual(0, ticks.deliver(self.client, start_assigned=False))
        self.assertEqual(404, store.read_json(adir / "delivered.json")["status"])

    def test_a_cancel_is_not_missed_when_the_run_cannot_be_read(self):
        adir = self._fake_attempt("r1", "ended")
        runner.write_result(adir, runner.make_result("failed", 143, "ok", True, interrupted=True))
        self.st.cancel.add("r1")
        self.st.answers = [("/r1", 401, b'{"error": "token"}')]
        self.assertEqual(1, ticks.deliver(self.client, start_assigned=False))
        self.assertEqual(0, ticks.deliver(self.client, start_assigned=False))
        self.assertEqual("cancelled", self.st.finish_bodies[-1]["state"])

    def test_a_failing_ps_does_not_settle_the_attempt_of_a_live_runner(self):
        adir = self._fake_attempt("d9", "started", runner_pid=os.getpid())
        store.update_json(adir / "attempt.json", runner_start=proc.start_time(os.getpid()))
        with mock.patch.object(proc, "start_time", return_value=None):
            ticks.deliver(self.client, start_assigned=False)
            self.assertFalse((adir / "result.json").exists())
            # the pid is another process: the runner cannot have outlived the reboot
            with mock.patch.dict(os.environ, AGENT_RUN_BOOT_TIME=str(time.time() + 60)):
                ticks.deliver(self.client, start_assigned=False)
        self.assertTrue((adir / "delivered.json").exists())

    def test_live_runner_is_left_to_deliver_itself(self):
        adir = self._fake_attempt("d9", "ended", runner_pid=os.getpid())
        store.update_json(adir / "attempt.json", runner_start=proc.start_time(os.getpid()))
        runner.write_result(adir, runner.make_result("finished", 0, "ok", True))
        ticks.deliver(self.client, start_assigned=False)
        self.assertEqual([], self.st.finish_bodies)

    def test_gc_does_not_remove_a_locked_run_dir(self):
        held = runner.lock("g4")
        try:
            ticks.gc()
            self.assertTrue((self.tmp / "state" / "g4").exists())
        finally:
            held.close()
        ticks.gc()
        self.assertFalse((self.tmp / "state" / "g4").exists())


def dead_pgid():
    p = subprocess.Popen(["true"], start_new_session=True)
    p.wait()
    return p.pid


class HandoffTests(Base):
    def impl_run(self, name, commands, repo="ephes/demo", **env):
        ws = f'"$AGENT_RUN_WORKSPACES/ws-{name}"'
        brief = (f"FAKE: mkdir -p {ws} && cd {ws} && git clone -q \"$U\" demo && cd demo && "
                 f"git switch -q -c impl/{name} && {commands}\n")
        self.st.add_run(name=name, kind="implement", repo=repo, brief=brief)
        return self.agent_run(name, U=str(self.tmp / "remotes" / "ephes" / "demo.git"), **env)

    def test_codex_delivery_and_failed_push_fallback(self):
        remote = self.remote()
        git("branch", "other", cwd=remote)
        hook = remote / "hooks/pre-receive"
        hook.write_text("#!/bin/sh\nexit 1\n")
        hook.chmod(0o755)
        self.st.dispatch.update(pool="codex", provider="codex", model="gpt-6.2-sol", effort="medium")
        for name, pushed, report_failure, expected in (
                ("failed", False, True, "stored"),
                ("unreported", False, False, "blocked"),
                ("stale-report", False, True, "blocked"),
                ("pushed", True, False, "none"),
                ("lost-reply", True, True, "none")):
            with self.subTest(name=name):
                run = self.st.add_run(name=name, kind="implement", repo="ephes/demo", integrates=True)
                ws = launch.workspace(run)
                ws.mkdir(parents=True)
                clone = ws / "demo"
                git("clone", "-q", str(remote), str(clone))
                git("switch", "-q", "-c", f"impl/{name}", cwd=clone)
                git("commit", "-qm", name, "--allow-empty", cwd=clone)
                head = git("rev-parse", "HEAD", cwd=clone)
                # The worker may keep a narrowed fetch configuration. Always verify main.
                git("config", "remote.origin.fetch", "+refs/heads/other:refs/remotes/origin/other", cwd=clone)
                if pushed:
                    hook.unlink(missing_ok=True)
                    run["brief"] = 'FAKE: git -C demo push -q origin HEAD:refs/heads/main\n'
                else:
                    run["brief"] = 'FAKE: ! git -C demo push -q origin HEAD:refs/heads/main\n'
                reported = "1" * 40 if name == "stale-report" else head
                report = f"PUSH_FAILED {reported} 1\n" if report_failure else ""
                result = self.agent_run(name, FAKE_REPORT_APPEND=report)
                self.assertEqual(0, result.returncode, result.stderr)
                self.assertEqual(expected, run["handoff_state"])
                adir = self.only_attempt(name)
                closing = (adir / "brief.md").read_text().split("## Closing (runner", 1)[1]
                self.assertIn("push only the integration branch", closing)
                self.assertEqual(expected == "stored", (adir / "handoff.bundle").exists())
                if pushed:
                    self.assertEqual(head, git("rev-parse", "refs/heads/main", cwd=remote))
        with mock.patch.object(ticks, "spawn"):
            done = schedule.schedule(self.client, host="studio")
        self.assertEqual(["merge-failed"], done["clerks"])

    def test_bundle_upload_proof_and_stored(self):
        self.remote()
        r = self.impl_run("i1", "echo work > a.txt && git add a.txt && git commit -qm work")
        self.assertEqual(0, r.returncode, r.stderr)
        body = self.st.finish_bodies[-1]
        b = self.st.bundles["i1"]
        self.assertEqual({"kind": "bundle", "fetched_head": b["head"]}, body["handoff"])
        self.assertEqual("stored", self.st.runs["i1"]["handoff_state"])
        self.assertIn("Runner: handoff bundle", body["report"])
        brief = (self.only_attempt("i1") / "brief.md").read_text()
        self.assertIn("ONE local branch `impl/i1`", brief)

    def test_interrupted_download_is_redelivered_for_same_attempt(self):
        self.remote()
        send = fake_server.Handler._send

        def truncate(handler, status, obj=None, raw=None, headers=None):
            if raw is not None:
                handler.send_response(status)
                handler.send_header("Content-Length", str(len(raw)))
                handler.end_headers()
                handler.wfile.write(raw[:3])
            else:
                send(handler, status, obj, raw, headers)

        with mock.patch.object(fake_server.Handler, "_send", truncate):
            r = self.impl_run("short", "echo work > a && git add a && git commit -qm work")
        self.assertEqual(1, r.returncode, r.stderr)
        adir = self.only_attempt("short")
        self.assertGreater(sum(method == "GET" and path.endswith("/bundle")
                               for method, path in self.st.calls), 1)
        self.assertFalse((adir / "proof.bundle").exists())
        self.assertEqual([], self.st.finish_bodies)
        self.assertEqual("pending", self.st.runs["short"]["handoff_state"])
        self.assertIn("pending_since", store.read_json(adir / "result.json")["handoff"])
        with mock.patch.object(self.client, "download_bundle", side_effect=api.DownloadInterrupted("reset")), \
                mock.patch.object(runner, "DELIVER_DEADLINE_S", 0), \
                mock.patch.object(self.client, "list_runs", return_value=[]) as assigned:
            self.assertEqual(1, ticks.deliver(self.client))
            assigned.assert_called_once()
        self.assertTrue(runner.deliver_attempt(self.client, adir))
        self.assertEqual("stored", self.st.runs["short"]["handoff_state"])
        self.assertEqual(1, sum(method == "PUT" for method, _ in self.st.calls))

    def test_complete_download_with_wrong_digest_blocks_handoff(self):
        self.remote()
        send = fake_server.Handler._send

        def corrupt(handler, status, obj=None, raw=None, headers=None):
            send(handler, status, obj, b"wrong bytes" if raw is not None else None, headers)

        with mock.patch.object(fake_server.Handler, "_send", corrupt):
            r = self.impl_run("corrupt", "echo work > a && git add a && git commit -qm work")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertEqual("blocked", self.st.finish_bodies[-1]["handoff"]["kind"])
        self.assertEqual(1, sum(method == "GET" and path.endswith("/bundle")
                                for method, path in self.st.calls))

    def run_with_remote_outage(self, name, **env):
        # Make the same remote unavailable after bundle creation, during the fetch proof.
        remote = self.remote()
        offline = remote.with_suffix(".offline")
        send = fake_server.Handler._send

        def disconnect(handler, status, obj=None, raw=None, headers=None):
            if handler.command == "PUT" and status == 201:
                remote.rename(offline)
            return send(handler, status, obj, raw, headers)

        with mock.patch.object(fake_server.Handler, "_send", disconnect):
            try:
                return self.impl_run(name, "echo w > a && git add a && git commit -qm w", **env)
            finally:
                if offline.exists():
                    offline.rename(remote)

    def test_transient_proof_failure_keeps_the_spool(self):
        r = self.run_with_remote_outage("i7")
        self.assertEqual(1, r.returncode, r.stderr)
        adir = self.only_attempt("i7")
        res = store.read_json(adir / "result.json")
        self.assertEqual("bundle", res["handoff"]["state"])
        self.assertIsNone(res["handoff"].get("proof"))
        self.assertEqual([], self.st.finish_bodies)
        self.assertEqual("pending", self.st.runs["i7"]["handoff_state"])
        # the remote is back (default URL): deliver proves and finishes
        self.assertEqual(0, ticks.deliver(self.client, start_assigned=False))
        self.assertEqual("stored", self.st.runs["i7"]["handoff_state"])

    def test_bundle_missing_after_restore_is_uploaded_again(self):
        r = self.run_with_remote_outage("i9")
        self.assertEqual(1, r.returncode, r.stderr)
        adir = self.only_attempt("i9")
        self.st.bundles.clear()   # the app was restored from a backup older than the upload
        self.assertEqual(1, ticks.deliver(self.client, start_assigned=False))  # 404: pending
        ho = store.read_json(adir / "result.json")["handoff"]
        self.assertEqual(("bundle", False), (ho["state"], ho["uploaded"]))
        self.assertEqual([], self.st.finish_bodies)
        self.assertEqual(0, ticks.deliver(self.client, start_assigned=False))
        self.assertEqual("stored", self.st.runs["i9"]["handoff_state"])

    def test_token_and_proxy_errors_do_not_block_the_handoff(self):
        self.remote()
        page = b"<h1>no route</h1>"
        for n, (method_path, status, body) in enumerate([
                ("/bundle", 401, b'{"error": "token"}'), ("/bundle", 429, page), ("/bundle", 404, page)]):
            for skip in (0, 1):  # the upload, the download
                with self.subTest(status=status, skip=skip):
                    name = f"t{n}{skip}"
                    path = f"/{name}{method_path}" if skip else method_path
                    self.st.answers = [(path, status, body)]
                    r = self.impl_run(name, "echo x > a && git add a && git commit -qm c",
                                      AGENT_RUN_PROOF_GIVE_UP="-1")
                    self.assertEqual(1, r.returncode, r.stderr)
                    self.assertIn("delivery pending", r.stderr)
                    self.assertEqual([], self.st.answers)
                    ho = store.read_json(self.only_attempt(name) / "result.json")["handoff"]
                    self.assertEqual("bundle", ho["state"], ho)
                    self.assertEqual(0, ticks.deliver(self.client, start_assigned=False))
                    self.assertEqual("stored", self.st.runs[name]["handoff_state"])

    def test_pending_handoff_is_settled_after_the_give_up_time(self):
        r = self.run_with_remote_outage("i10", AGENT_RUN_PROOF_GIVE_UP="-1")
        self.assertEqual(0, r.returncode, r.stderr)
        ho = self.st.finish_bodies[-1]["handoff"]
        self.assertEqual("blocked", ho["kind"])
        self.assertIn("not proven", ho["reason"])
        self.assertEqual("blocked", self.st.runs["i10"]["handoff_state"])

    def test_resync_leaves_attempts_the_server_has_ended(self):
        self.remote()
        self.assertEqual(0, self.impl_run("i11", "echo w > a && git add a && git commit -qm w")
                         .returncode)
        puts = sum(1 for c in self.st.calls if c[0] == "PUT")
        finishes = len(self.st.finish_bodies)
        self.assertEqual(1, ticks.resync(self.client))  # the backup is newer than the finish
        self.assertEqual(puts, sum(1 for c in self.st.calls if c[0] == "PUT"))
        self.assertEqual(finishes, len(self.st.finish_bodies))
        self.assertEqual("stored", self.st.runs["i11"]["handoff_state"])

    def test_resync_answer_without_attempt_state_delivers_again(self):
        self.st.add_run(name="r2", brief="FAKE: true\n", item="it")
        self.assertEqual(0, self.agent_run("r2").returncode)
        n = len(self.st.finish_bodies)
        adir = self.only_attempt("r2")
        store.write_json(adir / "delivered.json", {"at": store.iso(store.now() - dt.timedelta(days=15))})

        def resync_during_gc(record):
            self.assertEqual([], ticks.gc())  # restore owns the delivery lock until finish
            return {"run": {}}

        with mock.patch.object(self.client, "resync", side_effect=resync_during_gc):
            self.assertEqual(1, ticks.resync(self.client))
        self.assertEqual(n + 1, len(self.st.finish_bodies))   # sent again: a replay
        self.assertEqual(self.st.finish_bodies[-1], self.st.finish_bodies[n - 1])

    def test_resync_uploads_and_proves_again(self):
        self.remote()
        self.assertEqual(0, self.impl_run("i8", "echo w > a && git add a && git commit -qm w")
                         .returncode)
        adir = self.only_attempt("i8")
        self.st.runs.clear()
        self.st.attempts.clear()
        self.st.bundles.clear()       # restored from a backup older than the upload
        self.assertEqual(1, ticks.resync(self.client))
        self.assertEqual("stored", self.st.runs["i8"]["handoff_state"])
        self.assertEqual(adir.name, self.st.bundles["i8"]["attempt_id"])

    def test_existing_secret_like_lines_do_not_block_handoff(self):
        self.remote(files={"settings.txt": 'title=old\n'
                           'token_path="/example/test-fixture"\n'
                           'url=https://demo:fixture@example.invalid/\n'})
        r = self.impl_run("existing-lines", "sed 's/title=old/title=new/' settings.txt > tmp && "
                          "mv tmp settings.txt && git commit -qam 'Update title'")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertEqual("stored", self.st.runs["existing-lines"]["handoff_state"])

    def test_secret_on_changed_line_blocks_handoff(self):
        self.remote(files={"settings.txt": "title=example\nurl=https://example.invalid/\n"})
        r = self.impl_run("changed-line", "printf 'title=example\\nurl=https://demo:fixture@example.invalid/\\n'"
                          " > settings.txt && git commit -qam 'Update URL'")
        self.assertEqual(0, r.returncode, r.stderr)
        ho = self.st.finish_bodies[-1]["handoff"]
        self.assertEqual("blocked", ho["kind"])
        self.assertIn("settings.txt):2: token", ho["reason"])
        self.assertNotIn("demo:fixture", json.dumps(self.st.finish_bodies[-1]))

    def test_changed_private_key_body_blocks_handoff(self):
        self.remote(files={"fixture.txt": "-----BEGIN PRIVATE KEY-----\nQUJDREVGR0hJSktM\n"
                           "-----END PRIVATE KEY-----\n"})
        r = self.impl_run("rotated-key", "sed 's/QUJDREVGR0hJSktM/TU5PUFFSU1RVVldY/' fixture.txt > tmp && "
                          "mv tmp fixture.txt && git commit -qam 'Replace fixture body'")
        self.assertEqual(0, r.returncode, r.stderr)
        ho = self.st.finish_bodies[-1]["handoff"]
        self.assertEqual("blocked", ho["kind"])
        self.assertIn("fixture.txt):2: private-key", ho["reason"])

    def test_existing_inline_key_delimiter_does_not_block_handoff(self):
        self.remote(files={"fixture.txt": 'sample = "-----BEGIN PRIVATE KEY-----\\n"\nQUJDREVGR0hJSktM\n'})
        r = self.impl_run("inline-delimiter", "sed 's/QUJDREVGR0hJSktM/TU5PUFFSU1RVVldY/' fixture.txt > tmp && "
                          "mv tmp fixture.txt && git commit -qam 'Change fixture example'")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertEqual("stored", self.st.runs["inline-delimiter"]["handoff_state"])

    def test_changed_private_key_body_in_multiline_string_blocks_handoff(self):
        self.remote(files={"fixture.py": 'key = """-----BEGIN PRIVATE KEY-----\nQUJDREVGR0hJSktM\n'
                           '-----END PRIVATE KEY-----"""\n'})
        r = self.impl_run("rotated-key-string", "sed 's/QUJDREVGR0hJSktM/TU5PUFFSU1RVVldY/' fixture.py > tmp && "
                          "mv tmp fixture.py && git commit -qam 'Replace fixture body'")
        self.assertEqual(0, r.returncode, r.stderr)
        ho = self.st.finish_bodies[-1]["handoff"]
        self.assertEqual("blocked", ho["kind"])
        self.assertIn("fixture.py):2: private-key", ho["reason"])

    def test_changed_secret_file_blocks_handoff(self):
        self.remote(files={".env": "MODE=old\n"})
        r = self.impl_run("changed-env", "echo MODE=new > .env && git commit -qam 'Change mode'")
        self.assertEqual(0, r.returncode, r.stderr)
        ho = self.st.finish_bodies[-1]["handoff"]
        self.assertEqual("blocked", ho["kind"])
        self.assertIn(".env:0: secret-file-name", ho["reason"])

    def test_secret_in_intermediate_commit_blocks(self):
        self.remote()
        r = self.impl_run("i2", "echo 'ghp_abcdefghijklmnopqrstuvwxyz0123' > s.txt && git add s.txt"
                                " && git commit -qm a && git rm -q s.txt && git commit -qm b")
        self.assertEqual(0, r.returncode, r.stderr)
        ho = self.st.finish_bodies[-1]["handoff"]
        self.assertEqual("blocked", ho["kind"])
        self.assertIn("secret check", ho["reason"])
        self.assertNotIn("ghp_", json.dumps(self.st.finish_bodies[-1]))
        self.assertNotIn("i2", self.st.bundles)

    def test_secret_in_binary_blob_blocks(self):
        self.remote()
        r = self.impl_run("i3", "printf '\\000\\001AGE-SECRET-KEY-1QQQQQQQQQQQQQQQQQQQQQQQQQQQQQQ"
                                "QQQQQQQQQQQQQQQQQQQQQQQQQQQQ\\377' > b.bin && git add b.bin && "
                                "git commit -qm bin")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertEqual("blocked", self.st.finish_bodies[-1]["handoff"]["kind"])

    def test_no_commits_clean_is_none(self):
        self.remote()
        r = self.impl_run("i4", "true")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertEqual({"kind": "none", "worktree_clean": True},
                         self.st.finish_bodies[-1]["handoff"])

    def test_checkout_selection_at_finish(self):
        run = {"kind": "implement", "name": "local", "repo": "ephes/demo"}
        ws = launch.workspace(run)
        ws.mkdir(parents=True)

        def finish():
            ho, note = runner._finish_implement(run, self.tmp, "finished")
            result = runner.make_result("finished", 0, note, True, handoff=ho)
            return runner.finish_payload({"run": run}, result)

        self.assertEqual("none", finish()["handoff"]["kind"])
        remote = self.remote()
        direct = ws / "demo"
        renamed = ws / "other"
        git("clone", "-q", str(remote), str(direct))
        git("switch", "-c", "impl/local", cwd=direct)
        git("commit", "-qm", "wrong work", "--allow-empty", cwd=direct)
        for url in ("git@github.com:elsewhere/demo.git", "ssh://git@other.invalid/ephes/demo",
                    "https://github.com/ephes/other", "git@github.com:ephes/demo?other",
                    "git@github.com:ephes/demo#other", "unknown::redacted"):
            with self.subTest(url=url):
                git("remote", "set-url", "origin", url, cwd=direct)
                with mock.patch.dict(os.environ, AGENT_RUN_GIT_URL="git@github.com:{repo}.git"):
                    body = finish()
                self.assertEqual("blocked", body["handoff"]["kind"])
                self.assertNotIn(url, json.dumps(body))
                self.assertFalse((self.tmp / "handoff.bundle").exists())

        git("remote", "set-url", "origin", "https://gitlab.com/group/sub/demo.git", cwd=direct)
        git("clone", "-q", str(remote), str(renamed))
        git("switch", "-c", "impl/local", cwd=renamed)
        git("commit", "-qm", "right work", "--allow-empty", cwd=renamed)
        ho, _ = runner._finish_implement(run, self.tmp, "finished")
        self.assertEqual("bundle", ho["state"])
        self.assertEqual(git("rev-parse", "HEAD", cwd=renamed), ho["head"])
        self.assertTrue(handoff.fetch_proof(ho["bundle"], run["repo"], ho["head"], ho["branch"]))
        ho["proof"] = "ok"
        result = runner.make_result("finished", 0, "", True, handoff=ho)
        self.assertEqual(ho["head"], runner.finish_payload({"run": run}, result)["handoff"]["fetched_head"])

        git("remote", "set-url", "origin", str(remote), cwd=direct)
        self.assertIn(f"multiple matching checkouts in {ws}", finish()["handoff"]["reason"])
        ho, note = runner._finish_implement(run, self.tmp, "failed")
        self.assertIsNone(ho)
        self.assertIn(str(ws), note)
        self.assertIn("impl/local", note)
        git("remote", "remove", "origin", cwd=direct)
        self.assertEqual("blocked", finish()["handoff"]["kind"])

    def test_github_transport_and_insteadof_at_finish(self):
        run = {"kind": "implement", "name": "alias", "repo": "ephes/demo"}
        clone = launch.workspace(run) / "renamed"
        git("clone", "-q", str(self.remote()), str(clone))
        git("config", "url.ssh://git@github.com/.insteadOf", "gh:", cwd=clone)
        with mock.patch.dict(os.environ, AGENT_RUN_GIT_URL="git@github.com:{repo}.git"):
            for url in ("gh:ephes/demo", "git@github.com:ephes/demo.git",
                        "https://GitHub.com/EPHES/demo.git/", "ssh://git@github.com:22/ephes/demo"):
                with self.subTest(url=url):
                    git("remote", "set-url", "origin", url, cwd=clone)
                    ho, _ = runner._finish_implement(run, self.tmp, "finished")
                    self.assertEqual("none", ho["state"])

        git("remote", "set-url", "origin", "git@github.com:ephes/demo.git", cwd=clone)
        with mock.patch.dict(os.environ, AGENT_RUN_GIT_URL="git@github.com:{repo}.git",
                             GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="url.git@mirror:.insteadOf",
                             GIT_CONFIG_VALUE_0="git@github.com:"):
            ho, _ = runner._finish_implement(run, self.tmp, "finished")
            self.assertEqual("none", ho["state"])
            # GitHub's optional .git suffix says nothing about another server's paths.
            for url in ("git@mirror:ephes/demo", "git@mirror:/ephes/demo.git"):
                with self.subTest(url=url):
                    git("remote", "set-url", "origin", url, cwd=clone)
                    ho, _ = runner._finish_implement(run, self.tmp, "finished")
                    self.assertEqual("blocked", ho["state"])

    def test_workspace_git_config_does_not_redirect_the_assigned_repo(self):
        run = {"kind": "implement", "name": "redirect", "repo": "ephes/demo"}
        ws = launch.workspace(run)
        git("init", "-q", str(ws))
        git("config", "url.git@github.com:ephes/other.insteadOf", "git@github.com:ephes/demo", cwd=ws)
        clone = ws / "other"
        git("clone", "-q", str(self.remote()), str(clone))
        git("remote", "set-url", "origin", "git@github.com:ephes/other.git", cwd=clone)
        with mock.patch.dict(os.environ, AGENT_RUN_GIT_URL="git@github.com:{repo}.git"):
            ho, _ = runner._finish_implement(run, self.tmp, "finished")
        self.assertEqual("blocked", ho["state"])
        self.assertIn("no matching checkout origin", ho["reason"])

    def test_empty_handoff_checks_detached_head_and_other_branches(self):
        bare = self.remote()
        run = {"kind": "implement", "name": "local", "repo": "ephes/demo"}
        clone = launch.workspace(run) / "demo"
        clone.parent.mkdir(parents=True)
        git("clone", "-q", str(bare), str(clone))
        git("switch", "--detach", cwd=clone)

        def finish():
            ho, _ = runner._finish_implement(run, self.tmp, "finished")
            result = runner.make_result("finished", 0, "", True, handoff=ho)
            return runner.finish_payload({"run": run}, result)["handoff"]

        for branch_exists in (False, True):
            with self.subTest(branch_exists=branch_exists):
                if branch_exists:
                    git("branch", "impl/local", "origin/main", cwd=clone)
                self.assertEqual({"kind": "none", "worktree_clean": True}, finish())
                git("commit", "--allow-empty", "-qm", "detached work", cwd=clone)
                sha = git("rev-parse", "HEAD", cwd=clone)
                for location in ("detached", "side"):
                    with self.subTest(location=location):
                        if location == "side":
                            git("branch", "side", sha, cwd=clone)
                            git("switch", "--detach", "origin/main", cwd=clone)
                        blocked = finish()
                        self.assertEqual("blocked", blocked["kind"])
                        self.assertIn(str(clone), blocked["reason"])
                        self.assertIn(sha, blocked["reason"])
                        self.assertEqual(sha, git("rev-parse", location if location == "side"
                                                  else "HEAD", cwd=clone))
                git("branch", "-D", "side", cwd=clone)

        # A replacement ref must not make local work look reachable from the remote.
        git("commit", "--allow-empty", "-qm", "replaced work", cwd=clone)
        sha = git("rev-parse", "HEAD", cwd=clone)
        git("replace", "--graft", "origin/main", sha, cwd=clone)
        self.assertIn(sha, finish()["reason"])
        git("replace", "-d", git("rev-parse", "origin/main", cwd=clone), cwd=clone)
        git("switch", "--detach", "origin/main", cwd=clone)

        # Git lists no files from a directory it cannot open and only warns about it.
        hidden = clone / "hidden"
        hidden.mkdir()
        (hidden / "work.txt").write_text("x")
        hidden.chmod(0)
        self.assertEqual("blocked", finish()["kind"])
        hidden.chmod(0o700)
        shutil.rmtree(hidden)
        self.assertEqual({"kind": "none", "worktree_clean": True}, finish())

        # A broken local ref makes the proof inconclusive even with no visible work.
        (clone / ".git/refs/heads/broken").write_text("bad ref\n")
        self.assertEqual("blocked", finish()["kind"])

    def test_dirty_without_commits_is_blocked(self):
        self.remote()
        r = self.impl_run("i5", "echo x > loose.txt")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertEqual("blocked", self.st.finish_bodies[-1]["handoff"]["kind"])

    def test_failed_run_sends_no_handoff(self):
        self.remote()
        r = self.impl_run("i6", "echo w > a && git add a && git commit -qm w && false")
        self.assertEqual(1, r.returncode, r.stderr)
        body = self.st.finish_bodies[-1]
        self.assertNotIn("handoff", body)
        self.assertIn("commits stay in", body["report"])

    def test_scan_objects_lists_paths(self):
        self.remote()
        clone = self.tmp / "c"
        git("clone", "-q", str(self.tmp / "remotes/ephes/demo.git"), str(clone))
        (clone / ".env").write_text("A=1\n")
        git("add", "-A", cwd=clone)
        git("commit", "-qm", "env", cwd=clone)
        found = handoff.scan_objects(clone, "HEAD", "origin/main")
        self.assertEqual(["secret-file-name"], [f.kind for f in found])

    def test_pick_base_prefers_closest_branch(self):
        bare = self.remote()
        seed = self.seed("demo")
        git("switch", "-q", "-c", "develop", cwd=seed)
        for i in range(3):
            (seed / f"d{i}").write_text("d")
            git("add", "-A", cwd=seed)
            git("commit", "-qm", f"d{i}", cwd=seed)
        git("push", "-q", "origin", "develop", cwd=seed)
        clone = self.tmp / "c2"
        git("clone", "-q", str(bare), str(clone))
        git("switch", "-q", "-c", "impl/x", "origin/develop", cwd=clone)
        (clone / "f").write_text("f")
        git("add", "-A", cwd=clone)
        git("commit", "-qm", "f", cwd=clone)
        self.assertEqual("develop", handoff.pick_base(clone, "impl/x"))


class ClerkTests(Base):
    def stored_handoff(self):
        """An implement run with a verified bundle on the fake server."""
        self.remote()
        self.st.add_run(name="job1", kind="implement", repo="ephes/demo",
                        brief="FAKE: mkdir -p \"$AGENT_RUN_WORKSPACES/ws-job1\" && cd "
                              "\"$AGENT_RUN_WORKSPACES/ws-job1\" && git clone -q \"$U\" demo && "
                              "cd demo && git switch -q -c impl/job1 && echo w > w.txt && "
                              "git add w.txt && git commit -qm work\n")
        r = self.agent_run("job1", U=str(self.tmp / "remotes/ephes/demo.git"))
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertEqual("stored", self.st.runs["job1"]["handoff_state"])

    def clerk_brief(self, push=True, intent=True, deploy="none"):
        steps = ["c=\"$AGENT_RUN_WORKSPACES/ws-merge-job1\" && git clone -q \"$U\" \"$c\"",
                 "cd \"$c\" && git fetch -q \"$AGENT_RUN_DIR/handoff.bundle\" impl/job1",
                 "git merge -q --ff-only FETCH_HEAD"]
        if intent:
            steps.append(f"{BIN} intent --sha $(git rev-parse HEAD) --branch main --deploy-target none")
        if push:
            steps.append("git push -q origin HEAD:main")
            steps.append(f"{BIN} integrated --sha $(git rev-parse HEAD) --deploy {deploy}")
        return "FAKE: " + " && ".join(steps) + "\n"

    def test_clerk_merges_from_bundle(self):
        self.stored_handoff()
        self.st.add_run(name="merge-job1", kind="clerk", parent="job1", repo="ephes/demo",
                        integrates=True, brief=self.clerk_brief())
        r = self.agent_run("merge-job1", U=str(self.tmp / "remotes/ephes/demo.git"))
        self.assertEqual(0, r.returncode, r.stderr)
        body = self.st.finish_bodies[-1]
        head = git("rev-parse", "main", cwd=self.tmp / "remotes/ephes/demo.git")
        self.assertEqual(head, body["merge_sha"])
        self.assertEqual("none", body["deploy_result"])
        self.assertEqual("merged", self.st.runs["job1"]["handoff_state"])
        adir = self.only_attempt("merge-job1")
        journal = store.read_journal(adir / "journal.jsonl")
        self.assertEqual(["intent", "intent_accepted", "integrated"], [j["type"] for j in journal])
        brief = (adir / "brief.md").read_text()
        self.assertIn("claude-review-loop --model claude-opus-5-6 --effort high", brief)  # first reviewer
        self.assertIn(str(adir / "handoff.bundle"), brief)

    def test_clerk_without_push_is_failed_and_keeps_handoff(self):
        self.stored_handoff()
        self.st.add_run(name="merge-job1", kind="clerk", parent="job1", repo="ephes/demo",
                        integrates=True, brief=self.clerk_brief(push=False))
        r = self.agent_run("merge-job1", U=str(self.tmp / "remotes/ephes/demo.git"))
        self.assertEqual(1, r.returncode, r.stderr)
        body = self.st.finish_bodies[-1]
        self.assertEqual("failed", body["state"])
        self.assertIn("not on the remote", body["report"])
        self.assertEqual("integrating", self.st.runs["job1"]["handoff_state"])

    def test_clerk_deploy_unclear_stays_locked(self):
        self.stored_handoff()
        self.st.add_run(name="merge-job1", kind="clerk", parent="job1", repo="ephes/demo",
                        integrates=True, brief=self.clerk_brief(deploy="unclear"))
        r = self.agent_run("merge-job1", U=str(self.tmp / "remotes/ephes/demo.git"))
        self.assertEqual(1, r.returncode, r.stderr)
        self.assertNotIn("merge_sha", self.st.finish_bodies[-1])
        self.assertFalse(self.st.runs["merge-job1"]["intents"][0].get("resolved"))

    def test_clerk_restart_with_pushed_intent_only_books(self):
        self.stored_handoff()
        bare = self.tmp / "remotes/ephes/demo.git"
        head = git("rev-parse", "main", cwd=bare)
        self.st.add_run(name="merge-job1", kind="clerk", parent="job1", repo="ephes/demo",
                        integrates=True, brief="FAKE: touch $HOME/clerk-ran\n",
                        intents=[{"attempt_id": "1" * 32, "intent": {"sha": head, "deploy_target": ""}}])
        self.st.runs["job1"]["handoff_state"] = "integrating"
        self.st.runs["job1"]["handoff_clerk"] = "merge-job1"
        r = self.agent_run("merge-job1")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertFalse((self.tmp / "home/clerk-ran").exists())
        body = self.st.finish_bodies[-1]
        self.assertEqual(head, body["merge_sha"])
        self.assertFalse(body["model_ran"])
        self.assertIn("branch: unknown", body["report"])
        # the app refuses that completion: no success either
        self.st.runs["merge-job1"].update(state="queued", current_attempt=None)
        self.st.runs["merge-job1"]["intents"][0].pop("resolved")
        self.st.runs["job1"]["handoff_state"] = "integrating"
        self.st.refuse_finish = True
        r = self.agent_run("merge-job1")
        self.assertEqual(1, r.returncode, r.stderr)
        self.assertIn("result refused by the work app", r.stderr)

    def test_integration_proof_uses_the_branches_the_remote_has_now(self):
        bare, work = self.remote(), self.seed("demo")
        git("commit", "-q", "--allow-empty", "-m", "feature", cwd=work)
        sha = git("rev-parse", "HEAD", cwd=work)
        git("push", "-q", "origin", "HEAD:feature", "HEAD:release", "HEAD:moved",
            "HEAD:refs/heads/refs/heads/release", cwd=work)
        git("clone", "-q", str(bare), str(self.tmp / "projects/demo"))
        # ~/projects/demo still tracks both with the commit.
        git("update-ref", "-d", "refs/heads/release", cwd=bare)
        git("update-ref", "refs/heads/moved", f"{sha}~1", cwd=bare)

        def check(branch=None):
            return handoff.integration_on_remote("ephes/demo", sha, branch)

        with mock.patch.dict(os.environ, {
                "AGENT_RUN_GIT_URL": f"file://{self.tmp}/remotes/{{repo}}.git",
                "AGENT_RUN_PROJECTS": str(self.tmp / "projects")}):
            self.assertTrue(check("feature"))
            for branch in ("release", "moved", "main", None):  # None: only the default branch
                self.assertFalse(check(branch), branch)
            git("push", "-q", "origin", "HEAD:main", cwd=work)
            self.assertTrue(check())
            git("update-ref", "--no-deref", "HEAD", sha, cwd=bare)
            with self.assertRaises(handoff.HandoffError):
                check()  # detached: no default branch
            os.environ["AGENT_RUN_GIT_URL"] = f"file://{self.tmp}/gone/{{repo}}.git"
            with self.assertRaises(handoff.HandoffError):
                check("main")

    def test_clerk_finish_checks_the_published_branch_tip(self):
        bare, work = self.remote(), self.seed("demo")
        git("commit", "-q", "--allow-empty", "-m", "integration", cwd=work)
        sha = git("rev-parse", "HEAD", cwd=work)
        git("push", "-q", "origin", "HEAD:target", "HEAD:other", cwd=work)
        git("clone", "-q", str(bare), str(self.tmp / "projects/demo"))  # keeps tracking target
        adir = self.tmp / "attempt"
        adir.mkdir()
        store.journal_append(adir / "journal.jsonl", dict(type="intent", sha=sha, branch="target"))
        store.journal_append(adir / "journal.jsonl", dict(type="intent_accepted", sha=sha))

        def check(pushed, outcome):
            result = runner._finish_clerk({"repo": "ephes/demo"}, adir)
            self.assertIs(pushed, result["pushed"], result)
            self.assertEqual(outcome, result["outcome"])

        git("update-ref", "-d", "refs/heads/target", cwd=bare)
        check(False, "not_pushed")  # deleted, although "other" has the commit
        git("update-ref", "refs/heads/target", f"{sha}~1", cwd=bare)
        check(False, "not_pushed")  # rewritten
        git("commit", "-q", "--allow-empty", "-m", "successor", cwd=work)
        git("push", "-q", "origin", "HEAD:target", cwd=work)
        check(True, "merged")
        bare.rename(bare.with_suffix(".offline"))
        check(None, "deploy_unclear")

    def test_restart_passes_outstanding_deploy_and_journal_branch_to_clerk(self):
        self.stored_handoff()
        head = git("rev-parse", "main", cwd=self.tmp / "remotes/ephes/demo.git")
        run = "merge-job1"
        adir = store.attempt_dir(run, "1" * 32)
        intent = {"sha": head, "deploy_target": "site"}
        journal = adir / "journal.jsonl"
        store.journal_append(journal, dict(intent, type="intent", branch="master"))
        store.journal_append(journal, dict(intent, type="intent", branch="main"))
        store.journal_append(journal, {"type": "intent_accepted", "sha": head})
        store.journal_append(journal, dict(intent, type="intent", branch="unacknowledged"))
        self.st.add_run(name=run, kind="clerk", parent="job1", repo="ephes/demo", integrates=True,
                        brief="FAKE: true\n", intents=[
                            {"attempt_id": "2" * 32, "intent": dict(intent, deploy_target="")},
                            {"attempt_id": adir.name, "intent": intent}])
        self.agent_run(run)
        brief, = adir.parent.glob("*/brief.md")
        self.assertIn(f"{head} (branch main, deploy target site); it is ALREADY", brief.read_text())
        self.assertTrue(self.st.finish_bodies[-1]["model_ran"])

    def test_restart_with_unreadable_open_intent_keeps_handoff(self):
        self.stored_handoff()
        head = git("rev-parse", "main", cwd=self.tmp / "remotes/ephes/demo.git")
        self.st.add_run(name="merge-job1", kind="clerk", parent="job1", repo="ephes/demo",
                        integrates=True, intents=[{"attempt_id": "1" * 32, "intent": {"sha": head}}])
        r = self.agent_run("merge-job1")
        self.assertEqual(4, r.returncode, r.stderr)
        body = self.st.finish_bodies[-1]
        self.assertEqual("failed", body["state"])
        self.assertFalse(body["model_ran"])
        self.assertIn("earlier integration unclear", body["report"])
        self.assertEqual("integrating", self.st.runs["job1"]["handoff_state"])

    def test_intent_fails_closed_without_app(self):
        adir = store.attempt_dir("m", "2" * 8 + "-0000-4000-8000-" + "2" * 12)
        self.st.down = True
        r = self.agent_run("intent", "--sha", "a" * 40, "--branch", "main", "--deploy-target",
                           "none", AGENT_RUN_DIR=str(adir), AGENT_RUN_ATTEMPT=adir.name,
                           AGENT_RUN_START_DEADLINE="0.3")
        self.assertEqual(1, r.returncode)
        self.assertIn("Do not push", r.stderr)
        self.assertEqual("intent", store.read_journal(adir / "journal.jsonl")[0]["type"])

    def test_classify_integration_paths(self):
        c = handoff.classify_integration
        self.assertEqual("no_intent", c(None, None, True))
        self.assertEqual("not_pushed", c({"deploy_target": "none"}, None, False))
        self.assertEqual("merged", c({"deploy_target": "none"}, None, True))
        self.assertEqual("merged", c({"deploy_target": "work-app"}, {"deploy": "ok"}, True))
        self.assertEqual("pushed_deploy_missing", c({"deploy_target": "work-app"}, None, True))
        self.assertEqual("pushed_deploy_missing",
                         c({"deploy_target": "work-app"}, {"deploy": "none"}, True))
        self.assertEqual("deploy_unclear", c({"deploy_target": "x"}, {"deploy": "unclear"}, True))
        self.assertEqual("deploy_failed", c({"deploy_target": "x"}, {"deploy": "failed"}, True))
        self.assertEqual("deploy_undeclared", c({"deploy_target": "none"}, {"deploy": "ok"}, True))

    def test_only_accepted_intents_count(self):
        bare = self.remote()
        head = git("rev-parse", "main", cwd=bare)
        adir = store.attempt_dir("merge-x", "3" * 8 + "-0000-4000-8000-" + "3" * 12)
        j = adir / "journal.jsonl"
        store.journal_append(j, {"type": "intent", "sha": head, "branch": "main",
                                 "deploy_target": "none"})
        store.journal_append(j, {"type": "intent_accepted", "sha": head})
        store.journal_append(j, {"type": "integrated", "sha": head, "deploy": "none"})
        store.journal_append(j, {"type": "intent", "sha": "b" * 40, "branch": "main",
                                 "deploy_target": "none"})   # refused by the app (409)
        out = runner._finish_clerk({"repo": "ephes/demo"}, adir)
        self.assertEqual(("merged", head, "none"), (out["outcome"], out["sha"],
                                                    out["deploy_result"]))
        r = self.agent_run("integrated", "--sha", "b" * 40, "--deploy", "none",
                           AGENT_RUN_DIR=str(adir), AGENT_RUN_ATTEMPT=adir.name)
        self.assertEqual(1, r.returncode)

    def test_review_note_names_claude_first_and_requires_a_reservation(self):
        review = {"provider": "codex", "model": "gpt-6.3-astra", "effort": "high"}
        for reserved in (review, dict(review, provider="claude", model="claude-opus-5-6")):
            for via_relay, first, fallback in (
                    (False, "claude-review-loop --model claude-opus-5-6 --effort high",
                     "codex-review-loop --model gpt-6.3-astra --effort high"),
                    (True, "--reviewer claude", "--reviewer codex")):
                note = launch.reviewer_note(reserved, via_relay=via_relay)
                self.assertLess(note.index(first), note.index("unavailable"))
                self.assertGreater(note.index(fallback), note.index("unavailable"))
        for via_relay in (True, False):
            for bad in (None, dict(review, provider="claude", model="claude-opus-5-5"),
                        dict(review, model="gpt-6.2-sol"), dict(review, effort="medium")):
                note = launch.reviewer_note(bad, via_relay=via_relay)
                self.assertIn("do not integrate", note)
                self.assertNotIn("--reviewer", note)

    def test_clerk_closing_overrides_worktree_and_review_rules(self):
        run = {"name": "merge-impl-r1-demo", "parent": "impl-r1-demo", "repo": "ephes/demo"}
        text = launch.clerk_closing(run, "/b/x.bundle", {"head": "a" * 40, "base": "b" * 40},
                                    None, [])
        checkout = str(launch.workspace(run) / "demo")
        self.assertIn(f"worktree at {checkout}-$AGENT_RUN_ATTEMPT", text)
        self.assertIn("never park, never ask the owner", text)
        self.assertIn("review only until returns diminish", text)
        self.assertIn('coordination/rules/common.md, "Review rounds" and "Test budget"', text)
        self.assertNotIn("until the last round is clean", text)
        self.assertIn("affected tests before round 1", text)

    def test_an_assembled_clerk_brief_states_one_review_rule(self):
        # Owner 2026-12-10: review only until returns diminish. The runner's own parts of a clerk's
        # brief (the closing override and the load note) must not send it back to "until clean".
        run = {"name": "merge-impl-r1-demo", "kind": "clerk", "parent": "impl-r1-demo",
               "repo": "ephes/demo", "brief": "B"}
        brief = launch.compose_brief(run, "claude", Path("/ws"), Path("/logs"),
                                     clerk={"bundle": "/b/x.bundle", "review": None, "prior": [],
                                            "meta": {"head": "a" * 40, "base": "b" * 40}})
        self.assertIn("review only until returns diminish", brief)
        self.assertIn("after the last review round rebase", brief)
        for old in ("clean review round", "last round is clean", "clean last round", "last clean round"):
            self.assertNotIn(old, brief)

    def test_codex_clerk_reviews_both_families_with_claude_first_through_the_relay(self):
        run = {"name": "merge-demo", "kind": "clerk", "parent": "demo", "repo": "ephes/demo"}
        for origin in ("codex", "claude"):
            with self.subTest(origin=origin):
                brief = launch.compose_brief(
                    run, "codex", Path("/ws"), Path("/logs"),
                    clerk={"bundle": "/b/demo.bundle", "prior": [], "meta": {"origin_pool": origin},
                           "review": {"provider": "codex", "model": "gpt-6.3-astra", "effort": "high"}})
                closing = brief.split("## Closing (runner)")[-1]
                self.assertIn("git clone git@github.com:ephes/demo.git", closing)
                self.assertLess(closing.index("--reviewer claude"), closing.index("--reviewer codex"))
                self.assertIn("claude-opus-5-6", closing)
                self.assertIn("gpt-6.3-astra", closing)
                self.assertIn("agent-run review --repo", closing)
                self.assertIn("agent-run intent", closing)

    def test_codex_clerk_records_and_recovers_intent_in_its_writable_logs(self):
        run = self.st.add_run(name="demo", handoff_state="stored")
        self.st.add_run(name="merge-demo", kind="clerk", repo="ephes/demo", parent=run["name"], integrates=True)
        self.st.dispatch.update(pool="codex", provider="codex", model="gpt-6.2-sol")
        bundle = {"bundle": "/b/demo.bundle", "prior": [], "meta": {"origin_pool": "claude"}}
        with (mock.patch.object(proc, "start_time", return_value="start"),
              mock.patch.object(runner, "_clerk_setup", return_value=(bundle, None)),
              mock.patch.object(runner, "_run_worker", return_value=0) as worker):
            self.assertEqual(0, runner.run_attempt("merge-demo", self.client))
        adir = self.only_attempt("merge-demo")
        spec = worker.call_args.args[5]
        self.assertIn(str(adir / "logs"), [path for option, path in zip(spec.argv, spec.argv[1:])
                                          if option == "--add-dir"])
        sha = "a" * 40
        env = {"AGENT_RUN_DIR": str(adir), "AGENT_RUN_ATTEMPT": adir.name}
        intent = self.agent_run("intent", "--sha", sha, "--branch", "main", "--deploy-target", "none", **env)
        self.assertEqual(0, intent.returncode, intent.stderr)
        integrated = self.agent_run("integrated", "--sha", sha, "--deploy", "none", **env)
        self.assertEqual(0, integrated.returncode, integrated.stderr)
        self.assertFalse((adir / "journal.jsonl").exists())
        self.assertTrue((adir / "logs" / "journal.jsonl").is_file())
        with mock.patch.object(handoff, "integration_on_remote", return_value=True):
            result = runner._finish_clerk({"repo": "ephes/demo"}, adir)
        self.assertEqual(("merged", sha), (result["outcome"], result["sha"]))

def runs_page(rows, count, cursor=None):
    return {"runs": rows, "count": count, "truncated": cursor is not None, "next_cursor": cursor}


class ScheduleTests(Base):
    def test_other_scheduler_host_does_nothing(self):
        self.st.flags = [{"name": "scheduler_host", "value": "atlas", "active": True, "expires_at": None}]
        self.st.add_run(name="q1", kind="implement", repo="ephes/demo")
        with mock.patch.object(ticks, "spawn") as spawn:
            done = schedule.schedule(self.client, host="studio")
        spawn.assert_not_called()
        self.assertEqual("scheduler_host is atlas", done["skipped"])

    def test_expired_scheduler_host_returns_to_studio(self):
        self.st.flags = [{"name": "scheduler_host", "value": "atlas", "active": False,
                          "expires_at": "2020-01-01T00:00:00Z"}]
        self.st.add_run(name="q1", kind="implement", repo="ephes/demo")
        with mock.patch.object(ticks, "spawn") as spawn:
            schedule.schedule(self.client, host="studio")
        spawn.assert_called_once_with("q1")

    def test_flag_in_keyed_responses(self):
        for row, expected in (({"value": "atlas", "active": False}, None),
                              ({"value": "atlas", "active": True}, "atlas"),
                              ({"value": "atlas"}, "atlas"), ("atlas", "atlas")):
            with self.subTest(row=row), mock.patch.object(
                self.client, "call", return_value={"scheduler_host": row}
            ):
                self.assertEqual(self.client.flag("scheduler_host"), expected)

    def test_tick_creates_clerk_spawns_and_assigns(self):
        self.st.add_run(name="job9", kind="implement", repo="ephes/demo", handoff_state="stored",
                        state="finished", item="it9")
        self.st.add_run(name="q-any", kind="implement", repo="ephes/a")
        self.st.add_run(name="q-atlas", kind="implement", repo="ephes/b", host_requirement="atlas")
        with mock.patch.object(ticks, "spawn") as spawn:
            done = schedule.schedule(self.client, host="studio")
            again = schedule.schedule(self.client, host="studio")
        self.assertEqual(["merge-job9"], done["clerks"])
        self.assertEqual([], again["clerks"])
        clerk = self.st.runs["merge-job9"]
        self.assertEqual(("clerk", "job9", True, "it9"),
                         (clerk["kind"], clerk["parent"], clerk["integrates"], clerk["item"]))
        self.assertIn("merge-job9", clerk["brief"])
        self.assertIn("merge-job9", done["spawned"])
        self.assertIn("q-any", done["spawned"])
        self.assertEqual(["q-atlas"], done["assigned"])
        self.assertEqual("atlas", self.st.runs["q-atlas"]["assigned_host"])
        self.assertTrue(spawn.called)

    def test_recently_blocked_runs_are_skipped(self):
        self.st.add_run(name="q-blocked", kind="implement", repo="ephes/a")
        self.st.add_run(name="q-other", kind="implement", repo="ephes/b")
        store.write_json(store.run_dir("q-blocked") / "blocked.json", {"at": store.iso()})
        with mock.patch.object(ticks, "spawn"), mock.patch.object(ticks, "SPAWN_MAX", 1):
            done = schedule.schedule(self.client, host="studio")
        self.assertEqual(["q-other"], done["spawned"])

    def test_plan_round(self):
        self.st.add_run(name="scout250", kind="scout", state="finished", item="scouting",
                        report="done\n```bundles\ndemo\tB01 (Fix: a -> b)\nmatters\tB02 (x: y)\n"
                               "podcast\tB03 (p: q)\nbusy\tB04 (z: z)\n```\n")
        self.st.add_run(name="impl-r249-busy", kind="implement", repo="ephes/busy",
                        handoff_state="stored", state="finished")
        created, skipped = schedule.plan_round(self.client, "scout250")
        self.assertEqual(["impl-r250-demo", "impl-r250-podcast"], created)
        self.assertEqual(2, len(skipped))
        run = self.st.runs["impl-r250-demo"]
        self.assertEqual(("implement", "ephes/demo", True, "scouting", "any"),
                         (run["kind"], run["repo"], run["integrates"], run["item"],
                          run["host_requirement"]))
        self.assertIn("B01 (Fix: a -> b)", run["brief"])
        self.assertEqual("studio", self.st.runs["impl-r250-podcast"]["host_requirement"])
        # site repos (private site file or AGENT_RUN_STUDIO_ONLY) join the fixed studio-only list
        with mock.patch.dict(os.environ, {"AGENT_RUN_STUDIO_ONLY": "client*, other"}):
            self.assertTrue(schedule.studio_only("Client-ios"))
            self.assertTrue(schedule.studio_only("other"))
            self.assertTrue(schedule.studio_only("djdesk"))
            self.assertFalse(schedule.studio_only("demo"))
        with tempfile.TemporaryDirectory() as tmp:
            site = Path(tmp) / "site.env"
            site.write_text("# private\nAGENT_RUN_STUDIO_ONLY=client*\n")
            env = {k: v for k, v in os.environ.items() if k != "AGENT_RUN_STUDIO_ONLY"}
            env["AGENT_STUFF_SITE_ENV"] = str(site)
            with mock.patch.dict(os.environ, env, clear=True):
                self.assertTrue(schedule.studio_only("client"))
                site.write_text("AGENT_RUN_STUDIO_ONLY=other\nAGENT_RUN_STUDIO_ONLY=client*\n")
                self.assertTrue(schedule.studio_only("client"))  # the last assignment wins
                self.assertFalse(schedule.studio_only("other"))
                site.write_bytes(b"AGENT_RUN_SKIP_REPOS=\xff\n")
                with self.assertRaises(ValueError):
                    rules.skip_list()  # unreadable: never an empty skip list
                with redirect_stderr(io.StringIO()) as err:
                    self.assertNotEqual(0, cli.main(["plan-round", "scout250"]))
                self.assertIn("site file", err.getvalue())
                site.unlink()
                self.assertFalse(schedule.studio_only("client"))
        # private skip repos (AGENT_RUN_SKIP_REPOS) join coordination/skip.txt
        with mock.patch.dict(os.environ, {"AGENT_RUN_SKIP_REPOS": "Client, client-ios"}):
            self.assertTrue({"client", "client-ios", "matters"} <= rules.skip_list())
        self.assertNotIn("client", rules.skip_list())
        # a second plan of the same round creates nothing: the repos now have open runs
        again, skipped2 = schedule.plan_round(self.client, "scout250")
        self.assertEqual([], again)
        self.assertEqual(4, len(skipped2))

    def test_plan_round_requires_complete_occupancy(self):
        self.st.add_run(name="scout7", kind="scout", state="finished",
                        report="```bundles\nbusy\tA\nfree\tB\n```")
        first = runs_page([{"name": "one", "repo": "ephes/other"}], 2, "c1")
        last = runs_page([{"name": "two", "repo": "ephes/busy"}], 2)
        for pages in ([first, first], [dict(first, next_cursor=None)]):
            with self.subTest(pages=pages), mock.patch.object(
                self.client, "call", side_effect=[{"run": self.st.runs["scout7"]}, *pages]
            ) as call, mock.patch.object(self.client, "create_run") as create:
                with self.assertRaises(api.Unreachable):
                    schedule.plan_round(self.client, "scout7")
                create.assert_not_called()
                self.assertEqual(len(pages) + 1, call.call_count)
        real_call = self.client.call

        def paged(method, path, payload=None):
            if path.startswith("/api/runs?kind=implement&state=queued"):
                return last if "&cursor=c1" in path else first
            return real_call(method, path, payload)

        with mock.patch.object(self.client, "call", side_effect=paged):
            created, skipped = schedule.plan_round(self.client, "scout7")
        self.assertEqual(["impl-r7-free"], created)
        self.assertEqual(["busy (open implement run or handoff)"], skipped)

    def test_plan_round_released_blocked_run_frees_repo(self):
        self.st.add_run(name="scout8", kind="scout", state="finished",
                        report="```bundles\ndemo\tA\n```")
        previous = self.st.add_run(name="impl-r7-demo", kind="implement", repo="ephes/demo",
                                   state="finished", handoff_state="blocked")
        self.assertEqual(([], ["demo (open implement run or handoff)"]),
                         schedule.plan_round(self.client, "scout8"))
        previous["cleanup"] = "released"
        self.assertEqual((["impl-r8-demo"], []), schedule.plan_round(self.client, "scout8"))

    def test_scheduler_acts_only_on_complete_queue(self):
        first = runs_page([{"name": "one"}], 2, "c1")
        last = runs_page([{"name": "two"}], 2)
        empty = runs_page([], 0)
        prefix = [{"flags": []}, empty, empty]  # flags, stored handoffs, queued clerks
        with mock.patch.object(ticks, "spawn") as spawn:
            for pages in ([first, first], [dict(first, next_cursor=None)]):
                with self.subTest(pages=pages), mock.patch.object(
                    self.client, "call", side_effect=prefix + pages
                ), self.assertRaises(api.Unreachable):
                    schedule.schedule(self.client, host="studio")
                spawn.assert_not_called()
            with mock.patch.object(self.client, "call", side_effect=prefix + [first, last]):
                done = schedule.schedule(self.client, host="studio")
            self.assertEqual(["one", "two"], done["spawned"])

    def test_named_rounds_share_a_repo(self):
        names = ["scout-ak-1211-day", "scout-al-1211-day"]
        for scout, rank in zip(names, ["AK1", "AL1"]):
            self.st.add_run(name=scout, kind="scout", state="finished", report="See workspace")
            base = store.workspaces() / f"ws-{scout}"
            base.mkdir(parents=True)
            (base / "scout-round1211.md").write_text("wrong round")
            (base / f"{scout}.md").write_text(
                f"| Rang | Repo und Ziel | Aufwand |\n|---|---|---|\n"
                f"| {rank} | demo · Fix | 3 h |\n\n| 2 | other / Noise | ignored |")
        planned, skipped = schedule.plan_round(self.client, names[0], dry_run=True)
        self.assertEqual(1, len(planned))
        self.assertEqual([], skipped)
        self.assertNotIn(planned[0], self.st.runs)
        self.assertEqual((planned, []), schedule.plan_round(self.client, names[0]))
        first = self.st.runs[planned[0]]
        self.assertIn("AK1 (Fix)", first["brief"])
        self.assertIn(f"{names[0]}.md", first["brief"])
        self.assertEqual([], schedule.plan_round(self.client, names[1])[0])
        first.update(state="finished", handoff_state="stored")
        self.assertEqual([], schedule.plan_round(self.client, names[1])[0])
        first["handoff_state"] = "integrated"
        with mock.patch.object(self.client, "create_run", wraps=self.client.create_run) as create:
            self.assertEqual([], schedule.plan_round(self.client, names[0])[0])
            create.assert_not_called()
        second, skipped = schedule.plan_round(self.client, names[1])
        self.assertEqual(1, len(second))
        self.assertNotEqual(planned, second)
        self.assertIn("AL1 (Fix)", self.st.runs[second[0]]["brief"])

    def test_named_run_length_keeps_clerk_and_long_scouts_distinct(self):
        scout = "scout-" + "x" * 143
        first = schedule.implement_name(scout + "a", None, "demo")
        second = schedule.implement_name(scout + "b", None, "demo")
        self.assertNotEqual(first, second)
        self.assertEqual(150, len("merge-" + first))

    def test_invalid_or_ambiguous_round_reports(self):
        header = "| Rang | Repo und Ziel |\n|---|---|\n"
        row = "| AK1 | demo · First |\n"
        for report in ("no bundle list", header, header + row * 2, (header + row) * 2,
                       header + row + "| AK2 | other |", "```bundles\ndemo\tA\nbad\n```",
                       "```bundles\n\n```", "```bundles\ndemo\tA\n",
                       "```bundles\ndemo\tA\n```\n" * 2):
            with self.subTest(report=report):
                self.st.add_run(name="scout-ak", kind="scout", state="finished", report=report)
                with self.assertRaises(ValueError):
                    schedule.plan_round(self.client, "scout-ak")
        self.assertEqual(["scout-ak"], list(self.st.runs))

    def test_workspace_bundles_block_precedes_table(self):
        scout = "scout-ak"
        self.st.add_run(name=scout, kind="scout", state="finished")
        base = store.workspaces() / f"ws-cx-{scout}"
        base.mkdir(parents=True)
        (base / f"{scout}.md").write_text(
            "| Rang | Repo und Ziel |\n|---|---|\n| AK1 | other · Fix |\n"
            "```bundles\ndemo\tAK2 Fix\n```\n")
        created, _ = schedule.plan_round(self.client, scout)
        self.assertEqual(["ephes/demo"], [self.st.runs[name]["repo"] for name in created])

    def test_parse_markdown_table(self):
        md = "| B01 — Title one | demo: slug-a → slug-b | 1 h |\n| 7 | other / Upload | s-c | 5 h |\n"
        self.assertEqual({"demo": ["B01 (Title one: slug-a → slug-b)"],
                          "other": ["B07 (Upload: s-c)"]}, schedule.parse_bundles(None, md))


class ApiTests(unittest.TestCase):
    def test_list_restarts_on_drift_with_original_filters(self):
        client = api.Client("https://example.org", "t")
        first = runs_page([{"name": "old"}], 2, "a+/=")
        for end in (runs_page([], 1), runs_page([], 2), runs_page([{"name": "old"}], 2)):
            with self.subTest(end=end), mock.patch.object(
                client, "call", side_effect=[first, end, runs_page([{"name": "new"}], 1)]
            ) as call:
                self.assertEqual([{"name": "new"}], client.list_runs(active=1))
                self.assertEqual([mock.call("GET", "/api/runs?active=1"),
                                  mock.call("GET", "/api/runs?active=1&cursor=a%2B%2F%3D"),
                                  mock.call("GET", "/api/runs?active=1")], call.call_args_list)

    def test_list_refuses_persistent_drift_limit_and_invalid_pages(self):
        client = api.Client("https://example.org", "t")
        short = runs_page([], 1)
        first = runs_page([{"name": "a"}], 3, "c1")
        for pages, error in (([short, short], "count"), ([first, runs_page([{"name": "b"}], 3, "c2")], "limit"),
                             ([None], "page"), ([dict(first, count=True)], "count"),
                             ([dict(first, truncated=1)], "flag"), ([dict(first, runs={})], "page"),
                             ([dict(first, truncated=False)], "cursor"), ([runs_page([{}], 1)], "run")):
            with self.subTest(pages=pages), mock.patch.object(client, "call", side_effect=pages), \
                    mock.patch.object(api, "MAX_RUN_PAGES", 2), self.assertRaisesRegex(api.Unreachable, error):
                client.list_runs()

    def test_partial_download_cleanup(self):
        client = api.Client("https://example.org", "t")
        with tempfile.TemporaryDirectory() as directory:
            dest = Path(directory) / "download"
            for last_read, error in [(ConnectionResetError(), api.DownloadInterrupted),
                                     (http.client.IncompleteRead(b""), api.DownloadInterrupted),
                                     (b"too large", ValueError)]:
                with self.subTest(last_read=last_read):
                    response = mock.MagicMock(length=None)
                    response.read.side_effect = [b"abc", last_read]
                    with mock.patch.object(client, "_request", return_value=response), \
                            mock.patch.object(api, "MAX_BUNDLE", 3), self.assertRaises(error):
                        client.download_bundle("test", "attempt", dest)
                    self.assertFalse(dest.exists())

    def test_token_only_over_https_or_loopback(self):
        with self.assertRaises(ValueError):
            api.Client("http://example.org", "t")
        api.Client("https://example.org", "t")
        api.Client("http://127.0.0.1:1", "t")

    def test_env_file(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d, "env")
            f.write_text("export WORK_API_URL=https://w.example\nWORK_API_TOKEN='abc'\n")
            self.assertEqual(("https://w.example", "abc"),
                             api.config({"AGENT_RUN_ENV": str(f), "HOME": d}))

    def test_reader_prefers_the_coordinators_login(self):
        # A host's runner token can be limited to runs, so it may not read items.
        runner_env = "WORK_API_URL=https://runner.example\nWORK_API_TOKEN=runner\n"
        work_env = "WORK_API_URL=https://work.example\nWORK_API_TOKEN=coordinator\n"
        given = {"WORK_API_URL": "https://env.example", "WORK_API_TOKEN": "env"}
        for env, files, expected in (
                ({}, {"agent-run": runner_env, "work": work_env}, ("https://work.example", "coordinator")),
                ({}, {"agent-run": runner_env}, ("https://runner.example", "runner")),
                (given, {"agent-run": runner_env, "work": work_env}, ("https://env.example", "env"))):
            with self.subTest(expected=expected), tempfile.TemporaryDirectory() as home:
                for folder, text in files.items():
                    path = Path(home, ".config", folder, "env")
                    path.parent.mkdir(parents=True)
                    path.write_text(text)
                with mock.patch.dict(os.environ, {"HOME": home, **env}, clear=True):
                    client = api.reader()
                self.assertEqual(expected, (client.url, client.token))
                self.assertEqual(10, client.timeout)  # a start waits for it

    def test_retry_stops_at_deadline(self):
        calls = []

        def fail():
            calls.append(1)
            raise api.Unreachable("down")
        t = [0.0]
        with self.assertRaises(api.Unreachable):
            api.retry(fail, 10, 3, sleep=lambda s: t.__setitem__(0, t[0] + s), clock=lambda: t[0])
        self.assertEqual(4, len(calls))


class VibeTests(Base):
    """Workers as the agent account through the starter (tests/fake_starter.py stands in for the
    root-owned agent-run-vibe; no sudo)."""

    def setUp(self):
        super().setUp()
        self.starter_dir = self.tmp / "starter"
        extra = dict(AGENT_RUN_VIBE_STARTER=str(FAKE_STARTER), AGENT_RUN_VIBE_SUDO="",
                     FAKE_STARTER_DIR=str(self.starter_dir), AGENT_RUN_VIBE_TRIES="2",
                     AGENT_RUN_VIBE_RETRY="0.1", AGENT_RUN_PUBLIC_GIT_URL=f"file://{self.tmp}/remotes/{{repo}}.git")
        self.env.update(extra)
        os.environ.update(extra)
        self.st.dispatch = {"pool": "codex", "provider": "codex", "model": "gpt-6.2-sol",
                            "effort": "medium"}

    def calls(self):
        path = self.starter_dir / "calls"
        return path.read_text().split() if path.exists() else []

    def test_scout_runs_through_the_starter_and_comes_back_through_collect(self):
        argv_file = self.tmp / "argv"
        self.st.add_run(name="vs1", kind="scout", brief="FAKE: echo hi; sleep 1\nRead the README.\n")
        r = self.agent_run("vs1", "--run-as", "vibe", FAKE_ARGV_FILE=str(argv_file))
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("run-as=vibe profile=codex-scout", r.stderr)
        self.assertFalse(argv_file.exists())  # the owner's codex never ran
        adir = self.only_attempt("vs1")
        att = store.read_json(adir / "attempt.json")
        self.assertEqual("vibe", att["run_as"])
        job = json.loads((self.starter_dir / f"{adir.name}.cleaned" / "job.json").read_text())
        self.assertEqual({"attempt", "run", "profile", "model", "effort", "brief"}, set(job))
        self.assertEqual((adir.name, "vs1", "codex-scout", "gpt-6.2-sol", "medium"),
                         (job["attempt"], job["run"], job["profile"], job["model"], job["effort"]))
        self.assertIn("Runner note (run as vibe)", job["brief"])
        self.assertIn("Clock: this attempt started at", job["brief"])
        self.assertNotIn("# Codex rules (all runs)", job["brief"])  # paths the account cannot reach
        self.assertEqual(job["brief"], (adir / "brief.md").read_text())
        body = self.st.finish_bodies[-1]
        self.assertEqual("finished", body["state"])
        self.assertTrue(body["model_ran"])
        self.assertIn("final message as vibe (rc 0)", body["report"])
        self.assertIn('"thread.started"', (adir / "worker.log").read_text())
        calls = self.calls()
        self.assertEqual("start", calls[0])
        self.assertEqual(["status", "collect", "cleanup"], calls[-3:])
        # the heartbeat's CPU time comes from the starter's status (the fake says 7)
        self.assertTrue(self.st.attempts[att["attempt_id"]]["progress"].startswith("cpu=7 "))

    def test_a_claude_scout_names_the_starters_token_account(self):
        for name, pool, account in (("vc1", "claude", "claude-main"),
                                    ("vc2", "claude-katharina", "claude-katharina")):
            with self.subTest(pool=pool):
                self.st.dispatch = {"pool": pool, "provider": "claude", "model": "claude-opus-5-6", "effort": "",
                                    "run_as": "vibe"}
                self.st.add_run(name=name, kind="scout", brief="FAKE: true\nSearch the web.\n")
                r = self.agent_run(name, FAKE_GUARD_RC="3")  # Codex's quota guard has no say here
                self.assertEqual(0, r.returncode, r.stderr)
                self.assertIn(f"{pool} model=claude-opus-5-6 effort=medium run-as=vibe profile=claude-scout", r.stderr)
                aid = self.only_attempt(name).name
                job = json.loads((self.starter_dir / f"{aid}.cleaned" / "job.json").read_text())
                self.assertEqual(("claude-scout", account, "medium"), (job["profile"], job["account"], job["effort"]))
                self.assertIn("web search and page fetch", job["brief"])
                self.assertNotIn("Codex sandbox", job["brief"])

    def test_default_is_the_owner_and_dispatch_can_switch(self):
        argv_file = self.tmp / "argv"
        self.st.add_run(name="vs2", kind="scout", brief="FAKE: true\n")
        r = self.agent_run("vs2", FAKE_ARGV_FILE=str(argv_file))
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("workspace-write", argv_file.read_text())  # the owner's codex, as before
        self.assertEqual([], self.calls())
        self.st.dispatch = dict(self.st.dispatch, run_as="vibe")
        self.st.add_run(name="vs3", kind="scout", brief="FAKE: true\n")
        r = self.agent_run("vs3")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("start", self.calls())
        for n, value in enumerate(("root", "", False)):
            with self.subTest(run_as=value):
                self.st.dispatch = dict(self.st.dispatch, run_as=value)
                self.st.add_run(name=f"vs4-{n}", kind="scout", brief="FAKE: true\n")
                r = self.agent_run(f"vs4-{n}")
                self.assertEqual(2, r.returncode, r.stderr)
                self.assertFalse(self.st.finish_bodies[-1]["model_ran"])
        argv_file.unlink()
        self.st.dispatch = dict(self.st.dispatch, run_as=None)
        self.st.add_run(name="vs4-null", kind="scout", brief="FAKE: true\n")
        r = self.agent_run("vs4-null", FAKE_ARGV_FILE=str(argv_file))
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("workspace-write", argv_file.read_text())  # null: the owner

    def test_only_its_kinds_and_only_with_the_starter(self):
        for name, kind, dispatch, env, why in (
            ("vr1", "scout", {"pool": "claude-x", "provider": "claude"}, {}, "unknown pool"),
            ("vr2", "implement", {}, {}, "needs Claude and a repository"),
            ("vr3", "worker", {}, {}, "not a worker run"),
            ("vr4", "scout", {}, {"AGENT_RUN_VIBE_STARTER": str(self.tmp / "missing")}, "not installed"),
        ):
            with self.subTest(name=name):
                self.st.dispatch = dict({"pool": "codex", "provider": "codex", "model": "gpt-6.2-sol",
                                         "effort": "medium"}, **dispatch)
                self.st.add_run(name=name, kind=kind, brief="FAKE: true\n", parent="x", repo="ephes/demo",
                                run_as="vibe")
                r = self.agent_run(name, "--run-as", "vibe", **env)
                self.assertEqual(2, r.returncode, r.stderr)
                body = self.st.finish_bodies[-1]
                self.assertFalse(body["model_ran"])
                self.assertIn(why, body["report"])
        self.assertEqual([], self.calls())

    def commits(self, name, change="echo w > w.txt", **meta):
        """What the starter hands back for run ``name``: a clone of ephes/demo with one commit."""
        clone = self.tmp / f"worker-{name}"
        if not (self.tmp / "remotes").exists():
            self.remote()
        git("clone", "-q", str(self.tmp / "remotes/ephes/demo.git"), str(clone))
        base = git("rev-parse", "HEAD", cwd=clone)
        git("switch", "-q", "-c", f"impl/{name}", cwd=clone)
        subprocess.run(["sh", "-c", change], cwd=clone, check=True, env=self.env)
        git("add", "-A", cwd=clone)
        git("commit", "-qm", "work", cwd=clone)
        bundle = self.tmp / f"{name}.bundle"
        git("bundle", "create", "-q", str(bundle), f"refs/heads/impl/{name}", f"^{base}", cwd=clone)
        out = {"state": "bundle", "head": git("rev-parse", "HEAD", cwd=clone), "base": base, "clean": True,
               "branch": f"impl/{name}", "data": base64.b64encode(bundle.read_bytes()).decode(), **meta}
        path = self.tmp / f"{name}.json"
        path.write_text(json.dumps({k: v for k, v in out.items() if v is not None}))
        return out["head"], str(path)

    def vibe_implement(self, name, bundle, **env):
        self.st.dispatch = {"pool": "claude", "provider": "claude", "model": "claude-opus-5-6", "effort": "high",
                            "run_as": "vibe"}
        self.st.add_run(name=name, kind="implement", repo="ephes/demo", run_as="vibe", brief="FAKE: true\nAdd w.\n")
        r = self.agent_run(name, FAKE_STARTER_BUNDLE=bundle, **env)
        return r, self.st.finish_bodies[-1]

    def test_an_implementation_hands_its_commits_to_the_clerk(self):
        head, bundle = self.commits("vi1")
        r, body = self.vibe_implement("vi1", bundle)
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("run-as=vibe profile=claude-code", r.stderr)
        self.assertEqual({"kind": "bundle", "fetched_head": head}, body["handoff"])
        aid = self.only_attempt("vi1").name
        job = json.loads((self.starter_dir / f"{aid}.cleaned" / "job.json").read_text())
        self.assertEqual(("claude-code", "ephes/demo", "claude-main"), (job["profile"], job["repo"], job["account"]))
        self.assertEqual({"name", "email"}, set(job["author"]))
        self.assertNotIn("base", job)
        self.assertIn("current branch `impl/vi1`", job["brief"])
        # the clerk that takes it over is told whose commits these are
        self.st.dispatch = {"pool": "claude", "provider": "claude", "model": "claude-opus-5-6", "effort": "high"}
        self.st.add_run(name="merge-vi1", kind="clerk", parent="vi1", repo="ephes/demo", integrates=True,
                        brief="FAKE: true\n")
        self.agent_run("merge-vi1")
        self.assertIn("treat them as a stranger's", (self.only_attempt("merge-vi1") / "brief.md").read_text())

    def test_what_does_not_hold_blocks_the_handoff(self):
        for name, change, meta, why in (
                ("vb1", "ln -s /etc/hosts w", {}, "symbolic link w"),
                ("vb2", "mkdir -p .github/workflows; echo x > .github/workflows/a.yml", {}, ".github/workflows/a.yml"),
                ("vb3", "echo w > w", {"head": "0" * 40}, "another head"),
                ("vb4", "echo ghp_abcdefghijklmnopqrstuvwxyz0123 > w", {}, "secret check"),
                ("vb5", "echo w > w", {"state": "none", "data": None, "clean": False}, "uncommitted changes"),
                ("vb6", "echo w > w", {"state": "failed", "data": None, "reason": "too large"}, "too large"),
                ("vb7", "echo w > w", {"data": base64.b64encode(b"nonsense").decode()}, "did not pass the checks")):
            with self.subTest(name=name):
                r, body = self.vibe_implement(name, self.commits(name, change, **meta)[1])
                self.assertEqual("blocked", body["handoff"]["kind"], r.stderr)
                self.assertIn(why, body["handoff"]["reason"])
        r, body = self.vibe_implement("vb8", self.commits("vb8", state="none", data=None)[1])
        self.assertEqual({"kind": "none", "worktree_clean": True}, body["handoff"], r.stderr)

    def test_commits_the_starter_could_not_hand_over_keep_the_workspace(self):
        _, lost = self.commits("vk1", state="failed", data=None, reason="the commits are larger than 9 bytes")
        for name, brief, state in (("vk1", "FAKE: true\n", "finished"), ("vk2", "FAKE: exit 3\n", "failed")):
            with self.subTest(state=state):
                self.st.dispatch = {"pool": "claude", "provider": "claude", "model": "claude-opus-5-6", "run_as": "vibe"}
                self.st.add_run(name=name, kind="implement", repo="ephes/demo", run_as="vibe", brief=brief)
                self.agent_run(name, FAKE_STARTER_BUNDLE=lost)
                aid, body = self.only_attempt(name).name, self.st.finish_bodies[-1]
                self.assertTrue((self.starter_dir / aid).is_dir())  # the only copy of the commits
                self.assertNotIn("cleanup", self.calls())
                self.assertEqual(state, body["state"])
                self.assertIn("final message as vibe", body["report"])
                for part in ("larger than 9 bytes", f"ws-{name}-{aid[:8]}", f"echo {aid} | sudo -n", "cleanup`"):
                    self.assertIn(part, body["report"])

    def test_commits_of_a_failed_run_are_kept_but_not_handed_off(self):
        _, bundle = self.commits("vf1")
        self.st.dispatch = {"pool": "claude", "provider": "claude", "model": "claude-opus-5-6", "run_as": "vibe"}
        self.st.add_run(name="vf1", kind="implement", repo="ephes/demo", run_as="vibe", brief="FAKE: exit 3\n")
        self.agent_run("vf1", FAKE_STARTER_BUNDLE=bundle)
        body = self.st.finish_bodies[-1]
        self.assertEqual("failed", body["state"])
        self.assertNotIn("handoff", body)
        self.assertIn("not handed off", body["report"])
        self.assertTrue((self.only_attempt("vf1") / vibe.BUNDLE).exists())

    def test_a_scout_with_a_repository_reads_a_clone(self):
        self.st.dispatch = {"pool": "claude", "provider": "claude", "model": "claude-opus-5-6", "run_as": "vibe"}
        self.remote(), self.remote("django-cast")
        for name, kind, repo, base in (("vq1", "scout", "ephes/django-cast", "develop"),
                                       ("vq2", "review", "ephes/demo", None)):
            with self.subTest(kind=kind):
                self.st.add_run(name=name, kind=kind, repo=repo, brief="FAKE: true\n")
                r = self.agent_run(name)
                self.assertEqual(0, r.returncode, r.stderr)
                aid = self.only_attempt(name).name
                job = json.loads((self.starter_dir / f"{aid}.cleaned" / "job.json").read_text())
                self.assertEqual(("claude-code", repo, base), (job["profile"], job["repo"], job.get("base")))
                self.assertNotIn("author", job)
                self.assertIn("read-only task", job["brief"])

    def test_the_code_of_a_private_repository_goes_along_with_the_job(self):
        self.remote()
        self.st.dispatch = {"pool": "claude", "provider": "claude", "model": "claude-opus-5-6", "run_as": "vibe"}
        self.st.add_run(name="vp1", kind="scout", repo="ephes/demo", brief="FAKE: true\n")
        r = self.agent_run("vp1", AGENT_RUN_PUBLIC_GIT_URL=f"file://{self.tmp}/nowhere/{{repo}}.git")
        self.assertEqual(0, r.returncode, r.stderr)
        adir = self.only_attempt("vp1")
        got = self.starter_dir / f"{adir.name}.cleaned"
        job = json.loads((got / "job.json").read_text())
        self.assertEqual("main", job["base"])
        self.assertEqual((got / "source").stat().st_size, job["source"])
        clone = self.tmp / "arrived"
        git("clone", "-q", "-b", "main", str(got / "source"), str(clone))
        self.assertEqual("hello\n", (clone / "README").read_text())
        self.assertEqual(job, json.loads((adir / "vibe-start.json").read_text()))  # the code is not kept here
        self.assertFalse((adir / vibe.SOURCE).exists())
        # nothing starts when the owner cannot read it either
        self.st.add_run(name="vp2", kind="scout", repo="ephes/gone", brief="FAKE: true\n")
        r = self.agent_run("vp2")
        self.assertEqual(2, r.returncode)
        self.assertFalse(self.st.finish_bodies[-1]["model_ran"])
        self.assertIn("could not fetch ephes/gone", self.st.finish_bodies[-1]["report"])
        # a start that fails half way leaves no code behind
        self.st.add_run(name="vp3", kind="scout", repo="ephes/demo", brief="FAKE: true\n")
        r = self.agent_run("vp3", AGENT_RUN_PUBLIC_GIT_URL=f"file://{self.tmp}/nowhere/{{repo}}.git",
                           FAKE_STARTER_REFUSE="65")
        self.assertEqual(1, r.returncode)
        self.assertNotIn(b"PACK", (self.only_attempt("vp3") / vibe.JOB).read_bytes())

    def test_a_run_that_integrates_is_refused(self):
        self.st.dispatch = {"pool": "claude", "provider": "claude", "model": "claude-opus-5-6", "run_as": "vibe"}
        self.st.add_run(name="vg1", kind="implement", repo="ephes/demo", integrates=True, brief="FAKE: true\n")
        self.assertEqual(2, self.agent_run("vg1").returncode)
        # its clerk could not tell whose commits it gets
        self.st.dispatch = {"pool": "claude", "provider": "claude", "model": "claude-opus-5-6"}
        self.st.add_run(name="vg2", kind="implement", repo="ephes/demo", brief="FAKE: true\n")
        r = self.agent_run("vg2", "--run-as", "vibe")
        self.assertEqual(2, r.returncode)
        self.assertIn("must be created with --run-as vibe", r.stderr)
        self.assertEqual([], self.calls())

    def test_a_refused_job_ran_no_model(self):
        self.st.add_run(name="vs5", kind="scout", brief="FAKE: true\n")
        r = self.agent_run("vs5", "--run-as", "vibe", FAKE_STARTER_REFUSE="65")
        self.assertEqual(1, r.returncode, r.stderr)
        body = self.st.finish_bodies[-1]
        self.assertEqual("failed", body["state"])
        self.assertFalse(body["model_ran"])
        self.assertIn("fake refusal", body["report"])
        self.assertNotIn("collect", self.calls())

    def test_quota_guard_still_runs_first(self):
        self.st.add_run(name="vs6", kind="scout", brief="FAKE: true\n")
        r = self.agent_run("vs6", "--run-as", "vibe", FAKE_GUARD_RC="3")
        self.assertEqual(3, r.returncode, r.stderr)
        self.assertEqual([], self.calls())

    def test_cancel_goes_through_the_starters_stop(self):
        self.st.add_run(name="vs7", kind="scout", brief="FAKE: sleep 60\n")
        self.st.cancel.add("vs7")
        t = time.time()
        r = self.agent_run("vs7", "--run-as", "vibe")
        self.assertLess(time.time() - t, 30)
        self.assertEqual(1, r.returncode, r.stderr)
        self.assertEqual("cancelled", self.st.finish_bodies[-1]["state"])
        self.assertIn("stop", self.calls())
        self.assertEqual("cleanup", self.calls()[-1])

    def test_an_unreadable_status_counts_as_ran_and_keeps_the_workspace(self):
        self.st.add_run(name="vs8", kind="scout", brief="FAKE: true\n")
        r = self.agent_run("vs8", "--run-as", "vibe", FAKE_STARTER_FAIL="status")
        body = self.st.finish_bodies[-1]
        self.assertTrue(body["model_ran"], r.stderr)
        self.assertEqual("failed", body["state"])  # the message stays with the starter
        self.assertIn("could not be collected", body["report"])
        self.assertNotIn("collect", self.calls())
        self.assertNotIn("cleanup", self.calls())

    def test_a_failed_collect_keeps_the_workspace(self):
        self.st.add_run(name="vs9", kind="scout", brief="FAKE: true\n")
        r = self.agent_run("vs9", "--run-as", "vibe", FAKE_STARTER_FAIL="collect")
        self.assertTrue(self.st.finish_bodies[-1]["model_ran"])
        self.assertEqual("failed", self.st.finish_bodies[-1]["state"])
        self.assertIn("final message not collected", r.stderr)
        self.assertEqual(2, self.calls().count("collect"))  # tried again
        self.assertNotIn("cleanup", self.calls())

    def dead_vibe_attempt(self, name, report=None):
        aid = "2" * 8 + "-0000-4000-8000-" + "2" * 12
        self.st.add_run(name=name, state="running", current_attempt=aid)
        self.st.attempts[aid] = {"attempt_id": aid, "run": name, "state": "running", "pool": "codex",
                                 "result": None}
        (self.starter_dir / aid).mkdir(parents=True)
        (self.starter_dir / aid / "record.json").write_text(json.dumps(
            {"state": "exited", "pgid": dead_pgid(), "worker_started": True, "exit": 0}))
        (self.starter_dir / aid / "report.out").write_text("scout report from vibe\n")
        adir = store.attempt_dir(name, aid)
        dead = subprocess.Popen(["true"])
        dead.wait()
        store.write_json(adir / "attempt.json", {
            "name": name, "attempt_id": aid, "host": "studio", "runner_pid": dead.pid,
            "runner_start": "Thu Jan 1 00:00:00 1970", "created_at": store.iso(), "phase": "running",
            "pgid": dead_pgid(), "run": {"name": name, "kind": "scout"}, "run_as": "vibe"})
        (adir / "worker.log").write_text("{}\n")
        if report is not None:
            (adir / "report.out").write_text(report)
        return adir

    def test_dead_runner_keeps_the_report_it_already_collected(self):
        adir = self.dead_vibe_attempt("vd2", report="kept by the runner\n")
        store.write_json(adir / vibe.COLLECTED, {"at": store.iso()})
        ticks.deliver(self.client, start_assigned=False)
        self.assertIn("kept by the runner", self.st.finish_bodies[-1]["report"])
        self.assertEqual(["cleanup"], self.calls())
        self.assertTrue((adir / "delivered.json").exists())

    def test_dead_runner_names_the_commits_it_saved(self):
        adir = self.dead_vibe_attempt("vd7", report="done\n")
        store.write_json(adir / vibe.COLLECTED, {"at": store.iso()})
        (adir / vibe.BUNDLE).write_bytes(b"bundle")
        ticks.deliver(self.client, start_assigned=False)
        self.assertIn(f"its commits are in {adir / vibe.BUNDLE}", self.st.finish_bodies[-1]["report"])

    def test_dead_runner_keeps_a_workspace_with_commits_that_did_not_come_back(self):
        _, lost = self.commits("vd8", state="failed", data=None, reason="TimeoutExpired")
        for collected in (False, True):  # before and after the runner had the message
            with self.subTest(collected=collected), mock.patch.dict(os.environ, FAKE_STARTER_BUNDLE=lost):
                adir = self.dead_vibe_attempt(f"vd8{collected:d}", report="done\n")
                if collected:
                    store.write_json(adir / vibe.COLLECTED, {"at": store.iso()})
                    store.write_json(adir / vibe.BUNDLE_META, {"state": "failed", "reason": "TimeoutExpired"})
                ticks.deliver(self.client, start_assigned=False)
                self.assertIn("commits did not come back (TimeoutExpired)", self.st.finish_bodies[-1]["report"])
                self.assertNotIn("cleanup", self.calls())
                shutil.rmtree(self.starter_dir)

    def test_a_start_as_vibe_that_was_put_off_stays_vibe(self):
        self.st.add_run(name="vb1", kind="scout")
        self.st.block = "quota: no admissible pool"
        self.assertEqual(runner.EX_BUSY, runner.run_attempt("vb1", self.client, run_as="vibe"))
        with mock.patch.object(ticks.subprocess, "Popen") as popen:
            ticks.spawn("vb1")
        self.assertEqual(["vb1", "--run-as", "vibe"], popen.call_args.args[0][2:])
        self.st.block = None
        self.assertEqual(0, self.agent_run("vb1").returncode)  # a plain start settles the request
        with mock.patch.object(ticks.subprocess, "Popen") as popen:
            ticks.spawn("vb1")
        self.assertEqual(["vb1"], popen.call_args.args[0][2:])

    def test_resync_keeps_the_account(self):
        self.assertEqual("vibe", ticks.create_fields({"name": "x", "run_as": "vibe"})["run_as"])

    def test_a_scout_without_its_repository_is_told_so(self):
        note = launch.vibe_note({"name": "x", "kind": "scout", "repo": "ephes/demo"}, "codex", None)
        self.assertIn("ephes/demo is not in your workspace", note)
        self.assertNotIn("not in your workspace", launch.vibe_note({"name": "x", "kind": "scout"}, "codex", None))

    def test_dead_runner_without_the_marker_collects_again(self):
        adir = self.dead_vibe_attempt("vd5", report="half a rep")  # cut off before the marker
        ticks.deliver(self.client, start_assigned=False)
        self.assertIn("scout report from vibe", self.st.finish_bodies[-1]["report"])
        self.assertTrue((adir / vibe.COLLECTED).exists())

    def test_dead_runner_after_a_refused_job_ran_no_model(self):
        adir = self.dead_vibe_attempt("vd6")
        shutil.rmtree(self.starter_dir / adir.name)  # the starter never kept the attempt
        ticks.deliver(self.client, start_assigned=False)
        body = self.st.finish_bodies[-1]
        self.assertFalse(body["model_ran"])
        self.assertIn("refused the job", body["report"])

    def test_collect_answers_of_another_shape_are_errors(self):
        for raw, ok in ((b'{"files": null}', False), (b'{"files": {"report.out": {"text": 1}}}', False),
                        (b'{"files": {"report.out": {"skipped": "missing", "truncated": true}}}', False),
                        (b'{"files": ' * 5000 + b'1' + b'}' * 5000, False),
                        (b'{"files": {"report.out": {"text": "x"}}}', False), (b'[]', False),
                        (b'{"files": {}}', ""), (b'{"files": {"report.out": {"skipped": "missing"}}}', ""),
                        (b'{"files": {"report.out": {"text": "r", "truncated": false}}}', "r")):
            with self.subTest(raw=raw), mock.patch.object(vibe, "call", return_value=raw):
                if ok is False:
                    with self.assertRaises(vibe.StarterError):
                        vibe.collect("a")
                else:
                    self.assertEqual(ok, vibe.collect("a"))

    def test_retry_settings_fall_back_and_never_reach_zero(self):
        with mock.patch.dict(os.environ, {"X_TRIES": "0", "X_BAD": "many"}):
            self.assertEqual(1, vibe._setting("X_TRIES", "3", int, 1))
            self.assertEqual(3, vibe._setting("X_BAD", "3", int, 1))
        for bad in ("inf", "1e999", "nan"):
            with mock.patch.dict(os.environ, {"X_RETRY": bad}):
                self.assertEqual(10.0, vibe._setting("X_RETRY", "10", float, 0.0))

    def test_a_full_disk_keeps_a_dead_vibe_attempt_pending(self):
        adir = self.dead_vibe_attempt("vd7", report="kept\n")
        store.write_json(adir / vibe.COLLECTED, {"at": store.iso()})
        with mock.patch.object(ticks, "dead_attempt_result", side_effect=OSError("no space")):
            ticks.deliver(self.client, start_assigned=False)  # no exception escapes the tick
        self.assertEqual([], self.st.finish_bodies)
        self.assertFalse((adir / "delivered.json").exists())

    def test_an_unexpected_starter_state_is_unreadable(self):
        adir = self.tmp / "state" / "x" / ("3" * 8 + "-0000-4000-8000-" + "3" * 12)
        adir.mkdir(parents=True)
        with mock.patch.object(vibe, "status_or_raise", return_value={"state": "exitted"}):
            self.assertEqual("unreadable", vibe.secure_report(adir)[0])
        self.assertFalse((adir / vibe.COLLECTED).exists())

    def test_dead_runner_writes_the_report_before_a_cleanup_that_fails(self):
        os.environ["FAKE_STARTER_FAIL"] = "cleanup"
        adir = self.dead_vibe_attempt("vd3")
        ticks.deliver(self.client, start_assigned=False)
        self.assertIn("scout report from vibe", (adir / "report.out").read_text())
        self.assertIn("scout report from vibe", self.st.finish_bodies[-1]["report"])

    def test_dead_runner_waits_while_the_starter_runs_or_cannot_hand_over(self):
        for flag, value in (("FAKE_STARTER_RUNNING", "1"), ("FAKE_STARTER_FAIL", "collect"),
                            ("FAKE_STARTER_FAIL", "status")):
            with self.subTest(flag=flag, value=value):
                os.environ[flag] = value
                try:
                    adir = self.dead_vibe_attempt(f"vd4-{value}")
                    ticks.deliver(self.client, start_assigned=False)
                    self.assertEqual([], self.st.finish_bodies)
                    self.assertFalse((adir / "delivered.json").exists())
                    self.assertNotIn("cleanup", self.calls())
                finally:
                    del os.environ[flag]
                    shutil.rmtree(self.starter_dir)

    def test_dead_runner_collects_and_cleans_up(self):
        adir = self.dead_vibe_attempt("vd1")
        (adir / vibe.JOB).write_bytes(b'{"source": 4}\nPACK')
        (adir / vibe.SOURCE).write_bytes(b"PACK")
        ticks.deliver(self.client, start_assigned=False)
        body = self.st.finish_bodies[-1]
        self.assertEqual("unknown", body["state"])
        self.assertIn("scout report from vibe", body["report"])
        self.assertIn("scout report from vibe", (adir / "report.out").read_text())
        self.assertEqual(["status", "collect", "cleanup"], self.calls())
        self.assertEqual(b'{"source": 4}\n', (adir / vibe.JOB).read_bytes())  # no copy of the code stays
        self.assertFalse((adir / vibe.SOURCE).exists())


if __name__ == "__main__":
    unittest.main()
