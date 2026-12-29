"""One damaged local record must not stop independent attempts."""
import datetime as dt
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

from agent_run import api, cli, runner, store, ticks


BUNDLE = (b'{"state":"finished","handoff":{"state":"bundle","bundle":"b","head":"h","base":"c",'
          b'"sha256":"d","branch":"e",%s}}')


class SpoolTests(unittest.TestCase):
    def setUp(self):
        state = tempfile.TemporaryDirectory()
        self.addCleanup(state.cleanup)
        env = mock.patch.dict(os.environ, AGENT_RUN_STATE=state.name)
        env.start()
        self.addCleanup(env.stop)
        self.client = mock.create_autospec(api.Client, instance=True)
        self.client.list_runs.return_value = []
        self.client.resync.return_value = {}
        self.client.finish.return_value = {"state": "done"}
        self.first, self.second = [store.attempt_dir(c, c * 32) for c in "ab"]

    def seed(self):
        self.client.reset_mock()
        for path in (self.first, self.second):
            (path / "delivered.json").unlink(missing_ok=True)
            name = path.parent.name
            store.write_json(path / "attempt.json", dict(
                name=name, attempt_id=path.name, phase="ended", created_at=store.iso(),
                run=dict(name=name, kind="worker"), attempt=dict(attempt_id=path.name)))
            runner.write_result(path, runner.make_result("finished", 0, "private report", True))

    def test_isolate_then_retry(self):
        for tick in (ticks.deliver, ticks.resync):
            for filename, raw in [
                ("attempt.json", b'{"private":'),
                ("attempt.json", b'[]'),
                ("attempt.json", b'{}'),
                ("attempt.json", b'{"run":{"name":"a","kind":[]}}'),
                ("result.json", b'\xff'),
                ("result.json", b'null'),
                ("result.json", b'{"report":"private"}'),
                ("result.json", b'{"state":"finished","handoff":"private"}'),
                ("result.json", b'{"state":"finished","handoff":{"state":"bundle"}}'),
                ("result.json", b'{"state":"finished","integration":{"outcome":"merged"}}'),
                ("result.json", BUNDLE % b'"proof":true'),
                ("result.json", BUNDLE % b'"uploaded":"yes"'),
                ("result.json", BUNDLE % b'"uploaded":false,"proof":"ok"'),
            ]:
                with self.subTest(tick=tick.__name__, filename=filename, raw=raw):
                    self.seed()
                    path = self.first / filename
                    original = path.read_bytes()
                    if raw.startswith((b'{"state"', b'{"run"')):
                        raw = json.dumps({**json.loads(original), **json.loads(raw)}).encode()
                    path.write_bytes(raw)
                    with redirect_stderr(io.StringIO()) as log:
                        self.assertEqual(1, tick(self.client))
                    self.assertIn(f"a/{self.first.name}", log.getvalue())
                    self.assertIn(filename, log.getvalue())
                    self.assertNotIn("private", log.getvalue())
                    self.assertEqual(raw, path.read_bytes())
                    self.assertFalse((self.first / "delivered.json").exists())
                    self.assertTrue((self.second / "delivered.json").exists())
                    self.assertEqual([self.second.name], [c.args[0] for c in self.client.finish.call_args_list])
                    if tick is ticks.deliver:
                        self.client.list_runs.assert_called_once()
                    else:
                        self.client.resync.assert_called_once()
                        self.client.resync.side_effect = [{}, {"attempt": {"state": "done"}}]
                    path.write_bytes(original)
                    tick(self.client)
                    self.client.resync.side_effect = None
                    self.assertTrue((self.first / "delivered.json").exists())
                    self.assertEqual([self.second.name, self.first.name],
                                     [c.args[0] for c in self.client.finish.call_args_list])

    def test_read_failure_preserves_result_and_old_restore_receipt(self):
        read = store.read_json

        def fail_first(path, *args):
            if path == self.first / "result.json":
                raise PermissionError("private")
            return read(path, *args)

        for tick in (ticks.deliver, ticks.resync):
            self.seed()
            receipt = self.first / "delivered.json"
            if tick is ticks.resync:
                receipt.write_bytes(b"old")
            with mock.patch.object(store, "read_json", fail_first), redirect_stderr(io.StringIO()) as log:
                self.assertEqual(1, tick(self.client))
            self.assertNotIn("private", log.getvalue())
            self.assertIn("result.json", log.getvalue())
            if tick is ticks.resync:
                self.assertEqual(b"old", receipt.read_bytes())
            self.assertEqual(1, self.client.finish.call_count)
            tick(self.client)
            self.assertEqual("done", read(receipt)["response_state"])

    def test_resync_cli_reports_incomplete_restore_until_repaired(self):
        self.seed()
        path = self.first / "attempt.json"
        original = path.read_bytes()
        path.write_bytes(b"{")
        with mock.patch.object(cli, "_client", return_value=self.client):
            with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()):
                self.assertEqual(1, cli.main(["resync"]))
            self.assertIn("resynced 1 attempts, skipped 1", out.getvalue())
            self.assertTrue((self.second / "delivered.json").exists())
            path.write_bytes(original)
            self.client.resync.side_effect = [{}, {"attempt": {"state": "done"}}]
            with redirect_stdout(io.StringIO()) as out:
                self.assertEqual(0, cli.main(["resync"]))
            self.assertEqual("resynced 2 attempts", out.getvalue().strip())
            self.assertTrue((self.first / "delivered.json").exists())

    def test_resync_sends_the_oldest_attempt_first(self):
        # By name the clerk "a" goes before its job "b", and a job's attempts go by their random ids.
        self.seed()
        early, late = store.attempt_dir("b", "f" * 32), self.second
        now = store.now()
        for path, kind, hours in ((early, "implement", 3), (late, "implement", 2), (self.first, "clerk", 1)):
            name = path.parent.name
            store.write_json(path / "attempt.json", dict(
                name=name, attempt_id=path.name, phase="ended", created_at=store.iso(now - dt.timedelta(hours=hours)),
                run=dict(name=name, kind=kind), attempt=dict(attempt_id=path.name)))
            runner.write_result(path, runner.make_result("finished", 0, "report", True))
        self.assertEqual(3, ticks.resync(self.client))
        self.assertEqual([early.name, late.name, self.first.name],
                         [c.args[0]["attempt"]["attempt_id"] for c in self.client.resync.call_args_list])

    def test_resync_cli_reports_refused_attempts(self):
        refused = api.ApiError(400, "No run 'job'")
        for call, side_effect in ((self.client.resync, [refused, {}]), (self.client.finish, [refused, {}])):
            self.seed()
            call.side_effect = side_effect
            with mock.patch.object(cli, "_client", return_value=self.client):
                with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as log:
                    self.assertEqual(1, cli.main(["resync"]))
                self.assertIn("resynced 1 attempts, 1 not restored", out.getvalue())
                self.assertIn(f"a/{self.first.name}", log.getvalue())
                self.assertIn("No run 'job'", log.getvalue())
                call.side_effect = None
                with redirect_stdout(io.StringIO()) as out:
                    self.assertEqual(0, cli.main(["resync"]))
                self.assertEqual("resynced 2 attempts", out.getvalue().strip())

    def test_resync_reports_a_bundle_that_is_blocked_on_the_way(self):
        self.seed()
        self.client.finish.side_effect = None
        self.client.upload_bundle.side_effect = api.ApiError(409, "different bundle")
        att = store.read_json(self.first / "attempt.json")
        store.write_json(self.first / "attempt.json", {**att, "run": dict(name="a", kind="implement", repo="o/r")})
        runner.write_result(self.first, runner.make_result("finished", 0, "report", True, handoff=dict(
            state="bundle", bundle="b", head="h", base="c", sha256="d", branch="e", uploaded=True, proof="ok")))
        with redirect_stderr(io.StringIO()) as log:
            self.assertEqual((1, 0, 1), ticks.resync_counts(self.client))
        self.assertIn("handoff blocked: bundle upload refused: HTTP 409: different bundle", log.getvalue())

    def test_resync_never_counts_a_refused_result_as_restored(self):
        self.seed()
        self.second.joinpath("attempt.json").unlink()
        self.client.resync.return_value = {"attempt": {"state": "abandoned"}}
        self.client.finish.side_effect = api.ApiError(409, "attempt is already abandoned")
        for _ in range(2):  # refused now, then known from the receipt
            with redirect_stderr(io.StringIO()) as log:
                self.assertEqual((0, 0, 1), ticks.resync_counts(self.client))
            self.assertIn("already abandoned", log.getvalue())
        self.client.finish.assert_called_once()

    def test_resync_leaves_out_attempts_without_a_loss(self):
        self.seed()
        for path, changes in ((self.first, dict(created_at=store.iso(store.now() - dt.timedelta(days=15)))),
                              (self.second, dict(attempt=None))):
            att = {**store.read_json(path / "attempt.json"), **changes}
            store.write_json(path / "attempt.json", {k: v for k, v in att.items() if v is not None})
        self.assertEqual((0, 0, 0), ticks.resync_counts(self.client))
        self.client.resync.assert_not_called()

    def test_outage_and_client_errors_are_shared(self):
        self.seed()
        self.client.finish.side_effect = api.Unreachable("offline")
        with mock.patch.object(runner, "DELIVER_DEADLINE_S", 0):
            self.assertEqual(1, ticks.deliver(self.client))
        self.client.finish.assert_called_once()
        self.client.list_runs.assert_not_called()
        self.client.resync.side_effect = api.Unreachable("offline")
        with self.assertRaises(api.Unreachable):
            ticks.resync(self.client)
        self.client.resync.assert_called_once()
        for tick, call in [(ticks.deliver, self.client.finish), (ticks.resync, self.client.resync)]:
            call.side_effect = ValueError("client bug")
            with self.assertRaisesRegex(ValueError, "client bug"):
                tick(self.client)
