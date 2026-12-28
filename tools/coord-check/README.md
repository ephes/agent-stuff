# coord-check

The periodic check of a coordination (`coordinator-start`, section 8) as a
background command of its Claude Desktop session. Python 3 stdlib only (3.9+).

Claude Desktop starts no new sessions out of a session with a recurring job
(`CronCreate`, `/loop`). A background command is no such job, and its end wakes
the session.

```sh
coord-check once stamm      # the present state; sends nothing, stores nothing
coord-check status stamm --session <id> --version 1    # "läuft" (exit 0) or "läuft nicht" (exit 1), on this host
coord-check loop stamm --version 1 --session <id> --place "claude <host> <user> <folder>"
```

Start `loop` with the Bash tool, `run_in_background` and `timeout: 7200000`
(the highest value; the default ends it after 10 minutes).

## What `loop` does

Every 30 minutes it sends the fenced heartbeat (`work heartbeat coord-<topic>
--version --session --note <place>`; for `stamm` also `coordinator`), reads the
state and compares it with what this session was already told
(`~/.local/state/coord-check/<topic>@<version>.json`). A new line is read again after a
minute; only what is there both times counts, the rest waits for the next check.

| Exit | Meaning |
|------|---------|
| 0 | something new; the output names it |
| 2 | wrong call, also: not started from a Claude session |
| 3 | `coordination_replaced`: the owner handed the coordination over; nothing more is sent |
| 4 | the full check is due, 50 minutes (`--max-s`) after the last one; the output lists everything open |
| 5 | the session's process is gone |
| 6 | this coordination's loop already runs on this host |
| 143 | stopped from outside |

`once` exits 1 when a part cannot be read. The output of `loop` ends with the
command that starts it again. Every report begins with the Lage ([`tools/lage`](../lage/README.md)): date,
subscriptions and the owner's approvals; `COORD_CHECK_LAGE` names another program for it.

- **Settled lines** are no news; only new ones end the loop. A line that
  returns after it was gone is new again.
- **A line the session was told about but did not settle** comes back with exit 4.
  The 50 minutes count from the last full check, not from the last start, so
  frequent news do not put it off. They stay below an hour because the session's
  prompt cache lasts that long: after a longer pause the whole conversation is
  written to it again.
- **Old items and questions** come with a full check, at most once a week per topic
  (`<topic>.old` in the state directory): slugs of software items between `designed`
  and `pushed` or `blocked` that nobody changed for 7 days, and of items with an
  owner question open that long. The coordination checks them itself. They are no news.
- **Outages.** A failed, incomplete or unexpected answer changes nothing for that
  part. After three checks in a row it is reported once like any news, and is in
  the list of exit 4 while it lasts. Every command has 40 seconds, then
  it is ended with its children.
- **One instance** per topic, version and host: a file lock, freed by the kernel. The
  version is part of it so that after a handover the new lead starts at once; the
  old lead's loop is refused at its next heartbeat and ends.
- **A dead session** gets no heartbeat: the loop remembers the `claude` process
  above it (number and start time), looks every 5 seconds and before each
  heartbeat, and ends with it. A session that lives but no longer takes
  turns is covered by the limit: after at most 50 minutes the loop ends and nobody
  starts it again, and coord-watchdog reports the stale heartbeat.
- **Without `--version`** the session is only proposed as lead: no heartbeat;
  the loop ends once the register names the session as lead.

## What it reads

Every topic: its inbox, unconsumed responses, finished runs without
acknowledgement, running runs without a heartbeat for 15 minutes, and items
whose runs have all ended. Responses, runs and items belong to the coordination
that leads the item's project; the Stamm (`stamm`) takes projects without a lead
and all clerk runs. An item whose project cannot be read counts as its own.

`stamm` also: overdue inbox entries of all topics, stale usage readings, the
flags `dispatch_paused` and `account_override`, silent coordinations, open
handovers and logins that are not `ok`; the pacing lines of the `coordinator`
heartbeat are printed but are never news. `journal` also: `Für Jochen:` lines
marked `dringend`.

Everything else (deadlines, new and mail to-dos, watchdog notes, supply) belongs to the full check.

## Private values

The login check reads status files on another host over ssh. Host and path are in
the private `~/.config/agent-stuff/site.env` (`AGENT_STUFF_SITE_ENV` names
another file); without them the part is left out:

```sh
COORD_CHECK_LOGIN_HOST=user@host.example
COORD_CHECK_LOGIN_FILES=/path/to/login-*.json
```

Each file holds `"status": "<text>"`. `COORD_CHECK_STATE` names another state directory.

## Tests

`python3 -m unittest discover -s tests -t .` (about 25 seconds) against a fake
`work`; no work app, no heartbeat, no ssh.
