# Pi Skills

Skills for the Pi coding agent.

## Skills

| Skill | Purpose |
|-------|---------|
| `commit-ready` | Assess commit readiness within the test budget without creating a commit |
| `commit-workflow` | Inspect, validate within the test budget, and commit changes with docs sync |
| `review-handoff` | Generate a code review prompt for a second agent (includes `scripts/gather-changes.sh`) |
| `work-ledger` (shared) | Read and update the work app via its CLI/API, including [coordination inboxes](../docs/coordination-inbox.md), loaded from `../codex/skills/work-ledger` |
| `multi-agent-coordination` (shared) | Coordinator playbook for running many workers, loaded from `../codex/skills/multi-agent-coordination` |
| `work-session` (shared) | Per-session routine for the work app (item under a fixed key, executing session, handover note and targeted delivery, close, "done myself"), loaded from `../codex/skills/work-session` |

## Install note

Skills with helper scripts (like `review-handoff/scripts/`) must be symlinked
as whole directories, not file-by-file. The chezmoi symlink templates already
handle this correctly.

## What stays private in chezmoi

- `AGENTS.md` — local operating guidance
- `keybindings.json` — personal keybinding preferences
