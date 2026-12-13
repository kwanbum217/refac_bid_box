"""CITE 조사 원인 A 규칙 시험 (2026-12-13).

`.orca/evidence/core4_cite_20261213.md` 3장 설계안과
`.orca/evidence/core4_cite_20261213.tsv` 79행의 확정 판정 문장을 문단으로 재현해,
조달청 일반용역 적격심사 기준 인용이 별표 하나를 확정하는지 고정합니다.

- A5: 추출본의 NUL(U+0000) 제어문자가 기준명을 갈라도 같은 인용으로 읽습니다.
- A1: 적용 어구가 기준명 뒤 40자를 넘어도 별표·세부유형이 한 창에 있으면 읽습니다.
- A2: '조달청공고' 삽입, '적격' 누락, '세분기준' 오타, 「」 분리 표기를 같은 기준으로 봅니다.
- A3: 별표·조문 번호만 지목한 인용을 별표 사상표로 세부유형에 옮깁니다.
- A7: 날짜·고시번호 꼬리에서 끊긴 문장을 이어 붙입니다.
- A9: 서술어 없이 별표와 세부유형만 붙은 지목도 인용으로 봅니다.
- A4: 세부유형 표기가 기준명과 같은 문단의 앞쪽에 있어도 그 별표로 확정합니다.
- A8: '준용'을 적용 어구로 읽습니다.
- A6: 같은 등급의 키가 갈리면 근거 파일 우선순위가 높은 키를 쓰고, 같은 별표의 띠
  표기 차이(@under)만 남으면 접미를 뗀 규칙 ID 로 확정합니다.

음성 시험은 원문 지목이 없는 공고(기준명만·참고 규정 나열), 사설 번호로 매긴 첨부
기준표, 금액 띠를 밝히지 않은 수요기관지정형에 키가 붙지 않는지 확인합니다.

인용 가드의 지원 판정(`_pps_boilerplate_key_supported`)은 하위 경로 둘로 갈립니다. 기준명
앞에서 적용을 선언하는 문형(`_PPS_DECLARATION_BEFORE`)을 인정하는 경로와, 선언 창에서 다른
세부유형을 지목하면 기각하는 경로입니다. 두 경로를 R26BK01867783(양성·키 유지)과
R26BK01299017(음성·키 제거)의 원문 문단 형태로 각각 고정합니다.
"""

from __future__ import annotations

from datetime import date

from src.app.services.method_reclass_rules import TextSegment, judge_notice_texts

FACILITY = "SERVC_QUAL_POST_20260526_ATTACH_01"
# 조달청 일반용역 세부기준은 개정 전 판(2025-09-01)이 시설분야 낙찰하한율 87.995% 를,
# 이후 판(2026-05-26)이 89.995% 를 인쇄합니다. main 의 행 선택 규칙 G5 는 인쇄율로 판본을
# 가르므로, 공고문이 87.995% 를 인쇄하는 문서는 같은 시설분야 별표라도 2025-09-01 판 키가
# 됩니다. 이 시험의 판정 문장도 87.995% 를 인쇄하므로 PRE 판 키를 기대합니다.
FACILITY_PRE = "SERVC_QUAL_PRE_20250901_ATTACH_01"
FREIGHT_UNDER = "SERVC_QUAL_POST_20260526_ATTACH_10"
FREIGHT_OVER = "SERVC_QUAL_POST_20260526_ATTACH_11"
NOTICE_DATE = date(2026, 1, 5)
DECISION = (
    "나.예정가격이하로서낙찰하한율(87.995%)이상최저가격으로입찰한자순으로"
    "적격심사를하여종합평점85점이상인자를낙찰자로결정합니다."
)


def _judge(*paragraphs: tuple[str, str]) -> str | None:
    """문단 목록을 판정해 규칙 키를 돌려줍니다(적격심사 확정일 때만)."""
    segments = [
        TextSegment(file_name=file_name, location=f"{file_name}#문단 {index}", text=text)
        for index, (file_name, text) in enumerate(paragraphs)
    ]
    verdict = judge_notice_texts(segments, notice_date=NOTICE_DATE)
    assert verdict.verdict == "qualification"
    return verdict.rule_key


def test_a5_control_chars_keep_standard_name() -> None:
    """NUL 제어문자가 기준명 글자 사이에 있어도 시설분야 별표 2 인용으로 읽습니다."""
    paragraph = (
        "-조달청\u0000일반용역\u0000적격심사\u0000세부기준\u0000제5조제1항제2호[별표2] "
        "(시설분야용역적격심사:추정가격5억원미만)"
    )
    # 인쇄 하한율 87.995% 는 2025-09-01 판본의 시설분야 별표 값입니다.
    assert _judge(("입찰공고문.hwp", paragraph), ("입찰공고문.hwp", DECISION)) == FACILITY_PRE


def test_a1_citation_verb_beyond_forty_chars() -> None:
    """적용 어구가 공고번호·별표 표기 뒤로 밀려도 같은 인용으로 읽습니다."""
    paragraph = (
        "낙찰자결정방법:적격심사가.본용역은「조달청일반용역적격심사세부기준"
        "(조달청공고제2025-257호,시행2025.9.1.)[별표2]시설분야용역적격심사"
        "(추정가격5억원미만)」에의하여적격심사를실시하여종합평점85점이상인자를낙찰자로결정합니다."
    )
    assert _judge(("입찰공고문.hwp", paragraph)) == FACILITY


def test_a2_inserted_office_word() -> None:
    """'조달청공고'가 기준명에 삽입된 표기를 같은 기준으로 읽습니다."""
    paragraph = (
        "나.예정가격이하로서최저가격으로입찰한순으로조달청공고일반용역적격심사세부기준"
        "(입찰공고일기준)시설분야용역추정가격5억원미만(87.995%)에따라계약이행능력을"
        "심사·평가하여낙찰자를결정합니다."
    )
    assert _judge(("입찰공고문.hwpx", paragraph), ("입찰공고문.hwpx", DECISION)) == FACILITY


def test_a2_missing_qualification_word() -> None:
    """'적격'이 빠진 표기('조달청일반용역심사세부기준')도 같은 기준으로 읽습니다."""
    paragraph = (
        "1)평가기준은조달청일반용역심사세부기준제5조제1항제2호"
        "(시설분야용역추정가격5억원미만)를적용합니다."
    )
    assert (
        _judge(("1_안내(유인경비)청소용역입찰공고.hwp", paragraph), ("입찰공고문.hwp", DECISION))
        == FACILITY
    )


def test_a2_typo_sebun_basis() -> None:
    """'세분기준' 오타 표기도 같은 기준으로 읽고, 첨부 기준표의 별표 2 로 확정합니다."""
    announcement = (
        "가.예정가격의87.995%이상으로견적서를제출한자중"
        "조달청일반용역적격심사세분기준에따른적격심사결과(85점이상)로선정합니다."
    )
    sheet = (
        "[시설분야용역적격심사(조달청일반용역적격심사세부기준).hwp][별표2](제5조제1항제2호관련)"
        "시설분야용역적격심사1.심사항목및배점한도(단위:점)구분심사분야심사항목배점한도"
    )
    # 판정 문장이 인쇄한 87.995% 는 2025-09-01 판본의 시설분야 별표 값입니다.
    assert (
        _judge(
            ("입찰공고문.hwp", announcement),
            ("적격심사 기준표.zip#file 2", sheet),
            ("입찰공고문.hwp", DECISION),
        )
        == FACILITY_PRE
    )


def test_a2_bracket_split_and_freight_annex() -> None:
    """「」가 조달청과 기준명을 갈라도 별표 5의2 화물 인용으로 읽습니다."""
    paragraph = (
        "나.적격심사대상입니다.(조달청「일반용역적격심사세부기준」[별표5의2]"
        "화물육상운송용역적격심사적용)"
    )
    assert _judge(("입찰공고문.hwp", paragraph), ("입찰공고문.hwp", DECISION)) == FREIGHT_UNDER


def test_a3_annex_number_only() -> None:
    """별표 번호만 지목한 인용을 시설분야 별표 2 로 옮깁니다."""
    paragraph = "-조달청일반용역적격심사세부기준(조달청공고제2026-390호)별표2적용"
    assert _judge(("입찰공고문.hwp", paragraph), ("입찰공고문.hwp", DECISION)) == FACILITY


def test_a3_fifth_article_mapping() -> None:
    """제5조제1항제2호 지목을 시설분야 별표로 옮깁니다."""
    paragraph = "나.적격심사평가기준은조달청일반용역적격심사세부기준제5조제1항제2호입니다."
    assert _judge(("입찰공고문.hwp", paragraph), ("입찰공고문.hwp", DECISION)) == FACILITY


def test_a9_designation_without_predicate() -> None:
    """서술어 없이 별표와 세부유형만 붙은 지목도 인용으로 봅니다."""
    paragraph = "나.적격심사대상용역입니다[조달청일반용역적격심사세부기준별표2시설분야용역]"
    # 인쇄 하한율 87.995% 는 2025-09-01 판본의 시설분야 별표 값입니다.
    assert _judge(("입찰공고문.hwp", paragraph), ("입찰공고문.hwp", DECISION)) == FACILITY_PRE


def test_a7_split_citation_recovers_key() -> None:
    """날짜 표기에서 조각난 인용도 적용 어구 창을 넓힌 경로로 별표를 확정합니다."""
    paragraph = (
        "나.본건은조달청일반용역적격심사세부기준(조달청제2026-390호,2026. 7. 24.)"
        "[별표2.시설분야용역(추정가격5억원미만)]에의거적격심사를실시하여"
        "종합평점85점이상인자를낙찰자로결정합니다."
    )
    assert _judge(("입찰공고문.hwp", paragraph)) == FACILITY


def test_a4_marker_earlier_in_same_paragraph() -> None:
    """낙찰하한율 표기의 시설분야가 기준명보다 160자 넘게 앞서 있어도 그 별표로 확정합니다."""
    paragraph = (
        "가.「국가를당사자로하는계약에관한법률시행령」제42조제1항에의거예정가격이하로서"
        "낙찰하한율을기점으로최저가격으로입찰한자(업체)의순으로적격심사하여낙찰자를결정합니다."
        "(낙찰하한율〈일반용역-시설분야〉:예정가격대비87.995%,적격심사통과점수85점이상을적용)"
        "나.본입찰은동일가격입찰에대해전자조달시스템을통해자동으로추첨하는방식이적용됩니다."
        "다.예정가격결정:기초금액±2%범위내에서복수예비가격15개를작성하여그중다순위로선택된"
        "4개번호에해당하는예비가격의산술평균가를예정가격으로합니다."
        "6.적격심사및계약체결가.적격심사기준은계약예규및조달청공고(제2025-257호,2025.6.26.)에"
        "의한「조달청일반용역적격심사세부기준」을적용합니다."
    )
    # 본문이 인쇄한 87.995% 가 2025-09-01 판본의 시설분야 별표를 가리킵니다.
    assert _judge(("붙임 1. 입찰공고문.pdf", paragraph)) == FACILITY_PRE


def test_a8_junyong_verb() -> None:
    """'준용'을 적용 어구로 읽어 시설분야 별표로 확정합니다."""
    paragraph = "가.조달청일반용역적격심사세부기준준용(시설분야용역,추정가격5억원이상)"
    # 인쇄 하한율 87.995% 는 2025-09-01 판본의 시설분야 별표 값입니다.
    assert _judge(("입찰공고문.hwp", paragraph), ("입찰공고문.hwp", DECISION)) == FACILITY_PRE


def test_a6_notice_file_wins_same_level_tie() -> None:
    """같은 등급에서 키가 갈리면 공고문 근거를 첨부 기준표보다 먼저 씁니다."""
    notice = (
        "나.「국가를당사자로하는계약에관한법률시행령」제42조제1항및"
        '조달청일반용역적격심사세부기준(별표2"추정가격5억원미만시설분야용역적격심사")에의거'
        "예정가격이하로서낙찰하한율(87.995%)이상최저가격으로입찰한자순으로적격심사를실시하여"
        "종합평점85점이상인자를낙찰자로결정합니다."
    )
    sheet = (
        "[별표6](제5조제1항제2호관련)보험용역적격심사1.심사항목및배점한도(단위:점)"
        "조달청일반용역적격심사세부기준[별표6]보험용역적격심사적용"
    )
    assert _judge(("1. 입찰공고문.hwp", notice), ("적격심사 기준표.zip#file 1", sheet)) == FACILITY


def test_a6_under_suffix_tie_resolves_to_base() -> None:
    """같은 별표의 띠 표기 차이만 남으면 접미를 뗀 규칙 ID 로 확정합니다."""
    under = (
        "가.조달청일반용역적격심사세부기준(고시금액미만)[별표5의2]화물육상운송용역적격심사적용"
        "하여낙찰자를결정합니다."
    )
    plain = "나.조달청일반용역적격심사세부기준[별표5의2]화물육상운송용역적격심사에따라평가합니다."
    assert _judge(("1. 입찰공고문.hwp", under), ("1. 입찰공고문.hwp", plain)) == FREIGHT_UNDER


def test_positive_freight_over_threshold() -> None:
    """고시금액 이상을 밝힌 화물 별표 5의2 인용은 상위 띠 별표로 확정합니다."""
    paragraph = (
        "다.조달청「일반용역적격심사세부기준」(고시금액이상)[별표5의2]화물육상운송용역적격심사"
        "에따라낙찰자를결정합니다."
    )
    assert _judge(("입찰공고문.hwp", paragraph)) == FREIGHT_OVER


def test_negative_standard_name_only_gets_no_key() -> None:
    """기준명만 인용하고 별표·세부유형 지목이 없으면 키를 붙이지 않습니다."""
    paragraph = "가.본입찰은조달청일반용역적격심사세부기준에의한적격심사대상입니다."
    assert _judge(("입찰공고문.hwp", paragraph), ("입찰공고문.hwp", DECISION)) is None


def test_negative_reference_regulation_list_gets_no_key() -> None:
    """잔여 조항에서 기준명만 나열한 문장은 적용 지목으로 세지 않습니다."""
    paragraph = (
        "나.본공고에정한사항외에는국가를당사자로하는계약에관한법률,동법시행령및시행규칙,"
        "조달청일반용역적격심사세부기준(조달청공고제2023-53호),전자입찰특별유의서,본회규정,"
        "과업지시서(첨부)등을준용합니다."
    )
    assert _judge(("입찰공고문.hwp", paragraph), ("입찰공고문.hwp", DECISION)) is None


def test_guard_private_annex_numbering_rejects_wide_path() -> None:
    """사설 번호로 매긴 첨부 기준표는 인용 인식 확장(원인 A) 경로에서 지목으로 세지 않습니다.

    main 병합 뒤에는 행 선택 규칙 G5 가 인쇄 하한율 87.995% 와 시설분야 표지로 시설분야
    별표를 먼저 확정하므로 판정 키는 2025-09-01 판 시설분야 별표입니다. 인용 가드는 그대로
    동작해, 기준명이 인용이 아닌 첨부 표지로만 적힌 이 문서에서 넓은 경로는 키를 내지
    않습니다.
    """
    sheet = (
        "[붙임4_심사기준일체/[별표0]시설분야용역적격심사(조달청일반용역적격심사세부기준).hwpx]"
        "[별표0](제5조제1항제2호관련)시설분야용역적격심사1.심사항목및배점한도(단위:점)"
    )
    announcement = (
        "나.본공고에정한사항외에는국가를당사자로하는계약에관한법률및조달청일반용역"
        "적격심사세부기준(조달청공고제2023-53호)등을준용합니다."
    )
    paragraphs = (
        ("01. (공고) (붙임4) 심사기준 일체.zip#file 1", sheet),
        ("01. (공고) 입찰공고.hwp", announcement),
        ("01. (공고) 입찰공고.hwp", DECISION),
    )
    assert _judge(*paragraphs) == FACILITY_PRE
    from src.app.services.method_reclass_rules import _dedupe_segments, _wide_document_rule_key

    segments = [
        TextSegment(file_name=file_name, location=f"{file_name}#문단 {index}", text=text)
        for index, (file_name, text) in enumerate(paragraphs)
    ]
    assert _wide_document_rule_key(_dedupe_segments(segments)) is None


def test_negative_designated_type_without_band_gets_no_key() -> None:
    """금액 띠를 밝히지 않은 수요기관지정형은 별표 19 를 대표값으로 고르지 않습니다."""
    paragraph = "○적격심사기준은조달청「일반용역적격심사세부기준」중수요기관지정형을적용합니다."
    assert _judge(("입찰공고문.hwp", paragraph), ("입찰공고문.hwp", DECISION)) is None


# 근로조건 이행확약서 서식의 인건비 지급 문구입니다. 실제 평가 기준과 무관하게 널리 배포되므로
# 이 문구만으로는 별표 2(시설분야용역) 적용 선언으로 세지 않습니다.
WAGE_FORM = (
    "1.인건비는조달청일반용역적격심사세부기준[별표2]"
    "'3.근로조건이행계획의적정성평가기준'에따라\"예정가격산정시적용한노임에낙찰률을곱한"
    '수준이상의임금"을지급하겠습니다.'
)


def test_pps_cited_edition_2016_51_moves_to_history_key() -> None:
    """2016-51호 판본을 인용하면 그 판본의 별표 2(시설분야 접미 02) 키로 옮깁니다."""
    paragraph = (
        "-조달청일반용역적격심사세부기준(조달청공고제2016-51호)제5조제1항제2호[별표2]"
        "에의하여적격심사를실시합니다."
    )
    assert (
        _judge(("입찰공고문.hwp", paragraph), ("입찰공고문.hwp", DECISION))
        == "SERVC_QUAL_HIST_2016_51_ATTACH_02"
    )


def test_pps_cited_edition_2023_53_moves_to_pre_key() -> None:
    """2023-53호 판본을 인용하면 그 판본의 같은 별표 키로 옮깁니다."""
    paragraph = (
        "-조달청일반용역적격심사세부기준(조달청공고제2023-53호)제5조제1항제2호[별표2]"
        "에의하여적격심사를실시합니다."
    )
    assert (
        _judge(("입찰공고문.hwp", paragraph), ("입찰공고문.hwp", DECISION))
        == "SERVC_QUAL_PRE_20230501_ATTACH_01"
    )


def test_negative_wage_form_boilerplate_gets_no_key() -> None:
    """확약서 인건비 서식 조항만 있는 공고에는 적용 선언이 없으므로 키를 붙이지 않습니다."""
    assert _judge(("공고문.hwp", WAGE_FORM), ("공고문.hwp", DECISION)) is None


def test_negative_wage_form_with_own_standard_only_gets_no_key() -> None:
    """조달청 기준을 '기초로' 삼아 자체 기준만 적용하는 공고는 병기 선언이 아니므로 키가 없습니다."""
    own_standard = (
        "1.이기준은「적격심사기준(기획재정부계약예규)」제6조에따른조달청일반용역적격심사세부기준"
        "(조달청)을기초로별도로우리청에서정한적격심사세부기준(이하“세부기준”이라한다)으로"
        "“사설항로표지위탁관리용역”입찰의낙찰자결정에적용합니다."
    )
    assert (
        _judge(
            ("적격심사 세부기준.hwpx", own_standard),
            ("적격심사 세부기준.hwpx", WAGE_FORM),
            ("공고문.hwp", DECISION),
        )
        is None
    )


def test_positive_wage_form_with_mixed_declaration_keeps_facility_key() -> None:
    """조달청 기준을 자체 기준과 병기해 적용한 공고는 서식 조항의 별표 2 지목을 유지합니다."""
    declaration = (
        "라.본용역은「조달청일반용역적격심사세부기준」및우리사무소에서자체마련한"
        "「2026년풀베기용역적격심사세부기준」이적용되는입찰입니다."
    )
    assert (
        _judge(
            ("공고문.hwp", declaration),
            ("적격심사 세부기준.hwpx", WAGE_FORM),
            ("공고문.hwp", DECISION),
        )
        == FACILITY
    )


def test_positive_wage_form_with_prefix_declaration_keeps_facility_key() -> None:
    """기준명 앞에서 적용을 선언한 문형이 있으면 서식 조항의 별표 2 지목을 유지합니다.

    R26BK01867783 근로조건 이행확약서 문단 45('적격심사 기준은 조달청 일반용역 적격심사
    세부기준이며')와 문단 4(인건비 서식 조항)의 형태입니다. 선언 문단에는 적용 어구가 없고
    '기준은' 접두만 있으므로, 접두 선언 인정 경로를 끄면 지원 판정이 False 가 되어 키가 사라집니다.
    """
    declaration = "가.적격심사기준은조달청일반용역적격심사세부기준이며,일반용역적격심사세부기준"
    assert (
        _judge(
            ("근로조건 이행확약서.hwpx", declaration),
            ("근로조건 이행확약서.hwpx", WAGE_FORM),
            ("입찰공고문.hwp", DECISION),
        )
        == FACILITY
    )


def test_guard_read_list_citation_rejects_wide_path() -> None:
    """숙지 목록의 한 항목으로 적힌 기준명은 인용 인식 확장(원인 A) 경로에서 지목으로 세지 않습니다.

    main 병합 뒤에는 행 선택 규칙 G5 가 숙지 목록의 (시설분야용역) 표기와 인쇄 하한율
    87.995% 로 시설분야 별표를 확정합니다. 인용 가드는 그대로 동작해 넓은 경로는 이
    문서에서 키를 내지 않습니다.
    """
    paragraph = (
        "다음의입찰설명서를구성하는공고서및각종규정등을반드시열람하고숙지하여야하며,"
        "8.용역적격심사및협상에의한낙찰자결정기준(국토교통부)"
        "9.조달청일반용역적격심사세부기준(시설분야용역)"
        "10.건설엔지니어링적격심사및협상에의한낙찰자결정기준"
    )
    assert _judge(("공고문.pdf", paragraph), ("공고문.pdf", DECISION)) == FACILITY_PRE
    from src.app.services.method_reclass_rules import _dedupe_segments, _wide_document_rule_key

    segments = [
        TextSegment(file_name="공고문.pdf", location="공고문.pdf#문단 0", text=paragraph),
        TextSegment(file_name="공고문.pdf", location="공고문.pdf#문단 1", text=DECISION),
    ]
    assert _wide_document_rule_key(_dedupe_segments(segments)) is None


def test_negative_item_method_reference_gets_no_key() -> None:
    """'경영상태: 신용평가등급에의함(…별표7)' 같은 평가 항목 참조는 세부유형 키로 잇지 않습니다."""
    paragraph = "-경영상태:신용평가등급에의함(조달청일반용역적격심사세부기준(별표7))"
    assert _judge(("공고문.hwp", paragraph), ("공고문.hwp", DECISION)) is None


def test_negative_item_method_reference_with_freight_declaration_gets_no_key() -> None:
    """문서가 다른 세부유형(육상운송)을 지목하면 항목 참조의 별표 7 지목을 기각합니다.

    R26BK01299017 공고문 문단 52('조달청 일반용역적격심사세부기준의 육상운송용역 적격심사를
    적용하여')와 문단 62(신용평가등급 별표7 참조)의 형태입니다. 선언 창의 세부유형이 별표 7
    (임대차)과 다르므로 지원 판정이 False 여야 하고, 기각 경로를 끄면 별표 7 키가 살아납니다.
    """
    declaration = (
        "지방자치단체를당사자로하는계약에관한법률시행령제42조및조달청일반용역적격심사세부기준의"
        "육상운송용역적격심사를적용하여,입찰금액이예정가격이하로서87.745%이상최저가격으로입찰한자"
        "순으로심사하여종합평점이90점이상인자를낙찰자로결정합니다."
    )
    item_method = "-경영상태:신용평가등급에의함(조달청일반용역적격심사세부기준(별표7))"
    assert (
        _judge(
            ("공고문.hwp", declaration),
            ("공고문.hwp", item_method),
            ("공고문.hwp", DECISION),
        )
        is None
    )
