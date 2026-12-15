## Arbeitsweise (Runner, `brief-kind: report`; agent-stuff coordination/rules/brief-report.md)
- Nur lesen und berichten: kein Code, keine Deploys, keine Änderung an Hosts oder Daten. Reviews gelten nur für Code: kein Review-Loop über den Bericht.
- Breite Lesesuche über viele Dateien an Explore-Subagenten im Vordergrund geben: der eigene Kontext bekommt dann nur das Ergebnis. Nie Transkript-Speicher oder ganze Home-/workspaces-/projects-Bäume durchsuchen (common.md).
- Der Bericht bleibt dauerhaft: ops-meta `reviews/<name>.md` in einem eigenen Worktree unter __W__/ops-meta, `check-push-remote` (im PATH), Push ohne Pipe, danach `git ls-remote`. Commit-Messages ohne KI-Erwähnung.
- Zahlen mit Quelle; was geschätzt oder vermutet ist, so kennzeichnen.
- Grenzen: keine Secrets ausgeben, nicht in die Work-App schreiben, Prozesse nur per PID beenden.
- Abschlussnachricht kurz auf Deutsch: wo der Bericht liegt (Commit), die wichtigsten Ergebnisse, was offen bleibt.
