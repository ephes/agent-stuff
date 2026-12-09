# heavy-slot

Machine-wide cap for heavy commands (full test suites, cold dependency builds)
of parallel agent workers. Python 3 stdlib only.

```sh
H=~/projects/agent-stuff/tools/heavy-slot/bin/heavy-slot   # on PATH as `heavy-slot` in agent-run workers
$H -- just test                      # waits for a free slot and a load below the threshold, then runs
$H --label "daybook gates" -- sh -c 'just lint && just typecheck && just test'
$H --slots 2 --max-wait 600 -- uv run pytest -n 4
$H --exclusive --label "locust 200u" -- just loadtest   # load test: alone, every slot held
$H --status                          # load 9.80  max_load 16  gate open  cores 16, then one line per slot
$H --status --json                   # the same as one JSON object (coord-watchdog heartbeat)
$H -- timeout 3600 just test         # a time limit goes inside: around heavy-slot it also counts the wait
```

What goes through heavy-slot (coordination rules, `coordination/rules/common.md` "Load cap"): every test
run that may take longer than about a minute (full suites, gate chains and gate scripts, any
`pytest -n`, focused selections expected over a minute) and every cold dependency build; load tests
and benchmarks with `--exclusive`. Short focused tests run directly.

Why: the Studio's load peaked at 897 (2026-11-08) and 714 (2026-11-17) with
up to 71 GB of swap (2026-11-07/08) when nine Codex jobs plus merge clerks ran
their full suites and cold `uv`/`npm` builds at the same moment. A worker
mostly waits on the model; only its test and build steps need the CPU. The
cap lets as many workers run as before while at most N of them run a heavy
step at once.

## Load gate, per-host config, queue and exclusive runs (2026-12-09)

On 2026-12-08 the Studio sat at load 105: three slots were not enough of a brake once load tests
and long focused pytest runs ran beside the slotted suites. Since then:

- **Load gate.** A slot is taken only while the 1-minute load average is below `max_load`
  (default: the CPU count). Exception: when no slot of the pool is held, the next caller is admitted
  whatever the load, because that load does not come from heavy steps and holding back would only
  starve the queue. Waiting callers say why (`load 18.20 >= max_load 16, waiting` or `no free slot,
  waiting`). While the gate is closed every caller competes for the same slot (the first usable
  one), so two callers that both saw an idle pool cannot both start.
- **Per-host config.** `~/.config/heavy-slot/config` (`HEAVY_SLOT_CONFIG` overrides the path; chezmoi
  renders it per host: studio `slots = 3`, `max_load = 16`; atlas `slots = 4`, `max_load = 18`):

  ```text
  slots = 3
  max_load = 16
  ```

  Precedence: option, environment, config file, default. An empty environment variable counts as
  unset (as before). In the file an unknown key or an empty value is a usage error (exit 2), as is an
  invalid value in the file or the environment; an unreadable file gives a warning and the defaults.
- **Queue.** A waiting caller writes an entry `<dir>/waiting/<pid>-<ns>.wait` (holder line: pid,
  start time, label; written under a draft name and published by rename) and removes it before the
  command runs or when it gives up. It holds no descriptor for it, so the registry never costs a
  caller its admission. `--status` lists the entries of live processes and removes those whose
  process is gone (a waiter killed with `kill -9`); a reused pid can keep a stale entry visible until
  that process ends.
- **Exclusive runs.** `--exclusive` first takes `<dir>/exclusive.lock` (its own pool of one, so
  exclusive runs queue behind each other), then every slot, keeping each one it gets while it waits
  for the rest. From the moment it holds `exclusive.lock`, ordinary callers take no freed slot (they
  wait with `exclusive run, waiting`). The load gate does not apply. The command holds the exclusive
  lock and every slot; nested ordinary heavy-slot calls inside it reuse that admission. An
  `--exclusive` call inside any heavy-slot command of the same pool (`HEAVY_SLOT_HELD_DIR`) is refused
  (exit 2: it would wait for its own parent's locks); give the outer command `--exclusive` instead.
  An ordinary caller that finds `exclusive.lock` taken right after it locked a slot gives the slot back
  and waits. It probes `exclusive.lock` by name each time; a probe that fails (no descriptor left,
  unusable file) counts as free (fail-open, like every other unusable part of the pool). If a slot cannot be used (not a regular
  single-link file, no descriptor left), the exclusive run gives back what it holds and runs without
  a slot, with the usual `WARNING`.
- **Status.** `--status` prints a first line `load <load1> max_load <x> gate open|closed|off cores <n>`,
  then the slot lines, an `exclusive held …` line while an exclusive run holds the pool and one
  `waiting …` line per waiter. `--status --json` prints `host`, `cores`, `load1`, `max_load`, `gate`,
  `slots`, `held`, `waiting`, `exclusive`, `slot_states` and `waiters`; coord-watchdog sends
  `load1 cores slots held waiting max_load` with its work-app heartbeat, and the work app places runs
  with host `any` on the less loaded host (work-ledger `docs/runs-api.md`, "Host placement").
- **Waiting message.** A caller that has to wait prints a second line: how many other callers
  already wait, and that the wait counts against every time limit around the call. The count
  leaves out the `ps` probe of `--status` (nothing slow on the retry path), so a waiter that
  exited and is not reaped yet may still be counted. From 2026-12-07 to 2026-12-09, 626 of
  1,590 slotted commands had the form `timeout N heavy-slot -- <command>`; with a queue of an
  hour the limit ends the run while it waits or shortly after it started, and the CPU time is
  lost (19 runs in those three days). The limit belongs inside (`heavy-slot -- timeout N
  <command>`), and a run that can outlast the caller's own tool limit starts in the background.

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
  default). The kernel releases the lock when the last of them exits in any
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
  `HEAVY_SLOT_HELD_FD=<inherited descriptor>`. A nested call can reuse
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
  second fail-open case, `WARNING` as above). A command that closes every
  inherited descriptor drops the slot early. SIGPIPE and SIGXFSZ get their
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
| `--max-load LOAD` | `HEAVY_SLOT_MAX_LOAD` | CPU count (0 disables the gate) |
| `--exclusive` | | off |
| `--label TEXT` | | executable basename |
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
group; the per-host config file keeps them equal without environment variables. Three slots of
`pytest -n 4` keep the 16-core Studio at about 12 busy cores for tests while interactive work stays
responsive; atlas (18 cores, 128 GB) has four.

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
sandboxes may resolve `python3` to).
