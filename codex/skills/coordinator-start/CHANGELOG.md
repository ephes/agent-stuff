# coordinator-start changelog

## Unreleased

- Nothing stays parked because of review rounds (owner 2026-12-09: "nie
  gefragt, nie geparkt"): the restart check re-dispatches slices an agent
  parked under the old round rule, with the review-until-clean rule in the
  brief, and never asks the owner whether to continue them. The work-app
  periodic check prompt is now v3: a clerk that ended blocked by a temporary
  blocker is restarted once the blocker clears instead of being left with a
  note.
- Cutover of plan coord-state-work-app: a v2 (work app) periodic check prompt and a
  work-app runner reference, valid once `~/.config/coordination/source` says `workapp`;
  the file-flow prompt v1 and reference stay, marked as valid until the cutover.
- Replace stale coordinator schedules on skill load, including unversioned
  prompts that could dispatch work already handled by repos-autosync.
