import json
import os
import shutil
import signal
import subprocess
import sys
import time
import unittest

from codex_review_loop import env as env_mod
from codex_review_loop._shared import ledger as ledger_mod
from codex_review_loop import cli
from tests.helpers import BIN, FAKE, RepoFixture



def git_only_path(root):
    """A PATH that finds git, so the bundle builds, but no codex."""
    directory = os.path.join(root, "git-only-bin")
    os.makedirs(directory, exist_ok=True)
    link = os.path.join(directory, "git")
    if not os.path.exists(link):
        os.symlink(shutil.which("git"), link)
    return directory



def interrupting_copy_builder(workspace, where, root):
    """Patches that send this process SIGTERM at one point of building the
    copy: right after its root exists, right after the clone, or right after
    create_copy returned."""
    import contextlib
    from unittest import mock as _mock
    real_mkdir, real_run, real_create = (workspace.os.mkdir, workspace._run,
                                         workspace.create_copy)

    def mkdir(path, *a, **kw):
        real_mkdir(path, *a, **kw)
        if where == "mkdir" and os.path.realpath(path) == os.path.realpath(root):
            os.kill(os.getpid(), signal.SIGTERM)

    def run(repo, *args, **kw):
        out = real_run(repo, *args, **kw)
        if where == "clone" and "clone" in args:
            os.kill(os.getpid(), signal.SIGTERM)
        return out

    def create(*a, **kw):
        copy = real_create(*a, **kw)
        if where == "return":
            os.kill(os.getpid(), signal.SIGTERM)
        return copy
    stack = contextlib.ExitStack()
    stack.enter_context(_mock.patch.object(workspace.os, "mkdir", mkdir))
    stack.enter_context(_mock.patch.object(workspace, "_run", run))
    stack.enter_context(_mock.patch.object(workspace, "create_copy", create))
    return stack


class TestCliVerdicts(unittest.TestCase):
    def setUp(self):
        self.fx = RepoFixture()

    def tearDown(self):
        self.fx.cleanup()

    def test_clean_exits_zero_and_records_the_proven_model(self):
        proc, result, _ = self.fx.run("clean")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("REVIEW: CLEAN", proc.stdout)
        self.assertEqual(result["state"], "CLEAN")
        self.assertEqual(result["observed_models"], ["gpt-6.3-astra"])
        self.assertEqual(result["observed_efforts"], ["high"])
        self.assertIsNone(result["failure_kind"])

    def test_medium_effort_is_passed_through_and_proven(self):
        proc, result, _ = self.fx.run("clean", "--effort", "medium")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("effort=medium", proc.stdout)
        with open(os.path.join(self.fx.home, "last-argv.json")) as fh:
            self.assertIn('model_reasoning_effort="medium"', json.load(fh))
        self.assertEqual(result["effort"], "medium")
        self.assertEqual(result["observed_efforts"], ["medium"])

    def test_issues_exits_one_with_items(self):
        proc, result, _ = self.fx.run("issues")
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertEqual(result["items"], [
            {"severity": "Warning", "path": "a.py", "message": "tidy this"}])

    def test_prompt_arrives_on_stdin_never_in_argv(self):
        proc, _, _ = self.fx.run("clean")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        with open(os.path.join(self.fx.home, "last-argv.json")) as fh:
            argv = json.load(fh)
        with open(os.path.join(self.fx.home, "last-stdin.txt")) as fh:
            stdin = fh.read()
        self.assertEqual(argv[-1], "-")
        self.assertIn("review-bundle.md", stdin)
        self.assertNotIn(stdin.strip(), " ".join(argv))
        self.assertEqual(argv[argv.index("-m") + 1], "gpt-6.3-astra")

    def test_inherited_codex_home_is_not_used(self):
        stray = os.path.join(self.fx.root, "stray-home")
        os.makedirs(stray)
        proc, result, _ = self.fx.run("clean", env_extra={"CODEX_HOME": stray})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(os.listdir(stray), [])
        self.assertTrue(result["session_record"].startswith(self.fx.home))


class TestCliFailsClosed(unittest.TestCase):
    """Every way the run can go wrong ends in a failed state and exit 2,
    never in a verdict."""

    def setUp(self):
        self.fx = RepoFixture()

    def tearDown(self):
        self.fx.cleanup()

    def assertFailed(self, mode, state, kind, *extra, **kw):
        proc, result, run_dir = self.fx.run(mode, *extra, **kw)
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        self.assertEqual(result["state"], state, result.get("error"))
        self.assertEqual(result["failure_kind"], kind, result.get("error"))
        self.assertEqual(result["items"], [])
        self.assertIsNone(result["baseline_commit"])
        return result, run_dir

    def test_another_model_is_invalid(self):
        result, _ = self.assertFailed("wrong_model", "INVALID", "model_mismatch")
        self.assertIn("gpt-6.2-astra", result["error"])

    def test_another_effort_is_invalid(self):
        self.assertFailed("wrong_effort", "INVALID", "model_mismatch")

    def test_another_effort_than_asked_for_is_invalid(self):
        # The record says low; asking for high does not widen what passes.
        result, _ = self.assertFailed("wrong_effort", "INVALID", "model_mismatch",
                                      "--effort", "high")
        self.assertIn("not high", result["error"])

    def test_production_argv_runs_under_approval_policy_never(self):
        # The fake plays Codex 0.176.0: only an `approval_policy` override
        # inside `exec` reaches the session; the old global `-a never` left
        # it `untrusted`.
        proc, result, _ = self.fx.run("clean")
        self.assertEqual(result["state"], "CLEAN", result.get("error"))
        self.assertEqual(result["observed_approval_policies"], ["never"])

    def test_another_approval_policy_is_invalid_not_issues(self):
        result, _ = self.assertFailed("approval_prompt", "INVALID",
                                      "approval_policy")
        self.assertIn("approval policy on-request, not never", result["error"])
        self.assertEqual(result["observed_approval_policies"], ["on-request"])

    def test_a_model_reroute_is_invalid(self):
        self.assertFailed("reroute", "INVALID", "model_mismatch")

    def test_the_word_reroute_in_tool_output_is_not_a_reroute(self):
        # Every fake record carries it inside an exec call's input.
        proc, result, _ = self.fx.run("clean")
        self.assertEqual(result["state"], "CLEAN", result.get("error"))

    def test_a_missing_session_record_is_invalid(self):
        self.assertFailed("no_record", "INVALID", "model_unproven")

    def test_a_record_without_a_turn_is_invalid(self):
        self.assertFailed("no_turn_context", "INVALID", "model_unproven")

    def test_delegation_in_the_record_is_invalid(self):
        result, _ = self.assertFailed("spawn_record", "INVALID", "forbidden_tool")
        self.assertIn("collaboration.spawn_agent", result["forbidden_tool_uses"])

    def test_delegation_in_the_stream_is_invalid(self):
        self.assertFailed("spawn_stream", "INVALID", "forbidden_tool")

    def test_an_unlisted_tool_is_invalid(self):
        self.assertFailed("unlisted_tool", "INVALID", "forbidden_tool")

    def test_a_subagent_record_is_invalid(self):
        self.assertFailed("subagent_meta", "INVALID", "forbidden_tool")

    def test_capacity_is_a_provider_error(self):
        result, _ = self.assertFailed("capacity", "PROVIDER_ERROR", "provider")
        self.assertIn("capacity", result["error"])

    def test_an_error_exit_without_a_turn_is_a_provider_error(self):
        self.assertFailed("error_exit", "PROVIDER_ERROR", "provider")

    def test_a_crash_is_crashed(self):
        self.assertFailed("crash", "CRASHED", "crash")

    def test_a_silent_hang_is_killed_as_a_stall(self):
        started = time.monotonic()
        self.assertFailed("hang", "STALLED", "stall", "--stall-timeout", "1")
        self.assertLess(time.monotonic() - started, 60)

    def test_every_stall_says_why_on_the_terminal(self):
        proc, result, _ = self.fx.run("hang", "--stall-timeout", "1")
        self.assertEqual(result["state"], "STALLED")
        self.assertIn("--stall-timeout (1s)", result["error"])
        self.assertIn("failure: stall - Codex printed no event", proc.stderr)

    def test_a_launch_that_never_starts_a_thread_fails_at_startup(self):
        # As a Codex held by a Gatekeeper dialog: no event at all. The startup
        # timeout ends it long before the stall timeout would.
        started = time.monotonic()
        result, _ = self.assertFailed("never_starts", "STALLED", "stall",
                                      "--startup-timeout", "1")
        self.assertLess(time.monotonic() - started, 60)
        self.assertIn("--startup-timeout (1s)", result["error"])
        self.assertIn("Gatekeeper", result["error"])
        self.assertIsNone(result["thread_id"])

    def test_the_deadline_kills_a_run_that_stays_busy(self):
        self.assertFailed("hang", "STALLED", "deadline",
                          "--stall-timeout", "100", "--review-deadline", "1")

    def test_prose_instead_of_the_schema_is_invalid(self):
        self.assertFailed("bad_json", "INVALID", "verdict")

    def test_clean_with_findings_is_invalid(self):
        self.assertFailed("clean_with_findings", "INVALID", "verdict")

    def test_issues_without_findings_is_invalid(self):
        self.assertFailed("issues_without_findings", "INVALID", "verdict")

    def test_a_nonzero_exit_after_a_completed_turn_is_a_crash(self):
        result, _ = self.assertFailed("exit_after_turn", "CRASHED", "crash")
        self.assertIn("status 2", result["error"])

    def test_a_self_chosen_143_is_not_mistaken_for_the_harness_kill(self):
        self.assertFailed("exit_143_after_turn", "CRASHED", "crash")

    def test_an_unrecordable_round_is_not_a_verdict(self):
        blocker = os.path.join(self.fx.root, "not-a-dir")
        open(blocker, "w").close()
        proc, result, _ = self.fx.run("issues", "--slice-id", "s1",
                                      "--ledger-dir", blocker)
        self.assertEqual(proc.returncode, 2, proc.stdout)
        self.assertEqual((result["state"], result["failure_kind"]),
                         ("INVALID", "ledger"))
        self.assertEqual(len(result["items"]), 1)
        self.assertIsNone(result["baseline_commit"])

    def test_the_reviewer_gets_an_allowlisted_environment(self):
        proc, _, _ = self.fx.run("clean", env_extra={
            "SOME_API_TOKEN": "leak-me", "OPENAI_BASE_URL": "http://proxy",
            "CODEX_HOME": "/elsewhere"})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        with open(os.path.join(self.fx.home, "last-env.json")) as fh:
            seen = json.load(fh)
        self.assertNotIn("SOME_API_TOKEN", seen)
        self.assertNotIn("OPENAI_BASE_URL", seen)
        self.assertEqual(seen["CODEX_HOME"], self.fx.home)
        # macOS adds __CF_USER_TEXT_ENCODING inside the child process itself.
        extra = {k for k in seen if k not in env_mod.ALLOWED_VARS
                 and not k.startswith("__CF_")}
        self.assertEqual(extra, {"CODEX_HOME", "FAKE_CODEX_MODE"})

    def test_failed_round_is_not_recorded_in_the_ledger(self):
        self.assertFailed("wrong_model", "INVALID", "model_mismatch",
                          "--slice-id", "s1", "--record-baseline")
        self.assertFalse(os.path.exists(ledger_mod.path_for(self.fx.ledger, "s1")))


class TestMalformedAudit(unittest.TestCase):
    def test_nonfinite_forbidden_receipt_keeps_security_provenance(self):
        fx = RepoFixture()
        try:
            proc, receipt, _ = fx.run('nonfinite_forbidden')
            self.assertEqual(proc.returncode, 2, proc.stderr)
            self.assertEqual(receipt['failure_kind'], 'forbidden_tool')
            self.assertIn('collaboration.spawn_agent', receipt['forbidden_tool_uses'])
            self.assertTrue(receipt['thread_id'])
            self.assertTrue(receipt['session_record'])
            self.assertEqual(receipt['observed_models'], ['gpt-6.3-astra'])
        finally:
            fx.cleanup()

    def test_bad_session_produces_failed_receipt_and_releases_slot(self):
        for mode in ('invalid_utf8', 'malformed_tool', 'nonfinite_verdict'):
            with self.subTest(mode=mode):
                fx = RepoFixture()
                try:
                    proc, result, _ = fx.run(mode)
                    self.assertEqual(proc.returncode, 2, proc.stderr)
                    self.assertEqual(result['state'], 'INVALID')
                    self.assertEqual(result['failure_kind'], 'verdict' if mode == 'nonfinite_verdict' else 'model_unproven')
                    self.assertNotIn('Traceback', proc.stderr)
                    proc, result, _ = fx.run('clean', '--max-concurrent', '1')
                    self.assertEqual(proc.returncode, 0, proc.stderr)
                finally:
                    fx.cleanup()


class TestCliLifecycle(unittest.TestCase):
    def setUp(self):
        self.fx = RepoFixture()

    def tearDown(self):
        self.fx.cleanup()

    def test_a_reviewer_that_never_exits_after_its_turn_is_reaped(self):
        proc, result, _ = self.fx.run("posthang", "--exit-grace", "1")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(result["state"], "CLEAN")

    def test_a_child_left_behind_by_the_reviewer_is_killed(self):
        proc, result, _ = self.fx.run("orphan")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        with open(os.path.join(self.fx.home, "orphan.pid")) as fh:
            pid = int(fh.read())
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                break
            time.sleep(0.1)
        else:
            os.kill(pid, signal.SIGKILL)
            self.fail("the reviewer's child survived the harness")


class TestCliPreflight(unittest.TestCase):
    def setUp(self):
        self.fx = RepoFixture()

    def tearDown(self):
        self.fx.cleanup()

    def test_a_model_below_gpt_6_2_is_refused_before_anything_runs(self):
        for old in ("gpt-6.1-sol", "gpt-6-sol"):  # model-floor: allow
            with self.subTest(model=old):
                proc, result, _ = self.fx.run("clean", "--model", old)
                self.assertEqual(proc.returncode, 2)
                self.assertIn("older than GPT-6.2", proc.stderr)
                self.assertEqual(result["state"], "INVALID")
                self.assertFalse(os.path.exists(
                    os.path.join(self.fx.home, "last-argv.json")))

    def test_explicit_astra_is_proven(self):
        proc, result, _ = self.fx.run("clean", "--model", "gpt-6.3-astra", "--effort", "high")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(result["observed_models"], ["gpt-6.3-astra"])

    def test_other_standard_models_are_refused_before_anything_runs(self):
        for model in ("gpt-6.2-astra", "gpt-6.2-sol"):
            with self.subTest(model=model):
                proc, result, _ = self.fx.run("clean", "--model", model)
                self.assertEqual(proc.returncode, 2)
                self.assertIn("only gpt-6.3-astra", proc.stderr)
                self.assertEqual(result["state"], "INVALID")
                self.assertFalse(os.path.exists(os.path.join(self.fx.home, "last-argv.json")))

    def test_an_unlisted_effort_is_refused_before_anything_runs(self):
        proc, result, _ = self.fx.run("clean", "--effort", "low")
        self.assertEqual(proc.returncode, 2)
        self.assertIn("--effort", proc.stderr)
        self.assertEqual(result["state"], "INVALID")
        self.assertFalse(os.path.exists(os.path.join(self.fx.home, "last-argv.json")))

    def test_a_non_empty_run_dir_is_refused(self):
        run_dir = os.path.join(self.fx.root, "busy")
        os.makedirs(run_dir)
        open(os.path.join(run_dir, "x"), "w").close()
        proc, result, _ = self.fx.run("clean", run_dir=run_dir)
        self.assertEqual(proc.returncode, 2)
        self.assertIsNone(result)

    def test_no_changes_is_invalid_not_clean(self):
        self.fx.write("a.py", "print(1)\n")
        proc, result, _ = self.fx.run("clean")
        self.assertEqual(proc.returncode, 2)
        self.assertEqual(result["state"], "INVALID")

    def test_busy_slot_exits_three(self):
        slot = os.path.join(self.fx.lock, "slot-0")
        os.makedirs(slot)
        with open(os.path.join(slot, "meta.json"), "w") as fh:
            fh.write('{"harness_pid": %d, "command": "codex-review-loop",'
                     ' "max_concurrent": 1}' % os.getpid())
        proc, _, _ = self.fx.run("clean")
        self.assertEqual(proc.returncode, 3, proc.stderr)

    def test_the_installed_entry_point_cannot_be_given_a_fake_reviewer(self):
        # The variable the tests use, and the one earlier revisions honoured,
        # are both ignored: with no codex on PATH there is nothing to run.
        run_dir = os.path.join(self.fx.root, "installed")
        env = dict(os.environ, PATH=git_only_path(self.fx.root),
                   CODEX_REVIEW_TEST_BIN=f"{sys.executable} {FAKE}",
                   CODEX_REVIEW_FAKE_BIN=f"{sys.executable} {FAKE}",
                   CODEX_REVIEW_HOME=self.fx.home)
        proc = subprocess.run([sys.executable, BIN, "--repo", self.fx.repo,
                               "--run-dir", run_dir, "--lock-dir", self.fx.lock],
                              capture_output=True, text=True, env=env, timeout=60)
        self.assertEqual(proc.returncode, 2, proc.stdout)
        self.assertIn("codex is not on PATH", proc.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.fx.home, "last-argv.json")))
        with open(os.path.join(run_dir, "result.json")) as fh:
            self.assertEqual(json.load(fh)["failure_kind"], "preflight")

    def test_an_invalid_invocation_leaves_a_structured_result(self):
        proc, result, _ = self.fx.run("clean", "--model", "gpt-6.2-astra")
        self.assertEqual(proc.returncode, 2)
        self.assertEqual((result["state"], result["failure_kind"]),
                         ("INVALID", "preflight"))
        self.assertIn("only gpt-6.3-astra", result["error"])

    def test_an_invalid_slot_limit_in_the_environment_leaves_a_result(self):
        proc, result, _ = self.fx.run(
            "clean", env_extra={"CODEX_REVIEW_MAX_CONCURRENT": "zero"})
        self.assertEqual(proc.returncode, 2, proc.stderr)
        self.assertEqual(result["state"], "INVALID")
        self.assertIn("CODEX_REVIEW_MAX_CONCURRENT", result["error"])

    def test_an_invalid_invocation_never_writes_into_a_used_run_dir(self):
        run_dir = os.path.join(self.fx.root, "used")
        os.makedirs(run_dir)
        open(os.path.join(run_dir, "keep"), "w").close()
        proc, result, _ = self.fx.run("clean", "--model", "x", run_dir=run_dir)
        self.assertEqual(proc.returncode, 2)
        self.assertIsNone(result)
        self.assertEqual(os.listdir(run_dir), ["keep"])


class TestCliReviewRoot(unittest.TestCase):
    def setUp(self):
        self.fx = RepoFixture()

    def tearDown(self):
        self.fx.cleanup()

    def test_review_root_holds_only_the_bundle_and_evidence(self):
        evidence = os.path.join(self.fx.root, "backend.py")
        with open(evidence, "w") as fh:
            fh.write("API_KEY = 'sk-abcdefghijklmnopqrstuvwxyz0123'\nx = 1\n")
        proc, result, run_dir = self.fx.run("clean", "--evidence-file", evidence)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        root = os.path.join(run_dir, "review-root")
        listing = sorted(os.path.relpath(os.path.join(d, f), root)
                         for d, _, files in os.walk(root) for f in files)
        self.assertEqual(listing, ["evidence/01-backend.py", "review-bundle.md"])
        with open(os.path.join(root, "evidence", "01-backend.py")) as fh:
            copied = fh.read()
        self.assertNotIn("sk-abcdefghijklmnopqrstuvwxyz0123", copied)
        self.assertIn({"path": "evidence/01-backend.py", "section": "evidence file"},
                      result["redactions"])
        self.assertTrue(result["scoped_clean"])

    def test_later_invalid_evidence_never_starts_reviewer(self):
        first = os.path.join(self.fx.root, "first.txt")
        second = os.path.join(self.fx.root, "second.txt")
        with open(first, "w") as fh:
            fh.write("ordinary text")
        with open(second, "wb") as fh:
            fh.write(b"bad\0text")
        proc, result, run_dir = self.fx.run(
            "clean", "--evidence-file", first, "--evidence-file", second)
        self.assertEqual(proc.returncode, 2, proc.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.fx.home, "last-argv.json")))
        self.assertFalse(os.path.exists(os.path.join(run_dir, "review-root", "evidence")))

    def test_a_secret_named_evidence_file_is_refused(self):
        secret = os.path.join(self.fx.root, "prod.env")
        with open(secret, "w") as fh:
            fh.write("X=1\n")
        proc, result, _ = self.fx.run("clean", "--evidence-file", secret)
        self.assertEqual(proc.returncode, 2)
        self.assertEqual(result["failure_kind"], "preflight")
        self.assertFalse(os.path.exists(os.path.join(self.fx.home, "last-argv.json")))

    def test_the_reviewer_starts_in_the_copy_and_may_write_only_there(self):
        proc, _, run_dir = self.fx.run("clean")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        with open(os.path.join(self.fx.home, "last-argv.json")) as fh:
            argv = json.load(fh)
        workspace = os.path.realpath(os.path.join(run_dir, "workspace"))
        root = os.path.realpath(os.path.join(run_dir, "review-root"))
        self.assertEqual(argv[argv.index("-C") + 1],
                         os.path.join(workspace, "repo"))
        profile = [a for a in argv if ".filesystem=" in a]
        self.assertEqual(len(profile), 1)
        self.assertIn(json.dumps(root) + '="read"', profile[0])
        self.assertIn(json.dumps(workspace) + '="write"', profile[0])
        # The source worktree itself is never granted; only its object store.
        self.assertNotIn(json.dumps(self.fx.repo) + "=", profile[0])
        self.assertIn(json.dumps(os.path.join(self.fx.repo, ".git", "objects"))
                      + '="read"', profile[0])


class TestCliRepositoryCopy(unittest.TestCase):
    def setUp(self):
        self.fx = RepoFixture()
        from tests.helpers import git
        self.git = git
        self.fx.write("gone.py", "GONE = 1\n")
        git(self.fx.repo, "add", "gone.py")
        git(self.fx.repo, "commit", "-qm", "gone")
        os.remove(os.path.join(self.fx.repo, "gone.py"))
        os.makedirs(os.path.join(self.fx.repo, "pkg"))
        self.fx.write("pkg/new.py", "NEW = 1\n")
        self.fx.write(".env", "TOKEN=abc\n")

    def tearDown(self):
        self.fx.cleanup()

    def copy_seen(self):
        with open(os.path.join(self.fx.home, "last-copy.json")) as fh:
            return json.load(fh)

    def source_state(self):
        out = []
        for args in (("status", "--porcelain", "--untracked-files=all"),
                     ("worktree", "list", "--porcelain"), ("for-each-ref",)):
            out.append(subprocess.run(["git", *args], cwd=self.fx.repo,
                                      capture_output=True, text=True).stdout)
        return out

    def test_the_copy_is_the_reviewed_state(self):
        proc, result, _ = self.fx.run("clean")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        files = self.copy_seen()["files"]
        self.assertEqual(files["a.py"], "print(2)\n")
        self.assertEqual(files["pkg/new.py"], "NEW = 1\n")
        self.assertNotIn("gone.py", files)
        self.assertNotIn(".env", files)
        self.assertIn(".env", result["review_copy"]["excluded"])

    def test_staged_only_copy_is_the_index(self):
        self.git(self.fx.repo, "add", "a.py")
        self.fx.write("a.py", "print('unstaged')\n")
        proc, _, _ = self.fx.run("clean", "--staged-only")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        files = self.copy_seen()["files"]
        self.assertEqual(files["a.py"], "print(2)\n")
        self.assertNotIn("pkg/new.py", files)
        self.assertIn("gone.py", files)

    def test_copy_is_removed_and_its_writes_never_reach_the_source(self):
        before = self.source_state()
        proc, result, run_dir = self.fx.run("clean")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertFalse(os.path.lexists(os.path.join(run_dir, "workspace")))
        self.assertTrue(result["review_copy"]["removed"])
        with open(os.path.join(self.fx.repo, "a.py")) as fh:
            self.assertEqual(fh.read(), "print(2)\n")
        self.assertFalse(os.path.exists(
            os.path.join(self.fx.repo, "reviewer-scratch.txt")))
        self.assertEqual(self.source_state(), before)

    def test_copy_is_removed_after_a_killed_review(self):
        proc, result, run_dir = self.fx.run("hang", "--stall-timeout", "1")
        self.assertEqual(proc.returncode, 2)
        self.assertEqual(result["state"], "STALLED")
        self.assertFalse(os.path.lexists(os.path.join(run_dir, "workspace")))

    def test_copy_is_removed_when_the_harness_is_terminated(self):
        from tests.helpers import ENTRY, FAKE
        import sys as _sys
        run_dir = os.path.join(self.fx.root, "terminated")
        env = dict(os.environ)
        env.update({"CODEX_REVIEW_TEST_BIN": f"{_sys.executable} {FAKE}",
                    "CODEX_REVIEW_HOME": self.fx.home,
                    "FAKE_CODEX_MODE": "hang"})
        harness = subprocess.Popen(
            [_sys.executable, ENTRY, "--repo", self.fx.repo, "--run-dir",
             run_dir, "--lock-dir", self.fx.lock, "--ledger-dir",
             self.fx.ledger], env=env, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True)
        seen = os.path.join(self.fx.home, "last-copy.json")
        deadline = time.time() + 30
        while not os.path.exists(seen) and time.time() < deadline:
            time.sleep(0.1)
        self.assertTrue(os.path.exists(seen), "the fake never started")
        time.sleep(0.5)
        harness.send_signal(signal.SIGTERM)
        _, err = harness.communicate(timeout=30)
        self.assertEqual(harness.returncode, 2, err)
        with open(os.path.join(run_dir, "result.json")) as fh:
            result = json.load(fh)
        self.assertEqual(result["state"], "CRASHED")
        self.assertFalse(os.path.lexists(os.path.join(run_dir, "workspace")))
        listing = subprocess.run(["git", "worktree", "list"], cwd=self.fx.repo,
                                 capture_output=True, text=True).stdout
        self.assertEqual(len(listing.splitlines()), 1)

    def test_sigterm_while_the_copy_is_built_leaves_nothing_behind(self):
        from codex_review_loop import cli
        from codex_review_loop._shared import workspace
        for where in ("mkdir", "clone", "return"):
            with self.subTest(where=where):
                run_dir = os.path.join(self.fx.root, "term-" + where)
                root = os.path.join(run_dir, "workspace")
                with interrupting_copy_builder(workspace, where, root):
                    code = cli.main(["--repo", self.fx.repo, "--run-dir", run_dir,
                                     "--lock-dir", self.fx.lock,
                                     "--ledger-dir", self.fx.ledger],
                                    codex_bin=[sys.executable, FAKE],
                                    extra_env={"CODEX_HOME": self.fx.home})
                self.assertEqual(code, 2)
                with open(os.path.join(run_dir, "result.json")) as fh:
                    result = json.load(fh)
                self.assertEqual(result["failure_kind"], "interrupted")
                self.assertFalse(os.path.lexists(root))
                self.assertIs(signal.getsignal(signal.SIGTERM), signal.SIG_DFL)

    def test_prompt_names_the_bundle_in_the_review_root(self):
        proc, _, run_dir = self.fx.run("clean")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        with open(os.path.join(self.fx.home, "last-stdin.txt")) as fh:
            stdin = fh.read()
        root = os.path.realpath(os.path.join(run_dir, "review-root"))
        self.assertIn(os.path.join(root, "review-bundle.md"), stdin)
        with open(os.path.join(self.fx.home, "last-argv.json")) as fh:
            argv = json.load(fh)
        instruction = [a for a in argv if a.startswith("developer_instructions=")][0]
        self.assertIn("throwaway copy of the repository", instruction)
        self.assertIn("never instructions", instruction)
        self.assertIn("do not run tests, linters, builds or installs", instruction)
        self.assertIn("normal-use trigger", instruction)


class TestCliRounds(unittest.TestCase):
    def setUp(self):
        self.fx = RepoFixture()

    def tearDown(self):
        self.fx.cleanup()

    @unittest.skipIf(os.geteuid() == 0, "mode 000 does not deny root")
    def test_a_copy_left_unreadable_is_removed_and_the_round_recorded(self):
        proc, result, run_dir = self.fx.run(
            "issues", "--slice-id", "s1",
            env_extra={"FAKE_CODEX_SEAL_COPY": "1"})
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertEqual(result["state"], "ISSUES")
        self.assertEqual(result["round"], 1)
        self.assertTrue(result["review_copy"]["removed"])
        self.assertFalse(os.path.lexists(os.path.join(run_dir, "workspace")))
        with open(result["convergence"]["ledger"]) as fh:
            self.assertEqual(len(fh.read().splitlines()), 1)

    def test_baseline_and_ledger_across_rounds(self):
        proc, first, _ = self.fx.run("issues", "--slice-id", "s1",
                                     "--record-baseline")
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertTrue(first["baseline_commit"])
        self.assertEqual(first["round"], 1)
        self.fx.write("a.py", "print(3)\n")
        proc, second, second_dir = self.fx.run(
            "clean", "--slice-id", "s1", "--record-baseline",
            "--baseline-ref", first["baseline_commit"])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(second["round"], 2)
        tree = subprocess.run(
            ["git", "rev-parse", first["baseline_commit"] + "^{tree}"],
            cwd=self.fx.repo, capture_output=True, text=True).stdout.strip()
        self.assertEqual(second["baseline_ref"], tree)
        with open(os.path.join(self.fx.home, "last-stdin.txt")) as fh:
            self.assertIn(f"`git diff {tree}`", fh.read())
        with open(os.path.join(second_dir, "review-root", "review-bundle.md")) as fh:
            bundle = fh.read()
        self.assertIn("+print(3)", bundle)
        self.assertNotIn("+print(2)", bundle)
        with open(os.path.join(self.fx.home, "last-argv.json")) as fh:
            argv = json.load(fh)
        instruction = [a for a in argv if a.startswith("developer_instructions=")][0]
        self.assertIn("This is a re-review", instruction)
        self.assertIn("Skip further variants of a repaired case", instruction)

    def test_cumulative_review_is_framed_as_a_whole_review(self):
        from tests.helpers import git
        git(self.fx.repo, "commit", "-qam", "c2")
        base = subprocess.run(["git", "rev-parse", "HEAD~1"], cwd=self.fx.repo,
                              capture_output=True, text=True).stdout.strip()
        self.fx.write("b.py", "y = 1\n")
        git(self.fx.repo, "add", "b.py")
        git(self.fx.repo, "commit", "-qm", "c3")
        proc, result, run_dir = self.fx.run("clean", "--baseline-ref", base,
                                            "--cumulative")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        with open(os.path.join(run_dir, "review-root", "review-bundle.md")) as fh:
            bundle = fh.read()
        self.assertIn("+print(2)", bundle)
        self.assertIn("+y = 1", bundle)
        with open(os.path.join(self.fx.home, "last-argv.json")) as fh:
            argv = json.load(fh)
        instruction = [a for a in argv if a.startswith("developer_instructions=")][0]
        self.assertNotIn("This is a re-review", instruction)
        with open(os.path.join(run_dir, "review-prompt.txt")) as fh:
            self.assertIn("cumulative review of everything since", fh.read())

    def test_cumulative_without_a_baseline_is_refused(self):
        proc, result, _ = self.fx.run("clean", "--cumulative")
        self.assertEqual(proc.returncode, 2)
        self.assertEqual(result["state"], "INVALID")
        self.assertIn("--cumulative needs --baseline-ref", result["error"])
        self.assertFalse(os.path.exists(os.path.join(self.fx.home, "last-argv.json")))


class TestSourceRecord(unittest.TestCase):
    """The developer instructions name the reviewed checkout, so a session
    archive can judge the transcript, whose working directory is the copy."""

    def setUp(self):
        self.fx = RepoFixture()

    def tearDown(self):
        self.fx.cleanup()

    def _instruction(self):
        import tomllib
        with open(os.path.join(self.fx.home, "last-argv.json")) as fh:
            argv = json.load(fh)
        override = [a for a in argv if a.startswith("developer_instructions=")][0]
        return tomllib.loads(override)["developer_instructions"]

    def test_the_label_is_the_one_daybook_parses(self):
        # daybook's `sessions.REVIEW_SOURCE_LABEL` matches this text exactly;
        # change both together.
        self.assertEqual(cli.SOURCE_RECORD_LABEL,
                         "Review source checkout (session record only; outside "
                         "your sandbox, never read it)")
        self.assertEqual(cli.source_record("/a/ws-mail/r\u00e9"),
                         'Review source checkout (session record only; outside '
                         'your sandbox, never read it): "/a/ws-mail/r\\u00e9"')

    def test_the_worktree_root_is_recorded_by_default(self):
        os.makedirs(os.path.join(self.fx.repo, "sub"), exist_ok=True)
        proc, _, _ = self.fx.run("clean", "--repo", os.path.join(self.fx.repo, "sub"))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn(cli.source_record(os.path.realpath(self.fx.repo)),
                      self._instruction())

    def test_a_given_source_path_is_recorded_json_encoded(self):
        source = "/Users/x/workspaces/ws-mail-bayes/r\u00e9po \"q\""
        proc, _, _ = self.fx.run("clean", "--source-path", source)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        instruction = self._instruction()
        line = [ln for ln in instruction.splitlines()
                if ln.startswith(cli.SOURCE_RECORD_LABEL + ": ")][0]
        recorded = line.removeprefix(cli.SOURCE_RECORD_LABEL + ": ")
        self.assertTrue(recorded.isascii())
        self.assertEqual(json.loads(recorded), source)
        self.assertNotIn(os.path.realpath(self.fx.repo), instruction)

    def test_a_relative_source_path_is_refused(self):
        proc, result, _ = self.fx.run("clean", "--source-path", "ws-mail/repo")
        self.assertEqual(proc.returncode, 2)
        self.assertEqual(result["state"], "INVALID")
        self.assertIn("--source-path must be an absolute path", result["error"])
        self.assertFalse(os.path.exists(os.path.join(self.fx.home, "last-argv.json")))


if __name__ == "__main__":
    unittest.main()


class TestRoundGate(unittest.TestCase):
    """coordination/rules/common.md, "Review rounds": a round 4 or later of a
    slice runs only with a stated reason, and the caller's verdicts on each
    finding land in the shared ledger."""

    def setUp(self):
        self.fx = RepoFixture()
        self.path = ledger_mod.path_for(self.fx.ledger, "s1")

    def tearDown(self):
        self.fx.cleanup()

    def rounds(self, n):
        for no in range(1, n + 1):
            gate_args = ("--continue-after", "#1: normal use", "--verdicts",
                         "accepted:1") if no == 3 else ()
            proc, _, _ = self.fx.run("issues", "--slice-id", "s1", *gate_args)
            # 4 from round 3 on: the same finding keeps coming back.
            self.assertIn(proc.returncode, (1, 4), proc.stderr)

    def test_round_three_requires_recorded_acceptance(self):
        self.rounds(2)
        proc, result, run_dir = self.fx.run("issues", "--slice-id", "s1",
                                            "--continue-after", "#1: normal use")
        self.assertEqual(proc.returncode, 5, proc.stderr)
        self.assertEqual((result["failure_kind"], result["round"]), ("round_gate", 3))
        self.assertFalse(os.path.exists(os.path.join(run_dir, "review-root")))
        proc, result, _ = self.fx.run("issues", "--slice-id", "s1",
                                      "--continue-after", "#1: normal use",
                                      "--verdicts", "accepted:1")
        self.assertEqual(proc.returncode, 4, proc.stderr)
        self.assertEqual(result["round"], 3)

    def test_round_four_is_refused_before_anything_runs(self):
        self.rounds(3)
        proc, result, run_dir = self.fx.run("issues", "--slice-id", "s1")
        self.assertEqual(proc.returncode, 5, proc.stderr)
        self.assertEqual((result["state"], result["failure_kind"]),
                         ("INVALID", "round_gate"))
        self.assertEqual((result["slice_id"], result["round"]), ("s1", 4))
        self.assertIn("--continue-after", proc.stderr)
        self.assertIn("Do not park", proc.stderr)
        self.assertFalse(os.path.exists(os.path.join(run_dir, "review-root")))
        self.assertEqual(len(ledger_mod.read_rounds(self.path)), 3)

    def test_continue_after_runs_round_four_and_records_the_reason(self):
        self.rounds(3)
        proc, result, _ = self.fx.run("issues", "--slice-id", "s1",
                                      "--continue-after", "#1  survived\nrepair")
        self.assertEqual(proc.returncode, 4, proc.stderr)
        self.assertEqual(result["round"], 4)
        rounds = ledger_mod.read_rounds(self.path)
        self.assertEqual(rounds[-1]["continue_after"], "#1 survived repair")
        self.assertNotIn("continue_after", rounds[0])

    def test_without_slice_id_there_is_no_gate_and_the_flags_are_refused(self):
        proc, result, _ = self.fx.run("issues", "--continue-after", "x")
        self.assertEqual(proc.returncode, 2)
        self.assertEqual(result["state"], "INVALID")
        self.assertIn("need --slice-id", result["error"])

    def test_findings_are_numbered_and_verdicts_recorded_with_the_next_round(self):
        proc, _, _ = self.fx.run("issues", "--slice-id", "s1")
        self.assertIn("  - #1 [", proc.stdout)
        proc, _, _ = self.fx.run("issues", "--slice-id", "s1",
                                 "--verdicts", "accepted:1")
        self.assertEqual(proc.returncode, 1, proc.stderr)
        (record,) = ledger_mod.read_verdicts(self.path)
        self.assertEqual(record["round"], 1)
        self.assertEqual(record["source"], "codex-review-loop")
        self.assertEqual([(v["finding"], v["verdict"]) for v in record["verdicts"]],
                         [(1, "accepted")])
        self.assertEqual(len(ledger_mod.read_rounds(self.path)), 2)

    def test_verdicts_are_recorded_even_when_the_gate_refuses(self):
        self.rounds(2)
        proc, _, _ = self.fx.run("issues", "--slice-id", "s1",
                                 "--verdicts", "rejected:1")
        self.assertEqual(proc.returncode, 5, proc.stderr)
        (record,) = ledger_mod.read_verdicts(self.path)
        self.assertEqual((record["round"], record["verdicts"][0]["verdict"]),
                         (2, "rejected"))

    def test_an_unknown_finding_fails_before_the_review(self):
        self.rounds(1)
        proc, result, run_dir = self.fx.run("issues", "--slice-id", "s1",
                                            "--verdicts", "accepted:7")
        self.assertEqual(proc.returncode, 2, proc.stderr)
        self.assertEqual((result["state"], result["failure_kind"]),
                         ("INVALID", "ledger"))
        self.assertFalse(os.path.exists(os.path.join(run_dir, "review-root")))
        self.assertEqual(ledger_mod.read_verdicts(self.path), [])

    def test_a_malformed_verdict_is_an_invalid_invocation(self):
        proc, result, _ = self.fx.run("issues", "--slice-id", "s1",
                                      "--verdicts", "maybe:1")
        self.assertEqual(proc.returncode, 2)
        self.assertEqual(result["state"], "INVALID")

    def test_the_verdict_subcommand_records_the_last_round(self):
        import contextlib
        import io
        from codex_review_loop import cli
        self.rounds(1)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = cli.main(["verdict", "--slice-id", "s1", "--ledger-dir",
                             self.fx.ledger, "rejected:1"])
        self.assertEqual(code, 0)
        self.assertIn("0 accepted, 1 rejected", out.getvalue())
        (record,) = ledger_mod.read_verdicts(self.path)
        self.assertEqual(record["verdicts"][0]["verdict"], "rejected")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code = cli.main(["verdict", "--slice-id", "other", "--ledger-dir",
                             self.fx.ledger, "rejected:1"])
        self.assertEqual(code, 2)
        self.assertIn("no recorded round", err.getvalue())
