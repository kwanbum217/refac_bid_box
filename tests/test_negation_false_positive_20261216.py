"""원문에 적격심사 기준이 인쇄된 공고가 부정 확정으로 뒤집히던 오탐 시험(2026-12-16).

12-15 커버리지 분석에서 키 없음 119건 가운데 14건이 reason=explicit_negation 으로
떨어졌습니다. 원인은 둘입니다.

1. 지방자치단체 입찰 및 계약집행기준 전문을 첨부한 공고에서 예규 본문의 공법선정
   문장(평가위원 감점 서술)을 그 공고의 부정으로 읽었습니다.
2. '적격심사에서 제외합니다'·'적격심사를 실시하지 않습니다' 처럼 특정 입찰자나
   조건에 걸린 제외를 공고 전체 부정으로 읽었습니다.

시험은 공고 문단을 그대로 옮겨 판정 공개 진입점(judge_notice_texts)으로 확인하고,
진짜 부정 문단이 계속 부정으로 남는지도 함께 봅니다. 새 심볼은 함수 안에서
import 하므로 기준 코드에서는 수집 오류가 아니라 단언 실패로 떨어집니다.
"""

from __future__ import annotations

import pytest

# 서울특별시 계열 공고에 첨부된 예규 전문의 공법선정 문단입니다(문단 1107).
GUIDELINE_METHOD_SELECTION = (
    "사업부서 담당자는 선정 공고 이후에 제3관 '1-바' 각 호에 해당하는 평가위원과 관련된 "
    "제안 참여자가 확인된 경우, 해당 제안 참여자는 평가 최종점수에서 10점을 감점하며 "
    "공법에 선정된 경우라도 10점을 감점한 후 평가점수를 재산정하여 최고점수를 받은 자를 "
    "공법선정자로 선정한다."
)

# 공고문이 인쇄한 적격심사 기준 문단입니다.
NOTICE_SCREENING = (
    "다. 낙찰자 결정은 「지방자치단체 입찰시 낙찰자 결정기준」 제2장의2 일반용역 "
    "적격심사 세부기준에 의하며, 적격심사 결과 종합평점이 85점 이상인 자를 낙찰자로 결정합니다."
)

# 특정 입찰자에게 걸린 제외 문단입니다(서울특별시 재무공고 계열 마. 항).
BIDDER_EXCLUSION = (
    "마. 적격심사 제출마감일까지 입찰업체가 부도, 파산, 해산, 영업정지 등의 상태에 있는 "
    "경우 해당 업체를 적격심사에서 제외합니다."
)

# 낙찰하한선 밖 투찰자에게 걸린 조건부 미실시 문단입니다(경기도교육청 계열 자. 항).
CONDITIONAL_NOT_HELD = (
    "자. 예정가격을 초과하거나 낙찰하한선 미만으로 투찰한 업체에 대해서는 부적격업체로서 "
    "별도의 통보 없이 적격심사를 실시하지 않습니다."
)


def _judge(*segments: tuple[str, str, str]):
    from src.app.services.method_reclass_rules import TextSegment, judge_notice_texts

    return judge_notice_texts([TextSegment(*segment) for segment in segments])


@pytest.mark.parametrize(
    "guideline_file",
    [
        "(행안부예규) 지방자치단체 입찰 및 계약집행기준(2025.7.8.).hwpx",
        "[개정전문] 지방자치단체 입찰 및 계약집행기준.hwpx",
        "3. 지방자치단체 입찰 및 계약집행기준.hwp",
        "[개정전문] 지방자치단체 입찰 및 계약집행기준(2026.11.6.시행).hwpx",
    ],
)
def test_guideline_method_selection_paragraph_is_not_document_negation(
    guideline_file: str,
) -> None:
    """예규 전문 첨부의 공법선정 문단은 공고 전체 부정이 아닙니다."""
    verdict = _judge(
        ("입찰공고문.hwpx", "문단 20", "가. 용 역 명 : 2026년 서울문화유산센터 시설관리용역"),
        ("입찰공고문.hwpx", "문단 21", NOTICE_SCREENING),
        ("과업내용서.hwp", "문단 0", "가. 시설관리 업무: 시설물 점검, 청소 및 미화"),
        (guideline_file, "문단 1107", GUIDELINE_METHOD_SELECTION),
    )
    assert verdict.verdict == "qualification", verdict.reason
    assert verdict.reason != "explicit_negation"


def test_bidder_exclusion_paragraph_is_not_document_negation() -> None:
    """특정 입찰자의 사유에 걸린 '적격심사에서 제외'는 공고 전체 부정이 아닙니다."""
    verdict = _judge(
        ("입찰공고문.hwpx", "문단 20", "가. 용 역 명 : 2026년 목동배수지 외 7개소 항청소 용역"),
        ("입찰공고문.hwpx", "문단 21", NOTICE_SCREENING),
        ("입찰공고문.hwpx", "문단 90", BIDDER_EXCLUSION),
        ("과업내용서.hwp", "문단 0", "가. 항청소 업무: 배수지 청소 및 미화"),
    )
    assert verdict.verdict == "qualification", verdict.reason
    assert verdict.reason != "explicit_negation"


def test_conditional_out_of_range_negation_is_not_document_negation() -> None:
    """낙찰하한선 밖 투찰자 조건부 미실시는 공고 전체 부정이 아닙니다."""
    verdict = _judge(
        ("공고문.hwp", "문단 20", "가. 용 역 명 : 남부청사 전문청소 및 방역소독 용역"),
        ("공고문.hwp", "문단 21", NOTICE_SCREENING),
        ("공고문.hwp", "문단 73", CONDITIONAL_NOT_HELD),
        ("과업내용서.hwp", "문단 0", "가. 청소 업무: 전문청소 및 방역소독"),
    )
    assert verdict.verdict == "qualification", verdict.reason
    assert verdict.reason != "explicit_negation"


@pytest.mark.parametrize(
    "text",
    [
        "본 용역은 적격심사 비대상입니다.",
        "소액견적 대상이므로 적격심사는 하지 않습니다.",
        "2.1. 적격심사 제외대상 용역입니다.",
        "본 용역은 적격심사 비대상이며 입찰업체는 적격심사서류를 제출하지 않습니다.",
        "라. 본 용역은 적격심사 미적용입니다. 입찰업체는 적격심사서류를 제출하지 않습니다.",
    ],
)
def test_true_negation_paragraph_stays_negation(text: str) -> None:
    """공고 전체에 걸린 진짜 부정 문단은 계속 부정으로 남습니다."""
    verdict = _judge(("입찰공고문.pdf", "쪽 1", text))
    assert verdict.verdict == "not_qualification", text
    assert verdict.reason == "explicit_negation", text
