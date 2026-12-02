"""Test gate for agent-stuff/coordination: no secrets, no expired campaign add-ons."""
import datetime as dt
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "..", "tools", "agent-run"))

from agent_run import rules  # noqa: E402


class CoordinationTests(unittest.TestCase):
    def test_no_secrets_in_rules_and_templates(self):
        findings = rules.secret_findings()
        self.assertEqual([], [str(f) for f in findings], "secret check found something")

    def test_no_expired_campaign_addons(self):
        self.assertEqual([], rules.expired(),
                         "expired or undated campaign add-ons: delete them or extend Expires")

    def test_expiry_reports_past_dates(self):
        dates = rules.campaign_expiry()
        self.assertTrue(dates)
        latest = max(d for d in dates.values() if d)
        self.assertEqual(sorted(dates), rules.expired(latest + dt.timedelta(days=1)))

    def test_expected_files(self):
        for p in ("rules/common.md", "rules/std.md", "rules/claude-common.md",
                  "rules/codex-common.md", "templates/merge.md", "templates/round.md",
                  "templates/scout.md", "templates/clerk.md", "templates/implement.md",
                  "skip.txt", "README.md"):
            self.assertTrue(os.path.isfile(rules.path(p)), p)

    def test_skip_list(self):
        skip = rules.skip_list()
        self.assertIn("opendaw", skip)
        self.assertIn("matters", skip)
        self.assertTrue(all(s == s.lower() and " " not in s for s in skip))

    def test_new_templates_render(self):
        clerk = rules.render("clerk.md", NAME="merge-x", JOB="x", REPO="ephes/demo",
                             RULES="rules/common.md")
        self.assertIn("merge-x", clerk)
        impl = rules.render("implement.md", N="x", NR="1", R="demo", BL="B01 (t: a)")
        self.assertIn("demo", impl)


if __name__ == "__main__":
    unittest.main()
