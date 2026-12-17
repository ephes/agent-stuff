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
| tunnel | 127.0.0.1:`AR_TUNNEL_PORT` (21443) accepts, checked when one of the `AR_TUNNELS` jobs is loaded (default `de.wersdoerfer.staging-socks`; the site file adds studio's tunnel job) | waits (KeepAlive jobs) |
| relay sync | the `AR_RELAY_SYNC` job's last exit is 0 (no job configured: skipped) | kickstarts it once the tunnel is open, up to 2 times |
| PAC server | `AR_PAC_URL` answers 200 | waits (KeepAlive job) |
| agent-run | `agent-run after-boot --json` exits 0 and nothing is pending | runs it once network and ssh keys are there (a restarted clerk fetches and pushes at once): attempts the reboot killed are settled, their runs restarted as `work run restart` would (coordinator token from `~/.config/work/env`) and started here; see the agent-run README. Runs it skipped (e.g. run as `vibe`) or the work app refused become a hint for the owner |

A check whose LaunchAgent is not loaded on the host is skipped. Hints, which do not block:

- a Chromium browser (Helium, Chrome, Brave, Arc, ...) that started before the PAC server took the
  direct route; the host behind the proxy (`AR_PROXY_HOST`) answers that with 503. Remedy: restart
  the browser or `chrome://net-internals/#proxy` → "Re-apply settings" (the proxy section of the
  chezmoi README);
- other LaunchAgents with a last exit ≠ 0 whose label starts with `de.wersdoerfer.` or one of the
  `AR_LABEL_PREFIXES` (coord-watchdog's exit 1 means findings and is left out).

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
`WORK_BIN`, `AGENT_RUN_BIN`, `PYTHON_BIN`, `NOTIFY`, `TUNNELS`, `RELAY_SYNC`, `LABEL_PREFIXES`,
`PROXY_HOST`).

## Site file

Labels and hosts that belong to one site, not to this public tool, are not in the code: the
private, chezmoi-managed `~/.config/agent-stuff/site.env` (`AGENT_STUFF_SITE_ENV` names another
file) holds them as `KEY=VALUE` lines, the environment wins over it. Without the file only the
neutral defaults apply (tunnel `de.wersdoerfer.staging-socks`, no relay sync job, prefix
`de.wersdoerfer.`, PAC server root `http://127.0.0.1:21444/`, no proxy host). Keys:

| Key | Meaning |
|---|---|
| `AR_TUNNELS` | comma list of tunnel job labels |
| `AR_RELAY_SYNC` | label of the relay sync job (empty: none) |
| `AR_LABEL_PREFIXES` | comma list of label prefixes besides `de.wersdoerfer.` for the exit hints |
| `AR_PAC_URL` | the PAC URL the PAC server serves |
| `AR_PROXY_HOST` | the host the browser hint names |

## Not done here

- macOS updates: `/Library/Preferences/com.apple.SoftwareUpdate` installs macOS updates by
  itself; with FileVault the host then waits at the login. Whether to change that is the owner's
  decision (report, section 5.7).
- The coordinator session itself is not restarted: a Claude Desktop scheduled task starts a new
  session on a time schedule, created in the app; it does not resume the coordinator session.

## Tests

`cd tools/after-reboot && python3.14 -m unittest discover -s tests -t .` (a fake host; no
launchctl, ssh-agent, network or work app).
