"""Exercise the documented tmux runner without starting tmux or Codex."""

import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
import unittest


FISH = shutil.which("fish")


class TestTmuxBranch(unittest.TestCase):
    @unittest.skipUnless(FISH, "the tmux runner uses fish")
    def test_astra_guard(self):
        doc = Path(__file__).resolve().parents[1] / "codex-tmux-branch.md"
        runner_text = doc.read_text().split("<<'FISH'\n", 1)[1].split("\nFISH\n", 1)[0]
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            runner = root / "runner.fish"
            runner.write_text(runner_text + "\n")
            prompt = root / "prompt"
            prompt.touch()
            fake_codex = root / "codex"
            fake_codex.write_text("#!/bin/sh\necho 'fake codex started'\n")
            fake_codex.chmod(0o700)
            for model, expected in (
                ("gpt-6.2-sol", 0), ("gpt-6.2-astra", 2), ("gpt-6.3-astra", 2),
            ):
                with self.subTest(model=model):
                    result = subprocess.run(
                        [FISH, "--no-config", runner, prompt, root / "log", model],
                        env=dict(os.environ, PATH=f"{root}:/usr/bin:/bin"),
                        input="\n", capture_output=True, text=True, timeout=5,
                    )
                    self.assertEqual(expected, result.returncode, result.stderr)
                    if expected == 2:
                        self.assertIn(f"refused: {model}", result.stdout)
                        self.assertNotIn("fake codex started", result.stdout)
                    else:
                        self.assertIn("fake codex started", result.stdout)
