# pi-review-loop: why some rules exist

Moved out of the skill on 2026-12-09 (skill diet); the rules themselves stay in
`claude/skills/pi-review-loop/SKILL.md`.

- **Pinned `PI_CODING_AGENT_DIR`, stripped `CODEX_HOME`.** A value exported by
  an unrelated workspace blocked the gate before any reviewer started: once by
  loading a different account so the approved model was never listed, once by
  crashing on a foreign `auth.json` schema.
- **Trust-boundary constant.** The bundle heading and the instruction naming it
  are one change: a heading Pi is never told about establishes nothing, and a
  rule naming a heading the bundle never writes is unenforceable. Both are
  built from one constant and the suite asserts the instruction against it.
