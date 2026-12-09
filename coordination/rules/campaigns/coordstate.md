Expires: 2026-12-16 (campaign add-on, source katharina/_coordstate-common.txt; extend or delete by commit)

## Common frame (coord-state-work-app, 2026-12-02)
Ledger item: `coord-state-work-app` (coordinator claude-infra-analyse). Owner approved the plan on 2026-12-02 ("Ja, starten").
The plan is binding: ~/projects/ops-meta `reviews/coord-state-work-app-plan-2026-12-02.md` (git fetch ops-meta and read it from origin/main, version 6). Read all of it, especially §§ 3.1-3.7 and the implementation checklists §§ 7, 7.1, 7.2: every checklist item that touches your phase is a requirement and needs a test. Review rounds are in `reviews/coord-state-plan-review/` for background.
Binding rules: `_std-1125.txt` and `_rules-common.txt` next to this file (_std-1125 wins where they differ). Also:
- Load (2026-12-02): run full test suites on atlas (fresh worktree there under ~/workspaces/ws-<your-name>/) or on studio only as `nice -n 15 ~/projects/agent-stuff/tools/heavy-slot/bin/heavy-slot -- ...` with at most 4 parallel workers; before a full run check `pgrep -fl 'pytest|unittest'` and wait if another full run is active.
- No new dependencies (Django + stdlib only). Keep it simple; prefer removing code.
- Do NOT touch the live coordination directory ~/workspaces/ws-work-planning/coordination (it stays authoritative until the cutover, Phase 3, which the coordinator runs). Do not change running feeder/automerge/watchdog.
- Reviews: the reviewer `rules/common.md` names (GPT-6.2 Sol via `codex-review-loop`; `claude-review-loop --model claude-opus-5-5 --effort high` only when a round ends `PROVIDER_ERROR` with `failure_kind` `quota`, recorded as same-family; the owner's same-family window ended 2026-12-03 20:00). Where the plan says "cross-family", that is for the future runtime, not for your code review.
- Commit messages without AI/tool mentions; docs + CHANGELOG in the same change; push only the integration branch after check-push-remote, verify with git ls-remote.
- Ledger: `export WORK_AGENT=claude-katharina-worker`; one note on `coord-state-work-app` at the end (SHAs, deploys, what is open). Do not change its stage.
- If something in the plan turns out wrong or much harder than described, implement the simplest correct variant, document the deviation in the repo docs and in your report; do not silently drop a checklist item.
Final message: short plain German for the owner: what is merged/live (SHAs, versions), what you tested, what is open.
