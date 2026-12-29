import errno
import getpass
import io
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

TOOL = Path(__file__).resolve().parents[1]
os.environ["COORD_SOURCE_FILE"] = os.devnull  # the host's real cutover switch never leaks into tests
# The real agent-auth would read this host's logins (and start `claude auth status`): off unless a
# test sets it (AgentAuthTest).
os.environ["CW_AUTH_CHECK_MIN"] = "0"
# Never this user's Happy daemon or the private site file (which names the Telegram command).
os.environ["HAPPY_HOME_DIR"] = "/nonexistent/happy"
os.environ["AGENT_STUFF_SITE_ENV"] = "/nonexistent/site.env"
os.environ.pop("CW_TELEGRAM_CMD", None)
sys.path.insert(0, str(TOOL))
sys.path.insert(0, str(TOOL.parent / "testkit"))

import coord_watchdog as cw  # noqa: E402
from stubs import write_stub  # noqa: E402

T0 = 2_000_000_000.0
MIN = 60.0


def write_exe(path: Path, body: str) -> Path:
    return write_stub(path, "#!/bin/bash\n" + body)


def write_python(path: Path, body: str) -> Path:
    """A program that the watchdog starts as ``PYTHON_BIN <path>``."""
    path.write_text(body)
    return path


class Fixture(unittest.TestCase):
    """A throwaway coordination dir with stubbed ps, work and claude."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="cw-test-"))
        self.coord = self.tmp / "coordination"
        self.codex = self.coord / "codex"
        self.kath = self.coord / "katharina"
        for d in (self.codex, self.kath / "logs", self.coord / "acks"):
            d.mkdir(parents=True)
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        self.calls = self.tmp / "calls.log"
        self.work_rc = self.tmp / "work.rc"
        self.work_rc.write_text("0")
        write_exe(self.bin / "work",
                  f'echo "work $*" >> {self.calls}\n'
                  f'rc=$(cat {self.work_rc}); [ "$1 $2" = "usage status" ] || rc=0\n'
                  f'[ "$rc" = 2 ] && printf "fresh  a\\nSTALE  claude weekly\\n"\nexit $rc\n')
        self.claude_sleep = self.tmp / "claude.sleep"
        self.claude_sleep.write_text("0")
        write_exe(self.bin / "claude",
                  f'cat > {self.tmp}/claude.stdin\n'
                  f'echo "claude $* CONFIG=${{CLAUDE_CONFIG_DIR:-main}}" >> {self.calls}\n'
                  f'sleep $(cat {self.claude_sleep})\n'
                  'echo "Feeder lief nicht; neu gestartet."\n')
        self.busy(1.0)
        self.ps = self.tmp / "ps.txt"
        self.procs = []
        self.feeder(alive=True)
        self.heartbeat(age_min=1)
        self.env = {
            "CW_COORD_DIR": str(self.coord),
            "CW_PS_OUT": str(self.ps),
            "CW_HEAVY_SLOT_BIN": str(self.bin / "heavy-slot"),  # run with PYTHON_BIN
            "CW_LOAD_THRESHOLD": "15",
            "CW_SWAPUSAGE": "total = 1024.00M  used = 252.88M  free = 771.12M  (encrypted)",
            "CW_WORK_BIN": str(self.bin / "work"),
            "CW_CLAUDE_BIN": str(self.bin / "claude"),
            "CW_NOW": str(T0),
            # The daily duties have their own tests (DailyTest); here they would reach the network.
            "CW_PROBLEMS_INTERVAL_MIN": "0", "CW_LOCK_AUDIT_INTERVAL_MIN": "0",
        }
        self.write_ps()

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    # helpers -------------------------------------------------------------
    def feeder(self, alive: bool):
        self.procs = [p for p in self.procs if "feeder" not in p]
        lock = self.codex / "feeder.lock"
        if lock.is_symlink():
            lock.unlink()
        os.symlink("4242", lock)
        if alive:
            self.procs.append("4242 1 0:01.00 /bin/bash ./feeder.sh")

    def busy(self, cpus: float | None):
        """The busy CPUs heavy-slot reports (None: it could not measure them)."""
        write_python(self.bin / "heavy-slot", f"print({json.dumps(json.dumps({'load1': cpus, 'cores': 16}))})\n")

    def write_ps(self):
        self.ps.write_text("\n".join(self.procs) + "\n")

    def heartbeat(self, age_min: float | None):
        """Heartbeat age, applied relative to each check's time (None: missing)."""
        self.hb_age = age_min

    def apply_heartbeat(self, now: float):
        hb = self.coord / "coordinator.heartbeat"
        if self.hb_age is None:
            hb.unlink(missing_ok=True)
            return
        hb.touch()
        os.utime(hb, (now - self.hb_age * MIN, now - self.hb_age * MIN))

    def touch(self, path: Path, at: float, text: str = ""):
        path.write_text(text)
        os.utime(path, (at, at))

    def run_check(self, now: float = T0, extra: dict | None = None, args=("check",)):
        env = dict(self.env, CW_NOW=str(now), **(extra or {}))
        self.write_ps()
        self.apply_heartbeat(now)
        out = io.StringIO()
        with mock.patch.dict(os.environ, env), redirect_stdout(out):
            rc = cw.main(list(args))
        return rc, out.getvalue()

    def keys(self, output: str) -> list[str]:
        return [line.split("\t")[0] for line in output.splitlines() if "\t" in line]

    def state(self) -> dict:
        return json.loads((self.coord / "watchdog" / "state.json").read_text())

    def calls_text(self) -> str:
        return self.calls.read_text() if self.calls.exists() else ""


class HealthyTest(Fixture):
    def test_healthy_cycle_has_no_findings(self):
        rc, out = self.run_check()
        self.assertEqual(rc, 0, out)
        self.assertEqual(out, "")
        latest = json.loads((self.coord / "watchdog" / "latest.json").read_text())
        self.assertEqual(latest["findings"], [])
        self.assertIn("work usage status --max-age 1h --provider claude", self.calls_text())

    def test_dry_run_writes_no_state(self):
        rc, out = self.run_check(args=("check", "--dry-run", "-v"))
        self.assertEqual(rc, 0)
        self.assertIn("# feeder alive", out)
        self.assertFalse((self.coord / "watchdog" / "state.json").exists())


class CodexTest(Fixture):
    def test_dead_feeder_is_a_finding(self):
        self.feeder(alive=False)
        rc, out = self.run_check()
        self.assertEqual(rc, 1)
        self.assertEqual(self.keys(out), ["feeder-dead"])

    def test_dead_feeder_with_deliberate_flag_is_not(self):
        self.feeder(alive=False)
        for flag in ("stop.flag", "autoround.off"):
            (self.codex / flag).write_text("owner")
            rc, out = self.run_check()
            self.assertEqual(rc, 0, out)
            (self.codex / flag).unlink()

    def test_stale_lock_pid_reused_by_other_process(self):
        self.feeder(alive=False)
        self.procs.append("4242 1 0:00.01 /usr/bin/vim notes")
        _, out = self.run_check()
        self.assertEqual(self.keys(out), ["feeder-dead"])

    def test_queue_stalled(self):
        (self.codex / "queue.txt").write_text("cx-a\ncx-b\n")
        self.touch(self.codex / "started.txt", T0 - 121 * MIN)
        self.touch(self.codex / "feeder.log", T0, "x start cx-z\n")
        _, out = self.run_check()
        self.assertEqual(self.keys(out), ["codex-queue-stalled"])
        self.touch(self.codex / "feeder.log", T0, "Tue quota guard refused\n")
        _, out = self.run_check()
        self.assertEqual(self.keys(out), [])
        self.touch(self.codex / "started.txt", T0 - 10 * MIN)
        self.touch(self.codex / "feeder.log", T0, "x\n")
        _, out = self.run_check()
        self.assertEqual(self.keys(out), [])

    def test_automerge_off_age(self):
        self.touch(self.kath / "automerge.off", T0 - 60 * MIN, "testing\n")
        _, out = self.run_check()
        self.assertEqual(self.keys(out), [])
        self.touch(self.kath / "automerge.off", T0 - 1441 * MIN, "testing\n")
        _, out = self.run_check()
        self.assertEqual(self.keys(out), ["automerge-off"])
        self.assertIn("testing", out)


class KatharinaTest(Fixture):
    def worker(self, name: str, cpu: str = "0:10.00", pid: int = 500):
        (self.kath / f"{name}.md").write_text("brief")
        self.procs = [p for p in self.procs if not p.startswith(f"{pid} ") and not p.startswith(f"{pid + 1} ")]
        self.procs.append(f"{pid} 1 0:00.01 /bin/bash ./run.sh {name}")
        self.procs.append(f"{pid + 1} {pid} {cpu} claude -p --permission-mode auto --model x")
        (self.kath / f"{name}.out").touch()
        (self.kath / "logs" / f"{name}.log").touch()

    def test_worker_detection_ignores_codex_and_deferred_starts(self):
        (self.codex / "cx-job.md").write_text("b")
        self.procs.append("600 1 0:00.01 /bin/bash ./run.sh cx-job")
        (self.kath / "later.md").write_text("b")
        self.procs.append('601 1 0:00.01 bash -c until [ 1 ]; do sleep 60; done; ./run.sh later')
        self.worker("k1")
        self.write_ps()
        procs = cw.read_procs(cw.Config.load(None, self.env))
        self.assertEqual(list(cw.katharina_workers(cw.Config.load(None, self.env), procs)), ["k1"])

    def test_stuck_worker(self):
        self.worker("k1", cpu="0:10.00")
        self.run_check(T0)
        _, out = self.run_check(T0 + 30 * MIN, {"CW_ESCALATE_MIN": "999"})
        self.assertEqual(self.keys(out), [])
        # Small CPU drift does not count as progress.
        self.worker("k1", cpu="0:15.00")
        _, out = self.run_check(T0 + 61 * MIN, {"CW_ESCALATE_MIN": "999"})
        self.assertEqual(self.keys(out), ["stuck:k1"])
        # Real CPU progress (e.g. a test run in a child) resets it.
        self.worker("k1", cpu="1:15.00")
        _, out = self.run_check(T0 + 62 * MIN, {"CW_ESCALATE_MIN": "999"})
        self.assertEqual(self.keys(out), [])

    def test_log_growth_is_progress_and_child_cpu_counts(self):
        self.worker("k1")
        self.run_check(T0)
        (self.kath / "logs" / "k1.log").write_text("warning\n")
        _, out = self.run_check(T0 + 61 * MIN)
        self.assertEqual(self.keys(out), [])
        self.procs.append("700 501 2:00.00 python -m pytest")
        _, out = self.run_check(T0 + 122 * MIN)
        self.assertEqual(self.keys(out), [])
        _, out = self.run_check(T0 + 183 * MIN)
        self.assertEqual(self.keys(out), ["stuck:k1"])

    def test_cpu_drop_after_child_exit_does_not_mask_progress(self):
        self.worker("k1", cpu="0:10.00")
        self.procs.append("700 501 5:00.00 python -m pytest")
        self.run_check(T0)
        self.procs = [p for p in self.procs if not p.startswith("700 ")]
        # Tree total fell by 300 s; the worker keeps working afterwards.
        self.worker("k1", cpu="0:20.00")
        self.run_check(T0 + 30 * MIN)
        self.worker("k1", cpu="0:45.00")
        _, out = self.run_check(T0 + 61 * MIN)
        self.assertEqual(self.keys(out), [])
        self.assertEqual(self.state()["workers"]["k1"]["progress_at"], T0 + 61 * MIN)

    def test_restarted_worker_starts_fresh(self):
        self.worker("k1", pid=500)
        self.run_check(T0)
        self.procs = [p for p in self.procs if not p.startswith(("500 ", "501 "))]
        self.worker("k1", pid=800)
        _, out = self.run_check(T0 + 61 * MIN)
        self.assertEqual(self.keys(out), [])

    def test_unacknowledged_report(self):
        self.run_check(T0)  # baseline: since = T0
        self.touch(self.kath / "old.out", T0 - 60 * MIN, "old report")
        self.touch(self.kath / "done.out", T0 + 5 * MIN, "report")
        self.touch(self.kath / "logs" / "done.log", T0 + 5 * MIN)
        _, out = self.run_check(T0 + 20 * MIN, {"CW_ESCALATE_MIN": "999"})
        self.assertEqual(self.keys(out), [])
        _, out = self.run_check(T0 + 40 * MIN, {"CW_ESCALATE_MIN": "999"})
        self.assertEqual(self.keys(out), ["unacked:done"])
        self.touch(self.coord / "acks" / "done", T0 + 41 * MIN)
        _, out = self.run_check(T0 + 42 * MIN, {"CW_ESCALATE_MIN": "999"})
        self.assertEqual(self.keys(out), [])
        # A rerun of the same name needs a new acknowledgement.
        self.touch(self.kath / "done.out", T0 + 50 * MIN, "report 2")
        _, out = self.run_check(T0 + 90 * MIN, {"CW_ESCALATE_MIN": "999"})
        self.assertEqual(self.keys(out), ["unacked:done"])

    def test_running_worker_report_is_not_unacked(self):
        self.run_check(T0)
        self.worker("k1", cpu="0:01.00")
        self.touch(self.kath / "k1.out", T0 + 1)
        self.worker("k1", cpu="0:01.00")
        os.utime(self.kath / "k1.out", (T0 + 1, T0 + 1))
        _, out = self.run_check(T0 + 40 * MIN)
        self.assertNotIn("unacked:k1", self.keys(out))


class AtlasWorkerTest(Fixture):
    """atlas-run.sh <name> waits on ssh; progress is read on atlas through one ssh call."""

    def setUp(self):
        super().setUp()
        self.remote = self.tmp / "atlas.txt"
        self.remote_rc = self.tmp / "atlas.rc"
        self.remote_rc.write_text("0")
        self.remote_procs: list[str] = []
        self.remote_sizes: dict[str, tuple[int, int]] = {}
        write_exe(self.bin / "ssh",
                  f'cat > {self.tmp}/atlas.stdin\n'
                  f'echo "ssh $*" >> {self.calls}\n'
                  f'rc=$(cat {self.remote_rc}); [ "$rc" = 0 ] || {{ echo "Connection refused" >&2; exit $rc; }}\n'
                  f'cat {self.remote}\n')
        self.env["CW_ATLAS_SSH"] = f"{self.bin / 'ssh'} atlas"

    def atlas_worker(self, name: str, remote_cpu: str = "0:10.00", rpid: int = 900,
                     log: int = 0, out: int = 0, remote: bool = True):
        (self.kath / f"{name}.md").write_text("brief")
        self.procs = [p for p in self.procs if not p.endswith(f"atlas-run.sh {name}")]
        self.procs.append(f"510 1 0:00.05 /bin/bash ./atlas-run.sh {name}")
        self.procs.append("511 510 0:00.01 sleep 60")
        self.remote_procs = []
        if remote:
            self.remote_procs = [f"{rpid} 1 0:00.01 /bin/bash ./run.sh {name}",
                                 f"{rpid + 1} {rpid} {remote_cpu} claude -p --permission-mode auto"]
        self.remote_sizes[name] = (log, out)

    def run_check(self, now: float = T0, extra: dict | None = None, args=("check",)):
        sizes = "".join(f"{n} {lg} {o}\n" for n, (lg, o) in self.remote_sizes.items())
        self.remote.write_text("\n".join(self.remote_procs) + "\n#coord-watchdog-sizes\n" + sizes)
        return super().run_check(now, extra, args)

    def test_remote_cpu_is_progress_and_idle_remote_is_stuck(self):
        self.atlas_worker("a1", remote_cpu="0:10.00")
        self.run_check(T0)
        self.atlas_worker("a1", remote_cpu="3:10.00")
        _, out = self.run_check(T0 + 61 * MIN, {"CW_ESCALATE_MIN": "999"})
        self.assertEqual(self.keys(out), [])
        self.assertEqual(self.state()["workers"]["a1"]["progress_at"], T0 + 61 * MIN)
        self.assertEqual(self.state()["workers"]["a1"]["rpid"], 900)
        _, out = self.run_check(T0 + 122 * MIN, {"CW_ESCALATE_MIN": "999"})
        self.assertEqual(self.keys(out), ["stuck:a1"])
        self.assertIn("on atlas (local pid 510, atlas pid 900)", out)

    def test_remote_log_growth_is_progress(self):
        self.atlas_worker("a1")
        self.run_check(T0)
        self.atlas_worker("a1", log=120)
        _, out = self.run_check(T0 + 61 * MIN, {"CW_ESCALATE_MIN": "999"})
        self.assertEqual(self.keys(out), [])

    def test_local_wrapper_without_cpu_is_not_stuck_while_atlas_works(self):
        # The old false alarm: the wrapper itself never grows; only atlas does.
        self.atlas_worker("a1", remote_cpu="0:10.00")
        for i, cpu in enumerate(["0:40.00", "1:10.00", "1:40.00"], 1):
            self.atlas_worker("a1", remote_cpu=cpu)
            _, out = self.run_check(T0 + i * 40 * MIN, {"CW_ESCALATE_MIN": "999"})
            self.assertEqual(self.keys(out), [], out)

    def test_unreadable_atlas_keeps_snapshot_and_reports_after_stuck_min(self):
        self.atlas_worker("a1")
        self.run_check(T0)
        self.remote_rc.write_text("255")
        _, out = self.run_check(T0 + 30 * MIN, {"CW_ESCALATE_MIN": "999"})
        self.assertEqual(self.keys(out), [])
        self.assertEqual(self.state()["workers"]["a1"]["progress_at"], T0)
        _, out = self.run_check(T0 + 61 * MIN, {"CW_ESCALATE_MIN": "999"})
        self.assertEqual(self.keys(out), ["stuck:a1"])
        self.assertIn("atlas unreadable: exit 255: Connection refused", out)
        # Readable again with progress: resolved.
        self.remote_rc.write_text("0")
        self.atlas_worker("a1", remote_cpu="2:00.00")
        _, out = self.run_check(T0 + 66 * MIN, {"CW_ESCALATE_MIN": "999"})
        self.assertEqual(self.keys(out), [])

    def test_missing_marker_counts_as_unreadable(self):
        self.atlas_worker("a1")
        self.run_check(T0)
        write_exe(self.bin / "ssh", "cat >/dev/null\necho half output\n")
        _, out = self.run_check(T0 + 5 * MIN, args=("check", "--dry-run", "-v"))
        self.assertIn("# atlas probe failed: exit 0", out)

    def test_gone_remote_worker_is_stuck_after_stuck_min(self):
        self.atlas_worker("a1")
        self.run_check(T0)
        self.atlas_worker("a1", remote=False)
        _, out = self.run_check(T0 + 30 * MIN, {"CW_ESCALATE_MIN": "999"})
        self.assertEqual(self.keys(out), [])
        _, out = self.run_check(T0 + 61 * MIN, {"CW_ESCALATE_MIN": "999"})
        self.assertEqual(self.keys(out), ["stuck:a1"])
        self.assertIn("no run.sh process on atlas", out)

    def test_new_remote_process_is_progress(self):
        self.atlas_worker("a1", remote_cpu="5:00.00", rpid=900)
        self.run_check(T0)
        self.atlas_worker("a1", remote_cpu="0:01.00", rpid=950)
        _, out = self.run_check(T0 + 61 * MIN, {"CW_ESCALATE_MIN": "999"})
        self.assertEqual(self.keys(out), [])
        self.assertEqual(self.state()["workers"]["a1"]["rpid"], 950)

    def test_topmost_remote_run_sh_is_the_worker(self):
        # A subshell of run.sh keeps its argv; after pid wraparound it may sort first.
        self.atlas_worker("a1", remote_cpu="0:10.00", rpid=900)
        self.remote_procs.insert(0, "50 900 0:00.00 /bin/bash ./run.sh a1")
        self.run_check(T0)
        self.assertEqual(self.state()["workers"]["a1"]["rpid"], 900)

    def test_no_ssh_without_atlas_workers_and_one_call_for_several(self):
        self.procs.append("500 1 0:00.01 /bin/bash ./run.sh k1")
        (self.kath / "k1.md").write_text("b")
        self.run_check(T0)
        self.assertNotIn("ssh ", self.calls_text())
        self.atlas_worker("a1")
        (self.kath / "a2.md").write_text("b")
        self.procs.append("520 1 0:00.05 /bin/bash ./atlas-run.sh a2")
        self.remote_sizes["a2"] = (0, 0)
        self.run_check(T0 + 5 * MIN)
        self.assertEqual(self.calls_text().count("ssh "), 1)
        self.assertIn("ssh atlas bash -s", self.calls_text())
        stdin = (self.tmp / "atlas.stdin").read_text()
        self.assertIn(f"cd {self.coord}/katharina", stdin)
        self.assertIn("for n in a1 a2; do", stdin)

    def test_probe_script_runs_under_bash(self):
        # The real script, run locally instead of over ssh.
        (self.kath / "logs" / "a1.log").write_text("12345")
        (self.kath / "a1.out").write_text("ab")
        cfg = cw.Config.load(None, dict(self.env, CW_ATLAS_SSH="env"))
        probe = cw.probe_atlas(cfg, ["a1", "it's"])
        self.assertEqual(probe.error, "")
        self.assertEqual(probe.sizes, {"a1": (5, 2), "it's": (-1, -1)})
        self.assertIn(os.getpid(), probe.procs)


class UsageHeartbeatLoadTest(Fixture):
    def test_usage_stale_and_error(self):
        self.work_rc.write_text("2")
        _, out = self.run_check()
        self.assertEqual(self.keys(out), ["usage-stale"])
        self.assertIn("STALE claude weekly", out)
        self.assertNotIn("fresh", out)
        # a failed read does not end the open finding, a fresh reading does
        self.work_rc.write_text("1")
        _, out = self.run_check()
        self.assertEqual(self.keys(out), ["usage-check", "usage-stale"])
        # one provider fresh again, the other not readable: the stale one has recovered
        work = self.bin / "work"
        kept = work.rename(self.bin / "kept"), work.with_name("work.stub").rename(self.bin / "kept.stub")
        write_exe(work, 'case "$*" in *codex*) exit 1 ;; esac\nexit 0\n')
        _, out = self.run_check(extra={"CW_USAGE_PROVIDERS": "claude,codex"})
        self.assertEqual(self.keys(out), ["usage-check"])
        for path, name in zip(kept, ("work", "work.stub")):
            path.replace(self.bin / name)
        self.work_rc.write_text("0")
        _, out = self.run_check()
        self.assertEqual(self.keys(out), [])
        self.work_rc.write_text("1")
        _, out = self.run_check()
        self.assertEqual(self.keys(out), ["usage-check"])

    def test_usage_providers_setting(self):
        self.run_check(extra={"CW_USAGE_PROVIDERS": "claude, codex"})
        calls = self.calls_text()
        self.assertIn("--provider claude", calls)
        self.assertIn("--provider codex", calls)
        self.calls.unlink()
        self.run_check(extra={"CW_USAGE_PROVIDERS": ""})
        self.assertNotIn("--provider", self.calls_text())

    def test_heartbeat(self):
        self.heartbeat(age_min=46)
        _, out = self.run_check()
        self.assertEqual(self.keys(out), ["heartbeat"])
        self.heartbeat(age_min=None)
        _, out = self.run_check()
        self.assertIn("missing", out)
        self.heartbeat(age_min=44)
        _, out = self.run_check()
        self.assertEqual(self.keys(out), [])

    def test_swap_must_be_sustained(self):
        high = {"CW_SWAPUSAGE": "total = 20480.00M  used = 17408.00M  free = 3072.00M  (encrypted)"}
        _, out = self.run_check(T0, high)
        self.assertEqual(self.keys(out), [])
        _, out = self.run_check(T0 + 14 * MIN, high)
        self.assertEqual(self.keys(out), [])
        _, out = self.run_check(T0 + 16 * MIN, dict(high, CW_ESCALATE_MIN="999"))
        self.assertEqual(self.keys(out), ["swap"])
        self.assertIn("17.0 GB above 16 GB", out)
        _, out = self.run_check(T0 + 17 * MIN)
        self.assertEqual(self.keys(out), [])
        self.assertNotIn("swap_high_since", self.state())
        _, out = self.run_check(T0 + 18 * MIN, high)
        self.assertEqual(self.keys(out), [])

    def test_failed_swap_read_keeps_an_open_finding(self):
        high = {"CW_SWAPUSAGE": "total = 20480.00M  used = 17408.00M  free = 3072.00M"}
        unreadable = {"CW_SWAPUSAGE": "garbage"}
        self.run_check(T0, high)
        _, out = self.run_check(T0 + 16 * MIN, dict(high, CW_ESCALATE_MIN="999"))
        self.assertEqual(self.keys(out), ["swap"])
        _, out = self.run_check(T0 + 17 * MIN, dict(unreadable, CW_ESCALATE_MIN="999"))
        self.assertEqual(self.keys(out), ["swap"])
        self.assertIn("current reading failed", out)
        log = (self.coord / "watchdog" / "watchdog.log").read_text()
        self.assertNotIn("resolved swap", log)
        self.assertEqual(log.count("new swap"), 1)
        # a failed read never opens a finding, also not after the sustain time
        self.run_check(T0 + 18 * MIN)
        self.run_check(T0 + 19 * MIN, high)
        _, out = self.run_check(T0 + 20 * MIN, unreadable)
        self.assertEqual(self.keys(out), [])
        _, out = self.run_check(T0 + 36 * MIN, unreadable)
        self.assertEqual(self.keys(out), [])
        _, out = self.run_check(T0 + 37 * MIN, dict(high, CW_ESCALATE_MIN="999"))
        self.assertEqual(self.keys(out), ["swap"])

    def test_swap_usage_parsing(self):
        self.assertEqual(cw.swap_used_bytes("total = 1024.00M  used = 252.88M  free = 771.12M"),
                         252.88 * 1024 ** 2)
        self.assertEqual(cw.swap_used_bytes("total = 80.00G  used = 71.50G  free = 8.50G"), 71.5 * 1024 ** 3)
        self.assertEqual(cw.swap_used_bytes("used = 0"), 0.0)
        self.assertIsNone(cw.swap_used_bytes(""))
        self.assertIsNone(cw.swap_used_bytes("vm.swapusage: unknown oid"))

    def test_unreadable_swap_is_not_a_finding(self):
        real_run = cw.subprocess.run

        def run(argv, *args, **kwargs):
            if argv[0] == "sysctl":
                raise OSError("no sysctl")
            return real_run(argv, *args, **kwargs)

        with mock.patch.object(cw.subprocess, "run", side_effect=run):
            _, out = self.run_check(T0, {"CW_SWAPUSAGE": ""})
        self.assertEqual(self.keys(out), [])
        latest = json.loads((self.coord / "watchdog" / "latest.json").read_text())
        self.assertIn("swap unknown", latest["info"])

    def test_load_must_be_sustained(self):
        # The load average has no say: it also counts threads that wait.
        with mock.patch.object(os, "getloadavg", return_value=(130.0, 130.0, 130.0)):
            for minute, cpus, keys in ((0, 13.4, []), (40, 13.4, []), (41, 15.8, []), (70, 15.9, []), (72, 15.7, ["load"]),
                                       (73, 13.4, []), (74, 15.8, [])):
                with self.subTest(minute=minute):
                    self.busy(cpus)
                    _, out = self.run_check(T0 + minute * MIN, {"CW_ESCALATE_MIN": "999"})
                    self.assertEqual(self.keys(out), keys)

    def test_unknown_load_opens_nothing_and_resolves_nothing(self):
        quiet = {"CW_ESCALATE_MIN": "999"}
        self.busy(15.8)
        self.run_check(T0, quiet)
        self.busy(None)
        _, out = self.run_check(T0 + 31 * MIN, quiet)
        self.assertEqual(self.keys(out), [])
        self.busy(15.8)
        _, out = self.run_check(T0 + 36 * MIN, quiet)
        self.assertEqual(self.keys(out), ["load"])
        write_python(self.bin / "heavy-slot", "raise SystemExit(2)\n")
        _, out = self.run_check(T0 + 41 * MIN, quiet)
        self.assertEqual(self.keys(out), ["load"])
        self.assertIn("current reading failed", out)
        self.busy(3.0)
        _, out = self.run_check(T0 + 46 * MIN, quiet)
        self.assertEqual(self.keys(out), [])


class EscalationTest(Fixture):
    def wait_diag(self):
        diag = self.state()["diag"]
        status = Path(diag["dir"]) / "status.json"
        deadline = time.time() + 20
        while not status.exists() and time.time() < deadline:
            time.sleep(0.1)
        self.assertTrue(status.exists(), "diag run did not finish")
        return diag, json.loads(status.read_text())

    def notifications(self) -> list[str]:
        p = self.coord / "watchdog" / "notifications.log"
        return p.read_text().splitlines() if p.exists() else []

    def test_full_escalation_once(self):
        self.feeder(alive=False)
        self.run_check(T0)
        self.assertIsNone(self.state()["findings"]["feeder-dead"]["diag"])
        self.run_check(T0 + 10 * MIN)
        self.assertNotIn("diag", self.state())
        self.run_check(T0 + 16 * MIN)
        diag, status = self.wait_diag()
        self.assertEqual(status["rc"], 0)
        self.assertFalse(status["timed_out"])
        brief = (Path(diag["dir"]) / "brief.md").read_text()
        self.assertIn("feeder-dead", brief)
        self.assertIn("BACKLOG_MAX=20 BACKLOG_HOURS=48", brief)
        self.assertIn("coord-watchdog restart-feeder", brief)
        self.assertIn("You have 15 minutes", brief)
        self.assertIn("at least 15 minutes", brief)
        self.assertNotIn("{{", brief)
        self.assertIn(str(self.coord), brief)
        self.assertIn("--model claude-opus-5-5", self.calls_text())
        self.assertIn("CONFIG=" + str(Path.home() / ".claude-katharina"), self.calls_text())
        self.assertEqual(self.notifications(), [])
        self.run_check(T0 + 21 * MIN)
        notes = self.notifications()
        self.assertEqual(len(notes), 1)
        self.assertIn("feeder-dead", notes[0])
        self.assertIn("Feeder lief nicht", notes[0])
        calls = self.calls_text()
        self.assertIn("work note coord-watchdog", calls)
        # No repeats while the finding stays open.
        for m in (26, 31, 90):
            self.run_check(T0 + m * MIN)
        self.assertEqual(len(self.notifications()), 1)
        self.assertEqual(self.calls_text().count("claude -p"), 1)

    def test_resolution_and_rate_limited_recurrence(self):
        self.feeder(alive=False)
        self.run_check(T0)
        self.run_check(T0 + 16 * MIN)
        self.wait_diag()
        self.feeder(alive=True)
        self.run_check(T0 + 21 * MIN)
        self.assertEqual(self.state()["findings"], {})
        notes = self.notifications()
        self.assertEqual(len(notes), 1)
        self.assertIn("behoben", notes[0])
        self.feeder(alive=False)
        self.run_check(T0 + 30 * MIN)
        self.run_check(T0 + 46 * MIN)
        notes = self.notifications()
        self.assertEqual(len(notes), 2)
        self.assertIn("kein neuer Diagnoselauf", notes[1])
        self.assertEqual(self.calls_text().count("claude -p"), 1)

    def test_finished_run_is_notified_before_a_new_run_replaces_it(self):
        self.feeder(alive=False)
        extra = {"CW_DIAG_MIN_INTERVAL_MIN": "1"}
        self.run_check(T0, extra)
        self.run_check(T0 + 16 * MIN, extra)
        self.wait_diag()
        # A second finding becomes due in the same cycle that sees run 1 done.
        self.heartbeat(age_min=60)
        self.run_check(T0 + 17 * MIN, extra)
        self.run_check(T0 + 33 * MIN, extra)
        notes = self.notifications()
        self.assertEqual(len(notes), 1)
        self.assertIn("feeder-dead", notes[0])
        self.assertTrue(self.state()["findings"]["feeder-dead"]["notified"])
        self.wait_diag()
        self.run_check(T0 + 38 * MIN, extra)
        notes = self.notifications()
        self.assertEqual(len(notes), 2)
        self.assertIn("heartbeat", notes[1])
        self.assertNotIn("feeder-dead", notes[1])

    def test_diag_disabled_notifies_directly(self):
        self.heartbeat(age_min=60)
        self.run_check(T0, {"CW_DIAG_ENABLED": "0"})
        self.run_check(T0 + 16 * MIN, {"CW_DIAG_ENABLED": "0"})
        notes = self.notifications()
        self.assertEqual(len(notes), 1)
        self.assertIn("Diagnose deaktiviert", notes[0])
        self.assertNotIn("claude -p", self.calls_text())

    def test_diag_timeout_is_killed(self):
        self.claude_sleep.write_text("30")
        self.heartbeat(age_min=60)
        extra = {"CW_DIAG_TIMEOUT_MIN": "0.03"}
        self.run_check(T0, extra)
        started = time.time()
        self.run_check(T0 + 16 * MIN, extra)
        _, status = self.wait_diag()
        self.assertTrue(status["timed_out"])
        self.assertLess(time.time() - started, 15)
        self.run_check(T0 + 21 * MIN, extra)
        self.assertIn("Zeitlimit", self.notifications()[0])

    def test_message_stage_when_configured(self):
        msg = write_exe(self.bin / "msg", f'echo "msg $*" >> {self.calls}\n')
        self.heartbeat(age_min=60)
        extra = {"CW_MESSAGE_CMD": f"{msg} --to coordinator"}
        self.run_check(T0, extra)
        self.run_check(T0 + 5 * MIN, extra)
        lines = [ln for ln in self.calls_text().splitlines() if ln.startswith("msg ")]
        self.assertEqual(len(lines), 1)
        self.assertIn("--to coordinator Watchdog: heartbeat-stale", lines[0])
        self.assertTrue(self.state()["findings"]["heartbeat"]["message"])

    def test_lock_refuses_second_check(self):
        import fcntl
        wd = self.coord / "watchdog"
        wd.mkdir()
        with open(wd / "lock", "w") as fh:
            fcntl.flock(fh, fcntl.LOCK_EX)
            rc, _ = self.run_check()
        self.assertEqual(rc, 3)


class AgentAuthTest(Fixture):
    """The hourly `agent-auth check --json` (a stub run with PYTHON_BIN) and its owner-step findings."""

    def setUp(self):
        super().setUp()
        self.auth_out = self.tmp / "auth.json"
        self.auth_count = self.tmp / "auth.count"
        stub = self.tmp / "agent-auth-stub"
        stub.write_text(
            "import pathlib, sys\n"
            f"c = pathlib.Path({str(self.auth_count)!r})\n"
            "c.write_text(str(int(c.read_text() or 0) + 1) if c.exists() else '1')\n"
            f"text = pathlib.Path({str(self.auth_out)!r}).read_text()\n"
            "print(text)\n"
            "sys.exit(2 if 'crit' in text else 1 if 'warn' in text else 0)\n")
        self.env.update(CW_AUTH_CHECK_MIN="60", CW_AGENT_AUTH_BIN=str(stub))
        self.auth_rows(("claude-main", "ok", "token created 2026-12-01"))

    def auth_rows(self, *rows):
        self.auth_out.write_text(json.dumps(
            {"rows": [{"name": n, "status": st, "detail": d, "source": "x"} for n, st, d in rows]}))

    def runs(self) -> int:
        return int(self.auth_count.read_text()) if self.auth_count.exists() else 0

    def notifications(self) -> list[str]:
        p = self.coord / "watchdog" / "notifications.log"
        return p.read_text().splitlines() if p.exists() else []

    def test_ok_is_info_only_and_read_hourly(self):
        rc, out = self.run_check(T0, args=("check", "-v"))
        self.assertEqual((rc, self.keys(out)), (0, []))
        self.assertIn("# agent logins claude-main=ok", out)
        self.run_check(T0 + 30 * MIN)
        self.assertEqual(self.runs(), 1)
        self.run_check(T0 + 61 * MIN)
        self.assertEqual(self.runs(), 2)

    def test_warning_and_critical_go_to_the_owner_at_once_without_diag(self):
        self.auth_rows(("claude-main", "warn", "expires on 2027-01-02 (18 days)"),
                       ("codex", "crit", "auth.json missing"))
        rc, out = self.run_check(T0)
        self.assertEqual((rc, sorted(self.keys(out))),
                         (1, ["agent-auth:claude-main:warn", "agent-auth:codex:crit"]))
        findings = self.state()["findings"]
        self.assertEqual(findings["agent-auth:claude-main:warn"]["kind"], "auth-expiring")
        self.assertEqual(findings["agent-auth:codex:crit"]["kind"], "auth-broken")
        self.assertTrue(all(f["diag"] == "owner-step" and f["notified"] for f in findings.values()))
        notes = sorted(self.notifications())  # one note per login
        self.assertEqual(len(notes), 2)
        self.assertIn("claude-main on", notes[0])
        self.assertIn("expires on 2027-01-02", notes[0])
        self.assertIn("auth.json missing", notes[1])
        self.assertTrue(all("Eigentümerschritt" in n for n in notes))
        self.assertEqual(self.calls_text().count("work note coord-watchdog"), 2)
        # Persisting findings: no diagnosis run and no further notification.
        self.run_check(T0 + 20 * MIN)
        self.run_check(T0 + 70 * MIN)
        self.assertEqual(len(self.notifications()), 2)
        self.assertNotIn("claude -p", self.calls_text())
        self.assertNotIn("diag", self.state())
        # The owner stored a token: resolved at the next hourly read.
        self.auth_rows(("claude-main", "ok", "token created 2026-12-15"))
        rc, out = self.run_check(T0 + 131 * MIN)
        self.assertEqual((rc, self.keys(out)), (0, []))
        self.assertEqual(self.state()["findings"], {})

    def test_a_warning_turning_critical_notifies_again(self):
        self.auth_rows(("claude-main", "warn", "expires soon"))
        self.run_check(T0)
        self.auth_rows(("claude-main", "crit", "expired"))
        self.run_check(T0 + 61 * MIN)
        self.assertEqual(len(self.notifications()), 2)
        # A second login breaking while another is still open is new as well.
        self.auth_rows(("claude-main", "crit", "expired"), ("codex", "crit", "missing"))
        self.run_check(T0 + 122 * MIN)
        self.assertEqual(len(self.notifications()), 3)
        self.assertIn("codex", self.notifications()[-1])

    def test_a_broken_login_is_read_in_every_cycle_until_it_works(self):
        self.auth_rows(("claude-program", "crit", "does not answer"))
        self.run_check(T0)
        _, out = self.run_check(T0 + 5 * MIN)
        self.assertEqual((self.runs(), self.keys(out)), (2, ["agent-auth:claude-program:crit"]))
        # A failed reading in between neither ends the finding nor the quick readings.
        good = self.auth_out.read_text()
        self.auth_out.write_text("Traceback: boom")
        _, out = self.run_check(T0 + 10 * MIN)
        self.assertIn("agent-auth:claude-program:crit", self.keys(out))
        self.auth_out.write_text(good.replace("crit", "ok"))
        rc, out = self.run_check(T0 + 15 * MIN)
        self.assertEqual((rc, self.keys(out), self.runs()), (0, [], 4))
        self.run_check(T0 + 20 * MIN)  # hourly again
        self.assertEqual(self.runs(), 4)

    def test_unreadable_output_is_a_finding(self):
        self.auth_out.write_text("Traceback: boom")
        _, out = self.run_check(T0)
        self.assertEqual(self.keys(out), ["agent-auth-check"])
        self.assertEqual(self.state()["findings"]["agent-auth-check"]["diag"], "owner-step")

    def test_a_failed_reading_keeps_the_open_findings(self):
        self.auth_rows(("claude-main", "warn", "expires soon"))
        self.run_check(T0)
        self.auth_out.write_text("Traceback: boom")
        _, out = self.run_check(T0 + 61 * MIN)
        self.assertEqual(sorted(self.keys(out)), ["agent-auth-check", "agent-auth:claude-main:warn"])
        self.assertEqual(len(self.notifications()), 2)  # the warning and the failed check, once each
        self.auth_rows(("claude-main", "warn", "expires soon"))
        _, out = self.run_check(T0 + 122 * MIN)
        self.assertEqual(self.keys(out), ["agent-auth:claude-main:warn"])
        self.assertEqual(len(self.notifications()), 2)

    def test_disabled(self):
        self.auth_rows(("codex", "crit", "missing"))
        rc, _ = self.run_check(T0, extra={"CW_AUTH_CHECK_MIN": "0"})
        self.assertEqual((rc, self.runs()), (0, 0))

    def test_bad_cached_reading_is_invalid_state(self):
        self.assertFalse(cw.valid_state({"findings": {}, "agent_auth": {"checked": "x"}}, daily_file=False))
        self.assertFalse(cw.valid_state({"findings": {}, "agent_auth": {"rows": [1]}}, daily_file=False))
        self.assertFalse(cw.valid_state({"findings": {}, "agent_auth": {"rows": [{"status": "crit"}]}},
                                        daily_file=False))
        row = {"name": "codex", "status": "crit", "detail": "x"}
        self.assertTrue(cw.valid_state({"findings": {}, "agent_auth": {"checked": 1.0, "rows": [row]}},
                                       daily_file=False))


class DiagTokenTest(unittest.TestCase):
    """The diagnosis run uses the account's long-lived token file where one is stored."""

    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="cw-home-"))
        patcher = mock.patch.object(cw, "HOME", self.home)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.cfg = cw.Config.load(None, {"CW_SOURCE": "workapp"})

    def until(self, condition, message):
        deadline = time.time() + 20
        while not condition():
            self.assertLess(time.time(), deadline, message)
            time.sleep(0.02)

    @staticmethod
    def group_alive(pgid):
        try:
            os.killpg(pgid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:  # macOS: only a killed member that nobody has reaped yet is left
            return False
        return True

    def test_katharina_token_file(self):
        with mock.patch.dict(os.environ, {"CLAUDE_CODE_OAUTH_TOKEN": "inherited"}):
            env = cw.claude_env(self.cfg)
        self.assertEqual(env["CLAUDE_CONFIG_DIR"], str(self.home / ".claude-katharina"))
        self.assertNotIn("CLAUDE_CODE_OAUTH_TOKEN", env)
        tok = self.home / ".config/claude-katharina/oauth-token"
        tok.parent.mkdir(parents=True)
        tok.write_text("value-from-file\n")
        with mock.patch.dict(os.environ, {"ANTHROPIC_BASE_URL": "http://elsewhere", "CLAUDE_CODE_USE_BEDROCK": "1"}):
            env = cw.claude_env(self.cfg)
        self.assertEqual(env["CLAUDE_CODE_OAUTH_TOKEN"], "value-from-file")
        self.assertNotIn("ANTHROPIC_BASE_URL", env)
        self.assertNotIn("CLAUDE_CODE_USE_BEDROCK", env)

    def test_diag_output_never_keeps_the_token(self):
        tok = self.home / ".config/claude-katharina/oauth-token"
        tok.parent.mkdir(parents=True)
        tok.write_text("secret-value-123\n")
        run_dir = self.home / "diag"
        run_dir.mkdir()
        (run_dir / "brief.md").write_text("brief")
        claude = write_exe(self.home / "claude", 'cat > /dev/null; echo "out $CLAUDE_CODE_OAUTH_TOKEN";'
                           ' echo "err $CLAUDE_CODE_OAUTH_TOKEN" >&2\n')
        cfg = cw.Config.load(None, {"CW_SOURCE": "workapp", "CW_CLAUDE_BIN": str(claude)})
        cw.diag_run(cfg, run_dir)
        self.assertEqual((run_dir / "summary.md").read_text(), "out <redacted>\n")
        self.assertEqual((run_dir / "claude.log").read_text(), "err <redacted>\n")

    def test_time_limit_covers_an_unread_brief_and_kills_the_group(self):
        run_dir = self.home / "diag3"
        run_dir.mkdir()
        (run_dir / "brief.md").write_text("x" * 1_000_000)  # more than a pipe buffer, never read
        ignoring = self.home / "ignoring"
        claude = write_exe(self.home / "claude3",
                           f'(trap "" TERM; touch {ignoring}; exec sleep 60) & sleep 60\n')
        cfg = cw.Config.load(None, {"CW_SOURCE": "workapp", "CW_CLAUDE_BIN": str(claude),
                                    "CW_DIAG_TIMEOUT_MIN": "0.005"})
        groups, real_popen = [], subprocess.Popen

        def popen(*args, **kwargs):  # the time limit begins once the child ignores SIGTERM
            proc = real_popen(*args, **kwargs)
            groups.append(proc.pid)
            self.until(ignoring.exists, "the fake never started its child")
            return proc

        started = time.time()
        with mock.patch.object(cw.subprocess, "Popen", popen):
            cw.diag_run(cfg, run_dir)
        self.assertLess(time.time() - started, 40)
        self.assertTrue(json.loads((run_dir / "status.json").read_text())["timed_out"])
        self.until(lambda: not self.group_alive(groups[0]), "a child that ignored SIGTERM survived")

    def test_a_detached_child_holding_the_pipe_does_not_hold_the_run(self):
        run_dir = self.home / "diag2"
        run_dir.mkdir()
        (run_dir / "brief.md").write_text("brief")
        # Like a restarted feeder: a child that keeps stdout and stderr open, here until the test ends it.
        child = self.home / "child"
        claude = write_exe(self.home / "claude2",
                           f'cat > /dev/null; sleep 60 & echo $! > {child}; printf "done"\n')
        cfg = cw.Config.load(None, {"CW_SOURCE": "workapp", "CW_CLAUDE_BIN": str(claude),
                                    "CW_DIAG_TIMEOUT_MIN": "5"})
        stored, waits, real_read, readers = threading.Event(), [], os.read, set()

        def os_read(fd, size):
            if threading.get_ident() in readers:  # it asks for more, so it has kept what it read before
                stored.set()
            data = real_read(fd, size)
            if b"done" in data:
                readers.add(threading.get_ident())
            return data

        class Reader(threading.Thread):
            """Notes how long the run would wait for the pipe instead of waiting that long."""

            def join(self, timeout=None):
                waits.append(timeout)
                stored.wait(20)  # what Claude wrote has arrived; the pipe stays open
                super().join(0.2)

        with mock.patch.object(cw.threading, "Thread", Reader), mock.patch.object(cw.os, "read", os_read):
            cw.diag_run(cfg, run_dir)
        self.assertEqual(len(waits), 2)
        self.assertTrue(all(wait is not None and 0 <= wait <= 30 for wait in waits), waits)
        os.kill(int(child.read_text()), signal.SIGKILL)  # raises when it had already ended: it held the pipe
        status = json.loads((run_dir / "status.json").read_text())
        self.assertEqual((status["rc"], status["timed_out"]), (0, False))
        self.assertEqual((run_dir / "summary.md").read_text(), "done")


class RestartFeederTest(Fixture):
    def setUp(self):
        super().setUp()
        write_exe(self.codex / "feeder.sh",
                  'echo "$(date) feeder started (pid $$, MAX=6, BACKLOG_MAX=${BACKLOG_MAX:-default}, '
                  'BACKLOG_HOURS=${BACKLOG_HOURS:-default})"\n')

    def restart(self):
        return self.run_check(args=("restart-feeder",))

    def test_starts_dead_feeder_with_documented_env(self):
        self.feeder(alive=False)
        rc, out = self.restart()
        self.assertEqual(rc, 0, out)
        log = (self.codex / "feeder.log").read_text()
        self.assertIn("BACKLOG_MAX=20, BACKLOG_HOURS=48", log)

    def test_refuses_live_feeder_and_deliberate_pause(self):
        rc, out = self.restart()
        self.assertEqual(rc, 1)
        self.assertIn("already running", out)
        self.feeder(alive=False)
        (self.codex / "stop.flag").touch()
        rc, out = self.restart()
        self.assertEqual(rc, 1)
        self.assertFalse((self.codex / "feeder.log").exists())

    def test_reports_feeder_that_does_not_start(self):
        self.feeder(alive=False)
        write_exe(self.codex / "feeder.sh", 'echo "feeder lock taken, exiting"; exit 1\n')
        rc, out = self.restart()
        self.assertEqual(rc, 2)
        self.assertIn("lock taken", out)


class UnitTest(unittest.TestCase):
    def test_parse_cputime(self):
        self.assertEqual(cw.parse_cputime("0:34.18"), 34.18)
        self.assertEqual(cw.parse_cputime("123:00.50"), 7380.5)
        self.assertEqual(cw.parse_cputime("1:02:03"), 3723)
        self.assertEqual(cw.parse_cputime("2-00:00:01"), 172801)

    def test_config_file_and_env(self):
        with tempfile.NamedTemporaryFile("w", suffix=".conf", delete=False) as fh:
            fh.write("# comment\nSTUCK_MIN=90\nCW_ACK_MIN = 10\n")
        try:
            cfg = cw.Config.load(fh.name, {"CW_STUCK_MIN": "120"})
            self.assertEqual(cfg.f("STUCK_MIN"), 120)
            self.assertEqual(cfg.f("ACK_MIN"), 10)
            Path(fh.name).write_text("BOGUS=1\n")
            with self.assertRaises(cw.ConfigError):
                cw.Config.load(fh.name, {})
        finally:
            os.unlink(fh.name)
        with self.assertRaises(cw.ConfigError):
            cw.Config.load(None, {"CW_STUCK_MIN": "soon"})
        with self.assertRaises(cw.ConfigError):
            cw.Config.load(None, {"CW_USAGE_MAX_AGE": "an hour"})

    def test_default_load_threshold_scales_with_cpus(self):
        cfg = cw.Config.load(None, {})
        self.assertEqual(cfg.load_threshold, 0.95 * (os.cpu_count() or 1))




class FakeHappy:
    """Happy's local API with one idle session; ``sends`` are the messages it got."""

    def __init__(self, agent=None, draft=None, send_status=202):
        self.agent, self.draft, self.send_status = agent or {}, draft, send_status
        self.sends, self.paths = [], []

    def request(self, _host, path, timeout, body=None):
        self.paths.append(path)
        if path.endswith("/mode"):
            return 200, {"mode": {"modelId": "example"}}
        if path.endswith("/draft"):
            return 200, {"draft": {"value": self.draft}}
        if path.endswith("/send"):
            self.sends.append(body)
            return self.send_status, {}
        return 200, {"agent": {"id": path.rsplit("/", 1)[-1], "canSendMessages": True, "status": "idle",
                               "pendingQuestionId": None, "wait": None, "archivedAt": None, **self.agent}}


class WorkAppMode(unittest.TestCase):
    """SOURCE=workapp: runs, heartbeats and flags come from a stub `work` (JSON per subcommand)."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="cw-wa-"))
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        self.data = self.tmp / "data"
        self.data.mkdir()
        self.calls = self.tmp / "calls.log"
        # `work flag list --json` -> data/flag.json, `work run list --active --json` -> data/run-active.json
        write_exe(self.bin / "work",
                  f'echo "work $*" >> {self.calls}\n'
                  f'[ -e {self.data}/down ] && {{ echo "unreachable" >&2; exit 1; }}\n'
                  f'[ "$1" = note ] && {{ [ -e {self.data}/note-down ] && exit 1; echo "$*" >> {self.data}/notes; }}\n'
                  'case "$1 $2" in\n'
                  f'  "flag list") cat {self.data}/flag.json ;;\n'
                  f'  "heartbeats --json") cat {self.data}/heartbeats.json ;;\n'
                  '  "run list")\n'
                  f'    case "$*" in *--active*) cat {self.data}/run-active.json ;;'
                  f' *) cat {self.data}/run-unacked.json ;; esac ;;\n'
                  '  "coord list")\n'
                  f'    case "$*" in *--archived*) cat {self.data}/coord-archived.json ;;'
                  f' *) [ -e {self.data}/coord-down ] && {{ echo "invalid choice: coord" >&2; exit 64; }};'
                  f' cat {self.data}/coord.json ;; esac ;;\n'
                  '  "usage status") exit 0 ;;\n'
                  'esac\nexit 0\n')
        write_python(self.bin / "heavy-slot",
                  'print(\'{"load1": 3.5, "cores": 16, "slots": 3, "held": 2, "waiting": 1, "max_load": 16}\')\n')
        self.flags([])
        self.beats({"coordinator": 1, "watchdog-studio": 1})
        self.coords([])
        self.coords([], archived=True)
        self.runs("unacked", [])
        self.runs("active", [])
        self.env = {
            "CW_SOURCE": "workapp", "CW_HOST": "studio", "CW_STATE_DIR": str(self.tmp / "state"),
            "CW_COORD_DIR": str(self.tmp / "gone"), "CW_LOAD_THRESHOLD": "15",
            "CW_SWAPUSAGE": "total = 1024.00M  used = 252.88M  free = 771.12M  (encrypted)",
            "CW_WORK_BIN": str(self.bin / "work"),
            "CW_DIAG_ENABLED": "0", "CW_NOW": str(T0),
            "CW_HEAVY_SLOT_BIN": str(self.bin / "heavy-slot"),  # run with PYTHON_BIN
            "CW_PROBLEMS_INTERVAL_MIN": "0", "CW_LOCK_AUDIT_INTERVAL_MIN": "0",
        }

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    @staticmethod
    def iso(ts):
        return cw.iso_utc(ts)

    def flags(self, rows):
        flags = [{"active": True, "expires_at": None, **row} for row in rows]
        (self.data / "flag.json").write_text(json.dumps({"flags": flags}))

    def beats(self, ages_min, now=T0):
        rows = [{"agent": a, "last_seen": self.iso(now - m * MIN), "note": ""} for a, m in ages_min.items()]
        (self.data / "heartbeats.json").write_text(json.dumps({"heartbeats": rows}))

    def runs(self, which, rows):
        (self.data / f"run-{which}.json").write_text(json.dumps({"runs": rows}))

    def coords(self, rows, archived=False):
        name = "coord-archived.json" if archived else "coord.json"
        (self.data / name).write_text(json.dumps({"coordinations": rows}))

    def coord(self, slug, seen_min=None, client="claude", changed_min=600, archived=False):
        life = ({"last_seen": self.iso(T0 - seen_min * MIN), "stale": seen_min > 120} if seen_min is not None
                else {"last_seen": None, "stale": True})
        return {"slug": slug, "version": 2, "archived_at": self.iso(T0) if archived else None,
                "lead": {"client": client, "host": "studio", "user": "jochen", "session": "s1"},
                "sign_of_life": life, "updated_at": self.iso(T0 - changed_min * MIN)}

    def run_check(self, now=T0, extra=None, args=("check",)):
        out = io.StringIO()
        with mock.patch.dict(os.environ, dict(self.env, CW_NOW=str(now), **(extra or {}))), redirect_stdout(out):
            rc = cw.main(list(args))
        return rc, out.getvalue()

    def keys(self, output):
        return [line.split("\t")[0] for line in output.splitlines() if "\t" in line]

    def test_default_stays_file_mode_and_bad_source_is_refused(self):
        cfg = cw.Config.load(None, env={})
        self.assertFalse(cfg.workapp)
        self.assertEqual(cfg.state_dir, cfg.coord_dir / "watchdog")
        with self.assertRaises(cw.ConfigError):
            cw.Config.load(None, env={"CW_SOURCE": "both"})
        cfg = cw.Config.load(None, env={"CW_SOURCE": "workapp"})
        self.assertEqual(cfg.state_dir, cw.HOME / ".local/state/coord-watchdog")

    def test_clean_cycle_reads_no_files_and_reports_its_heartbeat(self):
        rc, out = self.run_check(args=("check", "-v"))
        self.assertEqual((rc, self.keys(out)), (0, []))
        self.assertIn("primary", out)
        calls = self.calls.read_text()
        self.assertIn("work heartbeat watchdog-studio --note findings 0 load1=3.50 cores=16 slots=3 held=2"
                      " waiting=1 max_load=16", calls)
        self.assertFalse((self.tmp / "gone").exists())

    def test_unacked_unknown_and_hung_runs_after_the_switch(self):
        self.run_check(now=T0 - 600)  # first workapp cycle: since = T0 - 600
        old = {"name": "imported-old", "state": "finished", "current_attempt": None,
               "last_attempt": {"attempt_id": "a0", "finished_at": self.iso(T0 - 7200)}}
        fresh = {"name": "w1", "state": "finished", "current_attempt": None,
                 "last_attempt": {"attempt_id": "a1", "host": "atlas", "finished_at": self.iso(T0 - 400)}}
        young = {"name": "w2", "state": "finished", "current_attempt": None,
                 "last_attempt": {"attempt_id": "a2", "finished_at": self.iso(T0 - 60)}}
        lost = {"name": "w3", "state": "unknown", "current_attempt": None,
                "last_attempt": {"attempt_id": "a3", "host": "studio", "finished_at": self.iso(T0 - 60)}}
        self.runs("unacked", [old, fresh, young, lost])
        hung = {"name": "h1", "current_attempt": {"attempt_id": "b1", "host": "studio", "state": "running",
                                                  "heartbeat_at": self.iso(T0 - 20 * MIN)}}
        slow = {"name": "h2", "current_attempt": {"attempt_id": "b2", "host": "atlas", "state": "running",
                                                  "heartbeat_at": self.iso(T0 - MIN),
                                                  "progress_at": self.iso(T0 - 90 * MIN), "progress": "tests"}}
        ok = {"name": "h3", "current_attempt": {"attempt_id": "b3", "host": "atlas", "state": "running",
                                                "heartbeat_at": self.iso(T0 - MIN),
                                                "progress_at": self.iso(T0 - 5 * MIN)}}
        self.runs("active", [hung, slow, ok])
        with mock.patch.dict(os.environ, {"CW_ACK_MIN": "5"}):
            rc, out = self.run_check()
        self.assertEqual(rc, 1)
        # w1: 400 s > ACK_MIN 5 min; w2 too young; the imported run ended before the switch;
        # an unknown run is reported at once; h3 is healthy.
        self.assertEqual(sorted(self.keys(out)), ["stuck:h1", "stuck:h2", "unacked:w1", "unknown:w3"])

    def test_unacked_after_ack_min(self):
        self.run_check(now=T0 - 3600)
        run = {"name": "w1", "state": "finished", "current_attempt": None,
               "last_attempt": {"attempt_id": "a1", "finished_at": self.iso(T0 - 40 * MIN)}}
        self.runs("unacked", [run])
        rc, out = self.run_check()
        self.assertEqual(self.keys(out), ["unacked:w1"])
        self.assertIn("a1", out)

    def test_coordinator_heartbeat_from_the_work_app(self):
        self.beats({"coordinator": 50, "watchdog-studio": 1})
        rc, out = self.run_check()
        self.assertEqual(self.keys(out), ["heartbeat"])
        self.beats({"watchdog-studio": 1})
        rc, out = self.run_check()
        self.assertEqual(self.keys(out), ["heartbeat"])

    def test_host_rebooted_after_the_coordinator_heartbeat(self):
        boot = {"CW_BOOT_TIME": str(T0 - 10 * MIN)}
        self.beats({"coordinator": 30, "watchdog-studio": 1})
        rc, out = self.run_check(extra=boot)
        self.assertEqual((rc, self.keys(out)), (1, ["rebooted"]))
        calls = self.calls.read_text()
        # an owner step: told at once (work-app note), no diagnosis run
        self.assertIn("work note coord-watchdog Koordinations-Watchdog: Rechner neu gestartet: rebooted: studio"
                      " neu gestartet", calls)
        self.assertIn("coordinator-start", calls)
        self.assertEqual("owner-step", json.loads((self.tmp / "state" / "state.json").read_text())
                         ["findings"]["rebooted"]["diag"])
        rc, out = self.run_check(now=T0 + 5 * MIN, extra=boot)
        self.assertEqual(1, self.calls.read_text().count("Rechner neu gestartet:"))  # once per finding
        # an unreadable work app keeps it open (no resolution, no second notification)
        (self.data / "down").write_text("")
        rc, out = self.run_check(now=T0 + 6 * MIN, extra=boot)
        self.assertIn("rebooted", self.keys(out))
        (self.data / "down").unlink()
        rc, out = self.run_check(now=T0 + 7 * MIN, extra=boot)
        self.assertEqual(1, self.calls.read_text().count("Rechner neu gestartet:"))
        # the coordinator's first heartbeat after the boot resolves it
        self.beats({"coordinator": 1, "watchdog-studio": 1}, now=T0 + 25 * MIN)
        rc, out = self.run_check(now=T0 + 25 * MIN, extra=boot)
        self.assertEqual((rc, self.keys(out)), (0, []))

    def test_topic_coordination_without_sign_of_life(self):
        self.coords([self.coord("podcast", seen_min=130), self.coord("pipy", seen_min=20),
                     self.coord("websites", seen_min=None, client=""),  # no lead: the Stamm covers it
                     self.coord("stamm", seen_min=500),  # the Stamm: the coordinator heartbeat speaks for it
                     self.coord("agenten", seen_min=200),  # a subject topic of its own, not the Stamm
                     self.coord("auto", seen_min=None, changed_min=30),  # handed over just now
                     self.coord("betrieb", seen_min=None, changed_min=300)])
        self.beats({"coordinator": 1, "watchdog-studio": 1, "coord-podcast": 130, "coord-pipy": 20})
        rc, out = self.run_check(args=("check", "-v"))
        self.assertEqual((rc, sorted(self.keys(out))), (1, ["coord:agenten", "coord:betrieb", "coord:podcast"]))
        self.assertIn("coordinations registered 7, stale 3", out)
        calls = self.calls.read_text()
        # an owner step each: told at once, no diagnosis run
        self.assertIn("work note coord-watchdog Koordinations-Watchdog: Koordination ohne Lebenszeichen: coord:podcast:"
                      " Koordination podcast (claude studio jochen, Version 2): letztes Lebenszeichen vor 130 min", calls)
        self.assertIn("kein Lebenszeichen mit der aktuellen Version", calls)
        self.assertIn("coordinator-start <thema>", calls)
        self.run_check(now=T0 + 5 * MIN)
        self.assertEqual(1, self.calls.read_text().count("ohne Lebenszeichen: coord:podcast"))  # once per finding
        self.coords([self.coord("podcast", seen_min=1)])
        rc, out = self.run_check(now=T0 + 6 * MIN)
        self.assertEqual((rc, self.keys(out)), (0, []))

    def telegram(self, rc=0):
        """A stub Telegram command that logs its standard input."""
        write_exe(self.bin / "telegram", f'cat >> {self.data}/telegram; echo >> {self.data}/telegram; exit {rc}\n')
        self.env["CW_TELEGRAM_CMD"] = str(self.bin / "telegram")

    def sent(self):
        path = self.data / "telegram"
        return path.read_text().splitlines() if path.exists() else []

    def happy(self, topic="auto", minutes=130, **lead):
        coord = self.coord(topic, seen_min=minutes, client="happy")
        coord["lead"].update({"session": "agent123", "user": getpass.getuser(), **lead})
        return coord

    def nudges(self, api, *at_min):
        """Checks at these minutes with a faked Happy API; the message IDs sent so far."""
        with mock.patch.object(cw.after_reboot.Host, "happy_request", autospec=True, side_effect=api.request):
            for m in at_min:
                self.assertIn(self.run_check(now=T0 + m * MIN)[0], (0, 1))
        return [body["id"] for body in api.sends]

    def test_silent_happy_coordination_is_nudged_until_it_shows_a_sign_of_life(self):
        self.telegram()
        self.beats({"coordinator": -300, "watchdog-studio": 1})  # the Stamm stays alive
        self.coords([self.happy()])
        api = FakeHappy()
        ids = self.nudges(api, 0, 5, 25)
        self.assertEqual(1, len(ids))
        self.assertEqual("coordinator-start auto", api.sends[0]["text"])
        self.assertEqual("queue", api.sends[0]["delivery"])
        self.assertNotIn("ohne Lebenszeichen", self.calls.read_text())  # the owner is not needed yet
        self.assertEqual(2, len(self.nudges(api, 30, 55)))
        self.assertEqual([], self.sent())
        ids = self.nudges(api, 60, 65, 85)  # two intervals without success: told, and nudging goes on
        self.assertEqual((3, 3), (len(ids), len(set(ids))))  # a new message ID per attempt
        self.assertEqual(["Koordination still: auto (2 Anstöße ohne neues Lebenszeichen). Dort laufen keine Prüfungen."],
                         self.sent())
        self.assertEqual(1, self.calls.read_text().count("ohne Lebenszeichen: coord:auto"))
        # then the gap doubles
        self.assertEqual(3, len(self.nudges(api, 115)))
        self.assertEqual(4, len(self.nudges(api, 120, 235)))
        self.assertEqual(5, len(self.nudges(api, 240)))
        log = (self.tmp / "state" / "watchdog.log").read_text()
        self.assertEqual(5, log.count("nudge coord:auto attempt"))
        self.coords([self.happy(minutes=-240)])  # a sign of life ends it; a later silence is a new incident
        self.assertEqual(5, len(self.nudges(api, 245)))
        self.assertEqual(1, len(self.sent()))

    def test_no_nudge_into_a_running_turn_an_open_question_or_a_draft(self):
        self.telegram()
        self.coords([self.happy()])
        busy = FakeHappy(agent={"status": "running_tools"})
        self.assertEqual([], self.nudges(busy, 0, 5, 55))
        self.assertEqual([], self.sent())  # a long turn may still end by itself
        self.assertEqual([], self.nudges(busy, 60, 65))
        self.assertEqual(1, len(self.sent()))
        self.assertIn("Sitzung ist beschäftigt", self.sent()[0])
        (self.tmp / "state" / "state.json").unlink(missing_ok=True)
        (self.data / "telegram").unlink(missing_ok=True)
        self.nudges(busy, 0)
        self.assertEqual(1, len(self.nudges(FakeHappy(), 60, 85)))  # idle late: the first nudge gets its time
        self.assertEqual([], self.sent())
        for api, reason in ((FakeHappy(agent={"pendingQuestionId": "q1", "status": "running_tools"}), "offene Frage"),
                            (FakeHappy(agent={"archivedAt": 1}), "archiviert"),
                            (FakeHappy(draft={"text": "half typed"}), "Entwurf")):
            with self.subTest(reason):
                (self.tmp / "state" / "state.json").unlink(missing_ok=True)
                (self.data / "telegram").unlink(missing_ok=True)
                self.assertEqual([], self.nudges(api, 0, 5))
                self.assertEqual(1, len(self.sent()))  # at once: no nudge helps here
                self.assertIn(reason, self.sent()[0])

    def test_a_nudge_whose_answer_was_lost_is_repeated_under_its_own_id(self):
        self.coords([self.happy()])
        api = FakeHappy(send_status=0)
        ids = self.nudges(api, 0, 5)
        self.assertEqual((2, 1), (len(ids), len(set(ids))))
        self.assertEqual(2, (self.tmp / "state" / "watchdog.log").read_text().count("nudge coord:auto attempt 1: wait"))
        self.nudges(FakeHappy(send_status=400), 10, 15)  # rejected: every try is logged too
        self.assertEqual(2, (self.tmp / "state" / "watchdog.log").read_text().count("attempt 1: manual"))

    def test_only_a_session_of_this_user_on_this_host_is_nudged(self):
        self.telegram()
        self.coords([self.happy("a", host="atlas"), self.happy("b", user="someone-else"), self.coord("c", seen_min=130),
                     {**self.happy("d"), "archived_at": self.iso(T0)}])
        self.beats({"coordinator": 1, "watchdog-studio": 1, "coord-e": 180})
        api = FakeHappy()
        self.assertEqual([], self.nudges(api, 0))
        self.assertEqual([], api.paths)
        # one message for the cycle, without the unregistered topic (its session may have ended for good)
        self.assertEqual(["a", "b", "c"], [line.split(": ")[1].split(" ")[0] for line in self.sent()])
        self.assertIn("ohne Lebenszeichen: coord:e", self.calls.read_text())

    def test_unreadable_register_nudges_nobody(self):
        self.coords([self.happy()])
        api = FakeHappy()
        self.assertEqual(1, len(self.nudges(api, 0)))
        (self.data / "coord-down").write_text("")
        self.assertEqual(1, len(self.nudges(api, 30, 60)))
        self.assertNotIn("ohne Lebenszeichen", self.calls.read_text())

    def test_failed_telegram_is_retried_after_an_hour(self):
        self.telegram(rc=1)
        self.beats({"coordinator": -300, "watchdog-studio": 1})  # the Stamm stays alive
        self.coords([self.coord("podcast", seen_min=130)])
        for m in (0, 5, 60):
            self.run_check(now=T0 + m * MIN)
        self.assertEqual(2, len(self.sent()))
        self.telegram()
        for m in (65, 120, 180, 240):
            self.run_check(now=T0 + m * MIN)
        self.assertEqual(3, len(self.sent()))

    def test_logs_that_cannot_grow_do_not_hold_back_the_message(self):
        self.telegram()
        self.coords([self.coord("podcast", seen_min=130, client="codex")])
        for name in ("watchdog.log", "notifications.log"):
            (self.tmp / "state" / name).mkdir(parents=True)  # no line can be written
        for m in (0, 5, 10):
            self.assertEqual(1, self.run_check(now=T0 + m * MIN)[0])
        self.assertEqual(1, len(self.sent()))
        self.assertEqual(1, (self.data / "notes").read_text().count("coord:podcast"))
        (self.tmp / "state" / "notifications.log").rmdir()
        self.run_check(now=T0 + 70 * MIN)  # the missing copy follows, the work app does not get it twice
        self.assertIn("coord:podcast", (self.tmp / "state" / "notifications.log").read_text())
        self.assertEqual(1, (self.data / "notes").read_text().count("coord:podcast"))

    def test_nothing_is_sent_while_the_state_cannot_be_saved(self):
        self.telegram()
        self.coords([self.coord("podcast", seen_min=130, client="codex")])
        blocker = self.tmp / "state" / "state.tmp"
        blocker.mkdir(parents=True)  # like a full disk: the new state cannot be written
        for m in (0, 5, 10):
            with redirect_stderr(io.StringIO()) as err:
                self.assertEqual(2, self.run_check(now=T0 + m * MIN)[0])
            self.assertIn("cannot write", err.getvalue())
        self.assertEqual([], self.sent())
        self.assertFalse((self.data / "notes").exists())
        self.assertEqual(3, self.calls.read_text().count(
            "heartbeat watchdog-studio --note findings 1 state=unwritable load1=3.50"))
        blocker.rmdir()
        for m in (15, 20):
            self.assertEqual(1, self.run_check(now=T0 + m * MIN)[0])
        self.assertEqual(1, len(self.sent()))
        self.assertEqual(3, self.calls.read_text().count("state=unwritable"))

    def full_disk(self, limit):
        """No state file of more than ``limit`` characters fits on the disk."""
        real = Path.write_text

        def write_text(path, text, *args, **kwargs):
            if path.name == "state.tmp" and len(text) > limit:
                raise OSError(errno.ENOSPC, "No space left on device")
            return real(path, text, *args, **kwargs)
        return mock.patch.object(Path, "write_text", write_text)

    def test_a_state_that_no_longer_fits_repeats_no_message(self):
        """Room for the state of a quiet cycle, not for the marks of what this one sends (all sizes up to the last)."""
        self.telegram()
        self.coords([self.coord("podcast", seen_min=130, client="codex")])
        self.run_check()
        whole = len((self.tmp / "state" / "state.json").read_text())
        for size in range(150, whole + 400, 50):
            with self.subTest(size=size):
                shutil.rmtree(self.tmp / "state")
                for path in (self.data / "notes", self.calls):
                    path.unlink(missing_ok=True)
                before = len(self.sent())
                codes = []
                with self.full_disk(size):
                    for m in (0, 5, 10):
                        with redirect_stderr(io.StringIO()):
                            codes.append(self.run_check(now=T0 + m * MIN)[0])
                notes = (self.data / "notes").read_text() if (self.data / "notes").exists() else ""
                self.assertLessEqual(len(self.sent()) - before, 1)
                self.assertLessEqual(notes.count("coord:podcast"), 1)
                # every cycle that could not keep its state says so in its heartbeat
                self.assertEqual(codes.count(2), self.calls.read_text().count("state=unwritable"))
                self.assertEqual(3, self.calls.read_text().count("heartbeat watchdog-studio"))
                self.run_check(now=T0 + 15 * MIN)  # room again: what was held back is sent, once
                self.run_check(now=T0 + 80 * MIN)
                self.assertEqual(1, len(self.sent()) - before)
                self.assertEqual(1, (self.data / "notes").read_text().count("coord:podcast"))

    def test_a_long_topic_is_named_and_a_bad_command_does_not_stop_the_check(self):
        topic = "a" * 64
        self.telegram()
        self.coords([self.coord(topic, seen_min=130)])
        good, self.env["CW_TELEGRAM_CMD"] = self.env["CW_TELEGRAM_CMD"], 'send" --to x'
        self.run_check()
        self.assertIn("telegram rc=-1", (self.tmp / "state" / "watchdog.log").read_text())
        self.assertIn("telegram_retry", (self.tmp / "state" / "state.json").read_text())
        self.env["CW_TELEGRAM_CMD"] = good
        self.run_check(now=T0 + 60 * MIN)
        self.assertIn(topic, self.sent()[0])

    def test_only_a_broken_login_goes_to_telegram(self):
        self.telegram()
        rows = [{"name": "codex", "status": "crit", "detail": "expired: secret-detail"},
                {"name": "claude-main", "status": "warn", "detail": "expires"}]
        write_python(self.bin / "auth", f"print({json.dumps(json.dumps({'rows': rows}))})\nraise SystemExit(2)\n")
        self.beats({"coordinator": 120, "watchdog-studio": 1})  # another finding: stays in the work app
        extra = {"CW_AUTH_CHECK_MIN": "60", "CW_AGENT_AUTH_BIN": str(self.bin / "auth")}
        for m in (0, 5, 65):
            self.run_check(now=T0 + m * MIN, extra=extra)
        self.assertEqual(["Anmeldung kaputt: codex auf studio. Arbeit über diese Anmeldung steht still."], self.sent())

    def test_silent_stamm_goes_to_telegram_after_two_hours(self):
        self.telegram()
        self.beats({"coordinator": 46, "watchdog-studio": 1})  # `heartbeat` opens after 45 minutes
        for m, sent in ((0, 0), (70, 0), (75, 1), (80, 1)):
            self.run_check(now=T0 + m * MIN)
            self.assertEqual(sent, len(self.sent()), m)
        self.assertEqual("Koordination still: stamm. Dort laufen keine Prüfungen.", self.sent()[0])

    def test_telegram_command_comes_from_the_site_file(self):
        with mock.patch.object(cw.after_reboot, "_SITE", {"CW_TELEGRAM_CMD": "send it"}):
            self.assertEqual("send it", cw.Config.load(None, env={}).s("TELEGRAM_CMD"))
            self.assertEqual("x", cw.Config.load(None, env={"CW_TELEGRAM_CMD": "x"}).s("TELEGRAM_CMD"))

    def test_happy_daemon_without_an_answer_is_a_finding_with_its_duration(self):
        (self.tmp / "happy" / "agent").mkdir(parents=True)
        extra = {"HAPPY_HOME_DIR": str(self.tmp / "happy")}
        with mock.patch.object(cw.after_reboot.Host, "happy_request", return_value=(0, {})) as api:
            self.assertEqual([], self.keys(self.run_check(extra=extra)[1]))
            self.assertEqual([], self.keys(self.run_check(now=T0 + 5 * MIN, extra=extra)[1]))
            _, out = self.run_check(now=T0 + 35 * MIN, extra=extra)
            self.assertEqual(["happy"], self.keys(out))
            self.assertIn("(35 min)", out)
            self.assertIn("Happy-Dienst steht", self.calls.read_text())
            api.return_value = (200, {"ready": True})
            self.assertEqual([], self.keys(self.run_check(now=T0 + 40 * MIN, extra=extra)[1]))
            self.beats({"coordinator": 1, "watchdog-studio": 1}, now=T0 + 45 * MIN)
            api.return_value = (503, {})
            self.assertEqual([], self.keys(self.run_check(now=T0 + 45 * MIN, extra=extra)[1]))  # counts anew
            # the secondary reports its own daemon too
            self.beats({"coordinator": 1, "watchdog-studio": 1}, now=T0 + 60 * MIN)
            _, out = self.run_check(now=T0 + 60 * MIN, extra={**extra, "CW_HOST": "atlas"})
            self.assertEqual(["happy"], self.keys(out))
            self.assertEqual({"/v0/health"}, {c.args[0] for c in api.call_args_list})  # asks, starts nothing

    def test_unregistered_and_archived_topic_heartbeats(self):
        self.coords([self.coord("weihnachten-2026", seen_min=600, archived=True)], archived=True)
        self.beats({"coordinator": 1, "watchdog-studio": 1, "coord-mail": 180, "coord-fotos": 30,
                    "coord-alt": 8 * 24 * 60, "coord-weihnachten-2026": 600, "coord-stamm": 300})
        rc, out = self.run_check()
        self.assertEqual((rc, self.keys(out)), (1, ["coord:mail"]))
        self.assertIn("nicht registriert", self.calls.read_text())
        # an unreadable register keeps the last known members (the archived topic too), no work-app finding
        (self.data / "coord-down").write_text("")
        rc, out = self.run_check(now=T0 + MIN, args=("check", "-v"))
        self.assertEqual(self.keys(out), ["coord:mail"])
        self.assertIn("coordinations not readable", out)
        # a host that never read the register (an older CLI) judges every heartbeat row
        (self.tmp / "state" / "state.json").unlink()
        rc, out = self.run_check(now=T0 + MIN, args=("check", "-v"))
        self.assertEqual(sorted(self.keys(out)), ["coord:mail", "coord:weihnachten-2026"])
        # COORD_STALE_MIN=0 turns the check off
        rc, out = self.run_check(now=T0 + 2 * MIN, extra={"CW_COORD_STALE_MIN": "0"})
        self.assertEqual((rc, self.keys(out)), (0, []))

    def test_register_read_failure_keeps_open_findings(self):
        self.coords([self.coord("betrieb", seen_min=None, changed_min=300)])
        rc, out = self.run_check()
        self.assertEqual(self.keys(out), ["coord:betrieb"])
        (self.data / "coord-down").write_text("")
        rc, out = self.run_check(now=T0 + 5 * MIN)
        self.assertEqual(self.keys(out), ["coord:betrieb"])  # kept open, not resolved
        (self.data / "coord-down").unlink()
        rc, out = self.run_check(now=T0 + 10 * MIN)
        self.assertEqual(self.keys(out), ["coord:betrieb"])
        self.assertEqual(1, self.calls.read_text().count("ohne Lebenszeichen: coord:betrieb"))  # told once
        self.assertNotIn("resolved coord:betrieb", (self.tmp / "state" / "watchdog.log").read_text())
        # a work-app outage keeps it open too
        (self.data / "down").write_text("")
        rc, out = self.run_check(now=T0 + 15 * MIN)
        self.assertIn("coord:betrieb", self.keys(out))
        self.assertIn("workapp", self.keys(out))
        (self.data / "down").unlink()
        rc, out = self.run_check(now=T0 + 30 * MIN)
        self.assertEqual(self.keys(out), ["coord:betrieb"])
        self.assertEqual(1, self.calls.read_text().count("ohne Lebenszeichen: coord:betrieb"))
        self.assertNotIn("resolved coord:betrieb", (self.tmp / "state" / "watchdog.log").read_text())

    def test_secondary_leaves_coordinations_to_the_primary(self):
        self.env["CW_HOST"] = "atlas"
        self.coords([self.coord("podcast", seen_min=300)])
        self.beats({"coordinator": 1, "watchdog-studio": 5, "coord-podcast": 300})
        rc, out = self.run_check()
        self.assertEqual((rc, self.keys(out)), (0, []))

    def test_host_rebooted_only_on_the_coordinator_host(self):
        self.beats({"coordinator": 30, "watchdog-studio": 1})
        rc, out = self.run_check(extra={"CW_BOOT_TIME": str(T0 - 10 * MIN), "CW_COORDINATOR_HOST": "atlas"})
        self.assertEqual((rc, self.keys(out)), (0, []))
        rc, out = self.run_check(extra={"CW_BOOT_TIME": str(T0 - 40 * MIN)})  # booted before the heartbeat
        self.assertEqual((rc, self.keys(out)), (0, []))

    def test_expired_watchdog_primary_returns_to_studio(self):
        self.flags([{"name": "watchdog_primary", "value": "atlas", "active": False,
                     "expires_at": self.iso(T0 - MIN)}])
        self.beats({"coordinator": 120, "watchdog-atlas": 1})
        rc, out = self.run_check(args=("check", "-v"))
        self.assertIn("watchdog studio (primary)", out)
        self.assertEqual((rc, self.keys(out)), (1, ["heartbeat"]))

    def test_secondary_reports_only_when_the_primary_is_stale(self):
        self.env["CW_HOST"] = "atlas"
        self.beats({"coordinator": 120, "watchdog-studio": 10})
        rc, out = self.run_check(args=("check", "-v"))
        self.assertEqual((rc, self.keys(out)), (0, []))
        self.assertIn("reporting only this host's stopped heavy-slot waiters", out)
        self.beats({"coordinator": 120, "watchdog-studio": 40})
        rc, out = self.run_check()
        self.assertEqual(sorted(self.keys(out)), ["heartbeat", "primary"])
        # watchdog_primary names atlas: atlas is primary and reports itself.
        self.flags([{"name": "watchdog_primary", "value": "atlas"}])
        rc, out = self.run_check()
        self.assertEqual(self.keys(out), ["heartbeat"])
        self.assertIn("work heartbeat watchdog-atlas", self.calls.read_text())

    def test_heartbeat_names_holders_above_a_lowered_slot_count(self):
        # Scout E 1209, bundle 10: held above slots is explained by the held_above count; held stays the
        # real total. (The clean-cycle test above is the old status without the field: no token.)
        write_python(self.bin / "heavy-slot",
                  'print(\'{"load1": 3.5, "cores": 16, "slots": 2, "held": 3, "held_above": 1, "waiting": 0,'
                  ' "max_load": 16}\')\n')
        self.run_check()
        note = self.calls.read_text().split("--note ", 1)[1].splitlines()[0]
        self.assertEqual(note, "findings 0 load1=3.50 cores=16 slots=2 held=3 held_above=1 waiting=0 max_load=16")
        write_python(self.bin / "heavy-slot",
                  'print(\'{"load1": 3.5, "cores": 16, "slots": 2, "held": 2, "held_above": 0, "waiting": 0,'
                  ' "max_load": 16}\')\n')
        self.calls.write_text("")
        self.run_check()
        note = self.calls.read_text().split("--note ", 1)[1].splitlines()[0]
        self.assertEqual(note, "findings 0 load1=3.50 cores=16 slots=2 held=2 held_above=0 waiting=0 max_load=16")

    def test_heartbeat_names_the_exclusive_waiters(self):
        write_python(self.bin / "heavy-slot",
                  'print(\'{"load1": 3.5, "cores": 16, "slots": 2, "held": 2, "waiting": 9, "waiting_exclusive": 8,'
                  ' "stopped": 0, "max_load": 16}\')\n')
        self.run_check()
        note = self.calls.read_text().split("--note ", 1)[1].splitlines()[0]
        self.assertEqual(note, "findings 0 load1=3.50 cores=16 slots=2 held=2 waiting=9 waiting_exclusive=8"
                               " stopped=0 max_load=16")

    def test_stopped_waiter_is_counted_apart_and_a_finding_after_an_hour(self):
        # Scout J 1210, bundle 6: a stopped waiter (PID 79201 on 2026-12-09) no longer counts as waiting.
        def status(stopped):
            snap = {"load1": 3.5, "cores": 16, "slots": 3, "held": 3, "held_above": 0, "waiting": 0,
                    "stopped": len(stopped), "stopped_waiters": stopped, "max_load": 16}
            write_python(self.bin / "heavy-slot", f"print({json.dumps(json.dumps(snap))})\n")

        def note():
            text = self.calls.read_text().split("--note ")[-1].splitlines()[0]
            self.calls.write_text("")
            return text

        line = "pid 79201 since 03:00:00: pytest"
        status([line])
        rc, out = self.run_check()
        self.assertEqual((rc, self.keys(out)), (0, []))
        self.assertEqual(note(), "findings 0 load1=3.50 cores=16 slots=3 held=3 held_above=0 waiting=0 stopped=1"
                                 " max_load=16")
        # still stopped 59 minutes later: no finding yet; at 60 minutes one
        self.beats({"coordinator": 1, "watchdog-studio": 1}, now=T0 + 59 * MIN)
        self.assertEqual(self.keys(self.run_check(now=T0 + 59 * MIN)[1]), [])
        note()
        self.beats({"coordinator": 1, "watchdog-studio": 1}, now=T0 + 60 * MIN)
        rc, out = self.run_check(now=T0 + 60 * MIN)
        self.assertEqual((rc, self.keys(out)), (1, ["stopped-waiter:79201"]))
        self.assertIn("waiter-stopped", out)
        self.assertIn("waiter on studio stopped (ps state T) for 60 min: pid 79201 since 03:00:00: pytest", out)
        self.assertTrue(note().startswith("findings 1 "))
        # an unreadable status keeps the finding open; a resumed waiter closes it
        write_python(self.bin / "heavy-slot", "raise SystemExit(2)\n")
        self.beats({"coordinator": 1, "watchdog-studio": 1}, now=T0 + 61 * MIN)
        self.assertEqual(self.keys(self.run_check(now=T0 + 61 * MIN)[1]), ["stopped-waiter:79201"])
        # also when the limit was raised meanwhile: only a fresh reading may close or reopen it
        self.assertEqual(self.keys(self.run_check(now=T0 + 61 * MIN, extra={"CW_STOPPED_WAITER_MIN": "90"})[1]),
                         ["stopped-waiter:79201"])
        status([])
        self.assertEqual(self.keys(self.run_check(now=T0 + 61 * MIN)[1]), [])
        status([line])  # stopped again: the hour starts anew
        self.beats({"coordinator": 1, "watchdog-studio": 1}, now=T0 + 90 * MIN)
        self.assertEqual(self.keys(self.run_check(now=T0 + 90 * MIN)[1]), [])
        # a failed read never opens a finding, even past the hour of the last good reading;
        # ps without an answer (stopped_waiters null) counts as a failed read
        write_python(self.bin / "heavy-slot", "raise SystemExit(2)\n")
        self.beats({"coordinator": 1, "watchdog-studio": 1}, now=T0 + 151 * MIN)
        self.assertEqual(self.keys(self.run_check(now=T0 + 151 * MIN)[1]), [])
        write_python(self.bin / "heavy-slot", 'print(\'{"load1": 1.0, "cores": 16, "waiting": 1, "stopped": null,'
                                           ' "stopped_waiters": null}\')\n')
        self.assertEqual(self.keys(self.run_check(now=T0 + 151 * MIN)[1]), [])
        self.assertEqual(note(), "findings 0 load1=1.00 cores=16 waiting=1")
        status([line])  # read again: still stopped since T0 + 90 min
        self.assertEqual(self.keys(self.run_check(now=T0 + 151 * MIN)[1]), ["stopped-waiter:79201"])

    def test_the_secondary_reports_its_own_agent_logins(self):
        stub = self.tmp / "agent-auth-stub"
        stub.write_text('print(\'{"rows": [{"name": "claude-main", "status": "crit", "detail": "x"}]}\')\n'
                        "raise SystemExit(2)\n")
        self.flags([{"name": "watchdog_primary", "value": "atlas"}])
        self.beats({"coordinator": 120, "watchdog-atlas": 1})
        rc, out = self.run_check(extra={"CW_AUTH_CHECK_MIN": "60", "CW_AGENT_AUTH_BIN": str(stub)})
        self.assertEqual((rc, self.keys(out)), (1, ["agent-auth:claude-main:crit"]))

    def test_the_secondary_reports_its_own_stopped_waiters(self):
        snap = {"load1": 1.0, "cores": 18, "waiting": 0, "stopped": 1,
                "stopped_waiters": ["pid 4242 since 01:00:00: cargo test"]}
        write_python(self.bin / "heavy-slot", f"print({json.dumps(json.dumps(snap))})\n")
        self.flags([{"name": "watchdog_primary", "value": "atlas"}])
        self.beats({"coordinator": 120, "watchdog-atlas": 1})
        self.assertEqual(self.keys(self.run_check()[1]), [])
        self.beats({"coordinator": 120, "watchdog-atlas": 1}, now=T0 + 60 * MIN)
        rc, out = self.run_check(now=T0 + 60 * MIN)
        # the shared findings (the coordinator heartbeat) stay the primary's; the local one is reported
        self.assertEqual((rc, self.keys(out)), (1, ["stopped-waiter:4242"]))

    def test_heartbeat_sends_no_load_average_as_busy_cpus_without_heavy_slot(self):
        write_python(self.bin / "heavy-slot", "raise SystemExit(2)\n")
        self.run_check()
        note = self.calls.read_text().split("--note ", 1)[1].splitlines()[0]
        self.assertRegex(note, r"^findings 0 cores=\d+$")

    def test_unreachable_work_app_is_a_finding(self):
        (self.data / "down").write_text("")
        rc, out = self.run_check()
        self.assertIn("workapp", self.keys(out))

    def notes(self):
        """The notes the work app took."""
        path = self.data / "notes"
        return path.read_text().splitlines() if path.exists() else []

    def state(self):
        return json.loads((self.tmp / "state" / "state.json").read_text())

    def cycles(self, minutes, down=(), extra=None):
        """One check at each minute after T0, with the work app away at those in ``down``."""
        marker = self.data / "down"
        for m in minutes:
            marker.touch() if m in down else marker.unlink(missing_ok=True)
            self.beats({"coordinator": 50, "watchdog-studio": 1}, now=T0 + m * MIN)
            _, out = self.run_check(now=T0 + m * MIN, extra=extra)
        return self.keys(out)

    def test_an_outage_keeps_every_finding_read_from_the_work_app(self):
        self.env["CW_HOST"] = "atlas"
        self.run_check(now=T0 - 3600)
        self.beats({"coordinator": 50, "watchdog-studio": 40})
        ended = {"attempt_id": "a1", "host": "atlas", "finished_at": self.iso(T0 - 40 * MIN)}
        self.runs("unacked", [
            {"name": "w1", "state": "finished", "current_attempt": None, "last_attempt": ended},
            {"name": "w2", "state": "unknown", "current_attempt": None, "last_attempt": ended}])
        self.runs("active", [{"name": "h1", "current_attempt": {
            "attempt_id": "b1", "host": "atlas", "state": "running", "heartbeat_at": self.iso(T0 - 20 * MIN)}}])
        expected = ["heartbeat", "primary", "stuck:h1", "unacked:w1", "unknown:w2"]
        _, out = self.run_check()
        self.assertEqual(expected, sorted(self.keys(out)))
        (self.data / "down").touch()
        _, out = self.run_check(now=T0 + 5 * MIN)
        self.assertEqual(sorted([*expected, "usage-check", "workapp"]), sorted(self.keys(out)))
        self.assertEqual({T0}, {self.state()["findings"][key]["first_seen"] for key in expected})
        self.assertNotIn("resolved", (self.tmp / "state" / "watchdog.log").read_text())
        # a readable cycle resolves what is over
        (self.data / "down").unlink()
        self.runs("unacked", [])
        self.beats({"coordinator": 1, "watchdog-studio": 40}, now=T0 + 10 * MIN)
        _, out = self.run_check(now=T0 + 10 * MIN)
        self.assertTrue({"heartbeat", "unacked:w1", "unknown:w2"}.isdisjoint(self.keys(out)))

    def test_failed_reads_neither_repeat_nor_hold_back_a_notification(self):
        self.assertEqual(["heartbeat"], self.cycles(range(0, 121, 5), down={30, 70, 100}))
        self.assertEqual(1, len(self.notes()), self.notes())

    def test_a_work_app_that_keeps_failing_is_reported_once(self):
        minutes = range(0, 241, 5)
        self.cycles(minutes, down=set(minutes[::3]))
        self.assertEqual(1, sum("work app not readable" in n for n in self.notes()), self.notes())
        self.assertEqual(1, sum("heartbeat: " in n for n in self.notes()), self.notes())

    def test_a_short_outage_is_not_reported_and_resolves(self):
        self.assertIn("workapp", self.cycles((0, 5, 10, 15), down={0, 5}))
        self.assertNotIn("workapp", self.cycles((20,)))
        self.assertFalse([n for n in self.notes() if "not readable" in n])

    def test_a_note_the_work_app_refused_is_sent_again(self):
        box = lambda: self.state().get("outbox", [])  # noqa: E731
        self.cycles(range(0, 61, 5), down=set(range(0, 61, 5)))
        self.assertEqual([], self.notes())
        self.assertEqual(1, len(box()))
        self.cycles((65,))
        self.assertEqual(1, len(self.notes()))
        self.assertIn("work app not readable", self.notes()[0])
        self.assertIn("verspätet", self.notes()[0])
        self.assertEqual([], box())
        log = (self.tmp / "state" / "notifications.log").read_text()
        self.assertEqual(1, log.count("work app not readable"))  # logged once, at the time

    def test_a_note_refused_again_waits_an_hour(self):
        (self.data / "note-down").touch()
        self.cycles((0, 15, 20))  # refused at 15 and again at 20
        self.assertEqual(T0 + 80 * MIN, self.state()["outbox"][0]["retry_at"])
        (self.data / "note-down").unlink()
        self.cycles((75,))
        self.assertEqual([], self.notes())
        self.cycles((80, 85))
        self.assertEqual(1, len(self.notes()))
        self.assertNotIn("outbox", self.state())

    def test_an_owner_step_note_is_sent_again(self):
        self.coords([self.coord("podcast", seen_min=130)])
        (self.data / "note-down").touch()
        self.run_check()
        (self.data / "note-down").unlink()
        self.run_check(now=T0 + 5 * MIN)
        self.assertEqual(1, len(self.notes()))
        self.assertIn("coord:podcast", self.notes()[0])

    def test_a_long_note_keeps_its_end(self):
        cfg = cw.Config.load(None, env=self.env)
        self.assertTrue(cw.work_note(cfg, "Titel", "f" * 4000 + " | Diagnose: Ergebnis | /pfad/diag-1", T0))
        note = self.notes()[0].removeprefix("note coord-watchdog ")
        self.assertLessEqual(len(note), 1500)
        self.assertTrue(note.startswith("Titel: fff"))
        self.assertTrue(note.endswith("| Diagnose: Ergebnis | /pfad/diag-1"))

    def test_the_outbox_of_the_check_is_validated(self):
        note = {"title": "t", "body": "b", "logged": True, "noted": False}
        self.assertTrue(cw.valid_state({"findings": {}, "outbox": [note]}, daily_file=False))
        self.assertFalse(cw.valid_state({"findings": {}, "outbox": [None]}, daily_file=False))
        self.assertFalse(cw.valid_state({"outbox": [note]}, daily_file=False))  # the daily state's shape

    def test_restart_feeder_refuses_and_brief_is_the_workapp_one(self):
        rc, out = self.run_check(args=("restart-feeder",))
        self.assertEqual(rc, 1)
        cfg = cw.Config.load(None, env=self.env)
        text = cw.render_brief(cfg, [cw.Finding("unknown:w3", "run-unknown", "x")], self.tmp)
        self.assertIn("work run show", text)
        self.assertNotIn("feeder", text.lower().replace("restart-feeder", ""))


class SwitchFileTest(unittest.TestCase):
    def test_the_host_switch_file_sets_the_default_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            switch = Path(tmp) / "source"
            with mock.patch.dict(os.environ, {"COORD_SOURCE_FILE": str(switch)}):
                self.assertFalse(cw.Config.load(None, env={}).workapp)
                switch.write_text("workapp\n")
                self.assertTrue(cw.Config.load(None, env={}).workapp)
                self.assertFalse(cw.Config.load(None, env={"CW_SOURCE": "file"}).workapp)
                switch.write_text("junk\n")
                with self.assertRaises(cw.ConfigError):
                    cw.Config.load(None, env={})


if __name__ == "__main__":
    unittest.main()


class DailyTest(unittest.TestCase):
    """The daily duties: harness-problem digest (work-app runs API) and the lock audit."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="cw-daily-"))
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        self.data = self.tmp / "data"
        (self.data / "show").mkdir(parents=True)
        self.calls = self.tmp / "calls.log"
        # `work run list --since X --json` -> data/runs.json, `work run show NAME --json` -> data/show/NAME.json
        write_exe(self.bin / "work",
                  f'echo "work $*" >> {self.calls}\n'
                  f'[ -e {self.data}/down ] && {{ echo "unreachable" >&2; exit 1; }}\n'
                  'case "$1 $2" in\n'
                  '  "flag list") echo \'{"flags": []}\' ;;\n'
                  f'  "heartbeats --json") cat {self.data}/heartbeats.json ;;\n'
                  '  "run list")\n'
                  f'    case "$*" in *--active*) [ -e {self.data}/active-down ] && exit 1; echo \'{{"runs": []}}\' ;;'
                  ' *--unacknowledged*) echo \'{"runs": []}\' ;;'
                  f' *) [ -e {self.data}/runs-down ] && exit 1; cat {self.data}/runs.json ;; esac ;;\n'
                  f'  "run show") cat {self.data}/show/$3.json ;;\n'
                  f'  "note coord-watchdog") [ -e {self.data}/note-down ] && exit 1;'
                  f' case "$3" in *"(2/"*) [ -e {self.data}/note2-down ] && exit 1 ;; esac ;;\n'
                  'esac\nexit 0\n')
        self.audit_out = self.tmp / "audit.json"
        self.audit_rc = self.tmp / "audit.rc"
        self.audit_rc.write_text("0")
        write_python(self.bin / "lock-audit",  # run as PYTHON_BIN <bin> ... : a python script
                  "import sys, pathlib\n"
                  f"pathlib.Path({str(self.tmp / 'audit.args')!r}).write_text(' '.join(sys.argv[1:]))\n"
                  f"print(pathlib.Path({str(self.audit_out)!r}).read_text())\n"
                  f"sys.exit(int(pathlib.Path({str(self.audit_rc)!r}).read_text()))\n")
        (self.tmp / "repo-a").mkdir()
        beats = [{"agent": a, "last_seen": cw.iso_utc(T0), "note": ""} for a in ("coordinator", "watchdog-studio")]
        (self.data / "heartbeats.json").write_text(json.dumps({"heartbeats": beats}))
        self.reports([])
        self.audit([])
        self.env = {
            "CW_SOURCE": "workapp", "CW_HOST": "studio", "CW_STATE_DIR": str(self.tmp / "state"),
            "CW_COORD_DIR": str(self.tmp / "gone"), "CW_LOAD_THRESHOLD": "15",
            "CW_SWAPUSAGE": "total = 1024.00M  used = 252.88M  free = 771.12M  (encrypted)",
            "CW_WORK_BIN": str(self.bin / "work"),
            "CW_DIAG_ENABLED": "0", "CW_HEAVY_SLOT_BIN": str(self.tmp / "none"),
            "CW_LOCK_AUDIT_BIN": str(self.bin / "lock-audit"),
            "CW_LOCK_AUDIT_PATHS": f"{self.tmp}/repo-a {self.tmp}/missing",
            "CW_LOCK_AUDIT_ALLOWLIST": str(self.tmp / "no-allowlist.toml"),
            "CW_DAILY_DETACH": "0",  # inline after the check; test_detached_child covers the default
        }

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def reports(self, runs):
        """runs: [(name, [(attempt_id, finished_ts, report)])]; the last attempt is the newest."""
        rows = []
        for name, attempts in runs:
            details = [{"attempt_id": a, "finished_at": cw.iso_utc(f) if f is not None else None,
                        "report": r} for a, f, r in attempts]
            last = {key: details[-1][key] for key in ("attempt_id", "finished_at")} if details else None
            rows.append({"name": name, "last_attempt": last})
            (self.data / "show" / f"{name}.json").write_text(json.dumps({"name": name, "attempts": details}))
        (self.data / "runs.json").write_text(json.dumps({"runs": rows, "count": len(rows), "truncated": False}))

    def audit(self, findings, errors=(), rc=None):
        self.audit_out.write_text(json.dumps({"findings": findings, "errors": list(errors)}))
        self.audit_rc.write_text(str(rc if rc is not None else (2 if errors else 1 if findings else 0)))

    @staticmethod
    def report(*problems):
        rows = "\n".join(f"{n}. {p}" for n, p in enumerate(problems, 1))
        return ("done\n\n## Runner review relay\n1. round 1 CLEAN\n\n" + cw.PROBLEMS_HEADING
                + "\nRecorded by the worker with `agent-run problem` during this attempt, in that order:\n"
                + rows + "\n2. (line dropped: not a recorded line)\n\n## Runner closeout\n1. not a problem\n")

    def run_check(self, now=T0, extra=None):
        beats = [{"agent": a, "last_seen": cw.iso_utc(now), "note": ""} for a in ("coordinator", "watchdog-studio")]
        (self.data / "heartbeats.json").write_text(json.dumps({"heartbeats": beats}))
        out = io.StringIO()
        with mock.patch.dict(os.environ, dict(self.env, CW_NOW=str(now), **(extra or {}))), redirect_stdout(out):
            rc = cw.main(["check"])
        return rc

    def test_state_read_failure_and_recovery(self):
        directory = self.tmp / "state"
        directory.mkdir()
        regular, daily = directory / "state.json", directory / "daily.json"
        finding = {"first_seen": T0 - 3600, "diag": "disabled", "notified": True}
        result = cw.CheckResult()
        result.add("incident", "test", "still open")
        note = {"title": "pending", "body": "deliver once"}
        self.env.update(CW_NOW=str(T0), CW_LOCK_AUDIT_INTERVAL_MIN="0", CW_PROBLEMS_INTERVAL_MIN="0")
        read = Path.read_text
        for broken, command, fail_at in [(regular, "check", 1), (daily, "check", 1),
                                         (daily, "check", 2), (daily, "daily", 1)]:
            with self.subTest(file=broken.name, command=command, fail_at=fail_at):
                self.calls.write_text("")
                cw.save_state(regular, {"findings": {"incident": finding}})
                cw.save_state(daily, {"outbox": [note], "harness_problems": {"seen": {"a": T0}}})
                original = broken.read_bytes()
                reads = 0

                def fail_once(path, *args, broken=broken, fail_at=fail_at, **kwargs):
                    nonlocal reads
                    if path == broken:
                        reads += 1
                        if reads == fail_at:
                            raise OSError("temporary failure")
                    return read(path, *args, **kwargs)

                err = io.StringIO()
                with mock.patch.dict(os.environ, self.env), redirect_stderr(err), redirect_stdout(io.StringIO()), \
                        mock.patch.object(cw, "run_checks", return_value=result) as checks, \
                        mock.patch.object(cw, "notify") as notify, mock.patch.object(Path, "read_text", fail_once):
                    self.assertEqual(2, cw.main([command]))
                    self.assertIn(str(broken), err.getvalue())
                    self.assertEqual(original, broken.read_bytes())
                    self.assertEqual(int(broken == regular), len(self.notes()))
                    self.assertEqual(int(command == "check" and broken == daily), checks.call_count)
                    self.assertEqual(1, cw.main(["check"]))
                    notify.assert_not_called()
                self.assertEqual(1, len(self.notes()))
                self.assertEqual({"a": T0}, cw.load_state(daily)["harness_problems"]["seen"])
                self.assertNotIn("outbox", cw.load_state(daily))
                recovered = cw.load_state(regular)["findings"]["incident"]
                for key, value in finding.items():
                    self.assertEqual(value, recovered[key])

    def test_no_daily_duty_starts_while_its_result_cannot_be_kept(self):
        (self.tmp / "state" / "daily.tmp").mkdir(parents=True)
        self.audit([self.finding("filelock", "GHSA-a")])
        with redirect_stderr(io.StringIO()) as err:
            self.assertEqual(2, self.run_check())
        self.assertIn("daily.json", err.getvalue())
        self.assertFalse((self.tmp / "audit.args").exists())
        self.assertEqual([], self.notes())
        (self.tmp / "state" / "daily.tmp").rmdir()
        self.run_check(now=T0 + 300)
        self.assertEqual(1, len(self.notes()))

    def test_regular_state_retains_cursors_from_before_daily_split(self):
        directory = self.tmp / "state"
        directory.mkdir()
        path = directory / "state.json"
        legacy = {"harness_problems": {"seen": {"old": T0}}, "lock_audit": {"known": {}}}
        cw.save_state(path, {"findings": {}, **legacy})
        self.assertEqual(0, self.run_check())
        for key, cursor in legacy.items():
            self.assertEqual(cursor, cw.load_state(path)[key])

    def test_invalid_state_stops_before_checks_or_delivery(self):
        directory = self.tmp / "state"
        directory.mkdir()
        for command, name, invalid in [("check", "state.json", b'{"findings": []}'),
                                       ("daily", "daily.json", b'{"outbox": [null]}')]:
            path = directory / name
            for raw in (b'{"private":', b'[]', b'\xff', invalid):
                with self.subTest(command=command, raw=raw):
                    path.write_bytes(raw)
                    err = io.StringIO()
                    with mock.patch.dict(os.environ, self.env), redirect_stderr(err), \
                            mock.patch.object(cw, "run_checks") as checks, mock.patch.object(cw, "daily") as duties:
                        args = ["check", "--dry-run"] if command == "check" else ["daily"]
                        self.assertEqual(2, cw.main(args))
                        checks.assert_not_called()
                        duties.assert_not_called()
                    self.assertIn(str(path), err.getvalue())
                    self.assertNotIn("private", err.getvalue().replace(str(path), ""))
                    self.assertEqual(raw, path.read_bytes())

    def notes(self):
        """The work-app notes of the calls log (a note may span several lines)."""
        text = self.calls.read_text() if self.calls.exists() else ""
        entries = []
        for line in text.splitlines():
            if line.startswith("work "):
                entries.append(line)
            elif entries:
                entries[-1] += "\n" + line
        return [e for e in entries if e.startswith("work note coord-watchdog")]

    def test_heading_matches_the_runner(self):
        sys.path.insert(0, str(TOOL.parent / "agent-run"))
        from agent_run import problems
        self.assertEqual(problems.HEADING, cw.PROBLEMS_HEADING)

    def test_three_reports_two_same_problems_counted_2_and_1_then_nothing(self):
        stall = "codex-review-loop stalled twice in the sandbox, used the relay instead"
        self.reports([
            ("r1", [("a1", T0 - 3600, self.report(stall))]),
            ("r2", [("a2", T0 - 1800, self.report("heavy-slot  queue  hung for 2 h"))]),
            ("r3", [("a0", T0 - 7200, "first attempt, no section"),
                    ("a3", T0 - 600, self.report(stall.upper()))]),
        ])
        self.run_check(extra={"CW_LOCK_AUDIT_INTERVAL_MIN": "0"})
        notes = self.notes()
        self.assertEqual(1, len(notes), notes)
        body = self.calls.read_text()
        self.assertIn("3 Meldung(en) in 3 Bericht(en)", body)
        self.assertIn(f"2x {stall} (runs: r1, r3)", body)
        self.assertIn("1x heavy-slot queue hung for 2 h (runs: r2)", body)
        self.assertNotIn("not a problem", body)
        # the next day, no new report: nothing is reported, and no report is read again
        self.calls.unlink()
        self.run_check(now=T0 + 86400, extra={"CW_LOCK_AUDIT_INTERVAL_MIN": "0"})
        self.assertEqual([], self.notes())
        self.assertNotIn("run show", self.calls.read_text())
        # a new attempt of a known run is read; the earlier attempts are not counted again
        self.reports([("r1", [("a1", T0 - 3600, self.report(stall)),
                              ("a4", T0 + 2 * 86400 - 60, self.report("relay refused the base"))])])
        self.calls.unlink()
        self.run_check(now=T0 + 2 * 86400, extra={"CW_LOCK_AUDIT_INTERVAL_MIN": "0"})
        body = self.calls.read_text()
        self.assertIn("1 Meldung(en) in 1 Bericht(en)", body)
        self.assertNotIn(stall, body)

    def test_active_retry_does_not_hide_the_previous_report(self):
        day = 86400
        first = ("a1", T0 - day // 2, self.report("first issue"))
        self.reports([("retry", [first, ("a2", None, "")]), ("queued", [])])
        extra = {"CW_LOCK_AUDIT_INTERVAL_MIN": "0"}
        self.run_check(extra=extra)
        self.assertEqual(1, len(self.notes()))
        self.assertIn("1x first issue", self.notes()[0])
        self.assertNotIn("run show queued", self.calls.read_text())

        self.run_check(now=T0 + day, extra=extra)
        self.assertEqual(1, len(self.notes()))

        second = ("a2", T0 + 2 * day - 60, self.report("second issue"))
        self.reports([("retry", [first, second])])
        self.run_check(now=T0 + 2 * day, extra=extra)
        self.assertEqual(2, len(self.notes()))
        self.assertIn("1x second issue", self.notes()[1])
        self.assertNotIn("first issue", self.notes()[1])

    def test_active_detail_failure_retries_without_reopening_known_runs(self):
        extra = {"CW_LOCK_AUDIT_INTERVAL_MIN": "0"}
        known = [(f"done{i}", [(f"d{i}", T0 - 60, "")]) for i in range(50)]
        self.reports(known)
        self.run_check(extra=extra)
        cursor = self.tmp / "state" / "daily.json"
        before = json.loads(cursor.read_text())["harness_problems"]
        self.assertEqual(50, len(before["seen"]))

        now = T0 + 86400
        self.calls.unlink()
        self.reports(known + [("new", [("n", now - 60, self.report("new issue"))]),
                              ("retry", [("a1", now - 120, self.report("first issue")), ("a2", None, "")])])
        detail = self.data / "show" / "retry.json"
        saved = detail.read_text()
        detail.write_text("invalid json")
        self.run_check(now=now, extra=extra)
        self.assertEqual(2, self.calls.read_text().count("work run show "))
        self.assertEqual([], self.notes())
        self.assertEqual(dict(before, retry_at=now + 3600), json.loads(cursor.read_text())["harness_problems"])

        detail.write_text(saved)
        self.run_check(now=now + 3600, extra=extra)
        self.assertEqual(4, self.calls.read_text().count("work run show "))
        self.assertEqual(1, len(self.notes()))
        self.assertIn("1x new issue", self.notes()[0])
        self.assertIn("1x first issue", self.notes()[0])

    def test_once_a_day_and_not_on_the_secondary(self):
        self.reports([("r1", [("a1", T0 - 60, self.report("x failed"))])])
        self.run_check(extra={"CW_LOCK_AUDIT_INTERVAL_MIN": "0"})
        self.calls.unlink()
        self.reports([("r2", [("a2", T0 + 60, self.report("y failed"))])])
        self.run_check(now=T0 + 300, extra={"CW_LOCK_AUDIT_INTERVAL_MIN": "0"})
        self.assertNotIn("run show", self.calls.read_text())
        self.calls.unlink()
        self.run_check(now=T0 + 86400, extra={"CW_HOST": "atlas", "CW_STATE_DIR": str(self.tmp / "s2"),
                                              "CW_LOCK_AUDIT_INTERVAL_MIN": "0"})
        self.assertNotIn("run show", self.calls.read_text())  # the primary studio is fresh

    def test_secret_shaped_text_is_not_passed_on(self):
        token = "ghp_" + "a1B2" * 9
        self.reports([("r1", [("a1", T0 - 60, self.report(f"auth failed with {token}",
                                                          "value [REDACTED:token] in the log", "ok line"))])])
        self.run_check(extra={"CW_LOCK_AUDIT_INTERVAL_MIN": "0"})
        state_dir = self.tmp / "state"
        everything = self.calls.read_text() + "".join(p.read_text() for p in state_dir.iterdir() if p.is_file())
        self.assertNotIn(token, everything)
        self.assertNotIn("REDACTED", everything)
        self.assertIn("1x ok line", everything)
        self.assertIn("2 wegen Secret-Verdacht nicht weitergegeben", everything)

    def test_malformed_digest_rows_keep_the_cursor_and_the_audit_still_runs(self):
        for n, bad in enumerate(([1], {"attempt_id": "a1", "finished_at": "yesterday"})):
            (self.data / "runs.json").write_text(json.dumps({"runs": [{"name": "r1", "last_attempt": bad}]}))
            self.audit([self.finding("filelock", "GHSA-a")])
            self.run_check(extra={"CW_STATE_DIR": str(self.tmp / f"m{n}")})
            state = json.loads((self.tmp / f"m{n}" / "daily.json").read_text())
            self.assertEqual({"first": T0 - 86400, "retry_at": T0 + 3600}, state["harness_problems"], n)
            self.assertIn("lock_audit", state)
        self.reports([("r1", [("a1", T0 - 60, self.report("x failed"))])])
        self.run_check()
        # a duty that crashes otherwise is logged and retried; the other one still runs
        (self.tmp / "audit.args").unlink()
        with mock.patch.object(cw, "daily_problems", side_effect=RuntimeError("boom")):
            self.run_check(now=T0 + 2 * 86400)
        state = json.loads((self.tmp / "state" / "daily.json").read_text())
        self.assertEqual(T0 + 2 * 86400 + 3600, state["harness_problems"]["retry_at"])
        self.assertTrue((self.tmp / "audit.args").exists())
        self.assertIn("daily harness_problems failed: RuntimeError: boom",
                      (self.tmp / "state" / "watchdog.log").read_text())

    def test_unreadable_work_app_keeps_the_cursor_and_retries_later(self):
        self.reports([("r1", [("a1", T0 - 60, self.report("x failed"))])])
        (self.data / "runs-down").touch()
        self.run_check(extra={"CW_LOCK_AUDIT_INTERVAL_MIN": "0"})
        state = json.loads((self.tmp / "state" / "daily.json").read_text())
        self.assertEqual({"first": T0 - 86400, "retry_at": T0 + 3600}, state["harness_problems"])
        (self.data / "runs-down").unlink()
        self.calls.unlink()
        self.run_check(now=T0 + 600, extra={"CW_LOCK_AUDIT_INTERVAL_MIN": "0"})
        self.assertEqual([], self.notes())
        self.run_check(now=T0 + 3700, extra={"CW_LOCK_AUDIT_INTERVAL_MIN": "0"})
        self.assertIn("1x x failed", self.calls.read_text())

    def test_daily_duties_only_on_daily_host(self):
        self.reports([("r1", [("a1", T0 - 60, self.report("x failed"))])])
        for host, state in (("atlas", "s-a"), ("studio", "s-b")):
            # also when the work app cannot be read at all: the host alone decides
            (self.data / "down").touch()
            self.run_check(extra={"CW_HOST": host, "CW_STATE_DIR": str(self.tmp / state)})
            self.assertEqual(host == "studio", (self.tmp / "audit.args").exists(), host)
            self.assertEqual(host == "studio", (self.tmp / state / "daily.json").exists(), host)
        self.assertNotIn("run show", self.calls.read_text())  # the digest itself could not read
        (self.tmp / "audit.args").unlink()
        self.run_check(extra={"CW_HOST": "atlas", "CW_DAILY_HOST": "atlas", "CW_STATE_DIR": str(self.tmp / "s-c")})
        self.assertTrue((self.tmp / "audit.args").exists())

    def test_detached_child_runs_the_duties_and_the_check_returns_first(self):
        import time as _time
        self.audit([self.finding("filelock", "GHSA-a")])
        release = self.tmp / "release"
        slow = write_python(self.bin / "slow-audit",  # a python script: waits until released (at most 30 s)
                         "import pathlib, runpy, sys, time\n"
                         f"for _ in range(600):\n    if pathlib.Path({str(release)!r}).exists(): break\n"
                         "    time.sleep(0.05)\n"
                         f"sys.argv[0] = {str(self.bin / 'lock-audit')!r}\n"
                         f"runpy.run_path({str(self.bin / 'lock-audit')!r}, run_name='__main__')\n")
        extra = {"CW_PROBLEMS_INTERVAL_MIN": "0", "CW_DAILY_DETACH": "1", "CW_LOCK_AUDIT_BIN": str(slow)}
        self.run_check(extra=extra)
        daily_json = self.tmp / "state" / "daily.json"
        # the check has returned while the audit is still held open
        self.assertFalse(daily_json.exists())
        self.assertNotIn("GHSA-a", self.calls.read_text())
        release.touch()
        for _ in range(400):  # until the child has sent the note and saved the drained outbox
            if daily_json.exists() and "GHSA-a" in self.calls.read_text() \
                    and "outbox" not in json.loads(daily_json.read_text() or "{}"):
                break
            _time.sleep(0.05)
        self.assertIn("lock_audit", json.loads(daily_json.read_text()))
        self.assertNotIn("outbox", json.loads(daily_json.read_text()))  # drained: the note was accepted
        self.assertIn("GHSA-a", self.calls.read_text())
        # not due any more: the next cycle starts no child
        (self.tmp / "audit.args").unlink()
        self.run_check(now=T0 + 300, extra=extra)
        _time.sleep(0.5)
        self.assertFalse((self.tmp / "audit.args").exists())

    def test_daily_duties_run_after_the_check_released_its_lock(self):
        import fcntl
        seen = {}
        real = cw.daily

        def probe(cfg, state, now, save=lambda: None):
            with open(self.tmp / "state" / "lock", "w") as fh:
                try:
                    fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    seen["check_lock_free"] = True
                except OSError:
                    seen["check_lock_free"] = False
            seen["check_state_saved"] = (self.tmp / "state" / "state.json").exists()
            real(cfg, state, now, save)

        with mock.patch.object(cw, "daily", probe):
            self.run_check()
        self.assertEqual({"check_lock_free": True, "check_state_saved": True}, seen)
        self.assertNotIn("lock_audit", json.loads((self.tmp / "state" / "state.json").read_text()))
        self.assertIn("lock_audit", json.loads((self.tmp / "state" / "daily.json").read_text()))
        # a daily run still holding its lock makes the next cycle skip the duties; they stay due
        with open(self.tmp / "state" / "daily.lock", "w") as fh:
            fcntl.flock(fh, fcntl.LOCK_EX)
            (self.tmp / "audit.args").unlink()
            self.run_check(now=T0 + 2 * 86400)
            self.assertFalse((self.tmp / "audit.args").exists())
        self.run_check(now=T0 + 2 * 86400 + 300)
        self.assertTrue((self.tmp / "audit.args").exists())

    def finding(self, pkg, fid, version="1.0", sev="HIGH", fixed="1.1", lockfile="/p/repo-a/uv.lock"):
        return {"lockfile": lockfile, "ecosystem": "PyPI", "package": pkg, "version": version, "id": fid,
                "aliases": [], "severity": sev, "fixed": fixed, "group": "main", "summary": "", "allowed": ""}

    def test_go_public_only_for_the_owner_repos(self):
        real = {k: v for k, v in self.env.items() if k != "CW_LOCK_AUDIT_PATHS"}
        (self.tmp / "projects" / "podcast").mkdir(parents=True)
        with mock.patch.object(cw, "HOME", self.tmp), mock.patch.dict(cw.DEFAULTS, {"LOCK_AUDIT_PATHS": (
                f"{self.tmp}/projects/podcast", "str")}):
            for extra, want in (({}, True), ({"CW_LOCK_AUDIT_GO_PUBLIC": "0"}, False),
                                ({"CW_LOCK_AUDIT_PATHS": f"{self.tmp}/projects/podcast {self.tmp}/other"}, False),
                                ({"CW_LOCK_AUDIT_PATHS": f"{self.tmp}/projects/podcast {self.tmp}/other",
                                  "CW_LOCK_AUDIT_GO_PUBLIC": "1"}, True)):
                cmd = cw.lock_audit_cmd(cw.Config.load(None, dict(real, **extra)))
                self.assertEqual(want, "--go-public" in cmd, extra)
                self.assertEqual(["--", f"{self.tmp}/projects/podcast"], cmd[-2:])

    def test_lock_audit_takes_more_paths_from_the_site_file(self):
        (self.tmp / "more").mkdir()
        site = {"CW_LOCK_AUDIT_MORE_PATHS": f"{self.tmp}/more {self.tmp}/gone"}
        with mock.patch.object(cw.after_reboot, "_SITE", site):
            cfg = cw.Config.load(None, env=self.env)
            other = cw.Config.load(None, env=dict(self.env, CW_LOCK_AUDIT_MORE_PATHS=f"{self.tmp}/other"))
        self.assertEqual([f"{self.tmp}/more", f"{self.tmp}/gone"], cw.lock_audit_paths(cfg)[-2:])
        self.assertEqual(f"{self.tmp}/more", cw.lock_audit_cmd(cfg)[-1])
        self.assertEqual(f"{self.tmp}/other", cw.lock_audit_paths(other)[-1])

    def test_lock_audit_reports_each_new_finding_once(self):
        extra = {"CW_PROBLEMS_INTERVAL_MIN": "0"}
        self.audit([self.finding("filelock", "GHSA-b", sev="LOW", fixed="4.2.12"),
                    self.finding("filelock", "GHSA-a", sev="MODERATE", fixed="4.3.0"),
                    self.finding("nbconvert", "GHSA-c", fixed="7.17.2")])
        self.run_check(extra=extra)
        args = (self.tmp / "audit.args").read_text()
        self.assertIn(f"--json --exclude */vault-migration/* -- {self.tmp}/repo-a", args)  # custom paths: no Go
        self.assertNotIn("missing", args)
        self.assertNotIn("--allowlist", args)  # no allowlist file there
        body = self.calls.read_text()
        self.assertIn("2 Paketversion(en) mit neuen Advisories", body)
        self.assertIn("/p/repo-a/uv.lock: filelock 1.0 (main) 2 neu, max MODERATE, höchster Fix 4.3.0:"
                      " GHSA-a, GHSA-b", body)
        self.assertIn("nbconvert 1.0 (main) 1 neu, max HIGH, höchster Fix 7.17.2: GHSA-c", body)
        # the same advisory in a second version of the package is new
        self.calls.unlink()
        self.audit([self.finding("filelock", "GHSA-a"), self.finding("filelock", "GHSA-b"),
                    self.finding("nbconvert", "GHSA-c"), self.finding("nbconvert", "GHSA-c", version="2.0")])
        self.run_check(now=T0 + 600, extra=dict(extra, CW_LOCK_AUDIT_INTERVAL_MIN="1"))
        self.assertIn("nbconvert 2.0 (main) 1 neu", self.calls.read_text())
        self.audit([self.finding("filelock", "GHSA-a"), self.finding("filelock", "GHSA-b"),
                    self.finding("nbconvert", "GHSA-c"), self.finding("nbconvert", "GHSA-c", version="2.0")])
        # the next day: the same findings report nothing, a new advisory one line
        self.calls.unlink()
        self.audit([self.finding("filelock", "GHSA-a"), self.finding("filelock", "GHSA-b"),
                    self.finding("nbconvert", "GHSA-c"), self.finding("nbconvert", "GHSA-d")])
        self.run_check(now=T0 + 600 + 86400, extra=extra)
        notes = self.notes()
        self.assertEqual(1, len(notes))
        self.assertIn("1 Paketversion(en)", notes[0])
        self.assertIn("GHSA-d", notes[0])
        self.assertNotIn("GHSA-a", notes[0])

    def test_failed_notification_keeps_the_finding_reportable(self):
        self.audit([self.finding("filelock", "GHSA-a")])
        with mock.patch.object(cw, "work_note", side_effect=OSError("disk full")):
            self.run_check(extra={"CW_PROBLEMS_INTERVAL_MIN": "0"})
        state = json.loads((self.tmp / "state" / "daily.json").read_text())
        self.assertEqual({T0 + 3600}, {n["retry_at"] for n in state["outbox"]})
        self.assertIn("GHSA-a", state["outbox"][0]["body"])
        self.run_check(now=T0 + 3700, extra={"CW_PROBLEMS_INTERVAL_MIN": "0"})
        self.assertIn("GHSA-a", self.calls.read_text())
        self.assertNotIn("outbox", json.loads((self.tmp / "state" / "daily.json").read_text()))

    def test_rejected_work_note_is_retried_and_nothing_is_lost(self):
        self.reports([("r1", [("a1", T0 - 23 * 3600, self.report("x failed"))])])
        self.audit([self.finding("filelock", "GHSA-a")])
        (self.data / "note-down").touch()
        self.run_check()
        state = json.loads((self.tmp / "state" / "daily.json").read_text())
        # the results are committed, the notes wait in the outbox for an hour
        self.assertIn("/p/repo-a/uv.lock|filelock|1.0|GHSA-a", state["lock_audit"]["known"])
        self.assertEqual(["Harness-Meldungen (Tag)", "Lock-Audit: neue Sicherheitsbefunde"],
                         [n["title"] for n in state["outbox"]])
        self.assertEqual({T0 + 3600}, {n["retry_at"] for n in state["outbox"]})
        (self.data / "note-down").unlink()
        self.calls.unlink()
        self.run_check(now=T0 + 600)  # not yet: nothing is sent
        self.assertEqual([], self.notes())
        self.run_check(now=T0 + 3700)
        body = self.calls.read_text()
        self.assertIn("1x x failed", body)
        self.assertIn("GHSA-a", body)
        self.assertNotIn("outbox", json.loads((self.tmp / "state" / "daily.json").read_text()))

    def test_local_log_independent_of_the_work_app_and_saved_before_sending(self):
        self.reports([("r1", [("a1", T0 - 60, self.report("x failed"))])])
        self.audit([self.finding("filelock", "GHSA-a")])
        (self.data / "note-down").touch()
        self.run_check()
        log = (self.tmp / "state" / "notifications.log").read_text()
        self.assertIn("1x x failed", log)
        self.assertIn("GHSA-a", log)  # behind a rejected harness note, still in the local log
        (self.data / "note-down").unlink()
        self.run_check(now=T0 + 3700)
        self.assertEqual(log, (self.tmp / "state" / "notifications.log").read_text())  # not logged twice
        # queued notes are saved before sending, and each accepted one before the next is sent
        self.audit([self.finding(f"pkg{n:02d}", f"GHSA-{n:02d}") for n in range(40)])  # two or more notes
        seen_on_disk = []
        real_note = cw.work_note

        def note(cfg, title, body, now):
            seen_on_disk.append([n["title"] for n in json.loads(
                (self.tmp / "state" / "daily.json").read_text()).get("outbox", [])])
            return real_note(cfg, title, body, now)

        with mock.patch.object(cw, "work_note", side_effect=note):
            self.run_check(now=T0 + 2 * 86400, extra={"CW_PROBLEMS_INTERVAL_MIN": "0"})
        self.assertGreater(len(seen_on_disk), 1)
        total = len(seen_on_disk[0])
        self.assertEqual(len(seen_on_disk), total)
        for n, titles in enumerate(seen_on_disk):  # at send n the n accepted notes are already gone
            self.assertEqual(total - n, len(titles), n)

        # an unwritable local log keeps the note in the outbox until the log takes it, also when the
        # work-app note is not configured or already accepted
        self.audit([self.finding("filelock", "GHSA-z")])
        real_log = cw.log_line

        def log(cfg, name, text, now):
            return name != "notifications.log" and real_log(cfg, name, text, now)

        with mock.patch.object(cw, "log_line", side_effect=log), mock.patch.object(cw, "work_note", return_value=True):
            self.run_check(now=T0 + 3 * 86400, extra={"CW_PROBLEMS_INTERVAL_MIN": "0"})
        box = json.loads((self.tmp / "state" / "daily.json").read_text())["outbox"]
        self.assertIn("GHSA-z", box[-1]["body"])  # the work app has it, the log not yet: it stays
        self.assertEqual((False, True), (box[-1]["logged"], box[-1]["noted"]))
        self.run_check(now=T0 + 3 * 86400 + 3700, extra={"CW_PROBLEMS_INTERVAL_MIN": "0"})
        self.assertNotIn("outbox", json.loads((self.tmp / "state" / "daily.json").read_text()))
        self.assertIn("GHSA-z", (self.tmp / "state" / "notifications.log").read_text())

    def test_a_new_note_is_not_held_back_by_an_older_one_and_old_entries_are_read(self):
        state_dir = self.tmp / "state"
        state_dir.mkdir()
        (state_dir / "daily.json").write_text(json.dumps({
            "lock_audit": {"last_run": T0, "known": {}},
            "outbox": [{"title": "old", "body": "waiting", "retry_at": T0 + 86400},  # cooling down
                       {"title": "older format", "body": "no flags"}]}))
        self.audit([self.finding("filelock", "GHSA-new")])
        import builtins

        def ascii_default_open(file, mode="r", *args, **kwargs):  # an ASCII locale's default
            if "b" not in mode:
                kwargs.setdefault("encoding", "ascii")
            return builtins.open(file, mode, *args, **kwargs)

        with mock.patch.object(cw, "open", ascii_default_open, create=True):
            self.run_check(now=T0 + 86400 - 600, extra={"CW_PROBLEMS_INTERVAL_MIN": "0",
                                                        "CW_LOCK_AUDIT_INTERVAL_MIN": "1"})
        body = self.calls.read_text()
        self.assertIn("GHSA-new", body)
        self.assertIn("older format", body)
        self.assertNotIn("waiting", body)
        self.assertNotIn("old:", body.replace("older format", ""))
        # a log line that cannot be encoded in an ASCII locale is still written as UTF-8
        self.assertIn("höchster Fix", (state_dir / "notifications.log").read_text(encoding="utf-8"))

    def test_accepted_parts_are_not_sent_again(self):
        self.audit([self.finding(f"pkg{n:02d}", f"GHSA-{n:02d}") for n in range(40)])
        (self.data / "note2-down").touch()
        self.run_check(extra={"CW_PROBLEMS_INTERVAL_MIN": "0"})
        self.assertEqual(1, sum("(1/" in n for n in self.notes()))
        box = json.loads((self.tmp / "state" / "daily.json").read_text())["outbox"]
        self.assertIn("(2/", box[0]["title"])  # part 1 was accepted and left the outbox
        queued = sum(n["body"].count("GHSA-") for n in box)
        (self.data / "note2-down").unlink()
        self.calls.unlink()
        self.run_check(now=T0 + 3700, extra={"CW_PROBLEMS_INTERVAL_MIN": "0"})
        notes = self.notes()
        self.assertEqual(0, sum("(1/" in n for n in notes))
        self.assertEqual(queued, sum(n.count("GHSA-") for n in notes))
        self.assertLess(queued, 40)

    def test_outage_after_a_complete_audit_is_reported_again(self):
        extra = {"CW_PROBLEMS_INTERVAL_MIN": "0"}
        self.audit([], errors=["timed out"])
        self.run_check(extra=extra)
        self.audit([self.finding("filelock", "GHSA-a")])
        (self.data / "note-down").touch()
        self.run_check(now=T0 + 3700, extra=extra)  # complete, its note rejected
        (self.data / "note-down").unlink()
        self.audit([], errors=["timed out again"])
        self.calls.unlink()
        self.run_check(now=T0 + 3700 + 86400, extra=extra)
        self.assertIn("timed out again", self.calls.read_text())

    def test_attempt_without_id_or_text_report_keeps_the_cursor(self):
        for n, att in enumerate(({"attempt_id": "", "finished_at": cw.iso_utc(T0 - 60), "report": "x"},
                                 {"attempt_id": "a1", "finished_at": cw.iso_utc(T0 - 60), "report": False})):
            (self.data / "runs.json").write_text(json.dumps({"runs": [
                {"name": "r1", "last_attempt": {"attempt_id": "a1", "finished_at": cw.iso_utc(T0 - 60)}}]}))
            (self.data / "show" / "r1.json").write_text(json.dumps({"attempts": [att]}))
            self.run_check(extra={"CW_LOCK_AUDIT_INTERVAL_MIN": "0", "CW_STATE_DIR": str(self.tmp / f"i{n}")})
            state = json.loads((self.tmp / f"i{n}" / "daily.json").read_text())["harness_problems"]
            self.assertEqual({"first", "retry_at"}, set(state), n)

    def test_daily_subcommand_refuses_another_host(self):
        err = io.StringIO()
        with mock.patch.dict(os.environ, dict(self.env, CW_HOST="atlas")), redirect_stdout(io.StringIO()), \
                mock.patch("sys.stderr", err):
            self.assertEqual(1, cw.main(["daily"]))
        self.assertFalse((self.tmp / "audit.args").exists())

    def test_fix_label_names_advisories_without_a_fix(self):
        self.audit([self.finding("chrono", "RUSTSEC-1", fixed="-"), self.finding("chrono", "RUSTSEC-2", fixed="2.0")])
        self.run_check(extra={"CW_PROBLEMS_INTERVAL_MIN": "0"})
        self.assertIn("höchster Fix 2.0 (1 ohne Fix)", self.calls.read_text())

    def test_go_fixes_rank_by_semver(self):
        go = [dict(self.finding("golang.org/x/net", f"GO-{n}", version="v1.2.2", fixed=fix,
                                lockfile="/p/repo-a/go.mod"), ecosystem="Go")
              for n, fix in enumerate(("1.2.3-0.20261209000000-abcdefabcdef", "1.2.3-rc.1"))]
        self.audit(go)
        self.run_check(extra={"CW_PROBLEMS_INTERVAL_MIN": "0"})
        self.assertIn("höchster Fix 1.2.3-rc.1:", self.calls.read_text())

    def test_lock_audit_error_is_reported_and_never_clean(self):
        extra = {"CW_PROBLEMS_INTERVAL_MIN": "0"}
        self.audit([self.finding("filelock", "GHSA-a")])
        self.run_check(extra=extra)
        self.calls.unlink()
        self.audit([], errors=["OSV POST https://api.osv.dev/v1/querybatch: timed out"])
        self.run_check(now=T0 + 86400, extra=extra)
        body = self.calls.read_text()
        self.assertIn("Lock-Audit unvollständig", body)
        self.assertIn("timed out", body)
        # a listed path that does not exist is named by every run, a failed one too
        self.assertEqual(2, (self.tmp / "state" / "watchdog.log").read_text().count(
            f"lock audit: missing, not checked: {self.tmp}/missing\n"))
        state = json.loads((self.tmp / "state" / "daily.json").read_text())["lock_audit"]
        self.assertEqual(T0 + 86400 + 3600, state["retry_at"])  # retried in an hour, reported once
        self.calls.unlink()
        self.run_check(now=T0 + 86400 + 3700, extra=extra)
        self.assertEqual([], self.notes())
        # the known finding survived the failed run: it is not reported as new again
        self.calls.unlink()
        self.audit([self.finding("filelock", "GHSA-a")])
        self.run_check(now=T0 + 2 * 86400, extra=extra)
        self.assertEqual([], self.notes())
        # a crash without JSON is an error as well
        self.audit_out.write_text("Traceback ...")
        self.calls.unlink()
        self.run_check(now=T0 + 3 * 86400, extra=extra)
        self.assertIn("Lock-Audit unvollständig", self.calls.read_text())

    def test_long_digests_are_split_into_notes(self):
        extra = {"CW_PROBLEMS_INTERVAL_MIN": "0"}
        self.audit([self.finding(f"pkg{n:02d}", f"GHSA-{n:02d}") for n in range(40)])
        self.run_check(extra=extra)
        notes = self.notes()
        self.assertGreater(len(notes), 1)
        self.assertTrue(all(len(n) < 1600 for n in notes))
        self.assertEqual(40, sum(n.count("GHSA-") for n in notes))
