"""``agent-run schedule`` (planner tick) and ``agent-run plan-round`` (scout -> implement runs)."""
from __future__ import annotations

import fcntl
import os
import re

from . import api, rules, runner, store, ticks
from .runner import log

DEFAULT_SCHEDULER_HOST = "studio"
SPAWN_MAX = int(os.environ.get("AGENT_RUN_SPAWN_MAX", "3"))
COOLDOWN_S = 600  # a run whose start was blocked here is offered again after 10 min
# Repos that need the Mac with Xcode/simulators (from coordination/katharina/atlas-run.sh)
STUDIO_ONLY = re.compile(r"^(fitness20|podcast|emerge.*|djdesk)$", re.I)
OTHER_HOST = {"studio": "atlas", "atlas": "studio"}


def clerk_payload(job):
    name = f"merge-{job['name']}"
    return {
        "name": name, "kind": "clerk", "parent": job["name"], "item": job.get("item"),
        "campaign": job.get("campaign"), "repo": job["repo"], "integrates": True,
        "host_requirement": job.get("host_requirement") or "any",
        "brief": rules.render("clerk.md", NAME=name, JOB=job["name"], REPO=job["repo"],
                              RULES="rules/common.md"),
        "rules_ref": rules.rules_ref(), "created_by": "agent-run schedule",
    }


def schedule(client, host=None):
    """One planner tick. Returns a dict of what it did (for the log and tests)."""
    host = host or store.host()
    done = {"clerks": [], "spawned": [], "assigned": [], "skipped": None}
    active = client.flag("scheduler_host") or DEFAULT_SCHEDULER_HOST
    if active != host:
        done["skipped"] = f"scheduler_host is {active}"
        return done
    lockf = open(store.ensure_dir(store.state_dir()) / ".schedule.lock", "a")
    try:
        fcntl.flock(lockf, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        lockf.close()
        done["skipped"] = "another schedule tick runs"
        return done
    try:
        # 1. a clerk run for every stored handoff without one (idempotent by name)
        for job in client.list_runs(kind="implement", handoff_state="stored"):
            if client.list_runs(kind="clerk", parent=job["name"]):
                continue
            try:
                client.create_run(clerk_payload(job))
                done["clerks"].append(f"merge-{job['name']}")
            except api.ApiError as exc:
                if exc.status != 409:
                    raise
                log(f"schedule: clerk for {job['name']}: {exc}")
        # 2./3. offer every queued implement and clerk run (also earlier refused ones)
        spawned = 0
        for kind in ("clerk", "implement"):
            for run in client.list_runs(kind=kind, state="queued"):
                need = run.get("host_requirement") or "any"
                assigned = run.get("assigned_host")
                if need not in ("any", host) and need in OTHER_HOST and assigned != need:
                    client.assign(run["name"], need)
                    done["assigned"].append(run["name"])
                    continue
                if (assigned and assigned != host) or need not in ("any", host):
                    continue
                if spawned >= SPAWN_MAX or ticks.lock_busy(run["name"]) or \
                        runner.recently_blocked(run["name"], COOLDOWN_S):
                    continue
                ticks.spawn(run["name"])
                done["spawned"].append(run["name"])
                spawned += 1
    finally:
        lockf.close()
    return done


# plan-round ----------------------------------------------------------------------------------
TSV_BLOCK = re.compile(r"```bundles\n(.*?)```", re.S)
ROW_A = re.compile(r"\|\s*(B\d+)\s*[—-]\s*([^|]+)\|\s*([^:|]+):\s*([^|]+)\|")
ROW_B = re.compile(r"\|\s*(\d+)\s*\|\s*([^|/]+?)\s*/\s*([^|]+?)\s*\|\s*([^|]+?)\s*\|")


def parse_bundles(tsv_text=None, md_text=None):
    """{repo: [bundle text, ...]} from the TSV (repo<TAB>bundles) or the Markdown Bundles table
    (both formats autoround-gen.py read)."""
    by = {}
    for line in (tsv_text or "").splitlines():
        parts = line.rstrip("\n").split("\t")
        if len(parts) >= 2 and parts[0].strip() and parts[1].strip():
            by.setdefault(parts[0].strip(), []).append(parts[1].strip())
    if by:
        return by
    for line in (md_text or "").splitlines():
        m = ROW_A.match(line)
        if m:
            b, title, repo, slugs = (g.strip() for g in m.groups())
        else:
            m = ROW_B.match(line)
            if not m:
                continue
            num, repo, title, slugs = (g.strip() for g in m.groups())
            b = f"B{int(num):02d}"
        repo = repo.split("/")[0].strip().strip("`")
        by.setdefault(repo, []).append(f"{b} ({title}: {slugs})")
    return by


def scout_sources(scout):
    """(tsv, markdown) of a scout run: a ```bundles block in its report, else the files in its
    workspace (ws-<name> or the old ws-cx-<name>)."""
    report = scout.get("report") or ""
    m = TSV_BLOCK.search(report)
    if m:
        return m.group(1), report
    nr = re.sub(r"\D", "", scout["name"])
    for ws in (f"ws-{scout['name']}", f"ws-cx-{scout['name']}"):
        base = store.workspaces() / ws
        tsv, md = base / f"bundles-round{nr}.tsv", base / f"scout-round{nr}.md"
        if tsv.exists() or md.exists():
            return (tsv.read_text() if tsv.exists() else None,
                    md.read_text() if md.exists() else None)
    return None, report


def plan_round(client, scout_name, dry_run=False):
    """Create one implement run per repo of a finished scout run. Returns (created, skipped)."""
    scout = client.get_run(scout_name)
    if scout.get("state") != "finished":
        raise ValueError(f"scout run {scout_name} is {scout.get('state')}, not finished")
    nr = re.sub(r"\D", "", scout_name) or "0"
    by = parse_bundles(*scout_sources(scout))
    skip = rules.skip_list()
    busy = set()
    open_runs = client.list_runs(kind="implement", state="queued") + \
        client.list_runs(kind="implement", active=1)
    for hs in ("pending", "stored", "integrating", "blocked"):
        open_runs += client.list_runs(kind="implement", handoff_state=hs)
    for run in open_runs:
        busy.add((run.get("repo") or "").split("/")[-1].lower())
    created, skipped = [], []
    for repo, bundles in by.items():
        if not re.fullmatch(r"[A-Za-z0-9._-]+", repo):
            skipped.append(f"{repo!r} (unparsable)")
            continue
        if repo.lower() in skip:
            skipped.append(f"{repo} (skip list)")
            continue
        if repo.lower() in busy:
            skipped.append(f"{repo} (open implement run or handoff)")
            continue
        name = f"impl-r{nr}-{repo.lower()}"
        payload = {
            "name": name, "kind": "implement", "repo": f"ephes/{repo}", "integrates": False,
            "campaign": scout.get("campaign"), "item": scout.get("item"),
            "host_requirement": "studio" if STUDIO_ONLY.match(repo) else "any",
            "brief": rules.render("implement.md", N=name, NR=nr, R=repo, BL="; ".join(bundles)),
            "rules_ref": rules.rules_ref(), "created_by": f"agent-run plan-round {scout_name}",
        }
        if not dry_run:
            client.create_run(payload)
        created.append(name)
    return created, skipped
