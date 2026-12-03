"""목록 칩·카드의 UNION ALL 질의가 MySQL 콜레이션 충돌(1271)을 내지 않는지 확인합니다.

2026-12-03 운영에서 관심 조건의 JSON 을 CHAR 로 바꾼 열이 연결 기본 콜레이션을 받아
utf8mb4_unicode_ci 열과 UNION 하다 모든 코파일럿 API 가 500 을 냈습니다.
"""

from __future__ import annotations

from sqlalchemy.dialects import mysql, sqlite

from src.app.services.copilot.bulk_facts import _scope_statement

KEYS = [("R26BK00000001", "000")]


def test_mysql_union_casts_preference_codes_with_table_collation() -> None:
    sql = str(_scope_statement(KEYS, 1, dialect="mysql").compile(dialect=mysql.dialect()))
    assert "COLLATE utf8mb4_unicode_ci" in sql
    assert sql.count("COLLATE") == 1


def test_sqlite_union_has_no_mysql_collation() -> None:
    sql = str(_scope_statement(KEYS, 1, dialect="sqlite").compile(dialect=sqlite.dialect()))
    assert "COLLATE" not in sql
