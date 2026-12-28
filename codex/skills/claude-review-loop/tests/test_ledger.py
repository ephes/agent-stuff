import json
import os
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor

from claude_review_loop import ledger


def item(severity="Warning", path="a.py", message="fix the guard"):
    return {"severity": severity, "path": path, "message": message}


def round_record(items, state="ISSUES"):
    counts, findings = ledger.summarize(items)
    return {"state": state, "counts": counts, "findings": findings}


class TestFingerprint(unittest.TestCase):
    def test_line_numbers_do_not_change_a_finding_identity(self):
        # The same complaint after a repair moved the code down a few lines.
        self.assertEqual(
            ledger.fingerprint(item(message="unchecked return at line 42")),
            ledger.fingerprint(item(message="unchecked return at line 87")),
        )

    def test_a_different_path_is_a_different_finding(self):
        self.assertNotEqual(
            ledger.fingerprint(item(path="a.py")),
            ledger.fingerprint(item(path="b.py")),
        )

    def test_a_different_severity_is_a_different_finding(self):
        self.assertNotEqual(
            ledger.fingerprint(item(severity="Critical")),
            ledger.fingerprint(item(severity="Warning")),
        )

    def test_summarize_keeps_counts_and_paths_but_no_finding_text(self):
        counts, findings = ledger.summarize(
            [item(severity="Critical"), item(), item(severity="Suggestion")])
        self.assertEqual(counts, {"Critical": 1, "Warning": 1, "Suggestion": 1})
        self.assertNotIn("message", json.dumps(findings))
        self.assertNotIn("fix the guard", json.dumps(findings))


class TestAssess(unittest.TestCase):
    def test_no_history_is_not_a_stop_signal(self):
        status, _ = ledger.assess([])
        self.assertEqual(status, ledger.PROGRESS)

    def test_a_round_with_no_findings_converges(self):
        status, _ = ledger.assess([round_record([], state="CLEAN")])
        self.assertEqual(status, ledger.CONVERGED)

    def test_suggestion_only_converges_rather_than_earning_a_round(self):
        status, reason = ledger.assess(
            [round_record([item(severity="Suggestion")])])
        self.assertEqual(status, ledger.CONVERGED)
        self.assertIn("proportionality", reason)

    def test_falling_required_counts_keep_the_loop_going(self):
        # Each round finds different things, and fewer of them.
        rounds = [
            round_record([item(severity="Critical", path="a.py"),
                          item(path="b.py"), item(path="c.py")]),
            round_record([item(path="d.py"), item(path="e.py")]),
            round_record([item(path="f.py")]),
        ]
        status, _ = ledger.assess(rounds)
        self.assertEqual(status, ledger.PROGRESS)

    def test_a_flat_required_count_escalates(self):
        # Three rounds, two transitions, nothing removed.
        rounds = [round_record([item(path=f"{n}.py")]) for n in range(3)]
        status, reason = ledger.assess(rounds)
        self.assertEqual(status, ledger.ESCALATE)
        self.assertIn("not decreased", reason)

    def test_two_rounds_without_progress_are_not_yet_an_escalation(self):
        rounds = [round_record([item(path=f"{n}.py")]) for n in range(2)]
        status, _ = ledger.assess(rounds)
        self.assertEqual(status, ledger.PROGRESS)

    def test_a_finding_surviving_two_repairs_escalates(self):
        stubborn = item(severity="Critical", path="core.py",
                        message="the lock is still released early")
        rounds = [
            round_record([stubborn, item(), item()]),
            round_record([stubborn, item()]),
            round_record([stubborn]),
        ]
        status, reason = ledger.assess(rounds)
        self.assertEqual(status, ledger.ESCALATE)
        self.assertIn("core.py", reason)
        self.assertIn("survived", reason)

    def test_a_finding_that_came_back_after_being_fixed_is_not_a_survivor(self):
        recurring = item(severity="Critical", path="core.py")
        rounds = [
            round_record([recurring, item(), item()]),
            round_record([item()]),
            round_record([recurring]),
        ]
        status, _ = ledger.assess(rounds)
        # Counts still fell overall, and the finding did not survive a repair
        # untouched, so this is a new problem rather than a stuck loop.
        self.assertEqual(status, ledger.PROGRESS)

    def test_a_repeated_suggestion_does_not_escalate(self):
        nit = item(severity="Suggestion", path="a.py")
        rounds = [round_record([nit]) for _ in range(3)]
        status, _ = ledger.assess(rounds)
        self.assertEqual(status, ledger.CONVERGED)


class TestLedgerFile(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = os.path.join(self.tmp.name, "ledger")

    def tearDown(self):
        self.tmp.cleanup()

    def test_slice_ids_that_clean_to_the_same_name_get_separate_files(self):
        self.assertNotEqual(ledger.slug("feature/one"), ledger.slug("feature one"))

    def test_slug_is_a_safe_filename(self):
        name = ledger.slug("../../etc/passwd")
        self.assertNotIn("/", name)
        self.assertFalse(name.startswith("."))

    def test_round_trip(self):
        path = ledger.path_for(self.dir, "slice-a")
        ledger.append_round(path, {"state": "ISSUES", "counts": {"Warning": 1}})
        ledger.append_round(path, {"state": "CLEAN", "counts": {}})
        rounds = ledger.read_rounds(path)
        self.assertEqual([r["state"] for r in rounds], ["ISSUES", "CLEAN"])

    def test_a_missing_ledger_reads_as_no_history(self):
        self.assertEqual(ledger.read_rounds(
            ledger.path_for(self.dir, "never-written")), [])

    def test_a_damaged_line_is_skipped_not_fatal(self):
        path = ledger.path_for(self.dir, "slice-b")
        ledger.append_round(path, {"state": "ISSUES"})
        with open(path, "a") as fh:
            fh.write("{not json\n\n")
        ledger.append_round(path, {"state": "CLEAN"})
        self.assertEqual([r["state"] for r in ledger.read_rounds(path)],
                         ["ISSUES", "CLEAN"])

    def test_concurrent_rounds_do_not_tear_each_other(self):
        # Independent reviews of one slice may finish at the same moment; a
        # torn line would silently drop the history the stop rules run on.
        path = ledger.path_for(self.dir, "slice-c")
        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(
                lambda n: ledger.append_round(
                    path, {"state": "ISSUES", "n": n, "pad": "x" * 5000}),
                range(64)))
        rounds = ledger.read_rounds(path)
        self.assertEqual(len(rounds), 64)
        self.assertEqual(sorted(r["n"] for r in rounds), list(range(64)))

    def test_a_nonnumeric_count_does_not_crash_assess(self):
        path = ledger.path_for(self.dir, "damaged")
        ledger.append_round(path, {"state": "ISSUES",
                                   "counts": {"Critical": "many"},
                                   "findings": [{"severity": "Critical"}]})
        rounds = ledger.read_rounds(path)
        # A file on disk can be corrupted by anything; a completed review must
        # not turn into a crash because of it.
        status, _ = ledger.assess(rounds)
        self.assertIn(status, (ledger.PROGRESS, ledger.CONVERGED))

    def test_undecodable_bytes_do_not_hide_the_rounds_after_them(self):
        path = ledger.path_for(self.dir, "binary")
        ledger.append_round(path, {"state": "ISSUES", "counts": {"Warning": 1}})
        with open(path, "ab") as fh:
            fh.write(b"\xff\xfe not json\n")
        ledger.append_round(path, {"state": "CLEAN", "counts": {}})
        self.assertEqual([r["state"] for r in ledger.read_rounds(path)],
                         ["ISSUES", "CLEAN"])

    def test_append_and_read_returns_the_slice_including_this_round(self):
        path = ledger.path_for(self.dir, "combined")
        ledger.append_round(path, {"state": "ISSUES", "counts": {"Warning": 2}})
        rounds = ledger.append_and_read(
            path, {"state": "ISSUES", "counts": {"Warning": 1}})
        self.assertEqual(len(rounds), 2)
        self.assertEqual(ledger.required_count(rounds[-1]), 1)

    def test_concurrent_append_and_read_never_loses_a_round(self):
        path = ledger.path_for(self.dir, "racing")
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(
                lambda n: ledger.append_and_read(
                    path, {"state": "ISSUES", "n": n,
                           "counts": {"Warning": 1}}),
                range(32)))
        # Every caller sees its own round, and the last sees all of them.
        self.assertEqual(max(len(r) for r in results), 32)
        self.assertEqual(len(ledger.read_rounds(path)), 32)


SKILL_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FAKE = os.path.join(SKILL_ROOT, "tests", "fake_claude.py")


class TestRoundGate(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "s.jsonl")

    def tearDown(self):
        self.tmp.cleanup()

    def gate(self, n, reason=None):
        return ledger.round_gate([round_record([item()])] * n, reason,
                                 prog="h", slice_id="s")

    def test_two_rounds_run_freely_and_a_third_needs_a_reason(self):
        for n in range(2):
            self.assertIsNone(self.gate(n))
        refusal = self.gate(2)
        self.assertIn("round 3 is refused", refusal)
        self.assertIn("merge", refusal)
        self.assertIn("Do not park", refusal)
        self.assertIn('--continue-after "rebase delta" or "red gate repair"', refusal)
        self.assertIsNone(self.gate(5, "#1 survived the repair"))

    def check(self, rounds, reason, verdicts=()):
        return ledger.round_gate(rounds, reason, prog="h", slice_id="s",
                                 verdict_records=verdicts)

    def test_third_round_requires_a_recorded_acceptance_for_a_required_finding(self):
        latest = round_record([item("Warning", "new.py"), item("Suggestion", "a.py"),
                               item("Critical", "a.py")])
        rounds = [round_record([]), latest]
        accepted = [{"round": 2, "verdicts": [{"finding": n, "verdict": "accepted"}
                                             for n in (1, 2)]}]
        rejected = {"round": 2, "verdicts": [{"finding": 1, "verdict": "rejected"}]}
        self.assertIsNone(self.check(rounds, "#1: fails on supported input", accepted))
        for reason, verdicts in (("#2", accepted), ("#3", accepted),
                                 ("#1", accepted + [rejected])):
            self.assertIn("does not allow round 3", self.check(rounds, reason, verdicts))

    def test_new_repair_is_only_a_third_round_reason(self):
        rounds = [round_record([])] * 2
        reason = "new repair: migration needs a review"
        self.assertIsNone(self.check(rounds, reason))
        self.assertIsNotNone(self.check(rounds, "new repair: "))
        self.assertIsNotNone(self.check(rounds + rounds[:1], reason))

    def test_coverage_retry_requires_a_scoped_previous_round(self):
        rounds = [round_record([item("Critical")]), round_record([])]
        reason = "coverage retry: repair was truncated"
        self.assertIsNotNone(self.check(rounds, reason))
        rounds[-1] = dict(rounds[-1], scoped=True)
        self.assertIsNone(self.check(rounds, reason))
        self.assertIsNotNone(self.check(rounds, "coverage retry: "))
        self.assertIsNotNone(self.check([round_record([item()]), rounds[-1]], reason))
        rejected = [{"round": 1, "verdicts": [{"finding": 1, "verdict": "rejected"}]}]
        self.assertIsNotNone(self.check(rounds, reason, rejected))
        retry = dict(rounds[-1], continue_after=reason)
        self.assertIsNone(self.check(rounds + [retry], reason))
        self.assertIsNotNone(self.check(rounds + [dict(retry, scoped=False)], reason))

    def test_a_reason_must_name_an_eligible_finding_of_the_previous_round(self):
        earlier = [round_record([item(path="a.py")])] * 2
        latest = round_record([item("Critical", "c.py", "lost write"),
                               item("Warning", "a.py", "guard again"),
                               item("Warning", "new.py", "fresh nit"),
                               item("Suggestion", "a.py", "rename")])
        rounds = earlier + [latest]
        self.assertIsNone(self.check(rounds, "Critical #1 accepted"))
        self.assertIsNone(self.check(rounds, "#2 survived the repair"))
        fingerprint = latest["findings"][0]["fingerprint"]
        self.assertIsNone(self.check(rounds, f"finding {fingerprint}"))
        self.assertIsNone(self.check(rounds, "#3-#4 and #1"))
        for reason in ("round 3 accepted Criticals", "#3 new Warning",
                       "#4 suggestion", "#9", "a1b2c3d4e5f6"):
            refusal = self.check(rounds, reason)
            self.assertIn("does not allow round 4", refusal, reason)
            self.assertIn("eligible: #1 (Critical), #2 (Warning that survived "
                          "a repair)", refusal)
        # A finding recorded as rejected no longer counts; the latest verdict wins.
        rejected = [{"kind": "verdicts", "round": 3,
                     "verdicts": [{"finding": 1, "verdict": "accepted"}]},
                    {"kind": "verdicts", "round": 3,
                     "verdicts": [{"finding": 1, "verdict": "rejected"}]},
                    {"kind": "verdicts", "round": 2,
                     "verdicts": [{"finding": 2, "verdict": "rejected"}]}]
        self.assertIn("is not a Critical", self.check(rounds, "#1", rejected))
        self.assertIsNone(self.check(rounds, "#2", rejected))
        # Damaged verdict lines judge nothing and never crash the gate.
        damaged = [{"kind": "verdicts", "round": 3, "verdicts": 1},
                   {"kind": "verdicts", "round": 3, "verdicts": [{"finding": 1, "verdict": 7}]}]
        self.assertIsNone(self.check(rounds, "#1", rejected[:1] + damaged))
        # A malformed acceptance (True == 1 in Python) leaves the rejection in force.
        forged = [{"kind": "verdicts", "round": 3, "verdicts": [{"finding": True, "verdict": "accepted"}]},
                  {"kind": "verdicts", "round": True, "verdicts": [{"finding": 1, "verdict": "accepted"}]}]
        self.assertIsNotNone(self.check(rounds, "#1", rejected[:2] + forged))

    def test_ranges_and_fingerprints_name_findings_exactly(self):
        findings = [{"severity": "Critical", "fingerprint": "aaaaaaaaaaaa"}] * 2 + [
            {"severity": "Warning"}] * 60
        self.assertEqual(ledger.named_findings("#1-50", findings), list(range(1, 51)))
        self.assertEqual(ledger.named_findings("#1-51", findings), [])  # over the limit
        self.assertEqual(ledger.named_findings("#3-#2", findings), [])
        # Two findings share the fingerprint: it names neither, #N is needed.
        self.assertEqual(ledger.named_findings("aaaaaaaaaaaa", findings), [])
        self.assertEqual(ledger.named_findings("round 3", findings), [])

    def test_a_round_without_eligible_findings_says_so(self):
        # The case that prompted the check: Warnings on new files, and a
        # reason copied from another slice that claimed accepted Criticals.
        rounds = [round_record([item(path="a.py")]), round_record([item(path="b.py")]),
                  round_record([item(path="c.py"), item(path="d.py")])]
        refusal = self.check(rounds, "round 3 accepted Criticals; design simplified")
        self.assertIn("names no finding of round 3", refusal)
        self.assertIn("round 3 has no finding that allows another round", refusal)
        clean = rounds[:2] + [round_record([], state="CLEAN")]
        self.assertIn("names no finding", self.check(clean, "#1"))

    def test_a_path_with_line_numbers_is_the_same_file(self):
        for first, then in (("a.py", "a.py:12"), ("a.py:3-9, 14", "a.py"), ("a.py:3", "a.py:40-41")):
            rounds = [round_record([item(path=first)]), round_record([]),
                      round_record([item(path=then)])]
            self.assertIsNone(self.check(rounds, "#1: still wrong"), (first, then))
        rounds = [round_record([item(path="a.py:3")]), round_record([]),
                  round_record([item(path="b.py:3")])]
        self.assertIsNotNone(self.check(rounds, "#1: new"))

    def test_the_procedural_re_reviews_need_no_finding(self):
        rounds = [round_record([], state="CLEAN")] * 3
        for reason in ("rebase delta", "Rebase delta onto 1a2b3c", "red gate repair: tests",
                       "pre-action check: plan changed after #1"):
            self.assertIsNone(self.check(rounds, reason), reason)
        self.assertIsNotNone(self.check(rounds, "after the rebase delta"))

    def test_the_reason_is_recorded_only_when_given(self):
        class R:
            state, items, started_at, ended_at = "ISSUES", [item()], 0.0, 1.0
            skipped_files = truncations = redactions = []
        plain = ledger.record_for(result=R, model="m", effort="e", run_dir="r")
        self.assertNotIn("continue_after", plain)
        given = ledger.record_for(result=R, model="m", effort="e", run_dir="r",
                                  continue_after="why")
        self.assertEqual(given["continue_after"], "why")

    def test_before_round_records_verdicts_then_refuses(self):
        directory = self.tmp.name
        path = ledger.path_for(directory, "s")
        for _ in range(3):
            ledger.append_round(path, round_record([item()]))
        kind, message, nxt = ledger.before_round(
            directory, "s", continue_after=None, verdicts={"1": "rejected"},
            prog="h")
        self.assertEqual((kind, nxt), (ledger.GATE_REFUSED, 4))
        self.assertEqual(len(ledger.read_verdicts(path)), 1)
        # The verdict just recorded rejected the only finding.
        kind, message, _ = ledger.before_round(
            directory, "s", continue_after="#1 survived", verdicts=None,
            prog="h")
        self.assertEqual(kind, ledger.GATE_REFUSED)
        self.assertIn("recorded as rejected", message)
        self.assertIsNone(ledger.before_round(
            directory, "s", continue_after="#1 survived after all",
            verdicts={"1": "accepted"}, prog="h"))
        kind, message, _ = ledger.before_round(
            directory, "s", continue_after="x", verdicts={"9": "accepted"},
            prog="h")
        self.assertEqual(kind, ledger.GATE_VERDICTS)
        self.assertIn("no finding 9", message)


class TestVerdicts(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "s.jsonl")
        self.first = [item("Critical", "a.py", "one"), item("Warning", "b.py", "two")]
        ledger.append_round(self.path, round_record(self.first))
        ledger.append_round(self.path, round_record([item("Warning", "c.py", "x")]))

    def tearDown(self):
        self.tmp.cleanup()

    def test_parse(self):
        self.assertEqual(
            ledger.parse_verdicts(["accepted:1, rejected:2", "Accepted:3"]),
            {"1": "accepted", "2": "rejected", "3": "accepted"})
        for bad in (["maybe:1"], ["accepted"], ["accepted:"], [""],
                    ["accepted:1,rejected:1"], ["1-3"], ["accepted:1", "2"],
                    ["accepted:5-2"], ["accepted:0-2"], ["accepted:1-3,rejected:2"]):
            with self.assertRaises(ValueError, msg=bad):
                ledger.parse_verdicts(bad)

    def test_parse_ranges_and_lists(self):
        self.assertEqual(ledger.parse_verdicts(["accepted:1-8"]),
                         {str(n): "accepted" for n in range(1, 9)})
        self.assertEqual(
            ledger.parse_verdicts(["accepted:1,3,5-6,rejected:2, 4,0123456789ab"]),
            {"1": "accepted", "3": "accepted", "5": "accepted", "6": "accepted",
             "2": "rejected", "4": "rejected", "0123456789ab": "rejected"})

    def test_a_range_beyond_the_findings_or_an_open_one_writes_nothing(self):
        for spec in ("accepted:1-3", "accepted:1-", "accepted:-2"):
            with self.assertRaises(ValueError, msg=spec):
                ledger.append_verdicts(self.path, ledger.parse_verdicts([spec]), round_no=1)
        self.assertEqual(ledger.read_verdicts(self.path), [])

    def test_verdict_lines_are_not_rounds_and_name_each_finding(self):
        fp = ledger.fingerprint(self.first[1])
        record = ledger.append_verdicts(
            self.path, {"1": "accepted", fp: "rejected"}, round_no=1,
            source="h", now=5)
        self.assertEqual(record["kind"], "verdicts")
        self.assertEqual(
            [(v["finding"], v["severity"], v["path"], v["verdict"])
             for v in record["verdicts"]],
            [(1, "Critical", "a.py", "accepted"), (2, "Warning", "b.py", "rejected")])
        self.assertEqual(len(ledger.read_rounds(self.path)), 2)
        self.assertEqual(ledger.read_verdicts(self.path), [record])
        # The next round is numbered after the rounds alone.
        rounds = ledger.append_and_read(self.path, round_record([]))
        self.assertEqual(len(rounds), 3)

    def test_the_latest_round_is_the_default(self):
        record = ledger.append_verdicts(self.path, {"1": "rejected"})
        self.assertEqual((record["round"], record["verdicts"][0]["path"]),
                         (2, "c.py"))

    def test_unknown_round_or_finding_writes_nothing(self):
        for pairs, round_no in (({"3": "accepted"}, 1), ({"1": "accepted"}, 3),
                                ({"0123456789ab": "accepted"}, 1),
                                ({"x": "accepted"}, 1),
                                ({"1": "accepted",
                                  ledger.fingerprint(self.first[0]): "rejected"},
                                 1)):
            with self.assertRaises(ValueError, msg=pairs):
                ledger.append_verdicts(self.path, pairs, round_no=round_no)
        self.assertEqual(ledger.read_verdicts(self.path), [])

    def test_a_torn_last_line_does_not_swallow_the_next_record(self):
        with open(self.path, "a") as fh:
            fh.write('{"state": "ISSU')  # a write cut off before its newline
        record = ledger.append_verdicts(self.path, {"1": "accepted"})
        self.assertEqual(ledger.read_verdicts(self.path), [record])
        rounds = ledger.append_and_read(self.path, round_record([]))
        self.assertEqual(len(rounds), 3)
        self.assertEqual(len(ledger.read_rounds(self.path)), 3)

    def test_a_short_write_leaves_the_ledger_as_it_was(self):
        from unittest import mock
        real = os.write
        with open(self.path, "rb") as fh:
            before = fh.read()
        # Everything but the final newline lands: the JSON body alone is readable.
        for cut in (lambda data: data[:-1], lambda data: data[:7]):
            with mock.patch.object(ledger.os, "write",
                                   side_effect=lambda fd, data: real(fd, cut(data))):
                with self.assertRaises(OSError):
                    ledger.append_verdicts(self.path, {"1": "rejected"})
                with self.assertRaises(OSError):
                    ledger.append_and_read(self.path, round_record([]))
            with open(self.path, "rb") as fh:
                self.assertEqual(fh.read(), before)
        self.assertEqual(len(ledger.read_rounds(self.path)), 2)

    def test_fingerprints_win_over_numbers_and_must_be_unique(self):
        path = os.path.join(self.tmp.name, "fp.jsonl")
        digits = {"severity": "Warning", "path": "a.py", "fingerprint": "123456789012"}
        twin = {"severity": "Warning", "path": "b.py", "fingerprint": "abcdefabcdef"}
        ledger.append_round(path, {"state": "ISSUES", "counts": {"Warning": 3},
                                   "findings": [twin, digits, dict(twin)]})
        record = ledger.append_verdicts(path, {"123456789012": "rejected"})
        self.assertEqual(record["verdicts"][0]["finding"], 2)
        with self.assertRaisesRegex(ValueError, "use the printed finding number"):
            ledger.append_verdicts(path, {"abcdefabcdef": "accepted"})
        self.assertEqual(ledger.append_verdicts(path, {"3": "accepted"})
                         ["verdicts"][0]["path"], "b.py")

    def test_a_slice_without_rounds_cannot_take_verdicts(self):
        with self.assertRaises(ValueError):
            ledger.append_verdicts(os.path.join(self.tmp.name, "new.jsonl"),
                                   {"1": "accepted"})


class TestLedgerCli(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = os.path.join(self.tmp.name, "repo")
        os.makedirs(self.repo)
        for args in (["init", "-q"], ["config", "user.email", "t@t"],
                     ["config", "user.name", "t"]):
            subprocess.run(["git", *args], cwd=self.repo, check=True,
                           capture_output=True)
        with open(os.path.join(self.repo, "a.py"), "w") as fh:
            fh.write("print(1)\n")
        subprocess.run(["git", "add", "a.py"], cwd=self.repo, check=True,
                       capture_output=True)
        subprocess.run(["git", "commit", "-qm", "i"], cwd=self.repo, check=True,
                       capture_output=True)
        with open(os.path.join(self.repo, "a.py"), "w") as fh:
            fh.write("print(2)\n")

    def tearDown(self):
        self.tmp.cleanup()

    def _run(self, name, mode="issues", *extra):
        run_dir = os.path.join(self.tmp.name, name)
        env = dict(os.environ,
                   CLAUDE_REVIEW_FAKE_CMD=f"{sys.executable} {FAKE} {mode}")
        proc = subprocess.run(
            [sys.executable, os.path.join(SKILL_ROOT, "bin", "claude-review-loop"),
             "--repo", self.repo, "--run-dir", run_dir,
             "--lock-dir", os.path.join(self.tmp.name, "lock"),
             "--ledger-dir", os.path.join(self.tmp.name, "ledger"),
             "--model", "fake/model", *extra],
            capture_output=True, text=True, env=env,
        )
        with open(os.path.join(run_dir, "result.json")) as fh:
            return proc, json.load(fh)

    def test_rounds_accumulate_under_one_slice_id(self):
        _, first = self._run("r1", "issues", "--slice-id", "my-slice")
        _, second = self._run("r2", "issues", "--slice-id", "my-slice")
        self.assertEqual(first["round"], 1)
        self.assertEqual(second["round"], 2)
        self.assertEqual(second["slice_id"], "my-slice")

    def test_a_stuck_finding_escalates_with_its_own_exit_code(self):
        # The fake reviewer returns the same Warning every round.
        self._run("r1", "issues", "--slice-id", "stuck")
        proc, second = self._run("r2", "issues", "--slice-id", "stuck")
        self.assertEqual(proc.returncode, 1, "two rounds is not yet a stuck loop")
        self.assertEqual(second["convergence"]["status"], "progress")
        proc, third = self._run("r3", "issues", "--slice-id", "stuck")
        self.assertEqual(proc.returncode, 4, proc.stdout + proc.stderr)
        self.assertEqual(third["convergence"]["status"], "escalate")
        self.assertIn("LOOP: escalate", proc.stdout)

    def test_a_clean_round_reports_convergence_and_still_exits_zero(self):
        proc, result = self._run("r1", "clean", "--slice-id", "done")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(result["convergence"]["status"], "converged")

    def test_separate_slices_do_not_share_history(self):
        self._run("a1", "issues", "--slice-id", "slice-a")
        self._run("a2", "issues", "--slice-id", "slice-a")
        proc, other = self._run("b1", "issues", "--slice-id", "slice-b")
        self.assertEqual(other["round"], 1)
        self.assertEqual(proc.returncode, 1)

    def test_a_failed_round_is_not_recorded_as_history(self):
        self._run("r1", "issues", "--slice-id", "failing")
        env_run = self._run("r2", "crash", "--slice-id", "failing")
        self.assertEqual(env_run[0].returncode, 2)
        self.assertIsNone(env_run[1]["round"])
        # The next real round is round 2, not round 3.
        _, third = self._run("r3", "issues", "--slice-id", "failing")
        self.assertEqual(third["round"], 2)

    def test_without_a_slice_id_nothing_is_recorded(self):
        proc, result = self._run("r1", "issues")
        self.assertIsNone(result["convergence"])
        self.assertEqual(proc.returncode, 1)
        self.assertNotIn("LOOP:", proc.stdout)


if __name__ == "__main__":
    unittest.main()
