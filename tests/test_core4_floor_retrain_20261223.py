"""코어4 하한율 초과분 모델 정기 재학습과 자동 교체 검증."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any


def _meta(version: str, cutoff: str) -> dict[str, Any]:
    return {
        "model_name": "servc_core4_floor_v1",
        "version": version,
        "type": "floor_excess_joblib",
        "model_file": "model.bin",
        "training_cutoff": cutoff,
        "training_rows": 10,
    }


def _write_generation(slot: Path, version: str, cutoff: str) -> Path:
    gen = slot / "generations" / version
    gen.mkdir(parents=True, exist_ok=True)
    (gen / "model.bin").write_bytes(b"fake-model")
    (gen / "metadata.json").write_text(
        json.dumps(_meta(version, cutoff), ensure_ascii=False), encoding="utf-8"
    )
    return gen


def _make_slot(
    tmp_path: Path, *, base_version: str = "v_base", cutoff: str = "2026-11-16T13:34:45"
):
    from src.ml import promotion

    slot = tmp_path / "servc_core4_floor_v1"
    _write_generation(slot, base_version, cutoff)
    promotion.publish_live(slot, base_version)
    return slot


def _record(
    bid_id: int,
    *,
    opened_at: str,
    actual: float = 90.0,
    floor: float = 85.0,
    base_pred: float = 88.0,
    new_pred: float = 90.0,
    base_low: float = 85.0,
    base_high: float = 91.0,
    new_low: float = 85.0,
    new_high: float = 95.0,
    base_raw: float | None = None,
    new_raw: float | None = None,
) -> dict[str, Any]:
    return {
        "bid_id": bid_id,
        "opened_at": opened_at,
        "actual": actual,
        "floor_rate": floor,
        "base": {
            "prediction_rate": base_pred,
            "rate_low": base_low,
            "rate_high": base_high,
            "raw_prediction_rate": base_pred if base_raw is None else base_raw,
        },
        "new": {
            "prediction_rate": new_pred,
            "rate_low": new_low,
            "rate_high": new_high,
            "raw_prediction_rate": new_pred if new_raw is None else new_raw,
        },
    }


def _good_records(count: int, *, after: str = "2026-12-23T18:00:00") -> list[dict[str, Any]]:
    return [
        _record(
            bid_id=1000 + index,
            opened_at=after,
            actual=90.0,
            base_pred=87.0,
            new_pred=90.0,
            base_low=80.0,
            base_high=100.0,
            new_low=85.0,
            new_high=95.0,
        )
        for index in range(count)
    ]


def _bad_records(count: int, *, after: str = "2026-12-23T18:00:00") -> list[dict[str, Any]]:
    return [
        _record(
            bid_id=2000 + index,
            opened_at=after,
            actual=90.0,
            base_pred=90.0,
            new_pred=84.0,
            base_low=85.0,
            base_high=95.0,
            new_low=85.0,
            new_high=95.0,
            new_raw=84.0,
        )
        for index in range(count)
    ]


def test_promotion_gate_promotes_only_when_all_criteria_pass_and_fails_each_shortfall():
    from src.ml.auto_promotion import evaluate_core4_floor_retrain_gate

    good = _good_records(200)
    verdict = evaluate_core4_floor_retrain_gate(good)
    assert verdict["status"] == "promote"
    assert all(verdict["criteria"].values())

    short = evaluate_core4_floor_retrain_gate(good[:199])
    assert short["status"] == "wait"
    assert short["metrics"]["n"] == 199

    worse_abs = _good_records(200)
    for index, row in enumerate(worse_abs):
        row["base"]["prediction_rate"] = 90.0
        row["new"]["prediction_rate"] = 90.0 if index % 2 else 88.0
    abs_verdict = evaluate_core4_floor_retrain_gate(worse_abs)
    assert abs_verdict["status"] == "reject"
    assert abs_verdict["criteria"]["abs_error"] is False

    hit_shortfall = _good_records(200)
    for index, row in enumerate(hit_shortfall):
        row["actual"] = 90.0
        if index < 3:
            row["base"]["prediction_rate"] = 90.0
            row["new"]["prediction_rate"] = 91.0
        else:
            row["base"]["prediction_rate"] = 80.0
            row["new"]["prediction_rate"] = 89.0
    hit_verdict = evaluate_core4_floor_retrain_gate(hit_shortfall)
    assert hit_verdict["status"] == "reject"
    assert hit_verdict["criteria"]["hit_rate"] is False

    coverage_shortfall = _good_records(200)
    for index, row in enumerate(coverage_shortfall):
        row["new"]["rate_low"] = 85.0
        row["new"]["rate_high"] = 89.0 if index < 30 else 95.0
    coverage_verdict = evaluate_core4_floor_retrain_gate(coverage_shortfall)
    assert coverage_verdict["status"] == "reject"
    assert coverage_verdict["criteria"]["coverage"] is False

    width_shortfall = _good_records(200)
    for row in width_shortfall:
        row["base"]["rate_low"] = 85.0
        row["base"]["rate_high"] = 95.0
        row["new"]["rate_low"] = 85.0
        row["new"]["rate_high"] = 106.0
    width_verdict = evaluate_core4_floor_retrain_gate(width_shortfall)
    assert width_verdict["status"] == "reject"
    assert width_verdict["criteria"]["width"] is False

    below_floor = _good_records(200)
    below_floor[0]["new"]["rate_low"] = 84.0
    floor_verdict = evaluate_core4_floor_retrain_gate(below_floor)
    assert floor_verdict["status"] == "reject"
    assert floor_verdict["criteria"]["below_floor_zero"] is False


def test_training_and_comparison_samples_do_not_overlap_at_cutoff_boundary(tmp_path):
    from src.ml.core4_floor_retrain import resolve_comparison_cutoff, select_comparison_records

    cutoff = "2026-12-20T19:01:41"
    assert str(resolve_comparison_cutoff(cutoff, "2026-12-10T00:00:00")) == "2026-12-20 19:01:41"
    records = [
        _record(1, opened_at=cutoff),
        _record(2, opened_at="2026-12-20T19:01:40"),
        _record(3, opened_at="2026-12-21T00:00:00"),
        _record(4, opened_at="2026-12-22T00:00:00"),
    ]
    kept = select_comparison_records(records, cutoff=cutoff, excluded_bid_ids={4})
    assert [row["bid_id"] for row in kept] == [3]


def test_retrain_run_excludes_training_bid_and_boundary_sample_from_comparison(tmp_path):
    from src.ml.core4_floor_retrain import run_core4_floor_retrain

    slot = _make_slot(tmp_path)
    cutoff = datetime(2026, 12, 23, 8, 30, tzinfo=UTC)
    state = {"ready": False}

    def trainer(*, slot_dir, training_cutoff, **_kwargs):
        gen = _write_generation(slot_dir, "v_leak_check", training_cutoff.isoformat(sep=" "))
        return {
            "version": "v_leak_check",
            "generation_dir": gen,
            "training_rows": 50,
            "training_bid_ids": [9001],
        }

    def collector(**_kwargs):
        if not state["ready"]:
            return {"records": [], "summary": {"target_count": 0}}
        boundary = _record(9000, opened_at="2026-12-23T17:30:00")
        in_training_despite_time = _record(9001, opened_at="2026-12-23T18:00:00")
        only_after = _good_records(199, after="2026-12-23T18:00:00")
        return {
            "records": [boundary, in_training_despite_time, *only_after],
            "summary": {"target_count": 201},
        }

    first = run_core4_floor_retrain(
        slot_dir=slot,
        enabled=True,
        now=cutoff,
        session=object(),
        trainer=trainer,
        collector=collector,
        post_promotion_probe=lambda **_kwargs: {"anomaly": False},
    )
    assert first["status"] == "wait"
    state["ready"] = True
    second = run_core4_floor_retrain(
        slot_dir=slot,
        enabled=True,
        now=cutoff + timedelta(hours=1),
        session=object(),
        trainer=trainer,
        collector=collector,
        post_promotion_probe=lambda **_kwargs: {"anomaly": False},
    )
    assert second["status"] == "wait"
    assert second["metrics"]["n"] == 199
    assert second["metrics"]["comparison_cutoff"] == "2026-12-23 17:30:00"


def test_retrain_wait_then_promotes_when_pairwise_sample_is_sufficient(tmp_path):
    from src.ml import promotion
    from src.ml.core4_floor_retrain import run_core4_floor_retrain

    slot = _make_slot(tmp_path)
    baseline = promotion.active_generation_id(slot)
    calls: dict[str, Any] = {"trainer": 0, "collector_cutoffs": []}
    cutoff = datetime(2026, 12, 23, 8, 30, tzinfo=UTC)
    records = {"value": _good_records(0)}

    def trainer(*, slot_dir, training_cutoff, **_kwargs):
        calls["trainer"] += 1
        version = "v_candidate_1"
        gen = _write_generation(slot_dir, version, training_cutoff.isoformat(sep=" "))
        return {"version": version, "generation_dir": gen, "training_rows": 1234}

    def collector(
        *, session, slot_dir, base_generation_id, candidate_generation_id, min_cutoff, **_kwargs
    ):
        calls["collector_cutoffs"].append(str(min_cutoff))
        return {
            "records": list(records["value"]),
            "summary": {"target_count": len(records["value"])},
        }

    first = run_core4_floor_retrain(
        slot_dir=slot,
        enabled=True,
        now=cutoff,
        session=object(),
        trainer=trainer,
        collector=collector,
        post_promotion_probe=lambda **_kwargs: {"anomaly": False},
    )
    assert first["status"] == "wait"
    assert calls["trainer"] == 1
    assert promotion.active_generation_id(slot) == baseline
    assert (slot / "generations" / "v_candidate_1" / "model.bin").is_file()
    records["value"] = _good_records(200)

    second = run_core4_floor_retrain(
        slot_dir=slot,
        enabled=True,
        now=cutoff + timedelta(hours=1),
        session=object(),
        trainer=trainer,
        collector=collector,
        post_promotion_probe=lambda **_kwargs: {"anomaly": False},
    )
    assert second["status"] == "promoted"
    assert calls["trainer"] == 1
    assert promotion.active_generation_id(slot) == "v_candidate_1"
    assert (slot / "generations" / baseline / "model.bin").is_file()
    assert calls["collector_cutoffs"][-1] == "2026-12-23 17:30:00"


def test_retrain_rejects_candidate_that_fails_paired_criteria(tmp_path):
    from src.ml import promotion
    from src.ml.core4_floor_retrain import run_core4_floor_retrain

    slot = _make_slot(tmp_path)
    baseline = promotion.active_generation_id(slot)
    cutoff = datetime(2026, 12, 23, 8, 30, tzinfo=UTC)

    def trainer(*, slot_dir, training_cutoff, **_kwargs):
        gen = _write_generation(slot_dir, "v_bad", training_cutoff.isoformat(sep=" "))
        return {"version": "v_bad", "generation_dir": gen, "training_rows": 10}

    records = {"value": []}

    def collector(**_kwargs):
        return {
            "records": list(records["value"]),
            "summary": {"target_count": len(records["value"])},
        }

    first = run_core4_floor_retrain(
        slot_dir=slot,
        enabled=True,
        now=cutoff,
        session=object(),
        trainer=trainer,
        collector=collector,
    )
    assert first["status"] == "wait"
    records["value"] = _bad_records(200)
    second = run_core4_floor_retrain(
        slot_dir=slot,
        enabled=True,
        now=cutoff + timedelta(days=1),
        session=object(),
        trainer=trainer,
        collector=collector,
    )
    assert second["status"] == "reject"
    assert promotion.active_generation_id(slot) == baseline
    assert second["reasons"]


def test_post_promotion_anomaly_rolls_back_to_previous_generation_and_alerts(tmp_path):
    from src.ml import promotion
    from src.ml.core4_floor_retrain import run_core4_floor_retrain

    slot = _make_slot(tmp_path)
    baseline = promotion.active_generation_id(slot)
    cutoff = datetime(2026, 12, 23, 8, 30, tzinfo=UTC)

    def trainer(*, slot_dir, training_cutoff, **_kwargs):
        gen = _write_generation(slot_dir, "v_promoted", training_cutoff.isoformat(sep=" "))
        return {"version": "v_promoted", "generation_dir": gen, "training_rows": 10}

    records = {"value": []}

    def collector(**_kwargs):
        return {
            "records": list(records["value"]),
            "summary": {"target_count": len(records["value"])},
        }

    first = run_core4_floor_retrain(
        slot_dir=slot,
        enabled=True,
        now=cutoff,
        session=object(),
        trainer=trainer,
        collector=collector,
    )
    assert first["status"] == "wait"
    records["value"] = _good_records(200)
    result = run_core4_floor_retrain(
        slot_dir=slot,
        enabled=True,
        now=cutoff + timedelta(hours=1),
        session=object(),
        trainer=trainer,
        collector=collector,
        post_promotion_probe=lambda **_kwargs: {"anomaly": True, "reason": "coverage_drop"},
    )
    assert result["status"] == "rolled_back"
    assert promotion.active_generation_id(slot) == baseline
    assert (slot / "generations" / baseline / "model.bin").is_file()
    assert (slot / "generations" / "v_promoted" / "model.bin").is_file()
    assert result["notification"]["level"] == "warning"
    assert "복구" in result["notification"]["title"] or "롤백" in result["notification"]["title"]

    from src.tasks import scheduled_tasks

    sent: list[tuple[str, list[str], str]] = []

    async def fake_notify(title: str, lines: list[str], *, level: str = "info") -> None:
        sent.append((title, lines, level))

    original = scheduled_tasks.notify
    scheduled_tasks.notify = fake_notify
    try:
        asyncio.run(scheduled_tasks._notify_core4_floor_retrain_result(result))
    finally:
        scheduled_tasks.notify = original
    assert sent
    assert sent[0][2] == "warning"


def test_mid_swap_failure_keeps_previous_generation_serving(tmp_path, monkeypatch):
    from src.ml import core4_floor_retrain, promotion
    from src.ml.core4_floor_retrain import run_core4_floor_retrain

    slot = _make_slot(tmp_path)
    baseline = promotion.active_generation_id(slot)
    cutoff = datetime(2026, 12, 23, 8, 30, tzinfo=UTC)

    def trainer(*, slot_dir, training_cutoff, **_kwargs):
        gen = _write_generation(slot_dir, "v_swap_fail", training_cutoff.isoformat(sep=" "))
        return {"version": "v_swap_fail", "generation_dir": gen, "training_rows": 10}

    records = {"value": []}

    def collector(**_kwargs):
        return {
            "records": list(records["value"]),
            "summary": {"target_count": len(records["value"])},
        }

    first = run_core4_floor_retrain(
        slot_dir=slot,
        enabled=True,
        now=cutoff,
        session=object(),
        trainer=trainer,
        collector=collector,
    )
    assert first["status"] == "wait"
    records["value"] = _good_records(200)

    real_publish = promotion.publish_live
    attempts = {"count": 0}

    def failing_publish(slot_path: Path, generation_id: str) -> None:
        attempts["count"] += 1
        if generation_id == "v_swap_fail":
            raise OSError("LIVE replace failed")
        real_publish(slot_path, generation_id)

    monkeypatch.setattr(core4_floor_retrain, "publish_live", failing_publish)
    result = run_core4_floor_retrain(
        slot_dir=slot,
        enabled=True,
        now=cutoff + timedelta(hours=1),
        session=object(),
        trainer=trainer,
        collector=collector,
        post_promotion_probe=lambda **_kwargs: {"anomaly": False},
    )
    assert result["status"] == "rolled_back"
    assert attempts["count"] >= 1
    assert promotion.active_generation_id(slot) == baseline
    assert result["notification"]["level"] == "warning"


def test_disabled_switch_skips_training_and_comparison(tmp_path):
    from src.ml.core4_floor_retrain import run_core4_floor_retrain

    slot = _make_slot(tmp_path)
    calls = {"trainer": 0, "collector": 0}

    def trainer(**kwargs):
        calls["trainer"] += 1
        raise AssertionError("flag disabled must not train")

    def collector(**kwargs):
        calls["collector"] += 1
        raise AssertionError("flag disabled must not compare")

    result = run_core4_floor_retrain(
        slot_dir=slot, enabled=False, session=object(), trainer=trainer, collector=collector
    )
    assert result["status"] == "disabled"
    assert calls == {"trainer": 0, "collector": 0}


def test_worker_registers_core4_retrain_schedule_away_from_existing_heavy_jobs():
    from src.tasks.scheduled_tasks import (
        CORE4_FLOOR_RETRAIN_HOUR,
        CORE4_FLOOR_RETRAIN_MINUTE,
        core4_floor_retrain_task,
        ml_auto_promotion_task,
    )
    from src.tasks.worker import WorkerSettings

    names = {
        getattr(getattr(job, "coroutine", job), "__name__", "") for job in WorkerSettings.cron_jobs
    }
    assert "core4_floor_retrain_task" in names
    assert core4_floor_retrain_task in WorkerSettings.functions
    assert (CORE4_FLOOR_RETRAIN_HOUR, CORE4_FLOOR_RETRAIN_MINUTE) == (0, 30)

    core4_job = next(
        job
        for job in WorkerSettings.cron_jobs
        if getattr(job.coroutine, "__name__", "") == "core4_floor_retrain_task"
    )
    promotion_job = next(
        job
        for job in WorkerSettings.cron_jobs
        if getattr(job.coroutine, "__name__", "") == "ml_auto_promotion_task"
    )
    assert (core4_job.hour, core4_job.minute) != (promotion_job.hour, promotion_job.minute)
    assert ml_auto_promotion_task is not None


def test_existing_auto_promotion_gate_still_holds_insufficient_samples():
    from src.ml.auto_promotion import evaluate_promotion_gate
    from src.ml.paired_evaluation import empty_paired_frame

    verdict = evaluate_promotion_gate(empty_paired_frame())
    assert verdict["status"] == "held"
