"""Test gate for agent-stuff/coordination: no secrets, no expired campaign add-ons."""
import datetime as dt
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "..", "tools", "agent-run"))

from agent_run import rules, secretscan  # noqa: E402

REPO = os.path.abspath(os.path.join(HERE, "..", ".."))
# Kinds a provider's secret scanner (GitHub) recognises in plain text: a test fixture must build
# such a value at runtime (string concatenation), never commit it as one literal.
PROVIDER_KINDS = {"telegram-bot-token"}


class CoordinationTests(unittest.TestCase):
    def test_no_secrets_in_rules_and_templates(self):
        findings = rules.secret_findings()
        self.assertEqual([], [str(f) for f in findings], "secret check found something")

    def test_no_secrets_in_tracked_files(self):
        """Repo-wide: no finding outside tests/, and no provider-format token anywhere."""
        import subprocess
        files = subprocess.run(["git", "ls-files", "-z"], cwd=REPO, capture_output=True,
                               text=True, check=True).stdout.split("\0")
        bad = []
        for rel in filter(None, files):
            path = os.path.join(REPO, rel)
            if not os.path.isfile(path):
                continue
            in_tests = "/tests/" in "/" + rel
            with open(path, "rb") as fh:
                found = secretscan.scan_bytes(fh.read(), rel)
            if secretscan.is_secret_path(path):
                found.append(secretscan.Finding(rel, 0, "secret-file-name"))
            for f in found:
                if f.kind in PROVIDER_KINDS or not in_tests:
                    bad.append(f"{rel}: {f.kind}")
        self.assertEqual([], sorted(set(bad)), "secret-shaped literal committed")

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
                  "rules/codex-common.md", "rules/brief-report.md", "rules/brief-code.md",
                  "rules/brief-deploy.md", "templates/merge.md", "templates/round.md",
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
        impl = rules.render("implement.md", N="x", SCOUT="scout1", STEM="scout-round1", R="demo", BL="B01 (t: a)")
        self.assertIn("demo", impl)


if __name__ == "__main__":
    unittest.main()
