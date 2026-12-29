import contextlib
import datetime
import fcntl
import getpass
import io
import json
import os
import socket
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import lage  # noqa: E402

SUNDAY = datetime.datetime(2026, 12, 27, 18, 0, tzinfo=datetime.timezone.utc)  # 19:00 in Berlin
KATHARINA = "approval.claude-katharina"


def flag(name=KATHARINA, value="erlaubt: alle Arbeiten", start="2026-12-23T08:00:00+00:00",
         end="2026-12-24T19:00:00+00:00", reason="Jochen, 23.12.2026: „bis Reset“"):
    return {"name": name, "value": value, "starts_at": start, "expires_at": end, "reason": reason}


def window(account="katharina", used=1.0, resets="2026-12-31T19:00:00+00:00", observed="2026-12-27T17:55:00+00:00",
           provider="claude", label="Weekly · all models"):
    return {"provider": provider, "account": account, "window_label": label, "percent_used": used,
            "resets_at": resets, "observed_at": observed}


def lead(slug, client, session, host=None):
    return {"slug": slug, "lead": {"client": client, "session": session, "user": getpass.getuser(),
                                   "host": host or socket.gethostname().split(".")[0]}}


def data(flags=(), usage=(), coordinations=(), read_at=SUNDAY):
    return {"flags": list(flags), "usage": list(usage), "coordinations": list(coordinations),
            "read_at": {part: read_at.isoformat() for part in lage.PARTS}}


def line(text, start):
    return next(x for x in text.splitlines() if x.strip().startswith(start))


class Text(unittest.TestCase):
    def test_deadline_of_thursday_20_oclock_on_sunday_at_19(self):
        text = lage.render(data([flag()]), SUNDAY)
        self.assertTrue(text.startswith("Lage: heute ist So 27.12.2026, 19:00 MEZ.\n"))
        found = line(text, "Freigabe allgemein: ABGELAUFEN")
        self.assertIn("gilt nicht mehr", found)
        self.assertIn("bis Do 24.12.2026, 20:00 MEZ", found)
        self.assertNotIn("ERLAUBT", text)

    def test_same_approval_on_thursday_before_and_after_the_deadline(self):
        before = datetime.datetime(2026, 12, 24, 18, 59, tzinfo=datetime.timezone.utc)
        self.assertIn("ERLAUBT: alle Arbeiten", lage.render(data([flag()]), before))
        self.assertIn("ABGELAUFEN", lage.render(data([flag()]), before + datetime.timedelta(minutes=1)))

    def test_ended_general_approval_and_one_subject_that_goes_on(self):
        subject = flag(KATHARINA + ".rekorder", "erlaubt: Rekorder", "2026-12-27T10:00:00+00:00", None)
        text = lage.render(data([flag(), subject]), SUNDAY)
        self.assertIn("Freigabe allgemein: ABGELAUFEN", text)
        self.assertIn("Freigabe „rekorder“: ERLAUBT: Rekorder (seit So 27.12.2026, 11:00 MEZ, kein Ende genannt)", text)

    def test_unknown_blocked_future_and_long_ended(self):
        text = lage.render(data(), SUNDAY)
        self.assertEqual(text.count("Freigabe allgemein: UNBEKANNT"), 3)
        self.assertIn("GESPERRT: neue Läufe", lage.render(data([flag(value="gesperrt: neue Läufe", end=None)]), SUNDAY))
        future = flag(start="2026-12-28T08:00:00+00:00", end=None)
        self.assertIn("GILT NOCH NICHT", lage.render(data([future]), SUNDAY))
        later = SUNDAY + datetime.timedelta(days=30)
        self.assertEqual(lage.render(data([flag()]), later).count("UNBEKANNT"), 3)

    def test_usage_reset_and_age(self):
        text = lage.render(data(usage=[window(), window(label="Weekly · Fable", used=77.0)]), SUNDAY)
        self.assertIn("- claude-katharina (Pool claude-katharina): 1 % der Woche verbraucht (gemessen vor 5 min); "
                      "nächstes Wochen-Reset Do 31.12.2026, 20:00 MEZ.", text)
        self.assertNotIn("77", text)
        self.assertIn("Codex (Pool codex): Verbrauch unbekannt (keine Messung)", text)
        old = lage.render(data(usage=[window(observed="2026-12-27T10:00:00+00:00")]), SUNDAY)
        self.assertIn("VERALTET, gemessen So 27.12.2026, 11:00 MEZ", old)

    def test_reading_from_before_the_reset_is_no_reading(self):
        text = lage.render(data(usage=[window(used=97.0, resets="2026-12-24T19:00:00+00:00",
                                              observed="2026-12-24T18:55:00+00:00")]), SUNDAY)
        self.assertIn("Verbrauch unbekannt: Wochen-Reset war Do 24.12.2026, 20:00 MEZ", text)
        self.assertNotIn("97", text)

    def test_summer_time(self):
        self.assertEqual(lage.when(datetime.datetime(2026, 7, 1, 10, tzinfo=datetime.timezone.utc)),
                         "Mi 01.07.2026, 12:00 MESZ")

    def test_old_cache_is_said(self):
        text = lage.render(data(read_at=SUNDAY - datetime.timedelta(hours=2)), SUNDAY)
        self.assertIn("ACHTUNG: Work-App nicht gelesen", text)
        self.assertIn("So 27.12.2026, 17:00 MEZ", text)


class Commands(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.task = self.dir / "task"
        self.task.mkdir()
        self.folders = {"happy1": str(self.task)}
        self.answers = {"usage": {"usage": [window()]}, "flag": {"flags": [flag()]},
                        "coord": {"coordinations": [lead("projekte", "happy", "happy1"), lead("stamm", "claude", "c1"),
                                                    lead("fern", "claude", "c2", "elsewhere.invalid")]}}
        for patch in (mock.patch.dict(os.environ, {"LAGE_STATE": str(self.dir / "state")}),
                      mock.patch.object(lage, "work", self.work),
                      mock.patch.object(lage, "happy_folders", lambda: self.get_folders())):
            patch.start()
            self.addCleanup(patch.stop)

    def get_folders(self):
        if self.folders is None:
            raise lage.Failed("Happy: weg")
        return self.folders

    def work(self, *argv):
        answer = self.answers[argv[0]]
        if answer is None:
            raise lage.Failed("work: weg")
        return answer

    def refresh(self, now=SUNDAY):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            return lage.refresh(now), err.getvalue()

    def hook(self, session, now=SUNDAY):
        out = io.StringIO()
        with mock.patch("sys.stdin", io.StringIO(json.dumps({"session_id": session}))), \
                contextlib.redirect_stdout(out):
            self.assertEqual(lage.hook(now), 0)
        return out.getvalue()

    def test_happy_and_claude_leads_get_the_text_others_do_not(self):
        self.assertEqual(self.refresh(), (0, ""))
        happy = (self.task / "AGENTS.md").read_text()
        self.assertTrue(happy.startswith(lage.MARK))
        self.assertIn("heute ist So 27.12.2026, 19:00 MEZ", happy)
        self.assertIn("ABGELAUFEN", happy)
        self.assertIn("ABGELAUFEN", self.hook("c1"))
        self.assertEqual(self.hook("worker"), "")
        self.assertEqual(self.hook("c2"), "")
        self.assertEqual(self.hook("happy1"), "")

    def test_hook_uses_the_present_time_not_the_cached_one(self):
        self.refresh()
        self.assertIn("heute ist Mo 28.12.2026, 08:00 MEZ", self.hook("c1", SUNDAY + datetime.timedelta(hours=13)))

    def test_unreadable_part_keeps_its_last_state_and_goes_stale(self):
        self.refresh()
        self.answers["flag"] = None
        later = SUNDAY + datetime.timedelta(hours=1)
        code, err = self.refresh(later)
        self.assertEqual(code, 1)
        self.assertIn("work: weg", err)
        text = (self.task / "AGENTS.md").read_text()
        self.assertIn("nicht gelesen (flags), letzter Stand So 27.12.2026, 19:00 MEZ", text)
        self.assertIn("ABGELAUFEN", text)

    def test_rows_it_cannot_show_do_not_replace_good_ones(self):
        self.refresh()
        self.answers["flag"] = {"flags": [{"name": KATHARINA}]}
        self.assertEqual(self.refresh()[0], 1)
        self.assertIn("ABGELAUFEN", self.hook("c1"))

    def test_incomplete_register_rows_keep_the_known_leads_and_the_rest_fresh(self):
        self.refresh()
        self.answers["coord"] = {"coordinations": [{"slug": "projekte"}]}
        self.answers["flag"] = {"flags": []}
        self.assertEqual(self.refresh()[0], 1)
        self.assertIn("UNBEKANNT", self.hook("c1"))
        self.assertNotIn("ABGELAUFEN", (self.task / "AGENTS.md").read_text())

    def test_register_never_read_is_said_in_every_session(self):
        self.answers["coord"] = None
        self.assertEqual(self.refresh()[0], 1)
        text = self.hook("c1")
        self.assertIn("nicht gelesen", text)
        self.assertNotIn("ABGELAUFEN", text)  # an unknown session does not get the owner's words

    def test_registered_host_may_carry_a_domain(self):
        host = socket.gethostname().split(".")[0].upper() + ".local"
        self.answers["coord"] = {"coordinations": [lead("stamm", "claude", "c1", host)]}
        self.refresh()
        self.assertIn("Lage: ", self.hook("c1"))

    def test_refresh_waits_for_a_running_one(self):
        self.refresh()
        with open(self.dir / "state/lage.lock", "a") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            other = threading.Thread(target=self.refresh, args=(SUNDAY + datetime.timedelta(hours=1),))
            other.start()
            other.join(0.2)
            self.assertTrue(other.is_alive())
            self.assertIn("19:00", (self.task / "AGENTS.md").read_text())
        other.join(5)
        self.assertIn("20:00 MEZ.", (self.task / "AGENTS.md").read_text())

    def test_foreign_agents_file_stays(self):
        (self.task / "AGENTS.md").write_text("meins")
        self.assertEqual(self.refresh()[0], 1)
        self.assertEqual((self.task / "AGENTS.md").read_text(), "meins")

    def test_file_goes_with_the_lead_and_stays_while_happy_is_away(self):
        self.refresh()
        self.folders = None
        self.assertEqual(self.refresh(SUNDAY + datetime.timedelta(minutes=5))[0], 1)
        self.assertIn("19:05", (self.task / "AGENTS.md").read_text())
        self.answers["coord"] = {"coordinations": []}
        self.assertEqual(self.refresh()[0], 0)
        self.assertFalse((self.task / "AGENTS.md").exists())

    def test_a_file_that_could_not_be_deleted_goes_with_the_next_run(self):
        self.refresh()
        self.answers["coord"] = {"coordinations": []}
        path = self.task / "AGENTS.md"
        for _ in range(2):
            with mock.patch.object(Path, "unlink", side_effect=PermissionError("not now")):
                self.assertIn("not now", self.refresh()[1])
        self.assertEqual((0, False), (self.refresh()[0], path.exists()))
        # one that somebody else took over in between stays
        path.write_text(lage.MARK)
        with mock.patch.object(lage, "load", return_value={"happy_files": {"agent": str(path)}}), \
                mock.patch.object(Path, "unlink", side_effect=PermissionError("not now")):
            self.refresh()
        path.write_text("meins")
        self.assertEqual((0, "meins"), (self.refresh()[0], path.read_text()))

    def test_hook_without_cache_says_the_date_and_that_nothing_is_known(self):
        text = self.hook("c1")
        self.assertIn("heute ist So 27.12.2026, 19:00 MEZ", text)
        self.assertIn("nicht gelesen", text)


if __name__ == "__main__":
    unittest.main()
