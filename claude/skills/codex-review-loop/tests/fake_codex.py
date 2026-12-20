#!/usr/bin/env python3
"""Fake `codex` for harness tests. It receives the production argv, reads the
prompt from stdin, prints `codex exec --json` events, writes the final message
to the `-o` path, and writes a session record under $CODEX_HOME/sessions the
way Codex does. The mode comes from FAKE_CODEX_MODE:

  clean, issues            complete a turn with that verdict
  wrong_model, wrong_effort, reroute, no_turn_context, no_record
                           complete CLEAN, but the session record disagrees
  spawn_record             CLEAN, but the record holds a collaboration call
  spawn_stream             CLEAN, but the event stream shows a collab call
  unlisted_tool            CLEAN, but the record holds an unlisted tool
  subagent_meta            CLEAN, but the record is a subagent thread
  wrong_program            CLEAN, but the record shows the "standard" access
                           program whatever was requested
  approval_prompt          the record shows approval policy "on-request"
                           whatever was requested; every command is rejected
                           and the final message is an ISSUES verdict saying
                           so (sr-integrate49 on Codex 0.176.0)
  capacity                 error events, then turn.failed, exit 1
  cyber_policy             the provider's cyber filter refuses the turn: the
                           record tags it, turn.failed, exit 1
  error_exit               an error event, then exit 1 without a turn
  crash                    exit 3 without any event
  hang                     thread.started, then silence forever
  never_starts             silence forever before any event, as a launch
                           held by a Gatekeeper dialog
  posthang                 CLEAN, then never exit
  orphan                   CLEAN, exit 0, but leave a sleeping child behind
  silent_recording         print nothing for FAKE_CODEX_SILENCE seconds while
                           the session record grows, then CLEAN
  exit_after_turn          CLEAN, final message written, then exit 2
  exit_143_after_turn      the same with status 143, which looks like SIGTERM
  bad_json, clean_with_findings, issues_without_findings
                           complete a turn with a malformed final message

FAKE_CODEX_SEAL_COPY=1 additionally leaves a directory with mode 000, holding
a file, inside the copy, as a reviewer once did.
"""
import json
import os
import subprocess
import sys
import time
import uuid

MODEL, EFFORT = "gpt-6.3-astra", "high"
CYBER_REFUSAL = (
    "This content was flagged for possible cybersecurity risk. If this seems "
    "wrong, try rephrasing your request. Otherwise, confirm that the "
    "access_programs.cyber parameter is set to the appropriate tier, and note "
    "that some cybersecurity requests are still limited, even when Daybreak "
    "is on.")


def emit(obj):
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()


def arg_after(flag):
    argv = sys.argv[1:]
    return argv[argv.index(flag) + 1] if flag in argv else None


def main():
    mode = os.environ.get("FAKE_CODEX_MODE", "clean")
    home = os.environ["CODEX_HOME"]
    if os.path.realpath(home) == os.path.realpath(os.path.expanduser("~/.codex")):
        sys.stderr.write("fake codex refuses to write into the real CODEX_HOME\n")
        sys.exit(9)
    prompt = sys.stdin.read()
    with open(os.path.join(home, "last-stdin.txt"), "w") as fh:
        fh.write(prompt)
    with open(os.path.join(home, "last-argv.json"), "w") as fh:
        json.dump(sys.argv[1:], fh)
    with open(os.path.join(home, "last-env.json"), "w") as fh:
        json.dump(dict(os.environ), fh)
    copy = arg_after("-C")
    if copy and os.path.isdir(copy):
        # What the reviewer found in its copy, then a write of its own that
        # must never reach the source worktree.
        listing = sorted(os.path.relpath(os.path.join(d, f), copy)
                         for d, dirs, files in os.walk(copy)
                         if ".git" not in os.path.relpath(d, copy).split(os.sep)
                         for f in files)
        contents = {}
        for rel in listing:
            with open(os.path.join(copy, rel), errors="replace") as fh:
                contents[rel] = fh.read()
        with open(os.path.join(home, "last-copy.json"), "w") as fh:
            json.dump({"path": copy, "files": contents}, fh)
        with open(os.path.join(copy, "a.py"), "w") as fh:
            fh.write("REVIEWER_WROTE = 1\n")
        with open(os.path.join(copy, "reviewer-scratch.txt"), "w") as fh:
            fh.write("scratch\n")
        if os.environ.get("FAKE_CODEX_SEAL_COPY") == "1":
            sealed = os.path.join(copy, "sealed")
            os.mkdir(sealed)
            with open(os.path.join(sealed, "f"), "w") as fh:
                fh.write("x\n")
            os.chmod(sealed, 0)
    out_path = arg_after("-o")
    # Report the effort the harness asked for, as Codex does; wrong_effort
    # reports another one.
    effort = EFFORT
    for i, arg in enumerate(sys.argv[:-1]):
        if arg == "-c" and sys.argv[i + 1].startswith("model_reasoning_effort="):
            effort = json.loads(sys.argv[i + 1].split("=", 1)[1])

    # Like Codex, the record names the model asked for with `-m` and the access
    # program asked for; without the flag `-c daybreak=true` records
    # "daybreak_blue" (Codex 0.177.4), anything else the server default
    # "standard".
    model = arg_after("-m") or MODEL
    daybreak = any(a == "-c" and b == "daybreak=true"
                   for a, b in zip(sys.argv, sys.argv[1:]))
    program = (arg_after("--cyber-access-program")
               or ("daybreak_blue" if daybreak else "standard"))
    # Like Codex 0.176.0: only an `approval_policy` override reaches `exec`;
    # a global `-a never` before `exec` does not. Without one the session runs
    # `on-request`, or `untrusted` for a project declared untrusted.
    approval = None
    for i, arg in enumerate(sys.argv[:-1]):
        if arg == "-c" and sys.argv[i + 1].startswith("approval_policy="):
            approval = json.loads(sys.argv[i + 1].split("=", 1)[1])
    if approval is None:
        approval = ("untrusted" if any('trust_level="untrusted"' in a
                                       for a in sys.argv) else "on-request")
    if mode == "approval_prompt":
        approval = "on-request"
    if approval != "never":
        print("WARNING: This thread is configured to ask a human for approval. "
              "`codex exec` runs non-interactively and immediately rejects "
              "approval requests it receives.", file=sys.stderr)

    if mode == "crash":
        sys.exit(3)
    if mode == "never_starts":
        time.sleep(3600)
    thread_id = str(uuid.uuid4())
    emit({"type": "thread.started", "thread_id": thread_id})
    emit({"type": "turn.started"})
    if mode == "hang":
        time.sleep(3600)
    if mode == "capacity":
        emit({"type": "error", "message": "Reconnecting... 1/2"})
        emit({"type": "turn.failed",
              "error": {"message": "Selected model is at capacity. Please try a different model."}})
        sys.exit(1)
    if mode == "cyber_policy":
        day = os.path.join(home, "sessions", "2026", "10", "22")
        os.makedirs(day, exist_ok=True)
        with open(os.path.join(day, f"rollout-2026-10-22T10-00-00-{thread_id}.jsonl"),
                  "w") as fh:
            for rec in (
                    {"type": "session_meta", "payload": {"cli_version": "0.163.0",
                                                         "source": "exec"}},
                    {"type": "turn_context", "payload": {
                        "model": model, "effort": effort,
                        "cyber_access_program": program,
                        "approval_policy": approval}},
                    {"type": "event_msg", "payload": {
                        "type": "task_complete", "last_agent_message": None,
                        "error": {"message": CYBER_REFUSAL,
                                  "codex_error_info": "cyber_policy"}}}):
                fh.write(json.dumps(rec) + "\n")
        emit({"type": "turn.failed", "error": {"message": CYBER_REFUSAL}})
        sys.exit(1)
    if mode == "error_exit":
        emit({"type": "error", "message": "stream disconnected before completion"})
        sys.exit(1)

    day = os.path.join(home, "sessions", "2026", "09", "23")
    os.makedirs(day, exist_ok=True)
    record_path = os.path.join(day, f"rollout-2026-09-23T10-00-00-{thread_id}.jsonl")
    records = []
    source = "exec"
    if mode == "subagent_meta":
        source = {"subagent": {"thread_spawn": {"parent_thread_id": "x"}}}
    records.append({"type": "session_meta",
                    "payload": {"cli_version": "0.156.1", "source": source}})
    if mode != "no_turn_context":
        records.append({"type": "turn_context", "payload": {
            "model": "gpt-6.2-astra" if mode == "wrong_model" else model,
            "effort": "low" if mode == "wrong_effort" else effort,
            "cyber_access_program":
                "standard" if mode == "wrong_program" else program,
            "approval_policy": approval}})
    records.append({"type": "response_item", "payload": {
        "type": "custom_tool_call", "name": "exec",
        "input": "text('reroute is just a word in reviewed code')"}})
    if mode == "reroute":
        records.append({"type": "event_msg", "payload": {
            "type": "model_reroute", "from_model": MODEL, "to_model": "gpt-6.2-astra"}})
    if mode in ("spawn_record", "nonfinite_forbidden"):
        records.append({"type": "response_item", "payload": {
            "type": "function_call", "name": "spawn_agent",
            "namespace": "collaboration", "arguments": "{}"}})
    if mode == "unlisted_tool":
        records.append({"type": "response_item", "payload": {
            "type": "function_call", "name": "web_search", "arguments": "{}"}})

    if mode == "malformed_tool":
        records.append({"type": "response_item", "payload": {
            "type": "function_call", "name": [], "namespace": {}}})

    def write_record():
        with open(record_path, "w") as fh:
            for rec in records:
                fh.write(json.dumps(rec) + "\n")

    if mode != "no_record":
        write_record()
        if mode == "invalid_utf8":
            with open(record_path, "ab") as fh:
                fh.write(b"\xff\n")
    if mode == "silent_recording":
        silence = float(os.environ.get("FAKE_CODEX_SILENCE", "3"))
        end = time.time() + silence
        while time.time() < end:
            time.sleep(0.2)
            records.append({"type": "response_item", "payload": {"type": "reasoning"}})
            write_record()
    if mode == "spawn_stream":
        emit({"type": "item.completed", "item": {
            "id": "item_9", "type": "collab_tool_call", "tool": "spawn_agent"}})

    final = {"verdict": "CLEAN", "findings": []}
    if mode == "issues":
        final = {"verdict": "ISSUES", "findings": [
            {"severity": "Warning", "path": "a.py", "message": "tidy this"}]}
    if approval != "never":
        final = {"verdict": "ISSUES", "findings": [
            {"severity": "Warning", "path": "review-bundle.md", "message":
             "The command runner returned \u201capproval request failed\u201d "
             "for every attempt to read the bundle."}]}
    text = json.dumps(final)
    if mode in ("nonfinite_verdict", "nonfinite_forbidden"):
        text = '{"verdict":"X","findings":NaN}'
    elif mode == "bad_json":
        text = "Looks fine to me.\nREVIEW: CLEAN"
    elif mode == "clean_with_findings":
        text = json.dumps({"verdict": "CLEAN", "findings": [
            {"severity": "Critical", "path": "a.py", "message": "broken"}]})
    elif mode == "issues_without_findings":
        text = json.dumps({"verdict": "ISSUES", "findings": []})
    emit({"type": "item.completed", "item": {"id": "item_1", "type": "agent_message", "text": text}})
    if out_path:
        with open(out_path, "w") as fh:
            fh.write(text)
    emit({"type": "turn.completed", "usage": {"input_tokens": 1, "output_tokens": 1}})
    if mode == "posthang":
        time.sleep(3600)
    if mode == "exit_after_turn":
        sys.exit(2)
    if mode == "exit_143_after_turn":
        sys.exit(143)
    if mode == "orphan":
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(3600)"])
        with open(os.path.join(home, "orphan.pid"), "w") as fh:
            fh.write(str(child.pid))
    sys.exit(0)


if __name__ == "__main__":
    main()
