"""재학습 최소 가용 메모리 기본값 5000MB 계약 시험.

설정 기본값, .env.example, 두 compose 기본값이 모두 5000 으로 같은지와
기본 설정에서 4,999MB 는 건너뛰고 5,000MB 는 진행하는지, 문서에 실측값·여유·한계가
적혀 있는지 확인합니다.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pandas as pd
import pytest
import yaml
from sqlalchemy import select

ROOT = Path(__file__).resolve().parents[1]
KEY = "ML_RETRAIN_MIN_AVAILABLE_MEMORY_MB"
EXPECTED_DEFAULT = 5000


@pytest.fixture
def fresh_db(monkeypatch: pytest.MonkeyPatch):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import StaticPool

    from src.app.core.db import Base
    from src.app.models.bids import BidResult
    from src.app.models.predictions import RetrainLog
    from src.tasks import retrain_task, scheduled_tasks

    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(
        engine,
        tables=[BidResult.__table__, RetrainLog.__table__],
    )
    factory = sessionmaker(bind=engine, autocommit=False, autoflush=False, expire_on_commit=False)
    monkeypatch.setattr(retrain_task, "SessionLocal", factory)
    monkeypatch.setattr(scheduled_tasks, "SessionLocal", factory)
    yield factory
    engine.dispose()


def _write_meminfo(tmp_path: Path, available_kb: int) -> str:
    path = tmp_path / "meminfo"
    path.write_text(
        f"MemTotal:       16384000 kB\nMemFree:          200000 kB\n"
        f"MemAvailable:   {available_kb} kB\n",
        encoding="utf-8",
    )
    return str(path)


def _patch_pipeline(monkeypatch: pytest.MonkeyPatch, build: MagicMock) -> AsyncMock:
    from src.tasks import retrain_task

    notify = AsyncMock()
    monkeypatch.setattr(retrain_task, "_build_training_dataset_thread", build)
    monkeypatch.setattr(retrain_task, "notify_retrain_skipped_low_memory", notify, raising=False)
    monkeypatch.setattr(
        retrain_task, "notify_retrain_skipped_stale_data", AsyncMock(), raising=False
    )
    monkeypatch.setattr(retrain_task, "notify_empty_training_data", AsyncMock(), raising=False)
    monkeypatch.setattr(retrain_task, "notify_task_failure", AsyncMock(), raising=False)
    return notify


def _env_example_value() -> int:
    text = (ROOT / ".env.example").read_text(encoding="utf-8")
    match = re.search(rf"^{KEY}=(\d+)\s*$", text, flags=re.MULTILINE)
    assert match is not None, f".env.example 에서 {KEY} 값을 찾지 못했습니다"
    return int(match.group(1))


def _worker_compose_default(compose_name: str) -> int:
    compose = yaml.safe_load((ROOT / compose_name).read_text(encoding="utf-8"))
    entries = compose["services"]["worker"]["environment"]
    environment = dict(item.split("=", 1) for item in entries if "=" in item)
    expression = environment.get(KEY)
    assert expression is not None, f"{compose_name} worker 에 {KEY} 전달이 없습니다"
    match = re.fullmatch(r"\$\{" + re.escape(KEY) + r":-([^}]*)\}", expression)
    assert match is not None, f"{KEY} 전달식이 기본값을 가진 형태가 아닙니다: {expression}"
    return int(match.group(1))


def test_retrain_min_memory_defaults_match_5000() -> None:
    from src.app.core.config import Settings

    code_default = Settings.model_fields[KEY].default
    env_example = _env_example_value()
    compose_dev = _worker_compose_default("docker-compose.yml")
    compose_prod = _worker_compose_default("docker-compose.prod.yml")

    values = {
        "config": code_default,
        ".env.example": env_example,
        "docker-compose.yml": compose_dev,
        "docker-compose.prod.yml": compose_prod,
    }
    assert values == {
        "config": EXPECTED_DEFAULT,
        ".env.example": EXPECTED_DEFAULT,
        "docker-compose.yml": EXPECTED_DEFAULT,
        "docker-compose.prod.yml": EXPECTED_DEFAULT,
    }, f"기본값이 서로 다르거나 5000 이 아닙니다: {values}"


@pytest.mark.asyncio
async def test_default_setting_skips_4999_and_proceeds_at_5000(
    fresh_db: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.app.core.config import settings
    from src.app.models.predictions import RetrainLog
    from src.tasks import retrain_task

    assert settings.ML_RETRAIN_MIN_AVAILABLE_MEMORY_MB == EXPECTED_DEFAULT

    monkeypatch.setattr(
        retrain_task,
        "PROC_MEMINFO_PATH",
        _write_meminfo(tmp_path, 4999 * 1024),
        raising=False,
    )
    build_low = MagicMock(return_value=pd.DataFrame())
    notify_low = _patch_pipeline(monkeypatch, build_low)

    skipped = await retrain_task.run_retrain_pipeline_task(
        {}, trigger_source="weekly_schedule", category_code="Servc"
    )

    assert skipped["status"] == "skipped"
    assert skipped["reason"] == "insufficient_memory"
    assert skipped["available_memory_mb"] == 4999
    assert skipped["required_memory_mb"] == EXPECTED_DEFAULT
    build_low.assert_not_called()
    notify_low.assert_awaited_once()

    session = fresh_db()
    try:
        logs = list(session.execute(select(RetrainLog)).scalars().all())
    finally:
        session.close()
    assert len(logs) == 1
    assert logs[0].status == "skipped_memory"
    assert logs[0].metrics_summary["required_memory_mb"] == EXPECTED_DEFAULT

    monkeypatch.setattr(
        retrain_task,
        "PROC_MEMINFO_PATH",
        _write_meminfo(tmp_path, EXPECTED_DEFAULT * 1024),
        raising=False,
    )
    build_exact = MagicMock(return_value=pd.DataFrame())
    notify_exact = _patch_pipeline(monkeypatch, build_exact)

    proceeded = await retrain_task.run_retrain_pipeline_task(
        {}, trigger_source="weekly_schedule", category_code="Servc"
    )

    assert proceeded["status"] == "skipped"
    assert proceeded["reason"] == "no_training_data"
    build_exact.assert_called_once()
    notify_exact.assert_not_awaited()


def test_retrain_memory_docs_record_measurements_margin_and_limits() -> None:
    analysis = (ROOT / "docs" / "analysis" / "retrain_memory_peak_20261224.md").read_text(
        encoding="utf-8"
    )
    env_doc = (ROOT / "docs" / "ops" / "environment_variables.md").read_text(encoding="utf-8")
    weekly_doc = (ROOT / "docs" / "ops" / "weekly_retrain_verification.md").read_text(
        encoding="utf-8"
    )

    compact_analysis = analysis.replace(",", "")
    for token in ("3039", "3664", "5000", "여유", "한계", "따로", "한 번"):
        assert token in compact_analysis, f"분석 문서에 {token} 근거가 없습니다"

    for name, doc in (
        ("environment_variables.md", env_doc),
        ("weekly_retrain_verification.md", weekly_doc),
    ):
        compact_doc = doc.replace(",", "")
        assert "5000" in compact_doc, f"{name} 에 5000 기본값이 없습니다"
        assert "7000" not in compact_doc, f"{name} 에 이전 7000 기본값이 남아 있습니다"
