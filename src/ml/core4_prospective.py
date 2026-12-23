"""개찰 전 세 방식 예측 저장과 개찰 뒤 자동 채점.

학습 범위가 다른 세 방식(A, B2, C30)을 같은 학습 마감 시각·특징·목표값·
하이퍼파라미터·시드(42)·보정 방법으로 한 번만 학습하고, 시험이 끝날 때까지
다시 학습하지 않는다. 매일 정해진 시각에 아직 입찰 마감과 개찰 전인
4개 업종 하한율 모델 대상 공고에 대해서만 세 예측을 날짜별 JSONL 로
추가 저장한다. 개찰 결과가 생기면 개찰 시각보다 먼저 저장된 마지막 기록만
골라 채점하고, 1,000건에 도달했을 때 사전 고정 기준으로 한 번만 판정한다.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import math
import os
import time
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import joblib
import numpy as np
import pandas as pd
from sqlalchemy import exc as sqlalchemy_exc
from sqlalchemy import select
from sqlalchemy.orm import Session

from src.tasks.error_payload import summarize_error

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
EVIDENCE_DIR = PROJECT_ROOT / ".orca" / "evidence" / "training_scope_1223"
DEFAULT_FRAME_PATH = EVIDENCE_DIR / "frame_step1_v1.parquet"
DEFAULT_DATASET_PATH = EVIDENCE_DIR / "dataset_Servc.parquet"
DEFAULT_DATA_DIR = PROJECT_ROOT / "data" / "core4_prospective"
DEFAULT_MODEL_ROOT = PROJECT_ROOT / "data" / "core4_prospective" / "models"

ARMS: tuple[str, ...] = ("A", "B2", "C30")
ARM_DESCRIPTIONS: dict[str, str] = {
    "A": "전체 용역 학습",
    "B2": "면허 확인과 2025-07-09 이전 추정을 합친 4개 업종만 학습",
    "C30": "전체 용역 학습, 4개 업종 행 가중치 30",
}
TRAINING_CUTOFF = pd.Timestamp("2026-12-23 00:00:00")
FIRST_LICENSE_LABEL_START = pd.Timestamp("2025-07-09")
SEED = 42
VALIDATION_SPLIT = 0.2
C30_WEIGHT = 30.0
PREDICTION_SCHEMA = "core4_prospective_prediction_v1"
SCORE_SCHEMA = "core4_prospective_score_v1"
VERDICT_SCHEMA = "core4_prospective_verdict_v1"

HIT_TOLERANCE_PP = 0.5
COVERAGE_MIN = 0.88
WIDTH_RATIO_MAX = 1.05
HIT_DIFF_CI_LOWER_MIN_PP = -1.0
MIN_PAIR_SAMPLE = 30
BOOTSTRAP_SAMPLES = 2000
BOOTSTRAP_SEED = 20261223
VERDICT_ALPHA = 0.025
MIN_SCORED_FOR_VERDICT = 1000
INTERIM_SCORED_THRESHOLD = 200

PREDICTION_HOUR = 7
PREDICTION_MINUTE = 17
SCORING_HOUR = 7
SCORING_MINUTE = 47

KST = timezone(timedelta(hours=9))
CANCELLED_LABEL = "취소"


class ModelNotReadyError(RuntimeError):
    """세 방식 모델 파일이 없거나 일부만 있을 때 발생한다."""


class ModelIntegrityError(RuntimeError):
    """모델 파일의 sha256 이 metadata 해시와 다를 때 발생한다."""


def kst_now() -> datetime:
    return datetime.now(KST)


def parse_kst(value: Any) -> datetime | None:
    """ISO 문자열·datetime 을 KST 순수 datetime 으로 바꾼다."""
    if value is None:
        return None
    if isinstance(value, pd.Timestamp):
        parsed = value.to_pydatetime()
    elif isinstance(value, datetime):
        parsed = value
    else:
        text = str(value).strip()
        if not text:
            return None
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(KST).replace(tzinfo=None)
    return parsed


def format_kst(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=KST)
    return value.astimezone(KST).replace(microsecond=0).isoformat()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def data_paths(data_dir: Path = DEFAULT_DATA_DIR) -> dict[str, Path]:
    return {
        "root": data_dir,
        "predictions": data_dir / "predictions",
        "scores": data_dir / "scores.jsonl",
        "verdict": data_dir / "verdict.json",
    }


def is_cancelled_announcement(announcement: Any) -> bool:
    kind = str(getattr(announcement, "ntce_kind_nm", "") or "")
    if CANCELLED_LABEL in kind:
        return True
    raw = getattr(announcement, "raw_data", None)
    if isinstance(raw, dict):
        for key in ("cancelled", "is_cancelled", "canceled", "is_canceled"):
            if raw.get(key) is True or str(raw.get(key, "")).lower() == "true":
                return True
    return False


def is_prediction_eligible(
    now: datetime,
    deadline_at: datetime | None,
    opening_at: datetime | None,
) -> bool:
    """입찰 마감과 개찰 모두 아직 오지 않은 공고만 예측 대상이다."""
    if deadline_at is None or opening_at is None:
        return False
    return now < deadline_at and now < opening_at


def choose_scoring_record(
    records: list[dict[str, Any]],
    *,
    opening_at: datetime | None,
    deadline_at: datetime | None,
    cancelled: bool,
) -> dict[str, Any] | None:
    """개찰·마감 시각보다 먼저 저장된 마지막 기록을 고른다.

    개찰 시각과 같거나 늦은 기록, 입찰 마감 뒤에 만든 기록, 취소 공고는
    채점에서 제외한다. 개찰일이 바뀌면 호출부가 실제 개찰 시각을 넘긴다.
    """
    if cancelled or opening_at is None or deadline_at is None:
        return None
    valid: list[tuple[datetime, int, dict[str, Any]]] = []
    for index, record in enumerate(records):
        recorded_at = parse_kst(record.get("recorded_at"))
        if recorded_at is None:
            continue
        if recorded_at < opening_at and recorded_at < deadline_at:
            valid.append((recorded_at, index, record))
    if not valid:
        return None
    return max(valid, key=lambda item: (item[0], item[1]))[2]


# ---------------------------------------------------------------------------
# 학습 프레임과 세 방식


def _base_usable_mask(frame: pd.DataFrame) -> pd.Series:
    return frame["raw_lwlt"].notna() & frame["winning_rate"].notna() & (frame["winning_rate"] > 0)


def load_frame(
    frame_path: Path = DEFAULT_FRAME_PATH,
    dataset_path: Path | None = DEFAULT_DATASET_PATH,
) -> pd.DataFrame:
    frame = pd.read_parquet(frame_path)
    if "bid_ntce_nm" not in frame.columns and dataset_path is not None:
        dataset = pd.read_parquet(dataset_path, columns=["bid_ntce_no", "openg_dt", "bid_ntce_nm"])
        same_rows = len(dataset) == len(frame) and bool(
            (
                dataset["bid_ntce_no"].astype(str).to_numpy()
                == frame["bid_ntce_no"].astype(str).to_numpy()
            ).all()
        )
        if not same_rows:
            raise ValueError("프레임과 데이터셋의 행 순서가 일치하지 않습니다.")
        frame = frame.copy()
        frame["bid_ntce_nm"] = dataset["bid_ntce_nm"].to_numpy()
    return frame


def estimate_core4_industries(frame: pd.DataFrame) -> pd.DataFrame:
    clsfc = frame["clsfc_nm"].fillna("").astype(str)
    notice = frame.get("bid_ntce_nm", pd.Series("", index=frame.index)).fillna("").astype(str)
    est_dispatch = clsfc.isin(["인력공급서비스"]) & notice.str.contains("파견", regex=False)
    est_security = clsfc.isin(["시설물경비서비스", "경호서비스"]) & notice.str.contains(
        "경비", regex=False
    )
    est_sanitation = clsfc.isin(
        ["건물청소서비스", "기타청소서비스", "소독서비스"]
    ) & notice.str.contains("청소|미화|위생관리", regex=True)
    est_job = pd.Series(False, index=frame.index, dtype=bool)
    result = pd.DataFrame(
        {
            "est_dispatch": est_dispatch.astype(bool),
            "est_security": est_security.astype(bool),
            "est_sanitation": est_sanitation.astype(bool),
            "est_job_placement": est_job,
        },
        index=frame.index,
    )
    result["est_any4"] = result[["est_dispatch", "est_security", "est_sanitation"]].any(axis=1)
    return result


def prepare_core4_columns(frame: pd.DataFrame) -> pd.DataFrame:
    prepared = frame.copy()
    estimates = estimate_core4_industries(prepared)
    for column in estimates.columns:
        prepared[column] = estimates[column].to_numpy()
    confirmed = prepared["any4"].astype(bool)
    openg = pd.to_datetime(prepared["openg_dt"])
    estimated = estimates["est_any4"].astype(bool) & (openg < FIRST_LICENSE_LABEL_START)
    prepared["confirmed_core4"] = confirmed.to_numpy()
    prepared["estimated_core4"] = estimated.to_numpy()
    prepared["combined_core4"] = (confirmed | estimated).to_numpy()
    return prepared


def arm_training_rows(
    frame: pd.DataFrame,
    arm: str,
) -> tuple[pd.DataFrame, np.ndarray | None]:
    combined = frame["combined_core4"].astype(bool)
    if arm == "A":
        return frame.reset_index(drop=True), None
    if arm == "B2":
        return frame.loc[combined].reset_index(drop=True), None
    if arm == "C30":
        weights = np.where(combined.to_numpy(dtype=bool), C30_WEIGHT, 1.0)
        return frame.reset_index(drop=True), weights
    raise ValueError(f"알 수 없는 방식: {arm}")


def _log_excess_targets(rows: pd.DataFrame) -> np.ndarray:
    from src.ml.floor_excess_model import log_excess_target

    return np.asarray(
        [
            log_excess_target(winning_rate, floor_rate)
            for winning_rate, floor_rate in zip(
                rows["winning_rate"].to_numpy(dtype=float),
                rows["raw_lwlt"].to_numpy(dtype=float),
                strict=True,
            )
        ],
        dtype=float,
    )


def _lightgbm_params(objective: str, alpha: float) -> dict[str, Any]:
    from src.ml.training_config import CATEGORY_HYPERPARAMS, LGB_BASE_PARAMS

    if objective == "point":
        params: dict[str, Any] = {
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
    params["n_jobs"] = 4
    return params


def _fit_operational_weighted(
    X: pd.DataFrame,
    y: np.ndarray,
    features: list[str],
    params: dict[str, Any],
    sample_weight: np.ndarray | None = None,
) -> tuple[Any, dict[str, int]]:
    import lightgbm as lgb

    categoricals = [
        column for column in X.columns if column in features and str(X[column].dtype) == "category"
    ]
    cut = int(len(X) * (1.0 - VALIDATION_SPLIT))
    best_point = int(params.get("n_estimators", 0))
    full_weight = None if sample_weight is None else np.asarray(sample_weight, dtype=float)
    if 0 < cut < len(X):
        probe = lgb.LGBMRegressor(**params)
        fit_kwargs: dict[str, Any] = {
            "eval_set": [(X.iloc[cut:], y[cut:])],
            "categorical_feature": categoricals,
            "callbacks": [lgb.early_stopping(10, verbose=False)],
        }
        if full_weight is not None:
            fit_kwargs["sample_weight"] = full_weight[:cut]
            fit_kwargs["eval_sample_weight"] = [full_weight[cut:]]
        probe.fit(X.iloc[:cut], y[:cut], **fit_kwargs)
        best_point = int(getattr(probe, "best_iteration_", 0) or best_point)
        del probe
    effective = {**params, "n_estimators": best_point}
    model = lgb.LGBMRegressor(**effective)
    if full_weight is None:
        model.fit(X, y, categorical_feature=categoricals)
    else:
        model.fit(X, y, sample_weight=full_weight, categorical_feature=categoricals)
    return model, {"best_iteration": best_point}


def _three_method_scope_mask(rows: pd.DataFrame) -> np.ndarray:
    return (
        rows["any4"].to_numpy(dtype=bool)
        & rows["family"].isin(["적격심사", "제한적최저가", "소액수의견적"]).to_numpy()
    )


def _calibration_rows_from_training(
    train_full: pd.DataFrame,
) -> tuple[pd.DataFrame, str]:
    split_at = int(len(train_full) * (1.0 - VALIDATION_SPLIT))
    val_rows = train_full.iloc[split_at:]
    scope_mask = _three_method_scope_mask(val_rows)
    if int(scope_mask.sum()) >= 200:
        return val_rows.loc[scope_mask].reset_index(drop=True), "core4_three_methods"
    return val_rows.reset_index(drop=True), "all_floor_servc"


def _max_rss_mb() -> float | None:
    """최고 상주 메모리(MB)를 돌려줍니다. 측정할 수 없으면 None 입니다."""
    try:
        import resource
    except ImportError:
        return None
    try:
        value = float(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
    except (AttributeError, OSError):
        return None
    # Linux 는 KiB, macOS 는 바이트 단위입니다.
    if value > 10_000_000:
        return round(value / (1024.0 * 1024.0), 2)
    return round(value / 1024.0, 2)


def train_arm(
    train_full: pd.DataFrame,
    arm: str,
    features: list[str],
) -> tuple[Any, Any, dict[str, Any]]:
    """한 방식의 점 예측·0.9 분위 모델과 메타데이터를 만든다."""
    from src.ml.conformal import one_sided_log_excess_delta
    from src.ml.features import apply_categorical_dtypes, collect_category_levels

    arm_rows, weights = arm_training_rows(train_full, arm)
    if arm_rows.empty:
        raise ValueError(f"방식 {arm} 의 학습 행이 없습니다.")
    levels = collect_category_levels(arm_rows)
    arm_X = apply_categorical_dtypes(arm_rows, levels)[features].copy()
    arm_y = _log_excess_targets(arm_rows)

    calibration_rows, calibration_scope = _calibration_rows_from_training(train_full)
    calibration_X = apply_categorical_dtypes(calibration_rows, levels)[features].copy()
    calibration_y = _log_excess_targets(calibration_rows)

    started = time.time()
    point_params = _lightgbm_params("point", 0.5)
    q90_params = _lightgbm_params("q90", 0.9)
    point_model, point_info = _fit_operational_weighted(
        arm_X, arm_y, features, point_params, weights
    )
    q90_model, q90_info = _fit_operational_weighted(arm_X, arm_y, features, q90_params, weights)
    q90_calibration = np.asarray(q90_model.predict(calibration_X), dtype=float)
    delta = one_sided_log_excess_delta(calibration_y, q90_calibration)
    elapsed = round(time.time() - started, 2)
    metadata: dict[str, Any] = {
        "schema_version": "core4_prospective_model_v1",
        "arm": arm,
        "description": ARM_DESCRIPTIONS[arm],
        "training_cutoff": str(TRAINING_CUTOFF),
        "seed": SEED,
        "validation_split": VALIDATION_SPLIT,
        "features": list(features),
        "category_levels": levels,
        "train_rows": len(arm_rows),
        "core4_rows": int(arm_rows["combined_core4"].astype(bool).sum()),
        "estimated_core4_rows": int(arm_rows["estimated_core4"].astype(bool).sum()),
        "arm_weight": None if weights is None else C30_WEIGHT,
        "calibration_rows": len(calibration_rows),
        "calibration_scope": calibration_scope,
        "conformal_delta": float(delta),
        "best_iteration_point": int(point_info["best_iteration"]),
        "best_iteration_q90": int(q90_info["best_iteration"]),
        "elapsed_seconds": elapsed,
        "max_rss_mb": _max_rss_mb(),
        "target": "log(max(winning_rate - lwlt_rate, 0.001))",
        "interval": {
            "calibrated": True,
            "method": "one_sided_log_excess_q90",
            "quantiles": [0.9],
            "target_coverage": 0.9,
            "conformal_delta": round(float(delta), 6),
            "lower_bound": "floor_rate",
        },
    }
    return point_model, q90_model, metadata


def prepare_training_frame(
    frame_path: Path = DEFAULT_FRAME_PATH,
    dataset_path: Path = DEFAULT_DATASET_PATH,
    cutoff: pd.Timestamp = TRAINING_CUTOFF,
) -> pd.DataFrame:
    raw = load_frame(frame_path, dataset_path)
    prepared = prepare_core4_columns(raw)
    openg = pd.to_datetime(prepared["openg_dt"])
    mask = _base_usable_mask(prepared) & (openg < cutoff)
    return prepared.loc[mask].sort_values("openg_dt").reset_index(drop=True)


def train_all_arms(
    *,
    model_root: Path = DEFAULT_MODEL_ROOT,
    frame_path: Path = DEFAULT_FRAME_PATH,
    dataset_path: Path = DEFAULT_DATASET_PATH,
) -> dict[str, Any]:
    """세 방식을 한 번만 학습해 저장한다. 이미 있으면 다시 학습하지 않는다."""
    root = Path(model_root)
    existing = [arm for arm in ARMS if (root / arm / "metadata.json").exists()]
    if existing:
        raise FileExistsError(
            f"이미 학습한 방식이 있어 다시 학습하지 않습니다: {', '.join(existing)}"
        )
    from src.ml.training_config import training_features_for_category

    features = training_features_for_category("Servc")
    train_full = prepare_training_frame(frame_path, dataset_path)
    if train_full.empty:
        raise ValueError("학습 마감 시각 이전의 사용 가능한 행이 없습니다.")
    frame_sha = sha256_file(Path(frame_path))
    dataset_sha = sha256_file(Path(dataset_path))
    summary: dict[str, Any] = {
        "training_cutoff": str(TRAINING_CUTOFF),
        "frame_path": str(frame_path),
        "dataset_path": str(dataset_path),
        "frame_sha256": frame_sha,
        "dataset_sha256": dataset_sha,
        "features": features,
        "arms": {},
    }
    for arm in ARMS:
        point_model, q90_model, metadata = train_arm(train_full, arm, features)
        arm_dir = root / arm
        arm_dir.mkdir(parents=True, exist_ok=True)
        point_path = arm_dir / "model.bin"
        q90_path = arm_dir / "model_q90.bin"
        joblib.dump(point_model, point_path)
        joblib.dump(q90_model, q90_path)
        metadata.update(
            {
                "frame_sha256": frame_sha,
                "dataset_sha256": dataset_sha,
                "model_sha256": sha256_file(point_path),
                "q90_sha256": sha256_file(q90_path),
                "total_train_rows_before_arm": len(train_full),
            }
        )
        (arm_dir / "metadata.json").write_text(
            json.dumps(metadata, ensure_ascii=False, indent=2, sort_keys=True),
            encoding="utf-8",
        )
        summary["arms"][arm] = {
            "train_rows": metadata["train_rows"],
            "core4_rows": metadata["core4_rows"],
            "calibration_rows": metadata["calibration_rows"],
            "conformal_delta": metadata["conformal_delta"],
            "elapsed_seconds": metadata["elapsed_seconds"],
            "max_rss_mb": metadata["max_rss_mb"],
            "model_sha256": metadata["model_sha256"],
            "q90_sha256": metadata["q90_sha256"],
        }
        del point_model, q90_model
    return summary


def models_ready(model_root: Path = DEFAULT_MODEL_ROOT) -> bool:
    root = Path(model_root)
    return all(
        (root / arm / "metadata.json").exists()
        and (root / arm / "model.bin").exists()
        and (root / arm / "model_q90.bin").exists()
        for arm in ARMS
    )


def missing_model_components(model_root: Path = DEFAULT_MODEL_ROOT) -> list[str]:
    root = Path(model_root)
    missing: list[str] = []
    for arm in ARMS:
        for name in ("metadata.json", "model.bin", "model_q90.bin"):
            path = root / arm / name
            if not path.is_file():
                missing.append(str(path))
    return missing


def load_arm_models(model_root: Path = DEFAULT_MODEL_ROOT) -> dict[str, dict[str, Any]]:
    missing = missing_model_components(model_root)
    if missing:
        raise ModelNotReadyError("세 방식 모델 파일이 준비되지 않았습니다: " + ", ".join(missing))
    root = Path(model_root)
    loaded: dict[str, dict[str, Any]] = {}
    for arm in ARMS:
        arm_dir = root / arm
        metadata = json.loads((arm_dir / "metadata.json").read_text(encoding="utf-8"))
        for filename, hash_key in (
            ("model.bin", "model_sha256"),
            ("model_q90.bin", "q90_sha256"),
        ):
            model_path = arm_dir / filename
            expected = str(metadata.get(hash_key) or "")
            actual = sha256_file(model_path)
            if not expected or actual != expected:
                raise ModelIntegrityError(
                    f"방식 {arm} {filename} 해시가 metadata 와 다릅니다: "
                    f"expected={expected or 'missing'} actual={actual}"
                )
        loaded[arm] = {
            "metadata": metadata,
            "point_model": joblib.load(arm_dir / "model.bin"),
            "q90_model": joblib.load(arm_dir / "model_q90.bin"),
        }
    return loaded


def predict_arm(
    loaded_arm: dict[str, Any],
    feature_map: dict[str, Any],
    floor_rate: float,
) -> dict[str, float]:
    from src.ml.features import apply_categorical_dtypes, prepare_input_frame

    metadata = loaded_arm["metadata"]
    features = list(metadata["features"])
    frame = prepare_input_frame(feature_map, features, defaults=feature_map)
    frame = apply_categorical_dtypes(frame, metadata.get("category_levels"))
    raw_point = float(np.asarray(loaded_arm["point_model"].predict(frame)).reshape(-1)[0])
    raw_q90 = float(np.asarray(loaded_arm["q90_model"].predict(frame)).reshape(-1)[0])
    delta = float(metadata["conformal_delta"])
    point = max(float(floor_rate), float(floor_rate) + math.exp(raw_point))
    low = float(floor_rate)
    high = max(point, low + math.exp(raw_q90 + delta))
    return {"point": round(point, 6), "low": round(low, 6), "high": round(high, 6)}


def predict_all_arms(
    loaded: dict[str, dict[str, Any]],
    feature_map: dict[str, Any],
    floor_rate: float,
) -> dict[str, dict[str, float]]:
    return {arm: predict_arm(loaded[arm], feature_map, floor_rate) for arm in ARMS}


# ---------------------------------------------------------------------------
# 운영 모델 참고값


def load_operational_model() -> tuple[Any | None, str | None]:
    """운영 중인 4개 업종 하한율 모델을 있으면 읽는다. 없으면 (None, None)."""
    slot = PROJECT_ROOT / "data" / "model_files" / "servc_core4_floor_v1"
    if not slot.exists():
        return None, None
    try:
        from src.ml.floor_excess_model import FloorExcessModelWrapper
        from src.ml.serving_tree import resolve_serving_tree

        tree = resolve_serving_tree(slot)
        metadata_path = tree / "metadata.json"
        if not metadata_path.exists():
            return None, None
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        wrapper = FloorExcessModelWrapper(str(tree), metadata)
        generation = str(
            metadata.get("generation_id")
            or metadata.get("version")
            or (slot / "LIVE").read_text(encoding="utf-8").strip()
        )
        return wrapper, generation
    except Exception as exc:
        logger.warning("운영 모델 로드 실패: %s", summarize_error(exc))
        return None, None


def operational_prediction(
    wrapper: Any | None,
    feature_map: dict[str, Any],
) -> tuple[float, float, float] | None:
    if wrapper is None:
        return None
    try:
        from src.ml.features import prepare_input_frame

        columns = wrapper.get_serving_columns()
        frame = prepare_input_frame(feature_map, columns, defaults=feature_map)
        frame.attrs["feature_defaults"] = feature_map
        point = float(wrapper.predict(frame))
        interval = wrapper.predict_interval(frame)
        if interval is None:
            return (round(point, 6), None, None)  # type: ignore[return-value]
        low, high = interval
        return (round(point, 6), round(float(low), 6), round(float(high), 6))
    except Exception as exc:
        logger.warning("운영 모델 예측 실패: %s", summarize_error(exc))
        return None


# ---------------------------------------------------------------------------
# 개찰 전 예측 저장


def _serve_fallback_features(bid: Any, db: Session) -> tuple[dict[str, Any], float, str]:
    from src.app.services.basis_amounts import resolve_base_amount

    resolution = resolve_base_amount(db, bid)
    reference_amount = float(resolution.amount or 0)
    try:
        from src.app.api.v1.predictions import build_serving_features

        features = build_serving_features(bid, db, reference_amount)
        feature_source = "serving"
    except Exception as exc:
        logger.warning("서빙 특징 생성 실패, 대체 특징 사용: %s", summarize_error(exc))
        from src.ml.dataset import announcement_feature_payload
        from src.ml.features import build_feature_dict

        payload = {
            **announcement_feature_payload(bid),
            "title": bid.bid_ntce_nm or "",
            "bid_ntce_nm": bid.bid_ntce_nm or "",
            "category": bid.category or "",
            "presmpt_prce": float(bid.presmpt_prce or reference_amount or 0.0),
            "presmptPrce": float(bid.presmpt_prce or reference_amount or 0.0),
            "real_budget": float(bid.presmpt_prce or reference_amount or 0.0),
            "bid_ntce_dt": bid.bid_ntce_dt,
            "bid_clse_dt": bid.bid_clse_dt,
            "openg_dt": bid.openg_dt,
        }
        features = {**payload, **build_feature_dict(payload, db)}
        feature_source = "fallback"
    return features, reference_amount, feature_source


def _floor_rate_from_bid(bid: Any, features: dict[str, Any]) -> float | None:
    from src.app.services.prediction_applicability import lowest_bid_floor_terms

    _method_code, floor_rate = lowest_bid_floor_terms(dict(bid.raw_data or {}))
    if floor_rate is None:
        raw = features.get("lwlt_rate")
        if raw is None:
            return None
        try:
            floor_rate = float(raw)
        except (TypeError, ValueError):
            return None
    if floor_rate is None or float(floor_rate) <= 0:
        return None
    return float(floor_rate)


def select_eligible_announcements(
    db: Session,
    now: datetime,
) -> list[Any]:
    from src.app.models.bids import BidAnnouncement
    from src.ml.floor_excess_model import core4_floor_applicable

    stmt = (
        select(BidAnnouncement)
        .where(BidAnnouncement.category == "Servc")
        .where(BidAnnouncement.openg_dt.is_not(None))
        .where(BidAnnouncement.bid_clse_dt.is_not(None))
        .where(BidAnnouncement.openg_dt > now)
        .where(BidAnnouncement.bid_clse_dt > now)
        .order_by(BidAnnouncement.openg_dt, BidAnnouncement.id)
    )
    selected: list[Any] = []
    seen_keys: set[tuple[str, str]] = set()
    for bid in db.scalars(stmt).all():
        if is_cancelled_announcement(bid):
            continue
        key = (str(bid.bid_ntce_no), str(bid.bid_ntce_ord))
        if key in seen_keys:
            continue
        if not core4_floor_applicable(
            category=bid.category,
            raw_data=bid.raw_data,
            db=db,
            bid_ntce_no=bid.bid_ntce_no,
            bid_ntce_ord=bid.bid_ntce_ord,
        ):
            continue
        seen_keys.add(key)
        selected.append(bid)
    return selected


def build_prediction_records(
    bids: list[Any],
    db: Session,
    *,
    loaded: dict[str, dict[str, Any]],
    now: datetime,
    clock: Callable[[], datetime] | None = None,
    operational_wrapper: Any | None = None,
    operational_generation: str | None = None,
    model_hashes: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """저장 직전 시계로 recorded_at 을 찍고 그 시각에 이미 마감·개찰된 공고는 뺀다."""
    records: list[dict[str, Any]] = []
    hashes = model_hashes or {
        arm: str(loaded[arm]["metadata"].get("model_sha256", "")) for arm in ARMS
    }
    current_clock = clock or kst_now
    start_now = parse_kst(now) or now
    for bid in bids:
        deadline = parse_kst(bid.bid_clse_dt)
        opening = parse_kst(bid.openg_dt)
        if not is_prediction_eligible(start_now, deadline, opening):
            continue
        features, reference_amount, feature_source = _serve_fallback_features(bid, db)
        floor_rate = _floor_rate_from_bid(bid, features)
        if floor_rate is None:
            continue
        predictions = predict_all_arms(loaded, features, floor_rate)
        op_point = operational_prediction(operational_wrapper, features)
        recorded_at = parse_kst(current_clock()) or start_now
        if not is_prediction_eligible(recorded_at, deadline, opening):
            continue
        operational: dict[str, Any] | None = None
        if op_point is not None and operational_wrapper is not None:
            operational = {
                "model_id": "servc_core4_floor_v1",
                "generation_id": operational_generation,
                "point": op_point[0],
                "low": op_point[1],
                "high": op_point[2],
            }
        records.append(
            {
                "schema": PREDICTION_SCHEMA,
                "recorded_at": format_kst(recorded_at),
                "run_date": recorded_at.strftime("%Y-%m-%d"),
                "bid_ntce_no": str(bid.bid_ntce_no),
                "bid_ntce_ord": str(bid.bid_ntce_ord),
                "category": "Servc",
                "bid_ntce_nm": bid.bid_ntce_nm,
                "bid_clse_dt": format_kst(deadline) if deadline else None,
                "expected_openg_dt": format_kst(opening) if opening else None,
                "floor_rate": round(floor_rate, 6),
                "base_amount": reference_amount,
                "feature_source": feature_source,
                "model_hashes": hashes,
                "predictions": predictions,
                "operational": operational,
            }
        )
    return records


def _parse_jsonl_line(raw: bytes) -> Any:
    return json.loads(raw.decode("utf-8"))


def _persist_truncated_tail(sidecar: Path, tail: bytes) -> None:
    try:
        existing = sidecar.read_bytes()
    except FileNotFoundError:
        existing = b""
    if existing.endswith(tail):
        return
    with sidecar.open("ab") as handle:
        if existing and not existing.endswith(b"\n"):
            handle.write(b"\n")
        handle.write(tail)
        handle.flush()
        os.fsync(handle.fileno())


def _recover_truncated_jsonl_tail(path: Path, prefix: bytes, tail: bytes) -> None:
    sidecar = path.with_name(path.name + ".truncated")
    _persist_truncated_tail(sidecar, tail)
    with path.open("r+b") as handle:
        handle.truncate(len(prefix))
        handle.flush()
        os.fsync(handle.fileno())


def _read_jsonl_records(path: Path) -> list[Any]:
    """JSONL 을 읽고, 줄바꿈 없이 잘린 마지막 줄만 옆 파일에 보존한 뒤 제거한다."""
    data = path.read_bytes()
    if not data:
        return []
    if data.endswith(b"\n"):
        completed_lines = data[:-1].split(b"\n")
        tail = b""
        has_tail = False
    else:
        parts = data.split(b"\n")
        completed_lines = parts[:-1]
        tail = parts[-1]
        has_tail = True
    records: list[Any] = []
    for raw in completed_lines:
        if not raw.strip():
            continue
        records.append(_parse_jsonl_line(raw))
    if not has_tail or not tail.strip():
        return records
    try:
        records.append(_parse_jsonl_line(tail))
    except (UnicodeDecodeError, json.JSONDecodeError):
        prefix = data[: len(data) - len(tail)]
        _recover_truncated_jsonl_tail(path, prefix, tail)
    return records


def _append_jsonl_records(target: Path, records: list[dict[str, Any]]) -> None:
    if target.exists() and target.stat().st_size > 0:
        _read_jsonl_records(target)
        needs_newline = not target.read_bytes().endswith(b"\n")
    else:
        needs_newline = False
    with target.open("ab") as handle:
        if needs_newline:
            handle.write(b"\n")
        for record in records:
            line = json.dumps(record, ensure_ascii=False, sort_keys=True).encode("utf-8")
            handle.write(line + b"\n")
        handle.flush()
        os.fsync(handle.fileno())


def append_predictions(
    records: list[dict[str, Any]],
    *,
    data_dir: Path = DEFAULT_DATA_DIR,
    run_date: str | None = None,
) -> Path:
    if not records:
        raise ValueError("저장할 예측 기록이 없습니다.")
    date_label = run_date or str(records[0]["run_date"])
    paths = data_paths(data_dir)
    paths["predictions"].mkdir(parents=True, exist_ok=True)
    target = paths["predictions"] / f"{date_label}.jsonl"
    _append_jsonl_records(target, records)
    return target


def load_prediction_records(data_dir: Path = DEFAULT_DATA_DIR) -> list[dict[str, Any]]:
    predictions_dir = data_paths(data_dir)["predictions"]
    if not predictions_dir.exists():
        return []
    records: list[dict[str, Any]] = []
    for path in sorted(predictions_dir.glob("*.jsonl")):
        for record in _read_jsonl_records(path):
            record["_source_file"] = path.name
            records.append(record)
    return records


def group_prediction_records(
    records: list[dict[str, Any]],
) -> dict[tuple[str, str], list[dict[str, Any]]]:
    grouped: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for record in records:
        key = (str(record["bid_ntce_no"]), str(record["bid_ntce_ord"]))
        grouped.setdefault(key, []).append(record)
    return grouped


# ---------------------------------------------------------------------------
# 개찰 뒤 채점


def score_arm_record(
    record: dict[str, Any],
    *,
    actual_rate: float,
    floor_rate: float,
) -> dict[str, Any]:
    predictions = record["predictions"]
    per_arm: dict[str, Any] = {}
    for arm in ARMS:
        prediction = predictions[arm]
        point = float(prediction["point"])
        low = float(prediction["low"])
        high = float(prediction["high"])
        error = abs(point - actual_rate)
        per_arm[arm] = {
            "point": point,
            "low": low,
            "high": high,
            "abs_error": round(error, 6),
            "hit_05": error <= HIT_TOLERANCE_PP,
            "covered": low <= actual_rate <= high,
            "below_floor": point < floor_rate - 1e-9 or low < floor_rate - 1e-9,
        }
    return per_arm


def append_scores(
    scores: list[dict[str, Any]],
    *,
    data_dir: Path = DEFAULT_DATA_DIR,
) -> Path:
    if not scores:
        raise ValueError("저장할 채점 기록이 없습니다.")
    paths = data_paths(data_dir)
    paths["root"].mkdir(parents=True, exist_ok=True)
    target = paths["scores"]
    _append_jsonl_records(target, scores)
    return target


def load_scored_records(data_dir: Path = DEFAULT_DATA_DIR) -> list[dict[str, Any]]:
    target = data_paths(data_dir)["scores"]
    if not target.exists():
        return []
    seen: set[tuple[str, str]] = set()
    rows: list[dict[str, Any]] = []
    for row in _read_jsonl_records(target):
        key = (str(row["bid_ntce_no"]), str(row["bid_ntce_ord"]))
        if key in seen:
            continue
        seen.add(key)
        rows.append(row)
    return rows


def collect_due_scoring_targets(
    db: Session,
    grouped: dict[tuple[str, str], list[dict[str, Any]]],
    scored_keys: set[tuple[str, str]],
    now: datetime,
) -> list[dict[str, Any]]:
    from src.app.models.bids import BidAnnouncement, BidResult

    targets: list[dict[str, Any]] = []
    for key, records in grouped.items():
        if key in scored_keys:
            continue
        bid_ntce_no, bid_ntce_ord = key
        announcement = db.scalars(
            select(BidAnnouncement)
            .where(BidAnnouncement.bid_ntce_no == bid_ntce_no)
            .where(BidAnnouncement.bid_ntce_ord == bid_ntce_ord)
            .order_by(BidAnnouncement.id.desc())
            .limit(1)
        ).first()
        result = db.scalars(
            select(BidResult)
            .where(BidResult.bid_ntce_no == bid_ntce_no)
            .where(BidResult.bid_ntce_ord == bid_ntce_ord)
            .where(BidResult.sucsf_bid_rate.is_not(None))
            .order_by(BidResult.rl_openg_dt.desc(), BidResult.id.desc())
            .limit(1)
        ).first()
        if result is None or announcement is None or result.sucsf_bid_rate is None:
            continue
        actual_rate = float(result.sucsf_bid_rate)
        if not math.isfinite(actual_rate) or actual_rate <= 0:
            continue
        opening_at = parse_kst(result.rl_openg_dt) or parse_kst(announcement.openg_dt)
        deadline_at = parse_kst(announcement.bid_clse_dt)
        if opening_at is None or deadline_at is None:
            continue
        if now < opening_at:
            continue
        cancelled = is_cancelled_announcement(announcement)
        chosen = choose_scoring_record(
            records,
            opening_at=opening_at,
            deadline_at=deadline_at,
            cancelled=cancelled,
        )
        if chosen is None:
            continue
        targets.append(
            {
                "key": key,
                "record": chosen,
                "actual_rate": actual_rate,
                "floor_rate": float(chosen["floor_rate"]),
                "opening_at": opening_at,
                "deadline_at": deadline_at,
                "opening_changed": (parse_kst(chosen.get("expected_openg_dt")) != opening_at),
            }
        )
    return targets


def score_due_targets(
    targets: list[dict[str, Any]],
    *,
    now: datetime,
) -> list[dict[str, Any]]:
    scores: list[dict[str, Any]] = []
    for target in targets:
        record = target["record"]
        key = target["key"]
        per_arm = score_arm_record(
            record,
            actual_rate=float(target["actual_rate"]),
            floor_rate=float(target["floor_rate"]),
        )
        scores.append(
            {
                "schema": SCORE_SCHEMA,
                "scored_at": format_kst(now),
                "bid_ntce_no": key[0],
                "bid_ntce_ord": key[1],
                "category": "Servc",
                "prediction_recorded_at": record["recorded_at"],
                "actual_rate": round(float(target["actual_rate"]), 6),
                "floor_rate": round(float(target["floor_rate"]), 6),
                "opening_at": format_kst(target["opening_at"]),
                "opening_changed": bool(target["opening_changed"]),
                "predictions": per_arm,
            }
        )
    return scores


# ---------------------------------------------------------------------------
# 집계와 판정


def _bootstrap_ci(
    values: np.ndarray,
    *,
    rounds: int = BOOTSTRAP_SAMPLES,
    seed: int = BOOTSTRAP_SEED,
    alpha: float = VERDICT_ALPHA,
) -> tuple[float, float]:
    array = np.asarray(values, dtype=float)
    if len(array) == 0:
        return (float("nan"), float("nan"))
    rng = np.random.default_rng(seed)
    indices = rng.integers(0, len(array), size=(rounds, len(array)))
    means = array[indices].mean(axis=1)
    low, high = np.quantile(means, [alpha / 2.0, 1.0 - alpha / 2.0])
    return (float(low), float(high))


def _arm_arrays(scores: list[dict[str, Any]], arm: str) -> dict[str, np.ndarray]:
    return {
        "actual": np.asarray([float(row["actual_rate"]) for row in scores], dtype=float),
        "floor": np.asarray([float(row["floor_rate"]) for row in scores], dtype=float),
        "point": np.asarray(
            [float(row["predictions"][arm]["point"]) for row in scores], dtype=float
        ),
        "low": np.asarray([float(row["predictions"][arm]["low"]) for row in scores], dtype=float),
        "high": np.asarray([float(row["predictions"][arm]["high"]) for row in scores], dtype=float),
    }


def summarize_arm(scores: list[dict[str, Any]], arm: str) -> dict[str, Any]:
    arrays = _arm_arrays(scores, arm)
    if len(scores) == 0:
        return {"arm": arm, "n": 0}
    error = np.abs(arrays["point"] - arrays["actual"])
    return {
        "arm": arm,
        "n": len(scores),
        "mae_pp": round(float(error.mean()), 6),
        "hit_rate_05": round(float((error <= HIT_TOLERANCE_PP).mean()), 6),
        "coverage": round(
            float(
                ((arrays["actual"] >= arrays["low"]) & (arrays["actual"] <= arrays["high"])).mean()
            ),
            6,
        ),
        "mean_width_pp": round(float((arrays["high"] - arrays["low"]).mean()), 6),
        "below_floor_count": int(
            (
                (arrays["point"] < arrays["floor"] - 1e-9)
                | (arrays["low"] < arrays["floor"] - 1e-9)
            ).sum()
        ),
    }


def paired_comparison_arm(
    scores: list[dict[str, Any]],
    candidate_arm: str,
    *,
    base_arm: str = "A",
    bootstrap_rounds: int = BOOTSTRAP_SAMPLES,
    bootstrap_seed: int = BOOTSTRAP_SEED,
) -> dict[str, Any]:
    """A 와 후보의 같은 공고 짝 비교를 97.5% 구간과 고정 기준으로 판정한다."""
    base = _arm_arrays(scores, base_arm)
    candidate = _arm_arrays(scores, candidate_arm)
    actual = base["actual"]
    base_error = np.abs(base["point"] - actual)
    candidate_error = np.abs(candidate["point"] - actual)
    diff_error = candidate_error - base_error
    mean_diff = float(diff_error.mean()) if len(diff_error) else float("nan")
    error_ci_low, error_ci_high = _bootstrap_ci(
        diff_error, rounds=bootstrap_rounds, seed=bootstrap_seed
    )

    base_hit = (base_error <= HIT_TOLERANCE_PP).astype(float)
    candidate_hit = (candidate_error <= HIT_TOLERANCE_PP).astype(float)
    diff_hit = candidate_hit - base_hit
    hit_ci_low, hit_ci_high = _bootstrap_ci(diff_hit, rounds=bootstrap_rounds, seed=bootstrap_seed)

    base_coverage = (
        float(((actual >= base["low"]) & (actual <= base["high"])).mean())
        if len(scores)
        else float("nan")
    )
    candidate_coverage = (
        float(((actual >= candidate["low"]) & (actual <= candidate["high"])).mean())
        if len(scores)
        else float("nan")
    )
    base_width = float((base["high"] - base["low"]).mean()) if len(scores) else float("nan")
    candidate_width = (
        float((candidate["high"] - candidate["low"]).mean()) if len(scores) else float("nan")
    )
    width_ratio = candidate_width / base_width if base_width else float("nan")
    below_floor = int(
        (
            (candidate["point"] < candidate["floor"] - 1e-9)
            | (candidate["low"] < candidate["floor"] - 1e-9)
        ).sum()
    )
    criteria = {
        "abs_error_ci97_5_upper_below_zero": bool(
            math.isfinite(error_ci_high) and mean_diff < 0.0 and error_ci_high < 0.0
        ),
        "hit_rate_diff_ci97_5_lower_ge_minus_1pp": bool(
            math.isfinite(hit_ci_low) and hit_ci_low * 100.0 >= HIT_DIFF_CI_LOWER_MIN_PP
        ),
        "coverage_ge_0_88": bool(
            math.isfinite(candidate_coverage) and candidate_coverage >= COVERAGE_MIN
        ),
        "width_ratio_le_1_05": bool(math.isfinite(width_ratio) and width_ratio <= WIDTH_RATIO_MAX),
        "below_floor_count_zero": bool(below_floor == 0),
    }
    enough = len(scores) >= MIN_PAIR_SAMPLE
    return {
        "n": len(scores),
        "base_arm": base_arm,
        "candidate_arm": candidate_arm,
        "mean_abs_error_diff_pp": round(mean_diff, 6),
        "abs_error_diff_ci97_5_pp": [round(error_ci_low, 6), round(error_ci_high, 6)],
        "base_hit_rate_05": round(float(base_hit.mean()), 6) if len(scores) else None,
        "candidate_hit_rate_05": round(float(candidate_hit.mean()), 6) if len(scores) else None,
        "hit_rate_diff_pp": round(float(diff_hit.mean() * 100.0), 6) if len(scores) else None,
        "hit_rate_diff_ci97_5_pp": [
            round(hit_ci_low * 100.0, 6),
            round(hit_ci_high * 100.0, 6),
        ],
        "base_coverage": round(base_coverage, 6) if len(scores) else None,
        "candidate_coverage": round(candidate_coverage, 6) if len(scores) else None,
        "base_mean_width_pp": round(base_width, 6) if len(scores) else None,
        "candidate_mean_width_pp": round(candidate_width, 6) if len(scores) else None,
        "width_ratio": round(width_ratio, 6) if math.isfinite(width_ratio) else None,
        "candidate_below_floor_count": below_floor,
        "criteria": criteria,
        "enough_sample": enough,
        "pass": bool(enough and all(criteria.values())),
    }


def aggregate_scores(scores: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "n": len(scores),
        "arms": {arm: summarize_arm(scores, arm) for arm in ARMS},
        "comparisons": {
            "B2_vs_A": paired_comparison_arm(scores, "B2") if scores else None,
            "C30_vs_A": paired_comparison_arm(scores, "C30") if scores else None,
        },
    }


def _decide_verdict(aggregate: dict[str, Any]) -> str:
    comparisons = aggregate.get("comparisons") or {}
    b2_pass = bool((comparisons.get("B2_vs_A") or {}).get("pass"))
    c30_pass = bool((comparisons.get("C30_vs_A") or {}).get("pass"))
    if b2_pass and c30_pass:
        return "adopt_both"
    if b2_pass:
        return "adopt_B2"
    if c30_pass:
        return "adopt_C30"
    return "keep_A"


def evaluate_verdict(
    scores: list[dict[str, Any]],
    *,
    data_dir: Path = DEFAULT_DATA_DIR,
    min_scored: int = MIN_SCORED_FOR_VERDICT,
    interim_at: int = INTERIM_SCORED_THRESHOLD,
) -> dict[str, Any]:
    """1,000건 전에는 우열을 내지 않고, 1,000건에서만 한 번 판정한다."""
    paths = data_paths(data_dir)
    verdict_path = paths["verdict"]
    if verdict_path.exists():
        stored = json.loads(verdict_path.read_text(encoding="utf-8"))
        stored["reused"] = True
        return stored
    count = len(scores)
    if count < min_scored:
        if count < interim_at:
            return {
                "schema": VERDICT_SCHEMA,
                "stage": "collecting",
                "n": count,
                "verdict": None,
                "reused": False,
            }
        return {
            "schema": VERDICT_SCHEMA,
            "stage": "interim",
            "n": count,
            "verdict": None,
            "interim_aggregate": aggregate_scores(scores),
            "reused": False,
        }
    aggregate = aggregate_scores(scores)
    payload = {
        "schema": VERDICT_SCHEMA,
        "stage": "verdict",
        "n": count,
        "verdict": _decide_verdict(aggregate),
        "alpha": VERDICT_ALPHA,
        "criteria_document": "docs/ops/core4_prospective_20261223.md",
        "aggregate": aggregate,
        "reused": False,
    }
    verdict_path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = verdict_path.with_suffix(".json.tmp")
    temp_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8"
    )
    temp_path.replace(verdict_path)
    return payload


# ---------------------------------------------------------------------------
# CLI 진입점 도우미


def _is_fatal_prospective_error(exc: BaseException) -> bool:
    return isinstance(
        exc,
        (
            ModelNotReadyError,
            ModelIntegrityError,
            sqlalchemy_exc.OperationalError,
            sqlalchemy_exc.InterfaceError,
            sqlalchemy_exc.DisconnectionError,
            sqlalchemy_exc.TimeoutError,
            ConnectionError,
        ),
    )


def _failure_payload(
    bid_ntce_no: Any,
    bid_ntce_ord: Any,
    exc: BaseException,
) -> dict[str, Any]:
    return {
        "bid_ntce_no": str(bid_ntce_no),
        "bid_ntce_ord": str(bid_ntce_ord),
        "error_type": type(exc).__name__,
        "error": summarize_error(exc),
    }


def run_predict(
    session: Session,
    *,
    now: datetime,
    model_root: Path = DEFAULT_MODEL_ROOT,
    data_dir: Path = DEFAULT_DATA_DIR,
    dry_run: bool = False,
    limit: int | None = None,
    clock: Callable[[], datetime] | None = None,
) -> dict[str, Any]:
    started = time.time()
    now = parse_kst(now) or now
    loaded = load_arm_models(model_root)
    bids = select_eligible_announcements(session, now)
    if limit is not None:
        bids = bids[:limit]
    wrapper, generation = load_operational_model()
    records: list[dict[str, Any]] = []
    failures: list[dict[str, Any]] = []
    succeeded_count = 0
    saved_path: str | None = None
    for bid in bids:
        try:
            single_records = build_prediction_records(
                [bid],
                session,
                loaded=loaded,
                now=now,
                clock=clock,
                operational_wrapper=wrapper,
                operational_generation=generation,
            )
        except Exception as exc:
            if _is_fatal_prospective_error(exc):
                raise
            logger.warning(
                "예측 실패로 공고를 건너뜁니다: %s-%s (%s: %s)",
                getattr(bid, "bid_ntce_no", ""),
                getattr(bid, "bid_ntce_ord", ""),
                type(exc).__name__,
                summarize_error(exc),
            )
            failures.append(
                _failure_payload(
                    getattr(bid, "bid_ntce_no", ""),
                    getattr(bid, "bid_ntce_ord", ""),
                    exc,
                )
            )
            continue
        if not single_records:
            continue
        if not dry_run:
            saved_path = str(append_predictions(single_records, data_dir=data_dir))
        records.extend(single_records)
        succeeded_count += 1
    arm_diffs: dict[str, Any] = {}
    if records:
        for candidate in ("B2", "C30"):
            diffs = [
                abs(
                    float(record["predictions"][candidate]["point"])
                    - float(record["predictions"]["A"]["point"])
                )
                for record in records
            ]
            arm_diffs[f"{candidate}_vs_A_abs_point_diff"] = {
                "mean": round(float(np.mean(diffs)), 6),
                "max": round(float(np.max(diffs)), 6),
                "nonzero": int(sum(1 for value in diffs if value > 0)),
            }
    operational_diff: dict[str, Any] | None = None
    op_records = [record for record in records if record.get("operational")]
    if op_records:
        diffs = [
            abs(float(record["predictions"]["A"]["point"]) - float(record["operational"]["point"]))
            for record in op_records
            if record["operational"].get("point") is not None
        ]
        if diffs:
            operational_diff = {
                "n": len(diffs),
                "mean_abs_point_diff_vs_A": round(float(np.mean(diffs)), 6),
                "max_abs_point_diff_vs_A": round(float(np.max(diffs)), 6),
                "generation_id": generation,
            }
    missing_operational_count = sum(1 for record in records if record.get("operational") is None)
    fallback_feature_count = sum(
        1 for record in records if record.get("feature_source") == "fallback"
    )
    return {
        "status": (
            "ok" if not failures else ("partial_failure" if succeeded_count > 0 else "failed")
        ),
        "dry_run": dry_run,
        "now": format_kst(now),
        "eligible_count": len(bids),
        "predicted_count": len(records),
        "succeeded_count": succeeded_count,
        "failed_count": len(failures),
        "failures": failures,
        "elapsed_seconds": round(time.time() - started, 2),
        "saved_path": saved_path,
        "arm_differences": arm_diffs,
        "operational_difference": operational_diff,
        "missing_operational_count": missing_operational_count,
        "fallback_feature_count": fallback_feature_count,
        "sample": records[:3],
    }


def run_score(
    session: Session,
    *,
    now: datetime,
    data_dir: Path = DEFAULT_DATA_DIR,
) -> dict[str, Any]:
    now = parse_kst(now) or now
    records = load_prediction_records(data_dir)
    scored = load_scored_records(data_dir)
    scored_keys = {(str(row["bid_ntce_no"]), str(row["bid_ntce_ord"])) for row in scored}
    grouped = group_prediction_records(records)
    targets = collect_due_scoring_targets(session, grouped, scored_keys, now)
    new_scores: list[dict[str, Any]] = []
    failures: list[dict[str, Any]] = []
    succeeded_count = 0
    for target in targets:
        try:
            target_scores = score_due_targets([target], now=now)
        except Exception as exc:
            if _is_fatal_prospective_error(exc):
                raise
            key = target.get("key") or ("", "")
            logger.warning(
                "채점 실패로 공고를 건너뜁니다: %s-%s (%s: %s)",
                key[0],
                key[1],
                type(exc).__name__,
                summarize_error(exc),
            )
            failures.append(_failure_payload(key[0], key[1], exc))
            continue
        if not target_scores:
            continue
        new_scores.extend(target_scores)
        succeeded_count += 1
    if new_scores:
        append_scores(new_scores, data_dir=data_dir)
    all_scores = load_scored_records(data_dir)
    verdict = evaluate_verdict(all_scores, data_dir=data_dir)
    return {
        "status": (
            "ok" if not failures else ("partial_failure" if succeeded_count > 0 else "failed")
        ),
        "now": format_kst(now),
        "pending_prediction_keys": len(grouped),
        "already_scored": len(scored_keys),
        "newly_scored": len(new_scores),
        "succeeded_count": succeeded_count,
        "failed_count": len(failures),
        "failures": failures,
        "scored_total": len(all_scores),
        "verdict": verdict,
    }


# ---------------------------------------------------------------------------
# 명령줄 진입점 (python -m src.ml.core4_prospective <command>)


def _cli_parse_now(value: str | None) -> datetime:
    parsed = parse_kst(kst_now() if value is None else value)
    if parsed is None:
        raise ValueError(f"시각을 해석할 수 없습니다: {value}")
    return parsed


def _cli_print(payload: dict[str, Any]) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True, default=str))


def _result_succeeded(result: dict[str, Any]) -> bool:
    return result.get("status") == "ok" and int(result.get("failed_count") or 0) == 0


def _cli_session() -> Session:
    from src.app.core.db import SessionLocal

    return SessionLocal()


def _cli_train(args: argparse.Namespace) -> int:
    try:
        summary = train_all_arms(
            model_root=Path(args.model_root),
            frame_path=Path(args.frame_path),
            dataset_path=Path(args.dataset_path),
        )
    except (FileExistsError, ValueError) as exc:
        _cli_print({"status": "failed", "error": summarize_error(exc)})
        return 1
    _cli_print({"status": "ok", **summary})
    return 0


def _cli_predict(args: argparse.Namespace) -> int:
    model_root = Path(args.model_root)
    missing = missing_model_components(model_root)
    if missing:
        _cli_print(
            {
                "status": "failed",
                "reason": "models_not_ready",
                "error": summarize_error(
                    ModelNotReadyError("모델 파일 누락: " + ", ".join(missing))
                ),
            }
        )
        return 1
    now = _cli_parse_now(args.now)
    try:
        loaded = load_arm_models(model_root)
        del loaded
    except ModelIntegrityError as exc:
        _cli_print(
            {
                "status": "failed",
                "reason": "model_integrity_error",
                "error": summarize_error(exc),
            }
        )
        return 1
    except ModelNotReadyError as exc:
        _cli_print(
            {
                "status": "failed",
                "reason": "models_not_ready",
                "error": summarize_error(exc),
            }
        )
        return 1
    with _cli_session() as session:
        result = run_predict(
            session,
            now=now,
            model_root=model_root,
            data_dir=Path(args.data_dir),
            dry_run=bool(args.dry_run),
            limit=args.limit,
        )
    _cli_print(result)
    return 0 if _result_succeeded(result) else 1


def _cli_score(args: argparse.Namespace) -> int:
    now = _cli_parse_now(args.now)
    with _cli_session() as session:
        result = run_score(
            session,
            now=now,
            data_dir=Path(args.data_dir),
        )
    _cli_print(result)
    return 0 if _result_succeeded(result) else 1


def _cli_report(args: argparse.Namespace) -> int:
    data_dir = Path(args.data_dir)
    scores = load_scored_records(data_dir)
    paths = data_paths(data_dir)
    if paths["verdict"].exists():
        verdict = json.loads(paths["verdict"].read_text(encoding="utf-8"))
    else:
        verdict = evaluate_verdict(scores, data_dir=data_dir)
    payload = {
        "status": "ok",
        "scored_total": len(scores),
        "verdict": verdict,
        "aggregate": aggregate_scores(scores),
    }
    _cli_print(payload)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--data-dir",
        default=str(DEFAULT_DATA_DIR),
        help="예측·채점 JSONL 저장 디렉터리",
    )
    parser.add_argument(
        "--model-root",
        default=str(DEFAULT_MODEL_ROOT),
        help="학습한 세 모델을 저장·조회할 디렉터리",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    train = subparsers.add_parser("train", help="세 방식을 고정 설정으로 한 번 학습합니다")
    train.add_argument("--frame-path", default=str(DEFAULT_FRAME_PATH))
    train.add_argument("--dataset-path", default=str(DEFAULT_DATASET_PATH))
    train.set_defaults(func=_cli_train)

    predict = subparsers.add_parser("predict", help="개찰 전 대상 공고에 세 예측을 저장합니다")
    predict.add_argument("--now", default=None, help="기준 시각 ISO8601 (기본: 현재 KST)")
    predict.add_argument("--dry-run", action="store_true", help="저장하지 않고 요약만 출력합니다")
    predict.add_argument("--limit", type=int, default=None)
    predict.set_defaults(func=_cli_predict)

    score = subparsers.add_parser("score", help="개찰 결과가 생긴 기록을 자동 채점합니다")
    score.add_argument("--now", default=None, help="기준 시각 ISO8601 (기본: 현재 KST)")
    score.set_defaults(func=_cli_score)

    report = subparsers.add_parser("report", help="현재 채점 집계와 판정 상태를 출력합니다")
    report.set_defaults(func=_cli_report)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
