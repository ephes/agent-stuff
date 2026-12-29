# agent-run changelog

## Unreleased

- `resync` after a restore of the work app also brings back the open integration of a clerk that pushed without a
  confirmed deploy, was still running or had died. The app used to forget it and let the next run integrate into the same
  repository. Works with older versions of the work app too.
- Runs as `vibe`: when the starter cannot hand over the commits (for example because they are too large), the workspace
  stays, and the report says where they are. It used to be deleted, with the only copy of the work.
- When the runner dies after its worker had finished, the report holds the worker's final message (`report.out`), not
  only the tail of the log. Until now that was so only for runs as `vibe`; for the others the finished report stayed
  in a file on the host.
- `gc` recognises work that was pushed after a rebase (same author, author date and changed lines) and names it in the
  reason. It removes such attempts only with `AGENT_RUN_GC_REBASED=1`; without it nothing more is deleted than before.
- `resync` after a restore of the work app sends the attempts oldest first instead of by name, and exits 1 with the
  number of attempts the app refused or whose result was not delivered. A clerk (`merge-<job>`) used to go before its
  job, was refused, and `resync` still reported success; the app then started a second clerk for merged work.
- A run with `brief-needs: xcode` goes to studio, the only host with Xcode. The runner assigns it there before the
  start, so the work app no longer places it on a less loaded host, and a start on atlas hands it over instead of
  running it. A run fixed to atlas with that header is refused with the reason.
- Tests: the fake server ends without the half second `http.server` takes by default, the runner's pauses are capped
  (`tests/quick_agent_run.py`), and repositories are copied from one prepared copy. The program itself is unchanged.
- Review relay: a worker that replaces its branch `fix` by `fix/part2` can go on asking for reviews. The fetch into
  the snapshot failed on the old name, and every further request of the attempt was refused.
- A start asked for with `--run-as vibe` that is put off (limit, busy host, `claude` down) starts as `vibe` later. The
  `deliver` tick started it as the owner. `resync` after a restore of the work app also keeps a run's `run_as`.
- When the runner of an implementation as `vibe` dies, the report names the file with the commits it saved.
- A scout as `vibe` with a repository that lands on a Codex pool is told that the code is not in its workspace.
- A run with an item gets the item's stage, decision, next step and three latest notes with its brief, read from the
  work app at the start. Runs as `vibe` do not. If the work app does not answer, the run starts without them.
- `--run-as vibe` also takes private repositories, for those the starter lists (`private_repos`; needs that ops-deploy
  `agent_run_vibe`): the runner sends their code along with the job, `vibe` still has no GitHub access. Public
  repositories and every run as `jochen` work as before.
- `--run-as vibe` also runs implementations and reviews of public repositories, with Claude (starter profile
  `claude-code`, needs that ops-deploy `agent_run_vibe`). `vibe` has no GitHub access: the commits come back
  through `collect`, are checked in a fresh clone (object checks, secrets; symbolic links, submodules and
  `.github/` are held back) and become a normal handoff for a clerk, whose closing tells it to review
  the diff before anything of it runs. A Claude scout with a repository reads a clone.

- `--run-as vibe` also runs Claude scouts (starter profile `claude-scout`: web search and page fetch only, no
  shell, no files), where the starter on that host has the profile and the account's token (`agent-auth sync`).

- While `claude --version` gives no answer on a host (macOS can hold the first start after an update), Claude
  runs there stay queued instead of ending as failed. The `deliver` tick and each start that may use Claude ask
  first and report it to the work app (`POST /api/runs/hosts/<host>/claude`, flag `claude_down.<host>`; needs the
  work app of the same day). Once it answers, the runs start by themselves.

- Reviews run on Claude Opus 5.6 high first, GPT-6.3 Astra high is the fallback (owner 2026-12-28).
  `agent-run review` and the relay default to `--reviewer claude`; the note in Claude briefs and a
  clerk's closing name `claude-review-loop` first and `codex-review-loop` for the case that Claude is
  unavailable. The work app reserves a clerk's review in the same order; the runner accepts a
  reservation for either.

- A `claude` that hangs, does not start or is killed during the check before a start is no longer
  reported as "not logged in". The refusal (still exit 3, nothing runs) says so and names the likely
  cause on macOS: a confirmation waiting on the screen after an update.

- Claude runs are told their review path: the runner appends the direct `codex-review-loop` command to
  every Claude brief, and `agent-run review` in a Claude run names it at once (exit 2); with
  `--reviewer claude` (explicit owner request only) it names `claude-review-loop`. Briefs written
  before the provider was picked sent Claude runs to the review relay, which only Codex runs have.

- Codex runs can write `~/.cache/daybook-tests` and `~/Library/Caches/pip-audit`; nothing else was
  opened.

- `brief-needs: xcode` marks a run that builds iOS or Swift code. A Codex start is refused with that
  reason before any model runs, instead of failing in the nested sandbox.

- `gc` can run by itself: `deliver` calls it once a day on a host that sets `AGENT_RUN_GC_DAILY=1`
  (off by default). Nothing ever called it, so the state directory only grew. `gc --dry-run` lists
  directory, age, size and the reason something stays.

- `gc` keeps an expired attempt whose result the work app refused, whose processes still run, or that
  may hold the only copy of some work (a bundle the work app has not proved, a git checkout, a review
  snapshot with a commit not known to be pushed). It used to delete all of them. The cool-down file
  of a queued run (`blocked.json`) stays for 14 days, and a linked directory is never followed.

- `gc` keeps an expired attempt with a loose file in its log directory: a patch, a diff or any other
  non-empty file the runner did not write there itself. The reason names the file (`loose file
  logs/<path>`). It used to delete such files unseen.

- A start `codex-quota-guard` refuses because the limits are unknown names that reason.

- One result the work app answers with 5xx no longer holds up the whole host: `deliver` keeps that
  attempt pending and goes on with the other results and the assigned runs. Only a missing connection
  or a timeout ends the pass. Half a character in a report (a text cut by bytes, e.g. for `agent-run
  problem`), which the work app could not store, goes out as U+FFFD.

- A token, rate-limit or proxy error (401, 403, 408, 429, a redirect, a 404 without the work app's
  JSON) at `finish`, at the bundle upload or at its download is no final refusal any more: the result
  stays pending and `deliver` sends it later.

- A failed or timed-out `ps` no longer makes `deliver` take a live runner for dead and settle its
  attempt as `failed` or `unknown`.

- A result the work app would refuse with 400 no longer leaves the run `running` for good: `finish`
  sends the report, handoff reason and deploy result without NUL characters and within the work
  app's limits (200,000 and 4,000 characters; the middle is left out, `result.json` keeps the whole
  text). When the work app refuses a result all the same, the runner says so and exits 1, not 0.

- An answer of the work app that breaks off, in the status line or in the body, counts as
  unreachable. It used to end the runner with a traceback in the middle of a run.

- An orderly shutdown or a logout no longer loses runs. SIGTERM/SIGHUP to the runner ends the attempt
  `failed` instead of `cancelled` and marks it in `rebooted.json`; `after-boot` restarts it once after
  the next login, whether or not the report was delivered before the host went down. `cancelled` now
  always means a cancel in the work app (or Ctrl-C) and is never restarted, also when the request came
  shortly before the shutdown. `after-boot` leaves acknowledged and released runs alone, starts a run
  whose restart answer was lost, and keeps its outcomes when the work app goes away in between. A
  runner ended by hand in a login session that goes on stays with the coordinator. Runners started
  before this version still end as `cancelled`.

- Default the relay to Codex on GPT-6.3 Astra at high effort. Clerks require that reservation
  for either bundle origin. Updated clients refuse an older relay before submitting a Codex review.
  Claude reviews require an explicit owner request. Codex launches
  without a model now use GPT-6.3 Astra. Implementation runs default to high effort.

- The handoff secret check reports findings on added and changed lines against the merge base
  for every bundled commit. It uses existing private-key delimiters to catch changed key
  material and checks commit messages and names of new or modified files.

- The runner logs `account_override` notes from Work App admission. A clerk redirected to
  Codex uses its own clone and reviews through the relay with the reviewer reserved for its bundle.

- `plan-round` creates implementation runs with the repository integration
  lock. The Codex closing instructs workers to push and verify the integration
  branch themselves. The runner releases a clean published checkout without a
  bundle and stores a fallback only for an unpublished head matching a
  reported failed push. The scheduler still creates clerks for stored bundles.
  Releasing a blocked run after recovery frees the repo for future rounds.

- The Codex review relay forwards `--verdicts` so workers can record the
  acceptance needed for a finding-driven third round. Clerk instructions point
  to the shared round rule and require affected checks before round 1.

- `plan-round`: the studio-only repos are `fitness20`, `podcast` and `djdesk` plus the names or
  globs in `AGENT_RUN_STUDIO_ONLY` (environment, or the private site file
  `~/.config/agent-stuff/site.env`); site repos are no longer named in the code. The planner
  also skips the site's private repos in `AGENT_RUN_SKIP_REPOS` besides `coordination/skip.txt`.
  In the site file the last assignment of a key wins; a site file that exists but cannot be read
  stops `plan-round` with an error before it creates a run (a missing file means no site values).

- After a reboot (ops-meta `reviews/reboot-resilienz-20261216.md`, proposal 3): `deliver` settles
  an attempt created before the host's last boot at once (no process outlives a reboot), without
  the process-group, relay and starting-grace checks, so a pgid reused after the boot no longer
  keeps it pending; the report says `host rebooted at …` and `rebooted.json` marks the attempt.
  New `agent-run after-boot` (run by the after-reboot LaunchAgent): restarts each such run with the
  coordinator token, as `work run restart` does, when it is still `unknown`/`failed` and that
  attempt is its newest, and starts it here (not runs that ran as `vibe`; those stay with the
  coordinator); each marker is handled once, and attempts not delivered yet are reported `pending`. The chezmoi
  LaunchAgent `agent-run-deliver` now also runs at load.

- Workers as the agent account `vibe` (ops-meta `reviews/agent-run-vibe-starter-plan-20261216.md`,
  step 1), off by default: `agent-run <name> --run-as vibe`, or `run_as: "vibe"` in the work app's
  `dispatch`, starts a read-only Codex scout through the root-owned starter `agent-run-vibe`
  (ops-deploy `agent_run_vibe`; `sudo -n`, job on stdin). Event stream into `worker.log`, CPU time
  and cancel through the starter (`status`, `stop`), the final message through `collect`, then
  `cleanup` only after the message is safe in `report.out` (proof: `vibe-collected.json`). Only
  `kind=scout` on a Codex pool; any other kind, a Claude pool, an invalid `run_as` value (valid:
  `jochen`, `vibe`; absent or null = `jochen`) and hosts without the starter refuse the start
  (exit 2, `model_ran=false`). A message that cannot be collected stays with the starter and turns
  an otherwise finished attempt into `failed`. `deliver` recovers a dead runner's message the same way and keeps the
  attempt pending while the starter runs the worker or cannot hand the message over.
  `tests/e2e_local.py --real-vibe` runs a real scout as `vibe` against a local work app.

- Review relay: a `codex` review gets `--source-path=<the worker's clone>` (ops-meta
  `reviews/tagesreview-20261215.md`, Offen 2): Codex keeps the review's transcript, and its working
  directory is a copy of the relay's snapshot, so a review of a clone in an excluded workspace
  (`ws-mail`, ...) reached the session store as project `repo`. `claude-review-loop` keeps no
  transcript and gets no such flag.

- Findings of ops-meta `reviews/session-patterns-20261215.md`:
  - `brief-kind: report|code|deploy` in the first 15 lines of a brief appends the working rules
    from `coordination/rules/brief-*.md` to a Claude brief (proposal 2: hand-copied blocks went
    stale); an unknown or empty kind or two different headers refuse the start with exit 2
    (Claude and Codex); only Claude briefs get the rules appended.
  - `tools/guard-projects/bin` is on every worker's PATH: `check-push-remote` works by name
    (47 harness problems).
  - Codex workers get `UV_TOOL_DIR`/`UV_TOOL_BIN_DIR` in the workspace and `PREK_HOME` in the shared,
    writable `~/.cache/prek` (proposal 3: 123 harness problems with `uvx`, `just docs-build`,
    prek). `ps`/`nice` stay blocked: Codex has no setting for its seatbelt profile.
  - The headless runner note welcomes read-only Explore subagents in the foreground (proposal 6).

- Review relay: `agent-run review --continue-after "<reason>"` (request field `continue_after`,
  one printable line of at most 300 characters, only with `slice_id`) passes the reason for a
  fourth or later round to `codex-review-loop`, whose new round gate otherwise refuses it with
  exit 5. `claude-review-loop` has no gate and does not receive it.

- Implementation runs verify checkout origins before bundling work or reporting a clean handoff.
  A uniquely matching renamed clone works even when another checkout has the expected name.

- Require complete paginated run lists before planning follow-up work or starting assigned runs in
  `deliver`. Retry a changing list once per lookup and report incomplete results to the caller.

- Keep delivering other results and checking for assigned work when one local attempt or
  result file is unreadable. Restore also skips the affected attempt and logs its location
  so it can be retried after repair. In that case `resync` reports the count and exits 1.

- Accept `gpt-6.3-astra` as a Codex worker model next to `gpt-6.2-sol` and `gpt-6.2-astra`.
  The launch reference shows the work-app opt-in and when brief headers supply the model and effort.

- Restore a merged clerk's confirmed integration intent before redelivering its finish after
  a work-app restore. Insufficient or conflicting journal evidence leaves delivery pending.

- Resume an interrupted `rollback-handoff` from its verified clone, preserve conflicting local
  work, and publish the bundle attempt’s report before appending the parked entry.

- Retry interrupted bundle downloads during delivery and keep the spool available for redelivery. A complete
  download with the wrong digest or Git head still blocks the handoff.

- Check detached HEAD and every local branch before releasing an empty implementation handoff.
  A blocked handoff identifies the clone and a recoverable local commit. The legacy importer
  keeps missing-branch handoffs with such commits unresolved.

- Recover prior integrations from the work app on clerk restart, including the deploy target
  and the branch when its attempt journal is available. Report unreadable intents before launch.
  The proof of a push uses the branches the remote has now; with an unknown branch it is the
  default branch.

- After delivering results, the host now limits assigned starts per tick and waits ten minutes
  before retrying a locally refused run, using the same settings as the scheduler.

- Plan named daily scout rounds from their workspace reports or rank tables. Each scout and
  repository pair gets a distinct run, and repeating a finished round skips existing work.

- Preserve the previous result when a state write stalls or fails before replacement. Concurrent
  clerk receipts stay on separate lines, including the first receipt after a torn journal entry.

- GC verifies the delivery timestamp under the attempt's delivery lock before removing its
  spool. It reports invalid or future timestamps and continues checking the remaining attempts.
  Under the lock it first moves the attempt out of the spool, so a concurrent resync cannot
  recreate its lock file and redeliver it while the directory is being deleted. A deletion that
  fails is logged to stderr, and a later GC removes the leftover.

- Ignore expired work-app flags when selecting the scheduler host or reading the cutover time.

- The clerk's per-attempt override states the review rule of 2026-12-10 (owner: "nur bis
  diminishing returns"): review only until returns diminish, another round only after a
  behaviour finding, a round 4 or later only after an accepted Critical or a failed repair. It
  names "until clean" among the older rules it overrides, so a clerk whose saved brief predates
  the change does not review until the last round is clean. It carries the two guards of the
  rule: an accepted Critical always counts as a behaviour finding, and a behaviour finding
  repaired after the last round gets a regression test that fails without the repair. The load
  note of every Claude brief says "after the last review round" where it said "after the last
  clean review round"; a test checks the assembled clerk brief for leftovers of the old rule.
- Two retries (scout J 1210, bundle 6): `agent-run problem` opens its file a second time when the
  create answers `FileNotFoundError` (macOS, concurrent creates below a folder descriptor; heavy-slot
  already does this), and `deliver` lists the runs assigned to its host once more when the first
  call finds the work app unreachable.
- A new attempt of the same run on the same host finds the previous final message (scout E 1209,
  bundle 6; harness finding 15): the brief gets a `Previous attempt (runner):` line with the path
  of the `report.out` of the run's latest ended attempt whose worker ran (attempt, state, exit, end
  time), chosen from the work app's attempt history of the run in the start answer. Another run on
  the same repo never counts; a first start, or a latest attempt that ran on the other host or has
  no final message here (`gc`), gets no line and starts as before.
- `agent-run problem "<one line>"` (scout E 1209, bundle 7; harness finding 16): a worker records
  a harness problem in its active attempt (`<attempt>/logs/problems.jsonl`, one line, at most 500
  characters and 50 problems, secret check before writing: a finding is refused and nothing is
  written). At the end the runner appends `## Runner: harness problems` with the problems in their
  order, read again with the same checks (a dropped line shows why, not its text); also for an
  attempt `deliver` settles as `unknown`. Without an active attempt the command says so (exit 2).
  `tools/agent-run/bin` is on every worker's PATH; the Claude brief and `codex-common.md` name the
  command.
- Codex briefs (`codex-common.md`): browser, end-to-end, simulator and database-server tests are
  left out of every run in the sandbox instead of being tried there. On 2026-12-09 the Codex run
  `sb-a7c-1209` ran work-ledger's whole suite in the sandbox, which blocked 165 browser starts
  (164 setup errors in a run of 4 min 25 s); that left 50 crash reports on atlas and covered the
  owner's screen with crash dialogs. The worker still names the open checks, and the clerk's
  gate runs the affected ones outside the sandbox, as before. The left-out part of a suite that
  a brief named is reported to the coordinator; the coordination skill tells coordinators to
  give such suites to a Claude worker or a clerk.
- Test budget (owner 2026-12-09: too many heavy test runs, and: workers run only the tests of the
  code a change affects, before the merge too; 2026-12-07 to 09 three quarters of the 389
  suite-level runs came from worker sessions that ran three or more, mostly one per review round):
  every Claude brief gets the budget after the load-cap note, Codex briefs through
  `codex-common.md`: the static checks and the affected tests (the test files of the touched code,
  of the code that uses what changed, and the edited test files) and nothing beyond them, while
  implementing, between review rounds and as the gate before the merge, on the tree that gets
  pushed. A whole suite, a whole test directory or a gate chain that contains one runs only when
  the brief names that run, or once before the merge when the effect of a change cannot be
  narrowed (shared fixtures, runner or build configuration, dependency versions). No second run
  on the same tree; time limits inside the slot (`heavy-slot -- timeout 3600 <command>`), one
  heavy step at a time. A brief names a whole-suite run only by telling the worker to run it and
  naming the suite, the test directory or the command; "the gates" or "the full gates" mean the
  gate before the merge (briefs queued before this rule say so). Both kinds of brief also carry
  the lane of one for simulator, GUI and browser suites. The rules file, the Codex rules and the
  Claude brief state all this in the same sentences (a test compares them). The clerk and merge
  templates run that gate before their review and again only when the tree changed afterwards,
  instead of the repo's full gates before the review and after every repair; the implement and
  round templates leave the gate to the clerk. `rules/common.md` holds the rule ("Test budget").
- Review relay for Codex runs (owner 2026-12-09: Codex workers review their own work until
  clean): `agent-run review --base <start>` inside a Codex run hands the review of its committed
  work to the runner, which runs claude-review-loop (Claude Opus 5.5, high) outside the sandbox,
  or codex-review-loop (GPT-6.2 Sol, high) with `--reviewer codex` as the documented same-family
  exception. Neither harness can run inside the Codex sandbox (it refuses their nested OS
  sandbox, `sandbox_apply: Operation not permitted`; writable lock or temporary paths do not
  change that). The runner never runs git in the worker's clone: it fetches the commits into a
  runner-owned snapshot and reviews there. Requests have a fixed shape (commit ids, fixed model
  and effort, no context files); results land outside the worker's writable paths; the report
  gets `## Runner review relay` with every round's verdict, head, reviewed tree and scope limits
  (information for coordinator and clerk; the clerk still reviews); `deliver` waits for a review
  group a dead runner left. `codex-common.md`, the implement and clerk templates and the
  multi-agent-coordination and cross-agent-review-cycle skills say how workers use it.

- Every worker gets `tools/heavy-slot/bin` first on its PATH (`heavy-slot -- <command>` by name; the
  load-cap rules of 2026-12-09 send every test run over about a minute through it). Claude briefs get
  the load-cap rule appended after the runner note (`LOAD_NOTE`); Codex has it in `codex-common.md`.
- The second Claude account is a pool of its own again (owner 2026-12-09): the work app offers
  `claude-katharina` on both hosts and accepts `--account katharina`; the runner starts it with
  `CLAUDE_CONFIG_DIR=~/.claude-katharina` (and its token file where readable), as before.
- README: in operation since the 2026-12-03 cutover; host placement of `any` runs by the work app
  (a `blocked` start with `host placement: assigned to <host>` exits 75; that host's `deliver`
  starts the run).

- Fewer hobbles for workers (review against the 2026-12-08 "Unhobbling agent harnesses" article,
  ops-meta `reviews/harness-unhobbling-20261209.md`):
  - Every composed brief ends with a `Clock:` line with the attempt's recorded start
    (`attempt.json` `started_at`, UTC), so a worker sees the time it plans against instead of
    guessing it.
  - A refusing `codex-quota-guard` no longer reports only `exit 3`: its quota-block line (which
    window is full, until when) goes into the `not started` report. Only that fixed shape is passed
    on; any other guard failure is reported generically (it may echo an environment value).
  - A clerk whose Codex review round ends `PROVIDER_ERROR` with `failure_kind` `quota` (the review
    account's limit, checked by `codex-review-loop` itself) reviews with `claude-review-loop
    --model claude-opus-5-5 --effort high` (recorded as the same-family exception,
    multi-agent-coordination Quota pacing rule 5) instead of stopping; Codex never runs past the
    guard.
  - Coordination rules: `codex-common.md` no longer tells Codex to be token-economical (unused
    Codex quota expires) and no longer stops a slice because something is unclear: the worker
    decides inside the brief's goal and gives its reasoning; only outside blockers or C-class
    matters skip a slice. `claude-common.md`: the same for cases that do not clearly match the
    brief; the stale order to wait for GitHub Actions after every merge is replaced by the owner's
    no-CI rule. `common.md`: the review default is GPT-6.2 Sol (`codex-review-loop`), matching the
    plan-review rule above it. `std.md`: the expired
    same-family review window (until 2026-12-03) is gone. `templates/clerk.md`: no `IMPORTANT`
    ban on subagents; waited-for subagents are fine, background work is lost at the end.
  - multi-agent-coordination Quota pacing: an older Codex reading below the limit still counts
    (it ages while Codex idles, which kept Codex idle until its quota expired), and Codex cost uses
    the measured value instead of "treat it as not fitting"; a Codex reading whose reset has passed
    means a new window; `codex-quota-guard` stays the hard limit.
  - Campaign add-ons `coordstate.md`, `infra-fix.md`, `pipy-durable.md` and `mailfix.md` no longer
    send reviews to Opus under the same-family window that ended 2026-12-03; they use the reviewer
    `rules/common.md` names; that rule and the plan-review rule fall back to Opus only on a
    `codex-review-loop` round that ends `PROVIDER_ERROR` with `failure_kind` `quota` (the review
    account's own limit), not on a standalone guard call that may read another Codex home.

- A clerk's closing section now carries two per-attempt overrides of its saved brief: every attempt
  works in its own fresh worktree `<checkout>-$AGENT_RUN_ATTEMPT` (a checkout an earlier attempt left,
  for example after a blocker, is never reused or removed), and the review rule of owner 2026-12-09
  (fix and re-review until the last round is clean; never park; never ask the owner about review
  rounds). The closing section is composed per attempt, so clerk runs created before this change
  get both on their next attempt.
- Fix: a run's effort reaches the worker. The work app's start answer carried the reservation's
  pool defaults in `dispatch` (worker effort empty), so every Claude worker logged `effort=-` and
  ran with the `claude -p` default although the run was created with `--effort medium`. The runner
  now takes an empty `dispatch` model or effort from the start answer's `attempt` (where the work
  app records the run's own effort); a non-empty `dispatch` value still wins (reviews: `high`).
  Codex runs had the same gap (`model_reasoning_effort` fell back to the brief header or
  `medium`).
- The main Claude account (`claude` pool) takes a long-lived token from
  `~/.config/claude-main/oauth-token` where readable, like `claude-katharina` does, so unattended
  runs on atlas do not depend on an expiring interactive sign-in. The `claude-katharina` account is
  no longer used (owner, 2026-12-03); the work app's host pools offer only `claude` and `codex`. `CUTOVER.md` clears the `account_override` the import takes over
  from `katharina/account.main` (2099 since 2026-12-03), so Codex keeps scouts and reviews.
- Tests: the Telegram-bot-token fixture is built at runtime instead of one literal (GitHub secret
  scanning flagged the synthetic value on 2026-12-02; it was never a real token; the alert is closed as "used in tests"). The coordination test gate now scans
  every tracked file: no secret-shaped literal or file name outside `tests/`, and no Telegram
  bot token anywhere.
- `import`: the cutover import of the old coordination directory (plan coord-state-work-app § 4
  Phase 3 steps 2-3): classification by the plan's precedence, clerks with parent, open Codex
  handoffs bundled from their clones after the secret check (optional local fetch proof), the old
  ack rule, a per-job reconciliation list and the unresolved count; dry run by default, `--apply`
  refuses while a case is unresolved or an old run process is alive on studio or atlas, sets the
  flag `cutover_at`, imports idempotently by name, proves every open handoff through the work app
  and takes `account.main` over as `account_override` only when it is in the future.
- `rollback-handoff`: the rollback window's way back for a stored handoff (clone, `codex-q/<job>`,
  `.md`, `.out` with closeout, parked line).
- `coordination/CUTOVER.md`: the cutover runbook with checks and the rollback steps.

- New tool: one runner for coordination runs against the work app's runs API
  (work-ledger `docs/runs-api.md`): `agent-run <name>`, `deliver`, `resync`, `gc`,
  `schedule`, `plan-round`, `intent`, `integrated`, `status`, `check-secrets`. Per-name
  `flock`, attempt directories per `attempt_id` (0700/0600, atomic writes), worker in its
  own process group registered as `running` before it may start, heartbeats with cancel,
  `result.json` written by the waiting runner before `finish`, spool and delivery after a
  work-app outage, dead-attempt detection by pid and start time plus empty group, resync
  after a restore, 14-day retention after the confirmed finish. Claude and Codex launch as
  `coordination/katharina/run.sh` and `coordination/codex/run.sh` did (account from the work
  app's admission, atlas token shim, nice 5, Codex sandbox flags, `codex-quota-guard` right
  before a Codex start). Implementation runs hand off a `git bundle` after an object-level
  secret check (`git rev-list --objects`, binaries included) and a fetch proof from a fresh
  clone; clerks record their integration intent in a local journal and the work app before
  pushing. Not in operation until the cutover.
