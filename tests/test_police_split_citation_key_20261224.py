from datetime import date
from decimal import Decimal

import pytest

from src.app.services.method_reclass_rules import TextSegment, judge_notice_texts

EXPECTED_RULE_ID = "SERVC_QUAL_PRE_20250901_ATTACH_01"
JEONJU_FILE = "1. 전주덕진경찰서 지구대(파출소)청소용역 입찰공고.hwp"
JINAN_FILE = "1. 진안경찰서 및 고속도로9지구대 파출소청소용역 입찰공고.hwp"


def _segments(
    file_name: str,
    *,
    region: str | None = None,
    gazette: bool = True,
    annex: str = "별표2 “추정가격 5억원 미만”",
    facility: bool = True,
    apply_phrase: str = "을 적용하여",
    clause_break: str | None = None,
    second_file: str | None = None,
) -> list[TextSegment]:
    segments: list[TextSegment] = []
    if region is not None:
        segments.append(TextSegment(file_name, "문단 15", region))
    segments.append(TextSegment(file_name, "문단 21", "5. 예정가격 및 낙찰자 결정방법"))
    segments.append(
        TextSegment(
            file_name,
            "문단 25",
            "나. 국가를당사자로하는계약에관한법률 제42조 및 조달청일반용역적격심사 세부기준",
        )
    )
    if clause_break is not None:
        segments.append(TextSegment(file_name, "문단 26a", clause_break))
    next_file = second_file or file_name
    gazette_part = "(조달청 공고 제2016-51호 2016.04.26.) " if gazette else ""
    facility_part = "시설분야용역평가기준" if facility else "용역평가기준"
    segments.append(
        TextSegment(
            next_file,
            "문단 26",
            f"{gazette_part}제5조 제1항 제2호({facility_part}",
        )
    )
    segments.append(
        TextSegment(
            next_file,
            "문단 27",
            f"{annex}){apply_phrase}, 예정가격이하로 최저가(예정가격 대비",
        )
    )
    segments.append(
        TextSegment(
            next_file,
            "문단 28",
            "87.995%)로 입찰한자 중 적격심사를 실시하고, 적격심사 대상자는 통보를 받은 날로부터",
        )
    )
    segments.append(
        TextSegment(
            next_file,
            "문단 30",
            "를 제출하여야 하며 종합평점이 85점 이상일 경우 낙찰자로 개별 통보합니다",
        )
    )
    return segments


@pytest.mark.parametrize(
    ("file_name", "notice_date", "region"),
    [
        (
            JEONJU_FILE,
            date(2026, 2, 3),
            "나. 본 용역은 지역제한(전라북도 전주시) 전자입찰이며, 적격심사를 실시합니다.",
        ),
        (
            JINAN_FILE,
            date(2026, 1, 20),
            "나. 본 용역은 지역제한(전라북도 소재지) 전자입찰이며, 적격심사를 실시합니다.",
        ),
    ],
)
def test_split_pps_citation_attaches_facility_key(
    file_name: str,
    notice_date: date,
    region: str,
) -> None:
    verdict = judge_notice_texts(_segments(file_name, region=region), notice_date=notice_date)

    assert verdict.verdict == "qualification"
    assert verdict.reason == "qualification_decision"
    assert verdict.rule_id == "R14-1_contract_article_decision"
    assert verdict.rule_key == EXPECTED_RULE_ID


@pytest.mark.parametrize(
    ("file_name", "notice_date"),
    [(JEONJU_FILE, date(2026, 2, 3)), (JINAN_FILE, date(2026, 1, 20))],
)
def test_target_key_resolves_to_facility_rule(file_name: str, notice_date: date) -> None:
    from src.app.services.evaluation_rules import _pps_rule_for_reclass_key

    rule = _pps_rule_for_reclass_key(EXPECTED_RULE_ID, notice_date, Decimal("300000000"))

    assert rule is not None
    assert rule.rule_id == EXPECTED_RULE_ID
    assert rule.service_type == "FACILITY"


@pytest.mark.parametrize(
    "segments",
    [
        _segments(JEONJU_FILE, gazette=False),
        _segments(JEONJU_FILE, annex="추정가격 5억원 미만"),
        _segments(JEONJU_FILE, facility=False),
        _segments(JEONJU_FILE, apply_phrase="을 검토하여"),
        _segments(JEONJU_FILE, second_file="2. 별도 안내문.hwp"),
        _segments(JEONJU_FILE, clause_break="1) 별도 안내"),
    ],
    ids=[
        "no_gazette",
        "no_annex",
        "no_facility",
        "no_apply_verb",
        "other_file",
        "other_clause",
    ],
)
def test_incomplete_or_separated_split_citation_keeps_key_empty(
    segments: list[TextSegment],
) -> None:
    verdict = judge_notice_texts(segments, notice_date=date(2026, 2, 3))

    assert verdict.verdict == "qualification"
    assert verdict.rule_key is None


def test_region_sentence_alone_does_not_attach_local_key() -> None:
    segments = [
        TextSegment(
            JINAN_FILE,
            "문단 15",
            "나. 본 용역은 지역제한(전라북도 소재지) 전자입찰이며, 적격심사를 실시합니다.",
        )
    ]

    verdict = judge_notice_texts(segments, notice_date=date(2026, 1, 20))

    assert verdict.rule_key is None


def test_same_paragraph_citation_keeps_existing_key() -> None:
    segments = [
        TextSegment(
            JEONJU_FILE,
            "문단 25",
            "나. 국가를당사자로하는계약에관한법률 제42조 및 조달청일반용역적격심사 "
            "세부기준(조달청 공고 제2016-51호 2016.04.26.) 제5조 제1항 제2호"
            "(시설분야용역평가기준 별표2 “추정가격 5억원 미만”)을 적용하여, "
            "예정가격이하로 최저가(예정가격 대비 87.995%)로 입찰한자 중 적격심사를 "
            "실시하고, 종합평점이 85점 이상일 경우 낙찰자로 개별 통보합니다",
        )
    ]

    verdict = judge_notice_texts(segments, notice_date=date(2026, 2, 3))

    assert verdict.rule_key == EXPECTED_RULE_ID
    assert verdict.rule_id == "P1_screening_composite_score"
