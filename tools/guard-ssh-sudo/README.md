# guard-ssh-sudo

A Claude Code `PreToolUse` hook for the Bash tool. Python 3 stdlib only.

On the homelab hosts agents log in as **root only, never as a user account
plus sudo** (`coordination/rules`). `ssh macmini` from the Studio logs in as
jochen (`~/.ssh/config`), where sudo needs a password; every such attempt fails
and mails the owner a "a password is required" warning. The hook refuses
(exit 2, reason on stderr) a Bash command that holds `sudo` and an `ssh` call

- in command position (also after `timeout`, `env`, `VAR=x`, `do`, `then`,
  inside `$(...)` and in a shell's `-c '...'` string; not inside other quoted
  arguments such as a grep pattern, nor in comments), and
- whose login the hook cannot show to be root: the first of `-l`, `-o User`
  and the destination's `user@` (split at the last `@`) in command-line order,
  as ssh decides, options after the destination included; otherwise what
  `ssh -G -- <host>` reports from the user's own configuration. That lookup is
  skipped (user unresolved, refused) when the command passes an option an
  ssh_config `Match` could read (`-F`, `-p`, `-J`, `-o HostName`, `-o Port`
  ...; neutral are `-i`, `-E`, `-S`, boolean flags and `-o` keys such as
  `BatchMode` or `ConnectTimeout`), or a destination with `$` or a backtick. The command's own options are never handed to `ssh -G`,
  where a `Match exec` in them would run.

The rule is deliberately coarse: it does not work out whether the `sudo` runs
remotely (command, heredoc, here-string, pipe, `RemoteCommand`) or locally. A
command that needs a non-root login and sudo elsewhere goes into two tool
calls. Heredoc bodies written by `cat`, `tee` or Python (`python3.14` and
`uv run python` too, also after `VAR=value`; a brief, a script
saved to a file) do not count, unless the writer is piped on
(`cat <<'EOF' | bash`) or an unquoted body holds a `$(...)` or backtick
substitution; every other heredoc counts. Backslash-newline continuations
are joined first.

Allowed stays `ssh root@host 'sudo -u work ...'`, any non-root login in a
command without sudo, and `ssh -G`/`-O`/`-V`. The message tells the agent what
to run instead: `ssh root@<host> ...`, and for another account
`ssh root@<host> 'sudo -u <user> ...'` or `runuser`.

It is a seatbelt against habit, not a shell parser or a security boundary.
Known gaps: an interpreter that starts ssh itself; spellings nobody uses by
habit (`\ssh`, `'ssh'`, a backslash-newline inside a word, `env A='x y' ssh`);
an ssh inside `"$(... "quoted" ...; ssh ...)"` (a double-quoted command
substitution whose earlier part holds its own quotes); comment and quote
characters inside a kept unquoted heredoc body; a user chosen by an
ssh_config `Match command` or `Match sessiontype` (none in the owner's
configuration).

## Enabled

For every Claude Code session on the Studio and atlas through the chezmoi
source of `~/.claude/settings.json`:

```json
{
  "hooks": {
    "PreToolUse": [
      {
        "matcher": "Bash",
        "hooks": [
          {
            "type": "command",
            "command": "$HOME/projects/agent-stuff/tools/guard-ssh-sudo/bin/guard-ssh-sudo",
            "timeout": 10
          }
        ]
      }
    ]
  }
}
```

The hook also reads the Codex hook payload (`tool_input.command` as a string
or an argument list), so the same entry works in `~/.codex/hooks.json`; it is
not enabled there, since no Codex session has run sudo over a non-root login.
The owner's own terminal is unaffected.

## Tests

```sh
cd tools/guard-ssh-sudo && python3 -m unittest discover -s tests -t .
```
