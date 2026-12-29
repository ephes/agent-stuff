"""agent-run as most tests start it: the real program with short pauses.

Its loops pause for up to two seconds between two looks at the worker or at a file. The tests add up a few
hundred of them, and nothing they check depends on the length: every time limit is measured by the clock."""
import os
import sys
import time

_sleep = time.sleep
time.sleep = lambda seconds: _sleep(min(seconds, 0.05))  # before the import: a default argument binds it

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.realpath(__file__))))

from agent_run.cli import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
