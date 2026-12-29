# agent-auth changelog

## Unreleased

- Tests: the fake servers end at once, and stub programs start without the check of new files by macOS. No change to
  the tool.

- `setup` and `sync` also hand the token to the starter of agent-run workers as vibe (`agent-run-vibe
  token-store`), on hosts whose starter runs Claude scouts; `sync --only-starter` does only that, on this host.

- `check` has a row `claude-program`: critical when `claude --version` gives no answer on this host (macOS holds
  the first start after an update until someone confirms it on the screen). coord-watchdog passes it on.

- `check` reports a Codex login the account refuses (HTTP 401) as critical. It only looked at the file and its
  age, so a revoked login read as ok for hours. The usage collector leaves the marker
  `~/.local/state/usage-collect/codex.login-refused`; a newer `auth.json` ends it.

- The vibe step's sudo no longer hangs with the password readable on the screen (atlas,
  2026-12-15: `setup claude-main` stopped at `sudo happy-agent-ctl claude-token claude`, which got
  the token pipe as its stdin, and the lock was held all the while). The password is now a step of
  its own: a line says sudo asks now, typed-ahead input is discarded, `sudo -v` asks on the
  terminal (stdin untouched, its own prompt `[sudo] password for USER on HOST (input hidden):`),
  and only then `sudo -n happy-agent-ctl claude-token ACCOUNT` gets the token on stdin; over
  `ssh -t` (with the terminal as its stdin, also for `setup --paste`) the same two steps run on the
  other host, which runs no sudo without a terminal and hands on its token file only when it still
  holds the token this run places (SHA-256), so the recorded date belongs to the token that went
  in. Here the account's lock is not held while the
  password is typed. Without a terminal no sudo is tried, and after a refused password no
  `sudo -n` (each refused sudo mails the owner). A run that waits for the lock of an account or of
  the dates file says so at once, with the PID of the run holding it, also when it is a peer's
  run over ssh (passed on while it waits).

- A token is no longer discarded when its account has reached its usage limit: the API answers such
  a check with 429 after it has accepted the login (`setup`, `sync`, `store`). Hints name the
  command by its path (`~/projects/agent-stuff/tools/agent-auth/bin/agent-auth setup ACCOUNT`),
  since the tool is not on `PATH`. The source no longer trips the repository's own secret scan,
  which failed the coordination tests and refused handoffs that touched the file.

- One command per account (owner 2026-12-15: "ein Befehl pro Konto statt Handarbeit"):
  `agent-auth setup claude-main|claude-katharina` runs `claude setup-token` on a pty of its own,
  reads the token off an emulated screen without ever showing it (the browser confirmation is
  the only manual step; no browser opens for the second account, it signs in in a private window),
  checks it and puts it into the token file on this host and, over ssh with the token on stdin,
  on the other hosts (`AGENT_AUTH_HOSTS`, default `studio atlas`; the module itself is sent and
  run there), into this user's Happy daemon (main account) and into the vibe Happy daemon
  (`happy-agent-ctl claude-token` as root over ssh, or one sudo per host where root is not let
  in). Ends with one line per place. `agent-auth sync` catches up places a setup missed (a host
  offline, a failed sudo): it checks the token first, leaves a token file that holds it alone,
  puts it into the Happy daemons again and never overwrites a token created at the same time or
  later. Every warning of `check` (and so of coord-watchdog) about a Claude token now names
  `agent-auth setup ACCOUNT`.
- New tool (owner 2026-12-15, long-lived agent tokens): `store` writes a checked
  `claude setup-token` token to `~/.config/claude-main/oauth-token` or
  `~/.config/claude-katharina/oauth-token` (mode 600, atomic); `check` reports the
  host's agent logins (token files with mode, shape and expiry, keychain login
  where there is no token file, Codex's ChatGPT login, noted dates of tokens kept
  elsewhere) with exit 0/1/2; `note` records such dates; `happy-store` puts the
  main token into the user's own Happy Agent daemon. coord-watchdog runs `check`
  every hour on studio and atlas. No command prints or logs a token.
