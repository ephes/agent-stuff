Expires: 2026-12-16 (campaign add-on, source katharina/_infra-common.txt; extend or delete by commit)

## Common frame (infra-analyse, 2026-12-02)
Ledger item: `infra-analyse` (coordinator: claude-infra-analyse). Owner question (02.12.): Is the architecture of his whole self-hosted infrastructure okay? What could be merged/consolidated? Would layers make sense? Strengths, weaknesses? Then: what could be improved.

You are ONE of four parallel read-only analysts. Your part is named below. The coordinator merges the four reports into one analysis for the owner.

Rules:
- READ-ONLY. No changes anywhere: no commits, no deploys, no ledger stage changes, no host changes. SSH as root to the owner's hosts is allowed for read-only commands only (e.g. `ssh root@macmini.tailde2ec.ts.net ...`; host names/addresses come from ~/projects/ops-control/inventories). Root shells may be fish: wrap commands in `bash -c '...'`. Use short, bounded commands (no `find /`, no `du` over big trees, no journal dumps; `systemctl list-units`, `docker ps`, `df -h`, `ss -ltn`, `crontab -l`, `systemctl list-timers` are fine).
- `_rules-common.txt` and `_std-1125.txt` next to this brief are binding where they apply (never print secrets: do not cat SOPS files, .env files, tokens; never pkill; ~/projects is read-only; no recursive grep over ~/workspaces, ~/projects or $HOME as a whole; grep inside single repos is fine).
- Excluded projects (do not analyse, do not mention beyond "exists"): openDAW, opsgate, matters, konektom, cast-studio, beadsflow, llm-node-bare, llm-benchpacks. Mail system and podcast hosting have their own sessions: cover them only as entries in the inventory, no deep analysis.
- Context you should know: Ansible was removed on 2026-11-16 (ops-library archived on GitHub 2026-11-17); deploys now run via pyinfra in ops-control with ops-deploy pinned. Prior inventory: ~/workspaces/ws-work-planning/reviews/pyinfra-inventory-after-ansible-20261117.md. ops-control/docs has ~200 runbooks; ops-control/ARCHITECTURE.md and README.md are the starting point. Verify claims of docs against the live hosts where cheap; docs may be stale.
- Time box: about 2-3 hours. Prefer breadth plus a few well-checked facts over depth in one corner.
- Do NOT write to the ledger. `export WORK_AGENT=claude-katharina-worker` only if you read from it (`work show`, `work list`).

Output: write your report to `~/workspaces/ws-work-planning/reviews/infra-analyse-2026-12-02/<part>.md` (part name below), in German, plain language, max ~250 lines:
1. Bestand (tables are fine): what exists, where, how deployed/run.
2. Befunde: strengths, weaknesses, duplications, consolidation candidates, single points of failure, maintenance load, costs where visible. Each finding with evidence (file:line, command + short result) and a confidence (sicher / wahrscheinlich / Vermutung).
3. Vorschläge: up to 5, each with Aufwand (S/M/L), Nutzen, Risiko, and Decision class (A = do it, B = independent check first, C = owner decides).
4. Kleine eindeutige Fixes: a separate list of small, clearly safe fixes (stale doc, dead config, broken check) with exact location, which the coordinator may later dispatch. Do not do them.
Your final message: 5-10 lines summary plus the report path.
