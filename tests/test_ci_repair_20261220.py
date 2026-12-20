"""main CI 장기 실패 3건의 회귀 시험입니다.

(1) 업종 잡음 SQL 조건의 중첩 깊이를 재서 SQLite parser stack overflow 재발을 막습니다.
(2) RAG 회귀 dry-run 이 SECRET_KEY 없이 통과하는지 확인합니다.
(3) frontend verify 증거의 스크린숏 경로가 Windows 에서도 posix 로 기록되는지 확인합니다.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
from sqlalchemy import column
from sqlalchemy.dialects import mysql, sqlite


def _paren_depth(sql: str) -> int:
    depth = 0
    max_depth = 0
    in_string = False
    index = 0
    while index < len(sql):
        char = sql[index]
        if in_string:
            if char == "'":
                if index + 1 < len(sql) and sql[index + 1] == "'":
                    index += 2
                    continue
                in_string = False
            index += 1
            continue
        if char == "'":
            in_string = True
        elif char == "(":
            depth += 1
            max_depth = max(max_depth, depth)
        elif char == ")":
            depth -= 1
        index += 1
    return max_depth


def test_title_noise_sql_nesting_depth_is_bounded() -> None:
    """replace 체인이 깊게 쌓이지 않아 SQLite 파서 한도 안에 들어야 합니다."""
    from src.rag.industry_terms import INDUSTRY_TERM_KEYWORDS, title_keyword_condition

    limit = 20
    table_column = column("bid_ntce_nm")
    for label, keywords in INDUSTRY_TERM_KEYWORDS.items():
        condition = title_keyword_condition(
            table_column,
            {"industry_label": label, "title_keywords": list(keywords)},
        )
        if condition is None:
            continue
        for dialect in (sqlite.dialect(), mysql.dialect()):
            compiled = str(
                condition.compile(dialect=dialect, compile_kwargs={"literal_binds": True})
            )
            depth = _paren_depth(compiled)
            assert depth <= limit, f"{label} {dialect.name} depth={depth} > {limit}"


def test_rag_regression_dry_run_passes_without_secret_key(tmp_path: Path) -> None:
    """스키마·dry-run 단계는 SECRET_KEY 비밀값 없이도 끝나야 합니다."""
    project_root = Path(__file__).resolve().parent.parent
    env = os.environ.copy()
    env["SECRET_KEY"] = ""
    result = subprocess.run(  # noqa: S603
        [sys.executable, str(project_root / "scripts" / "rag_regression.py")],
        cwd=project_root,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    assert result.returncode == 0, result.stderr
    assert "placeholder" in result.stdout


def test_frontend_failure_screenshot_path_is_posix(monkeypatch: pytest.MonkeyPatch) -> None:
    """Windows 구분자 경로도 증거에는 posix 슬래시로 기록해야 합니다."""
    from pathlib import PureWindowsPath

    from scripts import frontend_verify

    monkeypatch.setattr(frontend_verify, "SCREENSHOT_DIR", PureWindowsPath("test-results"))
    nodeid = "tests/e2e/test_react_spa.py::test_react_spa_dashboard_renders"
    assert (
        frontend_verify.failure_screenshot_path(nodeid)
        == "test-results/test_react_spa_dashboard_renders.png"
    )


REVIEWER_COUNTEREXAMPLES: dict[str, tuple[str, ...]] = {
    "청소": (
        "저수조청소하천 청소",
        "저수조 청소저수조 청소",
    ),
    "경비": ("CCTV경비정보보안",),
    "위생": (
        "환경위생(환경위생(",
        "환경위생 점검환경위생 점검",
    ),
}

REVIEWER_PRODUCTION_TITLES: dict[str, tuple[str, ...]] = {
    "청소": (
        "청소선 서울916호  선체 및 기관 정비 용역",
        "청소선 서울916호 선체 및 기관 정비 용역",
        "청소선 서울916호 정기검사 대비 수리",
        "청소선 서울916호 정기검사 대비 수리 용역",
    ),
    "위생": ("2026년 학교 환경위생 관리 용역(2권역 교내 소독)",),
}


def _kept_titles_sqlite(names: list[str], label: str) -> set[str]:
    from sqlalchemy import Column, Integer, MetaData, String, Table, create_engine, insert, select

    from src.rag.industry_terms import INDUSTRY_TERM_KEYWORDS, title_keyword_condition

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
    condition = title_keyword_condition(
        table.c.bid_ntce_nm,
        {
            "industry_label": label,
            "title_keywords": list(INDUSTRY_TERM_KEYWORDS[label]),
        },
    )
    with engine.connect() as connection:
        return set(connection.execute(select(table.c.bid_ntce_nm).where(condition)).scalars())


def _mysql_scalar_verdicts(title: str, label: str) -> bool:
    from sqlalchemy import create_engine, event, literal

    from src.rag.industry_terms import INDUSTRY_TERM_KEYWORDS, title_keyword_condition

    condition = title_keyword_condition(
        literal(title),
        {
            "industry_label": label,
            "title_keywords": list(INDUSTRY_TERM_KEYWORDS[label]),
        },
    )
    assert (
        _paren_depth(
            str(condition.compile(dialect=mysql.dialect(), compile_kwargs={"literal_binds": True}))
        )
        <= 20
    )
    sql = str(condition.compile(dialect=mysql.dialect(), compile_kwargs={"literal_binds": True}))
    engine = create_engine("sqlite://")

    @event.listens_for(engine, "connect")
    def _register_concat(dbapi_connection, _connection_record) -> None:
        dbapi_connection.create_function("concat", -1, lambda *parts: "".join(parts))

    with engine.connect() as connection:
        return bool(connection.exec_driver_sql(f"SELECT {sql}").scalar())


def _assert_sql_matches_scalar(cases: dict[str, tuple[str, ...]]) -> None:
    from src.rag.industry_terms import title_has_industry_work

    for label, titles in cases.items():
        expected = {title for title in titles if title_has_industry_work(title, label)}
        assert _kept_titles_sqlite(list(titles), label) == expected, (label, titles)
        for title in titles:
            assert _mysql_scalar_verdicts(title, label) == (title in expected), (label, title)


def test_title_noise_sql_preserves_sequential_replace_counterexamples() -> None:
    """겹침·반복·교집합 반례에서 SQLite 와 MySQL 방언 SQL 이 판정 함수와 같아야 합니다."""
    from src.rag.industry_terms import title_has_industry_work

    expected_verdicts = {
        ("청소", "저수조청소하천 청소"): True,
        ("청소", "저수조 청소저수조 청소"): False,
        ("경비", "CCTV경비정보보안"): True,
        ("위생", "환경위생(환경위생("): False,
        ("위생", "환경위생 점검환경위생 점검"): False,
    }
    for (label, title), expected in expected_verdicts.items():
        assert title_has_industry_work(title, label) is expected, (label, title)
    _assert_sql_matches_scalar(REVIEWER_COUNTEREXAMPLES)


def test_title_noise_sql_matches_scalar_on_reviewer_production_titles() -> None:
    """운영 실데이터에서 반전됐던 청소·위생 제목이 판정 함수와 같은 결과를 내야 합니다."""
    from src.rag.industry_terms import title_has_industry_work

    for label, titles in REVIEWER_PRODUCTION_TITLES.items():
        for title in titles:
            assert title_has_industry_work(title, label) is False, (label, title)
    _assert_sql_matches_scalar(REVIEWER_PRODUCTION_TITLES)
