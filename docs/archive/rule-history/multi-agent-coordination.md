# multi-agent-coordination: why some rules exist

Incident and measurement background that the skill used to carry inline. The
rules themselves stay in `codex/skills/multi-agent-coordination/SKILL.md`; this
file keeps the reasons. Moved out on 2026-12-09 (skill diet, ops-meta
`reviews/harness-unhobbling-20261209.md`, findings 13 and 20).

## Decision classes (owner 2026-11-09)

Fewer owner approvals, not harder ones. The owner has little time and often
cannot judge a request, so a stream of asks gets approved unread. That is how
UniFi, Minecraft and ollama_proxy were removed live on 2026-11-05 without a
real decision (incident report
`~/projects/matters/output/unifi-incident-20261109.md`). Hence: three classes,
owner questions only for real C-class matters, and "the order binds
execution" (porting a remove route never means running it live).

## Quota pacing

- Pool choice (owner decision 2026-11-04): design and Codex Sol review in
  ws-work-planning `reviews/quota-aware-dispatch-*-20261104.md`.
- Claude burn rate: 13 parallel implementation-heavy Opus workers measured
  12-14 % of the weekly window per hour in October 2026, about 1 %/h each.
- Codex is cheap: scout round 101 (2026-11-15), about 15 per-repo jobs on the
  Sol model of that date at high effort, used about 3 % of the weekly window
  in about 10 hours. Unused Codex quota expires at the reset, so the limit is
  merge capacity, not quota.
- Codex readings come only from Codex sessions; while Codex idles the reading
  ages. Treating an aged reading as "stale" kept Codex idle until its quota
  expired (harness-unhobbling 2026-12-09, finding 1), hence the Codex
  exception in rule 2.
- The finished `codex-burn` campaign (Codex burn-down, November 2026) is
  history; its items keep `--campaign codex-burn`.

## Worker briefs

- Workflow-tool subagents can be forced to return on long slices; in one
  campaign that lost a running review five times. Long slices and finishers
  therefore run as background agents (Claude Code: the Agent tool) and nobody
  ends a turn while a review or background command runs.
- Shared scratch paths (including a shared session scratchpad) were
  overwritten by other workers, hence one `mktemp -d` per worker and per
  review round.
- Test budget (owner 2026-12-09, ops-meta `reviews/heavy-tests-20261209.md`):
  2026-12-07 to 09 workers and clerks started 389 suite-level runs in 133
  sessions, three quarters in sessions with three or more, mostly one per
  review round. On 2026-12-09 one Codex whole-suite run in the sandbox started
  a browser 165 times and left 50 crash reports on atlas; hence suites with
  browser, simulator or database-server tests go to a Claude worker or clerk.
  A transcription run held one of five test slots on studio for an hour and a
  half; hence long non-test runs get their own lane in the brief.

## Before the cutover

The file-flow rules (feeder, autoround, automerge, `queue.txt`,
`merged.txt`/`dropped.txt`, acks, heartbeat file, the second Claude account)
are kept in `codex/skills/multi-agent-coordination/file-flow.md` for the
rollback window (until about 2026-12-17).
