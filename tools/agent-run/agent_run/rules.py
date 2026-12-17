"""The versioned rules and templates in agent-stuff/coordination/."""
from __future__ import annotations

import datetime as dt
import os
import re
import subprocess

from . import secretscan

COORD = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                      "..", "..", "..", "coordination"))
EXPIRES_RE = re.compile(r"^Expires: (\d{4}-\d{2}-\d{2})\b")


def path(*parts):
    return os.path.join(COORD, *parts)


def read(*parts):
    with open(path(*parts), encoding="utf-8") as fh:
        return fh.read()


def all_files():
    out = []
    for root, dirs, files in os.walk(COORD):
        dirs[:] = sorted(d for d in dirs if d not in {"__pycache__", ".git"})
        out.extend(os.path.join(root, f) for f in sorted(files) if not f.endswith(".pyc"))
    return out


def secret_findings():
    """Findings in every file of coordination/ (rules, templates, tests, README)."""
    return secretscan.scan_paths(all_files())


def campaign_expiry():
    """{file: date or None} for every campaign add-on (None = no valid Expires header)."""
    out = {}
    d = path("rules", "campaigns")
    for name in sorted(os.listdir(d)):
        p = os.path.join(d, name)
        with open(p, encoding="utf-8") as fh:
            m = EXPIRES_RE.match(fh.readline())
        out[p] = dt.date.fromisoformat(m.group(1)) if m else None
    return out


def expired(today=None):
    today = today or dt.date.today()
    return sorted(p for p, d in campaign_expiry().items() if d is None or d < today)


def site_value(name):
    """``name`` from the environment, else from the private site file ``~/.config/agent-stuff/site.env``
    (chezmoi, ``KEY=VALUE`` lines, the last assignment wins; ``AGENT_STUFF_SITE_ENV`` names another
    file), else empty. A missing file means no site values; a file that exists but cannot be read
    raises ``ValueError`` (the CLI reports it), so the planner never drops a private skip or
    studio-only entry silently."""
    if name in os.environ:
        return os.environ[name]
    path = os.environ.get("AGENT_STUFF_SITE_ENV") or os.path.expanduser("~/.config/agent-stuff/site.env")
    try:
        with open(path, encoding="utf-8") as fh:
            lines = fh.read().splitlines()
    except FileNotFoundError:
        return ""
    except (OSError, UnicodeDecodeError) as exc:
        raise ValueError(f"site file {path} unreadable: {exc.__class__.__name__}") from None
    value = ""
    for line in lines:
        key, sep, rest = line.strip().partition("=")
        if sep and key.strip() == name:
            value = rest.strip().strip("'\"")
    return value


def site_list(name):
    """A comma list from ``site_value``, lower case."""
    return tuple(part.strip().lower() for part in site_value(name).split(",") if part.strip())


def skip_list():
    """Lower-case repo names that never get automatic implementation runs: ``skip.txt`` plus the
    site's private ones (``AGENT_RUN_SKIP_REPOS``, see ``site_value``)."""
    out = set(site_list("AGENT_RUN_SKIP_REPOS"))
    for line in read("skip.txt").splitlines():
        name = line.split("#", 1)[0].strip().lower()
        if name:
            out.add(name)
    return out


def rules_ref():
    """Commit of agent-stuff that holds these rules, with "+dirty" for local changes."""
    try:
        sha = subprocess.run(["git", "-C", COORD, "rev-parse", "HEAD"], capture_output=True,
                             text=True, check=True).stdout.strip()
        dirty = subprocess.run(["git", "-C", COORD, "status", "--porcelain", "--", "."],
                               capture_output=True, text=True, check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return "unknown"
    return sha + ("+dirty" if dirty else "")


def render(template, **values):
    """Replace __KEY__ placeholders; a placeholder left over is an error."""
    text = read("templates", template)
    for key, value in values.items():
        text = text.replace(f"__{key}__", str(value))
    left = sorted(set(re.findall(r"__[A-Z]{1,8}__", text)))
    if left:
        raise ValueError(f"template {template}: unfilled {', '.join(left)}")
    return text
