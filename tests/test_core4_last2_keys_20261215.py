"""4개 업종 남은 공고 두 건의 rule_key 시험 (LAST2KEYS, 2026-12-15).

사용자 결정(2026-12-15)은 두 공고에 대한 것입니다.
 - 대전 R26BK01884906_000 은 12-13 두 행 동치 결정을 대전 기준까지 넓혀 일반 행 키와 근거
   '두 행 동치'를 붙입니다. 대전 별표 6 의 청소·시설물경비·시설물관리 행과 소프트웨어·
   폐기물처리·기타 일반 행은 2억원 미만에서 산식·통과점수 95점·낙찰하한율 87.745% 가
   같습니다.
 - 양재 R26BK01846502_001 은 공고 등록 정보(낙찰방법 적용기준·낙찰방법명)와 첨부 원문이
   인쇄한 하한율 89.995% 가 함께 맞을 때만 조달청 일반용역 시설분야 5억원 미만 키를
   붙입니다. 같은 공고 000 차수의 87.745% 는 조달청 시설분야 값이 아니어서 키를 붙이지
   않습니다.

이 파일의 문단은 모두 읽기 전용 원문(.cache/k2/texts/*.json.gz)에서 그대로 옮겨 적은
것입니다. 양성 시험은 공개 진입점(judge_notice_texts)을 쓰므로 기준 코드(main)에서 키가
비어 단언 실패하고 이 브랜치에서 통과합니다. 음성 시험은 오분류 방지용이며 기준 코드에서도
통과합니다.
"""

# 원문 문단을 그대로 옮겨 적어 원문에 쓰인 특수 문자를 시험 파일에서도 그대로 씁니다.
# ruff: noqa: RUF001

from __future__ import annotations

from datetime import date

import pytest

from src.app.services.method_reclass_rules import TextSegment, judge_notice_texts

PPS_FACILITY_POST = "SERVC_QUAL_POST_20260526_ATTACH_01"
DAEJEON_GENERAL = "SERVC_LOCAL_DAEJEON_20260101_ATTACH_01"
EQUIVALENT_BASIS = "두 행 동치"
REGISTRATION_BASIS = "공고 등록 정보"
YANGJAE_STANDARD = "조달청 일반용역 적격심사 세부기준"
YANGJAE_METHOD = "적격심사제-시설분야용역 적격심사 추정가격 5억원 미만"

# 대전 R26BK01884906_000 의 공고문 쪽 3. 2단 조판이 뒤섞여 추출된 문단이며, 별표·금액 구간·
# 낙찰하한율은 인쇄하지 않고 「대전광역시 일반용역 적격심사 세부기준」 인용만 남습니다.
DAEJEON_NOTICE_P3 = (
    "택한 방법으로 평가합니다. 기준비율은 한국은행 발행 최근년도 기업경영\n"
    "《계약업체의 안전 및 보건 확보 의무사항(법 제4조, 제9조)》\n"
    "분석 “N74-76. 사업시설관리, 사업지원 및 임대서비스업”의 자기자본 비율\n"
    "① 재해예방에 필요한 인력․예산․점검 등 안전보건관리체계의 구축 및 그 이행\n"
    "32.51%, 유동비율 125.38% 를 적용합니다.\n"
    "② 재해 발생 시 재발방지 대책의 수립 및 그 이행\n"
    "③ 중앙행정기관․지자체가 관계 법령에 따라 개선, 시정 등을 명한 사항 이행 다. 동일가격으로 입찰한 자가 2인 이상인 경우 종합평점이 높은 자를\n"
    "④ 안전․보건 관계 법령에 따른 의무이행에 필요한 관리상의 조치 낙찰자로 결정하며, 종합평점도 동일한 경우에는 ‘국가종합전자조\n"
    "달시스템 전자입찰특별유의서’ 제15조(동일가격입찰인 경우의 낙찰\n"
    "다. 「산업안전보건법」제61조에 따라 최종 낙찰된 업체는 계약 체결 전 안전보\n"
    "자 결정)에 의거 전자조달시스템을 통해 자동 추첨하여 낙찰자를 결\n"
    "건관리 계획서를 사업(감독)부서로 제출 후 최종 계약 체결함을 알려드립니다.\n"
    "정합니다.\n"
    "8. 입찰참가 신청 및 입찰보증금 납부\n"
    "10. 입찰의 무효\n"
    "가. 본 입찰은 전자입찰로서 별도의 입찰참가 신청을 하지 않아도 되며,\n"
    "가.「지방자치단체를 당사자로 하는 계약에 관한 법률 시행령」제39조\n"
    "국가종합전자조달시스템(나라장터)을 이용하여 입찰에 참가하는 것으로\n"
    "(입찰서의 제출ㆍ접수 및 입찰의 무효)제4항, 같은 법 시행규칙 제42조\n"
    "합니다.\n"
    "(입찰무효) 및「지방자치단체 입찰 및 계약집행기준」제8장 입찰유\n"
    "나. 입찰보증금은「지방자치단체를 당사자로 하는 계약에 관한 법률\n"
    "의서의 제2절‘12-다’에 해당되는 입찰은 무효입니다.\n"
    "시행령」제37조(입찰보증금)제3항의 규정에 의하여 면제합니다.(단,\n"
    "나. 입찰참가자격등록증상의 상호 및 대표자(수인대표인 경우 대표자\n"
    "낙찰자가 계약을 체결하지 아니한 경우 입찰보증금에 해당하는 금액을\n"
    "전원의 성명을 모두 등재, 각자 대표도 해당)가 법인등기부등본상의\n"
    "납부할 것을 보장하기 위한 지급확약서를 제출하여야 합니다.)\n"
    "상호, 대표자와 다른 경우에는 입찰참가자격등록증을 변경등록하고\n"
    "다. 입찰보증금의 대전과학산업진흥원(이하‘진흥원’이라 한다.) 귀속 등에\n"
    "입찰에 참여하여야 하며, 입찰대리인 등을 변경등록하지 않고 참여한\n"
    "관하여는「지방자치단체를 당사자로 하는 계약에 관한 법률 시행령」\n"
    "경우 무효입니다.(공동수급 구성원 전원 해당)\n"
    "제37조(입찰보증금) 및 제38조(입찰보증금의 세입조치)에 따릅니다.\n"
    "다. 위‘가항’에 따른 무효 여부 확인을 위하여 등록정보 확인을 위한\n"
    "(입찰금액의 25/1000)\n"
    "서류(법인등기부등본, 입찰대리임을 확인할 수 있는 서류, 관련되는\n"
    "라. 안전입찰서비스에 대한 사항은 공고문 하단에 명시하며, 입찰참가자는\n"
    "면허 등을 증명하는 서류 등)를 진흥원에서 요청하는 경우, 낙찰대상자는\n"
    "이를 반드시 숙지하여 참가하여야 합니다.\n"
    "진흥원에 해당 서류를 제출하여야 합니다.\n"
    "9. 예정가격 및 낙찰자 결정\n"
    "11. 청렴계약이행\n"
    "가. 예정가격은 국가종합전자조달시스템(나라장터)에 의하여 기초금액의\n"
    "가. 본 입찰에 참가하고자 하는 자는 진흥원과의 청렴계약이행을 준수\n"
    "±3% 범위 내에서 서로 다른 15개의 복수예비가격을 작성하고, 랜덤\n"
    "하겠다는 것에 동의한 것으로 간주하며, 낙찰자는 계약 시 청렴계약\n"
    "정렬방식에 의해 배열된 복수예비가격을 입찰참가자 전원이 2개씩\n"
    "이행 서약서(대표자가 서명)를 제출하여야 합니다.\n"
    "선택하여 가장 많이 선택된 4개의 예비가격을 산술평균한 가격으로\n"
    "합니다.\n"
    "12. 기타사항\n"
    "나. 낙찰자 결정은「대전광역시 일반용역 적격심사 세부기준」에 따릅니다.\n"
    "가. 본 입찰의 용역기간은 2027. 1. 1. ~ 2027. 12. 31.(1년간)이나, 대전광역시 K\n"
    "* 경영상태는 재무비율 평가방법과 신용평가방법 중 적격심사 대상자가 선\n"
    "켄달스퀘어 조성사업 등의 추진 상황에 따라 변경될 수 있습니다.\n"
    "- 5 - - 6 -"
)

# 같은 공고 과업지시서 쪽 9. 4개 업종 업무 낱말(청소)과 업무 범위 문장이 있어 잔여 규칙의
# 4개 업종 게이트를 통과합니다.
DAEJEON_TASK_P9 = (
    "Ⅱ. 시설관리 과업지시서\n"
    "1. 시설개요\n"
    "가. 소 재 지 : 대전광역시 유성구 가정로 99(신성동)\n"
    "나. 대 지 면 적 : 61,690.5㎡\n"
    "다. 건 축 면 적 : 6,746.48㎡\n"
    "라. 연 면 적 : 15,346.76㎡\n"
    "2. 업무범위 및 근무인원 인수인계\n"
    "가.“용역사”의 관리업무의 범위는 건물 내의 시설 및 설비 기계 장비류, 부지 등\n"
    "에 대한 운영, 유지보수, 보전, 관리 및 수리 등 일체의 제반업무를 포괄한다.\n"
    "위와 관련하여 구입하는 소모품은 용역계약에서 산정한 소모품 구입비에서 충\n"
    "당하며, 대규모 수선이나 공사가 필요한 경우에는 “진흥원”에서 부담한다.\n"
    "단, 시설유지와 관련하여 필요한 자산취득 비용은“진흥원”에 요청할 수 있으\n"
    "며, 용역종료 시 “진흥원”의 소유로 한다.\n"
    "나.“용역사”의 업무한계는 시설설비 관리자가 일반적으로 통상 수행하는 보수,\n"
    "보전, 수리, 교체, 환경미화 및 이설작업 등을 말한다.\n"
    "다. 시설관리자로서의 일상점검과 운영 및 유지관리는 “용역사”가 수행하여야 한다.\n"
    "라.“용역사”의 관리업무의 범위 및 구역에 한해서는 자체 일일청소가 포함된다.\n"
    "마.“용역사”는 근무기간 중 “진흥원”의 별도 요청 시 인원을 교체한다.\n"
    "3. 용역계약기간\n"
    "가. 용역기간은 계약서에 준한다.\n"
    "나. 계약기간 중 계약면적 추가로 인한 “진흥원”의 용역 인원 충원 요청 시 즉시\n"
    "인원을 추가 투입하여야 한다.\n"
    "4. 인원배치 및 주요업무\n"
    "가. 인원 배치 및 인력 운영\n"
    "1) 시설관리 인원은 일반사항에 맞춰 운영한다.\n"
    "2) 인력 운영 중 추가적인 임시 인력 운영이 필요할 경우 계약금액에서 산정한 임\n"
    "시인력비 내에서 일용직을 운영할 수 있다.\n"
    "- 7 -"
)

# 양재 R26BK01846502 변경(001) 차수의 공고문 쪽 1과 과업지시서 문단 38.
YANGJAE_NOTICE_P1 = (
    "[공고] 2026-26호\n"
    "입 찰 공 고(정정공고)\n"
    "1. 입찰에 부치는 사항\n"
    "○ 건 명 : 양재종합사회복지관 경비 용역\n"
    "○ 용 역 기 간 : 2027.01.01.(금)~2027.12.31.(금)\n"
    "○ 과 업 범 위 : 서울특별시 서초구 남부순환로 2610\n"
    "2. 입찰 및 계약방법\n"
    "○ 본 입찰은 국가종합전자조달시스템(나라장터)을 이용한 전자입찰이며, 총액입찰입니다.\n"
    "○ 본 입찰은 서울특별시 지역제한 경쟁입찰 방식으로 진행합니다.\n"
    "○ 본 입찰은 적격심사 대상 용역입니다.\n"
    "○ 예정가격은 관계 법령 및 국가종합전자조달시스템 전자입찰특별유의서에 따라 결정합니다."
)
YANGJAE_TASK_P38_CHANGED = (
    "○ 본 입찰의 낙찰하한율은 예정가격 대비 89.995%로 하며, 예정가격 이하로서 낙찰하한율 "
    "이상으로 입찰한 자 중 최저가격 입찰자부터 순서대로 적격심사를 실시합니다."
)
YANGJAE_TASK_P38_INITIAL = (
    "○ 본 입찰의 낙찰하한율은 예정가격 대비 87.745%로 하며, 예정가격 이하로서 낙찰하한율 "
    "이상으로 입찰한 자 중 최저가격 입찰자부터 순서대로 적격심사를 실시합니다."
)


def _daejeon_segments(*extra: tuple[str, str, str]) -> list[TextSegment]:
    segments = [
        TextSegment(
            file_name="공고문(2027년 대덕특구 재창조 혁신거점공간 부지관리).pdf",
            location="쪽 3",
            text=DAEJEON_NOTICE_P3,
        ),
        TextSegment(
            file_name="과업지시서(2027년 대덕특구 재창조 혁신거점공간 부지관리).pdf",
            location="쪽 9",
            text=DAEJEON_TASK_P9,
        ),
    ]
    segments.extend(TextSegment(*item) for item in extra)
    return segments


def _yangjae_segments(rate_text: str, *, changed: bool) -> list[TextSegment]:
    return [
        TextSegment(
            file_name="공고문(재공고).pdf" if changed else "공고문.pdf",
            location="쪽 1",
            text=YANGJAE_NOTICE_P1,
        ),
        TextSegment(file_name="2027년 과업지시서.hwp", location="문단 38", text=rate_text),
    ]


def _judge_yangjae(
    rate_text: str,
    *,
    changed: bool = True,
    notice_date: date = date(2026, 11, 24),
    estimated_price: int | None = 29_181_818,
    registration_standard: str | None = YANGJAE_STANDARD,
    registration_method_name: str | None = YANGJAE_METHOD,
) -> object:
    return judge_notice_texts(
        _yangjae_segments(rate_text, changed=changed),
        notice_date=notice_date,
        estimated_price=estimated_price,
        registration_standard=registration_standard,
        registration_method_name=registration_method_name,
    )


def test_daejeon_under_200m_equivalent_band_general_row() -> None:
    """대전 R26BK01884906_000: 별표·금액 구간·하한율이 없어 두 행 동치로 일반 행 키입니다.

    공고문은 「대전광역시 일반용역 적격심사 세부기준」만 인쇄하고, 과업지시서 업무는 그 기준
    제2조 ②청소·③시설물경비·④시설물관리 정의에 듭니다. 추정가격 102,486,536원은 2억원
    미만이고 대전 별표 6 두 행의 2억원 미만 하한율이 87.745% 로 같습니다.
    """
    verdict = judge_notice_texts(
        _daejeon_segments(), notice_date=date(2026, 12, 7), estimated_price=102_486_536
    )
    assert verdict.rule_key == DAEJEON_GENERAL
    assert verdict.quote_basis == EQUIVALENT_BASIS


def test_daejeon_two_hundred_million_keeps_key_empty() -> None:
    """음성: 추정가격이 2억원 이상이면 대전 두 행 동치 구간이 아닙니다."""
    verdict = judge_notice_texts(
        _daejeon_segments(), notice_date=date(2026, 12, 7), estimated_price=250_000_000
    )
    assert verdict.rule_key is None
    assert verdict.quote_basis is None


def test_daejeon_without_estimated_price_keeps_key_empty() -> None:
    """음성: 추정가격을 알 수 없으면 두 행 동치 구간을 확정하지 않습니다."""
    verdict = judge_notice_texts(_daejeon_segments(), notice_date=date(2026, 12, 7))
    assert verdict.rule_key is None


def test_daejeon_simple_labor_declaration_keeps_key_empty() -> None:
    """음성: 공고문이 단순노무 행 적용을 밝히면 동치 경로로 일반 행 키를 붙이지 않습니다."""
    declaration = (
        "공고문(2027년 대덕특구 재창조 혁신거점공간 부지관리).pdf",
        "쪽 4",
        "※ 본 용역은 단순노무용역으로 평가합니다.",
    )
    verdict = judge_notice_texts(
        _daejeon_segments(declaration),
        notice_date=date(2026, 12, 7),
        estimated_price=102_486_536,
    )
    assert verdict.rule_key is None


def test_daejeon_other_subtype_citation_keeps_key_empty() -> None:
    """음성: 원문이 다른 세부유형(소프트웨어용역 [별표 1-2])을 지목하면 두 행 동치를 쓰지 않습니다.

    대전 두 행 동치 결정은 원문이 별표·금액 구간·낙찰하한율을 인쇄하지 않아 별표 6 의 두
    행을 가릴 근거가 없을 때만 씁니다. 원문이 다른 세부유형 기준을 지목했는데 별표 6 일반
    행 키를 붙이면 업무 낱말만으로 세부유형을 뒤집는 오탐이 됩니다(R26BK01809733:
    tests/test_djgb_keyword_fallback_20261212.py 의 인용 세부유형 가드).
    """
    other = (
        "공고문(2027년 대전AI배움터 청소 용역).pdf",
        "쪽 2",
        "나. 평가기준은 대전광역시 일반용역 적격심사 세부기준 [별표 1-2] 소프트웨어용역 "
        "적격심사 항목 및 배점한도 추정가격(2억원 미만)입니다.",
    )
    verdict = judge_notice_texts(
        _daejeon_segments(other),
        notice_date=date(2026, 12, 7),
        estimated_price=102_486_536,
    )
    assert verdict.rule_key is None
    assert verdict.quote_basis is None


def test_yangjae_changed_order_gets_registration_facility_key() -> None:
    """양재 R26BK01846502_001: 등록 정보와 인쇄 하한율 89.995% 가 함께 맞아 시설분야 키입니다."""
    verdict = _judge_yangjae(YANGJAE_TASK_P38_CHANGED)
    assert verdict.rule_key == PPS_FACILITY_POST
    assert verdict.quote_basis == REGISTRATION_BASIS


def test_yangjae_initial_order_87_745_keeps_key_empty() -> None:
    """음성: 같은 공고 000 차수의 87.745% 는 조달청 시설분야 값이 아니므로 키가 없습니다."""
    verdict = _judge_yangjae(
        YANGJAE_TASK_P38_INITIAL, changed=False, notice_date=date(2026, 11, 20)
    )
    assert verdict.rule_key is None
    assert verdict.quote_basis is None


def test_yangjae_without_registration_info_keeps_previous_verdict() -> None:
    """음성: 새 인자를 주지 않는 기존 호출은 종전 판정(키 없음)과 같습니다."""
    verdict = _judge_yangjae(
        YANGJAE_TASK_P38_CHANGED,
        registration_standard=None,
        registration_method_name=None,
    )
    assert verdict.rule_key is None
    assert verdict.quote_basis is None


@pytest.mark.parametrize(
    ("standard", "method_name"),
    [
        ("서울특별시 일반용역 적격심사 세부기준", YANGJAE_METHOD),
        (YANGJAE_STANDARD, "적격심사제-일반용역 적격심사 추정가격 5억원 미만"),
        (YANGJAE_STANDARD, "적격심사제-시설분야용역 적격심사 추정가격 5억원 이상"),
        ("관리규정외(기타)", "적격심사제-관리규정외 수기심사(총점입력)"),
    ],
)
def test_yangjae_registration_mismatch_keeps_key_empty(standard: str, method_name: str) -> None:
    """음성: 등록 적용기준·낙찰방법명이 조달청 일반용역 시설분야 5억원 미만이 아니면 키가 없습니다."""
    verdict = _judge_yangjae(
        YANGJAE_TASK_P38_CHANGED,
        registration_standard=standard,
        registration_method_name=method_name,
    )
    assert verdict.rule_key is None


def test_yangjae_five_hundred_million_keeps_key_empty() -> None:
    """음성: 추정가격이 5억원 이상이면 5억원 미만 행 키를 붙이지 않습니다."""
    verdict = _judge_yangjae(YANGJAE_TASK_P38_CHANGED, estimated_price=500_000_000)
    assert verdict.rule_key is None


def test_yangjae_rate_not_matching_edition_keeps_key_empty() -> None:
    """음성: 공고일이 2026-05-26 이전이면 89.995% 는 그 판본 시설분야 값이 아닙니다."""
    verdict = _judge_yangjae(YANGJAE_TASK_P38_CHANGED, notice_date=date(2026, 1, 19))
    assert verdict.rule_key is None


def test_yangjae_other_standard_cited_keeps_key_empty() -> None:
    """음성: 첨부 원문이 다른 기준명을 인쇄하면 등록 정보 경로를 쓰지 않습니다.

    양재 001 원문에 '중소기업자간 경쟁제품 물품 구매 계약이행능력심사 세부기준' 인용 문단을
    더하면 적격 판정은 그대로지만 등록 정보 근거 키는 붙이지 않습니다. 실제
    R26BK01281469_000(한국산업인력공단)이 이 경우였습니다.
    """
    other_standard = TextSegment(
        file_name="2027년 과업지시서.hwp",
        location="문단 55",
        text=(
            "○ 중기부 중소기업자간 경쟁제품 중 물품의 구매에 관한 계약이행능력심사 세부기준 "
            "제4조 제1항 제3호 [별표3](계약이행능력심사 항목 및 배점한도_추정가격 고시금액 미만)"
        ),
    )
    verdict = judge_notice_texts(
        [*_yangjae_segments(YANGJAE_TASK_P38_CHANGED, changed=True), other_standard],
        notice_date=date(2026, 11, 24),
        estimated_price=29_181_818,
        registration_standard=YANGJAE_STANDARD,
        registration_method_name=YANGJAE_METHOD,
    )
    assert verdict.verdict == "qualification"
    assert verdict.rule_key is None
    assert verdict.quote_basis is None


def test_seoul_equivalent_decision_result_unchanged() -> None:
    """기존 호출 동일성: 서울·인천 두 행 동치 판정은 새 인자 없이도 그대로입니다."""
    from tests.test_core4_equiv_20261214 import SEGMENTS as EQUIV_SEGMENTS

    verdict = judge_notice_texts(
        [TextSegment(*segment) for segment in EQUIV_SEGMENTS["R26BK01416919_000"]],
        notice_date=date(2026, 3, 24),
    )
    assert verdict.rule_key == "SERVC_LOCAL_INCHEON_20251224_ATTACH_01"
    assert verdict.quote_basis == EQUIVALENT_BASIS


def test_yangjae_registration_key_through_batch(tmp_path) -> None:
    """공개 진입점(배치)으로도 등록 정보를 읽어 시설분야 키를 붙입니다.

    새 인자를 모르는 기준 코드에서는 이 호출이 등록 정보를 넘기지 못해 키가 비므로, 단언이
    기준 코드에서 실패하고 이 브랜치에서 통과합니다.
    """
    from datetime import datetime

    from scripts.reclass_batch import NoticeTarget, TextCache, process_notice
    from src.app.services.attachments.extract import TextUnit

    raw = {
        "stdNtceDocUrl": "https://www.g2b.go.kr/a.hwp",
        "ntceSpecDocUrl1": "https://www.g2b.go.kr/b.pdf",
        "ntceSpecFileNm1": "공고문(재공고).pdf",
        "sucsfbidMthdAppStd": YANGJAE_STANDARD,
        "sucsfbidMthdNm": YANGJAE_METHOD,
        "presmptPrce": "29181818",
    }
    target = NoticeTarget(
        bid_ntce_no="R26BK01846502",
        bid_ntce_ord="001",
        category="Servc",
        source_method_code="낙030022",
        raw_data=raw,
        bid_ntce_dt=datetime(2026, 11, 24, 10, 0, 0),
    )
    record = process_notice(
        target,
        download=lambda url: b"%PDF-1.4 fake",
        extractor=lambda data, name: [
            TextUnit("para", 1, YANGJAE_NOTICE_P1),
            TextUnit("para", 2, YANGJAE_TASK_P38_CHANGED),
        ],
        text_cache=TextCache(tmp_path / "texts"),
        work_dir=tmp_path / "files",
    )
    assert record is not None
    assert record["rule_key"] == PPS_FACILITY_POST
    assert record["quote_basis"] == REGISTRATION_BASIS
