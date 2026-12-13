"""
tests/test_core4_industry_terms_20261213.py

4개 업종 낱말 규칙 R1~R7(docs/analysis/core4_industry_misclass_20261213.md 6절)이
공고명 SQL 조건과 질의 업종어 인식에서 동작하는지 검증합니다.

표본 제목은 문서 5절 원문 확인 표와 같은 사례를 씁니다. SQL 조건은 SQLite 고정물에
제목 행을 넣고 조건 적용 결과로 확인하고, 업종 코드 보호는 공고·면허제한 표를 가진
isolated_db 에서 확인합니다.
"""

from __future__ import annotations

from datetime import datetime

import pytest
from sqlalchemy import Column, Integer, MetaData, String, Table, create_engine, insert, select

from src.app.models.bid_restrictions import BidAnnouncementLicenseLimit
from src.app.models.bids import BidAnnouncement
from src.rag.industry_terms import INDUSTRY_TERM_KEYWORDS, title_keyword_condition
from src.rag.query_planning import extract_industry_term

KEYS = {label: list(keywords) for label, keywords in INDUSTRY_TERM_KEYWORDS.items()}


def _title_table(names: list[str]):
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
    return engine, table


def _kept_titles(names: list[str], label: str) -> set[str]:
    engine, table = _title_table(names)
    condition = title_keyword_condition(
        table.c.bid_ntce_nm, {"industry_label": label, "title_keywords": KEYS[label]}
    )
    with engine.connect() as connection:
        return set(connection.execute(select(table.c.bid_ntce_nm).where(condition)).scalars())


def test_r1_cheongsonyeon_is_not_cleaning():
    """R1: 청소년 안의 청소는 무시하고, 별도 청소·미화가 있는 제목은 유지합니다."""
    names = [
        "2027년 시립구로청소년센터 청소용역",
        "국립청소년생태센터 미화 용역",
        "청소년 해양안전교육 운영 용역",
        "청사 청소 용역",
    ]

    kept = _kept_titles(names, "청소")

    assert kept == {
        "2027년 시립구로청소년센터 청소용역",
        "국립청소년생태센터 미화 용역",
        "청사 청소 용역",
    }


def test_r2_cleaning_vehicle_noise_keeps_road_sweeper():
    """R2: 청소차 부속(보험·내압용기)은 제외하되 노면청소차량 운행은 유지합니다."""
    names = [
        "청소차량 자동차보험 가입",
        "청소차량 9대의 CNG 내압용기 교체",
        "노면청소차량 운행 용역",
        "청사 청소 용역",
    ]

    kept = _kept_titles(names, "청소")

    assert kept == {"노면청소차량 운행 용역", "청사 청소 용역"}


@pytest.mark.parametrize(
    "title",
    ["남구시설관리공단 셔틀버스 운행", "하천시설관리대장 작성 용역"],
)
def test_r3_r4_institution_names_are_not_facility_management(title):
    """R3·R4: 시설관리공단 기관명과 시설관리대장은 시설관리 업종이 아닙니다."""
    kept = _kept_titles([title, "시설관리 용역"], "시설관리")

    assert kept == {"시설관리 용역"}


def test_r3_keeps_separate_cleaning_work():
    """R3: 기관명 뒤에 별도 청소 업무가 있으면 청소 업종으로 유지합니다."""
    kept = _kept_titles(["시설관리공단 청사 청소용역"], "청소")

    assert kept == {"시설관리공단 청사 청소용역"}


@pytest.mark.parametrize(
    "title",
    [
        "정보보안 시스템 통합 유지관리 용역",
        "사이버침해대응센터 보안관제 용역",
        "경비보안시스템 구축 용역",
        "보안등 설치 공사",
    ],
)
def test_r5_r5b_r6_it_security_and_streetlight_are_not_guard_work(title):
    """R5·R5b·R6: 정보보안·보안관제·경비보안시스템·보안등은 경비가 아닙니다."""
    engine, table = _title_table([title, "경비 용역", "보안 용역"])
    condition = title_keyword_condition(
        table.c.bid_ntce_nm,
        {"industry_label": "경비", "title_keywords": ["경비", "보안경비", "보안"]},
    )
    with engine.connect() as connection:
        kept = set(connection.execute(select(table.c.bid_ntce_nm).where(condition)).scalars())

    assert kept == {"경비 용역", "보안 용역"}


@pytest.mark.parametrize("title", ["위생점검 용역", "급식 소모품 및 위생용품 공급"])
def test_r7_hygiene_inspection_and_supplies_are_not_hygiene_management(title):
    """R7: 위생점검·위생용품은 건물위생관리 용역이 아닙니다."""
    kept = _kept_titles([title, "위생관리 용역"], "위생")

    assert kept == {"위생관리 용역"}


def test_r8_not_applied_facility_management_remains():
    """R8(기각): 시설관리 낱말 자체는 위생관리 업종 낱말로 남습니다."""
    kept = _kept_titles(["청사 시설관리 용역"], "시설관리")

    assert kept == {"청사 시설관리 용역"}


R1_R7_NOISE_QUESTIONS = (
    "청소년 해양안전교육 운영 용역",
    "시설관리대장 작성 용역",
    "정보보안 시스템 유지관리 용역",
    "보안등 설치 공사",
    "위생점검 용역",
    "경비보안시스템 구축 용역",
)


@pytest.mark.parametrize("question", R1_R7_NOISE_QUESTIONS)
def test_question_noise_terms_are_not_recognized(question):
    """질의 인식도 같은 잡음 목록을 읽어 업종어로 읽지 않습니다."""
    assert extract_industry_term(question) == {}


def test_question_keeps_separate_cleaning_and_work_terms():
    """별도 청소·시설관리·경비 지목은 잡음 규칙 뒤에도 인식됩니다."""
    assert extract_industry_term("청소년센터 청소용역")["label"] == "청소"
    assert extract_industry_term("시설관리 용역")["label"] == "시설관리"
    assert extract_industry_term("경비 용역")["label"] == "경비"


def test_industry_code_announcement_is_protected_from_word_rules(isolated_db):
    """업종 코드가 붙은 공고는 낱말 규칙으로 제외하지 않습니다(예: R26BK01863782)."""
    isolated_db.add(
        BidAnnouncement(
            id=1,
            bid_ntce_no="R26BK01863782",
            bid_ntce_ord="000",
            bid_ntce_nm="국립대구청소년디딤센터 위탁용역",
            dminstt_nm="대구광역시",
            bid_ntce_dt=datetime(2026, 6, 1, 9, 0, 0),
            category="Servc",
            raw_data=None,
        )
    )
    isolated_db.add(
        BidAnnouncement(
            id=2,
            bid_ntce_no="R26BK01439985",
            bid_ntce_ord="000",
            bid_ntce_nm="청소년 해양안전교육 운영 용역",
            dminstt_nm="인천광역시",
            bid_ntce_dt=datetime(2026, 6, 2, 9, 0, 0),
            category="Servc",
            raw_data=None,
        )
    )
    isolated_db.add(
        BidAnnouncementLicenseLimit(
            bid_ntce_no="R26BK01863782",
            bid_ntce_ord="000",
            lmt_grp_no="1",
            lmt_sno="1",
            lcns_lmt_nm="/1162/건물위생관리업",
        )
    )
    isolated_db.commit()
    condition = title_keyword_condition(
        BidAnnouncement.bid_ntce_nm,
        {"industry_label": "청소", "title_keywords": KEYS["청소"]},
    )

    names = set(isolated_db.execute(select(BidAnnouncement.bid_ntce_nm).where(condition)).scalars())

    assert names == {"국립대구청소년디딤센터 위탁용역"}
