"""경상북도 기준 이름과 별표 번호만 적은 공고문에 판본별 기준표를 붙이는지 확인합니다."""

from __future__ import annotations

from datetime import date

import pytest

from src.app.services.method_reclass_rules import TextSegment, judge_notice_texts

OLD = date(2025, 1, 14)
NEW = date(2026, 3, 2)

DECISION = (
    "낙찰하한율(87.745%) 이상 최저가격으로 입찰한 자 순으로 적격심사하여 "
    "종합평점이 95점 이상인 자를 낙찰자로 결정합니다."
)
WASTE_TITLE = "2025년 호동매립장 폐목재류 수집운반 및 처리 용역"
GENERAL_TITLE = "2025년 대기환경측정소 유지보수 관리위탁 용역"


def _citation(annex: str, name: str = "경상북도 일반용역 등 적격심사 세부기준") -> str:
    return f"다. 적격심사기준 : {name} [별표{annex}]"


def _judge(title: str, citation: str, day: date | None = OLD, extra: str = ""):
    notice = f"[공고문]{title}.hwp"
    segments = [
        TextSegment(notice, "문단 1", DECISION),
        TextSegment(notice, "문단 2", citation),
    ]
    if extra:
        segments.append(TextSegment(f"[과업지시서]{title}.hwp", "문단 1", extra))
    return judge_notice_texts(segments, notice_date=day)


@pytest.mark.parametrize(
    ("title", "annex", "day", "expected"),
    [
        (WASTE_TITLE, "4", OLD, "SERVC_LOCAL_GB_20241212_ATTACH_05"),
        (GENERAL_TITLE, "1", OLD, "SERVC_LOCAL_GB_20241212_ATTACH_01"),
        (WASTE_TITLE, "3", NEW, "SERVC_LOCAL_GB_20260108_ATTACH_03"),
        (GENERAL_TITLE, "4", NEW, "SERVC_LOCAL_GB_20260108_ATTACH_04"),
    ],
)
def test_annex_number_follows_edition(title, annex, day, expected):
    verdict = _judge(title, _citation(annex), day)

    assert verdict.verdict == "qualification"
    assert verdict.rule_key == expected


def test_cited_edition_number_wins_over_notice_date():
    citation = _citation("4", "경상북도 일반용역 등 적격심사 세부기준(경상북도 예규 제1568호)")

    assert _judge(WASTE_TITLE, citation, NEW).rule_key == "SERVC_LOCAL_GB_20241212_ATTACH_05"


@pytest.mark.parametrize(
    ("title", "annex", "day"),
    [
        # 구판 별표 4(폐기물)를 폐기물이 아닌 공고가, 신판 별표 3(폐기물)을 폐기물이 아닌 공고가 적은 경우
        (GENERAL_TITLE, "4", OLD),
        (GENERAL_TITLE, "3", NEW),
        (WASTE_TITLE, "1", OLD),
        (WASTE_TITLE, "4", None),
    ],
)
def test_mismatched_or_unknown_edition_stays_empty(title, annex, day):
    assert _judge(title, _citation(annex), day).rule_key is None


@pytest.mark.parametrize(
    "other_law",
    [
        "폐기물관리법 시행규칙 [별표 4의3] 폐기물의 종류별 재활용 가능 유형에 따라 처리한다.",
        "대기환경측정망 설치 운영지침 [별표5]의 기술인력 및 장비보유기준을 충족한 업체",
        "엔지니어링산업 진흥법 시행령 [별표2] 기술자의 등급 및 자격기준 적용",
    ],
)
def test_other_law_annex_is_not_a_standard_number(other_law):
    citation = "다. 적격심사기준 : 경상북도 일반용역 등 적격심사 세부기준"

    assert _judge(WASTE_TITLE, citation, extra=other_law).rule_key is None


def test_other_law_annex_does_not_disturb_the_cited_annex():
    extra = "폐기물관리법 시행규칙 [별표 4의3] 폐기물의 종류별 재활용 가능 유형에 따른다."

    verdict = _judge(WASTE_TITLE, _citation("4"), extra=extra)

    assert verdict.rule_key == "SERVC_LOCAL_GB_20241212_ATTACH_05"
