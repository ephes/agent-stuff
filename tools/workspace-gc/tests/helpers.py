"""Temporary git fixtures: a fake network host, main checkouts, workspaces.

`git@net.test:<name>.git` is a network URL to workspace-gc, but a global
`url.<base>.insteadOf` rule (in a private GIT_CONFIG_GLOBAL) makes git reach a
local bare repository for it, so ls-remote, clone and push work offline.
"""

import atexit
import os
import shutil
import subprocess
import tempfile
import unittest

from workspace_gc import git as git_mod
os.environ["COORD_SOURCE_FILE"] = os.devnull  # the host's real cutover switch never leaks into tests
from workspace_gc.signals import Signals, SourceStatus, WorkRef

NET = "git@net.test:"


def sh(*args, cwd=None, input=None):
    proc = subprocess.run(args, cwd=cwd, input=input, capture_output=True, text=True)
    if proc.returncode != 0:
        raise AssertionError(f"{args} failed: {proc.stderr}")
    return proc.stdout


_template = None


def network_template():
    """The bare repository every test starts from, built once per process. The tests get a copy: building
    it anew each time took five git calls, more than most tests themselves."""
    global _template
    if _template is None:
        home = tempfile.mkdtemp(prefix="wsgc-template-")
        atexit.register(shutil.rmtree, home, True)
        bare, seed = os.path.join(home, "net.git"), os.path.join(home, "seed")
        sh("git", "init", "-q", "--bare", bare)
        sh("git", "clone", "-q", bare, seed)
        GitFixture.write(seed, "README.md", "hello\n")
        GitFixture.write(seed, ".gitignore", ".venv/\ndb.sqlite3\n.cache/\n")
        sh("git", "add", "-A", cwd=seed)
        sh("git", "commit", "-qm", "init", cwd=seed)
        sh("git", "push", "-q", "origin", "main", cwd=seed)
        _template = bare
    return _template


def ok_signals(**kw):
    s = Signals(**kw)
    for name in ("herdr", "processes", "work"):
        s.status.setdefault(name, SourceStatus("ok"))
    return s


class GitFixture(unittest.TestCase):
    def setUp(self):
        from unittest import mock
        from workspace_gc import signals as sig_mod
        # Ownership fixtures never query installed panes or the real work app.
        for name in ('read_process_cwds', 'read_herdr', 'read_work_items'):
            patcher = mock.patch.object(sig_mod, name, return_value=([], SourceStatus('ok')))
            patcher.start()
            self.addCleanup(patcher.stop)
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="wsgc-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.net = os.path.join(self.tmp, "net")
        self.projects = os.path.join(self.tmp, "projects")
        self.ws = os.path.join(self.tmp, "workspaces")
        for d in (self.net, self.projects, self.ws):
            os.makedirs(d)
        cfg = os.path.join(self.tmp, "gitconfig")
        with open(cfg, "w") as fh:
            fh.write(f'[user]\n\tname = Test\n\temail = test@example.invalid\n'
                     f'[init]\n\tdefaultBranch = main\n'
                     f'[url "file://{self.net}/"]\n\tinsteadOf = {NET}\n'
                     f'[advice]\n\tdetachedHead = false\n')
        saved = {k: os.environ.get(k) for k in ("GIT_CONFIG_GLOBAL", "GIT_CONFIG_NOSYSTEM")}
        os.environ["GIT_CONFIG_GLOBAL"] = cfg
        os.environ["GIT_CONFIG_NOSYSTEM"] = "1"
        git_mod._base_env = None

        def restore():
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
            git_mod._base_env = None
        self.addCleanup(restore)

    # -- builders

    def network_repo(self, name="proj"):
        """Bare 'network' repo with one commit on main; returns its URL."""
        shutil.copytree(network_template(), os.path.join(self.net, f"{name}.git"), copy_function=shutil.copyfile)
        return f"{NET}{name}.git"

    def main_checkout(self, url, name="proj"):
        path = os.path.join(self.projects, name)
        sh("git", "clone", "-q", url, path)
        return path

    def worktree(self, repo, ws_name, branch, repo_name="proj", start="HEAD"):
        path = os.path.join(self.ws, ws_name, repo_name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        sh("git", "-C", repo, "worktree", "add", "-q", "-b", branch, path, start)
        return path

    def clone(self, url_or_path, ws_name, repo_name="proj"):
        path = os.path.join(self.ws, ws_name, repo_name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        sh("git", "clone", "-q", url_or_path, path)
        return path

    def commit(self, repo, name="file.txt", text="x\n", msg="change"):
        self.write(repo, name, text)
        sh("git", "add", "-A", cwd=repo)
        sh("git", "commit", "-qm", msg, cwd=repo)
        return sh("git", "rev-parse", "HEAD", cwd=repo).strip()

    def uv_checkout(self, ws, version="git-v0"):
        """A git checkout the way uv lays it out in its cache:
        .cache/uv/<version>/checkouts/<hash>/<short rev>, branch at HEAD, `.ok`."""
        tmp = os.path.join(self.tmp, "uv-src-" + str(len(os.listdir(self.tmp))))
        sh("git", "init", "-q", "-b", "main", tmp)
        rev = self.commit(tmp, "pkg.py", "x = 1\n", "pkg")
        dest = os.path.join(ws, ".cache", "uv", version, "checkouts", "65ee95975e8b3dc7", rev[:7])
        os.makedirs(os.path.dirname(dest))
        os.rename(tmp, dest)
        self.write(dest, ".ok", "")
        return dest

    @staticmethod
    def write(repo, name, text):
        p = os.path.join(repo, name)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w") as fh:
            fh.write(text)

    # -- running

    def build(self, signals=None, **kw):
        from workspace_gc import inventory
        kw.setdefault("main_roots", [self.projects])
        kw.setdefault("keep_file", None)
        kw.setdefault("sizes", False)
        return inventory.build([self.ws], signals or ok_signals(), **kw)

    def by_path(self, inv):
        return {c.path: c for c in inv.checkouts}

    def cli(self, *argv, signals=None, default_lock_wait=False):
        import io
        from workspace_gc import cli
        out = io.StringIO()
        base = ["--root", self.ws, "--main-root", self.projects,
                "--keep-file", os.path.join(self.tmp, "no-keep-file"), "--no-sizes"]
        if "--lock-file" not in argv:
            base += ["--lock-file", os.path.join(self.tmp, "workspace-gc.lock")]
        if "--lock-wait" not in argv and not default_lock_wait:
            base += ["--lock-wait", "0"]   # a held lock is BUSY at once in tests
        if "--regenerable-file" not in argv:
            base += ["--regenerable-file", os.path.join(self.tmp, "no-regenerable-file")]
        if "--min-idle-hours" not in argv:
            base += ["--min-idle-hours", "0"]
        argv = list(argv)
        cmd = argv[:1] if argv and argv[0] in cli.COMMANDS else ["scan"]
        rest = argv[1:] if cmd == argv[:1] else argv
        code = cli.main(cmd + base + rest, signals=signals or ok_signals(), out=out)
        return code, out.getvalue()


__all__ = ["GitFixture", "ok_signals", "sh", "NET", "WorkRef", "SourceStatus", "Signals"]
