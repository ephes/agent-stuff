"""Tests for check_skill_inventory.py on small synthetic repositories."""
import pathlib
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import check_skill_inventory as inv  # noqa: E402

README = """# demo

## Skill inventory

| Agent | Skill | Purpose |
|-------|-------|---------|
| Codex | `alpha` | first |
| Codex, Claude | `beta` | second, mentions `other` in the purpose |

## Repo structure

```text
agent-stuff/
  codex/
    skills/
      alpha/   # a comment
      beta/
  claude/
    skills/
      beta/
  tools/
    thing/
```

## Later
"""


class InventoryTests(unittest.TestCase):
    def make(self, readme, skills):
        tmp = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(tmp))
        (tmp / "README.md").write_text(readme, encoding="utf-8")
        for skill in skills:
            (tmp / skill).mkdir(parents=True)
            (tmp / skill / "SKILL.md").write_text("---\nname: x\n---\n", encoding="utf-8")
        return tmp

    def test_complete_inventory_passes(self):
        root = self.make(README, ["codex/skills/alpha", "codex/skills/beta", "claude/skills/beta"])
        self.assertEqual([], inv.problems(root))

    def test_skill_missing_from_table_and_tree_fails(self):
        root = self.make(README, ["codex/skills/alpha", "codex/skills/beta", "claude/skills/beta",
                                  "pi/skills/gamma"])
        self.assertEqual(["pi/skills/gamma: missing from the README skill inventory table (no row for Pi)",
                          "pi/skills/gamma: missing from the README repo structure tree"],
                         inv.problems(root))

    def test_name_only_in_purpose_column_does_not_count(self):
        root = self.make(README, ["codex/skills/alpha", "codex/skills/beta", "claude/skills/beta",
                                  "codex/skills/other"])
        self.assertIn("codex/skills/other: missing from the README skill inventory table (no row for Codex)",
                      inv.problems(root))

    def test_skill_in_table_but_under_wrong_agent_in_tree_fails(self):
        root = self.make(README, ["codex/skills/alpha", "codex/skills/beta", "pi/skills/beta"])
        self.assertEqual(["pi/skills/beta: missing from the README skill inventory table (no row for Pi)",
                          "pi/skills/beta: missing from the README repo structure tree",
                          "claude/skills/beta/: listed in the README repo structure tree but has no SKILL.md"],
                         inv.problems(root))

    def test_row_of_another_agent_does_not_count(self):
        readme = README.replace("| Codex | `alpha` | first |",
                                "| Claude | `alpha` | first |\n| Pi | `alpha` | uses templates from `codex/skills/` |")
        root = self.make(readme, ["codex/skills/alpha", "codex/skills/beta", "claude/skills/beta"])
        self.assertEqual(["codex/skills/alpha: missing from the README skill inventory table (no row for Codex)"],
                         inv.problems(root))

    def test_shared_copy_named_in_purpose_counts(self):
        readme = README.replace("| Codex | `alpha` | first |",
                                "| Claude | `alpha` | One shared copy under `codex/skills/` |")
        root = self.make(readme, ["codex/skills/alpha", "codex/skills/beta", "claude/skills/beta"])
        self.assertEqual([], inv.problems(root))

    def test_shared_marker_path_is_case_sensitive(self):
        readme = README.replace("| Codex | `alpha` | first |",
                                "| Claude | `alpha` | one copy under `CODEX/skills/` |")
        root = self.make(readme, ["codex/skills/alpha", "codex/skills/beta", "claude/skills/beta"])
        self.assertEqual(["codex/skills/alpha: missing from the README skill inventory table (no row for Codex)"],
                         inv.problems(root))

    def test_missing_sections_are_reported(self):
        root = self.make("# demo\n", ["codex/skills/alpha"])
        self.assertEqual(["README.md: no '## Skill inventory' section",
                          "README.md: no '## Repo structure' section"], inv.problems(root))

    def test_this_repository_passes(self):
        self.assertEqual([], inv.problems(inv.ROOT))


if __name__ == "__main__":
    unittest.main()
