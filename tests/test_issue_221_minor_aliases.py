"""Issue #221: the ``outofscope`` severity tier is now ``minor``.

Every old spelling keeps working as an alias read as ``minor``; the config
and template ones log a deprecation WARNING. Output only writes ``minor``.
"""
from __future__ import annotations

import logging

import pytest

from prxref import markers
from prxref.config import load_config_with_sources
from prxref.eval_metrics import agreement_severity
from prxref.llm import ConfigError
from prxref.prompt_templates import upgrade_legacy_summary_slots
from prxref.reviewer import _intake_severity
from prxref.rules import split_front_matter
from prxref.triage import canonical_severity


@pytest.mark.parametrize(("raw", "out"), [
    ("outofscope", "minor"), (" OutOfScope ", "minor"),
    ("minor", "minor"), ("warning", "warning"), ("bogus", "bogus"), ("", ""),
])
def test_model_answer_intake(raw, out):
    assert _intake_severity(raw) == out


def test_canonical_severity():
    assert canonical_severity("OUTOFSCOPE") == "minor"
    assert canonical_severity(None) == ""


def test_eval_agreement_reads_the_old_name_and_no_longer_lifts_human_minor():
    assert agreement_severity("outofscope") == agreement_severity("minor") == "minor"
    assert agreement_severity("minor") != agreement_severity("warning")


def test_marker_name_alias(caplog):
    with caplog.at_level(logging.WARNING):
        assert markers.parse_overrides("outofscope=🟢") == {"minor": "🟢"}
    assert "deprecated" in caplog.text


def test_summary_slot_alias(caplog):
    with caplog.at_level(logging.WARNING):
        text = upgrade_legacy_summary_slots(
            "{outofscope_marker} {outofscope_count} {findings}", path="s.md", source="t",
        )
    assert text == "{minor_marker} {minor_count} {findings}"
    assert "deprecated" in caplog.text


def test_env_alias(monkeypatch, caplog):
    monkeypatch.setenv("PRXREF_MAX_OUTOFSCOPE_FINDINGS", "3")
    monkeypatch.delenv("PRXREF_MAX_MINOR_FINDINGS", raising=False)
    with caplog.at_level(logging.WARNING):
        cfg = load_config_with_sources()[0]
    assert cfg["max_minor_findings"] == 3
    assert "PRXREF_MAX_OUTOFSCOPE_FINDINGS is deprecated" in caplog.text


def test_new_env_name_wins_and_does_not_warn(monkeypatch, caplog):
    monkeypatch.setenv("PRXREF_MAX_OUTOFSCOPE_FINDINGS", "3")
    monkeypatch.setenv("PRXREF_MAX_MINOR_FINDINGS", "5")
    with caplog.at_level(logging.WARNING):
        cfg = load_config_with_sources()[0]
    assert cfg["max_minor_findings"] == 5
    assert "deprecated" not in caplog.text


def test_file_key_alias(tmp_path, monkeypatch, caplog):
    monkeypatch.delenv("PRXREF_MAX_MINOR_FINDINGS", raising=False)
    monkeypatch.delenv("PRXREF_MAX_OUTOFSCOPE_FINDINGS", raising=False)
    f = tmp_path / ".prxref.toml"
    f.write_text("max_outofscope_findings = 2\n")
    with caplog.at_level(logging.WARNING):
        cfg = load_config_with_sources(config_file=f)[0]
    assert cfg["max_minor_findings"] == 2
    assert "max_outofscope_findings is deprecated" in caplog.text


def test_file_key_both_names_is_an_error(tmp_path):
    f = tmp_path / ".prxref.toml"
    f.write_text("max_outofscope_findings = 2\nmax_minor_findings = 2\n")
    with pytest.raises(ConfigError, match="deprecated name"):
        load_config_with_sources(config_file=f)


def test_rule_pack_tier_alias(caplog):
    text = "---\nseverity:\n  nit: outofscope\n---\nbody\n"
    with caplog.at_level(logging.WARNING):
        mapping, _, _ = split_front_matter(text, source="--rules-file", path="r.md")
    assert mapping == {"nit": "minor"}
    assert "old name of the 'minor' tier" in caplog.text


def test_rule_pack_cannot_remap_minor():
    text = "---\nseverity:\n  minor: warning\n---\nbody\n"
    with pytest.raises(ConfigError, match="cannot remap 'minor'"):
        split_front_matter(text, source="--rules-file", path="r.md")
