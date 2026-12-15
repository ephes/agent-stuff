# model-floor: allow-file -- fixtures name pre-6.2 ids to prove they are found.
import errno
import io
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import Mock, patch

import model_floor

REPO = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))))


class TestIds(unittest.TestCase):
    def test_old_ids_are_found(self):
        for text, ids in (
            ("run gpt-6.1-sol now", ["gpt-6.1"]),
            ("`gpt-6-sol` and gpt-6-astra", ["gpt-6", "gpt-6"]),
            ("GPT-6 Sol review", ["GPT-6"]),
            ("GPT-6.1 Sol, gpt-5.6-terra, openai/gpt-4o", ["GPT-6.1", "gpt-5.6", "gpt-4"]),
            ("-m gpt-5 -c x", ["gpt-5"]),
        ):
            with self.subTest(text=text):
                self.assertEqual(model_floor.old_ids(text), ids)

    def test_current_and_unnumbered_ids_are_not(self):
        for text in ("gpt-6.2-sol", "gpt-6.2-astra", "GPT-6.2 Sol", "gpt-6.10-sol",
                     "gpt-7-sol", "gpt-9000-turbo", "gpt-reserve",
                     "codex-auto-review", "chatgpt-6", "my_gpt-5", "gpt-6.2.1"):
            with self.subTest(text=text):
                self.assertEqual(model_floor.old_ids(text), [])

    def test_below_floor(self):
        self.assertTrue(model_floor.below_floor("openai-codex/gpt-6.1-sol"))
        self.assertTrue(model_floor.below_floor("gpt-6-sol"))
        self.assertFalse(model_floor.below_floor("openai-codex/gpt-6.2-sol"))
        self.assertFalse(model_floor.below_floor("gpt-reserve"))
        # The Daybreak exception is a scan rule, not a version rule.
        self.assertTrue(model_floor.below_floor("gpt-6-sol"))

    def test_the_daybreak_model_passes_only_on_a_daybreak_line(self):
        for text, ids in (
            ("Daybreak runs `gpt-6-sol` with -c daybreak=true", []),
            ("DAYBREAK_MODEL = \"gpt-6-sol\"", []),
            ("--cyber-access-program daybreak_blue -m openai/GPT-6-SOL", []),
            ("review on gpt-6-sol at high", ["gpt-6"]),
            ("GPT-6 Sol under Daybreak", ["GPT-6"]),
            ("Daybreak: gpt-6-sol-mini, gpt-6-sol.1, gpt-6-astra, gpt-6.1-sol",
             ["gpt-6", "gpt-6", "gpt-6", "gpt-6.1"]),
            ("Daybreak gpt-6-sol and gpt-6-luna", ["gpt-6"]),
        ):
            with self.subTest(text=text):
                self.assertEqual(model_floor.old_ids(text), ids)

    def test_orders_oversized_version_components(self):
        for version, expected in (
            ("9" * 5000, False),
            ("6." + "9" * 5000, False),
            ("5." + "9" * 5000, True),
            ("０" * 5000 + "６.０１", True),
        ):
            model_id = "gpt-" + version
            with self.subTest(length=len(version), suffix=version[-8:]):
                self.assertEqual(model_floor.below_floor("openai/" + model_id), expected)
                old = "gpt-6.1"
                self.assertEqual(model_floor.old_ids(f"{model_id} {old}"),
                                 [model_id, old] if expected else [old])


class TestScan(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, rel, text):
        path = os.path.join(self.root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as fh:
            fh.write(text)

    def run_main(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = model_floor.main(list(argv))
        return rc, out.getvalue(), err.getvalue()

    def test_reports_active_files_and_skips_history(self):
        self.write("skills/a/SKILL.md", "ok gpt-6.2-sol\nruns `gpt-6.1-sol` at low\n")
        self.write("CHANGELOG.md", "- moved from gpt-6.1-sol\n")
        self.write("tools/x/CHANGELOG.md", "- gpt-5.6-sol\n")
        self.write("docs/archive/old.md", "gpt-5.5\n")
        self.write("docs/plans/p.md", "gpt-5.5\n")
        self.write("docs/specs/s.md", "gpt-5.5\n")
        self.write("docs/review-cycle-log.md", "GPT-6 Sol\n")
        subprocess.run(["git", "init", "-q", self.root], check=True)
        self.write(".git/notes", "gpt-5\n")
        found = model_floor.scan(self.root)
        self.assertEqual([(f[0], f[1], f[2]) for f in found],
                         [("skills/a/SKILL.md", 2, "gpt-6.1")])

    def test_markers_and_allow_file(self):
        self.write("t/test_a.py", "x = 'gpt-6-sol'  # model-floor: allow\ny = 'gpt-6-sol'\n")
        self.write("t/test_b.py", "# model-floor: allow-file\nz = 'gpt-5'\n")
        self.write("t/test_c.py", "\n\n\n\n\n# model-floor: allow-file\nz = 'gpt-5'\n")
        self.write("notes/lesson.md", "gpt-6.1-sol was pinned then\n")
        self.write(".model-floor-allow", "# history\nnotes/*.md  # dated lesson\n")
        found = sorted((f[0], f[1]) for f in model_floor.scan(self.root))
        self.assertEqual(found, [("t/test_a.py", 2), ("t/test_c.py", 7)])

    def test_allowlist_is_optional_and_accepts_globs_at_the_limit(self):
        self.write("history/old.md", "gpt-6.1\n")
        self.assertEqual(self.run_main(self.root)[0], 1)
        self.write(".model-floor-allow", "# comment\n\nkeep/*\nhistory/* # old models\n")
        with patch.object(model_floor, "MAX_ALLOW_GLOBS", 2, create=True):
            self.assertEqual(self.run_main(self.root), (0, "", ""))

    def test_dangling_allowlist_reports_incomplete_configuration(self):
        os.symlink("missing", os.path.join(self.root, ".model-floor-allow"))
        rc, out, err = self.run_main(self.root)
        self.assertEqual((rc, out), (2, ""))
        self.assertIn(".model-floor-allow: expected a regular file", err)

    def test_invalid_allowlist_reports_incomplete_configuration(self):
        self.write("active.md", "gpt-6.1\n")
        path = os.path.join(self.root, ".model-floor-allow")
        for data, detail in (
            (b"#" * 65_537, "65536 bytes"),
            (b"# invalid UTF-8: \xff\n", "UTF-8"),
            (b"keep/*\nhistory/*\nactive.md\n", "2 globs"),
        ):
            with self.subTest(detail=detail):
                with open(path, "wb") as fh:
                    fh.write(data)
                with patch.object(model_floor, "MAX_ALLOW_GLOBS", 2, create=True):
                    rc, out, err = self.run_main(self.root)
                self.assertEqual((rc, out), (2, ""))
                self.assertIn(".model-floor-allow", err)
                self.assertIn(detail, err)

    @unittest.skipUnless(hasattr(os, "mkfifo"), "requires a FIFO")
    def test_allowlist_fifo_reports_incomplete_configuration_without_blocking(self):
        os.mkfifo(os.path.join(self.root, ".model-floor-allow"))
        cmd = [sys.executable, os.path.join(REPO, "tools/model-floor/bin/model-floor-check"), self.root]
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=3)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertIn(".model-floor-allow", result.stderr)
        self.assertIn("regular file", result.stderr)

    def test_main_exit_codes(self):
        self.write("a.toml", 'model = "gpt-6.2-sol"\n')
        self.assertEqual(self.run_main(self.root)[0], 0)
        self.write("b.toml", 'model = "gpt-6.1-sol"\n')
        rc, out, err = self.run_main(self.root)
        self.assertEqual(rc, 1)
        self.assertIn("b.toml:1: gpt-6.1:", out)
        self.assertIn("1 id(s) below GPT-6.2", err)
        self.assertEqual(self.run_main(self.root, "--allow", "b.toml")[0], 0)
        rc, out, _ = self.run_main(os.path.join(self.root, "b.toml"))
        self.assertEqual(rc, 1)
        self.assertEqual(self.run_main(os.path.join(self.root, "missing"))[0], 2)

    def test_scan_continues_after_oversized_version(self):
        self.write("a.toml", "model = gpt-6." + "9" * 5000 + "\n")
        self.write("b.toml", "model = gpt-6.1\n")
        rc, out, err = self.run_main(self.root)
        self.assertEqual(rc, 1)
        self.assertIn("b.toml:1: gpt-6.1:", out)
        self.assertIn("1 id(s) below GPT-6.2", err)

    def test_a_git_checkout_scans_only_tracked_and_new_files(self):
        subprocess.run(["git", "init", "-q", self.root], check=True)
        self.write(".gitignore", "scratch/\n")
        self.write("scratch/session.jsonl", "gpt-6.1-sol\n")
        self.write("new.md", "gpt-6-sol\n")
        self.write("kept.md", "gpt-5.6\n")
        subprocess.run(["git", "-C", self.root, "add", "kept.md", ".gitignore"],
                       check=True)
        found = sorted(f[0] for f in model_floor.scan(self.root))
        self.assertEqual(found, ["kept.md", "new.md"])

    def test_harmless_git_stderr_does_not_fail_the_scan(self):
        os.mkdir(os.path.join(self.root, ".git"))
        noise = (b"git: error: couldn't create cache file '/tmp/xcrun_db-x' "
                 b"(errno=Operation not permitted)\n"
                 b"warning: unable to access '/home/u/.config/git/attributes': "
                 b"Permission denied\n")
        self.write("kept.md", "gpt-6.1\n")
        proc = subprocess.CompletedProcess([], 0, stdout=b"kept.md\0", stderr=noise)
        with patch.object(model_floor.subprocess, "run", return_value=proc):
            found = [f[0] for f in model_floor.scan(self.root)]
        self.assertEqual(found, ["kept.md"])

    def test_incomplete_git_listing_on_stderr_fails_the_scan(self):
        os.mkdir(os.path.join(self.root, ".git"))
        noise = (b"git: error: couldn't create cache file\n"
                 b"warning: could not open directory 'locked/': Permission denied\n")
        proc = subprocess.CompletedProcess([], 0, stdout=b"", stderr=noise)
        with patch.object(model_floor.subprocess, "run", return_value=proc):
            with self.assertRaisesRegex(model_floor.GitEnumerationError,
                                        "could not open directory 'locked/'"):
                list(model_floor.iter_files(self.root))

    def test_unterminated_git_listing_fails_the_scan(self):
        os.mkdir(os.path.join(self.root, ".git"))
        self.write("kept.md", "model = gpt-6.2\n")
        proc = subprocess.CompletedProcess([], 0, stdout=b"kept.md\0partial")
        with patch.object(model_floor.subprocess, "run", return_value=proc):
            rc, out, err = self.run_main(self.root)
        self.assertEqual((rc, out), (2, ""))
        self.assertIn("git ls-files returned an unterminated path record", err)

    def test_empty_git_listing_is_valid(self):
        os.mkdir(os.path.join(self.root, ".git"))
        proc = subprocess.CompletedProcess([], 0, stdout=b"")
        with patch.object(model_floor.subprocess, "run", return_value=proc):
            self.assertEqual(self.run_main(self.root), (0, "", ""))

    def test_unreadable_file_reports_incomplete_for_git_and_explicit_scans(self):
        rel = "kept\nconfig.toml"
        self.write(rel, "model = gpt-6.1\n")
        path = os.path.join(self.root, rel)
        subprocess.run(["git", "init", "-q", self.root], check=True)
        subprocess.run(["git", "-C", self.root, "add", "--", rel], check=True)

        def deny_config(filename, *args, **kwargs):
            if filename == path:
                raise PermissionError(errno.EACCES, "Permission denied", filename)
            return open(filename, *args, **kwargs)

        for target in (self.root, path):
            with self.subTest(target=target):
                with patch.object(model_floor, "open", side_effect=deny_config, create=True):
                    rc, out, err = self.run_main(target)
                self.assertEqual((rc, out), (2, ""))
                self.assertIn(r"kept\nconfig.toml", err)
                self.assertIn("Permission denied", err)
                self.assertEqual(len(err.splitlines()), 1)

    def test_read_failure_after_successful_open_reports_incomplete(self):
        self.write("config.toml", "model = gpt-6.1\n")
        path = os.path.join(self.root, "config.toml")

        def fail_read(filename, *args, **kwargs):
            fh = open(filename, *args, **kwargs)
            if filename == path:
                fh.read = Mock(side_effect=FileNotFoundError(errno.ENOENT, "Read failed"))
            return fh

        with patch.object(model_floor, "open", side_effect=fail_read, create=True):
            rc, out, err = self.run_main(self.root)
        self.assertEqual((rc, out), (2, ""))
        self.assertIn("config.toml", err)
        self.assertIn("Read failed", err)

    def test_scan_retries_an_in_place_change_after_a_short_chunk(self):
        self.write("config.toml", "safe___\n")
        path = os.path.join(self.root, "config.toml")
        before = os.stat(path)

        def open_and_rewrite(filename, *args, **kwargs):
            fh = open(filename, *args, **kwargs)
            read = fh.read

            def read_then_rewrite(size):
                chunk = read(min(size, 4))
                self.write("config.toml", "gpt-6.1\n")
                os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns - 1_000_000_000))
                fh.read = read
                return chunk

            fh.read = read_then_rewrite
            return fh

        with patch.object(model_floor, "open", side_effect=open_and_rewrite, create=True):
            rc, out, _ = self.run_main(path)
        self.assertEqual(rc, 1)
        self.assertIn("config.toml:1: gpt-6.1:", out)

    def test_short_read_after_retry_reports_incomplete(self):
        self.write("config.toml", "gpt-6.1\n")
        path = os.path.join(self.root, "config.toml")
        read = Mock(return_value=b"")

        def open_with_short_read(filename, *args, **kwargs):
            fh = open(filename, *args, **kwargs)
            fh.read = read
            return fh

        with patch.object(model_floor, "open", side_effect=open_with_short_read, create=True):
            rc, out, err = self.run_main(path)
        self.assertEqual((rc, out), (2, ""))
        self.assertIn("config.toml: file changed or ended early during read", err)
        self.assertEqual(read.call_count, 2)

    @unittest.skipIf(os.name == "nt", "replacing an open file requires POSIX")
    def test_atomic_save_keeps_the_opened_generation(self):
        self.write("config.toml", "gpt-6.1\n")
        path = os.path.join(self.root, "config.toml")
        self.write("replacement.toml", "gpt-6.2\n")
        replacement = os.path.join(self.root, "replacement.toml")

        def open_and_replace(filename, *args, **kwargs):
            fh = open(filename, *args, **kwargs)
            read = fh.read

            def read_then_replace(size):
                chunk = read(min(size, 4))
                os.replace(replacement, path)
                fh.read = read
                return chunk

            fh.read = read_then_replace
            return fh

        with patch.object(model_floor, "open", side_effect=open_and_replace, create=True):
            rc, out, _ = self.run_main(path)
        self.assertEqual(rc, 1)
        self.assertIn("config.toml:1: gpt-6.1:", out)
        self.assertEqual(self.run_main(path), (0, "", ""))

    def test_git_scan_still_skips_deletions_and_ignored_binary_files(self):
        self.write("staged.toml", "model = gpt-6.1\n")
        self.write("deleted.toml", "model = gpt-6.1\n")
        self.write(".gitignore", "ignored.bin\n")
        for name in ("ignored.bin", "tracked.bin"):
            with open(os.path.join(self.root, name), "wb") as fh:
                fh.write(b"\0gpt-6.1")
        subprocess.run(["git", "init", "-q", self.root], check=True)
        git = ["git", "-C", self.root]
        subprocess.run(git + ["add", ".gitignore", "staged.toml", "deleted.toml", "tracked.bin"],
                       check=True)
        subprocess.run(git + ["-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                              "commit", "-qm", "fixture"], check=True)
        subprocess.run(git + ["rm", "-q", "staged.toml"], check=True)
        os.unlink(os.path.join(self.root, "deleted.toml"))
        self.assertEqual(self.run_main(self.root), (0, "", ""))

    def test_git_enumeration_errors_are_reported_without_falling_back(self):
        subprocess.run(["git", "init", "-q", self.root], check=True)
        self.write("would-find.md", "gpt-6.1\n")
        for listing, detail in (
            (subprocess.CompletedProcess([], 128, stdout=b""), "exit 128"),
            (subprocess.TimeoutExpired("git ls-files", 60), "timed out"),
            (FileNotFoundError(errno.ENOENT, "git executable missing"), "git executable missing"),
        ):
            with self.subTest(detail=detail), patch.object(model_floor.subprocess, "run") as run:
                if isinstance(listing, Exception):
                    run.side_effect = listing
                else:
                    run.return_value = listing
                rc, out, err = self.run_main(self.root)
                self.assertEqual((rc, out), (2, ""))
                self.assertIn("git ls-files", err)
                self.assertIn(detail, err)

    def test_git_listing_preserves_undecodable_path_bytes(self):
        name = b"kept-\xff.md"
        try:
            rel = os.fsdecode(name)
        except UnicodeError as exc:
            self.skipTest(f"filesystem decoder cannot represent filename bytes: {exc}")
        self.assertEqual(os.fsencode(rel), name)
        path = os.path.join(self.root, rel)
        os.mkdir(os.path.join(self.root, ".git"))
        listing = subprocess.CompletedProcess([], 0, stdout=name + b"\0")
        with patch.object(model_floor.subprocess, "run", return_value=listing):
            self.assertEqual(model_floor.git_files(self.root), [path])

    def test_diagnostics_escape_surrogate_paths(self):
        target = "missing-\udcff.md"
        rc, _, err = self.run_main(target)
        self.assertEqual(rc, 2)
        self.assertIn(r"missing-\udcff.md", err)

    def test_display_path_keeps_windows_separators(self):
        self.assertEqual(model_floor._display_path("a\\b\n.md"), r"a\\b\n.md")
        with patch.object(model_floor.os, "sep", "\\"):
            self.assertEqual(model_floor._display_path("a\\b\n.md"), r"a\b\n.md")

    def test_git_diagnostics_escape_undecodable_paths(self):
        name = b"kept-\xff.md"
        try:
            rel = os.fsdecode(name)
            self.write(rel, "gpt-6.1\n")
        except UnicodeError as exc:
            self.skipTest(f"filesystem cannot represent filename bytes: {exc}")
        except OSError as exc:
            if exc.errno not in (errno.EPERM, errno.EINVAL, errno.EILSEQ):
                raise
            self.skipTest(f"cannot create a filename with undecodable bytes: {exc}")
        if name not in os.listdir(os.fsencode(self.root)):
            self.skipTest("filesystem changed the filename bytes")
        subprocess.run(["git", "init", "-q", self.root], check=True)
        subprocess.run(["git", "-C", self.root, "add", "--", rel], check=True)
        self.assertEqual(model_floor.scan(self.root)[0][:3], (rel, 1, "gpt-6.1"))
        rc, out, _ = self.run_main(self.root)
        self.assertEqual(rc, 1)
        self.assertIn(f"{ascii(rel)[1:-1]}:1: gpt-6.1:", out)

    def test_git_diagnostics_escape_line_breaks_in_paths(self):
        rel = "kept\nname.md"
        self.write(rel, "gpt-6.1\n")
        subprocess.run(["git", "init", "-q", self.root], check=True)
        subprocess.run(["git", "-C", self.root, "add", "--", rel], check=True)
        rc, out, _ = self.run_main(self.root)
        self.assertEqual(rc, 1)
        self.assertIn(r"kept\nname.md:1: gpt-6.1:", out)
        self.assertEqual(len(out.splitlines()), 1)

    def test_growing_file_cannot_exceed_the_scan_budget(self):
        self.write("a-growing", "gpt-5\n")
        self.write("b-kept", "gpt-6.1\n")
        growing = os.path.join(self.root, "a-growing")
        getsize, fstat = os.path.getsize, os.fstat
        identity = os.stat(growing)

        def grow():
            with open(growing, "ab") as fh:
                fh.write(b"x" * 32)

        def getsize_then_grow(path):
            size = getsize(path)
            if path == growing:
                grow()
            return size

        def fstat_then_grow(fd):
            info = fstat(fd)
            if os.path.samestat(info, identity):
                grow()
            return info

        with (
            patch.object(model_floor, "MAX_BYTES", 32),
            patch.object(os.path, "getsize", getsize_then_grow),
            patch.object(os, "fstat", fstat_then_grow),
        ):
            self.assertEqual([hit[0] for hit in model_floor.scan(self.root)], ["b-kept"])
        self.assertGreater(getsize(growing), 32)

    def test_file_growing_past_the_limit_during_the_retry_is_skipped(self):
        self.write("a-growing", "gpt-5\n")
        self.write("b-kept", "gpt-6.1\n")
        growing = os.path.join(self.root, "a-growing")
        before = os.stat(growing)
        calls = []

        def open_and_change(filename, *args, **kwargs):
            fh = open(filename, *args, **kwargs)
            if filename != growing:
                return fh
            read = fh.read

            def read_then_change(size):
                chunk = read(size)
                calls.append(len(chunk))
                if len(calls) == 1:
                    os.utime(growing, ns=(before.st_atime_ns,
                                          before.st_mtime_ns - 1_000_000_000))
                elif len(calls) == 3:
                    with open(growing, "ab") as out:
                        out.write(b"x" * 64)
                return chunk

            fh.read = read_then_change
            return fh

        with (
            patch.object(model_floor, "MAX_BYTES", 32),
            patch.object(model_floor, "open", side_effect=open_and_change, create=True),
        ):
            self.assertEqual([hit[0] for hit in model_floor.scan(self.root)], ["b-kept"])
        self.assertGreaterEqual(len(calls), 4)

    @unittest.skipUnless(hasattr(os, "mkfifo"), "requires a FIFO")
    def test_fallback_scan_skips_fifo_and_continues(self):
        os.mkfifo(os.path.join(self.root, "a-pipe"))
        self.write("b-kept", "gpt-6.1\n")
        cmd = [sys.executable, os.path.join(REPO, "tools/model-floor/bin/model-floor-check"), self.root]
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=3)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("b-kept:1: gpt-6.1:", result.stdout)

    def test_unresolvable_symlinks_are_skipped_in_fallback_and_git_scans(self):
        os.symlink("loop", os.path.join(self.root, "loop"))
        os.symlink("missing", os.path.join(self.root, "dangling"))
        self.write("kept.md", "gpt-6.1\n")
        expected = (os.path.join(self.root, "kept.md") + ":1: gpt-6.1: gpt-6.1\n",
                    "model-floor-check: 1 id(s) below GPT-6.2\n")
        self.assertEqual(self.run_main(self.root), (1, *expected))
        subprocess.run(["git", "init", "-q", self.root], check=True)
        subprocess.run(["git", "-C", self.root, "add", "loop", "dangling", "kept.md"], check=True)
        self.assertEqual(self.run_main(self.root), (1, *expected))

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "root bypasses permissions")
    def test_unreadable_subdirectory_reports_incomplete_with_and_without_git(self):
        self.write("locked/a.toml", "model = gpt-6.1\n")
        locked = os.path.join(self.root, "locked")
        for git in (False, True):
            with self.subTest(git=git):
                if git:
                    subprocess.run(["git", "init", "-q", self.root], check=True)
                os.chmod(locked, 0)
                try:
                    rc, out, err = self.run_main(self.root)
                finally:
                    os.chmod(locked, 0o700)
                self.assertEqual((rc, out), (2, ""))
                self.assertIn("locked", err)
                self.assertIn("Permission denied", err)

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "root bypasses permissions")
    def test_symlink_into_unsearchable_directory_reports_incomplete(self):
        self.write("locked/a.toml", "model = gpt-6.1\n")
        os.symlink(os.path.join("locked", "a.toml"), os.path.join(self.root, "link.toml"))
        self.write(".gitignore", "locked/\n")
        subprocess.run(["git", "init", "-q", self.root], check=True)
        locked = os.path.join(self.root, "locked")
        os.chmod(locked, 0)
        try:
            # Git ignores locked/ itself, leaving the scanner to open the link.
            rc, out, err = self.run_main(self.root)
        finally:
            os.chmod(locked, 0o700)
        self.assertEqual((rc, out), (2, ""))
        self.assertIn("link.toml: cannot read file:", err)

    def test_binary_files_are_skipped(self):
        with open(os.path.join(self.root, "blob.bin"), "wb") as fh:
            fh.write(b"\0\0gpt-5\0")
        self.assertEqual(model_floor.scan(self.root), [])


class TestRepository(unittest.TestCase):
    """The owner's floor holds in this repository: no id below GPT-6.2 outside
    history. A failure names each file and line to fix."""

    def test_agent_stuff_has_no_id_below_the_floor(self):
        self.assertTrue(os.path.isdir(os.path.join(REPO, "codex", "skills")), REPO)
        found = model_floor.scan(REPO)
        self.assertEqual(found, [], "\n".join(
            f"{rel}:{n}: {m}: {line}" for rel, n, m, line in found))


if __name__ == "__main__":
    unittest.main()
