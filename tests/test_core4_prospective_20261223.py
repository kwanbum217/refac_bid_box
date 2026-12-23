"""4개 업종 학습 범위 비교 실험의 예측 저장·채점·판정 시험.

새 심볼은 각 시험 함수 안에서 import 해 기준 코드에서도 수집이 깨지지 않게 한다.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any


def _record(
    *,
    no: str = "R26BK0001",
    ord_: str = "00",
    recorded_at: str,
    floor_rate: float = 87.0,
    arms: dict[str, dict[str, float]] | None = None,
) -> dict[str, Any]:
    predictions = arms or {
        "A": {"point": 90.0, "low": 87.0, "high": 95.0},
        "B2": {"point": 91.0, "low": 87.0, "high": 96.0},
        "C30": {"point": 92.0, "low": 87.0, "high": 97.0},
    }
    return {
        "schema": "core4_prospective_prediction_v1",
        "recorded_at": recorded_at,
        "run_date": recorded_at[:10],
        "bid_ntce_no": no,
        "bid_ntce_ord": ord_,
        "category": "Servc",
        "floor_rate": floor_rate,
        "expected_openg_dt": "2026-12-24T11:00:00+09:00",
        "predictions": predictions,
        "model_hashes": {"A": "a", "B2": "b", "C30": "c"},
        "operational": None,
    }


def _score_row(
    index: int,
    *,
    actual: float = 91.0,
    arm_points: dict[str, tuple[float, float, float]] | None = None,
    floor: float = 87.0,
) -> dict[str, Any]:
    points = arm_points or {
        "A": (91.0, 87.0, 95.0),
        "B2": (91.0, 87.0, 95.0),
        "C30": (91.0, 87.0, 95.0),
    }
    predictions: dict[str, Any] = {}
    for arm, (point, low, high) in points.items():
        error = abs(point - actual)
        predictions[arm] = {
            "point": point,
            "low": low,
            "high": high,
            "abs_error": error,
            "hit_05": error <= 0.5,
            "covered": low <= actual <= high,
            "below_floor": point < floor - 1e-9 or low < floor - 1e-9,
        }
    return {
        "schema": "core4_prospective_score_v1",
        "scored_at": "2026-12-30T07:47:00+09:00",
        "bid_ntce_no": f"R26BK{index:05d}",
        "bid_ntce_ord": "00",
        "category": "Servc",
        "actual_rate": actual,
        "floor_rate": floor,
        "predictions": predictions,
    }


def test_prediction_eligibility_requires_before_deadline_and_opening() -> None:
    from src.ml.core4_prospective import is_prediction_eligible

    deadline = datetime(2026, 12, 24, 10, 0, 0)
    opening = datetime(2026, 12, 24, 11, 0, 0)
    assert is_prediction_eligible(datetime(2026, 12, 23, 7, 17), deadline, opening)
    assert not is_prediction_eligible(deadline, deadline, opening)
    assert not is_prediction_eligible(opening, deadline, opening)
    assert not is_prediction_eligible(datetime(2026, 12, 24, 12, 0), deadline, opening)
    assert not is_prediction_eligible(datetime(2026, 12, 23, 7, 17), None, opening)


def test_scoring_uses_last_record_before_opening_and_deadline() -> None:
    from src.ml.core4_prospective import choose_scoring_record

    opening = datetime(2026, 12, 24, 11, 0, 0)
    deadline = datetime(2026, 12, 24, 10, 0, 0)
    earlier = _record(
        recorded_at="2026-12-22T07:17:00+09:00",
        arms={
            "A": {"point": 1, "low": 1, "high": 1},
            "B2": {"point": 1, "low": 1, "high": 1},
            "C30": {"point": 1, "low": 1, "high": 1},
        },
    )
    newest_valid = _record(
        recorded_at="2026-12-24T09:59:59+09:00",
        arms={
            "A": {"point": 2, "low": 2, "high": 2},
            "B2": {"point": 2, "low": 2, "high": 2},
            "C30": {"point": 2, "low": 2, "high": 2},
        },
    )
    records = [earlier, newest_valid]
    chosen = choose_scoring_record(
        records, opening_at=opening, deadline_at=deadline, cancelled=False
    )
    assert chosen is not None
    assert chosen["recorded_at"] == "2026-12-24T09:59:59+09:00"

    at_deadline = _record(
        recorded_at="2026-12-24T10:00:00+09:00",
        arms={
            "A": {"point": 3, "low": 3, "high": 3},
            "B2": {"point": 3, "low": 3, "high": 3},
            "C30": {"point": 3, "low": 3, "high": 3},
        },
    )
    assert (
        choose_scoring_record(
            [*records, at_deadline], opening_at=opening, deadline_at=deadline, cancelled=False
        )
        == chosen
    )

    at_opening = _record(
        recorded_at="2026-12-24T11:00:00+09:00",
        arms={
            "A": {"point": 4, "low": 4, "high": 4},
            "B2": {"point": 4, "low": 4, "high": 4},
            "C30": {"point": 4, "low": 4, "high": 4},
        },
    )
    after_opening = _record(
        recorded_at="2026-12-24T11:10:00+09:00",
        arms={
            "A": {"point": 5, "low": 5, "high": 5},
            "B2": {"point": 5, "low": 5, "high": 5},
            "C30": {"point": 5, "low": 5, "high": 5},
        },
    )
    late_only = [at_opening, after_opening]
    assert (
        choose_scoring_record(late_only, opening_at=opening, deadline_at=deadline, cancelled=False)
        is None
    )


def test_scoring_handles_past_deadline_changed_opening_and_cancelled() -> None:
    from src.ml.core4_prospective import choose_scoring_record

    opening = datetime(2026, 12, 24, 11, 0, 0)
    deadline = datetime(2026, 12, 24, 10, 0, 0)
    before_deadline = _record(recorded_at="2026-12-24T09:30:00+09:00")
    after_deadline = _record(recorded_at="2026-12-24T10:30:00+09:00")

    # 마감이 지난 뒤 채점해도 마감 전에 저장한 기록은 그대로 채점한다.
    assert (
        choose_scoring_record(
            [before_deadline], opening_at=opening, deadline_at=deadline, cancelled=False
        )
        is before_deadline
    )
    # 마감 뒤에 만든 기록은 개찰 전이어도 쓰지 않는다.
    assert (
        choose_scoring_record(
            [after_deadline], opening_at=opening, deadline_at=deadline, cancelled=False
        )
        is None
    )

    # 개찰일이 기록 시각보다 앞당겨지면 기록이 개찰 뒤가 되어 제외한다.
    earlier_opening = datetime(2026, 12, 24, 9, 0, 0)
    assert (
        choose_scoring_record(
            [before_deadline],
            opening_at=earlier_opening,
            deadline_at=deadline,
            cancelled=False,
        )
        is None
    )
    # 개찰일이 뒤로 밀리면 기록이 여전히 개찰 전이라 유효하다.
    later_opening = datetime(2026, 12, 24, 18, 0, 0)
    assert (
        choose_scoring_record(
            [before_deadline],
            opening_at=later_opening,
            deadline_at=deadline,
            cancelled=False,
        )
        is before_deadline
    )
    # 취소 공고는 채점하지 않는다.
    assert (
        choose_scoring_record(
            [before_deadline], opening_at=opening, deadline_at=deadline, cancelled=True
        )
        is None
    )


def test_prediction_and_score_records_are_append_only_and_scoring_dedupes(
    tmp_path: Path,
) -> None:
    from src.ml import core4_prospective as prospective

    first = _record(recorded_at="2026-12-23T07:17:00+09:00")
    second = _record(no="R26BK0002", recorded_at="2026-12-23T07:17:00+09:00")
    path = prospective.append_predictions([first], data_dir=tmp_path)
    original = path.read_text(encoding="utf-8")
    prospective.append_predictions([second], data_dir=tmp_path)
    updated = path.read_text(encoding="utf-8")
    assert updated.startswith(original)
    assert len(updated.splitlines()) == 2

    score = _score_row(1)
    prospective.append_scores([score], data_dir=tmp_path)
    prospective.append_scores([score], data_dir=tmp_path)
    loaded = prospective.load_scored_records(tmp_path)
    assert len(loaded) == 1


def test_verdict_only_at_1000_once_and_no_verdict_at_199_200_999(tmp_path: Path) -> None:
    from src.ml import core4_prospective as prospective

    scores = [_score_row(index) for index in range(1000)]
    for count, expected_stage in ((199, "collecting"), (200, "interim"), (999, "interim")):
        verdict = prospective.evaluate_verdict(scores[:count], data_dir=tmp_path)
        assert verdict["stage"] == expected_stage
        assert verdict["verdict"] is None
        assert not (tmp_path / "verdict.json").exists()

    # 1,000건에서 한 번 판정하고, 이후 점수가 달라져도 저장된 판정을 다시 계산하지 않는다.
    first = prospective.evaluate_verdict(scores, data_dir=tmp_path)
    assert first["stage"] == "verdict"
    assert first["verdict"] in {"keep_A", "adopt_B2", "adopt_C30", "adopt_both"}
    assert first["reused"] is False
    stored = json.loads((tmp_path / "verdict.json").read_text(encoding="utf-8"))
    assert stored["verdict"] == first["verdict"]

    better = [
        _score_row(
            index,
            arm_points={
                "A": (80.0, 70.0, 82.0),
                "B2": (91.0, 87.0, 95.0),
                "C30": (91.0, 87.0, 95.0),
            },
        )
        for index in range(1000)
    ]
    again = prospective.evaluate_verdict(better, data_dir=tmp_path)
    assert again["reused"] is True
    assert again["verdict"] == first["verdict"]
    assert again["n"] == 1000


def test_fixed_verdict_criteria_and_boundaries() -> None:
    from src.ml import core4_prospective as prospective

    perfect_candidate = [
        _score_row(
            index,
            actual=91.0,
            arm_points={
                "A": (80.0, 85.0, 95.0),
                "B2": (91.0, 87.0, 95.0),
                "C30": (91.0, 87.0, 95.0),
            },
        )
        for index in range(60)
    ]
    comparison = prospective.paired_comparison_arm(perfect_candidate, "B2")
    assert comparison["pass"] is True
    assert all(comparison["criteria"].values())
    assert comparison["abs_error_diff_ci97_5_pp"][1] < 0
    assert comparison["hit_rate_diff_ci97_5_pp"][0] >= -1.0
    assert comparison["candidate_coverage"] >= prospective.COVERAGE_MIN
    assert comparison["width_ratio"] <= prospective.WIDTH_RATIO_MAX
    assert comparison["candidate_below_floor_count"] == 0

    narrow = [
        _score_row(
            index,
            actual=91.0,
            arm_points={
                "A": (91.0, 87.0, 95.0),
                "B2": (90.55, 90.5, 90.6),
                "C30": (91.0, 87.0, 95.0),
            },
        )
        for index in range(60)
    ]
    assert prospective.paired_comparison_arm(narrow, "B2")["criteria"]["coverage_ge_0_88"] is False

    wide = [
        _score_row(
            index,
            actual=91.0,
            arm_points={
                "A": (91.0, 87.0, 95.0),
                "B2": (91.0, 87.0, 105.0),
                "C30": (91.0, 87.0, 95.0),
            },
        )
        for index in range(60)
    ]
    assert prospective.paired_comparison_arm(wide, "B2")["criteria"]["width_ratio_le_1_05"] is False

    few = perfect_candidate[: prospective.MIN_PAIR_SAMPLE - 1]
    assert prospective.paired_comparison_arm(few, "B2")["pass"] is False
    assert prospective.VERDICT_ALPHA == 0.025


def test_three_arms_share_setup_and_differ_only_in_training_scope() -> None:
    import pandas as pd

    from src.ml import core4_prospective as prospective

    features = ["clsfc_nm", "f1", "f2", "f3"]
    rows = []
    for index in range(40):
        rows.append(
            {
                "clsfc_nm": ["인력공급서비스", "시설물경비서비스"][index % 2],
                "f1": float(index % 5),
                "f2": float(index % 7),
                "f3": float(index % 3),
                "raw_lwlt": 87.0,
                "winning_rate": 90.0 + float(index % 3),
                "openg_dt": pd.Timestamp("2026-12-01") + pd.Timedelta(hours=index),
                "family": "적격심사",
                "any4": index % 2 == 0,
                "est_any4": False,
                "est_dispatch": False,
                "est_security": False,
                "est_sanitation": False,
                "est_job_placement": False,
                "confirmed_core4": index % 2 == 0,
                "estimated_core4": False,
                "combined_core4": index % 2 == 0,
                "bid_ntce_nm": "파견 공고",
            }
        )
    train_full = pd.DataFrame(rows)

    metas: dict[str, dict[str, Any]] = {}
    for arm in prospective.ARMS:
        _point, _q90, meta = prospective.train_arm(train_full, arm, features)
        metas[arm] = meta
    assert metas["A"]["features"] == metas["B2"]["features"] == metas["C30"]["features"]
    assert metas["A"]["seed"] == metas["B2"]["seed"] == metas["C30"]["seed"] == 42
    assert (
        metas["A"]["training_cutoff"]
        == metas["B2"]["training_cutoff"]
        == metas["C30"]["training_cutoff"]
    )
    assert metas["A"]["target"] == metas["B2"]["target"] == metas["C30"]["target"]
    assert (
        metas["A"]["interval"]["method"]
        == metas["B2"]["interval"]["method"]
        == metas["C30"]["interval"]["method"]
    )
    assert (
        metas["A"]["validation_split"]
        == metas["B2"]["validation_split"]
        == metas["C30"]["validation_split"]
    )
    assert metas["A"]["arm_weight"] is None
    assert metas["B2"]["arm_weight"] is None
    assert metas["C30"]["arm_weight"] == 30.0
    assert metas["B2"]["train_rows"] == 20
    assert metas["A"]["train_rows"] == 40
    assert metas["C30"]["train_rows"] == 40
    assert (
        metas["A"]["calibration_scope"]
        == metas["B2"]["calibration_scope"]
        == metas["C30"]["calibration_scope"]
    )
    assert (
        metas["A"]["calibration_rows"]
        == metas["B2"]["calibration_rows"]
        == metas["C30"]["calibration_rows"]
    )


def test_train_all_arms_refuses_retraining_when_models_exist(tmp_path: Path) -> None:
    import pytest

    from src.ml import core4_prospective as prospective

    for arm in prospective.ARMS:
        arm_dir = tmp_path / arm
        arm_dir.mkdir(parents=True)
        (arm_dir / "metadata.json").write_text("{}", encoding="utf-8")
    with pytest.raises(FileExistsError, match="다시 학습하지 않습니다"):
        prospective.train_all_arms(model_root=tmp_path)


def test_scheduled_tasks_run_comparison_in_separate_process(monkeypatch: Any) -> None:
    import asyncio
    import inspect

    from src.tasks import scheduled_tasks

    calls: list[tuple[str, ...]] = []

    class _FakeProcess:
        returncode = 0

        async def communicate(self) -> tuple[bytes, bytes]:
            return (b'{"status": "ok"}', b"")

    async def fake_create_subprocess_exec(*args: Any, **kwargs: Any) -> _FakeProcess:
        calls.append(tuple(str(arg) for arg in args))
        assert kwargs.get("cwd")
        return _FakeProcess()

    monkeypatch.setattr(
        scheduled_tasks.asyncio, "create_subprocess_exec", fake_create_subprocess_exec
    )
    predict_result = asyncio.run(scheduled_tasks.core4_prospective_predict_task({}))
    score_result = asyncio.run(scheduled_tasks.core4_prospective_score_task({}))
    assert predict_result["status"] == "ok"
    assert score_result["status"] == "ok"
    assert len(calls) == 2
    assert calls[0][1:4] == ("-m", "src.ml.core4_prospective", "predict")
    assert calls[1][1:4] == ("-m", "src.ml.core4_prospective", "score")
    command_text = " ".join(calls[0][1:]) + " " + " ".join(calls[1][1:])
    assert "scripts/" not in command_text
    assert ".cache" not in command_text
    source = inspect.getsource(scheduled_tasks._run_core4_prospective_cli)
    assert "create_subprocess_exec" in source
    assert "predict_price_api" not in source
    assert "scripts/" not in source
    assert ".cache" not in source


def test_worker_schedules_predict_and_score_without_minute_collisions() -> None:
    from src.ml import core4_prospective as prospective

    worker_source = Path("src/tasks/worker.py").read_text(encoding="utf-8")
    assert "core4_prospective_predict_task" in worker_source
    assert "core4_prospective_score_task" in worker_source
    forbidden_minutes = set(range(0, 60, 5)) | {23}
    assert prospective.PREDICTION_MINUTE not in forbidden_minutes
    assert prospective.SCORING_MINUTE not in forbidden_minutes
    assert prospective.PREDICTION_HOUR == 7
    assert prospective.SCORING_HOUR == 7
    assert prospective.SCORING_MINUTE > prospective.PREDICTION_MINUTE
    assert str(prospective.DEFAULT_MODEL_ROOT).endswith("data/core4_prospective/models")
    assert ".cache" not in str(prospective.DEFAULT_MODEL_ROOT)


def test_recorded_at_uses_clock_just_before_write_and_skips_expired(
    monkeypatch: Any,
) -> None:
    from types import SimpleNamespace

    from src.ml import core4_prospective as prospective

    class _Bid:
        def __init__(self, no: str) -> None:
            self.bid_ntce_no = no
            self.bid_ntce_ord = "00"
            self.bid_ntce_nm = "시험 공고"
            self.category = "Servc"
            self.raw_data: dict[str, Any] = {}
            self.bid_clse_dt = datetime(2026, 12, 24, 10, 0, 0)
            self.openg_dt = datetime(2026, 12, 24, 11, 0, 0)

    monkeypatch.setattr(
        prospective,
        "_serve_fallback_features",
        lambda bid, db: ({"x": 1.0}, 1000.0, "fallback"),
    )
    monkeypatch.setattr(prospective, "_floor_rate_from_bid", lambda bid, features: 87.0)
    fixed_predictions = {
        arm: {"point": 90.0, "low": 87.0, "high": 95.0} for arm in prospective.ARMS
    }
    monkeypatch.setattr(
        prospective, "predict_all_arms", lambda loaded, features, floor: fixed_predictions
    )
    monkeypatch.setattr(prospective, "operational_prediction", lambda wrapper, features: None)
    loaded = {arm: {"metadata": {"model_sha256": f"hash-{arm}"}} for arm in prospective.ARMS}
    times = iter(
        [
            datetime(2026, 12, 24, 9, 59, 59),
            datetime(2026, 12, 24, 10, 0, 0),
        ]
    )
    records = prospective.build_prediction_records(
        [_Bid("R26BK0001"), _Bid("R26BK0002")],
        SimpleNamespace(),  # type: ignore[arg-type]
        loaded=loaded,
        now=datetime(2026, 12, 24, 8, 0, 0),
        clock=lambda: next(times),
    )
    assert len(records) == 1
    assert records[0]["bid_ntce_no"] == "R26BK0001"
    assert records[0]["recorded_at"] == "2026-12-24T09:59:59+09:00"
    assert records[0]["feature_source"] == "fallback"


def test_missing_or_tampered_models_fail_with_nonzero_exit(tmp_path: Path, capsys: Any) -> None:
    from src.ml import core4_prospective as prospective

    missing_code = prospective.main(
        ["--model-root", str(tmp_path), "--data-dir", str(tmp_path), "predict", "--dry-run"]
    )
    assert missing_code != 0
    missing_output = json.loads(capsys.readouterr().out)
    assert missing_output["status"] == "failed"
    assert missing_output["reason"] == "models_not_ready"

    for arm in prospective.ARMS:
        arm_dir = tmp_path / arm
        arm_dir.mkdir(parents=True, exist_ok=True)
        (arm_dir / "metadata.json").write_text(
            json.dumps(
                {
                    "features": [],
                    "model_sha256": "deadbeef",
                    "q90_sha256": "deadbeef",
                }
            ),
            encoding="utf-8",
        )
        (arm_dir / "model.bin").write_bytes(b"tampered")
        (arm_dir / "model_q90.bin").write_bytes(b"tampered")
    tampered_code = prospective.main(
        ["--model-root", str(tmp_path), "--data-dir", str(tmp_path), "predict", "--dry-run"]
    )
    assert tampered_code != 0
    tampered_output = json.loads(capsys.readouterr().out)
    assert tampered_output["status"] == "failed"
    assert tampered_output["reason"] == "model_integrity_error"
    assert "해시가 metadata 와 다릅니다" in tampered_output["error"]


def test_run_predict_summary_counts_operational_missing_and_fallback(
    monkeypatch: Any, tmp_path: Path
) -> None:
    from types import SimpleNamespace

    from src.ml import core4_prospective as prospective

    class _Bid:
        bid_ntce_no = "R26BK0001"
        bid_ntce_ord = "00"
        bid_ntce_nm = "시험 공고"
        category = "Servc"
        bid_clse_dt = datetime(2026, 12, 24, 10, 0, 0)
        openg_dt = datetime(2026, 12, 24, 11, 0, 0)

        def __init__(self) -> None:
            self.raw_data: dict[str, Any] = {}

    loaded = {arm: {"metadata": {"model_sha256": f"hash-{arm}"}} for arm in prospective.ARMS}
    monkeypatch.setattr(prospective, "load_arm_models", lambda root: loaded)
    monkeypatch.setattr(prospective, "select_eligible_announcements", lambda db, now: [_Bid()])
    monkeypatch.setattr(prospective, "load_operational_model", lambda: (None, None))
    monkeypatch.setattr(
        prospective,
        "_serve_fallback_features",
        lambda bid, db: ({"x": 1.0}, 1000.0, "fallback"),
    )
    monkeypatch.setattr(prospective, "_floor_rate_from_bid", lambda bid, features: 87.0)
    monkeypatch.setattr(
        prospective,
        "predict_all_arms",
        lambda loaded_map, features, floor: {
            arm: {"point": 90.0, "low": 87.0, "high": 95.0} for arm in prospective.ARMS
        },
    )
    result = prospective.run_predict(
        SimpleNamespace(),  # type: ignore[arg-type]
        now=datetime(2026, 12, 24, 8, 0, 0),
        model_root=tmp_path,
        data_dir=tmp_path / "data",
        dry_run=True,
        clock=lambda: datetime(2026, 12, 24, 9, 0, 0),
    )
    assert result["missing_operational_count"] == 1
    assert result["fallback_feature_count"] == 1
    assert result["sample"][0]["feature_source"] == "fallback"
