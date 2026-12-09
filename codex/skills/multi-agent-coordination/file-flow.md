# File flow (before the work-app cutover)

Read this only after a rollback to the file flow (rollback window until about
2026-12-17; `~/.config/coordination/source` missing or `file`). The cutover
to the work app happened on 2026-12-03 (agent-stuff `coordination/CUTOVER.md`);
since then the main text of `SKILL.md` applies. Everything below is the
pre-cutover text, kept unchanged in substance so a rollback can use it.

The coordination state then lives in `~/workspaces/ws-work-planning/coordination`
(queue, started/parked/merged/dropped lists, `.out` reports, acks, heartbeat
file). Briefs reference `katharina/_rules-common.txt` instead of agent-stuff
`coordination/rules/common.md`. `coordinator-start/file-flow.md` holds the v1
periodic check prompt and the file-flow runner reference.

Note: the second Claude account (`claude-katharina`) has been out of service
since 2026-12-03 (owner). A rollback does not bring it back by itself; a clerk
then runs on the account the owner names.

## Codex workers hand off locally

Owner 2026-11-16: no branches on GitHub, no pull requests. A Codex
implementation worker commits on exactly one local branch `codex-q/<job>` (for
example `codex-q/r101-daybook`) in its clone `~/workspaces/ws-cx-<job>/<repo>`,
pushes nothing and stops; its final message ends with `HANDOFF <clone path>
<branch> <head sha>`, and the runner's closeout adds a `CLONE` line with the
same facts. It never merges, never pushes and never deploys.

## Claude clerks review, merge and deliver

A clerk (a Claude worker on the coordinator's behalf, then usually on the
second account; normally started by `automerge.sh`) handles one finished job
without repo overlap with other clerks: `git fetch <clone> codex-q/<job>` into
a fresh worktree from `origin/<integration branch>` (main, or develop where
AGENTS.md says so), rebase, the gate (blocked checks included), the
cross-family review gate (`claude-review-loop`) until clean, merge locally,
push only the integration branch, verify with `git ls-remote`, deploy
(A-class), update the ledger, and append `<job>\t<repo>\t<merge sha>` to
`coordination/codex/merged.txt` (or `<job>\t<repo>\t<reason>` to `dropped.txt`
when the job is finally not merged: nothing left, already merged, superseded).
That line takes the job out of the merge backlog. Right after it the clerk
removes the Codex clone (`workspace-gc remove --apply --codex-idle-hours 0
<clone>`) and its own worktree (`workspace-gc remove --apply`).

A clerk blocked by something outside the review loop (a failing gate it cannot
fix, an unavailable reviewer or tool) writes no line, keeps the rebased work
and its worktree in place and reports the blocker; the coordinator starts a
new clerk for the job once the blocker clears. Review rounds never block a
clerk.

The daily `workspace-gc` run removes the rest: the closed job's Codex clone
after 6 hours idle, the clerk's worktree under the usual class A rules (48
hours idle), and the two workspace directories once the job is closed, no git
repository is left in them and nothing in them changed for 6 hours (measured
inside the directory, so the first run after closing may already qualify). No
remote feature branch is created or deleted.

Legacy jobs that still pushed `codex-q/*` to GitHub (briefs from before
2026-11-16) are merged from GitHub, and their clerk deletes the merged remote
branch: the one exception to "never delete remote branches"
(`_rules-common.txt`), only for such a legacy branch, only after the merge is
verified on the remote integration branch, stated explicitly in the clerk
brief.

## Dispatch list

`coordination/codex/queue.txt` (in ws-work-planning) is the operational Codex
dispatch list: one brief name per line, read by `feeder.sh` and refilled by
`autoround.sh`. It is not a generated copy of `/plan/`; the coordinator edits
it directly to follow the owner's instructions and mandate. Claude clerks run
from `coordination/katharina/` briefs. An empty `queue.txt` before a Codex
reset is a coordinator bug.

## Codex supply and automatic merging

Codex supply runs without the coordinator (ws-work-planning
`coordination/codex/`): `feeder.sh` keeps up to `MAX` (6) `run.sh` jobs running
from `queue.txt`, runs `codex-quota-guard` first and moves a brief to
`started.txt` only once `run.sh` has really started; `autoround.sh`, called on
every feeder loop, turns a finished scout round into per-repo briefs
`cx-rN-<repo>` (`round-tpl.md`) and queues the next scout (`scout-tpl.md`)
when the queue runs low.

Its guard rails: no new round while more than `BACKLOG_MAX` (6; the feeder
runs with 20) finished Codex jobs are unmerged or the oldest has waited longer
than `BACKLOG_HOURS` (24; feeder: 48). The backlog is the finished jobs of
`parked.txt` (not queued, not running) that are in neither `merged.txt` nor
`dropped.txt`, without `ls-remote`; only legacy jobs (pushed) still count as
merged once their branch is gone from GitHub. At most one open job per repo
(repos with an open one are skipped, their bundles stay in the scout file);
off after two empty rounds in a row or a generator failure (`autoround.off`
holds the reason; remove it to re-enable); the current pause reason is in
`autoround.pause` and `autoround.log`.

Merging starts without the coordinator: `coordination/katharina/automerge.sh`,
called first on every feeder loop (also while the Codex quota guard refuses),
starts one Claude clerk per finished job that is in neither `merged.txt` nor
`dropped.txt` (`merge-tpl.md` rendered to `merge-<job>.md` with the clone path,
branch and head SHA; `run.sh merge-<job>`) while fewer than `KMAX` (4) such
clerks run, never for a repo that a running clerk (automatic or manual)
already covers, each job once (`automerge.started`), and not while the
Katharina weekly usage reads at or above 90%. A job whose clone holds nothing
to hand off goes straight to `dropped.txt`. `automerge.off` disables it;
starts and drops are in `automerge.log`.

Each script holds a lock (`feeder.lock`, `autoround.lock`, `automerge.lock`),
so a second copy exits. Stop the feeder with `touch stop.flag` and wait for it
to exit; running Codex jobs are separate processes and keep running. Do not
edit `feeder.sh` in place while it runs (bash reads scripts incrementally):
write the new file next to it and `mv` it.

Every periodic check verifies the supply chain: feeder running, queue length,
autoround state and pause reason, automerge running (no `automerge.off`,
recent `automerge.log` lines) and the merge backlog progressing
(`merged.txt`/`dropped.txt` growing). A backlog pause (like `autoround.off`)
stops only round expansion and scout prefetch; the feeder keeps dispatching
what is already in `queue.txt`, so once that is used up Codex idles.
`automerge.sh` keeps the backlog moving; the coordinator starts a clerk by
hand only for what it does not cover (a job whose automatic clerk failed
without a `merged.txt`/`dropped.txt` line, or while `automerge.off` exists).
To stop dispatch itself, use `stop.flag`.

## Heartbeat and acknowledgements (owner 2026-11-17)

Every periodic check starts with `touch coordination/coordinator.heartbeat`
(in `~/workspaces/ws-work-planning/coordination`), and after handling a
finished Katharina report `katharina/<name>.out` (merge clerks' `merge-*.out`
included) the coordinator runs `touch coordination/acks/<name>`. The watchdog
(Studio LaunchAgent, every 5 minutes) reports a heartbeat older than 45
minutes and a report unacknowledged for 30 minutes; notifications go to
`coordination/watchdog/notifications.log`, herdr and work-app item
`coord-watchdog`. Touch the heartbeat and acks only for checks and reports
actually done.

## Second Claude account (out of service since 2026-12-03)

`claude-katharina` (auto permission mode) and `claude-katharina-yolo` (chezmoi
fish/bash functions) ran the CLI with `CLAUDE_CONFIG_DIR=~/.claude-katharina`:
own login, history and memory; `CLAUDE.md`, `settings.json` (herdr hooks),
skills, commands, agents and hooks symlinked from `~/.claude`. When one
account had weekly quota left that would expire unused, the coordinator
proposed adding workers on the other account (never moving running ones), in
herdr panes on a fast, always-awake machine (atlas or studio, not the
CPU-bound claascraft laptop). Its workers did not see the main account's
memory, so their brief carried the rules, including the decision classes. The
usage collector reported it as its own pool `claude-katharina` (account
`katharina`, never mixed into the main account); without a fresh reading it
counted as "unknown" unless the owner gave the number.
