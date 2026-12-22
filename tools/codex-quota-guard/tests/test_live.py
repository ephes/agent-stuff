"""The live reading (``codex app-server``) and its fallback to the session records.

A fake ``codex`` stands in for the CLI; no test starts a real one (the fakes are
named through CODEX_QUOTA_CODEX_BIN and PATH is empty).
"""
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import codex_quota_guard as guard

NOW = datetime(2026, 11, 1, 12, 0, tzinfo=timezone.utc)
FUTURE = int((NOW + timedelta(days=3)).timestamp())
GUARD_BIN = Path(__file__).resolve().parent.parent / "bin" / "codex-quota-guard"


def limits(used, resets=FUTURE, minutes=10080, key="primary"):
    window = {"usedPercent": used, "windowDurationMins": minutes, "resetsAt": resets}
    return {"result": {"accountId": "acct-secret", "rateLimits": {
        key: window, "planType": "pro", "credits": {"hasCredits": True, "balance": "123.4"}}}}


def session_event(used, stamp="2026-11-01T11:45:00Z"):
    return {"timestamp": stamp, "type": "event_msg", "payload": {"rate_limits": {
        "primary": {"used_percent": used, "window_minutes": 10080, "resets_at": FUTURE}}}}


def stopped(pid, wait=5.0):
    """Gone or a zombie (killed, not yet reaped by init) within ``wait`` seconds."""
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        state = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True, check=False).stdout
        if state.strip().startswith("Z"):
            return True
        time.sleep(0.05)
    return False


class LiveTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.home = self.tmp / "codex-home"
        (self.home / "sessions").mkdir(parents=True)
        self.seen = self.tmp / "seen.json"

    def fake(self, reply=None, *, sleep=0, launcher=False, mode="reply"):
        """A ``codex`` that answers ``account/rateLimits/read`` with ``reply``. ``mode``:
        ``reply``; ``exit`` (ends without a reply); ``silent`` (never answers, sleeps a minute).
        ``launcher``: like the npm ``codex``, a wrapper whose child shares its pipes."""
        script = self.tmp / ("codex-inner" if launcher else "codex")
        script.write_text(f"""#!{sys.executable}
import json, os, sys, time
with open({str(self.seen)!r} + ".tmp", "w") as handle:
    json.dump({{"argv": sys.argv[1:], "codex_home": os.environ.get("CODEX_HOME"), "pid": os.getpid(),
               "env": sorted(os.environ)}}, handle)
os.replace({str(self.seen)!r} + ".tmp", {str(self.seen)!r})  # whole or absent for the readers
reply = json.loads({json.dumps(json.dumps(reply))})
for line in sys.stdin:
    message = json.loads(line)
    if message.get("id") == 1:
        print(json.dumps({{"id": 1, "result": {{}}}}), flush=True)
        print("not json", flush=True)
        print(json.dumps({{"method": "remoteControl/status/changed", "params": {{}}}}), flush=True)
    elif message.get("id") == 2:
        if {mode!r} == "exit":
            sys.exit(0)
        if {mode!r} == "silent":
            time.sleep(60)  # holds on past a closed stdin: only a kill ends it early
        time.sleep({sleep})
        print(json.dumps({{"id": 2, **reply}}), flush=True)
""")
        script.chmod(0o755)
        if launcher:
            wrapper = self.tmp / "codex"
            wrapper.write_text(f'#!/bin/sh\n"{script}" "$@"\n')
            wrapper.chmod(0o755)
            return wrapper
        return script

    def env(self, binary, **extra):
        return {"PATH": "", guard.BIN_ENV: str(binary), **extra}

    def write_sessions(self, used, **kw):
        path = self.home / "sessions" / "rollout-a.jsonl"
        path.write_text(json.dumps(session_event(used, **kw)) + "\n")

    def check(self, env):
        return guard.check(home=self.home, now=NOW, env=env)

    def test_full_live_window_blocks_although_old_sessions_say_40(self):
        self.write_sessions(40)
        status = self.check(self.env(self.fake(limits(100))))
        self.assertTrue(status.blocked)
        self.assertEqual(status.source, guard.SOURCE_LIVE)
        self.assertIsNone(status.live_error)
        self.assertEqual(status.observed_at, NOW)
        self.assertIn("weekly limit is at 100%", status.message)
        self.assertIn("via codex app-server", status.message)
        self.assertNotIn("123.4", status.message)
        self.assertNotIn("acct", status.message)
        seen = json.loads(self.seen.read_text())
        self.assertEqual(seen["argv"], ["app-server"])
        self.assertEqual(seen["codex_home"], str(self.home))

    def test_only_allowlisted_variables_reach_codex(self):
        env = self.env(self.fake(limits(10)), HOME=str(self.tmp), NODE_OPTIONS="--require /x.js",
                       OPENAI_BASE_URL="http://example.invalid", CODEX_HOME="/elsewhere", LANG="C")
        self.check(env)
        seen = json.loads(self.seen.read_text())
        self.assertEqual(seen["codex_home"], str(self.home))
        self.assertIn("HOME", seen["env"])
        self.assertIn("LANG", seen["env"])
        for name in ("NODE_OPTIONS", "OPENAI_BASE_URL", guard.BIN_ENV):
            self.assertNotIn(name, seen["env"])

    def test_bare_binary_name_is_looked_up_on_path(self):
        binary = self.fake(limits(100))
        status = self.check({"PATH": str(self.tmp), guard.BIN_ENV: binary.name})
        self.assertEqual(status.source, guard.SOURCE_LIVE)

    def test_expiry_is_judged_when_the_reply_is_in_hand(self):
        # The window is full but resets while the probe waits for its (slow) reply.
        status = guard.check(home=self.home, env=self.env(self.fake(limits(100, resets=int(time.time()) + 2), sleep=3)))
        self.assertEqual(status.source, guard.SOURCE_LIVE)
        self.assertFalse(status.blocked, status.message)

    def test_unrepresentable_unstarted_window_falls_back(self):
        self.write_sessions(100)
        reply = limits(0, resets=None, minutes=10 ** 400)
        status = self.check(self.env(self.fake(reply)))
        self.assertTrue(status.blocked)
        self.assertEqual(status.source, guard.SOURCE_SESSIONS)
        self.assertIn("no usable rate-limit windows", status.live_error)

    def test_terminated_guard_stops_the_codex_group(self):
        env = {"CODEX_HOME": str(self.home), "HOME": str(self.tmp),
               **self.env(self.fake(mode="silent", launcher=True))}
        proc = subprocess.Popen([sys.executable, str(GUARD_BIN)], env=env,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        deadline = time.monotonic() + 8
        while not self.seen.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertTrue(self.seen.exists(), "fake codex never started")
        time.sleep(0.2)
        proc.terminate()
        self.assertEqual(proc.wait(timeout=10), -15)
        self.assertTrue(stopped(json.loads(self.seen.read_text())["pid"]), "codex survived the guard")

    def test_relative_path_that_looks_like_an_option(self):
        directory = self.tmp / "-rel"
        directory.mkdir()
        binary = self.fake(limits(100))
        binary.rename(directory / "codex")
        cwd = os.getcwd()
        os.chdir(self.tmp)
        self.addCleanup(os.chdir, cwd)
        status = self.check({"PATH": "", guard.BIN_ENV: "-rel/codex"})
        self.assertEqual(status.source, guard.SOURCE_LIVE, status.live_error)
        self.assertTrue(status.blocked)

    def test_relative_path_through_a_symlinked_directory_is_not_normalized(self):
        # `linked/../codex` names <target's parent>/codex, not ./codex.
        (self.tmp / "real" / "sub").mkdir(parents=True)
        (self.tmp / "linked").symlink_to(self.tmp / "real" / "sub")
        self.fake(limits(100)).rename(self.tmp / "real" / "codex")
        decoy = self.tmp / "codex"
        decoy.write_text("#!/bin/sh\nexit 0\n")
        decoy.chmod(0o755)
        cwd = os.getcwd()
        os.chdir(self.tmp)
        self.addCleanup(os.chdir, cwd)
        status = self.check({"PATH": "", guard.BIN_ENV: "linked/../codex"})
        self.assertEqual(status.source, guard.SOURCE_LIVE, status.live_error)
        self.assertTrue(status.blocked)

    def test_signal_right_after_the_start_still_stops_the_group(self):
        # SIGTERM arrives the moment Popen returns, before the probe waits for anything.
        binary = self.fake(mode="silent", launcher=True)
        script = self.tmp / "terminate_after_start.py"
        script.write_text(f"""
import os, signal, subprocess, sys
sys.path.insert(0, {str(GUARD_BIN.parent.parent)!r})
import codex_quota_guard as guard
real = subprocess.Popen
def popen(*args, **kwargs):
    proc = real(*args, **kwargs)
    os.kill(os.getpid(), signal.SIGTERM)
    return proc
subprocess.Popen = popen
guard.check(home=__import__("pathlib").Path({str(self.home)!r}),
            env={{"PATH": "", guard.BIN_ENV: {str(binary)!r}}})
print("survived")
""")
        started = time.monotonic()
        proc = subprocess.run([sys.executable, "-I", str(script)], capture_output=True, text=True,
                              timeout=30, check=False)
        self.assertEqual(proc.returncode, -15, proc.stdout + proc.stderr)
        self.assertLess(time.monotonic() - started, guard.LIVE_TIMEOUT_S / 2, "waited for the deadline")
        if self.seen.exists():  # the shell may die before the fake records itself
            self.assertTrue(stopped(json.loads(self.seen.read_text())["pid"]), "codex survived the guard")
        time.sleep(1.5)  # a surviving group would start the fake by now
        if self.seen.exists():
            self.assertTrue(stopped(json.loads(self.seen.read_text())["pid"]), "codex survived the guard")

    def test_open_live_window_allows_although_old_sessions_say_100(self):
        self.write_sessions(100)
        status = self.check(self.env(self.fake(limits(40))))
        self.assertFalse(status.blocked)
        self.assertIn("weekly 40%", status.message)
        self.assertIn("via codex app-server", status.message)

    def test_secondary_window_and_unstarted_window(self):
        reply = limits(100, minutes=300, key="secondary")
        reply["result"]["rateLimits"]["primary"] = {"usedPercent": 0, "windowDurationMins": 10080, "resetsAt": None}
        status = self.check(self.env(self.fake(reply)))
        self.assertTrue(status.blocked)
        self.assertIn("5-hour", status.message)
        weekly = next(w for w in status.windows if w.label == "weekly")
        self.assertEqual(weekly.resets_at, NOW + timedelta(days=7))

    def test_refusal_falls_back_to_the_sessions_with_the_reason(self):
        self.write_sessions(100)
        status = self.check(self.env(self.fake({"error": {"code": -1, "message": "not logged in"}})))
        self.assertTrue(status.blocked)
        self.assertEqual(status.source, guard.SOURCE_SESSIONS)
        self.assertIn("refused the rate-limit read: not logged in", status.live_error)
        self.assertIn("via session records (live reading failed: codex app-server refused", status.message)
        self.assertRegex(status.message, r"^Codex weekly limit is at 100% until .* UTC \(reading from .* UTC\) ")

    def test_unusable_reply_falls_back(self):
        self.write_sessions(40)
        status = self.check(self.env(self.fake({"result": {"rateLimits": {"primary": {"usedPercent": "x"}}}})))
        self.assertFalse(status.blocked)
        self.assertEqual(status.source, guard.SOURCE_SESSIONS)
        self.assertIn("no usable rate-limit windows", status.live_error)

    def test_exit_without_reply_falls_back(self):
        self.write_sessions(100)
        status = self.check(self.env(self.fake(mode="exit")))
        self.assertTrue(status.blocked)
        self.assertIn("ended without a rate-limit reply", status.live_error)

    def test_silence_until_the_deadline_falls_back_and_stops_the_group(self):
        self.write_sessions(100)
        binary = self.fake(mode="silent", launcher=True)
        started = time.monotonic()
        with mock.patch.object(guard, "LIVE_TIMEOUT_S", 1.0):
            status = self.check(self.env(binary))
        self.assertLess(time.monotonic() - started, 8)
        self.assertTrue(status.blocked)
        self.assertEqual(status.source, guard.SOURCE_SESSIONS)
        self.assertIn("no rate-limit reply within 1s", status.live_error)
        self.assertTrue(stopped(json.loads(self.seen.read_text())["pid"]), "orphaned codex child")

    def test_slow_reply_past_the_deadline_stops_the_child_behind_a_launcher(self):
        binary = self.fake(limits(10), sleep=60, launcher=True)
        with self.assertRaisesRegex(guard.LiveError, "within 0.5s"):
            guard.live_reading(self.home, self.env(binary), NOW, timeout=0.5)
        self.assertTrue(stopped(json.loads(self.seen.read_text())["pid"]))

    def test_child_is_stopped_after_the_reply(self):
        # The fake keeps reading stdin after its answer; only the guard's kill ends it.
        guard.live_reading(self.home, self.env(self.fake(limits(10), launcher=True)), NOW)
        self.assertTrue(stopped(json.loads(self.seen.read_text())["pid"]))

    def test_start_failures_fall_back(self):
        self.write_sessions(100)
        missing = self.tmp / "missing-codex"
        status = self.check(self.env(missing))
        self.assertTrue(status.blocked)
        self.assertIn("did not start", status.live_error)
        not_executable = self.tmp / "plain-file"
        not_executable.write_text("x")
        self.assertIn("did not start", self.check(self.env(not_executable)).live_error)
        status = self.check({"PATH": str(self.tmp / "empty")})
        self.assertIn("codex CLI not found", status.live_error)

    def test_failed_live_reading_with_an_old_record_blocks(self):
        # Another host may have used the rest since: 40 % an hour ago proves nothing.
        self.write_sessions(40, stamp="2026-11-01T11:00:00Z")
        status = self.check({"PATH": ""})
        self.assertTrue(status.blocked)
        self.assertRegex(status.message, r"^Codex limits unknown: the newest reading is from 2026-11-01 11:00 UTC,"
                                         r" not from the last 30 minutes \(live reading failed: codex CLI not found")
        self.assertNotIn("OK", status.message)
        self.assertEqual((status.source, status.windows[0].used_percent), (guard.SOURCE_SESSIONS, 40))
        status = self.check({"PATH": "", guard.ALLOW_ENV: "1"})
        self.assertFalse(status.blocked)
        self.assertIn("Allowed by", status.message)

    def test_failed_live_reading_with_a_fresh_record_does_not_hold_up_work(self):
        for stamp, blocked in (("2026-11-01T11:30:00Z", False), ("2026-11-01T11:29:59Z", True),
                               ("2026-11-01T14:00:00Z", True)):  # a record from the future proves nothing
            self.write_sessions(40, stamp=stamp)
            self.assertEqual(self.check({"PATH": ""}).blocked, blocked, stamp)

    def test_fresh_record_with_a_full_window_without_reset_time_blocks(self):
        event = session_event(150)
        limits_ = event["payload"]["rate_limits"]
        limits_["secondary"] = {"used_percent": 5, "window_minutes": 300, "resets_at": FUTURE}
        del limits_["primary"]["resets_at"]
        (self.home / "sessions" / "rollout-a.jsonl").write_text(json.dumps(event) + "\n")
        status = self.check({"PATH": ""})
        self.assertTrue(status.blocked)
        self.assertIn("weekly limit is at 150% until 2026-11-08 11:45 UTC", status.message)

    def test_failed_live_reading_with_records_but_no_usable_one_blocks(self):
        (self.home / "sessions" / "rollout-a.jsonl").write_text("{}\n")
        status = self.check({"PATH": ""})
        self.assertTrue(status.blocked)
        self.assertIn("Codex limits unknown: no usable reading", status.message)

    def test_live_window_above_100_percent_blocks(self):
        reply = limits(130)
        reply["result"]["rateLimits"]["secondary"] = {"usedPercent": 5, "windowDurationMins": 300, "resetsAt": FUTURE}
        for resets in (FUTURE, None):  # also without a reset time the window is not dropped
            reply["result"]["rateLimits"]["primary"]["resetsAt"] = resets
            status = self.check(self.env(self.fake(reply)))
            self.assertTrue(status.blocked)
            self.assertIn("weekly limit is at 130%", status.message)

    def test_no_live_and_no_sessions_says_not_checked_with_the_reason(self):
        status = self.check({"PATH": ""})
        self.assertFalse(status.blocked)
        self.assertIsNone(status.source)
        self.assertIn("codex CLI not found", status.message)
        self.assertIn("not checked", status.message)

    def test_live_off_does_not_start_codex(self):
        self.write_sessions(100)
        status = self.check(self.env(self.fake(limits(10)), **{guard.LIVE_ENV: "0"}))
        self.assertTrue(status.blocked)
        self.assertEqual(status.source, guard.SOURCE_SESSIONS)
        self.assertIsNone(status.live_error)
        self.assertNotIn("live reading failed", status.message)
        self.assertFalse(self.seen.exists())

    def test_override_still_applies_to_a_live_block(self):
        status = self.check(self.env(self.fake(limits(100)), **{guard.ALLOW_ENV: "1"}))
        self.assertFalse(status.blocked)
        self.assertIn("Allowed by", status.message)

    def test_cli_json_names_the_source(self):
        self.write_sessions(40)
        env = {"CODEX_HOME": str(self.home), **self.env(self.fake(limits(100, resets=int(time.time()) + 3600)))}
        with mock.patch.dict(os.environ, env, clear=True):
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(guard.main(["--json"]), guard.EXIT_BLOCKED)
            data = json.loads(out.getvalue())
            self.assertEqual((data["blocked"], data["source"], data["live_error"]), (True, "codex app-server", None))
            self.assertEqual(data["windows"][0]["used_percent"], 100)
        with mock.patch.dict(os.environ, {**env, guard.LIVE_ENV: "0"}, clear=True):
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(guard.main(["--json"]), guard.EXIT_OK)
            self.assertEqual(json.loads(out.getvalue())["source"], "session records")

    def test_installed_entry_point_exits_3_on_a_full_live_reading(self):
        self.write_sessions(40)
        env = {"CODEX_HOME": str(self.home), "HOME": str(self.tmp),
               **self.env(self.fake(limits(100, resets=int(time.time()) + 3600)))}
        proc = subprocess.run([sys.executable, str(GUARD_BIN), "--quiet"], env=env, check=False,
                              capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, guard.EXIT_BLOCKED, proc.stderr)
        self.assertIn("via codex app-server; a Codex run now would spend paid credits", proc.stderr)
        self.assertEqual(proc.stdout, "")


if __name__ == "__main__":
    unittest.main()
