"""after-reboot: right after the login following a reboot, check this Mac and restart what failed.

Run by the LaunchAgent ``de.wersdoerfer.after-reboot`` (chezmoi; RunAtLoad, so it runs at every
GUI login, and every 10 minutes after that, which returns at once once the boot is handled). For
each boot it works once, for up to ``AR_DEADLINE_MIN`` minutes, every ``AR_INTERVAL_S`` seconds
until every check passes (network, ssh-agent keys from the keychain, the SOCKS tunnel, the
PAC server, the relay sync job, agent-run's killed runs):

- ``ssh-add-keychain`` failed or loaded fewer keys than this host had before: kickstart it again
  (up to 5 times, 30 s apart);
- the relay sync job (``AR_RELAY_SYNC``) failed: kickstart it once the tunnel on 127.0.0.1:21443 is
  up (up to 2 times);
- runs this reboot killed: ``agent-run after-boot`` (restart with the coordinator token as
  ``work run restart`` does, then start them here);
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
import json
import os
import re
import socket
import subprocess
import sys
import time
import urllib.request
from dataclasses import asdict, dataclass, field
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
EX_NOAPP = 69  # agent-run: work app unreachable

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


class Host:
    uid = os.getuid()

    def boot_time(self):
        rc, out, _ = _run(["sysctl", "-n", "kern.boottime"], 10)
        try:
            return float(out.split("sec = ", 1)[1].split(",", 1)[0])
        except (IndexError, ValueError):
            return None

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

    def network_ok(self, name):
        try:
            return bool(socket.getaddrinfo(name, 443))
        except OSError:
            return False

    def run(self, cmd, timeout=600):
        return _run(cmd, timeout)

    def sleep(self, seconds):
        time.sleep(seconds)

    def now(self):
        return time.time()


# ------------------------------------------------------------------ checks


@dataclass
class Check:
    key: str
    status: str  # ok | wait | fail | skip | hint
    text: str


@dataclass
class Pass:
    checks: list = field(default_factory=list)

    def add(self, key, status, text):
        self.checks.append(Check(key, status, text))

    @property
    def done(self):
        return all(c.status in ("ok", "skip", "hint") for c in self.checks)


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
    if host.job(AGENT_RUN) is None:
        return p.add("runs", "skip", "agent-run nicht eingerichtet")
    if mem.get("runs_done"):
        return p.add(*mem["runs_done"])
    left = mem.get("runs_left") or []
    hints = (" – " + "; ".join(left)) if left else ""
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
    names = {}
    for row in rows:
        names.setdefault(row.get("outcome"), []).append(row.get("run"))
    text = ("agent-run: kein Lauf vom Neustart betroffen" if not rows else "agent-run: " + "; ".join(
        f"{outcome} {', '.join(runs)}" for outcome, runs in sorted(names.items())))
    # Not restarted or not started here (refused by the work app, left to the coordinator, run lock
    # busy): the owner hears of it. agent-run reports each only once, so they are kept across passes.
    left = mem.setdefault("runs_left", [])
    left += [f"{row.get('run')}: {row.get('detail')}" for row in rows
             if row.get("outcome") in ("refused", "skipped", "queued")]
    if "pending" in names:
        return p.add("runs", "wait", text + (" – " + "; ".join(left) if left else ""))
    result = ("hint", text + " – " + "; ".join(left) + " (work run show)") if left else ("ok", text)
    if not dry:
        mem["runs_done"] = ["runs", *result]
    return p.add("runs", *result)


def job_hints(host, p):
    handled = {SSH_ADD, relay_sync(), PACSERVER, AGENT_RUN, SELF, *tunnels()}
    bad = [f"{label} ({status})" for label, pid, status in host.jobs()
           if pid is None and status != 0 and label not in handled
           and not (label == WATCHDOG and status == 1)]  # coord-watchdog exit 1 = findings
    if bad:
        p.add("jobs", "hint", "LaunchAgents mit Exit ≠ 0: " + ", ".join(sorted(bad)))


def one_pass(host, mem, dry, deadline):
    p = Pass()
    net = host.network_ok(cfg("NET_HOST"))
    p.add("net", "ok" if net else "wait", "Netz und DNS ok" if net else f"Netz/DNS noch nicht da ({cfg('NET_HOST')})")
    check_ssh(host, mem, dry, p)
    tunnel = check_tunnel(host, p)
    check_relay(host, mem, dry, tunnel, p)
    pac_job = check_pac(host, p)
    ssh = next(c.status for c in p.checks if c.key == "ssh")
    # A skipped check (job not loaded, launchctl failed) proves nothing: then the agent must hold keys.
    ssh_ready = ssh in ("ok", "hint") or (ssh == "skip" and (host.ssh_keys() or 0) >= max(mem.get("expected_keys") or 0, 1))
    check_agent_run(host, mem, dry, net and (ssh_ready or dry), p, deadline)  # a dry run only lists
    return p, pac_job


# ------------------------------------------------------------------ result


def checklist(host_name, boot, login, status, p):
    head = {"ok": "alles ok", "open": "Handgriff nötig", "running": "läuft noch", "missed": "nicht geprüft"}
    lines = [f"Nach Neustart {host_name}: Boot {hhmm(boot)}, Anmeldung {hhmm(login)} – {head.get(status, status)}"]
    mark = {"ok": "ok", "skip": "–", "hint": "Hinweis", "wait": "offen", "fail": "Handgriff nötig"}
    for c in p.checks:
        lines.append(f"- [{mark[c.status]}] {c.text}")
    return "\n".join(lines)


def notify(host, title, body):
    script = ["-e", "on run argv", "-e", "display notification (item 2 of argv) with title (item 1 of argv)",
              "-e", "end run"]
    host.run(["osascript", *script, title, body[:250]], 30)


def send_note(host, note):
    """The note on WORK_ITEM (none configured: nothing to do). False when it failed."""
    if not cfg("WORK_ITEM"):
        return True
    rc, _, err = host.run([cfg("WORK_BIN"), "note", cfg("WORK_ITEM"), note], 60)
    if rc != 0:
        print(f"after-reboot: work note failed rc={rc} {' '.join(err.split())[:200]}", file=sys.stderr)
    return rc == 0


def send_pending(host, mem):
    """The notification, then the work note, each dropped from ``mem`` once sent."""
    if mem.get("notify_pending"):
        notify(host, *mem.pop("notify_pending"))  # best effort: osascript has no useful failure
    if mem.get("note_pending") and send_note(host, mem["note_pending"]):
        mem.pop("note_pending")


def report(host, state_dir, record, text, dry):
    if not dry:
        state_dir.mkdir(parents=True, exist_ok=True)
        (state_dir / "latest.json").write_text(json.dumps(record, indent=2, ensure_ascii=False) + "\n")
        (state_dir / "latest.txt").write_text(text + "\n")
    print(time.strftime("%Y-%m-%dT%H:%M:%S%z") + " " + text, flush=True)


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
    if mem.get("status") in ("ok", "open", "missed") and not a.force:
        if not a.dry_run and (mem.get("note_pending") or mem.get("notify_pending")):
            send_pending(host, mem)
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
    if a.force:
        mem = {"expected_keys": mem.get("expected_keys")}
    mem.setdefault("first_run", now)
    # a count learned from this boot's hint is for the next boot only
    learned = state.get("expected_keys") if state.get("expected_keys_from") != int(boot) else None
    mem["expected_keys"] = mem.get("expected_keys") or learned
    deadline = mem["first_run"] + float(cfg("DEADLINE_MIN")) * 60
    interval = float(cfg("INTERVAL_S"))
    while True:
        p, pac_job = one_pass(host, mem, a.dry_run, deadline)
        # no pass starts after the deadline: the last one is the one that would end before it
        if p.done or a.once or a.dry_run or host.now() + interval >= deadline:
            break
        mem["status"] = "running"
        if not a.dry_run:
            state.setdefault("boots", {})[str(int(boot))] = mem
            save_state(state_file, state)
        host.sleep(interval)
    browser_hint(host, pac_job, p)
    job_hints(host, p)
    status = "ok" if p.done else ("running" if (a.once or a.dry_run) and host.now() + interval < deadline else "open")
    mem["status"] = status
    text = checklist(host_name, boot, login, status, p)
    record = {"boot": boot, "login": login, "host": host_name, "status": status,
              "checks": [asdict(c) for c in p.checks]}
    report(host, state_dir, record, text, a.dry_run)
    if a.dry_run:
        return 0 if p.done else 1
    if mem.get("expected_keys"):
        state["expected_keys"] = mem["expected_keys"]
        state.pop("expected_keys_from", None)
    elif mem.get("seen_keys") and status in ("ok", "open"):  # a hint's count: for the next boot only
        state["expected_keys"], state["expected_keys_from"] = mem["seen_keys"], int(boot)
    state["boots"] = {str(int(boot)): mem}  # only the current boot
    if status in ("ok", "open"):
        # saved before the sends: an interrupted send is retried by the next interval, never re-checked
        mem["note_pending"] = text if len(text) <= 1400 else text[:1397] + "..."
        attention = [c for c in p.checks if c.status in ("wait", "fail", "hint")]
        if attention and cfg("NOTIFY") == "1":
            mem["notify_pending"] = [f"{host_name} neu gestartet: {'Handgriff nötig' if status == 'open' else 'Hinweis'}",
                                     "; ".join(c.text for c in attention)]
    save_state(state_file, state)
    if status in ("ok", "open"):
        send_pending(host, mem)
        save_state(state_file, state)
    return 0 if p.done else 1


if __name__ == "__main__":
    raise SystemExit(main())
