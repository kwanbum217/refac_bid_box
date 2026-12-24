"""
tests/test_basis_amounts_20261223.py

용역 기초금액·예비가격 범위 수집·저장·조회와 소급 스크립트·예약 작업 계약 검증.

외부 API·운영 DB·Redis·Docker 를 쓰지 않습니다. 새 모듈은 시험 함수 안에서
경로 존재를 먼저 단언한 뒤 import 하므로 기준 코드에서는 수집 오류가 아니라
단언 실패로 드러납니다.
"""

from __future__ import annotations

import asyncio
import importlib
import importlib.util
import sys
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from src.app.core.timeutil import utcnow

PROJECT_ROOT = Path(__file__).resolve().parents[1]
MODEL_PATH = PROJECT_ROOT / "src" / "app" / "models" / "basis_amounts.py"
SERVICE_PATH = PROJECT_ROOT / "src" / "app" / "services" / "basis_amounts.py"
TASK_PATH = PROJECT_ROOT / "src" / "tasks" / "basis_amount_task.py"
SCRIPT_PATH = PROJECT_ROOT / "scripts" / "backfill_basis_amounts.py"
MIGRATION_PATH = PROJECT_ROOT / "migrations" / "versions" / "a2b3c4d5e6f7_add_bid_basis_amounts.py"


def _load_service() -> Any:
    assert SERVICE_PATH.is_file(), "src/app/services/basis_amounts.py 가 없습니다"
    return importlib.import_module("src.app.services.basis_amounts")


def _load_model() -> Any:
    assert MODEL_PATH.is_file(), "src/app/models/basis_amounts.py 가 없습니다"
    return importlib.import_module("src.app.models.basis_amounts")


def _load_task() -> Any:
    assert TASK_PATH.is_file(), "src/tasks/basis_amount_task.py 가 없습니다"
    return importlib.import_module("src.tasks.basis_amount_task")


def _load_script() -> Any:
    assert SCRIPT_PATH.is_file(), "scripts/backfill_basis_amounts.py 가 없습니다"
    spec = importlib.util.spec_from_file_location("backfill_basis_amounts_test", SCRIPT_PATH)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _load_migration() -> Any:
    assert MIGRATION_PATH.is_file(), "기초금액 마이그레이션 파일이 없습니다"
    spec = importlib.util.spec_from_file_location("migration_a2b3c4d5e6f7_test", MIGRATION_PATH)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _payload(
    items: list[dict[str, Any]],
    *,
    total_count: int | None = None,
    result_code: str = "00",
    result_msg: str = "OK",
) -> dict[str, Any]:
    return {
        "response": {
            "header": {"resultCode": result_code, "resultMsg": result_msg},
            "body": {
                "totalCount": len(items) if total_count is None else total_count,
                "items": {"item": items},
            },
        }
    }


def _item(
    no: str = "R26BK01506722",
    *,
    ord_value: str = "00",
    amount: str = "123,000,000",
    open_dt: str = "2026-12-20 10:00:00",
    begin_rate: str = "-3",
    end_rate: str = "+3",
) -> dict[str, Any]:
    return {
        "bidNtceNo": no,
        "bidNtceOrd": ord_value,
        "bidClsfcNo": "0",
        "bidNtceNm": "용역 시험 공고",
        "bssamt": amount,
        "bssamtOpenDt": open_dt,
        "rsrvtnPrceRngBgnRate": begin_rate,
        "rsrvtnPrceRngEndRate": end_rate,
        "inptDt": "2026-12-20 10:05:00",
    }


class _FakeResponse:
    def __init__(self, payload: dict[str, Any]) -> None:
        self._payload = payload

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict[str, Any]:
        return self._payload


class _FakeClient:
    def __init__(self, responder: Any) -> None:
        self._responder = responder
        self.calls: list[dict[str, Any]] = []

    async def get(self, url: str, params: dict[str, Any], timeout: int) -> _FakeResponse:
        self.calls.append({"url": url, "params": dict(params), "timeout": timeout})
        return _FakeResponse(self._responder(dict(params)))


def _make_session() -> tuple[Any, Session, Any]:
    model_module = _load_model()
    engine = create_engine("sqlite:///:memory:")
    model_module.BidBasisAmount.__table__.create(engine)
    return model_module, Session(engine), engine


def test_migration_contract_and_downgrade_drops_only_new_table() -> None:
    migration = _load_migration()
    model_module = _load_model()
    model = model_module.BidBasisAmount

    assert migration.revision == "a2b3c4d5e6f7"
    assert migration.down_revision == "f1a2b3c4d5e6"

    created: dict[str, Any] = {}
    indexes: list[tuple[str, str, tuple[str, ...]]] = []
    dropped: list[str] = []

    def fake_create_table(name: str, *columns: Any, **options: Any) -> None:
        created["name"] = name
        created["columns"] = [c for c in columns if isinstance(c, sa.Column)]
        created["options"] = options

    fake_op = SimpleNamespace(
        create_table=fake_create_table,
        create_index=lambda name, table, cols, **kw: indexes.append((name, table, tuple(cols))),
        drop_table=lambda name: dropped.append(name),
        get_bind=lambda: None,
        get_context=lambda: SimpleNamespace(as_sql=False),
    )
    migration.op = fake_op
    migration._existing_tables = lambda: set()
    migration.upgrade()

    assert created["name"] == "bid_basis_amounts"
    assert created["options"]["mysql_charset"] == "utf8mb4"
    assert created["options"]["mysql_collate"] == "utf8mb4_unicode_ci"
    assert [c.name for c in created["columns"]] == list(model.__table__.columns.keys())
    assert indexes == [
        (
            "ix_bid_basis_amounts_open_dt",
            "bid_basis_amounts",
            ("bssamt_open_dt",),
        ),
        (
            "ix_bid_basis_amounts_category_collected",
            "bid_basis_amounts",
            ("category", "collected_at"),
        ),
    ]

    unique = {
        constraint.name: tuple(column.name for column in constraint.columns)
        for constraint in model.__table__.constraints
        if constraint.name
    }
    assert unique["uq_bid_basis_amounts"] == ("bid_ntce_no", "bid_ntce_ord", "category")

    migration._existing_tables = lambda: {"bid_basis_amounts"}
    migration.downgrade()
    assert dropped == ["bid_basis_amounts"]


def test_mapper_parses_amount_dates_rates_and_blank_as_none() -> None:
    service = _load_service()
    service_name = "Servc"

    row = service.map_basis_amount_item(_item(), category=service_name)

    assert row["bid_ntce_no"] == "R26BK01506722"
    assert row["bid_ntce_ord"] == "000"
    assert row["category"] == service_name
    assert row["bssamt"] == 123_000_000
    assert row["bssamt_open_dt"] == datetime(2026, 12, 20, 10, 0, 0)
    assert row["rsrvtn_prce_rng_bgn_rate"] == Decimal("-3")
    assert row["rsrvtn_prce_rng_end_rate"] == Decimal("3")

    blank = service.map_basis_amount_item(
        _item(amount="   ", begin_rate=" ", end_rate=""),
        category=service_name,
    )
    assert blank["bssamt"] is None
    assert blank["rsrvtn_prce_rng_bgn_rate"] is None
    assert blank["rsrvtn_prce_rng_end_rate"] is None


def test_payload_rejects_response_error_and_masks_service_key() -> None:
    service = _load_service()
    dummy_key = "x" * 16
    gateway_error = {
        "nkoneps.com.response.ResponseError": {
            "header": {
                "resultCode": "30",
                "resultMsg": f"등록되지 않은 키 serviceKey={dummy_key}",
            }
        }
    }
    with pytest.raises(service.BasisAmountResponseError) as exc_info:
        service.parse_basis_amount_payload(gateway_error)

    assert "30" in str(exc_info.value)
    assert dummy_key not in str(exc_info.value)
    assert "***" in str(exc_info.value)

    with pytest.raises(service.BasisAmountResponseError):
        service.parse_basis_amount_payload(
            _payload([], result_code="07", result_msg="입력범위값 초과")
        )


def test_collect_rejects_total_count_mismatch_and_response_error() -> None:
    service = _load_service()
    service.get_service_key = lambda: "x" * 16

    async def run_mismatch() -> None:
        client = _FakeClient(lambda params: _payload([_item()], total_count=3))
        await service.collect_basis_amounts("2026-12-01", "2026-12-02", client=client)

    with pytest.raises(service.BasisAmountCountMismatchError) as exc_info:
        asyncio.run(run_mismatch())
    assert exc_info.value.expected == 3
    assert exc_info.value.received == 1

    async def run_error() -> list[list[dict[str, Any]]]:
        saved: list[list[dict[str, Any]]] = []
        error_payload = {
            "nkoneps.com.response.ResponseError": {
                "resultCode": "30",
                "resultMsg": f"잘못된 요청 serviceKey={'x' * 16}",
            }
        }
        client = _FakeClient(lambda params: error_payload)
        await service.collect_basis_amounts("2026-12-01", "2026-12-02", saved.append, client=client)
        return saved

    with pytest.raises(service.BasisAmountResponseError) as exc_info:
        asyncio.run(run_error())
    assert "x" * 16 not in str(exc_info.value)


def test_collect_splits_windows_at_most_seven_days_and_pages() -> None:
    service = _load_service()
    service.get_service_key = lambda: "TEST_KEY"

    windows = service.split_basis_amount_windows("2026-01-01", "2026-01-14")
    assert windows == [
        ("202601010000", "202601072359"),
        ("202601080000", "202601142359"),
    ]
    with pytest.raises(ValueError):
        service.split_basis_amount_windows("2026-01-14", "2026-01-01")

    def responder(params: dict[str, Any]) -> dict[str, Any]:
        if params["pageNo"] == 1:
            return _payload(
                [_item(no="R-A")],
                total_count=2,
            )
        return _payload([_item(no="R-B")], total_count=2)

    saved: list[dict[str, Any]] = []

    async def run() -> None:
        client = _FakeClient(responder)
        result = await service.collect_basis_amounts(
            "2026-01-01",
            "2026-01-02",
            lambda rows: saved.extend(rows),
            num_of_rows=1,
            client=client,
        )
        assert result.fetched == 2
        assert result.windows == 1
        assert len(client.calls) == 2
        assert service.BASIS_AMOUNT_MAX_CONCURRENT <= 2
        first_params = client.calls[0]["params"]
        assert first_params["inqryDiv"] == "1"
        assert first_params["inqryBgnDt"] == "202601010000"
        assert first_params["inqryEndDt"] == "202601022359"
        assert first_params["type"] == "json"

    asyncio.run(run())
    assert [row["bid_ntce_no"] for row in saved] == ["R-A", "R-B"]


def test_upsert_is_idempotent_and_only_newer_open_dt_updates() -> None:
    service = _load_service()
    model_module, session, engine = _make_session()
    try:
        newer_row = service.map_basis_amount_item(_item(amount="1000000"))
        first = service.upsert_basis_amounts(session, [newer_row])
        session.commit()
        assert first.inserted == 1
        assert first.updated == 0

        again = service.upsert_basis_amounts(session, [newer_row])
        session.commit()
        assert again.inserted == 0
        assert again.updated == 0
        assert again.unchanged == 1

        blank_row = service.map_basis_amount_item(_item(amount="", open_dt="2026-12-25 10:00:00"))
        blank = service.upsert_basis_amounts(session, [blank_row])
        session.commit()
        assert blank.blank == 1

        older_row = service.map_basis_amount_item(
            _item(amount="2000000", open_dt="2026-12-19 10:00:00")
        )
        older = service.upsert_basis_amounts(session, [older_row])
        session.commit()
        assert older.stale == 1

        corrected_row = service.map_basis_amount_item(
            _item(
                amount="1500000",
                open_dt="2026-12-21 10:00:00",
                begin_rate="-5",
                end_rate="+5",
            )
        )
        corrected = service.upsert_basis_amounts(session, [corrected_row])
        session.commit()
        assert corrected.updated == 1

        rows = session.scalars(select(model_module.BidBasisAmount)).all()
        assert len(rows) == 1
        assert rows[0].bssamt == 1_500_000
        assert rows[0].bssamt_open_dt == datetime(2026, 12, 21, 10, 0, 0)
        assert rows[0].rsrvtn_prce_rng_bgn_rate == Decimal("-5")
        assert rows[0].rsrvtn_prce_rng_end_rate == Decimal("5")
    finally:
        session.close()
        engine.dispose()


def test_query_functions_return_none_when_table_missing_or_value_missing() -> None:
    service = _load_service()
    model_module = _load_model()
    engine = create_engine("sqlite:///:memory:")
    session = Session(engine)
    try:
        assert service.get_basis_amount(session, "R-MISSING") is None
        batch_missing = service.get_basis_amounts(session, [("R-MISSING", "000")])
        assert batch_missing == {("R-MISSING", "000"): None}

        model_module.BidBasisAmount.__table__.create(engine)
        row = service.map_basis_amount_item(_item(no="R-OK"))
        service.upsert_basis_amounts(session, [row])
        session.commit()

        found = service.get_basis_amount(session, "R-OK", "00")
        assert found is not None
        assert found.bssamt == 123_000_000
        assert found.bssamt_open_dt == datetime(2026, 12, 20, 10, 0, 0)
        assert found.rsrvtn_prce_rng_bgn_rate == Decimal("-3")
        assert found["rsrvtn_prce_rng_end_rate"] == Decimal("3")
        assert service.get_basis_amount(session, "R-NONE") is None

        batch = service.get_basis_amounts(session, [("R-OK", "00"), ("R-NONE", "000")])
        assert batch[("R-OK", "000")] is not None
        assert batch[("R-OK", "000")].bssamt == 123_000_000
        assert batch[("R-NONE", "000")] is None
    finally:
        session.close()
        engine.dispose()


def test_backfill_dry_run_and_apply_use_fixed_rows(monkeypatch: pytest.MonkeyPatch) -> None:
    script = _load_script()
    service = _load_service()
    model_module = _load_model()
    engine = create_engine("sqlite:///:memory:")
    model_module.BidBasisAmount.__table__.create(engine)
    session = Session(engine)

    def factory() -> Session:
        return session

    rows = [
        service.map_basis_amount_item(_item(no="R-APPLY")),
        service.map_basis_amount_item(_item(no="R-BLANK", amount="")),
    ]

    async def fake_collect(start: str, end: str, sink: Any = None, **kwargs: Any) -> Any:
        del start, end, kwargs
        assert sink is not None
        sink(rows)
        return service.BasisAmountCollectionResult(fetched=len(rows), windows=1)

    monkeypatch.setattr(script, "collect_basis_amounts", fake_collect)

    def fail_session_factory() -> Session:
        raise AssertionError("예행은 DB 세션을 열면 안 됩니다")

    monkeypatch.setattr(script, "SessionLocal", fail_session_factory)
    dry = asyncio.run(script.run_backfill("2026-12-01", "2026-12-02", apply=False))
    assert dry.fetched == 2
    assert dry.blank == 1
    assert dry.inserted == 0
    assert dry.updated == 0

    monkeypatch.setattr(script, "SessionLocal", factory)
    try:
        applied = asyncio.run(script.run_backfill("2026-12-01", "2026-12-02", apply=True))
        assert applied.fetched == 2
        assert applied.blank == 1
        assert applied.inserted == 1
        applied_again = asyncio.run(script.run_backfill("2026-12-01", "2026-12-02", apply=True))
        assert applied_again.inserted == 0
        assert applied_again.updated == 0
        assert applied_again.unchanged == 1
    finally:
        session.close()
        engine.dispose()

    output = script.format_summary(applied)
    assert "수집=2" in output
    assert "저장=1" in output
    assert "갱신=0" in output
    assert "공란=1" in output


def test_scheduled_tasks_are_registered_and_failures_are_not_success(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    task = _load_task()
    from src.tasks import worker as worker_module
    from src.tasks.scheduled_tasks import ScheduleClaimStatus

    cron_by_name = {job.name: job for job in worker_module.WorkerSettings.cron_jobs}
    assert "cron:basis_amount_hourly_task" in cron_by_name
    assert "cron:basis_amount_daily_task" in cron_by_name
    assert task.BASIS_AMOUNT_HOURLY_LOOKBACK_DAYS == 2
    assert task.BASIS_AMOUNT_DAILY_LOOKBACK_DAYS == 7
    assert task.BASIS_AMOUNT_HOURLY_CRON_MINUTE not in {0, 5, 10, 30, 40, 50}
    assert task.BASIS_AMOUNT_DAILY_CRON_MINUTE not in {0, 5, 10, 30, 40, 50}

    claim = SimpleNamespace(
        status=ScheduleClaimStatus.ACQUIRED,
        acquired=True,
        token="token-1",
    )
    monkeypatch.setattr(task, "_acquire_basis_amount_claim", lambda name: claim)
    released: list[tuple[str, str]] = []
    monkeypatch.setattr(
        task,
        "release_schedule_claim",
        lambda key, token: released.append((key, token)),
    )

    service = _load_service()

    async def failing_collect(*args: Any, **kwargs: Any) -> Any:
        del args, kwargs
        raise service.BasisAmountResponseError("30", f"serviceKey={'x' * 16}")

    monkeypatch.setattr(task, "collect_basis_amounts", failing_collect)

    result = asyncio.run(task._run_basis_amount_task("basis_amount_hourly", 2))
    assert result["status"] == "failed"
    assert "x" * 16 not in str(result)
    assert released == [(task.BASIS_AMOUNT_CLAIM_KEY, "token-1")]

    skipped_claim = SimpleNamespace(
        status=ScheduleClaimStatus.ALREADY_CLAIMED,
        acquired=False,
        token=None,
    )
    monkeypatch.setattr(task, "_acquire_basis_amount_claim", lambda name: skipped_claim)
    skipped = asyncio.run(task._run_basis_amount_task("basis_amount_daily", 7))
    assert skipped["status"] == "skipped"

    now = utcnow()
    start_2, end_2 = task.basis_amount_window_dates(2, now)
    assert start_2 <= end_2
    assert len(start_2) == 8
    assert len(end_2) == 8


def test_collect_dedupes_overlap_before_count_mismatch() -> None:
    service = _load_service()
    service.get_service_key = lambda: "x" * 16

    def respond(params: dict[str, Any]) -> dict[str, Any]:
        if int(params.get("pageNo", 1)) == 1:
            return _payload([_item()], total_count=2)
        return _payload([_item(), _item(no="R26BK01506723")], total_count=2)

    saved: list[dict[str, Any]] = []

    async def run() -> Any:
        client = _FakeClient(respond)
        return await service.collect_basis_amounts(
            "2026-12-01",
            "2026-12-02",
            lambda rows: saved.extend(rows),
            num_of_rows=1,
            client=client,
        )

    try:
        result = asyncio.run(run())
    except Exception as exc:
        pytest.fail(f"중복만 있는 응답을 실패로 처리했습니다: {exc}")
    assert result.fetched == 2
    assert len(saved) == 2
