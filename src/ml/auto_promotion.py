"""재학습 후보 자동 승격·복구 엔진.

운영 경로에서 재학습 후보와 현재 서빙 모델을 같은 최근 낙찰 표본으로
쌍대 비교하고, 모든 기준을 통과하면 승격한 뒤 즉시 운영 경로 스모크
검사와 사후 악화 감시를 수행합니다.

이 모듈은 환경변수를 읽지 않습니다. 활성화 여부와 승격 실행 여부는
함수 인자로만 받습니다.
"""

from __future__ import annotations

import hashlib
import json
import math
import shutil
import subprocess  # nosec B404 - git rev-parse 만 shell 없이 실행합니다
import tempfile
from collections.abc import Callable, Iterable, Mapping
from contextlib import suppress
from contextvars import ContextVar
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from sqlalchemy import and_, select

from src.app.core.timeutil import kst_now, utcnow
from src.app.models.bids import BidAnnouncement, BidResult
from src.app.services.bid_queries import MODEL_INDUSTRY_GROUPS, license_match_clause
from src.app.services.method_reclass_store import lookup_method_reclassifications
from src.app.services.prediction_applicability import prediction_not_applicable
from src.ml import promotion
from src.ml.dataset import MAX_WINNING_RATE, MIN_WINNING_RATE
from src.ml.floor_excess_model import suppress_core4_floor_selection
from src.ml.model_integrity import write_manifest
from src.ml.model_registry import (
    DEFAULT_RATIO_MAX,
    DEFAULT_RATIO_MIN,
    ModelRegistry,
    resolve_serving_tree,
)
from src.ml.paired_evaluation import (
    PAIRED_COLUMNS,
    classify_pair,
    covered,
    decision_scope_frame,
    empty_paired_frame,
    evaluate_paired_samples,
    paired_raw_stats,
)

DEFAULT_MODEL_NAME = "servc_institution_v1"
DEFAULT_CATEGORY_CODE = "Servc"
ENGINE_NAME = "ml_auto_promote"

# 승격 판정 기준. 모두 만족해야 승격 후보가 된다.
MIN_EVAL_SAMPLES = 1000
MIN_INDUSTRY_SAMPLES = 100
PAIRED_T_THRESHOLD = 2.0
MAX_EVAL_SAMPLES = 5000
COLLECT_SAMPLE_SEED = 20261222
POST_PROMOTION_MIN_SAMPLES = 200
SMOKE_TEST_SAMPLES = 20
# 판정 전 API 오류·출처 제외 비율 상한. 넘으면 판정 불가입니다.
MAX_PRE_PROMOTION_EXCLUSION_RATIO = 0.01
# 승격 후 새 모델에서만 발생한 실패 비율 상한. 넘을 때만 되돌립니다.
MAX_POST_PROMOTION_UNIQUE_FAILURE_RATIO = 0.01
# 기준일(as-of) 기관 이력을 계산하지 못한 표본 비율 상한. 넘으면 판정 불가입니다.
MAX_ASOF_EXCLUSION_RATIO = 0.1


def _not_applicable_sample_reason(sample: Mapping[str, Any]) -> str | None:
    """운영 예측 API 와 같은 판정 함수로 예측 비적용 표본 사유를 돌려줍니다."""
    raw_data = sample.get("raw_data")
    if not isinstance(raw_data, Mapping):
        return None
    method_reclass = sample.get("method_reclass")
    notice = prediction_not_applicable(raw_data, method_reclass=method_reclass)
    if notice is None:
        return None
    return str(notice.code or "PREDICTION_NOT_APPLICABLE")


def _exclude_not_applicable_samples(
    samples: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], int, dict[str, int]]:
    kept: list[dict[str, Any]] = []
    reason_counts: dict[str, int] = {}
    for sample in samples:
        reason = _not_applicable_sample_reason(sample)
        if reason is None:
            kept.append(sample)
        else:
            reason_counts[reason] = reason_counts.get(reason, 0) + 1
    return kept, sum(reason_counts.values()), reason_counts


# 예측 낙찰률이 정상 범위인지 확인하는 경계 (%).
VALID_PREDICTION_RATE_MIN = DEFAULT_RATIO_MIN * 100.0
VALID_PREDICTION_RATE_MAX = DEFAULT_RATIO_MAX * 100.0

INDUSTRY_KEYS: tuple[str, ...] = tuple(key for key, _label, _codes in MODEL_INDUSTRY_GROUPS)
INDUSTRY_LABELS: dict[str, str] = {key: label for key, label, _codes in MODEL_INDUSTRY_GROUPS}
INDUSTRY_CODES_BY_KEY: dict[str, tuple[str, ...]] = {
    key: tuple(codes) for key, _label, codes in MODEL_INDUSTRY_GROUPS
}

ROLLED_BACK_RESULTS = frozenset({"rolled_back", "rollback_failed"})

PredictFn = Callable[[Any, int, str], dict[str, Any] | None]
CollectFn = Callable[..., list[dict[str, Any]]]
ReloadFn = Callable[[Path], None]
AsOfFn = Callable[..., dict[str, Any] | None]

# 현재 예측 호출에 주입할 as-of 기관 이력. 엔진은 단일 프로세스에서 순차 실행합니다.
_ACTIVE_ASOF_OVERRIDES: ContextVar[dict[str, Any] | None] = ContextVar(
    "ml_auto_promote_asof_overrides", default=None
)


def _read_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _parse_iso_utc(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, str) and value.strip():
        text = value.strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(text)
        except ValueError:
            return None
    else:
        return None
    if dt.tzinfo is not None:
        dt = dt.astimezone(UTC).replace(tzinfo=None)
    return dt


def _trained_at_from_version(version: str) -> datetime | None:
    parts = version.split("_")
    if len(parts) < 3 or parts[0] != "v":
        return None
    try:
        return datetime.strptime(f"{parts[1]}_{parts[2]}", "%Y%m%d_%H%M%S")
    except ValueError:
        return None


def _trained_at_from_metadata(metadata: dict[str, Any], version: str) -> datetime | None:
    parsed = _parse_iso_utc(metadata.get("trained_at"))
    if parsed is not None:
        return parsed
    return _trained_at_from_version(version)


def _serving_trained_at(
    model_name: str,
    serving_metadata: dict[str, Any],
    registry_root: Path,
) -> datetime | None:
    direct = _parse_iso_utc(serving_metadata.get("trained_at"))
    if direct is not None:
        return direct
    version = str(serving_metadata.get("version") or "")
    if version:
        registry_metadata = _read_json(registry_root / model_name / version / "metadata.json")
        if registry_metadata:
            trained = _trained_at_from_metadata(registry_metadata, version)
            if trained is not None:
                return trained
    parsed = _trained_at_from_version(version)
    if parsed is not None:
        return parsed
    return _parse_iso_utc(serving_metadata.get("promoted_at"))


def industry_key_tuple(value: Any) -> tuple[str, ...]:
    """표본의 업종 키 표현을 튜플로 정규화합니다."""
    if value is None:
        return ()
    if isinstance(value, str):
        normalized = value.replace("|", ",")
        return tuple(part.strip() for part in normalized.split(",") if part.strip())
    if isinstance(value, Iterable) and not isinstance(value, (bytes, dict)):
        return tuple(str(part).strip() for part in value if str(part).strip())
    return ()


def collect_recent_won_bids(
    session: Any,
    *,
    since: datetime,
    category_code: str = DEFAULT_CATEGORY_CODE,
    limit: int = MAX_EVAL_SAMPLES,
) -> list[dict[str, Any]]:
    """since(KST naive) 이후 개찰된 용역 낙찰 결과를 최신순으로 모읍니다.

    용역 전체를 모으고 업종 판별은 저장소의 기존 공급원(MODEL_INDUSTRY_GROUPS)과
    license_match_clause(EXISTS)를 그대로 재사용합니다. 상한을 넘으면 4개 업종
    표본은 모두 남기고 나머지를 고정 시드로 추립니다.
    """
    clauses: dict[str, Any] = {
        key: license_match_clause(
            codes,
            bid_ntce_no_column=BidResult.bid_ntce_no,
            bid_ntce_ord_column=BidResult.bid_ntce_ord,
        )
        for key, codes in INDUSTRY_CODES_BY_KEY.items()
    }
    statements: list[Any] = [
        BidAnnouncement.id,
        BidResult.sucsf_bid_rate,
        BidResult.rl_openg_dt,
        BidAnnouncement.openg_dt,
        BidAnnouncement.dminstt_nm,
    ]
    statements.extend(clause.label(f"industry_{key}") for key, clause in clauses.items())
    statements.extend(
        [
            BidAnnouncement.bid_ntce_no,
            BidAnnouncement.bid_ntce_ord,
            BidAnnouncement.category,
            BidAnnouncement.raw_data,
        ]
    )
    stmt = (
        select(*statements)
        .select_from(BidAnnouncement)
        .join(
            BidResult,
            and_(
                BidResult.bid_ntce_no == BidAnnouncement.bid_ntce_no,
                BidResult.bid_ntce_ord == BidAnnouncement.bid_ntce_ord,
                BidResult.category == BidAnnouncement.category,
            ),
        )
        .where(
            BidAnnouncement.category == category_code,
            BidResult.sucsf_bid_rate.isnot(None),
            BidResult.sucsf_bid_rate >= MIN_WINNING_RATE,
            BidResult.sucsf_bid_rate <= MAX_WINNING_RATE,
            BidResult.rl_openg_dt.isnot(None),
            BidResult.rl_openg_dt > since,
        )
        .order_by(BidResult.rl_openg_dt.desc(), BidAnnouncement.id.desc())
    )
    rows = session.execute(stmt).all()
    samples: list[dict[str, Any]] = []
    key_list = list(clauses)
    reclass_keys: dict[int, tuple[str, str, str]] = {}
    for row in rows:
        opened = row[2]
        reference_openg = row[3]
        sample: dict[str, Any] = {
            "bid_id": int(row[0]),
            "actual_rate": float(row[1]),
            "opened_at": opened.isoformat() if hasattr(opened, "isoformat") else str(opened),
            "openg_dt": (
                reference_openg.isoformat()
                if hasattr(reference_openg, "isoformat")
                else reference_openg
            ),
            "institution_name": str(row[4] or ""),
            "industry_keys": tuple(
                key for offset, key in enumerate(key_list) if bool(row[5 + offset])
            ),
        }
        if len(row) > 12:
            raw_data = row[12]
            sample["raw_data"] = dict(raw_data) if isinstance(raw_data, Mapping) else {}
            reclass_keys[len(samples)] = (str(row[9] or ""), str(row[10] or ""), str(row[11] or ""))
        samples.append(sample)
    if reclass_keys:
        try:
            reclass_map = lookup_method_reclassifications(session, reclass_keys.values())
        except Exception:
            reclass_map = {}
        for index, key in reclass_keys.items():
            verdict = reclass_map.get(key)
            samples[index]["method_reclass"] = getattr(verdict, "verdict", None)
    if len(samples) <= limit:
        return samples
    core = [sample for sample in samples if sample["industry_keys"]]
    remaining = max(limit - len(core), 0)
    if remaining <= 0:
        return core
    rest = [sample for sample in samples if not sample["industry_keys"]]
    if len(rest) <= remaining:
        return samples

    def _seed_order(sample: dict[str, Any]) -> str:
        token = f"{COLLECT_SAMPLE_SEED}:{int(sample['bid_id'])}".encode()
        return hashlib.sha256(token).hexdigest()

    rest_sorted = sorted(rest, key=_seed_order)
    chosen_ids = {int(sample["bid_id"]) for sample in rest_sorted[:remaining]}
    return [
        sample
        for sample in samples
        if sample["industry_keys"] or int(sample["bid_id"]) in chosen_ids
    ]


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


def active_asof_overrides() -> dict[str, Any] | None:
    """현재 예측 호출에 주입 중인 as-of 기관 이력 값을 돌려줍니다."""
    return _ACTIVE_ASOF_OVERRIDES.get()


def _call_predict_price_api(session: Any, bid_id: int, model_id: str) -> dict[str, Any] | None:
    from src.app.api.v1.predictions import predict_price_api
    from src.app.schemas.predictions import PredictPriceRequest

    try:
        with suppress_core4_floor_selection():
            response = predict_price_api(
                PredictPriceRequest(bid_id=int(bid_id), user_price="0", selected_model=model_id),
                _predict_request(),
                db=session,
            )
    except Exception:
        return None
    if response.prediction_rate is None:
        return None
    act_model_id = getattr(response, "model_id", None)
    req_model = getattr(response, "requested_model", None)
    fb_used = getattr(response, "fallback_used", None)
    missing_prov = (
        not isinstance(act_model_id, str)
        or not act_model_id.strip()
        or not isinstance(req_model, str)
        or not req_model.strip()
        or not isinstance(fb_used, bool)
    )
    return {
        "pred": float(response.prediction_rate),
        "model": response.model_name,
        "low": response.rate_low,
        "high": response.rate_high,
        "model_id": act_model_id.strip() if isinstance(act_model_id, str) else "",
        "requested_model": req_model.strip() if isinstance(req_model, str) else "",
        "fallback_used": bool(fb_used) if isinstance(fb_used, bool) else False,
        "missing_provenance": missing_prov,
    }


def _predict_with_feature_overrides(
    session: Any, bid_id: int, model_id: str, overrides: dict[str, Any]
) -> dict[str, Any] | None:
    """운영 예측 API 를 그대로 쓰되 기관 이력 특징에만 as-of 값을 주입합니다.

    build_default_feature_map 은 세 키(inst_hist_rate, inst_sample_cnt,
    inst_ewm_rate)가 모두 들어 있으면 집계 표 조회를 건너뜁니다.
    """
    from src.app.api.v1 import predictions as predictions_module

    module: Any = predictions_module
    original_build = module.build_feature_dict

    def _injected_build(request_data: dict[str, Any], session_arg: Any = None) -> dict[str, Any]:
        payload = {**request_data, **overrides}
        return original_build(payload, session_arg)

    module.build_feature_dict = _injected_build
    try:
        return _call_predict_price_api(session, bid_id, model_id)
    finally:
        module.build_feature_dict = original_build


def predict_one(session: Any, bid_id: int, model_id: str) -> dict[str, Any] | None:
    """운영 예측 API 를 실제 호출하는 기본 예측 함수입니다."""
    overrides = active_asof_overrides()
    if overrides:
        return _predict_with_feature_overrides(session, bid_id, model_id, overrides)
    return _call_predict_price_api(session, bid_id, model_id)


def build_paired_frame(
    samples: list[dict[str, Any]],
    *,
    predict_fn: PredictFn,
    session: Any,
    base_id: str,
    challenger_id: str,
    overrides_by_bid: dict[int, dict[str, Any]] | None = None,
    error_sink: dict[str, int] | None = None,
) -> tuple[pd.DataFrame, int, int]:
    """같은 표본에 두 모델을 운영 경로로 호출해 쌍대 프레임을 만듭니다."""
    records: list[dict[str, Any]] = []
    api_error_count = 0
    requested_pairs = len(samples)

    def _record_error(base_bad: bool, challenger_bad: bool) -> None:
        if error_sink is None:
            return
        if base_bad and challenger_bad:
            key = "shared"
        elif challenger_bad:
            key = "challenger_only"
        else:
            key = "base_only"
        error_sink[key] = error_sink.get(key, 0) + 1

    for sample in samples:
        bid_id = int(sample["bid_id"])
        actual = float(sample["actual_rate"])
        override = overrides_by_bid.get(bid_id) if overrides_by_bid else None
        token = _ACTIVE_ASOF_OVERRIDES.set(override)
        try:
            with suppress_core4_floor_selection():
                base_result = predict_fn(session, bid_id, base_id)
                challenger_result = predict_fn(session, bid_id, challenger_id)
        finally:
            _ACTIVE_ASOF_OVERRIDES.reset(token)
        if base_result is None or challenger_result is None:
            api_error_count += 1
            _record_error(base_result is None, challenger_result is None)
            continue
        base_pred = float(base_result["pred"])
        challenger_pred = float(challenger_result["pred"])
        base_bad = not math.isfinite(base_pred)
        challenger_bad = not math.isfinite(challenger_pred)
        if base_bad or challenger_bad:
            api_error_count += 1
            _record_error(base_bad, challenger_bad)
            continue
        records.append(
            {
                "bid_id": bid_id,
                "actual": actual,
                "base_err": abs(base_pred - actual),
                "chal_err": abs(challenger_pred - actual),
                "base_width": (
                    float(base_result["high"]) - float(base_result["low"])
                    if base_result.get("low") is not None and base_result.get("high") is not None
                    else float("nan")
                ),
                "chal_width": (
                    float(challenger_result["high"]) - float(challenger_result["low"])
                    if challenger_result.get("low") is not None
                    and challenger_result.get("high") is not None
                    else float("nan")
                ),
                "base_covered": covered(base_result, actual),
                "chal_covered": covered(challenger_result, actual),
                **classify_pair(base_result, challenger_result),
                "industry_keys": industry_key_tuple(
                    sample.get("industry_keys", sample.get("industry_key"))
                ),
            }
        )
    if records:
        frame = pd.DataFrame(records)
    else:
        frame = empty_paired_frame()
        frame["bid_id"] = pd.Series(dtype="int64")
        frame["industry_keys"] = pd.Series(dtype="object")
    return frame, api_error_count, requested_pairs


def _industry_mask(decision: pd.DataFrame, key: str) -> pd.Series:
    if "industry_keys" not in decision.columns or decision.empty:
        return pd.Series(False, index=decision.index)
    return decision["industry_keys"].map(lambda value: key in industry_key_tuple(value))


def _round_or_none(value: float, digits: int) -> float | None:
    if not math.isfinite(value):
        return None
    return round(value, digits)


def _json_safe(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def evaluate_promotion_gate(
    frame: pd.DataFrame,
    *,
    min_eval_samples: int = MIN_EVAL_SAMPLES,
    min_industry_samples: int = MIN_INDUSTRY_SAMPLES,
    t_threshold: float = PAIRED_T_THRESHOLD,
    api_error_count: int = 0,
    requested_pairs: int = 0,
    industry_keys: tuple[str, ...] = INDUSTRY_KEYS,
) -> dict[str, Any]:
    """표본과 쌍대 통계로 승격 가능 여부를 판정합니다.

    status 는 approved / rejected / held 중 하나입니다.
    held 는 표본 부족, 업종 표본 부족, 판정 불가(대체 모델·API 오류)이며
    판정 파일을 쓰지 않습니다. rejected 는 기준 미달입니다.
    """
    missing = sorted(set(PAIRED_COLUMNS) - set(frame.columns))
    if missing:
        raise ValueError(f"쌍대 평가 컬럼이 없습니다: {missing}")

    evaluation = evaluate_paired_samples(
        frame,
        requested_pairs=requested_pairs,
        api_error_count=api_error_count,
        max_exclusion_ratio=MAX_PRE_PROMOTION_EXCLUSION_RATIO,
    )
    decision = decision_scope_frame(frame)
    n_decision = len(decision)
    valid_pairs = int(evaluation["valid_pairs"])

    industry_report: dict[str, dict[str, Any]] = {}
    for key in industry_keys:
        subset = decision.loc[_industry_mask(decision, key)]
        n_industry = len(subset)
        base_mae = float(subset["base_err"].mean()) if n_industry else float("nan")
        candidate_mae = float(subset["chal_err"].mean()) if n_industry else float("nan")
        significantly_degraded = False
        if n_industry:
            key_diff, key_se, key_t = paired_raw_stats(
                (subset["chal_err"] - subset["base_err"]).to_numpy()
            )
            if math.isfinite(key_diff) and key_diff > 0:
                significantly_degraded = bool(
                    n_industry < 2 or key_se == 0 or abs(key_t) > t_threshold
                )
        industry_report[key] = {
            "label": INDUSTRY_LABELS.get(key, key),
            "n": n_industry,
            "base_mae": _round_or_none(base_mae, 5),
            "candidate_mae": _round_or_none(candidate_mae, 5),
            "degraded": bool(n_industry > 0 and candidate_mae > base_mae + 1e-12),
            "significantly_degraded": significantly_degraded,
            "used_for_decision": bool(n_industry >= min_industry_samples),
        }

    core_mask = pd.Series(False, index=decision.index)
    for key in industry_keys:
        core_mask = core_mask | _industry_mask(decision, key)
    core_subset = decision.loc[core_mask]
    n_core = len(core_subset)
    core_base_mae = float(core_subset["base_err"].mean()) if n_core else float("nan")
    core_candidate_mae = float(core_subset["chal_err"].mean()) if n_core else float("nan")
    combined_industry = {
        "n": n_core,
        "base_mae": _round_or_none(core_base_mae, 5),
        "candidate_mae": _round_or_none(core_candidate_mae, 5),
        "degraded": bool(n_core > 0 and core_candidate_mae > core_base_mae + 1e-12),
    }

    base_mae = float(decision["base_err"].mean()) if n_decision else float("nan")
    candidate_mae = float(decision["chal_err"].mean()) if n_decision else float("nan")
    if n_decision:
        mae_diff, _mae_se, mae_t = paired_raw_stats(
            (decision["chal_err"] - decision["base_err"]).to_numpy()
        )
        squared_diff, _squared_se, squared_t = paired_raw_stats(
            (decision["chal_err"] ** 2 - decision["base_err"] ** 2).to_numpy()
        )
    else:
        mae_diff = mae_t = squared_diff = squared_t = float("nan")

    metrics: dict[str, Any] = {
        "requested_pairs": int(evaluation["requested_pairs"]),
        "complete_pairs": int(evaluation["complete_pairs"]),
        "valid_pairs": valid_pairs,
        "decision_n": n_decision,
        "outside_count": int(evaluation["outside_count"]),
        "api_error_count": int(evaluation["api_error_count"]),
        "invalid_provenance_count": int(evaluation["invalid_provenance_count"]),
        "excluded_count": int(evaluation["excluded_count"]),
        "exclusion_ratio": _round_or_none(float(evaluation["exclusion_ratio"]), 6),
        "base_mae": _round_or_none(base_mae, 5),
        "candidate_mae": _round_or_none(candidate_mae, 5),
        "mae_diff": _round_or_none(mae_diff, 5),
        "mae_t": _round_or_none(mae_t, 4),
        "squared_error_diff": _round_or_none(squared_diff, 5),
        "squared_error_t": _round_or_none(squared_t, 4),
        "paired_verdict": evaluation["decision"]["verdict"],
        "reporting_verdict": evaluation["reporting"]["verdict"],
        "industry_counts": {key: int(value["n"]) for key, value in industry_report.items()},
        "combined_industry": combined_industry,
        "industries": industry_report,
    }

    hold_reasons: list[str] = []
    hold_codes: list[str] = []
    if evaluation["fail_closed"]:
        hold_codes.append("fail_closed")
        hold_reasons.append(str(evaluation["decision"]["verdict"]))
    if valid_pairs < min_eval_samples:
        hold_codes.append("insufficient_samples")
        hold_reasons.append(f"평가 표본 부족: {valid_pairs} < {min_eval_samples}")
    if n_core < min_industry_samples:
        hold_codes.append("industry_samples_insufficient:combined")
        hold_reasons.append(f"4개 업종 합산 표본 부족: {n_core} < {min_industry_samples}")
    if not hold_codes and n_decision < 2:
        hold_codes.append("decision_samples_insufficient")
        hold_reasons.append(f"판정 범위 표본 부족: {n_decision} < 2")
    if hold_codes:
        return {
            "status": "held",
            "reason_codes": hold_codes,
            "reasons": hold_reasons,
            "metrics": metrics,
        }

    reject_reasons: list[str] = []
    reject_codes: list[str] = []
    if not (math.isfinite(mae_diff) and mae_diff < 0 and abs(mae_t) > t_threshold):
        reject_codes.append("not_significantly_better")
        reject_reasons.append(
            f"전체 절대오차 유의 개선 없음: diff={mae_diff:.5f}, t={mae_t:.4f}, 기준 |t|>{t_threshold}"
        )
    if math.isfinite(squared_t) and abs(squared_t) > t_threshold and squared_diff > 0:
        reject_codes.append("squared_error_worse")
        reject_reasons.append(f"제곱오차 유의 악화: diff={squared_diff:.5f}, t={squared_t:.4f}")
    if bool(combined_industry["degraded"]):
        reject_codes.append("industry_degraded:combined")
        reject_reasons.append(
            "4개 업종 합산 절대오차 악화: "
            f"{combined_industry['base_mae']} -> {combined_industry['candidate_mae']}"
        )
    for key in industry_keys:
        if bool(industry_report[key]["used_for_decision"]) and bool(
            industry_report[key]["significantly_degraded"]
        ):
            reject_codes.append(f"industry_degraded:{key}")
            reject_reasons.append(
                f"업종 절대오차 유의 악화({key}): "
                f"{industry_report[key]['base_mae']} -> {industry_report[key]['candidate_mae']}"
            )
    if reject_codes:
        return {
            "status": "rejected",
            "reason_codes": reject_codes,
            "reasons": reject_reasons,
            "metrics": metrics,
        }
    return {
        "status": "approved",
        "reason_codes": [],
        "reasons": [],
        "metrics": metrics,
    }


def _artifact_checksum(model_dir: Path) -> str:
    try:
        return promotion.compute_artifact_checksum(model_dir)
    except (OSError, OverflowError):
        return ""


def _copy_artifact_pair(source: Path, dest: Path) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    for name in ("model.bin", "metadata.json"):
        src = source / name
        if src.exists():
            shutil.copy2(src, dest / name)


def _check_gate_with_verdict(
    candidate_metadata: dict[str, Any],
    *,
    model_name: str,
    candidate_version: str,
    champion_version: str,
    candidate_dir: Path,
    champion_dir: Path,
    verdict_payload: dict[str, Any],
) -> list[str]:
    """실제 레지스트리를 건드리지 않고 기존 승격 게이트를 검증합니다."""
    with tempfile.TemporaryDirectory(prefix="ml_auto_promote_gate_") as tmp:
        temp_registry = Path(tmp)
        temp_candidate = temp_registry / model_name / candidate_version
        _copy_artifact_pair(candidate_dir, temp_candidate)
        if champion_version:
            temp_champion = temp_registry / model_name / champion_version
            if champion_dir.is_dir():
                _copy_artifact_pair(champion_dir, temp_champion)
            else:
                temp_champion.mkdir(parents=True, exist_ok=True)
        (temp_candidate / "paired_verdict.json").write_text(
            json.dumps(verdict_payload, indent=2, ensure_ascii=False), encoding="utf-8"
        )
        return list(
            promotion.check_promotion_criteria(candidate_metadata, registry_dir=temp_registry)
        )


def _stage_serving_tree(source: Path, dest: Path) -> None:
    shutil.copytree(source, dest)
    write_manifest(dest)


def _stage_registry_tree(source: Path, dest: Path, *, category_code: str) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    model_bin = source / "model.bin"
    if not model_bin.exists():
        raise FileNotFoundError(f"모델 가중치가 없습니다: {model_bin}")
    shutil.copy2(model_bin, dest / "model.bin")
    for quantile in sorted(source.glob("model_q*.bin")):
        shutil.copy2(quantile, dest / quantile.name)
    metadata = _read_json(source / "metadata.json")
    if not metadata:
        raise FileNotFoundError(f"모델 메타데이터가 없습니다: {source / 'metadata.json'}")
    serving_metadata = promotion.build_serving_metadata(metadata, category_code)
    (dest / "metadata.json").write_text(
        json.dumps(serving_metadata, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    write_manifest(dest)


def _set_registry_model_root(root: Path) -> Any:
    original = ModelRegistry.__dict__.get("_get_model_root")
    root_str = str(root)

    def _get_model_root(cls: type[ModelRegistry]) -> str:
        return root_str

    type.__setattr__(ModelRegistry, "_get_model_root", classmethod(_get_model_root))
    return original


def _restore_registry_model_root(original: Any) -> None:
    if original is None:
        if "_get_model_root" in ModelRegistry.__dict__:
            delattr(ModelRegistry, "_get_model_root")
    else:
        type.__setattr__(ModelRegistry, "_get_model_root", original)


def _default_reload_registry(serving_root: Path) -> None:
    _set_registry_model_root(serving_root)
    ModelRegistry.load_all_models(force=True)


def _evaluate_operating_path(
    samples: list[dict[str, Any]],
    *,
    base_tree: Path,
    base_is_serving: bool,
    challenger_tree: Path,
    challenger_is_registry: bool,
    category_code: str,
    session: Any,
    predict_fn: PredictFn,
    overrides_by_bid: dict[int, dict[str, Any]] | None = None,
    error_sink: dict[str, int] | None = None,
) -> tuple[pd.DataFrame, int, int]:
    """임시 모델 루트에 두 모델을 스테이징하고 운영 경로로 쌍대 평가합니다."""
    with tempfile.TemporaryDirectory(prefix="ml_auto_promote_models_") as tmp:
        root = Path(tmp)
        base_id = ENGINE_NAME + "_base"
        challenger_id = ENGINE_NAME + "_challenger"
        if base_is_serving:
            _stage_serving_tree(base_tree, root / base_id)
        else:
            _stage_registry_tree(base_tree, root / base_id, category_code=category_code)
        if challenger_is_registry:
            _stage_registry_tree(challenger_tree, root / challenger_id, category_code=category_code)
        else:
            _stage_serving_tree(challenger_tree, root / challenger_id)

        original_root = _set_registry_model_root(root)
        try:
            with suppress(Exception):
                ModelRegistry.load_all_models(force=True)
            return build_paired_frame(
                samples,
                predict_fn=predict_fn,
                session=session,
                base_id=base_id,
                challenger_id=challenger_id,
                overrides_by_bid=overrides_by_bid,
                error_sink=error_sink,
            )
        finally:
            _restore_registry_model_root(original_root)


def _default_code_commit() -> str:
    git_binary = shutil.which("git")
    if not git_binary:
        return "unknown"
    try:
        # 고정 인자로 git 을 shell 없이 실행합니다.
        output = subprocess.check_output(  # noqa: S603  # nosec B603
            [git_binary, "rev-parse", "HEAD"],
            cwd=str(promotion.PROJECT_ROOT),
            text=True,
            stderr=subprocess.DEVNULL,
        )
        commit = output.strip()
        return commit or "unknown"
    except Exception:
        return "unknown"


def _sample_hash(samples: list[dict[str, Any]]) -> str:
    pairs = sorted(
        (int(sample["bid_id"]), round(float(sample["actual_rate"]), 6))
        for sample in samples
        if "bid_id" in sample and "actual_rate" in sample
    )
    raw = json.dumps(pairs, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _verdict_checksum_issues(
    verdict_data: dict[str, Any],
    *,
    model_name: str,
    candidate_version: str,
    candidate_dir: Path,
    registry_root: Path,
) -> list[str]:
    issues: list[str] = []
    recorded_version = str(verdict_data.get("challenger_version") or "")
    if recorded_version and recorded_version != candidate_version:
        issues.append("challenger_version_mismatch")
    recorded_challenger = str(verdict_data.get("challenger_checksum") or "")
    if recorded_challenger:
        actual = _artifact_checksum(candidate_dir)
        if not actual or recorded_challenger != actual:
            issues.append("challenger_checksum_mismatch")
    recorded_champion = str(verdict_data.get("champion_checksum") or "")
    if recorded_champion:
        champion_version = str(verdict_data.get("champion_version") or "")
        champion_dir = registry_root / model_name / champion_version
        actual_champion = _artifact_checksum(champion_dir) if champion_version else ""
        if not actual_champion or recorded_champion != actual_champion:
            issues.append("champion_checksum_mismatch")
    return issues


def _blocked_versions(entries: list[dict[str, Any]], model_name: str) -> set[str]:
    blocked: set[str] = set()
    for entry in entries:
        if entry.get("model_name") != model_name:
            continue
        if str(entry.get("result") or "") not in ROLLED_BACK_RESULTS:
            continue
        version = str(entry.get("version") or "")
        if version:
            blocked.add(version)
    return blocked


def _log_audit(
    audit_path: Path,
    *,
    model_name: str,
    version: str,
    result: str,
    action: str,
    rejection_reasons: Iterable[str] | None = None,
    details: dict[str, Any] | None = None,
    verdict_file_hash: str = "",
    artifact_hashes: dict[str, str] | None = None,
) -> None:
    promotion.append_promotion_audit(
        model_name=model_name,
        version=version,
        result=result,
        action=action,
        rejection_reasons=list(rejection_reasons or []),
        details=_json_safe(details) if details else None,
        verdict_file_hash=verdict_file_hash,
        artifact_hashes=artifact_hashes,
        audit_log_path=audit_path,
    )


def _perform_rollback(
    *,
    model_name: str,
    serving_root: Path,
    backup_root: Path,
    audit_path: Path,
    rolled_version: str,
    reason: str,
    details: dict[str, Any],
) -> dict[str, Any]:
    """rollback 을 실행하고 결과를 감사 로그에 남깁니다. 실패는 성공으로 덮지 않습니다."""
    try:
        rollback_result = promotion.rollback(
            model_name,
            serving_dir=serving_root,
            backup_dir=backup_root,
            mark_auto_promoted=True,
        )
    except Exception as exc:
        alert = {
            "status": "rollback_failed",
            "model_name": model_name,
            "version": rolled_version,
            "reason": reason,
            "error": str(exc),
            "details": _json_safe(details),
            "needs_attention": True,
        }
        _log_audit(
            audit_path,
            model_name=model_name,
            version=rolled_version,
            result="rollback_failed",
            action="rollback",
            rejection_reasons=[reason, str(exc)],
            details=alert,
        )
        return {"status": "rollback_failed", "reason": reason, "alert": alert}

    payload = {
        "status": "rolled_back",
        "model_name": model_name,
        "version": rolled_version,
        "reason": reason,
        "restored_version": rollback_result.get("restored_version"),
        "replaced_version": rollback_result.get("replaced_version"),
        "details": _json_safe(details),
    }
    _log_audit(
        audit_path,
        model_name=model_name,
        version=rolled_version,
        result="rolled_back",
        action="rollback",
        rejection_reasons=[reason],
        details=payload,
    )
    return payload


def _smoke_failure_reason(response: dict[str, Any] | None, requested_model: str) -> str:
    if response is None:
        return "predict_error"
    pred_value = response.get("pred")
    if pred_value is None:
        return "invalid_prediction_rate"
    try:
        prediction = float(pred_value)
    except (TypeError, ValueError):
        return "invalid_prediction_rate"
    if (
        not math.isfinite(prediction)
        or prediction < VALID_PREDICTION_RATE_MIN
        or prediction > VALID_PREDICTION_RATE_MAX
    ):
        return "out_of_valid_range"
    if bool(response.get("missing_provenance", False)):
        return "missing_provenance"
    if bool(response.get("fallback_used", False)):
        return "fallback_used"
    if response.get("model_id") != response.get("requested_model"):
        return "fallback_used"
    if response.get("requested_model") != requested_model:
        return "unexpected_model_id"
    return ""


def _evaluate_post_promotion(
    samples: list[dict[str, Any]],
    *,
    model_name: str,
    serving_tree: Path,
    backup_tree: Path,
    category_code: str,
    session: Any,
    predict_fn: PredictFn,
    t_threshold: float,
    min_samples: int,
) -> dict[str, Any]:
    has_applicability_metadata = any(
        isinstance(sample.get("raw_data"), Mapping) for sample in samples
    )
    applicable_samples, not_applicable_excluded, not_applicable_reasons = (
        _exclude_not_applicable_samples(samples)
    )
    error_counts: dict[str, int] = {}
    try:
        frame, api_error_count, requested_pairs = _evaluate_operating_path(
            applicable_samples,
            base_tree=backup_tree,
            base_is_serving=True,
            challenger_tree=serving_tree,
            challenger_is_registry=False,
            category_code=category_code,
            session=session,
            predict_fn=predict_fn,
            error_sink=error_counts,
        )
    except Exception as exc:
        return {
            "status": "pending",
            "reason": "post_promotion_evaluation_error",
            "metrics": {
                "error": str(exc),
                "not_applicable_excluded_count": not_applicable_excluded,
                "not_applicable_exclusion_reasons": not_applicable_reasons,
            },
        }
    evaluation = evaluate_paired_samples(
        frame,
        requested_pairs=requested_pairs,
        api_error_count=api_error_count,
        max_exclusion_ratio=1.0,
    )
    decision = decision_scope_frame(frame)
    n = len(decision)
    diff = t_stat = float("nan")
    if n >= 2:
        diff, _se, t_stat = paired_raw_stats(
            (decision["chal_err"] - decision["base_err"]).to_numpy()
        )

    challenger_only_errors = int(error_counts.get("challenger_only", 0))
    shared_errors = int(error_counts.get("shared", 0))
    base_only_errors = int(error_counts.get("base_only", 0))
    challenger_invalid = 0
    shared_invalid = 0
    if not frame.empty:
        chal_fallback = frame["challenger_fallback"].astype(bool)
        base_fallback = frame["base_fallback"].astype(bool)
        missing_prov = frame["missing_provenance"].astype(bool)
        same_model = frame["same_actual_model"].astype(bool)
        challenger_invalid = int((chal_fallback & ~base_fallback).sum())
        base_only_invalid = int((base_fallback & ~chal_fallback).sum())
        shared_invalid = int(((chal_fallback & base_fallback) | missing_prov | same_model).sum())
    else:
        base_only_invalid = 0
    challenger_failures = challenger_only_errors + challenger_invalid
    challenger_failure_ratio = (
        float(challenger_failures) / float(requested_pairs) if requested_pairs else 0.0
    )
    shared_failures = shared_errors + base_only_errors + base_only_invalid + shared_invalid
    shared_failure_ratio = (
        float(shared_failures) / float(requested_pairs) if requested_pairs else 0.0
    )
    metrics: dict[str, Any] = {
        "not_applicable_excluded_count": not_applicable_excluded,
        "not_applicable_exclusion_reasons": not_applicable_reasons,
        "shared_failure_ratio": _round_or_none(shared_failure_ratio, 6),
        "valid_pairs": int(evaluation["valid_pairs"]),
        "decision_n": n,
        "api_error_count": api_error_count,
        "challenger_only_errors": challenger_only_errors,
        "challenger_invalid_count": challenger_invalid,
        "challenger_failure_ratio": _round_or_none(challenger_failure_ratio, 6),
        "shared_error_count": shared_failures,
        "fail_closed": bool(evaluation["fail_closed"]),
        "mae_diff": _round_or_none(diff, 5),
        "mae_t": _round_or_none(t_stat, 4),
        "paired_verdict": evaluation["decision"]["verdict"],
    }
    if challenger_failure_ratio > MAX_POST_PROMOTION_UNIQUE_FAILURE_RATIO:
        return {
            "status": "rollback",
            "reason": "post_promotion_challenger_error_rate",
            "metrics": metrics,
        }
    # 운영 표본 수집기(raw_data 포함)에서는 1% 이하 공통 실패를 집계에서 빼고 계속 판정합니다.
    # raw_data 메타데이터가 없는 레거시 표본은 기존처럼 공통 실패가 있으면 보류합니다.
    if shared_failures > 0 and (
        not has_applicability_metadata
        or shared_failure_ratio > MAX_POST_PROMOTION_UNIQUE_FAILURE_RATIO
    ):
        return {
            "status": "pending",
            "reason": "post_promotion_shared_error",
            "metrics": metrics,
        }
    if n < min_samples:
        return {"status": "pending", "metrics": metrics}
    if diff > 0 and abs(t_stat) > t_threshold:
        return {
            "status": "rollback",
            "reason": "post_promotion_degraded",
            "metrics": metrics,
        }
    return {"status": "passed", "metrics": metrics}


def _parse_naive_datetime(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, str) and value.strip():
        text = value.strip()
        if text.endswith("Z"):
            text = text + "+00:00" if "+" not in text else text
        try:
            dt = datetime.fromisoformat(text)
        except ValueError:
            return None
    else:
        return None
    if dt.tzinfo is not None:
        dt = dt.astimezone(UTC).replace(tzinfo=None)
    return dt


def _default_asof_provider(
    session: Any,
    *,
    institution_name: str,
    reference: datetime,
    category_code: str,
) -> dict[str, Any] | None:
    """기준일 이전 낙찰만으로 기관 이력을 계산합니다.

    scripts/eval_servc_asof.py 의 asof_history 주입 방식을 그대로 재사용하고,
    지수감쇠 특징도 같은 기준일로 기존 학습 정의 함수에서 계산해 집계 표
    조회가 남지 않도록 합니다. DB 는 읽기만 합니다.
    """
    from scripts.eval_servc_asof import asof_history
    from src.ml.institution_history import calculate_institution_win_rate_training_parity

    if not institution_name or reference is None:
        return None
    conn = session.connection()
    overrides = asof_history(conn, institution_name, reference)
    if overrides is None:
        return None
    ewm_rate, _count, _fallback = calculate_institution_win_rate_training_parity(
        session, institution_name, reference, category_code
    )
    return {
        **overrides,
        "inst_ewm_rate": float(ewm_rate),
    }


def _sample_reference_and_institution(
    session: Any, sample: dict[str, Any]
) -> tuple[str, datetime | None]:
    institution = str(sample.get("institution_name") or sample.get("dminstt_nm") or "").strip()
    reference = _parse_naive_datetime(sample.get("openg_dt") or sample.get("reference_date"))
    if (not institution or reference is None) and session is not None and hasattr(session, "get"):
        try:
            bid = session.get(BidAnnouncement, int(sample["bid_id"]))
        except Exception:
            bid = None
        if bid is not None:
            if not institution:
                institution = str(getattr(bid, "dminstt_nm", "") or "").strip()
            if reference is None:
                reference = _parse_naive_datetime(getattr(bid, "openg_dt", None))
    return institution, reference


def resolve_asof_overrides(
    session: Any,
    samples: list[dict[str, Any]],
    *,
    category_code: str,
    asof_fn: AsOfFn | None = None,
) -> tuple[dict[int, dict[str, Any]], list[dict[str, Any]], dict[str, int]]:
    """표본별 기준일 기관 이력 override 를 계산합니다.

    계산하지 못한 표본은 현재 집계 표 값으로 대체하지 않고 제외하며,
    제외 사유별 건수를 함께 돌려줍니다.
    """
    provider = asof_fn or _default_asof_provider
    overrides_by_bid: dict[int, dict[str, Any]] = {}
    excluded: list[dict[str, Any]] = []
    reason_counts: dict[str, int] = {}
    for sample in samples:
        bid_id = int(sample["bid_id"])
        institution, reference = _sample_reference_and_institution(session, sample)
        reason = ""
        overrides: dict[str, Any] | None = None
        if not institution:
            reason = "missing_institution"
        elif reference is None:
            reason = "missing_reference_date"
        else:
            try:
                overrides = provider(
                    session,
                    institution_name=institution,
                    reference=reference,
                    category_code=category_code,
                )
            except Exception:
                overrides = None
                reason = "asof_lookup_error"
            if overrides is None and not reason:
                reason = "asof_unavailable"
            elif overrides is not None:
                required = ("inst_hist_rate", "inst_sample_cnt", "inst_ewm_rate")
                if any(key not in overrides for key in required):
                    overrides = None
                    reason = "asof_incomplete"
        if overrides is None:
            excluded.append({"bid_id": bid_id, "reason": reason or "asof_unavailable"})
            reason_counts[reason or "asof_unavailable"] = (
                reason_counts.get(reason or "asof_unavailable", 0) + 1
            )
            continue
        overrides_by_bid[bid_id] = dict(overrides)
    return overrides_by_bid, excluded, reason_counts


def evaluate_secondary_operating(
    frame: pd.DataFrame,
    *,
    t_threshold: float = PAIRED_T_THRESHOLD,
    api_error_count: int = 0,
    requested_pairs: int = 0,
) -> dict[str, Any]:
    """현재 집계 표를 읽는 운영 경로 비교의 보조 판정입니다.

    도전 모델이 유의하게 나쁘면 rejected, 판정 불가면 held, 그 외 passed 입니다.
    """
    evaluation = evaluate_paired_samples(
        frame, requested_pairs=requested_pairs, api_error_count=api_error_count
    )
    decision = decision_scope_frame(frame)
    n = len(decision)
    diff = t_stat = float("nan")
    if n >= 2:
        diff, _se, t_stat = paired_raw_stats(
            (decision["chal_err"] - decision["base_err"]).to_numpy()
        )
    significantly_worse = bool(
        math.isfinite(diff) and math.isfinite(t_stat) and diff > 0 and abs(t_stat) > t_threshold
    )
    fail_closed = bool(evaluation["fail_closed"])
    metrics: dict[str, Any] = {
        "valid_pairs": int(evaluation["valid_pairs"]),
        "decision_n": n,
        "api_error_count": int(api_error_count),
        "outside_count": int(evaluation["outside_count"]),
        "fail_closed": fail_closed,
        "base_mae": _round_or_none(float(decision["base_err"].mean()) if n else float("nan"), 5),
        "candidate_mae": _round_or_none(
            float(decision["chal_err"].mean()) if n else float("nan"), 5
        ),
        "mae_diff": _round_or_none(diff, 5),
        "mae_t": _round_or_none(t_stat, 4),
        "paired_verdict": evaluation["decision"]["verdict"],
        "significantly_worse": significantly_worse,
    }
    if fail_closed:
        return {
            "status": "held",
            "reason_codes": ["operating_fail_closed"],
            "reasons": [f"운영 경로 보조 판정 불가: {evaluation['decision']['verdict']}"],
            "metrics": metrics,
        }
    if n < 2:
        return {
            "status": "held",
            "reason_codes": ["operating_decision_samples_insufficient"],
            "reasons": [f"운영 경로 보조 판정 표본 부족: {n} < 2"],
            "metrics": metrics,
        }
    if significantly_worse:
        return {
            "status": "rejected",
            "reason_codes": ["secondary_operating_path_worse"],
            "reasons": [
                f"운영 경로 보조 판정에서 도전 모델 유의 악화: diff={diff:.5f}, t={t_stat:.4f}"
            ],
            "metrics": metrics,
        }
    return {"status": "passed", "reason_codes": [], "reasons": [], "metrics": metrics}


def run_auto_promotion(
    *,
    model_name: str = DEFAULT_MODEL_NAME,
    category_code: str = DEFAULT_CATEGORY_CODE,
    apply: bool = False,
    enabled: bool = False,
    session: Any = None,
    registry_dir: Path | str | None = None,
    serving_dir: Path | str | None = None,
    backup_dir: Path | str | None = None,
    audit_log_path: Path | str | None = None,
    min_eval_samples: int = MIN_EVAL_SAMPLES,
    min_industry_samples: int = MIN_INDUSTRY_SAMPLES,
    t_threshold: float = PAIRED_T_THRESHOLD,
    max_eval_samples: int = MAX_EVAL_SAMPLES,
    post_promotion_min_samples: int = POST_PROMOTION_MIN_SAMPLES,
    max_asof_exclusion_ratio: float = MAX_ASOF_EXCLUSION_RATIO,
    collect_fn: CollectFn | None = None,
    predict_fn: PredictFn | None = None,
    asof_fn: AsOfFn | None = None,
    reload_fn: ReloadFn | None = None,
    code_commit: str | None = None,
) -> dict[str, Any]:
    """자동 승격 엔진의 공개 진입점입니다.

    apply=False 이면 예행이며 어떤 레지스트리·서빙·감사 파일도 쓰지 않습니다.
    apply=True 라도 enabled=False 이면 아무것도 하지 않고 거부합니다.
    """
    if apply and not enabled:
        return {
            "status": "disabled",
            "apply": True,
            "enabled": False,
            "writes": False,
            "message": "ML_AUTO_PROMOTION_ENABLED 가 꺼져 있어 --apply 를 거부합니다.",
        }

    registry_root = Path(registry_dir) if registry_dir is not None else promotion.REGISTRY_ROOT
    serving_root = Path(serving_dir) if serving_dir is not None else promotion.SERVING_ROOT
    backup_root = Path(backup_dir) if backup_dir is not None else promotion.BACKUP_ROOT
    audit_path = Path(audit_log_path) if audit_log_path is not None else promotion.AUDIT_LOG_PATH
    collector = collect_fn or collect_recent_won_bids
    predictor = predict_fn or predict_one
    reloader = reload_fn or _default_reload_registry

    serving_slot = serving_root / model_name
    serving_tree = resolve_serving_tree(serving_slot)
    serving_metadata = _read_json(serving_tree / "metadata.json")
    if not serving_metadata:
        return {
            "status": "held",
            "reason_codes": ["missing_serving_metadata"],
            "reasons": [f"서빙 메타데이터가 없습니다: {serving_tree / 'metadata.json'}"],
            "metrics": {},
        }
    serving_version = str(serving_metadata.get("version") or "")
    entries = promotion.read_promotion_audit(audit_path)
    blocked = _blocked_versions(entries, model_name)

    # 1) 승격 이후 개찰 표본으로 현재 서빙본과 직전 모델을 비교합니다.
    backup_slot = backup_root / model_name
    monitoring_pending: dict[str, Any] | None = None
    promoted_at = _parse_iso_utc(serving_metadata.get("promoted_at"))
    if backup_slot.is_dir() and promoted_at is not None and serving_version not in blocked:
        monitoring_cutoff = kst_now(promoted_at)
        monitoring_records: list[dict[str, Any]] = []
        if session is not None or collect_fn is not None:
            raw_samples = collector(
                session,
                since=monitoring_cutoff,
                category_code=category_code,
                limit=max_eval_samples,
            )
            monitoring_records = _as_sample_records(raw_samples)
        _, monitoring_excluded_count, monitoring_excluded_reasons = _exclude_not_applicable_samples(
            monitoring_records
        )
        monitoring_applicable_count = len(monitoring_records) - monitoring_excluded_count
        if 0 < monitoring_applicable_count < post_promotion_min_samples:
            monitoring_pending = {
                "reason_codes": ["post_promotion_samples_insufficient"],
                "reasons": [
                    f"사후 감시 표본 부족: {monitoring_applicable_count} < {post_promotion_min_samples}"
                ],
                "metrics": {
                    "monitoring_samples": monitoring_applicable_count,
                    "post_promotion_min_samples": post_promotion_min_samples,
                    "not_applicable_excluded_count": monitoring_excluded_count,
                    "not_applicable_exclusion_reasons": monitoring_excluded_reasons,
                },
            }
        if monitoring_applicable_count >= post_promotion_min_samples:
            backup_metadata = _read_json(backup_slot / "metadata.json")
            previous_version = str(backup_metadata.get("version") or "")
            try:
                monitoring = _evaluate_post_promotion(
                    monitoring_records,
                    model_name=model_name,
                    serving_tree=serving_tree,
                    backup_tree=backup_slot,
                    category_code=category_code,
                    session=session,
                    predict_fn=predictor,
                    t_threshold=t_threshold,
                    min_samples=post_promotion_min_samples,
                )
            except Exception as exc:
                monitoring = {
                    "status": "pending",
                    "reason": "post_promotion_evaluation_error",
                    "metrics": {"error": str(exc)},
                }
            if monitoring["status"] == "pending":
                reason = str(monitoring.get("reason") or "post_promotion_pending")
                return {
                    "status": "pending",
                    "serving_version": serving_version,
                    "previous_version": previous_version,
                    "reason_codes": [reason],
                    "reasons": ["사후 감시가 보류 상태입니다."],
                    "metrics": monitoring.get("metrics", {}),
                }
            if monitoring["status"] == "rollback":
                if not apply:
                    return {
                        "status": "would_rollback",
                        "apply": False,
                        "writes": False,
                        "version": serving_version,
                        "previous_version": previous_version,
                        "reason": monitoring["reason"],
                        "metrics": monitoring.get("metrics", {}),
                    }
                return _perform_rollback(
                    model_name=model_name,
                    serving_root=serving_root,
                    backup_root=backup_root,
                    audit_path=audit_path,
                    rolled_version=serving_version,
                    reason=str(monitoring["reason"]),
                    details={
                        "previous_version": previous_version,
                        "metrics": monitoring.get("metrics", {}),
                    },
                )
            if apply and monitoring["status"] == "passed":
                _log_audit(
                    audit_path,
                    model_name=model_name,
                    version=serving_version,
                    result="monitoring_passed",
                    action="post_promotion_monitoring",
                    details={
                        "previous_version": previous_version,
                        "metrics": monitoring.get("metrics", {}),
                    },
                )

    # 2) 재학습 후보를 찾습니다. 되돌린 버전과 학습 이후 표본이 부족한 후보는 건너뜁니다.
    skipped_candidates: list[dict[str, Any]] = []
    try:
        candidate_versions = promotion.list_versions(model_name, registry_root)
    except Exception:
        candidate_versions = []
    if not candidate_versions:
        return {
            "status": "no_candidate",
            "reason_codes": ["no_candidate"],
            "reasons": [f"학습 아티팩트가 없습니다: {model_name}"],
            "serving_version": serving_version,
            "skipped_candidates": skipped_candidates,
            "metrics": {},
        }

    serving_trained_at = _serving_trained_at(model_name, serving_metadata, registry_root)
    selected: dict[str, Any] | None = None
    for version in candidate_versions:
        if version == serving_version:
            skipped_candidates.append({"version": version, "reason": "already_serving"})
            continue
        if version in blocked:
            skipped_candidates.append({"version": version, "reason": "rolled_back_version_blocked"})
            continue
        version_dir = registry_root / model_name / version
        version_metadata = _read_json(version_dir / "metadata.json")
        if not version_metadata:
            skipped_candidates.append({"version": version, "reason": "missing_candidate_metadata"})
            continue
        version_trained = _trained_at_from_metadata(version_metadata, version)
        if version_trained is None or serving_trained_at is None:
            skipped_candidates.append({"version": version, "reason": "missing_trained_at"})
            continue
        version_cutoff_kst = kst_now(max(version_trained, serving_trained_at))
        if session is None and collect_fn is None:
            skipped_candidates.append({"version": version, "reason": "no_db_session"})
            continue
        try:
            raw_version_samples = collector(
                session,
                since=version_cutoff_kst,
                category_code=category_code,
                limit=max_eval_samples,
            )
            version_samples = _as_sample_records(raw_version_samples)
        except Exception as exc:
            skipped_candidates.append(
                {"version": version, "reason": "sample_collection_error", "error": str(exc)}
            )
            continue
        version_samples, version_not_applicable_count, version_not_applicable_reasons = (
            _exclude_not_applicable_samples(version_samples)
        )
        if len(version_samples) < min_eval_samples:
            skipped_candidates.append(
                {
                    "version": version,
                    "reason": "insufficient_unlearned_samples",
                    "unlearned_sample_count": len(version_samples),
                    "min_eval_samples": min_eval_samples,
                    "not_applicable_excluded_count": version_not_applicable_count,
                    "not_applicable_exclusion_reasons": version_not_applicable_reasons,
                }
            )
            continue
        selected = {
            "version": version,
            "dir": version_dir,
            "metadata": version_metadata,
            "trained_at": version_trained,
            "cutoff_kst": version_cutoff_kst,
            "samples": version_samples,
            "not_applicable_excluded_count": version_not_applicable_count,
            "not_applicable_exclusion_reasons": version_not_applicable_reasons,
        }
        break

    if selected is None:
        reason_codes: list[str] = []
        reasons: list[str] = []
        skip_reasons = {item["reason"] for item in skipped_candidates}
        if "rolled_back_version_blocked" in skip_reasons:
            reason_codes.append("rolled_back_version_blocked")
            reasons.append("되돌린 버전은 다시 자동 승격하지 않습니다.")
        if "insufficient_unlearned_samples" in skip_reasons:
            reason_codes.append("insufficient_samples")
            reasons.append("미학습 낙찰 표본이 기준을 채운 후보가 없습니다.")
        for code in (
            "missing_candidate_metadata",
            "missing_trained_at",
            "no_db_session",
            "sample_collection_error",
        ):
            if code in skip_reasons:
                reason_codes.append(code)
                reasons.append(f"후보 평가 불가: {code}")
        if monitoring_pending is not None and "rolled_back_version_blocked" not in skip_reasons:
            return {
                "status": "pending",
                "serving_version": serving_version,
                "reason_codes": list(monitoring_pending["reason_codes"]),
                "reasons": list(monitoring_pending["reasons"]),
                "skipped_candidates": skipped_candidates,
                "metrics": monitoring_pending["metrics"],
            }
        all_serving = bool(skipped_candidates) and skip_reasons == {"already_serving"}
        if all_serving or not reason_codes:
            reason_codes = ["already_serving"]
            reasons = ["최신 후보가 이미 서빙 중입니다."]
        result: dict[str, Any] = {
            "status": "no_candidate" if all_serving else "held",
            "serving_version": serving_version,
            "candidate_version": (
                skipped_candidates[0]["version"] if skipped_candidates else candidate_versions[0]
            ),
            "reason_codes": reason_codes,
            "reasons": reasons,
            "skipped_candidates": skipped_candidates,
            "metrics": {"skipped_candidates": skipped_candidates},
        }
        if apply and result["status"] == "held":
            _log_audit(
                audit_path,
                model_name=model_name,
                version=str(result["candidate_version"]),
                result="held",
                action="evaluation",
                rejection_reasons=result["reasons"],
                details={
                    "reason_codes": reason_codes,
                    "skipped_candidates": skipped_candidates,
                },
            )
        return result

    candidate_version = str(selected["version"])
    candidate_dir = Path(selected["dir"])
    candidate_metadata = dict(selected["metadata"])
    cutoff_kst = selected["cutoff_kst"]
    samples = list(selected["samples"])
    selected_not_applicable_count = int(selected.get("not_applicable_excluded_count") or 0)
    selected_not_applicable_reasons = dict(selected.get("not_applicable_exclusion_reasons") or {})

    # 3) 기존 판정 파일이 있으면 체크섬 결속을 먼저 검사합니다.
    existing_verdict = promotion.read_paired_verdict(model_name, candidate_version, registry_root)
    verdict_path = candidate_dir / "paired_verdict.json"
    if existing_verdict is not None:
        checksum_issues = _verdict_checksum_issues(
            existing_verdict,
            model_name=model_name,
            candidate_version=candidate_version,
            candidate_dir=candidate_dir,
            registry_root=registry_root,
        )
        if checksum_issues:
            result = {
                "status": "held",
                "serving_version": serving_version,
                "candidate_version": candidate_version,
                "reason_codes": checksum_issues,
                "reasons": [
                    "판정 파일의 모델 체크섬이 현재 아티팩트와 다릅니다: "
                    + ", ".join(checksum_issues)
                ],
                "skipped_candidates": skipped_candidates,
                "metrics": {},
            }
            if apply:
                _log_audit(
                    audit_path,
                    model_name=model_name,
                    version=candidate_version,
                    result="held",
                    action="evaluation",
                    rejection_reasons=result["reasons"],
                    details={"reason_codes": checksum_issues},
                    verdict_file_hash=promotion._paired_verdict_checksum(
                        model_name, candidate_version, registry_root
                    ),
                )
            return result

        if str(existing_verdict.get("verdict") or "") != "approved":
            reason = str(existing_verdict.get("evidence") or "기존 판정이 승인되지 않았습니다")
            result = {
                "status": "rejected",
                "serving_version": serving_version,
                "candidate_version": candidate_version,
                "reason_codes": ["existing_verdict_not_approved"],
                "reasons": [f"기존 쌍대 판정 유지: {reason}"],
                "already_judged": True,
                "skipped_candidates": skipped_candidates,
                "metrics": {},
            }
            if apply:
                _log_audit(
                    audit_path,
                    model_name=model_name,
                    version=candidate_version,
                    result="skipped",
                    action="evaluation",
                    rejection_reasons=result["reasons"],
                    details={"already_judged": True},
                    verdict_file_hash=promotion._paired_verdict_checksum(
                        model_name, candidate_version, registry_root
                    ),
                )
            return result

        if existing_verdict.get("engine") == ENGINE_NAME:
            if not apply:
                return {
                    "status": "would_promote",
                    "apply": False,
                    "writes": False,
                    "serving_version": serving_version,
                    "candidate_version": candidate_version,
                    "already_judged": True,
                    "verdict": existing_verdict,
                    "skipped_candidates": skipped_candidates,
                    "metrics": existing_verdict.get("judgment") or {},
                }
            prior_candidate_trained = _trained_at_from_metadata(
                candidate_metadata, candidate_version
            )
            prior_serving_trained = _serving_trained_at(model_name, serving_metadata, registry_root)
            smoke_samples: list[dict[str, Any]] = []
            if (
                (session is not None or collect_fn is not None)
                and prior_candidate_trained is not None
                and prior_serving_trained is not None
            ):
                try:
                    raw_smoke = collector(
                        session,
                        since=kst_now(max(prior_candidate_trained, prior_serving_trained)),
                        category_code=category_code,
                        limit=max(SMOKE_TEST_SAMPLES * 4, 4),
                    )
                    smoke_samples = _as_sample_records(raw_smoke)
                    smoke_samples, _, _ = _exclude_not_applicable_samples(smoke_samples)
                except Exception:
                    smoke_samples = []
            if not smoke_samples:
                result = {
                    "status": "held",
                    "serving_version": serving_version,
                    "candidate_version": candidate_version,
                    "reason_codes": ["smoke_sample_unavailable"],
                    "reasons": ["기존 승인 판정 후보의 스모크 검사 표본이 없습니다."],
                    "already_judged": True,
                    "skipped_candidates": skipped_candidates,
                    "metrics": {},
                }
                _log_audit(
                    audit_path,
                    model_name=model_name,
                    version=candidate_version,
                    result="held",
                    action="evaluation",
                    rejection_reasons=result["reasons"],
                    details={"reason_codes": result["reason_codes"]},
                )
                return result
            return _promote_and_verify(
                model_name=model_name,
                category_code=category_code,
                registry_root=registry_root,
                serving_root=serving_root,
                backup_root=backup_root,
                audit_path=audit_path,
                serving_version=serving_version,
                candidate_version=candidate_version,
                candidate_dir=candidate_dir,
                candidate_metadata=candidate_metadata,
                existing_verdict=existing_verdict,
                samples=smoke_samples,
                session=session,
                predictor=predictor,
                reloader=reloader,
                skipped_candidates=skipped_candidates,
                evaluation_metrics=existing_verdict.get("judgment") or {},
            )

    # 4) 두 모델 모두 학습하지 않은 표본은 후보 선정 단계에서 이미 모았습니다.

    # 5) 기준일(as-of) 기관 이력을 주입할 표본을 고릅니다.
    asof_overrides, asof_excluded, asof_reason_counts = resolve_asof_overrides(
        session, samples, category_code=category_code, asof_fn=asof_fn
    )
    total_sample_count = len(samples)
    excluded_count = len(asof_excluded)
    exclusion_ratio = (
        float(excluded_count) / float(total_sample_count) if total_sample_count else 0.0
    )
    collected_sample_count = total_sample_count + selected_not_applicable_count
    asof_meta = {
        "asof_excluded_count": excluded_count,
        "asof_exclusion_ratio": round(exclusion_ratio, 6),
        "asof_exclusion_reasons": asof_reason_counts,
        "included_samples": total_sample_count - excluded_count,
        "not_applicable_excluded_count": selected_not_applicable_count,
        "not_applicable_exclusion_reasons": selected_not_applicable_reasons,
        "not_applicable_exclusion_ratio": (
            round(float(selected_not_applicable_count) / float(collected_sample_count), 6)
            if collected_sample_count
            else 0.0
        ),
    }
    if total_sample_count and exclusion_ratio > max_asof_exclusion_ratio:
        result = {
            "status": "held",
            "serving_version": serving_version,
            "candidate_version": candidate_version,
            "reason_codes": ["asof_exclusion_ratio_high"],
            "skipped_candidates": skipped_candidates,
            "reasons": [
                f"기준일 기관 이력 제외 비율 초과: {excluded_count}/{total_sample_count} "
                f"({exclusion_ratio:.1%}) > {max_asof_exclusion_ratio:.1%}"
            ],
            "metrics": asof_meta,
        }
        if apply:
            _log_audit(
                audit_path,
                model_name=model_name,
                version=candidate_version,
                result="held",
                action="evaluation",
                rejection_reasons=result["reasons"],
                details={
                    "reason_codes": result["reason_codes"],
                    "metrics": asof_meta,
                },
            )
        return result

    included_samples = [sample for sample in samples if int(sample["bid_id"]) in asof_overrides]

    # 6) 주 판정: 기준일(as-of) 기관 이력을 주입한 운영 경로 쌍대 비교.
    try:
        frame, api_error_count, requested_pairs = _evaluate_operating_path(
            included_samples,
            base_tree=serving_tree,
            base_is_serving=True,
            challenger_tree=candidate_dir,
            challenger_is_registry=True,
            category_code=category_code,
            session=session,
            predict_fn=predictor,
            overrides_by_bid=asof_overrides,
        )
    except Exception as exc:
        result = {
            "status": "held",
            "serving_version": serving_version,
            "candidate_version": candidate_version,
            "reason_codes": ["evaluation_error"],
            "reasons": [f"운영 경로 쌍대 평가 실패: {exc}"],
            "skipped_candidates": skipped_candidates,
            "metrics": asof_meta,
        }
        if apply:
            _log_audit(
                audit_path,
                model_name=model_name,
                version=candidate_version,
                result="held",
                action="evaluation",
                rejection_reasons=result["reasons"],
                details={
                    "reason_codes": result["reason_codes"],
                    "metrics": asof_meta,
                },
            )
        return result

    gate = evaluate_promotion_gate(
        frame,
        min_eval_samples=min_eval_samples,
        min_industry_samples=min_industry_samples,
        t_threshold=t_threshold,
        api_error_count=api_error_count,
        requested_pairs=requested_pairs,
    )
    gate["metrics"].update(asof_meta)

    if gate["status"] == "held":
        result = {
            "status": "held",
            "serving_version": serving_version,
            "candidate_version": candidate_version,
            "reason_codes": gate["reason_codes"],
            "reasons": gate["reasons"],
            "skipped_candidates": skipped_candidates,
            "metrics": gate["metrics"],
        }
        if apply:
            _log_audit(
                audit_path,
                model_name=model_name,
                version=candidate_version,
                result="held",
                action="evaluation",
                rejection_reasons=gate["reasons"],
                details={
                    "reason_codes": gate["reason_codes"],
                    "metrics": gate["metrics"],
                },
            )
        return result

    # 7) 보조 판정: 현재 집계 표를 읽는 운영 경로 비교. 도전 모델이 유의하게 나쁘면 승격하지 않습니다.
    try:
        secondary_frame, secondary_api_errors, secondary_requested = _evaluate_operating_path(
            included_samples,
            base_tree=serving_tree,
            base_is_serving=True,
            challenger_tree=candidate_dir,
            challenger_is_registry=True,
            category_code=category_code,
            session=session,
            predict_fn=predictor,
            overrides_by_bid=None,
        )
        secondary = evaluate_secondary_operating(
            secondary_frame,
            t_threshold=t_threshold,
            api_error_count=secondary_api_errors,
            requested_pairs=secondary_requested,
        )
    except Exception as exc:
        secondary = {
            "status": "held",
            "reason_codes": ["operating_evaluation_error"],
            "reasons": [f"운영 경로 보조 평가 실패: {exc}"],
            "metrics": {},
        }

    combined_codes = list(gate["reason_codes"])
    combined_reasons = list(gate["reasons"])
    if secondary["status"] == "rejected":
        combined_codes.extend(secondary["reason_codes"])
        combined_reasons.extend(secondary["reasons"])
    if gate["status"] == "rejected" or secondary["status"] == "rejected":
        overall_status = "rejected"
    elif secondary["status"] == "held":
        overall_status = "held"
        combined_codes.extend(secondary["reason_codes"])
        combined_reasons.extend(secondary["reasons"])
    else:
        overall_status = "approved"

    judgment = {
        "primary": gate["metrics"],
        "secondary": secondary["metrics"],
        **asof_meta,
    }
    candidate_checksum = _artifact_checksum(candidate_dir)
    champion_dir = registry_root / model_name / serving_version
    champion_checksum = _artifact_checksum(champion_dir)
    decided_at = utcnow().isoformat()
    commit = code_commit if code_commit is not None else _default_code_commit()
    sample_hash = _sample_hash(included_samples)
    verdict_extra = {
        "engine": ENGINE_NAME,
        "judgment": judgment,
        "criteria": {
            "min_eval_samples": min_eval_samples,
            "min_industry_samples": min_industry_samples,
            "t_threshold": t_threshold,
            "max_asof_exclusion_ratio": max_asof_exclusion_ratio,
            "trained_cutoff_kst": cutoff_kst.isoformat(),
        },
        "skipped_candidates": skipped_candidates,
    }
    evidence_summary = (
        f"자동 승격 쌍대 판정: {overall_status}. " + "; ".join(combined_reasons)
        if combined_reasons
        else f"자동 승격 쌍대 판정: {overall_status}."
    )

    if overall_status == "held":
        result = {
            "status": "held",
            "serving_version": serving_version,
            "candidate_version": candidate_version,
            "reason_codes": combined_codes,
            "reasons": combined_reasons,
            "skipped_candidates": skipped_candidates,
            "metrics": judgment,
        }
        if apply:
            _log_audit(
                audit_path,
                model_name=model_name,
                version=candidate_version,
                result="held",
                action="evaluation",
                rejection_reasons=combined_reasons,
                details={
                    "reason_codes": combined_codes,
                    "metrics": judgment,
                },
            )
        return result

    if overall_status == "rejected":
        result = {
            "status": "rejected",
            "serving_version": serving_version,
            "candidate_version": candidate_version,
            "reason_codes": combined_codes,
            "reasons": combined_reasons,
            "skipped_candidates": skipped_candidates,
            "metrics": judgment,
        }
        if apply:
            if existing_verdict is None:
                promotion.write_paired_verdict(
                    model_name,
                    candidate_version,
                    verdict="rejected",
                    champion_version=serving_version,
                    champion_checksum=champion_checksum,
                    challenger_checksum=candidate_checksum,
                    sample_hash=sample_hash,
                    code_commit=commit,
                    decided_at=decided_at,
                    evidence=evidence_summary,
                    extra=verdict_extra,
                    registry_dir=registry_root,
                )
            _log_audit(
                audit_path,
                model_name=model_name,
                version=candidate_version,
                result="rejected",
                action="evaluation",
                rejection_reasons=combined_reasons,
                details={
                    "reason_codes": combined_codes,
                    "metrics": judgment,
                    "verdict_written": existing_verdict is None,
                },
                verdict_file_hash=promotion._paired_verdict_checksum(
                    model_name, candidate_version, registry_root
                ),
                artifact_hashes={
                    "challenger": candidate_checksum,
                    "champion": champion_checksum,
                },
            )
        return result

    # 8) gate 통과. 기존 check_promotion_criteria 를 실제로 통과할 판정인지 검증합니다.
    prospective_verdict = {
        "verdict": "approved",
        "champion_version": serving_version,
        "challenger_version": candidate_version,
        "champion_checksum": champion_checksum,
        "challenger_checksum": candidate_checksum,
        "sample_hash": sample_hash,
        "code_commit": commit,
        "decided_at": decided_at,
        "evidence": evidence_summary,
        **verdict_extra,
    }
    if existing_verdict is not None:
        structural_reasons = promotion.check_promotion_criteria(
            candidate_metadata, registry_dir=registry_root
        )
    else:
        structural_reasons = _check_gate_with_verdict(
            candidate_metadata,
            model_name=model_name,
            candidate_version=candidate_version,
            champion_version=serving_version,
            candidate_dir=candidate_dir,
            champion_dir=champion_dir,
            verdict_payload=prospective_verdict,
        )
    if structural_reasons:
        result = {
            "status": "rejected",
            "serving_version": serving_version,
            "candidate_version": candidate_version,
            "reason_codes": ["existing_gate_failed"],
            "reasons": structural_reasons,
            "skipped_candidates": skipped_candidates,
            "metrics": judgment,
        }
        if apply:
            if existing_verdict is None:
                promotion.write_paired_verdict(
                    model_name,
                    candidate_version,
                    verdict="rejected",
                    champion_version=serving_version,
                    champion_checksum=champion_checksum,
                    challenger_checksum=candidate_checksum,
                    sample_hash=sample_hash,
                    code_commit=commit,
                    decided_at=decided_at,
                    evidence="기존 승격 게이트 실패: " + "; ".join(structural_reasons),
                    extra=verdict_extra,
                    registry_dir=registry_root,
                )
            _log_audit(
                audit_path,
                model_name=model_name,
                version=candidate_version,
                result="rejected",
                action="evaluation",
                rejection_reasons=structural_reasons,
                details={
                    "reason_codes": ["existing_gate_failed"],
                    "metrics": judgment,
                    "verdict_written": existing_verdict is None,
                },
                verdict_file_hash=promotion._paired_verdict_checksum(
                    model_name, candidate_version, registry_root
                ),
                artifact_hashes={
                    "challenger": candidate_checksum,
                    "champion": champion_checksum,
                },
            )
        return result

    if not apply:
        return {
            "status": "would_promote",
            "apply": False,
            "writes": False,
            "serving_version": serving_version,
            "candidate_version": candidate_version,
            "reason_codes": [],
            "reasons": [],
            "skipped_candidates": skipped_candidates,
            "metrics": judgment,
            "verdict": prospective_verdict,
        }

    if existing_verdict is None:
        promotion.write_paired_verdict(
            model_name,
            candidate_version,
            verdict="approved",
            champion_version=serving_version,
            champion_checksum=champion_checksum,
            challenger_checksum=candidate_checksum,
            sample_hash=sample_hash,
            code_commit=commit,
            decided_at=decided_at,
            evidence=evidence_summary,
            extra=verdict_extra,
            registry_dir=registry_root,
        )
        _log_audit(
            audit_path,
            model_name=model_name,
            version=candidate_version,
            result="approved",
            action="evaluation",
            rejection_reasons=[],
            details={
                "reason_codes": [],
                "metrics": judgment,
                "verdict_path": str(verdict_path),
            },
            verdict_file_hash=promotion._paired_verdict_checksum(
                model_name, candidate_version, registry_root
            ),
            artifact_hashes={
                "challenger": candidate_checksum,
                "champion": champion_checksum,
            },
        )

    return _promote_and_verify(
        model_name=model_name,
        category_code=category_code,
        registry_root=registry_root,
        serving_root=serving_root,
        backup_root=backup_root,
        audit_path=audit_path,
        serving_version=serving_version,
        candidate_version=candidate_version,
        candidate_dir=candidate_dir,
        candidate_metadata=candidate_metadata,
        existing_verdict=existing_verdict,
        samples=samples,
        session=session,
        predictor=predictor,
        reloader=reloader,
        skipped_candidates=skipped_candidates,
        evaluation_metrics=gate["metrics"],
    )


def _as_sample_records(raw_samples: Any) -> list[dict[str, Any]]:
    if isinstance(raw_samples, pd.DataFrame):
        records = raw_samples.to_dict("records")
        normalized: list[dict[str, Any]] = []
        for record in records:
            if "actual_rate" not in record and "actual" in record:
                record["actual_rate"] = record["actual"]
            normalized.append(dict(record))
        return normalized
    return [dict(item) for item in list(raw_samples or [])]


def _served_version_mismatch(model_name: str, expected_version: str) -> str | None:
    """인메모리 wrapper 버전이 기대 버전과 다르면 실제 로드된 버전을 돌려줍니다."""
    expected = str(expected_version or "")
    if not expected:
        return None
    try:
        served = ModelRegistry.get_served_version(model_name)
    except Exception:
        return None
    loaded = str((served or {}).get("loaded_version") or "")
    if loaded and loaded != expected:
        return loaded
    return None


def _legacy_smoke_failed_bids(
    *,
    backup_tree: Path,
    session: Any,
    predictor: PredictFn,
    bid_ids: set[int],
) -> set[int]:
    """직전 모델로 같은 공고를 예측해 실패한 공고 ID 를 돌려줍니다."""
    if not bid_ids:
        return set()
    try:
        source = resolve_serving_tree(backup_tree)
    except Exception:
        source = backup_tree
    if not source.is_dir():
        return set()
    legacy_id = ENGINE_NAME + "_legacy"
    legacy_metadata = _read_json(source / "metadata.json")
    legacy_version = str(legacy_metadata.get("version") or "")
    failed: set[int] = set()
    with tempfile.TemporaryDirectory(prefix="ml_auto_promote_legacy_") as tmp:
        root = Path(tmp)
        try:
            _stage_serving_tree(source, root / legacy_id)
        except Exception:
            return set()
        original_root = _set_registry_model_root(root)
        try:
            with suppress(Exception):
                ModelRegistry.load_all_models(force=True)
            # 직전 모델을 읽지 못하면 비교 근거가 없으므로 새 모델의 실패를 무시하지 않습니다.
            if legacy_id not in ModelRegistry.available_models():
                return set()
            if _served_version_mismatch(legacy_id, legacy_version) is not None:
                return set()
            for bid_id in sorted(bid_ids):
                try:
                    with suppress_core4_floor_selection():
                        response = predictor(session, bid_id, legacy_id)
                except Exception:
                    failed.add(bid_id)
                    continue
                if _smoke_failure_reason(response, legacy_id):
                    failed.add(bid_id)
        finally:
            _restore_registry_model_root(original_root)
    return failed


def _promote_and_verify(
    *,
    model_name: str,
    category_code: str,
    registry_root: Path,
    serving_root: Path,
    backup_root: Path,
    audit_path: Path,
    serving_version: str,
    candidate_version: str,
    candidate_dir: Path,
    candidate_metadata: dict[str, Any],
    existing_verdict: dict[str, Any] | None,
    samples: list[dict[str, Any]],
    session: Any,
    predictor: PredictFn,
    reloader: ReloadFn,
    skipped_candidates: list[dict[str, Any]] | None = None,
    evaluation_metrics: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """실제 promote 를 호출하고 즉시 스모크 검사·실패 롤백까지 수행합니다."""
    try:
        promote_result = promotion.promote(
            model_name,
            candidate_version,
            category_code=category_code,
            registry_dir=registry_root,
            serving_dir=serving_root,
            backup_dir=backup_root,
            force=False,
            audit_log_path=audit_path,
            mark_auto_promoted=True,
        )
    except Exception as exc:
        reasons = [str(exc)]
        _log_audit(
            audit_path,
            model_name=model_name,
            version=candidate_version,
            result="rejected",
            action="promotion",
            rejection_reasons=reasons,
            details={"previous_version": serving_version},
        )
        return {
            "status": "rejected",
            "serving_version": serving_version,
            "candidate_version": candidate_version,
            "reason_codes": ["promotion_failed"],
            "reasons": reasons,
            "skipped_candidates": skipped_candidates or [],
            "metrics": {},
        }

    previous_version = serving_version
    smoke_bids: list[int] = []
    for sample in samples:
        if "bid_id" in sample:
            with suppress(TypeError, ValueError):
                smoke_bids.append(int(sample["bid_id"]))
        if len(smoke_bids) >= SMOKE_TEST_SAMPLES:
            break
    if not smoke_bids and existing_verdict is not None:
        # 이미 판정된 후보 재승격 시에는 스모크 표본이 없을 수 있어 실제 승격 결과를 믿지 않고
        # 서빙 디렉터리에서 표본을 찾지 못하면 하나도 검사하지 못한 것이므로 실패로 처리합니다.
        smoke_bids = []

    def _rollback_now(reason: str, details: dict[str, Any]) -> dict[str, Any]:
        rolled = _perform_rollback(
            model_name=model_name,
            serving_root=serving_root,
            backup_root=backup_root,
            audit_path=audit_path,
            rolled_version=candidate_version,
            reason=reason,
            details=details,
        )
        rolled["previous_version"] = previous_version
        rolled["candidate_version"] = candidate_version
        return rolled

    if not smoke_bids:
        return _rollback_now(
            "smoke:no_sample",
            {"previous_version": previous_version, "promote_result": promote_result},
        )

    try:
        reloader(serving_root)
    except Exception as exc:
        return _rollback_now(
            "smoke:load_error",
            {
                "previous_version": previous_version,
                "error": str(exc),
                "promote_result": promote_result,
            },
        )

    current_tree = resolve_serving_tree(serving_root / model_name)
    current_metadata = _read_json(current_tree / "metadata.json")
    if str(current_metadata.get("version") or "") != candidate_version:
        return _rollback_now(
            "smoke:serving_version_mismatch",
            {
                "previous_version": previous_version,
                "serving_version": current_metadata.get("version"),
                "expected_version": candidate_version,
            },
        )
    loaded_version = _served_version_mismatch(model_name, candidate_version)
    if loaded_version is not None:
        return _rollback_now(
            "smoke:serving_version_mismatch",
            {
                "previous_version": previous_version,
                "loaded_version": loaded_version,
                "expected_version": candidate_version,
            },
        )

    smoke_results: list[dict[str, Any]] = []
    smoke_failures: list[tuple[int, str, Any]] = []
    for bid_id in smoke_bids:
        try:
            with suppress_core4_floor_selection():
                response = predictor(session, bid_id, model_name)
        except Exception as exc:
            return _rollback_now(
                "smoke:predict_exception",
                {
                    "previous_version": previous_version,
                    "bid_id": bid_id,
                    "error": str(exc),
                    "smoke_results": smoke_results,
                },
            )
        reason = _smoke_failure_reason(response, model_name)
        smoke_results.append({"bid_id": bid_id, "reason": reason})
        if reason:
            smoke_failures.append((bid_id, reason, response))

    if smoke_failures:
        failed_ids = {bid_id for bid_id, _reason, _response in smoke_failures}
        legacy_failed = _legacy_smoke_failed_bids(
            backup_tree=backup_root / model_name,
            session=session,
            predictor=predictor,
            bid_ids=failed_ids,
        )
        try:
            reloader(serving_root)
        except Exception as exc:
            return _rollback_now(
                "smoke:load_error",
                {
                    "previous_version": previous_version,
                    "error": str(exc),
                    "promote_result": promote_result,
                },
            )
        loaded_version = _served_version_mismatch(model_name, candidate_version)
        if loaded_version is not None:
            return _rollback_now(
                "smoke:serving_version_mismatch",
                {
                    "previous_version": previous_version,
                    "loaded_version": loaded_version,
                    "expected_version": candidate_version,
                },
            )
        for entry in smoke_results:
            if entry["bid_id"] in legacy_failed and entry["reason"]:
                entry["ignored_legacy_failure"] = True
        remaining = [item for item in smoke_failures if item[0] not in legacy_failed]
        if remaining:
            bid_id, reason, response = remaining[0]
            return _rollback_now(
                f"smoke:{reason}",
                {
                    "previous_version": previous_version,
                    "bid_id": bid_id,
                    "response": response,
                    "smoke_results": smoke_results,
                },
            )

    _log_audit(
        audit_path,
        model_name=model_name,
        version=candidate_version,
        result="smoke_passed",
        action="post_promotion_smoke",
        rejection_reasons=[],
        details={
            "previous_version": previous_version,
            "smoke_results": smoke_results,
            "metrics": evaluation_metrics or {},
        },
    )
    return {
        "status": "promoted",
        "serving_version": candidate_version,
        "previous_version": previous_version,
        "candidate_version": candidate_version,
        "promoted": True,
        "promote_result": promote_result,
        "smoke_results": smoke_results,
        "skipped_candidates": skipped_candidates or [],
        "metrics": evaluation_metrics or {},
    }


# ---------------------------------------------------------------------------
# 코어4 하한율 초과분 모델 정기 재학습 승격 기준
# ---------------------------------------------------------------------------

CORE4_FLOOR_MIN_PROMOTION_SAMPLES = 200
CORE4_FLOOR_HIT_TOLERANCE_PP = 0.5
CORE4_FLOOR_HIT_DIFF_MIN_PP = -1.0
CORE4_FLOOR_MIN_COVERAGE = 0.88
CORE4_FLOOR_MAX_WIDTH_RATIO = 1.05
CORE4_FLOOR_BOOTSTRAP_RESAMPLES = 2000
CORE4_FLOOR_BOOTSTRAP_SEED = 20261223
_CORE4_FLOOR_EPS = 1e-9


def paired_bootstrap_mean_ci(
    values: Iterable[float],
    *,
    level: float = 0.95,
    resamples: int = CORE4_FLOOR_BOOTSTRAP_RESAMPLES,
    seed: int = CORE4_FLOOR_BOOTSTRAP_SEED,
) -> dict[str, Any]:
    """같은 표본의 짝 차이 평균에 대한 고정 시드 부트스트랩 신뢰구간."""
    arr = np.asarray(list(values), dtype=float)
    if arr.size == 0:
        return {"n": 0, "mean": float("nan"), "lower": float("nan"), "upper": float("nan")}
    if not np.all(np.isfinite(arr)):
        raise ValueError("부트스트랩 입력에 비유한 값이 있습니다.")
    if not 0.0 < level < 1.0:
        raise ValueError("신뢰 수준은 0과 1 사이여야 합니다.")
    rng = np.random.default_rng(seed)
    chunk = max(1, min(resamples, 200))
    means: list[np.ndarray] = []
    remaining = int(resamples)
    while remaining > 0:
        size = min(chunk, remaining)
        indices = rng.integers(0, arr.size, size=(size, arr.size))
        means.append(arr[indices].mean(axis=1))
        remaining -= size
    sample_means = np.concatenate(means)
    alpha = (1.0 - level) / 2.0
    return {
        "n": int(arr.size),
        "mean": float(arr.mean()),
        "lower": float(np.quantile(sample_means, alpha)),
        "upper": float(np.quantile(sample_means, 1.0 - alpha)),
        "resamples": int(resamples),
    }


def _finite_response_number(response: Mapping[str, Any], keys: tuple[str, ...]) -> float | None:
    for key in keys:
        if key not in response:
            continue
        value = response[key]
        if value is None:
            continue
        try:
            number = float(value)
        except (TypeError, ValueError):
            return None
        return number if math.isfinite(number) else None
    return None


def _core4_gate_row(record: Mapping[str, Any]) -> dict[str, Any] | None:
    base = record.get("base")
    candidate = record.get("new") if record.get("new") is not None else record.get("candidate")
    if not isinstance(base, Mapping) or not isinstance(candidate, Mapping):
        return None
    actual_raw = record.get("actual")
    floor_raw = record.get("floor_rate")
    if actual_raw is None or floor_raw is None:
        return None
    try:
        actual = float(actual_raw)
        floor = float(floor_raw)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(actual) or not math.isfinite(floor) or floor <= 0.0:
        return None
    base_pred = _finite_response_number(base, ("prediction_rate", "pred"))
    new_pred = _finite_response_number(candidate, ("prediction_rate", "pred"))
    base_low = _finite_response_number(base, ("rate_low", "low"))
    base_high = _finite_response_number(base, ("rate_high", "high"))
    new_low = _finite_response_number(candidate, ("rate_low", "low"))
    new_high = _finite_response_number(candidate, ("rate_high", "high"))
    if (
        base_pred is None
        or new_pred is None
        or base_low is None
        or base_high is None
        or new_low is None
        or new_high is None
    ):
        return None
    if base_high < base_low or new_high < new_low:
        return None
    new_raw = _finite_response_number(candidate, ("raw_prediction_rate", "raw_pred"))
    return {
        "actual": actual,
        "floor_rate": floor,
        "base_pred": float(base_pred),
        "new_pred": float(new_pred),
        "base_low": float(base_low),
        "base_high": float(base_high),
        "new_low": float(new_low),
        "new_high": float(new_high),
        "new_raw": new_raw,
    }


def evaluate_core4_floor_retrain_gate(records: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """코어4 하한율 모델 후보 세대의 짝 비교 승격 판정을 계산합니다.

    모든 기준을 통과하고 표본이 충분할 때만 promote, 표본이 모자라면 wait,
    하나라도 어기거나 응답 형식이 잘못되면 reject 를 돌려줍니다.
    """
    rows: list[dict[str, Any]] = []
    invalid_count = 0
    for record in records:
        row = _core4_gate_row(record) if isinstance(record, Mapping) else None
        if row is None:
            invalid_count += 1
            continue
        rows.append(row)

    n = len(rows)
    if n == 0:
        criteria = {
            "sample_sufficient": False,
            "abs_error": False,
            "hit_rate": False,
            "coverage": False,
            "width": False,
            "below_floor_zero": False,
        }
        return {
            "status": "reject" if invalid_count else "wait",
            "metrics": {"n": 0, "invalid_count": invalid_count},
            "criteria": criteria,
            "reasons": ["invalid_records"] if invalid_count else ["insufficient_samples"],
        }

    actual = np.array([row["actual"] for row in rows], dtype=float)
    floor = np.array([row["floor_rate"] for row in rows], dtype=float)
    base_pred = np.array([row["base_pred"] for row in rows], dtype=float)
    new_pred = np.array([row["new_pred"] for row in rows], dtype=float)
    base_low = np.array([row["base_low"] for row in rows], dtype=float)
    base_high = np.array([row["base_high"] for row in rows], dtype=float)
    new_low = np.array([row["new_low"] for row in rows], dtype=float)
    new_high = np.array([row["new_high"] for row in rows], dtype=float)

    base_err = np.abs(base_pred - actual)
    new_err = np.abs(new_pred - actual)
    error_diff = new_err - base_err
    error_ci = paired_bootstrap_mean_ci(error_diff)

    base_hit = np.abs(base_pred - actual) <= CORE4_FLOOR_HIT_TOLERANCE_PP + _CORE4_FLOOR_EPS
    new_hit = np.abs(new_pred - actual) <= CORE4_FLOOR_HIT_TOLERANCE_PP + _CORE4_FLOOR_EPS
    hit_diff = new_hit.astype(float) - base_hit.astype(float)
    hit_ci = paired_bootstrap_mean_ci(hit_diff)

    base_width = base_high - base_low
    new_width = new_high - new_low
    base_mean_width = float(base_width.mean())
    new_mean_width = float(new_width.mean())
    width_ratio = new_mean_width / base_mean_width if base_mean_width > 0.0 else float("inf")

    covered = (new_low <= actual) & (actual <= new_high)
    new_coverage = float(covered.mean())

    below_floor_point = int((new_pred < floor - _CORE4_FLOOR_EPS).sum())
    below_floor_low = int((new_low < floor - _CORE4_FLOOR_EPS).sum())
    raw_below_floor = 0
    for row in rows:
        raw = row["new_raw"]
        if raw is not None and raw < row["floor_rate"] - _CORE4_FLOOR_EPS:
            raw_below_floor += 1

    criteria = {
        "sample_sufficient": n >= CORE4_FLOOR_MIN_PROMOTION_SAMPLES and invalid_count == 0,
        "abs_error": bool(error_ci["mean"] < 0.0 and error_ci["upper"] <= 0.0 + _CORE4_FLOOR_EPS),
        "hit_rate": bool(hit_ci["lower"] * 100.0 >= CORE4_FLOOR_HIT_DIFF_MIN_PP - _CORE4_FLOOR_EPS),
        "coverage": bool(new_coverage >= CORE4_FLOOR_MIN_COVERAGE - _CORE4_FLOOR_EPS),
        "width": bool(width_ratio <= CORE4_FLOOR_MAX_WIDTH_RATIO + _CORE4_FLOOR_EPS),
        "below_floor_zero": bool(
            below_floor_point == 0 and below_floor_low == 0 and raw_below_floor == 0
        ),
    }
    reasons = [name for name, passed in criteria.items() if not passed]
    if invalid_count:
        reasons.append("invalid_records")
    if n < CORE4_FLOOR_MIN_PROMOTION_SAMPLES:
        status = "wait"
    elif all(criteria.values()) and invalid_count == 0:
        status = "promote"
    else:
        status = "reject"

    return {
        "status": status,
        "metrics": {
            "n": n,
            "invalid_count": invalid_count,
            "base_abs_error_mean": float(base_err.mean()),
            "new_abs_error_mean": float(new_err.mean()),
            "abs_error_diff_mean": float(error_ci["mean"]),
            "abs_error_diff_ci_low": float(error_ci["lower"]),
            "abs_error_diff_ci_high": float(error_ci["upper"]),
            "base_hit_rate": float(base_hit.mean()),
            "new_hit_rate": float(new_hit.mean()),
            "hit_diff_pp": float(hit_ci["mean"] * 100.0),
            "hit_diff_pp_ci_low": float(hit_ci["lower"] * 100.0),
            "hit_diff_pp_ci_high": float(hit_ci["upper"] * 100.0),
            "new_coverage": new_coverage,
            "base_mean_width": base_mean_width,
            "new_mean_width": new_mean_width,
            "width_ratio": width_ratio,
            "below_floor_point_count": below_floor_point,
            "below_floor_low_count": below_floor_low,
            "raw_below_floor_count": raw_below_floor,
        },
        "criteria": criteria,
        "reasons": reasons,
    }


def record_core4_floor_retrain_audit(
    *,
    version: str,
    result: str,
    action: str,
    audit_path: Path | str | None = None,
    rejection_reasons: Iterable[str] | None = None,
    details: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """코어4 하한율 모델 재학습·승격·롤백을 기존 승격 감사 원장에 남깁니다."""
    from src.ml.floor_excess_model import CORE4_FLOOR_MODEL_ID

    path = Path(audit_path) if audit_path is not None else promotion.AUDIT_LOG_PATH
    return promotion.append_promotion_audit(
        model_name=CORE4_FLOOR_MODEL_ID,
        version=version,
        result=result,
        rejection_reasons=list(rejection_reasons or []),
        action=action,
        details=details,
        audit_log_path=path,
    )
