import json
import os
import subprocess
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

import day_git
import day_review

DAY = date(2026, 3, 29)  # 23 hours in Berlin
START = "2026-03-28T23:00:00Z"
END = "2026-03-29T22:00:00Z"
EARLY = "2026-03-28T22:59:59Z"


class ReviewTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name)
        (home / "projects").mkdir()
        self.config = home / ".config/agent-stuff/topics.md"
        self.config.parent.mkdir(parents=True)
        self.config.write_text(
            "| Topic | Title | Session | Projects |\n"
            "| `sample` (parent) | Sample | [Sample] | widget (old, new), `other` |\n"
        )
        self.rows = []
        self.items = []
        self.calls = []
        for mock in (
            patch.object(Path, "home", return_value=home),
            patch.object(day_review, "work", self.work),
        ):
            mock.start()
            self.addCleanup(mock.stop)

    def work(self, *args):
        self.calls.append(args)
        if args[:2] == ("events", "--after"):
            if args[-1] == "1":
                return {"head": 501}
            low = int(args[2])
            return {"events": [row for row in self.rows if low < row["id"] <= low + 500]}
        if args == ("items",):
            return {"items": self.items}
        if args == ("coord", "list"):
            return {
                "coordinations": [
                    {"slug": "sample", "updated_at": START, "state": "new"},
                    {"slug": "later", "updated_at": END, "state": "next day"},
                ]
            }
        if args == ("daily", "show", "--day", DAY.isoformat()):
            return {"selections": [{"id": 42, "picks": []}]}
        self.fail(args)

    @patch.object(day_review, "atlas", side_effect=subprocess.TimeoutExpired("ssh", 5))
    def test_berlin_day_history_filter_and_atlas_outage(self, atlas):
        self.rows = [
            {"id": n, "item": "history", "created_at": when, "kind": "note", "summary": "detail"}
            for n, when in enumerate((START, "2026-03-29T21:59:59Z", END), 1)
        ]
        for slug, updated, finished in [
            ("history", END, None),
            ("reported", END, START),
            ("changed", START, None),
            ("outside", EARLY, END),
            ("feed-x", START, None),
            ("mail-x", START, None),
            ("catalog-x", START, None),
            ("bundle", START, None),
        ]:
            self.items.append(
                {
                    "slug": slug,
                    "project": "widget",
                    "stage": "open",
                    "title": "example",
                    "campaign": "buendel" if slug == "bundle" else "",
                    "updated_at": updated,
                    "finished_at": finished,
                }
            )
        result = day_review.collect(DAY)
        start, end = atlas.call_args.args
        self.assertEqual(end - start, 23 * 3600)
        self.assertEqual(result["unavailable"], ["atlas"])
        self.assertEqual(
            result["counts"],
            {"items": 3, "finished": 1, "commits": 0, "repos": 0, "coordinations": 1, "daily": 1},
        )
        sample = result["topics"]["sample"]
        self.assertEqual([i["slug"] for i in sample["items"]], ["history", "reported", "changed"])
        self.assertEqual(len(sample["items"][0]["events"]), 2)
        self.assertEqual(sample["coordination"]["state"], "new")
        self.assertEqual(result["topics"]["journal"]["daily"][0]["id"], 42)
        self.assertNotIn("later", result["topics"])
        self.assertIn(("events", "--after", "0", "--limit", "500"), self.calls)

    def test_same_commit_on_two_hosts_and_unmapped_repo(self):
        entry = {"time": 1774742400, "sha": "abc", "subject": "new view"}
        local = {"repos": {"other": [entry]}, "failed": [], "scanned": 1}
        remote = {"repos": {"other": [entry], "extra": [entry]}, "failed": ["broken"], "scanned": 3}
        with (
            patch.object(day_git, "scan", return_value=local),
            patch.object(day_review, "atlas", return_value=remote),
        ):
            result = day_review.collect(DAY)
        self.assertEqual(result["counts"]["commits"], 2)
        self.assertEqual(result["topics"]["sample"]["repos"]["other"]["abc"]["hosts"], ["studio", "atlas"])
        self.assertIn("extra", result["topics"])
        self.assertEqual(result["hosts"]["atlas"]["failed"], ["broken"])

    def test_missing_sources_keep_remaining_results(self):
        self.config.unlink()
        with (
            patch.object(day_review, "work", side_effect=OSError),
            patch.object(day_review, "atlas", return_value={"scanned": 0, "failed": [], "repos": {}}),
        ):
            result = day_review.collect(DAY)
        self.assertEqual(result["unavailable"], ["topics", "events", "items", "coordinations", "daily"])
        self.assertIn("studio", result["hosts"])
        json.dumps(result)


class GitTests(unittest.TestCase):
    def test_all_refs_commit_time_boundaries_and_broken_repo(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "broken/.git").mkdir(parents=True)
            repo = root / "example"
            repo.mkdir()

            def git(*args, when=START):
                env = dict(
                    os.environ,
                    GIT_AUTHOR_DATE=EARLY,
                    GIT_COMMITTER_DATE=when,
                    GIT_CONFIG_GLOBAL=os.devnull,
                    GIT_CONFIG_NOSYSTEM="1",
                )
                subprocess.run(
                    ["git", "-c", "user.name=Test", "-c", "user.email=t@example.test", *args],
                    env=env,
                    cwd=repo,
                    check=True,
                    capture_output=True,
                )

            git("init", "-b", "main")
            git("commit", "--allow-empty", "-m", "early", when=EARLY)
            git("checkout", "-b", "side")
            git("commit", "--allow-empty", "-m", "start")
            git("commit", "--allow-empty", "-m", "last", when="2026-03-29T21:59:59Z")
            git("checkout", "main")
            git("commit", "--allow-empty", "-m", "end", when=END)
            result = day_git.scan(
                root, int(day_review.timestamp(START).timestamp()), int(day_review.timestamp(END).timestamp())
            )
        self.assertEqual(result["failed"], ["broken"])
        self.assertEqual([entry["subject"] for entry in result["repos"]["example"]], ["last", "start"])
