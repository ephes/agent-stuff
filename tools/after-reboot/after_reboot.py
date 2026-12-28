"""after-reboot: right after the login following a reboot, check this Mac and restart what failed.

Run by the LaunchAgent ``de.wersdoerfer.after-reboot`` (chezmoi; RunAtLoad, so it runs at every
GUI login, and every 10 minutes after that, which returns at once once the boot is handled). For
each boot it works once, for up to ``AR_DEADLINE_MIN`` minutes, every ``AR_INTERVAL_S`` seconds
until every check passes (network, ssh-agent keys from the keychain, the SOCKS tunnel, the
PAC server, the relay sync job, agent-run's killed runs, and the coordination register). A later
login in the same boot (after a logout) checks only the network, the keys and the killed runs.
What still waits at the end of that time (no network, a closed lid) is taken up again by the
10-minute runs until it is done:

- ``ssh-add-keychain`` failed or loaded fewer keys than this host had before: kickstart it again
  (up to 5 times, 30 s apart);
- the relay sync job (``AR_RELAY_SYNC``) failed: kickstart it once the tunnel on 127.0.0.1:21443 is
  up (up to 2 times);
- runs the shutdown, reboot or logout killed: ``agent-run after-boot`` (restart with the coordinator token as
  ``work run restart`` does, then start them here);
- local coordination leads: send ``coordinator-start <topic>`` to eligible existing Happy
  sessions and report the remaining manual steps;
- a macOS update put the agent account (``vibe``) back into ``staff``: run this host's repair command
  once, or name the command the owner runs;
- a Chromium browser restored at the login before the PAC server ran: a hint with the remedy.

The result goes to ``~/.local/state/after-reboot/`` (``latest.txt`` German checklist,
``latest.json``, ``state.json``), to stdout (the LaunchAgent log), as a note on the work item
``reboot-resilience`` and, when something is left for the owner, as a macOS notification.
A boot first seen more than ``AR_WINDOW_MIN`` minutes after the login (e.g. the agent was just
installed) is only recorded as ``missed``: nothing is kickstarted or restarted then.
``--force`` runs the checks again for the current boot, ``--dry-run`` only reads and prints.

Site-specific values (tunnel and relay job labels, extra label prefixes, the PAC URL, the host a
browser hint names) come from the environment (``AR_*``) or from the private site file
``~/.config/agent-stuff/site.env`` (chezmoi; ``AGENT_STUFF_SITE_ENV`` names another file), never
from this code.
"""
from __future__ import annotations

import argparse
import getpass
import grp
import hashlib
import http.client
import json
import os
import pwd
import re
import socket
import subprocess
import sys
import time
import urllib.request
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path

TOOL_DIR = Path(__file__).resolve().parent
HOME = Path.home()

SSH_ADD = "de.wersdoerfer.ssh-add-keychain"
PACSERVER = "de.wersdoerfer.pacserver"
AGENT_RUN = "de.wersdoerfer.agent-run-deliver"
WATCHDOG = "de.wersdoerfer.coord-watchdog"
SELF = "de.wersdoerfer.after-reboot"
OWN_PREFIX = "de.wersdoerfer."
# Chromium browsers read the PAC once at their start (see the proxy section of the chezmoi README).
BROWSERS = ("Helium", "Google Chrome", "Chromium", "Brave Browser", "Arc", "Vivaldi", "Microsoft Edge")

SSH_KICKS, SSH_KICK_GAP_S = 5, 30
RELAY_KICKS = 2
RESUME_PASSES = 3  # of a 10-minute run that takes open points up again: kick the keys, then the runs
EX_NOAPP = 69  # agent-run: work app unreachable
WORK_NOTE_LIMIT = 4000  # work-ledger's MAX_TEXT

DEFAULTS = {
    "STATE_DIR": str(HOME / ".local/state/after-reboot"),
    "WINDOW_MIN": "60",
    "DEADLINE_MIN": "20",
    "INTERVAL_S": "20",
    "TUNNEL_PORT": "21443",
    "PAC_URL": "http://127.0.0.1:21444/",  # the server answers; the site file names the PAC itself
    # comma lists of launchd labels; the site file names the private ones
    "TUNNELS": "de.wersdoerfer.staging-socks",
    "RELAY_SYNC": "",  # empty: no relay sync job to check
    "LABEL_PREFIXES": "",  # besides de.wersdoerfer.
    "PROXY_HOST": "",  # the host a browser hint names
    "NET_HOST": "github.com",
    "AGENT_USER": "vibe",  # the unprivileged account of coding agents; not on this host: no check
    "AGENT_USER_REPAIR": "",  # shell command that puts it back into its own group, run here
    "AGENT_USER_MANUAL": "",  # the same for a host where only the owner can run it, only shown
    "WORK_ITEM": "reboot-resilience",
    "WORK_BIN": "work",
    "AGENT_RUN_BIN": str(TOOL_DIR.parent / "agent-run" / "bin" / "agent-run"),
    "PYTHON_BIN": sys.executable,
    "NOTIFY": "1",
}


_SITE = None


def site_values():
    """``KEY=VALUE`` lines of the private site file; missing or unreadable: none."""
    global _SITE
    if _SITE is None:
        _SITE = {}
        path = Path(os.environ.get("AGENT_STUFF_SITE_ENV") or HOME / ".config/agent-stuff/site.env")
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeDecodeError):
            lines = []
        for line in lines:
            key, sep, value = line.strip().partition("=")
            if sep and key and not key.startswith("#"):
                _SITE[key.strip()] = value.strip().strip("'\"")
    return _SITE


def cfg(name):
    """``AR_<name>`` from the environment, else from the site file, else the default."""
    value = os.environ.get("AR_" + name)
    if value is None:
        value = site_values().get("AR_" + name)
    if name in ("WORK_ITEM", "RELAY_SYNC", "LABEL_PREFIXES", "PROXY_HOST") and value is not None:
        return value  # empty: no work note, no relay job, no extra prefixes, no host
    return value or DEFAULTS[name]


def cfg_list(name):
    return tuple(part.strip() for part in cfg(name).split(",") if part.strip())


def tunnels():
    return cfg_list("TUNNELS")


def relay_sync():
    return cfg("RELAY_SYNC").strip()


def prefixes():
    return (OWN_PREFIX, *cfg_list("LABEL_PREFIXES"))


def short(label):
    return label.rsplit(".", 1)[-1] if label.startswith(OWN_PREFIX) else label


def hhmm(ts):
    return time.strftime("%H:%M", time.localtime(ts)) if ts else "?"


# ------------------------------------------------------------------ the host (faked in tests)


def _run(cmd, timeout=60):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                           env=dict(os.environ, LC_ALL="C"))
        return r.returncode, r.stdout, r.stderr
    except (OSError, subprocess.SubprocessError) as exc:
        return -1, "", str(exc)


def parse_lstart(text):
    """``ps -o lstart`` text (local time, C locale) as epoch seconds, or None."""
    try:
        return time.mktime(time.strptime(" ".join(text.split()), "%a %b %d %H:%M:%S %Y"))
    except ValueError:
        return None


def parse_who(text, user, now):
    """The newest console login of ``user`` in ``who`` output, which names no year (as agent-run's proc.py)."""
    logins = []
    for line in text.splitlines():
        parts = line.split()
        if len(parts) < 5 or parts[:2] != [user, "console"]:
            continue
        year = time.localtime(now).tm_year
        for y in (year, year - 1):  # a login of last December read in January
            try:
                at = time.mktime(time.strptime(f"{y} {' '.join(parts[2:5])}", "%Y %b %d %H:%M"))
            except ValueError:
                continue
            if at <= now + 86400:
                logins.append(at)
                break
    return max(logins, default=None)


class HappyConnection(http.client.HTTPConnection):
    """Happy's standalone API serves HTTP over the current user's Unix socket."""

    def __init__(self, path, timeout):
        super().__init__("localhost", timeout=timeout)
        self.path = path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.settimeout(self.timeout)
        self.sock.connect(str(self.path))


def happy_dir():
    """The state directory of this user's Happy daemon (socket, token)."""
    return HOME / Path(os.environ.get("HAPPY_HOME_DIR", "").strip() or ".happy").expanduser() / "agent"


class Host:
    uid = os.getuid()

    def boot_time(self):
        rc, out, _ = _run(["sysctl", "-n", "kern.boottime"], 10)
        try:
            return float(out.split("sec = ", 1)[1].split(",", 1)[0])
        except (IndexError, ValueError):
            return None

    def console_login(self):
        """Start of this user's console session (epoch, to the minute), or None (``who``)."""
        return parse_who(_run(["who"], 10)[1], getpass.getuser(), self.now())

    def processes(self):
        """(pid, user, start, command) of every process."""
        rc, out, _ = _run(["ps", "-axww", "-o", "pid=,user=,lstart=,command="], 30)
        rows = []
        for line in out.splitlines():
            parts = line.split(None, 7)
            if len(parts) < 8 or not parts[0].isdigit():
                continue
            rows.append((int(parts[0]), parts[1], parse_lstart(" ".join(parts[2:7])), parts[7]))
        return rows

    def job(self, label):
        """{"pid", "last_exit"} of a loaded LaunchAgent of this user, else None."""
        rc, out, _ = _run(["launchctl", "print", f"gui/{self.uid}/{label}"], 20)
        if rc != 0:
            return None
        info = {"pid": None, "last_exit": None}
        for line in out.splitlines():
            if not line.startswith("\t") or line.startswith("\t\t"):
                continue  # only the job's own keys, not those of nested sections
            key, _, value = line.strip().partition(" = ")
            if key == "pid" and value.isdigit() and info["pid"] is None:
                info["pid"] = int(value)
            elif key == "last exit code" and info["last_exit"] is None:
                m = re.match(r"-?\d+", value)  # "1: Operation not permitted"; "(never exited)"
                if m:
                    info["last_exit"] = int(m.group(0))
        return info

    def jobs(self):
        """(label, pid or None, last status) of the loaded jobs with our prefixes."""
        rc, out, _ = _run(["launchctl", "list"], 20)
        rows = []
        for line in out.splitlines()[1:]:
            parts = line.split("\t")
            if len(parts) == 3 and parts[2].startswith(prefixes()):
                try:
                    rows.append((parts[2], None if parts[0] == "-" else int(parts[0]), int(parts[1])))
                except ValueError:
                    continue
        return rows

    def kickstart(self, label):
        return _run(["launchctl", "kickstart", f"gui/{self.uid}/{label}"], 30)[0]

    def ssh_keys(self):
        rc, out, _ = _run(["ssh-add", "-l"], 20)
        if rc == 0:
            return len([line for line in out.splitlines() if line.strip()])
        return 0 if rc == 1 else None  # 1: agent without keys, 2: no agent

    def port_open(self, port):
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=3):
                return True
        except OSError:
            return False

    def http_ok(self, url):
        try:
            with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(url, timeout=5) as r:
                return r.status == 200
        except (OSError, ValueError):
            return False

    def primary_group(self, user):
        try:
            return grp.getgrgid(pwd.getpwnam(user).pw_gid).gr_name
        except KeyError:
            return None

    def network_ok(self, name):
        try:
            return bool(socket.getaddrinfo(name, 443))
        except OSError:
            return False

    def run(self, cmd, timeout=600):
        return _run(cmd, timeout)

    def happy_request(self, path, timeout, body=None):
        """Return (HTTP status, data), or (0, {}) when the daemon isn't reachable."""
        daemon = happy_dir()
        conn = HappyConnection(daemon / "server.sock", timeout)
        try:
            token = (daemon / "token").read_text().strip()
            headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
            conn.request("GET" if body is None else "POST", path,
                         body=None if body is None else json.dumps(body), headers=headers)
            response = conn.getresponse()
            data = json.loads(response.read()) if response.status == 200 and body is None else {}
            return response.status, data if isinstance(data, dict) else {}
        except (OSError, ValueError, http.client.HTTPException):
            return 0, {}
        finally:
            conn.close()

    def sleep(self, seconds):
        time.sleep(seconds)

    def now(self):
        return time.time()


# ------------------------------------------------------------------ checks


@dataclass
class Check:
    key: str
    status: str  # ok | wait | fail | skip | hint | manual
    text: str


@dataclass
class Pass:
    checks: list = field(default_factory=list)

    def add(self, key, status, text):
        self.checks.append(Check(key, status, text))

    @property
    def waiting(self):
        return sum(c.status == "wait" for c in self.checks)

    @property
    def done(self):
        return all(c.status in ("ok", "skip", "hint", "manual") for c in self.checks)


def login_time(host):
    me = getpass.getuser()
    starts = [start for _, user, start, cmd in host.processes()
              if user == me and start
              and cmd.split(" ", 1)[0].endswith("/loginwindow.app/Contents/MacOS/loginwindow")]
    return min(starts) if starts else None


def check_ssh(host, mem, dry, p):
    job = host.job(SSH_ADD)
    if job is None:
        return p.add("ssh", "skip", "ssh-add-keychain nicht geladen")
    keys = host.ssh_keys()
    expected = mem.get("expected_keys") or 0
    # The key count decides, not the exit code: `ssh-add --apple-load-keychain` also exits 1
    # without a word when every key is loaded (studio and atlas, 2026-12-16). Only without a
    # learned count does an exit 0 have to vouch for the keys.
    enough = keys is not None and keys >= max(expected, 1)
    if job["pid"] is None and enough and (expected or job["last_exit"] == 0):
        mem["expected_keys"] = keys
        return p.add("ssh", "ok", f"ssh-agent: {keys} Schlüssel aus dem Schlüsselbund")
    what = (f"ssh-add-keychain Exit {job['last_exit']}, {keys if keys is not None else 'kein Agent'}"
            f"/{expected or '?'} Schlüssel")
    if job["pid"] is not None:
        return p.add("ssh", "wait", what + ", läuft gerade")
    kicks, last = mem.get("ssh_kicks", 0), mem.get("ssh_kick_at", 0)
    if kicks >= SSH_KICKS:
        if enough and job["last_exit"] == 1:  # no learned count, keys there, the silent exit 1: a look, no block
            mem["seen_keys"] = keys  # the count for the next boot (this one stays a hint)
            return p.add("ssh", "hint", what + f" nach {kicks} Anstößen; `ssh-add -l` prüfen")
        return p.add("ssh", "fail", what + f" nach {kicks} Anstößen: `ssh-add --apple-load-keychain` von Hand")
    if dry:
        return p.add("ssh", "wait", what + " (würde neu anstoßen)")
    if host.now() - last >= SSH_KICK_GAP_S:
        host.kickstart(SSH_ADD)
        mem["ssh_kicks"], mem["ssh_kick_at"] = kicks + 1, host.now()
    return p.add("ssh", "wait", what + f", neu angestoßen ({mem.get('ssh_kicks', 0)}/{SSH_KICKS})")


def check_tunnel(host, p):
    loaded = [label for label in tunnels() if host.job(label) is not None]
    if not loaded:
        p.add("tunnel", "skip", "kein Tunnel-Agent geladen")
        return None
    port = int(cfg("TUNNEL_PORT"))
    if host.port_open(port):
        p.add("tunnel", "ok", f"Tunnel 127.0.0.1:{port} offen ({loaded[0]})")
        return True
    p.add("tunnel", "wait", f"Tunnel 127.0.0.1:{port} noch zu ({loaded[0]})")
    return False


def check_relay(host, mem, dry, tunnel_up, p):
    label = relay_sync()
    job = host.job(label) if label else None
    if job is None:
        return p.add("relay", "skip", f"{short(label)} nicht geladen" if label else "kein Relay-Sync eingerichtet")
    name = short(label)
    if job["pid"] is not None:
        return p.add("relay", "wait", f"{name} läuft gerade")
    if job["last_exit"] == 0:
        return p.add("relay", "ok", f"{name} Exit 0")
    if not tunnel_up:
        return p.add("relay", "wait", f"{name} Exit {job['last_exit']}, wartet auf den Tunnel")
    kicks = mem.get("relay_kicks", 0)
    if kicks >= RELAY_KICKS:
        return p.add("relay", "fail", f"{name} Exit {job['last_exit']} nach {kicks} Anstößen:"
                     f" ~/Library/Logs/{name}.log lesen")
    if dry:
        return p.add("relay", "wait", f"{name} Exit {job['last_exit']} (würde neu anstoßen)")
    host.kickstart(label)
    mem["relay_kicks"] = kicks + 1
    return p.add("relay", "wait", f"{name} Exit {job['last_exit']}, nach dem Tunnel neu angestoßen")


def check_pac(host, p):
    job = host.job(PACSERVER)
    if job is None:
        p.add("pac", "skip", "pacserver nicht geladen")
        return None
    if host.http_ok(cfg("PAC_URL")):
        p.add("pac", "ok", f"PAC-Server antwortet ({cfg('PAC_URL')})")
    else:
        p.add("pac", "wait", f"PAC-Server antwortet nicht ({cfg('PAC_URL')})")
    return job


def browser_hint(host, pac_job, p):
    """A Chromium browser that started before the PAC server took its proxy setting without it."""
    if not pac_job or not pac_job.get("pid"):
        return
    procs = host.processes()
    pac_start = next((start for pid, _, start, _ in procs if pid == pac_job["pid"]), None)
    if not pac_start:
        return
    me = getpass.getuser()
    early = sorted({name for _, user, start, cmd in procs for name in BROWSERS
                    if user == me and start and start < pac_start
                    and cmd.split(" --", 1)[0].endswith(f"/{name}.app/Contents/MacOS/{name}")})
    if early:
        origin = f" von {cfg('PROXY_HOST')}" if cfg("PROXY_HOST") else " hinter dem Proxy"
        p.add("browser", "hint", f"{', '.join(early)} lief vor dem PAC-Server ({hhmm(pac_start)}): bei 503{origin}"
              " den Browser neu starten oder chrome://net-internals/#proxy → Re-apply settings")


def check_agent_run(host, mem, dry, ready, p, deadline):
    """``ready``: network and ssh keys are there (a restarted clerk fetches and pushes at once).
    ``agent-run after-boot`` starts only with a minute left before ``deadline`` and gets the rest."""
    if mem.get("runs_done"):
        return p.add(*mem["runs_done"])
    if not mem.get("runs_seen") and host.job(AGENT_RUN) is None:
        return p.add("runs", "skip", "agent-run nicht eingerichtet")
    # agent-run reports each outcome only once, so they are kept across passes ("pending" comes again).
    seen, left = mem.setdefault("runs_seen", []), mem.setdefault("runs_left", [])

    def outcomes(rows=()):
        names = {}
        for outcome, run in seen + [[row.get("outcome"), row.get("run")] for row in rows]:
            names.setdefault(outcome, []).append(run)
        return "; ".join(f"{outcome} {', '.join(runs)}" for outcome, runs in sorted(names.items()))

    hints = "".join(f" – {part}" for part in (outcomes(), "; ".join(left)) if part)
    if not ready:
        return p.add("runs", "wait", "agent-run: wartet auf Netz und SSH-Schlüssel" + hints)
    timeout = deadline - host.now()
    if timeout < 60 and not dry:
        return p.add("runs", "wait", "agent-run: Frist abgelaufen, nicht mehr gestartet" + hints)
    cmd = [cfg("PYTHON_BIN"), cfg("AGENT_RUN_BIN"), "after-boot", "--json"] + (["--dry-run"] if dry else [])
    rc, out, err = host.run(cmd, max(timeout, 60))
    if rc == EX_NOAPP:
        return p.add("runs", "wait", "agent-run: Work-App nicht erreichbar" + hints)
    try:
        rows = json.loads(out).get("runs", []) if rc == 0 else None
    except ValueError:
        rows = None
    if rows is None:
        detail = " ".join((err or out).split())[:200]
        return p.add("runs", "wait", f"agent-run after-boot Exit {rc}: {detail}" + hints)
    pending = [row for row in rows if row.get("outcome") == "pending"]
    seen += [[row.get("outcome"), row.get("run")] for row in rows if row not in pending]
    cause = "von der Abmeldung" if mem.get("relogin") else "vom Neustart"
    text = "agent-run: " + (outcomes(pending) or f"kein Lauf {cause} betroffen")
    # Not restarted or not started here (refused by the work app, left to the coordinator, run lock
    # busy): the owner hears of it.
    left += [f"{row.get('run')}: {row.get('detail')}" for row in rows
             if row.get("outcome") in ("refused", "skipped", "queued")]
    if pending:
        return p.add("runs", "wait", text + (" – " + "; ".join(left) if left else ""))
    result = ("hint", text + " – " + "; ".join(left) + " (work run show)") if left else ("ok", text)
    if not dry:
        mem["runs_done"] = ["runs", *result]
    return p.add("runs", *result)


def short_hostname(name):
    return name.split(".", 1)[0].lower()


def text_field(data, key):
    """A string field of a register object, "" for anything else (the register is data, not code)."""
    value = data.get(key) if isinstance(data, dict) else None
    return value if isinstance(value, str) else ""


def since_boot(row, boot):
    last_seen = text_field(row.get("sign_of_life"), "last_seen")
    try:  # Python before 3.11 reads no trailing "Z"
        return datetime.fromisoformat(re.sub(r"Z$", "+00:00", last_seen)).timestamp() >= boot
    except (TypeError, ValueError):
        return False


def happy_idle(agent, session):
    """An agent that takes messages and does nothing now: no run, question, scheduled wait or archive."""
    return (isinstance(agent, dict) and agent.get("id") == session and agent.get("canSendMessages") is True
            and agent.get("status") == "idle" and agent.get("pendingQuestionId") is None
            and agent.get("wait") is None and agent.get("archivedAt") is None)


BUSY = "Sitzung ist beschäftigt"
UNCONFIRMED = "Anstoß von Happy noch nicht bestätigt"  # posted, the answer was lost
REJECTED = "Happy hat den Anstoß abgelehnt"


def wakeable(slug, session):
    """Happy agent IDs are CUID2s (its API refuses anything else); the slug becomes the prompt."""
    return bool(re.fullmatch(r"[a-z][a-z0-9]{1,95}", session) and re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", slug))


def wake_happy(host, slug, session, attempt, deadline):
    """Send only to an existing, idle local agent with an empty composer, in its last message mode.

    ``attempt`` makes the message ID: Happy takes one message per attempt, slug and session. It is the
    boot time here; coord-watchdog, which uses this too, names each of its attempts.
    Happy has no conditional send, so the status is read last, right before the send; a run the
    owner starts in between gets the message queued behind it (``queue`` never interrupts a run)."""
    path = f"/v0/agents/{session}"

    def request(suffix="", body=None):
        remaining = deadline - host.now()
        return host.happy_request(path + suffix, min(5, remaining), body) if remaining > 0 else (0, {})

    status, data = request("/mode")
    if status in (0, 503):
        return "wait", "Happy Agent noch nicht erreichbar"
    if status == 404:
        return "manual", "Sitzung lokal nicht für Nachrichten verfügbar"
    mode = data.get("mode")
    if status != 200 or not isinstance(mode, dict) or not mode:
        return "manual", "Nachrichtenmodus fehlt"
    status, data = request("/draft")
    if status in (0, 503):
        return "wait", "Happy Agent noch nicht erreichbar"
    draft = data.get("draft")
    value = draft["value"] if isinstance(draft, dict) and "value" in draft else "unknown"
    if status != 200 or not (value is None or (isinstance(value, dict) and value.get("text") == "")):
        return "manual", "Entwurf im Eingabefeld"
    status, data = request()
    if status in (0, 503):
        return "wait", "Happy Agent noch nicht erreichbar"
    agent = data.get("agent")
    if status != 200 or not isinstance(agent, dict) or agent.get("id") != session \
            or agent.get("canSendMessages") is not True:
        return "manual", "Sitzung lokal nicht für Nachrichten verfügbar"
    if agent.get("archivedAt") is not None:
        return "manual", "Sitzung ist archiviert"
    if agent.get("pendingQuestionId") is not None:
        return "manual", "offene Frage in der Sitzung"
    if not happy_idle(agent, session):
        return "manual", BUSY
    # Happy deduplicates sends by message ID, including across interrupted or forced runs.
    message_id = "r" + hashlib.sha256(f"{attempt}:{slug}:{session}".encode()).hexdigest()[:23]
    status, _ = request("/send", {"id": message_id, "text": f"coordinator-start {slug}",
                                  "mode": mode, "delivery": "queue"})
    if status == 202:
        return "ok", "Anstoß an Happy übergeben"
    if status in (0, 503):
        return "wait", UNCONFIRMED
    return "manual", f"{REJECTED} (HTTP {status})"


def check_coordinations(host, host_name, boot, mem, dry, p, deadline):
    if "coords_done" in mem and not dry:
        for result in mem["coords_done"]:
            p.add(*result)
        return
    # Read even after the deadline (agent-run may have used the window): the lines still guide the owner.
    rc, out, _ = host.run([cfg("WORK_BIN"), "coord", "list", "--json"], 15)
    try:
        rows = json.loads(out)["coordinations"] if rc == 0 else None
    except (TypeError, KeyError, ValueError):
        rows = None
    if not isinstance(rows, list):
        return p.add("coord-register", "wait", "Koordinationsregister nicht erreichbar: `work coord list`")

    results = []
    sent = mem.setdefault("coords_sent", {})
    tried = mem.setdefault("coords_tried", {})  # posted, but Happy's answer was lost
    for row in rows:
        slug = text_field(row, "slug")
        lead = row.get("lead") if isinstance(row, dict) and isinstance(row.get("lead"), dict) else {}
        lead_host = text_field(lead, "host")
        client, session = text_field(lead, "client"), text_field(lead, "session")
        # coordinator-start records hostname -s and a session ID when it registers a lead.
        # The Work App also allows incomplete records, which have no local session to resume.
        if not slug or not client or not session or short_hostname(lead_host) != short_hostname(host_name):
            continue
        app = {"claude": "Claude Desktop", "happy": "Happy"}.get(client, client)
        # Keep each coordination on one line even when a register field contains a line break.
        details = [app, f"Sitzung {session}"]
        details.extend(text_field(lead, field) for field in ("folder", "link") if text_field(lead, field))
        target = " · ".join(" ".join(part.splitlines()) for part in details)
        topic = " ".join(slug.split())
        action = f"Sitzung öffnen und `coordinator-start {topic}` senden"
        status, reason = "manual", ""
        if since_boot(row, boot):
            status, action = "ok", "seit dem Neustart aktiv"
        elif (not dry and client == "happy" and text_field(lead, "user") == getpass.getuser()
              and wakeable(slug, session)):
            if sent.get(slug) == session:
                status, reason = "ok", "Anstoß an Happy übergeben"
            elif host.now() >= deadline:
                reason = "Frist abgelaufen, nicht gesendet"
            else:
                status, reason = wake_happy(host, slug, session, boot, deadline)
                if status == "ok":
                    sent[slug] = session
                elif reason == UNCONFIRMED:
                    tried[slug] = session
            if status != "ok" and tried.get(slug) == session:
                reason = "Anstoß evtl. schon übergeben, erst in der Sitzung nachsehen"
            if status == "ok":
                action = f"`coordinator-start {slug}` gesendet"
        suffix = f" ({reason})" if reason else ""
        results.append(["coord", status, f"{topic} · {target} → {action}{suffix}"])
    if not results:
        results.append(["coord-register", "ok", "Keine Koordination für diesen Host eingetragen"])
    if not dry and all(status != "wait" for _, status, _ in results):
        mem["coords_done"] = results
    for result in results:
        p.add(*result)


def no_deploys(ts):
    """The hours in which nothing is deployed (backups), 01:00 to 06:45."""
    t = time.localtime(ts)
    return (1, 0) <= (t.tm_hour, t.tm_min) < (6, 45)


def check_agent_account(host, mem, dry, ready, p):
    """macOS updates recreate the agent account with primary group ``staff`` (27.3, 27.3.1): agent-run
    then refuses to start workers as it. The repair command runs once per boot."""
    user = cfg("AGENT_USER")
    group = host.primary_group(user)
    if group is None:
        return
    if group not in ("staff", "admin"):
        text = f"Benutzer {user}: eigene Gruppe"
        return p.add("agent-user", "ok", text + (" (nach dem macOS-Update repariert)" if mem.get("agent_user") else ""))
    text = f"Benutzer {user} ist wieder in der Gruppe {group} (macOS-Update)"
    command = cfg("AGENT_USER_REPAIR")
    if not command or mem.get("agent_user"):
        failed = f" – Reparatur ohne Erfolg ({mem['agent_user']})" if mem.get("agent_user") else ""
        hand = command or cfg("AGENT_USER_MANUAL")
        return p.add("agent-user", "manual", text + failed + (f" – im Terminal: `{hand}`" if hand else ""))
    if not ready:
        return p.add("agent-user", "wait", text + ": wartet auf Netz und SSH-Schlüssel")
    if no_deploys(host.now()):
        return p.add("agent-user", "wait", text + ": wird nach 06:45 repariert")
    if not dry:
        rc, out, err = host.run(["/bin/sh", "-c", command])
        mem["agent_user"] = f"Exit {rc}: " + (" ".join((err or out).split())[-200:] or "keine Ausgabe")
    p.add("agent-user", "wait", text + ": Reparatur " + ("wäre fällig" if dry else "angestoßen"))


def job_hints(host, p):
    handled = {SSH_ADD, relay_sync(), PACSERVER, AGENT_RUN, SELF, *tunnels()}
    bad = [f"{label} ({status})" for label, pid, status in host.jobs()
           if pid is None and status != 0 and label not in handled
           and not (label == WATCHDOG and status == 1)]  # coord-watchdog exit 1 = findings
    if bad:
        p.add("jobs", "hint", "LaunchAgents mit Exit ≠ 0: " + ", ".join(sorted(bad)))


def one_pass(host, host_name, boot, mem, dry, deadline):
    p = Pass()
    net = host.network_ok(cfg("NET_HOST"))
    p.add("net", "ok" if net else "wait", "Netz und DNS ok" if net else f"Netz/DNS noch nicht da ({cfg('NET_HOST')})")
    check_ssh(host, mem, dry, p)
    pac_job = None
    if not mem.get("relogin"):
        tunnel = check_tunnel(host, p)
        check_relay(host, mem, dry, tunnel, p)
        pac_job = check_pac(host, p)
    ssh = next(c.status for c in p.checks if c.key == "ssh")
    # A skipped check (job not loaded, launchctl failed) proves nothing: then the agent must hold keys.
    ssh_ready = ssh in ("ok", "hint") or (ssh == "skip" and (host.ssh_keys() or 0) >= max(mem.get("expected_keys") or 0, 1))
    check_agent_run(host, mem, dry, net and (ssh_ready or dry), p, deadline)  # a dry run only lists
    if mem.get("relogin"):
        return p, None
    # After the worker restarts, whose last minute it must not use; an error here stays in this step.
    try:
        check_coordinations(host, host_name, boot, mem, dry, p, deadline)
    except Exception as exc:  # noqa: BLE001 - never let the register or Happy stop the other checks
        p.add("coord-register", "wait", f"Koordinationen nicht geprüft ({type(exc).__name__}): `work coord list`")
    check_agent_account(host, mem, dry, net and ssh_ready, p)  # last: its deploy uses up the others' time
    return p, pac_job


# ------------------------------------------------------------------ result


def checklist(host_name, boot, login, status, p, relogin=False):
    head = {"ok": "alles ok", "open": "Handgriff nötig", "running": "läuft noch", "missed": "nicht geprüft"}
    lines = [f"Nach {'Abmeldung' if relogin else 'Neustart'} {host_name}: Boot {hhmm(boot)}, Anmeldung {hhmm(login)}"
             f" – {head.get(status, status)}"]
    mark = {"ok": "ok", "skip": "–", "hint": "Hinweis", "wait": "offen",
            "fail": "Handgriff nötig", "manual": "Handgriff nötig"}
    for c in p.checks:
        lines.append(f"- [{mark[c.status]}] {c.text}")
    return "\n".join(lines)


def notify(host, title, body):
    script = ["-e", "on run argv", "-e", "display notification (item 2 of argv) with title (item 1 of argv)",
              "-e", "end run"]
    host.run(["osascript", *script, title, body[:250]], 30)


def send_note(host, note, boot):
    """The note on WORK_ITEM (none configured: nothing to do). False when it failed."""
    item = cfg("WORK_ITEM")
    if not item:
        return True
    key = hashlib.sha256(f"{socket.gethostname()}:{boot}:{item}:{note}".encode()).hexdigest()
    rc, _, err = host.run([cfg("WORK_BIN"), "note", item, note,
                          "--idempotency-key", f"after-reboot-{key}"], 60)
    if rc != 0:
        http_status = re.search(r"^work: (HTTP [1-5][0-9]{2})\b", err, re.MULTILINE)
        detail = f" ({http_status[1]})" if http_status else ""
        print(f"after-reboot: work note failed rc={rc}{detail}", file=sys.stderr)
    return rc == 0


def note_parts(text):
    """Use whole checklist lines when splitting at the Work App's note limit."""
    note = ""
    for line in text.split("\n"):
        line = line if len(line) <= WORK_NOTE_LIMIT else line[:WORK_NOTE_LIMIT - 3] + "..."
        if note and len(note) + len(line) + 1 > WORK_NOTE_LIMIT:
            yield note
            note = ""
        note = f"{note}\n{line}" if note else line
    if note:
        yield note


def send_pending(host, mem, boot):
    """The notification, then the work note, each dropped from ``mem`` once sent."""
    if mem.get("notify_pending"):
        notify(host, *mem.pop("notify_pending"))  # best effort: osascript has no useful failure
    notes = mem.get("note_pending") or []
    if isinstance(notes, str):  # from a previous version
        notes = [notes]
    for index, note in enumerate(notes):
        if not send_note(host, note, boot):
            mem["note_pending"] = notes[index:]
            return
    mem.pop("note_pending", None)


def report(host, state_dir, record, text, dry, log_text=None):
    if not dry:
        state_dir.mkdir(parents=True, exist_ok=True)
        (state_dir / "latest.json").write_text(json.dumps(record, indent=2, ensure_ascii=False) + "\n")
        (state_dir / "latest.txt").write_text(text + "\n")
    print(time.strftime("%Y-%m-%dT%H:%M:%S%z") + " " + (log_text or text), flush=True)


def load_state(path):
    try:
        data = json.loads(path.read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_state(path, state):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2) + "\n")
    tmp.replace(path)


def main(argv=None, host=None):
    ap = argparse.ArgumentParser(prog="after-reboot", description=__doc__.split("\n\n")[0])
    ap.add_argument("--force", action="store_true", help="check the current boot again (also when handled)")
    ap.add_argument("--dry-run", action="store_true", help="only read and print; kickstart, restart and note nothing")
    ap.add_argument("--once", action="store_true", help="one pass, no waiting")
    a = ap.parse_args(argv)
    host = host or Host()
    state_dir = Path(cfg("STATE_DIR")).expanduser()
    state_file = state_dir / "state.json"
    state = load_state(state_file)
    boot = host.boot_time()
    if boot is None:
        print("after-reboot: boot time unknown", file=sys.stderr)
        return 2
    host_name = socket.gethostname().split(".")[0]
    login = login_time(host) or boot
    mem = state.get("boots", {}).get(str(int(boot)), {})
    # Points left waiting at the deadline are taken up again (a state without the number is of an older version).
    resumed = mem.get("status") == "open" and bool(mem.get("waiting")) and not a.force
    handled = mem.get("status") in ("ok", "open", "missed") and not resumed
    console = host.console_login()
    if mem and console and console > mem.get("first_run", console) and not a.force:
        # A new login in a known boot: the logout may have ended runs. The rest of the checklist
        # belongs to the boot; an unfinished one goes on with it.
        mem = {k: v for k, v in mem.items()
               if k not in ("runs_done", "runs_left", "runs_seen", "ssh_kicks", "ssh_kick_at", "waiting")}
        mem.update(status="running", first_run=host.now(), relogin=handled or bool(mem.get("relogin")))
        handled = resumed = False
    if handled and not a.force:
        if not a.dry_run and (mem.get("note_pending") or mem.get("notify_pending")):
            send_pending(host, mem, boot)
            save_state(state_file, state)
        return 0
    now = host.now()
    if not mem and not a.force and now - login > float(cfg("WINDOW_MIN")) * 60:
        mem = {"status": "missed", "first_run": now}
        text = checklist(host_name, boot, login, "missed", Pass()) + (
            f"\n- erst {(now - login) / 60:.0f} min nach der Anmeldung gelaufen (z. B. eben installiert):"
            " nichts angestoßen; `after-reboot --force` prüft jetzt")
        keys = host.ssh_keys()
        if host.job(SSH_ADD) and keys:  # learn this host's key count for the next boot, never lower it
            state["expected_keys"] = max(state.get("expected_keys") or 0, keys)
        if not a.dry_run:
            state["boots"] = {str(int(boot)): mem}
            save_state(state_file, state)
        report(host, state_dir, {"boot": boot, "login": login, "status": "missed"}, text, a.dry_run)
        return 0
    relogin = bool(mem.get("relogin")) and not a.force
    if relogin:
        login = console or login
    if a.force:  # confirmed Happy sends of this boot stay sent
        mem = {"expected_keys": mem.get("expected_keys"), "coords_sent": mem.get("coords_sent") or {},
               "coords_tried": mem.get("coords_tried") or {}}
    mem.setdefault("first_run", now)
    # a count learned from this boot's hint is for the next boot only
    learned = state.get("expected_keys") if state.get("expected_keys_from") != int(boot) else None
    mem["expected_keys"] = mem.get("expected_keys") or learned
    deadline = (now if resumed else mem["first_run"]) + float(cfg("DEADLINE_MIN")) * 60
    interval = float(cfg("INTERVAL_S"))
    passes = 0
    while True:
        passes += 1
        p, pac_job = one_pass(host, host_name, boot, mem, a.dry_run, deadline)
        # no pass starts after the deadline: the last one is the one that would end before it
        if p.done or a.once or a.dry_run or host.now() + interval >= deadline or (resumed and passes >= RESUME_PASSES):
            break
        mem["status"] = "open" if resumed else "running"
        if not a.dry_run:
            state.setdefault("boots", {})[str(int(boot))] = mem
            save_state(state_file, state)
        host.sleep(interval)
    if not relogin:
        browser_hint(host, pac_job, p)
        job_hints(host, p)
    unfinished = (a.once or a.dry_run) and not resumed and host.now() + interval < deadline
    status = "ok" if p.done else ("running" if unfinished else "open")
    if status == "ok" and any(c.status == "manual" for c in p.checks):
        status = "open"
    mem["status"] = status
    text = checklist(host_name, boot, login, status, p, relogin)
    record = {"boot": boot, "login": login, "host": host_name, "status": status,
              "checks": [asdict(c) for c in p.checks]}
    log_pass = Pass([c for c in p.checks if c.key != "coord"])
    coord_rows = [c for c in p.checks if c.key == "coord"]
    coord_attention = sum(c.status != "ok" for c in coord_rows)
    if coord_rows:
        log_pass.add("coord", "manual" if coord_attention else "ok",
                     f"Koordinationen: {coord_attention} von {len(coord_rows)} offen, siehe {state_dir / 'latest.txt'}")
    # A login after a logout that ended no run and left nothing to do keeps the boot's checklist.
    quiet = relogin and not resumed and not mem.get("runs_seen") and all(c.status in ("ok", "skip") for c in p.checks)
    # A resumed check speaks up only when fewer points wait than at the last report.
    unchanged = resumed and p.waiting >= mem["waiting"]
    if not (unchanged and not a.dry_run):
        report(host, state_dir, record, text, a.dry_run or quiet,
               None if a.dry_run else checklist(host_name, boot, login, status, log_pass, relogin))
    if a.dry_run:
        return 0 if p.done else 1
    if mem.get("expected_keys"):
        state["expected_keys"] = mem["expected_keys"]
        state.pop("expected_keys_from", None)
    elif mem.get("seen_keys") and status in ("ok", "open"):  # a hint's count: for the next boot only
        state["expected_keys"], state["expected_keys_from"] = mem["seen_keys"], int(boot)
    state["boots"] = {str(int(boot)): mem}  # only the current boot
    if status in ("ok", "open") and not unchanged:
        mem["waiting"] = p.waiting
    if status in ("ok", "open") and not quiet and not unchanged:
        # saved before the sends: an interrupted send is retried by the next interval, never re-checked
        unsent = mem.get("note_pending") or []  # of the boot, when this is a later login
        mem["note_pending"] = ([unsent] if isinstance(unsent, str) else unsent) + list(note_parts(text))
        mem.pop("notify_pending", None)  # an unsent one of an earlier report is out of date
        attention = [c for c in log_pass.checks if c.status in ("wait", "fail", "hint", "manual")]
        if attention and cfg("NOTIFY") == "1":
            label = "Handgriff nötig" if status == "open" or coord_attention else "Hinweis"
            mem["notify_pending"] = [f"{host_name} neu {'angemeldet' if relogin else 'gestartet'}: {label}",
                                     "; ".join(c.text for c in attention)]
    save_state(state_file, state)
    if status in ("ok", "open"):
        send_pending(host, mem, boot)
        save_state(state_file, state)
    return 0 if p.done or unchanged else 1


if __name__ == "__main__":
    raise SystemExit(main())
