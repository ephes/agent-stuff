# codex-common.md: rule history

On 2026-12-18 Codex workers took over delivery to the integration branch. The previous
[local-only rules](codex-common-before-2026-12-18.md) preserve the superseded push ban,
routine clerk handoff and `HANDOFF` report format.

On 2026-12-09 (scout G 1209, bundle 8) `coordination/rules/codex-common.md` was rewritten from a
base list plus seven dated addenda ("Added 2026-10-13" to "Added 2026-12-09"), several of which
overrode older ones, into one current version without dated sections. No rule was dropped; the
table says where each one went. The text before the rewrite follows below the table.

| Before | Now |
|---|---|
| Rules: Workspace, Load cap, Test budget, sandbox limits, unclear points | Setup, Load and tests, Each slice: the same bullets, word for word (the agent-run suite asserts the test-budget sentences) |
| Rules: origin check, read AGENTS.md and README | Setup |
| Rules: For each slice (branch, failing tests, docs and changelog, lint/types/affected tests) | Each slice, one bullet per step |
| Rules: Keep the fixes simple | Each slice, merged with "Added 2026-11-25" (no extra protective layers) |
| Rules: Delivery points to "Added 2026-11-16" | Handoff and closeout (the pointer is gone, the rules are there) |
| Rules: no deploys, releases, host access, work-app writes | Limits |
| Rules: commit messages | Each slice |
| Final message (≤12 lines) | Final message: now also collects the final-message duties that were spread over the addenda (tests and blocked checks, suite before the merge, reviewer and verdict, dependency reason, decisions) |
| Added 2026-10-13: django-cast `develop` | Setup (with reading AGENTS.md for the default branch) |
| Added 2026-10-13: never delete remote branches, never open pull requests | Limits |
| Added 2026-11-07: no reliance on GitHub Actions | Load and tests, last bullet |
| Added 2026-11-07: do not push to GitHub | Limits, merged with the stricter "never push anything" of 2026-11-16 (its reason, CI minutes, kept) |
| Added 2026-11-08: closeout (clone not removed, nothing uncommitted, runner closeout) | Handoff and closeout. "Applies to rounds launched from now on" dropped (every run since is later) |
| Added 2026-11-08: logs in `__L__` | Handoff and closeout. The path of the transcript and final message (`ws-work-planning/coordination/codex/`) was the file flow before the 2026-12-03 cutover; the runner keeps both in its attempt directory now, so the bullet says "the runner keeps" without the stale path |
| Added 2026-11-08: scouts | Handoff and closeout, merged with "read-only scouts are unchanged" of 2026-11-16 |
| Added 2026-11-09/2026-12-09: review gate through the relay | Review gate, word for word, with its precedence over older review rules in the brief in the heading; its final-message bullet moved to Final message |
| Added 2026-11-16: local handoff (never push, one local branch, clerk fetches, closeout, HANDOFF line) | Limits (never push, no merge, no ls-remote), Handoff and closeout, Final message (HANDOFF line) |
| Added 2026-11-25: dependencies and simplicity | Each slice |
| Added 2026-12-09: harness problems | Handoff and closeout, word for word |

## Text before the rewrite (agent-stuff `0fccefa`)


## Rules (all slices)
- Workspace: __W__. Make a fresh SSH clone (git@github.com:ephes/<repo>) there. Never write under ~/projects (read-only for agents). Use the shared tool caches: ~/.cache/uv, ~/.npm and ~/.cargo are writable for you, so do not set UV_CACHE_DIR, npm_config_cache or CARGO_HOME (a per-job cache rebuilds every wheel cold and was a main cause of the Studio load peaks). Only if a write there actually fails with "Operation not permitted", point that one tool into __W__/.cache/<tool> (UV_CACHE_DIR=__W__/.cache/uv, ...) and say so in your report; workspace-gc removes the finished workspace with a uv cache only at .cache/uv.
- Load cap (Studio load up to 897 when all jobs tested at once, 105 on 2026-12-08): run every test run that may take longer than about a minute (full suites, gate chains and gate scripts, any `pytest -n`, focused selections you expect over a minute) and every cold dependency build through `heavy-slot -- <command>` (on PATH; full path `~/projects/agent-stuff/tools/heavy-slot/bin/heavy-slot`), e.g. `heavy-slot -- just test`, `heavy-slot -- sh -c 'just lint && just typecheck && just test'`. It waits for a free slot of this host and for the 1-minute load to drop below the host's threshold; exit 75 means nothing ran within 2 h: report it, do not loop. Load tests and benchmarks: `heavy-slot --exclusive -- <command>`. Short focused tests (under a minute) need no slot. pytest: at most `-n 4`, never `-n auto`. A heavy run that is cut off was wasted CPU: time limits go inside the slot (`heavy-slot -- timeout 3600 <command>`; around it they also count the wait for a slot), and you queue one heavy step at a time.
- Test budget (owner 2026-12-09: too many heavy test runs; run the tests of the code your change affects, not all of them, before the merge too): Affected tests are the test files of the code you touched, of the code that uses what you changed, and the test files you edited; they stay affected tests where they add up to a whole directory or most of a suite. While you implement, between review rounds and before the merge, run the static checks (lint, types) and the affected tests and nothing beyond them. A whole suite, a whole test directory or a gate chain that contains one runs only when your brief names that run, or once before the merge when the effect of your change cannot be narrowed (shared test fixtures or conftest, the configuration of the test runner or the build, dependency versions): then the suite that depends on what you changed. The gate before the merge: the static checks, the affected tests of the whole change and, where the effect cannot be narrowed, that suite must have run green on the tree that gets pushed. A brief names a whole-suite run only by telling you to run it and naming the suite, the test directory or the command; "the gates", "the full gates" or "the repo's local gates" mean this gate. The clerk who integrates your work sees to that gate. Never test the same tree twice. Your final message says which tests you ran, which checks the sandbox blocked and, when the effect of your change cannot be narrowed, which suite has to run before the merge. Simulator, GUI and browser suites (`xcodebuild test`, Qt or Playwright end-to-end runs) fill a host on their own: one per host at a time. Start the whole heavy step that contains one (the suite, or the gate chain it belongs to) through a lane of one and then a normal slot: `heavy-slot --dir ~/.cache/heavy-slot/gui --slots 1 --max-load 0 -- heavy-slot -- <command>`. Only from outside any slot: inside a command that already holds a slot the same line waits for a second slot while it keeps the first.
- Confirm `git remote get-url origin` is under github.com/ephes/. If it isn't, stop.
- Read AGENTS.md and README for the default branch, conventions and test commands.
- For each slice:
  - branch from the default branch, or from the previous slice if they touch the same files;
  - implement with tests that fail without the fix;
  - update docs and the changelog under "Unreleased" when the repo has one; no version bumps;
  - run lint, types and the affected tests ("Test budget" above).
- Keep the fixes simple: public APIs and allowlists, no home-made frameworks.
- Delivery: see "Added 2026-11-16" at the end (local handoff; it overrides every older push, park, merge or CI rule in this file).
- No deploys, no releases or tags, no host access (ssh/ansible), no work-app writes.
- Commit messages must not mention AI or tools.
- Your sandbox blocks PostgreSQL (shmget), Chromium/Playwright and simulators, and blocked browser starts end as crashes on the host (2026-12-09: one whole-suite run started a browser 165 times, left 50 crash reports and covered the owner's screen with crash dialogs). Do not start browser, end-to-end, simulator or database-server tests: leave them out of every run with the repo's marker or path (for example `pytest -m "not e2e"`, `--ignore tests/e2e`). When a run starts one anyway, stop it and leave that test out; do not let test after test try. The lane for simulator and browser suites in "Test budget" above is for runs outside the sandbox. Say exactly which checks stayed open (with the command); the merge clerk runs the affected ones outside the sandbox. Where your brief names a suite, the part of it you left out is an open check as well: name it with its command for the coordinator, who decides who runs it outside the sandbox.
- Unclear points inside the brief's goal (design, scope, which of two readings): decide on the evidence (code, docs, tests, history) and give your reasoning in the final message (owner 2026-12-09: "nie gefragt, nie geparkt"). Skip a slice only when something outside your control blocks it (an access or tool the sandbox lacks, a real C-class owner decision); name the blocker and continue with the next independent one.

## Final message (≤12 lines)
Per slice: the slug, COMMITTED <sha> on your local branch or SKIPPED with the reason, the test results (and blocked checks). Last line: the HANDOFF line (see the end).

## Added 2026-10-13
- django-cast: the integration branch is `develop`, not `main` (GitHub shows `main` as default, but it is only the release branch). Branch from `develop`.
- Never delete remote branches.
- Never open pull requests.

## Added 2026-11-07 (owner: no paid GitHub Actions)
- Do not rely on GitHub Actions: the local checks are the gate (yours as "Test budget" says, the clerk's gate after you); report what you ran. Do not wait for or re-run Actions, do not add new workflows, do not add matrix entries, schedules or macOS/Windows jobs.
- Do not push to GitHub (each branch push starts CI runs that cost the owner's minutes); see the local handoff at the end.

## Added 2026-11-08 (owner: closeout, logs; applies to rounds launched from now on; revised 2026-11-09)
- Closeout: you do not remove the clone, and nothing may be left uncommitted: no uncommitted or untracked files. After you exit, the runner appends `## Runner closeout` with `CLEANED <path>` (nothing unique, removed) or `LEFT <path>: <reason>` (your unpushed branch; removed after the merge) to your final message file. Never delete a clone yourself (no `rm -rf`, no `workspace-gc` call).
- Logs: do not scatter check/test/review logs, `*.out` and scratch files in the root of `__W__`. Put them in `__L__/` (writable for you). The runner writes your transcript (`.log`) and your final message (`.out`) to `~/workspaces/ws-work-planning/coordination/codex/`. Your final message must carry everything the coordinator needs.
- Scouts (read-only briefs that only write a report): write the report to `__W__/<report-name>.md` as the brief says. Do not delete your clones; the runner removes them after you exit. Never remove the report.

## Added 2026-11-09 evening, revised 2026-12-09 (review gate through the runner's review relay; overrides every older review rule in this file and the brief)
- Never run `claude`, `claude-review-loop`, `codex-review-loop` or `pi-review-loop` yourself. The sandbox refuses the reviewer's own sandbox (`sandbox_apply: Operation not permitted`), and a `claude` call from the sandbox revokes the owner's Claude login (seen 4 times on 2026-11-08/09).
- Review every code slice yourself through the runner, which reviews outside your sandbox: commit first (it reviews committed work only), then `~/projects/agent-stuff/tools/agent-run/bin/agent-run review --repo <clone> --base <the commit your branch started from> --slice-id <slug>`. It waits for the verdict, prints it and exits like claude-review-loop (0 clean, 1 findings, 2 failure or refused, 3 reviewer busy, 4 not converging). Reviewer: claude-review-loop (Claude Opus 5.5, high: the other family); model and effort are the runner's.
- Round 1 reviews the whole slice (`--base` only). Fix, commit, and re-review the repair with `--baseline-ref <baseline_commit of the previous round>` (printed in the last output line). Rounds: common.md "Review rounds" (until clean, never park, never ask). Hand off only after a clean last round.
- Only if the Claude reviewer cannot run (exit 2 with `PROVIDER_ERROR`, e.g. its quota is used up), add `--reviewer codex` (GPT-6.2 Sol, high) and name it in your final message as the documented same-family exception.
- Exit 2 with "this run has no review relay" means an older runner: say so in your final message; the clerk then reviews.
- Final message: per slice the reviewer, the last round's verdict and head. The runner appends `## Runner review relay` with every round itself; do not write that heading. The clerk still runs its own review gate.

## Added 2026-11-16 (owner: local handoff, no branches on GitHub; overrides every older push, park, merge and CI rule above)
- Never push anything: no feature branch, no default branch, no tags. Do not run `git ls-remote` for your branch, and do not merge.
- Commit all work on one local branch in your clone under __W__ (the brief names it; otherwise `codex-q/<brief name>`), and leave the clone as it is. A Claude merge clerk outside the sandbox fetches the branch from your clone (`git fetch <clone> <branch>`), reviews, runs the gate (the checks you could not run included), merges locally and pushes only the integration branch.
- Closeout: everything committed on that branch, no uncommitted or untracked files (logs and scratch go to __L__). Never delete the clone; it is removed after the merge. The last line of your final message is `HANDOFF <absolute clone path> <branch> <head sha>` (one line per repo if you used several). With nothing to hand off (every slice skipped), write `HANDOFF none` and say why.
- Read-only scouts are unchanged: they write their report and create no branch.

## Added 2026-11-25 (owner: weigh dependencies against supply-chain risk; revised same day)
- A new dependency (Python/npm/Rust package, container image, external service) must earn its place: weigh what it brings against its supply-chain cost (maintainer base, popularity, transitive deps, how much code it saves, how risky writing it ourselves would be). Add one only for clear functional value; prefer the stdlib/framework already in use and widely used, well-maintained packages. State the one-line reason in the commit message and your final message. Upgrading existing dependencies is fine.
- Keep it simple: no extra protective layers (rate limits, lockouts, extra headers) where long random passwords and the existing setup already suffice.

## Added 2026-12-09 (harness problems in the final report)
- Harness problems: when the harness itself gets in your way (the runner, a review harness or relay, heavy-slot, the sandbox, a tool that fails or misbehaves), record each one when it happens with `agent-run problem "<one line: what failed, where, what you did instead>"` (on your PATH; at most 500 characters, no secret values: a line that looks like one is refused). The runner adds them to your final report under its own heading. Do not write that heading (`## Runner: harness problems`) yourself.
