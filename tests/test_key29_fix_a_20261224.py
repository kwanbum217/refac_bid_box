"""2026-12-24 key29 A수정: 13건 오분류·기준 첨부·시설분야 추정 회귀 시험."""

from __future__ import annotations

import inspect
from datetime import date

import pytest
from sqlalchemy import Column, Integer, MetaData, String, Table, create_engine, insert, select

from src.app.services.method_reclass_rules import TextSegment, judge_notice_texts

FACILITY_RULE_PRE = "SERVC_QUAL_PRE_20250901_ATTACH_01"
POST_ATTACH_19_RULE = "SERVC_QUAL_POST_20260526_ATTACH_19"


def _judge(segments, **kwargs):
    notice_date = kwargs.pop("notice_date", None)
    return judge_notice_texts(segments, notice_date=notice_date, **kwargs)


def _raw_with_attachments(with_criteria: bool):
    raw = {
        "stdNtceDocUrl": "https://www.g2b.go.kr/fileSeq=1",
        "ntceSpecFileNm1": "(2026-6 공고문) 크루즈선 안전 경호 지원 용역.hwp",
    }
    names = {
        2: "(2026-6 공고문) 크루즈선 안전 경호 지원 용역.pdf",
        3: "(2026-6 과업지시서) 크루즈선 안전 경호 지원 용역.hwp",
        4: "(2026-6 과업지시서) 크루즈선 안전 경호 지원 용역.pdf",
    }
    if with_criteria:
        names[5] = "(2026-6 기타) 적격심사 기준 및 자기평가서.hwp"
        names[6] = "(2026-6 기타) 적격심사 기준 및 자기평가서.pdf"
    for i, name in names.items():
        raw[f"ntceSpecDocUrl{i}"] = f"https://www.g2b.go.kr/fileSeq={i}"
        raw[f"ntceSpecFileNm{i}"] = name
    return raw


def _rewarded_criteria_segments():
    return [
        TextSegment(
            "적격심사 기준 및 자기평가서.pdf",
            "쪽 1",
            "[적격심사 기준 및 평가서] 적격심사 기준 및 자기평가서 "
            "기업 신용 평가 10 용역수행 능력 30점 인력 보유 현황 5 입찰가격 70 합계 100",
        ),
        TextSegment(
            "적격심사 기준 및 자기평가서.pdf",
            "쪽 2",
            "붙임) 적격 심사 평가 기준 - 「조달청 일반용역 적격심사 세부기준」 준용 "
            "수요기관 지정형 적격심사 1. 심사항목 및 배점한도 "
            "I. 항목 해당 용역수행능력 평가 30 II.입찰가격 70 합계 100 "
            "① 입찰가격 평점 계산식",
        ),
    ]


def _busan_notice_segments():
    return [
        TextSegment(
            "공고문.hwp",
            "문단 54",
            "예정가격 이하로서 최저가격(낙찰하한율: 82.495%)으로 입찰한 자 순으로 "
            "적격심사 기준에 따라 심사하여 종합평점이 100점 만점 기준으로 85점 이상인 "
            "자를 낙찰자로 결정",
        ),
        TextSegment("공고문.hwp", "문단 55", "※ 첨부파일 (적격심사 기준 자기평가서) 참조"),
        TextSegment(
            "공고문.hwp",
            "문단 57",
            "기업 신용 평가 10 용역수행 능력 30점 인력 보유 현황 5 입찰가격 70 합계 100",
        ),
    ]


def test_direct_negation_after_bidder_clause_is_not_qualification():
    segments = [
        TextSegment(
            "공고문.hwp",
            "문단 40",
            "입찰자 중 예정가격 이하로서 낙찰 하한율(88%) 이상으로 제출한 자 중, "
            "최저가 입찰자를 최종낙찰자로 결정하며, 적격심사는 하지 않습니다.",
        )
    ]

    verdict = _judge(
        segments,
        notice_date=date(2026, 2, 3),
        registration_method_name="제한적최저가(낙찰하한율)-제한적최저가(낙찰하한율)",
    )

    assert verdict.verdict == "not_qualification"


def test_bidder_limited_negations_still_suppressed():
    from src.app.services.judge.plugins.method_reclass import _bidder_scope_negation

    compact = "낙찰하한선미만으로투찰한업체에대해서는적격심사를실시하지않습니다"
    start = compact.index("적격심사")
    end = compact.index("않습니다") + len("않습니다")
    assert _bidder_scope_negation(compact, start, end) is True

    compact2 = "부도상태인경우해당업체를적격심사에서제외합니다"
    start2 = compact2.index("적격심사")
    end2 = start2 + len("적격심사")
    assert _bidder_scope_negation(compact2, start2, end2) is True

    direct = "최저가입찰자를최종낙찰자로결정하며,적격심사는하지않습니다"
    d_start = direct.index("적격심사")
    d_end = len(direct)
    assert _bidder_scope_negation(direct, d_start, d_end) is False


def test_restricted_lowest_price_method_is_not_qualification():
    segments = [
        TextSegment(
            "2027년 청소용역 공고문(은현농협).pdf",
            "쪽 1",
            "2027년 청소용역 공고문 2. 입찰 및 계약 방법: 전자입찰, 제한 경쟁 입찰, "
            "총액입찰, 제한최저가 낙찰제 청렴계약제 시행 대상, 공동도급계약 불인정",
        ),
        TextSegment(
            "2027년 청소용역 공고문(은현농협).pdf",
            "쪽 2",
            "7. 예정가격 및 낙찰자 결정 방법 가. 낙찰자는 예정가격의 90% 이상 입찰가 중 "
            "최저가인 자를 낙찰자로 선정함.",
        ),
        TextSegment(
            "용역입찰유의서(은현농협).pdf",
            "쪽 4",
            "제1호의 「적격심사기준」을 적용하여 낙찰자를 결정할 경우 예정가격 결정은 "
            "15개의 복수예비가격 중 4개를 추첨하여 평균한 가격으로 하되",
        ),
        TextSegment(
            "2026년 청소용역입찰설명서(대형,사동).hwp",
            "문단 59",
            "제1호의 「적격심사기준」을 적용하여 낙찰자를 결정할 경우 예정가격 결정은 "
            "15개의 복수예비가격 중 4개를 추첨하여 평균한 가격으로 하되",
        ),
    ]

    verdict = _judge(
        segments,
        notice_date=date(2026, 12, 10),
        registration_method_name="제한적최저가(낙찰하한율)-제한적최저가(낙찰하한율)",
    )

    assert verdict.verdict == "not_qualification"


def test_restricted_lowest_price_negation_guarded_by_qualification_terms():
    segments = [
        TextSegment(
            "공고문.pdf",
            "쪽 4",
            "제한최저가 낙찰제 공고에서 예정가격 이하로서 최저가격"
            "(낙찰하한율: 82.495%)으로 입찰한 자 순으로 적격심사 기준에 따라 심사하여 "
            "종합평점이 100점 만점 기준으로 85점 이상인 자를 낙찰자로 결정",
        )
    ]

    verdict = _judge(
        segments,
        notice_date=date(2026, 7, 6),
        registration_method_name="제한적최저가(낙찰하한율)",
    )

    assert verdict.verdict == "qualification"


@pytest.mark.parametrize(
    "title",
    [
        "2026년 파란사다리 파견학생 항공권 구매",
        "2026년 동계 JBNU파란사다리 해외 파견 프로그램 항공권 구매",
        "2026년 해외 파견 프로그램 항공권 구매",
    ],
)
def test_paid_airticket_titles_are_not_dispatch_industry(title):
    from src.rag.industry_terms import title_has_industry_work

    assert title_has_industry_work(title, "파견") is False


def test_airticket_sql_condition_excludes_title_with_both_words():
    from src.rag.industry_terms import INDUSTRY_TERM_KEYWORDS, title_keyword_condition

    engine = create_engine("sqlite://")
    metadata = MetaData()
    table = Table(
        "titles",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("bid_ntce_nm", String(200), nullable=False),
    )
    metadata.create_all(engine)
    names = [
        "2026년 동계 JBNU파란사다리 해외 파견 프로그램 항공권 구매",
        "2026년 파견근로자 채용 대행 용역",
        "2026년 파견 직원 안전교육 용역",
    ]
    with engine.begin() as connection:
        connection.execute(
            insert(table),
            [{"id": i, "bid_ntce_nm": name} for i, name in enumerate(names, 1)],
        )
    condition = title_keyword_condition(
        table.c.bid_ntce_nm,
        {"industry_label": "파견", "title_keywords": list(INDUSTRY_TERM_KEYWORDS["파견"])},
    )
    with engine.connect() as connection:
        kept = set(connection.execute(select(table.c.bid_ntce_nm).where(condition)).scalars())
    assert kept == {"2026년 파견근로자 채용 대행 용역", "2026년 파견 직원 안전교육 용역"}


def test_select_attachments_reserves_slot_for_criteria_attachment():
    from scripts.reclass_batch import select_attachments

    chosen = select_attachments(_raw_with_attachments(True), max_files=4)
    names = [item.name for item in chosen]

    assert len(chosen) == 4
    assert any("적격심사 기준" in name for name in names)

    without = select_attachments(_raw_with_attachments(False), max_files=4)
    assert len(without) == 4
    assert without[3].name.endswith("과업지시서) 크루즈선 안전 경호 지원 용역.pdf")


def test_select_notice_attachments_reserves_slot_for_criteria_attachment():
    from scripts.reclass_batch import select_notice_attachments

    chosen = select_notice_attachments(_raw_with_attachments(True), "000", max_files=4)

    assert len(chosen) == 4
    assert any("적격심사 기준" in item.name for item in chosen)


def test_criteria_attachment_recovers_pps_post_key():
    from scripts.reclass_batch import select_attachments

    chosen = select_attachments(_raw_with_attachments(True), max_files=4)
    segments = list(_busan_notice_segments())
    if any("적격심사 기준" in item.name for item in chosen):
        segments.extend(_rewarded_criteria_segments())
    verdict = _judge(
        segments,
        notice_date=date(2026, 7, 6),
        estimated_price=458172000,
        registration_method_name="제한적최저가(낙찰하한율)",
    )

    assert verdict.verdict == "qualification"
    assert verdict.rule_key == POST_ATTACH_19_RULE


def test_inferred_pps_facility_rule_key_uses_printed_rate():
    from src.app.services import method_reclass_rules as rules
    from src.app.services.method_reclass_rules import _dedupe_segments

    assert hasattr(rules, "_inferred_pps_facility_rule_key")
    segments = [
        TextSegment(
            "시방서.pdf",
            "쪽 2",
            "「조달청 일반용역 적격심사 세부기준(조달청공고 제2023-53호, 2023. 5. 1. 시행)」 "
            "제5조제1항제2호 “시설분야용역 평가기준”을 적용합니다. "
            "낙찰하한율은 87.995%입니다.",
        ),
        TextSegment(
            "공고문.hwp",
            "문단 10",
            "청소용역 입찰로서 적격심사 기준에 따라 종합평점 85점 이상인 자를 낙찰자로 결정합니다.",
        ),
    ]
    inferred = rules._inferred_pps_facility_rule_key(_dedupe_segments(segments), date(2026, 2, 18))

    assert inferred is not None
    assert inferred[0] == FACILITY_RULE_PRE
    assert "87.995" in inferred[1]
    assert "원문" in inferred[1]


@pytest.mark.parametrize(
    ("file_name", "notice_date", "notice_text"),
    [
        (
            "공고안 제2026-114호[무주출장소 터널 청소용역].hwpx",
            date(2026, 3, 16),
            "당해 용역은 적격심사 대상용역으로서 예정가격이하로서 최저가격으로 입찰한 "
            "자 순으로 “조달청 일반용역 적격심사 세부기준”에 의해 심사, 평가하여 "
            "종합평점이 85점 이상인 자를 낙찰자로 결정합니다.",
        ),
        (
            "공고안 제2026-57호[터널 청소용역].hwpx",
            date(2026, 3, 9),
            "당해 용역은 적격심사 대상용역으로서 예정가격이하로서 최저가격으로 입찰한 "
            "자 순으로 “조달청 일반용역 적격심사 세부기준”에 의해 심사, 평가하여 "
            "종합평점이 85점 이상인 자를 낙찰자로 결정합니다.",
        ),
        (
            "2026년 남원경찰서 지구대 파출소 청소용역 입찰공고.pdf",
            date(2026, 1, 29),
            "조달청 일반용역 적격심사 세부기준에 따라 계약이행능력 심사를 하고 "
            "적격심사 기준에 따라 낙찰자를 결정합니다.",
        ),
    ],
)
def test_inferred_pps_facility_rule_key_uses_registered_rate(file_name, notice_date, notice_text):
    assert "registration_lower_rate" in inspect.signature(judge_notice_texts).parameters
    segments = [TextSegment(file_name, "문단 1", notice_text)]
    verdict = _judge(
        segments,
        notice_date=notice_date,
        registration_method_name="제한적최저가(낙찰하한율)-제한적최저가(낙찰하한율)",
        registration_lower_rate="87.995",
    )

    assert verdict.verdict == "qualification"
    assert verdict.rule_key == FACILITY_RULE_PRE
    assert verdict.quote_basis is not None
    assert "등록 정보" in verdict.quote_basis


@pytest.mark.parametrize(
    ("notice_date", "extra_text", "lower_rate"),
    [
        (
            date(2026, 3, 18),
            "청소용역 「조달청 일반용역 적격심사 세부기준」 적용 종합평점 85점",
            "87.745",
        ),
        (
            date(2026, 3, 16),
            "청소용역 국토교통부 “용역적격심사세부기준” 및 우리 사무소 "
            "“시설물청소용역적격심사세부평가기준” 적용 종합평점 85점",
            "87.995",
        ),
        (
            date(2026, 3, 16),
            "청소용역 「조달청 일반용역 적격심사 세부기준」 참고 종합평점 85점",
            "87.995",
        ),
        (
            date(2026, 3, 16),
            "청소용역 「조달청 일반용역 적격심사 세부기준」 적용 종합평점 90점",
            "87.995",
        ),
        (
            date(2026, 3, 16),
            "청소용역 「조달청 일반용역 적격심사 세부기준」 별표 3 적용 종합평점 85점",
            "87.995",
        ),
    ],
)
def test_inferred_pps_facility_rule_key_rejects_widening(notice_date, extra_text, lower_rate):
    assert hasattr(method_reclass_rules_module(), "_inferred_pps_facility_rule_key")
    assert "registration_lower_rate" in inspect.signature(judge_notice_texts).parameters
    segments = [
        TextSegment(
            "공고안[터널 청소용역].hwpx",
            "문단 1",
            extra_text,
        )
    ]
    verdict = _judge(
        segments,
        notice_date=notice_date,
        registration_method_name="제한적최저가(낙찰하한율)",
        registration_lower_rate=lower_rate,
    )
    assert verdict.rule_key != FACILITY_RULE_PRE


def method_reclass_rules_module():
    from src.app.services import method_reclass_rules as rules

    return rules
