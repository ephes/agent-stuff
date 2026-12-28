#!/usr/bin/env python3
"""Fake `claude` / `codex` for the runner tests.

claude auth status -> logged in, --version -> a version. Otherwise the brief arrives on stdin; every line starting with
"FAKE: " is run with sh (env passed through), then a final message is printed (claude) or written
to the -o file (codex), with FAKE_REPORT_APPEND appended. FAKE_ARGV_FILE records the argv; FAKE_STARTED records start time."""
import os
import subprocess
import sys
import time

args = sys.argv[1:]
if args[:2] == ["auth", "status"]:
    print('{"loggedIn": %s}' % os.environ.get("FAKE_LOGGED_IN", "true"))
    sys.exit(0)
if args == ["--version"]:
    print("0.0.0 (fake)")
    sys.exit(0)
if os.environ.get("FAKE_ARGV_FILE"):
    with open(os.environ["FAKE_ARGV_FILE"], "w") as fh:
        fh.write("\n".join(args))
if os.environ.get("FAKE_STARTED"):
    with open(os.environ["FAKE_STARTED"], "w") as fh:
        fh.write(str(time.time()))
brief = sys.stdin.read()
rc = 0
for line in brief.splitlines():
    if line.startswith("FAKE: "):
        rc = subprocess.run(line[6:], shell=True).returncode or rc
report = f"final message (rc {rc})\n" + os.environ.get("FAKE_REPORT_APPEND", "")
if "-o" in args:
    with open(args[args.index("-o") + 1], "w") as fh:
        fh.write(report)
else:
    sys.stdout.write(report)
sys.exit(rc)
