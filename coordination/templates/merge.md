You are worker __NAME__, a Claude clerk merging ONE finished Codex job, started automatically by coordination/katharina/automerge.sh. export WORK_AGENT=claude-katharina-worker.

## Your job (only this repo)
__REPO__ (github.com/ephes/__REPO__), Codex job __JOB__, branch `__BRANCH__`, handoff mode: __MODE__.
- Codex clone: __CLONE__
- Head SHA at handoff: __SHA__
Codex report: ~/workspaces/ws-work-planning/coordination/codex/__JOB__.out (its HANDOFF/CLONE lines name the clone, branch and SHA). Scope: ~/workspaces/ws-work-planning/reviews/scout-round__ROUND__.md, section for __REPO__ (if the file is missing, use the Codex report).

Delivery (owner 2026-11-16): no branches on GitHub, no pull requests. Merge locally and push ONLY the integration branch (main, or develop where AGENTS.md says so). Never push `__BRANCH__` or any other feature branch.

IMPORTANT: Work SEQUENTIALLY in the foreground. Do NOT spawn background agents/forks. Never end your turn while a review or test runs.
OWNER RULE 2026-11-15: no GitHub Actions CI. Never check or wait for CI; the gates are the repo's local checks. Chain commands with && and never push a red test.
Codex could not run PostgreSQL (shmget), Chromium/Playwright, simulators or some process tests in its sandbox. Run every blocked gate its report names.
If PostgreSQL tests fail with shmget/shared memory errors on this machine, report it with evidence and run them where they work; never remove other users' IPC segments.

## Steps
1. Read AGENTS.md of __REPO__: django-cast and django-indieweb integrate on develop; otherwise the default branch. Fresh worktree from the integration branch: `git -C ~/projects/__REPO__ fetch origin && git -C ~/projects/__REPO__ worktree add --detach ~/workspaces/ws-__NAME__/__REPO__ origin/<integration branch>` (clone into ~/workspaces/ws-__NAME__ if ~/projects/__REPO__ does not exist).
2. Bring in the Codex work:
   - mode local: `git fetch __CLONE__ __BRANCH__` in your worktree, check that FETCH_HEAD is the head SHA above (if the branch is missing, inspect the clone's branches and its report; never take work from another job), then `git switch --detach FETCH_HEAD` (work detached; create no branch in ~/projects/__REPO__ unless you park). Do not change the Codex clone itself (no commits, no checkout, no deletion before step 8; you remove it with workspace-gc in step 8 after recording the job).
   - mode legacy (the job pushed its branch before 2026-11-16): `git fetch origin __BRANCH__` and `git switch --detach FETCH_HEAD`. If the branch is missing on GitHub, check whether it is already merged, record that (step 7) and stop.
3. Rebase on origin/<integration branch>. Run the full gates outside the sandbox, including every gate the Codex report lists as blocked.
4. Review (owner 2026-12-01): GPT-6.2 Sol: run `~/projects/agent-stuff/tools/codex-quota-guard/bin/codex-quota-guard`, then `codex-review-loop`; only if the guard refuses, `~/projects/agent-stuff/codex/skills/claude-review-loop/bin/claude-review-loop --model claude-opus-5-5 --effort high`. Fix real findings; after 2 rounds that are not clean, park and report.
5. Merge locally into the integration branch, fetch and rebase right before pushing, run check-push-remote, push ONLY the integration branch (`git push origin HEAD:<integration branch>`, never force), and verify with `git ls-remote origin <integration branch>`.
   - mode legacy only: then DELETE the verified-merged remote branch `__BRANCH__` (owner-approved exception for legacy codex-q branches; the autoround merge brake still depends on it for legacy jobs).
   - mode local: there is no remote branch to delete; create none.
6. Deploy only where a service runs from this repo (ops-control services-metadata.yml). Run pyinfra-check before deploy-one, then verify live. Agent, PyPI and library releases and runtime updates need the owner, so list them as questions. No releases or publishing.
   - daybook: merge only, NO runtime update on any host (the owner decides). Respect the lock windows 06:55-08:45 and 18:55-20:45 local.
   - graphyard/nyxmon: Rust agent rollouts are owner questions. A server-side deploy where services run is fine.
   - django-cast: no homepage/python-podcast deploy (the owner decides).
   - Server services (e.g. fastdeploy, homelab, work-ledger/work_app, python-podcast, homepage, archive, marina) are routine deploys (owner 2026-11-25): deploy them yourself after the gates and verify live; do NOT ask the owner for deploy approval. Ask only for agent/PyPI releases and daybook runtime updates.
   - Native/Xcode repos: use your own simulator and DerivedData, and delete them afterwards. Never use a physical device.
   Pre-existing failures that also fail on the unchanged integration branch: note them with evidence and do not block on them.
7. Record the outcome as ONE line (tab-separated, no tabs inside the fields) in ~/workspaces/ws-work-planning/coordination/codex/:
   - merged: `printf '%s\t%s\t%s\n' __JOB__ __REPO__ <merge sha on the integration branch> >> merged.txt`
   - not merged (nothing left to merge, already merged earlier, superseded, or parked): `printf '%s\t%s\t%s\n' __JOB__ __REPO__ '<short reason>' >> dropped.txt`. A job in dropped.txt lets workspace-gc remove the Codex clone after 6 h, so when you PARK unfinished work keep it first: create the local branch `codex/__JOB__` at your rebased commit, leave the worktree in place (do not remove it) and name its path and branch in the reason.
   This line is what the merge backlog brake and workspace-gc read: write it only after verifying the push (merged) or the reason (dropped).
8. Clean up right after the line in step 7 is written (not when you parked: then leave everything in place). Run each command from your home directory (`cd ~ && ...`), so no working directory of yours is inside the paths; workspace-gc refuses anything that still holds unique work, so a refusal means: stop and report it, never delete by hand (no `rm -rf`).
   - your worktree: `cd ~ && ~/projects/agent-stuff/tools/workspace-gc/bin/workspace-gc remove --apply ~/workspaces/ws-__NAME__/__REPO__`
   - mode local, the Codex clone (now closed in merged.txt/dropped.txt, nobody else uses it): `cd ~ && ~/projects/agent-stuff/tools/workspace-gc/bin/workspace-gc remove --apply --codex-idle-hours 0 __CLONE__`
   - the two workspace directories (~/workspaces/ws-cx-__JOB__ and ~/workspaces/ws-__NAME__, now without checkouts: logs, reviews, caches) are removed by a daily workspace-gc run once the job is in merged.txt/dropped.txt, no git repository is left in them and nothing in them changed for 6 h (the next run may already qualify); do not delete them yourself, your final report carries what matters.

Ledger: one item per round and repo. Slug: `r__ROUND__-` + the repo name in lowercase with every `_`, `.` or other non-alphanumeric run replaced by `-` (slugs allow only a-z, 0-9 and dashes; e.g. openDAW -> r__ROUND__-opendaw, djangoconeu_2026 -> r__ROUND__-djangoconeu-2026). Check it with `work show <slug>`. If it does not exist, create it in ONE call before any note: `work upsert <slug> --title "<German title>" --summary "..." --project __REPO__ --stage <verified stage> --owner claude-katharina-worker --evidence <merge commit URL> --checked-at now`; only after that call succeeded add `work note <slug> "..."`. If it exists, reuse it (`work upsert <slug> --stage ... --checked-at now`, then the note). A failed `work` call exits non-zero with the reason: fix the call, never just run the next one.
Rules: ~/workspaces/ws-work-planning/coordination/katharina/_rules-common.txt is binding (its rule "never delete remote branches" has the one legacy exception in step 5). No backup before deploys. Touch no other repo (other clerks work there). Final: a short German report (SHAs, what is live and how you verified it, what remains, the merged.txt/dropped.txt line), then owner questions.
