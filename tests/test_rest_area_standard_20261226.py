"""국토관리사무소 졸음쉼터 청소용역 적격심사 세부기준(전주 2026, 순천 2025) 등록 시험.

문장은 docs/analysis/rest_area_standard_20261226.md 의 실제 공고·첨부 인용입니다.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from src.app.services.evaluation_rules import (
    quant_band_scored_limit_total,
    quant_score_table_for_rule,
    resolve_evaluation_rule_from_raw_data,
    resolve_score_params,
    rule_for_key,
)
from src.app.services.method_reclass_rules import TextSegment, judge_notice_texts

JEONJU_ID = "SERVC_INST_JEONJU_REST_AREA_20261201_ATTACH_01"
SUNCHEON_ID = "SERVC_INST_SUNCHEON_REST_AREA_20250101_ATTACH_01"

JEONJU_NOTICE = "용역 입찰 공고(국도1호선 완주 이서 상개졸음쉼터 등 4개소 청소용역).hwpx"
JEONJU_CLAUSE = (
    "나. 낙찰자는 예정가격 이하로서 최저가 입찰자순으로 우리 사무소에서 자체 마련한 "
    "「2026년 졸음쉼터 청소용역 적격심사 세부기준」(익산지방국토관리청홈페이지/전주국토/공지사항)에 "
    "따라 심사, 평가하여 종합평점이 85점 이상인 자로 결정하며"
)
JEONJU_BOTH = (
    "라. 본 용역은 「조달청 일반용역 적격심사 세부기준」 및 우리 사무소에서 자체 마련한 "
    "「2026년 졸음쉼터 청소용역 적격심사 세부기준」이 적용되는 입찰입니다."
)
PPS_ONLY = (
    "나. 낙찰자는 예정가격 이하로서 최저가 입찰자순으로 조달청 일반용역 적격심사 세부기준 "
    "[별표 2]에 따라 심사, 평가하여 종합평점이 85점 이상인 자로 결정합니다."
)
SUNCHEON_STANDARD = "'25년 시설물 청소용역 사업수행능력 평가기준(안).hwpx"
SUNCHEON_PURPOSE = (
    "이 기준은 기획재정부 계약예규의 「적격심사기준」제6조에 따라 조달청 일반용역 적격심사 "
    "세부기준(조달청 공고 제2023-53, 2023. 3. 2.)을 기초로 순천국토관리사무소에서 집행하는 "
    "청소용역 입찰의 낙찰자 결정에 적용할 적격심사 세부기준(이하 “세부기준”이라 한다)을 정함을 "
    "목적으로 한다."
)
SUNCHEON_DECISION = "1. 최저가 입찰자에 대한 심사결과 종합평점이 85점 이상이면 낙찰자로 결정한다."
NAMWON_NOTICE = "공고안 제2025-63호[국도27호선 임실 강진 학석(상) 졸음쉼터 등 5개소 청소용역].hwpx"
NAMWON_CLAUSE = (
    "나. 당해 용역은 적격심사 대상용역으로서 예정가격이하로서 최저가격으로 입찰한 자 순으로 "
    "국토교통부“용역적격심사 및 협상에 의한 낙찰자 결정기준”및 우리 사무소“시설물 청소용역 "
    "적격심사 세부평가기준(졸음쉼터 청소용역)”에 의해 심사, 평가하여 종합평점이 85점 이상인 "
    "자를 낙찰자로 결정합니다."
)


def _key(*docs: tuple[str, str], notice_date: date) -> str | None:
    segments = [TextSegment(name, f"para{i}", text) for i, (name, text) in enumerate(docs, 1)]
    return judge_notice_texts(segments, notice_date=notice_date).rule_key


def _jeonju(clause: str = JEONJU_CLAUSE, notice_date: date = date(2026, 12, 17)) -> str | None:
    return _key((JEONJU_NOTICE, clause), notice_date=notice_date)


def _suncheon(notice_date: date = date(2025, 2, 25), purpose: str = SUNCHEON_PURPOSE) -> str | None:
    return _key(
        (SUNCHEON_STANDARD, purpose),
        (SUNCHEON_STANDARD, SUNCHEON_DECISION),
        notice_date=notice_date,
    )


def test_cited_office_rule_is_assigned() -> None:
    assert _jeonju() == JEONJU_ID
    assert (
        _key(
            (JEONJU_NOTICE, JEONJU_BOTH),
            (JEONJU_NOTICE, JEONJU_CLAUSE),
            notice_date=date(2026, 12, 17),
        )
        == JEONJU_ID
    )
    assert _suncheon() == SUNCHEON_ID


def test_other_years_offices_and_pps_are_not_assigned() -> None:
    assert _jeonju() == JEONJU_ID
    assert _suncheon() == SUNCHEON_ID
    assert _jeonju(notice_date=date(2027, 1, 1)) is None
    assert _jeonju(notice_date=date(2026, 11, 30)) != JEONJU_ID
    assert _jeonju(JEONJU_CLAUSE.replace("2026년", "2025년"), date(2025, 12, 9)) != JEONJU_ID
    assert _jeonju(JEONJU_CLAUSE.replace("전주국토", "남원국토")) != JEONJU_ID
    assert _jeonju(PPS_ONLY) != JEONJU_ID
    assert _suncheon(notice_date=date(2024, 12, 31)) != SUNCHEON_ID
    assert _suncheon(notice_date=date(2026, 3, 17)) != SUNCHEON_ID
    assert _suncheon(purpose=SUNCHEON_PURPOSE.replace("순천", "광주")) != SUNCHEON_ID
    assert (
        _key(
            (NAMWON_NOTICE, PPS_ONLY),
            (SUNCHEON_STANDARD, SUNCHEON_PURPOSE),
            notice_date=date(2025, 3, 6),
        )
        != SUNCHEON_ID
    )
    assert _key((NAMWON_NOTICE, NAMWON_CLAUSE), notice_date=date(2025, 3, 6)) is None


@pytest.mark.parametrize(
    ("rule_id", "office", "announced", "lwlt"),
    [
        (JEONJU_ID, "전주국토관리사무소", "2026-12-17", "89.995"),
        (SUNCHEON_ID, "순천국토관리사무소", "2025-02-25", "87.995"),
    ],
)
@pytest.mark.parametrize(
    ("price", "max_score", "flat_score"),
    [("97640000", "70", "55"), ("500000000", "60", "45")],
)
def test_reclassified_lowest_price_notice_uses_office_rule(
    rule_id: str,
    office: str,
    announced: str,
    lwlt: str,
    price: str,
    max_score: str,
    flat_score: str,
) -> None:
    result = resolve_evaluation_rule_from_raw_data(
        category="Servc",
        raw_data={
            "bidNtceNo": "R26BK01912719",
            "bidNtceDt": announced,
            "bidNtceNm": "졸음쉼터 청소용역",
            "prearngPrceDcsnMthdNm": "복수예가",
            "sucsfbidMthdNm": "제한적최저가(낙찰하한율)-제한적최저가(낙찰하한율)",
            "sucsfbidMthdCd": "낙030022",
            "sucsfbidLwltRate": lwlt,
            "srvceDivNm": "일반용역",
            "presmptPrce": price,
            "dminsttNm": f"국토교통부 익산지방국토관리청 {office}",
        },
        method_reclass="qualification",
        method_reclass_rule_key=rule_id,
    )
    assert result.rule is not None
    assert result.rule.rule_id == rule_id
    assert result.effective_lwlt_rate == Decimal(lwlt)
    params = resolve_score_params(result.rule, price, announced, "적격심사제")
    assert params.max_price_score == Decimal(max_score)
    band = result.rule.price_bands[params.price_band_index]
    assert (band.multiplier, band.base_rate) == (Decimal("5"), Decimal("0.91"))
    assert (band.flat_ratio, band.flat_score) == (Decimal("0.94"), Decimal(flat_score))
    assert {item.pass_threshold for item in result.rule.threshold_bands} == {Decimal("85")}
    # 전주는 원문과 공고문 모두 하한율을 인쇄하지 않고, 순천은 공고문이 인쇄합니다.
    assert band.lwlt_rate == (Decimal("87.995") if rule_id == SUNCHEON_ID else None)


@pytest.mark.parametrize("rule_id", [JEONJU_ID, SUNCHEON_ID])
def test_quant_table_bands(rule_id: str) -> None:
    rule = rule_for_key(rule_id)
    assert rule is not None
    table = quant_score_table_for_rule(rule)
    assert table is not None
    limits = {
        band.band_key: {item.item_key: item.limit for item in band.items} for band in table.bands
    }
    under, over = limits["under_500m"], limits["over_500m"]
    assert "performance" not in under
    assert (under["management"], under["labor_plan"], under["price"]) == (20, 10, 70)
    assert (over["performance"], over["management"], over["labor_plan"], over["price"]) == (
        20,
        10,
        10,
        60,
    )
    for band in table.bands:
        assert quant_band_scored_limit_total(band) == band.total_limit == Decimal("100")
