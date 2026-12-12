# emerge-daily-watch

Notices a red nightly emerge test run on its own, instead of waiting for a
colleague to say so. Python 3 stdlib only, no LLM, no repository writes.

Owner decision 2026-11-30: the scheduled pipeline on git.coreso.eu (03:13 UTC,
about 40 minutes; jobs `frontend-daily-full-test`, `frontend-random-order-test`,
`backend-daily-full-test 1..4/4`) is watched from the Studio. Frontend failures
go to the coordinator, who starts a fix session; commit and push only after the
owner's yes. Backend jobs are only counted: frontend work never changes the
backend.

```sh
tools/emerge-daily-watch/bin/emerge-daily-watch run            # LaunchAgent, 05:15 and 07:00
tools/emerge-daily-watch/bin/emerge-daily-watch run --dry-run  # print the report; no item, pipeline stays unhandled
```

## `run`

1. Under a run lock, list the newest scheduled pipelines
   (`glab api projects/<id>/pipelines?source=schedule`, with
   `GITLAB_HOST=git.coreso.eu` — outside a checkout glab would ask gitlab.com —
   and `HTTPS_PROXY=socks5://127.0.0.1:21443`).
   Expect today's 03:13 UTC run (04:13 in Berlin in winter, 05:13 in
   summer). Before that time the watcher waits. An empty listing or a newest
   pipeline created outside the interval from the scheduled start to now
   counts as a missing run. A timestamp without a readable offset is a read error.
2. Read the newest pipeline's jobs in pages of 100 until a short or empty
   page confirms the list is complete. Use all pages to check frontend job
   states and detect changes since the previous report. If any page cannot
   be read, follow the unreadable-pipeline procedure in step 6. A full page
   without new jobs, or 50 full pages, also counts as unreadable; jobs
   are de-duplicated by id across pages. A malformed current pipeline or job
   entry also counts as unreadable. A malformed earlier entry affects only
   the comparison with that run. Unknown status values and text that cannot
   be published count as unreadable. The pipeline link is built from the
   configured GitLab project and the numeric pipeline ID. Extra GitLab
   fields are ignored.
   Both `frontend-daily-full-test` and `frontend-random-order-test` must
   appear by name. Until 07:00 Berlin time a missing run or job waits.
   From 07:00 the watcher blocks the item with the expected date or missing
   job names. The watcher uses Berlin time at the alert decision, after
   reading GitLab and retrying any pending notes from older pipelines. Reads
   that cross Berlin midnight yield no outcome or alert for the new day.
   Repeated checks of the same absence leave the item alone.
   A late pipeline with both jobs is reported, and the alert cleared, by the
   first run on the same day after its frontend jobs have finished. 07:00 is
   the last scheduled run, so start the watcher by hand for a later pipeline
   (the alert's next action says so).
   The newest pipeline is judged as soon as all its frontend jobs have finished,
   even while the pipeline still runs: the frontend jobs end about 04:50, the
   backend jobs keep the pipeline running until about 06:30 (CET, measured
   24.–30.11.2026). Then the backend list in the report is provisional. A
   frontend job still running or pending with both required jobs present
   waits for the next check (`manual`, waiting on a manual job, counts as
   finished). A note an older
   pipeline still owes (item written, note not) is completed first, without
   touching the item. Already handled (`handled/<pipeline id>.json` in the
   state directory, item and note written, same frontend job states): stop.
   If a frontend job changed state since it was handled (a manual job started
   later, a retried job), or the record has no job states, the pipeline is
   judged again and gets one note starting with "Aktualisiert:".
3. Its jobs. For every failed `frontend*` job read the log once
   (`jobs/<id>/trace`, cached as `jobs/<id>.json`, written atomically; a
   damaged entry is read again): the `FAILED` / `ERROR` lines of pytest's
   short summary (the node id ends at the first " - " outside parameter
   brackets, so parameters may hold spaces, nested brackets and " - "; known
   limit: a parameter with an unbalanced "[" or a directory name holding
   " - " is cut wrongly, which emerge's tests do not have; the cache carries a
   parser version), each as crash (a worker that
   crashed, e.g. the known shiboken segfaults), timeout, error or assertion,
   and the totals line. The same test failing in both frontend jobs is one
   entry. A failed frontend job without recognised tests still counts (read
   its log). A frontend job that neither passed nor failed (canceled, skipped,
   manual), is "nicht durchgelaufen",
   never green.
4. Read every job page for each of the 7 preceding scheduled pipelines to
   classify a failed test as "neu" or "auch in N früheren". If a job page or
   log cannot be read, skip that earlier pipeline, mark the comparison
   incomplete and publish the current outcome.
5. Writes `reports/<pipeline id>.md` and keeps the work item `emerge-daily-run`
   (project emerge) current:
   - frontend jobs failed or did not finish: stage `blocked`, owner `claude`,
     blocked reason = the headline (`Daily-Run 22970 (2026-11-30): 2
     Frontend-Testfehler, neu 0, wiederkehrend 2`), next action = start a fix
     session (or check why the run did not finish), with the report path;
   - otherwise: stage `installed`, owner `emerge-daily-watch`.

   Plus one `work note` per outcome with the headline and the pipeline link,
   only after the item was written: one when the pipeline is first judged,
   and one more ("Aktualisiert:") each time a frontend job changed state
   since. Every note ends with a revision key (`[emerge-daily-watch
   <pipeline>.<revision>]`). `handled/<pipeline id>.json` records the item
   fields and how far the two writes got; a rerun repeats only what did not
   finish: the upsert again (idempotent), a note only after an explicitly
   complete `work notes` listing (no CLI warning) shows that its key is not
   there; a listing that proves nothing leaves the note pending.

   The item state is what the coordinator acts on; notes are only its
   history. So a note never holds up an item update: when a changed outcome
   replaces a record whose note is still unsent, that note is dropped (logged),
   and an outcome that never reached the item is not published late.
6. A pipeline that cannot be read (proxy down, 503 at the Coreso edge, glab
   login): before 07:00 Berlin time at the alert decision, the watcher only
   logs the error. From 07:00 on the item goes `blocked`
   with "Pipeline nicht lesbar", once a day (`unreadable-<date>`, written only
   after the alert reached the ledger; `alert-active` is written before the
   attempt, so an alert that landed despite a timeout is still undone). When
   a later run reads the pipeline again and a handled outcome exists, it
   writes that outcome back (without a second note) if the frontend job
   states are unchanged or still running; if they changed and are final, it
   publishes the fresh judgment instead. Otherwise the pipeline is handled
   normally.

State: `~/.local/state/emerge-daily-watch/` (`EMERGE_DAILY_WATCH_STATE` or
`--state-dir`). Log: `~/Library/Logs/emerge-daily-watch.log`.

## Requirements on the Studio (checked 2026-11-30)

- glab's token for git.coreso.eu is in the login keychain (`use_keyring`);
  launchd jobs read it without a prompt (the keychain has no lock timeout and
  the Studio does not sleep).
- The SOCKS proxy on 127.0.0.1:21443 is the LaunchAgent
  `eu.coreso.emerge.interactive-tunnel` (KeepAlive, Aqua session only).
- The watcher is a GUI LaunchAgent too. After a reboot without a GUI login
  neither it, the proxy nor the keychain runs, so nothing is reported at all
  until someone logs in; the item then simply stays at the last outcome.
  Covering that would need a mechanism outside the login session, which this
  tool does not provide.
- `work` on PATH (`~/.local/bin/work`).
- The atlas detour for a 503 at the Coreso edge (`coreso-via-atlas`) is not
  used: atlas sleeps at night.

## Studio install

The LaunchAgent `de.wersdoerfer.emerge-daily-watch` (05:15 and 07:00 local
time; in summer time the frontend jobs end about 05:50, after the first run,
and the 07:00 run handles them) and its reload script are kept in `tools/emerge-daily-watch/chezmoi/`
until the tool is released; then they move into the dotfiles repository
(`private_Library/LaunchAgents/`,
`run_onchange_after_reload-emerge-daily-watch.sh.tmpl`, and the plist name in
the Studio-only block of `.chezmoiignore`, see `chezmoiignore.patch`). The job
runs from `~/projects/agent-stuff`, so it works once that checkout contains
this tool.

## Tests

```sh
cd tools/emerge-daily-watch && python3 -m unittest discover -s tests
```

Hermetic: a fake glab and a fake work CLI.
