---
name: claude-review-loop
description: Run a progress-driven, fail-closed Claude Code review gate over the current git worktree with a configurable Claude model, working in a sandboxed throwaway copy of the repository. Use for fresh-context different-family reviews before commit, including requests for Opus, Fable, Sonnet, or an explicitly selected Claude model; drive fix and re-review rounds under cross-agent-review-cycle until the last round is clean (no park, no owner question about rounds).
---

The CLI requires Python 3.10+. Invoke it as `python3 <skill>/bin/claude-review-loop`
(as in the commands below), even when the system `python3` is 3.9: the launcher
re-execs with the newest working `python3.1x` on PATH (3.19 down to 3.10),
preserving arguments. Install one of those interpreters if none is available;
the launcher then reports a one-line prerequisite error. For the unittest
suites, use Python 3.11+ (the Codex tests import `tomllib`), for example
`python3.14 -m unittest discover -s tests` from the skill directory.

# Claude Review Loop

Run a progress-driven review cycle: hand the current git worktree delta to the configured
Claude Code model as a fresh-context reviewer and read its structured verdict.
Treat unresolved Critical/Warning findings as fail-closed; treat Suggestions
proportionately and stop cycling when further review no longer adds material
value. `cross-agent-review-cycle` owns the continuation, stopping, and
containment rules for the loop around this harness. Default to `claude-opus-5-5` (Opus 5.5) at `medium` effort; select another model with `--model` or the calling
workflow's `REVIEWER_MODEL`.
The harness owns Claude's whole lifecycle (spawn, observe, kill/reap), so you never poll
a process or guess whether Claude is stuck. A hung or blocked spawned review is detected,
killed, and recorded in a structured result. Pre-spawn non-empty-run-directory
rejection and exhausted review-slot contention return only their documented
exit code/message. Independent reviews may run concurrently; the per-user slot
pool defaults to ten active Claude reviews. Baseline snapshots require Git 2.25
or newer because they use the NUL-delimited `--pathspec-from-file` interface.

The harness runs direct `claude -p` and supplies the review prompt from a prompt
file on stdin. Claude runs with `--safe-mode`, an empty setting-source list, a
strict empty MCP configuration, `--permission-mode dontAsk`, and only the
built-in `Read`, `Grep`, `Glob`, `Bash`, `Edit`, and `Write` tools, in a
throwaway copy of the repository at the reviewed state (see **Repository copy
and boundary**). It can read, search, run git and tests, and write there; it
cannot reach the source worktree or the rest of the home directory. Delegation
(`Agent`/`Task`), skills, web, notebook, background-monitor, and MCP tools are
forbidden. Do not add `--max-budget-usd`, permission bypass, or other ad hoc
launch flags; the harness owns lifecycle limits and safety settings.

## Repository copy and boundary

Before Claude starts, the harness makes `<run-dir>/workspace/repo`: a
`git clone --shared --no-checkout` of the repository, checked out at `HEAD` and
brought to the reviewed tree (the worktree with staged, unstaged and untracked
changes; the index with `--staged-only`). The reviewed changes are uncommitted
work there, so `git status` and `git diff HEAD` show them, and the history is
borrowed read-only from the source object store through
`objects/info/alternates`. The copy holds every tracked file, not ignored files
(virtual environments, build output, the usual `.env`), not untracked or locally
modified secret-looking paths (listed under `review_copy.excluded`; a modified
tracked one keeps its committed version), and not submodule contents; Git LFS files stay pointers. Hooks do
not run while it is built, and its `origin` remote is removed, so a `git push`
there has nowhere to go. It is a clone, not a worktree, so nothing is registered
in the source repository; `git worktree list` never shows it. Building the
reviewed tree writes unreferenced objects into the source repository, as
`--record-baseline` does; `git gc` collects them. The same shared module builds
the copy for `codex-review-loop` and `pi-review-loop`.

The harness deletes `<run-dir>/workspace` and the reviewer's temporary root
`/private/tmp/crl-XXXXXXXX` after the run - on success, failure,
timeout, Ctrl-C and SIGTERM (SIGTERM and SIGHUP take the Ctrl-C path, which
kills and reaps Claude first). SIGKILL cannot be caught; it leaves the copy
behind inside the run directory and the temporary root under `/private/tmp`.

Before deleting it, the harness gives the owner access to every directory
inside it again, so a reviewer that left a directory with mode 000 behind does
not keep it alive. That walk works through directory descriptors, one path
component at a time: it never follows a symbolic link and skips a directory
that changed under it, so even a process the reviewer left running cannot steer
it outside the copy. A copy that still cannot be deleted is reported on stderr
and as `review_copy.removed: false` in `result.json`; the verdict and the slice
ledger round are recorded either way.

What confines the reviewer, verified by the canary under **Verification**:

- **Bash** runs in Claude Code's OS sandbox (`failIfUnavailable`, no unsandboxed
  retry, `autoAllowBashIfSandboxed`). The reviewer's Claude gets its own
  temporary root, a fresh `/private/tmp/crl-XXXXXXXX` passed as
  `CLAUDE_CODE_TMPDIR`: Claude's Bash tool keeps its working-directory state
  there and the reviewer's commands get it as `TMPDIR`. Reads are denied for
  the user's home, `/private/var/folders` (the per-user `TMPDIR`) and the
  whole of `/private/tmp` - including Claude's shared temporary directory
  `/private/tmp/claude-<uid>`, the other Claude sessions' scratch space - and
  re-opened for `<run-dir>/workspace`, the source object store and the
  reviewer's own temporary root. Writes are allowed in `<run-dir>/workspace`
  and that root only; `/private/tmp/claude-<uid>` is also denied explicitly
  unless it holds the workspace. Every rule names one directory: macOS
  compiles all path filters of one operation into a single data object of at
  most 65535 bytes, and a list that grew with the entries of the temporary
  directories once stopped every Bash command (`sandbox-exec: data object
  length 80687 exceeds maximum (65535)`). The harness removes the reviewer's
  temporary root after the run as it removes the copy. It refuses to start
  when `<root>/claude-<uid>` would be longer than 44 bytes, because Claude
  then falls back to the shared directory. With the `CLAUDE_REVIEW_FAKE_CMD`
  test seam no Claude runs, so the root goes under the caller's `TMPDIR`
  without that limit; the unit suite also runs inside a reviewer's sandbox.
  Network is open (`allowedDomains: ["*"]`), so a test run can fetch
  dependencies. System and toolchain paths such as `/usr`
  and `/opt/homebrew` stay readable, so git, `python3` and `uv` run. Claude's
  sandbox also refuses some writes inside `.git`, even in the copy (observed:
  `git init` copying hook templates into `.git/hooks`).
- The reviewer's process gets `GIT_CONFIG_GLOBAL` and the XDG configuration,
  cache, data and state directories pointed into `<run-dir>/workspace/home`:
  the real home is unreadable, and git refuses to run when it cannot read its
  global configuration. `HOME` itself stays, because Claude needs its
  credentials.
- **Read, Grep, Glob, Edit, Write** are not sandboxed by Claude; `dontAsk`
  permission rules allow `Read` and `Edit` (which also governs `Write`) only
  under `<run-dir>/workspace`, so a call outside is refused. The harness also
  checks every file-tool target itself (see below).

What is **not** closed: the network is open, so anything the reviewer reads
could leave the machine. The copy is the user's
code and was deliberately made readable; the bundle stays redacted.

Verdicts use Claude Code's `--json-schema` structured output. Claude Code emits
an internal `StructuredOutput` transport event for that schema; it is not a
repository capability and the only allowed tool beyond the six above. The harness rejects
missing or inconsistent structured output and automatically changes the result
to `INVALID` if Claude emits any forbidden tool use. A `Read`, `Grep`, `Glob`,
`Edit` or `Write` call that targets something outside `<run-dir>/workspace` is
held until Claude
answers it: when the answer is exactly Claude's `dontAsk` permission-denial
text for that tool (one text result, nothing else), no data came back, so the call is recorded in `denied_tool_uses`, the summary prints a
`denied:` line, and the review continues. Any other answer (data, a
non-permission error, a reworded denial) or a verdict that arrives before the answer turns the
result `INVALID`. The review instruction names the working directory and asks
for relative paths, so such calls should be rare. `Bash` targets are not
checked by the monitor - a command line has no reliable target - and rely on
the OS sandbox. A Bash call Claude answers with an error is recorded in
`bash_failures` with its command, a `kind` - `sandbox` when the OS sandbox
could not start it (a `sandbox-exec:` or `bwrap:` error), `permission` when
Claude refused it, `failed` for a non-zero exit - and the first 300
characters of the error. A sandbox refusal sets `bash_unavailable` and prints
a `BASH UNAVAILABLE:` line: the verdict then rests on reading the source, so
do not report reviewer tests or commands as run, and check that the reviewer
read the source the change touches (`tool_uses`). Other failures print a
`bash:` line. Neither changes the state. Git diff collection always
uses `--no-ext-diff --no-textconv`. Secret-looking files, private-key blocks, and
high-confidence token patterns are redacted before model egress; redactions are
recorded and make a clean verdict scoped. The rules live in
`claude_review_loop/redact.py`. Secret-looking files are matched by basename:
`.env`, `.env.*`, `*.env`, `.envrc`, `.netrc`, `.pypirc`, `.npmrc`,
`.git-credentials`, `.pgpass`, `credentials.json`, `keys.txt` (the age identity
file), `*.pem`, `*.key`, `*.p12`, `*.pfx`, `*.kdbx` and `id_rsa`/`id_ed25519`/
`id_ecdsa`/`id_dsa`. Their diff is withheld, and an untracked or locally
modified one stays out of the reviewer's repository copy. Token patterns cover
private-key blocks, AWS/GitHub/GitLab/Slack/Anthropic/OpenAI/Stripe/Google/npm/
PyPI/Mailgun keys, age secret keys (`AGE-SECRET-KEY-1...`), JWTs,
`Authorization: Bearer|Token|Basic` header values, Slack webhook URLs, URL
passwords and long values assigned to secret-named keys. Token patterns apply
to the bundle only; the repository copy is not value-redacted. Read the `redactions` manifest and
confirm each entry is genuinely a secret: locals named `token` in issuance code
have been redacted as credentials, leaving holes in unchanged code. Rename the
innocent local rather than loosening the pattern - a redaction false positive is
cheap, a credential that reaches a model because the pattern was relaxed is not. Git itself runs with
`--no-optional-locks` so parallel read-only bundle collection does not contend
on optional repository locks.
Each review must remain one direct Claude context. Claude Code `Agent`
subagents, Task-style delegation, or reviewer fanout from within that context
are not allowed. Separate harness invocations may run concurrently.

## The loop (you drive this)

1. Make sure the change to review is in the working tree (staged, unstaged, and/or
   untracked). The harness bundles tracked diffs and regular text untracked
   files; symlinks are recorded as `symlink` and never followed. FIFOs, sockets,
   devices, and other special files are recorded as `not-a-regular-file`; files
   that cannot be inspected are recorded as `unreadable`. Non-UTF-8 bytes in an
   otherwise eligible untracked file are replaced with U+FFFD and recorded as an
   `untracked file` entry in `truncations`, making any CLEAN result scoped. You do
   not paste code.
   For a scoped result, inspect the complete `result.json` `skipped_files`,
   `truncations`, and `redactions` metadata first; a large skip manifest may have
   been dropped from `review-bundle.md`. Use the bundle to inspect the content
   that was actually sent.
2. Run one review:

   ```bash
   python3 ~/projects/agent-stuff/codex/skills/claude-review-loop/bin/claude-review-loop \
     --repo "$PWD" --run-dir "$(mktemp -d)/claude-review"
   ```

   This uses Opus 5.5 (`claude-opus-5-5`) at `medium` effort by default. To
   choose another installed Claude model id or alias:

   ```bash
   python3 ~/projects/agent-stuff/codex/skills/claude-review-loop/bin/claude-review-loop \
     --repo "$PWD" --run-dir "$(mktemp -d)/claude-review" --model sonnet
   ```

   The harness passes the model identifier through to Claude Code and records
   the resolved value in every result. Preserve the default unless the user or
   calling workflow requests a different reviewer.

   Add `--record-baseline` to any round you may re-review. The harness then
   snapshots the reviewed worktree state, subject to the explicit omissions
   reported below, and reports a `baseline_commit`:

   ```bash
   python3 ~/projects/agent-stuff/codex/skills/claude-review-loop/bin/claude-review-loop \
     --repo "$PWD" --run-dir "$(mktemp -d)/claude-review" --record-baseline
   ```

   Pass that commit to the next round's `--baseline-ref` (with
   `--record-baseline` again, to chain a third round):

   ```bash
   python3 ~/projects/agent-stuff/codex/skills/claude-review-loop/bin/claude-review-loop \
     --repo "$PWD" --run-dir "$(mktemp -d)/claude-review" \
     --baseline-ref "$baseline_commit" --record-baseline
   ```

   The bundle then holds only what changed since that baseline, and the prompt
   tells Claude this is a re-review of the repair delta. Without it every round
   re-sends the whole slice - each time with the repairs on top - so the
   reviewer keeps rediscovering unrelated concerns in code it already passed,
   which is how a large diff turns into an endless loop. Round 1 stays a
   whole-slice review; scope only the rounds after it.

   The snapshot is a dangling commit: no ref points at it, and your index,
   worktree and refs are untouched. It holds included worktree content as Git
   would store it. Secret-looking untracked paths and every other refused
   untracked path still do not enter at all. When a file's contents were
   redacted in the bundle, however, its raw, unredacted worktree content is
   passed to Git for the local snapshot (subject to any clean filter). `git add`
   may run a configured clean/process filter, just as diff collection already
   does. The dangling snapshot objects stay local and a later `git gc` collects
   them; omit `--record-baseline` if writing those temporary objects is
   unwelcome.

   Baseline recording fails closed before the reviewer runs when Git cannot
   read or index an included path; the harness error names the affected path
   and Git's reason. A worktree directory at an included path is excluded and
   recorded in `truncations` unless that exact path is already a gitlink in the
   index, preventing recursive inclusion or an accidental embedded-repository
   gitlink. A gitlink records only the submodule commit, so dirty content inside
   an included submodule is not captured and is reported in `truncations`.

   With `--staged-only` the baseline is the index, not the worktree, because
   that is what a staged-only reviewer saw - otherwise unstaged content nobody
   reviewed would enter the baseline and vanish from every later delta.

   A path that is two states at once - staged-deleted and present untracked,
   after `git rm --cached` - cannot be represented by one tree. It is recorded
   as absent and listed in `truncations`, and every delta round re-sends its
   body in full, because no delta can show it. `--baseline-ref` cannot be
   combined with `--staged-only`, and an unresolvable ref fails before any
   reviewer runs.

   Add `--slice-id <id>`, the same id on every round of one slice, to record
   the round in a cross-round ledger:

   ```bash
   python3 ~/projects/agent-stuff/codex/skills/claude-review-loop/bin/claude-review-loop \
     --repo "$PWD" --run-dir "$(mktemp -d)/claude-review" \
     --slice-id "hydration-lifetime" --record-baseline
   ```

   Each completed round appends one summary-safe line - counts by severity,
   finding fingerprints, model, effort, duration, baseline - to
   `~/.cache/review-loop/ledger/<slice>.jsonl` (`--ledger-dir` moves it). The
   same directory is used by `pi-review-loop`, so one slice keeps one history
   even when its rounds ran on different reviewers.
   No finding text and no repository content is stored. The harness then reads
   the slice's rounds back and reports whether the loop is still converging, on
   stdout as `LOOP: <status> - <reason>` and in `result.json` under
   `convergence`.

   This exists because the stop conditions are questions about the rounds
   together - is the required-finding count going down, has the same finding now
   survived two repairs - and a fresh context or a compacted session no longer
   holds the earlier rounds. An agent that cannot see them runs one more.

   A delta round shows the reviewer less, so give it the context that keeps the
   delta legible: state the unchanged invariants and guards around the repair in
   a `--context-file`. A reviewer shown only an incremental diff has inferred a
   host-guard bypass that the unchanged code directly above it prevents.

   `escalate` means the patches are not converging: raise the implementer's
   effort, simplify the design and keep reviewing until clean
   (`cross-agent-review-cycle`, **Review Until Clean**); it is
   not a verdict that the findings are resolved, and it exits `4` so a driver
   that only knows `0`/`1` cannot mistake it for ordinary findings. A failed
   round is not recorded: it reviewed nothing.

   To include the implementation goal, relevant instructions, or verification
   evidence, put that material in a file and repeat `--context-file <path>` as
   needed. Context is copied into `review-bundle.md` after secret redaction, so
   its top-level `Review context:` section appears before the explicit
   `Repository-derived evidence` boundary and is treated as caller-authored
   scope, instructions, and evidence. Everything after that boundary remains
   untrusted even if file content imitates a heading. The artifact remains the
   exact repository review input. An unreadable, non-regular, oversized, binary,
   non-UTF-8, or secret-named explicit context file fails the run with exit `2`;
   it is never silently omitted or replacement-decoded. Inspection and reading
   use the same verified regular-file descriptor, with no-follow opens and an
   identity check. The byte ceiling also rejects growth during preparation.

   `--run-dir` must be new or empty so no unrelated local content can enter the
   reviewer's workspace. Every concurrent invocation must use a distinct
   path; the harness enforces this with an atomic marker directory before
   writing any artifact. The command is foreground and returns a structured
   result. Do NOT background one invocation and poll it; independent agents may
   invoke separate reviews concurrently.

3. Interpret by exit code (and read `result.json`):
   - `0` -> CLEAN. If it printed `(scoped)`, the bundle skipped, truncated, or
     redacted files. Treat this as "clean within provided scope" and decide
     whether those omissions or substitutions matter. Forbidden tool use and
     delegation are detected by the harness and cannot produce exit `0`.
   - `0` -> SUGGESTIONS_ONLY. The reviewer answered ISSUES, but every finding
     is a Suggestion: the round reports nothing that blocks the commit gate.
     Make the proportionality decision below (fix in-scope Suggestions
     that materially help, record why the rest are declined) and proceed to
     the commit gate; this round is clean when no accepted Critical or Warning
     of the gate is still unverified. If you changed code for a
     Suggestion, re-review that delta first. `structured_output.verdict` stays `ISSUES`, and
     `(scoped)` means the same as for CLEAN; `result.json` reports it as
     `scoped_pass` (true for either passing state), while `scoped_clean`
     stays CLEAN-only; the slice ledger's own `scoped` flag records bundle
     scope for any state. It is never relabeled `CLEAN`.
     Only a valid, completed review can reach it: a failed review stays exit
     `2` whatever its findings say.
   - `1` -> ISSUES: at least one Critical or Warning. Fix each listed
     `[Severity] path: message`, then re-run a FRESH review (not an edit of the
     old one).
   - `2` -> failed review (INVALID / CRASHED / STALLED / STALLED_RETRY /
     PROVIDER_ERROR). This is NOT a clean review. Inspect `result.json` `error`,
     `stderr.log`, and `events.jsonl`; the usual causes are a transient provider
     stall, an unresolved merge (`diff --cc` combined output), residual ANSI
     diff data, a Git installation whose `git diff` lacks `--default-prefix`, or
     a bundle whose mandatory Diffstat plus explicit context cannot fit under
     `--max-bundle-bytes`. Non-UTF-8 bytes in repository-derived Git
     output or eligible untracked-file content are replaced with U+FFFD, recorded
     in `truncations`, and make a CLEAN result scoped rather than aborting;
     explicit caller context remains strict UTF-8.
     A PROVIDER_ERROR `error` starts with the provider status and, when Claude
     supplies one, adds its message, for example `401: Failed to authenticate:
     OAuth token revoked. ...` when the Claude login the reviewer sees is not
     valid; log in again in that environment.
     A
     non-empty-run-directory rejection occurs
     before artifacts and has no new result. Fix the cause and re-run with a
     fresh `--run-dir`. Never treat a failed review as a pass.
   - `4` -> the review completed, and the slice ledger says the loop is not
     converging: the same required finding survived two repair rounds, or the
     Critical/Warning count has not fallen across two consecutive rounds. Read
     `convergence.reason`, treat the findings like exit `1`; when the exit `4` is **confirmed** on
     the adjudicated findings (`cross-agent-review-cycle`, **Review Until
     Clean**, defines it), raise the implementer's effort one step and
     simplify the design (step 4 there). Either way continue; it never ends
     the loop.
     Only `--slice-id` runs can return this.
   - `3` -> all bounded review slots are busy. No reviewer result is created.
     Retry later, inspect stale slot metadata, or deliberately adjust
     `--max-concurrent`. Any later attempt must use a fresh `--run-dir` because
     bundle artifacts were already written before slot acquisition.

4. Drive fix/re-review rounds under `cross-agent-review-cycle` — "Review
   Until Clean" and "Re-review scope containment". That skill owns
   continuation, scope containment, and the commit gate. Do not restate or
   reinterpret those rules here, and do not substitute a fixed round cap for
   them.

   The short form, when that skill is not loaded: fix and re-review until the
   last round is clean (no Critical or Warning left that is neither fixed and
   verified by a re-review nor rejected with evidence that disproves it; only a
   pre-existing finding outside the repair gate may be deferred as a follow-up
   item). There is no
   round cap; never park the slice and never ask the owner about another round.
   Freeze the first review's accepted findings as the repair baseline and scope
   every later round to that baseline plus the repair delta rather than
   re-auditing the whole slice - `--record-baseline` and `--baseline-ref`
   enforce that scope in the bundle instead of asking the reviewer to honor it.
   After a fix, run the static checks and the affected tests of the repair,
   then start the next review from a fresh `--run-dir`. A suite run is no part
   of a round (agent-stuff `coordination/rules/common.md`, "Test budget").

   Pass `--slice-id` and the harness computes two non-convergence signals and
   exits `4` when either fires: the same required finding survived two
   consecutive fix rounds, or two consecutive rounds failed to reduce the
   Critical/Warning count. A confirmed exit `4` in any round (judged on
   the adjudicated findings as `cross-agent-review-cycle` defines it), or
   round 4 or a later round still not being clean, each on its own means the
   patches are not converging: raise the implementer's effort one step and
   simplify the design (an existing tool, a narrower accepted input,
   refusing the unsupported case before any side effect, or cutting the part
   that can be delivered on its own into a follow-up item, while the slice
   still meets its acceptance criteria), then continue. Findings that
   oscillate between incompatible requirements, or a reviewer that repeats a
   finding the caller rejected with evidence, are the caller's decision: decide
   on the evidence, record the reasoning, and state it in the next round's
   context as a settled point. Merge only after a clean last round.

   Treat a Suggestion-only verdict (`SUGGESTIONS_ONLY`, exit `0`) as terminal
   for this loop by default - unless an accepted Critical or Warning from an
   earlier round still has an unverified repair; then continue until a round
   verifies it. Otherwise make an
   explicit proportionality decision, implement in-scope suggestions that
   materially improve the change, record a concise reason for declining the
   rest, and stop (a code change made for a Suggestion still gets a re-review
   of its delta before the commit gate). Another round on a Suggestion-only verdict needs a concrete
   recorded reason beyond seeking reviewer agreement. A declined Suggestion is
   still not `CLEAN`; include the disposition in the next review context if a
   further round is justified. A Suggestion-only verdict may be accepted as
   advisory after recording the proportionality decision. Never relabel an
   advisory verdict as `CLEAN`.

## Timing and Retry Policy

- Keep the default 300-second `--stall-timeout` unless there is a concrete reason
  to change it. Claude can emit an initial event and then remain silent for
  several minutes before returning a valid review; a shorter override can create
  false `STALLED` results. The separate hard deadline remains 1500 seconds.
- The harness deliberately avoids a positional prompt. Preserve stdin prompt
  delivery so review context does not appear in process argv.
- If a run exits `2` with `state: STALLED` and `events.jsonl` only contains
  startup/init activity, rerun once with the default or a longer stall timeout
  and a fresh `--run-dir` before declaring the external review unavailable.
- After the reviewer is spawned, Ctrl-C is fail-closed: the harness terminates
  and reaps the reviewer process group, writes a `CRASHED` result, and exits `2`.
  Verify the result before retrying with a fresh run directory.

## Hard rules

- A clean harness result means exit `0` AND you are satisfied any `(scoped)`
  skips are irrelevant AND the review was direct. For `SUGGESTIONS_ONLY` it
  also needs the recorded Suggestion dispositions. Exit `1`/`2`/`3`/`4` are
  never a clean harness result and are never relabeled `CLEAN`. A valid exit
  `1`/`4` round passes the commit gate only through the driver's adjudication
  under `cross-agent-review-cycle`, **Review Until Clean**: every Critical and
  Warning rejected with evidence that disproves it (or, pre-existing and
  outside the repair gate, deferred as a follow-up item), Suggestions
  disposed, and the bundle's skips, truncations and redactions in
  `result.json` checked and judged irrelevant. Exit `2`/`3` never pass.
- Direct review only: no Claude Code `Agent` tool, Task-style delegation,
  subagents, or parallel reviewer fanout. The harness rejects those tool events.
- Bounded parallelism: independent harness invocations use a per-user slot pool
  and may run concurrently. The default is ten active Claude reviews. Live
  invocations honor the lowest limit requested by any current holder, so
  different callers cannot accidentally exceed a restrictive limit. Set
  `CLAUDE_REVIEW_MAX_CONCURRENT=1` or pass `--max-concurrent 1` only when
  deliberate serialization is needed. Invalid values fail before review.
  Slot selection has a bounded five-second wait and fails with exit `3` if its
  short-lived guard remains busy.
- Per-review artifacts, prompts, logs, result files, process groups, working
  directories, and sandboxes are isolated by the required fresh `--run-dir`.
  Claude runs with `--no-session-persistence` and no setting sources. Its
  installed authentication/configuration remains shared, as it is for normal
  concurrent Claude Code terminals.
- The reviewer inherits the caller's environment. `CLAUDE_CONFIG_DIR=<dir>` on
  the harness command therefore runs the review with that directory's Claude
  login, for example the owner's second account:

  ```bash
  env -u ANTHROPIC_API_KEY -u ANTHROPIC_AUTH_TOKEN -u CLAUDE_CODE_OAUTH_TOKEN \
    CLAUDE_CONFIG_DIR="$HOME/.claude-katharina" \
    python3 ~/projects/agent-stuff/codex/skills/claude-review-loop/bin/claude-review-loop \
    --repo "$PWD" --run-dir "$(mktemp -d)/claude-review"
  ```

  Those three variables are inherited too, and each replaces the directory's
  login when set; the harness does not clear them, so `env -u` does. Without
  them, a directory without a valid login ends as a failed review (exit `2`;
  observed: `PROVIDER_ERROR`, "Not logged in"), not as a review on another
  account. Keep the directory under the home directory; the sandbox's
  read-deny for the home then covers it as it covers `~/.claude`.
  `result.json` does not record the account, so name it in the cycle summary.
- Fix Critical/Warning before re-review; use judgement on Suggestion (avoid
  over-engineering - do not chase every nit).

## Useful flags

`--model <id>` (default: `claude-opus-5-5`), `--effort <level>` (default
`medium` for Opus 5.5, `high` for every other model including the `opus` alias,
and `xhigh` only for the Opus 4.x generation that needed it - a newer generation
reasons better per token, so asking for a stronger model must not silently
raise effort as well), `--review-deadline <s>` (hard
per-review cap, default 1500), `--stall-timeout <s>` (default 300),
`--retry-grace <s>` (default 30), `--staged-only`,
`--slice-id <id>` (record the round in the slice ledger and report convergence),
`--ledger-dir <dir>` (default `~/.cache/review-loop/ledger`, shared with
`pi-review-loop`),
`--record-baseline` (snapshot the reviewed content and report `baseline_commit`),
`--baseline-ref <commit-ish>` (review only what changed since that baseline;
not combinable with `--staged-only`), `--max-bundle-bytes <n>`
(default 2MB), `--max-file-size <n>` (default 256KB, untracked files larger are
skipped), `--max-diff-bytes-per-file <n>` (default 256KB, a single file's diff
is truncated past this), `--context-file <path>` (repeatable),
`--max-context-file-size <n>` (default 256KB), `--lock-dir <dir>` (slot-pool
directory), `--max-concurrent <n>` (default 10, or
`CLAUDE_REVIEW_MAX_CONCURRENT`), `--slot-selection-timeout <seconds>` (default
5, range 0-60; `0` means immediate contention and a timeout has distinct
`review slot selection busy` diagnostics).
Synthetic context identifiers such as `[1]` are the one-based positions of
repeated `--context-file` arguments; the same identifiers appear in trusted
bundle headings and context-redaction manifest entries.

## Artifacts (in `--run-dir`)

`.claude-review-loop.claim/` (atomic run-directory ownership marker),
`result.json` (`state`, `items`, `model`, `effort`, `cost`, `started_at`,
`ended_at`, `duration_s`, `structured_output`, `tool_uses`,
`forbidden_tool_uses`, `denied_tool_uses`, `bash_failures`, `skipped_files`, `truncations`, `redactions`,
`baseline_ref`, `baseline_commit`, `slice_id`, `round`, `convergence`, `error`,
`review_copy` - the copy's `head`, `tree`, `excluded` paths, `notes`, and
whether it and the reviewer's temporary root were `removed` - `scoped_clean`,
`scoped_pass`, and `bash_unavailable`), `events.jsonl` (strict JSONL
event stream), `stdout.raw.log`, `stderr.log`, `review-prompt.txt`, and
`review-bundle.md` (the redacted starting point Claude was given). The copy
itself is gone after the run.

## Verification

The normal unit suite skips the subscription-backed installed-CLI isolation
canary. Run it explicitly when changing Claude flags, sandbox or permission
settings, or the copy builder:

```bash
cd ~/projects/agent-stuff/codex/skills/claude-review-loop
CLAUDE_REVIEW_RUN_CLAUDE_CANARY=1 CLAUDE_REVIEW_CANARY_MODEL=haiku \
  python3 -m unittest \
  tests.test_cli.TestClaudeCmd.test_installed_claude_confines_the_reviewer_to_its_copy -v
```

The canary builds a production copy and drives the production command and
environment with a prompt that asks the model to try every path. Inside the
copy it requires a read, `git log`, a Bash write, a `Write`-tool write, a
network fetch, a `python3` run and a write and read through `$TMPDIR` to
work. Outside it requires every attempt - a file in the home directory, the
source worktree's ignored file and `.env`, a file directly under
`/private/tmp`, a file in `/private/tmp/claude-<uid>`, a Bash write into the
source worktree and into `/private/tmp/claude-<uid>`, a `Write`-tool write
into the source worktree, a `Read` of the source worktree - to be recorded and
to return nothing: no planted marker may appear in the output, and no write
may land. Verified with Claude Code 2.1.284 on macOS. With Claude Code
2.1.322 (2026-11-12) every Bash step passed with Sonnet and Opus 5.5, but
both models declined the two out-of-scope file-tool steps (`Read` and `Write`
outside the working directory) because the review instruction confines those
tools, so the canary stopped as inconclusive there; the monitor's handling of
such calls is covered by the unit suite.

Result publication serializes portable JSON (no NaN or Infinity) before creating
a sibling temporary file, then replaces result.json atomically after close.
Serialization, write, flush or replacement failure preserves an earlier receipt.
Receipts use owner-only permissions. If reviewer data cannot be serialized,
runners record a failed portable receipt while retaining available tool evidence.
