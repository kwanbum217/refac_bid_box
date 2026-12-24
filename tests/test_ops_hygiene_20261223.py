"""운영 위생 회귀 시험: 화면 검증 건너뜀 집계와 단위 시험의 로컬 운영 DB 접속 차단."""

from __future__ import annotations

import importlib.util
import json
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load_frontend_verify():
    spec = importlib.util.spec_from_file_location(
        "frontend_verify_ops_hygiene", ROOT / "scripts" / "frontend_verify.py"
    )
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_parse_journey_outcomes_keeps_skip_reason() -> None:
    frontend_verify = _load_frontend_verify()
    output = (
        "tests/e2e/test_react_spa.py::test_ok PASSED [ 25%]\n"
        "tests/e2e/test_react_spa.py::test_slow SKIPPED (Playwright 브라우저 없음) [ 50%]\n"
        "tests/e2e/test_react_spa.py::test_bad FAILED [ 75%]\n"
    )
    journeys = frontend_verify.parse_journey_outcomes(output)
    assert [journey["outcome"] for journey in journeys] == ["passed", "skipped", "failed"]
    assert journeys[1]["reason"] == "Playwright 브라우저 없음"


def test_evidence_counts_split_skipped_from_failed() -> None:
    frontend_verify = _load_frontend_verify()
    journeys = [
        {"nodeid": "tests/e2e/test_react_spa.py::test_ok", "outcome": "passed"},
        {
            "nodeid": "tests/e2e/test_react_spa.py::test_slow",
            "outcome": "skipped",
            "reason": "Playwright 브라우저 없음",
        },
        {"nodeid": "tests/e2e/test_react_spa.py::test_bad", "outcome": "failed"},
        {"nodeid": "tests/e2e/test_react_spa.py::test_xfail", "outcome": "xfail"},
    ]
    evidence = frontend_verify.build_evidence(
        commit="abc",
        tree="tree",
        worktree_clean=True,
        journeys=journeys,
        exit_code=0,
    )
    assert evidence["counts"] == {"passed": 1, "failed": 1, "skipped": 1, "other": 1}


def test_main_reports_skipped_separately_with_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    frontend_verify = _load_frontend_verify()
    monkeypatch.chdir(tmp_path)
    pytest_output = (
        "tests/e2e/test_react_spa.py::test_ok PASSED [ 50%]\n"
        "tests/e2e/test_react_spa.py::test_slow SKIPPED (Playwright 브라우저 없음) [100%]\n"
    )

    def fake_runner(cmd):
        if cmd and cmd[0] == "git":
            if cmd[1:3] == ["rev-parse", "HEAD"]:
                return subprocess.CompletedProcess(list(cmd), 0, stdout="abc\n", stderr="")
            if cmd[1:3] == ["rev-parse", "HEAD^{tree}"]:
                return subprocess.CompletedProcess(list(cmd), 0, stdout="tree\n", stderr="")
            if cmd[1:2] == ["status"]:
                return subprocess.CompletedProcess(list(cmd), 0, stdout="", stderr="")
            return subprocess.CompletedProcess(list(cmd), 1, stdout="", stderr="")
        return subprocess.CompletedProcess(list(cmd), 0, stdout=pytest_output, stderr="")

    evidence_path = tmp_path / "frontend_verify.json"
    exit_code = frontend_verify.main(["--evidence-path", str(evidence_path)], runner=fake_runner)
    output = capsys.readouterr().out
    assert exit_code == 0
    assert "passed=1 failed=0 skipped=1 other=0" in output
    assert "Playwright 브라우저 없음" in output
    evidence = json.loads(evidence_path.read_text(encoding="utf-8"))
    assert evidence["counts"] == {"passed": 1, "failed": 0, "skipped": 1, "other": 0}


def _mysql_engine(url: str):
    from sqlalchemy import create_engine

    return create_engine(url, pool_pre_ping=False, connect_args={"connect_timeout": 1})


def _expect_dbapi_called(monkeypatch) -> None:
    import pymysql

    def fake_connect(*args, **kwargs):
        raise RuntimeError("dbapi called")

    monkeypatch.setattr(pymysql, "connect", fake_connect)


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "db"])
def test_local_production_db_connection_is_blocked(host: str) -> None:
    engine = _mysql_engine(f"mysql+pymysql://guard_test:wrong@{host}:3306/procurement")
    try:
        with pytest.raises(RuntimeError, match="로컬 운영 DB"), engine.connect():
            pass
    finally:
        engine.dispose()


@pytest.mark.allow_local_db
def test_explicit_allow_marker_passes_guard(monkeypatch) -> None:
    _expect_dbapi_called(monkeypatch)
    engine = _mysql_engine("mysql+pymysql://guard_test:wrong@127.0.0.1:3306/procurement")
    try:
        with pytest.raises(RuntimeError, match="dbapi called"), engine.connect():
            pass
    finally:
        engine.dispose()


def test_mysql_test_url_passes_guard(monkeypatch) -> None:
    _expect_dbapi_called(monkeypatch)
    url = "mysql+pymysql://guard_test:wrong@127.0.0.1:3306/procurement"
    monkeypatch.setenv("MYSQL_TEST_URL", url)
    engine = _mysql_engine(url)
    try:
        with pytest.raises(RuntimeError, match="dbapi called"), engine.connect():
            pass
    finally:
        engine.dispose()


@pytest.mark.parametrize("database", ["mysql", "test_mysql_real_0123456789ab"])
def test_isolated_mysql_real_schemas_pass_guard(monkeypatch, database: str) -> None:
    _expect_dbapi_called(monkeypatch)
    engine = _mysql_engine(f"mysql+pymysql://guard_test:wrong@127.0.0.1:3306/{database}")
    try:
        with pytest.raises(RuntimeError, match="dbapi called"), engine.connect():
            pass
    finally:
        engine.dispose()


@pytest.mark.allow_local_db
def test_guard_is_registered_once_when_conftest_is_imported_twice(monkeypatch) -> None:
    import importlib

    importlib.import_module("tests.conftest")
    _expect_dbapi_called(monkeypatch)
    engine = _mysql_engine("mysql+pymysql://guard_test:wrong@127.0.0.1:3306/procurement")
    try:
        with pytest.raises(RuntimeError, match="dbapi called"), engine.connect():
            pass
    finally:
        engine.dispose()
