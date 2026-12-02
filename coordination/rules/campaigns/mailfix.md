Expires: 2026-12-16 (campaign add-on, source katharina/_mailfix-common.txt; extend or delete by commit)


## Common rules for the mail fixes (2026-12-02)
- Item: `mail-system-review` (work app). `export WORK_AGENT=claude-katharina-worker`; one note on that item when done (plain German, 2-4 lines, with SHAs and what is live).
- Background: a read-only review of the owner's mail system found these issues. Reports (read the parts you need): /Users/jochen/workspaces/ws-work-planning/reviews/mail-review-2026-12-02/mailrev-deploy.md, /Users/jochen/workspaces/ws-work-planning/reviews/mail-review-2026-12-02/mailrev-dns.md, /Users/jochen/workspaces/ws-work-planning/reviews/mail-review-2026-12-02/mailrev-migration.md. The owner plans to move wersdoerfer.de/.com from Google Workspace to the own mail system later; this job only fixes small, clear defects.
- Repos: ops-deploy (public! NO secrets, no private hostnames beyond what is already there) is pinned by ops-control in `requirements-ops-deploy.txt`. ops-library is archived; do not touch it. Read ops-control CLAUDE.md and README for the workflow (`just workspace-create`, gates, pin bump, `just pyinfra-check` before every `just deploy-one`).
- Strictly forbidden in this job: any DNS change (no zone file edit, no bind deploy), any change at Google, Porkbun, Hetzner or the Fritz!Box, logging into or modifying real mailboxes, running any mail migration or migration dry-run (they log into Google), sending mail. Mail services are vital: never remove or disable anything.
- Deploys are class A routine (rollback: revert the commit and redeploy). Before each deploy: `just pyinfra-check <service>` and read its plan; deploy only if the plan shows exactly the intended change. If it shows anything else, stop and report.
- Another worker (mailfix-ops-deploy or mailfix-docs) pushes to ops-control in parallel: fetch and rebase right before each push; on CHANGELOG conflicts keep both entries.
- Review your own code/doc diff with `claude-review-loop` as in _std-1125.txt (same-family, record it). Docs and CHANGELOG in the same change.
