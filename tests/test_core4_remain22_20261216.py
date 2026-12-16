"""
tests/test_core4_remain22_20261216.py

12-15 키 없음 24건 분류에서 원문 근거가 확실한 업종 오분류(대한민국배구협회 파견
항공권 4건)를 잡음 규칙 R8 로 막습니다. 근거는
docs/analysis/core4_remain22_20261216.md 3절입니다.

- 4건의 공고명은 "파견 항공권 발권 및 부대업무 대행" 이고, 면허제한은 종합여행업
  (1261)·국내외여행업(1262)뿐이라 근로자파견사업(1172) 요건이 없습니다.
- 잡음 낱말은 "파견 항공권" 하나로 좁게 둡니다. 같은 제목에 실제 파견 업무가 남으면
  업종 용역으로 유지되어야 합니다.
"""

from __future__ import annotations

from sqlalchemy import Column, Integer, MetaData, String, Table, create_engine, insert, select

from src.rag.industry_terms import INDUSTRY_TERM_KEYWORDS, title_has_industry_work

DISPATCH_KEYWORDS = list(INDUSTRY_TERM_KEYWORDS["파견"])
TICKET_TITLES = [
    "2026년 한국 여자U17 배구 국가대표팀 국제대회 파견 항공권 발권 및 부대업무 대행 용역",
    "2026 동아시아남자배구선수권대회 파견 항공권 발권 및 부대업무 대행 용역",
    "2026년 한국 여자배구 국가대표팀 국제대회 파견 항공권 발권 및 부대업무 대행 용역",
    "2026 유소년글로벌 인재육성프로그램 파견 항공권 발권 및 숙박·현지교통(버스) 대행 용역",
]


def _kept_titles(names: list[str]) -> set[str]:
    engine = create_engine("sqlite://")
    metadata = MetaData()
    table = Table(
        "titles",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("bid_ntce_nm", String(300), nullable=False),
    )
    metadata.create_all(engine)
    with engine.begin() as connection:
        connection.execute(
            insert(table),
            [{"id": index, "bid_ntce_nm": name} for index, name in enumerate(names, 1)],
        )
    from src.rag.industry_terms import title_keyword_condition

    condition = title_keyword_condition(
        table.c.bid_ntce_nm, {"industry_label": "파견", "title_keywords": DISPATCH_KEYWORDS}
    )
    with engine.connect() as connection:
        return set(connection.execute(select(table.c.bid_ntce_nm).where(condition)).scalars())


def test_r8_flight_ticket_titles_are_not_dispatch_industry():
    """R8: 여행업 요건의 '파견 항공권 발권' 은 근로자파견 업종 용역이 아닙니다."""
    for title in TICKET_TITLES:
        assert title_has_industry_work(title, "파견") is False, title


def test_r8_travel_agency_titles_drop_from_keyword_condition():
    """R8: 공고명 SQL 조건에서도 같은 4건이 빠지고 실제 파견 용역만 남습니다."""
    names = [*TICKET_TITLES, "2026년 청사 청소 용역", "2027년 근로자파견 인력 용역"]
    kept = _kept_titles(names)
    assert kept == {"2027년 근로자파견 인력 용역"}


def test_r8_real_dispatch_titles_are_kept():
    """R8: 실제 근로자 파견 용역 제목은 잡음 규칙에 걸리지 않습니다."""
    titles = [
        "2027년 근로자파견 인력 용역",
        "2026년 국립진안고원산림치유원 구내식당 운영인력 도급(근로자파견사업)",
        "2027년 인천관광공사 근로자 파견 용역",
        "한양사이버대학교 입학상담 전문인력 파견용역(3+1명)",
    ]
    for title in titles:
        assert title_has_industry_work(title, "파견") is True, title


def test_r8_title_with_ticket_and_dispatch_work_stays_dispatch():
    """R8: 같은 제목에 실제 파견 업무가 남아 있으면 업종 용역으로 유지합니다."""
    title = "국제대회 파견 항공권 발권 및 선수단 파견 인력 관리 용역"
    assert title_has_industry_work(title, "파견") is True
