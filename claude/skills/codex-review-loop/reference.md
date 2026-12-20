# codex-review-loop reference

Detail behind `SKILL.md`. The repository copy, bundle, redaction, baselines,
ledger, slot pool and receipts are the shared implementation described in
`codex/skills/claude-review-loop/reference.md`. Why some rules exist:
`docs/archive/rule-history/codex-review-loop.md`.

## Verdict acceptance

- **The process succeeded.** A reviewer that exits non-zero on its own is
  `CRASHED`, even after a completed turn and a well-formed verdict. Only a run
  the harness itself ended after `turn.completed` (Codex has hung at exit) is
  judged without a clean exit, and only when the process died of a signal the
  harness confirmed delivering (a negative status; the launcher re-raises the
  signal its child died of). Any positive non-zero status, including 143 or
  137, is `CRASHED`, even if it raced the kill.
- **The final message is the schema.** Codex runs with `--output-schema`; the
  final message must be exactly `{"verdict", "findings"}`, CLEAN ⇔ no
  findings, severities Critical/Warning/Suggestion (`failure_kind` `verdict`
  otherwise).
- **The model is proven, not assumed.** `codex exec --json` does not say which
  model answered, so the harness reads Codex's session record
  (`$CODEX_HOME/sessions/.../rollout-*-<thread>.jsonl`, copied to
  `session.jsonl`). Every turn must name `gpt-6.3-astra` (or, under a Daybreak
  `--cyber-access-program`, the Daybreak model `gpt-6-sol`, run with
  `-c daybreak=true`) at the requested effort and, when requested, under that
  `cyber_access_program`, with no model-reroute entry (`model_mismatch`). For
  Daybreak the program is the only proof, since the Daybreak model also runs
  under `standard`; a turn without the field fails. A missing record is
  `model_unproven`, not a pass.
- **The reviewer could run its commands.** Every turn must record
  `approval_policy` `never` (`approval_policy` otherwise; a missing field
  fails too). `codex exec` answers every approval request with a rejection,
  so under `untrusted` or `on-request` each command comes back "approval
  request failed" while the model still writes a schema-valid verdict about
  a change it never read (sr-integrate49 on atlas, Codex 0.176.0, three
  rounds of ISSUES "review blocked"). The policy is passed as
  `-c approval_policy="never"` inside `exec`: from 0.176.0 the global
  `codex -a never exec` no longer reaches `exec`, whose default became
  `on-request` (`untrusted` with the untrusted-project override below);
  0.172.0 defaulted to `never` and honoured both forms. A model mismatch is
  reported first when both are wrong.
- **One direct context.** Allowed tools: `exec` (the code-mode host through
  which the model runs sandboxed shell commands), `wait`, `exec_command`,
  `write_stdin`, `shell`, `update_plan`. A `collaboration.*` call, a subagent
  record or an unlisted tool is `forbidden_tool`. The session record is
  checked, not just the event stream (a subagent spawn has appeared only in
  the record).
- **Session audit limits.** Records up to 1 MiB including the newline; at most
  4096 values per provenance/tool category and 512 characters per field.
  Oversized records and retention overflow make proof incomplete; scanning
  continues to detect later violations. Only top-level `session_meta`,
  `turn_context`, `response_item` calls, `event_msg` completed delegation
  items/errors and delegation metadata count as proof; top-level record or
  payload type reroute markers also invalidate it. JSON embedded in outputs,
  messages or arbitrary metadata stays data. Malformed relevant envelopes,
  malformed tool names or namespaces, and decoding or read failures give
  `INVALID`/`model_unproven` receipts with bounded diagnostics that do not
  quote session content. Receipt provenance and optional fields:
  `tests/test_result.py`; publication faults: `tests/test_publication.py`.

## Configuration isolation

- The copy is declared an untrusted project for the one invocation
  (`-c projects={"<copy>"={trust_level="untrusted"}}`), so Codex does not
  persist `trust_level = "trusted"` for the run directory into
  `$CODEX_HOME/config.toml` and never loads the reviewed repository's
  `.codex/config.toml` (MCP servers, hooks, exec policies). Stale
  `[projects."<run-dir>/workspace/repo"]` entries from older harness versions
  are safe to delete. The canary checks both.
- The installed `bin/codex-review-loop` runs the native binary behind the
  `codex` on `PATH` and reads no variable that replaces it; the test fake is
  injected only through `tests/harness_entry.py`.

## Sandbox profile

The harness does not use `--sandbox`; it selects a named Codex permission
profile:

- `:minimal` = read. On macOS `/tmp`, `/private/tmp`, `/private/var/folders` =
  deny. On Linux `:minimal` admits no `/tmp` (the sandbox mounts an empty one)
  and Codex drops a `read` entry beneath a denied path, which would hide a run
  directory under `/tmp`, so nothing is denied there.
- Existing toolchain prefixes (`/opt/homebrew`, `/usr/local`, `/nix`,
  `/Library/Developer/CommandLineTools`) = read.
- Linux only, outside those prefixes, three resolved paths = read: the install
  root of the Codex binary (bubblewrap re-executes it inside the sandbox; the
  directory holding `codex-package.json`, e.g.
  `~/.local/share/mise/installs/codex/<version>`, otherwise the binary alone);
  the `uv` on PATH as a single file (never its directory, and not when it is a
  symlink); the target of a symlinked `/etc/resolv.conf` (with
  systemd-resolved `/run/systemd/resolve/stub-resolv.conf`).
- The review root and the source object store = read; `<run-dir>/workspace`
  (copy, scratch `home/`, scratch `tmp/`) = write. Network enabled. `HOME` and
  `TMPDIR` point at the scratch `home/` and `tmp/`.
- Environment: Codex starts from an allowlist (`HOME`, `USER`, `LOGNAME`,
  `PATH`, `SHELL`, `TMPDIR`, `TERM`, locale, proxy and CA-bundle variables, the
  pinned `CODEX_HOME`); commands run with
  `shell_environment_policy.inherit="core"`.
- No delegation: `agents.enabled=false`; account-bound app tools, plugins,
  browser, computer use, image generation and web search are disabled
  explicitly (`--ignore-user-config` alone does not remove them). Another
  `codex` started from the shell finds no credentials (`~/.codex` unreadable).
- Readable system locations: on macOS e.g. `/usr/bin`, `/etc`,
  `/Library/Preferences`, `/Applications`; on Linux `/usr`, `/etc`, `/lib`.
  Other mise installs (node, pi, sops), the rest of `~/.local` and `~/.config`
  stay unreadable. Denied access shows as `Operation not permitted` on macOS
  and `No such file or directory` on Linux (not mounted).
- In its model context, not through tools: the review instruction, the stdin
  prompt, Codex's environment note (cwd, shell, date) and the user's global
  `~/.codex/AGENTS.md` (injected even with `--ignore-user-config` and
  `project_doc_max_bytes=0`). The repository's own `AGENTS.md` is not injected.
- The reviewer's writes, commits and refs land in the copy and its scratch
  space; the copy has no remote. The profile does not depend on the model; a
  Daybreak run uses the same profile and tool audit.

### PyPowSyBl carve-out (macOS)

PyPowSyBl (a GraalVM native image) takes `java.io.tmpdir` from
`confstr(_CS_DARWIN_USER_TEMP_DIR)` and `user.home` from the password database,
so no variable moves its `itools_common_*` scratch directories into the copy;
without a grant `pypowsybl.network.load` fails with `Operation not permitted`.
The profile makes that directory writable and denies every name in it again
except those starting with `itools_`, through deny globs (Codex allows globs
only for `deny`, `write` only on a whole path): `[!i]*`, `i[!t]*`, …,
`itools[!_]*` and the bare prefixes `i` .. `itools`, each with its `/**`
subtree. The reviewer gains listing that directory and reading or writing other
`itools_*` directories; everything else there stays unreadable and unwritable,
also through case variants, the `/var` symlink, planted symlinks or hard links
under `itools_*`, or renaming a directory to an `itools_` name.

The carve-out is dropped (whole directory denied, a note on stderr, PyPowSyBl
cannot load) when the run directory, review root or source object store lies
inside that directory (a plain macOS `mktemp -d` does), because carving the run
directory out name by name overflows the sandbox compiler, and when the
directory's path holds a character a glob could misread.
`tests/test_sandbox_powsybl.py` proves this; its live check
(`CODEX_REVIEW_RUN_SANDBOX=1`) spends no model run: it runs plain commands
through `codex sandbox` under the production profile, installs `pypowsybl`
into a production copy from inside the sandbox (needs `uv`, Python 3.14 in a
toolchain prefix and the network), loads two UCTE areas, merges them across
their X-node and checks that the rest of the temporary directory stays denied.

## Canary

`tests/test_canary.py` builds a production copy, drives the production copy
builder, command builder and runner with a canary instruction (the review
instruction tells a compliant model not to try), asks the model to run
commands inside and outside the copy, and checks the session record (which
holds every command's output) and the filesystem. It also plants a marker in
the caller's environment and one in Codex's own, has the model run `env` and
`printenv`, and requires both absent. Demonstrated against Codex 0.159.1 (last
re-run 0.163.0, 2026-10-22) on macOS and 0.162.1 on Linux (bubblewrap,
2026-11-04) with the Sol model pinned then; re-run on macOS with
`gpt-6.2-sol` and Codex 0.176.0 (atlas, 2026-12-11, after the approval-policy
fix): the boundary test passed.
The boundary is Codex's enforcement; the harness cannot re-prove it per run.

## Lifecycle

- The prompt goes to Codex on stdin (as an argument it has silently hung).
- `--stall-timeout` counts both stdout events and session-record growth: Codex
  thinks silently for minutes. `--startup-timeout` applies whatever
  `--stall-timeout` says: a working Codex starts its thread within seconds.
- Gatekeeper preflight: before creating the copy, the harness reads the
  `com.apple.quarantine` attribute of the native binary it will start and
  refuses one that is quarantined and never approved (flag `0x40` missing,
  e.g. `0181`; `01c1` after approval) as `CRASHED`/`preflight`. Only that
  binary is checked (helpers such as `codex-code-mode-host` ran without a
  dialog). An unreadable attribute does not block; the startup timeout still
  ends such a launch.
- The native binary is started, not the npm `codex` launcher, whose own SIGTERM
  handler exits 0 after its child is killed; the native status is the OS's
  (`-15`, `-9`; live `TestLiveSignalAttribution`). Codex 0.176.0 breaks
  this: the native binary catches SIGTERM and exits `1` (atlas, 2026-12-11,
  with the old and the new argv alike), and `TestLiveSignalAttribution`
  fails. The harness still accepts only a negative status, so a reviewer
  killed after `turn.completed` is `CRASHED`, not judged: fail-closed, but a
  post-turn hang now costs the round. A `codex` script whose
  native binary cannot be found is a `preflight` failure, never run through
  the launcher.
- The harness kills the whole process group and checks that the group is gone,
  not just its leader. Ctrl-C kills and reaps the reviewer and writes
  `CRASHED`.
- `unbounded_connection_retries` is disabled, so a capacity problem ends as
  `PROVIDER_ERROR` instead of retrying until the deadline.

## Test fake

`tests/fake_codex.py` receives the production argv and plays each failure: a
wrong model, effort or access program, a cyber-filter refusal, a reroute, a
missing record, delegation in the record or the stream, an unlisted tool,
capacity, an error exit, a crash, a non-zero exit after a completed turn, a
silent hang, a busy hang past the deadline, a post-turn hang, an orphaned
child, malformed final messages. It records its environment (testing the
allowlist) and what it found in its working directory, so the tests prove the
copy is the reviewed state, that its writes never reach the source worktree,
and that the copy is removed after a clean run, a killed run, a SIGTERM to the
harness and a reviewer that left a mode-000 directory (that round is still
recorded in the ledger). The fake refuses to run against the real `~/.codex`
and reaches the CLI only through `tests/harness_entry.py`.
