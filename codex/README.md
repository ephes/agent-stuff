# Codex Skills

Skills for the Codex coding agent.

## Skills

| Skill | Purpose |
|-------|---------|
| `commit-workflow` | Inspect, validate within the test budget, and commit changes with docs sync |
| `cross-agent-review-cycle` | Canonical independent review loop (fix and re-review only until returns diminish; no park, no owner question about rounds), shared by Codex and Claude; Claude reviews use `claude-review-loop` |
| `goal-handoff` | Generate a compact goal condition for another agent session |
| `implement-handoff` | Generate an implementation prompt for a second agent |
| `claude-review-loop` | Run the supervised, fail-closed Claude review gate with a configurable model (Opus 5.6 at high effort by default); the default reviewer for every implementer |
| `review-handoff` | Generate a code review prompt for a second agent |
| `work-ledger` | Read and update the work app via its CLI/API, including [coordination inboxes](../docs/coordination-inbox.md); one agent-neutral copy shared with Claude and Pi |
| `multi-agent-coordination` | Coordinator playbook for running many workers; one agent-neutral copy shared with Claude and Pi |
| `work-session` | Per-session routine for the work app (search, fixed key, create or return, executing session, handover note and targeted delivery, close with evidence, "done myself"); one agent-neutral copy shared with Claude and Pi |
| `coordinator-start` | `coordinator-start <topic>`: (re)start a topic coordinator or the Stamm (key `stamm`) in Claude Desktop or Happy (register, version fence, `coord-<topic>` heartbeat, inbox checks and receipts, handover with the owner's confirmation; topic coordinators and the Stamm nominate, [Journal] shows the daily selection); lives here with the shared coordination skills, installed for Claude (also inside Happy) and Codex |
| `parity-improve` | pipy only: turn captured parity-loop lessons into gated edits |
| `pipy-parity-loop` | pipy only: drive one pi-mono parity gap end to end |
| `workspace-wrap-up` | Wrap up a multi-repo workspace: validate, commit per repo, sync/promote, report pushed refs |
| `tmux-transient-ui-verify` | Compare transient terminal UI states from sampled tmux frames (Claude has its own copy) |

`opus-review-loop` remains in the repository as an uninstalled compatibility
shim for older CLI callers. New skill references must use `claude-review-loop`.

Reviewers reserve Critical and Warning for concrete failures in intended use.
Run affected checks before round 1. See the shared review skill for when
another round is due.

## What stays private in chezmoi

- `AGENTS.md` — local operating guidance for the chezmoi workflow
- `local-dev-orchestration` — depends on local project paths and workstation-specific commands
