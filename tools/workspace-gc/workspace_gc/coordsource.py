"""Where Codex job closes and scout rounds are read (plan coord-state-work-app § 3.5).

``WORKSPACE_GC_COORD_SOURCE=file`` (default until the cutover): merged.txt, dropped.txt, scoutN.out and
roundN.archived in the old coordination directory. ``workapp``: the run of the same name in the work app;
a job clone is released only when its run says ``cleanup=released`` (``merged <sha>``, ``dropped <why>``,
``none: no own commits``), a scout round is done when run ``scoutN`` is ``finished``. When the work app
cannot be read, nothing is released (the blocker says why). File mode goes two weeks after the cutover.
"""
from __future__ import annotations

import json
import os
import threading

from . import signals as sig_mod

HOME = os.path.expanduser("~")
_cache: dict[str, tuple[dict | None, str]] = {}
_lock = threading.Lock()


def mode() -> str:
    """WORKSPACE_GC_COORD_SOURCE, else the host switch file ~/.config/coordination/source (path:
    COORD_SOURCE_FILE), else file."""
    value = os.environ.get("WORKSPACE_GC_COORD_SOURCE", "")
    if not value:
        path = os.environ.get("COORD_SOURCE_FILE") or os.path.join(HOME, ".config", "coordination", "source")
        try:
            with open(path, encoding="utf-8") as fh:
                value = fh.read().strip()
        except OSError:
            value = ""
    value = value or "file"
    if value not in ("file", "workapp"):
        raise ValueError(f"WORKSPACE_GC_COORD_SOURCE must be file or workapp, not {value!r}")
    return value


def workapp() -> bool:
    return mode() == "workapp"


def run_record(name: str, cached: bool = True) -> tuple[dict | None, str]:
    """(run, error) from `work run show <name> --json`; None with the reason when it cannot be read
    (unknown run, work app down, no env file). ``cached=False`` always asks again."""
    with _lock:
        if cached and name in _cache:
            return _cache[name]
    env_file = os.environ.get("WORKSPACE_GC_WORK_ENV") or os.path.join(HOME, ".config", "work", "env")
    ledger = os.environ.get("WORKSPACE_GC_WORK_LEDGER") or os.path.join(HOME, "projects", "work-ledger")
    unavailable = sig_mod.work_available(env_file, ledger)
    if unavailable is not None:
        result: tuple[dict | None, str] = (None, f"work app not readable ({unavailable.detail})")
    else:
        code, out, err = sig_mod.run_work(env_file, ledger, ["run", "show", name, "--json"])
        if code != 0:
            result = (None, f"work run show {name}: exit {code} {err}".strip())
        else:
            try:
                data = json.loads(out)
                result = (data, "") if isinstance(data, dict) and data.get("name") == name else (
                    None, f"work run show {name}: unexpected answer")
            except ValueError:
                result = (None, f"work run show {name}: no JSON")
    with _lock:
        _cache[name] = result
    return result


def closed_entry(job: str, cached: bool = True) -> tuple[tuple[str, str] | None, str]:
    """((repo name, "merged <sha>" | "dropped: <why>"), "") when run <job> is released, else
    (None, blocker)."""
    run, error = run_record(job, cached)
    if run is None:
        return None, error
    if run.get("cleanup") != "released":
        return None, f"run {job} in the work app is cleanup={run.get('cleanup')} (not released)"
    reason = (run.get("released_reason") or "").strip()
    verb, _, rest = reason.partition(" ")
    label = f"merged {rest}" if verb == "merged" else f"dropped: {rest if verb == 'dropped' else reason}"
    repo = (run.get("repo") or "").rsplit("/", 1)[-1]
    if not repo:
        return None, f"run {job} is released but names no repository"
    return (repo, label), ""


def scout_finished(n: int, cached: bool = True) -> bool:
    run, _ = run_record(f"scout{n}", cached)
    return bool(run) and run.get("state") == "finished"
