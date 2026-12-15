# model-floor

<!-- model-floor: allow-file - this page lists refused ids as examples. -->

Reports OpenAI model ids below GPT-6.2 in active configuration. Owner rule
(2026-11-18): no OpenAI model older than 6.2 is used anywhere in the agent
tooling, except the Daybreak model (see **What counts**). Python 3 stdlib only.

```sh
tools/model-floor/bin/model-floor-check .                     # this repository
tools/model-floor/bin/model-floor-check ~/.local/share/chezmoi --allow 'private_dot_config/client/coordination/reports/*'
tools/model-floor/bin/model-floor-check path/to/run.sh path/to/COMMON.md   # single files
```

Output: one line per finding, `path:line: id: text`. Exit 0 clean, 1 findings,
2 a usage error or incomplete scan, such as an invalid allowlist, a
Git enumeration failure or a file that could not be read.
Diagnostic paths escape backslashes (except on Windows, where they separate
path components), non-printable characters and undecodable filename bytes
(shown as filesystem surrogate escapes such as `\udcff`).
Error diagnostics limit the displayed path to 512 characters.

## What counts

Every numbered GPT id older than 6.2, case-insensitive, with or without a
provider prefix: `gpt-6.1-sol`, `gpt-6-astra`, `GPT-6 Sol`, `openai/gpt-5.6`,
`gpt-4o-mini-transcribe`. Ids at or above the floor (`gpt-6.2-sol`,
`gpt-6.2-astra`, `gpt-7`) and unnumbered ids (`gpt-reserve`,
`codex-auto-review`) are not reported.

One id below the floor is admitted for Daybreak only (owner 2026-12-15):
OpenAI retired the Daybreak model aliases on 2026-12-18, no model from 6.2 up
serves Daybreak, and `codex-review-loop` runs Daybreak on `gpt-6-sol` with
`-c daybreak=true`. That exact id (`DAYBREAK_MODELS`, any case) is not
reported on a line that also names Daybreak; elsewhere, and every other old
id on such a line (`gpt-6-astra`, `gpt-6-sol-mini`, `GPT-6 Sol`), still is.

Major and minor components are compared numerically, including long digit
sequences, leading zeros, and Unicode decimal digits.

Only `gpt-<number>` ids are recognized. Older OpenAI families without that
form - the o-series (`o3`, `o4-mini`), `codex-mini-latest`, spellings such as
`gpt5` or `GPT 6.1` - pass unreported, because their short names collide with
ordinary text. A clean result therefore proves the absence of old `gpt-N`
ids, not of every older OpenAI model; the review harnesses themselves accept
only their pinned model, so no unnumbered id can run a review.

## What is history

Model ids in history name what ran at that time and stay as written:

- `CHANGELOG*` anywhere, `docs/archive/`, `docs/plans/`, `docs/specs/` and
  `docs/review-cycle-log.md` (paths relative to the scanned directory);
- the globs in a `.model-floor-allow` file at the scanned directory (one per
  line, `#` comments) and in `--allow GLOB` arguments;
- a line carrying `model-floor: allow` (a test fixture that proves an old id
  is refused);
- a file whose first five lines carry `model-floor: allow-file`.

The optional `.model-floor-allow` must be a readable regular UTF-8 file
of at most 65,536 bytes with at most 256 glob entries. Blank lines and
comments do not count toward the entry limit. An absent allowlist is optional.
A dangling allowlist symlink is invalid configuration and exits 2 before any
files under that directory are scanned.

At the top of a git checkout only tracked and new, not ignored files are
scanned (`git ls-files --cached --others --exclude-standard`), so local
scratch output that `.gitignore` covers does not count. Git path records
retain their original bytes under the platform's filesystem encoding policy.
An empty listing is valid. Each path record must end with a NUL byte,
and an unterminated record causes exit 2.
If Git enumeration fails, times out or reports on stderr that its listing is
incomplete (`warning: could not open directory`, `error:` or `fatal:`), the
scan reports the error and exits 2, even if Git produced a partial listing.
Other stderr output, such as the macOS xcrun shim failing to write its cache,
is ignored.
Elsewhere the whole tree is walked, skipping `.git`, virtual environments,
`node_modules` and caches. A directory listing error also exits 2.
Both scans check for regular files on the opened
handle and skip binary files and files over 2 MB, including files that grow
past the limit during the read.
For a file within its size limit, including the allowlist, the scanner
checks size and modification and change times on the opened handle before
and after reading. A change or an early end of file triggers one retry from
the start of that handle. If the retry also changes or ends early, the scan
reports the affected path and exits 2. An atomic replacement can leave the
opened file readable and stable, so a scan already in progress can use that
complete version.
Files missing when a directory scan tries to open them are skipped, as are
ordinary scan-input symlinks that do not resolve (dangling or looping). Other
open errors and read errors report the affected path and exit 2. Explicit
file targets also exit 2 if they disappear before opening.

## Tests

```sh
cd tools/model-floor && python3.14 -m unittest discover -s tests -t .
```

`tests/test_model_floor.py::TestRepository` runs the check over the whole
agent-stuff checkout, so the suite fails as soon as a pre-6.2 id lands outside
history.
