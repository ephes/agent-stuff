"""agent-auth: hermetic tests with a stub `claude`, a scratch HOME and a fake Happy daemon socket."""

from __future__ import annotations

import io
import json
import os
import re
import secrets
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import typing
import unittest
from contextlib import redirect_stderr, redirect_stdout
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import agent_auth as aa

# Built at runtime: no secret-shaped literal in the repository (coordination secret scan).
TOKEN = "sk-ant-" + "oat01-" + "A" * 40 + "_b-" + "9" * 20
DAY = 86400

STUB = """#!/bin/bash
# Records what it saw (no token value: only whether one was set) and answers like claude.
{
  printf 'argv=%s\\n' "$*"
  printf 'config=%s\\n' "${CLAUDE_CONFIG_DIR-unset}"
  if [ -n "${CLAUDE_CODE_OAUTH_TOKEN-}" ]; then printf 'token=set\\n'; else printf 'token=unset\\n'; fi
  if [ -n "${ANTHROPIC_API_KEY-}" ]; then printf 'apikey=set\\n'; fi
  if [ -n "${ANTHROPIC_BASE_URL-}" ]; then printf 'baseurl=set\\n'; fi
} >> "$STUB_LOG"
if [ "$1" = auth ]; then
  if [ -n "${CLAUDE_CODE_OAUTH_TOKEN-}" ]; then
    echo '{"loggedIn": true, "authMethod": "oauth_token"}'
  elif [ -f "$STUB_KEYCHAIN" ]; then
    echo '{"loggedIn": true, "authMethod": "claude.ai"}'
  else
    echo '{"loggedIn": false, "authMethod": "none"}'
  fi
  exit 0
fi
cat > /dev/null
if [ -f "$STUB_FAIL" ]; then
  echo "{\\"is_error\\": true, \\"result\\": \\"Invalid bearer token $CLAUDE_CODE_OAUTH_TOKEN\\"}"
  exit 1
fi
if [ -f "$STUB_LIMIT" ]; then
  echo '{"is_error": true, "api_error_status": 429, "result": "usage limit reached"}'
  exit 1
fi
echo '{"is_error": false, "result": "OK"}'
"""


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="agent-auth-test-"))
        self.home = self.tmp / "home"
        self.home.mkdir()
        stub = self.tmp / "claude"
        stub.write_text(STUB)
        stub.chmod(0o755)
        self.log = self.tmp / "stub.log"
        self.env = {
            "HOME": str(self.home), "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "AGENT_AUTH_CLAUDE_BIN": str(stub), "STUB_LOG": str(self.log),
            "STUB_KEYCHAIN": str(self.tmp / "keychain"), "STUB_FAIL": str(self.tmp / "fail"),
            "STUB_LIMIT": str(self.tmp / "limit"),
            "AGENT_AUTH_TODAY": "2026-12-15", "ANTHROPIC_API_KEY": "should-be-dropped",
            "ANTHROPIC_BASE_URL": "http://elsewhere.invalid",
        }
        patcher = mock.patch.dict(os.environ, self.env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.codex_login(age_days=1)

    def run_cli(self, *argv: str, stdin: str = "") -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with mock.patch("sys.stdin", io.StringIO(stdin)), redirect_stdout(out), redirect_stderr(err):
            try:
                rc = aa.main(list(argv))
            except SystemExit as exc:
                rc = exc.code if isinstance(exc.code, int) else 2
        return rc, out.getvalue(), err.getvalue()

    def token_file(self, account: str = "claude-main", mtime_days_ago: float = 10, mode: int = 0o600,
                   text: str = TOKEN + "\n") -> Path:
        path = self.home / aa.ACCOUNTS[account][0]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        path.chmod(mode)
        when = time.mktime((2026, 12, 15, 12, 0, 0, 0, 0, -1)) - mtime_days_ago * DAY
        os.utime(path, (when, when))
        return path

    def codex_login(self, age_days: float, **extra) -> None:
        codex = self.home / ".codex"
        codex.mkdir(exist_ok=True)
        last = time.strftime("%Y-%m-%dT%H:%M:%S.123Z", time.gmtime(time.time() - age_days * DAY))
        data = {"auth_mode": "chatgpt", "OPENAI_API_KEY": None, "last_refresh": last,
                "tokens": {"refresh_token": "r" * 10, "access_token": "a" * 10}}
        data.update(extra)
        path = codex / "auth.json"
        path.write_text(json.dumps(data))
        path.chmod(0o600)

    def rows(self) -> dict:
        rc, out, _ = self.run_cli("check", "--json")
        data = json.loads(out)
        return rc, {r["name"]: r for r in data["rows"]}


class CheckTest(Base):
    def test_token_files_ok(self):
        self.token_file("claude-main", 10)
        self.token_file("claude-katharina", 100)
        rc, rows = self.rows()
        self.assertEqual(rc, 0)
        self.assertEqual(rows["claude-main"]["status"], "ok")
        self.assertEqual(rows["claude-main"]["source"], "token-file")
        self.assertEqual(rows["claude-main"]["expires"], "2027-12-05")
        self.assertEqual(rows["claude-katharina"]["days_left"], 265)
        self.assertEqual(rows["codex"]["status"], "ok")
        # A token file is judged without asking claude about the login.
        self.assertNotIn("auth status", self.log.read_text())

    def test_expiring_and_expired(self):
        self.token_file("claude-main", 340)
        self.token_file("claude-katharina", 366)
        rc, rows = self.rows()
        self.assertEqual(rc, 2)
        self.assertEqual(rows["claude-main"]["status"], "warn")
        self.assertIn("expires on", rows["claude-main"]["detail"])
        self.assertEqual(rows["claude-katharina"]["status"], "crit")
        self.assertIn("expired", rows["claude-katharina"]["detail"])

    def test_bad_mode_and_shape(self):
        self.token_file("claude-main", 1, mode=0o644)
        self.token_file("claude-katharina", 1, text="not a token\n")
        rc, rows = self.rows()
        self.assertEqual(rc, 2)
        self.assertIn("must be 600", rows["claude-main"]["detail"])
        self.assertIn("does not hold", rows["claude-katharina"]["detail"])

    def test_keychain_only_warns_and_logged_out_is_critical(self):
        (self.tmp / "keychain").write_text("")
        rc, rows = self.rows()
        self.assertEqual(rc, 1)
        self.assertEqual(rows["claude-main"]["source"], "keychain")
        self.assertEqual(rows["claude-main"]["status"], "warn")
        log = self.log.read_text()
        self.assertIn("config=unset", log)
        self.assertIn(f"config={self.home}/.claude-katharina", log)
        self.assertNotIn("token=set", log)
        self.assertNotIn("apikey=set", log)
        (self.tmp / "keychain").unlink()
        rc, rows = self.rows()
        self.assertEqual(rc, 2)
        self.assertIn("not logged in", rows["claude-main"]["detail"])

    def test_codex_states(self):
        self.token_file("claude-main")
        self.token_file("claude-katharina")
        self.codex_login(age_days=20)
        self.assertEqual(self.rows()[1]["codex"]["status"], "warn")
        self.codex_login(age_days=1, OPENAI_API_KEY="x" * 10)
        self.assertEqual(self.rows()[1]["codex"]["source"], "api-key")
        self.codex_login(age_days=1, tokens={})
        self.assertEqual(self.rows()[1]["codex"]["status"], "crit")
        (self.home / ".codex/auth.json").chmod(0o644)
        self.assertIn("must be 600", self.rows()[1]["codex"]["detail"])
        (self.home / ".codex/auth.json").unlink()
        self.assertEqual(self.rows()[1]["codex"]["status"], "crit")

    def test_a_claude_that_does_not_answer_is_critical(self):
        self.token_file("claude-main")
        self.token_file("claude-katharina")
        rc, rows = self.rows()
        self.assertEqual((rc, rows["claude-program"]["status"]), (0, "ok"))
        hanging = self.tmp / "hanging"
        hanging.write_text("#!/bin/sh\nexec sleep 30\n")
        hanging.chmod(0o755)
        for program, why in ((hanging, "no answer within 1 s"), (self.tmp / "absent", "No such file")):
            with mock.patch.dict(os.environ, AGENT_AUTH_CLAUDE_BIN=str(program)), \
                    mock.patch.object(aa, "PROGRAM_TIMEOUT_S", 1):
                rc, rows = self.rows()
            self.assertEqual((rc, rows["claude-program"]["status"]), (2, "crit"))
            self.assertIn(why, rows["claude-program"]["detail"])

    def test_codex_login_the_account_refuses_is_broken(self):
        self.token_file("claude-main")
        self.token_file("claude-katharina")
        self.codex_login(age_days=1)
        auth = self.home / ".codex/auth.json"
        marker = self.home / ".local/state/usage-collect/codex.login-refused"
        marker.parent.mkdir(parents=True)
        marker.write_text("x\n")
        os.utime(auth, (1000, 1000))
        rc, rows = self.rows()
        self.assertEqual((rc, rows["codex"]["status"]), (2, "crit"))
        self.assertIn("codex login", rows["codex"]["detail"])
        os.utime(marker, (999, 999))  # logged in again since
        self.assertEqual(self.rows()[1]["codex"]["status"], "ok")

    def test_codex_nanosecond_refresh_time(self):
        self.token_file("claude-main")
        self.token_file("claude-katharina")
        self.codex_login(age_days=1)
        path = self.home / ".codex/auth.json"
        data = json.loads(path.read_text())
        data["last_refresh"] = data["last_refresh"].replace(".123Z", ".123456789Z")
        path.write_text(json.dumps(data))
        self.assertEqual(self.rows()[1]["codex"]["status"], "ok")
        self.assertIsNotNone(aa.parse_time("2026-12-15T09:00:53.5Z"))

    def test_text_output_never_holds_the_token(self):
        self.token_file("claude-main")
        self.token_file("claude-katharina", text="sk-ant-oat01-short\n")
        rc, out, err = self.run_cli("check")
        self.assertEqual(rc, 2)
        self.assertNotIn(TOKEN, out + err)
        self.assertNotIn("sk-ant-oat01-short", out + err)
        self.assertIn("claude-main: ok", out)


class NoteTest(Base):
    def test_note_warns_before_expiry_and_remove(self):
        self.token_file("claude-main")
        self.token_file("claude-katharina")
        rc, out, _ = self.run_cli("note", "vibe-claude", "--date", "2026-01-01")
        self.assertEqual(rc, 0, out)
        dates = self.home / ".config/agent-auth/dates.json"
        self.assertEqual(stat.S_IMODE(dates.stat().st_mode), 0o600)
        rc, rows = self.rows()
        self.assertEqual(rc, 1)
        self.assertEqual(rows["vibe-claude"]["status"], "warn")
        self.assertEqual(rows["vibe-claude"]["expires"], "2027-01-01")
        self.assertEqual(self.run_cli("note", "vibe-claude", "--remove")[0], 0)
        self.assertNotIn("vibe-claude", self.rows()[1])

    def test_note_refuses_bad_names(self):
        for name in ("Vibe", "claude-main", "codex", "a/b"):
            self.assertEqual(self.run_cli("note", name)[0], 2, name)
        self.assertEqual(self.run_cli("note", "x", "--date", "15.12.2026")[0], 2)
        self.assertEqual(self.run_cli("note", "x", "--date", "2026-02-30")[0], 2)
        self.assertEqual(self.run_cli("note", "x", "--days", "1000000000")[0], 2)
        with mock.patch.dict(os.environ, {"AGENT_AUTH_TOKEN_DAYS": "5000"}):
            self.assertEqual(self.run_cli("note", "x")[0], 2)
        with mock.patch.dict(os.environ, {"AGENT_AUTH_TOKEN_DAYS": "invalid"}):
            rc, _, err = self.run_cli("note", "x")
        self.assertEqual(rc, 2)
        self.assertIn("whole number", err)

    def test_absurd_stored_lifetime_is_one_bad_row(self):
        self.token_file("claude-main")
        self.token_file("claude-katharina")
        dates = self.home / ".config/agent-auth/dates.json"
        dates.parent.mkdir(parents=True)
        dates.write_text(json.dumps({"vibe-claude": {"created": "2026-01-01", "days": 10**9},
                                     "vibe-inf": {"created": "2026-01-01", "days": float("inf")},
                                     "vibe-two": {"created": "9999-12-01", "days": 365}}))
        rc, rows = self.rows()
        self.assertEqual(rc, 2)
        self.assertEqual(rows["vibe-claude"]["status"], "crit")
        self.assertEqual(rows["vibe-two"]["status"], "crit")
        self.assertEqual(rows["vibe-inf"]["status"], "crit")
        self.assertEqual(rows["claude-main"]["status"], "ok")


class StoreTest(Base):
    def test_store_checks_then_writes_private_file(self):
        rc, out, err = self.run_cli("store", "claude-katharina", stdin=TOKEN + "\n")
        self.assertEqual(rc, 0, err)
        path = self.home / ".config/claude-katharina/oauth-token"
        self.assertEqual(path.read_text(), TOKEN + "\n")
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(path.parent.stat().st_mode), 0o700)
        self.assertNotIn(TOKEN, out + err)
        log = self.log.read_text()
        self.assertNotIn(TOKEN, log)  # never on a command line
        self.assertIn("argv=-p --model", log)
        self.assertIn(f"config={self.home}/.claude-katharina", log)
        self.assertNotIn("apikey=set", log)
        self.assertNotIn("baseurl=set", log)
        self.assertEqual(self.rows()[1]["claude-katharina"]["status"], "ok")

    def test_terminal_that_cannot_hide_input_is_refused(self):
        def echoing(prompt=""):
            import warnings
            warnings.warn("Can not control echo", aa.getpass.GetPassWarning, stacklevel=1)
            return TOKEN
        with mock.patch("sys.stdin") as stdin, mock.patch.object(aa.getpass, "getpass", echoing):
            stdin.isatty.return_value = True
            with self.assertRaises(SystemExit):
                aa.read_token("x")

    def test_refused_shape_writes_nothing(self):
        rc, out, err = self.run_cli("store", "claude-main", stdin="sk-ant-api03-" + "x" * 40 + "\n")
        self.assertEqual(rc, 2)
        self.assertNotIn("sk-ant-api03", out + err)
        self.assertFalse((self.home / ".config/claude-main/oauth-token").exists())
        self.assertFalse(self.log.exists())

    def test_a_usage_limit_is_no_bad_token(self):
        """A new token was thrown away when the account had reached its limit."""
        (self.tmp / "limit").write_text("")
        rc, out, err = self.run_cli("store", "claude-main", stdin=TOKEN + "\n")
        self.assertEqual(rc, 0, err)
        self.assertIn("at its usage limit", out)
        self.assertTrue((self.home / ".config/claude-main/oauth-token").exists())

    def test_failed_inference_writes_nothing_and_hides_token(self):
        (self.tmp / "fail").write_text("")
        rc, out, err = self.run_cli("store", "claude-main", stdin=TOKEN + "\n")
        self.assertEqual(rc, 1)
        self.assertIn("inference check failed", err)
        self.assertNotIn(TOKEN, out + err)
        self.assertFalse((self.home / ".config/claude-main/oauth-token").exists())
        rc, _, err = self.run_cli("store", "claude-main", "--no-verify", stdin=TOKEN + "\n")
        self.assertEqual(rc, 0, err)
        self.assertTrue((self.home / ".config/claude-main/oauth-token").exists())

    def test_bad_lifetime_setting_keeps_the_old_token(self):
        old = self.token_file("claude-main", 300)
        before = old.stat().st_mtime
        with mock.patch.dict(os.environ, {"AGENT_AUTH_TOKEN_DAYS": "invalid"}):
            rc, _, _ = self.run_cli("store", "claude-main", "--no-verify", stdin=TOKEN + "\n")
        self.assertEqual(rc, 2)
        self.assertEqual(old.stat().st_mtime, before)

    def test_replace_keeps_mode_and_updates_date(self):
        old = self.token_file("claude-main", 300)
        rc, _, err = self.run_cli("store", "claude-main", stdin=TOKEN + "\n")
        self.assertEqual(rc, 0, err)
        self.assertEqual(stat.S_IMODE(old.stat().st_mode), 0o600)
        self.assertGreater(old.stat().st_mtime, time.time() - 60)
        self.assertEqual(sorted(p.name for p in old.parent.iterdir()), ["oauth-token", "oauth-token.lock"])


class FakeHappy(BaseHTTPRequestHandler):
    calls: typing.ClassVar[list] = []
    verify_status = "passed"

    def log_message(self, *args):  # quiet
        pass

    def _reply(self, code: int, body: dict) -> None:
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_PUT(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length))
        FakeHappy.calls.append(("PUT", self.path, self.headers.get("Authorization"), body))
        self._reply(200, {})

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length))
        FakeHappy.calls.append(("POST", self.path, self.headers.get("Authorization"), body))
        self._reply(200, {"status": FakeHappy.verify_status})


class UnixHTTPServer(HTTPServer):
    address_family = socket.AF_UNIX

    def server_bind(self):
        self.socket.bind(self.server_address)
        self.server_name, self.server_port = "localhost", 0

    def get_request(self):
        request, _ = self.socket.accept()
        return request, ("local", 0)


class HappyBase(Base):
    def setUp(self) -> None:
        super().setUp()
        # AF_UNIX paths are limited to ~104 bytes on macOS: a short directory.
        self.sockdir = Path(tempfile.mkdtemp(prefix="aa-", dir="/tmp"))
        os.environ["AGENT_AUTH_HAPPY_DIR"] = str(self.sockdir)
        (self.sockdir / "token").write_text("daemon-key\n")
        FakeHappy.calls = []
        FakeHappy.verify_status = "passed"
        self.server = UnixHTTPServer(str(self.sockdir / "server.sock"), FakeHappy)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)


class HappyStoreTest(HappyBase):
    def test_puts_token_verifies_and_records_date(self):
        self.token_file("claude-main", 20)
        rc, out, err = self.run_cli("happy-store")
        self.assertEqual(rc, 0, err)
        self.assertNotIn(TOKEN, out + err)
        put, post = FakeHappy.calls
        self.assertEqual(put[:3], ("PUT", "/v0/providers/claude/token", "Bearer daemon-key"))
        self.assertEqual(put[3], {"token": TOKEN})
        self.assertEqual(post[1], "/v0/providers/claude/verify")
        self.assertEqual(post[3], {"level": "inference"})
        row = self.rows()[1]["happy-claude"]
        self.assertEqual(row["expires"], "2027-11-25")

    def test_refuses_without_token_file(self):
        rc, _, err = self.run_cli("happy-store")
        self.assertEqual(rc, 2)
        self.assertEqual(FakeHappy.calls, [])
        self.assertIn("not usable", err)

    def test_failed_verify_is_an_error(self):
        self.token_file("claude-main", 1)
        FakeHappy.verify_status = "failed"
        rc, out, _ = self.run_cli("happy-store")
        self.assertEqual(rc, 1)
        self.assertIn("verify claude: failed", out)


def no_secret_part(test: unittest.TestCase, token: str, text: str) -> None:
    """No 8-character piece of the token's secret part appears in ``text``."""
    secret = token[len("sk-ant-oat01-"):]
    for i in range(len(secret) - 7):
        test.assertNotIn(secret[i:i + 8], text)


class ScreenTest(unittest.TestCase):
    def test_cells_skipped_by_a_diff_renderer_are_read_from_the_screen(self):
        token = "sk-ant-" + "oat01-" + "Q" * 30 + "Z" + "W" * 40
        k = token.index("Z")
        screen = aa.Screen(200, 10)
        screen.feed(b"\x1b[2G" + b"x" * k + b"Z" + b"\r\n")
        raw = ("\x1b[1A\r\x1b[2G" + token[:k] + f"\x1b[{k + 3}G" + token[k + 1:] + "\r\n").encode()
        self.assertNotIn(token.encode(), raw)
        screen.feed(raw[:9])
        screen.feed(raw[9:])
        self.assertEqual(screen.tokens(), {token})
        self.assertTrue(screen.shows_token())

    def test_token_drawn_and_erased_within_one_read_still_alarms(self):
        token = "sk-ant-" + "oat01-" + "Q" * 60
        screen = aa.Screen(200, 10)
        screen.feed(("\x1b[2G" + token + "\r\x1b[2K").encode())
        self.assertEqual(screen.tokens(), set())
        self.assertTrue(screen.shows_token())

    def test_token_drawn_and_cleared_within_one_read_is_kept(self):
        token = "sk-ant-" + "oat01-" + "Q" * 60
        screen = aa.Screen(200, 10)
        screen.feed(("\x1b[2GLong-lived token created\r\n\x1b[2G" + token + "\x1b[2J\x1b[H").encode())
        self.assertEqual(screen.tokens(), set())
        self.assertEqual(screen.seen, {token})

    def test_escapes_and_erases(self):
        screen = aa.Screen(80, 5)
        screen.feed(b"\x1b]8;id=1;https://x.invalid\x07link\x1b]8;;\x07 \x1b[38;5;1mred\x1b[0m\x1b[?25l")
        screen.feed("\r\nabcdef\x1b[3D\x1b[K\r\n漢x\x1b7\x1b[5;1Hbottom\x1b8!".encode())
        self.assertEqual(screen.text()[:3], ["link red", "abc", "漢x!"])
        self.assertEqual(screen.text()[4], "bottom")
        screen.feed(b"\x1b[2J")
        self.assertEqual("".join(screen.text()), "")
        self.assertFalse(screen.shows_token())


SETUP_STUB = r"""#!{python}
import os, sys, time
token = os.environ["STUB_SETUP_TOKEN"]
def out(text):
    sys.stdout.write(text)
    sys.stdout.flush()
    time.sleep(0.05)
with open(os.environ["STUB_SETUP_ARGS"], "w") as fh:
    fh.write(" ".join(sys.argv[1:]) + " browser=" + os.environ.get("BROWSER", "unset") +
             " config=" + os.environ.get("CLAUDE_CONFIG_DIR", "unset") +
             " token=" + ("set" if os.environ.get("CLAUDE_CODE_OAUTH_TOKEN") else "unset"))
out("\x1b[?2004h\x1b[>1u\x1b[38;5;174mWelcome\x1b[9Gto\x1b[12GClaude\x1b[39m\r\n")
out("\x1b]8;id=x;https://claude.ai/oauth/authorize?Iabc\x07https://claude.ai/oauth/authorize?Iabc\x1b]8;;\x07\r\n")
out("\x1b[2GPaste\x1b[8Gcode\x1b[13Ghere\r\n > ")
code = sys.stdin.readline().strip()
if os.environ.get("STUB_SETUP_MODE") == "fail":
    out("\r\n OAuth error: invalid code " + code + "\r\n")
    sys.exit(1)
k = 30
out("\r\n\x1b[2G" + "x" * k + token[k] + "\r\n")
out("\x1b[2A\r\x1b[2GLong-lived\x1b[13Gauthentication\x1b[28Gtoken\x1b[34Gcreated\r\n")
out("\r\x1b[2G" + token[:k] + "\x1b[%dG" % (k + 3) + token[k + 1:] + "\r\n")
out("\x1b[2GStore\x1b[8Gthis\x1b[13Gtoken\r\n\x1b[?2004l\x1b[<u")
if os.environ.get("STUB_SETUP_MODE") == "clear":
    out("\x1b[2J\x1b[H")
    sys.exit(0)
if os.environ.get("STUB_SETUP_MODE") != "exit":
    time.sleep(30)
"""


class CaptureTest(Base):
    def setUp(self) -> None:
        super().setUp()
        self.token = "sk-ant-" + "oat01-" + re.sub(r"[^A-Za-z0-9_-]", "x", secrets.token_urlsafe(80))[:94]
        stub = self.tmp / "claude-setup"
        stub.write_text(SETUP_STUB.replace("{python}", sys.executable))
        stub.chmod(0o755)
        os.environ.update({"AGENT_AUTH_CLAUDE_BIN": str(stub), "STUB_SETUP_TOKEN": self.token,
                           "STUB_SETUP_ARGS": str(self.tmp / "args"), "AGENT_AUTH_SETUP_QUIET": "0.3",
                           "CLAUDE_CODE_OAUTH_TOKEN": "inherited"})

    def capture(self, account: str = "claude-main"):
        read_end, write_end = os.pipe()
        os.write(write_end, b"the-code\n")
        os.close(write_end)
        out_path = self.tmp / "terminal"
        out_fd = os.open(out_path, os.O_WRONLY | os.O_CREAT, 0o600)
        try:
            start = time.monotonic()
            token, reason = aa.capture_setup_token(account, read_end, out_fd)
            took = time.monotonic() - start
        finally:
            os.close(read_end)
            os.close(out_fd)
        return token, reason, out_path.read_text(errors="replace"), took

    def test_token_read_off_the_screen_and_never_shown(self):
        token, reason, shown, took = self.capture("claude-katharina")
        self.assertEqual(token, self.token, reason)
        self.assertLess(took, 10)  # the waiting child is ended, not waited for
        self.assertIn("Paste", shown)
        self.assertIn("the-code", shown)  # the user's input reached the child (pty echo)
        self.assertNotIn("Long-lived", shown)
        no_secret_part(self, self.token, shown)
        self.assertIn("\x1b[<u", shown)  # the keyboard mode the child pushed is popped
        self.assertIn("\x1b[?2004l", shown)
        args = (self.tmp / "args").read_text()
        self.assertIn("setup-token browser=/usr/bin/true", args)
        self.assertIn(f"config={self.home}/.claude-katharina", args)
        self.assertIn("token=unset", args)

    def test_main_account_may_open_the_browser(self):
        token, _, _, _ = self.capture("claude-main")
        self.assertEqual(token, self.token)
        self.assertIn("browser=unset config=unset", (self.tmp / "args").read_text())

    def test_child_that_exits_after_the_token(self):
        os.environ["STUB_SETUP_MODE"] = "exit"
        token, _, shown, _ = self.capture()
        self.assertEqual(token, self.token)
        no_secret_part(self, self.token, shown)

    def test_screen_cleared_at_exit(self):
        os.environ["STUB_SETUP_MODE"] = "clear"
        token, reason, shown, _ = self.capture()
        self.assertEqual(token, self.token, reason)
        no_secret_part(self, self.token, shown)

    def test_failed_sign_in_returns_no_token(self):
        os.environ["STUB_SETUP_MODE"] = "fail"
        token, reason, shown, _ = self.capture()
        self.assertIsNone(token)
        self.assertIn("exit 1", reason)
        self.assertIn("OAuth error", shown)

    def test_full_token_kept_when_the_end_of_its_line_is_erased(self):
        token = "sk-ant-" + "oat01-" + "Q" * 60
        screen = aa.Screen(200, 10)
        screen.feed(("\x1b[2GLong-lived token created\r\n\x1b[2G" + token + "\x1b[40G\x1b[K").encode())
        self.assertEqual(len(screen.tokens().pop()), 38)  # a token-shaped part is left on the screen
        self.assertIn(token, screen.seen)

    def test_bad_timing_setting_starts_nothing(self):
        for value in ("soon", "nan", "inf", "-1"):
            os.environ["AGENT_AUTH_SETUP_TIMEOUT"] = value
            token, reason, _, _ = self.capture()
            self.assertIsNone(token)
            self.assertIn("seconds", reason)
            self.assertFalse((self.tmp / "args").exists())

    def test_setup_without_a_terminal_is_refused(self):
        rc, _, err = self.run_cli("setup", "claude-main")
        self.assertEqual(rc, 2)
        self.assertIn("--paste", err)


FAKE_SSH = """#!/bin/sh
# fake ssh: options skipped; the command runs here with the host's own HOME
while [ $# -gt 0 ]; do
  case "$1" in
    -o) shift 2 ;;
    -*) shift ;;
    *) break ;;
  esac
done
host=$1; shift
printf '%s %s\\n' "$host" "$*" >> "$FAKE_SSH_LOG"
user=${host%%@*}
[ "$user" = "$host" ] && user=jochen
host=${host#*@}
[ -e "$FAKE_HOSTS/$host.offline" ] && exit 255
[ "$user" = root ] && [ -e "$FAKE_HOSTS/$host.noroot" ] && exit 255
unset AGENT_AUTH_HAPPY_DIR
export AGENT_AUTH_HOST="$host"
if [ "$user" = root ]; then
  export HOME=/nonexistent
elif [ "$host" = "$LOCAL_HOST" ]; then
  export HOME="$LOCAL_HOME"
else
  mkdir -p "$FAKE_HOSTS/$host"
  export HOME="$FAKE_HOSTS/$host"
fi
[ -f "$FAKE_HOSTS/$host.env" ] && . "$FAKE_HOSTS/$host.env"
exec /bin/sh -c "$*"
"""
FAKE_SUDO = """#!/bin/sh
# fake sudo: -v (the password step) and -n COMMAND (never asks); the mode is logged, no argument
echo "sudo $1" >> "$FAKE_SUDO_LOG"
case "$1" in
  -v) [ "$2" = -p ] && [ -n "$3" ] || exit 2; exit "${FAKE_SUDO_V_RC:-0}" ;;
  -n) shift; exec "$@" ;;
esac
exit 2
"""
FAKE_CTL = """#!/bin/sh
# fake happy-agent-ctl claude-token ACCOUNT: the token on stdin
read -r line
printf '%s\\n' "$line" > "$FAKE_VIBE/$AGENT_AUTH_HOST-$2"
echo "$AGENT_AUTH_HOST $2" >> "$FAKE_VIBE/ctl.log"
"""


class SetupTest(HappyBase):
    def setUp(self) -> None:
        super().setUp()
        self.hosts = self.tmp / "hosts"
        self.hosts.mkdir()
        (self.tmp / "vibe").mkdir()
        for name, text in (("ssh", FAKE_SSH), ("sudo", FAKE_SUDO), ("ctl", FAKE_CTL)):
            (self.tmp / name).write_text(text)
            (self.tmp / name).chmod(0o755)
        os.environ.update({
            "AGENT_AUTH_HOST": "studio", "AGENT_AUTH_HOSTS": "studio atlas",
            "AGENT_AUTH_SSH": str(self.tmp / "ssh"), "AGENT_AUTH_SUDO": str(self.tmp / "sudo"),
            "AGENT_AUTH_VIBE_CTL": str(self.tmp / "ctl"), "AGENT_AUTH_REMOTE_PYTHON": sys.executable,
            "FAKE_HOSTS": str(self.hosts), "FAKE_SSH_LOG": str(self.tmp / "ssh.log"),
            "FAKE_SUDO_LOG": str(self.tmp / "sudo.log"), "FAKE_VIBE": str(self.tmp / "vibe"),
            "LOCAL_HOST": "studio", "LOCAL_HOME": str(self.home),
            "AGENT_AUTH_STARTER": str(self.tmp / "starter/agent-run-vibe"),
        })
        import pty
        master, slave = pty.openpty()  # the owner's terminal: sudo asks there, ssh -t gets it as stdin
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)
        os.environ["AGENT_AUTH_TTY"] = os.ttyname(slave)
        self.atlas = self.hosts / "atlas"

    def setup(self, *extra: str, token: str = TOKEN):
        return self.run_cli("setup", "claude-main", "--paste", *extra, stdin=token + "\n")

    def lines(self, out: str) -> dict:
        found = {}
        for line in out.splitlines():
            m = re.match(r"  (\S+ \S+)\s+(\S+)", line)
            if m:
                found[m.group(1)] = m.group(2)
        return found

    def test_one_command_puts_the_token_everywhere(self):
        rc, out, err = self.setup()
        self.assertEqual(rc, 0, out + err)
        user = aa.getpass.getuser()
        self.assertEqual(self.lines(out), {f"studio {user}": "ok", "studio happy": "ok", "studio vibe": "ok",
                                           f"atlas {user}": "ok", "atlas vibe": "ok"})
        for path in (self.home / ".config/claude-main/oauth-token",
                     self.atlas / ".config/claude-main/oauth-token"):
            self.assertEqual(path.read_text(), TOKEN + "\n")
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual((self.tmp / "vibe/studio-claude").read_text(), TOKEN + "\n")
        self.assertEqual((self.tmp / "vibe/atlas-claude").read_text(), TOKEN + "\n")
        self.assertFalse((self.tmp / "sudo.log").exists())  # root over ssh: no password at all
        self.assertIn("root@atlas", (self.tmp / "ssh.log").read_text())
        put = [c for c in FakeHappy.calls if c[0] == "PUT"]
        self.assertEqual(put[0][3], {"token": TOKEN})
        # The token never appears in output, logs or on a command line.
        for text in (out, err, (self.tmp / "ssh.log").read_text(), self.log.read_text()):
            self.assertNotIn(TOKEN, text)
        # Dates for `check`, on both hosts, with the fingerprint for `sync`.
        rows = self.rows()[1]
        self.assertEqual(rows["vibe-claude"]["status"], "ok")
        self.assertEqual(rows["happy-claude"]["status"], "ok")
        remote_dates = json.loads((self.atlas / ".config/agent-auth/dates.json").read_text())
        self.assertEqual(remote_dates["vibe-claude"]["fp"], aa.fingerprint(TOKEN))

    def make_starter(self, profiles=("codex-scout", "claude-scout"), rc=0):
        folder = self.tmp / "starter"
        folder.mkdir(exist_ok=True)
        (folder / "config.json").write_text(json.dumps({"profiles": profiles}))
        (folder / "agent-run-vibe").write_text(
            f'#!/bin/sh\n[ {rc} = 0 ] || exit {rc}\necho "$1 $2" >> "{folder}/log"\ncat > "{folder}/$2"\n')
        (folder / "agent-run-vibe").chmod(0o755)
        return folder

    def test_the_starter_of_vibe_workers_gets_the_token_where_it_runs_claude(self):
        folder = self.make_starter(profiles=["codex-scout"])
        rc, out, err = self.setup()
        self.assertEqual(rc, 0, out + err)
        self.assertNotIn("studio starter", self.lines(out))  # Codex only: no token there
        self.make_starter()
        rc, out, err = self.run_cli("sync", "claude-main")
        self.assertEqual(rc, 0, out + err)
        found = self.lines(out)
        self.assertEqual((found["studio starter"], found["atlas starter"]), ("ok", "ok"))
        self.assertEqual((folder / "claude-main").read_text(), TOKEN + "\n")
        self.assertEqual((folder / "log").read_text(), "token-store claude-main\n" * 2)
        for text in (out, err, (self.tmp / "ssh.log").read_text()):
            self.assertNotIn(TOKEN, text)
        self.make_starter(rc=70)
        rc, out, _ = self.run_cli("sync", "claude-main")
        self.assertEqual((rc, self.lines(out)["studio starter"]), (1, "missing"))

    def test_only_starter_touches_nothing_else(self):
        self.make_starter()
        self.setup()
        (self.tmp / "ssh.log").unlink()
        ctl, calls = (self.tmp / "vibe/ctl.log").read_text(), len(FakeHappy.calls)
        rc, out, err = self.run_cli("sync", "--only-starter")
        self.assertEqual(rc, 0, out + err)
        self.assertEqual(self.lines(out), {"studio starter": "ok"})
        self.assertEqual((ctl, calls), ((self.tmp / "vibe/ctl.log").read_text(), len(FakeHappy.calls)))
        self.assertEqual(len((self.tmp / "ssh.log").read_text().splitlines()), 1)
        self.make_starter(profiles=["codex-scout"])
        self.assertEqual(self.run_cli("sync", "--only-starter")[0], 2)

    def test_offline_host_is_reported_and_sync_catches_up(self):
        (self.hosts / "atlas.offline").write_text("")
        rc, out, _ = self.setup()
        self.assertEqual(rc, 1)
        self.assertIn("atlas -", out)
        self.assertIn("not reachable", out)
        self.assertIn("agent-auth sync claude-main", out)
        self.assertEqual(self.lines(out)["studio vibe"], "ok")
        (self.hosts / "atlas.offline").unlink()
        ctl_log = self.tmp / "vibe/ctl.log"
        self.assertEqual(ctl_log.read_text(), "studio claude\n")
        rc, out, err = self.run_cli("sync")
        self.assertEqual(rc, 0, out + err)
        found = self.lines(out)
        self.assertEqual(found["atlas vibe"], "ok")
        self.assertEqual(found[f"atlas {aa.getpass.getuser()}"], "ok")
        self.assertEqual(found[f"studio {aa.getpass.getuser()}"], "unchanged")
        # The daemons get the token again: a reset store comes back (as root over ssh, no password).
        self.assertEqual(found["studio vibe"], "ok")
        self.assertEqual(found["studio happy"], "ok")
        self.assertEqual(ctl_log.read_text(), "studio claude\nstudio claude\natlas claude\n")
        local = self.home / ".config/claude-main/oauth-token"
        self.assertEqual((self.atlas / ".config/claude-main/oauth-token").stat().st_mtime,
                         local.stat().st_mtime)  # the creation date travels along
        rc, out, _ = self.run_cli("sync", "claude-main", "--no-vibe")
        self.assertEqual(rc, 0)
        found = self.lines(out)
        self.assertEqual(found[f"atlas {aa.getpass.getuser()}"], "unchanged")
        self.assertEqual(found["atlas vibe"], "skipped")

    def test_sync_never_replaces_a_newer_token(self):
        self.setup()
        newer = TOKEN[:-3] + "zzz"
        (self.home / ".config/claude-main/oauth-token").write_text(TOKEN[:-3] + "old\n")
        old = time.time() - 30 * DAY
        os.utime(self.home / ".config/claude-main/oauth-token", (old, old))
        (self.atlas / ".config/claude-main/oauth-token").write_text(newer + "\n")
        rc, out, _ = self.run_cli("sync", "--no-vibe")
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.lines(out)[f"atlas {aa.getpass.getuser()}"], "newer")
        self.assertEqual((self.atlas / ".config/claude-main/oauth-token").read_text(), newer + "\n")

    def test_sync_keeps_a_token_from_later_the_same_day(self):
        self.setup()
        local = self.home / ".config/claude-main/oauth-token"
        stamp = local.stat().st_mtime
        remote = self.atlas / ".config/claude-main/oauth-token"
        later = TOKEN[:-3] + "zzz"
        remote.write_text(later + "\n")
        os.utime(remote, (stamp + 5, stamp + 5))  # seconds later, not a day
        dates = self.atlas / ".config/agent-auth/dates.json"
        data = json.loads(dates.read_text())
        data["vibe-claude"].update(fp=aa.fingerprint(later), ts=stamp + 5)
        dates.write_text(json.dumps(data))
        rc, out, _ = self.run_cli("sync")
        self.assertEqual(rc, 0, out)
        found = self.lines(out)
        self.assertEqual(found[f"atlas {aa.getpass.getuser()}"], "newer")
        self.assertEqual(remote.read_text(), later + "\n")
        self.assertNotIn("atlas vibe", found)  # the remote file was not taken: no vibe step there

    def test_peer_holding_a_newer_token_keeps_its_daemons(self):
        (self.hosts / "atlas.env").write_text("export AGENT_AUTH_HAPPY_DIR=" + os.environ["AGENT_AUTH_HAPPY_DIR"] + "\n")
        self.setup()
        local = self.home / ".config/claude-main/oauth-token"
        remote = self.atlas / ".config/claude-main/oauth-token"
        stamp = local.stat().st_mtime
        later = TOKEN[:-3] + "zzz"
        remote.write_text(later + "\n")
        os.utime(remote, (stamp + 1, stamp + 1))
        FakeHappy.calls = []
        rc, out, _ = self.run_cli("sync", "--no-vibe")
        self.assertEqual(rc, 0, out)
        found = self.lines(out)
        self.assertEqual(found[f"atlas {aa.getpass.getuser()}"], "newer")
        self.assertNotIn("atlas happy", found)
        self.assertEqual(len([c for c in FakeHappy.calls if c[0] == "PUT"]), 1)  # studio's only

    def test_creation_time_is_kept_even_from_the_future(self):
        rc, _, err = self.run_cli("receive", "claude-main", "--created", repr(time.time() + 3600),
                                    stdin=TOKEN + "\n")
        self.assertEqual(rc, 0, err)
        self.assertGreater((self.home / ".config/claude-main/oauth-token").stat().st_mtime, time.time() + 3000)
        self.assertEqual(self.run_cli("receive", "claude-main", "--created", "nan", stdin=TOKEN + "\n")[0], 2)

    def test_fifo_at_the_token_path_does_not_hang(self):
        path = self.home / ".config/claude-main/oauth-token"
        path.parent.mkdir(parents=True)
        os.mkfifo(path, 0o600)
        self.assertEqual(aa.token_from_file("claude-main"), (None, 0.0))

    def test_sync_does_not_hand_on_a_failing_token(self):
        self.setup()
        (self.tmp / "fail").write_text("")
        (self.tmp / "ssh.log").unlink()
        rc, _, err = self.run_cli("sync")
        self.assertEqual(rc, 1)
        self.assertIn("nothing synced", err)
        self.assertFalse((self.tmp / "ssh.log").exists())

    def test_bad_token_goes_nowhere(self):
        (self.tmp / "fail").write_text("")
        rc, out, err = self.setup()
        self.assertEqual(rc, 1)
        self.assertIn("inference check failed", out)
        self.assertFalse((self.home / ".config/claude-main/oauth-token").exists())
        self.assertFalse((self.tmp / "ssh.log").exists())
        self.assertNotIn(TOKEN, out + err)

    def test_no_vibe_and_host_without_vibe(self):
        (self.hosts / "atlas.env").write_text("export AGENT_AUTH_VIBE_CTL=/nonexistent\n")
        rc, out, _ = self.setup("--no-vibe")
        self.assertEqual(rc, 0, out)
        found = self.lines(out)
        self.assertEqual(found["studio vibe"], "skipped")
        self.assertNotIn("atlas vibe", found)
        self.assertFalse((self.tmp / "sudo.log").exists())

    def test_without_root_login_one_sudo_per_host(self):
        (self.hosts / "studio.noroot").write_text("")
        (self.hosts / "atlas.noroot").write_text("")
        rc, out, _ = self.run_cli("setup", "claude-katharina", "--paste", stdin=TOKEN + "\n")
        self.assertEqual(rc, 0, out)
        # The password step first, then the control tool without a prompt; once per host.
        self.assertEqual((self.tmp / "sudo.log").read_text().split("\n")[:-1], ["sudo -v", "sudo -n"] * 2)
        self.assertIn("sudo now asks for your password on atlas", out)
        self.assertEqual((self.tmp / "vibe/studio-claude_2").read_text(), TOKEN + "\n")
        self.assertEqual((self.tmp / "vibe/atlas-claude_2").read_text(), TOKEN + "\n")
        self.assertNotIn("studio happy", self.lines(out))  # the Happy daemon: main account only
        self.assertEqual(self.rows()[1]["vibe-claude-2"]["status"], "ok")

    def test_failed_sudo_is_missing_and_the_rest_done(self):
        (self.hosts / "studio.noroot").write_text("")
        (self.hosts / "atlas.noroot").write_text("")
        os.environ["FAKE_SUDO_V_RC"] = "1"  # a wrong password
        rc, out, _ = self.setup()
        self.assertEqual(rc, 1)
        found = self.lines(out)
        self.assertEqual(found["studio vibe"], "missing")
        self.assertEqual(found["atlas vibe"], "missing")
        self.assertIn("sudo did not confirm the password on studio (exit 1)", out)
        self.assertIn(f"sudo did not confirm the password on atlas (exit {aa.SUDO_REFUSED})", out)
        # Nothing ran with `sudo -n` after a refused password step.
        self.assertEqual((self.tmp / "sudo.log").read_text().split("\n")[:-1], ["sudo -v"] * 2)
        self.assertFalse((self.tmp / "vibe/ctl.log").exists())
        self.assertEqual(found[f"atlas {aa.getpass.getuser()}"], "ok")
        self.assertNotIn("vibe-claude", self.rows()[1])

    def test_password_step_is_its_own_without_stdin_and_without_the_lock(self):
        (self.hosts / "studio.noroot").write_text("")
        (self.hosts / "atlas.env").write_text("export AGENT_AUTH_VIBE_CTL=/nonexistent\n")
        calls = []
        real = aa.run_interactive

        def spy(argv, **kwargs):
            calls.append((list(argv), dict(kwargs), aa._LOCKS.get("claude-main", 0)))
            return real(argv, **kwargs)

        with mock.patch.object(aa, "run_interactive", spy):
            rc, out, err = self.setup()
        self.assertEqual(rc, 0, out + err)
        sudo = str(self.tmp / "sudo")
        root, validate, ctl = calls
        self.assertIn("root@studio", root[0])
        self.assertEqual(validate[0], [sudo, "-v", "-p", aa.SUDO_PROMPT])
        self.assertEqual(validate[1], {})  # stdin is the terminal, as it was: sudo hides the password
        self.assertEqual(validate[2], 0)  # nobody else waits on the lock while the password is typed
        self.assertEqual(ctl[0], [sudo, "-n", str(self.tmp / "ctl"), "claude-token", "claude"])
        self.assertEqual(ctl[1]["input"], TOKEN + "\n")
        self.assertEqual(ctl[2], 1)  # the token file is compared and the daemon set under the lock
        self.assertEqual((self.tmp / "vibe/studio-claude").read_text(), TOKEN + "\n")
        self.assertNotIn(TOKEN, out + err)

    def test_token_file_changed_while_the_password_was_typed(self):
        (self.hosts / "studio.noroot").write_text("")
        (self.hosts / "atlas.env").write_text("export AGENT_AUTH_VIBE_CTL=/nonexistent\n")
        real = aa.sudo_validate

        def validate():
            self.token_file(text=TOKEN[:-3] + "zzz\n")  # another setup meanwhile
            return real()

        with mock.patch.object(aa, "sudo_validate", validate):
            rc, out, _ = self.setup()
        self.assertEqual(self.lines(out)["studio vibe"], "newer")
        self.assertEqual((self.tmp / "sudo.log").read_text(), "sudo -v\n")
        self.assertFalse((self.tmp / "vibe/studio-claude").exists())

    def test_peer_token_file_changed_while_the_password_was_typed(self):
        (self.hosts / "studio.env").write_text("export AGENT_AUTH_VIBE_CTL=/nonexistent\n")
        (self.hosts / "atlas.noroot").write_text("")
        sudo = self.tmp / "sudo"
        # Another run replaces atlas's token file while sudo asks there.
        sudo.write_text(FAKE_SUDO.replace(
            '-v) ', '-v) printf "%s\\n" "$OTHER" > "$HOME/.config/claude-main/oauth-token"; '))
        os.environ["AGENT_AUTH_VIBE_CTL"] = str(self.tmp / "ctl")
        os.environ["OTHER"] = TOKEN[:-3] + "zzz"
        rc, out, err = self.setup()
        found = self.lines(out)
        self.assertEqual(found["atlas vibe"], "newer", out + err)
        self.assertIn("the token file on atlas changed meanwhile", out)
        self.assertFalse((self.tmp / "vibe/atlas-claude").exists())  # the replacement went nowhere
        dates = self.atlas / ".config/agent-auth/dates.json"
        self.assertNotIn("vibe-claude", json.loads(dates.read_text()) if dates.exists() else {})

    def test_remote_sudo_step_needs_a_terminal_there(self):
        (self.hosts / "studio.env").write_text("export AGENT_AUTH_VIBE_CTL=/nonexistent\n")
        (self.hosts / "atlas.noroot").write_text("")
        with mock.patch.object(aa, "terminal", lambda: os.open(os.devnull, os.O_RDWR)):
            rc, out, _ = self.setup()
        self.assertEqual(self.lines(out)["atlas vibe"], "missing")
        self.assertIn("no terminal on atlas for sudo", out)
        self.assertFalse((self.tmp / "sudo.log").exists())

    def test_peer_token_file_with_crlf_is_the_same_token(self):
        (self.hosts / "studio.env").write_text("export AGENT_AUTH_VIBE_CTL=/nonexistent\n")
        (self.hosts / "atlas.noroot").write_text("")
        self.setup()
        remote = self.atlas / ".config/claude-main/oauth-token"
        stamp = remote.stat().st_mtime
        remote.write_text(TOKEN + "\r\n")  # written by hand on another system
        os.utime(remote, (stamp, stamp))
        (self.tmp / "vibe/atlas-claude").unlink()
        rc, out, err = self.run_cli("sync", "claude-main")
        self.assertEqual(self.lines(out)["atlas vibe"], "ok", out + err)
        self.assertEqual((self.tmp / "vibe/atlas-claude").read_text(), TOKEN + "\n")

    def test_remote_script_keeps_the_token_off_command_lines(self):
        script = aa.remote_sudo_script("claude-main", TOKEN, "/Users/x")
        self.assertNotIn(TOKEN, script)
        self.assertNotIn("\\", script)  # fish reads backslashes inside single quotes
        self.assertIn(aa.hashlib.sha256(TOKEN.encode()).hexdigest(), script)

    def test_lock_notices_of_a_peer_arrive_while_it_waits(self):
        go = self.tmp / "go"
        fake = self.tmp / "slow-ssh"
        fake.write_text(
            "#!/bin/sh\ncat > /dev/null\n"
            "echo 'agent-auth: waiting for a running agent-auth (PID 1) that holds the claude-main lock' >&2\n"
            f"i=0; while [ ! -e {go} ] && [ $i -lt 200 ]; do sleep 0.1; i=$((i+1)); done\n"
            f"[ -e {go} ] || exit 1\n"  # the notice did not arrive while this end waited
            "echo 'some other line' >&2\n"
            "echo '{\"rows\": []}'\n")
        fake.chmod(0o755)
        os.environ["AGENT_AUTH_SSH"] = str(fake)
        err = io.StringIO()

        def release():  # only once the notice is here: else the fake peer fails
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline:
                if "waiting for a running" in err.getvalue():
                    go.write_text("")
                    return
                time.sleep(0.05)

        threading.Thread(target=release, daemon=True).start()
        with redirect_stderr(err):
            rc, out, raw = aa.ship("atlas", ["receive"], TOKEN + "\n")
        self.assertEqual(rc, 0)
        self.assertTrue(go.exists())
        self.assertIn("atlas: agent-auth: waiting for a running agent-auth (PID 1)", err.getvalue())
        self.assertNotIn("some other line", err.getvalue())
        self.assertIn("some other line", raw)
        self.assertEqual(json.loads(out), {"rows": []})

    def test_without_a_terminal_no_sudo_at_all(self):
        (self.hosts / "studio.noroot").write_text("")
        (self.hosts / "atlas.noroot").write_text("")
        os.environ["AGENT_AUTH_TTY"] = str(self.tmp / "no" / "tty")
        rc, out, _ = self.setup()
        self.assertEqual(rc, 1)
        found = self.lines(out)
        self.assertEqual(found["studio vibe"], "missing")
        self.assertEqual(found["atlas vibe"], "missing")
        self.assertIn("needs a terminal", out)
        self.assertFalse((self.tmp / "sudo.log").exists())  # a refused sudo would mail the owner
        self.assertNotIn("sudo", (self.tmp / "ssh.log").read_text().replace("sudo.log", ""))

    def test_input_typed_before_the_prompt_is_discarded(self):
        import pty
        master, slave = pty.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)
        os.write(master, b"typed too early\n")
        os.environ["AGENT_AUTH_TTY"] = os.ttyname(slave)
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(aa.sudo_ready("studio", "claude-main"), (True, ""))
        self.assertIn("input typed before the password prompt was discarded", out.getvalue())
        os.set_blocking(slave, False)
        with self.assertRaises(BlockingIOError):
            os.read(slave, 100)
        out = io.StringIO()
        with redirect_stdout(out):
            aa.sudo_ready("studio", "claude-main")
        self.assertNotIn("discarded", out.getvalue())
        self.assertIn("sudo now asks for your password on studio", out.getvalue())

    def test_warning_names_the_one_command(self):
        self.token_file("claude-main", 340)
        self.token_file("claude-katharina", 10)
        aa.note_date("vibe-claude-2", dt_date("2026-01-01"))
        _, rows = self.rows()
        self.assertIn("agent-stuff/tools/agent-auth/bin/agent-auth setup claude-main`", rows["claude-main"]["detail"])
        self.assertIn("agent-stuff/tools/agent-auth/bin/agent-auth setup claude-katharina`", rows["vibe-claude-2"]["detail"])


class LockTest(Base):
    def test_a_waiting_run_says_so_with_the_holders_pid(self):
        ready, go = self.tmp / "ready", self.tmp / "go"
        holder = subprocess.Popen(
            [sys.executable, "-c",
             "import sys, time, pathlib; sys.path.insert(0, sys.argv[1]); import agent_auth as aa\n"
             "with aa.token_lock('claude-main'):\n"
             "    pathlib.Path(sys.argv[2]).write_text('x')\n"
             "    end = time.monotonic() + 30\n"
             "    while not pathlib.Path(sys.argv[3]).exists() and time.monotonic() < end:\n"
             "        time.sleep(0.05)\n",
             str(Path(aa.__file__).parent), str(ready), str(go)])
        self.addCleanup(holder.wait)
        deadline = time.monotonic() + 30
        while not ready.exists():
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.05)
        err = io.StringIO()

        def release():  # the holder lets go once the waiter has said so (or after 30 s)
            end = time.monotonic() + 30
            while "waiting for a running" not in err.getvalue() and time.monotonic() < end:
                time.sleep(0.05)
            go.write_text("")

        threading.Thread(target=release, daemon=True).start()
        with redirect_stderr(err):
            with aa.token_lock("claude-main"):
                pass
        self.assertIn(f"waiting for a running agent-auth (PID {holder.pid}) that holds the claude-main lock",
                      err.getvalue())
        self.assertIn("is free, going on", err.getvalue())
        holder.wait()
        err = io.StringIO()
        with redirect_stderr(err):
            with aa.token_lock("claude-main"):
                pass
        self.assertEqual(err.getvalue(), "")  # no holder: nothing said
        lock = self.home / ".config/claude-main/oauth-token.lock"
        self.assertEqual(lock.read_text().strip(), "")  # blanked on release
        fd = os.open(lock, os.O_RDWR)
        self.addCleanup(os.close, fd)
        os.pwrite(fd, aa._pid_record(holder.pid), 0)  # a record left by a run that has ended
        self.assertEqual(aa._lock_holder(fd), "")
        os.pwrite(fd, aa._pid_record(os.getpid()), 0)
        self.assertEqual(aa._lock_holder(fd), str(os.getpid()))


def dt_date(text: str):
    import datetime
    return datetime.date.fromisoformat(text)


if __name__ == "__main__":
    unittest.main()
