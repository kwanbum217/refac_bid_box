"""제주·충북·세종 시·도 정량평가 배점표의 값을 원문에서 손으로 옮긴 값과 대조합니다."""

import importlib
import importlib.util
from decimal import Decimal

import pytest

_MODULE = "src.app.services.evaluation_quant_local_jejucb"
_BAND_KEYS = ["under_200m", "200m_500m", "500m_1b", "over_1b"]

_JEJU = ("SERVC_LOCAL_JEJU_20240101_ATTACH_01", "SERVC_LOCAL_JEJU_20240101_SIMPLE_LABOR")
_CB = ("SERVC_LOCAL_CB_20231020_ATTACH_01", "SERVC_LOCAL_CB_20231020_SIMPLE_LABOR")
_SEJONG = "SERVC_LOCAL_SEJONG_20251201_ATTACH_02"


def _tables() -> dict:
    assert importlib.util.find_spec(_MODULE) is not None, "배점표 모듈이 없습니다."
    return importlib.import_module(_MODULE).REGION_TABLES


def _limits(table, band_key: str) -> dict[str, Decimal]:
    band = next(band for band in table.bands if band.band_key == band_key)
    return {item.item_key: item.limit for item in band.items}


def _decimals(**values: str) -> dict[str, Decimal]:
    return {key: Decimal(value) for key, value in values.items()}


def test_registers_only_target_rules():
    assert set(_tables()) == {*_JEJU, *_CB, _SEJONG}


@pytest.mark.parametrize("rule_id", [*_JEJU, *_CB, _SEJONG])
def test_bands_total_100_and_price_matches_registered_rule(rule_id):
    from src.app.services.evaluation_rules_local import LOCAL_RULES

    table = _tables()[rule_id]
    rule = next(rule for rule in LOCAL_RULES if rule.rule_id == rule_id)

    assert [band.band_key for band in table.bands] == _BAND_KEYS
    assert [band.upper_bound for band in table.bands] == [
        Decimal("200000000"),
        Decimal("500000000"),
        Decimal("1000000000"),
        None,
    ]
    for band in table.bands:
        limits = {item.item_key: item.limit for item in band.items}
        limits.pop("reputation")
        assert sum(limits.values()) == Decimal("100")

        # 구간 상한 바로 아래 금액에서 등록 규칙이 고르는 가격 배점과 같아야 합니다.
        probe = (band.upper_bound or Decimal("2000000000")) - 1
        price_band = next(
            price
            for price in rule.price_bands
            if price.upper_bound is None or probe < Decimal(price.upper_bound)
        )
        assert limits["price"] == Decimal(price_band.max_price_score)


@pytest.mark.parametrize(
    ("rule_id", "band_key", "expected"),
    [
        (_JEJU[0], "under_200m", _decimals(management="10", reputation="14", price="90")),
        (
            _JEJU[1],
            "500m_1b",
            _decimals(performance="30", management="20", reputation="14", price="50"),
        ),
        (
            _CB[0],
            "200m_500m",
            _decimals(
                performance="10",
                management="15",
                regional_participation="5",
                reputation="12",
                price="70",
            ),
        ),
        (_CB[1], "under_200m", _decimals(management="10", reputation="10", price="90")),
        (
            _SEJONG,
            "200m_500m",
            _decimals(management="25", reputation="4.75", labor_plan="5", price="70"),
        ),
        (
            _SEJONG,
            "over_1b",
            _decimals(
                performance="7",
                management="25",
                reputation="4.75",
                regional_participation="3",
                labor_plan="5",
                price="60",
            ),
        ),
    ],
)
def test_item_limits_match_source(rule_id, band_key, expected):
    assert _limits(_tables()[rule_id], band_key) == expected


@pytest.mark.parametrize(
    ("rule_id", "penalty", "region_auto"),
    [(_JEJU[0], "-15", False), (_CB[0], "-7", True), (_SEJONG, "-2", False)],
)
def test_reputation_penalty_and_region_rules(rule_id, penalty, region_auto):
    table = _tables()[rule_id]

    for band in table.bands:
        reputation = next(item for item in band.items if item.item_key == "reputation")
        assert reputation.limit_min == Decimal(penalty)
    assert table.region_auto is region_auto
    assert table.ability_includes_region is False


# 점수 순서는 2억 미만, 2억~5억, 5억~10억, 10억 이상입니다.
_JEJU_SCORES = {
    "AAA": "10 15 20 30",
    "AA+ AA0 AA-": "9.7 14.7 19.7 29.7",
    "A+": "9.5 14.5 19.5 29.5",
    "A0": "9.3 14.3 19.3 29.3",
    "A-": "9 14 19 29",
    "BBB+": "8.7 13.7 18.7 28.7",
    "BBB0": "8.5 13.5 18.5 28.5",
    "BBB-": "8.3 13.3 18.3 28.3",
    "BB+ BB0": "8 12 18 28",
    "BB-": "7.7 11.7 17.7 27.7",
    "B+ B0 B-": "7.5 11.5 17.5 27.5",
    "CCC+ CCC CCC- CC C D 없음": "7 10 15 25",
}
_CB_SCORES = {
    "AAA AA+ AA0 AA- A+ A0 A- BBB+ BBB0 BBB-": "10 15 20 30",
    "BB+ BB0": "10 15 20 29",
    "BB-": "9 14 19 28",
    "B+ B0 B-": "8 13 18 27",
    "CCC+ CCC CCC- CC C D 없음": "6 10 15 24",
}
_SEJONG_SCORES = {
    codes: " ".join([score] * 4)
    for codes, score in {
        "AAA AA+ AA0 AA- A+ A0 A-": "25",
        "BBB+": "24.8",
        "BBB0": "24.7",
        "BBB-": "24.6",
        "BB+ BB0": "24.5",
        "BB-": "24.3",
        "B+ B0 B-": "24",
        "CCC+ CCC CCC- CC C D 없음": "20",
    }.items()
}


@pytest.mark.parametrize(
    ("rule_id", "expected"),
    [(_JEJU[0], _JEJU_SCORES), (_CB[0], _CB_SCORES), (_SEJONG, _SEJONG_SCORES)],
)
def test_every_credit_grade_score(rule_id, expected):
    table = _tables()[rule_id]
    from src.app.services.evaluation_quant_local import find_local_credit_grade

    for codes, scores in expected.items():
        for code in codes.split():
            grade = find_local_credit_grade(table, code)
            assert grade is not None, code
            actual = [grade.score_for(key) for key in _BAND_KEYS]
            assert actual == [Decimal(value) for value in scores.split()], code


def test_every_item_and_table_cites_source_file():
    for table in _tables().values():
        assert "data/sources/qualification/files/" in table.source
        for band in table.bands:
            assert all(item.source == table.source for item in band.items)
