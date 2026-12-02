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


def skip_list():
    """Lower-case repo names that never get automatic implementation runs."""
    out = set()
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
