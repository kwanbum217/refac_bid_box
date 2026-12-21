"""낮 증분 수집 뒤 4개 업종 판정 이어 실행 계약 시험.

  (a) 새 4개 업종 후보가 있으면 수집 성공 뒤 judge_daily_task 를 큐에 넣습니다.
  (b) 후보가 0건이면 판정을 부르지 않습니다.
  (c) 새 트리거 플래그가 꺼져 있으면 후보를 세지도, 큐에 넣지도 않습니다.
  (d) 후보 계수·큐 적재·Redis 부재가 수집 결과(성공·소요)를 바꾸지 않습니다.
  (e) 판정 태스크는 기존 claim 잠금 키를 그대로 쓰고, 주기 크론과 중단 환경변수는 유지됩니다.
  (f) 계수는 최근 판정 창의 현 규칙 버전 미판정 4개 업종 후보만 셉니다.
  (g) 큐 적재 잡도 크론과 같은 3600초 상한으로 실행되고, 같은 KST 시간대에는
      결정적 _job_id 로 하나만 대기열에 남습니다.

실제 DB·Redis·G2B API·Meilisearch 에 연결하지 않습니다.
"""

from __future__ import annotations

import asyncio
import importlib
from datetime import datetime
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.app.core.config import settings
from src.app.models.bid_restrictions import BidAnnouncementLicenseLimit
from src.app.models.bids import BidAnnouncement
from src.app.models.method_reclass import NoticeMethodReclassification
from src.tasks import scheduled_tasks, worker
from src.tasks.scheduled_tasks import ScheduleClaimResult, ScheduleClaimStatus

FIXED_UTC = datetime(2026, 12, 21, 3, 0, 0)
TODAY = "20261221"
_CLAIM_OWNER = "intraday-judge-owner"


@pytest.fixture(autouse=True)
def _silence_schedule_log(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("src.tasks.worker.record_schedule_result", lambda *a, **k: None)


def _claim() -> ScheduleClaimResult:
    return ScheduleClaimResult(
        status=ScheduleClaimStatus.ACQUIRED,
        key=scheduled_tasks.SCHEDULE_COLLECTION_CLAIM_KEY,
        owner=scheduled_tasks.INTRADAY_COLLECT_SCHEDULE_NAME,
        ttl=scheduled_tasks.INTRADAY_COLLECT_CLAIM_TTL_SECONDS,
        token=_CLAIM_OWNER,
    )


def _symbol(module: Any, name: str) -> Any:
    if not hasattr(module, name):
        pytest.fail(f"{module.__name__}.{name} 이(가) 없습니다")
    return getattr(module, name)


def _load_module(name: str) -> Any:
    try:
        return importlib.import_module(name)
    except ImportError as exc:  # pragma: no cover - 기준 코드에서만 발생
        pytest.fail(f"{name} 를 불러오지 못했습니다: {exc}")


def _patch_intraday(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """수집 성공 경로를 DB·Redis 없이 돌도록 대역을 깝니다."""
    monkeypatch.setattr(settings, "INTRADAY_COLLECT_ENABLED", True)
    monkeypatch.setenv("JUDGE_AFTER_INTRADAY_COLLECT_ENABLED", "1")
    monkeypatch.setattr(settings, "MEILI_ENABLED", False)
    monkeypatch.setattr(scheduled_tasks, "utcnow", lambda: FIXED_UTC)
    monkeypatch.setattr(worker, "get_heavy_task_lock", lambda: asyncio.Lock())
    monkeypatch.setattr(scheduled_tasks, "acquire_schedule_claim", MagicMock(return_value=_claim()))
    release = MagicMock()
    monkeypatch.setattr(scheduled_tasks, "release_schedule_claim", release)
    monkeypatch.setattr(
        scheduled_tasks, "SessionLocal", lambda: SimpleNamespace(close=lambda: None)
    )
    collect = AsyncMock(
        return_value={
            "status": "success",
            "announcement_count": 5,
            "license_limit_count": 0,
            "participation_region_count": 0,
            "total_records": 5,
        }
    )
    monkeypatch.setattr(scheduled_tasks, "collect_bids", collect)
    sync = MagicMock(return_value={"announcements": 5, "results": 0})
    monkeypatch.setattr("src.app.services.search_index.sync_search_index", sync)
    return {"collect": collect, "sync": sync, "release": release}


def _patch_pending_count(
    monkeypatch: pytest.MonkeyPatch, value: Any = None, **kwargs: Any
) -> MagicMock:
    count = MagicMock(return_value=value, **kwargs)
    monkeypatch.setattr(scheduled_tasks, "_count_pending_core4_candidates", count, raising=False)
    return count


def _fake_redis() -> tuple[SimpleNamespace, AsyncMock, list[str]]:
    names: list[str] = []

    async def _enqueue(job_name: str, *_args: Any, **kwargs: Any) -> SimpleNamespace:
        names.append(job_name)
        return SimpleNamespace(job_id=kwargs.get("_job_id") or f"{job_name}-job-1")

    enqueue = AsyncMock(side_effect=_enqueue)
    return SimpleNamespace(enqueue_job=enqueue), enqueue, names


@pytest.mark.asyncio
async def test_intraday_collect_enqueues_judge_when_pending_candidates_exist(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """(a) 새 후보가 있으면 수집 성공 뒤 judge_daily_task 를 큐에 넣습니다."""
    _patch_intraday(monkeypatch)
    count = _patch_pending_count(monkeypatch, 2)
    redis, enqueue, names = _fake_redis()
    ctx = {"redis": redis}

    outcome = await scheduled_tasks.intraday_collect_task(ctx)

    assert outcome["status"] == "success"
    judge = outcome.get("judge_daily")
    assert isinstance(judge, dict)
    assert judge["status"] == "enqueued"
    assert judge["pending"] == 2
    assert judge["job_id"] == "judge_after_intraday:2026122112"
    count.assert_called_once()
    assert names.count("judge_daily_task") == 1
    judge_calls = [
        call for call in enqueue.await_args_list if call.args and call.args[0] == "judge_daily_task"
    ]
    assert len(judge_calls) == 1
    assert judge_calls[0].kwargs == {"_job_id": "judge_after_intraday:2026122112"}


@pytest.mark.asyncio
async def test_intraday_collect_skips_judge_when_zero_candidates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """(b) 새 후보가 0건이면 판정을 큐에 넣지 않습니다."""
    _patch_intraday(monkeypatch)
    _patch_pending_count(monkeypatch, 0)
    redis, _enqueue, names = _fake_redis()

    outcome = await scheduled_tasks.intraday_collect_task({"redis": redis})

    assert outcome["status"] == "success"
    judge = outcome.get("judge_daily")
    assert isinstance(judge, dict)
    assert judge["status"] == "skipped"
    assert judge["reason"] == "no_pending_candidates"
    assert judge["pending"] == 0
    assert "judge_daily_task" not in names


@pytest.mark.asyncio
async def test_intraday_collect_disabled_flag_does_not_count_or_enqueue(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """(c) 트리거 플래그가 꺼져 있으면 후보 계수도 큐 적재도 하지 않습니다."""
    _patch_intraday(monkeypatch)
    monkeypatch.setenv("JUDGE_AFTER_INTRADAY_COLLECT_ENABLED", "0")
    count = _patch_pending_count(monkeypatch, 3)
    redis, _enqueue, names = _fake_redis()

    outcome = await scheduled_tasks.intraday_collect_task({"redis": redis})

    assert outcome["status"] == "success"
    judge = outcome.get("judge_daily")
    assert isinstance(judge, dict)
    assert judge["status"] == "skipped"
    assert judge["reason"] == "disabled"
    count.assert_not_called()
    assert "judge_daily_task" not in names


@pytest.mark.asyncio
async def test_count_failure_does_not_change_collect_status(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """(d) 후보 계수 예외는 수집 성공 판정과 소요 키를 바꾸지 않습니다."""
    _patch_intraday(monkeypatch)
    _patch_pending_count(monkeypatch, side_effect=RuntimeError("데이터베이스 연결 끊김"))
    redis, _enqueue, names = _fake_redis()

    outcome = await scheduled_tasks.intraday_collect_task({"redis": redis})

    assert outcome["status"] == "success"
    assert outcome["collect_seconds"] >= 0.0
    assert outcome["sync_seconds"] >= 0.0
    judge = outcome.get("judge_daily")
    assert isinstance(judge, dict)
    assert judge["status"] == "failed"
    assert judge["reason"] == "count_failed"
    assert "judge_daily_task" not in names


@pytest.mark.asyncio
async def test_enqueue_failure_does_not_change_collect_status(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """(d) 큐 적재 예외도 수집 성공 판정을 바꾸지 않습니다."""
    _patch_intraday(monkeypatch)
    _patch_pending_count(monkeypatch, 1)
    redis, enqueue, _names = _fake_redis()
    enqueue.side_effect = RuntimeError("redis 연결 없음")

    outcome = await scheduled_tasks.intraday_collect_task({"redis": redis})

    assert outcome["status"] == "success"
    judge = outcome.get("judge_daily")
    assert isinstance(judge, dict)
    assert judge["status"] == "failed"
    assert judge["reason"] == "enqueue_failed"


@pytest.mark.asyncio
async def test_missing_arq_redis_skips_enqueue(monkeypatch: pytest.MonkeyPatch) -> None:
    """(d) Arq Redis 연결이 없으면 큐 적재를 건너뛰고 수집은 성공으로 끝납니다."""
    _patch_intraday(monkeypatch)
    _patch_pending_count(monkeypatch, 1)

    outcome = await scheduled_tasks.intraday_collect_task({})

    assert outcome["status"] == "success"
    judge = outcome.get("judge_daily")
    assert isinstance(judge, dict)
    assert judge["status"] == "skipped"
    assert judge["reason"] == "no_arq_redis"


@pytest.mark.asyncio
async def test_judge_daily_task_reuses_existing_claim_and_skips_when_running(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """(e) 이어 실행도 기존 claim 잠금을 그대로 써서 이미 돌고 있으면 건너뜁니다."""
    module = _load_module("src.tasks.judge_daily_task")
    task = _symbol(module, "judge_daily_task")
    claim_key = _symbol(module, "JUDGE_DAILY_CLAIM_KEY")
    acquire = MagicMock(
        return_value=SimpleNamespace(
            status=ScheduleClaimStatus.ALREADY_CLAIMED,
            acquired=False,
            token=None,
        )
    )
    monkeypatch.setattr(module, "_acquire_judge_daily_claim", acquire)
    monkeypatch.setenv("JUDGE_DAILY_ENABLED", "1")

    outcome = await task({})

    assert outcome["status"] == "skipped"
    assert outcome["reason"] == "already_running"
    assert claim_key == "bidbox:schedule:judge_daily_claim"
    assert _symbol(module, "JUDGE_DAILY_JOB_NAME") == "judge_daily_task"


def test_daily_cron_and_judge_function_registration_are_unchanged() -> None:
    """(e) 주기 실행 두 슬롯과 워커 함수 등록, JUDGE_DAILY_ENABLED 중단은 그대로입니다."""
    module = _load_module("src.tasks.judge_daily_task")
    _symbol(module, "JUDGE_DAILY_JOB_NAME")

    cron_utc = _symbol(module, "JUDGE_DAILY_CRON_UTC")
    assert cron_utc == ((18, 30), (12, 40))

    jobs = [
        job
        for job in worker.WorkerSettings.cron_jobs
        if getattr(job.coroutine, "__name__", "") == "judge_daily_task"
    ]
    assert len(jobs) == 2
    registered_targets = [getattr(fn, "coroutine", fn) for fn in worker.WorkerSettings.functions]
    assert module.judge_daily_task in registered_targets

    monkeypatch_env = pytest.MonkeyPatch()
    try:
        monkeypatch_env.setenv("JUDGE_DAILY_ENABLED", "0")
        enabled = _symbol(module, "_judge_daily_enabled")
        assert enabled() is False
    finally:
        monkeypatch_env.undo()


def _add_notice(
    session: Any,
    bid_no: str,
    *,
    order: str = "000",
    title: str = "사무실 청소용역",
    dt: datetime = datetime(2026, 12, 20, 1),
    kind: str = "공고",
    mthd_cd: str = "낙030001",
    mthd_nm: str = "적격심사",
    category: str = "Servc",
    with_url: bool = True,
    license_name: str | None = None,
) -> None:
    raw: dict[str, Any] = {"sucsfbidMthdCd": mthd_cd, "sucsfbidMthdNm": mthd_nm}
    if with_url:
        raw["ntceSpecDocUrl1"] = f"https://example.test/{bid_no}-{order}.pdf"
    session.add(
        BidAnnouncement(
            bid_ntce_no=bid_no,
            bid_ntce_ord=order,
            bid_ntce_nm=title,
            bid_ntce_dt=dt,
            ntce_kind_nm=kind,
            category=category,
            raw_data=raw,
        )
    )
    if license_name is not None:
        session.add(
            BidAnnouncementLicenseLimit(
                bid_ntce_no=bid_no,
                bid_ntce_ord=order,
                lmt_grp_no="1",
                lmt_sno="1",
                lcns_lmt_nm=license_name,
            )
        )
    session.flush()


def test_judge_after_intraday_job_id_is_deterministic_per_kst_hour() -> None:
    """(g) 결정적 잡 ID 는 KST 날짜와 시로 만들어져 같은 시간대 하나로 묶입니다."""
    job_id = _symbol(scheduled_tasks, "_judge_after_intraday_job_id")

    assert job_id(datetime(2026, 12, 21, 3, 0, 0)) == "judge_after_intraday:2026122112"
    assert job_id(datetime(2026, 12, 21, 15, 30, 0)) == "judge_after_intraday:2026122200"


@pytest.mark.asyncio
async def test_duplicate_enqueue_in_same_kst_hour_is_skipped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """(g) 같은 시간대 Arq 가 중복 적재를 거부하면 건너뜀으로 남깁니다."""
    _patch_intraday(monkeypatch)
    _patch_pending_count(monkeypatch, 1)
    redis, enqueue, _names = _fake_redis()
    enqueue.side_effect = None
    enqueue.return_value = None

    outcome = await scheduled_tasks.intraday_collect_task({"redis": redis})

    assert outcome["status"] == "success"
    judge = outcome.get("judge_daily")
    assert isinstance(judge, dict)
    assert judge["status"] == "skipped"
    assert judge["reason"] == "duplicate_job_id"
    assert judge["job_id"] == "judge_after_intraday:2026122112"
    judge_calls = [
        call for call in enqueue.await_args_list if call.args and call.args[0] == "judge_daily_task"
    ]
    assert len(judge_calls) == 1
    assert judge_calls[0].kwargs == {"_job_id": "judge_after_intraday:2026122112"}


def test_enqueued_judge_daily_job_uses_cron_timeout_in_arq_worker() -> None:
    """(g) 낮 수집 뒤 큐에 넣은 판정 잡도 Arq 워커에서 3600초 상한을 씁니다."""
    from arq.worker import Worker

    module = _load_module("src.tasks.judge_daily_task")
    timeout = _symbol(module, "JUDGE_DAILY_JOB_TIMEOUT_SECONDS")
    job_name = _symbol(module, "JUDGE_DAILY_JOB_NAME")
    registered = Worker(
        functions=worker.WorkerSettings.functions,
        cron_jobs=worker.WorkerSettings.cron_jobs,
        job_timeout=worker.WorkerSettings.job_timeout,
        handle_signals=False,
    )

    function = registered.functions[job_name]
    effective = registered.job_timeout_s if function.timeout_s is None else function.timeout_s
    assert timeout == 3600
    assert registered.job_timeout_s == 1800
    assert effective == timeout


def test_count_pending_core4_candidates_only_counts_unjudged_in_window(isolated_db) -> None:
    """(f) 계수는 최근 판정 창의 현 규칙 버전 미판정 4개 업종 후보만 셉니다."""
    module = _load_module("src.tasks.judge_daily_task")
    count = _symbol(module, "count_pending_core4_candidates")
    rule_version = _symbol(_load_module("src.app.services.method_reclass_rules"), "RULE_VERSION")
    now = datetime(2026, 12, 21, 3, 0)

    _add_notice(isolated_db, "20261220-001", title="사무실 청소용역")
    _add_notice(isolated_db, "20261220-002", title="경비 용역")
    _add_notice(isolated_db, "20261220-003", title="시설관리 용역")
    _add_notice(
        isolated_db,
        "20261217-004",
        title="파견 용역",
        dt=datetime(2026, 12, 17, 1),
    )
    isolated_db.add(
        NoticeMethodReclassification(
            bid_ntce_no="20261220-002",
            bid_ntce_ord="000",
            category="Servc",
            verdict="undetermined",
            rule_version=rule_version,
            judged_at=now,
        )
    )
    isolated_db.flush()

    counts = count(isolated_db, now=now)

    assert counts["candidates"] == 2
    assert counts["judged"] == 1
    assert counts["pending"] == 1
