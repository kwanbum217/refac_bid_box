#!/usr/bin/env python3
"""4개 업종 예측의 학습 범위와 가중치를 같은 공고에서 비교한다.

비교 방식 여섯 가지:
    A    전체 용역 학습(현재 운영 방식)
    B1   면허로 확인된 4개 업종 행만 학습
    B2   면허 확인 행과 2025-07-09 이전 추정 행을 합친 4개 업종만 학습
    C3   전체 용역 학습, 4개 업종 행 가중치 3
    C10  전체 용역 학습, 4개 업종 행 가중치 10
    C30  전체 용역 학습, 4개 업종 행 가중치 30

업종 추정 규칙은 2025-07-09~2025-10-31 의 면허 확인 행만으로 고정한다.
용역 분류명과 공고명만 쓰며 낙찰률은 쓰지 않는다. 이후 기간의 정밀도와 재현율은
참고값으로만 기록한다. 2025-07-09 이전에는 면허 제한 자료가 없으므로 확인된
업종이 없고, 그 기간에만 추정 규칙을 적용한다.

학습 절차는 scripts/train_servc_core4_floor_model.py 와 같다. 목표값, 특징,
하이퍼파라미터, 시간순 분할 조기 종료, 전량 재적합, 0.9 분위 한쪽 등각 보정을
그대로 쓴다. 방식별 차이는 학습 행 범위와 가중치뿐이다.

선택 구간 A~C 각각에서 시작 전에 개찰된 행으로 학습하고 구간 행으로 평가한다.
방식 선택은 세 선택 구간과 세 시드의 평균 절대오차가 가장 낮은 방식으로 한다.
선택한 방식 하나만 평가 구간(2026-11-16 13:34:45 이후)에서 A 와 짝 비교한다.

사용법:
    nice -n 10 uv run python scripts/eval_servc_core4_training_scope.py \
        --phase selection
    nice -n 10 uv run python scripts/eval_servc_core4_training_scope.py \
        --phase evaluation
"""

from __future__ import annotations

import argparse
import json
import math
import sys
import time
import warnings
from pathlib import Path
from typing import Any

warnings.filterwarnings("ignore")

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from scripts.train_servc_core4_floor_model import (  # noqa: E402
    _calibration_mask,
    _lightgbm_params,
    _log_excess_targets,
)

EVIDENCE_DIR = PROJECT_ROOT / ".orca" / "evidence" / "training_scope_1223"
DEFAULT_FRAME_PATH = EVIDENCE_DIR / "frame_step1_v1.parquet"
DEFAULT_DATASET_PATH = EVIDENCE_DIR / "dataset_Servc.parquet"
DEFAULT_OUTPUT_DIR = PROJECT_ROOT / ".cache" / "exp" / "core4_training_scope"
RESULT_FILENAME = "result.json"

CATEGORY = "Servc"
DEFAULT_SEEDS = (42, 7, 2024)
DEFAULT_THREADS = 4
VALIDATION_SPLIT = 0.2
THREE_METHODS = ("적격심사", "제한적최저가", "소액수의견적")
INDUSTRIES = ("dispatch", "security", "sanitation", "job_placement")
INDUSTRY_LABELS = {
    "dispatch": "파견",
    "security": "경비",
    "sanitation": "위생관리",
    "job_placement": "유료직업소개",
}
ARMS = ("A", "B1", "B2", "C3", "C10", "C30")
ARM_LABELS = {
    "A": "A 전체 용역",
    "B1": "B1 확인 4개 업종만",
    "B2": "B2 확인+추정 4개 업종만",
    "C3": "C3 전체+4개 업종 가중 3",
    "C10": "C10 전체+4개 업종 가중 10",
    "C30": "C30 전체+4개 업종 가중 30",
}
C_WEIGHTS = {"C3": 3.0, "C10": 10.0, "C30": 30.0}

# 면허 제한 자료가 있는 첫 공고 시각. 이 시점 전에는 확인 업종 표시가 없다.
FIRST_LICENSE_LABEL_START = pd.Timestamp("2025-07-09 00:00:00")
RULE_TUNE_START = pd.Timestamp("2025-07-09 00:00:00")
RULE_TUNE_END = pd.Timestamp("2025-11-01 00:00:00")
RULE_REFERENCE_END = pd.Timestamp("2026-11-16 13:34:45")

SELECTION_SEGMENTS: dict[str, tuple[pd.Timestamp, pd.Timestamp]] = {
    "A": (pd.Timestamp("2025-11-01"), pd.Timestamp("2026-01-01")),
    "B": (pd.Timestamp("2026-01-01"), pd.Timestamp("2026-05-26")),
    "C": (pd.Timestamp("2026-05-26"), pd.Timestamp("2026-11-16")),
}
EVAL_START = pd.Timestamp("2026-11-16 13:34:45")

HIT_TOLERANCES = (0.05, 0.5)
COVERAGE_MIN = 0.88
WIDTH_RATIO_MAX = 1.05
HIT_DIFF_CI_LOWER_MIN_PP = -1.0
MIN_PAIR_SAMPLE = 30
BOOTSTRAP_SAMPLES = 2000
BOOTSTRAP_SEED = 42


def _base_usable_mask(frame: pd.DataFrame) -> pd.Series:
    return frame["raw_lwlt"].notna() & frame["winning_rate"].notna() & (frame["winning_rate"] > 0)


def load_frame(
    frame_path: Path = DEFAULT_FRAME_PATH,
    dataset_path: Path | None = DEFAULT_DATASET_PATH,
) -> pd.DataFrame:
    """학습 프레임을 읽고 공고명을 붙인다. 공고명은 업종 추정에만 쓴다."""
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
            raise ValueError(
                "프레임과 데이터셋의 행 순서가 일치하지 않아 공고명을 붙일 수 없습니다."
            )
        frame = frame.copy()
        frame["bid_ntce_nm"] = dataset["bid_ntce_nm"].to_numpy()
    return frame


def estimate_core4_industries(frame: pd.DataFrame) -> pd.DataFrame:
    """용역 분류명과 공고명만으로 4개 업종을 추정한다.

    유료직업소개는 표본이 적어 추정하지 않고 확인분만 쓴다. 반환값은 입력과 같은
    인덱스의 불리언 열 네 개와 합집합 열 하나다.
    """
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
    """추정 업종과 확인·추정 합집합 열을 프레임에 붙인다."""
    prepared = frame.copy()
    estimates = estimate_core4_industries(prepared)
    for column in estimates.columns:
        prepared[column] = estimates[column].to_numpy()
    confirmed = prepared["any4"].astype(bool)
    estimated = estimates["est_any4"].astype(bool) & (
        prepared["openg_dt"] < FIRST_LICENSE_LABEL_START
    )
    prepared["confirmed_core4"] = confirmed.to_numpy()
    prepared["estimated_core4"] = estimated.to_numpy()
    prepared["combined_core4"] = (confirmed | estimated).to_numpy()
    return prepared


def core4_estimated_mask(frame: pd.DataFrame) -> pd.Series:
    if "estimated_core4" in frame.columns:
        return frame["estimated_core4"].astype(bool)
    return estimate_core4_industries(frame)["est_any4"] & (
        pd.to_datetime(frame["openg_dt"]) < FIRST_LICENSE_LABEL_START
    )


def core4_combined_mask(frame: pd.DataFrame) -> pd.Series:
    if "combined_core4" in frame.columns:
        return frame["combined_core4"].astype(bool)
    return frame["any4"].astype(bool) | core4_estimated_mask(frame)


def binary_rule_metrics(predicted: pd.Series, truth: pd.Series) -> dict[str, Any]:
    """업종 하나의 정밀도와 재현율을 계산한다."""
    pred = predicted.astype(bool)
    real = truth.astype(bool)
    tp = int((pred & real).sum())
    fp = int((pred & ~real).sum())
    fn = int((~pred & real).sum())
    precision = tp / (tp + fp) if (tp + fp) else None
    recall = tp / (tp + fn) if (tp + fn) else None
    return {
        "precision": None if precision is None else round(float(precision), 6),
        "recall": None if recall is None else round(float(recall), 6),
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "predicted": int(pred.sum()),
        "actual": int(real.sum()),
    }


def estimation_report(frame: pd.DataFrame) -> dict[str, Any]:
    """규칙을 정한 기간과 그 뒤 참고 기간의 업종별 성능을 낸다."""
    prepared = frame if "est_any4" in frame.columns else prepare_core4_columns(frame)
    usable = _base_usable_mask(prepared)
    tune_mask = (
        usable & (prepared["openg_dt"] >= RULE_TUNE_START) & (prepared["openg_dt"] < RULE_TUNE_END)
    )
    reference_mask = (
        usable
        & (prepared["openg_dt"] >= RULE_TUNE_END)
        & (prepared["openg_dt"] < RULE_REFERENCE_END)
    )

    periods = {
        "rule_tuning": (tune_mask, RULE_TUNE_START, RULE_TUNE_END),
        "reference_after_tuning": (reference_mask, RULE_TUNE_END, RULE_REFERENCE_END),
    }
    report: dict[str, Any] = {
        "rule": {
            "uses_features": ["clsfc_nm", "bid_ntce_nm"],
            "uses_winning_rate": False,
            "dispatch": "clsfc_nm=='인력공급서비스' and bid_ntce_nm contains '파견'",
            "security": "clsfc_nm in ('시설물경비서비스','경호서비스') and bid_ntce_nm contains '경비'",
            "sanitation": (
                "clsfc_nm in ('건물청소서비스','기타청소서비스','소독서비스') "
                "and bid_ntce_nm contains one of '청소','미화','위생관리'"
            ),
            "job_placement": "excluded from estimation; confirmation only",
        },
        "first_license_label_start": str(FIRST_LICENSE_LABEL_START),
        "tuning_period": [str(RULE_TUNE_START), str(RULE_TUNE_END)],
        "reference_period": [str(RULE_TUNE_END), str(RULE_REFERENCE_END)],
        "periods": {},
    }
    for period_name, (period_mask, _start, _end) in periods.items():
        rows = prepared.loc[period_mask]
        out: dict[str, Any] = {"rows": len(rows), "industries": {}}
        for industry in INDUSTRIES:
            if industry == "job_placement":
                out["industries"][industry] = {
                    "status": "excluded_from_estimation",
                    "precision": None,
                    "recall": None,
                    "actual": int(rows[industry].astype(bool).sum()),
                }
                continue
            predicted = rows[f"est_{industry}"].astype(bool)
            metrics = binary_rule_metrics(predicted, rows[industry])
            metrics["status"] = "estimated"
            out["industries"][industry] = metrics
        report["periods"][period_name] = out
    return report


def training_mask(frame: pd.DataFrame, cutoff: pd.Timestamp, *, inclusive: bool) -> pd.Series:
    usable = _base_usable_mask(frame)
    openg = pd.to_datetime(frame["openg_dt"])
    if inclusive:
        return usable & (openg <= cutoff)
    return usable & (openg < cutoff)


def select_training_rows(
    frame: pd.DataFrame, cutoff: pd.Timestamp, *, inclusive: bool
) -> pd.DataFrame:
    mask = training_mask(frame, cutoff, inclusive=inclusive)
    rows = frame.loc[mask].sort_values("openg_dt", kind="stable").reset_index(drop=True)
    return rows


def selection_eval_mask(frame: pd.DataFrame, segment: str) -> pd.Series:
    start, end = SELECTION_SEGMENTS[segment]
    openg = pd.to_datetime(frame["openg_dt"])
    return (
        _base_usable_mask(frame)
        & frame["any4"].astype(bool)
        & frame["family"].isin(THREE_METHODS)
        & (openg >= start)
        & (openg < end)
    )


def final_eval_mask(frame: pd.DataFrame) -> pd.Series:
    openg = pd.to_datetime(frame["openg_dt"])
    return (
        _base_usable_mask(frame)
        & frame["any4"].astype(bool)
        & frame["family"].isin(THREE_METHODS)
        & (openg > EVAL_START)
    )


def arm_mask_and_weights(frame: pd.DataFrame, arm: str) -> tuple[np.ndarray, np.ndarray]:
    """방식별 학습 행 선택 마스크와 표본 가중치를 돌려준다."""
    if arm not in ARMS:
        raise ValueError(f"알 수 없는 방식입니다: {arm}")
    confirmed = frame["any4"].astype(bool).to_numpy()
    combined = core4_combined_mask(frame).to_numpy()
    if arm == "A":
        return np.ones(len(frame), dtype=bool), np.ones(len(frame), dtype=float)
    if arm == "B1":
        return confirmed, np.ones(len(frame), dtype=float)
    if arm == "B2":
        return combined, np.ones(len(frame), dtype=float)
    weights = np.where(combined, C_WEIGHTS[arm], 1.0).astype(float)
    return np.ones(len(frame), dtype=bool), weights


def arm_training_rows(train_full: pd.DataFrame, arm: str) -> tuple[pd.DataFrame, np.ndarray]:
    """방식의 학습 행과 그 행에 대응하는 가중치를 돌려준다."""
    arm_mask, arm_weights = arm_mask_and_weights(train_full, arm)
    return train_full.loc[arm_mask].reset_index(drop=True), arm_weights[arm_mask]


def calibration_rows_from_training(
    train_full: pd.DataFrame,
) -> tuple[pd.DataFrame, str]:
    """학습 프레임의 시간순 마지막 20%에서 한쪽 등각 보정 표본을 고른다."""
    cut = int(len(train_full) * (1.0 - VALIDATION_SPLIT))
    val_rows = train_full.iloc[cut:].reset_index(drop=True)
    calibration_mask, calibration_scope = _calibration_mask(val_rows)
    return val_rows.loc[calibration_mask].reset_index(drop=True), calibration_scope


def fit_operational_weighted(
    X: pd.DataFrame,
    y: np.ndarray,
    features: list[str],
    params: dict[str, Any],
    sample_weight: np.ndarray | None = None,
) -> tuple[Any, dict[str, int]]:
    """운영 3단계(시간순 분할 조기 종료 -> 전량 재적합)를 가중치와 함께 수행한다."""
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


def score_predictions(
    actual: np.ndarray,
    floor: np.ndarray,
    point_prediction: np.ndarray,
    lower: np.ndarray,
    upper: np.ndarray,
) -> dict[str, Any]:
    """점 예측과 구간 예측의 오차·적중률·포함률·폭·하한율 미만 건수를 계산한다."""
    actual_array = np.asarray(actual, dtype=float)
    floor_array = np.asarray(floor, dtype=float)
    point_array = np.asarray(point_prediction, dtype=float)
    lower_array = np.asarray(lower, dtype=float)
    upper_array = np.asarray(upper, dtype=float)
    count = len(actual_array)
    if count == 0:
        return {
            "eval_rows": 0,
            "mae": None,
            "hit_rate_005": None,
            "hit_rate_05": None,
            "coverage": None,
            "mean_width": None,
            "below_floor_point": 0,
            "below_floor_low": 0,
            "actual_below_floor": 0,
        }
    error = np.abs(point_array - actual_array)
    return {
        "eval_rows": count,
        "mae": float(error.mean()),
        "hit_rate_005": float((error <= HIT_TOLERANCES[0]).mean()),
        "hit_rate_05": float((error <= HIT_TOLERANCES[1]).mean()),
        "coverage": float(((actual_array >= lower_array) & (actual_array <= upper_array)).mean()),
        "mean_width": float((upper_array - lower_array).mean()),
        "below_floor_point": int((point_array < floor_array - 1e-9).sum()),
        "below_floor_low": int((lower_array < floor_array - 1e-9).sum()),
        "actual_below_floor": int((actual_array < floor_array - 1e-9).sum()),
    }


def _bootstrap_ci(
    values: np.ndarray,
    *,
    rounds: int = BOOTSTRAP_SAMPLES,
    seed: int = BOOTSTRAP_SEED,
) -> tuple[float, float]:
    array = np.asarray(values, dtype=float)
    if len(array) == 0:
        return (float("nan"), float("nan"))
    rng = np.random.default_rng(seed)
    indices = rng.integers(0, len(array), size=(rounds, len(array)))
    means = array[indices].mean(axis=1)
    low, high = np.quantile(means, [0.025, 0.975])
    return (float(low), float(high))


def paired_comparison(
    actual: np.ndarray,
    base_point: np.ndarray,
    candidate_point: np.ndarray,
    base_low: np.ndarray,
    base_high: np.ndarray,
    candidate_low: np.ndarray,
    candidate_high: np.ndarray,
    base_floor: np.ndarray,
    candidate_floor: np.ndarray,
    *,
    bootstrap_rounds: int = BOOTSTRAP_SAMPLES,
    bootstrap_seed: int = BOOTSTRAP_SEED,
) -> dict[str, Any]:
    """A 와 후보의 같은 공고 짝 비교와 사전 고정 기준별 판정을 낸다."""
    actual_array = np.asarray(actual, dtype=float)
    base_error = np.abs(np.asarray(base_point, dtype=float) - actual_array)
    candidate_error = np.abs(np.asarray(candidate_point, dtype=float) - actual_array)
    diff_error = candidate_error - base_error
    mean_diff = float(diff_error.mean()) if len(diff_error) else float("nan")
    error_ci_low, error_ci_high = _bootstrap_ci(
        diff_error, rounds=bootstrap_rounds, seed=bootstrap_seed
    )

    base_hit = (base_error <= 0.5).astype(float)
    candidate_hit = (candidate_error <= 0.5).astype(float)
    diff_hit = candidate_hit - base_hit
    hit_ci_low, hit_ci_high = _bootstrap_ci(diff_hit, rounds=bootstrap_rounds, seed=bootstrap_seed)
    hit_diff_pp = float(diff_hit.mean() * 100.0) if len(diff_hit) else float("nan")

    base_coverage = float(
        (
            (actual_array >= np.asarray(base_low, dtype=float))
            & (actual_array <= np.asarray(base_high, dtype=float))
        ).mean()
    )
    candidate_coverage = float(
        (
            (actual_array >= np.asarray(candidate_low, dtype=float))
            & (actual_array <= np.asarray(candidate_high, dtype=float))
        ).mean()
    )
    base_mean_width = float(
        (np.asarray(base_high, dtype=float) - np.asarray(base_low, dtype=float)).mean()
    )
    candidate_mean_width = float(
        (np.asarray(candidate_high, dtype=float) - np.asarray(candidate_low, dtype=float)).mean()
    )
    width_ratio = candidate_mean_width / base_mean_width if base_mean_width else float("nan")
    below_floor_point = int(
        (
            np.asarray(candidate_point, dtype=float)
            < np.asarray(candidate_floor, dtype=float) - 1e-9
        ).sum()
    )
    below_floor_low = int(
        (
            np.asarray(candidate_low, dtype=float) < np.asarray(candidate_floor, dtype=float) - 1e-9
        ).sum()
    )
    base_below_floor_point = int(
        (np.asarray(base_point, dtype=float) < np.asarray(base_floor, dtype=float) - 1e-9).sum()
    )
    base_below_floor_low = int(
        (np.asarray(base_low, dtype=float) < np.asarray(base_floor, dtype=float) - 1e-9).sum()
    )

    criteria = {
        "abs_error_ci_upper_below_zero": bool(
            math.isfinite(error_ci_high) and mean_diff < 0.0 and error_ci_high < 0.0
        ),
        "hit_rate_diff_ci_lower_ge_minus_1pp": bool(
            math.isfinite(hit_ci_low) and hit_ci_low * 100.0 >= HIT_DIFF_CI_LOWER_MIN_PP
        ),
        "coverage_ge_0_88": bool(
            math.isfinite(candidate_coverage) and candidate_coverage >= COVERAGE_MIN
        ),
        "width_ratio_le_1_05": bool(math.isfinite(width_ratio) and width_ratio <= WIDTH_RATIO_MAX),
        "below_floor_zero": bool(below_floor_point == 0 and below_floor_low == 0),
    }
    return {
        "n": len(actual_array),
        "mean_abs_error_diff_pp": mean_diff,
        "abs_error_diff_ci95_pp": [error_ci_low, error_ci_high],
        "base_mae_pp": float(base_error.mean()) if len(base_error) else None,
        "candidate_mae_pp": float(candidate_error.mean()) if len(candidate_error) else None,
        "base_hit_rate_05": float(base_hit.mean()) if len(base_hit) else None,
        "candidate_hit_rate_05": float(candidate_hit.mean()) if len(candidate_hit) else None,
        "hit_rate_diff_pp": hit_diff_pp,
        "hit_rate_diff_ci95_pp": [hit_ci_low * 100.0, hit_ci_high * 100.0],
        "base_coverage": base_coverage,
        "candidate_coverage": candidate_coverage,
        "base_mean_width_pp": base_mean_width,
        "candidate_mean_width_pp": candidate_mean_width,
        "width_ratio": width_ratio,
        "candidate_below_floor_point": below_floor_point,
        "candidate_below_floor_low": below_floor_low,
        "base_below_floor_point": base_below_floor_point,
        "base_below_floor_low": base_below_floor_low,
        "criteria": criteria,
        "verdict": "pass" if all(criteria.values()) else "fail",
    }


def _run_phase_arm(
    train_full: pd.DataFrame,
    eval_rows: pd.DataFrame,
    arm: str,
    seeds: tuple[int, ...],
    features: list[str],
    threads: int,
    phase_label: str,
    segment: str | None,
    progress_callback: Any,
) -> list[dict[str, Any]]:
    from src.ml.conformal import one_sided_log_excess_delta
    from src.ml.features import apply_categorical_dtypes, collect_category_levels

    arm_rows, arm_weights_selected = arm_training_rows(train_full, arm)
    levels = collect_category_levels(arm_rows)
    arm_X_full = apply_categorical_dtypes(arm_rows, levels)
    arm_X = arm_X_full[features].copy()
    arm_y = _log_excess_targets(arm_rows)

    calibration_rows, calibration_scope = calibration_rows_from_training(train_full)
    calibration_X = apply_categorical_dtypes(calibration_rows, levels)[features].copy()
    calibration_y = _log_excess_targets(calibration_rows)

    eval_X = apply_categorical_dtypes(eval_rows, levels)[features].copy()
    actual = eval_rows["winning_rate"].to_numpy(dtype=float)
    floor = eval_rows["raw_lwlt"].to_numpy(dtype=float)

    results: list[dict[str, Any]] = []
    for seed in seeds:
        point_params = _lightgbm_params("point", 0.5)
        point_params["random_state"] = seed
        point_params["n_jobs"] = threads
        q90_params = _lightgbm_params("q90", 0.9)
        q90_params["random_state"] = seed
        q90_params["n_jobs"] = threads
        started = time.time()
        point_model, point_info = fit_operational_weighted(
            arm_X, arm_y, features, point_params, arm_weights_selected
        )
        q90_model, q90_info = fit_operational_weighted(
            arm_X, arm_y, features, q90_params, arm_weights_selected
        )
        q90_calibration = np.asarray(q90_model.predict(calibration_X), dtype=float)
        delta = one_sided_log_excess_delta(calibration_y, q90_calibration)
        raw_point = np.asarray(point_model.predict(eval_X), dtype=float)
        raw_q90 = np.asarray(q90_model.predict(eval_X), dtype=float)
        point_prediction = floor + np.exp(raw_point)
        lower = floor.copy()
        upper = floor + np.exp(raw_q90 + delta)
        metrics = score_predictions(actual, floor, point_prediction, lower, upper)
        row: dict[str, Any] = {
            "phase": phase_label,
            "segment": segment,
            "arm": arm,
            "seed": int(seed),
            "train_rows": len(arm_rows),
            "core4_rows": int(
                arm_rows["combined_core4"].astype(bool).sum()
                if "combined_core4" in arm_rows.columns
                else 0
            ),
            "calibration_rows": len(calibration_rows),
            "calibration_scope": calibration_scope,
            "conformal_delta": float(delta),
            "best_iteration_point": int(point_info["best_iteration"]),
            "best_iteration_q90": int(q90_info["best_iteration"]),
            "elapsed_seconds": round(time.time() - started, 2),
            **metrics,
        }
        results.append(row)
        if progress_callback is not None:
            progress_callback(row)
        del point_model, q90_model
    return results


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


def _round_floats(value: Any) -> Any:
    if isinstance(value, float):
        if math.isnan(value) or math.isinf(value):
            return None
        return round(value, 6)
    if isinstance(value, dict):
        return {key: _round_floats(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_round_floats(item) for item in value]
    return value


def summarize_selection(rows: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], str]:
    """방식별 선택 구간 요약과 평균 절대오차 최소 방식을 고른다."""
    summary: list[dict[str, Any]] = []
    for arm in ARMS:
        arm_rows = [row for row in rows if row["arm"] == arm]
        if not arm_rows:
            continue
        maes = [float(row["mae"]) for row in arm_rows]
        entry = {
            "arm": arm,
            "label": ARM_LABELS[arm],
            "runs": len(arm_rows),
            "mean_mae": float(np.mean(maes)),
            "min_mae_seed": float(np.min(maes)),
            "max_mae_seed": float(np.max(maes)),
            "mean_hit_rate_005": float(np.mean([row["hit_rate_005"] for row in arm_rows])),
            "mean_hit_rate_05": float(np.mean([row["hit_rate_05"] for row in arm_rows])),
            "mean_coverage": float(np.mean([row["coverage"] for row in arm_rows])),
            "mean_width": float(np.mean([row["mean_width"] for row in arm_rows])),
            "mean_train_rows": float(np.mean([row["train_rows"] for row in arm_rows])),
            "mean_core4_rows": float(np.mean([row["core4_rows"] for row in arm_rows])),
            "segments": {},
        }
        for segment in SELECTION_SEGMENTS:
            seg_rows = [row for row in arm_rows if row["segment"] == segment]
            if seg_rows:
                entry["segments"][segment] = {
                    "mean_mae": float(np.mean([row["mae"] for row in seg_rows])),
                    "mean_hit_rate_005": float(np.mean([row["hit_rate_005"] for row in seg_rows])),
                    "mean_hit_rate_05": float(np.mean([row["hit_rate_05"] for row in seg_rows])),
                    "mean_coverage": float(np.mean([row["coverage"] for row in seg_rows])),
                    "mean_width": float(np.mean([row["mean_width"] for row in seg_rows])),
                }
        summary.append(entry)
    if not summary:
        return [], ""
    selected = min(summary, key=lambda entry: (entry["mean_mae"], ARMS.index(entry["arm"])))
    return summary, str(selected["arm"])


def run_selection_phase(
    frame: pd.DataFrame,
    *,
    seeds: tuple[int, ...],
    threads: int,
    output_path: Path,
    resume: bool,
) -> dict[str, Any]:
    from src.ml.training_config import training_features_for_category

    features = training_features_for_category(CATEGORY)
    existing: dict[str, Any] = {}
    if resume and output_path.is_file():
        existing = json.loads(output_path.read_text(encoding="utf-8"))
    prepared = prepare_core4_columns(frame)
    report = estimation_report(prepared)
    by_key: dict[str, dict[str, Any]] = {}
    for row in existing.get("selection_results", []):
        key = f"{row['segment']}:{row['arm']}:{row['seed']}"
        by_key[key] = row
    payload: dict[str, Any] = {
        "schema": "core4_training_scope_result_v1",
        "estimation_report": report,
        "selection_results": list(by_key.values()),
    }
    _atomic_write_json(output_path, _round_floats(payload))

    def progress(row: dict[str, Any]) -> None:
        key = f"{row['segment']}:{row['arm']}:{row['seed']}"
        by_key[key] = row
        payload["selection_results"] = list(by_key.values())
        _atomic_write_json(output_path, _round_floats(payload))
        print(
            f"[selection] {row['segment']} {row['arm']} seed={row['seed']} "
            f"rows={row['train_rows']} core4={row['core4_rows']} mae={row['mae']:.4f} "
            f"hit0.05={row['hit_rate_005']:.4f} hit0.5={row['hit_rate_05']:.4f} "
            f"cov={row['coverage']:.4f} width={row['mean_width']:.4f} "
            f"sec={row['elapsed_seconds']}",
            flush=True,
        )

    for segment in ("A", "B", "C"):
        start, _end = SELECTION_SEGMENTS[segment]
        train_full = select_training_rows(prepared, start, inclusive=False)
        eval_rows = prepared.loc[selection_eval_mask(prepared, segment)].reset_index(drop=True)
        print(
            f"[selection] segment={segment} train={len(train_full)} eval={len(eval_rows)}",
            flush=True,
        )
        for arm in ARMS:
            missing = [seed for seed in seeds if f"{segment}:{arm}:{seed}" not in by_key]
            if not missing:
                continue
            rows = _run_phase_arm(
                train_full,
                eval_rows,
                arm,
                tuple(missing),
                features,
                threads,
                "selection",
                segment,
                progress,
            )
            del rows
    all_rows = list(by_key.values())
    summary, selected_arm = summarize_selection(all_rows)
    payload["selection_results"] = all_rows
    payload["selection_summary"] = summary
    payload["selected_arm"] = selected_arm
    payload["selection_rule"] = (
        "세 선택 구간 A~C 와 세 시드의 평균 절대오차가 가장 낮은 방식. "
        "동률이면 A, B1, B2, C3, C10, C30 순서."
    )
    _atomic_write_json(output_path, _round_floats(payload))
    print(f"[selection] selected_arm={selected_arm}", flush=True)
    return payload


def run_evaluation_phase(
    frame: pd.DataFrame,
    *,
    seeds: tuple[int, ...],
    threads: int,
    output_path: Path,
) -> dict[str, Any]:
    from src.ml.conformal import one_sided_log_excess_delta
    from src.ml.features import apply_categorical_dtypes, collect_category_levels
    from src.ml.training_config import training_features_for_category

    payload = json.loads(output_path.read_text(encoding="utf-8"))
    selected_arm = str(payload.get("selected_arm") or "")
    if not selected_arm:
        raise RuntimeError("선택 방식이 결과 파일에 없습니다. selection 단계를 먼저 실행하십시오.")
    features = training_features_for_category(CATEGORY)
    prepared = prepare_core4_columns(frame)
    train_full = select_training_rows(prepared, EVAL_START, inclusive=True)
    eval_rows = prepared.loc[final_eval_mask(prepared)].reset_index(drop=True)
    print(
        f"[evaluation] selected_arm={selected_arm} train={len(train_full)} eval={len(eval_rows)}",
        flush=True,
    )
    actual = eval_rows["winning_rate"].to_numpy(dtype=float)
    floor = eval_rows["raw_lwlt"].to_numpy(dtype=float)

    arms = ["A"] if selected_arm == "A" else ["A", selected_arm]
    predictions: dict[str, dict[int, dict[str, np.ndarray]]] = {arm: {} for arm in arms}
    metric_rows: list[dict[str, Any]] = []
    for arm in arms:
        arm_rows, arm_weights_selected = arm_training_rows(train_full, arm)
        levels = collect_category_levels(arm_rows)
        arm_X = apply_categorical_dtypes(arm_rows, levels)[features].copy()
        arm_y = _log_excess_targets(arm_rows)
        calibration_rows, calibration_scope = calibration_rows_from_training(train_full)
        calibration_X = apply_categorical_dtypes(calibration_rows, levels)[features].copy()
        calibration_y = _log_excess_targets(calibration_rows)
        eval_X = apply_categorical_dtypes(eval_rows, levels)[features].copy()
        for seed in seeds:
            started = time.time()
            point_params = _lightgbm_params("point", 0.5)
            point_params["random_state"] = seed
            point_params["n_jobs"] = threads
            q90_params = _lightgbm_params("q90", 0.9)
            q90_params["random_state"] = seed
            q90_params["n_jobs"] = threads
            point_model, point_info = fit_operational_weighted(
                arm_X, arm_y, features, point_params, arm_weights_selected
            )
            q90_model, q90_info = fit_operational_weighted(
                arm_X, arm_y, features, q90_params, arm_weights_selected
            )
            q90_calibration = np.asarray(q90_model.predict(calibration_X), dtype=float)
            delta = one_sided_log_excess_delta(calibration_y, q90_calibration)
            raw_point = np.asarray(point_model.predict(eval_X), dtype=float)
            raw_q90 = np.asarray(q90_model.predict(eval_X), dtype=float)
            point_prediction = floor + np.exp(raw_point)
            lower = floor.copy()
            upper = floor + np.exp(raw_q90 + delta)
            metrics = score_predictions(actual, floor, point_prediction, lower, upper)
            row = {
                "phase": "evaluation",
                "segment": "eval",
                "arm": arm,
                "seed": int(seed),
                "train_rows": len(arm_rows),
                "core4_rows": int(arm_rows["combined_core4"].astype(bool).sum()),
                "calibration_rows": len(calibration_rows),
                "calibration_scope": calibration_scope,
                "conformal_delta": float(delta),
                "best_iteration_point": int(point_info["best_iteration"]),
                "best_iteration_q90": int(q90_info["best_iteration"]),
                "elapsed_seconds": round(time.time() - started, 2),
                **metrics,
            }
            metric_rows.append(row)
            predictions[arm][int(seed)] = {
                "point": point_prediction,
                "low": lower,
                "high": upper,
            }
            print(
                f"[evaluation] {arm} seed={seed} mae={row['mae']:.4f} "
                f"hit0.05={row['hit_rate_005']:.4f} hit0.5={row['hit_rate_05']:.4f} "
                f"cov={row['coverage']:.4f} width={row['mean_width']:.4f}",
                flush=True,
            )
            del point_model, q90_model

    if selected_arm == "A":
        paired_by_seed = {
            int(seed): {
                "n": len(actual),
                "verdict": "fail",
                "note": "선택 방식이 현재 A 와 같아 개선 비교가 성립하지 않습니다.",
            }
            for seed in seeds
        }
        paired_summary = {
            "selected_arm": "A",
            "base_arm": "A",
            "per_seed": paired_by_seed,
            "all_seeds_pass": False,  # nosec B105  비밀번호가 아닌 판정 결과
            "verdict": "keep_current_A",
            "note": "선택 방식이 현재 A 와 같습니다.",
        }
    else:
        paired_by_seed = {}
        for seed in seeds:
            base = predictions["A"][int(seed)]
            candidate = predictions[selected_arm][int(seed)]
            paired_by_seed[int(seed)] = paired_comparison(
                actual,
                base["point"],
                candidate["point"],
                base["low"],
                base["high"],
                candidate["low"],
                candidate["high"],
                floor,
                floor,
            )
        all_pass = all(item["verdict"] == "pass" for item in paired_by_seed.values())
        paired_summary = {
            "selected_arm": selected_arm,
            "base_arm": "A",
            "per_seed": paired_by_seed,
            "all_seeds_pass": bool(all_pass),
            "verdict": "pass" if all_pass else "keep_current_A",
        }

    per_industry: dict[str, Any] = {}
    for industry in INDUSTRIES:
        industry_mask = eval_rows[industry].astype(bool).to_numpy()
        count = int(industry_mask.sum())
        entry: dict[str, Any] = {
            "label": INDUSTRY_LABELS[industry],
            "eval_rows": count,
            "judgement": "판단 불가" if count < MIN_PAIR_SAMPLE else "비교 가능",
            "arms": {},
        }
        for arm in arms:
            seed_metrics = []
            for seed in seeds:
                pred = predictions[arm][int(seed)]
                if count:
                    metrics = score_predictions(
                        actual[industry_mask],
                        floor[industry_mask],
                        pred["point"][industry_mask],
                        pred["low"][industry_mask],
                        pred["high"][industry_mask],
                    )
                else:
                    metrics = score_predictions(
                        np.array([]), np.array([]), np.array([]), np.array([]), np.array([])
                    )
                seed_metrics.append({"seed": int(seed), **metrics})
            entry["arms"][arm] = {
                "per_seed": seed_metrics,
                "mean_mae": (
                    float(np.mean([m["mae"] for m in seed_metrics if m["mae"] is not None]))
                    if count
                    else None
                ),
                "mean_hit_rate_005": (
                    float(
                        np.mean(
                            [
                                m["hit_rate_005"]
                                for m in seed_metrics
                                if m["hit_rate_005"] is not None
                            ]
                        )
                    )
                    if count
                    else None
                ),
                "mean_hit_rate_05": (
                    float(
                        np.mean(
                            [m["hit_rate_05"] for m in seed_metrics if m["hit_rate_05"] is not None]
                        )
                    )
                    if count
                    else None
                ),
                "mean_coverage": (
                    float(
                        np.mean([m["coverage"] for m in seed_metrics if m["coverage"] is not None])
                    )
                    if count
                    else None
                ),
                "mean_width": (
                    float(
                        np.mean(
                            [m["mean_width"] for m in seed_metrics if m["mean_width"] is not None]
                        )
                    )
                    if count
                    else None
                ),
            }
        per_industry[industry] = entry

    payload["evaluation_results"] = metric_rows
    payload["paired_comparison"] = paired_summary
    payload["per_industry"] = per_industry
    payload["evaluation_rule"] = {
        "eval_start": str(EVAL_START),
        "eval_rows": len(eval_rows),
        "eval_methods": list(THREE_METHODS),
        "criteria": {
            "abs_error_ci_upper_below_zero": "짝 차이 95% 상한 < 0",
            "hit_rate_diff_ci_lower_ge_minus_1pp": "0.5%p 적중률 차이 95% 하한 >= -1.0%p",
            "coverage_ge_0_88": "포함률 >= 0.88",
            "width_ratio_le_1_05": "평균 폭 <= A * 1.05",
            "below_floor_zero": "하한율 미만 0건",
        },
        "decision": ("평가에서 모든 기준을 세 시드 모두 만족하면 후보 채택, 아니면 현재 방식 유지"),
    }
    payload["decision"] = (
        f"{selected_arm} 채택" if paired_summary["verdict"] == "pass" else "현재 방식 A 유지"
    )
    _atomic_write_json(output_path, _round_floats(payload))
    print(
        f"[evaluation] verdict={paired_summary['verdict']} decision={payload['decision']}",
        flush=True,
    )
    return payload


def _parse_seeds(value: str) -> tuple[int, ...]:
    seeds = tuple(int(token.strip()) for token in value.split(",") if token.strip())
    if not seeds:
        raise ValueError("시드가 비어 있습니다.")
    return seeds


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--frame", type=Path, default=DEFAULT_FRAME_PATH)
    parser.add_argument("--dataset", type=Path, default=DEFAULT_DATASET_PATH)
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR)
    parser.add_argument("--seeds", type=str, default=",".join(str(s) for s in DEFAULT_SEEDS))
    parser.add_argument("--threads", type=int, default=DEFAULT_THREADS)
    parser.add_argument(
        "--phase",
        choices=("selection", "evaluation", "all"),
        default="all",
    )
    parser.add_argument("--no-resume", action="store_true")
    args = parser.parse_args(argv)
    seeds = _parse_seeds(args.seeds)
    output_path = Path(args.output_dir) / RESULT_FILENAME
    frame = load_frame(Path(args.frame), Path(args.dataset) if args.dataset else None)
    if args.phase in ("selection", "all"):
        run_selection_phase(
            frame,
            seeds=seeds,
            threads=int(args.threads),
            output_path=output_path,
            resume=not args.no_resume,
        )
    if args.phase in ("evaluation", "all"):
        run_evaluation_phase(
            frame,
            seeds=seeds,
            threads=int(args.threads),
            output_path=output_path,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
