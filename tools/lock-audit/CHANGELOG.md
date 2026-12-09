# lock-audit changelog

## Unreleased

- New tool (scout G 1209, bundle 5): checks the registry packages of `uv.lock`, `Cargo.lock` and
  `package-lock.json` against OSV `querybatch` in blocks, fetches details only for hits, ignores
  withdrawn advisories and folds aliases; one line per finding with id, severity, fix version and
  dependency group (`main`, `dev` or another uv group, `extra:<name>`; `-` for Cargo). Exit 0
  clean, 1 findings, 2 error; `--json`; an allowlist with reason and expiry date. In a git checkout
  only tracked lockfiles count. Run daily by coord-watchdog. Stdlib only (Python 3.11+), no new
  dependency.
