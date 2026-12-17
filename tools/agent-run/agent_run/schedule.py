"""``agent-run schedule`` (planner tick) and ``agent-run plan-round`` (scout -> implement runs)."""
from __future__ import annotations

import fcntl
import fnmatch
import hashlib
import os
import re
from pathlib import Path

from . import api, rules, store, ticks
from .runner import log

DEFAULT_SCHEDULER_HOST = "studio"
# Repos that need the Mac with Xcode/simulators (from coordination/katharina/atlas-run.sh);
# a site adds its own private ones in AGENT_RUN_STUDIO_ONLY (see studio_only_patterns).
STUDIO_ONLY = ("fitness20", "podcast", "djdesk")


def studio_only_patterns():
    """The fixed repos plus ``AGENT_RUN_STUDIO_ONLY`` (comma list of names or globs such as
    ``client*``) from the environment or the private site file ``~/.config/agent-stuff/site.env``
    (chezmoi; ``AGENT_STUFF_SITE_ENV`` names another file)."""
    value = os.environ.get("AGENT_RUN_STUDIO_ONLY")
    if value is None:
        value = ""
        path = Path(os.environ.get("AGENT_STUFF_SITE_ENV") or Path.home() / ".config/agent-stuff/site.env")
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeDecodeError):
            lines = []
        for line in lines:
            key, sep, rest = line.strip().partition("=")
            if sep and key.strip() == "AGENT_RUN_STUDIO_ONLY":
                value = rest.strip().strip("'\"")
    return STUDIO_ONLY + tuple(part.strip().lower() for part in value.split(",") if part.strip())


def studio_only(repo):
    return any(fnmatch.fnmatchcase(repo.lower(), pattern) for pattern in studio_only_patterns())
OTHER_HOST = {"studio": "atlas", "atlas": "studio"}


def clerk_payload(job):
    name = f"merge-{job['name']}"
    return {
        "name": name, "kind": "clerk", "parent": job["name"], "item": job.get("item"),
        "campaign": job.get("campaign"), "repo": job["repo"], "integrates": True,
        "host_requirement": job.get("host_requirement") or "any",
        "brief": rules.render("clerk.md", NAME=name, JOB=job["name"], REPO=job["repo"],
                              RULES="rules/common.md"),
        "rules_ref": rules.rules_ref(),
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
                if spawned >= ticks.SPAWN_MAX or not ticks.can_start(run["name"]):
                    continue
                ticks.spawn(run["name"])
                done["spawned"].append(run["name"])
                spawned += 1
    finally:
        lockf.close()
    return done


# plan-round ----------------------------------------------------------------------------------
ROW_A = re.compile(r"\|\s*(B\d+)\s*[—-]\s*([^|]+)\|\s*([^:|]+):\s*([^|]+)\|")
ROW_B = re.compile(r"\|\s*(\d+)\s*\|\s*([^|/]+?)\s*/\s*([^|]+?)\s*\|\s*([^|]+?)\s*\|")
RANK_HEADER = re.compile(r"^\|\s*Rang\s*\|\s*Repo und Ziel\s*\|")


def parse_bundles(tsv_text=None, md_text=None):
    """Read the explicit TSV, a named scout's rank table, or the old bundle rows."""
    by = {}
    if tsv_text is not None:
        for line in tsv_text.splitlines():
            if not line.strip():
                continue
            fields = [part.strip() for part in line.split("\t")]
            if len(fields) != 2 or not all(fields):
                raise ValueError("expected repo<TAB>bundles in bundle list")
            repo, bundles = fields
            by.setdefault(repo, []).append(bundles)
    else:
        lines = (md_text or "").splitlines()
        headers = [i for i, line in enumerate(lines) if RANK_HEADER.match(line)]
        if len(headers) > 1:
            raise ValueError("multiple scout rank tables")
        if headers:
            start = headers[0] + 1
            if start >= len(lines) or not re.fullmatch(r"\|(?:\s*:?-+:?\s*\|)+\s*", lines[start]):
                raise ValueError("invalid rank table separator")
            ranks = set()
            for line in lines[start + 1:]:
                if not line.startswith("|"):
                    break
                _, rank, target, *_ = (line + "|").split("|")
                rank = rank.strip()
                repo, sep, title = target.strip().partition(" · ")
                if not re.fullmatch(r"[A-Z]+[0-9]+", rank) or not sep or not title.strip():
                    raise ValueError(f"invalid rank table row: {line!r}")
                if rank in ranks:
                    raise ValueError(f"duplicate scout rank {rank}")
                ranks.add(rank)
                by.setdefault(repo, []).append(f"{rank} ({title})")
        else:
            for line in lines:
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
    if not by:
        raise ValueError("no scout bundles found")
    if len({repo.lower() for repo in by}) != len(by):
        raise ValueError("ambiguous repository spelling in scout bundles")
    for repo in by:
        if not re.fullmatch(r"[A-Za-z0-9._-]+", repo) or ".." in repo:
            raise ValueError(f"invalid scout repository {repo!r}")
    return by


def bundles_block(report):
    blocks = re.findall(r"^```bundles[ \t]*\r?$(.*?)^```[ \t]*\r?$", report, re.M | re.S)
    count = len(re.findall(r"^```bundles[ \t]*\r?$", report, re.M))
    if count > 1 or count != len(blocks):
        raise ValueError("expected one complete bundles block")
    return blocks[0] if blocks else None


def scout_sources(scout, stem, tsv):
    report = scout.get("report") or ""
    block = bundles_block(report)
    if block is not None:
        return block, report
    name = scout["name"]
    roots = [store.workspaces() / f"ws-{prefix}{name}" for prefix in ("", "cx-")]
    for filename in (tsv, f"{stem}.md"):
        paths = [root / filename for root in roots if (root / filename).is_file()]
        if len(paths) > 1:
            raise ValueError(f"multiple workspace sources for {filename}")
        if paths:
            text = paths[0].read_text()
            return (text, None) if filename == tsv else (bundles_block(text), text)
    return None, report


def implement_name(scout, number, repo):
    if number is not None:
        name = f"impl-r{number}-{repo.lower()}"
    else:
        # Keep the scout/repo boundary distinct even when both contain hyphens.
        digest = hashlib.sha256(f"{scout}/{repo.lower()}".encode()).hexdigest()[:16]
        prefix = f"impl-{scout}-{repo.lower()}"
        name = f"{prefix[:127]}-{digest}"  # leave room for the clerk's "merge-"
    store.check_name(f"merge-{name}")
    return name


def plan_round(client, scout_name, dry_run=False):
    """Create one implement run per repo of a finished scout run. Returns (created, skipped)."""
    scout = client.get_run(scout_name)
    if scout.get("state") != "finished":
        raise ValueError(f"scout run {scout_name} is {scout.get('state')}, not finished")
    store.check_name(scout_name)
    if scout.get("kind") != "scout":
        raise ValueError(f"{scout_name} is not a scout run")
    numbered = re.fullmatch(r"scout([0-9]+)", scout_name)
    nr = numbered[1] if numbered else None
    stem = f"scout-round{nr}" if numbered else scout_name
    tsv = f"bundles-round{nr}.tsv" if numbered else f"bundles-{scout_name}.tsv"
    by = parse_bundles(*scout_sources(scout, stem, tsv))
    names = {repo: implement_name(scout_name, nr, repo) for repo in by}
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
        if repo.lower() in skip:
            skipped.append(f"{repo} (skip list)")
            continue
        if repo.lower() in busy:
            skipped.append(f"{repo} (open implement run or handoff)")
            continue
        name = names[repo]
        try:
            client.get_run(name)
        except api.ApiError as exc:
            if exc.status != 404:
                raise
        else:
            skipped.append(f"{repo} ({name} already exists)")
            continue
        payload = {
            "name": name, "kind": "implement", "repo": f"ephes/{repo}", "integrates": False,
            "campaign": scout.get("campaign"), "item": scout.get("item"),
            "host_requirement": "studio" if studio_only(repo) else "any",
            "brief": rules.render("implement.md", N=name, SCOUT=scout_name, STEM=stem,
                                  R=repo, BL="; ".join(bundles)),
            "rules_ref": rules.rules_ref(),
        }
        if not dry_run:
            client.create_run(payload)
        created.append(name)
    return created, skipped
