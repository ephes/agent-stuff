# agent-stuff changelog

Changes to the skills and the coordination rules. Tools and the review
harnesses with their own changelog record their changes there.

## Unreleased

- The test suites run faster and no longer depend on how busy the Mac is; no test was dropped or weakened. Stub
  programs come from `tools/testkit/stubs.py`, because macOS examines every new executable file at its first start.
  README ("CI") says what to watch for in new tests. The runner tests of `claude-review-loop` and
  `pi-review-loop` no longer take a slow start of their fake reviewer for a stall.
- `guard-projects` (still enabled nowhere): the descriptor of `2>/dev/null` or `2>&1` no longer counts as an argument, so
  `cp a ~/projects/x/ 2>/dev/null` is blocked and `git push 2>&1` is not. It also sees `&>`, `>&` and `>|` into
  `~/projects` and commands after a blank line.
- `claude-review-loop`: its Ctrl-C tests also pass when the suite is started with `&`, and leave no process behind.
- Review harnesses (Claude, Codex, Pi): a repair that renames a file shows the old path as gone in the next round's
  delta. A staged rename, which the `agent-run` relay always produces, used to look like an added copy.
- Review harnesses: a change that does not fit into the bundle is refused with that reason and the dropped sections,
  no longer with "no changes to review".
- Review harnesses and the handoff secret check also recognise a quoted secret with special characters, such as a generated
  Django `SECRET_KEY`, and one behind a type annotation (`API_KEY: str = "..."`).
- Workers leave no processes behind: `coordination/rules/common.md` tells them to stop their background processes and
  searches by PID before they finish, not to hold an input open with `tail -f /dev/null |` (155 such orphans on one
  host), and not to search the whole disk.
- Reviews and other model calls (`claude -p`) run without a `heavy-slot` slot: on 2026-12-28 they held 4.3 of the
  Studio's 14.9 slot hours. `heavy-slot` itself waits for idle CPUs instead of a low load average.
- `work-session` and `work-ledger` start a search with `work find`, which looks through everything at once, private
  things included. Valid owner decisions stand first in a subject's summary ("Gilt seit ... Ersetzt ..."), on trial
  with ten subjects (owner 2026-12-28, ops-meta `reviews/second-brain-konzept-20261228.md`).
- Code without credentials moves to `vibe` step by step: `multi-agent-coordination` says what may go there for now
  (public and listed private repositories), what stays with `jochen` and what to do when a run gets stuck.
- Research on the open web runs as `vibe` by default. `multi-agent-coordination` did not name `--run-as vibe` at all, so
  no coordination used it; it now says what goes there, how to create such a run and what stays with `jochen`.
- Implementations and workers run on Claude Opus 5.6 at high effort like clerks and reviews, Codex (GPT-6.3 Astra)
  only stands in when Claude is out (owner 2026-12-28; the work app's default for runs without model and account).
  `multi-agent-coordination` and `cross-agent-review-cycle` name the new default, and when to name the model.
- Coordination rules after the system check of 2026-12-28: a coordination in Happy never waits inside a
  question and reports to no bot, the Stamm restarts a stopped Happy daemon itself, runs are only assigned and
  never started from a loop of a session, every restriction in a brief names its source and every ban its end
  (`multi-agent-coordination`, `coordinator-start`). `coord-check` wakes after 50 instead of 110 minutes and
  names old items and questions once a week. Running coordinations take the new prompts (Stamm v12, topic v7)
  with the next `coordinator-start`.

- Reviews: the first reviewer is Claude Opus 5.6 high through `claude-review-loop`, also for work Claude
  implemented; GPT-6.3 Astra high is the fallback when a second attempt failed too (owner 2026-12-28, to
  spare the OpenAI subscription). A run reviews on its own account, a session outside runs on
  claude-katharina as long as the Lage allows it. When both are unavailable: report, commits stay local.
  The coordination rules and templates, `cross-agent-review-cycle`, `multi-agent-coordination` and the
  handoff skills name this order.

- `claude-review-loop`: the default model is `claude-opus-5-6` (was `claude-opus-5-5`), which reviews at
  `high`.

- `after-reboot` checks the group of the agent account `vibe`: macOS updates put it back into `staff`, and
  agent-run then starts no workers as it. With `AR_AGENT_USER_REPAIR` in the site file it repairs this once per boot
  (never between 01:00 and 06:45), otherwise it names the command for the owner.

- `after-reboot` takes points still open after its 20 minutes up again every 10 minutes: a Mac that
  started without a network, or whose lid was closed, now loads its keys and restarts the ended agent
  runs once it can. It used to give up until the next login. It reports again only when fewer points are open.

- New tool `lage`: every coordination sees weekday, date and time and, per subscription, usage, next reset
  and the owner's approval with full dates, at every check and every owner message (owner 2026-12-27: a
  deadline of Thursday, 20:00, had held back work on Sunday). `coordinator-start` section 5 describes it and
  how an approval is recorded; `multi-agent-coordination` and the prompts (Stamm v11, topic v6) no longer
  name a pool as disabled but point to it. Running coordinations get the Lage at once and the new prompts at
  their next `coordinator-start <topic>`.

- New tool `coord-check`: the periodic check of a coordination runs in Claude Desktop as a background
  command of its session instead of a cron job, because Desktop starts no new sessions out of a session
  with a recurring job (owner 2026-12-27). `coordinator-start` section 8, `journal` section 6 and
  `multi-agent-coordination` describe it. Happy keeps its chain of scheduled messages. The prompts and
  their versions stay the same; running coordinations change over at their next start.

- The ops-deploy pin in ops-control is moved only with `just pin-ops-deploy`, which tests the pair and
  pushes after a passed check. `rules/common.md`, `rules/codex-common.md` and the `workspace-wrap-up`
  skill describe it instead of the manual steps.

- The review path no longer depends on the brief: a Claude run starts `codex-review-loop` itself, a Codex
  run uses `agent-run review`. `rules/common.md`, `claude-common.md`, `brief-code.md` and
  `codex-common.md` say so, and `multi-agent-coordination` tells coordinators to leave the command out.

- iOS and Swift builds go to Claude runs. `multi-agent-coordination` marks them with
  `brief-needs: xcode`; `rules/codex-common.md` tells Codex workers to report such a build as an open
  check. Codex workers also leave `workspace-gc remove` to the daily run.

- `claude-review-loop`: a round is no longer `INVALID` because the reviewer changed into a subdirectory
  and used a relative path that stayed inside its copy. Bash now returns to the copy's root after every
  command. Calls that leave the copy are still denied by Claude and checked as before.

- `coordinator-start`: Happy can list and cancel scheduled messages (checked in Happy 2026.12.5). The
  recurring check uses that list to find its pending link and to remove doubled ones. The prompts and
  their versions stay the same, so running checks go on.

- `rules/common.md`: probes on real servers send the owner no error reports. Deliberate errors are
  reproduced only locally or on staging, and one-off commands such as `manage.py shell` run there
  and on production with an empty Sentry DSN and without admin mail. The rule names the way that
  works for Django sites. `rules/codex-common.md` points Codex workers to it.

- `codex-quota-guard` no longer says OK when it does not know. When the live reading fails, a local
  reading older than 30 minutes blocks (`Codex limits unknown: ...`, exit 3) instead of deciding;
  a fresh one still lets reviews through. A window above 100 % used to be dropped and now blocks.

- The review harnesses clear a slot directory without readable metadata when nobody holds its guard.
  A harness that died between creating the directory and writing `meta.json` used to leave a slot
  that refused every later review (exit `3`) until someone deleted it.

- `after-reboot` also checks for ended runs after a login in the same boot (after a logout): network,
  ssh keys and `agent-run after-boot`. The checklist starts with "Nach Abmeldung"; when no run was
  affected and nothing is open, the boot's checklist stays and no note is sent. Runs restarted in an
  earlier pass stay in the checklist. `agent-run` now restarts runs an orderly shutdown ended.

- `work-session` says that the claim changes `updated_at`, so the value for
  `--expect-updated-at` is read only after it.

- `load-recorder` writes a process snapshot when the 1-minute load of a Mac is above 64,
  at most one in 10 minutes, and keeps the 50 newest. A LaunchAgent in the dotfiles runs it on atlas.

- Journal v6 reviews a Berlin day across the Work App and both Git hosts
  with `day_review.py --date YYYY-MM-DD`. The note helper supports positioned
  additions and exact single-bullet corrections with the existing sync checks.
  Reload Journal so pending edits retry the original command.

- Use GPT-6.3 Astra on the OpenAI subscription for implementations and independent reviews.
  The owner authorized same-family reviews on 2026-12-20. Quota exhaustion blocks the gate.
  Implementation, review and goal handoffs use the same reviewer by default.

- Coordination inboxes in Stamm v10, topic v5 and Journal v5. Reload all three
  after the work app and CLI update. Each lead checks marked notes and confirms
  results. The Stamm follows up on entries older than one hour.

- Coordination documents `account_override` for new worker, scout, implement and clerk attempts.
  Work App admission uses the target pool while keeping reviews tied to the work's origin family.

- Codex code workers review through the runner relay and deliver directly to
  the integration branch. Deploy briefs share the ops-control dry-run, deploy
  and lock rules. Coordinator skills and templates reserve a Codex clerk for
  a failed push fallback. The prior local-only rules are in rule history.

- Journal v4 reads the morning bundle, Journal to-dos and the prior day's
  obs-triage findings. It puts hints before reading picks, gives unclear
  intake to-dos a routing question and records the morning once in the
  Work App. Resume the registered Journal session with `coordinator-start
  journal` to replace the v3 recurring job. New unclear session to-dos
  are created at Journal.

- `after-reboot` adds the Work App's coordination register to the post-login checklist and
  `reboot-resilience` note. It queues `coordinator-start <topic>` in eligible existing local Happy
  sessions (idle, no open question or scheduled wait, empty composer; one send per boot, also
  across `--force`) and shows the remaining steps for Claude Desktop and Happy sessions that need
  attention. The coordination step runs after the agent-run restart and never stops the other checks.

- Subjects (Themen) in the work app: `work-ledger` documents `work subject list|show|add|set|link|unlink`
  (kind, parent, leading coordination, short state with sources, next step, last check, assigned items),
  how a coordination lists the subjects it leads (`work subject list --lead <topic>`), and that the agents'
  filters, running by stage and open mail to-dos moved to the app's agents view (`/agents/`). The item
  API is unchanged.

- Mail to-dos, slice 4 of the plan `mail-eingang-modell` (ops-meta `reviews/mail-eingang-plan-20261217.md`,
  3.4 and 3.6): `work-session` section 1 states the thread key exactly (first `Message-ID` from
  `References`, else the `In-Reply-To` chain, else the mail's own, with its angle brackets) and makes
  mail items like daybook's mail check will: `--campaign mail`, a first note `Mail-Thread sha256:<64 hex>`,
  12 digits when an existing item's hash note names another hash, an older item without hash note
  adopted (only `campaign=mail` set, guarded, plus the hash note), a `done` one back to `open` on a new
  request, `<key>-2` after a dropped one, and `journal` instead of `inbox` when the topic is unclear or its
  coordination has no registered lead (mail goes only to coordinations with a lead). `coordinator-start` section 7 gains **Mail
  to-dos** and topic prompt v4 handles them in step 2: look, nominate only where the owner must answer or
  decide, no draft or mail text unasked, close one the mail check reports „laut Mail-Prüfung erledigt“
  when nothing else is open, move one of another topic, act on the owner's routing answer note whatever
  its age. The `journal` skill gains **Mail unklar**
  (section 3) and prompt journal v3 a step for it: show each unclear mail to-do once as „Mail unklar:
  wohin?“ and record it (`work daily record`, note „Mail unklar“; deduplicated on that question only), move it on the owner's answer with the
  usual answer note. The draft rule stays in `work-session` section 0 (referenced, not repeated);
  `work-ledger` names the `mail` campaign. Running topic and [Journal] coordinations must recreate their
  check job (topic v3 and journal v2 jobs are stale).

- Mails an agent wrote (owner 2026-12-17): until a mail went out with a text the owner wrote or
  approved, a text or draft an agent wrote for it counts neither as done nor as "Entwurf liegt" (also
  one the owner asked for); the mail stays "unbeantwortet, mit Jochen von vorn durchgehen" (item `open`,
  owner `jochen`, that next action), and agents write a draft only when the owner explicitly asks and
  never send. The rule is in `work-session` section 0 (with the closeout line in section 4: done once
  sent with the owner's text or once the owner decided no mail is needed);
  `work-ledger` (Rules) keeps such items off `done` and "waiting to be sent", `journal` shows them as
  open in the daily selection and reopens an item closed on an agent's text alone, `multi-agent-coordination` keeps "Text fertig, du sendest" and
  "Entwurf liegt" out of states, `Für Jochen:` lines, reports and briefs.

- Coordinations in Happy (owner 2026-12-17, after [Auto] moved to Happy): `coordinator-start` says a
  Happy coordination runs as a task (or bot), never as a thread, since `create_subtask` works only from
  tasks, bots and subtasks; one started in a thread tells the owner at once and proposes the move (the
  owner creates it with „neuer Task“ and names it then). In Happy the session id is the agent id from
  `agent_me` (`$CLAUDE_CODE_SESSION_ID` is empty there), no tool renames a session, and the recurring
  check is a chain of `schedule_message` to itself, each check planning the next on the same schedule;
  the `coord-<topic>` heartbeat note carries the pending link (`next <slot> by <agent id>`), written by
  the fenced heartbeat before the next message is planned, so a restart or a second chain plans nothing
  while one is pending (a chain the owner cancels ends
  silently and shows as `coord-stale`). A session started in a thread registers nothing and waits for
  the task. Stamm prompt v9 and topic prompt v3: before
  every ack the run's item goes to the checked stage, commit and next action; every check runs `work
  items --runs-ended`, which must stay empty for the coordination's items (each row checked, stage set,
  note „Abgleich“, owner checks bundled into one acceptance request); pool `claude-katharina` is disabled
  by the owner (work app, since 2026-12-17), so its pacing lines are ignored; journal prompt v2 (`journal`
  skill) carries the same Happy line. `work-session` and
  `multi-agent-coordination` gain the rule that an agent whose requested way fails says at once that it
  switches to another, never silently; `work-session` takes the Happy session id and naming as well.

- Review workflow: all three reviewer prompts reserve Critical and Warning for
  problems with a concrete trigger in intended use. Workers record a one-line
  reason for declining edge cases and run affected checks before round 1. Codex
  and Pi now require a reason and a recorded acceptance for a finding-driven
  third round. A substantial new repair can also qualify.
  The Claude review skill now tells Claude Code callers to use background Bash
  with a completion notification to avoid the ten-minute foreground limit.

- [Journal], the owner's fixed daily session (owner 2026-12-17): new Claude skill `journal`, started with
  `coordinator-start journal` in Claude Desktop (Happy as the fallback) in the private repo `ephes/journal`.
  It writes the Obsidian daily note together with the owner through `journal_note.py` (adds above the
  template's `## Todo` block or at the end, never overwrites, refuses while the note changed within two
  minutes unless the change was its own; a new note is created from the vault template, or not at all
  without it, and linked into place without replacing one that appeared meanwhile; an existing note is
  replaced by an atomic rename after checking it is unchanged, with a retry otherwise; no tasks in the
  note), turns tasks from the
  conversation into life items of the responsible topic (create or get; deadlines only as proposals
  marked „Vorschlag [Journal]“) and shows the owner the daily 0-5 points, recorded with `work daily
  record`. The daily selection moves from the Stamm to [Journal]: `coordinator-start` Stamm prompt v8
  (no daily selection; reads the owner's answers noted by [Journal] and marks them handled; sorts `inbox`
  to-dos to their topics), topic prompt v2, journal prompt v1
  (`27,57 * * * *`); `work-ledger`, `work-session` and `multi-agent-coordination` say so. Telegram for
  urgent points is still not built.

- Session names (owner 2026-12-17): `coordinator-start` names a coordination after its topic in
  square brackets, short and without "Koordination" (`[Stamm]`, `[Büro-Haushalt]`, `[Auto]`,
  `[Podcast]`), `work-session` names a work session after its item key
  (`buchhaltung-steuer-2026-11`). Claude Desktop with `mcp__ccd_session_mgmt__set_session_title`
  (ToolSearch), Happy, Codex and Pi with a title tool where the client has one (Pi `--name`),
  otherwise the first status message starts with the name.
- Work-app boundary aligned with the owner's decision of 2026-12-16 („Alles darf in die Work-App.
  Ausnahmen nur nach Rückfrage.", ops-meta `reviews/system-szenarien-20261216.md`): `work-session`,
  `work-ledger` and `multi-agent-coordination` no longer keep amounts, account data, health
  details, private counterparties or client content out of the work app, and no client gets an
  exception (owner 2026-12-17). Unchanged: nothing private in ops-meta or other repositories,
  never a secret or token anywhere.
- No client names in this public repository (owner 2026-12-17): the topic table of
  `coordinator-start` moved into the private, chezmoi-managed `~/.config/agent-stuff/topics.md`
  (the skills read it and `work coord list`); after-reboot, obs-triage `launchd-check` and the
  agent-run planner read their site labels, prefixes and repos from the private
  `~/.config/agent-stuff/site.env`; the client-only nightly pipeline watcher moved into the
  private dotfiles with its LaunchAgent; the agent-run planner skips the private client repositories
  of `AGENT_RUN_SKIP_REPOS` (site file), which the worker rules and the scout template now name
  instead; logs, examples and tests use neutral
  names. Older commits keep the old wording (no history rewrite).

- The Stamm has no subject topic (owner 2026-12-17): `coordinator-start` without a topic registers
  it under its own key `stamm` (`coord-stamm`, no projects; Stamm prompt v7), no longer as `agenten`;
  `agenten` becomes a topic coordination of its own once enough work piles up and is covered by the
  Stamm until then. `multi-agent-coordination` and `work-ledger` say so; coord-watchdog's
  `STAMM_TOPIC` defaults to `stamm`.

- Items and coordinations for every session (ops-meta `reviews/koordinationen-vorschlag-20261216.md`,
  sections 3-8, 10, 11; work-ledger `98a18ca`): new shared skill `work-session` (when an item exists,
  search, fixed key, create or return, executing session with the owner's choice "dort weiter / hier
  übernehmen / getrennt", handover note, close with result and evidence, "done myself" with the real
  date), installed for Claude (also Happy), Codex and Pi; `coordinator-start <topic>` for every topic
  in Claude Desktop and Happy (register, version fence, `coord-<topic>` heartbeat with place, handover
  only with the owner's confirmation, targeted transcript reading, the Stamm's daily 0-5 points);
  `multi-agent-coordination` gains *Coordinations by topic*, `work-ledger` the new commands and life
  stages; coord-watchdog reports `coord-stale` for every topic coordination without a fresh sign of
  life.

- After a reboot everything comes back by itself (ops-meta `reviews/reboot-resilienz-20261216.md`,
  owner 2026-12-16: no manual `after-reboot` command): new `tools/after-reboot` (chezmoi
  LaunchAgent at the login: checks and repairs ssh-agent keys, tunnel, relay sync, PAC
  server, and restarts the agent-run runs the reboot killed), `agent-run after-boot`, and the
  coord-watchdog finding `host-rebooted` that asks for `coordinator-start`. `work-ledger` and
  `coordinator-start` mention the one automatic restart. Details in the tools' changelogs.
  after-reboot judges the ssh-agent by the learned key count, not by ssh-add-keychain's exit code
  (it also exits 1 silently with every key loaded).

- Quota pacing (owner 2026-12-15: end each Claude window near 99 %, never above 100 %): the work app's reserve
  is 1 point plus a measured unreserved-usage band (work-ledger `docs/quota-aware-dispatch.md`);
  `multi-agent-coordination` rule 3 says so, and the `coordinator-start` work-app prompt (v5) acts on the
  `pool behind, N slots free` lines that `work heartbeat coordinator` now prints.
- `codex-review-loop` records the reviewed checkout in the Codex session transcript
  (`--source-path`, default: the worktree root of `--repo`; agent-run's review relay passes the worker's clone), so
  daybook keeps reviews of excluded project folders out of the session store (ops-meta
  `reviews/tagesreview-20261215.md`, Offen 2). Details in the harness and agent-run changelogs.
- Review rounds (`coordination/rules/common.md`, `cross-agent-review-cycle`): the round gate of
  `codex-review-loop` and `pi-review-loop` now checks a `--continue-after` reason against the
  slice's ledger (it names the previous round's Critical, or a Warning that survived a repair, as
  `#N`); `session-metrics` reports review rounds per slice before and after the gate.
- Findings of ops-meta `reviews/session-patterns-20261215.md` (owner 2026-12-15: implement all
  proposals):
  - Working rules by brief kind: `coordination/rules/brief-report.md`, `brief-code.md` and
    `brief-deploy.md`, appended by agent-run for `brief-kind: report|code|deploy`;
    `multi-agent-coordination` tells coordinators to use the header instead of a hand-copied
    block and to cut research and plan briefs small.
  - Rules: forms the auto mode does not refuse (fresh worktree instead of `reset --hard`,
    `git restore`, deploys only through `just deploy-one`, `Monitor` instead of a foreground
    `sleep`), refused steps go to the report; `claude-common.md` and `codex-common.md` point to
    the one "Review rounds" rule in `common.md`; Codex: runner-set tool directories, `ps`/`nice`
    stay blocked, a refused Bash call inside a relay round is no harness problem.
  - Shared reviewer guidance (claude-review-loop `REVIEWER_GUIDANCE`, used by all three
    harnesses): read instead of running tests, a stdlib-only reproduction at most, relative paths
    inside the copy. Review skills: start the harness with `run_in_background` and a timeout of at
    least an hour (the Bash tool's foreground limit is 10 minutes); `cross-agent-review-cycle` no
    longer reads as an instruction to park.
  - Skills not archived: the never-loaded ones are situational or owner-invoked (handoffs,
    client access, pipy parity), the uninstalled `opus-review-loop` shim costs no context.
- Review round gate: `codex-review-loop` and `pi-review-loop` refuse a fourth or later round of a
  `--slice-id` with exit `5` (nothing runs) unless `--continue-after "<finding id or reason>"`
  names the accepted Critical or the behaviour finding that survived a repair, as the "Review
  rounds" rule requires; the refusal tells the worker to end the loop and merge. Workers record
  accepted/rejected per finding in the shared review ledger (`--verdicts`, `verdict` subcommand).
  `agent-run review --continue-after` carries the reason through the Codex review relay.
  Docs in both harness skills, `claude-review-loop/reference.md` (ledger format) and
  `cross-agent-review-cycle`; details in the codex-review-loop changelog.
- Coordination rules, agent user `vibe`: Jochen's Happy Agent daemon stays permanently (owner
  2026-12-15); Happy Desktop connects to it and to `vibe@studio`, and sessions as `jochen` remain
  for work that needs his access. Only the legacy `happy` CLI daemon is retired, through chezmoi.
- Cleanup rule (`coordination/rules/common.md`): a class B checkout that is to go is removed with
  `workspace-gc remove --apply --bundle` (local bundle in `~/workspaces-archive`), never by pushing
  its commits to GitHub as archive branches (owner 2026-12-15, after 592 `wsarchive/` branches set
  off failing CI); loose files directly in `~/workspaces` stay. Details in the workspace-gc changelog.
- Daybreak reviews survive the end of the Daybreak model aliases (OpenAI, 2026-12-18):
  `codex-review-loop --cyber-access-program daybreak_blue` now runs `gpt-6-sol` with
  `-c daybreak=true`, the newest Daybreak-capable model on the owner's account (`gpt-6.2-sol` has
  no Daybreak). It is the only exception to the GPT-6.2 floor, valid only under a Daybreak program;
  `model-floor-check` accepts that id only on a line naming Daybreak. Docs in `claude/README.md`
  and `cross-agent-review-cycle`; details in the harness and model-floor changelogs.
- Coordination rules: the agent user `vibe` on studio (Happy pilot, 2026-12-15). Sessions from the
  `vibe@studio` connection run without access to the owner's secrets; workers never copy the
  owner's tokens or logins to `vibe`, change it only through ops-control, and keep deploys,
  customer work and the trust-anchor repos with `jochen`.
- `gpt-6.3-astra` at high is the preferred per-run opt-in for hard Codex implementation work
  (owner 2026-12-14). The coordination skills and launcher docs show how to select it in a
  work-app run or with brief headers. Regression tests cover worker selection and rejection of
  both Astra versions by the Codex, Pi and tmux review paths.
- Decisions carry a brief (owner 2026-12-11: "was sind C, D, E und F?"): an item can have up to five
  decisions, each with context, options with explanation, pros and cons, a recommendation and links,
  answered one by one on its own decision page in the work app. `work-ledger` (**Items**) says how to
  write a good brief and how to send it (`work upsert --decisions-file`, or `--decision-context`,
  `--decision-recommendation`, `--decision-link` for one question), and that answers arrive as
  `decision [key]:`; `multi-agent-coordination` asks for a brief on new items and for one question per
  decision. Needs the work-ledger change deployed (`work_app`) and its CLI checkout.
- An item's `--decision` is answerable in the work app (owner 2026-12-11): the app opens a question
  for it, the owner answers by clicking the "Zu entscheiden" field, and the answer arrives in
  `work responses` marked `decision:`. `work-ledger` (**Items**) now says to add one-click answers with
  `--decision-option`, not to `work ask` the same question again, and to consume the answer and then
  clear or replace the decision; `multi-agent-coordination` points coordinators there. Needs the
  work-ledger change deployed (`work_app`) and its CLI checkout.
- `codex-review-loop` works with Codex 0.176.0 again (atlas, 2026-12-11: every reviewer command
  was rejected with "approval request failed"). The approval policy `never` is passed inside
  `exec`, and a session that ran under another policy is a failed review (`failure_kind`
  `approval_policy`), never a verdict. The manual tmux fallback in `cross-agent-review-cycle`
  passes the policy the same way. Details in the harness changelog.
- Side sessions of the Claude app (owner 2026-12-10): a side session is finished only when its
  results (reports, decisions, plans) are committed and pushed to ops-meta `reviews/`. The app's notes folder `~/Library/Application Support/Claude/side-session-notes/`
  is a pass-through that workspace-gc now empties of files older than 14 days (its changelog).
  `coordination/rules/common.md` ("Durable reports") and the brief checklist of
  `multi-agent-coordination` say so.
- Review only until returns diminish (owner 2026-12-10: "review bis sauber dauert zu lange.. nur
  bis diminishing returns.."). A review loop no longer runs until its last round is clean.
  Another round follows only after a behaviour finding: one the worker accepts as real that says
  the change does something wrong where it is used (a wrong result, lost or corrupted data, a
  security hole, a crash or hang, a broken interface or operator workflow). Wording, missing
  tests, style and cases the intended use does not produce are minor: the cheap ones are fixed,
  the rest declined or noted in a line, and the slice merges without another round. A round 4 or
  later needs an accepted Critical or a behaviour finding that survived a repair, and starts with
  raised effort and a simpler design. A repair no round verified gets a regression test and is
  named in the report. Never park and never ask the owner (2026-12-09) stay.
  `cross-agent-review-cycle` is the source (section "Review Until Diminishing Returns", renamed
  from "Review Until Clean"; commit gate, effort and hard-case triggers, exit `4`, B-class check);
  `coordination/rules` (`common.md`, `claude-common.md`, `codex-common.md`, `std.md`), the clerk,
  merge and implement templates, the three review harness skills with the ledger's advice, the
  handoff skills, `multi-agent-coordination`, `coordinator-start`, `work-ledger` and the READMEs
  follow. A B-class pre-action check keeps one difference: every Critical or Warning about the
  live step or its recovery path gets the changed plan checked again, in every round. Not changed:
  the campaign add-on `pipy-durable`, a copy of the pipy coordination's own rule block, which
  still says until `CLEAN` with a round-5 limit.
- New `tools/guard-ssh-sudo`: a Claude Code `PreToolUse` hook that refuses a command holding
  `sudo` and an `ssh` login not shown to be root (details in its changelog). Agents had kept running
  `ssh macmini 'sudo ...'`, which logs in as jochen there; each failed sudo mailed the owner a
  warning (39 such commands in the transcripts of 2026-11-15 to 2026-12-10, mails from
  2026-11-12 on). The rule itself (SSH as root only) stays in `coordination/rules`; the hook
  enforces its sudo part: a non-root login in a command without sudo stays allowed.
- Campaign add-ons before their 2026-12-16 expiry (scout N 1210, bundle 1): the add-ons of the
  finished campaigns (coordstate, infra, infra-fix, mailfix, mailrev, ph-r3; no active run cites
  them) are deleted; `pipy-durable`, still dispatching, takes over the two rules its source gained
  (no reviewer switch on a policy refusal, the round-5 limit) and expires on 2027-01-14.
  `coordination/README.md`, the root README and `CUTOVER.md` now say the cutover happened
  (2026-12-03); `CUTOVER.md` row 0.9 notes that `claude-katharina` is a pool again since
  2026-12-09 (work-ledger `11dd1be`).
- `work-ledger` skill: `work items --search` before creating an item, `--idempotency-key` for
  `note`/`ask`, `work events --after`, `work hosts` and the run page `/runs/<name>/`.
- Skill inventory: the README lists `parity-improve`, `pipy-parity-loop`, `workspace-wrap-up`,
  `opus-review-loop` and both `tmux-transient-ui-verify` copies (and `coordinator-start` in the
  tree), and the new `.github/scripts/check_skill_inventory.py` (run before every push, with
  tests in `.github/scripts/tests`) fails when a skill directory is missing from the inventory
  table or the repo structure tree.

- `tools/lock-audit` reads `go.mod` (scout L 1210, bundle 10), and coord-watchdog's daily audit
  covers `~/projects/podcast`; details in the tools' changelogs.
- `tools/codex-quota-guard` reads the Codex limit live (scout L 1210, bundle 1): it asks the
  logged-in Codex CLI (`codex app-server`, `account/rateLimits/read`; no model call, no credits)
  in its own process group, killed after the reply or after 10 s, and falls back to the session
  records with the reason in its message. Before, it read only this host's session records, so a
  limit used up through Pi or on another host went unseen and a start spent paid credits. `--json`
  has `source` and `live_error`; `CODEX_QUOTA_LIVE=0` skips the live reading,
  `CODEX_QUOTA_CODEX_BIN` names the binary. The block line keeps the shape agent-run passes on
  (agent-run test against the real guard). The review-loop test packages set `CODEX_QUOTA_LIVE=0`,
  so no test reaches a real `codex`. `coordinator-start/file-flow.md` no longer says a Codex
  reading is only as new as the last Codex session.
- Codex rules (`coordination/rules/codex-common.md`) are one current version again (scout G 1209,
  bundle 8): the seven dated addenda, several of which overrode older ones, are merged into
  sections (Setup, Load and tests, Each slice, Limits, Review gate, Handoff and closeout, Final
  message). No rule was dropped; the old text and where each rule went:
  `docs/archive/rule-history/codex-common.md`. The stale path of the runner's transcript (the file
  flow before the cutover) is gone.
- Review skills: a review that fails because of the provider or a stall is retried after 5, 15 and
  45 minutes while the clock allows, then the documented fallback applies
  (`cross-agent-review-cycle`, "Provider and stall failures"; codex-review-loop and pi-review-loop
  point there, the pipy-durable campaign add-on follows it). Before, it was retried once at once.
- New `tools/lock-audit` (scout G 1209, bundle 5): lockfiles against OSV, run daily by
  coord-watchdog (its changelog), which now also sums up the harness problems of each day.

- Codex rules (`coordination/rules/codex-common.md`): a worker records harness problems with
  `agent-run problem "<one line>"`; the runner adds them to its report under
  `## Runner: harness problems` (agent-run changelog).

- Skill diet (ops-meta `reviews/harness-unhobbling-20261209.md`, findings 13
  and 20): every rule is stated once, in the skill that owns it, plainly and
  with a one-clause reason; other skills point there. Incident background
  moved to `docs/archive/rule-history/<skill>.md`, rarely used mechanics to
  supporting files next to the skill. No rule was dropped.
  - `cross-agent-review-cycle` (894 → 506 lines) owns the loop policy: one
    definition of a clean round, exit codes once, re-review scope once, a new
    "Tests" section with the test budget and the reviewer test limits. The
    Codex tmux branch is now `codex-tmux-branch.md`. The Fable escalation
    still runs on the second Claude account, now through the real `claude`
    binary with that account's token: inside an agent-run worker the runner's
    token shim had put the call on the worker's own account
    (`ESCALATION_CONFIG_DIR`, `ESCALATION_TOKEN_FILE` override it).
  - The review-loop skills (codex-review-loop 561 → 236, claude-review-loop
    550 → 221, pi-review-loop 325 → 171) only point to the loop policy; the
    mechanics all three harnesses share are described once in
    claude-review-loop, sandbox, audit and lifecycle detail in `reference.md`.
    The Pi gate blocked by the quota guard follows the documented fallback
    instead of "stop and report".
  - `multi-agent-coordination` (711 → 478) and `coordinator-start`
    (264 → 147): the work-app flow is the main text; the pre-cutover file flow
    is in `file-flow.md` of each skill and applies only after a rollback
    (window until about 2026-12-17). The coordinator's test rules are in the
    brief checklist: suites named only where wanted, about once per repo and
    day; browser, simulator and database suites not to Codex workers; a lane
    for long non-test runs; `heavy-slot --stats`. Periodic check prompt v4.
  - Handoff, commit, wrap-up and work-ledger skills (2853 → 1970 lines): each
    handoff states the review-until-clean contract once and carries the test
    budget into generated prompts; `commit-workflow` (Codex, Pi) and
    `commit-ready` (Pi) run static checks and the affected tests instead of
    the repo's full check chain (open item of ops-meta
    `reviews/heavy-tests-20261209.md`); review handoffs give reviewers the
    bounded test rule; workspace-wrap-up drops ops-library (archived
    2026-11-17) and deploys without owner approval after the dry run.
  - Accounts: manual Claude usage reports run from the coordinator's own
    session, one call per account with its own pool and the main reading with
    `CLAUDE_CONFIG_DIR` unset (file-flow prompt v1.1, work-app prompt v4); a
    regular Claude review switches accounts only from a session without
    agent-run's token shim (inside a worker it runs on the worker's account).
  - Outdated rules removed: leftover park and round-cap wording,
    owner approval for routine deploys, the "until the cutover" file flow as
    main text.
- Coordination rules: booster capitals (NEVER, Do NOT, IMPORTANT, OWNER RULE)
  in `rules/common.md`, `rules/codex-common.md` and `templates/merge.md` are
  normal case with their reason kept; the merge template allows subagents the
  clerk waits for, like `templates/clerk.md` (finding 20).
