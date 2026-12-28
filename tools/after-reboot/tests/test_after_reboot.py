"""after-reboot against a fake host: no launchctl, ssh-agent, network or work app is touched."""
import contextlib
import getpass
import io
import json
import os
import shutil
import socket
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

TOOL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOL))

import after_reboot as ar  # noqa: E402

BOOT = 1_800_000_000.0
# Neutral site values; the real labels live in the private site file.
TUNNEL = "org.example.client-tunnel"
RELAY = "de.wersdoerfer.example-relay-sync"
SITE = {"AR_TUNNELS": f"{TUNNEL},de.wersdoerfer.staging-socks", "AR_RELAY_SYNC": RELAY,
        "AR_LABEL_PREFIXES": "org.example.", "AGENT_STUFF_SITE_ENV": "/nonexistent/site.env"}
ME = getpass.getuser()
HOST = socket.gethostname().split(".")[0]
HAPPY_MODE = {"providerId": "example", "modelId": "example", "effort": "medium",
              "serviceTier": None, "permissionMode": "auto"}


def coordination(slug, client, session, **lead):
    return {"slug": slug, "lead": {"host": HOST, "user": ME, "client": client, "session": session, **lead}}


def idle_agent(session, **fields):
    return {"id": session, "canSendMessages": True, "status": "idle", "pendingQuestionId": None,
            "wait": None, "archivedAt": None, **fields}


class FakeHost:
    def __init__(self, now=BOOT + 300, login=BOOT + 60):
        self.t = now
        self.login = login
        self.console = login
        self.jobs_ = {ar.SSH_ADD: {"pid": None, "last_exit": 1},
                      RELAY: {"pid": None, "last_exit": 1},
                      ar.PACSERVER: {"pid": 900, "last_exit": None},
                      TUNNEL: {"pid": 901, "last_exit": None},
                      ar.AGENT_RUN: {"pid": None, "last_exit": 0}}
        self.keys = 2
        self.group = None  # of the agent account; None: no such account
        self.repair_works = True
        self.tunnel_after = 0  # passes until the tunnel is up
        self.passes = 0
        self.kicked = []
        self.cmds = []
        self.agent_run_out = (0, json.dumps({"runs": []}), "")
        self.coords = []
        self.happy_calls = []
        self.procs = [(700, ME, login, "/System/Library/CoreServices/loginwindow.app/Contents/MacOS/loginwindow console"),
                      (900, ME, BOOT + 100, "/usr/bin/python3 -m http.server 21444")]
        self.list_rows = []

    def boot_time(self):
        return BOOT

    def console_login(self):
        return self.console

    def processes(self):
        return self.procs

    def job(self, label):
        return self.jobs_.get(label)

    def jobs(self):
        return self.list_rows

    def kickstart(self, label):
        self.kicked.append(label)
        if label == ar.SSH_ADD:
            self.jobs_[label]["last_exit"], self.keys = 0, 3
        if label == RELAY:
            self.jobs_[label]["last_exit"] = 0
        return 0

    def ssh_keys(self):
        return self.keys

    def port_open(self, port):
        self.passes += 1
        return self.passes > self.tunnel_after

    def http_ok(self, url):
        return True

    def primary_group(self, user):
        return self.group

    def network_ok(self, name):
        return True

    def run(self, cmd, timeout=600):
        self.cmds.append(cmd)
        if "after-boot" in cmd:
            return self.agent_run_out
        if cmd[:2] == ["/bin/sh", "-c"]:
            if not self.repair_works:
                return 1, "", "deploy lock busy"
            self.group = "vibe"
            return 0, "", ""
        if cmd == ["work", "coord", "list", "--json"]:
            return 0, json.dumps({"coordinations": self.coords}), ""
        return 0, "", ""

    def happy_request(self, path, timeout, body=None):
        self.happy_calls.append((path, body))
        if path.endswith("/mode"):
            return 200, {"mode": HAPPY_MODE}
        if path.endswith("/draft"):
            return 200, {"draft": {"value": None, "updatedAt": None}}
        if path.endswith("/send"):
            return 202, {}
        return 200, {"agent": idle_agent(path.rsplit("/", 1)[-1])}

    def sleep(self, seconds):
        self.t += seconds

    def now(self):
        return self.t


class AfterRebootTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="after-reboot-test-"))
        env = {k: v for k, v in os.environ.items() if not k.startswith("AR_")}
        env.update(SITE, AR_STATE_DIR=str(self.tmp), AR_INTERVAL_S="20", AR_DEADLINE_MIN="20", AR_WINDOW_MIN="60")
        self.env = mock.patch.dict(os.environ, env, clear=True)
        self.env.start()
        ar._SITE = None
        self.stdout = io.StringIO()
        self.out = contextlib.redirect_stdout(self.stdout)
        self.out.__enter__()

    def tearDown(self):
        self.out.__exit__(None, None, None)
        self.env.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def state(self):
        return json.loads((self.tmp / "state.json").read_text())

    def notes(self, host):
        return [c for c in host.cmds if c[:2] == ["work", "note"]]

    def notifications(self, host):
        return [c for c in host.cmds if c[0] == "osascript"]

    def test_repairs_ssh_and_relay_after_the_tunnel_then_reports_once(self):
        host = FakeHost()
        host.tunnel_after = 2
        self.assertEqual(0, ar.main([], host))
        # ssh-add-keychain at once; the relay sync job only once the tunnel was up
        self.assertEqual([ar.SSH_ADD, RELAY], host.kicked)
        self.assertEqual("ok", self.state()["boots"][str(int(BOOT))]["status"])
        self.assertEqual(3, self.state()["expected_keys"])
        notes = self.notes(host)
        self.assertEqual(1, len(notes))
        self.assertEqual("reboot-resilience", notes[0][2])
        self.assertIn("alles ok", notes[0][3])
        self.assertEqual([], self.notifications(host))  # nothing left for the owner
        self.assertIn("alles ok", (self.tmp / "latest.txt").read_text())
        self.assertTrue(any("after-boot" in c for c in host.cmds))
        # the next LaunchAgent interval: handled, nothing runs
        again = FakeHost()
        self.assertEqual(0, ar.main([], again))
        self.assertEqual([], again.kicked)
        self.assertEqual([], again.cmds)

    def test_a_boot_first_seen_long_after_the_login_is_only_recorded(self):
        host = FakeHost(now=BOOT + 3 * 3600)
        host.keys = 3  # learned also when the job's last exit is 1
        self.assertEqual(0, ar.main([], host))
        self.assertEqual([], host.kicked)
        self.assertEqual([], host.cmds)
        self.assertEqual("missed", self.state()["boots"][str(int(BOOT))]["status"])
        self.assertEqual(3, self.state()["expected_keys"])
        self.assertIn("nichts angestoßen", (self.tmp / "latest.txt").read_text())

    def test_fewer_keys_than_before_is_kicked_again(self):
        (self.tmp / "state.json").write_text(json.dumps({"expected_keys": 3}))
        host = FakeHost()
        host.jobs_[ar.SSH_ADD]["last_exit"] = 0  # exit 0, but a key is missing
        host.jobs_[RELAY]["last_exit"] = 0
        self.assertEqual(0, ar.main([], host))
        self.assertEqual([ar.SSH_ADD], host.kicked)

    def test_deadline_leaves_a_note_and_a_notification(self):
        host = FakeHost()
        host.tunnel_after = 10**6  # the tunnel never comes
        self.assertEqual(1, ar.main([], host))
        self.assertEqual([ar.SSH_ADD], host.kicked)  # relay waits for the tunnel
        self.assertEqual("open", self.state()["boots"][str(int(BOOT))]["status"])
        self.assertIn("Handgriff nötig", self.notes(host)[0][3])
        self.assertIn("Tunnel", self.notifications(host)[0][-1])
        self.assertLessEqual(host.t, BOOT + 300 + 20 * 60)  # no pass after the deadline
        self.assertGreaterEqual(host.t, BOOT + 300 + 19 * 60)

    def offline_boot(self):
        """A boot whose whole check found no network: the runs and the relay stay open."""
        host = FakeHost()
        host.tunnel_after = 10**6
        host.network_ok = lambda name: False
        self.assertEqual(1, ar.main([], host))
        self.assertEqual((0, 1), (self.after_boots(host), len(self.notes(host))))
        self.assertEqual(4, self.state()["boots"][str(int(BOOT))]["waiting"])  # network, tunnel, relay, runs
        return host

    def test_open_points_are_taken_up_again_once_the_network_is_back(self):
        host = self.offline_boot()
        open_text = (self.tmp / "latest.txt").read_text()
        host.t += 8 * 3600  # the lid was closed
        start = host.t
        self.assertEqual(0, ar.main([], host))  # still offline: a short look, nothing said
        self.assertEqual((ar.RESUME_PASSES - 1) * 20, host.t - start)
        self.assertEqual((0, 1, 1), (self.after_boots(host), len(self.notes(host)), len(self.notifications(host))))
        self.assertEqual(open_text, (self.tmp / "latest.txt").read_text())

        host.network_ok = lambda name: True
        host.agent_run_out = (0, json.dumps({"runs": [{"run": "a", "outcome": "restarted"}]}), "")
        host.t += 600
        self.assertEqual(1, ar.main([], host))  # the tunnel is still closed
        self.assertEqual((1, 2), (self.after_boots(host), len(self.notes(host))))
        self.assertIn("[ok] agent-run: restarted a", (self.tmp / "latest.txt").read_text())

        host.tunnel_after = 0
        host.t += 600
        self.assertEqual(0, ar.main([], host))
        self.assertIn("alles ok", self.notes(host)[-1][3])
        self.assertEqual("ok", self.state()["boots"][str(int(BOOT))]["status"])
        commands = len(host.cmds)
        host.t += 600
        self.assertEqual(0, ar.main([], host))  # handled for good
        self.assertEqual((1, 3, commands), (self.after_boots(host), len(self.notes(host)), len(host.cmds)))

    def test_keys_are_loaded_and_runs_started_within_one_resumed_run(self):
        host = self.offline_boot()
        host.jobs_[ar.SSH_ADD]["last_exit"], host.keys = 1, 0
        host.network_ok, host.tunnel_after = (lambda name: True), 0
        host.t += 3600
        self.assertEqual(0, ar.main([], host))
        self.assertEqual((2, 1), (host.kicked.count(ar.SSH_ADD), self.after_boots(host)))

    def test_a_login_during_an_open_boot_check_goes_on_with_the_whole_check(self):
        host = self.offline_boot()
        host.network_ok, host.tunnel_after = (lambda name: True), 0
        host.t += 3600
        host.console = host.t - 30
        self.assertEqual(0, ar.main([], host))
        self.assertIn(f"Nach Neustart {HOST}", (self.tmp / "latest.txt").read_text())
        self.assertIn("Tunnel 127.0.0.1", (self.tmp / "latest.txt").read_text())

    def test_one_of_two_waiting_points_with_the_same_key_is_progress(self):
        host = FakeHost()
        open_rows = 2

        def one_pass(*_):
            rows = ["wait"] * open_rows + ["ok"] * (2 - open_rows)
            return ar.Pass([ar.Check("coord", status, f"c{i}") for i, status in enumerate(rows)]), None

        with mock.patch.object(ar, "one_pass", one_pass):
            for open_rows, notes in ((2, 1), (2, 1), (1, 2), (1, 2), (0, 3)):
                ar.main([], host)
                self.assertEqual(notes, len(self.notes(host)))
                host.t += 600

    def test_only_waiting_points_of_this_version_are_taken_up_again(self):
        host = FakeHost()
        host.kickstart = lambda label: host.kicked.append(label) or 0  # never helps: "Handgriff nötig"
        host.agent_run_out = (0, json.dumps({"runs": []}), "")
        ar.main([], host)
        state = self.state()
        state["boots"][str(int(BOOT))].pop("waiting")  # as an older version left it
        (self.tmp / "state.json").write_text(json.dumps(state))
        commands = len(host.cmds)
        host.t += 600
        self.assertEqual(0, ar.main([], host))
        self.assertEqual(commands, len(host.cmds))

    def test_ssh_kicks_are_bounded(self):
        host = FakeHost()
        host.kickstart = lambda label: host.kicked.append(label) or 0  # never helps
        ar.main([], host)
        self.assertEqual(ar.SSH_KICKS, host.kicked.count(ar.SSH_ADD))
        self.assertIn("nach 5 Anstößen", (self.tmp / "latest.txt").read_text())

    def test_runs_wait_for_the_work_app(self):
        host = FakeHost()
        host.agent_run_out = (ar.EX_NOAPP, "", "unreachable")
        calls = []
        real = host.run

        def run(cmd, timeout=600):
            if "after-boot" in cmd:
                host.cmds.append(cmd)
                calls.append(1)
                return host.agent_run_out if len(calls) < 3 else (0, json.dumps({"runs": [
                    {"run": "w1", "outcome": "restarted"}]}), "")
            return real(cmd, timeout)
        host.run = run
        self.assertEqual(0, ar.main([], host))
        self.assertEqual(3, len(calls))
        self.assertIn("restarted w1", self.notes(host)[0][3])

    def test_refused_or_skipped_runs_are_told_to_the_owner(self):
        host = FakeHost()
        host.agent_run_out = (0, json.dumps({"runs": [
            {"run": "w1", "outcome": "refused", "detail": "HTTP 409: handoff merged"}]}), "")
        self.assertEqual(0, ar.main([], host))
        text = (self.tmp / "latest.txt").read_text()
        self.assertIn("[Hinweis] agent-run: refused w1 – w1: HTTP 409: handoff merged", text)
        self.assertIn("refused w1", self.notifications(host)[0][-1])

    def after_boots(self, host):
        return sum("after-boot" in cmd for cmd in host.cmds)

    def test_a_login_after_a_logout_names_the_runs_it_restarted(self):
        host = FakeHost()
        host.coords = [coordination("example", "claude", "session-1")]
        ar.main([], host)
        self.assertEqual((1, 1), (self.after_boots(host), len(self.notes(host))))
        host.t += 7200
        ar.main([], host)  # the same session: nothing to do
        self.assertEqual(1, self.after_boots(host))
        host.console = host.t - 30
        host.agent_run_out = (0, json.dumps({"runs": [{"run": "a", "attempt": "x", "outcome": "restarted", "detail": ""}]}), "")
        self.assertEqual(0, ar.main([], host))
        text = (self.tmp / "latest.txt").read_text()
        self.assertIn(f"Nach Abmeldung {HOST}", text)
        self.assertIn("[ok] agent-run: restarted a", text)
        self.assertNotIn("session-1", text)  # the coordinations belong to the boot
        self.assertEqual(2, len(self.notes(host)))
        ar.main([], host)
        self.assertEqual((2, 2), (self.after_boots(host), len(self.notes(host))))

    def test_a_login_after_a_logout_that_ended_no_run_keeps_the_checklist(self):
        host = FakeHost()
        ar.main([], host)
        text = (self.tmp / "latest.txt").read_text()
        host.t += 7200
        host.console = host.t - 30
        self.assertEqual(0, ar.main([], host))
        self.assertEqual(2, self.after_boots(host))
        self.assertIn("kein Lauf von der Abmeldung betroffen", self.stdout.getvalue())
        self.assertEqual(text, (self.tmp / "latest.txt").read_text())
        self.assertEqual(1, len(self.notes(host)))

    def test_a_logout_during_the_boot_check_goes_on_with_the_whole_check(self):
        host = FakeHost()
        host.tunnel_after = 99
        host.jobs_[ar.SSH_ADD]["last_exit"] = 0
        ar.main(["--once"], host)
        self.assertEqual(1, self.after_boots(host))
        self.assertEqual("running", self.state()["boots"][str(int(BOOT))]["status"])
        host.console = host.t + 60
        host.t += 90
        host.tunnel_after = 0
        ar.main([], host)
        self.assertEqual(2, self.after_boots(host))
        self.assertIn(f"Nach Neustart {HOST}", (self.tmp / "latest.txt").read_text())

    def test_a_boot_handled_by_an_older_version_is_not_checked_again(self):
        host = FakeHost()
        ar.main([], host)
        state = self.state()  # no field of the new version is needed
        state["boots"][str(int(BOOT))] = {k: state["boots"][str(int(BOOT))][k] for k in ("status", "first_run")}
        (self.tmp / "state.json").write_text(json.dumps(state))
        ar.main([], host)
        self.assertEqual(1, self.after_boots(host))
        host.console = host.t + 60
        host.t += 90
        ar.main([], host)
        self.assertEqual(2, self.after_boots(host))

    def test_a_run_restarted_in_an_earlier_pass_stays_in_the_checklist(self):
        host = FakeHost()
        run, answers = host.run, [
            {"runs": [{"run": "a", "outcome": "restarted"}, {"run": "b", "outcome": "pending"}]},
            {"runs": [{"run": "b", "outcome": "restarted"}]}]

        def after_boot(cmd, timeout=600):
            if "after-boot" in cmd:
                host.jobs_[ar.AGENT_RUN] = None  # launchctl gives no answer from now on
            return (0, json.dumps(answers.pop(0)), "") if "after-boot" in cmd else run(cmd, timeout)

        host.run = after_boot
        self.assertEqual(0, ar.main([], host))
        self.assertIn("agent-run: restarted a, b", (self.tmp / "latest.txt").read_text())

    def test_a_run_restarted_before_the_deadline_is_named_although_another_stays_pending(self):
        host = FakeHost()
        run, answers = host.run, [
            (0, json.dumps({"runs": [{"run": "a", "outcome": "restarted"}, {"run": "b", "outcome": "pending"}]}), "")]

        def after_boot(cmd, timeout=600):
            if "after-boot" not in cmd:
                return run(cmd, timeout)
            return answers.pop(0) if answers else (ar.EX_NOAPP, "", "")

        host.run = after_boot
        self.assertEqual(1, ar.main([], host))
        self.assertIn("restarted a", (self.tmp / "latest.txt").read_text())

    def test_console_login_from_who(self):
        now = ar.time.mktime((2027, 1, 2, 12, 0, 0, 0, 0, -1))
        text = "me  console  Dec 31 08:15 \nme  ttys001  Jan  2 11:00 \nother  console  Jan  2 10:00 \n"
        self.assertEqual(ar.time.mktime((2026, 12, 31, 8, 15, 0, 0, 0, -1)), ar.parse_who(text, "me", now))
        self.assertIsNone(ar.parse_who("", "me", now))

    def test_runs_wait_for_the_ssh_keys(self):
        host = FakeHost()
        host.keys = 0
        host.kickstart = lambda label: host.kicked.append(label) or 0  # keys never come
        ar.main([], host)
        self.assertFalse(any("after-boot" in c for c in host.cmds))
        self.assertIn("wartet auf Netz und SSH-Schlüssel", (self.tmp / "latest.txt").read_text())

    def test_a_failed_note_is_sent_by_a_later_interval(self):
        host = FakeHost()
        host.jobs_[ar.SSH_ADD]["last_exit"] = host.jobs_[RELAY]["last_exit"] = 0
        host.keys = 3
        real = host.run
        host.run = lambda cmd, timeout=600: (1, "", "down") if cmd[:2] == ["work", "note"] else real(cmd, timeout)
        ar.main([], host)
        self.assertIn("note_pending", self.state()["boots"][str(int(BOOT))])
        later = FakeHost(now=BOOT + 900)
        self.assertEqual(0, ar.main([], later))
        self.assertEqual(1, len(self.notes(later)))
        self.assertEqual([], later.kicked)
        self.assertNotIn("note_pending", self.state()["boots"][str(int(BOOT))])

    def test_an_empty_work_item_sends_no_note(self):
        host = FakeHost()
        with mock.patch.dict(os.environ, {"AR_WORK_ITEM": ""}):
            ar.main([], host)
        self.assertEqual([], self.notes(host))

    def test_coordinations_report_registered_locations_and_wake_only_the_local_happy_lead(self):
        host = FakeHost()
        host.coords = [
            coordination("daily", "claude", "desk-1", folder="/example/folder",
                         link="https://example.test/desk"),
            coordination("library", "happy", "agent123", host=f"{HOST.upper()}.local"),
            coordination("elsewhere", "happy", "other123", host="other-host"),
            coordination("unknown-host", "happy", "unknown123", host=""),
            coordination("other-user", "happy", "other456", user=f"{ME}-other"),
            {**coordination("online", "happy", "online123"),
             "sign_of_life": {"last_seen": "2027-01-15T08:01:00Z"}},
        ]
        self.assertEqual(0, ar.main([], host))
        text = (self.tmp / "latest.txt").read_text()
        self.assertIn("[Handgriff nötig] daily · Claude Desktop · Sitzung desk-1 · /example/folder · "
                      "https://example.test/desk → Sitzung öffnen und `coordinator-start daily` senden", text)
        self.assertIn("[ok] library · Happy · Sitzung agent123 → `coordinator-start library` gesendet", text)
        self.assertIn("`coordinator-start other-user` senden", text)
        self.assertNotIn("elsewhere", text)
        self.assertNotIn("unknown-host", text)
        self.assertEqual("open", json.loads((self.tmp / "latest.json").read_text())["status"])
        self.assertIn("online · Happy · Sitzung online123 → seit dem Neustart aktiv", text)
        self.assertEqual(text.rstrip(), self.notes(host)[0][3])
        self.assertNotIn("https://example.test/desk", self.stdout.getvalue())
        self.assertEqual(["/v0/agents/agent123/mode", "/v0/agents/agent123/draft", "/v0/agents/agent123",
                          "/v0/agents/agent123/send"],
                         [path for path, _ in host.happy_calls])
        body = host.happy_calls[-1][1]
        self.assertEqual(HAPPY_MODE, body["mode"])
        self.assertEqual("queue", body["delivery"])
        self.assertEqual("coordinator-start library", body["text"])
        self.assertEqual(0, ar.main(["--force"], host))
        self.assertEqual(body["id"], host.happy_calls[-1][1]["id"])

    def test_coordinations_without_a_registered_session_need_no_reboot_action(self):
        host = FakeHost()
        host.coords = [{"slug": "vacant", "lead": {}}, coordination("partial", "happy", "")]
        self.assertEqual(0, ar.main([], host))
        note = self.notes(host)[0][3]
        self.assertIn("Keine Koordination für diesen Host eingetragen", note)
        self.assertNotIn("coordinator-start", note)
        self.assertEqual([], self.notifications(host))
        self.assertEqual([], host.happy_calls)

    def test_daemon_startup_retries_during_the_boot_and_dry_run_never_contacts_happy(self):
        host = FakeHost()
        host.coords = [coordination("library", "happy", "agent123")]
        ar.main(["--dry-run"], host)
        self.assertEqual([], host.happy_calls)
        self.assertEqual([], self.notes(host))
        self.assertFalse((self.tmp / "latest.txt").exists())
        with mock.patch.object(host, "happy_request", side_effect=[(503, {})]) as unavailable:
            ar.main(["--once"], host)
        unavailable.assert_called_once()
        self.assertIn("Happy Agent noch nicht erreichbar", (self.tmp / "latest.txt").read_text())
        self.assertEqual([], self.notes(host))
        self.assertEqual(0, ar.main([], host))
        self.assertIn("`coordinator-start library` gesendet", self.notes(host)[0][3])

    def test_register_is_retried_without_repeating_the_worker_restart(self):
        host = FakeHost()
        host.coords = [coordination("daily", "claude", "desk-1")]
        real = host.run
        reads = []

        def late_register(cmd, timeout=600):
            if cmd == ["work", "coord", "list", "--json"]:
                reads.append(cmd)
                if len(reads) == 1:
                    return 1, "", "unreachable"
            return real(cmd, timeout)

        host.run = late_register
        self.assertEqual(0, ar.main([], host))
        self.assertEqual(2, len(reads))
        self.assertEqual(1, sum("after-boot" in cmd for cmd in host.cmds))
        self.assertIn("`coordinator-start daily` senden", self.notes(host)[0][3])

    def test_busy_or_unavailable_session_keeps_manual_instructions(self):
        host = FakeHost()
        host.coords = [coordination("busy", "happy", "busy123"),
                       coordination("missing", "happy", "missing123")]
        busy = {"id": "busy123", "canSendMessages": True, "status": "running_tools"}
        mode, draft = (200, {"mode": HAPPY_MODE}), (200, {"draft": {"value": None}})
        with mock.patch.object(host, "happy_request",
                               side_effect=[mode, draft, (200, {"agent": busy}), (404, {})]) as api:
            self.assertEqual(0, ar.main([], host))
        self.assertEqual(4, api.call_count)
        note = self.notes(host)[0][3]
        self.assertIn("`coordinator-start busy` senden (Sitzung ist beschäftigt)", note)
        self.assertIn("`coordinator-start missing` senden (Sitzung lokal nicht für Nachrichten verfügbar)", note)

    def test_only_an_idle_agent_with_an_empty_composer_gets_the_prompt(self):
        mode = (200, {"mode": HAPPY_MODE})
        empty = (200, {"draft": {"value": None}})
        cases = {
            "question": [mode, empty, (200, {"agent": idle_agent("s1", pendingQuestionId="q1")})],
            "scheduled wait": [mode, empty, (200, {"agent": idle_agent("s1", wait={"dueAt": 1})})],
            "archived": [mode, empty, (200, {"agent": idle_agent("s1", archivedAt=1)})],
            "string flag": [mode, empty, (200, {"agent": idle_agent("s1", canSendMessages="false")})],
            "agent not an object": [mode, empty, (200, {"agent": "s1"})],
            "draft": [mode, (200, {"draft": {"value": {"text": "half typed"}}})],
            "draft unknown": [mode, (200, {"draft": "x"})],
            "draft without value": [mode, (200, {"draft": {"updatedAt": 1}})],
            "no mode": [(200, {"mode": None})],
        }
        for name, replies in cases.items():
            with self.subTest(name):
                host = FakeHost()
                host.coords = [coordination("library", "happy", "s1")]
                with mock.patch.object(host, "happy_request", side_effect=replies) as api:
                    self.assertEqual(0, ar.main(["--force"], host))
                self.assertEqual(len(replies), api.call_count)  # no send
                self.assertIn("Sitzung öffnen und `coordinator-start library` senden",
                              (self.tmp / "latest.txt").read_text())

    def test_malformed_register_rows_are_skipped_and_the_other_checks_still_run(self):
        host = FakeHost()
        host.coords = [None, "x", {"lead": {"client": "happy", "session": "s1", "host": HOST}},
                       {"slug": "odd", "lead": "x", "sign_of_life": "x"},
                       {**coordination("multi\nline", "happy", "s2")},
                       {**coordination("daily", "claude", "desk-1", folder=["x"]), "sign_of_life": None}]
        self.assertEqual(0, ar.main([], host))
        text = (self.tmp / "latest.txt").read_text()
        self.assertIn("daily · Claude Desktop · Sitzung desk-1 → Sitzung öffnen", text)
        self.assertIn("`coordinator-start multi line` senden", text)  # never sent automatically
        self.assertEqual([], host.happy_calls)
        self.assertEqual(1, sum("after-boot" in cmd for cmd in host.cmds))

    def test_an_error_in_the_coordination_step_leaves_the_worker_restart_alone(self):
        host = FakeHost()
        host.coords = [coordination("library", "happy", "agent123")]
        with mock.patch.object(host, "happy_request", side_effect=RuntimeError("boom")):
            ar.main([], host)
        self.assertEqual(1, sum("after-boot" in cmd for cmd in host.cmds))
        self.assertIn("Koordinationen nicht geprüft (RuntimeError)", (self.tmp / "latest.txt").read_text())

    def test_register_is_read_after_a_worker_restart_that_used_the_window(self):
        host = FakeHost()
        host.coords = [coordination("library", "happy", "agent123"), coordination("daily", "claude", "desk-1")]
        real = host.run

        restarted = []

        def slow_after_boot(cmd, timeout=600):
            if "after-boot" in cmd:
                restarted.append(cmd)
                host.t += 3600
            elif cmd[1:3] == ["coord", "list"] and not restarted:
                return 1, "", "unreachable"  # the register comes back only after the restart
            return real(cmd, timeout)

        host.run = slow_after_boot
        ar.main([], host)
        text = (self.tmp / "latest.txt").read_text()
        self.assertIn("`coordinator-start daily` senden", text)
        self.assertIn("`coordinator-start library` senden (Frist abgelaufen, nicht gesendet)", text)
        self.assertEqual([], host.happy_calls)

    def test_a_send_with_a_lost_answer_is_never_reported_as_unsent(self):
        host = FakeHost()
        host.coords = [coordination("library", "happy", "agent123")]
        real = host.happy_request

        def lost_answer(path, timeout, body=None):
            if path.endswith("/send"):
                host.happy_calls.append((path, body))
                return 0, {}
            return real(path, timeout, body)

        host.happy_request = lost_answer
        ar.main([], host)
        text = (self.tmp / "latest.txt").read_text()
        self.assertIn("`coordinator-start library` senden (Anstoß evtl. schon übergeben, erst in der Sitzung nachsehen)",
                      text)
        sends = {body["id"] for path, body in host.happy_calls if path.endswith("/send")}
        self.assertEqual(1, len(sends))  # every retry reused the boot's message id

    def test_force_keeps_a_confirmed_send_of_this_boot(self):
        host = FakeHost()
        host.coords = [coordination("library", "happy", "agent123")]
        self.assertEqual(0, ar.main([], host))
        sends = [path for path, _ in host.happy_calls if path.endswith("/send")]
        self.assertEqual(1, len(sends))
        self.assertEqual(0, ar.main(["--force"], host))
        self.assertEqual(sends, [path for path, _ in host.happy_calls if path.endswith("/send")])
        self.assertIn("`coordinator-start library` gesendet", (self.tmp / "latest.txt").read_text())

    def test_long_work_note_preserves_each_coordination_and_retries_unsent_parts(self):
        host = FakeHost()
        host.coords = [coordination(f"topic-{n}", "claude", f"desk-{n}",
                                    folder="/" + "a" * 465, link="https://example.test/" + "b" * 450)
                       for n in range(9)]
        real = host.run

        def fail_second_note(cmd, timeout=600):
            result = real(cmd, timeout)
            return (1, "", "") if cmd[:2] == ["work", "note"] and len(self.notes(host)) == 2 else result

        host.run = fail_second_note
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(0, ar.main([], host))
        later = FakeHost()
        self.assertEqual(0, ar.main([], later))
        self.assertEqual(self.notes(host)[1], self.notes(later)[0])
        notes = [self.notes(host)[0][3], *(cmd[3] for cmd in self.notes(later))]
        self.assertTrue(all(len(note) <= ar.WORK_NOTE_LIMIT for note in notes))
        self.assertEqual((self.tmp / "latest.txt").read_text().rstrip(), "\n".join(notes))

    def test_owner_hints_survive_a_pass_with_pending_runs(self):
        host = FakeHost()
        outs = [(0, json.dumps({"runs": [{"run": "w1", "outcome": "pending"},
                                         {"run": "w2", "outcome": "skipped", "detail": "ran as vibe"}]}), ""),
                (0, json.dumps({"runs": [{"run": "w1", "outcome": "restarted"}]}), "")]
        real = host.run
        host.run = lambda cmd, timeout=600: outs.pop(0) if "after-boot" in cmd else real(cmd, timeout)
        self.assertEqual(0, ar.main([], host))
        self.assertIn("w2: ran as vibe", (self.tmp / "latest.txt").read_text())
        self.assertIn("w2: ran as vibe", self.notifications(host)[0][-1])

    def test_a_skipped_ssh_check_needs_keys_in_the_agent(self):
        host = FakeHost()
        del host.jobs_[ar.SSH_ADD]
        host.keys = 0
        ar.main(["--once"], host)
        self.assertFalse(any("after-boot" in c for c in host.cmds))

    def test_a_resumed_run_after_the_deadline_starts_no_agent_run(self):
        (self.tmp / "state.json").write_text(json.dumps({"boots": {str(int(BOOT)): {
            "status": "running", "first_run": BOOT + 300}}}))
        host = FakeHost(now=BOOT + 300 + 25 * 60)
        host.jobs_[ar.SSH_ADD]["last_exit"] = host.jobs_[RELAY]["last_exit"] = 0
        host.keys = 3
        self.assertEqual(1, ar.main([], host))
        self.assertFalse(any("after-boot" in c for c in host.cmds))
        self.assertIn("Frist abgelaufen", (self.tmp / "latest.txt").read_text())

    def test_an_interrupted_notification_is_sent_by_a_later_interval(self):
        host = FakeHost()
        host.tunnel_after = 10**6
        with mock.patch.object(ar, "send_pending", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                ar.main([], host)
        mem = self.state()["boots"][str(int(BOOT))]
        self.assertTrue(mem["notify_pending"] and mem["note_pending"])
        later = FakeHost(now=BOOT + 3600)
        later.tunnel_after = 10**6
        self.assertEqual(0, ar.main([], later))
        self.assertEqual(1, len(self.notifications(later)))
        self.assertEqual(1, len(self.notes(later)))

    def test_zero_keys_are_never_ok(self):
        host = FakeHost()
        host.jobs_[ar.SSH_ADD]["last_exit"] = 0
        host.keys = 0
        host.kickstart = lambda label: host.kicked.append(label) or 0  # keys stay away
        ar.main(["--once"], host)
        self.assertIn(ar.SSH_ADD, host.kicked)
        self.assertFalse(any("after-boot" in c for c in host.cmds))

    def test_exit_1_with_all_learned_keys_is_ok(self):
        (self.tmp / "state.json").write_text(json.dumps({"expected_keys": 3}))
        host = FakeHost()
        host.jobs_[RELAY]["last_exit"] = 0
        host.keys = 3  # ssh-add-keychain exit 1 although every key is loaded
        self.assertEqual(0, ar.main([], host))
        self.assertEqual([], host.kicked)

    def test_exit_1_without_a_learned_count_ends_as_a_hint(self):
        host = FakeHost()
        host.jobs_[RELAY]["last_exit"] = 0
        host.keys = 3
        host.kickstart = lambda label: host.kicked.append(label) or 0  # stays exit 1
        self.assertEqual(0, ar.main([], host))
        self.assertEqual(ar.SSH_KICKS, host.kicked.count(ar.SSH_ADD))
        self.assertIn("[Hinweis] ssh-add-keychain Exit 1", (self.tmp / "latest.txt").read_text())
        self.assertEqual(3, self.state()["expected_keys"])

    def test_a_missed_run_never_lowers_the_learned_count(self):
        (self.tmp / "state.json").write_text(json.dumps({"expected_keys": 3}))
        host = FakeHost(now=BOOT + 3 * 3600)
        host.keys = 1
        ar.main([], host)
        self.assertEqual(3, self.state()["expected_keys"])

    def test_no_hint_fallback_for_a_loader_that_never_exited(self):
        host = FakeHost()
        host.jobs_[ar.SSH_ADD]["last_exit"] = None
        host.keys = 1
        host.kickstart = lambda label: host.kicked.append(label) or 0
        ar.main([], host)
        self.assertIn("[Handgriff nötig] ssh-add-keychain", (self.tmp / "latest.txt").read_text())
        self.assertNotIn("expected_keys", self.state())

    def test_a_hint_count_is_not_used_on_the_same_boot(self):
        host = FakeHost()
        host.tunnel_after = 10**6  # another check stays open
        host.keys = 3
        host.kickstart = lambda label: host.kicked.append(label) or 0
        for _ in range(ar.SSH_KICKS + 1):
            host.t += 60
            ar.main(["--once"], host)
        self.assertNotIn("expected_keys", self.state())
        self.assertIn("[Hinweis] ssh-add-keychain", (self.tmp / "latest.txt").read_text())
        host.tunnel_after = 0
        ar.main([], host)  # the boot ends with the hint; its count is for the next boot
        self.assertEqual(3, self.state()["expected_keys"])
        host.cmds.clear()
        ar.main(["--force", "--once"], host)  # same boot: the hint's count does not make it ok
        self.assertNotIn("[ok] ssh-agent", (self.tmp / "latest.txt").read_text())
        self.assertFalse(any("after-boot" in c for c in host.cmds))
        nxt = FakeHost()
        nxt.boot_time = lambda: BOOT + 86400
        nxt.t, nxt.procs[0] = BOOT + 86400 + 300, (700, ME, BOOT + 86400 + 60, nxt.procs[0][3])
        nxt.jobs_[RELAY]["last_exit"] = 0
        nxt.keys = 3
        self.assertEqual(0, ar.main([], nxt))  # next boot: the count decides, exit 1 is fine
        self.assertEqual([], nxt.kicked)

    def test_dry_run_changes_nothing(self):
        host = FakeHost()
        self.assertEqual(1, ar.main(["--dry-run"], host))
        self.assertEqual([], host.kicked)
        self.assertFalse((self.tmp / "state.json").exists())
        self.assertIn("--dry-run", next(c for c in host.cmds if "after-boot" in c))
        self.assertEqual([], self.notes(host))

    def test_force_checks_a_handled_boot_again(self):
        host = FakeHost()
        host.jobs_[ar.SSH_ADD]["last_exit"] = host.jobs_[RELAY]["last_exit"] = 0
        host.keys = 3
        ar.main([], host)
        later = FakeHost(now=BOOT + 5 * 3600)
        later.jobs_[ar.SSH_ADD]["last_exit"] = later.jobs_[RELAY]["last_exit"] = 0
        later.keys = 3
        self.assertEqual(0, ar.main(["--force"], later))
        self.assertEqual(1, len(self.notes(later)))

    def test_browser_started_before_the_pac_server_gets_a_hint(self):
        host = FakeHost()
        host.jobs_[ar.SSH_ADD]["last_exit"] = host.jobs_[RELAY]["last_exit"] = 0
        host.keys = 3
        host.procs.append((800, ME, BOOT + 80, "/Applications/Helium.app/Contents/MacOS/Helium --restore"))
        host.procs.append((801, ME, BOOT + 80, "/Applications/Microsoft Teams.app/Contents/MacOS/MSTeams"))
        host.list_rows = [("de.wersdoerfer.coord-watchdog", None, 1), ("de.wersdoerfer.smb-mount-keeper", None, 2),
                          ("de.wersdoerfer.voice-memo-inbox", 77, 0)]
        self.assertEqual(0, ar.main([], host))
        text = (self.tmp / "latest.txt").read_text()
        self.assertIn("Helium lief vor dem PAC-Server", text)
        self.assertIn("bei 503 hinter dem Proxy", text)
        self.assertNotIn("Teams", text)
        self.assertIn("smb-mount-keeper (2)", text)
        self.assertNotIn("coord-watchdog", text)
        self.assertIn("Re-apply", self.notifications(host)[0][-1])

    def agent_account(self, host, night=False, **env):
        """The agent account's checks of one boot, and the repair commands it ran."""
        with mock.patch.dict(os.environ, env), mock.patch.object(ar, "no_deploys", lambda ts: night):
            ar.main([], host)
        checks = json.loads((self.tmp / "latest.json").read_text())["checks"]
        return [c for c in checks if c["key"] == "agent-user"], [c[2] for c in host.cmds if c[:2] == ["/bin/sh", "-c"]]

    def test_the_agent_account_is_put_back_into_its_group_once(self):
        host = FakeHost()
        host.group = "staff"
        checks, repairs = self.agent_account(host, AR_AGENT_USER_REPAIR="repair-it")
        self.assertEqual((checks[0]["status"], repairs), ("ok", ["repair-it"]))
        self.assertIn("repariert", checks[0]["text"])

    def test_a_failed_repair_of_the_agent_account_is_left_to_the_owner(self):
        host = FakeHost()
        host.group, host.repair_works = "staff", False
        checks, repairs = self.agent_account(host, AR_AGENT_USER_REPAIR="repair-it")
        self.assertEqual((checks[0]["status"], repairs), ("manual", ["repair-it"]))
        self.assertIn("Exit 1: deploy lock busy", checks[0]["text"])

    def test_the_agent_account_waits_at_night_and_names_the_command_without_a_repair(self):
        host = FakeHost()
        host.group = "staff"
        checks, repairs = self.agent_account(host, night=True, AR_AGENT_USER_REPAIR="repair-it")
        self.assertEqual((checks[0]["status"], repairs), ("wait", []))
        self.assertIn("06:45", checks[0]["text"])
        host.sleep(6 * 3600)  # a 10-minute run in the morning
        checks, repairs = self.agent_account(host, AR_AGENT_USER_REPAIR="repair-it")
        self.assertEqual((checks[0]["status"], repairs), ("ok", ["repair-it"]))

    def test_no_deploys_between_one_and_a_quarter_to_seven(self):
        at = lambda h, m: time.mktime((2026, 12, 22, h, m, 0, 0, 0, -1))
        self.assertEqual([ar.no_deploys(at(*t)) for t in ((0, 59), (1, 0), (6, 44), (6, 45))],
                         [False, True, True, False])

    def test_the_owner_gets_the_command_on_a_host_without_a_repair(self):
        host = FakeHost()
        host.group = "staff"
        checks, repairs = self.agent_account(host, AR_AGENT_USER_MANUAL="owner-command")
        self.assertEqual((checks[0]["status"], repairs), ("manual", []))
        self.assertIn("owner-command", checks[0]["text"])

    def test_no_agent_account_or_its_own_group_needs_nothing(self):
        for group, statuses in ((None, []), ("vibe", ["ok"])):
            host = FakeHost()
            host.group = group
            shutil.rmtree(self.tmp, ignore_errors=True)
            checks, repairs = self.agent_account(host, AR_AGENT_USER_REPAIR="repair-it")
            self.assertEqual(([c["status"] for c in checks], repairs), (statuses, []))

    def test_launchctl_print_is_parsed(self):
        out = ("gui/501/x = {\n\tstate = not running\n\truns = 2\n\tlast exit code = 1: Operation not permitted\n"
               "\tendpoints = {\n\t\tpid = 5\n\t}\n}\n")
        with mock.patch.object(ar, "_run", return_value=(0, out, "")):
            self.assertEqual({"pid": None, "last_exit": 1}, ar.Host().job("x"))
        with mock.patch.object(ar, "_run", return_value=(0, "\tpid = 42\n\tlast exit code = (never exited)\n", "")):
            self.assertEqual({"pid": 42, "last_exit": None}, ar.Host().job("x"))
        with mock.patch.object(ar, "_run", return_value=(113, "", "Could not find service")):
            self.assertIsNone(ar.Host().job("x"))

    def test_lstart_is_parsed(self):
        self.assertIsNotNone(ar.parse_lstart("Wed Dec 16 10:26:14 2026"))
        self.assertIsNone(ar.parse_lstart("garbage"))


class SiteFileTests(unittest.TestCase):
    """Site-specific labels come from the private site file; the environment wins over it."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="after-reboot-site-"))
        site = self.tmp / "site.env"
        site.write_text("# private values\n"
                        "AR_TUNNELS=org.example.a-tunnel, de.wersdoerfer.staging-socks\n"
                        "AR_RELAY_SYNC='de.wersdoerfer.example-relay-sync'\n"
                        "AR_LABEL_PREFIXES=org.example.\n"
                        "AR_PAC_URL=http://127.0.0.1:21444/example.pac\n"
                        "OTHER_TOOL_KEY=ignored\n")
        env = {k: v for k, v in os.environ.items() if not k.startswith("AR_")}
        env["AGENT_STUFF_SITE_ENV"] = str(site)
        self.env = mock.patch.dict(os.environ, env, clear=True)
        self.env.start()
        ar._SITE = None

    def tearDown(self):
        self.env.stop()
        ar._SITE = None
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_values_from_the_site_file(self):
        self.assertEqual(("org.example.a-tunnel", "de.wersdoerfer.staging-socks"), ar.tunnels())
        self.assertEqual("de.wersdoerfer.example-relay-sync", ar.relay_sync())
        self.assertEqual(("de.wersdoerfer.", "org.example."), ar.prefixes())
        self.assertEqual("http://127.0.0.1:21444/example.pac", ar.cfg("PAC_URL"))
        self.assertEqual("example-relay-sync", ar.short(ar.relay_sync()))

    def test_environment_wins_and_empty_disables(self):
        with mock.patch.dict(os.environ, {"AR_RELAY_SYNC": "", "AR_TUNNELS": "org.example.b"}):
            self.assertEqual("", ar.relay_sync())
            self.assertEqual(("org.example.b",), ar.tunnels())

    def test_without_a_site_file_only_neutral_defaults(self):
        with mock.patch.dict(os.environ, {"AGENT_STUFF_SITE_ENV": str(self.tmp / "missing.env")}):
            ar._SITE = None
            self.assertEqual(("de.wersdoerfer.staging-socks",), ar.tunnels())
            self.assertEqual("", ar.relay_sync())
            self.assertEqual(("de.wersdoerfer.",), ar.prefixes())
            p = ar.Pass()
            ar.check_relay(object(), {}, False, True, p)
            self.assertEqual([("relay", "skip", "kein Relay-Sync eingerichtet")],
                             [(c.key, c.status, c.text) for c in p.checks])


if __name__ == "__main__":
    unittest.main()
