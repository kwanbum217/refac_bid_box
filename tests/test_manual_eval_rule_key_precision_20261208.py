"""수기심사 공고 첨부 판정의 등록 규칙 키(rule_key) 정밀도 시험.

수기심사 재분류 고정 대조(문서 `docs/analysis/manual_eval_reclass_pin_20261207.md` 5절)
에서 나온 불일치를 다시 첨부 원문과 대조해 고정합니다.

- '단순노무 외'·'단순노무외'·'단순노무 이외'는 단순노무가 아닌 일반용역 별표를
  가리키므로 단순노무 키를 내지 않습니다.
- 같은 문장에 단순노무 표기와 제외 표기가 함께 있으면 어느 별표인지 확정하지 않습니다.
- 별표·세부기준 근거가 없는 낙찰하한율 문장만으로는 키를 내지 않습니다.

새 모듈·새 심볼 import 는 시험 함수 안에서 합니다. 기준 코드에서 수집 오류가 아니라
단언 실패가 되게 하기 위해서입니다.
"""

from __future__ import annotations

SEOUL_GENERAL = "SERVC_LOCAL_SEOUL_20240812_ATTACH_01"
SEOUL_SIMPLE = "SERVC_LOCAL_SEOUL_20240812_SIMPLE_LABOR"
BUSAN_GENERAL = "SERVC_LOCAL_BUSAN_20250626_ATTACH_01"
JNGJ_LAND_TRANSPORT = "SERVC_LOCAL_JNGJ_20260716_ATTACH_05"


def _judge(text: str, *, file_name: str = "입찰공고문.pdf"):
    from src.app.services.method_reclass_rules import TextSegment, judge_notice_texts

    return judge_notice_texts([TextSegment(file_name, "쪽 1", text)])


def _decision(sentence: str) -> str:
    """양성(P1) 판정을 함께 넣어 규칙 키만 따로 볼 수 있게 합니다."""
    return f"{sentence} 적격심사를 거쳐 낙찰자를 결정합니다."


# --------------------------------------------------------------------------- #
# (1) '단순노무 외' 용역 기준: 일반용역 별표를 고르고 단순노무 키를 내지 않는다
# --------------------------------------------------------------------------- #


def test_seoul_simple_labor_except_pins_general_annex() -> None:
    """R26BK01306938 첨부: 별표1.4 '단순노무 외의 용역'(추정가격 2억원 미만)."""
    verdict = _judge(
        _decision(
            "다. 적격심사는 「서울특별시 일반용역 적격심사 세부기준」 별표1.4 추정가격 "
            "2억원 미만인 용역 중 단순노무 외의 용역 평가 기준을 적용합니다."
        )
    )

    assert verdict.verdict == "qualification"
    assert verdict.rule_key == SEOUL_GENERAL


def test_busan_simple_labor_except_without_space_pins_general_annex() -> None:
    """R26BK01661825 첨부: 별표 1 '단순노무외'(추정가격 5억원 이상 10억원 미만)."""
    verdict = _judge(
        _decision(
            "다. 적격심사 기준은 ｢부산광역시 일반용역 적격심사 세부기준｣ <별표 1>의 "
            "｢적격심사 항목 및 배점한도(추정가격 5억원 이상 10억원 미만, 단순노무외)｣을 "
            "적용하며, 부산교통공사 홈페이지를 참조하시기 바랍니다."
        )
    )

    assert verdict.verdict == "qualification"
    assert verdict.rule_key == BUSAN_GENERAL


def test_seoul_line_break_merged_sentence_pins_general_annex() -> None:
    """R26BK01734844 첨부: 별표1 적용 문장과 '입찰가격 : 단순노무 외에 의한 용역' 줄.

    PDF·HWPX 추출이 줄바꿈을 문장 경계로 보지 않아 두 줄이 한 문장으로 합쳐진다.
    합쳐진 문장에서도 단순노무 제외 표기는 일반용역 별표를 가리킨다.
    """
    verdict = _judge(
        "나. 본 용역은 적격심사 대상 용역으로 낙찰하한율(85.495%) 이상 최저가격으로 "
        "입찰한 순으로 적격심사하여 종합평점이 95점 이상을 얻은 자를 낙찰자로 결정합니다. "
        "- 신인도 평가는 일반용역 적격심사 세부기준 별표2에 따름 "
        "- 입찰가격 : 단순노무 외에 의한 용역 "
        "평점 = 50-2 x l (88/100-입찰가격/예정가격)x100l "
        "라. 적격심사 대상자로 통보 받은 자는 통보서를 접수한 날로부터 7일 이내 "
        "「서울특별시 일반용역 적격심사 세부기준」및 아래 표 관련 서류를 제출하여야 합니다."
    )

    assert verdict.verdict == "qualification"
    assert verdict.rule_key == SEOUL_GENERAL


def test_simple_labor_and_except_in_one_sentence_leaves_rule_key_empty() -> None:
    """같은 문장에 단순노무와 단순노무 외가 함께 있으면 별표를 고르지 않는다."""
    verdict = _judge(
        _decision(
            "서울특별시 일반용역 적격심사 세부기준 별표 1의 단순노무 및 단순노무 외 "
            "용역 평가기준을 적용합니다."
        )
    )

    assert verdict.verdict == "qualification"
    assert verdict.rule_key is None


def test_plain_simple_labor_still_pins_simple_labor_key() -> None:
    """제외 표기가 없는 단순노무 문장은 종전처럼 단순노무 키를 냅니다."""
    verdict = _judge(
        _decision(
            "서울특별시 일반용역 적격심사 세부기준 별표 1.4 단순노무용역 평가기준을 적용합니다."
        )
    )

    assert verdict.rule_key == SEOUL_SIMPLE


# --------------------------------------------------------------------------- #
# (2) 근거가 모자라면 키를 내지 않는다
# --------------------------------------------------------------------------- #


def test_seoul_simple_labor_except_without_annex_pins_only_general_rule() -> None:
    """서울은 일반용역 규칙이 하나뿐이라 '단순노무 외' 무별표 문장도 그 키로 확정한다."""
    verdict = _judge(
        _decision("서울특별시 일반용역 적격심사 세부기준에 따라 단순노무 외 용역을 적용합니다.")
    )

    assert verdict.rule_key == SEOUL_GENERAL


def test_gyeonggi_simple_labor_except_without_annex_leaves_rule_key_empty() -> None:
    """경기는 일반용역 별표가 1-2~1-6 으로 여럿이라 무별표 문장으로는 고르지 않는다."""
    verdict = _judge(
        _decision("경기도 일반용역 적격심사 세부기준에 따라 단순노무 외 용역을 적용합니다.")
    )

    assert verdict.rule_key is None


def test_lower_limit_sentence_only_leaves_rule_key_empty() -> None:
    """첨부가 낙찰하한율 문장만 있으면 별표를 추정하지 않습니다."""
    verdict = _judge(
        "최종낙찰자는 예정가격 대비 낙찰하한율(85.495%) 이상 최저가로 입찰한 사람 순으로 "
        "적격심사를 실시하여 종합평점 95점 이상인 자로 결정합니다."
    )

    assert verdict.rule_key is None


def test_annex_sentence_labor_cost_simple_labor_does_not_pin_simple_key() -> None:
    """반려 리뷰 반례: 별표1-6을 적용하는 문장의 원가 조항 '단순노무'는 세부유형이 아니다."""
    verdict = _judge(
        _decision(
            "경기도 일반용역 적격심사세부기준 별표1-6에 따라 심사하며 "
            "단순노무 노무비 및 보험료는 별도 계상합니다."
        )
    )

    assert verdict.verdict == "qualification"
    assert verdict.rule_key == "SERVC_LOCAL_GG_20250808_ATTACH_1_6"


# --------------------------------------------------------------------------- #
# (3) 원문에 별표 근거가 있는 인용은 그 별표를 그대로 고정한다
# --------------------------------------------------------------------------- #


def test_jngj_land_transport_table_line_pins_annex_05() -> None:
    """R26BK01639870 첨부: '적격심사기준 적용 규정 [별표5] 육상운송용역 적격심사'.

    인용 문장이 아니라 규정 표 줄에 근거가 있어, 대조표에서 근거 없이 붙은 키로
    보였던 건입니다. 원문에 별표 5와 육상운송용역이 있으므로 키는 그대로 둡니다.
    """
    verdict = _judge(
        "가. 본 용역은 적격심사 대상 용역으로 기준은 아래 표와 같습니다. "
        "「전남광주통합특별시 일반용역 적격심사 세부지침」 적격심사기준 적용 규정 "
        "[별표5] 육상운송용역 적격심사 2억원 미만 "
        "평가 방식 적격심사 대상자가 신용평가 / 재비율평가 중 선택 "
        "다. 최종낙찰자는 예정가격 대비 낙찰하한율(85.495%)이상 최저가로 입찰한 사람 "
        "순으로 적격심사를 실시하여 종합평점 95점 이상인 자로 결정합니다."
    )

    assert verdict.verdict == "qualification"
    assert verdict.rule_key == JNGJ_LAND_TRANSPORT


# --------------------------------------------------------------------------- #
# (4) 실적 인정 범위 열거의 '제외'는 적용 세부유형 제외가 아니다
# --------------------------------------------------------------------------- #


def test_scope_enumeration_exclusion_keeps_annex_key() -> None:
    """R26BK01316007 첨부: '(내부의 단순노무, 청소, 주차관리, 경비 등은 제외]'는
    실적 인정 범위를 좁히는 괄호 열거이지 적용 세부유형에서 단순노무를 빼는 표기가
    아니다. 이 열거를 제외 표기로 읽으면 종전 단순노무 키가 일반용역 키로 바뀐다.
    """
    verdict = _judge(
        "1) 평가기준: 서울특별시 일반용역 적격심사 세부기준 제4조 제1항(별표1: 추정가격 "
        "5억원 미만 2억원 이상인 용역)을 적용 가) 이행실적(7점): 입찰공고일 전일 기준 "
        "최근 5년간 완성(준공)된 동일분야{건물 외벽 또는 시설물 세척분야 이행실적"
        "(내부의 단순노무, 청소, 주차관리, 경비 등은 제외]} 평가기준 금액은 "
        "319,000,000원입니다. 적격심사를 거쳐 낙찰자를 결정합니다."
    )

    assert verdict.verdict == "qualification"
    assert verdict.rule_key == SEOUL_SIMPLE
