"""lock-audit: check the registry packages of lockfiles against OSV (osv.dev).

Reads ``uv.lock`` (PyPI), ``Cargo.lock`` (crates.io), ``package-lock.json`` (npm) and ``go.mod``
(Go), sends only the name and version of packages that come from a public registry (no path, git or
workspace packages, no module replaced by a local directory, Go modules only with ``--go-public``)
to OSV's ``querybatch`` in blocks, fetches the details of the hits only, ignores withdrawn
advisories and prints one line per finding: lockfile, ecosystem, package and version, advisory id,
severity, the first fixed version and the dependency group. For the few packages whose advisories OSV
lists late or never (``GITHUB_ADVISORIES``) it also reads the ones published in their GitHub repository.

Exit 0 clean, 1 findings, 2 error (a lockfile that cannot be read, a network or API failure): an
error is never "clean", also when nothing was found. Python 3.11+ stdlib only. See README.md.
"""

from __future__ import annotations

import argparse
import datetime as dt
import fnmatch
import http.client
import json
import operator
import os
import re
import subprocess
import sys
import tomllib
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from pathlib import Path

OSV_API = "https://api.osv.dev"
# Packages (PyPI: normalized name) whose repository publishes advisories that OSV does not list: they are
# read there too. Only packages for which that is proven (README, "Advisories OSV does not have"): one
# request each.
GITHUB_ADVISORIES = {"PyPI": {
    "anyio": "agronholm/anyio",
    "django-ninja": "vitalik/django-ninja",
    "fastapi": "fastapi/fastapi",
    "mkdocs-material": "squidfunk/mkdocs-material",
    "pydantic": "pydantic/pydantic",
    "pymdown-extensions": "facelessuser/pymdown-extensions",
    "python-dotenv": "theskumar/python-dotenv",
    "python-multipart": "Kludex/python-multipart",
    "soupsieve": "facelessuser/soupsieve",
    "sqlalchemy": "sqlalchemy/sqlalchemy",
    "sqlparse": "andialbrecht/sqlparse",
    "starlette": "Kludex/starlette",
    "urllib3": "urllib3/urllib3",
    "wagtail": "wagtail/wagtail",
    "websockets": "python-websockets/websockets",
}, "npm": {
    "@asamuzakjp/css-color": "asamuzaK/cssColor",
    "@bufbuild/protobuf": "bufbuild/protobuf-es",
    "@isaacs/nonrecursive-glob-match": "isaacs/nonrecursive-glob-match",
    "@peculiar/utils": "PeculiarVentures/pvtsutils",
    "@vitejs/plugin-vue": "vitejs/vite-plugin-vue",
    "@vue/language-core": "vuejs/language-tools",
    "@vue/shared": "vuejs/core",
    "brace-expansion": "juliangruber/brace-expansion",
    "flatted": "WebReflection/flatted",
    "form-data": "form-data/form-data",
    "http2-wrapper": "szmarczak/http2-wrapper",
    "js-yaml": "nodeca/js-yaml",
    "minimatch": "isaacs/minimatch",
    "tar": "isaacs/node-tar",
    "tldts": "remusao/tldts",
    "undici": "nodejs/undici",
    "vue": "vuejs/core",
    "vue-tsc": "vuejs/language-tools",
    "ws": "websockets/ws",
}}
BATCH_SIZE = 1000  # OSV's limit per querybatch request
PRIVATE = "(not public)"  # group marker: another or an unknown registry; counted, never sent
LOCKFILES = {"uv.lock": "PyPI", "Cargo.lock": "crates.io", "package-lock.json": "npm", "go.mod": "Go"}
SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "vendor", "target", ".tox", ".nox", "dist", "build",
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
    vendored trees left out), or None for an ordinary directory."""
    try:
        # Even a broken .git link marks a checkout whose inventory must come from Git.
        (top / ".git").lstat()
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise AuditError(f"{top}: cannot identify checkout: {exc}") from None
    try:
        # An explicit git dir and no inherited GIT_* variables: git answers for this checkout or
        # fails, never for an enclosing or another one.
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        r = subprocess.run(["git", "-c", "core.fsmonitor=false", "-C", str(top), "--git-dir=.git", "--work-tree=.",
                            "ls-files", "-s", "-z"], capture_output=True, timeout=60, check=False, env=env)
    except (OSError, subprocess.SubprocessError) as exc:
        raise AuditError(f"{top}: git ls-files failed: {exc}") from None
    if r.returncode != 0:
        raise AuditError(f"{top}: git ls-files exited with status {r.returncode}")
    entries = (e.partition("\t") for e in os.fsdecode(r.stdout).split("\0") if e)
    names = sorted(name for mode, _, name in entries if not mode.startswith("160000 "))  # no submodules
    return [top / n for n in names if n.rsplit("/", 1)[-1] in LOCKFILES and "vendor" not in n.split("/")[:-1]]


def find_lockfiles(paths: list[str], exclude: list[str]) -> tuple[list[Path], list[str]]:
    """The lockfiles named or found below the given directories (sorted, excluded globs dropped)."""
    errors: list[str] = []
    found: list[Path] = []

    def excluded(path: Path) -> bool:
        return any(fnmatch.fnmatch(str(path), pat) for pat in exclude)

    def unreadable(exc: OSError) -> None:
        # Left out on purpose only when the globs would drop every lockfile in it.
        if not all(excluded(Path(exc.filename) / name) for name in LOCKFILES):
            errors.append(f"{exc.filename}: cannot read the directory: {exc.strerror}")

    for raw in paths:
        try:
            p = Path(raw).expanduser()
            if p.is_file():
                found.append(p)
                continue
            if not p.is_dir():
                raise AuditError(f"{raw}: no such file or directory")
            tracked = git_tracked(p)
        except AuditError as exc:
            errors.append(str(exc))
            continue
        except (OSError, RuntimeError) as exc:  # an inaccessible parent, an unresolvable ~user
            errors.append(f"{raw}: {exc}")
            continue
        if tracked is not None:
            found.extend(tracked)
            continue
        for root, dirs, files in os.walk(p, onerror=unreadable):
            dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
            found.extend(Path(root) / f for f in sorted(files) if f in LOCKFILES)
    out = []
    for f in found:
        if excluded(f):
            continue
        if f not in out:
            out.append(f)
    return out, errors


def norm_pypi(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def package_tables(data: dict, key: str, *, allow_missing: bool = False) -> list[dict]:
    # Both formats store packages in the only top-level array of tables.
    # Mixed spellings would otherwise discard some packages from a successful audit.
    for field, value in data.items():
        if field != key and isinstance(value, list) and any(isinstance(row, dict) for row in value):
            raise AuditError("unexpected top-level array of tables alongside package records")
    records = data.get(key, [] if allow_missing else None)
    if not isinstance(records, list) or not all(isinstance(p, dict) for p in records):
        raise AuditError(f"expected an array of {key} tables")
    return records


def required_string(record: dict, field: str) -> str:
    value = record.get(field)
    if not isinstance(value, str) or not value.strip():
        raise AuditError(f"expected a nonblank string for package field {field}")
    return value


def require_locked(locked: set[tuple[str, str | None]], deps: list[tuple[str, str | None]]) -> None:
    """A dependency without its own record means that the file lost packages.

    Only name and version count: both tools shorten the source of a dependency by rules of their own."""
    names = {name for name, _ in locked}
    for name, version in deps:
        if name not in names or version is not None and (name, version) not in locked:
            raise AuditError(f"dependency without a package record: {name} {version or ''}".rstrip())


def uv_dependencies(record: dict) -> list[tuple[str, str | None]]:
    """Name and version (if given) of every dependency the record lists."""
    lists = [record.get("dependencies", [])]
    for field in ("optional-dependencies", "dev-dependencies"):
        table = record.get(field, {})
        if not isinstance(table, dict):
            raise AuditError(f"expected a table for package field {field}")
        lists.extend(table.values())
    if not all(isinstance(deps, list) and all(isinstance(dep, dict) for dep in deps) for deps in lists):
        raise AuditError("expected arrays of dependency tables")
    found = [dep for deps in lists for dep in deps]
    if not all(isinstance(dep.get("source", {}), dict) for dep in found):
        raise AuditError("expected a uv package source table")
    return [(norm_pypi(required_string(dep, "name")), required_string(dep, "version") if "version" in dep else None)
            for dep in found]


def parse_uv(text: str, label: str) -> list[Package]:
    data = tomllib.loads(text)
    if type(data.get("version")) is not int or data["version"] != 1:
        raise AuditError("expected uv lockfile version 1")
    if "package" in data and "distribution" in data:
        raise AuditError("both package and distribution tables are present")
    key = "distribution" if "distribution" in data else "package"
    markers = ("requires-preview-features", "resolution-markers", "supported-markers", "required-markers")
    for field in markers:
        values = data.get(field, [])
        if not isinstance(values, list) or not all(isinstance(value, str) for value in values):
            raise AuditError(f"expected a list of strings for {field}")
    # Without a package array, recognize the metadata uv writes for an empty workspace.
    metadata_types = {"version": int, "revision": int, "requires-python": str, "conflicts": list,
                      "options": dict, "manifest": dict}
    allow_missing = (all(type(v) is metadata_types.get(k) for k, v in data.items() if k not in markers)
                     and bool(data.get("requires-python", "").strip()))
    pkgs = package_tables(data, key, allow_missing=allow_missing)
    by_name: dict[str, list[dict]] = {}
    for p in pkgs:
        required_string(p, "name")
        source = p.get("source")
        if not isinstance(source, dict):
            raise AuditError("expected a uv package source table")
        kinds = source.keys() & {"registry", "git", "url", "path", "directory", "editable", "virtual"}
        if len(kinds) != 1:
            raise AuditError("expected one recognized uv package source")
        required_string(source, kinds.pop())
        if "registry" in source or "version" in p:
            required_string(p, "version")
        by_name.setdefault(norm_pypi(p["name"]), []).append(p)
    require_locked({(norm_pypi(p["name"]), p.get("version")) for p in pkgs},
                   [dep for p in pkgs for dep in uv_dependencies(p)])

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
            out.append(Package(label, "PyPI", p["name"], p["version"], PRIVATE))
            continue
        g = groups.get(id(p), set())
        group = "main" if "main" in g or not roots else (",".join(sorted(g)) or "-")
        out.append(Package(label, "PyPI", p["name"], p["version"], group))
    return out


def cargo_package(record: dict, label: str) -> Package | None:
    name = required_string(record, "name")
    version = required_string(record, "version")
    if "source" not in record:
        return None  # local crate
    src = required_string(record, "source")
    kind, _, location = src.partition("+")
    if kind not in {"registry", "sparse", "git", "path", "local-registry", "directory"} or not location.strip():
        raise AuditError("expected a Cargo package source with a kind and location")
    if kind in {"registry", "sparse"}:
        return Package(label, "crates.io", name, version, "-" if src in CRATES_SOURCES else PRIVATE)
    return None


def cargo_dependencies(record: dict) -> list[tuple[str, str | None]]:
    """Name and version of each dependency (``name``, ``name version`` or ``name version (source)``)."""
    deps = record.get("dependencies", [])
    if not isinstance(deps, list) or not all(isinstance(dep, str) for dep in deps):
        raise AuditError("expected an array of strings for package field dependencies")
    found = [re.fullmatch(r"(\S+)(?: (\S+)(?: \(.*\S.*\))?)?", dep) for dep in deps]
    if not all(found):
        raise AuditError("expected dependencies as name, version and source")
    return [(m[1], m[2]) for m in found]


def parse_cargo(text: str, label: str) -> list[Package]:
    data = tomllib.loads(text)
    if "version" in data and (type(data["version"]) is not int or data["version"] not in (1, 2, 3, 4)):
        raise AuditError("unsupported Cargo lockfile version")
    root = data.get("root", {})
    if not isinstance(root, dict):
        raise AuditError("expected a Cargo root table")
    patch = data.get("patch", {})
    if not isinstance(patch, dict) or patch.keys() - {"unused"}:
        raise AuditError("expected a Cargo patch table with unused patches")
    for unused in package_tables(patch, "unused", allow_missing=True):
        # Validate the record, omit it from the resolved packages.
        cargo_package(unused, label)
        cargo_dependencies(unused)
    metadata = {"version", "patch", "metadata", "root"}
    allow_missing = (data.keys() <= metadata and isinstance(data.get("metadata", {}), dict)
                     and ("version" in data or "root" in data))
    pkgs = package_tables(data, "package", allow_missing=allow_missing)
    if "root" in data:
        pkgs = [root, *pkgs]
    out = [pkg for record in pkgs if (pkg := cargo_package(record, label)) is not None]
    require_locked({(record["name"], record["version"]) for record in pkgs},
                   [dep for record in pkgs for dep in cargo_dependencies(record)])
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
GO_BLOCK_VERBS = GO_VERBS - {"go", "toolchain"}
GO_ESCAPES = {"a": 7, "b": 8, "f": 12, "n": 10, "r": 13, "t": 9, "v": 11, "\\": 92, '"': 34}
GO_SEMVER = re.compile(r"v(0|[1-9]\d*)(?:\.(0|[1-9]\d*)(?:\.(0|[1-9]\d*)"
                       r"(?:-((?:0|[1-9]\d*|\d*[A-Za-z-][0-9A-Za-z-]*)(?:\.(?:0|[1-9]\d*|\d*[A-Za-z-][0-9A-Za-z-]*))*))?"
                       r"(?:\+([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?)?)?", re.ASCII)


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
            return tokens, line[i + 2:]
        elif line.startswith("/*", i):
            raise AuditError(f"{where}: go.mod files must use // comments, not /* */")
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
                    and not line.startswith(("//", "/*"), j):
                j += 1
            tokens.append(line[i:j])
            i = j
    return tokens, ""


def go_fields(text: str) -> list[str]:
    """Go's strings.Fields: split at unicode.IsSpace characters only (not at the ASCII separators
    U+001C..U+001F that Python's str.split also takes)."""
    return [f for f in re.split(r"[\t\n\v\f\r \x85\xa0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]+", text) if f]


def go_string(tok: str, where: str) -> str:
    """Go's parseString: a ``"…"`` token is unquoted; any other token must hold no quote."""
    if tok.startswith('"'):
        return go_unquote(tok, where)
    if any(q in tok for q in "\"'`"):
        raise AuditError(f"{where}: unquoted string cannot contain a quote: {tok}")
    return tok


def go_module(tok: str, where: str) -> str:
    return go_string(tok, where)  # whether Go could download it is go_downloadable's question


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
        while i > 0 and path[i - 1] in "0123456789":
            i -= 1
        if i <= 1 or path[i - 1] != "v" or path[i - 2] != ".":
            raise AuditError(f"{where}: invalid module path {path!r}")
        major = path[i - 2:]
        if len(major) <= 2 or major[2] == "0" and major != ".v0":
            raise AuditError(f"{where}: invalid module path {path!r}")
        return major
    i, dot = len(path), False
    while i > 0 and path[i - 1] in "0123456789.":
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


def parse_gomod(text: str, label: str, send: bool = False) -> list[Package]:
    """The ``require`` lines of a go.mod (``// indirect``: group ``indirect``, else ``main``) with
    ``replace`` applied: a replacement by another module is checked under that module's path and
    version, one by a local directory is local code and never sent. go.mod names no registry, so
    only the caller can say its modules are public: without ``send`` (``--go-public``) every
    requirement is counted as not checked and never sent. A module Go could not download
    (``go_downloadable``) and a required version the file excludes (Go builds another one) are
    withheld too. go.mod (Go 1.17+, tidy) lists every module that provides a package to the build;
    ``go.sum`` also holds versions that are not selected and is not read. Versions are
    canonicalized as Go does (``v1.2`` is ``v1.2.0``)."""
    requires: list[tuple[str, str, str]] = []
    replaces: dict[tuple[str, str | None], tuple[str, str | None]] = {}
    excludes: set[tuple[str, str]] = set()
    seen_module = False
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
        if verb == "module":
            if len(args) != 1 or seen_module:
                raise AuditError(f"{where}: one module declaration with one path: {raw.strip()!r}")
            go_string(args[0], where)
            seen_module = True
        elif verb == "require":
            if len(args) != 2:
                raise AuditError(f"{where}: require needs a module path and a version: {raw.strip()!r}")
            f = go_fields(comment)  # Go's isIndirect
            indirect = f == ["indirect"] or len(f) > 1 and f[0] == "indirect;"
            path, version = go_module(args[0], where), go_version(args[1], where)
            go_check_major(path, version, where)
            requires.append((path, version, "indirect" if indirect else "main"))
        elif verb == "exclude":
            if len(args) != 2:
                raise AuditError(f"{where}: exclude needs a module path and a version: {raw.strip()!r}")
            path, version = go_module(args[0], where), go_version(args[1], where)
            go_check_major(path, version, where)
            excludes.add((path, version))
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
    if not send:
        return [Package(label, "Go", module, version, PRIVATE) for module, version, _ in requires]
    out = []
    for module, version, group in requires:
        if (module, version) in excludes:  # Go builds another version, which this file does not name
            out.append(Package(label, "Go", module, version, PRIVATE))
            continue
        target = replaces.get((module, version)) or replaces.get((module, None))
        if target is not None:
            module, version = target
            if version is None:
                continue  # a local directory: local code, no registry module
        out.append(Package(label, "Go", module, version, group if go_downloadable(module) else PRIVATE))
    return out


PARSERS = {"uv.lock": parse_uv, "Cargo.lock": parse_cargo, "package-lock.json": parse_npm, "go.mod": parse_gomod}


def read_packages(path: Path, label: str, go_public: bool = False) -> list[Package]:
    try:
        if not path.is_file():
            raise AuditError("missing or not a regular file")
        text = path.read_bytes().decode()  # no newline translation: Go keeps a bare CR inside a comment
        if path.name == "go.mod":
            return parse_gomod(text, label, go_public)
        return PARSERS[path.name](text, label)
    except (AuditError, OSError, ValueError, KeyError, TypeError, AttributeError, tomllib.TOMLDecodeError) as exc:
        raise AuditError(f"{label}: cannot read the lockfile: {exc}") from None


# ---------------------------------------------------------------- OSV


class UrllibTransport:
    """POST/GET JSON against the OSV API, GitHub's through ``gh``. Any failure is an AuditError."""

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

    def github_advisories(self, repo: str) -> list:
        """All published advisories of a GitHub repository, every page. ``gh`` adds its own login
        (without one GitHub allows 60 requests per hour and address); the token never gets here."""
        cmd = ["gh", "api", "--hostname", "github.com", "--paginate", "--slurp",
               f"repos/{repo}/security-advisories?state=published&per_page=100"]
        env = {k: v for k, v in os.environ.items() if k not in ("GH_DEBUG", "DEBUG")}  # would log the requests
        try:
            r = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                               timeout=self.timeout, check=False, env=env)
            if r.returncode == 4:  # gh's exit code for a missing login
                raise AuditError("gh is not logged in to github.com (gh auth login)")
            if r.returncode:
                raise AuditError(f"gh api: {' '.join(r.stderr.split())[:200] or f'exit {r.returncode}'}")
            pages = json.loads(r.stdout)
        except (AuditError, OSError, subprocess.SubprocessError, ValueError) as exc:
            raise AuditError(f"GitHub advisories of {repo}: {exc}") from None
        if not isinstance(pages, list) or not all(isinstance(page, list) for page in pages):
            raise AuditError(f"GitHub advisories of {repo}: expected lists")
        return [adv for page in pages for adv in page]


def _utf8_encodable(text: str) -> bool:
    """False for strings with lone surrogates, which JSON allows but URLs and UTF-8 output cannot carry."""
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _package_label(key: tuple[str, str, str]) -> str:
    """``ecosystem name version`` for diagnostics; tolerates non-string fields from a malformed lockfile."""
    eco, name, version = key
    return f"{eco} {name} {version}"


def query_ids(transport, pkgs: list[Package], batch_size: int) -> dict[Package, list[str]]:
    """Collect advisory ids from querybatch, following new page tokens per package version.
    Raise AuditError for malformed results, vulnerability lists, advisory ids or page tokens
    and for repeated page tokens."""
    keys = sorted({(p.ecosystem, p.name, p.version) for p in pkgs})
    hits: dict[tuple[str, str, str], list[str]] = {}
    pending: list[tuple[tuple[str, str, str], str | None]] = [(k, None) for k in keys]
    seen_tokens: set[tuple[tuple[str, str, str], str]] = set()
    while pending:
        block, pending = pending[:batch_size], pending[batch_size:]
        queries = []
        for (eco, name, version), token in block:
            q = {"package": {"ecosystem": eco, "name": name}, "version": version}
            if token:
                q["page_token"] = token
            queries.append(q)
        response = transport.post("/v1/querybatch", {"queries": queries})
        results = response.get("results") if isinstance(response, dict) else None
        if not isinstance(results, list) or len(results) != len(block):
            scope = f" for {_package_label(block[0][0])}" if len(block) == 1 else ""
            raise AuditError(f"OSV querybatch: {len(block)} queries, "
                             f"{len(results) if isinstance(results, list) else 'no'} results{scope}")
        for (key, _), res in zip(block, results):
            package = _package_label(key)
            if not isinstance(res, dict):
                raise AuditError(f"OSV querybatch: expected result object for {package}")
            vulns = res.get("vulns", [])
            if not isinstance(vulns, list):
                raise AuditError(f"OSV querybatch: expected vulns list for {package}")
            for vuln in vulns:
                vid = vuln.get("id") if isinstance(vuln, dict) else None
                if not isinstance(vid, str) or not vid.strip() or not _utf8_encodable(vid):
                    raise AuditError(f"OSV querybatch: invalid advisory id for {package}")
                if vid not in hits.setdefault(key, []):
                    hits[key].append(vid)
            token = res.get("next_page_token")
            if token:
                if not isinstance(token, str):
                    raise AuditError(f"OSV querybatch: invalid page token for {package}")
                page = (key, token)
                if page in seen_tokens:
                    raise AuditError(f"OSV querybatch: repeated page token for {package}")
                seen_tokens.add(page)
                pending.append(page)
    return {p: hits[(p.ecosystem, p.name, p.version)] for p in pkgs if (p.ecosystem, p.name, p.version) in hits}


VERSION_PART = re.compile(r"\d+|[a-z]+")


PEP440 = re.compile(r"""v?(?:(?P<epoch>[0-9]+)!)?(?P<release>[0-9]+(?:\.[0-9]+)*)
    (?P<pre>[-_.]?(?P<pre_l>alpha|a|beta|b|preview|pre|c|rc)[-_.]?(?P<pre_n>[0-9]+)?)?
    (?P<post>-(?P<post_n1>[0-9]+)|[-_.]?(?P<post_l>post|rev|r)[-_.]?(?P<post_n2>[0-9]+)?)?
    (?P<dev>[-_.]?dev[-_.]?(?P<dev_n>[0-9]+)?)?
    (?:\+(?P<local>[a-z0-9]+(?:[-_.][a-z0-9]+)*))?""", re.VERBOSE | re.ASCII | re.IGNORECASE)
LOW, HIGH = (0,), (2,)  # below and above every (1, value)


def version_key(v: str) -> tuple:
    """PEP 440 order for PyPI (``packaging``'s: dev < a < b < rc < release < post, a ``+local``
    version after its public one; ``fix_key``). A version that is no PEP 440 version gets a rough
    key (numbers as numbers) that sorts below every PEP 440 one."""
    m = PEP440.fullmatch(v.strip())  # ASCII-only case folding: a non-ASCII letter never matches
    if not m:
        return (0, tuple((0, int(t)) if t.isdigit() else (-1, t) for t in VERSION_PART.findall(v.lower())))
    release = tuple(int(n) for n in m["release"].split("."))
    while len(release) > 1 and release[-1] == 0:
        release = release[:-1]
    pre_l = m["pre_l"] and m["pre_l"].lower()
    if pre_l is None:
        pre = LOW if m["post"] is None and m["dev"] is not None else HIGH
    else:
        rank = 0 if pre_l in ("a", "alpha") else 1 if pre_l in ("b", "beta") else 2
        pre = (1, rank, int(m["pre_n"] or 0))
    post = LOW if m["post"] is None else (1, int(m["post_n1"] or m["post_n2"] or 0))
    dev = HIGH if m["dev"] is None else (1, int(m["dev_n"] or 0))
    local = LOW if m["local"] is None else (1, tuple((1, int(t), "") if t.isdigit() else (0, 0, t)
                                                     for t in re.split(r"[-_.]", m["local"].lower())))
    return (1, (int(m["epoch"] or 0), release, pre, post, dev, local))


def semver_key(v: str) -> tuple:
    """SemVer 2 precedence (Go, crates.io, npm): ``v`` and build metadata ignored, a pre-release sorts before its
    release, its dot-separated identifiers compare numerically when numeric and numeric before
    alphanumeric, a shorter prefix first. A Go pseudo-version is such a pre-release."""
    core, _, pre = v.removeprefix("v").partition("+")[0].partition("-")
    nums = tuple(int(n) if n.isdigit() else 0 for n in core.split("."))
    nums = (nums + (0, 0, 0))[:3]
    if not pre:
        return (nums, (1,))
    return (nums, (0,) + tuple((0, int(i), "") if i.isdigit() else (1, 0, i) for i in pre.split(".")))


def fix_key(ecosystem: str):
    """The comparison key for an ecosystem's versions (coord-watchdog ranks fixes with it too):
    PEP 440 for PyPI, SemVer (build metadata ignored) for Go, crates.io and npm."""
    return version_key if ecosystem == "PyPI" else semver_key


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


# ---------------------------------------------------------------- advisories of a GitHub repository

_VERSION = r"v?(\d+(?:\.\d+)*(?:[-_.]?(?:alpha|beta|a|b|rc|c|dev|post)[-_.]?\d*)*)"
VERSION_TEXT = re.compile(_VERSION, re.ASCII | re.IGNORECASE)
RANGE_PART = re.compile(rf"(<=|>=|<|>|==?)?\s*{_VERSION}(?:\s*-\s*{_VERSION})?(?:\s*,\s*|\s+|$)",
                        re.ASCII | re.IGNORECASE)
# GitHub's ecosystems without "other" (PyPI is "pip", some write "pypi").
ECOSYSTEMS = {"actions", "composer", "erlang", "go", "maven", "npm", "nuget", "pip", "pub", "pypi", "rubygems", "rust",
              "swift"}
OPS = {"<": operator.lt, "<=": operator.le, ">": operator.gt, ">=": operator.ge}


def affected_ranges(text) -> list[list[tuple[str, str]]] | None:
    """The alternatives of a hand-written ``vulnerable_version_range``, each a list of bounds that
    hold together: ``>= 1.0, < 1.2`` is one (npm projects leave the comma out), ``<7.0.10, 7.1-7.4.3, 8.0``
    and ``<7.0.10 || >=7.1 <7.4.4 || 8.0`` are three. None when a part cannot be read."""
    out: list[list[tuple[str, str]]] = []
    for part in re.split(r"\|\||;", text) if isinstance(text, str) else [""]:
        # npm projects also write ">= 7.0.0 < 7.4.4" as "7.0.0 < 7.4.4" or "7.x <7.4.4".
        rest, alternatives = re.sub(r"^v?(\d+(?:\.\d+)*)(?:\.x)*\s*(?=<)", r">=\1 ", part.strip()), []
        while rest or not alternatives:
            m = RANGE_PART.match(rest)
            if not m or m[1] and m[3]:
                return None
            rest = rest[m.end():]
            op, first, last = m.groups()
            if op in (None, "=", "=="):
                alternatives.append([(">=", first), ("<=", last or first)])
            elif op[0] == "<" and alternatives and len(alternatives[-1]) == 1 and alternatives[-1][0][0][0] == ">":
                alternatives[-1].append((op, first))
            else:
                alternatives.append([(op, first)])
        out += alternatives
    return out


def github_match(entry: dict, version: str, ecosystem: str = "PyPI") -> tuple[str, bool] | None:
    """(fix, whether the range was readable) when an advisory's ``vulnerabilities`` entry covers
    ``version``, else None. A range with both ends decides alone. With one end the patched versions
    narrow it: in ``<7.0.10, <7.4.4, <8.0.1`` 7.4.5 has the fix of its own series. An unreadable
    range covers every version without a fix: a finding too many, never a silent gap."""
    key = fix_key(ecosystem)
    cur = key(version)
    text = str(entry.get("patched_versions") or "")
    patched = sorted(VERSION_TEXT.findall(text), key=key)
    if re.sub(r">=|,|;|\|\||\band\b|\bor\b|\s", "", VERSION_TEXT.sub("", text)):
        patched = []  # more than a list of versions ("> 1.2", "none for 8.1"): proves no fix

    def series(v: str) -> list[int]:
        return ([int(n) for n in re.findall(r"\d+", v)] + [0, 0])[:2]

    fixed = [p for p in patched if key(p) <= cur]

    def holds(op: str, v: str) -> bool:
        if op == "<=" and ecosystem == "npm" and re.fullmatch(r"\d+(\.\d+)?", v):  # npm: 7.4 is every 7.4.x
            return series(version)[:v.count(".") + 1] <= [int(n) for n in v.split(".")]
        return OPS[op](cur, key(v))

    def own_fix(fixes: list[str], end: str = "") -> bool:
        """One of ``fixes`` is of the version's own series. For npm (SemVer) 7.30 also has the fix of
        7.28, unless a higher 7.x is patched too or ends the range (``end``): then 7.28 may be a backport."""
        major = series(version)[0]
        return any(series(p) == series(version) for p in fixes) or (
            ecosystem == "npm" and major > 0 and any(series(p)[0] == major for p in fixes)
            and not any(series(p)[0] == major for p in [*(p for p in patched if p not in fixed), end or "0"]))

    def has_fix(fixes: list[str]) -> bool:
        """The version's own fix is among ``fixes``, or no patched version is higher."""
        return own_fix(fixes) or bool(fixes) and len(fixed) == len(patched)

    def covers(bounds: list[tuple[str, str]]) -> bool:
        if not all(holds(op, v) for op, v in bounds):
            return False
        if len(bounds) == 2:
            return True
        op, end = bounds[0]
        if op[0] == ">":  # only a fix released after the start of the range closes it
            return not has_fix([p for p in fixed if key(p) > key(end)])
        return series(end) == series(version) or not own_fix(fixed, end)

    ranges = affected_ranges(entry.get("vulnerable_version_range"))
    if has_fix(fixed) if ranges is None else not any(covers(r) for r in ranges):
        return None
    return next((p for p in patched if key(p) > cur), "-"), ranges is not None


def names_other_package(entry: dict, pkg: Package) -> bool:
    """True when a ``vulnerabilities`` entry clearly means another package than ``pkg``. The
    fields are typed by hand: without a usable ecosystem or name it is about the repository's own."""
    package = entry.get("package") or {}
    ecosystem, other = (str(package.get(k) or "").strip() for k in ("ecosystem", "name"))
    if ecosystem.lower() not in (("pip", "pypi") if pkg.ecosystem == "PyPI" else ("npm",)):
        return ecosystem.lower() in ECOSYSTEMS
    if pkg.ecosystem == "PyPI":
        return bool(re.fullmatch(r"[A-Za-z0-9._-]+", other)) and norm_pypi(other) != norm_pypi(pkg.name)
    return bool(re.fullmatch(r"(@[a-z0-9._~-]+/)?[a-z0-9._~-]+", other)) and other != pkg.name


def github_findings(advisories: list[dict], pkg: Package, known: set[str]) -> list[Finding]:
    """The advisories of ``pkg``'s repository that cover its version and that OSV did not name."""
    out = []
    for adv in advisories:
        aliases = [str(adv["cve_id"])] if adv.get("cve_id") else []
        if adv.get("withdrawn_at") or known & {adv["ghsa_id"], *aliases}:
            continue
        # An advisory without any entry gives no versions at all: unreadable, so reported.
        entries = [e for e in adv["vulnerabilities"] or [{}] if not names_other_package(e, pkg)]
        match = next(filter(None, (github_match(e, pkg.version, pkg.ecosystem) for e in entries)), None)
        if match is None:
            continue
        fix, readable = match
        level = str(adv.get("severity") or "unknown").upper()
        summary = " ".join(str(adv.get("summary") or "").split())[:200]
        out.append(Finding(pkg.lockfile, pkg.ecosystem, pkg.name, pkg.version, adv["ghsa_id"], aliases,
                           "MODERATE" if level == "MEDIUM" else level, fix, pkg.group,
                           summary if readable else f"(affected versions not readable) {summary}"))
    return out


def read_github_advisories(transport, repo: str) -> list[dict]:
    """The published advisories of ``repo``, checked for the fields the audit needs."""
    advisories = transport.github_advisories(repo)
    if not advisories:  # every listed repository has some: an empty answer is no all-clear
        raise AuditError(f"GitHub advisories of {repo}: none returned")
    for adv in advisories:
        gid = adv.get("ghsa_id") if isinstance(adv, dict) else None
        if not isinstance(gid, str) or not gid.startswith("GHSA-") or not _utf8_encodable(gid):
            raise AuditError(f"GitHub advisories of {repo}: invalid advisory id")
        entries = adv.get("vulnerabilities")
        if not isinstance(entries, list) or not all(
                isinstance(e, dict) and isinstance(e.get("package") or {}, dict) for e in entries):
            raise AuditError(f"GitHub advisories of {repo}: malformed vulnerabilities in {gid}")
    return advisories


def github_repo(pkg: Package) -> str | None:
    """The repository whose advisories are read for ``pkg`` besides OSV."""
    return GITHUB_ADVISORIES.get(pkg.ecosystem, {}).get(norm_pypi(pkg.name) if pkg.ecosystem == "PyPI" else pkg.name)


def id_order(i: str) -> tuple:
    return (0 if i.startswith("GHSA-") else 1 if i.startswith("RUSTSEC-") else 2, i)


def audit(lockfiles: list[Path], transport, batch_size: int = BATCH_SIZE,
          labels: dict[Path, str] | None = None, go_public: bool = False,
          errors: list[str] | None = None) -> tuple[list[Package], list[Finding], list[str], list[str]]:
    """Packages checked, findings (withdrawn advisories left out, aliases folded), errors and notes
    (packages of a non-public index: counted, never sent; OSV does not know them anyway). Unreadable
    lockfiles are added to ``errors``, so the caller's list keeps them when OSV fails."""
    pkgs: list[Package] = []
    errors = [] if errors is None else errors
    notes: list[str] = []
    for path in lockfiles:
        try:
            pkgs.extend(read_packages(path, (labels or {}).get(path, str(path)), go_public))
        except AuditError as exc:
            errors.append(str(exc))
    private = [p for p in pkgs if p.group == PRIVATE]
    pkgs = [p for p in pkgs if p.group != PRIVATE]
    for lockfile in sorted({p.lockfile for p in private}):
        n = sum(1 for p in private if p.lockfile == lockfile)
        notes.append(f"{lockfile}: {n} package(s) of a non-public or unknown registry not checked"
                     " (not sent to OSV)")
    hits = query_ids(transport, pkgs, batch_size) if pkgs else {}
    try:
        repos = sorted({repo for p in pkgs if (repo := github_repo(p))})
        with ThreadPoolExecutor(4) as pool:
            upstream = dict(zip(repos, pool.map(lambda repo: read_github_advisories(transport, repo), repos)))
    except AuditError as exc:
        upstream = {}
        errors.append(f"{exc}; the result lacks the advisories of the GitHub repositories")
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
            aliases = sorted(set(vuln.get("aliases") or []))
            if vuln.get("withdrawn"):
                continue  # its aliases may still be live: they are not marked seen
            seen.add(vid)
            seen.update(aliases)
            findings.append(Finding(pkg.lockfile, pkg.ecosystem, pkg.name, pkg.version, vid, aliases,
                                    severity(vuln), fixed_version(vuln, pkg), pkg.group,
                                    " ".join(str(vuln.get("summary") or "").split())[:200]))
        findings += github_findings(upstream.get(github_repo(pkg), []), pkg, seen | set(hits.get(pkg, [])))
    return pkgs, findings, errors, notes


# ---------------------------------------------------------------- allowlist


@dataclass
class Allow:
    id: str
    reason: str
    expires: dt.date
    package: str = ""
    lockfile: str = ""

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
    unknown_tables = set(data) - {"allow"}
    if unknown_tables:
        raise AuditError(f"allowlist {path}: unknown keys {sorted(unknown_tables)} (expected [[allow]])")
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
    valid = sorted((a for a in allow if a.expires >= today),
                   key=lambda a: (-a.expires.toordinal(), a.reason))
    for f in findings:
        entry = next((a for a in valid if a.covers(f)), None)
        if entry is None:
            open_.append(f)
        else:
            f.allowed = f"{entry.reason} (until {entry.expires})"
            allowed.append(f)
    for a in allow:
        if a.expires < today:
            matched = any(a.covers(f) for f in findings)
            notes.append(f"allowlist entry {a.id} expired on {a.expires}"
                         + ("" if matched else " (matches nothing; remove it)"))
    return open_, allowed, notes


# ---------------------------------------------------------------- CLI


def preview(lockfiles: list[Path], go_public: bool, as_json: bool, errors: list[str]) -> int:
    rows = []
    for path in lockfiles:
        try:
            packages = read_packages(path, str(path), go_public)
        except AuditError as exc:
            errors.append(str(exc))
            continue
        withheld = sum(pkg.group == PRIVATE for pkg in packages)
        rows.append({"path": str(path), "ecosystem": LOCKFILES[path.name],
                     "queryable": len(packages) - withheld, "withheld": withheld})

    if as_json:
        print(json.dumps({"mode": "preview", "lockfiles": rows, "errors": errors}, indent=1))
    else:
        print("lock-audit preview")
        print("lockfile\tecosystem\tqueryable\twithheld")
        for row in rows:
            print(f"{row['path']}\t{row['ecosystem']}\t{row['queryable']}\t{row['withheld']}")
        for error in errors:
            print(f"lock-audit: error: {error}", file=sys.stderr)
    return 2 if errors else 0


def main(argv: list[str] | None = None, transport=None, today: dt.date | None = None) -> int:
    ap = argparse.ArgumentParser(prog="lock-audit", description=__doc__.splitlines()[0])
    ap.add_argument("paths", nargs="+", help="lockfiles or directories to search (recursively)")
    ap.add_argument("--exclude", action="append", default=[], metavar="GLOB",
                    help="leave out lockfiles whose path matches (repeatable)")
    ap.add_argument("--allowlist", help="TOML file of [[allow]] entries (id, reason, expires)")
    ap.add_argument("--preview", action="store_true", help="show package counts per lockfile without contacting OSV")
    ap.add_argument("--json", action="store_true", help="print one JSON document")
    ap.add_argument("--go-public", action="store_true",
                    help="the go.mod files hold only public modules: send their requirements (without it they"
                         " are counted, never sent; go.mod names no registry)")
    ap.add_argument("--batch-size", type=int, default=BATCH_SIZE, help=argparse.SUPPRESS)
    ap.add_argument("--osv-url", default=os.environ.get("LOCK_AUDIT_OSV_URL", OSV_API),
                    help=argparse.SUPPRESS)
    a = ap.parse_args(argv)
    today = today or dt.date.today()
    errors: list[str] = []
    pkgs: list[Package] = []
    findings: list[Finding] = []
    lockfiles: list[Path] = []
    allowed: list[Finding] = []
    notes: list[str] = []
    try:
        try:
            allow = load_allowlist(Path(a.allowlist).expanduser()) if a.allowlist else []
        except RuntimeError as exc:  # an unresolvable ~user
            raise AuditError(f"allowlist {a.allowlist}: {exc}") from None
        lockfiles, errors = find_lockfiles(a.paths, a.exclude)
        if not lockfiles and not errors:
            raise AuditError("no lockfile found (uv.lock, Cargo.lock, package-lock.json, go.mod)")
    except AuditError as exc:
        errors.append(str(exc))
    if a.preview:
        return preview(lockfiles, a.go_public, a.json, errors)
    if lockfiles:
        try:
            transport = transport or UrllibTransport(a.osv_url)
            pkgs, findings, _, notes = audit(lockfiles, transport, max(1, a.batch_size), go_public=a.go_public,
                                             errors=errors)
            findings, allowed, expired = apply_allowlist(findings, allow, today)
            notes += expired
        except AuditError as exc:
            errors.append(str(exc))
            findings, allowed = [], []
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
