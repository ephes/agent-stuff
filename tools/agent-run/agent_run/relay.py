"""Review relay: a Codex worker's review gate, run by the runner outside the Codex sandbox.

Neither review harness can run inside the Codex sandbox: both confine their reviewer with an OS
sandbox of their own, and macOS refuses a sandbox inside the Codex Seatbelt sandbox
(`sandbox-exec: sandbox_apply: Operation not permitted`, also with every path writable). So the
runner reviews for the worker: the worker drops a request into ``<attempt>/logs/review-relay/``
(writable for it) with ``agent-run review``; a thread of the runner reviews the requested commits
and writes the result to ``<attempt>/relay/`` (readable, not writable for the worker, so the
verdict cannot be edited). The runner fixes the model and effort: Claude Opus 5.6 at high effort by
default (owner 2026-12-28), GPT-6.3 Astra at high effort (``--reviewer codex``) as the fallback.

The runner never runs git in the worker's clone: its configuration is the worker's to write, and
git started outside the sandbox could be made to run a program from it. The relay fetches the
clone's branches into a runner-owned snapshot repository (``git fetch`` from an untrusted
repository is safe: upload-pack runs nothing from that repository's configuration), checks out
``base`` there with ``head``'s tree as the change, and runs the harness on the snapshot. Only
committed work is reviewed; base, head and baseline are commit ids, the rest of the request has a
fixed shape, and nothing in it becomes an option of its own."""
from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

from . import launch, proc, store

REVIEWERS = {
    # name: (harness, environment variable overriding it (tests), fixed arguments)
    "claude": (launch.CLAUDE_REVIEW_LOOP,
               "AGENT_RUN_RELAY_CLAUDE_REVIEW", ["--model", launch.CLAUDE_REVIEW_MODEL, "--effort", "high"]),
    "codex": (launch.REVIEW_LOOP,
              "AGENT_RUN_RELAY_CODEX_REVIEW", ["--model", launch.REVIEW_MODEL, "--effort", "high"]),
}
DEFAULT_REVIEWER = "claude"
REQUESTS = "review-relay"   # under <attempt>/logs (the worker's writable log directory)
RESULTS = "relay"           # under <attempt> (outside the sandbox's writable paths)
MAX_REQUESTS = 40           # per attempt
MAX_REQUEST_BYTES = 4096
READY_WAIT_S = float(os.environ.get("AGENT_RUN_RELAY_READY_WAIT", "15"))
REBASED_ENV = "AGENT_RUN_GC_REBASED"   # "1": gc also takes snapshots whose commits are pushed as rebased copies
POLL_S = float(os.environ.get("AGENT_RUN_RELAY_POLL", "1"))

ID_RE = re.compile(r"^[0-9]{8}T[0-9]{6}-[0-9a-f]{8}$")
SHA_RE = re.compile(r"^[0-9a-f]{40}$")  # the snapshot is a SHA-1 repository
SLICE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")
PATH_RE = re.compile(r"^/[A-Za-z0-9._/@+-]{1,500}$")
HEADING = "## Runner review relay"


class Refused(Exception):
    pass


def requests_dir(adir):
    return Path(adir) / "logs" / REQUESTS


def results_dir(adir):
    return Path(adir) / RESULTS


def _inside(path, root):
    path, root = os.path.realpath(path), os.path.realpath(root)
    return path.startswith(root + os.sep)


def _git_env():
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_LFS_SKIP_SMUDGE="1", GIT_TERMINAL_PROMPT="0")
    return env


def snap_git(snap, *args, check=True):
    """git in the runner-owned snapshot repository (hooks and file-system monitor off)."""
    out = subprocess.run(["git", "-C", str(snap), "-c", "core.hooksPath=/dev/null",
                          "-c", "core.fsmonitor=false", *args], env=_git_env(),
                         capture_output=True, text=True, timeout=600)
    if check and out.returncode != 0:
        raise Refused(f"git {args[0]} in the snapshot failed (exit {out.returncode})")
    return out.stdout.strip()


def check_request(req, ws):
    """The checked request (dict of plain values); Refused on anything off-shape."""
    if not isinstance(req, dict):
        raise Refused("request is not a JSON object")
    known = {"reviewer", "repo", "base", "head", "baseline_ref", "slice_id", "continue_after",
             "verdicts"}
    if set(req) - known:
        raise Refused("request has unknown fields")
    reviewer = req.get("reviewer", DEFAULT_REVIEWER)
    if not isinstance(reviewer, str) or reviewer not in REVIEWERS:
        raise Refused(f"reviewer must be one of {', '.join(REVIEWERS)}")
    repo = req.get("repo")
    if not isinstance(repo, str) or not PATH_RE.match(repo):
        raise Refused("repo must be an absolute path of plain characters")
    real = os.path.realpath(repo)
    if not PATH_RE.match(real) or not _inside(real, ws):
        raise Refused("repo must be a clone inside the run's workspace")
    if os.path.islink(os.path.join(real, ".git")) or not os.path.isdir(os.path.join(real, ".git")):
        raise Refused("repo must be a clone with a .git directory")
    for key in ("base", "head"):
        if not isinstance(req.get(key), str) or not SHA_RE.match(req[key]):
            raise Refused(f"{key} must be a full SHA-1 commit id")
    ref = req.get("baseline_ref")
    if ref is not None and (not isinstance(ref, str) or not SHA_RE.match(ref)):
        raise Refused("baseline_ref must be a full SHA-1 commit id (a previous round's baseline)")
    slice_id = req.get("slice_id")
    if slice_id is not None and (not isinstance(slice_id, str) or not SLICE_RE.match(slice_id)):
        raise Refused("slice_id must match [A-Za-z0-9][A-Za-z0-9._-]{0,99}")
    reason = req.get("continue_after")
    # isprintable: no control characters, line or paragraph separators, or lone surrogates
    # (which would fail later, when the harness's argv is encoded).
    if reason is not None and (not isinstance(reason, str) or not 1 <= len(reason) <= 300
                               or not reason.isprintable() or not slice_id):
        raise Refused("continue_after must be one line of 1-300 printable characters, with"
                      " slice_id")
    verdicts = req.get("verdicts")
    if verdicts is not None and (
        reviewer != "codex" or not slice_id or not isinstance(verdicts, str)
        or not 1 <= len(verdicts) <= 300 or not verdicts.isprintable()
    ):
        raise Refused("verdicts must be one line of 1-300 printable characters, with"
                      " slice_id and reviewer codex")
    return {"reviewer": reviewer, "repo": real, "base": req["base"], "head": req["head"],
            "baseline_ref": ref, "slice_id": slice_id, "continue_after": reason,
            "verdicts": verdicts}


def prepare_snapshot(adir, req, baselines=()):
    """Fetch the clone's branches into this attempt's snapshot of it and check out ``base`` with
    ``head``'s tree as the (uncommitted) change. Returns the snapshot path."""
    snap = results_dir(adir) / "snap" / hashlib.sha256(req["repo"].encode()).hexdigest()[:16]
    if not (snap / ".git").is_dir():
        store.ensure_dir(snap)
        snap_git(snap, "init", "-q", "--object-format=sha1")
    fetch = ("-c", "protocol.file.allow=always", "fetch", "-q", "--no-tags",
             "--no-recurse-submodules", "--force")
    refs = (req["repo"], "+HEAD:refs/worker/HEAD", "+refs/heads/*:refs/worker/heads/*",
            "+refs/remotes/*:refs/worker/remotes/*")
    try:
        snap_git(snap, *fetch, *refs)
    except Refused:
        # A branch `fix` the worker replaced by `fix/part2` blocks the new ref. Only then drop the
        # refs that are gone in the clone: otherwise `unpublished` keeps counting their commits.
        snap_git(snap, *fetch, "--prune", *refs)
    if req.get("baseline_ref") and req["baseline_ref"] not in baselines:
        raise Refused("baseline_ref is not a baseline an earlier round of this attempt recorded"
                      " for this repo")
    for key in ("base", "head"):
        if snap_git(snap, "cat-file", "-t", req[key], check=False) != "commit":
            raise Refused(f"{key} is not a commit on a branch of the clone")
    snap_git(snap, "checkout", "-q", "-f", "--detach", req["base"])
    snap_git(snap, "clean", "-q", "-ffdx")
    snap_git(snap, "read-tree", "--reset", "-u", req["head"])
    return snap


def unpublished(adir):
    """Why the review snapshots of ``adir`` may hold the only copy of a commit, else None. Every
    branch tip fetched from the worker's clone and every reviewed head (a later fetch replaces the
    tips of a rebased branch) must be on a remote branch the owner's checkout
    ``<projects>/<clone name>`` knows; git never runs in the worker's clone. With REBASED_ENV=1 it is
    enough that the change of each of its unpushed commits is there (``_same_changes``)."""
    rebased = None
    root = results_dir(adir) / "snap"
    snaps = sorted(root.iterdir()) if root.is_dir() else []
    names, heads = {}, {}
    for path in results_dir(adir).glob("*/request.json") if snaps else ():
        req = store.read_json(path) or {}
        key = hashlib.sha256(str(req.get("repo")).encode()).hexdigest()[:16]
        names[key] = Path(str(req.get("repo"))).name
        heads.setdefault(key, set()).add(str(req.get("head")))
    for snap in snaps:
        name = names.get(snap.name)
        if not name or not (snap / ".git").is_dir():
            return f"review snapshot {snap.name} of an unknown clone"
        try:
            tips = snap_git(snap, "for-each-ref", "--format=%(objectname)", "refs/worker/HEAD",
                            "refs/worker/heads").split()
            # A refused request may name a commit the snapshot never had.
            tips += [head for head in heads[snap.name] if SHA_RE.match(head)
                     and snap_git(snap, "cat-file", "-t", head, check=False)]
        except Refused:
            return f"review snapshot of {name} is unreadable"
        for tip in sorted(set(tips)):
            # fails without the checkout or without the commit in it
            found = subprocess.run(["git", "-C", str(store.projects() / name), "rev-list", "-1", tip,
                                    "--not", "--remotes"], env=_git_env(), capture_output=True,
                                   text=True, timeout=600)
            if found.returncode == 0 and not found.stdout.strip():
                continue
            if not _same_changes(snap, store.projects() / name, tip):
                return f"commit {tip[:12]} of {name} in a review snapshot is not known to be pushed"
            rebased = rebased or (f"commit {tip[:12]} of {name} in a review snapshot is pushed only as a"
                                  f" rebased copy ({REBASED_ENV}=1 lets it go)")
    return None if os.environ.get(REBASED_ENV) == "1" else rebased


def _same_changes(snap, checkout, tip):
    """Whether every commit of ``tip`` that is on no remote branch of ``checkout`` has a copy there with the
    same author, author date and changed lines per file. The lines around them do not count, a rebase
    changes those (nearly always in a changelog), and so a copy with the same lines at another place in
    the file counts too. A merge or an empty commit has no patch and never counts as copied."""
    def log(repo, *what):
        out = subprocess.run(["git", "-C", str(repo), "log", "--format=%H %at %ae", *what], env=_git_env(),
                             capture_output=True, text=True, errors="replace", timeout=600)
        return [line.split(" ", 1) for line in out.stdout.splitlines()] if out.returncode == 0 else []

    pushed = dict(log(checkout, "--remotes"))
    own = {sha: author for sha, author in log(snap, tip) if sha not in pushed}
    if not pushed or not own:
        return False
    copies = _patch_ids(checkout, [sha for sha, author in pushed.items() if author in own.values()])
    there = {(pushed[sha], patch) for sha, patch in copies.items()}
    patches = _patch_ids(snap, list(own))
    return all((author, patches.get(sha)) in there for sha, author in own.items())


def _patch_ids(repo, shas):
    """``{commit: patch id}``; a commit without a patch (a merge, an empty one) is left out."""
    env = _git_env()
    # --full-index: a binary file counts with the ids of its contents.
    diff = subprocess.run(["git", "-C", str(repo), "-c", "core.fsmonitor=false", "diff-tree", "--stdin", "-p", "-U0",
                           "--root", "--full-index", "--no-ext-diff", "--no-textconv", "--no-renames"],
                          input="".join(f"{sha}\n" for sha in shas).encode(), env=env, capture_output=True, timeout=600)
    ids = subprocess.run(["git", "patch-id", "--verbatim"], input=diff.stdout, env=env, capture_output=True,
                         timeout=600)
    if diff.returncode or ids.returncode or b"\0" in diff.stdout:  # patch-id reads a line only up to a NUL byte
        return {}
    return {sha: patch for patch, sha in (line.split() for line in ids.stdout.decode().splitlines())}


def harness_argv(req, adir, snap, rid):
    harness, override, fixed = REVIEWERS[req["reviewer"]]
    argv = [os.environ.get(override) or str(harness), "--repo", str(snap),
            "--run-dir", str(results_dir(adir) / rid / "run"),
            "--ledger-dir", str(results_dir(adir) / "ledger"), *fixed, "--record-baseline"]
    if req["slice_id"]:
        argv.append(f"--slice-id={req['slice_id']}")
    if req["baseline_ref"]:
        argv.append(f"--baseline-ref={req['baseline_ref']}")
    # Only codex-review-loop has the round gate (claude-review-loop takes no such flag).
    if req.get("continue_after") and req["reviewer"] == "codex":
        argv.append(f"--continue-after={req['continue_after']}")
    if req.get("verdicts"):
        argv.append(f"--verdicts={req['verdicts']}")
    # Codex keeps the review's transcript, whose working directory is a copy of the snapshot: the
    # worker's clone is recorded in it, so a session archive can apply its folder exclusions (a
    # review of a clone in an excluded workspace stays out). Claude and Pi keep no transcript.
    if req["reviewer"] == "codex":
        argv.append(f"--source-path={req['repo']}")
    return argv


def harness_env(reviewer, adir, claude_pool=None):
    """The runner's environment for the harness: no attempt or git variables, no API key that
    would bypass the pool's login, and for Claude the account of pool
    the clerk's reserved pool or ``AGENT_RUN_RELAY_CLAUDE_POOL`` (default ``claude``)."""
    env = {k: v for k, v in _git_env().items()
           if not k.startswith(("AGENT_RUN_DIR", "AGENT_RUN_ATTEMPT", "AGENT_RUN_NAME"))}
    for key in ("OPENAI_API_KEY", "CODEX_API_KEY", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"):
        env.pop(key, None)
    if reviewer == "claude":
        env = launch.claude_env(claude_pool or env.get("AGENT_RUN_RELAY_CLAUDE_POOL") or "claude", adir, env)
    return env


def read_request(qfd, name):
    """The JSON of queue entry ``name`` (relative to the queue directory descriptor): a regular
    file (no link, FIFO or directory) of at most MAX_REQUEST_BYTES actually read. Read once:
    the relay never looks at that name again."""
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=qfd)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise Refused("request is not a regular file of at most 4 KiB")
            data = os.read(fd, MAX_REQUEST_BYTES + 1)
        finally:
            os.close(fd)
    except OSError:
        raise Refused("request is not a regular file of at most 4 KiB")
    if len(data) > MAX_REQUEST_BYTES:
        raise Refused("request is not a regular file of at most 4 KiB")
    try:
        return json.loads(data.decode("utf-8"))
    except ValueError:
        raise Refused("request is not JSON")


def scope_limits(result):
    copy = result.get("review_copy") or {}
    return (sum(len(result.get(k) or []) for k in ("skipped_files", "truncations", "redactions"))
            + len(copy.get("excluded") or []))


class Relay:
    """One relay per Codex attempt: a thread that serves review requests one at a time."""

    def __init__(self, adir, ws, *, claude_pool=None):
        self.adir, self.ws = Path(adir), Path(ws)
        self.claude_pool = claude_pool
        self.stop_event = threading.Event()
        self.thread = None
        self.child = None
        self.handled = set()
        self.seq = 0
        self.launch_lock = threading.Lock()   # stop() and the harness start exclude each other
        self.baselines = {}   # repo -> baseline commits recorded by earlier rounds

    def start(self):
        store.ensure_dir(requests_dir(self.adir))
        store.ensure_dir(results_dir(self.adir))
        store.write_json(results_dir(self.adir) / "ready.json", {
            "pid": os.getpid(), "at": store.iso(), "codex_args": REVIEWERS["codex"][2],
        })
        self.thread = threading.Thread(target=self._loop, name="review-relay", daemon=True)
        self.thread.start()
        return self

    def stop(self):
        with self.launch_lock:
            self.stop_event.set()
            child = self.child
        if child is not None and child.poll() is None:
            proc.stop_group(child.pid, grace=10, reap=child.poll)
        if self.thread is not None:
            self.thread.join(timeout=30)
        (results_dir(self.adir) / "ready.json").unlink(missing_ok=True)

    def _loop(self):
        while not self.stop_event.is_set():
            try:
                self.scan()
            except Exception as exc:  # never let the relay take the runner down
                store.journal_append(results_dir(self.adir) / "errors.jsonl",
                                     {"at": store.iso(), "error": repr(exc)[:500]})
            self.stop_event.wait(POLL_S)

    def scan(self):
        # The queue is worker-writable: open it without following a link and claim entries
        # relative to that descriptor, so a swapped path cannot redirect the claim.
        try:
            qfd = os.open(requests_dir(self.adir), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        except OSError:
            return
        try:
            names = sorted(n[:-5] for n in os.listdir(qfd)
                           if n.endswith(".json") and ID_RE.match(n[:-5])
                           and n[:-5] not in self.handled)
            for rid in names:
                if self.stop_event.is_set():
                    return
                self.handled.add(rid)
                self.serve(rid, qfd)
        finally:
            os.close(qfd)

    def serve(self, rid, qfd):
        out = results_dir(self.adir) / rid
        if out.exists():
            return
        store.ensure_dir(out)
        self.seq += 1
        req = None
        try:
            if len(self.handled) > MAX_REQUESTS:
                raise Refused(f"more than {MAX_REQUESTS} review requests in this attempt")
            req = check_request(read_request(qfd, f"{rid}.json"), self.ws)
            store.write_json(out / "request.json", req)  # the checked values, a fresh file
            snap = prepare_snapshot(self.adir, req, self.baselines.get(req["repo"], ()))
            argv = harness_argv(req, self.adir, snap, rid)
            env = harness_env(req["reviewer"], self.adir, self.claude_pool)
        except (Refused, OSError, subprocess.SubprocessError) as exc:
            reason = str(exc) if isinstance(exc, Refused) else type(exc).__name__
            self._done(out, rid, req, 2, "REFUSED", f"relay refused the request: {reason}")
            return
        store.write_json(out / "accepted.json", {"id": rid, "seq": self.seq, **req,
                                                 "at": store.iso()})
        rc = self.run_harness(argv, env, out)
        if rc == "stopped":
            self._done(out, rid, req, 2, "STOPPED", "the worker ended before the review started")
            return
        result = store.read_json(out / "run" / "result.json") or {}
        self._done(out, rid, req, rc, result.get("state") or "NO_RESULT",
                   None if rc is not None else "relay stopped before the review ended",
                   result=result, head_tree=snap_git(snap, "rev-parse", f"{req['head']}^{{tree}}",
                                                     check=False))
        if result.get("baseline_commit"):
            self.baselines.setdefault(req["repo"], set()).add(result["baseline_commit"])

    def _done(self, out, rid, req, rc, state, error, result=None, head_tree=None):
        req = req or {}
        result = result or {}
        copy = result.get("review_copy") or {}
        store.write_json(out / "done.json", {
            "id": rid, "seq": self.seq, "reviewer": req.get("reviewer"),
            "fixed_args": REVIEWERS[req["reviewer"]][2] if req.get("reviewer") else None,
            "repo": req.get("repo"), "base": req.get("base"), "head": req.get("head"),
            "baseline_ref": req.get("baseline_ref"), "exit": 2 if rc is None else rc,
            "state": state, "baseline_commit": result.get("baseline_commit"),
            "reviewed_tree": copy.get("tree"), "head_tree": head_tree,
            "scope_limits": scope_limits(result) if result else None,
            "error": error, "at": store.iso()})

    def run_harness(self, argv, env, out):
        child_file = results_dir(self.adir) / "child.json"
        with open(out / "console.log", "wb") as log:
            os.chmod(out / "console.log", 0o600)
            with self.launch_lock:
                if self.stop_event.is_set():
                    return "stopped"
                try:
                    self.child = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=log,
                                                  stderr=subprocess.STDOUT, cwd=str(out),
                                                  env=env, start_new_session=True)
                except OSError as exc:
                    log.write(f"relay: cannot start the review harness: {exc}\n".encode())
                    return 2
            # `deliver` treats an attempt with a live review group as busy (ticks.py)
            store.write_json(child_file, {"pgid": self.child.pid, "at": store.iso()})
            try:
                while True:
                    rc = self.child.poll()
                    if rc is not None:
                        return rc if rc >= 0 else 128 - rc
                    if self.stop_event.wait(0.5):
                        proc.stop_group(self.child.pid, grace=10, reap=self.child.poll)
                        return None
            finally:
                self.child = None
                child_file.unlink(missing_ok=True)


def live_review_group(adir):
    """The pgid of a review the relay of ``adir`` started and that still runs, else None."""
    rec = store.read_json(results_dir(adir) / "child.json") or {}
    pgid = rec.get("pgid")
    return pgid if pgid and not proc.group_empty(pgid) else None


def neutralize(report):
    """Worker text cannot carry the runner's heading."""
    return "\n".join(("## (worker text) " + line[3:]) if line.startswith(HEADING) else line
                     for line in report.split("\n"))


def _plain(value):
    """A value for the report row: printable plain characters only."""
    return re.sub(r"[^A-Za-z0-9 ._:/@+=()-]", "?", str(value))[:300]


def summary(adir):
    """The runner's account of the relay reviews of an attempt (for the report), or '', rounds
    in the order the runner served them."""
    base = results_dir(adir)
    done_all = [store.read_json(p / "done.json") for p in base.iterdir()
                if ID_RE.match(p.name)] if base.is_dir() else []
    rows = []
    for done in sorted((d for d in done_all if d), key=lambda d: d.get("seq") or 0):
        done = {k: (_plain(v) if isinstance(v, str) else v) for k, v in done.items()}
        scope = "full" if not done.get("baseline_ref") else f"since {done['baseline_ref']}"
        parts = [f"- round {done.get('seq')} ({done['id']}): {done.get('reviewer') or '-'}"
                 f" {' '.join(done.get('fixed_args') or [])}".rstrip(),
                 f"exit {done.get('exit')}", str(done.get("state"))]
        if done.get("head"):
            parts += [f"repo {done['repo']}", f"base {done['base']}", f"head {done['head']}",
                      scope]
        if done.get("baseline_commit"):
            parts.append(f"baseline {done['baseline_commit']}")
        if done.get("reviewed_tree"):
            parts.append(f"reviewed tree {done['reviewed_tree']}"
                         + (" (= head tree)" if done["reviewed_tree"] == done.get("head_tree")
                            else " (NOT the head tree)"))
        if done.get("scope_limits") is not None:
            parts.append(f"scope limits {done['scope_limits']}")
        if done.get("error"):
            parts.append(f"({done['error']})")
        rows.append(", ".join(parts))
    if not rows:
        return ""
    return (f"\n\n{HEADING}\nReviews the runner ran for this attempt outside the sandbox, on"
            f" committed work, in the order it ran them (results in {base}). Information for the"
            " coordinator and the clerk, not an attestation: the report reaches the work app on a"
            " channel the worker can also use.\n" + "\n".join(rows) + "\n")


# the worker side (`agent-run review`) -----------------------------------------------------------
CLIENT_GIT = ("-c", "core.fsmonitor=false")


def _resolve(repo, rev):
    out = subprocess.run(["git", "-C", repo, *CLIENT_GIT, "rev-parse", "--verify", "--end-of-options",
                          f"{rev}^{{commit}}"], capture_output=True, text=True)
    return out.stdout.strip() if out.returncode == 0 else None


def request(adir, repo, base, baseline_ref=None, slice_id=None, reviewer=None, timeout=4 * 3600,
            out=None, err=None, sleep=time.sleep, continue_after=None, verdicts=None):
    """Drop a request for the commits ``base..HEAD`` of ``repo``, wait for the result, print the
    harness output. Returns the exit status (the harness's, 2 when nothing was reviewed)."""
    out, err = out or sys.stdout, err or sys.stderr
    adir, repo = Path(adir), os.path.abspath(repo)
    dispatch = (store.read_json(adir / "attempt.json") or {}).get("dispatch") or {}
    if dispatch and (dispatch.get("provider") or launch.provider_of(dispatch.get("pool"))) != "codex":
        print("agent-run review: this is a Claude run; only Codex runs have a review relay. Nothing was"
              " reviewed. Start the reviewer directly: python3"
              f" {REVIEWERS[reviewer or DEFAULT_REVIEWER][0]}"
              f" {' '.join(REVIEWERS[reviewer or DEFAULT_REVIEWER][2])} (read its SKILL.md first)", file=err)
        return 2
    dirty = subprocess.run(["git", "-C", repo, *CLIENT_GIT, "status", "--porcelain"],
                           capture_output=True, text=True)
    if dirty.returncode != 0:
        print(f"agent-run review: {repo} is not a git clone", file=err)
        return 2
    if dirty.stdout.strip():
        print("agent-run review: the relay reviews committed work only; commit (or move to the"
              " log directory) first:\n" + dirty.stdout, file=err)
        return 2
    head, base_sha = _resolve(repo, "HEAD"), _resolve(repo, base)
    if not head or not base_sha:
        print(f"agent-run review: cannot resolve HEAD or base {base!r} to a commit", file=err)
        return 2
    fields = {"reviewer": reviewer or DEFAULT_REVIEWER, "repo": repo, "base": base_sha,
              "head": head}
    if baseline_ref:
        fields["baseline_ref"] = baseline_ref
    if slice_id:
        fields["slice_id"] = slice_id
    if continue_after is not None:  # an empty reason is the relay's to refuse
        fields["continue_after"] = continue_after
    if verdicts is not None:
        fields["verdicts"] = verdicts
    rid = time.strftime("%Y%m%dT%H%M%S") + "-" + uuid.uuid4().hex[:8]
    qdir, res = requests_dir(adir), results_dir(adir) / rid
    start = time.monotonic()
    while not (results_dir(adir) / "ready.json").exists():
        if time.monotonic() - start > READY_WAIT_S:
            print("agent-run review: this run has no review relay (an older runner, or not a"
                  " Codex run under agent-run); nothing was reviewed", file=err)
            return 2
        sleep(1)
    # Autosync can update the client while the runner still holds an older model pin.
    if fields["reviewer"] == "codex":
        try:
            ready = store.read_json(results_dir(adir) / "ready.json")
        except (OSError, ValueError):
            ready = None
        if not isinstance(ready, dict) or ready.get("codex_args") != REVIEWERS["codex"][2]:
            print(f"agent-run review: running relay does not confirm {launch.REVIEW_MODEL} high;"
                  " nothing was reviewed", file=err)
            return 2
    req_file = qdir / f"{rid}.json"
    try:
        qdir.mkdir(parents=True, exist_ok=True)
        tmp = qdir / f".{rid}.tmp"
        tmp.write_text(json.dumps(fields, indent=1))
        os.replace(tmp, req_file)
    except OSError as exc:
        print(f"agent-run review: cannot write the request ({exc})", file=err)
        return 2
    print(f"agent-run review: request {rid} ({fields['reviewer']}, {base_sha[:12]}..{head[:12]}"
          f"{', since ' + baseline_ref[:12] if baseline_ref else ', full'}); results in {res}",
          file=err, flush=True)
    while not (res / "done.json").exists():
        if time.monotonic() - start > timeout:
            print(f"agent-run review: no result after {timeout:.0f} s; the review of these"
                  f" commits may still run, its result lands in {res}", file=err)
            return 2
        sleep(2)
    done = store.read_json(res / "done.json") or {}
    try:
        out.write((res / "console.log").read_text(errors="replace"))
    except OSError:
        pass
    if done.get("error"):
        print(f"agent-run review: {done['error']}", file=err)
    print(f"agent-run review: {done.get('reviewer') or '-'} {done.get('state')} exit"
          f" {done.get('exit')}; baseline_commit {done.get('baseline_commit') or '-'}"
          f" (next round: --baseline-ref <it>); result {res / 'run' / 'result.json'}", file=err)
    rc = done.get("exit")
    return rc if isinstance(rc, int) else 2
