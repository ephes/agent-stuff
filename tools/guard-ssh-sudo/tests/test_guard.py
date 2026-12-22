import contextlib
import io
import json
import subprocess
import unittest

from guard_ssh_sudo import blocked_reason, hook_main, parse_ssh, _option


def fake_ssh_g(users):
    """A runner for ``ssh -G``: ``users`` maps host -> configured user."""
    calls = []

    def run(cmd, **kwargs):
        calls.append(cmd)
        host = cmd[-1]
        return subprocess.CompletedProcess(cmd, 0, f"user {users.get(host, 'jochen')}\nhostname {host}\n", "")
    run.calls = calls
    return run


RUN = fake_ssh_g({"macmini-unlock": "root"})


class Base(unittest.TestCase):
    def assertBlocked(self, cmd, run=RUN):
        self.assertIsNotNone(blocked_reason(cmd, run), cmd)

    def assertAllowed(self, cmd, run=RUN):
        self.assertIsNone(blocked_reason(cmd, run), cmd)


class FromTheMails(Base):
    """Commands from the transcripts behind the sudo mails (2026-12)."""

    def test_sha1sum_loop_in_command_substitution(self):
        self.assertBlocked(
            "cd ~/ws/work-ledger && for f in a.py b.py; do "
            "l=$(ssh -o BatchMode=yes -o ConnectTimeout=15 macmini.tailde2ec.ts.net "
            "\"sudo -n sha1sum /home/work/site/$f 2>/dev/null || sha1sum /home/work/site/$f\" "
            "2>/dev/null | cut -d' ' -f1); echo $l; done")

    def test_plain_default_user(self):
        self.assertBlocked("ssh macmini 'sudo ls -lt /mnt/cryptdata/backups | head -4'")

    def test_sudo_u_other_user(self):
        self.assertBlocked("ssh macmini \"cd /home/work/site && sudo -u work sh -c 'x'\"")

    def test_heredoc_script(self):
        self.assertBlocked("ssh macmini bash -s <<'EOF'\nsudo journalctl -u x\nEOF")
        self.assertBlocked("ssh macmini 'bash -s' <<<'sudo -n true'")


class Login(Base):
    def test_explicit_non_root(self):
        self.assertBlocked("ssh jochen@macmini sudo cat /etc/x")
        self.assertBlocked("ssh -l jochen macmini sudo cat /etc/x")
        self.assertBlocked("ssh -o User=jochen macmini sudo cat /etc/x")
        self.assertBlocked("ssh ssh://vibe@macmini sudo true")

    def test_root(self):
        self.assertAllowed("ssh root@macmini.tailde2ec.ts.net 'sudo -u postgres psql -At x'")
        self.assertAllowed("ssh -l root macmini sudo -u work true")
        self.assertAllowed("ssh -o 'User=\"root\"' macmini sudo -u work true")
        self.assertAllowed("ssh root@macmini bash -s <<'EOF'\ncd /tmp; sudo -u postgres psql\nEOF")
        self.assertAllowed("ssh macmini-unlock 'sudo true'")

    def test_first_user_wins_as_in_ssh(self):
        self.assertBlocked("ssh -l jochen root@macmini sudo true")
        self.assertBlocked("ssh -o User=jochen root@macmini sudo true")
        self.assertBlocked("ssh -o 'User\tjochen' root@macmini sudo true")
        self.assertAllowed("ssh -l root jochen@macmini sudo -u work true")
        self.assertAllowed("ssh root@macmini -l jochen sudo -u work true")

    def test_options_after_destination(self):
        self.assertAllowed("ssh macmini -l root sudo -u work true")
        self.assertBlocked("ssh macmini-unlock -l jochen sudo true")

    def test_last_at_splits_user_and_host(self):
        self.assertBlocked("ssh root@example.test@example.test sudo true")

    def test_ssh_g_only_without_config_options(self):
        run = fake_ssh_g({"macmini": "root"})
        self.assertAllowed("ssh -i ~/.ssh/k -tt macmini sudo -u x true", run)
        self.assertEqual(run.calls[-1], ["ssh", "-G", "--", "macmini"])
        run = fake_ssh_g({"macmini": "root"})
        self.assertBlocked("ssh -p 2222 macmini sudo -u x true", run)
        self.assertBlocked("ssh -o Port=2222 macmini sudo -u x true", run)
        self.assertBlocked("ssh -F /tmp/cfg macmini sudo true", run)
        self.assertBlocked("ssh -o HostName=other macmini sudo true", run)
        self.assertBlocked("ssh -o RemoteCommand=x macmini sudo true", run)
        self.assertEqual(run.calls, [])
        self.assertAllowed("ssh -o BatchMode=yes -o ConnectTimeout=5 macmini sudo -u x true", run)
        self.assertEqual(run.calls[-1], ["ssh", "-G", "--", "macmini"])

    def test_variable_destination_is_unresolved(self):
        self.assertBlocked("M=root@macmini; ssh $M 'sudo -u work true'")
        self.assertBlocked("for h in macmini studio; do ssh $h sudo true; done")

    def test_empty_destination_does_not_hide_later_calls(self):
        self.assertBlocked("ssh '' sudo true; ssh macmini sudo true")

    def test_no_login_modes(self):
        self.assertAllowed("ssh -G macmini | grep user; echo sudo")
        self.assertAllowed("ssh -O exit macmini; sudo -n true")


class Sudo(Base):
    def test_no_sudo(self):
        self.assertAllowed("ssh macmini 'ls -la /mnt/cryptdata/vibe'")

    def test_words_that_only_contain_sudo(self):
        self.assertAllowed("ssh macmini 'cat /etc/sudoers.d/README; visudo -c'")

    def test_sudo_anywhere_counts(self):
        # Deliberately coarse: split such commands into two tool calls.
        self.assertBlocked("ssh macmini uptime; sudo -n true")
        self.assertBlocked("ssh -n -o 'RemoteCommand=sudo true' macmini")
        self.assertBlocked("printf 'sudo true' | timeout 10 ssh macmini sh")


class CommandPosition(Base):
    def test_quoted_arguments(self):
        self.assertAllowed("grep -F 'ssh macmini sudo true' notes.md")
        self.assertAllowed("grep -c 'ssh macmini sudo true' README.md")
        self.assertAllowed("grep -iE 'root@|ssh .*studio' brief.md; sudo -n true")
        self.assertAllowed('echo "a; ssh macmini sudo true"')
        self.assertAllowed("echo ssh macmini sudo true")

    def test_command_words(self):
        self.assertBlocked("/usr/bin/ssh macmini sudo true")
        self.assertBlocked("timeout 300 ssh macmini 'sudo true'")
        self.assertBlocked("if ssh macmini 'sudo -n true'; then :; fi")
        self.assertBlocked("bash -c 'ssh macmini \"sudo true\"'")
        self.assertBlocked("bash -lc 'cd /tmp && ssh macmini \"sudo true\"'")
        self.assertBlocked("bash --login -c 'ssh macmini sudo true'")
        self.assertBlocked("bash -o pipefail -c 'ssh macmini sudo true'")
        self.assertAllowed("bash --login -c 'ssh \"root@macmini\" sudo true'")
        self.assertBlocked("ssh \\\n  macmini sudo true")

    def test_command_substitution_in_double_quotes(self):
        self.assertBlocked('echo "$(ssh macmini sudo true)"')
        self.assertBlocked('out="$(cd /tmp && ssh macmini sudo true)"')

    def test_ssh_in_a_comment(self):
        self.assertAllowed("# Don't run; ssh macmini sudo true\ntrue")

    def test_apostrophes_in_comments_and_bodies(self):
        self.assertBlocked("# don't run this on atlas\nssh macmini sudo true")
        self.assertBlocked("ssh root@macmini bash -s <<'EOF'\necho it's\nEOF\nssh macmini sudo true")


class Heredocs(Base):
    def test_data_written_to_a_file(self):
        self.assertAllowed("cat > run.sh <<'EOF'\nssh macmini sudo true\nEOF\nchmod +x run.sh")
        self.assertAllowed("python3 - <<'PY'\nprint('ssh macmini sudo true')\nPY")
        self.assertAllowed("cat > brief.md <<-EOF\n\tnever ssh jochen@host sudo\n\tEOF")
        self.assertAllowed("ssh macmini date & cat > notes <<'EOF'\nssh macmini sudo true\nEOF")

    def test_python_spellings(self):
        # a real non-root ssh beside a script that only names sudo
        body = " <<'PY'\nprint('sudo true')\nPY\nssh macmini date"
        for writer in ("python3.14 -", "/opt/homebrew/bin/python3.14 -", "X=1 python3 -",
                       'PYTHONPATH="$PWD" Y=\'\' python3 -', "uv run python -", "X=1 uv run python3.14 -"):
            self.assertAllowed(writer + body)
        for reader in ("X=1 bash -s", "X=1 ssh macmini bash -s", 'X="a python3 b" bash -s', "uv run bash -s",
                       "python3.14-shell -", "X=1 python3 - | bash -s"):
            self.assertBlocked(reader + " <<'EOF'\nssh macmini sudo true\nEOF")

    def test_scripts_stay(self):
        self.assertBlocked("bash -s <<'EOF'\nssh macmini sudo true\nEOF")
        self.assertBlocked("timeout 30 bash -s <<'EOF'\nssh macmini sudo true\nEOF")
        self.assertBlocked("cat <<'EOF' | bash\nssh macmini sudo true\nEOF")
        self.assertBlocked("cat > a <<'EOF'\nx\nEOF\nssh macmini 'sudo true'")

    def test_comments_and_continuations_around_heredocs(self):
        self.assertBlocked("cat /dev/null # syntax <<EOF\nssh macmini sudo true\ntrue")
        self.assertBlocked("cat <<'EOF' \\\n  | bash\nssh macmini sudo true\nEOF")

    def test_unquoted_data_body_runs_substitutions(self):
        self.assertBlocked("cat > x <<EOF\n$(ssh macmini sudo true)\nEOF")
        self.assertAllowed("cat > x <<'EOF'\n$(ssh macmini sudo true)\nEOF")

    def test_here_string_is_not_a_heredoc(self):
        self.assertBlocked("read -r tag <<< value\nssh macmini sudo true")


class Parse(unittest.TestCase):
    def test_bundled_flags(self):
        opts, dest = parse_ssh(["-tt", "-oUser=root", "-p22", "h", "cmd", "x", "|", "y"])
        self.assertEqual(dest, "h")
        self.assertIn(("o", "User=root"), opts)

    def test_option_value(self):
        self.assertEqual(_option("User=root"), ("user", "root"))
        self.assertEqual(_option("User \troot"), ("user", "root"))
        self.assertEqual(_option('User="root"'), ("user", "root"))
        self.assertEqual(_option("User 'root'"), ("user", "root"))
        self.assertEqual(_option("User root # note"), ("user", "root"))


class Hook(unittest.TestCase):
    def run_hook(self, payload):
        with contextlib.redirect_stderr(io.StringIO()):
            return hook_main(io.StringIO(json.dumps(payload)), RUN)

    def test_blocks_claude_bash(self):
        self.assertEqual(self.run_hook({"tool_name": "Bash", "tool_input": {"command": "ssh macmini sudo true"}}), 2)

    def test_list_command(self):
        self.assertEqual(self.run_hook({"tool_name": "shell", "tool_input": {"command": ["ssh", "macmini", "sudo true"]}}), 2)

    def test_allows_other(self):
        self.assertEqual(self.run_hook({"tool_name": "Bash", "tool_input": {"command": "ls"}}), 0)
        self.assertEqual(self.run_hook({"tool_name": "Read", "tool_input": {"file_path": "/x"}}), 0)

    def test_bad_json(self):
        self.assertEqual(hook_main(io.StringIO("nope"), RUN), 0)


if __name__ == "__main__":
    unittest.main()
