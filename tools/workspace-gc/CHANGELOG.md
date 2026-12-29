# workspace-gc changelog

## Unreleased

- Tests: the repositories most tests start from are built once and copied. No change to the tool.

- A run lock that cannot be opened (`Operation not permitted`, for example inside the Codex sandbox) is a
  one-line refusal with exit 2 instead of a traceback. It says to leave the checkout in place.

- A nested git repository (bare ones and linked worktrees included) anywhere in a checkout, also
  below `.cache/`, `build/`, `.build/` or in a virtualenv, makes the checkout class C, and a removal
  refuses it. Before, the built-in names hid it, and commits that were never pushed went with the
  checkout. Repositories a tool made there (SwiftPM, uv) count too; delete them by hand to release
  the checkout.

- Fully published Codex job clones use ordinary class A rules and `--min-idle-hours`,
  without a coordination close record. A local `codex-q/` or `impl/` branch can
  keep a clone in class B when it holds a commit unreachable from the live remote.
  Superseded unpublished work keeps the existing rules and `--codex-idle-hours`.

- A checkout with an unfinished rebase or merge (`rebase-merge`, `rebase-apply`, `MERGE_AUTOSTASH` in its
  git directory) is class C: `rebase --autostash` keeps the uncommitted changes only there, where
  neither `git status` nor the bundle of a class B removal shows them.

- `.cache/uv-tool-bin` is a workspace-level cache like `.cache/uv-tools`: agent-run points a
  Codex worker's `UV_TOOL_BIN_DIR` there (its sandbox cannot write `~/.local/bin`), so a
  workspace that keeps only it and the other caches is still `cache-only`.

- Class B without pushing: `remove --apply --bundle <path>` writes HEAD (a
  clone: every branch and tag) to a verified, self-contained bundle in
  `~/workspaces-archive/<YYYYMMDD>/bundles/<path>.bundle` with a `.refs.txt`
  (`--archive-dir`, `$WORKSPACE_GC_ARCHIVE_DIR`), then removes the checkout
  while its refs are still exactly the bundled ones. Nothing is pushed, an
  existing bundle is never overwritten, and a refused removal keeps the
  bundle. A destination inside the checkout, a root or a main root is refused
  (by file identity, in the dry run too), and right before the deletion the
  refs and the bundle file are checked once more. Class B is now called "removable after bundle" in the report, the
  summary line and the work item; the README says never to push archive
  branches (the 2026-12-15 cleanup pushed 592 of them and set off failing CI).
- Loose files directly in a root (such as `~/workspaces/common-template-brief.md`)
  are documented and tested as never touched by any run.

- Merged content: a checkout whose commits on no remote branch or tag are all
  on HEAD, and whose changed files (every path HEAD changed since the merge
  base) are byte-identical, with the same mode, on the remote's default branch
  or `develop` (rebase, cherry-pick or squash merges), is class A instead of
  B, with the usual guards and idle threshold. The comparison reads the trees,
  not diffs. The removal re-check repeats it against a fresh `ls-remote` and
  refuses if the commits, or a clone's branches and tags, changed. Codex job
  clones keep their own rule; a branch whose files changed again on the
  integration branch stays class B, and shallow or partial clones are not
  compared.
- `ls-remote` output (the ref listing and the symbolic `HEAD` reply) is split
  at LF only, so a ref name containing a character such as U+2028 can no
  longer be read as two refs.

- Side-session notes: `scan --apply` and `report --apply` (the scheduled job on
  Studio and atlas) also remove files older than 14 days from the Claude app's
  side-session notes folder (`~/Library/Application Support/Claude/side-session-notes`,
  which the app never cleans up), then the subdirectories left empty. The folder
  is set by `--notes-dir` or `$WORKSPACE_GC_NOTES_DIR`, the age by
  `--notes-max-age-days` (0 turns the sweep off). Dry runs count what would go;
  the text report gets a `Side-session notes` section, the summary line the
  count, and `latest.json` a `side_notes` object. Symlinks are never followed;
  a refused run or one out of time leaves the notes for the next run.

- Work-app mode for the coordination cutover (plan coord-state-work-app § 3.5): with
  `~/.config/coordination/source` = `workapp` (`WORKSPACE_GC_COORD_SOURCE` overrides) a Codex job
  clone counts as closed only when its work-app run is `cleanup=released`, a scout clone as finished
  when its run ended, and `ws-impl-<job>` workspaces of agent-run are handled like `ws-cx-<job>`. An
  unknown run or an unreadable work app releases nothing. File mode (the coordination directory)
  stays the default until the switch is flipped and for the rollback window.

- Docs: the scheduled job also runs on atlas (2026-12-02, dotfiles
  LaunchAgent), reporting to the work item `workspace-gc-report-atlas`.

- Reject nonfinite or negative `--step-timeout`, `--max-runtime` and
  `--lending-ttl` values before reading any sources. Keep zero as the way to
  disable the step and run limits or walk for borrowed objects on every
  removal.

- Filter removed paths out of the remaining checkouts and prune targets in
  linear time, preserving their order.

- Preserve both previous reports when either staging write falls short of
  the expected UTF-8 byte count.

- On report publication failure, show which files were replaced, which were
  left unchanged and which rename raised with an uncertain outcome, plus the
  status of the directory sync, before skipping the work item update.

- Sync both report files and their directory before updating the work item.
  Leave the previous report in place on staging failure and emit the current
  run's diagnostics if publication fails or its durability is uncertain.

- Preserve the command's result or original exception when releasing the run
  lock fails, and report the release failure on stderr.

- Skip unusable `python3.N` candidates during startup so an older working
  Python 3.11+ on the PATH can run the command.

- A removal under an old Python no longer deletes a clone half-way. On atlas
  the login PATH finds `/usr/bin/python3` (3.9) first, whose `shutil.rmtree`
  has no `dir_fd`: on 2026-11-27 `remove --apply` of finished cast-react
  clones unlinked their first top-level files (`LICENSE`, `justfile`,
  `uv.lock`) and then stopped with `TypeError: rmtree() got an unexpected
  keyword argument 'dir_fd'`, leaving dirty clones (class C) behind.
  `bin/workspace-gc` now needs Python 3.11: under an older `python3` it runs
  itself again with the newest `python3.N` on the PATH (N from 20 down to
  11; once: `WORKSPACE_GC_REEXEC` marks the re-run), and exits
  with an error before any inspection when none is there. The README's test
  command now names `python3.14`.

- The scheduled run no longer skips itself because a short removal holds the
  run lock. On 2026-11-26 the 20:00 run and a manual restart at 20:45 each
  exited `BUSY, nothing done` within a fraction of a second, because a
  runner's or clerk's single-path `remove --apply` had taken the lock in the
  same second, and the stale workspace directories stayed. `report` now waits
  up to 600 seconds for the lock by default (`--lock-wait`, was 0; `remove`
  still waits 1800, `scan --apply` 0). The holder note in the lock file and in
  the `BUSY` line now reads `locked since` instead of `started`: it is the time
  the holder took the lock, which misled the diagnosis.

- Retire the run lock descriptor before releasing it so a failed close cannot
  cause a later release to touch a reused descriptor. Preserve the unlock
  error if closing also reports an OS error.

- Release the run lock before propagating an interruption while writing
  holder details, so a surviving caller can acquire it again.

- No running herdr server no longer blocks every run. Since the Studio reboot
  of 2026-11 no herdr server ran, `herdr pane list` failed with
  `server_not_running`, and every `report --apply` and `remove --apply` was
  refused (2152 removable checkouts, about 709 GB, piled up). That error code
  now means no herdr panes: herdr is reported as `absent (not running, treated
  as no panes: ...)`, after a direct connect to the named socket confirms that
  nothing listens there. Every other herdr failure still refuses the run.

- On 2026-11-18, finished file-flow work accounted for 954 top-level directories
  (about 526 GB) in `~/workspaces`. Superseded job clones and finished scout
  clones use `--codex-idle-hours` (default 6) instead of `--min-idle-hours`.
  The file-flow runner, `autoround.sh` and the clerk passed 0 to `remove`.
  `ws-cx-<job>`/`ws-merge-<job>` of a closed
  job and `ws-cx-scoutN` of an archived round (`roundN.archived`, written by
  `autoround.sh` after copying the report and bundle lists) are stale after
  `--codex-stale-hours` (default 6) instead of 72, but only when no git
  repository at all is left in them (not even in `.cache/uv`); a
  `ws-cx-scoutN` without `roundN.archived` is kept. uv's marker files (the empty `.git`
  in uv's `sdists-vN` bucket whose parent holds a regular `CACHEDIR.TAG` with
  the standard signature; anything else stays a repository) are no longer taken for
  repositories (they made such directories "not inspectable" or blocked the
  stale rule), a `ws-cx-scoutN` without `roundN.archived` is never removed as
  an empty directory either, a closed job clone's removal re-reads its close
  record, and a linked worktree is never
  exempt inside `.cache/uv`. A file the owner cannot read (outside caches)
  keeps a directory like an unreadable directory does. `remove` waits for a
  held run lock (`--lock-wait`, default 1800 s, capped by `--max-runtime`)
  instead of exiting `BUSY` at once.

- Keep husks and cache-only workspaces containing nested device boundaries.
  Check admission and the entire pinned workspace before any deletion or
  Go-cache permission changes; refuse unreadable boundaries and workspaces
  mounted on a different device from their root. Same-device bind mounts
  remain outside this check. The deletion preflight does not open directory
  symlinks, so a link to an unreadable or remote directory inside a cache no
  longer refuses the candidate or touches the link target.

- Bind cache-only deletion to the inspected workspace, selected caches and
  parent directory identities through pinned descriptors. Refuse directory
  and symlink replacements before deleting any selected cache; recheck names
  before removing emptied directories. The removal snapshot must match the
  identities the fresh inspection walked and be unchanged after it, so a
  rename away and back around the inspection, or caches added or removed
  during it, cause refusal. A husk with unreadable parts (including
  directories that can be listed but not searched) keeps its sizes in the
  report, and a refusal names the fresh inspection's own reason.

- File-flow clone cleanup (431 of the 609 directories in `~/workspaces`, about
  377 GB in all, were `ws-cx-*` on 2026-11-16). In that flow, jobs kept their
  `codex-q/` branch local and a clerk recorded the job in `merged.txt` or
  `dropped.txt` in the coordination directory (`WORKSPACE_GC_CODEX_DIR`).
  These records can make a job clone (`ws-cx-<job>/<repo>`) with unpublished
  commits eligible for class A.
  Legacy clones whose pushed branch the clerk merged and deleted are class A
  when the branch is gone from the remote and the default branch or
  `develop` has every local commit's patch (`git cherry`). A clone whose job
  is in neither file is never removed by this rule. Scout clones
  (`ws-cx-scoutN/<repo>`) stay class D until `scoutN.out` has a runner
  closeout. The removal re-check verifies the rule again; `latest.txt` shows
  the reason.

- Read-only Go module caches no longer stop a removal. `go mod download`
  leaves its module cache with directories at mode 0555, so deleting a stale
  workspace directory with `.cache/go-mod` failed with "Permission denied"
  (4 directories on 2026-11-12), and a checkout with one was class C
  ("cannot be deleted safely"). Extracted module directories (at or below
  `<module>@<version>`) of a Go module cache (a directory below the checkout
  or workspace directory holding `cache/download`) that only miss the owner
  write bit now get `u+w` right before the delete, through directory
  descriptors without following symlinks. Read-only directories anywhere
  else still block.

- Bounded runs. The daily run started 2026-11-11 08:00 was still running after
  29 hours because every clone removal re-walked all of `~/workspaces` and
  `~/projects` for repositories borrowing its objects (~50s per walk under
  load). That walk is now shared between removals for `--lending-ttl`
  seconds (default 600; 0 restores the per-removal walk). Inspection of one
  checkout and the re-checks before one removal are each limited to
  `--step-timeout` seconds (default 600; filesystem walks stop at the next
  directory, git and du get at most the time left; the deletion itself is
  never cut off), the whole run to `--max-runtime` minutes (default 180; then
  the remaining removals are skipped and the report is written with
  `stopped early`). Scratch fetches wait at most 300s (was 900s), du 300s
  (was 600s); ssh gets keep-alives and HTTP(S) a low-speed limit. `--jobs` is
  limited to 1-32. `report` and every `--apply` take a `flock` run lock
  (`--lock-file`); a second run exits 3 with `BUSY` instead of running next to
  or queueing behind a hung one.

- Escape control characters in human reports while retaining JSON identities;
  align partial-run summaries and exclude removed husks from removable counts.

- Terminate and reap owned Git process groups on timeout/interruption and
  bound failure diagnostics; add hermetic direct wrapper contracts.

- Isolate Git repository/config injection environment variables and decode
  local file URLs correctly, including escaped spaces and Unicode.

- Preserve partial-run receipts after prune errors and return failure for
  attempted empty/husk cleanup that could not complete; expected keeps stay successful.

- Bind clone deletion to inspected directory identity and repeat local dirt,
  HEAD, hidden-state and ignored-file checks after remote/ownership reads;
  branch/tag ref comparisons apply only to clones.

- Refresh process, pane and read-only work ownership before each removal;
  retain earlier claims and refuse incomplete refreshes across all removal kinds.

- The built-in keep entry for `ws-echoport-retention-race` is removed (its work
  is saved on a branch); the keep list is now empty unless configured.

- Work items are read from `work items --json` alone when the server lists
  `worktree` (work-ledger from 414e794 on): one paged list per run instead of
  one `work show --json` per item (~900 requests and subprocesses per run).
  Rows without the `worktree` key (older servers) are still fetched one by
  one. Completeness checks, closed-item notes and `--apply` guards are
  unchanged; a malformed row is a work source error.

- `--apply` removes `ws-*` workspace directories without a checkout whole (logs and
  notes included) when nothing in them changed for `--min-stale-hours` (72),
  they contain no git repository outside `.cache/uv` and are not in use,
  referenced by an active work item or keep-listed. Removed paths and sizes
  are in `latest.txt` and `latest.json` (`husks_removed`).
- The summary line ends with the number of top-level directories under the
  roots and their approximate size.
- `--apply` deletes the workspace-level caches (`.cache/uv`, `.cache/uv-tools`,
  `.cache/prek`, `node_modules`) of workspace directories without a checkout
  that hold nothing else, are not kept (in use, work item, keep list) and have
  been idle for `--min-idle-hours` (48h). Directories with logs or other files
  stay untouched and report-only.
- Fix: a keep-list glob such as `~/workspaces/*on-device-ad*` no longer
  protects every empty workspace directory (a pattern prefix matched all of
  them, so none was removed). A glob now protects only directories it matches.
- Empty ignored entries are regenerable: a 0-byte file (an empty
  `db.sqlite3`) or a directory holding only directories and 0-byte files (an
  empty `var/piper/`). A non-empty dev database stays class C.
- `--regenerable` accepts path globs anchored at the checkout root
  (`tests/test_database.sqlite3*`, `cli/src/dds/_assets/*`, trailing `/` for
  directories only) and a `REPO:` scope (`podcast:apps/ios-player/Rust/`).
  Plain names keep matching any path component. Patterns can also be listed
  in `~/.config/workspace-gc/regenerable` (`--regenerable-file`).
- Built-in anchored regenerable paths: `tests/test_database.sqlite3*`,
  `/uv.lock`, `test-media/`, `ansible/collections/`. Virtualenvs
  (`pyvenv.cfg`, e.g. `.venv311/`) are payload.
- A wholly ignored directory that is not regenerable as a whole is checked
  file by file, so patterns can name paths deeper than the directory git
  reports.
- "Containment unknown" is resolved by fetching the remote into a private
  scratch repository (never into the checkout), in the inventory and in the
  removal re-check. `--no-fetch` turns this off.
- Unpushed commits in B and C carry a hint: same patch id and/or same subject
  on the remote's default branch. Informational only.
- New report section: workspace directories without a checkout, with total
  size, workspace-level caches (`.cache/uv`, `.cache/uv-tools`,
  `.cache/prek`, `node_modules`), other entries and any git repository
  inside. Report only; nothing is removed.
