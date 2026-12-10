"""The side-session notes sweep: old files go, empty subdirectories after them."""

import json
import os
import shutil
import tempfile
import time
import unittest

from tests.helpers import GitFixture, SourceStatus, ok_signals
from workspace_gc import notes

DAY = 86400


def touch(path, age_days=0.0, text="x\n"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as fh:
        fh.write(text)
    age(path, age_days)


def age(path, days):
    t = time.time() - days * DAY
    os.utime(path, (t, t), follow_symlinks=False)


class SweepTest(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="wsgc-notes-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.dir = os.path.join(self.tmp, "side-session-notes")
        os.makedirs(self.dir)

    def p(self, *parts):
        return os.path.join(self.dir, *parts)

    def layout(self):
        touch(self.p("local_old", "report.md"), 30)
        touch(self.p("local_old", "shots", "a.png"), 20)
        touch(self.p("local_mixed", "old.md"), 15)
        touch(self.p("local_mixed", "new.md"), 1)
        touch(self.p(".DS_Store"), 3)
        os.makedirs(self.p("local_fresh_empty"))
        os.makedirs(self.p("local_old_empty"))
        # Directory mtimes last, so the files above do not refresh them.
        for d in ("local_old/shots", "local_old", "local_mixed", "local_old_empty"):
            age(self.p(d), 20)

    def test_dry_run_counts_and_removes_nothing(self):
        self.layout()
        result = notes.sweep(self.dir, 14, apply=False)
        self.assertEqual((result.files, result.dirs, result.kept), (3, 3, 2))
        self.assertFalse(result.applied)
        self.assertTrue(os.path.exists(self.p("local_old", "shots", "a.png")))
        self.assertTrue(os.path.isdir(self.p("local_old_empty")))

    def test_apply_removes_old_files_and_emptied_dirs(self):
        self.layout()
        result = notes.sweep(self.dir, 14, apply=True)
        self.assertTrue(result.applied)
        self.assertEqual((result.files, result.dirs, result.kept, result.errors), (3, 3, 2, []))
        self.assertEqual(sorted(os.listdir(self.dir)),
                         [".DS_Store", "local_fresh_empty", "local_mixed"])
        self.assertEqual(os.listdir(self.p("local_mixed")), ["new.md"])
        self.assertTrue(os.path.isdir(self.dir))

    def test_dir_emptied_in_this_run_goes_even_when_its_mtime_is_fresh(self):
        touch(self.p("local_a", "old.md"), 30)   # creating it refreshed local_a's mtime
        result = notes.sweep(self.dir, 14, apply=True)
        self.assertEqual((result.files, result.dirs), (1, 1))
        self.assertEqual(os.listdir(self.dir), [])

    def test_young_empty_dir_stays(self):
        os.makedirs(self.p("local_new"))
        result = notes.sweep(self.dir, 14, apply=True)
        self.assertEqual((result.files, result.dirs), (0, 0))
        self.assertTrue(os.path.isdir(self.p("local_new")))

    def test_symlinks_are_removed_not_followed(self):
        outside = os.path.join(self.tmp, "outside")
        touch(os.path.join(outside, "keep.md"), 30)
        age(outside, 30)
        os.makedirs(self.p("local_x"))
        os.symlink(outside, self.p("local_x", "link-to-dir"))
        os.symlink(os.path.join(outside, "keep.md"), self.p("local_x", "link-to-file"))
        age(self.p("local_x", "link-to-dir"), 30)
        age(self.p("local_x", "link-to-file"), 30)
        age(self.p("local_x"), 30)
        result = notes.sweep(self.dir, 14, apply=True)
        self.assertEqual((result.files, result.dirs, result.errors), (2, 1, []))
        self.assertTrue(os.path.exists(os.path.join(outside, "keep.md")))
        self.assertEqual(os.listdir(self.dir), [])

    def test_young_symlink_to_old_target_stays(self):
        outside = os.path.join(self.tmp, "old-target.md")
        touch(outside, 30)
        os.symlink(outside, self.p("link"))
        result = notes.sweep(self.dir, 14, apply=True)
        self.assertEqual((result.files, result.kept), (0, 1))
        self.assertTrue(os.path.islink(self.p("link")))

    def test_folder_that_is_a_symlink_is_not_touched(self):
        real = os.path.join(self.tmp, "real")
        touch(os.path.join(real, "old.md"), 30)
        link = os.path.join(self.tmp, "linked-notes")
        os.symlink(real, link)
        result = notes.sweep(link, 14, apply=True)
        self.assertEqual(result.status, "symlink, not followed")
        self.assertFalse(result.applied)
        self.assertTrue(os.path.exists(os.path.join(real, "old.md")))

    def test_missing_not_a_directory_and_disabled(self):
        self.assertEqual(notes.sweep(os.path.join(self.tmp, "nope"), 14, apply=True).status,
                         "missing")
        f = os.path.join(self.tmp, "file")
        touch(f, 30)
        self.assertEqual(notes.sweep(f, 14, apply=True).status, "not a directory")
        touch(self.p("old.md"), 30)
        result = notes.sweep(self.dir, 0, apply=True)
        self.assertEqual(result.status, "disabled")
        self.assertTrue(os.path.exists(self.p("old.md")))

    def test_dir_that_gains_content_is_kept(self):
        touch(self.p("local_a", "old.md"), 30)
        real_rmdir = os.rmdir

        def racing_rmdir(name, *, dir_fd=None):
            # The app writes a new note just before the rmdir.
            with open(os.open("new.md", os.O_WRONLY | os.O_CREAT, 0o600,
                              dir_fd=os.open(name, os.O_RDONLY, dir_fd=dir_fd)), "w"):
                pass
            return real_rmdir(name, dir_fd=dir_fd)

        from unittest import mock
        with mock.patch.object(notes.os, "rmdir", racing_rmdir):
            result = notes.sweep(self.dir, 14, apply=True)
        self.assertEqual((result.files, result.dirs, result.errors), (1, 0, []))
        self.assertEqual(os.listdir(self.p("local_a")), ["new.md"])

    def test_expired_stops_the_walk(self):
        touch(self.p("local_a", "old.md"), 30)
        result = notes.sweep(self.dir, 14, apply=True, expired=lambda: True)
        self.assertEqual(result.stopped, notes.TIME_LIMIT)
        self.assertEqual(result.files, 0)
        self.assertTrue(os.path.exists(self.p("local_a", "old.md")))

    def test_symlink_folder_spelled_with_slash_or_dot_is_not_followed(self):
        real = os.path.join(self.tmp, "real")
        touch(os.path.join(real, "old.md"), 30)
        link = os.path.join(self.tmp, "linked-notes")
        os.symlink(real, link)
        for spelling in (link + "/", link + "/."):
            result = notes.sweep(spelling, 14, apply=True)
            self.assertEqual(result.status, "symlink, not followed", spelling)
        self.assertTrue(os.path.exists(os.path.join(real, "old.md")))

    @unittest.skipIf(os.geteuid() == 0, "root reads anything")
    def test_unreadable_folder_is_an_error_not_an_exception(self):
        touch(self.p("old.md"), 30)
        os.chmod(self.dir, 0)
        self.addCleanup(os.chmod, self.dir, 0o700)
        result = notes.sweep(self.dir, 14, apply=True)
        self.assertEqual(result.files, 0)
        self.assertTrue(result.errors)

    @unittest.skipIf(os.geteuid() == 0, "root reads anything")
    def test_old_link_to_unreadable_dir_goes_without_error(self):
        locked = os.path.join(self.tmp, "locked")
        os.makedirs(locked)
        os.chmod(locked, 0)
        self.addCleanup(os.chmod, locked, 0o700)
        os.symlink(locked, self.p("link"))
        age(self.p("link"), 30)
        result = notes.sweep(self.dir, 14, apply=True)
        self.assertEqual((result.files, result.errors), (1, []))
        self.assertFalse(os.path.lexists(self.p("link")))

    def test_time_limit_stops_inside_a_directory(self):
        for i in range(3):
            touch(self.p(f"old{i}.md"), 30)
        calls = []

        def expired():
            calls.append(1)
            return len(calls) > 2      # the pre-walk check and the first entry pass

        result = notes.sweep(self.dir, 14, apply=True, expired=expired)
        self.assertEqual(result.stopped, notes.TIME_LIMIT)
        self.assertEqual(result.files, 1)
        self.assertEqual(len(os.listdir(self.dir)), 2)

    def test_dir_replaced_after_its_sweep_stays(self):
        touch(self.p("local_a", "old.md"), 30)
        real_close = os.close
        done = []

        def replacing_close(fd):
            real_close(fd)
            if not done and os.path.isdir(self.p("local_a")) and not os.listdir(self.p("local_a")):
                done.append(1)
                os.rmdir(self.p("local_a"))
                os.makedirs(self.p("local_a"))   # a new session family, same name

        from unittest import mock
        with mock.patch.object(notes.os, "close", replacing_close):
            result = notes.sweep(self.dir, 14, apply=True)
        self.assertEqual(done, [1])
        self.assertEqual((result.files, result.dirs), (1, 0))
        self.assertTrue(os.path.isdir(self.p("local_a")))

    def test_dotdot_is_resolved_by_the_system_not_collapsed(self):
        host = os.path.join(self.tmp, "host")
        touch(os.path.join(host, "notes", "old.md"), 30)
        os.makedirs(os.path.join(host, "nested"))
        sibling = os.path.join(self.tmp, "notes")
        touch(os.path.join(sibling, "old.md"), 30)
        linked = os.path.join(self.tmp, "linked")
        os.symlink(os.path.join(host, "nested"), linked)
        result = notes.sweep(linked + "/../notes", 14, apply=True)
        self.assertEqual(result.files, 1)
        self.assertFalse(os.path.exists(os.path.join(host, "notes", "old.md")))
        self.assertTrue(os.path.exists(os.path.join(sibling, "old.md")))

    def test_too_deep_is_an_error_not_silence(self):
        from unittest import mock
        touch(self.p("a", "b", "old.md"), 30)
        with mock.patch.object(notes, "MAX_DEPTH", 1):
            result = notes.sweep(self.dir, 14, apply=True)
        self.assertEqual(result.files, 0)
        self.assertEqual(len(result.errors), 1)
        self.assertIn("deeper than 1 levels", result.errors[0])

    def test_time_limit_is_checked_before_removing_a_directory(self):
        touch(self.p("local_a", "old.md"), 30)
        calls = []

        def expired():
            calls.append(1)
            return len(calls) > 3   # pre-walk, local_a, old.md pass; the rmdir check stops

        result = notes.sweep(self.dir, 14, apply=True, expired=expired)
        self.assertEqual(result.stopped, notes.TIME_LIMIT)
        self.assertEqual((result.files, result.dirs), (1, 0))
        self.assertTrue(os.path.isdir(self.p("local_a")))

    def test_default_dir_honours_environment(self):
        from unittest import mock
        with mock.patch.dict(os.environ, {notes.ENV_DIR: "/somewhere"}):
            self.assertEqual(notes.default_dir(), "/somewhere")
        with mock.patch.dict(os.environ, {notes.ENV_DIR: ""}):
            self.assertEqual(notes.default_dir(), notes.DEFAULT_DIR)


class NotesCliTest(GitFixture):
    def setUp(self):
        super().setUp()
        self.notes = os.path.join(self.tmp, "side-session-notes")
        touch(os.path.join(self.notes, "local_a", "old.md"), 30)
        touch(os.path.join(self.notes, "local_b", "new.md"), 1)

    def test_scan_is_a_dry_run(self):
        code, out = self.cli("scan", "--notes-dir", self.notes)
        self.assertEqual(code, 0)
        self.assertIn("1 side-session note file older than 14 days removable", out)
        self.assertIn("## Side-session notes", out)
        self.assertTrue(os.path.exists(os.path.join(self.notes, "local_a", "old.md")))

    def test_report_apply_sweeps_and_reports(self):
        out_dir = os.path.join(self.tmp, "state")
        code, out = self.cli("report", "--apply", "--out-dir", out_dir,
                             "--notes-dir", self.notes)
        self.assertEqual(code, 0, out)
        self.assertEqual(sorted(os.listdir(self.notes)), ["local_b"])
        with open(os.path.join(out_dir, "latest.json")) as fh:
            data = json.load(fh)
        self.assertEqual((data["side_notes"]["files"], data["side_notes"]["dirs"],
                          data["side_notes"]["applied"]), (1, 1, True))
        self.assertIn("1 side-session note file (", data["summary"])
        with open(os.path.join(out_dir, "latest.txt")) as fh:
            text = fh.read()
        self.assertIn("- removed 1 side-session note file", text)

    def test_scan_apply_prints_what_went(self):
        code, out = self.cli("scan", "--apply", "--notes-dir", self.notes,
                             "--notes-max-age-days", "14")
        self.assertEqual(code, 0, out)
        self.assertIn("removed 1 side-session note file", out)
        self.assertIn("1 empty subdirectory", out)

    def test_refused_run_leaves_notes(self):
        sig = ok_signals()
        sig.status["herdr"] = SourceStatus("error", "synthetic")
        code, out = self.cli("scan", "--apply", "--notes-dir", self.notes, signals=sig)
        self.assertEqual(code, 2)
        self.assertTrue(os.path.exists(os.path.join(self.notes, "local_a", "old.md")))

    def test_zero_days_disables(self):
        code, out = self.cli("scan", "--apply", "--notes-dir", self.notes,
                             "--notes-max-age-days", "0")
        self.assertEqual(code, 0, out)
        self.assertTrue(os.path.exists(os.path.join(self.notes, "local_a", "old.md")))

    def test_failed_unlink_counts_as_skipped(self):
        from unittest import mock

        def failing_unlink(name, *, dir_fd=None):
            raise PermissionError(1, "Operation not permitted", name)

        with mock.patch.object(notes.os, "unlink", failing_unlink):
            code, out = self.cli("scan", "--apply", "--notes-dir", self.notes)
        self.assertEqual(code, 1, out)
        self.assertIn("Operation not permitted", out)
        self.assertTrue(os.path.exists(os.path.join(self.notes, "local_a", "old.md")))

    @unittest.skipIf(os.geteuid() == 0, "root reads anything")
    def test_unreadable_folder_still_publishes_the_report(self):
        os.chmod(self.notes, 0)
        self.addCleanup(os.chmod, self.notes, 0o700)
        out_dir = os.path.join(self.tmp, "state")
        code, out = self.cli("report", "--apply", "--out-dir", out_dir,
                             "--notes-dir", self.notes)
        self.assertEqual(code, 1, out)
        with open(os.path.join(out_dir, "latest.txt")) as fh:
            self.assertIn("- error: ", fh.read())

    def test_tests_never_see_the_real_folder(self):
        self.assertTrue(notes.default_dir().startswith(os.sep + "nonexistent"))


if __name__ == "__main__":
    unittest.main()
