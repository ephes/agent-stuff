"""Hermetic tests: small lockfile fixtures and a fake OSV transport (no network)."""

from __future__ import annotations

import contextlib
import datetime as dt
import io
import json
import os
import shutil
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import lock_audit  # noqa: E402

REAL_GO = shutil.which("go")  # before any test patches `which`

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

    def __init__(self, index, details, fail_on=None, pages=None):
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
        found = lock_audit.find_lockfiles([str(self.tmp)], [])
        self.assertEqual(3, len(found))
        self.assertFalse(any("node_modules" in str(p) for p in found))
        found = lock_audit.find_lockfiles([str(self.tmp)], ["*/rs/*"])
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
        found = lock_audit.find_lockfiles([str(repo)], [])
        self.assertEqual([repo / "sub" / "Cargo.lock", repo / "uv.lock"], found)

    def test_version_order_and_fix(self):
        k = lock_audit.version_key
        self.assertLess(k("4.2.10"), k("4.3.0"))
        self.assertLess(k("4.2.9"), k("4.2.10"))
        self.assertLess(k("1.0.0-rc.1"), k("1.0.0"))
        self.assertLess(k("2.0rc1"), k("2.0"))
        self.assertLess(k("1.0"), k("1.0.post1"))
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

    def test_next_page_token_is_followed(self):
        self.osv.pages[("PyPI", "filelock", "4.2.10")] = True
        self.osv.index[("PyPI", "filelock", "4.2.10")] = ["GHSA-22wc-j8c9-7gxg", "GHSA-second"]
        self.osv.details["GHSA-second"] = vuln("GHSA-second", "filelock", "PyPI", fixed="4.4.0")
        _rc, out, _ = self.run_cli(self.tmp / "py", "--json")
        ids = {f["id"] for f in json.loads(out)["findings"] if f["package"] == "filelock"}
        self.assertEqual({"GHSA-22wc-j8c9-7gxg", "GHSA-second"}, ids)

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
    \tcorp.example/team/secret v1.0.0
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
        env = mock.patch.dict(os.environ, {"GOPRIVATE": "corp.example/team", "GONOPROXY": "", "GONOSUMDB": "",
                                           "GOPROXY": "", "GOSUMDB": "", "GOENV": "off", "GOWORK": ""})
        env.start()
        self.addCleanup(env.stop)
        nogo = mock.patch.object(lock_audit.shutil, "which", return_value=None)  # no `go` on PATH
        nogo.start()
        self.addCleanup(nogo.stop)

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
        ]), sent)  # the local replacement and the GOPRIVATE module are never sent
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

    def test_groups_and_replace(self):
        pkgs = lock_audit.parse_gomod(GO_MOD, "go.mod", goprivate="")
        self.assertEqual({"golang.org/x/crypto": "main", "github.com/twitchtv/twirp": "main",
                          "github.com/new/fork": "indirect", "golang.org/x/net": "indirect",
                          "github.com/pinned/only": "main", "corp.example/team/secret": "main"},
                         {p.name: p.group for p in pkgs})
        pinned = GO_MOD.replace("github.com/pinned/only v1.1.0 =>", "github.com/pinned/only v1.2.0 =>")
        pkgs = lock_audit.parse_gomod(pinned, "go.mod", goprivate="")
        self.assertIn(("github.com/other/only", "v1.9.9"), {(p.name, p.version) for p in pkgs})
        self.assertNotIn("github.com/pinned/only", {p.name for p in pkgs})

    def test_goprivate_matches_path_prefixes(self):
        priv = lock_audit.go_private
        self.assertTrue(priv("corp.example/team/secret", ["corp.example"]))
        self.assertTrue(priv("corp.example/team/secret", ["*.example/team"]))
        self.assertTrue(priv("corp.example/team/lib", ["corp.example/team/"]))  # trailing slash dropped
        self.assertTrue(priv("corp.example/team/lib", ["corp.examp[a-z]e/t?am"]))
        self.assertTrue(priv("corp.example/team/lib", ["corp.example/[^x]eam"]))
        self.assertTrue(priv("corp.example/team/lib", ["corp.example[/]team"]))  # a class may match `/`
        self.assertTrue(priv("0/x", ["[z-a0]"]))  # a reversed range matches nothing, the rest still counts
        self.assertTrue(priv("a]/x", ["a\\]"]))
        self.assertFalse(priv("z/x", ["[z-a0]"]))
        self.assertFalse(priv("a/x", ["[]a]", "[a", "a\\", "[a-]"]))  # bad patterns match nothing, as in Go
        self.assertFalse(priv("example.com/ax/xfoo", ["example.com/*[a/]x*"]))  # Go commits to a chunk
        self.assertTrue(priv("example.com/a/x", ["example.com/*[a/]x"]))
        self.assertFalse(priv("example.com/x", ["example.org", " example.com"]))  # patterns are not trimmed
        self.assertFalse(priv("corp.example/team/lib", ["corp*team"]))  # `*` never matches `/`
        self.assertFalse(priv("corp.example/teamx/secret", ["corp.example/team"]))
        self.assertFalse(priv("corp.example", ["corp.example/team"]))
        self.assertFalse(priv("github.com/x/y", ["corp.example", "github.com/z", "[bad"]))

    def test_private_patterns_from_go_env_file(self):
        envfile = self.tmp / "goenv"
        envfile.write_bytes(b"GOPROXY=https://proxy.golang.org\nGOPRIVATE=corp.example\nGONOSUMDB=other.example\n")
        with mock.patch.dict(os.environ, {"GOENV": str(envfile), "GOPRIVATE": "", "GONOSUMDB": ""}):
            self.assertEqual("corp.example,,other.example", lock_audit.go_private_patterns())
            pkgs = lock_audit.parse_gomod("require corp.example/x v1.0.0\nrequire other.example/y v1.0.0\n", "g")
            self.assertEqual({lock_audit.PRIVATE}, {p.group for p in pkgs})
        with mock.patch.dict(os.environ, {"GOENV": str(envfile), "GOPRIVATE": "env.example"}):
            self.assertTrue(lock_audit.go_private_patterns().startswith("env.example,"))  # environment first
        with mock.patch.dict(os.environ, {"GOENV": str(self.tmp / "missing"), "GOPRIVATE": "", "GONOPROXY": "",
                                          "GONOSUMDB": ""}):
            self.assertEqual(",,", lock_audit.go_private_patterns())
        envfile.write_bytes(b"GOPRIVATE=other.example\r,corp.example\n")  # Go keeps the CR in the value
        with mock.patch.dict(os.environ, {"GOENV": str(envfile), "GOPRIVATE": "", "GONOPROXY": "", "GONOSUMDB": ""}):
            self.assertTrue(lock_audit.go_private("corp.example/dep", lock_audit.go_private_patterns().split(",")))

    def test_private_patterns_from_go_itself(self):
        fake = self.tmp / "fakego"
        fake.write_text("#!/bin/sh\n[ \"$1 $2 $3 $GOTOOLCHAIN\" = \"env -json -changed=false local\" ] || exit 3\n"
                        "echo '{\"GOPRIVATE\": \"root.example\", \"GONOPROXY\": \"root.example\","
                        " \"GONOSUMDB\": \"x\", \"GOPROXY\": \"https://proxy.golang.org,direct\"}'\n")
        fake.chmod(0o755)
        self.assertEqual("root.example,root.example,x", lock_audit.go_private_patterns(str(fake)))
        for body in ("exit 1", "echo '{\"GOPRIVATE\": \"\", \"GONOPROXY\": \"\"}'", "echo '{}'"):
            fake.write_text(f"#!/bin/sh\n{body}\n")  # a failure or a missing variable is an error
            with self.assertRaises(lock_audit.AuditError, msg=body):
                lock_audit.go_private_patterns(str(fake))
        fake.write_text("#!/bin/sh\nexit 1\n")
        lock_audit.shutil.which.return_value = str(fake)  # a go that fails makes the go.mod unreadable
        rc, out, _ = self.run_cli(self.tmp / "go", "--json")
        self.assertEqual(2, rc)
        self.assertEqual([], [q for b in self.osv.batches for q in b])

    def test_no_public_origin_sends_no_module(self):
        with mock.patch.dict(os.environ, {"GOPROXY": "https://goproxy.corp.example", "GOSUMDB": "off"}):
            self.assertEqual("*", lock_audit.go_private_patterns())
            rc, out, _ = self.run_cli(self.tmp / "go", "--json")
        self.assertEqual(0, rc)
        self.assertEqual([], [q for b in self.osv.batches for q in b])
        self.assertIn("6 package(s) of a non-public or unknown registry not checked", json.loads(out)["notes"][0])
        for proxy in ("https://proxy.golang.org", "https://proxy.golang.org/|direct", "https://proxy.golang.org,direct"):
            self.assertTrue(lock_audit.go_public_origin(proxy), proxy)
        for proxy in ("https://goproxy.corp.example,https://proxy.golang.org", "direct", "off", ""):
            self.assertFalse(lock_audit.go_public_origin(proxy), proxy)  # sum.golang.org may go via a mirror
        envfile = self.tmp / "goenv"
        envfile.write_bytes(b"GOPROXY=\nGOSUMDB=off\n")  # `go env -w GOPROXY= GOSUMDB=off`
        with mock.patch.dict(os.environ, {"GOENV": str(envfile), "GOPROXY": ""}):
            self.assertEqual("*", lock_audit.go_private_patterns())

    def test_proxy_list_as_go_reads_it(self):
        public = ("https://proxy.golang.org", " https://proxy.golang.org , direct", "proxy.golang.org|direct",
                  ",https://proxy.golang.org/,direct,anything after direct is ignored")
        for proxy in public:
            self.assertTrue(lock_audit.go_public_origin(proxy), proxy)
        for proxy in ("https://proxy.golang.org,broken", "https://proxy.golang.org,ftp://x",
                      "direct,https://proxy.golang.org",
                      "https://goproxy.corp.example,https://proxy.golang.org", "off", "", " , "):
            self.assertFalse(lock_audit.go_public_origin(proxy), proxy)

    def test_undownloadable_paths_and_workspaces_are_withheld(self):
        text = "require internalmodule/local-only v1.0.0\nrequire Example.com/x v1.0.0\nrequire example.com/ok v1.0.0\n"
        pkgs = lock_audit.parse_gomod(text, "g", goprivate="")
        self.assertEqual({"internalmodule/local-only": lock_audit.PRIVATE, "Example.com/x": lock_audit.PRIVATE,
                          "example.com/ok": "main"}, {p.name: p.group for p in pkgs})
        for path in ("example.com/a.b/c~d_e-f", "gopkg.in/yaml.v3", "example.com/Upper"):
            self.assertTrue(lock_audit.go_downloadable(path), path)
        for path in ("example.com/.hidden", "example.com/x.", "example.com//x", "example.com/con",
                     "example.com/nul.txt",
                     "example.com/abc~1", "-example.com/x", "localhost/x", "example.com/x+y"):
            self.assertFalse(lock_audit.go_downloadable(path), path)
        gomod = self.tmp / "go" / "go.mod"
        self.assertFalse(lock_audit.go_workspace(gomod))
        (self.tmp / "go.work").write_text("go 1.26\nuse ./go\n")  # a workspace above the module
        self.assertTrue(lock_audit.go_workspace(gomod))
        rc, out, _ = self.run_cli(self.tmp / "go", "--json")
        self.assertEqual([], [q for b in self.osv.batches for q in b])
        with mock.patch.dict(os.environ, {"GOWORK": "off"}):
            self.assertFalse(lock_audit.go_workspace(gomod))
        (self.tmp / "go.work").unlink()
        with mock.patch.dict(os.environ, {"GOWORK": "/elsewhere/go.work"}):
            self.assertTrue(lock_audit.go_workspace(gomod))

    def test_unusable_env_file_without_go_is_an_error(self):
        envfile = self.tmp / "goenv"
        envfile.write_bytes(b"GOPRIVATE=corp.example\n")
        with mock.patch.dict(os.environ, {"GOENV": str(envfile), "GOPRIVATE": ""}):
            for method in ("read_bytes", "stat"):  # also a parent directory that denies traversal
                with mock.patch.object(lock_audit.Path, method, side_effect=PermissionError("denied")), \
                        self.assertRaises(lock_audit.AuditError, msg=method):
                    lock_audit.go_private_patterns()
            envfile.unlink()
            os.mkfifo(envfile)  # reading it would block
            with self.assertRaises(lock_audit.AuditError):
                lock_audit.go_private_patterns()

    @unittest.skipUnless(REAL_GO, "no go toolchain")
    def test_private_patterns_from_the_real_go(self):
        envfile = self.tmp / "goenv"
        envfile.write_bytes(b"GOPRIVATE=corp.example\n")
        with mock.patch.dict(os.environ, {"GOENV": str(envfile), "GOPRIVATE": "", "GONOPROXY": "", "GONOSUMDB": ""}):
            got = lock_audit.go_private_patterns(REAL_GO)
        self.assertTrue(lock_audit.go_private("corp.example/dep", got.split(",")), got)
        cwd = os.getcwd()
        os.chdir(self.tmp)
        self.addCleanup(os.chdir, cwd)
        with mock.patch.dict(os.environ, {"GOENV": "goenv", "GOPRIVATE": "", "GONOPROXY": "", "GONOSUMDB": "",
                                          "GOFLAGS": "-changed"}):
            got = lock_audit.go_private_patterns(REAL_GO)  # relative to the caller, all variables
        self.assertEqual("corp.example,corp.example,corp.example", got)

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
        pkgs = lock_audit.parse_gomod(text, "g", goprivate="")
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
        got = [(p.name, p.version) for p in lock_audit.parse_gomod(ok, "g", goprivate="")]
        self.assertEqual(5, len(got), got)
        self.assertIn(("example.com/kept", "v1.0.0"), got)  # U+2028 does not end the comment

    def test_found_in_directories_and_git_checkouts(self):
        found = lock_audit.find_lockfiles([str(self.tmp)], [])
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
                     'require "a/\\xffb" v1.0.0\n',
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
                     "require ../internal/lib v1.0.0\n",
                     "require example.com/../lib v1.0.0\n",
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

    def test_everything_allowed_is_clean(self):
        allow = self.write("""\
            [[allow]]
            id = "RUSTSEC-2026-0001"
            reason = "waits for the guard rollout"
            expires = "2027-01-15"
        """)
        rc, _, err = self.run_cli(self.tmp / "rs", "--allowlist", allow)
        self.assertEqual(0, rc, err)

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
