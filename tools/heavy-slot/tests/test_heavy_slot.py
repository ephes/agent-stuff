import contextlib
import datetime
import errno
import fcntl
import io
import json
import os
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

TOOL = Path(__file__).resolve().parents[1]
BIN = TOOL / "bin" / "heavy-slot"
FAST = TOOL / "tests" / "fast_heavy_slot.py"  # the same program with short intervals
sys.path.insert(0, str(TOOL))

import heavy_slot as hs  # noqa: E402


class Fixture(unittest.TestCase):
    program = FAST  # BIN in the tests that depend on the real intervals

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="heavy-slot-test-"))
        self.dir = self.tmp / "slots"
        # The suite may itself run inside a slot: drop what that admission told it.
        self.env = {k: v for k, v in os.environ.items()
                    if not k.startswith("HEAVY_SLOT") and k not in hs.WIDTH_ENV}
        self.env.update(HEAVY_SLOT_DIR=str(self.dir), HEAVY_SLOTS="1",
                        HEAVY_SLOT_CONFIG=str(self.tmp / "no-config"), HEAVY_SLOT_MAX_LOAD="0")
        self.procs = []

    def tearDown(self):
        for p in self.procs:
            if p.poll() is None:
                p.kill()
            p.communicate()
        # A log writer is detached, so nothing here can wait for it, and it may still be creating its
        # file in the pool: remove until nothing is left.
        for _ in range(100):
            shutil.rmtree(self.tmp, ignore_errors=True)
            if not self.tmp.exists():
                break
            time.sleep(0.05)

    def start(self, *args, new_group=False, **env):
        p = subprocess.Popen([sys.executable, str(self.program), *args], env=dict(self.env, **env),
                             stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                             process_group=0 if new_group else None)
        self.procs.append(p)
        return p

    def finish(self, p, timeout=30):
        out, err = p.communicate(timeout=timeout)
        return p.returncode, out, err

    def status_of(self, p, timeout=30):
        """``--status`` output without its first (load) line."""
        rc, out, err = self.finish(p, timeout)
        first, _, rest = out.partition("\n")
        self.assertTrue(first.startswith("load\t"), out)
        return rc, rest, err

    def hold(self, name="slot-0.lock"):
        """Hold a slot from the test process itself (released by closing the fd)."""
        self.dir.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.dir / name, os.O_RDWR | os.O_CREAT, 0o644)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        os.write(fd, b"pid 1 since 00:00:00: test holder\n")
        self.addCleanup(os.close, fd)
        return fd

    def hold_releasable(self, name="slot-0.lock"):
        """Hold a slot; the returned callable releases it early (cleanup releases it otherwise)."""
        self.dir.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.dir / name, os.O_RDWR | os.O_CREAT, 0o644)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        state = {"open": True}

        def release():
            if state.pop("open", False):
                os.close(fd)
        self.addCleanup(release)
        return release

    @staticmethod
    def kill_quietly(pid):
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass

    def waiting(self, p):
        """True once heavy-slot announced that it waits (it writes nothing else to stderr before)."""
        import select
        ready, _, _ = select.select([p.stderr], [], [], 0)
        if ready:
            self.seen_stderr = getattr(self, "seen_stderr", "") + p.stderr.readline()
        return "waiting" in getattr(self, "seen_stderr", "")

    def wait_for(self, predicate, timeout=10.0):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if predicate():
                return True
            time.sleep(0.05)
        return False

    def assert_freed(self, *names):
        """The process beside a command lets go of its slot a moment after the command has ended."""
        for name in names or ("slot-0.lock",):
            self.assertTrue(self.wait_for(lambda: not hs.is_held(self.dir / name)), f"{name} is still held")

    def until_released(self, before=""):
        """A shell command that runs ``before``, says so and ends only when the test lets it. Returns the
        command, a function that waits until it has come that far and one that lets it end: however slow
        the host, it neither ends too early nor is it asked too soon. It also ends with the test's folder."""
        ready, go = self.tmp / "ready", self.tmp / "go"
        script = (f"{before}: > {shlex.quote(str(ready))}; "
                  f"while [ -e {shlex.quote(str(self.tmp))} ] && [ ! -e {shlex.quote(str(go))} ]; do sleep 0.05; done")
        return script, lambda: self.assertTrue(self.wait_for(ready.exists), "the command did not start"), go.touch


class CapTest(Fixture):
    def test_one_slot_serializes_two_runs(self):
        log = self.tmp / "log"
        script = f'echo "start $$" >> {shlex.quote(str(log))}; sleep 0.6; echo "end $$" >> {shlex.quote(str(log))}'
        a = self.start("--", "sh", "-c", script)
        b = self.start("--", "sh", "-c", script)
        self.assertEqual(self.finish(a)[0], 0)
        self.assertEqual(self.finish(b)[0], 0)
        kinds = [line.split()[0] for line in log.read_text().splitlines()]
        self.assertEqual(kinds, ["start", "end", "start", "end"])

    def test_two_slots_run_two_at_once(self):
        marker = self.tmp / "running"
        script, _, let_end = self.until_released(f"echo x >> {shlex.quote(str(marker))}; ")
        a = self.start("--", "sh", "-c", script, HEAVY_SLOTS="2")
        b = self.start("--", "sh", "-c", script, HEAVY_SLOTS="2")
        self.assertTrue(self.wait_for(lambda: marker.exists() and len(marker.read_text().split()) == 2))
        let_end()
        self.finish(a)
        self.finish(b)

    def test_waits_while_busy_and_runs_once_free(self):
        fd = self.hold()
        p = self.start("--", "echo", "ran")
        self.assertTrue(self.wait_for(lambda: self.waiting(p)))
        time.sleep(0.5)  # and goes on waiting
        self.assertIsNone(p.poll())
        fcntl.flock(fd, fcntl.LOCK_UN)
        rc, out, err = self.finish(p)
        self.assertEqual((rc, out), (0, "ran\n"))
        self.assertIn("no free slot, waiting (holders: pid 1 since 00:00:00: test holder)", self.seen_stderr)
        self.assertIn("got slot-0.lock", err)

    def test_gives_up_after_max_wait(self):
        self.hold()
        rc, out, err = self.finish(self.start("--max-wait", "0.3", "--", "echo", "ran"))
        self.assertEqual(rc, hs.EX_TEMPFAIL)
        self.assertEqual(out, "")
        self.assertIn("no free slot", err)

    def test_short_wait_sleeps_to_deadline_and_releases_a_late_slot(self):
        budget = 0.015625
        for release_late in (False, True):
            with self.subTest(release_late=release_late):
                fd = self.hold()
                elapsed = 0.0
                sleeps = []

                def sleep(seconds):
                    nonlocal elapsed
                    sleeps.append(seconds)
                    self.assertGreater(seconds, 0)
                    elapsed += seconds
                    if release_late and elapsed >= budget:
                        elapsed += 0.001  # the waiter resumes after the deadline
                        fcntl.flock(fd, fcntl.LOCK_UN)

                with (
                    mock.patch.dict(os.environ, self.env, clear=True),
                    mock.patch.object(hs.time, "monotonic", side_effect=lambda: elapsed),
                    mock.patch.object(hs.time, "sleep", side_effect=sleep),
                    mock.patch.object(hs, "try_acquire", wraps=hs.try_acquire) as probe,
                    mock.patch.object(hs, "warn"),
                    mock.patch.object(hs, "become") as become,
                ):
                    try:
                        rc = hs.main(["--max-wait", str(budget), "--", "true"])
                        self.assertEqual(rc, hs.EX_TEMPFAIL)
                        self.assertEqual(sleeps, [budget / 4] * 4)
                        self.assertEqual(probe.call_count, 5)
                        become.assert_not_called()
                        if release_late:
                            self.assertFalse(hs.is_held(self.dir / "slot-0.lock"))
                    finally:
                        fcntl.flock(fd, fcntl.LOCK_UN)

    def test_zero_max_wait_waits_until_a_slot_is_free(self):
        self.program = BIN  # one wait with the real interval
        fd = self.hold()
        marker = self.tmp / "ran"
        p = self.start("--", "touch", str(marker), HEAVY_SLOT_MAX_WAIT="0")
        self.assertTrue(self.wait_for(lambda: self.waiting(p)))
        self.assertIsNone(p.poll())
        self.assertFalse(marker.exists())
        fcntl.flock(fd, fcntl.LOCK_UN)
        self.assertEqual(self.finish(p)[0], 0)
        self.assertTrue(marker.exists())

    def test_release_after_max_wait_is_too_late(self):
        fd = self.hold()
        p = self.start("--max-wait", "0.3", "--", "echo", "ran")
        self.assertTrue(self.wait_for(lambda: p.poll() is not None or self.waiting(p)))
        if p.poll() is None:  # asleep past its deadline, it finds a free slot when it wakes up
            p.send_signal(signal.SIGSTOP)
        time.sleep(0.4)
        fcntl.flock(fd, fcntl.LOCK_UN)
        if p.poll() is None:
            p.send_signal(signal.SIGCONT)
        rc, out, _ = self.finish(p)
        self.assertEqual((rc, out), (hs.EX_TEMPFAIL, ""))

    def test_short_max_wait_still_retries(self):
        fd = self.hold()
        p = self.start("--max-wait", "4", "--", "echo", "ran", HEAVY_SLOT_TEST_POLL="60")
        self.assertTrue(self.wait_for(lambda: p.poll() is not None or self.waiting(p)))
        fcntl.flock(fd, fcntl.LOCK_UN)
        rc, out, _ = self.finish(p)
        self.assertEqual((rc, out), (0, "ran\n"))

    def test_command_reusing_fd_3_keeps_the_slot(self):
        script, started, let_end = self.until_released("exec 3>&1; exec 4>&1; exec 5>&1; ")
        first = self.start("--", "sh", "-c", script)
        started()  # the shell has replaced its low descriptors
        rc, _, _ = self.finish(self.start("--max-wait", "0.3", "--", "true"))
        self.assertEqual(rc, hs.EX_TEMPFAIL)
        let_end()
        self.assertEqual(self.finish(first)[0], 0)

    def test_nested_call_does_not_wait_for_itself(self):
        inner = f"{sys.executable} {BIN} --max-wait 0.3 -- echo inner"
        rc, out, err = self.finish(self.start("--", "sh", "-c", inner))
        self.assertEqual((rc, out), (0, "inner\n"), err)

    def test_nested_call_keeps_close_on_exec_lock_across_exec(self):
        marker = self.tmp / "started"
        launch = """
import os
import sys

sys.path.insert(0, sys.argv[1])
import heavy_slot

fd = int(os.environ["HEAVY_SLOT_HELD_FD"])
os.set_inheritable(fd, False)
raise SystemExit(heavy_slot.main(sys.argv[2:]))
"""
        replacement = "import pathlib, sys, time; pathlib.Path(sys.argv[1]).touch(); time.sleep(30)"
        nested = self.start(
            "--", sys.executable, "-c", launch, str(TOOL),
            "--max-wait", "0.3", "--", sys.executable, "-c", replacement, str(marker),
        )
        self.assertTrue(self.wait_for(lambda: marker.exists() or nested.poll() is not None))
        self.assertTrue(marker.exists())
        rc, _, err = self.finish(self.start("--max-wait", "0.3", "--", "true"))
        self.assertEqual(rc, hs.EX_TEMPFAIL, err)

    def test_nested_call_reports_failure_to_preserve_lock(self):
        fd = self.hold()
        env = dict(self.env, HEAVY_SLOT_HELD="slot-0.lock",
                   HEAVY_SLOT_HELD_DIR=str(self.dir.resolve()), HEAVY_SLOT_HELD_FD=str(fd))
        with (
            mock.patch.dict(os.environ, env, clear=True),
            mock.patch.object(hs.os, "set_inheritable", side_effect=OSError("cannot change flags")),
            mock.patch.object(hs.os, "execvp") as execvp,
            mock.patch.object(hs, "warn") as warn,
        ):
            rc = hs.main(["--", "true"])

        self.assertEqual(rc, hs.EX_NOEXEC)
        execvp.assert_not_called()
        warn.assert_called_once_with("heavy-slot: cannot run true: cannot preserve slot lock: cannot change flags")

    def test_nested_call_acquires_a_slot_in_another_pool(self):
        other = self.tmp / "other"
        rc, out, err = self.finish(self.start(
            "--", sys.executable, str(BIN), "--dir", str(other), "--max-wait", "0.3",
            "--", sys.executable, str(BIN), "--dir", str(other), "--status",
        ))
        self.assertEqual(rc, 0, err)
        self.assertIn("slot-0.lock\theld\t", out)

    def test_nested_call_recognizes_a_symlink_alias_of_the_pool(self):
        alias = self.tmp / "alias"
        self.dir.mkdir()
        alias.symlink_to(self.dir, target_is_directory=True)
        rc, out, err = self.finish(self.start(
            "--", sys.executable, str(BIN), "--dir", str(alias), "--max-wait", "0.3", "--", "echo", "inner",
        ))
        self.assertEqual((rc, out), (0, "inner\n"), err)

    def test_nested_call_waits_when_a_launcher_drops_or_replaces_the_lock(self):
        launch = """
import os
import subprocess
import sys

replacement, *command = sys.argv[1:]
pass_fds = ()
if replacement:
    fd = int(os.environ.get("HEAVY_SLOT_HELD_FD", "200"))
    original = os.dup(fd)  # the launcher still holds the outer lock while it waits
    other = os.open(replacement, os.O_RDWR)
    os.dup2(other, fd)
    pass_fds = (fd,)
raise SystemExit(subprocess.call(command, pass_fds=pass_fds))
"""
        for replacement in ("", os.devnull, str(self.dir / "slot-0.lock")):
            with self.subTest(replacement=replacement):
                rc, out, err = self.finish(self.start(
                    "--", sys.executable, "-c", launch, replacement,
                    sys.executable, str(BIN), "--max-wait", "0.3", "--", "echo", "inner",
                ))
                self.assertEqual((rc, out), (hs.EX_TEMPFAIL, ""), err)

    def test_nested_call_acquires_a_slot_after_unguarded_parent(self):
        blocker = self.tmp / "file"
        blocker.touch()
        rc, out, err = self.finish(self.start(
            "--dir", str(blocker / "slots"), "--", "sh", "-c",
            'echo "$HEAVY_SLOT_HELD"; exec "$@"', "sh",
            sys.executable, str(BIN), "--", "sh", "-c", 'echo "$HEAVY_SLOT_HELD"',
        ))
        self.assertEqual((rc, out), (0, "none\nslot-0.lock\n"), err)
        self.assertTrue((self.dir / "slot-0.lock").is_file())
        self.assertEqual(err.count("running WITHOUT a slot"), 1)

    def test_killed_holder_frees_its_slot(self):
        holder = self.start("--", "sleep", "30")
        self.assertTrue(self.wait_for(lambda: hs.is_held(self.dir / "slot-0.lock")))
        holder.kill()  # heavy-slot became the command: this kills the command itself
        holder.communicate()
        rc, out, _ = self.finish(self.start("--max-wait", "5", "--", "echo", "after"))
        self.assertEqual((rc, out), (0, "after\n"))

    def test_background_child_keeps_the_slot_until_it_ends(self):
        # the shell exits at once; the child it started inherited the slot and holds it
        script, started, let_end = self.until_released()
        first = self.start("--", "sh", "-c", f"({script}) >/dev/null 2>&1 & exit 0")
        self.assertEqual(self.finish(first)[0], 0)
        started()
        rc, _, _ = self.finish(self.start("--max-wait", "0.3", "--", "true"))
        self.assertEqual(rc, hs.EX_TEMPFAIL)
        let_end()
        rc, out, _ = self.finish(self.start("--max-wait", "10", "--", "echo", "later"))
        self.assertEqual((rc, out), (0, "later\n"))

class WaitingMessageTest(Fixture):
    """The second line a waiting caller prints (owner 2026-12-09: runs ended at a time limit placed around
    heavy-slot after they had waited in the queue)."""

    def test_waiting_message_explains_time_limits(self):
        release = self.hold_releasable()
        p = self.start("--max-wait", "30", "--", "true")
        self.assertTrue(self.wait_for(lambda: self.waiting(p)))
        hint = p.stderr.readline()  # the line right after the one waiting() consumed
        release()
        rc, _, err = self.finish(p)
        self.assertEqual(rc, 0, err)
        self.assertTrue(hint.startswith("heavy-slot: 0 other caller(s) waiting. The wait counts against every "
                                        "time limit around this call"), hint)
        self.assertIn("(heavy-slot -- timeout SECONDS COMMAND)", hint)

    def test_waiting_message_counts_the_callers_already_waiting(self):
        release = self.hold_releasable()
        first = self.start("--max-wait", "30", "--", "true")
        self.assertTrue(self.wait_for(lambda: len(hs.waiters(self.dir)) == 1))
        second = self.start("--max-wait", "30", "--", "true")
        self.assertTrue(self.wait_for(lambda: len(hs.waiters(self.dir)) == 2))
        release()
        errs = [self.finish(p)[2] for p in (first, second)]
        self.assertIn("0 other caller(s) waiting", errs[0])
        self.assertIn("1 other caller(s) waiting", errs[1])

    def test_waiting_message_does_not_run_ps(self):
        # --status asks ps for waiters that exited without being reaped; the retry path must not wait for it.
        fake = self.tmp / "bin"
        fake.mkdir()
        mark = self.tmp / "ps-ran"
        (fake / "ps").write_text(f"#!/bin/sh\ntouch {shlex.quote(str(mark))}\nexec /bin/ps \"$@\"\n")
        os.chmod(fake / "ps", 0o755)
        path = f"{fake}{os.pathsep}{os.environ.get('PATH', '')}"
        release = self.hold_releasable()
        first = self.start("--max-wait", "30", "--", "true", PATH=path)
        self.assertTrue(self.wait_for(lambda: len(list((self.dir / hs.WAITING).glob("*.wait"))) == 1))
        second = self.start("--max-wait", "30", "--", "true", PATH=path)
        self.assertTrue(self.wait_for(lambda: len(list((self.dir / hs.WAITING).glob("*.wait"))) == 2))
        self.assertFalse(mark.exists())
        self.assertEqual(self.finish(self.start("--status", PATH=path))[0], 0)
        self.assertTrue(mark.exists())  # the fake is the ps heavy-slot would have run
        release()
        errs = [self.finish(p)[2] for p in (first, second)]
        self.assertIn("1 other caller(s) waiting", errs[1])


class TurnTest(Fixture):
    """Oldest first, from the entries in ``waiting/``."""

    def entry(self, arrived, label="x", age=0.0, pid=None):
        """An entry of a waiter (a live process of the test, unless ``pid`` is given)."""
        (self.dir / hs.WAITING).mkdir(parents=True, exist_ok=True)
        if pid is None:
            pid = os.getppid()
        path = self.dir / hs.WAITING / f"{pid}-{arrived}.wait"
        path.write_text(f"pid {pid} since 00:00:00: {label}\n")
        os.utime(path, (time.time() - age,) * 2)
        return path

    def blocked(self, turn=None, slots=1, exclusive=False, max_load=0.0):
        return (turn or hs.Turn(self.dir, 100)).blocked(hs.slot_paths(self.dir, slots), exclusive, max_load)

    def test_waiters_are_admitted_in_the_order_they_came(self):
        for flags in ([], ["--exclusive"]):
            with self.subTest(flags):
                order = self.tmp / f"order{len(flags)}"
                release = self.hold_releasable()
                running = []
                for name in "abcd":
                    running.append(self.start(*flags, "--max-wait", "60", "--", "sh", "-c",
                                              f'echo {name} >> "$0"', str(order)))
                    self.assertTrue(self.wait_for(lambda: len(hs.waiters(self.dir, False)) == len(running)))
                release()
                for p in running:
                    rc, _, err = self.finish(p)
                    self.assertEqual(rc, 0, err)
                self.assertEqual(order.read_text().split(), list("abcd"))
                self.assert_freed()

    def test_a_new_caller_does_not_overtake(self):
        self.entry(50)
        rc, _, err = self.finish(self.start("--max-wait", "0.5", "--", "true"))
        self.assertEqual(rc, hs.EX_TEMPFAIL)
        self.assertIn("older callers first, waiting", err)

    def test_only_older_waiters_that_still_ask_count(self):
        self.dir.mkdir()
        gone = subprocess.Popen(["true"])
        gone.wait()
        self.entry(150)  # came later
        self.entry(50, age=hs.ENTRY_FRESH + 1)  # stopped, or a version from before the order
        self.entry(51, pid=gone.pid)
        for name in ("abc-5.wait", "7.wait", "2147483648-3.wait"):
            (self.dir / hs.WAITING / name).write_text("pid x\n")
        self.assertIsNone(self.blocked())
        self.entry(52)
        self.assertEqual(self.blocked(), "slots")

    def test_a_slot_for_each_older_waiter(self):
        self.entry(50)
        self.assertEqual(self.blocked(slots=1), "slots")
        self.assertIsNone(self.blocked(slots=2))
        self.assertEqual(self.blocked(slots=2, max_load=0.000001), "slots")  # closed gate: one slot
        with mock.patch.object(hs.METER, "busy", return_value=1.0):  # open gate: one per measurement
            self.assertEqual(self.blocked(slots=2, max_load=8), "slots")
        self.hold("slot-1.lock")
        self.assertEqual(self.blocked(slots=2), "slots")
        self.assertIsNone(self.blocked(slots=2, max_load=0.000001))  # the gate's wait: ``take`` says so
        self.hold("slot-0.lock")
        self.assertIsNone(self.blocked(slots=2))  # no free slot: ``take`` says so

    def test_exclusive_waiters_hold_back_only_while_one_can_start(self):
        for arrived in (50, 51, 52):
            self.entry(arrived, "load test [exclusive]")
        self.assertEqual(self.blocked(slots=1), "slots")
        self.assertIsNone(self.blocked(slots=2))  # one of the three can start
        self.assertEqual(self.blocked(slots=2, exclusive=True), "exclusive")
        self.hold(hs.EXCLUSIVE)
        self.assertIsNone(self.blocked(slots=1))
        self.assertIsNone(self.blocked(slots=1, exclusive=True))  # ``take`` says so

    def test_a_waiter_that_does_not_take_the_slot_stops_nobody_for_long(self):
        self.entry(50)
        second = self.entry(51)
        now = 1000.0
        turn = hs.Turn(self.dir, 100)
        with mock.patch.object(hs.time, "monotonic", side_effect=lambda: now):
            self.assertEqual(self.blocked(turn), "slots")
            now += hs.QUEUE_GRACE + hs.QUEUE_STEP - 0.1
            self.assertEqual(self.blocked(turn), "slots")
            second.unlink()  # served: the first one gets its time again
            now += 1
            self.assertEqual(self.blocked(turn), "slots")
            now += hs.QUEUE_GRACE
            self.assertIsNone(self.blocked(turn))
            self.assertIsNone(self.blocked(turn))  # and stays so until it has a slot

    def test_behind_a_waiter_that_does_not_take_the_slot_the_order_holds(self):
        self.entry(10)
        for phases in ((1.9, 0.0, 0.5), (0.0, 1.0, 1.9), (1.9, 1.0, 0.0)):  # when each one polls
            now = 0.0
            waiters = []
            for arrived, phase in zip((20, 30, 40), phases):
                self.entry(arrived, pid=os.getpid())
                waiters.append((phase, arrived, hs.Turn(self.dir, arrived)))
            polls = sorted((phase + hs.POLL * n, arrived, turn) for phase, arrived, turn in waiters for n in range(20))
            with mock.patch.object(hs.time, "monotonic", side_effect=lambda: now):
                for now, arrived, turn in polls:
                    if self.blocked(turn) is None:
                        break
            self.assertEqual(arrived, 20, phases)

    def test_a_waiter_ahead_with_a_lower_max_load_stops_nobody(self):
        release = self.hold_releasable("slot-1.lock")
        first = self.start("--slots", "2", "--max-load", "0.000001", "--max-wait", "60", "--", "true")
        self.assertTrue(self.wait_for(lambda: len(hs.waiters(self.dir, False)) == 1))
        rc, out, err = self.finish(self.start("--slots", "2", "--max-wait", "60", "--", "echo", "ran",
                                              HEAVY_SLOT_TEST_GRACE="0.5"))
        self.assertEqual((rc, out), (0, "ran\n"), err)
        self.assertIsNone(first.poll())
        release()
        self.assertEqual(self.finish(first)[0], 0)

    def test_a_stopped_waiter_is_passed(self):
        release = self.hold_releasable()
        first = self.start("--max-wait", "60", "--", "true")
        self.assertTrue(self.wait_for(lambda: len(hs.waiters(self.dir, False)) == 1))
        second = self.start("--max-wait", "60", "--", "echo", "ran", HEAVY_SLOT_TEST_GRACE="0.5")
        self.assertTrue(self.wait_for(lambda: len(hs.waiters(self.dir, False)) == 2))
        os.kill(first.pid, signal.SIGSTOP)
        release()
        rc, out, err = self.finish(second)
        self.assertEqual((rc, out), (0, "ran\n"), err)
        os.kill(first.pid, signal.SIGCONT)
        self.assertEqual(self.finish(first)[0], 0)

    def test_a_waiter_refreshes_its_entry(self):
        self.hold()
        self.start("--max-wait", "60", "--", "true")
        entries = lambda: list((self.dir / hs.WAITING).glob("*.wait"))  # noqa: E731
        self.assertTrue(self.wait_for(entries))
        [entry] = entries()
        os.utime(entry, (0, 0))
        self.assertTrue(self.wait_for(lambda: entry.stat().st_mtime > 0))

    def test_status_counts_exclusive_waiters(self):
        self.hold()
        self.start("--max-wait", "60", "--", "true")
        self.start("--exclusive", "--label", "x" * 200, "--max-wait", "60", "--", "true")
        self.assertTrue(self.wait_for(lambda: len(hs.waiters(self.dir, False)) == 2))
        snap = json.loads(self.finish(self.start("--status", "--json"))[1])
        self.assertEqual((snap["waiting"], snap["waiting_exclusive"]), (2, 1))


class SlotFileTest(Fixture):
    def test_nested_call_requires_the_replacement_slot_after_lock_confirmation(self):
        inherited_fd = self.hold()
        path = self.dir / "slot-0.lock"
        detached = self.dir / "detached.lock"
        env = dict(self.env, HEAVY_SLOT_HELD=path.name,
                   HEAVY_SLOT_HELD_DIR=str(self.dir.resolve()), HEAVY_SLOT_HELD_FD=str(inherited_fd))
        flock = fcntl.flock

        def replace_after_flock(fd, operation):
            flock(fd, operation)
            if fd == inherited_fd:
                path.rename(detached)
                self.hold()

        with (
            mock.patch.dict(os.environ, env, clear=True),
            mock.patch.object(fcntl, "flock", side_effect=replace_after_flock),
            mock.patch.object(hs.time, "monotonic", side_effect=[0.0, 1.0]),
            mock.patch.object(hs, "warn"),
            mock.patch.object(hs, "become", return_value=0) as become,
        ):
            rc = hs.main(["--max-wait", "1", "--", "true"])

        self.assertEqual(rc, hs.EX_TEMPFAIL)
        become.assert_not_called()
        self.assertTrue(hs.is_held(detached))

    def test_replaced_slot_cannot_admit_a_command_on_the_detached_lock(self):
        self.dir.mkdir()
        path = self.dir / "slot-0.lock"
        detached = self.dir / "detached.lock"
        path.write_text("original contents")
        flock = fcntl.flock
        elapsed = 0.0

        def replace_then_flock(fd, operation):
            if not detached.exists():
                path.rename(detached)
                self.hold()
            return flock(fd, operation)

        def sleep(seconds):
            nonlocal elapsed
            elapsed += seconds

        with (
            mock.patch.dict(os.environ, self.env, clear=True),
            mock.patch.object(fcntl, "flock", side_effect=replace_then_flock),
            mock.patch.object(hs.time, "monotonic", side_effect=lambda: elapsed),
            mock.patch.object(hs.time, "sleep", side_effect=sleep),
            mock.patch.object(hs, "warn"),
            mock.patch.object(hs, "become", return_value=0) as become,
        ):
            rc = hs.main(["--max-wait", "1", "--", "true"])

        self.assertEqual(rc, hs.EX_TEMPFAIL)
        become.assert_not_called()
        self.assertEqual(elapsed, 1.0)
        self.assertEqual(detached.read_text(), "original contents")
        self.assertFalse(hs.is_held(detached))

    def test_slot_hard_linked_after_open_must_be_retried(self):
        self.dir.mkdir()
        path = self.dir / "slot-0.lock"
        alias = self.tmp / "alias"
        flock = fcntl.flock

        def link_then_flock(fd, operation):
            alias.hardlink_to(path)
            return flock(fd, operation)

        with mock.patch.object(fcntl, "flock", side_effect=link_then_flock):
            acquired = hs.try_acquire([path])
        if acquired is not None:
            self.addCleanup(os.close, acquired[0])
        self.assertIsNone(acquired)

        alias.unlink()
        fd, acquired_path = hs.try_acquire([path])
        self.addCleanup(os.close, fd)
        self.assertEqual(acquired_path, path)

    def test_invalid_slot_leaves_healthy_slots_usable(self):
        self.hold("slot-1.lock")
        (self.dir / "slot-0.lock").mkdir()
        command = ("--", "sh", "-c", 'echo "$HEAVY_SLOT_HELD"')
        rc, out, err = self.finish(self.start(*command, HEAVY_SLOTS="3"))
        self.assertEqual((rc, out, err), (0, "slot-2.lock\n", ""))

        rc, out, err = self.finish(self.start("--max-wait", "0.1", *command, HEAVY_SLOTS="2"))
        self.assertEqual((rc, out), (hs.EX_TEMPFAIL, ""))
        self.assertIn("no free slot", err)
        self.assertNotIn("WITHOUT a slot", err)

    def test_all_invalid_slots_allow_unguarded_execution(self):
        self.dir.mkdir()
        (self.dir / "slot-0.lock").mkdir()
        (self.dir / "slot-1.lock").symlink_to("missing")
        rc, out, err = self.finish(self.start("--", "sh", "-c", 'echo "$HEAVY_SLOT_HELD"', HEAVY_SLOTS="2"))
        self.assertEqual((rc, out), (0, "none\n"))
        self.assertIn("running WITHOUT a slot", err)

    def test_aliases_leave_target_untouched(self):
        self.dir.mkdir()
        path = self.dir / "slot-0.lock"
        target = self.tmp / "unrelated"
        for link in (path.symlink_to, path.hardlink_to):
            with self.subTest(link=link.__name__):
                target.write_bytes(b"unrelated data\n")
                link(target)
                try:
                    rc, out, err = self.finish(self.start("--", "sh", "-c", 'echo "$HEAVY_SLOT_HELD"'))
                    self.assertEqual(target.read_bytes(), b"unrelated data\n")
                    self.assertEqual((rc, out), (0, "none\n"))
                    self.assertIn("running WITHOUT a slot", err)
                finally:
                    path.unlink()

    def test_status_does_not_read_holder_through_symlink(self):
        self.hold("other.lock")
        path = self.dir / "slot-0.lock"
        path.symlink_to("other.lock")
        self.assertEqual(hs.holder(path), "")
        rc, out, _ = self.status_of(self.start("--status"))
        self.assertEqual((rc, out), (0, "slot-0.lock\tunavailable\n"))

    def test_holder_omits_the_detached_lock_metadata(self):
        path = self.dir / "slot-0.lock"
        self.hold()
        flock = fcntl.flock

        def replace_then_flock(fd, operation):
            path.rename(self.dir / "original.lock")
            path.write_text("unrelated data")
            return flock(fd, operation)

        with mock.patch.object(fcntl, "flock", side_effect=replace_then_flock):
            self.assertEqual(hs.holder(path), "")

    def test_status_marks_replaced_held_and_free_slots_unavailable(self):
        self.hold()
        (self.dir / "slot-1.lock").touch()
        paths = hs.slot_paths(self.dir, 2)
        open_slot = hs.open_slot

        def open_then_replace(path, flags):
            fd = open_slot(path, flags)
            path.rename(path.with_suffix(".detached"))
            path.write_text("replacement contents")
            return fd

        with (
            mock.patch.dict(os.environ, self.env, clear=True),
            mock.patch.object(hs, "open_slot", side_effect=open_then_replace),
            mock.patch("sys.stdout", new_callable=io.StringIO) as stdout,
        ):
            self.assertEqual(hs.main(["--slots", "2", "--status"]), 0)

        self.assertEqual(stdout.getvalue().splitlines()[1:], [f"{path.name}\tunavailable" for path in paths])

    def test_fifo_slot_is_rejected_without_blocking(self):
        self.dir.mkdir()
        os.mkfifo(self.dir / "slot-0.lock")
        rc, out, err = self.finish(self.start("--", "sh", "-c", 'echo "$HEAVY_SLOT_HELD"'), timeout=5)
        self.assertEqual((rc, out), (0, "none\n"))
        self.assertIn("running WITHOUT a slot", err)
        rc, out, _ = self.status_of(self.start("--status"), timeout=5)
        self.assertEqual((rc, out), (0, "slot-0.lock\tunavailable\n"))

    def test_contenders_reuse_the_same_regular_inode(self):
        path = self.dir / "slot-0.lock"
        fd = self.hold()
        self.assertIsNone(hs.try_acquire([path]))
        fcntl.flock(fd, fcntl.LOCK_UN)
        acquired, slot = hs.try_acquire([path])
        self.addCleanup(os.close, acquired)
        self.assertEqual(slot, path)
        self.assertTrue(os.path.samestat(os.fstat(fd), os.fstat(acquired)))


class RunTest(Fixture):
    def test_exit_code_passes_through(self):
        self.assertEqual(self.finish(self.start("--", "sh", "-c", "exit 3"))[0], 3)
        p = self.start("--", "sh", "-c", "kill -TERM $$")
        self.assertEqual(self.finish(p)[0], -signal.SIGTERM)

    def test_sigpipe_has_its_default_disposition(self):
        p = self.start("--", "sh", "-c", "kill -PIPE $$; exit 0")
        self.assertEqual(self.finish(p)[0], -signal.SIGPIPE)

    def test_low_descriptor_limit_still_runs_the_command(self):
        p = subprocess.run(["sh", "-c", f'ulimit -n 64; "{sys.executable}" "{BIN}" -- sh -c "exit 6"'],
                           env=self.env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30)
        self.assertEqual(p.returncode, 6, p.stderr)

    def test_low_limit_keeps_the_lock_off_low_descriptors(self):
        command, started, let_end = self.until_released("exec 3>&1; exec 4>&1; exec 5>&1; ")
        script = 'ulimit -n 64; "$1" "$2" -- sh -c "$3" >/dev/null'
        first = subprocess.Popen(["sh", "-c", script, "sh", sys.executable, str(BIN), command], env=self.env,
                                 stdin=subprocess.DEVNULL)
        started()
        rc, _, _ = self.finish(self.start("--max-wait", "0.3", "--", "true"))
        self.assertEqual(rc, hs.EX_TEMPFAIL)
        let_end()
        self.assertEqual(first.wait(timeout=30), 0)

    def test_closed_stdout_keeps_output_out_of_the_lock_file(self):
        p = subprocess.run(["sh", "-c", 'ulimit -n 64; "$1" "$2" -- sh -c "echo leaked; exit 0" >&-',
                            "sh", sys.executable, str(BIN)],
                           env=self.env, stdin=subprocess.DEVNULL, capture_output=True, timeout=30)
        direct = subprocess.run(["sh", "-c", 'sh -c "echo leaked; exit 0" >&-'], capture_output=True, timeout=30)
        self.assertEqual(p.returncode, direct.returncode)  # same as without heavy-slot
        lines = (self.dir / "slot-0.lock").read_text().splitlines()
        self.assertEqual(len(lines), 1, lines)  # only the holder line, no command output
        self.assertTrue(lines[0].startswith("pid "), lines)

    def test_failed_exec_keeps_127_on_a_broken_stderr(self):
        r, w = os.pipe()
        os.close(r)
        try:
            p = subprocess.run([sys.executable, str(BIN), "--", str(self.tmp / "nope")], env=self.env,
                               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=w, timeout=30)
        finally:
            os.close(w)
        self.assertEqual(p.returncode, 127)

    def test_exception_during_launch_closes_the_new_lock(self):
        failure = RuntimeError("flush failed")
        with (
            mock.patch.dict(os.environ, self.env, clear=True),
            mock.patch("sys.stdout") as stdout,
            mock.patch.object(hs.os, "execvp") as execvp,
        ):
            stdout.flush.side_effect = failure
            with self.assertRaises(RuntimeError) as raised:
                hs.main(["--", "true"])
            fd = int(os.environ["HEAVY_SLOT_HELD_FD"])
            try:
                self.assertIs(raised.exception, failure)
                execvp.assert_not_called()
                self.assertFalse(hs.is_held(self.dir / "slot-0.lock"))
                with self.assertRaises(OSError):
                    os.fstat(fd)
            finally:
                # Clean up even when the test exposes the descriptor leak.
                with contextlib.suppress(OSError):
                    os.close(fd)

    def test_closed_stderr_while_waiting_keeps_the_lock_file_clean(self):
        fd = self.hold()
        waiting = self.tmp / "waiting"
        # time.sleep runs only after a failed acquisition: it marks that the waiter really waited
        code = ("import os, sys, time; sys.path.insert(0, sys.argv[1]); import heavy_slot as hs; "
                "real = time.sleep; "
                "hs.time.sleep = lambda s: (open(sys.argv[2], 'a').close(), real(s)); "
                "assert sys.stderr is None; sys.exit(hs.main(['--', 'true']))")
        # stderr is closed before the interpreter starts, as a caller's `2>&-` does (sys.stderr is None)
        p = subprocess.Popen(["sh", "-c", '"$1" -c "$2" "$3" "$4" 2>&-', "sh", sys.executable, code, str(TOOL),
                              str(waiting)], env=self.env, stdin=subprocess.DEVNULL)
        self.assertTrue(self.wait_for(waiting.exists))
        fcntl.flock(fd, fcntl.LOCK_UN)
        self.assertEqual(p.wait(timeout=30), 0)
        self.assert_freed()
        rc, out, _ = self.status_of(self.start("--status"))
        self.assertEqual(out, "slot-0.lock\tfree\n")
        self.assertNotIn("heavy-slot:", (self.dir / "slot-0.lock").read_text())

    def test_non_utf8_argument(self):
        p = subprocess.run([sys.executable, str(BIN), "--", "sh", "-c", "exit 0", b"\xff".decode("utf-8", "surrogateescape")],
                           env=self.env, stdin=subprocess.DEVNULL, capture_output=True, timeout=30)
        self.assertEqual(p.returncode, 0, p.stderr)

    def test_closed_stdout_and_stderr(self):
        p = subprocess.run(["sh", "-c", f'"{sys.executable}" "{BIN}" -- sh -c "exit 5" >&- 2>&-'],
                           env=self.env, stdin=subprocess.DEVNULL, timeout=30)
        self.assertEqual(p.returncode, 5)

    def test_child_sees_its_slot(self):
        rc, out, _ = self.finish(self.start("--", "sh", "-c", 'echo "$HEAVY_SLOT_HELD"'))
        self.assertEqual((rc, out), (0, "slot-0.lock\n"))

    def test_command_is_the_process(self):
        """exec: same pid, so every signal reaches the command directly and no wrapper is left."""
        p = self.start("--", "sh", "-c", 'echo "$$"')
        rc, out, _ = self.finish(p)
        self.assertEqual((rc, out), (0, f"{p.pid}\n"))

    def test_sigterm_reaches_the_command(self):
        flag = self.tmp / "term"
        script, started, _ = self.until_released("trap 'echo got > \"$1\"; exit 9' TERM; ")
        p = self.start("--", "sh", "-c", script, "sh", str(flag))
        started()  # the trap is set
        self.assertTrue(hs.holder(self.dir / "slot-0.lock").endswith(": sh"))
        p.send_signal(signal.SIGTERM)
        rc, _, _ = self.finish(p)
        self.assertEqual(rc, 9)
        self.assertEqual(flag.read_text(), "got\n")
    def test_group_kill_reaches_the_command(self):
        """A tool timeout that SIGKILLs the caller's process group kills the command itself."""
        marker = self.tmp / "started"
        p = self.start("--", "sh", "-c", f"echo $$ > {shlex.quote(str(marker))}; exec sleep 30", new_group=True)
        self.assertTrue(self.wait_for(lambda: marker.exists() and marker.read_text().strip()))
        self.assertEqual(int(marker.read_text()), p.pid)
        os.killpg(p.pid, signal.SIGKILL)
        p.communicate()
        self.assertEqual(p.returncode, -signal.SIGKILL)  # the command was heavy-slot's own pid
        self.assert_freed()

    def test_holder_line_failure_does_not_stop_the_command(self):
        out = self.tmp / "out"
        code = ("import os, sys; from unittest import mock; sys.path.insert(0, sys.argv[1]); import heavy_slot as hs; "
                "err = OSError(28, 'No space left on device'); "
                "w = mock.patch.object(hs.os, 'write', side_effect=err); t = mock.patch.object(hs.os, 'ftruncate', side_effect=err); "
                "w.start(); t.start(); sys.exit(hs.main(sys.argv[2:]))")
        p = subprocess.run([sys.executable, "-c", code, str(TOOL), "--", "sh", "-c", f"echo ran > {shlex.quote(str(out))}; exit 4"],
                           env=self.env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30)
        self.assertEqual(p.returncode, 4, p.stderr)
        self.assertEqual(out.read_text(), "ran\n")
    def test_missing_command_and_bad_settings(self):
        rc, _, err = self.finish(self.start())
        self.assertEqual(rc, hs.EX_USAGE)
        self.assertIn("no command", err)
        rc, _, _ = self.finish(self.start("--slots", "0", "--", "true"))
        self.assertEqual(rc, 2)
        rc, _, err = self.finish(self.start("--", "true", HEAVY_SLOTS="many"))
        self.assertNotEqual(rc, 0)
        self.assertIn("HEAVY_SLOTS='many' is not valid", err)

    def test_invalid_max_wait_is_rejected_before_admission(self):
        marker = self.tmp / "ran"
        for value in ("nan", "inf", "-inf", "1e999", "-1", "bad"):
            for source in ("--max-wait", "HEAVY_SLOT_MAX_WAIT"):
                with self.subTest(value=value, source=source):
                    args = (f"--max-wait={value}",) if source == "--max-wait" else ()
                    env = {source: value} if source == "HEAVY_SLOT_MAX_WAIT" else {}
                    rc, _, err = self.finish(self.start(*args, "--", "touch", str(marker), **env))
                    self.assertNotEqual(rc, 0)
                    self.assertIn(source, err)
                    self.assertFalse(marker.exists())
                    self.assertFalse(self.dir.exists())

    def test_oversized_slot_count_is_rejected_before_path_allocation(self):
        for source in ("--slots", "HEAVY_SLOTS"):
            args = ["--slots", "65"] if source == "--slots" else []
            env = dict(self.env, HEAVY_SLOTS="65") if source == "HEAVY_SLOTS" else self.env
            for action in (["--status"], ["--", "true"]):
                with (
                    self.subTest(source=source, action=action),
                    mock.patch.dict(os.environ, env, clear=True),
                    mock.patch.object(hs, "slot_paths", side_effect=AssertionError("allocated paths")) as paths,
                    mock.patch("sys.stderr"),
                ):
                    with self.assertRaises(SystemExit) as error:
                        hs.main(args + action)
                    self.assertNotEqual(error.exception.code, 0)
                    paths.assert_not_called()

    def test_maximum_slot_count_allows_status_and_acquisition(self):
        rc, out, err = self.status_of(self.start("--slots", "64", "--status"))
        self.assertEqual(rc, 0, err)
        self.assertEqual(out.splitlines(), [f"slot-{index}.lock\tfree" for index in range(64)])
        rc, out, err = self.finish(self.start("--", "sh", "-c", 'echo "$HEAVY_SLOT_HELD"', HEAVY_SLOTS="64"))
        self.assertEqual((rc, out), (0, "slot-0.lock\n"), err)

    def test_unknown_program(self):
        rc, _, err = self.finish(self.start("--", str(self.tmp / "nope")))
        self.assertEqual(rc, 127)
        self.assertIn("cannot run", err)

    def test_unusable_slot_dir_runs_without_a_slot(self):
        blocker = self.tmp / "file"
        blocker.write_text("")
        rc, out, err = self.finish(self.start("--", "sh", "-c", 'echo "$HEAVY_SLOT_HELD"',
                                              HEAVY_SLOT_DIR=str(blocker / "slots")))
        self.assertEqual((rc, out), (0, "none\n"))
        self.assertIn("running WITHOUT a slot", err)
        self.dir.mkdir()
        self.dir.chmod(0o500)
        try:
            rc, out, err = self.finish(self.start("--", "echo", "ran"))
        finally:
            self.dir.chmod(0o700)
        self.assertEqual((rc, out), (0, "ran\n"))
        self.assertIn(f"cannot use {self.dir}", err)

    def test_status_lists_holders(self):
        self.hold("slot-1.lock")
        rc, out, _ = self.status_of(self.start("--status", HEAVY_SLOTS="2"))
        self.assertEqual(rc, 0)
        self.assertEqual(out.splitlines(), ["slot-0.lock\tfree",
                                            "slot-1.lock\theld\tpid 1 since 00:00:00: test holder"])

    def test_default_label_omits_command_arguments(self):
        path = self.dir / "slot-0.lock"
        self.start("--", "/bin/sh", "-c", ": synthetic-holder-argument; exec sleep 30")
        self.assertTrue(self.wait_for(lambda: bool(hs.holder(path))))

        stored = path.read_text()
        self.assertEqual(stored.split(": ", 1)[1], "sh\n")
        rc, out, _ = self.status_of(self.start("--status"))
        self.assertEqual((rc, out), (0, f"slot-0.lock\theld\t{stored}"))

        rc, _, err = self.finish(self.start("--max-wait", "0.5", "--", "/bin/echo", "synthetic-waiter-argument"))
        self.assertEqual(rc, hs.EX_TEMPFAIL)
        self.assertIn(f"holders: {stored.rstrip()})", err)
        self.assertTrue(err.rstrip().endswith("not run: echo"), err)
        self.assertNotIn("synthetic-waiter-argument", err)

    def test_explicit_label_is_bounded_to_one_printable_line(self):
        path = self.dir / "slot-0.lock"
        label = "batch\nnext\rstep\u2028then\t" + "x" * 150
        self.start("--label", label, "--", "sleep", "30")
        self.assertTrue(self.wait_for(lambda: bool(hs.holder(path))))

        stored = path.read_text()
        self.assertEqual(stored.split(": ", 1)[1], ("batch next step then " + "x" * 150)[:120] + "\n")
        rc, out, _ = self.status_of(self.start("--status"))
        self.assertEqual((rc, out), (0, f"slot-0.lock\theld\t{stored}"))

    def test_status_normalizes_existing_multiline_holder_metadata(self):
        fd = self.hold()
        os.write(fd, b"continuation\n")
        rc, out, _ = self.status_of(self.start("--status"))
        self.assertEqual((rc, out), (0, "slot-0.lock\theld\tpid 1 since 00:00:00: test holder continuation\n"))

    def test_free_slot_shows_no_old_holder(self):
        self.finish(self.start("--", "true"))
        self.assert_freed()
        rc, out, _ = self.status_of(self.start("--status"))
        self.assertEqual(out, "slot-0.lock\tfree\n")
        self.assertEqual(hs.holder(self.dir / "slot-0.lock"), "")


class CpuMeterTest(unittest.TestCase):
    def readings(self, meter, *steps):
        """What ``busy`` answers at each (second, ticks) on a machine with ten CPUs."""
        answers = []
        with mock.patch.object(hs, "cores", return_value=10):
            for now, ticks in steps:
                with mock.patch.object(hs.time, "monotonic", return_value=now), \
                        mock.patch.object(hs, "cpu_ticks", return_value=ticks):
                    answers.append(meter.busy())
        return answers

    def test_the_busy_share_of_the_last_window(self):
        meter = hs.CpuMeter()
        meter.window = 5
        self.assertEqual(self.readings(meter, (0, [0, 0, 0]), (3, [300, 0, 0]), (6, [300, 200, 100]),
                                       (9, [300, 500, 100])), [None, None, 5.0, 10.0])

    def test_a_counter_that_wraps(self):
        meter = hs.CpuMeter()
        meter.window = 5
        self.assertEqual(self.readings(meter, (0, [2**32 - 10, 0]), (5, [20, 10])), [None, 2.5])

    def test_this_machine(self):
        meter = hs.CpuMeter()
        meter.window = 0.3
        self.assertIsNone(meter.busy())
        readings = []
        end = time.monotonic() + 10
        while not readings and time.monotonic() < end:  # None until the window is full
            time.sleep(0.1)
            readings = [load for load in [meter.busy()] if load is not None]
        self.assertTrue(readings and 0 <= readings[0] <= hs.cores(), readings)

    def test_the_gate_while_measuring_and_without_a_reading(self):
        with mock.patch.object(hs.METER, "busy", return_value=None):
            self.assertEqual(hs.gate_state(8), ("closed", None))
        with mock.patch.object(hs.METER, "busy", side_effect=OSError):
            self.assertEqual(hs.gate_state(8), ("open", None))
            self.assertEqual(hs.gate_state(0), ("off", None))


class CapacityTest(Fixture):
    """Load gate, per-host config, waiter registry and --exclusive (2026-12-09)."""

    def config(self, text):
        path = self.tmp / "config"
        path.write_text(text)
        self.env["HEAVY_SLOT_CONFIG"] = str(path)
        self.env.pop("HEAVY_SLOT_MAX_LOAD", None)
        self.env.pop("HEAVY_SLOTS", None)

    def test_config_file_sets_slots_and_max_load(self):
        self.config("# studio\nslots = 2\nmax_load = 123.5\n")
        rc, out, err = self.finish(self.start("--status", "--json"))
        self.assertEqual(rc, 0, err)
        snap = json.loads(out)
        self.assertEqual((snap["slots"], snap["max_load"], snap["gate"]), (2, 123.5, "open"))
        self.assertEqual([s["slot"] for s in snap["slot_states"]], ["slot-0.lock", "slot-1.lock"])

    def test_environment_and_option_override_the_config_file(self):
        self.config("slots = 2\nmax_load = 50\n")
        rc, out, _ = self.finish(self.start("--status", "--json", "--max-load", "7", HEAVY_SLOTS="4"))
        snap = json.loads(out)
        self.assertEqual((rc, snap["slots"], snap["max_load"]), (0, 4, 7))

    def test_unknown_config_key_is_a_usage_error(self):
        self.config("slot = 2\n")
        rc, _, err = self.finish(self.start("--", "true"))
        self.assertEqual(rc, hs.EX_USAGE)
        self.assertIn("expected 'slots = N' or 'max_load = LOAD'", err)

    def test_empty_config_value_is_a_usage_error(self):
        self.config("slots =\n")
        rc, _, err = self.finish(self.start("--status"))
        self.assertEqual(rc, hs.EX_USAGE, err)

    def test_invalid_config_value_is_rejected(self):
        self.config("max_load = -1\n")
        rc, _, err = self.finish(self.start("--status"))
        self.assertEqual(rc, hs.EX_USAGE)
        self.assertIn("config max_load='-1' is not valid", err)

    def test_default_max_load_leaves_room_for_one_slot(self):
        self.env.pop("HEAVY_SLOT_MAX_LOAD")
        rc, out, _ = self.finish(self.start("--status", "--json"))
        self.assertEqual(json.loads(out)["max_load"], max(1, os.sysconf("SC_NPROCESSORS_ONLN") - hs.SLOT_WIDTH))

    def test_status_shows_load_threshold_and_gate(self):
        rc, out, _ = self.finish(self.start("--status", "--max-load", "100000"))
        first = out.splitlines()[0].split("\t")
        self.assertEqual((rc, first[0], first[2], first[3]), (0, "load", "max_load 100000", "gate open"))
        rc, out, _ = self.finish(self.start("--status", "--max-load", "0.000001"))
        self.assertIn("\tgate closed\t", out.splitlines()[0])
        rc, out, _ = self.finish(self.start("--status"))
        self.assertIn("\tmax_load 0\tgate off\t", out.splitlines()[0])

    def test_closed_gate_waits_while_a_slot_is_held(self):
        self.env["HEAVY_SLOTS"] = "2"
        self.hold("slot-1.lock")
        rc, out, err = self.finish(self.start("--max-load", "0.000001", "--max-wait", "2", "--", "echo", "ran"))
        self.assertEqual((rc, out), (hs.EX_TEMPFAIL, ""))
        self.assertIn(">= max_load 1e-06, waiting (holders: pid 1", err)

    def test_closed_gate_admits_an_idle_pool(self):
        self.env["HEAVY_SLOTS"] = "2"
        rc, out, err = self.finish(self.start("--max-load", "0.000001", "--max-wait", "5", "--", "echo", "ran"))
        self.assertEqual((rc, out, err), (0, "ran\n", ""))

    def test_open_gate_admits_beside_a_holder(self):
        self.env["HEAVY_SLOTS"] = "2"
        self.hold("slot-0.lock")
        rc, out, err = self.finish(self.start("--max-load", "100000", "--max-wait", "2", "--", "sh", "-c", 'echo "$HEAVY_SLOT_HELD"'))
        self.assertEqual((rc, out), (0, "slot-1.lock\n"), err)

    def test_one_admission_per_measurement(self):
        self.dir.mkdir()
        paths = hs.slot_paths(self.dir, 3)
        with mock.patch.object(hs.METER, "busy", return_value=1.0), mock.patch.object(hs.METER, "window", 5.0):
            self.hold("slot-0.lock")
            self.assertEqual(hs.take(paths, self.dir, False, 8, []), "load")  # does not show in the load yet
            os.utime(self.dir / "slot-0.lock", (time.time() - 6,) * 2)
            mine = []
            self.addCleanup(lambda: hs.release(mine))
            self.assertIsNone(hs.take(paths, self.dir, False, 8, mine))
            self.assertIsNone(hs.take(paths, self.dir, False, 0, mine))  # no gate, no pause

    def test_two_callers_at_the_same_moment_are_one_admission(self):
        paths = hs.slot_paths(self.dir, 3)
        self.dir.mkdir()
        self.hold("slot-0.lock")
        for path in paths:
            path.touch()
            os.utime(path, (time.time() - 60,) * 2)
        both, real, results, mine = threading.Barrier(2), hs.try_acquire, [], []

        def together(wanted):  # both have looked at the slots before one of them takes its own
            if wanted == paths:
                with contextlib.suppress(threading.BrokenBarrierError):
                    both.wait(0.5)
            return real(wanted)

        self.addCleanup(lambda: hs.release(mine))
        with mock.patch.object(hs.METER, "busy", return_value=1.0), mock.patch.object(hs.METER, "window", 5.0), \
                mock.patch.object(hs, "try_acquire", together), mock.patch.object(hs, "ADMISSION_WAIT", 30, create=True):
            callers = [threading.Thread(target=lambda: results.append(hs.take(paths, self.dir, False, 8, mine)))
                       for _ in range(2)]
            for caller in callers:
                caller.start()
            for caller in callers:
                caller.join()
        self.assertCountEqual([None, "load"], results)

    def test_a_stuck_admission_holds_nobody_back_for_long(self):
        paths = hs.slot_paths(self.dir, 2)
        self.hold(hs.ADMISSION)
        for unusable in (False, True):
            if unusable:
                (self.dir / hs.ADMISSION).unlink()
                (self.dir / hs.ADMISSION).mkdir()
            mine = []
            with self.subTest(unusable=unusable), mock.patch.object(hs, "ADMISSION_WAIT", 0.05), \
                    mock.patch.object(hs.METER, "busy", return_value=1.0):
                self.assertIsNone(hs.take(paths, self.dir, False, 8, mine))
            hs.release(mine)

    def test_an_idle_pool_admits_without_measuring(self):
        self.program = BIN  # the real window is what it must not wait for
        started = time.monotonic()
        rc, out, err = self.finish(self.start("--max-load", "100000", "--", "echo", "ran"))
        self.assertEqual((rc, out, err), (0, "ran\n", ""))
        self.assertLess(time.monotonic() - started, hs.WINDOW)

    def test_waiters_are_listed_and_removed_when_gone(self):
        self.hold()
        waiter = self.start("--label", "suite of x", "--max-wait", "30", "--", "true")
        self.assertTrue(self.wait_for(lambda: self.waiting(waiter)))
        self.assertTrue(self.wait_for(lambda: "waiting\tpid" in self.finish(self.start("--status"))[1]))
        rc, out, _ = self.finish(self.start("--status", "--json"))
        snap = json.loads(out)
        self.assertEqual(snap["waiting"], 1)
        self.assertTrue(snap["waiters"][0].endswith(": suite of x"), snap)
        waiter.kill()
        waiter.communicate()
        rc, out, _ = self.finish(self.start("--status", "--json"))
        self.assertEqual(json.loads(out)["waiting"], 0)
        self.assertEqual(list((self.dir / hs.WAITING).iterdir()), [])

    def test_waiter_entry_is_removed_before_the_command_runs(self):
        release = self.hold_releasable()
        waiter = self.start("--max-wait", "30", "--", "sh", "-c", "ls \"$0\"", str(self.dir / hs.WAITING))
        self.assertTrue(self.wait_for(lambda: self.waiting(waiter)))
        release()
        rc, out, err = self.finish(waiter)
        self.assertEqual((rc, out), (0, ""), err)

    def test_an_exclusive_run_takes_one_slot_and_the_others_go_on_beside_it(self):
        # 2026-12-09 on studio: an exclusive request waited 95 minutes for one long command, and
        # nobody else was admitted meanwhile. It now starts beside what runs and stops nobody.
        self.env["HEAVY_SLOTS"] = "3"
        self.hold("slot-0.lock")  # an ordinary command that runs
        marker = self.tmp / "exclusive-running"
        exclusive = self.start("--exclusive", "--label", "loadtest", "--max-wait", "30", "--",
                               "sh", "-c", f'touch "{marker}"; echo "$HEAVY_SLOT_HELD"; exec sleep 30')
        self.assertTrue(self.wait_for(marker.exists))
        rc, out, _ = self.finish(self.start("--status", "--json"))
        snap = json.loads(out)
        self.assertEqual(snap["held"], 2)
        self.assertTrue(snap["exclusive"].endswith(": loadtest [exclusive]"), snap)
        rc, out, err = self.finish(self.start("--max-wait", "5", "--", "sh", "-c", 'echo "$HEAVY_SLOT_HELD"'))
        self.assertEqual((rc, out), (0, "slot-2.lock\n"), err)
        self.assertNotIn("waiting", err)
        exclusive.kill()
        out, err = exclusive.communicate()
        self.assertEqual(out, "slot-1.lock\n", err)
        self.assertNotIn("waiting", err)
        self.assert_freed("slot-1.lock", hs.EXCLUSIVE)
        rc, out, _ = self.finish(self.start("--status", "--json"))
        self.assertEqual((json.loads(out)["held"], json.loads(out)["exclusive"]), (1, None))

    def test_exclusive_runs_are_serialized(self):
        self.env["HEAVY_SLOTS"] = "3"

        def status():
            return json.loads(self.finish(self.start("--status", "--json"))[1])

        first = self.start("--exclusive", "--", "sleep", "30")
        self.assertTrue(self.wait_for(lambda: status()["exclusive"]))
        marker = self.tmp / "second-running"
        second = self.start("--exclusive", "--max-wait", "30", "--", "sh", "-c", f'touch "{marker}"; exec sleep 30')
        self.assertTrue(self.wait_for(lambda: self.waiting(second)))
        self.assertIn("exclusive run, waiting", self.seen_stderr)
        self.assertTrue(self.wait_for(lambda: status()["waiting"] == 1))
        self.assertEqual(status()["held"], 1)  # the one that waits holds no slot
        self.assertFalse(marker.exists())
        first.kill()
        first.communicate()
        self.assertTrue(self.wait_for(marker.exists))

    def test_exclusive_nested_call_reuses_the_outer_admission(self):
        self.env["HEAVY_SLOTS"] = "2"
        rc, out, err = self.finish(self.start(
            "--exclusive", "--", sys.executable, str(BIN), "--max-wait", "0.5", "--", "echo", "nested"))
        self.assertEqual((rc, out), (0, "nested\n"), err)

    def test_closed_gate_admits_through_the_first_usable_slot_only(self):
        self.env["HEAVY_SLOTS"] = "3"
        cmd = ("--max-load", "0.000001", "--", "sh", "-c", 'echo "$HEAVY_SLOT_HELD"')
        rc, out, err = self.finish(self.start(*cmd))
        self.assertEqual((rc, out), (0, "slot-0.lock\n"), err)
        self.dir.mkdir(exist_ok=True)
        (self.dir / "slot-0.lock").unlink()
        (self.dir / "slot-0.lock").symlink_to(self.tmp / "elsewhere")
        rc, out, err = self.finish(self.start(*cmd))
        self.assertEqual((rc, out), (0, "slot-1.lock\n"), err)

    def test_ordinary_callers_do_not_wait_for_an_exclusive_run(self):
        self.env["HEAVY_SLOTS"] = "2"
        self.hold(hs.EXCLUSIVE)  # an exclusive run in progress
        rc, out, err = self.finish(self.start("--max-wait", "0.5", "--", "echo", "ran"))
        self.assertEqual((rc, out), (0, "ran\n"), err)
        self.assertNotIn("waiting", err)

    def test_nested_exclusive_is_refused_inside_any_admission_of_the_pool(self):
        self.env["HEAVY_SLOTS"] = "2"
        for outer in (["--exclusive"], []):
            rc, out, err = self.finish(self.start(
                *outer, "--", sys.executable, str(BIN), "--exclusive", "--max-wait", "0.5", "--",
                "echo", "nested"))
            self.assertEqual((rc, out), (hs.EX_USAGE, ""), err)
            self.assertIn("--exclusive inside a heavy-slot command of the same pool", err)
        # A launcher that closes every inherited descriptor but keeps the environment: still refused,
        # never a wait on its own parent's locks.
        closer = ("import os, sys; os.closerange(3, 1024); os.execv(sys.argv[1], sys.argv[1:])")
        for outer in (["--exclusive"], []):
            rc, _, err = self.finish(self.start(
                *outer, "--", sys.executable, "-c", closer, sys.executable, str(BIN), "--exclusive",
                "--max-wait", "0.5", "--", "true"))
            self.assertEqual(rc, hs.EX_USAGE, err)

    def test_unguarded_fallback_while_waiting_leaves_no_waiter_entry(self):
        self.hold()
        calls = {"n": 0}
        real = hs.try_acquire

        def pool_breaks_on_the_second_try(paths):
            calls["n"] += 1
            if calls["n"] > 1:
                raise OSError(22, "slot requires a regular file")
            return real(paths)

        with (
            mock.patch.dict(os.environ, self.env, clear=True),
            mock.patch.object(hs, "try_acquire", side_effect=pool_breaks_on_the_second_try),
            mock.patch.object(hs, "POLL", 0.05),
            mock.patch.object(hs, "become", side_effect=lambda *a, **k: (
                self.assertEqual(list((self.dir / hs.WAITING).glob("*.wait")), []), 0)[1]) as become,
        ):
            self.assertEqual(hs.main(["--max-wait", "5", "--", "true"]), 0)
        self.assertEqual(become.call_args.args[1], hs.UNGUARDED)

    def test_waiter_entry_holds_no_descriptor_and_dead_waiters_are_removed(self):
        self.dir.mkdir()
        before = len(os.listdir("/dev/fd"))
        entry = hs.register_waiter(self.dir, "x")
        self.addCleanup(hs.unregister_waiter, entry)
        self.assertEqual(len(os.listdir("/dev/fd")), before)
        self.assertEqual(len(hs.waiters(self.dir)), 1)
        gone = subprocess.Popen(["true"])
        gone.wait()
        (self.dir / hs.WAITING / f"{gone.pid}-1.wait").write_text("pid x since 00:00:00: gone\n")
        self.assertEqual(len(hs.waiters(self.dir)), 1)
        self.assertFalse((self.dir / hs.WAITING / f"{gone.pid}-1.wait").exists())
        # Malformed names (out of range, non-ASCII digits, not a number) are skipped, never an error.
        for name in ("2147483648-3.wait", "\u00b2-4.wait", "abc-5.wait"):
            (self.dir / hs.WAITING / name).write_text("pid x\n")
        self.assertEqual(len(hs.waiters(self.dir)), 1)

    def test_unreaped_waiters_are_not_counted(self):
        (self.dir / hs.WAITING).mkdir(parents=True)
        me = os.getpid()
        (self.dir / hs.WAITING / f"{me}-1.wait").write_text("pid x since 00:00:00: zombie\n")
        ps = subprocess.CompletedProcess([], 0, stdout=f"{me} Z+\n", stderr="")
        with mock.patch.object(hs.subprocess, "run", return_value=ps) as run:
            self.assertEqual(hs.waiters(self.dir), [])
        self.assertEqual(run.call_args.args[0], ["ps", "-o", "pid=,stat=", "-p", str(me)])
        self.assertFalse((self.dir / hs.WAITING / f"{me}-1.wait").exists())

    def test_stopped_waiter_is_listed_apart(self):
        self.hold()
        waiter = self.start("--label", "suite of x", "--max-wait", "30", "--", "true")
        self.assertTrue(self.wait_for(lambda: self.waiting(waiter)))
        self.assertTrue(self.wait_for(lambda: len(hs.waiters(self.dir)) == 1))
        os.kill(waiter.pid, signal.SIGSTOP)  # tearDown kills and reaps it through its Popen
        self.assertTrue(self.wait_for(lambda: hs.queue(self.dir)[1] != []))
        snap = json.loads(self.finish(self.start("--status", "--json"))[1])
        self.assertEqual((snap["waiting"], snap["stopped"], snap["waiters"]), (0, 1, []))
        self.assertTrue(snap["stopped_waiters"][0].endswith(": suite of x"), snap)
        _, rest, _ = self.status_of(self.start("--status"))
        self.assertRegex(rest, r"\nstopped\tpid \d+ since [0-9:]+: suite of x\n$")
        self.assertNotIn("waiting\t", rest)
        os.kill(waiter.pid, signal.SIGCONT)
        self.assertTrue(self.wait_for(lambda: hs.queue(self.dir)[1] == [] and len(hs.waiters(self.dir)) == 1))
        snap = json.loads(self.finish(self.start("--status", "--json"))[1])
        self.assertEqual((snap["waiting"], snap["stopped"]), (1, 0))

    def test_only_the_first_letter_of_the_ps_state_counts(self):
        (self.dir / hs.WAITING).mkdir(parents=True)
        me = os.getpid()
        (self.dir / hs.WAITING / f"{me}-1.wait").write_text("pid x since 00:00:00: me\n")
        for state, expected in (("T", ([], ["pid x since 00:00:00: me"])), ("TN+", ([], ["pid x since 00:00:00: me"])),
                                ("S+", (["pid x since 00:00:00: me"], [])), ("t", (["pid x since 00:00:00: me"], []))):
            with self.subTest(state):
                ps = subprocess.CompletedProcess([], 0, stdout=f"  {me} {state}\n", stderr="")
                with mock.patch.object(hs.subprocess, "run", return_value=ps):
                    self.assertEqual(hs.queue(self.dir), expected)
        # the waiting message leaves the ps probe out
        with mock.patch.object(hs.subprocess, "run") as run:
            self.assertEqual(hs.queue(self.dir, check_states=False), (["pid x since 00:00:00: me"], None))
        run.assert_not_called()

    def test_take_says_what_holds_the_caller_back(self):
        self.env["HEAVY_SLOTS"] = "2"
        paths = hs.slot_paths(self.dir, 2)
        with mock.patch.dict(os.environ, self.env, clear=True):
            self.hold("slot-0.lock")
            self.hold("slot-1.lock")
            self.assertEqual(hs.take(paths, self.dir, False, 0, []), "slots")
            mine = []
            self.assertEqual(hs.take(paths, self.dir, True, 0, mine), "slots")
            # who waits holds nothing: an exclusive caller gave the exclusive lock back
            self.assertEqual((mine, hs.is_held(self.dir / hs.EXCLUSIVE)), ([], False))
        with mock.patch.dict(os.environ, self.env, clear=True), mock.patch.object(hs.METER, "busy", return_value=50.0):
            fresh = self.tmp / "other"
            fresh.mkdir()
            fd = os.open(fresh / "slot-1.lock", os.O_RDWR | os.O_CREAT, 0o644)
            os.utime(fresh / "slot-1.lock", (1, 1))  # taken long ago
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.addCleanup(os.close, fd)
            self.assertEqual(hs.take(hs.slot_paths(fresh, 2), fresh, False, 10, []), "load")
            # the gate holds an exclusive caller back too, and it gives the exclusive lock back
            mine = []
            self.assertEqual(hs.take(hs.slot_paths(fresh, 2), fresh, True, 10, mine), "load")
            self.assertEqual((mine, hs.is_held(fresh / hs.EXCLUSIVE)), ([], False))
            # pool idle behind a closed gate, but the one eligible slot goes to another caller first
            with mock.patch.object(hs, "any_held", return_value=False), \
                    mock.patch.object(hs, "ADMISSION_WAIT", 0), \
                    mock.patch.object(hs, "try_acquire", return_value=None) as attempt:
                self.assertEqual(hs.take(hs.slot_paths(fresh, 2), fresh, False, 10, []), "load")
            self.assertEqual([mock.call([fresh / "slot-0.lock"])],
                             [call for call in attempt.call_args_list if call != mock.call([fresh / hs.ADMISSION])])
            mine = []
            self.assertIsNone(hs.take(hs.slot_paths(fresh, 2), fresh, False, 100, mine))
            self.assertEqual(len(mine), 1)
            hs.release(mine)
            self.assertIsNone(hs.take(hs.slot_paths(fresh, 2), fresh, True, 100, mine))
            self.assertEqual([path.name for _, path in mine], [hs.EXCLUSIVE, "slot-0.lock"])
            hs.release(mine)
            ex = os.open(fresh / hs.EXCLUSIVE, os.O_RDWR | os.O_CREAT, 0o644)
            fcntl.flock(ex, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.addCleanup(os.close, ex)
            self.assertIsNone(hs.take(hs.slot_paths(fresh, 2), fresh, False, 100, mine))  # beside an exclusive run
            hs.release(mine)
            self.assertEqual(hs.take(hs.slot_paths(fresh, 2), fresh, True, 100, mine), "exclusive")
            self.assertEqual(mine, [])

    def test_waiters_count_when_ps_is_unavailable(self):
        entry = (self.dir / hs.WAITING / f"{os.getpid()}-1.wait")
        entry.parent.mkdir(parents=True)
        entry.write_text("pid x since 00:00:00: live\n")
        failed = subprocess.CompletedProcess([], 1, stdout="", stderr="ps: denied\n")
        window = mock.patch.object(hs, "STATUS_WINDOW", 0.05)  # the load is not the point here
        window.start()
        self.addCleanup(window.stop)
        with mock.patch.object(hs.subprocess, "run", return_value=failed):
            self.assertEqual(hs.queue(self.dir), (["pid x since 00:00:00: live"], None))
        with mock.patch.object(hs.subprocess, "run", side_effect=OSError(1, "Operation not permitted")):
            self.assertEqual(hs.waiters(self.dir), ["pid x since 00:00:00: live"])
            # no answer is no "nobody stopped": the status says it does not know
            self.assertEqual(hs.queue(self.dir), (["pid x since 00:00:00: live"], None))
            snap = hs.snapshot(self.dir, hs.slot_paths(self.dir, 1), 0)
            self.assertEqual((snap["waiting"], snap["stopped"], snap["stopped_waiters"]), (1, None, None))
            with contextlib.redirect_stdout(io.StringIO()) as out:
                hs.status(self.dir, hs.slot_paths(self.dir, 1), 0)
            self.assertIn("\nstopped\tunknown\tps gave no answer", out.getvalue())
        # without live waiters nothing needs asking: known to be none
        entry.unlink()
        self.assertEqual(hs.queue(self.dir), ([], []))

    def test_exclusive_with_an_unusable_exclusive_lock_runs_unguarded(self):
        self.env["HEAVY_SLOTS"] = "2"
        self.dir.mkdir()
        (self.dir / hs.EXCLUSIVE).symlink_to(self.tmp / "elsewhere")
        rc, out, err = self.finish(self.start("--exclusive", "--max-wait", "5", "--", "sh", "-c",
                                              'echo "$HEAVY_SLOT_HELD"'))
        self.assertEqual((rc, out), (0, "none\n"), err)
        self.assertIn("running WITHOUT a slot", err)
        rc, out, _ = self.finish(self.start("--status", "--json"))
        self.assertEqual((json.loads(out)["held"], json.loads(out)["exclusive"]), (0, None))

    def test_exclusive_runs_out_of_descriptors_unguarded(self):
        self.env["HEAVY_SLOTS"] = "2"
        real = hs.try_acquire

        def no_descriptor_for_the_slot(paths):
            if paths[0].name == "slot-0.lock":
                raise OSError(24, "Too many open files")
            return real(paths)

        with (
            mock.patch.dict(os.environ, self.env, clear=True),
            mock.patch.object(hs, "try_acquire", side_effect=no_descriptor_for_the_slot),
            mock.patch.object(hs, "become", return_value=0) as become,
        ):
            self.assertEqual(hs.main(["--exclusive", "--", "true"]), 0)
        self.assertEqual(become.call_args.args[1], hs.UNGUARDED)
        rc, out, _ = self.finish(self.start("--status", "--json"))
        # the exclusive lock it had taken first is given back too
        self.assertEqual((json.loads(out)["held"], json.loads(out)["exclusive"]), (0, None))

    def test_status_never_removes_a_draft_waiter_entry(self):
        (self.dir / hs.WAITING).mkdir(parents=True)
        draft = self.dir / hs.WAITING / ".123-1.draft"
        draft.write_text("pid 123 since 00:00:00: drafting\n")
        rc, out, _ = self.finish(self.start("--status", "--json"))
        self.assertEqual(json.loads(out)["waiting"], 0)
        self.assertTrue(draft.exists())

    def test_json_needs_status(self):
        rc, _, err = self.finish(self.start("--json", "--", "true"))
        self.assertEqual(rc, hs.EX_USAGE)
        self.assertIn("--json needs --status or --stats", err)


macos_log = unittest.skipUnless(sys.platform == "darwin", "the admission log is written on macOS only")


class FollowConfigTest(Fixture):
    """A caller that already waits takes on a changed per-host config file (2026-12-09)."""

    def config(self, text):
        """Write the config file as chezmoi does (a new file renamed over the old one)."""
        path = self.tmp / "config"
        draft = self.tmp / "config.draft"
        draft.write_text(text)
        os.replace(draft, path)
        self.env["HEAVY_SLOT_CONFIG"] = str(path)
        self.env.pop("HEAVY_SLOT_MAX_LOAD", None)
        self.env.pop("HEAVY_SLOTS", None)

    def said(self, p, text, times=1):
        """True once ``p`` has written ``text`` to stderr (``times`` times). Reads the pipe's descriptor directly (no
        buffer that could hide bytes already read), so do not mix with ``waiting`` for one process."""
        import select
        heard = self.__dict__.setdefault("heard", {})
        fd = p.stderr.fileno()
        while select.select([fd], [], [], 0)[0]:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            heard[p.pid] = heard.get(p.pid, b"") + chunk
        return heard.get(p.pid, b"").count(text.encode()) >= times

    def snap(self):
        rc, out, err = self.finish(self.start("--status", "--json"))
        self.assertEqual(rc, 0, err)
        return json.loads(out)

    def test_a_waiter_takes_a_slot_added_meanwhile(self):
        self.config("slots = 1\nmax_load = 0\n")
        self.hold()
        waiter = self.start("--max-wait", "30", "--", "sh", "-c", 'echo "$HEAVY_SLOT_HELD"')
        self.assertTrue(self.wait_for(lambda: self.waiting(waiter)))
        self.config("slots = 2\nmax_load = 0\n")
        rc, out, err = self.finish(waiter)
        self.assertEqual((rc, out), (0, "slot-1.lock\n"), err)
        self.assertIn("changed: slots 2, max_load 0", err)

    def test_a_waiter_takes_a_raised_max_load(self):
        self.config("slots = 2\nmax_load = 0.000001\n")
        self.hold()
        waiter = self.start("--max-wait", "30", "--", "sh", "-c", 'echo "$HEAVY_SLOT_HELD"')
        self.assertTrue(self.wait_for(lambda: self.waiting(waiter)))
        self.config("slots = 2\nmax_load = 100000\n")
        rc, out, err = self.finish(waiter)
        self.assertEqual((rc, out), (0, "slot-1.lock\n"), err)

    def test_option_and_environment_keep_their_value(self):
        self.config("slots = 1\nmax_load = 0\n")
        self.hold()
        waiters = [self.start("--slots", "1", "--max-wait", "4", "--", "true"),
                   self.start("--max-wait", "4", "--", "true", HEAVY_SLOTS="1"),
                   # slots follows the file, the threshold from the option keeps the gate closed
                   self.start("--max-load", "0.000001", "--max-wait", "4", "--", "true"),
                   self.start("--max-wait", "4", "--", "true", HEAVY_SLOT_MAX_LOAD="0.000001")]
        self.assertTrue(self.wait_for(lambda: (self.dir / hs.WAITING).is_dir()
                                      and len(list((self.dir / hs.WAITING).glob("*.wait"))) == 4))
        self.config("slots = 2\nmax_load = 100000\n")
        results = [self.finish(waiter) for waiter in waiters]
        self.assertEqual([rc for rc, _, _ in results], [hs.EX_TEMPFAIL] * 4, results)
        self.assertEqual(["changed: slots 2, max_load 1e-06" in err for _, _, err in results],
                         [False, False, True, True], results)

    def test_a_config_that_cannot_be_used_keeps_the_values_and_the_waiter(self):
        self.config("slots = 1\nmax_load = 0\n")
        self.hold()
        waiter = self.start("--max-wait", "30", "--", "echo", "ran")
        self.assertTrue(self.wait_for(lambda: self.said(waiter, "waiting")))
        for count, broken in enumerate(("slots = many\n", "slot = 2\n", "slots = 2\nmax_load = -1\n", "\xff\n"), 1):
            path = self.tmp / "config"
            draft = self.tmp / "config.draft"
            draft.write_bytes(broken.encode("latin-1"))
            os.replace(draft, path)
            self.assertTrue(self.wait_for(lambda: self.said(waiter, "cannot be used", count)))
            self.assertIsNone(waiter.poll())
        self.config("slots = 2\nmax_load = 0\n")
        rc, out, err = self.finish(waiter)
        self.assertEqual((rc, out), (0, "ran\n"), err)
        err = self.heard[waiter.pid].decode() + err
        self.assertEqual(err.count("cannot be used"), 4, err)
        self.assertIn("still slots 1, max_load 0", err)

    def test_a_removed_config_gives_the_defaults(self):
        self.config("slots = 1\n")
        self.env["HEAVY_SLOT_MAX_LOAD"] = "0"  # the default threshold would depend on this host's load
        self.hold()
        waiter = self.start("--max-wait", "30", "--", "sh", "-c", 'echo "$HEAVY_SLOT_HELD"')
        self.assertTrue(self.wait_for(lambda: self.waiting(waiter)))
        (self.tmp / "config").unlink()
        rc, out, err = self.finish(waiter)
        self.assertEqual((rc, out), (0, "slot-1.lock\n"), err)
        self.assertIn(f"changed: slots {hs.DEFAULT_SLOTS}, max_load 0", err)

    def test_a_config_that_is_a_fifo_never_blocks_a_waiter(self):
        self.config("slots = 1\nmax_load = 0\n")
        self.hold()
        waiter = self.start("--max-wait", "4", "--", "echo", "ran")
        self.assertTrue(self.wait_for(lambda: self.said(waiter, "waiting")))
        fifo = self.tmp / "config.fifo"
        os.mkfifo(fifo)
        os.replace(fifo, self.tmp / "config")
        self.assertTrue(self.wait_for(lambda: self.said(waiter, "not a regular file")))
        # It went on past the fifo: it still gives up when its own time is over.
        rc, out, err = self.finish(waiter, timeout=15)
        self.assertEqual((rc, out), (hs.EX_TEMPFAIL, ""), err)
        # A new caller is not held up by it either: a warning and the defaults.
        rc, out, err = self.finish(self.start("--status", "--json"), timeout=15)
        self.assertEqual((rc, json.loads(out)["slots"]), (0, hs.DEFAULT_SLOTS), err)

    def test_an_exclusive_waiter_takes_a_slot_of_a_raised_count(self):
        self.config("slots = 1\nmax_load = 0\n")
        self.hold()
        marker = self.tmp / "exclusive-running"
        exclusive = self.start("--exclusive", "--max-wait", "30", "--", "sh", "-c", f'touch "{marker}"; exec sleep 30')
        self.assertTrue(self.wait_for(lambda: self.waiting(exclusive)))
        self.config("slots = 2\nmax_load = 0\n")
        self.assertTrue(self.wait_for(marker.exists))
        snap = self.snap()
        self.assertEqual((snap["slots"], snap["held"]), (2, 2), snap)

    def test_a_pool_that_cannot_be_listed_still_counts_a_slot_above_the_count(self):
        self.config("slots = 1\nmax_load = 0.000001\n")
        self.hold("slot-2.lock")
        self.dir.chmod(0o300)  # enter and write, not list
        try:
            rc, out, err = self.finish(self.start("--max-wait", "2", "--", "echo", "ran"))
        finally:
            self.dir.chmod(0o755)  # before tearDown removes the pool
        self.assertEqual((rc, out), (hs.EX_TEMPFAIL, ""), err)
        self.assertIn(">= max_load 1e-06, waiting", err)

    def test_a_removed_config_gives_the_default_threshold(self):
        path = self.tmp / "config"
        path.write_text("slots = 2\nmax_load = 5\n")
        followed = hs.FollowedConfig(path, hs.config_signature(path), 2, 5.0, True, True)
        path.unlink()
        with mock.patch.object(hs, "cores", return_value=7), mock.patch.object(hs, "warn") as said:
            self.assertTrue(followed.changed())
            self.assertFalse(followed.changed())  # nothing new: no second read
        self.assertEqual((followed.slots, followed.max_load), (hs.DEFAULT_SLOTS, 3.0))
        said.assert_called_once_with(f"heavy-slot: {path} changed: slots {hs.DEFAULT_SLOTS}, max_load 3")

    def test_an_exclusive_run_does_not_wait_for_a_slot_above_the_count(self):
        self.config("slots = 1\nmax_load = 0\n")
        self.hold("slot-3.lock")
        rc, out, err = self.finish(self.start("--exclusive", "--max-wait", "0.5", "--", "echo", "ran"))
        self.assertEqual((rc, out), (0, "ran\n"), err)

    def test_a_slot_above_the_count_is_shown_while_held_and_never_handed_out(self):
        self.config("slots = 1\nmax_load = 0\n")
        self.hold("slot-2.lock")
        (self.dir / "slot-1.lock").touch()  # free, above the count: not shown
        (self.dir / "slot-07.lock").touch()  # not a name heavy-slot writes
        rc, out, err = self.status_of(self.start("--status"))
        self.assertEqual(out.splitlines(),
                         ["slot-0.lock\tfree", "slot-2.lock\theld\tpid 1 since 00:00:00: test holder",
                          "held_above\t1\theld above the count of 1 (slot files left from a larger count)"])
        snap = self.snap()
        self.assertEqual((snap["slots"], snap["held"], snap["held_above"]), (1, 1, 1), snap)
        self.assertEqual(snap["slot_states"][1], {"slot": "slot-2.lock", "state": "held",
                                                  "holder": "pid 1 since 00:00:00: test holder", "above": True})
        # Beside it an ordinary caller gets a slot of the count (the gate is off) ...
        rc, out, err = self.finish(self.start("--max-wait", "5", "--", "sh", "-c", 'echo "$HEAVY_SLOT_HELD"'))
        self.assertEqual((rc, out), (0, "slot-0.lock\n"), err)

    def test_status_counts_a_holder_above_a_lowered_count_until_it_ends(self):
        # Scout E 1209, bundle 10: two slots configured and a third still held from a larger count. The
        # status shows the real total (never fewer: that would fake free capacity) and the holder left
        # over, and the extra count drops to zero once it has ended.
        self.config("slots = 2\nmax_load = 0\n")
        self.hold("slot-0.lock")
        self.hold("slot-1.lock")
        release = self.hold_releasable("slot-2.lock")
        snap = self.snap()
        self.assertEqual((snap["slots"], snap["held"], snap["held_above"]), (2, 3, 1), snap)
        self.assertEqual([s.get("above", False) for s in snap["slot_states"]], [False, False, True])
        rc, out, err = self.status_of(self.start("--status"))
        self.assertIn("held_above\t1\theld above the count of 2 (slot files left from a larger count)", out.splitlines())
        release()
        snap = self.snap()
        self.assertEqual((snap["slots"], snap["held"], snap["held_above"]), (2, 2, 0), snap)
        rc, out, err = self.status_of(self.start("--status"))
        self.assertNotIn("held_above", out)

    def test_a_held_slot_above_the_count_keeps_a_closed_gate_closed(self):
        self.config("slots = 1\nmax_load = 0.000001\n")
        self.hold("slot-2.lock")
        rc, out, err = self.finish(self.start("--max-wait", "2", "--", "echo", "ran"))
        self.assertEqual((rc, out), (hs.EX_TEMPFAIL, ""), err)
        self.assertIn(">= max_load 1e-06, waiting", err)

    def test_a_nested_call_keeps_a_slot_above_a_lowered_count(self):
        self.config("slots = 1\nmax_load = 0\n")
        self.hold("slot-0.lock")
        self.hold("slot-1.lock")
        nested = (f"{shlex.quote(sys.executable)} {shlex.quote(str(BIN))} --max-wait 0.5 -- "
                  "sh -c 'echo \"$HEAVY_SLOT_HELD\"'")
        rc, out, err = self.finish(self.start("--slots", "3", "--", "sh", "-c", nested))
        self.assertEqual((rc, out), (0, "slot-2.lock\n"), err)

    def test_slot_index(self):
        self.assertEqual([hs.slot_index(name) for name in
                          ("slot-0.lock", "slot-63.lock", "slot-64.lock", "slot-07.lock", "slot-1.lockx",
                           "slot-" + "9" * 5000 + ".lock", "exclusive.lock")],
                         [0, 63, None, None, None, None, None])


# A command that closes what it inherited, as ssh does at its start.
# It takes SIGINT as usual also when the suite was started with `&`, which hands down "ignore".
CLOSER = ("import os, signal, sys, time\n"
          "signal.signal(signal.SIGINT, signal.SIG_DFL)\n"
          "os.closerange(3, 1024)\n"
          "open(sys.argv[1], 'w').close()\n")


@unittest.skipUnless(sys.platform == "darwin", "held by the detached process, macOS only")
class ClosedDescriptorsTest(Fixture):
    """The slot belongs to the command until it ends, also when it closes the lock descriptor."""

    def start_closer(self, *flags, then="time.sleep(60)", **kw):
        closed = self.tmp / f"closed-{len(self.procs)}"
        p = self.start(*flags, "--", sys.executable, "-c", CLOSER + then, str(closed), **kw)
        self.assertTrue(self.wait_for(closed.exists))
        return p

    def held(self, name="slot-0.lock"):
        return hs.is_held(self.dir / name)

    def test_the_slot_stays_taken_until_the_command_ends(self):
        p = self.start_closer("--exclusive")
        time.sleep(0.3)
        self.assertTrue(self.held())
        self.assertTrue(self.held(hs.EXCLUSIVE))
        self.assertEqual(self.finish(self.start("--max-wait", "0.3", "--", "true"))[0], hs.EX_TEMPFAIL)
        p.terminate()
        self.assertEqual(self.finish(p)[0], -signal.SIGTERM)
        self.assertTrue(self.wait_for(lambda: not self.held() and not self.held(hs.EXCLUSIVE)))

    def test_no_kill_leaves_the_slot_behind(self):
        for kill in (lambda p: p.kill(), lambda p: os.killpg(p.pid, signal.SIGKILL),
                     lambda p: os.killpg(p.pid, signal.SIGINT), lambda p: os.killpg(p.pid, signal.SIGHUP)):
            p = self.start_closer(new_group=True)
            self.assertTrue(self.held())
            kill(p)
            p.communicate(timeout=10)
            self.assertTrue(self.wait_for(lambda: not self.held()))

    def test_a_stopped_command_keeps_the_slot_and_goes_on(self):
        go = self.tmp / "go"
        p = self.start_closer(then=f"\nwhile not os.path.exists({str(go)!r}): time.sleep(0.02)\nsys.exit(7)",
                              new_group=True)
        os.killpg(p.pid, signal.SIGSTOP)
        go.touch()  # running, it would end now
        time.sleep(0.5)
        self.assertIsNone(p.poll())
        self.assertTrue(self.held())
        os.killpg(p.pid, signal.SIGCONT)
        self.assertEqual(self.finish(p)[0], 7)
        self.assertTrue(self.wait_for(lambda: not self.held()))

    def test_a_log_that_hangs_does_not_keep_the_slot(self):
        code = ("import sys, time; sys.path.insert(0, sys.argv[1]); import heavy_slot as hs\n"
                "hs.write_line = lambda *a: time.sleep(5)\n"
                "raise SystemExit(hs.main(['--', 'true']))")
        subprocess.run([sys.executable, "-c", code, str(TOOL)], env=self.env, check=True, timeout=10)
        self.assertTrue(self.wait_for(lambda: not self.held(), timeout=2))


class WidthTest(Fixture):
    """A slot stands for SLOT_WIDTH CPUs, and the admitted command is told so through its environment."""

    SHOW = ("sh", "-c", 'echo "${PYTEST_XDIST_AUTO_NUM_WORKERS-unset} ${PYTHON_CPU_COUNT-unset}"')
    WIDTH = f"{hs.SLOT_WIDTH} {hs.SLOT_WIDTH}\n"

    def test_an_admitted_command_is_told_the_width(self):
        rc, out, err = self.finish(self.start("--", *self.SHOW))
        self.assertEqual((rc, out), (0, self.WIDTH), err)

    def test_what_the_caller_set_stays(self):
        rc, out, err = self.finish(self.start("--", *self.SHOW, PYTEST_XDIST_AUTO_NUM_WORKERS="8"))
        self.assertEqual((rc, out), (0, f"8 {hs.SLOT_WIDTH}\n"), err)
        # an empty value is the caller's way to say: the machine's count
        rc, out, err = self.finish(self.start("--", *self.SHOW, PYTEST_XDIST_AUTO_NUM_WORKERS="",
                                              PYTHON_CPU_COUNT=""))
        self.assertEqual((rc, out), (0, " \n"), err)

    def test_an_exclusive_run_is_one_slot_wide_too(self):
        self.env["HEAVY_SLOTS"] = "2"
        rc, out, err = self.finish(self.start("--exclusive", "--", *self.SHOW))
        self.assertEqual((rc, out), (0, self.WIDTH), err)

    def test_a_nested_call_keeps_what_the_outer_admission_decided(self):
        nested = (sys.executable, str(BIN), "--max-wait", "0.5", "--", *self.SHOW)
        for outer in ([], ["--exclusive"]):
            rc, out, err = self.finish(self.start(*outer, "--", *nested))
            self.assertEqual((rc, out), (0, self.WIDTH), err)
        # the nested call itself sets nothing: what the outer command took out stays out
        rc, out, err = self.finish(self.start(
            "--", "env", "-u", "PYTEST_XDIST_AUTO_NUM_WORKERS", "-u", "PYTHON_CPU_COUNT", *nested))
        self.assertEqual((rc, out), (0, "unset unset\n"), err)

    def test_a_lane_in_front_of_the_pool_gives_the_same_width(self):
        lane = self.tmp / "lane"
        rc, out, err = self.finish(self.start(
            "--dir", str(lane), "--slots", "1", "--", sys.executable, str(BIN), "--", *self.SHOW))
        self.assertEqual((rc, out), (0, self.WIDTH), err)
        self.assertTrue((lane / "slot-0.lock").is_file() and (self.dir / "slot-0.lock").is_file())

    def test_a_command_without_a_slot_is_not_narrowed(self):
        blocker = self.tmp / "file"
        blocker.touch()
        rc, out, err = self.finish(self.start("--dir", str(blocker / "slots"), "--", *self.SHOW))
        self.assertEqual((rc, out), (0, "unset unset\n"), err)
        self.assertIn("running WITHOUT a slot", err)

    @unittest.skipUnless(sys.version_info >= (3, 13), "PYTHON_CPU_COUNT needs Python 3.13")
    def test_python_in_the_slot_counts_the_width(self):
        code = "import os; print(os.cpu_count(), os.process_cpu_count())"
        rc, out, err = self.finish(self.start("--", sys.executable, "-c", code))
        self.assertEqual((rc, out), (0, self.WIDTH), err)

    def test_heavy_slot_itself_counts_the_machine(self):
        # Inside a slot a nested call and --status still see the machine: the default load threshold
        # must not shrink to the slot's width.
        machine = os.sysconf("SC_NPROCESSORS_ONLN")
        self.env.pop("HEAVY_SLOT_MAX_LOAD")
        rc, out, err = self.finish(self.start(
            "--", sys.executable, str(BIN), "--status", "--json"))
        snap = json.loads(out)
        self.assertEqual((rc, snap["cores"], snap["max_load"]), (0, machine, max(1, machine - hs.SLOT_WIDTH)), err)

    def test_cores_falls_back_to_pythons_count(self):
        with mock.patch.object(hs.os, "sysconf", side_effect=ValueError("unknown name")), \
                mock.patch.object(hs.os, "cpu_count", return_value=6):
            self.assertEqual(hs.cores(), 6)
        with mock.patch.object(hs.os, "sysconf", return_value=-1), \
                mock.patch.object(hs.os, "cpu_count", return_value=None):
            self.assertEqual(hs.cores(), 1)


class LogTest(Fixture):
    """The admission log ``log/<day>.jsonl`` and ``--stats`` (owner 2026-12-09: too many heavy test runs;
    the log shows who started how many and how long they waited)."""

    def setUp(self):
        super().setUp()
        self.env["AGENT_RUN_NAME"] = ""  # the suite may itself run inside an agent-run worker
        self.folder = self.dir / hs.LOG

    def start(self, *args, new_group=True, **env):
        # In its own process group: the log writer is detached, but it stays in the caller's group,
        # and an empty group says that it is done.
        return super().start(*args, new_group=new_group, **env)

    def finish(self, p, timeout=30):
        result = super().finish(p, timeout)
        self.assertTrue(self.settled(p.pid), "the log writer is still running")
        # The process that waits for the command's end has a session of its own (leave_group): an
        # empty group does not say that it is done, its end line does.
        self.wait_for(self.every_admission_ended, 5.0)
        return result

    def every_admission_ended(self):
        events = []
        for path in sorted(self.folder.glob("*.jsonl")):
            if not path.is_file():
                continue
            for line in path.read_text(errors="replace").splitlines():
                # a test may have written lines of its own: count what reads as a record
                for piece in line.split('{"cmd"')[1:]:
                    try:
                        events.append(json.loads('{"cmd"' + piece)["event"])
                    except (ValueError, KeyError, TypeError):
                        pass
        return events.count("end") >= events.count("start")

    @staticmethod
    def settled(group, timeout=15.0):
        """True once no process is left in the process group (the log writer has ended)."""
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            try:
                os.killpg(group, 0)
            except ProcessLookupError:
                return True
            except PermissionError:
                pass
            time.sleep(0.005)
        return False

    def end_group(self, group):
        try:
            os.killpg(group, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        self.settled(group)

    def start_changed(self, change, *args):
        """heavy-slot in its own process group, after the Python lines ``change`` were run on its module
        ``hs`` (``sys.argv[2]`` is a file for the test)."""
        mark = self.tmp / f"mark-{len(self.procs)}"
        code = ("import os, sys, time\n"
                "sys.path.insert(0, sys.argv[1])\n"
                "import heavy_slot as hs\n"
                f"{change}"
                "raise SystemExit(hs.main(sys.argv[3:]))\n")
        p = subprocess.Popen([sys.executable, "-c", code, str(TOOL), str(mark), *args], env=self.env,
                             stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                             process_group=0)
        self.procs.append(p)
        self.addCleanup(self.end_group, p.pid)
        return p, mark

    def start_with_a_log_that_hangs(self, *args, limit=60):
        """heavy-slot with a log write that never returns. Returns the process and a function that waits
        for the writer and gives its pid."""
        # Two processes can come here at the same moment (the writer of the admission's line and the
        # one of the end line of a command that is done at once): each prepares the mark under its own name.
        p, mark = self.start_changed("def hang(*args):\n"
                                     "    new = f'{sys.argv[2]}.{os.getpid()}'\n"
                                     "    with open(new, 'w') as mark:\n"
                                     "        mark.write(str(os.getpid()))\n"
                                     "    os.rename(new, sys.argv[2])\n"
                                     "    time.sleep(120)\n"
                                     "hs.write_line = hang\n"
                                     f"hs.LOG_WRITER_LIMIT = {limit}\n", *args)

        def writer():
            self.assertTrue(self.wait_for(mark.exists), "no log writer was started")
            return int(mark.read_text())
        return p, writer

    def lines(self):
        return [json.loads(line) for path in sorted(self.folder.glob("*.jsonl")) if path.is_file()
                for line in path.read_text().splitlines()]  # JSON Lines: every line is a record

    def records(self):
        """The lines of admissions and give-ups."""
        return [record for record in self.lines() if record["event"] != "end"]

    def ends(self):
        """The lines that close an admission."""
        return [record for record in self.lines() if record["event"] == "end"]

    def admitted(self, count=1):
        """Wait for ``count`` admission lines. The process that waits for the command's end was started
        beside the writer of that line and lets the polite signals pass like it."""
        self.assertTrue(self.wait_for(lambda: len(self.records()) == count), self.lines())

    @staticmethod
    def day(back=0):
        return (datetime.date.today() - datetime.timedelta(days=back)).isoformat()

    def write_day(self, back, *records):
        self.folder.mkdir(parents=True, exist_ok=True)
        lines = [r if isinstance(r, str) else json.dumps(r) for r in records]
        (self.folder / f"{self.day(back)}.jsonl").write_text("".join(line + "\n" for line in lines))

    @macos_log
    def test_admission_writes_one_private_line(self):
        p = self.start("--label", "gate", "--", "env", "TOKEN=hunter2", "sh", "-c", "echo ran",
                       AGENT_RUN_NAME="demo-run")
        rc, out, err = self.finish(p)
        self.assertEqual((rc, out, err), (0, "ran\n", ""))
        [record] = self.records()
        self.assertEqual({k: record[k] for k in ("event", "slot", "label", "cmd", "run", "exclusive", "cwd", "pid")},
                         {"event": "start", "slot": "slot-0.lock", "label": "gate", "run": "demo-run",
                          "cmd": "env TOKEN=... sh -c echo ran", "exclusive": False, "cwd": os.getcwd(),
                          "pid": p.pid})
        self.assertEqual(record["t"][:10], self.day())
        self.assertLess(record["waited_s"], 5)
        [path] = self.folder.iterdir()
        self.assertNotIn("hunter2", path.read_text())
        # two lines: the admission and its end
        self.assertEqual((path.read_text()[0], path.read_text().count("\n")), ("{", 2))
        self.assertEqual(stat.S_IMODE(self.folder.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        # the log folder is no part of the pool's status
        self.assert_freed()
        self.assertEqual(self.status_of(self.start("--status"))[1], "slot-0.lock\tfree\n")

    @macos_log
    def test_every_admission_appends(self):
        for word in ("one", "two", "three"):
            self.assertEqual(self.finish(self.start("--", "echo", word))[0], 0)
        self.assertEqual([r["cmd"] for r in self.records()], ["echo one", "echo two", "echo three"])

    @macos_log
    def test_wait_is_logged_and_the_waiting_message_explains_time_limits(self):
        release = self.hold_releasable()
        p = self.start("--max-wait", "30", "--", "true")
        self.assertTrue(self.wait_for(lambda: self.waiting(p)))
        hint = p.stderr.readline()  # the line right after the one waiting() consumed
        time.sleep(0.4)
        release()
        rc, _, err = self.finish(p)
        self.assertEqual(rc, 0, err)
        self.assertTrue(hint.startswith("heavy-slot: 0 other caller(s) waiting. The wait counts against every "
                                        "time limit around this call"), hint)
        self.assertIn("(heavy-slot -- timeout SECONDS COMMAND)", hint)
        [record] = self.records()
        self.assertGreaterEqual(record["waited_s"], 0.4)
        # the wait counts for the reason that held it back: the only slot was taken
        self.assertEqual(sorted(record["waited_by"]), ["exclusive", "load", "slots"])
        self.assertGreaterEqual(record["waited_by"]["slots"], 0.3)
        self.assertEqual((record["waited_by"]["load"], record["waited_by"]["exclusive"]), (0, 0))
        self.assertLessEqual(sum(record["waited_by"].values()), record["waited_s"] + 0.1)

    @macos_log
    def test_two_admissions_after_a_wait_write_two_lines(self):
        release = self.hold_releasable()
        first = self.start("--max-wait", "30", "--", "true")
        self.assertTrue(self.wait_for(lambda: len(hs.waiters(self.dir)) == 1))
        second = self.start("--max-wait", "30", "--", "true")
        self.assertTrue(self.wait_for(lambda: len(hs.waiters(self.dir)) == 2))
        release()
        errs = [self.finish(p)[2] for p in (first, second)]
        self.assertIn("0 other caller(s) waiting", errs[0])
        self.assertIn("1 other caller(s) waiting", errs[1])
        self.assertEqual(len(self.records()), 2)

    @macos_log
    def test_give_up_is_logged(self):
        self.hold()
        rc, _, _ = self.finish(self.start("--max-wait", "0.3", "--", "echo", "ran"))
        self.assertEqual(rc, hs.EX_TEMPFAIL)
        [record] = self.records()
        self.assertEqual((record["event"], record["cmd"], record["label"]), ("gave_up", "echo ran", "echo"))
        self.assertGreaterEqual(record["waited_s"], 0.3)
        self.assertGreaterEqual(record["waited_by"]["slots"], 0.2)
        self.assertEqual(record["waited_by"]["load"], 0)
        self.assertNotIn("slot", record)

    @macos_log
    def test_wait_for_the_load_gate_is_logged_as_load(self):
        self.env["HEAVY_SLOTS"] = "2"
        self.hold("slot-0.lock")
        rc, _, _ = self.finish(self.start("--max-load", "0.000001", "--max-wait", "0.3", "--", "true"))
        self.assertEqual(rc, hs.EX_TEMPFAIL)
        [record] = self.records()
        self.assertGreaterEqual(record["waited_by"]["load"], 0.2)
        self.assertEqual((record["waited_by"]["slots"], record["waited_by"]["exclusive"]), (0, 0))

    @macos_log
    def test_exclusive_admission_is_marked(self):
        self.assertEqual(self.finish(self.start("--exclusive", "--", "true"))[0], 0)
        [record] = self.records()
        self.assertEqual((record["exclusive"], record["label"]), (True, "true [exclusive]"))

    @macos_log
    def test_nested_call_of_the_same_pool_is_no_second_admission(self):
        inner = f"{sys.executable} {BIN} -- echo inner"
        rc, out, err = self.finish(self.start("--", "sh", "-c", inner))
        self.assertEqual((rc, out), (0, "inner\n"), err)
        self.assertEqual([r["label"] for r in self.records()], ["sh"])

    @macos_log
    def test_the_end_of_the_command_is_logged(self):
        p = self.start("--label", "gate", "--", "sh", "-c", "sleep 0.5; exit 3", AGENT_RUN_NAME="demo-run")
        self.assertEqual(self.finish(p)[0], 3)
        [start], [end] = self.records(), self.ends()
        # the admission's own fields again, so that the line stands for itself
        self.assertEqual(end, dict(start, event="end", started=start["t"], t=end["t"], held_s=end["held_s"]))
        self.assertTrue(0.5 <= end["held_s"] < 10, end)
        self.assertGreaterEqual(end["t"], start["t"])
        self.assertEqual(len(self.lines()), 2)

    @macos_log
    def test_a_command_that_is_cut_off_gets_its_end_line(self):
        # What ends a process group politely reaches the log's processes too, they are in the command's
        # group. They let that pass, and the one that waits goes when the command has gone. The command
        # sets the default itself (a test run that was started in the background has inherited "ignore"
        # for SIGINT and SIGQUIT, and Python has a handler of its own for SIGINT) and says when it has.
        for count, name in enumerate(hs.GROUP_SIGNALS, 1):
            with self.subTest(name):
                number = int(getattr(signal, name))
                ready = self.tmp / f"ready-{name}"
                code = (f"import signal, sys, time; signal.signal({number}, signal.SIG_DFL); "
                        "open(sys.argv[1], 'w').close(); time.sleep(30)")
                p = self.start("--", sys.executable, "-c", code, str(ready))
                self.admitted(count)
                self.assertTrue(self.wait_for(ready.exists), "the command did not start")
                os.killpg(p.pid, number)
                self.assertEqual(self.finish(p)[0], -number)
                self.assertEqual(len(self.ends()), count)
        self.assertEqual([end["pid"] for end in self.ends()], [start["pid"] for start in self.records()])

    @macos_log
    def test_a_kill_of_the_command_alone_or_of_its_whole_group_is_logged(self):
        p = self.start("--", "sleep", "30")
        self.admitted()
        os.kill(p.pid, signal.SIGKILL)
        self.assertEqual(self.finish(p)[0], -signal.SIGKILL)  # finish(): no process is left in the group
        [end] = self.ends()
        self.assertEqual(end["pid"], p.pid)
        p = self.start("--", "sleep", "30")
        self.admitted(2)
        os.killpg(p.pid, signal.SIGKILL)
        self.assertEqual(self.finish(p)[0], -signal.SIGKILL)
        # the process that waits for the end has a session of its own: the group kill missed it
        self.assertTrue(self.wait_for(lambda: len(self.ends()) == 2), self.ends())
        self.assertEqual([e["pid"] for e in self.ends()], [s["pid"] for s in self.records()])

    @macos_log
    def test_only_an_admission_gets_an_end_line(self):
        self.hold()
        self.assertEqual(self.finish(self.start("--max-wait", "0.3", "--", "true"))[0], hs.EX_TEMPFAIL)
        self.assertEqual(([record["event"] for record in self.records()], self.ends()), (["gave_up"], []))

    @macos_log
    def test_nested_call_and_exclusive_run_have_one_end_each(self):
        inner = f"{sys.executable} {BIN} -- echo inner"
        self.assertEqual(self.finish(self.start("--", "sh", "-c", inner))[0], 0)
        self.assertEqual(self.finish(self.start("--exclusive", "--", "true"))[0], 0)
        self.assertEqual([(end["label"], end["exclusive"]) for end in self.ends()],
                         [("sh", False), ("true [exclusive]", True)])

    @macos_log
    def test_a_command_that_cannot_be_started_is_closed_too(self):
        rc, _, err = self.finish(self.start("--", str(self.tmp / "nope")))
        self.assertEqual(rc, hs.EX_NOEXEC, err)
        [end] = self.ends()
        self.assertLess(end["held_s"], 5)

    @macos_log
    def test_the_writers_time_limit_is_for_a_line_and_not_for_the_command(self):
        p, _ = self.start_changed("hs.LOG_WRITER_LIMIT = 1\n", "--", "sleep", "2.5")
        self.assertEqual(self.finish(p)[0], 0)
        [end] = self.ends()
        self.assertGreaterEqual(end["held_s"], 2.5)

    STALL = ("write = hs.write_line\n"
             "def stalls(directory, pool, day, line):\n"
             "    if b'\"event\": \"%s\"' in line:\n"
             "        open(sys.argv[2], 'w').close()\n"
             "        time.sleep(%d)\n"
             "    return write(directory, pool, day, line)\n"
             "hs.write_line = stalls\n")  # the write of one kind of line takes that many seconds longer

    @macos_log
    def test_an_end_line_that_hangs_holds_up_nothing(self):
        p, mark = self.start_changed(self.STALL % ("end", 120) + "hs.LOG_WRITER_LIMIT = 2\n", "--", "echo", "ran")
        # This returns although the write never does: the writer keeps none of the caller's pipes.
        self.assertEqual(Fixture.finish(self, p, timeout=20), (0, "ran\n", ""))
        self.assertTrue(self.wait_for(mark.exists), "the end line was not tried")
        self.assertTrue(self.settled(p.pid))  # the alarm, two minutes before the write would return
        self.assertEqual((len(self.records()), self.ends()), (1, []))

    @macos_log
    def test_a_start_line_that_is_slow_to_write_does_not_stretch_the_end(self):
        # The end is watched by a process of its own: three seconds of writing the admission's line are
        # no part of the half second the command ran, and the end line does not wait for them.
        p, _ = self.start_changed(self.STALL % ("start", 3), "--", "sleep", "0.5")
        self.assertEqual(self.finish(p)[0], 0)
        self.assertEqual([record["event"] for record in self.lines()], ["end", "start"])
        self.assertLess(self.ends()[0]["held_s"], 2.5)

    @macos_log
    def test_a_cut_off_while_the_start_line_is_written_keeps_both_lines(self):
        code = "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_DFL); time.sleep(30)"
        p, mark = self.start_changed(self.STALL % ("start", 2), "--", sys.executable, "-c", code)
        self.assertTrue(self.wait_for(mark.exists), "the start line was not tried")
        self.assertEqual(self.lines(), [])  # still being written
        os.killpg(p.pid, signal.SIGTERM)
        self.assertEqual(self.finish(p)[0], -signal.SIGTERM)
        self.assertEqual(sorted(record["event"] for record in self.lines()), ["end", "start"])

    WHERE = ("wait = hs.await_end\n"
             "def marked(pid):\n"
             "    with open(sys.argv[2] + '.new', 'w') as mark:\n"
             "        mark.write(os.getcwd())\n"
             "    os.rename(sys.argv[2] + '.new', sys.argv[2])\n"
             "    return wait(pid)\n"
             "hs.await_end = marked\n")  # the mark says in which folder the process waits for the command

    @macos_log
    def test_the_process_that_waits_leaves_the_callers_folder(self):
        # It may wait for hours: it keeps no folder or volume busy that the command itself has left.
        home = self.tmp / "home"
        home.mkdir()
        p, mark = self.start_changed(f"os.chdir({str(home)!r})\n" + self.WHERE, "--", "true")
        self.assertEqual(self.finish(p)[0], 0)
        [end] = self.ends()
        self.assertEqual((mark.read_text(), end["cwd"]), ("/", os.path.realpath(home)))

    @macos_log
    def test_a_pool_given_by_a_relative_path_gets_both_lines(self):
        # ... unless the pool is found from that folder: then both detached processes stay in it.
        home = self.tmp / "home"
        home.mkdir()
        p, mark = self.start_changed(f"os.chdir({str(home)!r})\n" + self.WHERE, "--dir", "slots", "--", "true")
        self.assertEqual(self.finish(p)[0], 0)
        self.folder = home / "slots" / hs.LOG
        self.wait_for(self.every_admission_ended)  # the end line comes from outside the group
        self.assertEqual(sorted(record["event"] for record in self.lines()), ["end", "start"])
        self.assertEqual(mark.read_text(), os.path.realpath(home))

    @macos_log
    def test_await_end(self):
        def waited(pid):
            signal.alarm(20)  # ends the test run when the wait does not return
            try:
                began = time.monotonic()
                hs.await_end(pid)
                return time.monotonic() - began
            finally:
                signal.alarm(0)

        child = os.fork()
        if child == 0:
            time.sleep(0.5)
            os._exit(0)
        self.assertGreaterEqual(waited(child), 0.4)
        self.assertLess(waited(child), 0.4)  # ended, and its parent has not asked for it yet
        os.waitpid(child, 0)
        self.assertLess(waited(child), 0.4)  # no such process

    def test_end_line(self):
        day, line = hs.end_line(b'{"t": "2026-12-09T18:00:00+0100", "event": "start", "pid": 5, "cmd": "x"}\n', 12.34)
        record = json.loads(line)
        self.assertEqual(day, record["t"][:10])
        self.assertEqual({key: value for key, value in record.items() if key != "t"},
                         {"event": "end", "pid": 5, "cmd": "x", "started": "2026-12-09T18:00:00+0100", "held_s": 12.3})
        self.assertTrue(line.endswith(b"}\n") and line.count(b"\n") == 1)

    def test_unusable_log_never_stops_the_command(self):
        elsewhere = self.tmp / "elsewhere"
        elsewhere.mkdir()
        target = self.tmp / "target"
        target.write_text("")
        today = f"{self.day()}.jsonl"

        def a_file(folder):
            folder.write_text("mine\n")

        def a_link_to_a_folder(folder):
            folder.symlink_to(elsewhere)

        def a_fifo_for_today(folder):
            folder.mkdir()
            os.mkfifo(folder / today)

        def a_link_for_today(folder):
            folder.mkdir()
            (folder / today).symlink_to(target)

        def a_read_only_folder(folder):
            folder.mkdir(mode=0o500)

        def a_folder_open_to_others(folder):
            folder.mkdir()
            os.chmod(folder, 0o750)

        def a_day_file_open_to_others(folder):
            folder.mkdir(mode=0o700)
            (folder / today).write_text("")
            os.chmod(folder / today, 0o604)

        def a_day_file_with_a_second_link(folder):
            folder.mkdir(mode=0o700)
            (folder / today).write_text("")
            os.chmod(folder / today, 0o600)
            os.link(folder / today, folder / "second-name")

        def a_folder_for_today(folder):
            folder.mkdir(mode=0o700)
            (folder / today).mkdir()

        def a_folder_with_an_acl(folder):  # mode 700, and still open to everyone
            folder.mkdir(mode=0o700)
            subprocess.run(["/bin/chmod", "+a", "everyone allow list,search,read,file_inherit", str(folder)],
                           check=True)

        def a_day_file_with_an_acl(folder):
            folder.mkdir(mode=0o700)
            (folder / today).write_text("")
            os.chmod(folder / today, 0o600)
            subprocess.run(["/bin/chmod", "+a", "everyone allow read", str(folder / today)], check=True)

        def state(pool):
            return {str(path.relative_to(pool)): path.read_bytes() if path.is_file() and not path.is_symlink()
                    else None for path in pool.rglob("*")}

        cases = [a_file, a_link_to_a_folder, a_fifo_for_today, a_link_for_today, a_read_only_folder,
                 a_folder_open_to_others, a_day_file_open_to_others, a_day_file_with_a_second_link,
                 a_folder_for_today]
        if sys.platform == "darwin":
            cases += [a_folder_with_an_acl, a_day_file_with_an_acl]
        for prepare in cases:
            with self.subTest(prepare.__name__):
                pool = self.tmp / prepare.__name__
                pool.mkdir()
                prepare(pool / hs.LOG)
                before = state(pool)
                rc, out, err = self.finish(self.start("--dir", str(pool), "--", "echo", "ran"), timeout=10)
                self.assertEqual((rc, out, err), (0, "ran\n", ""))
                after = state(pool)
                self.assertIn(b"echo", after.pop("slot-0.lock"))  # the holder line, nothing else is new
                self.assertEqual(after, before)
                self.assertEqual(list(elsewhere.iterdir()), [])
                self.assertEqual(target.read_text(), "")

    @macos_log
    def test_file_size_limit_costs_the_line_and_never_the_command(self):
        # With a file size limit of 0 the write of the line fails: the writer is a copy of a Python
        # process, which ignores SIGXFSZ (heavy-slot restores the default only when it becomes the
        # command).
        self.folder.mkdir(parents=True, mode=0o700)
        limited = f'ulimit -f 0; exec "{sys.executable}" "{BIN}" -- sh -c "echo ran"'
        for _ in range(2):
            p = subprocess.Popen(["sh", "-c", limited], env=self.env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, text=True, process_group=0)
            self.procs.append(p)
            rc, out, err = self.finish(p)
            self.assertEqual((rc, out), (0, "ran\n"), err)
            self.assertEqual([(path.name, path.read_text()) for path in self.folder.iterdir()],
                             [(f"{self.day()}.jsonl", "")])

    @macos_log
    def test_log_that_hangs_holds_up_nothing(self):
        # The command asks for its children: neither the writer nor the process that started it is one.
        p, writer = self.start_with_a_log_that_hangs("--", sys.executable, "-c", self.CHILDREN)
        # This returns although the write never does: the writer keeps none of the caller's pipes.
        self.assertEqual(Fixture.finish(self, p, timeout=20), (0, "no child\n", ""))
        self.assertTrue(hs.pid_alive(writer()))
        self.assertFalse(self.settled(p.pid, timeout=0.2))  # in the caller's group: ending the group ends it
        # It holds no slot either: the pool is free, and the next command runs.
        self.assert_freed()
        self.assertEqual(self.status_of(self.start("--status"))[1], "slot-0.lock\tfree\n")
        self.assertEqual(self.finish(self.start("--", "echo", "next")), (0, "next\n", ""))
        self.assertEqual([record["cmd"] for record in self.records()], ["echo next"])

    @macos_log
    def test_give_up_does_not_wait_for_the_log(self):
        self.hold()
        p, writer = self.start_with_a_log_that_hangs("--max-wait", "0.3", "--", "echo", "ran")
        rc, out, err = Fixture.finish(self, p, timeout=20)
        self.assertEqual((rc, out), (hs.EX_TEMPFAIL, ""), err)
        self.assertTrue(hs.pid_alive(writer()))

    @macos_log
    def test_log_writer_ends_itself_after_its_limit(self):
        p, writer = self.start_with_a_log_that_hangs("--", "true", limit=2)
        self.assertEqual(Fixture.finish(self, p, timeout=20)[0], 0)
        writer()
        self.assertTrue(self.settled(p.pid))  # two minutes before the write would return

    @macos_log
    def test_writer_that_cannot_list_its_descriptors_is_not_started(self):
        # Without the list nobody can say that every inherited descriptor is closed (a full descriptor
        # table, no /dev/fd): then nothing is started, and so there is no line.
        p, _ = self.start_changed("real = os.listdir\n"
                                  "def no_list(path='.'):\n"
                                  "    if path == '/dev/fd':\n"
                                  "        raise OSError(24, 'Too many open files')\n"
                                  "    return real(path)\n"
                                  "os.listdir = no_list\n", "--", "echo", "ran")
        self.assertEqual(self.finish(p), (0, "ran\n", ""))
        self.assertFalse(self.folder.exists())

    CHILDREN = ("import os\ntry:\n    os.waitpid(-1, os.WNOHANG)\n    print('a child')\n"
                "except ChildProcessError:\n    print('no child')\n")  # a command that asks for its children

    def test_no_log_outside_macos(self):
        # On macOS an orphan belongs to launchd. Elsewhere it can come back to the caller and be a child
        # of the command (process 1 of a container, a Linux child subreaper), so heavy-slot starts
        # nothing there and writes no log. On macOS the test tells heavy-slot that it runs on Linux.
        p, mark = self.start_changed("sys.platform = 'linux'\n"
                                     "fork = os.fork\n"
                                     "def marked():\n"
                                     "    open(sys.argv[2], 'w').close()\n"
                                     "    return fork()\n"
                                     "os.fork = marked\n", "--", sys.executable, "-c", self.CHILDREN)
        self.assertEqual(self.finish(p), (0, "no child\n", ""))
        self.assertFalse(mark.exists())
        self.assertFalse(self.folder.exists())

    def test_writers_that_create_the_day_file_together_all_get_their_line(self):
        # macOS tells all but one of several processes that create one file below a folder descriptor
        # at the same moment that there is no such file (seen on macOS 27.2 on both hosts: 241 and 544
        # of 2400 opens by eight processes at a time). The first admissions of a day can meet like that.
        code = ("import os, sys\n"
                "from pathlib import Path\n"
                "sys.path.insert(0, sys.argv[1])\n"
                "import heavy_slot as hs\n"
                "for trial in range(25):\n"
                "    pool = Path(sys.argv[2]) / f'pool-{trial}'\n"
                "    pool.mkdir()\n"
                "    gate, opener = os.pipe()\n"
                "    writers = []\n"
                "    for number in range(8):\n"
                "        writer = os.fork()\n"
                "        if writer == 0:\n"
                "            try:\n"
                "                os.close(opener)\n"
                "                os.read(gate, 1)  # all of them go on when the parent closes its end\n"
                "                hs.write_line(pool, os.stat(pool), '2026-01-01', b'{}\\n')\n"
                "            finally:\n"
                "                os._exit(0)\n"
                "        writers.append(writer)\n"
                "    os.close(gate)\n"
                "    os.close(opener)\n"
                "    for writer in writers:\n"
                "        os.waitpid(writer, 0)\n"
                "    print(len((pool / hs.LOG / '2026-01-01.jsonl').read_bytes().splitlines()))\n")
        out = subprocess.run([sys.executable, "-c", code, str(TOOL), str(self.tmp)], env=self.env,
                             stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)
        self.assertEqual((out.returncode, out.stdout.split(), out.stderr), (0, ["8"] * 25, ""))
        # The same without any luck in the timing: "no such file" once, and the line is there ...
        self.dir.mkdir(parents=True)
        real = os.open
        refused = []

        def no_day_file(path, flags, mode=0o777, *, dir_fd=None):
            if str(path).endswith(".jsonl") and len(refused) < refusals:
                refused.append(path)
                raise FileNotFoundError(errno.ENOENT, "No such file or directory")
            return real(path, flags, mode, dir_fd=dir_fd)

        refusals = 1
        with mock.patch.object(os, "open", side_effect=no_day_file):
            hs.write_line(self.dir, os.stat(self.dir), self.day(), b"{}\n")
        self.assertEqual(len(refused), 1)
        self.assertEqual((self.folder / f"{self.day()}.jsonl").read_bytes(), b"{}\n")
        # ... twice (the folder is gone): no second line, nothing is raised, and there is no third try.
        refusals = 3
        with mock.patch.object(os, "open", side_effect=no_day_file):
            hs.write_line(self.dir, os.stat(self.dir), self.day(), b"{}\n")
        self.assertEqual(len(refused), 3)
        self.assertEqual((self.folder / f"{self.day()}.jsonl").read_bytes(), b"{}\n")

    @macos_log
    def test_line_goes_to_the_pool_of_the_admission_or_nowhere(self):
        # The writer finds the pool by its path, some milliseconds after the admission. A pool path
        # through a symlink is fine (the line is in the pool the link names) ...
        first, second = self.tmp / "first", self.tmp / "second"
        first.mkdir()
        second.mkdir()
        self.dir.symlink_to(first)
        self.assertEqual(self.finish(self.start("--", "echo", "ran")), (0, "ran\n", ""))
        self.assertEqual([record["cmd"] for record in self.records()], ["echo ran"])
        self.assertEqual([path.name for path in (first / hs.LOG).iterdir()], [f"{self.day()}.jsonl"])
        # ... and when the link names another directory by the time the writer comes (here: as soon as
        # the first child is there), nothing is created or written, in neither of the two.
        p, mark = self.start_changed("detach = hs.detach\n"
                                     "def repoint(locks):\n"
                                     "    os.symlink(sys.argv[2] + '.pool', sys.argv[2])\n"
                                     "    os.replace(sys.argv[2], os.environ['HEAVY_SLOT_DIR'])\n"
                                     "    detach(locks)\n"
                                     "hs.detach = repoint\n", "--", "echo", "ran")
        Path(f"{mark}.pool").symlink_to(second)
        self.assertEqual(self.finish(p), (0, "ran\n", ""))
        self.assertEqual(os.path.realpath(self.dir), os.path.realpath(second))
        self.assertEqual(list(second.iterdir()), [])
        day_file = first / hs.LOG / f"{self.day()}.jsonl"
        # still the two lines of before (admission and end): the end line goes nowhere either
        self.assertEqual(len(day_file.read_text().splitlines()), 2)

    @macos_log
    def test_nothing_in_the_log_folder_is_ever_removed(self):
        # heavy-slot appends to the day's file and touches nothing else: old days stay until the user
        # removes them.
        self.folder.mkdir(parents=True, mode=0o700)
        names = {"1999-01-01.jsonl", f"{self.day(400)}.jsonl", f"{self.day(1)}.jsonl", "notes"}
        for name in names:
            (self.folder / name).write_text("kept\n")
        self.assertEqual(self.finish(self.start("--", "true"))[0], 0)
        self.assertEqual({path.name: path.read_text() for path in self.folder.iterdir() if path.name in names},
                         dict.fromkeys(names, "kept\n"))
        self.assertEqual({path.name for path in self.folder.iterdir()}, names | {f"{self.day()}.jsonl"})

    @macos_log
    def test_no_process_for_the_writer_costs_the_line_and_nothing_else(self):
        # The caller forks once, its first child once more for the writer: that one fails (EAGAIN).
        p, _ = self.start_changed("import errno\n"
                                  "fork, forks = os.fork, []\n"
                                  "def second_fails():\n"
                                  "    forks.append(1)\n"
                                  "    if len(forks) == 2:\n"
                                  "        raise OSError(errno.EAGAIN, 'no more processes')\n"
                                  "    return fork()\n"
                                  "os.fork = second_fails\n", "--", "echo", "ran")
        self.assertEqual(self.finish(p), (0, "ran\n", ""))
        self.assertFalse(self.folder.exists())

    @macos_log
    def test_no_process_or_no_record_means_no_line(self):
        self.dir.mkdir(parents=True)
        with mock.patch.object(os, "fork", side_effect=OSError(errno.EAGAIN, "no more processes")) as fork:
            hs.note(self.dir, "start", slot="slot-0.lock")
        self.assertEqual(fork.call_count, 1)
        # nothing that goes wrong with the record may stop the command, whatever its kind
        with mock.patch.object(hs, "record_line", side_effect=TypeError("no record")), \
                mock.patch.object(os, "fork") as fork:
            hs.note(self.dir, "start", slot="slot-0.lock")
        fork.assert_not_called()
        self.assertEqual(list(self.dir.iterdir()), [])

    @macos_log
    def test_record_after_a_cut_short_one_stays_readable(self):
        # A short write (disk full) leaves a record without its newline, and the next admission's
        # record follows on the same line: --stats counts every whole record of that line, the cut
        # one too when only its newline is missing.
        whole = json.dumps({"event": "start", "run": "first"})
        for name, cut, counted in (("in-the-middle", '{"event": "start", "run": "cut sh', {"next": 1}),
                                   ("before-the-newline", whole, {"first": 1, "next": 1}),
                                   ("many-cut-starts", '{"' * 2000, {"next": 1})):
            with self.subTest(name):
                pool = self.tmp / name
                (pool / hs.LOG).mkdir(parents=True, mode=0o700)
                path = pool / hs.LOG / f"{self.day()}.jsonl"
                path.write_text(cut)
                os.chmod(path, 0o600)
                p = self.start("--dir", str(pool), "--", "true", AGENT_RUN_NAME="next")
                self.assertEqual(self.finish(p)[0], 0)
                # the end line comes from a process outside the group (finish() waits for that only
                # in the default pool)
                self.wait_for(lambda: path.read_text().count("\n") >= 2)
                text = path.read_text()
                self.assertTrue(text.startswith(cut + "{") and text.count("\n") == 2, text)
                report = json.loads(self.finish(self.start("--dir", str(pool), "--stats", "--json"))[1])
                self.assertEqual(report["days"][0]["by_run"], counted)

    def test_salvage_reads_every_whole_record_of_a_line(self):
        self.assertEqual(hs.salvage('{"a": 1}{"b": 2}\n'), [{"a": 1}, {"b": 2}])
        self.assertEqual(hs.salvage('{"cut": "x{"b": 2}\n'), [{"b": 2}])
        self.assertEqual(hs.salvage('{"cut": "x{"b": 2}{"c": 3}{"cut\n'), [{"b": 2}, {"c": 3}])
        # any number of cut starts before a record, and a string that ends in `{` inside one
        self.assertEqual(hs.salvage('{"' * 50000 + '{"a": 1}\n'), [{"a": 1}])
        self.assertEqual(hs.salvage('{"cut{"cmd": "x {", "n": 1}\n'), [{"cmd": "x {", "n": 1}])
        for line in ("", "\n", "not json", '{"cut', '{"a": ' + "[" * 100000, '{"' * 50000):
            self.assertEqual(hs.salvage(line), [], line[:20])

    def test_salvage_finds_the_longest_record(self):
        # Every start is tried on RECORD_MAX characters: the longest record heavy-slot can write fits.
        wide = "\U0001f600"  # twelve characters in the file
        with mock.patch.object(os, "getcwd", return_value=wide * 500), \
                mock.patch.object(hs.socket, "gethostname", return_value=wide * 255), \
                mock.patch.dict(os.environ, {"AGENT_RUN_NAME": wide * 500}):
            _, line = hs.record_line("start", slot=f"slot-{hs.MAX_SLOTS - 1}.lock", waited_s=31536000.0,
                                     label=wide * 120, cmd=hs.shown_command([wide * 80] * 40), exclusive=True)
        text = hs.end_line(line, 366 * 86400.0)[1].decode("ascii")  # the end line is the longer of the two
        self.assertGreater(len(text), len(line))
        record = json.loads(text)
        self.assertEqual([len(record[key]) for key in ("cmd", "cwd", "host", "label", "run")],
                         [400, 400, 255, 120, 120])
        self.assertGreater(len(text), 12 * 1280)  # all but a few of those characters are wide
        self.assertLess(len(text), hs.RECORD_MAX // 2)
        self.assertEqual(hs.salvage('{"cut' + text), [record])

    def test_has_acl(self):
        path = self.tmp / "file"
        path.write_text("")

        def acl():
            fd = os.open(path, os.O_RDONLY)
            try:
                return hs.has_acl(fd)
            finally:
                os.close(fd)

        self.assertFalse(acl())
        if sys.platform != "darwin":
            self.assertFalse(hs.has_acl(-1))  # elsewhere the mode bits say it all
            return
        self.assertTrue(hs.has_acl(-1))  # no answer counts as an ACL
        mode = stat.S_IMODE(path.stat().st_mode)
        subprocess.run(["/bin/chmod", "+a", "everyone allow read", str(path)], check=True)
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), mode)  # the mode bits do not show it
        self.assertTrue(acl())
        with mock.patch.dict(sys.modules, {"ctypes": None}):  # the import fails: no answer either
            self.assertTrue(acl())

    def test_stats_sums_up_each_day(self):
        ws = "/Users/x/workspaces/ws-demo/repo"
        self.write_day(0, {"event": "start", "run": "a", "waited_s": 10,
                           "waited_by": {"load": 6, "slots": 4, "exclusive": 0}},
                       {"event": "start", "run": "a", "waited_s": 30},
                       {"event": "start", "run": "", "cwd": ws, "waited_s": 20.26},
                       {"event": "gave_up", "waited_s": 7200, "waited_by": {"slots": 3600, "exclusive": 3600, "x": 9}},
                       "not json", "[1]", '{"event": "start", "waited_s": 1e999}', {"event": "other"},
                       "[" * 100000,
                       # ended today: an hour and 50 minutes for a, half an hour for ws-demo, one without a time
                       {"event": "end", "run": "a", "waited_s": 10, "held_s": 3600},
                       {"event": "end", "run": "a", "waited_s": 30, "held_s": 3000.04},
                       {"event": "end", "run": "", "cwd": ws, "held_s": 1800}, {"event": "end", "held_s": "long"})
        self.write_day(1, {"event": "start", "run": "b", "cwd": "/tmp/x", "waited_s": 0},
                       {"event": "start", "run": "b", "waited_s": 20})
        self.write_day(2, {"event": "start", "run": "outside the window"})
        rc, out, err = self.finish(self.start("--stats", "2"))
        self.assertEqual((rc, err), (0, ""))
        # median and longest wait: of the admissions (0, 10, 20.26, 30 -> 15.13); waited_h: with the give-up
        self.assertEqual(out.splitlines(), [
            "day\truns\tgave_up\twait_median_s\twait_max_s\twaited_h\theld_h\tmost admissions\tmost slot time\t"
            "waited by reason",
            f"{self.day()}\t4\t1\t15\t30\t2.0\t2.3\ta 2, unknown 1, ws-demo 1\t"
            "a 1.8 h, ws-demo 0.5 h, unknown 0.0 h\tload 0.1 min, slots 60.1 min, exclusive 60.0 min, unknown 0.8 min",
            f"{self.day(1)}\t2\t0\t10\t20\t0.0\t0.0\tb 2\t\tunknown 0.3 min"])
        rc, out, err = self.finish(self.start("--stats", "2", "--json"))
        self.assertEqual((rc, err), (0, ""))
        report = json.loads(out)
        self.assertEqual(report["host"], hs.socket.gethostname().split(".")[0])
        self.assertEqual(report["days"][0], {"day": self.day(), "runs": 4, "gave_up": 1, "wait_median_s": 15.1,
                                             "wait_max_s": 30.0, "waited_s": 7260.3,
                                             "waited_by_s": {"load": 6.0, "slots": 3604.0, "exclusive": 3600.0,
                                                             "unknown": 50.3},
                                             "by_run": {"a": 2, "ws-demo": 1, "unknown": 1},
                                             "ended": 4, "held_s": 8400.0,
                                             "held_by_run": {"a": 6600.0, "ws-demo": 1800.0, "unknown": 0.0}})
        self.assertEqual((report["days"][1]["ended"], report["days"][1]["held_by_run"]), (0, {}))
        self.assertEqual(report["days"][1]["wait_median_s"], 10.0)
        self.assertEqual([row["day"] for row in report["days"]], [self.day(), self.day(1)])

    def test_stats_default_window_and_top_five(self):
        self.write_day(hs.DEFAULT_STATS_DAYS - 1, *({"event": "start", "run": f"r{k}"} for k in range(7)))
        self.write_day(hs.DEFAULT_STATS_DAYS, {"event": "start", "run": "too old"})
        rc, out, _ = self.finish(self.start("--stats"))
        self.assertEqual(rc, 0)
        [row] = out.splitlines()[1:]
        self.assertTrue(row.endswith("\tr0 1, r1 1, r2 1, r3 1, r4 1, +2 more\t\t-"), row)
        self.assertEqual(hs.top_five({f"r{k}": 3600.0 * k for k in range(7)}, lambda held: f"{held / 3600:.0f} h"),
                         "r6 6 h, r5 5 h, r4 4 h, r3 3 h, r2 2 h, +2 more")

    def test_stats_without_a_log_reads_nothing_and_creates_nothing(self):
        rc, out, err = self.finish(self.start("--stats"))
        self.assertEqual((rc, err, len(out.splitlines())), (0, "", 1))
        self.assertEqual(json.loads(self.finish(self.start("--stats", "--json"))[1])["days"], [])
        self.assertFalse(self.dir.exists())

    def test_stats_skips_a_day_that_is_no_regular_file(self):
        self.folder.mkdir(parents=True)
        os.mkfifo(self.folder / f"{self.day()}.jsonl")
        target = self.tmp / "target"
        target.write_text(json.dumps({"event": "start", "run": "linked"}) + "\n")
        (self.folder / f"{self.day(1)}.jsonl").symlink_to(target)
        (self.folder / f"{self.day(2)}.jsonl").mkdir()
        self.write_day(3, {"event": "start", "run": "read"})
        rc, out, err = self.finish(self.start("--stats", "--json"), timeout=10)
        self.assertEqual((rc, err), (0, ""))
        self.assertEqual([(row["day"], row["by_run"]) for row in json.loads(out)["days"]],
                         [(self.day(3), {"read": 1})])

    def test_stats_usage(self):
        for args, text in ((("--stats", "--status"), "--status and --stats do not go together"),
                           (("--stats", "0"), "must be between 1 and 366"),
                           (("--stats", "367"), "must be between 1 and 366"),
                           (("--stats", "week"), "invalid stats_days value")):
            with self.subTest(args):
                rc, out, err = self.finish(self.start(*args))
                self.assertEqual((rc, out), (hs.EX_USAGE, ""))
                self.assertIn(text, err)

    def test_shown_command(self):
        self.assertEqual(hs.shown_command(["env", "A=secret", "_b9=x=y", "--tier=full", "tests/x.py::t[a=b]", "=x"]),
                         "env A=... _b9=... --tier=full tests/x.py::t[a=b] =x")
        self.assertEqual(hs.shown_command(["sh", "-c", "TOKEN=abc run\nnow"]), "sh -c TOKEN=...")
        self.assertEqual(hs.shown_command(["a\tb\x1b[0m", "c"]), "a b [0m c")
        self.assertEqual(hs.shown_command(["x" * 81]), "x" * 77 + "...")
        self.assertEqual(hs.shown_command(["x" * 80]), "x" * 80)
        self.assertEqual(len(hs.shown_command(["word"] * 500)), len(" ".join(["word"] * 40)))
        self.assertEqual(len(hs.shown_command(["y" * 80] * 40)), 400)

    def test_who_and_seconds(self):
        self.assertEqual(hs.who({"run": "r", "cwd": "/a/ws-x/y"}), "r")
        self.assertEqual(hs.who({"run": "", "cwd": "/a/ws-x/y"}), "ws-x")
        self.assertEqual(hs.who({"run": 5, "cwd": "/a/b/"}), "b")
        for record in ({}, {"cwd": "/"}, {"cwd": None}, {"cwd": ""}):
            self.assertEqual(hs.who(record), "unknown")
        self.assertEqual(len(hs.who({"run": "n" * 500})), 120)
        for value in (True, "5", None, -1, float("nan"), float("inf"), 10 ** 400, [1]):
            self.assertEqual(hs.seconds(value), 0.0, repr(value))
        self.assertEqual((hs.seconds(5), hs.seconds(2.5), hs.seconds(1e12)), (5.0, 2.5, 366 * 86400.0))


if __name__ == "__main__":
    unittest.main()
