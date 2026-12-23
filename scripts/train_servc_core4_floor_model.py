"""4개 업종·낙찰하한율 보유 용역 공고 하한율 초과분 모델 학습 스크립트.

근거 실험은 docs/analysis/servc_positive_excess_20261223.md 의 (사) 전체다.
타깃은 log(max(낙찰률 - 하한율, 0.001)), 점 예측은 하한율 + exp(출력)이다.
운영 3단계(시간순 분할 -> 조기 종료 -> 전량 재적합)를 따른다.

결과는 .cache/exp/core4_floor_model/ 아래에만 쓴다.
LightGBM 스레드 4 이하, nice 10, 학습은 한 번에 하나만 실행한다.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import shutil
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import joblib
import numpy as np
import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parents[1]

if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

DEFAULT_OUTPUT_ROOT = PROJECT_ROOT / ".cache" / "exp" / "core4_floor_model"
DEFAULT_FRAME_PATH = PROJECT_ROOT / ".cache" / "exp" / "positive_excess" / "frame_step1_v1.parquet"
DATASET_PATH = PROJECT_ROOT / ".cache" / "exp" / "dataset_Servc.parquet"
SERVING_MODEL_ID = "servc_institution_v1"
SERVING_MODEL_DIR = PROJECT_ROOT / "data" / "model_files" / SERVING_MODEL_ID
MODEL_ID = "servc_core4_floor_v1"
SEED = 42
LGB_THREADS = 4
VALIDATION_SPLIT = 0.2


def _nice_ten() -> None:
    with contextlib.suppress(AttributeError, OSError):
        os.nice(10)


def _serving_training_end_utc() -> datetime:
    """현재 서빙 모델의 버전에서 학습 종료 시각(UTC)을 꺼냅니다."""
    live_file = SERVING_MODEL_DIR / "LIVE"
    version = live_file.read_text(encoding="utf-8").strip() if live_file.is_file() else ""
    parts = version.split("_")
    if len(parts) < 3 or parts[0] != "v":
        raise RuntimeError(f"서빙 모델 버전을 해석할 수 없습니다: {version!r}")
    return datetime.strptime(f"{parts[1]}_{parts[2]}", "%Y%m%d_%H%M%S")


def _parse_train_end(value: str) -> pd.Timestamp:
    """학습 종료 시각을 해석합니다. 'serving' 이면 서빙 모델 학습 종료 시각(KST)입니다."""
    if value.strip().lower() == "serving":
        from src.app.core.timeutil import kst_now

        serving_end = _serving_training_end_utc()
        return pd.Timestamp(kst_now(serving_end).replace(tzinfo=None))
    parsed = pd.Timestamp(value)
    if parsed.tzinfo is not None:
        parsed = parsed.tz_convert("Asia/Seoul").tz_localize(None)
    return parsed


def _load_training_frame(
    frame_path: Path | None = None, dataset_path: Path | None = None
) -> pd.DataFrame:
    resolved_frame = Path(frame_path) if frame_path is not None else DEFAULT_FRAME_PATH
    resolved_dataset = Path(dataset_path) if dataset_path is not None else DATASET_PATH
    if not resolved_frame.is_file():
        raise FileNotFoundError(
            f"캐시 프레임이 없습니다: {resolved_frame}. "
            "scripts/eval_servc_positive_excess.py 의 캐시를 먼저 만드세요."
        )
    if not resolved_dataset.is_file():
        raise FileNotFoundError(f"데이터셋이 없습니다: {resolved_dataset}")
    frame = pd.read_parquet(resolved_frame)
    return frame


def _select_rows(frame: pd.DataFrame, train_end: pd.Timestamp) -> pd.DataFrame:
    mask = (
        frame["raw_lwlt"].notna()
        & frame["winning_rate"].notna()
        & (frame["winning_rate"] > 0)
        & (frame["openg_dt"] <= train_end)
    )
    selected = frame.loc[mask].copy()
    selected = selected.sort_values("openg_dt", kind="stable").reset_index(drop=True)
    return selected


def _lightgbm_params(objective: str, alpha: float) -> dict[str, Any]:
    from src.ml.training_config import (
        CATEGORY_HYPERPARAMS,
        LGB_BASE_PARAMS,
    )

    if objective == "point":
        params = {
            **LGB_BASE_PARAMS,
            **CATEGORY_HYPERPARAMS["Servc"]["lightgbm"],
        }
    else:
        params = {
            **LGB_BASE_PARAMS,
            "num_leaves": 63,
            "objective": "quantile",
            "alpha": alpha,
        }
    params["objective"] = "quantile"
    params["alpha"] = 0.5 if objective == "point" else alpha
    params["random_state"] = SEED
    params["n_jobs"] = LGB_THREADS
    return params


def _fit_operational(
    X: pd.DataFrame,
    y: np.ndarray,
    features: list[str],
    params: dict[str, Any],
) -> tuple[Any, int, np.ndarray]:
    """운영 3단계: 시간순 분할 조기 종료 -> 전량 재적합."""
    import lightgbm as lgb

    categoricals = [
        column for column in X.columns if column in features and str(X[column].dtype) == "category"
    ]
    cut = int(len(X) * (1.0 - VALIDATION_SPLIT))
    best = int(params.get("n_estimators", 0))
    valid_prediction = np.zeros(0, dtype=float)
    if 0 < cut < len(X):
        probe = lgb.LGBMRegressor(**params)
        probe.fit(
            X.iloc[:cut],
            y[:cut],
            eval_set=[(X.iloc[cut:], y[cut:])],
            categorical_feature=categoricals,
            callbacks=[lgb.early_stopping(10, verbose=False)],
        )
        best = int(getattr(probe, "best_iteration_", 0) or best)
        valid_prediction = np.asarray(probe.predict(X.iloc[cut:]), dtype=float)
        del probe
    effective = {**params, "n_estimators": best}
    model = lgb.LGBMRegressor(**effective)
    model.fit(X, y, categorical_feature=categoricals)
    return model, best, valid_prediction


def _three_method_scope_mask(rows: pd.DataFrame) -> np.ndarray:
    return (
        rows["any4"].to_numpy(dtype=bool)
        & rows["family"].isin(["적격심사", "제한적최저가", "소액수의견적"]).to_numpy()
    )


def _calibration_mask(val_rows: pd.DataFrame) -> tuple[np.ndarray, str]:
    scope_mask = _three_method_scope_mask(val_rows)
    if int(scope_mask.sum()) >= 200:
        return scope_mask, "core4_three_methods"
    return np.ones(len(val_rows), dtype=bool), "all_floor_servc"


def _log_excess_targets(selected: pd.DataFrame) -> np.ndarray:
    from src.ml.floor_excess_model import log_excess_target

    return np.asarray(
        [
            log_excess_target(winning_rate, floor_rate)
            for winning_rate, floor_rate in zip(
                selected["winning_rate"].to_numpy(dtype=float),
                selected["raw_lwlt"].to_numpy(dtype=float),
                strict=True,
            )
        ],
        dtype=float,
    )


def _interval_metadata(
    *,
    delta: float,
    calibration_rows: int,
    calibration_scope: str,
    calibration_period: str,
) -> dict[str, Any]:
    from src.ml.conformal import FLOOR_EXCESS_INTERVAL_METHOD

    return {
        "calibrated": True,
        "method": FLOOR_EXCESS_INTERVAL_METHOD,
        "lower_bound": "floor_rate",
        "quantiles": [0.9],
        "target_coverage": 0.9,
        "conformal_delta": round(float(delta), 6),
        "conformal_space": "log_excess",
        "calibration_samples": int(calibration_rows),
        "calibration_scope": calibration_scope,
        "calibration_period": calibration_period,
        "num_leaves": 63,
        "available": True,
    }


def _target_transform_metadata() -> dict[str, Any]:
    from src.ml.floor_excess_model import (
        CORE4_FLOOR_MIN_EXCESS,
        CORE4_FLOOR_TARGET_TRANSFORM,
    )

    return {
        "type": CORE4_FLOOR_TARGET_TRANSFORM,
        "target": "log(max(winning_rate - lwlt_rate, 0.001))",
        "restore": "lwlt_rate + exp(raw)",
        "min_excess": CORE4_FLOOR_MIN_EXCESS,
        "floor_feature": "lwlt_rate",
    }


def _holdout_interval_metrics(
    *,
    y_valid: np.ndarray,
    q90_valid: np.ndarray,
    delta: float,
    floors: np.ndarray,
    actuals: np.ndarray,
) -> float:
    high_rate = floors + np.exp(q90_valid + delta)
    return float(np.mean((actuals >= floors) & (actuals <= high_rate)))


def train(
    *,
    train_end_value: str,
    tag: str,
    output_root: Path,
    frame: pd.DataFrame | None = None,
    slot_dir: Path | None = None,
    write_live: bool = True,
) -> dict[str, Any]:
    started = time.perf_counter()
    _nice_ten()
    train_end = _parse_train_end(train_end_value)
    if frame is None:
        from src.app.core.db import SessionLocal
        from src.ml.core4_floor_frame import build_live_training_frame

        session = SessionLocal()
        try:
            frame = build_live_training_frame(session)
        finally:
            session.close()
    selected = _select_rows(frame, train_end)
    if len(selected) < 1000:
        raise RuntimeError(f"학습 행이 너무 적습니다: {len(selected)}")

    from src.ml.conformal import (
        FLOOR_EXCESS_INTERVAL_METHOD,
        one_sided_log_excess_delta,
    )
    from src.ml.features import (
        CATEGORICAL_FEATURES,
        apply_categorical_dtypes,
        collect_category_levels,
    )
    from src.ml.floor_excess_model import (
        CORE4_FLOOR_MODEL_ID,
        CORE4_FLOOR_MODEL_TYPE,
    )
    from src.ml.training_config import training_features_for_category

    features = training_features_for_category("Servc")
    missing = [column for column in features if column not in selected.columns]
    if missing:
        raise RuntimeError(f"특징 컬럼이 프레임에 없습니다: {missing}")

    levels = collect_category_levels(selected)
    selected = apply_categorical_dtypes(selected, levels)
    X = selected[features].copy()
    y_log = _log_excess_targets(selected)

    print(
        f"[{tag}] 학습 행 {len(selected):,} / cutoff {train_end.isoformat()} / "
        f"특징 {len(features)}개 / 스레드 {LGB_THREADS}",
        flush=True,
    )

    point_params = _lightgbm_params("point", 0.5)
    q90_params = _lightgbm_params("interval", 0.9)

    point_model, point_rounds, point_valid = _fit_operational(X, y_log, features, point_params)
    print(f"[{tag}] 점 모델 완료 rounds={point_rounds}", flush=True)
    q90_model, q90_rounds, _q90_probe_valid = _fit_operational(X, y_log, features, q90_params)
    print(f"[{tag}] 0.9 분위 완료 rounds={q90_rounds}", flush=True)

    cut = int(len(X) * (1.0 - VALIDATION_SPLIT))
    val_rows = selected.iloc[cut:]
    cal_mask, calibration_scope = _calibration_mask(val_rows)
    y_valid = y_log[cut:][cal_mask]
    point_valid = point_valid[cal_mask]
    q90_valid = np.asarray(q90_model.predict(X.iloc[cut:][cal_mask]), dtype=float)
    delta = one_sided_log_excess_delta(y_valid, q90_valid, 0.9)
    floors = val_rows["raw_lwlt"].to_numpy(dtype=float)[cal_mask]
    actuals = val_rows["winning_rate"].to_numpy(dtype=float)[cal_mask]
    coverage = _holdout_interval_metrics(
        y_valid=y_valid,
        q90_valid=q90_valid,
        delta=delta,
        floors=floors,
        actuals=actuals,
    )
    calibration_period = (
        f"validation tail last {int(VALIDATION_SPLIT * 100)}% of rows openg_dt <= "
        f"{train_end.isoformat()}, core4 three methods"
    )

    point_floor = np.exp(point_valid)
    actual_floor = np.exp(y_valid)
    holdout = {
        "validation_rows": len(y_valid),
        "calibration_scope": calibration_scope,
        "calibration_period": calibration_period,
        "point_mae_log": round(float(np.mean(np.abs(point_valid - y_valid))), 6),
        "point_mae_excess_pp": round(float(np.mean(np.abs(point_floor - actual_floor))), 6),
        "point_rounds": point_rounds,
        "q90_rounds": q90_rounds,
        "interval_method": FLOOR_EXCESS_INTERVAL_METHOD,
        "conformal_delta": round(delta, 6),
        "interval_coverage_holdout": round(coverage, 6),
    }
    print(f"[{tag}] 보정 delta={delta:.6f} / holdout={holdout}", flush=True)

    now = datetime.now(UTC)
    version = f"v_{now.strftime('%Y%m%d_%H%M%S_%f')[:-3]}_{tag}"
    if slot_dir is None:
        slot_dir = output_root / tag / MODEL_ID
    gen_dir = slot_dir / "generations" / version
    gen_dir.mkdir(parents=True, exist_ok=True)

    joblib.dump(point_model, gen_dir / "model.bin")
    joblib.dump(q90_model, gen_dir / "model_q90.bin")

    metadata = {
        "name": CORE4_FLOOR_MODEL_ID,
        "version": version,
        "type": CORE4_FLOOR_MODEL_TYPE,
        "model_file": "model.bin",
        "description": "4개 업종·하한율 보유 용역 공고 하한율 초과분 모델",
        "specialization": "lightgbm",
        "specialized_categories": ["Servc"],
        "required_features": features,
        "categorical_features": [c for c in CATEGORICAL_FEATURES if c in features],
        "category_levels": levels,
        "target_transform": _target_transform_metadata(),
        "interval": _interval_metadata(
            delta=delta,
            calibration_rows=len(y_valid),
            calibration_scope=calibration_scope,
            calibration_period=calibration_period,
        ),
        "training_rows": len(selected),
        "training_cutoff": train_end.isoformat(),
        "trained_at": now.isoformat(),
        "seed": SEED,
        "source_metrics": holdout,
    }
    (gen_dir / "metadata.json").write_text(
        json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    if write_live:
        (slot_dir / "LIVE").write_text(version + "\n", encoding="utf-8")
    summary = {
        "tag": tag,
        "version": version,
        "slot_dir": str(slot_dir),
        "generation_dir": str(gen_dir),
        "training_rows": len(selected),
        "training_cutoff": train_end.isoformat(),
        "holdout": holdout,
        "elapsed_seconds": round(time.perf_counter() - started, 1),
    }
    (output_root / tag).mkdir(parents=True, exist_ok=True)
    (output_root / tag / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"[{tag}] 저장 완료: {gen_dir} ({summary['elapsed_seconds']}초)", flush=True)
    return summary


def rebuild_interval(*, tag: str, output_root: Path) -> dict[str, Any]:
    """기존 점 모델과 0.9 분위 모델 파일을 복사해 위쪽 한쪽 등각 메타데이터를 다시 만듭니다."""
    started = time.perf_counter()
    _nice_ten()
    from src.ml.conformal import (
        FLOOR_EXCESS_INTERVAL_METHOD,
        one_sided_log_excess_delta,
    )
    from src.ml.features import apply_categorical_dtypes
    from src.ml.floor_excess_model import (
        CORE4_FLOOR_MODEL_ID,
        CORE4_FLOOR_TARGET_TRANSFORM,
    )

    slot_dir = output_root / tag / CORE4_FLOOR_MODEL_ID
    live = (slot_dir / "LIVE").read_text(encoding="utf-8").strip()
    source_gen = slot_dir / "generations" / live
    source_metadata = json.loads((source_gen / "metadata.json").read_text(encoding="utf-8"))
    transform = source_metadata.get("target_transform") or {}
    if transform.get("type") != CORE4_FLOOR_TARGET_TRANSFORM:
        raise RuntimeError("하한율 초과분 변환 메타데이터가 아닙니다.")
    for filename in ("model.bin", "model_q90.bin"):
        if not (source_gen / filename).is_file():
            raise FileNotFoundError(f"복사할 기존 세대 파일이 없습니다: {source_gen / filename}")

    train_end = pd.Timestamp(source_metadata["training_cutoff"])
    frame = _load_training_frame()
    selected = _select_rows(frame, train_end)
    expected_rows = int(source_metadata["training_rows"])
    if len(selected) != expected_rows:
        raise RuntimeError(
            f"학습 행 수가 메타데이터와 다릅니다: {len(selected)} != {expected_rows}"
        )
    levels = source_metadata["category_levels"]
    selected = apply_categorical_dtypes(selected, levels)
    features = list(source_metadata["required_features"])
    missing = [column for column in features if column not in selected.columns]
    if missing:
        raise RuntimeError(f"특징 컬럼이 프레임에 없습니다: {missing}")
    X = selected[features].copy()
    y_log = _log_excess_targets(selected)

    cut = int(len(X) * (1.0 - VALIDATION_SPLIT))
    val_rows = selected.iloc[cut:]
    cal_mask, calibration_scope = _calibration_mask(val_rows)
    y_valid = y_log[cut:][cal_mask]
    q90_model = joblib.load(source_gen / "model_q90.bin")
    q90_valid = np.asarray(q90_model.predict(X.iloc[cut:][cal_mask]), dtype=float)
    delta = one_sided_log_excess_delta(y_valid, q90_valid, 0.9)
    floors = val_rows["raw_lwlt"].to_numpy(dtype=float)[cal_mask]
    actuals = val_rows["winning_rate"].to_numpy(dtype=float)[cal_mask]
    coverage = _holdout_interval_metrics(
        y_valid=y_valid,
        q90_valid=q90_valid,
        delta=delta,
        floors=floors,
        actuals=actuals,
    )
    calibration_period = (
        f"validation tail last {int(VALIDATION_SPLIT * 100)}% of rows openg_dt <= "
        f"{train_end.isoformat()}, core4 three methods"
    )
    print(
        f"[{tag}] 기존 세대 {live} 복사 / 보정 delta={delta:.6f} / "
        f"검증 행 {len(y_valid):,} / 피복률 {coverage:.6f}",
        flush=True,
    )

    now = datetime.now(UTC)
    version = f"v_{now.strftime('%Y%m%d_%H%M%S_%f')[:-3]}_{tag}"
    new_gen = slot_dir / "generations" / version
    new_gen.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source_gen / "model.bin", new_gen / "model.bin")
    shutil.copy2(source_gen / "model_q90.bin", new_gen / "model_q90.bin")

    metadata = dict(source_metadata)
    metadata.pop("conformal_delta", None)
    metadata.update(
        {
            "version": version,
            "target_transform": _target_transform_metadata(),
            "interval": _interval_metadata(
                delta=delta,
                calibration_rows=len(y_valid),
                calibration_scope=calibration_scope,
                calibration_period=calibration_period,
            ),
            "interval_rebuilt_at": now.isoformat(),
            "interval_rebuild_source_generation": live,
            "interval_method": FLOOR_EXCESS_INTERVAL_METHOD,
        }
    )
    metrics = dict(source_metadata.get("source_metrics") or {})
    metrics.pop("q10_rounds", None)
    metrics.update(
        {
            "calibration_period": calibration_period,
            "calibration_scope": calibration_scope,
            "validation_rows": len(y_valid),
            "interval_method": FLOOR_EXCESS_INTERVAL_METHOD,
            "conformal_delta": round(delta, 6),
            "interval_coverage_holdout": round(coverage, 6),
        }
    )
    metadata["source_metrics"] = metrics
    (new_gen / "metadata.json").write_text(
        json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (slot_dir / "LIVE").write_text(version + "\n", encoding="utf-8")
    summary_path = output_root / tag / "summary.json"
    try:
        summary = json.loads(summary_path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        summary = {}
    summary.update(
        {
            "tag": tag,
            "version": version,
            "slot_dir": str(slot_dir),
            "generation_dir": str(new_gen),
            "training_rows": expected_rows,
            "training_cutoff": train_end.isoformat(),
            "holdout": metrics,
            "interval_rebuild_source_generation": live,
            "interval_rebuilt_at": now.isoformat(),
            "elapsed_seconds": round(time.perf_counter() - started, 1),
        }
    )
    summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[{tag}] 새 세대 저장 완료: {new_gen}", flush=True)
    return summary


AUXILIARY_SEGMENTS = (
    ("A", "2025-11-01", "2026-01-01"),
    ("B", "2026-01-01", "2026-05-26"),
    ("C", "2026-05-26", "2026-11-16"),
)


def evaluate_auxiliary_segments(*, output_path: Path) -> dict[str, Any]:
    """구간 시작 전 자료만으로 0.9 분위 모델을 학습·보정해 구간 성능을 보조 점검합니다."""
    started = time.perf_counter()
    _nice_ten()
    from src.ml.conformal import FLOOR_EXCESS_INTERVAL_METHOD, one_sided_log_excess_delta
    from src.ml.features import apply_categorical_dtypes, collect_category_levels
    from src.ml.training_config import training_features_for_category

    features = training_features_for_category("Servc")
    frame = _load_training_frame()
    segments: list[dict[str, Any]] = []
    for name, start_text, end_text in AUXILIARY_SEGMENTS:
        segment_started = time.perf_counter()
        start = pd.Timestamp(start_text)
        end = pd.Timestamp(end_text)
        base_mask = (
            frame["raw_lwlt"].notna() & frame["winning_rate"].notna() & (frame["winning_rate"] > 0)
        )
        train_rows = frame.loc[base_mask & (frame["openg_dt"] < start)].copy()
        train_rows = train_rows.sort_values("openg_dt", kind="stable").reset_index(drop=True)
        levels = collect_category_levels(train_rows)
        train_rows = apply_categorical_dtypes(train_rows, levels)
        X = train_rows[features].copy()
        y_log = _log_excess_targets(train_rows)
        q90_params = _lightgbm_params("interval", 0.9)
        q90_model, q90_rounds, _probe = _fit_operational(X, y_log, features, q90_params)
        cut = int(len(X) * (1.0 - VALIDATION_SPLIT))
        val_rows = train_rows.iloc[cut:]
        cal_mask, calibration_scope = _calibration_mask(val_rows)
        y_valid = y_log[cut:][cal_mask]
        q90_valid = np.asarray(q90_model.predict(X.iloc[cut:][cal_mask]), dtype=float)
        delta = one_sided_log_excess_delta(y_valid, q90_valid, 0.9)

        eval_mask = (
            base_mask
            & (frame["openg_dt"] >= start)
            & (frame["openg_dt"] < end)
            & frame["any4"].to_numpy(dtype=bool)
            & frame["family"].isin(["적격심사", "제한적최저가", "소액수의견적"]).to_numpy()
        )
        eval_rows = frame.loc[eval_mask].copy()
        eval_rows = apply_categorical_dtypes(eval_rows, levels)
        q90_eval = np.asarray(q90_model.predict(eval_rows[features]), dtype=float)
        floors = eval_rows["raw_lwlt"].to_numpy(dtype=float)
        actuals = eval_rows["winning_rate"].to_numpy(dtype=float)
        high = floors + np.exp(q90_eval + delta)
        coverage = float(np.mean((actuals >= floors) & (actuals <= high)))
        upward_exceedance = float(np.mean(actuals > high))
        below_floor = float(np.mean(actuals < floors))
        segments.append(
            {
                "segment": name,
                "period": [start_text, end_text],
                "train_rows": len(train_rows),
                "calibration_rows": len(y_valid),
                "calibration_scope": calibration_scope,
                "q90_rounds": q90_rounds,
                "conformal_delta": round(delta, 6),
                "eval_rows": len(eval_rows),
                "coverage": round(coverage, 6),
                "mean_width_pp": round(float(np.mean(high - floors)), 6),
                "upward_exceedance_rate": round(upward_exceedance, 6),
                "below_floor_rate": round(below_floor, 6),
                "floor_equal_rows": int(np.sum(actuals == floors)),
                "elapsed_seconds": round(time.perf_counter() - segment_started, 1),
            }
        )
        print(
            f"[aux {name}] train={len(train_rows):,} delta={delta:.6f} "
            f"eval={len(eval_rows):,} coverage={coverage:.4f} "
            f"width={float(np.mean(high - floors)):.4f}",
            flush=True,
        )
    result = {
        "method": FLOOR_EXCESS_INTERVAL_METHOD,
        "target_coverage": 0.9,
        "scale": "log_excess",
        "lower_bound": "floor_rate",
        "note": "평가 공고 1,216건을 이미 본 뒤의 보조 점검. 합격 기준이 아니며 각 구간 시작 전 자료만으로 학습·보정했다.",
        "segments": segments,
        "elapsed_seconds": round(time.perf_counter() - started, 1),
    }
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"보조 점검 저장: {output_path}", flush=True)
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description="하한율 초과분 모델 학습")
    parser.add_argument(
        "--train-end",
        default=None,
        help="학습 종료 시각(ISO, KST naive) 또는 'serving'(서빙 모델 학습 종료 시각)",
    )
    parser.add_argument("--tag", default=None, help="출력 태그 (예: comparison, production)")
    parser.add_argument("--output-root", default=str(DEFAULT_OUTPUT_ROOT))
    parser.add_argument(
        "--rebuild-interval",
        action="store_true",
        help="기존 세대의 점·0.9 분위 모델 파일을 복사해 한쪽 등각 구간 메타데이터만 다시 만든다",
    )
    parser.add_argument(
        "--auxiliary-segments",
        action="store_true",
        help="A/B/C 구간 보조 점검을 수행한다",
    )
    parser.add_argument(
        "--auxiliary-output",
        default=str(DEFAULT_OUTPUT_ROOT / "interval_20261223" / "auxiliary_segments.json"),
    )
    args = parser.parse_args()
    output_root = Path(args.output_root)
    if args.auxiliary_segments:
        evaluate_auxiliary_segments(output_path=Path(args.auxiliary_output))
        return 0
    if not args.tag:
        parser.error("--tag is required")
    if args.rebuild_interval:
        rebuild_interval(tag=args.tag, output_root=output_root)
        return 0
    if not args.train_end:
        parser.error("--train-end is required unless --rebuild-interval or --auxiliary-segments")
    train(
        train_end_value=args.train_end,
        tag=args.tag,
        output_root=output_root,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
