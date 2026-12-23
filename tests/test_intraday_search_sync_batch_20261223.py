"""낮 시간 공고 수집과 검색 색인 반영 주기 분리 계약 시험.

낮 시간 수집은 매시간 그대로 두고, 검색 색인 반영만 KST 정해진 시각에 묶을 수
있는지 확인합니다. 실제 DB·Redis·G2B API·Meilisearch 에 연결하지 않습니다.
"""

from __future__ import annotations

import asyncio
import re
from datetime import datetime, time, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from pydantic import ValidationError

from src.app.core.config import Settings, settings
from src.app.models.schedule_run_log import ScheduleRunLog
from src.tasks import scheduled_tasks, worker
from src.tasks.scheduled_tasks import ScheduleClaimResult, ScheduleClaimStatus

PROJECT_ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def schedule_log_factory(_isolate_schedule_run_log_db: object) -> object:
    return _isolate_schedule_run_log_db


@pytest.fixture(autouse=True)
def _silence_schedule_log(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("src.tasks.worker.record_schedule_result", lambda *a, **k: None)
    monkeypatch.setenv("JUDGE_AFTER_INTRADAY_COLLECT_ENABLED", "false")


def _new_settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "SECRET_KEY": "test-only-secret-key-at-least-32-characters",
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


def _schedule_name() -> str:
    assert hasattr(scheduled_tasks, "INTRADAY_SEARCH_INDEX_SCHEDULE_NAME"), (
        "검색 색인 동기화 스케줄 이름 상수가 필요합니다"
    )
    return scheduled_tasks.INTRADAY_SEARCH_INDEX_SCHEDULE_NAME


def _set_sync_times(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    assert hasattr(settings, "INTRADAY_SEARCH_INDEX_SYNC_TIMES"), (
        "INTRADAY_SEARCH_INDEX_SYNC_TIMES 설정이 필요합니다"
    )
    monkeypatch.setattr(settings, "INTRADAY_SEARCH_INDEX_SYNC_TIMES", value)


def _kst_to_utc(kst_naive: datetime) -> datetime:
    return kst_naive - timedelta(hours=9)


def _claim() -> ScheduleClaimResult:
    return ScheduleClaimResult(
        status=ScheduleClaimStatus.ACQUIRED,
        key=scheduled_tasks.SCHEDULE_COLLECTION_CLAIM_KEY,
        owner=scheduled_tasks.INTRADAY_COLLECT_SCHEDULE_NAME,
        ttl=scheduled_tasks.INTRADAY_COLLECT_CLAIM_TTL_SECONDS,
        token="intraday-search-sync-owner",
    )


def _seed_success(
    factory: object,
    *,
    started_at_utc: datetime,
    status: str = "success",
) -> None:
    session = factory()  # type: ignore[operator]
    try:
        session.add(
            ScheduleRunLog(
                schedule_name=_schedule_name(),
                started_at=started_at_utc,
                finished_at=started_at_utc + timedelta(seconds=5),
                duration_ms=5000,
                success=True,
                status=status,
            )
        )
        session.commit()
    finally:
        session.close()


def _success_rows(factory: object) -> list[ScheduleRunLog]:
    session = factory()  # type: ignore[operator]
    try:
        return (
            session.query(ScheduleRunLog)
            .filter(ScheduleRunLog.schedule_name == _schedule_name())
            .order_by(ScheduleRunLog.started_at)
            .all()
        )
    finally:
        session.close()


async def _run_round(
    monkeypatch: pytest.MonkeyPatch,
    factory: object,
    round_kst: datetime,
    sync_calls: list[dict[str, object]],
    *,
    sync_error: Exception | None = None,
    heavy_locked: bool = False,
    advance_seconds: int = 30,
) -> dict[str, object]:
    round_utc = _kst_to_utc(round_kst)
    clock = {"now": round_utc}

    monkeypatch.setattr(settings, "INTRADAY_COLLECT_ENABLED", True)
    monkeypatch.setattr(settings, "MEILI_ENABLED", True)
    monkeypatch.setattr(scheduled_tasks, "utcnow", lambda: clock["now"])
    monkeypatch.setattr(scheduled_tasks, "SessionLocal", factory)
    monkeypatch.setattr(scheduled_tasks, "acquire_schedule_claim", MagicMock(return_value=_claim()))
    monkeypatch.setattr(scheduled_tasks, "release_schedule_claim", MagicMock())
    lock = asyncio.Lock()
    if heavy_locked:
        await lock.acquire()
    monkeypatch.setattr(worker, "get_heavy_task_lock", lambda: lock)

    async def _collect(*_args: object, **_kwargs: object) -> dict[str, object]:
        clock["now"] = round_utc + timedelta(seconds=advance_seconds)
        return {
            "status": "success",
            "total_records": 0,
            "announcement_count": 0,
            "license_limit_count": 0,
            "participation_region_count": 0,
            "pending_core4_candidates": 0,
        }

    monkeypatch.setattr(scheduled_tasks, "collect_bids", AsyncMock(side_effect=_collect))

    def _sync(_session: object, *, collected_since: datetime) -> dict[str, int]:
        sync_calls.append(
            {
                "round_kst": round_kst,
                "called_at_utc": clock["now"],
                "collected_since": collected_since,
            }
        )
        if sync_error is not None:
            raise sync_error
        return {"announcements": 1, "results": 0}

    monkeypatch.setattr(
        "src.app.services.search_index.sync_search_index", MagicMock(side_effect=_sync)
    )
    return await scheduled_tasks.intraday_collect_task({})


def test_schedule_times_setting_default_parse_and_reject_invalid() -> None:
    """기본값은 비어 있고, KST 시각 목록을 엄격히 해석하며 잘못된 값은 로드에서 거부합니다."""
    default_settings = _new_settings()
    assert hasattr(default_settings, "INTRADAY_SEARCH_INDEX_SYNC_TIMES")
    assert default_settings.INTRADAY_SEARCH_INDEX_SYNC_TIMES == ""
    assert hasattr(default_settings, "intraday_search_index_sync_times")
    assert default_settings.intraday_search_index_sync_times == []

    assert (
        _new_settings(INTRADAY_SEARCH_INDEX_SYNC_TIMES="  ").intraday_search_index_sync_times == []
    )

    parsed = _new_settings(INTRADAY_SEARCH_INDEX_SYNC_TIMES="10:10, 15:10,20:10")
    assert parsed.intraday_search_index_sync_times == [time(10, 10), time(15, 10), time(20, 10)]

    for invalid in ("25:00", "10:60", "10:10,", "abc", "10", "10:10,10:10", "-1:00"):
        with pytest.raises(ValidationError):
            _new_settings(INTRADAY_SEARCH_INDEX_SYNC_TIMES=invalid)


def test_compose_forwards_schedule_times_to_worker_with_empty_default() -> None:
    """worker 컨테이너가 설정을 받도록 compose 가 빈 기본값으로 전달합니다."""
    text = (PROJECT_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    match = re.search(
        r"^  worker:\n(?P<body>.*?)(?=^  [A-Za-z0-9_-]+:\n|\Z)",
        text,
        flags=re.MULTILINE | re.DOTALL,
    )
    assert match is not None, "worker 서비스 블록을 찾지 못했습니다"
    expected = "INTRADAY_SEARCH_INDEX_SYNC_TIMES=${INTRADAY_SEARCH_INDEX_SYNC_TIMES:-}"
    assert expected in match.group("body")

    flag_line = next(line for line in match.group("body").splitlines() if expected in line)
    default_value = flag_line.strip().split(":-", 1)[1].rstrip("}")
    empty_settings = _new_settings(INTRADAY_SEARCH_INDEX_SYNC_TIMES=default_value)
    assert empty_settings.intraday_search_index_sync_times == []


@pytest.mark.asyncio
async def test_empty_setting_indexes_every_round_with_round_start(
    monkeypatch: pytest.MonkeyPatch,
    schedule_log_factory: object,
) -> None:
    """설정이 비면 회차 시각과 무관하게 지금과 같은 인자로 매 회차 색인합니다."""
    _set_sync_times(monkeypatch, "")
    sync_calls: list[dict[str, object]] = []
    round_kst = datetime(2026, 11, 18, 7, 10, 0)

    await _run_round(monkeypatch, schedule_log_factory, round_kst, sync_calls)

    assert len(sync_calls) == 1
    assert sync_calls[0]["collected_since"] == _kst_to_utc(round_kst)
    assert _success_rows(schedule_log_factory) == []


@pytest.mark.asyncio
async def test_weekday_schedule_indexes_three_times_and_covers_all_rounds(
    monkeypatch: pytest.MonkeyPatch,
    schedule_log_factory: object,
) -> None:
    """목록 10,15,20 에서 평일 07~20시 14회차는 3회만 색인하고 모든 수집분을 덮습니다."""
    _set_sync_times(monkeypatch, "10:10,15:10,20:10")
    factory = schedule_log_factory
    day = datetime(2026, 11, 18, 0, 0, 0)  # 수요일
    previous_success_kst = datetime(2026, 11, 17, 20, 10, 0)
    previous_success_utc = _kst_to_utc(previous_success_kst)
    _seed_success(factory, started_at_utc=previous_success_utc)

    sync_calls: list[dict[str, object]] = []
    collected_rounds: list[datetime] = []
    for hour in range(7, 21):
        round_kst = day.replace(hour=hour, minute=10)
        collected_rounds.append(_kst_to_utc(round_kst))
        await _run_round(monkeypatch, factory, round_kst, sync_calls)

    assert [call["round_kst"] for call in sync_calls] == [
        day.replace(hour=10, minute=10),
        day.replace(hour=15, minute=10),
        day.replace(hour=20, minute=10),
    ]

    first_since = sync_calls[0]["collected_since"]
    assert isinstance(first_since, datetime)
    assert first_since < previous_success_utc
    assert previous_success_utc - first_since <= timedelta(minutes=15)

    # 10:10 색인은 수집 뒤 30초 늦게 시작하고, 15:10 구간은 그 시작 시각에서
    # 겹침만큼 앞당긴 지점이어야 합니다. 회차 시작 시각을 쓰면 11~14시 수집분이 빠집니다.
    sync_start_1010 = _kst_to_utc(day.replace(hour=10, minute=10)) + timedelta(seconds=30)
    overlap = previous_success_utc - first_since
    assert sync_calls[1]["collected_since"] == sync_start_1010 - overlap
    rows = _success_rows(factory)
    assert len(rows) == 4
    assert rows[1].started_at == sync_start_1010

    # 그날 수집한 모든 회차 공고가 어느 한 색인 호출 구간 [collected_since, called_at] 에 든다.
    for collected_at in collected_rounds:
        assert any(
            call["collected_since"] <= collected_at <= call["called_at_utc"] for call in sync_calls
        ), f"수집 시각 {collected_at.isoformat()} 이 어느 색인 구간에도 들지 않습니다"


@pytest.mark.asyncio
async def test_skipped_slot_and_failed_index_are_caught_up_by_next_round(
    monkeypatch: pytest.MonkeyPatch,
    schedule_log_factory: object,
) -> None:
    """건너뛴 회차와 실패한 색인 뒤 다음 회차가 빠진 구간까지 대신 색인합니다."""
    _set_sync_times(monkeypatch, "10:10,15:10,20:10")
    factory = schedule_log_factory
    previous_success_utc = _kst_to_utc(datetime(2026, 11, 17, 20, 10, 0))
    _seed_success(factory, started_at_utc=previous_success_utc)

    day = datetime(2026, 11, 18, 0, 0, 0)
    sync_calls: list[dict[str, object]] = []

    # 10:10 색인 실패: 성공으로 기록하지 않는다.
    failed = await _run_round(
        monkeypatch,
        factory,
        day.replace(hour=10, minute=10),
        sync_calls,
        sync_error=RuntimeError("meili unavailable"),
    )
    assert failed["status"] == "failed"
    assert len(_success_rows(factory)) == 1

    # 11:10 다음 회차가 07~11시 수집분을 모두 덮는 구간으로 대신 색인한다.
    await _run_round(monkeypatch, factory, day.replace(hour=11, minute=10), sync_calls)
    assert len(sync_calls) == 2
    catchup_since = sync_calls[1]["collected_since"]
    assert isinstance(catchup_since, datetime)
    assert catchup_since < _kst_to_utc(day.replace(hour=7, minute=10))
    assert catchup_since < previous_success_utc
    assert len(_success_rows(factory)) == 2

    # 15:10 회차가 무거운 작업 때문에 건너뛰어짐 -> 16:10 회차가 대신 색인한다.
    skipped = await _run_round(
        monkeypatch,
        factory,
        day.replace(hour=15, minute=10),
        sync_calls,
        heavy_locked=True,
    )
    assert skipped == {"status": "skipped", "reason": "heavy_task_running"}
    await _run_round(monkeypatch, factory, day.replace(hour=16, minute=10), sync_calls)
    assert [call["round_kst"] for call in sync_calls] == [
        day.replace(hour=10, minute=10),
        day.replace(hour=11, minute=10),
        day.replace(hour=16, minute=10),
    ]
    skipped_slot_since = sync_calls[2]["collected_since"]
    assert isinstance(skipped_slot_since, datetime)
    assert skipped_slot_since <= _kst_to_utc(day.replace(hour=12, minute=10))
    assert len(_success_rows(factory)) == 3


@pytest.mark.asyncio
async def test_weekend_round_always_indexes_using_last_success_window(
    monkeypatch: pytest.MonkeyPatch,
    schedule_log_factory: object,
) -> None:
    """주말 12:10 회차는 설정 목록에 없어도 항상 색인하고 지난 성공 구간부터 채웁니다."""
    _set_sync_times(monkeypatch, "20:10")
    factory = schedule_log_factory
    friday_success_utc = _kst_to_utc(datetime(2026, 11, 20, 20, 10, 0))
    _seed_success(factory, started_at_utc=friday_success_utc)

    sync_calls: list[dict[str, object]] = []
    saturday_round = datetime(2026, 11, 21, 12, 10, 0)
    await _run_round(monkeypatch, factory, saturday_round, sync_calls)

    assert len(sync_calls) == 1
    since = sync_calls[0]["collected_since"]
    assert isinstance(since, datetime)
    assert since < friday_success_utc
    assert friday_success_utc - since <= timedelta(minutes=15)
    assert len(_success_rows(factory)) == 2


@pytest.mark.asyncio
async def test_missing_or_unreadable_success_record_falls_back_to_24_hours(
    monkeypatch: pytest.MonkeyPatch,
    schedule_log_factory: object,
) -> None:
    """성공 기록이 없거나 조회가 실패하면 24시간 전 구간으로 색인합니다."""
    _set_sync_times(monkeypatch, "10:10,15:10,20:10")
    factory = schedule_log_factory
    round_kst = datetime(2026, 11, 18, 7, 10, 0)
    round_utc = _kst_to_utc(round_kst)

    sync_calls: list[dict[str, object]] = []
    outcome = await _run_round(monkeypatch, factory, round_kst, sync_calls)
    assert outcome["status"] == "success"
    assert len(sync_calls) == 1
    assert sync_calls[0]["collected_since"] == round_utc - timedelta(hours=24)

    monkeypatch.setattr(
        scheduled_tasks,
        "get_latest_successful_schedule_time",
        MagicMock(side_effect=RuntimeError("db down")),
    )
    sync_calls.clear()
    outcome = await _run_round(monkeypatch, factory, round_kst, sync_calls)
    assert outcome["status"] == "success"
    assert len(sync_calls) == 1
    assert sync_calls[0]["collected_since"] == round_utc - timedelta(hours=24)
