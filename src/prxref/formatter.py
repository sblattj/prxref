"""Rendering layer: findings and run stats to forge-neutral markdown.

Everything here is pure string assembly (the only I/O is the optional
summary-template read) and uses the markdown subset all three forges
render identically: bold/italic, tables, fenced sections, ``<details>``.
"""
from __future__ import annotations

from collections import Counter
from pathlib import Path

from .markers import SCOPE_LABELS, SEVERITY_MARKERS, marker_for, marker_slots
from .triage import Finding

try:
    from .reviewer import load_prompt as _reviewer_load_prompt
except ImportError:  # reviewer's load_prompt unavailable; inline default applies
    _reviewer_load_prompt = None


_SEVERITY_ORDER: dict[str, int] = {
    "error": 0, "warning": 1, "spec": 2, "minor": 3,
}

_DEFAULT_SUMMARY_TEMPLATE = (
    "## {verdict_banner}\n\n"
    "**Findings:** {error_marker} {error_count} error · "
    "{warning_marker} {warning_count} warning · "
    "{spec_marker} {spec_count} spec · "
    "{minor_marker} {minor_count} minor\n"
    "{spec_note}\n"
    "{active_count} active of {total_count} raw\n\n"
    "{findings_table}\n"
    "{dropped_section}\n"
    "---\n\n"
    "*chunks {chunk_count} · {input_tokens} in / {output_tokens} out tokens"
    " · {elapsed_s}s · model {model}*\n\n"
    "*{attribution}*\n"
)


def _norm_severity(severity: str) -> str:
    """Normalize a severity for lookup; unknown values read as ``minor``."""
    norm = (severity or "").strip().lower()
    if norm in SEVERITY_MARKERS:
        return norm
    return "minor"


def _fmt_seconds(elapsed_ms: int) -> str:
    """Render milliseconds as compact seconds (``4`` / ``3.5`` / ``0.2``)."""
    text = f"{elapsed_ms / 1000:.1f}".rstrip("0").rstrip(".")
    return text or "0"


def _fmt_location(f: Finding) -> str:
    """Render ``file:line``, omitting ``:0`` for file-level findings."""
    return f"{f.file}:{f.line}" if f.line > 0 else f.file


def _escape_cell(text: str) -> str:
    """Escape pipe characters so a cell cannot break the table layout."""
    return text.replace("|", "\\|")


def _findings_table(findings: list[Finding]) -> str:
    """Render the ``| severity | file:line | title |`` table, error-first.

    The severity cell is :func:`markers.marker_for`, so a finding outside the
    ticket shows the out-of-ticket marker in front of its severity glyph.
    """
    if not findings:
        return "No findings survived the quality passes."
    ordered = sorted(
        findings,
        key=lambda f: (
            _SEVERITY_ORDER.get(_norm_severity(f.severity), 3),
            -f.confidence,
            f.file,
            f.line,
            f.title,
        ),
    )
    rows = [
        "| Severity | Location | Title |",
        "| --- | --- | --- |",
    ]
    rows.extend(
        f"| {marker_for(_norm_severity(f.severity), f.scope)} "
        f"| {_escape_cell(_fmt_location(f))} "
        f"| {_escape_cell(f.title)} |"
        for f in ordered
    )
    return "\n".join(rows)


def _dropped_section(findings_dropped: list[Finding]) -> str:
    """Render the collapsed disclosure retaining every dropped finding."""
    if not findings_dropped:
        return ""
    tally = Counter(f.drop_reason or "unspecified" for f in findings_dropped)
    tally_lines = "\n".join(
        f"- {count} × {reason}"
        for reason, count in sorted(tally.items(), key=lambda kv: (-kv[1], kv[0]))
    )
    return (
        "<details>\n"
        f"<summary>Dropped findings: {len(findings_dropped)} "
        "(retained for audit)</summary>\n\n"
        f"{tally_lines}\n\n"
        f"{_findings_table(findings_dropped)}\n"
        "</details>\n"
    )


def _verdict_banner(verdict: str) -> str:
    """Map a verdict string to its banner; unrecognized means request-changes."""
    norm = verdict.strip().lower().replace("-", "_").replace(" ", "_")
    if norm in {"approved", "approve"}:
        return "✅ Approved"
    return "🛑 Request-Changes"


def _load_summary_template() -> str:
    """Load ``prompts/summary.md`` via the shared loader, else inline default.

    Placeholder contract for the template owner: ``verdict_banner``,
    ``error_count``, ``warning_count``, ``spec_count``, ``spec_note``,
    ``minor_count``, ``active_count``, ``total_count``,
    ``findings_table``, ``dropped_section``, ``chunk_count``,
    ``input_tokens``, ``output_tokens``, ``elapsed_s``, ``model``,
    ``attribution``, and the five marker slots of
    :data:`markers.MARKER_SLOTS` (``error_marker``, ``warning_marker``,
    ``spec_marker``, ``minor_marker``, ``out_of_ticket_marker``), filled
    from the effective glyph table.
    """
    if _reviewer_load_prompt is not None:
        try:
            return _reviewer_load_prompt("summary.md")
        except (OSError, KeyError, ValueError):
            pass
    path = Path(__file__).resolve().parent / "prompts" / "summary.md"
    if path.is_file():
        return path.read_text(encoding="utf-8")
    return _DEFAULT_SUMMARY_TEMPLATE


def build_attribution(model: str, elapsed_ms: int, tokens: int) -> str:
    """Render the one-line attribution every posted comment carries."""
    return (
        f"Reviewed by prxref · model={model} · {tokens} tok"
        f" · {_fmt_seconds(elapsed_ms)}s"
    )


def format_inline_comment(f: Finding, attribution: str) -> str:
    """Render one finding as a forge-neutral inline-comment body.

    A finding outside the ticket (scope ``"out"``) gets the
    :func:`markers.marker_for` prefix and its :data:`markers.SCOPE_LABELS`
    entry, as ``<prefix> <glyph> **[OUTSIDE TICKET] <title>**``; scope
    ``"in"`` and ``"unknown"`` render exactly the severity-only body.
    """
    marker = marker_for(_norm_severity(f.severity), f.scope)
    scope_label = SCOPE_LABELS.get(f.scope)
    title = f"[{scope_label}] {f.title}" if scope_label else f.title
    return f"{marker} **{title}**\n\n{f.body}\n\n*{attribution}*"


SUGGESTION_STYLE_GITHUB = "github"
SUGGESTION_STYLE_GITLAB = "gitlab"


def suggestion_range(f: Finding) -> tuple[int, int] | None:
    """Return the ``(first, last)`` new-file lines a suggestion replaces.

    ``None`` when the finding carries no renderable suggestion: none at all,
    a file-level finding, text holding a triple-backtick fence (it would
    close the block early), or an end line before the start. Every caller
    treats ``None`` as "render the finding exactly as if it had no
    suggestion", so a malformed one can never post a broken block.
    """
    text = f.suggestion
    if text is None or "```" in text or f.line <= 0:
        return None
    end = f.suggestion_end_line or f.line
    if end < f.line:
        return None
    return f.line, end


def format_suggestion_block(f: Finding, style: str | None) -> str:
    """Render a finding's suggestion for a forge's ``suggestion_style``.

    ``"github"`` gives a ```` ```suggestion ```` block, which GitHub applies
    to the comment's whole line range. ``"gitlab"`` gives
    ```` ```suggestion:-0+K ````, anchored at the first line and reaching
    ``K`` lines below it. Any other style gives a copyable fallback with no
    apply button: a ``**Suggested change**`` label naming the lines, then a
    plain fenced block, or a delete sentence when the replacement is empty.
    Returns ``""`` when :func:`suggestion_range` finds nothing to render.
    """
    span = suggestion_range(f)
    if span is None:
        return ""
    first, last = span
    text = f.suggestion or ""
    content = f"{text}\n" if text else ""
    if style == SUGGESTION_STYLE_GITHUB:
        return f"```suggestion\n{content}```"
    if style == SUGGESTION_STYLE_GITLAB:
        return f"```suggestion:-0+{last - first}\n{content}```"
    where = f"line {first}" if first == last else f"lines {first}–{last}"
    if not text:
        return f"**Suggested change:** delete {where}"
    return f"**Suggested change** ({where})\n\n```\n{content}```"


def format_summary(
    verdict: str,
    findings_active: list[Finding],
    findings_dropped: list[Finding],
    *,
    chunk_count: int,
    elapsed_ms: int,
    input_tokens: int,
    output_tokens: int,
    model: str,
) -> str:
    """Render the PR summary comment from the summary template.

    Falls back to the inline default template when the shared loader or
    the on-disk template is missing or carries unknown placeholders.
    """
    values = {
        "verdict_banner": _verdict_banner(verdict),
        "error_count": sum(
            1 for f in findings_active if _norm_severity(f.severity) == "error"
        ),
        "warning_count": sum(
            1 for f in findings_active if _norm_severity(f.severity) == "warning"
        ),
        "spec_count": sum(
            1 for f in findings_active if _norm_severity(f.severity) == "spec"
        ),
        "minor_count": sum(
            1 for f in findings_active if _norm_severity(f.severity) == "minor"
        ),
        "spec_note": "",
        "active_count": len(findings_active),
        "total_count": len(findings_active) + len(findings_dropped),
        "findings_table": _findings_table(findings_active),
        "dropped_section": _dropped_section(findings_dropped),
        "chunk_count": chunk_count,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "elapsed_s": _fmt_seconds(elapsed_ms),
        "model": model,
        "attribution": build_attribution(
            model, elapsed_ms, input_tokens + output_tokens
        ),
        **marker_slots(),
    }
    # Pre-#221 names of the minor tier's slots, for an on-disk template that
    # still uses them.
    values["outofscope_count"] = values["minor_count"]
    values["outofscope_marker"] = values["minor_marker"]
    try:
        return _load_summary_template().format(**values)
    except (KeyError, IndexError, ValueError):
        return _DEFAULT_SUMMARY_TEMPLATE.format(**values)
