"""coord-check against a fake ``work`` command: no work app, no real heartbeat, no ssh."""

import contextlib
import datetime
import io
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

TOOL = Path(__file__).resolve().parents[1]
BIN = TOOL / "bin" / "coord-check"
sys.path.insert(0, str(TOOL))
sys.path.insert(0, str(TOOL.parent / "testkit"))

import coord_check as cc  # noqa: E402
from stubs import write_stub  # noqa: E402

# Answers come from answers.json: the first key that starts the command line wins. A list is played one
# answer per call, the last one stays. {"exit", "err"} fails, {"hang"} leaves a child that keeps the pipes.
FAKE = """#!{python}
import json, os, sys
from pathlib import Path
home = Path({home!r})
line = " ".join(sys.argv[1:])
with open(home / "calls", "a") as log:
    log.write(line + "\\n")
answers = json.loads((home / "answers.json").read_text())
key = next((k for k in answers if line.startswith(k)), None)
if key is None:
    sys.exit("fake work: unexpected call: " + line)
answer = answers[key]
if isinstance(answer, list):
    count = home / ("count-" + key.replace(" ", "_").replace("/", "_"))
    n = int(count.read_text()) if count.exists() else 0
    count.write_text(str(n + 1))
    answer = answer[min(n, len(answer) - 1)]
if "hang" in answer:
    import subprocess, time  # only here: this fake starts hundreds of times
    child = subprocess.Popen(["sleep", "60"])
    (home / "child").write_text(str(child.pid))
    time.sleep(60)
if "exit" in answer:
    print(answer["err"], file=sys.stderr)
    sys.exit(answer["exit"])
print(answer["text"] if "text" in answer else json.dumps(answer))
"""

DOWN = {"exit": 1, "err": "work: connection refused"}
REPLACED = {"exit": 1, "err": "work: HTTP 412: coordination_replaced"}


def coordination(slug, session="other", projects=(), stale=False, version=1, handover=None, state=""):
    return {"slug": slug, "lead": {"session": session}, "projects": list(projects), "version": version,
            "sign_of_life": {"stale": stale}, "handover": handover, "state": state}


def entry(number, item="some-item"):
    return {"id": number, "item": item, "reason": "decision", "coordination": "garten"}


def run_record(name, item="some-item", kind="worker", age_min=0.0):
    beat = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(minutes=age_min)
    return {"name": name, "item": item, "kind": kind, "last_attempt": {"attempt_id": "abcdef0123456"},
            "current_attempt": {"heartbeat_at": beat.isoformat()}}


class Fixture(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="coord-check-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        bin_dir = self.tmp / "bin"
        bin_dir.mkdir()
        write_stub(bin_dir / "work", FAKE.format(python=sys.executable, home=str(self.tmp)))
        self.env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "COORD_CHECK_STATE": str(self.tmp / "state"),
                    "AGENT_STUFF_SITE_ENV": str(self.tmp / "no-site.env"),
                    "COORD_CHECK_LAGE": str(bin_dir / "lage")}
        write_stub(bin_dir / "lage", "#!/bin/sh\necho 'Lage: heute ist So 27.12.2026, 19:00 MEZ.'\n")
        for name in ("COORD_CHECK_LOGIN_HOST", "COORD_CHECK_LOGIN_FILES", "WORK_COORDINATION"):
            self.env.pop(name, None)
        patch = mock.patch.dict(os.environ, self.env, clear=True)
        patch.start()
        self.addCleanup(patch.stop)
        self.answers = {
            "heartbeat coordinator": {"text": "coordinator: now\npacing: codex: pool behind, 2 slots free"},
            "heartbeat coord-": {"text": "coord: now"},
            "inbox --overdue": {"entries": []},
            "inbox --coordination": {"entries": []},
            "responses": {"responses": []},
            "run list --unacknowledged": {"runs": []},
            "run list --active": {"runs": []},
            "items --runs-ended": {"items": []},
            "items --kind software": {"items": []},
            "items --needs-owner": {"items": []},
            "usage status": {"windows": [{"provider": "codex", "account": "", "window_label": "W", "stale": False}]},
            "flag list": {"flags": []},
            "coord list": {"coordinations": [coordination("stamm", "me"), coordination("garten", "me", ["beet"])]},
            "show some-item": {"item": {"project": "beet"}},
        }

    def answer(self, **changes):
        self.answers.update({k.replace("_", " "): v for k, v in changes.items()})

    def write(self):
        for old in self.tmp.glob("count-*"):
            old.unlink()
        (self.tmp / "answers.json").write_text(json.dumps(self.answers))

    def calls(self, prefix=""):
        path = self.tmp / "calls"
        return [c for c in path.read_text().splitlines() if c.startswith(prefix)] if path.exists() else []

    def args(self, topic="garten", **options):
        options = {"version": 1, "session": "me", "place": "claude host user /x", "session-pid": os.getpid(),
                   "interval-s": 0.05, "confirm-s": 0.01, "max-s": 0, "command-timeout-s": 20, **options}
        return ["loop", topic, *(part for k, v in options.items() if v is not None for part in (f"--{k}", str(v)))]

    def main(self, *argv):
        self.write()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = cc.main(list(argv))
        return code, out.getvalue()

    def loop(self, topic="garten", **options):
        return self.main(*self.args(topic, **options))

    def spawn(self, argv, **options):
        self.write()
        proc = subprocess.Popen(argv, env=self.env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True, **options)
        self.addCleanup(proc.stdout.close)
        self.addCleanup(proc.wait)
        self.addCleanup(proc.kill)
        return proc

    def until(self, condition, seconds=20):
        end = time.time() + seconds
        while not condition():
            self.assertLess(time.time(), end, "condition not reached")
            time.sleep(0.05)


def news(out):
    """What a report calls new (each `loop()` of these tests ends after one check, with the full check due)."""
    head, _, _ = out.partition("Volle Prüfung fällig")
    return [line for line in head.splitlines() if not line.startswith(("Neu (", "Lage: "))]


class LoopTests(Fixture):
    def test_no_change_ends_at_the_limit_with_a_fenced_heartbeat_per_check(self):
        code, out = self.loop(**{"max-s": 1, "interval-s": 0.3})
        self.assertEqual(code, cc.EX_DUE)
        self.assertIn("Volle Prüfung fällig", out)
        beats = self.calls("heartbeat")
        self.assertGreater(len(beats), 1)
        self.assertEqual(set(beats), {"heartbeat coord-garten --version 1 --session me --note claude host user /x"})

    def test_new_entry_ends_the_loop_before_the_limit(self):
        self.answers["inbox --coordination"] = [{"entries": []}, {"entries": [entry(7)]}]
        code, out = self.loop(**{"max-s": 600})
        self.assertEqual(code, cc.EX_NEWS)
        self.assertIn("Eingang: 7 some-item (decision)", out)
        self.assertNotIn("Volle Prüfung", out)
        self.assertIn("loop garten --version 1 --session me --place 'claude host user /x'", out)  # how to go on

    def test_open_entry_is_no_news_after_the_restart_but_comes_back_at_the_limit(self):
        self.answers["inbox --coordination"] = {"entries": [entry(7)]}
        self.assertEqual(self.loop(**{"max-s": 600})[0], cc.EX_NEWS)
        code, out = self.loop(**{"max-s": 1})
        self.assertEqual((code, news(out)), (cc.EX_DUE, []))
        self.assertIn("Eingang: 7 some-item (decision)", out)

    def test_steady_news_do_not_put_the_full_check_off(self):
        self.answers["inbox --coordination"] = {"entries": [entry(7)]}
        self.assertEqual(self.loop(**{"max-s": 600})[0], cc.EX_NEWS)
        state = self.tmp / "state/garten@1.json"
        state.write_text(json.dumps({**json.loads(state.read_text()), "full_at": time.time() - 601}))
        self.answers["inbox --coordination"] = {"entries": [entry(7), entry(8)]}
        code, out = self.loop(**{"max-s": 600})
        self.assertEqual((code, news(out)), (cc.EX_DUE, ["Eingang: 8 some-item (decision)"]))
        self.assertIn("Eingang: 7", out)
        self.assertGreater(json.loads(state.read_text())["full_at"], time.time() - 60)

    def test_settled_entry_is_no_news_and_its_return_is(self):
        found = []
        for entries in ([entry(7)], [], [entry(7)]):
            self.answers["inbox --coordination"] = {"entries": entries}
            found.append(len(news(self.loop()[1])))
        self.assertEqual(found, [1, 0, 1])

    def test_another_session_is_told_everything_again(self):
        self.answers["inbox --coordination"] = {"entries": [entry(7)]}
        found = [len(news(self.loop(session=s, version=v)[1])) for s, v in (("me", 1), ("me", 1), ("new", 2))]
        self.assertEqual(found, [1, 0, 1])

    def test_report_begins_with_the_lage_and_survives_without_it(self):
        code, out = self.loop()
        self.assertTrue(out.startswith("Lage: heute ist So 27.12.2026"), out)
        (self.tmp / "bin/lage").unlink()
        code, out = self.loop()
        self.assertTrue(out.startswith("nicht lesbar: Lage: "), out)
        self.assertEqual(self.main("once", "garten")[0], cc.EX_UNREADABLE)
        self.assertIn("coord-check", out)

    def test_the_default_wakes_the_session_before_its_cache_expires(self):
        args = cc.parser().parse_args(["loop", "garten", "--session", "me"])
        self.assertLessEqual(args.max_s + args.confirm_s, 55 * 60)

    def test_old_items_and_questions_come_with_a_full_check_once_a_week_per_topic(self):
        def ago(days):
            return (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=days)).isoformat()

        def item(slug, days, project="beet"):
            return {"slug": slug, "project": project, "updated_at": ago(days)}

        def asked(status, days):
            return {"item": {"project": "beet", "requests": [{"status": status, "created_at": ago(days)}]}}

        self.answers["items --kind software"] = {"items": [item("old", 8), item("fresh", 6), item("other", 9, "unled")]}
        self.answers["items --needs-owner"] = {"items": [item("ask-old", 0), item("ask-new", 0), item("ask-shut", 0)]}
        self.answers.update({"show ask-old": asked("open", 8), "show ask-new": asked("open", 2),
                             "show ask-shut": asked("closed", 9)})
        lines = ["Alt (über 7 Tage), Einträge, live prüfen: old",
                 "Alt (über 7 Tage), Fragen, live prüfen: ask-old"]

        def told(**options):
            code, out = self.loop(**options)
            return [line for line in out.splitlines() if "Alt" in line]

        self.answers["inbox --coordination"] = {"entries": [entry(7)]}
        self.assertEqual(told(**{"max-s": 600}), [])  # news only, no full check
        software = self.answers["items --kind software"]
        self.answers["items --kind software"] = DOWN
        self.assertEqual(told(), ["nicht lesbar: Alt, Einträge: work items: work: connection refused", lines[1]])
        self.answers["items --kind software"] = software
        self.assertEqual(told(), lines)
        self.assertEqual(told(), [])
        self.assertEqual(told(version=2, session="new"), [])  # a handover does not repeat them
        week_ago = time.time() - 7 * 86400 - 1
        os.utime(self.tmp / "state/garten.old", (week_ago, week_ago))
        self.assertEqual(told(), lines)

    def test_flicker_is_not_reported(self):
        self.answers["inbox --coordination"] = [{"entries": [entry(7)]}, {"entries": []}]
        self.assertEqual(news(self.loop()[1]), [])

    def test_entry_seen_only_after_a_failed_reading_waits_for_the_next_check(self):
        self.answers["inbox --coordination"] = [DOWN, {"entries": [entry(7)]}]
        self.assertEqual([len(news(self.loop()[1])), len(news(self.loop()[1]))], [0, 0])
        self.answers["inbox --coordination"] = {"entries": [entry(7)]}
        self.assertEqual(len(news(self.loop()[1])), 1)

    def test_full_check_lists_the_state_at_the_limit_not_of_the_last_check(self):
        self.answers["inbox --coordination"] = {"entries": [entry(7)]}
        self.loop()
        self.answers["inbox --coordination"] = [{"entries": [entry(7)]}, {"entries": []}]
        code, out = self.loop(**{"max-s": 3, "interval-s": 60})
        self.assertEqual(code, cc.EX_DUE)
        self.assertNotIn("Eingang: 7", out)

    def test_short_outage_is_silent_and_forgets_nothing(self):
        self.answers["inbox --coordination"] = {"entries": [entry(7)]}
        self.loop()
        for broken in (DOWN, {"text": "<html>"}, {"entries": [], "truncated": True}, {"text": '{"entries": [{}]}'}):
            for answer in (broken, {"entries": [entry(7)]}):  # readable again: neither lost nor new
                self.answers["inbox --coordination"] = answer
                self.assertEqual(news(self.loop()[1]), [])

    def test_lasting_outage_is_reported_once_across_restarts(self):
        self.answers["responses"] = DOWN
        found = [self.loop()[1] for _ in range(4)]
        line = "Antworten: seit mindestens 3 Prüfungen nicht lesbar"
        self.assertEqual([news(out) for out in found], [[], [], [line], []])
        self.assertIn("connection refused", found[2])
        self.assertIn(line, found[3])  # still in the list of what is open

    def test_lasting_heartbeat_failure_is_reported(self):
        self.answers["heartbeat coord-"] = DOWN
        self.assertEqual([len(news(self.loop()[1])) for _ in range(4)], [0, 0, 1, 0])

    def test_replaced_coordination_ends_at_once(self):
        self.answers["heartbeat coord-"] = REPLACED
        code, out = self.loop("stamm", **{"max-s": 60})
        self.assertEqual(code, cc.EX_REPLACED)
        self.assertIn("coordination_replaced", out)
        self.assertEqual(len(self.calls()), 1)  # nothing after the refusal, no `coordinator` heartbeat either

    def test_proposed_session_sends_nothing_and_wakes_after_the_confirmation(self):
        options = {"version": None, "place": None, "session": "new"}
        self.assertEqual(news(self.loop(**options)[1]), [])
        self.answers["coord list"] = {"coordinations": [coordination("garten", "new", version=2)]}
        self.assertEqual(news(self.loop(**options)[1]), ["Übernahme: diese Sitzung führt jetzt garten@2"])
        self.assertEqual(self.calls("heartbeat"), [])


class ProcessTests(Fixture):
    def test_hanging_command_is_ended_with_its_children(self):
        self.answers["responses"] = {"hang": True}
        started = time.time()
        code, out = self.main("once", "garten", "--command-timeout-s", "2")
        self.assertEqual(code, cc.EX_UNREADABLE)
        self.assertIn("nicht lesbar: Antworten: work: keine Antwort nach 2 s", out)
        self.assertLess(time.time() - started, 30)
        child = (self.tmp / "child").read_text()
        self.until(lambda: subprocess.run(["ps", "-p", child], capture_output=True).returncode)

    def test_second_instance_is_refused_and_status_sees_the_first(self):
        mine = ("status", "garten", "--session", "me", "--version", "1")
        self.assertEqual(self.main(*mine)[0], 1)
        first = self.spawn([sys.executable, str(BIN), *self.args(**{"max-s": 60, "interval-s": 60})])
        self.until(lambda: self.calls("items"))
        self.assertEqual(self.main(*mine), (0, "läuft\n"))
        # Neither another topic nor the session that takes over is held up by this loop.
        self.assertEqual(self.main("status", "stamm", "--session", "me", "--version", "1")[0], 1)
        self.assertEqual(self.main("status", "garten", "--session", "new")[0], 1)
        self.assertEqual(self.loop(version=None, place=None, session="new")[0], cc.EX_DUE)
        with mock.patch.object(cc, "LOCK_WAIT_S", 0.1):
            code, out = self.loop()
        self.assertEqual(code, cc.EX_RUNNING)
        self.assertIn("läuft hier schon", out)
        self.assertEqual(len(self.calls("heartbeat")), 1)
        first.send_signal(signal.SIGTERM)
        self.assertEqual(first.wait(20), 143)
        self.assertEqual(self.main(*mine)[0], 1)

    def test_dead_session_ends_the_loop_without_another_heartbeat(self):
        session = subprocess.Popen(["sleep", "60"])
        self.addCleanup(session.wait)
        self.addCleanup(session.kill)
        quick = ("import sys; sys.path.insert(0, sys.argv.pop(1)); import coord_check as cc\n"
                 "cc.TICK_S = 0.2; sys.exit(cc.main(sys.argv[1:]))")  # how often it looks at its session
        loop = self.spawn([sys.executable, "-c", quick, str(TOOL), *self.args(**{
            "session-pid": session.pid, "max-s": 60, "interval-s": 60})])
        self.until(lambda: self.calls("items"))
        session.kill()
        session.wait()
        self.assertEqual(loop.wait(20), cc.EX_SESSION_GONE)
        self.assertEqual(len(self.calls("heartbeat")), 1)

    def test_reused_process_number_counts_as_a_dead_session(self):
        session = cc.Session(os.getpid())
        session.check()
        session.started = "Thu Jan  1 00:00:00 1970"
        self.assertRaises(cc.SessionGone, session.check)

    def test_session_is_the_ancestor_called_claude(self):
        claude = self.tmp / "claude"
        claude.symlink_to("/bin/bash")
        code = f"import sys; sys.path.insert(0, {str(TOOL)!r}); import coord_check; print(coord_check.session_process())"
        proc = self.spawn([str(claude), "-c", 'sh -c \'"$0" -c "$1"; :\' "$0" "$1"; :', sys.executable, code])
        self.assertEqual(proc.communicate(timeout=20)[0].strip(), str(proc.pid))

    def test_loop_without_a_session_is_refused(self):
        with mock.patch.object(cc, "session_process", return_value=None), self.assertRaises(SystemExit) as caught, \
                contextlib.redirect_stderr(io.StringIO()):
            self.loop(**{"session-pid": None})
        self.assertEqual(caught.exception.code, cc.EX_USAGE)


class StateTests(Fixture):
    def once(self, topic):
        code, out = self.main("once", topic)
        self.assertEqual(self.calls("heartbeat"), [])
        self.assertEqual(code, 0, out)
        return [line for line in out.splitlines() if not line.startswith("Lage: ")]

    def test_nothing_open(self):
        self.assertEqual(self.once("stamm"), ["nichts offen"])
        self.assertFalse((self.tmp / "state").exists())

    def test_rows_go_to_the_coordination_that_leads_the_items_project(self):
        self.answer(show_orphan={"item": {"project": "unled"}}, show_lost=DOWN)
        unborn = run_record("unborn", age_min=30)
        unborn["current_attempt"] = {"heartbeat_at": None, "started_at": unborn["current_attempt"]["heartbeat_at"]}
        self.answers["responses"] = {"responses": [{"id": 1, "item": "some-item"}, {"id": 2, "item": "orphan"}]}
        self.answers["run list --unacknowledged"] = {"runs": [
            run_record("w-beet"), run_record("w-orphan", "orphan"), run_record("w-lost", "lost"),
            run_record("merge-x", kind="clerk")]}
        self.answers["run list --active"] = {"runs": [run_record("slow", age_min=30), run_record("fine", age_min=2),
                                                      unborn, {**run_record("queued"), "current_attempt": None}]}
        self.answers["items --runs-ended"] = {"items": [{"slug": "a", "stage": "pushed", "project": "garten"},
                                                        {"slug": "b", "stage": "pushed", "project": "unled"}]}
        self.assertEqual(self.once("garten"), [
            "Antworten: 1 some-item", "Lauf nicht quittiert: w-beet abcdef01", "Lauf nicht quittiert: w-lost abcdef01",
            "Lauf ohne Lebenszeichen: slow", "Lauf ohne Lebenszeichen: unborn", "Läufe beendet, Eintrag offen: a (pushed)"])
        self.assertEqual(self.once("stamm"), [
            "Antworten: 2 orphan", "Lauf nicht quittiert: merge-x abcdef01", "Lauf nicht quittiert: w-lost abcdef01",
            "Lauf nicht quittiert: w-orphan abcdef01", "Läufe beendet, Eintrag offen: b (pushed)"])

    def test_stamm_also_watches_the_pipeline(self):
        self.answers["inbox --overdue"] = {"entries": [entry(9)]}
        self.answers["usage status"] = {"windows": [
            {"provider": "claude", "account": "", "window_label": "Weekly", "stale": True},
            {"provider": "codex", "account": "", "window_label": "Weekly", "stale": False}]}
        self.answers["flag list"] = {"flags": [
            {"name": "dispatch_paused", "value": "true", "active": True},
            {"name": "account_override", "value": "x", "active": False},
            {"name": "cutover_at", "value": "2026-01-01T00:00:00+00:00", "active": True}]}
        self.answers["coord list"] = {"coordinations": [
            coordination("stamm", stale=True), coordination("garten", stale=True, handover={"id": 4}),
            coordination("keller", session="", stale=True)]}
        self.assertEqual(self.once("stamm"), [
            "Eingang überfällig: 9 some-item bei garten", "Verbrauch: claude/- Weekly: veraltet",
            "Schalter: dispatch_paused=true", "Koordination still: garten", "Übergabe offen: garten: Vorschlag 4"])
        self.assertIn("run list --unacknowledged --since 2026-01-01T00:00:00+00:00 --json", self.calls())

    def test_missing_usage_readings_are_no_good_news(self):
        self.answers["usage status"] = {"windows": []}
        self.assertEqual(self.once("stamm"), ["Verbrauch: keine Messwerte"])

    def test_stamm_loop_beats_for_the_pipeline_and_passes_the_pacing_on(self):
        code, out = self.loop("stamm")
        self.assertEqual(code, cc.EX_DUE)
        self.assertIn("pacing: codex: pool behind, 2 slots free", out)
        self.assertEqual([c.split()[1] for c in self.calls("heartbeat")], ["coord-stamm", "coordinator"])

    def test_journal_watches_urgent_nominations(self):
        self.answers["coord list"] = {"coordinations": [coordination("garten", state=(
            "Offen: dringend\nFür Jochen: a | Giessen? | welkt | ja | dringend\nFür Jochen: b | Saat? | - | ja"))]}
        self.assertEqual(self.once("journal"), ["Dringend: garten: Für Jochen: a | Giessen? | welkt | ja | dringend"])

    def test_logins_come_from_the_private_site_file(self):
        ssh = self.tmp / "bin/ssh"
        ssh.write_text(f"#!/bin/sh\necho \"$@\" >{self.tmp}/ssh-args\n"
                       "echo '/var/x/login-a.json:\"status\": \"ok\"'\necho '/var/x/login-b.json:\"status\": \"expired\"'\n")
        ssh.chmod(0o755)
        site = self.tmp / "no-site.env"
        site.write_text("COORD_CHECK_LOGIN_HOST=user@example.org\nCOORD_CHECK_LOGIN_FILES=/var/x/login-*.json\n")
        self.assertEqual(self.once("stamm"), ["Anmeldung: login-b.json: expired"])
        self.assertIn("user@example.org", (self.tmp / "ssh-args").read_text())
        self.assertEqual(self.once("garten"), ["nichts offen"])


if __name__ == "__main__":
    unittest.main()
