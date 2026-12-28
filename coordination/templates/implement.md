You are implementation run __N__. Implement the __SCOUT__ bundles for the repo **__R__** (github.com/ephes/__R__): __BL__

## Source
The report of __SCOUT__ (`work run show __SCOUT__`, else __STEM__.md in ~/workspaces/ws-__SCOUT__ or ~/workspaces/ws-cx-__SCOUT__, else reviews/__STEM__.md in ops-meta or ~/workspaces/ws-work-planning) — read the full slice scopes for these bundles (problem with file:line evidence, fix, test idea, risk), the entry for __R__ in "Pinned sources and future local gates" (the repo's check commands; step 3 says which of them you run) and the sequencing paragraph after the Bundles or rank table. Run the bundles in the listed order.

## Steps
1. Fresh clone from the integration branch (read AGENTS.md; django-cast and django-indieweb integrate on develop). Freshness: skip any slice already fixed or no longer applicable; say why.
2. Implement each slice with its regression test (must fail before the fix), docs and CHANGELOG "Unreleased", no version bump.
3. Run lint, types and the affected tests, and nothing beyond them (agent-stuff coordination/rules/common.md, "Test budget": the test files of the code you touched, of the code that uses what you changed, and the test files you edited). Report what ran and which checks are blocked, with exact commands.
4. Codex implementer: review the committed slices through the runner's review relay, only until returns diminish (`agent-run review --reviewer claude`, codex-common.md). For direct delivery, own the pre-merge gate and follow the runner's closing for fetch, rebase, guarded push and remote verification. Deploy only as authorized by the brief. If an attempted push fails, use the fallback in the closing. A Claude implementer hands off the local commits for the clerk to review and deliver.
Skip only a slice that needs a real C-class owner decision (security, money, people; agent-stuff multi-agent-coordination "Decision classes") and list it as a question. Decide internal design and scope questions yourself and give the reason in your report (owner 2026-12-09: "nie gefragt, nie geparkt"). Never use real personal, legal or financial data (fallakte, moneymoney: synthetic only).

## Final message
Short German report per bundle/slice: verified integration SHA, local SHA if handed off or blocked, or reason for skipping. Include checks run or blocked (exact commands), review, deploy result and owner questions.
