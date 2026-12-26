"""강원 공고가 생활폐기물 조항 이름과 별표 1 행 이름을 한 문장에 적은 경우를 고정합니다."""

from datetime import date
from decimal import Decimal

import pytest

from src.app.services.method_reclass_rules import TextSegment, judge_notice_texts

_GENERAL_KEY = "SERVC_LOCAL_GANGWON_20230611_ATTACH_01"
_HOUSEHOLD_KEY = "SERVC_LOCAL_GANGWON_20230611_ATTACH_03"
_HEAD = (
    "낙찰하한율(87.745%) 이상인 자 중 최저가 입찰한 자 순으로 "
    "「강원특별자치도 일반용역 적격심사 세부기준(예규 제832호)」 "
)
_TAIL = "에 따라 평가한 결과 종합평점이 95점 이상인 자를 낙찰자로 결정합니다."
_ANNEX_1_SENTENCE = (
    "적격심사에 적용되는 해당용역 수행능력 세부기준은 「강원특별자치도 일반용역 적격심사 "
    "세부기준(예규 제832호)」 별표1 일반용역 적격심사 세부기준에 따릅니다."
)


def _rule_key(*sentences: str) -> str | None:
    segments = [
        TextSegment(file_name="입찰공고문.hwp", location=f"문단 {index}", text=text)
        for index, text in enumerate(sentences)
    ]
    verdict = judge_notice_texts(
        segments, notice_date=date(2026, 1, 8), estimated_price=Decimal(127989091)
    )
    return verdict.rule_key


def test_annex_one_row_name_wins_over_household_clause_title() -> None:
    sentence = (
        _HEAD
        + "제3조4 생활폐기물 수집운반 대행용역 적격심사 기준에 따른 추정가격 2억원 미만 "
        + "일반용역(단순노무 외의 용역] 세부기준[별표1]"
        + _TAIL
    )

    assert _rule_key(sentence, _ANNEX_1_SENTENCE) == _GENERAL_KEY


@pytest.mark.parametrize(
    "clause",
    [
        "생활폐기물 수집운반 대행용역 적격심사 세부기준[별표3]",
        "일반용역(단순노무 외의 용역) 중 생활폐기물 수집운반 대행용역 세부기준[별표3]",
    ],
)
def test_household_annex_three_is_kept(clause: str) -> None:
    assert _rule_key(_HEAD + clause + _TAIL) == _HOUSEHOLD_KEY
