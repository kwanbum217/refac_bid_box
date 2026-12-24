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

    async def fake_stream(notices, sink, **kwargs):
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


def test_quota_response_stops_without_retry(monkeypatch) -> None:
    import httpx

    import src.app.services.api_collector as collector

    monkeypatch.setattr(collector, "get_service_key", lambda: "test-key")

    class _Client:
        calls = 0

        async def get(self, url: str, params: dict | None = None, timeout: int | None = None):
            self.calls += 1
            request = httpx.Request("GET", url)
            return httpx.Response(429, request=request, json={})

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

    assert exc_info.value.quota_exceeded is True
    assert exc_info.value.retryable is False
    assert client.calls == 1
    assert quota_state["exceeded"] is True
    assert collector.PrearngResponseError("22", "일일 트래픽 초과").quota_exceeded is True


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
