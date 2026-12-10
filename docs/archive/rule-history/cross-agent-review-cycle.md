# cross-agent-review-cycle: why the rules exist

The skill states each rule with a one-clause reason. This file keeps the
incidents and observations behind them, moved out of `SKILL.md` in the skill
diet of 2026-12-09 (ops-meta `reviews/harness-unhobbling-20261209.md`, findings
13 and 20). Nothing here is a rule of its own.

## Policy

- **One shared copy.** The skill once existed as a Claude copy with a hard
  three-cycle cap and a Codex copy with value-driven stopping; the loop's
  behavior depended on which file a session loaded. A learning log nobody
  promoted let the review skills contradict each other for six weeks. Hence one
  copy under `codex/skills/`, symlinked for every agent, and the `Promotion:`
  line on every log entry.
- **Review until clean** (owner 2026-12-09, "Ich werde bitte nie gefragt und es
  wird bitte nie geparkt. Das mit dem parken ist eine Unsitte."): replaced the
  value-driven stopping rule, the 2-round park and every "ask before another
  round" rule.
- **Review until diminishing returns** (owner 2026-12-10, "review bis sauber
  dauert zu lange.. nur bis diminishing returns.."): replaced review until
  clean after one day. Loops had run on over wording and cases that never
  occur: a rules change of 2026-12-09 took ten rounds (owner: "10 review rounds
  sind ein bisschen viel"), and one slice of 2026-12-10 reached review round 22
  on how a version comparison folds case. The owner had already limited the
  pipy-durable campaign in the same direction (after round 5 only findings
  that can occur in real operation). Never park and never ask stayed.
- **Second Claude account.** The Fable escalation runs on the owner's second
  account (`~/.claude-katharina`). That account was out of service from
  2026-12-03 and is a pool of its own again since 2026-12-09 (agent-run
  CHANGELOG). Inside an agent-run worker the runner's `claude` token shim
  loaded the worker's own token after `env -u`, so the escalation call ran on
  the worker's account (review of the skill diet, 2026-12-09); the call now
  bypasses the shim and loads the chosen account's token itself.

## Supervising implementers

- A wedged implementer produced an empty log and zero file writes for about
  eight hours while liveness checks (`pgrep`) kept passing.
- `pi --print` hung three times: once before any work, once after
  implementation, tests and docs were all correctly written and it only failed
  to exit. Because Pi buffers its summary, the empty log distinguished nothing.
- Reports of green suites proved wrong in practice.
- A worker reported making a parameter required while the saved signature still
  had it optional; the claim survived into the review prompt.
- With several workers on one slice, edits landing during evidence collection
  produced assertions describing neither the old tree nor the new one.
- A whole-map emptiness check was replaced by a single-key absence check:
  strictly weaker, and it read as an ordinary refactor in the diff.

## Shell hazards

Both recurred after being recorded once.

- A wrapper variable named `status` fails in zsh, where it is read-only.
- A search pattern copied from Markdown carried backticks; inside double quotes
  the shell ran them as command substitution, which started a full iOS test
  suite twice during closeout checks and destroyed an in-progress result bundle
  both times. The same happens in an unquoted heredoc building a review prompt:
  one backticked identifier (the likeliest form: the function under review)
  runs silently, and the review starts against text nobody wrote.
- Nested quoting inside one `tmux new-session` string expanded in the outer
  shell before tmux started, giving a pane that exited before the reviewer
  launched.
- Counting a fixed completion sentinel broke when reviewing these skills: their
  docs quote the sentinel and the runner, the reviewer echoes the files it
  reads, and the count reached the threshold mid-review. Hence the per-run
  nonce.

## Harness mechanics

- A `--slice-id` keyed on the branch name made every slice on a long-lived
  branch inherit the previous slice's rounds and hit exit `4` on its first
  round; the default keys on the commit instead.
- Without `--baseline-ref` every round re-sent the whole slice and the reviewer
  kept finding new unrelated concerns in code it had already passed.

## Judging findings

- Reviewers reported a check-mode failure that does not occur, and read a
  slash-containing branch name as a missing path.
- A reviewer shown only an incremental diff inferred a bypass that the
  unchanged guard directly above it prevents.
- Adopted cardinality and epoch wording overgeneralized real behavior: a global
  key can bypass a scoped counter, and shutdown can intentionally skip ordinary
  outcome recording.
- An overbuilt rescue-console step for a proxy-only patch was rejected by the
  owner; the routine patch needed truthful recovery evidence, not a new gate.

## Repair evidence

- A helper-only test kept passing although production stopped calling the
  helper, and an outer envelope catching `TypeError` downgraded a configuration
  failure to a 400 without any helper test noticing.
- A rollback test returning False passed before its failure ever ran.
- A repair that did not compile let the mutated copy, which did, report its
  test as catching the mutation.
- Three rounds spent their Criticals on a hand-rolled encoder for git tree
  entries (submodules, unreadable paths, alternate indexes), each repair
  introducing the next defect. The fix was letting git build the tree, not a
  fourth round of patches.
- In one cycle every round-2 Critical came from round-1 repairs: the fix for a
  secret-exposure warning wrote a raw credential into a snapshot, and the fix
  for one silent omission created another.
- A review round was spent reporting that the backlog still described fixed
  findings as future work.
