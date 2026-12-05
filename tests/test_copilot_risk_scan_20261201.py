"""AI 입찰 코파일럿 3단계 독소조항 규칙 스캐너 시험.

첨부 텍스트(TextUnit)에서 지체상금률·하자담보책임기간·납기·일방적 과업 변경·
실적 제한을 규칙으로 찾아 법정 기준과 비교한 결과를 검증합니다. 새 심볼은
시험 함수 안에서 import 합니다.
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest
import yaml

from src.app.services.attachments.extract import TextUnit
from src.app.services.copilot.risk_scan import RULE_VERSION as CURRENT_RISK_VERSION

BASELINE_PATH = (
    Path(__file__).resolve().parents[1] / "data" / "reference" / "contract_risk_baselines.yaml"
)


def _units(*texts: str) -> list[TextUnit]:
    return [TextUnit("page", index, text) for index, text in enumerate(texts, start=1)]


def _scan(texts: list[TextUnit], **kwargs: str):
    from src.app.services.copilot.risk_scan import scan_risks

    return scan_risks(texts, **kwargs)


def _pick(findings: list, clause: str):
    matched = [finding for finding in findings if finding.clause == clause]
    assert len(matched) == 1, [finding.clause for finding in findings]
    return matched[0]


def test_delay_penalty_above_baseline_is_high() -> None:
    findings = _scan(
        _units("지체상금은 계약금액의 1천분의 2.0으로 한다."),
        contract_kind="service",
        contract_scope="national",
    )

    finding = _pick(findings, "delay_penalty")
    assert finding.value == Decimal("2.0")
    assert finding.baseline == Decimal("1.25")
    assert finding.unit == "per_mille_per_day"
    assert finding.level == "high"
    assert finding.method == "rule"
    assert finding.rule_version == CURRENT_RISK_VERSION
    assert finding.location == {"unit_type": "page", "index": 1}


def test_delay_penalty_equal_and_lower_levels() -> None:
    equal = _pick(
        _scan(
            _units("지체상금률은 1천분의 1.25이다."),
            contract_kind="service",
            contract_scope="national",
        ),
        "delay_penalty",
    )
    lower = _pick(
        _scan(
            _units("지연배상금은 계약금액의 1천분의 0.5로 한다."),
            contract_kind="service",
            contract_scope="national",
        ),
        "delay_penalty",
    )

    assert equal.level == "normal"
    assert equal.value == Decimal("1.25")
    assert lower.level == "info"
    assert lower.value == Decimal("0.5")


@pytest.mark.parametrize(
    ("sentence", "expected"),
    [
        ("지체상금률은 1천분의 0.75로 한다.", "0.75"),
        ("지연배상금은 1,000분의 1.25로 한다.", "1.25"),
        ("지체상금은 1.3/1000으로 계산한다.", "1.3"),
        ("지체상금률은 1일 0.05퍼센트로 한다.", "0.5"),
        ("지연배상금은 0.13%로 한다.", "1.3"),
    ],
)
def test_delay_penalty_normalizes_number_notations(sentence: str, expected: str) -> None:
    finding = _pick(
        _scan(_units(sentence), contract_kind="service", contract_scope="national"),
        "delay_penalty",
    )

    assert finding.value == Decimal(expected)
    assert finding.baseline == Decimal("1.25")


def test_scope_changes_baseline() -> None:
    text = _units("지체상금률은 1천분의 1.3이다.")

    national = _pick(
        _scan(text, contract_kind="service", contract_scope="national"), "delay_penalty"
    )
    local = _pick(_scan(text, contract_kind="service", contract_scope="local"), "delay_penalty")

    assert national.baseline == Decimal("1.25")
    assert national.level == "high"
    assert local.baseline == Decimal("1.3")
    assert local.level == "normal"


def test_defect_liability_service_has_no_legal_baseline() -> None:
    finding = _pick(
        _scan(
            _units("하자보수 기간은 준공일로부터 24개월로 한다."),
            contract_kind="service",
            contract_scope="national",
        ),
        "defect_liability",
    )

    assert finding.value == Decimal("24")
    assert finding.unit == "months"
    assert finding.baseline is None
    assert finding.level == "info"
    assert finding.message == "법정 기준 없음"


@pytest.mark.parametrize(
    ("sentence", "expected_months"),
    [
        ("하자담보책임기간은 3년으로 한다.", "36"),
        ("하자보수 기간은 1년 6개월로 한다.", "18"),
        ("하자담보 기간은 6개월이다.", "6"),
    ],
)
def test_defect_liability_normalizes_period_to_months(sentence: str, expected_months: str) -> None:
    finding = _pick(
        _scan(_units(sentence), contract_kind="goods", contract_scope="local"),
        "defect_liability",
    )

    assert finding.value == Decimal(expected_months)
    assert finding.unit == "months"
    assert finding.baseline is None


@pytest.mark.parametrize(
    ("sentence", "expected_days"),
    [
        ("사업은 착수일로부터 90일 이내에 완료하여야 한다.", "90"),
        ("계약기간은 계약일로부터 120일로 한다.", "120"),
    ],
)
def test_period_extracts_days_without_baseline(sentence: str, expected_days: str) -> None:
    finding = _pick(
        _scan(_units(sentence), contract_kind="service", contract_scope="national"),
        "period",
    )

    assert finding.value == Decimal(expected_days)
    assert finding.unit == "days"
    assert finding.baseline is None
    assert finding.level == "info"


def test_unilateral_change_phrase_is_caution() -> None:
    finding = _pick(
        _scan(
            _units("발주기관이 필요하다고 인정하는 경우 과업 내용을 변경할 수 있다."),
            contract_kind="service",
            contract_scope="national",
        ),
        "unilateral_change",
    )

    assert finding.level == "caution"
    assert finding.value is None
    assert finding.baseline is None


@pytest.mark.parametrize(
    "sentence",
    [
        "계약상대자는 이의를 제기할 수 없다.",
        "추가 비용 없이 과업을 수행하여야 한다.",
    ],
)
def test_unilateral_change_phrase_dictionary(sentence: str) -> None:
    finding = _pick(
        _scan(_units(sentence), contract_kind="service", contract_scope="national"),
        "unilateral_change",
    )

    assert finding.level == "caution"


def test_unilateral_change_negative() -> None:
    findings = _scan(
        _units("과업 내용은 발주기관과 협의하여 변경할 수 있다."),
        contract_kind="service",
        contract_scope="national",
    )

    assert findings == []


@pytest.mark.parametrize(
    ("sentence", "expected_won"),
    [
        ("최근 3년 이내 동일 사업 실적이 5억원 이상이어야 한다.", "500000000"),
        ("최근 2년간 실적 금액이 1,500만원 이상인 자", "15000000"),
        ("최근 1년 실적이 3,000,000원 이상인 자", "3000000"),
    ],
)
def test_performance_limit_extracts_amount_in_won(sentence: str, expected_won: str) -> None:
    finding = _pick(
        _scan(_units(sentence), contract_kind="service", contract_scope="national"),
        "performance_limit",
    )

    assert finding.value == Decimal(expected_won)
    assert finding.unit == "krw"
    assert finding.baseline is None
    assert finding.level == "info"


def test_unrelated_sentence_produces_no_finding() -> None:
    findings = _scan(
        _units("본 사업은 소프트웨어 개발 사업이다."),
        contract_kind="service",
        contract_scope="national",
    )

    assert findings == []


def test_table_cell_location_keeps_indices() -> None:
    class _CellUnit:
        unit_type = "table_cell"
        index = 7
        table_index = 2
        cell_index = 5

        def __init__(self, text: str) -> None:
            self.text = text

    findings = _scan(
        [_CellUnit("지체상금률은 1천분의 2.5로 한다.")],
        contract_kind="service",
        contract_scope="national",
    )

    finding = _pick(findings, "delay_penalty")
    assert finding.location == {
        "unit_type": "table_cell",
        "index": 7,
        "table_index": 2,
        "cell_index": 5,
    }


def test_same_sentence_is_deduplicated_but_different_sentences_are_kept() -> None:
    sentence = "지체상금률은 1천분의 2.0으로 한다."
    duplicated = _scan(
        _units(sentence, sentence),
        contract_kind="service",
        contract_scope="national",
    )
    distinct = _scan(
        _units(sentence, "지연배상금은 1천분의 3.0으로 한다."),
        contract_kind="service",
        contract_scope="national",
    )

    assert len(duplicated) == 1
    assert len(distinct) == 2


def test_output_has_no_legal_assertion_or_probability_wording() -> None:
    findings = _scan(
        _units(
            "지체상금은 1천분의 2.0으로 한다.",
            "하자보수 기간은 24개월로 한다.",
            "발주기관이 필요하다고 인정하는 경우 과업을 변경할 수 있다.",
            "최근 3년 실적이 5억원 이상이어야 한다.",
        ),
        contract_kind="service",
        contract_scope="national",
    )
    dumped = " ".join(f"{finding.message} {finding.quote}" for finding in findings)

    assert findings
    for forbidden in ("독소조항", "위법", "확률"):
        assert forbidden not in dumped


def test_quote_is_single_sentence_and_capped() -> None:
    long_tail = "가" * 300
    findings = _scan(
        _units(f"지체상금률은 1천분의 2.0으로 한다. {long_tail}"),
        contract_kind="service",
        contract_scope="national",
    )

    finding = _pick(findings, "delay_penalty")
    assert finding.quote == "지체상금률은 1천분의 2.0으로 한다."
    assert len(finding.quote) <= 200


def test_unknown_contract_kind_or_scope_is_rejected() -> None:
    from src.app.services.copilot.risk_scan import scan_risks

    with pytest.raises(ValueError):
        scan_risks(_units("지체상금 1천분의 1.0"), contract_kind="lease", contract_scope="national")
    with pytest.raises(ValueError):
        scan_risks(_units("지체상금 1천분의 1.0"), contract_kind="service", contract_scope="global")


def test_custom_baselines_override_defaults() -> None:
    finding = _pick(
        _scan(
            _units("지체상금률은 1천분의 1.25이다."),
            contract_kind="service",
            contract_scope="national",
            baselines={("delay_penalty", "national", "service"): Decimal("3.0")},
        ),
        "delay_penalty",
    )

    assert finding.baseline == Decimal("3.0")
    assert finding.level == "info"


def test_baseline_yaml_matches_research_report_values() -> None:
    document = yaml.safe_load(BASELINE_PATH.read_text(encoding="utf-8"))
    entries = document["entries"]

    assert entries
    for entry in entries:
        for field in ("clause", "contract_scope", "contract_kind", "value", "unit"):
            assert field in entry, entry
        for field in ("source_title", "article", "effective_date", "url", "quote"):
            assert entry.get(field), (field, entry)

    delay = {
        (entry["contract_scope"], entry["contract_kind"]): Decimal(str(entry["value"]))
        for entry in entries
        if entry["clause"] == "delay_penalty"
    }
    assert delay[("national", "service")] == Decimal("1.25")
    assert delay[("local", "service")] == Decimal("1.3")
    assert delay[("national", "construction")] == Decimal("0.5")
    assert delay[("local", "construction")] == Decimal("0.5")
    assert delay[("national", "goods_manufacture_purchase")] == Decimal("0.75")
    assert delay[("local", "goods_manufacture_purchase")] == Decimal("0.8")
    assert delay[("national", "transport_storage_grain_processing")] == Decimal("2.5")
    assert delay[("local", "transport_storage_grain_processing")] == Decimal("2.5")

    defect_entries = [entry for entry in entries if entry["clause"] == "defect_liability"]
    assert defect_entries
    for entry in defect_entries:
        assert entry["unit"] == "years"
        assert entry["contract_kind"].startswith("construction_")
    assert {entry["contract_scope"] for entry in defect_entries} == {"national", "local"}
