#!/usr/bin/env python3
"""Fake review harness for the relay tests: records argv, the repo's HEAD, tree and changed files
and whether attempt variables leaked; writes <run-dir>/result.json (state FAKE_REVIEW_STATE,
default CLEAN; the reviewed tree as review_copy.tree; a dangling baseline commit of the worktree
with --record-baseline) and exits FAKE_REVIEW_RC (default 0)."""
import json
import os
import subprocess
import sys

args = sys.argv[1:]
repo = args[args.index("--repo") + 1]
run_dir = args[args.index("--run-dir") + 1]
os.makedirs(run_dir)


def git(*a):
    return subprocess.run(["git", "-C", repo, *a], capture_output=True, text=True).stdout.strip()


tree = git("write-tree")
if os.environ.get("FAKE_REVIEW_ARGV"):
    with open(os.environ["FAKE_REVIEW_ARGV"], "a") as fh:
        fh.write(json.dumps({"argv": args, "head": git("rev-parse", "HEAD"), "tree": tree,
                             "changed": git("diff", "--name-status", "HEAD").splitlines(),
                             "attempt_env": bool(os.environ.get("AGENT_RUN_DIR")),
                             "api_key": bool(os.environ.get("ANTHROPIC_API_KEY"))}) + "\n")
result = {"state": os.environ.get("FAKE_REVIEW_STATE", "CLEAN"), "items": [],
          "review_copy": {"tree": tree, "excluded": []}, "truncations": [], "redactions": []}
if "--record-baseline" in args:
    result["baseline_commit"] = git("commit-tree", tree, "-p", "HEAD", "-m", "baseline")
with open(os.path.join(run_dir, "result.json"), "w") as fh:
    json.dump(result, fh)
print(f"fake review: {result['state']}")
sys.exit(int(os.environ.get("FAKE_REVIEW_RC", "0")))
