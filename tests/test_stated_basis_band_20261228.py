"""공고가 스스로 지목한 적용 기준과 단가 공고 금액 구간을 판정에 반영한다."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from src.app.services.evaluation_unit_price import stated_price_range
from src.app.services.method_reclass_rules import TextSegment, judge_notice_texts

FILE = "용역 입찰공고문.hwp"
PPS = "조달청 일반용역 적격심사 세부기준(조달청 공고 제2016-51호, 2016.4.26.)"
GB_BASIS = "경상북도 일반용역 등 적격심사 세부기준 (2020.11.30.개정)"
GB_SENTENCE = f"나. 적격심사 기준은 {GB_BASIS} (별표2 추정가격 5억원 미만)이 적용 됨."
GB_FALLBACK = f"나. 적격심사 기준은 {GB_BASIS} 사업예산 5억원 미만이 적용 됨."
GB_PRIMARY_TWO_EOK = f"나. 적격심사 기준은 {GB_BASIS} (별표2 추정가격 2억원 미만)이 적용 됨."
PPS_FACILITY_PRIMARY = "SERVC_QUAL_PRE_20250901_ATTACH_01"


def _decision(standard: str, rate: str, band: str = "추정가격 5억원 미만의 시설분야용역") -> str:
    return (
        f"낙찰자 결정방법: 예정가격 이하로서 낙찰하한율({rate}%) 이상 최저가 입찰자 순으로 "
        f"{standard} [별표 2] {band} 심사기준에 의거 적격심사를 하여 종합평점 85점 이상인 자를 "
        "낙찰자로 결정합니다."
    )


def _notice(*texts: str, file_name: str = FILE) -> list[TextSegment]:
    return [
        TextSegment(file_name, f"문단 {index}", text)
        for index, text in enumerate(["용역명: 청사 청소 및 경비 용역", *texts])
    ]


def _unit_quote_notice(*extra: str):
    return _notice(
        "1순위 낙찰자는 적격심사 후 최종 낙찰자로 선정됩니다.",
        *extra,
    )


def test_wage_pledge_local_citation_does_not_block_pps_facility_key() -> None:
    wage = (
        "1.인건비는 서울특별시 일반용역 적격심사 세부기준에 따라 “예정가격 산정시 적용한 "
        "노임(기본급 및 복리후생비 포함)에 낙찰률을 곱한 수준 이상의 임금”을 지급하겠습니다."
    )
    segments = _notice(_decision(PPS, "87.995"), wage)
    segments.append(TextSegment("근로조건 이행확약서.hwp", "문단 3", wage))

    verdict = judge_notice_texts(segments, notice_date=date(2026, 1, 28))

    assert verdict.verdict == "qualification"
    assert verdict.rule_key == PPS_FACILITY_PRIMARY
    assert verdict.pass_score == 85


@pytest.mark.parametrize(
    "non_award",
    [
        "서울특별시 일반용역 적격심사 세부기준 안내문을 첨부합니다.",
        "인건비는 서울특별시 일반용역 적격심사 세부기준에 따라 지급하겠습니다.",
    ],
)
def test_non_award_local_citation_does_not_block_pps_facility_key(non_award: str) -> None:
    verdict = judge_notice_texts(
        _notice(_decision(PPS, "87.995"), non_award), notice_date=date(2026, 1, 28)
    )

    assert verdict.rule_key == PPS_FACILITY_PRIMARY


def test_local_standard_in_award_clause_still_keeps_seoul_key() -> None:
    decision = (
        "가. 낙찰하한율은 87.745%입니다. 나. 낙찰자 결정은 서울특별시 일반용역 적격심사 "
        "세부기준 [별표1] 추정가격 2억원 미만인 용역 적격심사 세부기준에 의거 예정가격 이하로서 "
        "최저가 입찰자 순으로 심사하여 종합평점이 85점 이상인 입찰자를 낙찰자로 결정합니다."
    )

    verdict = judge_notice_texts(
        _notice(decision), notice_date=date(2026, 1, 12), estimated_price=150_000_000
    )

    assert verdict.verdict == "qualification"
    assert verdict.rule_key.startswith("SERVC_LOCAL_SEOUL_20240812_")
    assert verdict.pass_score == 85


def test_unit_price_quote_appends_stated_band_sentence() -> None:
    verdict = judge_notice_texts(
        _unit_quote_notice(GB_SENTENCE),
        notice_date=date(2026, 1, 7),
        estimated_price=149_273,
    )

    assert verdict.verdict == "qualification"
    assert stated_price_range(verdict.quote) == (Decimal("0"), Decimal("500000000"))
    assert "1순위 낙찰자는" in verdict.quote
    assert "추정가격 5억원 미만" in verdict.quote


def test_stated_band_sentence_is_not_added_to_total_price_notices() -> None:
    verdict = judge_notice_texts(
        _unit_quote_notice(GB_SENTENCE),
        notice_date=date(2026, 1, 7),
        estimated_price=170_000_000,
    )

    assert "1순위 낙찰자는" in verdict.quote
    assert stated_price_range(verdict.quote) is None


def test_estimated_price_sentence_wins_over_budget_sentence() -> None:
    verdict = judge_notice_texts(
        _unit_quote_notice(GB_FALLBACK, GB_PRIMARY_TWO_EOK),
        notice_date=date(2026, 1, 7),
        estimated_price=149_273,
    )

    assert stated_price_range(verdict.quote) == (Decimal("0"), Decimal("200000000"))
    assert "사업예산" not in verdict.quote


def test_budget_sentence_is_used_only_when_no_estimated_price_sentence() -> None:
    verdict = judge_notice_texts(
        _unit_quote_notice(GB_FALLBACK),
        notice_date=date(2026, 1, 7),
        estimated_price=149_273,
    )

    assert stated_price_range(verdict.quote) == (Decimal("0"), Decimal("500000000"))
    assert "사업예산 5억원 미만" in verdict.quote


def test_conflicting_band_sentences_are_not_added() -> None:
    verdict = judge_notice_texts(
        _unit_quote_notice(GB_SENTENCE, GB_PRIMARY_TWO_EOK),
        notice_date=date(2026, 1, 7),
        estimated_price=149_273,
    )

    assert "1순위 낙찰자는" in verdict.quote
    assert "경상북도 일반용역 등 적격심사 세부기준" not in verdict.quote
    assert stated_price_range(verdict.quote) is None


def test_attached_standard_annex_title_list_is_not_used() -> None:
    annex = TextSegment(
        "일반용역 적격심사 세부기준.hwp",
        "문단 2",
        f"1. 추정가격 2억원 미만인 용역에 적용합니다. {GB_BASIS}",
    )
    segments = _notice("1순위 낙찰자는 적격심사 후 최종 낙찰자로 선정됩니다.")
    segments.append(annex)
    verdict = judge_notice_texts(
        segments,
        notice_date=date(2026, 1, 7),
        estimated_price=149_273,
    )

    assert stated_price_range(verdict.quote) is None


def _raw(price: str = "270684", budget: str = "270684") -> dict[str, str]:
    return {
        "bidNtceDt": "2026-11-20 10:00:00",
        "bidNtceNm": "2027년 생활쓰레기 수집·운반 대행용역",
        "prearngPrceDcsnMthdNm": "복수예가",
        "sucsfbidMthdNm": "적격심사제-관리규정외 수기심사(총점입력)",
        "sucsfbidMthdCd": "낙030001",
        "sucsfbidLwltRate": "87.745",
        "srvceDivNm": "일반용역",
        "sucsfbidMthdAppStd": "관리규정외(기타)",
        "dminsttNm": "인천광역시 제물포구",
        "presmptPrce": price,
        "asigBdgtAmt": budget,
        "asignBdgtAmt": budget,
    }


@pytest.fixture(autouse=True)
def _pin_enabled(monkeypatch):
    from src.app.core.config import settings

    monkeypatch.setattr(settings, "MANUAL_EVAL_RECLASS_PIN_ENABLED", True, raising=False)


def _resolve_total(total: str, quote: str):
    from src.app.services.evaluation_rules import resolve_evaluation_rule_from_raw_data
    from src.app.services.method_reclass_store import MethodReclassification

    return resolve_evaluation_rule_from_raw_data(
        "Servc",
        _raw(),
        estimated_price=Decimal(total),
        method_reclass=MethodReclassification(
            "qualification", "SERVC_LOCAL_INCHEON_20251224_SIMPLE_LABOR", quote
        ),
    )


@pytest.mark.parametrize(
    ("total", "stated", "entered"),
    [
        ("999999999", "10억원 이상", "999,999,999원"),
        ("500000000", "5억원 미만", "500,000,000원"),
        ("600000000", "5억원 미만", "600,000,000원"),
    ],
)
def test_out_of_band_total_is_blocked_with_range_and_amount(
    total: str, stated: str, entered: str
) -> None:
    quote = (
        "1. 추정가격 10억원 이상인 일반용역"
        if stated == "10억원 이상"
        else "1. 추정가격 5억원 미만인 일반용역"
    )

    result = _resolve_total(total, quote)

    assert result.is_blocked is True
    assert result.block_reason_code == "ESTIMATED_PRICE_OUT_OF_STATED_BAND"
    assert stated in result.block_reason_message
    assert entered in result.block_reason_message


@pytest.mark.parametrize(
    ("total", "quote"),
    [
        ("1000000000", "1. 추정가격 10억원 이상인 일반용역"),
        ("199999999", "1. 추정가격 5억원 미만인 일반용역"),
        ("499999999", "1. 추정가격 5억원 미만 2억원 이상인 일반용역"),
    ],
)
def test_in_band_total_is_not_blocked_as_out_of_band(total: str, quote: str) -> None:
    result = _resolve_total(total, quote)

    assert result.block_reason_code != "ESTIMATED_PRICE_OUT_OF_STATED_BAND"


def test_out_of_band_total_keeps_manual_evaluation_block() -> None:
    from src.app.services.evaluation_rules import resolve_evaluation_rule

    result = resolve_evaluation_rule(
        category="Servc",
        prearng_prce_dcsn_mthd_nm="복수예가",
        sucsfbid_mthd_nm="적격심사제-관리규정외 수기심사(총점입력)",
        sucsfbid_lwlt_rate="87.745",
        sucsfbid_mthd_cd="낙030001",
        bid_ntce_dt=date(2025, 2, 17),
        region_name="경기도",
        raw_data={
            "presmptPrce": "300000",
            "sucsfbidMthdNm": "적격심사제-관리규정외 수기심사(총점입력)",
            "sucsfbidMthdCd": "낙030001",
            "sucsfbidLwltRate": "87.745",
            "srvceDivNm": "일반용역",
        },
        estimated_price=Decimal("600000000"),
        method_reclass_quote="1. 추정가격 2억원 미만인 일반용역",
    )

    assert result.is_blocked is True
    assert result.block_reason_code == "MANUAL_EVALUATION"


def test_out_of_band_total_keeps_not_qualification_method_block() -> None:
    from src.app.services.evaluation_rules import resolve_evaluation_rule_from_raw_data
    from src.app.services.method_reclass_store import MethodReclassification

    raw = _raw(price="887275", budget="976003")
    raw.update(
        {
            "bidNtceNm": "조직병리검사 용역",
            "sucsfbidMthdNm": "제한적최저가(낙찰하한율)-제한적최저가(낙찰하한율)",
            "srvceDivNm": "기술용역",
            "bidNtceDt": "2025-12-24 13:29:27",
        }
    )
    quote = "1. 추정가격 2억원 미만인 일반용역"
    result = resolve_evaluation_rule_from_raw_data(
        "Servc",
        raw,
        estimated_price=Decimal("600000000"),
        method_reclass=MethodReclassification("undetermined", None, quote),
    )

    assert result.is_blocked is True
    assert result.block_reason_code == "NOT_QUALIFICATION_METHOD"


def test_out_of_band_total_keeps_rule_regime_mismatch_block() -> None:
    from src.app.services.evaluation_rules import resolve_evaluation_rule_from_raw_data
    from src.app.services.method_reclass_store import MethodReclassification

    raw = {
        "srvceDivNm": "기술용역",
        "sucsfbidMthdNm": "적격심사제-추정가격이 10억원 이상인 P.Q대상 기술용역의 평가기준",
        "sucsfbidLwltRate": "79.9950",
        "bidNtceDt": "2022-10-31 10:00:00",
        "presmptPrce": "500000",
    }
    quote = "1. 추정가격 2억원 미만인 일반용역"
    result = resolve_evaluation_rule_from_raw_data(
        "Servc",
        raw,
        estimated_price=Decimal("600000000"),
        method_reclass=MethodReclassification("qualification", None, quote),
    )

    assert result.is_blocked is True
    assert result.block_reason_code == "RULE_REGIME_MISMATCH"
