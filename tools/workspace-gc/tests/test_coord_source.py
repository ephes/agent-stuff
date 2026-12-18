"""Work-app close records for unpublished job commits and scout rounds."""

import os
import unittest
from unittest import mock

from workspace_gc import coordsource, husks, inventory, remove

from tests.helpers import ok_signals, sh
from tests.test_codex_clones import JOB, CodexCloneFixture


class WorkAppSourceFixture(CodexCloneFixture):
    def setUp(self):
        super().setUp()
        env = mock.patch.dict(os.environ, {"WORKSPACE_GC_COORD_SOURCE": "workapp"})
        env.start()
        self.addCleanup(env.stop)
        self.runs = {}
        self.calls = []
        coordsource._cache.clear()
        self.addCleanup(coordsource._cache.clear)
        patch = mock.patch.object(coordsource, "run_record", side_effect=self.fake_record)
        patch.start()
        self.addCleanup(patch.stop)

    def fake_record(self, name, cached=True):
        self.calls.append((name, cached))
        if name in self.runs:
            value = self.runs[name]
            return (None, value) if isinstance(value, str) else (value, "")
        return None, f"work run show {name}: exit 1 not found"

    def released(self, name, reason, repo="ephes/proj", **kw):
        self.runs[name] = {"name": name, "cleanup": "released", "released_reason": reason, "repo": repo, **kw}


class WorkAppJobCloneTest(WorkAppSourceFixture):
    def test_mode_defaults_to_file_and_rejects_typos(self):
        with mock.patch.dict(os.environ, {"WORKSPACE_GC_COORD_SOURCE": ""}):
            self.assertEqual(coordsource.mode(), "file")
        with mock.patch.dict(os.environ, {"WORKSPACE_GC_COORD_SOURCE": "work-app"}):
            with self.assertRaises(ValueError):
                coordsource.mode()

    def test_released_merged_job_is_A_and_files_are_ignored(self):
        cl = self.job_clone()
        self.record("dropped.txt", f"{JOB}\tproj\tfrom the old file")  # not read in workapp mode
        self.released(JOB, "merged " + "a" * 40)
        co = self.co(cl)
        self.assertEqual(co.cls, "A", co.reasons)
        self.assertIn("merged " + "a" * 40, co.reasons[0])
        code, out = self.cli("remove", "--apply", cl)
        self.assertEqual(code, 0, out)
        self.assertFalse(os.path.exists(cl))
        # The removal re-check asked the work app again, uncached.
        self.assertIn((JOB, False), self.calls)

    def test_dropped_and_none_releases(self):
        cl = self.job_clone()
        self.released(JOB, "dropped superseded")
        self.assertIn("dropped: superseded", self.co(cl).reasons[0])
        self.released(JOB, "none: no own commits")
        self.assertIn("dropped: none: no own commits", self.co(cl).reasons[0])

    def test_held_run_and_unreadable_work_app_release_nothing(self):
        cl = self.job_clone()
        self.record("merged.txt", f"{JOB}\tproj\tabc1234")  # would release in file mode
        self.runs[JOB] = {"name": JOB, "cleanup": "held", "repo": "ephes/proj"}
        co = self.co(cl)
        self.assertEqual(co.cls, "B", co.reasons)
        self.assertTrue(any("cleanup=held" in n for n in co.notes), co.notes)
        self.runs[JOB] = "work app not readable (no work env file)"
        co = self.co(cl)
        self.assertEqual(co.cls, "B", co.reasons)
        self.assertTrue(any("not readable" in n for n in co.notes), co.notes)
        code, out = self.cli("remove", "--apply", cl)
        self.assertEqual(code, 1, out)
        self.assertTrue(os.path.isdir(cl))

    def test_repository_must_match(self):
        cl = self.job_clone()
        self.released(JOB, "merged " + "a" * 40, repo="ephes/other")
        self.assertEqual(self.co(cl).cls, "B")

    def test_removal_refused_when_the_release_is_gone(self):
        cl = self.job_clone()
        self.released(JOB, "merged " + "a" * 40)
        inv = self.build()
        co = self.by_path(inv)[cl]
        self.assertEqual(co.cls, "A", co.reasons)
        self.runs[JOB] = {"name": JOB, "cleanup": "held", "repo": "ephes/proj"}
        with self.assertRaises(remove.Refused):
            remove.remove_checkout(co, inv.roots, [self.projects], [], signals=ok_signals())
        self.assertTrue(os.path.isdir(cl))

    def test_impl_workspace_is_a_job_clone_only_in_workapp_mode(self):
        cl = self.clone(self.url, "ws-impl-r9-proj", "proj")
        sh("git", "checkout", "-q", "-b", "impl/impl-r9-proj", cwd=cl)
        self.commit(cl, name="fix.txt", text="fix\n", msg="fix")
        self.released("impl-r9-proj", "merged " + "b" * 40)
        self.assertEqual(self.co(cl).cls, "A")
        with mock.patch.dict(os.environ, {"WORKSPACE_GC_COORD_SOURCE": "file"}):
            self.assertEqual(self.co(cl).cls, "B")

    def test_delivered_impl_clone_uses_normal_idle_even_with_a_release(self):
        job = "impl-r9-proj"
        cl = self.clone(self.url, f"ws-{job}", "proj")
        sh("git", "switch", "-q", "-c", f"impl/{job}", cwd=cl)
        head = self.commit(cl, name="fix.txt", text="fix\n", msg="fix")
        sh("git", "push", "-q", "origin", "HEAD:refs/heads/main", cwd=cl)
        self.released(job, f"merged {head}")
        co = self.co(cl, min_idle_hours=48, codex_idle_hours=0)
        self.assertEqual(co.cls, "D", co.reasons)
        self.assertIn("< 48h)", co.reasons[0])
        co = self.co(cl, min_idle_hours=0, codex_idle_hours=48)
        self.assertEqual(co.cls, "A", co.reasons)
        code, out = self.cli("remove", "--apply", cl)
        self.assertEqual(code, 0, out)
        self.assertFalse(os.path.exists(cl))
        self.assertEqual(self.calls, [])

    def test_husk_of_a_released_job(self):
        path = os.path.join(self.tmp, "ws", f"ws-cx-{JOB}")
        self.released(JOB, "merged " + "a" * 40)
        self.assertIn("(work app)", husks.codex_finished(path))
        self.runs[JOB] = "down"
        self.assertEqual(husks.codex_finished(path), "")


class WorkAppScoutTest(WorkAppSourceFixture):
    def test_scout_round_by_run_state(self):
        cl = self.clone(self.url, "ws-cx-scout7")
        self.record("scout7.out", "report\n\n## Runner closeout\n")  # ignored in workapp mode
        self.record("round7.archived", "")
        self.assertEqual(self.co(cl).cls, "D")
        self.assertIn("not finished in the work app", inventory.scout_unarchived(os.path.dirname(cl)))
        self.runs["scout7"] = {"name": "scout7", "state": "finished"}
        self.assertEqual(self.co(cl).cls, "A")
        self.assertEqual(inventory.scout_unarchived(os.path.dirname(cl)), "")


class RunRecordTest(unittest.TestCase):
    def test_run_record_uses_the_work_cli_and_caches(self):
        coordsource._cache.clear()
        self.addCleanup(coordsource._cache.clear)
        answers = iter([(0, '{"name": "x", "cleanup": "held"}', ""), (1, "", "HTTP 404")])
        with mock.patch.object(coordsource.sig_mod, "work_available", return_value=None), \
                mock.patch.object(coordsource.sig_mod, "run_work", side_effect=lambda *a: next(answers)) as rw:
            self.assertEqual(coordsource.run_record("x")[0]["cleanup"], "held")
            self.assertEqual(coordsource.run_record("x")[0]["cleanup"], "held")  # cached
            self.assertEqual(rw.call_count, 1)
            self.assertEqual(rw.call_args[0][2], ["run", "show", "x", "--json"])
            run, err = coordsource.run_record("x", cached=False)
            self.assertIsNone(run)
            self.assertIn("404", err)


class SwitchFileTest(unittest.TestCase):
    def test_the_host_switch_file_sets_the_mode(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            switch = os.path.join(tmp, "source")
            with mock.patch.dict(os.environ, {"COORD_SOURCE_FILE": switch, "WORKSPACE_GC_COORD_SOURCE": ""}):
                self.assertEqual(coordsource.mode(), "file")
                with open(switch, "w") as fh:
                    fh.write("workapp\n")
                self.assertEqual(coordsource.mode(), "workapp")
                with mock.patch.dict(os.environ, {"WORKSPACE_GC_COORD_SOURCE": "file"}):
                    self.assertEqual(coordsource.mode(), "file")
