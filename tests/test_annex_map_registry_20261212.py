"""시·도 별표 1 행 선택과 판본별 별표→세부유형 대응 시험 (2026-12-12).

`docs/analysis/core4_annex_map_20261212.md` 4·5절과
`docs/analysis/core4_rule_key_gap_20261208.tsv` 의 인용 문장을 공고문 문단으로 재현해,
판정 경로가 별표 번호와 공고명 업무 낱말로 세부유형 키를 확정하는지 고정합니다.

- 부산·서울·울산·전북·충북은 별표 1 하나에 '단순노무 외'와 '단순노무' 행이 함께
  실립니다. 별표 번호만으로는 행을 고를 수 없고, 공고명 업무 낱말이 어느 한 행으로만
  읽힐 때 그 행의 규칙을 씁니다.
- 경상북도는 예규 제1571호(2026-01-08)의 별표 번호 체계가 1568 판본과 뒤집힙니다.
  대상 34건은 모두 1571 판본을 인용하므로, 공고일과 인용 예규 번호로 1571 판본을
  정하는 경우만 시험합니다. 1568 판본은 원문 인용이 없어 시험하지 않습니다.
- 경기도 생활폐기물 수집·운반은 전용 별표 없이 별표 1-1(단순노무)을 적용합니다.
- 인용 표의 문장은 구간 번호 뒤에서 끊기는 경우가 있습니다. 분석 문서 3장이 대상
  공고문이 'X. 추정가격 … 구간'을 함께 적는다고 확인했으므로, 끊긴 문장에는 구간
  표기만 이어 붙여 같은 문단으로 재현합니다. 금액·배점 값은 넣지 않습니다.
"""

from __future__ import annotations

from datetime import date

import pytest

from src.app.services.method_reclass_rules import TextSegment, judge_notice_texts

BUSAN_GENERAL_ID = "SERVC_LOCAL_BUSAN_20250626_ATTACH_01"
BUSAN_SIMPLE_ID = "SERVC_LOCAL_BUSAN_20250626_SIMPLE_LABOR"
SEOUL_GENERAL_ID = "SERVC_LOCAL_SEOUL_20240812_ATTACH_01"
SEOUL_SIMPLE_ID = "SERVC_LOCAL_SEOUL_20240812_SIMPLE_LABOR"
ULSAN_SIMPLE_ID = "SERVC_LOCAL_ULSAN_20220810_SIMPLE_LABOR"
INCEON_GENERAL_ID = "SERVC_LOCAL_INCHEON_20251224_ATTACH_01"
INCEON_SIMPLE_ID = "SERVC_LOCAL_INCHEON_20251224_SIMPLE_LABOR"
JEONBUK_GENERAL_ID = "SERVC_LOCAL_JEONBUK_20240118_ATTACH_01"
JEONBUK_SIMPLE_ID = "SERVC_LOCAL_JEONBUK_20240118_SIMPLE_LABOR"
CB_SIMPLE_ID = "SERVC_LOCAL_CB_20231020_SIMPLE_LABOR"
GB_1571_SIMPLE_ID = "SERVC_LOCAL_GB_20260108_ATTACH_01"
DAEJEON_SIMPLE_ID = "SERVC_LOCAL_DAEJEON_20260101_SIMPLE_LABOR"
GG_SIMPLE_ID = "SERVC_LOCAL_GG_20250808_ATTACH_1_1"
GG_INSURANCE_ID = "SERVC_LOCAL_GG_20250808_ATTACH_1_5"

# (공고번호, 공고일, 공고명, 인용 문단, 기대 rule_key)
# 인용 문단은 core4_rule_key_gap_20261208.tsv 의 quote 를 그대로 쓰고, 구간 번호 뒤에서
# 끊긴 문장만 '추정가격 구간'을 이어 붙였습니다.
ANNEX_ROW_CASES = (
    (
        "R25BK01233421",
        date(2025, 12, 16),
        "2026년 한마음스포츠센터 미화 용역",
        "나.적격심사세부평가는「부산광역시일반용역적격심사세부기준」<별표1>에따라평가되며,"
        "예정가격이하로서낙찰하한율(87.745%)이상최저가입찰자순으로적격심사를하여"
        "종합평점이95점이상인입찰자를낙찰자로결정합니다.",
        BUSAN_SIMPLE_ID,
    ),
    (
        "R26BK01877177",
        date(2026, 12, 3),
        "2027년도 기장도서관 청사관리(경비·환경) 용역",
        "가.「부산광역시일반용역적격심사세부기준(부산광역시공고제2025-1981호,2025.6.10.)」"
        "【별표1】「추정가격5억원미만2억원이상」에의하여예정가격이하낙찰하한율(87.745%)"
        "이상최저가입찰자순으로적격심사를하여종합평점이95점이상인자를낙찰자로결정합니다.",
        BUSAN_SIMPLE_ID,
    ),
    (
        "R25BK01232496",
        date(2025, 12, 16),
        "2026년 지역관광 안테나숍 미화 및 시설관리 용역",
        "1)평가기준:서울특별시일반용역적격심사세부기준"
        "(별표1:3.추정가격5억원미만2억원이상인용역)을적용",
        SEOUL_SIMPLE_ID,
    ),
    (
        "R26BK01299898",
        date(2026, 2, 2),
        "(긴급)서울특별시교육청 신청사 미화, 당직 용역 계약",
        "나.적격심사는「서울특별시일반용역적격심사세부기준」<별표1>의1. 추정가격 구간",
        SEOUL_SIMPLE_ID,
    ),
    (
        "R26BK01307975",
        date(2026, 2, 2),
        "(긴급)서울특별시교육청 신청사 시설관리 용역",
        "나.적격심사는「서울특별시일반용역적격심사세부기준」<별표1>의1. 추정가격 구간",
        SEOUL_SIMPLE_ID,
    ),
    (
        "R26BK01368476",
        date(2026, 3, 4),
        "2026년 노량진배수지외 6개소 항청소용역(연간단가)",
        "및서울특별시일반용역적격심사세부기준〈별표1〉의\U000f08523. 추정가격 구간",
        SEOUL_SIMPLE_ID,
    ),
    (
        "R26BK01872820",
        date(2026, 12, 3),
        "서울특별시 기술교육원 중부캠퍼스 경비 및 미화 용역",
        "라.적격심사에적용되는세부기준은「서울특별시일반용역적격심사세부기준」"
        "(별표1:추정가격5억원미만2억원이상인용역적격심사항목및배점한도)에의합니다.",
        SEOUL_SIMPLE_ID,
    ),
    (
        "R26BK01343238",
        date(2026, 2, 19),
        "2026년도 천상계통 배수지 정기청소 용역",
        "나.「울산광역시일반용역적격심사세부기준(울산광역시공고제2022-1100호)」"
        "[별표1]4. 추정가격 구간",
        ULSAN_SIMPLE_ID,
    ),
    (
        "R26BK01406622",
        date(2026, 3, 23),
        "2026년 정수공정 정기청소 용역",
        "나.「울산광역시일반용역적격심사세부기준(울산광역시공고제2022-1100)호」"
        "[별표1]3. 추정가격 구간",
        ULSAN_SIMPLE_ID,
    ),
    (
        "R26BK01257000",
        date(2026, 1, 2),
        "2026년 군산시 농업기술센터 청소대행 용역",
        "라.낙찰자결정은「전북특별자치도일반용역적격심사세부기준」<별표1>4. 추정가격 구간",
        JEONBUK_SIMPLE_ID,
    ),
    (
        "R26BK01336920",
        date(2026, 2, 13),
        "2026년 (재)익산푸드통합지원센터 식자재 운송직 등 근로자 파견 용역",
        "라.적격심사평가기준(1)「전북특별자치도일반용역적격심사세부기준」"
        "[별표1](추정가격5억원미만2억원이상인용역)을적용함.",
        JEONBUK_GENERAL_ID,
    ),
    (
        "R26BK01265191",
        date(2026, 1, 14),
        "충청북도 도립파크골프장 시설관리용역",
        "나.낙찰자결정은「지방자치단체를당사자로하는계약에관한법률시행령」제42조및"
        "충청북도일반용역적격심사세부기준"
        "(충청북도공고제2023-1428호,2023.10.18.)의별표1적격심사항목및배점한도"
        "(추정가격2억원이상5억원미만)를준용하여,예정가격이하낙찰하한율(87.745%)"
        "이상으로서최저가격으로입찰한순으로심사해종합평점이95점이상인자를"
        "낙찰자로결정합니다.",
        CB_SIMPLE_ID,
    ),
    (
        "R26BK01549292",
        date(2026, 5, 28),
        "2026년 대전 코디세이 캠퍼스 시설관리용역(경비, 청소)",
        "\u110b적격심사는대전광역시일반용역적격심사세부기준(제2025-9528호)[별표1-1]"
        "청소\u30fb시설물경비\u30fb시설물관리용역적격심사평가기준추정가격2억원미만"
        "심사항목및배점한도에의거하여진행됩니다.",
        DAEJEON_SIMPLE_ID,
    ),
)

# 판본·전용 별표 시험. 1571 판본 인용, 751 판본 생활폐기물, 748 판본 보험용역을
# 각각 고정합니다.
EDITION_CASES = (
    (
        "R26BK01857511",
        date(2026, 11, 26),
        "2027년 포항융합기술산업지구 5개동 청소관리 용역",
        "나.본입찰은「지방자치단체를당사자로하는법률」시행령제42조및"
        "경상북도일반용역등적격심사세부기준(2026.1.8.예규제1571호,별표1)에의거"
        "예정가격이하로서낙찰하한율(87.745%)이상최저가입찰자순으로적격심사하여"
        "종합평점이95점이상인업체를낙찰(예정)자로결정합니다.",
        GB_1571_SIMPLE_ID,
    ),
    (
        "R26BK01863833",
        date(2026, 11, 30),
        "2026년 생활폐기물 수집·운반 용역",
        "나.적격심사기준및낙찰자결정은“경기도일반용역적격심사세부기준지침[경기도예규제"
        "751호(2026. 4. 15.) <별표 1-1> 단순노무 용역 적격심사 세부기준",
        GG_SIMPLE_ID,
    ),
    (
        "R26BK01453642",
        date(2026, 4, 1),
        "2026년 경기도 보험용역",
        "나.예정가격이하로서낙찰하한율(47.995%)이상최저가로제출한자순으로"
        "경기도일반용역적격심사세부기준지침(경기도예규제748호)[별표1-5]에따라심사하여"
        "종합평점이85점이상인자를낙찰자로결정합니다.",
        GG_INSURANCE_ID,
    ),
)


def _judge(
    notice_date: date,
    title: str,
    quote: str,
) -> object:
    texts = (
        f"가. 용 역 명 : {title}",
        quote,
        "본 입찰은 적격심사 대상 용역입니다.",
    )
    segments = [
        TextSegment("입찰공고문.hwp", f"문단 {index}", text) for index, text in enumerate(texts)
    ]
    return judge_notice_texts(segments, notice_date=notice_date)


@pytest.mark.parametrize(
    ("notice_no", "notice_date", "title", "quote", "expected"),
    ANNEX_ROW_CASES,
    ids=[case[0] for case in ANNEX_ROW_CASES],
)
def test_annex_one_rows_resolve_by_title_work(
    notice_no: str,
    notice_date: date,
    title: str,
    quote: str,
    expected: str,
) -> None:
    """별표 1 한 별표의 두 행을 공고명 업무 낱말로 고릅니다."""
    verdict = _judge(notice_date, title, quote)
    assert verdict.verdict == "qualification", notice_no
    assert verdict.rule_key == expected, notice_no


@pytest.mark.parametrize(
    ("notice_no", "notice_date", "title", "quote", "expected"),
    EDITION_CASES,
    ids=[case[0] for case in EDITION_CASES],
)
def test_annex_editions_and_dedicated_annexes(
    notice_no: str,
    notice_date: date,
    title: str,
    quote: str,
    expected: str,
) -> None:
    """경북 1571, 경기 751 생활폐기물·748 보험 별표를 판본에 맞게 고릅니다."""
    verdict = _judge(notice_date, title, quote)
    assert verdict.verdict == "qualification", notice_no
    assert verdict.rule_key == expected, notice_no


def test_ambiguous_annex_one_without_work_evidence_stays_unresolved() -> None:
    """업무 낱말이 특수 분야로만 읽히면 별표 1 행을 임의로 고르지 않습니다."""
    verdict = _judge(
        date(2026, 3, 1),
        "2026년 음식물류 폐기물 처리 용역",
        "라.낙찰자결정은「전북특별자치도일반용역적격심사세부기준」<별표1>4. 추정가격 구간",
    )
    assert verdict.verdict == "qualification"
    assert verdict.rule_key is None


# 2026-12-12 재작업에서 확인한 두 결함을 고정합니다.
# 1) 청사관리·시설관리 업무 낱말만 있는 공고는 종전(main)에 별표 1 행을 고르지 못해
#    키가 없었습니다. 다만 2차 리뷰 반려(ANREV2) 뒤에는 원문 정의(부산 제2조②)가
#    원가계산서의 보통인부 노임단가 적용으로 두 행을 가르므로, 청사·건물·시설(물)관리
#    업무는 공고명만으로 행을 고르지 않습니다. 첨부 제목의 '유지관리' 낱말 하나로
#    같은 업무가 반대 행을 받지 않게 합니다.
# 2) 별표 1 인용을 넓게 읽으면서 임차·구매 공고에 '단순노무 외' 행 키가 붙었습니다.
#    업무 근거가 임차·구매뿐이면 키를 내지 않아야 합니다.
# 3) 이미 키가 있던 인천 별표 1 인용은 그대로 두어 소실이 없어야 합니다.
ANNEX_ROW_GUARD_CASES = (
    (
        "R25BK01211531",
        date(2025, 12, 8),
        "2026년 부산광역시 기장군청(보건소 포함) 청사관리 용역",
        "가.「부산광역시일반용역적격심사세부기준(부산광역시공고제2025-1981호,2025.6.10.)」"
        "【별표1】「추정가격10억원이상」에의하여예정가격이하낙찰하한율(87.745%)이상"
        "최저가입찰자순으로적격심사를하여종합평점이95점이상인자를낙찰자로결정합니다.",
        BUSAN_SIMPLE_ID,
    ),
    (
        "R26BK01328234",
        date(2026, 2, 10),
        "2026년 원주시 교육발전특구 배움스쿨버스 지원사업 버스 임차 용역",
        "나.본입찰은적격심사대상용역으로서「강원특별자치도일반용역적격심사세부기준」"
        "[별표1]4. 추정가격 구간",
        None,
    ),
    (
        "R26BK01650266",
        date(2026, 7, 24),
        "2026년 하반기 제1서울창의예술교육센터(은평) 학교연계 프로그램 체험버스 임차용역",
        "나.낙찰자는예정가격이하로서예정가격대비낙찰하한율(87.745%)이상최저가격으로"
        "입찰한자의순으로해당계약이행능력을별첨「서울특별시일반용역적격심사세부기준」"
        "<별표1>4. 추정가격 구간",
        None,
    ),
    (
        "R26BK01270235",
        date(2026, 1, 15),
        "2026년 금정국민체육센터 셔틀버스 운행 용역",
        "나.「부산광역시일반용역적격심사세부기준(부산광역시공고제2025-1981호,2025.6.10.)」"
        "【별표1】「추정가격5억원미만2억원이상」에의하여예정가격이하낙찰하한율(87.745%)"
        "이상최저가입찰자순으로적격심사를하여종합평점이95점이상인자를낙찰자로결정합니다.",
        None,
    ),
    (
        "R26BK01734427",
        date(2026, 9, 17),
        "출퇴근 버스 운행 용역",
        "가.본용역은적격심사대상으로「인천광역시일반용역적격심사세부기준」[별표1]“3. 추정가격 구간",
        INCEON_GENERAL_ID,
    ),
)


@pytest.mark.parametrize(
    ("notice_no", "notice_date", "title", "quote", "expected"),
    ANNEX_ROW_GUARD_CASES,
    ids=[case[0] for case in ANNEX_ROW_GUARD_CASES],
)
def test_annex_one_row_guard_keeps_base_keys_and_drops_rentals(
    notice_no: str,
    notice_date: date,
    title: str,
    quote: str,
    expected: str | None,
) -> None:
    """행 선택은 업무 근거가 있을 때만 하고, 종전 키는 지우지 않습니다."""
    verdict = _judge(notice_date, title, quote)
    assert verdict.verdict == "qualification", notice_no
    assert verdict.rule_key == expected, notice_no


def test_ambiguous_row_helper_requires_new_citation_shape() -> None:
    """종전 규칙이 결정 어구로 인정한 문장은 행 선택 도우미가 가로채지 않습니다."""
    from src.app.services.method_reclass_rules import _local_ambiguous_annex_row

    citation = (
        "가.「부산광역시일반용역적격심사세부기준(부산광역시공고제2025-1981호)」"
        "【별표1】「추정가격10억원이상」에의하여적격심사를합니다."
    )
    titles = ["2026년 부산광역시 기장군청(보건소 포함) 청사관리 용역"]
    assert _local_ambiguous_annex_row(citation, titles, "부산광역시") == (False, None)
    handled, row = _local_ambiguous_annex_row(citation, titles, "부산광역시", new_shape=True)
    assert handled is True
    # 청사관리는 시설·방호·청소에 설비 운전·유지관리가 섞이는 이름이라, 원문 정의
    # (부산 제2조②)가 직접 드는 시설물관리 업무라서, 첨부 제목 낱말과 무관하게
    # 단순노무 행입니다.
    assert row == "SIMPLE_LABOR"


# ANREV2 반려 1건. 일광교육행복타운 청사관리(R26BK01859312)는 과업지시서 파일명의
# '청사 유지관리' 낱말 때문에 '단순노무 외' 행을, 같은 기장군 청사관리(R25BK01211531)는
# '단순노무' 행을 받았습니다. 부산 별표 1 의 구분은 제2조②가 "일반용역 중 청소, 검침,
# 시설물경비, 시설물관리 등 … 단순노무에 의하여 이행되는 용역"으로 정의하므로(2쪽,
# 추출 원문 :28) 청사관리·건물관리·시설(물)관리는 단순노무 행입니다. 첨부 제목의
# '유지관리' 낱말 하나로 행이 뒤집히지 않아야 하며, 두 공고는 같은 행을 받아야 합니다.
# 전기·기계설비 운전이나 소방·승강기 유지보수처럼 별도 기술 분야가 제목에 함께 적힌
# 경우에만 행을 확정하지 않습니다. 같은 원칙을 두 행이 갈리는 다른 시·도에도 적용합니다.
BUSAN_MIXED_WORK_CASES = (
    (
        "R25BK01211531",
        date(2025, 12, 8),
        ("입찰공고문.hwp", "2026년 부산광역시 기장군청(보건소 포함) 청사관리 용역"),
    ),
    (
        "R26BK01859312",
        date(2026, 11, 26),
        (
            "과업지시서[2027년 일광교육행복타운 관리용역 청사 유지관리 용역].hwpx",
            "2027년 일광교육행복타운 청사관리 용역",
        ),
    ),
)

BUSAN_SIMPLE_WORK_CASE = (
    "R25BK01233421",
    date(2025, 12, 16),
    ("입찰공고문.hwp", "2026년 한마음스포츠센터 미화 용역"),
)


def _judge_with_attachment_title(
    notice_date: date,
    file_name: str,
    title: str,
) -> object:
    quote = (
        "가.「부산광역시일반용역적격심사세부기준(부산광역시공고제2025-1981호,2025.6.10.)」"
        "【별표1】「추정가격5억원미만2억원이상」에의하여예정가격이하낙찰하한율(87.745%)"
        "이상최저가입찰자순으로적격심사를하여종합평점이95점이상인자를낙찰자로결정합니다."
    )
    segments = [
        TextSegment(file_name, "문단 0", f"가. 용 역 명 : {title}"),
        TextSegment(file_name, "문단 1", quote),
        TextSegment(file_name, "문단 2", "본 입찰은 적격심사 대상 용역입니다."),
    ]
    return judge_notice_texts(segments, notice_date=notice_date)


@pytest.mark.parametrize(
    ("notice_no", "notice_date", "title_parts"),
    BUSAN_MIXED_WORK_CASES,
    ids=[case[0] for case in BUSAN_MIXED_WORK_CASES],
)
def test_building_management_work_gets_same_simple_row(
    notice_no: str,
    notice_date: date,
    title_parts: tuple[str, str],
) -> None:
    """실질 같은 청사관리 공고는 첨부 제목 낱말과 무관하게 같은 단순노무 행입니다."""
    verdict = _judge_with_attachment_title(notice_date, *title_parts)
    assert verdict.verdict == "qualification", notice_no
    assert verdict.rule_key == BUSAN_SIMPLE_ID, notice_no


def test_pure_simple_work_still_gets_simple_row() -> None:
    """청소·미화처럼 정의가 직접 드는 업무는 종전대로 단순노무 행을 고릅니다."""
    notice_no, notice_date, title_parts = BUSAN_SIMPLE_WORK_CASE
    verdict = _judge_with_attachment_title(notice_date, *title_parts)
    assert verdict.verdict == "qualification", notice_no
    assert verdict.rule_key == BUSAN_SIMPLE_ID, notice_no
