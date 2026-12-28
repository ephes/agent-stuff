# after-reboot

Runs right after the GUI login that follows a reboot of studio or atlas, checks the host and
restarts what it can (owner 2026-12-16; analysis: ops-meta
`reviews/reboot-resilienz-20261216.md`). Started by the chezmoi LaunchAgent
`de.wersdoerfer.after-reboot` (RunAtLoad, so at every login, and every 10 minutes after that; a
run for a boot and login already handled returns at once, one with open points takes them up again).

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
| agent-run | `agent-run after-boot --json` exits 0 and nothing is pending | runs it once network and ssh keys are there (a restarted clerk fetches and pushes at once): attempts the shutdown, reboot or logout killed are settled, their runs restarted as `work run restart` would (coordinator token from `~/.config/work/env`) and started here; see the agent-run README. Runs it skipped (e.g. run as `vibe`) or the work app refused become a hint for the owner |
| coordinations | active register read and any local Happy sends have an outcome | after the agent-run step: reads `work coord list --json` and sends `coordinator-start <topic>` to eligible existing Happy sessions. Shows the outcome and any manual steps in the checklist; malformed register rows are skipped, and an error in this step leaves the other checks alone |
| agent account | `AR_AGENT_USER` (`vibe`) is not in the primary group `staff` or `admin`, or does not exist here | macOS updates put it back into `staff` (27.3 and 27.3.1), and agent-run then starts no workers as it: runs `AR_AGENT_USER_REPAIR` (site file) once per boot, after network and ssh keys and not between 01:00 and 06:45 (no deploys; the 10-minute runs do it afterwards). Without that command, or when it did not help, the checklist names the one to run by hand (`AR_AGENT_USER_MANUAL`) |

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

## Open points later on

A Mac that starts without a network, or whose lid is closed during the check, still has points marked
`offen` at the end of the 20 minutes. The 10-minute runs take these up again, for as long as the
boot lasts: up to three passes each, 20 seconds apart, so keys loaded in the first pass let the ended
agent runs start in the next. While as much is open as before, such a run says nothing. Once fewer points are
open, it writes the checklist, the note and, if something is left, the notification again. A point that
needs a hand (`Handgriff nötig`) is not repeated on its own. A boot an older version left open
stays as it is.

## A login after a logout

A logout ends runs too. A new console login (`who`) in a boot already handled therefore starts a
short check: network, ssh-agent and agent-run, nothing else. Its checklist begins with "Nach
Abmeldung", replaces the boot's `latest.txt` and goes out as a note of its own. When no run was
affected and nothing is open, only the log gets a line. A login while the boot's check is still
unfinished continues that check.

## Result

- `~/.local/state/after-reboot/latest.txt`: German checklist (`ok`, `offen`, `Handgriff nötig`,
  `Hinweis`); `latest.json` the same as data; `state.json` the per-boot memory;
- stdout, i.e. `~/Library/Logs/after-reboot.log`, with a count for coordinations;
- a note on the work item `AR_WORK_ITEM` (`reboot-resilience`; set it empty to disable) once per
  boot, once more whenever fewer points are open than in the last note, and for a later login that has
  something to report. The checklist is split into multiple notes at the Work App's 4000-character limit.
  A note the work app refused is sent by a later LaunchAgent interval.
- a macOS notification (`osascript`) when something is left or a hint applies (`AR_NOTIFY=0`
  disables).

## Resume coordinations

The checklist has one line per active coordination with a registered lead session on this host.
`coordinator-start` registers the short hostname, and the checklist uses that value to select the
local leads. Each line gives the client, lead session ID, folder and link when present, and the
action to take. For a manual start, open the
registered link if available or find the existing session in its app using the topic and folder.
Send the line's `coordinator-start <topic>` in that session. The skill restores its recurring
check and heartbeat. A heartbeat from the current lead after boot marks that coordination active.
coord-watchdog reports separately: `host-rebooted` when the Studio booted after the configured
coordinator's last heartbeat, `coord-stale` for every other registered lead (not the Stamm, whose
heartbeat it checks separately) whose heartbeat is older than its age threshold.

- **Happy Desktop.** The installed `happy-agent` 2026.12.1 CLI offers daemon lifecycle commands.
  The local REST API can send to the existing agent. After-reboot uses the user's Unix socket
  and sends only when the registered local agent accepts messages, is `idle` with no open
  question, scheduled wait or archive, and its composer holds no draft text. It queues the
  command in the agent's last model and permission mode. Happy has no conditional send, so the
  status is read last, right before the send: a run the owner starts in that moment gets the
  command queued behind it, never mixed into it. A confirmed send means Happy accepted the
  message; the heartbeat confirms the coordination resumed. coord-watchdog uses the same send for a
  coordination that falls silent later, with its own message IDs. A boot-specific message ID
  deduplicates repeated sends, and `--force` keeps this boot's confirmed sends. An unavailable,
  busy or unexpected session keeps its manual instruction; after a send whose answer was lost it
  says to look in the session first. The register read runs after the agent-run step with its
  own 15-second timeout, so it can still add manual lines after `AR_DEADLINE_MIN`; no Happy send
  starts after the deadline. Happy's
  `happy://` and share links navigate to a conversation. [CLI source](https://github.com/slopus/happy-agent/blob/v2026.12.1/packages/happy-agent/sources/cli.ts)
  · [REST API recipe](https://github.com/slopus/happy-agent/blob/v2026.12.1/docs/recipe/happy-rest-api.md#message-an-agent-and-read-the-reply)
  · [Happy Desktop link handling](https://github.com/slopus/happy-desktop/blob/v2026.12.4/packages/happy-desktop-electron/sources/main/main.ts)
- **Claude Desktop.** The installed app (19.39161.1) registers `claude://`. Its bundled URL
  handler uses `claude://code/continue?session=local_…` for navigation and can ignore it when
  Desktop entry points are off. There is no documented shell or URL interface for submitting
  a prompt to an existing local Code tab session. The CLI's `--resume` addresses CLI transcripts
  and Desktop scheduled tasks open a fresh session. Open the existing Code tab session and
  send the command there. [Desktop feature comparison](https://code.claude.com/docs/en/desktop#cli-flag-equivalents)
  · [CLI reference](https://code.claude.com/docs/en/cli-reference)
  · [Desktop scheduled tasks](https://code.claude.com/docs/en/desktop-scheduled-tasks#how-scheduled-tasks-run)

If the register stays unavailable during the boot window, a later 10-minute run reads it once the
Work App is reachable again. Use `--dry-run` to preview the instructions without sending a
prompt. Combine it with `--force` to preview a boot that's already been handled.

## Starting work from another session

Claude Desktop attributes cross-session messages to their sender and applies the receiving
session's inbound and permission settings. Its installed session-start guard requires a direct
user turn to start another session. For new work you already intend to start, ask for it in your
own message in the app, with the folder and task in that message. When a coordination suggests a
handoff on its own, it can prepare the task and folder on a card for you to click **Start session**.
If the session already exists, open it and send the prompt directly. Happy's reboot message
goes from the local LaunchAgent to an existing registered agent. [Claude Desktop cross-session messages and suggested tasks](https://code.claude.com/docs/en/desktop#work-across-sessions)

## By hand

```sh
~/projects/agent-stuff/tools/after-reboot/bin/after-reboot --dry-run   # read and print only
~/projects/agent-stuff/tools/after-reboot/bin/after-reboot --force     # check and repair the current boot again
```

`--once` makes one pass without waiting. Settings are `AR_*` environment variables (`STATE_DIR`,
`WINDOW_MIN`, `DEADLINE_MIN`, `INTERVAL_S`, `TUNNEL_PORT`, `PAC_URL`, `NET_HOST`, `WORK_ITEM`,
`WORK_BIN`, `AGENT_RUN_BIN`, `PYTHON_BIN`, `NOTIFY`, `TUNNELS`, `RELAY_SYNC`, `LABEL_PREFIXES`,
`PROXY_HOST`, `AGENT_USER`, `AGENT_USER_REPAIR`, `AGENT_USER_MANUAL`).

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
| `AR_AGENT_USER_REPAIR` | command (run with `/bin/sh -c`) that puts the agent account back into its own group; must not begin or end with a quote, the file's reader strips those |
| `AR_AGENT_USER_MANUAL` | the same for a host where only the owner can run it: shown, never run |

## Not done here

- macOS updates: `/Library/Preferences/com.apple.SoftwareUpdate` installs macOS updates by
  itself; with FileVault the host then waits at the login. Whether to change that is the owner's
  decision (report, section 5.7).

## Tests

`cd tools/after-reboot && python3.14 -m unittest discover -s tests -t .` (a fake host; no
launchctl, ssh-agent, network or work app).
