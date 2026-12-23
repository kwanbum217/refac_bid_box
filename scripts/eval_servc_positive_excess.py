#!/usr/bin/env python3
"""4개 업종 낙찰하한율 양수 초과분 구조 모델을 오프라인으로 판정합니다.

현행 용역 모델 `(가)` 는 절대 낙찰률을 예측하므로 하한율 아래 예측을 낼 수 있습니다.
이 실험은 사후 절단 없이도 하한율 아래 값을 구조적으로 낼 수 없는 양수 초과분 모델을
만들어, 현행과 현행+하한 기준선보다 정확한지 미리 고정한 기준으로 판정합니다.

기준선:
    (가) 현행: 전체 용역 절대 낙찰률 모델
    (나) 현행+하한: (가) 예측을 하한율 아래로 절단
    (다) 하한율: 예측값을 하한율 그대로 사용
    (라) 하한+중앙값: 하한율 + 학습 구간 낙찰방법별 초과분 중앙값
    (마) 초과분 전체(0 절단): 앞 실험의 초과분 모델, lwlt + max(0, 예측)

후보(사후 절단 금지):
    (사) 전체 / 세방법: log(max(초과분, 0.001)) 분위수 0.5, lwlt + exp(출력)
    (아) 전체 / 세방법: 초과분 직접 tweedie(로그 연결, 분산지수 1.5), lwlt + 출력
    (자) 통합: 용역 전체 하나의 모델. 기준값은 하한율 또는 0,
        log(max(낙찰률 - 기준값, 0.001)) 분위수 0.5, 기준값 + exp(출력)

판정 기준과 추가 표는 docs/analysis/servc_positive_excess_20261223.md 에 결과 확인 전
고정한 내용을 따릅니다. 서빙 모델 파일과 레지스트리는 건드리지 않습니다.

사용법:
    .venv/bin/python scripts/eval_servc_positive_excess.py --smoke
    nice -n 10 .venv/bin/python scripts/eval_servc_positive_excess.py \
        --seeds 42,7,2024 --windows A,B,C,D --threads 4 --rounds 1000
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import warnings
from pathlib import Path
from typing import Any, TypedDict, cast

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

warnings.filterwarnings("ignore")

import lightgbm as lgb  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

from scripts.eval_servc_core4_excess_target import (  # noqa: E402
    AWARD_METHODS,
    CONFIRMATION_WINDOW,
    INDUSTRIES,
    INDUSTRY_LABELS,
    SELECTION_WINDOWS,
    WINDOW_BOUNDS,
    WINDOW_ORDER,
    apply_excess_prediction,
    apply_floor_rule,
    apply_median_excess,
    build_frame,
    fit_operational,
    paired_stats,
    score_predictions,
    training_excess_medians,
)
from src.ml.features import (  # noqa: E402
    apply_categorical_dtypes,
    collect_category_levels,
)
from src.ml.trainer import (  # noqa: E402
    CATEGORICAL_FEATURES,
    CATEGORY_HYPERPARAMS,
    DEFAULT_VALIDATION_SPLIT,
    LGB_BASE_PARAMS,
    training_features_for_category,
)

CATEGORY = "Servc"
CURRENT = "가"
CURRENT_FLOOR = "나"
FLOOR = "다"
FLOOR_MEDIAN = "라"
EXCESS_ALL = "마"
LOG_ALL = "사-전체"
LOG_THREE = "사-세방법"
TWEEDIE_ALL = "아-전체"
TWEEDIE_THREE = "아-세방법"
UNIFIED = "자"
METHOD_ORDER = (
    CURRENT,
    CURRENT_FLOOR,
    FLOOR,
    FLOOR_MEDIAN,
    EXCESS_ALL,
    LOG_ALL,
    LOG_THREE,
    TWEEDIE_ALL,
    TWEEDIE_THREE,
    UNIFIED,
)
METHOD_LABELS = {
    CURRENT: "(가) 현행",
    CURRENT_FLOOR: "(나) 현행+하한",
    FLOOR: "(다) 하한율",
    FLOOR_MEDIAN: "(라) 하한+중앙값",
    EXCESS_ALL: "(마) 초과분 전체",
    LOG_ALL: "(사) 전체",
    LOG_THREE: "(사) 세방법",
    TWEEDIE_ALL: "(아) 전체",
    TWEEDIE_THREE: "(아) 세방법",
    UNIFIED: "(자) 통합",
}
CANDIDATES = (LOG_ALL, LOG_THREE, TWEEDIE_ALL, TWEEDIE_THREE, UNIFIED)
BASELINES = (CURRENT_FLOOR, FLOOR, FLOOR_MEDIAN)
REFERENCE = CURRENT
COMPARE_METHODS = (CURRENT, CURRENT_FLOOR, FLOOR, FLOOR_MEDIAN)
METHOD_CODES = {
    CURRENT: "ga",
    CURRENT_FLOOR: "na",
    FLOOR: "da",
    FLOOR_MEDIAN: "ra",
    EXCESS_ALL: "ma",
    LOG_ALL: "sa_all",
    LOG_THREE: "sa_three",
    TWEEDIE_ALL: "a_all",
    TWEEDIE_THREE: "a_three",
    UNIFIED: "ja",
}
CODE_TO_METHOD = {code: method for method, code in METHOD_CODES.items()}
EXCESS_EPSILON = 0.001
FLOOR_TOLERANCE = 1e-9
NON_INFERIORITY_CI = 0.005
BOOTSTRAP_SEED = 42
DEFAULT_SEEDS = "42,7,2024"
CACHE_VERSION = 1
NEW_FLOOR_MIN_COUNT = 30
NEW_FLOOR_MAX_PRE_COUNT = 30
REMAINING_SCOPES = (
    ("remaining", "나머지 전체"),
    ("remaining_any4", "나머지 4개업종"),
    ("remaining_no_lwlt", "나머지 하한없음"),
    ("remaining_has_lwlt", "나머지 하한있음"),
    ("remaining_negotiation", "나머지 협상"),
)


class _LGBMKwargs(TypedDict, total=False):
    n_estimators: int
    learning_rate: float
    num_leaves: int
    min_child_samples: int
    subsample: float
    colsample_bytree: float
    random_state: int
    verbose: int
    n_jobs: int
    objective: str
    alpha: float
    tweedie_variance_power: float


def prepare_positive_target(values: Any, epsilon: float = EXCESS_EPSILON) -> np.ndarray:
    """0 이하 초과분을 관측 최소 양수(0.001)로 바꿉니다. 학습 타깃 전용입니다."""
    array = np.asarray(values, dtype=float)
    return np.where(array <= 0.0, float(epsilon), array)


def apply_log_excess_prediction(base: Any, raw_log_prediction: Any) -> np.ndarray:
    """로그 공간 예측을 양수 초과분으로 되돌려 기준값에 더합니다. 절단은 없습니다."""
    base_array = np.asarray(base, dtype=float)
    raw_array = np.asarray(raw_log_prediction, dtype=float)
    return base_array + np.exp(raw_array)


def apply_positive_excess_prediction(base: Any, raw_excess_prediction: Any) -> np.ndarray:
    """이미 양수인 초과분 예측을 기준값에 그대로 더합니다. 절단은 없습니다."""
    return np.asarray(base, dtype=float) + np.asarray(raw_excess_prediction, dtype=float)


def unified_base_values(lwlt: Any) -> np.ndarray:
    """통합 모델 기준값: 하한율이 있으면 하한율, 없으면 0 입니다."""
    array = np.asarray(lwlt, dtype=float)
    return np.where(np.isfinite(array), array, 0.0)


def below_floor_stats(
    lwlt: Any,
    prediction: Any,
    tolerance: float = FLOOR_TOLERANCE,
) -> dict[str, float | int]:
    """하한 미만 예측 건수·비율과 부족폭 분포를 계산합니다."""
    lwlt_array = np.asarray(lwlt, dtype=float)
    prediction_array = np.asarray(prediction, dtype=float)
    valid = np.isfinite(lwlt_array) & np.isfinite(prediction_array)
    count = int(valid.sum())
    if count == 0:
        return {
            "n": 0,
            "below": 0,
            "below_ratio": 0.0,
            "shortfall_median": 0.0,
            "shortfall_p90": 0.0,
            "shortfall_p99": 0.0,
            "shortfall_max": 0.0,
        }
    floor = lwlt_array[valid]
    pred = prediction_array[valid]
    below = pred < floor - tolerance
    shortfall = np.maximum(0.0, floor - pred)[below]
    return {
        "n": count,
        "below": int(below.sum()),
        "below_ratio": float(below.mean()),
        "shortfall_median": float(np.median(shortfall)) if len(shortfall) else 0.0,
        "shortfall_p90": float(np.quantile(shortfall, 0.9)) if len(shortfall) else 0.0,
        "shortfall_p99": float(np.quantile(shortfall, 0.99)) if len(shortfall) else 0.0,
        "shortfall_max": float(shortfall.max()) if len(shortfall) else 0.0,
    }


def floor_amount_violations(
    base_amount: Any,
    lwlt: Any,
    prediction: Any,
) -> dict[str, float | int]:
    """원 단위로 버린 예측 낙찰금액이 하한 금액보다 낮은 행을 셉니다."""
    base = np.asarray(base_amount, dtype=float)
    floor = np.asarray(lwlt, dtype=float)
    pred = np.asarray(prediction, dtype=float)
    valid = np.isfinite(base) & np.isfinite(floor) & np.isfinite(pred)
    count = int(valid.sum())
    if count == 0:
        return {"n": 0, "violations": 0, "violation_ratio": 0.0}
    floor_amount = np.floor(base[valid] * floor[valid] / 100.0)
    pred_amount = np.floor(base[valid] * pred[valid] / 100.0)
    violations = pred_amount < floor_amount
    return {
        "n": count,
        "violations": int(violations.sum()),
        "violation_ratio": float(violations.mean()),
    }


def _file_signature(path: Path) -> dict[str, float | int]:
    stat = path.stat()
    return {"mtime": stat.st_mtime, "size": stat.st_size}


def attach_base_amount(frame: pd.DataFrame, dataset_path: Path, sample_step: int) -> pd.DataFrame:
    """build_frame 과 같은 행 순서를 재현해 기준금액을 붙입니다."""
    raw = pd.read_parquet(dataset_path)
    raw = raw[raw["winning_rate"].notna()].copy()
    raw["openg_dt"] = pd.to_datetime(raw["openg_dt"], errors="coerce")
    raw = raw.sort_values("openg_dt", kind="mergesort").reset_index(drop=True)
    if sample_step > 1:
        raw = raw.iloc[::sample_step].reset_index(drop=True)
    if len(raw) != len(frame):
        raise ValueError(f"행 수가 어긋납니다: frame={len(frame)} raw={len(raw)}")
    if not np.array_equal(
        frame["bid_ntce_no"].to_numpy(), raw["bid_ntce_no"].astype(str).to_numpy()
    ):
        raise ValueError("공고 번호 정렬이 build_frame 과 어긋납니다")
    if not np.array_equal(frame["openg_dt"].to_numpy(), raw["openg_dt"].to_numpy()):
        raise ValueError("개찰 시각 정렬이 build_frame 과 어긋납니다")
    if "base_amount" not in raw:
        raise ValueError("데이터셋에 base_amount 열이 없습니다")
    out = frame.copy()
    out["base_amount"] = pd.to_numeric(raw["base_amount"], errors="coerce").to_numpy(dtype=float)
    return out


def load_or_build_frame(
    dataset_path: Path,
    core4_path: Path,
    sample_step: int,
) -> pd.DataFrame:
    """프레임을 한 번만 만들어 캐시합니다."""
    cache_dir = PROJECT_ROOT / ".cache" / "exp" / "positive_excess"
    cache_dir.mkdir(parents=True, exist_ok=True)
    frame_path = cache_dir / f"frame_step{sample_step}_v{CACHE_VERSION}.parquet"
    meta_path = frame_path.with_suffix(".json")
    expected = {
        "version": CACHE_VERSION,
        "sample_step": sample_step,
        "dataset": _file_signature(dataset_path),
        "core4": _file_signature(core4_path),
    }
    if frame_path.exists() and meta_path.exists():
        try:
            saved = json.loads(meta_path.read_text(encoding="utf-8"))
            if saved == expected:
                frame = pd.read_parquet(frame_path)
                levels = collect_category_levels(frame)
                frame = apply_categorical_dtypes(frame, levels)
                print(
                    f"캐시된 특징 프레임 {len(frame):,}행 사용: {frame_path}",
                    flush=True,
                )
                return frame
        except (OSError, ValueError, json.JSONDecodeError):
            pass
    started = time.perf_counter()
    frame = build_frame(dataset_path, core4_path, sample_step=sample_step)
    frame = attach_base_amount(frame, dataset_path, sample_step)
    levels = collect_category_levels(frame)
    frame = apply_categorical_dtypes(frame, levels)
    frame.to_parquet(frame_path, index=False)
    meta_path.write_text(json.dumps(expected, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        f"특징 프레임 {len(frame):,}행 생성: {time.perf_counter() - started:.1f}초 "
        f"(표본 간격 {sample_step})",
        flush=True,
    )
    return frame


def fit_tweedie_operational(
    train_frame: pd.DataFrame,
    y: np.ndarray,
    features: list[str],
    seed: int,
    n_jobs: int,
) -> lgb.LGBMRegressor:
    """운영 3단계를 tweedie 로지 연결 목적으로 재현합니다."""
    params: dict[str, Any] = {
        **LGB_BASE_PARAMS,
        **CATEGORY_HYPERPARAMS[CATEGORY]["lightgbm"],
        "objective": "tweedie",
        "tweedie_variance_power": 1.5,
        "random_state": seed,
        "n_jobs": n_jobs,
    }
    params.pop("alpha", None)
    categoricals = [column for column in CATEGORICAL_FEATURES if column in features]
    lgb_params = cast(_LGBMKwargs, params)
    cut = int(len(train_frame) * (1 - DEFAULT_VALIDATION_SPLIT))
    best = int(lgb_params.get("n_estimators", 0))
    if cut > 0 and cut < len(train_frame):
        probe = lgb.LGBMRegressor(**lgb_params)
        probe.fit(
            train_frame[features].iloc[:cut],
            y[:cut],
            eval_set=[(train_frame[features].iloc[cut:], y[cut:])],
            categorical_feature=categoricals,
            callbacks=[lgb.early_stopping(10, verbose=False)],
        )
        best = int(getattr(probe, "best_iteration_", 0) or best)
    effective = cast(_LGBMKwargs, {**params, "n_estimators": best})
    model = lgb.LGBMRegressor(**effective)
    model.fit(train_frame[features], y, categorical_feature=categoricals)
    return model


def predict_frame(
    model: lgb.LGBMRegressor,
    features_frame: pd.DataFrame,
    features: list[str],
) -> np.ndarray:
    return np.asarray(model.predict(features_frame[features]), dtype=float)


def build_scope_masks(window_frame: pd.DataFrame) -> dict[str, np.ndarray]:
    families = window_frame["family"].to_numpy()
    three = np.isin(families, AWARD_METHODS) & window_frame["raw_lwlt"].notna().to_numpy()
    any4 = window_frame["any4"].to_numpy(dtype=bool)
    remaining = ~np.isin(families, AWARD_METHODS)
    lwlt_present = window_frame["raw_lwlt"].notna().to_numpy()
    masks: dict[str, np.ndarray] = {
        "main": three & any4,
        "ref": three,
        "remaining": remaining,
        "remaining_any4": remaining & any4,
        "remaining_no_lwlt": remaining & window_frame["raw_lwlt"].isna().to_numpy(),
        "remaining_has_lwlt": remaining & lwlt_present,
        "remaining_negotiation": remaining
        & window_frame["raw_method"].str.contains("협상", na=False).to_numpy(),
        "lwlt_all": lwlt_present,
    }
    for family in AWARD_METHODS:
        masks[f"main_family:{family}"] = three & any4 & (families == family)
    for industry in INDUSTRIES:
        masks[f"main_industry:{industry}"] = three & any4 & window_frame[industry].to_numpy(bool)
    return masks


def prediction_cache_path(
    cache_dir: Path,
    window: str,
    seed: int,
    sample_step: int,
    max_train_rows: int,
) -> Path:
    return cache_dir / "preds" / f"step{sample_step}_max{max_train_rows}" / f"w{window}_s{seed}.npz"


def load_cached_predictions(
    path: Path,
    signature: str,
    expected_rows: int,
) -> dict[str, np.ndarray] | None:
    if not path.exists():
        return None
    try:
        with np.load(path, allow_pickle=False) as data:
            saved_signature = str(data["signature"].item())
            if saved_signature != signature:
                return None
            out: dict[str, np.ndarray] = {}
            for method in METHOD_ORDER:
                key = METHOD_CODES[method]
                if key not in data:
                    return None
                array = np.asarray(data[key], dtype=float)
                if len(array) != expected_rows:
                    return None
                out[method] = array
            return out
    except (OSError, ValueError, KeyError):
        return None


def save_cached_predictions(
    path: Path,
    signature: str,
    predictions: dict[str, np.ndarray],
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {METHOD_CODES[method]: predictions[method] for method in METHOD_ORDER}
    np.savez_compressed(path, signature=np.array(signature), **payload)


def _paired_scope(
    *,
    scope: str,
    windows_subset: list[str],
    seed: int,
    candidate: str,
    baseline: str,
    window_frames: dict[str, pd.DataFrame],
    scopes: dict[str, dict[str, np.ndarray]],
    predictions: dict[tuple[str, int, str], np.ndarray],
    rounds: int,
) -> dict[str, Any] | None:
    base_errors: list[np.ndarray] = []
    candidate_errors: list[np.ndarray] = []
    notices: list[np.ndarray] = []
    for window in windows_subset:
        window_frame = window_frames[window]
        mask = scopes[window][scope]
        if not mask.any():
            continue
        actual = window_frame["winning_rate"].to_numpy(dtype=float)[mask]
        base_pred = predictions[(window, seed, baseline)][mask]
        cand_pred = predictions[(window, seed, candidate)][mask]
        base_errors.append(np.abs(base_pred - actual))
        candidate_errors.append(np.abs(cand_pred - actual))
        notices.append(window_frame["bid_ntce_no"].to_numpy()[mask])
    if sum(len(values) for values in base_errors) < 2:
        return None
    return paired_stats(
        np.concatenate(base_errors),
        np.concatenate(candidate_errors),
        np.concatenate(notices),
        rounds=rounds,
        seed=BOOTSTRAP_SEED,
    )


def _window_method_table(
    result_frame: pd.DataFrame,
    *,
    windows: list[str],
    seeds: list[int],
    scope: str = "주",
) -> pd.DataFrame:
    subset = result_frame[
        (result_frame["표본"] == scope)
        & (result_frame["낙찰방법"] == "전체")
        & (result_frame["업종"] == "전체")
    ]
    rows: list[dict[str, Any]] = []
    for window in windows:
        for method in METHOD_ORDER:
            cells = subset[(subset["구간"] == window) & (subset["방식"] == method)]
            if cells.empty:
                continue
            row: dict[str, Any] = {
                "구간": window,
                "방식": method,
                "n": int(cells["n"].iloc[0]),
            }
            for seed in seeds:
                seed_cell = cells[cells["시드"] == seed]
                row[f"MAE s{seed}"] = (
                    float(seed_cell["MAE"].iloc[0]) if not seed_cell.empty else float("nan")
                )
            row["MAE평균"] = float(cells["MAE"].mean())
            row["중앙오차"] = float(cells["중앙오차"].mean())
            row["0.1%p"] = float(cells["0.1%p 적중%"].mean())
            row["0.5%p"] = float(cells["0.5%p 적중%"].mean())
            rows.append(row)
    return pd.DataFrame(rows)


def _aggregated_breakdown_table(
    result_frame: pd.DataFrame,
    *,
    group_column: str,
    group_values: tuple[str, ...],
    scope: str = "주",
) -> pd.DataFrame:
    subset = result_frame[result_frame["표본"] == scope]
    rows: list[dict[str, Any]] = []
    for group_value in group_values:
        for method in METHOD_ORDER:
            cells = subset[(subset[group_column] == group_value) & (subset["방식"] == method)]
            if cells.empty:
                continue
            unique_rows = int(cells.groupby("구간")["n"].first().sum())
            if unique_rows == 0:
                continue
            rows.append(
                {
                    group_column: group_value,
                    "방식": method,
                    "n": unique_rows,
                    "MAE": float(cells["MAE"].mean()),
                    "중앙오차": float(cells["중앙오차"].mean()),
                    "0.1%p": float(cells["0.1%p 적중%"].mean()),
                    "0.5%p": float(cells["0.5%p 적중%"].mean()),
                }
            )
    return pd.DataFrame(rows)


def _sign_summary(
    result_frame: pd.DataFrame,
    *,
    group_column: str,
    group_values: tuple[str, ...],
    windows: list[str],
    seeds: list[int],
    candidates: tuple[str, ...] = CANDIDATES,
    baselines: tuple[str, ...] = BASELINES,
) -> pd.DataFrame:
    subset = result_frame[result_frame["표본"] == "주"]
    subset = subset[subset["구간"].isin(windows)]
    rows: list[dict[str, Any]] = []
    for group_value in group_values:
        group_cells = subset[subset[group_column] == group_value]
        if group_cells.empty:
            continue
        for candidate in candidates:
            for baseline in baselines:
                improved = 0
                compared = 0
                differences: list[float] = []
                for window in windows:
                    for seed in seeds:
                        cand = group_cells[
                            (group_cells["방식"] == candidate)
                            & (group_cells["구간"] == window)
                            & (group_cells["시드"] == seed)
                        ]
                        base = group_cells[
                            (group_cells["방식"] == baseline)
                            & (group_cells["구간"] == window)
                            & (group_cells["시드"] == seed)
                        ]
                        if cand.empty or base.empty:
                            continue
                        compared += 1
                        difference = float(cand["MAE"].iloc[0]) - float(base["MAE"].iloc[0])
                        differences.append(difference)
                        if difference < 0:
                            improved += 1
                rows.append(
                    {
                        group_column: group_value,
                        "후보": candidate,
                        "기준선": baseline,
                        f"개선칸({len(windows)}x{len(seeds)})": f"{improved}/{compared}",
                        "평균MAE차": float(np.mean(differences)) if differences else float("nan"),
                    }
                )
    return pd.DataFrame(rows)


def _candidate_metrics(
    results: list[dict[str, Any]],
    *,
    candidate: str,
    selection_windows: tuple[str, ...],
) -> tuple[float, float]:
    candidate_hits = [
        float(row["0.5%p 적중%"])
        for row in results
        if str(row["방식"]) == candidate and str(row["구간"]) in selection_windows
    ]
    mean_mae = float(
        np.mean(
            [
                float(row["MAE"])
                for row in results
                if str(row["방식"]) == candidate and str(row["구간"]) in selection_windows
            ]
        )
    )
    return mean_mae, float(np.mean(candidate_hits)) if candidate_hits else float("nan")


def decide_verdict(
    results: list[dict[str, Any]],
    paired_selection: list[dict[str, Any]],
    paired_remaining: list[dict[str, Any]],
    below_floor_counts: dict[str, int],
    *,
    candidates: tuple[str, ...] = CANDIDATES,
    selection_windows: tuple[str, ...] = SELECTION_WINDOWS,
    confirmation_window: str = CONFIRMATION_WINDOW,
    reference: str = REFERENCE,
    non_inferiority_ci: float = NON_INFERIORITY_CI,
) -> dict[str, Any]:
    """사전 고정 기준으로 후보별 채택 여부를 판정합니다."""
    index = {(str(r["방식"]), str(r["구간"]), str(r["시드"])): r for r in results}
    paired_index = {(str(p["후보"]), str(p["기준선"]), str(p["시드"])): p for p in paired_selection}
    remaining_index = {
        (str(p["후보"]), str(p["기준선"]), str(p["시드"])): p for p in paired_remaining
    }
    seeds = sorted(
        {r["시드"] for r in results}, key=lambda value: (isinstance(value, str), str(value))
    )
    reference_hits = [
        float(r["0.5%p 적중%"])
        for r in results
        if str(r["방식"]) == reference and str(r["구간"]) in selection_windows
    ]
    reference_hit_mean = float(np.mean(reference_hits)) if reference_hits else float("nan")

    evaluation: dict[str, dict[str, Any]] = {}
    for candidate in candidates:
        reasons: list[str] = []
        criteria: dict[str, bool | None] = {
            "1": below_floor_counts.get(candidate, 0) == 0,
            "2": True,
            "3": True,
            "4": True,
            "5": True,
            "6": None,
        }
        if candidate not in below_floor_counts:
            criteria["1"] = False
            reasons.append(f"기준1누락:{candidate}")
        elif below_floor_counts[candidate] != 0:
            reasons.append(f"기준1하한미만:{candidate} {below_floor_counts[candidate]}건")

        for seed in seeds:
            paired_ref = paired_index.get((candidate, reference, str(seed)))
            if paired_ref is None:
                criteria["2"] = False
                reasons.append(f"기준2누락:{candidate}/seed={seed}")
            elif not (float(paired_ref["평균차"]) < 0 and float(paired_ref["CI상한"]) < 0):
                criteria["2"] = False
                reasons.append(
                    f"기준2미달:{candidate}/seed={seed} "
                    f"평균차={float(paired_ref['평균차']):+.4f} "
                    f"CI상한={float(paired_ref['CI상한']):+.4f}"
                )
            paired_floor = paired_index.get((candidate, CURRENT_FLOOR, str(seed)))
            if paired_floor is None:
                criteria["3"] = False
                reasons.append(f"기준3누락:{candidate}/seed={seed}")
            elif not float(paired_floor["CI상한"]) <= non_inferiority_ci:
                criteria["3"] = False
                reasons.append(
                    f"기준3미달:{candidate}/seed={seed} "
                    f"CI상한={float(paired_floor['CI상한']):+.4f}>{non_inferiority_ci}"
                )
            cand_confirm = index.get((candidate, confirmation_window, str(seed)))
            base_confirm = index.get((reference, confirmation_window, str(seed)))
            if cand_confirm is None or base_confirm is None:
                criteria["5"] = False
                reasons.append(f"기준5누락:{candidate}/{confirmation_window}/seed={seed}")
            elif not float(cand_confirm["MAE"]) < float(base_confirm["MAE"]):
                criteria["5"] = False
                reasons.append(
                    f"기준5미달:{candidate}/{confirmation_window}/seed={seed} "
                    f"{float(cand_confirm['MAE']):.4f}>={float(base_confirm['MAE']):.4f}"
                )

        candidate_hits = [
            float(r["0.5%p 적중%"])
            for r in results
            if str(r["방식"]) == candidate and str(r["구간"]) in selection_windows
        ]
        if not candidate_hits or not reference_hits:
            criteria["4"] = False
            reasons.append(f"기준4누락:{candidate}")
        else:
            candidate_hit_mean = float(np.mean(candidate_hits))
            if candidate_hit_mean < reference_hit_mean:
                criteria["4"] = False
                reasons.append(
                    f"기준4미달:{candidate} {candidate_hit_mean:.4f}<{reference_hit_mean:.4f}"
                )

        if candidate == UNIFIED:
            criteria["6"] = True
            for seed in seeds:
                paired_rem = remaining_index.get((candidate, reference, str(seed)))
                if paired_rem is None:
                    criteria["6"] = False
                    reasons.append(f"기준6누락:{candidate}/seed={seed}")
                elif not float(paired_rem["CI상한"]) <= non_inferiority_ci:
                    criteria["6"] = False
                    reasons.append(
                        f"기준6미달:{candidate}/seed={seed} "
                        f"CI상한={float(paired_rem['CI상한']):+.4f}>{non_inferiority_ci}"
                    )

        mean_mae, _ = _candidate_metrics(
            results,
            candidate=candidate,
            selection_windows=selection_windows,
        )
        evaluation[candidate] = {
            "passed": not reasons,
            "reasons": reasons,
            "criteria": criteria,
            "선택평균MAE": mean_mae,
        }
    passed = [candidate for candidate in candidates if evaluation[candidate]["passed"]]
    selected = None
    if passed:
        selected = min(passed, key=lambda name: (evaluation[name]["선택평균MAE"], name))
    return {
        "verdict": "candidate" if selected else "rejected",
        "selected": selected,
        "passed": passed,
        "reasons": {name: evaluation[name]["reasons"] for name in candidates},
        "criteria": {name: evaluation[name]["criteria"] for name in candidates},
        "선택평균MAE": {name: evaluation[name]["선택평균MAE"] for name in candidates},
    }


def _new_floor_levels(frame: pd.DataFrame) -> list[float]:
    c_start = WINDOW_BOUNDS["C"][0]
    c_end = WINDOW_BOUNDS["C"][1]
    c_mask = (
        (frame["openg_dt"] >= c_start)
        & (frame["openg_dt"] < c_end)
        & frame["family"].isin(AWARD_METHODS)
        & frame["raw_lwlt"].notna()
    )
    pre_mask = (frame["openg_dt"] < c_start) & frame["raw_lwlt"].notna()
    c_counts = frame.loc[c_mask, "raw_lwlt"].value_counts()
    pre_counts = frame.loc[pre_mask, "raw_lwlt"].value_counts()
    levels = [
        float(level)
        for level, count in c_counts.items()
        if int(count) >= NEW_FLOOR_MIN_COUNT
        and int(pre_counts.get(level, 0)) <= NEW_FLOOR_MAX_PRE_COUNT
    ]
    return sorted(levels)


def run_experiment(args: argparse.Namespace) -> int:
    dataset_path = PROJECT_ROOT / args.parquet
    core4_path = PROJECT_ROOT / args.core4
    if not dataset_path.exists():
        print(f"데이터셋이 없습니다: {dataset_path}")
        return 1
    if not core4_path.exists():
        print(f"core4 파일이 없습니다: {core4_path}")
        return 1

    seeds = [int(value) for value in args.seeds.split(",") if value.strip()]
    windows = [value.strip() for value in args.windows.split(",") if value.strip()]
    unknown_windows = [window for window in windows if window not in WINDOW_ORDER]
    if unknown_windows:
        print(f"알 수 없는 검증 구간입니다: {unknown_windows}")
        return 1

    sample_step = args.sample_step
    max_train_rows = args.max_train_rows
    rounds = args.rounds
    if args.smoke:
        if sample_step <= 1:
            sample_step = 10
        if max_train_rows <= 0:
            max_train_rows = 20000
        rounds = min(rounds, 100)
        if args.seeds == DEFAULT_SEEDS:
            seeds = [42]
    threads = min(max(1, int(args.threads)), 4)

    frame = load_or_build_frame(dataset_path, core4_path, sample_step)
    frame_signature = json.dumps(
        {
            "version": CACHE_VERSION,
            "dataset": _file_signature(dataset_path),
            "core4": _file_signature(core4_path),
            "sample_step": sample_step,
            "max_train_rows": max_train_rows,
        },
        sort_keys=True,
    )
    cache_dir = PROJECT_ROOT / ".cache" / "exp" / "positive_excess"

    eval_windows = {
        window: frame[frame["window"] == window].reset_index(drop=True) for window in windows
    }
    for window in windows:
        if eval_windows[window].empty:
            print(f"[{window}] 평가 행이 없습니다.")
            return 1

    print("\n== 구간별 평가 건수 ==")
    count_rows: list[dict[str, Any]] = []
    for window in windows:
        wf = eval_windows[window]
        masks = build_scope_masks(wf)
        count_rows.append(
            {
                "구간": window,
                "전체": len(wf),
                "주(4개업종,세방법)": int(masks["main"].sum()),
                "참고(전체,세방법)": int(masks["ref"].sum()),
                "나머지": int(masks["remaining"].sum()),
                "나머지 하한없음": int(masks["remaining_no_lwlt"].sum()),
                "나머지 협상": int(masks["remaining_negotiation"].sum()),
            }
        )
    print(pd.DataFrame(count_rows).to_string(index=False))

    print("\n== 구간 x 낙찰방법 건수 (주 평가) ==")
    family_count_rows: list[dict[str, Any]] = []
    for window in windows:
        wf = eval_windows[window]
        masks = build_scope_masks(wf)
        row: dict[str, Any] = {"구간": window}
        for family in AWARD_METHODS:
            row[family] = int(masks[f"main_family:{family}"].sum())
        family_count_rows.append(row)
    print(pd.DataFrame(family_count_rows).to_string(index=False))

    print("\n== 업종별 건수 (주 평가, 구간 합계) ==")
    for industry in INDUSTRIES:
        per_window = {
            window: int(build_scope_masks(eval_windows[window])[f"main_industry:{industry}"].sum())
            for window in windows
        }
        print(f"  {INDUSTRY_LABELS[industry]}({industry}): {per_window}")

    if "C" in eval_windows:
        c_frame = eval_windows["C"]
        c_mask = build_scope_masks(c_frame)["main"]
        c_months = (
            pd.to_datetime(c_frame.loc[c_mask, "openg_dt"])
            .dt.strftime("%Y-%m")
            .value_counts()
            .sort_index()
        )
        print("\n== C 구간 월별 주 평가 건수 ==")
        print(c_months.to_string())

    features = training_features_for_category(CATEGORY)
    predictions: dict[tuple[str, int, str], np.ndarray] = {}
    scopes: dict[str, dict[str, np.ndarray]] = {
        window: build_scope_masks(eval_windows[window]) for window in windows
    }

    for window in windows:
        wf = eval_windows[window]
        start, _ = WINDOW_BOUNDS[window]
        train_prefix = frame[frame["openg_dt"] < start]
        current_train = train_prefix
        excess_all_train = train_prefix[train_prefix["raw_lwlt"].notna()]
        excess_three_train = excess_all_train[excess_all_train["family"].isin(AWARD_METHODS)]
        unified_train = train_prefix
        medians, fallback = training_excess_medians(train_prefix)
        if max_train_rows > 0:
            current_train = current_train.tail(max_train_rows)
            excess_all_train = excess_all_train.tail(max_train_rows)
            excess_three_train = excess_three_train.tail(max_train_rows)
            unified_train = unified_train.tail(max_train_rows)
        if (
            current_train.empty
            or excess_all_train.empty
            or excess_three_train.empty
            or unified_train.empty
        ):
            print(f"[{window}] 학습 자료가 비었습니다. 건너뜁니다.")
            continue

        lwlt_eval = wf["raw_lwlt"].to_numpy(dtype=float)
        family_eval = wf["family"].to_numpy()
        base_eval = unified_base_values(lwlt_eval)
        current_y = current_train["winning_rate"].to_numpy(dtype=float)
        excess_all_raw = excess_all_train["winning_rate"].to_numpy(dtype=float) - excess_all_train[
            "raw_lwlt"
        ].to_numpy(dtype=float)
        excess_three_raw = excess_three_train["winning_rate"].to_numpy(
            dtype=float
        ) - excess_three_train["raw_lwlt"].to_numpy(dtype=float)
        log_all_y = np.log(prepare_positive_target(excess_all_raw))
        log_three_y = np.log(prepare_positive_target(excess_three_raw))
        tweedie_all_y = prepare_positive_target(excess_all_raw)
        tweedie_three_y = prepare_positive_target(excess_three_raw)
        unified_target = np.log(
            prepare_positive_target(
                unified_train["winning_rate"].to_numpy(dtype=float)
                - unified_base_values(unified_train["raw_lwlt"].to_numpy(dtype=float))
            )
        )
        print(
            f"\n[{window}] 학습 현행 {len(current_train):,} / 초과분 전체 {len(excess_all_train):,} "
            f"/ 초과분 세방법 {len(excess_three_train):,} / 통합 {len(unified_train):,} · "
            f"초과분0이하 전체 {int((excess_all_raw <= 0).sum()):,} "
            f"세방법 {int((excess_three_raw <= 0).sum()):,}",
            flush=True,
        )

        for seed in seeds:
            cache_path = prediction_cache_path(cache_dir, window, seed, sample_step, max_train_rows)
            cached = load_cached_predictions(cache_path, frame_signature, len(wf))
            if cached is not None:
                for method in METHOD_ORDER:
                    predictions[(window, seed, method)] = cached[method]
                print(f"  seed={seed} 캐시 사용: {cache_path}", flush=True)
                continue

            fit_started = time.perf_counter()
            model_current = fit_operational(current_train, current_y, features, seed, threads)
            pred_current = predict_frame(model_current, wf, features)
            model_excess_all = fit_operational(
                excess_all_train, excess_all_raw, features, seed, threads
            )
            raw_excess_all = predict_frame(model_excess_all, wf, features)
            model_log_all = fit_operational(excess_all_train, log_all_y, features, seed, threads)
            raw_log_all = predict_frame(model_log_all, wf, features)
            model_log_three = fit_operational(
                excess_three_train, log_three_y, features, seed, threads
            )
            raw_log_three = predict_frame(model_log_three, wf, features)
            model_tweedie_all = fit_tweedie_operational(
                excess_all_train, tweedie_all_y, features, seed, threads
            )
            raw_tweedie_all = predict_frame(model_tweedie_all, wf, features)
            model_tweedie_three = fit_tweedie_operational(
                excess_three_train, tweedie_three_y, features, seed, threads
            )
            raw_tweedie_three = predict_frame(model_tweedie_three, wf, features)
            model_unified = fit_operational(unified_train, unified_target, features, seed, threads)
            raw_unified_log = predict_frame(model_unified, wf, features)

            window_predictions: dict[str, np.ndarray] = {
                CURRENT: pred_current,
                CURRENT_FLOOR: apply_floor_rule(pred_current, lwlt_eval),
                FLOOR: lwlt_eval.copy(),
                FLOOR_MEDIAN: apply_median_excess(lwlt_eval, family_eval, medians, fallback),
                EXCESS_ALL: apply_excess_prediction(lwlt_eval, raw_excess_all),
                LOG_ALL: apply_log_excess_prediction(lwlt_eval, raw_log_all),
                LOG_THREE: apply_log_excess_prediction(lwlt_eval, raw_log_three),
                TWEEDIE_ALL: apply_positive_excess_prediction(lwlt_eval, raw_tweedie_all),
                TWEEDIE_THREE: apply_positive_excess_prediction(lwlt_eval, raw_tweedie_three),
                UNIFIED: apply_log_excess_prediction(base_eval, raw_unified_log),
            }
            for method in METHOD_ORDER:
                predictions[(window, seed, method)] = window_predictions[method]
            save_cached_predictions(cache_path, frame_signature, window_predictions)
            print(
                f"  seed={seed} 학습 완료 {time.perf_counter() - fit_started:.1f}초 "
                f"(캐시 {cache_path.name})",
                flush=True,
            )

    result_rows: list[dict[str, Any]] = []
    below_floor_rows: list[dict[str, Any]] = []
    floor_amount_rows: list[dict[str, Any]] = []
    remaining_rows: list[dict[str, Any]] = []
    lwlt_bias_rows: list[dict[str, Any]] = []
    extrapolation_rows: list[dict[str, Any]] = []
    new_floor_levels = _new_floor_levels(frame)
    print(f"\n새 하한율 수준(외삽 검사): {new_floor_levels}")

    for window in windows:
        wf = eval_windows[window]
        actual = wf["winning_rate"].to_numpy(dtype=float)
        lwlt = wf["raw_lwlt"].to_numpy(dtype=float)
        base_amount = wf["base_amount"].to_numpy(dtype=float)
        scope_masks = scopes[window]
        for seed in seeds:
            for method in METHOD_ORDER:
                prediction = predictions.get((window, seed, method))
                if prediction is None:
                    continue
                main_mask = scope_masks["main"]
                result_rows.append(
                    {
                        "표본": "주",
                        "구간": window,
                        "시드": seed,
                        "방식": method,
                        "낙찰방법": "전체",
                        "업종": "전체",
                        **score_predictions(actual[main_mask], prediction[main_mask]),
                    }
                )
                ref_mask = scope_masks["ref"]
                result_rows.append(
                    {
                        "표본": "참고",
                        "구간": window,
                        "시드": seed,
                        "방식": method,
                        "낙찰방법": "전체",
                        "업종": "전체",
                        **score_predictions(actual[ref_mask], prediction[ref_mask]),
                    }
                )
                for family in AWARD_METHODS:
                    mask = scope_masks[f"main_family:{family}"]
                    if not mask.any():
                        continue
                    result_rows.append(
                        {
                            "표본": "주",
                            "구간": window,
                            "시드": seed,
                            "방식": method,
                            "낙찰방법": family,
                            "업종": "전체",
                            **score_predictions(actual[mask], prediction[mask]),
                        }
                    )
                for industry in INDUSTRIES:
                    mask = scope_masks[f"main_industry:{industry}"]
                    if not mask.any():
                        continue
                    result_rows.append(
                        {
                            "표본": "주",
                            "구간": window,
                            "시드": seed,
                            "방식": method,
                            "낙찰방법": "전체",
                            "업종": INDUSTRY_LABELS[industry],
                            **score_predictions(actual[mask], prediction[mask]),
                        }
                    )
                lwlt_mask = scope_masks["lwlt_all"]
                below_floor_rows.append(
                    {
                        "구간": window,
                        "시드": seed,
                        "방식": method,
                        **below_floor_stats(lwlt[lwlt_mask], prediction[lwlt_mask]),
                    }
                )
                floor_amount_rows.append(
                    {
                        "구간": window,
                        "시드": seed,
                        "방식": method,
                        **floor_amount_violations(
                            base_amount[main_mask],
                            lwlt[main_mask],
                            prediction[main_mask],
                        ),
                    }
                )
                if method in (CURRENT, UNIFIED):
                    for scope_key, scope_label in REMAINING_SCOPES:
                        mask = scope_masks[scope_key]
                        if not mask.any():
                            continue
                        remaining_rows.append(
                            {
                                "구분": scope_label,
                                "구간": window,
                                "시드": seed,
                                "방식": method,
                                **score_predictions(actual[mask], prediction[mask]),
                            }
                        )
                if window == "C":
                    extrap_mask = scope_masks["ref"] & np.isin(lwlt, new_floor_levels)
                    if extrap_mask.any():
                        stats = below_floor_stats(lwlt[extrap_mask], prediction[extrap_mask])
                        error = prediction[extrap_mask] - actual[extrap_mask]
                        extrapolation_rows.append(
                            {
                                "구간": "C",
                                "시드": seed,
                                "방식": method,
                                "n": int(extrap_mask.sum()),
                                "below": stats["below"],
                                "below_ratio": stats["below_ratio"],
                                "MAE": float(np.abs(error).mean()),
                                "bias": float(error.mean()),
                            }
                        )

    for seed in seeds:
        for method in METHOD_ORDER:
            lwlt_parts: list[np.ndarray] = []
            error_parts: list[np.ndarray] = []
            bias_parts: list[np.ndarray] = []
            for window in windows:
                wf = eval_windows[window]
                mask = scopes[window]["main"]
                if not mask.any():
                    continue
                prediction = predictions.get((window, seed, method))
                if prediction is None:
                    continue
                actual_values = wf["winning_rate"].to_numpy(dtype=float)[mask]
                prediction_values = prediction[mask]
                difference = prediction_values - actual_values
                lwlt_parts.append(wf["raw_lwlt"].to_numpy(dtype=float)[mask])
                error_parts.append(np.abs(difference))
                bias_parts.append(difference)
            if not lwlt_parts:
                continue
            bias_frame = pd.DataFrame(
                {
                    "lwlt": np.concatenate(lwlt_parts),
                    "error": np.concatenate(error_parts),
                    "bias": np.concatenate(bias_parts),
                }
            )
            grouped = bias_frame.groupby("lwlt", sort=False).agg(
                n=("error", "size"),
                MAE=("error", "mean"),
                bias=("bias", "mean"),
            )
            for level, row in grouped.iterrows():
                if int(row["n"]) < 10:
                    continue
                lwlt_bias_rows.append(
                    {
                        "구간": "A~D",
                        "시드": seed,
                        "방식": method,
                        "lwlt": float(level),
                        "n": int(row["n"]),
                        "MAE": float(row["MAE"]),
                        "bias": float(row["bias"]),
                    }
                )

    result_frame = pd.DataFrame(result_rows)
    below_frame = pd.DataFrame(below_floor_rows)
    floor_amount_frame = pd.DataFrame(floor_amount_rows)
    remaining_frame = pd.DataFrame(remaining_rows)
    lwlt_bias_frame = pd.DataFrame(lwlt_bias_rows)
    extrapolation_frame = pd.DataFrame(extrapolation_rows)
    remaining_period_rows: list[dict[str, Any]] = []
    remaining_period_windows = [
        ("A~C", [w for w in SELECTION_WINDOWS if w in windows]),
        ("A~D", list(windows)),
    ]
    for scope_key, scope_label in REMAINING_SCOPES:
        for period_label, period_windows in remaining_period_windows:
            if not period_windows:
                continue
            for seed in seeds:
                for method in (CURRENT, UNIFIED):
                    actual_parts: list[np.ndarray] = []
                    prediction_parts: list[np.ndarray] = []
                    for window in period_windows:
                        wf = eval_windows[window]
                        mask = scopes[window][scope_key]
                        if not mask.any():
                            continue
                        prediction = predictions.get((window, seed, method))
                        if prediction is None:
                            continue
                        actual_parts.append(wf["winning_rate"].to_numpy(dtype=float)[mask])
                        prediction_parts.append(prediction[mask])
                    if not actual_parts:
                        continue
                    remaining_period_rows.append(
                        {
                            "구분": scope_label,
                            "기간": period_label,
                            "시드": seed,
                            "방식": method,
                            **score_predictions(
                                np.concatenate(actual_parts),
                                np.concatenate(prediction_parts),
                            ),
                        }
                    )
    remaining_period_frame = pd.DataFrame(remaining_period_rows)

    print("\n== 주 평가: 구간별·방식별 결과 (4개 업종, 세 낙찰방법) ==")
    main_table = _window_method_table(result_frame, windows=windows, seeds=seeds, scope="주")
    print(main_table.round(4).to_string(index=False))

    print("\n== 참고: 구간별·방식별 결과 (업종 표시 없이 세 낙찰방법 전체) ==")
    ref_table = _window_method_table(result_frame, windows=windows, seeds=seeds, scope="참고")
    print(ref_table.round(4).to_string(index=False))

    print("\n== 주 평가: 낙찰방법별 집계 (구간·시드 평균) ==")
    family_table = _aggregated_breakdown_table(
        result_frame, group_column="낙찰방법", group_values=AWARD_METHODS
    )
    print(family_table.round(4).to_string(index=False))

    print("\n== 주 평가: 업종별 집계 (구간·시드 평균) ==")
    industry_table = _aggregated_breakdown_table(
        result_frame, group_column="업종", group_values=tuple(INDUSTRY_LABELS.values())
    )
    print(industry_table.round(4).to_string(index=False))

    print("\n== 하한 미만 예측과 부족폭 (구간·시드 평균) ==")
    if not below_frame.empty:
        below_summary = (
            below_frame.groupby(["구간", "방식"], sort=False)
            .agg(
                n=("n", "mean"),
                하한미만비율=("below_ratio", "mean"),
                부족폭중앙=("shortfall_median", "mean"),
                부족폭p90=("shortfall_p90", "mean"),
                부족폭p99=("shortfall_p99", "mean"),
                부족폭최대=("shortfall_max", "mean"),
            )
            .reset_index()
        )
        print(below_summary.round(6).to_string(index=False))
        pooled_below = (
            below_frame.groupby(["시드", "방식"], sort=False)["below"].sum().reset_index()
        )
        print("\nA~D 전체 하한 미만 건수(시드별):")
        print(
            pooled_below.pivot(index="방식", columns="시드", values="below")
            .reindex([m for m in METHOD_ORDER if m in set(pooled_below["방식"])])
            .to_string()
        )

    print("\n== 원 단위 금액 절단 검사 (주 평가) ==")
    if not floor_amount_frame.empty:
        floor_amount_summary = (
            floor_amount_frame.groupby(["구간", "방식"], sort=False)
            .agg(n=("n", "mean"), 위반=("violations", "mean"), 위반비율=("violation_ratio", "mean"))
            .reset_index()
        )
        print(floor_amount_summary.round(6).to_string(index=False))
        print("A~D 전체 위반 건수(시드별):")
        print(
            floor_amount_frame.groupby(["시드", "방식"])["violations"]
            .sum()
            .unstack("시드")
            .reindex([m for m in METHOD_ORDER if m in set(floor_amount_frame["방식"])])
            .to_string()
        )

    print("\n== 하한율 값별 MAE와 편향 (주 평가, A~D, 시드 평균, 상위 하한율) ==")
    if not lwlt_bias_frame.empty:
        lwlt_bias_summary = (
            lwlt_bias_frame.groupby(["lwlt", "방식"], sort=False)
            .agg(n=("n", "mean"), MAE=("MAE", "mean"), bias=("bias", "mean"))
            .reset_index()
        )
        print(lwlt_bias_summary.sort_values(["lwlt", "방식"]).round(4).to_string(index=False))

    print("\n== 2026-05-26 전후 주 평가 (시드 평균) ==")
    period_rows: list[dict[str, Any]] = []
    period_windows = {"인상 전(A,B)": ["A", "B"], "인상 후(C,D)": ["C", "D"]}
    for period_label, period_list in period_windows.items():
        selected_windows = [w for w in period_list if w in windows]
        if not selected_windows:
            continue
        for seed in seeds:
            for method in METHOD_ORDER:
                actual_parts: list[np.ndarray] = []
                pred_parts: list[np.ndarray] = []
                for window in selected_windows:
                    wf = eval_windows[window]
                    mask = scopes[window]["main"]
                    if not mask.any():
                        continue
                    actual_parts.append(wf["winning_rate"].to_numpy(dtype=float)[mask])
                    pred_parts.append(predictions[(window, seed, method)][mask])
                if not actual_parts:
                    continue
                actual_concat = np.concatenate(actual_parts)
                pred_concat = np.concatenate(pred_parts)
                period_rows.append(
                    {
                        "기간": period_label,
                        "시드": seed,
                        "방식": method,
                        **score_predictions(actual_concat, pred_concat),
                    }
                )
    period_frame = pd.DataFrame(period_rows)
    if not period_frame.empty:
        period_summary = (
            period_frame.groupby(["기간", "방식"], sort=False)
            .agg(
                n=("n", "mean"),
                MAE=("MAE", "mean"),
                중앙오차=("중앙오차", "mean"),
                적중05=("0.5%p 적중%", "mean"),
            )
            .reset_index()
        )
        print(period_summary.round(4).to_string(index=False))

    print("\n== 하한율 2%p 인상 외삽 검사 (C 구간 새 하한율 수준, 세 낙찰방법 전체) ==")
    if not extrapolation_frame.empty:
        extrap_summary = (
            extrapolation_frame.groupby("방식", sort=False)
            .agg(
                n=("n", "mean"),
                하한미만=("below", "mean"),
                하한미만비율=("below_ratio", "mean"),
                MAE=("MAE", "mean"),
                편향=("bias", "mean"),
            )
            .reindex([m for m in METHOD_ORDER if m in set(extrapolation_frame["방식"])])
            .reset_index()
        )
        print(extrap_summary.round(6).to_string(index=False))

    print("\n== 나머지 용역: (자) 통합 vs (가) 현행 (구간·시드 평균) ==")
    if not remaining_frame.empty:
        remaining_summary = (
            remaining_frame.groupby(["구분", "구간", "방식"], sort=False)
            .agg(
                n=("n", "mean"),
                MAE=("MAE", "mean"),
                중앙오차=("중앙오차", "mean"),
                적중05=("0.5%p 적중%", "mean"),
            )
            .reset_index()
        )
        print(remaining_summary.round(4).to_string(index=False))
    print("\n== 나머지 용역: A~C / A~D 통합 지표 (시드 평균) ==")
    if not remaining_period_frame.empty:
        remaining_period_summary = (
            remaining_period_frame.groupby(["구분", "기간", "방식"], sort=False)
            .agg(
                n=("n", "mean"),
                MAE=("MAE", "mean"),
                중앙오차=("중앙오차", "mean"),
                적중05=("0.5%p 적중%", "mean"),
            )
            .reset_index()
        )
        print(remaining_period_summary.round(4).to_string(index=False))

    paired_rows: list[dict[str, Any]] = []
    selection_windows = [window for window in SELECTION_WINDOWS if window in windows]
    all_windows = windows
    if selection_windows:
        for candidate in CANDIDATES:
            for baseline in COMPARE_METHODS:
                for seed in seeds:
                    for label, subset_windows in (
                        ("선택통합A-C", selection_windows),
                        ("전체통합A-D", all_windows),
                    ):
                        stats = _paired_scope(
                            scope="main",
                            windows_subset=subset_windows,
                            seed=seed,
                            candidate=candidate,
                            baseline=baseline,
                            window_frames=eval_windows,
                            scopes=scopes,
                            predictions=predictions,
                            rounds=rounds,
                        )
                        if stats is None:
                            continue
                        paired_rows.append(
                            {
                                "종류": label,
                                "구간": label,
                                "표본": "주",
                                "후보": candidate,
                                "기준선": baseline,
                                "시드": seed,
                                **stats,
                            }
                        )
        for window in windows:
            for candidate in CANDIDATES:
                for baseline in (CURRENT, CURRENT_FLOOR):
                    for seed in seeds:
                        stats = _paired_scope(
                            scope="main",
                            windows_subset=[window],
                            seed=seed,
                            candidate=candidate,
                            baseline=baseline,
                            window_frames=eval_windows,
                            scopes=scopes,
                            predictions=predictions,
                            rounds=rounds,
                        )
                        if stats is None:
                            continue
                        paired_rows.append(
                            {
                                "종류": "구간별",
                                "구간": window,
                                "표본": "주",
                                "후보": candidate,
                                "기준선": baseline,
                                "시드": seed,
                                **stats,
                            }
                        )
        for family in AWARD_METHODS:
            for candidate in CANDIDATES:
                for baseline in (CURRENT, CURRENT_FLOOR):
                    for seed in seeds:
                        stats = _paired_scope(
                            scope=f"main_family:{family}",
                            windows_subset=selection_windows,
                            seed=seed,
                            candidate=candidate,
                            baseline=baseline,
                            window_frames=eval_windows,
                            scopes=scopes,
                            predictions=predictions,
                            rounds=rounds,
                        )
                        if stats is None:
                            continue
                        paired_rows.append(
                            {
                                "종류": "낙찰방법통합A-C",
                                "구간": "A-C",
                                "표본": "주",
                                "낙찰방법": family,
                                "후보": candidate,
                                "기준선": baseline,
                                "시드": seed,
                                **stats,
                            }
                        )
        for industry in INDUSTRIES:
            for candidate in CANDIDATES:
                for baseline in (CURRENT, CURRENT_FLOOR):
                    for seed in seeds:
                        stats = _paired_scope(
                            scope=f"main_industry:{industry}",
                            windows_subset=selection_windows,
                            seed=seed,
                            candidate=candidate,
                            baseline=baseline,
                            window_frames=eval_windows,
                            scopes=scopes,
                            predictions=predictions,
                            rounds=rounds,
                        )
                        if stats is None:
                            continue
                        paired_rows.append(
                            {
                                "종류": "업종통합A-C",
                                "구간": "A-C",
                                "표본": "주",
                                "업종": INDUSTRY_LABELS[industry],
                                "후보": candidate,
                                "기준선": baseline,
                                "시드": seed,
                                **stats,
                            }
                        )
    paired_frame = pd.DataFrame(paired_rows)

    paired_remaining_rows: list[dict[str, Any]] = []
    if selection_windows:
        for scope_key, scope_label in REMAINING_SCOPES:
            for label, subset_windows in (
                ("선택통합A-C", selection_windows),
                ("전체통합A-D", all_windows),
            ):
                for seed in seeds:
                    stats = _paired_scope(
                        scope=scope_key,
                        windows_subset=subset_windows,
                        seed=seed,
                        candidate=UNIFIED,
                        baseline=CURRENT,
                        window_frames=eval_windows,
                        scopes=scopes,
                        predictions=predictions,
                        rounds=rounds,
                    )
                    if stats is None:
                        continue
                    paired_remaining_rows.append(
                        {
                            "종류": label,
                            "구간": label,
                            "구분": scope_label,
                            "후보": UNIFIED,
                            "기준선": CURRENT,
                            "시드": seed,
                            **stats,
                        }
                    )
        for window in windows:
            for seed in seeds:
                stats = _paired_scope(
                    scope="remaining",
                    windows_subset=[window],
                    seed=seed,
                    candidate=UNIFIED,
                    baseline=CURRENT,
                    window_frames=eval_windows,
                    scopes=scopes,
                    predictions=predictions,
                    rounds=rounds,
                )
                if stats is None:
                    continue
                paired_remaining_rows.append(
                    {
                        "종류": "구간별",
                        "구간": window,
                        "구분": "나머지 전체",
                        "후보": UNIFIED,
                        "기준선": CURRENT,
                        "시드": seed,
                        **stats,
                    }
                )
    paired_remaining_frame = pd.DataFrame(paired_remaining_rows)

    if not paired_frame.empty:
        print("\n== 주 평가 A-C 통합 쌍대 검정 (음수 = 후보 우세) ==")
        selection_table = paired_frame[(paired_frame["종류"] == "선택통합A-C")][
            ["후보", "기준선", "시드", "공고수", "평균차", "t", "CI하한", "CI상한", "유의"]
        ]
        print(selection_table.round(4).to_string(index=False))
        print("\n== 주 평가 A-D 통합 쌍대 검정 ==")
        all_table = paired_frame[(paired_frame["종류"] == "전체통합A-D")][
            ["후보", "기준선", "시드", "공고수", "평균차", "t", "CI하한", "CI상한", "유의"]
        ]
        print(all_table.round(4).to_string(index=False))
        print("\n== 주 평가 구간별 MAE 방향 요약 ==")
        window_direction = _sign_summary(
            result_frame,
            group_column="구간",
            group_values=tuple(windows),
            windows=windows,
            seeds=seeds,
            candidates=CANDIDATES,
            baselines=(CURRENT, CURRENT_FLOOR),
        )
        print(window_direction.round(4).to_string(index=False))
        print("\n== 주 평가 낙찰방법별 MAE 방향 요약 (A-C) ==")
        family_direction = _sign_summary(
            result_frame,
            group_column="낙찰방법",
            group_values=AWARD_METHODS,
            windows=selection_windows,
            seeds=seeds,
            candidates=CANDIDATES,
            baselines=(CURRENT, CURRENT_FLOOR),
        )
        print(family_direction.round(4).to_string(index=False))
        print("\n== 주 평가 업종별 MAE 방향 요약 (A-C) ==")
        industry_direction = _sign_summary(
            result_frame,
            group_column="업종",
            group_values=tuple(INDUSTRY_LABELS.values()),
            windows=selection_windows,
            seeds=seeds,
            candidates=CANDIDATES,
            baselines=(CURRENT, CURRENT_FLOOR),
        )
        print(industry_direction.round(4).to_string(index=False))

    if not paired_remaining_frame.empty:
        print("\n== 나머지 용역 쌍대 검정: (자) vs (가) (음수 = 통합 우세) ==")
        remaining_paired_table = paired_remaining_frame[
            paired_remaining_frame["구분"] == "나머지 전체"
        ][["종류", "구간", "시드", "공고수", "평균차", "t", "CI하한", "CI상한", "유의"]]
        print(remaining_paired_table.round(4).to_string(index=False))
        print("\n== 나머지 용역 구분별 A-C 통합 쌍대 요약 ==")
        remaining_summary_paired = paired_remaining_frame[
            paired_remaining_frame["종류"] == "선택통합A-C"
        ][["구분", "시드", "공고수", "평균차", "t", "CI하한", "CI상한", "유의"]]
        print(remaining_summary_paired.round(4).to_string(index=False))

    below_floor_counts = {
        method: int(below_frame.loc[below_frame["방식"] == method, "below"].sum())
        for method in METHOD_ORDER
        if not below_frame.empty
    }
    verdict_results = result_frame[
        (result_frame["표본"] == "주")
        & (result_frame["낙찰방법"] == "전체")
        & (result_frame["업종"] == "전체")
    ].to_dict(orient="records")
    verdict_paired = []
    if not paired_frame.empty and selection_windows:
        verdict_paired = paired_frame[
            (paired_frame["종류"] == "선택통합A-C")
            & paired_frame["후보"].isin(CANDIDATES)
            & paired_frame["기준선"].isin(COMPARE_METHODS)
        ].to_dict(orient="records")
    verdict_remaining = []
    if not paired_remaining_frame.empty and selection_windows:
        verdict_remaining = paired_remaining_frame[
            (paired_remaining_frame["종류"] == "선택통합A-C")
            & (paired_remaining_frame["구분"] == "나머지 전체")
            & (paired_remaining_frame["후보"] == UNIFIED)
            & (paired_remaining_frame["기준선"] == CURRENT)
        ].to_dict(orient="records")
    verdict = decide_verdict(
        verdict_results,
        verdict_paired,
        verdict_remaining,
        below_floor_counts,
    )
    print("\n== 판정 ==")
    print(f"판정: {verdict['verdict']} (선택: {verdict['selected']})")
    print(f"후보별 선택 구간 평균 MAE: {verdict['선택평균MAE']}")
    for candidate in CANDIDATES:
        print(f"  {candidate} 기준 {verdict['criteria'][candidate]}")
        for reason in verdict["reasons"][candidate][:8]:
            print(f"    - {reason}")

    out_dir = cache_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    result_frame.to_csv(out_dir / "main_results.csv", index=False)
    ref_table.to_csv(out_dir / "ref_table.csv", index=False)
    main_table.to_csv(out_dir / "main_table.csv", index=False)
    family_table.to_csv(out_dir / "family_table.csv", index=False)
    industry_table.to_csv(out_dir / "industry_table.csv", index=False)
    below_frame.to_csv(out_dir / "below_floor.csv", index=False)
    floor_amount_frame.to_csv(out_dir / "floor_amount.csv", index=False)
    lwlt_bias_frame.to_csv(out_dir / "lwlt_bias.csv", index=False)
    extrapolation_frame.to_csv(out_dir / "extrapolation.csv", index=False)
    remaining_frame.to_csv(out_dir / "remaining.csv", index=False)
    remaining_period_frame.to_csv(out_dir / "remaining_period.csv", index=False)
    period_frame.to_csv(out_dir / "period.csv", index=False)
    if not paired_frame.empty:
        paired_frame.to_csv(out_dir / "paired_main.csv", index=False)
    if not paired_remaining_frame.empty:
        paired_remaining_frame.to_csv(out_dir / "paired_remaining.csv", index=False)
    (out_dir / "verdict.json").write_text(
        json.dumps(
            {
                "verdict": verdict,
                "below_floor_counts": below_floor_counts,
                "new_floor_levels": new_floor_levels,
                "seeds": seeds,
                "windows": windows,
                "rounds": rounds,
            },
            ensure_ascii=False,
            indent=2,
            default=str,
        ),
        encoding="utf-8",
    )
    print(f"\n결과 저장: {out_dir}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="낙찰하한율 양수 초과분 구조 모델 오프라인 실험")
    parser.add_argument("--parquet", default=".cache/exp/dataset_Servc.parquet")
    parser.add_argument("--core4", default=".cache/exp/core4_ids.parquet")
    parser.add_argument("--seeds", default=DEFAULT_SEEDS)
    parser.add_argument("--windows", default="A,B,C,D")
    parser.add_argument("--threads", type=int, default=4)
    parser.add_argument("--rounds", type=int, default=1000)
    parser.add_argument("--max-train-rows", type=int, default=0)
    parser.add_argument("--sample-step", type=int, default=1)
    parser.add_argument("--smoke", action="store_true")
    args = parser.parse_args()
    return run_experiment(args)


if __name__ == "__main__":
    raise SystemExit(main())
