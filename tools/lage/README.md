# lage

Puts date, weekday and time and the state of each subscription in front of every coordination
(`coordinator-start`), without the coordination doing anything. Python 3 stdlib only (3.9+).

On Sunday, 27.12.2026, a coordination held work back because "das Fenster um 20 Uhr abgelaufen" was: the
deadline had been Thursday, 24.12., and had travelled on without its date. Instructions alone did not prevent
it, so the present state is delivered by the clients themselves.

```text
Lage: heute ist So 27.12.2026, 19:00 MEZ.
- claude-katharina (Pool claude-katharina): 1 % der Woche verbraucht (gemessen vor 5 min); nächstes Wochen-Reset Do 31.12.2026, 20:00 MEZ.
  Freigabe allgemein: ABGELAUFEN, gilt nicht mehr: alle Arbeiten (von Mi 23.12.2026, 09:00 MEZ bis Do 24.12.2026, 20:00 MEZ) [Jochen, 23.12.2026: …]
```

## How it arrives

| Client | At every owner message | At every check |
|---|---|---|
| Claude Desktop | `lage hook`, a `UserPromptSubmit` hook in `~/.claude/settings.json`; it prints only in a session that the register names as lead on this host | `coord-check` prints it first |
| Happy | `AGENTS.md` in the coordination's task folder; Happy hands a changed one to the model with the next message (checked with Happy 2026.12.5, own harness) | the same: the check is a scheduled message |

`lage refresh` runs every 5 minutes (LaunchAgent `de.wersdoerfer.lage`, chezmoi; studio, where all coordinations
run). It reads `work usage show`, `work flag list` and `work coord list` into `~/.local/state/lage/lage.json`
and writes the `AGENTS.md` files. The hook only reads that file, so it costs no network; its date and time are the
moment of the message. In Happy the time is at most 5 minutes old.

- A part of the work app that cannot be read keeps its last state; older than 20 minutes it is said (`ACHTUNG`).
- A reading older than an hour is `VERALTET`; one from before the last reset counts as no reading.
- `AGENTS.md` files that do not carry the tool's first line are never touched. The file goes when the
  coordination is led elsewhere.
- The hook never blocks a message. Without a readable cache it prints the date and that nothing is known.

## Approvals

What the owner allows on a subscription is a flag `approval.<pool>[.<subject>]` in the work app with start and
end (`work flag set`, work-ledger `docs/runs-api.md`, Flags; how and when: `coordinator-start` section 5, *Lage*).
Shown as `ERLAUBT`, `GESPERRT`, `GILT NOCH NICHT`, `ABGELAUFEN` (for 14 days) or `UNBEKANNT`.

## Commands

```sh
lage show       # the text from the cache; exit 1 without one
lage refresh    # read and write now, e.g. right after recording an approval; exit 1 when a part failed
```

`LAGE_STATE` names another state directory. Log: `~/Library/Logs/lage.log`.

## Tests

`python3 -m unittest discover -s tests -t .`; no work app, no Happy.
