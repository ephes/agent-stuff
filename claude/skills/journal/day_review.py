"""Read the evidence for one Berlin calendar day on studio. Output is private JSON."""

from __future__ import annotations

import argparse
import json
import re
import subprocess
from collections import defaultdict
from datetime import date, datetime, time, timedelta
from pathlib import Path

import day_git
from morning_bundle import BERLIN, timestamp, work

READ_ERRORS = (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError)
NOISE = {"catalog", "feed", "mail", "buendel"}


def topic_map(path: Path) -> dict[str, str]:
    """Private Markdown table: topic slug, title, session, comma-separated projects."""
    mapping = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        columns = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(columns) != 4:
            continue
        match = re.match(r"`([\w.-]+)`", columns[0])
        if not match:
            continue
        topic = match[1]
        mapping[topic] = topic
        projects = re.sub(r"\([^)]*\)", "", columns[3])
        for name in projects.split(","):
            repo = name.strip(" `").removeprefix("~/projects/")
            if repo:
                mapping[repo] = topic
    if not mapping:
        raise ValueError("no topic rows")
    return mapping


def atlas(start: int, end: int) -> dict:
    result = subprocess.run(
        [
            "ssh",
            "-T",
            "-oBatchMode=yes",
            "-oConnectTimeout=5",
            "-oStrictHostKeyChecking=yes",
            "-oUpdateHostKeys=no",
            "atlas",
            "python3",
            "-",
            str(start),
            str(end),
        ],
        input=Path(day_git.__file__).read_bytes(),
        capture_output=True,
        check=True,
        timeout=90,
    )
    return json.loads(result.stdout)


def day_events(start: datetime, end: datetime) -> dict:
    """Walk recent id ranges backwards, even for items edited again since then."""
    changes = defaultdict(list)
    high = work("events", "--after", "0", "--limit", "1")["head"]
    while high:
        low = max(0, high - 500)
        rows = work("events", "--after", str(low), "--limit", "500")["events"]
        for row in rows:
            if row["id"] <= high and start <= timestamp(row["created_at"]) < end:
                changes[row["item"]].append(
                    {"at": row["created_at"], "kind": row["kind"], "summary": row["summary"]}
                )
        if rows and timestamp(rows[0]["created_at"]) < start:
            break
        high = low
    return changes


def collect(day: date) -> dict:
    start = datetime.combine(day, time.min, tzinfo=BERLIN)
    end = start + timedelta(days=1)
    bounds = int(start.timestamp()), int(end.timestamp())
    unavailable = []
    hosts = {}
    groups: dict[str, dict] = defaultdict(dict)
    counts = {"items": 0, "finished": 0, "commits": 0, "repos": 0, "coordinations": 0, "daily": 0}
    try:
        mapping = topic_map(Path.home() / ".config/agent-stuff/topics.md")
    except READ_ERRORS:
        mapping = {}
        unavailable.append("topics")

    try:
        changes = day_events(start, end)
    except READ_ERRORS:
        changes = {}
        unavailable.append("events")
    try:
        result = work("items")
        if result.get("truncated"):
            unavailable.append("items_truncated")
        for item in result["items"]:
            slug = item["slug"]
            if slug.partition("-")[0] in NOISE or item.get("campaign") in NOISE:
                continue
            finished = item.get("finished_at")
            done = bool(finished and start <= timestamp(finished) < end)
            events = changes.get(slug, [])
            updated = item.get("updated_at")
            changed = bool(updated and start <= timestamp(updated) < end)
            if not (events or changed or done):
                continue
            project = item["project"]
            group = groups[mapping.get(project, project)]
            group.setdefault("items", []).append(
                {
                    "slug": slug,
                    "project": project,
                    "title": item["title"],
                    "current_stage": item["stage"],
                    "finished_at": finished if done else None,
                    "updated_at": updated if changed else None,
                    "events": sorted(events, key=lambda e: e["at"]),
                }
            )
            counts["items"] += 1
            counts["finished"] += int(done)
    except READ_ERRORS:
        unavailable.append("items")

    # The register exposes only the latest snapshot, including its update time.
    try:
        for coord in work("coord", "list")["coordinations"]:
            if start <= timestamp(coord["updated_at"]) < end:
                groups[coord["slug"]]["coordination"] = {
                    "updated_at": coord["updated_at"],
                    "state": coord["state"],
                }
                counts["coordinations"] += 1
    except READ_ERRORS:
        unavailable.append("coordinations")
    try:
        records = work("daily", "show", "--day", day.isoformat())["selections"]
        groups["journal"]["daily"] = records
        counts["daily"] = len(records)
    except READ_ERRORS:
        unavailable.append("daily")

    for host in ("studio", "atlas"):
        try:
            logs = day_git.scan(Path.home() / "projects", *bounds) if host == "studio" else atlas(*bounds)
            hosts[host] = {"scanned": logs["scanned"], "failed": logs["failed"]}
            for repo, entries in logs["repos"].items():
                repos = groups[mapping.get(repo, repo)].setdefault("repos", {})
                if repo not in repos:
                    repos[repo] = {}
                    counts["repos"] += 1
                for entry in entries:
                    sha = entry["sha"]
                    if sha not in repos[repo]:
                        repos[repo][sha] = {
                            "at": datetime.fromtimestamp(entry["time"], BERLIN).isoformat(),
                            "subject": entry["subject"],
                            "hosts": [],
                        }
                        counts["commits"] += 1
                    repos[repo][sha]["hosts"].append(host)
        except READ_ERRORS:
            unavailable.append(host)
    return {
        "date": day.isoformat(),
        "timezone": BERLIN.key,
        "counts": counts,
        "hosts": hosts,
        "unavailable": unavailable,
        "coordination_scope": "latest_snapshot_only",
        "topics": groups,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--date", required=True, type=date.fromisoformat)
    args = parser.parse_args()
    print(json.dumps(collect(args.date)))


if __name__ == "__main__":
    main()
