"""4개 업종 하한율 모델(servc_core4_floor_v1)의 예측 구간 적중률 일일 감시.

- 학습 종료 시각(`training_cutoff`) 뒤에 개찰된 공고만 표본으로 쓴다.
- 예측 전에 4개 업종·하한율 보유 대상 공고만 골라 예측한다.
- 새 모델이 실제로 예측에 쓰인 공고만 표본에 넣는다(`model_id` 와 `fallback_used`).
- 기관 이력 특징은 개찰일 이전 값만 쓰는 `auto_promotion.resolve_asof_overrides` 를 쓴다.
- 화면에 보이는 값을 기준으로 `rate_low <= 실제 <= rate_high` 를 허용 오차 없이 센다.
- 최근 개찰 300건 이동 창, 최소 200건, 포함률 88% 미만이면 경고한다. 경고만 하고
  모델을 자동으로 끄지 않는다. 같은 상태가 이어지면 상태가 바뀔 때와 7일마다만 알린다.
- 모델 미설치·메타데이터 오류·감시 예외·대상 예측 대부분 실패도 상태 파일에 남기고
  같은 억제 규칙으로 알린다. 표본이 아직 덜 쌓인 정상 부족은 알리지 않는다.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from pathlib import Path
from typing import Any

from sqlalchemy import and_, func, or_, select

from src.app.core import config as app_config
from src.app.core.observability import traced_worker_task
from src.app.core.timeutil import kst_now
from src.app.models.bids import BidAnnouncement, BidResult
from src.app.services.bid_queries import license_match_clause
from src.ml import auto_promotion, floor_excess_model
from src.ml.serving_tree import resolve_serving_tree

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
CORE4_FLOOR_MODEL_ID = "servc_core4_floor_v1"
CATEGORY_CODE = "Servc"

WINDOW_SIZE = 300
MIN_SAMPLE_SIZE = 200
COVERAGE_THRESHOLD = 0.88
COVERAGE_THRESHOLD_FRACTION = Fraction(88, 100)
ALERT_REPEAT_INTERVAL = timedelta(days=7)
CANDIDATE_BATCH_SIZE = 200
PREDICTION_FAILURE_MIN_ATTEMPTS = 20
PREDICTION_FAILURE_RATIO = 0.5

ALERTABLE_STATUSES = frozenset(
    {"below_threshold", "model_unavailable", "prediction_failing", "monitor_error"}
)

DEFAULT_STATE_PATH = PROJECT_ROOT / "data" / "core4_floor_monitor" / "state.json"
STATE_SCHEMA_VERSION = 1

# 워커 컨테이너는 TZ=Asia/Seoul 이므로 아래 값은 KST 기준이다.
CORE4_FLOOR_COVERAGE_MONITOR_TIMEZONE = "Asia/Seoul"
CORE4_FLOOR_COVERAGE_MONITOR_HOUR = 5
CORE4_FLOOR_COVERAGE_MONITOR_MINUTE = 37
CORE4_FLOOR_COVERAGE_MONITOR_JOB_TIMEOUT_SECONDS = 10800

PredictFn = Callable[[Any, int, dict[str, Any]], dict[str, Any]]


def core4_floor_flag_enabled() -> bool:
    return bool(getattr(app_config, "ML_CORE4_FLOOR_MODEL_ENABLED", False))


def default_state_path() -> Path:
    return DEFAULT_STATE_PATH


def _to_kst_naive(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value
    return value.astimezone(UTC).replace(tzinfo=None) + timedelta(hours=9)


def _parse_datetime(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return _to_kst_naive(value)
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    return _to_kst_naive(parsed)


def resolve_serving_training_cutoff(
    model_root: Path | str | None = None,
    *,
    model_id: str = CORE4_FLOOR_MODEL_ID,
) -> tuple[datetime | None, bool, str | None]:
    """서빙 세대 metadata.json 의 training_cutoff 를 KST naive 시각으로 읽는다."""
    root = Path(model_root) if model_root is not None else Path(app_config.settings.MODEL_FILES_DIR)
    slot = root / model_id
    tree = resolve_serving_tree(slot)
    metadata_path = tree / "metadata.json"
    if not metadata_path.is_file():
        return None, False, "model_not_installed"
    try:
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        logger.warning("서빙 메타데이터를 읽지 못했습니다: %s", metadata_path, exc_info=True)
        return None, True, "metadata_unreadable"
    raw_cutoff = metadata.get("training_cutoff") if isinstance(metadata, dict) else None
    cutoff = _parse_datetime(raw_cutoff)
    if cutoff is None:
        return None, True, "training_cutoff_missing"
    return cutoff, True, None


def _decimal_value(value: Any) -> Decimal | None:
    if value is None:
        return None
    try:
        parsed = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return None
    if not parsed.is_finite():
        return None
    return parsed


def screen_interval_covered(actual_rate: Any, rate_low: Any, rate_high: Any) -> bool:
    """화면 값 기준 포함 여부. 경계값을 포함하고 허용 오차를 두지 않는다."""
    actual = _decimal_value(actual_rate)
    low = _decimal_value(rate_low)
    high = _decimal_value(rate_high)
    if actual is None or low is None or high is None:
        return False
    return low <= actual <= high


def classify_status(
    hits: int,
    sample_count: int,
    *,
    min_sample_size: int = MIN_SAMPLE_SIZE,
    threshold: Fraction = COVERAGE_THRESHOLD_FRACTION,
) -> str:
    if sample_count < min_sample_size:
        return "insufficient_sample"
    return "below_threshold" if Fraction(hits, sample_count) < threshold else "ok"


def _empty_report(now: datetime) -> dict[str, Any]:
    return {
        "model_id": CORE4_FLOOR_MODEL_ID,
        "evaluated_at": now.isoformat(),
        "status": "insufficient_sample",
        "reason": None,
        "coverage": None,
        "threshold": COVERAGE_THRESHOLD,
        "window_size": WINDOW_SIZE,
        "min_sample_size": MIN_SAMPLE_SIZE,
        "sample_count": 0,
        "hit_count": 0,
        "candidate_count": 0,
        "target_count": 0,
        "non_target_count": 0,
        "excluded_count": 0,
        "excluded_reasons": {},
        "prediction_attempt_count": 0,
        "prediction_failure_count": 0,
        "prediction_failure_ratio": 0.0,
        "api_error_count": 0,
        "unused_model_count": 0,
        "missing_interval_count": 0,
        "period": {"start": None, "end": None},
        "avg_width": None,
        "avg_error": None,
        "training_cutoff": None,
        "model_installed": False,
        "latest_result_opened_at": None,
        "error_type": None,
        "error": None,
        "scan_elapsed_ms": 0.0,
        "query_elapsed_ms": 0.0,
        "applicability_elapsed_ms": 0.0,
        "asof_elapsed_ms": 0.0,
        "predict_elapsed_ms": 0.0,
        "evaluation_elapsed_ms": 0.0,
    }


def _error_report(now: datetime, exc: BaseException) -> dict[str, Any]:
    report = _empty_report(now)
    report.update(
        status="monitor_error",
        reason="monitor_exception",
        error_type=type(exc).__name__,
        error=str(exc)[:500],
    )
    return report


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


def _default_predict_fn(session: Any, bid_id: int, overrides: dict[str, Any]) -> dict[str, Any]:
    """운영 예측 경로를 그대로 호출해 화면에 나오는 rate_low/rate_high 를 얻는다.

    익명 쿼터 제한기는 운영 Redis 에 쓰므로 이 감시 경로에서는 끈다. AS OF 기관 이력
    주입은 auto_promotion 과 같은 방식으로 특징 생성 직전에만 적용한다. 이 함수는
    전체 감시 작업이 heavy_task_guard 안에서 실행될 때만 호출된다.
    """
    from src.app.api.v1 import predictions as predictions_module
    from src.app.schemas.predictions import PredictPriceRequest

    module: Any = predictions_module
    original_build = module.build_feature_dict
    original_quota = module.enforce_anonymous_api_quota

    def _injected_build(request_data: dict[str, Any], session_arg: Any = None) -> dict[str, Any]:
        payload = {**request_data, **(overrides or {})}
        return original_build(payload, session_arg)

    module.build_feature_dict = _injected_build
    module.enforce_anonymous_api_quota = lambda request, user: None
    try:
        response = module.predict_price_api(
            PredictPriceRequest(bid_id=int(bid_id), user_price="0"),
            _predict_request(),
            db=session,
        )
        return response.model_dump(mode="json")
    except Exception as exc:
        detail = getattr(exc, "detail", None)
        error_code = type(exc).__name__
        if isinstance(detail, dict) and detail.get("code"):
            error_code = str(detail["code"])
        return {"error": f"{type(exc).__name__}: {exc}", "error_code": error_code}
    finally:
        module.build_feature_dict = original_build
        module.enforce_anonymous_api_quota = original_quota


def _candidate_row_stmt(
    cutoff: datetime,
    cursor: tuple[datetime, int] | None,
    batch_size: int,
) -> Any:
    stmt = (
        select(
            BidAnnouncement.id,
            BidResult.sucsf_bid_rate,
            BidResult.rl_openg_dt,
            BidAnnouncement.openg_dt,
            BidAnnouncement.dminstt_nm,
            BidAnnouncement.raw_data,
            BidAnnouncement.bid_ntce_no,
            BidAnnouncement.bid_ntce_ord,
            BidAnnouncement.category,
        )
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
            BidAnnouncement.category == CATEGORY_CODE,
            BidResult.sucsf_bid_rate.isnot(None),
            BidResult.sucsf_bid_rate >= auto_promotion.MIN_WINNING_RATE,
            BidResult.sucsf_bid_rate <= auto_promotion.MAX_WINNING_RATE,
            BidResult.rl_openg_dt.isnot(None),
            BidResult.rl_openg_dt > cutoff,
            license_match_clause(
                floor_excess_model.core4_industry_codes(),
                bid_ntce_no_column=BidAnnouncement.bid_ntce_no,
                bid_ntce_ord_column=BidAnnouncement.bid_ntce_ord,
            ),
        )
    )
    if cursor is not None:
        cursor_dt, cursor_id = cursor
        stmt = stmt.where(
            or_(
                BidResult.rl_openg_dt < cursor_dt,
                and_(BidResult.rl_openg_dt == cursor_dt, BidAnnouncement.id < cursor_id),
            )
        )
    return stmt.order_by(BidResult.rl_openg_dt.desc(), BidAnnouncement.id.desc()).limit(batch_size)


def _latest_result_opened_at(session: Any) -> str | None:
    try:
        stmt = select(func.max(BidResult.rl_openg_dt)).where(
            BidResult.category == CATEGORY_CODE,
            BidResult.rl_openg_dt.isnot(None),
        )
        latest = session.execute(stmt).scalar()
    except Exception:
        logger.warning("최근 개찰 결과 시각 조회 실패", exc_info=True)
        return None
    if isinstance(latest, datetime):
        return latest.isoformat()
    return str(latest) if latest is not None else None


def _is_target_row(session: Any, row: Any) -> bool:
    return floor_excess_model.core4_floor_applicable(
        category=row[8],
        raw_data=row[5],
        db=session,
        bid_ntce_no=row[6],
        bid_ntce_ord=row[7],
    )


def _report_from_candidates(
    session: Any,
    *,
    cutoff: datetime,
    now: datetime,
    predict_fn: PredictFn | None,
    asof_fn: Callable[..., dict[str, Any] | None] | None,
    window_size: int,
    min_sample_size: int,
    batch_size: int,
) -> dict[str, Any]:
    predictor = predict_fn or _default_predict_fn
    window: list[dict[str, Any]] = []
    candidate_count = 0
    target_count = 0
    non_target_count = 0
    excluded_reasons: dict[str, int] = {}
    excluded_count = 0
    baseline_api_errors = 0
    baseline_unused_model = 0
    baseline_missing_interval = 0
    prediction_attempt_count = 0
    prediction_failure_count = 0
    cursor: tuple[datetime, int] | None = None
    scan_started = time.perf_counter()
    query_elapsed = 0.0
    applicability_elapsed = 0.0
    asof_elapsed = 0.0
    predict_elapsed = 0.0
    early_failure = False

    while len(window) < window_size and not early_failure:
        query_started = time.perf_counter()
        rows = session.execute(_candidate_row_stmt(cutoff, cursor, batch_size)).all()
        query_elapsed += time.perf_counter() - query_started
        if not rows:
            break
        candidate_count += len(rows)

        applicability_started = time.perf_counter()
        target_samples: list[dict[str, Any]] = []
        for row in rows:
            if not _is_target_row(session, row):
                non_target_count += 1
                continue
            target_count += 1
            opened = row[2]
            opened_dt = _to_kst_naive(opened) if isinstance(opened, datetime) else None
            target_samples.append(
                {
                    "bid_id": int(row[0]),
                    "actual_rate": row[1],
                    "opened_at": opened_dt.isoformat() if opened_dt is not None else None,
                    "openg_dt": row[3].isoformat() if isinstance(row[3], datetime) else row[3],
                    "institution_name": str(row[4] or ""),
                }
            )
        applicability_elapsed += time.perf_counter() - applicability_started

        if target_samples:
            asof_started = time.perf_counter()
            overrides_by_bid, _excluded, reason_counts = auto_promotion.resolve_asof_overrides(
                session,
                target_samples,
                category_code=CATEGORY_CODE,
                asof_fn=asof_fn,
            )
            asof_elapsed += time.perf_counter() - asof_started
            for count in reason_counts.values():
                excluded_count += count
            for reason, count in reason_counts.items():
                excluded_reasons[reason] = excluded_reasons.get(reason, 0) + count

            for sample in target_samples:
                if len(window) >= window_size:
                    break
                bid_id = int(sample["bid_id"])
                overrides = overrides_by_bid.get(bid_id)
                if overrides is None:
                    continue
                started = time.perf_counter()
                prediction = predictor(session, bid_id, overrides)
                predict_elapsed += time.perf_counter() - started
                prediction_attempt_count += 1
                failure_reason: str | None = None
                if not isinstance(prediction, dict) or prediction.get("error"):
                    baseline_api_errors += 1
                    failure_reason = "api_error"
                elif prediction.get("model_id") != CORE4_FLOOR_MODEL_ID or bool(
                    prediction.get("fallback_used")
                ):
                    baseline_unused_model += 1
                    failure_reason = "unused_model"
                else:
                    rate_low = prediction.get("rate_low")
                    rate_high = prediction.get("rate_high")
                    predicted_rate = prediction.get("prediction_rate")
                    if rate_low is None or rate_high is None or predicted_rate is None:
                        baseline_missing_interval += 1
                        failure_reason = "missing_interval"
                    else:
                        actual = sample["actual_rate"]
                        hit = screen_interval_covered(actual, rate_low, rate_high)
                        try:
                            width = float(rate_high) - float(rate_low)
                            error = abs(float(predicted_rate) - float(actual))
                        except (TypeError, ValueError):
                            baseline_missing_interval += 1
                            failure_reason = "missing_interval"
                        else:
                            window.append(
                                {
                                    "opened_at": sample["opened_at"],
                                    "hit": hit,
                                    "width": width,
                                    "error": error,
                                }
                            )
                if failure_reason is not None:
                    prediction_failure_count += 1
                if (
                    prediction_attempt_count >= PREDICTION_FAILURE_MIN_ATTEMPTS
                    and prediction_failure_count / prediction_attempt_count
                    >= PREDICTION_FAILURE_RATIO
                ):
                    early_failure = True
                    break

        if early_failure or len(window) >= window_size:
            break
        if len(rows) < batch_size:
            break
        last_row = rows[-1]
        if not isinstance(last_row[2], datetime):
            break
        cursor = (_to_kst_naive(last_row[2]), int(last_row[0]))

    scan_elapsed = time.perf_counter() - scan_started
    hit_count = sum(1 for item in window if item["hit"])
    sample_count = len(window)
    failure_ratio = (
        prediction_failure_count / prediction_attempt_count if prediction_attempt_count else 0.0
    )
    if prediction_attempt_count and failure_ratio >= PREDICTION_FAILURE_RATIO:
        status = "prediction_failing"
        outcome_reason: str | None = "prediction_failures"
    else:
        status = classify_status(hit_count, sample_count, min_sample_size=min_sample_size)
        outcome_reason = "coverage_below_threshold" if status == "below_threshold" else None
    coverage = round(float(Fraction(hit_count, sample_count)), 6) if sample_count else None
    avg_width = (
        round(sum(item["width"] for item in window) / sample_count, 4) if sample_count else None
    )
    avg_error = (
        round(sum(item["error"] for item in window) / sample_count, 4) if sample_count else None
    )
    opened_strs = [item["opened_at"] for item in window if item["opened_at"]]
    period = {
        "start": min(opened_strs) if opened_strs else None,
        "end": max(opened_strs) if opened_strs else None,
    }
    return {
        "model_id": CORE4_FLOOR_MODEL_ID,
        "evaluated_at": now.isoformat(),
        "status": status,
        "reason": outcome_reason,
        "coverage": coverage,
        "threshold": COVERAGE_THRESHOLD,
        "window_size": window_size,
        "min_sample_size": min_sample_size,
        "sample_count": sample_count,
        "hit_count": hit_count,
        "candidate_count": candidate_count,
        "target_count": target_count,
        "non_target_count": non_target_count,
        "excluded_count": excluded_count,
        "excluded_reasons": excluded_reasons,
        "prediction_attempt_count": prediction_attempt_count,
        "prediction_failure_count": prediction_failure_count,
        "prediction_failure_ratio": round(failure_ratio, 6),
        "api_error_count": baseline_api_errors,
        "unused_model_count": baseline_unused_model,
        "missing_interval_count": baseline_missing_interval,
        "period": period,
        "avg_width": avg_width,
        "avg_error": avg_error,
        "training_cutoff": cutoff.isoformat(),
        "model_installed": True,
        "latest_result_opened_at": None,
        "error_type": None,
        "error": None,
        "scan_elapsed_ms": round(scan_elapsed * 1000.0, 3),
        "query_elapsed_ms": round(query_elapsed * 1000.0, 3),
        "applicability_elapsed_ms": round(applicability_elapsed * 1000.0, 3),
        "asof_elapsed_ms": round(asof_elapsed * 1000.0, 3),
        "predict_elapsed_ms": round(predict_elapsed * 1000.0, 3),
        "evaluation_elapsed_ms": round(scan_elapsed * 1000.0, 3),
    }


def evaluate_core4_floor_coverage(
    session: Any,
    *,
    now: datetime | None = None,
    training_cutoff: datetime | None = None,
    predict_fn: PredictFn | None = None,
    asof_fn: Callable[..., dict[str, Any] | None] | None = None,
    model_root: Path | str | None = None,
    window_size: int = WINDOW_SIZE,
    min_sample_size: int = MIN_SAMPLE_SIZE,
    batch_size: int = CANDIDATE_BATCH_SIZE,
) -> dict[str, Any]:
    now = now or kst_now()
    report = _empty_report(now)
    report["window_size"] = window_size
    report["min_sample_size"] = min_sample_size
    cutoff = training_cutoff
    if cutoff is None:
        cutoff, installed, reason = resolve_serving_training_cutoff(model_root)
        report["model_installed"] = installed
        if cutoff is None:
            report["status"] = "model_unavailable"
            report["reason"] = reason or "training_cutoff_missing"
            report["latest_result_opened_at"] = _latest_result_opened_at(session)
            return report
    report["model_installed"] = True
    if cutoff.tzinfo is not None:
        cutoff = _to_kst_naive(cutoff)
    return _report_from_candidates(
        session,
        cutoff=cutoff,
        now=now,
        predict_fn=predict_fn,
        asof_fn=asof_fn,
        window_size=window_size,
        min_sample_size=min_sample_size,
        batch_size=batch_size,
    )


def _evaluate_in_new_session(now: datetime) -> dict[str, Any]:
    try:
        from src.app.core.db import SessionLocal

        session = SessionLocal()
    except Exception as exc:
        logger.exception("감시 DB 세션을 열지 못했습니다")
        return _error_report(now, exc)
    try:
        return evaluate_core4_floor_coverage(session, now=now)
    except Exception as exc:
        logger.exception("4개 업종 하한율 모델 적중률 감시 평가 실패")
        return _error_report(now, exc)
    finally:
        try:
            session.close()
        except Exception:
            logger.warning("감시 DB 세션 종료 실패", exc_info=True)


def decide_notification(
    previous_state: dict[str, Any] | None,
    report: dict[str, Any],
    now: datetime,
) -> dict[str, Any]:
    previous = previous_state or {}
    status = str(report.get("status") or "")
    last_status = previous.get("last_notified_status")
    last_at = _parse_datetime(previous.get("last_notified_at"))
    if status in ALERTABLE_STATUSES:
        if last_status != status:
            return {
                "notify": True,
                "kind": "warning",
                "reason": "state_changed",
                "suppressed": False,
            }
        if last_at is None or now - last_at >= ALERT_REPEAT_INTERVAL:
            return {
                "notify": True,
                "kind": "warning",
                "reason": "repeat_interval",
                "suppressed": False,
            }
        return {
            "notify": False,
            "kind": "warning",
            "reason": "repeat_suppressed",
            "suppressed": True,
        }
    if status == "ok":
        if last_status in ALERTABLE_STATUSES:
            return {"notify": True, "kind": "recovery", "reason": "recovered", "suppressed": False}
        return {"notify": False, "kind": None, "reason": "healthy", "suppressed": False}
    return {"notify": False, "kind": None, "reason": status or "unknown", "suppressed": False}


def build_next_state(
    previous_state: dict[str, Any] | None,
    report: dict[str, Any],
    now: datetime,
    *,
    notified: bool,
    notification_reason: str | None,
) -> dict[str, Any]:
    previous = previous_state or {}
    state: dict[str, Any] = {
        "schema_version": STATE_SCHEMA_VERSION,
        **report,
        "last_notified_at": previous.get("last_notified_at"),
        "last_notified_status": previous.get("last_notified_status"),
        "last_notification_reason": previous.get("last_notification_reason"),
    }
    if notified:
        state["last_notified_at"] = now.isoformat()
        state["last_notified_status"] = report.get("status")
        state["last_notification_reason"] = notification_reason
    return state


def _disable_line() -> str:
    return (
        "비활성화: ML_CORE4_FLOOR_MODEL_ENABLED=false 로 새 모델 스위치를 끄면 "
        "이 감시와 알림도 멈춥니다."
    )


def format_alert(report: dict[str, Any], decision: dict[str, Any]) -> tuple[str, list[str]]:
    status = str(report.get("status") or "")
    recovery = decision.get("kind") == "recovery"
    if recovery:
        coverage = report.get("coverage")
        coverage_text = f"{float(coverage) * 100:.2f}%" if coverage is not None else "계산 불가"
        period = report.get("period") or {}
        title = "4개 업종 하한율 모델 예측 구간 적중률 회복"
        lines = [
            f"모델: {CORE4_FLOOR_MODEL_ID}",
            (
                f"예측 구간 적중률: {coverage_text} "
                f"({report.get('hit_count', 0)}/{report.get('sample_count', 0)}건), "
                "기준 88% 이상 회복"
            ),
            (
                f"표본: 최근 개찰 {report.get('sample_count', 0)}건 "
                f"(이동 창 {report.get('window_size')}건, 최소 {report.get('min_sample_size')}건)"
            ),
            f"기간: {period.get('start')} ~ {period.get('end')}",
            (f"평균 구간 폭: {report.get('avg_width')}%p, 평균 오차: {report.get('avg_error')}%p"),
            _disable_line(),
        ]
        return title, lines

    if status == "below_threshold":
        coverage = report.get("coverage")
        coverage_text = f"{float(coverage) * 100:.2f}%" if coverage is not None else "계산 불가"
        period = report.get("period") or {}
        title = "4개 업종 하한율 모델 예측 구간 적중률 경고"
        lines = [
            f"모델: {CORE4_FLOOR_MODEL_ID}",
            (
                f"예측 구간 적중률: {coverage_text} "
                f"({report.get('hit_count', 0)}/{report.get('sample_count', 0)}건), 기준 88% 미만"
            ),
            (
                f"표본: 최근 개찰 {report.get('sample_count', 0)}건 "
                f"(이동 창 {report.get('window_size')}건, 최소 {report.get('min_sample_size')}건)"
            ),
            f"기간: {period.get('start')} ~ {period.get('end')}",
            (f"평균 구간 폭: {report.get('avg_width')}%p, 평균 오차: {report.get('avg_error')}%p"),
            _disable_line(),
        ]
        return title, lines

    if status == "model_unavailable":
        title = "4개 업종 하한율 모델 예측 구간 감시 경고 (모델 사용 불가)"
        lines = [
            f"모델: {CORE4_FLOOR_MODEL_ID}",
            f"상태: {status}, 사유: {report.get('reason')}",
            f"모델 설치: {report.get('model_installed')}, 학습 종료 시각: {report.get('training_cutoff')}",
            f"최근 개찰 결과 시각: {report.get('latest_result_opened_at')}",
            f"표본: {report.get('sample_count', 0)}건",
            _disable_line(),
        ]
        return title, lines

    if status == "prediction_failing":
        title = "4개 업종 하한율 모델 예측 구간 감시 경고 (예측 실패)"
        period = report.get("period") or {}
        lines = [
            f"모델: {CORE4_FLOOR_MODEL_ID}",
            (
                f"예측 실패: {report.get('prediction_failure_count', 0)}/"
                f"{report.get('prediction_attempt_count', 0)}건 "
                f"({float(report.get('prediction_failure_ratio') or 0.0) * 100:.2f}%)"
            ),
            (
                f"실패 유형: api_error={report.get('api_error_count', 0)}, "
                f"unused_model={report.get('unused_model_count', 0)}, "
                f"missing_interval={report.get('missing_interval_count', 0)}"
            ),
            (
                f"후보 {report.get('candidate_count', 0)}건 중 대상 {report.get('target_count', 0)}건, "
                f"표본 {report.get('sample_count', 0)}건"
            ),
            f"기간: {period.get('start')} ~ {period.get('end')}",
            "기준 적중률: 88% (표본 부족 경고와 별개로 예측 실패를 알립니다)",
            _disable_line(),
        ]
        return title, lines

    if status == "monitor_error":
        title = "4개 업종 하한율 모델 예측 구간 감시 실패"
        lines = [
            f"모델: {CORE4_FLOOR_MODEL_ID}",
            f"오류 유형: {report.get('error_type')}",
            f"오류: {report.get('error')}",
            "상태 파일에 모니터 오류 상태를 기록했습니다.",
            _disable_line(),
        ]
        return title, lines

    title = "4개 업종 하한율 모델 예측 구간 감시 알림"
    lines = [f"모델: {CORE4_FLOOR_MODEL_ID}", f"상태: {status}", _disable_line()]
    return title, lines


def load_state(state_path: Path | str) -> dict[str, Any]:
    path = Path(state_path)
    if not path.is_file():
        return {}
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        logger.warning("감시 상태 파일을 읽지 못했습니다: %s", path, exc_info=True)
        return {}
    return loaded if isinstance(loaded, dict) else {}


def write_state(state_path: Path | str, state: dict[str, Any]) -> None:
    path = Path(state_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    temporary.write_text(
        json.dumps(state, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, path)


def run_core4_floor_coverage_monitor(
    session: Any = None,
    *,
    now: datetime | None = None,
    state_path: Path | str | None = None,
    predict_fn: PredictFn | None = None,
    asof_fn: Callable[..., dict[str, Any] | None] | None = None,
    model_root: Path | str | None = None,
    notify_fn: Callable[[str, list[str]], None] | None = None,
    persist_state: bool = True,
    window_size: int = WINDOW_SIZE,
    min_sample_size: int = MIN_SAMPLE_SIZE,
    training_cutoff: datetime | None = None,
) -> dict[str, Any]:
    if not core4_floor_flag_enabled():
        return {"status": "skipped", "reason": "disabled"}
    now = now or kst_now()
    path = Path(state_path) if state_path is not None else default_state_path()
    previous = load_state(path)
    owns_session = session is None
    if owns_session:
        try:
            from src.app.core.db import SessionLocal

            session = SessionLocal()
        except Exception as exc:
            logger.exception("감시 DB 세션을 열지 못했습니다")
            report = _error_report(now, exc)
            session = None
    else:
        report = None
    if session is not None:
        try:
            report = evaluate_core4_floor_coverage(
                session,
                now=now,
                training_cutoff=training_cutoff,
                predict_fn=predict_fn,
                asof_fn=asof_fn,
                model_root=model_root,
                window_size=window_size,
                min_sample_size=min_sample_size,
            )
        except Exception as exc:
            logger.exception("4개 업종 하한율 모델 적중률 감시 평가 실패")
            report = _error_report(now, exc)
        finally:
            if owns_session:
                session.close()
    assert report is not None
    decision = decide_notification(previous, report, now)
    notified = False
    if decision["notify"] and notify_fn is not None:
        title, lines = format_alert(report, decision)
        try:
            notify_fn(title, lines)
            notified = True
        except Exception:
            logger.exception("4개 업종 하한율 모델 적중률 감시 알림 발신 실패")
    state = build_next_state(
        previous,
        report,
        now,
        notified=notified,
        notification_reason=decision["reason"],
    )
    if persist_state:
        write_state(path, state)
    return {**state, "alert": decision, "notified": notified}


@traced_worker_task
async def core4_floor_coverage_monitor_task(ctx: dict[str, Any]) -> dict[str, Any]:
    """새 모델 예측 구간 적중률을 매일 계산하고 필요할 때만 경고한다.

    자동 승격과 같은 heavy_task_guard 를 잡아 두 작업의 예측 특징 주입이 절대
    동시에 실행되지 않게 한다.
    """
    if not core4_floor_flag_enabled():
        return {"status": "skipped", "reason": "disabled"}

    from src.tasks.worker import heavy_task_guard

    async with heavy_task_guard("core4_floor_coverage_monitor_task"):
        now = kst_now()
        state_path = default_state_path()
        previous = await asyncio.to_thread(load_state, state_path)
        report = await asyncio.to_thread(_evaluate_in_new_session, now)
        decision = decide_notification(previous, report, now)
        notified = False
        if decision["notify"]:
            title, lines = format_alert(report, decision)
            try:
                from src.tasks.notifier import notify

                await notify(title, lines, level="warning")
                notified = True
            except Exception:
                logger.exception("4개 업종 하한율 모델 적중률 감시 알림 발신 실패")
        state = build_next_state(
            previous,
            report,
            now,
            notified=notified,
            notification_reason=decision["reason"],
        )
        try:
            await asyncio.to_thread(write_state, state_path, state)
        except Exception as exc:
            logger.exception("4개 업종 하한율 모델 적중률 감시 상태 기록 실패")
            return {
                "status": "monitor_error",
                "error_type": type(exc).__name__,
                "error": str(exc),
                "alert": decision,
                "notified": notified,
            }
        return {**state, "alert": decision, "notified": notified}
