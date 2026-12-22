"""판정 엔진의 승격 버전 결과 분포를 주간 단위로 감시한다."""

from __future__ import annotations

import json
import os
import tempfile
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import and_, inspect, select
from sqlalchemy.orm import Session

from src.app.models.attachments import BidRiskFinding
from src.app.models.bids import BidAnnouncement
from src.app.models.method_reclass import NoticeMethodReclassification
from src.app.services import method_reclass_rules
from src.app.services.copilot import risk_scan
from src.ml.drift_verdict import apply_drift_persistence
from src.ml.psi import (
    DEFAULT_MIN_SAMPLES,
    DEFAULT_PSI_THRESHOLD,
    InsufficientSampleError,
    calculate_categorical_psi,
)

WINDOW_DAYS = 7
BASELINE_WEEKS = 4
PSI_THRESHOLD = DEFAULT_PSI_THRESHOLD
RATE_INCREASE_THRESHOLD = 0.05
PERSISTENCE_WINDOWS = 2


def _window_bounds(evaluation_end: datetime) -> tuple[datetime, datetime, datetime]:
    window_start = evaluation_end - timedelta(days=WINDOW_DAYS)
    baseline_start = window_start - timedelta(weeks=BASELINE_WEEKS)
    return baseline_start, window_start, evaluation_end


def _has_announcement_table(session: Session) -> bool:
    return inspect(session.get_bind()).has_table(BidAnnouncement.__tablename__)


def _announcement_keys(start: datetime, end: datetime) -> Any:
    """공고 시각 범위에 든 공고 키만 추린다. bid_ntce_dt 인덱스를 사용한다."""
    return (
        select(
            BidAnnouncement.bid_ntce_no.label("bid_ntce_no"),
            BidAnnouncement.bid_ntce_ord.label("bid_ntce_ord"),
        )
        .where(
            BidAnnouncement.bid_ntce_dt >= start,
            BidAnnouncement.bid_ntce_dt < end,
        )
        .distinct()
        .subquery()
    )


def _eligibility_rows(
    session: Session,
    start: datetime,
    end: datetime,
) -> list[tuple[str, str | None]]:
    # 공고 시각으로 창을 나눠야 규칙 버전을 올린 직후 전량 재판정한 행도
    # 직전 기준선과 현재 창에 각각 들어가 드리프트를 잴 수 있다.
    if _has_announcement_table(session):
        announcements = _announcement_keys(start, end)
        statement = (
            select(
                NoticeMethodReclassification.verdict,
                NoticeMethodReclassification.rule_key,
            )
            .join(
                announcements,
                and_(
                    NoticeMethodReclassification.bid_ntce_no == announcements.c.bid_ntce_no,
                    NoticeMethodReclassification.bid_ntce_ord == announcements.c.bid_ntce_ord,
                ),
            )
            .where(
                NoticeMethodReclassification.rule_version == method_reclass_rules.RULE_VERSION,
                NoticeMethodReclassification.rule_key.is_not(None),
            )
        )
    else:
        # 레거시 시험 스키마에는 공고 테이블이 없다.
        statement = (
            select(
                NoticeMethodReclassification.verdict,
                NoticeMethodReclassification.rule_key,
            )
            .where(
                NoticeMethodReclassification.rule_version == method_reclass_rules.RULE_VERSION,
                NoticeMethodReclassification.rule_key.is_not(None),
                NoticeMethodReclassification.judged_at >= start,
                NoticeMethodReclassification.judged_at < end,
            )
            .order_by(NoticeMethodReclassification.judged_at, NoticeMethodReclassification.id)
        )
    return [(str(verdict), rule_key) for verdict, rule_key in session.execute(statement)]


def _risk_rows(session: Session, start: datetime, end: datetime) -> list[tuple[str, str]]:
    if _has_announcement_table(session):
        announcements = _announcement_keys(start, end)
        statement = (
            select(BidRiskFinding.clause, BidRiskFinding.level)
            .join(
                announcements,
                and_(
                    BidRiskFinding.bid_ntce_no == announcements.c.bid_ntce_no,
                    BidRiskFinding.bid_ntce_ord == announcements.c.bid_ntce_ord,
                ),
            )
            .where(BidRiskFinding.rule_version == risk_scan.RULE_VERSION)
        )
    else:
        statement = (
            select(BidRiskFinding.clause, BidRiskFinding.level)
            .where(
                BidRiskFinding.rule_version == risk_scan.RULE_VERSION,
                BidRiskFinding.created_at >= start,
                BidRiskFinding.created_at < end,
            )
            .order_by(BidRiskFinding.created_at, BidRiskFinding.id)
        )
    return [(str(clause), str(level)) for clause, level in session.execute(statement)]


def _psi_metric(
    expected_counts: Counter[str],
    actual_counts: Counter[str],
) -> dict[str, Any]:
    expected_total = sum(expected_counts.values())
    actual_total = sum(actual_counts.values())
    base = {
        "expected_count": expected_total,
        "actual_count": actual_total,
        "threshold": PSI_THRESHOLD,
    }
    if min(expected_total, actual_total) < DEFAULT_MIN_SAMPLES:
        return {
            **base,
            "status": "INSUFFICIENT_DATA",
            "psi": None,
            "drift_detected": False,
        }
    try:
        psi = calculate_categorical_psi(
            dict(expected_counts),
            dict(actual_counts),
            min_samples=DEFAULT_MIN_SAMPLES,
        )
    except InsufficientSampleError:
        return {
            **base,
            "status": "INSUFFICIENT_DATA",
            "psi": None,
            "drift_detected": False,
        }
    drift_detected = psi >= PSI_THRESHOLD
    return {
        **base,
        "status": "DRIFT_DETECTED" if drift_detected else "STABLE",
        "psi": psi,
        "drift_detected": drift_detected,
    }


def _ratio_metric(
    expected_ratio: float,
    actual_ratio: float,
    *,
    expected_count: int,
    actual_count: int,
) -> dict[str, Any]:
    base = {
        "expected_count": expected_count,
        "actual_count": actual_count,
        "expected_ratio": expected_ratio,
        "actual_ratio": actual_ratio,
        "increase": actual_ratio - expected_ratio,
        "threshold": RATE_INCREASE_THRESHOLD,
    }
    if min(expected_count, actual_count) < DEFAULT_MIN_SAMPLES:
        return {
            **base,
            "status": "INSUFFICIENT_DATA",
            "drift_detected": False,
        }
    drift_detected = actual_ratio - expected_ratio >= RATE_INCREASE_THRESHOLD - 1e-12
    return {
        **base,
        "status": "DRIFT_DETECTED" if drift_detected else "STABLE",
        "drift_detected": drift_detected,
    }


def _risk_metrics(
    expected_rows: list[tuple[str, str]],
    actual_rows: list[tuple[str, str]],
) -> dict[str, dict[str, Any]]:
    expected_by_clause: dict[str, Counter[str]] = {}
    actual_by_clause: dict[str, Counter[str]] = {}
    for clause, level in expected_rows:
        expected_by_clause.setdefault(clause, Counter())[level] += 1
    for clause, level in actual_rows:
        actual_by_clause.setdefault(clause, Counter())[level] += 1

    metrics: dict[str, dict[str, Any]] = {}
    clauses = sorted(set(expected_by_clause) | set(actual_by_clause))
    if not clauses:
        metrics["risk_clause_high_caution_ratio"] = _ratio_metric(
            0.0,
            0.0,
            expected_count=0,
            actual_count=0,
        )
    for clause in clauses:
        expected_counts = expected_by_clause.get(clause, Counter())
        actual_counts = actual_by_clause.get(clause, Counter())
        expected_total = sum(expected_counts.values())
        actual_total = sum(actual_counts.values())
        expected_warnings = expected_counts.get("high", 0) + expected_counts.get("caution", 0)
        actual_warnings = actual_counts.get("high", 0) + actual_counts.get("caution", 0)
        expected_ratio = expected_warnings / expected_total if expected_total else 0.0
        actual_ratio = actual_warnings / actual_total if actual_total else 0.0
        metrics[f"risk_clause_{clause}_high_caution_ratio"] = _ratio_metric(
            expected_ratio,
            actual_ratio,
            expected_count=expected_total,
            actual_count=actual_total,
        )
    return metrics


def build_drift_metrics(
    expected_eligibility: list[tuple[str, str | None]],
    actual_eligibility: list[tuple[str, str | None]],
    expected_risk: list[tuple[str, str]],
    actual_risk: list[tuple[str, str]],
) -> dict[str, dict[str, Any]]:
    """두 기간의 판정 분포를 비교해 지표별 드리프트 판정을 만든다."""
    expected_verdicts = Counter(verdict for verdict, _ in expected_eligibility)
    actual_verdicts = Counter(verdict for verdict, _ in actual_eligibility)
    expected_rule_keys = Counter(rule_key or "(none)" for _, rule_key in expected_eligibility)
    actual_rule_keys = Counter(rule_key or "(none)" for _, rule_key in actual_eligibility)

    metrics = {
        "eligibility_verdict_psi": _psi_metric(expected_verdicts, actual_verdicts),
        "eligibility_rule_key_psi": _psi_metric(expected_rule_keys, actual_rule_keys),
    }
    expected_total = sum(expected_verdicts.values())
    actual_total = sum(actual_verdicts.values())
    expected_undetermined = expected_verdicts.get("undetermined", 0)
    actual_undetermined = actual_verdicts.get("undetermined", 0)
    metrics["eligibility_undetermined_ratio"] = _ratio_metric(
        expected_undetermined / expected_total if expected_total else 0.0,
        actual_undetermined / actual_total if actual_total else 0.0,
        expected_count=expected_total,
        actual_count=actual_total,
    )
    metrics.update(_risk_metrics(expected_risk, actual_risk))
    return metrics


def summarize_metrics(metrics: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """지표별 판정에서 전체 판정과 알림 대상 목록을 만든다."""
    drift_features = [
        {"name": name, **metric}
        for name, metric in metrics.items()
        if metric.get("drift_detected") is True
    ]
    insufficient_features = [
        {"name": name, **metric}
        for name, metric in metrics.items()
        if metric.get("status") == "INSUFFICIENT_DATA"
    ]
    if drift_features:
        status = "DRIFT_DETECTED"
        overall_action = "TRIGGER_ALERT"
    elif insufficient_features:
        status = "INSUFFICIENT_DATA"
        overall_action = "INSUFFICIENT_DATA"
    else:
        status = "STABLE"
        overall_action = "NONE"
    return {
        "status": status,
        "overall_action": overall_action,
        "drift_features": drift_features,
        "insufficient_features": insufficient_features,
    }


def _read_state(state_path: Path) -> dict[str, Any]:
    if not state_path.exists():
        return {"version": 1, "windows": {}}
    payload = json.loads(state_path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict) or not isinstance(payload.get("windows"), dict):
        raise ValueError("판정 드리프트 상태 파일 형식이 올바르지 않습니다")
    return payload


def _write_state(state_path: Path, payload: dict[str, Any]) -> None:
    state_path.parent.mkdir(parents=True, exist_ok=True)
    temporary_name: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=state_path.parent,
            prefix=f".{state_path.name}.",
            suffix=".tmp",
            delete=False,
        ) as temporary:
            temporary_name = temporary.name
            json.dump(payload, temporary, ensure_ascii=False, indent=2, sort_keys=True)
            temporary.write("\n")
            temporary.flush()
            os.fsync(temporary.fileno())
        os.replace(temporary_name, state_path)
    finally:
        if temporary_name and os.path.exists(temporary_name):
            os.unlink(temporary_name)


def mark_alert_sent(state_path: Path, window_key: str) -> None:
    """해당 창의 알림 발신 사실을 상태 파일에 반영한다."""
    payload = _read_state(state_path)
    record = payload["windows"].get(window_key)
    if not isinstance(record, dict):
        raise KeyError(f"판정 드리프트 창 기록이 없습니다: {window_key}")
    record["alert_sent"] = True
    _write_state(state_path, payload)


def run_judge_drift_monitor(
    session: Session,
    state_path: Path,
    *,
    evaluation_end: datetime,
) -> dict[str, Any]:
    """현재 7일 창을 직전 4주 기준선과 비교하고 창 이력을 JSON에 기록한다."""
    baseline_start, window_start, window_end = _window_bounds(evaluation_end)
    window_key = window_end.isoformat()
    payload = _read_state(state_path)
    existing = payload["windows"].get(window_key)
    if isinstance(existing, dict):
        return {**existing, "already_processed": True}

    expected_eligibility = _eligibility_rows(session, baseline_start, window_start)
    actual_eligibility = _eligibility_rows(session, window_start, window_end)
    expected_risk = _risk_rows(session, baseline_start, window_start)
    actual_risk = _risk_rows(session, window_start, window_end)
    metrics = build_drift_metrics(
        expected_eligibility,
        actual_eligibility,
        expected_risk,
        actual_risk,
    )
    verdict = summarize_metrics(metrics)

    previous_key = (window_end - timedelta(days=WINDOW_DAYS)).isoformat()
    previous_record = payload["windows"].get(previous_key)
    previous_window_drift = (
        bool(previous_record.get("window_drift")) if isinstance(previous_record, dict) else None
    )
    persisted = apply_drift_persistence(
        verdict,
        previous_window_drift,
        required_windows=PERSISTENCE_WINDOWS,
    )
    if previous_record is None and persisted["status"] == "STABLE":
        persisted["status"] = "DRIFT_PENDING"
        persisted["overall_action"] = "PENDING_PERSISTENCE"
    record = {
        **persisted,
        "window_start": window_start.isoformat(),
        "window_end": window_end.isoformat(),
        "baseline_start": baseline_start.isoformat(),
        "baseline_end": window_start.isoformat(),
        "window_key": window_key,
        "metrics": metrics,
        "rule_versions": {
            "eligibility": method_reclass_rules.RULE_VERSION,
            "risk": risk_scan.RULE_VERSION,
        },
        "alert_sent": False,
    }
    payload["windows"][window_key] = record
    _write_state(state_path, payload)
    return {**record, "already_processed": False}
