"""실제 MySQL 8 에서 업종 잡음 SQL 조건과 title_has_industry_work 판정을 대조합니다.

SQLite 와 mysql 방언 컴파일 문자열만 보던 시험과 달리, 재귀 CTE 로 재구현된
업종 잡음 SQL 조건(`src/rag/industry_terms.py`)을 MySQL 8 엔진에서 실행해 라벨별
판정 집합이 판정 함수와 완전히 같은지 확인합니다. 운영 스키마(`procurement`)는
건드리지 않고 전용 스키마 `industry_noise_equiv_test` 를 만들었다가 시험 종료 시
DROP 합니다. MySQL 이 없으면 명시적 사유와 함께 skip 합니다.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from sqlalchemy import (
    Column,
    Integer,
    MetaData,
    String,
    Table,
    create_engine,
    delete,
    insert,
    select,
    text,
)
from sqlalchemy.engine import Engine

pytestmark = pytest.mark.mysql_integration

FIXTURE_PATH = Path(__file__).parent / "fixtures" / "industry_noise_titles_20261221.txt"
SCHEMA_NAME = "industry_noise_equiv_test"
TABLE_NAME = "industry_noise_titles"
REQUIRED_LABELS = ("청소", "경비", "위생", "파견", "직업소개", "시설관리")
FORBIDDEN_SCHEMAS = frozenset(
    {"procurement", "mysql", "information_schema", "performance_schema", "sys"}
)
REVIEWER_COUNTEREXAMPLES: dict[str, tuple[str, ...]] = {
    "청소": (
        "청소선 서울916호  선체 및 기관 정비 용역",
        "청소선 서울916호 선체 및 기관 정비 용역",
        "청소선 서울916호 정기검사 대비 수리",
        "청소선 서울916호 정기검사 대비 수리 용역",
        "저수조청소하천 청소",
        "저수조 청소저수조 청소",
    ),
    "경비": ("CCTV경비정보보안",),
    "위생": ("2026년 학교 환경위생 관리 용역(2권역 교내 소독)",),
}
REVIEWER_COUNTEREXAMPLE_VERDICTS: dict[tuple[str, str], bool] = {
    ("청소", "청소선 서울916호  선체 및 기관 정비 용역"): False,
    ("청소", "청소선 서울916호 선체 및 기관 정비 용역"): False,
    ("청소", "청소선 서울916호 정기검사 대비 수리"): False,
    ("청소", "청소선 서울916호 정기검사 대비 수리 용역"): False,
    ("청소", "저수조청소하천 청소"): True,
    ("청소", "저수조 청소저수조 청소"): False,
    ("경비", "CCTV경비정보보안"): True,
    ("위생", "2026년 학교 환경위생 관리 용역(2권역 교내 소독)"): False,
}


def _assert_dedicated_schema(name: str) -> None:
    if name in FORBIDDEN_SCHEMAS or not name.startswith("industry_noise_equiv_"):
        raise RuntimeError(f"업종 잡음 시험 전용 스키마가 아닙니다: {name}")


def _load_fixture() -> dict[str, list[str]]:
    grouped: dict[str, list[str]] = {}
    seen: set[tuple[str, str]] = set()
    for number, raw_line in enumerate(
        FIXTURE_PATH.read_text(encoding="utf-8").splitlines(), start=1
    ):
        line = raw_line.rstrip("\r")
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) != 2:
            raise ValueError(f"{FIXTURE_PATH.name}:{number} 는 label<TAB>title 형식이어야 합니다.")
        label, title = parts[0].strip(), parts[1]
        if not label or not title:
            raise ValueError(f"{FIXTURE_PATH.name}:{number} 에 빈 label 또는 제목이 있습니다.")
        key = (label, title)
        if key in seen:
            raise ValueError(f"{FIXTURE_PATH.name}:{number} 중복 항목입니다: {label} {title}")
        seen.add(key)
        grouped.setdefault(label, []).append(title)
    return grouped


def _industry_noise_table(metadata: MetaData) -> Table:
    return Table(
        TABLE_NAME,
        metadata,
        Column("id", Integer, primary_key=True),
        Column("label", String(32), nullable=False),
        Column("bid_ntce_nm", String(500), nullable=False),
    )


@pytest.fixture(scope="module")
def mysql_engine() -> Engine:
    """CI 의 격리 MySQL 8 인스턴스에 연결하고, 없으면 명시적 사유와 함께 skip 합니다.

    tests/test_mysql_integration_queries.py 의 mysql_engine 방식과 같습니다.
    """
    url = os.getenv("MYSQL_TEST_URL")
    if not url:
        pytest.skip("MYSQL_TEST_URL이 설정되지 않아 MySQL 업종 잡음 동등성 테스트를 건너뜁니다.")
    try:
        engine = create_engine(url, pool_pre_ping=True)
        if engine.dialect.name != "mysql":
            pytest.skip("MYSQL_TEST_URL이 MySQL 방언이 아니어서 통합 테스트를 건너뜁니다.")
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
        return engine
    except Exception as exc:
        pytest.skip(
            f"MySQL 8 인스턴스에 접속할 수 없어 업종 잡음 동등성 테스트를 건너뜁니다: {exc}"
        )


@pytest.fixture(scope="module")
def industry_noise_schema_engine(mysql_engine: Engine) -> Engine:
    """`industry_noise_equiv_test` 전용 스키마와 utf8mb4 공고명 표를 만들고 끝나면 DROP 합니다."""
    _assert_dedicated_schema(SCHEMA_NAME)
    with mysql_engine.begin() as connection:
        connection.execute(text(f"DROP DATABASE IF EXISTS `{SCHEMA_NAME}`"))
        connection.execute(
            text(
                f"CREATE DATABASE `{SCHEMA_NAME}` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"
            )
        )
    schema_engine = create_engine(mysql_engine.url.set(database=SCHEMA_NAME), pool_pre_ping=True)
    try:
        with schema_engine.begin() as connection:
            connection.execute(
                text(
                    f"""
                    CREATE TABLE `{TABLE_NAME}` (
                        `id` INT AUTO_INCREMENT PRIMARY KEY,
                        `label` VARCHAR(32) NOT NULL,
                        `bid_ntce_nm` VARCHAR(500) NOT NULL
                    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
                    """
                )
            )
        yield schema_engine
    finally:
        schema_engine.dispose()
        with mysql_engine.begin() as connection:
            connection.execute(text(f"DROP DATABASE IF EXISTS `{SCHEMA_NAME}`"))


def test_fixture_covers_industry_terms_and_reviewer_counterexamples() -> None:
    """합성 목록이 요구 업종, 잡음·내장·문맥 면제 낱말, 리뷰 반례 8건을 모두 담습니다."""
    from src.rag.industry_terms import (
        INDUSTRY_TERM_KEYWORDS,
        INDUSTRY_TITLE_EMBEDDED_TERMS,
        INDUSTRY_TITLE_NOISE_CONTEXT_TERMS,
        INDUSTRY_TITLE_NOISE_EXEMPTIONS,
        INDUSTRY_TITLE_NOISE_TERMS,
        title_has_industry_work,
    )

    fixture = _load_fixture()
    assert set(REQUIRED_LABELS) <= set(fixture)
    assert set(fixture) <= set(INDUSTRY_TERM_KEYWORDS)

    for label in REQUIRED_LABELS:
        titles = fixture[label]
        assert any(title_has_industry_work(title, label) for title in titles), label
        assert any(not title_has_industry_work(title, label) for title in titles), label
        for keyword in INDUSTRY_TERM_KEYWORDS[label]:
            assert any(keyword in title for title in titles), (label, "keyword", keyword)
        for term in INDUSTRY_TITLE_NOISE_TERMS.get(label, ()):
            assert any(term in title for title in titles), (label, "noise", term)
        for term in INDUSTRY_TITLE_EMBEDDED_TERMS.get(label, ()):
            assert any(term in title for title in titles), (label, "embedded", term)

    for label, exemptions in INDUSTRY_TITLE_NOISE_EXEMPTIONS.items():
        for term, required in exemptions.items():
            assert any(
                term in title and all(token in title for token in required)
                for title in fixture[label]
            ), (label, "exemption", term, required)
    for label, contexts in INDUSTRY_TITLE_NOISE_CONTEXT_TERMS.items():
        for term, context_terms in contexts.items():
            for token in context_terms:
                assert any(term in title and token in title for title in fixture[label]), (
                    label,
                    "context",
                    term,
                    token,
                )

    for label, titles in REVIEWER_COUNTEREXAMPLES.items():
        for title in titles:
            assert title in fixture[label], (label, title)
    for (label, title), verdict in REVIEWER_COUNTEREXAMPLE_VERDICTS.items():
        assert title_has_industry_work(title, label) is verdict, (label, title)


def test_dedicated_schema_table_uses_utf8mb4_unicode_ci(
    industry_noise_schema_engine: Engine,
) -> None:
    """동등성 대조가 utf8mb4_unicode_ci 공고명 컬럼에서 수행되는지 고정합니다."""
    with industry_noise_schema_engine.connect() as connection:
        row = (
            connection.execute(
                text(
                    "SELECT COLUMN_NAME, CHARACTER_SET_NAME, COLLATION_NAME "
                    "FROM information_schema.COLUMNS "
                    "WHERE TABLE_SCHEMA = :schema AND TABLE_NAME = :table "
                    "AND COLUMN_NAME = 'bid_ntce_nm'"
                ),
                {"schema": SCHEMA_NAME, "table": TABLE_NAME},
            )
            .mappings()
            .one()
        )
    assert row["CHARACTER_SET_NAME"] == "utf8mb4"
    assert row["COLLATION_NAME"] == "utf8mb4_unicode_ci"


def test_mysql_industry_noise_predicate_matches_scalar_for_every_label(
    industry_noise_schema_engine: Engine,
) -> None:
    """실제 MySQL 8 에서 라벨별 SQL 판정 집합이 title_has_industry_work 와 완전히 같습니다."""
    from src.rag.industry_terms import (
        INDUSTRY_TERM_KEYWORDS,
        title_has_industry_work,
        title_keyword_condition,
    )

    fixture = _load_fixture()
    metadata = MetaData()
    table = _industry_noise_table(metadata)
    rows = [
        {"label": label, "bid_ntce_nm": title}
        for label, titles in fixture.items()
        for title in titles
    ]

    with industry_noise_schema_engine.begin() as connection:
        connection.execute(delete(table))
        connection.execute(insert(table), rows)
    with industry_noise_schema_engine.connect() as connection:
        stored = set(connection.execute(select(table.c.label, table.c.bid_ntce_nm)).all())
    assert stored == {(row["label"], row["bid_ntce_nm"]) for row in rows}

    mismatches: dict[str, list[dict[str, object]]] = {}
    for label, titles in fixture.items():
        condition = title_keyword_condition(
            table.c.bid_ntce_nm,
            {
                "industry_label": label,
                "title_keywords": list(INDUSTRY_TERM_KEYWORDS[label]),
            },
        )
        with industry_noise_schema_engine.connect() as connection:
            selected = set(
                connection.execute(
                    select(table.c.bid_ntce_nm).where(table.c.label == label, condition)
                ).scalars()
            )
        expected = {title for title in titles if title_has_industry_work(title, label)}
        if selected != expected:
            mismatches[label] = [
                {
                    "title": title,
                    "expected": title in expected,
                    "mysql": title in selected,
                }
                for title in sorted(selected ^ expected)
            ]
    assert not mismatches, mismatches
