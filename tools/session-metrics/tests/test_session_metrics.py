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
        self.assertEqual(sol["first_round_without_critical_or_warning"], 0.5)
        self.assertEqual(sol["rounds_after_third"], 0.2)
        self.assertEqual(sol["slices_ending_with_critical_or_warning"], 1)
        self.assertEqual(sol["late_findings_on_flagged_files"], 1.0)


    def test_line_numbers_do_not_make_another_file(self):
        rounds = [[{"severity": "Warning", "path": p}] for p in ("a.py:12", "b.py", "b.py", "a.py:40-41")]
        (self.ledger / "s.jsonl").write_text("".join(
            json.dumps({"at": NOW - DAY + i * 60, "model": "gpt-6.2-sol", "findings": f,
                        "counts": {"Critical": 0, "Warning": 1}}) + "\n" for i, f in enumerate(rounds)))
        self.assertEqual(self.collect()["reviews"]["gpt-6.2-sol"]["late_findings_on_flagged_files"], 1.0)

    def test_each_round_counts_for_its_own_reviewer_and_bad_counts_do_not_abort(self):
        lines = [json.dumps({"at": NOW - DAY, "model": "gpt-6.2-sol", "counts": {"Critical": 1, "Warning": 0}}),
                 json.dumps({"at": NOW - DAY + 60, "model": "claude-opus-5-5",
                             "counts": {"Critical": 0, "Warning": "many"}})]
        (self.ledger / "mixed.jsonl").write_text("\n".join(lines) + "\n")
        reviews = self.collect()["reviews"]
        # one population per model: the slices it opened, with all their rounds
        self.assertEqual(list(reviews), ["gpt-6.2-sol"])
        sol = reviews["gpt-6.2-sol"]
        self.assertEqual((sol["slices"], sol["rounds"], sol["rounds_per_slice"]), (1, 2, 2.0))
        self.assertEqual(sol["rounds_by_another_model"], 1)
        self.assertEqual(sol["critical_warning_per_round"], {"1": 1.0, "2": 0.0})


    def test_rounds_per_slice_before_and_after_the_round_gate(self):
        gate = sm.instant(sm.ROUND_GATE_SINCE)
        now = gate + 2 * DAY
        self.slice("before", "gpt-6.2-sol", [(1, 0)] * 5, start=gate - DAY)
        self.slice("after", "gpt-6.2-sol", [(1, 0)] * 2, start=gate + 60)
        self.slice("gated", "gpt-6.2-sol", [(1, 0)] * 3, start=gate + 120)
        path = self.ledger / "gated.jsonl"
        lines = path.read_text().splitlines()
        for reason in ("#1 survived the repair", "rebase delta onto main"):
            lines.append(json.dumps({"at": gate + 900 + len(lines), "model": "gpt-6.2-sol",
                                     "findings": [], "continue_after": reason,
                                     "counts": {"Critical": 0, "Warning": 0, "Suggestion": 0}}))
        path.write_text("\n".join(lines) + "\n")
        gated = sm.collect(7, self.ledger, self.runs, self.heavy, now=now)["reviews"]["gpt-6.2-sol"]["round_gate"]
        self.assertEqual(gated["since"], sm.ROUND_GATE_SINCE)
        self.assertEqual(gated["before_gate"]["rounds_per_slice"], 5.0)
        self.assertEqual(gated["before_gate"]["rounds_beyond_third"]["rounds_beyond_third_without_reason"], 2)
        after = gated["after_gate"]
        self.assertEqual((after["slices"], after["rounds"], after["rounds_per_slice"]), (2, 7, 3.5))
        self.assertEqual(after["slices_beyond_third_round"], 1)
        self.assertEqual(after["rounds_beyond_third"], {"continue_after_other": 1,
                                                        "continue_after_procedural": 1,
                                                        "rounds_beyond_third_without_reason": 0})

    def test_verdict_lines_are_not_rounds_and_count_per_finding(self):
        finding = {"severity": "Warning", "path": "a.py", "fingerprint": "abcdefabcdef"}
        lines = [{"at": NOW - DAY, "model": "gpt-6.2-sol", "counts": {"Warning": 2},
                  "findings": [finding, finding]},
                 {"kind": "verdicts", "at": NOW - DAY + 1, "round": 1,
                  "verdicts": [{"finding": 1, "verdict": "accepted"},
                               {"finding": 2, "verdict": "accepted"}]},
                 {"kind": "verdicts", "at": NOW - DAY - 5, "round": 1,  # later line wins, whatever its clock
                  "verdicts": [{"finding": 2, "verdict": "rejected"}, {"finding": 3, "verdict": "x"}]}]
        (self.ledger / "judged.jsonl").write_text("".join(json.dumps(r) + "\n" for r in lines))
        sol = self.collect()["reviews"]["gpt-6.2-sol"]
        self.assertEqual((sol["slices"], sol["rounds"]), (1, 1))
        self.assertEqual(sol["finding_verdicts"], {"accepted": 1, "rejected": 1})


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

    def test_an_empty_header_never_exports_the_next_line(self):
        self.attempt("r1", "a1", "claude", "# r1\nbrief-kind:\nprivate-token\n")
        self.attempt("r2", "a2", "claude", "# r2\nbrief-kind: something-else\n")
        self.attempt("r3", "a3", "claude", "# r3\nbrief-kind: code now\n")
        self.attempt("r4", "a4", "claude", "# r4\nbrief-kind: code\nbrief-kind: deploy\n")
        self.attempt("r5", "a5", "claude", "# r5\nbrief-kind:  deploy \n")
        kinds = self.collect()["agent_run"]["briefs"]["with_brief_kind"]
        self.assertEqual(kinds, {"invalid": 4, "deploy": 1})

    def test_a_refused_start_is_judged_from_the_saved_run(self):
        self.attempt("r1", "a1", "claude", "")
        adir = self.runs / "r1" / "a1"
        (adir / "brief.md").unlink()  # agent-run refused the start before writing it
        (adir / "attempt.json").write_text(json.dumps({
            "started_at": iso(NOW - DAY), "dispatch": {"pool": "claude"},
            "run": {"brief": "# r1\nbrief-kind: code\nbrief-kind: deploy\n"}}))
        self.assertEqual(self.collect()["agent_run"]["briefs"]["with_brief_kind"], {"invalid": 1})

    def test_a_symlinked_run_folder_counts_once(self):
        self.attempt("r1", "a1", "claude", "# r1\n")
        (self.runs / "alias").symlink_to(self.runs / "r1")
        report = self.collect()
        self.assertEqual(report["agent_run"]["attempts"], 1)
        self.assertEqual(report["skipped_files"], {"symlink": 1})

    def test_unconfirmed_start_and_symlinked_folders_are_left_out(self):
        self.attempt("r1", "a1", "claude", "# r1\n")
        spool = self.runs / "r2" / "a2"
        spool.mkdir(parents=True)
        (spool / "attempt.json").write_text(json.dumps({"created_at": iso(NOW - DAY)}))
        outside = self.tmp / "outside"
        outside.mkdir()
        (outside / "problems.jsonl").write_text(json.dumps({"text": "check-push-remote"}) + "\n")
        (self.runs / "r1" / "a1" / "logs" / "problems.jsonl").unlink()
        (self.runs / "r1" / "a1" / "logs").rmdir()
        (self.runs / "r1" / "a1" / "logs").symlink_to(outside)
        report = self.collect()
        self.assertEqual(report["agent_run"]["attempts"], 1)
        self.assertEqual(report["agent_run"]["harness_problems"]["lines"], 0)
        self.assertEqual(report["skipped_files"], {"symlink": 1})

    def test_negated_old_rule_is_not_stale(self):
        # the owner's quote in the clerk and merge templates is no instruction to review until clean
        self.assertIsNone(sm.STALE_REVIEW_RULE.search('owner 2026-12-10: "review bis sauber dauert zu lange.."'))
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
