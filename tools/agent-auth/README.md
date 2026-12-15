# agent-auth

Long-lived logins for the agents of one user on one host: store a Claude token,
check every agent login of the host, warn before a token expires. Owner decision
2026-12-15 ("langfristig auf langlebige Tokens für Agenten umstellen"). No
command prints, logs or passes a token on a command line.

```
tools/agent-auth/bin/agent-auth store claude-main        # paste the `claude setup-token` token
tools/agent-auth/bin/agent-auth store claude-katharina
tools/agent-auth/bin/agent-auth check [--json]           # exit 0 ok, 1 warning, 2 broken/expired
tools/agent-auth/bin/agent-auth note vibe-claude [--date YYYY-MM-DD] [--days N] [--remove]
tools/agent-auth/bin/agent-auth happy-store              # main token into this user's Happy daemon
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
| Claude main account | studio, atlas; `jochen` | `~/.config/claude-main/oauth-token` (mode 600, one token per host) | agent-run pool `claude` (workers, nested reviews through the attempt's PATH shim, the Codex workers' review relay), coord-watchdog's diagnosis run when it uses the main account |
| Claude second account | studio, atlas; `jochen` | `~/.config/claude-katharina/oauth-token` (mode 600, one token per host) | agent-run pool `claude-katharina`, obs-triage, coord-watchdog's diagnosis run |
| Claude main account in Happy | studio; `jochen` | Happy Agent daemon's token store (`agent-auth happy-store`, provider `claude`) | Happy's own Claude loop for `jochen` |
| Claude for `vibe` | studio; `vibe` | vibe's Happy daemon store (`sudo happy-agent-ctl claude-token`), tokens of their own | vibe's Happy sessions |
| Codex | each host and user | `~/.codex/auth.json` (ChatGPT login, file store, mode 600) | Codex workers, codex-review-loop, pi-review-loop |

Why a plain file of mode 600 and not the alternatives:

- **Keychain**: the problem itself; not readable headless (ssh, a LaunchAgent
  outside the unlocked GUI session).
- **chezmoi-encrypted file (age)**: the token would sit in the dotfiles repo,
  every host would share one token (no per-host revocation), a rotation would
  be a commit plus `chezmoi apply` on both hosts, and any process that can read
  `~/.config/sops/age/keys.txt` could decrypt it. It adds nothing over a local
  file of mode 600, which FileVault protects at rest.
- **File 600** (chosen): readable headless by the user's own processes only,
  the same trust boundary as `~/.codex/auth.json` and the keychain for the GUI
  session (an agent that runs as `jochen` can read all three); agent-run already
  reads it. `vibe` cannot read `/Users/jochen` (ops-control `agent_user`), so it
  never sees these files; vibe gets its own tokens through `happy-agent-ctl`.

The token files are not managed by chezmoi and must never be copied to another
user. The file's modification time is the token's creation date: write it only
with `agent-auth store`, never `touch` it.

The interactive keychain login stays in use where a token cannot replace it:
`claude-usage-read` (the 15-minute usage collector) reads `/usage`, which needs
the claude.ai profile access of the interactive login; a `setup-token` token is
meant for inference. Interactive sessions keep the keychain login as well.

## Lifetime, rotation, expiry warning

- A `claude setup-token` token lasts 365 days (`AGENT_AUTH_TOKEN_DAYS`). `check`
  warns from 30 days before the end (`AGENT_AUTH_WARN_DAYS`) and reports an
  expired token as critical.
- Rotation: when the warning comes, create a new token and `store` it again (the
  file is replaced atomically, its date restarts). If claude.ai lists the old
  token, revoke it there.
- `check` also warns about a Claude account with no token file (keychain only)
  and reports one with no login at all as critical; it warns about a Codex login
  that has not refreshed for 14 days (`AGENT_AUTH_CODEX_REFRESH_WARN_DAYS`; Codex
  refreshes after about 8 days in use) or that runs on an API key (paid per
  token), and reports a missing or unreadable `auth.json` as critical.
- Tokens kept where this user cannot look (vibe's daemon store) get their
  creation date recorded with `note` in `~/.config/agent-auth/dates.json` (dates
  only, mode 600); `check` treats them like the token files.
- coord-watchdog (studio and atlas, LaunchAgent every 5 minutes) runs
  `check --json` every hour on its own host. A warning becomes the finding
  `agent-auth:<login>:warn`, a broken login `agent-auth:<login>:crit`; both go to the owner at
  once, without a diagnosis run: `notifications.log`, herdr and a note on the
  work-app item `coord-watchdog`. A warning that turns critical is sent again.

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

- `store ACCOUNT`: reads the token from stdin (a hidden prompt on a terminal),
  refuses anything that is not shaped like a `setup-token` token (and a terminal
  on which the input cannot be hidden), checks it with
  one tiny inference call (`claude -p`, model `claude-haiku-5-5`, no tools,
  settings, MCP or session, in a scratch directory, the token only in the
  child's environment, without inherited `ANTHROPIC_*` or `CLAUDE_CODE_USE_*`
  variables, so it reaches Anthropic's own endpoint only), and only then writes the file (directory mode 700, file
  mode 600, atomic replace) and confirms with `claude auth status`.
  `--no-verify` skips the inference call (for example without network).
- `check [--json]`: one row per login (`claude-main`, `claude-katharina`,
  `codex`, noted names) with status, source, detail and, for tokens, the
  expiry date. Starts `claude auth status` only for an account without a token
  file.
- `note NAME`: record a token's creation date (default today, `--date`),
  `--days` lifetime (1 to 3660), `--remove`. Names: lower-case letters, digits, `@._-`.
- `happy-store [PROVIDER]`: puts the `claude-main` token file's token into this
  user's own Happy Agent daemon (`~/.happy/agent/server.sock`, `PUT
  /v0/providers/claude/token`, as `happy-agent-ctl claude-token` does for vibe),
  runs the daemon's inference check and records `happy-claude` with the token
  file's date. Happy's "Claude Code · Opus" harness starts Claude Code, which
  may keep using its own (keychain) login; that part is not covered.

Settings (environment): `AGENT_AUTH_CLAUDE_BIN`, `AGENT_AUTH_CODEX_HOME`
(`~/.codex`), `AGENT_AUTH_DATES_FILE`, `AGENT_AUTH_HAPPY_DIR`
(`~/.happy/agent`), `AGENT_AUTH_TOKEN_DAYS`, `AGENT_AUTH_WARN_DAYS`,
`AGENT_AUTH_CODEX_REFRESH_WARN_DAYS`, `AGENT_AUTH_VERIFY_MODEL`.

## Owner steps

Per host as `jochen` (studio and atlas; on atlas over ssh `claude setup-token`
prints a URL to open in any browser and asks for the code). Sign in to the
right claude.ai account in the browser (a private window for the second
account), copy the printed token and paste it at the hidden prompt:

```
claude setup-token                                   # main account
~/projects/agent-stuff/tools/agent-auth/bin/agent-auth store claude-main
claude setup-token                                   # second account (Katharina)
~/projects/agent-stuff/tools/agent-auth/bin/agent-auth store claude-katharina
~/projects/agent-stuff/tools/agent-auth/bin/agent-auth happy-store   # studio, optional
~/projects/agent-stuff/tools/agent-auth/bin/agent-auth check
```

For `vibe` on studio (new tokens, never the ones above; vibe's daemon has the
Claude accounts `claude` and `claude_2`, `sudo happy-agent-ctl health` lists them):

```
claude setup-token                                   # main account, copy the token
sudo /usr/local/libexec/happy-agent/happy-agent-ctl claude-token            # paste; verifies
~/projects/agent-stuff/tools/agent-auth/bin/agent-auth note vibe-claude
claude setup-token                                   # second account
sudo /usr/local/libexec/happy-agent/happy-agent-ctl claude-token claude_2   # paste; verifies
~/projects/agent-stuff/tools/agent-auth/bin/agent-auth note vibe-claude-2
```

Tests: `python3 -m unittest discover -s tests -t .` (hermetic: stub `claude`,
scratch HOME, a fake Happy daemon socket).
