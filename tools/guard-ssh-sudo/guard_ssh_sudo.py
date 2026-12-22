"""PreToolUse hook: refuse ``sudo`` together with a non-root ``ssh`` login.

On the homelab hosts agents log in as root only. A login as a normal account
followed by ``sudo`` fails there (no password) and every attempt mails the
owner a sudo warning. This hook refuses a shell command that holds ``sudo``
and an ``ssh`` call whose login it cannot show to be root.

The rule is deliberately coarse: it does not work out whether the ``sudo``
runs on the far side (remote command, heredoc, pipe, ``RemoteCommand``) or
locally. A command that needs a non-root login and sudo elsewhere is split
into two tool calls. Replayed over a month of agent commands, that coarseness
cost four refusals of legitimate commands in 8,668.
"""

import json
import re
import shlex
import subprocess
import sys

# ssh options that take a value (OpenSSH 9/10: ssh(1) SYNOPSIS).
VALUE_OPTS = set("BbcDEeFIiJLlmOoPpQRSWw")
SSH_WORD = re.compile(r"(?<![\w./~$-])(?:[\w.~/-]*/)?ssh(?=[ \t])")
SUDO = re.compile(r"(?:^|[^\w.-])sudo(?=$|[^\w.-])")
OPERATORS = set(";&|()<>`\n")
WRAPPER = re.compile(
    r"(?:^|(?<=\s))(?:timeout(?:\s+-\S+)*\s+\d\S*|env(?:\s+-\S+)*|nohup|command|exec|"
    r"time|[A-Za-z_]\w*=[^\s;&|()]*)$")
SHELL_C = re.compile(
    r"(?:^|[\s;&|(])(?:[\w.~/-]*/)?(?:ba|z|da|k|fi)?sh"
    r"(?:\s+(?:--[\w-]+|[-+]O\s+\w+|[-+]o\s+\w+|-\w+))*\s+-\w*c\s*$")
HEREDOC = re.compile(r"(?<!<)<<(?!<)(-?)[ \t]*(['\"]?)([A-Za-z_][\w.-]*)\2")
DATA_WRITER = re.compile(r"cat|tee|python(?:3(?:\.\d+)?)?")
# ``NAME=value`` before a command; a quoted value with a blank is not one word here and does not match.
ASSIGNMENT = re.compile(r"""[A-Za-z_]\w*=(?:[^\s'"\\]|'[^\s']*'|"[^\s"\\]*")*""")
# -o keys no ssh_config Match criterion reads (host, originalhost, user,
# localuser, command, tagged, sessiontype, localnetwork, exec, version): with
# only these, `ssh -G -- <host>` still shows the user the real call gets.
NEUTRAL_OPTS = {
    "batchmode", "connecttimeout", "connectionattempts", "stricthostkeychecking",
    "userknownhostsfile", "globalknownhostsfile", "loglevel", "serveraliveinterval",
    "serveralivecountmax", "tcpkeepalive", "identitiesonly", "identityfile",
    "identityagent", "controlmaster", "controlpath", "controlpersist", "compression",
    "forwardagent", "forwardx11", "addressfamily", "exitonforwardfailure",
    "preferredauthentications", "passwordauthentication", "pubkeyauthentication",
    "kbdinteractiveauthentication", "numberofpasswordprompts", "updatehostkeys",
    "hashknownhosts", "checkhostip", "sendenv", "setenv", "escapechar",
}
# Value flags that are as neutral (identity, log file, ciphers, MACs, escape
# char, control path). -F, -p, -J, -P, -b, -B ... leave the user unresolved.
NEUTRAL_FLAGS = {"i", "E", "c", "m", "e", "S", "l"}


def _scan_quotes(text):
    """(quote char, index) of the string still open at the end of ``text``,
    ``("#", index)`` when it ends inside a comment, or (None, None). A
    heredoc delimiter line ends any state the body left open."""
    state, start, i = None, None, 0
    delims = []
    line_start = 0
    while i < len(text):
        c = text[i]
        if c == "\n":
            line = text[line_start:i]
            if delims and line.lstrip("\t") in delims:
                delims.remove(line.lstrip("\t"))
                state, start = None, None
            line_start = i + 1
            if state is None:
                i += 1
                continue
        if state != "'" and c == "\\":
            i += 2
            continue
        if state is None:
            if c == "#" and (i == 0 or text[i - 1] in " \t\n;&|("):
                nl = text.find("\n", i)
                if nl < 0:
                    return "#", i
                i = nl
                continue
            m = HEREDOC.match(text, i) if c == "<" else None
            if m:
                delims.append(m.group(3))
                i = m.end()
                continue
            if c in "'\"":
                state, start = c, i
        elif c == state:
            state, start = None, None
        i += 1
    return state, start


def in_command_position(prefix):
    """True when a word after ``prefix`` is run as a command.

    Inside a quoted string only when the string is a shell's ``-c`` script
    (``bash -c '...``) or, in double quotes, inside a command substitution.
    """
    quote, start = _scan_quotes(prefix)
    p = prefix
    if quote == "#":
        return False
    if quote:
        before, p = prefix[:start], prefix[start + 1:]
        if not SHELL_C.search(before):
            if quote != '"':
                return False
            cut = max(p.rfind("$("), p.rfind("`"))
            if cut < 0:
                return False
            p = p[cut + (2 if p.startswith("$(", cut) else 1):]
    p = p.rstrip(" \t")
    while True:
        stripped = WRAPPER.sub("", p).rstrip(" \t")
        if stripped == p:
            break
        p = stripped
    return (p == "" or p.endswith((";", "&", "|", "(", "`", "{", "\n"))
            or bool(re.search(r"(?:^|\s)(?:do|then|else|if|while|until|!)$", p)))


def ssh_calls(command):
    """Matches of every ``ssh`` in command position."""
    for m in SSH_WORD.finditer(command):
        if in_command_position(command[:m.start()]):
            yield m


def _tokens(text):
    """Shell-like tokens of ``text``; operators come out one by one."""
    try:
        lexer = shlex.shlex(text, posix=True, punctuation_chars="".join(OPERATORS))
        lexer.whitespace = " \t\r"
        lexer.whitespace_split = True
        raw = list(lexer)
    except ValueError:
        # ssh inside a quoted string (bash -c '... ssh h "sudo x"'): the rest
        # holds the closing quote of the outer string. Split on blanks.
        raw = [t.strip("'\"") for t in re.findall(r"[;&|()<>`\n]+|[^\s;&|()<>`]+", text)]
    out = []
    for tok in raw:
        if tok and set(tok) <= OPERATORS:
            out.extend(tok)
        else:
            out.append(tok)
    return out


def _option(value):
    """``-o`` value as (lower-case key, value); OpenSSH accepts ``=`` or
    blanks between them and quotes around the value."""
    parts = re.split(r"\s*=\s*|\s+", value.strip(), maxsplit=1)
    key = parts[0].lower()
    val = parts[1] if len(parts) > 1 else ""
    try:  # ssh_config quoting and a trailing comment
        words = shlex.split(val, comments=True)
    except ValueError:
        words = [val.strip()]
    return key, (words[0] if words else "")


def _parse_opts(args, i, opts):
    """Parse ssh options from ``args[i]`` on; return the next index."""
    while i < len(args):
        a = args[i]
        if a == "--":
            return i + 1
        if not a.startswith("-") or a == "-":
            return i
        j = 1
        while j < len(a):  # bundled flags such as -tt, -oUser=x, -lroot
            c = a[j]
            if c in VALUE_OPTS:
                value = a[j + 1:]
                if not value and i + 1 < len(args):
                    i += 1
                    value = args[i]
                opts.append((c, value))
                break
            opts.append((c, None))
            j += 1
        i += 1
    return i


def parse_ssh(args):
    """(options in command-line order, destination or None).

    The destination's place among the options is marked ``("@", None)``:
    OpenSSH also reads options after it.
    """
    opts = []
    i = _parse_opts(args, 0, opts)
    if i >= len(args) or not args[i] or set(args[i]) <= OPERATORS:
        return opts, None
    dest = args[i]
    opts.append(("@", None))
    _parse_opts(args, i + 1, opts)
    return opts, dest


def _dest_user(dest):
    m = re.match(r"^ssh://(.+)@[^@/]*(?:/|$)", dest)
    if m:
        return m.group(1).split(";")[0]
    if dest.startswith("ssh://") or "@" not in dest:
        return None
    return dest.rsplit("@", 1)[0]  # OpenSSH splits at the last @


def resolve_user(opts, dest, runner=subprocess.run):
    """The user ssh would log in as; None when it cannot be resolved.

    The first of ``-l``, ``-o User`` and the destination's ``user@`` wins, in
    command-line order, as in ssh. Without one the user's own configuration
    decides (``ssh -G -- <host>``), but only when the command passes no
    option outside ``NEUTRAL_FLAGS``/``NEUTRAL_OPTS`` (``-F``, ``-p``, ``-J``,
    ``-o HostName`` ...): those can change which configuration applies, a
    ``Match exec`` with ``%p`` included. The command's options are never handed to
    ``ssh -G``, where a ``Match exec`` in them would run.
    """
    for flag, value in opts:
        if flag == "l" and value:
            return value
        if flag == "o" and value and _option(value)[0] == "user":
            return _option(value)[1]
        if flag == "@" and _dest_user(dest):
            return _dest_user(dest)
    if (any(f == "o" and _option(v or "")[0] not in NEUTRAL_OPTS
            or f != "o" and v is not None and f not in NEUTRAL_FLAGS
            for f, v in opts) or "$" in dest or "`" in dest):
        return None
    try:
        out = runner(["ssh", "-G", "--", dest], capture_output=True, text=True,
                     timeout=5, stdin=subprocess.DEVNULL).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    for line in out.splitlines():
        key, _, value = line.partition(" ")
        if key == "user":
            return value.strip()
    return None


def strip_data_heredocs(command):
    """Drop the bodies of heredocs written by ``cat``, ``tee`` or Python
    (a brief, a script saved to a file), so ``ssh`` and ``sudo`` text inside
    them does not count. Kept are every other heredoc (read by ssh, a shell
    or anything else), one whose writer is piped on, and an unquoted body
    with a ``$(...)`` or backtick substitution."""
    lines = command.split("\n")
    out = []
    i = 0
    while i < len(lines):
        line = lines[i]
        out.append(line)
        i += 1
        code = re.sub(r"(?:^|(?<=[\s;&|(]))#.*$", "", line)  # drop a comment
        for m in HEREDOC.finditer(code):
            head = re.split(r"&&|\|\||[;|&(]", code[:m.start()])[-1].split()
            while head and ASSIGNMENT.fullmatch(head[0]):
                head.pop(0)
            if head[:2] == ["uv", "run"]:
                del head[:2]
            piped = "|" in code[m.end():]
            data = bool(head) and bool(DATA_WRITER.fullmatch(head[0].rsplit("/", 1)[-1])) and not piped
            body = []
            while i < len(lines):
                end = lines[i].lstrip("\t") if m.group(1) else lines[i]
                body.append(lines[i])
                i += 1
                if end == m.group(3):
                    break
            if data and not m.group(2) and re.search(r"\$\(|`", "\n".join(body)):
                data = False  # an unquoted body runs its substitutions
            out.extend(body[-1:] if data else body)
    return "\n".join(out)


def blocked_reason(command, runner=subprocess.run):
    """Why ``command`` would combine sudo with a non-root ssh login, or None."""
    if not SUDO.search(command):
        return None
    command = command.replace("\\\n", " ")  # line continuations
    command = strip_data_heredocs(command)
    if not SUDO.search(command):
        return None
    for m in ssh_calls(command):
        opts, dest = parse_ssh(_tokens(command[m.end():]))
        if not dest:
            continue
        if {f for f, _ in opts} & {"G", "V", "O"}:
            continue  # prints configuration or controls a master: no login
        user = resolve_user(opts, dest, runner)
        if user != "root":
            return (f"`ssh {dest}` logs in as {user or 'an unresolved user'} "
                    "and the command runs sudo")
    return None


def _command(tool_input):
    cmd = tool_input.get("command") or tool_input.get("cmd") or ""
    if isinstance(cmd, list):
        cmd = " ".join(shlex.quote(c) for c in cmd)
    return cmd if isinstance(cmd, str) else ""


def hook_main(stdin=sys.stdin, runner=subprocess.run):
    try:
        data = json.load(stdin)
    except ValueError:
        return 0
    command = _command(data.get("tool_input") or {})
    reason = blocked_reason(command, runner) if command else None
    if reason:
        print(f"guard-ssh-sudo: blocked ({reason}). On the hosts, SSH only as "
              "root and never a user account plus sudo: every failed sudo "
              "mails the owner. Use `ssh root@<host> ...` (for another "
              "account: `ssh root@<host> 'sudo -u <user> ...'` or "
              "`runuser -u <user> -- ...`); a non-root login that really "
              "needs no sudo goes in a tool call of its own.", file=sys.stderr)
        return 2
    return 0
