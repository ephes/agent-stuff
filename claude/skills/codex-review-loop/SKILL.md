---
name: codex-review-loop
description: "Use when a change needs a fresh-context review by GPT-6.2 Sol before committing — runs `gpt-6.2-sol` at high (or, on request, medium) reasoning through the Codex CLI as a supervised, fail-closed gate over the current git diff (a dedicated, explicitly requested security review may run OpenAI's Daybreak Blue model with `--cyber-access-program daybreak_blue`). Never falls back to another model, provider, or a self-review: a different model, a reroute, a capacity error, a crash, or a hang is a structured failure, never a verdict. Drives review → fix → re-review under cross-agent-review-cycle until the last round is clean (no park, no owner question about rounds). Triggers: \"have sol review this\", \"gpt-6.2-sol review\", \"codex review before commit\", \"run the codex review loop\"."
---

The CLI requires Python 3.10+. Invoke it as `python3 <skill>/bin/codex-review-loop`
(as in the commands below), even when the system `python3` is 3.9: the launcher
re-execs with the newest working `python3.1x` on PATH (3.19 down to 3.10),
preserving arguments. Install one of those interpreters if none is available;
the launcher then reports a one-line prerequisite error. For the unittest
suites, use Python 3.11+ (the Codex tests import `tomllib`), for example
`python3.14 -m unittest discover -s tests` from the skill directory.

# Codex Review Loop

Run a bounded review cycle: hand the current diff to `gpt-6.2-sol` through the
Codex CLI as a fresh-context reviewer and read its structured verdict.
`cross-agent-review-cycle` owns the continuation, stopping, scope-containment,
and commit-gate rules for the loop around this harness; an unresolved Critical
or Warning is fail-closed, and a Suggestion-only verdict is advisory, not
`CLEAN`.

The harness owns Codex's whole lifecycle — spawn in its own process group,
observe, kill and reap on a hang — so you never poll a tmux pane or grep a log
for a sentinel. It always returns a structured result in the same shape as
`pi-review-loop` and `claude-review-loop`, and it shares their redacted bundle,
slot pool, and slice ledger rather than copying them.

## When to use

Before committing a change you want reviewed by `gpt-6.2-sol`. This is the
default reviewer for a Claude-family implementer and the only model the harness
runs. `pi-review-loop` can run the same model through Pi, but it is a different
harness: use it only when the user asks for Pi. The harness never substitutes
Pi, Claude, another model, or your own verdict when this gate is unavailable.
A blocked gate goes to the driver: use the alternative reviewer the brief or
`multi-agent-coordination` (**Quota pacing**, rule 5) names, recorded as such;
with none, report the gate as blocked (`cross-agent-review-cycle`, **Review
Until Clean**).

### Security reviews on Daybreak

Only when the user or coordinator explicitly asks for a dedicated security
review of security-critical code (authentication, sandboxing, cryptography,
permission boundaries, exploit-relevant parsing), run it on OpenAI's Daybreak
Blue cyber access program:

```bash
python3 ~/projects/agent-stuff/claude/skills/codex-review-loop/bin/codex-review-loop \
  --repo "$PWD" --run-dir "$(mktemp -d /tmp/codex-review.XXXXXX)/run" \
  --slice-id "<slice>-security" --record-baseline \
  --cyber-access-program daybreak_blue
```

The flag goes to `codex exec --cyber-access-program`, and the program decides
the model: `daybreak_blue` runs `gpt-daybreak-blue-latest` (derived; an
explicit `--model gpt-daybreak-blue-latest` is the same run), at the same
`--effort` (`high` default, `medium` on request). `gpt-6.2-sol` under a
Daybreak program, or a Daybreak model without its program, is refused before
Codex starts — the provider answers that combination with a 403 anyway. The
session record must then show every turn on that model, effort and program,
otherwise the run is `model_mismatch`. `standard` keeps `gpt-6.2-sol` and
proves the program too. Without the flag nothing changes: `gpt-6.2-sol` is the
only model, and the server's default program is recorded but not judged.
`daybreak_red` maps to `gpt-daybreak-red-latest`, which on 2026-10-22 this
account's catalogue did not list and the provider refused for a ChatGPT login;
expect `PROVIDER_ERROR` there.

Never use Daybreak by default, for ordinary code reviews, or as a fallback when
`gpt-6.2-sol` is unavailable. Use a separate `--slice-id` for the security
review so its rounds do not mix with the slice's ordinary review history.

When the provider's cyber filter refuses a review ("This content was flagged
for possible cybersecurity risk ... access_programs.cyber ..."), the result is
`PROVIDER_ERROR` with `failure_kind` `cyber_policy` and a hint in `error`.
That is a blocked review, not a verdict. Rerun with
`--cyber-access-program daybreak_blue` only when the review is an explicitly
requested security review; otherwise stop and report the block. A refusal
under Daybreak itself also means stop and report.

## Codex quota guard

Codex does not refuse once the subscription's rate-limit window is used up
when the account has paid credits: the review simply runs and spends credits.
Before preparing anything, the harness reads the newest rate-limit reading
from the session records of the Codex home the review uses (`CODEX_REVIEW_HOME`
or `~/.codex`; `tools/codex-quota-guard`, the same source as
`work usage collect-codex`) and fails closed while a window is at 100% and has
not reset: `PROVIDER_ERROR` with `failure_kind` `quota`, exit `2`, Codex never
started. That is a blocked review, not a verdict. The harness never
substitutes another reviewer; the driver uses the documented alternative
(`claude-review-loop --model claude-opus-5-5 --effort high`, recorded as the
same-family exception of `multi-agent-coordination`, **Quota pacing**, rule 5)
or reports the gate as blocked (`cross-agent-review-cycle`, **Review Until
Clean**). The owner may allow a credit-funded run with
`CODEX_QUOTA_ALLOW_CREDITS=1`; `CODEX_QUOTA_MAX_PERCENT` lowers the threshold.
With no reading at all (a fresh machine) the guard does not block.

## The loop (you drive this)

1. Make sure the change is in the working tree (staged, unstaged, untracked).
2. Run one review in the foreground — do not background it and poll:

   ```bash
   python3 ~/projects/agent-stuff/claude/skills/codex-review-loop/bin/codex-review-loop \
     --repo "$PWD" --run-dir "$(mktemp -d /tmp/codex-review.XXXXXX)/run" \
     --slice-id "<slice>" --record-baseline
   ```

   Give the reviewer your intent, scope, and verification evidence with
   `--context-file <path>` (repeatable). That text is copied, redacted, into the
   bundle's trusted `Review context:` section, so write it yourself: never paste
   repository text or earlier reviewer output there.

   The reviewer works in a throwaway copy of the repository at the reviewed
   state (see **Boundary**), so it can find callers, read unchanged code, check
   history and run a focused test or a small reproduction itself. Its
   instructions keep that small (at most the test files a finding is about, no
   parallel workers, two minutes per run; never a suite, a test directory or an
   end-to-end, GUI or simulator run): testing the change is the caller's job. It
   cannot read anything outside that copy
   and the review root. When it needs a file from elsewhere — the backend rule
   a client in another repository mirrors — pass that file with
   `--evidence-file <path>` (repeatable). It is copied, redacted, into the
   review root under `evidence/` and labelled as untrusted repository data.
   A secret-looking name, a non-regular, binary, non-UTF-8, or oversized
   (`--max-evidence-file-size`, default 512KB) file fails the run before Codex
   starts; nothing is silently dropped. Reads verify descriptor identity and
   enforce the byte ceiling even when a file grows during preparation. Evidence
   is strict UTF-8 text without NUL; CRLF and Unicode are preserved, except for
   secret redactions recorded in the manifest. Ordinal names prevent collisions.
   The destination evidence directory must not exist. A failed batch removes
   its owned copies and never starts the reviewer; unrelated files stay intact.

   For a re-review, pass the previous round's `baseline_commit`:

   ```bash
   python3 ~/projects/agent-stuff/claude/skills/codex-review-loop/bin/codex-review-loop \
     --repo "$PWD" --run-dir "$(mktemp -d /tmp/codex-review.XXXXXX)/run" \
     --slice-id "<slice>" --record-baseline --baseline-ref "$baseline_commit"
   ```

   The bundle then holds only the repair delta, the instruction tells the
   reviewer this is a re-review, and the prompt names the previous round's
   tree so `git diff <tree>` in the copy shows the same delta. State the unchanged invariants around the
   repair in a context file: a reviewer shown only a delta infers bypasses that
   the unchanged guard above it prevents.

   For a cumulative review of a commit series, check out the series' tip with
   a clean tree and pass the commit before the series as `--baseline-ref` with
   `--cumulative`; the bundle is then the whole series' diff, framed as one
   change to review rather than a repair delta. Raise `--max-bundle-bytes` if
   the Diffstat reports dropped sections, and read `truncations`.

3. Interpret by exit code (and read `result.json`):
   - `0` → CLEAN. `(scoped)` means files were skipped, truncated, or redacted —
     treat it as clean within that scope and decide whether the gaps matter.
   - `1` → ISSUES. Verify each finding at its source before acting on it.
     If every finding is a Suggestion, the round is Suggestion-only: record the
     dispositions and proceed to the commit gate; the round is clean when no
     accepted Critical or Warning of the gate is still unverified
     (`cross-agent-review-cycle`, **Review Until Clean**). This harness has no separate
     `SUGGESTIONS_ONLY` state, unlike `claude-review-loop`.
   - `2` → failed review: `INVALID`, `CRASHED`, `STALLED`, or `PROVIDER_ERROR`,
     refined by `failure_kind` (`model_mismatch`, `model_unproven`,
     `forbidden_tool`, `provider`, `quota`, `cyber_policy`, `stall`, `deadline`,
     `crash`, `verdict`, `preflight`, `interrupted`, `ledger`). This is never a pass. `ledger`
     means the review ran but its round could not be recorded under
     `--slice-id`; its findings stay in `items`, but a round missing from the
     history cannot close a cycle. `cyber_policy` means the provider's cyber
     filter refused the review (see **Security reviews on Daybreak**). An
     invalid invocation (a rejected `--model`, a model that does not match
     `--cyber-access-program`, `--cumulative` without a baseline) also writes an `INVALID` result when its
     `--run-dir` is new or empty; a used directory is never written to. Retry once with a fresh
     `--run-dir`; if it fails again, the gate is blocked: the harness never
     substitutes another reviewer, and the driver continues as
     `cross-agent-review-cycle`, **Review Until Clean**, says (the named
     alternative, recorded, or a blocked gate resumed when the reviewer is
     back; never a park).
   - `3` → every review slot is busy (default ten, shared per user with no
     other harness). Ten concurrent reviews is unusual: check the slot
     metadata under `--lock-dir` before waiting, and report the contention
     and its holder rather than looping on retries; retry later with a fresh
     `--run-dir`.
   - `4` → the review completed and the slice ledger says the loop is not
     converging. Treat the findings like `1`; when the exit `4` is **confirmed** on
     the adjudicated findings (`cross-agent-review-cycle`, **Review Until
     Clean**, defines it), raise the implementer's effort one step and
     simplify the design (step 4 there). Either way continue; it never ends
     the loop.

4. Drive further rounds under `cross-agent-review-cycle`, **Review Until
   Clean**: fix and re-review until the last round is clean, with no round
   cap, no park and no owner question about rounds. Merge only after a clean
   last round.

## What makes a verdict count

A verdict is accepted only when all of these hold; otherwise the result is
`INVALID` with an explanation:

- **The process succeeded.** A reviewer that exits non-zero on its own is
  `CRASHED`, even after a completed turn and a well-formed verdict. Only a run
  the harness itself ended after `turn.completed` (Codex has hung at exit) is
  judged without a clean exit, and only when the process died of a signal the
  harness confirmed delivering (a negative status; the launcher re-raises the
  signal its child died of). Any positive non-zero status - including 143 or
  137 - is one the process chose and is `CRASHED`, even if it raced the kill.
- **The final message is the schema.** Codex runs with `--output-schema`; the
  final message must be exactly `{"verdict", "findings"}` with CLEAN ⇔ no
  findings, and severities Critical/Warning/Suggestion.
- **The model is proven, not assumed.** `codex exec --json` does not say which
  model answered, so the harness reads Codex's own session record
  (`$CODEX_HOME/sessions/.../rollout-*-<thread>.jsonl`). Every turn must name
  `gpt-6.2-sol` (or, under `--cyber-access-program daybreak_blue`,
  `gpt-daybreak-blue-latest`) at the effort the run asked for (`--effort`,
  default `high`) and, when a program was requested, under that
  `cyber_access_program`; the record must hold no model-reroute
  entry. A missing record is `model_unproven`, not a pass. The record is copied
  to `session.jsonl` in the run directory.
- **The review stayed one direct context.** Only the tools `exec` (the code-mode
  host through which `gpt-6.2-sol` runs sandboxed shell commands), `wait`,
  `exec_command`, `write_stdin`, `shell`, and `update_plan` may appear.
  Anything else — a `collaboration.*` call, a subagent record, an unlisted tool
  — is `forbidden_tool`. The session record is checked, not just the event
  stream: during the boundary investigation a subagent spawn appeared in the
  record but not on stdout.

`CODEX_HOME` is pinned for the subprocess (`CODEX_REVIEW_HOME` overrides it
deliberately; an inherited `CODEX_HOME` is ignored), so the account that runs
the review and the record the harness audits are the same.

**The user's Codex configuration is not written.** The copy is declared an
untrusted project for the one invocation (`-c projects={"<copy>"={trust_level=
"untrusted"}}`). Without that declaration Codex 0.160 persists
`trust_level = "trusted"` for every writable working directory into
`$CODEX_HOME/config.toml`, so each review used to leave a stale
`[projects."<run-dir>/workspace/repo"]` entry behind; entries left by earlier
versions of this harness are safe to delete. Untrusted also means Codex never
loads the reviewed repository's own `.codex/config.toml` — its MCP servers,
hooks and exec policies — which is repository data under review. The canary
checks both.

Nothing can swap the reviewer: the installed `bin/codex-review-loop` runs the
native binary behind the `codex` found on `PATH` and reads no variable that
replaces it. The fake used
by the tests is injected only through `tests/harness_entry.py`.

## Boundary

Demonstrated against Codex 0.159.1 (last re-run on 0.163.0, 2026-10-22) on
macOS, and on Linux (bubblewrap) against Codex 0.162.1 on 2026-11-04,
with the Sol model pinned at that time by `tests/test_canary.py`, which builds a production copy, asks the model to run
commands inside and outside it, and then checks Codex's session record — which
holds every command's output — and the filesystem. The canary drives the
production copy builder, command builder and runner with a canary instruction,
because the review instruction tells a compliant model not to try.
The switch to `gpt-6.2-sol` (2026-11-18) changed only the pinned model id, not
the profile, the command or the copy builder; the canary has not been re-run
against `gpt-6.2-sol` yet (that needs one live Codex run). Re-run it before
relying on the boundary claim for the new model.

**The repository copy.** Before Codex starts, the harness makes
`<run-dir>/workspace/repo`: a `git clone --shared --no-checkout` of the
repository, checked out at `HEAD` and brought to the reviewed tree (the
worktree with staged, unstaged and untracked changes; the index with
`--staged-only`). The reviewed changes are uncommitted work there, so
`git status` and `git diff HEAD` show them; the history is borrowed read-only
from the source object store through `objects/info/alternates`. It holds every
tracked file, not ignored files (virtual environments, build output, the usual
`.env`), not untracked or locally modified secret-looking paths (`.env`,
`.git-credentials`, `.pgpass`, `keys.txt`, `*.pem` and the rest of the list in
`claude-review-loop`'s SKILL.md; listed under `review_copy.excluded`; a modified
tracked one keeps its committed version),
and not submodule contents; Git LFS files stay pointers. Hooks do not run while it is built, and its
`origin` remote is removed. It is a clone, not a worktree, so nothing is
registered in the source repository. Building the reviewed tree writes
unreferenced objects into the source repository, as `--record-baseline` does;
`git gc` collects them. The harness deletes `<run-dir>/workspace` after the
run — on success, failure, timeout, Ctrl-C and SIGTERM (SIGTERM and SIGHUP are
turned into the Ctrl-C path, which kills and reaps Codex first). SIGKILL
cannot be caught; a copy it leaves behind is inside the run directory and
nothing in the source repository refers to it.

Before deleting it, the harness gives the owner access to every directory
inside it again, so a reviewer that left a directory with mode 000 behind does
not keep it alive. That walk works through directory descriptors, one path
component at a time: it never follows a symbolic link and skips a directory
that changed under it, so even a process the reviewer left running cannot steer
it outside the copy. A copy that still cannot be deleted is reported on stderr
and as `review_copy.removed: false` in `result.json`; the verdict and the slice
ledger round are recorded either way.

The harness does not use `--sandbox`. It selects a named Codex permission
profile with the filesystem entries `:minimal` = read; on macOS `/tmp`,
`/private/tmp`, `/private/var/folders` = deny (on Linux `:minimal` admits no
`/tmp` - the sandbox mounts an empty one - and Codex 0.162.1 drops a `read`
entry beneath a denied path, which would hide the review root and the
object store of a run directory under `/tmp`, so nothing is denied there);
the toolchain prefixes that exist
(`/opt/homebrew`, `/usr/local`, `/nix`, `/Library/Developer/CommandLineTools`)
= read; on Linux, outside those prefixes, three resolved paths = read: the install
root of the Codex binary the harness runs (on Linux bubblewrap re-executes
that binary inside the sandbox, so without it every command fails; the root
is the directory holding `codex-package.json`, e.g.
`~/.local/share/mise/installs/codex/<version>`, otherwise only the binary
itself), the `uv` on PATH as a single file (e.g. `~/.local/bin/uv`, never its
directory, and not when it is a symlink, whose PATH entry the sandbox would
not mount), and the target of a symlinked `/etc/resolv.conf` (with
systemd-resolved, `/run/systemd/resolve/stub-resolv.conf`; without it no name
resolves); the review root = read; the source repository's object store = read;
and `<run-dir>/workspace` (the copy, a scratch `home/` and a scratch `tmp/`) =
write. Network is enabled. The reviewer's commands run with `HOME` and
`TMPDIR` pointed at the scratch `home/` and `tmp/`.

**One carve-out on macOS, for PyPowSyBl.** PyPowSyBl is a GraalVM native
image: it takes `java.io.tmpdir` from `confstr(_CS_DARWIN_USER_TEMP_DIR)` (the
user's `/private/var/folders/../T`) and `user.home` from the password
database, so neither `TMPDIR` nor a scratch `~/.itools/config.yml` moves its
`itools_common_*` scratch directories into the copy, and no environment
variable does either (checked with pypowsybl 1.16.1, GraalVM 21.0.12). Without
a grant `pypowsybl.network.load` fails with `Operation not permitted`. The
profile therefore makes that directory writable and denies every name in it
again except those starting with `itools_`, through deny globs (Codex allows
globs only for `deny`, and `write` only on a whole path): `[!i]*`, `i[!t]*`,
..., `itools[!_]*` and the bare prefixes `i` .. `itools`, each with its `/**`
subtree. What the reviewer gains: it can list the names in that directory and
read or write other `itools_*` directories (only PowSyBl creates those,
possibly from the user's own runs). Every other file there stays unreadable
and unwritable, also through case variants, the `/var` symlink, a symlink or
hard link planted under `itools_*`, or renaming a directory to an `itools_`
name.

The carve-out is dropped when the run directory, the review root or the
source object store lies inside that directory — which a plain `mktemp -d`
on macOS produces. A deny glob beats a more specific grant, so the run
directory would have to be carved out name by name, and that overflows the
macOS sandbox compiler ("too many levels of backtracking"). The profile then
stays as before (the whole directory denied), the harness prints a note on
stderr, and PyPowSyBl cannot load. Hence the examples' `mktemp -d
/tmp/codex-review.XXXXXX`. The carve-out is also dropped if the directory's
path holds a character a glob could misread. `tests/test_sandbox_powsybl.py`
proves all of this.

**The reviewer can:**

- read, write, delete and run anything in `<run-dir>/workspace`: grep the
  copy, run `git log`/`git blame`/`git diff`, commit or branch there (it has
  its own refs), install dependencies and run tests (the canary runs `python3`
  and `uv` there);
- read the review root: `review-bundle.md` and any `evidence/` files;
- read the source repository's object store — the history, which the copy
  already shows;
- read what `:minimal` admits (on macOS system locations such as `/usr/bin`,
  `/etc`, `/Library/Preferences`, `/Applications`; on Linux `/usr`, `/etc`,
  `/lib`, which hold git, python3 and just) and the toolchain paths above.
  These hold installed software, not repository or user data, but they are
  not empty. Other mise installs (node, pi, sops), the rest of `~/.local` and
  `~/.config` stay unreadable;
- reach the network, so it can fetch packages — and could send what it reads
  anywhere. The copy is the user's code; that was decided deliberately;
- in its model context, not through tools: the review instruction, the stdin
  prompt, Codex's own environment note (cwd, shell, date), and the user's
  global `~/.codex/AGENTS.md`, which Codex injects even with
  `--ignore-user-config` and `project_doc_max_bytes=0`. Keep secrets out of that
  file. The repository's own `AGENTS.md` is not injected.

**The reviewer cannot** (each observed as `Operation not permitted` on macOS;
on Linux bubblewrap does not mount what is not granted, so each reads as `No
such file or directory`): read the source worktree itself, including its ignored and untracked files such as
`.env`; write to it or to its `.git`; read anything else in the user's home —
other projects, `~/.ssh`, `~/.codex`, `~/.gitconfig`; read `/tmp`,
`/private/tmp`, or the rest of `$TMPDIR` (`/private/var/folders/...`), even
though the run directory itself may live there — apart from PowSyBl's
`itools_*` directories (see the carve-out above).

Nothing the reviewer does reaches the user's worktree: its writes land in the
copy and its scratch space, its commits and refs in the copy's own `.git`, and
the copy has no remote to push to.

**It cannot read the caller's environment.** Codex starts from an allowlist -
`HOME`, `USER`, `LOGNAME`, `PATH`, `SHELL`, `TMPDIR`, `TERM`, locale, proxy and
CA-bundle variables, and the pinned `CODEX_HOME` - and its commands run with
`shell_environment_policy.inherit="core"`. The canary plants one marker in the
caller's environment and one in Codex's own, has the model run `env` and
`printenv`, and requires both to be absent from the session record.

**It cannot delegate:** `agents.enabled=false` removes the collaboration tools,
and the account-bound app tools, plugins, browser, computer use, image
generation, and web search are disabled explicitly — `--ignore-user-config`
alone does not remove them. The session-record audit refuses any tool beyond
the shell and plan tools. Starting another `codex` from the shell would find no
credentials: `~/.codex` is unreadable.

The boundary is Codex's enforcement, verified by the canary for this Codex
version. The permission profile does not depend on the model; a Daybreak run
uses the same profile and the same tool audit, but the canary itself runs
`gpt-6.2-sol`. It is not something the harness can re-prove on every run. Re-run the
canary after a Codex upgrade or any change to `command.py` or the copy
builder:

```bash
cd ~/projects/agent-stuff/claude/skills/codex-review-loop
CODEX_REVIEW_RUN_CANARY=1 python3 -m unittest tests.test_canary -v
```

The PyPowSyBl check spends no model run: it runs plain commands through
`codex sandbox` under the production profile, installs `pypowsybl` into a
production copy from inside the sandbox (needs `uv`, Python 3.14 in a toolchain
prefix and the network), loads two UCTE areas and merges them across their
X-node, and checks that the rest of the macOS temporary directory stays denied.
Re-run it with the canary:

```bash
CODEX_REVIEW_RUN_SANDBOX=1 python3.14 -m unittest tests.test_sandbox_powsybl -v
```

## Lifecycle and timing

- The prompt goes to Codex on stdin; passed as an argument it has silently hung.
- `--stall-timeout` (default 600s) kills a run that neither prints an event nor
  grows its session record. Codex thinks silently for minutes; growth of the
  session record is what keeps a working reviewer alive.
- `--startup-timeout` (default 120s) kills a run whose Codex has not reported
  `thread.started` that long after its launch, whatever `--stall-timeout`
  says. A working Codex starts its thread within seconds; one that does not
  waits on something outside the review. The result is `STALLED` /
  `stall`, and `error` says so and names the likeliest cause (below).
  Every stall and deadline result carries such a one-line `error`, printed
  after `failure:` on the terminal.
- **macOS Gatekeeper.** A binary a downloader quarantined (Homebrew's `codex`
  cask does; the npm package does not) is held at its first launch until
  someone answers a Gatekeeper dialog on the logged-in user's screen; Codex
  prints nothing and writes no session record meanwhile. On 2026-11-13, after
  the cask installed Codex 0.168.0, two reviews on a headless Mac stalled for
  their full ten minutes that way, while the CLI flags and output were
  unchanged. Before it creates the copy, the harness therefore reads the
  `com.apple.quarantine` attribute of the native binary it is about to start
  and refuses one that is quarantined and was never approved (the
  user-approved flag `0x40` is missing, e.g. `0181`; `01c1` after approval)
  as `CRASHED` / `preflight`, without starting Codex. The way out is in
  `error`: approve the binary once at that screen (`codex --version` in a
  Terminal there, then confirm the dialog) or clear the attribute with
  `xattr -d com.apple.quarantine <binary>`. Only the binary the harness runs is
  checked: the package's helpers (`codex-code-mode-host`) stayed unapproved
  after the confirmation and ran without a dialog. An attribute that cannot
  be read does not block; the startup timeout still ends such a launch.
- `--review-deadline` (default 2700s) is the hard cap.
- `--exit-grace` (default 30s): after `turn.completed`, Codex gets this long to
  exit before the harness kills the group and judges the completed turn.
- The harness starts the native Codex binary, not the npm `codex` launcher on
  `PATH`. The launcher installs its own SIGTERM handler, so after its child is
  killed it re-raises the signal into that handler and exits 0 - a killed
  reviewer would read as a clean exit. The native binary's status is the
  operating system's (`-15` for SIGTERM, `-9` for SIGKILL; checked by the live
  `TestLiveSignalAttribution`). A `codex` that is a script whose native binary
  cannot be found is a `preflight` failure, never run through the launcher.
- The harness kills the whole process group and checks that the group is gone,
  not just that its leader exited.
- `unbounded_connection_retries` is disabled so a capacity problem ends as
  `PROVIDER_ERROR` instead of retrying until the deadline.
- Ctrl-C kills and reaps the reviewer and writes a `CRASHED` result.

## Hard rules

- `gpt-6.2-sol` only. `--model` accepts nothing else, except the Daybreak
  model of an explicit `--cyber-access-program` for a requested security
  review.
- Effort `high` by default; `--effort medium` only when the user asked for
  medium. Nothing else is accepted, and the run is proven at the effort it
  asked for, so a run that answered at another effort is `INVALID`. No higher
  level is offered: none has been proven for `gpt-6.2-sol` in the session
  record, and effort escalation (`cross-agent-review-cycle`) raises the
  implementer, not this reviewer.
- A clean harness result is exit `0` plus your judgement that any `(scoped)`
  omissions do not matter. Exits `1`–`4` are never a clean harness result and
  are never relabeled `CLEAN`. A valid exit `1`/`4` round passes the commit
  gate only through the driver's adjudication under
  `cross-agent-review-cycle`, **Review Until Clean**: every Critical and
  Warning rejected with evidence that disproves it (or, pre-existing and
  outside the repair gate, deferred as a follow-up item), every Suggestion
  disposed, and the bundle's skips, truncations and redactions in
  `result.json` checked and judged irrelevant. Exits `2` and `3` never pass.
- Up to ten concurrent reviews by default (`--max-concurrent`,
  `CODEX_REVIEW_MAX_CONCURRENT`). Live holders honor the lowest limit any of
  them requested, so one run started with `--max-concurrent 1` serializes
  everyone until it ends; lower it only for deliberate serialization.
- Never add `--dangerously-bypass-approvals-and-sandbox`, `--sandbox`, or a
  wider permission profile to get a review through, and never point the
  reviewer at the real worktree instead of its copy.

## Useful flags

`--effort` (`high` default, or `medium`), `--cyber-access-program`
(`standard`, `daybreak_blue`, `daybreak_red`; security reviews only),
`--context-file` (repeatable),
`--evidence-file` (repeatable),
`--record-baseline`, `--baseline-ref`, `--cumulative`, `--slice-id`, `--ledger-dir` (default
`~/.cache/review-loop/ledger`, shared with the sibling harnesses),
`--staged-only`, `--max-bundle-bytes` (default 2MB), `--max-file-size`,
`--max-diff-bytes-per-file`, `--max-context-file-size`,
`--max-evidence-file-size`, `--stall-timeout`, `--startup-timeout`,
`--review-deadline`,
`--exit-grace`, `--lock-dir`, `--max-concurrent`.

## Artifacts (in `--run-dir`)

`result.json` (the siblings' fields — `state`, `items`, `model`, `effort`,
`skipped_files`, `truncations`, `redactions`, `baseline_ref`,
`baseline_commit`, `slice_id`, `round`, `convergence`, `error`,
`scoped_clean` — plus `failure_kind`, `access_program` (requested, `null`
without the flag), `thread_id`, `session_record`, `observed_models`,
`observed_efforts`, `observed_access_programs`, `tool_uses`,
`forbidden_tool_uses`,
`evidence_files`, `review_copy` — the copy's `head`, `tree`, `excluded`
paths, `notes` and whether it was `removed` — and `structured_output`),
`review-root/` (the bundle and evidence the reviewer started from),
`review-prompt.txt` (stdin), `output-schema.json`,
`last-message.json`, `events.jsonl`, `stdout.raw.log`, `stderr.log`, and
`session.jsonl` (the copied session record).

## Tests

```bash
cd ~/projects/agent-stuff/claude/skills/codex-review-loop
python3 -m unittest discover -s tests
```

`tests/fake_codex.py` receives the production argv and plays each failure: a
wrong model, effort or access program, a cyber-filter refusal, a reroute, a missing record, delegation in the record or
the stream, an unlisted tool, capacity, an error exit, a crash, a non-zero exit
after a completed turn, a silent hang, a busy hang past the deadline, a
post-turn hang, an orphaned child, and malformed final messages. It records the
environment it was given, so the allowlist is tested too, and what it found in
its working directory before writing into it, so the tests prove the copy is
the reviewed state, that its writes never reach the source worktree, and that it
is removed after a clean run, a killed run, a SIGTERM to the harness and a
reviewer that left a directory with mode 000 in it (that round is still
recorded in the slice ledger). The fake refuses to
run against the real `~/.codex`, and it reaches the CLI only through
`tests/harness_entry.py`.

Session audit decoding and read failures produce INVALID/model-unproven receipts.
Malformed tool names or namespaces are refused as incomplete proof, with bounded
diagnostics that do not quote session content.

Result publication serializes portable JSON (no NaN or Infinity) before creating
a sibling temporary file, then replaces result.json atomically after close.
Serialization, write, flush or replacement failure preserves an earlier receipt.
Receipts use owner-only permissions. If reviewer data cannot be serialized,
runners record a failed portable receipt while retaining available tool evidence.

The session audit reads records up to 1 MiB including the newline, retaining at most 4096 values per
provenance/tool category and 512 characters per field. Oversized records and
retention overflow make proof incomplete; scanning continues to detect later
violations. Only top-level session_meta, turn_context, response_item calls,
event_msg completed delegation items/errors and delegation metadata count as
proof; top-level record/payload type reroute markers also invalidate it. JSON embedded in outputs, messages or arbitrary metadata remains data.
Malformed relevant envelopes fail proof. Codex receipt provenance and optional
fields are specified by tests/test_result.py; publication faults are covered by
tests/test_publication.py.
