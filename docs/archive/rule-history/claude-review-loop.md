# claude-review-loop: why some rules exist

Moved out of the skill on 2026-12-09 (skill diet); the rules themselves stay in
`codex/skills/claude-review-loop/SKILL.md` and `reference.md`.

- **One directory per sandbox path rule.** macOS compiles all path filters of
  one operation into a single data object of at most 65535 bytes; a rule list
  that grew with the entries of the temporary directories once stopped every
  Bash command (`sandbox-exec: data object length 80687 exceeds maximum
  (65535)`).
- **Writes inside `.git` of the copy can fail.** Observed: `git init` copying
  hook templates into `.git/hooks` was refused by Claude's sandbox.
- **Rename an innocent local instead of loosening a redaction pattern.** Locals
  named `token` in issuance code were redacted as credentials, leaving holes in
  unchanged code.
- **State unchanged invariants in the context of a delta round.** A reviewer
  shown only an incremental diff inferred a host-guard bypass that the
  unchanged code directly above it prevents.
- **`--baseline-ref` for every round after the first.** Without it every round
  re-sent the whole slice with the repairs on top, and the reviewer kept
  rediscovering unrelated concerns in code it already passed; that is how a
  large diff turned into an endless loop.
- **Slice ledger.** Convergence is a question about all rounds together (is
  the required-finding count falling, did a finding survive two repairs); a
  fresh or compacted session no longer holds earlier rounds and ran one more.
- **Keep the 300 s stall timeout.** Claude can emit an initial event and then
  stay silent for several minutes before returning a valid review; shorter
  overrides produced false `STALLED` results.
- **Effort per generation.** `xhigh` was needed only by the Opus 4.x
  generation; a newer generation reasons better per token, so asking for a
  stronger model must not silently raise effort too.
- **Account selection.** A `CLAUDE_CONFIG_DIR` without a valid login ended as
  `PROVIDER_ERROR` "Not logged in" (observed), not as a review on another
  account. The owner's second account `~/.claude-katharina` was the example
  until it went out of service on 2026-12-03.
