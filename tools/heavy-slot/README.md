# heavy-slot

Machine-wide cap for heavy commands (full test suites, cold dependency builds)
of parallel agent workers. Python 3 stdlib only.

```sh
H=~/projects/agent-stuff/tools/heavy-slot/bin/heavy-slot   # on PATH as `heavy-slot` in agent-run workers
$H -- just test                      # waits for a free slot and idle CPUs, then runs
$H --label "daybook gates" -- sh -c 'just lint && just typecheck && just test'
$H --slots 2 --max-wait 600 -- uv run pytest -n 4
$H -- uv run pytest tests/app        # a repo whose own config says `-n auto` gets four workers ("Slot width")
$H --exclusive --label "locust 200u" -- just loadtest   # load test: one exclusive run at a time, in a normal slot
$H --status                          # load 9.80  max_load 12  gate open  cores 16, then one line per slot
$H --status --json                   # the same as one JSON object (coord-watchdog heartbeat)
$H -- timeout 3600 just test         # a time limit goes inside: around heavy-slot it also counts the wait
$H --stats                           # the last 7 days: admissions, give-ups, waits, slot time, who had most
$H --stats 3 --json                  # the last 3 days as one JSON object
```

What goes through heavy-slot (coordination rules, `coordination/rules/common.md` "Load cap"): every test
run that may take longer than about a minute (full suites, gate chains and gate scripts, any
`pytest -n`, focused selections expected over a minute) and every cold dependency build; load tests
and benchmarks with `--exclusive`. Short focused tests run directly, and so do model calls
(`claude -p`, `codex exec`, reviews): they wait for the model and need hardly any CPU.

Why: the Studio's load peaked at 897 (2026-11-08) and 714 (2026-11-17) with
up to 71 GB of swap (2026-11-07/08) when nine Codex jobs plus merge clerks ran
their full suites and cold `uv`/`npm` builds at the same moment. A worker
mostly waits on the model; only its test and build steps need the CPU. The
cap lets as many workers run as before while at most N of them run a heavy
step at once.

## Load gate, per-host config, queue and exclusive runs (2026-12-09)

On 2026-12-08 the Studio sat at load 105: three slots were not enough of a brake once load tests
and long focused pytest runs ran beside the slotted suites. Since then:

- **Load gate.** A slot is taken only while the load is below `max_load`. Load means the number of
  CPUs that were busy on average over the last five seconds (`host_statistics` on macOS,
  `/proc/stat` on Linux; `CpuMeter`), so the default, the CPU count less four, leaves room for one
  slot. Until 2026-12-29 it was the 1-minute load average with the CPU count as the threshold. That
  number also counts waiting threads, on macOS above all background work queued for the efficiency
  cores: on 2026-12-28 callers on the Studio waited nine hours for it, and it stood at 100 with half
  of the CPUs idle (ops-meta `reviews/flaschenhaelse-macs-20261228.md`). A caller that finds the pool
  idle starts at once; one that comes while a slot is held measures first, about six seconds. After
  each admission the others wait until the new command shows in the load (five seconds), so idle
  CPUs are given away once. Memory is not part of it: a host that swaps can look idle, and then the
  number of slots is the limit. With `--max-wait` under ten seconds the window is half of it. Exception: when no slot of the pool is held, the next caller is admitted
  whatever the load, because that load does not come from heavy steps and holding back would only
  starve the queue. Waiting callers say why (`load 13.20 >= max_load 12, waiting`, `a slot was just
  taken, waiting` or `no free slot, waiting`). While the gate is closed every caller competes for the same slot (the first usable
  one), so two callers that both saw an idle pool cannot both start.
  With the gate on, a caller looks at the slots and takes one under `<dir>/admission.lock`, which it holds
  for milliseconds: two callers at the same moment are never both admitted to the same idle CPUs. If that
  file cannot be used, or somebody holds it longer than a second, the caller goes on without it.
- **Per-host config.** `~/.config/heavy-slot/config` (`HEAVY_SLOT_CONFIG` overrides the path; chezmoi
  renders it per host: studio `slots = 5`, `max_load = 12`; atlas `slots = 6`, `max_load = 14`;
  the thresholds since 2026-12-29):

  ```text
  slots = 5
  max_load = 12
  ```

  Precedence: option, environment, config file, default. An empty environment variable counts as
  unset (as before). In the file an unknown key or an empty value is a usage error (exit 2), as is an
  invalid value in the file or the environment; an unreadable file (also one that is not a regular
  file, or larger than 64 KiB) gives a warning and the defaults.
- **A changed config reaches the callers that already wait.** A waiting caller looks at the config
  file again before each retry (one `stat`, every 2 s) and reads it when it is another file or has
  changed: a raised `slots` lets it take a new slot, a raised `max_load` opens the gate for it,
  without a restart (on 2026-12-09 a caller still waited with three slots after the Studio had
  been raised to five). Only what comes from the file follows it: a value from an option or the
  environment stays. A waiter says so in one line (`heavy-slot: <config> changed: slots 5,
  max_load 12`). A file that cannot be used at that moment (unreadable, an unknown key, an
  invalid value) gives one warning per version of the file and the caller keeps its values and
  keeps waiting; a removed file gives the defaults, as for a new caller. Slots above the count
  are looked up name by name, so a pool that may be entered but not listed works the same. A command that already
  runs is not touched. Callers that were already waiting when this version was installed run
  the old code and do not follow; new callers do.
- **Lowering the count.** Commands admitted before keep their slot to the end, also one above
  the new count (`slot-4.lock` when `slots` went from 5 to 3). Nobody is admitted to such a slot
  any more, and ordinary callers take the slots of the new count beside it, so until those
  commands end up to the old count can run (the load gate still applies). While it is held such
  a slot still counts: the pool is not idle for the closed load gate, and
  `--status` lists it after the others (`--json`: `"above": true`, included in `held`) and counts
  such holders in a `held_above <n>` line (`--json`: `held_above`, a part of `held`; 0 once they
  have ended). So `held` above `slots` is no fault: `held` is every real holder, never
  fewer. `held_above` is a diagnosis; nothing admits or places by it. A nested
  call inside a command that holds such a slot reuses it as before.
- **Queue.** A waiting caller writes an entry `<dir>/waiting/<pid>-<ns>.wait` (holder line: pid,
  start time, label; written under a draft name and published by rename) and removes it before the
  command runs or when it gives up. It holds no descriptor for it, so the registry never costs a
  caller its admission. `--status` lists the entries of live processes and removes those whose
  process is gone (a waiter killed with `kill -9`); a reused pid can keep a stale entry visible until
  that process ends. It asks `ps` for the state of the live ones and looks at its first letter only
  (the rest differs between platforms): `Z` (exited, not reaped yet) drops the entry, `T` (stopped
  with `kill -STOP` or Ctrl-Z) lists the waiter apart as `stopped` (2026-12-10: a stopped waiter,
  PID 79201 on 2026-12-09, counted as demand in the work app's host placement). A stopped waiter
  keeps its entry and counts as waiting again once it is continued. Between its attempts a waiter
  holds no lock, an `--exclusive` one neither (since 2026-12-10); one that is stopped in the
  middle of an attempt keeps the lock it had just taken. Without an answer from `ps`
  every live entry counts as waiting and the stopped ones are unknown (`--status`: a `stopped
  unknown …` line; `--json`: `stopped` and `stopped_waiters` null).
- **Order** (2026-12-28). Waiting callers are served oldest first, by the time they called;
  `--exclusive` ones among themselves too. Before, whoever asked first after a slot got free had it,
  and long waiters were overtaken again and again. Nobody hands slots out: before each attempt a
  caller looks at the older entries in `waiting/`, and while there are no more free slots than
  older waiters it leaves the slots to them (`older callers first, waiting`; in the log the reason
  is `slots`, or `exclusive` between two exclusive callers). A new caller queues up behind the
  waiting ones in the same way. The order holds a free slot back for seconds, never for good:
  - An entry counts only while its process lives and has refreshed it (its modification time, with
    every attempt) in the last 10 s. So a dead waiter does not count, and a stopped one no longer.
  - An exclusive waiter counts only while `exclusive.lock` is free, and all of them count as one: one
    can start. While an exclusive run is in progress the others hold back no ordinary caller.
  - A caller that was held back by the same older waiter for 5 s although a slot was free
    takes it; with several older waiters after 4 s more for each further one, 25 s at most, so
    the next in line comes first. That covers an older waiter that cannot use the slot (a smaller `--slots`, a lower
    `--max-load`) or was stopped a moment ago.
  - Callers that already waited when this version was installed do not refresh their entry: they
    count for 10 s at most and otherwise compete by chance as before.
- **Exclusive runs** (changed 2026-12-10). `--exclusive` is for runs of which a host takes one at
  a time: load tests and benchmarks. The caller takes `<dir>/exclusive.lock` and then a slot like
  every other caller (same load gate, same width). The command holds both to its end; nested
  ordinary heavy-slot calls inside it reuse that admission. So exclusive runs queue behind each
  other (`exclusive run, waiting`), and ordinary callers never wait for one: they take the other
  slots beside it. An exclusive caller that gets no slot gives the exclusive lock back at once and
  takes it again with its next attempt. An `--exclusive` call inside any heavy-slot command of the
  same pool (`HEAVY_SLOT_HELD_DIR`) is refused (exit 2: inside an exclusive command it would wait
  for its parent's exclusive lock, inside an ordinary one for a second slot while its parent keeps
  the first); give the outer command `--exclusive` instead. An unusable slot is passed by, as for
  every caller. If `exclusive.lock` cannot be used (not a regular single-link file, no descriptor
  left) or no slot can, the caller gives back what it holds and the run starts without a slot,
  with the usual `WARNING`, like every command in a pool that cannot be used.
  Until 2026-12-10 an exclusive run took every slot, and from the moment it held `exclusive.lock`
  no ordinary caller was admitted while it waited for the pool to empty. On 2026-12-09 one such
  request waited 95 minutes on the Studio for a command that ran for 141 minutes, and nobody was
  admitted in that time; 5.7 of the 8.2 hours that callers waited in that night were spent behind
  two exclusive requests (ops-meta `reviews/heavy-tests-20261209.md`). What is given up: no command
  has the host to itself. A load test that takes the load over `max_load` keeps new callers out
  through the load gate (the pool is not idle, the test holds a slot) while the commands that
  already run go on; a benchmark measures beside them. Simulator, GUI and browser suites have a
  lane of their own (`coordination/rules/common.md`, "Test budget": `heavy-slot --dir
  ~/.cache/heavy-slot/gui --slots 1 --max-load 0 -- heavy-slot -- <command>`); that lane and
  `--exclusive` do not exclude each other. Callers that already waited when this version was
  installed run the old code. An exclusive one still takes every slot it can get and waits for
  the rest, while new callers no longer make way for it. An ordinary one still makes way for
  whoever holds `exclusive.lock`: it waits while a new exclusive run lasts although slots are
  free, and logs that time as `exclusive`.
- **Status.** `--status` prints a first line `load <load1> max_load <x> gate open|closed|off cores <n>`,
  then the slot lines, a `held_above <n> …` line while slots above a lowered count are held, an
  `exclusive held …` line while an exclusive run is in progress, one
  `waiting …` line per waiter and one `stopped …` line per stopped waiter. `--status --json` prints
  `host`, `cores`, `load1`, `max_load`, `gate`, `slots`, `held`, `held_above`, `waiting` (stopped
  waiters left out), `waiting_exclusive` (the `--exclusive` ones among them, told by the end of their
  label; the work app counts them as one at most), `stopped`, `exclusive`, `slot_states`, `waiters` and `stopped_waiters`;
  `load1` is the load as above, not the load average (the name is older). coord-watchdog sends `load1 cores slots held held_above waiting waiting_exclusive stopped max_load` with its work-app
  heartbeat and reports a waiter stopped for an hour (`waiter-stopped`)
  (`held_above` only when the status has it), and the work app places runs
  with host `any` on the less loaded host (work-ledger `docs/runs-api.md`, "Host placement").
- **Waiting message.** A caller that has to wait prints a second line: how many other callers
  already wait, and that the wait counts against every time limit around the call. The count
  leaves out the `ps` probe of `--status` (nothing slow on the retry path), so a waiter that
  exited and is not reaped yet may still be counted. From 2026-12-07 to 2026-12-09, 626 of
  1,590 slotted commands had the form `timeout N heavy-slot -- <command>`; with a queue of an
  hour the limit ends the run while it waits or shortly after it started, and the CPU time is
  lost (19 runs in those three days). The limit belongs inside (`heavy-slot -- timeout N
  <command>`), and a run that can outlast the caller's own tool limit starts in the background.

## Admission log and `--stats` (2026-12-09)

The owner on 2026-12-09, with 15 to 19 test runs waiting for a slot: "das sind wohl immer noch zu
viele". Measured from the workers' transcripts for 2026-12-07 to 09 (ops-meta
`reviews/heavy-tests-20261209.md`): 389 suite-level runs in 133 worker sessions, three quarters of
them in sessions with three or more, and 19 runs that were killed by a `timeout` around heavy-slot
after waiting for most of it. That count took a transcript analysis; heavy-slot now keeps it itself.

- **Admission log** (macOS only, see the end of this point). Every admission appends one JSON
  line to `<dir>/log/<YYYY-MM-DD>.jsonl`:
  `t` (local time with offset), `event` (`start`), `host`, `pid`, `slot`, `waited_s`, `waited_by`,
  `label`, `exclusive`, `cmd`, `cwd` and `run` (`AGENT_RUN_NAME`, empty outside agent-run).
  `waited_by` (since 2026-12-10) splits the wait into seconds per reason: `load` (the load gate was
  closed and the pool busy, the caller still measured (about six seconds) or another
  command had just been admitted (five seconds), or the one slot a closed gate leaves went to another caller), `slots`
  (no free slot) and `exclusive` (an exclusive caller waited for another exclusive run; from a
  caller that runs the code of before 2026-12-10, also one that already waited when the change
  was installed: the time it made way for an exclusive run). Each attempt to get a slot
  says what held it back, and the time until the next attempt counts for that reason. A caller that
  gives up after `--max-wait` writes the same line with `event` `gave_up` and no `slot`. A nested
  call that reuses its parent's admission is no admission and writes nothing; neither does a
  command that runs without a slot.
  When the command has ended, a second line closes the admission: `event` `end`, the admission's
  fields again (so the line stands for itself), `t` the time of the end, `started` the `t` of the
  admission's line, and `held_s` the seconds in between. The line is in the file of the day on
  which the command ended. A give-up has no end line.
  `cmd` is the command line with the value of every `NAME=value` word left out (`env TOKEN=... sh`),
  at most 40 words of 80 characters and 400 characters in all. Every other argument is kept as
  typed, so a secret passed as a plain argument would land in the log (as it is visible in `ps`
  while the command runs): pass secrets through the environment or a file.
  The lines name working directories and command lines, so the log is kept like a shell history
  file: heavy-slot creates the folder with mode 700 and the day files with 600, and it writes only
  into a folder and a file that belong to the calling user, whose mode bits give group and others
  nothing and that carry no ACL. An ACL can open a mode-700 folder to other accounts: heavy-slot
  asks libc for it (`acl_get_fd_np` through `ctypes`), and no answer counts as an ACL. Where the
  folder fails this, nothing is written. A day's file that fails it, or has a second link, gets
  no line. heavy-slot changes neither: no mode, no owner, no name. When several admissions
  create a day's file at the same moment, macOS tells all but one of them that there is no such
  file; heavy-slot then opens it once more, and only a second failure costs the line.
  The same command lines are visible to every local user in `ps` while the commands run.
  Mounts are not examined: putting one at the log's path takes root or the user, and then that
  is where the log is.
  The files are JSON Lines: one object per line, nothing else, a few hundred bytes each (a day
  with 300 admissions and their ends is about 0.3 MB, a year about 100 MB). heavy-slot only ever appends: it
  removes no day file and nothing else in the folder. The files are the user's, like a shell
  history; `find ~/.cache/heavy-slot/log -maxdepth 1 -type f -name '20[0-9][0-9]-[01][0-9]-[0-3][0-9].jsonl'
  -mtime +30 -delete` drops the day files older than a month and nothing else. A write that was cut short (disk full) leaves a record without its
  newline, and the next one follows on the same line: `--stats` reads every whole record of
  such a line.
  The log is information only, and no caller waits for it. heavy-slot builds the line, and a
  detached process appends it: a first child closes everything it inherited (the
  caller's pipes and terminal; of the slot locks a copy stays with the process that waits for the
  command's end, see "Behaviour"), starts the writer and exits, and heavy-slot waits only for that
  child before it becomes the command or gives up: about 3 ms (on the Studio a median of 2.8 ms
  and a longest of 4.4 ms in 300 calls; 2.1 ms before the end line had its own process). So the
  writer holds no slot, keeps no pipe open
  and is nobody's child: an orphan belongs to launchd, and the command never sees it. The
  admission's line is done within milliseconds. For the end line the first child starts a
  second process beside the writer, detached in the same way: it asks the kernel to tell it
  when the command's process ends (kqueue; the command has heavy-slot's pid), sleeps until then
  and appends the end line. It sleeps in `/`, so that it keeps no folder or volume busy that
  the command has left (in the caller's folder only when the pool is given by a relative path). It does not wait for the writer, so an admission's line that is slow
  to write is no part of `held_s`, and the two lines of a command that ends within milliseconds
  can stand in either order. That is one more process per running command and no CPU; in `ps`
  it has heavy-slot's own command line and parent 1, like a caller that waits for a slot, so
  read the queue from `--status` and not from `ps`. A log that hangs costs that line and nothing
  else: an alarm ends each of the two processes after 10 seconds of writing its line (SIGALRM; a
  wait that no signal interrupts lasts as long as it lasts, and delays nobody), and the first
  child, which never touches the log, has the same alarm. No alarm runs while the second process
  waits for the command. The first child and the writer stay in the caller's process group, and
  a kill of that group (SIGKILL) ends them with the command. The second process leaves the group
  (a session of its own, `setsid`; since 2026-12-15): such a kill ends the command, and the end
  line is written all the same (102 of 197 heavy-slot runs of Codex workers from 2026-12-10 to
  15 had none, because Codex cleans up the process group of a command; Claude workers: 3 of
  1 317). The signal that ended the command is not in the line: the second process is no parent
  of the command and the kernel tells it only that the command ended. What ends a group
  politely (SIGINT, SIGTERM, SIGHUP, SIGQUIT: Ctrl-C, a tool's time limit, a closed terminal)
  they let pass, from the first child on, so a run that was cut off has both of its lines; the
  writer is done within its 10 seconds, and the second process goes as soon as the command has
  gone. A folder or file that cannot be used (not a directory, a symlink, a FIFO, read-only, disk full)
  is skipped without a message. No line either when no process can be started, or when the
  first child cannot list its descriptors (`/dev/fd`; a full descriptor table): then nobody
  could say that all of them are closed.
  The line goes to the pool of the admission or nowhere. The writer finds the pool by its path
  again, some milliseconds later, so heavy-slot notes which directory the path names when it
  builds the line (one `stat`), and the writer creates the folder and writes only below that
  directory. When the path names another directory by then (a symlink in it was pointed
  elsewhere), nothing is created or written.
  So a line can be missing, and `--stats` then counts one admission less, or one end less: the
  log may undercount, and it never holds up or fails a command.
  Why macOS only: the design rests on orphans going to process 1. On Linux an orphan can come
  back to heavy-slot itself (when it is process 1 of a container, or a child subreaper) and would
  then be a child of the command, and finding that out takes a system call (`prctl`) that a
  seccomp filter may answer with a signal instead of an error. So heavy-slot writes no log on
  other systems and starts no process for it there. The hosts it serves run macOS; `--stats`
  reads the files on any system.
- **`--stats [DAYS]`** (default 7, at most 366) reads those files and prints one line per day that
  has a readable one, newest first: `day`, `runs` (admissions), `gave_up`, `wait_median_s` and
  `wait_max_s` (median and longest wait of the admissions), `waited_h` (all waiting of the day
  added up, give-ups included), `held_h` (the time between admission and end, added up over the
  commands that ended that day), the five names with the most admissions, the five with the
  most slot time and, last, the wait of the day per reason in minutes (`load`, `slots`,
  `exclusive`, and `unknown` for lines without `waited_by`; reasons without wait are left out, `-`
  when there is none).
  The name is the agent-run name, else the `ws-*` folder of the working directory, else its last
  part. `--stats --json` prints `host` and `days`, each day with `day`, `runs`, `gave_up`,
  `wait_median_s`, `wait_max_s`, `waited_s`, `by_run` (admissions per name), `ended` (end lines),
  `held_s`, `held_by_run` (seconds per name) and `waited_by_s` (seconds per reason, with
  `unknown`). Lines that are not JSON objects are skipped. A
  name with far more admissions than it has slices repeats heavy runs; a name with hours of slot
  time and few admissions runs whole suites or long jobs.
- **Known limits.** The review of the log did not end with a clean round, and the owner took
  it live as it is on 2026-12-09. Three findings are open; none of them occurs on studio or
  atlas, where the pool is a plain folder on the local disk that belongs to the user:
  heavy-slot notes the pool's directory right after the admission and not in the same step,
  so a symlink in the pool's path that is pointed elsewhere in exactly that moment sends the
  line to the other directory's log. That one `stat` is done by the caller and has no time
  limit: on a file system that hangs it would hold the command back (the slot lock in the same
  folder was taken just before). And the writer opens the pool's folder for reading, so a pool
  the user may enter but not list gets no log.
  Limits of the end line: it is about the command's first process, not about the slot. A
  command that ends and leaves children with the lock descriptor keeps the slot longer than
  `held_s` says, and `--status` shows that. `held_s` does not count time the host was asleep.
  `held_h` of a day only knows the runs that have an end line: none for a run whose process
  group was killed before 2026-12-15 (or where a sandbox refuses `setsid`), for one that was
  admitted by a heavy-slot from before the end line, or for one that still runs. And a signal to the group in the first instant of an admission, before
  the first child has set the polite signals aside, can still cost both lines.

## Slot width (2026-12-09)

A slot stands for four CPUs. The coordination rules allow a test run at most four parallel workers
(`coordination/rules/common.md`: "not -n auto"), but nothing held a command to that when the count
came from the repo's own configuration. Owner 2026-12-09, after the first look at the admission
log: a client frontend's `addopts` say `-n auto`, its conftest answers that with up to eight workers,
and one such run beside three others took the Studio's load to 18, over the threshold of 16, while
a slot was free.

- **What the command gets.** An admitted command (an `--exclusive` one too, since 2026-12-10: it
  holds one slot) has `PYTEST_XDIST_AUTO_NUM_WORKERS=4` and
  `PYTHON_CPU_COUNT=4` in its environment. pytest-xdist takes the first for `-n auto` and
  `-n logical`. Python 3.13 and later answers `os.cpu_count()` and `os.process_cpu_count()` with
  the second: that reaches a repo that works out its worker count itself (a client frontend's
  `pytest_xdist_auto_num_workers` hook) and the default size of Python's process and thread pools.
- **What stays as it is.** A count on the command line (`pytest -n 8`), and everything that asks
  neither pytest-xdist nor Python: `xcodebuild`, `cargo`, native thread pools.
- **Saying otherwise.** A variable the caller has set, also to an empty value, is left alone:
  `PYTHON_CPU_COUNT= PYTEST_XDIST_AUTO_NUM_WORKERS= heavy-slot -- <command>` runs the command with
  the machine's count.
- **Where heavy-slot sets nothing.** For a command that runs without a slot (`WARNING … running
  WITHOUT a slot`) and for a nested call that reuses an admission. What is in the environment
  already stays there in both cases: the caller's own values, and inside an admission the width
  that the outer call set.
- **heavy-slot itself counts the machine** (`sysconf`, not `os.cpu_count()`): the default
  `max_load` and `cores` in `--status` are the same inside a slot as outside.
- **Limits.** Python before 3.13 ignores `PYTHON_CPU_COUNT`: plain `-n auto` is still held to four
  there by the first variable, a conftest that counts the CPUs itself is not.

## Behaviour

- The slots are `slot-0.lock` … `slot-<N-1>.lock` in the slot directory.
  heavy-slot takes the first free one with `flock`, writes a holder line
  (`pid`, start time, label) into it and then *becomes* the command
  (`exec`), passing the locked descriptor on. There is no wrapper process:
  the command has heavy-slot's pid, receives every signal directly (Ctrl-C,
  a tool timeout, `kill`) and exits with its own status.
- A slot must be a regular file with exactly one filesystem link.
  heavy-slot rejects symlinks, hard-linked files and special files as
  unusable slots and continues trying the other slots. `--status` lists
  rejected entries as `unavailable` and reads holder metadata from the same
  descriptor it checks for a lock. After probing, it verifies that the slot
  name still points to that file. Changed entries show as `unavailable`, and
  waiter diagnostics omit their holder metadata.
- After acquiring a lock, heavy-slot checks that the slot name still points
  to the locked file and that the file still has one link. If this check
  fails because the entry changed, heavy-slot releases the lock and retries
  within the original wait budget.
- The slot stays taken as long as any process holding that descriptor
  lives: the command and the children it starts without closing inherited
  descriptors (shell children do; Python's `subprocess` closes them by
  default). On macOS it also stays taken until the command itself has ended when the command closes
  the descriptor (since 2026-12-28): `ssh` closes everything it inherited, and `heavy-slot --exclusive --
  ssh …` ran without its slot. The detached process that waits for the command's end to
  write the end line ("Admission log") keeps a copy of the lock descriptors until then. It is no
  parent of the command: the command still has heavy-slot's pid, terminal and process group, so signals,
  Ctrl-Z and the exit status need no forwarding. If that process is killed, the command's own
  descriptor holds the slot as before; if the command is killed, the process sees it and lets go.
  When neither it nor `/dev/fd` is to be had, and on other systems, a command that closes the descriptor
  loses its slot. The kernel releases the lock when the last of them exits in any
  way, also `kill -9`, so a slot never stays stale. A daemon started from a
  shell inside the slot keeps the slot until it stops; `--status` then shows
  the original holder line.
- When acquisition needs to retry: one line on stderr (`no free slot, waiting (holders:
  …)`) and one with the number of other waiters and the time-limit hint (see "Waiting message"),
  then a retry every 2 s (every quarter of `--max-wait` when that is
  shorter). The last sleep is capped at the remaining wait time. A slot
  acquired after `--max-wait` seconds (e.g. by a waiter that was suspended) is given back:
  heavy-slot exits 75 and does not run the command; `--max-wait 0` waits
  forever. Both `--max-wait` and `HEAVY_SLOT_MAX_WAIT` require finite,
  nonnegative seconds. Invalid values are rejected before accessing slots or
  running the command.
- The command gets `HEAVY_SLOT_HELD=<slot file>`,
  `HEAVY_SLOT_HELD_DIR=<canonical pool directory>` and
  `HEAVY_SLOT_HELD_FD=<inherited descriptor>`, and the two variables of
  "Slot width" above. A nested call can reuse
  admission when the slot belongs to its requested pool and the descriptor
  still holds that slot. It verifies the slot name again after confirming
  the lock. If the entry changed, it acquires a slot normally and leaves
  the inherited descriptor with the outer command. Directory symlink
  aliases refer to the same pool.
  Before exec, heavy-slot makes the descriptor inheritable for both fresh
  and reused locks. If it cannot preserve the descriptor, it reports the
  error and exits 127 before launching the command.
  A launcher that closes the lock descriptor makes its nested call go
  through normal acquisition, which can wait while the parent holds the slot.
- A slot directory that cannot be created, or a pool where every slot is
  unusable before the deadline, produces a `WARNING … running WITHOUT a slot` line,
  and the command runs (`HEAVY_SLOT_HELD=none`). Nested calls after an
  unguarded launch try to acquire a slot using their own settings. Warnings go to stderr
  and are lost when the caller closed it. The cap is a load brake;
  blocking a worker's gates because of a configuration slip would be worse.
- Right after it is taken, the lock descriptor is moved off the low
  descriptors: to the lowest free one at or above 200, else (descriptor limit
  below 200, or everything from 200 up in use) to the highest free one above
  2. This keeps it out of the way of scripts that reuse low descriptors
  (`exec 3>&1`), and a closed standard stream stays closed. If no move is
  possible it stays where it is when that is above 2; if it sits on fd 0-2,
  heavy-slot gives the slot back and runs the command without one (the
  second fail-open case, `WARNING` as above). SIGPIPE and SIGXFSZ get their
  default disposition back (Python ignores them).
- Exit codes of heavy-slot itself: 75 no slot in time, 127 the command
  cannot be started, 2 usage error. A failed launch releases a newly
  acquired slot even if launch setup raises and the Python caller keeps
  running. The holder line is information only: if it cannot be written
  (disk full), the command still runs.
- heavy-slot does not renice the command; the runners start their workers
  with `nice -n 5` (see below).

## Settings

| Option | Environment | Default |
|--------|-------------|---------|
| `--slots N` | `HEAVY_SLOTS` | 3 |
| `--dir PATH` | `HEAVY_SLOT_DIR` | `~/.cache/heavy-slot` |
| `--max-wait SEC` | `HEAVY_SLOT_MAX_WAIT` | 7200 |
| `--max-load LOAD` | `HEAVY_SLOT_MAX_LOAD` | CPU count less 4 (0 disables the gate) |
| `--exclusive` | | off |
| `--label TEXT` | | executable basename |
| `--stats [DAYS]` | | off (7 days when given without a number) |
| | `HEAVY_SLOT_CONFIG` | `~/.config/heavy-slot/config` (`slots`, `max_load`) |

Both `--slots` and `HEAVY_SLOTS` (and `slots` in the config file) accept integers from 1 through 64.
Values outside that range are rejected before constructing slot paths for either
status or acquisition.

The default label is the executable's basename. Labels are limited to
120 characters, with nonprintable characters replaced by spaces. An explicit
`--label` is visible in status and waiter diagnostics while the slot is held,
and remains in the lock file until the next command overwrites it. Use
non-sensitive text for explicit labels.

Every caller must use the same directory and slot count, or the cap is per
group; the per-host config file keeps them equal without environment variables, also for callers
that already wait when it changes. A slot stands for four CPUs ("Slot width"); with the load gate
in front, the 16-core Studio has five slots and atlas (18 cores, 128 GB) six.

## Use in the coordination runners

agent-run (`tools/agent-run`) puts `tools/heavy-slot/bin` first on every worker's PATH, so briefs and
rules can say `heavy-slot -- <command>`. The rules are in `coordination/rules/common.md`,
`claude-common.md` and `codex-common.md` ("Load cap").

Before the cutover, `~/workspaces/ws-work-planning/coordination` (not a git repository):

- `codex/run.sh` creates `~/.cache/heavy-slot`, passes it to Codex as a
  writable directory (`--add-dir`) and starts `codex exec` under `nice -n 5`;
  `codex/COMMON.md` tells Codex jobs to run full suites and cold builds
  through heavy-slot, with `pytest -n 4` at most, and to keep the shared
  `~/.cache/uv` instead of a per-job `UV_CACHE_DIR`.
- `katharina/run.sh` starts Claude workers and merge clerks under
  `nice -n 5`; `claude-common.md` and `katharina/_rules-common.txt` carry the
  same heavy-slot rule.

## Tests

```sh
cd tools/heavy-slot && python3.14 -m unittest discover -s tests -t .
```

Hermetic: a throwaway slot directory, no config file, the load gate off unless a test sets a
threshold (`--max-load 0.000001` closes it, a huge one opens it), real `flock` contention between
heavy-slot processes and the test process. The suite needs Python 3.11+;
the tool itself runs with 3.9+ (`/usr/bin/python3` included, which
sandboxes may resolve `python3` to). The tests that need the admission log are skipped outside
macOS.
