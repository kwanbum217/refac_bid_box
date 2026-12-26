"""공고분석 보고서 데이터 계약(`notice_report_facts.v1`) 조립.

공고 한 건의 화면·PDF 보고서가 쓰는 값을 우리 DB 와 서빙 모델에서 모읍니다.
계산은 기존 경로의 함수를 그대로 재사용하며 이 모듈은 값을 새로 만들지 않습니다.
반환 dict 는 JSON 직렬화 가능하고, 조립하지 못한 하위 절은 None 과 함께
`missing[절 이름]` 에 한국어 사유를 남깁니다.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import ROUND_CEILING, ROUND_HALF_UP, Decimal
from statistics import median
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from src.app.api.v1.evaluations import (
    _announcement_lwlt_rate,
    _demand_institution_for_bid,
    _effective_estimated_price,
    _resolve_evaluation_inputs,
    _rule_basis,
    _score_table,
)
from src.app.api.v1.predictions import build_serving_features
from src.app.core.timeutil import kst_now, utcnow
from src.app.models.attachments import BidAttachmentFile, BidAttachmentText
from src.app.models.bids import BidAnnouncement, BidResult
from src.app.models.prearng_prices import BidPrearngPrice
from src.app.schemas.evaluations import QualificationInput
from src.app.services.band_regime_lookup import lookup_attachment_regime_for_bid
from src.app.services.basis_amounts import (
    BaseAmountResolution,
    format_base_amount_notice,
    resolve_base_amount,
)
from src.app.services.bid_queries import (
    DEFAULT_PREDICTION_MODEL,
    DEFAULT_PREDICTION_MODEL_BY_CATEGORY,
    describe_award_method,
    get_announcement_restrictions,
)
from src.app.services.copilot.risk_findings import (
    CLAUSE_LABELS,
    has_legacy_only_findings,
    has_stored_attachments,
    highest_by_clause,
    is_confirmed_empty_after_upgrade,
    load_findings,
)
from src.app.services.copilot.risk_scan import INFO_CLAUSES, displayed_risk_clauses
from src.app.services.demand_institutions import classify_contract_regime
from src.app.services.evaluation_annex9_printed import resolve_annex9_values
from src.app.services.evaluation_recommendation import extract_participant_count
from src.app.services.evaluation_rules import (
    RuleResolutionResult,
    resolve_evaluation_rule_from_raw_data,
)
from src.app.services.evaluation_scoring import generate_pred_price_scenarios
from src.app.services.method_reclass_store import (
    MethodReclassification,
    lookup_method_reclassification_for_bid,
    reclass_verdict_and_rule_key,
)
from src.app.services.prediction_applicability import (
    lowest_bid_floor_terms,
    prediction_not_applicable,
)
from src.app.services.sajeong_rate_stats import (
    DEFAULT_WINDOW_DAYS as SAJEONG_WINDOW_DAYS,
)
from src.app.services.sajeong_rate_stats import (
    SCOPE_CATEGORY,
    SCOPE_INSTITUTION,
    SCOPE_NONE,
    SCOPE_REGION,
    derive_sido,
    lookup_sajeong_rate_range,
)
from src.app.services.win_interval_stats import (
    DEFAULT_WINDOW_DAYS as WIN_WINDOW_DAYS,
)
from src.app.services.win_interval_stats import (
    WIN_INTERVAL_QUANTILE_COUNT,
    lookup_win_interval_quantiles,
)
from src.ml.model_registry import (
    ModelRegistry,
    predict_interval,
    predict_optimal_price_with_provenance,
)
from src.ml.prediction_api import apply_lowest_bid_floor

logger = logging.getLogger(__name__)

SCHEMA_VERSION = "notice_report_facts.v1"
SEOUL_TZ = ZoneInfo("Asia/Seoul")

HISTORY_WINDOW_YEARS = 3
HISTORY_LIMIT = 300
COMPETITION_FALLBACK_DAYS = 365
COMPETITION_FALLBACK_LIMIT = 500
COMPETITION_MIN_SAMPLES = 10
SAJEONG_SAMPLE_LIMIT = 500

QUANTILE_PERCENTILES: tuple[int, ...] = tuple(range(5, 100, 5))

RISK_LEVEL_MAP = {"high": "high", "caution": "warn", "normal": "info", "info": "info"}
RISK_NOT_FOUND_NOTICE = "첨부 문서를 분석했지만 독소조항에 해당하는 문구를 찾지 못했습니다. 원문을 함께 확인해 주십시오."


class NoticeNotFoundError(LookupError):
    """보고서를 만들 공고가 없을 때 발생합니다."""


def _format_dt(value: datetime | None) -> str | None:
    """KST 벽시계 시각을 분 단위 문자열로 만듭니다."""
    if value is None:
        return None
    moment = value.astimezone(SEOUL_TZ) if value.tzinfo else value
    return moment.strftime("%Y-%m-%d %H:%M")


def _format_won(value: int | Decimal | None) -> str | None:
    if value is None:
        return None
    return f"{int(value):,}원"


def _percent(value: Any) -> float | None:
    if value is None:
        return None
    try:
        return round(float(value), 4)
    except (ArithmeticError, TypeError, ValueError):
        return None


def _won(base_amount: Any, rate_percent: Any) -> int | None:
    if base_amount is None or rate_percent is None:
        return None
    try:
        amount = Decimal(str(base_amount)) * Decimal(str(rate_percent)) / Decimal("100")
    except (ArithmeticError, TypeError, ValueError):
        return None
    return int(amount.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def _ceil_won(base_amount: Any, rate_percent: Any) -> int | None:
    """하한율을 적용한 금액을 원 단위로 올림합니다.

    `_won` 은 표시용 반올림이라 실제 하한보다 1원 낮게 떨어질 수 있습니다.
    적격심사에서 통과하는 최소 투찰 금액은 하한가 이상이어야 하므로 올림을 씁니다.
    """
    if base_amount is None or rate_percent is None:
        return None
    try:
        amount = Decimal(str(base_amount)) * Decimal(str(rate_percent)) / Decimal("100")
    except (ArithmeticError, TypeError, ValueError):
        return None
    return int(amount.quantize(Decimal("1"), rounding=ROUND_CEILING))


def _row(label: str, values: Sequence[str | None] | None) -> dict[str, Any] | None:
    """값이 있는 행만 계약 표 행으로 만듭니다."""
    lines = [value for value in values or [] if value]
    if not lines:
        return None
    return {"label": label, "value_lines": lines}


def _notice_rows(
    bid: BidAnnouncement,
    lower_limit_price: int | None,
    *,
    license_lines: list[str],
    region_lines: list[str],
) -> list[dict[str, Any]]:
    notice_number = f"{bid.bid_ntce_no}-{bid.bid_ntce_ord}" if bid.bid_ntce_ord else bid.bid_ntce_no
    institution_lines = [
        f"공고기관: {bid.ntce_instt_nm}" if bid.ntce_instt_nm else None,
        f"수요기관: {bid.dminstt_nm}" if bid.dminstt_nm else None,
    ]
    rows = [
        _row("공고명", [bid.bid_ntce_nm]),
        _row("공고번호", [notice_number]),
        _row("공고기관/수요기관", institution_lines),
        _row("업종제한", license_lines),
        _row("지역제한", region_lines),
        _row("공고일시", [_format_dt(bid.bid_ntce_dt)]),
        _row("입찰서 제출", [_format_dt(bid.bid_clse_dt)]),
        _row("마감/개찰", [_format_dt(bid.openg_dt)]),
        _row(bid.base_amount_field_label or "기준 금액", [_format_won(bid.display_base_amount)]),
        *(
            [
                _row(
                    "기초금액 단가 기준",
                    [
                        bid.base_amount_unit_price_notice,
                    ],
                )
            ]
            if bid.base_amount_is_unit_price and bid.base_amount_unit_price_notice
            else []
        ),
        _row("추정가격", [_format_won(bid.presmpt_prce)]),
        _row("낙찰하한가", [_format_won(lower_limit_price)]),
        _row("계약방법", [bid.cntrct_mthd_nm]),
    ]
    return [row for row in rows if row is not None]


def _restriction_lines(bid: BidAnnouncement, db: Session) -> tuple[list[str], list[str]]:
    """공고 제한 표 행에 쓸 면허·지역 문구를 만듭니다."""
    restrictions = get_announcement_restrictions(db, bid)
    license_lines: list[str] = []
    for group in restrictions.get("license_groups", []):
        for license_row in group.get("licenses", []):
            name = str(license_row.get("name") or "").strip()
            permitted = str(license_row.get("permitted") or "").strip()
            if name and permitted and permitted != name:
                license_lines.append(f"{name} ({permitted})")
            elif name:
                license_lines.append(name)
    if not license_lines:
        limited = str(restrictions.get("industry_limited") or "").upper()
        if limited == "Y":
            license_lines = ["업종제한 있음"]
        elif limited == "N":
            license_lines = ["업종제한 없음"]
    region_lines = [str(name) for name in restrictions.get("regions", []) if name]
    return list(dict.fromkeys(license_lines)), region_lines


def _judged_rule_result(
    db: Session,
    bid: BidAnnouncement,
    raw_data: dict[str, Any],
    reclass_row: MethodReclassification,
) -> tuple[RuleResolutionResult, float | None]:
    """판정 행이 있는 공고를 상세 평가 화면과 같은 입력·우선순위로 해석합니다.

    사용자가 아직 아무것도 입력하지 않은 화면 상태를 그대로 씁니다. 통과점수는
    화면처럼 공고 인쇄값(별표 9), 추정가격 구간, 규칙 선언값 순으로 정해집니다.
    """
    institution = _demand_institution_for_bid(db, bid)
    qualification = QualificationInput()
    estimated_price, estimated_price_source = _effective_estimated_price(bid, qualification)
    method_reclass, rule_key = reclass_verdict_and_rule_key(reclass_row)
    inputs = _resolve_evaluation_inputs(
        bid=bid,
        qualification=qualification,
        raw_data=raw_data,
        institution=institution,
        institution_regime=classify_contract_regime(institution),
        estimated_price=estimated_price,
        estimated_price_source=estimated_price_source,
        attachment_regime=lookup_attachment_regime_for_bid(db, bid),
        method_reclass=method_reclass,
        method_reclass_rule_key=rule_key,
        method_reclass_row=reclass_row,
    )
    rule_result = inputs.rule_result
    assert rule_result is not None
    # 화면의 정량 입력 안내는 입력란이 없는 보고서에는 옮기지 않습니다.
    unentered = [f"배점표 항목 '{item.item_name}':" for item in inputs.unentered_items]
    rule_result = replace(
        rule_result,
        warnings=[w for w in rule_result.warnings if not w.startswith(tuple(unentered))],
    )
    rule = rule_result.rule
    if rule is None:
        return rule_result, None
    pass_threshold = rule.pass_threshold
    if not rule.price_score_absent and not rule_result.is_blocked:
        annex9_values = resolve_annex9_values(
            rule.rule_id,
            quote=reclass_row.quote,
            printed_pass_score=reclass_row.pass_score,
            announcement_lwlt_rate=_announcement_lwlt_rate(raw_data),
            registry_lwlt_rate=rule.lwlt_rate,
            registry_pass_threshold=rule.pass_threshold,
            registry_max_price_score=rule.max_price_score,
            registry_multiplier=rule.multiplier,
            registry_base_rate=rule.base_rate,
        )
        pass_threshold = _score_table(
            qualification,
            rule,
            bid,
            estimated_price,
            estimated_price_source,
            annex9_values=annex9_values,
        )[3].pass_threshold
    return rule_result, None if pass_threshold is None else float(pass_threshold)


def _evaluation_section(
    db: Session,
    bid: BidAnnouncement,
    raw_data: dict[str, Any],
    reclass_row: MethodReclassification | None,
) -> tuple[dict[str, Any], float | None, list[str]]:
    """적격심사 규칙·낙찰하한율 절과 계산에 쓸 하한율을 만듭니다."""
    pass_score: float | None = None
    if reclass_row is None:
        rule_result = resolve_evaluation_rule_from_raw_data(
            category=bid.category,
            raw_data=raw_data,
            institution_name_fallback=bid.dminstt_nm,
            cntrct_mthd_nm=bid.cntrct_mthd_nm,
        )
        if rule_result.rule is not None and rule_result.rule.pass_threshold is not None:
            pass_score = float(rule_result.rule.pass_threshold)
    else:
        rule_result, pass_score = _judged_rule_result(db, bid, raw_data, reclass_row)
    rule = rule_result.rule
    lower_limit_rate = rule_result.effective_lwlt_rate
    if lower_limit_rate is None:
        lower_limit_rate = _announcement_lwlt_rate(raw_data)
    lower_limit_percent = _percent(lower_limit_rate)

    award = describe_award_method(raw_data)
    rows = [
        _row("적용 규칙", [rule.description if rule is not None else None]),
        _row("낙찰하한율", [f"{lower_limit_percent}%"] if lower_limit_percent else None),
        _row("통과점수", [str(pass_score)] if pass_score is not None else None),
        _row("낙찰방법", [award.get("label")]),
        _row("계약방법", [bid.cntrct_mthd_nm]),
    ]
    notes = list(rule_result.warnings)
    if rule_result.is_blocked and rule_result.block_reason_message:
        notes.append(rule_result.block_reason_message)
    section = {
        "rule_name": rule.description if rule is not None else None,
        "rule_basis": _rule_basis(bid, rule_result),
        "pass_score": pass_score,
        "lower_limit_rate_percent": lower_limit_percent,
        "rows": [row for row in rows if row is not None],
        "notes": notes,
    }
    return section, lower_limit_percent, notes


def _history_rows(db: Session, bid: BidAnnouncement) -> list[Any]:
    """같은 발주처·업종의 최근 3년 낙찰 결과를 최신 순 최대 300건 읽습니다."""
    if not bid.dminstt_nm:
        return []
    cutoff = kst_now(utcnow()) - timedelta(days=HISTORY_WINDOW_YEARS * 365)
    stmt = (
        select(BidResult.rl_openg_dt, BidResult.sucsf_bid_rate, BidResult.raw_data)
        .where(
            BidResult.dminstt_nm == bid.dminstt_nm,
            BidResult.category == bid.category,
            BidResult.sucsf_bid_rate.is_not(None),
            BidResult.rl_openg_dt.is_not(None),
            BidResult.rl_openg_dt >= cutoff,
        )
        .order_by(BidResult.rl_openg_dt.desc(), BidResult.id.desc())
        .limit(HISTORY_LIMIT)
    )
    return list(db.execute(stmt).all())


def _institution_history(
    bid: BidAnnouncement,
    rows: list[Any],
    lower_limit_percent: float | None,
) -> dict[str, Any] | None:
    points: list[dict[str, Any]] = []
    monthly_values: dict[str, list[float]] = {}
    for row in reversed(rows):
        opened_at = row[0]
        rate = _percent(row[1])
        if opened_at is None or rate is None:
            continue
        day = opened_at.date().isoformat()
        points.append({"date": day, "rate_percent": rate})
        monthly_values.setdefault(opened_at.strftime("%Y-%m"), []).append(rate)
    if not points:
        return None
    monthly = [
        {
            "month": month,
            "median_rate_percent": round(float(median(values)), 4),
            "count": len(values),
        }
        for month, values in sorted(monthly_values.items())
    ]
    return {
        "institution_name": bid.dminstt_nm,
        "window_years": HISTORY_WINDOW_YEARS,
        "points": points,
        "monthly": monthly,
        "lower_limit_rate_percent": lower_limit_percent,
    }


def _fallback_participant_counts(db: Session, bid: BidAnnouncement) -> list[int]:
    """표본이 부족할 때 같은 업종 전체 최근 1년 참가업체 수로 대체합니다."""
    cutoff = kst_now(utcnow()) - timedelta(days=COMPETITION_FALLBACK_DAYS)
    stmt = (
        select(BidResult.raw_data)
        .where(
            BidResult.category == bid.category,
            BidResult.rl_openg_dt.is_not(None),
            BidResult.rl_openg_dt >= cutoff,
        )
        .order_by(BidResult.rl_openg_dt.desc(), BidResult.id.desc())
        .limit(COMPETITION_FALLBACK_LIMIT)
    )
    counts = [extract_participant_count(row) for row in db.execute(stmt).scalars().all()]
    return [count for count in counts if count is not None]


def _sajeong_range(
    db: Session,
    bid: BidAnnouncement,
    base_amount: int | None,
) -> tuple[dict[str, Any], list[float]]:
    """사정률 실측 범위와 원자료 표본을 읽고, 없으면 이론 범위로 물러납니다."""
    stats = lookup_sajeong_rate_range(bid.dminstt_nm, bid.category, session=db)
    scope = str(stats.get("scope") or SCOPE_NONE)
    low_percent = _percent(stats.get("min_rate"))
    high_percent = _percent(stats.get("max_rate"))
    if scope != SCOPE_NONE and low_percent is not None and high_percent is not None:
        source = "measured"
        scope_name = str(stats.get("institution_name") or "")
        samples = _sajeong_samples(db, bid, scope, scope_name)
        return (
            {
                "low_percent": low_percent,
                "high_percent": high_percent,
                "source": source,
            },
            samples,
        )

    low_percent, high_percent = 98.0, 102.0
    if base_amount and base_amount > 0:
        contract_text = f"{bid.cntrct_mthd_nm or ''} "
        is_local = "지방" in contract_text
        scenarios = generate_pred_price_scenarios(
            Decimal(str(base_amount)),
            is_local_contract=is_local,
        )
        low_percent = round(float((Decimal("1") - scenarios.range_rate) * 100), 4)
        high_percent = round(float((Decimal("1") + scenarios.range_rate) * 100), 4)
    return (
        {"low_percent": low_percent, "high_percent": high_percent, "source": "theoretical"},
        [],
    )


def _sajeong_samples(
    db: Session,
    bid: BidAnnouncement,
    scope: str,
    scope_name: str,
) -> list[float]:
    """선택된 사정률 scope 와 같은 범위의 원자료 표본을 최대 500건 읽습니다."""
    cutoff = kst_now(utcnow()) - timedelta(days=SAJEONG_WINDOW_DAYS)
    stmt = select(
        BidPrearngPrice.dminstt_nm,
        BidPrearngPrice.sajeong_rate,
    ).where(
        BidPrearngPrice.category == bid.category,
        BidPrearngPrice.sajeong_rate.is_not(None),
        BidPrearngPrice.bssamt > 0,
        BidPrearngPrice.rl_openg_dt.is_not(None),
        BidPrearngPrice.rl_openg_dt >= cutoff,
    )
    if scope == SCOPE_INSTITUTION:
        stmt = stmt.where(BidPrearngPrice.dminstt_nm == scope_name)
    values: list[float] = []
    rows = db.execute(
        stmt.order_by(BidPrearngPrice.rl_openg_dt.desc()).limit(SAJEONG_SAMPLE_LIMIT)
    ).all()
    for name, rate in rows:
        if scope == SCOPE_REGION and derive_sido(name) != scope_name:
            continue
        value = _percent(rate)
        if value is not None:
            values.append(value)
    return sorted(values)


def _competition_section(
    db: Session,
    bid: BidAnnouncement,
    rows: list[Any],
    sajeong_range: dict[str, Any],
    sajeong_rates: list[float],
) -> dict[str, Any]:
    """참가업체 수·사정률 분포 절을 만듭니다."""
    counts = [
        count for count in (extract_participant_count(row[2]) for row in rows) if count is not None
    ]
    scope = SCOPE_INSTITUTION
    scope_name = str(bid.dminstt_nm or "")
    if len(counts) < COMPETITION_MIN_SAMPLES:
        fallback = _fallback_participant_counts(db, bid)
        if len(fallback) >= len(counts):
            counts = fallback
            scope = SCOPE_CATEGORY
            scope_name = str(bid.category or "")

    summary = {
        "n": len(counts),
        "mean": round(sum(counts) / len(counts), 2) if counts else 0.0,
        "median": round(float(median(counts)), 2) if counts else 0.0,
    }
    return {
        "scope": scope,
        "scope_name": scope_name,
        "participant_counts": counts,
        "participant_summary": summary,
        "sajeong_rates_percent": sajeong_rates,
        "sajeong_range": sajeong_range,
    }


def _distribution_section(
    db: Session,
    bid: BidAnnouncement,
    lower_limit_percent: float | None,
) -> dict[str, Any] | None:
    if lower_limit_percent is None:
        return None
    found = lookup_win_interval_quantiles(
        db,
        bid.dminstt_nm,
        lower_limit_percent,
        category=bid.category,
        window_days=WIN_WINDOW_DAYS,
    )
    if found is None:
        return None
    quantiles = found.get("quantiles") or ()
    if len(quantiles) != WIN_INTERVAL_QUANTILE_COUNT:
        return None
    rates = [_percent(value) for value in quantiles]
    if any(rate is None for rate in rates):
        return None
    numeric = [rate for rate in rates if rate is not None]
    return {
        "quantile_percentiles": list(QUANTILE_PERCENTILES),
        "quantile_rates_percent": numeric,
        "band_low_rate_percent": numeric[0],
        "band_high_rate_percent": numeric[-1],
        "sample_count": int(found.get("sample_count") or 0),
        "scope": found.get("scope"),
        "scope_name": found.get("institution_name"),
        "window_days": int(found.get("window_days") or WIN_WINDOW_DAYS),
    }


def _prediction_section(
    db: Session,
    bid: BidAnnouncement,
    base_resolution: BaseAmountResolution | int | None,
    lower_limit_percent: float | None,
) -> dict[str, Any] | None:
    """서빙 모델 예측가·구간 절을 만듭니다. 실패는 조용히 None 으로 남깁니다."""
    if not isinstance(base_resolution, BaseAmountResolution):
        base_resolution = BaseAmountResolution(
            base_resolution if isinstance(base_resolution, int) else None, None
        )
    base_amount = base_resolution.amount
    if not base_amount or base_amount <= 0:
        return None
    selected_model = DEFAULT_PREDICTION_MODEL_BY_CATEGORY.get(
        bid.category, DEFAULT_PREDICTION_MODEL
    )
    try:
        features = build_serving_features(bid, db, float(base_amount))
        outcome = predict_optimal_price_with_provenance(selected_model, features)
    except Exception as exc:  # 모델 미로딩·미지원 분야·추론 실패
        logger.info("보고서 AI 예측을 만들지 못했습니다 (공고 %s): %s", bid.id, exc)
        return None

    predicted_rate = float(outcome.predicted_rate)
    if predicted_rate < 2.0:
        ai_price = int(float(base_amount) * predicted_rate)
        rate_percent = round(predicted_rate * 100, 4)
    else:
        ai_price = int(predicted_rate)
        rate_percent = round(predicted_rate, 4)

    interval_low: int | None = None
    interval_high: int | None = None
    try:
        # 새 모델(servc_core4_floor_v1)도 outcome.actual_model 로 같은 구간 함수를 탑니다.
        bounds = predict_interval(outcome.actual_model, features)
    except Exception as exc:
        logger.info("보고서 예측 구간을 만들지 못했습니다 (공고 %s): %s", bid.id, exc)
        bounds = None
    if bounds is not None:
        low, high, _coverage = bounds
        interval_low = int(float(base_amount) * low / 100)
        interval_high = int(float(base_amount) * high / 100)
        # 구간은 분위 모델 출력의 중앙 기준이라 점 추정 모델과 독립입니다. 그래서
        # 예측가가 구간 밖에 떨어질 수 있습니다.
        # 화면에서 예측가와 나란히 보여 주므로 예측가를 포함하도록 넓혀 표기를
        # 일치시킵니다. AI 예측가 값 자체는 바꾸지 않습니다.
        if interval_low > ai_price:
            interval_low = ai_price
        if interval_high < ai_price:
            interval_high = ai_price

    raw_data = getattr(bid, "raw_data", None)
    raw_data = raw_data if isinstance(raw_data, dict) else {}
    floor_method_code, floor_lwlt_rate = lowest_bid_floor_terms(raw_data)
    floor_result = apply_lowest_bid_floor(
        method_code=floor_method_code,
        lwlt_rate=floor_lwlt_rate,
        reference_amount=base_amount,
        predicted_rate_percent=rate_percent,
        optimal_price=ai_price,
        price_low=interval_low,
        price_high=interval_high,
    )
    ai_price = floor_result.optimal_price
    rate_percent = floor_result.prediction_rate
    interval_low = floor_result.price_low
    interval_high = floor_result.price_high

    wrapper = ModelRegistry.get_model(outcome.actual_model)
    base_name = wrapper.get_display_name() if wrapper else outcome.actual_model
    model_name = f"{base_name} (Fallback)" if outcome.fallback_used else base_name

    lower_limit_price = _won(base_amount, lower_limit_percent)
    minimum_bid_price = _ceil_won(base_amount, lower_limit_percent)
    diff_amount = ai_price - lower_limit_price if lower_limit_price is not None else None
    below_lower_limit = diff_amount is not None and diff_amount < 0
    lower_limit_warning = (
        "낙찰하한가 미만 금액은 적격심사에서 낙찰될 수 없습니다." if below_lower_limit else None
    )
    diff_percent_point = (
        round(rate_percent - lower_limit_percent, 4) if lower_limit_percent is not None else None
    )
    base_label = base_resolution.source_label or "기준 금액"
    formula_text = (
        f"{base_label} {int(base_amount):,}원 x AI 예측 낙찰률 {rate_percent}% = {ai_price:,}원"
    )
    base_amount_notice = format_base_amount_notice(base_resolution, rate_percent)
    return {
        "model_name": model_name,
        "fallback_used": bool(outcome.fallback_used),
        "predicted_rate_percent": rate_percent,
        "ai_price": ai_price,
        "base_amount": int(base_amount),
        "base_amount_source": base_resolution.source,
        "base_amount_source_label": base_label,
        "base_amount_is_public_basis": base_resolution.is_public_basis,
        "base_amount_notice": base_amount_notice,
        "is_unit_price_basis": base_resolution.is_unit_price,
        "comparison_amount": base_resolution.comparison_amount,
        "comparison_source": base_resolution.comparison_source,
        "comparison_label": base_resolution.comparison_label,
        "unit_price_notice": base_resolution.unit_price_notice,
        "lower_limit_rate_percent": lower_limit_percent,
        "lower_limit_price": lower_limit_price,
        "minimum_bid_price": minimum_bid_price,
        "below_lower_limit": below_lower_limit,
        "lower_limit_warning": lower_limit_warning,
        "diff_amount": diff_amount,
        "diff_percent_point": diff_percent_point,
        "interval_low_price": interval_low,
        "interval_high_price": interval_high,
        "formula_text": formula_text,
        "floor_applied": floor_result.floor_applied,
        "floor_rate": floor_result.floor_rate,
        "floor_notice": floor_result.notice,
        "floor_interval_notice": floor_result.interval_notice,
        "floor_price_raised": floor_result.price_raised,
        "raw_predicted_rate_percent": floor_result.raw_prediction_rate,
        "raw_ai_price": floor_result.raw_optimal_price,
    }


def _not_applicable_prediction(
    raw_data: dict[str, Any],
    reclass_row: MethodReclassification | None,
) -> dict[str, Any] | None:
    """예측가를 산출하지 않는 공고는 숫자 없이 유형명과 이유만 돌려줍니다."""
    if prediction_not_applicable(raw_data) is None:
        return None
    method_reclass, _rule_key = reclass_verdict_and_rule_key(reclass_row)
    notice = prediction_not_applicable(raw_data, method_reclass=method_reclass)
    if notice is None:
        return None
    return {"applicable": False, **notice.as_detail()}


# 첨부 저장 단계(attachments/store.py)가 추출 실패 때 error 에 남기는 문구입니다.
# 내려받기 실패나 잘림 안내도 error 에 남으므로 접두어로 구분합니다.
EXTRACTION_FAILURE_PREFIXES = ("텍스트를 추출하지 못했습니다", "지원하지 않는 형식(")


def _risk_section(db: Session, bid: BidAnnouncement) -> dict[str, Any] | None:
    key = (bid.bid_ntce_no, bid.bid_ntce_ord)
    stored = load_findings(db, [key]).get(key) or ()
    selected = highest_by_clause(stored)
    if not selected:
        return None
    items = [_risk_item(finding) for finding in selected]
    risk_findings = [
        _risk_item(finding) for finding in highest_by_clause(stored, displayed_risk_clauses())
    ]
    contract_terms = [_risk_item(finding) for finding in highest_by_clause(stored, INFO_CLAUSES)]
    empty_notice = None
    if not risk_findings:
        empty_notice = (
            "첨부 문서를 분석했으며 독소조항에 해당하는 문구는 없고 계약 조건 정보만 확인했습니다."
            if contract_terms
            else RISK_NOT_FOUND_NOTICE
        )
    rule_version = next(
        (finding.rule_version for finding in selected if finding.rule_version),
        "",
    )
    return {
        "rule_version": rule_version,
        "items": items,
        "risk_findings": risk_findings,
        "contract_terms": contract_terms,
        "empty_notice": empty_notice,
    }


def _risk_missing_reason(db: Session, bid: BidAnnouncement) -> str:
    """독소조항 결과가 없는 이유를 미분석, 글자 추출 실패, 글자 미확인, 확인된 문구 없음으로 나눕니다."""
    order = bid.bid_ntce_ord or "000"
    if not has_stored_attachments(db, bid.bid_ntce_no, order) or has_legacy_only_findings(
        db, bid.bid_ntce_no, order
    ):
        return "첨부 문서를 아직 분석하지 않아 독소조항을 확인하지 못했습니다."
    if is_confirmed_empty_after_upgrade(db, bid.bid_ntce_no, order):
        return RISK_NOT_FOUND_NOTICE
    notice_files = (
        BidAttachmentFile.bid_ntce_no == bid.bid_ntce_no,
        BidAttachmentFile.bid_ntce_ord == order,
    )
    extracted = db.execute(
        select(BidAttachmentText.id)
        .join(BidAttachmentFile, BidAttachmentText.file_id == BidAttachmentFile.id)
        .where(*notice_files)
        .limit(1)
    ).first()
    if extracted is None:
        failed = db.execute(
            select(BidAttachmentFile.id)
            .where(
                *notice_files,
                or_(*(BidAttachmentFile.error.startswith(p) for p in EXTRACTION_FAILURE_PREFIXES)),
            )
            .limit(1)
        ).first()
        state = "읽지 못해" if failed else "아직 확인하지 못해"
        return f"첨부 문서의 글자를 {state} 독소조항을 확인하지 못했습니다. 원문을 확인해 주십시오."
    return "저장된 첨부에서 확인된 독소조항 문구가 아직 없습니다. 원문을 함께 확인해 주십시오."


UNIT_SUFFIXES = {
    "days": "일",
    "day": "일",
    "months": "개월",
    "month": "개월",
    "krw": "원",
    "per_mille_per_day": "‰/일",
    "percent": "%",
}


def _value_text(finding: Any) -> str:
    """규칙이 남긴 값과 단위를 보고서용 한국어 표기로 바꿉니다."""
    if not finding.value:
        return ""
    unit = str(finding.unit or "").strip()
    suffix = UNIT_SUFFIXES.get(unit.lower(), unit)
    if unit.lower() in {"krw", "days", "day"}:
        try:
            return f"{Decimal(str(finding.value).replace(',', '')):,.0f}{suffix}"
        except ArithmeticError:
            pass
    return f"{finding.value}{suffix}".strip()


def _risk_item(finding: Any) -> dict[str, Any]:
    value = _value_text(finding)
    return {
        "clause_label": CLAUSE_LABELS.get(finding.clause, finding.clause),
        "value_text": value or finding.quote or "문구 존재",
        "level": RISK_LEVEL_MAP.get(finding.level, "info"),
    }


def build_notice_report_facts(db: Session, bid_id: int) -> dict[str, Any]:
    """공고 1건의 보고서 데이터 계약 dict 를 조립합니다.

    DB 질의는 범위 조건과 LIMIT/고유 키 조회만 쓰며 UNION 을 쓰지 않습니다.
    조립하지 못한 절은 None 으로 두고 `missing` 에 한국어 사유를 남깁니다.
    """
    bid = db.get(BidAnnouncement, bid_id)
    if bid is None:
        raise NoticeNotFoundError(f"공고 {bid_id} 를 찾을 수 없습니다.")

    missing: dict[str, str] = {}
    raw_data = bid.raw_data if isinstance(bid.raw_data, dict) else {}
    base_resolution = resolve_base_amount(db, bid)
    base_amount = base_resolution.amount
    generated_at = datetime.now(SEOUL_TZ).isoformat(timespec="seconds")
    data_as_of = bid.collected_at.isoformat(timespec="seconds") if bid.collected_at else None

    reclass_row = lookup_method_reclassification_for_bid(db, bid)
    evaluation, lower_limit_percent, _notes = _evaluation_section(db, bid, raw_data, reclass_row)
    lower_limit_price = _won(base_amount, lower_limit_percent)
    license_lines, region_lines = _restriction_lines(bid, db)
    notice = {
        "bid_id": bid.id,
        "bid_ntce_no": bid.bid_ntce_no,
        "bid_ntce_ord": bid.bid_ntce_ord,
        "bid_ntce_nm": bid.bid_ntce_nm,
        "ntce_instt_nm": bid.ntce_instt_nm,
        "dminstt_nm": bid.dminstt_nm,
        "category": bid.category,
        "rows": _notice_rows(
            bid,
            lower_limit_price,
            license_lines=license_lines,
            region_lines=region_lines,
        ),
    }

    rows = _history_rows(db, bid)
    history = _institution_history(bid, rows, lower_limit_percent)
    if history is None:
        missing["institution_history"] = "같은 발주처·업종의 최근 3년 낙찰 결과가 없습니다."

    distribution = _distribution_section(db, bid, lower_limit_percent)
    if distribution is None:
        missing["distribution"] = "낙찰률 분포를 만들 낙찰하한율이나 과거 낙찰 자료가 없습니다."

    sajeong_range, sajeong_rates = _sajeong_range(db, bid, base_amount)
    competition = _competition_section(db, bid, rows, sajeong_range, sajeong_rates)

    prediction = _not_applicable_prediction(raw_data, reclass_row)
    if prediction is None:
        prediction = _prediction_section(db, bid, base_resolution, lower_limit_percent)
    if prediction is None:
        missing["prediction"] = "AI 예측 모델을 쓸 수 없거나 공고 기준금액이 없습니다."

    risk = _risk_section(db, bid)
    if risk is None:
        missing["risk"] = _risk_missing_reason(db, bid)

    return {
        "schema": SCHEMA_VERSION,
        "generated_at": generated_at,
        "data_as_of": data_as_of,
        "notice": notice,
        "evaluation": evaluation,
        "prediction": prediction,
        "distribution": distribution,
        "institution_history": history,
        "competition": competition,
        "risk": risk,
        "missing": missing,
    }
