# agent-auth changelog

## Unreleased

- New tool (owner 2026-12-15, long-lived agent tokens): `store` writes a checked
  `claude setup-token` token to `~/.config/claude-main/oauth-token` or
  `~/.config/claude-katharina/oauth-token` (mode 600, atomic); `check` reports the
  host's agent logins (token files with mode, shape and expiry, keychain login
  where there is no token file, Codex's ChatGPT login, noted dates of tokens kept
  elsewhere) with exit 0/1/2; `note` records such dates; `happy-store` puts the
  main token into the user's own Happy Agent daemon. coord-watchdog runs `check`
  every hour on studio and atlas. No command prints or logs a token.
