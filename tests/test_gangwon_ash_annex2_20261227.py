"""별표 번호를 직접 적은 기준 문장은 다음 문장의 '생활폐기물' 보다 우선합니다."""

from datetime import date

from src.app.services.method_reclass_rules import TextSegment, judge_notice_texts

_WASTE_KEY = "SERVC_LOCAL_GANGWON_20230611_ATTACH_02"
_HOUSEHOLD_KEY = "SERVC_LOCAL_GANGWON_20230611_ATTACH_03"


def _rule_key(annex: str) -> str | None:
    text = (
        "6. 낙찰자 결정\n"
        "나. 입찰자 중 예정가격 이하로서 낙찰하한율(87.745%)이상 최저가격으로 입찰한 순으로, 『강\n"
        "원특별자치도 일반용역 적격심사 세부기준』(강원특별자치도 예규 제832호)"
        f"[{annex}] 4.\n"
        "추정가격 2억 원 미만인 용역에 의해 적격심사를 하여 종합 평점이 95점 이상인 자를 "
        "낙찰(예정)자로 결정합니다.\n"
        "다. 입찰 공고일 기준 최근 5년간 완료된 해당용역과 동일한 용역(생활폐기물 소각시설 "
        "비산재 03-05-01) 실적으로 평가합니다.\n"
    )
    segment = TextSegment(file_name="과업지시서.pdf", location="쪽 3", text=text)
    return judge_notice_texts([segment], notice_date=date(2026, 3, 4)).rule_key


def test_cited_annex_2_wins_over_household_word_in_next_sentence() -> None:
    assert _rule_key("별표2") == _WASTE_KEY


def test_cited_annex_3_stays_household() -> None:
    assert _rule_key("별표3") == _HOUSEHOLD_KEY
