"""Unified-diff parsing, file risk scoring, and chunking for wide PRs.

All three forges deliver the same artifact — a raw git-style unified diff —
so this module is the single parser everything downstream codes against.
No forge imports, no graph/embedding dependency: chunking groups by
directory proximity plus risk instead of call-graph connectivity.
"""
from __future__ import annotations

import fnmatch
import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from pathlib import PurePosixPath

# Per-chunk token budget used when no caller supplies one. Named so config and
# the orchestrator can share this single literal instead of restating it;
# PRXREF_CHUNK_TOKEN_BUDGET overrides it.
DEFAULT_TOKEN_BUDGET: int = 25_000

# Cap on files placed in one review chunk, for the same shared-literal reason
# as the budget above; PRXREF_CHUNK_MAX_FILES overrides it. The max_chunks
# overflow branch may exceed the cap rather than drop a file from review.
DEFAULT_MAX_FILES_PER_CHUNK: int = 5

# Context lines kept around each change when a chunk's diff is re-rendered
# for the worker prompt; PRXREF_CHUNK_CONTEXT_LINES overrides it. The forge's
# diff is the only source of context: this trims what was received, never
# adds what it did not.
DEFAULT_CONTEXT_LINES: int = 3

# Where a finding sits relative to the ticket the PR is meant to implement.
# Orthogonal to severity: scope never feeds dedup, the error cap, the verdict
# or the fail-on exit. "unknown" is both the no-ticket state and the answer
# for anything the model returned that is not exactly one of these words.
SCOPE_IN, SCOPE_OUT, SCOPE_UNKNOWN = "in", "out", "unknown"
SCOPES: tuple[str, ...] = (SCOPE_IN, SCOPE_OUT, SCOPE_UNKNOWN)

# prxref's lowest severity tier (misleading naming, a TODO without context, a
# nit). Before #221 it was spelled ``outofscope``, which read as "not part of
# the change"; that is what ticket scope ``out`` says, so the tier was renamed.
# The old spelling is still read wherever a severity comes in (a model
# answer, a stored run) and means this tier.
SEVERITY_MINOR = "minor"
LEGACY_MINOR_SEVERITY = "outofscope"


def canonical_severity(raw: object) -> str:
    """``raw`` stripped and lowercased, with the pre-#221 ``outofscope`` read as ``minor``.

    Anything else, valid or not, passes through for the caller to judge.
    """
    value = raw.strip().lower() if isinstance(raw, str) else ""
    return SEVERITY_MINOR if value == LEGACY_MINOR_SEVERITY else value


def normalize_scope(raw: object) -> str:
    """Map a model-supplied ``scope`` value onto :data:`SCOPES`.

    Only a string that is exactly ``"in"``, ``"out"`` or ``"unknown"`` after
    ``strip().casefold()`` keeps its meaning; everything else (``None``, a
    bool, ``"In scope"``, ``"yes"``) is ``"unknown"``. There is deliberately
    no synonym table: a lenient mapping would turn a malformed answer into a
    confident ``in`` or ``out``.
    """
    if not isinstance(raw, str):
        return SCOPE_UNKNOWN
    value = raw.strip().casefold()
    return value if value in SCOPES else SCOPE_UNKNOWN


# Longest ``rule`` label a finding may carry, counted after whitespace is
# collapsed. A longer value is dropped, never truncated: a clipped label could
# merge two different rules into one group.
RULE_MAX_CHARS: int = 120

# A rule label reaches posted comments and terminal output, so a label holding
# one of these is dropped: control (Cc), surrogate (Cs) and private-use (Co)
# code points, and the bidi embedding, override and isolate controls that can
# reorder the text around them. Every other format character stays, because
# ZWNJ and ZWJ are part of ordinary Persian, Urdu and emoji labels.
_RULE_DROPPED_CATEGORIES = frozenset({"Cc", "Cs", "Co"})
_RULE_BIDI_CONTROLS = frozenset(chr(c) for c in (*range(0x202A, 0x202F), *range(0x2066, 0x206A)))


def _rule_char_dropped(ch: str) -> bool:
    return ch in _RULE_BIDI_CONTROLS or unicodedata.category(ch) in _RULE_DROPPED_CATEGORIES


def normalize_rule(raw: object) -> str | None:
    """Map a model-supplied ``rule`` value onto a short label, or ``None``.

    Only a string survives. Every whitespace run, newlines included, collapses
    to one space and the ends are stripped. ``None`` is returned for anything
    else: a non-string (``None``, a number, a bool, a list), a value that is
    empty after collapsing, one longer than :data:`RULE_MAX_CHARS`, or one
    that still holds a character of Unicode category ``Cc`` (control), ``Cs``
    (surrogate) or ``Co`` (private use), or a bidi embedding, override or
    isolate control (U+202A to U+202E, U+2066 to U+2069). Every other
    character is kept, including the zero-width non-joiner (U+200C) and
    joiner (U+200D) that Persian, Urdu and emoji labels need. Case is kept as
    given; a grouping key casefolds it itself. Never raises.
    """
    if not isinstance(raw, str):
        return None
    value = " ".join(raw.split())
    if not value or len(value) > RULE_MAX_CHARS or any(_rule_char_dropped(ch) for ch in value):
        return None
    return value


@dataclass
class Finding:
    """One review finding, the unit every downstream seat shares.

    ``line`` semantics: 1-based new-file line number after
    ``quality.apply_line_align`` snapping; 0 means file-level.
    ``drop_reason`` is set by quality passes instead of the finding being
    silently discarded, so run records can explain every drop.
    ``scope`` is one of :data:`SCOPES`: where the finding sits relative to
    the ticket the PR implements, ``unknown`` whenever no ticket is active.
    ``rule`` is the rule or standard the reviewer applied, as normalized by
    :func:`normalize_rule`; ``None`` whenever the prompt did not ask for one
    or the answer was not usable. ``locations`` is set only on the
    representative of a group that :func:`prxref.quality.apply_rule_grouping`
    folded (the ``(file, line)`` of every location its ``Also at:`` paragraph
    lists, in the same order), on the best finding
    :func:`prxref.quality.apply_rule_cap` kept for a rule (every location it
    folded in, across files, sorted), or on the finding
    :func:`prxref.quality.apply_root_cause_fold` kept for a root cause (the
    same, sorted), and is ``()`` on every other finding.
    It is not part of any identity or dedup key. ``suggestion`` is replacement
    text for the new-file lines ``line`` through ``suggestion_end_line``
    (``0`` means ``line`` alone), lines joined by newlines, ``""`` deleting
    them; it is ``None`` unless suggestions are on and the suggestion passed
    validation, so a non-``None`` value is safe to render. Neither is part of
    any identity or dedup key. The new fields trail the old ones, so every
    positional construction keeps working.

    ``previous_thread`` is set by the orchestrator's previously-raised note
    (issue #73): on a finding that survived both thread gates but matches a
    resolved or outdated thread, it carries the sentence ``"Previously
    raised in <url or 'thread by <author> at <path>:<line>'>; still present
    at <file>:<line>."`` and renders as a suffix on the posted inline body
    and the summary bullet. ``None`` on every other finding; not part of any
    identity or dedup key.

    ``anchor_unverified`` is set by :func:`prxref.quality.apply_anchor_snap`
    (issue #74) on a MODEL finding whose quoted evidence could not anchor it:
    no snippet parseable while it sits file-level, a snippet the head file
    does not hold, or an ambiguous multi-match. Its confidence is
    left unchanged. ``False`` on every other finding
    (a deterministic check's anchor is its own evidence, so its findings are
    never stamped); it changes no posting behaviour and is not part of any
    identity or dedup key.

    ``id``, ``anchor_block`` and ``id_reused_from`` are the stable-id
    fields (issue #71), stamped by
    :func:`prxref.stable_ids.apply_stable_ids` and ``None`` on every
    finding of a run with stable ids off. ``id`` is the finding's
    content-derived identity (``<file>#<rule or norule>#<12-hex claim
    hash>``), stable across reworded titles and anchor drift;
    ``anchor_block`` is the smallest enclosing name at the anchor (a
    ``symbol:``/``yaml:``/``manifest:`` string), metadata the id
    deliberately excludes; ``id_reused_from`` says where a reused id
    came from (``run``, ``verdict`` or ``thread``), ``None`` when the id
    was freshly computed and matched nothing. A finding whose id a
    loaded verdict store holds refuted is dropped as ``refuted in
    earlier run (<id>)``.

    ``agreement`` and ``passes_ok`` are the stability-mode fields (issue
    #143, ``PRXREF_STABILITY_PASSES`` above 1): how many passes raised the
    finding and how many passes of its chunk did not fail. Both are ``0`` on
    every finding of a run with the mode off, and neither is part of any
    identity or dedup key or of ``repr``.

    ``diff_line`` (issue #221) is where the finding's line sits in the PR's
    own diff, one of :data:`DIFF_LINES`, stamped by :func:`stamp_diff_lines`
    once a review is done: ``added`` for a ``+`` line (every line of a file
    the PR creates is one), ``context`` for an unchanged line shown inside a
    hunk, ``file`` for a file-level finding on a file the diff touches, and
    ``outside`` for anything else. It is ``""`` until stamped. It is derived
    from the diff alone, unlike ``scope`` (the ticket) and the ``minor``
    severity (the minor tier), and it is not part of any identity, dedup key,
    equality or ``repr``.
    """

    file: str
    line: int
    severity: str
    confidence: float
    title: str
    body: str
    drop_reason: str | None = None
    scope: str = SCOPE_UNKNOWN
    rule: str | None = None
    locations: tuple[tuple[str, int], ...] = ()
    suggestion: str | None = None
    suggestion_end_line: int = 0
    previous_thread: str | None = None
    anchor_unverified: bool = False
    id: str | None = None
    anchor_block: str | None = None
    id_reused_from: str | None = None
    agreement: int = field(default=0, repr=False)
    passes_ok: int = field(default=0, repr=False)
    diff_line: str = field(default="", repr=False, compare=False)


@dataclass
class DiffLine:
    """One line of a hunk body."""

    kind: str  # "+" | "-" | " "
    text: str
    old_line: int | None = None
    new_line: int | None = None


@dataclass
class Hunk:
    """One @@ hunk with resolved old/new line numbering."""

    old_start: int
    old_count: int
    new_start: int
    new_count: int
    lines: list[DiffLine] = field(default_factory=list)


@dataclass
class FileDiff:
    """One file's parsed diff: identity, status, and hunks."""

    path: str
    old_path: str | None
    new_path: str | None
    status: str = "modified"  # added | modified | removed | renamed | copied
    is_binary: bool = False
    hunks: list[Hunk] = field(default_factory=list)

    @property
    def lines_added(self) -> int:
        return sum(1 for h in self.hunks for ln in h.lines if ln.kind == "+")

    @property
    def lines_removed(self) -> int:
        return sum(1 for h in self.hunks for ln in h.lines if ln.kind == "-")

    @property
    def added_lines(self) -> set[int]:
        """New-file line numbers of every ``+`` line across all hunks."""
        return {
            ln.new_line
            for h in self.hunks
            for ln in h.lines
            if ln.kind == "+" and ln.new_line is not None
        }


# Bitbucket Server / Data Center spells its diff prefixes ``src://`` and
# ``dst://`` where git uses ``a/`` and ``b/``. Both spellings have to be
# understood in two places -- the ``diff --git`` header and the ``---``/``+++``
# operands -- or Server paths keep the prefix and every reported location reads
# ``dst://pkg/mod.py`` instead of ``pkg/mod.py``.
_DIFF_GIT_RES = (
    re.compile(r'^diff --git a/(.*?) b/(.*)$'),
    re.compile(r'^diff --git src://(.*?) dst://(.*)$'),
)
_PATH_PREFIXES = ("a/", "b/", "src://", "dst://")
_HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
_RENAME_FROM_RE = re.compile(r"^rename from (.+)$")
_RENAME_TO_RE = re.compile(r"^rename to (.+)$")


def _match_diff_git(line: str) -> re.Match | None:
    """Match a ``diff --git`` header in either the git or Bitbucket Server form."""
    for pattern in _DIFF_GIT_RES:
        m = pattern.match(line)
        if m:
            return m
    return None


def _clean_path(raw: str) -> str | None:
    """Normalize a ``---``/``+++`` path operand: strip quotes, timestamps,
    and the a//b/ or src:////dst:// prefix; map /dev/null to None."""
    rest = raw.split("\t")[0].rstrip("\r")
    if len(rest) >= 2 and rest.startswith('"') and rest.endswith('"'):
        rest = rest[1:-1]
    if rest == "/dev/null":
        return None
    for prefix in _PATH_PREFIXES:
        if rest.startswith(prefix):
            return rest[len(prefix):]
    return rest


def _parse_hunk_body(diff_lines: list[str], i: int, hunk: Hunk) -> int:
    """Consume exactly old_count+new_count body lines starting at index i.

    Counting by the @@ header's own numbers (not by guessing prefixes)
    disambiguates body lines that literally start with ``---``/``+++``/``@@``.
    Returns the index of the first line after the hunk.
    """
    remaining_old, remaining_new = hunk.old_count, hunk.new_count
    old_no, new_no = hunk.old_start, hunk.new_start

    while (remaining_old > 0 or remaining_new > 0) and i < len(diff_lines):
        line = diff_lines[i]
        if line.startswith("\\"):
            i += 1
            continue
        first = line[0] if line else " "
        if first == "+" and remaining_new > 0:
            hunk.lines.append(DiffLine("+", line[1:], new_line=new_no))
            new_no += 1
            remaining_new -= 1
        elif first == "-" and remaining_old > 0:
            hunk.lines.append(DiffLine("-", line[1:], old_line=old_no))
            old_no += 1
            remaining_old -= 1
        else:
            hunk.lines.append(
                DiffLine(" ", line[1:] if first == " " else line,
                         old_line=old_no, new_line=new_no)
            )
            old_no += 1
            new_no += 1
            remaining_old -= 1
            remaining_new -= 1
        i += 1

    while i < len(diff_lines) and diff_lines[i].startswith("\\"):
        i += 1

    return i


def parse_unified_diff(diff: str) -> list[FileDiff]:
    """Parse a raw unified diff into per-file FileDiff records.

    Handles added/deleted/renamed/copied files (via /dev/null operands and git
    extended headers), binary files (marked ``is_binary``, no hunks), and
    hunks whose body lines themselves begin with ``+``/``-``/``@@``.
    Non-git fragments lacking a ``---``/``+++`` header are ignored.
    """
    files: list[FileDiff] = []
    lines = diff.splitlines()

    pending_old: str | None = None
    have_pending_old = False
    cur: FileDiff | None = None
    copy_hint = False
    rename_hint = False
    added_hint = False
    removed_hint = False

    def close_current() -> None:
        nonlocal cur
        if cur is None:
            return
        if copy_hint:
            cur.status = "copied"
        elif rename_hint:
            cur.status = "renamed"
        elif added_hint:
            cur.status = "added"
        elif removed_hint:
            cur.status = "removed"
        elif cur.old_path is None:
            cur.status = "added"
        elif cur.new_path is None:
            cur.status = "removed"
        elif cur.old_path != cur.new_path:
            cur.status = "renamed"
        else:
            cur.status = "modified"
        files.append(cur)
        cur = None

    i = 0
    while i < len(lines):
        line = lines[i]

        if line.startswith("diff --git "):
            close_current()
            m = _match_diff_git(line)
            old = m.group(1) if m else None
            new = m.group(2) if m else None
            cur = FileDiff(path=new or old or "", old_path=old, new_path=new)
            copy_hint = rename_hint = added_hint = removed_hint = False
            i += 1
            continue

        if line.startswith("--- "):
            pending_old = _clean_path(line[4:])
            have_pending_old = True
            i += 1
            continue

        if line.startswith("+++ "):
            new_path = _clean_path(line[4:])
            if cur is None:
                cur = FileDiff(
                    path=new_path or pending_old or "",
                    old_path=pending_old,
                    new_path=new_path,
                )
            else:
                if have_pending_old:
                    cur.old_path = pending_old
                cur.new_path = new_path
                cur.path = new_path or cur.old_path or cur.path
            pending_old = None
            have_pending_old = False
            i += 1
            continue

        m = _HUNK_RE.match(line)
        if m and cur is not None and not cur.is_binary:
            hunk = Hunk(
                old_start=int(m.group(1)),
                old_count=int(m.group(2)) if m.group(2) is not None else 1,
                new_start=int(m.group(3)),
                new_count=int(m.group(4)) if m.group(4) is not None else 1,
            )
            i = _parse_hunk_body(lines, i + 1, hunk)
            cur.hunks.append(hunk)
            continue

        if line.startswith("Binary files ") or line == "GIT binary patch":
            if cur is not None:
                cur.is_binary = True
                cur.hunks = []
            i += 1
            continue

        if line.startswith("rename from ") and cur is not None:
            cur.old_path = line[len("rename from "):]
            rename_hint = True
            i += 1
            continue
        if line.startswith("rename to ") and cur is not None:
            cur.new_path = line[len("rename to "):]
            cur.path = cur.new_path
            rename_hint = True
            i += 1
            continue
        if line.startswith("copy from ") and cur is not None:
            cur.old_path = _clean_path(line[len("copy from "):]) or cur.old_path
            copy_hint = True
            i += 1
            continue
        if line.startswith("copy to ") and cur is not None:
            cleaned = _clean_path(line[len("copy to "):])
            if cleaned:
                cur.new_path = cleaned
                cur.path = cleaned
            copy_hint = True
            i += 1
            continue
        if line.startswith("similarity index ") or line.startswith(
            "dissimilarity index "
        ):
            i += 1
            continue
        if line.startswith("new file mode"):
            added_hint = True
            i += 1
            continue
        if line.startswith("deleted file mode"):
            removed_hint = True
            i += 1
            continue

        i += 1

    close_current()
    return files


# Where a finding's line sits in the PR's own diff (issue #221). Unlike
# ``scope`` (the ticket) and the ``minor`` severity (the model's call),
# this is read from the diff alone, never from the model.
DIFF_LINE_ADDED, DIFF_LINE_CONTEXT, DIFF_LINE_FILE, DIFF_LINE_OUTSIDE = (
    "added", "context", "file", "outside",
)
DIFF_LINES: tuple[str, ...] = (DIFF_LINE_ADDED, DIFF_LINE_CONTEXT, DIFF_LINE_FILE, DIFF_LINE_OUTSIDE)


def diff_line_kind(files: Sequence[FileDiff], path: str, line: int) -> str:
    """Classify new-file ``line`` of ``path`` against the parsed diff ``files``.

    ``added`` when the line is a ``+`` line, ``context`` when it is an
    unchanged line shown inside a hunk, ``file`` when ``line`` is ``0``
    (file-level) and the diff touches ``path``, ``outside`` otherwise
    (a file the diff does not touch, or a line outside every hunk).
    """
    for f in files:
        if f.path != path:
            continue
        if line <= 0:
            return DIFF_LINE_FILE
        for h in f.hunks:
            for ln in h.lines:
                if ln.new_line == line and ln.kind in ("+", " "):
                    return DIFF_LINE_ADDED if ln.kind == "+" else DIFF_LINE_CONTEXT
        return DIFF_LINE_OUTSIDE
    return DIFF_LINE_OUTSIDE


def stamp_diff_lines(findings: Sequence[Finding], files: Sequence[FileDiff]) -> list[Finding]:
    """Return ``findings`` with ``diff_line`` set from ``files`` (issue #221).

    Pure: changes nothing else, keeps order, and returns new objects only for
    the findings whose value changes.
    """
    out: list[Finding] = []
    for f in findings:
        kind = diff_line_kind(files, f.file, f.line)
        if not isinstance(f, Finding) or f.diff_line == kind:
            out.append(f)
        else:
            out.append(replace(f, diff_line=kind))
    return out


def added_lines_by_file(files: list[FileDiff]) -> dict[str, set[int]]:
    """Map each file path to its set of ``+`` new-file line numbers."""
    return {f.path: f.added_lines for f in files if f.added_lines}


FILE_PENALTIES: list[tuple[str, int]] = [
    (r"(\.lock|-lock\.(json|yaml|yml)|\.snap|\.min\.js|\.map)$", -65),
    (r"(^|/)tests?/", -10),
    (r"\.(md|txt|rst|yml|yaml|toml|json|cfg|ini)$", -15),
    (r"__snapshots__/", -50),
    (r"\.(generated|auto)\.", -50),
    (r"\.(idea|vscode)/", -50),
]

# The generated-file half of FILE_PENALTIES (snapshots, minified bundles,
# source maps, ``*.generated.*`` / ``*.auto.*``) as a yes/no test for the
# PR-size advisory rather than a chunking-priority score. The ``.lock`` and
# ``-lock.*`` alternatives are left out on purpose: lockfiles are matched by
# exact basename from the set the caller passes in.
GENERATED_FILE_RE = re.compile(r"(\.snap|\.min\.js|\.map)$|__snapshots__/|\.(generated|auto)\.")


def is_size_ignored(
    path: str,
    *,
    lockfile_basenames: frozenset[str] = frozenset(),
    ignore_globs: Sequence[str] = (),
) -> bool:
    """True when the PR-size advisory must not count ``path``.

    That is a lockfile (its basename is in ``lockfile_basenames``), a
    generated file (:data:`GENERATED_FILE_RE`), or a path matched by one of
    the operator's ``ignore_globs``. The globs are added to the two built-in
    tests, never a replacement for them. Each is matched with
    :func:`fnmatch.fnmatchcase` against the full POSIX path, so the match is
    case-sensitive on every host and ``*`` crosses ``/``: ``dist/*`` also
    matches ``dist/sub/app.js``.
    """
    if PurePosixPath(path).name in lockfile_basenames:
        return True
    if GENERATED_FILE_RE.search(path):
        return True
    return any(fnmatch.fnmatchcase(path, pattern) for pattern in ignore_globs)


def count_size_relevant_changes(
    files: Sequence[FileDiff],
    *,
    lockfile_basenames: frozenset[str] = frozenset(),
    ignore_globs: Sequence[str] = (),
) -> tuple[int, int]:
    """``(changed_lines, changed_files)`` over the files the advisory counts.

    A file :func:`is_size_ignored` rejects leaves both numbers. Each counted
    file adds ``lines_added + lines_removed`` and one file, so a binary file,
    a pure rename or a header-only entry counts as one file and zero lines.
    ``changed_lines`` is therefore a lower bound when a forge omits a file's
    hunks.
    """
    counted = [
        f for f in files
        if not is_size_ignored(
            f.path, lockfile_basenames=lockfile_basenames, ignore_globs=ignore_globs,
        )
    ]
    return sum(f.lines_added + f.lines_removed for f in counted), len(counted)


def score_file(file: FileDiff, churn: int = 0) -> float:
    """Score a changed file by review risk (0-100).

    Weights: lines_changed=70%, churn=30%, then file-type penalties.
    (pr-sentinel split weight across graph impact-radius and caller-count;
    prxref has no graph, so line and churn weight is redistributed.)
    """
    lines = file.lines_added + file.lines_removed
    lines_score = min(lines / 5.0, 100)
    churn_score = min(churn * 2, 100)
    raw = lines_score * 0.70 + churn_score * 0.30

    penalty = 0
    for pattern, pen in FILE_PENALTIES:
        if re.search(pattern, file.path):
            penalty += pen

    return max(0, min(100, raw + penalty))


def _shared_dir_depth(p1: str, p2: str) -> int:
    """Count leading directory components two paths have in common."""
    d1 = PurePosixPath(p1).parts[:-1]
    d2 = PurePosixPath(p2).parts[:-1]
    depth = 0
    for a, b in zip(d1, d2, strict=False):
        if a != b:
            break
        depth += 1
    return depth


def trim_hunk_context(hunk: Hunk, context_lines: int) -> Hunk:
    """Rebuild ``hunk`` keeping at most ``context_lines`` around each change.

    A context line survives iff it lies within ``context_lines`` of a ``+``
    or ``-`` line — the same rule ``git diff -U<n>`` applies — so a short run
    of context between two changes stays whole and a long one is cut back to
    N on each side. ``0`` emits the changed lines only; a hunk with no
    change lines is returned unchanged.

    The result is a new Hunk whose ``old_start``/``new_start`` and counts
    describe the kept lines, so rendering it yields a self-consistent
    unified diff. The input is never mutated: chunking, quality, and line
    alignment all keep working from the full parse.

    Context can only be trimmed, never added — the forge's diff is the only
    source — so a forge that sent -U3 through ``context_lines=3`` renders
    byte-identical.
    """
    radius = max(0, context_lines)
    change_at = [i for i, ln in enumerate(hunk.lines) if ln.kind != " "]
    if not change_at:
        return hunk
    kept = [
        (i, ln)
        for i, ln in enumerate(hunk.lines)
        if ln.kind != " " or any(abs(i - j) <= radius for j in change_at)
    ]
    cut = kept[0][0]
    lines = [ln for _, ln in kept]
    return Hunk(
        old_start=hunk.old_start + sum(
            1 for ln in hunk.lines[:cut] if ln.kind != "+"
        ),
        new_start=hunk.new_start + sum(
            1 for ln in hunk.lines[:cut] if ln.kind != "-"
        ),
        old_count=sum(1 for ln in lines if ln.kind != "+"),
        new_count=sum(1 for ln in lines if ln.kind != "-"),
        lines=lines,
    )


_TOKENS_PER_LINE = 40
_CHARS_PER_TOKEN = 3


def est_tokens(f: FileDiff) -> int:
    """The chunker's token estimate for one file: 40 per changed line, or more for long lines.

    ``max((lines_added + lines_removed) * 40, changed_chars // 3)``. The line
    term covers ordinary code, where a line averages well under 120
    characters, so the character term never wins there and placement is
    unchanged. The character term keeps a file of few, very long lines (a
    minified bundle, a lockfile on one line) from reading as tiny: a 3.5 MB
    one-line-per-module bundle was estimated at 27k tokens (issue #122).
    :func:`plan_chunks` places files by it and :class:`ChunkPlan` reports
    chunk sizes by it, so the reported numbers and the placement can never
    disagree. It runs above a prompt's real token count on purpose.
    """
    changed = [ln for h in f.hunks for ln in h.lines if ln.kind != " "]
    by_lines = len(changed) * _TOKENS_PER_LINE
    by_chars = sum(len(ln.text) for ln in changed) // _CHARS_PER_TOKEN
    return max(by_lines, by_chars)


def split_by_hunk(f: FileDiff, token_budget: int) -> list[FileDiff]:
    """Split one file's diff into pieces whose estimate fits ``token_budget``.

    Hunks stay whole and in order; each piece is a :class:`FileDiff` with the
    original's path, status and rename fields and a consecutive slice of its
    hunks, whose line numbers are untouched, so anchors and per-file passes
    see the same lines as before. A file that already fits, or has a single
    hunk, comes back as ``[f]`` itself. A hunk that alone exceeds the budget
    gets a piece of its own.
    """
    if len(f.hunks) < 2 or est_tokens(f) <= token_budget:
        return [f]
    groups: list[list[Hunk]] = [[]]
    lines = chars = 0
    for h in f.hunks:
        changed = [ln for ln in h.lines if ln.kind != " "]
        h_lines = len(changed)
        h_chars = sum(len(ln.text) for ln in changed)
        est = max(
            (lines + h_lines) * _TOKENS_PER_LINE,
            (chars + h_chars) // _CHARS_PER_TOKEN,
        )
        if groups[-1] and est > token_budget:
            groups.append([])
            lines = chars = 0
        groups[-1].append(h)
        lines += h_lines
        chars += h_chars
    return [
        FileDiff(
            path=f.path, old_path=f.old_path, new_path=f.new_path,
            status=f.status, is_binary=f.is_binary, hunks=group,
        )
        for group in groups
    ]


@dataclass(frozen=True)
class ChunkPlan:
    """The outcome of one :func:`plan_chunks` placement pass.

    ``chunks`` is exactly what :func:`build_chunks` returns. ``chunk_tokens``
    holds each chunk's :func:`est_tokens` total, in chunk order, as the
    placement pass accumulated it. ``overflow_files`` counts the files the
    pass placed through its overflow branch, each path once however many of
    its split pieces overflowed: the chunk count had reached
    ``max_chunks`` and no chunk had room (under ``token_budget`` and under
    ``max_files_per_chunk``), so the file joined the smallest chunk anyway.
    ``token_budget`` is the budget the pass placed against.
    ``overflow_paths`` names those overflow files, each once, in placement
    order (issue #205: the posted summary counts their changed lines).
    """

    chunks: list[list[FileDiff]]
    chunk_tokens: tuple[int, ...]
    overflow_files: int
    token_budget: int
    overflow_paths: tuple[str, ...] = ()

    @property
    def chunks_over_budget(self) -> int:
        """How many chunks' estimates exceed ``token_budget``.

        Overflow placements can push a chunk past it, and so can a single
        file larger than the budget, which opens a chunk of its own even
        below ``max_chunks``.
        """
        return sum(1 for tokens in self.chunk_tokens if tokens > self.token_budget)

    @property
    def largest_chunk_tokens(self) -> int:
        """The largest chunk's estimate; ``0`` when there is no chunk."""
        return max(self.chunk_tokens, default=0)


def _rejoin_pieces(chunk: list[FileDiff], split_paths: set[str]) -> list[FileDiff]:
    """Merge pieces of one split file that landed in the same chunk, hunks in order."""
    out: list[FileDiff] = []
    at: dict[str, int] = {}
    for f in chunk:
        if f.path in split_paths and f.path in at:
            first = out[at[f.path]]
            out[at[f.path]] = FileDiff(
                path=first.path, old_path=first.old_path, new_path=first.new_path,
                status=first.status, is_binary=first.is_binary,
                hunks=[*first.hunks, *f.hunks],
            )
            continue
        if f.path in split_paths:
            at[f.path] = len(out)
        out.append(f)
    return out


def plan_chunks(
    files: list[FileDiff],
    max_chunks: int = 8,
    token_budget: int = DEFAULT_TOKEN_BUDGET,
    churn_by_path: dict[str, int] | None = None,
    max_files_per_chunk: int = DEFAULT_MAX_FILES_PER_CHUNK,
) -> ChunkPlan:
    """Place files into review chunks and report how the placement went.

    The placement is the one :func:`build_chunks` documents; this is the
    function that runs it, and ``build_chunks`` returns this plan's
    ``chunks``. The :class:`ChunkPlan` stats come from the same pass, never
    from a second simulation, so ``overflow_files`` counts the very
    placements that produced ``chunks``. A pass with no non-binary file
    returns an empty plan.

    A file whose estimate exceeds ``token_budget`` and that has more than one
    hunk is first split by hunk (:func:`split_by_hunk`) and its pieces are
    placed like files, all scored as the whole file; a single hunk over the
    budget still goes alone and counts in ``chunks_over_budget``. Pieces of
    one file that share a chunk are merged back into one entry.
    """
    candidates = [f for f in files if not f.is_binary]
    if not candidates:
        return ChunkPlan(chunks=[], chunk_tokens=(), overflow_files=0, token_budget=token_budget)

    churn = churn_by_path or {}
    scored: list[tuple[float, FileDiff]] = []
    split_paths: set[str] = set()
    for f in candidates:
        score = score_file(f, churn.get(f.path, 0))
        pieces = split_by_hunk(f, token_budget)
        if len(pieces) > 1:
            split_paths.add(f.path)
        scored.extend((score, piece) for piece in pieces)
    sorted_files = [
        f for _, f in sorted(scored, key=lambda item: item[0], reverse=True)
    ]

    chunks: list[list[FileDiff]] = []
    chunk_tokens: list[int] = []
    overflow_paths: dict[str, None] = {}

    for f in sorted_files:
        ftokens = est_tokens(f)
        best_chunk = -1
        best_affinity = -1

        for idx, chunk in enumerate(chunks):
            if chunk_tokens[idx] + ftokens > token_budget:
                continue
            if len(chunk) >= max_files_per_chunk:
                continue
            affinity = max(_shared_dir_depth(f.path, cf.path) for cf in chunk)
            if affinity > best_affinity:
                best_affinity = affinity
                best_chunk = idx

        if best_chunk >= 0:
            chunks[best_chunk].append(f)
            chunk_tokens[best_chunk] += ftokens
        elif len(chunks) < max_chunks:
            chunks.append([f])
            chunk_tokens.append(ftokens)
        else:
            smallest = min(range(len(chunks)), key=lambda k: chunk_tokens[k])
            chunks[smallest].append(f)
            chunk_tokens[smallest] += ftokens
            overflow_paths.setdefault(f.path, None)

    if split_paths:
        chunks = [_rejoin_pieces(chunk, split_paths) for chunk in chunks]

    return ChunkPlan(
        chunks=chunks,
        chunk_tokens=tuple(chunk_tokens),
        overflow_files=len(overflow_paths),
        token_budget=token_budget,
        overflow_paths=tuple(overflow_paths),
    )


def build_chunks(
    files: list[FileDiff],
    max_chunks: int = 8,
    token_budget: int = DEFAULT_TOKEN_BUDGET,
    churn_by_path: dict[str, int] | None = None,
    max_files_per_chunk: int = DEFAULT_MAX_FILES_PER_CHUNK,
) -> list[list[FileDiff]]:
    """Group files into review chunks (~token_budget tokens, ≤max_chunks).

    Files are placed risk-first (score_file, descending) into the chunk
    with the highest directory-proximity affinity that still fits the
    budget (by :func:`est_tokens`) and holds fewer than max_files_per_chunk
    files; otherwise a new chunk opens, and once max_chunks is reached
    overflow goes to the smallest chunk. Binary files are skipped — there
    is no reviewable text.

    The file cap shapes placement like the budget does. Once max_chunks is
    reached and every chunk is at the cap, an overflow file joins the
    smallest chunk past the cap rather than being dropped: review coverage
    is the invariant, both caps are preferences.

    This returns :func:`plan_chunks`'s ``chunks`` and nothing else; call
    ``plan_chunks`` for the same chunks plus the stats of the pass that
    placed them (overflow placements, chunks over the budget, the largest
    chunk's estimate).
    """
    return plan_chunks(
        files, max_chunks=max_chunks, token_budget=token_budget,
        churn_by_path=churn_by_path, max_files_per_chunk=max_files_per_chunk,
    ).chunks
