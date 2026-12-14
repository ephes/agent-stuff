# model-floor: allow-file -- Pi lists older GPT ids; these fixtures prove the
# harness never picks one and refuses every id below the GPT-6.2 floor.
import unittest
from unittest import mock
from pi_review_loop import model

SAMPLE = """\
openai-codex/gpt-6.2-sol
openai-codex/gpt-5.5
openai-codex/gpt-5.1
anthropic/claude-opus-4-8
google/gemini-2.5-pro
openai-codex/gpt-4.1
"""

REAL_TABLE = """\
provider      model                context  max-out  thinking  images
openai-codex  gpt-5.2              272K     128K     yes       yes
openai-codex  gpt-5.3-codex        272K     128K     yes       yes
openai-codex  gpt-5.4              272K     128K     yes       yes
openai-codex  gpt-5.5              272K     128K     yes       yes
openai-codex  gpt-5.6-luna         372K     128K     yes       yes
openai-codex  gpt-6.1-sol          500K     128K     yes       yes
openai-codex  gpt-6.2-sol          372K     128K     yes       yes
openai-codex  gpt-5.6-terra        372K     128K     yes       yes
anthropic     claude-opus-4-8      200K     64K      yes       yes
"""


class TestResolveModel(unittest.TestCase):
    def test_picks_approved_model(self):
        self.assertEqual(model.resolve_model(SAMPLE), "openai-codex/gpt-6.2-sol")

    def test_does_not_automatically_upgrade_to_newer_version(self):
        out = "openai-codex/gpt-6.2-sol\nopenai-codex/gpt-5.7-terra\n"
        self.assertEqual(model.resolve_model(out), "openai-codex/gpt-6.2-sol")

    def test_rejects_other_provider_even_when_model_name_contains_gpt(self):
        out = "someprovider/gpt-9000-turbo\nother/gpt-3"
        self.assertEqual(model.resolve_model(out, fallback=None), None)

    def test_falls_back_when_no_gpt(self):
        self.assertEqual(
            model.resolve_model("anthropic/claude-opus-4-8\n", fallback="pin/x"),
            "pin/x",
        )

    def test_ignores_blank_and_noise_lines(self):
        out = "\n  \nAvailable models:\nopenai-codex/gpt-6.2-sol\n"
        self.assertEqual(model.resolve_model(out), "openai-codex/gpt-6.2-sol")

    def test_rejects_gpt_text_in_diagnostic_prose_without_table_header(self):
        out = "No models available. Use /login to log into a provider.\nDefault: gpt-5.5\n"
        self.assertEqual(model.resolve_model(out, fallback="pin/x"), "pin/x")

    def test_rejects_gpt_text_in_diagnostic_prose_after_table_header(self):
        out = "provider model context\nopenai-codex gpt-5.1 272K\nDefault: gpt-5.5\n"
        self.assertEqual(model.resolve_model(out, fallback="pin/x"), "pin/x")

    def test_resolve_from_cli_falls_back_on_missing_binary(self):
        with mock.patch("pi_review_loop.model.subprocess.run", side_effect=OSError):
            self.assertEqual(model.resolve_from_cli(fallback="pin/x"), "pin/x")

    def test_resolve_from_cli_parses_stdout(self):
        completed = mock.Mock(stdout="openai-codex/gpt-6.2-sol\n", stderr="", returncode=0)
        with mock.patch("pi_review_loop.model.subprocess.run", return_value=completed):
            self.assertEqual(model.resolve_from_cli(), "openai-codex/gpt-6.2-sol")

    def test_diagnostic_line_does_not_hide_listed_gpt_model(self):
        completed = mock.Mock(
            stdout="provider      model\nopenai-codex  gpt-6.2-sol  372K\n",
            stderr="No API key found for anthropic.\n",
            returncode=0,
        )
        with mock.patch("pi_review_loop.model.subprocess.run", return_value=completed):
            self.assertEqual(
                model.resolve_from_cli(require_available=True),
                "openai-codex/gpt-6.2-sol",
            )

    def test_require_available_rejects_no_models(self):
        completed = mock.Mock(
            stdout="",
            stderr="No models available. Use /login to log into a provider via OAuth or API key.",
            returncode=0,
        )
        with mock.patch("pi_review_loop.model.subprocess.run", return_value=completed):
            with self.assertRaises(model.PiUnavailable) as raised:
                model.resolve_from_cli(require_available=True)
        self.assertIn("no available models", str(raised.exception))

    def test_require_available_rejects_cli_failure(self):
        completed = mock.Mock(stdout="", stderr="No API key found for openai-codex.", returncode=1)
        with mock.patch("pi_review_loop.model.subprocess.run", return_value=completed):
            with self.assertRaises(model.PiUnavailable) as raised:
                model.resolve_from_cli(require_available=True)
        self.assertIn("No API key found", str(raised.exception))

    def test_require_available_rejects_generic_cli_failure(self):
        completed = mock.Mock(stdout="", stderr="network unreachable", returncode=2)
        with mock.patch("pi_review_loop.model.subprocess.run", return_value=completed):
            with self.assertRaises(model.PiUnavailable) as raised:
                model.resolve_from_cli(require_available=True)
        self.assertIn("failed with exit 2", str(raised.exception))

    def test_require_available_rejects_failed_cli_even_with_model_text(self):
        completed = mock.Mock(stdout="openai-codex gpt-5.5 272K\n", stderr="", returncode=2)
        with mock.patch("pi_review_loop.model.subprocess.run", return_value=completed):
            with self.assertRaises(model.PiUnavailable) as raised:
                model.resolve_from_cli(require_available=True)
        self.assertIn("failed with exit 2", str(raised.exception))

    def test_ensure_available_rejects_non_gpt_model_listing(self):
        completed = mock.Mock(
            stdout="provider      model\nanthropic     claude-opus-4-8\n",
            stderr="",
            returncode=0,
        )
        with mock.patch("pi_review_loop.model.subprocess.run", return_value=completed):
            with self.assertRaises(model.PiUnavailable):
                model.ensure_available()

    def test_ensure_available_accepts_listing_with_unrelated_diagnostic(self):
        completed = mock.Mock(
            stdout="provider      model\nopenai-codex  gpt-6.2-sol\n",
            stderr="No API key found for anthropic.\n",
            returncode=0,
        )
        with mock.patch("pi_review_loop.model.subprocess.run", return_value=completed):
            self.assertIsNone(model.ensure_available())

    def test_ensure_available_rejects_no_models(self):
        completed = mock.Mock(stdout="", stderr="No models available.", returncode=0)
        with mock.patch("pi_review_loop.model.subprocess.run", return_value=completed):
            with self.assertRaises(model.PiUnavailable):
                model.ensure_available()

    def test_ensure_available_rejects_no_models_with_help_paths(self):
        completed = mock.Mock(
            stdout="",
            stderr=(
                "No models available. Use /login to log into a provider via OAuth or API key.\n"
                "  /opt/homebrew/Cellar/pi/docs/providers.md\n"
                "  /opt/homebrew/Cellar/pi/docs/models.md\n"
            ),
            returncode=0,
        )
        with mock.patch("pi_review_loop.model.subprocess.run", return_value=completed):
            with self.assertRaises(model.PiUnavailable):
                model.ensure_available()

    def test_ensure_available_rejects_no_models_with_prose_help(self):
        completed = mock.Mock(
            stdout="",
            stderr=(
                "No models available.\n"
                "See https://example.com/docs for setup\n"
                "Run pi and use /login\n"
            ),
            returncode=0,
        )
        with mock.patch("pi_review_loop.model.subprocess.run", return_value=completed):
            with self.assertRaises(model.PiUnavailable):
                model.ensure_available()

    def test_state_lock_denial_is_not_an_authentication_diagnosis(self):
        for lock in ("auth.json.lock", "settings.json.lock"):
            for error in ("EPERM", "EACCES"):
                for resolver in (
                    lambda: model.resolve_from_cli(require_available=True),
                    lambda: model.ensure_model_available(model.DEFAULT_MODEL),
                ):
                    with self.subTest(lock=lock, error=error, resolver=resolver):
                        completed = mock.Mock(
                            stdout="",
                            stderr=f"{error}: permission denied, mkdir '/profile/{lock}'",
                            returncode=1,
                        )
                        with mock.patch("pi_review_loop.model.subprocess.run", return_value=completed) as run:
                            with self.assertRaises(model.PiUnavailable) as raised:
                                resolver()
                        message = str(raised.exception)
                        self.assertIn("local state access blocked", message)
                        self.assertIn("authentication and model availability were not verified", message)
                        self.assertNotIn("/login", message)
                        run.assert_called_once()

    def test_lock_denial_cannot_be_hidden_by_a_model_table(self):
        completed = mock.Mock(
            stdout=REAL_TABLE,
            stderr="EPERM: mkdir '/profile/auth.json.lock'",
            returncode=0,
        )
        with mock.patch("pi_review_loop.model.subprocess.run", return_value=completed):
            with self.assertRaises(model.PiUnavailable):
                model.resolve_from_cli(require_available=True)
            with self.assertRaises(model.PiUnavailable):
                model.ensure_model_available(model.DEFAULT_MODEL)

    def test_unrelated_permission_warning_does_not_hide_usable_model(self):
        completed = mock.Mock(
            stdout=REAL_TABLE,
            stderr="EACCES: mkdir '/profile/optional-extension-cache'",
            returncode=0,
        )
        with mock.patch("pi_review_loop.model.subprocess.run", return_value=completed):
            self.assertEqual(model.resolve_from_cli(require_available=True), model.DEFAULT_MODEL)
            self.assertEqual(model.ensure_model_available(model.DEFAULT_MODEL), model.DEFAULT_MODEL)

    def test_ensure_model_available_strips_thinking_suffix(self):
        completed = mock.Mock(
            stdout="provider model\nopenai-codex gpt-6.2-sol\n",
            stderr="",
            returncode=0,
        )
        with mock.patch("pi_review_loop.model.subprocess.run", return_value=completed) as run:
            self.assertEqual(
                model.ensure_model_available("openai-codex/gpt-6.2-sol:high")
                , "openai-codex/gpt-6.2-sol"
            )
        self.assertEqual(
            run.call_args.args[0],
            ["pi", "--list-models", "gpt"],
        )

    def test_ensure_model_available_rejects_no_match(self):
        with self.assertRaises(model.PiUnavailable) as raised:
            model.ensure_model_available("bogus/model")
        self.assertIn("unsupported Pi review model", str(raised.exception))

    def test_rejects_claude_openrouter_and_local_review_models_before_cli(self):
        for candidate in (
            "anthropic/claude-opus-4-8",
            "openrouter/anthropic/claude-opus-4.8",
            "ollama/qwen3-coder",
            "local/qwen2.5-coder",
        ):
            with self.subTest(candidate=candidate):
                with mock.patch("pi_review_loop.model.subprocess.run") as run:
                    with self.assertRaises(model.PiUnavailable):
                        model.ensure_model_available(candidate)
                    run.assert_not_called()


class TestModelFloor(unittest.TestCase):
    PRE_62 = ("openai-codex/gpt-6.1-sol", "openai-codex/gpt-6.1-sol:high",
              "openai-codex/gpt-6-sol", "openai-codex/gpt-6-astra",
              "openai-codex/gpt-5.6-sol", "openai/gpt-4o", "gpt-6.1-terra")

    def test_the_pinned_model_meets_the_floor(self):
        self.assertEqual(model.MIN_GPT_VERSION, (6, 2))
        self.assertFalse(model.below_floor(model.DEFAULT_MODEL))
        self.assertEqual(model.gpt_version(model.DEFAULT_MODEL), (6, 2))

    def test_astra_is_refused_before_pi_runs(self):
        for candidate in ("openai-codex/gpt-6.2-astra", "openai-codex/gpt-6.3-astra"):
            with self.subTest(model=candidate):
                with mock.patch("pi_review_loop.model.subprocess.run") as run:
                    with self.assertRaisesRegex(model.PiUnavailable, r"use openai-codex/gpt-6\.2-sol only"):
                        model.ensure_model_available(candidate)
                    run.assert_not_called()

    def test_every_id_below_the_floor_is_refused_before_pi_runs(self):
        for old in self.PRE_62:
            with self.subTest(model=old):
                self.assertTrue(model.below_floor(_strip(old)))
                with mock.patch("pi_review_loop.model.subprocess.run") as run:
                    with self.assertRaisesRegex(model.PiUnavailable,
                                                "older than GPT-6.2"):
                        model.ensure_model_available(old)
                    run.assert_not_called()

    def test_newer_and_unnumbered_ids_are_not_below_the_floor(self):
        for current in ("openai-codex/gpt-6.2-sol", "openai-codex/gpt-6.2-astra",
                        "gpt-7", "openai-codex/gpt-daybreak-blue-latest"):
            self.assertFalse(model.below_floor(current), current)

    def test_a_pi_that_lists_only_older_sol_models_is_unavailable(self):
        completed = mock.Mock(
            stdout="provider model\nopenai-codex gpt-6.1-sol\nopenai-codex gpt-6-sol\n",
            stderr="", returncode=0)
        with mock.patch("pi_review_loop.model.subprocess.run", return_value=completed):
            with self.assertRaisesRegex(model.PiUnavailable, "gpt-6.2-sol"):
                model.ensure_available()
            with self.assertRaisesRegex(model.PiUnavailable, "not available"):
                model.ensure_model_available(model.DEFAULT_MODEL)


def _strip(model_id):
    return model._THINKING_SUFFIX_RE.sub("", model_id)


class TestResolveTableFormat(unittest.TestCase):
    def test_parses_real_table_and_picks_approved_model(self):
        # fallback "pin/x" is wrong on purpose: returning Sol proves it parsed.
        self.assertEqual(model.resolve_model(REAL_TABLE, fallback="pin/x"),
                         "openai-codex/gpt-6.2-sol")

    def test_skips_header_row(self):
        # The only approved model is absent, so an unrelated GPT is ignored.
        self.assertEqual(
            model.resolve_model("provider model context\nx gpt-4 y\n", fallback="pin/x"),
            "pin/x",
        )


if __name__ == "__main__":
    unittest.main()
