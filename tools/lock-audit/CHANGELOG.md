# lock-audit changelog

## Unreleased

- `go.mod` (scout L 1210, bundle 10): `require` lines and blocks are checked as ecosystem `Go`,
  group `main` or `indirect`, versions canonicalized as Go does. A `replace` by another module
  checks the replacement, one by a local directory is never sent. Go modules are sent only when Go
  reports its default configuration for the module directory (`go env -json -changed=false`, Go
  1.23+: no `GOPRIVATE`/`GONOPROXY`/`GONOSUMDB`/`GOFLAGS`, no workspace, modules on, the default
  `GOPROXY`, `GOMOD` this file, the local Go is the toolchain a build uses) and there is no
  `vendor/`; otherwise, without `go` on PATH, and on Windows every requirement is counted as not
  checked. A path Go could not download and an excluded required version are withheld too. The
  fix of a Go advisory is picked by SemVer precedence (pseudo-versions are pre-releases); the other
  comparison ignores a `v` prefix and build metadata. A malformed go.mod (also an invalid version)
  or a failing `go env` is an error (exit 2). An error of a lockfile parser now names the lockfile.
  Before, Go advisories (recorder, delve) were only found by hand.
- New tool (scout G 1209, bundle 5): checks the registry packages of `uv.lock`, `Cargo.lock` and
  `package-lock.json` against OSV `querybatch` in blocks, fetches details only for hits, ignores
  withdrawn advisories and folds aliases; one line per finding with id, severity, fix version and
  dependency group (`main`, `dev` or another uv group, `extra:<name>`; `-` for Cargo). Exit 0
  clean, 1 findings, 2 error; `--json`; an allowlist with reason and expiry date. In a git checkout
  only tracked lockfiles count. Only packages of pypi.org, crates.io and registry.npmjs.org are
  sent; another or an unknown registry (an npm entry without `resolved`) is counted in a note and
  never sent; npm lockfileVersion 1, a lockfile without a `packages` map and a malformed installed
  record (neither `"link": true` nor a version) are errors (exit 2). Run daily by coord-watchdog. Stdlib only
  (Python 3.11+), no new dependency.
