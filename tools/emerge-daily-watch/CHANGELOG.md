# emerge-daily-watch changelog

## Unreleased

- Require today’s scheduled pipeline and both nightly frontend tests. From
  07:00 Berlin time, a missing run or job blocks the item until a late
  frontend result arrives. The deadline applies at decision time. Results
  and read errors from the previous day are discarded after Berlin midnight.
  Repeated checks deduplicate the alert.

- Malformed pipeline and job entries now follow the usual read-error handling.
  An unreadable current listing raises one alert per day from 07:00 local time.
  An unreadable historical run leaves today's failures visible.
  Reports, item evidence and notes link to the configured project and pipeline
  ID even when GitLab omits the URL.

- Read all pages of pipeline jobs. Frontend jobs after the first 100 now
  count toward readiness, failure reports, recurrence and later status
  updates. An unreadable page in the current pipeline triggers the usual
  read-error handling. In an earlier pipeline it marks the comparison incomplete.
  A full page that brings no new job, or 50 full pages, counts as
  unreadable, so a server that ignores the page parameter cannot loop forever;
  a job that shifts between pages while they are read is counted once.

- First version: reads the newest scheduled emerge pipeline on git.coreso.eu
  through glab, collects the failing frontend tests from the job logs (crash,
  timeout, error, assertion; new or recurring against the 7 earlier scheduled
  pipelines, an unreadable earlier one marks the comparison incomplete),
  writes a report and keeps the work item `emerge-daily-run` current:
  `blocked` for claude when frontend jobs failed or did not finish
  (canceled, skipped, manual, none at all), `installed` when they passed.
  The pipeline is judged once its frontend jobs are done (about 04:50),
  without waiting for the backend jobs (until about 06:30).
  One note per outcome (first judgement, then one "Aktualisiert:" note per
  later frontend job change), each with a revision key, never sent twice (a
  retry checks a complete ledger listing first). Notes never hold up an item
  update: a superseded outcome's unsent note is dropped.
  LaunchAgent on the Studio at 05:15 and 07:00; an unreadable pipeline is
  reported from 07:00 on, once a day, and the recorded outcome is written
  back (or a fresh one, if the frontend jobs changed meanwhile and have all
  finished)
  once the pipeline can be read again.
