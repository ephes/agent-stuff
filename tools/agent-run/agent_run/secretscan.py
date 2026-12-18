"""Secret check shared by agent-run (bundle objects, rule files) and agent-stuff/coordination.

The value patterns of the review harnesses (claude-review-loop ``redact``) plus the kinds the
coordination plan names on top: age identities, SSH/PEM private keys, Telegram bot tokens and
SOPS ciphertexts. A finding names the kind and the line, never the value.
"""
from __future__ import annotations

import os
import re
import sys
from dataclasses import dataclass

_HARNESS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..",
                        "codex", "skills", "claude-review-loop")
if _HARNESS not in sys.path:
    sys.path.insert(0, os.path.normpath(_HARNESS))
from claude_review_loop import redact as _harness  # noqa: E402  (fails loudly when missing)

PRIVATE_KEY_BEGIN = re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY[A-Z0-9 ]*-----")
PEM_BODY = re.compile(r"[A-Za-z0-9+/]+={0,2}")
EXTRA_PATTERNS = (
    ("age-key", re.compile(r"(?<![A-Za-z0-9_])AGE-SECRET-KEY-1[0-9A-Z]{20,}")),
    ("private-key", PRIVATE_KEY_BEGIN),
    ("telegram-bot-token", re.compile(r"(?<![A-Za-z0-9_:])\d{6,12}:[A-Za-z0-9_-]{35}(?![A-Za-z0-9_-])")),
    ("sops-ciphertext", re.compile(r"ENC\[[A-Z0-9_]+,data:[A-Za-z0-9+/=]+,iv:")),
)
MAX_LINE = 100_000  # longer "lines" (minified or binary data) are scanned in pieces


@dataclass(frozen=True)
class Finding:
    where: str
    line: int
    kind: str

    def __str__(self):
        return f"{self.where}:{self.line}: {self.kind}"


def scan_text(text, where="<text>", *, line_numbers=None):
    """Report one finding per line and kind, restricted to ascending line_numbers if given."""
    found = []
    in_key = False
    selected = iter(line_numbers) if line_numbers is not None else None
    next_line = next(selected, None) if selected is not None else None
    for no, line in enumerate(text.split("\n"), 1):
        if selected is not None and next_line is None:
            break
        check = selected is None or no == next_line
        use_key_context = True
        if selected is not None:
            # Only a standalone PEM header supplies context for later selected lines.
            content = line.strip()
            use_key_context = in_key and bool(PEM_BODY.fullmatch(content))
            if PRIVATE_KEY_BEGIN.fullmatch(content):
                in_key = True
            elif in_key and content and not (use_key_context or content.startswith(("Proc-Type:", "DEK-Info:"))):
                in_key = False
            if not check:
                continue
            next_line = next(selected, None)
        # overlapping pieces, so a value on a piece boundary is still seen whole
        pieces = [line[i:i + MAX_LINE + 512] for i in range(0, len(line), MAX_LINE)] or [""]
        kinds = []
        for piece in pieces:
            _, changed, next_in_key = _harness._redact_key_line(piece, in_key and use_key_context)
            if selected is None:
                in_key = next_in_key
            for kind, pattern in EXTRA_PATTERNS:
                if kind not in kinds and pattern.search(piece):
                    kinds.append(kind)
            if changed and "private-key" not in kinds:
                kinds.append("private-key")
            if not kinds and _harness._redact_values(piece)[1]:
                kinds.append("token")
        found.extend(Finding(where, no, kind) for kind in kinds)
    return found


def scan_bytes(data, where="<blob>", *, line_numbers=None):
    """Scan raw bytes (text or binary): ASCII secrets inside binary data are found too."""
    return scan_text(data.decode("utf-8", errors="replace"), where, line_numbers=line_numbers)


def is_secret_path(path):
    return _harness.is_secret_path(path)


def scan_paths(paths):
    """Scan files; a secret-looking file name is a finding of its own."""
    found = []
    for path in paths:
        if is_secret_path(path):
            found.append(Finding(path, 0, "secret-file-name"))
        with open(path, "rb") as fh:
            found.extend(scan_bytes(fh.read(), path))
    return found


def main(argv=None):
    """``check-secrets [paths...]``: exit 1 and list findings (kind and line, no values)."""
    argv = sys.argv[1:] if argv is None else argv
    paths = []
    for arg in argv:
        if os.path.isdir(arg):
            for root, dirs, files in os.walk(arg):
                dirs[:] = sorted(d for d in dirs if d not in {".git", "__pycache__"})
                paths.extend(os.path.join(root, f) for f in sorted(files) if not f.endswith(".pyc"))
        else:
            paths.append(arg)
    findings = scan_paths(paths)
    for f in findings:
        print(f, file=sys.stderr)
    return 1 if findings else 0
