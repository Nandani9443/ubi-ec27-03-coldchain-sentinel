"""Regression checks for the authoritative fictional rules and RAG corpus."""

from __future__ import annotations

import json
from pathlib import Path

from coldchain_sentinel.product_stability import load_product_stability_rules
from coldchain_sentinel.rag.documents import discover_markdown_documents

ROOT = Path(__file__).resolve().parents[1]


def _number(value) -> str:
    return format(value.normalize(), "f")


def _band_text(band) -> str:
    if band.status == "NONE_PERMITTED":
        return ""
    left = "[" if band.minimum_c.inclusive else "("
    right = "]" if band.maximum_c.inclusive else ")"
    return (
        f"{left}{_number(band.minimum_c.value)}°C, "
        f"{_number(band.maximum_c.value)}°C{right}"
    )


def test_product_sheets_match_configured_ranges_bands_and_durations():
    rules = load_product_stability_rules()
    assert len(rules.products) == 5
    for rule in rules.products:
        source = ROOT / "docs" / "stability" / f"{rule.product_name}.md"
        text = source.read_text(encoding="utf-8")
        assert rule.product_name in text
        assert f"{_number(rule.normal_minimum_c.value)}°C" in text
        assert f"{_number(rule.normal_maximum_c.value)}°C" in text
        assert f"{_number(rule.maximum_single_event.minutes)} minutes" in text
        assert f"{_number(rule.maximum_cumulative.minutes)} minutes" in text
        assert "continuous out-of-range episode" in text
        assert (
            "HIGH events only"
            if rule.maximum_cumulative.applies_to == "high_events_only"
            else "HIGH and LOW events shared"
        ) in text
        if rule.permitted_low_band.status == "NONE_PERMITTED":
            assert "No permitted low excursion band" in text
        else:
            assert f"{_number(rule.permitted_low_band.minimum_c.value)}°C" in text
            assert f"{_number(rule.permitted_low_band.maximum_c.value)}°C" in text
            assert _band_text(rule.permitted_low_band) in text
        assert f"{_number(rule.permitted_high_band.minimum_c.value)}°C" in text
        assert f"{_number(rule.permitted_high_band.maximum_c.value)}°C" in text
        assert _band_text(rule.permitted_high_band) in text
        assert "PROJECT ASSUMPTION" in text
        assert "NOT REAL PHARMACEUTICAL GUIDANCE" in text


def test_sop_and_overview_match_gold_agent_and_human_approval_semantics():
    overview = (ROOT / "docs" / "stability" / "stability-rules-overview.md").read_text(
        encoding="utf-8"
    )
    sop = (ROOT / "docs" / "sop" / "demo_sop.md").read_text(encoding="utf-8")
    for content in (overview, sop):
        assert "G1" in content and "G2" in content and "G3" in content
        assert "G4" in content and "G5" in content
        assert "| PASS | RELEASE |" in content
        assert "| FAIL | QUARANTINE |" in content
        assert "| NOT_EVALUATED | QUARANTINE |" in content
        assert "REJECT" in content and "no documented agent trigger" in content.casefold()
        assert "authorized qa approver" in content.casefold()
        assert "COMPLETE_SHIPMENT" in content
        assert "OBSERVED_ONLY" in content
        assert "NOT_EVALUATED" in content
    assert "one continuous episode" in overview
    assert "multiple distinct episodes" in overview
    assert "HIGH-to-LOW" in overview
    assert "greater than 15 minutes" in overview
    assert "MKT" in overview and "not an independent PASS/FAIL criterion" in overview


def test_rag_evaluation_question_set_keeps_12_answerable_and_3_unanswerable():
    data = json.loads((ROOT / "tests" / "test_question.json").read_text(encoding="utf-8"))
    questions = data["questions"]
    assert data["summary"] == {"total": 15, "answerable": 12, "unanswerable": 3}
    assert len(questions) == 15
    assert sum(item["status"] == "answerable" for item in questions) == 12
    assert sum(item["status"] == "unanswerable" for item in questions) == 3
    managed_paths = {
        path.relative_to(ROOT).as_posix()
        for path in discover_markdown_documents(ROOT)
    }
    for question in questions:
        for source in question["expected_sources"]:
            assert source in managed_paths
