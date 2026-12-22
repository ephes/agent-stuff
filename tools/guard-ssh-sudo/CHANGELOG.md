# guard-ssh-sudo changelog

## Unreleased

- Heredocs for Python are recognised as data in more spellings: a versioned interpreter
  (`python3.14 -`), assignments before it (`X=1 python3 -`) and `uv run python -`. Their bodies were
  read as shell and harmless scripts refused.

- New: a Claude Code `PreToolUse` hook for the Bash tool that refuses a command (exit 2, reason
  on stderr) holding `sudo` and an `ssh` call in command position whose login is not shown to be
  root. The user is resolved as ssh does (first of `-l`, `-o User` and `user@`, split at the last
  `@`, options after the destination included), else with `ssh -G -- <host>`. That lookup is
  skipped (refused) when the command passes an option a `Match` could read (`-F`, `-p`, `-J`,
  `-o HostName`, `-o Port` ...) or a variable destination, and the command's options are never
  handed to `ssh -G`. Whether the sudo runs remotely or locally is not worked out: such commands
  go into two tool calls. Heredoc bodies written by `cat`, `tee` or Python are skipped unless the
  writer is piped on or an unquoted body holds a substitution. Replayed against 8,675 distinct
  ssh commands from the Claude transcripts of the past 25 days, it refuses 43: 39 real sudo
  attempts over a non-root login and 4 that combined a non-root login with sudo elsewhere.
  Known gaps (README): obfuscated spellings such as `\ssh`, `'ssh'` or a continuation inside a
  word, nested quotes in a double-quoted command substitution, `Match command`/`sessiontype` in
  the user's ssh configuration, an interpreter that starts ssh itself.
