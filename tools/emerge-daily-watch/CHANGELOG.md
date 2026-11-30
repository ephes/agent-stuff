# emerge-daily-watch changelog

## Unreleased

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
