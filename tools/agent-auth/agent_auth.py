"""agent-auth: long-lived agent logins of this user on this host - store, check, expiry warning.

Claude Code's interactive login (keychain item, refreshed access token) breaks without notice on
headless hosts: over ssh or from a LaunchAgent the keychain may be locked, and a refresh that fails
or races logs the account out. `claude setup-token` makes a token that lasts a year; agent-run (both
Claude pools, nested reviews through its PATH shim, the Codex workers' review relay), obs-triage and
the coord-watchdog diagnosis run read it from a file of mode 600 where one exists:

  claude-main        ~/.config/claude-main/oauth-token        (pool claude, ~/.claude)
  claude-katharina   ~/.config/claude-katharina/oauth-token   (pool claude-katharina, ~/.claude-katharina)

Commands (none ever prints, logs or passes a token on a command line):

  store ACCOUNT        read a `claude setup-token` token from stdin (hidden prompt on a terminal),
                       check it with one tiny inference call, then write the file atomically
                       (mode 600). The file's modification time is the token's creation date.
  check [--json]       one line per login: token files (mode, owner, shape, age against the token
                       lifetime), the keychain login where no token file exists, Codex's ChatGPT
                       login (~/.codex/auth.json: mode, refresh age) and dates recorded with `note`.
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
import datetime as dt
import getpass
import http.client
import json
import os
import re
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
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


def dates_file() -> Path:
    return Path(setting("DATES_FILE", str(home() / ".config/agent-auth/dates.json"))).expanduser()


def happy_dir() -> Path:
    return Path(setting("HAPPY_DIR", str(home() / ".happy/agent"))).expanduser()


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


def fix_hint(name: str) -> str:
    if name in ACCOUNTS:
        return f"`claude setup-token`, then `agent-auth store {name}`"
    if name.startswith("happy-"):
        return "`agent-auth happy-store` after a new claude-main token"
    if name.startswith("vibe-"):
        return ("`claude setup-token` into `sudo happy-agent-ctl claude-token <account>` (the vibe "
                f"daemon account this date belongs to), then `agent-auth note {name}`")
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
                       f"{path} does not hold a `claude setup-token` token; store it again "
                       f"(`agent-auth store {account}`)")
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
    return [check_claude(a) for a in ACCOUNTS] + [check_codex()] + check_noted()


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
    reason = (data.get("result") if isinstance(data, dict) else None) or r.stderr or r.stdout
    return False, f"inference check failed (exit {r.returncode}): {scrub(reason or '-')}"


def write_private(path: Path, text: str) -> None:
    """Atomic write of a mode-600 file; the directory is created with mode 700."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix="." + path.name + ".")
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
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
    write_private(path, token + "\n")
    print(f"{args.account}: token stored in {path} (mode 600); expected to expire about {expires}")
    status = auth_status(args.account, token)
    if not (status and status.get("loggedIn") is True):
        print(f"agent-auth: {args.account}: `claude auth status` does not report a login with the "
              "stored token", file=sys.stderr)
        return 1
    return 0


# ---------------------------------------------------------------- note


def cmd_note(args) -> int:
    if not NAME_RE.fullmatch(args.name) or args.name in ACCOUNTS or args.name == "codex":
        print("agent-auth: NAME: lower-case letters, digits and @._- (not a token-file account)",
              file=sys.stderr)
        return 2
    data = read_dates()
    if args.remove:
        data.pop(args.name, None)
    else:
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
        data[args.name] = {"created": created.isoformat(), "days": days}
    write_private(dates_file(), json.dumps(data, indent=1, sort_keys=True) + "\n")
    print(f"{args.name}: {'removed' if args.remove else 'recorded ' + data[args.name]['created']}")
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


def cmd_happy_store(args) -> int:
    if not re.fullmatch(r"[a-z0-9_-]{1,32}", args.provider):
        print("agent-auth: provider: [a-z0-9_-]", file=sys.stderr)
        return 2
    path = home() / ACCOUNTS["claude-main"][0]
    row_ = check_claude("claude-main")
    if row_["source"] != "token-file" or row_["status"] == CRIT:
        print(f"agent-auth: claude-main token file not usable: {row_['detail']}", file=sys.stderr)
        return 2
    token = path.read_text().strip()
    created = dt.datetime.fromtimestamp(path.stat().st_mtime).date()
    try:
        status, body = happy_api("PUT", f"/v0/providers/{args.provider}/token", {"token": token})
        if status != 200:
            print(f"agent-auth: Happy daemon refused the token: HTTP {status} "
                  f"{scrub(body.get('code') or '', 40)}", file=sys.stderr)
            return 1
        print(f"happy: token saved for provider {args.provider}")
        status, body = happy_api("POST", f"/v0/providers/{args.provider}/verify",
                                 {"level": "inference"}, timeout=180)
    except (OSError, http.client.HTTPException) as exc:
        print(f"agent-auth: Happy daemon not reachable ({type(exc).__name__}); is Happy Agent "
              "running as this user?", file=sys.stderr)
        return 1
    outcome = scrub(body.get("status") or "", 20) if status == 200 else f"HTTP {status}"
    print(f"happy: verify {args.provider}: {outcome}")
    data = read_dates()
    data["happy-claude"] = {"created": created.isoformat(), "days": token_days()}
    write_private(dates_file(), json.dumps(data, indent=1, sort_keys=True) + "\n")
    return 0 if outcome == "passed" else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agent-auth", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("check", help="status and expiry of this host's agent logins")
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("store", help="store a `claude setup-token` token (read from stdin)")
    p.add_argument("account", choices=sorted(ACCOUNTS))
    p.add_argument("--no-verify", action="store_true", help="skip the inference check")
    p = sub.add_parser("note", help="record the creation date of a token kept elsewhere")
    p.add_argument("name")
    p.add_argument("--date", help="YYYY-MM-DD (default: today)")
    p.add_argument("--days", type=int, help="lifetime in days (default: AGENT_AUTH_TOKEN_DAYS, 365)")
    p.add_argument("--remove", action="store_true")
    p = sub.add_parser("happy-store", help="put the claude-main token into this user's Happy daemon")
    p.add_argument("provider", nargs="?", default="claude")
    args = parser.parse_args(argv)
    os.umask(0o077)
    return {"check": cmd_check, "store": cmd_store, "note": cmd_note,
            "happy-store": cmd_happy_store}[args.cmd](args)


if __name__ == "__main__":
    raise SystemExit(main())
