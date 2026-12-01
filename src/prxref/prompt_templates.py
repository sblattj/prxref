"""Operator prompt-template overrides: load, validate and fingerprint a prompts directory.

``PRXREF_PROMPTS_DIR`` (or ``--prompts-dir DIR``) names a directory that may
hold any of ``worker.md``, ``systemic.md`` and ``summary.md``. Each file found
there replaces the packaged template of the same name for the whole run; a
file that is absent falls back to the packaged copy, read from
``prxref/prompts`` exactly as :func:`prxref.reviewer.load_prompt` reads it.
The judge prompt is not overridable, and no other name is read by a review.
The same directory may also hold ``reply.md``, the thread-reply template
(#32), which only a reply sweep reads, through :func:`load_reply_template`.

The directory is loaded once, before any network call, and every failure is a
:class:`~prxref.llm.ConfigError` whose message starts with the ``source`` that
supplied the path, so the CLI exits 2 naming the env var or flag. Validation
is mandatory, not advisory: a review template without the
:data:`CONTEXT_MARKER` line raises inside every review unit's render, which
the orchestrator records as a crashed chunk, so an unvalidated template would
silently zero the review and still exit 0.

What an override must contain is derived from the packaged templates at load,
never from a hand-kept list, so a slot added to a packaged template becomes
required of every override automatically:

- ``worker.md`` and ``systemic.md`` must contain :data:`CONTEXT_MARKER` and,
  after it, every placeholder the packaged template has after it, except the
  feature slots in :data:`OPTIONAL_PLACEHOLDERS`. Only the text after the
  marker is filled, so a placeholder above it does not count.
- ``summary.md`` must contain ``{findings}`` or at least one per-group slot
  of :data:`SUMMARY_GROUP_PLACEHOLDERS` (``{error_findings}``,
  ``{error_section}`` ... ``{outside_ticket_section}``); every other summary
  slot may be dropped. Without ``{findings}``, a group (error, warning,
  spec, minor, outside_ticket) with neither of its two slots is logged
  as a WARNING, and at render time its findings are appended under an
  ``Other findings (N)`` heading, so no finding is dropped. Its known slots
  are the packaged template's plus two hand-kept sets, which are filled on
  every render but kept out of the packaged template so that its output
  stays byte-identical: the five marker slots of
  :data:`SUMMARY_MARKER_PLACEHOLDERS` (``{out_of_ticket_marker}`` is the one
  the packaged template does not use) and
  :data:`SUMMARY_OPTIONAL_PLACEHOLDERS`, the per-group slots plus
  ``{inline_accounting}``, ``{head_sha}``, ``{head_sha_short}``,
  ``{chunk_count}``, ``{input_tokens}`` and ``{output_tokens}``.

Refused outright: a URL instead of a local path, a path that does not exist
or is not a directory, a directory that symlinks out of the working
directory, a template that symlinks out of the prompts directory, a template
that is not a regular file, one over :data:`MAX_TEMPLATE_BYTES` (never
truncated, because a cut template loses its placeholders), invalid UTF-8 and
NUL bytes. Logged as a WARNING and loaded anyway: a placeholder that is not a
slot of that template (a likely typo, which renders literally), a known
placeholder above the marker, a second marker, an unrecognised file in the
directory (dotfiles are skipped), and a directory holding none of the three
templates.

Whoever controls the directory controls the reviewer's whole policy, so the
path must come from the operator's configuration and never from the pull
request under review; a PR that commits a prompts directory into its own
checkout rewrites its own review. This loader reads only a configured local
path, never through a forge.
"""
from __future__ import annotations

import codecs
import errno
import hashlib
import logging
import os
import re
import stat
from dataclasses import dataclass
from importlib import resources

from .llm import ConfigError
from .markers import MARKER_SLOTS
from .reviewer import _CONTEXT_MARKER
from .text_inputs import check_readable_path, confine_to_cwd, decode_text

logger = logging.getLogger(__name__)

CONTEXT_MARKER = _CONTEXT_MARKER
TEMPLATE_NAMES: tuple[str, ...] = ("worker", "systemic", "summary")
REVIEW_TEMPLATES: frozenset[str] = frozenset({"worker", "systemic"})
OPTIONAL_PLACEHOLDERS: frozenset[str] = frozenset({
    "scope_example", "rule_example", "suggestion_example", "evidence_block",
})
SUMMARY_REQUIRED: frozenset[str] = frozenset({"findings"})
SUMMARY_MARKER_PLACEHOLDERS: frozenset[str] = frozenset(MARKER_SLOTS.values())
SUMMARY_GROUPS: tuple[str, ...] = ("error", "warning", "spec", "minor", "outside_ticket")
SUMMARY_GROUP_PLACEHOLDERS: dict[str, tuple[str, str]] = {
    group: (f"{group}_findings", f"{group}_section") for group in SUMMARY_GROUPS
}
SUMMARY_GROUP_SLOTS: frozenset[str] = frozenset(
    slot for pair in SUMMARY_GROUP_PLACEHOLDERS.values() for slot in pair
)
SUMMARY_OPTIONAL_PLACEHOLDERS: frozenset[str] = SUMMARY_GROUP_SLOTS | frozenset({
    "inline_accounting", "head_sha", "head_sha_short", "chunk_count", "input_tokens", "output_tokens",
})
#: The thread-reply template (#32). Overridable through the same directory,
#: but loaded on its own by :func:`load_reply_template`, so it is not one of
#: :data:`TEMPLATE_NAMES` and a review run never reads it.
REPLY_TEMPLATE = "reply"
#: What ``prxref prompts export`` writes: the review templates, then ``reply.md``.
EXPORT_NAMES: tuple[str, ...] = (*TEMPLATE_NAMES, REPLY_TEMPLATE)
#: The heading that splits ``reply.md`` into system (above) and user (from it on).
REPLY_SPLIT_MARKER = "## Conversation"
MAX_TEMPLATE_BYTES = 256 * 1024
PLACEHOLDER_RE = re.compile(r"\{([A-Za-z_]\w*)\}")

_URL_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*://")


@dataclass(frozen=True)
class TemplateFile:
    """One override read from the prompts directory.

    ``name`` is the template (``"worker"``, ``"systemic"`` or ``"summary"``);
    ``path`` is the file's path as configured (the directory joined with the
    file name, not resolved); ``text`` is the decoded text (a BOM dropped,
    CRLF and CR folded to LF); ``sha256`` is the lowercase hex digest of the
    raw file bytes, so it equals ``shasum -a 256 FILE``; ``chars`` is
    ``len(text)``.
    """

    name: str
    path: str
    text: str
    sha256: str
    chars: int

    def record(self) -> dict[str, object]:
        """Return the run-record fingerprint ``{path, sha256, chars}``, never the text."""
        return {"path": self.path, "sha256": self.sha256, "chars": self.chars}


@dataclass(frozen=True)
class PromptTemplates:
    """The effective templates of one run: overrides where present, packaged text elsewhere.

    ``worker``, ``systemic`` and ``summary`` hold the text every render of
    that template uses. ``dir`` is the directory as configured. ``overrides``
    holds one :class:`TemplateFile` per overridden template, in
    :data:`TEMPLATE_NAMES` order, and is empty when the directory held none.
    """

    dir: str
    worker: str
    systemic: str
    summary: str
    overrides: tuple[TemplateFile, ...] = ()

    @property
    def overridden(self) -> tuple[str, ...]:
        """The names of the overridden templates, in :data:`TEMPLATE_NAMES` order."""
        return tuple(f.name for f in self.overrides)

    def text(self, name: str) -> str:
        """The effective text of template ``name``; any other name raises ``ValueError``."""
        _require_name(name)
        return getattr(self, name)

    def override(self, name: str) -> str:
        """The override text of template ``name``, or ``""`` when it is packaged.

        ``""`` is the renderers' "use the packaged template" value, so a caller
        can pass this straight through and leave a non-overridden template on
        the packaged path. Any other name raises ``ValueError``.
        """
        _require_name(name)
        for f in self.overrides:
            if f.name == name:
                return f.text
        return ""

    def record(self) -> dict[str, object]:
        """Return the run-record view, JSON-native values only and never template text.

        ``{"dir": <dir as configured>, "templates": {<name>: {"path",
        "sha256", "chars"}}}``, with one entry per overridden template in
        :data:`TEMPLATE_NAMES` order; a template left packaged has no entry.
        """
        return {"dir": self.dir, "templates": {f.name: f.record() for f in self.overrides}}


_LEGACY_SUMMARY_SLOT_RE = re.compile(r"\{outofscope_(marker|count|findings|section)\}")


def upgrade_legacy_summary_slots(text: str, *, path: str, source: str) -> str:
    """``text`` with each ``{outofscope_<slot>}`` rewritten to ``{minor_<slot>}``.

    The ``outofscope`` severity tier was renamed ``minor`` in #221; a summary
    template written for an older release keeps rendering, and one WARNING
    names the old slots.
    """
    old = sorted(set(_LEGACY_SUMMARY_SLOT_RE.findall(text)))
    if not old:
        return text
    logger.warning(
        "%s: prompt template %r uses deprecated placeholder(s) %s (the 'outofscope' tier was "
        "renamed 'minor' in #221); read as %s",
        source, path, ", ".join(f"{{outofscope_{s}}}" for s in old),
        ", ".join(f"{{minor_{s}}}" for s in old),
    )
    return _LEGACY_SUMMARY_SLOT_RE.sub(r"{minor_\1}", text)


def placeholders(text: str) -> frozenset[str]:
    """Every ``{identifier}`` placeholder name in ``text``.

    Uses the brace-identifier shape :func:`prxref.reviewer.fill_template`
    fills, so JSON braces and ``{ spaced }`` text are not placeholders.
    """
    return frozenset(PLACEHOLDER_RE.findall(text))


def required_placeholders(name: str) -> frozenset[str]:
    """The placeholders an override of template ``name`` must contain.

    For ``worker`` and ``systemic``: every placeholder after
    :data:`CONTEXT_MARKER` in the packaged template, minus
    :data:`OPTIONAL_PLACEHOLDERS`, computed from the packaged file on every
    call. For ``summary``: :data:`SUMMARY_REQUIRED`, which a summary
    override may replace with any slot of :data:`SUMMARY_GROUP_SLOTS`
    (the loader accepts either). Any other name raises
    ``ValueError``.
    """
    _require_name(name)
    if name not in REVIEW_TEMPLATES:
        return SUMMARY_REQUIRED
    _, _, tail = _packaged_text(name).partition(CONTEXT_MARKER)
    return placeholders(tail) - OPTIONAL_PLACEHOLDERS


def uncovered_summary_groups(found: frozenset[str]) -> tuple[str, ...]:
    """The summary finding groups a template with placeholder set ``found`` leaves unrendered.

    ``()`` when ``found`` holds ``findings``, which lists every finding.
    Otherwise every group of :data:`SUMMARY_GROUPS`, in that order, for
    which ``found`` holds neither the ``<group>_findings`` nor the
    ``<group>_section`` slot.
    """
    if "findings" in found:
        return ()
    return tuple(
        group for group, slots in SUMMARY_GROUP_PLACEHOLDERS.items() if not found & frozenset(slots)
    )


def load_prompt_templates(path: str | os.PathLike[str] | None, *, source: str) -> PromptTemplates | None:
    """Load and validate the prompt-template overrides in directory ``path``.

    ``None``, an empty or a whitespace-only path means "no overrides" and
    returns ``None``. ``source`` names the input that supplied the path
    (``PRXREF_PROMPTS_DIR`` or ``--prompts-dir``); every failure listed in
    the module docstring is a :class:`~prxref.llm.ConfigError` whose message
    starts with it, and every warning names it too. The directory is read
    once: only the exact file names ``worker.md``, ``systemic.md`` and
    ``summary.md`` are loaded, and a template not present falls back to its
    packaged text. Makes no network call.
    """
    if path is None:
        return None
    raw = os.fspath(path)
    if not raw.strip():
        return None
    if _URL_RE.match(raw.strip()):
        raise ConfigError(f"{source}: prompts directory must be a local path, not a URL: {raw!r}")
    root = _open_root(raw, source)
    try:
        entries = set(os.listdir(raw))
    except OSError as exc:
        raise ConfigError(f"{source}: cannot list prompts directory {raw!r}: {_reason(exc)}") from exc
    files = [f"{name}.md" for name in TEMPLATE_NAMES]
    known_files = {*files, f"{REPLY_TEMPLATE}.md"}
    unknown = sorted(e for e in entries if not e.startswith(".") and e not in known_files)
    if unknown:
        logger.warning(
            "%s: prompts directory %r: ignoring unrecognised %s; only %s are read",
            source, raw, ", ".join(unknown), ", ".join(files),
        )
    overrides = tuple(
        _load_one(name, os.path.join(raw, f"{name}.md"), root, source)
        for name in TEMPLATE_NAMES
        if f"{name}.md" in entries
    )
    if not overrides:
        logger.warning(
            "%s: prompts directory %r holds none of %s; the packaged templates are used",
            source, raw, ", ".join(files),
        )
    effective = {name: _packaged_text(name) for name in TEMPLATE_NAMES}
    effective.update({f.name: f.text for f in overrides})
    return PromptTemplates(dir=raw, overrides=overrides, **effective)


def _open_root(raw: str, source: str) -> str:
    try:
        st = os.stat(raw)
    except FileNotFoundError as exc:
        raise ConfigError(f"{source}: prompts directory {raw!r} does not exist") from exc
    except OSError as exc:
        raise ConfigError(f"{source}: cannot read prompts directory {raw!r}: {_reason(exc)}") from exc
    if not stat.S_ISDIR(st.st_mode):
        raise ConfigError(f"{source}: prompts directory {raw!r} is not a directory")
    try:
        return confine_to_cwd(raw)
    except PermissionError as exc:
        raise ConfigError(f"{source}: prompts directory {raw!r} {_reason(exc)}") from exc


def _load_one(name: str, path: str, root: str, source: str) -> TemplateFile:
    if not _is_within(os.path.realpath(path), root):
        raise ConfigError(f"{source}: prompt template {path!r} resolves outside the prompts directory")
    try:
        resolved = check_readable_path(path, confine=True)
        with open(resolved, "rb") as fh:
            st = os.fstat(fh.fileno())
            if not stat.S_ISREG(st.st_mode):
                raise OSError(errno.EINVAL, "not a regular file", path)
            if st.st_size > MAX_TEMPLATE_BYTES:
                raise _too_large(source, path, st.st_size)
            data = fh.read(MAX_TEMPLATE_BYTES + 1)
    except ConfigError:
        raise
    except (OSError, ValueError) as exc:
        raise ConfigError(f"{source}: cannot read prompt template {path!r}: {_reason(exc)}") from exc
    if len(data) > MAX_TEMPLATE_BYTES:
        raise _too_large(source, path, len(data))
    try:
        text = decode_text(data)
    except UnicodeDecodeError as exc:
        offset = exc.start + (len(codecs.BOM_UTF8) if data.startswith(codecs.BOM_UTF8) else 0)
        raise ConfigError(
            f"{source}: prompt template {path!r} is not UTF-8 text ({exc.reason} at byte {offset})"
        ) from exc
    if "\x00" in text:
        raise ConfigError(f"{source}: prompt template {path!r} contains NUL bytes; expected Markdown text")
    if name == "summary":
        text = upgrade_legacy_summary_slots(text, path=path, source=source)
    _validate(name, text, path, source)
    return TemplateFile(name=name, path=path, text=text, sha256=hashlib.sha256(data).hexdigest(), chars=len(text))


def packaged_reply_text() -> str:
    """The packaged ``reply.md`` (#32), the text a reply sweep renders without an override."""
    return _packaged_text(REPLY_TEMPLATE)


def load_reply_template(path: str | os.PathLike[str] | None, *, source: str) -> str:
    """The thread-reply template text of one sweep (#32): ``reply.md`` in ``path``, else packaged.

    ``path`` is the prompts directory (``PRXREF_PROMPTS_DIR``); ``None`` or
    a blank one, or a directory without ``reply.md``, gives
    :func:`packaged_reply_text`. The directory and the file are refused on
    exactly the grounds :func:`load_prompt_templates` refuses them, and an
    override must contain :data:`REPLY_SPLIT_MARKER` with every placeholder
    the packaged template has after it. Every failure is a
    :class:`~prxref.llm.ConfigError` starting with ``source``. Makes no
    network call.
    """
    if path is None:
        return packaged_reply_text()
    raw = os.fspath(path)
    if not raw.strip():
        return packaged_reply_text()
    if _URL_RE.match(raw.strip()):
        raise ConfigError(f"{source}: prompts directory must be a local path, not a URL: {raw!r}")
    root = _open_root(raw, source)
    file = os.path.join(raw, f"{REPLY_TEMPLATE}.md")
    if not os.path.lexists(file):
        return packaged_reply_text()
    return _load_one(REPLY_TEMPLATE, file, root, source).text


def _validate_reply(text: str, path: str, source: str) -> None:
    _, marker, tail = text.partition(REPLY_SPLIT_MARKER)
    if not marker:
        raise ConfigError(
            f"{source}: prompt template {path!r} is missing the {REPLY_SPLIT_MARKER!r} marker, which "
            "splits the system prompt (above it) from the user prompt (below it)"
        )
    _, _, packaged_tail = packaged_reply_text().partition(REPLY_SPLIT_MARKER)
    missing = placeholders(packaged_tail) - placeholders(tail)
    if missing:
        raise ConfigError(
            f"{source}: prompt template {path!r} is missing required placeholder(s) "
            f"{_braced(missing)} after the {REPLY_SPLIT_MARKER!r} marker"
        )


def _validate(name: str, text: str, path: str, source: str) -> None:
    if name == REPLY_TEMPLATE:
        _validate_reply(text, path, source)
        return
    packaged = _packaged_text(name)
    known = placeholders(packaged)
    found = placeholders(text)
    if name in REVIEW_TEMPLATES:
        known |= OPTIONAL_PLACEHOLDERS
        head, marker, tail = text.partition(CONTEXT_MARKER)
        if not marker:
            raise ConfigError(
                f"{source}: prompt template {path!r} is missing the {CONTEXT_MARKER!r} marker, which "
                "splits the system prompt (above it) from the user prompt (below it)"
            )
        missing = required_placeholders(name) - placeholders(tail)
        if missing:
            raise ConfigError(
                f"{source}: prompt template {path!r} is missing required placeholder(s) "
                f"{_braced(missing)} after the {CONTEXT_MARKER!r} marker"
            )
        if CONTEXT_MARKER in tail:
            logger.warning(
                "%s: prompt template %r has more than one %r marker; only the first splits the "
                "prompt, and the rest reach the user prompt as text",
                source, path, CONTEXT_MARKER,
            )
        above = placeholders(head) & known
        if above:
            logger.warning(
                "%s: prompt template %r has %s above the %r marker; only text below it is filled, "
                "so these reach the system prompt literally",
                source, path, _braced(above), CONTEXT_MARKER,
            )
    else:
        known |= SUMMARY_MARKER_PLACEHOLDERS | SUMMARY_OPTIONAL_PLACEHOLDERS
        missing = SUMMARY_REQUIRED - found
        if missing and not found & SUMMARY_GROUP_SLOTS:
            raise ConfigError(
                f"{source}: prompt template {path!r} is missing the required {_braced(missing)} placeholder; "
                f"a summary template needs it or at least one per-group slot ({_braced(SUMMARY_GROUP_SLOTS)})"
            )
        uncovered = uncovered_summary_groups(found)
        if uncovered:
            logger.warning(
                "%s: prompt template %r has no {findings} and no slot for the %s finding group(s); "
                "those findings are appended under an 'Other findings' heading",
                source, path, ", ".join(uncovered),
            )
    unknown = found - known
    if unknown:
        logger.warning(
            "%s: prompt template %r has unknown placeholder(s) %s, which render literally "
            "(a typo?); %s.md fills %s",
            source, path, _braced(unknown), name, _braced(known),
        )


def packaged_text(name: str) -> str:
    """The packaged text of template ``name``, read as :func:`prxref.reviewer.load_prompt` reads it.

    What a run renders for a template it does not override. Any name outside
    :data:`TEMPLATE_NAMES` raises ``ValueError``.
    """
    _require_name(name)
    return _packaged_text(name)


def _packaged_text(name: str) -> str:
    return resources.files("prxref").joinpath("prompts").joinpath(f"{name}.md").read_text(encoding="utf-8")


#: ``PRXREF_REVIEW_DEPTH`` values: ``standard`` renders the packaged
#: ``worker.md``; ``thorough`` renders :func:`thorough_worker_text`.
REVIEW_DEPTHS: tuple[str, ...] = ("standard", "thorough")

#: The packaged file holding the ``## Reviewer suggestions`` section that
#: ``thorough`` adds to ``worker.md``. Not a template: never overridable,
#: exported or listed in :data:`TEMPLATE_NAMES`.
REVIEWER_SUGGESTIONS_FILE = "reviewer_suggestions.md"

_THOROUGH_MISSION = (
    "You also review the way an experienced maintainer of this project does: beyond "
    "defects, they comment on how the change is written. After checking for defects, "
    "read the added code again for the reviewer suggestions described under "
    '"Reviewer suggestions" below.'
)


def _thorough_edits(section: str) -> tuple[tuple[str, str], ...]:
    """The ``(anchor, replacement)`` pairs turning ``worker.md`` into the thorough worker template."""
    return (
        (
            "Prefer zero findings over one speculative finding.\n\n## Severity Vocabulary\n",
            "For `error` and `warning`, prefer zero findings over one speculative finding.\n\n"
            f"{_THOROUGH_MISSION}\n\n## Severity Vocabulary\n",
        ),
        (
            "- `minor` — a nit: misleading naming,",
            '- `minor` — a nit: a reviewer suggestion about code the diff adds or changes '
            '(see "Reviewer suggestions"), misleading naming,',
        ),
        (
            "\n## Spec-grounded rules\n",
            f"\n{section.strip()}\n\n## Spec-grounded rules\n",
        ),
        (
            "No praise, no restating what the diff does, no style-guide nits that change "
            "neither behavior nor risk.",
            "No praise, no restating what the diff does.",
        ),
    )


def derive_thorough_worker(worker: str, section: str) -> str:
    """Apply the ``thorough`` edits to ``worker`` text, adding ``section`` as ``## Reviewer suggestions``.

    Each edit replaces one anchor string that must occur exactly once in
    ``worker``; a missing or repeated anchor raises ``RuntimeError`` naming
    it, so a ``worker.md`` edit that breaks the derivation fails loudly
    instead of silently shipping a partial thorough prompt.
    """
    text = worker
    for anchor, replacement in _thorough_edits(section):
        found = text.count(anchor)
        if found != 1:
            raise RuntimeError(
                f"PRXREF_REVIEW_DEPTH=thorough: packaged worker.md must contain the anchor "
                f"{anchor!r} exactly once, found {found}; update prompt_templates._thorough_edits"
            )
        text = text.replace(anchor, replacement, 1)
    return text


def thorough_worker_text() -> str:
    """The worker template ``PRXREF_REVIEW_DEPTH=thorough`` renders.

    The packaged ``worker.md`` with :data:`REVIEWER_SUGGESTIONS_FILE`'s
    ``## Reviewer suggestions`` section and three wording edits applied by
    :func:`derive_thorough_worker`: the mission confines "prefer zero
    findings" to ``error`` and ``warning`` and asks for reviewer
    suggestions, ``minor`` names them, and the style rule no longer
    forbids nits.
    """
    section = (
        resources.files("prxref").joinpath("prompts").joinpath(REVIEWER_SUGGESTIONS_FILE)
        .read_text(encoding="utf-8")
    )
    return derive_thorough_worker(_packaged_text("worker"), section)


def _require_name(name: str) -> None:
    if name not in TEMPLATE_NAMES:
        raise ValueError(f"template name must be one of {', '.join(TEMPLATE_NAMES)}, got {name!r}")


def _too_large(source: str, path: str, size: int) -> ConfigError:
    return ConfigError(
        f"{source}: prompt template {path!r} is {size} bytes, over the {MAX_TEMPLATE_BYTES}-byte "
        "(256 KiB) limit; templates are never truncated"
    )


def _braced(names: frozenset[str]) -> str:
    return ", ".join(f"{{{n}}}" for n in sorted(names))


def _reason(exc: BaseException) -> str:
    return getattr(exc, "strerror", None) or str(exc)


def _is_within(path: str, root: str) -> bool:
    try:
        return os.path.commonpath([path, root]) == root
    except ValueError:
        return False


def export_prompt_templates(dest: str | os.PathLike[str], *, force: bool = False) -> list[str]:
    """Write the packaged ``worker.md``, ``systemic.md``, ``summary.md`` and ``reply.md`` into directory ``dest``.

    The starting point for an override directory: each template is written
    byte for byte as packaged, so the exported directory loads through
    :func:`load_prompt_templates` and :func:`load_reply_template` without a
    warning. Only the :data:`EXPORT_NAMES` are written, each by name; the package directory
    is never listed, so the judge prompt, which is not overridable, is never
    exported. ``dest`` is created, with any missing parents, when it does
    not exist. Returns the written paths, ``dest`` joined with each file
    name, in :data:`EXPORT_NAMES` order.

    Without ``force``, any target that already exists (a dangling symlink
    included) is refused before anything is written or created, with a
    :class:`~prxref.llm.ConfigError` naming every existing file and
    ``--force``. With ``force`` each target is overwritten, and a symlink is
    replaced by a regular file rather than written through. An empty
    ``dest``, or one that cannot be created or written, is a ``ConfigError``
    too.
    """
    raw = os.fspath(dest)
    if not raw.strip():
        raise ConfigError("prompts export: DIR must name a directory, got an empty path")
    targets = [os.path.join(raw, f"{name}.md") for name in EXPORT_NAMES]
    if not force:
        existing = [target for target in targets if os.path.lexists(target)]
        if existing:
            raise ConfigError(
                f"prompts export: refusing to overwrite {', '.join(repr(t) for t in existing)}; "
                "pass --force to overwrite"
            )
    written: list[str] = []
    try:
        os.makedirs(raw, exist_ok=True)
        for name, target in zip(EXPORT_NAMES, targets, strict=True):
            if os.path.islink(target):
                os.unlink(target)
            with open(target, "wb") as fh:
                fh.write(_packaged_bytes(name))
            written.append(target)
    except OSError as exc:
        where = exc.filename if exc.filename is not None else raw
        raise ConfigError(f"prompts export: cannot write {os.fspath(where)!r}: {_reason(exc)}") from exc
    return written


def _packaged_bytes(name: str) -> bytes:
    return resources.files("prxref").joinpath("prompts").joinpath(f"{name}.md").read_bytes()
