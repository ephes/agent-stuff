# Claude Code Skills and Commands

Skills and command prompts for Claude Code.

## Skills

| Skill | Purpose |
|-------|---------|
| `cross-agent-review-cycle` (shared policy) | Canonical independent review loop (fix and re-review only until returns diminish; no park, no owner question about rounds), loaded from `../codex/skills/cross-agent-review-cycle`; owns continuation, containment, and commit-gate rules |
| `journal` | The owner's daily session [Journal] (`coordinator-start journal`): read-only `day_review.py --date YYYY-MM-DD` for Work App and Git activity, chronological additions and single-line corrections in Obsidian through `journal_note.py` (waits while the note is being edited), tasks as life items and corrections as inbox entries for the responsible topic, the daily 0-5 points and `work daily record`; tests: `cd claude/skills/journal && python3 -m unittest discover -s tests` |
| `goal-handoff` | Generate a compact goal condition for another agent session |
| `handoff-impl` | Generate an implementation prompt for a second agent |
| `handoff-review` | Generate a code review prompt for a second agent |
| `pi-review-loop` | Fail-closed Pi review gate using only `openai-codex/gpt-6.2-sol` at medium thinking; no provider or local-model fallback. Pi works in an unsandboxed throwaway copy of the repository. Builds its bundle and slice ledger with the shared modules from `claude-review-loop` |
| `codex-review-loop` | Fallback reviewer when Claude is unavailable. Fail-closed Codex review gate using only `gpt-6.3-astra` at high reasoning (medium on request); no model, provider or reviewer fallback. An explicitly requested security review may run Daybreak Blue with `--cyber-access-program daybreak_blue` (`gpt-6-sol` with `-c daybreak=true`, the floor's only Daybreak exception), proven the same way. The reviewer works in a sandboxed throwaway copy of the repository at the reviewed state, and the model is proven from Codex's session record. Uses the shared bundle, slot pool and slice ledger from `claude-review-loop` |
| `work-ledger` (shared) | Read and update the work app via its CLI/API, including [coordination inboxes](../docs/coordination-inbox.md), loaded from `../codex/skills/work-ledger` |
| `multi-agent-coordination` (shared) | Coordinator playbook for running many workers, loaded from `../codex/skills/multi-agent-coordination` |
| `work-session` (shared) | Per-session routine for the work app (item under a fixed key, executing session, handover note and targeted delivery, close, "done myself"), loaded from `../codex/skills/work-session`; Happy sessions run Claude Code and load the same skills |
| `coordinator-start` (shared) | `coordinator-start <topic>` for Claude Desktop and Happy: mandate and state from the register of coordinations, `coord-<topic>` heartbeat, inbox checks and receipts, handover only with the owner's confirmation, one recurring check (Claude Desktop: `tools/coord-check`), coordinations nominate for [Journal]'s daily selection; loaded from `../codex/skills/coordinator-start` |
| `claude-review-loop` (shared) | Default reviewer for every implementer (Opus 5.6 at high): supervised Claude gate loaded from `../codex/skills/claude-review-loop` |
| `tmux-transient-ui-verify` | Compare transient terminal UI states from sampled tmux frames (Codex has its own copy) |

Codex and Pi check the slice ledger from round 3. The review skills document
which reasons qualify and how to record finding verdicts.

## Commands

| Command | Purpose |
|---------|---------|
| `cmsg.md` | Commit with a clean message, no self-references |

## Shared review dependency

Claude has no own copy of `cross-agent-review-cycle`; `~/.claude/skills`
symlinks the single agent-neutral copy under `codex/skills/`. That skill in turn
resolves Claude reviews through
`~/projects/agent-stuff/codex/skills/claude-review-loop`. A Claude-only
deployment must install both sibling directories at the same paths; copying only
`claude/skills` is not sufficient for Claude-family review gates.

`pi-review-loop` depends on the same sibling directory: its bundle and ledger
are the shared modules from `claude-review-loop`, imported by relative path, so
the two gates cannot drift apart on redaction, scoping, or round history. It
fails loudly at import rather than falling back to an unredacted bundle.
`codex-review-loop` imports the same modules - bundle, redaction, slot pool and
ledger - the same way.

```text
repository root
  ~/.claude/skills/cross-agent-review-cycle
    -> codex/skills/cross-agent-review-cycle
      -> codex/skills/claude-review-loop
  claude/skills/pi-review-loop
    -> codex/skills/claude-review-loop  (bundle, ledger)
  claude/skills/codex-review-loop
    -> codex/skills/claude-review-loop  (bundle, redaction, lock, ledger)
```

## What stays private in chezmoi

- `settings.json` — personal Claude Code configuration
- `CLAUDE.md` — local operating guidance
