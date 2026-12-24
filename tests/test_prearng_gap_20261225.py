"""
tests/test_prearng_gap_20261225.py

용역 예비가격 일일 증분 선별·실패 원인 기록·적재 비율 경보·기초금액 중복 보정 검증.
외부 API 와 운영 DB 는 호출하지 않습니다.
"""

from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import create_engine, insert
from sqlalchemy.orm import sessionmaker

from src.app.core.db import Base
from src.app.core.timeutil import kst_now, utcnow
from src.app.models.bid_restrictions import BidAnnouncementLicenseLimit
from src.app.models.bids import BidAnnouncement
from src.app.models.prearng_prices import BidPrearngPrice
from src.app.services.api_collector import RangeCollectionError


@pytest.fixture
def session():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(
        engine,
        tables=[
            BidAnnouncement.__table__,
            BidPrearngPrice.__table__,
            BidAnnouncementLicenseLimit.__table__,
        ],
    )
    factory = sessionmaker(bind=engine)
    db = factory()
    try:
        yield db
    finally:
        db.close()
        engine.dispose()


def _add_announcement(
    session: Any,
    notice: str,
    opened_at: datetime | None,
    *,
    category: str = "Servc",
    ord_value: str = "000",
) -> None:
    session.add(
        BidAnnouncement(
            bid_ntce_no=notice,
            bid_ntce_ord=ord_value,
            category=category,
            openg_dt=opened_at,
        )
    )


def _add_industry(session: Any, notice: str) -> None:
    from src.app.services.bid_queries import BID_INDUSTRY_CODES

    session.add(
        BidAnnouncementLicenseLimit(
            bid_ntce_no=notice,
            bid_ntce_ord="000",
            lcns_lmt_nm=f"파견/{BID_INDUSTRY_CODES[0]}",
        )
    )


def _patch_schedule_recording(monkeypatch: pytest.MonkeyPatch) -> list[tuple[Any, ...]]:
    from src.tasks import worker

    recorded: list[tuple[Any, ...]] = []
    monkeypatch.setattr(worker, "start_schedule_run_marker", lambda *a, **k: None)
    monkeypatch.setattr(worker, "clear_schedule_run_marker", lambda *a, **k: None)

    def fake_record(name: str, outcome: Any, success: bool) -> None:
        recorded.append((name, outcome, success))

    monkeypatch.setattr(worker, "record_schedule_result", fake_record)
    return recorded


def test_selection_drops_future_broken_dates_and_puts_core4_first(session) -> None:
    from src.tasks.scheduled_tasks import select_new_servc_notices

    now = kst_now(utcnow())
    _add_announcement(session, "R26BK900001", now + timedelta(hours=2))
    _add_announcement(session, "R24BK900002", now - timedelta(days=1))
    _add_announcement(session, "R26BK900003", now - timedelta(days=5))
    _add_announcement(session, "R26BK900004", now - timedelta(days=1))
    _add_announcement(session, "R26BK900005", now - timedelta(days=2))
    _add_industry(session, "R26BK900003")
    _add_industry(session, "R26BK900005")
    session.commit()

    selected = select_new_servc_notices(session, now=now, limit=3)

    assert "R26BK900001" not in selected
    assert "R24BK900002" not in selected
    assert selected == ["R26BK900005", "R26BK900003", "R26BK900004"]


def test_daily_selection_keeps_trying_1850_new_notices_for_14_days(session) -> None:
    from src.app.core import config as app_config
    from src.tasks.scheduled_tasks import select_new_servc_notices

    assert app_config.PREARNG_DAILY_MAX_NOTICES >= 2350
    max_notices = app_config.PREARNG_DAILY_MAX_NOTICES
    base = datetime(2026, 11, 1, 0, 30)
    announcements: list[dict[str, Any]] = []
    by_day: list[list[str]] = []
    for day in range(14):
        opened = base + timedelta(days=day)
        notices: list[str] = []
        for index in range(1850):
            notice = f"R26BK{day:02d}{index:05d}"
            notices.append(notice)
            announcements.append(
                {
                    "bid_ntce_no": notice,
                    "bid_ntce_ord": "000",
                    "category": "Servc",
                    "openg_dt": opened,
                }
            )
        by_day.append(notices)
    session.execute(insert(BidAnnouncement.__table__), announcements)
    session.commit()

    previous_failed: list[str] = []
    for day in range(14):
        now = base + timedelta(days=day, hours=6)
        selected = select_new_servc_notices(session, now=now)
        assert len(selected) <= max_notices
        assert set(by_day[day]) <= set(selected)
        if previous_failed:
            assert len(set(previous_failed) & set(selected)) >= 1
        # 일부는 실패로 남기고 나머지는 적재된 것으로 표시합니다.
        failed_today = selected[-500:] if len(selected) >= 500 else []
        saved = [notice for notice in selected if notice not in set(failed_today)]
        if saved:
            session.execute(
                insert(BidPrearngPrice.__table__),
                [
                    {
                        "bid_ntce_no": notice,
                        "bid_ntce_ord": "000",
                        "bid_clsfc_no": "0",
                        "rbid_no": "000",
                        "category": "Servc",
                        "collected_at": now,
                    }
                    for notice in saved
                ],
            )
            session.commit()
        previous_failed = failed_today


def test_repeated_empty_notice_extends_skip_beyond_three_days(monkeypatch) -> None:
    import src.app.services.api_collector as collector

    class _FakeCache:
        def __init__(self) -> None:
            self.values: dict[str, Any] = {}
            self.ttls: dict[str, int] = {}

        def get(self, key: str) -> Any:
            return self.values.get(key)

        def set(self, key: str, value: Any, ttl: int) -> None:
            self.values[key] = value
            self.ttls[key] = ttl

    cache = _FakeCache()
    history = _FakeCache()
    monkeypatch.setattr(collector, "_prearng_empty_cache", cache, raising=False)
    monkeypatch.setattr(collector, "_prearng_empty_history", history, raising=False)

    collector.mark_prearng_notice_empty("R26BK910001")
    assert cache.ttls[f"{collector.PREARNG_EMPTY_SKIP_PREFIX}R26BK910001"] == 3 * 24 * 3600
    collector.mark_prearng_notice_empty("R26BK910001")
    assert cache.ttls[f"{collector.PREARNG_EMPTY_SKIP_PREFIX}R26BK910001"] > 14 * 24 * 3600


def test_daily_partial_failure_records_notice_and_error_type(monkeypatch) -> None:
    from src.tasks import scheduled_tasks

    _patch_schedule_recording(monkeypatch)
    monkeypatch.setattr(
        scheduled_tasks,
        "_select_new_servc_notices_thread",
        lambda: ["R26BK920001", "R26BK920002"],
    )
    captured: list[str] = []

    async def fake_notify(title: str, lines: list[str], level: str = "info") -> bool:
        captured.append(title)
        return True

    async def fake_followup(saved: int) -> dict[str, Any]:
        return {"linked": 0, "stats_rebuilt": None}

    async def fake_stream(notices: list[str], sink: Any, **kwargs: Any) -> int:
        error = RangeCollectionError("예비가격상세", 1, [("R26BK920002", "R26BK920002")])
        error.failed_error_types = {"R26BK920002": "PrearngResponseError:07"}
        raise error

    monkeypatch.setattr(scheduled_tasks, "notify", fake_notify)
    monkeypatch.setattr(scheduled_tasks, "_run_sajeong_stats_followup", fake_followup)
    monkeypatch.setattr(scheduled_tasks, "stream_servc_prearng_by_notices", fake_stream)

    outcome = asyncio.run(scheduled_tasks.prearng_daily_task({}))

    assert outcome.get("status") == "partial_failure"
    assert outcome.get("failed_notices") == ["R26BK920002"]
    assert outcome.get("failed_types") == {"PrearngResponseError:07": 1}
    reason = scheduled_tasks._schedule_failure_reason(outcome)
    assert reason is not None
    assert "R26BK920002" in reason
    assert "PrearngResponseError:07" in reason
    assert "1건" in reason


def test_daily_task_alerts_when_saved_ratio_drops(monkeypatch) -> None:
    from src.tasks import scheduled_tasks

    _patch_schedule_recording(monkeypatch)
    notices = [f"R26BK93{i:04d}" for i in range(100)]
    monkeypatch.setattr(scheduled_tasks, "_select_new_servc_notices_thread", lambda: notices)
    alerts: list[dict[str, Any]] = []

    async def fake_notify(title: str, lines: list[str], level: str = "info") -> bool:
        alerts.append({"title": title, "lines": lines, "level": level})
        return True

    async def fake_followup(saved: int) -> dict[str, Any]:
        return {"linked": 0, "stats_rebuilt": None}

    async def fake_stream(n: list[str], sink: Any, **kwargs: Any) -> int:
        return 5

    monkeypatch.setattr(scheduled_tasks, "notify", fake_notify)
    monkeypatch.setattr(scheduled_tasks, "_run_sajeong_stats_followup", fake_followup)
    monkeypatch.setattr(scheduled_tasks, "stream_servc_prearng_by_notices", fake_stream)

    outcome = asyncio.run(scheduled_tasks.prearng_daily_task({}))

    assert outcome["status"] == "success"
    assert len(alerts) == 1
    assert "비율" in alerts[0]["title"]
    assert "100건" in " ".join(alerts[0]["lines"])


def test_basis_amounts_dedupes_before_count_mismatch() -> None:
    from src.app.services import basis_amounts as service

    class _FakeResponse:
        def __init__(self, payload: dict[str, Any]) -> None:
            self._payload = payload

        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict[str, Any]:
            return self._payload

    class _FakeClient:
        def __init__(self) -> None:
            self.calls: list[dict[str, Any]] = []

        async def get(self, url: str, params: dict | None = None, timeout: int | None = None):
            self.calls.append(dict(params or {}))
            page = int((params or {}).get("pageNo", 1))
            if page == 1:
                items = [_item("R26BK940001")]
            else:
                items = [_item("R26BK940001"), _item("R26BK940002")]
            return _FakeResponse(_payload(items, total_count=2))

        async def __aenter__(self) -> _FakeClient:
            return self

        async def __aexit__(self, *exc_info) -> bool:
            return False

    def _item(no: str) -> dict[str, Any]:
        return {
            "bidNtceNo": no,
            "bidNtceOrd": "000",
            "bidClsfcNo": "0",
            "bidNtceNm": "용역 시험 공고",
            "bssamt": "123,000,000",
            "bssamtOpenDt": "2026-12-20 10:00:00",
            "rsrvtnPrceRngBgnRate": "-3",
            "rsrvtnPrceRngEndRate": "+3",
            "inptDt": "2026-12-20 10:05:00",
        }

    def _payload(items: list[dict[str, Any]], *, total_count: int) -> dict[str, Any]:
        return {
            "response": {
                "header": {"resultCode": "00", "resultMsg": "OK"},
                "body": {"totalCount": total_count, "items": {"item": items}},
            }
        }

    service.get_service_key = lambda: "TEST_KEY"
    saved: list[dict[str, Any]] = []

    async def run() -> Any:
        client = _FakeClient()
        return await service.collect_basis_amounts(
            "2026-12-01",
            "2026-12-02",
            lambda rows: saved.extend(rows),
            num_of_rows=1,
            client=client,
        )

    try:
        result = asyncio.run(run())
    except Exception as exc:  # 기준 코드에서 총건수 불일치로 실패하는 경우를 단언 실패로 바꿉니다.
        pytest.fail(f"중복만 있는 응답을 실패로 처리했습니다: {exc}")
    assert result.fetched == 2
    assert len(saved) == 2
    assert {row["bid_ntce_no"] for row in saved} == {"R26BK940001", "R26BK940002"}


def test_backfill_orders_core4_first_and_dry_run_shows_estimate(monkeypatch, capsys) -> None:
    import scripts.backfill_prearng_by_notices as bf

    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(
        engine,
        tables=[
            BidAnnouncement.__table__,
            BidPrearngPrice.__table__,
            BidAnnouncementLicenseLimit.__table__,
        ],
    )
    factory = sessionmaker(bind=engine)
    db = factory()
    try:
        _add_announcement(db, "R26BK950001", datetime(2026, 11, 5, 10, 0))
        _add_announcement(db, "R26BK950002", datetime(2026, 11, 1, 10, 0))
        _add_industry(db, "R26BK950002")
        db.commit()
        monkeypatch.setattr(bf, "SessionLocal", lambda: db)

        candidates = bf.select_backfill_candidates(
            db,
            since=date(2026, 10, 25),
            until=date(2026, 11, 10),
            limit=10,
        )
        assert [notice for notice, _ in candidates] == ["R26BK950002", "R26BK950001"]

        code = bf.run(["--since", "2026-10-25", "--until", "2026-11-10"])
        assert code == 0
        output = capsys.readouterr().out
        assert "예상 호출 2회" in output
        assert "예상 소요" in output
        assert "4개 업종 우선" in output
    finally:
        db.close()
        engine.dispose()


def test_selection_keeps_december_notice_opened_next_january(session) -> None:
    from src.tasks.scheduled_tasks import select_new_servc_notices

    now = datetime(2027, 1, 5, 12, 0)
    _add_announcement(session, "R26BK960001", datetime(2027, 1, 4, 10, 0))
    _add_announcement(session, "R24BK960002", datetime(2027, 1, 4, 10, 0))
    session.commit()

    selected = select_new_servc_notices(session, now=now, limit=10)

    assert "R26BK960001" in selected
    assert "R24BK960002" not in selected


def test_stream_stops_new_calls_when_time_budget_is_gone() -> None:
    import src.app.services.api_collector as collector

    deferred: list[str] = []
    reasons: dict[str, str] = {}

    async def run() -> int:
        return await collector.stream_servc_prearng_by_notices(
            ["R26BK961001", "R26BK961002"],
            lambda rows: len(rows),
            budget_seconds=0.0,
            deferred_out=deferred,
            deferred_reasons_out=reasons,
        )

    assert asyncio.run(run()) == 0
    assert deferred == ["R26BK961001", "R26BK961002"]
    assert set(reasons.values()) == {"time_budget"}


def test_daily_time_budget_reports_remaining_separately_from_failure(monkeypatch) -> None:
    from src.tasks import scheduled_tasks

    recorded = _patch_schedule_recording(monkeypatch)
    monkeypatch.setattr(
        scheduled_tasks, "_select_new_servc_notices_thread", lambda: ["R1", "R2", "R3"]
    )
    seen_kwargs: dict[str, Any] = {}

    async def fake_stream(notices, sink, **kwargs):
        seen_kwargs.update(kwargs)
        kwargs["deferred_out"].append("R3")
        kwargs["deferred_reasons_out"]["R3"] = "time_budget"
        return 2

    async def fake_followup(saved: int) -> dict[str, Any]:
        return {"linked": 1, "stats_rebuilt": None}

    monkeypatch.setattr(scheduled_tasks, "stream_servc_prearng_by_notices", fake_stream)
    monkeypatch.setattr(scheduled_tasks, "_run_sajeong_stats_followup", fake_followup)

    outcome = asyncio.run(scheduled_tasks.prearng_daily_task({}))

    assert outcome["status"] == "partial_time_budget"
    assert outcome["saved"] == 2
    assert outcome["deferred_count"] == 1
    assert outcome["deferred_time_count"] == 1
    assert "R3" not in outcome.get("failed_notices", [])
    assert recorded[0][2] is True
    assert seen_kwargs["min_request_interval_seconds"] > 0


def test_quota_response_stops_without_retry(monkeypatch) -> None:
    from types import SimpleNamespace

    import httpx

    import src.app.services.api_collector as collector

    monkeypatch.setattr(collector, "get_service_key", lambda: "test-key")
    clock = {"now": 0.0, "sleeps": []}
    real_sleep = asyncio.sleep

    async def fake_sleep(seconds: float) -> None:
        clock["sleeps"].append(seconds)
        clock["now"] += max(seconds, 0.0)
        await real_sleep(0)

    monkeypatch.setattr(collector, "time", SimpleNamespace(monotonic=lambda: clock["now"]))
    monkeypatch.setattr(collector.asyncio, "sleep", fake_sleep)

    class _Client:
        def __init__(self) -> None:
            self.calls = 0
            self.headers: dict[str, str] = {}

        async def get(self, url: str, params: dict | None = None, timeout: int | None = None):
            self.calls += 1
            request = httpx.Request("GET", url)
            return httpx.Response(
                429,
                request=request,
                headers={"x-ratelimit-limit": "30", "x-ratelimit-remaining": "0"},
                json={},
            )

    quota_state: dict[str, Any] = {}
    client = _Client()

    async def run() -> None:
        await collector.fetch_prearng_page(
            client,
            asyncio.Semaphore(1),
            page_no=1,
            num_of_rows=500,
            inqry_div="2",
            bid_ntce_no="R26BK962001",
            quota_state=quota_state,
        )

    with pytest.raises(collector.PrearngResponseError) as exc_info:
        asyncio.run(run())

    assert exc_info.value.quota_exceeded is False
    assert exc_info.value.retryable is True
    assert client.calls == collector.PREARNG_RATE_LIMIT_MAX_RETRIES + 1
    assert clock["sleeps"] == [10.0, 20.0, 30.0, 30.0]
    assert clock["now"] == 90.0
    assert quota_state["exceeded"] is True
    assert collector.PrearngResponseError("22", "일일 트래픽 초과").quota_exceeded is True

    # 높은 일일 한도와 remaining=0 이 함께 있으면 즉시 하루 한도로 판정합니다.
    class _RemainingZeroClient:
        calls = 0

        async def get(self, url: str, params: dict | None = None, timeout: int | None = None):
            self.calls += 1
            request = httpx.Request("GET", url)
            return httpx.Response(
                429,
                request=request,
                headers={
                    "x-ratelimit-limit": "100000",
                    "x-ratelimit-remaining": "0",
                },
                json={},
            )

    zero_state: dict[str, Any] = {}
    zero_client = _RemainingZeroClient()

    async def run_zero() -> None:
        await collector.fetch_prearng_page(
            zero_client,
            asyncio.Semaphore(1),
            page_no=1,
            num_of_rows=500,
            inqry_div="2",
            bid_ntce_no="R26BK962002",
            quota_state=zero_state,
        )

    with pytest.raises(collector.PrearngResponseError) as zero_exc:
        asyncio.run(run_zero())

    assert zero_exc.value.quota_exceeded is True
    assert zero_exc.value.retryable is False
    assert zero_client.calls == 1
    assert zero_state["exceeded"] is True

    # 작은 순간 제한 한도와 remaining=0 은 재시도해 정상 응답까지 회복합니다.
    class _TransientClient:
        calls = 0

        async def get(self, url: str, params: dict | None = None, timeout: int | None = None):
            self.calls += 1
            request = httpx.Request("GET", url)
            if self.calls == 1:
                return httpx.Response(
                    429,
                    request=request,
                    headers={"x-ratelimit-limit": "30", "x-ratelimit-remaining": "0"},
                    json={},
                )
            return httpx.Response(
                200,
                request=request,
                headers={"x-ratelimit-limit": "100000", "x-ratelimit-remaining": "97007"},
                json={
                    "response": {
                        "header": {"resultCode": "00"},
                        "body": {"items": [], "totalCount": 0},
                    }
                },
            )

    transient_state: dict[str, Any] = {}
    transient_client = _TransientClient()

    async def run_transient() -> None:
        await collector.fetch_prearng_page(
            transient_client,
            asyncio.Semaphore(1),
            page_no=1,
            num_of_rows=500,
            inqry_div="2",
            bid_ntce_no="R26BK962004",
            quota_state=transient_state,
        )

    asyncio.run(run_transient())
    assert transient_client.calls == 2
    assert transient_state.get("exceeded") is not True

    # 결과코드 22 는 재시도 없이 즉시 한도 초과로 멈춥니다.
    class _Code22Client:
        calls = 0

        async def get(self, url: str, params: dict | None = None, timeout: int | None = None):
            self.calls += 1
            request = httpx.Request("GET", url)
            payload = {
                "response": {
                    "header": {"resultCode": "22", "resultMsg": "일일 트래픽 초과"},
                    "body": {},
                }
            }
            return httpx.Response(200, request=request, json=payload)

    code22_state: dict[str, Any] = {}
    code22_client = _Code22Client()

    async def run_code22() -> None:
        await collector.fetch_prearng_page(
            code22_client,
            asyncio.Semaphore(1),
            page_no=1,
            num_of_rows=500,
            inqry_div="2",
            bid_ntce_no="R26BK962003",
            quota_state=code22_state,
        )

    with pytest.raises(collector.PrearngResponseError) as code22_exc:
        asyncio.run(run_code22())

    assert code22_exc.value.result_code == "22"
    assert code22_exc.value.quota_exceeded is True
    assert code22_client.calls == 1


def test_stream_default_interval_spaces_requests_and_recovers_from_transient_429(
    monkeypatch,
) -> None:
    from types import SimpleNamespace

    import httpx

    import src.app.services.api_collector as collector

    monkeypatch.setattr(collector, "get_service_key", lambda: "test-key")
    clock = {"now": 0.0, "sleeps": []}
    real_sleep = asyncio.sleep

    async def fake_sleep(seconds: float) -> None:
        clock["sleeps"].append(seconds)
        clock["now"] += max(seconds, 0.0)
        await real_sleep(0)

    monkeypatch.setattr(collector, "time", SimpleNamespace(monotonic=lambda: clock["now"]))
    monkeypatch.setattr(collector.asyncio, "sleep", fake_sleep)

    attempts: dict[str, int] = {}
    call_times: list[tuple[str, float]] = []
    rate_limited_at: list[float] = []

    class _Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args: Any) -> bool:
            return False

        async def get(self, url: str, params: dict | None = None, timeout: int | None = None):
            notice = str((params or {}).get("bidNtceNo") or "")
            attempts[notice] = attempts.get(notice, 0) + 1
            call_times.append((notice, clock["now"]))
            request = httpx.Request("GET", url)
            if notice == "R26BK963001" and clock["now"] < 60.0:
                rate_limited_at.append(clock["now"])
                return httpx.Response(
                    429,
                    request=request,
                    headers={"x-ratelimit-limit": "30", "x-ratelimit-remaining": "0"},
                    json={},
                )
            payload = {
                "response": {
                    "header": {"resultCode": "00", "resultMsg": "NORMAL SERVICE."},
                    "body": {
                        "items": {
                            "item": [
                                {
                                    "bidNtceNo": notice,
                                    "bidNtceOrd": "000",
                                    "bidClsfcNo": "0",
                                    "rbidNo": "000",
                                    "bssamt": "1000000",
                                    "plnprc": "990000",
                                }
                            ]
                        },
                        "totalCount": 1,
                        "pageNo": 1,
                        "numOfRows": 500,
                    },
                }
            }
            return httpx.Response(200, request=request, json=payload)

    monkeypatch.setattr(collector.httpx, "AsyncClient", _Client)
    saved_rows: list[dict[str, Any]] = []
    deferred: list[str] = []
    reasons: dict[str, str] = {}

    async def run() -> int:
        return await collector.stream_servc_prearng_by_notices(
            ["R26BK963001", "R26BK963002", "R26BK963003"],
            lambda rows: saved_rows.extend(rows) or len(rows),
            deferred_out=deferred,
            deferred_reasons_out=reasons,
        )

    total = asyncio.run(run())

    assert total == 3
    assert deferred == []
    assert reasons == {}
    assert sorted(row["bid_ntce_no"] for row in saved_rows) == [
        "R26BK963001",
        "R26BK963002",
        "R26BK963003",
    ]
    assert attempts["R26BK963001"] == 5
    ordered_times = sorted(time_value for _, time_value in call_times)
    gaps = [ordered_times[idx + 1] - ordered_times[idx] for idx in range(len(ordered_times) - 1)]
    assert gaps
    assert all(gap >= 0.149 for gap in gaps)
    assert len(rate_limited_at) == 4
    assert rate_limited_at[0] == 0.0
    assert all(
        time_value >= rate_limited_at[-1] + 30.0
        for _, time_value in call_times
        if time_value > rate_limited_at[-1]
    )


def test_429_respects_time_budget_instead_of_sleeping_past_deadline(monkeypatch) -> None:
    from types import SimpleNamespace

    import httpx

    import src.app.services.api_collector as collector

    monkeypatch.setattr(collector, "get_service_key", lambda: "test-key")
    clock = {"now": 0.0, "sleeps": []}
    real_sleep = asyncio.sleep

    async def fake_sleep(seconds: float) -> None:
        clock["sleeps"].append(seconds)
        clock["now"] += max(seconds, 0.0)
        await real_sleep(0)

    monkeypatch.setattr(collector, "time", SimpleNamespace(monotonic=lambda: clock["now"]))
    monkeypatch.setattr(collector.asyncio, "sleep", fake_sleep)

    class _Client:
        calls = 0

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args: Any) -> bool:
            return False

        async def get(self, url: str, params: dict | None = None, timeout: int | None = None):
            self.calls += 1
            request = httpx.Request("GET", url)
            return httpx.Response(
                429,
                request=request,
                headers={"x-ratelimit-remaining": "99999"},
                json={},
            )

    client = _Client()
    monkeypatch.setattr(collector.httpx, "AsyncClient", lambda: client)
    deferred: list[str] = []
    reasons: dict[str, str] = {}

    async def run() -> int:
        return await collector.stream_servc_prearng_by_notices(
            ["R26BK964001"],
            lambda rows: len(rows),
            min_request_interval_seconds=0.15,
            budget_seconds=0.05,
            deferred_out=deferred,
            deferred_reasons_out=reasons,
        )

    total = asyncio.run(run())

    assert total == 0
    assert client.calls == 1
    assert deferred == ["R26BK964001"]
    assert reasons == {"R26BK964001": "time_budget"}
    assert clock["now"] <= 0.1
    assert all(seconds <= 0.05 for seconds in clock["sleeps"])


def test_judge_drift_insufficient_data_is_recorded_as_skipped(monkeypatch) -> None:
    from src.tasks import scheduled_tasks

    recorded = _patch_schedule_recording(monkeypatch)
    monkeypatch.setattr(scheduled_tasks.settings, "JUDGE_DRIFT_MONITOR_ENABLED", True)

    claim_status = scheduled_tasks.ScheduleClaimStatus.ACQUIRED

    class _Claim:
        acquired = True
        status = claim_status
        token = "test-token"  # noqa: S105
        key = "k"

    monkeypatch.setattr(scheduled_tasks, "_acquire_judge_drift_claim", lambda: _Claim())
    monkeypatch.setattr(scheduled_tasks, "release_schedule_claim", lambda *a, **k: True)
    monkeypatch.setattr(
        scheduled_tasks,
        "_run_judge_drift_monitor_thread",
        lambda *a, **k: {"status": "INSUFFICIENT_DATA", "window_key": "w"},
    )

    result = asyncio.run(scheduled_tasks.judge_drift_monitor_task({}))

    assert result["status"] == "INSUFFICIENT_DATA"
    assert len(recorded) == 1
    _name, recorded_outcome, success = recorded[0]
    assert success is True
    assert recorded_outcome["status"] == "skipped"


def test_backfill_by_notices_stops_when_quota_defer_observed(monkeypatch, capsys) -> None:
    import scripts.backfill_prearng_by_notices as bf

    calls: list[list[str]] = []

    async def fake_stream(chunk: list[str], sink: Any, **kwargs: Any) -> int:
        calls.append(list(chunk))
        if len(calls) == 1:
            return 1
        deferred_out = kwargs.get("deferred_out")
        reasons = kwargs.get("deferred_reasons_out")
        if deferred_out is not None and reasons is not None:
            for notice in chunk:
                deferred_out.append(notice)
                reasons[notice] = "quota_limit"
        return 0

    async def fake_followup(saved: int) -> dict[str, Any]:
        return {"linked": 0, "stats_rebuilt": None}

    candidates = [
        ("R26BK970001", datetime(2026, 11, 2, 10, 0)),
        ("R26BK970002", datetime(2026, 11, 1, 10, 0)),
        ("R26BK970003", datetime(2026, 10, 31, 10, 0)),
    ]
    monkeypatch.setattr(bf, "select_backfill_candidates", lambda *a, **k: list(candidates))
    monkeypatch.setattr(bf, "stream_servc_prearng_by_notices", fake_stream)
    monkeypatch.setattr(bf, "_run_sajeong_stats_followup", fake_followup)

    code = bf.run(
        [
            "--since",
            "2026-10-30",
            "--until",
            "2026-11-02",
            "--chunk-size",
            "1",
            "--delay-seconds",
            "0",
            "--execute",
        ]
    )

    assert calls == [["R26BK970001"], ["R26BK970002"]]
    assert code != 0
    captured = capsys.readouterr()
    combined = captured.out + captured.err
    assert "적재 1건" in combined
    assert "미룬 2건" in combined
    assert "실패 0건" in combined
    assert "429" in combined
    assert "22" in combined


@pytest.mark.parametrize("result_code", ["429", "22"])
def test_backfill_by_notices_stops_on_quota_error_types(
    monkeypatch, capsys, result_code: str
) -> None:
    import scripts.backfill_prearng_by_notices as bf

    calls: list[list[str]] = []

    async def fake_stream(chunk: list[str], sink: Any, **kwargs: Any) -> int:
        calls.append(list(chunk))
        notice = chunk[0]
        raise RangeCollectionError(
            "예비가격상세",
            0,
            [(notice, notice)],
            failed_error_types={notice: f"PrearngResponseError:{result_code}"},
        )

    candidates = [
        ("R26BK971001", datetime(2026, 11, 2, 10, 0)),
        ("R26BK971002", datetime(2026, 11, 1, 10, 0)),
    ]
    monkeypatch.setattr(bf, "select_backfill_candidates", lambda *a, **k: list(candidates))
    monkeypatch.setattr(bf, "stream_servc_prearng_by_notices", fake_stream)

    code = bf.run(
        [
            "--since",
            "2026-10-30",
            "--until",
            "2026-11-02",
            "--chunk-size",
            "1",
            "--delay-seconds",
            "0",
            "--execute",
        ]
    )

    assert calls == [["R26BK971001"]]
    assert code != 0
    captured = capsys.readouterr()
    combined = captured.out + captured.err
    assert "한도 초과" in combined
    assert f"PrearngResponseError:{result_code}" in combined
    assert "실패 1건" in combined


@pytest.mark.parametrize("result_code", ["429", "22"])
def test_backfill_prices_stops_on_quota_and_skips_remaining_months(
    monkeypatch, capsys, result_code: str
) -> None:
    import scripts.backfill_prearng_prices as bp

    calls: list[str] = []

    async def fake_range(month: str, _end_month: str) -> int:
        calls.append(month)
        raise RangeCollectionError(
            "예비가격상세",
            0,
            [(f"{month}01", f"{month}31")],
            failed_error_types={f"{month}01~{month}31": f"PrearngResponseError:{result_code}"},
        )

    monkeypatch.setattr(bp, "_estimate_calls_for_windows", lambda windows: (len(windows), True))
    monkeypatch.setattr(bp, "_execute_range", fake_range)

    code = bp.run(
        [
            "--start",
            "2026-01",
            "--end",
            "2026-03",
            "--delay-seconds",
            "0",
            "--max-calls",
            "2000",
            "--execute",
        ]
    )

    assert calls == ["2026-01"]
    assert code != 0
    captured = capsys.readouterr()
    combined = captured.out + captured.err
    assert "한도 초과" in combined
    assert "중단" in combined
    assert "남은 창 2개" in combined
    assert f"PrearngResponseError:{result_code}" in combined


def test_backfill_prices_continues_after_non_quota_failure(monkeypatch, capsys) -> None:
    import scripts.backfill_prearng_prices as bp

    calls: list[str] = []

    async def fake_range(month: str, _end_month: str) -> int:
        calls.append(month)
        if month == "2026-01":
            raise RangeCollectionError(
                "예비가격상세",
                0,
                [("20260101", "20260131")],
                failed_error_types={"20260101~20260131": "PrearngResponseError:07"},
            )
        return 5

    monkeypatch.setattr(bp, "_estimate_calls_for_windows", lambda windows: (len(windows), True))
    monkeypatch.setattr(bp, "_execute_range", fake_range)

    code = bp.run(
        [
            "--start",
            "2026-01",
            "--end",
            "2026-02",
            "--delay-seconds",
            "0",
            "--max-calls",
            "2000",
            "--execute",
        ]
    )

    assert calls == ["2026-01", "2026-02"]
    assert code == 1
    combined = capsys.readouterr()
    text = combined.out + combined.err
    assert "PrearngResponseError:07" in text
    assert "계속합니다" in text
    assert "적재 5건" in text


def test_backfill_prices_max_calls_skips_then_resumes(monkeypatch, capsys) -> None:
    import scripts.backfill_prearng_prices as bp

    calls: list[str] = []

    async def fake_range(month: str, _end_month: str) -> int:
        calls.append(month)
        return 2

    monkeypatch.setattr(bp, "_estimate_calls_for_windows", lambda windows: (len(windows), True))
    monkeypatch.setattr(bp, "_execute_range", fake_range)

    first = bp.run(
        [
            "--start",
            "2026-01",
            "--end",
            "2026-03",
            "--delay-seconds",
            "0",
            "--max-calls",
            "1",
            "--execute",
        ]
    )
    assert first == 0
    assert calls == ["2026-01"]
    first_out = capsys.readouterr()
    assert "호출 상한" in first_out.err

    calls.clear()
    second = bp.run(
        [
            "--start",
            "2026-02",
            "--end",
            "2026-03",
            "--delay-seconds",
            "0",
            "--max-calls",
            "1",
            "--execute",
        ]
    )
    assert second == 0
    assert calls == ["2026-02"]


def test_daily_mixed_deferred_and_failure_reports_both(monkeypatch) -> None:
    from src.tasks import scheduled_tasks

    recorded = _patch_schedule_recording(monkeypatch)
    monkeypatch.setattr(
        scheduled_tasks,
        "_select_new_servc_notices_thread",
        lambda: ["R26BK972001", "R26BK972002", "R26BK972003"],
    )
    alerts: list[str] = []

    async def fake_notify(title: str, lines: list[str], level: str = "info") -> bool:
        alerts.append(title)
        return True

    async def fake_followup(saved: int) -> dict[str, Any]:
        return {"linked": 1, "stats_rebuilt": None}

    async def fake_stream(notices: list[str], sink: Any, **kwargs: Any) -> int:
        kwargs["deferred_out"].append("R26BK972003")
        kwargs["deferred_reasons_out"]["R26BK972003"] = "quota_limit"
        error = RangeCollectionError(
            "예비가격상세",
            1,
            [("R26BK972002", "R26BK972002")],
            failed_error_types={"R26BK972002": "PrearngResponseError:07"},
        )
        raise error

    monkeypatch.setattr(scheduled_tasks, "notify", fake_notify)
    monkeypatch.setattr(scheduled_tasks, "_run_sajeong_stats_followup", fake_followup)
    monkeypatch.setattr(scheduled_tasks, "stream_servc_prearng_by_notices", fake_stream)

    outcome = asyncio.run(scheduled_tasks.prearng_daily_task({}))

    assert outcome["status"] == "partial_failure"
    assert outcome["notice_count"] == 3
    assert outcome["saved"] == 1
    assert outcome["failed_count"] == 1
    assert outcome["failed_notices"] == ["R26BK972002"]
    assert outcome["deferred_count"] == 1
    assert outcome["deferred_quota_count"] == 1
    assert outcome["deferred_time_count"] == 0
    assert "실패 1건" in outcome["note"]
    assert "남음" in outcome["note"]
    assert "호출 한도 1건" in outcome["note"]
    assert recorded[0][2] is False
    assert len(alerts) == 1


@pytest.mark.parametrize(
    ("notice_count", "saved", "failed_count", "expect_alert"),
    [
        (100, 30, 0, False),
        (100, 29, 0, True),
        (100, 50, 49, False),
        (100, 50, 50, True),
        (100, 0, 0, True),
        (100, 0, 100, True),
    ],
)
def test_coverage_alert_boundaries(
    monkeypatch,
    notice_count: int,
    saved: int,
    failed_count: int,
    expect_alert: bool,
) -> None:
    from src.tasks import scheduled_tasks

    alerts: list[str] = []

    async def fake_notify(title: str, lines: list[str], level: str = "info") -> bool:
        alerts.append(title)
        return True

    monkeypatch.setattr(scheduled_tasks, "notify", fake_notify)
    asyncio.run(
        scheduled_tasks._notify_prearng_coverage_drop(
            notice_count, saved, failed_count=failed_count
        )
    )
    assert bool(alerts) is expect_alert


def test_backfill_core4_only_option_filters_dry_run(monkeypatch, capsys) -> None:
    import scripts.backfill_prearng_by_notices as bf

    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(
        engine,
        tables=[
            BidAnnouncement.__table__,
            BidPrearngPrice.__table__,
            BidAnnouncementLicenseLimit.__table__,
        ],
    )
    factory = sessionmaker(bind=engine)
    db = factory()
    try:
        _add_announcement(db, "R26BK973001", datetime(2026, 11, 5, 10, 0))
        _add_announcement(db, "R26BK973002", datetime(2026, 11, 1, 10, 0))
        _add_industry(db, "R26BK973002")
        db.commit()
        monkeypatch.setattr(bf, "SessionLocal", lambda: db)

        candidates = bf.select_backfill_candidates(
            db,
            since=date(2026, 10, 25),
            until=date(2026, 11, 10),
            limit=10,
            core4_only=True,
        )
        assert [notice for notice, _ in candidates] == ["R26BK973002"]

        code = bf.run(
            [
                "--since",
                "2026-10-25",
                "--until",
                "2026-11-10",
                "--core4-only",
            ]
        )
        assert code == 0
        output = capsys.readouterr().out
        assert "예상 호출 1회" in output
        assert "4개 업종만" in output
        assert "R26BK973001" not in output
    finally:
        db.close()
        engine.dispose()


def test_prearng_429_then_200_resets_retry_index_for_five_notices(monkeypatch) -> None:
    """막힘-풀림-막힘이 5회 반복돼도 정상 응답 뒤에 rate_limit_retry_index 가 0 으로
    리셋되면 모든 공고를 수신한다."""
    from types import SimpleNamespace

    import httpx

    import src.app.services.api_collector as collector

    monkeypatch.setattr(collector, "get_service_key", lambda: "test-key")
    clock = {"now": 0.0, "sleeps": []}
    real_sleep = asyncio.sleep

    async def fake_sleep(seconds: float) -> None:
        clock["sleeps"].append(seconds)
        clock["now"] += max(seconds, 0.0)
        await real_sleep(0)

    monkeypatch.setattr(collector, "time", SimpleNamespace(monotonic=lambda: clock["now"]))
    monkeypatch.setattr(collector.asyncio, "sleep", fake_sleep)

    call_count = 0

    class _AlternatingClient:
        async def get(self, url: str, params: dict | None = None, timeout: int | None = None):
            nonlocal call_count
            call_count += 1
            request = httpx.Request("GET", url)
            if call_count % 2 == 1:
                return httpx.Response(
                    429,
                    request=request,
                    headers={"x-ratelimit-limit": "30", "x-ratelimit-remaining": "0"},
                    json={},
                )
            return httpx.Response(
                200,
                request=request,
                headers={"x-ratelimit-limit": "100000", "x-ratelimit-remaining": "99845"},
                json={
                    "response": {
                        "header": {"resultCode": "00"},
                        "body": {"items": [], "totalCount": 0},
                    }
                },
            )

    quota_state: dict[str, Any] = {}
    client = _AlternatingClient()

    async def run() -> None:
        for idx in range(5):
            await collector.fetch_prearng_page(
                client,
                asyncio.Semaphore(1),
                page_no=1,
                num_of_rows=500,
                inqry_div="2",
                bid_ntce_no=f"R26BK964{idx:03d}",
                quota_state=quota_state,
            )

    asyncio.run(run())

    assert call_count == 10
    assert clock["sleeps"] == [10.0] * 5
    assert quota_state.get("exceeded") is not True


def test_prearng_continuous_429_stops_after_about_90_seconds(monkeypatch) -> None:
    """429 가 계속 오면 재시도 대기 10+20+30+30=90초 뒤에 멈추고 미룬 건수를 남긴다."""
    from types import SimpleNamespace

    import httpx

    import src.app.services.api_collector as collector

    monkeypatch.setattr(collector, "get_service_key", lambda: "test-key")
    clock = {"now": 0.0, "sleeps": []}
    real_sleep = asyncio.sleep

    async def fake_sleep(seconds: float) -> None:
        clock["sleeps"].append(seconds)
        clock["now"] += max(seconds, 0.0)
        await real_sleep(0)

    monkeypatch.setattr(collector, "time", SimpleNamespace(monotonic=lambda: clock["now"]))
    monkeypatch.setattr(collector.asyncio, "sleep", fake_sleep)

    class _Always429Client:
        async def get(self, url: str, params: dict | None = None, timeout: int | None = None):
            request = httpx.Request("GET", url)
            return httpx.Response(
                429,
                request=request,
                headers={"x-ratelimit-limit": "30", "x-ratelimit-remaining": "0"},
                json={},
            )

    quota_state: dict[str, Any] = {}
    client = _Always429Client()

    async def run() -> None:
        await collector.fetch_prearng_page(
            client,
            asyncio.Semaphore(1),
            page_no=1,
            num_of_rows=500,
            inqry_div="2",
            bid_ntce_no="R26BK965001",
            quota_state=quota_state,
        )

    with pytest.raises(collector.PrearngResponseError) as exc_info:
        asyncio.run(run())

    assert exc_info.value.quota_exceeded is False
    assert exc_info.value.retryable is True
    assert clock["sleeps"] == [10.0, 20.0, 30.0, 30.0]
    assert clock["now"] == 90.0
    assert quota_state["exceeded"] is True
