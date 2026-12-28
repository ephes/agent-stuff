"""Whether Claude Code answers on this host; while it does not, no Claude run starts here.

After an update macOS can hold the first start of `claude` until someone confirms it on the screen; every
start hangs until then. The work app then keeps Claude runs of this host queued (or sends free ones to
another host), so they are not lost as failed. The ``deliver`` tick asks every five minutes and takes the
report back once `claude --version` answers."""
from __future__ import annotations

import os

from . import api, launch, store

MARKER = ".claude-down.json"  # no run name starts with a dot
TRUST_S = 600  # a start believes the last tick's report this long instead of waiting for its own timeout


def marker():
    return store.state_dir() / MARKER


def may_use_claude(run, run_as=None):
    """False only for a run that says it is for Codex (or runs as the agent account, Codex only)."""
    return not ("vibe" in (run_as, run.get("run_as"))
                or (run.get("account") or "").startswith("codex")
                or (run.get("model") or "").startswith("gpt-"))


def refresh(client, log, deadline_s=0):
    """Ask `claude --version` and tell the work app about a change (and every time while there is no
    answer: its flag expires). Returns the reason it does not answer, or None. Raises ApiError or
    Unreachable when a missing answer could not be reported within ``deadline_s`` (0: one try)."""
    path = marker()
    try:
        launch.run_claude(os.environ.get("AGENT_RUN_CLAUDE", "claude"), ["--version"], None)
    except launch.LaunchRefused as exc:
        reason = str(exc)
        log(f"no Claude runs on {store.host()} for now: {reason}")
        api.retry(lambda: client.report_claude(store.host(), reason), deadline_s)
        store.write_json(store.ensure_dir(path.parent) / path.name, {"at": store.iso(), "reason": reason})
        return reason
    if path.exists():
        try:
            client.report_claude(store.host())
        except (api.Unreachable, api.ApiError) as exc:
            log(f"claude answers again; not reported ({exc}), the flag in the work app expires by itself")
        path.unlink(missing_ok=True)
        log(f"claude answers again on {store.host()}: Claude runs start here as before")
    return None


def recently_down():
    """The reason of a report younger than ``TRUST_S``, else None."""
    try:
        rec = store.read_json(marker()) or {}
        return rec["reason"] if 0 <= store.age_s(rec["at"]) < TRUST_S else None
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None
