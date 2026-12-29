# codex-review-loop changelog

## Unreleased

- Tests: the repository most tests start from is built once and copied. No change to the harness.

- Verdicts take ranges and lists: `accepted:1-8`, `accepted:1,3,5-7,rejected:2`. An id without a
  verdict takes the one before it. Both used to be refused before the start. The parser is shared with
  `pi-review-loop` and `agent-run review --verdicts`.

- Pin ordinary reviews to GPT-6.3 Astra at high effort. Refuse other models and reroutes.

- Findings must state a concrete normal-use trigger to qualify as Critical or
  Warning. Round 3 now requires a recorded accepted Critical or Warning from
  round 2, or a reason describing new behaviour introduced by a repair.
  A coverage retry requires a scoped round with a prior Critical that was
  not rejected.

- Source record (ops-meta `reviews/tagesreview-20261215.md`, Offen 2): the developer
  instructions end with one line `Review source checkout (session record only; outside your
  sandbox, never read it): "<path>"`, the path JSON-encoded (ASCII). Codex keeps the review's
  session transcript, whose working directory is the copy (`<run-dir>/workspace/repo`), so a
  review of a checkout in an excluded folder (`ws-mail`, ...) reached daybook's session store as
  project `repo`; daybook now judges the transcript by this line too. `--source-path <absolute
  path>` names the checkout (default: the worktree root of `--repo`); agent-run's review relay passes the worker's clone.
  The reviewer's boundary is unchanged: the source worktree stays unreadable.

- Round gate: `--continue-after "pre-action check"` passes for a changed plan of a B-class live
  step, which needs a clean round before it runs, whatever the round; the gate refused it. A path
  with line numbers (`a.py:12`) counts as the file when the gate looks for a Warning that survived a
  repair. The default slice id starts with the workspace's directory name: two workspaces with a
  checkout of the same name at the same commit shared one ledger and so one round count.

- Round gate checks the reason (2026-12-15, ops-meta `reviews/session-patterns-20261215.md`,
  Nachtrag "Offen": it only recorded it). `--continue-after` must name a finding of the previous
  round (`#N`, a range `#N-M` of at most 50, or a fingerprint that matches one finding) that is a Critical, or a Warning on a file an earlier
  round of the slice already flagged with a Critical or Warning, and whose latest verdict is not
  `rejected`; `rebase delta` and `red gate repair` pass as before. Otherwise exit `5`, nothing
  ran, and the message lists the eligible findings. Of the three reasons recorded before, one
  ("round 3 accepted Criticals") stood on a round without any Critical. Shared ledger code, so
  `pi-review-loop` checks the same way.
- Reviewer guidance (shared `REVIEWER_GUIDANCE`, 2026-12-15, ops-meta
  `reviews/session-patterns-20261215.md`): the reviewer reads and runs no tests, linters, builds or
  installs (the review sandbox refused most such runs), at most a stdlib-only reproduction under
  `timeout -k 10 110`; paths inside the copy are relative, the review root and files the prompt
  names are read where they are. The skill text starts the harness in Claude Code with
  `run_in_background` and a timeout of at least an hour instead of "foreground only".
- Round gate (ops-meta `reviews/session-patterns-20261215.md`, finding 1: 26 % of Sol rounds
  ran past the third, with no falling finding count): with `--slice-id`, a fourth or later round
  of a slice exits `5` before the quota guard, the bundle or Codex run (`INVALID`,
  `failure_kind` `round_gate`, the refused `round`) unless `--continue-after "<reason>"` names the
  accepted Critical or the behaviour finding that survived a repair; the reason is stored in the
  round's ledger line as `continue_after`. Findings print numbered (`- #1 [...]`), and
  `--verdicts accepted:1,rejected:2` (before the gate, so a refused round still records them) or
  `codex-review-loop verdict --slice-id <id> ...` write a `"kind": "verdicts"` line per judged
  round into the shared ledger. Older ledgers read unchanged; round lines still carry no `kind`.
  The gate and verdict code lives in the shared `claude_review_loop/ledger.py`; `pi-review-loop`
  enforces the same gate, `claude-review-loop` (the Codex workers' relay reviewer) does not;
  `agent-run review --continue-after` carries the reason to a relayed `codex-review-loop`. The
  commit gate's re-reviews pass `--continue-after "rebase delta"` or `"red gate repair"`.
  Appends to a ledger whose last line is torn now end that line first (it used to swallow the next
  round), and a short or failed write is cut back so no partial record is left.
- Daybreak without the model aliases: OpenAI turns off `gpt-daybreak-blue-latest` and
  `gpt-daybreak-red-latest` on 2026-12-18 and asks headless runs for a concrete Daybreak-capable
  model with `-c daybreak=true`. Checked live on 2026-12-15 (Codex 0.177.4): the catalogue marks
  `gpt-6.2-sol` and every newer model unavailable for Daybreak (`gpt-6.2-sol` with
  `-c daybreak=true` fails), `gpt-6-sol` with it records `cyber_access_program` `daybreak_blue`,
  and the same model under `daybreak_red` is refused. Both Daybreak programs now run `gpt-6-sol`
  with `-c daybreak=true` plus their `--cyber-access-program`; it is the one exception to the
  GPT-6.2 floor (`check_floor(model, access_program)`), refused without a Daybreak program by the
  CLI, the command builder and `audit.judge`. Because the Daybreak model also runs under
  `standard`, the proof is the `cyber_access_program` of every turn, which the audit already
  pinned (a missing field fails). The fake reviewer records `daybreak_blue` for
  `-c daybreak=true` without the flag, as Codex does.
- Codex 0.176.0 (atlas, sr-integrate49, 2026-12-11): every command the reviewer ran was
  rejected with "approval request failed", and three rounds ended as ISSUES "review blocked"
  instead of a review. From 0.176.0 the global `codex -a never exec` no longer reaches `exec`,
  whose default became `on-request` (`untrusted` with the harness's untrusted-project override),
  and `codex exec` rejects every approval request. The harness now passes
  `-c approval_policy="never"` inside `exec` (0.172.0 and 0.176.0 both record `never`), and the
  session audit fails closed: a turn under another approval policy, or without one, makes the
  result `INVALID` with the new `failure_kind` `approval_policy` instead of a verdict.
  `result.json` gains `observed_approval_policies`. The fake reviewer plays 0.176.0's resolution
  (only the override inside `exec` counts), so the old argv fails the suite. The manual tmux
  fallback in `cross-agent-review-cycle` uses the same override.
- Canary on Codex 0.176.0 with `gpt-6.2-sol` (atlas, 2026-12-11): the boundary test passed. The
  signal check failed: 0.176.0 exits `1` on SIGTERM instead of dying of it, so a reviewer killed
  after a completed turn now ends `CRASHED` instead of being judged. Kept fail-closed; documented
  in `reference.md` (**Lifecycle**, **Canary**) and `SKILL.md`.
- Review only until returns diminish (owner 2026-12-10): `SKILL.md` refers to
  `cross-agent-review-cycle`, **Review Until Diminishing Returns**. Exit `1` says that another
  round follows only after a behaviour finding; exit `4` no longer says that it never ends the
  loop (whether another round follows is that skill's rule). No change to the harness itself.
- The quota guard reads the Codex limit live from `codex app-server` with the review's Codex
  home, else from its session records (`tools/codex-quota-guard`, scout L 1210). The test
  package sets `CODEX_QUOTA_LIVE=0`; the installed-entry-point quota test sets it explicitly.
- Skill diet (2026-12-09): `SKILL.md` keeps invocation, exit codes, failure kinds and the
  driver's next step, model and effort pins, the quota guard, a boundary summary and Daybreak;
  the sandbox profile, PyPowSyBl carve-out, session-audit limits, lifecycle internals and the
  test fake moved to `reference.md`, incident history to
  `docs/archive/rule-history/codex-review-loop.md`. Loop policy is only referenced
  (`cross-agent-review-cycle`); shared mechanics (copy, bundle, baselines, ledger, slot pool,
  receipts) are described once in `claude-review-loop`. No behavior change.

- The reviewer's instructions bound what it runs in its copy (owner 2026-12-09: too many heavy
  test runs; 2026-12-07 to 09 reviewers started 718 test commands in 238 review sessions, none
  through a slot, among them whole test directories and an end-to-end run): at most the test files
  a finding is about, no parallel workers, two minutes per run (`timeout -k 10 110`, so a process
  that ignores the first signal is killed); never a suite, a test directory or
  an end-to-end, GUI, browser or simulator run. Testing the change stays the caller's job. The
  text is the shared `REVIEWER_GUIDANCE` of claude-review-loop, so the Claude and Pi reviewers get
  it too.

- A blocked gate (quota guard refusal, two failed attempts) no longer says "stop and report, do
  not substitute another reviewer". The harness still never substitutes; the driver follows
  `cross-agent-review-cycle`, **Review Until Clean**: the alternative reviewer the brief or
  `multi-agent-coordination` (Quota pacing rule 5) names, recorded as such, or a blocked gate
  resumed when the reviewer is back, never a park.

- Review until clean (owner 2026-12-09): exit `4` (slice ledger: not
  converging) no longer ends the loop. Treat its findings like exit `1`; when
  the signal holds on the adjudicated findings (a finding rejected with
  evidence does not count), raise the implementer's effort and simplify the
  design; continue until the last round is clean; never park and never ask the owner about review rounds
  (`cross-agent-review-cycle`, **Review Until Clean**). Exit `3` is reported
  with its slot holder instead of asking the user. The shared ledger's
  `convergence.reason` texts now say to simplify instead of to stop. A valid
  exit `1`/`4` round passes the commit gate only through the driver's
  adjudication (every Critical/Warning rejected with evidence, Suggestions
  disposed, bundle skips/truncations/redactions checked); it is never
  relabeled `CLEAN`.
- The review model is now `gpt-6.2-sol` (was `gpt-6.1-sol`), still at `high`
  by default and `medium` on request, with the same fail-closed pin: any other
  model, a reroute or a different effort in the session record is
  `model_mismatch`. New GPT-6.2 floor (owner rule 2026-11-18): `--model` with
  an id below 6.2 (`gpt-6.1-sol`, `gpt-6-sol`, ...) is refused as `INVALID`
  before anything runs with "older than GPT-6.2", `codex_cmd` and `model_for`
  raise for such an id, and an audit that finds a turn on one names it as
  below the floor. `gpt-6.2-astra` is not a review model and is refused like
  any other id.
- A Codex that macOS Gatekeeper holds at its first launch no longer stalls a
  review for ten minutes without a word. On 2026-11-13 Homebrew's `codex`
  cask installed Codex 0.168.0 with the `com.apple.quarantine` attribute; its
  first launch waited on a Gatekeeper dialog on the screen of a headless Mac,
  so two reviews printed nothing, wrote no session record and ended `STALLED`
  with an empty `error` - while `codex exec` worked once someone had confirmed
  the dialog. The CLI flags and event stream were unchanged in 0.168.0.
  - Before the repository copy is made, the native binary's quarantine
    attribute is read; a binary that is quarantined and was never approved is
    refused as `CRASHED` / `preflight` without starting Codex, and `error`
    says how to approve it or clear the attribute.
  - New `--startup-timeout` (default 120s): a Codex that has not reported
    `thread.started` that long after its launch is killed as `STALLED` /
    `stall`, independent of `--stall-timeout`.
  - Every stall and deadline result now carries a one-line `error` (which
    timeout ended the run, and for a run that never started a thread, the
    Gatekeeper hint), printed after `failure:` on the terminal.
