"""Stub programs for the test suites that macOS starts without a delay.

macOS examines every executable file it has not seen before when it is first started: about 120 ms on an
idle Mac against 3 ms from the second start on, and the starts of all processes wait for that together. A
test that writes its own stub pays this each time. ``write_stub`` therefore gives every stub the same
executable file, a hard link to a tiny script made once per process, which runs the text next to it."""
from __future__ import annotations

import atexit
import os
import shlex
import shutil
import tempfile
from pathlib import Path

SHELLS = ("/bin/sh", "/bin/bash")
_runners: dict[str, Path] = {}


def _runner(shell: str) -> Path:
    """The one executable for stubs in ``shell``. Read-only: a test that writes to its stub directly fails
    instead of changing all the others."""
    if shell not in _runners:
        home = Path(tempfile.mkdtemp(prefix="stub-runner-"))
        atexit.register(shutil.rmtree, home, True)
        path = home / "runner"
        path.write_text(f'#!{shell}\n. "$0.stub"\n')
        path.chmod(0o555)
        _runners[shell] = path
    return _runners[shell]


def write_stub(path: str | os.PathLike[str], text: str) -> Path:
    """Make ``path`` a program that does what a script with ``text`` (``#!`` line included) does; an earlier
    stub there is replaced. Two differences: its files ``<path>.stub`` and ``<path>.src`` belong to it and
    have to move with it, and a program that is no shell script sees ``<path>.src`` as its own name."""
    path = Path(path)
    first, _, body = text.partition("\n")
    if not first.startswith("#!"):
        raise ValueError("a stub starts with a #! line")
    interpreter = first[2:].strip()
    if interpreter in SHELLS:
        shell = interpreter
    else:
        shell = "/bin/sh"
        source = path.with_name(path.name + ".src")
        source.write_text(text, encoding="utf-8")
        body = f'exec {shlex.join(shlex.split(interpreter))} "$0.src" "$@"\n'
    path.with_name(path.name + ".stub").write_text(body, encoding="utf-8")
    path.unlink(missing_ok=True)
    os.link(_runner(shell), path)
    return path
