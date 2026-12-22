# codex-quota-guard

Refuses Codex work while the Codex subscription limit is used up, or while nobody
knows whether it is. Python 3 stdlib only.

Codex does not stop at 100% of its rate-limit window when the account has
paid credits: the call runs and spends credits. On 2026-11-01 a coordinator
started two reviews and a worker two days after the weekly window had filled,
because nothing refused.

The guard asks the logged-in Codex CLI for the account's current windows
(`codex app-server`, request `account/rateLimits/read`; the same live source as
`work usage collect-codex`). That request starts no thread and no turn: no
model call, no subscription use, no credits. The CLI runs in its own process
group with `CODEX_HOME` set to the guard's Codex home and only the variables
codex-review-loop passes to Codex (`HOME`, `PATH`, locale, proxy and CA
settings; no `NODE_OPTIONS`, no `OPENAI_BASE_URL`). After the reply, or after
10 seconds without one, the guard kills the whole group (`codex` is usually a
launcher whose native child shares its pipes), so a hanging app-server costs
at most those 10 seconds and leaves no process behind. It is started through
`/bin/sh -c 'exec ...'`, so an `exec` that macOS Gatekeeper holds for a
dialog (a quarantined binary) waits inside the child, where the deadline
reaches it. A SIGTERM or SIGHUP to the guard during the probe (left at their
default by the caller) kills the group at once and then ends the guard by
that signal, as before. The reading counts from the moment the reply arrives.

When the live reading fails (no `codex` binary, a start error, a refusal such
as "not logged in", no usable windows, no reply in time) the guard falls back
to the newest reading in Codex's own session records
(`$CODEX_HOME/sessions/**/rollout-*.jsonl`, default `~/.codex`) and says why
in its message (`via session records (live reading failed: ...)`). It blocks
while any window (weekly or 5-hour) is at or above the limit, a value above
100% included, and its reset time has not passed. A window without a reset
time counts as ending its full length after the reading.

A fallback reading decides only while it is at most 30 minutes old. An older one
proves nothing (another host may have used up the rest since), so the guard
blocks with `Codex limits unknown: the newest reading is from <time> UTC, not
from the last 30 minutes (live reading failed: ...)`. A short failure right
after other Codex work therefore holds nothing up. Only the windows and the observation time are read; no
session content, account id or credit balance.

```sh
tools/codex-quota-guard/bin/codex-quota-guard            # exit 0 OK, 3 blocked
tools/codex-quota-guard/bin/codex-quota-guard --json     # machine-readable status
tools/codex-quota-guard/bin/codex-quota-guard --quiet    # print only when blocked
```

| Variable | Effect |
|----------|--------|
| `CODEX_QUOTA_ALLOW_CREDITS=1` | Do not block (the owner decided a credit-funded run is fine); the message still says so |
| `CODEX_QUOTA_MAX_PERCENT` | Block from this percentage instead of 100 (0 < value <= 100) |
| `CODEX_HOME` | The Codex home: its login answers the live reading, its session records are the fallback |
| `CODEX_QUOTA_LIVE=0` | Skip the live reading and read only the session records, at any age (tests, or a host whose `codex app-server` hangs) |
| `CODEX_QUOTA_CODEX_BIN` | The `codex` executable for the live reading (default: `codex` on `PATH`) |

`--json` prints `blocked`, `message`, `observed_at`, `windows`, `source`
(`codex app-server`, `session records`, or `null` without a reading) and
`live_error` (why the live reading failed, else `null`). A block message keeps
the fixed shape `Codex <window> limit is at <n>% until <time> UTC (reading from
<time> UTC)` that agent-run passes on (`GUARD_BLOCK_RE` in
`tools/agent-run/agent_run/launch.py`), as does `Codex limits unknown: ...` up to
its time; the source follows it.

Without a live answer and without any session records (a fresh machine) it does
not block and says the limit was not checked, with the live failure. Records
without a usable reading block as unknown. The fallback is only as fresh as the last Codex session on this
machine; Pi's openai-codex calls draw on the same subscription but write no
Codex records, which the live reading does see.

Users: `codex-review-loop` and `pi-review-loop` call it before every review
(`PROVIDER_ERROR`, `failure_kind` `quota` for Codex), and `agent-run` runs it
(`--quiet`) right before every Codex start. Each call may take up to the 10
seconds of the live deadline. Launchers outside this repository that start
`codex exec` directly must call it first.

Tests: `cd tools/codex-quota-guard && python3.14 -m unittest discover -s tests -t .`

In the session records, observations are ordered by their UTC event time within each file and across
files, among the 20 most recently modified session files, independent of
physical line order. Equal times retain the
first observation (files are considered in descending mtime/name order).
Unrepresentable UTC instants are ignored. Records larger than 1 MiB including the newline are drained
with bounded reads and skipped; later valid quota observations remain usable.
