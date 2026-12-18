# coordination

The rules and brief templates of the agent coordination, versioned. Plan: ops-meta
`reviews/coord-state-work-app-plan-2026-12-02.md` § 3.4. Since the cutover (Phase 3, 2026-12-03)
these files are authoritative: the old live directory was frozen as
`~/workspaces/ws-work-planning/coordination.frozen-2026-12-03` (read only, kept for the rollback
window). Changes go through a commit and a review here, and every run records the commit it used
(`rules_ref`).

The cutover itself (stop the old starters, import, flip the readers, rollback probe, freeze) was
the runbook [`CUTOVER.md`](CUTOVER.md), kept as the record and for the rollback it describes.

| File | Source (frozen live directory) | Used by |
|---|---|---|
| `rules/common.md` | `katharina/_rules-common.txt` | every Claude worker brief |
| `rules/std.md` | `katharina/_std-1125.txt` (wins where it differs from common) | every Claude worker brief |
| `rules/claude-common.md` | `claude-common.md` | campaign workers |
| `rules/codex-common.md` | `codex/COMMON.md` | appended by `agent-run` to every Codex brief (`__W__`, `__L__` filled) |
| `rules/brief-report.md`, `brief-code.md`, `brief-deploy.md` | new (2026-12-15, ops-meta `reviews/session-patterns-20261215.md`) | Claude briefs receive the block for `brief-kind: report`, `code` or `deploy` (code plus deploy); Codex uses `codex-common.md` and adds the shared block for `brief-kind: deploy` |
| `rules/campaigns/*.md` | `katharina/_<campaign>-common.txt` and similar; the header names each source | briefs of that campaign |
| `templates/merge.md`, `round.md`, `scout.md` | `katharina/merge-tpl.md`, `codex/round-tpl.md`, `codex/scout-tpl.md` | the old file-based pipeline (kept for the rollback window) |
| `templates/clerk.md` | new (from `merge.md`) | `agent-run schedule`: clerk runs for stored bundles, including Codex push failure fallback |
| `templates/implement.md` | new (from `round.md`) | `agent-run plan-round`: provider-neutral implementation runs with a provider-specific delivery closing |
| `skip.txt` | the Skip list of `codex/autoround-gen.py` | `agent-run plan-round` |

## Rules for these files

- **Campaign add-ons expire.** The first line of every file in `rules/campaigns/` is
  `Expires: YYYY-MM-DD (...)`. The suite fails once a date has passed (or a header is missing):
  delete the add-on or extend the date in a commit. On 2026-12-10 the add-ons of the finished
  campaigns (coordstate, infra, infra-fix, mailfix, mailrev, ph-r3) were deleted; `pipy-durable`
  (still dispatching) was refreshed from its source and runs until 2027-01-14.
- **No secrets.** `tests/test_coordination.py` runs the secret check (`tools/agent-run`
  `agent_run/secretscan.py`: the review harnesses' value patterns plus age keys, private keys,
  Telegram bot tokens and SOPS ciphertexts) over every file here; `agent-run` refuses to start
  a run while any file here has a finding. Use it as a pre-commit check too:
  `tools/agent-run/bin/agent-run check-secrets coordination` (exit 1 on a finding; prints kind
  and line, never the value).
  The same test scans every tracked file of the repo: a secret-shaped value is allowed only in
  a `tests/` directory (binary files and secret-looking file names included), and a Telegram
  bot token nowhere, not even as a fake fixture: build it at runtime (`"123" + ":" + "AA…"`),
  because GitHub secret scanning alerts on that literal without checking it. Only Telegram is
  enforced so far; other provider-prefixed fixtures (`ghp_`, `AKIA`, `sk-…`) exist in tests and
  have not alerted; `secretscan` reports them all as the generic kind `token`, so do not add
  `token` to `PROVIDER_KINDS`. A new alert on a fake fixture of such a format: give that format
  its own kind in `secretscan`, rewrite all its fixtures to build the value at runtime, add the
  kind to `PROVIDER_KINDS`, and close the alert as "used in tests".
- Not taken over: `.bak*` copies (history, archived to ops-meta in Phase 5), expired campaign
  notes (`PACING-CODEX.md`, `pp-campaign-rules.md`, `r40-common.md`, `vw-common.txt`,
  `_rules-concept.txt`, `_codexq-template.txt`) and all state files.

## Tests

```sh
cd coordination && python3 -m unittest discover -s tests -t .
```
