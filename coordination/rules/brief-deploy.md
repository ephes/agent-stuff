## Deploy (Runner, `brief-kind: deploy`; agent-stuff coordination/rules/brief-deploy.md)
- Ändert sich Laufzeitverhalten auf einem Host, wird deployt: Fix heißt deployen. Nur über ops-control aus einem frischen Checkout auf origin/main (__W__/ops-control): erst `just pyinfra-check` (Dry-Run), dann `just deploy-one <service>`, nur die betroffenen Hosts. Kein Deploy von Hand (ssh, rsync, systemctl, launchctl).
- Die Deploy-Fenster, Controller- und Host-Sperren von ops-control und die Einschränkungen im Brief einhalten. Bei aktiver Sperre oder geschlossenem Fenster den ausstehenden Deploy melden.
- Danach live prüfen und im Bericht sagen, wie. Kein Backup vor dem Deploy.
