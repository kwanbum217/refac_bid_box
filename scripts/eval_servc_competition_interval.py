"""용역 경쟁 정도(참가업체 수) 조건 분위 구간 실험(실험 3).

새 모델과 같은 로그 양수 초과분 타깃에 0.1/0.5/0.9 분위 모델을 학습하고,
참가업체 수 조건이 없을 때(기준선), 공고 시점 이전 자료로 추정한 예상 참가업체
수가 있을 때(이력), 실제 참가업체 수를 넣었을 때(오라클)를 비교한다.

사용:
    nice -n 10 uv run python scripts/eval_servc_competition_interval.py
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import warnings
from pathlib import Path
from typing import Any, cast

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

warnings.filterwarnings("ignore")

import lightgbm as lgb  # noqa: E402

from scripts.eval_servc_core4_excess_target import (  # noqa: E402
    AWARD_METHODS,
    WINDOW_BOUNDS,
    WINDOW_ORDER,
)
from scripts.eval_servc_positive_excess import (  # noqa: E402
    paired_stats,
    prepare_positive_target,
)
from src.ml.conformal import QUANTILE_PARAM_OVERRIDES  # noqa: E402
from src.ml.features import apply_categorical_dtypes, collect_category_levels  # noqa: E402
from src.ml.trainer import (  # noqa: E402
    CATEGORICAL_FEATURES,
    DEFAULT_VALIDATION_SPLIT,
    LGB_BASE_PARAMS,
    training_features_for_category,
)

FRAME_PATH = ROOT / ".cache" / "exp" / "positive_excess" / "frame_step1_v1.parquet"
DATASET_PATH = ROOT / ".cache" / "exp" / "dataset_Servc.parquet"
CACHE_DIR = ROOT / ".cache" / "exp" / "win_outcome"
COUNTS_PATH = CACHE_DIR / "participant_counts.parquet"
FEATURE_PATH = CACHE_DIR / "participant_features.parquet"
PRED_DIR = CACHE_DIR / "exp3_preds"
RESULT_PATH = CACHE_DIR / "exp3_results.json"
QUANTILES = (0.1, 0.5, 0.9)
EXPECTED_FEATURES = (
    "prtcpt_expected_inst",
    "prtcpt_expected_clsfc",
    "prtcpt_expected_inst_mthd",
)
SEED = 42
SHRINK_WEIGHT = 10.0
IMPROVEMENT_MIN = 0.01
COVERAGE_MIN = 0.88
COVERAGE_MAX = 0.92


def pinball_loss(y: Any, prediction: Any, alpha: float) -> np.ndarray:
    error = np.asarray(y, dtype=float) - np.asarray(prediction, dtype=float)
    return np.maximum(alpha * error, (alpha - 1.0) * error)


def mean_pinball_loss(y: Any, predictions: dict[float, Any]) -> float:
    values = [pinball_loss(y, predictions[alpha], alpha).mean() for alpha in QUANTILES]
    return float(np.mean(values))


def log_excess_target(winning_rate: Any, lwlt: Any) -> np.ndarray:
    excess = np.asarray(winning_rate, dtype=float) - np.asarray(lwlt, dtype=float)
    return np.log(prepare_positive_target(excess))


def judge_competition_result(improvement: float, ci_upper: float, coverage: float) -> str:
    if (
        improvement >= IMPROVEMENT_MIN
        and ci_upper < 0.0
        and COVERAGE_MIN <= coverage <= COVERAGE_MAX
    ):
        return "성공"
    return "기각"


def _query(sql: str) -> pd.DataFrame:
    import subprocess  # nosec B404

    command = [
        sys.executable,
        str(ROOT / "scripts" / "db_readonly_query.py"),
        "--sql",
        sql,
        "--limit",
        "0",
        "--format",
        "json",
    ]
    completed = subprocess.run(  # nosec B603
        command,
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    if completed.returncode != 0:
        raise RuntimeError(completed.stderr.strip())
    payload = json.loads(completed.stdout)
    return pd.DataFrame(payload)


def _load_or_fetch_counts(force: bool = False) -> pd.DataFrame:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    if COUNTS_PATH.exists() and not force:
        cache = pd.read_parquet(COUNTS_PATH)
        cache["openg_dt"] = pd.to_datetime(cache["openg_dt"], errors="coerce")
        cache["prtcpt_cnum"] = pd.to_numeric(cache["prtcpt_cnum"], errors="coerce")
        return cache
    sql = """
        SELECT bid_ntce_no,
               MAX(openg_dt) AS openg_dt,
               MAX(prtcpt_cnum) AS prtcpt_cnum,
               MAX(dminstt_nm) AS dminstt_nm,
               MAX(bid_ntce_nm) AS bid_ntce_nm
        FROM bid_openg_results
        WHERE category = 'Servc'
          AND prtcpt_cnum > 0
          AND openg_dt >= '2023-01-01'
          AND openg_dt < '2026-12-23'
        GROUP BY bid_ntce_no
    """
    started = time.perf_counter()
    counts = _query(sql)
    counts["openg_dt"] = pd.to_datetime(counts["openg_dt"], errors="coerce")
    counts["prtcpt_cnum"] = pd.to_numeric(counts["prtcpt_cnum"], errors="coerce")
    counts.to_parquet(COUNTS_PATH, index=False)
    print(f"참가업체 수 조회 {len(counts):,}행 {time.perf_counter() - started:.1f}초", flush=True)
    return counts


def _load_base_frame(features: list[str]) -> pd.DataFrame:
    columns = list(
        dict.fromkeys(
            [
                "bid_ntce_no",
                "openg_dt",
                "window",
                "winning_rate",
                "raw_lwlt",
                "family",
                "any4",
                "mid_clsfc_nm",
                "cntrct_mthd_nm",
                *features,
            ]
        )
    )
    frame = pd.read_parquet(FRAME_PATH, columns=columns)
    raw_columns = [
        "bid_ntce_no",
        "bid_ntce_dt",
        "dminstt_nm",
        "mid_clsfc_nm",
        "cntrct_mthd_nm",
    ]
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


def _global_prior(
    source_t: np.ndarray,
    source_counts: np.ndarray,
    target_t: np.ndarray,
) -> np.ndarray:
    order = np.argsort(source_t, kind="stable")
    sorted_t = source_t[order]
    sorted_counts = source_counts[order]
    prefix = np.concatenate(([0.0], np.cumsum(sorted_counts)))
    cutoff = np.searchsorted(sorted_t, target_t, side="left")
    prior = np.full(len(target_t), np.nan, dtype=float)
    has = cutoff > 0
    prior[has] = prefix[cutoff[has]] / cutoff[has]
    return prior


def _expected_by_key(
    target_keys: pd.Series,
    target_t: np.ndarray,
    source_keys: pd.Series,
    source_t: np.ndarray,
    source_counts: np.ndarray,
    global_prior: np.ndarray,
) -> np.ndarray:
    n_target = len(target_keys)
    result = global_prior.copy()
    source_groups = (
        pd.Series(np.arange(len(source_keys)))
        .groupby(source_keys.fillna("").astype(str), sort=False)
        .indices
    )
    target_groups = (
        pd.Series(np.arange(n_target))
        .groupby(target_keys.fillna("").astype(str), sort=False)
        .indices
    )
    for key, source_index in source_groups.items():
        if not str(key) or str(key) not in target_groups:
            continue
        source_pos = np.asarray(source_index, dtype=np.int64)
        order = np.argsort(source_t[source_pos], kind="stable")
        source_pos = source_pos[order]
        local_t = source_t[source_pos]
        local_counts = source_counts[source_pos]
        prefix = np.concatenate(([0.0], np.cumsum(local_counts)))
        target_pos = np.asarray(target_groups[str(key)], dtype=np.int64)
        cutoff = np.searchsorted(local_t, target_t[target_pos], side="left")
        prior = global_prior[target_pos]
        valid = np.isfinite(prior)
        if valid.any():
            selected = target_pos[valid]
            sums = prefix[cutoff[valid]]
            result[selected] = (sums + prior[valid] * SHRINK_WEIGHT) / (
                cutoff[valid] + SHRINK_WEIGHT
            )
    return result


def _compute_participant_features(
    frame: pd.DataFrame,
    counts: pd.DataFrame,
    *,
    force: bool = False,
) -> pd.DataFrame:
    if FEATURE_PATH.exists() and not force:
        cached = pd.read_parquet(FEATURE_PATH)
        if len(cached) == len(frame) and np.array_equal(
            cached["bid_ntce_no"].astype(str).to_numpy(),
            frame["bid_ntce_no"].astype(str).to_numpy(),
        ):
            cached["openg_dt"] = pd.to_datetime(cached["openg_dt"], errors="coerce")
            return cached
    started = time.perf_counter()
    raw_map_columns = ["bid_ntce_no", "mid_clsfc_nm", "cntrct_mthd_nm", "dminstt_nm"]
    raw_map = pd.read_parquet(DATASET_PATH, columns=raw_map_columns)
    raw_map = raw_map.drop_duplicates("bid_ntce_no").reset_index(drop=True)
    source = counts.merge(raw_map, on="bid_ntce_no", how="left", suffixes=("", "_raw"))
    source["inst_key"] = source["dminstt_nm"].where(
        source["dminstt_nm"].notna(), source.get("dminstt_nm_raw")
    )
    source["clsfc_key"] = source["mid_clsfc_nm"]
    source["inst_mthd_key"] = (
        source["inst_key"].fillna("").astype(str)
        + "|"
        + source["cntrct_mthd_nm"].fillna("").astype(str)
    )
    source_t = source["openg_dt"].to_numpy(dtype="datetime64[ns]")
    source_counts = source["prtcpt_cnum"].to_numpy(dtype=float)
    target_t = pd.to_datetime(frame["bid_ntce_dt"], errors="coerce").to_numpy(
        dtype="datetime64[ns]"
    )
    global_prior = _global_prior(source_t, source_counts, target_t)
    inst_key = frame["dminstt_nm"].fillna("").astype(str)
    clsfc_key = frame["mid_clsfc_nm"].fillna("").astype(str)
    inst_mthd_key = inst_key + "|" + frame["cntrct_mthd_nm"].fillna("").astype(str)
    inst_expected = _expected_by_key(
        inst_key, target_t, source["inst_key"], source_t, source_counts, global_prior
    )
    clsfc_expected = _expected_by_key(
        clsfc_key, target_t, source["clsfc_key"], source_t, source_counts, global_prior
    )
    inst_mthd_expected = _expected_by_key(
        inst_mthd_key,
        target_t,
        source["inst_mthd_key"],
        source_t,
        source_counts,
        global_prior,
    )
    count_map = counts.set_index("bid_ntce_no")["prtcpt_cnum"]
    actual = frame["bid_ntce_no"].astype(str).map(count_map)
    out = pd.DataFrame(
        {
            "bid_ntce_no": frame["bid_ntce_no"].astype(str).to_numpy(),
            "openg_dt": frame["openg_dt"].to_numpy(),
            "prtcpt_expected_inst": inst_expected,
            "prtcpt_expected_clsfc": clsfc_expected,
            "prtcpt_expected_inst_mthd": inst_mthd_expected,
            "prtcpt_cnum": pd.to_numeric(actual, errors="coerce").to_numpy(dtype=float),
        }
    )
    FEATURE_PATH.parent.mkdir(parents=True, exist_ok=True)
    out.to_parquet(FEATURE_PATH, index=False)
    print(
        f"참가업체 수 이력 특징 계산 {len(out):,}행 {time.perf_counter() - started:.1f}초",
        flush=True,
    )
    return out


def _fit_quantile(
    train_frame: pd.DataFrame,
    y: np.ndarray,
    features: list[str],
    alpha: float,
    threads: int,
) -> lgb.LGBMRegressor:
    base_params: dict[str, Any] = {
        **LGB_BASE_PARAMS,
        **QUANTILE_PARAM_OVERRIDES,
        "objective": "quantile",
        "alpha": alpha,
        "random_state": SEED,
        "n_jobs": threads,
        "verbose": -1,
    }
    categorical = [column for column in CATEGORICAL_FEATURES if column in features]
    cut = int(len(train_frame) * (1.0 - DEFAULT_VALIDATION_SPLIT))
    best = int(base_params.get("n_estimators", 600))
    if 0 < cut < len(train_frame):
        probe = lgb.LGBMRegressor(**base_params)
        probe.fit(
            train_frame[features].iloc[:cut],
            y[:cut],
            eval_set=[(train_frame[features].iloc[cut:], y[cut:])],
            categorical_feature=categorical,
            callbacks=[lgb.early_stopping(10, verbose=False)],
        )
        best = int(getattr(probe, "best_iteration_", 0) or best)
    effective = cast(dict[str, Any], {**base_params, "n_estimators": best})
    model = lgb.LGBMRegressor(**effective)
    model.fit(train_frame[features], y, categorical_feature=categorical)
    return model


def _eval_frame_for_window(
    frame: pd.DataFrame,
    features: pd.DataFrame,
    window: str,
) -> tuple[pd.DataFrame, np.ndarray]:
    start, end = WINDOW_BOUNDS[window]
    mask = (
        frame["window"].notna().to_numpy()
        & frame["any4"].astype(bool).to_numpy()
        & frame["family"].isin(AWARD_METHODS).to_numpy()
        & frame["raw_lwlt"].notna().to_numpy()
        & (frame["window"].astype(str) == window).to_numpy()
        & (frame["openg_dt"] >= start).to_numpy()
        & ((frame["openg_dt"] < end).to_numpy() if end is not None else True)
    )
    positions = np.flatnonzero(mask)
    part = frame.iloc[positions].copy().reset_index(drop=True)
    for column in (*EXPECTED_FEATURES, "prtcpt_cnum"):
        part[column] = features[column].to_numpy()[positions]
    return part, positions


def _predictions_path(condition: str, window: str) -> Path:
    return PRED_DIR / condition / f"w{window}.npz"


def _load_condition_window(
    condition: str,
    window: str,
    part: pd.DataFrame,
) -> dict[str, np.ndarray] | None:
    path = _predictions_path(condition, window)
    if not path.exists():
        return None
    data = np.load(path)
    notices = data["bid_ntce_no"].astype(str)
    if not np.array_equal(part["bid_ntce_no"].astype(str).to_numpy(), notices):
        return None
    return {key: data[key] for key in data.files}


def _fit_condition(
    frame: pd.DataFrame,
    features_table: pd.DataFrame,
    features: list[str],
    condition: str,
    windows: tuple[str, ...],
    threads: int,
    force: bool,
) -> dict[str, dict[str, np.ndarray]]:
    condition_features = list(features)
    if condition == "history":
        condition_features.extend(EXPECTED_FEATURES)
    elif condition == "oracle":
        condition_features.append("prtcpt_cnum")
    elif condition != "baseline":
        raise ValueError(f"알 수 없는 조건: {condition}")
    frame_with_condition = frame
    outputs: dict[str, dict[str, np.ndarray]] = {}
    for window in windows:
        part, _ = _eval_frame_for_window(frame, features_table, window)
        cached = None if force else _load_condition_window(condition, window, part)
        if cached is not None:
            outputs[window] = cached
            continue
        start, _ = WINDOW_BOUNDS[window]
        prefix_mask = (frame_with_condition["openg_dt"] < start).to_numpy() & frame_with_condition[
            "raw_lwlt"
        ].notna().to_numpy()
        train_frame = frame_with_condition.loc[prefix_mask]
        y_log = log_excess_target(
            train_frame["winning_rate"].to_numpy(dtype=float),
            train_frame["raw_lwlt"].to_numpy(dtype=float),
        )
        quantile_preds: dict[float, np.ndarray] = {}
        for alpha in QUANTILES:
            model = _fit_quantile(train_frame, y_log, condition_features, alpha, threads)
            quantile_preds[alpha] = np.asarray(model.predict(part[condition_features]), dtype=float)
        payload: dict[str, np.ndarray] = {
            "bid_ntce_no": part["bid_ntce_no"].astype(str).to_numpy(dtype=str),
            "winning_rate": part["winning_rate"].to_numpy(dtype=float),
            "raw_lwlt": part["raw_lwlt"].to_numpy(dtype=float),
            "y_log": log_excess_target(
                part["winning_rate"].to_numpy(dtype=float),
                part["raw_lwlt"].to_numpy(dtype=float),
            ),
        }
        for alpha in QUANTILES:
            payload[f"q{int(alpha * 100):02d}"] = quantile_preds[alpha]
        path = _predictions_path(condition, window)
        path.parent.mkdir(parents=True, exist_ok=True)
        np.savez(path, **payload)
        print(
            f"분위 학습 완료 condition={condition} window={window} train={len(train_frame)}",
            flush=True,
        )
        outputs[window] = payload
    return outputs


def _summarize_condition(
    outputs: dict[str, dict[str, np.ndarray]],
    windows: tuple[str, ...],
    baseline: dict[str, dict[str, np.ndarray]] | None = None,
    rounds: int = 1000,
) -> dict[str, Any]:
    y_parts: list[np.ndarray] = []
    rate_parts: list[np.ndarray] = []
    lwlt_parts: list[np.ndarray] = []
    notice_parts: list[np.ndarray] = []
    loss_parts: list[np.ndarray] = []
    base_loss_parts: list[np.ndarray] = []
    covered_parts: list[np.ndarray] = []
    for window in windows:
        data = outputs[window]
        y = data["y_log"]
        y_parts.append(y)
        rate_parts.append(data["winning_rate"])
        lwlt_parts.append(data["raw_lwlt"])
        notice_parts.append(data["bid_ntce_no"].astype(str))
        per_quantile = []
        for alpha in QUANTILES:
            per_quantile.append(pinball_loss(y, data[f"q{int(alpha * 100):02d}"], alpha))
        loss = np.mean(per_quantile, axis=0)
        loss_parts.append(loss)
        lo = data["raw_lwlt"] + np.exp(data["q10"])
        hi = data["raw_lwlt"] + np.exp(data["q90"])
        covered_parts.append((data["winning_rate"] >= lo) & (data["winning_rate"] <= hi))
        if baseline is not None:
            base_data = baseline[window]
            base_per_quantile = [
                pinball_loss(base_data["y_log"], base_data[f"q{int(alpha * 100):02d}"], alpha)
                for alpha in QUANTILES
            ]
            base_loss_parts.append(np.mean(base_per_quantile, axis=0))
    loss_all = np.concatenate(loss_parts)
    covered_all = np.concatenate(covered_parts)
    summary = {
        "n": len(loss_all),
        "mean_loss": float(loss_all.mean()),
        "coverage": float(covered_all.mean()),
        "per_quantile_loss": {},
    }
    y_all = np.concatenate(y_parts)
    for alpha in QUANTILES:
        key = f"q{int(alpha * 100):02d}"
        losses = []
        for window in windows:
            data = outputs[window]
            losses.append(pinball_loss(data["y_log"], data[key], alpha))
        summary["per_quantile_loss"][str(alpha)] = float(np.concatenate(losses).mean())
    summary["y_mean"] = float(y_all.mean())
    if baseline is not None:
        base_loss = np.concatenate(base_loss_parts)
        notices = np.concatenate(notice_parts)
        stats = paired_stats(base_loss, loss_all, notices, rounds=rounds, seed=SEED)
        summary.update(
            {
                "baseline_mean_loss": float(base_loss.mean()),
                "improvement": float(1.0 - loss_all.mean() / base_loss.mean()),
                "mean_diff": float(stats["평균차"]),
                "ci_low": float(stats["CI하한"]),
                "ci_upper": float(stats["CI상한"]),
                "t": float(stats["t"]),
            }
        )
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="참가업체 수 조건 분위 구간 실험")
    parser.add_argument("--threads", type=int, default=4)
    parser.add_argument("--rounds", type=int, default=1000)
    parser.add_argument("--windows", default="A,B,C,D")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--force-counts", action="store_true")
    args = parser.parse_args(argv)
    threads = max(1, min(args.threads, 4))
    windows = tuple(part.strip() for part in args.windows.split(",") if part.strip())
    for window in windows:
        if window not in WINDOW_ORDER:
            raise ValueError(f"알 수 없는 구간: {window}")

    features = training_features_for_category("Servc")
    frame = _load_base_frame(features)
    counts = _load_or_fetch_counts(force=args.force_counts)
    features_table = _compute_participant_features(frame, counts)
    for column in (*EXPECTED_FEATURES, "prtcpt_cnum"):
        frame[column] = features_table[column].to_numpy()

    baseline_outputs = _fit_condition(
        frame, features_table, features, "baseline", windows, threads, args.force
    )
    oracle_outputs = _fit_condition(
        frame, features_table, features, "oracle", windows, threads, args.force
    )
    baseline_summary = _summarize_condition(baseline_outputs, windows, rounds=args.rounds)
    oracle_summary = _summarize_condition(
        oracle_outputs, windows, baseline=baseline_outputs, rounds=args.rounds
    )
    result: dict[str, Any] = {
        "windows": list(windows),
        "baseline": baseline_summary,
        "oracle": oracle_summary,
        "actual_count_missing": int(
            frame.loc[
                frame["window"].notna().to_numpy()
                & frame["any4"].astype(bool).to_numpy()
                & frame["family"].isin(AWARD_METHODS).to_numpy()
                & frame["raw_lwlt"].notna().to_numpy(),
                "prtcpt_cnum",
            ]
            .isna()
            .sum()
        ),
    }
    if oracle_summary["improvement"] < IMPROVEMENT_MIN:
        result["history"] = None
        result["verdict"] = "기각"
        result["reason"] = "오라클 평균 분위 손실 개선이 1% 미만이어서 중단"
    else:
        history_outputs = _fit_condition(
            frame, features_table, features, "history", windows, threads, args.force
        )
        history_summary = _summarize_condition(
            history_outputs, baseline=baseline_outputs, windows=windows, rounds=args.rounds
        )
        result["history"] = history_summary
        result["verdict"] = judge_competition_result(
            history_summary["improvement"],
            history_summary["ci_upper"],
            history_summary["coverage"],
        )
        result["reason"] = "사전 판정 기준 적용"
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    RESULT_PATH.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
