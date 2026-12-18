You are Codex worker __N__. Implement scout round __NR__ bundles for the repo **__R__** (github.com/ephes/__R__): __BL__

This template is for rollback to the old file pipeline, whose parser still requires `HANDOFF`. Current `agent-run` rounds use `templates/implement.md` and the runner's closing.

## Source
~/workspaces/ws-work-planning/reviews/scout-round__NR__.md — read the full slice scopes for these bundles (problem with file:line evidence, fix, test idea, risk) and the section "Pinned sources and future local gates" (the entry for __R__ lists the repo's check commands; step 3 says which of them you run) and the sequencing paragraph after the Bundles table. Run the bundles in the listed order.

## Steps
1. Fresh clone from the default branch (read AGENTS.md; the integration branch may differ). Freshness: skip any slice already fixed or no longer applicable; say why.
2. Implement each slice with its regression test (must fail before the fix), docs and CHANGELOG "Unreleased", no version bump.
3. Run lint, types and the affected tests, and nothing beyond them (agent-stuff coordination/rules/common.md, "Test budget": the test files of the code you touched, of the code that uses what you changed, and the test files you edited). The gate before the merge is the clerk's. Report any check the sandbox blocks with the exact command.
4. Hand off locally: commit all bundles on ONE local branch `codex-q/r__NR__-__R__` in your clone and leave it there. Do NOT push it (or anything else), do not run `git ls-remote` for it, do not merge. A Claude clerk fetches the branch from your clone, reviews, runs the gate (the checks you could not run included), merges and pushes the integration branch.
Skip only a slice that needs a real C-class owner decision (security, money, people; agent-stuff multi-agent-coordination "Decision classes") and list it as a question. Decide internal design and scope questions yourself and give the reason in your report (owner 2026-12-09: "nie gefragt, nie geparkt"). Never use real personal, legal or financial data (fallakte, moneymoney: synthetic only).

## Final message
Short German report per bundle/slice: committed (SHA) or skipped (why), checks run/blocked (exact commands), owner questions. Last line: `HANDOFF <absolute clone path> codex-q/r__NR__-__R__ <head sha>`.
