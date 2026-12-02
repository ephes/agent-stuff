# coordinator-start changelog

## Unreleased

- Cutover of plan coord-state-work-app: a v2 (work app) periodic check prompt and a
  work-app runner reference, valid once `~/.config/coordination/source` says `workapp`;
  the file-flow prompt v1 and reference stay, marked as valid until the cutover.
- Replace stale coordinator schedules on skill load, including unversioned
  prompts that could dispatch work already handled by repos-autosync.
