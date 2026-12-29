# lock-audit

Checks lockfiles against [OSV](https://osv.dev) so security updates are found without Dependabot
(its alerts are off for these repositories). For a few packages it also reads the advisories in their
GitHub repository, because OSV does not have them (below). Python 3.11+ stdlib only, plus `gh` with a login
for those.

```sh
python3.14 tools/lock-audit/bin/lock-audit ~/projects/fastdeploy ~/projects/graphyard
python3.14 tools/lock-audit/bin/lock-audit ~/projects/ops-control --exclude '*/vault-migration/*' --json
python3.14 tools/lock-audit/bin/lock-audit uv.lock --allowlist tools/lock-audit/allowlist.toml
python3.14 tools/lock-audit/bin/lock-audit --go-public ~/projects/podcast/apps/recorder/go.mod
```

Arguments are lockfiles or directories. `package-lock.json` must be lockfileVersion 2 or 3
(npm 7+) with a `packages` map; a version 1 file, and an installed record that is neither
`"link": true` nor has a version, are errors (exit 2). In a directory that is the top of a git checkout only the
tracked `uv.lock`, `Cargo.lock`, `package-lock.json` and `go.mod` files count (an untracked nested copy or a
vendored tree does not); other directories are searched recursively, skipping `node_modules`,
`.venv`, `target` and the like. When lockfiles are discovered in a directory given above it, one
below a `vendor/` directory is skipped, tracked or not (a vendored dependency's own manifest); a
lockfile or directory given explicitly is always read. `--exclude GLOB` (repeatable) leaves out matching paths.

If Git cannot list a checkout’s tracked files (also when its `.git` is broken inside another checkout), the audit and preview skip that checkout, report its
path and exit 2. A missing or unreadable tracked lockfile also gives exit 2 unless excluded. Both
modes continue with the remaining inputs, including readable lockfiles in the same checkout.
In a sparse checkout, use `--exclude` for intentionally omitted lockfiles. An invalid input
path or an unreadable subdirectory (unless excluded) also gives exit 2 while valid inputs are still processed.

Audit and preview read TOML packages from an array of tables. uv version 1 accepts
`[[package]]` and the older `[[distribution]]` spelling. Each record needs a name and a
recognized source. Registry records also need a version. Cargo accepts unversioned lockfiles
and format versions 1–4, including the historical `[root]` crate. Each crate needs a name
and version. An omitted Cargo source denotes a local crate. Package names, supplied versions
and source locations must be nonblank strings. Every dependency a record lists needs a package
record in the same file with that name and, where given, that version. Its source is not compared:
uv and Cargo shorten it by rules of their own.

A misspelled package array (even alongside valid records), a table of the wrong type or an
incomplete registry record gives
exit 2 and a file-specific error. The audit sends no packages from that file and continues with
other inputs. Workspaces without members can omit the package array. Cargo can still record unused
patches, and uv can still record resolver options and environment markers. A valid local-only project completes with exit 0 and zero queryable packages.

## Offline preview

```sh
python3.14 tools/lock-audit/bin/lock-audit --preview --json ~/projects/fastdeploy ~/projects/graphyard --exclude '*/archive/*'
```

`--preview` uses the audit's file selection, parsers and `--go-public` setting without
contacting OSV. Each row gives the lockfile path, ecosystem, and counts of package records
eligible for an OSV query (`queryable`) and held back by the parser's privacy rules
(`withheld`). Packages ignored by the parser do not count. The same package in two files
counts in each. JSON output contains `mode: "preview"`, the rows in `lockfiles` and any
`errors`. Exit 0 means the preview completed. An empty selection or input error gives
exit 2. A lockfile that fails to parse appears in the errors and other readable files
still have rows. A supplied allowlist is validated locally before file selection. An invalid allowlist (also one
with unknown top-level keys such as `[[allows]]`) gives exit 2 and no lockfile rows. The
tracked-file scan disables Git's `core.fsmonitor`, so no hook configured in a checkout runs.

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
- go.mod names no registry, and a private module looks like any other path, so only the caller can
  say the modules are public: Go modules are sent only with `--go-public` ("these go.mod files
  hold only public modules"; never pass it for a tree with private Go modules). Without it every
  requirement is counted as not checked and never sent. Even with it, a path Go could never
  download (`module.CheckPath`: e.g. no dot in the first element) and a required version the
  go.mod itself `exclude`s (Go builds another one) are withheld the same way.
  Versions are canonicalized as Go does (`v1.2` is `v1.2.0`, build metadata dropped except
  `+incompatible`) and go to OSV in that form (`v1.2.3`, `v8.1.3+incompatible`, pseudo-versions;
  OSV answers them like the bare form). The Go standard library and the `toolchain` line are not
  checked: the line is only the lowest toolchain, not the one that builds. An unknown directive, a
  malformed `require` or `replace` (an invalid version or one whose major does not fit the module
  path; also in `exclude`), an unclosed block or a bad quoted string is an error (exit 2), as in
  Go; the arguments of `go`, `toolchain`, `retract` and the like decide nothing that is sent and
  are not checked; `/* */` comments are an error and `module` may be a block, as in Go. A
  workspace (`go.work`), a vendor tree or `GOFLAGS` are not looked at: the
  audit reads the go.mod as it stands.
- `POST /v1/querybatch` in blocks of up to 1000 queries; a result with `next_page_token` is asked
  again with the token. Details (`GET /v1/vulns/<id>`) only for the advisories that hit, once each.
- `gh api repos/<repository>/security-advisories` for each package of the next section that a lockfile
  contains. GitHub learns the repository name, not the version. `gh` uses its own login (or `GH_TOKEN`);
  the audit neither reads nor stores the token.
- Withdrawn advisories are ignored. Aliases are folded: a `PYSEC-…` that a `GHSA-…` of the same
  package already names is not reported twice (GHSA ids come first).

## Advisories OSV does not have

OSV takes the advisories of PyPI packages from GitHub's global database and from PyPA. An advisory
that a project publishes only in its own repository gets there late or never: on 2026-12-29 OSV had
none of the twelve Wagtail advisories of 2026-10-20 and 2026-12-07 and answered "nothing" for 8.0.1
and 8.1. `uv audit` and `pip-audit` have the same gap.

`GITHUB_ADVISORIES` in `lock_audit.py` therefore names packages whose repository is read as well.
A package belongs there only if the gap is proven: its repository has published an advisory of at
least medium severity that covers a version locked by an audited project as a runtime dependency
(group `main`), and OSV does not report it. On 2026-12-29 a comparison of all PyPI packages in the
audited `uv.lock` files that name a GitHub repository found 15. Tools used only for development (tox,
virtualenv, jupyterlab and others) have the same gap and are left out on purpose.

For npm the group does not count: a site's bundled code often stands under `dev` as well. On 2026-12-29 a
comparison of the 885 npm packages in the owner's lockfiles, which come from 602 GitHub repositories, found 18;
`vue` is listed as well because it always comes with `@vue/shared`. Left out: `esbuild` (its advisory is about the
Deno module and withdrawn in the global database) and `electron`, `glob`, `highlight.js` and `prettier` (their
hand-written ranges only seem to cover the locked versions). Cargo and Go packages were not compared.

- An advisory that OSV already gives for the package version (same id or CVE) is not reported twice.
  The allowlist works as for OSV findings. The details are at
  `https://github.com/<repository>/security/advisories/<id>`; osv.dev does not know the id.
- The affected versions are free text. `>= 1.0, < 1.2`, `<7.0.10, 7.1-7.4.3, 8.0` and `= 1.2.3` are
  understood, for npm also `>= 7.0.0 < 7.5.16`, `7.0.0 < 7.29.0; 8.0.0 < 8.9.0` and `3 <3.1.3 || 4.x
  <4.2.4` (there `7.4` stands for every 7.4.x), and a range with both ends decides alone. The
  patched versions decide where the range has one end (`<7.0.10, <7.4.4, <8.0.1` does not cover
  7.4.5; for npm a fix counts for its whole major version unless a higher one of it is patched too
  or the range itself ends in it) or cannot be read. A text that cannot be read counts as covering
  every version without a fix, and the JSON `summary` starts with `(affected versions not
  readable)`: a finding too many, never a gap.
- An entry of an advisory is skipped only if it clearly names another package (another ecosystem, or
  another name in the same one). One without a usable name counts as the repository's own package.
- A failed request, a malformed answer or a repository without any published advisory is an error
  (exit 2, `INCOMPLETE`): the findings of OSV are still printed, none from GitHub. One audit needs up to 32
  requests. With a login GitHub allows 5000 per hour. Without one `gh` refuses the request; where it only cannot
  read its login (the locked keychain of an SSH session on macOS) it asks without, and GitHub stops it
  after 60 requests per hour and address. coord-watchdog tries again an hour later.

## Output

One tab-separated line per finding on stdout:

```text
<lockfile>  <ecosystem>  <package> <version>  <id>  <severity>  fix <version>  <group>
```

- severity: the advisory's label (`LOW`, `MODERATE`, `HIGH`, `CRITICAL`), `INFO:<kind>` for
  RustSec notices (`unmaintained`, `unsound`), `CVSS` when only a vector is given, else `UNKNOWN`.
- fix: the fixed version of the range the installed version is in, else the lowest fix above it,
  else `-` (for Go as OSV writes it: no `v`, possibly a pseudo-version or `+incompatible`). Go,
  crates.io and npm versions compare by SemVer precedence (build metadata has none; a Go
  pseudo-version is a pre-release ordered by its timestamp), PyPI versions by PEP 440 as
  `packaging` orders them (dev < a < b < rc < release < post, a `+local` version after its public
  one). The daily digest of coord-watchdog shows the highest of these per package version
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
found, so an incomplete run never reads as clean. On a failure of OSV no finding is
printed; an unreadable lockfile still lets the other lockfiles report. If OSV repeats a page
token for the same ecosystem, package and version, or supplies a nonempty token of the wrong
type, the audit stops with exit 2. In JSON output,
`errors` names the affected package version and `findings` is empty. The same applies
when a result on any page is not an object, its `vulns` field is present but is not a list,
or a list entry lacks a nonblank string `id` that is valid Unicode. Both `{}` and `{"vulns": []}` are valid empty results.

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
A finding moves to `allowed` if any entry matches its advisory ID or alias, optional package and
lockfile glob, and is valid through the audit date (`expires` is inclusive). Among valid matches,
the report uses the reason with the latest expiry, breaking ties by reason in lexicographic order.
Only OSV `aliases` identify the same advisory. An OSV `upstream` reference links separate
advisories. Allowing the upstream ID leaves the downstream finding visible to the daily watchdog.
Every expired entry appears on stderr (`notes` in JSON), including one covered by a renewal.
The note ends with `(matches nothing; remove it)` when the entry matches no finding in this audit.

## Daily run

[coord-watchdog](../coord-watchdog/README.md) runs `lock-audit --json` once a day on studio
(`DAILY_HOST`) over `LOCK_AUDIT_PATHS` (the owner's repositories with a lockfile under `~/projects`; those with a
private name through `LOCK_AUDIT_MORE_PATHS`; with `--go-public` since their Go modules are public, `LOCK_AUDIT_GO_PUBLIC`;
`tools/vault-migration` of ops-control is excluded because it belongs to the password migration)
with this allowlist, and sends one line per package version with a new advisory (`Lock-Audit: neue
Sicherheitsbefunde`, a note on the work-app item `coord-watchdog`, no herdr popup). A finding
already reported is not reported again while it stays; an error is reported once as "Lock-Audit
unvollständig", keeps the known findings and is retried every hour.

## Tests

```sh
cd tools/lock-audit && python3.14 -m unittest discover -s tests -t .
```

Hermetic: small lockfile fixtures and a fake OSV and GitHub transport (more than one block, page tokens,
withdrawn advisories, aliases, network errors, dev groups, the allowlist, a go.mod with direct,
indirect, replaced, locally replaced, excluded and undownloadable modules, with and without
`--go-public`, Go syntax and version forms, repository advisories with their hand-written ranges,
failures and the call of `gh`).
