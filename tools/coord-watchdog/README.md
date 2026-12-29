# coord-watchdog

Deterministic checker for the coordination pipeline in
`~/workspaces/ws-work-planning/coordination`. Python 3 stdlib only; no LLM in
the normal path.

The coordinator session (Claude desktop app, `~/projects/matters`) stalls
silently now and then: a long turn, a question to the owner, a compaction. Its
scheduled checks fire only while it is idle, so nobody notices and the
pipeline idles. A launchd agent on the Studio runs this tool every 5 minutes;
it checks the pipeline and escalates each finding once.

```sh
tools/coord-watchdog/bin/coord-watchdog                 # one cycle (same as `check`)
tools/coord-watchdog/bin/coord-watchdog check -v        # also print info lines
tools/coord-watchdog/bin/coord-watchdog check --dry-run -v   # look only: no state, no escalation
tools/coord-watchdog/bin/coord-watchdog check --json
tools/coord-watchdog/bin/coord-watchdog restart-feeder  # the diagnosis run's only fix (see below)
```

Output: one tab-separated line per finding, `key<TAB>kind<TAB>detail`
(`-v` adds `# info` lines). Exit 0 no findings, 1 findings, 2 bad
configuration or unreadable/invalid state, 3 another check holds the lock.

## Checks

| Key | Kind | Finding when |
|-----|------|--------------|
| `feeder-dead` | `feeder-dead` | `codex/feeder.lock` names no live `feeder.sh` process and neither `codex/stop.flag` nor `codex/autoround.off` exists (those mark a deliberate pause) |
| `codex-queue-stalled` | `codex-queue-stalled` | `codex/queue.txt` has entries, the feeder runs, `codex/started.txt` has not changed for `QUEUE_STALL_MIN` and the last `feeder.log` line is not "quota guard refused" |
| `automerge-off` | `automerge-off-old` | `katharina/automerge.off` is older than `AUTOMERGE_OFF_MAX_MIN` |
| `stuck:<name>` | `worker-stuck` | a `katharina/run.sh <name>` process lives, and for `STUCK_MIN` neither `logs/<name>.log` nor `<name>.out` changed size nor did its process tree use `CPU_PROGRESS_SEC` of CPU; for a `katharina/atlas-run.sh <name>` process the same signals are read on atlas (see below) |
| `unacked:<name>` | `report-unacked` | `katharina/<name>.out` is finished (no `run.sh <name>` process) for more than `ACK_MIN` and `acks/<name>` is missing or older than the report |
| `usage-stale` | `usage-stale` | `work usage status --max-age USAGE_MAX_AGE --provider P` exits 2 for a provider in `USAGE_PROVIDERS` |
| `usage-check` | `usage-check-failed` | that command fails otherwise (API down, no token) |
| `heartbeat` | `heartbeat-stale` | `coordinator.heartbeat` is missing or older than `HEARTBEAT_MIN` |
| `load` | `load-high` | more than `LOAD_THRESHOLD` CPUs were busy in every cycle for `LOAD_SUSTAIN_MIN` (`load1` of `heavy-slot --status --json`, the measure of its load gate, not the load average, which also counts waiting threads); an unreadable value never opens the finding but keeps an open one open |
| `stopped-waiter:<pid>` | `waiter-stopped` | work-app mode: a heavy-slot waiter stayed stopped (`ps` state T, `stopped_waiters` of `heavy-slot --status --json`) for `STOPPED_WAITER_MIN`; since when is this watchdog's own observation, so the hour starts at the first cycle that sees it stopped; a status without the list (unreadable, or `ps` gave heavy-slot no answer) opens nothing and keeps an open finding open; the secondary host reports it too (only it can see its own waiters) |
| `agent-auth:<login>:warn` | `auth-expiring` | every `AUTH_CHECK_MIN` (one reading stands until the next), and in every cycle while a login is broken: `agent-auth check --json` (tools/agent-auth) reports a warning for that login of this host: a token that expires within 30 days, a Claude account without a token file (keychain login only), a Codex login not refreshed for 14 days or on an API key; on every host, also the secondary (only it can read its own logins) |
| `agent-auth:<login>:crit` | `auth-broken` | the same reading reports that login broken: expired token, token file with a wrong mode or content, no login at all, Codex `auth.json` missing or its login refused by the account, or (`claude-program`) `claude --version` does not answer |
| `agent-auth-check` | `auth-check-failed` | `agent-auth check` did not answer with its JSON |
| `rebooted` | `host-rebooted` | work-app mode, only on `COORDINATOR_HOST` (studio), also as the secondary: this host booted (`sysctl kern.boottime`) after the coordinator's last work-app heartbeat. The coordinator's 30-minute check is a job of its Claude Desktop session and did not survive the reboot; the notification asks for the skill `coordinator-start`. An owner step like the logins: told at once, no diagnosis run; resolved by the coordinator's first heartbeat after the boot |
| `coord:<topic>` | `coord-stale` | work-app mode, primary only: a topic coordination's `coord-<topic>` sign of life is older than `COORD_STALE_MIN` (registered: the heartbeat of its current version; unregistered: up to `COORD_FORGET_DAYS`), see *Work-app mode*. No diagnosis run; a local Happy session is nudged first (see *Nudging a silent coordination*), any other is told at once; resolved by the next fresh heartbeat |
| `happy` | `happy-down` | work-app mode, on every host for its own daemon: `/v0/health` of this user's Happy Agent has not answered (or said 503) for `HAPPY_DOWN_MIN`; the detail names since when and for how long. Not checked where `~/.happy/agent` is missing. The watchdog never starts the daemon; told once in the work app, no diagnosis run |
| `swap` | `swap-high` | swap in use (`sysctl -n vm.swapusage`) stayed above `SWAP_THRESHOLD_GB` for `SWAP_SUSTAIN_MIN`; an unreadable value never opens the finding but keeps an open one open (a failed read is no recovery) |

Notes:

- A headless `claude -p` writes its log (stderr) and `.out` (final message)
  only at the end, so both stay empty for the whole run. Growth alone would
  flag every worker after an hour; the CPU time of the worker's process tree
  (the `claude` process, its tool shells, test runs, review loops) is the
  second progress signal: `ps -S` (exited children folded into their
  parent), and only increases against the previous cycle are added up, so a
  tree total that drops when a child exits does not hide later work. A worker
  that only waits on a remote command (a
  long ssh deploy) for an hour can be reported; the diagnosis run looks at it.
- Katharina workers are `bash [.../]run.sh <name>` processes whose brief
  `katharina/<name>.md` exists (and no `codex/<name>.md`). Deferred starts
  (`bash -c 'until ...; ./run.sh x'`) do not count.
- Workers on atlas: `katharina/atlas-run.sh <name>` starts `run.sh <name>`
  on atlas and only waits on the Studio (`ssh atlas pgrep` every minute, no
  CPU, local log and `.out` copied back at the end), so the local signals
  would flag every atlas worker after an hour (two false alarms on
  2026-12-02). For these wrappers the check makes one ssh call per cycle
  (`ATLAS_SSH bash -s`, the script on stdin, so atlas' login shell does not
  matter): the process table on atlas and the sizes of
  `<ATLAS_COORD_DIR>/katharina/logs/<name>.log` and `<name>.out`. Progress is
  then the CPU of the `run.sh <name>` tree on atlas and the growth of those
  files; a new `run.sh` process on atlas counts as progress. When the call
  fails (atlas down, timeout) the last snapshot is kept, so an unreadable
  atlas reports a worker only after `STUCK_MIN` without seen progress, with
  "atlas unreadable" in the detail. A wrapper whose `run.sh` is gone on atlas
  gets no new progress and is reported after `STUCK_MIN` ("no run.sh process
  on atlas"). No ssh call is made when no atlas wrapper runs.
- Acknowledgement: the coordinator touches `coordination/acks/<name>` after it
  has handled `katharina/<name>.out` (merge clerk reports `merge-*.out`
  included). Reports finished before the watchdog's first cycle (`since` in
  the state) are ignored, so installing it does not flag the archive. A rerun
  of the same name needs a new touch.
- The coordinator touches `coordination/coordinator.heartbeat` on every
  periodic check (`coordinator-start`). The watchdog never reads session
  transcripts.
- Codex usage is not checked by default (`USAGE_PROVIDERS=claude`): Codex is
  off under the owner's Anthropic-only rule of 2026-11-17, and its old
  "Weekly · all models" reading would always be stale. Set
  `CW_USAGE_PROVIDERS=claude,codex` (or empty for all) when Codex runs again.

## Escalation

Per finding, deduplicated in `state.json`; a finding that disappears is
resolved and its state dropped (a recurrence is a new episode).

1. **(a) Message into the coordinator session**, when the finding is new and
   `MESSAGE_CMD` is set (the message is appended as its last argument). The
   Claude desktop app has no non-interactive CLI to post into a running
   session (checked 2026-11-17: `claude` 2.1.326 offers only background
   sessions of its own, `attach`/`logs`/`stop`), so this stage is empty by
   default and skipped.
2. **(b) One bounded diagnosis run**, once the finding has persisted for
   `ESCALATE_MIN`: a headless `claude -p --permission-mode auto --model
   DIAG_MODEL` with the brief `diag-brief.md` (findings filled in), on the
   same account `katharina/run.sh` would use (`katharina/account.main`
   holding a future epoch: the main account; otherwise
   `CLAUDE_CONFIG_DIR=~/.claude-katharina`; that account's long-lived token
   from `~/.config/claude-main/oauth-token` or
   `~/.config/claude-katharina/oauth-token` where stored, see `tools/agent-auth`;
   then without inherited `ANTHROPIC_*` or `CLAUDE_CODE_USE_*` variables, and
   Claude's output is held in memory and written to `summary.md` and
   `claude.log` only with the token replaced by `<redacted>`),
   started from `~/workspaces` and
   killed (process group) after `DIAG_TIMEOUT_MIN`. It diagnoses read-only
   and may make one fix only: restart a dead feeder through
   `coord-watchdog restart-feeder`, which checks again that no feeder runs
   and neither `stop.flag` nor `autoround.off` exists, then starts
   `./feeder.sh >> feeder.log` with `FEEDER_ENV` (`BACKLOG_MAX=20
   BACKLOG_HOURS=48`, as documented in `coordinator-start`) in its own
   session, so the diagnosis run's timeout kill does not take the feeder
   along, and waits up to 15 seconds for its "feeder started" line (exit 0
   started, 1 refused, 2 no start line).
   It never starts or stops workers, edits flags, queue or briefs, touches the
   heartbeat or acks, answers owner requests or records ledger stages. Its
   final message, a German summary, lands in
   `watchdog/diag-<stamp>/summary.md` (`brief.md`, `claude.log`,
   `status.json`, `supervisor.log` beside it). One run per finding, at most
   one at a time, and at most one start per `DIAG_MIN_INTERVAL_MIN`. A
   finished run is closed out (stage c) before a new run may start.
3. **(c) Owner notification**, once per finding: when its diagnosis run has
   finished (with the summary and whether the findings are still open), or
   right away when no run was possible (`DIAG_ENABLED=0`, start failed, or
   rate-limited) or useful: the `agent-auth*` findings skip stage (b) (only
   the owner can create a token) and are sent in the first cycle that sees
   them, one note per login; a warning that turns critical is a new finding
   and is sent again. It goes to:
   - `watchdog/notifications.log` (always);
   - a note on the work-app item `NOTIFY_WORK_ITEM` (`coord-watchdog`), which
     the owner sees in the work app (`work` loads its token from `~/.config/work/env`). A
     note above 1500 characters loses its middle, not the diagnosis and path at its end
     (`notifications.log` has all of it). A note the work app did not take waits in the
     `outbox` of `state.json`: it is sent in the next cycle that can read the work app, marked
     "verspätet" with its original time, and after another failure once an hour. As for the
     daily duties, delivery is at least once.
   - Telegram, only for a registered coordination that stays silent (`coord-stale`, once nudging
     cannot help or did not), the Stamm once it has been silent for `COORD_STALE_MIN`, and a broken login (`auth-broken`), once per finding. `TELEGRAM_CMD`
     gets the text on standard input; everything new in one cycle is one message. It holds the topic
     or login name, the host and fixed words, nothing from a model or a log. A failed send is tried again after
     an hour while the finding is open. Each try is a `telegram rc=…` line in `watchdog.log`.

On a full disk: a log that cannot be written stops nothing (a missing `notifications.log` line follows from the
`outbox`). Everything that is sent or started is first marked in `state.json`. When that cannot be saved, the cycle
stops there and sends nothing more, because the next one would not know of it and send everything again every 5
minutes. When only the result of a try cannot be saved, the next try follows after an hour. Such a cycle exits 2 and
puts `state=unwritable` into the note of its heartbeat `watchdog-<host>` (page "System" of the work app); no other
message reports it.

## Nudging a silent coordination

In work-app mode, while `coord:<topic>` is open and the register names a Happy session of this user on this
host as the lead, the watchdog sends it `coordinator-start <topic>` (`wake_happy` of
[`tools/after-reboot`](../after-reboot/README.md), over Happy's local socket): at once, then every
`COORD_NUDGE_MIN`; from the third attempt on the gap doubles, up to 4 hours. It stops with the next
sign of life. Every attempt has its own message ID (one whose answer was lost is repeated under the
same), and is a `nudge coord:<topic> attempt N` line in `watchdog.log`; a busy or unreachable session is
looked at again every cycle and logged once.

Only an idle session with an empty composer gets a message. The owner is told (note and Telegram):

- at once when no nudge can help: an open question, a draft in the composer, an archived or unknown
  session, another client than Happy, another host or user;
- after two intervals (one hour) when two nudges brought no sign of life, or when the session stayed
  busy or the daemon unreachable that long. Nudging goes on.

An unregistered topic is noted in the work app but never nudged or sent to Telegram: its session may
have ended for good. While the register cannot be read, nobody is nudged. Leads on another host than
the primary watchdog's are not nudged.

## Work-app mode (from the coordination cutover)

The host switch `~/.config/coordination/source` (plan `coord-state-work-app`; `COORD_SOURCE_FILE`
overrides the path, setting `SOURCE` overrides the file) decides what a cycle reads. Missing or
`file`: the checks above on the directory (until the cutover, and again after a rollback). `workapp`:

- everything about runs comes from the work app (`work flag list`, `work heartbeats`,
  `work run list --unacknowledged --since …`, `work run list --active`): a finished attempt not
  acknowledged after `ACK_MIN` (`report-unacked`, attempt-exact), a run that ended `unknown`
  (`run-unknown`), an active attempt without heartbeat for `HUNG_HEARTBEAT_MIN` or with unchanged
  progress for `HUNG_PROGRESS_MIN` (`worker-stuck`), the coordinator's work-app heartbeat
  (`COORDINATOR_AGENT`, older than `HEARTBEAT_MIN` → `heartbeat-stale`). Only runs that ended after
  the first work-app cycle on this host count (imported runs are history); an unreadable work app
  is `workapp-unreachable`. A cycle that cannot read it keeps the open findings from the work app
  as they are (`report-unacked`, `run-unknown`, `worker-stuck`, `heartbeat-stale`, `primary-stale`
  and `coord-stale`): a failed read resolves nothing and starts no new episode. An open
  `usage-stale` likewise survives a cycle in which no provider's usage could be read (`usage-check`).
  `workapp-unreachable` itself stays open until the reads have been good for `ESCALATE_MIN`, so an
  unsteady work app is reported too; it escalates only in a cycle whose read failed, so a short
  outage that is over is not reported;
- every topic coordination (agent-stuff `coordinator-start <topic>`, work-ledger
  `docs/design-coordinations-life.md`): `work coord list` (and `--archived`) and the `coord-<topic>`
  heartbeats. A registered coordination with a lead whose sign of life (the heartbeat admitted with
  its current version) is older than `COORD_STALE_MIN`, or missing while the coordination last
  changed (registration, handover) longer ago than that, is `coord-stale` (key `coord:<topic>`); so
  is an unregistered `coord-<topic>` heartbeat between `COORD_STALE_MIN` and `COORD_FORGET_DAYS`
  old. A coordination without a lead (the Stamm covers it), an archived one and the Stamm's register key
  (`STAMM_TOPIC`, `stamm`, judged by the `coordinator` heartbeat) are left out; `agenten` is an ordinary
  topic. `coord-stale` is an owner
  step like `host-rebooted`: one notification "Koordination ohne Lebenszeichen" per finding, for a
  local Happy session only after nudging failed, no diagnosis run (the Stamm
  offers the takeover, the owner confirms it). A register that cannot be read (a transient failure, or
  an older `work` checkout without `coord`) keeps the last readable cycle's members (`coord_known` in
  the state, archived ones included) and their open `coord-stale` findings, and judges only the
  other heartbeat rows, with an info line, never `workapp-unreachable`; a host that never read the
  register judges every row. A work-app outage keeps the open `coord-stale` findings unless
  `COORD_STALE_MIN` is 0. Only the primary reports it;
- usage, load and swap as in file mode; no feeder, queue or automerge checks;
- it runs on studio and atlas and writes its own heartbeat `watchdog-<host>` every cycle, with the
  host's capacity in the note: `findings N load1=<busy CPUs> cores=<n> slots=<n> held=<n>
  held_above=<n> waiting=<n> waiting_exclusive=<n> stopped=<n> max_load=<x>` (from `heavy-slot --status --json`,
  `HEAVY_SLOT_BIN`, read once per cycle; without it only `cores`, and the work app takes the capacity as unknown).
  `state=unwritable` after the findings: this cycle could not save its state and stopped sending. `waiting` leaves
  waiters out that are stopped (`kill -STOP`, Ctrl-Z): they ask for no slot while stopped, and
  `stopped` counts them (sent only when the status has a number there). `waiting_exclusive` is the
  part of `waiting` that asks for the exclusive place (`heavy-slot --exclusive`); the work app counts
  these as one waiter at most. `held` counts every real holder; `held_above` is the part of it that holds a
  slot above the current count (a command admitted before the count was lowered), so `held`
  above `slots` explains itself. `held_above` is a diagnosis for the reader of the heartbeat: the work app does not use it,
  and it is only sent when the heavy-slot status has the field. The work app reads the other
  tokens to place runs with host `any` on the less
  loaded host and to stop new starts on an overloaded one (work-ledger `docs/runs-api.md`, "Host
  placement"); the heartbeat is the only transport, so the watchdog must run on every execution
  host. Primary rule: the host named by flag `watchdog_primary` (default `studio`) is the primary.
  When the flag expires, `studio` resumes the primary role.
  The secondary drops its other findings when it can read the work app and the primary's
  `watchdog-<host>` heartbeat is at most `PRIMARY_STALE_MIN` old; when that heartbeat is older or
  missing it reports `primary-stale` plus its own findings, and when the work app cannot be read,
  `workapp-unreachable` plus its own findings. Its own stopped heavy-slot waiters
  (`waiter-stopped`), logins and Happy daemon each host reports in every case: only it can see them;
- state in `~/.local/state/coord-watchdog/` (not in the frozen directory); the diagnosis run reads
  `diag-brief-workapp.md` (read-only diagnosis through `work run show` and `agent-run status`) and
  may not restart anything; `restart-feeder` refuses.

## Daily duties

After the check has released its lock and saved its state (not with `--dry-run`) a cycle on
`DAILY_HOST` (studio; one fixed host, so no duty runs twice and no work-app answer decides who runs
them) runs two jobs once a day each (`PROBLEMS_INTERVAL_MIN`, `LOCK_AUDIT_INTERVAL_MIN`; `0`
disables one), under their own lock `daily.lock` and with their own state `daily.json`, in a
detached child (`coord-watchdog daily`, output in `daily.log`; `DAILY_DETACH=0` runs them inline),
so the check process ends at once and a slow audit never makes launchd skip an interval (a child
that finds `daily.lock` held does nothing). A duty that fails (an unreadable or malformed work-app
answer, an incomplete audit) keeps its previous state (cursor, known findings), is logged and is
due again an hour later; the other duty still runs. Both report only what is new, through stage
(c): `notifications.log` and notes on
`NOTIFY_WORK_ITEM`, split into several notes when long. A finished duty commits its result and
queues its notes in an outbox; `daily.json` is saved before anything is sent. Each note goes to
two destinations, tried independently and marked done when they worked: `notifications.log` and
the work-app note (done at once when `NOTIFY_WORK_ITEM` is empty). A note leaves the outbox when
both are done; the state is saved before and after every note, and a note that is left waits an hour (its
own retry time: a new note is tried at once).
So neither an unwritable log nor a work-app outage loses a note or holds back another one.
Delivery is at least once: a destination whose success cannot be confirmed and saved (a crash or
a failed save right after it, a `work note` that timed out after the work app took it) gets the
note again, an hour later.

- **Harness problems** (work-app mode only). Workers record harness problems with `agent-run
  problem`; the runner puts them into the report under `## Runner: harness problems`. The job
  lists all runs (`work run list`, a few seconds; `--since` filters by creation and would miss a
  new attempt of an older run). It calls `work run show` when the latest attempt finished within
  the window and is unread, or while it is active because a previous attempt may have finished
  since the last check. Only finished attempts within the window that are absent from the cursor
  contribute to the summary. The job groups the lines by text (case and spacing ignored) and sends
  `<count>x <text> (runs: …)`, most frequent first. The cursor is the set of attempt ids already
  read (state `harness_problems`, pruned below the floor; the floor is the first run's time minus
  one interval, later at most `PROBLEMS_LOOKBACK_DAYS` before the last successful run, so a report
  delivered late is still read once and a retry never narrows the window). A run without new reports sends nothing. A line with a secret-check finding
  (agent-run's `secretscan`, the runner's own check) or a work-app `[REDACTED:…]` marker is not
  passed on, only counted; without the secret check no line is passed on. When the work app cannot
  be read the cursor stays and the job tries again an hour later.
- **Lock audit** ([`tools/lock-audit`](../lock-audit/README.md)). `lock-audit --json` over
  `LOCK_AUDIT_PATHS` and `LOCK_AUDIT_MORE_PATHS` (missing paths are skipped and named in `watchdog.log`) with
  `LOCK_AUDIT_EXCLUDE` and the allowlist `LOCK_AUDIT_ALLOWLIST` (when the file exists). One line per package version with an advisory
  not reported before: lockfile, package, version, group, number of new advisories, highest
  severity, the highest fixed version reported ("höchster Fix", a hint rather than a proven
  upgrade target: an advisory's ranges can reopen; plus how many advisories have no fix) and the
  ids. A finding is keyed by lockfile, package, version and advisory, so the same advisory in a
  second version of a package is new. The known findings (state `lock_audit`)
  follow each complete run, so a finding that went away and comes back is new again. An error
  (exit 2, no JSON, timeout; also when GitHub cannot be read because `gh` has no login) is sent as "Lock-Audit unvollständig" (once, until a complete run) and
  never counts as clean: the known findings stay and the audit is retried every hour.

## Settings

Defaults below; override with `CW_<NAME>` environment variables or a
`--config FILE` of `NAME=VALUE` lines (environment wins).

| Name | Default | Meaning |
|------|---------|---------|
| `SOURCE` | empty | `file` or `workapp`; empty reads `~/.config/coordination/source` (`COORD_SOURCE_FILE`), missing = `file` |
| `COORD_DIR` | `~/workspaces/ws-work-planning/coordination` | coordination directory (file mode) |
| `STATE_DIR` | `<COORD_DIR>/watchdog`; work-app mode `~/.local/state/coord-watchdog` | state, logs, diagnosis runs |
| `HOST` | short hostname | name in the `watchdog-<host>` heartbeat and the primary rule |
| `COORD_STALE_MIN` | 120 | minutes after which a `coord-<topic>` sign of life is `coord-stale` (the work app's own limit is 2 h); 0 disables the check |
| `COORD_FORGET_DAYS` | 7 | an unregistered topic's heartbeat older than this is no longer reported |
| `COORD_NUDGE_MIN` | 30 | minutes between the first nudges of a silent Happy coordination, and half the time until the owner is told; 0: no nudges, told at once |
| `HAPPY_DOWN_MIN` | 10 | minutes without an answer from this host's Happy daemon before `happy-down`; 0 disables the check |
| `STAMM_TOPIC` | `stamm` | the Stamm's register key (no subject topic, owner 2026-12-17), left to the `coordinator` heartbeat check |
| `AUTH_CHECK_MIN` | 60 | minutes between two `agent-auth check` readings (every cycle while a login is broken); 0 disables the check |
| `AGENT_AUTH_BIN` | `../agent-auth/bin/agent-auth` | run with `PYTHON_BIN` |
| `HEAVY_SLOT_BIN` | `../heavy-slot/bin/heavy-slot` | read with `PYTHON_BIN` for the capacity in the work-app heartbeat and for `load-high` |
| `COORDINATOR_AGENT` | `coordinator` | heartbeat agent of the coordinator (work-app mode) |
| `COORDINATOR_HOST` | `studio` | host of the coordinator session: only its watchdog reports `host-rebooted` |
| `BOOT_TIME` | (sysctl) | test hook: boot time in epoch seconds instead of `sysctl -n kern.boottime` |
| `HUNG_HEARTBEAT_MIN` | 15 | work-app mode: minutes without attempt heartbeat before `worker-stuck` |
| `HUNG_PROGRESS_MIN` | 60 | work-app mode: minutes of unchanged progress before `worker-stuck` |
| `PRIMARY_STALE_MIN` | 30 | work-app mode: the primary rule (above): up to this age of the primary's heartbeat the secondary drops its findings except `waiter-stopped` |
| `STUCK_MIN` | 60 | minutes without progress before `worker-stuck` |
| `CPU_PROGRESS_SEC` | 20 | CPU seconds of a worker's process tree that count as progress |
| `ACK_MIN` | 30 | minutes a finished report may stay unacknowledged |
| `HEARTBEAT_MIN` | 45 | maximum heartbeat age |
| `AUTOMERGE_OFF_MAX_MIN` | 1440 | maximum `automerge.off` age |
| `QUEUE_STALL_MIN` | 120 | minutes a non-empty Codex queue may go without a start |
| `USAGE_MAX_AGE` | `1h` | passed to `work usage status --max-age` |
| `USAGE_PROVIDERS` | `claude` | comma list for `--provider`; empty checks every provider in one call |
| `LOAD_THRESHOLD` | 95 % of the CPU count | busy CPUs (15.2 on the 16-core Studio); above the `max_load` of heavy-slot on purpose, because a host that works through its queue may stay there for hours |
| `LOAD_SUSTAIN_MIN` | 30 | minutes above the limit before `load-high` |
| `STOPPED_WAITER_MIN` | 60 | work-app mode: minutes a heavy-slot waiter may stay stopped before `waiter-stopped` |
| `SWAP_THRESHOLD_GB` | 16 | swap limit in GiB (the Studio swapped 71 GB on 2026-11-08; normal is below 1) |
| `SWAP_SUSTAIN_MIN` | 15 | minutes above the limit before `swap-high` |
| `ESCALATE_MIN` | 15 | minutes a finding persists before stage (b) |
| `DIAG_ENABLED` | 1 | 0 skips stage (b) and notifies directly |
| `DIAG_TIMEOUT_MIN` | 15 | hard limit of a diagnosis run |
| `DIAG_MIN_INTERVAL_MIN` | 60 | minimum gap between diagnosis starts |
| `DIAG_MODEL` | `claude-opus-5-5` | model of the diagnosis run |
| `MESSAGE_CMD` | empty | stage (a) command; empty skips it |
| `FEEDER_ENV` | `BACKLOG_MAX=20 BACKLOG_HOURS=48` | environment for `restart-feeder` |
| `TELEGRAM_CMD` | `CW_TELEGRAM_CMD` of the private site file `~/.config/agent-stuff/site.env` | command that sends its standard input as one Telegram message (exit 0: Telegram took it), split like a shell line and run without a shell; empty: no Telegram. In the site file it must neither start nor end with a quote (the file's reader strips them) |
| `NOTIFY_WORK_ITEM` | `coord-watchdog` | work-app item for the stage (c) note; empty disables |
| `ATLAS_SSH` | `ssh -o BatchMode=yes -o ConnectTimeout=10 atlas` | command that reaches atlas for `atlas-run.sh` workers (`bash -s` is appended) |
| `ATLAS_COORD_DIR` | `COORD_DIR` | coordination directory on atlas (`atlas-run.sh` uses the same path on both hosts) |
| `ATLAS_TIMEOUT_SEC` | 60 | limit of that ssh call |
| `DAILY_HOST` | `studio` | the only host whose cycles run the daily duties |
| `PROBLEMS_INTERVAL_MIN` | 1440 | harness-problem summary every so often (work-app mode); 0 disables |
| `PROBLEMS_LOOKBACK_DAYS` | 7 | how far back a late report is still read |
| `LOCK_AUDIT_INTERVAL_MIN` | 1440 | lock audit every so often; 0 disables |
| `LOCK_AUDIT_PATHS` | `~/projects/` archive cast-bootstrap5 cast-react cast-svelte cast-vue cast-webcomponents cast_hosting cast_registry daybook desktop-django-starter django-cast django-chat django-indieweb django-resume djdesk echoport fastdeploy games graphyard homelab homepage kptncook mailgun-relay nyxmon ops-control ops-deploy ops-library opsgate pi-extensions pipy podcast podcast-pipeline podcast-transcript python-podcast slopscope specsync voxhelm work-ledger | space-separated paths or globs for `lock-audit` |
| `LOCK_AUDIT_MORE_PATHS` | `CW_LOCK_AUDIT_MORE_PATHS` of the private site file `~/.config/agent-stuff/site.env` | more of them, for repositories whose names must not stand in this public one |
| `LOCK_AUDIT_GO_PUBLIC` | `auto` | lock-audit `--go-public` (go.mod names no registry; the flag asserts its modules are public): `auto` only while `LOCK_AUDIT_PATHS` is the built-in list of the owner's repos (then for `LOCK_AUDIT_MORE_PATHS` too: list no private Go modules there), `1` always, `0` never (Go modules counted, not sent) |
| `LOCK_AUDIT_EXCLUDE` | `*/vault-migration/*` | space-separated `--exclude` globs (the password migration is never sent) |
| `LOCK_AUDIT_BIN`, `LOCK_AUDIT_ALLOWLIST` | `../lock-audit/bin/lock-audit`, `../lock-audit/allowlist.toml` | run with `PYTHON_BIN` |
| `LOCK_AUDIT_TIMEOUT_SEC` | 600 | limit of one lock-audit run |
| `DAILY_DETACH` | 1 | run the daily duties in a detached child; 0 inline after the check (tests) |
| `CLAUDE_BIN`, `WORK_BIN`, `PYTHON_BIN` | `claude`, `work`, this Python | commands |
| `PS_OUT`, `SWAPUSAGE`, `NOW` | empty | test hooks: `ps -axwwS -o pid=,ppid=,time=,command=` output file, `vm.swapusage` text, epoch |

## State files (`STATE_DIR`)

| File | Content |
|------|---------|
| `state.json` | `since` (first cycle), open findings with their stage (nudges and Telegram included), since when Happy is down, worker progress snapshots, load-high and swap-high start, last failed work-app read, last diagnosis run, `outbox` (stage (c) notes the work app has not taken yet) |
| `daily.json` | the daily duties: `harness_problems` (cursor, first run, last run, retry time), `lock_audit` (known findings, last run, error reported), `outbox` (notes not yet taken by both destinations, each with its flags and retry time) |
| `daily.lock` | `flock` against overlapping daily duties |
| `daily.log` | output of the detached daily child |
| `latest.json` | last cycle: info lines and findings |
| `watchdog.log` | one line per cycle plus new/resolved findings and stage actions (rotated at 1 MB to `.1`) |
| `notifications.log` | every owner notification |
| `diag-<stamp>/` | one diagnosis run |
| `lock` | `flock` against overlapping cycles |

Only a missing state file starts an empty history. On a read error, invalid JSON or a
malformed escalation, cursor or outbox, the affected job names the file on stderr
and exits 2 before running checks or sending notes. The file stays untouched.
A state that cannot be written also exits 2 before anything is sent or a daily duty starts.
The regular check and daily duties remain independent. A failed regular check still
schedules due daily work, and a failed daily read leaves the regular check's results
in place. A detached child's errors appear in `daily.log`.

The next cycle retries automatically. For a persistent error, check permissions or
repair the named file from a known good copy, preserving pending notes, cursors and
escalation stages. Deleting it would discard that history.

## Studio install

chezmoi (`~/.local/share/chezmoi`) manages the LaunchAgent
`de.wersdoerfer.coord-watchdog` (Studio; atlas too once the switch says `workapp`, see the
dotfiles README "Coordination switch"; `StartInterval` 300, log
`~/Library/Logs/coord-watchdog.log`) and its reload script
`run_onchange_after_reload-coord-watchdog.sh.tmpl`. After a change:
`chezmoi apply ~/Library/LaunchAgents/de.wersdoerfer.coord-watchdog.plist`
and run the reload script's commands (or a full `chezmoi apply`). The job runs
from `~/projects/agent-stuff`, so a merged change is live once that checkout
is fast-forwarded.

## Tests

```sh
cd tools/coord-watchdog && python3.14 -m unittest discover -s tests -t .
```

Hermetic: a throwaway coordination directory, a `ps` snapshot file, and stub
`work`, `claude`, `ssh` and `feeder.sh` scripts (the atlas probe
script itself also runs once under local `bash`); the diagnosis-run tests
run the real supervisor against the stub and its timeout kill.
