"""Issue #221: say where a finding sits in the PR's own diff.

The repro: a PR adds a new test file whose class comment holds a tracker id,
and adds an inline string literal to an existing source file. A rule pack
forbids both. Before the fix, the JSON row of each finding carried only
``scope`` (the ticket scope, ``unknown`` without a ticket) and the severity
the model picked, so nothing in the output said the line was one the PR
added. ``diff_line`` is now read from the diff alone: ``added`` for a ``+``
line (every line of a file the PR creates), ``context`` for an unchanged
line inside a hunk, ``file`` for a file-level finding on a touched file and
``outside`` for anything else.

The issue also asked what ``outofscope`` meant. It was prxref's lowest
severity tier (a nit), not "outside the PR" or "outside the ticket"; the
tier is now named ``minor``, and the old name is still read as an alias.
"""
from __future__ import annotations

import json

import pytest

from prxref import cli
from prxref.orchestrator import orchestrate_review
from prxref.triage import (
    DIFF_LINES,
    Finding,
    diff_line_kind,
    parse_unified_diff,
    stamp_diff_lines,
)
from tests.test_orchestrator import REF, FakeForge
from tests.test_orchestrator_grouping import _ScriptedLLM

NEW_TEST = "tests/test_widget.py"
SOURCE = "src/widget.py"

# `git diff --name-status` would show NEW_TEST as A and SOURCE as M.
REPRO_DIFF = (
    f"diff --git a/{NEW_TEST} b/{NEW_TEST}\n"
    "new file mode 100644\n"
    "index 0000000..1111111\n"
    "--- /dev/null\n"
    f"+++ b/{NEW_TEST}\n"
    "@@ -0,0 +1,6 @@\n"
    "+import unittest\n"
    "+\n"
    "+\n"
    "+class WidgetTest(unittest.TestCase):\n"
    '+    """Covers ABC-1234: the widget renders its label."""\n'
    "+    def test_label(self): ...\n"
    f"diff --git a/{SOURCE} b/{SOURCE}\n"
    "index 2222222..3333333 100644\n"
    f"--- a/{SOURCE}\n"
    f"+++ b/{SOURCE}\n"
    "@@ -10,4 +10,5 @@ def render(widget):\n"
    "     parts = []\n"
    "     parts.append(widget.name)\n"
    '+    parts.append("Widget label: ")\n'
    "     parts.append(widget.size)\n"
    "     return parts\n"
)

# What a model following a rule pack with `nit: outofscope` returns.
RULE_FINDINGS = [
    {"file": NEW_TEST, "line": 5, "severity": "outofscope", "confidence": 0.9,
     "title": "Tracker id in a test class comment",
     "body": "Team rule: no tracker ids in code comments; ABC-1234 belongs in the PR text."},
    {"file": SOURCE, "line": 12, "severity": "outofscope", "confidence": 0.9,
     "title": "Inline string literal for a label",
     "body": "Team rule: labels come from the strings table, not inline literals."},
]


def _json_rows(diff: str = REPRO_DIFF, findings=RULE_FINDINGS) -> list[dict]:
    res = orchestrate_review(
        FakeForge(diff=diff), REF, _ScriptedLLM(chunk=findings), post=False, max_workers=1,
    )
    return json.loads(json.dumps(cli._build_json_result(res)))["findings"]


class TestTheRepro:
    def test_a_model_answering_outofscope_gets_the_minor_tier(self):
        rows = _json_rows()
        assert [r["severity"] for r in rows] == ["minor", "minor"]

    def test_both_rule_findings_say_the_line_was_added(self):
        rows = {(row["file"], row["line"]): row for row in _json_rows()}
        assert rows[(NEW_TEST, 5)]["diff_line"] == "added"
        assert rows[(SOURCE, 12)]["diff_line"] == "added"

    def test_both_stay_active_and_scope_is_still_the_ticket_scope(self):
        rows = _json_rows()
        assert [r["drop_reason"] for r in rows] == [None, None]
        # No ticket was loaded, so the ticket scope stays unknown: diff_line
        # is the diff's answer, scope is the ticket's.
        assert {r["scope"] for r in rows} == {"unknown"}

    def test_the_key_follows_scope_in_every_row(self):
        for row in _json_rows():
            keys = list(row)
            assert keys[keys.index("scope") + 1] == "diff_line"


class TestDiffLineKind:
    files = parse_unified_diff(REPRO_DIFF)

    @pytest.mark.parametrize(("path", "line", "kind"), [
        (NEW_TEST, 1, "added"),
        (NEW_TEST, 6, "added"),
        (SOURCE, 12, "added"),
        (SOURCE, 10, "context"),
        (SOURCE, 14, "context"),
        (SOURCE, 0, "file"),
        (NEW_TEST, 0, "file"),
        (SOURCE, 2, "outside"),
        (SOURCE, 40, "outside"),
        (NEW_TEST, 7, "outside"),
        ("src/untouched.py", 3, "outside"),
        ("src/untouched.py", 0, "outside"),
    ])
    def test_each_line(self, path, line, kind):
        assert kind in DIFF_LINES
        assert diff_line_kind(self.files, path, line) == kind


class TestStamping:
    def test_stamping_changes_nothing_else_and_keeps_equality(self):
        f = Finding(file=SOURCE, line=12, severity="warning", confidence=0.9, title="T", body="B")
        (stamped,) = stamp_diff_lines([f], parse_unified_diff(REPRO_DIFF))
        assert stamped.diff_line == "added"
        assert stamped == f
        assert "diff_line" not in repr(stamped)

    def test_an_unstamped_finding_emits_null(self):
        f = Finding(file=SOURCE, line=12, severity="warning", confidence=0.9, title="T", body="B")
        assert cli._finding_json(f, drop_reason=None)["diff_line"] is None

    def test_a_dropped_finding_is_stamped_too(self):
        findings = [*RULE_FINDINGS, {**RULE_FINDINGS[1], "confidence": 0.05, "title": "Low"}]
        rows = _json_rows(findings=findings)
        dropped = [r for r in rows if r["drop_reason"]]
        files = parse_unified_diff(REPRO_DIFF)
        assert dropped
        for r in dropped:
            assert r["diff_line"] in DIFF_LINES
            assert r["diff_line"] == diff_line_kind(files, r["file"], r["line"])
