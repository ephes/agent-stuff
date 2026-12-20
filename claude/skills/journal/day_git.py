"""Read commit subjects on one host. Also runs from stdin on atlas."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path


def scan(projects: Path, start: int, end: int) -> dict:
    """Unix seconds, inclusive start and exclusive end, by committer date."""
    repos = {}
    failed = []
    scanned = 0
    for repo in sorted(projects.iterdir()):
        if not (repo / ".git").exists():
            continue
        scanned += 1
        try:
            # Filtering after traversal also catches branches with out-of-order dates.
            log = subprocess.run(
                [
                    "git",
                    "log",
                    "--all",
                    f"--since-as-filter=@{start}",
                    f"--until=@{end - 1}",
                    "--no-show-signature",
                    "--format=%H%x00%ct%x00%s",
                    "-z",
                ],
                cwd=repo,
                env=dict(os.environ, GIT_OPTIONAL_LOCKS="0", GIT_NO_LAZY_FETCH="1"),
                capture_output=True,
                check=True,
                timeout=30,
            )
            fields = iter(log.stdout.decode("utf-8", "replace").split("\0"))
            entries = [
                {"sha": sha, "time": int(seconds), "subject": subject}
                for sha, seconds, subject in zip(fields, fields, fields)
            ]
            if entries:
                repos[repo.name] = entries
        except (OSError, ValueError, subprocess.SubprocessError):
            failed.append(repo.name)
    return {"scanned": scanned, "failed": failed, "repos": repos}


if __name__ == "__main__":
    print(json.dumps(scan(Path.home() / "projects", int(sys.argv[1]), int(sys.argv[2]))))
