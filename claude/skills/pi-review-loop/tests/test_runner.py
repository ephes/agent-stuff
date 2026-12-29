import os
import signal
import sys
import tempfile
import unittest
from unittest import mock
from pi_review_loop import runner
from pi_review_loop.states import CLEAN, ISSUES, CRASHED, STALLED, PROVIDER_ERROR

FAKE = [sys.executable, os.path.join(os.path.dirname(__file__), "fake_pi.py")]


class TestRunner(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.run_dir = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def _run(self, mode, **kw):
        # No stall before the deadline: a fake that is slow is none. The stall test sets its own limit.
        defaults = dict(stall_timeout=30, retry_grace=30, global_deadline=30,
                        poll_interval=0.05, model="fake/model")
        defaults.update(kw)
        return runner.run_review(cmd=FAKE + [mode], run_dir=self.run_dir, **defaults)

    def test_serialization_failure_writes_degraded_receipt(self):
        import json
        real = runner.ReviewResult.write
        calls = []
        def write(receipt, path):
            calls.append(receipt.state)
            if len(calls) == 1:
                raise ValueError("synthetic serialization failure")
            return real(receipt, path)
        with mock.patch.object(runner.ReviewResult, "write", write):
            result = self._run("clean")
        self.assertEqual(calls, [CLEAN, CRASHED])
        self.assertEqual(result.state, CRASHED)
        with open(os.path.join(self.run_dir, "result.json")) as fh:
            self.assertEqual(json.load(fh)["state"], CRASHED)

    def test_clean(self):
        r = self._run("clean")
        self.assertEqual(r.state, CLEAN)
        self.assertTrue(os.path.exists(os.path.join(self.run_dir, "result.json")))
        self.assertTrue(os.path.exists(os.path.join(self.run_dir, "events.jsonl")))

    def test_issues_items_parsed(self):
        r = self._run("issues")
        self.assertEqual(r.state, ISSUES)
        self.assertEqual(r.items[0]["severity"], "Warning")

    def test_hang_is_stalled_and_killed(self):
        r = self._run("hang", stall_timeout=1)
        self.assertEqual(r.state, STALLED)

    def test_keyboard_interrupt_kills_group_and_writes_crashed_result(self):
        # Ctrl-C used to unwind with no result.json, leaving the caller polling
        # for an artifact that never appeared.
        seen = []
        with mock.patch.object(runner._Streams, "pump",
                               side_effect=KeyboardInterrupt):
            r = self._run("hang", on_spawn=seen.append)
        self.assertEqual(r.state, CRASHED)
        self.assertIn("interrupted by user", r.error or "")
        self.assertTrue(os.path.exists(os.path.join(self.run_dir, "result.json")))
        self.assertTrue(seen)
        self.assertFalse(runner._group_alive(seen[0]))

    def test_kill_group_escalates_when_wrapper_exits_but_group_survives(self):
        # Reaping the leader is not evidence the group is gone: a wrapper can
        # exit while a descendant survives, so liveness decides the escalation.
        proc = mock.Mock()
        proc.wait.side_effect = [None, None]
        with mock.patch("pi_review_loop.runner.os.killpg") as killpg, mock.patch(
            "pi_review_loop.runner._group_alive",
            side_effect=[True, False],
        ):
            runner._kill_group(proc, 12345, grace=0.01)

        self.assertEqual(
            killpg.call_args_list,
            [mock.call(12345, signal.SIGTERM), mock.call(12345, signal.SIGKILL)],
        )

    def test_crash_with_malformed_output(self):
        r = self._run("crash")
        self.assertEqual(r.state, CRASHED)
        import json
        with open(os.path.join(self.run_dir, "events.jsonl")) as fh:
            for line in fh:
                json.loads(line)  # must not raise

    def test_posthang_returns_clean_without_waiting(self):
        # M3: verdict present, process won't exit -> must finish CLEAN promptly.
        r = self._run("posthang", global_deadline=30)
        self.assertEqual(r.state, CLEAN)

    def test_provider_error(self):
        from pi_review_loop.states import PROVIDER_ERROR
        r = self._run("provider_error")
        self.assertEqual(r.state, PROVIDER_ERROR)
        self.assertIn("529", r.error or "")

    def test_on_spawn_receives_pgid(self):
        seen = []
        r = self._run("clean", on_spawn=lambda p: seen.append(p))
        self.assertEqual(r.state, CLEAN)
        self.assertTrue(seen and isinstance(seen[0], int))


if __name__ == "__main__":
    unittest.main()
