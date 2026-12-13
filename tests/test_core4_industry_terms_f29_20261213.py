"""
tests/test_core4_industry_terms_f29_20261213.py

4개 업종 키 없는 공고 236건 중 업종 외(F)로 분류된 29건 판정
(docs/analysis/core4_industry_f29_20261213.md)의 낱말 규칙 F29-1~F29-11이
공고명 SQL 조건과 파이썬 판정에서 동작하는지 검증합니다.

규칙은 src/rag/industry_terms.py 의 기존 진입점(title_has_industry_work,
title_keyword_condition)으로 시험하며, 새 심볼은 도입하지 않습니다.
"""

from __future__ import annotations

from sqlalchemy import Column, Integer, MetaData, String, Table, create_engine, insert, select

from src.rag.industry_terms import (
    INDUSTRY_TERM_KEYWORDS,
    title_has_industry_work,
    title_keyword_condition,
)

KEYS = {label: list(keywords) for label, keywords in INDUSTRY_TERM_KEYWORDS.items()}


def _kept_titles(names: list[str], label: str) -> set[str]:
    engine = create_engine("sqlite://")
    metadata = MetaData()
    table = Table(
        "titles",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("bid_ntce_nm", String(200), nullable=False),
    )
    metadata.create_all(engine)
    with engine.begin() as connection:
        connection.execute(
            insert(table),
            [{"id": index, "bid_ntce_nm": name} for index, name in enumerate(names, 1)],
        )
    condition = title_keyword_condition(
        table.c.bid_ntce_nm, {"industry_label": label, "title_keywords": KEYS[label]}
    )
    with engine.connect() as connection:
        return set(connection.execute(select(table.c.bid_ntce_nm).where(condition)).scalars())


# F29 판정에서 업종 밖으로 확정된 제목(공고명 원문 표본)입니다.
OUT_TITLES: dict[str, tuple[str, ...]] = {
    "청소": (
        "청소지구 배수개선사업 폐기물처리 용역",
        "환경미화타운 현대화사업 광학선별기 추가 도입 기본 및 실시설계 용역",
        "2026년 세종공동캠퍼스 저수조청소 및 수질검사 용역",
        "[긴급]2026년 지티엑스에이 저수조 청소 및 수질검사 용역",
        "제주공항 항공유 급유시설 저장탱크 내부청소용역",
        "양양공항 항공유 저장탱크 청소 및 구조안전점검 용역",
        "광명시 자원회수시설 폐열보일러 세정 및 연소가스 처리설비 청소용역",
        "2026년 기계설비 동력제어반 정비 및 청소용역(단가계약)",
        "2026년 연수구시설안전관리공단 공원녹지팀 수경시설 청소용역",
        "2027년~2028년 생활폐기물 수집 운반 청소대행사업(수송)",
        "계룡시 가로청소 민간대행 용역(2027년~2029년)(긴급)",
    ),
    "경비": (
        "경비함정 자이로컴파스 교체(IRU) 수리",
        "2027년 경비함정 레이더 유지보수 용역",
        "제주공항 외곽울타리 경비과학화시스템 인프라 공사 감리용역",
    ),
    "위생": (
        "동구 위생매립장 최종복토공사 건설사업관리(감독권한대행) 용역",
        "2026년 인제군 사용종료 비위생매립지 사후관리 조사 용역",
        "2026년 인천공항 영유아 편의시설 위생검사용역",
    ),
}

# 규칙이 좁아 유지되는 양성 제목입니다. 정수시설물 청소는 사용자 승인 동치 건이라
# 업종 밖으로 빼지 않고, 건물 청소대행·단독 가로청소는 업무로 남깁니다.
KEPT_TITLES: dict[str, tuple[str, ...]] = {
    "청소": (
        "2026년 정수시설물 청소용역(부평)",
        "2027년 군산시청사 청소대행 용역",
        "덕양구 가로청소 용역",
        "청사 청소 용역",
        "저수조 청소 및 건물 청소 용역",
    ),
    "경비": (
        "경비 용역",
        "시설 경비 용역",
    ),
    "위생": (
        "건물위생관리 용역",
        "위생관리 용역",
    ),
}


def test_f29_out_titles_are_not_industry_work():
    """F29: 업종 밖으로 확정한 제목은 파이썬 판정과 SQL 조건 모두에서 빠집니다."""
    for label, titles in OUT_TITLES.items():
        for title in titles:
            assert not title_has_industry_work(title, label), (label, title)
        kept = _kept_titles(list(titles), label)
        assert kept == set(), (label, kept)


def test_f29_genuine_work_titles_remain():
    """F29: 정수시설물 청소와 건물 청소대행 등 양성 제목은 규칙 뒤에도 남습니다."""
    for label, titles in KEPT_TITLES.items():
        for title in titles:
            assert title_has_industry_work(title, label), (label, title)
        kept = _kept_titles(list(titles), label)
        assert kept == set(titles), (label, kept)


def test_f29_hacheon_enviro_title_is_not_guard_work():
    """하천환경비사업의 환경비는 경비 키워드가 아닙니다."""
    title = "남강 정암지구 하천환경비사업 건설폐기물 처리용역"
    for label in ("청소", "경비", "위생"):
        assert not title_has_industry_work(title, label)
    assert _kept_titles([title], "경비") == set()
