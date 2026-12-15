"""Class B: `remove --apply --bundle` keeps the unpushed commits in a verified
local bundle and never pushes anything."""

import glob
import os
import time
import unittest
from unittest import mock

from tests.helpers import GitFixture, sh
from workspace_gc import archive
from workspace_gc import remove as rm_mod


class TestBundleRemove(GitFixture):
    def setUp(self):
        super().setUp()
        self.url = self.network_repo()
        self.main = self.main_checkout(self.url)
        self.archive = os.path.join(self.tmp, "archive")
        self.day = time.strftime("%Y%m%d")

    def _remote_refs(self):
        return sh("git", "ls-remote", self.url)

    def _restored(self, bundle):
        repo = os.path.join(self.tmp, "restore-" + str(len(os.listdir(self.tmp))))
        sh("git", "init", "-q", "--bare", repo)
        sh("git", "fetch", "-q", bundle, "refs/*:refs/*", cwd=repo)
        return sh("git", "for-each-ref", "--format=%(refname) %(objectname)", cwd=repo)

    def test_worktree_bundled_then_removed_nothing_pushed(self):
        wt = self.worktree(self.main, "ws-item", "item")
        sha = self.commit(wt, msg="unpushed")
        before = self._remote_refs()
        code, out = self.cli("remove", "--bundle", "--archive-dir", self.archive, wt)
        self.assertEqual(code, 0, out)
        self.assertIn("WOULD remove", out)
        self.assertIn("a bundle to", out)
        self.assertFalse(os.path.exists(self.archive))
        code, out = self.cli("remove", "--apply", "--bundle", "--archive-dir", self.archive, wt)
        self.assertEqual(code, 0, out)
        self.assertFalse(os.path.exists(wt))
        bundle = os.path.join(self.archive, self.day, "bundles", "ws-item", "proj.bundle")
        self.assertIn(f"bundled to {bundle}", out)
        self.assertIn(f"refs/heads/item {sha}", self._restored(bundle))
        with open(bundle[:-len(".bundle")] + ".refs.txt") as fh:
            listing = fh.read()
        self.assertIn(f"HEAD {sha}\n", listing)
        self.assertIn(f"refs/heads/item {sha}\n", listing)
        self.assertEqual(self._remote_refs(), before)
        self.assertEqual(glob.glob(os.path.join(self.archive, "**", ".*tmp*"), recursive=True), [])

    def test_clone_bundles_every_branch_and_tag(self):
        cl = self.clone(self.url, "ws-cl")
        sh("git", "checkout", "-q", "-b", "side", cwd=cl)
        side = self.commit(cl, msg="side")
        sh("git", "tag", "-a", "-m", "t", "v1", cwd=cl)
        sh("git", "checkout", "-q", "main", cwd=cl)
        main = self.commit(cl, "m.txt", msg="main work")
        code, out = self.cli("remove", "--apply", "--bundle", "--archive-dir", self.archive, cl)
        self.assertEqual(code, 0, out)
        self.assertFalse(os.path.exists(cl))
        refs = self._restored(os.path.join(self.archive, self.day, "bundles", "ws-cl",
                                           "proj.bundle"))
        self.assertIn(f"refs/heads/side {side}", refs)
        self.assertIn(f"refs/heads/main {main}", refs)
        self.assertIn("refs/tags/v1 ", refs)

    def test_without_bundle_class_b_is_refused_with_hint(self):
        wt = self.worktree(self.main, "ws-item", "item")
        self.commit(wt, msg="unpushed")
        code, out = self.cli("remove", "--apply", wt)
        self.assertEqual(code, 1)
        self.assertIn("class B: removable after bundle", out)
        self.assertIn("remove --bundle", out)
        self.assertTrue(os.path.isdir(wt))

    def test_class_c_is_refused_even_with_bundle(self):
        wt = self.worktree(self.main, "ws-item", "item")
        self.commit(wt, msg="unpushed")
        self.write(wt, "dirty.txt", "x")
        code, out = self.cli("remove", "--apply", "--bundle", "--archive-dir", self.archive, wt)
        self.assertEqual(code, 1)
        self.assertIn("class C", out)
        self.assertTrue(os.path.isdir(wt))
        self.assertFalse(os.path.exists(self.archive))

    def test_archive_inside_a_root_is_refused(self):
        wt = self.worktree(self.main, "ws-item", "item")
        self.commit(wt, msg="unpushed")
        code, out = self.cli("remove", "--apply", "--bundle", "--archive-dir",
                             os.path.join(self.ws, "archive"), wt)
        self.assertEqual(code, 1)
        self.assertIn("lies inside", out)
        self.assertTrue(os.path.isdir(wt))

    def test_refs_changed_after_bundle_refuses_and_keeps_bundle(self):
        cl = self.clone(self.url, "ws-cl")
        self.commit(cl, msg="unpushed")
        co = self.by_path(self.build())[cl]
        self.assertEqual(co.cls, "B", co.reasons)
        real_write = archive.write

        def write_then_branch(*args, **kw):
            b = real_write(*args, **kw)
            sh("git", "branch", "late", "HEAD~1", cwd=cl)
            return b

        with mock.patch.object(archive, "write", side_effect=write_then_branch):
            with self.assertRaisesRegex(rm_mod.Refused, "bundle kept at .*proj.bundle"):
                rm_mod.remove_checkout(co, [self.ws], [self.projects], [],
                                       bundle_to=self.archive)
        self.assertTrue(os.path.isdir(cl))
        self.assertTrue(os.path.isfile(os.path.join(self.archive, self.day, "bundles", "ws-cl",
                                                    "proj.bundle")))

    def test_failed_verification_writes_no_bundle(self):
        wt = self.worktree(self.main, "ws-item", "item")
        self.commit(wt, msg="unpushed")
        co = self.by_path(self.build())[wt]
        with mock.patch.object(archive, "_list_heads", return_value={}):
            with self.assertRaisesRegex(rm_mod.Refused, "bundle not written"):
                rm_mod.remove_checkout(co, [self.ws], [self.projects], [],
                                       bundle_to=self.archive)
        self.assertTrue(os.path.isdir(wt))
        self.assertEqual(glob.glob(os.path.join(self.archive, "**", "*.bundle"), recursive=True,
                                   include_hidden=True),
                         [])

    def test_class_b_without_bundle_to_is_refused(self):
        wt = self.worktree(self.main, "ws-item", "item")
        self.commit(wt, msg="unpushed")
        co = self.by_path(self.build())[wt]
        with self.assertRaisesRegex(rm_mod.Refused, "only class A"):
            rm_mod.remove_checkout(co, [self.ws], [self.projects], [])

    def test_existing_bundle_is_never_overwritten(self):
        wt = self.worktree(self.main, "ws-item", "item")
        head = self.commit(wt, msg="unpushed")
        first = archive.write(wt, self.ws, "worktree", head, self.archive)
        second = archive.write(wt, self.ws, "worktree", head, self.archive)
        self.assertTrue(first.path.endswith("/ws-item/proj.bundle"))
        self.assertTrue(second.path.endswith("/ws-item/proj.2.bundle"))
        self.assertTrue(os.path.isfile(second.path[:-len(".bundle")] + ".refs.txt"))

    def test_refs_changed_during_final_scan_refuse(self):
        cl = self.clone(self.url, "ws-cl")
        self.commit(cl, msg="unpushed")
        co = self.by_path(self.build())[cl]
        real = rm_mod._recheck_local

        def late_branch(*args, **kw):
            result = real(*args, **kw)
            if len(args) > 5 or "unlockable" in kw:   # the final scan before deletion
                sh("git", "branch", "late", "HEAD~1", cwd=cl)
            return result

        with mock.patch.object(rm_mod, "_recheck_local", side_effect=late_branch):
            with self.assertRaisesRegex(rm_mod.Refused, "refs changed since they were bundled"):
                rm_mod.remove_checkout(co, [self.ws], [self.projects], [],
                                       bundle_to=self.archive)
        self.assertTrue(os.path.isdir(cl))

    def test_archive_symlinked_into_the_checkout_is_refused(self):
        cl = self.clone(self.url, "ws-cl")
        self.commit(cl, msg="unpushed")
        co = self.by_path(self.build())[cl]
        os.makedirs(self.archive)
        os.symlink(os.path.join(cl, ".git"), os.path.join(self.archive, self.day))
        with self.assertRaisesRegex(rm_mod.Refused, "lies inside"):
            rm_mod.remove_checkout(co, [self.ws], [self.projects], [], bundle_to=self.archive)
        self.assertTrue(os.path.isdir(cl))

    def test_sha256_repository_and_line_separator_in_a_ref_name(self):
        repo = os.path.join(self.ws, "ws-sha", "proj")
        sh("git", "init", "-q", "--object-format=sha256", repo)
        head = self.commit(repo, msg="one")
        sh("git", "branch", "a\u2028b", cwd=repo)
        b = archive.write(repo, self.ws, "clone", head, self.archive)
        self.assertEqual(b.refs["refs/heads/a\u2028b"], head)
        self.assertEqual(len(head), 64)

    def test_archive_in_a_main_root_or_case_alias_refused_in_dry_run_too(self):
        wt = self.worktree(self.main, "ws-item", "item")
        self.commit(wt, msg="unpushed")
        inside = os.path.join(self.projects, "archive")
        for args in (("remove",), ("remove", "--apply")):
            code, out = self.cli(*args, "--bundle", "--archive-dir", inside, wt)
            self.assertEqual(code, 1, out)
            self.assertIn("lies inside", out)
        self.assertFalse(os.path.exists(inside))
        alias = os.path.join(os.path.dirname(self.ws), os.path.basename(self.ws).upper())
        if os.path.exists(alias):   # a case-insensitive file system (macOS default)
            code, out = self.cli("remove", "--apply", "--bundle", "--archive-dir",
                                 os.path.join(alias, "ws-item", "proj", "x"), wt)
            self.assertEqual(code, 1, out)
            self.assertTrue(os.path.isdir(wt))

    def test_worktree_branch_ending_in_a_line_separator(self):
        wt = self.worktree(self.main, "ws-item", "item\u2028")
        head = self.commit(wt, msg="unpushed")
        b = archive.write(wt, self.ws, "worktree", head, self.archive)
        self.assertEqual(b.refs, {"HEAD": head, "refs/heads/item\u2028": head})

    def test_nested_symlink_into_the_checkout_refused_in_dry_run_and_apply(self):
        cl = self.clone(self.url, "ws-cl")
        self.commit(cl, msg="unpushed")
        bundles = os.path.join(self.archive, self.day, "bundles")
        os.makedirs(bundles)
        os.symlink(os.path.join(cl, ".git"), os.path.join(bundles, "ws-cl"))
        for args in (("remove",), ("remove", "--apply")):
            code, out = self.cli(*args, "--bundle", "--archive-dir", self.archive, cl)
            self.assertEqual(code, 1, out)
            self.assertIn("lies inside", out)
        self.assertTrue(os.path.isdir(cl))

    def test_bundle_swapped_for_a_symlink_is_not_safe(self):
        wt = self.worktree(self.main, "ws-item", "item")
        head = self.commit(wt, msg="unpushed")
        b = archive.write(wt, self.ws, "worktree", head, self.archive)
        self.assertEqual(b.still_safe(), "")
        moved = os.path.join(wt, "moved.bundle")
        os.rename(b.path, moved)
        os.symlink(moved, b.path)
        self.assertIn("was replaced", b.still_safe())

    def test_unreadable_directory_above_the_archive_does_not_block(self):
        wt = self.worktree(self.main, "ws-item", "item")
        self.commit(wt, msg="unpushed")
        above = os.path.join(self.tmp, "above")
        os.makedirs(os.path.join(above, "archive"))
        os.chmod(above, 0o111)
        self.addCleanup(os.chmod, above, 0o755)
        code, out = self.cli("remove", "--apply", "--bundle", "--archive-dir",
                             os.path.join(above, "archive"), wt)
        self.assertEqual(code, 0, out)
        self.assertFalse(os.path.exists(wt))

    def test_bundle_overwritten_in_place_is_not_safe(self):
        wt = self.worktree(self.main, "ws-item", "item")
        head = self.commit(wt, msg="unpushed")
        b = archive.write(wt, self.ws, "worktree", head, self.archive)
        with open(b.path, "ab") as fh:
            fh.write(b"x")
        self.assertIn("was replaced", b.still_safe())


class TestLooseRootFiles(GitFixture):
    def test_loose_files_in_a_root_are_never_touched(self):
        url = self.network_repo()
        self.clone(url, "ws-done")   # class A, removed by the run
        brief = os.path.join(self.ws, "common-template-brief.md")
        self.write(self.ws, "common-template-brief.md", "template\n")
        old = time.time() - 400 * 3600
        os.utime(brief, (old, old))
        code, out = self.cli("--apply", "--min-stale-hours", "1")
        self.assertEqual(code, 0, out)
        self.assertFalse(os.path.exists(os.path.join(self.ws, "ws-done", "proj")))
        with open(brief) as fh:
            self.assertEqual(fh.read(), "template\n")


if __name__ == "__main__":
    unittest.main()
