import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

TOOL = Path(__file__).resolve().parents[1] / "bin" / "load-recorder"

SYSCTL = """#!/bin/sh
case "$2" in
vm.loadavg) echo "{ $FAKE_LOAD 2.00 1.00 }" ;;
vm.swapusage) echo "total = 1024.00M  used = 38.44M  free = 985.56M" ;;
esac
"""
PS = """#!/bin/sh
echo "ps $*"
exit "$FAKE_PS_EXIT"
"""


class LoadRecorderTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.dir = self.home / ".local/state/load-recorder"
        self.bin = self.home / "bin"
        self.bin.mkdir()
        for name, text in (("sysctl", SYSCTL), ("ps", PS)):
            (self.bin / name).write_text(text)
            (self.bin / name).chmod(0o755)

    def run_tool(self, load, *args, ps_exit="0"):
        env = {"HOME": str(self.home), "PATH": f"{self.bin}:/usr/bin:/bin", "FAKE_LOAD": load}
        env["FAKE_PS_EXIT"] = ps_exit
        subprocess.run([str(TOOL), *args], env=env, check=True, timeout=30)
        return sorted(self.dir.glob("load-*.txt"))

    def old_snapshot(self, name, minutes):
        self.dir.mkdir(parents=True, exist_ok=True)
        path = self.dir / name
        path.write_text("old\n")
        then = time.time() - minutes * 60
        os.utime(path, (then, then))
        return path

    def test_only_above_the_threshold(self):
        self.assertEqual(self.run_tool("9.50"), [])
        self.assertEqual(self.run_tool("64.00"), [])
        self.assertEqual(len(self.run_tool("64.01")), 1)

    def test_threshold_argument(self):
        self.assertEqual(self.run_tool("1.50", "2"), [])
        self.assertEqual(len(self.run_tool("1.50", "1")), 1)

    def test_content_and_modes(self):
        (snapshot,) = self.run_tool("100.00")
        text = snapshot.read_text()
        self.assertIn("load: { 100.00 2.00 1.00 } (threshold 64)", text)
        self.assertIn("swap: total = 1024.00M", text)
        # Exactly these columns: none of them can carry process arguments.
        self.assertIn("ps -axr -o pid,ppid,stat,%cpu,rss,etime,time,ucomm\n", text)
        self.assertEqual(snapshot.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.dir.stat().st_mode & 0o777, 0o700)

    def test_at_most_one_in_ten_minutes(self):
        recent = self.old_snapshot("load-20260101T000000Z.txt", 9.5)
        self.assertEqual(self.run_tool("100.00"), [recent])
        self.old_snapshot(recent.name, 10.5)
        self.assertEqual(len(self.run_tool("100.00")), 2)

    def test_a_failed_ps_does_not_block_the_next_run(self):
        with self.assertRaises(subprocess.CalledProcessError):
            self.run_tool("100.00", ps_exit="1")
        self.assertEqual(list(self.dir.glob("load-*.txt")), [])
        self.assertEqual(len(self.run_tool("100.00")), 1)

    def test_keeps_the_newest_50(self):
        for n in range(55):
            self.old_snapshot(f"load-20260101T0000{n:02}Z.txt", 60)
        snapshots = self.run_tool("100.00")
        self.assertEqual(len(snapshots), 50)
        self.assertEqual(snapshots[0].name, "load-20260101T000006Z.txt")
        self.assertGreater(snapshots[-1].name, "load-20260101T000054Z.txt")


if __name__ == "__main__":
    unittest.main()
