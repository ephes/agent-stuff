#!/usr/bin/env python3
"""Check that README.md lists every skill directory of this repository.

Every `<agent>/skills/<name>/SKILL.md` must appear twice in README.md: in a
row of the "Skill inventory" table that names it (backticked, second column)
for that agent (the Agent column names it, e.g. `Codex, Claude` for `codex/`
and `claude/`, or the Purpose column declares the shared copy with
"one copy under `<agent>/skills/`" or "one shared copy under ..."), and as `<name>/` under `<agent>/skills/` in the
"Repo structure" tree. A tree entry
under some `skills/` block without a `SKILL.md` behind it is reported too.
Stdlib only; run from anywhere.
"""
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]


def section(text, heading):
    """The lines of the `## heading` section (up to the next `## `)."""
    lines = text.splitlines()
    try:
        start = lines.index(f"## {heading}") + 1
    except ValueError:
        return None
    end = next((i for i in range(start, len(lines)) if lines[i].startswith("## ")), len(lines))
    return lines[start:end]


AGENT_LABELS = {"codex": "Codex", "claude": "Claude", "pi": "Pi"}


def table_rows(lines):
    """(agents, names, purpose) per markdown table row: Agent column labels,
    backticked names of the Skill column, the rest of the row as text."""
    rows = []
    for line in lines:
        cells = line.split("|")
        if len(cells) >= 4 and line.lstrip().startswith("|"):
            agents = {a.strip() for a in cells[1].split(",")}
            rows.append((agents, set(re.findall(r"`([^`]+)`", cells[2])), "|".join(cells[3:])))
    return rows


def listed_for(rows, agent, name):
    """Whether a row lists skill `name` for the directory of `agent`."""
    label = AGENT_LABELS.get(agent, agent)
    shared = re.compile(rf"\bone (shared )?copy under `{re.escape(agent)}/skills/`", re.IGNORECASE)
    return any(name in names and (label in agents or shared.search(purpose))
               for agents, names, purpose in rows)


def tree_dirs(lines):
    """Directory paths (`a/b/`) of the first fenced block, built from indentation."""
    try:
        start = next(i for i, line in enumerate(lines) if line.startswith("```")) + 1
    except StopIteration:
        return set()
    stack, dirs = [], set()
    for line in lines[start:]:
        if line.startswith("```"):
            break
        token = line.split()[0] if line.split() else ""
        if not token or token.startswith("#"):
            continue
        indent = len(line) - len(line.lstrip(" "))
        while stack and stack[-1][0] >= indent:
            stack.pop()
        if token.endswith("/"):
            path = "".join(name for _, name in stack) + token
            stack.append((indent, token))
            dirs.add(path)
    return dirs


def problems(root):
    readme = root / "README.md"
    if not readme.is_file():
        return ["README.md not found"]
    text = readme.read_text(encoding="utf-8")
    inventory = section(text, "Skill inventory")
    structure = section(text, "Repo structure")
    out = []
    if inventory is None:
        out.append("README.md: no '## Skill inventory' section")
    if structure is None:
        out.append("README.md: no '## Repo structure' section")
    if out:
        return out
    rows = table_rows(inventory)
    dirs = tree_dirs(structure)
    # The tree's root line is `agent-stuff/`; strip it so paths are repo-relative.
    rel = {d.split("/", 1)[1] for d in dirs if "/" in d.rstrip("/")}
    skills = sorted(p.parent.relative_to(root) for p in root.glob("*/skills/*/SKILL.md"))
    if not skills:
        out.append("no */skills/*/SKILL.md files found")
    for skill in skills:
        if not listed_for(rows, skill.parts[0], skill.name):
            out.append(f"{skill}: missing from the README skill inventory table "
                       f"(no row for {AGENT_LABELS.get(skill.parts[0], skill.parts[0])})")
        if f"{skill.as_posix()}/" not in rel:
            out.append(f"{skill}: missing from the README repo structure tree")
    present = {f"{s.as_posix()}/" for s in skills}
    for path in sorted(rel):
        parts = path.rstrip("/").split("/")
        if len(parts) == 3 and parts[1] == "skills" and path not in present:
            out.append(f"{path}: listed in the README repo structure tree but has no SKILL.md")
    return out


def main():
    found = problems(ROOT)
    for problem in found:
        print(problem, file=sys.stderr)
    print(f"skill inventory: {len(found)} problems")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
