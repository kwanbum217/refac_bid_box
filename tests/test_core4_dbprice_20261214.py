"""공고 문서에 금액이 없을 때 공고 API 추정가격으로 잔여 규칙 행을 고르는지 확인합니다.

사용자 결정(2026-12-14): R26BK01889880(대전문화재단)은 공고문이 하한율 87.745%·통과점수
95점만 밝히고 추정가격을 적지 않았습니다. API 추정가격 257,572,727원은 2억~5억원
구간이고, 대전 별표 6 에서 이 구간의 87.745% 는 단순노무 행에만 있습니다.
"""

from __future__ import annotations

from datetime import date

CITATION = (
    "나. 「지방자치단체를 당사자로 하는 계약에 관한 법률 시행령」,「지방자치단체 입찰 시 "
    "낙찰자결정기준」,「대전광역시 일반용역 적격심사 세부기준」에 의하여 예정가격 이하로서 "
    "최저가격(87.745%이상)으로 입찰한 자 순으로 적격심사 하여 종합평점 95점 이상 획득한 "
    "자를 낙찰자로 결정 합니다."
)
NOTICE_DATE = date(2026, 12, 9)


def _segments():
    from src.app.services.method_reclass_rules import TextSegment

    return [TextSegment(file_name="과업지시서.hwp", location="쪽 4", text=CITATION)]


def test_estimated_price_selects_simple_labor_row() -> None:
    from src.app.services.method_reclass_rules import judge_notice_texts

    verdict = judge_notice_texts(_segments(), notice_date=NOTICE_DATE, estimated_price=257_572_727)
    assert verdict.rule_key == "SERVC_LOCAL_DAEJEON_20260101_SIMPLE_LABOR"


def test_without_estimated_price_no_key() -> None:
    from src.app.services.method_reclass_rules import judge_notice_texts

    assert judge_notice_texts(_segments(), notice_date=NOTICE_DATE).rule_key is None


def test_estimated_price_scope_does_not_leak() -> None:
    from src.app.services.method_reclass_rules import judge_notice_texts

    judge_notice_texts(_segments(), notice_date=NOTICE_DATE, estimated_price=257_572_727)
    assert judge_notice_texts(_segments(), notice_date=NOTICE_DATE).rule_key is None


def test_batch_reads_presmpt_prce() -> None:
    from scripts.reclass_batch import NoticeTarget, _estimated_price

    def target(value):
        return NoticeTarget("R", "000", "servc", "", {"presmptPrce": value})

    assert _estimated_price(target("257572727")) == 257_572_727
    assert _estimated_price(target("")) is None
    assert _estimated_price(target("0")) is None
    assert _estimated_price(target(None)) is None
