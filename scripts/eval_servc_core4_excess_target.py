#!/usr/bin/env python3
"""4개 업종 세 낙찰방법에서 낙찰하한율 대비 초과분 타깃을 오프라인으로 판정합니다.

현행 용역 모델은 절대 낙찰률을 예측합니다. 이 실험은 하한율이 있는 공고에서
타깃을 `winning_rate - lwlt_rate` (초과분)로 바꾸는 방식이 현행 모델과
하한율 기준선을 모두 이기는지 미리 고정한 기준으로 판정합니다.

비교 방식 여섯 가지:
    (가) 현행: 전체 용역 절대 낙찰률 모델
    (나) 현행+하한: (가) 예측을 하한율 아래로 내려가지 않게 절단
    (다) 하한율: 예측값을 하한율 그대로 사용
    (라) 하한+중앙값: 하한율 + 학습 구간 낙찰방법별 초과분 중앙값
    (마) 초과분 전체: 하한율 보유 전체 용역으로 초과분 타깃 모델 학습
    (바) 초과분 세방법: 하한율 보유 세 낙찰방법만으로 초과분 타깃 모델 학습

(마), (바)의 예측은 `lwlt_rate + max(0, 예측 초과분)` 입니다. (라)의 중앙값도
0 미만이면 0 으로 절단합니다. 학습은 업종 표시 이전 자료까지 포함한 전체 용역
또는 세 낙찰방법 전체로 하고, 4개 업종은 검증에만 씁니다. 업종 표시가 없는
세 낙찰방법 전체 수치도 참고로 함께 냅니다.

판정 기준 (결과를 보기 전에 고정):
    1. 선택 구간 A~C 각각에서 세 시드 모두 후보 MAE 가 (나),(다),(라) 보다 낮아야
       한다. D 는 후보 선택에 쓰지 않고 마지막 확인에서 같은 방향만 요구한다.
    2. 선택 구간 A~C 를 합친 쌍대 비교에서 시드마다 (나),(다),(라) 각각에 대해
       평균차 < 0, 공고 단위 부트스트랩 95% 구간 상한 < 0, 쌍대 t <= -1.96 이어야
       유의하게 이긴 것으로 본다.
    3. 선택 구간 A~C 평균 0.5%p 적중률이 (가) 현행 평균보다 낮아지면 안 된다.
    4. 위를 모두 만족하는 후보만 채택 후보로 본다. 하나라도 못 이기면 기각이다.
    5. D 구간(2026-11-16 이후)은 마지막 확인이며 방향이 어긋나면 채택하지 않는다.

시드는 42, 7, 2024 를 기본으로 하고 LightGBM 스레드는 4 이하로 제한합니다.
먼저 흐름만 확인하려면 `--smoke` 를 붙입니다.

사용법:
    .venv/bin/python scripts/eval_servc_core4_excess_target.py --smoke
    nice -n 10 .venv/bin/python scripts/eval_servc_core4_excess_target.py \
        --seeds 42,7,2024 --windows A,B,C,D --threads 4 --rounds 1000
"""

from __future__ import annotations

import argparse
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

from src.ml.features import (  # noqa: E402
    apply_categorical_dtypes,
    build_feature_frame,
    collect_category_levels,
)
from src.ml.institution_history import attach_institution_history  # noqa: E402
from src.ml.repeat_history import attach_repeat_history  # noqa: E402
from src.ml.trainer import (  # noqa: E402
    CATEGORICAL_FEATURES,
    CATEGORY_HYPERPARAMS,
    DEFAULT_VALIDATION_SPLIT,
    LGB_BASE_PARAMS,
    training_features_for_category,
)

CATEGORY = "Servc"
HIT_TOLERANCES = (0.1, 0.5)
INDUSTRIES = ("dispatch", "security", "sanitation", "job_placement")
INDUSTRY_LABELS = {
    "dispatch": "파견",
    "security": "경비",
    "sanitation": "위생관리",
    "job_placement": "유료직업소개",
}
AWARD_METHODS = ("적격심사", "제한적최저가", "소액수의견적")

WINDOW_ORDER = ("A", "B", "C", "D")
WINDOW_BOUNDS: dict[str, tuple[pd.Timestamp, pd.Timestamp | None]] = {
    "A": (pd.Timestamp("2025-11-01"), pd.Timestamp("2026-01-01")),
    "B": (pd.Timestamp("2026-01-01"), pd.Timestamp("2026-05-26")),
    "C": (pd.Timestamp("2026-05-26"), pd.Timestamp("2026-11-16")),
    "D": (pd.Timestamp("2026-11-16"), None),
}
SELECTION_WINDOWS = ("A", "B", "C")
CONFIRMATION_WINDOW = "D"

CURRENT = "가"
CURRENT_FLOOR = "나"
FLOOR = "다"
FLOOR_MEDIAN = "라"
EXCESS_ALL = "마"
EXCESS_THREE = "바"
METHOD_ORDER = (CURRENT, CURRENT_FLOOR, FLOOR, FLOOR_MEDIAN, EXCESS_ALL, EXCESS_THREE)
METHOD_LABELS = {
    CURRENT: "(가) 현행",
    CURRENT_FLOOR: "(나) 현행+하한",
    FLOOR: "(다) 하한율",
    FLOOR_MEDIAN: "(라) 하한+중앙값",
    EXCESS_ALL: "(마) 초과분 전체",
    EXCESS_THREE: "(바) 초과분 세방법",
}
CANDIDATES = (EXCESS_ALL, EXCESS_THREE)
BASELINES = (CURRENT_FLOOR, FLOOR, FLOOR_MEDIAN)
REFERENCE = CURRENT
COMPARE_METHODS = (CURRENT, CURRENT_FLOOR, FLOOR, FLOOR_MEDIAN)
SIGNIFICANCE_T = -1.96
BOOTSTRAP_SEED = 42
DEFAULT_SEEDS = "42,7,2024"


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


def award_family(value: Any) -> str:
    """낙찰방법 문자열을 세 제도 가족으로 접습니다."""
    text = "" if pd.isna(value) else str(value)
    for family in AWARD_METHODS:
        if text.startswith(family):
            return family
    return "기타"


def assign_window(value: Any) -> str | None:
    """개찰 시각을 미리 고정한 검증 구간 A~D 로 보냅니다."""
    if value is None:
        return None
    timestamp = pd.Timestamp(value)
    if pd.isna(timestamp):
        return None
    for window in WINDOW_ORDER:
        start, end = WINDOW_BOUNDS[window]
        if timestamp >= start and (end is None or timestamp < end):
            return window
    return None


def assign_windows(values: pd.Series) -> pd.Series:
    """assign_window 의 벡터판입니다."""
    timestamps = pd.to_datetime(values, errors="coerce")
    out = pd.Series([None] * len(timestamps), index=values.index, dtype=object)
    for window in WINDOW_ORDER:
        start, end = WINDOW_BOUNDS[window]
        mask = timestamps >= start
        if end is not None:
            mask &= timestamps < end
        out[mask] = window
    return out


def apply_floor_rule(prediction: Any, lwlt: Any) -> np.ndarray:
    """예측을 하한율 아래로 내려가지 않게 절단합니다."""
    return np.maximum(np.asarray(prediction, dtype=float), np.asarray(lwlt, dtype=float))


def apply_excess_prediction(lwlt: Any, raw_excess_prediction: Any) -> np.ndarray:
    """초과분 예측을 0 미만에서 절단한 뒤 하한율에 더합니다."""
    return np.asarray(lwlt, dtype=float) + np.maximum(
        np.asarray(raw_excess_prediction, dtype=float), 0.0
    )


def training_excess_medians(frame: pd.DataFrame) -> tuple[dict[str, float], float]:
    """학습 구간의 낙찰방법별 초과분 중앙값과 전체 중앙값을 계산합니다."""
    usable = frame["winning_rate"].notna() & frame["raw_lwlt"].notna()
    if not usable.any():
        raise ValueError("초과분 중앙값을 계산할 하한율 보유 학습 행이 없습니다")
    excess = frame.loc[usable, "winning_rate"].astype(float) - frame.loc[usable, "raw_lwlt"].astype(
        float
    )
    families = frame.loc[usable, "family"].astype(str)
    medians = excess.groupby(families).median()
    return {str(key): float(value) for key, value in medians.items()}, float(excess.median())


def apply_median_excess(
    lwlt: Any,
    families: Any,
    medians: dict[str, float],
    fallback: float,
) -> np.ndarray:
    """하한율에 학습 구간 초과분 중앙값을 더합니다. 없는 가족은 전체 중앙값을 씁니다."""
    mapped = (
        pd.Series(np.asarray(families, dtype=object)).map(medians).fillna(float(fallback))
    ).to_numpy(dtype=float)
    return apply_excess_prediction(lwlt, mapped)


def score_predictions(actual: Any, prediction: Any) -> dict[str, float | int]:
    """낙찰률 공간에서 MAE, 중앙오차, 0.1%p·0.5%p 적중률을 계산합니다."""
    actual_array = np.asarray(actual, dtype=float)
    prediction_array = np.asarray(prediction, dtype=float)
    count = len(actual_array)
    if count == 0:
        return {
            "n": 0,
            "MAE": float("nan"),
            "중앙오차": float("nan"),
            "0.1%p 적중%": float("nan"),
            "0.5%p 적중%": float("nan"),
        }
    error = np.abs(prediction_array - actual_array)
    out: dict[str, float | int] = {
        "n": int(count),
        "MAE": float(error.mean()),
        "중앙오차": float(np.median(error)),
    }
    for tolerance in HIT_TOLERANCES:
        out[f"{tolerance:g}%p 적중%"] = float((error <= tolerance).mean() * 100.0)
    return out


def _bootstrap_means(
    sums: np.ndarray,
    counts: np.ndarray,
    rounds: int,
    rng: np.random.Generator,
    chunk: int = 100,
) -> np.ndarray:
    """공고 단위 재표집 평균을 메모리 상한을 두고 계산합니다."""
    notice_count = len(sums)
    out = np.empty(rounds, dtype=float)
    done = 0
    while done < rounds:
        width = min(chunk, rounds - done)
        indices = rng.integers(0, notice_count, size=(width, notice_count))
        out[done : done + width] = sums[indices].sum(axis=1) / counts[indices].sum(axis=1)
        done += width
    return out


def paired_stats(
    base_error: Any,
    candidate_error: Any,
    notices: Any,
    *,
    rounds: int = 1000,
    seed: int = BOOTSTRAP_SEED,
) -> dict[str, float | int | bool]:
    """같은 공고의 대응표본 MAE 차이, t, 공고 단위 부트스트랩 95% 구간입니다."""
    base_array = np.asarray(base_error, dtype=float)
    candidate_array = np.asarray(candidate_error, dtype=float)
    if len(base_array) != len(candidate_array):
        raise ValueError("대응표본 길이가 서로 다릅니다")
    if len(base_array) < 2:
        raise ValueError("대응표본이 2건 미만입니다")
    notice_array = np.asarray(notices, dtype=object)
    diff = candidate_array - base_array
    mean_diff = float(diff.mean())
    standard_error = float(diff.std(ddof=1) / np.sqrt(len(diff)))
    if standard_error > 0:
        t_value = float(mean_diff / standard_error)
    elif mean_diff == 0:
        t_value = 0.0
    else:
        t_value = float(np.sign(mean_diff) * 1e9)
    grouped = (
        pd.DataFrame({"notice": notice_array, "diff": diff})
        .groupby("notice", sort=False)["diff"]
        .agg(["sum", "count"])
    )
    sums = grouped["sum"].to_numpy(dtype=float)
    counts = grouped["count"].to_numpy(dtype=float)
    if rounds > 0:
        rng = np.random.default_rng(seed)
        bootstrap = _bootstrap_means(sums, counts, rounds, rng)
        ci_low, ci_high = np.quantile(bootstrap, [0.025, 0.975])
    else:
        ci_low = ci_high = mean_diff
    significant = bool(mean_diff < 0 and ci_high < 0 and t_value <= SIGNIFICANCE_T)
    return {
        "공고수": len(sums),
        "평균차": mean_diff,
        "t": t_value,
        "CI하한": float(ci_low),
        "CI상한": float(ci_high),
        "유의": significant,
    }


def decide_verdict(
    results: list[dict[str, Any]],
    paired_overall: list[dict[str, Any]],
    *,
    candidates: tuple[str, ...] = CANDIDATES,
    baselines: tuple[str, ...] = BASELINES,
    reference: str = REFERENCE,
    selection_windows: tuple[str, ...] = SELECTION_WINDOWS,
    confirmation_window: str = CONFIRMATION_WINDOW,
) -> dict[str, Any]:
    """미리 고정한 기준으로 후보별 채택 여부를 판정합니다."""
    index = {(str(r["방식"]), str(r["구간"]), str(r["시드"])): r for r in results}
    paired_index = {(str(p["후보"]), str(p["기준선"]), str(p["시드"])): p for p in paired_overall}
    seeds = sorted(
        {r["시드"] for r in results}, key=lambda value: (isinstance(value, str), str(value))
    )
    evaluation: dict[str, dict[str, Any]] = {}
    for candidate in candidates:
        reasons: list[str] = []
        for baseline in baselines:
            for seed in seeds:
                for window in selection_windows:
                    cand_row = index.get((str(candidate), str(window), str(seed)))
                    base_row = index.get((str(baseline), str(window), str(seed)))
                    if cand_row is None or base_row is None:
                        reasons.append(f"누락:{candidate}/{window}/{seed}")
                        continue
                    if not float(cand_row["MAE"]) < float(base_row["MAE"]):
                        reasons.append(
                            f"방향:{window}/seed={seed}/{baseline} "
                            f"{float(cand_row['MAE']):.4f}>={float(base_row['MAE']):.4f}"
                        )
                cand_confirm = index.get((str(candidate), str(confirmation_window), str(seed)))
                base_confirm = index.get((str(baseline), str(confirmation_window), str(seed)))
                if cand_confirm is None or base_confirm is None:
                    reasons.append(f"확인누락:{candidate}/{confirmation_window}/{seed}")
                elif not float(cand_confirm["MAE"]) < float(base_confirm["MAE"]):
                    reasons.append(
                        f"확인방향:{confirmation_window}/seed={seed}/{baseline} "
                        f"{float(cand_confirm['MAE']):.4f}>={float(base_confirm['MAE']):.4f}"
                    )
            for seed in seeds:
                paired = paired_index.get((str(candidate), str(baseline), str(seed)))
                if paired is None:
                    reasons.append(f"쌍대누락:{candidate}/{baseline}/{seed}")
                    continue
                if not (
                    float(paired["평균차"]) < 0
                    and float(paired["CI상한"]) < 0
                    and float(paired["t"]) <= SIGNIFICANCE_T
                ):
                    reasons.append(
                        f"유의성:{candidate}/{baseline}/seed={seed} "
                        f"평균차={float(paired['평균차']):+.4f} "
                        f"CI상한={float(paired['CI상한']):+.4f} t={float(paired['t']):+.2f}"
                    )
        candidate_hits = [
            float(r["0.5%p 적중%"])
            for r in results
            if str(r["방식"]) == str(candidate) and str(r["구간"]) in selection_windows
        ]
        reference_hits = [
            float(r["0.5%p 적중%"])
            for r in results
            if str(r["방식"]) == str(reference) and str(r["구간"]) in selection_windows
        ]
        if not candidate_hits or not reference_hits:
            reasons.append(f"적중률누락:{candidate}")
        elif float(np.mean(candidate_hits)) < float(np.mean(reference_hits)):
            reasons.append(
                f"적중률악화:{candidate} {float(np.mean(candidate_hits)):.4f}"
                f"<{float(np.mean(reference_hits)):.4f}"
            )
        mean_mae = float(
            np.mean(
                [
                    float(r["MAE"])
                    for r in results
                    if str(r["방식"]) == str(candidate) and str(r["구간"]) in selection_windows
                ]
            )
        )
        evaluation[candidate] = {
            "passed": not reasons,
            "reasons": reasons,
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
        "선택평균MAE": {name: evaluation[name]["선택평균MAE"] for name in candidates},
    }


def attach_core4_flags(raw: pd.DataFrame, core4_path: Path) -> pd.DataFrame:
    """core4_ids parquet 의 업종 표시를 공고 번호로 붙입니다."""
    core4 = pd.read_parquet(core4_path)
    missing_core4 = [column for column in ("bid_ntce_no", *INDUSTRIES) if column not in core4]
    if missing_core4:
        raise ValueError(f"core4 파일에 필요한 열이 없습니다: {missing_core4}")
    flags = core4.groupby("bid_ntce_no", as_index=False)[list(INDUSTRIES)].max()
    out = raw.merge(flags, on="bid_ntce_no", how="left")
    for column in INDUSTRIES:
        out[column] = out[column].fillna(False).astype(bool)
    out["any4"] = out[list(INDUSTRIES)].any(axis=1)
    return out


def build_frame(dataset_path: Path, core4_path: Path, sample_step: int = 1) -> pd.DataFrame:
    """운영 trainer 와 같은 단일 특징 공급원으로 평가 프레임을 만듭니다."""
    raw = pd.read_parquet(dataset_path)
    raw = raw[raw["winning_rate"].notna()].copy()
    raw["openg_dt"] = pd.to_datetime(raw["openg_dt"], errors="coerce")
    raw = attach_core4_flags(raw, core4_path)
    raw = raw.sort_values("openg_dt", kind="mergesort").reset_index(drop=True)
    if sample_step > 1:
        raw = raw.iloc[::sample_step].reset_index(drop=True)
    raw = attach_institution_history(raw)
    raw = attach_repeat_history(raw)

    frame = pd.DataFrame(build_feature_frame(raw.to_dict(orient="records")))
    levels = collect_category_levels(frame)
    frame = apply_categorical_dtypes(frame, levels)
    frame["openg_dt"] = raw["openg_dt"].to_numpy()
    frame["winning_rate"] = raw["winning_rate"].to_numpy(dtype=float)
    frame["raw_lwlt"] = raw["lwlt_rate"].to_numpy(dtype=float)
    frame["raw_method"] = raw["sucsfbid_mthd_nm"].fillna("").astype(str).to_numpy()
    frame["family"] = [award_family(value) for value in raw["sucsfbid_mthd_nm"]]
    frame["bid_ntce_no"] = raw["bid_ntce_no"].astype(str).to_numpy()
    for column in INDUSTRIES:
        frame[column] = raw[column].to_numpy(dtype=bool)
    frame["any4"] = raw["any4"].to_numpy(dtype=bool)
    frame["window"] = assign_windows(raw["openg_dt"]).to_numpy()
    return frame


def fit_operational(
    train_frame: pd.DataFrame,
    y: np.ndarray,
    features: list[str],
    seed: int,
    n_jobs: int,
) -> lgb.LGBMRegressor:
    """운영 3단계를 재현합니다. 시간순 분할 -> 조기 종료 -> 전량 재적합."""
    params = {
        **LGB_BASE_PARAMS,
        **CATEGORY_HYPERPARAMS[CATEGORY]["lightgbm"],
        "random_state": seed,
        "n_jobs": n_jobs,
    }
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


def _predict(
    model: lgb.LGBMRegressor, features_frame: pd.DataFrame, features: list[str]
) -> np.ndarray:
    return np.asarray(model.predict(features_frame[features]), dtype=float)


def _scope_masks(window_frame: pd.DataFrame) -> dict[str, np.ndarray]:
    any4 = window_frame["any4"].to_numpy(dtype=bool)
    families = window_frame["family"].to_numpy()
    all_rows = np.ones(len(window_frame), dtype=bool)
    scopes: dict[str, np.ndarray] = {
        "main": all_rows & any4,
        "ref": all_rows,
    }
    for family in AWARD_METHODS:
        scopes[f"main_family:{family}"] = any4 & (families == family)
    for industry in INDUSTRIES:
        scopes[f"main_industry:{industry}"] = any4 & window_frame[industry].to_numpy(dtype=bool)
    return scopes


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
) -> pd.DataFrame:
    subset = result_frame[result_frame["표본"] == "주"]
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
) -> pd.DataFrame:
    subset = result_frame[result_frame["표본"] == "주"]
    subset = subset[subset["구간"].isin(windows)]
    rows: list[dict[str, Any]] = []
    for group_value in group_values:
        group_cells = subset[subset[group_column] == group_value]
        if group_cells.empty:
            continue
        for candidate in CANDIDATES:
            for baseline in BASELINES:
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
    ref_rounds = min(rounds, 300)
    if args.smoke:
        if sample_step <= 1:
            sample_step = 10
        if max_train_rows <= 0:
            max_train_rows = 20000
        rounds = min(rounds, 100)
        ref_rounds = min(rounds, 50)
        if args.seeds == DEFAULT_SEEDS:
            seeds = [42]
    ref_rounds = min(ref_rounds, 200) if not args.smoke else ref_rounds
    threads = min(max(1, int(args.threads)), 4)

    started = time.perf_counter()
    frame = build_frame(dataset_path, core4_path, sample_step=sample_step)
    print(
        f"특징 프레임 {len(frame):,}행 생성: {time.perf_counter() - started:.1f}초 "
        f"(표본 간격 {sample_step}, 스레드 {threads})",
        flush=True,
    )

    eval_base = frame[
        frame["window"].isin(windows)
        & frame["family"].isin(AWARD_METHODS)
        & frame["raw_lwlt"].notna()
        & frame["winning_rate"].notna()
    ].copy()
    if eval_base.empty:
        print("평가 대상 행이 없습니다.")
        return 1

    eval_by_window: dict[str, pd.DataFrame] = {
        window: eval_base[eval_base["window"] == window].reset_index(drop=True)
        for window in windows
    }
    print("\n== 구간별 평가 건수 ==")
    count_rows = []
    for window in windows:
        window_frame = eval_by_window[window]
        count_rows.append(
            {
                "구간": window,
                "주(4개업종,세방법)": int(window_frame["any4"].sum()),
                "참고(전체,세방법)": len(window_frame),
            }
        )
    print(pd.DataFrame(count_rows).to_string(index=False))

    print("\n== 구간 x 낙찰방법 건수 (주 평가, 모든 시드 공통) ==")
    count_family = []
    for window in windows:
        window_frame = eval_by_window[window]
        main_frame = window_frame[window_frame["any4"]]
        row = {"구간": window}
        for family in AWARD_METHODS:
            row[family] = int((main_frame["family"] == family).sum())
        count_family.append(row)
    print(pd.DataFrame(count_family).to_string(index=False))

    print("\n== 업종별 건수 (주 평가, 구간 합계) ==")
    main_eval = eval_base[eval_base["any4"]]
    for industry in INDUSTRIES:
        per_window = {window: int(eval_by_window[window][industry].sum()) for window in windows}
        print(
            f"  {INDUSTRY_LABELS[industry]}({industry}): 전체 {int(main_eval[industry].sum())}건 "
            f"{per_window}"
        )
    if "C" in windows:
        c_frame = eval_by_window["C"]
        c_main = c_frame[c_frame["any4"]]
        monthly = c_main["openg_dt"].dt.to_period("M").astype(str).value_counts().sort_index()
        print(
            "  C 구간 월별 건수(주 평가): "
            + ", ".join(f"{month}={int(count)}" for month, count in monthly.items())
        )
    print(
        f"\n학습 구간: 각 검증 구간 시작 전 자료만 사용 · 시드 {seeds} · "
        f"부트스트랩 {rounds}회(참고 {ref_rounds}회) · 최대 학습행 {max_train_rows or '제한없음'}"
    )

    features = training_features_for_category(CATEGORY)
    predictions: dict[tuple[str, int, str], np.ndarray] = {}
    scopes: dict[str, dict[str, np.ndarray]] = {}
    for window in windows:
        window_frame = eval_by_window[window]
        scopes[window] = _scope_masks(window_frame)
        start, _ = WINDOW_BOUNDS[window]
        train_prefix = frame[frame["openg_dt"] < start]
        current_train = train_prefix
        excess_all_train = train_prefix[train_prefix["raw_lwlt"].notna()]
        excess_three_train = excess_all_train[excess_all_train["family"].isin(AWARD_METHODS)]
        medians, fallback = training_excess_medians(train_prefix)
        if max_train_rows > 0:
            current_train = current_train.tail(max_train_rows)
            excess_all_train = excess_all_train.tail(max_train_rows)
            excess_three_train = excess_three_train.tail(max_train_rows)
        if current_train.empty or excess_all_train.empty or excess_three_train.empty:
            print(f"[{window}] 학습 자료가 비었습니다. 건너뜁니다.")
            continue

        lwlt = window_frame["raw_lwlt"].to_numpy(dtype=float)
        current_y = current_train["winning_rate"].to_numpy(dtype=float)
        excess_all_y = excess_all_train["winning_rate"].to_numpy(dtype=float) - excess_all_train[
            "raw_lwlt"
        ].to_numpy(dtype=float)
        excess_three_y = excess_three_train["winning_rate"].to_numpy(
            dtype=float
        ) - excess_three_train["raw_lwlt"].to_numpy(dtype=float)
        print(
            f"\n[{window}] 학습 현행 {len(current_train):,} / 초과분 전체 {len(excess_all_train):,} "
            f"/ 초과분 세방법 {len(excess_three_train):,} · "
            f"중앙값(적격심사={medians.get('적격심사', float('nan')):.4f}, "
            f"제한적최저가={medians.get('제한적최저가', float('nan')):.4f}, "
            f"소액수의견적={medians.get('소액수의견적', float('nan')):.4f}, 전체={fallback:.4f})",
            flush=True,
        )
        for seed in seeds:
            fit_started = time.perf_counter()
            model_current = fit_operational(current_train, current_y, features, seed, threads)
            pred_current = _predict(model_current, window_frame, features)
            model_excess_all = fit_operational(
                excess_all_train, excess_all_y, features, seed, threads
            )
            raw_excess_all = _predict(model_excess_all, window_frame, features)
            model_excess_three = fit_operational(
                excess_three_train, excess_three_y, features, seed, threads
            )
            raw_excess_three = _predict(model_excess_three, window_frame, features)

            predictions[(window, seed, CURRENT)] = pred_current
            predictions[(window, seed, CURRENT_FLOOR)] = apply_floor_rule(pred_current, lwlt)
            predictions[(window, seed, FLOOR)] = lwlt.copy()
            predictions[(window, seed, FLOOR_MEDIAN)] = apply_median_excess(
                lwlt, window_frame["family"].to_numpy(), medians, fallback
            )
            predictions[(window, seed, EXCESS_ALL)] = apply_excess_prediction(lwlt, raw_excess_all)
            predictions[(window, seed, EXCESS_THREE)] = apply_excess_prediction(
                lwlt, raw_excess_three
            )
            print(
                f"  seed={seed} 학습 완료 {time.perf_counter() - fit_started:.1f}초",
                flush=True,
            )

    result_rows: list[dict[str, Any]] = []
    for window in windows:
        window_frame = eval_by_window[window]
        actual = window_frame["winning_rate"].to_numpy(dtype=float)
        scope_masks = scopes[window]
        for seed in seeds:
            for method in METHOD_ORDER:
                prediction = predictions.get((window, seed, method))
                if prediction is None:
                    continue
                main_mask = scope_masks["main"]
                metrics = score_predictions(actual[main_mask], prediction[main_mask])
                result_rows.append(
                    {
                        "표본": "주",
                        "구간": window,
                        "시드": seed,
                        "방식": method,
                        "낙찰방법": "전체",
                        "업종": "전체",
                        **metrics,
                    }
                )
                ref_metrics = score_predictions(actual, prediction)
                result_rows.append(
                    {
                        "표본": "참고",
                        "구간": window,
                        "시드": seed,
                        "방식": method,
                        "낙찰방법": "전체",
                        "업종": "전체",
                        **ref_metrics,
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
    result_frame = pd.DataFrame(result_rows)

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

    paired_rows: list[dict[str, Any]] = []
    selection_windows = [window for window in SELECTION_WINDOWS if window in windows]
    all_windows = windows
    if selection_windows:
        for candidate in CANDIDATES:
            for baseline in COMPARE_METHODS:
                for seed in seeds:
                    for label, subset_windows, stat_rounds in (
                        ("선택통합A-C", selection_windows, rounds),
                        ("전체통합A-D", all_windows, rounds),
                    ):
                        stats = _paired_scope(
                            scope="main",
                            windows_subset=subset_windows,
                            seed=seed,
                            candidate=candidate,
                            baseline=baseline,
                            window_frames=eval_by_window,
                            scopes=scopes,
                            predictions=predictions,
                            rounds=stat_rounds,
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
                for baseline in BASELINES:
                    for seed in seeds:
                        stats = _paired_scope(
                            scope="main",
                            windows_subset=[window],
                            seed=seed,
                            candidate=candidate,
                            baseline=baseline,
                            window_frames=eval_by_window,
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
                for baseline in COMPARE_METHODS:
                    for seed in seeds:
                        stats = _paired_scope(
                            scope=f"main_family:{family}",
                            windows_subset=selection_windows,
                            seed=seed,
                            candidate=candidate,
                            baseline=baseline,
                            window_frames=eval_by_window,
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
        for candidate in CANDIDATES:
            for baseline in COMPARE_METHODS:
                for seed in seeds:
                    stats = _paired_scope(
                        scope="ref",
                        windows_subset=selection_windows,
                        seed=seed,
                        candidate=candidate,
                        baseline=baseline,
                        window_frames=eval_by_window,
                        scopes=scopes,
                        predictions=predictions,
                        rounds=ref_rounds,
                    )
                    if stats is None:
                        continue
                    paired_rows.append(
                        {
                            "종류": "참고통합A-C",
                            "구간": "A-C",
                            "표본": "참고",
                            "후보": candidate,
                            "기준선": baseline,
                            "시드": seed,
                            **stats,
                        }
                    )
    paired_frame = pd.DataFrame(paired_rows)

    if not paired_frame.empty and selection_windows:
        print("\n== 주 평가 A-C 통합 쌍대 검정 (음수 = 후보 우세) ==")
        selection_table = paired_frame[(paired_frame["종류"] == "선택통합A-C")][
            ["후보", "기준선", "시드", "공고수", "평균차", "t", "CI하한", "CI상한", "유의"]
        ]
        print(selection_table.round(4).to_string(index=False))

        print("\n== 주 평가 A-C 통합 쌍대 요약 (후보 vs 나·다·라) ==")
        selection_baseline = selection_table[selection_table["기준선"].isin(BASELINES)]
        grouped = (
            selection_baseline.groupby(["후보", "기준선"], sort=False)
            .agg(
                유의시드수=("유의", "sum"),
                시드수=("유의", "size"),
                평균차=("평균차", "mean"),
                CI상한최대=("CI상한", "max"),
                t최대=("t", "max"),
            )
            .reset_index()
        )
        print(grouped.round(4).to_string(index=False))

        print("\n== 주 평가 A-D 통합 쌍대 요약 (후보 vs 나·다·라) ==")
        all_table = paired_frame[
            (paired_frame["종류"] == "전체통합A-D") & paired_frame["기준선"].isin(BASELINES)
        ]
        all_grouped = (
            all_table.groupby(["후보", "기준선"], sort=False)
            .agg(
                유의시드수=("유의", "sum"),
                시드수=("유의", "size"),
                평균차=("평균차", "mean"),
                CI상한최대=("CI상한", "max"),
                t최대=("t", "max"),
            )
            .reset_index()
        )
        print(all_grouped.round(4).to_string(index=False))

        print("\n== 주 평가 구간별 쌍대 요약 ==")
        window_table = paired_frame[paired_frame["종류"] == "구간별"]
        window_summary = (
            window_table.groupby(["구간", "후보", "기준선"], sort=False)
            .agg(
                유의시드수=("유의", "sum"),
                시드수=("유의", "size"),
                평균차=("평균차", "mean"),
                CI상한최대=("CI상한", "max"),
            )
            .reset_index()
        )
        print(window_summary.round(4).to_string(index=False))

        print("\n== 주 평가 구간별·시드별 MAE 방향 요약 (후보 < 기준선 칸 수) ==")
        direction = []
        for window in windows:
            for candidate in CANDIDATES:
                for baseline in BASELINES:
                    improved = 0
                    compared = 0
                    differences = []
                    for seed in seeds:
                        cand = result_frame[
                            (result_frame["표본"] == "주")
                            & (result_frame["낙찰방법"] == "전체")
                            & (result_frame["업종"] == "전체")
                            & (result_frame["방식"] == candidate)
                            & (result_frame["구간"] == window)
                            & (result_frame["시드"] == seed)
                        ]
                        base = result_frame[
                            (result_frame["표본"] == "주")
                            & (result_frame["낙찰방법"] == "전체")
                            & (result_frame["업종"] == "전체")
                            & (result_frame["방식"] == baseline)
                            & (result_frame["구간"] == window)
                            & (result_frame["시드"] == seed)
                        ]
                        if cand.empty or base.empty:
                            continue
                        compared += 1
                        diff = float(cand["MAE"].iloc[0]) - float(base["MAE"].iloc[0])
                        differences.append(diff)
                        if diff < 0:
                            improved += 1
                    direction.append(
                        {
                            "구간": window,
                            "후보": candidate,
                            "기준선": baseline,
                            "개선시드": f"{improved}/{compared}",
                            "평균MAE차": float(np.mean(differences))
                            if differences
                            else float("nan"),
                        }
                    )
        print(pd.DataFrame(direction).round(4).to_string(index=False))

        print("\n== 주 평가 낙찰방법별 쌍대 요약 (A-C 통합) ==")
        family_paired = paired_frame[
            (paired_frame["종류"] == "낙찰방법통합A-C") & paired_frame["기준선"].isin(BASELINES)
        ]
        family_summary = (
            family_paired.groupby(["낙찰방법", "후보", "기준선"], sort=False)
            .agg(
                유의시드수=("유의", "sum"),
                시드수=("유의", "size"),
                평균차=("평균차", "mean"),
                CI상한최대=("CI상한", "max"),
            )
            .reset_index()
        )
        print(family_summary.round(4).to_string(index=False))

        print("\n== 주 평가 낙찰방법별 MAE 방향 요약 (A-C, 후보 < 기준선 칸 수) ==")
        family_direction = _sign_summary(
            result_frame,
            group_column="낙찰방법",
            group_values=AWARD_METHODS,
            windows=selection_windows,
            seeds=seeds,
        )
        print(family_direction.round(4).to_string(index=False))

        print("\n== 주 평가 업종별 MAE 방향 요약 (A-D, 후보 < 기준선 칸 수) ==")
        industry_direction = _sign_summary(
            result_frame,
            group_column="업종",
            group_values=tuple(INDUSTRY_LABELS.values()),
            windows=windows,
            seeds=seeds,
        )
        print(industry_direction.round(4).to_string(index=False))

        print("\n== 참고(업종 무관 세 낙찰방법) A-C 통합 쌍대 요약 ==")
        ref_paired = paired_frame[paired_frame["종류"] == "참고통합A-C"]
        ref_summary = (
            ref_paired.groupby(["후보", "기준선"], sort=False)
            .agg(
                유의시드수=("유의", "sum"),
                시드수=("유의", "size"),
                평균차=("평균차", "mean"),
                CI상한최대=("CI상한", "max"),
                t최대=("t", "max"),
            )
            .reset_index()
        )
        print(ref_summary.round(4).to_string(index=False))

    main_overall = result_frame[
        (result_frame["표본"] == "주")
        & (result_frame["낙찰방법"] == "전체")
        & (result_frame["업종"] == "전체")
    ]
    verdict_paired = []
    if not paired_frame.empty and selection_windows:
        verdict_paired = paired_frame[
            (paired_frame["종류"] == "선택통합A-C")
            & paired_frame["후보"].isin(CANDIDATES)
            & paired_frame["기준선"].isin(BASELINES)
        ].to_dict(orient="records")
    verdict = decide_verdict(
        main_overall.to_dict(orient="records"),
        verdict_paired,
    )
    print("\n== 판정 ==")
    print(f"판정: {verdict['verdict']} (선택: {verdict['selected']})")
    print(f"후보별 선택 구간 평균 MAE: {verdict['선택평균MAE']}")
    for candidate in CANDIDATES:
        reasons = verdict["reasons"][candidate]
        print(f"  {candidate} 사유 {len(reasons)}건")
        for reason in reasons[:8]:
            print(f"    - {reason}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="core4 낙찰하한율 초과분 타깃 오프라인 실험")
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
