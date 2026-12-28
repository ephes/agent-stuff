"""Cross-round record for one implementation slice.

A single review can only report what this round found. Whether the loop is
converging is a question about the rounds together: are required findings going
down, or has the same one now survived two repair attempts? The driver is
supposed to answer that, but it is exactly the state a fresh context or a
compacted session no longer has - and an agent that cannot see the previous
rounds tends to run one more.

So each completed round appends one summary-safe line here, keyed by slice, and
the harness reads them back to decide whether another round is still worth
running. Only counts, paths, and fingerprints are stored: no finding text, no
repository content.

Two more kinds of line share the file. A round record may carry
`continue_after`, the reason its caller gave for running a round beyond
ROUND_GATE_LIMIT (checked against the rounds and verdicts before the round
runs, `reason_problem`). A line with `"kind": "verdicts"` is not a round: it records
the caller's judgement (accepted or rejected) of findings of an earlier round.
Round lines carry no `kind`, so every older ledger still reads unchanged.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import sys
import time

CONVERGED = "converged"
PROGRESS = "progress"
ESCALATE = "escalate"

# A finding that survives this many consecutive rounds is not being fixed by
# another round of the same conversation.
REPEAT_ROUND_LIMIT = 3
# Rounds in a row that fail to reduce the required-finding count.
STALL_ROUND_LIMIT = 2
# Round 3 needs a new repair or an accepted behaviour finding from round 2.
# Round 4 and later keep the stricter continuation rule.
ROUND_GATE_LIMIT = 2

VERDICTS_KIND = "verdicts"
VERDICTS = ("accepted", "rejected")
_FINGERPRINT = re.compile(r"[0-9a-f]{12}")

_UNSAFE = re.compile(r"[^A-Za-z0-9._-]+")
_NOISE = re.compile(r"[^a-z]+")


def slug(slice_id):
    """Filename for a caller-chosen slice id, collision-safe for odd input."""
    cleaned = _UNSAFE.sub("-", slice_id).strip("-.")[:64]
    digest = hashlib.sha1(slice_id.encode("utf-8")).hexdigest()[:8]
    return f"{cleaned or 'slice'}-{digest}.jsonl"


def path_for(ledger_dir, slice_id):
    return os.path.join(ledger_dir, slug(slice_id))


def fingerprint(item):
    """Identify a finding across rounds.

    Line numbers move as repairs land, so the fingerprint keeps the severity and
    path and reduces the message to its letters: the same complaint after the
    code shifted still matches.

    It does not survive a genuine rewording - a reviewer that restates the same
    objection in new words produces a new fingerprint, and the survivor rule
    misses it. The count-stall rule is the backstop for that case, which is why
    both exist.
    """
    message = _NOISE.sub(" ", (item.get("message") or "").lower()).strip()
    basis = "|".join((
        item.get("severity") or "",
        item.get("path") or "",
        message[:160],
    ))
    return hashlib.sha1(basis.encode("utf-8")).hexdigest()[:12]


def summarize(items):
    """Per-severity counts plus fingerprints, without any finding text."""
    counts = {"Critical": 0, "Warning": 0, "Suggestion": 0}
    findings = []
    for item in items:
        severity = item.get("severity")
        if severity in counts:
            counts[severity] += 1
        findings.append({
            "severity": severity,
            "path": item.get("path"),
            "fingerprint": fingerprint(item),
        })
    return counts, findings


def required_count(round_record):
    counts = round_record.get("counts") or {}
    return int(counts.get("Critical", 0)) + int(counts.get("Warning", 0))


def _clean_counts(record):
    """Coerce a record's counts to integers, dropping anything unusable.

    The ledger is written by this harness, but it is a plain file on disk that
    anything can corrupt. A count of `"many"` must not reach `assess` and turn a
    review that already completed into a crash.
    """
    counts = record.get("counts")
    cleaned = {}
    if isinstance(counts, dict):
        for key in ("Critical", "Warning", "Suggestion"):
            value = counts.get(key, 0)
            cleaned[key] = value if isinstance(value, int) and not isinstance(
                value, bool) else 0
    else:
        cleaned = {"Critical": 0, "Warning": 0, "Suggestion": 0}
    record["counts"] = cleaned
    findings = record.get("findings")
    record["findings"] = [f for f in findings if isinstance(f, dict)] \
        if isinstance(findings, list) else []
    return record


def read_rounds(path):
    """Every usable round for a slice, oldest first.

    A damaged, foreign, or undecodable line is skipped rather than fatal: a
    ledger is an aid to the decision, and losing it must never block or crash a
    review that already ran. Undecodable bytes are replaced rather than raised,
    so one bad byte cannot hide the rounds after it.
    """
    rounds = []
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    record = json.loads(line)
                except ValueError:
                    continue
                if _is_round(record):
                    rounds.append(_clean_counts(record))
    except OSError:
        return []
    return rounds


def _is_round(record):
    """Round lines carry no `kind`; verdict lines (and any later kind) are not
    rounds and must not be counted as one."""
    return isinstance(record, dict) and "kind" not in record


def append_round(path, record):
    """Append one round under an exclusive lock.

    Independent reviews of the same slice may run at once, and a torn line
    would be dropped by the reader above - quietly losing the very history the
    stop rules depend on.
    """
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    line = json.dumps(record, sort_keys=True) + "\n"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        os.write(fd, line.encode("utf-8"))
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def append_and_read(path, record):
    """Append this round and read the slice back under one exclusive lock.

    Reading after releasing the lock lets a concurrent review of the same slice
    append in between, which would number this round wrongly and attach the
    other run's convergence status to this result.
    """
    return _locked(path, lambda rounds: record)


def _locked(path, build):
    """Under the exclusive lock: read the slice's rounds, let `build` turn them
    into the line to append (None appends nothing), append it, and return the
    rounds as they stand afterwards."""
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        raw = _read_all(fd)
        rounds = _decode(raw)
        record = build(rounds)
        if record is not None:
            line = json.dumps(record, sort_keys=True) + "\n"
            if raw and not raw.endswith(b"\n"):
                # A torn last write: end it first, or this line would be glued
                # to it and both would be unreadable.
                line = "\n" + line
            _append_all_or_nothing(fd, line.encode("utf-8"), len(raw))
            if _is_round(record):
                rounds.append(_clean_counts(json.loads(json.dumps(record))))
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)
    return rounds


def _append_all_or_nothing(fd, data, size):
    """Append the whole line or leave the file as it was. A short or failed
    write (a filling disk) is cut back to `size`, the length read under the
    same lock, and raises OSError: the caller reports the record as not
    written, and no part of it is left for a reader to count."""
    try:
        written = os.write(fd, data)
        if written != len(data):
            raise OSError(f"short ledger write ({written} of {len(data)} bytes)")
    except BaseException:
        try:
            os.ftruncate(fd, size)
        except OSError:
            pass
        raise


def _read_all(fd):
    os.lseek(fd, 0, os.SEEK_SET)
    raw = b""
    while True:
        chunk = os.read(fd, 65536)
        if not chunk:
            break
        raw += chunk
    return raw


def _decode(raw):
    rounds = []
    for line in raw.decode("utf-8", errors="replace").split("\n"):
        line = line.strip()
        if not line:
            continue
        try:
            parsed = json.loads(line)
        except ValueError:
            continue
        if _is_round(parsed):
            rounds.append(_clean_counts(parsed))
    return rounds


def record_for(*, result, model, effort, run_dir, baseline_ref=None,
               baseline_commit=None, now=None, continue_after=None):
    counts, findings = summarize(result.items)
    record = {
        "at": round(now if now is not None else time.time(), 3),
        "state": result.state,
        "model": model,
        "effort": effort,
        "counts": counts,
        "findings": findings,
        "duration_s": round(result.ended_at - result.started_at, 3),
        "baseline_ref": baseline_ref,
        "baseline_commit": baseline_commit,
        "scoped": bool(result.skipped_files or result.truncations
                       or result.redactions),
        "run_dir": run_dir,
    }
    if continue_after:
        record["continue_after"] = continue_after
    return record


# The re-reviews the rules require whatever the findings were: after a rebase
# or a red gate (coordination/rules/common.md, "Review rounds"), and the B-class
# pre-action check of a changed plan (cross-agent-review-cycle), whose bar does
# does not rise with the round number. A reason that starts with one of these needs no
# finding of the previous round.
PROCEDURAL_REASONS = ("rebase delta", "red gate repair", "pre-action check")
REQUIRED_SEVERITIES = ("Critical", "Warning")
_FINDING_NUMBER = re.compile(r"#(\d+)(?:\s*-\s*#?(\d+))?")
# Reviewers add the place to the path in some rounds: `a.py:12`, `a.py:12-20, 31`.
_PATH_LINES = re.compile(r":\d+(?:-\d+)?(?:,\s*:?\d+(?:-\d+)?)*$")
_FINDING_FINGERPRINT = re.compile(r"(?<![0-9a-f])[0-9a-f]{12}(?![0-9a-f])")
# A range in a reason names at most this many findings.
_MAX_RANGE = 50


def named_findings(reason, findings):
    """The 1-based numbers of the previous round's findings a reason names:
    `#N`, a range `#N-M` or `#N-#M`, or a 12-character fingerprint. A bare
    number ("round 3") names nothing."""
    numbers = set()
    for match in _FINDING_NUMBER.finditer(reason):
        first = int(match.group(1))
        last = int(match.group(2) or first)
        if first <= last and last - first + 1 <= _MAX_RANGE:
            numbers.update(range(first, last + 1))
    for match in _FINDING_FINGERPRINT.finditer(reason):
        matches = [n for n, f in enumerate(findings, 1)
                   if f.get("fingerprint") == match.group(0)]
        if len(matches) == 1:  # an ambiguous fingerprint needs #N, as for verdicts
            numbers.update(matches)
    return sorted(n for n in numbers if 1 <= n <= len(findings))


def _latest_verdicts(verdict_records, round_no):
    """The latest recorded judgement for each finding of the round."""
    latest = {}
    for record in verdict_records:
        if (not isinstance(record, dict) or type(record.get("round")) is not int
                or record["round"] != round_no):
            continue
        entries = record.get("verdicts")
        if not isinstance(entries, list):
            continue  # a damaged line judges nothing
        for entry in entries:
            finding = entry.get("finding") if isinstance(entry, dict) else None
            if (type(finding) is int and entry.get("verdict") in VERDICTS):
                latest[entry["finding"]] = entry["verdict"]
    return latest


def _file_of(finding):
    path = finding.get("path")
    return _PATH_LINES.sub("", path.strip()) if isinstance(path, str) else ""


def _survived(finding, earlier_rounds):
    """A Warning "survived a repair" when an earlier round already raised a
    Critical or Warning on the same file. Fingerprints rarely match across
    rounds (reviewers reword), the path without its line numbers does."""
    path = _file_of(finding)
    return bool(path) and any(
        _file_of(f) == path and f.get("severity") in REQUIRED_SEVERITIES
        for r in earlier_rounds for f in r.get("findings") or ())


def eligible_findings(rounds, verdict_records=()):
    """{number: why} for the latest round's findings that allow another round."""
    if not rounds:
        return {}
    latest = rounds[-1].get("findings") or []
    verdicts = _latest_verdicts(verdict_records, len(rounds))
    opening_third = len(rounds) == ROUND_GATE_LIMIT
    eligible = {}
    for number, finding in enumerate(latest, 1):
        severity = finding.get("severity")
        verdict = verdicts.get(number)
        if opening_third:
            if severity in REQUIRED_SEVERITIES and verdict == "accepted":
                eligible[number] = f"accepted {severity}"
        elif verdict == "rejected":
            continue
        elif severity == "Critical":
            eligible[number] = "Critical"
        elif severity == "Warning" and _survived(finding, rounds[:-1]):
            eligible[number] = "Warning that survived a repair"
    return eligible


def _missed_critical_repair(rounds, verdict_records):
    """Find the Critical behind the latest scoped round or its scoped retries."""
    scoped_index = len(rounds) - 1
    if scoped_index < 1 or rounds[scoped_index].get("scoped") is not True:
        return False
    while scoped_index > 1:
        reason = rounds[scoped_index].get("continue_after")
        previous = rounds[scoped_index - 1]
        if (not isinstance(reason, str) or not reason.casefold().startswith("coverage retry:")
                or previous.get("scoped") is not True):
            break
        scoped_index -= 1
    verdicts = _latest_verdicts(verdict_records, scoped_index)
    findings = rounds[scoped_index - 1].get("findings") or []
    return any(f.get("severity") == "Critical" and verdicts.get(n) != "rejected"
               for n, f in enumerate(findings, 1))


def reason_problem(rounds, continue_after, verdict_records=()):
    """None when `continue_after` meets the rule, else what is wrong with it.

    The ledger verifies severity, verdicts and whether a previous round was
    scoped. The author describes the new repair or actual coverage gap.
    """
    folded = continue_after.casefold()
    if folded.startswith(PROCEDURAL_REASONS):
        return None
    reason_kind, _, detail = folded.partition(":")
    if detail.strip() and rounds:
        if reason_kind == "new repair" and len(rounds) == ROUND_GATE_LIMIT:
            return None
        if reason_kind == "coverage retry":
            if _missed_critical_repair(rounds, verdict_records):
                return None
            return "a coverage retry needs a scoped review of a prior Critical repair"
    findings = rounds[-1].get("findings") or [] if rounds else []
    named = named_findings(continue_after, findings)
    eligible = eligible_findings(rounds, verdict_records)
    if any(n in eligible for n in named):
        return None
    listed = ", ".join(f"#{n} ({why})" for n, why in sorted(eligible.items()))
    if not named:
        problem = ("it names no finding of round "
                   f"{len(rounds)} (write #N as the harness printed it, or the "
                   "finding's fingerprint)")
    elif len(rounds) == ROUND_GATE_LIMIT:
        problem = (f"{', '.join(f'#{n}' for n in named)} of round {len(rounds)} "
                   "is not a Critical or Warning recorded as accepted")
    else:
        problem = (f"{', '.join(f'#{n}' for n in named)} of round "
                   f"{len(rounds)} is not a Critical, or a Warning that "
                   "survived a repair, or it is recorded as rejected")
    return problem + (f"; eligible: {listed}" if listed else
                      f"; round {len(rounds)} has no finding that allows "
                      "another round")


def round_gate(rounds, continue_after=None, *, prog, slice_id,
               verdict_records=()):
    """None when the next round of the slice may run, else why it may not.

    Rounds 1 to ROUND_GATE_LIMIT always may. A later one runs only with a
    reason the ledger bears out (`reason_problem`); the harness cannot judge
    the finding itself, it checks the claim and records it.
    """
    if len(rounds) < ROUND_GATE_LIMIT:
        return None
    if continue_after:
        problem = reason_problem(rounds, continue_after, verdict_records)
        if problem is None:
            return None
        refusal = (f"slice {slice_id!r}: --continue-after {continue_after!r} does not "
                   f"allow round {len(rounds) + 1}: {problem}.")
    else:
        refusal = (f"slice {slice_id!r} already has {len(rounds)} recorded review rounds; "
                   f"round {len(rounds) + 1} is refused.")
    if len(rounds) == ROUND_GATE_LIMIT:
        advice = (
            'Round 3 needs --continue-after "#N: <normal-use trigger>" and '
            'an accepted Critical or Warning from round 2 (record with '
            '--verdicts accepted:N), or --continue-after "new repair: <new behaviour>". '
        )
    else:
        advice = (
            'Round 4 or later needs --continue-after "#N: <one line>" naming '
            'an accepted Critical or a behaviour finding that survived a '
            'repair. Raise effort and simplify the design first. '
        )
    return (
        f"{refusal} Nothing ran ({prog}). {advice}"
        "To retry an unverified Critical repair after a scoped round use "
        '--continue-after "coverage retry: <gap>". For a required re-review use '
        '--continue-after "rebase delta" or "red gate repair", or '
        '"pre-action check" for a changed B-class plan. Otherwise the loop '
        "ends here: give each behaviour repair made after the last round a "
        "regression test that fails without it, run the static checks and the "
        "affected tests, merge, and report after which round and why the loop "
        "ended. Do not park the slice and do not ask the owner."
    )


def _verdict_ids(ident):
    """The ids of `<n>-<m>` as numbers; any other id unchanged."""
    match = re.fullmatch(r"([0-9]{1,4})\s*-\s*([0-9]{1,4})", ident)
    if not match:
        return [ident]
    first, last = int(match[1]), int(match[2])
    if not 1 <= first <= last:
        raise ValueError(
            f"bad range {ident!r}: expected <first>-<last>, counting up from 1")
    return [str(number) for number in range(first, last + 1)]


def parse_verdicts(specs):
    """`accepted:1-8,rejected:9` or `accepted:1,3,5-7` (one or more specs)
    -> {id: verdict}.

    An id is a finding's 1-based number in its round (as the harness prints it),
    a range of such numbers, or the finding's 12-character fingerprint from the
    ledger. An id without a verdict takes the one before it in the same spec.
    Raises ValueError.
    """
    pairs = {}
    for spec in specs:
        verdict = None
        for token in spec.split(","):
            token = token.strip()
            if not token:
                continue
            head, sep, ident = token.partition(":")
            if sep:
                verdict = head.strip().lower()
            else:
                ident = head
            ident = ident.strip()
            if verdict not in VERDICTS or not ident:
                raise ValueError(
                    f"bad verdict {token!r}: expected accepted:<id> or "
                    "rejected:<id>, the id being a finding number, a range "
                    "such as 1-8 or a fingerprint; more ids may follow, as in "
                    "accepted:1,3,5-7,rejected:2")
            for one in _verdict_ids(ident):
                if pairs.get(one, verdict) != verdict:
                    raise ValueError(
                        f"finding {one} is both accepted and rejected")
                pairs[one] = verdict
    if not pairs:
        raise ValueError("no verdicts given")
    return pairs


def _verdicts_record(rounds, pairs, round_no, now, source):
    if not rounds:
        raise ValueError("the slice has no recorded round to judge")
    if round_no is None:
        round_no = len(rounds)
    if not 1 <= round_no <= len(rounds):
        raise ValueError(
            f"round {round_no} is not recorded; the slice has {len(rounds)}")
    findings = rounds[round_no - 1]["findings"]
    chosen = {}
    for ident, verdict in pairs.items():
        if _FINGERPRINT.fullmatch(ident):
            matches = [n for n, f in enumerate(findings, 1)
                       if f.get("fingerprint") == ident]
            if not matches:
                raise ValueError(
                    f"round {round_no} has no finding with fingerprint {ident}")
            if len(matches) > 1:
                raise ValueError(
                    f"fingerprint {ident} matches findings "
                    f"{', '.join(map(str, matches))} of round {round_no}; "
                    "use the printed finding number")
            number = matches[0]
        elif ident.isdigit():
            number = int(ident)
            if not 1 <= number <= len(findings):
                raise ValueError(
                    f"round {round_no} has no finding {number} (it has "
                    f"{len(findings)})")
        else:
            raise ValueError(
                f"bad finding id {ident!r}: a number, a range such as 1-8 "
                "or a 12-character fingerprint")
        if chosen.get(number, verdict) != verdict:
            raise ValueError(f"finding {number} is both accepted and rejected")
        chosen[number] = verdict
    entries = []
    for number in sorted(chosen):
        finding = findings[number - 1]
        entries.append({
            "finding": number,
            "fingerprint": finding.get("fingerprint"),
            "severity": finding.get("severity"),
            "path": finding.get("path"),
            "verdict": chosen[number],
        })
    return {
        "kind": VERDICTS_KIND,
        "at": round(now if now is not None else time.time(), 3),
        "round": round_no,
        "source": source,
        "verdicts": entries,
    }


def append_verdicts(path, pairs, *, round_no=None, now=None, source=None):
    """Record verdicts on findings of one round (the latest by default).

    The round is resolved and the line appended under the same lock as rounds,
    so "the latest round" cannot move underneath. Returns the record written.
    Raises ValueError when the round or a finding does not exist; nothing is
    written then.
    """
    written = {}

    def build(rounds):
        written["record"] = _verdicts_record(rounds, pairs, round_no, now,
                                             source)
        return written["record"]

    _locked(path, build)
    return written["record"]


def read_verdicts(path):
    """Every verdict line of a slice, oldest first. A later line for the same
    finding supersedes an earlier one."""
    return read_ledger(path)[1]


def read_ledger(path):
    """(rounds, verdict lines) of a slice from one read of the file, so the
    round gate never judges rounds and verdicts of two different moments."""
    rounds, verdicts = [], []
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            # Shared lock: never a line a writer is still appending (or
            # about to cut back after a short write).
            fcntl.flock(fh.fileno(), fcntl.LOCK_SH)
            try:
                lines = fh.readlines()
            finally:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
    except OSError:
        return [], []
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if _is_round(record):
            rounds.append(_clean_counts(record))
        elif isinstance(record, dict) and record.get("kind") == VERDICTS_KIND:
            verdicts.append(record)
    return rounds, verdicts


def add_gate_arguments(parser):
    """The round gate's and the verdicts' flags, the same in every harness
    that enforces the gate."""
    parser.add_argument(
        "--continue-after", type=_reason, metavar="REASON",
        help="with --slice-id: reason for round 3 or later. Round 3 needs "
             "an accepted Critical or Warning (#N or fingerprint, verdict "
             "recorded) or \"new repair: <new behaviour>\". Round 4 or later "
             "needs an accepted Critical or a Warning that survived a repair. "
             "\"coverage retry: <gap>\" repeats a scoped review of a Critical repair. "
             "\"rebase delta\", \"red gate repair\" and \"pre-action check\" "
             "(a changed B-class plan) need no finding")
    parser.add_argument(
        "--verdicts", action="append", default=[], metavar="SPEC",
        help="with --slice-id: before this round, record the verdicts on the "
             "previous round's findings, e.g. accepted:1-3,rejected:4 "
             "(repeatable; same as the `verdict` subcommand)")


def _reason(value):
    import argparse

    value = " ".join(value.split())
    if not value:
        raise argparse.ArgumentTypeError("must name a finding or a reason")
    if len(value) > 300:
        raise argparse.ArgumentTypeError("keep it to one line (300 characters)")
    return value


GATE_VERDICTS = "verdicts"
GATE_REFUSED = "round_gate"


def before_round(ledger_dir, slice_id, *, continue_after, verdicts, prog):
    """Record the caller's verdicts on the latest round, then apply the round
    gate. Returns None when the round may run, else (kind, message, round):
    GATE_VERDICTS when the verdicts could not be recorded, GATE_REFUSED when
    the gate refuses the round. Called before anything is prepared, so a
    refused round costs nothing."""
    path = path_for(ledger_dir, slice_id)
    try:
        if verdicts:
            append_verdicts(path, verdicts, source=prog)
    except (OSError, ValueError) as exc:
        return GATE_VERDICTS, f"--verdicts: {exc}", None
    rounds, verdict_records = read_ledger(path)
    refusal = round_gate(rounds, continue_after, prog=prog, slice_id=slice_id,
                         verdict_records=verdict_records)
    if refusal is None:
        return None
    return GATE_REFUSED, refusal, len(rounds) + 1


def verdicts_main(argv, *, prog, default_ledger_dir):
    """`<harness> verdict --slice-id ID accepted:1,rejected:2`: record the
    caller's verdicts in the shared ledger. Exit 0 on success, 2 otherwise."""
    import argparse

    p = argparse.ArgumentParser(
        prog=f"{prog} verdict",
        description="Record whether each finding of a review round was "
                    "accepted or rejected, in the slice's shared ledger.")
    p.add_argument("--slice-id", required=True)
    p.add_argument("--ledger-dir", default=default_ledger_dir)
    p.add_argument("--round", type=int, dest="round_no",
                   help="the round judged (default: the latest recorded)")
    p.add_argument("verdicts", nargs="+", metavar="VERDICT",
                   help="accepted:<id> or rejected:<id>, comma-separated or "
                        "repeated; <id> is the finding number the harness "
                        "printed (#1, #2, ...), a range such as 1-8 or its "
                        "ledger fingerprint; more ids may follow, as in "
                        "accepted:1,3,5-7")
    try:
        args = p.parse_args(argv)
    except SystemExit as exc:
        return 0 if exc.code == 0 else 2
    path = path_for(args.ledger_dir, args.slice_id)
    try:
        record = append_verdicts(path, parse_verdicts(args.verdicts),
                                 round_no=args.round_no, source=prog)
    except (ValueError, OSError) as exc:
        print(f"{prog} verdict: {exc}", file=sys.stderr)
        return 2
    accepted = sum(1 for v in record["verdicts"] if v["verdict"] == "accepted")
    print(f"VERDICTS: round {record['round']} of slice {args.slice_id}: "
          f"{accepted} accepted, {len(record['verdicts']) - accepted} rejected "
          f"(ledger {path})")
    return 0


def assess(rounds):
    """Decide whether another fix/re-review round is still worth running.

    Returns (status, reason). `escalate` means the patches are not
    converging: when another round is due, raise effort and simplify the design
    first. It never means the findings are resolved, and whether another round
    is due is the driver's call (cross-agent-review-cycle, Review Until
    Diminishing Returns).
    """
    if not rounds:
        return PROGRESS, "no recorded rounds for this slice"

    latest = rounds[-1]
    required = required_count(latest)
    counts = latest.get("counts") or {}
    suggestions = int(counts.get("Suggestion", 0))
    round_no = len(rounds)

    if required == 0 and suggestions == 0:
        return CONVERGED, f"round {round_no} left no findings"

    repeated = _repeated_fingerprint(rounds)
    if repeated:
        return ESCALATE, (
            f"a {repeated['severity']} finding on {repeated['path']} has now "
            f"survived {repeated['rounds']} consecutive rounds; raise effort and "
            "simplify the design instead of patching it again"
        )

    if required == 0:
        return CONVERGED, (
            f"round {round_no} left {suggestions} Suggestion(s) and no "
            "Critical or Warning; make the proportionality decision and stop"
        )

    stalled = _stalled_rounds(rounds)
    if stalled >= STALL_ROUND_LIMIT:
        history = ", ".join(str(required_count(r)) for r in rounds[-(stalled + 1):])
        return ESCALATE, (
            f"the Critical/Warning count has not decreased across {stalled} "
            f"consecutive rounds ({history}); before another round, raise "
            "effort and simplify the design"
        )

    return PROGRESS, (
        f"round {round_no} left {required} Critical/Warning finding(s); "
        "repair them, and re-review the delta only after a behaviour finding"
    )


def _repeated_fingerprint(rounds):
    """The first required finding present in the last REPEAT_ROUND_LIMIT rounds."""
    if len(rounds) < REPEAT_ROUND_LIMIT:
        return None
    window = rounds[-REPEAT_ROUND_LIMIT:]
    seen = None
    for finding in window[-1].get("findings") or []:
        if finding.get("severity") not in ("Critical", "Warning"):
            continue
        mark = finding.get("fingerprint")
        if all(any(other.get("fingerprint") == mark
                   for other in (r.get("findings") or []))
               for r in window[:-1]):
            seen = {
                "severity": finding.get("severity"),
                "path": finding.get("path"),
                "rounds": REPEAT_ROUND_LIMIT,
            }
            break
    return seen


def _stalled_rounds(rounds):
    """How many consecutive latest rounds failed to reduce required findings."""
    stalled = 0
    for older, newer in zip(reversed(rounds[:-1]), reversed(rounds)):
        if required_count(newer) < required_count(older):
            break
        stalled += 1
    return stalled
