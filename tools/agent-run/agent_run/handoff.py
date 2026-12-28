"""End of an implementation run: bundle, secret check, fetch proof.
End of a clerk run: is the recorded integration on the remote?"""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import tempfile
from itertools import chain
from pathlib import Path
from urllib.parse import unquote, urlsplit

from . import secretscan

MAX_BUNDLE = 50 * 1024 * 1024
HUNK_HEADER = re.compile(rb"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@", re.MULTILINE)


class HandoffError(Exception):
    pass


class ProofUnavailable(Exception):
    """The fetch proof could not run (network, clone timeout): try again later, no verdict."""


def git(*args, cwd=None, check=True, input=None, text=True, timeout=600):
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0", LC_ALL="C")
    env.setdefault("GIT_SSH_COMMAND", "ssh -o BatchMode=yes -o ConnectTimeout=20")
    p = subprocess.run(["git", *args], cwd=cwd, capture_output=True, input=input, text=text,
                       env=env, timeout=timeout)
    if check and p.returncode != 0:
        err = p.stderr if text else p.stderr.decode("utf-8", "replace")
        raise HandoffError(f"git {' '.join(args[:3])} failed: {err.strip()[-300:]}")
    return p


def remote_url(repo):
    """git@github.com:<owner>/<name>.git; AGENT_RUN_GIT_URL (with {repo}) for tests."""
    tpl = os.environ.get("AGENT_RUN_GIT_URL") or "git@github.com:{repo}.git"
    return tpl.format(repo=repo)


def is_public(repo):
    """Can anyone read ``repo``? Asked without a login or the owner's git configuration (which may turn
    https into ssh). No answer counts as no. AGENT_RUN_PUBLIC_GIT_URL (with {repo}) for tests."""
    url = (os.environ.get("AGENT_RUN_PUBLIC_GIT_URL") or "https://github.com/{repo}.git").format(repo=repo)
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": "/var/empty", "GIT_CONFIG_GLOBAL": "/dev/null",
           "GIT_CONFIG_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0"}
    try:
        return subprocess.run(["git", "ls-remote", "--quiet", "--exit-code", url, "HEAD"], env=env, cwd="/",
                              stdin=subprocess.DEVNULL, capture_output=True, timeout=60).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def source_bundle(repo, branch, dest):
    """The code of ``branch`` (default: the remote's default branch) with its history and tags as a git
    bundle, for a worker without a login. Returns the branch."""
    with tempfile.TemporaryDirectory(prefix="agent-run-source-") as tmp:
        clone = os.path.join(tmp, "repo.git")
        git("clone", "--quiet", "--bare", "--single-branch", *(["--branch", branch] if branch else []),
            remote_url(repo), clone, timeout=1800)
        branch = git("symbolic-ref", "--short", "HEAD", cwd=clone).stdout.strip()
        git("bundle", "create", "--quiet", str(dest), f"refs/heads/{branch}", "--tags", cwd=clone, timeout=1800)
    return branch


def _origin_identity(url, cwd):
    """One identity for GitHub's transport spellings and for local paths; any other remote must be
    spelled exactly alike, since only its server knows which paths are the same repository."""
    if not url or len(url.splitlines()) != 1:
        raise ValueError
    parsed = url
    if "://" not in url:
        scp = re.fullmatch(r"(?:[\w.-]+@)?([\w.-]+):(.+)", url)
        if not scp:
            return ("file", (cwd / url).resolve())
        parsed = f"ssh://{scp[1]}/{scp[2]}"
    parts = urlsplit(parsed)
    if parts.query or parts.fragment:
        raise ValueError
    if parts.scheme == "file" and parts.netloc in ("", "localhost"):
        return ("file", Path(unquote(parts.path)).resolve())
    if parts.hostname == "github.com" and (parts.scheme, parts.port) in (
            ("ssh", None), ("ssh", 22), ("https", None), ("https", 443)):
        return ("github.com", parts.path.strip("/").lower().removesuffix(".git"))
    return ("url", url)


def find_clone(ws, repo):
    """Return the sole verified checkout, or None if the workspace contains no checkouts."""
    ws = Path(ws)
    try:
        children = list(ws.iterdir())
    except FileNotFoundError:
        return None
    matches = []
    expected = None
    for child in children:
        try:
            (child / ".git").lstat()
        except (FileNotFoundError, NotADirectoryError):
            continue
        origin = git("--git-dir=.git", "remote", "get-url", "origin", cwd=child, check=False)
        try:
            if origin.returncode:
                raise ValueError
            actual = _origin_identity(origin.stdout.rstrip("\n"), child)
            if expected is None:
                # The runner's own rewrite rules: from /, no repository in or around the
                # worker's workspace supplies configuration.
                target = git("ls-remote", "--get-url", remote_url(repo), cwd="/", check=False)
                if target.returncode:
                    raise ValueError
                expected = _origin_identity(target.stdout.rstrip("\n"), ws)
        except (ValueError, RuntimeError):
            raise HandoffError("cannot verify a checkout origin") from None
        if actual == expected:
            matches.append(child)
    if expected is not None and len(matches) != 1:
        raise HandoffError("multiple matching checkouts" if matches else "no matching checkout origin")
    return matches[0] if matches else None


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def pick_base(clone, branch, preferred=None):
    """The integration branch the work starts from: ``preferred`` if given, else the remote
    branch (origin/HEAD, main, master, develop) with the fewest commits up to ``branch``."""
    names = [preferred] if preferred else []
    if not names:
        head = git("symbolic-ref", "-q", "--short", "refs/remotes/origin/HEAD", cwd=clone,
                   check=False).stdout.strip()
        names = [n for n in (head.removeprefix("origin/"), "main", "master", "develop") if n]
    best = None
    for n in dict.fromkeys(names):
        if git("rev-parse", "-q", "--verify", f"refs/remotes/origin/{n}", cwd=clone,
               check=False).returncode != 0:
            continue
        count = int(git("rev-list", "--count", f"origin/{n}..{branch}", cwd=clone).stdout)
        if best is None or count < best[1]:
            best = (n, count)
    if best is None:
        raise HandoffError("no integration branch found on origin")
    return best[0]


def _scan_diff(clone, base, commit):
    """Scan changed paths and check the new side of each hunk for secret values."""
    data = git("diff", "--raw", "-z", "--no-abbrev", "--find-renames", "--no-relative",
               "--ignore-submodules=none", base, commit, "--", cwd=clone, text=False).stdout
    findings = []
    fields = iter(data.split(b"\0")[:-1])
    for metadata in fields:
        old_mode, new_mode, old, new, status = metadata.split()
        path = next(fields)
        if status.startswith((b"C", b"R")):
            path = next(fields)
        if new_mode in (b"000000", b"160000"):  # deletion or submodule pointer
            continue
        path = path.decode("utf-8", "backslashreplace")
        if (old != new or status.startswith((b"C", b"R"))) and secretscan.is_secret_path(path):
            findings.append(secretscan.Finding(path, 0, "secret-file-name"))
        if old == new:
            continue
        line_numbers = None
        if old_mode not in (b":000000", b":160000"):
            patch = git("diff", "--text", "--unified=0", "--inter-hunk-context=0", "--no-color",
                        "--no-ext-diff", "--no-textconv", old.decode(), new.decode(), "--",
                        cwd=clone, text=False).stdout
            ranges = (range(int(start), int(start) + int(count or 1))
                      for start, count in HUNK_HEADER.findall(patch))
            line_numbers = chain.from_iterable(ranges)
        body = git("cat-file", "blob", new.decode(), cwd=clone, text=False).stdout
        where = f"commit {commit[:12]} ({path})"
        findings.extend(secretscan.scan_bytes(body, where, line_numbers=line_numbers))
    return findings


def scan_objects(clone, head, base):
    """Scan each bundled commit against the base, including intermediate commits."""
    commits = git("rev-list", head, f"^{base}", "--", cwd=clone).stdout.splitlines()
    findings = []
    for commit in commits:
        body = git("cat-file", "commit", commit, cwd=clone, text=False).stdout
        findings.extend(secretscan.scan_bytes(body, f"commit {commit[:12]}"))
        findings.extend(_scan_diff(clone, base, commit))
    return findings


def empty_handoff(clone, reason):
    """Release a clone only after accounting for HEAD, all local branch tips and the working tree."""
    walk = git("--no-replace-objects", "rev-list", "-1", "HEAD", "--branches", "--not", "--remotes",
               "--", cwd=clone)
    commit = walk.stdout.strip()
    if commit:
        return dict(state="blocked", clone=str(clone), reason=f"local commit {commit} in {clone}")
    if walk.stderr:
        # Git can skip a broken ref with a warning and still exit successfully.
        raise HandoffError(f"could not verify all refs in {clone}")
    status = git("status", "--porcelain", "--untracked-files=all", cwd=clone)
    if status.stdout.strip():
        return dict(state="blocked", clone=str(clone), reason=f"uncommitted changes in {clone}")
    if status.stderr:  # e.g. a directory git could not open: its files are missing from the listing
        raise HandoffError(f"could not read the whole working tree of {clone}")
    return dict(state="none", reason=reason)


def remote_default_branch(clone):
    head = git("ls-remote", "--symref", "origin", "HEAD", cwd=clone).stdout.partition("\t")[0]
    if not head.startswith("ref: refs/heads/"):
        raise HandoffError("origin has no default branch")
    return head.removeprefix("ref: refs/heads/")


def prepare_bundle(clone, branch, dest, base_branch=None, fetch=True, *, failed_push_head=None):
    """Create the bundle for ``branch``. Returns a dict for result.json:
    {"state": "none"|"bundle"|"blocked", ...}. A self-delivering implementation passes its
    reported failed-push SHA (empty without a report); only that exact unpublished head can
    be bundled. ``None`` retains the ordinary local-handoff path."""
    direct = failed_push_head is not None
    if direct and fetch:
        # Refresh the integration ref even if the worker narrowed its configured fetch refspec.
        git("fetch", "--quiet", "--prune", "origin", "+refs/heads/*:refs/remotes/origin/*", cwd=clone)
    clean = not git("status", "--porcelain", "--untracked-files=all", cwd=clone).stdout.strip()
    branch_ref = git("rev-parse", "-q", "--verify", f"refs/heads/{branch}", cwd=clone, check=False)
    if branch_ref.returncode == 1 and not branch_ref.stderr:
        return empty_handoff(clone, f"no branch {branch}, nothing committed")
    if branch_ref.returncode:
        raise HandoffError(f"could not read branch {branch} in {clone}")
    if fetch and not direct:
        git("fetch", "--quiet", "origin", cwd=clone)
    if direct and not base_branch:
        base_branch = remote_default_branch(clone)
    base_branch = pick_base(clone, branch, base_branch)
    head = git("rev-parse", f"refs/heads/{branch}", cwd=clone).stdout.strip()
    base = git("merge-base", head, f"origin/{base_branch}", cwd=clone).stdout.strip()
    count = int(git("rev-list", "--count", f"{base}..{head}", cwd=clone).stdout)
    info = {"branch": branch, "base_branch": base_branch, "head": head, "base": base,
            "commits": count, "clean": clean, "clone": str(clone)}
    if count == 0:
        return {**info, **empty_handoff(clone, f"{head} is on origin/{base_branch}")}
    if direct:
        if not clean:
            return dict(info, state="blocked", reason=f"uncommitted changes in {clone}")
        if failed_push_head != head:
            return dict(info, state="blocked", reason=f"{head} in {clone} is unpublished,"
                        " with no matching failed-push report")
    info = _checked_bundle(clone, branch, dest, info)
    if not clean and info["state"] == "bundle":
        info["note"] = "the clone had uncommitted changes; only committed work is in the bundle"
    return info


def _checked_bundle(clone, branch, dest, info):
    findings = scan_objects(clone, info["head"], info["base"])
    if findings:
        return dict(info, state="blocked", reason="secret check: " + "; ".join(
            str(f) for f in findings[:20]))
    git("bundle", "create", str(dest), branch, f"^{info['base']}", cwd=clone)
    os.chmod(dest, 0o600)
    size = os.path.getsize(dest)
    if size > MAX_BUNDLE:
        os.unlink(dest)
        return dict(info, state="blocked", reason=f"bundle {size} bytes over the 50 MB limit")
    return dict(info, state="bundle", bundle=str(dest), size=size, sha256=sha256_file(dest))


RAW_LINE = re.compile(r"^:\d{6} (\d{6}) [0-9a-f]+ [0-9a-f]+ [A-Z]\d*\t(.*)$", re.MULTILINE)


def held_back(clone, head, base):
    """Changes in a stranger's commits that act without anyone running them (GitHub workflows) or
    reach outside the checkout (symbolic links, submodules): a person looks at them first."""
    raw = git("log", "-m", "--raw", "--no-abbrev", "--no-renames", "--format=", f"{base}..{head}", "--", cwd=clone)
    found = []
    for mode, path in RAW_LINE.findall(raw.stdout):
        why = {"120000": "symbolic link", "160000": "submodule"}.get(mode)
        if path.strip('"').split("/")[0].lower() in (".github", ".gitmodules"):
            why = why or "GitHub or submodule configuration"
        if why:
            found.append(f"{why} {path[:200]}")
    return list(dict.fromkeys(found))


def prepare_foreign(source, meta, repo, branch, dest, base_branch=None):
    """The bundle for the work app from commits another account made (``source``). They are fetched as
    data into a fresh clone of the remote: object checks on, only the expected branch, no checkout, so
    no file, hook or configuration of theirs is used. Result as ``prepare_bundle``."""
    tmp = tempfile.mkdtemp(prefix="agent-run-foreign-")
    try:
        clone = os.path.join(tmp, "repo")
        git("clone", "--quiet", "--no-checkout", "--no-tags", remote_url(repo), clone, timeout=1800)
        ref = f"refs/heads/{branch}"
        git("-c", "transfer.fsckObjects=true", "-c", "fetch.fsckObjects=true", "fetch", "--quiet", "--no-tags",
            "--no-recurse-submodules", str(source), f"{ref}:{ref}", cwd=clone)
        head = git("rev-parse", "--verify", f"{ref}^{{commit}}", cwd=clone).stdout.strip()
        if head != meta.get("head"):
            raise HandoffError("the bundle holds another head than the starter reported")
        base_branch = pick_base(clone, branch, base_branch)
        base = git("merge-base", head, f"origin/{base_branch}", cwd=clone).stdout.strip()
        count = int(git("rev-list", "--count", f"{base}..{head}", cwd=clone).stdout)
        info = {"branch": branch, "base_branch": base_branch, "head": head, "base": base, "commits": count,
                "clean": meta.get("clean") is True, "clone": str(source)}
        if count == 0:
            return dict(info, state="none", reason=f"{head} is on origin/{base_branch}")
        held = held_back(clone, head, base)
        if held:
            return dict(info, state="blocked", reason=f"held back for a look at {source}: " + "; ".join(held[:20]))
        return _checked_bundle(clone, branch, dest, info)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def fetch_proof(bundle, repo, head, branch):
    """Fetch the bundle into a fresh clone of the remote; True when the head arrives intact."""
    tmp = tempfile.mkdtemp(prefix="agent-run-proof-")
    try:
        target = os.path.join(tmp, "repo.git")
        try:
            git("clone", "--quiet", "--bare", "--no-tags", remote_url(repo), target, timeout=1800)
        except (HandoffError, OSError, subprocess.SubprocessError) as exc:
            raise ProofUnavailable(f"fresh clone of {repo} failed: {exc}") from None
        git("bundle", "verify", "--quiet", str(bundle), cwd=target)
        git("fetch", "--quiet", str(bundle), f"refs/heads/{branch}:refs/proof/head", cwd=target)
        got = git("rev-parse", "refs/proof/head", cwd=target).stdout.strip()
        return got == head
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def integration_on_remote(repo, sha, branch=None):
    """Does <branch> on the remote (its default branch when ``branch`` is unknown) contain ``sha``?
    Read from a fresh bare clone. False when the remote has no such branch or commit; HandoffError
    when the question cannot be answered."""
    tmp = tempfile.mkdtemp(prefix="agent-run-check-")
    try:
        where = os.path.join(tmp, "repo.git")
        git("clone", "--quiet", "--bare", "--no-tags", remote_url(repo), where, timeout=1800)
        # Ask again when only HEAD is given: a bare clone can pick a branch at a detached HEAD.
        ref = f"refs/heads/{branch or remote_default_branch(where)}"
        tip = git("show-ref", "--verify", "--hash", ref, cwd=where, check=False).stdout.strip()
        if not tip or git("cat-file", "-e", f"{sha}^{{commit}}", cwd=where,
                          check=False).returncode != 0:
            return False
        p = git("merge-base", "--is-ancestor", sha, tip, cwd=where, check=False)
        if p.returncode not in (0, 1):
            raise HandoffError(f"cannot compare {sha} with {ref} of {repo}: {p.stderr.strip()[-300:]}")
        return p.returncode == 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def classify_integration(intent, integrated, pushed):
    """The fixed paths of the plan (§ 7.1 item 5)."""
    if not intent:
        return "no_intent"
    if not pushed:
        return "not_pushed"
    deploy = (integrated or {}).get("deploy")
    target = intent.get("deploy_target") or "none"
    if target == "none":
        if deploy in (None, "none"):
            return "merged"
        if deploy == "ok":
            return "deploy_undeclared"  # a deploy the intent did not declare: coordinator checks
    elif deploy == "ok":
        return "merged"
    if deploy is None or deploy == "none":
        return "pushed_deploy_missing"  # a declared target without a reported deploy
    return "deploy_unclear" if deploy == "unclear" else "deploy_failed"
