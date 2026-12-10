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
import shutil
import stat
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


GO_SPECIAL = "()[]{},"
GO_SPACE = " \t\r"
GO_VERBS = {"module", "go", "toolchain", "godebug", "require", "exclude", "replace", "retract", "tool", "ignore"}
GO_BLOCK_VERBS = GO_VERBS - {"module", "go", "toolchain"}
GO_ESCAPES = {"a": 7, "b": 8, "f": 12, "n": 10, "r": 13, "t": 9, "v": 11, "\\": 92, '"': 34}
GO_SEMVER = re.compile(r"v(0|[1-9]\d*)(?:\.(0|[1-9]\d*)(?:\.(0|[1-9]\d*)"
                       r"(?:-((?:0|[1-9]\d*|\d*[A-Za-z-][0-9A-Za-z-]*)(?:\.(?:0|[1-9]\d*|\d*[A-Za-z-][0-9A-Za-z-]*))*))?"
                       r"(?:\+([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?)?)?", re.ASCII)
GO_MODULE = re.compile(r"[A-Za-z0-9._~+!/-]+", re.ASCII)  # the characters a module path may hold


def go_unquote(lit: str, where: str) -> str:
    """A Go interpreted string literal (``"..."``) decoded like strconv.Unquote."""
    out = bytearray()
    body, i = lit[1:-1], 0
    while i < len(body):
        c = body[i]
        if c != "\\":
            out += c.encode()
            i += 1
            continue
        e = body[i + 1:i + 2]
        if e in GO_ESCAPES:
            out.append(GO_ESCAPES[e])
            i += 2
        elif e == "x" and re.fullmatch(r"[0-9A-Fa-f]{2}", body[i + 2:i + 4]):
            out.append(int(body[i + 2:i + 4], 16))
            i += 4
        elif e in ("u", "U") and re.fullmatch(r"[0-9A-Fa-f]{%d}" % (4 if e == "u" else 8),
                                               body[i + 2:i + (6 if e == "u" else 10)]):
            n = 4 if e == "u" else 8
            cp = int(body[i + 2:i + 2 + n], 16)
            if cp > 0x10FFFF or 0xD800 <= cp <= 0xDFFF:
                raise AuditError(f"{where}: bad escape in {lit}")
            out += chr(cp).encode()
            i += 2 + n
        elif re.fullmatch(r"[0-3][0-7]{2}", body[i + 1:i + 4]):
            out.append(int(body[i + 1:i + 4], 8))
            i += 4
        else:
            raise AuditError(f"{where}: bad escape in {lit}")
    return out.decode(errors="surrogateescape")  # Go strings may hold any bytes


def go_tokens(line: str, where: str) -> tuple[list[str], str]:
    """The raw tokens of one go.mod line and the text of its ``//`` comment, as Go's lexer splits
    them: ``( ) [ ] { } ,`` stand alone, a token that starts with a quote runs to its closing quote,
    any other runs to white space, one of those characters or ``//`` (a quote inside it stays part
    of it and makes ``go_string`` refuse it)."""
    tokens: list[str] = []
    i, n = 0, len(line)
    while i < n:
        c = line[i]
        if c in GO_SPACE:
            i += 1
        elif c.isspace() or not c.isprintable():
            raise AuditError(f"{where}: unexpected character {c!r}")
        elif line.startswith("//", i):
            return tokens, line[i + 2:].strip()
        elif c in GO_SPECIAL:
            tokens.append(c)
            i += 1
        elif c in "\"`":
            m = re.compile(r'"(?:[^"\\]|\\.)*"|`[^`]*`').match(line, i)
            if not m:
                raise AuditError(f"{where}: unterminated quoted string")
            tokens.append(m.group(0))
            i = m.end()
        else:
            j = i
            while j < n and not line[j].isspace() and line[j].isprintable() and line[j] not in GO_SPECIAL \
                    and not line.startswith("//", j):
                j += 1
            tokens.append(line[i:j])
            i = j
    return tokens, ""


def go_string(tok: str, where: str) -> str:
    """Go's parseString: a ``"…"`` token is unquoted; any other token must hold no quote."""
    if tok.startswith('"'):
        return go_unquote(tok, where)
    if any(q in tok for q in "\"'`"):
        raise AuditError(f"{where}: unquoted string cannot contain a quote: {tok}")
    return tok


def go_module(tok: str, where: str) -> str:
    path = go_string(tok, where)
    if not GO_MODULE.fullmatch(path) or path.startswith(("/", "-")) \
            or any(e in ("", ".", "..") for e in path.split("/")):
        raise AuditError(f"{where}: {path!r} is no module path")
    return path


def go_version(v: str, where: str) -> str:
    """Go's canonical form of a module version (module.CanonicalVersion: ``v1.2`` is ``v1.2.0``,
    build metadata dropped except ``+incompatible``); anything else is an error."""
    v = go_string(v, where)
    m = GO_SEMVER.fullmatch(v)
    if not m:
        raise AuditError(f"{where}: {v!r} is no module version")
    major, minor, patch, pre, build = m.groups()
    out = f"v{major}.{minor or 0}.{patch or 0}" + (f"-{pre}" if pre else "")
    return out + ("+incompatible" if build == "incompatible" else "")


def go_path_major(path: str, where: str) -> str:
    """Go's module.SplitPathVersion: the ``/vN`` (``.vN`` for gopkg.in) suffix of a module path."""
    if path.startswith("gopkg.in/"):
        i = len(path) - (len("-unstable") if path.endswith("-unstable") else 0)
        while i > 0 and path[i - 1].isdigit():
            i -= 1
        if i <= 1 or path[i - 1] != "v" or path[i - 2] != ".":
            raise AuditError(f"{where}: invalid module path {path!r}")
        major = path[i - 2:]
        if len(major) <= 2 or major[2] == "0" and major != ".v0":
            raise AuditError(f"{where}: invalid module path {path!r}")
        return major
    i, dot = len(path), False
    while i > 0 and (path[i - 1].isdigit() or path[i - 1] == "."):
        dot = dot or path[i - 1] == "."
        i -= 1
    if i <= 1 or i == len(path) or path[i - 1] != "v" or path[i - 2] != "/":
        return ""
    major = path[i - 2:]
    if dot or len(major) <= 2 or major[2] == "0" or major == "/v1":
        raise AuditError(f"{where}: invalid module path {path!r}")
    return major


def go_check_major(path: str, version: str, where: str) -> None:
    """Go's module.CheckPathMajor: the version's major must fit the path's suffix."""
    major = go_path_major(path, where)
    if major.startswith(".v") and major.endswith("-unstable"):
        major = major.removesuffix("-unstable")
    if version.startswith("v0.0.0-") and major == ".v1":
        return
    m = version.split(".")[0]
    if (m in ("v0", "v1") or version.endswith("+incompatible")) if not major else m == major[1:]:
        return
    raise AuditError(f"{where}: version {version} does not fit module path {path}")


def go_local(path: str) -> bool:
    """Go's rule for a directory on the right of a ``replace`` (modfile.IsDirectoryPath, all
    systems' syntaxes)."""
    return (path in (".", "..") or path.startswith(("./", ".\\", "../", "..\\", "/", "\\"))
            or bool(re.match(r"[A-Za-z]:", path)))


class GoBadPattern(Exception):
    pass


def go_get_esc(chunk: str) -> tuple[str, str]:
    if not chunk or chunk[0] in "-]":
        raise GoBadPattern
    if chunk[0] == "\\":
        chunk = chunk[1:]
        if not chunk:
            raise GoBadPattern
    r, rest = chunk[0], chunk[1:]
    if not rest:
        raise GoBadPattern
    return r, rest


def go_match_chunk(chunk: str, s: str) -> tuple[str, bool]:
    failed = False
    while chunk:
        if not failed and not s:
            failed = True
        c = chunk[0]
        if c == "[":
            r = ""
            if not failed:
                r, s = s[0], s[1:]
            chunk = chunk[1:]
            negated = chunk[:1] == "^"
            if negated:
                chunk = chunk[1:]
            match, nrange = False, 0
            while True:
                if chunk[:1] == "]" and nrange > 0:
                    chunk = chunk[1:]
                    break
                lo, chunk = go_get_esc(chunk)
                hi = lo
                if chunk[0] == "-":
                    hi, chunk = go_get_esc(chunk[1:])
                if not failed and lo <= r <= hi:
                    match = True
                nrange += 1
            if match == negated:
                failed = True
        elif c == "?":
            if not failed:
                if s[0] == "/":
                    failed = True
                s = s[1:]
            chunk = chunk[1:]
        else:
            if c == "\\":
                chunk = chunk[1:]
                if not chunk:
                    raise GoBadPattern
            if not failed:
                if chunk[0] != s[0]:
                    failed = True
                s = s[1:]
            chunk = chunk[1:]
    return ("", False) if failed else (s, True)


def go_scan_chunk(pattern: str) -> tuple[bool, str, str]:
    star = False
    while pattern[:1] == "*":
        pattern, star = pattern[1:], True
    inrange, i = False, 0
    while i < len(pattern):
        c = pattern[i]
        if c == "\\":
            if i + 1 < len(pattern):
                i += 1
        elif c == "[":
            inrange = True
        elif c == "]":
            inrange = False
        elif c == "*" and not inrange:
            break
        i += 1
    return star, pattern[:i], pattern[i:]


def go_path_match(pattern: str, name: str) -> bool:
    """Go's path.Match, ported line by line; a bad pattern matches nothing (MatchPrefixPatterns
    drops the error)."""
    try:
        while pattern:
            star, chunk, pattern = go_scan_chunk(pattern)
            if star and not chunk:
                return "/" not in name
            t, ok = go_match_chunk(chunk, name)
            if ok and (not t or pattern):
                name = t
                continue
            if star:
                found = False
                i = 0
                while i < len(name) and name[i] != "/":
                    t, ok = go_match_chunk(chunk, name[i + 1:])
                    if ok:
                        if not pattern and t:
                            i += 1
                            continue
                        name, found = t, True
                        break
                    i += 1
                if found:
                    continue
            while pattern:
                _, chunk, pattern = go_scan_chunk(pattern)
                go_match_chunk(chunk, "")
            return False
        return not name
    except GoBadPattern:
        return False


def go_private(module: str, patterns: list[str]) -> bool:
    """Go's module.MatchPrefixPatterns: each comma-separated pattern as written (a trailing ``/``
    dropped) matches the path prefix of as many elements as it has."""
    for pat in patterns:
        pat = pat.removesuffix("/")
        if not pat:
            continue
        n = pat.count("/") + 1
        elems = module.split("/")
        if len(elems) >= n and go_path_match(pat, "/".join(elems[:n])):
            return True
    return False


GO_PRIVATE_VARS = ("GOPRIVATE", "GONOPROXY", "GONOSUMDB")
GO_DEFAULT_PROXY = "https://proxy.golang.org,direct"


def go_public_origin(goproxy: str) -> bool:
    """Whether Go fetches a module that no private pattern matches through Google's public proxy
    first; only then is its path public already. The list is read as Go's proxyList reads it
    (entries trimmed, empty ones skipped, nothing after ``off`` or ``direct``, a bare host gets
    ``https://``); an entry Go would refuse makes the whole list unusable: False."""
    entries: list[str] = []
    for raw in re.split(r"[,|]", goproxy):
        url = raw.strip()
        if not url:
            continue
        if url in ("off", "direct"):
            entries.append(url)
            break
        if any(c in url for c in ".:/") and ":/" not in url and not url.startswith(("/", "\\")):
            url = "https://" + url
        if not re.fullmatch(r"(?:https?|file)://[!-~]+", url):
            return False
        entries.append(url)
    return bool(entries) and entries[0].rstrip("/") == "https://proxy.golang.org"


GO_RESERVED = re.compile(r"(?i)(con|prn|aux|nul|com[1-9]|lpt[1-9])")


def go_downloadable(path: str) -> bool:
    """Go's module.CheckPath: only such a path is ever requested from a proxy (a dot in the first
    element, lower-case first element, ``-._~`` and ASCII letters and digits, no empty, dot-only,
    leading-dot or trailing-dot element, no Windows short or reserved name)."""
    if not path or path[0] == "-" or path.endswith("/"):
        return False
    elems = path.split("/")
    first = elems[0]
    if "." not in first or not re.fullmatch(r"[-.0-9a-z]+", first):
        return False
    for e in elems:
        if (not e or e.strip(".") == "" or e[0] == "." or e[-1] == "."
                or not re.fullmatch(r"[-._~0-9A-Za-z]+", e)
                or GO_RESERVED.fullmatch(e.split(".")[0])
                or re.search(r"~[0-9]+$", e.split(".")[0])):
            return False
    return True


def go_workspace(gomod: Path) -> bool:
    """Whether a go.work can change how Go resolves this module's requirements: ``GOWORK`` names a
    file, or (``GOWORK`` empty) a go.work lies in the module's directory or above it."""
    gowork = os.environ.get("GOWORK", "")
    if gowork == "off":
        return False
    if gowork:
        return True
    return any((d / "go.work").exists() for d in Path(os.path.abspath(gomod)).parents)


def go_env_file() -> Path | None:
    """The file ``go env -w`` writes (``GOENV``, else os.UserConfigDir()/go/env)."""
    goenv = os.environ.get("GOENV", "")
    if goenv == "off":
        return None
    if goenv:
        return Path(goenv)
    if sys.platform == "darwin":
        return Path.home() / "Library/Application Support/go/env"
    if os.name == "nt":
        return Path(os.environ["APPDATA"]) / "go/env" if os.environ.get("APPDATA") else None
    xdg = os.environ.get("XDG_CONFIG_HOME", "")
    return (Path(xdg) if os.path.isabs(xdg) else Path.home() / ".config") / "go/env"


def go_private_patterns(go_bin: str | None = None) -> str:
    """The modules not to send, as comma-joined Go path patterns: GOPRIVATE, GONOPROXY and
    GONOSUMDB, or ``*`` (every module) when ``GOPROXY`` does not start with proxy.golang.org. A
    module Go fetches through the public proxy has a public path already, so Go's own view is the
    boundary. With a
    ``go`` on PATH it answers (``go env -json -changed=false``, Go 1.23+, in the caller's directory
    with the local toolchain, every variable required; any failure is an error). Without one: the
    environment, else the ``go env -w`` file (an empty value there counts), else Go's default."""
    names = GO_PRIVATE_VARS + ("GOPROXY",)
    go_bin = go_bin if go_bin is not None else shutil.which("go")
    if go_bin:
        try:
            r = subprocess.run([go_bin, "env", "-json", "-changed=false", *names], capture_output=True,
                               timeout=60, env=dict(os.environ, GOTOOLCHAIN="local"), check=False)
            data = json.loads(r.stdout) if r.returncode == 0 else None
        except (OSError, subprocess.SubprocessError, ValueError):
            data = None
        if not isinstance(data, dict) or not all(isinstance(data.get(k), str) for k in names):
            raise AuditError(f"`{go_bin} env -json -changed=false` failed (Go 1.23+ needed): GOPRIVATE unknown")
        values = data
    else:
        saved: dict[str, str] = {}
        path = go_env_file()
        if path is not None:
            try:
                is_file = stat.S_ISREG(path.stat().st_mode)
                text = path.read_bytes().decode(errors="surrogateescape") if is_file else None
            except FileNotFoundError:
                text = ""
            except OSError as exc:
                raise AuditError(f"go env file {path}: {exc}") from None
            if text is None:
                raise AuditError(f"go env file {path}: not a regular file")
            for line in text.split("\n"):
                key, sep, val = line.partition("=")
                if sep and key in names:
                    saved[key] = val
        defaults = {k: "" for k in GO_PRIVATE_VARS} | {"GOPROXY": GO_DEFAULT_PROXY}
        values = {k: os.environ.get(k) or saved.get(k, defaults[k]) for k in names}
    if not go_public_origin(values["GOPROXY"]):
        return "*"
    return ",".join(values[k] for k in GO_PRIVATE_VARS)


def parse_gomod(text: str, label: str, goprivate: str | None = None, workspace: bool = False) -> list[Package]:
    """The ``require`` lines of a go.mod (``// indirect``: group ``indirect``, else ``main``) with
    ``replace`` applied: a replacement by another module is checked under that module's path and
    version, one by a local directory is local code and never sent. A module that ``GOPRIVATE``,
    ``GONOPROXY`` or ``GONOSUMDB`` matches, one Go could not download (``go_downloadable``), and
    every module under a go.work (``workspace``: its replacements are not read) is counted as not
    checked and never sent. go.mod (Go 1.17+, tidy) lists
    every module that provides a package to the build; ``go.sum`` also holds versions that are not
    selected and is not read. Versions are canonicalized as Go does (``v1.2`` is ``v1.2.0``)."""
    if goprivate is None:
        goprivate = go_private_patterns()
    private = goprivate.split(",")  # as Go reads them: no trimming
    requires: list[tuple[str, str, str]] = []
    replaces: dict[tuple[str, str | None], tuple[str, str | None]] = {}
    block: str | None = None
    for n, raw in enumerate(text.split("\n"), 1):
        where = f"line {n}"
        tokens, comment = go_tokens(raw, where)
        if not tokens:
            continue
        if block is None:
            verb, args = tokens[0], tokens[1:]
            if verb not in GO_VERBS:
                raise AuditError(f"{where}: unknown directive {verb!r}")
            if args[:1] == ["("] and verb not in GO_BLOCK_VERBS:
                raise AuditError(f"{where}: `{verb}` takes no block")
            if args == ["("]:
                block = verb
                continue
            if args == ["(", ")"]:
                continue  # an empty block
            if "(" in args or ")" in args:
                raise AuditError(f"{where}: a block must open with `{verb} (` on a line of its own")
        elif tokens == [")"]:
            block = None
            continue
        elif "(" in tokens or ")" in tokens:
            raise AuditError(f"{where}: unexpected parenthesis in a `{block}` block")
        else:
            verb, args = block, tokens
        if verb == "require":
            if len(args) != 2:
                raise AuditError(f"{where}: require needs a module path and a version: {raw.strip()!r}")
            indirect = comment == "indirect" or comment.startswith("indirect;")
            path, version = go_module(args[0], where), go_version(args[1], where)
            go_check_major(path, version, where)
            requires.append((path, version, "indirect" if indirect else "main"))
        elif verb == "replace":
            if "=>" not in args:
                raise AuditError(f"{where}: replace without `=>`: {raw.strip()!r}")
            i = args.index("=>")
            old, new = args[:i], args[i + 1:]
            if len(old) not in (1, 2) or len(new) not in (1, 2):
                raise AuditError(f"{where}: malformed replace: {raw.strip()!r}")
            dest = go_string(new[0], where)
            if (len(new) == 1) != go_local(dest):
                raise AuditError(f"{where}: a replacement is a local path without a version or a module"
                                 f" with one: {raw.strip()!r}")
            target = (dest, None) if len(new) == 1 else (go_module(new[0], where), go_version(new[1], where))
            if target[1] is not None:
                go_check_major(target[0], target[1], where)
            source = (go_module(old[0], where), go_version(old[1], where) if len(old) == 2 else None)
            go_path_major(source[0], where)
            if source[1] is not None:
                go_check_major(source[0], source[1], where)
            replaces[source] = target
    if block is not None:
        raise AuditError(f"`{block} (` block is not closed")
    out = []
    for module, version, group in requires:
        target = replaces.get((module, version)) or replaces.get((module, None))
        if target is not None:
            module, version = target
            if version is None:
                continue  # a local directory: local code, no registry module
        withheld = workspace or not go_downloadable(module) or go_private(module, private)
        out.append(Package(label, "Go", module, version, PRIVATE if withheld else group))
    return out


PARSERS = {"uv.lock": parse_uv, "Cargo.lock": parse_cargo, "package-lock.json": parse_npm, "go.mod": parse_gomod}


def read_packages(path: Path, label: str) -> list[Package]:
    try:
        text = path.read_bytes().decode()  # no newline translation: Go keeps a bare CR inside a comment
        if path.name == "go.mod":
            return parse_gomod(text, label, workspace=go_workspace(path))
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
    """A comparison key good enough to pick the fix of PEP 440 and SemVer versions: numbers
    compare as numbers, a pre-release tag sorts before the release it precedes, a leading ``v`` and
    build metadata (a local version ``+cpu``) are ignored. Go uses ``semver_key``."""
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


def semver_key(v: str) -> tuple:
    """SemVer 2 precedence (Go): ``v`` and build metadata ignored, a pre-release sorts before its
    release, its dot-separated identifiers compare numerically when numeric and numeric before
    alphanumeric, a shorter prefix first. A Go pseudo-version is such a pre-release."""
    core, _, pre = v.removeprefix("v").partition("+")[0].partition("-")
    nums = tuple(int(n) if n.isdigit() else 0 for n in core.split("."))
    nums = (nums + (0, 0, 0))[:3]
    if not pre:
        return (nums, (1,))
    return (nums, (0,) + tuple((0, int(i), "") if i.isdigit() else (1, 0, i) for i in pre.split(".")))


def fix_key(ecosystem: str):
    """The comparison key for an ecosystem's versions (coord-watchdog ranks fixes with it too)."""
    return semver_key if ecosystem == "Go" else version_key


def fixed_version(vuln: dict, pkg: Package) -> str:
    """The fix of the range ``pkg.version`` falls in; else the lowest fix above it; else "-"."""
    want = norm_pypi(pkg.name) if pkg.ecosystem == "PyPI" else pkg.name
    key = fix_key(pkg.ecosystem)
    cur = key(pkg.version)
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
                    lo = key("0") if start in (None, "0") else key(start)
                    if matched is None and lo <= cur < key(ev["fixed"]):
                        matched = ev["fixed"]
                    start = None
    if matched:
        return matched
    above = sorted((f for f in fixes if key(f) > cur), key=key)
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
