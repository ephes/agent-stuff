"""emerge-daily-watch: hermetic tests with a fake glab and a fake work CLI."""

from __future__ import annotations

import datetime as dt
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import emerge_daily_watch as w

API = w.API_PROJECT

TRACE_RED = """\
\x1b[32;1m$ uv run pytest -q -n 3\x1b[0;m
=================================== FAILURES ===================================
FAILED tests/ui/test_a.py::test_one - AssertionError: assert 0 == 1
FAILED tests/ui/test_b.py::test_two - pytestqt.exceptions.TimeoutError: waitUntil timed out in 20000 milliseconds
ERROR tests/ui/test_c.py::test_three - LookupError: missing
\x1b[31m2 failed, 21057 passed, 14 skipped, 1 xfailed in 2099.37s (0:34:59)\x1b[0m
"""

TRACE_CRASH = """\
....Fatal Python error: Segmentation fault
FAILED tests/e2e/test_merge.py::test_merge[backend-off] - worker 'gw1' crashed while running 'tests/e2e/test_merge.py::test_merge[backend-off]'
1 failed, 6677 passed, 4 skipped in 103.22s (0:01:43)
"""

TRACE_OLD = "FAILED tests/ui/test_a.py::test_one - AssertionError\n1 failed, 10 passed in 3.00s\n"


def pipeline(pid: int, status: str = "failed", day: str = "2026-11-30") -> dict:
    return {"id": pid, "status": status, "sha": "6866fae8b6fc", "created_at": f"{day}T03:13:04Z",
            "web_url": f"https://git.coreso.eu/x/-/pipelines/{pid}"}


LEDGER_NOTES: list[str] = []  # notes that reached the fake ledger, across Fake instances


class Fake:
    def __init__(self, responses: dict[str, object]):
        self.responses = responses
        self.glab_calls: list[str] = []
        self.work_calls: list[list[str]] = []
        self.work_code = 0
        self.day = dt.date(2026, 11, 30)
        self.hour = 5

    def glab(self, path: str) -> str:
        self.glab_calls.append(path)
        if path not in self.responses:
            raise w.ReadError(f"unexpected {path}")
        value = self.responses[path]
        if isinstance(value, Exception):
            raise value
        return value if isinstance(value, str) else json.dumps(value)

    def work(self, args: list[str]) -> tuple[int, str, str]:
        self.work_calls.append(args)
        if args[0] == "notes":
            return 0, json.dumps({"notes": [{"text": t} for t in LEDGER_NOTES], "count": len(LEDGER_NOTES), "truncated": False, "next_cursor": None}), ""
        if args[0] == "note" and not self.work_code:
            LEDGER_NOTES.append(args[2])
        return self.work_code, "", "boom" if self.work_code else ""

    def deps(self, state: Path) -> w.Deps:
        return w.Deps(self.glab, self.work, lambda: dt.datetime.combine(self.day, dt.time(self.hour), w.STUDIO), state)

    def upserts(self) -> list[list[str]]:
        return [c for c in self.work_calls if c[0] == "upsert"]

    def notes(self) -> list[list[str]]:
        return [c for c in self.work_calls if c[0] == "note"]


def arg(call: list[str], flag: str) -> str:
    return call[call.index(flag) + 1]


def full_job_page(first_id: int) -> list[dict]:
    return [{"id": first_id - i, "name": f"frontend-shard-{i}", "status": "success"}
            for i in range(100)]


def red_responses(latest_status: str = "failed") -> dict[str, object]:
    listing = f"{API}/pipelines?source=schedule&per_page={w.HISTORY + 1}"
    return {
        listing: [pipeline(3, latest_status), pipeline(2, day="2026-11-29"), pipeline(1, day="2026-11-28")],
        f"{API}/pipelines/3/jobs?per_page=100": [
            {"id": 31, "name": "frontend-daily-full-test", "status": "failed"},
            {"id": 32, "name": "frontend-random-order-test", "status": "failed"},
            {"id": 33, "name": "backend-daily-full-test 1/4", "status": "failed"},
            {"id": 34, "name": "frontend-check-static", "status": "success"},
        ],
        f"{API}/jobs/31/trace": TRACE_RED,
        f"{API}/jobs/32/trace": TRACE_CRASH,
        f"{API}/pipelines/2/jobs?per_page=100": [{"id": 21, "name": "frontend-daily-full-test", "status": "failed"}],
        f"{API}/jobs/21/trace": TRACE_OLD,
        f"{API}/pipelines/1/jobs?per_page=100": [],
    }


class ParseTrace(unittest.TestCase):
    def test_failed_and_error_lines_with_kinds_and_totals(self):
        failures, totals = w.parse_trace(TRACE_RED)
        self.assertEqual([(f.test, f.kind) for f in failures], [
            ("tests/ui/test_a.py::test_one", "assertion"),
            ("tests/ui/test_b.py::test_two", "timeout"),
            ("tests/ui/test_c.py::test_three", "error"),
        ])
        self.assertTrue(totals.startswith("2 failed, 21057 passed"))
        self.assertNotIn("\x1b", totals)

    def test_a_crashed_worker_is_a_crash(self):
        failures, _ = w.parse_trace(TRACE_CRASH)
        self.assertEqual(failures[0].kind, "crash")

    def test_a_log_without_tests_yields_nothing(self):
        self.assertEqual(w.parse_trace("ERROR: Job failed: exit code 1\n"), ([], ""))


class Run(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = Path(self.tmp.name)
        LEDGER_NOTES.clear()

    def tearDown(self):
        self.tmp.cleanup()

    def test_only_the_scheduled_run_can_recover_a_missing_night(self):
        listing = f"{API}/pipelines?source=schedule&per_page={w.HISTORY + 1}"
        path = f"{API}/pipelines/3/jobs?per_page=100"
        for day in (dt.date(2026, 6, 15), dt.date(2026, 12, 15)):
            with self.subTest(day=day):
                state = self.state / day.isoformat()
                for old in ([], [pipeline(2, "success", str(day - dt.timedelta(days=1)))]):
                    fake = Fake({listing: old})
                    fake.day = day
                    deps = fake.deps(state)
                    fake.hour = 6
                    self.assertEqual(w.run(deps), 0)
                    self.assertEqual(fake.work_calls, [])
                    fake.hour = 7
                    self.assertEqual(w.run(deps), 0)
                    self.assertEqual(fake.glab_calls, [listing, listing])
                    if not old:
                        [alert] = fake.upserts()
                        self.assertIn(str(day), arg(alert, "--blocked-reason"))
                        self.assertEqual(arg(alert, "--stage"), "blocked")
                    else:
                        self.assertEqual(fake.work_calls, [])
                latest = pipeline(3, "running", str(day))
                fake.responses[listing] = [latest]
                latest["created_at"] = f"{day}T03:12:59Z"
                self.assertEqual(w.run(deps), 0)
                self.assertEqual(fake.work_calls, [])
                latest["created_at"] = f"{day}T05:13:04+02:00"
                fake.responses[path] = self._jobs("success", "success")
                fake.responses[path].append({"id": 40, "name": "backend", "status": "running"})
                for _ in range(2):
                    self.assertEqual(w.run(deps), 0)
                self.assertEqual([arg(up, "--stage") for up in fake.upserts()], ["installed"])
                self.assertEqual(len(fake.notes()), 1)

    def test_before_the_scheduled_start_waits_without_contacting_gitlab(self):
        for day, hour in ((dt.date(2026, 12, 15), 4), (dt.date(2026, 6, 15), 5)):
            with self.subTest(day=day):
                fake = Fake({})
                fake.day, fake.hour = day, hour
                self.assertEqual(w.run(fake.deps(self.state)), 0)
                self.assertEqual(fake.glab_calls, [])
                self.assertEqual(fake.work_calls, [])

    def test_listing_that_returns_after_midnight_cannot_publish_yesterday(self):
        fake = Fake(red_responses())
        deps = fake.deps(self.state)
        before = dt.datetime(2026, 11, 30, 23, 59, 59, tzinfo=w.STUDIO)
        deps.now = lambda: before + dt.timedelta(seconds=2 if fake.glab_calls else 0)
        self.assertEqual(w.run(deps), 0)
        self.assertEqual(len(fake.glab_calls), 1)
        self.assertEqual(fake.work_calls, [])

    def test_midnight_during_job_or_trace_reads_discards_the_outcome(self):
        for path in (f"{API}/pipelines/3/jobs?per_page=100", f"{API}/jobs/31/trace"):
            with self.subTest(path=path):
                fake = Fake(red_responses())
                deps = fake.deps(self.state)
                before = dt.datetime(2026, 11, 30, 23, 59, 59, tzinfo=w.STUDIO)
                deps.now = lambda: before + dt.timedelta(seconds=2 if path in fake.glab_calls else 0)
                self.assertEqual(w.run(deps), 0)
                self.assertIn(path, fake.glab_calls)
                self.assertEqual(fake.work_calls, [])

    def test_jobs_returning_at_the_deadline_alert_for_a_missing_job(self):
        path = f"{API}/pipelines/3/jobs?per_page=100"
        responses = red_responses()
        responses[path] = self._jobs("success")
        fake = Fake(responses)
        deps = fake.deps(self.state)
        before = dt.datetime(2026, 11, 30, 6, 59, 59, tzinfo=w.STUDIO)
        deps.now = lambda: before + dt.timedelta(seconds=2 if path in fake.glab_calls else 0)
        self.assertEqual(w.run(deps), 0)
        [alert] = fake.upserts()
        self.assertIn("frontend-random-order-test", arg(alert, "--blocked-reason"))

    def test_yesterdays_read_error_cannot_consume_todays_alert(self):
        path = f"{API}/pipelines/3/jobs?per_page=100"
        responses = red_responses()
        responses[path] = w.ReadError("jobs unavailable")
        fake = Fake(responses)
        deps = fake.deps(self.state)
        before = dt.datetime(2026, 11, 30, 23, 59, tzinfo=w.STUDIO)
        today = dt.datetime(2026, 12, 1, 7, tzinfo=w.STUDIO)
        deps.now = lambda: today if path in fake.glab_calls else before
        self.assertEqual(w.run(deps), 0)
        self.assertEqual(fake.work_calls, [])
        self.assertFalse((self.state / "unreadable-2026-12-01").exists())
        fake.responses.clear()
        self.assertEqual(w.run(deps), 1)
        self.assertEqual(len(fake.upserts()), 1)

    def test_listing_that_fails_at_the_deadline_alerts(self):
        fake = Fake({})
        deps = fake.deps(self.state)
        before = dt.datetime(2026, 11, 30, 6, 59, 59, tzinfo=w.STUDIO)
        deps.now = lambda: before + dt.timedelta(seconds=2 if fake.glab_calls else 0)
        self.assertEqual(w.run(deps), 1)
        [alert] = fake.upserts()
        self.assertIn("Pipeline nicht lesbar", arg(alert, "--blocked-reason"))

    def test_pipeline_created_while_reading_the_listing(self):
        responses = red_responses("success")
        listing = f"{API}/pipelines?source=schedule&per_page={w.HISTORY + 1}"
        responses[listing][0]["created_at"] = "2026-11-30T06:00:01Z"
        responses[f"{API}/pipelines/3/jobs?per_page=100"] = self._jobs("success", "success")
        fake = Fake(responses)
        deps = fake.deps(self.state)
        deps.now = lambda: dt.datetime(2026, 11, 30, 7, 0, int(listing in fake.glab_calls), tzinfo=w.STUDIO)
        self.assertEqual(w.run(deps), 0)
        self.assertEqual([arg(up, "--stage") for up in fake.upserts()], ["installed"])

    def test_missing_night_completes_yesterdays_pending_note(self):
        fake = Fake(red_responses())
        codes = iter([0, 1])
        fake.work = lambda args: (fake.work_calls.append(args), next(codes), "", "")[1:]
        self.assertEqual(w.run(fake.deps(self.state)), 1)
        nextday = Fake(red_responses())
        nextday.day = dt.date(2026, 12, 1)
        nextday.hour = 7
        for _ in range(2):
            self.assertEqual(w.run(nextday.deps(self.state)), 0)
        self.assertEqual(len(nextday.notes()), 1)
        self.assertIn("Daily-Run 3", nextday.notes()[0][2])
        self.assertEqual([arg(up, "--stage") for up in nextday.upserts()], ["blocked"])
        self.assertIn("2026-12-01", arg(nextday.upserts()[0], "--blocked-reason"))

    def test_static_only_then_late_jobs(self):
        responses = red_responses("running")
        path = f"{API}/pipelines/3/jobs?per_page=100"
        jobs = responses[path] = [{"id": 34, "name": "frontend-check-static", "status": "success"}]
        fake = Fake(responses)
        deps = fake.deps(self.state)
        self.assertEqual(w.run(deps), 0)
        self.assertEqual(fake.work_calls, [])
        fake.hour = 7
        for _ in range(2):
            self.assertEqual(w.run(deps), 0)
        [alert] = fake.upserts()
        reason = arg(alert, "--blocked-reason")
        self.assertIn("frontend-daily-full-test", reason)
        self.assertIn("frontend-random-order-test", reason)
        jobs.extend(self._jobs("success"))
        self.assertEqual(w.run(deps), 0)
        reason = arg(fake.upserts()[-1], "--blocked-reason")
        self.assertNotIn("frontend-daily-full-test", reason)
        self.assertIn("frontend-random-order-test", reason)
        jobs.append({"id": 32, "name": "frontend-random-order-test", "status": "running"})
        self.assertEqual(w.run(deps), 0)
        self.assertEqual(len(fake.upserts()), 2)
        jobs[-1]["status"] = "success"
        for _ in range(2):
            self.assertEqual(w.run(deps), 0)
        self.assertEqual([arg(up, "--stage") for up in fake.upserts()], ["blocked", "blocked", "installed"])
        self.assertEqual(len(fake.notes()), 1)

    def test_an_unconfirmed_recovery_does_not_silence_the_next_missing_alert(self):
        path = f"{API}/pipelines/3/jobs?per_page=100"
        responses = red_responses("success")
        responses[path] = self._jobs("success")
        fake = Fake(responses)
        fake.hour = 7
        deps = fake.deps(self.state)
        self.assertEqual(w.run(deps), 0)
        responses[path] = self._jobs("success", "success")
        fake.work_code = 1  # the green write lands, its answer does not
        self.assertEqual(w.run(deps), 1)
        fake.work_code = 0
        responses[path] = self._jobs("success")
        self.assertEqual(w.run(deps), 0)
        self.assertEqual([arg(up, "--stage") for up in fake.upserts()], ["blocked", "installed", "blocked"])

    def test_exactly_100_jobs_needs_an_empty_second_page(self):
        path = f"{API}/pipelines/3/jobs?per_page=100"
        jobs = full_job_page(300)
        fake = Fake({path: jobs, path + "&page=2": []})
        self.assertEqual(w._jobs(fake.deps(self.state), 3), jobs)
        self.assertEqual(fake.glab_calls, [path, path + "&page=2"])

    def test_a_page_that_repeats_earlier_jobs_is_a_read_error(self):
        path = f"{API}/pipelines/3/jobs?per_page=100"
        jobs = full_job_page(300)
        fake = Fake({path: jobs, path + "&page=2": jobs})
        with self.assertRaisesRegex(w.ReadError, "repeats earlier jobs"):
            w._jobs(fake.deps(self.state), 3)
        self.assertEqual(fake.glab_calls, [path, path + "&page=2"])

    def test_a_job_that_shifts_onto_the_next_page_is_counted_once(self):
        path = f"{API}/pipelines/3/jobs?per_page=100"
        first = full_job_page(300)
        fake = Fake({path: first, path + "&page=2": [first[-1], {"id": 1, "name": "frontend-x", "status": "failed"}]})
        jobs = w._jobs(fake.deps(self.state), 3)
        self.assertEqual(len(jobs), 101)
        self.assertEqual(len({job["id"] for job in jobs}), 101)

    def test_job_pages_stop_at_a_limit(self):
        path = f"{API}/pipelines/3/jobs?per_page=100"
        responses = {path: full_job_page(100_000)}
        for page in range(2, 52):
            responses[f"{path}&page={page}"] = full_job_page(100_000 - 100 * (page - 1))
        fake = Fake(responses)
        with self.assertRaisesRegex(w.ReadError, "50 full pages"):
            w._jobs(fake.deps(self.state), 3)
        self.assertEqual(len(fake.glab_calls), 50)

    def test_page_two_controls_readiness_recurrence_and_later_updates(self):
        responses = red_responses("running")
        current = f"{API}/pipelines/3/jobs?per_page=100"
        earlier = f"{API}/pipelines/2/jobs?per_page=100"
        responses[current] = full_job_page(300)
        responses[earlier] = full_job_page(150)
        last_job = {"id": 39, "name": "frontend-last", "status": "running"}
        responses[current + "&page=2"] = [last_job, *self._jobs("success", "success")]
        responses[f"{API}/jobs/39/trace"] = TRACE_RED
        responses[earlier + "&page=2"] = [{"id": 21, "name": "frontend-last", "status": "failed"}]
        fake = Fake(responses)
        self.assertEqual(w.run(fake.deps(self.state)), 0)
        self.assertEqual(fake.work_calls, [])

        last_job["status"] = "failed"
        self.assertEqual(w.run(fake.deps(self.state)), 0)
        self.assertEqual(arg(fake.upserts()[-1], "--stage"), "blocked")
        report = (self.state / "reports" / "3.md").read_text()
        self.assertIn("Job `frontend-last`", report)
        self.assertIn("`tests/ui/test_a.py::test_one` [assertion, auch in 1 früheren", report)

        last_job["status"] = "success"
        self.assertEqual(w.run(fake.deps(self.state)), 0)
        self.assertEqual(arg(fake.upserts()[-1], "--stage"), "installed")
        self.assertTrue(fake.notes()[-1][2].startswith("Aktualisiert:"))

    def test_unreadable_second_job_page_cannot_publish_green(self):
        responses = red_responses()
        path = f"{API}/pipelines/3/jobs?per_page=100"
        responses[path] = full_job_page(300)
        responses[path + "&page=2"] = w.ReadError("second page unavailable")
        fake = Fake(responses)
        fake.hour = 7
        self.assertEqual(w.run(fake.deps(self.state)), 1)
        [alert] = fake.upserts()
        self.assertEqual(arg(alert, "--stage"), "blocked")
        self.assertIn("second page unavailable", arg(alert, "--blocked-reason"))
        self.assertFalse((self.state / "handled" / "3.json").exists())
        self.assertFalse((self.state / "reports" / "3.md").exists())

    def test_red_frontend_blocks_the_item_for_claude_once(self):
        fake = Fake(red_responses())
        self.assertEqual(w.run(fake.deps(self.state)), 0)
        [up] = fake.upserts()
        self.assertEqual(arg(up, "--stage"), "blocked")
        self.assertEqual(arg(up, "--owner"), "claude")
        reason = arg(up, "--blocked-reason")
        self.assertIn("Daily-Run 3 (2026-11-30): 4 Frontend-Testfehler", reason)
        self.assertIn("neu 3, wiederkehrend 1, Absturz 1", reason)
        self.assertEqual(len(fake.notes()), 1)
        report = (self.state / "reports" / "3.md").read_text()
        self.assertIn("`tests/ui/test_a.py::test_one` [assertion, auch in 1 früheren", report)
        self.assertIn("Backend-Jobs rot (nur zur Info): backend-daily-full-test 1/4", report)
        self.assertNotIn("trace", " ".join(c for c in fake.glab_calls if "/jobs/33/" in c))

        again = Fake(red_responses())
        self.assertEqual(w.run(again.deps(self.state)), 0)
        self.assertEqual(again.work_calls, [])

    def test_job_logs_are_read_once(self):
        fake = Fake(red_responses())
        w.run(fake.deps(self.state), dry_run=True)
        second = Fake(red_responses())
        w.run(second.deps(self.state), dry_run=True)
        self.assertFalse([c for c in second.glab_calls if c.endswith("/trace")])

    def test_a_running_pipeline_waits_while_a_frontend_job_runs(self):
        responses = red_responses("running")
        responses[f"{API}/pipelines/3/jobs?per_page=100"] = [
            {"id": 31, "name": "frontend-daily-full-test", "status": "failed"},
            {"id": 32, "name": "frontend-random-order-test", "status": "running"}]
        fake = Fake(responses)
        self.assertEqual(w.run(fake.deps(self.state)), 0)
        self.assertEqual(fake.work_calls, [])
        self.assertFalse([c for c in fake.glab_calls if c.endswith("/trace")])

    def test_a_running_pipeline_without_frontend_jobs_yet_waits(self):
        responses = red_responses("running")
        responses[f"{API}/pipelines/3/jobs?per_page=100"] = []
        fake = Fake(responses)
        self.assertEqual(w.run(fake.deps(self.state)), 0)
        self.assertEqual(fake.work_calls, [])

    def test_finished_frontend_jobs_are_judged_while_the_backend_still_runs(self):
        responses = red_responses("running")
        responses[f"{API}/pipelines/3/jobs?per_page=100"].append(
            {"id": 36, "name": "backend-daily-full-test 2/4", "status": "running"})
        fake = Fake(responses)
        self.assertEqual(w.run(fake.deps(self.state)), 0)
        [up] = fake.upserts()
        self.assertEqual(arg(up, "--stage"), "blocked")
        self.assertIn("Backend-Angaben sind vorläufig", (self.state / "reports" / "3.md").read_text())

    def test_green_frontend_while_the_backend_runs_says_so(self):
        responses = red_responses("running")
        responses[f"{API}/pipelines/3/jobs?per_page=100"] = [
            {"id": 31, "name": "frontend-daily-full-test", "status": "success"},
            {"id": 32, "name": "frontend-random-order-test", "status": "success"},
            {"id": 36, "name": "backend-daily-full-test 2/4", "status": "running"}]
        fake = Fake(responses)
        w.run(fake.deps(self.state))
        self.assertIn("Frontend grün (Backend lief noch)", fake.notes()[0][2])

    def test_green_frontend_marks_the_item_installed(self):
        responses = red_responses()
        responses[f"{API}/pipelines/3/jobs?per_page=100"] = [
            {"id": 31, "name": "frontend-daily-full-test", "status": "success"},
            {"id": 32, "name": "frontend-random-order-test", "status": "success"},
            {"id": 33, "name": "backend-daily-full-test 1/4", "status": "failed"}]
        fake = Fake(responses)
        self.assertEqual(w.run(fake.deps(self.state)), 0)
        [up] = fake.upserts()
        self.assertEqual(arg(up, "--stage"), "installed")
        self.assertEqual(arg(up, "--owner"), w.AGENT)
        self.assertIn("Frontend grün; Backend rot: backend-daily-full-test 1/4", fake.notes()[0][2])
        self.assertEqual(arg(up, "--blocked-reason"), "")

    def test_a_job_without_recognised_tests_still_blocks(self):
        responses = red_responses()
        responses[f"{API}/pipelines/3/jobs?per_page=100"] = [
            {"id": 35, "name": "frontend-daily-full-test", "status": "failed"},
            {"id": 32, "name": "frontend-random-order-test", "status": "success"}]
        responses[f"{API}/jobs/35/trace"] = "ERROR: Job failed: exit code 137\n"
        fake = Fake(responses)
        w.run(fake.deps(self.state))
        [up] = fake.upserts()
        self.assertEqual(arg(up, "--stage"), "blocked")
        self.assertIn("1 Job(s) ohne erkannte Tests", arg(up, "--blocked-reason"))

    def test_dry_run_writes_no_item_and_leaves_the_pipeline_unhandled(self):
        fake = Fake(red_responses())
        self.assertEqual(w.run(fake.deps(self.state), dry_run=True), 0)
        self.assertEqual(fake.work_calls, [])
        self.assertFalse((self.state / "handled" / "3.json").exists())

    def test_a_failed_upsert_keeps_the_pipeline_unhandled(self):
        fake = Fake(red_responses())
        fake.work_code = 1
        self.assertEqual(w.run(fake.deps(self.state)), 1)
        self.assertEqual(fake.notes(), [])  # no note for an item that was not written
        retry = Fake(red_responses())
        self.assertEqual(w.run(retry.deps(self.state)), 0)
        self.assertEqual((len(retry.upserts()), len(retry.notes())), (1, 1))

    def test_malformed_job_alerts_once_after_deadline_then_recovers(self):
        responses = red_responses()
        jobs = responses[f"{API}/pipelines/3/jobs?per_page=100"]
        jobs.append(None)
        fake = Fake(responses)
        deps = fake.deps(self.state)
        self.assertEqual(w.run(deps), 1)
        self.assertEqual(fake.work_calls, [])
        for fake.hour in (7, 8):
            self.assertEqual(w.run(deps), 1)
        [alert] = fake.upserts()
        self.assertIn("Pipeline nicht lesbar", arg(alert, "--blocked-reason"))
        self.assertEqual(fake.notes(), [])
        jobs.pop()
        jobs[0]["extra"] = {"unknown": True}
        self.assertEqual(w.run(deps), 0)
        self.assertIn("4 Frontend-Testfehler", arg(fake.upserts()[1], "--blocked-reason"))
        self.assertEqual(len(fake.notes()), 1)
        self.assertFalse((self.state / "alert-active").exists())

    def test_malformed_current_listing_or_fields_are_read_errors(self):
        listing = f"{API}/pipelines?source=schedule&per_page={w.HISTORY + 1}"
        path = f"{API}/pipelines/3/jobs?per_page=100"
        cases = [(listing, {"items": []}), (listing, [None])]
        for field, invalid in [("id", True), ("created_at", None), ("created_at", "2026-11-30"), ("status", []),
                               ("sha", "")]:
            cases.append((listing, [pipeline(3) | {field: invalid}]))
        job = {"id": 31, "name": "frontend", "status": "success"}
        for field, invalid in [("id", []), ("id", 2**63), ("name", None), ("status", " "), ("status", "failed ")]:
            cases.append((path, [job | {field: invalid}]))
        for key, value in cases:
            with self.subTest(key=key, value=value):
                responses = red_responses()
                responses[key] = value
                fake = Fake(responses)
                self.assertEqual(w.run(fake.deps(self.state)), 1)
                self.assertEqual(fake.work_calls, [])

    def test_pipeline_evidence_uses_the_configured_project_and_numeric_id(self):
        responses = red_responses()
        listing = f"{API}/pipelines?source=schedule&per_page={w.HISTORY + 1}"
        responses[listing][0]["web_url"] = "https://gıt.coreso.eu/broken\0\ud800"
        fake = Fake(responses)
        self.assertEqual(w.run(fake.deps(self.state)), 0)
        expected = f"https://{w.GITLAB_HOST}/{w.PROJECT}/-/pipelines/3"
        self.assertEqual(arg(fake.upserts()[0], "--evidence"), "Pipeline=" + expected)
        self.assertEqual(arg(fake.notes()[0], "--link"), expected)
        self.assertIn(expected, (self.state / "reports" / "3.md").read_text())

    def test_malformed_history_entries_preserve_todays_failure(self):
        responses = red_responses()
        listing = f"{API}/pipelines?source=schedule&per_page={w.HISTORY + 1}"
        responses[listing].insert(1, None)
        responses[listing].insert(2, pipeline(9) | {"status": None})
        responses[f"{API}/pipelines/9/jobs?per_page=100"] = []
        responses[f"{API}/pipelines/1/jobs?per_page=100"] = [None]
        fake = Fake(responses)
        self.assertEqual(w.run(fake.deps(self.state)), 0)
        [up] = fake.upserts()
        self.assertIn("4 Frontend-Testfehler", arg(up, "--blocked-reason"))
        report = (self.state / "reports" / "3.md").read_text()
        self.assertIn("3 nicht lesbar, Vergleich unvollständig", report)
        self.assertIn("auch in 1 früheren", report)

    def test_unreadable_before_the_final_hour_reports_nothing(self):
        fake = Fake({})
        fake.hour = 5
        self.assertEqual(w.run(fake.deps(self.state)), 1)
        self.assertEqual(fake.work_calls, [])

    def test_unreadable_at_the_final_hour_blocks_once_a_day(self):
        fake = Fake({})
        fake.hour = 7
        self.assertEqual(w.run(fake.deps(self.state)), 1)
        [up] = fake.upserts()
        self.assertEqual(arg(up, "--stage"), "blocked")
        self.assertIn("Pipeline nicht lesbar", arg(up, "--blocked-reason"))
        again = Fake({})
        again.hour = 8
        w.run(again.deps(self.state))
        self.assertEqual(again.work_calls, [])

    def test_a_failed_note_is_retried_alone(self):
        fake = Fake(red_responses())
        codes = iter([0, 1])
        fake.work = lambda args: (fake.work_calls.append(args), next(codes), "", "")[1:]
        self.assertEqual(w.run(fake.deps(self.state)), 1)
        retry = Fake(red_responses())
        self.assertEqual(w.run(retry.deps(self.state)), 0)
        self.assertEqual((len(retry.upserts()), len(retry.notes())), (0, 1))
        third = Fake(red_responses())
        w.run(third.deps(self.state))
        self.assertEqual(third.work_calls, [])

    def test_a_failed_alert_upsert_is_retried_the_same_day(self):
        fake = Fake({})
        fake.hour = 7
        fake.work_code = 1
        w.run(fake.deps(self.state))
        again = Fake({})
        again.hour = 8
        w.run(again.deps(self.state))
        self.assertEqual(len(again.upserts()), 1)

    def test_a_handled_outcome_is_restored_after_an_unreadable_alert(self):
        w.run(Fake(red_responses()).deps(self.state))
        outage = Fake({})
        outage.hour = 7
        w.run(outage.deps(self.state))
        back = Fake(red_responses())
        back.hour = 9
        self.assertEqual(w.run(back.deps(self.state)), 0)
        [up] = back.upserts()
        self.assertIn("4 Frontend-Testfehler", arg(up, "--blocked-reason"))
        self.assertEqual(back.notes(), [])
        later = Fake(red_responses())
        w.run(later.deps(self.state))
        self.assertEqual(later.work_calls, [])

    def test_unreadable_history_still_publishes_the_current_run(self):
        responses = red_responses()
        responses[f"{API}/pipelines/2/jobs?per_page=100"] = w.ReadError("trace erased")
        fake = Fake(responses)
        self.assertEqual(w.run(fake.deps(self.state)), 0)
        [up] = fake.upserts()
        self.assertIn("Historie unvollständig", arg(up, "--blocked-reason"))
        self.assertIn("1 nicht lesbar, Vergleich unvollständig", (self.state / "reports" / "3.md").read_text())

    def test_a_damaged_cache_entry_is_read_again(self):
        (self.state / "jobs").mkdir(parents=True)
        (self.state / "jobs" / "31.json").write_text('{"failures": [')
        fake = Fake(red_responses())
        self.assertEqual(w.run(fake.deps(self.state), dry_run=True), 0)
        self.assertIn(f"{API}/jobs/31/trace", fake.glab_calls)

    def test_an_unfinished_frontend_job_is_not_green(self):
        responses = red_responses()
        responses[f"{API}/pipelines/3/jobs?per_page=100"] = [
            {"id": 31, "name": "frontend-daily-full-test", "status": "canceled"},
            {"id": 32, "name": "frontend-random-order-test", "status": "success"}]
        fake = Fake(responses)
        w.run(fake.deps(self.state))
        [up] = fake.upserts()
        self.assertEqual(arg(up, "--stage"), "blocked")
        self.assertIn("nicht durchgelaufen: frontend-daily-full-test (canceled)", arg(up, "--blocked-reason"))


    def test_an_alert_after_a_failed_note_restores_the_outcome_and_completes_the_note(self):
        fake = Fake(red_responses())
        codes = iter([0, 1])
        fake.work = lambda args: (fake.work_calls.append(args), next(codes), "", "")[1:]
        w.run(fake.deps(self.state))
        outage = Fake({})
        outage.hour = 7
        w.run(outage.deps(self.state))
        back = Fake(red_responses())
        back.hour = 9
        self.assertEqual(w.run(back.deps(self.state)), 0)
        self.assertEqual((len(back.upserts()), len(back.notes())), (1, 1))
        self.assertIn("4 Frontend-Testfehler", arg(back.upserts()[0], "--blocked-reason"))

    def test_a_note_that_landed_before_an_interruption_is_not_sent_again(self):
        fake = Fake(red_responses())
        w.run(fake.deps(self.state))
        rec_path = self.state / "handled" / "3.json"
        rec = json.loads(rec_path.read_text())
        rec["noted"] = False  # the note landed, recording it did not
        rec_path.write_text(json.dumps(rec))
        retry = Fake(red_responses())
        self.assertEqual(w.run(retry.deps(self.state)), 0)
        self.assertEqual(retry.notes(), [])
        self.assertEqual(len(LEDGER_NOTES), 1)

    def test_a_pending_note_of_an_older_pipeline_is_completed_without_touching_the_item(self):
        fake = Fake(red_responses())
        codes = iter([0, 1])
        fake.work = lambda args: (fake.work_calls.append(args), next(codes), "", "")[1:]
        w.run(fake.deps(self.state))
        responses = red_responses()
        listing = f"{API}/pipelines?source=schedule&per_page={w.HISTORY + 1}"
        responses[listing] = [pipeline(4, day="2026-12-01")] + responses[listing]
        responses[f"{API}/pipelines/4/jobs?per_page=100"] = [
            {"id": 41, "name": "frontend-daily-full-test", "status": "success"},
            {"id": 32, "name": "frontend-random-order-test", "status": "success"}]
        nextday = Fake(responses)
        nextday.day = dt.date(2026, 12, 1)
        self.assertEqual(w.run(nextday.deps(self.state)), 0)
        [up] = nextday.upserts()
        self.assertEqual(arg(up, "--stage"), "installed")
        self.assertEqual(len(nextday.notes()), 2)
        self.assertTrue(json.loads((self.state / "handled" / "3.json").read_text())["noted"])

    def test_a_manual_pipeline_reports_its_unfinished_frontend_job(self):
        responses = red_responses("manual")
        responses[f"{API}/pipelines/3/jobs?per_page=100"] = [
            {"id": 31, "name": "frontend-daily-full-test", "status": "manual"},
            {"id": 32, "name": "frontend-random-order-test", "status": "success"}]
        fake = Fake(responses)
        w.run(fake.deps(self.state))
        [up] = fake.upserts()
        self.assertIn("frontend-daily-full-test (manual)", arg(up, "--blocked-reason"))

    def test_a_cache_entry_of_another_version_or_with_bad_types_is_read_again(self):
        jobs = self.state / "jobs"
        jobs.mkdir(parents=True)
        (jobs / "31.json").write_text(json.dumps({"failures": [], "totals": "old"}))
        (jobs / "32.json").write_text(json.dumps(
            {"v": w.CACHE_VERSION, "totals": "", "failures": [{"test": ["x"], "reason": "", "kind": "crash"}]}))
        fake = Fake(red_responses())
        w.run(fake.deps(self.state), dry_run=True)
        self.assertIn(f"{API}/jobs/31/trace", fake.glab_calls)
        self.assertIn(f"{API}/jobs/32/trace", fake.glab_calls)

    def test_a_frontend_job_that_changes_state_later_is_judged_again(self):
        responses = red_responses()
        responses[f"{API}/pipelines/3/jobs?per_page=100"] = [
            {"id": 31, "name": "frontend-daily-full-test", "status": "manual"},
            {"id": 32, "name": "frontend-random-order-test", "status": "success"}]
        w.run(Fake(responses).deps(self.state))
        later = red_responses()
        later[f"{API}/pipelines/3/jobs?per_page=100"] = [
            {"id": 31, "name": "frontend-daily-full-test", "status": "success"},
            {"id": 32, "name": "frontend-random-order-test", "status": "success"}]
        fake = Fake(later)
        self.assertEqual(w.run(fake.deps(self.state)), 0)
        [up] = fake.upserts()
        self.assertEqual(arg(up, "--stage"), "installed")
        self.assertTrue(fake.notes()[0][2].startswith("Aktualisiert: Daily-Run 3"))
        same = Fake(later)
        w.run(same.deps(self.state))
        self.assertEqual(same.work_calls, [])

    def test_an_alert_that_landed_although_the_upsert_timed_out_is_still_undone(self):
        w.run(Fake(red_responses()).deps(self.state))
        outage = Fake({})
        outage.hour = 7
        outage.work_code = 1  # the ledger applied it, the CLI reported a timeout
        w.run(outage.deps(self.state))
        back = Fake(red_responses())
        back.hour = 9
        w.run(back.deps(self.state))
        self.assertEqual(len(back.upserts()), 1)

    def test_an_incomplete_note_listing_blocks_a_retry(self):
        fake = Fake(red_responses())
        codes = iter([0, 1])
        fake.work = lambda args: (fake.work_calls.append(args), next(codes), "", "")[1:]
        w.run(fake.deps(self.state))
        retry = Fake(red_responses())
        retry.work = lambda args: (retry.work_calls.append(args),
                                   0, json.dumps({"notes": [], "count": 5, "next_cursor": "abc"}), "")[1:]
        self.assertEqual(w.run(retry.deps(self.state)), 1)
        self.assertEqual(retry.notes(), [])

    def _jobs(self, *states):
        names = ["frontend-daily-full-test", "frontend-random-order-test"]
        return [{"id": 31 + i, "name": names[i], "status": st} for i, st in enumerate(states)]

    def test_a_stale_outcomes_unsent_note_never_holds_up_the_current_outcome(self):
        first = red_responses()
        first[f"{API}/pipelines/3/jobs?per_page=100"] = self._jobs("manual", "success")
        fake = Fake(first)
        codes = iter([0, 1])
        fake.work = lambda args: (fake.work_calls.append(args), next(codes), "", "")[1:]
        w.run(fake.deps(self.state))
        later = red_responses()
        later[f"{API}/pipelines/3/jobs?per_page=100"] = self._jobs("success", "success")
        again = Fake(later)
        # Even a notes listing that proves nothing does not block the update.
        again.work = lambda args: (again.work_calls.append(args), 0,
                                   json.dumps({"notes": []}) if args[0] == "notes" else "", "")[1:]
        self.assertEqual(w.run(again.deps(self.state)), 0)
        self.assertEqual([arg(u, "--stage") for u in again.upserts()], ["installed"])
        texts = [c[2] for c in again.notes()]
        self.assertEqual(len(texts), 1)
        self.assertTrue(texts[0].startswith("Aktualisiert:"))

    def test_a_cli_warning_makes_a_listing_incomplete(self):
        fake = Fake(red_responses())
        codes = iter([0, 1])
        fake.work = lambda args: (fake.work_calls.append(args), next(codes), "", "")[1:]
        w.run(fake.deps(self.state))
        retry = Fake(red_responses())
        retry.work = lambda args: (retry.work_calls.append(args), 0, json.dumps(
            {"notes": [], "count": 0, "truncated": False, "next_cursor": None}), "showing 0 of 7")[1:]
        self.assertEqual(w.run(retry.deps(self.state)), 1)
        self.assertEqual(retry.notes(), [])

    def test_successive_updates_get_distinct_notes(self):
        states = [("manual",), ("success",), ("failed",)]
        for st in states:
            r = red_responses()
            r[f"{API}/pipelines/3/jobs?per_page=100"] = self._jobs(*st, "success")
            w.run(Fake(r).deps(self.state))
        self.assertEqual(len(LEDGER_NOTES), 3)
        self.assertEqual(len(set(LEDGER_NOTES)), 3)
        self.assertTrue(LEDGER_NOTES[2].endswith("[emerge-daily-watch 3.3]"))

    def test_a_finished_pipeline_with_a_frontend_retry_running_waits(self):
        r = red_responses("success")
        r[f"{API}/pipelines/3/jobs?per_page=100"] = self._jobs("running", "success")
        fake = Fake(r)
        self.assertEqual(w.run(fake.deps(self.state)), 0)
        self.assertEqual(fake.work_calls, [])

    def test_a_listing_without_count_does_not_prove_a_note_missing(self):
        fake = Fake(red_responses())
        codes = iter([0, 1])
        fake.work = lambda args: (fake.work_calls.append(args), next(codes), "", "")[1:]
        w.run(fake.deps(self.state))
        retry = Fake(red_responses())
        retry.work = lambda args: (retry.work_calls.append(args), 0, json.dumps({"notes": []}), "")[1:]
        self.assertEqual(w.run(retry.deps(self.state)), 1)
        self.assertEqual(retry.notes(), [])

    def test_an_alert_is_undone_while_a_frontend_retry_still_runs(self):
        w.run(Fake(red_responses()).deps(self.state))
        outage = Fake({})
        outage.hour = 7
        w.run(outage.deps(self.state))
        r = red_responses()
        r[f"{API}/pipelines/3/jobs?per_page=100"] = self._jobs("running", "success")
        back = Fake(r)
        back.hour = 9
        self.assertEqual(w.run(back.deps(self.state)), 0)
        self.assertEqual(len(back.upserts()), 1)
        self.assertFalse((self.state / "alert-active").exists())

    def test_a_record_without_a_signature_is_judged_again(self):
        w.run(Fake(red_responses()).deps(self.state))
        rec_path = self.state / "handled" / "3.json"
        rec = json.loads(rec_path.read_text())
        del rec["fe_sig"]
        rec_path.write_text(json.dumps(rec))
        r = red_responses()
        r[f"{API}/pipelines/3/jobs?per_page=100"] = self._jobs("success", "success")
        fake = Fake(r)
        w.run(fake.deps(self.state))
        self.assertEqual(arg(fake.upserts()[0], "--stage"), "installed")
        same = Fake(r)
        w.run(same.deps(self.state))
        self.assertEqual(same.work_calls, [])

    def test_after_an_outage_a_changed_outcome_is_published_not_the_old_one(self):
        w.run(Fake(red_responses()).deps(self.state))
        outage = Fake({})
        outage.hour = 7
        w.run(outage.deps(self.state))
        r = red_responses()
        r[f"{API}/pipelines/3/jobs?per_page=100"] = self._jobs("success", "success")
        back = Fake(r)
        back.hour = 9
        self.assertEqual(w.run(back.deps(self.state)), 0)
        self.assertEqual([arg(u, "--stage") for u in back.upserts()], ["installed"])
        self.assertFalse((self.state / "alert-active").exists())

    def test_a_stale_outcome_that_never_reached_the_item_is_dropped(self):
        fake = Fake(red_responses())
        fake.work_code = 1  # the first upsert is rejected
        w.run(fake.deps(self.state))
        r = red_responses()
        r[f"{API}/pipelines/3/jobs?per_page=100"] = self._jobs("success", "success")
        later = Fake(r)
        self.assertEqual(w.run(later.deps(self.state)), 0)
        self.assertEqual([arg(u, "--stage") for u in later.upserts()], ["installed"])
        self.assertEqual(len(later.notes()), 1)

    def test_a_match_on_a_truncated_listing_proves_delivery(self):
        fake = Fake(red_responses())
        codes = iter([0, 1])
        fake.work = lambda args: (fake.work_calls.append(args), next(codes), "", "")[1:]
        w.run(fake.deps(self.state))
        line = json.loads((self.state / "handled" / "3.json").read_text())["line"]
        retry = Fake(red_responses())
        retry.work = lambda args: (retry.work_calls.append(args), 0, json.dumps(
            {"notes": [{"text": line}], "truncated": True, "next_cursor": "x"}), "")[1:]
        self.assertEqual(w.run(retry.deps(self.state)), 0)
        self.assertEqual(retry.notes(), [])

    def test_a_listing_with_a_boolean_count_or_no_cursor_key_proves_nothing(self):
        fake = Fake(red_responses())
        codes = iter([0, 1])
        fake.work = lambda args: (fake.work_calls.append(args), next(codes), "", "")[1:]
        w.run(fake.deps(self.state))
        for listing in ({"notes": [], "count": False, "truncated": False, "next_cursor": None},
                        {"notes": [], "count": 0, "truncated": False}):
            retry = Fake(red_responses())
            retry.work = lambda args, l=listing, r=retry: (r.work_calls.append(args), 0, json.dumps(l), "")[1:]
            self.assertEqual(w.run(retry.deps(self.state)), 1)
            self.assertEqual(retry.notes(), [])

class ParseEdges(unittest.TestCase):
    def test_a_dash_inside_parameters_stays_in_the_node_id(self):
        failures, _ = w.parse_trace(
            "FAILED tests/ui/t.py::test_label[a - b] - AssertionError: x\n"
            "FAILED tests/ui/t.py::test_label[a - c]\n")
        self.assertEqual([f.test for f in failures],
                         ["tests/ui/t.py::test_label[a - b]", "tests/ui/t.py::test_label[a - c]"])
        self.assertEqual(failures[0].reason, "AssertionError: x")

    def test_nested_brackets_and_a_file_name_with_spaces(self):
        failures, _ = w.parse_trace(
            "FAILED tests/test_widget.py::test_lookup[value[0]] - KeyError: 0\n"
            "FAILED tests/my tests/test_x.py::test_y - AssertionError\n")
        self.assertEqual([(f.test, f.reason) for f in failures], [
            ("tests/test_widget.py::test_lookup[value[0]]", "KeyError: 0"),
            ("tests/my tests/test_x.py::test_y", "AssertionError")])

    def test_node_ids_with_spaces(self):
        failures, _ = w.parse_trace("FAILED tests/ui/t.py::test_label[hello world] - AssertionError: x\n")
        self.assertEqual(failures[0].test, "tests/ui/t.py::test_label[hello world]")
        failures, _ = w.parse_trace("FAILED tests/ui/t.py::test_label[a b]\n")
        self.assertEqual(failures[0].test, "tests/ui/t.py::test_label[a b]")

    def test_an_error_only_totals_line(self):
        _, totals = w.parse_trace("ERROR tests/ui/t.py - ImportError\n1 error in 0.16s\n")
        self.assertEqual(totals, "1 error in 0.16s")


if __name__ == "__main__":
    unittest.main()
