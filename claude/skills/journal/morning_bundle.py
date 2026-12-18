"""Read the Work App inputs for Journal's morning round."""

from __future__ import annotations

import json
import re
import subprocess
from collections.abc import Callable
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

BERLIN = ZoneInfo("Europe/Berlin")
MARKER = "Morgenbündel bis "


def work(*args: str) -> dict:
    process = subprocess.run(["work", *args, "--json"], capture_output=True, timeout=30, check=True)
    return json.loads(process.stdout)


def timestamp(value: str) -> datetime:
    # Apple's Python 3.9 expects an explicit offset; the Work App can use Z.
    return datetime.fromisoformat(value[:-1] + "+00:00" if value.endswith("Z") else value)


def marker_time(selection: dict) -> datetime | None:
    note = selection.get("note")
    if isinstance(note, str) and note.startswith(MARKER):
        try:
            cutoff = timestamp(note.removeprefix(MARKER))
        except ValueError:
            return None
        if cutoff.utcoffset() is not None:
            return cutoff
    return None


def collect(now: datetime, call: Callable[..., dict] = work) -> dict:
    local = now.astimezone(BERLIN)
    today = local.date()
    yesterday = today - timedelta(days=1)
    if local.time() < time(7):
        return {"status": "before_morning"}
    today_records = call("daily", "show", "--day", today.isoformat())["selections"]
    if any(marker_time(record) for record in today_records):
        return {"status": "already_shown"}
    prior_records = call("daily", "show", "--day", yesterday.isoformat())["selections"]
    start = max((cutoff for r in prior_records if (cutoff := marker_time(r))),
                default=datetime.combine(yesterday, time.min, tzinfo=BERLIN))
    bundles = call("items", "--project", "journal", "--campaign", "buendel")["items"]
    pattern = re.compile(r"buendel-[a-z0-9-]+-(\d{4}-\d{2}-\d{2})")
    hints, reading = [], []
    for item in bundles:
        slug = item["slug"]
        match = pattern.fullmatch(slug)
        if not match or match[1] not in {today.isoformat(), yesterday.isoformat()}:
            continue
        if item.get("merged_into") or item.get("stage") == "dropped":
            continue
        for note in call("notes", slug)["notes"]:
            if not start < timestamp(note["created_at"]) <= now:
                continue
            lines = note["text"].splitlines()
            if len(lines) != 3:
                continue
            label, _, title = lines[0].partition(" · ")
            target = {"Hinweis": hints, "Lesenswert": reading}.get(label)
            if target is not None and title:
                target.append({"bundle": slug, "title": title, "sentence": lines[1], "link": lines[2]})
    todos = call("items", "--project", "journal", "--kind", "life", "--stage", "open,active,blocked")["items"]
    obs = call("items", "--campaign", "obs-triage", "--search", f"obs-{yesterday.isoformat()}")["items"]
    # The slug is the evidence date, even if the item was edited or closed later.
    obs_pattern = re.compile(rf"obs-{re.escape(yesterday.isoformat())}-\d+")
    return {
        "status": "ready", "record": {"note": MARKER + now.isoformat(), "picks": []},
        "hints": hints, "reading": reading,
        "todos": [item for item in todos if item.get("campaign") != "buendel"],
        "obs": [item for item in obs if obs_pattern.fullmatch(item["slug"])],
    }


def main() -> int:
    try:
        result = collect(datetime.now(BERLIN))
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
        print('{"status":"work_unavailable"}')
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
