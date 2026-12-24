"""느린 경로 3종(통계 질의·헬스체크·첫 화면 예열)의 회귀 시험.

기준 코드에서는 실패하고 수정 뒤에는 통과하도록 바뀐 동작만 단언합니다.
"""

from __future__ import annotations

import asyncio
import threading
import time
from datetime import datetime
from types import SimpleNamespace

import pytest
from fastapi import Response
from sqlalchemy.dialects import mysql
from sqlalchemy.exc import OperationalError

from src.app.api.v1 import health
from src.app.core import config
from src.app.core.cache import cache
from src.app.services import bid_preferences, home_summary
from src.rag import structured_data as sd
from src.rag.query_planning import build_retrieval_plan

MYSQL = mysql.dialect()


@pytest.fixture(autouse=True)
def isolated_cache(monkeypatch):
    monkeypatch.setattr(cache._conn, "_client", None)
    monkeypatch.setattr(cache._conn, "_next_attempt_at", float("inf"))
    monkeypatch.setattr(cache, "_local", {})
    return cache


def _mysql_sql(stmt) -> str:
    return str(stmt.compile(dialect=MYSQL, compile_kwargs={"literal_binds": True}))


def _timeout_error() -> OperationalError:
    return OperationalError(
        "SELECT 1",
        None,
        (3024, "Query execution was interrupted, maximum statement execution time exceeded"),
    )


class _MysqlProxySession:
    """SQLite 시험 세션을 MySQL 방언처럼 보이게 감싸 실행 SQL 을 기록합니다."""

    def __init__(self, real, *, fail_once: bool = False):
        self._real = real
        self._fail_once = fail_once
        self._failed = False
        self.statements = []

    def get_bind(self):
        return SimpleNamespace(dialect=SimpleNamespace(name="mysql"))

    def execute(self, stmt, *args, **kwargs):
        self.statements.append(stmt)
        if self._fail_once and not self._failed:
            sql = _mysql_sql(stmt)
            if "FROM bid_announcements" in sql or "FROM bid_results" in sql:
                self._failed = True
                raise _timeout_error()
        return self._real.execute(stmt, *args, **kwargs)

    def __getattr__(self, name):
        return getattr(self._real, name)


def test_close_window_industry_query_uses_existing_close_index(isolated_db, monkeypatch):
    """기간+업종 공고 집계는 기간 색인을 먼저 타도록 힌트와 분류 범위를 붙입니다."""
    monkeypatch.setattr(sd, "_parallel_aggregates_enabled", lambda db: False)
    plan = build_retrieval_plan("이번 주 마감되는 위생관리 공고 보여줘")
    proxy = _MysqlProxySession(isolated_db)

    sd.retrieve_structured_data(proxy, plan)

    sqls = [_mysql_sql(stmt) for stmt in proxy.statements]
    announcement_sqls = [sql for sql in sqls if "FROM bid_announcements" in sql]
    assert announcement_sqls, "공고 집계 질의가 실행되어야 합니다"
    assert any("ix_bid_ann_cat_clse" in sql for sql in announcement_sqls)
    assert any("category IN (" in sql for sql in announcement_sqls)


def test_title_industry_result_query_uses_repeat_history_index(isolated_db, monkeypatch):
    """날짜 없이 업종어만 있는 낙찰 집계는 공고명을 담은 기존 색인을 씁니다."""
    monkeypatch.setattr(sd, "_parallel_aggregates_enabled", lambda db: False)
    plan = build_retrieval_plan("위생 낙찰률 알려줘")
    proxy = _MysqlProxySession(isolated_db)

    sd.retrieve_structured_data(proxy, plan)

    sqls = [_mysql_sql(stmt) for stmt in proxy.statements]
    result_sqls = [sql for sql in sqls if "FROM bid_results" in sql]
    assert result_sqls, "낙찰 집계 질의가 실행되어야 합니다"
    assert any("ix_bid_results_repeat_hist" in sql for sql in result_sqls)


def test_stats_query_applies_mysql_execution_cap_and_warmup_uses_separate_cap(
    isolated_db, monkeypatch
):
    """일반 통계 질의와 야간 예열은 서로 다른 MAX_EXECUTION_TIME 상한을 씁니다."""
    monkeypatch.setattr(sd, "_parallel_aggregates_enabled", lambda db: False)
    assert hasattr(config, "RAG_STATS_QUERY_MAX_EXECUTION_TIME_MS")
    assert hasattr(config, "RAG_STATS_WARM_MAX_EXECUTION_TIME_MS")
    monkeypatch.setattr(config, "RAG_STATS_QUERY_MAX_EXECUTION_TIME_MS", 111)
    monkeypatch.setattr(config, "RAG_STATS_WARM_MAX_EXECUTION_TIME_MS", 222)
    plan = build_retrieval_plan("위생 낙찰률 알려줘")

    normal = _MysqlProxySession(isolated_db)
    sd.retrieve_structured_data(normal, plan)
    normal_sqls = [_mysql_sql(stmt) for stmt in normal.statements]
    assert normal_sqls
    assert all("MAX_EXECUTION_TIME(111)" in sql for sql in normal_sqls)

    cache._local.clear()
    warm = _MysqlProxySession(isolated_db)
    params = sd.retrieve_structured_data.__code__.co_varnames
    assert "warmup" in params, "예열 호출이 별도 상한을 고를 수 있어야 합니다"
    sd.retrieve_structured_data(warm, plan, warmup=True)
    warm_sqls = [_mysql_sql(stmt) for stmt in warm.statements]
    assert warm_sqls
    assert all("MAX_EXECUTION_TIME(222)" in sql for sql in warm_sqls)


def test_stats_query_timeout_returns_narrowing_guidance_and_does_not_poison_cache(
    isolated_db, monkeypatch
):
    """시간 초과는 안내로 끝나고, 캐시에 남지 않아 같은 질문 재실행은 DB 를 다시 칩니다."""
    monkeypatch.setattr(sd, "_parallel_aggregates_enabled", lambda db: False)
    monkeypatch.setattr(config, "RAG_STATS_QUERY_MAX_EXECUTION_TIME_MS", 1)
    plan = build_retrieval_plan("이번 주 마감되는 위생관리 공고 보여줘")

    failing = _MysqlProxySession(isolated_db, fail_once=True)
    error = None
    result = None
    try:
        result = sd.retrieve_structured_data(failing, plan)
    except Exception as exc:  # 기준 코드에서는 상한 초과 예외가 그대로 올라옵니다.
        error = exc
    assert error is None, f"상한 초과가 사용자 안내로 바뀌어야 합니다: {error!r}"
    assert result["query_skipped"] is True
    assert any("좁혀" in hint for hint in result["insufficiency_hints"])

    retry = _MysqlProxySession(isolated_db)
    second = sd.retrieve_structured_data(retry, plan)
    assert second.get("query_skipped") is not True
    assert second["summary"]["announcement_count"] is not None
    assert any("FROM bid_announcements" in _mysql_sql(stmt) for stmt in retry.statements)


def test_health_timed_out_check_is_not_restarted_in_new_thread(monkeypatch):
    """시간 초과로 남은 확인이 끝나기 전에는 같은 확인을 새 스레드로 다시 띄우지 않습니다."""
    monkeypatch.setattr(health, "CHECK_TIMEOUT_SECONDS", 0.05)

    def slow_check() -> None:
        time.sleep(0.5)

    before = threading.active_count()

    async def call_many():
        results = []
        peak = 0
        for _ in range(20):
            results.append(await health._run_check("slow_path_test", slow_check))
            peak = max(peak, threading.active_count() - before)
        return results, peak

    results, peak = asyncio.run(call_many())

    assert len(results) == 20
    assert peak <= 2, f"느린 확인이 스레드를 늘렸습니다: {peak}"
    time.sleep(0.6)


def test_health_llm_check_has_timeout(monkeypatch):
    """LLM 확인도 시간 제한 안에 끝나지 않으면 기다리지 않고 실패로 답합니다."""
    monkeypatch.setattr(health, "CHECK_TIMEOUT_SECONDS", 0.05)
    monkeypatch.setattr(health, "_check_mysql", lambda: None)
    monkeypatch.setattr(health, "_check_redis", lambda: None)
    monkeypatch.setattr(health, "_check_meilisearch", lambda: None)
    monkeypatch.setattr(health, "_check_model_registry", lambda: None)
    monkeypatch.setattr(health, "_check_chromadb", lambda: None)
    monkeypatch.setattr(health, "_check_llm", lambda: time.sleep(0.5))

    started = time.perf_counter()
    error = None
    payload = None
    try:
        payload = asyncio.run(health.readiness_check(Response()))
    except Exception as exc:
        error = exc
    elapsed = time.perf_counter() - started

    assert error is None, f"LLM 확인 지연이 응답을 막았습니다: {error!r}"
    assert elapsed < 0.4
    assert payload["llm"]["ok"] is False
    assert "Timeout" in payload["llm"]["detail"]
    time.sleep(0.6)


def test_home_warm_dedupes_identical_stored_preferences(monkeypatch):
    """저장된 관심 조건이 중복돼도 같은 조건은 한 번만 예열합니다."""
    prefs = bid_preferences.BidPreferenceView(["1172", "1164"], "11")
    calls = []

    monkeypatch.setattr(home_summary, "stored_bid_preference_views", lambda db: [prefs, prefs])
    monkeypatch.setattr(
        home_summary,
        "warm_open_servc_matching",
        lambda db, item, now_dt: calls.append((tuple(item.license_codes), item.region_code)),
    )

    warmed, failed = home_summary._warm_stored_matching_preferences(
        object(), datetime(2026, 12, 25)
    )

    assert (warmed, failed) == (1, 0)
    assert calls == [(("1172", "1164"), "11")]


def test_home_warm_status_reports_partial_failure(monkeypatch):
    """일부 조건 예열이 실패하면 성공 상태로 숨기지 않습니다."""
    good = bid_preferences.BidPreferenceView(["1164"], "11")
    bad = bid_preferences.BidPreferenceView(["1172"], "11")
    monkeypatch.setattr(home_summary, "stored_bid_preference_views", lambda db: [good, bad])
    monkeypatch.setattr(home_summary, "_count_open_servc", lambda db, now_dt: 1)
    monkeypatch.setattr(home_summary, "_open_deadline_buckets", lambda db, now_dt: {})
    monkeypatch.setattr(home_summary, "kst_now", lambda: datetime(2026, 12, 25, 9, 0))

    def flaky_warm(db, prefs, now_dt):
        if prefs.license_codes == ["1172"]:
            raise RuntimeError("예열 실패")

    monkeypatch.setattr(home_summary, "warm_open_servc_matching", flaky_warm)

    payload = home_summary.warm_home_summary_cache(object())

    assert payload["matching_warmed"] == 1
    assert payload["matching_failed"] == 1
    assert payload.get("status") == "partial_failure"
