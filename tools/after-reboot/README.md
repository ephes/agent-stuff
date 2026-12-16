# after-reboot

Runs right after the GUI login that follows a reboot of studio or atlas, checks the host and
restarts what failed, so nobody has to run a command by hand (owner 2026-12-16; analysis: ops-meta
`reviews/reboot-resilienz-20261216.md`). Started by the chezmoi LaunchAgent
`de.wersdoerfer.after-reboot` (RunAtLoad, so at every login, and every 10 minutes after that; a
run for a boot already handled returns at once).

## What it does

For each boot once, for up to `AR_DEADLINE_MIN` (20) minutes, every `AR_INTERVAL_S` (20) seconds,
until every check passes:

| Check | ok when | Repair |
|---|---|---|
| network | DNS answers for `AR_NET_HOST` (github.com) | waits |
| ssh-agent | `ssh-add -l` shows at least as many keys as this host had before (learned in `state.json`, also by a `missed` run); the exit code of `de.wersdoerfer.ssh-add-keychain` counts only while no count is learned, because `ssh-add --apple-load-keychain` also exits 1 without a word when every key is loaded (studio and atlas, 2026-12-16) | kickstarts the job again, up to 5 times, 30 s apart; keys there but no count learned and still exit 1: a hint, and the count is learned for the next boot |
| tunnel | 127.0.0.1:`AR_TUNNEL_PORT` (21443) accepts (`eu.example.client.interactive-tunnel` on studio, `de.wersdoerfer.staging-socks` on atlas) | waits (both are KeepAlive jobs) |
| client-relay-sync | its last exit is 0 | kickstarts it once the tunnel is open, up to 2 times |
| PAC server | `AR_PAC_URL` answers 200 | waits (KeepAlive job) |
| agent-run | `agent-run after-boot --json` exits 0 and nothing is pending | runs it once network and ssh keys are there (a restarted clerk fetches and pushes at once): attempts the reboot killed are settled, their runs restarted as `work run restart` would (coordinator token from `~/.config/work/env`) and started here; see the agent-run README. Runs it skipped (e.g. run as `vibe`) or the work app refused become a hint for the owner |

A check whose LaunchAgent is not loaded on the host is skipped. Hints, which do not block:

- a Chromium browser (Helium, Chrome, Brave, Arc, ...) that started before the PAC server took the
  direct route; git.example.invalid answers that with 503. Remedy: restart the browser or
  `chrome://net-internals/#proxy` → "Re-apply settings" (chezmoi README, "client proxy after a
  reboot");
- other `de.wersdoerfer.*`/`eu.example.*` LaunchAgents with a last exit ≠ 0 (coord-watchdog's exit 1
  means findings and is left out).

A boot first seen more than `AR_WINDOW_MIN` (60) minutes after the login (loginwindow's start), for
example right after the agent was installed, is only recorded as `missed`: nothing is kickstarted,
restarted or noted.

## Result

- `~/.local/state/after-reboot/latest.txt`: German checklist (`ok`, `offen`, `Handgriff nötig`,
  `Hinweis`); `latest.json` the same as data; `state.json` the per-boot memory;
- stdout, i.e. `~/Library/Logs/after-reboot.log`;
- a note on the work item `AR_WORK_ITEM` (`reboot-resilience`; set it empty to disable) once per
  boot; a note the work app refused is sent by a later LaunchAgent interval;
- a macOS notification (`osascript`) when something is left or a hint applies (`AR_NOTIFY=0`
  disables).

coord-watchdog reports separately when the Studio booted after the coordinator's last heartbeat
(`host-rebooted`): the coordinator's 30-minute check is a session job and needs `coordinator-start`.

## By hand

```sh
~/projects/agent-stuff/tools/after-reboot/bin/after-reboot --dry-run   # read and print only
~/projects/agent-stuff/tools/after-reboot/bin/after-reboot --force     # check and repair the current boot again
```

`--once` makes one pass without waiting. Settings are `AR_*` environment variables (`STATE_DIR`,
`WINDOW_MIN`, `DEADLINE_MIN`, `INTERVAL_S`, `TUNNEL_PORT`, `PAC_URL`, `NET_HOST`, `WORK_ITEM`,
`WORK_BIN`, `AGENT_RUN_BIN`, `PYTHON_BIN`, `NOTIFY`).

## Not done here

- macOS updates: `/Library/Preferences/com.apple.SoftwareUpdate` installs macOS updates by
  itself; with FileVault the host then waits at the login. Whether to change that is the owner's
  decision (report, section 5.7).
- The coordinator session itself is not restarted: a Claude Desktop scheduled task starts a new
  session on a time schedule, created in the app; it does not resume the coordinator session.

## Tests

`cd tools/after-reboot && python3.14 -m unittest discover -s tests -t .` (a fake host; no
launchctl, ssh-agent, network or work app).
