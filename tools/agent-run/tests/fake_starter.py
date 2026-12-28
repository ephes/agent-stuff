#!/usr/bin/env python3
"""Fake `agent-run-vibe` for the runner tests: the same verbs and stdin/stdout contract as the
root-owned starter (ops-deploy agent_run_vibe), without root or another account.

State in $FAKE_STARTER_DIR/<attempt>/ (job.json, record.json, report.out); every call is appended
to $FAKE_STARTER_DIR/calls. `start` runs the brief's "FAKE: " lines with sh in a process group of
its own, prints one JSON event per line and writes the final message; FAKE_STARTER_REFUSE=<code>
refuses the job before anything runs (no record, as the real starter); FAKE_STARTER_FAIL=<verb>
makes that verb fail (exit 70), FAKE_STARTER_RUNNING=1 makes status report a running worker, FAKE_STARTER_BUNDLE=<JSON file> is the
`bundle` part of the collect answer."""
import json
import os
import signal
import subprocess
import sys
import time

base = os.environ["FAKE_STARTER_DIR"]
verb = sys.argv[1]
os.makedirs(base, exist_ok=True)
with open(os.path.join(base, "calls"), "a") as fh:
    fh.write(verb + "\n")


def record_path(aid):
    return os.path.join(base, aid, "record.json")


def read_record(aid):
    with open(record_path(aid)) as fh:
        return json.load(fh)


def write_record(aid, rec):
    with open(record_path(aid) + ".tmp", "w") as fh:
        json.dump(rec, fh)
    os.replace(record_path(aid) + ".tmp", record_path(aid))


def group_alive(pgid):
    try:
        os.killpg(pgid, 0)
        return True
    except (ProcessLookupError, PermissionError):
        return False


if verb == "start":
    line = sys.stdin.buffer.readline()
    job, code = json.loads(line), sys.stdin.buffer.read()
    if len(code) != job.get("source", 0):
        sys.exit(65)
    if os.environ.get("FAKE_STARTER_REFUSE"):
        print("agent-run-vibe: refused: fake refusal", file=sys.stderr)
        sys.exit(int(os.environ["FAKE_STARTER_REFUSE"]))
    aid = job["attempt"]
    os.makedirs(os.path.join(base, aid))
    with open(os.path.join(base, aid, "job.json"), "w") as fh:
        json.dump(job, fh)
    if code:
        with open(os.path.join(base, aid, "source"), "wb") as fh:
            fh.write(code)
    stop = {"sig": None}
    signal.signal(signal.SIGTERM, lambda s, f: stop.update(sig=s))
    script = "\n".join(line[6:] for line in job["brief"].splitlines() if line.startswith("FAKE: ")) or "true"
    child = subprocess.Popen(["/bin/sh", "-c", script], start_new_session=True)
    write_record(aid, {"state": "running", "pgid": child.pid, "worker_started": True})
    print(json.dumps({"type": "thread.started"}), flush=True)
    while child.poll() is None:
        if stop["sig"]:
            os.killpg(child.pid, signal.SIGTERM)
        time.sleep(0.05)
    rc = child.returncode
    exit_code = rc if rc >= 0 else 128 - rc
    with open(os.path.join(base, aid, "report.out"), "w") as fh:
        fh.write(f"final message as vibe (rc {rc})\n" + os.environ.get("FAKE_REPORT_APPEND", ""))
    write_record(aid, {"state": "exited", "pgid": child.pid, "worker_started": True, "exit": exit_code})
    print(json.dumps({"type": "turn.completed"}), flush=True)
    sys.exit(exit_code)

aid = sys.stdin.read().strip()
if os.environ.get("FAKE_STARTER_FAIL") == verb:
    print("agent-run-vibe: error: fake failure", file=sys.stderr)
    sys.exit(70)
if verb == "status" and os.environ.get("FAKE_STARTER_RUNNING"):
    print(json.dumps({"attempt": aid, "state": "running", "worker_started": True}))
    sys.exit(0)
if verb == "status":
    try:
        rec = read_record(aid)
    except FileNotFoundError:
        print(json.dumps({"attempt": aid, "state": "unknown"}))
        sys.exit(0)
    rec.update(attempt=aid, processes=1 if group_alive(rec["pgid"]) else 0, cpu_seconds=7)
    print(json.dumps(rec))
elif verb == "stop":
    rec = read_record(aid)
    if group_alive(rec["pgid"]):
        os.killpg(rec["pgid"], signal.SIGKILL)
elif verb == "collect":
    rec = read_record(aid)
    if rec["state"] == "running":
        print("agent-run-vibe: refused: still running", file=sys.stderr)
        sys.exit(75)
    try:
        with open(os.path.join(base, aid, "report.out")) as fh:
            files = {"report.out": {"text": fh.read(), "truncated": False}}
    except FileNotFoundError:
        files = {"report.out": {"skipped": "missing"}}
    answer = {"files": files}
    if os.environ.get("FAKE_STARTER_BUNDLE"):  # the commits of a claude-code job, as the real starter sends them
        with open(os.environ["FAKE_STARTER_BUNDLE"]) as fh:
            answer["bundle"] = json.load(fh)
    print(json.dumps(answer))
elif verb == "cleanup":
    rec = read_record(aid)
    os.rename(os.path.join(base, aid), os.path.join(base, aid + ".cleaned"))
else:
    sys.exit(64)
