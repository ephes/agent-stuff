# model-floor changelog

## Unreleased

- Admit the Daybreak model `gpt-6-sol` on a line that names Daybreak (owner brief
  2026-12-15: OpenAI retired the Daybreak aliases and no model from 6.2 up serves Daybreak). The
  same id elsewhere, and every other old id on such a line, is still reported. Unnumbered examples
  no longer name the retired Daybreak alias.
- Retry a changed or short read once on the opened file and exit 2 if the
  retry also changes or ends early. Atomic saves can leave a complete opened
  version available to the scan.
- Exit 2 when Git returns an unterminated path record.
- Exit 2 when a directory walk cannot list a directory or Git reports on
  stderr that its listing is incomplete. Unrelated Git stderr output, such as
  xcrun cache warnings in sandboxes, does not fail the scan.
- Reject a dangling `.model-floor-allow` symlink with exit 2.

- Exit 2 with the affected path when opening or reading a scan input fails.
  Keep skipping files already absent when a directory scan opens them and
  symlinks that do not resolve, such as loops.
- Reject unreadable, nonregular or invalid UTF-8 allowlists and bound their
  size and glob count before scanning.
- Skip nonregular files without blocking and enforce the 2 MB limit even
  when a file grows during the scan.
- Report failed or timed-out Git enumeration as a scan error. Keep the
  directory walk for targets outside a checkout root.

- Compare long version components without interrupting the scan or losing
  findings later in the input.
- Preserve Git filename bytes when scanning and escape diagnostic paths so
  unusual filenames stay on one output line.
- New tool: `model-floor-check` reports OpenAI model ids below GPT-6.2
  (`gpt-6.1-*`, `gpt-6-*`, `GPT-6 Sol`, `gpt-5*` and older) outside history
  (`CHANGELOG*`, `docs/archive/`, `docs/plans/`, `docs/specs/`,
  `docs/review-cycle-log.md`, `.model-floor-allow` globs, `model-floor: allow`
  line and `model-floor: allow-file` file markers). Its suite runs the check
  over the agent-stuff checkout (owner rule 2026-11-18: no model below 6.2).
