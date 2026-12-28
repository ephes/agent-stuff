"""agent-auth: long-lived agent logins of this user on this host - store, check, expiry warning.

Claude Code's interactive login (keychain item, refreshed access token) breaks without notice on
headless hosts: over ssh or from a LaunchAgent the keychain may be locked, and a refresh that fails
or races logs the account out. `claude setup-token` makes a token that lasts a year; agent-run (both
Claude pools, nested reviews through its PATH shim, the Codex workers' review relay), obs-triage and
the coord-watchdog diagnosis run read it from a file of mode 600 where one exists:

  claude-main        ~/.config/claude-main/oauth-token        (pool claude, ~/.claude)
  claude-katharina   ~/.config/claude-katharina/oauth-token   (pool claude-katharina, ~/.claude-katharina)

Commands (none ever prints, logs or passes a token on a command line):

  setup ACCOUNT [--paste] [--no-vibe]
                       the yearly command: runs `claude setup-token` on a pty of its own (the browser
                       confirmation is the only manual step), reads the token off its screen without
                       showing it, checks it and puts it everywhere this account is used: the token
                       file on this host and on the other hosts (ssh, token on stdin), this user's
                       Happy daemon (claude-main) and the vibe Happy daemon (one sudo per host:
                       `sudo -v` asks for the password as a step of its own, then `sudo -n`).
                       Ends with one line per place.
  sync [ACCOUNT ...] [--no-vibe | --only-starter]
                       the same distribution from this host's (checked) token file, for places a
                       `setup` could not reach (a host offline, a sudo skipped): token files that hold
                       it are left alone, the Happy daemons get it again (vibe: root over ssh, or one
                       sudo where root is not let in); a token created at the same time or later is
                       never overwritten.
  store ACCOUNT        read a `claude setup-token` token from stdin (hidden prompt on a terminal),
                       check it with one tiny inference call, then write the file atomically
                       (mode 600). The file's modification time is the token's creation date.
  check [--json]       whether `claude --version` answers, and one line per login: token files (mode, owner, shape, age against the token
                       lifetime), the keychain login where no token file exists, Codex's ChatGPT
                       login (~/.codex/auth.json: mode, refresh age, refused when the usage
                       collector last asked) and dates recorded with `note`.
                       Exit 0 ok, 1 a warning (expiring, keychain only), 2 broken or expired.
  note NAME [--date D] [--days N] [--remove]
                       record when a token kept elsewhere was created (vibe's Happy daemon store:
                       `vibe-claude`, ...), so `check` warns before it expires. Only dates.
  happy-store [ACCOUNT]
                       put the claude-main token into this user's own Happy Agent daemon (provider
                       `claude`, its token store) and run the daemon's inference check; records
                       `happy-claude` with the token file's date.

Python 3.9+, stdlib only.
"""

from __future__ import annotations

import argparse
import codecs
import contextlib
import datetime as dt
import fcntl
import getpass
import hashlib
import http.client
import json
import math
import os
import re
import select
import shlex
import shutil
import signal
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import time
import unicodedata
import warnings
from pathlib import Path


def home() -> Path:
    return Path(os.environ.get("HOME") or Path.home())


# account -> (token file below $HOME, Claude config dir below $HOME or None for ~/.claude);
# the same table as agent-run's launch.CLAUDE_POOLS.
ACCOUNTS = {
    "claude-main": (".config/claude-main/oauth-token", None),
    "claude-katharina": (".config/claude-katharina/oauth-token", ".claude-katharina"),
}
# Who confirms `claude setup-token` in the browser, and whether the browser may open by itself (the
# default browser is signed in to the main account; the second account signs in in a private window).
SIGN_IN = {
    "claude-main": ("Jochen's main claude.ai account", True),
    "claude-katharina": ("Katharina's claude.ai account", False),
}
# The vibe Happy daemon's Claude account per token account (ops-deploy happy_agent declares
# `claude_2`), and the names under which their dates are noted.
VIBE_ACCOUNT = {"claude-main": "claude", "claude-katharina": "claude_2"}
VIBE_NOTE = {"claude-main": "vibe-claude", "claude-katharina": "vibe-claude-2"}
HAPPY_NOTE = "happy-claude"
NOTE_ACCOUNT = {HAPPY_NOTE: "claude-main", "vibe-claude": "claude-main", "vibe-claude-2": "claude-katharina"}
# `claude setup-token` prints an OAuth token of this shape (never echoed; only matched).
TOKEN_RE = re.compile(r"sk-ant-oat01-[A-Za-z0-9_-]{20,400}")
SECRETISH = re.compile(r"sk-ant-[A-Za-z0-9_-]+|[A-Za-z0-9_-]{40,}")
NAME_RE = re.compile(r"[a-z0-9][a-z0-9@._-]{0,39}")
DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")

UTC = dt.timezone.utc  # noqa: UP017 - Python 3.9 on atlas has no datetime.UTC
OK, WARN, CRIT = "ok", "warn", "crit"
RANK = {OK: 0, WARN: 1, CRIT: 2}


def setting(name: str, default: str) -> str:
    return os.environ.get("AGENT_AUTH_" + name) or default


def int_setting(name: str, default: str) -> int:
    try:
        return int(setting(name, default))
    except ValueError:
        print(f"agent-auth: AGENT_AUTH_{name}: a whole number of days", file=sys.stderr)
        raise SystemExit(2) from None


def token_days() -> int:
    return int_setting("TOKEN_DAYS", "365")


def warn_days() -> int:
    return int_setting("WARN_DAYS", "30")


def claude_bin() -> str:
    return setting("CLAUDE_BIN", "claude")


def codex_home() -> Path:
    return Path(setting("CODEX_HOME", str(home() / ".codex"))).expanduser()


def codex_refused_file() -> Path:
    """Written by the usage collector while the account refuses the Codex login."""
    return Path(setting("CODEX_REFUSED_FILE",
                        str(home() / ".local/state/usage-collect/codex.login-refused"))).expanduser()


def dates_file() -> Path:
    return Path(setting("DATES_FILE", str(home() / ".config/agent-auth/dates.json"))).expanduser()


def happy_dir() -> Path:
    return Path(setting("HAPPY_DIR", str(home() / ".happy/agent"))).expanduser()


def this_host() -> str:
    return setting("HOST", socket.gethostname().split(".")[0].lower())


def peers() -> list[str]:
    """The other hosts where this user's agents run (ssh aliases)."""
    hosts = setting("HOSTS", "studio atlas").split()
    return [h for h in dict.fromkeys(hosts) if h != this_host()]


def vibe_ctl() -> str:
    return setting("VIBE_CTL", "/usr/local/libexec/happy-agent/happy-agent-ctl")


def starter() -> str:
    """The root-owned starter of agent-run workers as vibe (ops-deploy ``agent_run_vibe``)."""
    return setting("STARTER", "/usr/local/libexec/agent-run-vibe/agent-run-vibe")


def starter_takes_tokens() -> bool:
    """Whether this host's starter runs Claude scouts (its config, readable for everyone)."""
    try:
        return "claude-scout" in json.loads(Path(starter()).with_name("config.json").read_text())["profiles"]
    except (OSError, ValueError, KeyError, TypeError):
        return False


def fingerprint(token: str) -> str:
    """A short hash to tell two tokens apart; reveals nothing usable."""
    return hashlib.sha256(token.encode()).hexdigest()[:16]


def scrub(text: str, limit: int = 160) -> str:
    """A short, single-line text with anything token-shaped removed."""
    return SECRETISH.sub("<redacted>", " ".join(str(text).split()))[:limit]


def today() -> dt.date:
    fixed = os.environ.get("AGENT_AUTH_TODAY")
    return dt.date.fromisoformat(fixed) if fixed else dt.date.today()


def row(name: str, status: str, source: str, detail: str, expires: dt.date | None = None) -> dict:
    out = {"name": name, "status": status, "source": source, "detail": detail}
    if expires is not None:
        out["expires"] = expires.isoformat()
        out["days_left"] = (expires - today()).days
    return out


MAX_DAYS = 3660


def expiry_row(name: str, source: str, created: dt.date, days: int, what: str) -> dict:
    if not 1 <= days <= MAX_DAYS:
        return row(name, CRIT, source, f"lifetime of {days} days is outside 1..{MAX_DAYS}")
    try:
        expires = created + dt.timedelta(days=days)
    except OverflowError:
        return row(name, CRIT, source, "expiry date out of range")
    left = (expires - today()).days
    if left < 0:
        return row(name, CRIT, source, f"{what} created {created} expired on {expires}; "
                   f"create a new one ({fix_hint(name)})", expires)
    if left <= warn_days():
        return row(name, WARN, source, f"{what} created {created} expires on {expires} "
                   f"({left} days); create a new one ({fix_hint(name)})", expires)
    return row(name, OK, source, f"{what} created {created}, expires {expires} ({left} days)", expires)


# The command as it can be pasted: the tool is not on PATH, and these texts reach the owner by notification.
COMMAND = "~/projects/agent-stuff/tools/agent-auth/bin/agent-auth"


def fix_hint(name: str) -> str:
    account = name if name in ACCOUNTS else NOTE_ACCOUNT.get(name)
    if account:
        return f"`{COMMAND} setup {account}`"
    return "see tools/agent-auth/README.md"


def claude_env(account: str, token: str | None) -> dict[str, str]:
    """The environment `claude` sees for ``account``: its config dir, no foreign login or endpoint, and
    ``token`` (if given) as CLAUDE_CODE_OAUTH_TOKEN. Only ever passed to a child, never printed."""
    # No inherited key, token, base URL or provider switch (Bedrock, Vertex, ...): the token goes to
    # Anthropic's own endpoint only, and a check passes only against it.
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("ANTHROPIC_", "CLAUDE_CODE_USE_"))
           and k not in ("CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_CONFIG_DIR")}
    cfg = ACCOUNTS[account][1]
    if cfg is not None:
        env["CLAUDE_CONFIG_DIR"] = str(home() / cfg)
    if token is not None:
        env["CLAUDE_CODE_OAUTH_TOKEN"] = token
    return env


def auth_status(account: str, token: str | None = None) -> dict | None:
    """`claude auth status --json` (offline: it reports the login it would use), or None."""
    try:
        r = subprocess.run([claude_bin(), "auth", "status", "--json"], env=claude_env(account, token),
                           capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL,
                           check=False)
        data = json.loads(r.stdout)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    return data if isinstance(data, dict) else None


# ---------------------------------------------------------------- check


PROGRAM_TIMEOUT_S = 60


def check_claude_program() -> dict:
    """`claude --version`: after an update macOS can hold the first start for a confirmation on the
    screen, and until then no Claude login works here at all."""
    try:
        r = subprocess.run([claude_bin(), "--version"], env=claude_env("claude-main", None),
                           capture_output=True, timeout=PROGRAM_TIMEOUT_S, stdin=subprocess.DEVNULL,
                           check=False)
        # As agent-run judges it: any other exit status is an answer, 126 and 127 mean a failed exec.
        problem = f"exit {r.returncode}" if r.returncode < 0 or r.returncode in (126, 127) else None
    except subprocess.TimeoutExpired:
        problem = f"no answer within {PROGRAM_TIMEOUT_S} s"
    except OSError as exc:
        problem = exc.strerror or type(exc).__name__
    if problem is None:
        return row("claude-program", OK, "program", "`claude --version` answers")
    return row("claude-program", CRIT, "program",
               f"`claude --version` does not answer ({problem}): no Claude runs start on this host. After an update "
               f"macOS may wait for a confirmation on this Mac's screen; run `claude --version` there")


def file_problem(path: Path, st: os.stat_result) -> str | None:
    if not stat.S_ISREG(st.st_mode):
        return f"{path} is not a regular file"
    if st.st_uid != os.getuid():
        return f"{path} belongs to another user"
    if st.st_mode & 0o077:
        return f"{path} has mode {stat.S_IMODE(st.st_mode):o}, must be 600 (`chmod 600 {path}`)"
    return None


def check_claude(account: str) -> dict:
    path = home() / ACCOUNTS[account][0]
    try:
        st = path.lstat()
    except FileNotFoundError:
        st = None
    except OSError as exc:
        return row(account, CRIT, "token-file", f"cannot read {path}: {exc.strerror}")
    if st is not None:
        problem = file_problem(path, st)
        if problem:
            return row(account, CRIT, "token-file", problem)
        try:
            ok_shape = TOKEN_RE.fullmatch(path.read_text().strip()) is not None
        except (OSError, UnicodeDecodeError):
            ok_shape = False
        if not ok_shape:
            return row(account, CRIT, "token-file",
                       f"{path} does not hold a `claude setup-token` token; {fix_hint(account)}")
        created = dt.datetime.fromtimestamp(st.st_mtime).date()
        return expiry_row(account, "token-file", created, token_days(), "token")
    status = auth_status(account)
    if status is None:
        return row(account, CRIT, "keychain",
                   f"no token file ({path}) and `claude auth status` gave no answer")
    if status.get("loggedIn") is not True:
        return row(account, CRIT, "keychain",
                   f"no token file and not logged in here (headless runs of this account fail); "
                   f"{fix_hint(account)}")
    method = scrub(status.get("authMethod") or "?", 30)
    return row(account, WARN, "keychain",
               f"no token file; only the interactive login ({method}), which can end without "
               f"notice; {fix_hint(account)}")


def parse_time(value) -> dt.datetime | None:
    if not isinstance(value, str):
        return None
    # Python 3.9 reads 3 or 6 fraction digits only; Codex may write up to 9.
    value = re.sub(r"(\.\d{1,6})\d*", r"\1", value)
    value = re.sub(r"\.(\d{1,5})(?=\D|$)", lambda m: "." + m.group(1).ljust(6, "0"), value)
    try:
        parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))  # noqa: FURB162 - 3.9
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def check_codex() -> dict:
    path = codex_home() / "auth.json"
    try:
        st = path.lstat()
    except FileNotFoundError:
        return row("codex", CRIT, "auth.json", f"{path} missing: Codex is not logged in (`codex login`)")
    except OSError as exc:
        return row("codex", CRIT, "auth.json", f"cannot read {path}: {exc.strerror}")
    problem = file_problem(path, st)
    if problem:
        return row("codex", CRIT, "auth.json", problem)
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError, UnicodeDecodeError):
        return row("codex", CRIT, "auth.json", f"{path} is not readable JSON (`codex login`)")
    if not isinstance(data, dict):
        return row("codex", CRIT, "auth.json", f"{path} is not a login record (`codex login`)")
    tokens = data.get("tokens") if isinstance(data.get("tokens"), dict) else {}
    if data.get("OPENAI_API_KEY") or data.get("auth_mode") == "apikey":
        return row("codex", WARN, "api-key",
                   "Codex uses an API key: billed per token instead of the subscription "
                   "(`codex logout`, then `codex login`)")
    if not tokens.get("refresh_token"):
        return row("codex", CRIT, "chatgpt", "no ChatGPT refresh token in auth.json (`codex login`)")
    # The file alone cannot tell a revoked login. A login or refresh since then rewrote auth.json.
    with contextlib.suppress(OSError):
        refused = codex_refused_file().stat().st_mtime
        if refused > st.st_mtime:
            seen = dt.datetime.fromtimestamp(refused).strftime("%Y-%m-%d %H:%M")
            return row("codex", CRIT, "chatgpt",
                       f"the account refuses the ChatGPT login (HTTP 401 or logged out, last seen {seen}); "
                       f"`codex login` on this host")
    last = parse_time(data.get("last_refresh"))
    if last is None:
        return row("codex", WARN, "chatgpt", "auth.json has no readable last_refresh")
    age = (dt.datetime.now(UTC) - last).total_seconds() / 86400
    limit = float(setting("CODEX_REFRESH_WARN_DAYS", "14"))
    if age > limit:
        return row("codex", WARN, "chatgpt",
                   f"ChatGPT login last refreshed {age:.0f} days ago (Codex refreshes after about "
                   f"8 days in use): its refresh may be failing; `codex login status`, or "
                   f"`codex login` again")
    return row("codex", OK, "chatgpt", f"ChatGPT login, refreshed {age:.1f} days ago")


def read_dates() -> dict:
    path = dates_file()
    try:
        data = json.loads(path.read_text())
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, UnicodeDecodeError):
        raise SystemExit(f"agent-auth: {path} is not readable JSON")
    if not isinstance(data, dict):
        raise SystemExit(f"agent-auth: {path} is not a JSON object")
    return data


def check_noted() -> list[dict]:
    rows = []
    for name, entry in sorted(read_dates().items()):
        if not (isinstance(name, str) and NAME_RE.fullmatch(name) and isinstance(entry, dict)):
            continue
        try:
            created = dt.date.fromisoformat(entry.get("created", ""))
            days = int(entry.get("days", token_days()))
        except (TypeError, ValueError, OverflowError):
            rows.append(row(scrub(name, 40), CRIT, "noted", "unreadable entry in the dates file"))
            continue
        rows.append(expiry_row(name, "noted", created, days, "token"))
    return rows


def check_all() -> list[dict]:
    return [check_claude_program()] + [check_claude(a) for a in ACCOUNTS] + [check_codex()] + check_noted()


def cmd_check(args) -> int:
    rows = check_all()
    worst = max((RANK[r["status"]] for r in rows), default=0)
    if args.json:
        print(json.dumps({"host": socket.gethostname().split(".")[0], "rows": rows,
                          "status": [OK, WARN, CRIT][worst]}, indent=1))
    else:
        for r in rows:
            print(f"{r['name']}: {r['status']} - {r['detail']}")
    return worst


# ---------------------------------------------------------------- store


def read_token(prompt: str) -> str:
    if sys.stdin.isatty():
        # getpass falls back to an echoing prompt (with a warning) where it cannot turn echo off.
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            try:
                value = getpass.getpass(prompt)
            except getpass.GetPassWarning:
                raise SystemExit("agent-auth: cannot hide the input on this terminal; pipe the token "
                                 "in instead") from None
    else:
        value = sys.stdin.readline()
    return value.strip()


def live_check(account: str, token: str) -> tuple[bool, str]:
    """One tiny inference call with ``token``: no tools, settings, session or project."""
    work = tempfile.mkdtemp(prefix="agent-auth-")
    argv = [claude_bin(), "-p", "--model", setting("VERIFY_MODEL", "claude-haiku-5-5"),
            "--output-format", "json", "--no-session-persistence", "--tools", "",
            "--setting-sources", "", "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}']
    try:
        r = subprocess.run(argv, input="Reply with the single word OK.", env=claude_env(account, token),
                           capture_output=True, text=True, timeout=180, cwd=work, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"claude did not run: {type(exc).__name__}"
    finally:
        shutil.rmtree(work, ignore_errors=True)
    try:
        data = json.loads(r.stdout)
    except ValueError:
        data = {}
    if r.returncode == 0 and isinstance(data, dict) and data.get("is_error") is False:
        return True, "inference check passed"
    if isinstance(data, dict) and data.get("api_error_status") == 429:
        # The API knew the login and refused only the amount: an account at its limit has a good token.
        return True, "token accepted; the account is at its usage limit"
    reason = (data.get("result") if isinstance(data, dict) else None) or r.stderr or r.stdout
    return False, f"inference check failed (exit {r.returncode}): {scrub(reason or '-')}"


def write_private(path: Path, text: str, mtime: float | None = None) -> None:
    """Atomic write of a mode-600 file (dated ``mtime`` before it appears); the directory is created
    with mode 700."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix="." + path.name + ".")
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        if mtime is not None:
            os.utime(tmp, (mtime, mtime))
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def cmd_store(args) -> int:
    expires = today() + dt.timedelta(days=token_days())  # a bad setting stops before anything is read
    token = read_token(f"Token from `claude setup-token` for {args.account} (hidden): ")
    if not TOKEN_RE.fullmatch(token):
        print("agent-auth: that does not look like a `claude setup-token` token (sk-ant-oat01-...);"
              " nothing written", file=sys.stderr)
        return 2
    if not args.no_verify:
        ok, why = live_check(args.account, token)
        if not ok:
            print(f"agent-auth: {args.account}: {why}; nothing written", file=sys.stderr)
            return 1
        print(f"{args.account}: {why}")
    path = home() / ACCOUNTS[args.account][0]
    with token_lock(args.account):
        write_private(path, token + "\n", mtime=time.time())
    print(f"{args.account}: token stored in {path} (mode 600); expected to expire about {expires}")
    status = auth_status(args.account, token)
    if not (status and status.get("loggedIn") is True):
        print(f"agent-auth: {args.account}: `claude auth status` does not report a login with the "
              "stored token", file=sys.stderr)
        return 1
    return 0


# ---------------------------------------------------------------- note


# The lock file holds the PID of the run that holds the lock, in a record of fixed width (written
# over in place, never truncated, so a reader sees an old or a new record, not an empty one) that the
# holder blanks before it lets go.
PID_RECORD = 24


def _pid_record(pid: int | None) -> bytes:
    return (str(pid) if pid else "").ljust(PID_RECORD - 1).encode() + b"\n"


def _lock_holder(fd: int) -> str:
    """The PID the lock file names, when that process is alive; else ""."""
    try:
        text = os.pread(fd, PID_RECORD, 0).decode("ascii", "replace").strip()
        if not text.isdigit() or int(text) <= 0:
            return ""
        os.kill(int(text), 0)
    except ProcessLookupError:
        return ""
    except PermissionError:  # alive, another user's
        pass
    except (OSError, ValueError, OverflowError):
        return ""
    return text


@contextlib.contextmanager
def visible_flock(path: Path, what: str):
    """An exclusive flock on ``path``. When another process holds it, say so at once (stderr), with
    the holder's PID where the lock file names a live one, and then wait."""
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            pid = _lock_holder(fd)
            holder = f" (PID {pid})" if pid else ""
            print(f"agent-auth: waiting for a running agent-auth{holder} that holds {what}; "
                  "it goes on when that one ends", file=sys.stderr, flush=True)
            fcntl.flock(fd, fcntl.LOCK_EX)
            print(f"agent-auth: {what} is free, going on", file=sys.stderr, flush=True)
        with contextlib.suppress(OSError):
            os.pwrite(fd, _pid_record(os.getpid()), 0)
        try:
            yield
        finally:
            with contextlib.suppress(OSError):
                os.pwrite(fd, _pid_record(None), 0)
    finally:
        os.close(fd)


@contextlib.contextmanager
def dates_lock():
    """Read-modify-write of the dates file, shared by both accounts."""
    path = dates_file()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with visible_flock(path.with_name(path.name + ".lock"), f"the lock of {path}"):
        yield


def note_date(name: str, created: dt.date, fp: str | None = None, days: int | None = None,
              ts: float | None = None) -> None:
    with dates_lock():
        _note_date(name, created, fp, days, ts)


def _note_date(name: str, created: dt.date, fp: str | None, days: int | None, ts: float | None) -> None:
    data = read_dates()
    entry = {"created": created.isoformat(), "days": token_days() if days is None else days}
    if fp:
        entry["fp"] = fp
    if ts is not None:
        entry["ts"] = ts
    data[name] = entry
    write_private(dates_file(), json.dumps(data, indent=1, sort_keys=True) + "\n")


def noted(name: str) -> dict:
    try:
        entry = read_dates().get(name)
    except SystemExit:
        return {}
    return entry if isinstance(entry, dict) else {}


def cmd_note(args) -> int:
    if not NAME_RE.fullmatch(args.name) or args.name in ACCOUNTS or args.name == "codex":
        print("agent-auth: NAME: lower-case letters, digits and @._- (not a token-file account)",
              file=sys.stderr)
        return 2
    if args.fingerprint and not re.fullmatch(r"[0-9a-f]{16}", args.fingerprint):
        print("agent-auth: --fingerprint: 16 hex digits", file=sys.stderr)
        return 2
    if args.timestamp is not None and not 0 < args.timestamp < 1e11:
        print("agent-auth: --timestamp: seconds since 1970", file=sys.stderr)
        return 2
    if args.remove:
        with dates_lock():
            data = read_dates()
            data.pop(args.name, None)
            write_private(dates_file(), json.dumps(data, indent=1, sort_keys=True) + "\n")
        print(f"{args.name}: removed")
        return 0
    try:
        if args.date and not DATE_RE.fullmatch(args.date):
            raise ValueError
        created = dt.date.fromisoformat(args.date) if args.date else today()
    except ValueError:
        print("agent-auth: --date: YYYY-MM-DD", file=sys.stderr)
        return 2
    days = token_days() if args.days is None else args.days
    if not 1 <= days <= MAX_DAYS:
        print(f"agent-auth: lifetime (--days or AGENT_AUTH_TOKEN_DAYS): 1..{MAX_DAYS}", file=sys.stderr)
        return 2
    note_date(args.name, created, args.fingerprint, days, args.timestamp)
    print(f"{args.name}: recorded {created.isoformat()}")
    return 0


# ---------------------------------------------------------------- happy-store


class UnixConnection(http.client.HTTPConnection):
    def __init__(self, path: str, timeout: float = 60):
        super().__init__("localhost", timeout=timeout)
        self.socket_path = path

    def connect(self):
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        sock.connect(self.socket_path)
        self.sock = sock


def happy_api(method: str, path: str, body: dict | None = None, timeout: float = 60):
    base = happy_dir()
    key = (base / "token").read_text().strip()
    conn = UnixConnection(str(base / "server.sock"), timeout=timeout)
    headers = {"Authorization": "Bearer " + key}
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    try:
        conn.request(method, path, body=data, headers=headers)
        response = conn.getresponse()
        raw = response.read()
    finally:
        conn.close()
    try:
        parsed = json.loads(raw) if raw else {}
    except ValueError:
        parsed = {}
    return response.status, parsed if isinstance(parsed, dict) else {}


def happy_put(provider: str, token: str) -> tuple[bool, str]:
    """Put ``token`` into this user's Happy daemon and run its inference check."""
    try:
        status, body = happy_api("PUT", f"/v0/providers/{provider}/token", {"token": token})
        if status != 200:
            return False, f"Happy daemon refused the token: HTTP {status} {scrub(body.get('code') or '', 40)}"
        status, body = happy_api("POST", f"/v0/providers/{provider}/verify", {"level": "inference"},
                                 timeout=180)
    except (OSError, http.client.HTTPException) as exc:
        return False, (f"Happy daemon not reachable ({type(exc).__name__}); is Happy Agent running "
                       "as this user?")
    outcome = scrub(body.get("status") or "", 20) if status == 200 else f"HTTP {status}"
    return outcome == "passed", f"token saved for provider {provider}; verify {provider}: {outcome}"


def cmd_happy_store(args) -> int:
    if not re.fullmatch(r"[a-z0-9_-]{1,32}", args.provider):
        print("agent-auth: provider: [a-z0-9_-]", file=sys.stderr)
        return 2
    path = home() / ACCOUNTS["claude-main"][0]
    row_ = check_claude("claude-main")
    if row_["source"] != "token-file" or row_["status"] == CRIT:
        print(f"agent-auth: claude-main token file not usable: {row_['detail']}", file=sys.stderr)
        return 2
    with token_lock("claude-main"):
        token, stamp = token_from_file("claude-main")
        if token is None:
            print(f"agent-auth: {path} changed meanwhile; run happy-store again", file=sys.stderr)
            return 1
        ok, detail = happy_put(args.provider, token)
        print(f"happy: {detail}")
        if ok and args.provider == "claude":
            note_date(HAPPY_NOTE, day_of(stamp), fingerprint(token), ts=stamp)
    return 0 if ok else 1


# ---------------------------------------------------------------- screen


ALARM_RE = re.compile(r"sk-ant|OAuth token \(|token created")
TOKEN_CHARS = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-")


class Screen:
    """Just enough of a terminal to read what `claude setup-token` draws.

    Its renderer only rewrites the cells that change, so the token is not one run of characters in
    the output stream; it is one on the screen. Text, cursor moves and erases are followed; colours,
    modes, queries and OSC strings are skipped.
    """

    def __init__(self, cols: int, rows: int):
        self.cols, self.rows = max(cols, 2), max(rows, 2)
        self.lines: list[list[str]] = [[]]
        self.top = self.y = self.x = 0
        self.saved = (0, 0)
        self.state, self.seq = "text", ""
        self.decoder = codecs.getincrementaldecoder("utf-8")("replace")
        self.alarm = False  # sticky: the token screen began, even if it was erased within one read
        self.seen: set[str] = set()  # token-shaped runs on screen since the alarm, kept across erases

    def resize(self, cols: int, rows: int) -> None:
        self.cols, self.rows = max(cols, 2), max(rows, 2)
        self.x = min(self.x, self.cols - 1)

    def feed(self, data: bytes) -> None:
        for ch in self.decoder.decode(data):
            self._char(ch)
        self._harvest()

    def _harvest(self) -> None:
        if self.alarm:
            self.seen |= self.tokens()

    def text(self) -> list[str]:
        return ["".join(line).rstrip() for line in self.lines]

    def tokens(self) -> set[str]:
        found = set()
        for line in self.text():
            for m in re.finditer(r"sk-ant-oat01-[A-Za-z0-9_-]+", line):
                if TOKEN_RE.fullmatch(m.group()):
                    found.add(m.group())
        return found

    def shows_token(self) -> bool:
        """The token screen has begun (or a token-shaped prefix was drawn) since this screen started;
        checked at every drawn character, so a draw and an erase within one read are caught too."""
        return self.alarm

    def _line(self, y: int) -> list[str]:
        while len(self.lines) <= y:
            self.lines.append([])
        return self.lines[y]

    def _lf(self) -> None:
        self.y += 1
        if self.y >= self.top + self.rows:
            self.top = self.y - self.rows + 1
        self._line(self.y)

    def _put(self, ch: str) -> None:
        if unicodedata.combining(ch):
            return
        width = 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
        if self.x + width > self.cols:
            self.x = 0
            self._lf()
        line = self._line(self.y)
        while len(line) < self.x + width:
            line.append(" ")
        line[self.x] = ch
        if width == 2:
            line[self.x + 1] = ""
        if not self.alarm:
            window = "".join(line[max(0, self.x - 14):self.x + 15])
            self.alarm = ALARM_RE.search(window) is not None
        elif ch not in TOKEN_CHARS and line[self.x - 1:self.x] and line[self.x - 1] in TOKEN_CHARS:
            self._harvest()  # a cell after a token-shaped run is overwritten: keep the run as it stood
        self.x += width

    def _char(self, ch: str) -> None:
        state = self.state
        if state == "text":
            if ch == "\x1b":
                self.state = "esc"
            elif ch == "\r":
                self.x = 0
            elif ch in "\n\x0b\x0c":
                self._lf()
            elif ch == "\b":
                self.x = max(0, self.x - 1)
            elif ch == "\t":
                self.x = min(self.cols - 1, (self.x // 8 + 1) * 8)
            elif ch >= " " and ch != "\x7f":
                self._put(ch)
        elif state == "esc":
            self.state = "text"
            if ch == "[":
                self.state, self.seq = "csi", ""
            elif ch in "]PX^_":
                self.state = "string"
            elif ch in "()*+#%":
                self.state = "esc1"
            elif ch == "7":
                self.saved = (self.y - self.top, self.x)
            elif ch == "8":
                self.y = self.top + min(self.saved[0], self.rows - 1)
                self.x = min(self.saved[1], self.cols - 1)
                self._line(self.y)
            elif ch == "M":
                self.y = max(self.top, self.y - 1)
            elif ch == "c":
                self._harvest()
                self.lines, self.top, self.y, self.x = [[]], 0, 0, 0
        elif state == "esc1":
            self.state = "text"
        elif state == "string":  # OSC, DCS, ...: up to BEL or ESC backslash
            if ch == "\x07":
                self.state = "text"
            elif ch == "\x1b":
                self.state = "string-esc"
        elif state == "string-esc":
            self.state = "text"
            if ch != "\\":
                self._char("\x1b")
                self._char(ch)
        elif state == "csi":
            if "\x40" <= ch <= "\x7e":
                self.state = "text"
                self._csi(self.seq, ch)
            elif ch == "\x1b":
                self.state = "esc"
            elif len(self.seq) < 64:
                self.seq += ch

    def _csi(self, params: str, final: str) -> None:
        if params[:1] in ("?", "<", ">", "="):  # modes, keyboard protocols, queries
            return
        if final in "JKXPLM@":  # about to erase or move cells: keep what the token screen showed
            self._harvest()
        nums = []
        for part in params.split(";") if params else []:
            nums.append(int(part) if part.isdigit() else 0)
        n = nums[0] if nums and nums[0] > 0 else 1
        line = self._line(self.y)
        if final == "A":
            self.y = max(self.top, self.y - n)
        elif final == "B":
            self.y = min(self.top + self.rows - 1, self.y + n)
        elif final == "C":
            self.x = min(self.cols - 1, self.x + n)
        elif final == "D":
            self.x = max(0, self.x - n)
        elif final == "E":
            self.y, self.x = min(self.top + self.rows - 1, self.y + n), 0
        elif final == "F":
            self.y, self.x = max(self.top, self.y - n), 0
        elif final in "G`":
            self.x = min(self.cols, n) - 1
        elif final in "Hf":
            row = nums[0] if nums and nums[0] > 0 else 1
            col = nums[1] if len(nums) > 1 and nums[1] > 0 else 1
            self.y = self.top + min(row, self.rows) - 1
            self.x = min(col, self.cols) - 1
        elif final == "d":
            self.y = self.top + min(n, self.rows) - 1
        elif final == "J":
            mode = nums[0] if nums else 0
            if mode == 0:
                del line[self.x:]
                for y in range(self.y + 1, len(self.lines)):
                    self.lines[y] = []
            elif mode == 1:
                for y in range(self.top, self.y):
                    self.lines[y] = []
                line[:self.x + 1] = [" "] * min(len(line), self.x + 1)
            else:
                for y in range(0 if mode == 3 else self.top, len(self.lines)):
                    self.lines[y] = []
        elif final == "K":
            mode = nums[0] if nums else 0
            if mode == 0:
                del line[self.x:]
            elif mode == 1:
                line[:self.x + 1] = [" "] * min(len(line), self.x + 1)
            else:
                line.clear()
        elif final == "X":
            for i in range(self.x, min(len(line), self.x + n)):
                line[i] = " "
        elif final == "P":
            del line[self.x:self.x + n]
        elif final == "@":
            line[self.x:self.x] = [" "] * n if self.x <= len(line) else []
        if final in "P@" and not self.alarm:  # shifted cells can join into a marker
            self.alarm = ALARM_RE.search("".join(line)) is not None
        elif final == "L":
            for _ in range(n):
                self.lines.insert(self.y, [])
        elif final == "M":
            del self.lines[self.y:self.y + n]
        self._line(self.y)


# ---------------------------------------------------------------- setup-token on a pty

# The child's terminal is at least this wide, so the token (about 108 characters) is never wrapped.
WIDE = 240
# Modes the setup-token screen may switch on; restored when its own exit sequence is not shown.
TERMINAL_RESET = ("\x1b[0m\x1b[?25h\x1b[?2004l\x1b[?1004l\x1b[?2031l\x1b[?1000l\x1b[?1002l"
                  "\x1b[?1003l\x1b[?1006l\x1b[?1049l")


def write_all(fd: int, data: bytes) -> None:
    while data:
        try:
            done = os.write(fd, data)
        except InterruptedError:
            continue
        except BlockingIOError:
            select.select([], [fd], [], 1)
            continue
        data = data[done:]


def stop_child(pid: int) -> int | None:
    """End the setup-token child (by its PID) and reap it; its exit status, or None."""
    for sig, wait in ((None, 1.0), (signal.SIGTERM, 3.0), (signal.SIGKILL, 3.0)):
        if sig is not None:
            try:
                os.kill(pid, sig)
            except ProcessLookupError:
                pass
        end = time.monotonic() + wait
        while True:
            try:
                done, status = os.waitpid(pid, os.WNOHANG)
            except ChildProcessError:
                return None
            if done:
                return os.waitstatus_to_exitcode(status) if hasattr(os, "waitstatus_to_exitcode") else status
            if time.monotonic() >= end:
                break
            time.sleep(0.05)
    return None


def capture_setup_token(account: str, user_in: int = 0, user_out: int = 1) -> tuple[str | None, str]:
    """Run `claude setup-token` on a pty of its own, the user's terminal relayed to it, until the
    token screen begins; from then on nothing more reaches the user's terminal, and the token is
    read off the emulated screen. Returns (token or None, reason)."""
    import pty
    import termios
    import tty

    try:
        quiet = float(setting("SETUP_QUIET", "2"))
        limit = float(setting("SETUP_TIMEOUT", "900"))
        if not (0 < quiet <= 60 and 0 < limit <= 7200):  # also refuses nan and inf
            raise ValueError
    except ValueError:
        return None, ("AGENT_AUTH_SETUP_QUIET (above 0, at most 60) and AGENT_AUTH_SETUP_TIMEOUT "
                      "(above 0, at most 7200): seconds")
    env = claude_env(account, None)
    env.setdefault("TERM", "xterm-256color")
    if not SIGN_IN[account][1]:
        env["BROWSER"] = "/usr/bin/true"  # no automatic browser: the private window is the user's
    try:
        size = os.get_terminal_size(user_out)
        cols, rows = size.columns, size.lines
    except OSError:
        cols, rows = 100, 30
    screen = Screen(max(cols, WIDE), rows)
    argv = [claude_bin(), "setup-token"]
    pid, master = pty.fork()
    if pid == 0:  # child
        try:
            fcntl.ioctl(0, termios.TIOCSWINSZ, struct.pack("HHHH", rows, max(cols, WIDE), 0, 0))
            os.execvpe(argv[0], argv, env)
        finally:
            os._exit(127)
    saved = old_winch = None
    resized: list[int] = []
    deadline = time.monotonic() + limit
    hidden, in_open, last, pushes, other_keys = False, True, time.monotonic(), 0, False
    reset = (TERMINAL_RESET + "\r\n").encode()
    reason = "`claude setup-token` ended without showing a token"
    try:
        if os.isatty(user_in):
            saved = termios.tcgetattr(user_in)
            tty.setraw(user_in)
        try:
            old_winch = signal.signal(signal.SIGWINCH, lambda *_: resized.append(1))
        except ValueError:  # not the main thread
            old_winch = None
        while True:
            now = time.monotonic()
            if now > deadline:
                reason = "`claude setup-token` did not finish in time"
                break
            if hidden and screen.seen and now - last > quiet:
                break
            if resized:
                resized.clear()
                try:
                    size = os.get_terminal_size(user_out)
                    fcntl.ioctl(master, termios.TIOCSWINSZ,
                                struct.pack("HHHH", size.lines, max(size.columns, WIDE), 0, 0))
                    screen.resize(max(size.columns, WIDE), size.lines)
                except OSError:
                    pass
            fds = [master] + ([user_in] if in_open else [])
            try:
                ready, _, _ = select.select(fds, [], [], 0.2)
            except InterruptedError:
                continue
            if master in ready:
                try:
                    data = os.read(master, 65536)
                except OSError:
                    data = b""
                if not data:
                    break
                last = time.monotonic()
                screen.feed(data)
                if b"sk-ant" in data:
                    screen.alarm = True
                    screen.seen |= screen.tokens()
                if not hidden and screen.shows_token():
                    hidden = True
                    write_all(user_out, reset)
                if not hidden:
                    pushes += len(re.findall(rb"\x1b\[>\d*u", data)) - len(re.findall(rb"\x1b\[<\d*u", data))
                    other_keys = other_keys or b"\x1b[>4;" in data
                    reset = (TERMINAL_RESET + "\x1b[<u" * max(0, min(pushes, 8))
                             + ("\x1b[>4m" if other_keys else "") + "\r\n").encode()
                    write_all(user_out, data)
            if in_open and user_in in ready:
                try:
                    data = os.read(user_in, 4096)
                except OSError:
                    data = b""
                if not data:
                    in_open = False
                elif not hidden:
                    write_all(master, data)
    finally:
        code = stop_child(pid)
        os.close(master)
        if not hidden:  # a child ended early may not have restored the modes it switched on
            write_all(user_out, reset)
        if saved is not None:
            termios.tcsetattr(user_in, termios.TCSADRAIN, saved)
        if old_winch is not None:
            signal.signal(signal.SIGWINCH, old_winch)
    found = screen.tokens()
    # One token on the final screen: it, or a longer run seen earlier that it begins (its end was cut).
    # None there (cleared at exit): the longest run seen, when every other is a part of it. Runs seen
    # mid-redraw that fit neither are ignored.
    if len(found) == 1:
        final = next(iter(found))
        found = {max((t for t in screen.seen | found if t.startswith(final)), key=len)}
    elif not found and screen.seen:
        longest = max(screen.seen, key=len)
        found = {longest} if all(longest.startswith(t) for t in screen.seen) else set(screen.seen)
    if len(found) == 1:
        return found.pop(), "token read"
    if len(found) > 1:
        return None, "more than one token-shaped string on the setup-token screen"
    if code not in (None, 0):
        reason += f" (exit {code})"
    if hidden:  # what the hidden screen said, without anything token-shaped
        shown = [scrub(line, 200) for line in screen.text() if line.strip()][-8:]
        reason += "; its last lines:\n  " + "\n  ".join(shown)
    return None, reason


# ---------------------------------------------------------------- the places of one token


def place(host: str, target: str, status: str, detail: str = "") -> dict:
    return {"host": host, "target": target, "status": status, "detail": scrub(detail, 300)}


def token_from_file(account: str) -> tuple[str | None, float]:
    """The token and its creation time, both through one descriptor."""
    path = home() / ACCOUNTS[account][0]
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)  # a FIFO must not hang
    except OSError:
        return None, 0.0
    try:
        st = os.fstat(fd)
        if file_problem(path, st):
            return None, 0.0
        with os.fdopen(os.dup(fd)) as fh:
            token = fh.read().strip()
    except (OSError, UnicodeDecodeError):
        return None, 0.0
    finally:
        os.close(fd)
    return (token if TOKEN_RE.fullmatch(token) else None), st.st_mtime


def day_of(ts: float) -> dt.date:
    return dt.datetime.fromtimestamp(ts).date()


def put_token_file(account: str, token: str, created: float, force: bool) -> dict:
    """This user's token file on this host: checked with one inference call, written, dated."""
    with token_lock(account):
        return _put_token_file(account, token, created, force)


def _put_token_file(account: str, token: str, created: float, force: bool) -> dict:
    host, user, path = this_host(), getpass.getuser(), home() / ACCOUNTS[account][0]
    if not force:
        held, held_created = token_from_file(account)
        if held == token:
            return place(host, user, "unchanged", f"{path} holds this token")
        if held is not None and held_created >= created:  # a later (or equally old) other token stays
            return place(host, user, "newer", f"{path} holds a newer token; run `{COMMAND} sync` on {host}")
    ok, why = live_check(account, token)
    if not ok:
        return place(host, user, "missing", why)
    write_private(path, token + "\n", mtime=created)
    status = auth_status(account, token)
    if not (status and status.get("loggedIn") is True):
        return place(host, user, "missing", "stored, but `claude auth status` reports no login with it")
    expires = day_of(created) + dt.timedelta(days=token_days())
    return place(host, user, "ok", f"{path}, expires about {expires}")


@contextlib.contextmanager
def token_lock(account: str):
    """One writer per account and host: every step that reads, compares or places this account's
    token here (file, Happy, vibe, the dates file) runs under it. Re-entrant within a process."""
    if _LOCKS.get(account):
        _LOCKS[account] += 1
        try:
            yield
        finally:
            _LOCKS[account] -= 1
        return
    lock = home() / ACCOUNTS[account][0]
    lock = lock.with_name(lock.name + ".lock")
    lock.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with visible_flock(lock, f"the {account} lock ({lock})"):
        _LOCKS[account] = 1
        try:
            yield
        finally:
            _LOCKS[account] = 0


_LOCKS: dict[str, int] = {}


def noted_newer(name: str, token: str, created: float) -> bool:
    """The dates file says the daemon got another token at the same time or later than ``created``
    (an entry without a timestamp: on the same day or later)."""
    entry = noted(name)
    if not entry or entry.get("fp") == fingerprint(token):
        return False
    ts = entry.get("ts")
    if isinstance(ts, (int, float)):
        return ts >= created
    return str(entry.get("created", "")) >= day_of(created).isoformat()


def record(name: str, token: str, created: float) -> str:
    """Note a daemon's token date here; an error text, or "" when it was written."""
    try:
        note_date(name, day_of(created), fingerprint(token), ts=created)
    except (OSError, SystemExit) as exc:
        return f"its date was not recorded ({scrub(str(exc) or type(exc).__name__, 80)})"
    return ""


def put_happy(account: str, token: str, created: float, force: bool) -> dict | None:
    """This user's own Happy daemon (main account only), where one runs on this host. Put again on
    every sync (cheap, and it restores a daemon whose store was reset), unless it holds a newer token."""
    if account != "claude-main" or not (happy_dir() / "server.sock").exists():
        return None
    with token_lock(account):
        return _put_happy(token, created, force)


def _put_happy(token: str, created: float, force: bool) -> dict:
    host = this_host()
    if not force and noted_newer(HAPPY_NOTE, token, created):
        return place(host, "happy", "newer", f"the Happy daemon holds a newer token; `{COMMAND} sync` on {host}")
    ok, detail = happy_put("claude", token)
    problem = record(HAPPY_NOTE, token, created) if ok else ""
    if problem:
        return place(host, "happy", "missing", f"{detail}; {problem}")
    return place(host, "happy", "ok" if ok else "missing", detail)


def vibe_state(account: str, token: str, created: float, force: bool) -> str:
    """absent (no vibe daemon here), newer (sync only) or needed. A daemon that got this token
    before is put again: its store may have been reset since."""
    if not os.path.exists(vibe_ctl()):
        return "absent"
    if not force and noted_newer(VIBE_NOTE[account], token, created):
        return "newer"
    return "needed"


def sudo_bin() -> str:
    return setting("SUDO", "sudo")


def run_interactive(argv: list[str], **kwargs) -> int:
    """A command that may ask for a password on the terminal; Ctrl-C ends only it."""
    try:
        return subprocess.run(argv, check=False, **kwargs).returncode
    except KeyboardInterrupt:
        return 130
    except OSError:
        return 127


# sudo's own prompt (it reads the password from the terminal, echo off), so that it cannot be
# mistaken for anything else on the screen. Double quotes only: the remote login shell may be fish.
SUDO_PROMPT = "[sudo] password for %u on %h (input hidden): "
# Exit codes of the remote sudo step: `sudo -v` did not confirm the password; the token file there
# no longer holds the token this run places (and records); no terminal there to ask on.
SUDO_REFUSED, TOKEN_CHANGED, NO_TTY = 90, 91, 92


def terminal() -> int | None:
    """This process's terminal (where sudo asks), opened without becoming its controller; None
    without one: sudo then could not ask, and a refused sudo mails the owner."""
    try:
        return os.open(setting("TTY", "/dev/tty"), os.O_RDWR | os.O_NOCTTY)
    except OSError:
        return None


def drop_typeahead(fd: int) -> bool:
    """Discard what was typed on the terminal before the password prompt: sudo would read it as the
    password. True when a whole line (a password typed early, with Enter) was waiting."""
    import termios

    try:
        waiting = bool(select.select([fd], [], [], 0)[0])
        termios.tcflush(fd, termios.TCIFLUSH)
    except (OSError, ValueError, termios.error):
        return False
    return waiting


def sudo_ready(host: str, account: str) -> tuple[bool, str]:
    """Before a sudo step: a terminal to ask on, typed-ahead input gone, and a line that says the
    password prompt comes now. (False, reason) without a terminal."""
    fd = terminal()
    if fd is None:
        return False, (f"sudo on {host} needs a terminal to ask for the password; "
                       f"later: `{COMMAND} sync {account}` in a terminal")
    try:
        early = drop_typeahead(fd)
    finally:
        os.close(fd)
    if early:
        print(f"{host}: input typed before the password prompt was discarded", flush=True)
    print(f"{host}: no root login over ssh; sudo now asks for your password on {host} "
          "(input hidden, type it at the prompt)", flush=True)
    return True, ""


def sudo_validate() -> int:
    """The password step of its own: `sudo -v` on the terminal, stdin not redirected, so sudo's
    prompt hides what is typed. The control tool then runs with `sudo -n`, which never asks."""
    return run_interactive([sudo_bin(), "-v", "-p", SUDO_PROMPT])


def put_vibe(host: str, account: str, token: str, created: float, user_home: str) -> dict:
    """The vibe Happy daemon on ``host``: happy-agent-ctl gets the token on stdin.

    As root over ssh where the host lets the owner's key in (studio; no password), otherwise with one
    sudo (here) or one sudo over ``ssh -t`` (another host; ctl then reads this user's token file
    there): either asks for the password once, as a step of its own (`sudo -v`), before the control
    tool runs with `sudo -n`. Here the token lock is not held while the password is typed."""
    vibe_account = VIBE_ACCOUNT[account]
    here = host == this_host()
    print(f"{host}: vibe's Happy daemon, account {vibe_account}", flush=True)
    with token_lock(account) if here else contextlib.nullcontext():
        if here and token_from_file(account)[0] != token:
            return vibe_changed(host)
        rc = run_interactive([*ssh_base(), f"root@{host}", vibe_ctl_command(vibe_account)],
                             input=token + "\n", text=True)
        if rc != 255:
            return _vibe_done(host, account, token, created, rc)
    # No root login with the key: one sudo instead.
    ready, why = sudo_ready(host, account)
    if not ready:
        return place(host, "vibe", "missing", why)
    if not here:
        return _vibe_over_ssh(host, account, token, created, user_home)
    rc = sudo_validate()
    if rc != 0:
        return _vibe_done(host, account, token, created, rc, refused=True)
    with token_lock(account):  # only while the token file still holds this token
        if token_from_file(account)[0] != token:
            return vibe_changed(host)
        rc = run_interactive([sudo_bin(), "-n", vibe_ctl(), "claude-token", vibe_account],
                             input=token + "\n", text=True)
        return _vibe_done(host, account, token, created, rc)


def remote_sudo_script(account: str, token: str, user_home: str) -> str:
    """The sh script of the sudo step on another host, run over ``ssh -t``: no sudo without a
    terminal there, the password step, then the token from this user's token file there, but only
    when it is the token this run places (its SHA-256; the token itself never is on a command line:
    printf and echo are builtins; no backslash, which fish reads inside single quotes), on stdin
    of `sudo -n happy-agent-ctl claude-token ACCOUNT`."""
    token_path = shlex.quote(str(Path(user_home) / ACCOUNTS[account][0]))
    sudo = shlex.quote(sudo_bin())
    digest = hashlib.sha256(token.encode()).hexdigest()
    return (f"[ -t 0 ] || exit {NO_TTY}; "
            f"{sudo} -v -p {shlex.quote(SUDO_PROMPT)} || exit {SUDO_REFUSED}; "
            f't=$(tr -d "[:space:]" < {token_path}) || exit {TOKEN_CHANGED}; '
            f'[ "$(printf "%s" "$t" | {{ shasum -a 256 2>/dev/null || sha256sum; }} | cut -c1-64)" = {digest} ]'
            f" || exit {TOKEN_CHANGED}; "
            f'echo "$t" | {sudo} -n {vibe_ctl_command(VIBE_ACCOUNT[account])}')


def _vibe_over_ssh(host: str, account: str, token: str, created: float, user_home: str) -> dict:
    fd = terminal()
    if fd is None:
        return place(host, "vibe", "missing", f"sudo on {host} needs a terminal to ask for the password; "
                     f"later: `{COMMAND} sync {account}` in a terminal")
    try:  # ssh -t gets a pty there only when its stdin is a terminal (`setup --paste` reads a pipe)
        rc = run_interactive([*ssh_base(tty=True), host,
                              "sh -c " + shlex.quote(remote_sudo_script(account, token, user_home))], stdin=fd)
    finally:
        os.close(fd)
    if rc == NO_TTY:
        return place(host, "vibe", "missing", f"no terminal on {host} for sudo; later: `{COMMAND} sync {account}`")
    if rc == TOKEN_CHANGED:
        return place(host, "vibe", "newer", f"the token file on {host} changed meanwhile; "
                     f"`{COMMAND} sync` on {host}")
    return _vibe_done(host, account, token, created, rc, refused=rc == SUDO_REFUSED)


def vibe_ctl_command(vibe_account: str) -> str:
    return f"{shlex.quote(vibe_ctl())} claude-token {vibe_account}"


def vibe_changed(host: str) -> dict:
    return place(host, "vibe", "newer", f"the token file changed meanwhile; `{COMMAND} sync`")


def _vibe_done(host: str, account: str, token: str, created: float, rc: int,
               refused: bool = False) -> dict:
    vibe_account = VIBE_ACCOUNT[account]
    if refused:
        return place(host, "vibe", "missing", f"sudo did not confirm the password on {host} (exit {rc}); "
                     f"later: `{COMMAND} sync {account}`")
    if rc != 0:
        return place(host, "vibe", "missing", f"happy-agent-ctl claude-token {vibe_account} failed (exit "
                     f"{rc}); later: `{COMMAND} sync {account}`")
    detail = f"vibe daemon account {vibe_account}"
    if host == this_host():
        problem = record(VIBE_NOTE[account], token, created)
    else:
        rc = ship(host, ["note", VIBE_NOTE[account], "--date", day_of(created).isoformat(),
                         "--fingerprint", fingerprint(token), "--timestamp", repr(created)])[0]
        problem = "" if rc == 0 else f"its date was not recorded on {host} (exit {rc})"
    if problem:  # without the date, `check` cannot warn before it expires
        return place(host, "vibe", "missing", f"{detail} stored, but {problem}; `{COMMAND} sync {account}`")
    return place(host, "vibe", "ok", detail)


def put_starter(host: str, account: str, token: str) -> dict:
    """The starter's token store on ``host``, as root over ssh (the verb is not in the sudoers rule).
    It follows the token file: the caller holds or has just written that very token."""
    with token_lock(account) if host == this_host() else contextlib.nullcontext():
        if host == this_host() and token_from_file(account)[0] != token:
            return place(host, "starter", "newer", f"the token file changed meanwhile; `{COMMAND} sync`")
        rc = run_interactive([*ssh_base(), f"root@{host}", f"{shlex.quote(starter())} token-store {account}"],
                             input=token + "\n", text=True)
    if rc == 0:
        return place(host, "starter", "ok", "agent-run-vibe's token store")
    why = f"no root login over ssh to {host}" if rc == 255 else f"agent-run-vibe token-store failed (exit {rc})"
    return place(host, "starter", "missing", f"{why}; later: `{COMMAND} sync {account}`")


# ---------------------------------------------------------------- other hosts

# Runs this module, sent on stdin after a JSON header line, with the header's argv; the rest of stdin
# (the token) stays for the module. Only double quotes inside: the remote login shell may be fish.
BOOTSTRAP = ('import sys,json,types;h=json.loads(sys.stdin.buffer.readline());'
             'm=types.ModuleType("agent_auth");'
             'exec(compile(sys.stdin.buffer.read(h["len"]),"agent_auth.py","exec"),m.__dict__);'
             'sys.exit(m.main(h["argv"]))')


def ssh_base(tty: bool = False) -> list[str]:
    return [*shlex.split(setting("SSH", "ssh")), "-o", "BatchMode=yes", "-o", "ConnectTimeout=10",
            *(["-t"] if tty else ["-T"])]


# What the far end says about a lock it waits for (visible_flock): passed on at once, not after it.
LOCK_NOTICE = re.compile(r"agent-auth: (waiting for a running agent-auth|.* is free, going on)")


def ship(host: str, argv: list[str], payload: str = "") -> tuple[int, str, str]:
    """Run this module on ``host`` with ``argv``; ``payload`` follows the module on stdin. Lock
    notices of the far end reach this terminal while it waits."""
    import threading

    source = Path(__file__).read_bytes()
    header = json.dumps({"len": len(source), "argv": argv}).encode() + b"\n"
    remote = f"{setting('REMOTE_PYTHON', 'python3')} -I -c '{BOOTSTRAP}'"
    try:
        proc = subprocess.Popen([*ssh_base(), host, remote], stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except OSError as exc:
        return 127, "", f"ssh did not run: {exc.strerror}"
    out: list[bytes] = []
    err: list[bytes] = []
    done = threading.Event()  # after ship returns, a reader still held by a child of ssh stays quiet

    def feed() -> None:
        with contextlib.suppress(OSError):
            proc.stdin.write(header + source + payload.encode())
        with contextlib.suppress(OSError):
            proc.stdin.close()

    def read_err() -> None:
        for line in iter(proc.stderr.readline, b""):
            if done.is_set():
                continue
            err.append(line)
            text = line.decode(errors="replace").strip()
            if LOCK_NOTICE.match(text):
                print(f"{host}: {scrub(text, 300)}", file=sys.stderr, flush=True)

    threads = [threading.Thread(target=f, daemon=True)
               for f in (feed, read_err, lambda: out.append(proc.stdout.read()))]
    deadline = time.monotonic() + 600  # the process and its output together
    try:
        for t in threads:
            t.start()
        try:
            proc.wait(timeout=600)
        except subprocess.TimeoutExpired:
            return 124, "", "timed out"
        for t in threads:  # until the pipes close: a child of ssh may still hold them
            t.join(max(0.0, deadline - time.monotonic()))
        if any(t.is_alive() for t in threads):
            return 124, "", "timed out (its output did not end)"
        return (proc.returncode, b"".join(out).decode(errors="replace"),
                b"".join(err).decode(errors="replace"))
    finally:  # every way out (timeout, Ctrl-C): ssh ends and is reaped. The pipes are left to the
        # daemon threads: closing one here would wait for a reader blocked on it.
        done.set()
        if proc.poll() is None:
            proc.kill()
            proc.wait()


def put_on_peer(host: str, account: str, token: str, created: float,
                force: bool) -> tuple[list[dict], str, str, bool]:
    """This user's places on ``host`` (token file, Happy daemon); also how its vibe daemon stands,
    this user's home there and whether its starter takes the token."""
    argv = ["receive", account, "--created", repr(created)] + (["--force"] if force else [])
    rc, out, err = ship(host, argv, token + "\n")
    if rc == 255:
        return [place(host, "-", "missing", f"{host} not reachable over ssh; when it is back: "
                      f"`{COMMAND} sync {account}`")], "unknown", "", False
    try:
        data = json.loads(out.strip().splitlines()[-1])
        rows = [place(host, scrub(r["target"], 20), scrub(r["status"], 10), r.get("detail", ""))
                for r in data["rows"]]
        return rows, str(data.get("vibe")), str(data.get("home") or ""), data.get("starter") is True
    except (ValueError, IndexError, KeyError, TypeError):
        lines = err.strip().splitlines()
        return [place(host, "-", "missing", f"remote step failed (exit {rc}): "
                      f"{lines[-1] if lines else 'no output'}")], "unknown", "", False


def cmd_receive(args) -> int:
    """The far end of `setup`/`sync`: the token on stdin, one JSON line with the result on stdout."""
    line = sys.stdin.readline()
    token = line.strip()
    if not TOKEN_RE.fullmatch(token):
        print("agent-auth: receive: no token on stdin", file=sys.stderr)
        return 2
    created = args.created  # the same creation time on every host, whatever their clocks say
    if not (math.isfinite(created) and 0 < created < 1e11):
        print("agent-auth: receive: --created: seconds since 1970", file=sys.stderr)
        return 2
    with token_lock(args.account):
        rows = [put_token_file(args.account, token, created, args.force)]
        # The daemons follow the token file: none when it failed or holds a newer token.
        taken = rows[0]["status"] in ("ok", "unchanged")
        happy = put_happy(args.account, token, created, args.force) if taken else None
        rows += [happy] if happy else []
        vibe = vibe_state(args.account, token, created, args.force) if taken else "absent"
    print(json.dumps({"rows": rows, "vibe": vibe, "home": str(home()),
                      "starter": taken and starter_takes_tokens()}))
    return 0


# ---------------------------------------------------------------- setup, sync


def distribute(account: str, token: str, created: float, force: bool, vibe: bool) -> list[dict]:
    """Every place of ``account``'s token; ``force`` (a new token) writes even where it seems current."""
    here = this_host()
    with token_lock(account):  # the token file and this user's Happy daemon as one step
        rows = [put_token_file(account, token, created, force)]
        if rows[0]["status"] == "missing" and force:  # the new token does not work here: it goes nowhere
            return rows
        if rows[0]["status"] in ("ok", "unchanged"):  # the daemons follow the token file
            happy = put_happy(account, token, created, force)
            rows += [happy] if happy else []
    vibe_hosts = []
    starters = [here] if rows[0]["status"] in ("ok", "unchanged") and starter_takes_tokens() else []
    state = vibe_state(account, token, created, force) if rows[0]["status"] in ("ok", "unchanged") else "absent"
    if state == "needed":
        vibe_hosts.append((here, str(home())))
    elif state == "newer":
        rows.append(place(here, "vibe", "newer", f"vibe's daemon holds a newer token; `{COMMAND} sync` on {here}"))
    for host in peers():
        print(f"{host}: storing the token over ssh ...", flush=True)
        peer_rows, peer_vibe, peer_home, peer_starter = put_on_peer(host, account, token, created, force)
        rows += peer_rows
        if peer_starter:
            starters.append(host)
        if peer_vibe == "needed":
            vibe_hosts.append((host, peer_home))
        elif peer_vibe == "newer":
            rows.append(place(host, "vibe", "newer", f"vibe's daemon holds a newer token; `{COMMAND} sync` on {host}"))
    for host, user_home in vibe_hosts:
        if not vibe:
            rows.append(place(host, "vibe", "skipped", "--no-vibe"))
        elif not user_home.startswith("/"):
            rows.append(place(host, "vibe", "missing", f"{host} did not report this user's home"))
        else:
            rows.append(put_vibe(host, account, token, created, user_home))
    return rows + [put_starter(host, account, token) for host in starters]


def summary(account: str, rows: list[dict]) -> int:
    print(f"\n{account}:")
    width = max(len(f"{r['host']} {r['target']}") for r in rows)
    for r in rows:
        where = f"{r['host']} {r['target']}".ljust(width)
        detail = f" - {r['detail']}" if r["detail"] else ""
        print(f"  {where}  {r['status']}{detail}")
    return 1 if any(r["status"] == "missing" for r in rows) else 0


def cmd_setup(args) -> int:
    token_days()  # a bad setting stops before anything starts
    who, opens = SIGN_IN[args.account]
    print(f"agent-auth setup {args.account}: confirm with {who}.")
    if args.paste:
        token = read_token(f"Token from `claude setup-token` for {args.account} (hidden): ")
    else:
        if not (os.isatty(0) and os.isatty(1)):
            print("agent-auth: setup runs `claude setup-token` and needs a terminal (or --paste)",
                  file=sys.stderr)
            return 2
        if opens:
            print("The browser opens; sign in there and allow access. The token is not shown.")
        else:
            print("The browser does not open by itself: copy the URL shown below into a private "
                  "browser window, sign in there as Katharina and allow access (paste the code here "
                  "if asked). The token is not shown.")
        print(flush=True)
        token, reason = capture_setup_token(args.account)
        if token is None:
            print(f"agent-auth: {reason}; nothing stored. Fallback: run `claude setup-token` and then "
                  f"`{COMMAND} setup {args.account} --paste`", file=sys.stderr)
            return 1
        print("token received", flush=True)
    if not TOKEN_RE.fullmatch(token):
        print("agent-auth: that does not look like a `claude setup-token` token (sk-ant-oat01-...);"
              " nothing stored", file=sys.stderr)
        return 2
    return summary(args.account, distribute(args.account, token, time.time(), True, not args.no_vibe))


def cmd_sync(args) -> int:
    token_days()
    unknown = [a for a in args.accounts if a not in ACCOUNTS]
    if unknown:
        print(f"agent-auth: unknown account {scrub(unknown[0], 40)}; one of {', '.join(sorted(ACCOUNTS))}",
              file=sys.stderr)
        return 2
    accounts = list(dict.fromkeys(args.accounts)) or [a for a in ACCOUNTS if (home() / ACCOUNTS[a][0]).exists()]
    if not accounts:
        print("agent-auth: no token file on this host; "
              f"`{COMMAND} setup ACCOUNT` first", file=sys.stderr)
        return 2
    if args.only_starter and not starter_takes_tokens():
        print(f"agent-auth: {starter()} runs no Claude scouts here (its `profiles`)", file=sys.stderr)
        return 2
    worst = 0
    for account in accounts:
        token, created = token_from_file(account)
        result = check_claude(account)
        if token is None or result["status"] == CRIT:
            print(f"agent-auth: {account}: no usable token file here ({result['detail']})", file=sys.stderr)
            worst = max(worst, 2)
            continue
        ok, why = live_check(account, token)  # a revoked token is not handed on
        if not ok:
            print(f"agent-auth: {account}: this host's token file: {why}; nothing synced "
                  f"({fix_hint(account)})", file=sys.stderr)
            worst = max(worst, 1)
            continue
        rows = ([put_starter(this_host(), account, token)] if args.only_starter
                else distribute(account, token, created, False, not args.no_vibe))
        worst = max(worst, summary(account, rows))
    return worst


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agent-auth", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("setup", help="new token for an account: `claude setup-token`, then every place")
    p.add_argument("account", choices=sorted(ACCOUNTS))
    p.add_argument("--paste", action="store_true", help="read the token from a hidden prompt instead")
    p.add_argument("--no-vibe", action="store_true", help="leave the vibe Happy daemons alone (no sudo)")
    p = sub.add_parser("sync", help="this host's token file to the other places again (newer tokens stay)")
    p.add_argument("accounts", nargs="*", metavar="ACCOUNT", help=" or ".join(sorted(ACCOUNTS)))
    p.add_argument("--no-vibe", action="store_true", help="leave the vibe Happy daemons alone (no sudo)")
    p.add_argument("--only-starter", action="store_true",
                   help="only this host's starter for agent-run workers as vibe (no Happy daemon, no other host)")
    p = sub.add_parser("check", help="status and expiry of this host's agent logins")
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("store", help="store a `claude setup-token` token (read from stdin)")
    p.add_argument("account", choices=sorted(ACCOUNTS))
    p.add_argument("--no-verify", action="store_true", help="skip the inference check")
    p = sub.add_parser("note", help="record the creation date of a token kept elsewhere")
    p.add_argument("name")
    p.add_argument("--date", help="YYYY-MM-DD (default: today)")
    p.add_argument("--days", type=int, help="lifetime in days (default: AGENT_AUTH_TOKEN_DAYS, 365)")
    p.add_argument("--fingerprint", help=argparse.SUPPRESS)
    p.add_argument("--timestamp", type=float, help=argparse.SUPPRESS)
    p.add_argument("--remove", action="store_true")
    p = sub.add_parser("happy-store", help="put the claude-main token into this user's Happy daemon")
    p.add_argument("provider", nargs="?", default="claude")
    p = sub.add_parser("receive", help="internal: the far end of setup and sync over ssh")
    p.add_argument("account", choices=sorted(ACCOUNTS))
    p.add_argument("--created", type=float, required=True)
    p.add_argument("--force", action="store_true")
    args = parser.parse_args(argv)
    os.umask(0o077)
    return {"setup": cmd_setup, "sync": cmd_sync, "check": cmd_check, "store": cmd_store,
            "note": cmd_note, "happy-store": cmd_happy_store, "receive": cmd_receive}[args.cmd](args)


if __name__ == "__main__":
    raise SystemExit(main())
