from __future__ import annotations

from types import SimpleNamespace


def test_report_value_text_groups_thousands_for_string_days() -> None:
    from src.app.services.report.notice_facts import _value_text

    finding = SimpleNamespace(value="1096", unit="days")
    assert _value_text(finding) == "1,096일"
    assert _value_text(SimpleNamespace(value="365", unit="days")) == "365일"
    assert _value_text(SimpleNamespace(value="2,500,000", unit="krw")) == "2,500,000원"
    assert _value_text(SimpleNamespace(value="미정", unit="days")) == "미정일"


def test_risk_finding_phrases_group_thousands_for_days() -> None:
    from src.app.services.copilot.risk_findings import _baseline_phrase, _value_phrase

    assert _value_phrase("1096", "days") == "1,096일"
    assert _baseline_phrase("1096", "days") == "1,096일"
    assert _value_phrase("90", "days") == "90일"
