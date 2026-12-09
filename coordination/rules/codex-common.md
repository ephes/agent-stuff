
## Rules (all slices)
- Workspace: __W__. Make a fresh SSH clone (git@github.com:ephes/<repo>) there. NEVER write under ~/projects. Use the shared tool caches: ~/.cache/uv, ~/.npm and ~/.cargo are writable for you, so do NOT set UV_CACHE_DIR, npm_config_cache or CARGO_HOME (a per-job cache rebuilds every wheel cold and was a main cause of the Studio load peaks). Only if a write there actually fails with "Operation not permitted", point that one tool into __W__/.cache/<tool> (UV_CACHE_DIR=__W__/.cache/uv, ...) and say so in your report; workspace-gc removes the finished workspace with a uv cache only at .cache/uv.
- Load cap (Studio load up to 897 when all jobs tested at once, 105 on 2026-12-08): run every test run that may take longer than about a minute (full suites, gate chains and gate scripts, any `pytest -n`, focused selections you expect over a minute) and every cold dependency build through `heavy-slot -- <command>` (on PATH; full path `~/projects/agent-stuff/tools/heavy-slot/bin/heavy-slot`), e.g. `heavy-slot -- just test`, `heavy-slot -- sh -c 'just lint && just typecheck && just test'`. It waits for a free slot of this host and for the 1-minute load to drop below the host's threshold; exit 75 means nothing ran within 2 h: report it, do not loop. Load tests and benchmarks: `heavy-slot --exclusive -- <command>`. Short focused tests (under a minute) need no slot. pytest: at most `-n 4`, never `-n auto`.
- Confirm `git remote get-url origin` is under github.com/ephes/. If it isn't, stop.
- Read AGENTS.md and README for the default branch, conventions and test commands.
- For each slice:
  - branch from the default branch, or from the previous slice if they touch the same files;
  - implement with tests that fail without the fix;
  - update docs and the changelog under "Unreleased" when the repo has one; no version bumps;
  - run the CI-equivalent checks (lint, types, tests).
- Keep the fixes simple: public APIs and allowlists, no home-made frameworks.
- Delivery: see "Added 2026-11-16" at the end (local handoff; it overrides every older push, park, merge or CI rule in this file).
- No deploys, no releases or tags, no host access (ssh/ansible), no work-app writes.
- Commit messages must not mention AI or tools.
- If a browser or DB test can't run in the sandbox: say exactly which check could not run (with the command); the merge clerk runs it outside the sandbox.
- Unclear points inside the brief's goal (design, scope, which of two readings): decide on the evidence (code, docs, tests, history) and give your reasoning in the final message (owner 2026-12-09: "nie gefragt, nie geparkt"). Skip a slice only when something outside your control blocks it (an access or tool the sandbox lacks, a real C-class owner decision); name the blocker and continue with the next independent one.

## Final message (≤12 lines)
Per slice: the slug, COMMITTED <sha> on your local branch or SKIPPED with the reason, the test results (and blocked gates). Last line: the HANDOFF line (see the end).

## Added 2026-10-13
- django-cast: the integration branch is `develop`, not `main` (GitHub shows `main` as default, but it is only the release branch). Branch from `develop`.
- Never delete remote branches.
- Never open pull requests.

## Added 2026-11-07 (owner: no paid GitHub Actions)
- Do NOT rely on GitHub Actions: run the CI-equivalent checks locally and report them. Do not wait for or re-run Actions, do not add new workflows, do not add matrix entries, schedules or macOS/Windows jobs.
- Do NOT push to GitHub (each branch push starts CI runs that cost the owner's minutes); see the local handoff at the end.

## Added 2026-11-08 (owner: closeout, logs; applies to rounds launched from now on; revised 2026-11-09)
- Closeout: you do NOT remove the clone, and nothing may be left uncommitted: no uncommitted or untracked files. After you exit, the runner appends `## Runner closeout` with `CLEANED <path>` (nothing unique, removed) or `LEFT <path>: <reason>` (your unpushed branch; removed after the merge) to your final message file. Never delete a clone yourself (no `rm -rf`, no `workspace-gc` call).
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
- Commit all work on ONE local branch in your clone under __W__ (the brief names it; otherwise `codex-q/<brief name>`), and leave the clone as it is. A Claude merge clerk outside the sandbox fetches the branch from your clone (`git fetch <clone> <branch>`), runs the gates you could not run, reviews, merges locally and pushes only the integration branch.
- Closeout: everything committed on that branch, no uncommitted or untracked files (logs and scratch go to __L__). Never delete the clone; it is removed after the merge. The last line of your final message is `HANDOFF <absolute clone path> <branch> <head sha>` (one line per repo if you used several). With nothing to hand off (every slice skipped), write `HANDOFF none` and say why.
- Read-only scouts are unchanged: they write their report and create no branch.

## Added 2026-11-25 (owner: weigh dependencies against supply-chain risk; revised same day)
- A new dependency (Python/npm/Rust package, container image, external service) must earn its place: weigh what it brings against its supply-chain cost (maintainer base, popularity, transitive deps, how much code it saves, how risky writing it ourselves would be). Add one only for clear functional value; prefer the stdlib/framework already in use and widely used, well-maintained packages. State the one-line reason in the commit message and your final message. Upgrading existing dependencies is fine.
- Keep it simple: no extra protective layers (rate limits, lockouts, extra headers) where long random passwords and the existing setup already suffice.
