"""The repository most tests start from, built once per process and then copied: building it anew for each
test took five git calls."""
import atexit
import os
import shutil
import subprocess
import tempfile

_built = {}


def committed_repo(path, files, message="i"):
    """Make ``path`` (an existing directory or a new one) a repository with ``files`` in one commit."""
    key = (tuple(sorted(files.items())), message)
    if key not in _built:
        home = tempfile.mkdtemp(prefix="claude-review-template-")
        atexit.register(shutil.rmtree, home, True)
        for rel, text in files.items():
            with open(os.path.join(home, rel), "w") as fh:
                fh.write(text)
        for args in (["init", "-q"], ["config", "user.email", "t@t"], ["config", "user.name", "t"],
                     ["add", "."], ["commit", "-qm", message]):
            subprocess.run(["git", *args], cwd=home, check=True, capture_output=True)
        _built[key] = home
    shutil.copytree(_built[key], path, dirs_exist_ok=True)
