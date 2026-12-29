"""Hermetic tests: small lockfile fixtures and a fake OSV and GitHub transport (no network)."""

from __future__ import annotations

import contextlib
import datetime as dt
import io
import json
import os
import shlex
import subprocess
import sys
import tempfile
import textwrap
import unittest
from unittest.mock import patch
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import lock_audit  # noqa: E402


UV_LOCK = textwrap.dedent("""\
    version = 1
    revision = 3

    [[package]]
    name = "demo"
    version = "0.1.0"
    source = { editable = "." }
    dependencies = [
        { name = "requests" },
    ]

    [package.optional-dependencies]
    docs = [
        { name = "pymdown-extensions" },
    ]

    [package.dev-dependencies]
    dev = [
        { name = "pytest" },
        { name = "filelock" },
    ]

    [[package]]
    name = "requests"
    version = "2.31.0"
    source = { registry = "https://pypi.org/simple" }
    dependencies = [
        { name = "urllib3" },
    ]

    [[package]]
    name = "urllib3"
    version = "2.0.0"
    source = { registry = "https://pypi.org/simple" }

    [[package]]
    name = "pytest"
    version = "8.0.0"
    source = { registry = "https://pypi.org/simple" }
    dependencies = [
        { name = "urllib3" },
    ]

    [[package]]
    name = "filelock"
    version = "4.2.10"
    source = { registry = "https://pypi.org/simple" }

    [[package]]
    name = "pymdown-extensions"
    version = "10.21.3"
    source = { registry = "https://pypi.org/simple" }

    [[package]]
    name = "localpkg"
    version = "0.0.1"
    source = { path = "vendor/localpkg" }
""")

CARGO_LOCK = textwrap.dedent("""\
    version = 4

    [[package]]
    name = "agent"
    version = "0.1.0"

    [[package]]
    name = "serde_json"
    version = "1.0.154"
    source = "registry+https://github.com/rust-lang/crates.io-index"

    [[package]]
    name = "gitdep"
    version = "0.2.0"
    source = "git+https://github.com/example/gitdep#abc"
""")

NPM_LOCK = json.dumps({
    "name": "front", "lockfileVersion": 3, "requires": True,
    "packages": {
        "": {"name": "front", "version": "1.0.0"},
        "node_modules/ws": {"version": "8.0.0", "resolved": "https://registry.npmjs.org/ws/-/ws-8.0.0.tgz"},
        "node_modules/@scope/tool": {"version": "2.0.0", "dev": True,
                                     "resolved": "https://registry.npmjs.org/@scope/tool/-/tool-2.0.0.tgz"},
        "node_modules/linked": {"resolved": "../linked", "link": True},
        "node_modules/gitpkg": {"version": "1.0.0", "resolved": "git+ssh://git@github.com/x/gitpkg.git#abc"},
    },
})


def vuln(vid, name, eco, introduced="0", fixed=None, sev="HIGH", aliases=(), withdrawn=None):
    events = [{"introduced": introduced}] + ([{"fixed": fixed}] if fixed else [])
    v = {"id": vid, "aliases": list(aliases), "summary": f"{vid} in {name}",
         "database_specific": {"severity": sev},
         "affected": [{"package": {"ecosystem": eco, "name": name},
                       "ranges": [{"type": "ECOSYSTEM", "events": events}]}]}
    if withdrawn:
        v["withdrawn"] = withdrawn
    return v


class FakeOSV:
    """Answers querybatch from ``index`` ((ecosystem, name, version) -> ids) and vulns/<id> from
    ``details``; records every request."""

    def __init__(self, index, details, fail_on=None, pages=None, github=None):
        self.github = github or {}  # repository -> its published advisories
        self.repos: list[str] = []
        self.index = index
        self.details = details
        self.fail_on = fail_on
        self.pages = pages or {}
        self.batches: list[list[dict]] = []
        self.gets: list[str] = []

    def post(self, path, payload):
        assert path == "/v1/querybatch"
        if self.fail_on == "post":
            raise lock_audit.AuditError("OSV POST: connection refused")
        self.batches.append(payload["queries"])
        results = []
        for q in payload["queries"]:
            key = (q["package"]["ecosystem"], q["package"]["name"], q["version"])
            ids = self.index.get(key, [])
            if key in self.pages and "page_token" not in q:
                results.append({"vulns": [{"id": i} for i in ids[:1]], "next_page_token": "t1"})
            elif key in self.pages:
                results.append({"vulns": [{"id": i} for i in ids[1:]]})
            else:
                results.append({"vulns": [{"id": i} for i in ids]} if ids else {})
        return {"results": results}

    def get(self, path):
        if self.fail_on == "get":
            raise lock_audit.AuditError("OSV GET: timed out")
        vid = path.rsplit("/", 1)[-1]
        self.gets.append(vid)
        return self.details[vid]

    def github_advisories(self, repo):
        if self.fail_on == "github":
            raise lock_audit.AuditError("GitHub GET: HTTP Error 403: rate limit exceeded")
        self.repos.append(repo)
        # An old advisory by default: a listed repository without any is an error.
        return self.github.get(repo, [advisory("GHSA-old", "any", "< 0.0.1", "0.0.1")])


def advisory(gid, name, affected, patched, sev="medium", cve=None, eco="pip", withdrawn=None):
    """A repository advisory as GitHub's API returns it (the fields the audit reads)."""
    return {"ghsa_id": gid, "cve_id": cve, "summary": f"{gid} in {name}", "severity": sev, "state": "published",
            "withdrawn_at": withdrawn,
            "vulnerabilities": [{"package": {"ecosystem": eco, "name": name},
                                 "vulnerable_version_range": affected, "patched_versions": patched}]}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        (self.tmp / "py").mkdir()
        (self.tmp / "py" / "uv.lock").write_text(UV_LOCK)
        (self.tmp / "rs").mkdir()
        (self.tmp / "rs" / "Cargo.lock").write_text(CARGO_LOCK)
        (self.tmp / "js").mkdir()
        (self.tmp / "js" / "package-lock.json").write_text(NPM_LOCK)
        (self.tmp / "js" / "node_modules" / "x").mkdir(parents=True)
        (self.tmp / "js" / "node_modules" / "x" / "package-lock.json").write_text(NPM_LOCK)
        self.osv = FakeOSV(
            index={("PyPI", "filelock", "4.2.10"): ["GHSA-22wc-j8c9-7gxg", "PYSEC-2026-1"],
                   ("PyPI", "urllib3", "2.0.0"): ["GHSA-url3"],
                   ("PyPI", "pymdown-extensions", "10.21.3"): ["GHSA-gm37-52c6-37mw"],
                   ("crates.io", "serde_json", "1.0.154"): ["RUSTSEC-2026-0001"],
                   ("npm", "ws", "8.0.0"): ["GHSA-ws-old"],
                   ("npm", "@scope/tool", "2.0.0"): ["GHSA-tool"]},
            details={"GHSA-22wc-j8c9-7gxg": vuln("GHSA-22wc-j8c9-7gxg", "filelock", "PyPI", fixed="4.3.0",
                                                  sev="MODERATE", aliases=["PYSEC-2026-1"]),
                     "PYSEC-2026-1": vuln("PYSEC-2026-1", "filelock", "PyPI", fixed="4.3.0",
                                          aliases=["GHSA-22wc-j8c9-7gxg"]),
                     "GHSA-url3": vuln("GHSA-url3", "urllib3", "PyPI", introduced="2.0.0", fixed="2.0.7"),
                     "GHSA-gm37-52c6-37mw": vuln("GHSA-gm37-52c6-37mw", "pymdown-extensions", "PyPI",
                                                 fixed="11.0.1"),
                     "RUSTSEC-2026-0001": vuln("RUSTSEC-2026-0001", "serde_json", "crates.io",
                                               fixed="1.0.160", sev=""),
                     "GHSA-ws-old": vuln("GHSA-ws-old", "ws", "npm", fixed="8.1.0",
                                         withdrawn="2026-12-01T00:00:00Z"),
                     "GHSA-tool": vuln("GHSA-tool", "@scope/tool", "npm", fixed="2.0.1", sev="LOW")})

    def run_cli(self, *args, today=dt.date(2026, 12, 9)):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = lock_audit.main([str(a) for a in args], transport=self.osv, today=today)
        return rc, out.getvalue(), err.getvalue()


class TomlStructureTest(Base):
    def test_bad_file_fails_both_modes_and_does_not_hide_good_file(self):
        good = self.tmp / "rs" / "Cargo.lock"
        broken = self.tmp / "broken"
        broken.mkdir()
        record = '[[package]]\nname = "bad"\nversion = "1"\n'
        sources = {"uv.lock": '{ registry = "https://pypi.org/simple" }',
                   "Cargo.lock": '"registry+https://github.com/rust-lang/crates.io-index"'}
        for filename, src in sources.items():
            complete = record + f"source = {src}\n"
            cases = [complete.replace("[[package]]", "[[packages]]"), "package = {}",
                     "package = [3]", complete.replace('name = "bad"', 'name = " "'),
                     complete.replace('version = "1"', ""), complete.replace('version = "1"', "version = 1"),
                     record + "source = 7"]
            local = record + ('source = { editable = "." }\n' if filename == "uv.lock" else "")
            cases.append(local + complete.replace("[[package]]", "[[packages]]"))
            if filename == "uv.lock":
                cases.extend([record, record + "source = {}", record + "source = { registri = 'private' }",
                              record + "source = { registry = 3 }"])
            else:
                cases.extend([record + 'source = "registry+"', record + 'source = "regisry+index"'])
            for bad in cases:
                path = broken / filename
                path.write_text(("version = 1\n" if filename == "uv.lock" else "") + bad)
                for flags in ((), ("--preview",)):
                    with self.subTest(filename=filename, bad=bad, flags=flags):
                        self.osv.batches.clear()
                        rc, out, _ = self.run_cli("--json", *flags, path, good)
                        report = json.loads(out)
                        self.assertEqual(rc, 2)
                        self.assertEqual(len(report["errors"]), 1)
                        self.assertIn(str(path), report["errors"][0])
                        if flags:
                            self.assertEqual(report["lockfiles"], [{"path": str(good), "ecosystem": "crates.io",
                                                                    "queryable": 1, "withheld": 0}])
                            self.assertEqual(self.osv.batches, [])
                        else:
                            self.assertEqual(self.osv.batches, [[{"package": {"ecosystem": "crates.io",
                                                                               "name": "serde_json"},
                                                                  "version": "1.0.154"}]])
                            self.assertEqual(report["findings"][0]["lockfile"], str(good))

    def test_empty_workspaces_and_misspelled_tables(self):
        headers = {"Cargo.lock": "version = 4\n",
                   "uv.lock": "version = 1\nrevision = 5\nrequires-python = '>=3.12'\n"}
        metadata = {"Cargo.lock": ("[[patch.unused]]\nname = 'unused'\nversion = '1.0.0'\n"),
                    "uv.lock": ('supported-markers = ["sys_platform == \'linux\'"]\n'
                                '[options]\nresolution-mode = "lowest"\n[manifest.dependency-groups]\ndev = []\n')}
        malformed = {"Cargo.lock": ("[patch.unused]\nname = 'unused'\nversion = '1.0.0'\n",
                                    "[patch]\nunused = [2]\n",
                                    "[[patch.unused]]\nname = 'bad'\nversion = '1.0.0'\nsource = 7\n",
                                    "[root]\nname = 'demo'\nversion = '1.0.0'\ndependencies = ''\n"),
                     "uv.lock": ("[[supported-markers]]\nname = 'lost'\nversion = '1.0.0'\n",
                                 "resolution-markers = [2]\n")}
        for filename, header in headers.items():
            path = self.tmp / filename
            invalid = ("[[packag]]\nname = 'demo'\n", *malformed[filename])
            for extra, code in [("", 0), (metadata[filename], 0), *((bad, 2) for bad in invalid)]:
                path.write_text(header + extra)
                for flags in ((), ("--preview",)):
                    with self.subTest(filename=filename, extra=extra, flags=flags):
                        rc, out, _ = self.run_cli("--json", *flags, path)
                        self.assertEqual(rc, code)
                        self.assertEqual(bool(json.loads(out)["errors"]), bool(code))
                        self.assertEqual(self.osv.batches, [])

    def test_broken_dependencies_of_local_records(self):
        crate = 'name = "demo"\nversion = "1.0.0"\n'
        uv = 'version = 1\n[[package]]\nname = "demo"\nsource = { editable = "." }\n'
        cases = [("uv.lock", uv + extra) for extra in
                 ("dependencies = {}", "dependencies = ['lost']", "dependencies = [{ name = 'lost' }]",
                  "dependencies = [{ nam = 'demo' }]", "dependencies = [{ name = 'demo', version = '2' }]",
                  "dependencies = [{ name = 'demo', version = [2] }]", "dependencies = [{ name = 'demo', source = 7 }]",
                  "optional-dependencies = []",
                  "dev-dependencies = { dev = {} }",
                  "dev-dependencies = { dev = [{ name = 'lost' }] }")]
        cases += [("Cargo.lock", "[[package]]\n" + crate + extra) for extra in
                  ("dependencies = {}", "dependencies = [2]", "dependencies = ['lost 1.0.0']",
                   "dependencies = ['demo 2.0.0']", "dependencies = ['demo 1.0.0 nonsense']",
                   "dependencies = ['demo 1.0.0 ( )']",
                   "[[patch.unused]]\n" + crate + "dependencies = 7")]
        cases += [("Cargo.lock", extra + "[root]\n" + crate + "dependencies = ['lost 1.0.0']")
                  for extra in ("", "package = []\n")]
        for filename, contents in cases:
            path = self.tmp / filename
            path.write_text(contents)
            for flags in ((), ("--preview",)):
                with self.subTest(contents=contents, flags=flags):
                    rc, out, _ = self.run_cli("--json", *flags, path)
                    self.assertEqual(rc, 2)
                    self.assertEqual(len(json.loads(out)["errors"]), 1)
                    self.assertEqual(self.osv.batches, [])

    def test_dependencies_name_one_of_several_records(self):
        git = "git+https://example.org/lib"
        crate = '[[package]]\nname = "{}"\nversion = "{}"\n{}'
        cargo = (crate.format("lib", "1.0.0", "") + crate.format("lib", "2.0.0", "")
                 + crate.format("lib", "2.0.0", f'source = "{git}?branch=master#abc"\n')
                 + crate.format("demo", "1.0.0", f'dependencies = ["lib 1.0.0", "lib 2.0.0 ({git})",'
                                f' "lib 2.0.0 ({git}?rev=:/a commit)"]\n'))
        self.assertEqual(lock_audit.parse_cargo(cargo, "Cargo.lock"), [])
        record = '[[package]]\nname = "lib"\nversion = "{}"\nsource = {{ path = "lib-{}" }}\n'
        uv = ('version = 1\n' + record.format(1, 1) + record.format(2, 2)
              + '[[package]]\nname = "demo"\nsource = { editable = "." }\n'
              'dependencies = [{ name = "Lib", version = "2", source = { path = "lib-2" } }]\n')
        self.assertEqual(lock_audit.parse_uv(uv, "uv.lock"), [])

    def test_local_and_historical_records(self):
        local = 'name = "demo"\nversion = "1.0.0"\n'
        cases = [("uv.lock", "version = 1\n[[distribution]]\nname = 'demo'\nsource = { editable = '.' }"),
                 ("Cargo.lock", "[root]\n" + local),
                 ("Cargo.lock", "[[package]]\n" + local)]
        for filename, contents in cases:
            path = self.tmp / filename
            path.write_text(contents)
            for flags in ((), ("--preview",)):
                with self.subTest(contents=contents, flags=flags):
                    rc, out, _ = self.run_cli("--json", *flags, path)
                    self.assertEqual(rc, 0)
                    self.assertEqual(json.loads(out)["errors"], [])
                    self.assertEqual(self.osv.batches, [])
        self.assertEqual(lock_audit.parse_uv(UV_LOCK, "uv.lock"),
                         lock_audit.parse_uv(UV_LOCK.replace("[[package]]", "[[distribution]]")
                                             .replace("[package.", "[distribution."), "uv.lock"))


class PreviewTest(Base):
    def setUp(self):
        super().setUp()
        class Offline:
            def post(self, path, payload):
                raise AssertionError("unexpected OSV POST")

            def get(self, path):
                raise AssertionError("unexpected OSV GET")

        self.osv = Offline()

    def test_preview_two_checkouts(self):
        py, rs = self.tmp / "py", self.tmp / "rs"
        (rs / "uv.lock").write_text(UV_LOCK)  # same packages in another checkout
        (rs / "go.mod").write_text("module example.org/app\nrequire example.org/lib v1.2.0\n")
        for repo in [py, rs]:
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
        (py / "go.mod").write_text("untracked copy")
        for flags, queryable, withheld in [((), 0, 1), (("--go-public",), 1, 0)]:
            with self.subTest(flags=flags):
                rc, out, err = self.run_cli("--preview", "--json", *flags, "--exclude", "*/Cargo.lock",
                                            py, rs, py / "uv.lock")
                self.assertEqual((rc, err), (0, ""))
                report = json.loads(out)
                self.assertEqual(report["mode"], "preview")
                self.assertEqual(report["errors"], [])
                self.assertEqual(report["lockfiles"], [
                    {"path": str(py / "uv.lock"), "ecosystem": "PyPI", "queryable": 5, "withheld": 0},
                    {"path": str(rs / "go.mod"), "ecosystem": "Go", "queryable": queryable, "withheld": withheld},
                    {"path": str(rs / "uv.lock"), "ecosystem": "PyPI", "queryable": 5, "withheld": 0},
                ])

    def test_preview_text(self):
        path = self.tmp / "js" / "package-lock.json"
        rc, out, err = self.run_cli("--preview", path)
        self.assertEqual((rc, err), (0, ""))
        self.assertIn("preview", out)
        self.assertIn(f"{path}\tnpm\t2\t0", out)
        self.assertIn("queryable\twithheld", out)

    def test_preview_empty_selection(self):
        rc, out, err = self.run_cli("--preview", "--json", self.tmp, "--exclude", "*")
        self.assertEqual((rc, err), (2, ""))
        report = json.loads(out)
        self.assertEqual(report["mode"], "preview")
        self.assertEqual(report["lockfiles"], [])
        self.assertIn("no lockfile found", report["errors"][0])

    def test_preview_invalid_allowlist_stops_before_file_selection(self):
        allowlist = self.tmp / "invalid.toml"
        allowlist.write_text("[[allow")
        rc, out, err = self.run_cli("--preview", "--json", "--allowlist", allowlist, self.tmp / "py")
        self.assertEqual((rc, err), (2, ""))
        report = json.loads(out)
        self.assertEqual(report["mode"], "preview")
        self.assertEqual(report["lockfiles"], [])
        self.assertIn(str(allowlist), report["errors"][0])

    def test_preview_does_not_run_git_fsmonitor(self):
        repo, marker = self.tmp / "py", self.tmp / "fsmonitor-ran"
        hook = self.tmp / "hook.sh"
        hook.write_text(f"#!/bin/sh\ntouch {shlex.quote(str(marker))}\nexit 1\n")
        hook.chmod(0o755)
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
        subprocess.run(["git", "-C", str(repo), "config", "core.fsmonitor", str(hook)], check=True)
        rc, out, err = self.run_cli("--preview", "--json", repo)
        self.assertEqual((rc, err), (0, ""))
        self.assertEqual(json.loads(out)["lockfiles"][0]["path"], str(repo / "uv.lock"))
        self.assertFalse(marker.exists())

    def test_preview_rejects_misspelled_allowlist_table(self):
        allowlist = self.tmp / "typo.toml"
        allowlist.write_text('[[allows]]\nid = "X"\nreason = "r"\nexpires = 2099-01-01\n')
        rc, out, err = self.run_cli("--preview", "--json", "--allowlist", allowlist, self.tmp / "py")
        self.assertEqual((rc, err), (2, ""))
        report = json.loads(out)
        self.assertEqual(report["lockfiles"], [])
        self.assertIn("unknown keys ['allows']", report["errors"][0])

    def test_preview_unresolvable_home_in_allowlist_path(self):
        rc, out, err = self.run_cli("--preview", "--json", "--allowlist", "~no-such-user-x10/a.toml",
                                    self.tmp / "py")
        self.assertEqual((rc, err), (2, ""))
        report = json.loads(out)
        self.assertEqual(report["lockfiles"], [])
        self.assertIn("~no-such-user-x10/a.toml", report["errors"][0])

    def test_preview_bad_lockfile_keeps_readable_files(self):
        path = self.tmp / "py" / "uv.lock"
        path.write_bytes(b"\xff")
        rc, out, err = self.run_cli("--preview", path, self.tmp / "rs")
        self.assertEqual(rc, 2)
        self.assertIn(f"{path}: cannot read", err)
        self.assertIn("preview", out)
        self.assertIn("Cargo.lock\tcrates.io\t1\t0", out)


class InventoryTest(Base):
    def setUp(self):
        super().setUp()
        self.repo = self.tmp / "py"
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)
        subprocess.run(["git", "-C", str(self.repo), "add", "uv.lock"], check=True)

    def test_failed_inventory_keeps_only_independent_inputs(self):
        (self.repo / "package-lock.json").write_text(NPM_LOCK)
        ordinary = self.tmp / "rs"
        failure = subprocess.CompletedProcess(["git"], 128, stdout=b"", stderr=b"")
        for flags in [("--preview",), ()]:
            with self.subTest(flags=flags), patch.object(subprocess, "run", return_value=failure) as git:
                rc, out, _ = self.run_cli(*flags, "--json", self.repo, ordinary)
                git.assert_called_once()
                self.assertEqual(rc, 2)
                report = json.loads(out)
                self.assertEqual(len(report["errors"]), 1)
                self.assertIn(str(self.repo), report["errors"][0])
                self.assertIn("128", report["errors"][0])
                if flags:
                    self.assertEqual([row["path"] for row in report["lockfiles"]], [str(ordinary / "Cargo.lock")])
                    self.assertFalse(self.osv.batches)
                else:
                    self.assertEqual(report["lockfiles"], [str(ordinary / "Cargo.lock")])
                    self.assertEqual([q["package"]["name"] for batch in self.osv.batches for q in batch],
                                     ["serde_json"])
                    self.assertEqual(report["findings"][0]["package"], "serde_json")

    def test_missing_indexed_file_can_be_excluded(self):
        missing = self.repo / "uv.lock"
        missing.unlink()
        (self.repo / "Cargo.lock").write_text(CARGO_LOCK)
        subprocess.run(["git", "-C", str(self.repo), "add", "Cargo.lock"], check=True)
        for flags in [("--preview",), ()]:
            with self.subTest(flags=flags):
                rc, out, _ = self.run_cli(*flags, "--json", self.repo)
                self.assertEqual(rc, 2)
                report = json.loads(out)
                self.assertIn(str(missing), report["errors"][0])
                if flags:
                    self.assertEqual(report["lockfiles"][0]["queryable"], 1)
                else:
                    self.assertEqual(report["findings"][0]["package"], "serde_json")
                rc, out, _ = self.run_cli(*flags, "--json", "--exclude", "*/uv.lock", self.repo)
                self.assertEqual(rc, 0 if flags else 1)
                self.assertEqual(json.loads(out)["errors"], [])


    def test_broken_checkout_is_not_answered_by_an_enclosing_one(self):
        nested = self.repo / "outer:checkout" / "nested"
        (nested / ".git").mkdir(parents=True)  # no repository: git would walk up to self.repo
        for env in ({}, {"GIT_DIR": str(self.repo / ".git")}):
            with self.subTest(env=env), patch.dict(os.environ, env):
                rc, out, _ = self.run_cli("--preview", "--json", nested, self.tmp / "rs")
                self.assertEqual(rc, 2)
                self.assertEqual(len(json.loads(out)["lockfiles"]), 1)
                self.assertIn(str(nested), json.loads(out)["errors"][0])

    def test_linked_worktree_lists_its_own_index(self):
        git = ["git", "-C", str(self.repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
        subprocess.run([*git, "commit", "-qm", "x"], check=True)
        linked = self.tmp / "linked"  # its .git is a file
        subprocess.run([*git, "worktree", "add", "-q", str(linked)], check=True)
        self.assertEqual(lock_audit.find_lockfiles([str(linked)], []), ([linked / "uv.lock"], []))

    @unittest.skipIf(os.geteuid() == 0, "root reads every directory")
    def test_unreadable_directory_is_reported_unless_excluded(self):
        locked = self.tmp / "rs" / "locked"
        locked.mkdir(mode=0)
        self.addCleanup(locked.chmod, 0o700)
        found, errors = lock_audit.find_lockfiles([str(self.tmp / "rs")], [])
        self.assertEqual(found, [self.tmp / "rs" / "Cargo.lock"])
        self.assertEqual(len(errors), 1)
        self.assertIn(str(locked), errors[0])
        for pattern, reported in [("*/locked/*", 0), ("*/locked/", 1), ("*/locked/uv.lock", 1)]:
            with self.subTest(pattern=pattern):
                self.assertEqual(len(lock_audit.find_lockfiles([str(self.tmp / "rs")], [pattern])[1]), reported)
        with contextlib.chdir(self.tmp / "rs"):  # relative: the same paths as for lockfiles
            self.assertEqual(lock_audit.find_lockfiles(["."], ["locked/*"]), ([Path("Cargo.lock")], []))

    def test_submodule_named_like_a_lockfile_is_no_lockfile(self):
        subprocess.run(["git", "-C", str(self.repo), "update-index", "--add", "--cacheinfo",
                        "160000," + "1" * 40 + ",Cargo.lock"], check=True)
        self.assertEqual(lock_audit.find_lockfiles([str(self.repo)], []), ([self.repo / "uv.lock"], []))

    def test_missing_lockfile_stays_reported_when_osv_fails(self):
        (self.repo / "uv.lock").unlink()
        self.osv.fail_on = "post"
        rc, out, _ = self.run_cli("--json", self.repo, self.tmp / "rs")
        self.assertEqual(rc, 2)
        missing, network = json.loads(out)["errors"]
        self.assertIn(str(self.repo / "uv.lock"), missing)
        self.assertIn("OSV POST", network)

    def test_inaccessible_input_does_not_stop_the_others(self):
        is_file = Path.is_file

        def denied(path, *args, **kwargs):
            if path.name == "locked":
                raise PermissionError(13, "Permission denied")
            return is_file(path, *args, **kwargs)

        with patch.object(Path, "is_file", denied):
            rc, out, _ = self.run_cli("--preview", "--json", self.tmp / "locked", self.tmp / "rs")
        self.assertEqual(rc, 2)
        self.assertEqual(len(json.loads(out)["lockfiles"]), 1)
        self.assertIn("locked", json.loads(out)["errors"][0])


class ParseTest(Base):
    def test_uv_registry_packages_and_groups(self):
        pkgs = lock_audit.parse_uv(UV_LOCK, "uv.lock")
        got = {p.name: p.group for p in pkgs}
        self.assertEqual({"requests": "main", "urllib3": "main", "pytest": "dev", "filelock": "dev",
                          "pymdown-extensions": "extra:docs"}, got)  # no root, no path package

    def test_cargo_only_registry(self):
        self.assertEqual(["serde_json"], [p.name for p in lock_audit.parse_cargo(CARGO_LOCK, "c")])

    def test_npm_registry_scoped_and_dev(self):
        pkgs = lock_audit.parse_npm(NPM_LOCK, "p")
        self.assertEqual({("ws", "main"), ("@scope/tool", "dev")}, {(p.name, p.group) for p in pkgs})

    def test_lockfiles_found_outside_skipped_dirs(self):
        found, errors = lock_audit.find_lockfiles([str(self.tmp)], [])
        self.assertEqual(errors, [])
        self.assertEqual(3, len(found))
        self.assertFalse(any("node_modules" in str(p) for p in found))
        found, errors = lock_audit.find_lockfiles([str(self.tmp)], ["*/rs/*"])
        self.assertEqual(errors, [])
        self.assertEqual(2, len(found))

    def test_git_checkout_reports_tracked_lockfiles_only(self):
        import subprocess
        repo = self.tmp / "repo"
        (repo / "sub").mkdir(parents=True)
        (repo / "uv.lock").write_text(UV_LOCK)
        (repo / "sub" / "Cargo.lock").write_text(CARGO_LOCK)
        (repo / "copy").mkdir()
        (repo / "copy" / "uv.lock").write_text(UV_LOCK)  # an untracked nested copy
        git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
        subprocess.run(git[:3] + ["init", "-q"], check=True)
        subprocess.run(git + ["add", "uv.lock", "sub/Cargo.lock"], check=True)
        found, errors = lock_audit.find_lockfiles([str(repo)], [])
        self.assertEqual(errors, [])
        self.assertEqual([repo / "sub" / "Cargo.lock", repo / "uv.lock"], found)

    def test_version_order_and_fix(self):
        k = lock_audit.version_key
        self.assertLess(k("4.2.10"), k("4.3.0"))
        self.assertLess(k("4.2.9"), k("4.2.10"))
        self.assertLess(k("1.0.0-rc.1"), k("1.0.0"))
        self.assertLess(k("2.0rc1"), k("2.0"))
        self.assertLess(k("1.0"), k("1.0.post1"))
        order = ["1.0.dev1", "1.0a1.dev1", "1.0a1", "1.0b1", "1.0rc1", "1.0", "1.0+local", "1.0.post1.dev1",
                 "1.0.post1", "1.0.1", "1!0.1"]  # PEP 440, as packaging orders them
        self.assertEqual(order, sorted(reversed(order), key=k))
        self.assertLess(k("9+\u212a"), k("2"))  # Kelvin sign: no PEP 440 version, below every valid one
        self.assertEqual(k("1.0RC1+Ab"), k("1.0rc1+ab"))
        v = {"affected": [{"package": {"ecosystem": "PyPI", "name": "x"}, "ranges": [
            {"type": "ECOSYSTEM", "events": [{"introduced": "0"}, {"fixed": "1.0a1"}]}]}]}
        self.assertEqual("1.0a1", lock_audit.fixed_version(v, lock_audit.Package("l", "PyPI", "x", "1.0.dev1", "main")))
        self.assertLess(k("2.0+cu121"), k("2.0+cu124"))  # PEP 440 local versions keep their order
        self.assertLess(k("2.0"), k("2.0+cu121"))
        self.assertLess(k("2.0+cu121"), k("2.0.1"))
        self.assertLess(k("1.0+abc.5"), k("1.0+abc.10"))
        self.assertLess(k("1.0+abc"), k("1.0+5"))
        v = {"affected": [{"package": {"ecosystem": "PyPI", "name": "torch"}, "ranges": [
            {"type": "ECOSYSTEM", "events": [{"introduced": "0"}, {"fixed": "2.0"},
                                             {"introduced": "2.0+cu121"}, {"fixed": "2.1"}]}]}]}
        torch = lock_audit.Package("l", "PyPI", "torch", "2.0+cu121", "main")
        self.assertEqual("2.1", lock_audit.fixed_version(v, torch))
        for eco in ("crates.io", "npm"):  # SemVer: build metadata has no precedence
            v = {"affected": [{"package": {"ecosystem": eco, "name": "x"}, "ranges": [
                {"type": "SEMVER", "events": [{"introduced": "0"}, {"fixed": "1.2.3+build.2"},
                                              {"introduced": "1.2.3+build.3"}, {"fixed": "1.2.4"}]}]}]}
            self.assertEqual("1.2.4", lock_audit.fixed_version(v, lock_audit.Package("l", eco, "x", "1.2.3", "-")), eco)
        self.assertEqual(k("1.0"), k("1.0.0"))
        v = {"affected": [{"package": {"ecosystem": "PyPI", "name": "Foo_Bar"}, "ranges": [
            {"type": "ECOSYSTEM", "events": [{"introduced": "0"}, {"fixed": "1.2.3"},
                                             {"introduced": "2.0"}, {"fixed": "2.0.5"}]}]}]}
        pkg = lock_audit.Package("l", "PyPI", "foo-bar", "2.0.1", "main")
        self.assertEqual("2.0.5", lock_audit.fixed_version(v, pkg))
        pkg = lock_audit.Package("l", "PyPI", "foo-bar", "1.0", "main")
        self.assertEqual("1.2.3", lock_audit.fixed_version(v, pkg))


class AuditTest(Base):
    def test_fixture_findings_exactly(self):
        rc, out, err = self.run_cli(self.tmp, "--json")
        self.assertEqual(1, rc, err)
        data = json.loads(out)
        got = sorted((Path(f["lockfile"]).name, f["package"], f["id"], f["severity"], f["fixed"], f["group"])
                     for f in data["findings"])
        self.assertEqual(sorted([
            ("uv.lock", "filelock", "GHSA-22wc-j8c9-7gxg", "MODERATE", "4.3.0", "dev"),  # PYSEC alias folded
            ("uv.lock", "urllib3", "GHSA-url3", "HIGH", "2.0.7", "main"),
            ("uv.lock", "pymdown-extensions", "GHSA-gm37-52c6-37mw", "HIGH", "11.0.1", "extra:docs"),
            ("Cargo.lock", "serde_json", "RUSTSEC-2026-0001", "UNKNOWN", "1.0.160", "-"),
            ("package-lock.json", "@scope/tool", "GHSA-tool", "LOW", "2.0.1", "dev"),
        ]), got)  # the withdrawn ws advisory is not there
        self.assertEqual([], data["errors"])
        self.assertNotIn("PYSEC-2026-1", self.osv.gets)  # details only once per advisory, alias skipped
        self.assertEqual(len(set(self.osv.gets)), len(self.osv.gets))

    def test_text_lines(self):
        rc, out, _ = self.run_cli(self.tmp / "py" / "uv.lock")
        self.assertEqual(1, rc)
        self.assertIn("\tPyPI\tfilelock 4.2.10\tGHSA-22wc-j8c9-7gxg\tMODERATE\tfix 4.3.0\tdev", out)
        self.assertEqual(3, len(out.splitlines()))

    def test_more_than_one_block(self):
        rc, out, _ = self.run_cli(self.tmp, "--json", "--batch-size", "2")
        self.assertEqual(1, rc)
        self.assertGreater(len(self.osv.batches), 2)
        self.assertTrue(all(len(b) <= 2 for b in self.osv.batches))
        self.assertEqual(5, len(json.loads(out)["findings"]))

    def test_two_packages_can_share_a_page_token(self):
        for name, version in (("filelock", "4.2.10"), ("urllib3", "2.0.0")):
            key = ("PyPI", name, version)
            second = f"GHSA-second-{name}"
            self.osv.pages[key] = True
            self.osv.index[key] = [self.osv.index[key][0], second]
            self.osv.details[second] = vuln(second, name, "PyPI")
        rc, out, err = self.run_cli(self.tmp / "py", "--json")
        self.assertEqual(1, rc, err)
        findings = json.loads(out)["findings"]
        for key in self.osv.pages:
            self.assertEqual(set(self.osv.index[key]), {f["id"] for f in findings if f["package"] == key[1]})

    def test_page_token_cycles_are_incomplete_audits(self):
        for tokens in (("a", "a"), ("a", "b", "c", "a")):
            with self.subTest(tokens=tokens):
                replies = [{"results": [{"next_page_token": token}]} for token in tokens]
                with patch.object(self.osv, "post", side_effect=replies) as post:
                    rc, out, err = self.run_cli(self.tmp / "rs", "--json")
                self.assertEqual(len(tokens), post.call_count)
                self.assertEqual(2, rc, err)
                data = json.loads(out)
                self.assertEqual([], data["findings"])
                self.assertIn("serde_json", data["errors"][0])
                self.assertIn("repeated page token", data["errors"][0])

    def test_querybatch_response_must_be_an_object(self):
        with patch.object(self.osv, "post", return_value=None):
            rc, out, _ = self.run_cli(self.tmp / "rs", "--json")
        self.assertEqual(2, rc)
        error = json.loads(out)["errors"][0]
        self.assertIn("1 queries, no results", error)
        self.assertIn("crates.io serde_json 1.0.154", error)

    def test_malformed_response_with_non_string_package_name_is_an_error(self):
        lock = {"lockfileVersion": 3, "packages": {"node_modules/odd": {
            "name": 5, "version": "1.0.0", "resolved": "https://registry.npmjs.org/odd/-/odd-1.0.0.tgz"}}}
        (self.tmp / "odd").mkdir()
        (self.tmp / "odd" / "package-lock.json").write_text(json.dumps(lock))
        with patch.object(self.osv, "post", return_value={"results": []}):
            rc, out, _ = self.run_cli(self.tmp / "odd", "--json")
        self.assertEqual(2, rc)
        self.assertIn("npm 5 1.0.0", json.loads(out)["errors"][0])

    def test_invalid_result_identifies_the_package(self):
        for row in (None, [], {"vulns": None}, {"vulns": {}}, {"vulns": "x"},
                    {"vulns": [None]}, {"vulns": [{}]}, {"vulns": [{"id": 7}]},
                    {"vulns": [{"id": ""}]}, {"vulns": [{"id": "  "}]},
                    {"vulns": [{"id": "GHSA-\ud800"}]}):
            with self.subTest(row=row), patch.object(self.osv, "post", return_value={"results": [row]}):
                rc, out, _ = self.run_cli(self.tmp / "rs", "--json")
                self.assertEqual(2, rc)
                report = json.loads(out)
                self.assertIn("crates.io serde_json 1.0.154", report["errors"][0])
                self.assertEqual([], report["findings"])

    def test_empty_result_forms_are_clean(self):
        for row in ({}, {"vulns": []}):
            with self.subTest(row=row), patch.object(self.osv, "post", return_value={"results": [row]}):
                rc, out, _ = self.run_cli(self.tmp / "rs", "--json")
                self.assertEqual(0, rc)
                self.assertEqual([], json.loads(out)["errors"])

    def test_mixed_batch_reports_invalid_package_on_stderr(self):
        rows = [{"vulns": [{"id": "GHSA-tool"}]}, None]
        with patch.object(self.osv, "post", return_value={"results": rows}):
            rc, out, err = self.run_cli(self.tmp / "js")
        self.assertEqual((2, ""), (rc, out))
        self.assertIn("npm ws 8.0.0", err)

    def test_invalid_later_page_discards_earlier_hit(self):
        replies = [{"results": [{"vulns": [{"id": "RUSTSEC-2026-0001"}], "next_page_token": "next"}]},
                   {"results": [{"vulns": [{}]}]}]
        with patch.object(self.osv, "post", side_effect=replies):
            rc, out, _ = self.run_cli(self.tmp / "rs", "--json")
        self.assertEqual(2, rc)
        report = json.loads(out)
        self.assertEqual([], report["findings"])
        self.assertIn("crates.io serde_json 1.0.154", report["errors"][0])

    def test_invalid_page_token_is_an_api_error(self):
        reply = {"results": [{"next_page_token": ["invalid"]}]}
        with patch.object(self.osv, "post", side_effect=[reply]):
            rc, out, err = self.run_cli(self.tmp / "rs", "--json")
        self.assertEqual(2, rc, err)
        self.assertIn("invalid page token", json.loads(out)["errors"][0])

    def test_clean_is_zero(self):
        self.osv.index = {}
        rc, out, err = self.run_cli(self.tmp)
        self.assertEqual((0, ""), (rc, out), err)

    def test_network_error_is_two_never_clean(self):
        for where in ("post", "get"):
            self.osv.fail_on = where
            rc, out, err = self.run_cli(self.tmp, "--json")
            self.assertEqual(2, rc, where)
            data = json.loads(out)
            self.assertEqual([], data["findings"])
            self.assertTrue(data["errors"])
        self.osv.index = {}
        self.osv.fail_on = "post"
        rc, _, err = self.run_cli(self.tmp)
        self.assertEqual(2, rc)
        self.assertIn("INCOMPLETE", err)

    def test_unreadable_lockfile_is_two(self):
        (self.tmp / "py" / "uv.lock").write_text("not = [toml")
        rc, out, _err = self.run_cli(self.tmp, "--json")
        self.assertEqual(2, rc)
        data = json.loads(out)
        self.assertEqual(1, len(data["errors"]))
        self.assertTrue(data["findings"])  # the other lockfiles were still checked

    def test_no_lockfile_is_two(self):
        empty = self.tmp / "empty"
        empty.mkdir()
        self.assertEqual(2, self.run_cli(empty)[0])


class ReviewRoundOneTest(Base):
    def test_non_public_sources_are_never_sent(self):
        pin = 'name = "urllib3"\nversion = "2.0.0"\nsource = { registry = "https://'
        uv = UV_LOCK.replace(pin + 'pypi.org/simple" }', pin + 'pypi.corp.example/simple" }')
        self.assertNotEqual(uv, UV_LOCK)
        (self.tmp / "py" / "uv.lock").write_text(uv)
        (self.tmp / "rs" / "Cargo.lock").write_text(CARGO_LOCK.replace(
            "registry+https://github.com/rust-lang/crates.io-index", "sparse+https://cargo.corp.example/"))
        lock = json.loads(NPM_LOCK)
        lock["packages"]["node_modules/ws"]["resolved"] = "https://npm.corp.example/ws/-/ws-8.0.0.tgz"
        (self.tmp / "js" / "package-lock.json").write_text(json.dumps(lock))
        _rc, out, _err = self.run_cli(self.tmp, "--json")
        sent = {q["package"]["name"] for b in self.osv.batches for q in b}
        self.assertFalse({"urllib3", "serde_json", "ws"} & sent, sent)
        self.assertIn("filelock", sent)
        notes = json.loads(out)["notes"]
        self.assertEqual(3, len(notes), notes)
        self.assertTrue(all("non-public or unknown registry not checked" in n for n in notes))

    def test_withdrawn_advisory_does_not_hide_a_live_alias(self):
        self.osv.details["GHSA-22wc-j8c9-7gxg"]["withdrawn"] = "2026-12-05T00:00:00Z"
        _rc, out, _ = self.run_cli(self.tmp / "py", "--json")
        ids = {f["id"] for f in json.loads(out)["findings"] if f["package"] == "filelock"}
        self.assertEqual({"PYSEC-2026-1"}, ids)

    def test_npm_unknown_origin_workspaces_and_dev_optional(self):
        lock = json.loads(NPM_LOCK)
        del lock["packages"]["node_modules/ws"]["resolved"]  # omit-lockfile-registry-resolved: origin unknown
        tool = lock["packages"]["node_modules/@scope/tool"]
        del tool["dev"]
        tool["devOptional"] = True  # also optional below a runtime package
        lock["packages"]["node_modules/@example/internal"] = {"resolved": "packages/internal", "link": True}
        lock["packages"]["packages/internal"] = {"name": "@example/internal", "version": "1.0.0"}
        lock["packages"]["packages/team-node_modules/x"] = {"name": "x", "version": "1.0.0"}
        lock["packages"]["node_modules/compat"] = {"name": "ws", "version": "8.0.0",  # alias npm:ws@8.0.0
                                                   "resolved": "https://registry.npmjs.org/ws/-/ws-8.0.0.tgz"}
        pkgs = lock_audit.parse_npm(json.dumps(lock), "p")
        self.assertEqual({("ws", lock_audit.PRIVATE), ("@scope/tool", "main"), ("ws", "main")},
                         {(p.name, p.group) for p in pkgs})
        for doc in ({"lockfileVersion": 1, "dependencies": {}}, {"lockfileVersion": 1, "packages": {}},
                    {"lockfileVersion": 4, "packages": {}}, {"lockfileVersion": 3},
                    {"lockfileVersion": 3, "packages": {"node_modules/demo": None}},
                    {"lockfileVersion": 3, "packages": {"node_modules/demo": {"resolved": "x"}}},
                    {"lockfileVersion": 3, "packages": {"node_modules/demo": {"link": "false"}}}):
            with self.assertRaises(lock_audit.AuditError, msg=doc):
                lock_audit.parse_npm(json.dumps(doc), "p")
        scoped = {"lockfileVersion": 3, "packages": {"node_modules/@some-node_modules/pkg": {
            "version": "1.0.0", "resolved": "https://registry.npmjs.org/@some-node_modules/pkg/-/pkg-1.0.0.tgz"}}}
        self.assertEqual(["@some-node_modules/pkg"], [p.name for p in lock_audit.parse_npm(json.dumps(scoped), "p")])

    def test_broken_response_body_is_an_error(self):
        import http.client
        from unittest import mock
        t = lock_audit.UrllibTransport("https://osv.invalid")
        with mock.patch("urllib.request.urlopen", side_effect=http.client.IncompleteRead(b"{")), \
                self.assertRaises(lock_audit.AuditError):
            t.get("/v1/vulns/X")
        out, err = io.StringIO(), io.StringIO()
        with mock.patch("urllib.request.urlopen", side_effect=http.client.IncompleteRead(b"{")), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = lock_audit.main([str(self.tmp / "py"), "--osv-url", "https://osv.invalid"])
        self.assertEqual(2, rc)


class GithubAdvisoriesTest(Base):
    """Packages whose advisories OSV lacks: read from their GitHub repository (Wagtail 8.1, 2026-12-07)."""

    RANGE, PATCHED = "<=7.4.4, 8.0-8.0.1, 8.1", "7.4.5, 8.0.2, 8.1.1"

    def lock(self, version, name="wagtail", registry="https://pypi.org/simple"):
        d = self.tmp / "site"
        d.mkdir(exist_ok=True)
        (d / "uv.lock").write_text(textwrap.dedent(f"""\
            version = 1

            [[package]]
            name = "{name}"
            version = "{version}"
            source = {{ registry = "{registry}" }}
        """))
        return d

    def use(self, *advisories, index=None, details=None):
        self.osv = FakeOSV(index or {}, details or {}, github={"wagtail/wagtail": list(advisories)})

    def test_advisory_missing_in_osv_is_a_finding(self):
        self.use(advisory("GHSA-table", "wagtail", self.RANGE, self.PATCHED, sev="high"),
                 advisory("GHSA-copy", "Wagtail", "8.0-8.0.1, 8.1", "8.0.2, 8.1.1", cve="CVE-2026-1"),
                 advisory("GHSA-gone", "wagtail", "8.1", "8.1.1", withdrawn="2026-12-08T00:00:00Z"),
                 advisory("GHSA-npm", "wagtail", "<= 9", "9.1", eco="npm"))
        for version, fix in (("8.0.1", "8.0.2"), ("8.1", "8.1.1")):
            with self.subTest(version=version):
                rc, out, err = self.run_cli(self.lock(version), "--json")
                self.assertEqual(1, rc, err)
                self.assertEqual([("GHSA-table", [], "HIGH", fix), ("GHSA-copy", ["CVE-2026-1"], "MODERATE", fix)],
                                 [(f["id"], f["aliases"], f["severity"], f["fixed"])
                                  for f in json.loads(out)["findings"]])
        rc, out, err = self.run_cli(self.lock("8.1.1"))
        self.assertEqual((0, ""), (rc, out), err)

    def test_advisory_osv_names_is_not_reported_twice(self):
        self.use(advisory("GHSA-same", "wagtail", "8.1", "8.1.1"),
                 advisory("GHSA-cve", "wagtail", "8.1", "8.1.1", cve="CVE-2026-2"),
                 advisory("GHSA-withdrawn", "wagtail", "8.1", "8.1.1"),
                 index={("PyPI", "wagtail", "8.1"): ["GHSA-same", "PYSEC-2", "GHSA-withdrawn"]},
                 details={"GHSA-same": vuln("GHSA-same", "wagtail", "PyPI", fixed="8.1.1"),
                          "PYSEC-2": vuln("PYSEC-2", "wagtail", "PyPI", fixed="8.1.1", aliases=["CVE-2026-2"]),
                          "GHSA-withdrawn": vuln("GHSA-withdrawn", "wagtail", "PyPI", withdrawn="2026-12-08")})
        _, out, _ = self.run_cli(self.lock("8.1"), "--json")
        self.assertEqual(["GHSA-same", "PYSEC-2"], [f["id"] for f in json.loads(out)["findings"]])

    def test_allowlist_covers_it(self):
        self.use(advisory("GHSA-table", "wagtail", self.RANGE, self.PATCHED))
        allow = self.tmp / "allow.toml"
        allow.write_text('[[allow]]\nid = "GHSA-table"\nreason = "unused"\nexpires = 2027-01-01\n')
        self.assertEqual(0, self.run_cli(self.lock("8.1"), "--allowlist", allow)[0])

    def test_only_listed_public_packages_are_asked_for(self):
        self.use()
        self.run_cli(self.tmp / "rs")
        self.run_cli(self.lock("8.1", name="other"))
        self.run_cli(self.lock("8.1", registry="https://pypi.example.com/simple"))
        self.assertEqual([], self.osv.repos)
        self.run_cli(self.tmp / "py")
        self.assertEqual(["facelessuser/pymdown-extensions", "urllib3/urllib3"], sorted(self.osv.repos))

    def test_npm_packages_are_read_too(self):
        ranges = ">= 7.0.0 < 7.5.16, >= 8.0.0 < 8.23.4"
        self.osv.github = {"websockets/ws": [
            advisory("GHSA-new", "ws", ranges, "7.5.16, 8.23.4", sev="high", eco="npm"),
            advisory("GHSA-ws-old", "ws", ranges, "7.5.16, 8.23.4", eco="npm"),  # withdrawn in OSV
            advisory("GHSA-pip", "ws", ranges, "8.23.4"),
            advisory("GHSA-other", "ws-other", ranges, "8.23.4", eco="npm"),
            advisory("GHSA-scoped", "@scope/ws", ranges, "8.23.4", eco="npm"),
            advisory("GHSA-rc", "ws", "< 8.0.0-rc.1", "8.0.0-rc.1", eco="npm")]}
        rc, out, err = self.run_cli(self.tmp / "js", "--json")
        self.assertEqual(1, rc, err)
        self.assertEqual(["websockets/ws"], self.osv.repos)
        self.assertEqual([("ws", "8.0.0", "GHSA-new", "HIGH", "8.23.4")],
                         [(f["package"], f["version"], f["id"], f["severity"], f["fixed"])
                          for f in json.loads(out)["findings"] if f["package"] == "ws"])

    def test_npm_versions_compare_by_semver(self):
        entry = {"vulnerable_version_range": ">= 2.0.0-alpha.1 < 2.0.0-alpha.10", "patched_versions": "2.0.0-alpha.10"}
        for version, want in (("2.0.0-alpha.9", ("2.0.0-alpha.10", True)), ("2.0.0-alpha.10", None), ("2.0.0", None)):
            with self.subTest(version=version):
                self.assertEqual(want, lock_audit.github_match(entry, version, "npm"))

    def test_npm_ranges_as_maintainers_write_them(self):
        undici, fixes = "< 6.28.0; 7.0.0 < 7.29.0; 8.0.0 < 8.9.0", "6.28.0; 7.29.0; 8.9.0"
        old = "10 <10.2.1 || 3 <3.1.3 || 4.x <4.2.4"
        for affected, patched, version, want in (
                (undici, fixes, "7.28.1", "7.29.0"), (undici, fixes, "7.30.5", None), (undici, fixes, "5.9.0", "6.28.0"),
                ("7.23.0 < 7.28.0; < 8.2.0", "7.28.0; 8.2.0", "7.30.5", None),  # fixed in its major version
                ("7.23.0 < 7.28.0; < 8.2.0", "7.28.0; 8.2.0", "8.1.0", "8.2.0"),
                ("<0.2.5, <0.3.1", "0.2.5, 0.3.1", "0.2.4", "0.2.5"),
                ("<0.2.5, <0.4.1", "0.2.5, 0.4.1", "0.3.0", "0.4.1"),  # below 1.0 the minor version counts
                (old, "10.2.1 || 3.1.3 || 4.2.4", "3.1.5", None), (old, "10.2.1 || 3.1.3 || 4.2.4", "4.2.0", "4.2.4"),
                ("<=2.4.0; v3.0.0<= 3.1.0", "2.4.1; 3.1.1", "3.0.5", "3.1.1"),
                # Two patched lines of one major version: the lower one is a backport.
                (">=5.0.0", "5.1.5, 5.2.3", "5.2.0", "5.2.3"), ("<6.0.0", "5.1.5, 5.2.3", "5.2.0", "5.2.3"),
                ("5.x", "5.1.5, 5.2.3", "5.2.0", "5.2.3"), (">=5.0.0", "5.1.5, 5.2.3", "5.1.6", None),
                (">=5.0.0", "5.1.5, 5.2.3", "5.3.0", None),
                # An incomplete version stands for its whole line.
                ("<= 7.4", "7.5.0", "7.4.3", "7.5.0"), (">=7.0.0 <=7.4", "7.5.0", "7.4.3", "7.5.0"),
                ("<= 7.4", "7.5.0", "7.5.0", None), ("7.4", "7.5.0", "7.4.3", "7.5.0"),
                ("7", "8.0.0", "7.4.3", "8.0.0"),
                ("6.0.0 - 7", "8.0.0", "7.4.3", "8.0.0"), ("7.4", "7.5.0", "7.3.9", None),
                # The range ends in the version's major, above the only fix: that one is a backport.
                ("<= 5.3.1", "5.1.9", "5.2.0", "-"), ("< 5.3.0", "5.1.9", "5.2.0", "-"),
                ("<= 8.1", "8.0.5", "8.1.0", "-"),
                ("<= 7", "7.2.0", "7.4.3", "-"), ("< 5.3.0", "5.1.9", "5.1.10", None)):
            with self.subTest(affected=affected, version=version):
                m = lock_audit.github_match({"vulnerable_version_range": affected, "patched_versions": patched},
                                            version, "npm")
                self.assertEqual(want, m and m[0])

    def test_failed_or_empty_answer_is_two_never_clean(self):
        good = advisory("GHSA-x", "wagtail", "8.1", "8.1.1")
        for answer in ([], [None], [dict(good, ghsa_id=None)], [dict(good, vulnerabilities=None)],
                       [dict(good, vulnerabilities=[{"package": "wagtail"}])]):
            with self.subTest(answer=answer):
                self.use(*answer)
                self.osv.github = {"wagtail/wagtail": answer}
                rc, out, _ = self.run_cli(self.lock("8.1.1"), "--json")
                self.assertEqual(2, rc)
                self.assertIn("wagtail/wagtail", json.loads(out)["errors"][0])

    def test_osv_findings_stay_when_github_cannot_be_read(self):
        self.osv.fail_on = "github"
        rc, out, err = self.run_cli(self.tmp / "py")
        self.assertEqual(2, rc)
        self.assertIn("GHSA-url3", out)
        self.assertIn("rate limit exceeded", err)
        self.assertIn("lacks the advisories of the GitHub", err)
        self.assertIn("INCOMPLETE", err)

    def test_ranges_as_maintainers_write_them(self):
        def fix(affected, patched, version):
            m = lock_audit.github_match({"vulnerable_version_range": affected, "patched_versions": patched}, version)
            return m and m[0]

        for affected, patched, version, want in (
                (self.RANGE, self.PATCHED, "5.2", "7.4.5"),
                (self.RANGE, self.PATCHED, "8.0", "8.0.2"),
                (self.RANGE, self.PATCHED, "7.4.6", None),
                (self.RANGE, self.PATCHED, "8.0.3", None),
                (self.RANGE, self.PATCHED, "9.0", None),
                ("<7.0.10, <7.4.4, <8.0.1", "7.0.10, 7.4.4, 8.0.1", "7.4.5", None),  # its own series is fixed
                ("<7.0.10, <7.4.4, <8.0.1", "7.0.10, 7.4.4, 8.0.1", "7.3", "7.4.4"),
                ("<7.0.9, 7.1-7.3.3, 8.0rc1", "7.0.9, 7.3.4, 8.0rc2", "8.0rc1", "8.0rc2"),
                ("<6.3.8, 6.4 - 7.0.5", "6.3.8, 7.0.6", "7.0", "7.0.6"),
                (">= 1.26.0, <2.8.1", "2.8.1", "2.8.0", "2.8.1"),
                (">= 1.26.0, <2.8.1", "2.8.1", "1.25", None),
                (">=1.0,<1.2, >= 2.0, <= 2.3", "1.2, 2.4", "2.3", "2.4"),
                (">=1.0,<1.2, >= 2.0, <= 2.3", "1.2, 2.4", "1.9", None),
                ("= 4.14.7", "4.14.8", "4.14.7", "4.14.8"),
                ("= 4.14.7", "4.14.8", "4.14.6", None),
                ("< 7.4.2", ">= 7.4.2", "7.4.1", "7.4.2"),
                (">= 4.5.0, <= 4.16.0", None, "4.15.1", "-"),
                (">= 4.5.0, <= 4.16.0", None, "4.17", None),
                (">= 6.0.0 < 6.2.9, >= 8.0.0 < 8.23.4", "6.2.9, 8.23.4", "8.23.1", "8.23.4"),  # npm: no comma
                (">= 6.0.0 < 6.2.9, >= 8.0.0 < 8.23.4", "6.2.9, 8.23.4", "7.0.0", None),
                ("< 2.4.4 || >=3.0.0 <3.1.5", "2.4.4, 3.1.5", "3.1.4", "3.1.5"),
                ("< 2.4.4 || >=3.0.0 <3.1.5", "2.4.4, 3.1.5", "2.5", None),
                (">=3.0.0 || <2.4.4", "2.4.4", "3.1", "-"),  # two alternatives, not one empty range
                (">= 2.3.1, <= 2.4.2; >= 3.0.0, <= 3.1.3", "2.4.3, 3.1.4", "3.1.3", "3.1.4")):
            with self.subTest(affected=affected, version=version):
                self.assertEqual(want, fix(affected, patched, version))

    def test_contradicting_or_worded_fixes_do_not_hide_an_affected_version(self):
        for affected, patched, version in (
                ("<=7.4.4, 8.0", "7.4.5", "8.0"),  # fixed in the older series only
                ("<=7.4.4, >=8.0", "7.4.5", "8.0"),
                (">= 8.0", "7.4.5", "8.1"),
                (">= 2.6.0, <= 2.6.2", "2.5.9", "2.6.1"),
                ("<= 1.2.3", "> 1.2.3", "1.2.3"),
                ("<= 8.1", "8.1", "8.1"),
                ("<= 8.1", "8.0.5", "8.1"),
                ("<=8.1", "None (8.0 and 8.1 affected)", "8.1"),
                (">= 2.14.0", "", "2.15.0")):
            with self.subTest(affected=affected, patched=patched):
                self.assertEqual(("-", True), lock_audit.github_match(
                    {"vulnerable_version_range": affected, "patched_versions": patched}, version))
        # An open end alone: the fixes close it.
        for version, want in (("2.14.0", ("2.15.0", True)), ("2.15.0", None), ("2.16", None)):
            self.assertEqual(want, lock_audit.github_match(
                {"vulnerable_version_range": ">=2.14.0", "patched_versions": "2.15.0"}, version))

    def test_only_a_clearly_other_package_is_skipped(self):
        for eco, name, reported in (("pip", None, True), ("pip", "", True), ("pip", "Wagtail CMS", True),
                                    ("other", "wagtail", True), ("", "", True), (None, None, True),
                                    ("PyPI", "Wagtail", True), ("pip", "wagtail-other", False),
                                    ("npm", "wagtail", False), ("rust", "", False)):
            with self.subTest(eco=eco, name=name):
                self.use(advisory("GHSA-x", name, "<8.1.1", "8.1.1", eco=eco))
                self.assertEqual(int(reported), self.run_cli(self.lock("8.1"))[0])
        self.use(dict(advisory("GHSA-x", "", "", ""), vulnerabilities=[
            {"package": None, "vulnerable_version_range": "8.1", "patched_versions": "8.1.1"}]))
        self.assertEqual(1, self.run_cli(self.lock("8.1"))[0])

    def test_unreadable_range_is_reported_until_the_last_fix(self):
        for affected in ("3.2.0 + 3.2.1 and current main", ">=3.0.0 & <=3.2.1", "", None):
            with self.subTest(affected=affected):
                self.use(advisory("GHSA-odd", "wagtail", affected, "3.3.0"))
                rc, out, _ = self.run_cli(self.lock("3.2.0"), "--json")
                self.assertEqual(1, rc)
                self.assertIn("not readable", json.loads(out)["findings"][0]["summary"])
                self.assertEqual(0, self.run_cli(self.lock("3.3.0"))[0])
        self.use(dict(advisory("GHSA-none", "wagtail", "", ""), vulnerabilities=[]))
        self.assertEqual(1, self.run_cli(self.lock("3.2.0"))[0])

    def test_gh_reads_every_page_with_its_own_login(self):
        t = lock_audit.UrllibTransport("https://osv.invalid")

        def answer(code=0, out="", err=""):
            return patch("subprocess.run", return_value=subprocess.CompletedProcess([], code, out, err))

        with patch.dict(os.environ, {"GH_DEBUG": "api"}), answer(out="[[1], [2]]") as run:
            self.assertEqual([1, 2], t.github_advisories("o/r"))
        self.assertEqual(["gh", "api"], run.call_args.args[0][:2])
        self.assertIn("--paginate", run.call_args.args[0])
        self.assertNotIn("GH_DEBUG", run.call_args.kwargs["env"])
        for result, want in ((answer(4, err="To get started with GitHub CLI, please run: gh auth login"),
                              "not logged in"),
                             (answer(1, err="gh: API rate limit exceeded (HTTP 403)"), "HTTP 403"),
                             (answer(1), "exit 1"), (answer(out="no json"), "o/r"),
                             (answer(out='[{"message": "no"}]'), "expected lists"),
                             (patch("subprocess.run", side_effect=FileNotFoundError("gh")), "gh"),
                             (patch("subprocess.run", side_effect=subprocess.TimeoutExpired("gh", 60)), "timed out")):
            with self.subTest(want=want), result, self.assertRaisesRegex(lock_audit.AuditError, want):
                t.github_advisories("o/r")


GO_MOD = textwrap.dedent("""\
    module example.com/demo

    go 1.26.0

    toolchain go1.27.4

    require golang.org/x/crypto v0.30.0

    require (
    \tgithub.com/twitchtv/twirp v8.1.0+incompatible
    \t"github.com/old/fork" v1.0.0 // indirect
    \tgithub.com/local/lib v0.1.0
    \tgolang.org/x/net v0.0.0-20200202094626-16171245cfb2 // indirect; via crypto
    \tgithub.com/pinned/only v1.2.0
    \tinternalmodule/secret v1.0.0
    )

    exclude golang.org/x/net v0.1.0

    retract [v0.9.0, v0.9.5] // published by mistake

    replace github.com/old/fork => github.com/new/fork v1.4.0

    replace (
    \tgithub.com/local/lib => ../lib // never sent
    \tgithub.com/pinned/only v1.1.0 => github.com/other/only v1.9.9 // another version: no effect
    \tgithub.com/unused/mod => github.com/unused/fork v1.0.0
    )
""")


class GoModTest(Base):
    def setUp(self):
        super().setUp()
        (self.tmp / "go").mkdir()
        (self.tmp / "go" / "go.mod").write_text(GO_MOD)
        self.osv.index.update({
            ("Go", "golang.org/x/crypto", "v0.30.0"): ["GO-2024-3321"],
            ("Go", "github.com/twitchtv/twirp", "v8.1.0+incompatible"): ["GO-2022-0981"],
            ("Go", "golang.org/x/net", "v0.0.0-20200202094626-16171245cfb2"): ["GO-2020-0001"]})
        self.osv.details.update({
            "GO-2024-3321": vuln("GO-2024-3321", "golang.org/x/crypto", "Go", fixed="0.31.0", sev=""),
            "GO-2022-0981": vuln("GO-2022-0981", "github.com/twitchtv/twirp", "Go",
                                 fixed="8.1.2+incompatible", sev=""),
            "GO-2020-0001": vuln("GO-2020-0001", "golang.org/x/net", "Go",
                                 fixed="0.0.0-20210226172049-e18ecbb05110", sev="")})
        for v in self.osv.details.values():
            for aff in v["affected"]:
                for rng in aff["ranges"]:
                    rng["type"] = "SEMVER" if aff["package"]["ecosystem"] == "Go" else rng["type"]

    def run_cli(self, *args, **kw):
        return super().run_cli(*args, "--go-public", **kw)

    def test_queries_exactly(self):
        rc, out, err = self.run_cli(self.tmp / "go", "--json")
        self.assertEqual(1, rc, err)
        sent = sorted((q["package"]["ecosystem"], q["package"]["name"], q["version"])
                      for b in self.osv.batches for q in b)
        self.assertEqual(sorted([
            ("Go", "golang.org/x/crypto", "v0.30.0"),
            ("Go", "github.com/twitchtv/twirp", "v8.1.0+incompatible"),
            ("Go", "github.com/new/fork", "v1.4.0"),  # replaced by another module: that one is checked
            ("Go", "golang.org/x/net", "v0.0.0-20200202094626-16171245cfb2"),
            ("Go", "github.com/pinned/only", "v1.2.0"),  # the replace names another version
        ]), sent)  # the local replacement and the undownloadable module are never sent
        data = json.loads(out)
        self.assertEqual([str(self.tmp / "go" / "go.mod")], data["lockfiles"])
        got = sorted((f["package"], f["version"], f["id"], f["fixed"], f["group"]) for f in data["findings"])
        self.assertEqual(sorted([
            ("golang.org/x/crypto", "v0.30.0", "GO-2024-3321", "0.31.0", "main"),
            ("github.com/twitchtv/twirp", "v8.1.0+incompatible", "GO-2022-0981", "8.1.2+incompatible", "main"),
            ("golang.org/x/net", "v0.0.0-20200202094626-16171245cfb2", "GO-2020-0001",
             "0.0.0-20210226172049-e18ecbb05110", "indirect"),
        ]), got)
        self.assertEqual(1, len(data["notes"]), data["notes"])
        self.assertIn("1 package(s) of a non-public or unknown registry not checked", data["notes"][0])

    def test_go_comment_and_block_rules(self):
        text = textwrap.dedent("""\
            module (
            \texample.com/demo
            )
            require (
            \texample.com/a v1.0.0 // indirect
            \texample.com/b v1.0.0 // indirect;
            \texample.com/c v1.0.0 // indirect;reason
            \texample.com/d v1.0.0 // indirect; via a
            \texample.com/e v1.0.0 //indirect
            \texample.com/f v1.0.0 // indirect\u001c
            )
        """)
        self.assertEqual({"example.com/a": "indirect", "example.com/b": "main", "example.com/c": "main",
                          "example.com/d": "indirect", "example.com/e": "indirect", "example.com/f": "main"},
                         {p.name: p.group for p in lock_audit.parse_gomod(text, "g", send=True)})

    def test_vendored_lockfiles_are_skipped(self):
        import subprocess
        repo = self.tmp / "repo"
        (repo / "vendor" / "example.com" / "foo").mkdir(parents=True)
        (repo / "go.mod").write_text("module example.com/repo\n")
        (repo / "vendor" / "example.com" / "foo" / "go.mod").write_text("module example.com/foo\n")
        self.assertEqual(([repo / "go.mod"], []), lock_audit.find_lockfiles([str(repo)], []))  # walked
        subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
        subprocess.run(["git", "-C", str(repo), "add", "-f", "."], check=True)
        self.assertEqual(([repo / "go.mod"], []), lock_audit.find_lockfiles([str(repo)], []))  # tracked

    def test_excluded_requirement_is_withheld(self):
        text = "require example.com/a v1.0.0\nrequire example.com/b v1.0.0\nexclude example.com/a v1.0\n"
        self.assertEqual({"example.com/a": lock_audit.PRIVATE, "example.com/b": "main"},
                         {p.name: p.group for p in lock_audit.parse_gomod(text, "g", send=True)})

    def test_groups_and_replace(self):
        pkgs = lock_audit.parse_gomod(GO_MOD, "go.mod", send=True)
        self.assertEqual({"golang.org/x/crypto": "main", "github.com/twitchtv/twirp": "main",
                          "github.com/new/fork": "indirect", "golang.org/x/net": "indirect",
                          "github.com/pinned/only": "main", "internalmodule/secret": lock_audit.PRIVATE},
                         {p.name: p.group for p in pkgs})
        pinned = GO_MOD.replace("github.com/pinned/only v1.1.0 =>", "github.com/pinned/only v1.2.0 =>")
        pkgs = lock_audit.parse_gomod(pinned, "go.mod", send=True)
        self.assertIn(("github.com/other/only", "v1.9.9"), {(p.name, p.version) for p in pkgs})
        self.assertNotIn("github.com/pinned/only", {p.name for p in pkgs})

    def test_without_go_public_nothing_is_sent(self):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = lock_audit.main([str(self.tmp / "go"), "--json"], transport=self.osv)
        self.assertEqual(0, rc, err.getvalue())
        self.assertEqual([], [q for b in self.osv.batches for q in b])
        # all seven requirements, the locally replaced one too: only the caller knows they are public
        notes = json.loads(out.getvalue())["notes"]
        self.assertIn("7 package(s) of a non-public or unknown registry not checked", notes[0])
        self.assertEqual({lock_audit.PRIVATE}, {p.group for p in lock_audit.parse_gomod(GO_MOD, "g")})

    def test_undownloadable_paths_are_withheld(self):
        text = ("require internalmodule/local-only v1.0.0\nrequire Example.com/x v1.0.0\n"
                "require example.com/ok v1.0.0\n"
                "require ../internal/lib v1.0.0\nrequire \"example.invalid//local\" v1.0.0\n")
        pkgs = lock_audit.parse_gomod(text, "g", send=True)
        self.assertEqual({"internalmodule/local-only": lock_audit.PRIVATE, "Example.com/x": lock_audit.PRIVATE,
                          "example.com/ok": "main", "../internal/lib": lock_audit.PRIVATE,
                          "example.invalid//local": lock_audit.PRIVATE}, {p.name: p.group for p in pkgs})
        self.assertEqual("", lock_audit.go_path_major("example.com/a/v\u0662", "l"))  # ASCII digits only, as Go
        text = ('require "example.com/caf\u00e9" v1.0.0\nrequire example.com/x\u00e9 v1.0.0\n'
                "replace example.com/x\u00e9 => ../x\n")
        self.assertEqual([("example.com/caf\u00e9", lock_audit.PRIVATE)],
                         [(p.name, p.group) for p in lock_audit.parse_gomod(text, "g", send=True)])
        for path in ("example.com/a.b/c~d_e-f", "gopkg.in/yaml.v3", "example.com/Upper"):
            self.assertTrue(lock_audit.go_downloadable(path), path)
        for path in ("example.com/.hidden", "example.com/x.", "example.com//x", "example.com/con",
                     "example.com/nul.txt", "example.com/abc~1", "-example.com/x", "localhost/x",
                     "example.com/x+y", "/abs/x", "example.com/../x"):
            self.assertFalse(lock_audit.go_downloadable(path), path)

    def test_bare_cr_stays_in_a_comment(self):
        (self.tmp / "go" / "go.mod").write_bytes(
            b"module m\nrequire golang.org/x/crypto v0.30.0 // note\rreplace golang.org/x/crypto => ./local\n")
        self.run_cli(self.tmp / "go", "--json")
        self.assertIn("golang.org/x/crypto", {q["package"]["name"] for b in self.osv.batches for q in b})

    def test_go_syntax_variants(self):
        text = textwrap.dedent("""\
            require(
            \t"example.com/\\x6cib" v1.2 // indirect
            \texample.com/raw v1.0.0
            \texample.com/bytes v1.0.0
            )
            require ()
            replace example.com/lib v1.2.0 => example.com/fork v1.3
            replace example.com/raw v1.0 => C:dir
            replace example.com/bytes => "../\\xff"
        """)
        pkgs = lock_audit.parse_gomod(text, "g", send=True)
        self.assertEqual([("example.com/fork", "v1.3.0", "indirect")], [(p.name, p.version, p.group) for p in pkgs])
        for path in (".", "..", "./a", "../a", ".\\a", "..\\a", "/a", "\\\\host\\share", "C:a", "c:\\a"):
            self.assertTrue(lock_audit.go_local(path), path)
        for path in ("example.com/a", ".a", "a/./b"):
            self.assertFalse(lock_audit.go_local(path), path)
        self.assertEqual("v8.1.3+incompatible", lock_audit.go_version("v8.1.3+incompatible", "l"))
        self.assertEqual("v1.0.0", lock_audit.go_version("v1", "l"))
        self.assertEqual("v1.2.3-pre", lock_audit.go_version("v1.2.3-pre+meta", "l"))
        ok = textwrap.dedent("""\
            require example.com/dep/v2 v2.0.0
            require example.com/old v2.0.0+incompatible
            require gopkg.in/yaml.v3 v3.0.1
            require gopkg.in/check.v1 v0.0.0-20161208181325-20d25e280405
            require example.com/kept v1.0.0 // note\u2028replace example.com/kept => ./x
        """)
        got = [(p.name, p.version) for p in lock_audit.parse_gomod(ok, "g", send=True)]
        self.assertEqual(5, len(got), got)
        self.assertIn(("example.com/kept", "v1.0.0"), got)  # U+2028 does not end the comment

    def test_found_in_directories_and_git_checkouts(self):
        found, errors = lock_audit.find_lockfiles([str(self.tmp)], [])
        self.assertEqual(errors, [])
        self.assertIn(self.tmp / "go" / "go.mod", found)
        self.assertEqual(4, len(found))

    def test_malformed_go_mod_is_an_error(self):
        for body in ("require golang.org/x/crypto\n",
                     "require (\n\tgolang.org/x/crypto v0.30.0\n",
                     "require ( golang.org/x/crypto v0.30.0 )\n",
                     "replace a/b v1.0.0\n",
                     "replace a/b => c/d\n",
                     "replace a/b => ./d v1.0.0\n",
                     'require "a/b v1.0.0\n',
                     "require `a/b v1.0.0\n",
                     "require a/b invalid\n",
                     "require a/b 1.0.0\n",
                     "require a/b v1.2-pre\n",
                     "require a/b v01.0.0\n",
                     "replace a/b vx => c/d v1.0.0\n",
                     "replace a/b => c/d latest\n",
                     'require "a/\\qb" v1.0.0\n',
                     'require a/b"v1.2.3"\n',
                     "require a/b v1.2.3\u0664\n",
                     "require \"a/b\" `v1.0.0`\n",
                     "require (\n\ta/b v1.0.0 )\n",
                     '"require" a/b v1.0.0\n',
                     "requires a/b v1.0.0\n",
                     "go ()\n",
                     "require example.com/dep v2.0.0\n",
                     "require example.com/dep/v2 v3.0.0\n",
                     "require example.com/dep/v1 v1.0.0\n",
                     "require gopkg.in/yaml v3.0.1\n",
                     "replace a/b => example.com/dep v2.0.0\n",
                     "require a/b\u2028v1.0.0\n",
                     "replace example.com/unused/v1 => ./local\n",
                     "exclude example.com/a\n",
                     "exclude example.com/dep/v2 v1.0.0\n",
                     "require example.com/a/* v1.0.0\n",
                     "require example.com/a v1.0.0 /* note */\n",
                     "module (\n\texample.com/a v1\n)\n",
                     "module (\n\texample.com/a\n\texample.com/b\n)\n",
                     "module example.com/a\nmodule example.com/b\n",
                     'module "example.com/\\q"\n',
                     "module (\n\t`example.com/a`\n)\n",
                     "module\n",
                     "require example.com/a/v2 v1.0.0\n",
                     "replace a/b => /abs/lib v1.0.0\n"):
            (self.tmp / "go" / "go.mod").write_text(body)
            rc, out, _err = self.run_cli(self.tmp / "go", "--json")
            self.assertEqual(2, rc, body)
            self.assertIn("go.mod: cannot read the lockfile", json.loads(out)["errors"][0], body)

    def test_go_versions(self):
        k = lock_audit.semver_key
        self.assertEqual(k("v8.1.3+incompatible"), k("8.1.3"))
        self.assertLess(k("v1.2.3-0.20230101000000-abcdefabcdef"), k("1.2.3-rc.1"))  # numeric before alpha
        self.assertLess(k("1.2.3-rc.1"), k("1.2.3-rc.1.0"))
        self.assertLess(k("1.2.3-rc.2"), k("1.2.3-rc.10"))
        self.assertLess(k("v8.1.2+incompatible"), k("8.1.3+incompatible"))
        self.assertLess(k("v0.0.0-20200202094626-16171245cfb2"), k("0.0.0-20210226172049-e18ecbb05110"))
        self.assertLess(k("v0.0.0-20210226172049-e18ecbb05110"), k("v0.0.1"))
        self.assertLess(k("v1.2.3"), k("v1.2.4-0.20230101000000-abcdefabcdef"))
        self.assertLess(k("v1.2.4-0.20230101000000-abcdefabcdef"), k("1.2.4"))
        self.assertLess(k("v1.2.4-pre"), k("v1.2.4-pre.0.20230101000000-abcdefabcdef"))
        v = {"affected": [{"package": {"ecosystem": "Go", "name": "golang.org/x/crypto"}, "ranges": [
            {"type": "SEMVER", "events": [{"introduced": "0"}, {"fixed": "0.31.0"}, {"introduced": "0.40.0"},
                                          {"fixed": "0.58.1-0.20261009181718-2f1f834330b2"}]}]}]}
        pkg = lock_audit.Package("l", "Go", "golang.org/x/crypto", "v0.58.0", "main")
        self.assertEqual("0.58.1-0.20261009181718-2f1f834330b2", lock_audit.fixed_version(v, pkg))
        pkg = lock_audit.Package("l", "Go", "golang.org/x/crypto", "v0.30.0", "main")
        self.assertEqual("0.31.0", lock_audit.fixed_version(v, pkg))
        v = {"affected": [{"package": {"ecosystem": "Go", "name": "m"}, "ranges": [
            {"type": "SEMVER", "events": [{"introduced": "0"}, {"fixed": "1.2.3-rc.1"}]}]}]}
        pkg = lock_audit.Package("l", "Go", "m", "v1.2.3-0.20230101000000-abcdefabcdef", "main")
        self.assertEqual("1.2.3-rc.1", lock_audit.fixed_version(v, pkg))


class AllowlistTest(Base):
    def write(self, text):
        p = self.tmp / "allow.toml"
        p.write_text(textwrap.dedent(text))
        return p

    def test_allowed_finding_moves_out_and_alias_matches(self):
        allow = self.write("""\
            [[allow]]
            id = "PYSEC-2026-1"
            package = "filelock"
            reason = "dev only, bumped with the next refresh"
            expires = 2026-12-31
        """)
        rc, out, _ = self.run_cli(self.tmp / "py", "--json", "--allowlist", allow)
        data = json.loads(out)
        self.assertEqual(["GHSA-22wc-j8c9-7gxg"], [f["id"] for f in data["allowed"]])
        self.assertIn("dev only", data["allowed"][0]["allowed"])
        self.assertNotIn("filelock", [f["package"] for f in data["findings"]])
        self.assertEqual(1, rc)  # urllib3 and pymdown stay

    def test_upstream_exception_leaves_downstream_visible_to_watchdog(self):
        # audit sorts the hits by ID before fetching details. Exercise both directions
        # of the upstream link in that order, with a genuine alias in the same batch.
        for upstream, downstream in (("GHSA-a", "GHSA-b"), ("GHSA-b", "GHSA-a")):
            with self.subTest(upstream=upstream):
                alias = "RUSTSEC-downstream"
                self.osv = FakeOSV(
                    {("crates.io", "serde_json", "1.0.154"): [upstream, downstream, alias]},
                    {upstream: vuln(upstream, "serde_json", "crates.io"),
                     downstream: dict(vuln(downstream, "serde_json", "crates.io", aliases=[alias]),
                                      upstream=[upstream]),
                     alias: vuln(alias, "serde_json", "crates.io", aliases=[downstream])})
                allow = self.write(f"""\
                    [[allow]]
                    id = "{upstream}"
                    reason = "upstream fix scheduled"
                    expires = 2026-12-31
                """)
                rc, out, err = self.run_cli(self.tmp / "rs", "--json", "--allowlist", allow)
                self.assertEqual(1, rc, err)
                data = json.loads(out)
                self.assertEqual([upstream], [f["id"] for f in data["allowed"]])
                self.assertEqual([("serde_json", "1.0.154", downstream, [alias])],
                                 [(f["package"], f["version"], f["id"], f["aliases"])
                                  for f in data["findings"]])

    def test_shipped_allowlist_hides_the_known_pillow_advisory_only(self):
        (self.tmp / "img").mkdir()
        (self.tmp / "img" / "uv.lock").write_text(textwrap.dedent("""\
            version = 1

            [[package]]
            name = "pillow"
            version = "13.0.0"
            source = { registry = "https://pypi.org/simple" }
        """))
        known, new = "GHSA-rr9w-vmjp-9cg9", "GHSA-new"
        self.osv = FakeOSV({("PyPI", "pillow", "13.0.0"): [known, new]},
                           {known: vuln(known, "pillow", "PyPI", aliases=["CVE-2026-137940"]),
                            new: vuln(new, "pillow", "PyPI")})
        shipped = Path(lock_audit.__file__).with_name("allowlist.toml")
        for day, still_open in ((dt.date(2027, 3, 31), [new]), (dt.date(2027, 4, 1), [new, known])):
            with self.subTest(day=day):
                rc, out, err = self.run_cli(self.tmp / "img", "--json", "--allowlist", shipped, today=day)
                self.assertEqual(1, rc, err)
                self.assertEqual(still_open, [f["id"] for f in json.loads(out)["findings"]])

    def test_everything_allowed_is_clean(self):
        allow = self.write("""\
            [[allow]]
            id = "RUSTSEC-2026-0001"
            reason = "waits for the guard rollout"
            expires = "2027-01-15"
        """)
        rc, _, err = self.run_cli(self.tmp / "rs", "--allowlist", allow)
        self.assertEqual(0, rc, err)

    def test_renewals_and_reported_reason_ignore_file_order(self):
        def entry(reason, expires, package="serde_json", lockfile="*/rs/Cargo.lock"):
            return (f'[[allow]]\nid = "RUSTSEC-2026-0001"\nreason = "{reason}"\n'
                    f'expires = {expires}\npackage = "{package}"\nlockfile = "{lockfile}"\n')

        rules = [entry("old", "2026-12-08"), entry("aardvark", "2026-12-09"),
                 entry("zulu", "2026-12-10"), entry("alpha", "2026-12-10"),
                 entry("other lock", "2027-01-01", lockfile="*/other/Cargo.lock"),
                 entry("other package", "2027-01-01", package="other")]
        for order in (rules, rules[::-1]):
            allow = self.write("".join(order))
            for day, expected_rc in ((9, 0), (10, 0), (11, 1)):
                with self.subTest(first=order[0], day=day):
                    rc, out, _ = self.run_cli(self.tmp / "rs", "--json", "--allowlist", allow,
                                              today=dt.date(2026, 12, day))
                    data = json.loads(out)
                    self.assertEqual(expected_rc, rc)
                    if expected_rc == 0:
                        self.assertEqual(["alpha (until 2026-12-10)"],
                                         [f["allowed"] for f in data["allowed"]])
                    else:
                        self.assertEqual(["serde_json"], [f["package"] for f in data["findings"]])
                    self.assertIn("allowlist entry RUSTSEC-2026-0001 expired on 2026-12-08",
                                  data["notes"])

    def test_expired_entry_allows_nothing(self):
        allow = self.write("""\
            [[allow]]
            id = "RUSTSEC-2026-0001"
            reason = "old"
            expires = 2026-12-01

            [[allow]]
            id = "GHSA-gone"
            reason = "old"
            expires = 2026-11-01
        """)
        rc, out, err = self.run_cli(self.tmp / "rs", "--allowlist", allow)
        self.assertEqual(1, rc)
        self.assertIn("RUSTSEC-2026-0001", out)
        self.assertIn("expired on 2026-12-01", err)
        self.assertIn("GHSA-gone expired on 2026-11-01 (matches nothing; remove it)", err)

    def test_entry_without_reason_or_date_is_an_error(self):
        for body in ('[[allow]]\nid = "X"\nexpires = 2027-01-01\n',
                     '[[allow]]\nid = "X"\nreason = "r"\n',
                     '[[allow]]\nid = "X"\nreason = "r"\nexpires = "soon"\n',
                     '[[allow]]\nid = "X"\nreason = "r"\nexpires = 2027-01-01\nwhy = "typo"\n',
                     'allow = 1\n'):
            allow = self.write(body)
            rc, _, _err = self.run_cli(self.tmp / "rs", "--allowlist", allow)
            self.assertEqual(2, rc, body)


if __name__ == "__main__":
    unittest.main()
