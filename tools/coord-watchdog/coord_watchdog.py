"""coord-watchdog: deterministic checker for the coordination pipeline.

Runs one check cycle (launchd, every 5 minutes on the Studio), compares the
coordination directory against thresholds and escalates each finding once:
(a) a message into the coordinator session when a non-interactive mechanism is
configured (none exists today, so this stage is skipped), (b) after the
finding persisted for ESCALATE_MIN one bounded headless Claude diagnosis run,
(c) a notification to the owner when that run has finished (or could not
start). A silent Happy coordination on this host is nudged first, and a silent
coordination or a broken login also goes to Telegram. No LLM in the normal
path; never reads session transcripts.

Python 3 stdlib only. See README.md for the checks, settings and state files.
"""

from __future__ import annotations

import argparse
import fcntl
import getpass
import json
import math
import os
import re
import shlex
import signal
import socket
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

HOME = Path.home()
TOOL_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOL_DIR.parent / "after-reboot"))

import after_reboot  # noqa: E402  (Happy's local API, wake_happy, the private site file)

BRIEF_TEMPLATE = TOOL_DIR / "diag-brief.md"
BRIEF_TEMPLATE_WORKAPP = TOOL_DIR / "diag-brief-workapp.md"

# Every setting: name -> (default, kind). Read from CW_<NAME> in the
# environment, after an optional --config file of NAME=VALUE lines.
DEFAULTS: dict[str, tuple[str, str]] = {
    # file: the old coordination directory (until the cutover); workapp: runs, flags and heartbeats
    # of the work app (plan coord-state-work-app § 3.5). Two weeks after the cutover file mode goes.
    "SOURCE": ("", "str"),  # empty: the host switch file (see coord_source_default), else file
    "COORD_DIR": (str(HOME / "workspaces/ws-work-planning/coordination"), "path"),
    "STATE_DIR": ("", "path"),  # default: <COORD_DIR>/watchdog (file), ~/.local/state/coord-watchdog (workapp)
    "HOST": ("", "str"),  # default: short host name (workapp: own heartbeat watchdog-<host>, primary check)
    "COORDINATOR_AGENT": ("coordinator", "str"),
    # The host of the coordinator session (Claude Desktop, ~/projects/matters): its watchdog reports
    # `host-rebooted` when the host booted after the coordinator's last heartbeat (its 30-minute check
    # is a session job and does not survive a reboot).
    "COORDINATOR_HOST": ("studio", "str"),
    # Topic coordinations (agent-stuff coordinator-start <topic>, work-ledger docs/design-coordinations-life.md):
    # a `coord-<topic>` sign of life older than this is `coord-stale` (the work app's own stale limit,
    # WORK_COORDINATION_STALE_S, is 2 h); 0 disables the check. A registered coordination counts only the
    # heartbeat admitted with its current version (`sign_of_life` of `work coord list`); an unregistered
    # topic's heartbeat is forgotten COORD_FORGET_DAYS after its last beat (a session that ended for good).
    "COORD_STALE_MIN": ("120", "float"),
    "COORD_FORGET_DAYS": ("7", "float"),
    # A stale coordination led by this user's Happy on this host gets `coordinator-start <topic>` every so many
    # minutes (from the third attempt on the gap doubles, at most NUDGE_MAX_GAP_MIN) until it shows a sign of
    # life; the owner hears of it after two intervals, or at once when no nudge is possible. 0: no nudges.
    "COORD_NUDGE_MIN": ("30", "float"),
    # Minutes this host's Happy daemon may stay without an answer before `happy-down`; 0 disables the check.
    "HAPPY_DOWN_MIN": ("10", "float"),
    # The Stamm's register key (no subject topic, owner 2026-12-17): its life is the `coordinator` heartbeat
    # (`heartbeat` finding), not reported twice.
    "STAMM_TOPIC": ("stamm", "str"),
    "HUNG_HEARTBEAT_MIN": ("15", "float"),
    "HUNG_PROGRESS_MIN": ("60", "float"),
    "PRIMARY_STALE_MIN": ("30", "float"),
    "STUCK_MIN": ("60", "float"),
    "CPU_PROGRESS_SEC": ("20", "float"),
    "ACK_MIN": ("30", "float"),
    "HEARTBEAT_MIN": ("45", "float"),
    "AUTOMERGE_OFF_MAX_MIN": ("1440", "float"),
    "QUEUE_STALL_MIN": ("120", "float"),
    "USAGE_MAX_AGE": ("1h", "str"),
    "USAGE_PROVIDERS": ("claude", "str"),  # comma list; empty: every provider
    "LOAD_THRESHOLD": ("", "float"),  # busy CPUs; default: 95 % of the CPU count
    "LOAD_SUSTAIN_MIN": ("30", "float"),
    # Work-app mode: minutes a heavy-slot waiter may stay stopped (kill -STOP, Ctrl-Z) before `waiter-stopped`.
    "STOPPED_WAITER_MIN": ("60", "float"),
    "SWAP_THRESHOLD_GB": ("16", "float"),
    "SWAP_SUSTAIN_MIN": ("15", "float"),
    "ESCALATE_MIN": ("15", "float"),
    "DIAG_ENABLED": ("1", "bool"),
    "DIAG_TIMEOUT_MIN": ("15", "float"),
    "DIAG_MIN_INTERVAL_MIN": ("60", "float"),
    "DIAG_MODEL": ("claude-opus-5-5", "str"),
    "MESSAGE_CMD": ("", "str"),
    "FEEDER_ENV": ("BACKLOG_MAX=20 BACKLOG_HOURS=48", "str"),
    # Sends its standard input as one Telegram message (exit 0: Telegram took it). Empty: the private site
    # file's CW_TELEGRAM_CMD; without one nothing is sent. Only for a silent coordination and a broken login.
    "TELEGRAM_CMD": ("", "str"),
    "NOTIFY_WORK_ITEM": ("coord-watchdog", "str"),
    "CLAUDE_BIN": ("claude", "str"),
    "WORK_BIN": ("work", "str"),
    "PYTHON_BIN": (sys.executable, "str"),
    # Workapp heartbeat: this host's load and heavy-slot queue (`heavy-slot --status --json`), read by
    # the work app's host placement (work-ledger docs/runs-api.md, "Host placement").
    "HEAVY_SLOT_BIN": (str(Path(__file__).resolve().parents[1] / "heavy-slot/bin/heavy-slot"), "str"),
    # Agent logins of this host (tools/agent-auth): token files, keychain, Codex; checked every
    # AUTH_CHECK_MIN minutes on every host (0 disables), and in every cycle while a login is broken,
    # so that its end shows at once. A warning (expiring within the tool's 30 days,
    # keychain only) and a broken or expired login are separate findings; both go to the owner at
    # once, without a diagnosis run (only the owner can create a token).
    "AUTH_CHECK_MIN": ("60", "float"),
    "AGENT_AUTH_BIN": (str(Path(__file__).resolve().parents[1] / "agent-auth/bin/agent-auth"), "str"),
    # Daily duties, only on DAILY_HOST (one fixed host, so no duty runs twice; 0 disables one). Harness problems: the
    # `## Runner: harness problems` sections of finished attempts (work-app mode only).
    "DAILY_HOST": ("studio", "str"),
    "PROBLEMS_INTERVAL_MIN": ("1440", "float"),
    "PROBLEMS_LOOKBACK_DAYS": ("7", "float"),
    # Lockfiles of the owner's repos against OSV (tools/lock-audit); one line per new finding.
    # Space-separated paths and globs; a missing path is skipped and named in watchdog.log.
    "LOCK_AUDIT_INTERVAL_MIN": ("1440", "float"),
    "LOCK_AUDIT_PATHS": (" ".join(f"~/projects/{r}" for r in (
        "archive", "cast-bootstrap5", "cast-react", "cast-svelte", "cast-vue", "cast-webcomponents",
        "cast_hosting", "cast_registry", "daybook", "desktop-django-starter", "django-cast", "django-chat",
        "django-indieweb", "django-resume", "djdesk", "echoport", "fastdeploy", "games", "graphyard", "homelab",
        "homepage", "kptncook", "mailgun-relay", "nyxmon", "ops-control", "ops-deploy", "ops-library", "opsgate",
        "pi-extensions", "pipy", "podcast", "podcast-pipeline", "podcast-transcript", "python-podcast",
        "slopscope", "specsync", "voxhelm", "work-ledger")), "str"),
    # More paths, for repos whose names must not stand here; empty: CW_LOCK_AUDIT_MORE_PATHS of the private site file.
    "LOCK_AUDIT_MORE_PATHS": ("", "str"),
    # vault-migration holds the password migration (real user data, scout G 1209): never sent.
    "LOCK_AUDIT_EXCLUDE": ("*/vault-migration/*", "str"),
    # lock-audit `--go-public` (go.mod names no registry, so the caller asserts its modules are
    # public): auto = only while LOCK_AUDIT_PATHS is the built-in list of the owner's repos, whose Go
    # modules (those of LOCK_AUDIT_MORE_PATHS too) are public; 1 = always (custom paths too); 0 = never (Go
    # modules counted, not sent).
    "LOCK_AUDIT_GO_PUBLIC": ("auto", "str"),
    "LOCK_AUDIT_BIN": (str(Path(__file__).resolve().parents[1] / "lock-audit/bin/lock-audit"), "str"),
    "LOCK_AUDIT_ALLOWLIST": (str(Path(__file__).resolve().parents[1] / "lock-audit/allowlist.toml"), "str"),
    "LOCK_AUDIT_TIMEOUT_SEC": ("600", "float"),
    # 1: the daily duties run in a detached child (`coord-watchdog daily`), so the check process
    # ends at once and launchd's next interval is never skipped; 0 runs them inline (tests).
    "DAILY_DETACH": ("1", "bool"),
    # Workers that katharina/atlas-run.sh hands to atlas: progress is read there.
    "ATLAS_SSH": ("ssh -o BatchMode=yes -o ConnectTimeout=10 atlas", "str"),
    "ATLAS_COORD_DIR": ("", "str"),  # default: COORD_DIR (atlas-run.sh uses the same path)
    "ATLAS_TIMEOUT_SEC": ("60", "float"),
    # Test hooks.
    "PS_OUT": ("", "path"),
    "SWAPUSAGE": ("", "str"),  # instead of `sysctl -n vm.swapusage`
    "NOW": ("", "float"),
    "BOOT_TIME": ("", "float"),  # instead of `sysctl -n kern.boottime`
}


class ConfigError(Exception):
    pass


def coord_source_default() -> str:
    """The host's switch file ~/.config/coordination/source (COORD_SOURCE_FILE overrides the path):
    "workapp" from the cutover on, "file" when it is missing. One file for every reader."""
    path = Path(os.environ.get("COORD_SOURCE_FILE") or HOME / ".config/coordination/source")
    try:
        return path.read_text().strip() or "file"
    except OSError:
        return "file"


def read_config_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for n, raw in enumerate(path.read_text().splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            raise ConfigError(f"{path}:{n}: expected NAME=VALUE")
        key, value = line.split("=", 1)
        key = key.strip().removeprefix("CW_")
        if key not in DEFAULTS:
            raise ConfigError(f"{path}:{n}: unknown setting {key}")
        values[key] = value.strip()
    return values


def parse_duration_minutes(value: str) -> float:
    m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([smhd]?)\s*", value)
    if not m:
        raise ConfigError(f"bad duration {value!r}")
    n = float(m.group(1))
    return n * {"s": 1 / 60, "m": 1, "h": 60, "d": 1440, "": 1}[m.group(2)]


@dataclass
class Config:
    raw: dict[str, str]

    @classmethod
    def load(cls, config_file: str | None, env: dict[str, str] | None = None) -> "Config":
        env = os.environ if env is None else env
        raw = {k: d for k, (d, _) in DEFAULTS.items()}
        if config_file:
            raw.update(read_config_file(Path(config_file).expanduser()))
        for key in DEFAULTS:
            if f"CW_{key}" in env:
                raw[key] = env[f"CW_{key}"]
        cfg = cls(raw)
        for key, (_, kind) in DEFAULTS.items():
            value = raw[key]
            if kind == "float" and value != "":
                try:
                    float(value)
                except ValueError:
                    raise ConfigError(f"{key}: not a number: {value!r}") from None
        if raw["USAGE_MAX_AGE"]:
            parse_duration_minutes(raw["USAGE_MAX_AGE"])
        raw["SOURCE"] = raw["SOURCE"] or coord_source_default()
        raw["TELEGRAM_CMD"] = raw["TELEGRAM_CMD"] or after_reboot.site_values().get("CW_TELEGRAM_CMD", "")
        raw["LOCK_AUDIT_MORE_PATHS"] = (raw["LOCK_AUDIT_MORE_PATHS"]
                                        or after_reboot.site_values().get("CW_LOCK_AUDIT_MORE_PATHS", ""))
        if raw["SOURCE"] not in ("file", "workapp"):
            raise ConfigError(f"SOURCE: file or workapp, not {raw['SOURCE']!r}")
        return cfg

    def s(self, key: str) -> str:
        return self.raw[key]

    def f(self, key: str) -> float:
        return float(self.raw[key])

    def b(self, key: str) -> bool:
        return self.raw[key].strip().lower() in ("1", "true", "yes", "on")

    def path(self, key: str) -> Path:
        return Path(self.raw[key]).expanduser()

    @property
    def coord_dir(self) -> Path:
        return self.path("COORD_DIR")

    @property
    def workapp(self) -> bool:
        return self.raw["SOURCE"] == "workapp"

    @property
    def host(self) -> str:
        return (self.raw["HOST"] or socket.gethostname().split(".")[0]).lower()

    @property
    def state_dir(self) -> Path:
        if self.raw["STATE_DIR"]:
            return self.path("STATE_DIR")
        if self.workapp:
            return HOME / ".local/state/coord-watchdog"
        return self.coord_dir / "watchdog"

    @property
    def load_threshold(self) -> float:
        if self.raw["LOAD_THRESHOLD"]:
            return self.f("LOAD_THRESHOLD")
        return 0.95 * (os.cpu_count() or 1)

    def now(self) -> float:
        return self.f("NOW") if self.raw["NOW"] else time.time()


# ---------------------------------------------------------------- processes


@dataclass
class Proc:
    pid: int
    ppid: int
    cpu: float
    command: str


def parse_cputime(value: str) -> float:
    """ps TIME: [dd-][hh:]mm:ss[.cc]."""
    days = 0
    if "-" in value:
        d, value = value.split("-", 1)
        days = int(d)
    total = 0.0
    for part in value.split(":"):
        total = total * 60 + float(part)
    return days * 86400 + total


def read_procs(cfg: Config) -> dict[int, Proc]:
    if cfg.raw["PS_OUT"]:
        text = cfg.path("PS_OUT").read_text()
    else:
        text = subprocess.run(
            ["ps", "-axwwS", "-o", "pid=,ppid=,time=,command="],
            capture_output=True, text=True, check=True, timeout=60,
        ).stdout
    procs: dict[int, Proc] = {}
    for line in text.splitlines():
        parts = line.split(None, 3)
        if len(parts) < 4:
            continue
        try:
            p = Proc(int(parts[0]), int(parts[1]), parse_cputime(parts[2]), parts[3])
        except ValueError:
            continue
        procs[p.pid] = p
    return procs


def tree_cpu(procs: dict[int, Proc], root: int) -> float:
    children: dict[int, list[int]] = {}
    for p in procs.values():
        children.setdefault(p.ppid, []).append(p.pid)
    total, todo, seen = 0.0, [root], set()
    while todo:
        pid = todo.pop()
        if pid in seen or pid not in procs:
            continue
        seen.add(pid)
        total += procs[pid].cpu
        todo.extend(children.get(pid, []))
    return total


RUN_SH = re.compile(r"^(?:\S*/)?bash\s+(\S*run\.sh)\s+(\S+)\s*$")


def katharina_workers(cfg: Config, procs: dict[int, Proc]) -> dict[str, Proc]:
    """Running `run.sh <name>` and `atlas-run.sh <name>` processes of coordination/katharina."""
    kdir = cfg.coord_dir / "katharina"
    cdir = cfg.coord_dir / "codex"
    out: dict[str, Proc] = {}
    for p in procs.values():
        m = RUN_SH.match(p.command)
        if not m:
            continue
        script, name = m.groups()
        if script.startswith("/"):
            if Path(script).parent.resolve() != kdir.resolve():
                continue
        elif not (kdir / f"{name}.md").exists() or (cdir / f"{name}.md").exists():
            continue
        out[name] = p
    return out


def is_atlas_wrapper(p: Proc) -> bool:
    """`atlas-run.sh <name>` only waits (ssh + sleep) while the worker runs on atlas."""
    m = RUN_SH.match(p.command)
    return bool(m) and Path(m.group(1)).name == "atlas-run.sh"


ATLAS_SIZES = "#coord-watchdog-sizes"


@dataclass
class AtlasProbe:
    procs: dict[int, Proc] = field(default_factory=dict)
    sizes: dict[str, tuple[int, int]] = field(default_factory=dict)
    error: str = ""


def probe_atlas(cfg: Config, names: list[str]) -> AtlasProbe:
    """One ssh call: the process table on atlas and log/.out sizes of the given workers."""
    kdir = Path(cfg.s("ATLAS_COORD_DIR") or str(cfg.coord_dir)) / "katharina"
    script = "\n".join([
        "ps -axwwS -o pid=,ppid=,time=,command= || exit 3",
        f"echo {shlex.quote(ATLAS_SIZES)}",
        f"cd {shlex.quote(str(kdir))} || exit 4",
        f"for n in {' '.join(shlex.quote(n) for n in names)}; do",
        '  printf "%s %s %s\\n" "$n" "$(stat -f %z "logs/$n.log" 2>/dev/null || echo -1)"'
        ' "$(stat -f %z "$n.out" 2>/dev/null || echo -1)"',
        "done",
        "",
    ])
    # bash -s reads the script from stdin, whatever the login shell on atlas is.
    cmd = shlex.split(cfg.s("ATLAS_SSH")) + ["bash", "-s"]
    try:
        r = subprocess.run(cmd, input=script, capture_output=True, text=True,
                           timeout=cfg.f("ATLAS_TIMEOUT_SEC"))
    except (OSError, subprocess.TimeoutExpired) as exc:
        return AtlasProbe(error=str(exc)[:160])
    ps_text, marker, size_text = r.stdout.partition(ATLAS_SIZES + "\n")
    if r.returncode != 0 or not marker:
        err = " ".join(r.stderr.split())[:160]
        return AtlasProbe(error=f"exit {r.returncode}{': ' + err if err else ''}")
    probe = AtlasProbe()
    for line in ps_text.splitlines():
        parts = line.split(None, 3)
        if len(parts) < 4:
            continue
        try:
            p = Proc(int(parts[0]), int(parts[1]), parse_cputime(parts[2]), parts[3])
        except ValueError:
            continue
        probe.procs[p.pid] = p
    for line in size_text.splitlines():
        parts = line.split()
        if len(parts) == 3:
            try:
                probe.sizes[parts[0]] = (int(parts[1]), int(parts[2]))
            except ValueError:
                continue
    return probe


def atlas_worker(probe: AtlasProbe, name: str) -> Proc | None:
    """The topmost `run.sh <name>` process on atlas (started by atlas-run.sh).

    Bash subshells and `$(...)` keep the parent's argv, so several processes
    can match; the one whose parent does not match is the worker itself."""
    def matches(p: Proc) -> bool:
        m = RUN_SH.match(p.command)
        return bool(m) and m.group(2) == name and Path(m.group(1)).name == "run.sh"

    found = [p for p in probe.procs.values() if matches(p)]
    top = [p for p in found if not (p.ppid in probe.procs and matches(probe.procs[p.ppid]))]
    return min(top or found, key=lambda p: p.pid, default=None)


def size(path: Path) -> int:
    try:
        return path.stat().st_size
    except OSError:
        return -1


def mtime(path: Path) -> float | None:
    try:
        return path.stat().st_mtime
    except OSError:
        return None


def minutes(seconds: float) -> str:
    return f"{seconds / 60:.0f} min"


# ---------------------------------------------------------------- checks


@dataclass
class Finding:
    key: str
    kind: str
    detail: str


@dataclass
class CheckResult:
    findings: list[Finding] = field(default_factory=list)
    info: list[str] = field(default_factory=list)
    # Work-app mode: this cycle's `heavy-slot --status --json` (read once: findings and heartbeat).
    slots: dict = field(default_factory=dict)
    # Work-app mode: the coordinator's last heartbeat (None: none or not read this cycle).
    coord_seen: float | None = None
    # Lead of each stale coordination as the register names it this cycle ({}: not registered); a finding kept
    # open because the register could not be read has no entry.
    leads: dict[str, dict] = field(default_factory=dict)

    def add(self, key: str, kind: str, detail: str) -> None:
        self.findings.append(Finding(key, kind, detail))


def check_codex(cfg: Config, procs: dict[int, Proc], now: float, res: CheckResult) -> None:
    cdir = cfg.coord_dir / "codex"
    if not cdir.is_dir():
        res.add("codex-dir", "codex-dir-missing", f"{cdir} does not exist")
        return
    lock = cdir / "feeder.lock"
    pid = None
    try:
        pid = int(os.readlink(lock))
    except (OSError, ValueError):
        pass
    alive = pid is not None and pid in procs and "feeder" in procs[pid].command
    deliberate = [f for f in ("stop.flag", "autoround.off") if (cdir / f).exists()]
    if alive:
        res.info.append(f"feeder alive (pid {pid})")
    elif deliberate:
        res.info.append(f"feeder not running; deliberate pause: {', '.join(deliberate)}")
    else:
        res.add("feeder-dead", "feeder-dead",
                f"codex/feeder.sh is not running (lock pid {pid}) and neither stop.flag nor autoround.off exists")
    queue = cdir / "queue.txt"
    try:
        entries = [ln for ln in queue.read_text().splitlines() if ln.strip()]
    except OSError:
        entries = []
    running = sum(1 for p in procs.values() if "codex exec" in p.command)
    res.info.append(f"codex queue {len(entries)}, running codex jobs {running}")
    if entries and alive:
        started = mtime(cdir / "started.txt") or 0
        last = ""
        try:
            with open(cdir / "feeder.log", "rb") as fh:
                fh.seek(0, 2)
                fh.seek(max(0, fh.tell() - 4096))
                lines = fh.read().decode(errors="replace").strip().splitlines()
                last = lines[-1] if lines else ""
        except OSError:
            pass
        idle = now - started
        if idle > cfg.f("QUEUE_STALL_MIN") * 60 and "quota guard refused" not in last:
            res.add("codex-queue-stalled", "codex-queue-stalled",
                    f"{len(entries)} briefs queued, nothing started for {minutes(idle)}; feeder.log: {last[:120]}")
    off = cfg.coord_dir / "katharina" / "automerge.off"
    off_m = mtime(off)
    if off_m is not None:
        age = now - off_m
        res.info.append(f"automerge.off present for {minutes(age)}")
        if age > cfg.f("AUTOMERGE_OFF_MAX_MIN") * 60:
            reason = ""
            try:
                reason = off.read_text().strip().splitlines()[0][:120]
            except (OSError, IndexError):
                pass
            res.add("automerge-off", "automerge-off-old",
                    f"katharina/automerge.off exists for {minutes(age)}: {reason}")


def check_katharina(cfg: Config, procs: dict[int, Proc], now: float, state: dict,
                    res: CheckResult) -> None:
    kdir = cfg.coord_dir / "katharina"
    if not kdir.is_dir():
        res.add("katharina-dir", "katharina-dir-missing", f"{kdir} does not exist")
        return
    workers = katharina_workers(cfg, procs)
    old = state.get("workers", {})
    new: dict[str, dict] = {}
    remote = sorted(name for name, p in workers.items() if is_atlas_wrapper(p))
    probe = probe_atlas(cfg, remote) if remote else None
    if probe and probe.error:
        res.info.append(f"atlas probe failed: {probe.error}")
    for name, p in sorted(workers.items()):
        prev = old.get(name)
        where, note = "", ""
        if name in remote:
            # The local wrapper only waits on ssh; the worker's progress is on atlas.
            assert probe is not None
            if probe.error:
                # Unreadable is no evidence either way: keep the last snapshot.
                if prev and prev.get("pid") == p.pid and prev.get("host") == "atlas":
                    entry = dict(prev)
                else:
                    entry = {"pid": p.pid, "host": "atlas", "rpid": None, "cpu": 0.0,
                             "cpu_acc": 0.0, "log": -1, "out": -1, "progress_at": now}
                new[name] = entry
                note = f"; atlas unreadable: {probe.error}"
                quiet = now - entry["progress_at"]
                if quiet > cfg.f("STUCK_MIN") * 60:
                    res.add(f"stuck:{name}", "worker-stuck",
                            f"katharina worker {name} on atlas (local pid {p.pid}): no progress "
                            f"seen for {minutes(quiet)}{note}")
                continue
            rp = atlas_worker(probe, name)
            rpid = rp.pid if rp else None
            cpu = tree_cpu(probe.procs, rp.pid) if rp else (prev or {}).get("cpu", 0.0)
            log_size, out_size = probe.sizes.get(name, (-1, -1))
            ident = {"pid": p.pid, "host": "atlas", "rpid": rpid}
            where = f" on atlas (local pid {p.pid}, atlas pid {rpid or 'none'})"
            if not rp:
                note = "; no run.sh process on atlas"
        else:
            cpu = tree_cpu(procs, p.pid)
            log_size = size(kdir / "logs" / f"{name}.log")
            out_size = size(kdir / f"{name}.out")
            ident = {"pid": p.pid, "host": "", "rpid": None}
            where = f" (pid {p.pid})"
        same = (prev and prev.get("pid") == p.pid and prev.get("host", "") == ident["host"]
                and (not ident["rpid"] or prev.get("rpid") == ident["rpid"]))
        if not same:
            # New worker, or a new process on atlas: a start is progress.
            entry = dict(ident, cpu=cpu, cpu_acc=0.0, log=log_size, out=out_size,
                         progress_at=now)
        else:
            # Add up only increases against the last cycle: the tree total drops
            # when a child that ps could not fold into its parent exits.
            entry = dict(prev)
            entry.update(ident)
            entry["cpu_acc"] = prev.get("cpu_acc", 0.0) + max(0.0, cpu - prev.get("cpu", cpu))
            entry["cpu"] = cpu
            if (log_size != prev.get("log") or out_size != prev.get("out")
                    or entry["cpu_acc"] >= cfg.f("CPU_PROGRESS_SEC")):
                entry.update(cpu_acc=0.0, log=log_size, out=out_size, progress_at=now)
        new[name] = entry
        quiet = now - entry["progress_at"]
        if quiet > cfg.f("STUCK_MIN") * 60:
            res.add(f"stuck:{name}", "worker-stuck",
                    f"katharina worker {name}{where}: no log/output growth and under "
                    f"{cfg.f('CPU_PROGRESS_SEC'):.0f}s CPU for {minutes(quiet)}{note}")
    state["workers"] = new
    res.info.append(f"katharina workers running {len(workers)}"
                    + (f" ({len(remote)} on atlas)" if remote else ""))

    since = state.get("since", now)
    acks = cfg.coord_dir / "acks"
    unacked = 0
    for out in sorted(kdir.glob("*.out")):
        name = out.name[:-4]
        if name in workers:
            continue
        finished = max(filter(None, [mtime(out), mtime(kdir / "logs" / f"{name}.log")]), default=0)
        if finished < since:
            continue
        ack = mtime(acks / name)
        if ack is not None and ack >= finished:
            continue
        age = now - finished
        if age > cfg.f("ACK_MIN") * 60:
            unacked += 1
            res.add(f"unacked:{name}", "report-unacked",
                    f"katharina/{name}.out finished {minutes(age)} ago, no coordination/acks/{name}")
    if unacked:
        res.info.append(f"unacknowledged reports {unacked}")


def check_usage(cfg: Config, state: dict, res: CheckResult) -> None:
    providers = [p.strip() for p in cfg.s("USAGE_PROVIDERS").split(",") if p.strip()] or [""]
    stale, failed = [], []
    for provider in providers:
        cmd = [cfg.s("WORK_BIN"), "usage", "status"]
        if cfg.s("USAGE_MAX_AGE"):
            cmd += ["--max-age", cfg.s("USAGE_MAX_AGE")]
        if provider:
            cmd += ["--provider", provider]
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        except (OSError, subprocess.TimeoutExpired) as exc:
            failed.append(f"{' '.join(cmd[1:])}: {exc}")
            continue
        if r.returncode == 0:
            continue
        lines = [" ".join(ln.split()) for ln in (r.stdout + "\n" + r.stderr).splitlines()
                 if ln.strip() and not ln.lstrip().lower().startswith("fresh")]
        if r.returncode == 2:
            stale.append("; ".join(lines) or f"{provider or 'all'}: stale")
        else:
            failed.append(f"{' '.join(cmd[1:])} exit {r.returncode}: {'; '.join(lines)}")
    if stale:
        res.add("usage-stale", "usage-stale", "work usage status: " + "; ".join(stale)[:300])
    if failed:
        res.add("usage-check", "usage-check-failed", "; ".join(failed)[:300])
        if len(failed) == len(providers):  # nothing was read, so nothing recovered
            keep_open(state, res, {"usage-stale"})
    if not stale and not failed:
        res.info.append(f"usage fresh ({', '.join(p or 'all' for p in providers)})")


def check_heartbeat(cfg: Config, now: float, res: CheckResult) -> None:
    hb = cfg.coord_dir / "coordinator.heartbeat"
    m = mtime(hb)
    if m is None:
        res.add("heartbeat", "heartbeat-stale", "coordination/coordinator.heartbeat is missing")
    elif now - m > cfg.f("HEARTBEAT_MIN") * 60:
        res.add("heartbeat", "heartbeat-stale",
                f"coordinator.heartbeat last touched {minutes(now - m)} ago")
    else:
        res.info.append(f"heartbeat {minutes(now - m)} old")


def check_load(cfg: Config, now: float, state: dict, res: CheckResult) -> None:
    """``load-high`` when nearly every CPU was busy in each reading for LOAD_SUSTAIN_MIN. The load is
    heavy-slot's (``load1`` of ``res.slots``, busy CPUs), not the load average: that also counts waiting
    threads and stood at 110 with 13 of 16 CPUs busy (studio, 2026-12-29)."""
    busy = res.slots.get("load1")
    threshold = cfg.load_threshold
    if not isinstance(busy, (int, float)):
        res.info.append("busy CPUs unknown")
        since = state.get("load_high_since")
        if since is not None and "load" in state.get("findings", {}):
            # As for swap: a failed reading is no recovery and opens nothing.
            res.add("load", "load-high",
                    f"more than {threshold:.1f} CPUs busy since {minutes(now - since)} ago (current reading failed)")
        return
    res.info.append(f"busy CPUs {busy:.1f} (threshold {threshold:.1f})")
    if busy <= threshold:
        state.pop("load_high_since", None)
        return
    since = state.setdefault("load_high_since", now)
    if now - since >= cfg.f("LOAD_SUSTAIN_MIN") * 60:
        res.add("load", "load-high",
                f"{busy:.1f} CPUs busy, above {threshold:.1f} for {minutes(now - since)}")


def swap_used_bytes(text: str) -> float | None:
    """``used`` from ``sysctl -n vm.swapusage`` ("total = 1024.00M  used = 252.88M  free = ...")."""

    m = re.search(r"used\s*=\s*(\d+(?:\.\d+)?)([KMGT]?)", text)
    if not m:
        return None
    return float(m.group(1)) * 1024 ** "_KMGT".index(m.group(2) or "_")


def check_swap(cfg: Config, now: float, state: dict, res: CheckResult) -> None:
    text = cfg.s("SWAPUSAGE")
    if not text:
        try:
            text = subprocess.run(["sysctl", "-n", "vm.swapusage"], capture_output=True,
                                  text=True, timeout=10, check=False).stdout
        except (OSError, subprocess.TimeoutExpired):
            text = ""
    used = swap_used_bytes(text)
    threshold = cfg.f("SWAP_THRESHOLD_GB")
    if used is None:
        res.info.append("swap unknown")
        since = state.get("swap_high_since")
        if since is not None and "swap" in state.get("findings", {}):
            # A failed read is no recovery: an open finding stays open (no resolve/reopen pair).
            # Only a readable high sample opens one.
            res.add("swap", "swap-high",
                    f"swap above {threshold:.0f} GB since {minutes(now - since)} ago (current reading failed)")
        return
    gb = used / 1024 ** 3
    res.info.append(f"swap {gb:.1f} GB (threshold {threshold:.0f} GB)")
    if gb <= threshold:
        state.pop("swap_high_since", None)
        return
    since = state.setdefault("swap_high_since", now)
    if now - since >= cfg.f("SWAP_SUSTAIN_MIN") * 60:
        res.add("swap", "swap-high",
                f"swap in use {gb:.1f} GB above {threshold:.0f} GB for {minutes(now - since)}")


# ---------------------------------------------------------------- work-app mode


class WorkAppError(Exception):
    pass


def work_json(cfg: Config, *args: str) -> dict:
    """``work <args> --json`` (the work CLI holds URL and token); WorkAppError when it fails."""
    cmd = [cfg.s("WORK_BIN"), *args, "--json"]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=90)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise WorkAppError(f"{' '.join(args[:3])}: {exc}") from None
    if r.returncode != 0:
        detail = " ".join((r.stderr or r.stdout).split())[:200]
        raise WorkAppError(f"{' '.join(args[:3])} exit {r.returncode}: {detail}")
    try:
        return json.loads(r.stdout or "{}")
    except ValueError:
        raise WorkAppError(f"{' '.join(args[:3])}: no JSON") from None


def parse_iso(value: str | None) -> float | None:
    if not value:
        return None
    try:
        from datetime import datetime
        return datetime.fromisoformat(value).timestamp()
    except ValueError:
        return None


def iso_utc(ts: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(ts))


def active_flag(flags, name):
    return next((row.get("value") for row in flags
                 if row.get("name") == name and row.get("active") is not False), None)


# Findings whose only evidence is the work app (``coord-stale`` apart: COORD_STALE_MIN=0 turns it off).
WORKAPP_KINDS = {"report-unacked", "run-unknown", "worker-stuck", "heartbeat-stale", "primary-stale"}


def keep_open(state: dict, res: CheckResult, kinds: set[str]) -> None:
    """Report the open findings of these kinds again as last seen: a failed read is no recovery."""
    for key, entry in state.get("findings", {}).items():
        if entry.get("kind") in kinds:
            res.add(key, entry["kind"], entry.get("detail", key))


def check_workapp(cfg: Config, now: float, state: dict, res: CheckResult) -> bool:
    """Runs, coordinator heartbeat and the primary rule from the work app. Returns False when this
    instance is the secondary and the primary watchdog is fresh: then it reports only its own stopped
    heavy-slot waiters (``run_checks``)."""
    since = state.setdefault("workapp_since", now)
    try:
        flags = work_json(cfg, "flag", "list").get("flags", [])
        beat_rows = work_json(cfg, "heartbeats").get("heartbeats", [])
        beats = {b["agent"]: parse_iso(b.get("last_seen")) for b in beat_rows}
        # Imported runs ended before the switch; the 2-day margin only bounds the list size.
        recent = iso_utc(since - 2 * 86400)
        unacked = work_json(cfg, "run", "list", "--unacknowledged", "--since", recent).get("runs", [])
        active = work_json(cfg, "run", "list", "--active").get("runs", [])
    except WorkAppError as exc:
        res.add("workapp", "workapp-unreachable", f"work app not readable: {exc}")
        state["workapp_failed"] = now
        # An outage is no news about runs, heartbeats and coordinations: their open findings stay open
        # (no resolve, no re-send).
        keep_open(state, res, WORKAPP_KINDS | ({"coord-stale"} if cfg.f("COORD_STALE_MIN") > 0 else set()))
        return True
    if now - state.get("workapp_failed", 0) < cfg.f("ESCALATE_MIN") * 60:
        # A good read between failing ones does not end the outage yet, so an unsteady work app is
        # reported in the end; ``escalate`` acts on it only in a cycle whose read failed.
        keep_open(state, res, {"workapp-unreachable"})
    res.coord_seen = beats.get(cfg.s("COORDINATOR_AGENT"))
    primary = active_flag(flags, "watchdog_primary") or "studio"
    res.info.append(f"watchdog {cfg.host} ({'primary' if primary == cfg.host else 'secondary'})")
    if primary != cfg.host:
        seen = beats.get(f"watchdog-{primary}")
        if seen is not None and now - seen <= cfg.f("PRIMARY_STALE_MIN") * 60:
            res.info.append(f"primary watchdog-{primary} seen {minutes(now - seen)} ago: reporting only this"
                            " host's stopped heavy-slot waiters")
            return False
        res.add("primary", "primary-stale",
                f"primary watchdog-{primary} " + (f"last seen {minutes(now - seen)} ago" if seen else "never seen"))
    coord = res.coord_seen
    if coord is None:
        res.add("heartbeat", "heartbeat-stale", f"no work-app heartbeat {cfg.s('COORDINATOR_AGENT')}")
    elif now - coord > cfg.f("HEARTBEAT_MIN") * 60:
        res.add("heartbeat", "heartbeat-stale",
                f"coordinator heartbeat (work app) last seen {minutes(now - coord)} ago")
    else:
        res.info.append(f"heartbeat {minutes(now - coord)} old")
    check_coordinations(cfg, now, state, beat_rows, res)
    for run in unacked:
        att = run.get("last_attempt") or {}
        finished = parse_iso(att.get("finished_at"))
        if finished is None or finished < since or run.get("current_attempt"):
            continue
        age = now - finished
        if run.get("state") == "unknown":
            res.add(f"unknown:{run['name']}", "run-unknown",
                    f"run {run['name']} ended unknown {minutes(age)} ago (attempt {att.get('attempt_id')},"
                    f" host {att.get('host')}): the runner died; read `work run show {run['name']}`")
        elif age > cfg.f("ACK_MIN") * 60:
            res.add(f"unacked:{run['name']}", "report-unacked",
                    f"run {run['name']} {run.get('state')} {minutes(age)} ago, attempt {att.get('attempt_id')}"
                    " not acknowledged")
    for run in active:
        att = run.get("current_attempt") or {}
        beat = parse_iso(att.get("heartbeat_at")) or parse_iso(att.get("started_at"))
        moved = parse_iso(att.get("progress_at")) or parse_iso(att.get("running_at")) or beat
        where = f"run {run['name']} on {att.get('host')} (attempt {att.get('attempt_id')}, {att.get('state')})"
        if beat is not None and now - beat > cfg.f("HUNG_HEARTBEAT_MIN") * 60:
            res.add(f"stuck:{run['name']}", "worker-stuck", f"{where}: no heartbeat for {minutes(now - beat)}")
        elif moved is not None and now - moved > cfg.f("HUNG_PROGRESS_MIN") * 60:
            res.add(f"stuck:{run['name']}", "worker-stuck",
                    f"{where}: progress unchanged for {minutes(now - moved)} ({att.get('progress') or '-'})")
    res.info.append(f"runs active {len(active)}, unacknowledged since switch "
                    f"{sum(1 for k in res.findings if k.kind in ('report-unacked', 'run-unknown'))}")
    return True


def check_coordinations(cfg: Config, now: float, state: dict, beat_rows: list[dict], res: CheckResult) -> None:
    """Every topic coordination's sign of life (primary only, from ``check_workapp``). A registered coordination
    with a lead is stale when the heartbeat admitted with its current version is older than COORD_STALE_MIN, or
    when there is none and the coordination changed (registration, handover) longer ago than that. An unregistered
    ``coord-<topic>`` heartbeat is stale between COORD_STALE_MIN and COORD_FORGET_DAYS. The Stamm's topic is left
    to the ``heartbeat`` finding. A register that cannot be read keeps the last readable cycle's open
    ``coord:<topic>`` findings of registered topics and their membership (``coord_known``, archived ones included), and
    judges only the other heartbeat rows; an archive list that cannot be read keeps the last known members too."""
    limit = cfg.f("COORD_STALE_MIN") * 60
    if limit <= 0:
        return
    stamm = cfg.s("STAMM_TOPIC")
    remembered = {s for s in state.get("coord_known", []) if isinstance(s, str)}
    try:
        coords = work_json(cfg, "coord", "list").get("coordinations", [])
    except WorkAppError as exc:
        coords = None
        res.info.append(f"coordinations not readable ({exc}): last known register kept, other coord-* heartbeats judged")
    stale = 0
    if coords is None:
        known = remembered
        for key, entry in state.get("findings", {}).items():
            if entry.get("kind") == "coord-stale" and key[len("coord:"):] in known:
                res.add(key, "coord-stale", entry.get("detail", f"Koordination {key[len('coord:'):]} ohne Lebenszeichen"))
                stale += 1
    else:
        known = {c.get("slug") for c in coords if isinstance(c.get("slug"), str)}
        try:
            known |= {c.get("slug") for c in work_json(cfg, "coord", "list", "--archived").get("coordinations", [])
                      if isinstance(c.get("slug"), str)}
        except WorkAppError:
            known |= remembered  # archived members of the last readable cycle stay archived
        state["coord_known"] = sorted(known)
    for c in coords or []:
        slug, lead = c.get("slug") or "", c.get("lead") or {}
        if not slug or slug == stamm or not lead.get("client") or c.get("archived_at"):
            continue
        where = " ".join(str(v) for v in (lead.get("client"), lead.get("host"), lead.get("user")) if v)
        head = f"Koordination {slug} ({where}, Version {c.get('version')})"
        seen = parse_iso((c.get("sign_of_life") or {}).get("last_seen"))
        if seen is None:
            changed = parse_iso(c.get("updated_at"))
            if changed is not None and now - changed <= limit:
                continue  # registered or handed over just now: the lead has not checked in yet
            detail = f"{head}: kein Lebenszeichen mit der aktuellen Version"
        elif now - seen > limit:
            detail = f"{head}: letztes Lebenszeichen vor {minutes(now - seen)}"
        else:
            continue
        res.add(f"coord:{slug}", "coord-stale", detail)
        res.leads[f"coord:{slug}"] = lead
        stale += 1
    for row in beat_rows:
        agent = str(row.get("agent") or "")
        topic = agent[len("coord-"):]
        seen = parse_iso(row.get("last_seen"))
        if not agent.startswith("coord-") or not topic or topic == stamm or topic in known or seen is None:
            continue
        if limit < now - seen <= cfg.f("COORD_FORGET_DAYS") * 86400:
            place = " ".join(str(row.get("note") or "").split())[:80] or "ohne Ort"
            res.add(f"coord:{topic}", "coord-stale",
                    f"Koordination {topic} (nicht registriert, {place}): letztes Lebenszeichen vor {minutes(now - seen)}")
            res.leads[f"coord:{topic}"] = {}
            stale += 1
    res.info.append(f"coordinations registered {len(coords) if coords is not None else '?'}, stale {stale}")


def boot_time(cfg: Config) -> float | None:
    """This host's boot time (epoch seconds), or None when it cannot be read."""
    if cfg.raw["BOOT_TIME"]:
        return cfg.f("BOOT_TIME")
    try:
        out = subprocess.run(["sysctl", "-n", "kern.boottime"], capture_output=True, text=True, timeout=10).stdout
        return float(re.search(r"sec = (\d+)", out).group(1))
    except (OSError, subprocess.SubprocessError, AttributeError, ValueError):
        return None


def check_reboot(cfg: Config, state: dict, res: CheckResult) -> None:
    """Workapp mode, on COORDINATOR_HOST: the host booted after the coordinator's last heartbeat.
    The coordinator's 30-minute check died with the session; only coordinator-start brings it back.
    Resolves only with the coordinator's first heartbeat after the boot: a cycle that cannot read
    the heartbeat or the boot time keeps an open finding open."""
    if cfg.host != cfg.s("COORDINATOR_HOST").lower():
        return
    boot = boot_time(cfg)
    if res.coord_seen is None or boot is None:
        known = state.get("findings", {}).get("rebooted")
        if known:
            res.add("rebooted", "host-rebooted", known.get("detail", "host rebooted"))
        return
    if res.coord_seen < boot:
        stamp = time.strftime("%d.%m. %H:%M", time.localtime(boot))
        res.add("rebooted", "host-rebooted",
                f"{cfg.host} neu gestartet ({stamp}), Koordinator-Heartbeat zuletzt "
                f"{time.strftime('%H:%M', time.localtime(res.coord_seen))}: Koordinator-Sitzung mit "
                "dem Skill coordinator-start neu anstoßen")


def check_happy(cfg: Config, now: float, state: dict, res: CheckResult) -> None:
    """``happy-down``: this user's Happy daemon on this host has not answered (or not been ready) for
    HAPPY_DOWN_MIN. The Stamm restarts it (coordinator-start); this tool never does."""
    if cfg.f("HAPPY_DOWN_MIN") <= 0 or not after_reboot.happy_dir().is_dir():
        state.pop("happy_down_since", None)
        return
    status, _ = after_reboot.Host().happy_request("/v0/health", 10)
    if status not in (0, 503):
        state.pop("happy_down_since", None)
        return
    since = state.setdefault("happy_down_since", now)
    if now - since >= cfg.f("HAPPY_DOWN_MIN") * 60:
        res.add("happy", "happy-down", f"Happy-Dienst auf {cfg.host} antwortet nicht seit"
                f" {time.strftime('%d.%m. %H:%M', time.localtime(since))} ({minutes(now - since)})")


def heavy_slot_status(cfg: Config) -> dict:
    """``heavy-slot --status --json`` of this host; empty when it cannot be read."""
    try:
        r = subprocess.run([cfg.s("PYTHON_BIN"), cfg.s("HEAVY_SLOT_BIN"), "--status", "--json"],
                           capture_output=True, text=True, timeout=30)
        snap = json.loads(r.stdout) if r.returncode == 0 else {}
    except (OSError, subprocess.SubprocessError, ValueError):
        snap = {}
    return snap if isinstance(snap, dict) else {}


STOPPED_PID = re.compile(r"pid (\d+) ")


def check_stopped_waiters(cfg: Config, now: float, state: dict, res: CheckResult) -> None:
    """``waiter-stopped`` for each heavy-slot waiter that has been stopped (``stopped_waiters`` of the
    status, ps state T) for STOPPED_WAITER_MIN: its run makes no progress, and stopped in the middle
    of an attempt it keeps the lock it had just taken. Since when it is stopped is this watchdog's own
    observation (state ``stopped_waiters``: waiter line -> first cycle that saw it stopped). A status
    without the list (unreadable, ``ps`` gave no answer, or from before the field) changes nothing
    that is known and opens no finding; one that is open stays open, like after a failed swap read."""
    known = state.get("stopped_waiters")
    known = known if isinstance(known, dict) else {}
    lines = res.slots.get("stopped_waiters")
    fresh = isinstance(lines, list)
    if fresh:
        known = {line: known.get(line, now) for line in lines if isinstance(line, str)}
        state["stopped_waiters"] = known
    if known:
        res.info.append(f"heavy-slot waiters stopped {len(known)}" + ("" if fresh else " (last known)"))
    open_findings = state.get("findings") if isinstance(state.get("findings"), dict) else {}
    for line, since in known.items():
        if not isinstance(since, (int, float)):
            continue
        match = STOPPED_PID.match(line)
        key = f"stopped-waiter:{match.group(1) if match else line[:40]}"
        # A fresh reading opens a finding after the limit; a failed one only keeps an open one open.
        if (now - since < cfg.f("STOPPED_WAITER_MIN") * 60) if fresh else (key not in open_findings):
            continue
        res.add(key, "waiter-stopped",
                f"heavy-slot waiter on {cfg.host} stopped (ps state T) for {minutes(now - since)}"
                f"{'' if fresh else ' (current reading failed)'}: {line}; its run cannot go on, and"
                " stopped in the middle of an attempt it keeps the lock it had just taken: `kill -CONT` or"
                " end it on that host")


AUTH_KINDS = {"warn": "auth-expiring", "crit": "auth-broken"}
AUTH_NAME = re.compile(r"[a-z0-9][a-z0-9@._-]{0,63}")  # a login or a topic slug (up to 64)
# Findings only the owner can resolve: no diagnosis run, the notification goes out at once.
OWNER_STEP_KINDS = {"auth-expiring", "auth-broken", "auth-check-failed", "host-rebooted", "coord-stale",
                    "happy-down"}
# Title and reason of an owner step's notification (default: a login to check).
OWNER_STEP_NOTES = {
    "host-rebooted": ("Koordinations-Watchdog: Rechner neu gestartet",
                      "Eigentümerschritt: Koordinator neu anstoßen (Skill coordinator-start), kein Diagnoselauf"),
    "coord-stale": ("Koordinations-Watchdog: Koordination ohne Lebenszeichen",
                    "Eigentümerschritt: die führende Sitzung öffnen und `coordinator-start <thema>` sagen, oder sie im"
                    " anderen Client starten und die Übernahme auf der Koordinationsseite bestätigen; kein Diagnoselauf"),
    "happy-down": ("Koordinations-Watchdog: Happy-Dienst steht",
                   "der Watchdog startet ihn nicht selbst (Skill coordinator-start), kein Diagnoselauf"),
}


def check_agent_auth(cfg: Config, now: float, state: dict, res: CheckResult) -> None:
    """This host's agent logins (``agent-auth check --json``), read every AUTH_CHECK_MIN minutes, and in
    every cycle while a login is broken; between reads the last reading stands. The tool prints names, states and dates, never a token."""
    if cfg.f("AUTH_CHECK_MIN") <= 0:
        return
    cached = state.get("agent_auth") if isinstance(state.get("agent_auth"), dict) else {}
    broken = any(r.get("status") == "crit" for r in cached.get("rows") or [])
    if broken or now - cached.get("checked", 0) >= cfg.f("AUTH_CHECK_MIN") * 60:
        # A failed reading keeps the last good rows: its open findings stay open, and the next good
        # reading does not report them to the owner a second time.
        cached = {"checked": now, "rows": cached.get("rows") or []}
        try:
            r = subprocess.run([cfg.s("PYTHON_BIN"), cfg.s("AGENT_AUTH_BIN"), "check", "--json"],
                               capture_output=True, text=True, timeout=300, stdin=subprocess.DEVNULL,
                               check=False)
            rows = json.loads(r.stdout)["rows"]
            if r.returncode not in (0, 1, 2) or not isinstance(rows, list):
                raise ValueError(f"exit {r.returncode}")
            cached["rows"] = [{k: str(x.get(k, ""))[:300] for k in ("name", "status", "detail")}
                              for x in rows if isinstance(x, dict)]
        except (OSError, subprocess.TimeoutExpired, ValueError, KeyError, TypeError) as exc:
            cached["error"] = f"{type(exc).__name__}: {exc}"[:200]
        state["agent_auth"] = cached
    if cached.get("error"):
        res.add("agent-auth-check", "auth-check-failed",
                f"agent-auth check on {cfg.host} failed: {cached['error']}")
    rows = cached.get("rows") or []
    # One finding per login and level: each new problem, and a warning that turns critical, is new.
    for r in rows:
        kind = AUTH_KINDS.get(r.get("status"))
        name = r.get("name") if AUTH_NAME.fullmatch(str(r.get("name"))) else "unknown"
        if kind:
            res.add(f"agent-auth:{name}:{r['status']}", kind,
                    f"agent login {name} on {cfg.host}: {r.get('detail', '')}"[:600])
    res.info.append("agent logins " + ", ".join(f"{r.get('name')}={r.get('status')}" for r in rows))


def capacity_note(cfg: Config, snap: dict | None = None) -> str:
    """``load1=… cores=… slots=… held=… held_above=… waiting=… waiting_exclusive=… stopped=… max_load=…`` of
    this host for the work app's host placement (load1: heavy-slot's busy CPUs), from ``snap``
    (``heavy_slot_status``; read here when None). Without a readable value ``load1`` is left out: the work app then
    takes the capacity as unknown. The load average is no stand-in, it can be many times the busy CPUs."""
    if snap is None:
        snap = heavy_slot_status(cfg)
    load = snap.get("load1")
    cores = snap.get("cores") if isinstance(snap.get("cores"), int) else (os.cpu_count() or 1)
    parts = [f"load1={load:.2f}"] if isinstance(load, (int, float)) else []
    parts.append(f"cores={cores}")
    # ``held`` is every real holder; ``held_above`` (heavy-slot since 2026-12-09, missing in an older status)
    # is the part of it above a lowered count, so held > slots reads as a lowered count, not a fault.
    # ``waiting`` leaves stopped waiters out, ``stopped`` counts them (heavy-slot since 2026-12-10).
    # ``waiting_exclusive``: the part of ``waiting`` that asks for the exclusive place (since 2026-12-28).
    parts += [f"{key}={snap[key]}" for key in ("slots", "held", "held_above", "waiting", "waiting_exclusive", "stopped")
              if isinstance(snap.get(key), int) and not isinstance(snap.get(key), bool)]
    if isinstance(snap.get("max_load"), (int, float)):
        parts.append(f"max_load={snap['max_load']:g}")
    return " ".join(parts)


def report_alive(cfg: Config, res: CheckResult, now: float, extra: str = "") -> None:
    """Workapp mode: this watchdog's own heartbeat with the host's capacity (best effort; a failure is
    logged)."""
    note = " ".join(filter(None, (f"findings {len(res.findings)}", extra, capacity_note(cfg, res.slots))))
    rc, out = run_quiet([cfg.s("WORK_BIN"), "heartbeat", f"watchdog-{cfg.host}", "--note", note], 60)
    if rc != 0:
        log_line(cfg, "watchdog.log", f"own heartbeat failed rc={rc} {out}", now)


def run_checks(cfg: Config, state: dict, now: float) -> CheckResult:
    res = CheckResult()
    res.slots = heavy_slot_status(cfg)
    if cfg.workapp:
        report = check_workapp(cfg, now, state, res)
        check_usage(cfg, state, res)
        check_load(cfg, now, state, res)
        check_swap(cfg, now, state, res)
        if not report:
            res.findings = []
        # After the primary rule: a stopped waiter is local to this host, and only this host's
        # watchdog can see it, so the secondary reports it too.
        check_stopped_waiters(cfg, now, state, res)
        # Host-local too: only this host's watchdog can read its logins.
        check_agent_auth(cfg, now, state, res)
        check_happy(cfg, now, state, res)
        # And its boot time.
        check_reboot(cfg, state, res)
        return res
    procs = read_procs(cfg)
    check_codex(cfg, procs, now, res)
    check_katharina(cfg, procs, now, state, res)
    check_usage(cfg, state, res)
    check_heartbeat(cfg, now, res)
    check_load(cfg, now, state, res)
    check_swap(cfg, now, state, res)
    check_agent_auth(cfg, now, state, res)
    return res


# ---------------------------------------------------------------- escalation


def log_line(cfg: Config, name: str, text: str, now: float) -> bool:
    """Append one line. False when that failed (a full disk): a log never stops a cycle."""
    path = cfg.state_dir / name
    try:
        if path.stat().st_size > 1_000_000:
            path.replace(path.with_suffix(path.suffix + ".1"))
    except OSError:
        pass
    stamp = time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(now))
    try:
        with open(path, "a", encoding="utf-8", errors="replace") as fh:
            fh.write(f"{stamp} {text}\n")
    except OSError:
        return False
    return True


def run_quiet(cmd: list[str], timeout: float, stdin: str = "") -> tuple[int, str]:
    try:
        r = subprocess.run(cmd, input=stdin, capture_output=True, text=True, timeout=timeout)
        return r.returncode, " ".join((r.stdout + " " + r.stderr).split())[:200]
    except (OSError, subprocess.TimeoutExpired) as exc:
        return -1, str(exc)[:200]


def send_message(cfg: Config, findings: list[Finding], now: float) -> bool:
    """Stage (a). Only with MESSAGE_CMD; the message is its last argument."""
    if not cfg.s("MESSAGE_CMD"):
        return False
    text = "Watchdog: " + "; ".join(f"{f.kind}: {f.detail}" for f in findings)
    rc, out = run_quiet(shlex.split(cfg.s("MESSAGE_CMD")) + [text[:900]], 60)
    log_line(cfg, "watchdog.log", f"message rc={rc} {out}", now)
    return rc == 0


def notify(cfg: Config, state: dict, title: str, body: str, now: float, save) -> None:
    """Stage (c): file always, and the work-app note. The note is in the outbox of the check's state, and that is
    saved with the caller's marks, before it is sent: one that cannot be remembered is not sent. It leaves the outbox
    when both took it; else ``check_locked`` sends it on (``deliver``)."""
    stamp = time.strftime("%d.%m. %H:%M", time.localtime(now))
    note = {"title": f"{title} (verspätet, vom {stamp})", "body": body, "logged": False, "noted": False,
            "retry_at": now + 3600}  # only counts when the result of this try cannot be saved
    box = state.setdefault("outbox", [])
    box.append(note)
    save()
    note["logged"] = log_line(cfg, "notifications.log", f"{title} | {body}", now)
    note["noted"] = work_note(cfg, title, body, now)
    del note["retry_at"]
    if note["logged"] and note["noted"]:
        box.remove(note)
        if not box:
            del state["outbox"]


NOTE_LIMIT = 1500  # characters of one work-app note
NOTE_TAIL = 800    # kept from the end of a longer one: a notification ends with diagnosis and path


def work_note(cfg: Config, title: str, body: str, now: float) -> bool:
    """The note on NOTIFY_WORK_ITEM (none configured: nothing to do). False when it failed."""
    if cfg.s("NOTIFY_WORK_ITEM"):
        text = f"{title}: {body}"
        if len(text) > NOTE_LIMIT:
            text = f"{text[:NOTE_LIMIT - NOTE_TAIL - 3]} … {text[-NOTE_TAIL:]}"
        rc, out = run_quiet([cfg.s("WORK_BIN"), "note", cfg.s("NOTIFY_WORK_ITEM"), text], 60)
        if rc != 0:
            log_line(cfg, "watchdog.log", f"work note failed rc={rc} {out}", now)
            return False
    return True


NUDGE_MAX_GAP_MIN = 240


def nudge_coordination(cfg: Config, key: str, entry: dict, lead: dict | None, now: float) -> str | None:
    """Send ``coordinator-start <topic>`` to a stale coordination's idle Happy session when an attempt is due.
    Returns why the owner has to hear of it (fixed words, they go to Telegram), None while nudging may still help
    or the register could not be read."""
    if lead is None:
        return None
    if not lead:
        return "nicht registriert, kein Anstoß möglich"
    if lead.get("client") != "happy":
        return "kein automatischer Anstoß in diesem Client möglich"
    topic, session, every = key[len("coord:"):], str(lead.get("session") or ""), cfg.f("COORD_NUDGE_MIN") * 60
    if (after_reboot.short_hostname(str(lead.get("host") or "")) != cfg.host
            or lead.get("user") != getpass.getuser()):
        return "Sitzung auf einem anderen Rechner oder unter einem anderen Benutzer, kein Anstoß von hier"
    if every <= 0 or not after_reboot.wakeable(topic, session):
        return "kein automatischer Anstoß möglich"
    sent = entry.get("nudges", 0)
    gap = min(every * 2 ** min(max(sent - 2, 0), 10), max(every, NUDGE_MAX_GAP_MIN * 60))
    if not sent or now - entry["nudged_at"] >= gap:
        host = after_reboot.Host()
        # A new message ID per attempt; one whose answer was lost is repeated under its own.
        status, why = after_reboot.wake_happy(host, topic, session, f"watchdog:{entry['first_seen']}:{sent + 1}",
                                              host.now() + 20)
        # Every message posted; a state that let none be sent only once.
        posted = status == "ok" or why.startswith((after_reboot.UNCONFIRMED, after_reboot.REJECTED))
        if posted or why != entry.get("nudge"):
            log_line(cfg, "watchdog.log", f"nudge {key} attempt {sent + 1}: {status} ({why})", now)
        entry["nudge"] = why
        if status == "ok":
            entry["nudges"], entry["nudged_at"] = sent + 1, now
            entry.setdefault("nudged_first", now)
        elif status != "wait" and why != after_reboot.BUSY:
            return why  # an open question, a draft, an archived or unknown session: no nudge helps
    if now - entry.get("nudged_first", entry["first_seen"]) < 2 * every:
        return None
    return f"{sent} Anstöße ohne neues Lebenszeichen" if sent else entry["nudge"]


def send_telegram(cfg: Config, known: dict, silent: dict[str, str], now: float, save) -> None:
    """One Telegram message per silent coordination (``silent``: key -> reason) and broken login, those of one
    cycle together; a failed send is tried again after an hour while the finding is open. The text holds
    names and fixed words only."""
    if not cfg.s("TELEGRAM_CMD"):
        return
    lines = {}
    for key, entry in known.items():
        if entry.get("telegram") or now < entry.get("telegram_retry", 0):
            continue
        name = key.split(":")[1] if ":" in key else ""
        name = name if AUTH_NAME.fullmatch(name) else "unbekannt"
        if key in silent:
            lines[key] = f"Koordination still: {name} ({silent[key]}). Dort laufen keine Prüfungen."
        elif (entry.get("kind") == "heartbeat-stale"
              and now - entry["first_seen"] >= (cfg.f("COORD_STALE_MIN") - cfg.f("HEARTBEAT_MIN")) * 60):
            # The Stamm: `heartbeat` opens early, the owner hears of it after as long as for a topic.
            lines[key] = f"Koordination still: {cfg.s('STAMM_TOPIC')}. Dort laufen keine Prüfungen."
        elif entry.get("kind") == "auth-broken":
            lines[key] = f"Anmeldung kaputt: {name} auf {cfg.host}. Arbeit über diese Anmeldung steht still."
    if not lines:
        return
    for key in lines:  # saved before the send: without room for the result it is an hour to the next one, not a cycle
        known[key]["telegram_retry"] = now + 3600
    save()
    try:
        rc, out = run_quiet(shlex.split(cfg.s("TELEGRAM_CMD")), 90, stdin="\n".join(lines.values()))
    except ValueError as exc:  # an unbalanced quote
        rc, out = -1, f"TELEGRAM_CMD: {exc}"
    log_line(cfg, "watchdog.log", f"telegram rc={rc} {list(lines)} {out}", now)
    if rc == 0:
        for key in lines:
            known[key]["telegram"] = True
            del known[key]["telegram_retry"]


def render_brief(cfg: Config, findings: list[Finding], run_dir: Path) -> str:
    template = (BRIEF_TEMPLATE_WORKAPP if cfg.workapp else BRIEF_TEMPLATE).read_text()
    listing = "\n".join(f"- `{f.key}` ({f.kind}): {f.detail}" for f in findings)
    values = {
        "COORD_DIR": str(cfg.coord_dir),
        "FINDINGS": listing,
        "RUN_DIR": str(run_dir),
        "ESCALATE_MIN": f"{cfg.f('ESCALATE_MIN'):g}",
        "DIAG_TIMEOUT_MIN": f"{cfg.f('DIAG_TIMEOUT_MIN'):g}",
        "RESTART_FEEDER": " ".join(shlex.quote(a) for a in (
            cfg.s("PYTHON_BIN"), str(TOOL_DIR / "bin" / "coord-watchdog"), "restart-feeder")),
        "FEEDER_ENV": cfg.s("FEEDER_ENV"),
    }
    for key, value in values.items():
        template = template.replace("{{" + key + "}}", value)
    return template


def diag_running(cfg: Config, state: dict, now: float) -> bool:
    diag = state.get("diag")
    if not diag or diag.get("done"):
        return False
    status = Path(diag["dir"]) / "status.json"
    if status.exists():
        return False
    # Lost supervisor: give up waiting well after its own timeout.
    return now - diag["started"] < (cfg.f("DIAG_TIMEOUT_MIN") + 10) * 60


def start_diag(cfg: Config, findings: list[Finding], now: float) -> dict | None:
    run_id = time.strftime("%Y%m%d-%H%M%S", time.localtime(now))
    run_dir = cfg.state_dir / f"diag-{run_id}"
    cmd = [cfg.s("PYTHON_BIN"), str(TOOL_DIR / "bin" / "coord-watchdog"),
           "diag-run", "--run-dir", str(run_dir)]
    env = dict(os.environ)
    env.update({f"CW_{k}": v for k, v in cfg.raw.items()})
    try:
        run_dir.mkdir(parents=True, exist_ok=True)
        (run_dir / "brief.md").write_text(render_brief(cfg, findings, run_dir))
        with open(run_dir / "supervisor.log", "w") as log:
            subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                             start_new_session=True, env=env)
    except OSError as exc:
        log_line(cfg, "watchdog.log", f"diag start failed: {exc}", now)
        return None
    return {"id": run_id, "dir": str(run_dir), "started": now,
            "keys": [f.key for f in findings], "done": False}


def diag_summary(diag: dict) -> str:
    run_dir = Path(diag["dir"])
    try:
        status = json.loads((run_dir / "status.json").read_text())
    except (OSError, ValueError):
        status = {"rc": None, "timed_out": None, "lost": True}
    try:
        text = " ".join((run_dir / "summary.md").read_text().split())
    except OSError:
        text = ""
    if status.get("lost"):
        head = "Diagnoselauf ohne Ergebnis (Supervisor verloren)"
    elif status.get("timed_out"):
        head = "Diagnoselauf nach Zeitlimit abgebrochen"
    elif status.get("rc") != 0:
        head = f"Diagnoselauf fehlgeschlagen (exit {status.get('rc')})"
    else:
        head = "Diagnose"
    return f"{head}: {text[:600]}" if text else head


def escalate(cfg: Config, state: dict, res: CheckResult, now: float, save) -> None:
    """The stages for every finding. ``save`` keeps ``state``, always before something is sent or started, and raises
    StateError when that fails: what the next cycle would not know of is left out."""
    known: dict = state.setdefault("findings", {})
    current = {f.key: f for f in res.findings}
    for key in list(known):
        if key not in current:
            log_line(cfg, "watchdog.log", f"resolved {key}", now)
            del known[key]
    fresh = []
    for f in res.findings:
        entry = known.get(f.key)
        if entry is None:
            entry = known[f.key] = {"kind": f.kind, "first_seen": now, "message": False,
                                    "diag": "owner-step" if f.kind in OWNER_STEP_KINDS else None,
                                    "notified": False}
            log_line(cfg, "watchdog.log", f"new {f.key}: {f.detail}", now)
            fresh.append(f)
        entry["detail"] = f.detail
        entry["last_seen"] = now
    if fresh:
        save()
    if fresh and send_message(cfg, fresh, now):
        for f in fresh:
            known[f.key]["message"] = True

    # (c) notify once per finding: after its diagnosis run (finished before
    # a new run may replace state["diag"]), or right away when no run was
    # possible.
    diag = state.get("diag")
    if diag and not diag.get("done") and not diag_running(cfg, state, now):
        diag["done"] = True
        summary = diag_summary(diag)
        log_line(cfg, "watchdog.log", f"diag {diag['id']} finished: {summary[:200]}", now)
        open_keys = [k for k in diag["keys"] if k in known]
        for k in open_keys:
            known[k]["notified"] = True
        if open_keys:
            notify(cfg, state, f"Koordinations-Watchdog: {len(open_keys)} Befund(e) offen",
                   "; ".join(f"{k}: {known[k]['detail']}" for k in open_keys)
                   + f" | {summary} | {diag['dir']}", now, save)
        else:
            notify(cfg, state, "Koordinations-Watchdog: Befunde behoben",
                   f"{', '.join(diag['keys'])} | {summary} | {diag['dir']}", now, save)
    # (b) one diagnosis run per finding, one at a time, rate-limited.
    due = [current[k] for k, e in known.items()
           if e["diag"] is None and not e["notified"]
           and (e["kind"] != "workapp-unreachable" or state.get("workapp_failed") == now)
           and now - e["first_seen"] >= cfg.f("ESCALATE_MIN") * 60]
    if due and not diag_running(cfg, state, now):
        last = state.get("last_diag_start", 0)
        if not cfg.b("DIAG_ENABLED"):
            for f in due:
                known[f.key]["diag"] = "disabled"
        elif now - last < cfg.f("DIAG_MIN_INTERVAL_MIN") * 60:
            for f in due:
                known[f.key]["diag"] = "rate-limited"
        else:
            state["last_diag_start"] = now
            save()
            started = start_diag(cfg, due, now)
            if started:
                state["diag"] = started
                log_line(cfg, "watchdog.log", f"diag {started['id']} started for {started['keys']}", now)
                for f in due:
                    known[f.key]["diag"] = started["id"]
            else:
                state["last_diag_start"] = last
                for f in due:
                    known[f.key]["diag"] = "failed"

    reasons = {"disabled": "Diagnose deaktiviert",
               "failed": "Diagnoselauf konnte nicht starten",
               "owner-step": "Eigentümerschritt nötig, kein Diagnoselauf (tools/agent-auth/README.md)",
               "rate-limited": "kein neuer Diagnoselauf (letzter vor weniger als "
                               f"{cfg.f('DIAG_MIN_INTERVAL_MIN'):.0f} min)"}
    # A silent coordination reaches the owner only once nudging its session cannot help or did not.
    silent = {k: nudge_coordination(cfg, k, e, res.leads.get(k), now)
              for k, e in known.items() if e.get("kind") == "coord-stale"}
    direct = [k for k, e in known.items() if e["diag"] in reasons and not e["notified"]
              and (k not in silent or silent[k])]
    # Owner steps one note each: several logins failing together never overflow one work-app note.
    for k in [k for k in direct if known[k]["diag"] == "owner-step"]:
        title, why = OWNER_STEP_NOTES.get(known[k]["kind"], ("Koordinations-Watchdog: Anmeldung prüfen",
                                                             reasons["owner-step"]))
        cause = f" | {silent[k]}" if k in silent else ""
        known[k]["notified"] = True
        notify(cfg, state, title, f"{k}: {known[k]['detail']}{cause} | {why}", now, save)
    direct = [k for k in direct if not known[k]["notified"]]
    if direct:
        why = "; ".join(sorted({reasons[known[k]["diag"]] for k in direct}))
        for k in direct:
            known[k]["notified"] = True
        notify(cfg, state, f"Koordinations-Watchdog: {len(direct)} Befund(e) offen",
               "; ".join(f"{k}: {known[k]['detail']}" for k in direct) + f" | {why}", now, save)
    # Not for an unregistered topic: its session may have ended for good.
    send_telegram(cfg, known, {k: why for k, why in silent.items() if why and res.leads.get(k)}, now, save)


# ---------------------------------------------------------------- daily duties

PROBLEMS_HEADING = "## Runner: harness problems"  # agent-run problems.HEADING
PROBLEM_ROW = re.compile(r"^\d+\. (.+)$")
NOTE_CHARS = 1400  # one work-app note (``work_note`` shortens above NOTE_LIMIT)


def due(cfg: Config, state: dict, name: str, interval_key: str, now: float) -> bool:
    if cfg.f(interval_key) <= 0:
        return False
    st = state.get(name) or {}
    return now >= st.get("retry_at", 0) and now - st.get("last_run", 0) >= cfg.f(interval_key) * 60


def notify_lines(cfg: Config, state: dict, title: str, head: str, lines: list[str], now: float) -> None:
    """Queue one notification per chunk of whole lines that fits one work-app note in the outbox of
    the daily state; ``deliver`` sends it to both destinations."""
    chunks: list[list[str]] = [[]]
    for line in lines:
        if chunks[-1] and len(head) + sum(len(x) + 1 for x in chunks[-1]) + len(line) > NOTE_CHARS:
            chunks.append([])
        chunks[-1].append(line[:NOTE_CHARS - len(head) - 1])
    for n, chunk in enumerate(chunks, 1):
        part = f" ({n}/{len(chunks)})" if len(chunks) > 1 else ""
        state.setdefault("outbox", []).append(
            {"title": title + part, "body": head + "\n" + "\n".join(chunk), "logged": False, "noted": False})


def deliver(cfg: Config, state: dict, now: float, save) -> None:
    """Send the outbox of ``state`` (the daily state, or the check's own with refused stage (c) notes).
    Every queued note goes to two destinations, each tried on its own and marked done when it
    worked: ``notifications.log`` and the work-app note (done at once without NOTIFY_WORK_ITEM). A
    note leaves the outbox when both are done; the state is saved before and after every note, and a note that
    is left waits an hour (its own ``retry_at``; a new note is tried at once). Neither destination
    holds back the other or another note.
    At least once: a destination whose success cannot be saved (a crash, a failed save, a
    `work note` that timed out after the work app took it) gets the note again after that hour."""
    box, left = list(state.get("outbox") or []), []
    for k, note in enumerate(box):
        if now < note.get("retry_at", 0):
            left.append(note)
            continue
        note["retry_at"] = now + 3600
        state["outbox"] = left + box[k:]
        save()
        if not note.get("logged"):
            note["logged"] = log_line(cfg, "notifications.log", f"{note['title']} | {note['body']}", now)
        if not note.get("noted"):
            try:
                note["noted"] = bool(work_note(cfg, note["title"], note["body"], now))
            except Exception:  # noqa: BLE001, S110 - not delivered; tried again
                pass
        if not (note.get("logged") and note.get("noted")):
            left.append(note)
        state["outbox"] = left + box[k + 1:]
        save()
    if not left:
        state.pop("outbox", None)


def report_problems(report: str) -> list[str]:
    """The recorded lines of every ``## Runner: harness problems`` section of one report (dropped
    lines left out)."""
    out, inside = [], False
    for line in report.split("\n"):
        if line.startswith("## "):
            inside = line.rstrip() == PROBLEMS_HEADING
            continue
        m = PROBLEM_ROW.match(line) if inside else None
        if m and not m.group(1).startswith("(line dropped:"):
            out.append(" ".join(m.group(1).split()))
    return out


def secret_kinds(text: str) -> list[str] | None:
    """Secret-check kinds in ``text`` (agent-run's secretscan, the runner's own check); None when the
    check cannot be loaded: then no text is passed on."""
    try:
        path = str(Path(__file__).resolve().parents[1] / "agent-run")
        if path not in sys.path:
            sys.path.insert(0, path)
        from agent_run import secretscan
    except Exception:  # noqa: BLE001 - any import failure means: pass no text on
        return None
    kinds = sorted({f.kind for f in secretscan.scan_text(text)})
    return kinds + (["redacted"] if "[REDACTED:" in text else [])


def rows(data: dict, key: str, what: str) -> list[dict]:
    """``data[key]`` as a list of objects; WorkAppError for any other shape."""
    value = data.get(key) if isinstance(data, dict) else None
    if not isinstance(value, list) or not all(isinstance(r, dict) for r in value):
        raise WorkAppError(f"{what}: `{key}` is no list of objects")
    return value


def finished(att) -> float | None:
    """``finished_at`` of an attempt: None while it runs; WorkAppError for a malformed one."""
    if not isinstance(att, dict):
        raise WorkAppError("attempt: no object")
    value = att.get("finished_at")
    ts = None if value is None else parse_iso(value) if isinstance(value, str) else None
    if value is not None and ts is None:
        raise WorkAppError(f"attempt: unreadable finished_at {value!r}")
    return ts


def collect_problems(cfg: Config, state: dict, now: float) -> tuple[list[str], int, int, int]:
    """New harness-problem lines since the cursor: (summary lines, problems counted, reports with
    problems, lines withheld by the secret check). The cursor is the set of attempts already read
    (pruned below the floor). Runs come from the whole ``work run list`` (its ``--since`` filters by
    creation time and would miss a new attempt of an older run; a few seconds once a day), reports
    from ``work run show`` for runs whose newest attempt is active or finished unseen since the floor.
    Any unreadable or malformed answer raises; ``daily`` then keeps the previous state (cursor)."""
    st = state.setdefault("harness_problems", {})
    lookback = cfg.f("PROBLEMS_LOOKBACK_DAYS") * 86400
    first = st.setdefault("first", now - cfg.f("PROBLEMS_INTERVAL_MIN") * 60)
    # From the last successful run, not from now: a retry never narrows the window.
    floor = max(first, st.get("last_run", first) - lookback)
    seen: dict = dict(st.get("seen") or {})
    listing = work_json(cfg, "run", "list")
    if listing.get("truncated"):
        raise WorkAppError("run list truncated")
    groups: dict[str, list] = {}
    reports, withheld = 0, 0
    for run in rows(listing, "runs", "run list"):
        if not isinstance(run.get("name"), str):
            raise WorkAppError("run list: a run without a name")
        last = run.get("last_attempt")
        if last is None:
            continue
        # The list shows only the latest start. An active retry can hide an unread report.
        fin = finished(last)
        if fin is not None and (fin < floor or last.get("attempt_id") in seen):
            continue
        detail = work_json(cfg, "run", "show", run["name"])
        for att in rows(detail, "attempts", "run show"):
            aid, fin = att.get("attempt_id"), finished(att)
            if not isinstance(aid, str) or not aid or not (att.get("report") is None
                                                           or isinstance(att.get("report"), str)):
                raise WorkAppError(f"run show {run['name']}: an attempt without id or with a non-text report")
            if fin is None or fin < floor or aid in seen:
                continue
            seen[aid] = fin
            texts = report_problems(att.get("report") or "")
            reports += bool(texts)
            for text in texts:
                kinds = secret_kinds(text)
                if kinds is None or kinds:
                    withheld += 1
                    continue
                g = groups.setdefault(text.casefold(), [0, text, []])
                g[0] += 1
                if run["name"] not in g[2]:
                    g[2].append(run["name"])
    st["seen"] = {a: f for a, f in seen.items() if f >= floor}
    lines = []
    for count, text, runs in sorted(groups.values(), key=lambda g: (-g[0], g[1])):
        more = f" +{len(runs) - 3}" if len(runs) > 3 else ""
        lines.append(f"{count}x {text} (runs: {', '.join(runs[:3])}{more})")
    return lines, sum(g[0] for g in groups.values()), reports, withheld


def daily_problems(cfg: Config, state: dict, now: float) -> None:
    lines, total, reports, withheld = collect_problems(cfg, state, now)
    state["harness_problems"]["last_run"] = now
    log_line(cfg, "watchdog.log", f"harness problems: {len(lines)} new text(s) in {reports} report(s),"
             f" {withheld} withheld", now)
    if not lines and not withheld:
        return
    head = (f"{total} Meldung(en) in {reports} Bericht(en)"
            + (f"; {withheld} wegen Secret-Verdacht nicht weitergegeben" if withheld else ""))
    notify_lines(cfg, state, "Harness-Meldungen (Tag)", head, lines or ["(nur zurückgehaltene Meldungen)"], now)


def lock_audit_paths(cfg: Config) -> list[str]:
    return cfg.s("LOCK_AUDIT_PATHS").split() + cfg.s("LOCK_AUDIT_MORE_PATHS").split()


def lock_audit_cmd(cfg: Config) -> list[str]:
    import glob
    paths = []
    for raw in lock_audit_paths(cfg):
        paths += sorted(glob.glob(os.path.expanduser(raw))) if any(c in raw for c in "*?[") else (
            [os.path.expanduser(raw)] if os.path.exists(os.path.expanduser(raw)) else [])
    cmd = [cfg.s("PYTHON_BIN"), cfg.s("LOCK_AUDIT_BIN"), "--json"]
    go_public = cfg.s("LOCK_AUDIT_GO_PUBLIC").strip().lower()
    if go_public in ("1", "true", "yes", "on") or (
            go_public == "auto" and cfg.s("LOCK_AUDIT_PATHS") == DEFAULTS["LOCK_AUDIT_PATHS"][0]):
        cmd.append("--go-public")
    for pat in cfg.s("LOCK_AUDIT_EXCLUDE").split():
        cmd += ["--exclude", pat]
    allow = cfg.s("LOCK_AUDIT_ALLOWLIST")
    if allow and os.path.exists(os.path.expanduser(allow)):
        cmd += ["--allowlist", os.path.expanduser(allow)]
    return cmd + ["--"] + paths if paths else []  # a path is never read as an option


def daily_lock_audit(cfg: Config, state: dict, now: float) -> None:
    """``lock-audit --json`` over LOCK_AUDIT_PATHS and LOCK_AUDIT_MORE_PATHS: one line per package
    version with a new advisory (the ids, highest severity, the highest fix, the group). An error (exit
    2, a network failure) never counts as clean: it is reported once (until a complete run) and raised, so ``daily``
    keeps the known findings and retries in an hour."""
    st = state.setdefault("lock_audit", {})
    st["last_run"] = now
    missing = [p for p in lock_audit_paths(cfg)
               if not any(c in p for c in "*?[") and not os.path.exists(os.path.expanduser(p))]
    if missing:
        log_line(cfg, "watchdog.log", f"lock audit: missing, not checked: {' '.join(missing)}", now)
    cmd = lock_audit_cmd(cfg)
    if not cmd:
        log_line(cfg, "watchdog.log", "lock audit: no path of LOCK_AUDIT_PATHS exists", now)
        return
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=cfg.f("LOCK_AUDIT_TIMEOUT_SEC"), check=False)
        data = json.loads(r.stdout)
        errors = list(data.get("errors") or [])
        if r.returncode not in (0, 1) and not errors:
            errors = [f"exit {r.returncode}: {' '.join(r.stderr.split())[:200]}"]
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        data, errors = {}, [f"{type(exc).__name__}: {str(exc)[:200]}"]
    if errors:
        if not st.get("error_notified"):
            notify_lines(cfg, state, "Lock-Audit unvollständig", "Kein Ergebnis, nicht sauber:", errors[:5], now)
            st["error_notified"] = True
        raise RuntimeError(f"lock audit incomplete: {errors[0]}")
    st.pop("error_notified", None)
    findings = data.get("findings") or []
    known: dict = st.get("known") or {}
    current = {}
    fresh: dict[tuple, list[dict]] = {}
    for f in findings:
        key = "|".join((f["lockfile"], f["package"], f["version"], f["id"]))
        current[key] = known.get(key, now)
        if key not in known:
            fresh.setdefault((f["lockfile"], f["package"], f["version"], f["group"]), []).append(f)
    st["known"] = current
    log_line(cfg, "watchdog.log", f"lock audit: {len(findings)} finding(s), {len(fresh)} new package"
             " version(s)", now)
    if not fresh:
        return
    tools = str(Path(__file__).resolve().parents[1] / "lock-audit")
    if tools not in sys.path:
        sys.path.insert(0, tools)
    from lock_audit import SEVERITY_RANK, fix_key
    lines = []
    for (lockfile, pkg, version, group), fs in sorted(fresh.items()):
        ids = sorted(f["id"] for f in fs)
        worst = max((f["severity"] for f in fs), key=lambda s: SEVERITY_RANK.get(s, 0))
        fixes = [f["fixed"] for f in fs if f["fixed"] != "-"]
        unfixed = len(fs) - len(fixes)
        # the highest fixed version reported, not a proven upgrade target (ranges can reopen)
        fix = (max(fixes, key=fix_key(fs[0].get("ecosystem", ""))) if fixes else "-") + (
            f" ({unfixed} ohne Fix)" if fixes and unfixed else "")
        label = lockfile.replace(str(HOME), "~", 1)
        lines.append(f"{label}: {pkg} {version} ({group}) {len(ids)} neu, max {worst}, höchster Fix {fix}:"
                     f" {', '.join(ids[:3])}{f' +{len(ids) - 3}' if len(ids) > 3 else ''}")
    notify_lines(cfg, state, "Lock-Audit: neue Sicherheitsbefunde",
                 f"{len(lines)} Paketversion(en) mit neuen Advisories", lines, now)


DAILY_KEEP = ("first", "error_notified")


def daily_due(cfg: Config, state: dict, now: float) -> bool:
    return ((cfg.workapp and due(cfg, state, "harness_problems", "PROBLEMS_INTERVAL_MIN", now))
            or due(cfg, state, "lock_audit", "LOCK_AUDIT_INTERVAL_MIN", now)
            or any(now >= n.get("retry_at", 0) for n in state.get("outbox") or []))


def daily(cfg: Config, state: dict, now: float, save=lambda: None) -> None:
    """The daily duties of DAILY_HOST. A duty that fails (an unreadable or malformed work-app answer,
    an incomplete audit) leaves its previous state (cursor, known findings) untouched and is due
    again an hour later; the other duty still runs. A finished duty's result is committed with its
    notifications queued in the outbox, which ``deliver`` empties (rejected notes wait an hour)."""
    duties = [("harness_problems", "PROBLEMS_INTERVAL_MIN", daily_problems)] if cfg.workapp else []
    duties.append(("lock_audit", "LOCK_AUDIT_INTERVAL_MIN", daily_lock_audit))
    for name, interval, duty in duties:
        if not due(cfg, state, name, interval, now):
            continue
        before = json.loads(json.dumps(state.get(name) or {}))
        try:
            duty(cfg, state, now)
            state[name].pop("retry_at", None)
        except Exception as exc:  # noqa: BLE001 - logged; the duty is due again in an hour
            # Back to the state before the run, but the digest's first window and "error already
            # reported" stay, so a retry neither shrinks the window nor reports the error again.
            kept = {k: v for k, v in (state.get(name) or {}).items() if k in DAILY_KEEP}
            state[name] = dict(before, **kept, retry_at=now + 3600)
            log_line(cfg, "watchdog.log", f"daily {name} failed: {type(exc).__name__}: {exc}", now)
    save()  # results and queued notes are durable before anything is sent
    if state.get("outbox"):
        deliver(cfg, state, now, save)


# ---------------------------------------------------------------- diag supervisor


def claude_env(cfg: Config) -> dict[str, str]:
    """Same account choice as katharina/run.sh (workapp mode: always claude-katharina)."""
    env = dict(os.environ)
    try:
        until = 0 if cfg.workapp else int(
            (cfg.coord_dir / "katharina" / "account.main").read_text().strip() or 0)
    except (OSError, ValueError):
        until = 0
    env.pop("CLAUDE_CODE_OAUTH_TOKEN", None)
    if time.time() < until:
        env.pop("CLAUDE_CONFIG_DIR", None)
        token = HOME / ".config/claude-main/oauth-token"
    else:
        env["CLAUDE_CONFIG_DIR"] = str(HOME / ".claude-katharina")
        token = HOME / ".config/claude-katharina/oauth-token"
    # The account's long-lived token (tools/agent-auth) where stored: the keychain login is not
    # readable headless on atlas and can end without notice.
    try:
        value = token.read_text().strip()
    except (OSError, UnicodeDecodeError):
        value = ""
    if value:
        # The token goes only to Anthropic's own endpoint: no inherited base URL, key or provider switch.
        for key in [k for k in env if k.startswith(("ANTHROPIC_", "CLAUDE_CODE_USE_"))]:
            del env[key]
        env["CLAUDE_CODE_OAUTH_TOKEN"] = value
    return env



def diag_run(cfg: Config, run_dir: Path) -> int:
    brief = (run_dir / "brief.md").read_text()
    brief += ("\n\nRunner note: you run headless (claude -p) and are killed after the time limit. "
              "Your process ends with your final message. Work in the foreground and start no "
              "background jobs; the restart-feeder command detaches the feeder by itself.\n")
    cmd = [cfg.s("CLAUDE_BIN"), "-p", "--permission-mode", "auto", "--model", cfg.s("DIAG_MODEL")]
    timeout = cfg.f("DIAG_TIMEOUT_MIN") * 60
    workdir = HOME / "workspaces"
    status = {"rc": None, "timed_out": False, "started": time.time()}
    env = claude_env(cfg)
    # Output is kept in memory and written only after the token (if one was given) is replaced, so
    # the token never reaches summary.md or claude.log, also when this supervisor dies mid-run. The
    # pipes are read by threads: the run ends when Claude exits, even if a detached child (a restarted
    # feeder) kept a pipe open; what was read until then (at most 30 s later) is kept.
    chunks: dict[str, list[bytes]] = {"out": [], "err": []}

    def drain(fd: int, key: str) -> None:
        while True:
            try:
                data = os.read(fd, 65536)
            except OSError:
                return
            if not data:
                return
            chunks[key].append(data)

    try:
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, cwd=workdir if workdir.is_dir() else None,
                                env=env, start_new_session=True)
    except OSError as exc:
        status.update(rc=-1, error=str(exc))
    else:
        def feed() -> None:
            try:
                proc.stdin.write(brief.encode())
                proc.stdin.close()
            except OSError:
                pass

        # The brief goes in from a thread too, so the time limit also covers a Claude that never reads.
        readers = [threading.Thread(target=drain, args=(s.fileno(), k), daemon=True)
                   for s, k in ((proc.stdout, "out"), (proc.stderr, "err"))]
        for thread in [*readers, threading.Thread(target=feed, daemon=True)]:
            thread.start()
        try:
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            status["timed_out"] = True
            try:
                os.killpg(proc.pid, signal.SIGTERM)
                proc.wait(timeout=30)
            except (OSError, subprocess.TimeoutExpired):
                pass
            # Whatever of the group survived SIGTERM (Claude or a child of it) is killed.
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                pass
            proc.wait()
        status["rc"] = proc.returncode
        deadline = time.time() + 30
        for reader in readers:
            reader.join(timeout=max(0.0, deadline - time.time()))
    secret = env.get("CLAUDE_CODE_OAUTH_TOKEN")
    for name, key in (("summary.md", "out"), ("claude.log", "err")):
        text = b"".join(list(chunks[key])).decode(errors="replace")
        (run_dir / name).write_text(text.replace(secret, "<redacted>") if secret else text)
    status["finished"] = time.time()
    tmp = run_dir / "status.json.tmp"
    tmp.write_text(json.dumps(status))
    tmp.replace(run_dir / "status.json")
    return 0


# ---------------------------------------------------------------- feeder restart


def restart_feeder(cfg: Config) -> int:
    """The diagnosis run's only fix: start a dead feeder, detached, with FEEDER_ENV."""
    if cfg.workapp:
        print("workapp mode: there is no feeder (agent-run schedule replaces it); nothing to do")
        return 1
    cdir = cfg.coord_dir / "codex"
    procs = read_procs(cfg)
    try:
        pid = int(os.readlink(cdir / "feeder.lock"))
    except (OSError, ValueError):
        pid = None
    if pid is not None and pid in procs and "feeder" in procs[pid].command:
        print(f"feeder already running (pid {pid}); nothing to do")
        return 1
    flags = [f for f in ("stop.flag", "autoround.off") if (cdir / f).exists()]
    if flags:
        print(f"deliberate pause ({', '.join(flags)}); not restarting")
        return 1
    env = dict(os.environ)
    for item in shlex.split(cfg.s("FEEDER_ENV")):
        key, _, value = item.partition("=")
        env[key] = value
    log_path = cdir / "feeder.log"
    offset = size(log_path)
    with open(log_path, "a") as log:
        proc = subprocess.Popen(["./feeder.sh"], cwd=cdir, stdin=subprocess.DEVNULL, stdout=log,
                                stderr=subprocess.STDOUT, env=env, start_new_session=True)
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        try:
            with open(log_path, "rb") as fh:
                fh.seek(max(0, offset))
                new = fh.read().decode(errors="replace")
        except OSError:
            new = ""
        if f"feeder started (pid {proc.pid}" in new:
            print(f"feeder started (pid {proc.pid}, {cfg.s('FEEDER_ENV')})")
            return 0
        if proc.poll() is not None:
            break
        time.sleep(0.2)
    print(f"feeder did not report a start (exit {proc.poll()}); feeder.log: {new.strip()[-300:]}")
    return 2


# ---------------------------------------------------------------- main


def valid_state(state: object, *, daily_file: bool) -> bool:
    """Check the persisted structures before a cycle can act on partial or mistyped data."""
    def number(value) -> bool:
        return type(value) in (int, float) and math.isfinite(value)

    if not isinstance(state, dict):
        return False
    box = state.get("outbox", [])
    if not isinstance(box, list) or not all(
            isinstance(n, dict) and isinstance(n.get("title"), str) and isinstance(n.get("body"), str)
            and number(n.get("retry_at", 0)) and isinstance(n.get("logged", False), bool)
            and isinstance(n.get("noted", False), bool) for n in box):
        return False
    if daily_file:
        if "findings" in state or "workers" in state or "diag" in state:
            return False
        for name, cursor in (("harness_problems", "seen"), ("lock_audit", "known")):
            duty = state.get(name, {})
            if not isinstance(duty, dict) or not isinstance(duty.get(cursor, {}), dict):
                return False
            if not isinstance(duty.get("error_notified", False), bool):
                return False
            if not all(number(duty.get(k, 0)) for k in ("first", "last_run", "retry_at")):
                return False
            if not all(number(t) for t in duty.get(cursor, {}).values()):
                return False
        return True

    # Older checks stored both duty cursors alongside findings in state.json; without findings it is
    # the daily state in the wrong place.
    if "findings" not in state and any(k in state for k in ("outbox", "harness_problems", "lock_audit")):
        return False
    if not all(number(state.get(k, 0)) for k in ("since", "workapp_since", "workapp_failed", "load_high_since",
                                                "swap_high_since", "happy_down_since", "last_check", "last_diag_start")):
        return False
    findings = state.get("findings", {})
    if not isinstance(findings, dict) or not all(
            isinstance(f, dict) and number(f.get("first_seen")) and isinstance(f.get("notified"), bool)
            and "diag" in f and isinstance(f["diag"], (str, type(None)))
            and all(number(f.get(k, 0)) for k in ("nudges", "nudged_at", "nudged_first", "telegram_retry"))
            and (not f.get("nudges") or "nudged_at" in f) for f in findings.values()):
        return False
    workers = state.get("workers", {})
    if not isinstance(workers, dict) or not all(
            isinstance(w, dict) and number(w.get("progress_at")) and number(w.get("cpu", 0))
            and number(w.get("cpu_acc", 0)) for w in workers.values()):
        return False
    auth = state.get("agent_auth", {})
    if not isinstance(auth, dict) or not number(auth.get("checked", 0)) or not isinstance(
            auth.get("rows", []), list) or not isinstance(auth.get("error", ""), str) or not all(
            isinstance(r, dict) and all(isinstance(r.get(k), str) for k in ("name", "status", "detail"))
            for r in auth.get("rows", [])):
        return False
    known = state.get("coord_known", [])
    if not isinstance(known, list) or not all(isinstance(s, str) for s in known):
        return False
    waiters = state.get("stopped_waiters", {})
    if not isinstance(waiters, dict) or not all(number(t) for t in waiters.values()):
        return False
    diag = state.get("diag")
    return diag is None or (
        isinstance(diag, dict) and isinstance(diag.get("id"), str) and isinstance(diag.get("dir"), str)
        and number(diag.get("started")) and isinstance(diag.get("done", False), bool)
        and isinstance(diag.get("keys"), list) and all(isinstance(k, str) for k in diag["keys"]))


class StateError(Exception):
    pass


def load_state(path: Path) -> dict:
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
        if not valid_state(state, daily_file=path.name == "daily.json"):
            raise ValueError
    except FileNotFoundError:
        return {}
    except OSError as exc:
        raise StateError(f"cannot read {path}: {exc.strerror or type(exc).__name__}") from exc
    except (ValueError, RecursionError, OverflowError) as exc:
        raise StateError(f"invalid state in {path}") from exc
    return state


def save_state(path: Path, state: dict) -> None:
    tmp = path.with_suffix(".tmp")
    try:
        tmp.write_text(json.dumps(state, indent=1, sort_keys=True))
        tmp.replace(path)
    except OSError as exc:
        raise StateError(f"cannot write {path}: {exc.strerror or type(exc).__name__}") from exc


def cmd_check(cfg: Config, args: argparse.Namespace) -> int:
    cfg.state_dir.mkdir(parents=True, exist_ok=True)
    with open(cfg.state_dir / "lock", "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            print("coord-watchdog: another check is running", file=sys.stderr)
            return 3
        try:
            rc = check_locked(cfg, args)
        except StateError as exc:
            # The daily state is independent and may still have a delivery due.
            print(f"coord-watchdog: {exc}", file=sys.stderr)
            rc = 2
    on_daily_host = cfg.host == cfg.s("DAILY_HOST").lower()
    if not args.dry_run and on_daily_host and daily_due(cfg, load_state(cfg.state_dir / "daily.json"), cfg.now()):
        if cfg.b("DAILY_DETACH"):
            spawn_daily(cfg, args.config)
        else:
            run_daily(cfg, cfg.now())
    return rc


def spawn_daily(cfg: Config, config_file: str | None) -> None:
    """``coord-watchdog daily`` in its own session (launchd's AbandonProcessGroup keeps it alive);
    its output goes to ``daily.log``."""
    cmd = [cfg.s("PYTHON_BIN"), str(TOOL_DIR / "bin" / "coord-watchdog")]
    cmd += (["--config", config_file] if config_file else []) + ["daily"]
    try:
        with open(cfg.state_dir / "daily.log", "a") as log:
            subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                             start_new_session=True)
    except OSError as exc:
        log_line(cfg, "watchdog.log", f"daily duties: start failed: {exc}", cfg.now())


def run_daily(cfg: Config, now: float) -> None:
    """The daily duties after the check released its lock (a slow audit never delays a check or
    its state), under their own lock and in their own state file ``daily.json``. A running daily
    job makes a later cycle skip them; they stay due."""
    with open(cfg.state_dir / "daily.lock", "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return
        path = cfg.state_dir / "daily.json"
        state = load_state(path)
        save_state(path, state)  # a result that cannot be kept would be worked out again every cycle
        daily(cfg, state, now, save=lambda: save_state(path, state))
        save_state(path, state)


def check_locked(cfg: Config, args: argparse.Namespace) -> int:
    now = cfg.now()
    state_path = cfg.state_dir / "state.json"
    state = load_state(state_path)
    state.setdefault("since", now)
    res = run_checks(cfg, state, now)
    if args.dry_run:
        state_after = state
    else:
        def save() -> None:
            save_state(state_path, state)

        try:
            save()
            # Notes an earlier cycle could not send, before new ones; not while the work app is away.
            if state.get("outbox") and state.get("workapp_failed") != now:
                deliver(cfg, state, now, save)
            escalate(cfg, state, res, now, save)
            state["last_check"] = now
            save()
        except StateError as exc:
            # What was sent is remembered there only: without it every cycle would send all of it again.
            log_line(cfg, "watchdog.log", f"{exc}: nothing more sent, findings {[f.key for f in res.findings]}", now)
            if cfg.workapp:
                report_alive(cfg, res, now, "state=unwritable")
            raise
        if cfg.workapp:
            report_alive(cfg, res, now)
        state_after = state
        latest = {"checked_at": now, "info": res.info,
                  "findings": [{"key": f.key, "kind": f.kind, "detail": f.detail,
                                **{k: v for k, v in state_after["findings"].get(f.key, {}).items()
                                   if k in ("first_seen", "diag", "notified", "nudges", "nudged_at", "nudge", "telegram")}}
                               for f in res.findings]}
        (cfg.state_dir / "latest.json").write_text(json.dumps(latest, indent=1))
        log_line(cfg, "watchdog.log",
                 f"check findings={len(res.findings)} {[f.key for f in res.findings]}", now)
    if args.json:
        print(json.dumps({"info": res.info,
                          "findings": [f.__dict__ for f in res.findings]}, indent=1))
    else:
        for f in res.findings:
            print(f"{f.key}\t{f.kind}\t{f.detail}")
        if args.verbose:
            for line in res.info:
                print(f"# {line}")
    return 1 if res.findings else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="coord-watchdog", description=__doc__.splitlines()[0])
    parser.add_argument("--config", help="NAME=VALUE settings file (CW_<NAME> env vars override)")
    sub = parser.add_subparsers(dest="cmd")
    check = sub.add_parser("check", help="run one check cycle (default)")
    check.add_argument("--dry-run", action="store_true", help="check only: no state, no escalation")
    check.add_argument("--json", action="store_true")
    check.add_argument("-v", "--verbose", action="store_true", help="also print info lines")
    sub.add_parser("restart-feeder", help="start a dead Codex feeder detached with FEEDER_ENV")
    sub.add_parser("daily", help="internal: the daily duties (started detached by a check)")
    dr = sub.add_parser("diag-run", help="internal: supervise one diagnosis run")
    dr.add_argument("--run-dir", required=True)
    parser.set_defaults(dry_run=False, json=False, verbose=False)
    args = parser.parse_args(argv)
    try:
        cfg = Config.load(args.config)
    except (ConfigError, OSError) as exc:
        print(f"coord-watchdog: {exc}", file=sys.stderr)
        return 2
    if args.cmd == "diag-run":
        return diag_run(cfg, Path(args.run_dir))
    if args.cmd == "restart-feeder":
        return restart_feeder(cfg)
    try:
        if args.cmd == "daily":
            if cfg.host != cfg.s("DAILY_HOST").lower():
                print(f"coord-watchdog: daily duties run only on {cfg.s('DAILY_HOST')}", file=sys.stderr)
                return 1
            cfg.state_dir.mkdir(parents=True, exist_ok=True)
            run_daily(cfg, cfg.now())
            return 0
        return cmd_check(cfg, args)
    except StateError as exc:
        print(f"coord-watchdog: {exc}", file=sys.stderr)
        return 2
