# agent-stuff

Public home for reusable coding agent skills, distributed to each agent via
chezmoi symlinks.

The Work App's `account_override` flag selects the worker pool for new
agent-run attempts at admission. See [agent-run launch](tools/agent-run/README.md#launch-as-katharinarunsh-and-codexrunsh-did)
for affected run kinds and review behavior.

## Skill inventory

| Agent | Skill | Purpose |
|-------|-------|---------|
| Codex | `commit-workflow` | Inspect, validate within the test budget (static checks and affected tests), and commit changes with docs sync |
| Codex, Claude | `cross-agent-review-cycle` | Canonical independent review loop: fix and re-review only until returns diminish (two rounds by default, with a third for a confirmed normal-use defect or a repair that introduces behaviour needing review), never park, never ask the owner about rounds (owner 2026-12-09), a round 4 or later only after a Critical or a failed repair and with raised effort and a simpler design; owns reviewer selection, models and effort, effort escalation, hard-case escalation (Claude Fable 5.2 on the second Claude account, only for disputes, non-converging loops and hard problems), scope containment, the commit gate and the implementer's test budget in short. The rarely used Codex tmux branch is in `codex-tmux-branch.md`. One shared copy under `codex/skills/`, symlinked for both agents |
| Codex, Claude, Pi | `work-ledger` | How coordinators read and update the work app through its `work` CLI/API (on the Studio and atlas via the chezmoi-managed `work` command, which loads the token without echoing it): stage ladder, verify-before-write, progress notes, inbox receipts, agent attribution and the lost-update guard, C-class owner requests and responses (no routine acceptance asks), usage reports, runs (since the 2026-12-03 cutover the queued work-app runs are the dispatch list; the file flow only after a rollback); check the owner's rejections with `work rejected` before proposing work. Agent-neutral like `cross-agent-review-cycle`: one copy under `codex/skills/`, symlinked for every agent |
| Codex, Claude, Pi | `multi-agent-coordination` | How a coordinator runs many workers on the work app: roles (Codex implements, reviews through the relay, pushes the integration branch and deploys as briefed; Claude clerks deliver stored bundles; scouts), campaign overrides (never the review rule), A/B/C decision classes, quota pacing, brief checklist with the coordinator's test-budget rules (suites only where named, no browser/simulator/database suites for Codex, long-runner lane, `heavy-slot --stats`), herdr and handoffs; the owner's chat instructions and delegated mandate are authoritative; no re-proposing rejected ideas; an agent whose requested way fails says so at once instead of switching silently (owner 2026-12-17). The pre-cutover file flow only after a rollback (`file-flow.md`). Agent-neutral; one copy under `codex/skills/`, symlinked for every agent |
| Codex, Claude, Pi | `work-session` | What every interactive session (Claude Desktop, Happy, Codex, Pi) does with the work app (work-ledger `98a18ca`): when an item exists (concept section 4), search, a fixed key per matter (`buchhaltung-2026-12`, `mail-<thread hash>`; mail items get `campaign=mail`, a hash note with the full thread hash, 12 digits on a collision, `journal` when unclear, the same key as daybook's mail check), create or return (`work upsert --create-only`), the executing session on the item (`work session`; a session still running elsewhere is taken over only after asking the owner "dort weiter / hier übernehmen / getrennt"), a handover note at every essential decision and `--handover` for another coordination, close with result and evidence, "done myself" with the real date (`work done`), targeted transcript reading for gaps; the session names itself after the item key (owner 2026-12-17); a requested way that fails is reported at once, never silently replaced; until a mail went out with a text the owner wrote or approved, a text or draft an agent wrote for it is neither done nor "draft ready" but "unbeantwortet, mit Jochen von vorn durchgehen", drafts only on the owner's explicit request (owner 2026-12-17); everything the work needs may go into the work app, never secrets, nothing private in repositories (owner 2026-12-16). Not for agent-run workers. One shared copy under `codex/skills/`, symlinked for every agent |
| Claude, Codex | `coordinator-start` | `coordinator-start <topic>` for every topic of the topic tree, in Claude Desktop or Happy on studio (without a topic: the Stamm in `~/projects/matters`, registered under its own key `stamm`, no subject topic): loads `multi-agent-coordination`, `work-ledger` and `work-session`, names the session `[<Topic>]` (`[Stamm]`, `[Büro-Haushalt]`; owner 2026-12-17), takes the topic list from the private `~/.config/agent-stuff/topics.md` and the register, reads mandate and state from the work app's register of coordinations, registers or proposes this session as lead (handover only with the owner's confirmation; the version is the session's fence, 412 means replaced), sends `coord-<topic>` heartbeats with client, host and user, reads old transcripts only for concrete gaps, runs the periodic check (Stamm v12, topic v7, journal v6 in the `journal` skill, all with [coordination inboxes](docs/coordination-inbox.md)), reports in German and keeps exactly one recurring check (in Claude Desktop `tools/coord-check` as a background command, no cron job; in Happy, where it runs as a task, never a thread, a chain of `schedule_message` to itself whose pending link the heartbeat note records); mail to-dos (`campaign=mail`) are looked at, nominated only where the owner must answer, closed when the mail check reports them done, never drafted unasked; topic coordinators and the Stamm nominate, [Journal] presents the owner's daily 0-5 points and records them (`work daily record`). File-flow prompt only after a rollback (`file-flow.md`). One copy under `codex/skills/`, symlinked into `~/.claude/skills` and `~/.codex/skills` |
| Codex | `goal-handoff` | Generate a compact goal condition for another agent session |
| Codex | `implement-handoff` | Generate an implementation prompt for a second agent |
| Codex | `claude-review-loop` | Default reviewer for every implementer: supervised, fail-closed Claude review gate (Opus 5.6 at high by default; `CLAUDE_CONFIG_DIR` selects the account) in a sandboxed throwaway copy; a Suggestion-only round exits `0` as `SUGGESTIONS_ONLY`; describes the copy, bundle, baselines, ledger and slot pool shared by all three review harnesses (details in `reference.md`) |
| Codex | `review-handoff` | Generate a code review prompt for a second agent |
| Codex | `parity-improve` | pipy only: turn captured parity-loop lessons into gated edits to skills, docs, tests or the harness |
| Codex | `pipy-parity-loop` | pipy only: drive one pi-mono parity gap end to end (select, plan, different-family review, implement, docs, review until returns diminish, commit) |
| Codex | `workspace-wrap-up` | Wrap up a multi-repo workspace (ops-control `just workspace-create`): validate, commit per repo, sync/promote, report pushed refs; installed in the separate client Codex home (private dotfiles), not in `~/.codex/skills` |
| Codex | `opus-review-loop` | Legacy compatibility shim for `claude-review-loop`, not installed; new references use `claude-review-loop` |
| Codex, Claude | `tmux-transient-ui-verify` | Compare transient terminal UI states (spinners, streaming text, cursor, footer) from sampled tmux frames; two copies (`codex/` also writes cursor and row-delta tables), the Claude one in `~/.claude/skills`, the Codex one in the separate client Codex home (private dotfiles) |
| Claude | `journal` | The owner's fixed daily session [Journal] (`coordinator-start journal`; Claude Desktop leads, Happy is the fallback; owner 2026-12-17): reviews Work App and Git activity with `day_review.py`, writes chronological bullets and corrects individual lines in the Obsidian daily note with the owner through `journal_note.py` (sync checks and atomic writes), turns tasks into life items of the responsible topic (create or get, deadlines only as marked proposals), shows the daily 0-5 points from every coordination's `Für Jochen:` lines and records them (`work daily record`); reads the Work App morning bundle, Journal to-dos and yesterday's observability findings; marks corrections for the responsible inbox and asks the owner to route unclear intake to-dos; its periodic check prompt. Telegram for urgent points is not built |
| Claude | `goal-handoff` | Generate a compact goal condition for another agent session |
| Claude | `handoff-impl` | Generate an implementation prompt for a second agent |
| Claude | `handoff-review` | Generate a code review prompt for a second agent |
| Claude | `pi-review-loop` | Fail-closed Pi gate pinned to `openai-codex/gpt-6.2-sol` at medium (high on request), unsandboxed throwaway copy; uses claude-review-loop's shared bundle and ledger; Pi failure classification and the quota-guard fallback |
| Claude | `codex-review-loop` | Fallback reviewer on the OpenAI subscription when Claude is unavailable: fail-closed Codex gate pinned to `gpt-6.3-astra` at high (medium on request), model proven from Codex's session record, sandboxed throwaway copy, quota guard before every run; Daybreak Blue (`--cyber-access-program daybreak_blue`) only for explicitly requested security reviews; details in `reference.md` |
| Claude | `claude-review-loop` (shared dependency) | Supervised gate provided by the sibling Codex skill |
| Claude | `cmsg` (command) | Commit with a clean message, no self-references |
| Pi | `commit-ready` | Assess commit readiness within the test budget without creating a commit |
| Pi | `commit-workflow` | Inspect, validate within the test budget (static checks and affected tests), and commit changes with docs sync |
| Pi | `review-handoff` | Generate a code review prompt for a second agent |

## Tools

| Tool | Purpose |
|------|---------|
| [`tools/workspace-gc`](tools/workspace-gc/README.md) | Live inventory of agent checkouts under `~/workspaces` (classes A removable / B after a local bundle (`remove --apply --bundle`) / C needs owner / D keep), guarded removal of class A and of leftover empty workspace directories (dry run by default), a report of workspace directories that hold no checkout, and the daily Studio job that removes both and writes the report. Fully published job clones follow the ordinary class A rules. Coordination close records can establish supersession for unpublished job commits. The `work-ledger` closeout step uses its single-path `remove` |
| [`tools/agent-auth`](tools/agent-auth/README.md) | Long-lived agent logins of the user: `setup ACCOUNT` (once a year per Claude account) runs `claude setup-token`, reads the token without showing it, checks it and puts it into `~/.config/claude-main/oauth-token` or `~/.config/claude-katharina/oauth-token` (mode 600) on studio and atlas (ssh, token on stdin), into the user's Happy daemon and into the vibe Happy daemon (agent-run, obs-triage and the coord-watchdog diagnosis run read the files), `sync` catches up a host that was offline, `check` reports token files (mode, shape, age against the one-year lifetime), the keychain login where there is none, Codex's ChatGPT login and the dates of tokens kept in the Happy daemons; coord-watchdog runs `check` every hour on studio and atlas and sends expiring or broken logins to the owner with the one command that fixes them; never prints a token |
| [`tools/codex-quota-guard`](tools/codex-quota-guard/README.md) | Exits 3 while the Codex subscription limit is used up (Codex would spend paid credits instead of refusing) or unknown; read live from `codex app-server`, else from Codex's session records of the last 30 minutes. codex-review-loop and pi-review-loop run it before every review; Codex worker launchers call it first |
| [`tools/claude-usage-read`](tools/claude-usage-read/README.md) | Reads a Claude account's weekly usage (percent, reset time) through `claude -p /usage` instead of the interactive `/usage` dialog, which blocked a worker pane; `--report` sends the weekly windows to `work usage report`; reads `~/.claude` with `CLAUDE_CONFIG_DIR` unset (keychain login); run every 15 minutes on the Studio by the chezmoi LaunchAgent `de.wersdoerfer.usage-collect` |
| [`tools/obs-triage`](tools/obs-triage/README.md) | The LLM half of the daily observability routine (Studio LaunchAgents via chezmoi): reads macmini's deterministic evidence pack in rounds of one headless Claude run without tools (`claude-opus-5-5`, medium, claude-katharina account, no fallback model; Codex until 2026-11-21), files only genuinely new problems as work items and sends one digest through Nyxmon (with optional Journal handoff for routine findings); also reports launchd crash loops and unloaded jobs of studio and atlas to Nyxmon every ten minutes and starts the Monday review worker |
| [`tools/tm-guard`](tools/tm-guard/README.md) | Five-minute Time Machine stall probe on the Studio (LaunchAgent via chezmoi): whether `tmutil status` answers within 120 s (a hung child is killed by its own PID and blocks further runs while it lives), phase, progress and the newest band write in the bundle on fractal (read-only SSH while running or when status is unknown); reported to macmini for Nyxmon's "Studio Time Machine progress" check (2 h without progress warns, 6 h, a silent `tmutil` or a silent probe is critical) |
| [`tools/coord-watchdog`](tools/coord-watchdog/README.md) | Deterministic five-minute check of the coordination pipeline (LaunchAgent via chezmoi on studio, and on atlas since the work-app cutover; in work-app mode it reads runs, flags and heartbeats from the work app and sends its own `watchdog-<host>` heartbeat with the host's load and heavy-slot queue, which the work app uses for host placement; every topic coordination's `coord-<topic>` sign of life (registered ones by the heartbeat of their current version, unregistered ones by their last beat; older than 2 hours is the owner-step finding `coord-stale`); file mode: Codex feeder/queue/`automerge.off`, stuck or unacknowledged Katharina workers (`coordination/acks/<name>`; workers handed to atlas by `atlas-run.sh` are checked on atlas over ssh), usage freshness, the coordinator heartbeat (`coordination/coordinator.heartbeat`), nearly all CPUs busy for half an hour and swap above 16 GB; escalates each finding once (one bounded Opus diagnosis run that may only restart a dead feeder, then a notification to a log file and the work-app item `coord-watchdog`); a silent Happy coordination on its host is nudged with `coordinator-start <topic>` first; one that stays silent and a broken login also go to Telegram; a Happy daemon that does not answer is `happy-down`); once a day on studio (`DAILY_HOST`) it also sums up the harness problems of the finished runs' reports (`## Runner: harness problems`, grouped by text) and runs `tools/lock-audit`, each reporting only what is new |
| [`tools/coord-check`](tools/coord-check/README.md) | The periodic check of a coordination as a background command of its Claude Desktop session, instead of a cron job (which keeps Desktop from starting new sessions): `loop <topic>` sends the fenced heartbeat every 30 minutes and ends, which wakes the session, on confirmed news, on a replaced coordination, and every 50 minutes for the full check with everything still open and, once a week, the items and questions untouched for 7 days; one instance per coordination and host, ends with its session; `once` prints the state, `status` says whether a loop runs |
| [`tools/after-reboot`](tools/after-reboot/README.md) | Runs at the GUI login after a reboot of studio or atlas (chezmoi LaunchAgent `de.wersdoerfer.after-reboot`): for up to 20 minutes, and for points still open every 10 minutes after that, it checks network, ssh-agent keys, the SOCKS tunnel, the PAC server, a relay sync job and agent-run, kickstarts `ssh-add-keychain` while keys are missing and the relay sync job once the tunnel is up (site labels from the private `~/.config/agent-stuff/site.env`), runs `agent-run after-boot` (runs the shutdown, reboot or a logout killed are restarted as `work run restart` would and started again; a later login in the same boot repeats only this check), points out a browser restored before the PAC server; result in `~/.local/state/after-reboot/latest.txt`, as a note on the work item `reboot-resilience` and as a notification when something is left |
| [`tools/pane-watchdog`](tools/pane-watchdog/README.md) | Read-only scan of herdr panes on given machines for open `/usage`, trust and permission dialogs, finished turns that ask the owner a question, and typed input; ignores dim ghost-text suggestions and never sends keys |
| [`tools/agent-run`](tools/agent-run/README.md) | One runner for coordination runs on studio and atlas, backed by the work app's runs API (work-ledger `docs/runs-api.md`): `agent-run <name>` (local lock, `start`, worker in its own process group registered before it works, heartbeats, cancel, `result.json` then `finish`), Claude/Codex launch as the old `run.sh` scripts, Codex direct delivery with the repository lock and a verified integration SHA, secret-checked and fetch-proven handoff bundles for clerks, clerk integration intent journal, `deliver`/`resync`/`gc`/`schedule`/`plan-round`; in operation since the 2026-12-03 cutover (LaunchAgents on studio and atlas); a run with host `any` that is not assigned and does not integrate can be moved by the work app at `start` to a host with fresh capacity data that is clearly less loaded and has a pool for it, the second Claude account runs as pool `claude-katharina` (`--account katharina`), and every worker has `heavy-slot` on its PATH |
| [`coordination/`](coordination/README.md) | The coordination rules and brief templates, versioned and authoritative since the 2026-12-03 cutover; campaign add-ons carry an `Expires:` date; its suite fails on an expired add-on or a secret-check finding |
| [`tools/heavy-slot`](tools/heavy-slot/README.md) | Machine-wide cap for heavy steps of parallel workers: `heavy-slot -- just test` runs once one of the host's `flock` slots (`~/.config/heavy-slot/config`: studio 5, atlas 6; a waiting caller follows a change of it) is free and enough CPUs are idle; `--exclusive` for load tests, `--status [--json]` with load, threshold and queue; agent-run puts it on every worker's PATH and the rules send every test run over about a minute through it |
| [`tools/load-recorder`](tools/load-recorder/README.md) | Process snapshot (PID, parent, state, CPU, memory, program name without arguments; load and swap) when the 1-minute load of a Mac is above 64: at most one in 10 minutes, the 50 newest kept in `~/.local/state/load-recorder`; run every minute on atlas by the chezmoi LaunchAgent `de.wersdoerfer.load-recorder` |
| [`tools/lock-audit`](tools/lock-audit/README.md) | Checks the registry packages of `uv.lock`, `Cargo.lock`, `package-lock.json` and `go.mod` against OSV (`querybatch` in blocks, details only for hits, withdrawn advisories ignored), and 34 packages (PyPI and npm) also against the advisories in their GitHub repository, which OSV lacks (read with the login of `gh`): id, severity, fix version and dependency group per finding; exit 0 clean, 1 findings, 2 error (never "clean"); `--json` and an allowlist with reason and expiry date. coord-watchdog runs it once a day on studio over the owner's repos with a lockfile and reports one line per package version with a new advisory |
| [`tools/session-metrics`](tools/session-metrics/README.md) | Weekly key figures of the agent sessions on a host (ops-meta `reviews/session-patterns-20261215.md`, proposal 10): review rounds and Critical/Warning per round by the reviewer of a slice's first round, agent-run attempts by pool, end state and duration, harness problems by class, how briefs state their working rules (`brief-kind`, hand-copied blocks, stale "until clean" rules) and heavy-slot admissions without end line; counts only, no brief or command text. A chezmoi LaunchAgent writes `~/.local/state/session-metrics/<day>.json` every Monday on studio and atlas, and Daybook Sessions ships that folder to the `agent-sessions` bucket |
| [`tools/model-floor`](tools/model-floor/README.md) | `model-floor-check` reports OpenAI model ids below GPT-6.2 (owner rule 2026-11-18) outside history; its suite runs the check over this repository |
| [`tools/lage`](tools/lage/README.md) | Date, weekday, time and, per subscription, usage, next reset and the owner's approval with full dates, put in front of every coordination: Claude Code `UserPromptSubmit` hook, `coord-check` output, and `AGENTS.md` in the task folder of a coordination in Happy |
| [`tools/guard-projects`](tools/guard-projects/README.md) | Opt-in Claude Code `PreToolUse` hook that keeps `~/projects` read-only for agents and blocks pushes outside `github.com/ephes/`, plus `check-push-remote` for pre-push checks |
| [`tools/guard-ssh-sudo`](tools/guard-ssh-sudo/README.md) | Claude Code `PreToolUse` hook (enabled for every session via the chezmoi `~/.claude/settings.json`) that refuses a command holding `sudo` and an `ssh` login not shown to be root: on the hosts agents log in as root only, and every failed sudo there mails the owner |

## CI

GitHub Actions (`.github/workflows/ci.yml`) runs only on manual dispatch
(`workflow_dispatch`), with no secrets; the local checks are the gate. The
workflow runs:

- the hermetic unittest suites of `claude-review-loop`, `codex-review-loop`,
  `pi-review-loop`, `tools/workspace-gc`, `tools/guard-projects`, `tools/guard-ssh-sudo`, `tools/codex-quota-guard`,
  `tools/claude-usage-read`, `tools/pane-watchdog`, `tools/coord-watchdog`, `tools/coord-check`, `tools/lage`, `tools/after-reboot`, `tools/model-floor`, `tools/lock-audit`, `tools/agent-auth` and `tools/load-recorder`, on a macOS runner because the
  harnesses target the Studio. The live model canaries stay skipped: never set
  `CODEX_REVIEW_RUN_CANARY` or `CLAUDE_REVIEW_RUN_CLAUDE_CANARY` in CI.
- the `journal` skill's note helper suite (`claude/skills/journal`,
  `discover -s tests`).
- `.github/scripts/check_skill_frontmatter.py`: every `*/skills/*/SKILL.md`
  has YAML frontmatter whose `name` matches its directory and a non-empty
  `description` (needs PyYAML).

`.github/scripts/check_skill_inventory.py` (stdlib, local only; its tests:
`python3 -m unittest discover -s .github/scripts/tests -t .github/scripts`)
fails when a directory with a `SKILL.md` has no row for its agent in the
skill inventory table above (the Agent column names the agent, or the Purpose
column says "one copy under `<agent>/skills/`" or "one shared copy under
`<agent>/skills/`" for a shared copy; the path is matched exactly), is missing from its
agent's `skills/` block in the repo structure below,
or when that block lists a skill directory that does not exist.

Before a push the test budget decides what runs
(`coordination/rules/common.md`, "Test budget"): the checks that look at the
repository as a whole, and the test files of the code the change affects. A
whole suite runs when a brief names it or when the effect of a change cannot
be narrowed.

- Before every push, because any change can trip them (a few seconds
  together): `.github/scripts/check_skill_frontmatter.py` and
  `.github/scripts/check_skill_inventory.py` (every `SKILL.md`),
  the `tools/model-floor` suite (every tracked file) and `coordination/tests`
  (the rules and templates, and a secret check over every tracked file).
- The affected test files: those of the touched code, of the code that uses
  it, and the edited test files. Two examples: a change to
  `tools/agent-run/agent_run/launch.py` affects `tests.test_agent_run` and
  `tests.test_relay`, which both start runs through it
  (`cd tools/agent-run && ../heavy-slot/bin/heavy-slot -- python3.14 -m unittest tests.test_agent_run tests.test_relay`:
  about a minute and a half, and every run over about a minute goes through heavy-slot);
  code the three review skills share (`claude_review_loop/bundle.py`,
  `ledger.py`, `lock.py`, `redact.py`, `workspace.py`) affects the test files
  of every skill that uses it.

Run a suite locally the same way, e.g.
`cd tools/workspace-gc && python3.14 -m unittest discover -s tests -t .` (the
skill suites use `discover -s tests` from the skill directory). Use Python
3.11+ for the suites; CI uses 3.14. The three review CLI launchers accept
`python3 <skill>/bin/<review-loop>` even with system Python 3.9: before
importing the harness they select the newest working `python3.1x` on PATH
(3.19 down to 3.10), or exit with a one-line prerequisite error.

Tests must not depend on how busy the machine is, and should not wait longer than they have to:

- Wait for the event itself (a file, a line of output, a process gone) with a generous limit, never for a fixed time
  that is "surely enough". Let the test release the program it holds back, instead of letting it sleep.
- Write stub programs with `write_stub` from `tools/testkit/stubs.py`. macOS examines every new executable file at its
  first start (118 ms against 3 ms on atlas, 2026-12-29), so a suite that writes its own stub in each test spends most
  of its time there.
- Build a git repository that many tests start from once per process and copy it (`committed_repo`, `network_repo`,
  `bare_remote` in the suites' helpers).
- Polling intervals of the real program are shortened from the outside (`tests/fast_heavy_slot.py`,
  `tests/quick_agent_run.py`), and some tests keep starting the real program unchanged.

The `tools/model-floor` suite fails when an OpenAI model id below GPT-6.2
appears outside history in this repository's tracked (and new, not ignored)
files; it reads every tracked file, so it runs before every push.

`coordination/tests` (`cd coordination && python3 -m unittest discover -s tests -t .`) runs
before every push too: it runs the secret check (the same module as `agent-run check-secrets`) over
every file in `coordination/`, scans every tracked file of the repo (no finding outside a `tests/`
directory, no Telegram bot token anywhere) and fails on an expired campaign add-on. `tools/agent-run` runs its
suite (about 2 minutes, real processes and local git remotes) the same way as the other tools, through
`heavy-slot --` like every run over about a minute.

The synthetic tmux sampler suite runs explicitly with
`cd codex/skills/tmux-transient-ui-verify && python3.14 -m unittest discover -s tests`.
It exercises both sampler copies without live panes or prompt sends. The workflow
is unchanged under the owner’s no-new-Actions policy; run this suite locally.
The tmux reviewer model guard has its own check with Fish and a fake Codex
binary (`cd codex/skills/cross-agent-review-cycle && python3.14 -m unittest discover -s tests`).

## Repo structure

```text
agent-stuff/
  .github/              # CI workflow, the frontmatter and skill inventory checks
  docs/
    review-cycle-log.md
    archive/            # closed log history
      rule-history/     # incident background of skill rules, moved out of the skills
    specs/
    plans/
  codex/
    README.md
    skills/
      commit-workflow/
      cross-agent-review-cycle/
      goal-handoff/
      implement-handoff/
      claude-review-loop/
      opus-review-loop/  # legacy compatibility shim
      review-handoff/
      work-ledger/       # shared by Codex, Claude and Pi
      work-session/      # shared by Codex, Claude and Pi
      multi-agent-coordination/  # shared by Codex, Claude and Pi
      coordinator-start/ # installed for Claude and Codex
      parity-improve/
      pipy-parity-loop/
      tmux-transient-ui-verify/
      workspace-wrap-up/
  claude/
    README.md
    skills/
      goal-handoff/
      handoff-impl/
      handoff-review/
      journal/           # [Journal]: daily note, to-dos, daily selection
      pi-review-loop/
      codex-review-loop/
      tmux-transient-ui-verify/
    commands/
      cmsg.md
  pi/
    README.md
    skills/
      commit-ready/
      commit-workflow/
      review-handoff/
  tools/
    workspace-gc/       # agent-neutral CLI, not a skill; run from this checkout
    guard-projects/     # opt-in PreToolUse hook and pre-push owner check
    guard-ssh-sudo/     # PreToolUse hook: no sudo over a non-root ssh login
    claude-usage-read/  # weekly Claude usage via `claude -p /usage`, optional work report
    pane-watchdog/      # read-only herdr pane scan for dialogs, questions, typed input
    coord-check/        # periodic check of a coordination as a background command (stdlib)
    lage/               # date and subscriptions in front of every coordination (stdlib)
    agent-run/          # runner for coordination runs against the work app (stdlib)
    lock-audit/         # lockfiles against OSV (stdlib), run daily by coord-watchdog
    session-metrics/    # weekly key figures of reviews, runs, harness problems and heavy-slot (stdlib)
    testkit/            # shared by the test suites, not a tool: stub programs macOS starts without a delay
  coordination/         # versioned rules (rules/), campaign add-ons, brief templates, skip list
  README.md
```

Each agent directory has its own README with agent-specific details (what stays
private, install constraints). Skills may include supporting files beyond
`SKILL.md` — for example, `pi/skills/review-handoff/scripts/gather-changes.sh`.

## How skills get installed

Skills are installed via chezmoi symlinks. The dotfiles repo
(`~/.local/share/chezmoi`) handles two things:

**1. Cloning this repo** via `.chezmoiexternal.toml`:

```toml
["projects/agent-stuff"]
    type = "git-repo"
    url = "git@github.com:ephes/agent-stuff.git"
    refreshPeriod = "168h"
```

This clones the repo on first `chezmoi apply` and pulls updates weekly.
chezmoi processes external entries before deploying managed files, so the
repo is guaranteed to exist before symlinks are created.

**2. Creating symlinks** via templates like:

```
# Example: dot_claude/skills/symlink_handoff-impl.tmpl
{{ .chezmoi.homeDir }}/projects/agent-stuff/claude/skills/handoff-impl
```

Most skills are path-agnostic, and the concrete clone path is normally a
dotfiles-level choice. The shared Claude review workflow is the explicit current
exception: its Codex/Claude skill instructions resolve the authoritative harness
and review log under `~/projects/agent-stuff`. Install this repository at that
path, or update those shared-workflow references together when deploying it
elsewhere.

## Adding or updating a skill

1. Create or edit the skill under the appropriate agent directory
   (e.g., `claude/skills/my-skill/SKILL.md`)
2. If this is a new skill, add a symlink template to the dotfiles repo
   (e.g., `dot_claude/skills/symlink_my-skill.tmpl`)
3. Run `chezmoi apply`
4. Update the agent's README and the skill inventory table above

Similar skills across agents are intentionally kept separate so each version
can be tuned to its agent's model, tool names, and interaction patterns. The
exception is `cross-agent-review-cycle`: it is agent-neutral policy, and keeping
two copies let them drift into contradictory stopping rules, so every agent
symlinks the single copy under `codex/skills/`. `work-ledger` follows the same
rule: it describes a shared data contract, not agent mechanics, and so do
`multi-agent-coordination`, which is coordination policy, and `work-session`,
the per-session routine on that contract.

## Handoff review consistency

Implementation and review handoffs carry the canonical review policy (only
until returns diminish), cumulative finding dispositions, and scoped repair context into fresh
sessions. Implementation-only workers leave review to the independent driver;
explicit end-to-end ownership permits installed review harnesses. Advisory
closure is reported as advisory, and failed attempts never count as reviews.
Synthetic behavioral forward checks are in
[docs/fixtures/handoff-review/requests.md](docs/fixtures/handoff-review/requests.md).

The canonical policy, handoffs and `pi-review-loop` all require Pi
`openai-codex/gpt-6.2-sol`. A required Pi gate needs Pi's OpenAI Codex subscription login and
a Pi model catalog that lists `gpt-6.2-sol`; when either is missing the gate
is blocked, without a model/provider substitution.

## OpenAI model floor

Owner rule (2026-11-18): no OpenAI model older than GPT-6.2 is used anywhere
in the agent tooling. Reviews run on Claude Opus 5.6 at high effort first,
also for work Claude implemented; `gpt-6.3-astra` at high effort is the
fallback (owner 2026-12-28). For Codex implementations use
`codex exec -m gpt-6.3-astra -c model_reasoning_effort=high`
or request `--model gpt-6.3-astra --effort high` when creating a work-app run.
For a work-app run, verify the admitted model and effort in the start log.
See the [launch reference](tools/agent-run/README.md#launch-as-katharinarunsh-and-codexrunsh-did).
The worker launcher also accepts `gpt-6.2-astra`. Pi keeps its separate model pin.
`codex-review-loop` and `pi-review-loop` refuse every id below 6.2 before
anything runs, with one exception: OpenAI retired the Daybreak model aliases
on 2026-12-18 and serves Daybreak on no model from 6.2 up, so an explicitly
requested Daybreak security review runs Daybreak on `gpt-6-sol` with
`-c daybreak=true`, only under `--cyber-access-program daybreak_blue` or
`daybreak_red` (owner brief 2026-12-15). [`tools/model-floor`](tools/model-floor/README.md)
fails when an id below 6.2 appears outside history (`CHANGELOG*`, `docs/archive/`,
`docs/plans/`, `docs/specs/`, `docs/review-cycle-log.md` and the globs in
`.model-floor-allow`) and admits the Daybreak model only on a line that names
Daybreak; its suite runs the check over this repository.

## Workflow lessons

Reusable agent/process lessons live in `docs/review-cycle-log.md`. Use it for
things that should improve future skills, goal prompts, tmux orchestration, or
cross-agent review mechanics across projects. Project-specific execution
lessons belong in that project's own docs, and per-run metrics belong nowhere.

Every entry ends with a `Promotion:` line naming the skill and section that now
carries the rule, or `pending` with what is still missing. Promoting the lesson
is part of closing the cycle, not a later cleanup pass:
`grep '^- Promotion: pending' docs/review-cycle-log.md` is the backlog.

Append the lesson and commit+push it immediately in its own small commit
(fetch/rebase first); never leave the log uncommitted.

Closed history lives in `docs/archive/`. The incident background behind
skill rules lives in `docs/archive/rule-history/<skill>.md`: a skill states
each rule once, plainly, with a one-clause reason, and does not retell the
incident.

## Design decisions

**Per-agent skills, not shared — except shared policy.** The 10-30% that
differs between agents is prompt engineering tuned to each agent's model and
tooling. A shared template system is not worth the complexity. But a skill that
encodes gate policy rather than agent mechanics gets exactly one copy that every
agent symlinks: duplicating `cross-agent-review-cycle` produced a Claude copy
with a hard three-cycle cap and a Codex copy with value-driven stopping, and the
review loop's behavior then depended on which file the session happened to load.

**Not every agent needs every skill.** Skills exist only where they are useful.
No gap-filling for symmetry.

**Chezmoi symlinks over alternatives.** Chosen over `--add-dir` (Claude Code
only), plugins (overkill for personal use), rsync scripts, and git submodules.
One mechanism across all agents.

**`.chezmoiexternal.toml` for bootstrap.** Declarative, handles both initial
clone and periodic updates, and guarantees ordering (repo exists before
symlinks are created).

## When to revisit this structure

- Substantial duplication across agents causes real maintenance pain
- A new coding agent is added and the per-agent pattern does not scale
- Chezmoi symlinks hit reliability issues
- The Agent Skills spec matures enough for a cross-tool shared format
