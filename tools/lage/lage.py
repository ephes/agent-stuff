"""lage: date, weekday, time and the state of each subscription, put in front of every coordination.

``refresh`` (LaunchAgent, every 5 minutes) reads usage, the owner's approvals and the register of
coordinations from the work app into a cache, and writes the text as ``AGENTS.md`` into the task folder
of every coordination that Happy leads on this host: Happy hands a changed ``AGENTS.md`` to the model
with its next message. ``hook`` is Claude Code's ``UserPromptSubmit`` hook: in a session that leads a
coordination its output is added to the message. ``show`` prints the text.

Every date is written with weekday, day and year, so that a deadline of Thursday cannot be read as one
of Sunday. Python 3 stdlib only (3.9+). See README.md.
"""

from __future__ import annotations

import argparse
import datetime
import fcntl
import getpass
import http.client
import json
import os
import socket
import subprocess
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

BERLIN = ZoneInfo("Europe/Berlin")
DAYS = ("Mo", "Di", "Mi", "Do", "Fr", "Sa", "So")
# usage pool of the work app -> (provider, account, name for the owner)
POOLS = {
    "claude": ("claude", "main", "Claude Hauptkonto"),
    "claude-katharina": ("claude", "katharina", "claude-katharina"),
    "codex": ("codex", "main", "Codex"),
}
WEEKLY = ("Weekly · all models", "Weekly")
APPROVAL = "approval."
OLD_READING_S = 3600
OLD_CACHE_S = 20 * 60
ENDED_SHOWN = datetime.timedelta(days=14)
MARK = "<!-- lage: alle 5 Minuten neu geschrieben, nicht bearbeiten (agent-stuff tools/lage) -->"
HAPPY_NOTE = ("Diese Datei ist bis zu 5 Minuten alt. Beginnt oder endet eine Freigabe oder Sperre heute, vor neuer Arbeit "
              "`~/projects/agent-stuff/tools/lage/bin/lage show` ausführen.\n")
PARTS = {"usage": ("usage", "show"), "flags": ("flag", "list"), "coordinations": ("coord", "list")}


class Failed(Exception):
    pass


# --- text


def parse(value: str) -> datetime.datetime:
    return datetime.datetime.fromisoformat(value.replace("Z", "+00:00"))


def when(value: datetime.datetime) -> str:
    local = value.astimezone(BERLIN)
    return f"{DAYS[local.weekday()]} {local:%d.%m.%Y, %H:%M} {'MESZ' if local.dst() else 'MEZ'}"


def ago(seconds: float) -> str:
    minutes = max(0, int(seconds // 60))
    if minutes < 90:
        return f"vor {minutes} min"
    return f"vor {minutes // 60} h" if minutes < 48 * 60 else f"vor {minutes // 1440} Tagen"


def usage_text(windows: list[dict], provider: str, account: str, now: datetime.datetime) -> str:
    found = [w for w in windows if w["provider"] == provider and (w["account"] or "main") == account
             and w["window_label"] in WEEKLY]
    if not found:
        return "Verbrauch unbekannt (keine Messung)"
    window = max(found, key=lambda w: parse(w["observed_at"]))
    observed = parse(window["observed_at"])
    age = (now - observed).total_seconds()
    reading = f"gemessen {ago(age)}"
    if age > OLD_READING_S:
        reading = f"VERALTET, gemessen {when(observed)}"
    resets = parse(window["resets_at"]) if window["resets_at"] else None
    if resets and resets <= now:
        return f"Verbrauch unbekannt: Wochen-Reset war {when(resets)}, seitdem keine Messung"
    reset = f"nächstes Wochen-Reset {when(resets)}" if resets else "nächstes Wochen-Reset unbekannt"
    return f"{window['percent_used']:g} % der Woche verbraucht ({reading}); {reset}"


def approval_text(flag: dict, now: datetime.datetime) -> str | None:
    """One approval, or None when it ended too long ago to matter."""
    start = parse(flag["starts_at"])
    end = parse(flag["expires_at"]) if flag["expires_at"] else None
    subject = flag["name"].removeprefix(APPROVAL).partition(".")[2]
    label = f"Freigabe „{subject}“" if subject else "Freigabe allgemein"
    kind, _, what = flag["value"].partition(": ")
    span = f"von {when(start)} bis {when(end)}" if end else f"seit {when(start)}, kein Ende genannt"
    source = " ".join(flag["reason"].split())
    source = f" [{source[:157] + '…' if len(source) > 158 else source}]"
    if end and end <= now:
        return f"{label}: ABGELAUFEN, gilt nicht mehr: {what} ({span}){source}" if now - end < ENDED_SHOWN else None
    if start > now:
        return f"{label}: GILT NOCH NICHT, {kind}: {what} ({span}){source}"
    return f"{label}: {kind.upper()}: {what} ({span}){source}"


def render(data: dict, now: datetime.datetime) -> str:
    lines = [f"Lage: heute ist {when(now)}."]
    read_at = data.get("read_at") or {}
    old = [name for name in PARTS if name not in read_at
           or (now - parse(read_at[name])).total_seconds() > OLD_CACHE_S]
    if old:
        since = min((read_at[name] for name in old if name in read_at), default=None)
        lines.append(f"ACHTUNG: Work-App nicht gelesen ({', '.join(old)}), letzter Stand "
                     f"{when(parse(since)) if since else 'keiner'}. Vor Entscheidungen selbst nachsehen.")
    flags = [f for f in data.get("flags") or [] if f["name"].startswith(APPROVAL)]
    for pool, (provider, account, label) in POOLS.items():
        lines.append(f"- {label} (Pool {pool}): {usage_text(data.get('usage') or [], provider, account, now)}.")
        general = [f for f in flags if f["name"] == APPROVAL + pool]
        subjects = [f for f in flags if f["name"].startswith(f"{APPROVAL}{pool}.")]
        texts = [approval_text(f, now) for f in general]
        if not any(texts):
            texts = ["Freigabe allgemein: UNBEKANNT, nichts eingetragen; Jochen fragen, nicht aus Notizen ableiten"]
        lines += [f"  {text}" for text in [*texts, *(approval_text(f, now) for f in subjects)] if text]
    lines.append("Für die Abos gelten diese Angaben und was Jochen seitdem selbst gesagt hat (dann gleich "
                 "eintragen: Skill coordinator-start, „Lage“). Eine Uhrzeit oder ein Wochentag ohne Datum in Notizen, Zuständen oder im "
                 "Gespräch ist keine gültige Frist: Datum klären und mit Wochentag und Datum aufschreiben.")
    return "\n".join(lines) + "\n"


# --- the work app


def work(*argv: str) -> dict:
    try:
        done = subprocess.run(["work", *argv, "--json"], stdin=subprocess.DEVNULL, capture_output=True,
                              text=True, timeout=60)
        return json.loads(done.stdout)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        raise Failed(f"work {' '.join(argv)}: {type(exc).__name__}") from exc


def collect(old: dict, now: datetime.datetime) -> tuple[dict, list[str]]:
    """The present state; a part that cannot be read keeps its last one with its time."""
    data = {**old, "read_at": dict(old.get("read_at") or {})}
    errors = []
    for part, argv in PARTS.items():
        try:
            answer = work(*argv)
            rows = answer.get(part) if isinstance(answer, dict) else None
            if not isinstance(rows, list) or answer.get("truncated"):
                raise Failed(f"work {' '.join(argv)}: unerwartete Antwort")
            if part == "coordinations":
                rows = [{"slug": c["slug"], "lead": c["lead"]} for c in rows]
            fresh = {**data, part: rows}
            render(fresh, now), leads(fresh, "claude")  # refuse rows this version cannot use
        except Failed as exc:
            errors.append(str(exc))
            continue
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            errors.append(f"work {' '.join(argv)}: {type(exc).__name__}: {exc}")
            continue
        data[part] = rows
        data["read_at"][part] = now.isoformat()
    return data, errors


def leads(data: dict, client: str) -> dict[str, str]:
    """session id -> topic of the coordinations ``client`` leads as this user on this host."""
    host, user = socket.gethostname().split(".")[0].lower(), getpass.getuser()
    found = {}
    for c in data.get("coordinations") or []:
        lead = c["lead"] or {}
        if (lead.get("session") and lead.get("client") == client
                and (lead.get("host") or "").split(".")[0].lower() == host
                and lead.get("user") == user):
            found[lead["session"]] = c["slug"]
    return found


# --- cache


def cache_path() -> Path:
    return Path(os.environ.get("LAGE_STATE") or Path.home() / ".local/state/lage") / "lage.json"


def load() -> dict:
    data = json.loads(cache_path().read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("no object")
    return data


def write(path: Path, text: str) -> None:
    new = path.with_name(f".{path.name}.{os.getpid()}")
    new.write_text(text, encoding="utf-8")
    new.replace(path)


# --- Happy: AGENTS.md in the task folder


class HappyConnection(http.client.HTTPConnection):
    def __init__(self, path: Path):
        super().__init__("localhost", timeout=10)
        self.path = path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.settimeout(self.timeout)
        self.sock.connect(str(self.path))


def happy_folders() -> dict[str, str]:
    """agent id -> folder of every active task of this user's Happy."""
    daemon = Path(os.environ.get("HAPPY_HOME_DIR") or Path.home() / ".happy") / "agent"
    conn = HappyConnection(daemon / "server.sock")
    try:
        token = (daemon / "token").read_text().strip()
        conn.request("GET", "/v0/tasks", headers={"Authorization": f"Bearer {token}"})
        response = conn.getresponse()
        body = response.read()
        if response.status != 200:
            raise Failed(f"Happy: HTTP {response.status}")
        return {t["agent"]["id"]: t["compute"]["path"] for t in json.loads(body)["tasks"] if t["status"] == "active"}
    except (OSError, ValueError, KeyError, TypeError, http.client.HTTPException) as exc:
        raise Failed(f"Happy: {type(exc).__name__}: {exc}") from exc
    finally:
        conn.close()


def ours(path: Path) -> bool:
    return not path.is_symlink() and path.is_file() and path.read_text(encoding="utf-8").startswith(MARK)


def write_happy(data: dict, now: datetime.datetime) -> list[str]:
    """Write the text for every coordination Happy leads here and take it away where none is led any more."""
    errors = []
    sessions = leads(data, "happy")
    before = dict(data.get("happy_files") or {})
    try:
        folders = happy_folders() if sessions else {}
    except Failed as exc:  # Happy is away: the known folders stay current
        errors.append(str(exc))
        folders = {session: str(Path(path).parent) for session, path in before.items()}
    files = {}
    for session, topic in sessions.items():
        if session not in folders:
            errors.append(f"Happy: kein Task für {topic} ({session})")
            continue
        path = Path(folders[session]) / "AGENTS.md"
        try:
            if (path.exists() or path.is_symlink()) and not ours(path):
                raise Failed(f"{path} gehört nicht zu lage, bleibt unverändert")
            write(path, f"{MARK}\n# Lage der Koordination\n\n{render(data, now)}{HAPPY_NOTE}")
            files[session] = str(path)
        except (OSError, ValueError, Failed) as exc:
            errors.append(f"Happy {topic}: {exc}")
            if session in before:
                files[session] = before[session]
    for path in set(before.values()) - set(files.values()):
        try:
            if ours(Path(path)):
                Path(path).unlink()
        except (OSError, ValueError) as exc:
            errors.append(f"{path}: {exc}")
            files[path] = path  # led by no session any more: the next run tries again
    data["happy_files"] = files
    return errors


# --- commands


def refresh(now: datetime.datetime | None = None) -> int:
    path = cache_path()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with open(path.with_suffix(".lock"), "a", encoding="utf-8") as lock:
        # One at a time: an older reading must not replace the one after a new approval.
        fcntl.flock(lock, fcntl.LOCK_EX)
        now = now or datetime.datetime.now(datetime.timezone.utc)
        try:
            old = load()
        except (OSError, ValueError):
            old = {}
        data, errors = collect(old, now)
        errors += write_happy(data, now)
        write(path, json.dumps(data, ensure_ascii=False, indent=1))
    for error in errors:
        print(f"{now.astimezone(BERLIN):%Y-%m-%d %H:%M} {error}", file=sys.stderr)
    return 1 if errors else 0


def show(now: datetime.datetime) -> int:
    try:
        print(render(load(), now), end="")
        return 0
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        print(render({}, now), end="")
        print(f"lage: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1


def hook(now: datetime.datetime) -> int:
    """Never blocks a message: exit 0 whatever happens."""
    try:
        session = json.load(sys.stdin)["session_id"]
    except (ValueError, KeyError, TypeError):
        return 0
    try:
        data = load()
        if "coordinations" not in data:  # register never read: as without a cache
            print(render({}, now), end="")
        elif session in leads(data, "claude"):
            print(render(data, now), end="")
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        print(render({}, now), end="")  # nobody can tell whether this session leads; better once too often
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="lage", description="Date and subscriptions for every coordination.")
    p.add_argument("command", choices=("show", "refresh", "hook"))
    command = p.parse_args(argv).command
    if command == "refresh":
        return refresh()  # takes the time once it is its turn
    return {"show": show, "hook": hook}[command](datetime.datetime.now(datetime.timezone.utc))
