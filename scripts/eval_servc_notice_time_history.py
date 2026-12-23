"""용역 공고 게시 시각 기준 이력 특징 재계산 실험(실험 2).

cached 특징의 `inst_*` 와 `repeat_*` 이력을 `openg_dt < bid_ntce_dt` 인 결과만으로
다시 계산하고, 기존 이력과 새 이력의 학습 프레임으로 현재 모델과 새 모델
(하한율+로그 양수 초과분)을 각각 다시 학습해 같은 평가 행에서 짝 비교한다.

사용:
    nice -n 10 uv run python scripts/eval_servc_notice_time_history.py
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import warnings
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

warnings.filterwarnings("ignore")

from scripts.eval_servc_core4_excess_target import (  # noqa: E402
    AWARD_METHODS,
    WINDOW_BOUNDS,
    WINDOW_ORDER,
    apply_floor_rule,
)
from scripts.eval_servc_positive_excess import (  # noqa: E402
    apply_log_excess_prediction,
    fit_operational,
    paired_stats,
    prepare_positive_target,
)
from src.ml.features import apply_categorical_dtypes, collect_category_levels  # noqa: E402
from src.ml.repeat_history import (  # noqa: E402
    DEFAULT_REPEAT_RATE,
    NO_HISTORY_DAYS,
    VALID_RATE_MAX,
    VALID_RATE_MIN,
    repeat_key,
)
from src.ml.trainer import training_features_for_category  # noqa: E402

FRAME_PATH = ROOT / ".cache" / "exp" / "positive_excess" / "frame_step1_v1.parquet"
DATASET_PATH = ROOT / ".cache" / "exp" / "dataset_Servc.parquet"
CACHE_DIR = ROOT / ".cache" / "exp" / "win_outcome"
HISTORY_CACHE = CACHE_DIR / "announcement_history.parquet"
PRED_DIR = CACHE_DIR / "exp2_preds"
RESULT_PATH = CACHE_DIR / "exp2_results.json"
HISTORY_COLUMNS = (
    "inst_hist_rate",
    "inst_sample_cnt",
    "inst_ewm_rate",
    "is_repeat",
    "repeat_cnt",
    "repeat_hist_rate",
    "repeat_prev_rate",
    "repeat_hist_std",
    "repeat_days_since",
)
EWM_HALFLIFE = 20.0
DEFAULT_INSTITUTION_RATE = 0.9011
HISTORY_MIN_SAMPLES = 5
UPPER_BOUND_LIMIT = 0.005
SEED = 42


def _institution_arrays(
    t_source: np.ndarray,
    t_target: np.ndarray,
    rate: np.ndarray,
    keys: pd.Series,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    n = len(rate)
    hist = np.full(n, DEFAULT_INSTITUTION_RATE, dtype=float)
    count = np.zeros(n, dtype=np.int64)
    ewm = np.full(n, DEFAULT_INSTITUTION_RATE, dtype=float)
    valid = np.isfinite(rate)
    decay = 0.5 ** (1.0 / EWM_HALFLIFE)
    groups = pd.Series(np.arange(n)).groupby(keys, sort=False).indices
    for index in groups.values():
        position = np.asarray(index, dtype=np.int64)
        local_valid = valid[position]
        if not local_valid.any():
            continue
        local_pos = position[local_valid]
        order = np.argsort(t_source[local_pos], kind="stable")
        source_pos = local_pos[order]
        source_t = t_source[source_pos]
        source_rate = rate[source_pos]
        prefix_sum = np.concatenate(([0.0], np.cumsum(source_rate)))
        prefix_num = np.zeros(len(source_rate) + 1, dtype=float)
        prefix_den = np.zeros(len(source_rate) + 1, dtype=float)
        for i, value in enumerate(source_rate):
            prefix_num[i + 1] = value + decay * prefix_num[i]
            prefix_den[i + 1] = 1.0 + decay * prefix_den[i]
        cutoff = np.searchsorted(source_t, t_target[position], side="left")
        local_count = cutoff.astype(np.int64)
        count[position] = local_count
        usable = local_count >= HISTORY_MIN_SAMPLES
        safe_count = np.maximum(local_count, 1)
        mean = prefix_sum[cutoff] / safe_count
        hist[position] = np.where(usable, mean / 100.0, DEFAULT_INSTITUTION_RATE)
        local_ewm = prefix_num[cutoff] / np.maximum(prefix_den[cutoff], 1e-12)
        ewm[position] = np.where(usable, local_ewm / 100.0, DEFAULT_INSTITUTION_RATE)
    return hist, count, ewm


def _repeat_arrays(
    t_source: np.ndarray,
    t_target: np.ndarray,
    rate: np.ndarray,
    keys: list[str],
) -> dict[str, np.ndarray]:
    n = len(rate)
    out = {
        "is_repeat": np.zeros(n, dtype=float),
        "repeat_cnt": np.zeros(n, dtype=float),
        "repeat_hist_rate": np.full(n, DEFAULT_REPEAT_RATE, dtype=float),
        "repeat_prev_rate": np.full(n, DEFAULT_REPEAT_RATE, dtype=float),
        "repeat_hist_std": np.zeros(n, dtype=float),
        "repeat_days_since": np.full(n, NO_HISTORY_DAYS, dtype=float),
    }
    valid = np.isfinite(rate)
    key_series = pd.Series(keys)
    groups = pd.Series(np.arange(n)).groupby(key_series, sort=False).indices
    for key, index in groups.items():
        if not str(key):
            continue
        position = np.asarray(index, dtype=np.int64)
        local_valid = valid[position]
        if not local_valid.any():
            continue
        local_pos = position[local_valid]
        order = np.argsort(t_source[local_pos], kind="stable")
        source_pos = local_pos[order]
        source_t = t_source[source_pos]
        source_rate = rate[source_pos]
        prefix_sum = np.concatenate(([0.0], np.cumsum(source_rate)))
        prefix_sq = np.concatenate(([0.0], np.cumsum(source_rate * source_rate)))
        cutoff = np.searchsorted(source_t, t_target[position], side="left")
        local_count = cutoff.astype(np.int64)
        usable = local_count > 0
        safe_count = np.maximum(local_count, 1)
        mean = prefix_sum[cutoff] / safe_count
        variance = np.zeros(len(position), dtype=float)
        multi = local_count > 1
        if multi.any():
            k = local_count[multi].astype(float)
            sums = prefix_sum[cutoff[multi]]
            sumsq = prefix_sq[cutoff[multi]]
            variance[multi] = np.maximum((sumsq - sums * sums / k) / (k - 1.0), 0.0)
        std = np.sqrt(variance)
        prev_index = np.maximum(local_count - 1, 0)
        previous = source_rate[prev_index]
        days = np.full(len(position), NO_HISTORY_DAYS, dtype=float)
        if usable.any():
            selected = local_count[usable] - 1
            delta = t_target[position][usable] - source_t[selected]
            days[usable] = delta / np.timedelta64(1, "D")
        out["is_repeat"][position] = usable.astype(float)
        out["repeat_cnt"][position] = local_count.astype(float)
        out["repeat_hist_rate"][position] = np.where(usable, mean / 100.0, DEFAULT_REPEAT_RATE)
        out["repeat_prev_rate"][position] = np.where(usable, previous / 100.0, DEFAULT_REPEAT_RATE)
        out["repeat_hist_std"][position] = np.where(usable, std / 100.0, 0.0)
        out["repeat_days_since"][position] = days
    return out


def attach_announcement_history(df: pd.DataFrame) -> pd.DataFrame:
    """공고 게시 시각 이전 개찰 결과만으로 이력 특징을 다시 계산한다."""
    required = {
        "openg_dt",
        "bid_ntce_dt",
        "dminstt_nm",
        "bid_ntce_nm",
        "winning_rate",
    }
    missing = required - set(df.columns)
    if missing:
        raise ValueError(f"이력 계산에 필요한 열이 없습니다: {sorted(missing)}")
    t_source = pd.to_datetime(df["openg_dt"], errors="coerce").to_numpy(dtype="datetime64[ns]")
    t_target = pd.to_datetime(df["bid_ntce_dt"], errors="coerce").to_numpy(dtype="datetime64[ns]")
    rate = pd.to_numeric(df["winning_rate"], errors="coerce").to_numpy(dtype=float)
    rate = np.where((rate >= VALID_RATE_MIN) & (rate <= VALID_RATE_MAX), rate, np.nan)
    institution_keys = df["dminstt_nm"].fillna("").astype(str)
    hist, count, ewm = _institution_arrays(t_source, t_target, rate, institution_keys)
    repeat_keys = [
        repeat_key(institution, title)
        for institution, title in zip(df["dminstt_nm"], df["bid_ntce_nm"], strict=False)
    ]
    repeat = _repeat_arrays(t_source, t_target, rate, repeat_keys)
    out = df.copy()
    institution_values = {
        "inst_hist_rate": hist,
        "inst_sample_cnt": count,
        "inst_ewm_rate": ewm,
    }
    for column, values in {**institution_values, **repeat}.items():
        out[column] = values
    return out


def time_history_verdict(upper_bounds: dict[str, float | None]) -> str:
    """실험 2 기준: 모든 모델의 짝 차이 95% 상한이 0.005%p 이하인가."""
    if not upper_bounds:
        return "판정 불가"
    for value in upper_bounds.values():
        if value is None or not np.isfinite(value):
            return "판정 불가"
    if all(float(value) <= UPPER_BOUND_LIMIT for value in upper_bounds.values()):
        return "채택 권고"
    return "기각"


def _load_base_frame(features: list[str]) -> pd.DataFrame:
    columns = list(
        dict.fromkeys(
            [
                "bid_ntce_no",
                "openg_dt",
                "window",
                "winning_rate",
                "raw_lwlt",
                "lwlt_rate",
                "family",
                "any4",
                *features,
            ]
        )
    )
    frame = pd.read_parquet(FRAME_PATH, columns=columns)
    raw_columns = ["bid_ntce_no", "bid_ntce_dt", "bid_ntce_nm", "dminstt_nm"]
    raw = pd.read_parquet(DATASET_PATH, columns=raw_columns)
    if len(raw) != len(frame) or not np.array_equal(
        raw["bid_ntce_no"].astype(str).to_numpy(),
        frame["bid_ntce_no"].astype(str).to_numpy(),
    ):
        raise ValueError("특징 프레임과 원자료 정렬이 어긋납니다")
    for column in raw_columns[1:]:
        frame[column] = raw[column].to_numpy()
    levels = collect_category_levels(frame)
    return apply_categorical_dtypes(frame, levels)


def _load_or_compute_history(frame: pd.DataFrame, *, force: bool = False) -> pd.DataFrame:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    if HISTORY_CACHE.exists() and not force:
        cached = pd.read_parquet(HISTORY_CACHE)
        if len(cached) == len(frame) and np.array_equal(
            cached["bid_ntce_no"].astype(str).to_numpy(),
            frame["bid_ntce_no"].astype(str).to_numpy(),
        ):
            return cached
    started = time.perf_counter()
    context = frame[
        [
            "bid_ntce_no",
            "openg_dt",
            "bid_ntce_dt",
            "dminstt_nm",
            "bid_ntce_nm",
            "winning_rate",
        ]
    ].copy()
    computed = attach_announcement_history(context)
    saved = computed[["bid_ntce_no", "openg_dt", *HISTORY_COLUMNS]].reset_index(drop=True)
    saved.to_parquet(HISTORY_CACHE, index=False)
    print(f"공고 시각 이력 계산 {len(saved):,}행 {time.perf_counter() - started:.1f}초", flush=True)
    return saved


def _main_mask(frame: pd.DataFrame) -> np.ndarray:
    return (
        frame["window"].notna().to_numpy()
        & frame["any4"].astype(bool).to_numpy()
        & frame["family"].isin(AWARD_METHODS).to_numpy()
        & frame["raw_lwlt"].notna().to_numpy()
    )


def _window_eval_frame(
    frame: pd.DataFrame,
    history: pd.DataFrame,
    window: str,
) -> tuple[pd.DataFrame, np.ndarray]:
    start, end = WINDOW_BOUNDS[window]
    mask = (
        _main_mask(frame)
        & (frame["window"].astype(str) == window).to_numpy()
        & (frame["openg_dt"] >= start).to_numpy()
        & ((frame["openg_dt"] < end).to_numpy() if end is not None else True)
    )
    positions = np.flatnonzero(mask)
    part = frame.iloc[positions].copy()
    for column in HISTORY_COLUMNS:
        part[column] = history[column].to_numpy()[positions]
    return part.reset_index(drop=True), positions


def _predictions_path(window: str, history: str) -> Path:
    return PRED_DIR / f"w{window}_{history}.npz"


def _save_prediction(
    path: Path,
    part: pd.DataFrame,
    current: np.ndarray,
    new: np.ndarray,
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    np.savez(
        path,
        bid_ntce_no=part["bid_ntce_no"].astype(str).to_numpy(dtype=str),
        current=np.asarray(current, dtype=float),
        new=np.asarray(new, dtype=float),
    )


def _load_prediction(path: Path) -> dict[str, np.ndarray]:
    data = np.load(path)
    return {key: data[key] for key in ("bid_ntce_no", "current", "new")}


def _train_and_predict(
    frame: pd.DataFrame,
    train_mask: np.ndarray,
    eval_frame: pd.DataFrame,
    features: list[str],
    window: str,
    history: str,
    threads: int,
) -> tuple[np.ndarray, np.ndarray]:
    start, _ = WINDOW_BOUNDS[window]
    prefix_mask = (frame["openg_dt"] < start).to_numpy()
    current_train = frame.loc[prefix_mask]
    y_current = current_train["winning_rate"].to_numpy(dtype=float)
    current_model = fit_operational(current_train, y_current, features, SEED, threads)
    current_pred = apply_floor_rule(
        current_model.predict(eval_frame[features]),
        eval_frame["raw_lwlt"].to_numpy(dtype=float),
    )

    excess_mask = prefix_mask & frame["raw_lwlt"].notna().to_numpy()
    excess_train = frame.loc[excess_mask]
    excess = excess_train["winning_rate"].to_numpy(dtype=float) - excess_train["raw_lwlt"].to_numpy(
        dtype=float
    )
    y_log = np.log(prepare_positive_target(excess))
    log_model = fit_operational(excess_train, y_log, features, SEED, threads)
    new_pred = apply_log_excess_prediction(
        eval_frame["raw_lwlt"].to_numpy(dtype=float),
        log_model.predict(eval_frame[features]),
    )
    print(
        f"학습 완료 window={window} history={history} "
        f"train={len(current_train)} excess={len(excess_train)}",
        flush=True,
    )
    return current_pred, new_pred


def _fit_missing_history(
    frame: pd.DataFrame,
    history: pd.DataFrame,
    features: list[str],
    history_name: str,
    windows: tuple[str, ...],
    threads: int,
    force: bool,
) -> None:
    for window in windows:
        path = _predictions_path(window, history_name)
        if path.exists() and not force:
            continue
        part, _ = _window_eval_frame(frame, history, window)
        current, new = _train_and_predict(
            frame,
            np.ones(len(frame), dtype=bool),
            part,
            features,
            window,
            history_name,
            threads,
        )
        _save_prediction(path, part, current, new)


def _collect_errors(
    frame: pd.DataFrame,
    history: pd.DataFrame,
    windows: tuple[str, ...],
    history_name: str,
) -> dict[str, Any]:
    actual_parts: list[np.ndarray] = []
    notices: list[np.ndarray] = []
    window_parts: list[np.ndarray] = []
    predictions: dict[str, list[np.ndarray]] = {"current": [], "new": []}
    for window in windows:
        part, _ = _window_eval_frame(frame, history, window)
        path = _predictions_path(window, history_name)
        if not path.exists():
            raise FileNotFoundError(f"예측 캐시가 없습니다: {path}")
        data = _load_prediction(path)
        if not np.array_equal(part["bid_ntce_no"].astype(str).to_numpy(), data["bid_ntce_no"]):
            raise ValueError(f"예측 행 정렬이 어긋납니다: {path}")
        actual_parts.append(part["winning_rate"].to_numpy(dtype=float))
        notices.append(part["bid_ntce_no"].astype(str).to_numpy())
        window_parts.append(np.full(len(part), window, dtype=object))
        for key in ("current", "new"):
            predictions[key].append(data[key])
    actual = np.concatenate(actual_parts)
    notice_array = np.concatenate(notices)
    window_array = np.concatenate(window_parts)
    pred = {key: np.concatenate(values) for key, values in predictions.items()}
    errors = {key: np.abs(values - actual) for key, values in pred.items()}
    return {
        "actual": actual,
        "notices": notice_array,
        "windows": window_array,
        "errors": errors,
        "predictions": pred,
    }


def _combined_results(
    frame: pd.DataFrame,
    history: pd.DataFrame,
    windows: tuple[str, ...],
    rounds: int,
) -> dict[str, Any]:
    old = _collect_errors(frame, history, windows, "old")
    new = _collect_errors(frame, history, windows, "new")
    if not np.array_equal(old["notices"], new["notices"]):
        raise ValueError("기존/새 이력 예측 행 정렬이 어긋납니다")
    by_method: dict[str, Any] = {}
    for method in ("current", "new"):
        stats = paired_stats(
            old["errors"][method],
            new["errors"][method],
            old["notices"],
            rounds=rounds,
            seed=SEED,
        )
        by_method[method] = {
            "n": len(old["actual"]),
            "old_mae": float(old["errors"][method].mean()),
            "new_mae": float(new["errors"][method].mean()),
            "mean_diff": float(stats["평균차"]),
            "ci_low": float(stats["CI하한"]),
            "ci_upper": float(stats["CI상한"]),
            "t": float(stats["t"]),
        }
    per_window: list[dict[str, Any]] = []
    for window in windows:
        mask = old["windows"] == window
        for method in ("current", "new"):
            stats = paired_stats(
                old["errors"][method][mask],
                new["errors"][method][mask],
                old["notices"][mask],
                rounds=rounds,
                seed=SEED,
            )
            per_window.append(
                {
                    "window": window,
                    "method": method,
                    "n": int(mask.sum()),
                    "old_mae": float(old["errors"][method][mask].mean()),
                    "new_mae": float(new["errors"][method][mask].mean()),
                    "mean_diff": float(stats["평균차"]),
                    "ci_upper": float(stats["CI상한"]),
                }
            )
    verdict = time_history_verdict({method: by_method[method]["ci_upper"] for method in by_method})
    return {
        "windows": list(windows),
        "by_method": by_method,
        "per_window": per_window,
        "verdict": verdict,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="공고 게시 시각 기준 이력 특징 실험")
    parser.add_argument("--threads", type=int, default=4)
    parser.add_argument("--rounds", type=int, default=1000)
    parser.add_argument("--windows", default="A,B,C,D")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--force-history", action="store_true")
    args = parser.parse_args(argv)
    threads = max(1, min(args.threads, 4))
    windows = tuple(part.strip() for part in args.windows.split(",") if part.strip())
    for window in windows:
        if window not in WINDOW_ORDER:
            raise ValueError(f"알 수 없는 구간: {window}")

    features = training_features_for_category("Servc")
    frame = _load_base_frame(features)
    history = _load_or_compute_history(frame, force=args.force_history)
    _fit_missing_history(frame, history, features, "old", windows, threads, args.force)
    for column in HISTORY_COLUMNS:
        frame[column] = history[column].to_numpy()
    _fit_missing_history(frame, history, features, "new", windows, threads, args.force)
    result = _combined_results(frame, history, windows, args.rounds)
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    RESULT_PATH.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
