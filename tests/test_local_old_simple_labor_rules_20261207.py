"""경상북도·인천광역시 구판 단순노무용역 별표 등록 회귀 시험 (2026-12-07).

현행판 단순노무 키를 찾았지만 공고일이 현행판 시행일 이전이라 같은 시·도·세부유형의
구판 규칙이 없어 계산이 막힌 공고를, 구판 SIMPLE_LABOR 규칙으로 계산 가능하게 했는지
확인합니다. 새 심볼은 시험 함수 안에서 import 합니다.
"""

from datetime import date
from decimal import Decimal


def test_gb_old_simple_labor_rule_registered():
    from src.app.services.evaluation_rules_local import LOCAL_RULES

    rule = next(
        (item for item in LOCAL_RULES if item.rule_id == "SERVC_LOCAL_GB_20241212_ATTACH_02"),
        None,
    )
    assert rule is not None
    assert rule.service_type == "SIMPLE_LABOR"
    assert rule.region_code == "47"
    assert rule.effective_date == "2024-12-12"
    assert rule.superseded_date == "2026-01-08"
    assert rule.lwlt_rate == Decimal("87.745")
    bands = [
        (band.upper_bound, band.max_price_score, band.multiplier, band.base_rate)
        for band in rule.price_bands
    ]
    assert bands == [
        (Decimal("500000000"), Decimal("70"), Decimal("20"), Decimal("0.88")),
        (None, Decimal("50"), Decimal("20"), Decimal("0.88")),
    ]
    assert [band.pass_threshold for band in rule.threshold_bands] == [Decimal("95")]


def test_incheon_old_simple_labor_rule_registered():
    from src.app.services.evaluation_rules_local import LOCAL_RULES

    rule = next(
        (
            item
            for item in LOCAL_RULES
            if item.rule_id == "SERVC_LOCAL_INCHEON_20241204_SIMPLE_LABOR"
        ),
        None,
    )
    assert rule is not None
    assert rule.service_type == "SIMPLE_LABOR"
    assert rule.region_code == "28"
    assert rule.effective_date == "2024-12-04"
    assert rule.superseded_date == "2025-12-24"
    assert rule.lwlt_rate == Decimal("87.745")
    bands = [(band.upper_bound, band.max_price_score, band.multiplier) for band in rule.price_bands]
    assert bands == [
        (Decimal("200000000"), Decimal("90"), Decimal("20")),
        (Decimal("500000000"), Decimal("70"), Decimal("20")),
        (Decimal("1000000000"), Decimal("50"), Decimal("20")),
        (None, Decimal("30"), Decimal("20")),
    ]
    assert [band.pass_threshold for band in rule.threshold_bands] == [Decimal("95")]


def test_2025_gb_notice_pins_old_simple_labor_rule():
    from src.app.services.evaluation_rules import _local_rule_for_reclass_key

    rule = _local_rule_for_reclass_key("SERVC_LOCAL_GB_20260108_ATTACH_01", date(2025, 12, 8))
    assert rule is not None
    assert rule.rule_id == "SERVC_LOCAL_GB_20241212_ATTACH_02"


def test_2025_incheon_notice_pins_old_simple_labor_rule():
    from src.app.services.evaluation_rules import _local_rule_for_reclass_key

    rule = _local_rule_for_reclass_key(
        "SERVC_LOCAL_INCHEON_20251224_SIMPLE_LABOR", date(2025, 12, 8)
    )
    assert rule is not None
    assert rule.rule_id == "SERVC_LOCAL_INCHEON_20241204_SIMPLE_LABOR"


def test_2026_gb_notice_keeps_current_simple_labor_rule():
    from src.app.services.evaluation_rules import _local_rule_for_reclass_key

    rule = _local_rule_for_reclass_key("SERVC_LOCAL_GB_20260108_ATTACH_01", date(2026, 3, 1))
    assert rule is not None
    assert rule.rule_id == "SERVC_LOCAL_GB_20260108_ATTACH_01"


def test_gb_2025_notice_calculation_unblocked(monkeypatch):
    from src.app.core.config import settings
    from src.app.services.evaluation_rules import resolve_evaluation_rule_from_raw_data

    monkeypatch.setattr(settings, "MANUAL_EVAL_RECLASS_PIN_ENABLED", True, raising=False)
    raw_data = {
        "bidNtceDt": "2025-12-08 09:21:52",
        "prearngPrceDcsnMthdNm": "복수예가",
        "sucsfbidMthdNm": "적격심사제-관리규정외 수기심사(총점입력)",
        "sucsfbidMthdCd": "낙030001",
        "sucsfbidLwltRate": "87.745",
        "srvceDivNm": "일반용역",
        "sucsfbidMthdAppStd": "관리규정외(기타)",
        "dminsttCd": "5220000",
        "dminsttNm": "경상북도 칠곡군",
        "presmptPrce": "250909091",
    }
    result = resolve_evaluation_rule_from_raw_data(
        category="Servc",
        raw_data=raw_data,
        region_code="47",
        region_name="경상북도",
        estimated_price="250909091",
        method_reclass="qualification",
        method_reclass_rule_key="SERVC_LOCAL_GB_20260108_ATTACH_01",
    )
    assert not result.is_blocked
    assert result.rule is not None
    assert result.rule.rule_id == "SERVC_LOCAL_GB_20241212_ATTACH_02"
    assert result.rule.lwlt_rate == Decimal("87.745")


def test_incheon_2025_notice_calculation_unblocked(monkeypatch):
    from src.app.core.config import settings
    from src.app.services.evaluation_rules import resolve_evaluation_rule_from_raw_data

    monkeypatch.setattr(settings, "MANUAL_EVAL_RECLASS_PIN_ENABLED", True, raising=False)
    raw_data = {
        "bidNtceDt": "2025-12-08 18:03:06",
        "prearngPrceDcsnMthdNm": "복수예가",
        "sucsfbidMthdNm": "적격심사제-관리규정외 수기심사(총점입력)",
        "sucsfbidMthdCd": "낙030001",
        "sucsfbidLwltRate": "87.745",
        "srvceDivNm": "일반용역",
        "sucsfbidMthdAppStd": "관리규정외(기타)",
        "dminsttCd": "3530000",
        "dminsttNm": "인천광역시 남동구",
        "presmptPrce": "245220000",
    }
    result = resolve_evaluation_rule_from_raw_data(
        category="Servc",
        raw_data=raw_data,
        region_code="28",
        region_name="인천광역시",
        estimated_price="245220000",
        method_reclass="qualification",
        method_reclass_rule_key="SERVC_LOCAL_INCHEON_20251224_SIMPLE_LABOR",
    )
    assert not result.is_blocked
    assert result.rule is not None
    assert result.rule.rule_id == "SERVC_LOCAL_INCHEON_20241204_SIMPLE_LABOR"
    assert result.rule.lwlt_rate == Decimal("87.745")


def test_old_simple_labor_flat_zones():
    from src.app.services.evaluation_flat_zones import flat_zone_for

    gb_under = flat_zone_for("SERVC_LOCAL_GB_20241212_ATTACH_02", "500000000")
    gb_over = flat_zone_for("SERVC_LOCAL_GB_20241212_ATTACH_02", None)
    assert gb_under is not None
    assert gb_under.flat_ratio == Decimal("0.8825")
    assert gb_under.flat_score == Decimal("65")
    assert gb_over is not None
    assert gb_over.flat_score == Decimal("45")

    incheon_under_2 = flat_zone_for("SERVC_LOCAL_INCHEON_20241204_SIMPLE_LABOR", "200000000")
    incheon_over_10 = flat_zone_for("SERVC_LOCAL_INCHEON_20241204_SIMPLE_LABOR", None)
    assert incheon_under_2 is not None
    assert incheon_under_2.flat_score == Decimal("85")
    assert incheon_over_10 is not None
    assert incheon_over_10.flat_score == Decimal("25")
