# coord-watchdog changelog

## Unreleased

- Almost no room left on the disk: the state still fitted at the start of a cycle, but not with the marks of what was
  sent, so the same Telegram message and note went out every 5 minutes and the heartbeat said nothing. Every message, note
  and diagnosis run is now marked in the saved state first, or left out. The heartbeat goes out last and has
  `state=unwritable` whenever a save failed in the cycle.

- A full disk no longer silences the watchdog or makes it repeat itself. A log line that cannot be written used to end
  the cycle before the message; now the cycle goes on. When the state cannot be saved, the same Telegram message went
  out every 5 minutes; now such a cycle sends nothing, exits 2 and marks its heartbeat with `state=unwritable`, and no
  daily duty starts whose result could not be kept.

- The daily lock audit covers 12 more repositories with a lockfile, among them `podcast-transcript`, `podcast-pipeline`,
  `kptncook` and `daybook`. `LOCK_AUDIT_MORE_PATHS` (from the private site file) adds those whose names must not
  stand in this repository.

- Tests: the ones about a child that holds the output open no longer wait out its 30 seconds. No change to the script.

- `load-high` counts busy CPUs as `heavy-slot` does (`load1` of its status) instead of the 5-minute load average, which
  also counts waiting threads and raised false alarms (110 on studio with 13 of 16 CPUs busy). `LOAD_THRESHOLD` is now
  a number of CPUs, by default 95 % of them. Without a readable status an open finding stays open and none is opened.
  The test hook `LOADAVG` is gone.

- Without a readable `heavy-slot` status the heartbeat carries no `load1`. It used to send the load average under that
  name, which since 2026-12-29 means busy CPUs; at a load average of 200 the work app would have refused every start.

- The daily lock audit also covers the public websites, pipy and the public Django packages with a
  lockfile (`LOCK_AUDIT_PATHS`); so far nobody was told about their advisories. A listed checkout
  that does not exist on the host is named in `watchdog.log` instead of being skipped silently.

- While a login is broken (`auth-broken`), the logins are read in every cycle instead of every
  `AUTH_CHECK_MIN`: on 2026-12-28 the finding stayed open for 37 minutes after Claude answered again.

- The heartbeat `watchdog-<host>` carries `waiting_exclusive=<n>`, the part of `waiting` that asks
  for the exclusive place (from `heavy-slot --status --json`; no token with an older heavy-slot).
  An older work app ignores it.

- A silent coordination (`coord-stale`) led by an idle Happy session of this user on this host is sent
  `coordinator-start <topic>` until it shows a sign of life (`COORD_NUDGE_MIN`, 30 minutes, growing to
  4 hours; `wake_happy` of after-reboot, which now names an open question or an archived session
  instead of "busy"; a new message ID per attempt). The owner is told only after an
  hour without success, or at once when a nudge cannot help (open question, draft, other client or host).
- New finding `happy-down`: this host's Happy daemon has not answered for `HAPPY_DOWN_MIN` (10), with its
  duration. The watchdog does not start it.
- Telegram (`TELEGRAM_CMD`, from the private site file) for a coordination that stays silent (the Stamm after 2 hours) and a broken
  login, once per finding, names and fixed words only. Without the setting nothing is sent.
- The herdr popup is gone (`NOTIFY_HERDR`, `HERDR_BIN`): no herdr server runs any more, so every popup failed.

- A failed read of the work app no longer resolves the open findings that come from it
  (`report-unacked`, `run-unknown`, `worker-stuck`, `heartbeat-stale`, `primary-stale`; so far only
  `coord-stale` was kept), and a failed usage read no longer resolves `usage-stale`. One failed cycle used to end them and report them again as new, and
  regular failures reset the waiting time so that nothing was reported at all.
  `workapp-unreachable` now ends only after `ESCALATE_MIN` of good reads and escalates only in a
  cycle whose read failed.

- A stage (c) note the work app did not take is sent again: it waits in the `outbox` of
  `state.json` for the next cycle that can read the work app, then an hour per try. It used to
  count as delivered, so the note about an outage was always lost. A note above 1500 characters
  loses its middle instead of the diagnosis and path at its end.

- The Stamm is registered under its own key `stamm`, no longer as `agenten` (owner 2026-12-17):
  `STAMM_TOPIC` defaults to `stamm`, so a `coord-stamm` heartbeat is left to the `coordinator`
  heartbeat check and a coordination `agenten` (once it has a lead of its own) is judged like
  every other topic.

- Topic coordinations (ops-meta `reviews/koordinationen-vorschlag-20261216.md`; work-ledger
  `98a18ca`): in work-app mode the primary checks every `coord-<topic>` heartbeat. A registered
  coordination with a lead (`work coord list`) whose sign of life of its current version is older
  than `COORD_STALE_MIN` (120), or missing longer than that after its last change, and an
  unregistered topic's heartbeat between that age and `COORD_FORGET_DAYS` (7) are `coord-stale`
  (`coord:<topic>`): an owner step, notified once at once ("Koordination ohne Lebenszeichen"), no
  diagnosis run. Archived coordinations, coordinations without a lead and the Stamm's register key
  (`STAMM_TOPIC`, `stamm`) are left out. An unreadable register keeps the last known members
  (`coord_known`) and their open findings, and a work-app outage (`workapp-unreachable`) keeps the open
  `coord-stale` findings too, so a transient failure neither resolves nor re-sends one.

- `host-rebooted` (ops-meta `reviews/reboot-resilienz-20261216.md`): in work-app mode the watchdog
  on `COORDINATOR_HOST` (default `studio`) reports when the host booted after the coordinator's
  last heartbeat. The coordinator's 30-minute check is a session job and is gone after a reboot;
  the finding is an owner step (notification "Rechner neu gestartet" through herdr and the work
  item `coord-watchdog` at once, no diagnosis run) asking for `coordinator-start`, and resolves
  with the coordinator's first heartbeat after the boot. Test hook `BOOT_TIME`.

- A failed hourly `agent-auth check` keeps the last good reading's findings open beside
  `agent-auth-check`. Before, they were resolved and the owner was notified again at the next good
  reading.

- Agent logins (owner 2026-12-15, long-lived agent tokens): every `AUTH_CHECK_MIN` (60) minutes
  the watchdog reads `tools/agent-auth check --json` on its own host (studio and atlas, also as
  the secondary) and reports one finding per login and level: `agent-auth:<login>:warn`
  (`auth-expiring`: a token within 30 days of its end, keychain login only, Codex not refreshed
  for 14 days or on an API key), `agent-auth:<login>:crit` (`auth-broken`), and `agent-auth-check`
  (`auth-check-failed`) when the tool gives no JSON. These skip the diagnosis run and
  go to the owner at once (notification log, herdr, work-app note on `coord-watchdog`). The
  diagnosis run uses its account's long-lived token file where one is stored, so it also works
  headless on atlas; then it drops inherited `ANTHROPIC_*`/`CLAUDE_CODE_USE_*` variables. The
  diagnosis run's output is now read by two threads into memory and written to `summary.md` and
  `claude.log` after the run, with any token replaced by `<redacted>`; the run ends when Claude
  exits, also if a detached child (a restarted feeder) keeps a pipe open (30 s drain). Owner-step findings go out as one note per
  login, so several at once never overflow one work-app note.

- Preserve pending notes, cursors and escalation stages on state read errors.
  The affected job reports the file and exits 2. The other job can still run.

- The daily harness digest now picks up a finished attempt's report while a retry is still
  running. Each attempt is counted once, including the retry when it finishes.

- Return the primary watchdog role to `studio` when the work app marks `watchdog_primary` inactive.

- The `waiter-stopped` finding says that a waiter stopped in the middle of an attempt keeps the
  lock it had just taken, instead of naming the locks an `--exclusive` waiter used to collect:
  since heavy-slot's change of 2026-12-10 an exclusive run takes one slot and a waiter holds no
  lock between its attempts. The README's note on `held_above` names commands admitted
  before a lowered count only (an exclusive run takes no slot above the count any more).
- `LOCK_AUDIT_PATHS` includes `~/projects/podcast` (scout L 1210, bundle 10): the daily lock audit
  also checks its Go modules (lock-audit reads `go.mod` now), crates and npm packages. The digest's
  "höchster Fix" of a Go, crates.io or npm package is ranked by SemVer precedence, of a PyPI
  package by PEP 440 (lock-audit's `fix_key`). New
  setting `LOCK_AUDIT_GO_PUBLIC` (`auto`): lock-audit runs with `--go-public` only while
  `LOCK_AUDIT_PATHS` is the built-in list of the owner's repos (their Go modules are public), `1`
  always, `0` never; an overridden path list does not opt in on its own. The paths follow `--`, so
  a file name is never read as an option.
- Stopped heavy-slot waiters (scout J 1210, bundle 6): the work-app heartbeat sends `stopped=<n>`
  beside `waiting=<n>`, which no longer counts them (heavy-slot's `--status --json`), so a stopped
  waiter adds nothing to the work app's placement pressure. A waiter stopped for
  `STOPPED_WAITER_MIN` (60) is the finding `stopped-waiter:<pid>` (`waiter-stopped`, naming the
  host); each host reports its own, the secondary too while the primary is healthy. A status
  without the list (unreadable, or `ps` gave heavy-slot no answer) opens nothing and closes nothing.
  The status is read once per cycle for both.
- Daily duties on `DAILY_HOST` (studio; scout G 1209, bundles 8 and 5), each reporting only what
  is new, without herdr popup: a summary of the harness problems in the finished runs' reports
  (`## Runner: harness problems`, read through the runs API with a cursor of attempts already read,
  grouped by text with counts; secret-shaped lines are withheld) and a `tools/lock-audit` run over
  the infrastructure repos (one line per package version with a new advisory; an error is reported
  and never counts as clean). They run in a detached child (`coord-watchdog daily`, own lock and
  state `daily.json`, output `daily.log`) so a check is never delayed; `DAILY_DETACH=0` runs them
  inline. A failed duty keeps its previous state and is retried an hour later; an incomplete
  audit is reported once per outage and retried hourly. Notes wait in an outbox until both
  `notifications.log` and the work-app note took them (each destination tried on its own, the rest
  retried an hour later, state saved after every note; at-least-once delivery). New settings
  `DAILY_HOST`, `PROBLEMS_*`, `LOCK_AUDIT_*` and `DAILY_DETACH`; `0` intervals disable them.

- The work-app heartbeat names the heavy-slot holders above a lowered slot count (scout E 1209,
  bundle 10, after `se-c4-heavyslot` saw more held than configured slots): `held_above=<n>` after
  `held`, the part of `held` that is left from a larger count. `held` keeps its meaning (every real
  holder). A diagnosis only: the work app places runs by the other tokens. A heavy-slot status
  without the field (an older heavy-slot) sends no `held_above`.

- The work-app heartbeat `watchdog-<host>` carries the host's capacity (owner 2026-12-09):
  `load1 cores slots held waiting max_load` from `heavy-slot --status --json` (new setting
  `HEAVY_SLOT_BIN`), only `load1` and `cores` when heavy-slot cannot be read. The work app places
  runs with host `any` by it.

- Work-app mode for the coordination cutover (plan coord-state-work-app § 3.5): with
  `~/.config/coordination/source` = `workapp` (or setting `SOURCE`) a cycle reads runs, flags and
  heartbeats from the work app (unacknowledged attempts, `unknown` runs, hung runs by heartbeat and
  progress, the coordinator's work-app heartbeat), writes its own `watchdog-<host>` heartbeat and
  follows flag `watchdog_primary` (the secondary reports only when the primary is stale). File mode
  stays the default until the switch is flipped and stays for the two-week rollback window. New
  settings `SOURCE`, `HOST`, `COORDINATOR_AGENT`, `HUNG_HEARTBEAT_MIN`, `HUNG_PROGRESS_MIN`,
  `PRIMARY_STALE_MIN`; diagnosis brief `diag-brief-workapp.md`.

- `stuck` check: workers started through `katharina/atlas-run.sh` run on
  atlas while the Studio process only waits on ssh, so every one of them was
  reported as stuck after an hour (two false alarms with Opus diagnosis runs
  on 2026-12-02). Their progress is now read on atlas with one ssh call per
  cycle (CPU of the remote `run.sh <name>` tree, size of the remote log and
  `.out`); an unreachable atlas keeps the last snapshot instead of counting as
  no progress, and a wrapper whose remote worker is gone is still reported.
  New settings `ATLAS_SSH`, `ATLAS_COORD_DIR`, `ATLAS_TIMEOUT_SEC`.
  The diagnosis brief tells the run to read such workers on atlas.
- New check `swap-high`: swap in use above `SWAP_THRESHOLD_GB` (16) for
  `SWAP_SUSTAIN_MIN` (15 minutes), read from `sysctl -n vm.swapusage`. The
  Studio swapped 71 GB on 2026-11-08 while load peaked at 897; the load check
  alone does not show memory exhaustion. An unreadable reading never opens
  the finding and keeps an open one open.
- New tool: deterministic five-minute check of the coordination pipeline
  (Codex feeder, queue and `automerge.off` age; stuck and unacknowledged
  Katharina workers; `work usage status` freshness; the coordinator heartbeat
  `coordination/coordinator.heartbeat`; sustained machine load). Each finding
  escalates once: an optional message command (none exists for the desktop
  app yet), after 15 minutes one bounded headless Claude diagnosis run (Opus,
  15-minute limit, may only restart a dead feeder through `coord-watchdog
  restart-feeder`, which detaches it with `BACKLOG_MAX=20 BACKLOG_HOURS=48`), then a notification to
  `watchdog/notifications.log`, herdr and the work-app item `coord-watchdog`.
  Installed on the Studio as the LaunchAgent `de.wersdoerfer.coord-watchdog`
  (chezmoi).
