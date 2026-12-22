"""Live inventory and classification of git checkouts under the roots.

Classes:
  A  removable                - clean, nothing unique, every commit on a
                                network remote, not in use
  B  removable after bundle   - like A, but commits exist only locally
  C  needs owner              - dirty, stashes, unique ignored data, device
                                backups, keep-listed, unverifiable remote,
                                or not inspectable
  D  keep                     - in use, referenced by an active work item,
                                main checkout, or owns linked worktrees
"""

from __future__ import annotations

import contextlib
import fnmatch
import os
import re
import shutil
import stat
import subprocess
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field

from . import budget
from . import coordsource
from . import git
from . import readonly
from .git import GitError
from .signals import Signals

HOME = os.path.expanduser("~")
DEFAULT_ROOTS = [os.path.join(HOME, "workspaces")]
DEFAULT_MAIN_ROOTS = [os.path.join(HOME, "projects")]
# Built-in keep paths that configuration cannot turn off (currently none).
BUILTIN_KEEP: list[str] = []
DEFAULT_KEEP_FILE = os.path.join(HOME, ".config", "workspace-gc", "keep")

# Ignored directories whose contents are rebuilt by tooling. They are reported
# with sizes and do not make a checkout "unique".
PAYLOAD_DIRS = frozenset({
    "build", ".build", "DerivedData", ".venv", "venv", "node_modules", "target",
    "dist", ".tox", ".nox",
})
# Further ignored names that hold nothing worth keeping (caches, editor state).
REGENERABLE = PAYLOAD_DIRS | frozenset({
    "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".hypothesis",
    "htmlcov", ".coverage", ".DS_Store", ".eggs", ".gradle", ".next", ".nuxt",
    ".parcel-cache", ".turbo", ".swiftpm", ".cache", "_build", ".idea", ".vscode",
    ".pnpm-store", ".sass-cache", "coverage", ".angular", ".svelte-kit",
    # mkdocs/sphinx output, editor state, tool caches, installed Ansible collections
    "site", ".zed", ".ansible", ".uv-cache", "ansible_collections",
})
REGENERABLE_GLOBS = ("*.pyc", "*.pyo", "*.egg-info", ".coverage.*", "*.log", "*.tsbuildinfo")
# Ignored paths that are regenerable in every project. Unlike the names above
# they are anchored at the checkout root (see _path_match): a dev database
# called db.sqlite3 elsewhere stays unique data.
REGENERABLE_PATHS = (
    "tests/test_database.sqlite3*",   # pytest-django reusable test database + fingerprint
    "/uv.lock",                       # a lock file the project ignores is rebuilt by uv
    "test-media/",                    # media written by test runs
    "ansible/collections/",           # installed Ansible collections
)
DEFAULT_REGENERABLE_FILE = os.path.join(HOME, ".config", "workspace-gc", "regenerable")
# An ignored directory with more entries than this is never called empty.
EMPTY_SCAN_LIMIT = 2000
# More entries than this in a directory matched by a path pattern, or checked
# entry by entry, means "not regenerable".
WALK_LIMIT = 200_000
FETCH_TIMEOUT = 300
DU_TIMEOUT = 300
# How long one walk of the roots for borrowed objects (lending_scope) is reused
# by the removal re-checks of one run; see LendingCache.
DEFAULT_LENDING_TTL = 600.0
DISCOVERY_SKIP = PAYLOAD_DIRS | {".git", "__pycache__"}
MAX_DEPTH = 3
MAX_JOBS = 32   # inspections in parallel, whatever --jobs says
# Codex job and scout clones (see codex_superseded and scout_gate): a job runs
# in ~/workspaces/ws-cx-<job>/<repo> (<job> starts with "cx-"), a scout round N
# in ws-cx-scoutN/<repo>. The coordination directory records finished jobs
# (<job>.out, scoutN.out with a "## Runner closeout") and closed ones (merged.txt
# and dropped.txt: <job>\t<repo>\t<merge sha | reason>). Both rules need
# CODEX_MIN_IDLE_HOURS idle (--codex-idle-hours) instead of --min-idle-hours:
# a closed job or a finished round has no further user, so 6 h (not 48) is
# enough, and the runner or clerk that closed it passes 0.
CODEX_WS_PREFIX = "ws-cx-"
CODEX_JOB_PREFIX = "cx-"
IMPL_JOB_PREFIX = "impl-"  # agent-run implementation runs (work-app mode, ws-impl-<...>)
CODEX_BRANCH_PREFIX = "codex-q/"
CODEX_MIN_IDLE_HOURS = 6.0
CODEX_CLOSEOUT = "## Runner closeout"
SCOUT_RE = re.compile(r"ws-cx-scout([0-9]+)")
DEFAULT_CODEX_DIR = os.path.join(HOME, "workspaces", "ws-work-planning", "coordination", "codex")
CLASS_NAMES = {"A": "removable", "B": "removable after bundle",
               "C": "needs owner", "D": "keep"}


@dataclass
class Checkout:
    path: str
    root: str
    workspace: str              # top-level directory under the root
    kind: str = "unknown"       # worktree | clone | main
    cls: str = ""
    reasons: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    keep_listed: bool = False
    common_dir: str = ""
    owner_repo: str = ""        # for worktrees: the repository that owns them
    branch: str = ""
    head: str = ""
    last_commit: str = ""
    dirty: int = 0
    untracked: int = 0
    stashes: int = 0
    linked_worktrees: list[str] = field(default_factory=list)
    network_remotes: list[str] = field(default_factory=list)
    alternates: list[str] = field(default_factory=list)
    remote_errors: list[str] = field(default_factory=list)
    unpushed: int = -1
    hidden: list[str] = field(default_factory=list)          # status/history blind spots
    deletion_blockers: list[str] = field(default_factory=list)
    lending_unknown: list[str] = field(default_factory=list)  # unreadable alternates files
    missing_tips: int = 0        # remote tips whose objects are not available locally
    borrows_from: list[str] = field(default_factory=list)   # objects/info/alternates
    borrowed_by: list[str] = field(default_factory=list)    # repos borrowing our objects
    unpushed_commits: list[str] = field(default_factory=list)
    unpushed_hints: list[str] = field(default_factory=list)  # per sample commit, informational
    ignored_unique: list[str] = field(default_factory=list)
    device_backups: list[str] = field(default_factory=list)
    payloads: list[dict] = field(default_factory=list)
    in_use: list[str] = field(default_factory=list)
    work_items: list[dict] = field(default_factory=list)
    work_unknown: str = ""      # why the work item list cannot rule out an active item
    size_kb: int = 0
    last_activity: str = ""     # newest of last commit, git-dir files, checkout dir
    idle_hours: float = -1.0
    error: str = ""
    # Codex job and scout clones (see codex_superseded, scout_gate); empty otherwise.
    codex_job: str = ""          # <job> of a job clone ws-cx-<job>/<repo> (<job> = cx-...)
    codex_closed: str = ""       # "merged <sha>" / "dropped: <reason>" from merged/dropped.txt
    codex_closed_blocker: str = ""  # why merged.txt/dropped.txt do not close the job
    codex_blocker: str = ""      # legacy rule: git fact that rules it out
    codex_patches_on: str = ""   # legacy rule: integration branch holding every patch
    scout_round: int = 0         # N of a scout clone ws-cx-scoutN/<repo>
    scout_done: bool = False     # scoutN.out has a "## Runner closeout"
    superseded: str = ""         # set when class A comes from the Codex job clone rule
    codex_refs: str = ""         # job clones: branches and tags at inventory (ref_snapshot)
    # Merged-content rule (see merged_superseded); empty otherwise.
    merged_on: str = ""          # integration branch holding every file HEAD changed
    merged_blocker: str = ""     # git fact that rules the rule out
    merged_superseded: str = ""  # set when class A comes from the merged-content rule
    merged_refs: str = ""        # clones: branches and tags at inventory (ref_snapshot)

    def to_dict(self) -> dict:
        d = asdict(self)
        d.pop("alternates", None)
        return d


# ---------------------------------------------------------------- discovery

def _is_under(path: str, base: str) -> bool:
    return path == base or path.startswith(base.rstrip(os.sep) + os.sep)


def load_keep_patterns(keep: list[str], keep_file: str | None) -> list[str]:
    pats = list(BUILTIN_KEEP)
    if keep_file and os.path.isfile(keep_file):
        with open(keep_file, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if line and not line.startswith("#"):
                    pats.append(line)
    pats.extend(keep)
    out = []
    for p in pats:
        p = os.path.expanduser(p)
        out.append(os.path.normpath(p) if not any(c in p for c in "*?[") else p)
    return out


def load_regenerable(extra: list[str], regenerable_file: str | None) -> list[str]:
    """Extra regenerable patterns from the command line and the optional file
    (one per line, `#` comments). See _regenerable for the syntax."""
    pats = []
    if regenerable_file and os.path.isfile(regenerable_file):
        with open(regenerable_file, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if line and not line.startswith("#"):
                    pats.append(line)
    return pats + list(extra)


def project_names(urls: list[str]) -> set[str]:
    """Repository names of network URLs: git@github.com:ephes/podcast.git and
    https://github.com/ephes/podcast both give "podcast"."""
    names = set()
    for u in urls:
        tail = u.rstrip("/").rsplit("/", 1)[-1].rsplit(":", 1)[-1]
        if tail.endswith(".git"):
            tail = tail[:-4]
        if tail:
            names.add(tail)
    return names


def keep_match(path: str, patterns: list[str]) -> str:
    candidates = {path, os.path.realpath(path)}
    for pat in patterns:
        for c in candidates:
            if any(ch in pat for ch in "*?["):
                if fnmatch.fnmatch(c, pat) or fnmatch.fnmatch(c, pat.rstrip("/") + "/*"):
                    return pat
            elif _is_under(c, pat) or _is_under(c, os.path.realpath(pat)):
                return pat
    return ""


UV_MARKER_BUCKET = re.compile(r"sdists-v[0-9]+")
# The Cache Directory Tagging Specification's signature (uv writes it).
CACHEDIR_SIGNATURE = b"Signature: 8a477f597d28d172789f06886806bc55"


def _git_marker(path: str) -> bool:
    """The empty `.git` file uv writes into its source-distribution bucket:
    `<uv cache>/sdists-vN/.git`, where `<uv cache>` holds a `CACHEDIR.TAG`
    with the standard signature. It is not a repository for git. Anything else named
    `.git` - an empty file elsewhere (a truncated worktree pointer, say), a
    non-empty one, a symlink - is treated as a repository. Opened without
    following links and without blocking; any doubt means "not a marker"."""
    bucket = os.path.dirname(path)
    if not UV_MARKER_BUCKET.fullmatch(os.path.basename(bucket)):
        return False
    try:
        tfd = os.open(os.path.join(os.path.dirname(bucket), "CACHEDIR.TAG"),
                      os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            if (not stat.S_ISREG(os.fstat(tfd).st_mode)
                    or os.read(tfd, len(CACHEDIR_SIGNATURE)) != CACHEDIR_SIGNATURE):
                return False
        finally:
            os.close(tfd)
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return False
    try:
        st = os.fstat(fd)
        return stat.S_ISREG(st.st_mode) and st.st_size == 0
    except OSError:
        return False
    finally:
        os.close(fd)


def scout_unarchived(path: str, codex_dir: str | None = None) -> str:
    """Why `path` (ws-cx-scoutN) must stay: autoround.sh has not attested
    that the round's report and bundle lists are archived (no
    roundN.archived; roundN.queued alone does not say so, older autoround
    versions wrote it without archiving an empty round); else ""."""
    codex_dir = codex_dir or os.environ.get("WORKSPACE_GC_CODEX_DIR") or DEFAULT_CODEX_DIR
    m = SCOUT_RE.fullmatch(os.path.basename(path))
    if m and coordsource.workapp():
        # No autoround archive step any more: the round's report is the run's report in the work app.
        if not coordsource.scout_finished(int(m.group(1))):
            return f"scout round {m.group(1)}: run scout{m.group(1)} is not finished in the work app"
        return ""
    if m and not os.path.exists(os.path.join(codex_dir, f"round{m.group(1)}.archived")):
        return f"scout round {m.group(1)} not archived (no round{m.group(1)}.archived)"
    return ""


def discover(roots: list[str], max_depth: int = MAX_DEPTH) -> list[tuple[str, str]]:
    """(checkout, root) pairs. Symlinks are never followed; the root itself is
    never a checkout."""
    found = []
    for root in roots:
        rroot = os.path.realpath(os.path.expanduser(root))
        if not os.path.isdir(rroot):
            continue
        for dirpath, dirnames, filenames in os.walk(rroot, followlinks=False):
            depth = 0 if dirpath == rroot else dirpath[len(rroot) + 1:].count(os.sep) + 1
            if dirpath != rroot and (".git" in dirnames or (
                    ".git" in filenames and not _git_marker(os.path.join(dirpath, ".git")))):
                found.append((dirpath, rroot))
                dirnames[:] = []
                continue
            dirnames[:] = sorted(
                d for d in dirnames
                if d not in DISCOVERY_SKIP and depth < max_depth
                and not os.path.islink(os.path.join(dirpath, d))
            )
    return sorted(set(found))


# ---------------------------------------------------------------- alternates

class AlternatesError(Exception):
    pass


def read_alternates(objects_dir: str, keep_patterns: list[str] | None = None,
                    _seen: set[str] | None = None) -> list[str]:
    """Object directories that `objects_dir` borrows from, transitively
    (objects/info/alternates, as written by clone --shared/--reference).
    A missing file means "borrows nothing"; any other read error raises
    AlternatesError, because then nothing can be said."""
    seen = _seen if _seen is not None else set()
    out = []
    path = os.path.join(objects_dir, "info", "alternates")
    try:
        with open(path, encoding="utf-8", errors="surrogateescape") as fh:
            lines = fh.read().splitlines()
    except FileNotFoundError:
        return out
    except OSError as exc:
        raise AlternatesError(f"{path}: {exc.strerror or exc}") from exc
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith('"'):
            line = line.strip('"')
        target = line if os.path.isabs(line) else os.path.join(objects_dir, line)
        target = os.path.realpath(target)
        if target in seen:
            continue
        seen.add(target)
        out.append(target)
        # A keep-listed lender is recorded but never read.
        if keep_match(target, keep_patterns or []):
            continue
        try:
            os.stat(target)
        except FileNotFoundError:
            continue  # broken link: nothing further to follow
        except OSError as exc:
            raise AlternatesError(f"{target}: {exc.strerror or exc}") from exc
        out += read_alternates(target, keep_patterns, seen)
    return out


GIT_DIR_INTERNALS = frozenset({"objects", "refs", "logs", "hooks", "info", "lfs",
                               "worktrees"})
STORE_SCAN_DEPTH = 6


def find_object_stores(bases: list[str], keep_patterns: list[str],
                       max_depth: int = STORE_SCAN_DEPTH) -> tuple[list[str], list[str]]:
    """(object directories, scan errors) of every git repository below
    `bases` - bare repositories, .git directories of nested clones, clones
    inside other checkouts - independent of candidate discovery. Symlinks are
    not followed, keep-listed directories are not entered, and dependency
    payload directories (node_modules, .venv, ...) are skipped. A directory
    that cannot be listed is a scan error: a borrower could hide there."""
    stores, errors = [], []

    def onerror(exc: OSError) -> None:
        errors.append(f"cannot list {exc.filename}: {exc.strerror or exc}")

    for base in bases:
        rbase = os.path.realpath(os.path.expanduser(base))
        try:
            st = os.stat(rbase)
        except FileNotFoundError:
            continue  # a root that does not exist hides nothing
        except OSError as exc:
            errors.append(f"cannot access {rbase}: {exc.strerror or exc}")
            continue
        if not stat.S_ISDIR(st.st_mode):
            continue
        if not os.access(rbase, os.R_OK | os.X_OK):
            errors.append(f"cannot list {rbase}")
            continue
        for dirpath, dirnames, filenames in os.walk(rbase, followlinks=False, onerror=onerror):
            budget.check()
            depth = 0 if dirpath == rbase else dirpath[len(rbase) + 1:].count(os.sep) + 1
            is_git_dir = "objects" in dirnames and "HEAD" in filenames
            if is_git_dir:
                stores.append(os.path.join(dirpath, "objects"))
            dirnames[:] = [
                d for d in dirnames
                if depth < max_depth
                and not (is_git_dir and d in GIT_DIR_INTERNALS)
                and d not in PAYLOAD_DIRS
                and not os.path.islink(os.path.join(dirpath, d))
                and not keep_match(os.path.join(dirpath, d), keep_patterns)
            ]
    return sorted(set(stores)), errors


def lender_map(stores: list[str], keep_patterns: list[str] | None = None
               ) -> tuple[dict[str, list[str]], list[str]]:
    """(borrowed objects dir -> borrowing objects dirs, unreadable stores)."""
    lenders: dict[str, list[str]] = {}
    unreadable = []
    for store in stores:
        try:
            targets = read_alternates(store, keep_patterns)
        except AlternatesError as exc:
            unreadable.append(str(exc))
            continue
        for target in targets:
            lenders.setdefault(target, []).append(store)
    return lenders, unreadable


def _repo_of_store(store: str) -> str:
    parent = os.path.dirname(store)
    return os.path.dirname(parent) if os.path.basename(parent) == ".git" else parent


def borrowers_of(repo: str, lenders: dict[str, list[str]]) -> list[str]:
    own = os.path.realpath(os.path.join(repo, ".git", "objects"))
    return sorted({_repo_of_store(b) for b in lenders.get(own, []) if b != own})


def lending_scope(roots: list[str], main_roots: list[str], keep_patterns: list[str]
                  ) -> tuple[dict[str, list[str]], list[str]]:
    stores, errors = find_object_stores(list(roots) + list(main_roots), keep_patterns)
    lenders, unreadable = lender_map(stores, keep_patterns)
    return lenders, errors + unreadable


class LendingCache:
    """lending_scope() for the removal re-checks of one run, walked at most
    once per `ttl` seconds instead of once per removed clone.

    The walk covers every repository under the roots and main roots (on the
    Studio ~1000 object stores, ~50s per walk under load, longer at low I/O
    priority), so walking it again for each of hundreds of clones made a run
    take more than a day. A repository that starts borrowing a clone's objects
    less than `ttl` seconds before that clone's removal can be missed; ttl 0
    walks for every removal as before. A walk that fails or runs out of time
    (`timeout` seconds, never past `run_deadline`) is cached too, as an
    unreadable result, so the clone removals in that window are refused
    instead of each walking again."""

    def __init__(self, roots: list[str], main_roots: list[str], keep_patterns: list[str],
                 ttl: float = DEFAULT_LENDING_TTL, timeout: float | None = None,
                 run_deadline: float | None = None):
        self.roots, self.main_roots = list(roots), list(main_roots)
        self.keep_patterns = list(keep_patterns)
        self.ttl = ttl
        self.timeout = timeout
        self.run_deadline = run_deadline
        self.walks = 0
        self._at: float | None = None
        self._value: tuple[dict[str, list[str]], list[str]] = ({}, [])
        self._lock = threading.Lock()

    def get(self) -> tuple[dict[str, list[str]], list[str]]:
        with self._lock:
            now = time.monotonic()
            if self._at is not None and self.ttl > 0 and now - self._at < self.ttl:
                return self._value
            self.walks += 1
            # The snapshot is as old as the start of the walk.
            started = time.monotonic()
            try:
                # Its own step: the walk is shared by many removals and must not
                # inherit what is left of the step of the removal that triggers it.
                with budget.unbounded(), budget.step(self.timeout, self.run_deadline):
                    value = lending_scope(self.roots, self.main_roots, self.keep_patterns)
            except budget.StepTimeout:
                value = ({}, ["the scan for repositories borrowing objects did not finish "
                              "in time"])
            self._at = started
            self._value = value
            return value


# ---------------------------------------------------------------- inspection

class Inspector:
    """Per-run caches for remote lookups and repository metadata."""

    def __init__(self, main_roots: list[str] | None = None, use_cache: bool = True,
                 keep_patterns: list[str] | None = None, fetch: bool = True,
                 run_deadline: float | None = None, codex_dir: str | None = None):
        # Remote lookups are shared by every checkout of a URL, so they run
        # under their own step (their nominal timeouts, never past the run
        # deadline), not under what is left of the step of whichever
        # checkout asked first: a failure is cached for all of them.
        self.run_deadline = run_deadline
        self.main_roots = [os.path.realpath(os.path.expanduser(r)) for r in (main_roots or [])]
        self.keep_patterns = list(keep_patterns or [])
        self.use_cache = use_cache
        self.fetch = fetch
        self._lock = threading.Lock()
        self._ls: dict[str, tuple[dict[str, str] | None, str]] = {}
        self._heads: dict[str, tuple[str, str]] = {}
        self._root_index: dict[str, list[str]] | None = None
        self._scratch = ""
        self._fetched: dict[str, tuple[str, str]] = {}
        self._url_locks: dict[str, threading.Lock] = {}
        self.codex_dir = codex_dir or os.environ.get("WORKSPACE_GC_CODEX_DIR") or DEFAULT_CODEX_DIR
        self._codex_closed: dict[str, tuple[str, str]] | None = None

    def close(self) -> None:
        """Delete the private scratch repositories of this run."""
        with self._lock:
            scratch, self._scratch = self._scratch, ""
            self._fetched.clear()
        if scratch:
            shutil.rmtree(scratch, ignore_errors=True)

    def fetched_store(self, url: str) -> tuple[str, str]:
        """(objects dir, error) of a private bare repository with every branch
        and tag of `url`, fetched once per run into a scratch directory of our
        own. Checkouts are never fetched into: they only borrow the objects
        read-only through GIT_ALTERNATE_OBJECT_DIRECTORIES."""
        with self._lock:
            if url in self._fetched:
                return self._fetched[url]
            if not self._scratch:
                self._scratch = tempfile.mkdtemp(prefix="workspace-gc-fetch-")
            url_lock = self._url_locks.setdefault(url, threading.Lock())
            scratch = self._scratch
        with url_lock:
            with self._lock:
                if url in self._fetched:
                    return self._fetched[url]
            repo = tempfile.mkdtemp(prefix="origin-", suffix=".git", dir=scratch)
            try:
                with self._shared_step():
                    git.out(["init", "-q", "--bare", repo])
                    git.out(["-c", "gc.auto=0", "-c", "maintenance.auto=false",
                             "-c", "fetch.writeCommitGraph=false", "-C", repo, "fetch", "-q",
                             "--no-tags", "--no-write-fetch-head", url,
                             "+refs/heads/*:refs/heads/*", "+refs/tags/*:refs/tags/*"],
                            timeout=FETCH_TIMEOUT)
                res = (os.path.join(repo, "objects"), "")
            except (GitError, budget.StepTimeout) as exc:
                res = ("", f"fetch {url}: {exc}")
            with self._lock:
                self._fetched[url] = res
            return res

    def default_head(self, url: str) -> tuple[str, str]:
        """(branch, sha) of the remote's default branch, or ("", "")."""
        with self._lock:
            if url in self._heads:
                return self._heads[url]
        branch = sha = ""
        try:
            with self._shared_step():
                text = git.out(["ls-remote", "--symref", url, "HEAD"],
                               timeout=git.LS_REMOTE_TIMEOUT)
            for line in text.split("\n"):   # LF only, as in git.ls_remote_refs
                if line.startswith("ref: ") and line.endswith("\tHEAD"):
                    branch = line[5:].split("\t")[0].removeprefix("refs/heads/")
                elif line.endswith("\tHEAD") and len(line.split("\t")[0]) >= 40:
                    sha = line.split("\t")[0]
        except (GitError, budget.StepTimeout):
            pass
        with self._lock:
            self._heads[url] = (branch, sha)
        return branch, sha

    # -- Codex coordination files

    def codex_closed(self, job: str, urls: list[str]) -> tuple[str, str]:
        """(closed, blocker) for Codex job `job`: closed is "merged <sha>" or
        "dropped: <reason>" when merged.txt or dropped.txt of the coordination
        directory lists the job for the repository the clone's network remotes
        name; else blocker says why not. The files are read once per Inspector
        (every time without the cache)."""
        if coordsource.workapp():
            entry, blocker = coordsource.closed_entry(job, cached=self.use_cache)
            if entry is None:
                return "", blocker
            return self._closed_for(job, entry, urls)
        with self._lock:
            table = self._codex_closed if self.use_cache else None
        if table is None:
            table = read_codex_closed(self.codex_dir)
            with self._lock:
                self._codex_closed = table
        entry = table.get(job)
        if entry is None:
            return "", (f"job {job} is in neither merged.txt nor dropped.txt of "
                        f"{self.codex_dir}")
        return self._closed_for(job, entry, urls)

    @staticmethod
    def _closed_for(job: str, entry: tuple[str, str], urls: list[str]) -> tuple[str, str]:
        repo, closed = entry
        names = {_repo_name(u) for u in urls}
        if repo.lower() not in names:
            return "", (f"{job} is closed for repository {repo}, but this clone's remote is "
                        + ", ".join(sorted(names)))
        return closed, ""

    def scout_done(self, n: int) -> bool:
        """Scout round `n` has finished: scoutN.out has a runner closeout (work-app mode: run
        scoutN is finished)."""
        if coordsource.workapp():
            return coordsource.scout_finished(n, cached=self.use_cache)
        try:
            with open(os.path.join(self.codex_dir, f"scout{n}.out"), encoding="utf-8",
                      errors="replace") as fh:
                return any(line.startswith(CODEX_CLOSEOUT) for line in fh)
        except OSError:
            return False

    # -- remotes

    def ls_remote_refs(self, url: str) -> tuple[dict[str, str] | None, str]:
        """({ref name: object name} of every branch and tag, error)."""
        with self._lock:
            if self.use_cache and url in self._ls:
                return self._ls[url]
        try:
            with self._shared_step():
                res: tuple[dict[str, str] | None, str] = (git.ls_remote_refs(url), "")
        except (GitError, budget.StepTimeout) as exc:
            res = (None, str(exc))
        with self._lock:
            self._ls[url] = res
        return res

    def ls_remote(self, url: str) -> tuple[set[str] | None, str]:
        refs, err = self.ls_remote_refs(url)
        return (None if refs is None else set(refs.values())), err

    def _shared_step(self):
        stack = contextlib.ExitStack()
        stack.enter_context(budget.unbounded())
        stack.enter_context(budget.step(None, self.run_deadline))
        return stack

    @staticmethod
    def common_dir(repo: str) -> str:
        return git.out(["rev-parse", "--path-format=absolute", "--git-common-dir"], repo).strip()

    def resolve_remotes(self, repo: str, seen: set[str] | None = None, depth: int = 0
                        ) -> tuple[list[str], list[str], int]:
        """Network URLs reachable from repo's remotes, following local-path
        remotes (another checkout used as origin). Returns (urls, alternate
        object dirs of the local repos on the chain, number of remotes)."""
        seen = seen if seen is not None else set()
        real = os.path.realpath(repo)
        if real in seen or depth > 6:
            return [], [], 0
        seen.add(real)
        try:
            cfg = git.out(["config", "--get-regexp", r"^remote\..*\.url$"], repo, check=False)
        except GitError:
            return [], [], 0
        urls, alternates, count = [], [], 0
        for line in cfg.splitlines():
            parts = line.split(None, 1)
            if len(parts) != 2:
                continue
            count += 1
            url = parts[1]
            if git.is_network_url(url):
                urls.append(url)
                continue
            try:
                local = git.local_url_path(url, repo)
            except GitError:
                continue
            if not os.path.exists(local) or keep_match(local, self.keep_patterns):
                continue  # keep-listed repositories are never inspected
            try:
                cdir = self.common_dir(local)
            except GitError:
                continue
            alternates.append(os.path.join(cdir, "objects"))
            u2, a2, _ = self.resolve_remotes(local, seen, depth + 1)
            urls += u2
            alternates += a2
        return list(dict.fromkeys(urls)), list(dict.fromkeys(alternates)), count

    def root_index(self, extra_repos: list[str]) -> dict[str, list[str]]:
        """root commit -> repos, over main-root checkouts and discovered ones;
        used only for repositories that have no remote at all."""
        with self._lock:
            if self._root_index is not None:
                return self._root_index
        repos = list(extra_repos)
        for mr, _ in discover(self.main_roots, max_depth=2):
            repos.append(mr)
        index: dict[str, list[str]] = {}
        for r in dict.fromkeys(repos):
            if keep_match(r, self.keep_patterns):
                continue
            try:
                roots = git.out(["rev-list", "--max-parents=0", "HEAD"], r).split()
            except GitError:
                continue
            for c in roots:
                index.setdefault(c, []).append(r)
        with self._lock:
            self._root_index = index
        return index

    def sibling_objects(self, repo: str, extra_repos: list[str]) -> list[str]:
        """Object dirs of other local repositories sharing a root commit."""
        try:
            roots = git.out(["rev-list", "--max-parents=0", "HEAD"], repo).split()
        except GitError:
            return []
        index = self.root_index(extra_repos)
        me = os.path.realpath(repo)
        out = []
        for rc in roots:
            for other in index.get(rc, []):
                if os.path.realpath(other) == me:
                    continue
                try:
                    out.append(os.path.join(self.common_dir(other), "objects"))
                except GitError:
                    pass
        return list(dict.fromkeys(out))

    # -- containment

    def unpushed(self, repo: str, revs: list[str], urls: list[str], alternates: list[str],
                 fetch_missing: bool = True) -> tuple[int, list[str], list[str], int, list[str]]:
        """_unpushed_once, plus: if commits look unpushed while remote tips are
        missing locally, and fetching is on, fetch each URL into a private
        scratch repository and count again with its objects borrowed. Returns
        (count, sample, remote errors, missing tips, object dirs added)."""
        count, sample, errors, missing = self._unpushed_once(repo, revs, urls, alternates)
        added: list[str] = []
        if count and missing and fetch_missing and self.fetch:
            for url in urls:
                store, err = self.fetched_store(url)
                if store:
                    added.append(store)
            if added:
                count, sample, errors, missing = self._unpushed_once(
                    repo, revs, urls, list(dict.fromkeys(alternates + added)))
        return count, sample, errors, missing, added

    def _unpushed_once(self, repo: str, revs: list[str], urls: list[str], alternates: list[str]
                       ) -> tuple[int, list[str], list[str], int]:
        """(count, sample commits, remote errors, missing tips) for commits
        reachable from revs that are not reachable from any branch or tag of
        any reachable network URL. Only remote tips whose objects exist
        locally (including alternates) can be used; `missing tips` counts the
        others, so a non-zero count with missing tips means "unknown", not
        "unpushed". Any git failure raises GitError - never a number."""
        present, missing, errors = self._present_tips(repo, urls, alternates)
        stdin = "".join(f"^{s}\n" for s in present)
        raw = git.out(["rev-list", "--count", "--stdin", *revs], repo,
                      input=stdin, alternates=alternates).strip()
        if not raw.isdigit():
            raise GitError(f"rev-list --count gave no number: {raw[:60]!r}")
        count = int(raw)
        sample = []
        if count:
            sample = git.out(["log", "--stdin", "--format=%H %cs %s", "-n", "8", *revs], repo,
                             input=stdin, alternates=alternates).splitlines()
        return count, sample, errors, missing

    def _present_tips(self, repo: str, urls: list[str], alternates: list[str]
                      ) -> tuple[list[str], int, list[str]]:
        """(remote branch and tag tips whose objects exist locally, number of
        tips missing locally, errors of unreachable URLs)."""
        tips: set[str] = set()
        errors = []
        for url in urls:
            shas, err = self.ls_remote(url)
            if shas is None:
                errors.append(f"{url}: {err}")
            else:
                tips |= shas
        present = []
        missing = 0
        if tips:
            check = git.run(["cat-file", "--batch-check=%(objectname) %(objecttype)"], repo,
                            input="\n".join(sorted(tips)) + "\n", alternates=alternates)
            for line in check.stdout.splitlines():
                parts = line.split()
                if len(parts) == 2 and parts[1] in ("commit", "tag"):
                    present.append(parts[0])
                elif len(parts) == 2 and parts[1] == "missing":
                    missing += 1
        return present, missing, errors

    def legacy_codex_facts(self, repo: str, branch: str, urls: list[str],
                           alternates: list[str]) -> tuple[str, str]:
        """Git facts for a legacy Codex job clone (see codex_superseded):
        (blocker, branch). Legacy jobs pushed their codex-q/ branch to GitHub,
        and the merge clerk deleted it there after merging a rebased copy. The
        rule needs proof the branch was pushed (a remote-tracking ref of the
        same name), the branch gone from every network remote, and every local
        commit that is on no remote branch or tag on HEAD. `branch` names the
        integration branch (the remote's default branch, or develop) that has
        a commit with the same patch (git cherry) for each of them, else "".
        `blocker` says why the rule cannot apply. Any git error raises
        GitError."""
        if not branch.startswith(CODEX_BRANCH_PREFIX):
            return f"not on a {CODEX_BRANCH_PREFIX} branch", ""
        tracking = git.out(["for-each-ref", "--format=%(refname)", "refs/remotes"], repo)
        if not any(ref.endswith("/" + branch) for ref in tracking.split()):
            return f"legacy rule: no remote-tracking ref for {branch}", ""
        candidates: list[tuple[str, str]] = []
        for url in urls:
            refs, err = self.ls_remote_refs(url)
            if refs is None:
                return f"cannot list the branches of {url}: {err}", ""
            if f"refs/heads/{branch}" in refs:
                return f"{branch} still exists on {url}", ""
            default, head = self.default_head(url)
            if head:
                candidates.append((default or "default branch", head))
            if default != "develop" and "refs/heads/develop" in refs:
                candidates.append(("develop", refs["refs/heads/develop"]))
        present, missing, errors = self._present_tips(repo, urls, alternates)
        if errors:
            return "remote unreachable: " + errors[0], ""
        if missing:
            return f"{missing} remote tip(s) missing locally", ""
        stdin = "".join(f"^{s}\n" for s in present)
        everywhere = git.out(["rev-list", "--stdin", "HEAD", "--branches", "--tags"], repo,
                             input=stdin, alternates=alternates).split()
        on_head = git.out(["rev-list", "--stdin", "HEAD"], repo, input=stdin,
                          alternates=alternates).split()
        if set(everywhere) != set(on_head):
            return ("local commits on no network branch or tag outside HEAD (other local "
                    "branches or tags)"), ""
        if not on_head:
            return "no local commits", ""
        for name, head in candidates:
            if git.run(["cat-file", "-e", f"{head}^{{commit}}"], repo, check=False,
                       alternates=alternates).returncode != 0:
                continue
            cherry = git.out(["cherry", head, "HEAD"], repo, alternates=alternates)
            same = {ln[2:].strip() for ln in cherry.splitlines() if ln.startswith("- ")}
            if set(on_head) <= same:
                return "", name
        return "", ""

    def merged_facts(self, repo: str, revs: list[str], urls: list[str],
                     alternates: list[str]) -> tuple[str, str]:
        """Git facts for the merged-content rule (see merged_superseded):
        (blocker, branch). Every local commit reachable from `revs` that is on
        no network branch or tag must be on HEAD, and `branch` names the
        integration branch (the remote's default branch as named by its
        symbolic HEAD, or develop) on which every path HEAD changed since
        their merge base has exactly HEAD's mode and object id (absent where
        HEAD deleted it), else "". `blocker` says why the rule cannot apply.
        Any git error raises GitError."""
        # A shallow history can hide the real merge base, and a partial clone
        # would fetch missing trees into the checkout: neither is compared.
        if git.out(["rev-parse", "--is-shallow-repository"], repo).strip() != "false":
            return "shallow clone", ""
        promisor = git.run(["config", "--get-regexp",
                            r"^(remote\..*\.promisor|extensions\.partialclone)$"], repo,
                           check=False)
        if promisor.returncode == 0 and promisor.stdout.strip():
            return "partial clone", ""
        if promisor.returncode not in (0, 1):
            raise GitError("git config --get-regexp failed: " + promisor.stderr.strip()[:200])
        candidates: list[tuple[str, str, str]] = []
        for url in urls:
            refs, err = self.ls_remote_refs(url)
            if refs is None:
                return f"cannot list the branches of {url}: {err}", ""
            if any("\ufffd" in name for name in refs):
                return f"{url} advertises ref names that are not UTF-8", ""
            default, _ = self.default_head(url)
            # Only a branch counts: not a detached HEAD, not a symref elsewhere.
            if (default and not default.startswith("refs/")
                    and f"refs/heads/{default}" in refs):
                candidates.append((url, default, refs[f"refs/heads/{default}"]))
            if default != "develop" and "refs/heads/develop" in refs:
                candidates.append((url, "develop", refs["refs/heads/develop"]))
        present, missing, errors = self._present_tips(repo, urls, alternates)
        if errors:
            return "remote unreachable: " + errors[0], ""
        if missing:
            return f"{missing} remote tip(s) missing locally", ""
        stdin = "".join(f"^{s}\n" for s in present)
        everywhere = git.out(["rev-list", "--stdin", *revs], repo,
                             input=stdin, alternates=alternates).split()
        on_head = git.out(["rev-list", "--stdin", "HEAD"], repo, input=stdin,
                          alternates=alternates).split()
        if set(everywhere) != set(on_head):
            return ("local commits on no network branch or tag outside HEAD (other local "
                    "branches or tags)"), ""
        if not on_head:
            return "no local commits", ""
        mine = _tree_entries(repo, "HEAD", alternates)
        for url, name, head in candidates:
            if git.run(["cat-file", "-e", f"{head}^{{commit}}"], repo, check=False,
                       alternates=alternates).returncode != 0:
                continue
            mb = git.run(["merge-base", "--all", "HEAD", head], repo, check=False,
                         alternates=alternates)
            if mb.returncode not in (0, 1):
                raise GitError("git merge-base failed: " + mb.stderr.strip()[:200])
            bases = mb.stdout.split()   # exit 1: no common ancestor, try the next branch
            if len(bases) != 1:
                continue
            base = _tree_entries(repo, bases[0], alternates)
            theirs = _tree_entries(repo, head, alternates)
            touched = {p for p in mine.keys() | base.keys() if mine.get(p) != base.get(p)}
            if all(theirs.get(p) == mine.get(p) for p in touched):
                # The branch must not have moved since the listing the candidate
                # came from (without the cache, e.g. in the removal re-check, this
                # is a fresh read after the containment check).
                refs, err = self.ls_remote_refs(url)
                if refs is None:
                    return f"cannot list the branches of {url}: {err}", ""
                if refs.get(f"refs/heads/{name}") != head:
                    return f"{name} moved on {url} during the check", ""
                return "", name
        return "", ""

    def supersession_hints(self, repo: str, sample: list[str], urls: list[str],
                           alternates: list[str]) -> tuple[list[str], list[str]]:
        """For each sample commit ("<sha> <date> <subject>"): whether the
        remote's default branch has a commit with the same patch id (git
        cherry) or the same subject. Informational only; never changes a
        class. Returns (hints, object dirs added by a fetch)."""
        added: list[str] = []
        branch = head = ""
        for url in urls:
            branch, head = self.default_head(url)
            if head:
                break
        if not head:
            return ["default branch unknown"] * len(sample), added
        alts = list(alternates)

        def have(sha: str) -> bool:
            return git.run(["cat-file", "-e", f"{sha}^{{commit}}"], repo, check=False,
                           alternates=alts).returncode == 0
        if not have(head) and self.fetch:
            store, _ = self.fetched_store(url)
            if store:
                added.append(store)
                alts.append(store)
        if not have(head):
            return [f"{branch or 'default branch'} not available locally"] * len(sample), added
        subjects: dict[str, str] = {}
        log = git.run(["log", "--format=%h %s", "-n", "5000", head], repo, check=False,
                      alternates=alts).stdout
        for line in log.splitlines():
            short, _, subj = line.partition(" ")
            subjects.setdefault(subj, short)
        hints = []
        for line in sample:
            sha, _, rest = line.partition(" ")
            subj = rest.partition(" ")[2]
            bits = []
            cherry = git.run(["cherry", head, sha, f"{sha}^"], repo, check=False,
                             alternates=alts)
            if cherry.returncode == 0 and f"- {sha}" in cherry.stdout.splitlines():
                bits.append(f"same patch on {branch}")
            if subj in subjects:
                bits.append(f"same subject as {branch} {subjects[subj]}")
            hints.append("; ".join(bits) or f"no match on {branch}")
        return hints, added


def _workspace_of(path: str, root: str) -> str:
    rel = os.path.relpath(path, root)
    return os.path.join(root, rel.split(os.sep)[0])


def _path_match(parts: list[str], pattern: str, is_dir: bool) -> bool:
    """Whether a path (split into components) is, or lies inside, what an
    anchored path pattern matches. Each pattern component is an fnmatch glob
    for exactly one path component (`*` never crosses a `/`); a trailing `/`
    makes the pattern match directories only."""
    pparts = [p for p in pattern.strip("/").split("/") if p]
    if not pparts or len(parts) < len(pparts):
        return False
    if not all(fnmatch.fnmatchcase(a, b) for a, b in zip(parts, pparts)):
        return False
    return not (pattern.endswith("/") and len(parts) == len(pparts) and not is_dir)


def _pattern_applies(pattern: str, projects: set[str]) -> str:
    """The pattern without its `<repo>:` scope, or "" if the scope names
    another repository."""
    scope, sep, rest = pattern.partition(":")
    if sep and "/" not in scope:
        return rest if scope in projects else ""
    return pattern


def _is_dir(path: str) -> bool:
    try:
        return stat.S_ISDIR(os.lstat(path).st_mode)
    except OSError:
        return False


def _is_empty(path: str) -> bool:
    """A 0-byte regular file, or a real directory that holds nothing but
    directories and 0-byte regular files (no symlinks, nothing unreadable,
    at most EMPTY_SCAN_LIMIT entries)."""
    try:
        st = os.lstat(path)
    except OSError:
        return False
    if stat.S_ISREG(st.st_mode):
        return st.st_size == 0
    if not stat.S_ISDIR(st.st_mode):
        return False
    seen = 0
    errors = []
    for dirpath, dirnames, filenames in os.walk(path, followlinks=False,
                                                onerror=errors.append):
        budget.check()
        for name in dirnames + filenames:
            seen += 1
            if seen > EMPTY_SCAN_LIMIT:
                return False
            try:
                est = os.lstat(os.path.join(dirpath, name))
            except OSError:
                return False
            if stat.S_ISDIR(est.st_mode):
                continue
            if not stat.S_ISREG(est.st_mode) or est.st_size:
                return False
    return not errors


def _venv_prefix(path: str, parts: list[str]) -> int:
    """Length of the shortest leading part of `parts` that is a virtualenv
    (a real directory with a pyvenv.cfg file), or 0."""
    for i in range(1, len(parts) + 1):
        d = os.path.join(path, *parts[:i])
        try:
            if stat.S_ISDIR(os.lstat(d).st_mode) and \
                    stat.S_ISREG(os.lstat(os.path.join(d, "pyvenv.cfg")).st_mode):
                return i
        except OSError:
            continue
    return 0


def _regenerable(path: str, rel: str, extra: list[str], projects: set[str] = frozenset()
                 ) -> bool:
    """Whether the ignored entry `rel` of the checkout at `path` is safe to
    lose. Regenerable are: a path component named in REGENERABLE or matching
    REGENERABLE_GLOBS; a path matched by REGENERABLE_PATHS; anything inside a
    virtualenv (pyvenv.cfg); an empty entry (_is_empty); and the `extra`
    patterns: a plain name (no `/`) matches any path component, a pattern
    with a `/` is anchored at the checkout root (_path_match), and either may
    be scoped to one repository as `<repo>:<pattern>` (see project_names)."""
    parts = [p for p in rel.rstrip("/").split("/") if p]
    if not parts:
        return False
    for p in parts:
        if p in REGENERABLE or any(fnmatch.fnmatch(p, g) for g in REGENERABLE_GLOBS):
            return True
    full = os.path.join(path, *parts)
    is_dir = rel.endswith("/") or _is_dir(full)
    for raw in list(REGENERABLE_PATHS) + list(extra):
        pat = _pattern_applies(raw, projects)
        if not pat:
            continue
        if "/" in pat:
            if _path_match(parts, pat, is_dir):
                # A nested repository is never regenerable, whatever matched it.
                return not (is_dir and _has_git(full))
        elif pat in parts:
            return not (is_dir and _has_git(full))
    if _venv_prefix(path, parts):
        return True
    return _is_empty(full)


def _du_kb(path: str) -> int:
    """Size in KB, or 0 when du fails or runs out of time (sizes are
    information only and never decide a class)."""
    try:
        proc = subprocess.run(["du", "-sk", path], capture_output=True, text=True,
                              timeout=budget.cap(DU_TIMEOUT))
        return int(proc.stdout.split()[0]) if proc.stdout else 0
    except (OSError, subprocess.TimeoutExpired, budget.StepTimeout, ValueError, IndexError):
        return 0


def _is_repo(dirpath: str, dirnames: list[str], filenames: list[str]) -> bool:
    """Whether the walked directory is a git repository or worktree, bare ones included. uv's
    empty marker file is none (_git_marker), and a `.git` directory belongs to its checkout."""
    if ".git" in dirnames:
        return True
    if ".git" in filenames:
        return not _git_marker(os.path.join(dirpath, ".git"))
    return (os.path.basename(dirpath) != ".git" and "objects" in dirnames and "refs" in dirnames
            and "HEAD" in filenames)


def _tree_entries(repo: str, rev: str, alternates: list[str]) -> dict[str, tuple[str, str]]:
    """{path: (mode, object id)} of every file, symlink and gitlink in the tree
    of `rev` (ls-tree -r: byte-exact object ids, no diff or text conversion)."""
    out = git.out(["ls-tree", "-r", "-z", "--full-tree", rev], repo, alternates=alternates)
    if "\ufffd" in out:
        raise GitError(f"{rev} has path names that are not UTF-8")
    entries: dict[str, tuple[str, str]] = {}
    for rec in out.split("\0"):
        if rec:
            meta, path = rec.split("\t", 1)
            if "\n" in path:
                # Text mode turns CR into LF: such a name cannot be told apart.
                raise GitError(f"{rev} has a path name with a line break")
            mode, _, oid = meta.split()
            entries[path] = (mode, oid)
    return entries


def _newest_mtime(path: str, gdir: str) -> float:
    """Newest mtime of the checkout directory and the files directly in its
    git dir (index, HEAD, ORIG_HEAD, FETCH_HEAD, ...) plus logs/HEAD."""
    newest = 0.0
    candidates = [path, os.path.join(gdir, "logs", "HEAD")]
    try:
        candidates += [e.path for e in os.scandir(gdir) if e.is_file(follow_symlinks=False)]
    except OSError:
        pass
    for c in candidates:
        try:
            newest = max(newest, os.lstat(c).st_mtime)
        except OSError:
            pass
    return newest


def find_device_backups(path: str) -> list[str]:
    """Quick check used for every checkout (bounded depth). Removal
    candidates additionally get the exhaustive deletion_scan()."""
    found = []
    backups = os.path.join(path, ".cache", "device-db-backups")
    try:
        if os.path.isdir(backups) and not os.path.islink(backups) and os.listdir(backups):
            found.append(os.path.relpath(backups, path))
    except OSError:
        found.append(os.path.relpath(backups, path) + " (unreadable)")
    for dirpath, dirnames, _ in os.walk(path, followlinks=False):
        budget.check()
        depth = dirpath[len(path):].count(os.sep)
        for d in list(dirnames):
            if d.startswith("device-preservation-"):
                found.append(os.path.relpath(os.path.join(dirpath, d), path))
        dirnames[:] = [d for d in dirnames
                       if d not in DISCOVERY_SKIP and not d.startswith("device-")
                       and d != "device-db-backups" and depth < 3]
    return sorted(set(found))


def deletion_scan(path: str, unlockable: list[str] | None = None) -> list[str]:
    """Exhaustive walk of everything a removal would delete (symlinks not
    followed). Returns blockers: directories that are not readable, writable
    and searchable (so a delete could stop half-way; a read-only directory
    inside a Go module cache is not one, the removal gives it u+w back, see
    readonly.py), traversal errors, and
    nested git repositories and device backups anywhere in the tree, including
    payload directories and caches: a repository may hold commits that exist
    nowhere else, whatever the directory above it is called.
    An empty list is required before any removal. Read-only Go module cache
    directories that were let through are appended to `unlockable`."""
    blockers = []
    parent = os.path.dirname(path)
    if not os.access(parent, os.W_OK | os.X_OK):
        blockers.append(f"parent not writable: {parent}")

    def onerror(exc: OSError) -> None:
        blockers.append(f"cannot read {exc.filename}: {exc.strerror or exc}")

    go_roots: list[str] = []
    for dirpath, dirnames, filenames in os.walk(path, followlinks=False, onerror=onerror):
        budget.check()
        if dirpath != path and _is_repo(dirpath, dirnames, filenames):
            blockers.append(f"nested git repository: {os.path.relpath(dirpath, path)}")
        if not os.access(dirpath, os.R_OK | os.W_OK | os.X_OK):
            if not readonly.fixable(dirpath, path, go_roots):
                blockers.append(f"not writable: {dirpath}")
            elif unlockable is not None:
                unlockable.append(dirpath)
        rel = os.path.relpath(dirpath, path)
        if rel.replace(os.sep, "/").endswith(".cache/device-db-backups") or \
                os.path.basename(dirpath).startswith("device-preservation-"):
            blockers.append(f"device backup: {rel}")
            dirnames[:] = []
        if len(blockers) >= 10:
            break
    return blockers


def scan_ignored(path: str, regenerable: list[str], projects: set[str] = frozenset()
                 ) -> tuple[list[dict], list[str]]:
    """(payload dirs, ignored entries that are not regenerable). Payloads
    are the PAYLOAD_DIRS and virtualenvs (directories with pyvenv.cfg)."""
    payloads, unique = [], []
    ignored = git.out(["ls-files", "-o", "-i", "--exclude-standard", "--directory"], path)
    seen_payload = set()
    for rel in ignored.splitlines():
        if not rel:
            continue
        parts = [p for p in rel.rstrip("/").split("/") if p]
        name = parts[-1] if parts else ""
        if name in PAYLOAD_DIRS and rel.endswith("/"):
            payloads.append({"path": rel.rstrip("/"), "kb": 0})
            continue
        venv = _venv_prefix(path, parts)
        if venv:
            top = "/".join(parts[:venv])
            if top not in seen_payload:
                seen_payload.add(top)
                payloads.append({"path": top, "kb": 0})
            continue
        if _regenerable(path, rel, regenerable, projects):
            continue
        if rel.endswith("/") and _regenerable_inside(path, rel, regenerable, projects):
            continue
        unique.append(rel)
    return payloads, unique


def _regenerable_inside(path: str, rel: str, regenerable: list[str], projects: set[str]
                        ) -> bool:
    """For an ignored directory that is not regenerable as a whole (git lists
    a wholly ignored directory once): whether everything in it is, so
    patterns may name paths deeper than the directory git reported. The
    filesystem is walked completely (git's listing leaves out `.git`
    metadata): every entry that is not a real directory - files, symlinks,
    symlinks to directories - must be regenerable itself, and a `.git`
    entry anywhere, an unreadable directory or more than WALK_LIMIT entries
    means no."""
    top = os.path.join(path, *[p for p in rel.split("/") if p])
    if not _is_dir(top):
        return False
    errors: list[OSError] = []
    seen = 0
    for dirpath, dirnames, filenames in os.walk(top, followlinks=False, onerror=errors.append):
        budget.check()
        seen += len(dirnames) + len(filenames)
        if ".git" in dirnames or ".git" in filenames or seen > WALK_LIMIT:
            return False
        reldir = os.path.relpath(dirpath, path).replace(os.sep, "/")
        others = filenames + [d for d in dirnames if not _is_dir(os.path.join(dirpath, d))]
        for name in others:
            if not _regenerable(path, f"{reldir}/{name}", regenerable, projects):
                return False
    return not errors


def _has_git(top: str) -> bool:
    """Whether a `.git` entry exists anywhere below `top` (symlinks not
    followed). An unreadable directory or more than WALK_LIMIT entries
    counts as yes."""
    errors: list[OSError] = []
    seen = 0
    for _, dirnames, filenames in os.walk(top, followlinks=False, onerror=errors.append):
        budget.check()
        seen += len(dirnames) + len(filenames)
        if ".git" in dirnames or ".git" in filenames or seen > WALK_LIMIT:
            return True
    return bool(errors)

def hidden_state(path: str, gdir: str, common_dir: str) -> list[str]:
    """Things that can hide changes or history from `git status` and
    `rev-list`, or keep data outside what the checks look at: index entries
    flagged assume-unchanged or skip-worktree, submodules, grafts, an
    unexpected .git/modules store, a paused rebase or merge with its autostash."""
    reasons = []
    flagged = 0
    for line in git.out(["ls-files", "-v"], path).splitlines():
        tag = line[:1]
        if tag.islower() or tag == "S":
            flagged += 1
    if flagged:
        reasons.append(f"{flagged} index entr{'y' if flagged == 1 else 'ies'} flagged "
                       "assume-unchanged/skip-worktree (status may hide changes)")
    gitlinks = sum(1 for ln in git.out(["ls-files", "-s"], path).splitlines()
                   if ln.startswith("160000 "))
    if gitlinks or os.path.exists(os.path.join(path, ".gitmodules")) \
            or os.path.isdir(os.path.join(gdir, "modules")) \
            or os.path.isdir(os.path.join(common_dir, "modules")):
        reasons.append("has submodules (their repositories are not checked)")
    if os.path.exists(os.path.join(common_dir, "info", "grafts")):
        reasons.append("grafts file present (history may be rewritten)")
    # `rebase --autostash` keeps the uncommitted changes only in the git directory while it is
    # paused (`rebase-merge/autostash`, `MERGE_AUTOSTASH`): status is clean, no ref names them.
    paused = [name for name in ("rebase-merge", "rebase-apply", "MERGE_AUTOSTASH")
              if os.path.lexists(os.path.join(gdir, name))]
    if "MERGE_AUTOSTASH" not in paused and git.run(
            ["rev-parse", "--verify", "--quiet", "MERGE_AUTOSTASH"], path, check=False).returncode == 0:
        paused.append("MERGE_AUTOSTASH")  # in a reftable repository it is no file
    if paused:
        reasons.append(f"unfinished rebase or merge ({', '.join(paused)}); it can hold changes "
                       "that no status or ref shows")
    return reasons


def inspect(co: Checkout, ins: Inspector, *, keep_patterns: list[str], regenerable: list[str],
            sizes: bool = True, all_repos: list[str] | None = None) -> Checkout:
    path = co.path
    pat = keep_match(path, keep_patterns)
    if pat:
        # Not inspected at all: no git command, no du.
        co.keep_listed = True
        co.notes.append(f"keep-list ({pat}); not inspected")
        return co
    if any(_is_under(path, mr) for mr in ins.main_roots):
        co.kind = "main"
    dotgit = os.path.join(path, ".git")
    if os.path.islink(dotgit) or os.path.islink(path):
        co.error = "symlinked checkout or .git"
        return co
    try:
        gdir = git.out(["rev-parse", "--path-format=absolute", "--git-dir"], path).strip()
        co.common_dir = ins.common_dir(path)
        top = os.path.realpath(git.out(["rev-parse", "--show-toplevel"], path).strip())
        if top != os.path.realpath(path):
            co.error = f"git toplevel is {top}"
            return co
        if co.kind != "main":
            if os.path.isfile(dotgit):
                if os.path.realpath(gdir) == os.path.realpath(co.common_dir):
                    co.error = ".git file but not a linked worktree (submodule?)"
                    return co
                co.kind = "worktree"
                co.owner_repo = os.path.dirname(co.common_dir) \
                    if os.path.basename(co.common_dir) == ".git" else co.common_dir
            else:
                co.kind = "clone"
        head = git.run(["rev-parse", "--verify", "-q", "HEAD"], path, check=False)
        if head.returncode != 0:
            co.error = "no commits (unborn HEAD)"
            return co
        co.head = head.stdout.strip()
        br = git.run(["symbolic-ref", "-q", "--short", "HEAD"], path, check=False)
        co.branch = br.stdout.strip() if br.returncode == 0 else "(detached)"
        co.last_commit = git.out(["log", "-1", "--format=%cs", "HEAD"], path).strip()
        commit_ts = int(git.out(["log", "-1", "--format=%ct", "HEAD"], path).strip() or 0)
        newest = max(commit_ts, _newest_mtime(path, gdir))
        co.idle_hours = round(max(0.0, time.time() - newest) / 3600, 1)
        co.last_activity = time.strftime("%Y-%m-%d %H:%M", time.localtime(newest))

        status = git.out(["status", "--porcelain=v1", "-uall", "--ignore-submodules=none"], path)
        lines = [ln for ln in status.splitlines() if ln]
        co.untracked = sum(1 for ln in lines if ln.startswith("??"))
        co.dirty = len(lines) - co.untracked

        if co.kind == "clone":
            co.stashes = len(git.out(["stash", "list"], path).splitlines())
            wl = git.out(["worktree", "list", "--porcelain"], path)
            me = os.path.realpath(path)
            for block in wl.split("\n\n"):
                fields = dict((ln.split(" ", 1) + [""])[:2] for ln in block.splitlines() if ln)
                wt = fields.get("worktree")
                if wt and os.path.realpath(wt) != me and "prunable" not in fields:
                    co.linked_worktrees.append(wt)

        co.hidden = hidden_state(path, gdir, co.common_dir)
        co.device_backups = find_device_backups(path)

        urls, alternates, nremotes = ins.resolve_remotes(path)
        if not urls and nremotes == 0 and all_repos is not None:
            roots = git.out(["rev-list", "--max-parents=0", "HEAD"], path).split()
            index = ins.root_index(all_repos)
            for rc in roots:
                for other in index.get(rc, []):
                    if os.path.realpath(other) == os.path.realpath(path):
                        continue
                    u2, a2, _ = ins.resolve_remotes(other)
                    if u2:
                        try:
                            alternates.append(os.path.join(ins.common_dir(other), "objects"))
                        except GitError:
                            pass
                        urls += u2
                        alternates += a2
            if urls:
                co.notes.append("no remote configured; network remote found via a repository "
                                "with the same root commit")
            urls = list(dict.fromkeys(urls))
            alternates = list(dict.fromkeys(alternates))
        co.network_remotes = urls
        co.alternates = alternates
        co.payloads, co.ignored_unique = scan_ignored(path, regenerable, project_names(urls))
        if urls:
            fetched: list[str] = []
            revs = ["HEAD"] if co.kind == "worktree" else ["HEAD", "--branches", "--tags"]
            co.unpushed, sample, co.remote_errors, co.missing_tips, _ = ins.unpushed(
                path, revs, urls, alternates, fetch_missing=False)
            if co.unpushed and co.missing_tips and all_repos is not None:
                # Remote tips we lack may live in another local repository of the
                # same project (read-only, via alternates).
                extra = ins.sibling_objects(path, all_repos)
                if extra:
                    alternates = list(dict.fromkeys(alternates + extra))
                    co.alternates = alternates
                    (co.unpushed, sample, co.remote_errors, co.missing_tips,
                     _) = ins.unpushed(path, revs, urls, alternates, fetch_missing=False)
            if co.unpushed and co.missing_tips and ins.fetch:
                # Still unknown: fetch the remote into a private scratch
                # repository (never into the checkout) and count again.
                (co.unpushed, sample, co.remote_errors, co.missing_tips,
                 added) = ins.unpushed(path, revs, urls, alternates)
                if added:
                    co.notes.append("containment checked against a fresh fetch of "
                                    + ", ".join(urls) + " into a scratch repository")
                    fetched = added
            co.codex_job = codex_job(co)
            if co.codex_job and co.unpushed > 0:
                co.codex_refs = ref_snapshot(path)
                co.codex_closed, co.codex_closed_blocker = ins.codex_closed(co.codex_job, urls)
                if co.codex_closed and not co.missing_tips:
                    on_head = ins.unpushed(path, ["HEAD"], urls,
                                           list(dict.fromkeys(alternates + fetched)),
                                           fetch_missing=False)[0]
                    if on_head != co.unpushed:
                        co.codex_closed, co.codex_closed_blocker = "", (
                            "local commits on no network branch or tag outside HEAD "
                            "(other local branches or tags)")
                if not co.codex_closed and not co.missing_tips and not co.remote_errors:
                    co.codex_blocker, co.codex_patches_on = ins.legacy_codex_facts(
                        path, co.branch, urls, list(dict.fromkeys(alternates + fetched)))
            if (co.unpushed > 0 and not co.missing_tips and not co.remote_errors
                    and not co.codex_job):
                # Codex job clones follow their own rule (codex_superseded): only
                # the close record or the legacy pushed-branch facts release them.
                try:
                    co.merged_blocker, co.merged_on = ins.merged_facts(
                        path, revs, urls, list(dict.fromkeys(alternates + fetched)))
                except GitError as exc:   # the rule does not apply; class stays as it is
                    co.merged_blocker = f"merged-content check failed: {exc}"
                if co.merged_on and co.kind == "clone":
                    co.merged_refs = ref_snapshot(path)
            co.scout_round = scout_round(co)
            if co.scout_round:
                co.scout_done = ins.scout_done(co.scout_round)
            if co.unpushed and sample:
                try:
                    co.unpushed_hints, _ = ins.supersession_hints(path, sample, urls, alternates)
                except GitError as exc:   # informational: never changes the class
                    co.unpushed_hints = [f"hint unavailable: {exc}"] * len(sample)
            co.unpushed_commits = [ln[:10] + ln[40:] for ln in sample]
    except GitError as exc:
        co.error = str(exc)
        return co
    if sizes:
        co.size_kb = _du_kb(path)
        for p in co.payloads:
            p["kb"] = _du_kb(os.path.join(path, p["path"]))
    return co


# ---------------------------------------------------------------- classify

def ref_snapshot(path: str) -> str:
    """Every local branch and tag with its object, one per line."""
    return git.out(["for-each-ref", "--format=%(refname) %(objectname)",
                    "refs/heads", "refs/tags"], path)


def _repo_name(url: str) -> str:
    """Lower-case repository name of a remote URL (".../openDAW.git" -> "opendaw")."""
    tail = url.rstrip("/").replace(":", "/").rsplit("/", 1)[-1]
    return tail.removesuffix(".git").lower()


def read_codex_closed(codex_dir: str) -> dict[str, tuple[str, str]]:
    """{job: (repo, "merged <sha>" | "dropped: <reason>")} from merged.txt and
    dropped.txt (<job>\t<repo>\t<merge sha | reason>) in `codex_dir`. Missing
    files count as empty; lines without job and repo are skipped."""
    closed: dict[str, tuple[str, str]] = {}
    for name, label in (("dropped.txt", "dropped: "), ("merged.txt", "merged ")):
        try:
            with open(os.path.join(codex_dir, name), encoding="utf-8", errors="replace") as fh:
                lines = fh.read().splitlines()
        except OSError:
            continue
        for line in lines:
            parts = line.split("\t")
            if len(parts) < 2 or not parts[0].strip() or not parts[1].strip():
                continue
            detail = parts[2].strip() if len(parts) > 2 else ""
            closed[parts[0].strip()] = (parts[1].strip(), label + (detail or "(no detail)"))
    return closed


def codex_job(co: Checkout) -> str:
    """<job> when `co` is a Codex job clone: a clone directly in a workspace
    directory ws-cx-<job> whose <job> starts with "cx-" (work-app mode also
    ws-impl-<...>: the implementation runs of agent-run, job = impl-<...>).
    Else ""."""
    name = os.path.basename(co.workspace)
    if co.kind != "clone" or os.path.dirname(co.path) != co.workspace:
        return ""
    job = name[len(CODEX_WS_PREFIX):]
    if name.startswith(CODEX_WS_PREFIX) and job.startswith(CODEX_JOB_PREFIX):
        return job
    if coordsource.workapp() and name.startswith("ws-" + IMPL_JOB_PREFIX):
        return name[len("ws-"):]
    return ""


def scout_round(co: Checkout) -> int:
    """N when `co` is a clone directly in a scout workspace ws-cx-scoutN, else 0."""
    m = SCOUT_RE.fullmatch(os.path.basename(co.workspace))
    if co.kind != "clone" or not m or os.path.dirname(co.path) != co.workspace:
        return 0
    return int(m.group(1))


def codex_superseded(co: Checkout) -> str:
    """Why a Codex job clone with commits on no remote may go, or "" if it may not.

    Direct delivery puts the job commits on the remote integration branch,
    where ordinary containment covers them. For unpublished commits, a work
    app release or a file-mode close record can establish supersession when
    all such commits are on HEAD. Legacy jobs that pushed their feature
    branch can also qualify when the branch is gone from the remote and the
    integration branch has every local commit's patch (see
    Inspector.legacy_codex_facts). The usual class A guards still apply."""
    if not co.codex_job or co.unpushed <= 0:
        return ""
    if co.codex_closed:
        return (f"closed Codex job clone: {co.codex_job} is {co.codex_closed} "
                f"({co.unpushed} local commit(s) on no remote)")
    if not co.codex_blocker and co.codex_patches_on:
        return (f"merged legacy Codex job clone: {co.branch} is gone from the remote and "
                f"every patch is on {co.codex_patches_on} ({co.unpushed} local commit(s) "
                "superseded)")
    return ""


def merged_superseded(co: Checkout) -> str:
    """Why a checkout with commits on no remote may go because its work is
    already on the integration branch (merged by rebase, cherry-pick or
    squash), or "" if it may not.

    Inspector.merged_facts must have found every local commit that is on no
    network branch or tag on HEAD (no other local branch or tag with unique
    work), and the remote's default branch (or develop) holding every path
    HEAD changed since their merge base exactly as HEAD has it (same mode and
    object id, absent where HEAD deleted it). The checkout's own commits and
    their intermediate states are not kept, its resulting files are. A branch
    whose files the integration branch changed again afterwards, or merged
    with conflicts resolved differently, stays class B. Codex job clones are
    left to codex_superseded. Everything else (clean, no stash, regenerable
    ignored files only, not in use, idle) is checked as for any class A."""
    if co.unpushed <= 0 or co.merged_blocker or not co.merged_on:
        return ""
    return (f"merged: {co.unpushed} local commit(s) on no remote branch or tag, and every "
            f"file they change is identical on {co.merged_on}")


def apply_signals(co: Checkout, sig: Signals) -> None:
    ws = co.workspace
    for cwd in sig.herdr_cwds:
        if _is_under(cwd, ws):
            co.in_use.append(f"herdr pane in {cwd}")
    for cwd in sig.process_cwds:
        if _is_under(cwd, ws):
            co.in_use.append(f"process cwd {cwd}")
    co.in_use = sorted(set(co.in_use))
    for ref in sig.work_refs:
        if _is_under(co.path, ref.worktree) or _is_under(ref.worktree, co.path):
            co.work_items.append({"slug": ref.slug, "stage": ref.stage, "active": ref.active})
    work = sig.status.get("work")
    if work is not None and work.status == "error":
        # The item list is incomplete or unreadable: any checkout could belong
        # to an active item that did not arrive.
        co.work_unknown = work.detail or "work items unreadable"


def _codex_finished(co: Checkout) -> bool:
    """Use --codex-idle-hours for superseded jobs and finished scout clones."""
    if co.unpushed > 0:
        return bool(codex_superseded(co))
    return bool(co.scout_round and co.scout_done)


def classify(co: Checkout, min_idle_hours: float = 0,
             codex_idle_hours: float | None = None) -> None:
    if codex_idle_hours is None:
        codex_idle_hours = CODEX_MIN_IDLE_HOURS
    idle_what = ""
    if _codex_finished(co):
        min_idle_hours = codex_idle_hours
        idle_what = (" for a finished scout clone" if co.scout_round and not co.codex_job
                     else " for a closed Codex job clone")
    r = co.reasons
    if co.keep_listed:
        co.cls = "C"
        r.append("keep-listed")
        return
    if co.kind == "main":
        co.cls = "D"
        r.append("main checkout")
        return
    if co.error:
        co.cls = "C"
        r.append(f"not inspectable: {co.error}")
        return
    d_reasons = []
    if co.in_use:
        d_reasons.append("in use (" + "; ".join(co.in_use[:3]) + ")")
    active = [w["slug"] for w in co.work_items if w["active"]]
    if active:
        d_reasons.append("active work item: " + ", ".join(active))
    elif co.work_unknown:
        d_reasons.append("work item list incomplete, may belong to an unlisted active item ("
                         + co.work_unknown + ")")
    if min_idle_hours > 0 and 0 <= co.idle_hours < min_idle_hours:
        d_reasons.append(f"recently active ({co.last_activity}, idle {co.idle_hours:g}h "
                         f"< {min_idle_hours:g}h{idle_what})")
    if co.borrowed_by:
        d_reasons.append("objects borrowed (alternates) by " + ", ".join(co.borrowed_by[:3]))
    if co.linked_worktrees:
        d_reasons.append(f"owns {len(co.linked_worktrees)} linked worktree(s)")
    c_reasons = list(co.hidden)
    if co.lending_unknown and co.kind == "clone":
        c_reasons.append("cannot tell who borrows its objects: " + "; ".join(co.lending_unknown[:2]))
    if co.dirty or co.untracked:
        c_reasons.append(f"dirty ({co.dirty} changed, {co.untracked} untracked)")
    if co.stashes:
        c_reasons.append(f"{co.stashes} stash(es)")
    if co.device_backups:
        c_reasons.append("device backups: " + ", ".join(co.device_backups))
    if co.ignored_unique:
        shown = ", ".join(co.ignored_unique[:5])
        more = f" (+{len(co.ignored_unique) - 5} more)" if len(co.ignored_unique) > 5 else ""
        c_reasons.append(f"ignored files that are not regenerable: {shown}{more}")
    if not co.network_remotes:
        c_reasons.append("no network remote found")
    elif co.unpushed < 0 or (co.remote_errors and len(co.remote_errors) == len(co.network_remotes)):
        c_reasons.append("network remote unreachable: " + "; ".join(co.remote_errors[:2]))
    elif co.unpushed > 0 and co.missing_tips:
        c_reasons.append(f"containment unknown: {co.unpushed} commit(s) not reachable from the "
                         f"remote tips present locally, and {co.missing_tips} remote tip(s) are "
                         "missing locally")
    elif co.unpushed > 0 and co.remote_errors:
        c_reasons.append(f"{co.unpushed} commit(s) not found on reachable remotes and "
                         "another remote could not be checked")
    if d_reasons:
        co.cls = "D"
        r.extend(d_reasons + c_reasons)
    elif c_reasons:
        co.cls = "C"
        r.extend(c_reasons)
    elif co.unpushed > 0 and codex_superseded(co):
        if co.idle_hours >= codex_idle_hours:
            co.cls = "A"
            co.superseded = codex_superseded(co)
            r.append(co.superseded)
        else:
            co.cls = "D"
            r.append(f"recently active ({co.last_activity}, idle {co.idle_hours:g}h < "
                     f"{codex_idle_hours:g}h for a closed Codex job clone)")
            co.notes.append(codex_superseded(co))
    elif (co.unpushed > 0 and merged_superseded(co)
          and not (co.scout_round and not co.scout_done)):
        co.cls = "A"
        co.merged_superseded = merged_superseded(co)
        r.append(co.merged_superseded)
    elif co.unpushed > 0:
        co.cls = "B"
        r.append(f"{co.unpushed} commit(s) on no network branch or tag")
        if co.codex_job:
            why = "; ".join(b for b in (
                co.codex_closed_blocker, co.codex_blocker or (
                    "" if co.codex_patches_on or co.missing_tips or co.remote_errors
                    else "legacy rule: not every patch is on the integration branch")) if b)
            co.notes.append(f"Codex job clone kept: {why}")
    elif co.scout_round and not co.scout_done:
        co.cls = "D"
        r.append(f"scout round {co.scout_round} not finished (no runner closeout in "
                 f"scout{co.scout_round}.out)")
    else:
        co.cls = "A"
        if co.scout_round:
            r.append(f"finished scout round {co.scout_round} clone, clean and fully on "
                     + ", ".join(co.network_remotes))
        else:
            r.append("clean and fully on " + ", ".join(co.network_remotes))
    for w in co.work_items:
        if not w["active"]:
            co.notes.append(f"referenced by closed work item {w['slug']} ({w['stage']})")


# ---------------------------------------------------------------- run

@dataclass
class Run:
    """What an --apply run did. `refused` (the in-use sources that could not
    be read) means nothing was removed."""
    refused: list[str] = field(default_factory=list)
    removed: list[Checkout] = field(default_factory=list)
    outcomes: list[dict] = field(default_factory=list)   # path/outcome for checkout attempts and failed empty/husk cleanup
    skipped: int = 0
    prune_errors: dict[str, str] = field(default_factory=dict)
    stopped: str = ""           # why the run stopped removing early (run time limit)


@dataclass
class Inventory:
    roots: list[str]
    checkouts: list[Checkout]     # after an --apply run: the ones that remain
    signals: Signals
    prune: dict[str, list[str]] = field(default_factory=dict)
    keep_patterns: list[str] = field(default_factory=list)
    empty_dirs: list = field(default_factory=list)   # empties.EmptyDir
    husks: list = field(default_factory=list)        # husks.Husk
    run: Run | None = None        # None: dry run
    incomplete: list[str] = field(default_factory=list)  # parts not scanned (time limit)
    notes: object = None          # notes.NotesSweep (scan and report runs)


def build(roots: list[str], sig: Signals, *, main_roots: list[str] | None = None,
          keep: list[str] | None = None, keep_file: str | None = DEFAULT_KEEP_FILE,
          regenerable: list[str] | None = None, sizes: bool = True, jobs: int = 8,
          only: str | None = None, use_cache: bool = True,
          min_idle_hours: float = 0, fetch: bool = True,
          step_timeout: float | None = None, run_deadline: float | None = None,
          codex_idle_hours: float | None = None) -> Inventory:
    """Inventory every checkout under the roots, `jobs` at a time. Each
    checkout's inspection is one step of at most `step_timeout` seconds; a
    checkout whose step runs out of time, or that is reached after
    `run_deadline` (monotonic), is class C as not inspectable."""
    rroots = [os.path.realpath(os.path.expanduser(r)) for r in roots]
    patterns = load_keep_patterns(keep or [], keep_file)
    ins = Inspector(main_roots if main_roots is not None else DEFAULT_MAIN_ROOTS, use_cache,
                    keep_patterns=patterns, fetch=fetch, run_deadline=run_deadline)
    pairs = discover(rroots)
    if only is not None:
        pairs = [(p, r) for p, r in pairs if p == only]
    all_repos = [p for p, _ in discover(rroots) if not keep_match(p, patterns)]
    cos = [Checkout(path=p, root=r, workspace=_workspace_of(p, r)) for p, r in pairs]
    try:
        with budget.step(step_timeout, run_deadline):
            lenders, unreadable = lending_scope(rroots, ins.main_roots, patterns)
    except budget.StepTimeout:
        lenders, unreadable = {}, ["the scan for repositories borrowing objects did not "
                                   "finish in time"]

    def work(co: Checkout) -> Checkout:
        if run_deadline is not None and time.monotonic() >= run_deadline:
            return _not_inspected(co, "run time limit reached before this checkout")
        try:
            with budget.step(step_timeout, run_deadline):
                return _work(co)
        except budget.StepTimeout:
            return _not_inspected(co, "inspection ran out of time (step or run time limit)")

    def _not_inspected(co: Checkout, why: str) -> Checkout:
        co.error = why
        co.cls, co.reasons, co.in_use, co.work_items = "", [], [], []
        co.work_unknown, co.deletion_blockers = "", []
        apply_signals(co, sig)
        classify(co, min_idle_hours, codex_idle_hours)
        return co

    def _work(co: Checkout) -> Checkout:
        inspect(co, ins, keep_patterns=patterns, regenerable=regenerable or [],
                sizes=sizes, all_repos=all_repos)
        if not co.keep_listed:
            if co.kind == "clone":
                co.borrowed_by = borrowers_of(co.path, lenders)
                co.lending_unknown = list(unreadable)
            if os.path.isdir(os.path.join(co.path, ".git")):
                try:
                    co.borrows_from = read_alternates(os.path.join(co.path, ".git", "objects"),
                                                      patterns)
                except AlternatesError as exc:
                    co.notes.append(str(exc))
            if co.borrows_from:
                co.notes.append("borrows objects from " + ", ".join(co.borrows_from))
        if co.owner_repo and keep_match(co.owner_repo, patterns):
            co.error = f"owning repository {co.owner_repo} is keep-listed"
        apply_signals(co, sig)
        classify(co, min_idle_hours, codex_idle_hours)
        if co.cls in ("A", "B"):  # both are removal candidates, B with a bundle
            co.deletion_blockers = deletion_scan(co.path)
            if co.deletion_blockers:
                co.cls = "C"
                co.reasons.insert(0, "cannot be deleted safely (read-only or unreadable "
                                  "parts, nested git repositories or device backups): "
                                  + "; ".join(co.deletion_blockers[:3]))
        return co

    try:
        with ThreadPoolExecutor(max_workers=max(1, min(jobs, MAX_JOBS))) as pool:
            cos = list(pool.map(work, cos))
    finally:
        ins.close()
    # local-origin relations, informational
    by_path = {c.path: c for c in cos}
    for c in cos:
        if c.keep_listed or c.error:
            continue
        if run_deadline is not None and time.monotonic() >= run_deadline:
            break   # informational only
        try:
            cfg = git.run(["config", "--get-regexp", r"^remote\..*\.url$"], c.path,
                          check=False).stdout
        except GitError:
            continue
        for line in cfg.splitlines():
            parts = line.split(None, 1)
            if len(parts) == 2 and not git.is_network_url(parts[1]):
                try:
                    target = os.path.realpath(git.local_url_path(parts[1], c.path))
                except GitError:
                    continue
                if target in by_path:
                    by_path[target].notes.append(f"local remote of {c.path}")
    return Inventory(roots=rroots, checkouts=cos, signals=sig, keep_patterns=patterns)


def prune_targets(inv: Inventory) -> list[str]:
    """Repositories whose stale worktree entries may be pruned: owners of the
    worktrees found under the roots, and clones under the roots."""
    repos = set()
    for c in inv.checkouts:
        if c.keep_listed or c.error:
            continue
        if c.kind == "worktree" and c.owner_repo:
            repos.add(c.owner_repo)
        elif c.kind == "clone":
            repos.add(c.path)
    return sorted(r for r in repos
                  if os.path.isdir(r) and not keep_match(r, inv.keep_patterns))


def prune_preview(repo: str) -> list[str]:
    proc = git.run(["worktree", "prune", "-n", "-v"], repo, check=False)
    return [ln for ln in (proc.stdout + proc.stderr).splitlines() if ln.strip()]
