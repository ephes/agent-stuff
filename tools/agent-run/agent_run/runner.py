"""``agent-run <name>``: one attempt of a run, from the local lock to the delivered result."""
from __future__ import annotations

import fcntl
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import uuid
from pathlib import Path

from . import api, claudecheck, handoff, launch, problems, proc, relay, rules, store, vibe

HEARTBEAT_S = float(os.environ.get("AGENT_RUN_HEARTBEAT", "60"))
START_DEADLINE_S = float(os.environ.get("AGENT_RUN_START_DEADLINE", "120"))
START_LATE_S = float(os.environ.get("AGENT_RUN_START_LATE", "150"))
GROUP_GRACE_S = float(os.environ.get("AGENT_RUN_GROUP_GRACE", "300"))
# a shutdown signals worker and runner at the same time, in any order: how far they may be apart
SIGNAL_LAG_S = float(os.environ.get("AGENT_RUN_SIGNAL_LAG", "2"))
RETRY_DELAY_S = float(os.environ.get("AGENT_RUN_RETRY_DELAY", "5"))
DELIVER_DEADLINE_S = float(os.environ.get("AGENT_RUN_DELIVER_DEADLINE", "60"))
# a handoff whose upload/proof cannot run (network, restored app) stays pending this long
PROOF_GIVE_UP_S = float(os.environ.get("AGENT_RUN_PROOF_GIVE_UP", str(6 * 3600)))

EX_BUSY = 75       # lock held, or the work app refused/deferred the start: nothing ran
EX_NOAPP = 69      # work app unreachable before the start: nothing ran
EX_CONFIG = 78     # local precheck failed: nothing ran


def log(msg):
    print(f"{store.iso()} agent-run: {msg}", file=sys.stderr, flush=True)


def lock(name):
    """flock on <state>/<name>/.lock; None when another runner holds it. ``gc`` may remove the
    run directory (lock file included) while holding the lock: a lock taken on a file that is no
    longer at its path is dropped and taken again on the new file."""
    for _ in range(5):
        path = store.run_dir(name) / ".lock"
        try:
            fh = open(path, "a")
        except FileNotFoundError:  # gc removed the directory after run_dir created it
            continue
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            fh.close()
            return None
        try:
            same = os.stat(path).st_ino == os.fstat(fh.fileno()).st_ino
        except FileNotFoundError:
            same = False
        if same:
            return fh
        fh.close()
    return None


def cpu_seconds(pgid):
    """Summed CPU time of the group (progress signal; also for workers that print only at the end)."""
    try:
        out = subprocess.run(["ps", "-A", "-o", "pgid=,time="], capture_output=True, text=True,
                             timeout=20, env=dict(os.environ, LC_ALL="C")).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    total = 0.0
    for line in out.splitlines():
        parts = line.split()
        if len(parts) != 2 or parts[0] != str(pgid):
            continue
        days, _, clock = parts[1].rpartition("-")
        secs = 0.0
        for piece in clock.split(":"):
            secs = secs * 60 + float(piece)
        total += secs + (int(days) * 86400 if days else 0)
    return int(total)


def progress(pgid, adir, vibe_attempt=None):
    """``vibe_attempt``: the worker runs as the agent account; its CPU time comes from the starter
    (the runner cannot see its processes' group)."""
    sizes = []
    for f in ("worker.log", "report.out"):
        try:
            sizes.append(os.path.getsize(adir / f))
        except OSError:
            sizes.append(0)
    cpu = vibe.progress(vibe_attempt) if vibe_attempt else cpu_seconds(pgid)
    return f"cpu={cpu} log={sizes[0]} out={sizes[1]}"


def make_result(state, exit_code, report, model_ran, **extra):
    report = report or ""
    return dict(state=state, exit_code=exit_code, report=report, model_ran=model_ran,
                written_at=store.iso(), **extra)


def write_result(adir, result):
    store.write_json(Path(adir) / "result.json", result)
    return result


RESTORE_INTENT = "restore-intent"  # marker of `resync`: the clerk's accepted intent goes before the finish
REBOOTED = "rebooted.json"  # marker for `agent-run after-boot`: a reboot or a signal ended the attempt


class Signals:
    """SIGTERM/SIGHUP to the runner: a shutdown or a logout ends every process this way, a cancel in
    the work app never does. The handler itself writes the marker, because the kill may follow
    before anything else gets done; ``after-boot`` decides after the next login (ticks.py)."""

    def __init__(self, adir):
        self.adir, self.got, self.at, self.child, self.too_late = Path(adir), None, None, None, False
        for sig in (signal.SIGTERM, signal.SIGHUP):
            if signal.getsignal(sig) != signal.SIG_IGN:  # nohup: the run outlives its terminal
                signal.signal(sig, self._on)

    def wait(self, child):
        """The worker runs: from now on a signal stops its group instead of ending the runner."""
        self.child = child
        signal.signal(signal.SIGINT, self._on)

    def _on(self, signum, _frame):
        if self.got is None:
            self.got, self.at = signal.Signals(signum).name, time.monotonic()
            self.too_late = self.child is not None and self.child.poll() is not None
            if signum != signal.SIGINT:  # Ctrl-C is a person's cancel
                try:
                    store.write_json(self.adir / REBOOTED, {"signal": self.got, "signal_at": store.iso()})
                except OSError:
                    pass  # nothing more to do in a handler; the attempt still ends as failed
        if self.child is None:  # no worker runs yet: end at once, as without a handler
            signal.signal(signum, signal.SIG_DFL)
            os.kill(os.getpid(), signum)


# delivery ------------------------------------------------------------------------------------
MAX_REPORT, MAX_NOTE = 200_000, 4000  # characters the work app takes (work-ledger runs/models.py)


def fit(text, limit):
    """``text`` as the work app takes it: without NUL, half a surrogate pair (a character cut in
    two) replaced, a longer one without its middle (the end holds the runner's own notes).
    result.json keeps the whole text."""
    text = re.sub("[\ud800-\udfff]", "\ufffd", (text or "").replace("\0", ""))
    if len(text) <= limit:
        return text
    # No line break in the note: a cut within a line never starts one that looks like a runner heading.
    note = f" [… middle of {len(text)} characters left out by the runner …] "
    head = (limit - len(note)) // 2
    return text[:head] + note + text[head + len(note) - limit:]


def shortened(res):
    """Did ``finish`` leave something out, so that only result.json holds the whole text?"""
    return (len(res.get("report") or "") > MAX_REPORT
            or any(len(text or "") > MAX_NOTE for text in (
                (res.get("handoff") or {}).get("reason"), (res.get("integration") or {}).get("deploy_result"))))


def finish_payload(att, res):
    """The finish body by kind (docs/runs-api.md). Built only from result.json, so a retry sends
    the identical body (the server's result_digest is over the canonical body)."""
    body = {"state": res["state"], "report": fit(res.get("report"), MAX_REPORT),
            "model_ran": bool(res.get("model_ran"))}
    if res.get("exit_code") is not None:
        body["exit_code"] = res["exit_code"]
    kind = (att.get("run") or {}).get("kind")
    ho = res.get("handoff")
    if kind == "implement" and res["state"] == "finished" and ho:
        if ho.get("state") == "bundle" and ho.get("proof") == "ok":
            body["handoff"] = {"kind": "bundle", "fetched_head": ho["head"]}
        elif ho.get("state") == "none":
            body["handoff"] = {"kind": "none", "worktree_clean": True}
        else:
            body["handoff"] = {"kind": "blocked", "reason": fit(ho.get("reason"), MAX_NOTE) or "unusable bundle"}
    integ = res.get("integration") or {}
    if kind == "clerk" and res["state"] == "finished" and integ.get("outcome") == "merged":
        body["merge_sha"] = integ["sha"]
        body["deploy_result"] = fit(integ.get("deploy_result"), MAX_NOTE) or "none"
    return body


def delivery_lock(adir, *, wait=False):
    """Lock this attempt against delivery, resync and GC. The caller closes the handle."""
    try:
        fh = open(adir / ".deliver.lock", "a")
    except FileNotFoundError:
        return None  # GC already removed the attempt
    try:
        fcntl.flock(fh, fcntl.LOCK_EX if wait else fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        fh.close()
        return None
    except OSError:
        fh.close()
        raise
    return fh


def deliver_attempt(client, adir, deadline=None):
    """Upload a pending bundle, prove it from the work app in a fresh clone, then ``finish``.
    Idempotent and resumable (progress in result.json), one deliverer per attempt at a time
    (flock on <attempt>/.deliver.lock). Returns True when settled, False when it must be tried
    again later (another deliverer busy, proof could not run).
    Raises api.Unreachable while the app is away (the spool stays)."""
    adir = Path(adir)
    held = delivery_lock(adir)
    if held is None:
        return False
    with held:
        if (adir / "delivered.json").exists():
            return True
        att = store.read_json(adir / "attempt.json", {})
        res = store.read_json(adir / "result.json")
        return res is not None and deliver_locked(client, adir, att, res, deadline)


def _restore_clerk_intent(client, adir, att, integration):
    """Only this attempt's original proposal and subsequent acknowledgement authorize replay."""
    aid = adir.name
    sha = integration.get("sha")
    target = integration.get("deploy_target")
    if att.get("attempt_id") != aid or (att.get("attempt") or {}).get("attempt_id") != aid:
        raise ValueError("attempt identity differs from the start record")
    if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise ValueError("invalid result SHA")
    if not isinstance(target, str):
        raise ValueError("no deploy target in the result")
    journal = store.read_journal(store.clerk_journal(adir))
    if not all(isinstance(entry, dict) for entry in journal):
        raise ValueError("invalid journal entry")
    if any(e.get("type") == "intent_accepted" and (e.get("sha"), e.get("deploy_target", target)) != (sha, target)
           for e in journal):  # the server keeps one intent per attempt
        raise ValueError("the journal acknowledges another SHA or deploy target")
    accepted = accepted_intents(journal)
    if any(i.get("prior") for i in accepted):
        raise ValueError("the intent refers to an earlier attempt")
    if not accepted or any(i.get("deploy_target") != target for i in accepted):
        raise ValueError("no acknowledged intent for the result SHA and deploy target")
    client.intent(aid, sha, target)


def restore_open_intent(client, adir):
    """After a restore of the work app: record the intent a clerk had accepted again, unless its merge is
    confirmed (``_restore_clerk_intent``). The app then keeps the repository locked until the coordinator
    has settled it. Nothing is pushed or deployed. ``RESTORE_INTENT`` in the attempt directory holds the
    delivery back until this worked. Raises ValueError when the journal does not name one intent."""
    journal = store.read_journal(store.clerk_journal(adir))
    if not all(isinstance(entry, dict) for entry in journal):
        raise ValueError("invalid journal entry")
    if any(entry.get("type") == "intent_accepted" for entry in journal):
        accepted = accepted_intents(journal)
        # One of an earlier attempt comes back with that attempt.
        found = {(str(i.get("sha")), str(i.get("deploy_target"))) for i in accepted if not i.get("prior")}
        if len(found) > 1 or not accepted:
            raise ValueError("the journal does not name one acknowledged intent")
        for sha, target in found:
            client.intent(adir.name, sha, target)
    (adir / RESTORE_INTENT).unlink(missing_ok=True)


def _not_now(name, aid, step, exc):
    log(f"{name}/{aid}: {step}: {exc}; delivery stays pending")
    return False


def deliver_locked(client, adir, att, res, deadline=None):
    """Send the snapshot read under the delivery lock. Caller checks the receipt first."""
    deadline = DELIVER_DEADLINE_S if deadline is None else deadline
    aid, name = att["attempt_id"], att["name"]
    if res.get("restore_intent"):
        try:
            _restore_clerk_intent(client, adir, att, res["integration"])
        except (ValueError, OSError, api.ApiError) as exc:
            log(f"{name}/{aid}: restored integration unclear: {exc}; delivery stays pending")
            return False
    if (adir / RESTORE_INTENT).exists():
        try:
            restore_open_intent(client, adir)
        except (ValueError, OSError, api.ApiError) as exc:
            log(f"{name}/{aid}: open integration not restored: {exc}; delivery stays pending")
            return False
    ho = res.get("handoff")
    if ho and ho.get("state") == "bundle" and not ho.get("uploaded"):
        try:
            api.retry(lambda: client.upload_bundle(aid, ho["bundle"], ho["head"], ho["base"],
                                                   ho["sha256"]), deadline, RETRY_DELAY_S)
            ho["uploaded"] = True
        except api.ApiError as exc:
            if exc.temporary:
                return _not_now(name, aid, "bundle upload", exc)
            if exc.status != 404:
                ho.update(state="blocked", reason=f"bundle upload refused: {exc}")
            elif not _handoff_pending(adir, res, f"bundle upload: {exc}"):
                return False  # the (restored) app does not know the attempt yet: resync
        except (OSError, ValueError) as exc:
            ho.update(state="blocked", reason=f"bundle upload failed: {exc}")
        write_result(adir, res)
    if ho and ho.get("state") == "bundle" and not ho.get("proof"):
        proof_file = adir / "proof.bundle"
        try:
            got, _meta = api.retry(lambda: client.download_bundle(name, aid, proof_file),
                                   deadline, RETRY_DELAY_S)
            ok = got == ho["sha256"] and handoff.fetch_proof(
                proof_file, att["run"]["repo"], ho["head"], ho["branch"])
            ho["proof"] = "ok" if ok else "failed"
            if not ok:
                ho.update(state="blocked", reason="fetch proof failed: the bundle from the work"
                          " app does not give the reported head in a fresh clone")
        except (api.DownloadInterrupted, handoff.ProofUnavailable) as exc:
            if not _handoff_pending(adir, res, f"fetch proof not possible now ({exc})"):
                return False
        except api.ApiError as exc:
            if exc.temporary:
                return _not_now(name, aid, "bundle download", exc)
            if exc.status != 404:
                ho.update(proof="failed", state="blocked", reason=f"bundle download refused: {exc}")
            else:  # a restored app without the bundle: upload again next time
                ho["uploaded"] = False
                if not _handoff_pending(adir, res, f"bundle download: {exc}"):
                    return False
        except (handoff.HandoffError, OSError, ValueError, subprocess.SubprocessError) as exc:
            ho.update(proof="failed", state="blocked", reason=f"fetch proof failed: {exc}")
        finally:
            proof_file.unlink(missing_ok=True)
        write_result(adir, res)

    def finish():
        if res.get("interrupted") and res["state"] != "cancelled" and _cancel_requested(client, name, aid):
            # Asked for before the shutdown, not seen by a heartbeat; `finish` clears the request.
            res["state"] = "cancelled"
            res["report"] += "\n\nRunner: a cancel was requested in the work app: cancelled, no restart.\n"
            write_result(adir, res)
        return client.finish(aid, finish_payload(att, res))

    try:
        resp = api.retry(finish, deadline, RETRY_DELAY_S)
        store.write_json(adir / "delivered.json", {"at": store.iso(), "state": res["state"],
                                                   "response_state": resp.get("state")})
    except api.ApiError as exc:
        if res.get("restore_intent"):
            # A confirmed merge the restored app refuses: only the coordinator can settle it.
            log(f"{name}/{aid}: restored integration: finish refused: {exc}; delivery stays pending")
            return False
        if exc.temporary:
            return _not_now(name, aid, "finish", exc)
        # 409: another result is stored for this attempt; 404: the server never created the
        # attempt (start answer lost before it was stored); 400: refused body. Final for this
        # spool; the result stays on disk (gc keeps a refused one) and the reason is logged.
        store.write_json(adir / "delivered.json", {"at": store.iso(), "state": res["state"],
                                                   "refused": str(exc), "status": exc.status})
        log(f"{name}/{aid}: finish refused: {exc}")
    return True


def _cancel_requested(client, name, aid):
    try:
        run = client.get_run(name)
    except api.ApiError as exc:
        if exc.temporary:
            raise  # a finish that gets through now would lose the cancel
        return False  # the finish meets the same refusal and records it
    return bool(run.get("cancel_requested")) and (run.get("current_attempt") or {}).get("attempt_id") == aid


def _handoff_pending(adir, res, why):
    """A handoff step that could not run now (network, a restored app): the spool stays pending
    for ``deliver``, at most PROOF_GIVE_UP_S after the first such failure; then the handoff is
    settled as blocked, so the attempt ends and the coordinator sees it."""
    ho = res["handoff"]
    ho.setdefault("pending_since", store.iso())
    ho["pending_tries"] = ho.get("pending_tries", 0) + 1
    ho["pending_reason"] = why
    if store.age_s(ho["pending_since"]) > PROOF_GIVE_UP_S:
        ho.update(state="blocked", reason=f"handoff not proven within {PROOF_GIVE_UP_S:.0f} s"
                  f" ({ho['pending_tries']} tries); last: {why}")
        write_result(adir, res)
        return True  # settled: the caller goes on to the finish
    write_result(adir, res)
    log(f"{adir.parent.name}/{adir.name}: {why}; delivery stays pending")
    return False


def _try_deliver(client, adir):
    try:
        return deliver_attempt(client, adir)
    except api.Unreachable as exc:
        log(f"work app unreachable ({exc}); result stays in {adir} for `agent-run deliver`")
        return False


def _undelivered(client, adir):
    """Deliver now; '' when the work app took the result, else what is open, for the log."""
    if not _try_deliver(client, adir):
        return ", delivery pending"
    refused = "refused" in (store.read_json(adir / "delivered.json") or {})
    return ", result refused by the work app" if refused else ""


def _abort_before_model(client, adir, code, reason):
    """End an attempt that never started a model: finish(failed, model_ran=false) releases
    the reservation."""
    vibe.drop_source(adir)
    write_result(adir, make_result("failed", code, reason, False))
    _try_deliver(client, adir)
    log(reason)
    return code


# the attempt ---------------------------------------------------------------------------------
def _prior_intents(name, current_aid, open_intents):
    """Unresolved intents of earlier attempts: the work app's ``open_intents`` plus the local
    journals of earlier attempts on this host (they also know the branch)."""
    if not isinstance(open_intents, list):
        raise ValueError("open_intents is not a list")
    prior = []
    for attempt in open_intents:
        aid = attempt.get("attempt_id") if isinstance(attempt, dict) else None
        if not isinstance(aid, str) or not store.ATTEMPT_RE.fullmatch(aid) or aid == current_aid:
            raise ValueError("invalid prior attempt id")
        intent = attempt.get("intent")
        sha = intent.get("sha") if isinstance(intent, dict) else None
        if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{40}", sha):
            raise ValueError(f"invalid intent SHA for attempt {aid}")
        target = intent.get("deploy_target")
        if not isinstance(target, str):
            raise ValueError(f"missing or invalid deploy target for attempt {aid}")
        item = {"sha": sha, "deploy_target": target}
        journal = store.clerk_journal(store.state_dir() / name / aid)
        # A retry can correct the branch. Prefer the latest acknowledged proposal;
        # the server record also survives a crash before the local acknowledgement.
        proposed = acknowledged = None
        for rec in store.read_journal(journal):
            if not isinstance(rec, dict) or rec.get("sha") != sha:
                continue
            if rec.get("type") == "intent":
                proposed = rec.get("branch") if rec.get("deploy_target") == (target or "none") else None
            elif rec.get("type") == "intent_accepted" and proposed:
                acknowledged = proposed
        if acknowledged or proposed:
            item["branch"] = acknowledged or proposed
        prior.append(item)
    return prior


def accepted_intents(journal):
    """Intents the work app accepted: proposals an ``intent_accepted`` line follows. The line names the
    deploy target; one of an older runner does not and counts only if one target was proposed until then."""
    proposed, accepted = [], []
    for rec in journal:
        if rec.get("type") == "intent":
            proposed.append(rec)
        elif rec.get("type") == "intent_accepted":
            same = [p for p in proposed if p.get("sha") == rec.get("sha")]
            if "deploy_target" in rec:
                same = [p for p in same if p.get("deploy_target") == rec["deploy_target"]]
            if all(p.get("deploy_target") == same[0].get("deploy_target") for p in same):
                accepted += [p for p in same if p not in accepted]
    return accepted


def _clerk_setup(client, run, aid, adir, open_intents):
    """Fetch the parent's bundle with this clerk attempt (hash checked) and look at earlier
    intents. Returns (clerk context for the brief, early result or None)."""
    bundle = adir / "handoff.bundle"
    try:
        got, meta = api.retry(lambda: client.download_bundle(run["parent"], aid, bundle),
                              START_DEADLINE_S, RETRY_DELAY_S)
    except (api.ApiError, api.Unreachable, OSError, ValueError) as exc:
        return None, make_result("failed", 4, f"could not fetch the handoff bundle: {exc}", False)
    if got != meta.get("sha256"):
        return None, make_result("failed", 4, "handoff bundle hash differs from the stored one",
                                 False)
    try:
        prior = _prior_intents(run["name"], aid, open_intents)
    except (ValueError, OSError) as exc:
        return None, make_result("failed", 4, f"earlier integration unclear: {exc}", False,
                                 integration={"outcome": "deploy_unclear"})
    for p in prior:
        try:
            p["pushed"] = handoff.integration_on_remote(run["repo"], p["sha"], p.get("branch"))
        except (handoff.HandoffError, OSError, subprocess.SubprocessError) as exc:
            return None, make_result("failed", 4, f"cannot check the earlier intent: {exc}", False)
    done = [p for p in prior if p["pushed"] and not p.get("deploy_target")]
    if done and len(done) == len(prior):
        # pushed and nothing to deploy: only the completion is left (plan § 3.7 clerk restart)
        p = done[0]
        journal = store.clerk_journal(adir)
        store.journal_append(journal, {"type": "intent", "sha": p["sha"], "branch": p.get("branch"),
                                       "deploy_target": "none", "prior": True})
        store.journal_append(journal, {"type": "intent_accepted", "sha": p["sha"]})
        integ = dict(sha=p["sha"], branch=p.get("branch"), pushed=True, deploy="none",
                     outcome="merged", deploy_result="none (integrated by an earlier attempt)")
        return None, make_result("finished", 0, f"integration {p['sha']} was already on the"
                                 f" remote (branch: {p.get('branch') or 'unknown'}); completion recorded", False,
                                 integration=integ)
    try:
        parent = api.retry(lambda: client.get_run(run["parent"]), START_DEADLINE_S, RETRY_DELAY_S)
    except (api.ApiError, api.Unreachable, ValueError) as exc:
        return None, make_result("failed", 4, f"could not read the implementation run: {exc}", False)
    return {"bundle": bundle, "meta": meta, "prior": prior, "foreign": parent.get("run_as") == "vibe"}, None


def _finish_vibe_implement(run, adir, state):
    """Handoff for an implementation run as the agent account: its commits came back as a bundle."""
    kept, branch = adir / vibe.BUNDLE, f"impl/{run['name']}"
    if state != "finished":
        return None, (f"\n\nRunner: run {state}; its commits are in {kept} on {branch} (not handed off, not"
                      " checked).\n" if kept.exists() else "")
    meta = store.read_json(adir / vibe.BUNDLE_META) or {}
    if meta.get("state") == "bundle":
        try:
            ho = handoff.prepare_foreign(kept, meta, run["repo"], branch, adir / "handoff.bundle",
                                         launch.integration_base(run))
        except (handoff.HandoffError, OSError, subprocess.SubprocessError) as exc:
            ho = {"state": "blocked", "reason": f"the commits in {kept} did not pass the checks: {exc}"}
    elif meta.get("state") == "none" and meta.get("clean"):
        ho = {"state": "none", "reason": f"nothing committed on {branch}"}
    elif meta.get("state") == "none":
        ho = {"state": "blocked", "reason": "uncommitted changes and no commit; they went with the workspace"}
    else:
        ho = {"state": "blocked",
              "reason": f"no commits came back: {meta.get('reason') or 'unknown'}; vibe's workspace is kept"}
    note = f"\n\nRunner: handoff {ho['state']}" + (f": {ho['reason']}" if ho.get("reason") else "")
    if ho["state"] == "bundle" and not ho["clean"]:
        note += " (the clone had uncommitted changes; only committed work is in the bundle)"
    return ho, note + "\n"


def _finish_implement(run, adir, state, failed_push_head=None):
    """Handoff for a finished implementation run; for other states a note for the report."""
    ws = launch.workspace(run)
    branch = f"impl/{run['name']}"
    try:
        clone = handoff.find_clone(ws, run.get("repo", ""))
    except (handoff.HandoffError, OSError, subprocess.SubprocessError, UnicodeError) as exc:
        reason = str(exc) if isinstance(exc, handoff.HandoffError) else "cannot inspect workspace checkouts"
        if state != "finished":
            return None, f"\n\nRunner: run {state}; inspect {ws} for {branch}: {reason}\n"
        reason = f"{reason} in {ws}"
        return {"state": "blocked", "reason": reason}, f"\n\nRunner: handoff blocked: {reason}\n"
    if state != "finished":
        if clone is not None and handoff.git("rev-parse", "-q", "--verify", f"refs/heads/{branch}",
                                             cwd=clone, check=False).returncode == 0:
            return None, (f"\n\nRunner: run {state}; its commits stay in {clone} on {branch}"
                          " (not handed off).\n")
        return None, ""
    if clone is None:
        return {"state": "none", "reason": "no clone in the workspace, nothing committed"}, ""
    try:
        base = launch.integration_base(run) if failed_push_head is not None else run.get("base_branch")
        ho = handoff.prepare_bundle(clone, branch, adir / "handoff.bundle", base,
                                    failed_push_head=failed_push_head)
    except (handoff.HandoffError, OSError, subprocess.SubprocessError) as exc:
        ho = {"state": "blocked", "clone": str(clone), "branch": branch,
              "reason": f"bundle could not be made: {exc}"}
    note = f"\n\nRunner: handoff {ho['state']}" + (f": {ho['reason']}" if ho.get("reason") else "")
    if ho.get("note"):
        note += f" ({ho['note']})"
    return ho, note + "\n"


def _finish_clerk(run, adir):
    journal = store.read_journal(store.clerk_journal(adir))
    accepted = accepted_intents(journal)
    integrated = next((r for r in reversed(journal) if r.get("type") == "integrated"
                       and r.get("sha") in {i["sha"] for i in accepted}), None)
    if integrated:  # the sha the clerk says it integrated, among the accepted intents
        intent = next(i for i in reversed(accepted) if i["sha"] == integrated["sha"])
    else:
        intent = accepted[-1] if accepted else None
    if intent is None:
        return {"outcome": "no_intent"}
    try:
        pushed = handoff.integration_on_remote(run["repo"], intent["sha"], intent.get("branch"))
    except (handoff.HandoffError, OSError, subprocess.SubprocessError) as exc:
        return dict(sha=intent["sha"], branch=intent.get("branch"), outcome="deploy_unclear",
                    pushed=None, error=f"remote check failed: {exc}")
    out = dict(sha=intent["sha"], branch=intent.get("branch"),
               deploy_target=intent.get("deploy_target"), pushed=pushed,
               deploy=(integrated or {}).get("deploy"),
               outcome=handoff.classify_integration(intent, integrated, pushed))
    if out["outcome"] == "merged":
        target = intent.get("deploy_target") or "none"
        out["deploy_result"] = "none" if target == "none" else f"{out['deploy']}: {target}"
        if integrated and integrated.get("note"):
            out["deploy_result"] += f" ({integrated['note']})"
    return out


CLERK_OUTCOME_NOTE = {
    "no_intent": "no integration intent recorded: nothing was pushed (handoff stays with this clerk;"
                 " coordinator: restart or release)",
    "not_pushed": "intent recorded but the commit is not on the remote: not pushed",
    "pushed_deploy_missing": "pushed, but the deploy result is missing (coordinator decides)",
    "deploy_unclear": "pushed, deploy state unclear (repository stays locked; coordinator decides)",
    "deploy_failed": "pushed, deploy failed (repository stays locked; coordinator decides)",
    "deploy_undeclared": "pushed, and a deploy was reported that the intent did not declare"
                         " (repository stays locked; coordinator decides)",
}


def _write_blocked(run_dir, reason, run_as):
    """The scheduler's cool-down. ``run_as`` (only a requested ``vibe``) is for ``ticks.spawn``."""
    store.write_json(run_dir / "blocked.json", {"at": store.iso(), "reason": reason}
                     | ({"run_as": run_as} if run_as == "vibe" else {}))


def _not_started(adir, reason, run_as=None):
    """No attempt exists on the server: drop the local attempt directory and leave one
    ``blocked.json`` per run (no pile of empty attempts)."""
    _write_blocked(adir.parent, reason, run_as)
    shutil.rmtree(adir, ignore_errors=True)
    log(f"{adir.parent.name}: {reason}")


def recently_blocked(name, seconds):
    rec = store.read_json(store.state_dir() / name / "blocked.json")
    t = store.parse_iso((rec or {}).get("at"))
    return bool(t) and (store.now() - t).total_seconds() < seconds


def run_attempt(name, client=None, run_as=None):
    store.check_name(name)
    held = lock(name)
    if held is None:
        log(f"{name}: another runner holds the lock on this host")
        return EX_BUSY
    host = store.host()
    try:
        client = client or api.Client()
        run = client.get_run(name)
    except api.Unreachable as exc:
        log(f"{name}: work app unreachable ({exc}): no start")
        return EX_NOAPP
    except (api.ApiError, ValueError) as exc:
        log(f"{name}: {exc}")
        return EX_CONFIG
    need = run.get("host_requirement") or "any"
    assigned = run.get("assigned_host")
    if need not in ("any", host) or (assigned and assigned != host):
        log(f"{name}: runs on {assigned or need}, this is {host}")
        return EX_CONFIG
    target = launch.needed_host(run)
    if run_as == "vibe" and run.get("run_as") != "vibe":
        # Only this start knows the account: the tick that starts an assigned run could take the owner's.
        if target and host != target:
            reason = f"the brief needs Xcode: create the run with --run-as vibe for {target}, this is {host}"
            _write_blocked(store.ensure_dir(store.run_dir(name)), reason, run_as)
            log(f"{name}: {reason}")
            return EX_CONFIG
    elif target and assigned != target:
        try:
            # Also on the right host: the work app moves an unassigned run to a less loaded one.
            api.retry(lambda: client.assign(name, target), START_DEADLINE_S, RETRY_DELAY_S)
        except (api.Unreachable, api.ApiError) as exc:
            _write_blocked(store.ensure_dir(store.run_dir(name)), f"not assigned to {target}: {exc}", run_as)
            log(f"{name}: no start: the brief needs Xcode, assigning it to {target} failed ({exc})")
            return EX_NOAPP if isinstance(exc, api.Unreachable) else EX_BUSY
        if host != target:
            log(f"{name}: the brief needs Xcode: assigned to {target}, which starts it; this is {host}")
            return EX_BUSY
    findings = rules.secret_findings()
    if findings:
        log(f"{name}: the rule files have secret-check findings, no start: "
            + "; ".join(str(f) for f in findings[:5]))
        return EX_CONFIG

    if claudecheck.may_use_claude(run) and not claudecheck.recently_down():
        try:
            # The work app then blocks (and assigns) a start only Claude can take.
            claudecheck.refresh(client, log, START_DEADLINE_S)
        except (api.Unreachable, api.ApiError) as exc:
            _write_blocked(store.ensure_dir(store.run_dir(name)), "claude does not answer on this host", run_as)
            log(f"{name}: no start: claude does not answer here and the work app could not be told ({exc})")
            return EX_NOAPP if isinstance(exc, api.Unreachable) else EX_BUSY

    aid = str(uuid.uuid4())
    adir = store.attempt_dir(name, aid)
    store.write_json(adir / "attempt.json", {
        "name": name, "attempt_id": aid, "host": host, "runner_pid": os.getpid(),
        "runner_start": proc.start_time(os.getpid()), "created_at": store.iso(),
        "phase": "starting",
        # before the start call: after-boot must not restart a `--run-as vibe` start as the owner
        "requested_run_as": run_as or ""})
    signals = Signals(adir)
    t0 = time.monotonic()
    try:
        resp = api.retry(lambda: client.start(name, aid, host, os.getpid()),
                         START_DEADLINE_S, RETRY_DELAY_S)
    except api.Unreachable as exc:
        # The server may have stored the attempt from a lost answer: `deliver` settles it later
        # (it waits 10 min, then reports it as not launched).
        store.update_json(adir / "attempt.json", phase="starting", start_error=str(exc))
        log(f"{name}: no answer to start ({exc}): nothing started")
        return EX_NOAPP
    except api.ApiError as exc:
        _not_started(adir, f"start refused: {exc}", run_as)
        return EX_BUSY
    if resp.get("status") != "started":
        _not_started(adir, f"blocked: {resp.get('reason') or resp.get('status')}", run_as)
        return EX_BUSY
    # Settled by this start: a later restart must not take its account from an old refusal.
    (adir.parent / "blocked.json").unlink(missing_ok=True)
    run = dict(resp.get("run") or run, name=name)
    attempt = resp.get("attempt") or {}
    dispatch = resp.get("dispatch") or {}
    provider = dispatch.get("provider") or launch.provider_of(dispatch.get("pool"))
    clerk_journal_in_logs = run.get("kind") == "clerk" and provider == "codex"
    started_at = store.iso()
    store.update_json(adir / "attempt.json", phase="started", run=run,
                      attempt=resp.get("attempt"), dispatch=dispatch, review=resp.get("review"),
                      started_at=started_at, clerk_journal_in_logs=clerk_journal_in_logs)
    if note := attempt.get("account_override"):
        log(f"{name}/{aid}: {note}")
    if not resp.get("launch") or time.monotonic() - t0 > START_LATE_S:
        # A late start answer never leads to a launch (the reservation may have lapsed).
        return _abort_before_model(client, adir, 4, "start answer came too late or said"
                                   f" launch=false ({resp.get('reason') or 'timeout'});"
                                   " nothing started")

    try:
        run_as = launch.run_as_of(dispatch, run_as)
        if run_as == "vibe":
            launch.check_vibe_kind(run)  # before a clerk fetches anything
    except launch.LaunchRefused as exc:
        return _abort_before_model(client, adir, exc.code, f"not started: {exc}")
    clerk = None
    if run.get("kind") == "clerk":
        if clerk_journal_in_logs:
            try:
                store.ensure_dir(adir / "logs")
            except OSError as exc:
                return _abort_before_model(client, adir, 2, f"not started: could not prepare clerk logs: {exc}")
        clerk, early = _clerk_setup(client, run, aid, adir, resp.get("open_intents"))
        if early:
            write_result(adir, early)
            open_ = _undelivered(client, adir)
            log(f"{name}/{aid}: {early['state']} without a worker{open_}")
            return early["exit_code"] or (1 if open_ else 0)
        clerk["review"] = resp.get("review")
    try:
        spec = launch.prepare(run, attempt, dispatch, adir, clerk,
                              started=started_at, run_as=run_as)
    except launch.LaunchRefused as exc:
        return _abort_before_model(client, adir, exc.code, f"not started: {exc}")
    except (OSError, ValueError) as exc:
        return _abort_before_model(client, adir, 2, f"not started: {exc}")
    log(f"{name}/{aid}: " + "; ".join(spec.notes))
    if spec.run_as != "jochen":
        store.update_json(adir / "attempt.json", run_as=spec.run_as)
    review_relay = None
    if spec.relay:
        reviewer = (clerk or {}).get("review") or {}
        claude_pool = reviewer.get("pool") if reviewer.get("provider") == "claude" else None
        review_relay = relay.Relay(adir, launch.workspace(run), claude_pool=claude_pool).start()
    try:
        return _run_worker(client, run, name, aid, adir, spec, review_relay, signals)
    finally:
        if spec.run_as == "vibe":
            vibe.drop_source(adir)
        if review_relay is not None:
            review_relay.stop()


def _run_worker(client, run, name, aid, adir, spec, review_relay, signals):
    with open(spec.brief_path, "rb") as stdin, open(spec.log_path, "ab") as logf, \
            open(spec.report_path, "wb") as outf:
        os.chmod(spec.log_path, 0o600)
        os.chmod(spec.report_path, 0o600)
        child, gate = proc.spawn_held(spec.argv, env=spec.env, cwd=spec.cwd, stdin=stdin,
                                      stdout=logf if spec.stdout_to_log else outf, stderr=logf,
                                      nice=spec.nice)
    pgid, wstart = child.pid, proc.start_time(child.pid)
    store.update_json(adir / "attempt.json", phase="spawned", worker_pid=child.pid, pgid=pgid,
                      worker_start=wstart)
    try:
        api.retry(lambda: client.running(aid, child.pid, pgid, wstart), START_DEADLINE_S,
                  RETRY_DELAY_S)
    except (api.Unreachable, api.ApiError) as exc:
        proc.abort(gate)
        child.wait()
        return _abort_before_model(client, adir, 4,
                                   f"process group not registered ({exc}); worker not started")
    proc.go(gate)
    store.update_json(adir / "attempt.json", phase="running")
    rc, stopped_by = _wait(name, aid, client, child, pgid, adir, signals, spec.run_as)

    exit_code = rc if rc >= 0 else 128 - rc
    interrupted = stopped_by == "interrupted"
    state = ("cancelled" if stopped_by == "cancelled" else
             "finished" if rc == 0 and not interrupted else "failed")
    model_ran, vibe_note = True, ""
    if spec.run_as == "vibe":
        # Only an explicit "no such attempt" from the starter means nothing ran; a final message
        # that cannot be collected fails the attempt and stays with the starter.
        outcome, detail = vibe.secure_report(adir, tries=vibe.TRIES)
        model_ran = outcome != "refused"
        if outcome == "saved":
            vibe_note = vibe.kept_commits(adir)
            if detail:
                log(f"{name}/{aid}: run as vibe: {detail}")
        elif outcome in ("unreadable", "stranded", "running"):
            log(f"{name}/{aid}: run as vibe: final message not collected: {detail}")
            vibe_note = vibe.stranded_note(aid, detail)
            if state == "finished":
                state = "failed"
    report = spec.report_path.read_text(errors="replace") if spec.report_path.exists() else ""
    failed_push_head = None
    if spec.direct_delivery:
        # A worker opts in to the fallback in its final message, never in the log tail.
        last_line = report.rstrip().rpartition("\n")[2]
        failure = re.fullmatch(r"PUSH_FAILED ([0-9a-f]{40}) [1-9][0-9]{0,2}", last_line)
        failed_push_head = failure[1] if failure else ""
    if not report.strip():
        report = "(no final message)\n--- log tail ---\n" + store.tail(spec.log_path)
    report = problems.neutralize(report)
    if review_relay is not None:
        review_relay.stop()  # a review still running when the worker ended does not count
        report = relay.neutralize(report) + relay.summary(adir)
    report += problems.section(adir) + vibe_note
    extra = {}
    if interrupted:
        extra["interrupted"] = True
        report += (f"\n\nRunner: stopped by {signals.got}, not by a cancel in the work app. If a shutdown"
                   " or logout sent it, `agent-run after-boot` restarts the run after the next login,"
                   " unless it is cancelled or acknowledged.\n")
    if run.get("kind") == "implement":
        extra["handoff"], note = (_finish_vibe_implement(run, adir, state) if spec.run_as == "vibe" else
                                  _finish_implement(run, adir, state, failed_push_head))
        report += note
    elif run.get("kind") == "clerk":
        integ = _finish_clerk(run, adir)
        extra["integration"] = integ
        if integ["outcome"] != "merged":
            report += f"\n\nRunner: {CLERK_OUTCOME_NOTE[integ['outcome']]}\n"
            if state == "finished":
                state = "failed"  # a clerk is finished only with a proven integration
    write_result(adir, make_result(state, exit_code, report, model_ran, **extra))
    store.update_json(adir / "attempt.json", phase="ended")
    open_ = _undelivered(client, adir)
    state = store.read_json(adir / "result.json")["state"]  # a cancel found before the finish
    log(f"{name}/{aid}: {state} (exit {exit_code}){open_}")
    return 0 if state == "finished" and not open_ else 1


def _stopped_by(cancelled, signals, rc, exited):
    """What ended the worker: "cancelled" (the work app or Ctrl-C), "interrupted" (SIGTERM/SIGHUP)
    or None (itself, also when a signal came later). ``exited``: when the runner noticed the exit."""
    if cancelled or signals.got == "SIGINT":
        return "cancelled"
    if signals.got and (not signals.too_late or (rc != 0 and signals.at - exited <= SIGNAL_LAG_S)):
        return "interrupted"
    return None


def _wait(name, aid, client, child, pgid, adir, signals, run_as="jochen"):
    """Wait for the worker and then for its whole process group, with heartbeats; a cancel in the
    work app or a signal to the runner stops the group. Returns (exit status, ``_stopped_by``).
    A worker that runs as the agent account is stopped through the starter first (the runner
    may not signal its processes) and reports its CPU time through it."""
    signals.wait(child)
    cancelled, stopped, rc, exited, grace_end = False, False, None, None, None
    next_beat = time.monotonic() + HEARTBEAT_S
    while True:
        if rc is None:
            rc = child.poll()
            if rc is not None:
                exited = time.monotonic()
                grace_end = exited + GROUP_GRACE_S
        if rc is not None and proc.group_empty(pgid):
            if rc != 0 and not cancelled and not signals.got and time.monotonic() - exited < SIGNAL_LAG_S:
                time.sleep(0.05)  # the signal that ended the worker may be about to reach the runner
                continue
            return rc, _stopped_by(cancelled, signals, rc, exited)
        if not stopped and (cancelled or signals.got):
            log(f"{name}/{aid}: {signals.got or 'cancel'}: stopping process group {pgid}")
            if run_as == "vibe" and not vibe.stop(aid):
                log(f"{name}/{aid}: cancel: the starter did not confirm the stop")
            proc.stop_group(pgid, reap=child.poll)
            stopped = True
        if not stopped and grace_end and time.monotonic() > grace_end:
            log(f"{name}/{aid}: worker exited, group {pgid} still busy after"
                f" {GROUP_GRACE_S:.0f}s: stopping it")
            proc.stop_group(pgid, reap=child.poll)
            stopped = True
        if time.monotonic() >= next_beat:
            try:
                beat = progress(pgid, adir, aid if run_as == "vibe" else None)
                if client.heartbeat(aid, beat).get("cancel_requested"):
                    cancelled = True
            except (api.Unreachable, api.ApiError) as exc:
                log(f"{name}/{aid}: heartbeat failed ({exc}); the worker keeps running")
            next_beat = time.monotonic() + HEARTBEAT_S
        time.sleep(min(0.5, HEARTBEAT_S))
