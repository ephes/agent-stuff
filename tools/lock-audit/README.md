# lock-audit

Checks lockfiles against [OSV](https://osv.dev) so security updates are found without Dependabot
(its alerts are off for these repositories). Python 3.11+ stdlib only.

```sh
python3.14 tools/lock-audit/bin/lock-audit ~/projects/fastdeploy ~/projects/graphyard
python3.14 tools/lock-audit/bin/lock-audit ~/projects/ops-control --exclude '*/vault-migration/*' --json
python3.14 tools/lock-audit/bin/lock-audit uv.lock --allowlist tools/lock-audit/allowlist.toml
python3.14 tools/lock-audit/bin/lock-audit ~/projects/podcast/apps/recorder/go.mod
```

Arguments are lockfiles or directories. `package-lock.json` must be lockfileVersion 2 or 3
(npm 7+) with a `packages` map; a version 1 file, and an installed record that is neither
`"link": true` nor has a version, are errors (exit 2). In a directory that is the top of a git checkout only the
tracked `uv.lock`, `Cargo.lock`, `package-lock.json` and `go.mod` files count (an untracked nested copy or a
vendored tree does not); other directories are searched recursively, skipping `node_modules`,
`.venv`, `target` and the like. `--exclude GLOB` (repeatable) leaves out matching paths.

## What it sends and reads

- Only packages from the public registries: uv `source = { registry = "https://pypi.org/simple" }`,
  Cargo `registry+https://github.com/rust-lang/crates.io-index` or `sparse+https://index.crates.io/`,
  installed npm entries (`node_modules/…`) resolved from `https://registry.npmjs.org/`, and the
  Go modules of `go.mod` (below). A
  package of another index (a private one), and an npm entry without `resolved`
  (`omit-lockfile-registry-resolved` drops the URL of any registry, so its origin is unknown), is
  never sent; the run counts it in a note ("not checked"). Path, git, link, editable and workspace
  packages are no registry packages. Only name,
  version and ecosystem go to `api.osv.dev`; lockfiles hold no secrets.
- `go.mod` (ecosystem `Go`): every `require` (single line and block), group `indirect` for a
  `// indirect` requirement, else `main`. Go 1.17+ (`go mod tidy`) lists there every module that
  provides a package to the build at its selected version; `go.sum` also holds versions that are
  not selected and is not read. A `replace` by another module (`old [v] => new v`) checks the
  replacement under its own path and version (a replace naming another version of `old` has no
  effect); a replacement by a local directory (`=> ../lib`, Go's directory rule for every
  system's path syntax) is local code and never sent.
- Which Go modules may be sent, Go itself says: lock-audit runs `go env -json -changed=false
  GOPRIVATE GONOPROXY GONOSUMDB GOPROXY GOWORK GOFLAGS` (Go 1.23+, local toolchain, no
  download), so the module directory sees exactly what a build there sees (environment, `go env -w`
  file, `$GOROOT/go.env`, an enclosing `go.work`). A module whose path one of the three pattern
  lists matches (a port of Go's `path.Match` prefix rule), or that Go could never download
  (`module.CheckPath`: e.g. no dot in the first element), is counted as not checked and never
  sent. Every requirement of the go.mod is withheld that way when there is no `go` on `PATH`, when
  `GOPROXY` is not Go's default `https://proxy.golang.org,direct` (or `https://proxy.golang.org`),
  when a workspace is active (`GOWORK`: its replacements are not read), or when `GOFLAGS` names
  `-modfile` or `-overlay` (Go would read another manifest), or when `vendor/modules.txt` exists
  (Go may build from `vendor/`). Go is started in the module directory, once by the path as given
  (from the caller's logical directory) and once by its resolved path (a symlinked directory may
  sit in another workspace). The boundary is Go's
  own: with the default proxy Go asks `proxy.golang.org` for every such module, so its path is
  public already. This is Go's own privacy contract: a private module must be named in
  `GOPRIVATE` (or `GONOPROXY`/`GONOSUMDB`), else Go itself asks the public proxy and checksum
  database about it. A failing `go env` or a missing variable is an error (exit 2).
  Versions are canonicalized as Go does (`v1.2` is `v1.2.0`, build metadata dropped except
  `+incompatible`) and go to OSV in that form (`v1.2.3`, `v8.1.3+incompatible`, pseudo-versions;
  OSV answers them like the bare form). The Go standard library and the `toolchain` line are not
  checked: the line is only the lowest toolchain, not the one that builds. An unknown directive, a
  malformed `require` or `replace` (an invalid version or one whose major does not fit the module
  path), an unclosed block or a bad quoted string is an error (exit 2), as
  in Go; the arguments of the other directives (`go`, `toolchain`, `exclude`, `retract`, …) decide
  nothing that is sent and are not checked. The `GOPRIVATE` matching is a port of Go's `path.Match`.
- `POST /v1/querybatch` in blocks of up to 1000 queries; a result with `next_page_token` is asked
  again with the token. Details (`GET /v1/vulns/<id>`) only for the advisories that hit, once each.
- Withdrawn advisories are ignored. Aliases are folded: a `PYSEC-…` that a `GHSA-…` of the same
  package already names is not reported twice (GHSA ids come first).

## Output

One tab-separated line per finding on stdout:

```text
<lockfile>  <ecosystem>  <package> <version>  <id>  <severity>  fix <version>  <group>
```

- severity: the advisory's label (`LOW`, `MODERATE`, `HIGH`, `CRITICAL`), `INFO:<kind>` for
  RustSec notices (`unmaintained`, `unsound`), `CVSS` when only a vector is given, else `UNKNOWN`.
- fix: the fixed version of the range the installed version is in, else the lowest fix above it,
  else `-` (for Go as OSV writes it: no `v`, possibly a pseudo-version or `+incompatible`; Go
  versions compare by SemVer precedence, so a pseudo-version is a pre-release ordered by its
  timestamp). The daily digest of coord-watchdog shows the highest of these per package version
  ("höchster Fix"): a hint, not a proven upgrade target (an advisory's ranges can reopen later).
- group: for `uv.lock` how the project reaches the package: `main` (runtime), a dependency group
  (`dev`, `docs`, …) or `extra:<name>`, comma-separated when several and not `main`; for npm `dev`
  for `"dev": true`, else `main` (`devOptional` is also an optional dependency of a runtime package); for Go `main` or
  `indirect`; for Cargo `-` (Cargo.lock does not record dev-dependencies).

A summary line goes to stderr. `--json` prints one document instead: `lockfiles`, `packages`,
`findings` and `allowed` (each with `aliases`, `summary`, and for `allowed` the reason), `notes`,
`errors`.

Exit codes: `0` clean, `1` findings, `2` error. An error (a lockfile that cannot be read, a
network or API failure, a bad allowlist, no lockfile found) always gives `2`, also when nothing was
found, so an incomplete run never reads as clean. On a network or API failure no finding is
printed; an unreadable lockfile still lets the other lockfiles report.

## Allowlist

`--allowlist FILE` (TOML; the shipped [`allowlist.toml`](allowlist.toml) is the one coord-watchdog
uses):

```toml
[[allow]]
id = "GHSA-xxxx-xxxx-xxxx"   # or an alias of it
package = "paramiko"          # optional
lockfile = "*/ops-deploy/uv.lock"   # optional glob
reason = "why it stays open"
expires = 2027-03-01
```

`id`, `reason` and `expires` are required; an unknown key or a missing field is an error (exit 2).
An allowed finding moves to `allowed` and does not count. From the day after `expires` the entry
allows nothing and stderr (`notes` in JSON) names it.

## Daily run

[coord-watchdog](../coord-watchdog/README.md) runs `lock-audit --json` once a day on studio
(`DAILY_HOST`) over `LOCK_AUDIT_PATHS` (the infrastructure repos and `podcast` under `~/projects`;
`tools/vault-migration` of ops-control is excluded because it belongs to the password migration)
with this allowlist, and sends one line per package version with a new advisory (`Lock-Audit: neue
Sicherheitsbefunde`, a note on the work-app item `coord-watchdog`, no herdr popup). A finding
already reported is not reported again while it stays; an error is reported once as "Lock-Audit
unvollständig", keeps the known findings and is retried every hour.

## Tests

```sh
cd tools/lock-audit && python3.14 -m unittest discover -s tests -t .
```

Hermetic: small lockfile fixtures and a fake OSV transport (more than one block, page tokens,
withdrawn advisories, aliases, network errors, dev groups, the allowlist, a go.mod with direct,
indirect, replaced, locally replaced and `GOPRIVATE` modules, Go syntax and version forms).
