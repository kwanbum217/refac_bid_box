"""
tests/test_search_index_warmup_20261129.py

기동 시 Meilisearch 검색 예열 검증.

2026-11-29 Docker Desktop 재시작 직후 무부하 실측에서 `bid_records` 의 맨 첫
검색 1건이 1,454ms, 이후 처음 보는 검색어도 최대 357ms, 따뜻한 상태 중앙값은
6.5ms 였습니다. 비용은 Meilisearch 가 인덱스·정렬 구조를 처음 메모리에 올리는
데에 있으므로, 기동할 때 목록 기본 경로를 한 번 불러 사용자의 첫 검색에서 그
비용을 떼어 냅니다.

고정하는 계약은 다섯 가지입니다.

1. 검색이 활성화된 환경에서는 목록 기본 경로(낙찰·공고)를 각각 한 번씩 부릅니다.
2. 검색이 실패해도 기동을 막지 않고 상태만 failed 로 남깁니다.
3. Meilisearch 가 꺼져 있거나 예열 설정이 꺼져 있으면 부르지 않고 skipped 입니다.
4. 예열 결과가 사용자 검색 캐시(`search_ids:v1:`)에 남지 않습니다.
5. 예열의 정렬은 낙찰·공고 목록의 실제 기본 정렬과 같습니다.

빈 검색어 예열은 효과가 없었으므로, 예열 질의는 모듈 상수
`SEARCH_WARMUP_QUERY` 의 키워드여야 합니다.
"""

from unittest.mock import Mock

import pytest

from src.app import main
from src.app.api.v1 import health
from src.app.core.config import settings


def _warmup_job():
    """기준 코드에서는 None 이라 단언 실패로 떨어집니다(수집 오류가 아님)."""
    return getattr(main, "_warm_search_index", None)


@pytest.fixture(autouse=True)
def _reset_warmup_state():
    health.warmup_state.reset()
    yield
    health.warmup_state.reset()


def _fake_client(calls: list[dict]):
    class _FakeMeiliSearchClient:
        def __init__(self, *args, **kwargs):
            pass

        def search(self, **kwargs):
            calls.append(kwargs)
            return Mock(ids=[], has_next=False)

    return _FakeMeiliSearchClient


@pytest.mark.asyncio
async def test_search_warmup_calls_index_search_per_dataset(monkeypatch):
    warm = _warmup_job()
    assert callable(warm), "기동 예열에 Meilisearch 검색 예열이 연결되어야 합니다."

    monkeypatch.setattr(settings, "MEILI_ENABLED", True, raising=False)
    monkeypatch.setattr(settings, "SEARCH_WARMUP_ON_STARTUP", True, raising=False)
    calls: list[dict] = []
    monkeypatch.setattr("src.app.services.search_index.MeiliSearchClient", _fake_client(calls))

    await warm()

    from src.app.services.bid_queries import (
        DEFAULT_BID_LIST_SORT,
        DEFAULT_RESULT_LIST_SORT,
        _announcement_search_sort,
        _result_search_sort,
    )

    assert [call["dataset"] for call in calls] == ["result", "announcement"], (
        "예열은 낙찰·공고 목록을 각각 한 번씩 불러야 합니다."
    )
    assert calls[0]["sort"] == _result_search_sort(DEFAULT_RESULT_LIST_SORT), (
        "예열 정렬은 낙찰 결과 목록의 실제 기본 정렬과 같아야 합니다."
    )
    assert calls[1]["sort"] == _announcement_search_sort(DEFAULT_BID_LIST_SORT), (
        "예열 정렬은 공고 목록의 실제 기본 정렬과 같아야 합니다."
    )
    for call in calls:
        assert call["limit"] <= 5, "예열은 결과를 버리므로 limit 을 작게 불러야 합니다."

    detail = health.warmup_state.get_summary()["details"].get("search")
    assert detail is not None, "health 의 예열 상세에 search 상태가 있어야 합니다."
    assert detail["ok"] is True
    assert detail["error"] is None


@pytest.mark.asyncio
async def test_search_warmup_uses_list_default_sort(monkeypatch):
    """예열 정렬은 목록의 실제 기본 정렬과 같아야 합니다.

    e707e1e5 는 공고 예열을 `bid_clse_dt:asc`(마감 임박) 로 손으로 적었지만,
    공고 목록 기본 정렬(`DEFAULT_BID_LIST_SORT`)은 `bid_ntce_dt:desc` 입니다.
    이 시험은 그 불일치를 잡으므로 기준 코드에서 announcement 단언이 실패합니다.
    """
    from src.app.services.bid_queries import (
        DEFAULT_BID_LIST_SORT,
        DEFAULT_RESULT_LIST_SORT,
        _announcement_search_sort,
        _result_search_sort,
    )

    warm = _warmup_job()
    assert callable(warm), "기동 예열에 Meilisearch 검색 예열이 연결되어야 합니다."

    monkeypatch.setattr(settings, "MEILI_ENABLED", True, raising=False)
    monkeypatch.setattr(settings, "SEARCH_WARMUP_ON_STARTUP", True, raising=False)
    calls: list[dict] = []
    monkeypatch.setattr("src.app.services.search_index.MeiliSearchClient", _fake_client(calls))

    await warm()

    sorts = {call["dataset"]: call["sort"] for call in calls}
    assert sorts["result"] == _result_search_sort(DEFAULT_RESULT_LIST_SORT), (
        "낙찰 예열 정렬은 낙찰 결과 목록의 기본 정렬과 같아야 합니다."
    )
    assert sorts["announcement"] == _announcement_search_sort(DEFAULT_BID_LIST_SORT), (
        "공고 예열 정렬은 공고 목록의 기본 정렬과 같아야 합니다."
    )


@pytest.mark.asyncio
async def test_search_warmup_uses_keyword_query(monkeypatch):
    """예열은 빈 검색어가 아니라 실제 키워드로 검색해야 첫 키워드 비용을 흡수합니다.

    2026-11-29 실측에서 빈 검색어 예열(234ms) 뒤에도 첫 키워드 검색이 1,368ms
    였습니다. 기준 코드는 query="" 라 이 시험이 단언 실패합니다.
    """
    from src.app import main as app_main

    warm = _warmup_job()
    assert callable(warm), "기동 예열에 Meilisearch 검색 예열이 연결되어야 합니다."

    warmup_query = getattr(app_main, "SEARCH_WARMUP_QUERY", None)
    assert isinstance(warmup_query, str), (
        "예열 키워드는 모듈 상수 SEARCH_WARMUP_QUERY 로 두어야 합니다."
    )
    assert warmup_query.strip(), "예열 키워드는 비어 있으면 안 됩니다."

    monkeypatch.setattr(settings, "MEILI_ENABLED", True, raising=False)
    monkeypatch.setattr(settings, "SEARCH_WARMUP_ON_STARTUP", True, raising=False)
    calls: list[dict] = []
    monkeypatch.setattr("src.app.services.search_index.MeiliSearchClient", _fake_client(calls))

    await warm()

    assert len(calls) == 2
    for call in calls:
        assert call["query"] != "", "예열은 빈 검색어가 아니라 키워드로 검색해야 합니다."
        assert call["query"] == warmup_query


@pytest.mark.asyncio
async def test_search_warmup_failure_does_not_raise(monkeypatch):
    warm = _warmup_job()
    assert callable(warm), "기동 예열에 Meilisearch 검색 예열이 연결되어야 합니다."

    monkeypatch.setattr(settings, "MEILI_ENABLED", True, raising=False)
    monkeypatch.setattr(settings, "SEARCH_WARMUP_ON_STARTUP", True, raising=False)

    class _BrokenClient:
        def __init__(self, *args, **kwargs):
            pass

        def search(self, **kwargs):
            raise RuntimeError("Meilisearch 연결 실패")

    monkeypatch.setattr("src.app.services.search_index.MeiliSearchClient", _BrokenClient)
    warned: list[tuple] = []
    monkeypatch.setattr(main.logger, "warning", lambda *a, **k: warned.append(a))

    await warm()

    assert warned, "예열 실패는 경고로 남겨야 합니다."
    assert "search_warmup" in str(warned[0][0])
    detail = health.warmup_state.get_summary()["details"].get("search")
    assert detail is not None
    assert detail["ok"] is False
    assert detail["error"]


@pytest.mark.asyncio
@pytest.mark.parametrize("meili_enabled, warmup_enabled", [(False, True), (True, False)])
async def test_search_warmup_skipped_when_disabled(monkeypatch, meili_enabled, warmup_enabled):
    warm = _warmup_job()
    assert callable(warm), "기동 예열에 Meilisearch 검색 예열이 연결되어야 합니다."

    monkeypatch.setattr(settings, "MEILI_ENABLED", meili_enabled, raising=False)
    monkeypatch.setattr(settings, "SEARCH_WARMUP_ON_STARTUP", warmup_enabled, raising=False)
    calls: list[dict] = []
    monkeypatch.setattr("src.app.services.search_index.MeiliSearchClient", _fake_client(calls))

    await warm()

    assert calls == [], "비활성 상태에서는 검색을 부르지 않아야 합니다."
    detail = health.warmup_state.get_summary()["details"].get("search")
    assert detail is not None
    assert detail["ok"] is True


@pytest.mark.asyncio
async def test_search_warmup_does_not_touch_search_cache(monkeypatch):
    """예열 결과가 사용자 질의의 `search_ids:v1:` 캐시 키를 오염시키면 안 됩니다."""
    warm = _warmup_job()
    assert callable(warm), "기동 예열에 Meilisearch 검색 예열이 연결되어야 합니다."

    monkeypatch.setattr(settings, "MEILI_ENABLED", True, raising=False)
    monkeypatch.setattr(settings, "SEARCH_WARMUP_ON_STARTUP", True, raising=False)
    calls: list[dict] = []
    monkeypatch.setattr("src.app.services.search_index.MeiliSearchClient", _fake_client(calls))

    from src.app.core.cache import cache
    from src.app.services.bid_queries import SEARCH_RESULT_CACHE_PREFIX

    touched: list[str] = []

    def _record(name):
        original = getattr(cache, name)

        def _wrapper(key, *args, **kwargs):
            if str(key).startswith(SEARCH_RESULT_CACHE_PREFIX):
                touched.append(str(key))
            return original(key, *args, **kwargs)

        return _wrapper

    monkeypatch.setattr(cache, "get", _record("get"))
    monkeypatch.setattr(cache, "set", _record("set"))

    await warm()

    assert len(calls) == 2
    assert touched == [], "예열 검색은 사용자 검색 캐시 키를 읽거나 쓰면 안 됩니다."
    assert all(call["limit"] != 20 for call in calls), (
        "예열 질의는 목록 기본 page 크기와 다른 키여야 합니다."
    )
