"""coord-check: the periodic check of a coordination as a background command of its session.

``loop`` sends the coordination's fenced heartbeat every 30 minutes, reads what needs the coordination
and compares it with what the session was already told. It ends when something new is confirmed; the end
of a background command wakes the session, which acts and starts it again. At the latest ``--max-s``
after the last full check (also across restarts, and before the time limit of background commands) it
ends with everything still open: the full check is due, a point the session was told about but did not
settle comes back, and the heartbeat never vouches for longer for a session that takes no turn.

``once`` prints the present state and changes nothing. ``status`` says whether a loop runs here.

Python 3 stdlib only (3.9+). See README.md.
"""

from __future__ import annotations

import argparse
import datetime
import fcntl
import json
import os
import re
import shlex
import signal
import subprocess
import sys
import time
from pathlib import Path

EX_NEWS = 0  # loop: something new; once: everything readable; status: a loop runs
EX_UNREADABLE = 1  # once: a part of the state could not be read; status: no loop runs
EX_USAGE = 2
EX_REPLACED = 3  # the owner handed the coordination to another session
EX_DUE = 4  # the full check is due (--max-s); the output holds everything open
EX_SESSION_GONE = 5
EX_RUNNING = 6  # this coordination's loop already runs on this host

STAMM = "stamm"
JOURNAL = "journal"
BEAT = "Lebenszeichen"
OUTAGE_CHECKS = 3  # consecutive checks a part must be unreadable before that is news
HUNG_RUN_S = 15 * 60
OLD_S = 7 * 86400  # an item or question untouched this long is old; also how often a topic is told
OLD_STAGES = "designed,prototype,implementing,reviewed,local,pushed,blocked"
LOCK_WAIT_S = 15  # a loop whose session just died needs a moment to notice
TICK_S = 5.0  # how often a waiting loop looks at its session
OWNER_FLAGS = ("dispatch_paused", "account_override")
URGENT = re.compile(r"^\s*Für Jochen:.*\|\s*dringend\s*$")


class Unreadable(Exception):
    pass


class Replaced(Exception):
    pass


class SessionGone(Exception):
    pass


def run(argv: list[str], timeout: float, env: dict | None = None) -> tuple[int, str, str]:
    """Run a command in a process group of its own, so that a hanging one ends with its children."""
    try:
        proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                encoding="utf-8", errors="replace", env=env, start_new_session=True)
    except OSError as exc:
        raise Unreadable(f"{argv[0]}: {exc.strerror}") from exc
    try:
        out, err = proc.communicate(timeout=timeout)
        return proc.returncode, out, err
    except subprocess.TimeoutExpired as exc:
        raise Unreadable(f"{argv[0]}: keine Antwort nach {timeout:g} s") from exc
    finally:
        if proc.returncode is None:  # a timeout, or a signal that ends this process
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                pass
            proc.wait()
            proc.stdout.close()
            proc.stderr.close()


def site_value(name: str) -> str:
    """``name`` from the environment, else from the private site file (``~/.config/agent-stuff/site.env``,
    ``AGENT_STUFF_SITE_ENV`` names another), else empty."""
    if name in os.environ:
        return os.environ[name]
    path = Path(os.environ.get("AGENT_STUFF_SITE_ENV") or Path.home() / ".config/agent-stuff/site.env")
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return ""
    for line in lines:
        key, sep, value = line.strip().partition("=")
        if sep and key.strip() == name:
            return value.strip().strip("'\"")
    return ""


# --- the session this loop belongs to


def age_s(iso: str) -> float:
    then = datetime.datetime.fromisoformat(iso.replace("Z", "+00:00"))
    return (datetime.datetime.now(datetime.timezone.utc) - then).total_seconds()


def ps(pid: int, field: str) -> str:
    done = subprocess.run(["ps", "-o", f"{field}=", "-p", str(pid)], stdin=subprocess.DEVNULL, capture_output=True,
                          text=True, env={**os.environ, "LC_ALL": "C"})
    return done.stdout.strip()


def session_process() -> int | None:
    """The nearest ancestor called ``claude``: the process of the session that started this command."""
    pid = os.getppid()
    while pid > 1:
        if os.path.basename(ps(pid, "comm")) == "claude":
            return pid
        parent = ps(pid, "ppid")
        pid = int(parent) if parent.isdigit() else 0
    return None


class Session:
    def __init__(self, pid: int):
        self.pid = pid
        self.started = ps(pid, "lstart")
        if not self.started:
            raise SessionGone

    def check(self) -> None:
        """Raise when the process is gone, also when its number now belongs to another one."""
        if ps(self.pid, "lstart") != self.started:
            raise SessionGone

    def wait(self, seconds: float) -> None:
        # Wall clock: after the Mac slept, the next heartbeat is due at once.
        end = time.time() + seconds
        while (left := end - time.time()) > 0:
            self.check()
            time.sleep(min(TICK_S, left))
        self.check()


# --- what the coordination has to see


class Reader:
    """One reading of the work app. ``sections()`` maps each part to its lines, or to the ``Unreadable``."""

    def __init__(self, args):
        self.args = args
        self.topic = args.topic
        self.cache: dict[tuple, object] = {}

    def rows(self, key: str, *argv: str) -> list[dict]:
        """The list ``key`` of a ``work ... --json`` answer; anything else is unreadable."""
        if argv not in self.cache:
            try:
                self.cache[argv] = self.answer(key, argv)
            except Unreadable as exc:
                self.cache[argv] = exc
        found = self.cache[argv]
        if isinstance(found, Unreadable):
            raise found
        return found

    def answer(self, key: str, argv: tuple[str, ...]) -> list[dict]:
        # The exit code does not decide: `usage status` fails on purpose while a reading is stale.
        _, out, err = run(["work", *argv, "--json"], self.args.command_timeout_s)
        try:
            data = json.loads(out)
            found = data[key]
        except (ValueError, KeyError, TypeError):
            detail = (err.strip() or out.strip() or "leere Antwort").splitlines()[0]
            raise Unreadable(f"work {argv[0]}: {detail[:160]}") from None
        if data.get("truncated") or not isinstance(found, list):
            raise Unreadable(f"work {argv[0]}: unvollständige Antwort")
        return found

    def item(self, slug: str) -> dict:
        key = ("show", slug)
        if key not in self.cache:
            try:
                _, out, _ = run(["work", "show", slug, "--json"], self.args.command_timeout_s)
                self.cache[key] = json.loads(out)["item"]
            except Unreadable as exc:
                self.cache[key] = exc
            except (ValueError, KeyError, TypeError):
                self.cache[key] = Unreadable(f"work show {slug}: unerwartete Antwort")
        found = self.cache[key]
        if isinstance(found, Unreadable):
            raise found
        return found

    def coordinations(self) -> list[dict]:
        return self.rows("coordinations", "coord", "list")

    def flags(self) -> dict[str, str]:
        return {f["name"]: f["value"] for f in self.rows("flags", "flag", "list") if f["active"]}

    def mine(self, slug: str | None, project: str | None = None) -> bool:
        """Whether an item belongs to this coordination; the Stamm covers projects without a lead."""
        if project is None and slug:
            try:
                project = self.item(slug)["project"]
            except (Unreadable, KeyError):
                return True  # better one line too many than one that nobody sees
        for c in self.coordinations():
            if (c["lead"] or {}).get("session") and (project == c["slug"] or project in c["projects"]):
                return c["slug"] == self.topic
        return self.topic == STAMM

    def my_run(self, r: dict) -> bool:
        return self.topic == STAMM if r["kind"] == "clerk" else self.mine(r["item"])

    def inbox(self):
        return [f"{e['id']} {e['item']} ({e['reason']})"
                for e in self.rows("entries", "inbox", "--coordination", self.topic)]

    def responses(self):
        return [f"{r['id']} {r['item']}" for r in self.rows("responses", "responses") if self.mine(r["item"])]

    def unacknowledged(self):
        since = self.flags().get("cutover_at")
        found = self.rows("runs", "run", "list", "--unacknowledged", *(["--since", since] if since else []))
        return [f"{r['name']} {((r['last_attempt'] or {}).get('attempt_id') or '')[:8]}".strip()
                for r in found if self.my_run(r)]

    def hung(self):
        lines = []  # an attempt that never sent a heartbeat counts from its start; a queued run has none
        for r in self.rows("runs", "run", "list", "--active"):
            attempt = r["current_attempt"] or {}
            beat = attempt.get("heartbeat_at") or attempt.get("started_at")
            if not beat:
                continue
            if age_s(beat) > HUNG_RUN_S and self.my_run(r):
                lines.append(r["name"])
        return lines

    def runs_ended(self):
        return [f"{i['slug']} ({i['stage']})" for i in self.rows("items", "items", "--runs-ended")
                if self.mine(i["slug"], i["project"])]

    def overdue(self):
        return [f"{e['id']} {e['item']} bei {e['coordination']}" for e in self.rows("entries", "inbox", "--overdue")]

    def usage(self):
        windows = self.rows("windows", "usage", "status", "--max-age", "45m")
        return [f"{w['provider']}/{w['account'] or '-'} {w['window_label']}: veraltet"
                for w in windows if w["stale"]] if windows else ["keine Messwerte"]

    def switches(self):
        return [f"{name}={value}" for name, value in self.flags().items() if name in OWNER_FLAGS]

    def silent(self):
        return [c["slug"] for c in self.coordinations() if c["slug"] != self.topic
                and (c["lead"] or {}).get("session") and c["sign_of_life"]["stale"]]

    def handovers(self):
        return [f"{c['slug']}: Vorschlag {c['handover']['id']}" for c in self.coordinations() if c["handover"]]

    def urgent(self):
        return [f"{c['slug']}: {line.strip()}" for c in self.coordinations()
                for line in (c["state"] or "").splitlines() if URGENT.match(line)]

    def logins(self):
        """Status files of the login checks on another host: every one that is not ``ok``."""
        host, files = site_value("COORD_CHECK_LOGIN_HOST"), site_value("COORD_CHECK_LOGIN_FILES")
        code, out, err = run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", host,
                              f"grep -HoE '\"status\": *\"[^\"]*\"' {files}"], self.args.command_timeout_s)
        if code:
            raise Unreadable(f"Anmeldeprüfung: {(err.strip() or 'kein Status gefunden').splitlines()[0][:160]}")
        found = [line.rsplit("/", 1)[-1].partition(":") for line in out.splitlines()]
        return [f"{name}: {status.split(chr(34))[3]}" for name, _, status in found if not status.endswith('"ok"')]

    def old_items(self):
        return [i["slug"] for i in self.rows("items", "items", "--kind", "software", "--stage", OLD_STAGES)
                if age_s(i["updated_at"]) > OLD_S and self.mine(i["slug"], i["project"])]

    def old_questions(self):
        return [i["slug"] for i in self.rows("items", "items", "--needs-owner") if self.mine(i["slug"], i["project"])
                and any(q["status"] == "open" and age_s(q["created_at"]) > OLD_S
                        for q in self.item(i["slug"])["requests"])]

    def takeover(self):
        for c in self.coordinations():
            if c["slug"] == self.topic and (c["lead"] or {}).get("session") == self.args.session:
                return [f"diese Sitzung führt jetzt {self.topic}@{c['version']}"]
        return []

    def parts(self) -> dict:
        if self.args.command == "loop" and self.args.version is None:
            return {"Übernahme": self.takeover}
        parts = {"Eingang": self.inbox, "Antworten": self.responses, "Lauf nicht quittiert": self.unacknowledged,
                 "Lauf ohne Lebenszeichen": self.hung, "Läufe beendet, Eintrag offen": self.runs_ended}
        if self.topic == STAMM:
            parts.update({"Eingang überfällig": self.overdue, "Verbrauch": self.usage, "Schalter": self.switches,
                          "Koordination still": self.silent, "Übergabe offen": self.handovers})
            if site_value("COORD_CHECK_LOGIN_HOST") and site_value("COORD_CHECK_LOGIN_FILES"):
                parts["Anmeldung"] = self.logins
        if self.topic == JOURNAL:
            parts["Dringend"] = self.urgent
        return parts

    def sections(self, parts: dict | None = None) -> dict:
        found = {}
        for name, read in (self.parts() if parts is None else parts).items():
            try:
                found[name] = sorted(set(read()))
            except Unreadable as exc:
                found[name] = exc
            except (KeyError, TypeError, ValueError, AttributeError, IndexError) as exc:
                found[name] = Unreadable(f"unerwartete Antwort ({type(exc).__name__}: {exc})")
        return found


# --- the loop


class Loop:
    def __init__(self, args, session: Session, path: Path):
        self.args = args
        self.session = session
        self.path = path
        self.hints: list[str] = []
        self.errors: dict[str, str] = {}
        self.known: dict[str, list[str]] = {}
        self.failures: dict[str, int] = {}
        self.full_at = time.time()  # the start of a coordination includes a full check
        try:
            stored = json.loads(path.read_text(encoding="utf-8"))
            self.known, self.failures = dict(stored["known"]), dict(stored["failures"])
            self.full_at = min(self.full_at, float(stored["full_at"]))
        except (OSError, ValueError, KeyError, TypeError):
            pass  # nothing known: everything open is reported

    def save(self) -> None:
        new = self.path.with_suffix(".new")
        new.write_text(json.dumps({"full_at": self.full_at, "known": self.known, "failures": self.failures},
                                  ensure_ascii=False, indent=1), encoding="utf-8")
        new.replace(self.path)

    def heartbeat(self, *argv: str) -> str:
        env = {**os.environ, "WORK_COORDINATION": f"{self.args.topic}@{self.args.version}"}
        self.session.check()  # a dead session gets no further sign of life
        code, out, err = run(["work", "heartbeat", *argv], self.args.command_timeout_s, env)
        if code:
            if "coordination_replaced" in out + err:
                raise Replaced((err.strip() or out.strip())[:400])
            raise Unreadable((err.strip() or out.strip() or f"Exit {code}").splitlines()[0][:160])
        return out

    def beat(self) -> None:
        if self.args.version is None:
            return
        self.heartbeat(f"coord-{self.args.topic}", "--version", str(self.args.version),
                       "--session", self.args.session, "--note", self.args.place)
        if self.args.topic == STAMM:
            out = self.heartbeat("coordinator", "--note", "periodic check")
            self.hints = [line for line in out.splitlines() if line.startswith("pacing: ")]

    def read(self) -> dict:
        try:
            self.beat()
        except Unreadable as exc:
            return {BEAT: exc}  # the work app is away; the other parts keep their last state
        return {BEAT: [], **Reader(self.args).sections()}

    def news(self, sections: dict) -> dict[str, list[str]]:
        found = {}
        for name, lines in sections.items():
            if isinstance(lines, list) and (new := [x for x in lines if x not in self.known.get(name, [])]):
                found[name] = new
        return found

    def check(self) -> dict[str, list[str]]:
        """One check; returns the confirmed news. News and failures are read twice to drop flickers; what only
        the second reading shows waits for the next check."""
        now = self.read()
        if self.news(now) or any(isinstance(v, Unreadable) for v in now.values()):
            self.session.wait(self.args.confirm_s)
            again = self.read()
            for name, lines in again.items():
                if isinstance(lines, list):
                    first = now.get(name)
                    seen = [*self.known.get(name, []), *(first if isinstance(first, list) else [])]
                    again[name] = [x for x in lines if x in seen]
            now = again
        self.errors = {}
        for name, lines in now.items():
            if isinstance(lines, Unreadable):
                self.errors[name] = str(lines)
                self.failures[name] = self.failures.get(name, 0) + 1
                keep = self.known.get(name, [])
                outage = f"seit mindestens {OUTAGE_CHECKS} Prüfungen nicht lesbar"
                now[name] = sorted({*keep, outage}) if self.failures[name] >= OUTAGE_CHECKS else keep
            else:
                self.failures.pop(name, None)
        news = self.news(now)
        self.known.update(now)
        self.save()
        return news

    def show_old(self) -> None:
        """Once a week per topic, with a full check: what nothing moved for a week, slugs only."""
        told = self.path.with_name(f"{self.args.topic}.old")
        if self.args.version is None or (told.exists() and time.time() - told.stat().st_mtime < OLD_S):
            return
        reader = Reader(self.args)
        old = reader.sections({"Einträge": reader.old_items, "Fragen": reader.old_questions})
        for name, slugs in old.items():
            if isinstance(slugs, Unreadable):
                print(f"nicht lesbar: Alt, {name}: {slugs}")
            elif slugs:
                print(f"Alt (über 7 Tage), {name}, live prüfen: {' '.join(slugs)}")
        if not any(isinstance(slugs, Unreadable) for slugs in old.values()):
            told.touch()  # else again with the next full check

    def report(self, news: dict[str, list[str]], due: bool) -> int:
        show_lage()
        if news:
            print(f"Neu ({self.args.topic}, {datetime.datetime.now():%d.%m. %H:%M})")
            show(news)
        if due:
            print("Volle Prüfung fällig. Offen:" if any(self.known.values()) else "Volle Prüfung fällig.")
            show(self.known)
            self.show_old()
            self.full_at = time.time()
            self.save()
        for name, error in self.errors.items():
            print(f"nicht lesbar: {name}: {error}")
        for hint in self.hints:
            print(hint)
        if self.args.version is not None:
            print("Erst bearbeiten, dann wieder als Hintergrundbefehl (timeout 7200000) starten "
                  "(coordinator-start Abschnitt 8):")
            print(shlex.join([os.path.abspath(sys.argv[0]), *self.args.argv]))
        return EX_DUE if due else EX_NEWS

    def run(self) -> int:
        end = self.full_at + self.args.max_s
        while True:
            next_check = time.time() + self.args.interval_s
            news = self.check()
            if news or time.time() >= end:
                return self.report(news, due=time.time() >= end)
            self.session.wait(min(next_check, end) - time.time())


def show_lage() -> bool:
    """Date, weekday, usage, resets and the owner's approvals (tools/lage) in front of every report;
    False when they cannot be read."""
    tool = Path(os.environ.get("COORD_CHECK_LAGE") or Path(__file__).resolve().parent.parent / "lage/bin/lage")
    try:
        code, out, err = run([str(tool), "show"], 20)
    except Unreadable as exc:
        code, out, err = 1, "", str(exc)
    print(out, end="")
    if code:
        print(f"nicht lesbar: Lage: {(err.strip() or f'Exit {code}').splitlines()[0][:160]}")
    return not code


def show(sections: dict) -> None:
    for name, lines in sections.items():
        if isinstance(lines, Unreadable):
            print(f"nicht lesbar: {name}: {lines}")
            continue
        for line in lines:
            print(f"{name}: {line}"[:300])


# --- command line


def state_dir() -> Path:
    path = Path(os.environ.get("COORD_CHECK_STATE") or Path.home() / ".local/state/coord-check")
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    return path


def take_lock(path: Path, wait_s: float):
    """The open, locked file, or None while another process holds it. The kernel frees it with its holder."""
    handle = open(path, "a+", encoding="utf-8")
    end = time.time() + wait_s
    while True:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return handle
        except BlockingIOError:
            if time.time() >= end:
                handle.close()
                return None
            time.sleep(0.5)


def identifier(text: str) -> str:
    """A slug or session id; it becomes part of a file name."""
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", text):
        raise argparse.ArgumentTypeError("only letters, digits, - and _")
    return text


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="coord-check", description="Periodic check of a coordination.")
    sub = p.add_subparsers(dest="command", required=True)
    for name, text in (("once", "print the present state; sends nothing, stores nothing"),
                       ("loop", "check every 30 minutes until something is new"),
                       ("status", "exit 0 while the loop of this session's coordination runs on this host, else 1")):
        c = sub.add_parser(name, help=text)
        c.add_argument("topic", type=identifier, help="the coordination's slug, e.g. stamm")
        c.add_argument("--command-timeout-s", type=float, default=40)
        if name != "once":
            c.add_argument("--session", type=identifier, required=True, help="this session's id, as registered")
            c.add_argument("--version", type=int,
                           help="the version this session leads with; without it the session is only proposed: no "
                                "heartbeat, the loop waits until the register names it as lead")
        if name == "loop":
            c.add_argument("--place", help='the heartbeat\'s note: "<client> <host> <user> <folder>"')
            c.add_argument("--session-pid", type=int, help="the session's process (default: the ancestor claude)")
            c.add_argument("--interval-s", type=float, default=1800)
            c.add_argument("--confirm-s", type=float, default=60, help="pause before a change is read again")
            c.add_argument("--max-s", type=float, default=3000,
                           help="end at the latest this long after the last full check (default 50 minutes: "
                                "the session's prompt cache lasts an hour)")
    return p


def main(argv: list[str] | None = None) -> int:
    p = parser()
    args = p.parse_args(argv)
    args.argv = sys.argv[1:] if argv is None else argv
    if args.command == "once":
        sections = Reader(args).sections()
        lage_read = show_lage()
        show(sections)
        unreadable = not lage_read or any(isinstance(v, Unreadable) for v in sections.values())
        if not unreadable and not any(sections.values()):
            print("nichts offen")
        return EX_UNREADABLE if unreadable else 0
    # One loop per lead: after a handover the new lead need not wait until the old one's loop is refused.
    name = f"{args.topic}@{args.session if args.version is None else args.version}"
    lock_path = state_dir() / f"{name}.lock"
    if args.command == "status":
        lock = take_lock(lock_path, 0)
        print("läuft nicht" if lock else "läuft")
        if lock:
            lock.close()
        return 1 if lock else 0
    if args.version is not None and not args.place:
        p.error("--version needs --place")
    pid = args.session_pid or session_process()
    if pid is None:
        p.error("no claude process above this command; start it as the session's background command, not detached")
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(128 + signal.SIGTERM))  # ends a running `work` too
    lock = take_lock(lock_path, LOCK_WAIT_S)
    if lock is None:
        print(f"Für {args.topic} läuft hier schon eine Prüfung.")
        return EX_RUNNING
    try:
        return Loop(args, Session(pid), state_dir() / f"{name}.json").run()
    except Replaced as exc:
        print(f"Koordination {args.topic} ersetzt, nichts mehr senden: {exc}")
        return EX_REPLACED
    except SessionGone:
        print("Die Sitzung läuft nicht mehr.")
        return EX_SESSION_GONE
    finally:
        lock.close()
