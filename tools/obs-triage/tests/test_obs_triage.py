"""obs-triage: hermetic tests with stub ssh, work and claude programs."""

from __future__ import annotations

import contextlib
import io
import json
import os
import shlex
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "testkit"))

os.environ["COORD_SOURCE_FILE"] = os.devnull  # the host's real cutover switch never leaks into tests
import obs_triage as ot
from stubs import write_stub

TODAY = datetime.now().strftime("%Y-%m-%d")


def script(path: Path, body: str) -> str:
    return str(write_stub(path, "#!/bin/bash\n" + body))


KNOWN = [{"slug": "old-thing", "observation": "same"}]


class Stubs:
    """Stub programs in a temporary directory, wired through the OBS_TRIAGE_* variables."""

    def __init__(self, root: Path, *, pack_date: str = TODAY, answer: dict | None = None) -> None:
        self.root = root
        (root / "pack.json").write_text(json.dumps({"date": pack_date, "logs": {}, "metrics": {}}))
        (root / "items.json").write_text(
            json.dumps(
                {
                    "items": [
                        {"slug": "old-thing", "stage": "idea", "title": "Alt", "summary": "s", "updated_at": "2020-01-01T00:00:00Z"},
                        {"slug": "done-long-ago", "stage": "accepted", "title": "x", "updated_at": "2020-01-01T00:00:00Z"},
                    ],
                    "truncated": False,
                    "count": 2,
                    "next_cursor": None,
                }
            )
        )
        (root / "answer.json").write_text(json.dumps(answer or {"findings": [], "known": KNOWN, "note": "quiet"}))
        (root / "query-out.json").write_text(json.dumps({"results": [{"id": 1, "lines": ["10:00:00Z web/app info hello"]}]}))
        self.env = {
            "OBS_TRIAGE_STATE": str(root / "state"),
            "OBS_TRIAGE_SSH_BIN": script(
                root / "ssh",
                f'echo "$@" >> {root}/ssh.log\n'
                'case "${@: -1}" in\n'
                f"  *' pack') cat {root}/pack.json ;;\n"
                f"  *' deliver') cat > {root}/delivered.json; cat {root}/delivered.json >> {root}/all-delivered.jsonl;"
                f" echo >> {root}/all-delivered.jsonl; [ \"${{QUEUED:-1}}\" = 1 ] && echo 'obs-ctl: delivered';"
                " exit ${DELIVER_EXIT:-0} ;;\n"
                f"  *' launchd') cat > {root}/launchd.json; exit ${{LAUNCHD_EXIT:-0}} ;;\n"
                f"  *' login-weeknotes') cat > {root}/login.json; exit ${{LOGIN_EXIT:-0}} ;;\n"
                f"  *' query') cat > {root}/query-in.json; cat {root}/query-in.json >> {root}/all-queries.jsonl;"
                f" echo >> {root}/all-queries.jsonl; cat {root}/query-out.json; exit ${{QUERY_EXIT:-0}} ;;\n"
                "esac\n",
            ),
            "OBS_TRIAGE_WORK_BIN": script(
                root / "work",
                f'case "$1" in\n'
                f'  items) cat {root}/items.json ;;\n'
                f'  show) grep -qx "$2" {root}/created.log 2>/dev/null && exit 0; echo "work: HTTP 404: not found" >&2; exit 1 ;;\n'
                f'  upsert) printf "%s\\n" "$@" >> {root}/upserts.log; [ -n "$UPSERT_FAIL" ] && exit 1; echo "$2" >> {root}/created.log ;;\n'
                f"esac\n",
            ),
            # Prints what ``claude -p --output-format json --json-schema`` prints: one result event
            # whose ``structured_output`` is the answer (``model.txt`` overrides the reported model).
            "OBS_TRIAGE_CLAUDE_TOKEN_FILE": str(root / "no-token-file"),
            "OBS_TRIAGE_CLAUDE_BIN": script(
                root / "claude",
                f'printf "%s\\n" "$@" > {root}/claude-args.log\nenv > {root}/claude-env.log; pwd > {root}/claude-cwd.log\n'
                f'cat > {root}/prompt.txt\n'
                f'n=$(( $(cat {root}/rounds 2>/dev/null || echo 0) + 1 )); echo $n > {root}/rounds\n'
                f'cp {root}/prompt.txt {root}/prompt-$n.txt\n'
                f'a={root}/answer.json; [ -f {root}/answer-$n.json ] && a={root}/answer-$n.json\n'
                f'm=$(cat {root}/model.txt 2>/dev/null || echo {ot.MODEL})\n'
                'printf \'{"type":"result","subtype":"success","is_error":false,"modelUsage":{"%s":{}},"structured_output":%s}\' "$m" "$(cat "$a")"\n',
            ),
        }

    def delivered(self) -> dict:
        return dict(json.loads((self.root / "delivered.json").read_text()))


def finding(slug: str, **extra: str) -> dict[str, str]:
    return {
        "slug": slug,
        "title": "fractal: vault-Messwerte fehlen",
        "summary": "Seit zehn Stunden kommen keine Werte.",
        "evidence": "metrics.silent fractal {mountpoint=/vault} 10 h",
        "severity": "medium",
        "project": "graphyard",
        "next_action": "Collector prüfen",
        **extra,
    }


class RunTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        patcher = mock.patch.object(ot, "launchd_jobs", return_value=[])
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.tmp.cleanup)

    def run_with(self, stubs: Stubs, *args: str, deliver_exit: int = 0, queued: bool = True) -> int:
        env = {**stubs.env, "DELIVER_EXIT": str(deliver_exit), "QUEUED": "1" if queued else "0",
               # Never handed on: they would replace the claude-katharina login.
               "ANTHROPIC_API_KEY": "sk-test", "CLAUDE_CODE_OAUTH_TOKEN": "test"}  # fmt: skip
        with mock.patch.dict(os.environ, env):
            return ot.main(["run", *args])

    def test_an_unreadable_outbox_stops_the_day_before_investigation_or_reservations(self) -> None:
        stubs = Stubs(self.root, answer={"findings": [finding("one")], "known": [], "note": ""})
        state = self.root / "state"
        (state / "days").mkdir(parents=True)
        day = state / "days" / f"{TODAY}.json"
        existing = '{"attempted": ["previous"]}'
        day.write_text(existing)
        outbox = state / "undelivered.json"
        outbox.write_text('{"waiting":[]}')
        self.assertEqual(self.run_with(stubs), 1)
        self.assertFalse((self.root / "claude-args.log").exists())
        self.assertEqual(day.read_text(), existing)
        self.assertEqual(outbox.read_text(), '{"waiting":[]}')

    def test_empty_final_answer_is_skipped_and_catch_up_can_finish(self) -> None:
        stubs = Stubs(self.root, answer={"findings": [], "known": [], "note": "quiet"})
        self.assertEqual(self.run_with(stubs, "--unless-done", "--no-findings-push"), 0)
        result = stubs.delivered()
        self.assertEqual(result["status"], "skipped")
        self.assertIn("keine neuen oder bekannten Befunde", result["message"])
        self.assertFalse((self.root / "state/launchd-daily.json").exists())
        stubs = Stubs(self.root, answer={"findings": [], "known": KNOWN, "note": "Service stopped and restarted"})
        self.assertEqual(self.run_with(stubs, "--unless-done"), 0)
        self.assertEqual(stubs.delivered()["status"], "ok")
        self.assertEqual((self.root / "rounds").read_text().strip(), "2")

    def test_completed_day_can_report_an_interrupted_weekly_review(self) -> None:
        answer = {"findings": [finding("one")], "known": [], "note": "The weekly review was interrupted."}
        stubs = Stubs(self.root, answer=answer)
        self.assertEqual(self.run_with(stubs), 0)
        self.assertEqual(stubs.delivered()["status"], "ok")
        self.assertTrue((self.root / "upserts.log").exists())

    def test_explicit_stop_precedes_unanswered_final_queries(self) -> None:
        answer = {"findings": [finding("one")], "known": [], "note": "INCOMPLETE: blocked", "queries": [{"id": 1}]}
        stubs = Stubs(self.root, answer=answer)
        with mock.patch.object(ot, "MAX_ROUNDS", 1):
            self.assertEqual(self.run_with(stubs), 0)
        self.assertEqual(stubs.delivered()["status"], "skipped")
        self.assertFalse((self.root / "upserts.log").exists())
        self.assertFalse((self.root / "state/launchd-daily.json").exists())

    def test_stopped_review_skips_even_with_partial_findings(self) -> None:
        for field, text in (("notes", "Review stopped after round 2: the round-3 response was blocked"),
                            ("note", "Do not read the empty result as a clean day"),
                            ("note", "Die Untersuchung wurde abgebrochen.")):
            with self.subTest(field=field, text=text):
                answer = {"findings": [finding("one")], "known": KNOWN, field: text}
                stubs = Stubs(self.root, answer=answer)
                self.assertEqual(self.run_with(stubs), 0)
                result = stubs.delivered()
                self.assertEqual(result["status"], "skipped")
                self.assertIn("Untersuchung abgebrochen", result["message"])
                self.assertNotIn(text, result["message"])
                self.assertFalse((self.root / "upserts.log").exists())
                self.assertFalse((self.root / "state/launchd-daily.json").exists())
                self.assertIn(answer, [r["answer"] for r in ot.day_attempts(self.root / "state/runs", TODAY)])

    def test_a_quiet_day_sends_nothing_but_records_the_triage(self) -> None:
        stubs = Stubs(self.root)

        self.assertEqual(self.run_with(stubs), 0)

        result = stubs.delivered()
        self.assertEqual((result["status"], result["message"], result["new_items"]), ("ok", "", []))
        args = (self.root / "claude-args.log").read_text().split("\n")
        self.assertEqual(args[:5], ["-p", "--model", "claude-opus-5-5", "--effort", "medium"])
        for flag in ("--restricted", "--safe-mode", "--disable-slash-commands", "--strict-mcp-config",
                     "--no-session-persistence"):  # fmt: skip
            self.assertIn(flag, args)
        for flag, value in (("--tools", ""), ("--setting-sources", ""), ("--output-format", "json"),
                            ("--permission-mode", "dontAsk"), ("--mcp-config", '{"mcpServers":{}}')):  # fmt: skip
            self.assertEqual(args[args.index(flag) + 1], value, flag)
        self.assertEqual(json.loads(args[args.index("--json-schema") + 1]), json.loads(ot.SCHEMA.read_text()))
        for absent in ("--fallback-model", "--dangerously-skip-permissions", "--allowedTools", "--add-dir"):
            self.assertNotIn(absent, args)
        environment = dict(line.split("=", 1) for line in (self.root / "claude-env.log").read_text().splitlines()
                           if "=" in line)  # fmt: skip
        self.assertEqual(environment["CLAUDE_CONFIG_DIR"], str(Path.home() / ".claude-katharina"))
        self.assertNotIn("ANTHROPIC_API_KEY", environment)
        self.assertNotIn("CLAUDE_CODE_OAUTH_TOKEN", environment)
        cwd = Path((self.root / "claude-cwd.log").read_text().strip()).resolve()
        self.assertEqual(cwd.parent, (self.root / "state/work").resolve())
        self.assertEqual(environment["CLAUDE_CODE_TMPDIR"], str(cwd))
        self.assertFalse(cwd.exists())  # the fresh work directory is gone after the round
        prompt = (self.root / "prompt.txt").read_text()
        self.assertIn("Daily observability review", prompt)
        self.assertIn('"old-thing"', prompt)
        self.assertNotIn("done-long-ago", prompt)
        self.assertTrue(list((self.root / "state/runs").glob(f"{TODAY}-*.json")))

    def test_the_katharina_token_file_is_the_login_where_stored(self) -> None:
        token = self.root / "oauth-token"
        env = {"OBS_TRIAGE_CLAUDE_TOKEN_FILE": str(token), "CLAUDE_CODE_OAUTH_TOKEN": "inherited",
               "ANTHROPIC_API_KEY": "sk-test"}  # fmt: skip
        with mock.patch.dict(os.environ, env):
            self.assertNotIn("CLAUDE_CODE_OAUTH_TOKEN", ot.model_env(self.root))
            token.write_text("from-the-file\n")
            pinned = ot.model_env(self.root)
        self.assertEqual(pinned["CLAUDE_CODE_OAUTH_TOKEN"], "from-the-file")
        self.assertEqual(pinned["CLAUDE_CONFIG_DIR"], str(Path.home() / ".claude-katharina"))
        self.assertNotIn("ANTHROPIC_API_KEY", pinned)

    def test_claude_diagnostics_are_logged_without_the_token(self) -> None:
        token = self.root / "oauth-token"
        token.write_text("secret-value-123\n")
        claude = self.root / "echo-claude"
        claude.write_text('#!/bin/bash\ncat > /dev/null\necho "boom $CLAUDE_CODE_OAUTH_TOKEN" >&2\nexit 1\n')
        claude.chmod(0o755)
        env = {"OBS_TRIAGE_CLAUDE_TOKEN_FILE": str(token), "OBS_TRIAGE_CLAUDE_BIN": str(claude),
               "OBS_TRIAGE_STATE": str(self.root / "state")}  # fmt: skip
        (self.root / "state").mkdir()
        logged = []
        with mock.patch.dict(os.environ, env), mock.patch.object(ot, "log", logged.append), \
                self.assertRaises(ot.Skipped):
            ot.run_model("prompt", 600)
        self.assertTrue(logged)
        self.assertNotIn("secret-value-123", " ".join(logged))
        self.assertIn("<redacted>", " ".join(logged))
        # A JSON result that spells the token with escapes is decoded first, then redacted.
        escaped = '{"type": "result", "is_error": true, "result": "' + "x" * 290 + '\\u0073ecret-value-123"}'
        self.assertEqual(json.loads(escaped)["result"][290:], "secret-value-123")
        logged.clear()
        with mock.patch.object(ot, "log", logged.append), self.assertRaises(ot.Skipped):
            ot.model_answer(1, escaped, "", "secret-value-123")
        self.assertNotIn("secret", " ".join(logged))  # not even the part before the 300-character cut
        answer = {"findings": [{"title": "t secret-value-123"}], "known": [], "note": "secret-value-123"}
        event = {"type": "result", "is_error": False, "modelUsage": {ot.MODEL: {}}, "structured_output": answer}
        got = ot.model_answer(0, json.dumps(event), "", "secret-value-123")
        self.assertEqual(got["note"], "<redacted>")
        self.assertNotIn("secret-value", json.dumps(got))

    def test_daily_counter_window_survives_retries_until_the_investigation_finishes(self) -> None:
        stubs = Stubs(self.root)
        state = self.root / "state"
        state.mkdir()
        baseline = state / "launchd-daily.json"
        original = {"epoch": 123, "runs": {"worker": 3, "unsampled": 4}}
        baseline.write_text(json.dumps(original))
        job = {"label": "worker", "runs": 8, "last_exit": "0"}
        answer = {"findings": [], "known": KNOWN, "note": ""}
        with mock.patch.object(ot, "launchd_jobs", return_value=[job]), mock.patch.object(ot, "run_model") as model:
            for outcome, status in [(ot.Skipped("quota"), "skipped"), (RuntimeError("aborted"), "failed"),
                                    ({**answer, "queries": [{"id": 1}]}, "failed")]:
                with self.subTest(status=status, outcome=outcome), mock.patch.object(ot, "MAX_ROUNDS", 1):
                    model.side_effect = [outcome]
                    self.assertEqual(self.run_with(stubs), 0)
                    self.assertEqual(stubs.delivered()["status"], status)
                    self.assertIn('"runs_since_last_day": 5', model.call_args.args[0])
                    self.assertEqual(json.loads(baseline.read_text()), original)

            model.side_effect = None
            model.return_value = answer
            self.assertEqual(self.run_with(stubs, "--dry-run"), 0)
            self.assertEqual(json.loads(baseline.read_text()), original)
            self.assertEqual(self.run_with(stubs, queued=False), 1)
            self.assertIn('"runs_since_last_day": 5', model.call_args.args[0])
            confirmed = json.loads(baseline.read_text())
            self.assertEqual(confirmed["runs"], {"worker": 8, "unsampled": 4})

            job["runs"] = 9
            with mock.patch.dict(os.environ, stubs.env):
                self.assertTrue(ot.deliver())
            self.assertEqual(json.loads(baseline.read_text()), confirmed)
            self.assertEqual(self.run_with(stubs), 0)
            self.assertIn('"runs_since_last_day": 1', model.call_args.args[0])

    def test_window_reports_new_and_reset_jobs_again_after_a_failed_investigation(self) -> None:
        stubs = Stubs(self.root)
        state = self.root / "state"
        state.mkdir()
        (state / "launchd-daily.json").write_text(json.dumps({"epoch": 123, "runs": {"reset": 50}}))
        jobs = [{"label": "new", "runs": 10, "last_exit": "1"}, {"label": "reset", "runs": 5, "last_exit": "0"}]
        with mock.patch.object(ot, "launchd_jobs", return_value=jobs), mock.patch.object(ot, "run_model") as model:
            model.side_effect = [ot.Skipped("quota"), {"findings": [], "known": KNOWN}]
            for new_count, reset_count in [(10, 5), (300, 12)]:
                jobs[0]["runs"], jobs[1]["runs"] = new_count, reset_count
                self.assertEqual(self.run_with(stubs), 0)
                for job, delta in zip(jobs, [None, reset_count], strict=True):
                    self.assertIn(json.dumps({**job, "runs_since_last_day": delta}, sort_keys=True),
                                  model.call_args.args[0])

    def test_new_findings_become_items_and_one_digest(self) -> None:
        answer = {
            "findings": [finding("fractal-vault-silent"), finding("old-thing"), finding("Bad Slug"),
                         finding("leaky-one", summary="Kontakt bob@example.org")],
            "known": [{"slug": "old-thing", "observation": "same"}],
            "note": "",
        }
        stubs = Stubs(self.root, answer=answer)

        self.assertEqual(self.run_with(stubs), 0)

        upserts = (self.root / "upserts.log").read_text().split("\n")
        self.assertEqual(upserts[:2], ["upsert", f"obs-{TODAY}-1"])
        for flag, value in (("--stage", "idea"), ("--project", "graphyard"), ("--campaign", "obs-triage")):
            self.assertEqual(upserts[upserts.index(flag) + 1], value)
        self.assertEqual(upserts.count("upsert"), 2)
        self.assertIn("Kontakt <mail>", upserts)  # masked, not dropped
        result = stubs.delivered()
        self.assertEqual([i["slug"] for i in result["new_items"]], [f"obs-{TODAY}-1", f"obs-{TODAY}-2"])
        self.assertIn("2 neue Auffälligkeiten", result["message"])
        self.assertIn(f"• obs-{TODAY}-1 [medium]", result["message"])
        # The bad slug is lost and counted by severity; "old-thing" exists and is not lost.
        self.assertTrue(result["message"].endswith("\n⚠️ 1 Befund verworfen [1 medium], Titel und Grund im Lauf-Bericht"))
        self.assertEqual(ot.digest_safe({**result, "format": 2})["message"], result["message"])
        self.assertEqual(
            result["detail"],
            "2 new, 1 known, 2 dropped, 0 ledger writes failed or undecided; dropped: "
            "[medium] fractal: vault-Messwerte fehlen (slug exists); [medium] fractal: vault-Messwerte fehlen (bad slug)",
        )
        report = json.loads(next((self.root / "state/runs").glob(f"{TODAY}-*.json")).read_text())
        self.assertEqual(
            [(d["slug"], d["severity"], d["reason"]) for d in report["dropped"]],
            [("obs-old-thing", "medium", "slug exists (an item the model should have counted as known)"),
             ("(bad slug)", "medium", "bad slug")],
        )  # fmt: skip

        # A rerun the same day neither creates nor announces them again.
        self.assertEqual(self.run_with(stubs), 0)
        self.assertEqual((self.root / "upserts.log").read_text().split("\n").count("upsert"), 2)
        self.assertEqual(stubs.delivered()["new_items"], [])

    def test_journal_cutover_keeps_the_result_and_suppresses_the_routine_message(self) -> None:
        stubs = Stubs(self.root, answer={"findings": [finding("invented-finding")], "known": []})
        self.assertEqual(self.run_with(stubs, "--no-findings-push"), 0)
        result = stubs.delivered()
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["message"], "")
        self.assertEqual([item["slug"] for item in result["new_items"]], [f"obs-{TODAY}-1"])

    def test_journal_cutover_keeps_same_day_high_findings(self) -> None:
        stubs = Stubs(self.root, answer={"findings": [
            finding("invented-medium"), finding("invented-high", severity="high")], "known": []})
        self.assertEqual(self.run_with(stubs, "--no-findings-push"), 0)
        result = stubs.delivered()
        self.assertEqual(len(result["new_items"]), 2)
        self.assertIn("[high]", result["message"])
        self.assertNotIn("[medium]", result["message"])

    def test_journal_cutover_preserves_notices_for_findings_without_an_item(self) -> None:
        stubs = Stubs(self.root, answer={"findings": [finding("Bad Slug")], "known": []})
        self.assertEqual(self.run_with(stubs, "--no-findings-push"), 0)
        self.assertIn("Befund verworfen", stubs.delivered()["message"])

    def test_dry_run_creates_and_delivers_nothing(self) -> None:
        stubs = Stubs(self.root, answer={"findings": [finding("brand-new-thing")], "known": [], "note": ""})

        self.assertEqual(self.run_with(stubs, "--dry-run"), 0)

        self.assertFalse((self.root / "upserts.log").exists())
        self.assertFalse((self.root / "delivered.json").exists())

    def test_a_used_up_limit_skips_without_any_other_model(self) -> None:
        stubs = Stubs(self.root)
        script(self.root / "claude", f"cat >/dev/null; echo x >> {self.root}/rounds\n"
               "echo '{\"type\":\"result\",\"is_error\":true,\"api_error_status\":429,\"result\":\"limit\"}'; exit 1\n")

        self.assertEqual(self.run_with(stubs), 0)

        result = stubs.delivered()
        self.assertEqual(result["status"], "skipped")
        self.assertEqual(result["detail"], "Claude-Kontingent ist aufgebraucht (HTTP 429)")
        self.assertIn("übersprungen", result["message"])
        self.assertEqual((self.root / "rounds").read_text().split(), ["x"])  # one call, no retry elsewhere

    def test_another_api_error_is_a_skip_with_its_status(self) -> None:
        stubs = Stubs(self.root)
        script(self.root / "claude", "cat >/dev/null\n"
               "echo '{\"type\":\"result\",\"is_error\":true,\"api_error_status\":529,\"result\":\"overloaded hunter2\"}'; exit 1\n")
        self.assertEqual(self.run_with(stubs), 0)
        self.assertEqual(stubs.delivered()["detail"], "Claude meldete einen API-Fehler (HTTP 529)")
        self.assertNotIn("hunter2", stubs.delivered()["message"])

    def test_an_answer_from_another_model_is_a_skip(self) -> None:
        for model in ("claude-sonnet-5-5", f"{ot.MODEL}\":{{}},\"claude-haiku-5-5"):
            with self.subTest(model=model):
                (self.root / "model.txt").write_text(model)
                stubs = Stubs(self.root, answer={"findings": [finding("brand-new-thing")], "known": [], "note": ""})
                self.assertEqual(self.run_with(stubs), 0)
                self.assertEqual(stubs.delivered()["detail"], "Claude antwortete nicht mit dem verlangten Modell")
                self.assertFalse((self.root / "upserts.log").exists())

    def test_a_stale_pack_fails_the_day_with_a_message(self) -> None:
        stubs = Stubs(self.root, pack_date="2020-01-01")

        self.assertEqual(self.run_with(stubs), 0)

        result = stubs.delivered()
        self.assertEqual(result["status"], "failed")
        self.assertIn("2020-01-01", result["detail"])

    def test_a_failed_delivery_exits_1_and_is_kept(self) -> None:
        self.assertEqual(self.run_with(Stubs(self.root), deliver_exit=1, queued=False), 1)
        self.assertTrue((self.root / "state/undelivered.json").exists())

    def test_an_unconfirmed_result_is_kept_and_sent_first_next_time(self) -> None:
        stubs = Stubs(self.root)
        self.assertEqual(self.run_with(stubs, deliver_exit=3, queued=False), 1)
        self.assertTrue((self.root / "state/undelivered.json").exists())

        self.assertEqual(self.run_with(stubs, deliver_exit=3, queued=False), 1)
        self.assertEqual(len(json.loads((self.root / "state/undelivered.json").read_text())), 2)

        self.assertEqual(self.run_with(stubs), 0)

        lines = [l for l in (self.root / "all-delivered.jsonl").read_text().splitlines() if l.strip()]
        self.assertEqual(len(lines), 1 + 2 + 3)
        self.assertFalse((self.root / "state/undelivered.json").exists())

    def test_a_failed_ledger_write_is_reported_with_its_title(self) -> None:
        stubs = Stubs(self.root, answer={"findings": [finding("one-thing")], "known": [], "note": ""})
        with mock.patch.dict(os.environ, {"UPSERT_FAIL": "1"}):
            self.assertEqual(self.run_with(stubs), 0)
        self.assertEqual(stubs.delivered()["status"], "failed")
        self.assertIn(f"nicht (sicher) angelegt: obs-{TODAY}-1 [medium]", stubs.delivered()["message"])
        self.assertNotIn("vault-Messwerte", stubs.delivered()["message"])  # no model text in Telegram

    def test_a_used_up_budget_is_a_skip(self) -> None:
        stubs = Stubs(self.root)
        with mock.patch.object(ot, "TRIAGE_BUDGET", 30):
            self.assertEqual(self.run_with(stubs), 0)
        self.assertEqual(stubs.delivered()["status"], "skipped")
        self.assertFalse((self.root / "rounds").exists())

    def test_a_missing_claude_binary_is_a_skip(self) -> None:
        stubs = Stubs(self.root)
        stubs.env["OBS_TRIAGE_CLAUDE_BIN"] = str(self.root / "no-such-claude")
        self.assertEqual(self.run_with(stubs), 0)
        self.assertEqual(stubs.delivered()["status"], "skipped")
        self.assertEqual(stubs.delivered()["detail"], "Claude startete nicht (FileNotFoundError)")

    def test_an_incomplete_ledger_list_fails_closed(self) -> None:
        stubs = Stubs(self.root)
        data = json.loads((self.root / "items.json").read_text())
        data["next_cursor"] = "abc"
        (self.root / "items.json").write_text(json.dumps(data))
        self.assertEqual(self.run_with(stubs), 0)
        self.assertEqual(stubs.delivered()["status"], "failed")
        self.assertFalse((self.root / "claude-args.log").exists())

    def test_claude_failure_is_a_skip(self) -> None:
        stubs = Stubs(self.root)
        script(self.root / "claude", "cat >/dev/null; echo boom >&2; exit 4\n")

        self.assertEqual(self.run_with(stubs), 0)

        self.assertEqual(stubs.delivered()["status"], "skipped")
        self.assertEqual(stubs.delivered()["detail"], "Claude endete mit exit 4")
        self.assertNotIn("boom", stubs.delivered()["message"])

    def test_a_round_over_its_time_is_a_skip_and_its_process_group_is_killed(self) -> None:
        stubs = Stubs(self.root)
        script(self.root / "claude", f"cat >/dev/null; sleep 30 & echo $! > {self.root}/child.pid; wait\n")
        started = time.monotonic()
        with mock.patch.dict(os.environ, stubs.env), mock.patch.object(ot, "MIN_ROUND", 0), \
                self.assertRaises(ot.Skipped) as raised:  # fmt: skip
            ot.run_model("x", timeout=1)
        self.assertLess(time.monotonic() - started, 10)
        self.assertEqual(str(raised.exception), "Claude brauchte für eine Runde länger als 0 Minuten")
        child = int((self.root / "child.pid").read_text())
        time.sleep(0.2)
        with self.assertRaises(ProcessLookupError):
            os.kill(child, 0)

    def test_a_round_over_its_time_logs_claudes_last_diagnostic_without_the_token(self) -> None:
        token = self.root / "oauth-token"
        token.write_text("secret-value-123\n")
        claude = self.root / "slow-claude"
        claude.write_text('#!/bin/bash\ncat > /dev/null\necho "retrying $CLAUDE_CODE_OAUTH_TOKEN" >&2\nsleep 30\n')
        claude.chmod(0o755)
        env = {"OBS_TRIAGE_CLAUDE_TOKEN_FILE": str(token), "OBS_TRIAGE_CLAUDE_BIN": str(claude),
               "OBS_TRIAGE_STATE": str(self.root / "state")}  # fmt: skip
        (self.root / "state").mkdir()
        logged = []
        with mock.patch.dict(os.environ, env), mock.patch.object(ot, "MIN_ROUND", 0), \
                mock.patch.object(ot, "log", logged.append), self.assertRaises(ot.Skipped):  # fmt: skip
            ot.run_model("prompt", timeout=1)
        self.assertEqual(logged, ["claude killed after 1 s: retrying <redacted>"])


    def query(self, text: str, **extra: object) -> dict[str, object]:
        return {"kind": "loki", "query": text, "start": "-2h", "end": "", "limit": 0, "step": 0, "why": "look", **extra}

    def test_queries_run_on_macmini_and_their_results_reach_the_next_round(self) -> None:
        stubs = Stubs(self.root)
        first = {"notes": "rustfs looks odd", "queries": [self.query('{host="fractal"}')], "findings": [finding("ignored")],
                 "known": [], "note": ""}  # fmt: skip
        (self.root / "answer-1.json").write_text(json.dumps(first))
        (self.root / "answer-2.json").write_text(
            json.dumps({"notes": "", "queries": [], "findings": [finding("vault-silent")], "known": [], "note": "ok"})
        )

        self.assertEqual(self.run_with(stubs), 0)

        sent = json.loads((self.root / "query-in.json").read_text())
        self.assertEqual(sent, {"queries": [{"kind": "loki", "query": '{host="fractal"}', "start": "-2h", "end": "",
                                             "limit": 200}]})  # fmt: skip
        second = (self.root / "prompt-2.txt").read_text()
        self.assertIn("rustfs looks odd", second)
        self.assertIn("web/app info hello", second)
        self.assertTrue(second.startswith((self.root / "prompt-1.txt").read_text().split("## Investigation so far")[0]))
        self.assertEqual([i["slug"] for i in stubs.delivered()["new_items"]], [f"obs-{TODAY}-1"])
        report = json.loads(next((self.root / "state/runs").glob("*.json")).read_text())
        self.assertEqual([r["queries"] for r in report["rounds"]], [1, 0])

    def test_the_last_round_must_answer(self) -> None:
        stubs = Stubs(self.root)
        always = {"notes": "more", "queries": [self.query("{}")], "findings": [finding("late-one")], "known": [],
                  "note": ""}  # fmt: skip
        (self.root / "answer.json").write_text(json.dumps(always))

        with mock.patch.object(ot, "MAX_ROUNDS", 3):
            self.assertEqual(self.run_with(stubs), 0)

        self.assertEqual((self.root / "rounds").read_text().strip(), "3")
        self.assertIn("Round 3 of 3: the last one", (self.root / "prompt-3.txt").read_text())
        self.assertEqual(len([l for l in (self.root / "all-queries.jsonl").read_text().splitlines() if l]), 2)
        self.assertEqual([i["slug"] for i in stubs.delivered()["new_items"]], [f"obs-{TODAY}-1"])
        self.assertEqual(stubs.delivered()["status"], "failed")
        self.assertIn("Untersuchung nicht abgeschlossen", stubs.delivered()["message"])

    def test_a_round_is_final_when_the_budget_runs_low(self) -> None:
        stubs = Stubs(self.root)
        (self.root / "answer.json").write_text(
            json.dumps({"notes": "", "queries": [self.query("{}")], "findings": [], "known": [], "note": ""})
        )
        with mock.patch.object(ot, "TRIAGE_BUDGET", ot.FINAL_RESERVE - 1):
            self.assertEqual(self.run_with(stubs), 0)
        self.assertEqual((self.root / "rounds").read_text().strip(), "1")
        self.assertFalse((self.root / "all-queries.jsonl").exists())

    def test_failed_queries_come_back_as_errors_and_the_review_goes_on(self) -> None:
        stubs = Stubs(self.root)
        first = {"notes": "n", "queries": [self.query("{}"), self.query("{a}")], "findings": [], "known": [], "note": ""}
        (self.root / "answer-1.json").write_text(json.dumps(first))
        with mock.patch.dict(os.environ, {"QUERY_EXIT": "2"}):
            self.assertEqual(self.run_with(stubs), 0)
        second = (self.root / "prompt-2.txt").read_text()
        self.assertEqual(second.count("queries did not run (exit 2"), 2)

    def test_a_lone_surrogate_in_a_query_does_not_end_the_review(self) -> None:
        stubs = Stubs(self.root)
        first = {"notes": "n\udc80", "queries": [self.query("{x=\"\udc80\"}")], "findings": [], "known": [], "note": ""}
        (self.root / "answer-1.json").write_text(json.dumps(first))
        self.assertEqual(self.run_with(stubs), 0)
        self.assertEqual((self.root / "rounds").read_text().strip(), "2")

    def test_data_sits_in_named_tags_after_the_brief(self) -> None:
        stubs = Stubs(self.root)
        first = {"notes": "lead one", "queries": [self.query("{}")], "findings": [], "known": [], "note": ""}
        (self.root / "answer-1.json").write_text(json.dumps(first))
        self.assertEqual(self.run_with(stubs), 0)
        second = (self.root / "prompt-2.txt").read_text()
        brief, data = second.split("\n## Input data\n", 1)
        self.assertTrue(brief.startswith("# Daily observability review"))
        for tag in ("evidence_pack", "launchd_jobs", "ledger_items"):
            self.assertEqual((data.count(f"<{tag}>"), data.count(f"</{tag}>")), (1, 1), tag)
        self.assertIn('<notes round="1">\nlead one\n</notes>', data)
        self.assertIn('<query_results round="1">', data)
        self.assertNotIn("cut to", data)

    def test_a_closed_item_stays_visible_while_runs_still_match_it(self) -> None:
        runs = self.root / "state/runs"
        runs.mkdir(parents=True)
        report = {"answer": {"findings": [], "known": [{"slug": "done-long-ago", "observation": "again"}]}}
        for days_ago, suffix, visible in ((ot.RECENT_DAYS, ".json", True), (ot.RECENT_DAYS + 1, ".json", False),
                                          (1, ".dry.json", False)):  # fmt: skip
            with self.subTest(days_ago=days_ago, suffix=suffix):
                day = (datetime.fromisoformat(TODAY) - timedelta(days=days_ago)).strftime("%Y-%m-%d")
                path = runs / f"{day}-073000-1{suffix}"
                path.write_text(json.dumps({"date": day, **report}))
                # A run that was skipped has no answer and hides nothing.
                (runs / f"{day}-073000-2.json").write_text(json.dumps({"date": day, "result": {"status": "skipped"}}))
                self.assertEqual(self.run_with(Stubs(self.root)), 0)
                items = (self.root / "prompt.txt").read_text().split("<ledger_items>")[-1]
                self.assertEqual("done-long-ago" in items, visible)
                path.unlink()

    def refusing_claude(self) -> None:
        script(self.root / "claude", f"cat >/dev/null; echo x >> {self.root}/rounds\n"
               "echo '{\"type\":\"result\",\"is_error\":true,\"api_error_status\":null,\"result\":"
               "\"API Error: Opus 5.5\\u0027s safeguards flagged this message "
               "(https://www.anthropic.com/legal/aup).\"}'; exit 1\n")

    def test_a_refusal_is_its_own_skip_and_the_next_attempt_cuts_the_data(self) -> None:
        stubs = Stubs(self.root)
        (self.root / "pack.json").write_text(json.dumps({"date": TODAY, "logs": {"lines": ["a" * 1000]}}))
        (self.root / "query-out.json").write_text(json.dumps({"results": [{"id": 1, "lines": ["q" * 1000]}]}))
        self.refusing_claude()

        self.assertEqual(self.run_with(stubs, "--unless-done"), 0)

        result = stubs.delivered()
        self.assertEqual(result["status"], "skipped")
        self.assertEqual(result["detail"], "Claude lehnte die Anfrage ab (Schutzfilter)")
        self.assertEqual(ot.digest_safe({**result, "format": 2})["message"], result["message"])
        (report,) = ot.day_attempts(self.root / "state/runs", TODAY)
        self.assertEqual((report["refused"], report["refused_round"]), (True, 1))

        # The catch-up: the same day again, with every text value of the data cut short.
        stubs = Stubs(self.root)
        (self.root / "pack.json").write_text(json.dumps({"date": TODAY, "logs": {"lines": ["a" * 1000]}}))
        (self.root / "query-out.json").write_text(json.dumps({"results": [{"id": 1, "lines": ["q" * 1000]}]}))
        (self.root / "rounds").unlink()
        (self.root / "answer-1.json").write_text(json.dumps(
            {"notes": "n", "queries": [self.query("{" + "z" * 1000 + "}")], "findings": [], "known": [],
             "note": ""}))  # fmt: skip
        self.assertEqual(self.run_with(stubs, "--unless-done"), 0)

        first, second = ((self.root / f"prompt-{n}.txt").read_text() for n in (1, 2))
        self.assertIn(f"cut to {ot.COMPACT_TEXT} characters", first)
        self.assertIn("a" * ot.COMPACT_TEXT + ot.CUT, first)
        self.assertNotIn("a" * (ot.COMPACT_TEXT + 1), first)
        self.assertIn("q" * ot.COMPACT_TEXT + ot.CUT, second)
        self.assertNotIn("q" * (ot.COMPACT_TEXT + 1), second)
        self.assertNotIn("z" * ot.COMPACT_TEXT, second)  # the carried query text is cut too
        self.assertIn("z" * 1000, (self.root / "query-in.json").read_text())  # but runs in full
        self.assertEqual(stubs.delivered()["status"], "ok")
        # (Within one second the tests' single process reuses the report name: the newest is the catch-up.)
        newest = max((self.root / "state/runs").glob(f"{TODAY}-*.json"), key=lambda p: p.stat().st_mtime_ns)
        self.assertTrue(json.loads(newest.read_text())["compact"])

    def test_a_refusal_without_an_error_flag_is_still_a_refusal(self) -> None:
        stubs = Stubs(self.root)
        script(self.root / "claude", "cat >/dev/null\n"
               f"echo '{{\"type\":\"result\",\"is_error\":false,\"stop_reason\":\"refusal\","
               f"\"modelUsage\":{{\"{ot.MODEL}\":{{}}}},\"result\":\"\"}}'\n")
        self.assertEqual(self.run_with(stubs), 0)
        self.assertEqual(stubs.delivered()["detail"], "Claude lehnte die Anfrage ab (Schutzfilter)")
        (report,) = ot.day_attempts(self.root / "state/runs", TODAY)
        self.assertTrue(report["refused"])

    def test_the_result_is_in_the_outbox_before_the_report_says_ok(self) -> None:
        stubs = Stubs(self.root)
        seen: list[bool] = []
        real = ot.write_atomic

        def spy(path: Path, text: str) -> None:
            if path.parent.name == "runs" and '"result"' in text:
                seen.append((self.root / "state/undelivered.json").exists())
            real(path, text)

        with mock.patch.object(ot, "write_atomic", spy):
            self.assertEqual(self.run_with(stubs), 0)
        self.assertEqual(seen, [True])

    def test_unless_done_runs_again_only_until_the_day_is_ok(self) -> None:
        stubs = Stubs(self.root)
        script(self.root / "claude", "cat >/dev/null; exit 4\n")
        self.assertEqual(self.run_with(stubs, "--unless-done"), 0)
        self.assertEqual(stubs.delivered()["status"], "skipped")

        stubs = Stubs(self.root)  # Claude works again: the catch-up runs the day
        self.assertEqual(self.run_with(stubs, "--unless-done"), 0)
        self.assertEqual(stubs.delivered()["status"], "ok")
        self.assertEqual((self.root / "rounds").read_text().strip(), "1")
        self.assertNotIn("cut to", (self.root / "prompt-1.txt").read_text())  # no refusal: the data stays whole

        (self.root / "delivered.json").unlink()
        logged: list[str] = []
        with mock.patch.object(ot, "log", logged.append):
            self.assertEqual(self.run_with(stubs, "--unless-done"), 0)
        self.assertEqual((self.root / "rounds").read_text().strip(), "1")  # no further model call
        self.assertIn(f"{TODAY}: already ok, nothing to catch up", logged)
        self.assertFalse((self.root / "delivered.json").exists())  # nothing waited

        # Without the option a run happens anyway (the manual rerun).
        self.assertEqual(self.run_with(stubs), 0)
        self.assertEqual((self.root / "rounds").read_text().strip(), "2")

    def test_unless_done_still_delivers_a_waiting_ok_result(self) -> None:
        stubs = Stubs(self.root)
        self.assertEqual(self.run_with(stubs, "--unless-done", deliver_exit=1), 1)
        self.assertTrue((self.root / "state/undelivered.json").exists())
        self.assertEqual(self.run_with(stubs, "--unless-done"), 0)
        self.assertEqual((self.root / "rounds").read_text().strip(), "1")
        self.assertFalse((self.root / "state/undelivered.json").exists())

    def test_dry_runs_do_not_count_as_done(self) -> None:
        stubs = Stubs(self.root)
        self.assertEqual(self.run_with(stubs, "--dry-run"), 0)
        self.assertEqual(self.run_with(stubs, "--unless-done"), 0)
        self.assertEqual((self.root / "rounds").read_text().strip(), "2")

    def test_old_results_give_way_when_they_grow_too_large(self) -> None:
        stubs = Stubs(self.root)
        (self.root / "query-out.json").write_text(json.dumps({"results": [{"id": 1, "lines": ["x" * 4000]}]}))
        (self.root / "answer.json").write_text(
            json.dumps({"notes": "keep me", "queries": [self.query("{}")], "findings": [], "known": [], "note": ""})
        )
        with mock.patch.object(ot, "MAX_DRILL_BYTES", 6000), mock.patch.object(ot, "MAX_ROUNDS", 4):
            self.assertEqual(self.run_with(stubs), 0)
        last = (self.root / "prompt-4.txt").read_text()
        self.assertEqual(last.count("dropped for space"), 2)
        self.assertEqual(last.count("keep me"), 3)


class UnitTests(unittest.TestCase):
    def test_a_text_naming_a_credential_is_withheld_whole(self) -> None:
        for text in (
            "app logged password=hunter2secret",
            'token "synthetic value"',
            "Authorization: ApiKey\r\n\tsample-secret",
            "failed\x00Authorization: Bearer abc",
            "pass word: x",
            "PASS\u200bWORD=x",
            "pass\x9bword=x",
            'Cookie: a=1; sid=x',
            "ＰＡＳＳＷＯＲＤ=x",  # full-width: not in the allowed characters
            "password=" + "ab12cd34ef56gh78ij90kl12mn34 quiet phrase",
            "Basic dXNlcjpwYXNz",
            "key=abc",
            "auth=hunter2 accepted",
            "session abc123 reused",
            "x\x00auth=hunter2",
            "x\x00au\x00th=demo42",
            "harmless\x00text",
            "au\u200bth=demo42",
            "au\u0301th=demo42",
            "au\u3164th=demo42",
            "au\u1160th=demo42",
            "аuth=demo42",  # Cyrillic a
            "auth²=demo42",
            "se²cret=demo42",
            "auéth=demo42",
            "redis-password@prod.example=demo42",
            "ＰＡＳＳ=x",
            "Paßwort=x",
            "außth=demo42",
            "seßcret=demo42",
            "paßßword=x",
            "auäth=demo42",
        ):
            answer = {"findings": [finding("cred-one", evidence=text, title=text)]}
            accepted, _dropped = ot.valid_findings(answer, set(), "studio:/r.json")
            report = "studio:/x/runs/r.json"
            accepted, _dropped = ot.valid_findings(answer, set(), report)
            self.assertEqual(accepted[0]["title"], "Befund-Text zurückgehalten (runs/r.json)", text)
            self.assertEqual(accepted[0]["evidence"], f"zurückgehalten, siehe Lauf-Bericht {report}", text)

    def test_markers_carry_a_fingerprint_and_nothing_else(self) -> None:
        evidence = "heis ssh.service 03:12Z: [secret:password hun…(12)] in a debug line"
        accepted, _dropped = ot.valid_findings({"findings": [finding("marker-one", evidence=evidence)]}, set())
        self.assertEqual(accepted[0]["evidence"], evidence)
        for loose in (
            "[secret:password hunter2] leaked",
            "[secret:password quiet phrase …(12)]",
            "[secret:password demo…(4)]",
            "[secret:mystery hunt…(12)]",
        ):
            accepted, _dropped = ot.valid_findings({"findings": [finding("marker-two", evidence=loose)]}, set())
            self.assertTrue(accepted[0]["evidence"].startswith("zurückgehalten"), loose)

    def test_german_text_passes(self) -> None:
        text = "fractal: Plattenfüllstand „/vault“ steigt – Prüfung nötig (≥ 92 %, 3× täglich, Grösse) …"
        accepted, _dropped = ot.valid_findings({"findings": [finding("de-one", title=text[:120])]}, set())
        self.assertEqual(accepted[0]["title"], text[:120])

    def test_token_like_runs_withhold_and_mail_is_masked(self) -> None:
        for text in (
            "Wert ab12cd34ef56gh78ij90kl12",
            "https://x.example/invite/Ab12Cd34Ef56Gh78Ij90",
            "key Ab12Cd34/Ef56Gh78Ij90Kl12Mn34Op56Q=",
            "https://x.example/r/6f4f3103-81fb-4854-af98-d8a23209491f.Ab12Cd34Ef56Gh78Ij90Kl12Mn34",
            "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.abc",
            "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b",
            "Ab12Cd34Ef56/Gh78Ij90KlM",
            "glpat-Ab12Cd34Ef-56Gh78Ij90",
            "opaqueValueWithOneDigit7xyzw",
            "ab12--cd34--ef56--gh78--ij90",
        ):
            accepted, _dropped = ot.valid_findings({"findings": [finding("tok-one", evidence=text)]}, set())
            self.assertTrue(accepted[0]["evidence"].startswith("zurückgehalten"), text)
        for text in (
            "/var/lib/obs-daily/packs/2026-11-19.json",
            "unit traefik-tx-6f4f3103-81fb-4854-af98-d8a23209491f",
            "rustfs-replication-errors-v2-2026 at 2026-11-19T03:12:00Z",
            "Router 2001:db8::10 und 192.0.2.4",
            "Datenbankverbindungsfehler auf staging",
            "traefik-tx-6f4f3103-81fb-4854-af98-d8a23209491f.service failed",
        ):
            accepted, _dropped = ot.valid_findings({"findings": [finding("tok-two", evidence=text)]}, set())
            self.assertEqual(accepted[0]["evidence"], text)
        accepted, _dropped = ot.valid_findings(
            {"findings": [finding("mail-one", summary="Kontakt ab12cd34ef56gh78ij90kl12mn@example.org x\ny")]}, set()
        )
        self.assertEqual(accepted[0]["summary"], "Kontakt <mail> x y")

    def test_secret_shaped_projects_are_dropped_and_secret_shaped_slugs_replaced(self) -> None:
        answer = {"findings": [finding("ab12cd34ef56gh78ij90kl12mn34"), finding("ok-slug", project="ab12cd34ef56gh78ij90kl12mn"),
                               finding("leaked-password-hunter2")]}  # fmt: skip
        accepted, dropped = ot.valid_findings(answer, set())
        slugs = [f["slug"] for f in accepted]
        self.assertEqual(len(slugs), 2)
        self.assertRegex(slugs[0], r"^obs-finding-[0-9a-f]{10}$")
        self.assertRegex(slugs[1], r"^obs-leaked-cred-[0-9a-f]{6}$")  # the value after the word goes too
        self.assertEqual([(d["slug"], d["reason"]) for d in dropped], [("obs-ok-slug", "bad project")])

    def test_slugs_with_mixed_words_pass_and_key_shaped_slugs_do_not(self) -> None:
        # Dropped on five runs (23.-28.11.2026) as "bad slug": ``fail2ban`` read as part of a key.
        for slug in ("heis-fail2ban-own-hostname", "heis-fail2ban-hostname-unresolved", "obs-ipv6-http2-backup-stalls",
                     "heis-postgres16-debian12-upgrade"):
            self.assertTrue(ot.slug_ok(slug), slug)
            self.assertEqual(ot.neutral_slug(slug), slug.removeprefix("obs-"))
        for slug in ("ab12cd34ef56gh78ij90kl12mn34", "heis-deadbeef1234-leak", "a1b2-c3d4-e5f6-thing",
                     "leaked-password-hunter2", "heis-apikey-in-log"):  # fmt: skip
            self.assertFalse(ot.slug_ok(slug), slug)
        accepted, dropped = ot.valid_findings({"findings": [finding("heis-fail2ban-own-hostname")]}, set())
        self.assertEqual(([f["slug"] for f in accepted], dropped), (["obs-heis-fail2ban-own-hostname"], []))

    def test_a_slug_naming_a_credential_is_replaced_not_dropped(self) -> None:
        # Dropped on 03.12.2026 as "bad slug" (run report 2026-12-03-073002-79492.json): a high
        # finding whose slug held the whole word ``key``.
        verfuerth = finding("verfuerth-ssh-login-without-key", severity="high", project="ops-control",
                            title="verfuerth: SSH nimmt Anmeldung ohne Schlüssel an, Cron-Mails gehen verloren")  # fmt: skip
        accepted, dropped = ot.valid_findings({"findings": [verfuerth]}, set())
        self.assertEqual(dropped, [])
        self.assertRegex(accepted[0]["slug"], r"^obs-verfuerth-ssh-login-without-cred-[0-9a-f]{6}$")
        self.assertEqual((accepted[0]["severity"], accepted[0]["title"]), ("high", verfuerth["title"]))
        # Deterministic (reruns deduplicate), and a known hint still counts as known.
        again, dropped = ot.valid_findings({"findings": [verfuerth]}, {accepted[0]["slug"]})
        self.assertEqual((again, [d["reason"].split(" (")[0] for d in dropped]), ([], ["slug exists"]))
        cases = ("verfuerth-ssh-login-without-key", "leaked-password-hunter2", "heis-apikey-in-log", "key",
                 "obs-session-leak", "bypass-website", "ab12cd34ef56gh78ij90kl12mn34", "a1b2-c3d4-e5f6-thing",
                 "token-" + "a" * 35, "heis-deadbeef1234-leak", "x-key", "x-token")  # fmt: skip
        results = [ot.neutral_slug(slug) for slug in cases]
        for slug, neutral in zip(cases, results, strict=True):
            self.assertIsNotNone(neutral, slug)
            self.assertTrue(ot.slug_ok(neutral) and ot.SLUG.fullmatch(neutral), (slug, neutral))
            self.assertEqual(ot.neutral_slug(slug), neutral)
            for gone in ("password", "hunter2", "apikey", "session", "token", "deadbeef1234", "website"):
                self.assertNotIn(gone, neutral, slug)
        self.assertEqual(len(set(results)), len(results))  # "x-key" and "x-token" do not meet
        # Residual (documented): pieces before the word stay; the hint is local (day file, run report).
        self.assertRegex(ot.neutral_slug("hunter2-password"), r"^hunter2-cred-[0-9a-f]{6}$")
        for bad in ("Bad Slug", "nl\n", "x" * 60, "", "ab"):
            self.assertIsNone(ot.neutral_slug(bad), bad)
        # One prefix only is removed: ``obs-obs-ab`` stays, and no replacement is over 41 characters.
        self.assertEqual(ot.neutral_slug("obs-obs-ab"), "obs-ab")
        self.assertLessEqual(len(ot.neutral_slug("obs-" + "a" * 33 + "-key")), 41)
        self.assertTrue(ot.SLUG.fullmatch(ot.neutral_slug("obs-" + "a" * 33 + "-key")))
        doubled = ot.neutral_slug("obs-obs-" + "a" * 29 + "-key")  # 45 characters as pieces + cred + hash
        self.assertTrue(len(doubled) <= 41 and ot.SLUG.fullmatch(doubled), doubled)

    def test_a_replaced_slug_keeps_its_own_identity(self) -> None:
        # An item that has the model's own slug is still known; the raw slug is not stored.
        _accepted, dropped = ot.valid_findings({"findings": [finding("ops-token")]}, {"obs-ops-token"})
        self.assertEqual([d["reason"].split(" (")[0] for d in dropped], ["slug exists"])
        # A model slug that happens to equal another finding's replacement does not suppress it.
        neutral = ot.neutral_slug("disk-token")
        accepted, dropped = ot.valid_findings(
            {"findings": [finding("disk-token"), finding(neutral, severity="high"), finding("disk-token")]}, set()
        )
        self.assertEqual([f["severity"] for f in accepted], ["medium", "high"])
        self.assertEqual([d["reason"].split(" (")[0] for d in dropped], ["slug exists"])  # the repeat

    def test_dropped_findings_carry_title_and_severity(self) -> None:
        answer = {"findings": [finding("ok-one", severity="urgent"), finding("Bad Slug", severity="high", title="t1"),
                               finding("ok-two", project="Bad Project", severity="low", title="t2")]}  # fmt: skip
        _accepted, dropped = ot.valid_findings(answer, set())
        self.assertEqual(
            [(d["title"], d["severity"], d["reason"]) for d in dropped],
            [("fractal: vault-Messwerte fehlen", "unknown", "bad severity"), ("t1", "high", "bad slug"),
             ("t2", "low", "bad project")],
        )  # fmt: skip
        # Most severe first, cut to fit, the rest counted.
        self.assertEqual(ot.dropped_note(dropped, 300),
                         "[high] t1 (bad slug); [low] t2 (bad project); [unknown] fractal: vault-Messwerte fehlen (bad severity)")
        short = ot.dropped_note(dropped, 60)
        self.assertEqual(short, "[high] t1 (bad slug); +2 more in the run report")
        many = [ot.dropped_entry("obs-x", "y" * 200, "medium", "bad project") for _ in range(9)]
        self.assertEqual(len(many[0]["title"]), 120)
        for room in (0, 10, 40, 100, 233):
            self.assertLessEqual(len(ot.dropped_note(many, room)), room)
        message = ot.digest("2026-12-03", [], [], 0, dropped)
        self.assertEqual(message, "🔎 Obs-Triage 03.12.2026: 0 neue Auffälligkeiten\n"
                                  "⚠️ 3 Befunde verworfen [1 high, 1 low, 1 unknown], Titel und Grund im Lauf-Bericht")
        self.assertNotIn("t1", message)  # no model text reaches Telegram
        self.assertEqual(ot.digest_safe({"date": "d", "format": 2, "message": message})["message"], message)
        forged = "⚠️ 1 Befund verworfen [1 high: hunter2], Titel und Grund im Lauf-Bericht"
        self.assertIn("Nachricht verworfen", ot.digest_safe({"date": "d", "format": 2, "message": forged})["message"])

    def test_valid_findings_rules(self) -> None:
        answer = {"findings": [finding("thing-1"), finding("x" * 60), finding("ok-one", title=""), finding("nl\n")]}

        accepted, dropped = ot.valid_findings(answer, set())

        self.assertEqual([f["slug"] for f in accepted], ["obs-thing-1"])
        self.assertEqual(len(dropped), 3)

    def test_known_items_keep_open_and_recent(self) -> None:
        now = time.time()
        recent = datetime.fromtimestamp(now - 86400).isoformat()
        items = [
            {"slug": "a", "stage": "idea", "updated_at": "2020-01-01T00:00:00Z"},
            {"slug": "b", "stage": "merged", "updated_at": recent},
            {"slug": "c", "stage": "merged", "updated_at": "2020-01-01T00:00:00Z"},
            {"slug": "d", "stage": "dropped", "updated_at": recent},
        ]

        # Recently dropped items count as known too; old closed ones do not.
        self.assertEqual([i["slug"] for i in ot.known_items(items, now, set())], ["a", "b", "d"])
        # A closed item stays while its symptom is still reported, however old it is.
        self.assertEqual([i["slug"] for i in ot.known_items(items, now, {"c"})], ["a", "b", "c", "d"])

    def test_launchd_loops_need_runs_and_a_failing_exit(self) -> None:
        jobs = [
            {"label": "loop", "runs": 120, "last_exit": "1", "state": "spawn scheduled"},
            {"label": "busy-but-fine", "runs": 120, "last_exit": "0", "state": "running"},
            {"label": "one-failure", "runs": 101, "last_exit": "1", "state": "not running"},
            {"label": "new", "runs": 500, "last_exit": "1", "state": "x"},
        ]
        previous = {"loop": 100, "busy-but-fine": 100, "one-failure": 100}

        self.assertEqual([j["label"] for j in ot.launchd_changes(jobs, previous)], ["loop"])

    def test_launchd_reset_needs_five_starts_and_a_failing_exit(self) -> None:
        for runs, last_exit, expected in [(4, "1", []), (5, "1", [5]), (7, "0", []), (7, "(never exited)", [])]:
            with self.subTest(runs=runs, last_exit=last_exit):
                job = {"label": "de.x", "runs": runs, "last_exit": last_exit}
                loops = ot.launchd_changes([job], {"de.x": 120})
                self.assertEqual([loop["runs_since_last_sample"] for loop in loops], expected)

    def test_launchd_check_retries_reset_until_delivery(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            stubs = Stubs(root)
            sample = root / "state" / "launchd-sample.json"
            report = root / "launchd.json"
            job = {"label": "de.x", "runs": 120, "last_exit": "1", "state": "spawn scheduled"}
            with mock.patch.dict(os.environ, stubs.env), mock.patch.object(ot, "launchd_jobs", return_value=[job]), \
                    mock.patch.object(ot, "mac_name", return_value="studio"):
                self.assertEqual(ot.main(["launchd-check"]), 0)
                self.assertEqual(json.loads(report.read_text())["loops"], [])
                original = sample.read_bytes()

                job["runs"] = 7
                expected = [{**job, "runs_since_last_sample": 7}]
                with mock.patch.dict(os.environ, LAUNCHD_EXIT="1"):
                    self.assertEqual(ot.main(["launchd-check"]), 1)
                self.assertEqual(sample.read_bytes(), original)
                self.assertEqual(json.loads(report.read_text())["loops"], expected)

                report.unlink()
                self.assertEqual(ot.main(["launchd-check"]), 0)
                self.assertEqual(json.loads(report.read_text())["loops"], expected)
                self.assertEqual(json.loads(sample.read_text())["runs"], {"de.x": 7})
                self.assertEqual(ot.main(["launchd-check"]), 0)
                self.assertEqual(json.loads(report.read_text())["loops"], [])

    def test_launchd_jobs_skip_unloaded_plists_and_count_failed_prints(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            agents = home / "Library/LaunchAgents"
            agents.mkdir(parents=True)
            daemons = home / "LaunchDaemons"
            daemons.mkdir()
            (daemons / "de.wersdoerfer.daemon-off.plist").write_text("")
            for label in ("de.wersdoerfer.ok", "de.wersdoerfer.unloaded", "de.wersdoerfer.broken", "com.other.x",
                          "org.example.site-job"):
                (agents / f"{label}.plist").write_text("")
            launchctl = home / "launchctl"
            calls = home / "calls"
            script(
                launchctl,
                f'echo "$2" >> {shlex.quote(str(calls))}\n'
                'case "$2" in\n'
                '  */de.wersdoerfer.ok) printf "\\tstate = running\\n\\truns = 4\\n\\tlast exit code = 0\\n";;\n'
                '  */de.wersdoerfer.unloaded) echo "Could not find service" >&2; exit 113;;\n'
                '  */de.wersdoerfer.broken) exit 5;;\n'
                '  *) exit 113;;\n'
                "esac\n",
            )
            errors: list[str] = []
            with (
                mock.patch.dict(os.environ, {k: v for k, v in os.environ.items() if k != "OBS_TRIAGE_LABEL_PREFIXES"}
                                | {"OBS_TRIAGE_LAUNCHCTL": str(launchctl),
                                   "AGENT_STUFF_SITE_ENV": str(home / "no-site.env")}, clear=True),
                mock.patch.object(ot.Path, "home", return_value=home),
                mock.patch.object(ot, "SYSTEM_DAEMONS", daemons),
            ):
                jobs = ot.launchd_jobs(errors)
            self.assertEqual(jobs, [{"label": "de.wersdoerfer.ok", "state": "running", "runs": 4, "last_exit": "0"}])
            self.assertEqual(errors, ["de.wersdoerfer.broken"])
            # Foreign labels are never asked about; only the fixture plists are.
            uid = os.getuid()
            self.assertEqual(
                calls.read_text().split(),
                ["system/de.wersdoerfer.daemon-off"]
                + [f"gui/{uid}/de.wersdoerfer.{name}" for name in ("broken", "ok", "unloaded")],
            )
            # A site prefix from the private site file makes its jobs our own too.
            site = home / ".config/agent-stuff/site.env"
            site.parent.mkdir(parents=True)
            site.write_text("# private\nOBS_TRIAGE_LABEL_PREFIXES=org.example., net.example.\n")
            calls.unlink()
            env = {k: v for k, v in os.environ.items() if k not in ("AGENT_STUFF_SITE_ENV", "OBS_TRIAGE_LABEL_PREFIXES")}
            env["OBS_TRIAGE_LAUNCHCTL"] = str(launchctl)
            with (
                mock.patch.dict(os.environ, env, clear=True),
                mock.patch.object(ot.Path, "home", return_value=home),
                mock.patch.object(ot, "SYSTEM_DAEMONS", daemons),
            ):
                ot.launchd_jobs([])
            self.assertIn(f"gui/{uid}/org.example.site-job", calls.read_text().split())

    def test_unloaded_jobs_are_missing_unless_disabled(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            agents = home / "Library/LaunchAgents"
            agents.mkdir(parents=True)
            for label in ("de.wersdoerfer.lost", "de.wersdoerfer.off", "de.wersdoerfer.on", "com.other.x"):
                (agents / f"{label}.plist").write_text("")
            launchctl = home / "launchctl"
            fake = (
                'case "$1 $2" in\n'
                '  "print "*) exit 113;;\n'
                '  *) printf \'\\tdisabled services = {\\n\\t\\t"de.wersdoerfer.off" => disabled\\n'
                '\\t\\t"de.wersdoerfer.on" => enabled\\n\\t}\\n\'; exit %d;;\n'
                "esac\n"
            )
            with (
                mock.patch.dict(os.environ, {"OBS_TRIAGE_LAUNCHCTL": str(launchctl)}),
                mock.patch.object(ot.Path, "home", return_value=home),
                mock.patch.object(ot, "SYSTEM_DAEMONS", home / "none"),
            ):
                script(launchctl, fake % 0)
                errors: list[str] = []
                missing: list[str] = []
                self.assertEqual(ot.launchd_jobs(errors, missing), [])
                self.assertEqual((errors, missing), ([], ["de.wersdoerfer.lost", "de.wersdoerfer.on"]))

                # Without the list of disabled jobs, nobody knows whether one is lost.
                script(launchctl, fake % 1)
                errors, missing = [], []
                ot.launchd_jobs(errors, missing)
                self.assertEqual((len(errors), missing), (3, []))

    def test_a_job_is_reported_missing_from_the_second_sample_on(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            stubs = Stubs(root)
            unloaded = ["de.lost", "de.reloading"]

            def jobs(errors: list[str], missing: list[str]) -> list[dict[str, object]]:
                missing.extend(unloaded)
                return [{"label": "de.x", "runs": 1, "last_exit": "0", "state": "not running"}]

            reports = []
            with mock.patch.dict(os.environ, stubs.env), mock.patch.object(ot, "launchd_jobs", side_effect=jobs), \
                    mock.patch.object(ot, "mac_name", return_value="studio"):
                for step in (["de.lost", "de.reloading"], ["de.lost"], []):
                    unloaded[:] = step
                    self.assertEqual(ot.main(["launchd-check"]), 0)
                    reports.append(json.loads((root / "launchd.json").read_text())["missing"])
            self.assertEqual(reports, [[], ["de.lost"], []])

    def test_launchd_check_reports_to_macmini(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            stubs = Stubs(root)
            jobs = [{"label": "de.x", "runs": 10, "last_exit": "1", "state": "spawn scheduled"}]
            with mock.patch.dict(os.environ, stubs.env), mock.patch.object(ot, "launchd_jobs", return_value=jobs), \
                    mock.patch.object(ot, "mac_name", return_value="studio"):
                self.assertEqual(ot.main(["launchd-check"]), 0)
                jobs[0]["runs"] = 30
                self.assertEqual(ot.main(["launchd-check"]), 0)
            report = json.loads((root / "launchd.json").read_text())
            self.assertEqual(report["loops"][0]["label"], "de.x")
            self.assertEqual(report["loops"][0]["runs_since_last_sample"], 20)

    def test_launchd_check_sends_nothing_when_macos_does_not_name_the_mac(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            stubs = Stubs(root)
            for answer in (
                mock.Mock(returncode=1, stdout="LocalHostName: not set\n"),
                mock.Mock(returncode=0, stdout="\n"),
                ot.subprocess.TimeoutExpired("scutil", 10),
            ):
                with mock.patch.dict(os.environ, stubs.env), \
                        mock.patch.object(ot.subprocess, "run", side_effect=[answer]):
                    self.assertEqual(ot.main(["launchd-check"]), 1)
            self.assertFalse((root / "launchd.json").exists())

    def test_login_check_forwards_daybooks_report_whatever_its_status(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            stubs = Stubs(root)
            report = root / "login.json"
            daybook = root / "daybook-python"
            environ = {**stubs.env, "OBS_TRIAGE_DAYBOOK_PYTHON": str(daybook), "OBS_TRIAGE_WEEKNOTES_AGENT_DIR": "~/agent"}
            with mock.patch.dict(os.environ, environ):
                for code, status in ((0, "ok"), (1, "expiring"), (2, "unknown")):
                    data: dict[str, object] = {"status": status, "warn_below_days": 5}
                    if status == "unknown":
                        data["reason"] = "auth_changed"
                    else:
                        data |= {"days_remaining": 3.4, "expires_at": "2026-12-25T10:53:37.762000Z"}
                    text = json.dumps(data, indent=2, sort_keys=True) + "\n"
                    script(daybook, f'printf "%s\\n" "$@" > {root}/args\nprintf %s {shlex.quote(text)}\nexit {code}\n')
                    self.assertEqual(ot.main(["login-check"]), 0)
                    self.assertEqual(report.read_text(), text)
                args = (root / "args").read_text().splitlines()
                self.assertEqual(args[-4:], ["weeknotes", "auth-expiry", "--agent-dir", os.path.expanduser("~/agent")])
                report.unlink()
                self.assertEqual(ot.main(["login-check", "--dry-run"]), 0)
                self.assertFalse(report.exists())
                with mock.patch.dict(os.environ, LOGIN_EXIT="2"):
                    self.assertEqual(ot.main(["login-check"]), 1)

    def test_login_check_without_a_report_sends_nothing_and_hides_the_error_text(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            stubs = Stubs(root)
            daybook = root / "daybook-python"
            out = io.StringIO()
            with (
                mock.patch.dict(os.environ, {**stubs.env, "OBS_TRIAGE_DAYBOOK_PYTHON": str(daybook)}),
                contextlib.redirect_stdout(out),
            ):
                self.assertEqual(ot.main(["login-check"]), 1)  # not installed
                script(daybook, "echo private-detail >&2; exit 1\n")
                self.assertEqual(ot.main(["login-check"]), 1)
            self.assertFalse((root / "ssh.log").exists())
            self.assertIn("exit 1, no report", out.getvalue())
            self.assertNotIn("private-detail", out.getvalue())

    def test_weekly_writes_the_dated_brief_and_runs_on_main(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            script(root / "run.sh", f'echo "$ACCOUNT $1" > {root}/ran\n')
            with mock.patch.dict(os.environ, {"OBS_TRIAGE_KATHARINA": str(root)}):
                self.assertEqual(ot.main(["weekly"]), 0)
            brief = (root / "obs-weekly.md").read_text()
            self.assertIn(f"seven days up to {TODAY}", brief)
            self.assertNotIn("__DATE__", brief)
            self.assertEqual((root / "ran").read_text().strip(), "main obs-weekly")

    def test_weekly_in_workapp_mode_creates_a_run_and_starts_agent_run(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            script(root / "work", f'echo "work $*" >> {root}/calls\n')
            script(root / "agent-run", f'echo "agent-run $*" >> {root}/calls\n')
            old = root / "old-coordination"
            environ = {"OBS_TRIAGE_COORD_SOURCE": "workapp", "OBS_TRIAGE_WORK_BIN": str(root / "work"),
                       "OBS_TRIAGE_AGENT_RUN": str(root / "agent-run"), "OBS_TRIAGE_STATE": str(root / "state"),
                       "OBS_TRIAGE_KATHARINA": str(old)}
            with mock.patch.dict(os.environ, environ):
                self.assertEqual(ot.main(["weekly"]), 0)
            name = f"obs-weekly-{TODAY}"
            calls = (root / "calls").read_text().splitlines()
            self.assertEqual(len(calls), 2)
            self.assertIn(f"work run create {name} --kind weekly --item obs-weekly --brief-file", calls[0])
            self.assertIn("--no-integrates --account claude", calls[0])
            self.assertEqual(calls[1], f"agent-run {name}")
            brief = (root / "state" / f"{name}.md").read_text()
            self.assertIn("coordination/rules/common.md", brief)
            self.assertNotIn("_rules-common.txt", brief)
            self.assertFalse(old.exists())
            # A failed create starts nothing; a typo in the switch is refused.
            script(root / "work", "exit 1\n")
            with mock.patch.dict(os.environ, environ):
                self.assertEqual(ot.main(["weekly"]), 1)
            self.assertEqual(len((root / "calls").read_text().splitlines()), 2)
            with mock.patch.dict(os.environ, {**environ, "OBS_TRIAGE_COORD_SOURCE": "work-app"}):
                self.assertEqual(ot.main(["weekly"]), 2)
            # Without the variable the host switch file decides.
            switch = root / "source"
            switch.write_text("workapp\n")
            del environ["OBS_TRIAGE_COORD_SOURCE"]
            script(root / "work", f'echo "work $*" >> {root}/calls\n')
            with mock.patch.dict(os.environ, {**environ, "COORD_SOURCE_FILE": str(switch)}):
                self.assertEqual(ot.main(["weekly"]), 0)
            self.assertEqual(len((root / "calls").read_text().splitlines()), 4)

    def test_a_blocked_weekly_start_is_tried_again(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            script(root / "work", f'echo "work $*" >> {root}/calls\n')
            environ = {"OBS_TRIAGE_COORD_SOURCE": "workapp", "OBS_TRIAGE_WORK_BIN": str(root / "work"),
                       "OBS_TRIAGE_AGENT_RUN": str(root / "agent-run"), "OBS_TRIAGE_STATE": str(root / "state")}

            def weekly(starts: str, takes: float = 0) -> tuple[int, int, int]:
                (root / "calls").unlink(missing_ok=True)
                clock = [0.0]
                script(root / "agent-run", f'echo "agent-run $*" >> {root}/calls\n'
                       f'n=$(grep -c ^agent-run {root}/calls)\n{starts}\n')
                with mock.patch.dict(os.environ, environ), \
                        mock.patch.object(ot, "time", mock.Mock(
                            wraps=ot.time, monotonic=lambda: clock[0],
                            sleep=lambda s: clock.__setitem__(0, clock[0] + s + takes))):
                    code = ot.main(["weekly"])
                calls = (root / "calls").read_text().splitlines()
                return code, sum(c.startswith("work run create") for c in calls), \
                    sum(c == f"agent-run obs-weekly-{TODAY}" for c in calls)

            self.assertEqual(weekly("[ $n -lt 3 ] && exit 75; exit 0"), (0, 1, 3))
            self.assertEqual(weekly("exit 75"), (1, 1, 1 + 6 * 4))  # every 15 minutes for six hours
            self.assertEqual(weekly("exit 75", takes=60), (1, 1, 1 + 22))  # no try begins after the six hours
            self.assertEqual(weekly("exit 1"), (1, 1, 1))  # a run that started and failed is not repeated




    def test_a_malformed_answer_is_a_skip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            stubs = Stubs(root, answer={"findings": None, "known": [], "note": ""})
            with mock.patch.dict(os.environ, {**stubs.env, "DELIVER_EXIT": "0", "QUEUED": "1"}), mock.patch.object(
                ot, "launchd_jobs", return_value=[]
            ):
                self.assertEqual(ot.main(["run"]), 0)
            self.assertEqual(stubs.delivered()["status"], "skipped")

    def test_the_schema_is_strict(self) -> None:
        schema = json.loads(ot.SCHEMA.read_text())
        self.assertEqual(sorted(schema["required"]), sorted(schema["properties"]))
        for name in ("findings", "known", "queries"):
            item = schema["properties"][name]["items"]
            self.assertFalse(item["additionalProperties"], name)
            self.assertEqual(sorted(item["required"]), sorted(item["properties"]), name)
        self.assertEqual(schema["properties"]["queries"]["maxItems"], ot.MAX_ROUND_QUERIES)


class OutboxTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = mock.patch.dict(os.environ, {"OBS_TRIAGE_STATE": tmp.name})
        env.start()
        self.addCleanup(env.stop)
        self.path = Path(tmp.name) / "undelivered.json"

    def result(self, ident: str, message: str = "") -> dict:
        return {"id": ident, "date": TODAY, "status": "ok", "ran_at": 1, "message": message}

    def test_unreadable_outbox_survives_enqueue_and_delivery_byte_for_byte(self) -> None:
        with mock.patch.object(ot, "ctl") as send:
            for raw in (b'{"waiting":[{"id":"sample"}]}', b'null', b'[', b'\xff',
                        b'[{"id": "n", "ran_at": 1e400}]', b'["\\ud800"]'):
                with self.subTest(raw=raw):
                    self.path.write_bytes(raw)
                    with self.assertRaisesRegex(ValueError, "undelivered.json"):
                        ot.outbox_put(self.result("new"))
                    self.assertFalse(ot.deliver())
                    self.assertEqual(self.path.read_bytes(), raw)
            send.assert_not_called()

    def test_a_dangling_outbox_link_is_kept(self) -> None:
        self.path.symlink_to(self.path.with_name("elsewhere.json"))
        with self.assertRaisesRegex(ValueError, "dangling"):
            ot.outbox_put(self.result("new"))
        self.assertFalse(ot.deliver())
        self.assertTrue(self.path.is_symlink())

    def test_mixed_queue_keeps_broken_and_unconfirmed_and_delivers_legacy(self) -> None:
        legacy = self.result("legacy", "old free text")
        broken = [None, {"id": "p"}, {**self.result("bad"), "message": []},
                  {**self.result("epoch"), "ran_at": True}]
        self.path.write_text(json.dumps([broken[0], legacy, *broken[1:]]))
        pending = self.result("p")
        ot.outbox_put(pending)
        tagged = {**pending, "format": ot.OUTBOX_FORMAT}
        self.assertEqual(json.loads(self.path.read_text()), [*broken, legacy, tagged])
        with mock.patch.object(ot, "ctl", side_effect=[
            mock.Mock(returncode=0, stdout="obs-ctl: delivered", stderr=""),
            mock.Mock(returncode=0, stdout="no receipt", stderr=""),
        ]) as send:
            self.assertFalse(ot.deliver())
            sent = [json.loads(call.args[1]) for call in send.call_args_list]
            self.assertEqual([item["id"] for item in sent], ["legacy", "p"])
            self.assertEqual(sent[0]["message"], f"⚠️ Obs-Triage {TODAY}: Nachricht verworfen (nicht im Digest-Format)")
        self.assertEqual(json.loads(self.path.read_text()), [*broken, tagged])
        with mock.patch.object(ot, "ctl", return_value=mock.Mock(returncode=0, stdout="obs-ctl: delivered")):
            self.assertFalse(ot.deliver())
        self.assertEqual(json.loads(self.path.read_text()), broken)

    def test_limit_counts_only_regular_results(self) -> None:
        broken = {"id": "old"}
        self.path.write_text(json.dumps([broken, self.result("old")]))
        for n in range(ot.MAX_OUTBOX):
            ot.outbox_put(self.result(str(n)))
        self.assertEqual(json.loads(self.path.read_text()), [broken, *[
            {**self.result(str(n)), "format": ot.OUTBOX_FORMAT} for n in range(ot.MAX_OUTBOX)
        ]])

    def test_a_replaced_result_keeps_one_entry(self) -> None:
        ot.outbox_put(self.result("a", "planned"))
        ot.outbox_put(self.result("a", "final"))
        with self.assertRaisesRegex(ValueError, "malformed"):
            ot.outbox_put({"id": "a"})
        self.assertEqual(json.loads(self.path.read_text()), [{**self.result("a", "final"), "format": ot.OUTBOX_FORMAT}])


class StateTests(unittest.TestCase):
    def test_state_is_owner_only_and_a_lone_surrogate_is_written(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            answer = {"findings": [finding("sur-one", title="a\udc80b")], "known": [], "note": "x\udc81"}
            stubs = Stubs(root, answer=answer)
            env = {**stubs.env, "QUEUED": "1", "DELIVER_EXIT": "0"}
            with mock.patch.dict(os.environ, env), mock.patch.object(ot, "launchd_jobs", return_value=[]):
                self.assertEqual(ot.main(["run"]), 0)
            report = next((root / "state/runs").glob("*.json"))
            self.assertEqual(report.stat().st_mode & 0o777, 0o600)
            self.assertEqual((root / "state").stat().st_mode & 0o777, 0o700)
            self.assertIn("\\udc81", report.read_text())
            self.assertTrue(stubs.delivered()["new_items"][0]["title"].startswith("Befund-Text zurückgehalten"))


class LimitTests(unittest.TestCase):
    def test_findings_over_the_limit_are_announced(self) -> None:
        message = ot.digest("2026-11-19", [finding("obs-2026-11-19-1")], [], 2)
        self.assertTrue(message.endswith("⚠️ 2 weitere Befunde nicht angelegt (Tageslimit), nur im Lauf-Bericht"))
        earlier = message.rsplit("\n", 1)[0] + "\n⚠️ Tageslimit erreicht: 2 weitere Befunde nur im Lauf-Bericht"
        self.assertEqual(ot.digest_safe({"date": "d", "format": 2, "message": earlier})["message"], earlier)
        self.assertEqual(ot.digest_safe({"date": "d", "format": 2, "message": message})["message"], message)
        self.assertEqual(
            ot.digest_safe({"date": "d", "format": 2, "message": "• obs-2026-11-19-100 [low]"})["message"],
            "• obs-2026-11-19-100 [low]",
        )


class DigestTests(unittest.TestCase):
    def test_only_digest_lines_reach_telegram(self) -> None:
        good = {"date": "2026-11-19", "format": 2,
                "message": "🔎 Obs-Triage 19.11.2026: 1 neue Auffälligkeit\n• ‼️ obs-2026-11-19-1 [high]"}  # fmt: skip
        self.assertEqual(ot.digest_safe(good), good)
        legacy = {k: v for k, v in good.items() if k != "format"}  # item lines of another format
        self.assertIn("verworfen", ot.digest_safe(legacy)["message"])
        bad = {"date": "2026-11-19", "message": "🔎 Obs-Triage 19.11.2026: 1 neue Auffälligkeit\n• heis: Wert hunter2 [high]"}
        self.assertEqual(ot.digest_safe(bad)["message"], "⚠️ Obs-Triage 2026-11-19: Nachricht verworfen (nicht im Digest-Format)")
        for message in (ot.digest("2026-11-19", [finding("obs-2026-11-19-1")], [finding("obs-2026-11-19-2")]),
                        "⚠️ Obs-Triage 19.11.2026 übersprungen: Codex endete mit exit 4",
                        "⚠️ Obs-Triage 23.11.2026 übersprungen: Claude endete mit exit 1",
                        "⚠️ Obs-Triage 23.11.2026 übersprungen: Claude-Kontingent ist aufgebraucht (HTTP 429)",
                        "⚠️ Obs-Triage 23.11.2026 übersprungen: Claude meldete einen API-Fehler (HTTP 529)",
                        "⚠️ Obs-Triage 23.11.2026 übersprungen: Claude antwortete nicht mit dem verlangten Modell",
                        "⚠️ Obs-Triage 23.11.2026 übersprungen: Claude brauchte für eine Runde länger als 25 Minuten",
                        "⚠️ Obs-Triage 23.11.2026 übersprungen: Claude startete nicht (FileNotFoundError)",
                        "⚠️ Obs-Triage 17.12.2026 übersprungen: Claude lehnte die Anfrage ab (Schutzfilter)",
                        "⚠️ Obs-Triage 19.11.2026 fehlgeschlagen (RuntimeError, siehe Log)",
                        "⚠️ Obs-Triage 19.11.2026 übersprungen: codex-quota-guard lief nicht (exit -15)"):  # fmt: skip
            self.assertEqual(ot.digest_safe({"date": "d", "format": 2, "message": message})["message"], message)
        for message in ("⚠️ Obs-Triage 19.11.2026 übersprungen: Kennwort Beispielwert 123",
                        "• obs-password-example [high]", "• obs-ab12--cd34--ef56--gh78--ij90 [high]",
                        "🔎 Obs-Triage 19.11.2026: 1 neue Auffälligkeit\x1c• obs-2026-11-19-1 [high]",
                        "• obs-heis-x [high]",
                        "• obs-agent12-check-backend [low]",
                        "🔎 Obs-Triage 19.11.2026: ٣ neue Auffälligkeiten"):  # fmt: skip
            self.assertIn("verworfen", ot.digest_safe({"date": "d", "format": 2, "message": message})["message"], message)

    def test_a_huge_field_is_checked_quickly(self) -> None:
        started = time.monotonic()
        ot.valid_findings({"findings": [finding("big-one", evidence="x" * 40000)]}, set())
        self.assertLess(time.monotonic() - started, 1)


class InterruptionTests(unittest.TestCase):
    def test_a_stop_after_the_ledger_write_keeps_quota_and_digest(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            stubs = Stubs(root, answer={"findings": [finding("one-thing"), finding("two-thing"),
                                                     finding("Bad Slug", severity="high", title="lost")],
                                        "known": [], "note": ""})  # fmt: skip
            calls = {"n": 0}

            def stop_after_first(finding_: dict[str, str], today: str) -> bool:
                calls["n"] += 1
                if calls["n"] == 2:
                    raise KeyboardInterrupt
                return True

            env = {**stubs.env, "QUEUED": "1", "DELIVER_EXIT": "0"}
            with mock.patch.dict(os.environ, env), mock.patch.object(ot, "launchd_jobs", return_value=[]), \
                    mock.patch.object(ot, "create_item", stop_after_first), self.assertRaises(KeyboardInterrupt):  # fmt: skip
                ot.main(["run"])
            outbox = json.loads((root / "state/undelivered.json").read_text())
            self.assertEqual(outbox[0]["status"], "failed")  # never claims what it did not confirm
            self.assertEqual(outbox[0]["message"].count("nicht (sicher) angelegt"), 2)
            self.assertIn("⚠️ 1 Befund verworfen [1 high]", outbox[0]["message"])
            self.assertEqual(outbox[0]["detail"],
                             "interrupted before the ledger writes were confirmed; dropped: [high] lost (bad slug)")
            day = json.loads((root / f"state/days/{TODAY}.json").read_text())
            self.assertEqual(day["attempted"], [f"obs-{TODAY}-1", f"obs-{TODAY}-2"])
            self.assertEqual(day["hints"], ["obs-one-thing", "obs-two-thing"])

    def test_slugs_skip_existing_items_and_old_day_files_still_dedupe(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            stubs = Stubs(root, answer={"findings": [finding("old-one"), finding("new-one")], "known": [], "note": ""})
            items = json.loads((root / "items.json").read_text())
            items["items"].append({"slug": f"obs-{TODAY}-2", "stage": "idea", "title": "t", "updated_at": "2020-01-01T00:00:00Z"})
            items["count"] = len(items["items"])
            (root / "items.json").write_text(json.dumps(items))
            (root / "state/days").mkdir(parents=True)
            (root / f"state/days/{TODAY}.json").write_text(json.dumps({"created": ["obs-old-one"]}))
            env = {**stubs.env, "QUEUED": "1", "DELIVER_EXIT": "0"}
            with mock.patch.dict(os.environ, env), mock.patch.object(ot, "launchd_jobs", return_value=[]):
                self.assertEqual(ot.main(["run"]), 0)
            self.assertEqual([i["slug"] for i in stubs.delivered()["new_items"]], [f"obs-{TODAY}-1"])  # 2 is taken

    def test_the_dropped_verfuerth_finding_is_filed_once(self) -> None:
        # 03.12.2026: "2 new, 18 known, 1 dropped"; the high finding never reached the ledger.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            verfuerth = finding("verfuerth-ssh-login-without-key", severity="high", project="ops-control",
                                title="verfuerth: SSH nimmt Anmeldung ohne Schlüssel an, Cron-Mails gehen verloren")  # fmt: skip
            stubs = Stubs(root, answer={"findings": [verfuerth, finding("Bad Slug", severity="low")], "known": [], "note": ""})
            env = {**stubs.env, "QUEUED": "1", "DELIVER_EXIT": "0"}
            with mock.patch.dict(os.environ, env), mock.patch.object(ot, "launchd_jobs", return_value=[]), \
                    mock.patch.object(ot, "log") as log:  # fmt: skip
                self.assertEqual(ot.main(["run"]), 0)
                result = stubs.delivered()
                self.assertEqual(result["new_items"], [{"slug": f"obs-{TODAY}-1", "title": verfuerth["title"]}])
                self.assertEqual(result["message"].split("\n")[1:], [
                    f"• ‼️ obs-{TODAY}-1 [high]",
                    "⚠️ 1 Befund verworfen [1 low], Titel und Grund im Lauf-Bericht",
                ])  # fmt: skip
                self.assertTrue(result["detail"].endswith("; dropped: [low] fractal: vault-Messwerte fehlen (bad slug)"))
                upserts = (root / "upserts.log").read_text().split("\n")
                self.assertNotIn("verfuerth-ssh-login-without-key", "\n".join(upserts))
                day = json.loads((root / f"state/days/{TODAY}.json").read_text())
                self.assertRegex(day["hints"][0], r"^obs-verfuerth-ssh-login-without-cred-[0-9a-f]{6}$")
                # A rerun the same day does not file it again.
                self.assertEqual(ot.main(["run"]), 0)
            self.assertEqual((root / "upserts.log").read_text().split("\n").count("upsert"), 1)
            # The log has counts only; the titles of dropped findings stay in the result and report.
            logged = "\n".join(str(c.args[0]) for c in log.call_args_list)
            self.assertIn("1 new, 0 known, 1 dropped", logged)
            self.assertNotIn("vault-Messwerte", logged)

    def test_an_item_created_meanwhile_is_not_overwritten(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            stubs = Stubs(root, answer={"findings": [finding("race-thing")], "known": [], "note": ""})
            (root / "created.log").write_text(f"obs-{TODAY}-1\n")
            env = {**stubs.env, "QUEUED": "1", "DELIVER_EXIT": "0"}
            with mock.patch.dict(os.environ, env), mock.patch.object(ot, "launchd_jobs", return_value=[]):
                self.assertEqual(ot.main(["run"]), 0)
            self.assertFalse((root / "upserts.log").exists())
            result = stubs.delivered()
            self.assertIn("⚠️ 1 Befund verworfen [1 medium], Titel und Grund im Lauf-Bericht", result["message"])
            self.assertIn("(created meanwhile by another writer; not overwritten)", result["detail"])


if __name__ == "__main__":
    unittest.main()
