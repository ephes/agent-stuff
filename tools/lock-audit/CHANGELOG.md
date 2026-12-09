# lock-audit changelog

## Unreleased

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
