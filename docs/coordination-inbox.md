# Passing an item correction to a coordination

Deploy the work app with its inbox migration and update the local `work`
command before loading the new checks. Verify `work inbox --help` and
`work inbox --coordination <topic> --json`. In each existing lead session
reload `coordinator-start` (with the topic for topic leads and Journal).
Section 8 replaces stale jobs and keeps one schedule per lead. Check the
first two lines for Stamm v10, topic v5 or journal v6 and the original
session fence. Run one check immediately. Keep earlier questions and
unmarked answers in scope during the transition.

## Example

The owner corrects a date in Journal. The current item belongs to project
`sample`. Its lead has been running at version 3 since startup.

```sh
work note example "Use the revised date" --handover --reason correction --idempotency-key example-date-1 --coordination journal@2
work inbox --coordination sample --json
work show example --json
work notes example --json
work inbox --item example --json
```

The first command belongs to Journal. The others belong to the receiving
lead. Match the note number, check the evidence and amend the item and
nomination. If the result is in note 85 and the entry id was 42, finish with
`work inbox ack 42 --coordination sample@3 --result "example, note #85"`.
A second topic named with `--to` receives its own entry. A project change
can move the primary entry before acknowledgement. Re-read on 409. Stop
writing on 412. Stamm uses `work inbox --overdue --json` to follow up after
an hour. The owner still sees a single daily selection.

## Synthetic checks

Exercise the check prompts on paper, without live writes.

| Given | Expected outcome |
| --- | --- |
| Two corrections to one question arrive on the same day. The second arrives after the read. | Match by note id. Only the reviewed entry can be confirmed. Recheck before acting. |
| A question has already been resolved and the session failed before acknowledgement. | Verify the result, reference it and avoid repeating the action. Skip marked answers in the legacy scan. |
| The item was closed or merged. | Read the original note and follow the current item before deciding. |
| A named topic has no registered lead. | Its entry reaches the `stamm` inbox immediately. Stamm handles it with its own fence. |
| Journal answers an item that stays with Journal alone. | Record the outcome directly. Confirm any existing entry only after checking that outcome. |
| A stop concerns a running worker. | Suspend action, alert the responsible lead immediately and have it stop and verify the worker. |
| A proposed, stale or replaced session runs. | Proposals stay read-only. A missing heartbeat keeps the inbox in place. A 412 ends writes. |
| An unreadable or truncated inbox or an unresolved conflict. | Retry incomplete reads. Leave unresolved entries open. |
| The same overdue entry appears twice. | Stamm checks the reminder record, reminds the lead once and reports a continuing delay. |
