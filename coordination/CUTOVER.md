# Cutover: coordination state into the work app (Phase 3)

**Done on 2026-12-03** (old directory frozen as `coordination.frozen-2026-12-03`). This runbook stays
as the record and for the rollback section at the end; where a step states an account or pool rule,
the current rule is the one in the note under the precondition table.

Plan: ops-meta `reviews/coord-state-work-app-plan-2026-12-02.md` (v6) § 4 Phase 3 and "Rückweg".
The coordinator runs this on one evening, on the Studio, in **bash** (`bash -l`; the commands are
not fish). Every step has a check; stop at a failed check and fix that first. Nothing here deletes
data.

```bash
C=~/workspaces/ws-work-planning/coordination
AR=~/projects/agent-stuff/tools/agent-run/bin/agent-run
D=$(date +%Y-%m-%d)
ITEM=coord-import-2026-12          # fallback item for imported runs whose brief names no item
SCRATCH=~/workspaces/ws-cutover-$D # dry-run output, bundles, rollback probe
mkdir -p "$SCRATCH"
```

## 0. Preconditions (earlier the same day)

| # | What | Check |
|---|---|---|
| 0.1 | The work app has the import endpoint (work-ledger `378350a`, live since 2026-12-02 18:36) | `curl -s -o /dev/null -w '%{http_code}\n' -X POST https://work.home.xn--wersdrfer-47a.de/api/runs/import` prints `401` (no token), not `404` |
| 0.2 | `~/projects/agent-stuff` on studio **and** atlas contains this file, `~/projects/work-ledger` on both hosts contains the runs CLI (`work run …`, `work flag`, `work heartbeat`; work-ledger `5927c23` or later; on 2026-12-02 both checkouts were older: owner fast-forward or repos-sync) | `git -C ~/projects/agent-stuff log -1 --format=%h -- coordination/CUTOVER.md` prints a commit and `git -C ~/projects/work-ledger merge-base --is-ancestor 378350a HEAD && echo ok` prints ok (on atlas through `ssh atlas`) |
| 0.3 | The chezmoi source on studio and atlas has the switch-aware LaunchAgents (dotfiles `dca0209`, both sources fast-forwarded on 2026-12-02, nothing applied but disk-hygiene) | `test -f ~/.local/share/chezmoi/.chezmoitemplates/coord-source && echo ok` on both hosts |
| 0.4 | A `runner scheduler` token for agent-run on both hosts (owner; done 2026-12-02, `agent-run-studio`/`agent-run-atlas`, distributed by chezmoi as an age-encrypted template, dotfiles `abe5255`) | `stat -f %Lp ~/.config/agent-run/env` prints `600` on both hosts |
| 0.5 | `~/.config/work/env` on the Studio holds a token with the `coordinator` scope (import, flags) | step 4 checks it before importing anything (a 403 stops there) |
| 0.6 | Items exist | `work show $ITEM`, `work show obs-weekly`; if missing: `work upsert $ITEM --title "Import der alten Koordinationsläufe" --summary "Fallback-Item für importierte Läufe ohne eigenes Item (coord-state-work-app Phase 3)" --project work-ledger --stage implementing --owner claude --checked-at now` and `work upsert obs-weekly --title "Wöchentlicher Observability-Review" --summary "Läufe obs-weekly-<datum> (obs-triage weekly)" --project agent-stuff --stage installed --owner claude --checked-at now` |
| 0.7 | Main-account login on atlas (owner, once; § 3.5) | `ssh atlas 'env -u CLAUDE_CONFIG_DIR ~/projects/agent-stuff/tools/claude-usage-read/bin/claude-usage-read'` prints `used=`. Without it usage-collect on atlas logs `claude-main=failed`; the Studio still reports that pool |
| 0.8 | Rules in git match the live files | `diff $C/katharina/_rules-common.txt ~/projects/agent-stuff/coordination/rules/common.md` and the other rows of `coordination/README.md`; a difference goes into agent-stuff by commit + review **before** the evening |
| 0.9 | Claude runs use only the main account (owner, 2026-12-03: `claude-katharina` is no longer used; no new worker through `katharina/run.sh` or `atlas-run.sh`, automerge off by `katharina/automerge.off`). The work app offers only `claude` and `codex` per host (work-ledger `RUNS_HOST_POOLS` default `studio=claude,codex;atlas=claude,codex`, deployed) | `work run create` + `start` of a throwaway `worker` run on atlas reports `dispatch.pool` `claude`; or read the deployed default in the work-ledger checkout of the live release |
| 0.10 | Long-lived main-account token on atlas (owner; needed before the interactive sign-in there ends, 2026-12-07 at the earliest): `claude setup-token` on atlas, stored as `~/.config/claude-main/oauth-token` (mode 600) | `ssh atlas 'stat -f %Lp ~/.config/claude-main/oauth-token'` prints `600`; without it atlas runs work until the sign-in ends |

Row 0.9 held for the cutover evening only. Since 2026-12-09 the second Claude account is in use
again as its own pool: work-ledger `11dd1be` puts `claude-katharina` back into the
`RUNS_HOST_POOLS` default of both hosts (`studio=claude,claude-katharina,codex;atlas=…` the same),
and a run may name it with `--account katharina` (report ops-meta `reviews/capacity-20261209.md`).

## 1. Stop the starters

```bash
echo "$(date) cutover coord-state-work-app" > $C/codex/stop.flag
[ -e $C/codex/autoround.off ] || echo "$(date) cutover" > $C/codex/autoround.off
echo "$(date) cutover coord-state-work-app" > $C/katharina/automerge.off
uid=$(id -u)
launchctl bootout gui/$uid/de.wersdoerfer.obs-weekly 2>/dev/null; echo "obs-weekly: $?"
launchctl bootout gui/$uid/de.wersdoerfer.repos-autosync 2>/dev/null; echo "repos-autosync studio: $?"
ssh atlas 'bash -c "launchctl bootout gui/\$(id -u)/de.wersdoerfer.repos-autosync; echo repos-autosync atlas: \$?"'
```

The coordinator's own periodic check dispatches nothing from now on (delete its cron job with
`CronDelete`; step 8 sets up the v2 one). Keep the old watchdog quiet meanwhile: touch
`$C/coordinator.heartbeat` at least every 30 minutes until step 6 (the waiting loop in step 2 does
it); it will still report `automerge.off`/`stop.flag` as deliberate pauses, which is expected. repos-autosync is stopped because it starts `codex exec`
and `claude -p` agents of its own, which the idle check counts.

Check: the feeder is gone and nothing new starts.

```bash
while pid=$(readlink $C/codex/feeder.lock 2>/dev/null) && kill -0 "$pid" 2>/dev/null; do sleep 15; done
pgrep -fl 'feeder\.sh|autoround\.sh|automerge\.sh' || echo "no starters"
wc -l < $C/codex/queue.txt   # queued, never started briefs are not imported (see step 3)
```

## 2. Wait until no old run is alive (studio + atlas)

```bash
$AR import --coord-dir $C --item $ITEM --check-processes --workdir $SCRATCH/bundles \
  | python3 -c 'import json,sys; t=sys.stdin.read(); print(json.dumps(json.loads(t[:t.index("\n}")+2])["old_processes"], indent=1))'
```

Repeat (every 10-15 minutes, with `touch $C/coordinator.heartbeat` each time) until it prints `{}`. It lists `run.sh`, `atlas-run.sh`,
`feeder/autoround/automerge.sh` and `codex exec` processes per host; a host it cannot read counts as
busy. Let running workers finish; do not kill them. Then handle what they left:

- every finished Katharina report (`katharina/*.out`) is read and acknowledged as usual
  (`touch $C/acks/<name>`), so the old watchdog has no open acknowledgement:
  `python3 -c 'import json; print([f["key"] for f in json.load(open("'$C'/watchdog/latest.json"))["findings"] if f["kind"] in ("report-unacked","worker-stuck")])'`
  prints `[]` (after its next 5-minute cycle);
- `automerge.off` stays: finished Codex jobs that no clerk took are imported with their handoff
  (bundle) and merged by the new clerks.

## 3. Import: dry run

```bash
$AR import --coord-dir $C --item $ITEM --check-processes --proof --list \
    --workdir $SCRATCH/bundles > $SCRATCH/import-dry-run.txt; echo "exit $?"
grep -n '^UNRESOLVED' $SCRATCH/import-dry-run.txt
```

Check: the JSON summary in the file shows `"unresolved": 0` and `"old_processes": {}`. The
per-job reconciliation list (`--list`, one tab-separated line per job: name, source, class, kind,
state, cleanup, release, handoff, ack, notes) is the record of the import; keep the file.

Rules it applies (plan § 4 Phase 3 step 2): `merged.txt` > `dropped.txt` > a non-empty report
(`.out`, no live process; a missing runner closeout or end line only gets a note) > started only
(`unknown`) > never started (not imported). `merge-<job>` becomes a clerk with `parent=<job>`
(the old clerk of a handoff that stays open becomes worker `merge-<job>-old`). Open Codex handoffs are bundled from their clone after the secret check (a dirty
clone, a missing branch or a head other than the HANDOFF line is UNRESOLVED); `--proof` also
fetches each bundle into a fresh clone of the remote. Ack only when `acks/<name>` is at least as
new as report and log.

Reference numbers (copy of 2026-12-02 17:39): 4578 jobs; Codex merged 1467, dropped 33, report
1003, unknown 2, never started 66; Katharina report 1971, unknown 25, never started 11; 4501
importable (clerk 1459, implement 2150, scout 208, worker 684; finished 4474, unknown 27;
released 2959, held 1542; handoffs merged 1467, dropped 33, pending 1 = `cx-r237-voxhelm`);
acknowledged 1810; unresolved 0 (10 short SHAs of `pp-*` jobs expanded from `~/projects`, 7
upper-case openDAW names imported in lower case, the old clerk of `cx-r237-voxhelm` imported as
worker `merge-cx-r237-voxhelm-old` so that the new clerk can merge the stored bundle).

An UNRESOLVED case is settled in the old world first (commit or discard in the clone, a line in
`merged.txt`/`dropped.txt`), then step 3 again. Queued but never started briefs are not imported:
re-create what is still wanted as work-app runs after step 8 (`agent-run plan-round` on the next
scout run, or `work run create`).

## 4. Import: apply

```bash
$AR import --coord-dir $C --item $ITEM --hosts studio,atlas --workdir $SCRATCH/bundles --apply \
    > $SCRATCH/import-apply.txt 2>&1; echo "exit $?"; tail -5 $SCRATCH/import-apply.txt
```

It refuses (exit 2) while a case is unresolved or an old run process is alive on either host. It
first reads the fallback item and sets the flag `cutover_at` (coordinator scope; a wrong token
stops here, before any run), imports parents before clerks, uploads each open handoff's bundle and
proves it by fetching it back from the work app into a fresh clone (handoff `stored`), and sets
`account_override=claude` only when `katharina/account.main` holds a future epoch (step 3 of the
plan; `stop.flag` and `atlas-drain.status` are not taken over). Idempotent by run name: run it
again after an interruption; the second run only replays.

Check: last line `imported N runs; pending handoffs 0; conflicts 0` with N = `"import"` of the
dry run, and

```bash
work run list --since 2000-01-01T00:00:00+00:00 --json | python3 -c 'import json,sys; r=json.load(sys.stdin)["runs"]; print(len(r), sorted({x["source"] for x in r}))'
work run list --kind implement --handoff-state pending    # empty
work run list --kind implement --handoff-state stored
work flag list
```

shows the imported count (source `import`), the stored handoffs (none pending) and `cutover_at`.

## 5. Flags

```bash
work flag set scheduler_host studio --reason "cutover: agent-run schedule runs on the Studio"
work flag set watchdog_primary studio --reason "cutover: the Studio watchdog reports, atlas only when it is stale"
work flag list
```

`dispatch_paused` stays unset (set it only to hold all starts). `account_override` is set by step 4
when the old `account.main` was still running; check its `expires_at`. Since 2026-12-03
`katharina/account.main` holds 2099 (everything on the main account), so step 4 sets
`account_override=claude` until 2099. That would also pin scouts and reviews to Claude and keep
Codex out of them; on the cutover evening the host pools left `claude-katharina` out (row 0.9), so
clear it:

```bash
work flag clear account_override
work flag list    # no account_override
```

A later replay of step 4 sets it again: repeat the clear after every replay, and check
`work flag list` once more before step 8.

## 6. Flip the readers and enable the LaunchAgents

First the work-app heartbeat, so the watchdog in work-app mode does not report a missing
coordinator from its first cycle (repeat it at least every 30 minutes until step 8):

```bash
work heartbeat coordinator --note "cutover in progress"
```

On the Studio and on atlas (atlas via `ssh atlas`, run the same in `bash -c '...'`):

```bash
mkdir -p ~/.config/coordination && echo workapp > ~/.config/coordination/source
chezmoi diff | grep '^diff --git'
```

`chezmoi diff` should list only this change: the two agent-run plists and `reload-agent-run.sh`
(atlas also the coord-watchdog and usage-collect plists, `.local/bin/usage-collect`,
`.config/usage-collect` and their `reload-*.sh`). If it lists anything else (drift that is not
yours to apply), apply only these targets instead of everything:

```bash
# studio
chezmoi apply ~/Library/LaunchAgents/de.wersdoerfer.agent-run-deliver.plist \
  ~/Library/LaunchAgents/de.wersdoerfer.agent-run-schedule.plist ~/reload-agent-run.sh
# atlas: the same plus
chezmoi apply ~/Library/LaunchAgents/de.wersdoerfer.coord-watchdog.plist \
  ~/Library/LaunchAgents/de.wersdoerfer.usage-collect.plist ~/.local/bin/usage-collect \
  ~/.config/usage-collect ~/reload-coord-watchdog.sh ~/reload-usage-collect.sh
```

Otherwise `chezmoi apply --verbose`.

Check on each host:

```bash
cat ~/.config/coordination/source                                   # workapp
launchctl list | grep -E 'agent-run-(deliver|schedule)|coord-watchdog|usage-collect'
PYTHONPATH=~/projects/agent-stuff/tools/workspace-gc python3 -c 'from workspace_gc import coordsource; print(coordsource.mode())'
```

- both hosts list `agent-run-deliver`, `agent-run-schedule`, `coord-watchdog`, `usage-collect`;
- `coordsource.mode()` prints `workapp` (workspace-gc now removes a Codex clone only when its run
  is `cleanup=released`);
- after 5 minutes: `work heartbeats` shows `watchdog-studio` and `watchdog-atlas`;
  `tail ~/Library/Logs/coord-watchdog.log` and `~/.local/state/coord-watchdog/latest.json` on each
  host (atlas: "secondary ... reporting nothing");
- `tail ~/Library/Logs/agent-run-schedule.log` on the Studio shows ticks (and clerk runs
  `merge-<job>` for the stored handoffs); `work run list --kind clerk --active`;
- obs-triage weekly and disk-hygiene need no reload (they read the switch, resp. measure
  `~/.local/state/agent-run`). Re-enable the starters stopped in step 1:

```bash
launchctl bootstrap gui/$uid ~/Library/LaunchAgents/de.wersdoerfer.obs-weekly.plist
launchctl bootstrap gui/$uid ~/Library/LaunchAgents/de.wersdoerfer.repos-autosync.plist
ssh atlas 'bash -c "launchctl bootstrap gui/\$(id -u) ~/Library/LaunchAgents/de.wersdoerfer.repos-autosync.plist"'
```

## 7. Rollback probe (once, before the freeze)

The rollback (below) must work; the plan wants it tried once before the directory is frozen. All
of it runs against scratch copies; the live directory and the work app are not changed.

```bash
P=$SCRATCH/rollback-probe; mkdir -p $P/coordination/codex
cp $C/codex/{parked,merged,dropped}.txt $P/coordination/codex/
# 1. bundle-only handoff → old form (clone ws-cx-<job>/<repo>, codex-q/<job>, .out closeout, parked line)
J=$(work run list --kind implement --handoff-state stored --json | python3 -c 'import json,sys; s=[x["name"] for x in json.load(sys.stdin)["runs"]]; print(s[0] if s else "")')
echo "probe handoff: ${J:-none stored}"
if [ -n "$J" ]; then
  grep -v "^$J	" $P/coordination/codex/parked.txt > $P/p && mv $P/p $P/coordination/codex/parked.txt
  $AR rollback-handoff "$J" --coord-dir $P/coordination --ws-base $P/ws --apply
  git -C $P/ws/ws-cx-$J/* rev-parse refs/heads/codex-q/$J
  work run show "$J" --json | python3 -c 'import json,sys; print(json.load(sys.stdin)["bundle"]["head"])'
fi
# 2. the hand list of runs since the cutover
work run list --since "$(work flag list --json 2>/dev/null | python3 -c 'import json,sys; print(next(f["value"] for f in json.load(sys.stdin)["flags"] if f["name"]=="cutover_at"))')"
# 3. switch round trip on the Studio
echo file > ~/.config/coordination/source
chezmoi apply --dry-run --verbose ~/reload-agent-run.sh 2>&1 | grep -E 'bootout|rm -f|removed' | head
PYTHONPATH=~/projects/agent-stuff/tools/workspace-gc python3 -c 'from workspace_gc import coordsource; print(coordsource.mode())'
echo workapp > ~/.config/coordination/source
```

Check: (1) both heads are equal and `$P/coordination/codex/$J.out` ends with the runner closeout
(skip (1) when no handoff is stored; the same path was tested end to end on 2026-12-02 with
`cx-r237-voxhelm` against a local work app, `tools/agent-run/tests/e2e_import.py`); (2) lists only
runs created after the cutover (empty, or the clerks of step 6); (3) the dry run would remove the
agent-run plists, `coordsource.mode()` printed `file`, and the switch says `workapp` again. Then
remove the probe directory: `rm -rf $SCRATCH/rollback-probe` (scratch copies and a fresh clone
only; workspace-gc would keep the clone, its branch is on no remote).


## 8. Freeze the old directory and start the v2 check

```bash
mv $C ${C}.frozen-$D && chmod -R a-w ${C}.frozen-$D && ls -ld ${C}.frozen-$D
```

Then reload `coordinator-start` (its v2 work-app check: `work heartbeat coordinator`, `work run
list --unacknowledged --since <cutover_at>`, `work run ack`) and send the first heartbeat:
`work heartbeat coordinator --note "cutover done"`. Record the evening as a note on
`coord-state-work-app` (numbers of step 4, flags, anything unresolved) and tell the owner.

Check after 15 minutes: `work heartbeats` (coordinator, watchdog-studio, watchdog-atlas), no new
finding in `~/.local/state/coord-watchdog/latest.json`, `tail ~/Library/Logs/agent-run-deliver.log`
on both hosts.

## Rollback (two weeks from the cutover)

The file mode stays in coord-watchdog, workspace-gc, obs-triage and the chezmoi templates until
Phase 5. To go back:

1. Stop the new starts: `work flag set dispatch_paused true --reason "rollback to the file flow"`;
   wait until `work run list --active` is empty (or note the runs still active).
2. On studio and atlas: `echo file > ~/.config/coordination/source`, then `chezmoi apply` of the
   reload scripts (`~/reload-agent-run.sh`, on atlas also `~/reload-coord-watchdog.sh` and
   `~/reload-usage-collect.sh`; or everything, see step 6): they unload and remove the agent-run
   LaunchAgents and, on atlas, coord-watchdog and usage-collect. Check:
   `launchctl list | grep -E 'agent-run|coord-watchdog|usage-collect'` (studio: only the last two).
3. `chmod -R u+w ${C}.frozen-<date> && mv ${C}.frozen-<date> $C`.
4. Hand list: `work run list --since <cutover_at>`. For each run created after the cutover:
   - an implementation run with handoff `stored`: `$AR rollback-handoff <job> --coord-dir $C
     --apply` (clone `ws-cx-<job>/<repo>`, branch `codex-q/<job>`, `<job>.md`, `<job>.out` with
     closeout, parked line last; after interruption, repeat with the same paths to finish the verified
     clone and missing files; inspect any conflicting files or unmarked clone by hand). A handoff
     `integrating`: `work run cancel merge-<job>` first, then the same;
   - a merged clerk: append `<job>\t<repo>\t<merge sha>` to `codex/merged.txt`; a dropped one to
     `codex/dropped.txt`;
   - a finished worker or scout: write its report (`work run show <name>`) to
     `katharina/<name>.out` (or `codex/<name>.out`) and acknowledge it (`touch $C/acks/<name>`).
5. Remove `stop.flag`, `automerge.off` (and `autoround.off` if the owner wants rounds); start the
   feeder: `cd $C/codex && nohup ./feeder.sh >> feeder.log 2>&1 &`.
6. Reload `coordinator-start` (file-flow check v1.1 in `codex/skills/coordinator-start/file-flow.md`). Leave `dispatch_paused` set until the move back is
   decided for good.

After the two weeks: Phase 5 removes the file mode and the old runners.
