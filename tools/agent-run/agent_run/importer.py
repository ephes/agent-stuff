"""``agent-run import``: the cutover import of the old file-based coordination directory.

Plan coord-state-work-app § 4 Phase 3 steps 2 and 3. Reads ``<coord-dir>/codex`` and ``<coord-dir>/katharina``
(and the Codex clones under the workspaces directory) without writing to either; ``--apply`` sends one
``POST /api/runs/import`` per job (idempotent by name) and proves every open handoff through the work app.

Rules (precedence of evidence: merged.txt > dropped.txt > report of an ended run > only started):

- Codex job ``codex/<job>.md``: ``merged.txt`` → finished, released ``merged <sha>``; ``dropped.txt`` →
  finished, released ``dropped <reason>``; report with the runner's closeout → finished, cleanup held (an open
  handoff from ``parked.txt`` → bundle from its clone, § 3.7); anything else that started → unknown.
- Katharina job ``katharina/<name>.md``: non-empty report and an end line in its runner log (``exit N`` of
  run.sh or ``atlas run <name> finished`` of atlas-run.sh) → finished; otherwise, if it started → unknown.
  ``merge-<job>`` of an imported Codex job is a clerk run with that parent.
- Acknowledged only when ``acks/<name>`` is at least as new as report and log (the old watchdog's rule).
- Never started (brief only) → not imported, listed.
Unresolved (``--apply`` refuses while any exist): a run name the work app cannot hold, a name used by both
directories, contradicting merged rows, and every open handoff whose clone is missing, dirty, without the
branch named in its HANDOFF line or at another head.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import subprocess
import tempfile
import time
import urllib.parse
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from . import api, handoff, store

NAMESPACE = uuid.UUID("5d0c8f1e-3b8f-4a43-9a51-2f6a0d1c7e01")
MAX_BRIEF, MAX_REPORT = 100_000, 200_000
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
SHORT_SHA_RE = re.compile(r"^[0-9a-f]{7,40}$")
NAME_REPO_RE = re.compile(r"^(?:cx-)?r\d+[a-z]?-([A-Za-z0-9._-]+?)(?:-cont)?$")
ITEM_RE = re.compile(r"(?:[Ll]edger[ -]item|\b[Ii]tem)[:\s]+`([a-z0-9][a-z0-9-]*)`")
LINE_RE = re.compile(r"^(HANDOFF|CLONE) (\S+) (\S+) ([0-9a-f]{40})\s*$", re.M)
EXIT_RE = re.compile(r"^exit (-?\d+)\s*$", re.M)
MODEL_RE = re.compile(r"run\.sh \S+: model=(\S+) effort=(\S+)")
ACCOUNT_RE = re.compile(r"^.* (\S+) on (\S+)\s*$")
ORIGIN_RE = re.compile(r"[:/]([A-Za-z0-9._-]+)/([A-Za-z0-9._-]+?)(?:\.git)?/?$")
OLD_PROCESS_RE = re.compile(
    r"(?:^|[\s/])(?:run|atlas-run|feeder|autoround|automerge)\.sh(?:\s|$)|\bcodex exec\b")
NON_JOB = re.compile(r"(?:-tpl|\.full|\.bak.*)$|^_")
POOLS = {"main": "claude", "claude-katharina": "claude-katharina", "katharina": "claude-katharina"}


@dataclass
class Job:
    name: str
    source: str  # codex | katharina
    kind: str = "worker"
    repo: str = ""
    parent: str = ""
    cls: str = ""  # merged | dropped | report | unknown | never-started
    state: str = ""
    cleanup: str = "held"
    released_reason: str = ""
    handoff: dict | None = None
    item: str = ""
    host: str = "studio"
    pool: str = ""
    provider: str = ""
    model: str = ""
    exit_code: int | None = None
    created_at: float = 0.0
    started_at: float = 0.0
    finished_at: float = 0.0
    ack_at: float | None = None
    brief: str = ""
    report: str = ""
    branch: str = ""
    clone: str = ""
    head: str = ""
    bundle: dict | None = None
    unresolved: list = field(default_factory=list)
    notes: list = field(default_factory=list)

    @property
    def importable(self):
        return self.cls != "never-started" and not self.unresolved


# reading ---------------------------------------------------------------------------------------
def _mtime(path):
    try:
        return path.stat().st_mtime
    except OSError:
        return None


def _birth(path):
    try:
        st = path.stat()
    except OSError:
        return None
    return getattr(st, "st_birthtime", None) or st.st_mtime


def _read(path, limit=None):
    try:
        data = path.read_bytes()
    except OSError:
        return ""
    text = data.decode("utf-8", "replace").replace("\x00", "")
    if limit and len(text) > limit:
        keep = limit - 200
        text = (text[: keep // 2] + f"\n\n[... {len(text) - keep} characters cut by the import ...]\n\n"
                + text[-(keep // 2):])
    return text


def _rows(path):
    out = []
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return out
    for line in lines:
        if line.strip():
            out.append(line.split("\t"))
    return out


def _brief_names(directory):
    """Brief stems; templates, rendered copies and backups are no jobs. Notes such as COMMON.md stay
    in the list but never started, so they are only counted as such."""
    return [p.name[:-3] for p in sorted(directory.glob("*.md")) if not NON_JOB.search(p.name[:-3])]


def _accounts(kdir):
    last = {}
    for line in _read(kdir / "logs" / "accounts.log").splitlines():
        m = ACCOUNT_RE.match(line)
        if m:
            last[m.group(1)] = m.group(2)
    return last


def _times(job, *paths):
    times = [t for t in (_mtime(p) for p in paths) if t]
    births = [t for t in (_birth(p) for p in paths[1:]) if t]  # not the brief: it is written before the start
    job.created_at = min(times) if times else 0.0
    job.started_at = min(births) if births else job.created_at
    ends = [t for t in (_mtime(p) for p in paths[1:3]) if t]  # report and log
    job.finished_at = max(ends) if ends else job.started_at


def _ack(job, acks, report, log):
    ack = _mtime(acks / job.name)
    finished = max([t for t in (_mtime(report), _mtime(log)) if t], default=0)
    if ack is not None and ack >= finished:
        job.ack_at = ack


def _item(text):
    m = ITEM_RE.search(text)
    return m.group(1) if m else ""


def scan(coord_dir, ws_base=None):
    """All jobs of the directory, classified (no git, no network). Returns a list of Job."""
    coord_dir = Path(coord_dir)
    ws_base = Path(ws_base or store.workspaces())
    cdir, kdir, acks = coord_dir / "codex", coord_dir / "katharina", coord_dir / "acks"
    jobs = {}
    merged, dropped, parked = {}, {}, {}
    for row in _rows(cdir / "merged.txt"):
        merged.setdefault(row[0], []).append(row)
    for row in _rows(cdir / "dropped.txt"):
        dropped.setdefault(row[0], row)
    for row in _rows(cdir / "parked.txt"):
        if len(row) >= 3:
            parked[row[0]] = row
    started = {line.strip() for line in _read(cdir / "started.txt").splitlines() if line.strip()}

    for name in _brief_names(cdir):
        job = Job(name=name, source="codex", provider="codex", pool="codex")
        brief, report, log, runner = (cdir / f"{name}{ext}" for ext in (".md", ".out", ".log", ".runner"))
        _times(job, brief, report, log, runner)
        job.brief = _read(brief, MAX_BRIEF)
        job.report = _read(report, MAX_REPORT)
        job.item = _item(job.brief)
        runner_text = _read(runner)
        m = EXIT_RE.search(runner_text)
        job.exit_code = int(m.group(1)) if m else None
        m = MODEL_RE.search(runner_text)
        job.model = m.group(1) if m else ""
        repo_short = ""
        for rows in (merged.get(name), [dropped[name]] if name in dropped else None,
                     [parked[name]] if name in parked else None):
            if rows and len(rows[0]) >= 2 and rows[0][1]:
                repo_short = rows[0][1]
                break
        if name in parked:
            job.branch = parked[name][2]
        lines = LINE_RE.findall(job.report)
        if lines:
            _, job.clone, line_branch, job.head = lines[-1]
            job.branch = job.branch or line_branch
        closeout = "## Runner closeout" in job.report
        ran = bool(job.report.strip()) or name in started or log.exists() or runner.exists()
        if not repo_short:
            m = NAME_REPO_RE.match(name)
            if m and (_projects() / m.group(1) / ".git").exists():
                repo_short = m.group(1)  # cx-r<round>-<repo>, as the old automerge read it
        if name in merged:
            shas = {r[2].strip() for r in merged[name] if len(r) >= 3}
            sha = next(iter(shas)) if len(shas) == 1 else ""
            if SHORT_SHA_RE.match(sha) and not SHA_RE.match(sha):
                full = _expand_sha(repo_short, sha)
                if full:
                    job.notes.append(f"merged.txt gave the short SHA {sha}; expanded to {full}")
                    sha = full
            if not SHA_RE.match(sha):
                job.unresolved.append(f"merged.txt rows give no single valid SHA: {sorted(shas)}")
            job.cls, job.state = "merged", "finished"
            job.cleanup, job.released_reason = "released", f"merged {sha}"
            job.handoff = {"state": "merged", "detail": sha}
        elif name in dropped:
            reason = " ".join(dropped[name][2:]).strip() if len(dropped[name]) > 2 else ""
            reason = re.sub(r"\s+", " ", reason or "no reason recorded")[:3000]
            job.cls, job.state = "dropped", "finished"
            job.cleanup, job.released_reason = "released", f"dropped {reason}"
            job.handoff = {"state": "dropped", "detail": reason}
        elif job.report.strip():  # plan: a report and no live process (--apply checks that) = finished
            job.cls, job.state = "report", "finished"
            if not closeout:
                job.notes.append("report without the runner closeout")
            if name in parked:
                job.handoff = {"state": "pending"}  # settled by check_handoffs
        elif ran:
            job.cls, job.state = "unknown", "unknown"
            if name in parked:
                job.notes.append("parked, but the runner never wrote its closeout: clone stays held")
        else:
            job.cls = "never-started"
        job.repo = _canonical_repo(repo_short, job, ws_base)
        if job.repo:
            job.kind = "implement"
        else:
            job.kind = "scout" if re.match(r"^scout", name) else "worker"
            job.handoff = None
            if job.cls in ("merged", "dropped"):
                job.unresolved.append("merged/dropped row without a repository")
        _ack(job, acks, report, log)
        jobs[name] = job

    accounts = _accounts(kdir)
    for name in _brief_names(kdir):
        job = Job(name=name, source="katharina", provider="claude")
        brief, report, log = kdir / f"{name}.md", kdir / f"{name}.out", kdir / "logs" / f"{name}.log"
        runner = kdir / "logs" / f"{name}.runner"
        nohup = kdir / "logs" / f"{name}.nohup"
        _times(job, brief, report, log, runner)
        job.brief = _read(brief, MAX_BRIEF)
        job.report = _read(report, MAX_REPORT)
        job.item = _item(job.brief)
        end_text = _read(runner) + "\n" + _read(nohup)
        m = EXIT_RE.search(end_text)
        atlas = re.search(rf"^atlas run {re.escape(name)} finished\s*$", end_text, re.M)
        job.exit_code = int(m.group(1)) if m else None
        job.host = "atlas" if atlas and not m else "studio"
        acct = accounts.get(name, "")
        job.pool = POOLS.get(acct, "claude-katharina" if job.host == "atlas" else "")
        ran = bool(job.report.strip()) or log.exists() or runner.exists() or nohup.exists()
        if job.report.strip():  # plan: a non-empty .out and no live process (--apply checks that) = finished
            job.cls, job.state = "report", "finished"
            if not (m or atlas):
                job.notes.append("report without an end line in the runner log")
        elif ran:
            job.cls, job.state = "unknown", "unknown"
        else:
            job.cls = "never-started"
        parent = jobs.get(name[len("merge-"):]) if name.startswith("merge-") else None
        if (parent is not None and parent.source == "codex" and parent.kind == "implement"
                and parent.cls != "never-started"):
            job.kind, job.parent, job.repo = "clerk", parent.name, parent.repo
            if parent.cleanup == "released":
                job.cleanup, job.released_reason = "released", parent.released_reason
            job.item = job.item or parent.item
        elif name.startswith("merge-"):
            job.notes.append("merge run without an imported Codex job: imported as worker")
        _ack(job, acks, report, log)
        if name in jobs:
            jobs[name].unresolved.append("the same name exists in codex/ and katharina/")
            job.unresolved.append("the same name exists in codex/ and katharina/")
            jobs[f"katharina/{name}"] = job
        else:
            jobs[name] = job

    names = {j.name for j in jobs.values()}
    for job in jobs.values():
        if job.cls == "never-started" or store.NAME_RE.match(job.name):
            continue
        lower = job.name.lower()
        if store.NAME_RE.match(lower) and lower not in names:
            job.notes.append(f"old name {job.name}; imported as {lower}")
            job.name = lower
            names.add(lower)
        else:
            job.unresolved.append("name is not a valid run name (lowercase letters, digits, . _ -)")
    return list(jobs.values())


def _projects():
    return Path(os.environ.get("AGENT_RUN_PROJECTS") or "~/projects").expanduser()


def _expand_sha(repo_short, sha):
    """A short SHA from merged.txt → the full one, read from ~/projects/<repo> (no fetch)."""
    checkout = _projects() / repo_short
    if not repo_short or not (checkout / ".git").exists():
        return ""
    p = handoff.git("rev-parse", "-q", "--verify", f"{sha}^{{commit}}", cwd=checkout, check=False)
    full = p.stdout.strip()
    return full if p.returncode == 0 and SHA_RE.match(full) else ""


def _canonical_repo(short, job, ws_base):
    """owner/name: from the clone's origin when the clone exists, else ephes/<short> (old automerge)."""
    candidates = [Path(job.clone)] if job.clone else []
    if short:
        candidates.append(ws_base / f"ws-cx-{job.name}" / short)
    for c in candidates:
        if (c / ".git").exists():
            url = handoff.git("remote", "get-url", "origin", cwd=c, check=False).stdout.strip()
            m = ORIGIN_RE.search(url)
            if m:
                return f"{m.group(1)}/{m.group(2)}"
    return f"ephes/{short}" if short and re.fullmatch(r"[A-Za-z0-9._-]+", short) else ""


# open handoffs -----------------------------------------------------------------------------------
def check_handoffs(jobs, ws_base=None, workdir=None, proof=False):
    """Settle every pending (open) handoff from its clone, read-only: none, blocked, a bundle in
    ``workdir`` or an unresolved finding. ``proof``: also fetch the local bundle into a fresh clone."""
    os.environ["GIT_OPTIONAL_LOCKS"] = "0"  # git status must not refresh the clone's index
    ws_base = Path(ws_base or store.workspaces())
    workdir = store.ensure_dir(workdir) if workdir else Path(tempfile.mkdtemp(prefix="agent-run-import-"))
    for job in jobs:
        if not job.handoff or job.handoff.get("state") != "pending":
            continue
        ws = ws_base / f"ws-cx-{job.name}"
        try:
            clone = Path(job.clone) if job.clone and (Path(job.clone) / ".git").exists() else \
                handoff.find_clone(ws, job.repo)
        except handoff.HandoffError as exc:
            job.unresolved.append(f"{exc} in {ws}")
            continue
        except (OSError, subprocess.SubprocessError, UnicodeError):
            job.unresolved.append(f"could not inspect checkouts in {ws}")
            continue
        if clone is None:
            if re.search(rf"^CLEANED {re.escape(str(ws_base))}/ws-cx-{re.escape(job.name)}/", job.report, re.M):
                _none(job, "the runner removed the clone as clean and pushed")
            else:
                job.unresolved.append(f"open handoff, but no clone under {ws_base}/ws-cx-{job.name}")
            continue
        job.clone = str(clone)
        status = handoff.git("status", "--porcelain", "--untracked-files=all", cwd=clone, check=False)
        if status.returncode != 0:
            job.unresolved.append(f"git status fails in {clone}")
            continue
        if status.stdout.strip():
            job.unresolved.append(f"uncommitted changes in {clone} (not imported, plan § 4 Phase 0 b)")
            continue
        ref = handoff.git("rev-parse", "-q", "--verify", f"refs/heads/{job.branch}", cwd=clone,
                          check=False)
        if ref.returncode == 1 and not ref.stderr:
            reason = f"no branch {job.branch} in {clone}"
            try:
                empty = handoff.empty_handoff(clone, reason)
            except (handoff.HandoffError, OSError, subprocess.SubprocessError) as exc:
                job.unresolved.append(f"could not check local commits in {clone}: {exc}")
                continue
            if empty["state"] == "blocked":
                job.unresolved.append(empty["reason"])
            elif job.head:
                job.unresolved.append(f"{reason} (reported head {job.head})")
            else:
                _none(job, f"{reason} and no local commits")
            continue
        if ref.returncode:
            job.unresolved.append(f"could not read branch {job.branch} in {clone}")
            continue
        head = ref.stdout.strip()
        if job.head and head != job.head:
            job.unresolved.append(f"{clone} {job.branch} is at {head[:12]}, the HANDOFF line says {job.head[:12]}")
            continue
        try:
            info = handoff.prepare_bundle(clone, job.branch, workdir / f"{job.name}.bundle", fetch=False)
        except (handoff.HandoffError, OSError, subprocess.SubprocessError) as exc:
            job.unresolved.append(f"bundle of {clone}: {exc}")
            continue
        if info["state"] == "none":
            _none(job, info.get("reason", "no commits beyond the integration branch"))
        elif info["state"] == "blocked":
            job.handoff = {"state": "blocked", "detail": info["reason"][:3000]}
            job.notes.append(f"handoff blocked: {info['reason'][:200]}")
        else:
            try:
                info = _as_impl_ref(clone, info, f"impl/{job.name}")
            except handoff.HandoffError as exc:
                job.unresolved.append(f"bundle of {clone} under impl/{job.name}: {exc}")
                continue
            job.head, job.bundle, job.branch = info["head"], info, info["branch"]
            if proof:
                try:
                    ok = handoff.fetch_proof(info["bundle"], job.repo, info["head"], job.branch)
                except (handoff.ProofUnavailable, handoff.HandoffError) as exc:
                    job.notes.append(f"local fetch proof not possible: {exc}")
                else:
                    if not ok:
                        job.unresolved.append("local fetch proof: the head does not arrive intact")
                    else:
                        job.notes.append("local fetch proof ok")
    return workdir


def _as_impl_ref(clone, info, branch):
    """Rebuild the bundle with its one ref named ``branch`` (``impl/<job>``, what the clerk brief and
    the fetch proof of agent-run expect), without writing to the clone: a scratch bare repository
    borrows the clone's objects through ``objects/info/alternates`` and holds the new ref."""
    common = handoff.git("rev-parse", "--git-common-dir", cwd=clone).stdout.strip()
    objects = (Path(clone) / common / "objects").resolve()
    dest = Path(info["bundle"])
    with tempfile.TemporaryDirectory(prefix=".agent-run-import-ref-", dir=dest.parent) as tmp:
        repo = Path(tmp) / "repo.git"
        handoff.git("init", "--quiet", "--bare", str(repo))
        (repo / "objects" / "info" / "alternates").write_text(f"{objects}\n")
        handoff.git("update-ref", f"refs/heads/{branch}", info["head"], cwd=repo)
        tmp_bundle = Path(tmp) / "impl.bundle"
        handoff.git("bundle", "create", str(tmp_bundle), branch, f"^{info['base']}", cwd=repo)
        os.chmod(tmp_bundle, 0o600)
        os.replace(tmp_bundle, dest)
    heads = handoff.git("bundle", "list-heads", str(dest), cwd=clone).stdout.split()
    if heads[:2] != [info["head"], f"refs/heads/{branch}"] or len(heads) != 2:
        raise handoff.HandoffError(f"rebuilt bundle has the heads {heads}")
    return dict(info, branch=branch, source_branch=info["branch"], size=os.path.getsize(dest),
                sha256=handoff.sha256_file(dest))


def detach_open_clerks(jobs):
    """An old clerk ``merge-<job>`` of a handoff that stays open (bundled, to be stored) is imported
    as worker run ``merge-<job>-old`` without parent: the work app allows one clerk per job, and the
    new clerk ``merge-<job>`` (agent-run schedule, from the stored bundle) must be able to take over."""
    by_name = {j.name: j for j in jobs}
    for job in jobs:
        parent = by_name.get(job.parent) if job.kind == "clerk" else None
        if parent is None or not parent.handoff or parent.handoff.get("state") != "pending":
            continue
        new = f"{job.name}-old"
        if new in by_name:
            job.unresolved.append(f"old clerk of the open handoff {parent.name}, but {new} exists too")
            continue
        job.notes.append(f"old clerk of the open handoff {parent.name}: imported as worker {new}, so that "
                         f"the new clerk {job.name} can merge the stored bundle")
        del by_name[job.name]
        job.name, job.kind, job.parent = new, "worker", ""
        job.cleanup, job.released_reason = "held", ""
        by_name[new] = job


def _none(job, why):
    job.handoff = {"state": "none"}
    job.cleanup, job.released_reason = "released", "none: no own commits"
    job.notes.append(f"handoff none: {why}")


# old processes -----------------------------------------------------------------------------------
def old_processes(hosts=("studio", "atlas"), local=None, ssh=None):
    """Processes of the old runners (run.sh, atlas-run.sh, feeder/autoround/automerge, codex exec) per
    host. A host that cannot be read counts as busy (no verdict)."""
    local = local or store.host()
    found = {}
    for host in hosts:
        if host == local:
            cmd = ["ps", "-axo", "pid=,command="]
        else:
            cmd = (ssh or ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15"]) + [host, "ps -axo pid=,command="]
        try:
            p = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        except (OSError, subprocess.SubprocessError) as exc:
            found[host] = [f"unreadable: {exc}"]
            continue
        if p.returncode != 0:
            found[host] = [f"unreadable: {p.stderr.strip()[:200]}"]
            continue
        hits = []
        for line in p.stdout.splitlines():
            pid, _, command = line.strip().partition(" ")
            if pid.isdigit() and int(pid) != os.getpid() and OLD_PROCESS_RE.search(command):
                hits.append(f"{pid} {command[:160]}")
        if hits:
            found[host] = hits
    return found


# reporting --------------------------------------------------------------------------------------
def summary(jobs):
    counts = {}
    for job in jobs:
        key = f"{job.source}:{job.cls}"
        counts[key] = counts.get(key, 0) + 1
    handoffs = {}
    for job in jobs:
        if job.handoff and job.importable:
            handoffs[job.handoff["state"]] = handoffs.get(job.handoff["state"], 0) + 1
    importable = [j for j in jobs if j.importable]
    return {
        "jobs": len(jobs),
        "classes": dict(sorted(counts.items())),
        "import": len(importable),
        "kinds": _count(importable, "kind"),
        "states": _count(importable, "state"),
        "cleanup": _count(importable, "cleanup"),
        "handoffs": dict(sorted(handoffs.items())),
        "acknowledged": sum(1 for j in importable if j.ack_at),
        "unacknowledged": sum(1 for j in importable if not j.ack_at),
        "never_started": sum(1 for j in jobs if j.cls == "never-started"),
        "unresolved": sum(1 for j in jobs if j.unresolved),
    }


def _count(jobs, attr):
    out = {}
    for j in jobs:
        out[getattr(j, attr)] = out.get(getattr(j, attr), 0) + 1
    return dict(sorted(out.items()))


def _iso(ts):
    return dt.datetime.fromtimestamp(ts, dt.timezone.utc).isoformat(timespec="seconds") if ts else None


def reconciliation_lines(jobs):
    """One line per job: name, class, state, release, handoff, ack, findings."""
    for job in sorted(jobs, key=lambda j: (j.source, j.name)):
        handoff_text = job.handoff["state"] if job.handoff else "-"
        flags = "; ".join(job.unresolved + job.notes)
        yield "\t".join([
            job.name, job.source, job.cls, job.kind, job.state or "-", job.cleanup,
            job.released_reason[:60] or "-", handoff_text, "ack" if job.ack_at else "unacked",
            ("UNRESOLVED: " if job.unresolved else "") + flags,
        ])


# applying ------------------------------------------------------------------------------------------
def attempt_id(name):
    return str(uuid.uuid5(NAMESPACE, f"coord-import:{name}"))


def payload(job, fallback_item):
    run = {"name": job.name, "kind": job.kind, "item": job.item or fallback_item,
           "integrates": job.kind == "clerk", "brief": job.brief or "(brief file empty)"}
    if job.repo and job.kind in ("implement", "clerk"):
        run["repo"] = job.repo
    if job.parent:
        run["parent"] = job.parent
    body = {
        "run": run, "fallback_item": fallback_item, "created_at": _iso(job.created_at),
        "state": job.state, "cleanup": job.cleanup,
        "attempt": {"attempt_id": attempt_id(job.name), "host": job.host, "pool": job.pool,
                    "provider": job.provider, "model": job.model,
                    "started_at": _iso(job.started_at), "finished_at": _iso(job.finished_at),
                    "report": job.report, "exit_code": job.exit_code},
        "acknowledged_at": _iso(job.ack_at),
    }
    if job.released_reason:
        body["released_reason"] = job.released_reason
    if job.handoff and job.kind == "implement":
        body["handoff"] = {k: v for k, v in job.handoff.items() if v}
    notes = "; ".join(job.notes)
    if notes:
        body["outcome_note"] = notes[:3900]
    return body


def apply(client, jobs, fallback_item, log=print):
    """Import every importable job (parents first) and prove each pending handoff through the work app.
    Returns the names whose handoff is still pending (proof failed) and the conflicts."""
    order = sorted((j for j in jobs if j.importable),
                   key=lambda j: (j.kind == "clerk", j.created_at, j.name))
    pending, conflicts = [], []
    for n, job in enumerate(order, 1):
        try:
            run = client.import_run(payload(job, fallback_item))
        except api.ApiError as exc:
            conflicts.append(f"{job.name}: {exc}")
            log(f"import {job.name}: {exc}")
            continue
        if n % 200 == 0:
            log(f"imported {n}/{len(order)}")
        if run.get("handoff_state") == "pending" and job.bundle:
            if not prove(client, job, run, log):
                pending.append(job.name)
    return pending, conflicts


def prove(client, job, run, log=print):
    aid = attempt_id(job.name)
    if not run.get("bundle"):
        info = job.bundle
        client.upload_bundle(aid, info["bundle"], info["head"], info["base"], info["sha256"])
    with tempfile.TemporaryDirectory(prefix="agent-run-import-proof-") as tmp:
        dest = Path(tmp) / "fetched.bundle"
        try:
            digest, meta = client.download_bundle(job.name, aid, dest)
        except api.DownloadInterrupted as exc:
            log(f"proof {job.name}: {exc} (stays pending; run the import again)")
            return False
        if digest != meta.get("sha256"):
            log(f"proof {job.name}: downloaded bytes do not match the stored hash")
            return False
        try:
            ok = handoff.fetch_proof(dest, job.repo, meta.get("head"), job.branch)
        except (handoff.ProofUnavailable, handoff.HandoffError) as exc:
            log(f"proof {job.name}: {exc} (stays pending; run the import again)")
            return False
    if not ok:
        log(f"proof {job.name}: the head does not arrive intact (stays pending)")
        return False
    client.import_proof(job.name, meta.get("head"))
    log(f"handoff {job.name} stored ({meta.get('head', '')[:12]})")
    return True


def account_override(coord_dir, now=None):
    """Step 3: katharina/account.main → flag account_override=claude, only when its epoch is in the future."""
    path = Path(coord_dir) / "katharina" / "account.main"
    try:
        until = int(path.read_text().strip() or "0")
    except (OSError, ValueError):
        return None
    now = now if now is not None else dt.datetime.now(dt.timezone.utc).timestamp()
    if until <= now:
        return None
    return {"value": "claude", "reason": "imported from katharina/account.main at the cutover",
            "expires_at": _iso(until)}


def main(args, client_factory, out=print):
    jobs = scan(args.coord_dir, args.ws_base)
    workdir = check_handoffs(jobs, args.ws_base, args.workdir, proof=args.proof)
    detach_open_clerks(jobs)
    flag = account_override(args.coord_dir)
    hosts = tuple(h for h in args.hosts.split(",") if h)
    if not hosts and not args.no_process_check:
        raise ValueError("--hosts is empty; name the hosts (tests only: --no-process-check)")
    check = (args.apply or args.check_processes) and not args.no_process_check
    procs = old_processes(hosts) if check else {}
    if args.list:
        for line in reconciliation_lines(jobs):
            out(line)
    stats = summary(jobs)
    stats["account_override"] = flag
    stats["old_processes"] = procs if check else "not checked"
    stats["bundles_in"] = str(workdir)
    out(json.dumps(stats, indent=2, sort_keys=True))
    for job in jobs:
        if job.unresolved:
            out(f"UNRESOLVED {job.name}: {'; '.join(job.unresolved)}")
    if not args.apply:
        return 0
    if stats["unresolved"]:
        out(f"refused: {stats['unresolved']} unresolved cases")
        return 2
    if procs:
        out(f"refused: old run processes are alive or a host is unreadable: {json.dumps(procs)}")
        return 2
    client = client_factory()
    client.call("GET", f"/api/items/{urllib.parse.quote(args.item, safe='')}")  # the fallback item exists
    # Coordinator scope first (a flag write), so a wrong token fails here and not once per run. The
    # flag marks the cutover: runs created before it are imported ones (`work run list --since`);
    # a second --apply keeps the first value.
    cutover = client.flag("cutover_at") or _iso(time.time())
    client.call("PUT", "/api/flags/cutover_at", {
        "value": cutover, "expires_at": None,
        "reason": "coord-state-work-app cutover: runs created before this time are imported (agent-run import)"})
    out(f"flag cutover_at={cutover}")
    pending, conflicts = apply(client, jobs, args.item, out)
    if flag:
        client.call("PUT", "/api/flags/account_override", flag)
        out(f"flag account_override=claude until {flag['expires_at']}")
    out(f"imported {stats['import']} runs; pending handoffs {len(pending)}; conflicts {len(conflicts)}")
    for line in conflicts:
        out(f"CONFLICT {line}")
    return 1 if pending or conflicts else 0
