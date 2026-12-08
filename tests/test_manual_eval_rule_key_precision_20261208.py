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
GG_WASTE = "SERVC_LOCAL_GG_20250808_ATTACH_1_3"
CHUNGNAM_WASTE = "SERVC_LOCAL_CHUNGNAM_20260713_ATTACH_03"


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


# --------------------------------------------------------------------------- #
# (5) 참고 근거 첨부 규정 문서 내부 행으로는 분할 인용 키를 만들지 않는다
# --------------------------------------------------------------------------- #


def test_seoul_attachment_cover_and_insurance_table_do_not_pin_key() -> None:
    """R25BK01232300 등: 개정 전문 표지 행 + 첨부 내부 보험용역 표는 근거 문단이 아니다.

    앞 조각이 첨부 규정 문서 표지(파일 이름·'(전문)')이고 뒤 조각이 같은 문서의
    보험용역 배점 표면, 공고는 보험용역을 인용한 적이 없으므로 키를 내지 않는다.
    """
    verdict = _judge(
        "[[개정전문]서울시 일반용역 적격심사세부기준 개정안(2024.8.12.시행).hwp] "
        "서울특별시 일반용역 적격심사 세부기준 개정(전문) 2024. 7. "
        "보험용역 적격심사 구분 심사분야 심사항목 배점한도 비고 추정가격 5억원 이상 "
        "추정가격 5억원 미만 계 100 100 당해용역 수행능력 보험금 지급능력 ○ 지급여력비율 "
        "40 30 신인도 희망기업 ○ 중증장애인생산품 생산시설 ○ 여성기업 및 여성고용우수기업 ○ "
        "[별표 1] 보험용역 적격심사 기준. 적격심사를 거쳐 낙찰자를 결정합니다."
    )

    assert verdict.verdict == "qualification"
    assert verdict.rule_key is None


def test_incheon_attachment_cover_and_scope_list_do_not_pin_simple_labor() -> None:
    """R26BK01370844 등: 기준 표지·개정 이력 행 + 첨부 내부 적용범위 행은 근거가 아니다."""
    verdict = _judge(
        "[인천광역시 일반용역 적격심사 세부기준.hwp] 인천광역시 일반용역 적격심사 세부기준 "
        "(제정) 2006-03-20 예규 제430호 (전부개정) 2013-01-04 예규 제450호 "
        "(일부개정) 2025-12-08 예규 제488호. "
        "단순노무용역 적격심사 세부기준: 별표1, 별표3, 별표4 및 별표5 2 평가에 따른 "
        "심사기준일은 다른 규정이 없으면 입찰공고일 현재로 하며, 용역분야별 평가 방법은 "
        "별표5와 같다. 적격심사를 거쳐 낙찰자를 결정합니다."
    )

    assert verdict.verdict == "qualification"
    assert verdict.rule_key is None


def test_gangwon_enforcement_row_and_waste_row_do_not_pin_key() -> None:
    """R26BK01793060: '다음과 같이 발령한다' 행 + 부속 별표 목록 행은 근거 문단이 아니다."""
    verdict = _judge(
        "「강원도 일반용역 적격심사 세부기준」 전부개정지침을 다음과 같이 발령한다. "
        "폐기물처리용역(제5호에 따라 별도의 기준을 통보한 용역은 제외한다.) 적격심사 "
        "세부기준: 별표2, 별표4, 별표6 4. 적격심사를 거쳐 낙찰자를 결정합니다.",
        file_name="4. 강원특별자치도 일반용역 적격심사 세부기준 예규 제832호.pdf",
    )

    assert verdict.verdict == "qualification"
    assert verdict.rule_key is None


def test_other_law_annex_in_tail_does_not_pin_key() -> None:
    """R26BK01564469: tail 의 [별표 7]은 폐기물관리법 시행규칙 별표라 그 기준의 별표가 아니다."""
    verdict = _judge(
        "「전북특별자치도 일반용역 적격심사 세부기준」에 따라 예정가격 이하로서 낙찰하한율. "
        "라. 나라장터 전자입찰 이용자 등록을 한 자이어야 합니다. "
        "※ 단,「폐기물관리법」제25조제6항에 의거 폐기물처리업을 입찰참가자격으로 등록한 "
        "업체로서 같은 법 시행규칙 [별표 7]에 따라 처리대상 폐기물을 스스로 수집·운반하는 "
        "경우에 필요한 기준을 충족한 경우에는 폐기물 수집·운반업으로 입찰참가자격을 "
        "등록하지 않아도 입찰이 가능합니다. 적격심사를 거쳐 낙찰자를 결정합니다.",
        file_name="공고문(고창종합테마파크 조성사업 가연성폐기물 처리용역).pdf",
    )

    assert verdict.verdict == "qualification"
    assert verdict.rule_key is None


# --------------------------------------------------------------------------- #
# (6) 4차 반려: 배제 필터가 근거 문장 조합을 과하게 자르지 않는다
# --------------------------------------------------------------------------- #


def test_seoul_sinindo_sentence_does_not_prune_general_key() -> None:
    """R26BK01508604 등: 평가 방법 문장에 신인도 안내가 붙어도 근거 조합을 버리지 않는다."""
    verdict = _judge(
        _decision(
            "마. 적격심사대상자로 통보받은 자는 통보서를 접수한 날로부터 7일 이내(가급적 5일) "
            "「서울특별시 일반용역 적격심사 세부기준」에 의한 서류를 제출하여야 합니다. "
            "라) 입찰가격(70점)은 단순노무 외의 용역으로 평가합니다 마) 신인도평가는 "
            "〈별표2〉신인도평가방법으로 평가합니다."
        )
    )

    assert verdict.verdict == "qualification"
    assert verdict.rule_key == SEOUL_GENERAL


def test_seoul_financial_ratio_sentence_does_not_prune_general_key() -> None:
    """R26BK01743075 등: 재무비율·지역업체·평점산식 문장이 섞여도 근거 조합을 유지한다."""
    verdict = _judge(
        _decision(
            "마. 적격심사대상자로 통보받은 자는 통보서를 접수한 날로부터 7일 이내(가급적 5일) "
            "「서울특별시 일반용역 적격심사 세부기준」에 의한 서류를 제출하여야 합니다. "
            "사업시설관리 및 사업지원 및 임대서비스업(종합)에 대한 부채비율(154.26%), "
            "유동비율(99.8%), 매출액순이익률(3.21%), 총자산회전율(0.92회)로 함, "
            "종합평가(재무비율+신용평가등급)에 의한 평가방법(재무비율평가점수x0.3)"
            "+(신용평가점수x0.7) 라) 신인도평가는 일반용역 적격심사 세부기준 별표2에 따름 "
            "마) 입찰가격은 단순노무 외 용역 평점산식으로 평가합니다."
        )
    )

    assert verdict.verdict == "qualification"
    assert verdict.rule_key == SEOUL_GENERAL


def test_gyeonggi_own_annex_sentence_survives_other_law_annex_row() -> None:
    """R26BK01865784: 자격요건 행의 다른 법령 별표와 별표1-3 인용 행을 함께 둔다."""
    verdict = _judge(
        _decision(
            "최저가격 입찰자 순으로 「경기도 일반용역 적격심사 세부기준지침(경기도 예규)」에 따라 "
            "심사하여 종합평점이 95점 이상인 자를 낙찰자로 결정합니다. "
            "나. 「폐기물관리법」에 따라 폐기물처리업 등록을 필한 업체로서 같은 법 시행규칙 "
            "[별표 7]의 장비기준을 충족한 경우 입찰이 가능합니다. "
            "다. 적격심사는 [별표1-3] 폐기물처리용역 적격심사세부기준의 10억 미만 5억원 이상을 "
            "적용하며, 이행실적은 생활폐기물(가연성) 및 사업장 가연성폐기물 운반·처리용역에 "
            "한하여 인정합니다."
        )
    )

    assert verdict.verdict == "qualification"
    assert verdict.rule_key == GG_WASTE


def test_chungnam_annex_number_after_period_pins_waste_key() -> None:
    """R26BK01868830: '<별표.' 와 '3>' 로 끊긴 인용도 별표 3 인용으로 이어 읽는다."""
    verdict = _judge(
        _decision(
            "나. 적격심사는 지방자치단체를 당사자로 하는 계약에 관한 법률 시행령 제42조 제4항에 "
            "따라 『충청남도 일반용역 적격심사세부기준(충청남도 공고 제2026-1235호) 제2절 "
            "평가기준 및 평가방법 <별표. 3> 『폐기물처리용역 적격심사항목 및 배점한도"
            "(추정가격 5억원 미만 중 추정가격 고시금액 미만)』의 규정에 의거 심사하며, "
            "종합평점 85점 이상인 자를 낙찰자로 결정합니다."
        )
    )

    assert verdict.verdict == "qualification"
    assert verdict.rule_key == CHUNGNAM_WASTE


# --------------------------------------------------------------------------- #
# (7) 적용 조각 잇기는 같은 시·도 안에서만 한다
# --------------------------------------------------------------------------- #


def test_application_clause_with_other_region_does_not_pin_key() -> None:
    """인용 조각(경기 별표1-6)과 다른 시·도(서울)의 적용 조각을 이어 키를 만들지 않는다.

    두 단 교잡 대응으로 인용 조각과 '세부기준을 적용' 조각을 이을 때, 적용 조각에 다른
    시·도가 있으면 서로 다른 기준을 붙인 것이므로 이어 읽지 않는다.
    """
    verdict = _judge(
        "나. 「경기도 일반용역 적격심사 세부기준 지침」(경기도예규) [별표1-6] 기타 일반용역 적 11. "
        "라. 「서울특별시 일반용역 적격심사 세부기준」을 적용하며 낙찰자를 결정합니다."
    )

    assert verdict.verdict == "qualification"
    assert verdict.rule_key is None
