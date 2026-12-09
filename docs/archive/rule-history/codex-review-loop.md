# codex-review-loop: why some rules exist

Moved out of the skill on 2026-12-09 (skill diet); the rules themselves stay in
`claude/skills/codex-review-loop/SKILL.md` and `reference.md`.

- **Gatekeeper preflight.** On 2026-11-13, after the Homebrew cask installed
  Codex 0.168.0 (the cask quarantines; the npm package does not), two reviews
  on a headless Mac stalled for their full ten minutes: the quarantined binary
  waited for a Gatekeeper dialog on the logged-in screen, printed nothing and
  wrote no session record. Hence the quarantine check and the startup timeout.
- **Untrusted-project declaration.** Without it Codex 0.160 persisted
  `trust_level = "trusted"` for every writable working directory into
  `$CODEX_HOME/config.toml`, so each review left a stale
  `[projects."<run-dir>/workspace/repo"]` entry behind.
- **Session record over event stream.** During the boundary investigation a
  subagent spawn appeared in the session record but not on stdout.
- **Native binary, not the npm launcher.** The npm launcher installs its own
  SIGTERM handler, so after its child was killed it re-raised the signal into
  that handler and exited 0: a killed reviewer read as a clean exit.
- **Prompt on stdin.** Passed as an argument, the prompt has silently hung
  Codex.
- **Linux `/tmp`.** Codex 0.162.1 drops a `read` entry beneath a denied path,
  which would have hidden the review root and object store of a run directory
  under `/tmp`.
- **PyPowSyBl.** Checked with pypowsybl 1.16.1 and GraalVM 21.0.12: neither
  `TMPDIR` nor a scratch `~/.itools/config.yml` nor any variable moves its
  scratch directories; carving the run directory out name by name overflowed
  the macOS sandbox compiler ("too many levels of backtracking").
- **Daybreak Red.** On 2026-10-22 this account's catalogue did not list
  `gpt-daybreak-red-latest` and the provider refused it for a ChatGPT login.
  `gpt-6.2-sol` under a Daybreak program is answered by the provider with a
  403, hence the up-front refusal.
- **Quota guard.** With paid credits on the account, Codex does not refuse at
  a used-up window; reviews silently spent credits.
