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
