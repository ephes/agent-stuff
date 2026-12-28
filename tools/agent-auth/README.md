# agent-auth

Long-lived logins for the agents of one user: one command per Claude account and year
puts a new `claude setup-token` token everywhere it is used; `check` watches every
agent login of the host and warns before a token expires. Owner decisions
2026-12-15 ("langfristig auf langlebige Tokens für Agenten umstellen"; "ein Befehl
pro Konto statt Handarbeit"). No command prints, logs or passes a token on a
command line.

```
tools/agent-auth/bin/agent-auth setup claude-main        # once a year per account: everything
tools/agent-auth/bin/agent-auth setup claude-katharina
tools/agent-auth/bin/agent-auth sync                     # catch up a host that was offline
tools/agent-auth/bin/agent-auth check [--json]           # exit 0 ok, 1 warning, 2 broken/expired
```

## Why

Claude Code's interactive login is an OAuth access token plus a rotating refresh
token in the login keychain (`Claude Code-credentials`, one item per config dir).
It ends without notice: over ssh and from processes outside the GUI session the
keychain is locked (atlas: the main account was "not logged in" for agent-run
from 10 to 14 Dec 2026), and a failed or raced refresh logs the account out
(studio's worker logs). Then agent-run refuses Claude runs (`<pool> is not logged
in`, exit 3) and Claude reviews fail. `claude setup-token` makes an OAuth token
(`sk-ant-oat01-…`) that lasts one year, needs no keychain and never refreshes.
Claude Code uses it when it is in `CLAUDE_CODE_OAUTH_TOKEN`.

## Where the tokens live

| Login | Host, user | Place | Read by |
|-------|------------|-------|---------|
| Claude main account | studio, atlas; `jochen` | `~/.config/claude-main/oauth-token` (mode 600, the same token on both hosts) | agent-run pool `claude` (workers, nested reviews through the attempt's PATH shim, the Codex workers' review relay), coord-watchdog's diagnosis run when it uses the main account |
| Claude second account | studio, atlas; `jochen` | `~/.config/claude-katharina/oauth-token` (mode 600, the same token on both hosts) | agent-run pool `claude-katharina`, obs-triage, coord-watchdog's diagnosis run |
| Claude main account in Happy | where `jochen`'s Happy Agent daemon runs (studio, atlas) | the daemon's token store (provider `claude`) | Happy's own Claude loop for `jochen` |
| Claude for `vibe` | where the `vibe` Happy daemon runs (studio; atlas once deployed) | vibe's daemon store through `happy-agent-ctl claude-token` (accounts `claude` and `claude_2`) | vibe's Happy sessions |
| Codex | each host and user | `~/.codex/auth.json` (ChatGPT login, file store, mode 600) | Codex workers, codex-review-loop, pi-review-loop |

Why a plain file of mode 600 and not the alternatives:

- **Keychain**: the problem itself; not readable headless (ssh, a LaunchAgent
  outside the unlocked GUI session).
- **chezmoi-encrypted file (age)**: the token would sit in the dotfiles repo,
  a rotation would be a commit plus `chezmoi apply` on both hosts (`setup`
  reaches both hosts itself), and any process that can read
  `~/.config/sops/age/keys.txt` could decrypt it. It adds nothing over a local
  file of mode 600, which FileVault protects at rest.
- **File 600** (chosen): readable headless by the user's own processes only,
  the same trust boundary as `~/.codex/auth.json` and the keychain for the GUI
  session (an agent that runs as `jochen` can read all three); agent-run already
  reads it. `vibe` cannot read `/Users/jochen` (ops-control `agent_user`), so it
  never sees these files; its daemon gets the token through `happy-agent-ctl`,
  which root runs and which keeps it in the daemon's own store.

One token per account serves every place (both hosts, both Happy daemons):
simpler than a token per host, and one `setup` renews all of them. The token
files are not managed by chezmoi. The file's modification time is the token's
creation date: write it only with `agent-auth` (`setup`, `sync`, `store`), never
`touch` it; `sync` carries the date to the other host.

The interactive keychain login stays in use where a token cannot replace it:
`claude-usage-read` (the 15-minute usage collector) reads `/usage`, which needs
the claude.ai profile access of the interactive login; a `setup-token` token is
meant for inference. Interactive sessions keep the keychain login as well.

## Lifetime, rotation, expiry warning

- A `claude setup-token` token lasts 365 days (`AGENT_AUTH_TOKEN_DAYS`). `check`
  warns from 30 days before the end (`AGENT_AUTH_WARN_DAYS`) and reports an
  expired token as critical.
- Rotation: when the warning comes, run `agent-auth setup ACCOUNT` again (every
  place gets the new token, the dates restart). If claude.ai lists the old
  token, revoke it there.
- `check` first asks `claude --version` (row `claude-program`): without an answer it is critical, because
  macOS can hold the first start after an update for a confirmation on the screen.
- `check` also warns about a Claude account with no token file (keychain only)
  and reports one with no login at all as critical; it warns about a Codex login
  that has not refreshed for 14 days (`AGENT_AUTH_CODEX_REFRESH_WARN_DAYS`; Codex
  refreshes after about 8 days in use) or that runs on an API key (paid per
  token), and reports a missing or unreadable `auth.json` as critical. A login the
  account refuses (HTTP 401) is critical too: the usage collector asks the account
  every 15 minutes and leaves `~/.local/state/usage-collect/codex.login-refused`
  (`AGENT_AUTH_CODEX_REFUSED_FILE`), which counts until `auth.json` is newer. Without
  the collector on a host this case stays unseen there.
- Tokens kept where this user cannot look (the Happy daemons' stores) get their
  creation date recorded in `~/.config/agent-auth/dates.json` of that host (dates
  and a 16-digit hash prefix that tells tokens apart, mode 600; `setup` and `sync`
  write it, `note` by hand); `check` treats them like the token files. Every
  warning about a Claude token (token files, the Happy daemons' `happy-claude`,
  `vibe-claude`, `vibe-claude-2`) names the one command that fixes it:
  `agent-auth setup ACCOUNT`; Codex warnings name the Codex steps below.
- coord-watchdog (studio and atlas, LaunchAgent every 5 minutes) runs
  `check --json` every hour (every cycle while a login is broken) on its own host. A warning becomes the finding
  `agent-auth:<login>:warn`, a broken login `agent-auth:<login>:crit`; both go to the owner at
  once, without a diagnosis run: `notifications.log` and a note on the
  work-app item `coord-watchdog`; a broken login also goes to Telegram. A warning that turns critical is sent again.

## Codex

There is no long-lived subscription token for Codex: an API key is billed per
token (codex-quota-guard exists to avoid exactly that). Codex keeps its ChatGPT
login in `~/.codex/auth.json` and refreshes it itself, also headless. Rules:

- one `codex login` per host and user (`sudo happy-agent-ctl codex-login` for
  `vibe`); never copy `auth.json` to another host or user: the refresh token
  rotates, and two copies invalidate each other at the next refresh;
- keep the file store (`auth.json`), not the keyring (not readable headless);
- when `check` warns that the refresh is old, run `codex login status` and a
  short Codex command; if that fails, `codex login` again on that host.

## Commands

- `setup ACCOUNT [--paste] [--no-vibe]` (the yearly command; run it in a terminal
  on studio or atlas, as `jochen`):
  1. Runs `claude setup-token` on a pseudo-terminal of its own and relays your
     terminal to it. The browser confirmation is the only manual step:
     `claude-main` opens the default browser (signed in to the main account);
     `claude-katharina` opens none (`BROWSER=/usr/bin/true`), you copy the URL
     it shows into a private window and sign in there as Katharina. Over ssh
     (no browser) the same URL works, then paste the code it shows. As soon as
     the token screen begins, nothing more reaches your terminal; the token is
     read off an emulated screen (the renderer rewrites only changed cells, so
     the output stream alone does not hold it; the child's terminal is at least
     240 columns wide so the token never wraps), the child is ended, the
     terminal modes it switched on are reset. `--paste` reads the token from a
     hidden prompt instead (fallback: run `claude setup-token` yourself).
  2. Checks it here with one tiny inference call (`claude -p`, model
     `claude-haiku-5-5`, no tools, settings, MCP or session, in a scratch
     directory, the token only in the child's environment, without inherited
     `ANTHROPIC_*` or `CLAUDE_CODE_USE_*` variables, so it reaches Anthropic's
     own endpoint only); a token that fails goes nowhere. Then it writes the
     token file (directory 700, file 600, atomic) and confirms with
     `claude auth status`, and puts the main account's token into this user's
     Happy daemon where one runs (`~/.happy/agent/server.sock`, `PUT
     /v0/providers/claude/token`, the daemon's inference check).
  3. Each other host (`AGENT_AUTH_HOSTS`, default `studio atlas`): over
     `ssh -T` (BatchMode) this very module is sent on stdin and run there
     with `python3 -I`, the token after it on stdin; the far end does step 2
     on its own (token file with the same date, its own inference check, its
     Happy daemon). A host that cannot be reached is reported, the rest goes
     on.
  4. vibe's Happy daemon on each host where `happy-agent-ctl` is installed
     (`claude-main` into its account `claude`, `claude-katharina` into
     `claude_2`): as `ssh root@HOST` (the owner's key; studio, no password)
     `happy-agent-ctl claude-token ACCOUNT`, the token on stdin; where root is
     not let in, one `sudo` (here, token on stdin) or one `sudo` over `ssh -t`
     (another host; there ctl reads this user's token file) instead, which
     asks for the password once. The password is a step of its own: a line
     says that sudo asks now, input typed before it is discarded (sudo would
     take it for the password), then `sudo -v` asks on the terminal with
     input hidden (`[sudo] password for USER on HOST (input hidden):`), stdin
     untouched; only then does the control tool run, with `sudo -n` (never
     asks; here with the token on stdin). Here the account's lock is not held
     while the password is typed. On another host `ssh -t` gets this terminal
     as stdin, the script there runs no sudo without a terminal, and it hands
     on the token file's content only when that is the token this run places
     (its SHA-256, compared without surrounding whitespace), so the date
     recorded is the token's that went in; a file replaced meanwhile is
     reported as `newer`. Without a terminal, or after a refused
     password, no further sudo is tried (each refused sudo mails the owner):
     the place is `missing` and `sync` catches up.
     `--no-vibe` skips these.
  5. The starter of agent-run workers as vibe (`agent-run-vibe`, ops-deploy
     `agent_run_vibe`), on each host whose starter config lists `claude-scout`:
     as `ssh root@HOST` its `token-store ACCOUNT`, the token on stdin (no sudo
     route; where root is not let in the place is `missing`).
  6. Ends with one line per place (`ok`, `unchanged`, `newer`, `skipped`,
     `missing` with the reason); exit 1 when one is missing.
- `sync [ACCOUNT ...] [--no-vibe | --only-starter]`: the same steps 2 to 6 from this host's token
  file (all accounts that have one, or the named ones) for the places a `setup`
  missed (a host offline, a failed sudo). The token is checked here first (one
  inference call); a failing one is not handed on. A token file that already
  holds it is left alone (`unchanged`); the Happy daemons get it again (their
  store may have been reset; for vibe that is root over ssh, or one sudo where
  root is not let in). A place holding another token created at the same time
  or later is never overwritten (`newer`: run `sync` on the host that has it);
  the dates file keeps the exact creation time for that. `--only-starter`: only
  step 5, only on this host.
- `check [--json]`: one row per login (`claude-main`, `claude-katharina`,
  `codex`, noted names) with status, source, detail and, for tokens, the
  expiry date. Starts `claude auth status` only for an account without a token
  file.
- Single steps (kept for repairs): `store ACCOUNT [--no-verify]` (token from
  stdin into this host's file, step 2 without the Happy daemon),
  `happy-store [PROVIDER]` (this host's `claude-main` file into this user's
  Happy daemon), `note NAME [--date YYYY-MM-DD] [--days N] [--remove]` (record a
  token date by hand; names: lower-case letters, digits, `@._-`). `receive` is
  the far end of steps 3 and 4.

Settings (environment): `AGENT_AUTH_CLAUDE_BIN`, `AGENT_AUTH_CODEX_HOME`
(`~/.codex`), `AGENT_AUTH_CODEX_REFUSED_FILE`,
`AGENT_AUTH_DATES_FILE`, `AGENT_AUTH_HAPPY_DIR`
(`~/.happy/agent`), `AGENT_AUTH_TOKEN_DAYS`, `AGENT_AUTH_WARN_DAYS`,
`AGENT_AUTH_CODEX_REFRESH_WARN_DAYS`, `AGENT_AUTH_VERIFY_MODEL`,
`AGENT_AUTH_HOSTS` (`studio atlas`), `AGENT_AUTH_HOST` (this host's name, default
the short hostname), `AGENT_AUTH_SSH` (`ssh`), `AGENT_AUTH_REMOTE_PYTHON`
(`python3`), `AGENT_AUTH_SUDO` (`sudo`), `AGENT_AUTH_VIBE_CTL`
(`/usr/local/libexec/happy-agent/happy-agent-ctl`), `AGENT_AUTH_SETUP_TIMEOUT`
(seconds for the sign-in, default 900, above 0 and at most 7200),
`AGENT_AUTH_SETUP_QUIET` (seconds of quiet after the token screen, default 2,
above 0 and at most 60), `AGENT_AUTH_TTY` (the terminal sudo asks on, default
`/dev/tty`; for the tests).

On each host one lock per account (`~/.config/<account>/oauth-token.lock`)
serializes everything that compares or places that account's token there
(token file, Happy daemon, the local vibe step; the dates file has a lock of its
own). A run that finds the lock held says so at once on stderr (`waiting for a
running agent-auth (PID N) that holds the claude-main lock ...`) instead of
waiting silently; the holder writes its PID into the lock file (blanked on
release; a PID of a run that has ended is not shown). Notices of a peer that
waits for its lock reach this terminal at once (`atlas: agent-auth: waiting
...`). Not covered: two runs of the same account (`setup` or `sync`) started
at once from different hosts or terminals, whose ssh steps can then
interleave on a peer (its sudo step holds no lock there, so that the password
prompt never blocks another run); run one at a time (`setup` once a year, by
the owner), and `sync` again after an overlap.

## Owner steps

Once a year per account, in a terminal on studio (or atlas) as `jochen`:

```
~/projects/agent-stuff/tools/agent-auth/bin/agent-auth setup claude-main
~/projects/agent-stuff/tools/agent-auth/bin/agent-auth setup claude-katharina   # with Katharina
```

The first confirms in the default browser with the main account. The second
opens no browser: copy the URL it shows into a private window, Katharina signs
in there and allows access. If a host was offline, run `agent-auth sync` once it
is back. If reading the token ever fails (a changed `claude setup-token`
screen): `claude setup-token`, then `agent-auth setup ACCOUNT --paste` and paste
the token at the hidden prompt.

Tests: `python3 -m unittest discover -s tests -t .` (hermetic: stub `claude` and
`claude setup-token` on a pty, scratch HOME, a fake Happy daemon socket, fake
`ssh`, `sudo` and `happy-agent-ctl` with one HOME per host).
