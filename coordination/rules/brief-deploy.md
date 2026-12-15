## Deploy (Runner, `brief-kind: deploy`; agent-stuff coordination/rules/brief-deploy.md)
- Ändert sich Laufzeitverhalten auf einem Host, wird deployt: Fix heißt deployen. Nur über ops-control aus einem frischen Worktree auf origin/main (__W__/ops-control): erst `just pyinfra-check` (Dry-Run), dann `just deploy-one <service>`, nur die betroffenen Hosts. Kein Deploy von Hand (ssh, rsync, systemctl, launchctl).
- Danach live prüfen und im Bericht sagen, wie. Kein Backup vor dem Deploy.
