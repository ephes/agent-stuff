# load-recorder

Writes a process snapshot when the 1-minute load of a Mac is high, so the
cause can be seen afterwards. One POSIX shell script, system tools only.

```sh
tools/load-recorder/bin/load-recorder      # one check, threshold 64
tools/load-recorder/bin/load-recorder 0.1  # the same with another threshold
```

The LaunchAgent `de.wersdoerfer.load-recorder` (chezmoi, studio and atlas) runs it
every minute. Above the threshold it writes
`~/.local/state/load-recorder/load-<UTC time>.txt`, unless a snapshot of the
last 10 minutes exists, and keeps the 50 newest. Directory and files are
readable by the user only.

A snapshot holds the time, the load averages, the swap usage and all processes
of all users, highest CPU first: PID, parent PID, state (`R` running, `U`
uninterruptible wait, `Z` zombie), CPU percent, resident memory in KiB,
elapsed time, CPU time and program name. The name is the kernel's `ucomm`, at
most 16 characters. Arguments and paths are left out because they can hold
tokens. Resident memory does not include what macOS has compressed or swapped
out.

```sh
ls ~/.local/state/load-recorder                               # snapshots, oldest first
sort -k5,5nr ~/.local/state/load-recorder/load-<time>.txt | head  # by memory
```

Errors go to `~/Library/Logs/load-recorder.log`.

Tests: `cd tools/load-recorder && python3.14 -m unittest discover -s tests -t .`
