# coord-check changelog

## Unreleased

- Tests: the one with a session that has ended no longer waits a full tick. No change to the script.

- The full check is due after 50 instead of 110 minutes: the session's prompt cache lasts an hour, and every
  longer pause wrote the whole conversation to it again. `--max-s 3000` for campaigns is no longer needed.

- Once a week per topic a full check names the items nobody changed for 7 days and those with an owner
  question open that long (slugs only), for the coordination to check itself.

- Every report and `once` begin with the Lage (`tools/lage`): date, subscriptions and approvals.

- First version: `loop`, `once` and `status` (see README).
