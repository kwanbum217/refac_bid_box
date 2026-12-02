"""건설엔지니어링 적격심사 평탄 조항의 적격심사 분석 API 경로 시험.

정본: .orca/capsules/task_6359aacd4333/capsule.yaml.
규칙 키: SERVC_INST_MOLIT_20260605_CE_QUAL.

규칙 정의(PriceBand.flat_ratio·flat_score)는 이미 원문 값을 담고 있습니다. 이 시험은
분석 API 가 그 값을 읽어 ScoreTable 에 싣고, 구간별 상한 경계 이상 입찰률에서 고정
점수를 돌려주는지 확인합니다. 기존 평탄 표 규칙의 응답이 달라지지 않는지도 함께 봅니다.
새 심볼 import 는 시험 함수 안에서 하므로 기준 코드에서는 수집 오류가 아니라 단언
실패로 떨어집니다.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from types import SimpleNamespace

RULE_ID = "SERVC_INST_MOLIT_20260605_CE_QUAL"
METHOD = "일반용역"
TITLE = "건설엔지니어링 기본 및 실시설계 용역"
ANNOUNCED = "2026-07-01"
PRED_PRICE = Decimal("1000000000")

# (구간, 추정가격, B, k, T, 평탄 비율, 평탄 점수)
BANDS = (
    ("별표1 ①", 100_000_000, "70", "20", "95", "0.9025", "65"),
    ("별표1 ②", 500_000_000, "30", "2", "95", "0.925", "25"),
    ("별표1 ③", 1_500_000_000, "20", "2", "90", "0.95", "10"),
    ("별표1 ④", 4_000_000_000, "20", "2", "85", "0.975", "5"),
)

EXISTING_FLAT_RULES = (
    "SERVC_LOCAL_INCHEON_20251224_ATTACH_01",
    "SERVC_LOCAL_JEJU_20240101_ATTACH_01",
    "SERVC_LOCAL_GANGWON_20230611_ATTACH_01",
)


def _raw() -> dict:
    return {
        "dminsttCd": "1613000",
        "dminsttNm": "국토교통부",
        "ntceInsttCd": "1613000",
        "ntceInsttNm": "국토교통부",
        "sucsfbidMthdNm": METHOD,
        "bidNtceNm": TITLE,
        "bidNtceDt": ANNOUNCED,
    }


def _ce_rule(estimated_price: int):
    from src.app.services.evaluation_rules import resolve_evaluation_rule_from_raw_data

    result = resolve_evaluation_rule_from_raw_data(
        category="Servc",
        raw_data=_raw(),
        estimated_price=Decimal(str(estimated_price)),
    )
    assert not result.is_blocked, result.block_reason_message
    assert result.rule is not None
    return result.rule


def _bid() -> SimpleNamespace:
    return SimpleNamespace(presmpt_prce=None, base_amount=None, bid_ntce_dt=date(2026, 7, 1))


def _score_table(rule, estimated_price: int):
    from src.app.api.v1.evaluations import _score_table
    from src.app.schemas.evaluations import QualificationInput

    return _score_table(
        QualificationInput(),
        rule,
        _bid(),
        estimated_price=Decimal(str(estimated_price)),
        estimated_price_source="announcement",
    )


def _api_price_score(table, rate: str) -> Decimal:
    from src.app.api.v1.evaluations import ScenarioPrice, _evaluate_scenario
    from src.app.schemas.evaluations import QualificationInput

    result = _evaluate_scenario(
        ScenarioPrice(scenario_name="기본", scenario_type="base", pred_price=PRED_PRICE),
        PRED_PRICE * Decimal(rate),
        (Decimal("0"), Decimal("0"), Decimal("0")),
        QualificationInput(),
        table,
        False,
    )
    return Decimal(str(result.price_score))


def test_resolution_carries_flat_cap_fields_for_each_band() -> None:
    """ScoreParamResolution 이 선택된 구간의 원문 평탄 값을 돌려준다."""
    for band_name, price, _, _, _, flat_ratio, flat_score in BANDS:
        _, missing, _, resolution = _score_table(_ce_rule(price), price)
        assert missing == [], band_name
        assert getattr(resolution, "flat_ratio", None) == Decimal(flat_ratio), band_name
        assert getattr(resolution, "flat_score", None) == Decimal(flat_score), band_name


def test_api_score_table_applies_flat_cap_for_each_band() -> None:
    """분석 API 의 가격 점수가 구간별 상한 경계 이상에서 고정 점수를 쓴다."""
    from src.app.services.evaluation_scoring import calculate_price_score

    for band_name, price, b, k, _, flat_ratio, flat_score in BANDS:
        table, missing, _, _ = _score_table(_ce_rule(price), price)
        assert table is not None, band_name
        assert missing == [], band_name
        assert getattr(table, "flat_ratio", None) == Decimal(flat_ratio), band_name
        assert getattr(table, "flat_score", None) == Decimal(flat_score), band_name
        assert table.max_price_score == Decimal(b), band_name
        assert table.multiplier == Decimal(k), band_name

        uncapped = calculate_price_score(
            bid_price=PRED_PRICE * Decimal("0.99"),
            pred_price=PRED_PRICE,
            base_rate=table.base_rate,
            max_price_score=table.max_price_score,
            multiplier=table.multiplier,
        )
        assert uncapped.score != Decimal(flat_score), band_name
        assert _api_price_score(table, "0.99") == Decimal(flat_score), band_name


def test_api_score_table_keeps_existing_flat_zone_rules() -> None:
    """평탄 표에 등록된 기존 규칙 3개의 API 응답 값이 종전과 같다."""
    from src.app.services.evaluation_rules import LOCAL_RULES

    for rule_id in EXISTING_FLAT_RULES:
        rule = next(candidate for candidate in LOCAL_RULES if candidate.rule_id == rule_id)
        table, missing, _, _ = _score_table(rule, 700_000_000)
        assert table is not None, rule_id
        assert missing == [], rule_id
        assert table.max_price_score == Decimal("50"), rule_id
        assert table.multiplier == Decimal("2"), rule_id
        assert table.flat_ratio == Decimal("0.905"), rule_id
        assert table.flat_score == Decimal("45"), rule_id
        assert _api_price_score(table, "0.99") == Decimal("45"), rule_id


def test_resolution_flat_fields_stay_none_for_rules_without_flat() -> None:
    """평탄 조항이 없는 기존 규칙은 새 필드가 None 이라 결과가 바뀌지 않는다."""
    from src.app.services.evaluation_rules import LOCAL_RULES, resolve_score_params

    rule = next(
        candidate
        for candidate in LOCAL_RULES
        if candidate.rule_id == "SERVC_LOCAL_INCHEON_20251224_ATTACH_01"
    )
    resolution = resolve_score_params(rule, Decimal("700000000"), date(2025, 6, 1), None)
    # 인천 규칙은 평탄 표에 따로 등록되어 있어 규칙 선언에는 평탄이 없습니다.
    assert getattr(resolution, "flat_ratio", None) is None
    assert getattr(resolution, "flat_score", None) is None
