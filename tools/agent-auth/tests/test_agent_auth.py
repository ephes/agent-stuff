"""agent-auth: hermetic tests with a stub `claude`, a scratch HOME and a fake Happy daemon socket."""

from __future__ import annotations

import io
import json
import os
import socket
import stat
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
        # A token file is judged without starting claude.
        self.assertFalse(self.log.exists())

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
        self.assertEqual(list(old.parent.iterdir()), [old])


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


class HappyStoreTest(Base):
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


if __name__ == "__main__":
    unittest.main()
