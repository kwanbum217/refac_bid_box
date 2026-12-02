"""건설엔지니어링 적격심사 규칙(국토교통부훈령 제1953호) 시험.

정본: .cache/r5_ref/unregistered_quant_criteria_survey_20261203.md 3.1, 5.
규칙 키: SERVC_INST_MOLIT_20260605_CE_QUAL.

별표1 의 4구간(T·B·k·기준비율)과 각 구간의 "입찰가격이 예정가격의 X% 이상이면
가격평점 Y점" 평탄 조항을 원문 값으로 고정합니다. 새 심볼은 시험 함수 안에서 가져와
기준 코드에서 수집 오류(collection_only)가 아니라 단언 실패로 떨어지게 합니다.
"""

from __future__ import annotations

from decimal import Decimal

RULE_ID = "SERVC_INST_MOLIT_20260605_CE_QUAL"
METHOD = "일반용역"
TITLE = "건설엔지니어링 기본 및 실시설계 용역"
ANNOUNCED = "2026-07-01"

# (구간, 추정가격, B, k, T, 기준비율, 평탄 비율, 평탄 점수)
BANDS = (
    ("별표1 ①", 100_000_000, "70", "20", "95", "0.90", "0.9025", "65"),
    ("별표1 ②", 500_000_000, "30", "2", "95", "0.90", "0.925", "25"),
    ("별표1 ③", 1_500_000_000, "20", "2", "90", "0.90", "0.95", "10"),
    ("별표1 ④", 4_000_000_000, "20", "2", "85", "0.90", "0.975", "5"),
)


def _raw(title: str = TITLE) -> dict:
    return {
        "dminsttCd": "1613000",
        "dminsttNm": "국토교통부",
        "ntceInsttCd": "1613000",
        "ntceInsttNm": "국토교통부",
        "sucsfbidMthdNm": METHOD,
        "bidNtceNm": title,
        "bidNtceDt": ANNOUNCED,
    }


def _resolve(estimated_price: int = 100_000_000):
    from src.app.services.evaluation_rules import resolve_evaluation_rule_from_raw_data

    return resolve_evaluation_rule_from_raw_data(
        category="Servc",
        raw_data=_raw(),
        estimated_price=Decimal(str(estimated_price)),
    )


def _score(rule, estimated_price: int, rate: str):
    from src.app.services.evaluation_rules import resolve_score_params
    from src.app.services.evaluation_scoring import calculate_price_score

    resolution = resolve_score_params(rule, Decimal(str(estimated_price)), ANNOUNCED, METHOD)
    band = rule.price_bands[resolution.price_band_index]
    result = calculate_price_score(
        bid_price=Decimal("1000000000") * Decimal(rate),
        pred_price=Decimal("1000000000"),
        base_rate=resolution.base_rate,
        max_price_score=resolution.max_price_score,
        multiplier=resolution.multiplier,
        flat_ratio=getattr(band, "flat_ratio", None),
        flat_score=getattr(band, "flat_score", None),
    )
    return resolution, band, result


def test_rule_is_registered_and_selected_for_construction_engineering() -> None:
    """국토교통부 건설엔지니어링 공고에서 이 규칙이 선택된다."""
    result = _resolve()
    assert not result.is_blocked, result.block_reason_message
    assert result.rule is not None
    assert result.rule.rule_id == RULE_ID
    assert result.rule.effective_date == "2026-06-05"
    assert result.rule.institution_name == "국토교통부"
    assert "건설엔지니어링" in result.rule.table_name
    assert result.rule.patterns == ("건설엔지니어링",)
    assert result.rule.quant_basis == "AGENCY_DOCUMENT_NOT_LOADED"


def test_price_band_boundaries_use_notice_amount_and_ten_thirty_eok() -> None:
    """고시금액 직전·직후, 10억원, 30억원 경계가 원문 구간을 고른다."""
    from src.ml.notice_amount import notice_amount_for_year

    rule = _resolve().rule
    assert rule is not None
    notice_amount = Decimal(str(notice_amount_for_year(2026)))

    cases = (
        (notice_amount - 1, 0),
        (notice_amount, 1),
        (Decimal("1000000000"), 2),
        (Decimal("3000000000"), 3),
    )
    for price, expected_index in cases:
        resolution = resolve_score_params_for(rule, price)
        assert resolution.price_band_index == expected_index, price
        band_name, _, b, k, t, base_rate, _, _ = BANDS[expected_index]
        assert resolution.max_price_score == Decimal(b), band_name
        assert resolution.multiplier == Decimal(k), band_name
        assert resolution.pass_threshold == Decimal(t), band_name
        assert resolution.base_rate == Decimal(base_rate), band_name
        assert band_name in (resolution.price_band_label or "")


def test_notice_amount_boundary_follows_announcement_year() -> None:
    """고시금액 경계는 하드코딩이 아니라 공고일 연도 값으로 움직인다."""
    from src.ml.notice_amount import notice_amount_for_year

    rule = _resolve().rule
    assert rule is not None
    price = Decimal("225000000")

    resolution_2024 = resolve_score_params_for(rule, price, announced="2024-07-01")
    resolution_2025 = resolve_score_params_for(rule, price, announced="2025-07-01")

    assert Decimal(str(notice_amount_for_year(2024))) == Decimal("220000000")
    assert Decimal(str(notice_amount_for_year(2025))) == Decimal("230000000")
    # 2024년 고시금액 2.2억 이상이면 ②구간, 2025년 고시금액 2.3억 미만이면 ①구간입니다.
    assert resolution_2024.price_band_index == 1
    assert resolution_2024.max_price_score == Decimal("30")
    assert resolution_2025.price_band_index == 0
    assert resolution_2025.max_price_score == Decimal("70")


def test_price_score_matches_original_formula_and_cap() -> None:
    """산식과 상한 조항이 원문 값과 같다(상한 위 투찰률 포함)."""
    rule = _resolve().rule
    assert rule is not None

    # (구간, 입찰률, 기대 가격평점). 88%·90%·상한 경계·상한 위를 함께 본다.
    cases = (
        (0, "0.88", "30"),
        (0, "0.90", "70"),
        (0, "0.9025", "65"),
        (0, "0.91", "65"),
        (0, "0.95", "65"),
        (1, "0.88", "26"),
        (1, "0.90", "30"),
        (1, "0.925", "25"),
        (1, "0.93", "25"),
        (1, "0.95", "25"),
        (2, "0.88", "16"),
        (2, "0.90", "20"),
        (2, "0.95", "10"),
        (2, "0.96", "10"),
        (3, "0.88", "16"),
        (3, "0.90", "20"),
        (3, "0.975", "5"),
        (3, "0.98", "5"),
    )
    for index, rate, expected in cases:
        _, _, result = _score(rule, BANDS[index][1], rate)
        assert result.score == Decimal(expected), (index, rate)
        assert result.raw_score <= result.score, (index, rate)


def test_flat_cap_fields_are_declared_with_original_values() -> None:
    """평탄 비율·점수 필드가 원문 인쇄값을 그대로 담는다."""
    rule = _resolve().rule
    assert rule is not None
    assert len(rule.price_bands) == 4
    for index, (_, _, _, _, _, _, flat_ratio, flat_score) in enumerate(BANDS):
        band = rule.price_bands[index]
        assert getattr(band, "flat_ratio", None) == Decimal(flat_ratio), index
        assert getattr(band, "flat_score", None) == Decimal(flat_score), index
        assert Decimal(flat_score) <= band.max_price_score, index
        assert Decimal(flat_ratio) > band.base_rate, index


def test_pass_thresholds_and_sources_match_original() -> None:
    """4구간 T 값과 출처 문자열에 훈령 호수·별표1 구간 표기가 있다."""
    rule = _resolve().rule
    assert rule is not None
    for index, (band_name, price, _, _, t, _, _, _) in enumerate(BANDS):
        resolution = resolve_score_params_for(rule, Decimal(str(price)))
        assert resolution.pass_threshold == Decimal(t), band_name
        band = rule.price_bands[index]
        source = band.source or ""
        assert "훈령 제1953호" in source, band_name
        assert band_name in source, band_name
    assert "훈령 제1953호" in rule.source


def resolve_score_params_for(rule, price, *, announced: str = ANNOUNCED):
    """시험 안에서 규칙·추정가격으로 점수 파라미터를 구합니다."""
    from src.app.services.evaluation_rules import resolve_score_params

    return resolve_score_params(rule, price, announced, METHOD)
