# tm-guard changelog

## Unreleased

- Tests: stub programs start without the check of new files by macOS (`tools/testkit/stubs.py`). No change to the tool.

- Reject band timestamps more than five minutes ahead of the probe and repair
  future maxima from older probes without resetting the stall timer. The first
  valid timestamp after a rejected one only sets a new baseline.

- Restart stall timing on a confirmed destination change. Compare counters with
  their last observed values so measurement gaps still count toward stall alerts.

- Skip the remote band scan when `tmutil` confirms idle and report the reason.

- Keep a confirmed remote report successful when the local summary cache
  write fails, and log a warning.
- Refuse to start a probe if the acquired run lock no longer matches the
  state directory's lock file.
- Bound local JSON state reads. Treat unreadable progress and summary files
  as missing. Preserve unreadable ownership receipts and block new probes.
- Restart stall timing and the band-write baseline after a backward clock
  step while preserving the last known backup status.
- Reset the band-write baseline after confirmed idle or a change of Time
  Machine destination UUID.

- Preserve exact byte and file counts in reports and progress tracking.
  Reject fractional counts.
- Treat status with an invalid `Running` flag as unreadable. Accept
  plist booleans and the legacy integers 0 and 1.

- Sync ownership records before releasing the `tmutil` gate and report
  publication failures as probe errors. Persist progress state durably.
- Report an unknown start or kill time for live ownership records with
  unreadable timestamps and keep further probes blocked.

- New tool: a five-minute Time Machine stall probe for the Studio
  (LaunchAgent `de.wersdoerfer.tm-guard`, chezmoi). Records whether `tmutil
  status` answers within 120 s (a child killed by its own PID when it does
  not; one that still does not exit blocks further `tmutil` runs and is
  reported as `hung`), phase and progress, whether automatic backups are on
  (off is a normal state), and the newest band write in the bundle on
  fractal (read-only SSH), and counts how long a running backup went
  without any progress. Reported to macmini (`obs_ctl.py timemachine`) for
  Nyxmon's "Studio Time Machine progress" check: warning after 2 hours
  without progress, critical after 6 hours, when `tmutil` does not answer or
  when the probe falls silent. Follow-up of the stall of 2026-11-19/20.
