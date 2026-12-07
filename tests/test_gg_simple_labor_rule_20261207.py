"""경기도 일반용역 적격심사 별표 1-1(단순노무) 규칙 등록 시험.

정본 원문:
- data/sources/qualification/files/gg/53a88f2293de_gg_748_biapyo_table.txt:1-14
  (별표 1-1 배점한도 입찰가격 30/50/70/90, 투찰률 89.95% 이상 고정 평점
  25/45/65/85, 낙찰하한율 87.995%)
- data/sources/qualification/files/gg/0de2fbf8468c_gg_elis_hist005_att001_eqscripts.txt:2-5
  (평점 = 30/50/70/90 - 5 x |89/100 - 입찰가격/예정가격| x 100)
- data/sources/qualification/files/gg/f4ff4966bfc6_gg_g2b_748.txt:113
  (제8조 단서 단순노무 종합평점 95점 이상)

새 심볼 import 는 기준 코드에서 수집 오류가 아니라 단언 실패가 되도록 함수 안에서 합니다.
"""

from __future__ import annotations

from decimal import Decimal

RULE_ID = "SERVC_LOCAL_GG_20250808_ATTACH_1_1"

# 구간 순서(2억원 미만, 5억원 미만, 10억원 미만, 10억원 이상): B, 평탄 점수
_BANDS = (
    (Decimal("200000000"), Decimal("90"), Decimal("85")),
    (Decimal("500000000"), Decimal("70"), Decimal("65")),
    (Decimal("1000000000"), Decimal("50"), Decimal("45")),
    (None, Decimal("30"), Decimal("25")),
)


def _rule():
    from src.app.services.evaluation_rules import LOCAL_RULES

    match = next((rule for rule in LOCAL_RULES if rule.rule_id == RULE_ID), None)
    assert match is not None, RULE_ID
    return match


def test_band_values_match_printed_cells() -> None:
    """구간별 B·k·기준비율·평탄·하한율이 원문 셀과 일치한다."""
    rule = _rule()
    assert rule.service_type == "SIMPLE_LABOR"
    assert rule.region_code == "41"
    assert rule.effective_date == "2025-08-08"
    assert rule.lwlt_rate == Decimal("87.995")
    assert rule.price_bands is not None
    assert rule.threshold_bands is not None
    assert len(rule.price_bands) == len(_BANDS)
    for band, (upper, b, flat_score) in zip(rule.price_bands, _BANDS, strict=True):
        assert band.upper_bound == upper
        assert band.max_price_score == b
        assert band.multiplier == Decimal("5")
        assert band.base_rate == Decimal("0.89")
        assert band.lwlt_rate == Decimal("87.995")
        assert band.flat_ratio == Decimal("0.8995")
        assert band.flat_score == flat_score
    # 제8조 단서는 단순노무 종합평점을 전 구간 95점 이상으로 정한다.
    assert [(band.upper_bound, band.pass_threshold) for band in rule.threshold_bands] == [
        (None, Decimal("95"))
    ]


def test_lower_limit_derives_from_formula_as_88_percent() -> None:
    """원문 산식과 통과점수로 계산한 필요 투찰률이 인쇄 하한율 87.995% 와 맞는다."""
    rule = _rule()
    assert rule.price_bands is not None
    assert rule.threshold_bands is not None
    threshold = rule.threshold_bands[0].pass_threshold
    for band in rule.price_bands:
        # 평점 = B - k x (기준비율 - 투찰률) x 100 이 통과 최소 평점(T - (100 - B))과 만나는 점
        derived = band.base_rate - (Decimal("100") - threshold) / (Decimal("100") * band.multiplier)
        assert derived == Decimal("0.88")
        # 원문 관행(.995 표기)대로 소수 셋째 자리를 내림한 인쇄값
        assert band.lwlt_rate == Decimal("87.995")


def test_flat_zone_registered_for_every_band() -> None:
    from src.app.services.evaluation_flat_zones import flat_zone_for

    for upper, _b, flat_score in _BANDS:
        zone = flat_zone_for(RULE_ID, upper)
        assert zone is not None, upper
        assert zone.flat_ratio == Decimal("0.8995")
        assert zone.flat_score == flat_score


def test_annex_1_1_citation_resolves_to_new_key() -> None:
    from src.app.services.method_reclass_rules import TextSegment, judge_notice_texts

    verdict = judge_notice_texts(
        [
            TextSegment(
                "입찰공고문.pdf",
                "쪽 1",
                "적격심사기준은 경기도 일반용역 적격심사 세부기준지침 "
                "『별표1-1: 단순노무용역 적격심사 세부기준』을 적용한다. "
                "적격심사를 거쳐 낙찰자를 결정합니다.",
            )
        ]
    )
    assert verdict.verdict == "qualification"
    assert verdict.rule_key == RULE_ID


def test_existing_gyeonggi_rules_are_unchanged() -> None:
    """별표 1-2~1-6 등록값과 인용 해석이 그대로다."""
    from src.app.services.evaluation_rules import LOCAL_RULES

    rules = {rule.rule_id: rule for rule in LOCAL_RULES}
    expected = {
        "SERVC_LOCAL_GG_20250808_ATTACH_1_2": (
            "87.995",
            ["90", "50", "50", "30"],
            ["20", "4", "2", "1"],
        ),
        "SERVC_LOCAL_GG_20250808_ATTACH_1_3": (
            "84.245",
            ["70", "60", "50", "30"],
            ["20", "4", "2", "1"],
        ),
        "SERVC_LOCAL_GG_20250808_ATTACH_1_4": (
            "87.995",
            ["90", "70", "50", "30"],
            ["20", "20", "4", "4"],
        ),
    }
    for rule_id, (lwlt, scores, multipliers) in expected.items():
        rule = rules[rule_id]
        assert rule.lwlt_rate == Decimal(lwlt)
        assert rule.price_bands is not None
        assert [str(band.max_price_score) for band in rule.price_bands] == scores
        assert [str(band.multiplier) for band in rule.price_bands] == multipliers
    insurance = rules["SERVC_LOCAL_GG_20250808_ATTACH_1_5"]
    assert insurance.lwlt_rate == Decimal("47.995")
    assert insurance.price_bands is not None
    assert [str(band.multiplier) for band in insurance.price_bands] == ["0.375", "0.375"]
    general = rules["SERVC_LOCAL_GG_20250808_ATTACH_1_6"]
    assert general.lwlt_rate == Decimal("87.995")
