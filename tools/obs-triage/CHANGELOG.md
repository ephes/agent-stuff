# obs-triage changelog

## Unreleased

- Tests: stub programs start without the check of new files by macOS (`tools/testkit/stubs.py`). No change to the tool.

- The LaunchAgent copies under `chezmoi/` are gone. The dotfiles repository holds the current ones; installing the copies
  would have brought the routine Telegram digests back.

- `launchd-check` also runs on atlas and reports installed jobs that launchd has not loaded
  (`missing`), from the second sample on. They used to be skipped, so a job lost in a failed reload
  stayed unnoticed until the next login. A job kept unloaded on purpose must be disabled
  (`launchctl disable`). Needs the ops-deploy version with `launchd_hosts` on macmini first.

- `weekly` tries a blocked start (`agent-run` exit 75: usage limit, pause, host load) again every
  15 minutes for six hours. It used to log the refusal and leave the run queued, and no scheduler
  picks up a weekly run, so that week's review was missing.

- A closed item stays among the known items while its symptom is still reported: besides the
  open and recently changed items, the review gets every item that a live run of the last 21 days
  matched. Items closed in late November had dropped out in mid-December, and three findings
  they covered were filed again.

- New `login-check` (LaunchAgent `de.wersdoerfer.obs-login-check`, every hour): reports to macmini
  when the OpenAI login of Daybook's Weeknotes automation ends, so Nyxmon warns five days ahead.
  The report holds the status, expiry time, days left or a reason code, never a token.

- Skip empty and explicitly interrupted final answers. A leading
  `INCOMPLETE:` also stops filing when the final round asks for more data. Keep the report and
  daily baseline for the catch-up and send a fixed warning in the digest.

- `run --no-findings-push` leaves an ordinary successful digest to the
  Journal round once its findings are in the Work App. macmini still
  records the result for Nyxmon freshness. High-severity findings, pending
  earlier digests and failed or incomplete triage still use the delivery path.

- One failed morning no longer raises the triage freshness alarm: the LaunchAgent starts
  `run --unless-done` at 07:30 and again at 10:30. The option runs no review when a live run of
  the day already ended `ok` (it only delivers a result still waiting); any other outcome (skipped,
  a round over its time, failed, no run) makes 10:30 the one catch-up. Plain `run` (a manual
  rerun) always runs. On 16.12. and 17.12.2026 the morning run failed and was caught up by hand.
  The final result now goes into the outbox before the run report records it, so a trusted `ok`
  report always has its digest waiting.

- A refusal by the provider's safeguards (17.12.2026, round 1: "safeguards flagged this message
  ... looked like a request for Claude's internal reasoning"; the same pack went through at the
  manual rerun) is now its own skip reason (also a `refusal` stop reason without an error flag), "Claude lehnte die Anfrage ab (Schutzfilter)", and is
  marked in the run report. The next attempt of that day cuts every text value of the pack and the
  query results to 240 characters (`COMPACT_TEXT`, marked `…[cut]`) and says so in the prompt.

- The prompt marks its data as data: after the brief, the pack, the launchd jobs, the ledger items,
  each round's query results and notes stand in named tags (`<evidence_pack>`, `<query_results
  round="N">`, ...), introduced as machine data whose log lines are no instructions or questions to
  the model. The brief describes `notes` as a work log for the next round (leads, what the queries
  showed, what is open) instead of the model's "working hypotheses" and "only memory".

- `launchd-check`: label prefixes that belong to one site are no longer in the code; besides
  `de.wersdoerfer.`, `local.`, `org.ops-library.` and `com.ollama.` it reads
  `OBS_TRIAGE_LABEL_PREFIXES` (comma list) from the environment or from the private site file
  `~/.config/agent-stuff/site.env` (chezmoi). Without it such jobs are no longer checked.

- A round killed after its 25 minutes now logs the last line Claude wrote to stderr
  (`claude killed after <s> s: ...`, token redacted, `(no output on stderr)` when there was
  none). On 16.12.2026 the first round hung without a trace: the Claude CLI on Studio
  stopped answering from about 03:40 to 08:25 for every account (usage-collect timed out
  the same way) until Claude Code was upgraded to 2.1.348; the rerun at 08:35 went through.

- The model call uses the claude-katharina account's long-lived token from
  `~/.config/claude-katharina/oauth-token` (`OBS_TRIAGE_CLAUDE_TOKEN_FILE`) where it is readable,
  instead of the keychain login that can end without notice; an inherited
  `CLAUDE_CODE_OAUTH_TOKEN` is still never handed on, and the token is replaced by `<redacted>` in
  Claude's diagnostics (after JSON decoding, before any cut) and in the structured answer.

- The ten-minute `launchd-check` now counts starts since a counter reset
  toward the five-start crash loop threshold. A first observation or a
  successful last exit still raises no alarm.

- Enqueue and delivery preserve unreadable outboxes for recovery. In a mixed
  list, malformed entries survive replacement and the 30-result limit while
  valid neighbors can still be delivered and acknowledged. A live run with an
  unreadable outbox exits before consuming model quota or daily item slots.

- Daily triage retains launchd start counts across failed or incomplete
  investigations. A completed investigation advances the window even when
  its digest is still waiting for delivery. Jobs without a baseline report
  their absolute count, and a reset counter reports starts since the reset.

- A finding whose slug names a credential word (`key`, `token`, `password`, ...)
  or holds a key-shaped piece is no longer dropped as "bad slug": the slug, only
  a local deduplication hint, is replaced by a neutral one (`neutral_slug`: the
  pieces before the first offending one, `cred` and a short hash, e.g.
  `verfuerth-ssh-login-without-cred-69cc7e`; else first piece and hash, else
  `finding-<hash>`). On 03.12.2026 the high finding
  `verfuerth-ssh-login-without-key` was dropped this way and never reached the
  ledger. Only a slug of the wrong syntax still drops a finding.
- Dropped findings are no longer just a count: the run report's `dropped`
  lists slug, title, severity and reason per finding (it was a list of
  `"<slug>: <reason>"` strings), the result's `detail` on macmini lists them
  as `[severity] title (reason)` within its 300 characters, and the Telegram
  digest gets a line counting them by severity (`⚠️ 1 Befund verworfen [1 high],
  Titel und Grund im Lauf-Bericht`; no model text, so no titles). Findings
  whose slug exists and those over the daily limit are not counted in that line.

- `weekly` has a work-app mode for the coordination cutover (plan coord-state-work-app § 3.5):
  with `~/.config/coordination/source` = `workapp` (`OBS_TRIAGE_COORD_SOURCE` overrides) it creates
  the run `obs-weekly-<date>` (kind weekly, pool claude, item `obs-weekly`) with `work run create`
  and starts it with `agent-run` instead of `katharina/run.sh`. File mode stays the default until
  the switch is flipped and for the rollback window. New variables `OBS_TRIAGE_COORD_SOURCE`,
  `OBS_TRIAGE_WEEKLY_ITEM`, `OBS_TRIAGE_AGENT_RUN`.

- A finding whose slug holds a word that mixes letters and digits, such as
  `heis-fail2ban-own-hostname`, is no longer dropped as "bad slug". The slug
  check used the general token rule, which reads any hyphenated run of 24 or
  more characters with one mixed piece longer than four characters as a key;
  the same heis finding was dropped on five runs from 23. to 28.11.2026. Slugs
  now have their own rule (`slug_looks_like_token`): a mixed piece of 12 or
  more characters, or three mixed pieces. Credential words still drop a slug.

- The review runs on Claude instead of Codex: `claude-opus-5-5` (effort
  medium) on the claude-katharina account, as one headless `claude -p` per
  round without tools (`--tools ""`, `--restricted`, `--safe-mode`, no
  settings, hooks, skills, plugins or MCP servers, no saved session, no
  fallback model) and with the schema as `--json-schema`, in a fresh work
  directory with an allowlisted environment and a pinned
  `CLAUDE_CONFIG_DIR=~/.claude-katharina`. An answer from any other model is
  refused. The owner stopped all OpenAI use on 2026-11-21, so the triage had
  been skipped every day since 22.11. (and Nyxmon's "Daily evidence pack and
  triage fresh" stayed critical). The Codex quota guard is gone; a used-up
  Claude limit (HTTP 429) skips the day as "Claude-Kontingent ist
  aufgebraucht (HTTP 429)", other failures with their exit code or HTTP
  status. Input pack, prompt, schema, rounds, ledger writes and the
  Telegram digest are unchanged; the old Codex skip reasons still pass the
  digest check for results waiting in the outbox.
  `OBS_TRIAGE_CODEX_BIN`, `OBS_TRIAGE_QUOTA_GUARD` and `OBS_TRIAGE_CODEX_HOME`
  became `OBS_TRIAGE_CLAUDE_BIN` and `OBS_TRIAGE_CLAUDE_CONFIG_DIR`.

- `launchd-check` skips a plist launchd has not loaded (`launchctl print`
  exit 113, "Could not find service") instead of counting it in `errors`:
  on the Studio five jobs kept unloaded on purpose (opsgate API and runner,
  Daybook photos-offload and voice-memo-attention, a client's windows
  publisher) held Nyxmon's "Studio launchd crash loops" check in a
  permanent warning. Other failures and timeouts still count.

- New tool: the daily observability review. Fetches macmini's evidence pack
  over root SSH (an inventory of hosts, services and volumes, raw log samples
  of every service at any level, changes against the baseline), adds the
  Studio's launchd jobs and the ledger's open and recent items, and lets
  Codex (`gpt-6.2-sol`, medium, read-only sandbox without network,
  structured output) review the last 24 hours open-endedly: in up to six
  rounds (150 minutes in all) the model asks for read-only LogQL queries and
  InfluxDB series (by tag selector), which run on macmini (`obs_ctl.py query`) and come back in the
  next round with its own notes, until it names only genuinely new problems.
  They become work items (stage `idea`, campaign `obs-triage`, at most 5 a
  day); the model reports secrets found in logs only as markers
  `[secret:<type> abc…(12)]` (at most four first characters and a quarter of the length; types password, token, secret, api-key, access-key, private-key, key, cookie, session-id, credential, authorization, bearer, basic), a text field naming a credential outside such
  a marker, or with a character outside a closed list (printable ASCII,
  äöü and a few accented letters, common typographic signs; not ß, which
  withholds even ordinary German text), or with a token-like run, is
  withheld (the run report on the Studio keeps it); mail addresses are
  masked before the ledger or Telegram sees them. The digest goes back to macmini and out through Nyxmon's Telegram
  notifier: Telegram is outside the estate, so the digest carries no model
  text, only the item slugs (`obs-<date>-<n>`, assigned by the tool),
  severities (high marked) and fixed
  words (a waiting message whose lines do not all match that grammar is
  replaced by the notice "Nachricht verworfen (nicht im Digest-Format)");
  titles and evidence are in the ledger (best effort: withheld when
  they look like they carry a secret) and the local run report. A quiet day sends no message; a skipped day
  (Codex unavailable, budget used up), an unfinished review (the last round
  still asked for queries), failed ledger writes, or findings beyond the
  daily limit of five (counted, kept in the run report) send a short notice. Raw log text reaches the model provider (owner decision
  2026-11-19). No fallback model: a day Codex cannot run is reported as
  skipped. `launchd-check` reports the Studio's launchd crash loops to
  macmini for Nyxmon every ten minutes; `weekly` starts the Monday review
  worker on the main account. Installed as three chezmoi LaunchAgents on
  the Studio.
