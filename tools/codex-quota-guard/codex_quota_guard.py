"""Refuse Codex work while the Codex subscription limit is used up.

Codex does not stop at 100 % of its weekly window when the account has paid
credits: the call simply runs and spends credits. This module asks the
logged-in Codex CLI for the account's current windows (``codex app-server``,
``account/rateLimits/read``: no thread, no turn, no model call) and, when that
fails, falls back to the newest reading in Codex's own session records
(``~/.codex/sessions``). Both are the sources of ``work usage collect-codex``.
It reports a block while a window is at or above the limit and has not reset
yet, and when the live reading failed and the newest record is not fresh.

Only the rate-limit windows and the observation time are read; no session
content, account id or credit balance is returned. Python 3 stdlib only.
"""

from __future__ import annotations

import json
import math
import os
import selectors
import shutil
import signal
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

ALLOW_ENV = "CODEX_QUOTA_ALLOW_CREDITS"
MAX_PERCENT_ENV = "CODEX_QUOTA_MAX_PERCENT"
LIVE_ENV = "CODEX_QUOTA_LIVE"
BIN_ENV = "CODEX_QUOTA_CODEX_BIN"
LIVE_TIMEOUT_S = 10.0
SOURCE_LIVE = "codex app-server"
SOURCE_SESSIONS = "session records"
#: Variables the live probe passes on when present, as codex-review-loop's
#: ``env.ALLOWED_VARS``: what Codex needs to run, authenticate over the network
#: and find its tools. Nothing else (no NODE_OPTIONS, no OPENAI_BASE_URL) reaches it.
LIVE_ALLOWED_VARS = (
    "HOME", "USER", "LOGNAME", "PATH", "SHELL", "TMPDIR", "TERM", "LANG",
    "LC_ALL", "LC_CTYPE", "LC_MESSAGES",
    "HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY", "ALL_PROXY",
    "https_proxy", "http_proxy", "no_proxy", "all_proxy",
    "SSL_CERT_FILE", "SSL_CERT_DIR", "NODE_EXTRA_CA_CERTS",
)
DEFAULT_MAX_PERCENT = 100.0
#: After a failed live reading the session records decide only while they are this fresh.
MAX_FALLBACK_AGE = timedelta(minutes=30)
MAX_SESSION_FILES = 20
MAX_RECORD_BYTES = 1024 * 1024
EXIT_OK = 0
EXIT_BLOCKED = 3
EXIT_USAGE = 2


@dataclass
class Window:
    label: str
    used_percent: float
    resets_at: datetime


@dataclass
class Status:
    blocked: bool
    message: str
    observed_at: datetime | None = None
    windows: list[Window] = field(default_factory=list)
    source: str | None = None
    live_error: str | None = None


class LiveError(Exception):
    """No live reading; the message says why and never carries account data."""


def codex_home(env=None) -> Path:
    env = os.environ if env is None else env
    return Path(env.get("CODEX_HOME") or Path.home() / ".codex").expanduser()


def _label(minutes: int) -> str:
    return {10080: "weekly", 300: "5-hour"}.get(minutes, f"{minutes}-minute")


def _timestamp(value) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed.astimezone(timezone.utc) if parsed.tzinfo else None
    except (ValueError, OverflowError):
        return None


def _window(raw, observed: datetime) -> Window | None:
    """One window as read at ``observed``. Without a reset time (not started yet, or a reading that
    lacks it) it ends at most its length later, so a full one is not dropped."""
    if not isinstance(raw, dict):
        return None
    used, minutes, resets = raw.get("used_percent"), raw.get("window_minutes"), raw.get("resets_at")
    if isinstance(used, bool) or not isinstance(used, (int, float)) or not 0 <= used < math.inf:
        return None
    if isinstance(minutes, bool) or not isinstance(minutes, int) or minutes <= 0:
        return None
    if isinstance(resets, bool) or not isinstance(resets, (int, float, type(None))):
        return None
    try:
        reset_time = datetime.fromtimestamp(
            observed.timestamp() + minutes * 60 if resets is None else resets, timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None
    return Window(_label(minutes), float(min(used, 1e6)), reset_time)


def _reading(path: Path) -> tuple[datetime, list[Window]] | None:
    """Newest event timestamp; equal-time observations keep the first record."""
    found = None
    with path.open("rb") as handle:
        while True:
            raw = handle.readline(MAX_RECORD_BYTES + 1)
            if not raw:
                break
            if len(raw) > MAX_RECORD_BYTES:
                while raw and not raw.endswith(b"\n"):
                    raw = handle.readline(MAX_RECORD_BYTES + 1)
                continue
            if b"rate_limits" not in raw:
                continue
            line = raw.decode("utf-8", errors="replace")
            if "rate_limits" not in line:
                continue
            try:
                event = json.loads(line)
            except (ValueError, RecursionError):
                continue
            if not isinstance(event, dict):
                continue
            payload = event.get("payload")
            limits = None
            for holder in (payload, event):
                if isinstance(holder, dict) and isinstance(holder.get("rate_limits"), dict):
                    limits = holder["rate_limits"]
                    break
            observed = _timestamp(event.get("timestamp"))
            if limits is None or observed is None:
                continue
            windows = [w for w in (_window(limits.get(k), observed) for k in ("primary", "secondary")) if w]
            if windows and (found is None or observed > found[0]):
                found = (observed, windows)
    return found


def latest_reading(home: Path) -> tuple[datetime, list[Window]] | None:
    """The freshest reading across the newest session records, or None."""
    stamped = []
    for path in (home / "sessions").glob("**/rollout-*.jsonl"):
        try:
            if path.is_file():
                stamped.append((path.stat().st_mtime, path.name, path))
        except OSError:
            continue
    stamped.sort(key=lambda item: (item[0], item[1]), reverse=True)
    best = None
    for _, _, path in stamped[:MAX_SESSION_FILES]:
        try:
            reading = _reading(path)
        except OSError:
            continue
        if reading and (best is None or reading[0] > best[0]):
            best = reading
    return best


def codex_executable(env) -> str | None:
    """``CODEX_QUOTA_CODEX_BIN``, else ``codex``; a bare name is looked up on the caller's PATH
    (none without a PATH)."""
    name = env.get(BIN_ENV) or "codex"
    if os.sep in name:
        return name
    return shutil.which(name, path=env.get("PATH", ""))


def _await_reply(fd: int, deadline: float):
    """The JSON message with id 2 from ``fd``; None on EOF. Raises LiveError at the deadline
    or for an oversized line. Waits with select, so a child that keeps the pipe open
    without writing cannot hold the guard past the deadline."""
    buffer = b""
    with selectors.DefaultSelector() as selector:
        selector.register(fd, selectors.EVENT_READ)
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not selector.select(remaining):
                raise LiveError("no reply")
            chunk = os.read(fd, 65536)
            if not chunk:
                return None
            buffer += chunk
            while b"\n" in buffer:
                line, buffer = buffer.split(b"\n", 1)
                try:
                    message = json.loads(line)
                except (ValueError, RecursionError):
                    continue
                if isinstance(message, dict) and message.get("id") == 2:
                    return message
            if len(buffer) > MAX_RECORD_BYTES:
                raise LiveError("codex app-server sent an oversized line")


def windows_from_live(result, now: datetime) -> list[Window]:
    """Windows of the account's ``rateLimits`` (the plan's own Codex limit), observed at ``now``."""
    limits = result.get("rateLimits") if isinstance(result, dict) else None
    if not isinstance(limits, dict):
        raise LiveError("codex app-server reported no rate limits")
    windows = []
    for key in ("primary", "secondary"):
        raw = limits.get(key)
        if not isinstance(raw, dict):
            continue
        window = _window({"used_percent": raw.get("usedPercent"), "resets_at": raw.get("resetsAt"),
                          "window_minutes": raw.get("windowDurationMins")}, now)
        if window:
            windows.append(window)
    if not windows:
        raise LiveError("codex app-server reported no usable rate-limit windows")
    return windows


def live_reading(home: Path, env=None, now: datetime | None = None,
                 timeout: float | None = None) -> tuple[datetime, list[Window]]:
    """Ask the logged-in Codex CLI (``codex app-server``, ``account/rateLimits/read``) for the
    account's current windows, with ``CODEX_HOME`` set to ``home``. No thread and no turn are
    started: no model call, no subscription use, no credits. The reading is observed when the
    reply arrives (``now`` overrides that for tests). Raises LiveError."""
    env = os.environ if env is None else env
    timeout = LIVE_TIMEOUT_S if timeout is None else timeout
    executable = codex_executable(env)
    if not executable:
        raise LiveError(f"codex CLI not found; set {BIN_ENV} or put codex on PATH")
    if not (os.path.isfile(executable) and os.access(executable, os.X_OK)):
        raise LiveError("codex app-server did not start: not an executable file")
    # Absolute, so the shell below cannot read a path such as `-x/codex` as an option; joined,
    # not normalized, so `link/../codex` still names what the file system resolves.
    if not os.path.isabs(executable):
        executable = os.path.join(os.getcwd(), executable)
    child_env = {key: env[key] for key in LIVE_ALLOWED_VARS if key in env}
    child_env["CODEX_HOME"] = str(home)
    with _Termination() as termination:
        reply = _ask(executable, child_env, time.monotonic() + timeout, timeout, termination)
    if "result" not in reply:
        error = reply.get("error")
        detail = error.get("message") if isinstance(error, dict) else None
        raise LiveError(f"codex app-server refused the rate-limit read: {str(detail or 'error')[:200]}")
    now = datetime.now(timezone.utc) if now is None else now
    return now, windows_from_live(reply["result"], now)


class _Termination:
    """While the probe runs, SIGTERM and SIGHUP (left at their default) are held: the handler
    notes the signal and kills the Codex group if one was started (``started`` kills it at once
    when the signal came first). After the cleanup the default action is restored and the signal
    delivered again, so the guard still ends by it. A caller's own handlers stay as they are."""

    def __enter__(self):
        self.saved, self.signum, self.pid = {}, None, None
        if threading.current_thread() is threading.main_thread():
            for signum in (signal.SIGTERM, signal.SIGHUP):
                if signal.getsignal(signum) == signal.SIG_DFL:
                    self.saved[signum] = signal.signal(signum, self._handle)
        return self

    def _handle(self, signum, frame):
        if self.signum is None:
            self.signum = signum
        self.kill()

    def started(self, pid: int):
        self.pid = pid
        if self.signum is not None:
            self.kill()

    def kill(self):
        if self.pid is not None:
            try:
                os.killpg(self.pid, signal.SIGKILL)
            except OSError:
                pass

    def __exit__(self, kind, exc, tb):
        for signum, handler in self.saved.items():
            signal.signal(signum, handler)
        if self.signum is not None:
            os.kill(os.getpid(), self.signum)
        return False


def _ask(executable: str, child_env: dict, deadline: float, timeout: float, termination: _Termination) -> dict:
    """The reply to ``account/rateLimits/read``. The CLI runs in its own process group, killed
    after the reply or at the deadline (``codex`` is usually a launcher whose native child shares
    its pipes). It is started through ``/bin/sh -c 'exec ...'`` so that ``Popen`` returns at once:
    an ``exec`` that blocks (macOS Gatekeeper holding a quarantined binary for a dialog) blocks
    inside the child, where the deadline reaches it."""
    requests = [
        {"id": 1, "method": "initialize", "params": {"clientInfo": {"name": "codex-quota-guard", "version": "1"}}},
        {"method": "initialized"},
        {"id": 2, "method": "account/rateLimits/read"},
    ]
    try:
        proc = subprocess.Popen(
            ["/bin/sh", "-c", 'exec "$0" app-server', executable],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            env=child_env, start_new_session=True, bufsize=0,
        )
    except (OSError, ValueError) as exc:
        detail = getattr(exc, "strerror", None) or exc.__class__.__name__
        raise LiveError(f"codex app-server did not start: {detail}") from None
    termination.started(proc.pid)
    reply = None
    try:
        # stdin stays open until the reply: app-server exits on EOF before answering.
        data = b"".join(json.dumps(r).encode() + b"\n" for r in requests)
        while data:
            data = data[os.write(proc.stdin.fileno(), data):]
        reply = _await_reply(proc.stdout.fileno(), deadline)
    except LiveError as exc:
        if str(exc) != "no reply":
            raise
        raise LiveError(f"codex app-server gave no rate-limit reply within {timeout:g}s") from None
    except OSError:
        reply = None
    finally:
        # The group before the wait: the unreaped leader keeps its group id from being reused.
        termination.kill()
        termination.pid = None  # a later signal must not reach a reused group id
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass
        for pipe in (proc.stdin, proc.stdout):
            try:
                pipe.close()
            except OSError:
                pass
    if reply is None:
        raise LiveError("codex app-server ended without a rate-limit reply")
    return reply


def _max_percent(env) -> float:
    raw = env.get(MAX_PERCENT_ENV)
    if raw in (None, ""):
        return DEFAULT_MAX_PERCENT
    try:
        value = float(raw)
    except ValueError:
        raise ValueError(f"{MAX_PERCENT_ENV} must be a number, not {raw!r}") from None
    if not 0 < value <= 100:
        raise ValueError(f"{MAX_PERCENT_ENV} must be in (0, 100], not {raw!r}")
    return value


def _fmt(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def check(home: Path | None = None, now: datetime | None = None, env=None) -> Status:
    """Return whether Codex work should be refused now: from a live reading, else (with the
    reason) from the session records. After a failed live reading a record older than
    ``MAX_FALLBACK_AGE`` proves nothing (another host may have spent the rest): refused.
    ``CODEX_QUOTA_LIVE=0`` skips the live reading; then the records decide at any age."""
    env = os.environ if env is None else env
    home = codex_home(env) if home is None else home
    max_percent = _max_percent(env)
    reading, source, live_error = None, None, None
    if env.get(LIVE_ENV) != "0":
        try:
            reading, source = live_reading(home, env, now), SOURCE_LIVE
        except LiveError as exc:
            live_error = str(exc)
    if reading is None:
        reading = latest_reading(home)
        source = SOURCE_SESSIONS if reading else None
    # Decided at the time the reading is in hand, not before the probe (up to its deadline earlier).
    now = datetime.now(timezone.utc) if now is None else now
    fallback = f" (live reading failed: {live_error})" if live_error else ""
    override = env.get(ALLOW_ENV) == "1"

    def unknown(what, *known):
        # "Codex limits unknown: <what>" up to its time is a fixed shape too (GUARD_BLOCK_RE).
        message = f"Codex limits unknown: {what}{fallback}; a Codex run now could spend paid credits."
        if override:
            return Status(False, message + f" Allowed by {ALLOW_ENV}=1.", *known, live_error=live_error)
        return Status(True, message + f" Try again when the live reading works, or set {ALLOW_ENV}=1 to"
                      " run anyway.", *known, live_error=live_error)

    if reading is None:
        if live_error and any((home / "sessions").glob("**/rollout-*.jsonl")):
            return unknown("no usable reading in the newest session records")
        return Status(False, f"no Codex rate-limit reading under {home / 'sessions'}{fallback}; not checked",
                      live_error=live_error)
    observed, windows = reading
    via = f"via {source}{fallback}"
    full = [w for w in windows if w.used_percent >= max_percent and w.resets_at > now]
    if not full:
        if live_error and abs(now - observed) > MAX_FALLBACK_AGE:
            return unknown(f"the newest reading is from {_fmt(observed)}, not from the last"
                           f" {MAX_FALLBACK_AGE.seconds // 60} minutes", observed, windows, source)
        parts = ", ".join(f"{w.label} {w.used_percent:g}%" for w in windows)
        return Status(False, f"Codex limits OK ({parts}; reading from {_fmt(observed)} {via})",
                      observed, windows, source, live_error)
    w = max(full, key=lambda item: item.resets_at)
    # The text up to the closing parenthesis is the fixed shape agent-run passes on
    # (agent_run.launch.GUARD_BLOCK_RE); the source follows it.
    message = (
        f"Codex {w.label} limit is at {w.used_percent:g}% until {_fmt(w.resets_at)} "
        f"(reading from {_fmt(observed)}) {via}; a Codex run now would spend paid credits."
    )
    if override:
        return Status(False, message + f" Allowed by {ALLOW_ENV}=1.", observed, windows, source, live_error)
    return Status(True, message + f" Set {ALLOW_ENV}=1 to run anyway.", observed, windows, source, live_error)


def main(argv=None) -> int:
    import argparse

    parser = argparse.ArgumentParser(
        prog="codex-quota-guard",
        description="Exit 3 while the Codex subscription limit is used up or unknown (Codex would spend"
                    " paid credits).",
    )
    parser.add_argument("--json", action="store_true", help="print the status as JSON")
    parser.add_argument("--quiet", action="store_true", help="print only when blocked")
    args = parser.parse_args(argv)
    try:
        status = check()
    except ValueError as exc:
        print(f"codex-quota-guard: {exc}", file=sys.stderr)
        return EXIT_USAGE
    if args.json:
        print(json.dumps({
            "blocked": status.blocked,
            "message": status.message,
            "observed_at": status.observed_at.isoformat() if status.observed_at else None,
            "source": status.source,
            "live_error": status.live_error,
            "windows": [
                {"label": w.label, "used_percent": w.used_percent, "resets_at": w.resets_at.isoformat()}
                for w in status.windows
            ],
        }))
    elif status.blocked:
        print(f"codex-quota-guard: {status.message}", file=sys.stderr)
    elif not args.quiet:
        print(f"codex-quota-guard: {status.message}")
    return EXIT_BLOCKED if status.blocked else EXIT_OK
