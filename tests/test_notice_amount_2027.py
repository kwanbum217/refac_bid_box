"""2027년 용역 고시금액 인상과 공고일 연도 기준 적용 시험."""

from __future__ import annotations

import logging
from decimal import Decimal


def test_rule_table_has_2027_and_2028_notice_amount() -> None:
    from src.ml.notice_amount import (
        NOTICE_AMOUNT_BY_YEAR,
        RULE_NOTICE_AMOUNT_BY_YEAR,
        notice_amount_for_year,
    )

    assert notice_amount_for_year(2025) == 230_000_000
    assert notice_amount_for_year(2026) == 230_000_000
    assert notice_amount_for_year(2027) == 250_000_000
    assert notice_amount_for_year(2028) == 250_000_000
    assert RULE_NOTICE_AMOUNT_BY_YEAR[2027] == 250_000_000
    assert RULE_NOTICE_AMOUNT_BY_YEAR[2028] == 250_000_000
    assert NOTICE_AMOUNT_BY_YEAR[2027] == 250_000_000
    assert NOTICE_AMOUNT_BY_YEAR[2028] == 250_000_000
    assert NOTICE_AMOUNT_BY_YEAR[2026] == 230_000_000


def test_future_year_uses_latest_notice_amount_and_warns(caplog) -> None:
    from src.ml.notice_amount import notice_amount_for_year

    with caplog.at_level(logging.WARNING):
        assert notice_amount_for_year(2029) == 250_000_000
    assert "2029" in caplog.text


def test_institution_notice_band_follows_announcement_year() -> None:
    from src.app.services.evaluation_rules import INSTITUTION_RULES, resolve_score_params

    rule = next(r for r in INSTITUTION_RULES if r.rule_id == "SERVC_INST_MOLIT_20180104_GENERAL")
    old = resolve_score_params(rule, Decimal("240000000"), "2026-12-31", "")
    new = resolve_score_params(rule, Decimal("240000000"), "2027-01-01", "")

    assert old.price_band_index == 1
    assert new.price_band_index == 0
    assert new.price_band_label == "별표 1 · 고시금액 미만 일반용역"


def test_local_notice_band_follows_announcement_year() -> None:
    from src.app.services.evaluation_rules import LOCAL_RULES, resolve_score_params

    rule = next(r for r in LOCAL_RULES if r.rule_id == "SERVC_LOCAL_CHUNGNAM_20260713_ATTACH_03")
    old = resolve_score_params(rule, Decimal("240000000"), "2026-12-31", "")
    new = resolve_score_params(rule, Decimal("240000000"), "2027-01-01", "")

    assert old.price_band_index == 1
    assert new.price_band_index == 0
    assert new.price_band_label == "추정가격 고시금액 미만"


def test_institution_lwlt_uses_new_2027_notice_band() -> None:
    from src.app.services.evaluation_rules import resolve_evaluation_rule_from_raw_data

    method = "적격심사제-기타용역 추정가격 고시금액 이상"
    before = resolve_evaluation_rule_from_raw_data(
        "Servc",
        {
            "sucsfbidMthdNm": method,
            "bidNtceDt": "2026-12-31T23:59:00",
            "dminsttNm": "인천국제공항공사",
        },
        estimated_price=Decimal("240000000"),
    )
    after = resolve_evaluation_rule_from_raw_data(
        "Servc",
        {
            "sucsfbidMthdNm": method,
            "bidNtceDt": "2027-01-01T00:00:00",
            "dminsttNm": "인천국제공항공사",
        },
        estimated_price=Decimal("240000000"),
    )

    assert before.rule is not None
    assert before.effective_lwlt_rate == Decimal("80.495")
    assert after.rule is not None
    assert after.effective_lwlt_rate == Decimal("84.245")


def test_announcement_2026_with_2027_opening_stays_on_2026_amount() -> None:
    from src.app.services.evaluation_rules import resolve_evaluation_rule_from_raw_data

    result = resolve_evaluation_rule_from_raw_data(
        "Servc",
        {
            "sucsfbidMthdNm": "적격심사제-기타용역 추정가격 고시금액 이상",
            "bidNtceDt": "2026-12-31T23:59:00",
            "opengDt": "2027-01-05T10:00:00",
            "bidClseDt": "2027-01-04T10:00:00",
            "dminsttNm": "인천국제공항공사",
        },
        estimated_price=Decimal("240000000"),
    )

    assert result.effective_lwlt_rate == Decimal("80.495")


def test_missing_announcement_date_keeps_legacy_notice_band() -> None:
    from src.app.services.evaluation_rules import (
        INSTITUTION_RULES,
        resolve_evaluation_rule_from_raw_data,
        resolve_score_params,
    )

    rule = next(r for r in INSTITUTION_RULES if r.rule_id == "SERVC_INST_MOLIT_20180104_GENERAL")
    params = resolve_score_params(rule, Decimal("240000000"), None, "")
    assert params.price_band_index == 1

    result = resolve_evaluation_rule_from_raw_data(
        "Servc",
        {
            "sucsfbidMthdNm": "적격심사제-기타용역 추정가격 고시금액 이상",
            "dminsttNm": "인천국제공항공사",
        },
        estimated_price=Decimal("240000000"),
    )
    assert result.effective_lwlt_rate == Decimal("80.495")


def test_numeric_2_5eok_boundary_is_not_treated_as_notice_amount() -> None:
    from src.app.services.evaluation_rules import INSTITUTION_RULES, resolve_score_params

    rule = next(r for r in INSTITUTION_RULES if r.rule_id == "SERVC_INST_KHS_20240517_BURIAL")
    bands = rule.price_bands or ()
    numeric_index = next(i for i, b in enumerate(bands) if "2.5억원" in (b.label or ""))
    band = bands[numeric_index]
    assert band.upper_bound == Decimal("250000000")
    assert "고시금액" not in (band.label or "")

    selected = resolve_score_params(rule, Decimal("260000000"), "2027-01-01", "")
    assert selected.price_band_index == numeric_index + 1
    assert selected.price_band_label == bands[numeric_index + 1].label


def test_flat_zone_lookup_accepts_new_notice_amount_key() -> None:
    from src.app.services.evaluation_flat_zones import flat_zone_for

    rule_id = "SERVC_INST_KRC_20251001_LEASE"
    old = flat_zone_for(rule_id, Decimal("230000000"))
    new = flat_zone_for(rule_id, Decimal("250000000"))
    assert old is not None
    assert new == old
