"""수기심사 공고 첨부 판정의 시·도 기준 rule_key 회수 시험.

조사 보고서 `.cache/k2/manual_eval_rule_key_gap_20261207.json` 5절의 권장 수정
F1(시·도 기준 문장에서 별표 번호 요건 제거), F2(인접 문단에서 별표만 보충),
F3(정보통신용역 표기 동의어)을 고정합니다.

- F1: 시·도+일반용역+세부기준/세부지침+적용 어구+세부유형이 같은 문장에 있으면
  별표 번호가 없어도 등록 규칙 키를 냅니다.
- 반례: 노무비·보험료·임금 문맥의 '단순노무'는 적용 세부유형 표기가 아니므로
  세부유형 근거로 쓰지 않습니다. 경기처럼 단순노무(1-1)와 기타일반(1-6)이 함께
  등록된 지역에서 일반용역 공고를 단순노무로 고정하지 않습니다.
- F2: 시·도·세부유형은 근거 문단에서 확정하고 별표만 같은 파일 앞뒤 문단에서
  보충합니다.
- F3: '정보통신용역'은 소프트웨어(SW) 세부유형 표기의 동의어입니다.
- 반려 리뷰(2026-12-07) 반례: 기준 이름 안의 '심사'는 적용 어구가 아니고, 별표가 있는
  문장도 원가 항목의 '단순노무'를 세부유형으로 쓰지 않으며, 이웃 문단은 별표 번호만
  보충하고, '정보통신공사'·'정보통신망'은 SW 표기가 아닙니다.

새 심볼 import 는 시험 함수 안에서 합니다. 기준 코드에서 수집 오류가 아니라
단언 실패가 되게 하기 위해서입니다.
"""

from __future__ import annotations

GG_GENERAL = "SERVC_LOCAL_GG_20250808_ATTACH_1_6"
GG_SIMPLE = "SERVC_LOCAL_GG_20250808_ATTACH_1_1"
GW_GENERAL = "SERVC_LOCAL_GANGWON_20230611_ATTACH_01"
GB_GENERAL = "SERVC_LOCAL_GB_20260108_ATTACH_04"
GB_SW = "SERVC_LOCAL_GB_20260108_ATTACH_02"
SEOUL_GENERAL = "SERVC_LOCAL_SEOUL_20240812_ATTACH_01"

_DECISION = "적격심사하여 종합평점이 95점 이상인 자를 낙찰자로 결정합니다."


def _judge(text: str, *, file_name: str = "입찰공고문.pdf"):
    from src.app.services.method_reclass_rules import TextSegment, judge_notice_texts

    return judge_notice_texts([TextSegment(file_name, "문단 1", text)])


def _judge_segments(*segments: tuple[str, str, str]):
    from src.app.services.method_reclass_rules import TextSegment, judge_notice_texts

    return judge_notice_texts([TextSegment(*segment) for segment in segments])


def _with_decision(sentence: str) -> str:
    return f"{sentence} {_DECISION}"


# --------------------------------------------------------------------------- #
# (1) F1: 별표 번호 없이 시·도 기준 문장만으로 키를 낸다
# --------------------------------------------------------------------------- #


def test_gyeonggi_general_citation_without_annex_pins_general_key() -> None:
    """R25BK01166609_003 첨부: 별표 표기 없이 '(기타 일반용역)'만 인용한다."""
    verdict = _judge(
        _with_decision(
            "나. 낙찰자 결정은 예정가격의 85.495% 이상 금액을 투찰한 참가자 중에서 "
            "최저가격으로 투찰한 자부터 순서대로 경기도 일반용역 적격심사세부기준"
            "(기타 일반용역)에 의거 심사하여 종합평점이 95점 이상인 자로서 결격사유가 "
            "없는 자를 계약상대자로 결정합니다."
        )
    )

    assert verdict.verdict == "qualification"
    assert verdict.rule_key == GG_GENERAL


def test_gyeonggi_general_with_labor_cost_simple_labor_pins_general_key() -> None:
    """반례: 기타일반 적용 문장에 단순노무 노무비·보험료 조항이 섞여도 기타일반이다."""
    verdict = _judge(
        _with_decision(
            "경기도 일반용역 적격심사세부기준(기타일반용역)에 의거 심사하며, "
            "단순노무 인건비와 노무비, 보험료는 별도로 계상합니다."
        )
    )

    assert verdict.verdict == "qualification"
    assert verdict.rule_key == GG_GENERAL


def test_gyeonggi_labor_cost_simple_labor_only_leaves_key_empty() -> None:
    """반례: 적용 세부유형 없이 노무비 문맥의 단순노무만 있으면 키를 내지 않는다."""
    verdict = _judge(
        _with_decision(
            "경기도 일반용역 적격심사세부기준에 의거 심사하며, "
            "단순노무 노무비 및 보험료를 계상합니다."
        )
    )

    assert verdict.verdict == "qualification"
    assert verdict.rule_key is None


def test_gangwon_general_with_labor_cost_simple_labor_pins_general_key() -> None:
    """강원은 단순노무(1-1 계열)가 이미 등록돼 있어 같은 반례가 실제 오답 위험이다."""
    verdict = _judge(
        _with_decision(
            "강원특별자치도 일반용역 적격심사 세부기준에 따라 기타일반용역 평가기준을 "
            "적용하며, 단순노무 인건비 및 노무비, 보험료를 계상합니다."
        )
    )

    assert verdict.verdict == "qualification"
    assert verdict.rule_key == GW_GENERAL


def test_gyeongbuk_general_with_labor_cost_simple_labor_pins_general_key() -> None:
    """경북도 단순노무가 등록된 지역이라 같은 반례를 고정한다."""
    verdict = _judge(
        _with_decision(
            "경상북도 일반용역 적격심사 세부기준에 의거 기타일반용역을 적용하며, "
            "단순노무 임금과 노무비를 포함하여 계상합니다."
        )
    )

    assert verdict.verdict == "qualification"
    assert verdict.rule_key == GB_GENERAL


# --------------------------------------------------------------------------- #
# (2) F3: 정보통신용역 표기를 SW 세부유형으로 읽는다
# --------------------------------------------------------------------------- #


def test_information_communication_marker_pins_sw_key() -> None:
    v = _judge(
        _with_decision(
            "경상북도 일반용역 등 적격심사세부기준 [별표3] 정보통신용역 "
            "적격심사세부기준을 적용합니다."
        )
    )

    assert v.verdict == "qualification"
    assert v.rule_key == GB_SW


def test_information_communication_with_facility_marker_leaves_key_empty() -> None:
    """같은 문장에 다른 세부유형 표기가 있으면 동의어를 더하지 않는다."""
    v = _judge(
        _with_decision(
            "경상북도 일반용역 적격심사 세부기준 별표2의 정보통신용역 및 시설분야 "
            "평가기준을 적용합니다."
        )
    )

    assert v.verdict == "qualification"
    assert v.rule_key is None


# --------------------------------------------------------------------------- #
# (3) F2: 세부유형은 근거 문단에서, 별표만 인접 문단에서 보충한다
# --------------------------------------------------------------------------- #


def test_annex_in_neighbor_paragraph_pins_local_key() -> None:
    """문단 29 가 기준과 적용을, 문단 30 이 별표와 세부유형을 이어 적은 문서."""
    verdict = _judge_segments(
        ("지침.hwp", "문단 29", "경기도 일반용역 적격심사세부기준 적용"),
        ("지침.hwp", "문단 30", "[별표1-6] 기타일반용역 적격심사세부기준"),
        ("입찰공고문.pdf", "문단 5", _DECISION),
    )

    assert verdict.verdict == "qualification"
    assert verdict.rule_key == GG_GENERAL


def test_neighbor_paragraph_with_other_region_does_not_pin_key() -> None:
    """이웃 문단의 다른 시·도 기준 이름으로는 키를 만들지 않는다."""
    verdict = _judge_segments(
        ("지침.hwp", "문단 29", "경기도 일반용역 적격심사세부기준 적용"),
        ("지침.hwp", "문단 30", "서울특별시 일반용역 적격심사 세부기준 [별표1]"),
        ("입찰공고문.pdf", "문단 5", _DECISION),
    )

    assert verdict.rule_key is None


# --------------------------------------------------------------------------- #
# (4) 기존 키는 그대로 둔다
# --------------------------------------------------------------------------- #


def test_existing_annex_key_stays_unchanged() -> None:
    """'단순노무 외' 문장은 종전처럼 일반용역 별표 키를 낸다."""
    verdict = _judge(
        _with_decision(
            "서울특별시 일반용역 적격심사 세부기준 별표1.4 추정가격 2억원 미만인 용역 중 "
            "단순노무 외의 용역 평가 기준을 적용합니다."
        )
    )

    assert verdict.verdict == "qualification"
    assert verdict.rule_key == SEOUL_GENERAL


def test_plain_simple_labor_key_stays_unchanged() -> None:
    verdict = _judge(
        _with_decision("경기도 일반용역 적격심사세부기준 별표1-1 단순노무용역을 적용합니다.")
    )

    assert verdict.verdict == "qualification"
    assert verdict.rule_key == GG_SIMPLE


# --------------------------------------------------------------------------- #
# (5) 반려 리뷰 반례: 적용 어구 없는 문장, 별표 문장의 원가 조항, 이웃 세부유형 누수,
#     정보통신 부분문자열 과대 매핑
# --------------------------------------------------------------------------- #


def test_reference_list_without_application_verb_leaves_key_empty() -> None:
    """적용 어구 없이 기준 이름과 세부유형만 나열한 문장은 키를 내지 않는다.

    '적격심사 세부기준'의 '심사'는 기준 이름 자체이므로 적용 어구로 세지 않는다.
    """
    verdict = _judge("경기도 일반용역 적격심사세부기준 기타일반용역. " + _DECISION)

    assert verdict.verdict == "qualification"
    assert verdict.rule_key is None


def test_reference_list_with_annex_without_application_verb_leaves_key_empty() -> None:
    """별표가 있어도 적용 어구가 없는 나열 문장은 키를 내지 않는다."""
    verdict = _judge("경기도 일반용역 적격심사세부기준 별표1-6 기타일반용역. " + _DECISION)

    assert verdict.verdict == "qualification"
    assert verdict.rule_key is None


def test_annex_sentence_with_labor_cost_simple_labor_does_not_pin_simple_key() -> None:
    """반례: 별표1-6 적용 문장의 원가 조항 '단순노무'로 단순노무 별표를 고정하지 않는다."""
    verdict = _judge(
        _with_decision(
            "경기도 일반용역 적격심사세부기준 별표1-6에 따라 심사하며 "
            "단순노무 노무비 및 보험료는 별도 계상합니다."
        )
    )

    assert verdict.verdict == "qualification"
    assert verdict.rule_key != GG_SIMPLE
    assert verdict.rule_key == GG_GENERAL


def test_neighbor_paragraph_with_other_service_type_does_not_leak() -> None:
    """근거 문단에 세부유형이 없으면 이웃 문단의 다른 세부유형을 빌려오지 않는다.

    경기에는 별표 3 이 등록돼 있지 않으므로 이웃 문단의 '[별표3] 정보통신용역'은
    근거 문단의 적용 유형을 대신하지 못한다.
    """
    verdict = _judge_segments(
        ("지침.hwp", "문단 29", "경기도 일반용역 적격심사세부기준 적용"),
        ("지침.hwp", "문단 30", "[별표3] 정보통신용역 적격심사세부기준"),
        ("입찰공고문.pdf", "문단 5", _DECISION),
    )

    assert verdict.verdict == "qualification"
    assert verdict.rule_key is None


def test_split_annex_and_type_sentences_pin_key() -> None:
    """줄바꿈으로 끊긴 기준 인용을 같은 문단 안에서 이어 읽는다."""
    verdict = _judge(
        "경기도 일반용역 적격심사세부기준 [별표1-1] 4. 추정가격 2억원 미만인 용역 가-2. "
        "단순노무에 의한 용역에 의해 심사하며 종합평점이 95점 이상인 자를 낙찰자로 "
        "결정합니다."
    )

    assert verdict.verdict == "qualification"
    assert verdict.rule_key == GG_SIMPLE


def test_information_communication_construction_is_not_sw() -> None:
    """'정보통신공사'는 용역 표기가 아니므로 SW 세부유형으로 읽지 않는다."""
    verdict = _judge(
        _with_decision(
            "경상북도 일반용역 적격심사세부기준에 의거 한국정보통신공사 협력사 실적을 인정합니다"
        )
    )

    assert verdict.verdict == "qualification"
    assert verdict.rule_key is None


def test_information_communication_network_is_not_sw() -> None:
    """'정보통신망'도 마찬가지로 SW 세부유형 표기가 아니다."""
    verdict = _judge(
        _with_decision("경기도 일반용역 적격심사세부기준에 따라 정보통신망 구축 실적을 인정합니다")
    )

    assert verdict.verdict == "qualification"
    assert verdict.rule_key is None
