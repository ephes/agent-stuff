import contextlib
import datetime as dt
import io
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import journal_note  # noqa: E402

DAY = dt.date(2026, 12, 17)
REL = "2026/12/2026-12-17.md"
TEMPLATE = "## Todo\n```tasks\nnot done\n```\n"


class NoteTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.vault = Path(self.tmp.name) / "vault"
        (self.vault / "templates").mkdir(parents=True)
        (self.vault / "templates" / "daily.md").write_text(TEMPLATE, encoding="utf-8")
        self.env = {
            "JOURNAL_VAULT": str(self.vault),
            "JOURNAL_STATE": str(Path(self.tmp.name) / "state"),
            "JOURNAL_OBSIDIAN_RUNNING": "1",
        }
        self.saved = {key: os.environ.get(key) for key in self.env}
        os.environ.update(self.env)

    def tearDown(self):
        for key, value in self.saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self.tmp.cleanup()

    @property
    def note(self):
        return self.vault / REL

    def write_note(self, text, age=600):
        self.note.parent.mkdir(parents=True, exist_ok=True)
        self.note.write_text(text, encoding="utf-8")
        past = time.time() - age
        os.utime(self.note, (past, past))

    def write_layout(self, active=True):
        layout = {
            "main": {
                "type": "split",
                "children": [
                    {
                        "type": "tabs",
                        "children": [
                            {"id": "a1", "type": "leaf", "state": {"type": "markdown", "state": {"file": REL}}},
                            {"id": "b2", "type": "leaf", "state": {"type": "markdown", "state": {"file": "x.md"}}},
                        ],
                    }
                ],
            },
            "active": "a1" if active else "b2",
        }
        (self.vault / ".obsidian").mkdir(exist_ok=True)
        (self.vault / ".obsidian" / "workspace.json").write_text(json.dumps(layout), encoding="utf-8")

    def run_main(self, *argv, stdin=None):
        out, err = io.StringIO(), io.StringIO()
        old_stdin = sys.stdin
        if stdin is not None:
            sys.stdin = io.StringIO(stdin)
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = journal_note.main(list(argv))
        finally:
            sys.stdin = old_stdin
        return code, out.getvalue(), err.getvalue()


class PathTests(NoteTestCase):
    def test_path_follows_vault_layout(self):
        code, out, _ = self.run_main("path", "--date", "2026-12-17")
        self.assertEqual(code, 0)
        self.assertEqual(out.strip(), str(self.vault / REL))

    def test_bad_date_is_input_error(self):
        code, _, err = self.run_main("path", "--date", "17.12.2026")
        self.assertEqual(code, 2)
        self.assertIn("YYYY-MM-DD", err)

    def test_unknown_command_is_usage_error(self):
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(journal_note.main(["bogus"]), 64)


class EntryTests(unittest.TestCase):
    def test_bullets_and_tab_subpoints_pass(self):
        lines = journal_note.check_entry("- one [[Name]]\n\t- detail\n- two\n\n")
        self.assertEqual(lines, ["- one [[Name]]", "\t- detail", "- two"])

    def test_rejects_tasks_headings_spaces_and_gaps(self):
        for text in ("- [ ] buy milk", "## Heading", "  - spaces", "- a\n\n- b", "\t- starts indented", "plain text", ""):
            with self.subTest(text=text):
                with self.assertRaises(journal_note.InputError):
                    journal_note.check_entry(text)


class AddTests(NoteTestCase):
    def test_creates_missing_note_from_template(self):
        code, out, _ = self.run_main("add", "--date", "2026-12-17", "--from", "-", stdin="- first\n")
        self.assertEqual(code, 0, out)
        self.assertIn("created", out)
        self.assertEqual(self.note.read_text(encoding="utf-8"), "- first\n" + TEMPLATE)

    def test_inserts_above_todo_block_and_keeps_text(self):
        self.write_note("- morning\n\t- detail\n" + TEMPLATE)
        code, out, _ = self.run_main("add", "--date", "2026-12-17", "--from", "-", stdin="- evening\n")
        self.assertEqual(code, 0, out)
        self.assertEqual(
            self.note.read_text(encoding="utf-8"),
            "- morning\n\t- detail\n- evening\n" + TEMPLATE,
        )

    def test_template_only_note_gets_entry_on_top(self):
        self.write_note(TEMPLATE + "\n\n")
        self.run_main("add", "--date", "2026-12-17", "--from", "-", stdin="- one\n")
        self.assertEqual(self.note.read_text(encoding="utf-8"), "- one\n" + TEMPLATE + "\n\n")

    def test_appends_when_no_todo_block(self):
        self.write_note("- morning\n\n")
        self.run_main("add", "--date", "2026-12-17", "--from", "-", stdin="- evening\n")
        self.assertEqual(self.note.read_text(encoding="utf-8"), "- morning\n- evening\n")

    def test_same_entry_twice_is_unchanged(self):
        self.write_note("- morning\n" + TEMPLATE)
        self.run_main("add", "--date", "2026-12-17", "--from", "-", stdin="- evening\n")
        before = self.note.read_text(encoding="utf-8")
        code, out, _ = self.run_main("add", "--date", "2026-12-17", "--from", "-", stdin="- evening\n")
        self.assertEqual(code, 0)
        self.assertIn("unchanged", out)
        self.assertEqual(self.note.read_text(encoding="utf-8"), before)

    def test_recent_foreign_change_is_busy(self):
        self.write_note("- morning\n", age=10)
        self.write_layout(active=True)
        code, _, err = self.run_main("add", "--date", "2026-12-17", "--from", "-", stdin="- evening\n")
        self.assertEqual(code, 3)
        self.assertIn("open in Obsidian", err)
        self.assertEqual(self.note.read_text(encoding="utf-8"), "- morning\n")

    def test_open_but_quiet_note_is_written(self):
        self.write_note("- morning\n", age=600)
        self.write_layout(active=True)
        code, _, _ = self.run_main("add", "--date", "2026-12-17", "--from", "-", stdin="- evening\n")
        self.assertEqual(code, 0)

    def test_own_recent_write_is_not_busy(self):
        self.write_note("- morning\n", age=600)
        self.run_main("add", "--date", "2026-12-17", "--from", "-", stdin="- noon\n")
        code, _, err = self.run_main("add", "--date", "2026-12-17", "--from", "-", stdin="- evening\n")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.note.read_text(encoding="utf-8"), "- morning\n- noon\n- evening\n")

    def test_task_line_is_refused_without_writing(self):
        self.write_note("- morning\n")
        code, _, err = self.run_main("add", "--date", "2026-12-17", "--from", "-", stdin="- [ ] call\n")
        self.assertEqual(code, 2)
        self.assertIn("work app", err)
        self.assertEqual(self.note.read_text(encoding="utf-8"), "- morning\n")

    def test_similar_line_is_not_taken_for_the_entry(self):
        self.write_note("- Walked home\n\t- Walk\n" + TEMPLATE)
        code, out, _ = self.run_main("add", "--date", "2026-12-17", "--from", "-", stdin="- Walk\n")
        self.assertEqual(code, 0, out)
        self.assertIn("added", out)
        self.assertEqual(self.note.read_text(encoding="utf-8"), "- Walked home\n\t- Walk\n- Walk\n" + TEMPLATE)

    def test_missing_template_refuses_to_create(self):
        (self.vault / "templates" / "daily.md").unlink()
        code, _, err = self.run_main("add", "--date", "2026-12-17", "--from", "-", stdin="- first\n")
        self.assertEqual(code, 2)
        self.assertIn("template", err)
        self.assertFalse(self.note.exists())

    def test_note_created_meanwhile_is_merged_not_replaced(self):
        real = journal_note.atomic_write
        calls = []

        def racing(path, text, expected):
            if not calls:
                calls.append(1)
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("- phone\n" + TEMPLATE, encoding="utf-8")
                past = time.time() - 600
                os.utime(path, (past, past))
            return real(path, text, expected)

        journal_note.atomic_write = racing
        try:
            code, out, _ = self.run_main("add", "--date", "2026-12-17", "--from", "-", stdin="- first\n")
        finally:
            journal_note.atomic_write = real
        self.assertEqual(code, 0, out)
        self.assertEqual(self.note.read_text(encoding="utf-8"), "- phone\n- first\n" + TEMPLATE)

    def test_new_note_respects_umask(self):
        old = os.umask(0o077)
        try:
            self.run_main("add", "--date", "2026-12-17", "--from", "-", stdin="- first\n")
        finally:
            os.umask(old)
        self.assertEqual(self.note.stat().st_mode & 0o777, 0o600)

    def test_foreign_save_after_own_write_is_busy(self):
        self.write_note("- morning\n", age=600)
        self.run_main("add", "--date", "2026-12-17", "--from", "-", stdin="- noon\n")
        self.note.write_text("- morning\n- noon\n- typed\n", encoding="utf-8")
        code, _, err = self.run_main("add", "--date", "2026-12-17", "--from", "-", stdin="- evening\n")
        self.assertEqual(code, 3, err)

    def test_save_between_publish_and_record_is_not_taken_for_own(self):
        self.write_note("- morning\n", age=600)
        real = journal_note.remember_write

        def racing(path, st, digest):
            real(path, st, digest)
            with open(path, "r+", encoding="utf-8") as handle:  # in place: same inode
                handle.write("- MORNING")
            os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))

        journal_note.remember_write = racing
        try:
            self.run_main("add", "--date", "2026-12-17", "--from", "-", stdin="- noon\n")
        finally:
            journal_note.remember_write = real
        past = time.time() - 30
        os.utime(self.note, (past, past))
        code, _, err = self.run_main("add", "--date", "2026-12-17", "--from", "-", stdin="- evening\n")
        self.assertEqual(code, 3, err)

    def test_swapped_file_with_same_size_and_mtime_is_detected(self):
        self.write_note("- morning\n" + TEMPLATE)
        real = journal_note.atomic_write
        calls = []

        def racing(path, text, expected):
            if not calls:
                calls.append(1)
                other = path.with_name("synced.md")
                other.write_text("- mornin2\n" + TEMPLATE, encoding="utf-8")
                os.utime(other, ns=(expected.st_atime_ns, expected.st_mtime_ns))
                os.replace(other, path)
            return real(path, text, expected)

        journal_note.atomic_write = racing
        try:
            code, out, _ = self.run_main("add", "--date", "2026-12-17", "--from", "-", stdin="- evening\n")
        finally:
            journal_note.atomic_write = real
        self.assertEqual(code, 0, out)
        self.assertEqual(self.note.read_text(encoding="utf-8"), "- mornin2\n- evening\n" + TEMPLATE)

    def test_keeps_file_mode_and_leaves_no_temp_file(self):
        self.write_note("- morning\n")
        os.chmod(self.note, 0o600)
        self.run_main("add", "--date", "2026-12-17", "--from", "-", stdin="- evening\n")
        self.assertEqual(self.note.stat().st_mode & 0o777, 0o600)
        self.assertEqual(sorted(p.name for p in self.note.parent.iterdir()), ["2026-12-17.md"])

    def test_change_between_read_and_rename_is_retried(self):
        self.write_note("- morning\n" + TEMPLATE)
        real = journal_note.atomic_write
        calls = []

        def racing(path, text, expected):
            if not calls:
                calls.append(1)
                path.write_text("- morning\n- phone\n" + TEMPLATE, encoding="utf-8")
                past = time.time() - 600
                os.utime(path, (past, past))
            return real(path, text, expected)

        journal_note.atomic_write = racing
        try:
            code, out, _ = self.run_main("add", "--date", "2026-12-17", "--from", "-", stdin="- evening\n")
        finally:
            journal_note.atomic_write = real
        self.assertEqual(code, 0, out)
        self.assertEqual(
            self.note.read_text(encoding="utf-8"),
            "- morning\n- phone\n- evening\n" + TEMPLATE,
        )


class CorrectionTests(NoteTestCase):
    def edit(self, text, *cmd):
        return self.run_main(*(cmd or ("replace",)), "--date", DAY.isoformat(), "--from", "-", stdin=text)

    def test_exact_subpoint_then_parent_keeps_other_bytes(self):
        original = "- old\r\n\t- old\r\n\t- older  \r\n" + TEMPLATE
        self.write_note(original)
        self.assertEqual(self.edit("\t- old\n\t- new\n")[0], 0)
        self.assertEqual(self.edit("- old\n- first\n")[0], 0)
        self.assertEqual(self.note.read_bytes(), ("- first\r\n\t- new\r\n\t- older  \r\n" + TEMPLATE).encode())
        self.assertEqual(self.edit("- old\n- first\n")[0], 2)

    def test_refuses_missing_note_and_missing_or_ambiguous_line(self):
        self.assertEqual(self.edit("- old\n- new")[0], 2)
        self.assertFalse(self.note.exists())
        for original in ("- older\n", "- old\n- old\n", TEMPLATE + "- old\n"):
            self.write_note(original)
            self.assertEqual(self.edit("- old\n- new")[0], 2)
            self.assertEqual(self.note.read_text(), original)

    def test_refuses_duplicate_tasks_reindent_and_multiline(self):
        original = "- old\n- other  \n" + TEMPLATE
        self.write_note(original)
        for new in ("- other", "- [ ] task", "\t- nested", "## Todo", "- first\n- second", ""):
            with self.subTest(new=new):
                self.assertEqual(self.edit("- old\n" + new)[0], 2)
                self.assertEqual(self.note.read_text(), original)
        before = self.note.stat()
        self.assertEqual(self.edit("- old\n- old")[0], 0)
        self.assertEqual(self.note.stat().st_ino, before.st_ino)

    def test_busy_and_sync_race_recheck_uniqueness(self):
        self.write_note("- old\n", age=1)
        self.assertEqual(self.edit("- old\n- new")[0], 3)
        self.write_note("- old\n")
        real = journal_note.atomic_write

        def sync(path, text, expected):
            self.write_note("- old\n- old\n")
            return real(path, text, expected)

        with patch.object(journal_note, "atomic_write", side_effect=sync):
            self.assertEqual(self.edit("- old\n- new")[0], 2)
        self.assertEqual(self.note.read_text(), "- old\n- old\n")

    def test_positioned_retry_checks_the_requested_side_and_block(self):
        original = "- first\n\t- detail\n- second\n" + TEMPLATE
        self.write_note(original)
        self.assertEqual(self.edit("- second\n\t- detail", "add", "--after")[0], 2)
        self.assertEqual(self.edit("- second\n\t- detail", "add", "--before")[0], 0)
        self.assertEqual(self.note.read_text(), original)
        self.assertEqual(self.edit("- second\n\t- last", "add", "--after")[0], 0)
        self.assertEqual(self.note.read_text(), "- first\n\t- detail\n- second\n\t- last\n" + TEMPLATE)

    def test_add_in_chronological_order_without_duplicates(self):
        self.write_note("- morning\n- evening\n" + TEMPLATE)
        self.assertEqual(self.edit("- evening\n- noon", "add", "--before")[0], 0)
        for _ in range(2):
            self.assertEqual(self.edit("- morning\n\t- early", "add", "--after")[0], 0)
        self.assertEqual(self.note.read_text(), "- morning\n\t- early\n- noon\n- evening\n" + TEMPLATE)


class StatusTests(NoteTestCase):
    def test_status_reports_layout_and_block(self):
        self.write_note("- morning\n" + TEMPLATE)
        self.write_layout(active=False)
        code, out, _ = self.run_main("status", "--date", "2026-12-17", "--json")
        self.assertEqual(code, 0)
        info = json.loads(out)
        self.assertTrue(info["exists"])
        self.assertTrue(info["has_todo_block"])
        self.assertTrue(info["open_in_obsidian"])
        self.assertFalse(info["active_in_obsidian"])
        self.assertTrue(info["safe_to_write"])

    def test_status_of_missing_note(self):
        code, out, _ = self.run_main("status", "--date", "2026-12-17", "--json")
        info = json.loads(out)
        self.assertEqual(code, 0)
        self.assertFalse(info["exists"])
        self.assertTrue(info["safe_to_write"])


if __name__ == "__main__":
    unittest.main()
