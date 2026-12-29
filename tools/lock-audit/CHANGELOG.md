# lock-audit changelog

## Unreleased

- Repository advisories are read for 19 npm packages too (among them `ws`, `vue`, `undici`, `tar` and `minimatch`): OSV
  did not have them, so `ws` 8.23.1 passed as clean with four open advisories of high severity. The ranges are understood as
  npm projects write them (`>= 7.0.0 < 7.5.16`, `7.0.0 < 7.29.0; 8.0.0 < 8.9.0`, `3 <3.1.3 || 4.x <4.2.4`).
- They are read through `gh api`, with the login of `gh` (5000 requests per hour instead of 60). The audit never sees
  the token. When GitHub cannot be read, the run still ends with exit 2 and `INCOMPLETE`, but now shows OSV's findings.

- The audit also reads the advisories published in the GitHub repositories of 15 PyPI packages
  (`GITHUB_ADVISORIES`, among them Wagtail, urllib3, Starlette and django-ninja), because OSV does not
  have all of them: Wagtail 8.0.1 and 8.1 passed as clean although seven advisories were open. A
  failed, malformed or empty answer is an error (exit 2), an unreadable version range is reported as a finding.

- The shipped allowlist holds its first entry: CVE-2026-137940 (Pillow `ImageMath`, no fixed
  version yet, unused in the audited repositories) until 2027-03-31. Other Pillow advisories
  still report.

- Audit and preview report malformed uv and Cargo package tables as file errors (exit 2)
  and continue checking valid inputs. Historical uv distribution tables and Cargo root
  crates are recognized, including projects with only local packages. A dependency without
  a package record of its name and version is an error too.

- Keep OSV advisories linked by `upstream` separate in audit results. An exception for the
  upstream advisory leaves the downstream advisory reportable. True aliases still fold together.

- Audit and preview now report an incomplete scan (exit 2) when Git cannot list a checkout or
  a selected tracked lockfile is missing, including in sparse checkouts. A missing input path or
  unresolvable home directory also gives exit 2 while other valid inputs still produce results.
  An unreadable subdirectory counts as incomplete unless excluded, and these errors stay in the
  report when OSV fails. A broken checkout is never answered from an enclosing repository.

- A malformed OSV result, vulnerability list or advisory ID on any page now gives exit 2
  and identifies the affected package version in text and JSON output.

- Added an offline `--preview` in text and JSON showing queryable and withheld package records per lockfile.
- An allowlist with unknown top-level keys (for example a misspelled `[[allows]]`) or an unresolvable
  `~user` path is now an error (exit 2). The tracked-file scan runs `git ls-files` with
  `core.fsmonitor=false`, so no repository-configured hook runs.

- Renewed exceptions now apply regardless of file order. Overlapping valid exceptions report a
  consistent reason, and expired exceptions still appear in the audit notes.

- A repeated OSV page token for the same package version now ends the audit with exit 2
  and an error identifying the package.

- `go.mod` (scout L 1210, bundle 10): `require` lines and blocks are checked as ecosystem `Go`,
  group `main` or `indirect`, versions canonicalized as Go does. A `replace` by another module
  checks the replacement, one by a local directory is never sent. go.mod names no registry, so Go
  modules are sent only with the new `--go-public` (the caller says the modules are public);
  without it they are counted as not checked. A path Go could not download and an excluded
  required version are withheld too. The fix of a Go, crates.io or npm advisory is picked by
  SemVer precedence (pseudo-versions are pre-releases, build metadata has none), of a PyPI
  advisory by PEP 440 order (as `packaging` orders: dev < a < b < rc < release < post, a `+local`
  version after its public one; before, `1.0.dev1` sorted above `1.0a1` and `2.0+cu121` below
  `2.0`). Lockfiles found below a `vendor/` directory are skipped
  (tracked or not). A malformed go.mod (also an invalid version) is an error (exit 2). An error of a
  lockfile parser now names the lockfile. Before, Go advisories (recorder, delve) were only found
  by hand.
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
