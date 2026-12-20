"""Build the one `codex exec` command the harness runs.

Every flag here is part of the review boundary, and each was checked against
the installed Codex (0.158.0) rather than assumed:

- `default_permissions` selects a named permission profile. The reviewer works
  in a throwaway copy of the repository (see `claude_review_loop.workspace`):
  the directory holding the copy, a scratch home and a scratch temporary
  directory is writable, the harness-owned review root with the bundle is
  readable, and so is the source repository's object store, which the copy
  borrows its history from. Beyond that only platform paths (`:minimal`:
  on Linux `/usr`, `/etc`, `/lib`, ...) and the toolchain that exists on this
  machine are readable, so tests can run: the prefixes `/opt/homebrew`,
  `/usr/local`, ..., plus, on Linux and outside those, the Codex install
  the harness runs, the `uv` on PATH and the target of a symlinked
  `/etc/resolv.conf` (see `toolchain_paths`). The user's home - the source
  worktree, other projects, `~/.ssh`, `~/.codex` - and the temporary
  directories stay unreadable: on macOS `/tmp`, `/private/tmp` and
  `/private/var/folders` are denied explicitly, on Linux `:minimal` never
  admits `/tmp` (see `denied_read_paths`). On macOS a more specific entry
  wins over a broader `deny`, which is what lets a run directory inside a
  temporary directory stay usable. Network is enabled, so a
  test run can fetch its dependencies. One carve-out on macOS: the user's own
  temporary directory (`/private/var/folders/../T`) is writable for names
  starting with `itools_` only, because PyPowSyBl ignores `TMPDIR` and
  `HOME` and creates its scratch directories there (see
  `powsybl_temp_entries`); every other name in it stays denied.
- The reviewer's commands see `HOME` and `TMPDIR` pointed into that scratch
  space: the real home is unreadable, and git refuses to run when it cannot
  read `~/.gitconfig`.
- `approval_policy="never"` is a `-c` override of the `exec` invocation.
  The global `codex -a never exec` stopped reaching `exec` with Codex
  0.176.0 (checked 2026-12-11 against a dummy-key session record): the
  session ran `on-request`, or `untrusted` together with the untrusted
  project below, `codex exec` rejected every approval request ("approval
  request failed") and the reviewer could not run a single command. The
  override gives `never` on 0.172.0 and 0.176.0 alike.
- `--ignore-user-config` drops the user's MCP servers, hooks, plugins and
  approval settings. It does not drop account-bound app tools, subagents or
  image generation, so those are disabled one by one below; the canary in
  `tests/test_canary.py` lists the tools the reviewer actually had.
- `code_mode_host` stays enabled: `gpt-6.2-sol` reaches its shell only through
  the code-mode `exec` tool, and a review without it could not read anything.
- `unbounded_connection_retries` is disabled so a capacity failure ends the
  turn instead of retrying forever inside the deadline.
- The copy is declared an untrusted project for this one invocation. Codex
  persists `trust_level = "trusted"` for the working directory into
  `$CODEX_HOME/config.toml` whenever a run may write there and the directory
  is not already declared - with `--ignore-user-config` it never is, so every
  review used to leave an entry for its throwaway copy in the user's config.
  An explicit level in the session's own configuration stops the write
  (checked against Codex 0.160.0; a dotted `projects."<path>".trust_level`
  override does not, only a `projects` table does). Untrusted rather than
  trusted, because a trusted project loads the reviewed repository's own
  `.codex/config.toml` - its MCP servers, hooks and exec policies - which is
  repository data under review, never configuration for the reviewer.
- `--cyber-access-program` is passed only when the caller asked for one. It is
  a per-turn `codex exec` flag (Codex 0.163.0), not a `-c` key. A Daybreak
  program also sets `-c daybreak=true` and runs on the one Daybreak-capable
  model in `PROGRAM_MODELS`: `gpt-6.2-sol` cannot serve Daybreak ("Daybreak
  is unavailable for model gpt-6.2-sol"), so a Daybreak program always runs
  with its model and nothing else.
"""
import json
import os
import re
import shutil
import sys

REVIEW_MODEL = "gpt-6.3-astra"
#: The oldest GPT generation any review may run on (owner, 2026-11-18: no
#: model below 6.2). Checked on top of the single-model pin, so a future edit
#: of `REVIEW_MODEL` back to an older id fails the suite and every run.
MIN_GPT_VERSION = (6, 2)
_GPT_VERSION_RE = re.compile(r"(?i)^gpt-(\d+)(?:\.(\d+))?(?![\d.])")
REVIEW_EFFORT = "high"
#: The efforts a caller may ask for. The audit pins every turn to the one asked
#: for, so a run at medium is proven medium exactly as the default is proven high.
REVIEW_EFFORTS = ("medium", "high")
PROFILE_NAME = "codex_review_loop"
#: The only approval policy a review runs under: a command the sandbox
#: refuses fails back to the model instead of asking a human who is not
#: there. `codex exec` rejects every approval request outright, so under any
#: other policy each command the reviewer runs is refused and the "verdict"
#: says only that it could not look. The audit (`audit.judge`) requires every
#: turn of the session record to show this policy.
APPROVAL_POLICY = "never"

#: The values of `codex exec --cyber-access-program`. Without the flag the
#: server applies its default, which the session record reports as "standard".
ACCESS_PROGRAMS = ("standard", "daybreak_blue", "daybreak_red")
#: The Daybreak model and the setting that turns Daybreak on. OpenAI retires
#: the Daybreak model aliases on 2026-12-18 and asks headless runs for a
#: concrete Daybreak-capable model id together with `-c daybreak=true`.
#: Checked live on 2026-12-15 (Codex 0.177.4, the owner's account): the
#: catalogue marks every newer model, `gpt-6.2-sol` included,
#: "unavailable_for_model" for Daybreak, and `gpt-6.2-sol` with
#: `-c daybreak=true` fails; the newest Daybreak-capable id is the one below,
#: whose session record then names it with `cyber_access_program`
#: "daybreak_blue". The same model runs under "standard" without Daybreak, so
#: the model no longer proves the program: `audit.judge` pins the program on
#: every turn of a Daybreak run. It is older than the GPT-6.2 floor and runs
#: only under a Daybreak program (owner brief 2026-12-15: the newest
#: Daybreak-capable model when 6.2 has none; see `check_floor`).
DAYBREAK_MODEL = "gpt-6-sol"
DAYBREAK_CONFIG = "daybreak=true"
#: The one model each Daybreak program runs on. No model serves Daybreak Red
#: for this account: the Daybreak model under `daybreak_red` is refused
#: ("The selected model requires a different Daybreak access program").
PROGRAM_MODELS = {
    "daybreak_blue": DAYBREAK_MODEL,
    "daybreak_red": DAYBREAK_MODEL,
}
#: Every model the harness can run, each only under its own access program.
REVIEW_MODELS = tuple(dict.fromkeys((REVIEW_MODEL, *PROGRAM_MODELS.values())))


def gpt_version(model):
    """`(major, minor)` of a numbered GPT id such as `gpt-6.2-sol`, else
    None (unnumbered ids such as `codex-auto-review` carry no generation)."""
    m = _GPT_VERSION_RE.match(str(model))
    if m is None:
        return None
    return int(m.group(1)), int(m.group(2) or 0)


def below_floor(model):
    """True for a numbered GPT id older than `MIN_GPT_VERSION`."""
    version = gpt_version(model)
    return version is not None and version < MIN_GPT_VERSION


def floor_exempt(model, access_program):
    """True only for the Daybreak model under a Daybreak program: the one
    exception to the GPT-6.2 floor, because no newer model serves Daybreak."""
    return (access_program in PROGRAM_MODELS
            and PROGRAM_MODELS[access_program] == model)


def check_floor(model, access_program=None):
    """Raise ValueError for a model below the GPT-6.2 floor, unless it is
    the Daybreak model running under its Daybreak program."""
    if below_floor(model) and not floor_exempt(model, access_program):
        floor = ".".join(map(str, MIN_GPT_VERSION))
        raise ValueError(f"model {model!r} is older than GPT-{floor}; no "
                         f"review runs on a model below {floor}")


def model_for(access_program):
    """The only model a review under `access_program` may run on: the
    program's Daybreak model, or `gpt-6.3-astra` for none or `standard`."""
    if access_program is not None and access_program not in ACCESS_PROGRAMS:
        raise ValueError(f"access program {access_program!r} is not one of "
                         f"{ACCESS_PROGRAMS}")
    model = PROGRAM_MODELS.get(access_program, REVIEW_MODEL)
    check_floor(model, access_program)
    return model

#: Features the reviewer must not have. Each one either reaches beyond the
#: repository copy (apps, browser, computer use, plugins, web), delegates the
#: review (multi_agent), or has no place in a review (image generation, goals,
#: memories).
DISABLED_FEATURES = (
    "apps", "browser_use", "browser_use_external", "computer_use", "goals",
    "hooks", "image_generation", "in_app_browser", "memories", "multi_agent",
    "plugins", "plugin_sharing", "realtime_conversation", "remote_plugin",
    "skill_mcp_dependency_install", "skill_search", "sleep_tool", "tool_suggest",
    "unbounded_connection_retries", "view_image", "workspace_dependencies",
    "worktrees",
)

#: Paths denied even though `:minimal` would admit them. Temporary directories
#: are where other tools leave scratch files, and on macOS `:minimal` admits
#: them.
DENIED_READ_PATHS = ("/tmp", "/private/tmp", "/private/var/folders")


def denied_read_paths(platform=None):
    """`DENIED_READ_PATHS` on macOS, nothing elsewhere. On Linux `:minimal`
    does not admit `/tmp` - the sandbox mounts an empty one holding only the
    granted paths - and a `deny` there would only do harm: Codex 0.162.1
    drops a `read` entry beneath a denied path (a `write` entry survives), so
    the review root and the source's object store under a `/tmp` run
    directory became unreadable."""
    platform = sys.platform if platform is None else platform
    return DENIED_READ_PATHS if platform == "darwin" else ()

#: Toolchain prefixes made readable when they exist, so the reviewer can run
#: git, the project's test runner and its package manager. They hold installed
#: software, not user data; `:minimal` alone admits none of them.
TOOLCHAIN_READ_PATHS = ("/opt/homebrew", "/usr/local", "/nix",
                        "/Library/Developer/CommandLineTools")

#: The manifest of Codex's self-contained install layout (`bin/codex`,
#: `codex-path/rg`, `codex-resources/bwrap`), as mise and the release archive
#: lay it out under `~/.local/share/mise/installs/codex/<version>`.
CODEX_PACKAGE_MANIFEST = "codex-package.json"
#: Tools the reviewer runs by name that may be installed as a lone binary in
#: the user's home (`~/.local/bin/uv`). Only that file is granted, never its
#: directory, and only when it is no symlink: the sandbox mounts a resolved
#: path, so a link's PATH entry would stay missing and granting its target
#: would not make the name run.
TOOL_BINARIES = ("uv",)
RESOLV_CONF = "/etc/resolv.conf"


def _covered(path, prefixes):
    return any(os.path.commonpath((prefix, path)) == prefix
               for prefix in prefixes)


def codex_install_path(codex_bin, *, home="~"):
    """What must be readable for Codex to run inside its own sandbox: on
    Linux, bubblewrap re-executes the Codex binary in there, so an
    unreadable binary fails every command. The install root when the binary
    sits in Codex's package layout - unless that root is the home directory
    or holds it - otherwise only the binary itself."""
    real = os.path.realpath(codex_bin)
    root = os.path.dirname(os.path.dirname(real))
    home = os.path.realpath(os.path.expanduser(home))
    if (os.path.isfile(os.path.join(root, CODEX_PACKAGE_MANIFEST))
            and not _covered(home, [root])):
        return root
    return real


def toolchain_paths(codex_bin, *, which=shutil.which, isdir=os.path.isdir,
                    resolv_conf=RESOLV_CONF, platform=None):
    """The readable toolchain: the prefixes that exist, then, off macOS,
    what lies outside them and is needed to run - the Codex install, the
    tool binaries on PATH, and the file a symlinked `/etc/resolv.conf`
    points to (systemd-resolved keeps it under `/run`, which `:minimal`
    does not admit, and without it no name resolves). Every entry is a
    resolved path; nothing is granted because it shares a directory with
    one. On macOS the prefixes alone are what the canary verified."""
    platform = sys.platform if platform is None else platform
    paths = [os.path.realpath(p) for p in TOOLCHAIN_READ_PATHS if isdir(p)]
    if platform == "darwin":
        return paths
    extra = [codex_install_path(codex_bin)]
    for name in TOOL_BINARIES:
        found = which(name)
        if found and os.path.realpath(found) == os.path.abspath(found):
            extra.append(os.path.abspath(found))
    if os.path.islink(resolv_conf):
        target = os.path.realpath(resolv_conf)
        if os.path.isfile(target):
            extra.append(target)
    for path in extra:
        if not _covered(path, paths):
            paths.append(path)
    return paths


def toml_string(value):
    """A TOML basic string. JSON string escapes are a subset TOML accepts."""
    return json.dumps(value, ensure_ascii=True)


#: The name prefix PowSyBl gives its scratch directories (`itools_common_...`).
#: PyPowSyBl is a GraalVM native image: it takes `java.io.tmpdir` from
#: `confstr(_CS_DARWIN_USER_TEMP_DIR)` and `user.home` from the password
#: database, so neither `TMPDIR` nor a scratch `~/.itools/config.yml` moves
#: those directories into the copy. Without a grant, `pypowsybl.network.load`
#: fails with "Operation not permitted" inside the sandbox.
POWSYBL_TMP_PREFIX = "itools_"
_CS_DARWIN_USER_TEMP_DIR = 65537
#: Characters the temporary directory's path may contain to appear in a
#: generated glob; anything else could be a glob metacharacter, so the
#: carve-out is dropped (fail closed).
_GLOB_SAFE = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"
                 "0123456789._-/")
_DETECT = object()


def darwin_user_temp_dir():
    """The real path of this user's macOS temporary directory
    (`/private/var/folders/../T`), or None elsewhere or when unknown."""
    if not sys.platform.startswith("darwin"):
        return None
    try:
        path = os.confstr(_CS_DARWIN_USER_TEMP_DIR)
    except (OSError, ValueError):
        return None
    return os.path.realpath(path) if path else None


def inside(path, directory):
    """Whether the real path of `path` is `directory` or lies below it."""
    rel = os.path.relpath(os.path.realpath(path), directory)
    return rel != os.pardir and not rel.startswith(os.pardir + os.sep)


def powsybl_temp_entries(temp_dir, granted=()):
    """Let the reviewer create PowSyBl's `itools_*` directories in
    `temp_dir` and nothing else there.

    Codex accepts globs only for `deny` and grants `write` only to a whole
    path, so `temp_dir` is made writable and every other name in it is denied
    again: one glob per prefix position (`[!i]*`, `i[!t]*`, ...,
    `itools[!_]*`) and the bare prefixes `i` .. `itools`, each with its
    subtree. Other tools' files in `temp_dir` stay unreadable and
    unwritable; the reviewer can list their names, and can reach other
    `itools_*` directories, which only PowSyBl creates.

    No carve-out when a path in `granted` lies inside `temp_dir` (a
    `--run-dir` made with a plain `mktemp -d`): a deny glob beats a more
    specific grant, and everything under a writable `temp_dir` that no glob
    covers would be open, so the run directory's own files and a source
    worktree beside it would have to be carved out name by name - which
    overflows the macOS sandbox compiler ("too many levels of backtracking")
    for any realistic path. The profile then stays as it was: `temp_dir`
    denied, PyPowSyBl unable to load."""
    if (not temp_dir or not os.path.isabs(temp_dir)
            or not set(temp_dir) <= _GLOB_SAFE
            or any(inside(path, temp_dir) for path in granted)):
        return []
    entries = [(temp_dir, "write")]
    prefix = POWSYBL_TMP_PREFIX
    for i, char in enumerate(prefix):
        stem = f"{temp_dir}/{prefix[:i]}"
        globs = [f"{stem}[!{char}]*"] + ([stem] if i else [])
        for glob in globs:
            entries += [(glob, "deny"), (glob + "/**", "deny")]
    return entries


def filesystem_profile(*, review_root, workspace_root, source_objects,
                       codex_bin, toolchain=None, platform=None,
                       user_temp=_DETECT):
    """`user_temp` is the macOS per-user temporary directory that receives
    the PowSyBl carve-out; detected by default (on macOS only), None for no
    carve-out."""
    if toolchain is None:
        toolchain = toolchain_paths(codex_bin, platform=platform)
    if user_temp is _DETECT:
        user_temp = (darwin_user_temp_dir()
                     if (platform or sys.platform) == "darwin" else None)
    entries = [(":minimal", "read")]
    entries += [(path, "deny") for path in denied_read_paths(platform)]
    entries += powsybl_temp_entries(
        user_temp, granted=[review_root, source_objects, workspace_root])
    entries += [(os.path.realpath(path), "read") for path in toolchain]
    entries.append((os.path.realpath(review_root), "read"))
    entries.append((os.path.realpath(source_objects), "read"))
    entries.append((os.path.realpath(workspace_root), "write"))
    body = ",".join(f"{toml_string(k)}={toml_string(v)}" for k, v in entries)
    return "{" + body + "}"


def project_trust(path):
    """The `-c` override that declares `path` an untrusted project, so Codex
    neither loads its project configuration nor persists trust for it."""
    key = toml_string(os.path.realpath(path))
    return f'projects={{{key}={{trust_level="untrusted"}}}}'


def codex_cmd(*, codex_bin, review_root, copy, schema_path, last_message_path,
              instruction, effort=REVIEW_EFFORT, model=None,
              access_program=None, toolchain=None, platform=None,
              user_temp=_DETECT):
    """`copy` is the prepared `workspace.ReviewCopy`; the reviewer starts in
    its worktree. `model` defaults to the one `access_program` requires and
    must equal it."""
    if effort not in REVIEW_EFFORTS:
        raise ValueError(f"effort {effort!r} is not one of {REVIEW_EFFORTS}")
    required = model_for(access_program)
    if model is None:
        model = required
    check_floor(model, access_program)
    if model != required:
        raise ValueError(f"model {model!r} cannot run under access program "
                         f"{access_program!r}; it requires {required!r}")
    profile = filesystem_profile(
        review_root=review_root, workspace_root=copy.root,
        source_objects=copy.source_objects, codex_bin=codex_bin,
        toolchain=toolchain, platform=platform, user_temp=user_temp)
    cmd = [
        codex_bin, "exec",
        "--ignore-user-config", "--ignore-rules", "--skip-git-repo-check",
        "--json",
        "-C", os.path.realpath(copy.path),
        "-m", model,
        # Inside `exec`, not the global `-a never` (see the module docstring).
        "-c", f"approval_policy={toml_string(APPROVAL_POLICY)}",
        "-c", f"model_reasoning_effort={toml_string(effort)}",
        "-c", f"default_permissions={toml_string(PROFILE_NAME)}",
        "-c", f"permissions.{PROFILE_NAME}.filesystem=" + profile,
        "-c", f"permissions.{PROFILE_NAME}.network.enabled=true",
        "-c", 'web_search="disabled"',
        "-c", "agents.enabled=false",
        # Commands see only the core variables (HOME, PATH, ...), on top of
        # the allowlisted environment the harness already starts Codex with.
        "-c", 'shell_environment_policy.inherit="core"',
        "-c", "shell_environment_policy.set.HOME="
              + toml_string(os.path.realpath(copy.home)),
        "-c", "shell_environment_policy.set.TMPDIR="
              + toml_string(os.path.realpath(copy.tmp)),
        "-c", project_trust(copy.path),
        "-c", "project_doc_max_bytes=0",
        "-c", "skills.include_instructions=false",
        "-c", "include_apps_instructions=false",
        "-c", "include_collaboration_mode_instructions=false",
        "-c", f"developer_instructions={toml_string(instruction)}",
    ]
    if access_program in PROGRAM_MODELS:
        cmd += ["-c", DAYBREAK_CONFIG]
    if access_program is not None:
        cmd += ["--cyber-access-program", access_program]
    for feature in DISABLED_FEATURES:
        cmd += ["--disable", feature]
    # The prompt arrives on stdin: passed as an argument it has silently hung.
    cmd += ["--output-schema", schema_path, "-o", last_message_path, "-"]
    return cmd
