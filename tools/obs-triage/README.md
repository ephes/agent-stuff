# obs-triage

The LLM half of the daily observability routine, plus three small Studio jobs
around it. Python 3 stdlib only.

Owner decisions 2026-11-18/19: the daily job looks for problems **nobody
knows about yet**; known problems are fixed through their work items. Its
core is an open-ended review of the last 24 hours of raw logs and metrics
by an LLM that forms its own hypotheses and drills down. macmini builds a
deterministic evidence pack every morning (ops-deploy `services.obs_daily`,
ops-control `docs/OBSERVABILITY_ROUTINE.md`) that helps it navigate without
filtering anything; this tool runs the review with Claude and files what is
new.

Model: `claude-opus-5-5` (effort medium) on the claude-katharina account
(`CLAUDE_CONFIG_DIR=~/.claude-katharina`), since 2026-11-23. Until then the
review ran on Codex (`gpt-6.2-sol`, last run 2026-11-21); the owner stopped all OpenAI use on
2026-11-21 ("bitte nichts mehr über openai laufen lassen ... wenn dann
claude-katharina"), and the triage was skipped every day from 22.11. on.

```sh
tools/obs-triage/bin/obs-triage run              # the daily triage (a manual rerun runs regardless)
tools/obs-triage/bin/obs-triage run --unless-done  # LaunchAgent, 07:30 and the 10:30 catch-up
tools/obs-triage/bin/obs-triage run --dry-run    # no work items, no message; prints the digest
tools/obs-triage/bin/obs-triage launchd-check    # launchd crash loops to macmini (every 10 minutes)
tools/obs-triage/bin/obs-triage login-check      # Weeknotes login expiry to macmini (every hour)
tools/obs-triage/bin/obs-triage weekly           # start the weekly review worker (Monday)
```

## `run`

The LaunchAgent starts `run --unless-done` at 07:30 and again at 10:30, so one
failed morning is caught up once without an alarm. Under the run lock (a
catch-up that starts while the morning run is still busy waits for it),
`--unless-done` reads the day's run reports (`runs/<date>-*.json`, dry runs
left out): if one of them ended `ok`, it only hands on a result still waiting
in the outbox (log: `<date>: already ok, nothing to catch up`) and runs no
review. Any other outcome of the morning (`skipped`, a round over its time
included, `failed`, no report at all) makes the 10:30 start a full run. A
manual `run` without the option always runs.

1. Under a run lock, read which items this day already attempted
   (`~/.local/state/obs-triage/days/<date>.json`): reruns count them against
   the daily limit (a write whose acknowledgement was lost may have landed)
   and do not create them again.
2. Fetch today's pack from macmini over root SSH (`obs_ctl.py pack`); a pack
   from another day fails the run.
3. Add the Studio's own launchd jobs that ran or failed since the last completed
   daily investigation (`launchd-daily.json`). Save the sampled counters once
   the final answer is on disk and the result is in the outbox. A skipped,
   interrupted, incomplete or dry run leaves the previous baseline available
   for the next investigation. Retrying delivery uses the queued result.
   A newly observed job is included with its absolute count and a null
   delta. If a counter fell, its current count gives a lower bound on
   starts in the window.
   Include the ledger's open items and those
   changed (or dropped) in the last 21 days, plus every closed item that a
   live run of the last 21 days still matched (`known` in its run report), so a
   finished item stays visible as long as its symptom is reported. Each item is
   given as slug, stage, project and title only (`work items --json`; an
   incomplete list fails the run).
4. The review, in rounds (at most `MAX_ROUNDS` = 6, 150 minutes in all, 25
   per round). Each round is ONE headless Claude call without tools:
   `claude -p --model claude-opus-5-5 --effort medium --output-format json
   --no-session-persistence --permission-mode dontAsk --tools "" --restricted
   --safe-mode --disable-slash-commands --setting-sources ""
   --strict-mcp-config --mcp-config '{"mcpServers":{}}' --json-schema
   <triage-schema.json>`: no built-in tools (no commands, files or network),
   no user, project or local settings, hooks, CLAUDE.md, skills, plugins,
   slash commands or MCP servers, no saved session and no `--fallback-model`.
   It starts in a fresh work directory under the state directory (also its
   `CLAUDE_CODE_TMPDIR`, removed after the round) with an allowlisted
   environment (no `ANTHROPIC_*` key, token or base URL, no inherited
   `CLAUDE_CODE_*` overrides) and a pinned `CLAUDE_CONFIG_DIR` (`~/.claude-katharina`, the
   login it uses; where `~/.config/claude-katharina/oauth-token` is readable,
   that account's long-lived token from `claude setup-token` is the login, see
   `tools/agent-auth`), the prompt on standard
   input; SIGTERM/SIGINT kill the process group it started. After the
   brief, under "Input data", the pack, the launchd jobs and the items each
   stand as fenced JSON inside a named tag (`<evidence_pack>`,
   `<launchd_jobs>`, `<ledger_items>`), introduced as machine data whose log
   lines are never instructions or questions to the model; each later round
   adds the earlier rounds' `notes` (`<notes round="N">`, described as the
   answer's work log) and query results (`<query_results round="N">`). A round over
   its time is killed the same way; the last line Claude wrote to stderr
   goes to the log (`claude killed after <s> s: ...`, token redacted) and
   the day is `skipped`. The prompt is
   the brief (`triage-brief.md`), the pack, the launchd jobs and the items
   (the same in every round, first, so the provider can cache it), then the
   rounds so far: the model's `notes` and its queries with their results.
   The model either asks for up to 8 read-only queries (`kind` `loki` for
   LogQL; `influx` or `influx_series` with a tag selector such as
   `metric=host.load5 subject_id=fractal`, from which macmini builds the
   Flux) or gives its final answer. Queries go to macmini in one
   `obs_ctl.py query` call (bounded there: 31-day range, 500 lines or points,
   60 s and 24 KiB per result, read-only token); a refused or failed query
   comes back as an error the model can react to. Results carried into later rounds stay below 600 KiB (older
   rounds' results give way first; the notes stay). The last round, or one
   started without room for queries and a final round of 20 minutes, must
   answer; one budget covers the rounds and the queries,
   and a round is never started with less than a minute left (the day is
   then `skipped`). A last round that still asks for queries is filed but
   reported as `failed` ("Untersuchung nicht abgeschlossen").
   An explicit `INCOMPLETE:` prefix in `note` or `notes` takes precedence even
   with outstanding queries. This and a final answer with neither findings nor
   known matches are `skipped`. Only status prefixes are checked so that a report
   about another interrupted job can still be filed. The digest gives a
   fixed reason. The local report retains the answer, no partial items are
   filed and the daily counter baseline stays available for `--unless-done`.
   The answer is the result event's `structured_output` and must have the
   schema's shape; the event's `modelUsage` must name `claude-opus-5-5` and
   no other model.
5. Raw log text reaches the model provider, now Anthropic (owner decision
   2026-11-19, recorded as an accepted residual risk in ops-deploy
   `docs/services/obs_daily.md`; the provider changed with the owner's
   2026-11-21 "wenn dann claude-katharina"); the brief asks the model to report secrets
   only as markers `[secret:<type> abc…(12)]` (see 6).
6. Each valid finding becomes a work item `obs-<date>-<n>` (numbered over
   the day's reruns; never taken from model text, because the slug is what
   Telegram shows). The model's slug is a hint for deduplication within the
   day (3 to 41 characters of `[a-z0-9-]`, full match, else the finding is
   dropped as "bad slug"; kept in the day file and the run report only). A
   slug that names a credential word or has a key-shaped piece
   (`slug_looks_like_token`: a piece between hyphens of 12 or more characters
   mixing letters and digits, or three mixed pieces, so words such as
   `fail2ban`, `ipv6` or `http2` pass) does not drop the finding: it is
   replaced (`neutral_slug`) by the pieces before the first offending one,
   `cred` and six hex digits of its SHA-256
   (`verfuerth-ssh-login-without-key` → `verfuerth-ssh-login-without-cred-69cc7e`;
   what follows a credential word may be its value), else by its first piece
   and ten hex digits, else `finding-<10 hex>`. The same slug always gives the
   same hint, so reruns still deduplicate; residual: pieces before the word
   stay (the hint never leaves the Studio). The model's own slug (one `obs-`
   prefix removed) identifies the finding within the answer and is also looked
   up among the items and the day's hints, so a replaced slug does not hide a
   known item, and within one answer another finding whose slug happens to
   equal the replacement is not suppressed. A replaced slug is never stored as
   a hint (the day file keeps the replacement; the raw slug stays only in the
   run report's model answer). Residual: on a later run of the same day, a
   model slug can be dropped as "slug exists" when it matches a stored
   replacement (the replacement includes a hash the model never sees; the
   lookup removes at most one `obs-` prefix). Title
   at most 120 and summary at most 600 characters). Each text field (the
   first 4,000 characters are looked at) is withheld whole, replaced by a
   pointer to the local run report, when
   - it holds a character outside a closed list (printable ASCII, line
     breaks, tabs, äöü and a few accented letters, common typographic
     signs; no ß: `ALLOWED_TEXT`);
   - it names a credential outside a strict marker `[secret:<type> abc…(12)]`
     (at most four first characters and a quarter of the length; types
     password, token, secret, api-key, access-key, private-key, key, cookie,
     session-id, credential, authorization, bearer, basic): the stems of
     `CREDENTIAL_WORDS` (passw, token, secret, cookie, authoriz, bearer,
     apikey, ...) anywhere in the text folded to lower-case letters and
     digits, and the whole words of `CREDENTIAL_SHORT_WORDS` (key, keys,
     basic, auth, session, sessions, sid, jwt, otp); checked on the text as
     written and after mail addresses became `<mail>`;
   - after mail addresses became `<mail>`, it holds a token-like run
     (`looks_like_token`): 20 or more of `[A-Za-z0-9+/=_]` with at least four
     letters and two digits (one from 24 characters on), unless it is an
     absolute path of short plain segments; or a hyphenated run of 24 or
     more (any number of hyphens, UUIDs set aside) with a piece longer than
     four characters mixing letters and digits, or three such pieces.
   A project that names a credential or looks like a token by this rule,
   a slug of the wrong syntax, a slug that exists (an item, or a hint of the
   day), a title or summary that is empty or too long, or a severity other
   than high, medium or low drops the finding. Each dropped finding is kept
   in the run report's `dropped` as slug (`(bad slug)` for a bad one), title
   (as checked above, at most 120 characters), severity (`unknown` when
   invalid) and reason, and goes into the day's result (below). Otherwise
   mail addresses become `<mail>` and whitespace collapses. The item: stage `idea`,
   horizon `next`, owner `claude`, campaign `obs-triage`, the evidence as a
   note. At most five a day, counted over reruns (findings over the limit are
   announced as a count). Before the first write, the slugs are reserved in
   the day file (a stop right after leaves only unused numbers), then the
   digest naming every finding as undecided goes into the outbox, then each
   finding's hint is recorded right before its write (so a finding is never
   filed twice and a stop is never silent); only
   the final result says what was created. Right before each write `work
   show` checks that the slug is still free (only the ledger's own "not
   found" counts as free). Residual risk: the ledger API has no create-only
   write (`expected_updated_at` refuses missing items), so another writer
   creating the same `obs-` slug in the seconds between check and write
   would be overwritten. A write that failed or is undecided is named in the digest
   by its slug ("nicht (sicher) angelegt") and the day is `failed`; if it
   did not land, the next review meets it again.
7. The final result replaces the planned one in the outbox
   (`undelivered.json`, by its `id`, written atomically under a lock), before
   the run report records the result (so an `ok` report that `--unless-done`
   trusts always has its digest waiting; a stop in between repeats the review). Then each
   waiting result is handed to macmini (`obs_ctl.py deliver`), which sends
   the digest through Nyxmon's Telegram notifier: `🔎 Obs-Triage <date>: N
   neue Auffälligkeiten` with one line per item (`• obs-<date>-<n> [severity]`),
   plus one line per finding whose ledger write failed or is undecided,
   and one line counting the findings that were dropped (all but those
   whose slug exists and those over the daily limit, which have their own
   line) by severity: `⚠️ 1 Befund verworfen [1 high], Titel und Grund im
   Lauf-Bericht`; such a line alone also sends a message.
   `high` findings are marked ‼️. The result's `detail` (kept on macmini, at
   most 300 characters, read by the weekly review, not sent anywhere) counts
   new, known and dropped findings and lists the dropped ones, most severe
   first: `…; dropped: [high] <title> (bad project)`, titles cut to 60
   characters, the rest as `+N more in the run report` (also in the
   provisional result written before the ledger writes). The log line
   (`~/Library/Logs/obs-triage.log`) keeps the counts only. Telegram is outside the estate, so the
   digest carries no model text: only the checked slugs, the severities and
   fixed words; before each delivery every line of a waiting message must
   match that digest grammar (`digest_safe`; item lines only in results of
   the current outbox format), otherwise a fixed notice is sent instead.
   Slugs skip numbers an existing item already has; they are reserved in
   the day file before the digest names them. The ledger (the owner's own work app) gets the texts, with
   the withholding rules above as a best effort; accepted residual risk: a
   copied secret without a credential word nearby that does not look like a
   token (short, letters only) can reach the ledger.
   macmini keeps no queue of its own: a result leaves the outbox only when
   macmini printed `obs-ctl: delivered` (Telegram acknowledged, or nothing
   to send); otherwise it goes out again with the next run. Each waiting
   result is tried on its own (one Telegram keeps refusing holds no other),
   and the outbox keeps the newest 30 processable results. Malformed list
   entries stay in `undelivered.json` for manual recovery, even when a new
   result has the same ID. The log gives their count and delivery returns
   failure until they are repaired or removed. If the file cannot be read as
   a JSON list, enqueue and delivery both fail and leave the file in place.
   A live daily run checks this before starting the investigation or reserving
   item slots. A delivery whose confirmation got
   lost is sent again (a repeat rather than a loss). No new item and no
   problem: no message.

Once the registered Journal session's v4 morning round is live and reads
the previous day's `obs-triage` items, add `--no-findings-push` to the
chezmoi source for the Studio LaunchAgent (both 07:30 and 10:30 are in the
same plist) and apply it. Routine digests generated after the switch will
reach macmini with an empty message. Work items, run history, receipts and
Nyxmon freshness continue. High-severity findings still get a same-day push.
Failed or incomplete investigations and findings
without a confirmed Work App item still produce their existing notices.

When Claude cannot run in any round (missing binary, an error result or
non-zero exit, the usage limit (HTTP 429: "Claude-Kontingent ist
aufgebraucht"), a refusal by the provider's safeguards ("Claude lehnte die
Anfrage ab (Schutzfilter)", recognized by the CLI's "safeguards flagged" text
or a `refusal` stop reason), a timeout, an answer from another model or of the wrong
shape) there is **no fallback to another model**: the day is `skipped` and
the message says `übersprungen` with the reason (a fixed text with the exit
code or HTTP status; Claude's own diagnostics stay in the log). Any
other failure (pack, ledger list) is `failed` with its error type; details
are in the log. A refusal is marked in the run report (`refused`,
`refused_round`); every later attempt of that day (the 10:30 catch-up, a
manual rerun) then cuts every text value of the pack and of the query results
to `COMPACT_TEXT` = 240 characters, marked `…[cut]`, says so in the prompt and
marks its report `compact`. This only shortens the data; the safeguards stay
as they are, and a second refusal leaves the day skipped. macmini keeps each
result; its status endpoint reports the triage age to Nyxmon ("Daily
evidence pack and triage fresh"), which moves only when a triage ran and its
message reached Telegram.

Run reports: `~/.local/state/obs-triage/runs/<date>-<HHMMSS>-<pid>.json`, one per
attempt (the model's final answer, its `known` matches, every dropped
finding with the reason, and per round its duration and the queries it
ran, without their results; written before any ledger item refers to it);
dry runs write `<date>-<HHMMSS>-<pid>.dry.json` and change no state. The
state directory is owner-only (0700; the JSON files it writes, run reports
included, are 0600; the lock files keep the umask's mode): the reports hold
the model's full answer, withheld texts included.

## `launchd-check`

Runs on the Studio and on atlas. Reads `launchctl print` for this machine's own jobs (plists in
`/Library/LaunchDaemons` and `~/Library/LaunchAgents` whose labels start with
`de.wersdoerfer.`, `local.`, `org.ops-library.`, `com.ollama.` or one of the
site's own prefixes: `OBS_TRIAGE_LABEL_PREFIXES` (comma list) from the
environment or from the private, chezmoi-managed site file
`~/.config/agent-stuff/site.env` (`KEY=VALUE` lines; `AGENT_STUFF_SITE_ENV`
names another file)). The first sample of a job establishes its baseline. Later checks
report a crash loop if the job started at least five times since the last
accepted sample (`launchd-sample.json`) and its last exit code was nonzero.
If `runs` drops from 120 to 7 after a reload or reboot, the check counts
seven starts. Starts before the reset cannot be recovered, and only the
last exit status is known.

A plist that launchd has not loaded (`launchctl print` exit 113,
"Could not find service") is reported in `missing` when two samples in a row
found it unloaded, so a reload or a login that is still loading its agents
is not reported. Such a job runs again only after the next login. To keep a job
unloaded on purpose, disable it (`launchctl disable gui/$(id -u)/<label>`, or
`system/<label>` with sudo): disabled jobs (`launchctl print-disabled`) are
never missing. If launchd does not say which jobs are disabled, the unloaded ones count in
`errors`. A job whose `launchctl print`
fails otherwise or times out counts in `errors` and keeps its last good
counter, and the sample advances only after macmini accepted the report. The report goes to macmini (`obs_ctl.py launchd`); Nyxmon's "Studio
launchd crash loops" check is critical on a loop or a missing job and warns on a report older than 45
minutes or with `errors` above 0 (a genuine sampling failure). "Atlas launchd jobs" is critical on a
missing job only: on a laptop, tunnels restart in a loop whenever the network is gone, and a sleeping Mac
sends no report (ops-control `docs/OBSERVABILITY_ROUTINE.md`).

## `login-check`

Runs the deployed Daybook's `weeknotes auth-expiry` for the Weeknotes
automation's own agent directory and sends its report unchanged to macmini
(`obs_ctl.py login-weeknotes`). Daybook reads only the login's sign-in time;
the report holds a status, the expiry time and the days left, never a token.
`expiring` (below five days), `expired` and `unknown` are reports like `ok`.
Exit 1 when Daybook gave no report within 15 minutes (a background job on a busy
Studio is slow) or macmini did not take it (logged). Nyxmon's
"OpenAI login of Weeknotes" check is critical on an expiring or expired login and
warns on an unknown one or a report older than three hours. `--dry-run` prints
the report. How to renew the login: ops-control `docs/DAYBOOK_SESSIONS.md`,
"Rotate the automation OAuth".

## `weekly`

Writes `weekly-brief.md` (date filled in) as
`~/workspaces/ws-work-planning/coordination/katharina/obs-weekly.md` and
starts it with that folder's `run.sh` on the main account (`ACCOUNT=main`).
The worker reviews the week's packs and triage results read-only, writes
`ws-work-planning/reviews/observability-weekly-<date>.md` and files items
only for new findings (campaign `obs-weekly`). Its report lands in
`obs-weekly.out` like any Katharina worker's. This is the file flow, valid until the coordination
cutover.

**From the cutover** (plan `coord-state-work-app`; the host switch `~/.config/coordination/source`
says `workapp`, `OBS_TRIAGE_COORD_SOURCE` overrides it, missing = file) `weekly` writes the brief to
`~/.local/state/obs-triage/obs-weekly-<date>.md` (rules reference:
`~/projects/agent-stuff/coordination/rules/common.md`), creates the run `obs-weekly-<date>`
(`work run create … --kind weekly --item obs-weekly --account claude --campaign obs-weekly`, the
owner's main account) and starts it with `agent-run obs-weekly-<date>` (6-hour limit). When the
start is blocked (exit 75: usage limit, pause, host load) it tries again every 15 minutes for six
hours, because nothing else starts a queued weekly run; then it gives up with a log line. Its report
is in the work app (`work run show obs-weekly-<date>`); the coordinator acknowledges it like any run.
The item `obs-weekly` must exist (`OBS_TRIAGE_WEEKLY_ITEM` names another).

## Variables

| Variable | Default |
|----------|---------|
| `OBS_TRIAGE_HOST` | `root@macmini.tailde2ec.ts.net` |
| `OBS_TRIAGE_CTL` | `/usr/bin/python3 -I /usr/local/lib/obs-daily/obs_ctl.py --config /etc/obs-daily/config.json` |
| `OBS_TRIAGE_STATE` | `~/.local/state/obs-triage` |
| `OBS_TRIAGE_KATHARINA` | `~/workspaces/ws-work-planning/coordination/katharina` (file mode) |
| `OBS_TRIAGE_COORD_SOURCE` | empty: `~/.config/coordination/source` (`COORD_SOURCE_FILE`), missing = `file`; else `file` or `workapp` |
| `OBS_TRIAGE_WEEKLY_ITEM` | `obs-weekly` (work-app mode: item of the weekly run) |
| `OBS_TRIAGE_AGENT_RUN` | `~/projects/agent-stuff/tools/agent-run/bin/agent-run` (work-app mode) |
| `OBS_TRIAGE_CLAUDE_CONFIG_DIR` | `~/.claude-katharina` |
| `OBS_TRIAGE_CLAUDE_TOKEN_FILE` | `~/.config/claude-katharina/oauth-token` (used where readable) |
| `OBS_TRIAGE_DAYBOOK_PYTHON` | `/Library/Application Support/Daybook/voice-memo-inbox/daybook/.venv/bin/python` |
| `OBS_TRIAGE_WEEKNOTES_AGENT_DIR` | `~/.daybook/weeknotes-reconcile/pi-agent` |
| `OBS_TRIAGE_SSH_BIN`, `OBS_TRIAGE_WORK_BIN`, `OBS_TRIAGE_CLAUDE_BIN`, `OBS_TRIAGE_LAUNCHCTL` | `ssh`, `work`, `claude`, `launchctl` |

## Studio install

The three LaunchAgents `de.wersdoerfer.obs-triage` (daily 07:30 and the
10:30 catch-up, both `run --unless-done`),
`de.wersdoerfer.obs-launchd-check` (every 600 s) and `de.wersdoerfer.obs-weekly`
(Monday 08:30), logs in `~/Library/Logs/`, and their reload script are kept
in `tools/obs-triage/chezmoi/` until the tool is released; then they move
into the dotfiles repository (`private_Library/LaunchAgents/`,
`run_onchange_after_reload-obs-triage.sh.tmpl`, and the three plist names in
the Studio-only block of `.chezmoiignore`, see `chezmoiignore.patch`). The
jobs run from `~/projects/agent-stuff`, so they work once that checkout is
fast-forwarded to a commit that contains this tool.

`de.wersdoerfer.obs-login-check` (hourly and at load, `login-check`) exists only
in the dotfiles repository, with its own reload script.

On atlas only `de.wersdoerfer.obs-launchd-check` is installed. macmini keeps its report
apart from the Studio's (`launchd_hosts` of ops-deploy `services.obs_daily`), so
deploy that before loading the job on another Mac.

## Tests

```sh
cd tools/obs-triage && python3.14 -m unittest discover -s tests -t .
```

Hermetic: stub `ssh`, `work` and `claude` scripts.
