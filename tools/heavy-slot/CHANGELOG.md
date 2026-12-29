# heavy-slot changelog

## Unreleased

- Two callers that looked at the slots at the same moment both started on the same idle CPUs, without the pause for a new
  measurement in between. Looking and taking now happen under a short common lock (`admission.lock`).
- Tests: the program under test polls every 0.1 s and measures for 0.5 s (`tests/fast_heavy_slot.py`), and the tests wait
  for files and messages instead of fixed sleeps. Some still start the real program. The program itself is unchanged.
- The load gate looks at the CPUs that are really busy (average of five seconds) and no longer at the 1-minute load
  average, which on macOS also counts background work queued for the efficiency cores: on 2026-12-28 callers on the
  Studio waited nine hours for it, often with idle fast CPUs. `max_load` is now a number of busy CPUs, default the CPU
  count less four. One admission per measurement: after each one the others wait until it shows in the load. `--status`
  takes a second for its own measurement; `load1` in its JSON is the same number, so host placement in the work app
  follows it too. Reports from an older version count load averages.
- Model calls (`claude -p`, reviews) need no slot (README, coordination rules).

- Waiting callers are served oldest first, `--exclusive` ones too; so far chance decided, and long
  waiters were overtaken again and again. Each caller looks at the older entries in `waiting/` before it tries.
  Dead and stopped waiters, exclusive ones behind a running exclusive run, waiters of an older version
  and ones that cannot use the free slot hold nobody back for more than seconds (README, "Order").
  Ordinary callers still never wait for an exclusive run in progress.
- A command that closes inherited descriptors keeps its slot (macOS): `heavy-slot --exclusive -- ssh …`
  lost it at once, and "exclusive" measurements overlapped. The detached process that writes
  the end line now holds the locks too, until the command has ended. The command is still
  heavy-slot's own process, so signals, stop and continue, terminal and exit status are as before.
- `--status --json` has `waiting_exclusive`, the `--exclusive` callers among `waiting`. A long label no
  longer cuts the `[exclusive]` mark off.

- The end line survives a kill of the command's whole process group (ops-meta
  `reviews/session-patterns-20261215.md`, proposal 5: 192 of 1 936 admissions from 2026-12-09 to
  15 had no end line; since the end line exists, 102 of 197 runs of Codex workers lacked it,
  because Codex kills the process group of a command it ran, and 3 of 1 317 of Claude workers).
  The process that waits for the command's end now moves into a session of its own (`setsid`)
  before it waits, so a group SIGKILL ends the command and that process still writes the end
  line. If a sandbox refuses `setsid`, it stays in the group as before. The line carries no
  signal: the waiting process is not the command's parent, and the kernel tells it only that the
  command ended.

- `--exclusive` no longer empties the pool (owner 2026-12-10, after the first night of the
  admission log, ops-meta `reviews/heavy-tests-20261209.md`: 5.7 of the 8.2 hours that callers
  waited were spent behind two exclusive requests; one of them waited 95 minutes on the Studio for
  a command that ran for 141, and nobody was admitted in that time). An exclusive caller now takes
  `exclusive.lock` and then one slot like every other caller: same load gate, same width
  (`PYTEST_XDIST_AUTO_NUM_WORKERS` and `PYTHON_CPU_COUNT` are set for it too). One exclusive run
  per pool at a time; ordinary callers never wait for it and take the other slots beside it. An
  exclusive caller that gets no slot gives the exclusive lock back until its next attempt, so no
  waiter holds a lock between its attempts. Gone with it: the `exclusive` wait reason for ordinary
  callers, what exclusive runs did with slots above a lowered count, and the locks an exclusive
  waiter collected while it waited (a waiter that is stopped in the middle of an attempt still
  keeps the lock that attempt had just taken, the exclusive lock included). What is given up: no command has the host to itself; while a load test
  holds the load over `max_load`, the load gate keeps new callers out and the commands that
  already run go on. Callers that already waited when this was installed keep the old code: an
  exclusive one still takes every slot it can get, while new callers no longer make way for it,
  and an ordinary one still makes way for whoever holds `exclusive.lock`, so it waits while a new
  exclusive run lasts although slots are free (and logs that time as `exclusive`).
- Honest queue and wait reasons (scout J 1210, bundle 6). A waiter stopped with `kill -STOP` or
  Ctrl-Z (`ps` state `T`, first letter only) no longer counts as waiting: `--status` lists it on a
  `stopped …` line, `--status --json` has `stopped` and `stopped_waiters`, and `waiting`/`waiters`
  leave it out (it counts again once continued). The `start` and `gave_up` lines of the admission
  log carry `waited_by`, the wait in seconds per reason (`load`, `slots`, `exclusive`), and
  `--stats` sums it up per day (`waited_by_s`; a last text column in minutes, `unknown` for older
  lines).
- Status counts the holders above a lowered count separately (scout E 1209, bundle 10:
  `se-c4-heavyslot` saw more held than configured slots): `--status` prints a `held_above <n>` line
  while such slots are held, `--status --json` has `held_above` (a part of `held`, 0 once they have
  ended). `held`, `slots` and the other fields keep their meaning; `held` stays the real total.
- A caller that already waits follows the per-host config file (owner 2026-12-09, after a caller
  still waited with three slots once the Studio had five): before each retry it looks at the file
  (one `stat`) and reads it again when it changed, so a raised `slots` or `max_load` admits it
  without a restart. Values from an option or the environment stay as they are. A file that cannot
  be used at that moment gives one warning per version and the waiter keeps its values (it is
  never ended by it); a removed file gives the defaults. Lowering the count: a slot above the new
  count that a command admitted before still holds is handed to nobody, but counts while held:
  the closed load gate does not see an idle pool, `--exclusive` waits for it and holds it too, and
  `--status` lists it (`--json`: `"above": true`, counted in `held`). A nested call reuses such a
  slot of its outer command. Callers that were waiting when this was installed keep the old code.
  The config file is now read only when it is a regular file of at most 64 KiB (a FIFO in its
  place blocked the read). Anything else is treated like an unreadable file: a caller that starts
  warns and uses the defaults, a caller that already waits warns and keeps its current values.
- End of a command in the admission log (owner 2026-12-09: watch how the heavy runs develop; the
  log knew when a command got its slot, not how long it kept it). For an admission a second
  detached process, started beside the writer of the admission's line, waits until the command's
  process has ended (kqueue, no polling) and appends a second line: `event` `end`, the
  admission's fields, `started` and `held_s`. One sleeping process per running command; it holds
  no slot and no pipe and does not wait for the writer. The detached processes let SIGINT,
  SIGTERM, SIGHUP and SIGQUIT pass, so a run that was cut off has both of its lines (a kill of
  the process group ends them with the command: no end line then). In `ps` the waiting process
  looks like a caller that waits for a slot: read the queue from `--status`. The caller's wait
  for the log grows from about 2 to about 3 ms. `--stats` adds `held_h` and the five names with
  the most slot time (`--json`: `ended`, `held_s`, `held_by_run`).
- Slot width (owner 2026-12-09, after the first look at the admission log): a slot stands for four
  CPUs, and an admitted command is told so. heavy-slot sets `PYTEST_XDIST_AUTO_NUM_WORKERS=4`
  (pytest-xdist's `-n auto`) and `PYTHON_CPU_COUNT=4` (Python 3.13 and later: `os.cpu_count()`,
  `os.process_cpu_count()`) in the command's environment unless the caller has set them, also to
  an empty value. heavy-slot sets nothing for `--exclusive`, for a command that runs without a
  slot and for a nested call that reuses an admission; what the environment holds already stays.
  Reason: a client frontend's `-n auto` comes from
  the repo's `addopts` and gave a slotted run up to eight test processes (six such runs on the
  Studio in the log's first half hour); one of them beside three other runs took the load to 18,
  over the threshold of 16, while a slot was free. An explicit `-n <count>` is untouched.
  heavy-slot's own CPU count (default `max_load`, `cores` in `--status`) now comes from `sysconf`,
  so it stays the machine's inside a slot.
- Admission log, macOS only (owner 2026-12-09: too many heavy test runs): every admission appends one JSON
  line to `<dir>/log/<day>.jsonl` (time, host, slot, seconds waited, label, command line without
  the values of `NAME=value` words, working directory, agent-run name, exclusive), a give-up after
  `--max-wait` likewise. Kept like a shell history file: created with modes 700 and 600, and
  written only when folder and file belong to the calling user, their mode bits give group and
  others nothing, neither carries an ACL (macOS; looked up through libc) and the file has one
  link. Information only, and no caller waits for it: a detached process appends the line (a
  first child gives up the slot locks and the caller's descriptors, starts the writer and exits;
  heavy-slot waits about 2 ms for that child; an alarm ends the writer after 10 seconds), so a
  log that cannot be used or that hangs never stops or delays a command; it costs the line. The
  line goes to the pool of the admission or nowhere: the writer checks that the pool's path
  still names the same directory. heavy-slot only appends and removes no day file (about 40 MB
  a year). No log outside macOS: elsewhere an orphan can come back to heavy-slot (process 1 of
  a container, a Linux child subreaper) and be a child of the command.
  The files are JSON Lines. `--stats [DAYS]`
  (and `--stats --json`) sums the days up: admissions, give-ups, waits and the names with the
  most admissions; it reads every whole record of a line that a cut-short write damaged.
  Taken live on the owner's word (2026-12-09) although its review did not end with a clean round:
  README, "Known limits".
- `--json` without `--status` or `--stats`, and `--status` together with `--stats`, are usage
  errors (exit 2).
- A waiting caller prints a second line with the number of other waiters and the hint that the
  wait counts against every time limit around the call (`heavy-slot -- timeout N <command>`
  instead of `timeout N heavy-slot -- <command>`; long runs in the background). Owner
  2026-12-09, too many heavy test runs: 19 runs in three days ended at such a limit after
  waiting in the queue.
- Load gate (owner 2026-12-09, Studio load 105 on 2026-12-08): a slot is taken only while the 1-minute
  load is below `max_load` (`--max-load`, `HEAVY_SLOT_MAX_LOAD`, config; default the CPU count, 0
  disables it); an idle pool admits one caller whatever the load, so the queue cannot starve.
- Per-host config file `~/.config/heavy-slot/config` (`slots`, `max_load`; `HEAVY_SLOT_CONFIG`),
  rendered by chezmoi: studio 3 slots / 16, atlas 4 slots / 18.
- Waiters register in `<dir>/waiting/` (one entry per waiting pid, no descriptor held); `--status` shows the load line (load, threshold, gate, cores),
  the slots, an exclusive holder and the waiters, `--status --json` the same as one object (read by
  coord-watchdog for the work app's host placement).
- `--exclusive` for load tests: takes `exclusive.lock` (serializes exclusive runs), then every slot,
  and runs alone among heavy steps; ordinary callers take no slot while `exclusive.lock` is held. An
  unusable slot or a lack of descriptors makes it run unguarded with the usual warning; an
  `--exclusive` call nested in a heavy-slot command of the same pool is refused (exit 2).
- Usage errors (unknown or empty config key, invalid value in the config file or the environment)
  exit 2.

- Close a newly acquired slot descriptor when command launch fails, including
  when launch setup raises an exception.

- Recheck the slot name after confirming an inherited lock. If the entry
  changed, acquire normally and leave the outer command's descriptor alone.

- Verify the slot name after probing its lock and holder metadata. Report
  changed slots as unavailable and omit their holder lines from wait warnings.

- Preserve reused lock descriptors across exec, including after a launcher
  sets close-on-exec. Report a launch error if the descriptor cannot be made
  inheritable.

- Recheck the slot name and link count after locking. Release a lock on a
  changed slot and retry within the original wait budget.

- Skip unusable slots and keep using the remaining capacity. If all slots
  are unusable, retain the warning and unguarded execution.

- Bind nested admission to the requested slot pool, including symlink
  aliases of its directory.
- Validate the inherited lock descriptor before reusing admission. Acquire
  normally when the descriptor was closed or points to a different file.

- Limit `--slots` and `HEAVY_SLOTS` to 1–64 before constructing slot paths.

- Try to acquire a slot when a nested call inherits `HEAVY_SLOT_HELD=none`.

- Sleep for the remaining wait near the deadline so busy slots are
  not repeatedly probed in the final milliseconds.

- Admit only regular single-link slot files and read status metadata from
  the same descriptor used to check the lock.

- Use the executable basename as the default slot label. Keep labels on a
  single bounded line in slot files and diagnostics. Explicit labels remain
  in the lock file after the command exits.

- Reject negative and non-finite waits from `--max-wait` and
  `HEAVY_SLOT_MAX_WAIT` before accessing slots or running the command.

- New tool: `heavy-slot -- COMMAND` runs a heavy command (full test suite,
  cold build) only while one of N machine-wide `flock` slots is free
  (`HEAVY_SLOTS`, default 3; `~/.cache/heavy-slot`), so parallel workers no
  longer run all their suites at once (Studio load up to 897 and 71 GB of
  swap, 2026-11-07/08). heavy-slot `exec`s the command with the locked
  descriptor (moved to fd 200+, else the highest free fd above 2), so the
  command keeps its pid, signals and exit status, and the
  slot is held until the last process with the descriptor exits (released by
  the kernel, never stale). Nested calls run at once; `--max-wait` (7200 s,
  then exit 75; a slot acquired after it is given back); `--status`; fail-open with a
  warning when the slot directory is not usable, or when the lock landed on
  a standard descriptor (closed stdin/stdout/stderr) and cannot be moved above
  fd 2 (the slot is given back first).
