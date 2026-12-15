import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
import session_metrics as sm  # noqa: E402

NOW = 1_800_000_000.0  # 2027-01-15
DAY = 86400


def iso(t):
    return sm.datetime.fromtimestamp(t, sm.timezone.utc).isoformat()


class Fixture(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.ledger, self.runs, self.heavy = (self.tmp / n for n in ("ledger", "runs", "heavy"))
        for d in (self.ledger, self.runs, self.heavy):
            d.mkdir()

    def tearDown(self):
        subprocess.run(["rm", "-rf", str(self.tmp)], check=False)

    def slice(self, name, model, counts, start=NOW - DAY, paths=None):
        lines = []
        for i, (c, w) in enumerate(counts):
            findings = [{"severity": "Critical", "path": (paths or ["a.py"])[0]}] * c
            findings += [{"severity": "Warning", "path": (paths or ["a.py"])[-1]}] * w
            lines.append(json.dumps({"at": start + i * 60, "model": model, "findings": findings,
                                     "counts": {"Critical": c, "Warning": w, "Suggestion": 0}}))
        (self.ledger / f"{name}.jsonl").write_text("\n".join(lines) + "\n")

    def attempt(self, run, aid, pool, brief, state="finished", minutes=30, problems=(), start=NOW - DAY):
        adir = self.runs / run / aid
        (adir / "logs").mkdir(parents=True)
        (adir / "attempt.json").write_text(json.dumps({"started_at": iso(start), "dispatch": {"pool": pool}}))
        (adir / "result.json").write_text(json.dumps({"state": state, "model_ran": True,
                                                      "written_at": iso(start + minutes * 60)}))
        (adir / "brief.md").write_text(brief)
        (adir / "logs" / "problems.jsonl").write_text(
            "".join(json.dumps({"at": iso(start), "text": t}) + "\n" for t in problems))

    def collect(self, days=7):
        return sm.collect(days, self.ledger, self.runs, self.heavy, now=NOW)


class ReviewTest(Fixture):
    def test_rounds_findings_and_window(self):
        self.slice("s1", "gpt-6.2-sol", [(1, 2), (0, 1), (0, 1), (0, 1)], paths=["a.py"])
        self.slice("s2", "gpt-6.2-sol", [(0, 0)])
        self.slice("old", "gpt-6.2-sol", [(5, 5)], start=NOW - 30 * DAY)  # outside the window
        sol = self.collect()["reviews"]["gpt-6.2-sol"]
        self.assertEqual((sol["slices"], sol["rounds"]), (2, 5))
        self.assertEqual(sol["critical_warning_per_round"], {"1": 1.5, "2": 1.0, "3": 1.0, "4": 1.0})
        self.assertEqual(sol["first_round_clean"], 0.5)
        self.assertEqual(sol["rounds_after_third"], 0.2)
        self.assertEqual(sol["slices_ending_with_critical_or_warning"], 1)
        self.assertEqual(sol["late_findings_on_flagged_files"], 1.0)


class AgentRunTest(Fixture):
    def test_pools_states_minutes_problems_and_briefs(self):
        self.attempt("r1", "a1", "claude", "# r1\nbrief-kind: code\nDo it.\n\nRunner note: until clean\n",
                     minutes=40, problems=["check-push-remote: command not found", "uvx: tool dir not writable"])
        self.attempt("r2", "a2", "codex", "# r2\nArbeitsweise:\n- Review bis sauber\n", state="failed",
                     minutes=5, problems=["sandbox refused ps -axww"])
        self.attempt("r3", "a3", "claude", "# r3\nReview until diminishing returns, not until CLEAN.\n",
                     start=NOW - 20 * DAY)  # outside the window
        ar = self.collect()["agent_run"]
        self.assertEqual(ar["by_pool"], {"claude": 1, "codex": 1})
        self.assertEqual(ar["end_states"], {"failed": 1, "finished": 1})
        self.assertEqual(ar["median_minutes"], {"claude": 40.0, "codex": 5.0})
        self.assertEqual(ar["harness_problems"]["by_class"],
                         {"check_push_remote": 1, "uv_tool_dir": 1, "sandbox_ps_nice": 1})
        self.assertEqual(ar["harness_problems"]["runs"], 2)
        briefs = ar["briefs"]
        self.assertEqual(briefs["with_brief_kind"], {"code": 1})
        self.assertEqual(briefs["hand_copied_block"], 1)
        # the runner's own note quotes the old rule on purpose: only the coordinator's text counts
        self.assertEqual(briefs["stale_review_rule"], 1)

    def test_negated_old_rule_is_not_stale(self):
        self.assertIsNone(sm.STALE_REVIEW_RULE.search("Review until diminishing returns, not until CLEAN"))
        self.assertIsNotNone(sm.STALE_REVIEW_RULE.search("Review bis sauber"))


class HeavySlotTest(Fixture):
    def test_missing_end_lines_count_only_settled_admissions(self):
        def line(event, t, pid, **kw):
            rec = {"event": event, "host": "studio", "pid": pid, "run": "r1", "cmd": "just test", **kw}
            stamp = sm.datetime.fromtimestamp(t, sm.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S%z")
            if event == "end":
                rec.update(started=stamp, t=stamp, held_s=3600)
            else:
                rec["t"] = stamp
            return json.dumps(rec)
        start = NOW - DAY
        lines = [line("start", start, 1, waited_s=0), line("end", start, 1),
                 line("start", start + 10, 2, waited_s=400),           # never ended
                 line("start", NOW - 60, 3, waited_s=0),               # may still run
                 line("gave_up", start, 4)]
        (self.heavy / "day.jsonl").write_text("\n".join(lines) + "\nnot json\n")
        hs = self.collect()["heavy_slot"]
        self.assertEqual((hs["admissions"], hs["without_end_line"], hs["settled_admissions"]), (3, 1, 2))
        self.assertEqual((hs["gave_up"], hs["waits_over_5_min"], hs["slot_hours"]), (1, 1, 1.0))
        self.assertEqual(hs["same_command_3_or_more_in_a_run"], 1)


class CliTest(Fixture):
    def test_out_dir_gets_day_and_latest_and_no_text_of_briefs(self):
        self.attempt("r1", "a1", "claude", "# secret-ish task text\n")
        out = self.tmp / "out"
        rc = subprocess.run([sys.executable, str(HERE / "bin" / "session-metrics"), "--out-dir", str(out),
                             "--ledger-dir", str(self.ledger), "--agent-run-dir", str(self.runs),
                             "--heavy-slot-log", str(self.heavy), "--days", "366"],
                            capture_output=True, text=True)
        self.assertEqual(rc.returncode, 0, rc.stderr)
        latest = (out / "latest.json").read_text()
        self.assertNotIn("secret-ish", latest)
        self.assertEqual(len(list(out.glob("*.json"))), 2)
        self.assertEqual(oct(os.stat(out / "latest.json").st_mode & 0o777), "0o600")
        self.assertEqual(json.loads(latest)["agent_run"]["attempts"], 1)

    def test_missing_sources_give_empty_sections(self):
        report = sm.collect(7, self.tmp / "no", self.tmp / "no", self.tmp / "no", now=NOW)
        self.assertEqual((report["reviews"], report["agent_run"], report["heavy_slot"]), ({}, {}, {}))


if __name__ == "__main__":
    unittest.main()
