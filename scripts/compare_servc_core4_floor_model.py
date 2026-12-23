"""4개 업종·하한율 보유 용역 공고 하한율 초과분 모델 운영 경로 비교.

실제 predict_price_api 경로를 플래그 끔(현재 방식)과 켬(새 방식)으로 호출해
같은 공고를 짝지어 비교하고 판정합니다.

- 비교 대상: 서빙 모델 학습 종료 시각 이후 개찰 공고
- 임시 모델 루트: 작업 트리 아래 .cache/exp/core4_floor_model/temp_model_root
- 서빙 모델은 주 저장소의 것을 읽기 전용으로 복사해 쓴다
- 운영 Redis 캐시에는 쓰지 않는다(쿼터 제한기 비활성화)
"""

from __future__ import annotations

import argparse
import json
import math
import shutil
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

DEFAULT_OUTPUT_ROOT = PROJECT_ROOT / ".cache" / "exp" / "core4_floor_model"
DEFAULT_CANDIDATE_SLOT = DEFAULT_OUTPUT_ROOT / "comparison" / "servc_core4_floor_v1"
DEFAULT_OUTPUT = DEFAULT_OUTPUT_ROOT / "interval_20261223" / "comparison_result.json"
DEFAULT_RECORDS_OUTPUT = DEFAULT_OUTPUT_ROOT / "interval_20261223" / "comparison_records.jsonl"
DEFAULT_PREVIOUS_RECORDS = DEFAULT_OUTPUT_ROOT / "comparison_records.jsonl"
SERVING_MODEL_ID = "servc_institution_v1"
CANDIDATE_MODEL_ID = "servc_core4_floor_v1"
BOOTSTRAP_SAMPLES = 5000
BOOTSTRAP_SEED = 42
HIT_TOLERANCE_PP = 0.5
COVERAGE_MIN = 0.88
WIDTH_RATIO_MAX = 1.05
ABS_ERROR_CI_UPPER_MAX = 0.005
HIT_DIFF_CI_LOWER_MIN = -1.0
MIN_PAIR_SAMPLE = 30


def _main_repo_root() -> Path:
    git_entry = PROJECT_ROOT / ".git"
    if git_entry.is_file():
        text = git_entry.read_text(encoding="utf-8").strip()
        if text.startswith("gitdir:"):
            gitdir = Path(text.split(":", 1)[1].strip())
            if len(gitdir.parents) >= 3 and gitdir.parent.name == "worktrees":
                return gitdir.parents[2]
            if gitdir.name == ".git":
                return gitdir.parent
    return PROJECT_ROOT


def _serving_training_end_utc() -> datetime:
    live_file = PROJECT_ROOT / "data" / "model_files" / SERVING_MODEL_ID / "LIVE"
    version = live_file.read_text(encoding="utf-8").strip()
    parts = version.split("_")
    return datetime.strptime(f"{parts[1]}_{parts[2]}", "%Y%m%d_%H%M%S")


def _serving_since_kst() -> datetime:
    from src.app.core.timeutil import kst_now

    return kst_now(_serving_training_end_utc())


def _stage_temp_model_root(candidate_slot: Path) -> Path:
    main_root = _main_repo_root()
    serving_slot = main_root / "data" / "model_files" / SERVING_MODEL_ID
    if not (serving_slot / "LIVE").is_file():
        raise FileNotFoundError(f"주 저장소 서빙 모델 슬롯이 없습니다: {serving_slot}")
    if not (candidate_slot / "LIVE").is_file():
        raise FileNotFoundError(f"후보 모델 슬롯이 없습니다: {candidate_slot}")

    temp_root = DEFAULT_OUTPUT_ROOT / "temp_model_root"
    if temp_root.exists():
        shutil.rmtree(temp_root)
    temp_root.mkdir(parents=True, exist_ok=True)
    shutil.copytree(serving_slot, temp_root / SERVING_MODEL_ID)
    shutil.copytree(candidate_slot, temp_root / CANDIDATE_MODEL_ID)
    return temp_root


def _predict_request() -> Any:
    from starlette.requests import Request

    return Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/api/v1/predictions/predict-price",
            "headers": [],
        }
    )


def _call_predict_price_api(
    session: Any,
    bid_id: int,
    overrides: dict[str, Any] | None,
    *,
    flag: bool,
) -> dict[str, Any]:
    from src.app.api.v1 import predictions as predictions_module
    from src.app.core import config as app_config
    from src.app.schemas.predictions import PredictPriceRequest

    module: Any = predictions_module
    original_build = module.build_feature_dict
    original_quota = module.enforce_anonymous_api_quota

    def _injected_build(request_data: dict[str, Any], session_arg: Any = None) -> dict[str, Any]:
        payload = {**request_data, **(overrides or {})}
        return original_build(payload, session_arg)

    module.build_feature_dict = _injected_build
    module.enforce_anonymous_api_quota = lambda request, user: None
    app_config.ML_CORE4_FLOOR_MODEL_ENABLED = flag
    try:
        response = module.predict_price_api(
            PredictPriceRequest(bid_id=int(bid_id), user_price="0"),
            _predict_request(),
            db=session,
        )
    except Exception as exc:
        detail = getattr(exc, "detail", None)
        error_code = type(exc).__name__
        if isinstance(detail, dict) and detail.get("code"):
            error_code = str(detail["code"])
        elif isinstance(detail, str):
            error_code = "http_error"
        return {
            "error": f"{type(exc).__name__}: {exc}",
            "error_code": error_code,
        }
    finally:
        module.build_feature_dict = original_build
        module.enforce_anonymous_api_quota = original_quota
        app_config.ML_CORE4_FLOOR_MODEL_ENABLED = False
    return response.model_dump(mode="json")


def _bootstrap_ci(values: np.ndarray, *, statistic: str = "mean") -> tuple[float, float]:
    if len(values) == 0:
        return float("nan"), float("nan")
    rng = np.random.default_rng(BOOTSTRAP_SEED)
    indices = rng.integers(0, len(values), size=(BOOTSTRAP_SAMPLES, len(values)))
    if statistic == "mean":
        samples = values[indices].mean(axis=1)
    else:
        raise ValueError(f"지원하지 않는 통계량입니다: {statistic}")
    return float(np.quantile(samples, 0.025)), float(np.quantile(samples, 0.975))


def _is_target(sample: dict[str, Any], session: Any) -> bool:
    from src.ml.floor_excess_model import core4_floor_applicable

    raw = sample.get("raw_data") or {}
    return core4_floor_applicable(
        category="Servc",
        raw_data=raw,
        db=session,
        bid_ntce_no=raw.get("bidNtceNo"),
        bid_ntce_ord=raw.get("bidNtceOrd"),
    )


def _floor_rate(sample: dict[str, Any]) -> float | None:
    from src.app.services.prediction_applicability import lowest_bid_floor_terms

    _code, rate = lowest_bid_floor_terms(dict(sample.get("raw_data") or {}))
    return float(rate) if rate is not None else None


def _evaluate(session: Any, non_target_limit: int) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    from src.ml.auto_promotion import (
        collect_recent_won_bids,
        resolve_asof_overrides,
    )

    since = _serving_since_kst()
    collected = collect_recent_won_bids(session, since=since, limit=100000)
    print(f"수집 공고 {len(collected):,}건 (since {since.isoformat()})", flush=True)

    target_samples: list[dict[str, Any]] = []
    non_target_samples: list[dict[str, Any]] = []
    for sample in collected:
        if _is_target(sample, session):
            target_samples.append(sample)
        elif len(non_target_samples) < non_target_limit:
            non_target_samples.append(sample)
    evaluated = target_samples + non_target_samples
    print(
        f"대상 {len(target_samples):,}건 / 비대상 표본 {len(non_target_samples):,}건",
        flush=True,
    )

    overrides_by_bid, excluded, reason_counts = resolve_asof_overrides(
        session, evaluated, category_code="Servc"
    )
    print(
        f"as-of override {len(overrides_by_bid):,}건 / 제외 {len(excluded):,}건 "
        f"사유 {reason_counts}",
        flush=True,
    )
    excluded_ids = {int(item["bid_id"]) for item in excluded}

    target_set = {int(sample["bid_id"]) for sample in target_samples}
    records: list[dict[str, Any]] = []
    missing_by_reason: dict[str, int] = dict(reason_counts)
    non_target_compared = 0
    non_target_identical = 0
    api_error_count = 0

    for index, sample in enumerate(evaluated, start=1):
        bid_id = int(sample["bid_id"])
        is_target = bid_id in target_set
        if bid_id in excluded_ids:
            missing_by_reason["asof_excluded"] = missing_by_reason.get("asof_excluded", 0) + 1
            continue
        overrides = overrides_by_bid.get(bid_id)
        base = _call_predict_price_api(session, bid_id, overrides, flag=False)
        new = _call_predict_price_api(session, bid_id, overrides, flag=True)
        if not is_target:
            non_target_compared += 1
            if base == new:
                non_target_identical += 1
            continue
        if "error" in base or "error" in new:
            api_error_count += 1
            for label, response in (("base", base), ("new", new)):
                if "error" in response:
                    code = str(response.get("error_code") or "api_error")
                    key = f"api_error:{code}" if label == "new" else f"base_error:{code}"
                    missing_by_reason[key] = missing_by_reason.get(key, 0) + 1
            continue
        if base.get("prediction_rate") is None or new.get("prediction_rate") is None:
            missing_by_reason["missing_prediction"] = (
                missing_by_reason.get("missing_prediction", 0) + 1
            )
            continue
        records.append(
            {
                "bid_id": bid_id,
                "actual": float(sample["actual_rate"]),
                "floor_rate": _floor_rate(sample),
                "base": base,
                "new": new,
            }
        )
        if index % 200 == 0:
            print(
                f"  진행 {index}/{len(evaluated)} 대상쌍 {len(records)} 비대상 {non_target_compared}",
                flush=True,
            )

    summary = _summarize(
        records=records,
        target_count=len(target_samples),
        non_target_compared=non_target_compared,
        non_target_identical=non_target_identical,
        missing_by_reason=missing_by_reason,
        api_error_count=api_error_count,
        evaluated_count=len(evaluated),
    )
    return summary, records


def _summarize(
    *,
    records: list[dict[str, Any]],
    target_count: int,
    non_target_compared: int,
    non_target_identical: int,
    missing_by_reason: dict[str, int],
    api_error_count: int,
    evaluated_count: int,
) -> dict[str, Any]:
    n = len(records)
    if n == 0:
        raise RuntimeError("짝지은 대상 표본이 없습니다.")

    actual = np.array([row["actual"] for row in records], dtype=float)
    base_pred = np.array([row["base"]["prediction_rate"] for row in records], dtype=float)
    new_pred = np.array([row["new"]["prediction_rate"] for row in records], dtype=float)
    base_err = np.abs(base_pred - actual)
    new_err = np.abs(new_pred - actual)
    diff_err = new_err - base_err
    mean_diff = float(np.mean(diff_err))
    ci_low, ci_high = _bootstrap_ci(diff_err)

    base_hit = np.abs(base_pred - actual) <= HIT_TOLERANCE_PP
    new_hit = np.abs(new_pred - actual) <= HIT_TOLERANCE_PP
    diff_hit = new_hit.astype(float) - base_hit.astype(float)
    hit_ci_low, hit_ci_high = _bootstrap_ci(diff_hit)
    hit_diff_pp = float(np.mean(diff_hit) * 100.0)

    base_low = np.array([row["base"].get("rate_low") or np.nan for row in records], dtype=float)
    base_high = np.array([row["base"].get("rate_high") or np.nan for row in records], dtype=float)
    new_low = np.array([row["new"].get("rate_low") or np.nan for row in records], dtype=float)
    new_high = np.array([row["new"].get("rate_high") or np.nan for row in records], dtype=float)
    base_width = base_high - base_low
    new_width = new_high - new_low
    base_coverage = float(np.mean((base_low <= actual) & (actual <= base_high)))
    new_coverage = float(np.mean((new_low <= actual) & (actual <= new_high)))
    base_mean_width = float(np.nanmean(base_width))
    new_mean_width = float(np.nanmean(new_width))
    width_ratio = new_mean_width / base_mean_width if base_mean_width else float("nan")

    below_floor_point = 0
    below_floor_low = 0
    floor_applied_count = 0
    point_outside_interval = 0
    new_model_used = 0
    fallback_count = 0
    floor_lower_equal_count = 0
    floor_lower_mismatch_count = 0
    floor_applied_rounding_only_count = 0
    boundary_rounding_cases = 0
    for row in records:
        floor = row["floor_rate"]
        response = row["new"]
        if response.get("model_id") == CANDIDATE_MODEL_ID:
            new_model_used += 1
        if response.get("fallback_used"):
            fallback_count += 1
        if response.get("floor_applied"):
            floor_applied_count += 1
            if (
                response.get("floor_notice") is None
                and floor is not None
                and response.get("rate_low") is not None
                and abs(float(response["rate_low"]) - float(floor)) <= 1e-9
            ):
                floor_applied_rounding_only_count += 1
        if floor is not None:
            raw_pred = response.get("raw_prediction_rate")
            if raw_pred is not None and float(raw_pred) < float(floor) - 1e-9:
                below_floor_point += 1
            rate_low = response.get("rate_low")
            if rate_low is not None and float(rate_low) < float(floor) - 1e-9:
                below_floor_low += 1
            if rate_low is not None:
                if abs(float(rate_low) - float(floor)) <= 1e-9:
                    floor_lower_equal_count += 1
                else:
                    floor_lower_mismatch_count += 1
        rate_low = response.get("rate_low")
        rate_high = response.get("rate_high")
        if rate_low is not None and rate_high is not None:
            pred = float(response["prediction_rate"])
            if pred < float(rate_low) - 1e-9 or pred > float(rate_high) + 1e-9:
                point_outside_interval += 1
            actual_value = float(row["actual"])
            if (
                abs(actual_value - float(rate_low)) <= 5e-5
                or abs(actual_value - float(rate_high)) <= 5e-5
            ):
                boundary_rounding_cases += 1

    insufficient = n < MIN_PAIR_SAMPLE
    # 사전 고정 기준 1 은 "보정 전 점 예측과 예측 범위 아래 끝이 하한율 미만 0건" 이다.
    # 하한율과 같은 구간 하단 가격을 원 단위로 올림 맞춘 안전망 발동은 건수만 따로 기록한다.
    criterion_1 = below_floor_point == 0 and below_floor_low == 0
    criterion_2 = (
        "판정 불가" if insufficient else bool(mean_diff < 0 and ci_high <= ABS_ERROR_CI_UPPER_MAX)
    )
    criterion_3 = "판정 불가" if insufficient else bool(hit_ci_low * 100.0 >= HIT_DIFF_CI_LOWER_MIN)
    criterion_4 = bool(
        new_coverage >= COVERAGE_MIN
        and math.isfinite(width_ratio)
        and width_ratio <= WIDTH_RATIO_MAX
    )
    criterion_5 = bool(non_target_compared >= 500 and non_target_identical == non_target_compared)
    passed = bool(
        criterion_1 and criterion_2 is True and criterion_3 is True and criterion_4 and criterion_5
    )
    return {
        "target_count": target_count,
        "evaluated_count": evaluated_count,
        "paired_target_count": n,
        "missing_by_reason": missing_by_reason,
        "api_error_count": api_error_count,
        "non_target_compared": non_target_compared,
        "non_target_identical": non_target_identical,
        "new_model_used": new_model_used,
        "fallback_count": fallback_count,
        "metrics": {
            "base_mae_pp": round(float(np.mean(base_err)), 6),
            "new_mae_pp": round(float(np.mean(new_err)), 6),
            "paired_mae_diff_pp": round(mean_diff, 6),
            "paired_mae_diff_ci95": [round(ci_low, 6), round(ci_high, 6)],
            "base_hit_rate_pp": round(float(np.mean(base_hit) * 100.0), 4),
            "new_hit_rate_pp": round(float(np.mean(new_hit) * 100.0), 4),
            "hit_rate_diff_pp": round(hit_diff_pp, 4),
            "hit_rate_diff_ci95_pp": [
                round(hit_ci_low * 100.0, 4),
                round(hit_ci_high * 100.0, 4),
            ],
            "base_coverage": round(base_coverage, 6),
            "new_coverage": round(new_coverage, 6),
            "base_mean_width_pp": round(base_mean_width, 6),
            "new_mean_width_pp": round(new_mean_width, 6),
            "width_ratio": round(width_ratio, 6),
            "below_floor_point": below_floor_point,
            "below_floor_low": below_floor_low,
            "floor_applied_count": floor_applied_count,
            "floor_applied_rounding_only_count": floor_applied_rounding_only_count,
            "point_outside_interval": point_outside_interval,
            "floor_lower_equal_count": floor_lower_equal_count,
            "floor_lower_mismatch_count": floor_lower_mismatch_count,
            "boundary_rounding_cases": boundary_rounding_cases,
        },
        "criteria": {
            "criterion_1_below_floor_zero": criterion_1,
            "criterion_2_abs_error_improves": criterion_2,
            "criterion_3_hit_rate_ci": criterion_3,
            "criterion_4_interval": criterion_4,
            "criterion_5_non_target_identical": criterion_5,
        },
        "verdict": "pass" if passed else "fail",
    }


def _compare_previous_points(records: list[dict[str, Any]], previous_path: Path) -> dict[str, Any]:
    """앞 과업 비교 결과와 같은 공고의 점 예측 값이 완전히 같은지 확인합니다."""
    if not previous_path.is_file():
        return {"available": False, "path": str(previous_path), "compared": 0, "identical": 0}
    previous: dict[int, float] = {}
    with previous_path.open(encoding="utf-8") as handle:
        for line in handle:
            if not line.strip():
                continue
            row = json.loads(line)
            rate = (row.get("new") or {}).get("prediction_rate")
            if rate is not None:
                previous[int(row["bid_id"])] = float(rate)
    compared = 0
    identical = 0
    mismatches: list[dict[str, Any]] = []
    for row in records:
        bid_id = int(row["bid_id"])
        if bid_id not in previous:
            continue
        compared += 1
        current = float(row["new"]["prediction_rate"])
        if current == previous[bid_id]:
            identical += 1
        elif len(mismatches) < 10:
            mismatches.append({"bid_id": bid_id, "previous": previous[bid_id], "current": current})
    return {
        "available": True,
        "path": str(previous_path),
        "compared": compared,
        "identical": identical,
        "all_identical": compared > 0 and identical == compared,
        "mismatches": mismatches,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="하한율 초과분 모델 운영 경로 비교")
    parser.add_argument("--candidate-slot", default=str(DEFAULT_CANDIDATE_SLOT))
    parser.add_argument("--output", default=str(DEFAULT_OUTPUT))
    parser.add_argument("--records-output", default=str(DEFAULT_RECORDS_OUTPUT))
    parser.add_argument("--previous-records", default=str(DEFAULT_PREVIOUS_RECORDS))
    parser.add_argument("--non-target-limit", type=int, default=600)
    args = parser.parse_args()

    from src.app.core import config as app_config
    from src.app.core.db import SessionLocal
    from src.ml.auto_promotion import (
        ModelRegistry,
        _restore_registry_model_root,
        _set_registry_model_root,
    )

    candidate_slot = Path(args.candidate_slot)
    temp_root = _stage_temp_model_root(candidate_slot)
    session = SessionLocal()
    original_flag = app_config.ML_CORE4_FLOOR_MODEL_ENABLED
    original_root = _set_registry_model_root(temp_root)
    try:
        ModelRegistry.load_all_models(force=True)
        result, records = _evaluate(session, args.non_target_limit)
    finally:
        app_config.ML_CORE4_FLOOR_MODEL_ENABLED = original_flag
        _restore_registry_model_root(original_root)
        ModelRegistry.load_all_models(force=True)
        session.close()

    result["candidate_slot"] = str(candidate_slot)
    result["serving_since_kst"] = _serving_since_kst().isoformat()
    result["generated_at"] = datetime.now().isoformat()
    result["previous_point_check"] = _compare_previous_points(records, Path(args.previous_records))
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    records_path = Path(args.records_output)
    records_path.parent.mkdir(parents=True, exist_ok=True)
    with records_path.open("w", encoding="utf-8") as handle:
        for row in records:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["verdict"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())
