"""Restoring an ended integrating clerk uses its spool and the work-app API only."""
import io
import os
import tempfile
import unittest
from contextlib import redirect_stderr
from unittest import mock

from agent_run import api, runner, store, ticks


class ClerkFixture(unittest.TestCase):
    def setUp(self):
        state = tempfile.TemporaryDirectory()
        self.addCleanup(state.cleanup)
        env = mock.patch.dict(os.environ, AGENT_RUN_STATE=state.name)
        env.start()
        self.addCleanup(env.stop)
        self.aid = "a" * 32
        self.sha = "b" * 40
        self.adir = store.attempt_dir("clerk", self.aid)
        self.att = dict(attempt_id=self.aid, name="clerk", attempt={"attempt_id": self.aid},
                        run=dict(name="clerk", kind="clerk", integrates=True),
                        phase="ended", created_at=store.iso())
        store.write_json(self.adir / "attempt.json", self.att)
        self.result = runner.make_result("finished", 0, "merged", True, integration={
            "sha": self.sha, "deploy_target": "site", "outcome": "merged", "deploy_result": "ok: site"})
        runner.write_result(self.adir, self.result)
        self.receipt = self.adir / "delivered.json"
        store.write_json(self.receipt, {"state": "finished", "at": store.iso()})
        self.proposal = dict(type="intent", sha=self.sha, deploy_target="site")
        self.ack = dict(type="intent_accepted", sha=self.sha, deploy_target="site")
        self.old_ack = dict(type="intent_accepted", sha=self.sha)  # before the target was journalled
        self.client = mock.create_autospec(api.Client, instance=True)
        self.client.resync.return_value = {"attempt": {"state": "running", "attempt_id": self.aid}}
        self.client.finish.return_value = {"state": "done"}

    def journal(self, *entries):
        path = self.adir / "journal.jsonl"
        path.unlink(missing_ok=True)
        for entry in entries:
            store.journal_append(path, entry)


class ClerkRestoreTests(ClerkFixture):
    def test_restore_and_lost_intent_answer(self):
        self.journal(self.proposal, self.ack)
        self.client.intent.side_effect = [api.Unreachable("lost answer"), {}]
        with self.assertRaises(api.Unreachable):
            ticks.resync(self.client)
        self.assertFalse(self.receipt.exists())
        self.assertEqual(1, ticks.resync(self.client))
        self.assertEqual(["resync", "intent", "resync", "intent", "finish"],
                         [call[0] for call in self.client.method_calls])
        self.assertEqual([mock.call(self.aid, self.sha, "site")] * 2,
                         self.client.intent.call_args_list)
        self.client.finish.assert_called_once_with(self.aid, runner.finish_payload(self.att, self.result))
        self.assertEqual("done", store.read_json(self.receipt)["response_state"])
        # A restore newer than the finish keeps the existing receipt.
        self.client.reset_mock()
        self.client.resync.return_value["attempt"]["state"] = "done"
        self.assertEqual(1, ticks.resync(self.client))
        self.assertEqual(["resync"], [call[0] for call in self.client.method_calls])

    def test_corrected_proposal_before_acknowledgement(self):
        self.journal(dict(self.proposal, deploy_target="typo"), self.proposal, self.ack)
        self.assertEqual(1, ticks.resync(self.client))
        self.client.intent.assert_called_once_with(self.aid, self.sha, "site")
        self.client.finish.assert_called_once_with(self.aid, runner.finish_payload(self.att, self.result))

    def test_acknowledgement_of_an_older_runner(self):
        # A proposal after the acknowledgement was refused: the server keeps one intent per attempt.
        self.journal(self.proposal, self.proposal, self.old_ack, dict(self.proposal, deploy_target="none"))
        journal = store.read_journal(self.adir / "journal.jsonl")
        self.assertEqual({"site"}, {i["deploy_target"] for i in runner.accepted_intents(journal)})
        self.assertEqual(1, ticks.resync(self.client))
        self.client.intent.assert_called_once_with(self.aid, self.sha, "site")

    def test_overlapping_proposals_take_the_acknowledged_target(self):
        # Two calls journal their proposals first; the server takes "site" and refuses "other".
        other = dict(self.proposal, deploy_target="other")
        self.journal(self.proposal, other, self.ack)
        journal = store.read_journal(self.adir / "journal.jsonl")
        self.assertEqual([self.proposal["deploy_target"]],
                         [i["deploy_target"] for i in runner.accepted_intents(journal)])
        self.assertEqual(1, ticks.resync(self.client))
        self.client.intent.assert_called_once_with(self.aid, self.sha, "site")

    def test_unproven_intent_stays_pending_even_on_delivery_tick(self):
        for entries in [(self.proposal,), (self.ack, self.proposal),
                        (dict(self.proposal, prior=True), self.ack),
                        (dict(self.proposal, sha="c" * 40), self.ack),
                        (self.proposal, dict(self.ack, deploy_target="other")),
                        (self.proposal, dict(self.ack, deploy_target="other"), self.ack),
                        (dict(self.proposal, deploy_target="other"), self.ack, self.proposal),
                        (dict(self.proposal, deploy_target=["site"]), dict(self.ack, deploy_target=["site"])),
                        (dict(self.proposal, deploy_target="other"), self.proposal, self.old_ack)]:
            with self.subTest(entries=entries), redirect_stderr(io.StringIO()) as log:
                self.journal(*entries)
                self.assertEqual(0, ticks.resync(self.client))
                self.assertFalse(runner.deliver_attempt(self.client, self.adir))
                self.assertIn("restored integration unclear", log.getvalue())
                self.assertFalse(self.receipt.exists())
                self.client.intent.assert_not_called()
                self.client.finish.assert_not_called()

    def test_lost_finish_reply_after_server_completed(self):
        self.journal(self.proposal, self.ack)
        self.client.finish.side_effect = [api.Unreachable("lost answer"), {"state": "done"}]
        with mock.patch.object(runner, "DELIVER_DEADLINE_S", 0), self.assertRaises(api.Unreachable):
            ticks.resync(self.client)
        self.client.resync.return_value["attempt"]["state"] = "done"
        self.assertEqual(1, ticks.resync(self.client))
        self.assertEqual(["resync", "intent", "finish", "resync", "finish"],
                         [call[0] for call in self.client.method_calls])
        self.assertEqual(*self.client.finish.call_args_list)
        self.assertEqual("done", store.read_json(self.receipt)["response_state"])

    def test_journal_from_different_start_stays_pending(self):
        self.journal(self.proposal, self.ack)
        self.att["attempt"]["attempt_id"] = "c" * 32
        store.write_json(self.adir / "attempt.json", self.att)
        with redirect_stderr(io.StringIO()) as log:
            self.assertEqual(0, ticks.resync(self.client))
        self.assertIn("attempt identity", log.getvalue())
        self.client.intent.assert_not_called()
        self.client.finish.assert_not_called()

    def test_conflicting_server_intent_prevents_finish(self):
        self.journal(self.proposal, self.ack)
        self.client.intent.side_effect = api.ApiError(409, "different intent")
        with redirect_stderr(io.StringIO()) as log:
            self.assertEqual(0, ticks.resync(self.client))
        self.assertIn("different intent", log.getvalue())
        self.assertFalse(self.receipt.exists())
        self.client.finish.assert_not_called()

    def test_refused_finish_after_the_intent_stays_pending(self):
        self.journal(self.proposal, self.ack)
        self.client.finish.side_effect = api.ApiError(409, "attempt is already abandoned")
        with redirect_stderr(io.StringIO()) as log:
            self.assertEqual(0, ticks.resync(self.client))
            self.assertFalse(runner.deliver_attempt(self.client, self.adir))
        self.assertIn("already abandoned", log.getvalue())
        self.assertFalse(self.receipt.exists())


class OpenIntentRestoreTests(ClerkFixture):
    """Every accepted intent without a confirmed merge locks the repository again."""

    def open_result(self, state="failed", **integration):
        self.result = runner.make_result(state, 0, "report", True, integration=integration)
        runner.write_result(self.adir, self.result)

    def calls(self):
        return [call[0] for call in self.client.method_calls]

    def test_a_push_with_an_open_deployment_locks_before_the_finish(self):
        for integration in (dict(sha=self.sha, deploy_target="site", outcome="pushed_deploy_missing"),
                            dict(sha=self.sha, outcome="deploy_unclear", pushed=None),
                            dict(sha=self.sha, deploy_target="site", outcome="merged"),  # but the worker failed
                            {}):  # settled as unknown after its runner died
            with self.subTest(integration=integration):
                self.client.reset_mock()
                self.open_result(**integration)
                self.journal(self.proposal, self.ack)
                self.assertEqual(1, ticks.resync(self.client))
                self.assertEqual(["resync", "intent", "finish"], self.calls())
                self.client.intent.assert_called_once_with(self.aid, self.sha, "site")
                self.assertTrue(self.receipt.exists())
                self.assertFalse((self.adir / runner.RESTORE_INTENT).exists())

    def test_the_result_waits_until_the_lock_is_back(self):
        self.open_result(sha=self.sha, deploy_target="site", outcome="pushed_deploy_missing")
        self.journal(self.proposal, self.ack)
        self.client.intent.side_effect = [api.ApiError(409, "different intent"), api.Unreachable("away"), {}]
        with redirect_stderr(io.StringIO()) as log:
            self.assertEqual(0, ticks.resync(self.client))
            with self.assertRaises(api.Unreachable):
                runner.deliver_attempt(self.client, self.adir)
        self.assertIn("different intent", log.getvalue())
        self.client.finish.assert_not_called()
        self.assertTrue(runner.deliver_attempt(self.client, self.adir))
        self.client.finish.assert_called_once_with(self.aid, runner.finish_payload(self.att, self.result))

    def test_an_unclear_journal_stays_pending(self):
        self.open_result(sha=self.sha, deploy_target="site", outcome="pushed_deploy_missing")
        for entries in [(self.ack,), (dict(self.proposal, deploy_target="other"), self.ack),
                        (dict(self.proposal, deploy_target="other"), self.proposal, self.old_ack)]:
            with self.subTest(entries=entries), redirect_stderr(io.StringIO()) as log:
                self.journal(*entries)
                self.assertEqual(0, ticks.resync(self.client))
                self.assertFalse(runner.deliver_attempt(self.client, self.adir))
                self.assertIn("one acknowledged intent", log.getvalue())
                self.client.finish.assert_not_called()

    def test_nothing_to_lock_without_an_own_accepted_intent(self):
        for entries in [(), (self.proposal,), (dict(self.proposal, prior=True), self.old_ack)]:
            with self.subTest(entries=entries):
                self.client.reset_mock()
                self.open_result(outcome="no_intent")
                self.journal(*entries)
                self.assertEqual(1, ticks.resync(self.client))
                self.assertEqual(["resync", "finish"], self.calls())

    def test_a_clerk_without_a_result_locks_at_once(self):
        self.journal(self.proposal, self.ack)
        for path in (self.adir / "result.json", self.receipt):
            path.unlink()
        store.update_json(self.adir / "attempt.json", phase="running", pgid=os.getpid())
        for live in (True, False):
            with self.subTest(live=live), mock.patch.object(ticks, "_runner_dead", return_value=not live):
                self.client.reset_mock()
                self.assertEqual(1, ticks.resync(self.client))
                self.assertEqual(["resync", "intent"] + ["running"] * live, self.calls())
        self.client.intent.side_effect = api.ApiError(409, "different intent")
        with redirect_stderr(io.StringIO()):
            self.assertEqual(0, ticks.resync(self.client))
            # settled later by a tick: still nothing without the lock
            self.open_result("unknown")
            self.assertFalse(runner.deliver_attempt(self.client, self.adir))
        self.client.finish.assert_not_called()
        # the coordinator ended the attempt in the app: its answer counts, the intent no longer
        self.client.resync.return_value["attempt"]["state"] = "abandoned"
        ticks.resync(self.client)
        self.client.finish.assert_called_once()
