"""Q-16 재분류 원문 근거 별표 고정 재현율 보강 시험.

Q-12 리뷰가 찾은 세 누락 유형을 고정합니다.

- 열거 마침표 분절: '별표 1-3.' 에서 문장을 자르면 세부유형 문절이 다음 문장으로
  넘어가 별표를 확정하지 못합니다.
- 시·도 세부유형 '일반용역': 기준 이름에 붙은 '일반용역'과 구분해, 별표 바로 뒤
  세부유형 자리에 적힌 '일반용역'만 기타 일반용역(GENERAL)으로 읽습니다.
- 조달청 적용 어구: '평가기준 :'·'적격심사 평가기준:' 콜론 표기도 적용 문맥으로
  세고, 세부유형이 다음 문단에 적힌 공고는 같은 파일 앞뒤 문단까지 붙여 봅니다.

정당한 보수성 6건은 고친 뒤에도 rule_key 가 비어야 합니다. 새 심볼 import 는
시험 함수 안에서 하여 기준 코드에서 수집 오류가 아니라 단언 실패가 되게 합니다.
"""

from __future__ import annotations

import re

DECISION = "적격심사를 거쳐 종합평점이 95점 이상인 자를 낙찰자로 결정합니다."


def _judge(*segments: tuple[str, str, str]):
    from src.app.services.method_reclass_rules import TextSegment, judge_notice_texts

    return judge_notice_texts([TextSegment(*segment) for segment in segments])


def test_rule_version_is_r11() -> None:
    from src.app.services.method_reclass_rules import RULE_VERSION

    assert re.fullmatch(r"r\d+-\d{8}", RULE_VERSION)


def test_enumeration_period_keeps_subtype_clause() -> None:
    """R26BK01276322: '별표 1-3.' 에서 자르지 않아 폐기물 세부유형이 이어집니다."""
    verdict = _judge(
        (
            "입찰공고문.hwp",
            "문단 39",
            "라. 적격심사 기준은 “경기도 일반용역 적격심사 세부기준"
            "(경기도 공고 제2022-729호)” 별표  1-3. 폐기물처리용역 적격심사 "
            "세부기준을 적용합니다.",
        ),
        ("입찰공고문.hwp", "쪽 9", DECISION),
    )
    assert verdict.verdict == "qualification"
    assert verdict.rule_key == "SERVC_LOCAL_GG_20250808_ATTACH_1_3"


def test_local_general_label_reads_일반용역() -> None:
    """R26BK01328877: 별표 바로 뒤 '일반용역'을 기타 일반용역으로 읽습니다."""
    verdict = _judge(
        (
            "입찰공고문.hwp",
            "쪽 1",
            "【경상북도 일반용역 등 적격심사 세부기준】 [별표1] 일반용역 "
            "적격심사 세부기준(추정가격 5억원 미만)을 적용하며",
        ),
        ("입찰공고문.hwp", "쪽 9", DECISION),
    )
    assert verdict.verdict == "qualification"
    assert verdict.rule_key == "SERVC_LOCAL_GB_20260108_ATTACH_04"


def test_pps_colon_evaluation_criterion_is_citation() -> None:
    """R26BK01308257: '평가기준 :' 콜론 표기를 적용 문맥으로 셉니다."""
    verdict = _judge(
        (
            "입찰공고문.hwp",
            "문단 80",
            "- 평가기준 :「조달청 일반용역 적격심사 세부기준」[2025. 6. 26] "
            "[별표 2]* 적격심사\n* 적격심사 항목 : 시설분야용역(추정가격 5억원 미만)",
        ),
        ("입찰공고문.hwp", "쪽 9", DECISION),
    )
    assert verdict.verdict == "qualification"
    assert verdict.rule_key == "SERVC_QUAL_POST_20260526_ATTACH_01"


def test_pps_colon_citation_with_line_break_variant() -> None:
    """같은 근거의 줄바꿈·띄어쓰기 변형도 같은 별표로 고정합니다."""
    verdict = _judge(
        (
            "입찰공고문.hwp",
            "문단 1",
            "평가기준 :「조달청  일반용역 적격심사 세부기준」[2025. 6. 26][별표 2]\n"
            "적격심사 항목 :  시설분야용역(추정가격 5억원 미만)",
        ),
        ("입찰공고문.hwp", "쪽 9", DECISION),
    )
    assert verdict.verdict == "qualification"
    assert verdict.rule_key == "SERVC_QUAL_POST_20260526_ATTACH_01"


def test_pps_citation_spans_adjacent_paragraphs() -> None:
    """R26BK01292150·R26BK01263100: 세부유형이 다음 문단에 있어도 확정합니다."""
    verdict = _judge(
        ("입찰공고문.hwp", "문단 23", "나. 적격심사 평가기준: 낙찰하한율: 84.245%"),
        ("입찰공고문.hwp", "문단 24", "- 조달청 일반용역 적격심사 세부기준"),
        (
            "입찰공고문.hwp",
            "문단 25",
            "[별표2] (적격심사: 수리·점검용역 적격심사 고시금액 미만)",
        ),
        ("입찰공고문.hwp", "쪽 9", DECISION),
    )
    assert verdict.verdict == "qualification"
    assert verdict.rule_key == "SERVC_QUAL_POST_20260526_ATTACH_15@under"


def test_adjacent_paragraph_context_does_not_mix_files() -> None:
    """다른 파일 문단의 세부유형을 붙여 확정하지 않습니다."""
    verdict = _judge(
        ("입찰공고문.hwp", "문단 24", "- 조달청 일반용역 적격심사 세부기준"),
        ("과업지시서.hwp", "문단 1", "[별표2] (적격심사: 수리·점검용역 고시금액 미만)"),
        ("입찰공고문.hwp", "쪽 9", DECISION),
    )
    assert verdict.verdict == "qualification"
    assert verdict.rule_key is None


def test_conservative_cases_stay_manual() -> None:
    """정당한 보수성 6건은 세 누락 유형을 고친 뒤에도 rule_key 가 비어야 합니다."""
    cases = (
        # 강원 '단순노무 외의 용역': 단순노무로 오고정하면 안 됩니다.
        (
            "본 입찰은 예정가격 이하로 입찰한 자중 예정가격의 87.745% 이상 "
            "최저가격으로 입찰한 자 순으로 강원특별자치도 일반용역 적격심사 "
            "세부기준(강원특별자치도 예규 제832호) [별표1] 4. 추정가격이 2억원 "
            "미만인 일반용역, 가-1.단순노무 외의 용역에 의거 예정가격 이하로서 "
            "최저가 입찰자 순으로 심사하여 종합평점이 95점 이상인 자를 "
            "낙찰자로 결정합니다.",
            None,
        ),
        # [별표9]·[별표11] 둘을 준용하고 세부유형이 없습니다.
        (
            "주1, 2, 3) 사업특성을 고려하여「조달청 일반용역 적격심사 "
            "세부기준(조달청공고 제2023-53호, 2023. 5. 1.)」[별표9], [별표11] "
            "준용(세부내용 붙임<12,13>참조)",
            None,
        ),
        # 지방국토관리청 자체 풀베기 기준이며 조달청 기준은 기초 인용입니다.
        (
            "이 기준은 기획재정부 계약예규 「적격심사기준」제6조에 따라 조달청 "
            "일반용역 적격심사 세부기준(조달청 공고 제2026-260호, 2026. 5. 22.)을 "
            "기초로 광주국토관리사무소에서 집행하는 풀베기 용역 입찰의 낙찰자 "
            "결정에 적용할 적격심사 세부기준(이하 “세부기준”이라 한다)을 정함을 "
            "목적으로 한다.",
            None,
        ),
        # 별표2 3. 추정가격 구간만 있고 세부유형 표기가 없습니다.
        (
            "나. 입찰자 중 예정가격 이하로서 낙찰하한율(86.745%)이상 "
            "최저가격으로 입찰한 순으로, 『강원특별자치도 일반용역 적격심사 "
            "세부기준』(강원특별자치도 예규 제832호)[별표2] 3. 추정가격 5억 원 "
            "미만 2억 원 이상인 용역에 의해 적격심사를 하여 종합 평점이 95점 "
            "이상인 자를 낙찰(예정)자로 결정합니다.",
            None,
        ),
        # 세부유형 표기가 없고 입찰가격 산식에 '단순노무 외'만 나옵니다.
        (
            "본 용역은 적격심사 대상 용역으로서 「서울특별시 일반용역 적격심사 "
            "세부기준」의 “<별표 1> 3. 추정가격 5억원 미만 2억원 이상인 용역”에 "
            "의하며, 예정가격 이하 최저가 입찰자 순으로 적격심사를 실시하여 "
            "종합평점이 95점 이상인 자를 낙찰자로 결정합니다.",
            None,
        ),
        # 별표1·별표2를 함께 인용해 하나로 확정하지 않습니다.
        (
            "가. 적격심사기준은 「경상남도 일반용역 등 적격심사 세부기준」"
            "(경상남도 공고 제2023-23호)〈별표1〉 4. 추정가격 2억원 미만인 용역, "
            "〈별표2〉일반용역 분야별 평가방법을 적용합니다.",
            None,
        ),
    )
    for index, (text, expected) in enumerate(cases, start=1):
        verdict = _judge(("입찰공고문.hwp", f"문단 {index}", text))
        assert verdict.rule_key == expected, f"case {index}"
