"""lock-audit: check the registry packages of lockfiles against OSV (osv.dev).

Reads ``uv.lock`` (PyPI), ``Cargo.lock`` (crates.io), ``package-lock.json`` (npm) and ``go.mod``
(Go), sends only the name and version of packages that come from a public registry (no path, git or
workspace packages, no module replaced by a local directory, no ``GOPRIVATE`` module) to OSV's
``querybatch`` in blocks, fetches the details of the hits only, ignores withdrawn advisories and
prints one line per finding: lockfile, ecosystem, package and version, advisory id, severity, the
first fixed version and the dependency group.

Exit 0 clean, 1 findings, 2 error (a lockfile that cannot be read, a network or API failure): an
error is never "clean", also when nothing was found. Python 3.11+ stdlib only. See README.md.
"""

from __future__ import annotations

import argparse
import datetime as dt
import fnmatch
import http.client
import json
import os
import re
import subprocess
import sys
import tomllib
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass, field
from pathlib import Path

OSV_API = "https://api.osv.dev"
BATCH_SIZE = 1000  # OSV's limit per querybatch request
PRIVATE = "(not public)"  # group marker: another or an unknown registry; counted, never sent
LOCKFILES = {"uv.lock": "PyPI", "Cargo.lock": "crates.io", "package-lock.json": "npm", "go.mod": "Go"}
SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "target", ".tox", ".nox", "dist", "build",
             "__pycache__", ".cache", ".mypy_cache", ".pytest_cache", ".ruff_cache"}
# Only these public sources are sent to OSV; a package from any other index (a private one) is
# counted as not checked, never sent.
PYPI_INDEXES = ("https://pypi.org/simple", "https://pypi.org/simple/")
CRATES_SOURCES = ("registry+https://github.com/rust-lang/crates.io-index", "sparse+https://index.crates.io/")
NPM_REGISTRY = "https://registry.npmjs.org/"
SEVERITY_RANK = {"CRITICAL": 4, "HIGH": 3, "MODERATE": 2, "MEDIUM": 2, "LOW": 1}


class AuditError(Exception):
    """A failure that makes the result incomplete (exit 2)."""


@dataclass(frozen=True)
class Package:
    lockfile: str
    ecosystem: str
    name: str
    version: str
    group: str  # main, dev, a uv dependency group, extra:<name>, Go indirect; "-" when the lockfile does not say


@dataclass
class Finding:
    lockfile: str
    ecosystem: str
    package: str
    version: str
    id: str
    aliases: list[str]
    severity: str
    fixed: str
    group: str
    summary: str = ""
    allowed: str = ""  # the allowlist reason when an entry covers it

    def line(self) -> str:
        return (f"{self.lockfile}\t{self.ecosystem}\t{self.package} {self.version}\t{self.id}\t"
                f"{self.severity}\tfix {self.fixed}\t{self.group}")


# ---------------------------------------------------------------- lockfiles


def git_tracked(top: Path) -> list[Path] | None:
    """The tracked lockfiles of a git checkout's top directory (untracked copies, build output and
    vendored trees left out), or None when ``top`` is no checkout top or git fails."""
    if not (top / ".git").exists():
        return None
    try:
        r = subprocess.run(["git", "-C", str(top), "ls-files", "-z"], capture_output=True, timeout=60, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode != 0:
        return None
    names = sorted(n for n in r.stdout.decode(errors="replace").split("\0") if n)
    return [top / n for n in names if n.rsplit("/", 1)[-1] in LOCKFILES and (top / n).is_file()]


def find_lockfiles(paths: list[str], exclude: list[str]) -> list[Path]:
    """The lockfiles named or found below the given directories (sorted, excluded globs dropped)."""
    found: list[Path] = []
    for raw in paths:
        p = Path(raw).expanduser()
        if p.is_file():
            found.append(p)
            continue
        if not p.is_dir():
            raise AuditError(f"{raw}: no such file or directory")
        tracked = git_tracked(p)
        if tracked is not None:
            found.extend(tracked)
            continue
        for root, dirs, files in os.walk(p):
            dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
            found.extend(Path(root) / f for f in sorted(files) if f in LOCKFILES)
    out = []
    for f in found:
        if any(fnmatch.fnmatch(str(f), pat) for pat in exclude):
            continue
        if f not in out:
            out.append(f)
    return out


def norm_pypi(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def parse_uv(text: str, label: str) -> list[Package]:
    data = tomllib.loads(text)
    pkgs = data.get("package", [])
    by_name: dict[str, list[dict]] = {}
    for p in pkgs:
        by_name.setdefault(norm_pypi(p["name"]), []).append(p)

    def targets(dep: dict) -> list[tuple[dict, list[str]]]:
        cands = by_name.get(norm_pypi(dep.get("name", "")), [])
        if "version" in dep:
            cands = [c for c in cands if c.get("version") == dep["version"]] or cands
        return [(c, list(dep.get("extra", []))) for c in cands]

    groups: dict[int, set[str]] = {}

    def walk(start: list[dict], group: str) -> None:
        stack = [t for d in start for t in targets(d)]
        seen: set[tuple[int, tuple[str, ...]]] = set()
        while stack:
            pkg, extras = stack.pop()
            key = (id(pkg), tuple(sorted(extras)))
            if key in seen:
                continue
            seen.add(key)
            groups.setdefault(id(pkg), set()).add(group)
            deps = list(pkg.get("dependencies", []))
            for extra in extras:
                deps += pkg.get("optional-dependencies", {}).get(extra, [])
            stack.extend(t for d in deps for t in targets(d))

    roots = [p for p in pkgs if "editable" in p.get("source", {}) or "virtual" in p.get("source", {})]
    for root in roots:
        walk(root.get("dependencies", []), "main")
        for extra, deps in root.get("optional-dependencies", {}).items():
            walk(deps, f"extra:{extra}")
        for grp, deps in root.get("dev-dependencies", {}).items():
            walk(deps, grp)
    out = []
    for p in pkgs:
        if "registry" not in p.get("source", {}):
            continue  # path, git, editable, virtual: no registry package
        if p["source"]["registry"] not in PYPI_INDEXES:
            out.append(Package(label, "PyPI", p["name"], str(p["version"]), PRIVATE))
            continue
        g = groups.get(id(p), set())
        group = "main" if "main" in g or not roots else (",".join(sorted(g)) or "-")
        out.append(Package(label, "PyPI", p["name"], str(p["version"]), group))
    return out


def parse_cargo(text: str, label: str) -> list[Package]:
    data = tomllib.loads(text)
    out = []
    for p in data.get("package", []):
        src = str(p.get("source", ""))
        if src.startswith(("registry+", "sparse+")):
            out.append(Package(label, "crates.io", p["name"], str(p["version"]),
                               "-" if src in CRATES_SOURCES else PRIVATE))
    return out


def parse_npm(text: str, label: str) -> list[Package]:
    data = json.loads(text)
    out = []
    # lockfileVersion 1 (npm 6 and older) names aliases and versions differently, and an unknown
    # version may mean anything: neither is guessed at, both are errors.
    if data.get("lockfileVersion") not in (2, 3) or not isinstance(data.get("packages"), dict):
        raise AuditError(f"lockfileVersion {data.get('lockfileVersion')!r} with a `packages` map is required"
                         " (2 or 3, npm 7 or later)")
    for key, p in data["packages"].items():
        # Only installed packages (a node_modules path): the root and workspace directories
        # (`packages/x`, the targets of links) are local code.
        parts = key.split("/")
        if "node_modules" not in parts:
            continue
        link = isinstance(p, dict) and p.get("link") is True
        if not isinstance(p, dict) or not (link or isinstance(p.get("version"), str)):
            raise AuditError(f"package entry {key!r} is malformed (neither a link nor a version)")
        if link or p.get("inBundle"):
            continue
        last = len(parts) - 1 - parts[::-1].index("node_modules")
        name = p.get("name") or "/".join(parts[last + 1:])
        # devOptional: also an optional dependency of a runtime package, so not dev-only.
        group = "dev" if p.get("dev") else "main"
        add_npm(out, label, name, p["version"], p.get("resolved"), group)
    return out


def add_npm(out: list[Package], label: str, name: str, version: str, resolved, group: str) -> None:
    """Only a tarball of registry.npmjs.org is checked. Another registry, and an entry without
    ``resolved`` (``omit-lockfile-registry-resolved`` drops the URL of any registry, a private one
    too, so the origin is unknown), are counted as not checked and never sent; git, file and link
    entries are no registry packages."""
    resolved = "" if resolved is None else str(resolved)
    if resolved.startswith(NPM_REGISTRY):
        out.append(Package(label, "npm", name, version, group))
    elif not resolved and re.fullmatch(r"\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.+-]*)?", version) \
            or resolved.startswith(("https://", "http://")):
        out.append(Package(label, "npm", name, version, PRIVATE))


GO_TOKEN = re.compile(r'"(?:[^"\\]|\\.)*"|`[^`]*`|\S+')
GO_LOCAL = ("./", "../", "/", ".\\", "..\\")


def go_local(path: str) -> bool:
    """Go's rule for a directory on the right of a ``replace`` (modfile.IsDirectoryPath)."""
    return path in (".", "..") or path.startswith(GO_LOCAL) or bool(re.match(r"[A-Za-z]:[\\/]", path))


def go_tokens(line: str, where: str) -> tuple[list[str], str]:
    """The tokens of one go.mod line (quoted strings unquoted) and its ``//`` comment text."""
    tokens: list[str] = []
    pos = 0
    while True:
        m = GO_TOKEN.search(line, pos)
        if not m:
            return tokens, ""
        tok = m.group(0)
        if tok.startswith("//"):
            return tokens, line[m.start() + 2:].strip()
        if "//" in tok and tok[0] not in "\"`":
            tok = tok[:tok.index("//")]
            tokens.append(tok)
            return tokens, line[m.start() + len(tok) + 2:].strip()
        if tok[0] == '"':
            try:
                tok = json.loads(tok)
            except ValueError:
                raise AuditError(f"{where}: bad quoted string {tok}") from None
        elif tok[0] == "`":
            if len(tok) < 2 or not tok.endswith("`"):
                raise AuditError(f"{where}: unterminated raw string {tok}")
            tok = tok[1:-1]
        tokens.append(tok)
        pos = m.end()


def go_private(module: str, patterns: list[str]) -> bool:
    """Go's ``GOPRIVATE`` rule: a pattern matches a path prefix of as many elements as it has."""
    for pat in patterns:
        n = pat.count("/") + 1
        elems = module.split("/")
        if len(elems) >= n and fnmatch.fnmatchcase("/".join(elems[:n]), pat):
            return True
    return False


def parse_gomod(text: str, label: str, goprivate: str | None = None) -> list[Package]:
    """The ``require`` lines of a go.mod (``// indirect``: group ``indirect``, else ``main``) with
    ``replace`` applied: a replacement by another module is checked under that module's path and
    version, one by a local directory is local code and never sent. A module that ``GOPRIVATE``
    matches is counted as not checked. go.mod (Go 1.17+, tidy) lists every module that provides a
    package to the build; ``go.sum`` also holds versions that are not selected and is not read."""
    if goprivate is None:
        goprivate = os.environ.get("GOPRIVATE", "")
    private = [p.strip() for p in goprivate.split(",") if p.strip()]
    requires: list[tuple[str, str, str]] = []
    replaces: dict[tuple[str, str | None], tuple[str, str | None]] = {}
    block: str | None = None
    for n, raw in enumerate(text.splitlines(), 1):
        where = f"line {n}"
        tokens, comment = go_tokens(raw, where)
        if not tokens:
            continue
        if block is None:
            verb, args = tokens[0], tokens[1:]
            if args == ["("]:
                block = verb
                continue
            if args[:1] == ["("] or args[-1:] == [")"]:
                raise AuditError(f"{where}: a block must open with `{verb} (` on a line of its own")
        elif tokens == [")"]:
            block = None
            continue
        else:
            verb, args = block, tokens
        if verb == "require":
            if len(args) != 2:
                raise AuditError(f"{where}: require needs a module path and a version: {raw.strip()!r}")
            indirect = comment == "indirect" or comment.startswith("indirect;")
            requires.append((args[0], args[1], "indirect" if indirect else "main"))
        elif verb == "replace":
            if "=>" not in args:
                raise AuditError(f"{where}: replace without `=>`: {raw.strip()!r}")
            i = args.index("=>")
            old, new = args[:i], args[i + 1:]
            if len(old) not in (1, 2) or len(new) not in (1, 2):
                raise AuditError(f"{where}: malformed replace: {raw.strip()!r}")
            if (len(new) == 1) != go_local(new[0]):
                raise AuditError(f"{where}: a replacement is a local path without a version or a module"
                                 f" with one: {raw.strip()!r}")
            target = (new[0], None) if len(new) == 1 else (new[0], new[1])
            replaces[(old[0], old[1] if len(old) == 2 else None)] = target
    if block is not None:
        raise AuditError(f"`{block} (` block is not closed")
    out = []
    for module, version, group in requires:
        target = replaces.get((module, version)) or replaces.get((module, None))
        if target is not None:
            module, version = target
            if version is None:
                continue  # a local directory: local code, no registry module
        out.append(Package(label, "Go", module, version, PRIVATE if go_private(module, private) else group))
    return out


PARSERS = {"uv.lock": parse_uv, "Cargo.lock": parse_cargo, "package-lock.json": parse_npm, "go.mod": parse_gomod}


def read_packages(path: Path, label: str) -> list[Package]:
    try:
        text = path.read_text()
        return PARSERS[path.name](text, label)
    except (AuditError, OSError, ValueError, KeyError, TypeError, AttributeError, tomllib.TOMLDecodeError) as exc:
        raise AuditError(f"{label}: cannot read the lockfile: {exc}") from None


# ---------------------------------------------------------------- OSV


class UrllibTransport:
    """POST/GET JSON against the OSV API. Any failure is an AuditError."""

    def __init__(self, base: str = OSV_API, timeout: float = 60):
        self.base = base.rstrip("/")
        self.timeout = timeout

    def _call(self, req: urllib.request.Request) -> dict:
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                return json.loads(resp.read().decode())
        except (urllib.error.URLError, http.client.HTTPException, OSError, ValueError) as exc:
            raise AuditError(f"OSV {req.get_method()} {req.full_url}: {exc}") from None

    def post(self, path: str, payload: dict) -> dict:
        req = urllib.request.Request(self.base + path, data=json.dumps(payload).encode(), method="POST",
                                     headers={"Content-Type": "application/json",
                                              "User-Agent": "lock-audit"})
        return self._call(req)

    def get(self, path: str) -> dict:
        return self._call(urllib.request.Request(self.base + path, headers={"User-Agent": "lock-audit"}))


def query_ids(transport, pkgs: list[Package], batch_size: int) -> dict[Package, list[str]]:
    """Advisory ids per package from ``/v1/querybatch``, in blocks of ``batch_size``; a result with a
    ``next_page_token`` is asked again with that token until it has no more."""
    keys = sorted({(p.ecosystem, p.name, p.version) for p in pkgs})
    hits: dict[tuple[str, str, str], list[str]] = {}
    pending: list[tuple[tuple[str, str, str], str | None]] = [(k, None) for k in keys]
    while pending:
        block, pending = pending[:batch_size], pending[batch_size:]
        queries = []
        for (eco, name, version), token in block:
            q = {"package": {"ecosystem": eco, "name": name}, "version": version}
            if token:
                q["page_token"] = token
            queries.append(q)
        results = transport.post("/v1/querybatch", {"queries": queries}).get("results")
        if not isinstance(results, list) or len(results) != len(block):
            raise AuditError(f"OSV querybatch: {len(block)} queries, "
                             f"{len(results) if isinstance(results, list) else 'no'} results")
        for (key, _), res in zip(block, results):
            for v in (res or {}).get("vulns") or []:
                if v.get("id") and v["id"] not in hits.setdefault(key, []):
                    hits[key].append(v["id"])
            token = (res or {}).get("next_page_token")
            if token:
                pending.append((key, token))
    return {p: hits[(p.ecosystem, p.name, p.version)] for p in pkgs if (p.ecosystem, p.name, p.version) in hits}


VERSION_PART = re.compile(r"\d+|[a-z]+")


def version_key(v: str) -> tuple:
    """A comparison key good enough to pick the fix of PEP 440, SemVer and Go versions: numbers
    compare as numbers, a pre-release tag sorts before the release it precedes, a leading ``v`` and
    build metadata (``+incompatible``, a local version ``+cpu``) are ignored. A Go pseudo-version
    (``v0.0.0-20230129092748-24d4a6f8daec``, ``v1.2.4-0.2023…``) is a pre-release of the version it
    names and orders by its timestamp."""
    main, _, pre = v.lower().removeprefix("v").partition("+")[0].partition("-")
    m = re.match(r"^([\d.]+)(.*)$", main)
    nums, rest = (m.group(1), m.group(2) + pre) if m else ("", main + pre)
    nk = tuple(int(n) for n in nums.split(".") if n)
    while nk and nk[-1] == 0:
        nk = nk[:-1]
    parts = tuple((0, int(t)) if t.isdigit() else (-1, t) for t in VERSION_PART.findall(rest)
                  if t not in ("post",))
    final = (1,) if not parts else (0,) + parts
    if rest.startswith(("post", ".post")):
        final = (2,) + parts
    return (nk, final)


def fixed_version(vuln: dict, pkg: Package) -> str:
    """The fix of the range ``pkg.version`` falls in; else the lowest fix above it; else "-"."""
    want = norm_pypi(pkg.name) if pkg.ecosystem == "PyPI" else pkg.name
    cur = version_key(pkg.version)
    fixes, matched = [], None
    for aff in vuln.get("affected") or []:
        ap = aff.get("package") or {}
        name = norm_pypi(ap.get("name", "")) if pkg.ecosystem == "PyPI" else ap.get("name")
        if ap.get("ecosystem") != pkg.ecosystem or name != want:
            continue
        for rng in aff.get("ranges") or []:
            if rng.get("type") not in ("ECOSYSTEM", "SEMVER"):
                continue
            start = None
            for ev in rng.get("events") or []:
                if "introduced" in ev:
                    start = ev["introduced"]
                elif "fixed" in ev:
                    fixes.append(ev["fixed"])
                    lo = version_key("0") if start in (None, "0") else version_key(start)
                    if matched is None and lo <= cur < version_key(ev["fixed"]):
                        matched = ev["fixed"]
                    start = None
    if matched:
        return matched
    above = sorted((f for f in fixes if version_key(f) > cur), key=version_key)
    return above[0] if above else "-"


def severity(vuln: dict) -> str:
    db = vuln.get("database_specific") or {}
    if isinstance(db.get("severity"), str) and db["severity"]:
        return db["severity"].upper()
    for aff in vuln.get("affected") or []:
        for spec in (aff.get("ecosystem_specific") or {}, aff.get("database_specific") or {}):
            if isinstance(spec.get("severity"), str) and spec["severity"]:
                return spec["severity"].upper()
            if isinstance(spec.get("informational"), str) and spec["informational"]:
                return f"INFO:{spec['informational']}"  # RustSec: unmaintained, unsound, ...
    if vuln.get("severity"):
        return "CVSS"  # a vector without a label; the details are on osv.dev
    return "UNKNOWN"


def id_order(i: str) -> tuple:
    return (0 if i.startswith("GHSA-") else 1 if i.startswith("RUSTSEC-") else 2, i)


def audit(lockfiles: list[Path], transport, batch_size: int = BATCH_SIZE,
          labels: dict[Path, str] | None = None
          ) -> tuple[list[Package], list[Finding], list[str], list[str]]:
    """Packages checked, findings (withdrawn advisories left out, aliases folded), errors and notes
    (packages of a non-public index: counted, never sent; OSV does not know them anyway)."""
    pkgs: list[Package] = []
    errors: list[str] = []
    notes: list[str] = []
    for path in lockfiles:
        try:
            pkgs.extend(read_packages(path, (labels or {}).get(path, str(path))))
        except AuditError as exc:
            errors.append(str(exc))
    private = [p for p in pkgs if p.group == PRIVATE]
    pkgs = [p for p in pkgs if p.group != PRIVATE]
    for lockfile in sorted({p.lockfile for p in private}):
        n = sum(1 for p in private if p.lockfile == lockfile)
        notes.append(f"{lockfile}: {n} package(s) of a non-public or unknown registry not checked"
                     " (not sent to OSV)")
    hits = query_ids(transport, pkgs, batch_size) if pkgs else {}
    details: dict[str, dict] = {}
    findings: list[Finding] = []
    for pkg in pkgs:
        seen: set[str] = set()
        for vid in sorted(hits.get(pkg, []), key=id_order):
            if vid in seen:
                continue
            if vid not in details:
                details[vid] = transport.get("/v1/vulns/" + urllib.parse.quote(vid, safe=""))
            vuln = details[vid]
            aliases = sorted(set(vuln.get("aliases") or []) | set(vuln.get("upstream") or []))
            if vuln.get("withdrawn"):
                continue  # its aliases may still be live: they are not marked seen
            seen.add(vid)
            seen.update(aliases)
            findings.append(Finding(pkg.lockfile, pkg.ecosystem, pkg.name, pkg.version, vid, aliases,
                                    severity(vuln), fixed_version(vuln, pkg), pkg.group,
                                    " ".join(str(vuln.get("summary") or "").split())[:200]))
    return pkgs, findings, errors, notes


# ---------------------------------------------------------------- allowlist


@dataclass
class Allow:
    id: str
    reason: str
    expires: dt.date
    package: str = ""
    lockfile: str = ""
    used: bool = field(default=False, compare=False)

    def covers(self, f: Finding) -> bool:
        return ((self.id == f.id or self.id in f.aliases)
                and (not self.package or self.package == f.package)
                and (not self.lockfile or fnmatch.fnmatch(f.lockfile, self.lockfile)))


def load_allowlist(path: Path) -> list[Allow]:
    """``[[allow]]`` entries: ``id``, ``reason`` and ``expires`` (a date) required, ``package`` and
    ``lockfile`` (glob) narrow it. A bad entry is an error: an allowlist must not hide by accident."""
    try:
        data = tomllib.loads(path.read_text())
    except (OSError, ValueError) as exc:
        raise AuditError(f"allowlist {path}: {exc}") from None
    out = []
    entries = data.get("allow", [])
    if not isinstance(entries, list):
        raise AuditError(f"allowlist {path}: `allow` must be an array of tables ([[allow]])")
    for n, e in enumerate(entries, 1):
        where = f"allowlist {path} entry {n}"
        if not isinstance(e, dict):
            raise AuditError(f"{where}: not a table")
        unknown = set(e) - {"id", "reason", "expires", "package", "lockfile"}
        if unknown:
            raise AuditError(f"{where}: unknown keys {sorted(unknown)}")
        if not str(e.get("id", "")).strip() or not str(e.get("reason", "")).strip():
            raise AuditError(f"{where}: id and reason are required")
        exp = e.get("expires")
        if isinstance(exp, str):
            try:
                exp = dt.date.fromisoformat(exp)
            except ValueError:
                exp = None
        if isinstance(exp, dt.datetime):
            exp = exp.date()
        if not isinstance(exp, dt.date):
            raise AuditError(f"{where}: expires must be a date (YYYY-MM-DD)")
        out.append(Allow(str(e["id"]), str(e["reason"]).strip(), exp,
                         str(e.get("package", "")), str(e.get("lockfile", ""))))
    return out


def apply_allowlist(findings: list[Finding], allow: list[Allow], today: dt.date
                    ) -> tuple[list[Finding], list[Finding], list[str]]:
    """(open findings, allowed findings, notes on expired entries). An expired entry allows nothing."""
    open_, allowed, notes = [], [], []
    for f in findings:
        entry = next((a for a in allow if a.covers(f)), None)
        if entry is None:
            open_.append(f)
        elif entry.expires < today:
            entry.used = True
            open_.append(f)
        else:
            entry.used = True
            f.allowed = f"{entry.reason} (until {entry.expires})"
            allowed.append(f)
    for a in allow:
        if a.expires < today:
            notes.append(f"allowlist entry {a.id} expired on {a.expires}"
                         + ("" if a.used else " (matches nothing; remove it)"))
    return open_, allowed, notes


# ---------------------------------------------------------------- CLI


def main(argv: list[str] | None = None, transport=None, today: dt.date | None = None) -> int:
    ap = argparse.ArgumentParser(prog="lock-audit", description=__doc__.splitlines()[0])
    ap.add_argument("paths", nargs="+", help="lockfiles or directories to search (recursively)")
    ap.add_argument("--exclude", action="append", default=[], metavar="GLOB",
                    help="leave out lockfiles whose path matches (repeatable)")
    ap.add_argument("--allowlist", help="TOML file of [[allow]] entries (id, reason, expires)")
    ap.add_argument("--json", action="store_true", help="print one JSON document")
    ap.add_argument("--batch-size", type=int, default=BATCH_SIZE, help=argparse.SUPPRESS)
    ap.add_argument("--osv-url", default=os.environ.get("LOCK_AUDIT_OSV_URL", OSV_API),
                    help=argparse.SUPPRESS)
    a = ap.parse_args(argv)
    transport = transport or UrllibTransport(a.osv_url)
    today = today or dt.date.today()
    errors: list[str] = []
    pkgs: list[Package] = []
    findings: list[Finding] = []
    lockfiles: list[Path] = []
    allowed: list[Finding] = []
    notes: list[str] = []
    try:
        allow = load_allowlist(Path(a.allowlist).expanduser()) if a.allowlist else []
        lockfiles = find_lockfiles(a.paths, a.exclude)
        if not lockfiles:
            raise AuditError("no lockfile found (uv.lock, Cargo.lock, package-lock.json, go.mod)")
        pkgs, findings, errors, notes = audit(lockfiles, transport, max(1, a.batch_size))
        findings, allowed, expired = apply_allowlist(findings, allow, today)
        notes += expired
    except AuditError as exc:
        errors.append(str(exc))
        findings, allowed = [], []  # an incomplete run reports no partial "result"
    if a.json:
        print(json.dumps({"lockfiles": [str(p) for p in lockfiles], "packages": len(pkgs),
                          "findings": [asdict(f) for f in findings],
                          "allowed": [asdict(f) for f in allowed],
                          "notes": notes, "errors": errors}, indent=1))
    else:
        for f in findings:
            print(f.line())
        for n in notes:
            print(f"lock-audit: {n}", file=sys.stderr)
        for e in errors:
            print(f"lock-audit: error: {e}", file=sys.stderr)
        print(f"lock-audit: {len(findings)} finding(s), {len(allowed)} allowed, {len(pkgs)} packages"
              f" in {len(lockfiles)} lockfile(s){', INCOMPLETE' if errors else ''}", file=sys.stderr)
    if errors:
        return 2
    return 1 if findings else 0
