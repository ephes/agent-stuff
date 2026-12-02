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
    inc = nice - os.nice(0)
    if inc > 0:
        os.nice(inc)  # absolute level, also when the runner itself was started niced
    os.execvp(argv[0], argv)


if __name__ == "__main__":
    main()
