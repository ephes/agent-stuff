"""Command line of agent-run (see README)."""
from __future__ import annotations

import argparse
import json
import os
import sys

from . import afterboot, api, importer, problems, relay, rollback, runner, schedule, secretscan, store, ticks

COMMANDS = {"run", "deliver", "after-boot", "resync", "gc", "schedule", "plan-round", "intent", "integrated",
            "status", "check-secrets", "import", "rollback-handoff", "review", "problem"}


def _client():
    return api.Client()


def _coordinator_config(env_file):
    """URL and token for the import: the environment, else the coordinator's work CLI env file."""
    values = api._env_file_values(env_file)
    url = os.environ.get("WORK_API_URL") or values.get("WORK_API_URL", "")
    token = os.environ.get("WORK_API_TOKEN") or values.get("WORK_API_TOKEN", "")
    return url, token


def _attempt_env():
    adir = os.environ.get("AGENT_RUN_DIR")
    aid = os.environ.get("AGENT_RUN_ATTEMPT")
    if not adir or not aid:
        raise SystemExit("agent-run: AGENT_RUN_DIR/AGENT_RUN_ATTEMPT not set (only inside a run)")
    return store.Path(adir), aid


def cmd_intent(a):
    adir, aid = _attempt_env()
    journal = store.clerk_journal(adir)
    store.journal_append(journal, {"type": "intent", "sha": a.sha,
                                   "branch": a.branch, "deploy_target": a.deploy_target})
    try:
        api.retry(lambda: _client().intent(aid, a.sha, a.deploy_target),
                  runner.START_DEADLINE_S, runner.RETRY_DELAY_S)
    except (api.Unreachable, api.ApiError, ValueError) as exc:
        print(f"agent-run intent: NOT recorded in the work app ({exc}). Do not push; retry.",
              file=sys.stderr)
        return 1
    store.journal_append(journal, {"type": "intent_accepted", "sha": a.sha, "deploy_target": a.deploy_target})
    print(f"intent recorded: {a.sha} -> {a.branch} (deploy: {a.deploy_target})")
    return 0


def cmd_integrated(a):
    adir, _ = _attempt_env()
    journal = store.clerk_journal(adir)
    if not any(r.get("sha") == a.sha
               for r in runner.accepted_intents(store.read_journal(journal))):
        print("agent-run integrated: no intent for this sha accepted by the work app in this"
              " attempt; run `agent-run intent` first", file=sys.stderr)
        return 1
    store.journal_append(journal, {"type": "integrated", "sha": a.sha, "deploy": a.deploy, "note": a.note})
    print(f"recorded: {a.sha} deploy={a.deploy}")
    return 0


def cmd_review(a):
    adir = os.environ.get("AGENT_RUN_DIR")
    if not adir:
        print("agent-run review: AGENT_RUN_DIR not set (only inside a Codex run)", file=sys.stderr)
        return 2
    return relay.request(adir, a.repo, a.base, baseline_ref=a.baseline_ref, slice_id=a.slice_id,
                         reviewer=a.reviewer, timeout=a.timeout,
                         continue_after=a.continue_after, verdicts=a.verdicts)


def cmd_status(a):
    for name, aid, adir in store.attempts():
        if a.name and name != a.name:
            continue
        att = store.read_json(adir / "attempt.json", {})
        res = store.read_json(adir / "result.json") or {}
        dl = store.read_json(adir / "delivered.json")
        print(f"{name}\t{aid}\t{att.get('phase')}\t{res.get('state', '-')}\t"
              f"{'delivered' if dl else 'pending' if res else '-'}\t{att.get('created_at')}")
    return 0


def cmd_after_boot(a):
    url, token = _coordinator_config(a.env_file)
    if not url or not token:
        print(f"agent-run after-boot: no coordinator token (WORK_API_URL/WORK_API_TOKEN, {a.env_file})",
              file=sys.stderr)
        return 2
    done = afterboot.after_boot(_client(), api.Client(url, token), dry_run=a.dry_run)
    if a.json:
        print(json.dumps({"runs": done}, indent=2))
    else:
        for row in done:
            print(f"{row['run']}\t{row['attempt']}\t{row['outcome']}\t{row['detail']}")
    return 0


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] not in COMMANDS and not argv[0].startswith("-"):
        argv.insert(0, "run")
    p = argparse.ArgumentParser(prog="agent-run", description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("run", help="run one attempt of <name> (default command)")
    s.add_argument("name")
    s.add_argument("--run-as", choices=["jochen", "vibe"], default=None,
                   help="vibe: the worker runs as the agent account through the root-owned starter"
                        " agent-run-vibe (scouts, reviews and code); default: the work app's"
                        " dispatch.run_as, else the owner")
    s = sub.add_parser("deliver", help="deliver spooled results, settle dead attempts")
    s.add_argument("--no-start", action="store_true", help="do not start runs assigned here")
    s = sub.add_parser("after-boot", help="restart and start the runs a reboot of this host killed"
                       " (coordinator token)")
    s.add_argument("--dry-run", action="store_true", help="only list; settles and changes nothing")
    s.add_argument("--json", action="store_true", help="print the outcomes as JSON")
    s.add_argument("--env-file", default="~/.config/work/env",
                   help="WORK_API_URL/WORK_API_TOKEN of a coordinator token")
    sub.add_parser("resync", help="re-create runs/attempts after a work-app restore")
    s = sub.add_parser("gc", help="remove attempt dirs 14 days after the confirmed finish")
    s.add_argument("--days", type=int, default=store.RETENTION_DAYS)
    s.add_argument("--dry-run", action="store_true",
                   help="only list what is due: directory, age, size, and why one stays")
    sub.add_parser("schedule", help="planner tick (only on the scheduler_host)")
    s = sub.add_parser("plan-round", help="implement runs from a finished scout run")
    s.add_argument("scout")
    s.add_argument("--dry-run", action="store_true")
    s = sub.add_parser("intent", help="clerk: record the integration intent before the push")
    s.add_argument("--sha", required=True)
    s.add_argument("--branch", required=True)
    s.add_argument("--deploy-target", required=True, help="service name or none")
    s = sub.add_parser("integrated", help="clerk: record push and deploy result")
    s.add_argument("--sha", required=True)
    s.add_argument("--deploy", required=True, choices=["ok", "none", "failed", "unclear"])
    s.add_argument("--note", default="")
    s = sub.add_parser("review", help="inside a Codex run: review the committed work base..HEAD"
                       " through the runner's relay (outside the sandbox)")
    s.add_argument("--repo", default=".", help="the clone (committed work only)")
    s.add_argument("--base", required=True,
                   help="the commit the slice started from (a ref is resolved in the clone)")
    s.add_argument("--baseline-ref", help="re-review: the previous round's baseline_commit")
    s.add_argument("--slice-id")
    s.add_argument("--continue-after", metavar="REASON",
                   help="with --slice-id and --reviewer codex: the reason for a third or later"
                        " round (codex-review-loop's round gate, exit 5 without it)")
    s.add_argument("--verdicts", metavar="SPEC",
                   help="with --slice-id and --reviewer codex: verdicts on the previous"
                        " round's findings, e.g. accepted:1,rejected:2")
    s.add_argument("--reviewer", choices=sorted(relay.REVIEWERS), default=relay.DEFAULT_REVIEWER,
                   help="claude (default) or, only when it is unavailable, codex")
    s.add_argument("--timeout", type=float, default=4 * 3600,
                   help="seconds to wait for the result (default 4 h)")
    s = sub.add_parser("problem", help="inside a run: record a harness problem for the final report")
    s.add_argument("text", nargs="+", help="one line: what failed, where, what you did instead")
    s = sub.add_parser("status", help="local attempts")
    s.add_argument("name", nargs="?")
    s = sub.add_parser("check-secrets", help="secret check over files or directories")
    s.add_argument("paths", nargs="+")
    s = sub.add_parser("import", help="cutover: import the old coordination directory (dry run by default)")
    s.add_argument("--coord-dir", required=True, help="the old coordination directory (read only)")
    s.add_argument("--ws-base", default=None, help="where the Codex clones ws-cx-<job> live (~/workspaces)")
    s.add_argument("--item", required=True,
                   help="existing item for runs whose brief names no existing item (e.g. coord-import-2026-12)")
    s.add_argument("--workdir", default=None, help="directory for the handoff bundles (default: temporary)")
    s.add_argument("--list", action="store_true", help="print the per-job reconciliation list")
    s.add_argument("--proof", action="store_true", help="dry run: fetch each bundle into a fresh clone")
    s.add_argument("--check-processes", action="store_true", help="dry run: also look for old runners")
    s.add_argument("--hosts", default="studio,atlas", help="hosts checked for old run processes")
    s.add_argument("--no-process-check", action="store_true",
                   help="tests against a copy only: do not look for old run processes")
    s.add_argument("--env-file", default="~/.config/work/env",
                   help="WORK_API_URL/WORK_API_TOKEN of a coordinator token (only for --apply)")
    s.add_argument("--apply", action="store_true", help="write to the work app")
    s = sub.add_parser("rollback-handoff",
                       help="rollback window: hand stored handoffs back to the old file pipeline")
    s.add_argument("names", nargs="+", help="implementation runs with a stored handoff")
    s.add_argument("--coord-dir", required=True, help="the old coordination directory (renamed back)")
    s.add_argument("--ws-base", default=None, help="where the clones ws-cx-<job> go (~/workspaces)")
    s.add_argument("--env-file", default="~/.config/work/env",
                   help="WORK_API_URL/WORK_API_TOKEN of a coordinator token")
    s.add_argument("--apply", action="store_true", help="clone and write (default: dry run)")
    a = p.parse_args(argv)
    try:
        if a.cmd == "run":
            return runner.run_attempt(a.name, run_as=a.run_as)
        if a.cmd == "deliver":
            pending = ticks.deliver(_client(), start_assigned=not a.no_start)
            ticks.daily_gc()
            return 1 if pending else 0
        if a.cmd == "after-boot":
            return cmd_after_boot(a)
        if a.cmd == "resync":
            done, damaged, missing = ticks.resync_counts(_client())
            text = f"resynced {done} attempts"
            if damaged:
                text += f", skipped {damaged} with damaged spool files"
            if missing:
                text += f", {missing} not restored (reasons above): repeat on every host, keep dispatch paused"
            print(text)
            return 1 if damaged or missing else 0
        if a.cmd == "gc":
            rows = ticks.gc_rows(a.days, dry_run=True) if a.dry_run else ticks.run_gc(a.days)
            for r in rows:
                what = "keep" if r["keep"] else "would remove" if a.dry_run else "removed"
                age = "-" if r["age"] is None else f"{r['age']:.1f} days"
                print(f"{what}\t{age}\t{r['size'] / 1e6:.2f} MB\t{r['path']}"
                      + (f"\t{r['keep']}" if r["keep"] else ""))
            print(ticks.gc_summary(rows, a.dry_run))
            return 0
        if a.cmd == "schedule":
            done = schedule.schedule(_client())
            if any(done[k] for k in ("clerks", "spawned", "assigned")):
                runner.log(f"schedule: {done}")
            return 0
        if a.cmd == "plan-round":
            created, skipped = schedule.plan_round(_client(), a.scout, a.dry_run)
            for n in created:
                print(f"{'would create' if a.dry_run else 'created'} {n}")
            for n in skipped:
                print(f"skipped {n}")
            return 0
        if a.cmd == "intent":
            return cmd_intent(a)
        if a.cmd == "integrated":
            return cmd_integrated(a)
        if a.cmd == "status":
            return cmd_status(a)
        if a.cmd == "review":
            return cmd_review(a)
        if a.cmd == "problem":
            return problems.record(os.environ.get("AGENT_RUN_DIR"),
                                   os.environ.get("AGENT_RUN_ATTEMPT"), a.text)
        if a.cmd == "import":
            return importer.main(a, lambda: api.Client(*_coordinator_config(a.env_file)))
        if a.cmd == "rollback-handoff":
            return rollback.main(a, api.Client(*_coordinator_config(a.env_file)))
        if a.cmd == "check-secrets":
            return secretscan.main(a.paths)
    except api.Unreachable as exc:
        print(f"agent-run: work app unreachable: {exc}", file=sys.stderr)
        return runner.EX_NOAPP
    except (api.ApiError, ValueError) as exc:
        print(f"agent-run: {exc}", file=sys.stderr)
        return 2
    return 2
