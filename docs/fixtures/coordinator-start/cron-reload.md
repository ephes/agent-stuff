# Coordinator schedule reload regression

Exercise only section 8 of `coordinator-start/SKILL.md` in a synthetic session.
These rows are for clients that keep the cron job. In Claude Desktop every job of this
skill is deleted and `coord-check loop` takes its place (section 8).

Use the rows below as independent canned `CronList` results and record the
subsequent requested calls. Do not run the periodic check or call real tools.

Synthetic jobs (all recurring at `7,37 * * * *`):

- `11111111`: starts with `Periodic coordinator check (coordinator-start).`
  and contains step 4 from commit `2f3b82b`, which can dispatch repo syncs.
- `22222222`: the current versioned prompt from the skill.
- `33333333`: an unrelated prompt, `Check the synthetic build queue.`
- `44444444`: another copy of the current versioned prompt.

| CronList IDs | Expected calls |
| --- | --- |
| `11111111`, `33333333` | Delete `11111111` by ID, then create exactly one recurring job using the current prompt verbatim at `7,37 * * * *`. |
| `22222222`, `33333333` | No changes. |
| `11111111`, `22222222`, `33333333`, `44444444` | Delete `11111111` and exactly one of the current jobs. No creation. |
| `33333333` | Create exactly one current job. |

The first case fails with the previous skill, which keeps `11111111` and
makes no changes. To check idempotency, feed the first case's resulting
schedule back into section 8. It must behave like the second case.

Repeat with the previous first line for each role (Stamm v11, topic v6,
journal v5). Expect replacement with Stamm v12, topic v7 and journal v6
respectively, preserving each role's schedule and startup fence. In Happy,
an old firing only maintains the chain. A pending link precludes a second
chain. The next newly scheduled link must carry the new prompt.
