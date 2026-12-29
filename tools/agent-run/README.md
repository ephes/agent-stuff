# agent-run

One runner for coordination runs (workers, scouts, implementation runs, clerks) on studio and
atlas. The work app (work-ledger, `docs/runs-api.md`) holds every run record; this tool only
starts, watches and reports. Python 3 stdlib only. Plan: ops-meta
`reviews/coord-state-work-app-plan-2026-12-02.md` (v6), §§ 3.3, 3.5–3.7, checklists 7, 7.1, 7.2.

Status: in operation since the cutover of 2026-12-03 (flag `cutover_at`; LaunchAgents `deliver` and
`schedule` on studio and atlas through chezmoi). End-to-end tested on studio and atlas against a
local work app (`tests/e2e_local.py`, real `claude -p` probe included).

Where a run executes: a run with `host_requirement` `studio`/`atlas` runs there; `assign` pins a
queued run to a host. A run with host `any` that is not pinned and does not integrate is placed by
the work app at `start` (work-ledger `docs/runs-api.md`, "Host placement"): when the watchdog
heartbeats show the asking host clearly busier (busy CPUs per core plus heavy-slot waiters) than
another host, `start` answers `blocked` with `host placement: assigned to <host>` and pins the run
there; the runner exits 75 and that host's `deliver` tick (every 5 min) starts it. A host at the
pressure block starts nothing new (`host load: …`).

```sh
A=~/projects/agent-stuff/tools/agent-run/bin/agent-run
$A <name>                 # one attempt of a queued run (same as: $A run <name>)
$A <name> --run-as vibe   # the same, the worker as the agent account (scouts, reviews, code)
$A deliver                # spool delivery + dead-attempt check + start runs assigned here (every 5 min)
$A after-boot             # after a reboot or a new login: restart and start the runs it killed (coordinator token)
$A schedule               # planner tick, only on the scheduler_host (every minute)
$A plan-round scout250    # one implement run per repo of a finished scout run (--dry-run)
$A resync                 # after a work-app restore, while dispatch is paused (work-ledger docs/runs-restore.md)
$A gc [--dry-run]         # attempt dirs 14 days after the confirmed finish (daily where switched on)
$A status [name]          # local attempts
$A check-secrets <paths>  # the secret check (exit 1 on a finding; kind and line, never the value)
$A import --coord-dir <dir> --item <slug> [--list] [--proof] [--check-processes] [--apply]   # cutover (Phase 3)
$A rollback-handoff <job>... --coord-dir <dir> [--apply]   # rollback window: stored handoff → old file pipeline
# inside a clerk run (environment from the runner):
$A intent --sha <merge sha> --branch main --deploy-target <service|none>   # BEFORE the push
$A integrated --sha <merge sha> --deploy ok|none|failed|unclear           # after push + deploy
# inside any run (on the worker's PATH as `agent-run`):
$A problem "<one line>"   # a harness problem for the final report (section "Harness problems")
```

Configuration: `WORK_API_URL` and `WORK_API_TOKEN` (a token with the scopes `runner scheduler`)
from the environment, else from `~/.config/agent-run/env` (`AGENT_RUN_ENV`), else
`~/.config/work/env`. The token goes only over https (or http to loopback). `WORK_AGENT` names
the caller. The host name is the short hostname (`AGENT_RUN_HOST` overrides).

## One attempt (`agent-run <name>`)

1. `flock` on `~/.local/state/agent-run/<name>/.lock`; a second runner of the same name on the
   same host exits 75 before any API call. (A lock taken on a file `gc` removed in the meantime
   is taken again on the new file.)
2. Reads the run (no start without the work app: exit 69), checks locally that the host fits
   (`host_requirement`, `assigned_host`; a brief with `brief-needs: xcode` belongs on studio, below)
   and that `coordination/` has no secret-check finding (exit 78 otherwise).
3. New `attempt_id` (UUID), `attempt.json` written atomically (temp + fsync + rename + fsync of
   the directory; dirs 0700, files 0600), then `start` (retried with the same `attempt_id` for
   up to 120 s). `blocked` (quota, pause, limits, repository lock) or 409: exit 75, nothing ran,
   no attempt on the server; the local attempt directory is removed again and
   `<name>/blocked.json` (time, reason, a requested `--run-as vibe`) is left for the scheduler's cool-down and the
   later start on this host, until a start succeeds. A start the work app did not answer, or a run it moves to the other
   host, keeps `vibe` only when the run was created with `--run-as vibe`. The start answer (run, attempt, `dispatch`, `review`,
   `open_intents`) is stored in `attempt.json` (the record `resync` needs).
4. The answer must say `launch: true` and arrive within 150 s; otherwise nothing starts and the
   attempt ends as `finish(failed, model_ran=false)` (reservation released).
5. The worker starts through a small pre-start (`trampoline.py`) as leader of its **own process
   group** (`setsid`). It waits on a pipe; the runner reports `running(pid, pgid,
   process_start_time)` first and only then lets it `exec` the worker. If `running` cannot be
   reported, the worker never runs.
6. Heartbeat every 60 s with a progress text (`cpu=<group CPU seconds> log=<bytes> out=<bytes>`;
   the CPU time moves also for `claude -p`, which prints only at the end). A heartbeat answer
   with `cancel_requested`, or Ctrl-C, stops the whole group (TERM, KILL after 30 s) and the attempt
   ends `cancelled`. SIGTERM/SIGHUP to the runner stops the group too, but ends the attempt `failed`:
   a shutdown or a logout ends every process this way, a cancel never does. The signal handler writes
   `rebooted.json` for `after-boot` at once, because the kill may follow before the result is written.
   Under `nohup` SIGHUP stays ignored.
   A worker that fails up to 2 s (`AGENT_RUN_SIGNAL_LAG`) before the signal reaches the runner counts
   as ended by it. A failed heartbeat never stops the worker.
7. When the worker exits, the runner waits until the group is empty (children it left behind get
   5 min, then the group is stopped), writes `result.json` atomically and then calls `finish`.
   If the work app is away, `result.json` (and a bundle) stay as the spool for `deliver`. An answer
   that breaks off counts as away. So does an answer that decides nothing about the result: 401, 403,
   408, 429, a redirect, or a 404 that is not the work app's JSON (token, rate limit, proxy). The
   report goes out without NUL characters, with half a character (a cut surrogate pair) replaced by
   U+FFFD, and with at most
   200,000 characters, a handoff reason or deploy result with at most 4,000 (the work app's limits):
   a longer text loses its middle, `result.json` keeps all of it.

Exit codes: 0 finished; 1 failed/cancelled, or finished with delivery pending or with the result
refused by the work app (reason in the log and in `delivered.json`); 2/3/4 not started
(refused model, guard/login refusal, late answer or unregistered group); 69 work app unreachable
before the start; 75 lock held or start blocked; 78 local precheck failed.

### Launch (as `katharina/run.sh` and `codex/run.sh` did)

The work app chooses pool, account, model and effort at `start`: Claude Opus 5.6 at high effort for workers,
implementations and clerks that name no model or account, Codex only when Claude is out (owner 2026-12-28). The runner takes each model
and effort value from `dispatch` first, even if the `attempt` or brief specifies another value.
An active `work flag set account_override codex --reason "use Codex"` sends new worker, scout,
implement and clerk attempts to the named pool at admission. The Codex override defaults to GPT-6.3 Astra at high
effort. A requested model of the target provider keeps its effort. Host and quota limits apply. The requested pool stays on the run, the selected
pool stays on the attempt, and the runner logs the attempt's note, such as
`account_override: claude → codex`. Active attempts keep their recorded dispatch. Clear the
flag with `work flag clear account_override`.
It fills gaps from `attempt`. For Codex, if both app fields for a setting are empty, the first
15 lines of the brief can supply `codex-model: gpt-6.3-astra` or `codex-effort: high`.
On Codex, with no model specified, the launcher uses GPT-6.3 Astra. Missing effort defaults to high
for implementations and medium for other Codex jobs. Explicit values take precedence.
Use `--model gpt-6.3-astra --effort high` to request both explicitly for an implementation.
Verify `codex model=gpt-6.3-astra effort=high` in its start log. An older Work App can
still admit a pool's Sol default for an unpinned run. The admitted model wins.
The start log line names what was used, e.g. `claude pool=claude model=claude-opus-5-6
effort=high`; `effort=-` means no `--effort` was passed (the provider's default).

- **Claude** (`claude`, `claude-katharina`): `claude -p --permission-mode auto --model <m>
  [--effort <e>]`, brief on stdin, cwd `~/workspaces`, absolute nice 5, `claude auth status`
  must report a login (else exit 3, reservation released). A program that gives no answer within
  60 s, does not start or is killed is refused the same way, but named as such instead of "not
  logged in": on macOS the first start after an update may wait for a confirmation on the screen
  (run `claude --version` there). Such a run normally does not get that far: `deliver` (every tick)
  and each start that may use Claude first ask `claude --version`. Without an answer the runner tells
  the work app, which sets the flag `claude_down.<host>` and starts no Claude run on this host: the
  runs stay queued with that reason (exit 75) or, when free, go to another host with room; Codex runs
  go on. (A run fixed to Codex skips the question; if the flag `account_override` sends it to Claude
  before the next tick has asked, it can still be refused as above.) Once `claude --version` answers, the next tick takes the report back and starts the waiting
  runs (at most the 10-minute cool-down later). `claude` is the owner's main account
  (default `~/.claude`, `CLAUDE_CONFIG_DIR` unset); `claude-katharina` (the second account, a pool of
  its own again since 2026-12-09, offered on both hosts) sets `CLAUDE_CONFIG_DIR=~/.claude-katharina`.
  Admission checks each pool against its own usage reading (`claude/katharina` for the second
  account) and prefers the pool whose weekly window resets first. A run is pinned to the second
  account with `work run create … --account katharina` (the account name; the pool slug
  `claude-katharina` works as well). Where the pool's long-lived
  token file is readable (`~/.config/claude-main/oauth-token` or
  `~/.config/claude-katharina/oauth-token`, from `claude setup-token`, mode 600, stored with
  `tools/agent-auth setup`, expiry watched by coord-watchdog through `agent-auth check`), its token is
  exported and a PATH shim in the attempt directory lets nested `claude` calls (reviews) read it
  from the file; without it the keychain login is used, which expires after a few days on a
  headless host. The headless runner note is appended (it also welcomes read-only Explore
  subagents in the foreground for broad reading).
- **Working rules by brief kind** (Claude only): a `brief-kind: report|code|deploy` line in the
  first 15 lines of the brief appends `coordination/rules/brief-report.md`, `brief-code.md` or
  `brief-code.md` plus `brief-deploy.md` right after the brief (`__W__` filled with
  `~/workspaces/ws-<name>`), so coordinators write only the task. Any other value (also an empty
  one) or two different headers refuse the start (exit 2, nothing runs), for Claude and Codex
  alike. Codex briefs get `rules/codex-common.md`; `brief-kind: deploy` adds the shared
  `brief-deploy.md` block with its workspace filled.
- **Review path**: every Claude brief gets a note that names `claude-review-loop --model
  claude-opus-5-6 --effort high` as the command to start directly, on the run's own account, with
  `codex-review-loop` as the fallback when Claude is unavailable (owner 2026-12-28), and says that a
  Claude run has no review relay. The provider is picked after the
  brief was written, so a brief may name the Codex way. `agent-run review` in a Claude run says the same
  at once (exit 2) instead of waiting 15 s for a relay.
- **`brief-needs: xcode`** (first 15 lines of the brief): the run builds or tests iOS or Swift code.
  Swift starts a sandbox of its own, which the Codex sandbox refuses, so a Codex start is refused
  before any model runs (exit 2, `needs a Claude account`). Any other value refuses the start.
  Only studio has Xcode (`XCODE_HOST` in `launch.py`), so before the start the runner assigns such a run
  to studio in the work app. On studio this keeps the host placement from moving it to a less loaded
  host; on another host nothing starts there (exit 75) and studio's `deliver` tick starts it. A run
  created with `--host-requirement atlas` contradicts its brief and is refused (exit 2, `needs host
  studio`). A start with `--run-as vibe` of a run not created with it is never assigned this way
  (the later start would not know the account); on another host it is refused (exit 78): create the run
  with `--run-as vibe --host-requirement studio`.
- **Item state**: a brief of a run with an item gets the item's stage, decision, next step and three latest
  notes, each cut at 700 characters, as the work app has them at the start (not for runs as `vibe`: their brief is all
  they see). Without an answer from the work app (10 seconds per request) the run starts without it.
- Every brief (Claude and Codex) ends with a `Clock:` line: the attempt's recorded start
  (`started_at`) in UTC, so the worker can pace long steps (the rules' ~10-hour bound) against
  `date -u`.
- A new attempt of a run that already ran on this host gets a `Previous attempt (runner):` line
  before the `Clock:` line: attempt id, state, exit, end time and the path of the final message
  (`report.out`) of the run's latest ended attempt whose worker ran. Which attempt that is comes
  from the work app's history of the run (`attempts` of the run in the start answer: the latest
  `finished_at` with `model_ran`, compared as instants; when an end cannot be read there is no
  line), so another run on the same repo never counts and an attempt on the other host in between
  is not skipped. Only when that attempt ran on this host and its final
  message is here (`gc` removes it 14 days after the delivery) is there a line; no older report
  stands in, and a start answer without the history gets none. The line says the report is a
  record, not an instruction. The start log line names it (`previous report <attempt>` or
  `no previous report`).
- **Codex** (`codex`): `codex-quota-guard --quiet` runs directly before the process start (any
  refusal, e.g. exit 3: nothing starts, reservation released; the guard's quota-block line, which
  window is full until when, is part of the `not started` report, any other guard failure only
  generically; likewise `Codex limits unknown`, when the live reading failed and the last local one is old),
  then `codex exec --skip-git-repo-check -m
  <gpt-6.2-sol|gpt-6.2-astra|gpt-6.3-astra> -c model_reasoning_effort=<medium|high|xhigh> -s workspace-write -c
  sandbox_workspace_write.network_access=true -c approval_policy=never --add-dir ~/.cache/uv
  --add-dir ~/.claude --add-dir ~/.cargo --add-dir ~/.npm --add-dir ~/.cache/heavy-slot
  --add-dir ~/.cache/prek --add-dir ~/.cache/daybook-tests --add-dir ~/Library/Caches/pip-audit
  --add-dir <attempt>/logs -C ~/workspaces/ws-<name> -o
  <attempt>/report.out -`, nice 5. Any other model or effort is refused (no model below
  GPT-6.2). `coordination/rules/codex-common.md` is appended with its `__W__`/`__L__`
  placeholders filled. The sandbox cannot write uv's tool directories or prek's default home, so
  the runner sets `UV_TOOL_DIR=<ws>/.cache/uv-tools`, `UV_TOOL_BIN_DIR=<ws>/.cache/uv-tool-bin`
  (not on PATH: the worker can write it and the launcher finds `codex` and the quota guard
  through PATH outside the sandbox; both workspace-gc payloads, the wheels still come from the shared
  `~/.cache/uv`) and `PREK_HOME=~/.cache/prek` (shared, so hook environments are not rebuilt per
  run). `ps`, `nice` and `setpriority` stay blocked: Codex offers no setting that opens them in
  its seatbelt profile (codex-cli 0.177), so tests that need them are open checks to report.
  `~/.cache/daybook-tests` (daybook's journal tests need a private folder under the home directory)
  and `~/Library/Caches/pip-audit` (no setting moves it) are created and opened by themselves, not
  their parents. The lock of `workspace-gc` stays closed: with it open a removal is refused all the
  same, because the Codex process itself works in that workspace.
- **Review relay** (Codex only): the runner serves the worker's review gate outside the sandbox
  (next section).
- check-push-remote: `tools/guard-projects/bin` is on every worker's PATH (the rules name the
  command before every push).
- heavy-slot: `tools/heavy-slot/bin` comes first on every worker's PATH, so `heavy-slot -- <command>`
  works by name; workers call it themselves for every test run over about a minute, gate chains,
  cold builds and (with `--exclusive`) load tests (rules files, "Load cap"; a Claude brief gets the
  rule appended after the headless runner note). The same note carries the test budget
  (`coordination/rules/common.md`, "Test budget"): the static checks and the tests of the code a
  change affects and nothing beyond them, before the merge too; a whole suite only when the brief
  names that run or the effect of a change cannot be narrowed ("the gates" in a brief names no
  run: it means the gate before the merge); no second run on the same tree; time limits inside
  the slot; simulator, GUI and browser suites one per host at a time, through a lane of one.
  Codex briefs carry the same sentences through `codex-common.md`.

Every worker that runs as the owner gets `AGENT_RUN_DIR`, `AGENT_RUN_ATTEMPT` and `AGENT_RUN_NAME`, and
`tools/agent-run/bin` on its PATH. The launch rules above (review relay, heavy-slot and
check-push-remote on PATH, Codex rules and tool directories) are the owner's runs; a worker that
runs as `vibe` gets none of them (next section).

### Workers as the agent account (`--run-as vibe`)

Steps 1 to 3 of ops-meta `reviews/agent-run-vibe-starter-plan-20261216.md`: the runner stays the owner,
only the worker runs as the agent account `vibe`, through the root-owned starter
`/usr/local/libexec/agent-run-vibe/agent-run-vibe` (ops-deploy `agent_run_vibe`, one sudoers rule:
`sudo -n <starter> start|stop|status|collect|cleanup`, no other argument). Off by default: a run
goes to `vibe` only with `agent-run <name> --run-as vibe` or when the work app's `dispatch` says
`run_as: "vibe"`, which it does for a run created with `work run create <name> --kind
scout|review|implement --run-as vibe --host-requirement studio ...`. An implementation must be created that way: `--run-as vibe` alone is refused, because its clerk
learns from the work app whose commits it gets. Valid values are `jochen` and `vibe`; a
missing or null field means `jochen`, any other value (also `""` or `false`) refuses the start
(exit 2).

- Kinds: `scout`, `review` and `implement`, never one that integrates: `vibe` has no GitHub access. A
  scout without a repository, on a Codex pool: profile `codex-scout` (`codex exec
  --ephemeral --json -s read-only`), after `codex-quota-guard` as the owner. On a Claude pool:
  profile `claude-scout` (`claude -p` with web search and page fetch only, no shell, no files), with
  the pool's token from the starter's store (`agent-auth sync`; a starter without the profile or the
  token refuses the job, `model_ran=false`); its final message is the report, `worker.log` has only
  stderr. Every other run needs a Claude pool and a repository (next point); a Claude scout
  with one gets the same; a scout with a repository on a Codex pool gets no code, and its note says so. Model and effort from `dispatch` as usual (Claude without an effort: `medium`). Any other
  kind (checked before a clerk fetches anything) or a host without the starter refuse the start with
  exit 2 and `model_ran=false`.
- **Runs with a repository** (profile `claude-code`): the starter clones `https://github.com/<repo>` without
  a login (`develop` for django-cast and django-indieweb) and starts Claude
  in it, with file tools and commands in Claude's own sandbox (ops-deploy `agent_run_vibe`). The
  worker's note names the limits and overrides the brief's workspace, tool, review and push rules.
  `scout` and `review` keep only the final message.
- **A private repository's code goes along with the job.** `vibe` has no login for it, so the runner, as the
  owner, fetches the base branch (history and tags) and sends it as a git bundle after the job on
  stdin (`source` in the job is its size); it keeps no copy once the worker is done. The starter takes that only for repositories on
  its list (`private_repos` in ops-control's host_vars) and refuses any other before a model runs.
  Which way a run takes is asked of GitHub without a login at the start (no answer: the private way).
- **An implementation comes back as a bundle** of `impl/<run>`, which `collect` hands over as data:
  `<attempt>/vibe.bundle` and `vibe-bundle.json`, kept for every outcome. After a finished run the
  runner fetches it into a fresh clone of the remote without a checkout, object checks on, only that
  branch; the head must be the reported one. Commits that add a symbolic link or a submodule or touch
  `.github/` are held back (handoff `blocked`, the bundle stays for a look by hand), then the secret
  check runs as for every bundle. The result is a normal stored handoff, and a clerk as `jochen`
  reviews, tests and pushes it. That clerk's closing says the commits are a stranger's: whole diff
  and review first, nothing from the tree runs before, hooks off. Commits carry the runner's git
  author.
- The job goes to the starter on stdin (`<attempt>/vibe-start.json`: attempt id, run name, profile,
  model, effort, brief, for Claude also the token account, with a clone also repository, base branch and
  author); `brief.md` keeps the same brief. It is the run's brief, a note that the
  worker runs as `vibe`, what it can use there and that its final message is the
  report, and the `Clock:` line; no Codex rules, no previous-report pointer (the worker cannot
  read the owner's files).
- The worker's event stream (`--json`) and the starter's messages go to `worker.log`; the
  heartbeat's CPU time comes from `status`. A cancel calls `stop` first (the runner may not signal
  the account's processes), then stops its own process group (sudo and the starter).
- After the exit: `status` (only the answer `unknown`, a job the starter refused before anything
  ran, gives `model_ran=false`), `collect` (an answer of another shape is an error), the message
  written atomically to `report.out`, then `<attempt>/vibe-collected.json` as the proof, and only
  then `cleanup` (workspace and run record gone). `status` and `collect` are tried three times
  (`AGENT_RUN_VIBE_TRIES`, at least 1; `AGENT_RUN_VIBE_RETRY` seconds apart). When the message
  cannot be collected the workspace stays, the attempt counts as ran, an otherwise finished
  attempt ends `failed`, and the report says how to collect the message by hand. When the message came
  back but the starter could not hand over the worker's commits (`bundle` `failed`, for example too
  large), there is no `cleanup` either: the workspace has the only copy. The handoff of a finished run is `blocked`,
  and the report names the workspace, the way to the commits and the `cleanup` for afterwards.
- A runner that died is settled by `deliver` once the starter no longer runs the worker: with
  `vibe-collected.json` the kept `report.out`, else the message collected now (same order as
  above); an unreadable starter, a failed `collect` or an unwritable attempt directory keep the
  attempt pending, and a job the starter never had (refused) is settled with `model_ran=false`.
- Not there for `vibe`: private repositories the starter does not list, the review relay, `agent-run problem` and heavy-slot; checks
  that need local servers, databases, browsers or simulators stay with the clerk.

### Harness problems (`agent-run problem`)

A worker records a problem with the harness itself (runner, review harness or relay, heavy-slot,
sandbox, a tool that fails) when it happens: `agent-run problem "<one line>"`. The Claude brief
(after the load-cap note) and `coordination/rules/codex-common.md` tell the worker so.

- Only in an active attempt: `AGENT_RUN_DIR`/`AGENT_RUN_ATTEMPT` set, `attempt.json` of that
  attempt there, phase `spawned` or `running` and no `result.json` yet. Otherwise exit 2 with
  `no active attempt: …; nothing recorded`.
- The text becomes one line (whitespace collapsed), at most 500 characters, at most 50 problems
  per attempt (exit 2 otherwise). The secret check (`check-secrets`) runs over it: a finding is
  refused with exit 1 and the kind, never the value, and nothing is written.
- Each problem is one JSON line with fsync in `<attempt>/logs/problems.jsonl` (the log directory is
  writable from the Codex sandbox too). The command holds a `flock` on the file across the count,
  the size check and the append (concurrent calls never pass the limits), and a torn last line from
  a cut-off write is closed with a newline first (it shows as a dropped line). Creating the file is
  tried a second time when the first open says that there is no such file: on macOS several
  processes that create one file below a folder descriptor at the same moment can get that answer. A write that fails
  is cut back to the old length under the lock and reported as not recorded (exit 1); if even
  that fails, exit 1 says it may be recorded all the same.
- When the attempt ends, the runner appends `## Runner: harness problems` to the report: the
  problems numbered in the order they were recorded. The file is worker data and is checked again
  (neither `logs` nor the file followed through a link, opened without blocking, only a regular
  file, at most 310,000 bytes read —
  room for every line the command accepts, which refuses a line beyond it —, only `{"text": …}`
  lines, the same length limit and secret check): a line
  that fails is listed as `(line dropped: <why>)` without its text. A line with that heading in the
  worker's own text is rewritten to `## (worker text) …`. An attempt whose runner died is settled
  by `deliver` as `unknown` with the log tail and the same section. The section is part of
  `result.json`, so a repeated delivery sends the identical report.

### Review relay (Codex runs)

No review harness runs inside the Codex sandbox: claude-review-loop and codex-review-loop both
confine their reviewer with an OS sandbox of their own, and the Codex Seatbelt sandbox refuses a
nested one (`sandbox-exec: sandbox_apply: Operation not permitted`, exit 71, also when every path
is writable; `codex sandbox -- sandbox-exec -p '(version 1)(allow default)' /usr/bin/true`
shows it). Opening more paths to the sandbox cannot fix that, and `claude` from the sandbox
revokes the owner's Claude login. So the runner reviews for the worker:

```sh
# inside a Codex run (coordination/rules/codex-common.md tells the worker), committed work only:
$A review --repo <clone> --base <start commit or ref> [--baseline-ref <previous baseline_commit>] \
   [--slice-id <slug> [--continue-after "<reason>"] [--verdicts accepted:1,rejected:2]] \
   [--reviewer claude|codex] [--timeout <s>]
```

- `agent-run review` (in the sandbox) refuses a clone with uncommitted changes, resolves `--base`
  and `HEAD` to commit ids, writes a request to `<attempt>/logs/review-relay/<id>.json` (the
  worker's writable log directory), waits for `<attempt>/relay/<id>/done.json`, prints the
  harness output and exits with the harness's status (0 clean, 1 findings, 2 failure or refused,
  3 lock busy, 4 not converging, 5 round gate). With `--reviewer codex` (the fallback), use
  `--continue-after` from round 3. For a finding-driven third round, supply
  `--verdicts accepted:N --continue-after "#N: <normal-use trigger>"` if the verdict
  has not been recorded. For the other reasons see codex-review-loop SKILL.md,
  "Round gate and verdicts". With `--reviewer claude`, apply the same round rule
  in the caller. In a Claude run it refuses at once and names the direct command.
  Without `<attempt>/relay/ready.json` (no relay: an older
  runner) it gives up after 15 s with exit 2. On its own timeout it only stops waiting: the
  review of those fixed commits may still run and its result still lands there.
- A thread of the runner (started for every Codex attempt, stopped when the worker's group ends)
  serves the requests one at a time. Reviewer, model and effort are fixed:
  `claude` (default; owner, 2026-12-28) runs `codex/skills/claude-review-loop --model
  claude-opus-5-6 --effort high`. `codex` runs `claude/skills/codex-review-loop --model
  gpt-6.3-astra --effort high` on the OpenAI subscription, only when Claude is unavailable and a
  second attempt failed too. Same-family reviews are authorized (owner, 2026-12-20).
  The client checks the running relay's fixed Codex arguments in `ready.json` before submitting.
  After autosync, an attempt started by an older runner needs a new attempt to use the new pin.
  When both are unavailable keep the commits local. Both use
  `--record-baseline`; `codex` also gets `--source-path=<the worker's clone>`, so the Codex session
  transcript names the reviewed checkout rather than only the snapshot's copy (daybook keeps reviews
  of excluded workspaces out of the session store by it). Run directory `<attempt>/relay/<id>/run` and ledger
  `<attempt>/relay/ledger` are the runner's, outside the sandbox's writable paths, so the worker
  cannot edit a verdict. The Claude review runs on the account of pool
  `AGENT_RUN_RELAY_CLAUDE_POOL` (default `claude`, with its token file where readable, as for
  Claude workers; `ANTHROPIC_API_KEY`/`ANTHROPIC_AUTH_TOKEN` are dropped), outside the sandbox,
  so its login is refreshed normally.
- The runner never runs git in the worker's clone (its configuration is the worker's to write:
  `core.fsmonitor`, filters or hooks there would run outside the sandbox). It fetches the clone's
  `HEAD`, branches and remote-tracking refs into a runner-owned snapshot repository
  (`<attempt>/relay/snap/<hash>`; `git fetch` runs upload-pack, which executes nothing from the
  source repository's configuration), checks out `base` there and puts `head`'s tree in place as
  the uncommitted change, and runs the harness on the snapshot. Baselines of earlier rounds live
  in that snapshot, so `--baseline-ref` takes only a previous round's `baseline_commit`.
- The request is worker data and checked, never passed through: only the known fields
  (`reviewer`, `repo`, `base`, `head`, `baseline_ref`, `slice_id`, `continue_after`,
  `verdicts`). Each of the last two takes one line of 1 to 300 printable characters,
  only with `slice_id`. `verdicts` also requires the Codex reviewer. `repo` a clone inside
  `~/workspaces/ws-<name>` with a `.git` directory and a path of plain characters; SHA-1 commit
  ids only (the snapshot is a SHA-1 repository); `baseline_ref` only a baseline an earlier round
  of this attempt recorded for that repo; at most 40 requests per attempt. The relay reads each
  request once, relative to the queue directory (opened without following a link), as a regular
  file of at most 4 KiB actually read (`O_NOFOLLOW|O_NONBLOCK`, so a link, FIFO or directory is
  refused without stalling the queue), and keeps only the checked values (`request.json`);
  nothing else the worker wrote is kept in the results. A refused
  request gets `REFUSED`, exit 2 and the reason. No context files: both harnesses treat context
  as the caller's trusted scope, which the author of the change must not set for this gate.
- A running review's process group is recorded in `<attempt>/relay/child.json`; `deliver` does
  not settle an attempt whose runner is gone while that group still runs. (The harnesses start
  their reviewer in a session of their own and end it at their review deadline; a harness killed
  by force can leave its reviewer running past that, untracked.)
- After the worker exits, the runner appends `## Runner review relay` to the report (a line with
  that heading in the worker's own text is rewritten to `## (worker text) ...`; values are
  reduced to plain characters): per round, in the order the runner ran them, reviewer and fixed
  arguments, exit, state, repo, base, head, `full` or `since <baseline>`, the recorded
  `baseline`, the harness's `reviewed tree` (`= head tree` or `NOT the head tree`) and `scope
  limits` (skipped, truncated, redacted or excluded paths). It is information, not an
  attestation: the worker can read the runner's work-app token, so the report is a channel it can
  also write. A clerk taking over a stored bundle still runs its own review gate.

### Implementation runs (`kind=implement`)

The provider-neutral brief gets a closing after the work app selects a provider. All implementers
work in one fresh clone at `~/workspaces/ws-<name>/<repo>`, commit on `impl/<name>` and leave it clean.

- **Codex with `integrates=true`** holds the repository lock. After the relay review it fetches,
  rebases, runs the local gate, runs `check-push-remote`, pushes the integration branch only and
  verifies it with `git ls-remote`. When the brief authorizes a deploy, it runs the ops-control
  dry run and deploy within the allowed window and locks, and verifies live.
- **Claude implementations and legacy `integrates=false` runs** hand off their local branch.
- If a guarded Codex push fails, the worker reports the command, error and status, and ends its
  final message with `PUSH_FAILED <full head SHA> <nonzero exit code>`. This requests a fallback.
  The runner checks the actual branch head against freshly fetched remote refs.
- If a required local check cannot run in the sandbox, keep the clone and report the path, branch,
  SHA and exact blocked command. The coordinator can assign a `brief-kind: code` or authorized
  `deploy` continuation with `--repo owner/name --integrates` to a worker that can run the check.
  That worker fetches the reported local branch into a fresh checkout, verifies the SHA, then
  follows the normal gate and delivers. The coordinator verifies the integration and releases
  the original implementation with `work run release <job> --reason "merged <full sha>"`.

After the worker exits:

- The runner checks the fetch origin of every checkout directly under the workspace, including
  the one named for the repository. Exactly one must match the assigned host, owner and repository.
  GitHub's SSH and HTTPS spellings and Git's `insteadOf` expansion are supported. On other hosts the URL must be spelled alike. An unreadable origin,
  duplicate matches, or a workspace containing only foreign clones blocks the handoff.
- With no clone, the runner sends `handoff=none`. If the implementation branch is missing or
  has no commits beyond its base, release requires a clean working tree and proof that known
  remote-tracking refs reach every commit on HEAD (including detached HEAD) and all local branches.
  Local commits produce a `blocked` handoff with the clone path and a recoverable SHA.
  Uncommitted changes and failed Git checks also block release.
- With the implementation branch present, the runner fetches origin and checks whether the
  integration branch already contains its head. For direct runs it uses the remote's default
  branch (`develop` for django-cast and django-indieweb, or the run's `base_branch` where given).
  It releases a clean published checkout with `handoff=none`, including when the remote received
  the push despite a lost response. An unpublished direct run stays `blocked` unless its clean
  checkout has a head matching the failed-push report. No bundle is uploaded for a blocked run.
- For a local or eligible fallback handoff, the base is the merge base with the integration
  branch (legacy handoffs without a declared branch use the closest of origin/HEAD, main, master
  and develop). For each commit in the bundle, including intermediate commits, the secret check
  compares the commit to that base and scans added or changed lines in text and binary files.
  PEM headers ending a line give context to changed key material. The check also covers
  commit messages and the names of new or modified files. A finding blocks the handoff (no upload,
  kind and place in the reason, never the value). Then `git bundle create`, size limit 50 MB,
  upload (`handoff_state=pending`), download from the work app into a fresh bare clone of the
  remote, `git bundle verify` + fetch, and only when the head arrives intact
  `finish(handoff={"kind":"bundle","fetched_head":...})` (→ `stored`).
  A read error or early EOF with a known response length discards the partial download and
  retries within the delivery deadline. With no response length, the digest still decides
  whether the bytes match. If the download remains interrupted, the fresh clone fails
  (network, timeout), or a restored work app answers 404 (attempt or bundle unknown; the bundle
  is uploaded again), the spool stays pending for `deliver`. Other spools proceed. A token or proxy
  error (as for `finish`, above) keeps it pending too, without a time limit. After 6 h
  from the first of the other failures (`AGENT_RUN_PROOF_GIVE_UP`, seconds),
  the handoff is settled as `blocked` with the last reason, so the attempt ends and frees
  its slot. Only a proof that ran and did not give the head blocks the handoff at once. A failed or cancelled run
  sends no handoff; its report names where the commits stay.

### Clerks (`kind=clerk`)

The start (server) moves the parent's handoff to `integrating` and reserves the reviewer. The
runner downloads the parent's bundle with the clerk's own attempt (hash checked against
`X-Bundle-Sha256`) to `<attempt>/handoff.bundle` and appends a closing with bundle path,
head/base, the implementer's pool and the reviewer: Claude Opus 5.6 high first, GPT-6.3 Astra high
when Claude is unavailable, for both origins. Missing or incompatible reservations block integration.

The reservation itself is the work app's: `claude-opus-5-6` at high (a Claude clerk: on its own
account; a Codex clerk: on a Claude pool, whose account the relay then uses), or Codex with
`gpt-6.3-astra` at high when no Claude pool has room. The runner takes either as the permission to
review in the order above.

For a coordinated rollout, have the authorized coordinator pause dispatch
(`dispatch_paused`) and drain active clerks and implementations using the relay
before autosync. The scheduler runs every minute. If an updated client refuses a
still-running relay (exit 2), preserve the commits and resume the review in a
new attempt with the updated runner. No review took place on that refusal.
Wait for repos-autosync to update the runner and harness on all eligible hosts and verify
the installed revisions. A running relay keeps its launch arguments until the next start.
An old relay can still use Sol despite an Astra reservation. A new runner refuses a Sol
reservation. Deploy the matching Work App and verify the review model with
`work usage recommend --kind review --implementer-pool codex --task-hours 1 --dry-run --json`.
Resume dispatch only after the versions match. The coordinator clears only its own pause.
Confirm the next clerk's `review` has provider `claude`, model `claude-opus-5-6` and effort `high`
(without room on Claude: `codex`, `gpt-6.3-astra`, `high`).

A clerk running on Codex uses a fresh
clone and requests the review through `agent-run review --reviewer claude` (fallback `--reviewer
codex`). The clerk calls `agent-run intent` before
the push (journal line with fsync, then the work app; if the app does not take it, exit 1: do not
push) and `agent-run integrated` after push and deploy. Only intents the work app accepted count
(the journal gets an `intent_accepted` line after its answer); `integrated` must name one of them,
and that one is checked. At the end the runner checks the intent
with `git merge-base --is-ancestor` in a fresh temporary bare clone (a branch the remote no
longer has does not count) and maps the fixed paths:

| Path | finish |
|---|---|
| pushed; deploy `ok` for a declared target, or no target and nothing deployed | `finished` + `merge_sha` + `deploy_result` (parent → `merged`) |
| no intent / not pushed | `failed`; handoff stays with the clerk (coordinator: restart or release) |
| pushed, deploy missing (also `--deploy none` for a declared target) / `failed` / `unclear`, or a deploy reported for an intent without target | `failed`, intent open → repository stays locked, coordinator decides |

Codex clerks use `<attempt>/logs/journal.jsonl`, inside their sandbox's writable log directory.
Other clerks use `<attempt>/journal.jsonl`. Concurrent journal writers take turns.
If a crash leaves an unfinished line, the next writer
starts a fresh line. Recovery skips malformed lines and reads the complete receipts in order.
State files such as `result.json` are replaced only after all bytes have been written and synced.

A restarted clerk reads the commit and deploy target from each open attempt returned by the
work app. In the start response, each `open_intents[]` entry is a serialized attempt:
`attempt_id` identifies its local journal, `intent.sha` is the full commit ID, and
`intent.deploy_target` is an empty string when no deploy was requested. The journal
supplies the integration branch. With no journal (for example after switching hosts), the
branch is reported as unknown and the runner checks the remote's default branch. A branch
deleted on the remote proves nothing. When all prior intents are pushed and have no deploy
target, it records completion without starting a model. Otherwise the clerk brief lists each
SHA, branch, target and push status. An unreadable open intent fails the attempt before model
launch and leaves the handoff open for reconciliation.

## deliver, resync, gc

If a local `attempt.json` or `result.json` cannot be read or has an invalid format,
`deliver` and `resync` log the run name, attempt ID and filename without file contents.
They leave that attempt and any existing receipt intact and continue with the next attempt.
`deliver` counts it as pending and still checks for assigned work. Repair the file in place
and retry `deliver`. During restore, `resync` reports the number of attempts skipped for
damaged files and exits 1 if any were skipped. Keep dispatch paused and repeat `resync`
after repair.
A missing result is normal for an unfinished attempt. A work-app outage during delivery
(no connection, timeout) still stops the pass. A 5xx answer or one that is no JSON does not: the app may fail on that one
result only. The attempt stays pending, and the rest of the pass, assigned runs included, goes on
with one try per attempt.

- `deliver` (LaunchAgent every 5 min, both hosts): sends every `result.json` without
  `delivered.json` whose runner is gone (a live runner delivers itself; one deliverer per
  attempt via `<attempt>/.deliver.lock`; bundle upload and fetch proof first, resumable), exactly once (a repeat
  `finish` is a server replay; a refusal is recorded in `delivered.json` and logged, except for a
  clerk merge `resync` is restoring: it stays pending until the app accepts a retry or a later
  `resync` finds the attempt ended in the app). An attempt
  without result whose runner (pid **and** start time) is gone **and** whose process group is
  empty is settled (when `ps` gives no answer and the pid exists, `deliver` waits for a later tick):
  before the worker was spawned `failed, model_ran=false`, afterwards
  `unknown` with the log tail and, when the worker had already written it, its final message
  (`report.out`). Attempts in `starting` younger than 10 min are left alone. An
  attempt created before the host's last boot (`sysctl kern.boottime`, `/proc/stat` on Linux;
  `AGENT_RUN_BOOT_TIME` overrides it) is dead for sure: it is settled at once, without the process
  group, relay and starting checks (a pgid reused after the boot kept it pending before), its
  report names the reboot (`host rebooted at …`), and `rebooted.json` in the attempt directory
  marks it for `after-boot`. `deliver` also runs at load (the login), not only every 5 minutes. Then it
  starts up to `AGENT_RUN_SPAWN_MAX` queued runs assigned to this host per tick (default 3),
  even on the host without an active scheduler. Locked runs and runs refused locally in the
  past 10 minutes are skipped without using a slot. If a network error, timeout, 5xx response or incomplete
  list prevents the runner from reading assigned runs, `deliver` repeats the lookup once immediately.
  Each lookup may itself restart once if the list changes. If both lookups fail, assigned runs
  wait for a later tick.
  Before the `finish` of an attempt that a reboot or a signal ended, `deliver` and the runner ask the
  work app whether a cancel was requested that no heartbeat saw; then the attempt ends `cancelled`.
- `after-boot [--dry-run] [--json] [--env-file ~/.config/work/env]` (run by the after-reboot
  LaunchAgent, tools/after-reboot, right after the login): settles dead attempts as `deliver`
  does (without starting anything), then for every attempt marked `rebooted.json` and delivered
  it restarts the run with the coordinator token, the same call as `work run restart` (the work
  app keeps its rules: no active attempt, no final handoff), but only when the run is still
  `unknown` or `failed` and that attempt is still its newest and neither acknowledged nor released
  (what the coordinator already restarted, cancelled, acknowledged or released is left alone), and starts it here
  detached as the coordinator would (`agent-run <name>`; the work app may still block the start,
  e.g. `dispatch_paused` or host placement, and the normal ticks start it later; a run a local runner
  already holds is not started twice). Runs that ran or were started as `vibe` (`run_as`, the `requested_run_as` the runner
  writes before its start call, or the dispatch) are skipped: a bare restart could start them as the
  owner. A run lock still busy after 30 s gives `queued` (restarted, not started here). Each marker is handled once; its outcome goes back into `rebooted.json`:
  `restarted` (and started here), `queued` (restarted, but its run lock stayed busy for 30 s; not
  retried, the after-reboot checklist names it for the coordinator), `refused`, `skipped`.
  `requested` is written before the restart and `restarting` between the restart and the start, so a
  cut-off call or a lost answer starts the run next time without restarting it twice. When the work app
  goes away in between, the outcomes so far are printed and the attempt in hand is `pending`. An attempt from before this version that was cut off before its
  start answer has no `requested_run_as`; its account is unknown and it is skipped. Attempts from before the boot that are not settled and delivered yet
  (the login's `deliver` holds them, the work app is away) are listed as `pending`, and the caller
  tries again.
  A marker of a signal (`signal`, `signal_at`) counts only when the signal came before the last boot
  or before the current console login (`who`; `AGENT_RUN_LOGIN_TIME` overrides it) and ended the
  worker. When the login session goes on for 15 minutes after the signal, somebody ended the runner by
  hand: `deliver` closes the marker (`skipped`) and the coordinator decides. A runner ended by hand in
  the last minutes before a shutdown or logout, or while nobody is logged in at the console, cannot be
  told apart and is restarted; acknowledge the attempt to prevent that, or use `work run cancel`.
  This is the one exception to "nothing restarts by itself": only runs a shutdown, reboot or logout killed.
- `resync` (only in the restore window: the work app refuses it with 409 unless dispatch is paused,
  see work-ledger `docs/runs-restore.md`): for each local attempt of the last 14 days that the server had started, sends the run
  (the run record of the start answer; the server compares only kind and item of a run it still
  has) and the attempt (`running` or `starting`) to `/api/runs/resync`. The answer is
  `{"run", "attempt"}` (201 recreated, 200 the attempt the app already has). When it shows the
  attempt active, or names no attempt state, the restored app lost the result: an ended attempt is delivered again (a
  bundle is uploaded and proven again: the restored app may predate the upload); an attempt the
  restored app has already ended keeps its delivery as it is. Live attempts are re-reported as
  `running`. For an active clerk with a local merge result, resync replays the original
  acknowledged intent before sending the saved finish. This uses the attempt journal, merge SHA
  and deploy target. A missing acknowledgement, conflicting evidence (an acknowledgement of an older
  runner names no deploy target, so several targets proposed before it are ambiguous), a reference to an earlier
  attempt, a refused intent or a refused finish leaves delivery pending and logs the reason. After a lost reply,
  repeat resync during the restore window. Recovery makes no model, Git or deploy calls.
  For every other active clerk (pushed with the deploy open, failed, still running, dead without a result)
  resync records the acknowledged intent from its journal again before any finish, so that the repository is
  locked as before; the coordinator settles it with `work run resolve-intent`. Until that worked, the file
  `restore-intent` in the attempt directory keeps the delivery pending. An intent the coordinator had resolved
  after the backup is open again, too.
  Attempts go oldest first, because the app takes a clerk only after its job. An attempt the app refuses
  (400: the clerk's job or the item is missing; 409: other kind/item, another active attempt, a later attempt
  already stored the handoff) or whose result is not delivered is logged, `resync` prints their number and
  exits 1. The same goes for a bundle that cannot be delivered again: its handoff arrives as `blocked`. A refused
  result counts in every pass, also one refused before the restore. Repeat `resync` on every host as work-ledger
  `docs/runs-restore.md` says: a clerk's job may come from the other host. What stays refused is left for
  the coordinator.
- `gc` removes an attempt only when the timezone-aware `at` in `delivered.json` is more than
  14 days old. Pending attempts stay in the spool. An unreadable receipt, missing or invalid
  timestamp, or future date keeps the attempt and logs its run name and attempt ID to stderr.
  GC skips busy deliveries and rechecks the receipt under the same lock used by delivery and
  resync. Under that lock it moves the attempt out of the spool (`<run>/.gc-<attempt id>`) and
  then deletes it: a path `gc` prints has left the active spool even when the deletion fails;
  such a failure is logged to stderr and a later `gc` deletes the leftover. It also removes
  empty run directories under their run lock, once their last start or refused start
  (`spawn.log`, `blocked.json`) is 14 days old too.
  An expired attempt stays, with the reason in the output, while its runner or worker group still
  runs, when the work app refused its result (`refused` in `delivered.json`), when its files are
  damaged, or when it may hold the only copy of some work: a bundle the work app has not proved, a
  git checkout outside the review snapshots, a loose file under `logs/`, a report the work app took
  only shortened, a final message (`report.out`) that is not in the delivered report, or a review
  snapshot with a branch tip or reviewed commit that no remote branch in `~/projects/<clone name>`
  (`AGENT_RUN_PROJECTS`) contains. That check runs offline. A commit that landed rebased has another id: when
  every unpushed commit of the snapshot has a copy on a remote branch with the same author, author date
  and changed lines, the reason says `pushed only as a rebased copy`, and with
  `AGENT_RUN_GC_REBASED=1` in the environment of `gc` or `deliver` such an attempt goes. Off by
  default: look at `AGENT_RUN_GC_REBASED=1 agent-run gc --dry-run` first. A merge commit, an
  empty commit or a version whose lines were changed before the push still keeps the attempt. A version
  whose lines were only moved within their file before the push does not: that old order is lost.
  A loose file is every non-empty file under `logs/` the runner does not write there itself (it writes
  `problems.jsonl`, the requests `review-relay/<id>.json` and a Codex clerk's `journal.jsonl`): a
  patch or notes, but also a worker's test log or cache. `gc` does not compare it with any
  repository, so it stays even when its change is pushed.
  `gc --dry-run` changes nothing and lists directory, age since the delivery, size and the reason
  something stays; `--days 0` shows everything delivered so far.
- `gc` once a day: with `AGENT_RUN_GC_DAILY=1` in its environment `deliver` runs `gc` after its own
  work when the last one (`.gc.json` in the state directory, also written by a manual `gc`) is 24 hours
  old, and logs one summary line. Off by default; switch it on per host in the `deliver`
  LaunchAgent. A host without the variable never deletes by itself.

## schedule and plan-round

`schedule` (LaunchAgent every minute) does nothing unless the flag `scheduler_host` (default
`studio`) names this host. An expired `scheduler_host` returns scheduling to `studio`.
Under a local lock it creates `merge-<job>` for stored handoffs without a clerk
(brief from `coordination/templates/clerk.md`). Successful direct Codex runs have no stored
handoff. In the same tick it assigns queued
implement/clerk runs that need the other host (`assign`), and spawns `agent-run <name>` detached
for at most 3 queued runs per tick that fit here, skipping runs whose start was blocked here in
the last 10 minutes (blocked runs must not starve the others). Admission, limits (6 implement, 4 clerks, one
integration per repo) and the quota decision are the server's, in `start`.

Both planning commands read each filtered run list through its final page before acting on that
list. If the total changes, the row count disagrees, or a run appears twice, the runner discards
the list and reads it once more from page one. Invalid pages, repeated cursors, or a continuation
after 200 pages stop the command. A later invocation starts fresh.

`plan-round <scout>` creates one implement run per repo of a finished scout with
`integrates=true` so Codex can deliver under the repository lock. For hand-written code or
deploy workers, use `--repo owner/name --integrates` and name the task and checks in the brief.
The provider is chosen at start, so all planned implementation runs reserve the repo and keep
their launch host instead of being moved by capacity-aware placement at start.
Use `brief-kind: code` or `brief-kind: deploy`; for a deploy, name the authorized service,
hosts, windows and restrictions. Use
`--dry-run` to see which runs it would create. A fenced `bundles` block in the run report
takes precedence. Each line contains a repo name, a tab and its bundles in implementation order.
In `ws-<scout>` or `ws-cx-<scout>`, the planner reads `bundles-<scout>.tsv` before
`<scout>.md`. For numbered runs such as `scout250`, the workspace filenames remain
`bundles-round250.tsv` and `scout-round250.md`. Without a workspace file it reads the run
report itself. Markdown accepts the same fenced block, the daily table headed
`Rang | Repo und Ziel` with rows such as `AK1 | podcast · Aufnahme retten`, and the older
bundle table formats. An empty bundle list, duplicate ranks or competing rank tables fail planning.

Numbered rounds retain `impl-r250-<repo>`. Named rounds include the scout name, repo and a
stable digest of both, with room in the 150-character limit for the clerk. Repeating a plan
skips existing names even after completion. The planner also skips `coordination/skip.txt`, the
site's private repos in `AGENT_RUN_SKIP_REPOS` (comma list; environment or
`~/.config/agent-stuff/site.env`; a site file that exists but cannot be read stops the planner)
and repos with an open implement run or unreleased handoff. Native repos (fitness20, podcast, djdesk, plus
the names or globs in `AGENT_RUN_STUDIO_ONLY` from the environment or the private site file
`~/.config/agent-stuff/site.env`) get `host_requirement=studio`.

## import (cutover, Phase 3)

`agent-run import --coord-dir <old directory> --item <fallback item>` reads the old coordination
directory **read-only** and prints a JSON summary (counts per class, kind, state, cleanup, handoff,
ack, unresolved, old processes) plus one `UNRESOLVED <job>: …` line per unresolved case; `--list`
adds the per-job reconciliation list (tab-separated: name, source, class, kind, state, cleanup,
release, handoff, ack, findings). Dry run by default. Rules (plan § 4 Phase 3 step 2):

- evidence in this order: `codex/merged.txt` (→ `finished`, `cleanup=released`, `merged <sha>`,
  handoff `merged`; a short SHA is expanded from `~/projects/<repo>` without fetching) >
  `codex/dropped.txt` (→ `finished`, `released`, `dropped <reason>`) > a non-empty report
  (`.out`; `--apply` guarantees no live process) (→ `finished`, Codex `held`; a report without
  `## Runner closeout` resp. without the end line `exit N` / `atlas run N finished` gets a note) >
  started only (`started.txt`, log, runner file → `unknown`) > never started (not imported, only
  counted);
- `katharina/merge-<job>` of an imported Codex implementation job → clerk run with
  `parent=<job>`, the parent's repository and release; the old clerk of a handoff that stays open
  (bundled, to be stored) becomes worker run `merge-<job>-old` without parent instead (the work app
  allows one clerk per job, and `agent-run schedule` creates the new `merge-<job>` from the stored
  bundle);
- repository from the merged/dropped/parked row, else from the name `cx-r<N>-<repo>` when
  `~/projects/<repo>` exists; owner/name from the clone's origin, else `ephes/<repo>`; such a job
  is `implement`, otherwise `scout` (`scout*`) or `worker`;
- an open Codex handoff (report, parked, neither merged nor dropped) is settled from its clone,
  read-only (`GIT_OPTIONAL_LOCKS=0`): no own commits → handoff `none` (released); a dirty clone, a
  missing branch with local commits (including detached HEAD), a head other than the HANDOFF line or a missing clone → UNRESOLVED
  (also when no recorded clone path is usable and the workspace has an unreadable origin, several matching
  checkouts or only foreign ones);
  otherwise a bundle after the handoff secret check (`blocked` on a finding), rebuilt with the
  one ref `impl/<job>` (the branch the new clerk brief names) in a scratch repository that borrows
  the clone's objects, so the clone itself is not written to. `--proof` also fetches each bundle
  into a fresh clone of the remote (dry run);
- ack only when `acks/<name>` is at least as new as report and log (the old watchdog's rule);
- pool and host from `katharina/logs/accounts.log` and the `atlas run … finished` line; times from
  the files (brief mtime = created, report/log = finished);
- names: an upper-case old name is imported in lower case when that is free; the same name in
  `codex/` and `katharina/` is UNRESOLVED.

`--apply` (coordinator token from `~/.config/work/env`, `--env-file`) refuses while any case is
UNRESOLVED or an old run process (`run.sh`, `atlas-run.sh`, `feeder/autoround/automerge.sh`,
`codex exec`) is alive on any of `--hosts` (default `studio,atlas`; an unreadable host counts as
busy). It reads the fallback item, sets the flag `cutover_at` (a second run keeps an active one and replaces an expired one; a token
without coordinator scope stops here), imports through `POST /api/runs/import` (work-ledger
`docs/runs-api.md`; parents before clerks; the attempt id is `uuid5(name)`, so the import is
idempotent by name), uploads every open handoff's bundle, downloads it again, proves it by a fetch
into a fresh clone of the remote and marks it `stored` (`/api/runs/<job>/import-proof`), and sets
`account_override=claude` until `katharina/account.main` when that epoch is in the future (plan
step 3). Exit 1 when a proof failed (handoff stays `pending`; run it again) or a run conflicted.

Reference run (copy of the live directory, 2026-12-02 17:39): 4578 jobs, 4501 importable, 0
unresolved; numbers per class in `coordination/CUTOVER.md`. `tests/e2e_import.py` imports a copy
into a local dev work app twice (second run only replays) and probes the rollback.

## rollback-handoff (rollback window)

`agent-run rollback-handoff <job>... --coord-dir <old directory> [--ws-base ~/workspaces]
[--apply]` hands an implementation run whose handoff is `stored` back to the old automerge:
download the bundle (hash and head checked), a fresh clone of the remote at
`<ws-base>/ws-cx-<job>/<repo>` with the bundle's head on `codex-q/<job>`, `codex/<job>.md` (the
run's brief), `codex/<job>.out` (its report plus `## Runner closeout` with HANDOFF/CLONE lines) and,
last, the `codex/parked.txt` line. It refuses when the job is already parked, merged or dropped,
or existing files conflict. After an interruption, repeat the same command with the same paths.
It reuses a clone marked for that verified bundle attempt and workspace, checks its origin, local refs
(branches, stash, tags) and clean checkout, then fills in missing files. The report comes from the bundle's
attempt. An unmarked clone (including one left by an older version) requires manual inspection.
Nothing in the work app changes. Dry run by default.

## Local state

`~/.local/state/agent-run/<name>/<attempt_id>/`: `attempt.json`, `brief.md`, `worker.log`,
`report.out`, `result.json`, `delivered.json`, `journal.jsonl` (for Codex clerks
`logs/journal.jsonl`), `handoff.bundle`,
`logs/` (Codex `__L__`; `logs/review-relay/` holds review requests), `relay/` (review relay:
results, snapshot repositories, ledger), `shim/` (atlas). 0700/0600. disk-hygiene measures this directory.

## Deviations from the plan (documented)

- Bundles are stored in the work-app database (server decision, see `docs/runs-api.md`).
- The runner does not send the usable pools: the server narrows pools per host
  (`RUNS_HOST_POOLS`).
- Children a worker leaves behind get 5 minutes after the worker exits, then the group is stopped
  (otherwise a forgotten background server would keep the attempt open for ever).
- `plan-round` reads the bundle list from the scout report or its workspace; the old scout
  template stays unchanged until the cutover.
- The import of the old directory is a server endpoint (`POST /api/runs/import`, coordinator
  only), not a series of `create`/`start`/`finish` calls: those cannot record ended runs with
  their original times, releases and acknowledgements. An imported open handoff gets its bundle
  through the normal upload (the coordinator may upload to the ended imported attempt) and the
  fetch proof through `import-proof`.
- The import's fallback item is explicit (`--item`), so imported runs without an item do not land
  on a working item; the runbook creates `coord-import-2026-12`.

## Tests

```sh
cd tools/agent-run && python3 -B -m unittest discover -s tests -t .
```

The tests run the real CLI against an in-memory fake of the runs API (`tests/fake_server.py`)
with fake `claude`/`codex` binaries and local bare git remotes.

Before the local handoff test, run
`just test tests/test_runs_handoff.py -k codex_made_bundle_gets_a_claude_reviewer`
in the matching work-ledger checkout. This checks the actual reservation, including high
effort. Keep the older Sol pool defaults in the local setup to exercise the admission
override. A scripted merge alone does not verify reviewer selection.

`tests/e2e_local.py` (not part of the unit run) drives the real CLI against a **local** dev
instance of the work app started from a work-ledger checkout (SQLite in a scratch directory under
`$TMPDIR`, a free loopback port, seeded pools, item and tokens; never the live app): a worker run
create → start → running → finish → ack (`--real-claude`: a one-line `claude -p` on the
main `claude` pool, with `~/.config/claude-main/oauth-token` where present), a local-handoff implementation run with a bundle, the `schedule`
tick creating and spawning its clerk, a scripted clerk that fetches the bundle the runner
downloaded from the work app, records intent, pushes and reports `integrated` (parent → merged),
and a worker whose result is spooled while the app is stopped and delivered once after the
restart.

```sh
TMPDIR=<scratch> python3 tests/e2e_local.py --work-ledger <work-ledger worktree> [--real-claude]
TMPDIR=<scratch> python3 tests/e2e_local.py --work-ledger <work-ledger worktree> --real-vibe
```

`--real-vibe` runs only one scenario: a real read-only Codex scout as `vibe` through the installed
starter (`--run-as vibe`); it checks that the worker runs as `vibe` in
`/Users/vibe/workspaces/ws-<run>-<attempt8>`, cannot list the owner's home, that the report comes
back through `collect` and that `cleanup` removed the run record. The unit tests use
`tests/fake_starter.py` (same verbs, no root; `AGENT_RUN_VIBE_STARTER`, `AGENT_RUN_VIBE_SUDO=""`).

LaunchAgent templates for `deliver` and `schedule` are in the chezmoi source; they were ignored (not
installed) until the cutover and run on studio and atlas since 2026-12-03.
