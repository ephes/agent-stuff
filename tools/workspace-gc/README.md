# workspace-gc

Inventories the git checkouts agents leave under `~/workspaces` and removes only
the ones that are provably safe to lose, plus the empty workspace directories
that removed checkouts leave behind. It also empties the Claude app's
side-session notes folder of files older than 14 days (see
[Side-session notes](#side-session-notes)). Dry run by default. Python 3.11 or newer,
stdlib only, no dependencies. When `python3` on the PATH is older (atlas: the
login PATH finds `/usr/bin/python3`, 3.9), `bin/workspace-gc` runs itself again
under the newest working `python3.N` on the PATH (N from 20 down to 11). It
tries the next candidate if an interpreter cannot start, fails the Python 3.11
version check, or takes more than five seconds to answer. If none works, it
stops with an error before inspecting anything.

```sh
~/projects/agent-stuff/tools/workspace-gc/bin/workspace-gc            # text report (dry run)
~/projects/agent-stuff/tools/workspace-gc/bin/workspace-gc --json     # same, as JSON
~/projects/agent-stuff/tools/workspace-gc/bin/workspace-gc --apply    # remove class A and empty workspace directories, prune stale worktree entries
~/projects/agent-stuff/tools/workspace-gc/bin/workspace-gc remove <path>           # what would happen to one checkout
~/projects/agent-stuff/tools/workspace-gc/bin/workspace-gc remove --apply <path>   # guarded removal of one checkout
~/projects/agent-stuff/tools/workspace-gc/bin/workspace-gc remove --apply --bundle <path>   # class B: local bundle first, then remove
~/projects/agent-stuff/tools/workspace-gc/bin/workspace-gc report --out-dir DIR [--work-item SLUG]           # dry run, written to DIR
~/projects/agent-stuff/tools/workspace-gc/bin/workspace-gc report --apply --out-dir DIR [--work-item SLUG]   # the scheduled job
```

`report` is the scheduled command. It does the same run as the default command
(`--apply` goes through the same code, with the same refusal and the same
re-checks per removal), but writes the result to `DIR/latest.txt` and
`DIR/latest.json` and, with `--work-item`, upserts that work-app item. See
[The scheduled job](#the-scheduled-job).

Sizes in the text report, the summary line and the work-app request are
human-readable like `du -h` (`512K`, `27M`, `1.3G`); `--json` keeps the raw
`kb` numbers.

## What each run looks at

Every run takes a fresh inventory. No saved report is reused. For every git
checkout under the roots (default `~/workspaces`, depth 3, symlinks never
followed), it records:

- the kind of checkout: a linked `worktree`, or a standalone `clone`;
- dirty state, counting untracked files; stashes (clones only, because a
  worktree's stashes live in its owning repository); and linked worktrees;
- branch, last commit, and the newest git or directory activity;
- **containment.** It checks whether every local commit (HEAD for a worktree;
  HEAD, branches and tags for a clone) is reachable from a branch or tag of the
  project's **network** remote, read live with `git ls-remote`. Local-path
  remotes (a clone of another checkout) are followed to the network remote,
  and their object stores are borrowed read-only through
  `GIT_ALTERNATE_OBJECT_DIRECTORIES`. If a remote tip's object is missing,
  other local repositories with the same root commit are consulted the same
  way. If tips are still missing and some commits are not covered, every
  branch and tag of the remote is fetched into a private bare scratch
  repository under `$TMPDIR` (once per URL and run, deleted at the end of the
  run), and the count is repeated with its objects borrowed the same
  read-only way. Nothing is ever fetched into a checkout. Only if the fetch
  fails, or `--no-fetch` is given, does the result stay "containment
  unknown", not "unpushed". A clone with no remote at all is resolved through
  a repository with the same root commit;
- **supersession hints.** For each listed unpushed commit (up to 8 per
  checkout) the report says whether the remote's default branch has a commit
  with the same patch id (`git cherry`) or the same subject, e.g.
  `[same patch on main; same subject as main 335a535]`. The default branch
  comes from `ls-remote --symref`; its objects come from the checkout or the
  scratch fetch. Hints are information for the owner and never change a
  class (the merged-content rule below does its own check);
- `objects/info/alternates`: which repositories borrow objects from which.
  Every object store below the roots and the main checkouts (`~/projects`) is
  scanned to depth 6, including bare repositories and clones nested in other
  checkouts. Dependency payload directories and keep-listed paths are skipped,
  and a keep-listed lender's own alternates file is not opened. A directory
  that cannot be listed, or an unreadable alternates file, means nobody can
  tell who borrows from a clone, so no clone is removable;
- blind spots for `git status` and `rev-list`: index entries flagged
  assume-unchanged or skip-worktree, submodules, and grafts. Replacement refs
  are ignored (`GIT_NO_REPLACE_OBJECTS`), and fsmonitor and the untracked
  cache are turned off;
- in use: a herdr pane (`herdr pane list`) or a process working directory
  (`lsof`) anywhere in the checkout's top-level workspace directory;
- work-app items whose `worktree` field covers the path, closed items
  included (`work items --json`, with `~/.config/work/env`; skipped if that
  file does not exist). Work servers that list `worktree` answer this with the
  item list alone; for a list row without the `worktree` key (a server from
  before that field) the item is read with `work show --json <slug>`, one
  request per item. The item list must be provably complete. Servers before paging cap
  every list at 500 rows without saying so, so 500 rows without a `count` is
  treated as incomplete. With a paging server the `work` CLI follows every
  page; the result is incomplete if it says `truncated`, still carries a
  `next_cursor` (an older CLI that printed only the first page), has a `count`
  larger than the rows it returned, or has malformed (non-integer or negative) `count`/`truncated`
  fields. An incomplete list is reported as `work error (work items
  truncated: showing N of M ...)`, blocks `--apply`, and makes every checkout
  without a listed active item class D ("work item list incomplete"); the
  same holds when the work source fails outright;
- size (`du`), regenerable payloads with sizes (`build`, `.build`,
  `DerivedData`, `.venv`, `node_modules`, `target`, `dist`, ..., and any
  virtualenv, i.e. an ignored directory with a `pyvenv.cfg` such as
  `.venv311/`), device backups (`.cache/device-db-backups`,
  `device-preservation-*`), and ignored files that are *not* regenerable
  (for example a non-empty `db.sqlite3`, `.envrc`, benchmark `results/`). See
  [Regenerable ignored files](#regenerable-ignored-files).

## Regenerable ignored files

An ignored file or directory makes a checkout class C unless it is
regenerable. Regenerable are:

- a path component in the built-in name list (`__pycache__`, `.cache`,
  `.pytest_cache`, `site`, `.ansible`, ...) or matching `*.pyc`, `*.log`,
  `*.egg-info`, ...;
- a path matched by the built-in anchored patterns `tests/test_database.sqlite3*`
  (pytest-django's reusable test database and its fingerprint), `/uv.lock`,
  `test-media/` and `ansible/collections/`;
- anything inside a virtualenv (a directory with `pyvenv.cfg`);
- an **empty** entry: a 0-byte regular file, or a real directory holding
  nothing but directories and 0-byte regular files (no symlinks, at most
  2000 entries). A 0-byte `db.sqlite3` or an empty `var/piper/` is
  regenerable; a dev database with content is not;
- the extra patterns from `--regenerable PATTERN` (repeatable) and from the
  file `~/.config/workspace-gc/regenerable` (`--regenerable-file`, one
  pattern per line, `#` comments; it does not exist by default):
  - a plain name without `/` matches any path component, as before
    (`db.sqlite3` would match every dev database, so prefer a path);
  - a pattern with a `/` is anchored at the checkout root, like
    `.gitignore`: each component is a glob for exactly one path component
    (`*` never crosses a `/`), a leading `/` only anchors, and a trailing `/`
    matches directories only. A path inside a matched directory matches too.
    Examples: `tests/test_database.sqlite3*`, `cli/src/dds/_assets/*`,
    `.stage/`, `apps/ios-player/*.xcodeproj/`;
  - either form can be scoped to one repository as `REPO:PATTERN`, where
    REPO is the name of the network remote's repository
    (`git@github.com:ephes/podcast.git` -> `podcast`), e.g.
    `podcast:apps/ios-player/Rust/`.

A directory matched by a pattern (built-in or extra) that contains a `.git`
entry anywhere, i.e. a nested repository, is never regenerable. Below a
built-in name (`.cache`, `build`, `.build`, a virtualenv, ...) a nested
repository, bare or not, is found by the walk over everything a removal would
delete: the checkout is class C then and is never removed automatically, also
when a tool made the repository (SwiftPM's `.build/checkouts`, uv's
`git-v0`). Look at it, delete it by hand, and the next run removes the checkout.
Only uv's empty `.git` marker file (see
[Workspace directories without a checkout](#workspace-directories-without-a-checkout)) does not count.

Git reports a wholly ignored directory once (`var/`). If the directory as a
whole is not regenerable, the directory is walked on disk (not through git,
which leaves out `.git` metadata) and every entry that is not a real
directory - files, symlinks, symlinks to directories - must be regenerable
itself, so a pattern can name paths deeper than the directory git reported.
A `.git` entry anywhere in it, an unreadable directory or more than 200000
entries makes it unique. The removal re-check
evaluates the same rules again right before removing.

## Classes

| Class | Meaning | Examples |
|---|---|---|
| A | removable | clean, nothing unique, every commit on the network remote, idle; a branch whose work is merged (below); a closed or merged legacy Codex job clone (below) |
| B | removable after bundle | like A, but some commits are on no network branch or tag; they are listed. Only `remove --apply --bundle` removes it (see [Class B: local bundles](#class-b-local-bundles-never-archive-branches)) |
| C | needs owner | dirty, stash, device backups, non-regenerable ignored files, a nested git repository, hidden index flags, submodules, grafts, an unfinished rebase or merge, read-only or unreadable parts, no or unreachable network remote, containment unknown, keep-listed, not inspectable |
| D | keep | in use, referenced by an active work item, work item list incomplete or unreadable, recently active (default 48h, `--min-idle-hours`), owns linked worktrees, objects borrowed by another repository, main checkout |

Merged content. A branch merged by rebase, cherry-pick or squash leaves the
checkout's own commits on no remote branch, although the integration branch
holds the same files. Such a checkout (clone or worktree, not a Codex job
clone, which has its own rule below) is class A when every commit on no
network branch or tag is on HEAD (a clone has no other local branch or tag
with such commits) and on the remote's default branch (named by its symbolic
`HEAD` and under `refs/heads/`; a detached remote `HEAD` counts for nothing)
or on `develop`, every path that HEAD changed since its merge base with that
branch has exactly HEAD's mode and object id, and is absent where HEAD
deleted it. The comparison reads the trees (`git ls-tree -r`), so it is
byte-exact and covers modes, symlinks and gitlinks; no diff, text conversion
or whitespace rule is involved. Shallow and partial clones are never compared
(a shallow history can hide the real merge base, a partial clone would fetch
missing trees into the checkout), nor are path names with a line break or
that are not UTF-8. The checkout's commits and intermediate states
are not kept, its resulting files are. Everything else is checked as for any
class A, including the idle threshold. The reason reads `merged: N local
commit(s) on no remote branch or tag, and every file they change is identical
on main`. A branch whose files the integration branch changed again later,
or a merge that resolved conflicts differently, stays class B. A git error in
the comparison only means that the rule does not apply; running out of the
step or run time limit makes the checkout class C ("not inspectable") as for
any other inspection. The removal re-check repeats the comparison against a
fresh `ls-remote` (and refuses if the integration branch moved during the
comparison), requires the same number of commits on no remote (also
when they have been pushed since) and, for a clone, the same branches and
tags as at the inventory, and refuses otherwise. (On 2026-12-15, 26 of the 291
class B checkouts on the Studio had every commit on main with the same patch.)

A work item counts as active unless its stage is `merged`, `installed`,
`accepted` or `dropped`. A closed item's worktree is reported as a note.

Codex job and scout clones. Codex workers can push their commits directly to
the integration branch. A job clone whose HEAD, local branches and tags are
fully reachable from live remote branches or tags follows the ordinary class A
rules, including `--min-idle-hours`. A local `codex-q/` or `impl/` branch is
covered as soon as its commit is reachable there, even when the branch name
exists only in the clone. The removal re-check confirms containment again.

A Codex job clone with unpublished commits is normally class B. For file-mode
jobs (`ws-cx-<job>/<repo>`, `<job>` starts with `cx-`), a clerk's `merged.txt`
or `dropped.txt` entry can establish that the work is superseded. These files
live in `~/workspaces/ws-work-planning/coordination/codex` (`WORKSPACE_GC_CODEX_DIR`
overrides), with lines `<job>\t<repo>\t<merge sha | reason>`. The record must
name the repository from the network remote and every unpublished commit must
be on HEAD. A historical clone whose clerk merged a rebased copy and deleted
the remote `codex-q/` branch can also qualify. It needs a remote-tracking ref
for that branch, the branch must be gone from the remote, every unpublished
commit must be on HEAD, and the remote's default branch or `develop` must
contain each patch (`git cherry`). Superseded clones follow the class A guards
with `--codex-idle-hours` (default 6) as their idle threshold.

A scout clone (`ws-cx-scoutN/<repo>`, read-only, nothing unique)
follows the usual class A rules, but stays class D until `scoutN.out` in the
coordination directory has a `## Runner closeout`; after that its idle
threshold is `--codex-idle-hours` as well. The removal re-check verifies
`merged.txt`/`dropped.txt` again when the inventory relied on a close record.
If unpublished commits remain, it requires the same branches, tags and
unpublished commits, all unpublished commits on HEAD, and all remote tips
available locally. For the historical deleted-branch rule it repeats
`ls-remote` and `git cherry`. For a scout clone it reads `scoutN.out` again.
The reason (`closed Codex job
clone: <job> is merged <sha>`, `merged legacy Codex job clone: ...`,
`finished scout round N clone`) is in `latest.txt`; a job clone kept in class
B gets a note saying why.

**From the coordination cutover** (plan `coord-state-work-app`; the host switch
`~/.config/coordination/source` says `workapp`, `WORKSPACE_GC_COORD_SOURCE` overrides it, missing
= file mode as above, kept for the two-week rollback window) the closed/finished facts come from the
work app instead of the directory (`workspace_gc/coordsource.py`, `work run show <name> --json`): a
job counts as closed only when its run has `cleanup=released` (`merged <sha>` or `dropped …`; the
repository is the run's), a scout clone `ws-cx-scoutN` counts as finished when run `scoutN` has
ended, and implementation runs of the new runner (`ws-impl-<job>`) are handled like `ws-cx-<job>`.
A run the work app does not know, or a work app that cannot be read, supplies no close record
for superseding unpublished commits or qualifying its leftover workspace directory for the
shorter stale threshold. For fully published job clones, Git containment is checked independently
of the run's release record. Work-item and process guards still apply.
`WORKSPACE_GC_WORK_ENV` and `WORKSPACE_GC_WORK_LEDGER` name the work CLI's env file and ledger as
for the work-item report.

Keep-list: nothing is built in. Paths or globs can be added with `--keep` or in
`~/.config/workspace-gc/keep` (one per line, `#` comments). Keep-listed
checkouts are class C and are **not inspected at all**. No git command or `du`
runs on them, their alternates are not read, and local-origin chains and
root-commit lookups do not enter them. A worktree whose owning repository is
keep-listed is not removable, and that repository is never pruned. One
consequence: a keep-listed clone that borrows objects from a candidate clone
would go unseen. Keep-list whole workspaces, not single repositories, when
that matters.

At each destructive boundary, checkout, empty-directory and husk removal refresh
read-only work claims, herdr panes and finally process working directories.
Earlier protections are retained conservatively, including workspace-parent
claims; incomplete sources refuse removal. Each candidate costs a full work-item
list read and a pane read: there is deliberately no stale refresh cache. Older
work servers may require one detail read per item. Dry runs use one snapshot.
Direct remove_checkout callers must supply Signals with work configuration to
include work-claim protection; the CLI always does so.

## Class B: local bundles, never archive branches

A class B checkout is removed only one at a time, with

```sh
cd ~ && ~/projects/agent-stuff/tools/workspace-gc/bin/workspace-gc remove --apply --bundle <path>
```

It runs the local re-checks of a class A removal first (clean, no hidden
state, nothing undeletable, HEAD unchanged), then writes what the removal
would lose to a full git bundle in the local archive:

- path: `~/workspaces-archive/<YYYYMMDD>/bundles/<path below the root>.bundle`
  (`--archive-dir DIR` or `$WORKSPACE_GC_ARCHIVE_DIR` replace
  `~/workspaces-archive`). A destination that resolves into the checkout, a
  root or a main root is refused, in the dry run as well, before anything is
  created; the check compares file identities (device and inode of every
  ancestor), so a symlink or a case alias cannot get around it. A
  `.refs.txt` lies next to it (`<ref> <sha>` per line, the checkout path in the
  first line). An existing bundle is never overwritten; another bundle of the
  same path on the same day is `.2.bundle`, `.3.bundle`, ...;
- content: HEAD, and for a clone every local branch and tag; for a linked
  worktree its checked-out branch (the owning repository keeps its other
  branches). The bundle has no prerequisites, so it restores without the
  network remote;
- verified before it is moved into place: `git bundle verify` in a fresh
  empty repository of the same object format, a fetch of every bundled ref
  there (every object is read and connected), and the bundled refs equal the
  checkout's. The bundle's directory and every directory above it are synced
  before the checkout is touched.

Then the usual re-checks of a removal run (network remote, in-use sources,
ownership, refs unchanged), except that commits on no network branch or tag
no longer refuse it as long as the checkout's refs are exactly the bundled
ones (missing remote tips still refuse: containment unknown). Right before the
deletion, after the last local scan, the refs are compared with the bundle
once more, and the bundle must still be the verified regular file (same
inode, no symlink) outside the checkout and the roots. If a re-check refuses,
the checkout stays and the bundle stays too (the message names it, or says
that it is no longer the verified file). Without `--bundle` a class B checkout is refused as
before; the dry run (`remove --bundle <path>`) names the bundle path and
writes nothing. The scheduled job never bundles: class B stays until an agent
or the owner decides it can go.

Nothing is pushed. Never make a checkout removable by pushing its commits to
the project's remote as archive or backup branches: the cleanup run of
2026-12-15 pushed 592 `wsarchive/20261215/...` branches to 19 GitHub
repositories, which set off failing CI runs; they were moved into bundles
(`~/workspaces-archive/20261215/bundles/`) and deleted on GitHub. Pushing a
branch that is real work in progress to its normal branch name is still
fine.

Restore one ref:

```sh
git fetch ~/workspaces-archive/<YYYYMMDD>/bundles/<ws>/<repo>.bundle 'refs/heads/<branch>:refs/heads/<branch>'
```

## Loose files in the roots

Files directly in a root (for example `~/workspaces/common-template-brief.md`,
the coordinator's brief template) are not workspaces: no rule here looks at
them, no run removes, moves or archives them, and `--apply` leaves them alone
whatever their age. A cleanup of `~/workspaces` by hand leaves them in place
too (the 2026-12-15 cleanup had moved the brief template into the archive; it
is back).

## Empty workspace directories

Removing a checkout leaves its workspace directory (`~/workspaces/ws-x/`)
behind. Every run also lists the direct children of the roots that hold
nothing: no file (a `.DS_Store` counts as a file), no symlink, only empty
directories, all on one filesystem. `--apply` removes them bottom-up with
`os.rmdir`, which cannot delete content: if anything has appeared in the
directory, the call fails and the directory stays. The check and the removal
both walk the tree through directory descriptors that do not follow symlinks,
so a directory swapped for a symlink stops the removal, and only the
directories the last check saw are removed: one created or replaced after it
stays, with its workspace. Directories with
content are not listed and never touched. A tree of more than 200 empty
directories is left alone.

An empty directory is kept, and listed with the reason, when

- it is named `ws-work-planning`, or it, a directory in it, or a path below it
  (a plain path, existing or not; a glob such as `ws-*/repo` when its leading
  segments match the directory and more follow) is on the keep-list;
- a process or herdr pane has its working directory in it. All three ownership sources
  are read again before each directory is removed; any failed read keeps it;
- an active work item names a worktree in it;
- it, or a directory in it, was created or changed less than 6 hours ago
  (`EMPTY_DIR_MIN_AGE_HOURS` in `workspace_gc/empties.py`). A worker may be
  about to clone into it. The age is the newest of creation, modification and
  status-change time.

The list is taken before the checkouts are removed, and removing a checkout
changes its workspace directory. So a directory emptied by a run is removed by
a later run, once it is 6 hours old.

## Workspace directories without a checkout

Every run also lists the direct children of the roots that hold no checkout
(none found by discovery) and are not empty, for example the review logs,
`review-*` directories and `.cache/uv` that a workspace keeps after its last
checkout is removed. For each it reports the total size, how much of it is
workspace-level caches (`.cache/uv`, `.cache/uv-tools`, `.cache/uv-tool-bin`, `.cache/prek`,
`node_modules`), the number of other files, the top-level entries with sizes,
any git repository found anywhere inside (deeper than discovery looks), and
why it must not be touched (in use, an active work item, keep-listed or the
protected `ws-work-planning`; keep-listed and protected ones are not
inspected). Apart from the case below this is a report for the owner: the
tool never removes such a directory.

A directory that holds nothing but those workspace-level caches (no other
file, no git repository inside, nothing unreadable), is not kept for any of the
reasons above and has had no directory change for `--min-idle-hours` (default
48h) is `cache-only, removable`. With `--apply` the run deletes its cache
directories (`.cache/uv`, `.cache/uv-tools`, `.cache/uv-tool-bin`, `.cache/prek`, `node_modules`),
each re-checked right before (fresh inspection and all ownership sources
read again). The empty shell stays and is removed by the empty-directory rule
once it is 6 hours old.

A directory named `ws-*` is `stale, removable` when it has no git repository outside
`.cache/uv` (uv's git checkouts; a linked worktree, i.e. a `.git` file or
symlink that may point elsewhere, is never exempt, wherever it is; uv's
marker files, empty `.git` files in uv's
`sdists-vN` bucket whose parent holds a regular `CACHEDIR.TAG` starting with
the standard signature `Signature: 8a477f597d28d172789f06886806bc55`, are no
repository at all (an invalid or missing tag keeps such a `.git` a repository); any other `.git` file counts as one), is not kept for any of the reasons above (a keep-list entry
naming anything inside it counts), has nothing unreadable (a directory, or a file outside the
workspace caches, the owner cannot read), and nothing in it
(files and directories) changed for `--min-stale-hours` (default 72; 0
disables the rule). Finished Codex work without any git repository left in
it (not even in `.cache/uv`) gets `--codex-stale-hours` (default 6;
0: `--min-stale-hours` applies) instead, shorter or longer:
`ws-cx-<job>` and `ws-merge-<job>` when `merged.txt` or `dropped.txt`
lists the job, and `ws-cx-scoutN` when `roundN.archived` exists in the
coordination directory (in work-app mode: the run is `cleanup=released`,
also for `ws-impl-<job>`, resp. run `scoutN` has ended) (the report says which, `codex_finished` in
`latest.json`); `--min-stale-hours 0` turns this off as well. A
`ws-cx-scoutN` without `roundN.archived` is kept whatever its age (`scout
round N not archived`): `autoround.sh` writes that marker only after it has
copied the round's report and bundle lists to the reviews directory
(`roundN.queued` alone does not count: before 2026-11-18 an empty round got
it without archiving). uv's `.git`
marker files (as above: the empty `.git` in a `sdists-vN` bucket next to a
valid `CACHEDIR.TAG`) are not checkouts for discovery either; any other `.git` file is. Other tool caches with
git repositories (prek, pre-commit, cargo, Homebrew taps) keep a directory
(the Codex brief therefore asks for `UV_CACHE_DIR=<workspace>/.cache/uv`, the
exempt place, when uv's shared cache is blocked). With `--apply` the run deletes the whole directory,
review logs and notes included, after a fresh inspection and a fresh read of
all ownership sources, through directory descriptors that do not
follow symlinks. Directories with a git repository elsewhere are never
touched. Every removed path and size is listed under "Removed in this run" in
`latest.txt` and in `husks_removed` in `latest.json`.

In the file pipeline, the runner, `autoround.sh` and the clerk used
`remove --apply --codex-idle-hours 0` to remove finished clones. Released
jobs qualify their leftover directories (logs, reviews, caches) for the
shorter stale threshold once no checkout remains. Age is measured from the
newest change inside the directory, so the first run after release may
already remove one.

The summary line (also the work item's next action) ends with the number of
top-level directories under the roots and their approximate size.

## Side-session notes

The Claude desktop app writes the notes of side sessions to
`~/Library/Application Support/Claude/side-session-notes/<session family>/`
and never cleans that folder up. It is only a pass-through: a side session's
results go into a repository (`ops-meta/reviews`) before it ends (agent-stuff
coordination rules). So `scan --apply` and `report --apply` (the scheduled job)
remove, after the workspace cleanup,

- every file in that folder and its subdirectories (on the same file system,
  up to 64 levels deep; see below), whose modification time is older than
  `--notes-max-age-days` (default 14). A symlink counts as a file with its
  own modification time and is removed, never its target;
- then every subdirectory that is empty afterwards and either lost something
  in this run or was itself last changed before that age. A young empty
  subdirectory (a new session family) stays, and so does the folder itself.

Without `--apply` the run only counts: the text report has a section
`## Side-session notes` with the files and empty subdirectories that would go,
and the summary line adds `N side-session note files older than 14 days
removable (size)`. After an applied run the section and the summary line say
what was removed; `latest.json` and `scan --apply --json` carry the numbers
under `side_notes`. The walk goes through directory descriptors and never
follows a symlink; a configured folder that is itself a symlink (also spelled
`dir/` or `dir/.`), missing or not a directory is reported and left alone. It
stays on the folder's file system and goes at most 64 levels deep; a
subdirectory beyond either limit is listed as an error. A file that cannot be removed is
listed as an error and counts as skipped (exit code 1). A refused run (in-use
sources incomplete) removes no notes either, and a run out of time leaves them
for the next run.

`--notes-dir DIR` sets the folder (default: `$WORKSPACE_GC_NOTES_DIR` when set,
else the path above); `--notes-max-age-days 0` turns the sweep off. Both
hosts that run the scheduled job (Studio and atlas) have the folder, and the
job uses the default there. The tests point `WORKSPACE_GC_NOTES_DIR` at a
nonexistent path (`tests/__init__.py`), so no test reads or sweeps the real
folder.

## The scheduled job

The Studio runs `workspace-gc report --apply --out-dir
~/.local/state/workspace-gc --work-item workspace-gc-report --lock-wait 600`
every day at 08:00, 14:00 and 20:00 (LaunchAgent `de.wersdoerfer.workspace-gc`,
managed in the owner's dotfiles). Atlas runs the same job since 2026-12-02
(its `atlas-run.sh` merge clerks left hundreds of `ws-merge-*` folders there),
with the work item `workspace-gc-report-atlas` so the two hosts do not
overwrite each other's summary; a run missed while atlas sleeps follows on
wake. `--lock-wait 600` is the `report` default
now; the job passes it explicitly because it runs whatever
`~/projects/agent-stuff` has checked out, which may predate that default.
Daily, because a class D checkout becomes class A once it has been idle for 48
hours. The job

- removes class A checkouts and empty workspace directories as described here,
  and prunes stale worktree entries. It never touches classes B, C and D;
- removes side-session notes older than 14 days (see
  [Side-session notes](#side-session-notes));
- removes nothing at all when an in-use source cannot be read (see below). The
  report then starts with `REFUSED`, the exit code is 2, and the work item is
  handed to the owner;
- writes `latest.txt` and `latest.json`: what was removed in this run (count
  and disk), then what remains, with the reasons for B and C. A class A
  checkout that failed a re-check stays listed under A with that reason, and
  the exit code is 1;
- sets the work item's next action to the one-line summary, and withdraws the
  approval requests that earlier, report-only versions of the job opened.

The job checks the UTF-8 byte count and syncs each staged file before any
replacement. It replaces JSON first and the linked text second, then syncs the
output directory before updating the work item. A failure before replacement
preserves both previous files. On publication failure, the diagnostic shows
which files were replaced or left unchanged, marks a file whose rename raised
as "replacement uncertain" (on a network file system the rename may still
have taken effect), and states whether directory sync failed or was never
attempted. If text replacement fails after JSON replacement, the JSON shows
the current run with unconfirmed durability and the text is most likely the
previous one.
The command emits the current report to stdout, skips the work item update,
and returns 1 for an otherwise successful run. A refused run still returns 2.

To preview what the next run would do, run the same command without `--apply`
and with another `--out-dir` and no `--work-item`, so the last real report
stays in place:

```sh
~/projects/agent-stuff/tools/workspace-gc/bin/workspace-gc report --out-dir "$(mktemp -d)"
```

A checkout that must survive needs one of these: its path in the `worktree`
field of an active work item, an entry on the keep-list, or the uncommitted or
unpushed work that makes it class B or C.

## Run time limits and the run lock

A run is bounded, so a slow filesystem, a stalled remote or a very full
`~/workspaces` cannot keep the daily job busy for more than a day (the run
started 2026-11-11 08:00 was still going after 29 hours: every clone removal
walked all of `~/workspaces` and `~/projects` again for borrowed objects,
~50s per walk under load, for hundreds of clones).

Pass finite, nonnegative numbers to `--step-timeout`, `--max-runtime`, and
`--lending-ttl`. The run limit must also fit in seconds. Zero disables the
step or run limit and makes the borrowed-objects walk run for every removal.

- **One step per checkout** (`--step-timeout SECONDS`, default 600): the
  inspection of one checkout, and the re-checks before one removal, are each a
  step. Filesystem walks check the deadline once per directory, git and du get
  at most the time left. A checkout whose inspection runs out of time is class
  C ("not inspectable: inspection ran out of time"); a removal whose re-checks
  run out of time is skipped. The deletion itself (`git worktree remove`, or
  emptying a clone) never runs under a deadline, so a limit never stops it
  half-way.
- **The whole run** (`--max-runtime MINUTES`, default 180, counted from the
  start of the process): checkouts not inspected by then are class C,
  removals not started by then are skipped ("not removed in this run: run
  time limit reached"), and so is everything after them that has not started:
  the informational local-remote notes, `git worktree prune` per repository,
  and the scan and the removal of each empty or stale workspace directory.
  The report is written as usual. With `--apply` the summary line says
  `stopped early: run time limit reached`, `latest.json` has `"stopped"`, and
  the exit code is 1; a scan cut short is listed as `INCOMPLETE:` in the
  report and under `"incomplete"` in `latest.json`. What can run past the
  limit is the one item under way (bounded by its step or its own timeouts,
  and a deletion is never interrupted), the reading of the in-use sources
  (below) and the report's work-app update.
- **Remote lookups are shared** by every checkout of a URL (`ls-remote`, the
  default branch, the scratch fetch) and their failures are cached for the
  run, so they run under their own timeout and the run deadline, not under
  what is left of the step of whichever checkout asked first.
- **One borrowed-objects walk per `--lending-ttl SECONDS`** (default 600)
  instead of one per removed clone. A repository that starts borrowing a
  clone's objects (`git clone --shared/--reference`) less than that long
  before the clone's removal can be missed (the age counts from the start of
  the walk); `--lending-ttl 0` walks for every
  removal as before. A walk that fails or runs out of time refuses the clone
  removals until the next walk.
- **Network waits are bounded:** `ls-remote` 45s, a scratch fetch 300s, ssh
  with `ConnectTimeout=15` and `ServerAliveInterval=15` (when no ssh command
  is configured), HTTP(S) transfers abort below 1 KB/s for 30s, and the
  in-use sources keep their own limits (herdr 30s, lsof 60s, work app 120s).
- **Bounded parallelism:** `--jobs` (default 8) is limited to 1-32.
- **Run lock** (`--lock-file`, default
  `~/.local/state/workspace-gc/workspace-gc.lock`): `report` and every
  `--apply` take an exclusive `flock` before reading anything. A second run
  first waits for it, up to `--lock-wait SECONDS` (finite; default 1800 for
  `remove`, 600 for `report`, 0 for `scan --apply`; never longer than what is
  left of `--max-runtime`), checking every 5 seconds. If it is still held then,
  the run prints `BUSY, nothing done: another workspace-gc run holds ... (pid
  N, locked since ...)`, writes no report and exits 3; the time is when that
  holder took the lock, not when it started. The holder details are
  best-effort. A process interrupt while writing them closes the lock
  descriptor before propagating. Why the waits: before 2026-11-18 a runner's
  or clerk's removal that met the daily run failed at once and left the
  checkout behind (`LEFT ... BUSY` in hundreds of Codex reports); until
  2026-11-26 the scheduled `report --apply` gave up at once when such a
  removal held the lock for a few seconds, and skipped the whole run. The
  kernel releases the lock when the holder exits, however it exits, so a
  killed run leaves nothing to clean up. Lock release attempts to close its
  descriptor once, even if unlocking fails. If both operations report OS
  errors, release reports the unlock error. The CLI writes release errors to
  stderr and preserves the command's exit status or original exception.
  A lock file that cannot be opened for lack of permission (a sandboxed run) ends
  the run with `REFUSED, nothing done: cannot open the run lock` and exit 2.
  A dry-run `scan` takes no lock.

## Removal guards

Checkout removal repeats local dirty/HEAD/hidden/ignored/stash/worktree
preconditions after remote and ownership verification; clones also compare
branch/tag refs. Linked worktrees do not compare shared sibling refs. Clone deletion binds the
inspected device/inode to an opened parent/child descriptor, empties only that
pinned directory, and checks its name again before rmdir. These guards refuse
substitutions and late local changes; they do not make concurrent filesystem
writes atomic.

`--apply`, `report --apply` and `remove --apply` remove class A checkouts only
(the first two also empty workspace directories). Each removal re-checks the
following immediately before acting, and skips the checkout if any check fails:

- the path is a canonical, non-symlink directory strictly inside a root and
  not inside a main root, and it is still the top level of the checkout;
- `git status --porcelain -uall` is empty, no device backups exist, and HEAD
  has not moved;
- no index flags, submodules or grafts have appeared, and no non-regenerable
  ignored file has appeared;
- the containment check is repeated with a fresh `ls-remote` (no cache) and,
  if remote tips are missing locally, a fresh scratch fetch. Any git error,
  any unreachable remote (even when another remote covers HEAD) and any
  missing remote tip that leaves commits uncovered counts as unknown. That
  means skip, never a number;
- clones only: there is no stash and no linked worktree, and no repository
  under the roots or main roots borrows the clone's objects;
- an exhaustive walk of everything the removal would delete, including
  payload directories, finds every directory readable, writable and
  searchable, finds no traversal error, no nested git repository and no
  device backup. So a
  read-only checkout is reported and never partially deleted. The one
  exception is a read-only directory inside a **Go module cache**, see
  [Read-only Go module caches](#read-only-go-module-caches).

Worktrees are removed with `git worktree remove` (never `--force`), so git also
refuses one that changed in the meantime. The branch stays in the owning
repository. Clones are emptied through pinned directory descriptors and then removed with `rmdir`, which does not follow
symlinks. After removals, `git worktree prune` runs on the repositories that
own the inventoried worktrees and on the clones under the roots.

`--apply` and `report --apply` refuse to run when an in-use source (herdr, processes, work app)
failed, returned partial results (`lsof` exiting non-zero, a truncated work
item list), or was turned off
with `--no-*`. A source that does not exist on this
machine (no herdr, no work env file) is tolerated.

No running herdr server counts as no herdr panes, not as a failed source:
when `herdr pane list` fails with the JSON error code `server_not_running`,
herdr is reported as `absent (not running, treated as no panes: ...)` and the
run goes ahead with the process and work-app signals unchanged. If the error
message names the server socket, workspace-gc connects to it first; only a
missing socket file or a refused connection confirms that nothing listens.
Every other herdr failure (another error code, unparsable output, a timeout,
a socket that accepts connections or cannot be reached) still refuses the run.
Only the default herdr session's socket is consulted, as before.

`remove <path>` does not apply the idle guard by default (pass
`--min-idle-hours`), because it is meant for a coordinator closing out an item
right after its merge. Superseded Codex job clones and finished scout clones
use `--codex-idle-hours` (default 6 for `remove` too). The removal re-checks
the supersession or scout closeout and applies the other removal guards.

Limits: an agent that works in a checkout without a herdr pane, and without a
process whose working directory is in it, is detected only through the work
item's `worktree` field and the idle guard. Record worktrees on their items.

Husk and cache-only removal bind the freshly inspected workspace to its device
and inode. Cache-only removal also pins every selected cache and its parent
components, opens and validates all selections before deleting any of them,
and empties the admitted descriptors. A replaced workspace, cache parent or
cache directory (including a symlink substitution) causes refusal. The
snapshot taken before the fresh inspection must match the workspace and cache
identities that inspection walked, and must be unchanged after it; a rename
away and back, or caches added or removed meanwhile, cause refusal. Names are
checked again before removing the emptied directories. Fresh live-use checks
still run for every candidate; concurrent filesystem writes are not atomic.

Husk/cache admission refuses nested directories on a different device
(`st_dev`) without descending into them. Immediately before deletion, a
second walk through pinned descriptors checks the entire workspace, propagates
unreadable-directory errors and refuses device boundaries before deleting or
unlocking anything; it never opens directory symlinks. A workspace on a different device from its root is also
refused. The whole candidate stays on refusal. These checks do not detect
same-device bind mounts; those need separate platform support. They also do
not make concurrent mount or filesystem changes atomic with deletion.

## Read-only Go module caches

`go mod download` makes the directories of its module cache read-only (mode
0555) on purpose, so a plain recursive delete of a checkout or a workspace
directory that holds one (`.cache/go-mod`, `go/pkg/mod`, ...) stops half-way
with "Permission denied". A Go module cache is regenerable, so:

- the deletion walk does not count a directory as a blocker when it only
  misses the owner write bit, is owned by the current user, and is an
  extracted module of a Go module cache: at or below a `<module>@<version>`
  directory, not under the cache's own `cache/`. A Go module cache is
  recognised by its layout, not its name: a directory below the checkout or
  workspace directory (never that directory itself) holding `cache/download`
  (real directories, not symlinks);
- with nested caches the outermost one counts, in the deletion walk and in
  the unlock below alike;
- right before the delete of a checkout (clone or worktree), those
  directories get `u+w` (`chmod -R u+w` limited to them), walking through
  directory descriptors without following symlinks; this walk only runs
  when the deletion walk let such a directory through. A stale workspace
  directory removed whole gets the same treatment, before anything in it is
  deleted, when the inspection right before the removal found a directory
  without the owner write bit in it. Nothing else is ever chmodded, and a read-only
  directory anywhere else still keeps the checkout in class C ("cannot be
  deleted safely"). If `git worktree remove` refuses afterwards, the module
  directories stay writable; Go only reads them.

The Go module cache still has to be ignored and regenerable for the checkout
to be class A: `.cache/` is a built-in regenerable name, other locations need
a pattern (for example `REPO:go/`).

## Tests

```sh
cd ~/projects/agent-stuff/tools/workspace-gc
python3.14 -m unittest discover -s tests -t .   # 3.11 or newer
```

The tests build temporary repositories. A private `GIT_CONFIG_GLOBAL` rewrites
`git@net.test:` to local bare repositories, so the "network" remote,
`ls-remote`, clone and push all work offline. They cover the classes, the
local-origin chain and alternates handling, tag containment, missing remote
tips, the keep-list, every removal guard under changed facts, the complete,
capped, truncated and paged shapes of the work item list, listed `worktree`
versus the per-item fallback for older servers, the scheduled command
(applied, refused, dry run), empty-directory removal with its guards, the
regenerable rules (empty entries, anchored and repository-scoped patterns,
virtualenvs), the scratch fetch (resolves containment without touching the
checkout, also in the removal re-check), supersession hints, the
workspace directories without a checkout, and bounded runs (step and run time
limits, the shared borrowed-objects walk, git cut off at a deadline, network
stall limits, `--jobs` bounds and the run lock), and read-only Go module
caches (made writable only inside the cache, symlinks not followed), and the
side-session notes sweep (`tests.test_notes`: age cut-off, emptied and young
subdirectories, symlinks, a folder that gains content, refusal, time limit,
failed removals).

Partial apply runs retain successful removals and report each failed prune or
attempted empty/husk cleanup. Such runs exit 1; initial signal refusal exits 2.
Expected keeps are not failed attempts. JSON includes prune_errors and skipped
cleanup outcomes; text reports the same errors. Independent safe cleanup
continues after a prune failure. The run indexes successful removals by path
once and excludes them from both the remaining checkout list and the prune
targets, preserving the order of each list.

Git safety commands remove inherited repository/object/index/namespace redirection
and command-line config injection variables. Explicit global/system config-file
selection and transport settings (GIT_SSH_COMMAND, GIT_SSH, SSH_AUTH_SOCK) remain
supported; each command receives its own environment copy. Caller alternates
are supplied only through the explicit wrapper argument. Local file URLs decode
URL paths once, accept empty/localhost authority, and refuse remote authorities,
queries, fragments, ambiguous double-leading-slash URL paths or invalid UTF-8/NUL paths.
Plain filesystem paths retain their existing semantics.

Timed Git commands run in an owned process group. Timeout or interruption sends
SIGTERM, allows a short lock-cleanup grace period, then kills remaining group
members and performs a bounded wait for Git (without draining inherited pipes); the caller's process group is never
signalled. Diagnostics are bounded. Direct wrapper contracts (environment copies,
argv boundaries, alternates and failures) run with `python3.14 -m unittest
tests.test_git` from this directory.

Human reports escape terminal controls and line separators in every data field;
structured JSON retains original paths, reasons and subjects. The human display
projection is not reversible; use JSON for exact identifiers. Class totals cover
remaining checkouts; removed_kb covers successfully removed checkouts only, while
husks_removed records whole-directory and cache-only bytes separately. Removed
husks are not also counted as remaining stale/cache-only candidates. Skipped
counts include failed attempted cleanups and prune errors, excluding initial
keeps. Refused runs report no removals; no-size scans may report zero sizes.
Report contract tests run with `python3.14 -m unittest tests.test_report`.

## Changes

See [CHANGELOG.md](CHANGELOG.md).
