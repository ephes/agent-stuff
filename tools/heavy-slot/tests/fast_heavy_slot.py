"""heavy-slot as the tests start it: the real program with short intervals.

A waiter asks for a slot every two seconds and measures the load for five, so each test that lets one
wait used to last as long. Only the intervals change here. How long an entry counts as fresh and how long
older waiters come first stay as they are unless a test names ``HEAVY_SLOT_TEST_GRACE``: against the short
interval they leave more room than in the real program, so a busy host does not upset the order."""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.realpath(__file__))))

import heavy_slot as hs  # noqa: E402

hs.POLL = float(os.environ.get("HEAVY_SLOT_TEST_POLL", "0.1"))
hs.WINDOW = hs.METER.window = 0.5
hs.STATUS_WINDOW = 0.2
hs.QUEUE_GRACE = float(os.environ.get("HEAVY_SLOT_TEST_GRACE", hs.QUEUE_GRACE))

cpu_ticks, seen = hs.cpu_ticks, []


def fresh_ticks():
    """macOS answers many callers with the same reading for up to a second (2026-12-29). The real status
    measures that long; the short one here waits until the reading has changed."""
    ticks, end = cpu_ticks(), time.monotonic() + 5
    while hs.METER.window == hs.STATUS_WINDOW and [ticks] == seen and time.monotonic() < end:
        time.sleep(0.05)
        ticks = cpu_ticks()
    seen[:] = [ticks]
    return ticks


hs.cpu_ticks = fresh_ticks

if __name__ == "__main__":
    raise SystemExit(hs.main())
