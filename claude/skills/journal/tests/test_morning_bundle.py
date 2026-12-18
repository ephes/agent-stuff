import unittest
from datetime import datetime

from morning_bundle import collect


class MorningBundleTest(unittest.TestCase):
    def test_reads_three_sources_with_berlin_dates_and_saved_cursor(self):
        moment = datetime.fromisoformat("2026-12-18T08:27:00+01:00")

        def call(*args):
            queries = {
                ("daily", "show", "--day", "2026-12-18"): {"selections": [{"note": None}]},
                ("daily", "show", "--day", "2026-12-17"): {
                    "selections": [{"note": "Morgenbündel bis 2026-12-17T07:27:00Z"}],
                },
                ("items", "--project", "journal", "--campaign", "buendel"): {"items": [
                    {"slug": "buendel-feed-2026-12-17", "stage": "done"},
                    {"slug": "buendel-mail-2026-12-18", "stage": "done"},
                    {"slug": "buendel-feed-2026-12-16", "stage": "done"},
                ]},
                ("notes", "buendel-feed-2026-12-17"): {"notes": [
                    {"created_at": "2026-12-17T07:26:00+00:00", "text": "Lesenswert · old\nold\nlink"},
                    {"created_at": "2026-12-17T07:28:00Z", "text": "Lesenswert · New\nNews.\nhttps://example.test/"},
                ]},
                ("notes", "buendel-mail-2026-12-18"): {"notes": [
                    {"created_at": "2026-12-17T23:15:00+00:00", "text": "Hinweis · Mail\nAntworten offen.\nhttps://example.test/"},
                ]},
                ("items", "--project", "journal", "--kind", "life", "--stage", "open,active,blocked"): {
                    "items": [{"slug": "feed-123", "campaign": "feed"}, {"slug": "junk", "campaign": "buendel"}],
                },
                ("items", "--campaign", "obs-triage", "--search", "obs-2026-12-17"): {"items": [
                    {"slug": "obs-2026-12-18-1", "stage": "idea"},
                    {"slug": "obs-2026-12-17-2", "stage": "done"},
                ]},
            }
            return queries[args]

        result = collect(moment, call)
        self.assertEqual(result["status"], "ready")
        self.assertEqual(result["hints"][0]["title"], "Mail")
        self.assertEqual([entry["title"] for entry in result["reading"]], ["New"])
        self.assertEqual([item["slug"] for item in result["todos"]], ["feed-123"])
        self.assertEqual([item["slug"] for item in result["obs"]], ["obs-2026-12-17-2"])
        self.assertEqual(result["record"]["note"], "Morgenbündel bis 2026-12-18T08:27:00+01:00")

    def test_an_existing_morning_record_skips_work(self):
        day = "2026-12-18"
        moment = datetime.fromisoformat(day + "T08:27:00+01:00")

        def call(*args):
            self.assertEqual(args, ("daily", "show", "--day", day))
            return {"selections": [{"note": "Morgenbündel bis " + moment.isoformat()}]}

        self.assertEqual(collect(moment, call), {"status": "already_shown"})
