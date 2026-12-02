"""Pre-start of a worker: runs as leader of its own process group, waits for the runner's "go"
(sent only after the group is registered as ``running`` in the work app), then sets the
absolute nice level and execs the worker. EOF or anything else on the pipe: exit 70, nothing ran.

usage: python3 -I trampoline.py <fd> <nice> -- <argv...>
"""
import os
import sys


def main():
    fd, nice = int(sys.argv[1]), int(sys.argv[2])
    argv = sys.argv[4:]
    data = b""
    while not data.endswith(b"\n"):
        chunk = os.read(fd, 16)
        if not chunk:
            break
        data += chunk
    os.close(fd)
    if data != b"go\n" or not argv:
        os._exit(70)
    # absolute level (as `nice -n $((5 - current))` in the old run.sh): only ever lowered in
    # priority; os.nice(0) fails on macOS once the process is already niced
    if os.getpriority(os.PRIO_PROCESS, 0) < nice:
        os.setpriority(os.PRIO_PROCESS, 0, nice)
    os.execvp(argv[0], argv)


if __name__ == "__main__":
    main()
