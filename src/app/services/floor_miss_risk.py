"""낙찰하한 미달 위험 계산 공용 함수.

화면의 AI 예측가는 기준 금액(나라장터 공개 기초금액, 없으면 예산금액) 기준인데
낙찰하한율은 예정가격 기준입니다.
실제 예정가격이 기준 금액보다 높게 추첨되면 예측 금액이 하한 금액에 미달할 수 있습니다.
기관별(없으면 낙찰방법별 전체) 사정률 분포로 그 미달 위험 비율을 계산하고, 과거
예정가격 변동을 반영해 위험을 낮춘 참고 금액을 원 단위 올림으로 산출합니다. 화면에는
기준 금액 대비 예측가와 완화 금액의 비율을 함께 돌려주며, 기준 금액의 출처를
응답에 명시해 공개 기초금액과 예산금액을 혼동하지 않게 합니다.

이 모듈은 표시용 보조 계산만 합니다. 어떤 금액도 낙찰을 보장하거나 추천하지
않으며, 기존 적격심사 추천가 산식과 표시는 바꾸지 않습니다.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date, timedelta
from decimal import ROUND_CEILING, ROUND_DOWN, Decimal
from typing import Any

from src.app.services.basis_amounts import format_unit_price_notice
from src.app.services.dashboard import UNIT_PRICE_RESULT_KEYWORDS
from src.app.services.prediction_applicability import lowest_bid_floor_terms
from src.app.services.sajeong_rate_stats import (
    DEFAULT_WINDOW_DAYS,
    SCOPE_INSTITUTION,
    SCOPE_METHOD,
    SCOPE_NONE,
    lookup_floor_miss_distribution,
)
from src.ml.prediction_api import (
    LOWEST_BID_FLOOR_METHOD_CODES,
    PriceDecisionMethod,
    classify_price_decision_method,
)

MIN_RISK_SAMPLE_COUNT = 30
TARGET_RESIDUAL_RISK_PERCENT = 5.0

NOTICE_TEXT = (
    "낙찰하한 미달 위험을 낮추기 위한 참고 금액이며 낙찰을 보장하지 않습니다. "
    "금액을 높이면 가격 경쟁에서 불리할 수 있습니다."
)

_SCOPE_LABELS = {
    SCOPE_INSTITUTION: "발주처 실측",
    SCOPE_METHOD: "낙찰방법 전체",
}


def _percent_of(
    value: int, base_amount: int, *, rounding: str, places: Decimal = Decimal("0.01")
) -> float:
    """기준 금액 대비 비율(%)을 지정한 자리에서 반올림 방식 지정해 계산합니다."""
    percent = Decimal(int(value)) * Decimal("100") / Decimal(int(base_amount))
    return float(percent.quantize(places, rounding=rounding))


def _is_unit_price_announcement(bid_name: str | None) -> bool:
    """공고명이 단가 공고 키워드에 걸리면 금액 단위가 다를 수 있어 금액을 숨깁니다.

    새 규칙을 만들지 않고 대시보드 낙찰결과 단가 제외와 같은 기존 키워드
    판정 기준(UNIT_PRICE_RESULT_KEYWORDS)을 그대로 재사용합니다.
    """
    name = str(bid_name or "")
    return any(keyword in name for keyword in UNIT_PRICE_RESULT_KEYWORDS)


def _ceil_won(base_amount: int, sajeong_rate_percent: float, lwlt_rate: float) -> int:
    """기준 금액 * 사정률 * 낙찰하한율을 원 단위 올림으로 계산합니다."""
    value = (
        Decimal(int(base_amount))
        * Decimal(str(sajeong_rate_percent))
        * Decimal(str(lwlt_rate))
        / Decimal("10000")
    )
    return int(value.to_integral_value(rounding=ROUND_CEILING))


def _rate_knots(distribution: Mapping[str, Any]) -> list[tuple[float, float]] | None:
    keys = ("min_rate", "p10_rate", "p50_rate", "p90_rate", "max_rate")
    raw_values: list[float] = []
    for key in keys:
        value = distribution.get(key)
        if value is None:
            return None
        try:
            rate = float(value)
        except (TypeError, ValueError):
            return None
        if rate <= 0:
            return None
        raw_values.append(rate)
    if any(raw_values[index] > raw_values[index + 1] for index in range(len(raw_values) - 1)):
        return None
    probabilities = (0.0, 0.10, 0.50, 0.90, 1.0)
    return list(zip(raw_values, probabilities, strict=True))


def _cdf(rate: float, knots: list[tuple[float, float]]) -> float:
    if rate <= knots[0][0]:
        return 0.0
    if rate >= knots[-1][0]:
        return 1.0
    for index in range(len(knots) - 1):
        x1, y1 = knots[index]
        x2, y2 = knots[index + 1]
        if rate <= x2:
            if x2 == x1:
                return y2
            fraction = (rate - x1) / (x2 - x1)
            return y1 + fraction * (y2 - y1)
    return 1.0


def _quantile(probability: float, knots: list[tuple[float, float]]) -> float:
    if probability <= 0:
        return knots[0][0]
    if probability >= 1:
        return knots[-1][0]
    for index in range(len(knots) - 1):
        x1, y1 = knots[index]
        x2, y2 = knots[index + 1]
        if probability <= y2:
            if y2 == y1:
                return x2
            fraction = (probability - y1) / (y2 - y1)
            return x1 + fraction * (x2 - x1)
    return knots[-1][0]


def _miss_risk_percent(
    *, base_amount: int, price: int, lwlt_rate: float, knots: list[tuple[float, float]]
) -> float:
    threshold_rate = (float(price) * 10000.0) / (float(base_amount) * float(lwlt_rate))
    return max(0.0, min(100.0, (1.0 - _cdf(threshold_rate, knots)) * 100.0))


def _period_bounds(distribution: Mapping[str, Any]) -> tuple[str | None, str | None]:
    window_days = int(distribution.get("window_days") or DEFAULT_WINDOW_DAYS)
    rebuilt_at = distribution.get("rebuilt_at")
    if not rebuilt_at:
        return None, None
    text = str(rebuilt_at)
    try:
        end = date.fromisoformat(text[:10])
    except ValueError:
        return None, None
    start = end - timedelta(days=window_days)
    return start.isoformat(), end.isoformat()


def compute_floor_miss_risk(
    *,
    base_amount: int | None,
    predicted_price: int | None,
    lwlt_rate: float | None,
    distribution: Mapping[str, Any] | None,
    method_code: str | None = None,
    target_residual_risk_percent: float = TARGET_RESIDUAL_RISK_PERCENT,
    base_amount_source: str = "budget",
    comparison_amount: int | None = None,
    comparison_source: str | None = None,
) -> dict[str, Any] | None:
    """사정률 분포로 예측가의 하한 미달 위험과 위험 완화 참고 금액을 계산합니다.

    - `risk_percent`: 예측가가 실제 예정가격 기준 하한 금액에 미달할 실측 위험(%).
    - `risk_reduced_amount`: 잔여 위험이 목표치(기본 5%)가 되는 사정률 분위로 계산한
      원 단위 올림 참고 금액. 낙찰 보장이나 추천가가 아닙니다.
    - `reference_amount`: 위 비율과 금액 계산의 분모인 기준 금액(원).
    - `reference_amount_source`: 기준 금액 출처(public_basis/budget/estimated_price).
    - `predicted_rate_percent`: 기준 금액 대비 현재 예측가 비율(%, 셋째 자리까지 내림).
      값이 낙찰하한보다 작게 보이지 않도록 하한 값 이상으로 보정합니다.
    - `risk_reduced_rate_percent`: 기준 금액 대비 위험 완화 금액 비율(%, 셋째 자리에서 올림).
    - 표본이 30건 미만이거나 분위수가 무효면 None 을 돌려 표시하지 않습니다.
    """
    if base_amount is None or int(base_amount) <= 0:
        return None
    if predicted_price is None or int(predicted_price) <= 0:
        return None
    if lwlt_rate is None or float(lwlt_rate) <= 0:
        return None
    if not isinstance(distribution, Mapping):
        return None
    if str(distribution.get("scope") or SCOPE_NONE) == SCOPE_NONE:
        return None
    try:
        sample_count = int(distribution.get("sample_count") or 0)
    except (TypeError, ValueError):
        return None
    if sample_count < MIN_RISK_SAMPLE_COUNT:
        return None
    knots = _rate_knots(distribution)
    if knots is None:
        return None

    base = int(base_amount)
    price = int(predicted_price)
    rate = float(lwlt_rate)
    risk_percent = _miss_risk_percent(base_amount=base, price=price, lwlt_rate=rate, knots=knots)
    target_cdf = 1.0 - float(target_residual_risk_percent) / 100.0
    reduced_rate = _quantile(target_cdf, knots)
    target_amount = _ceil_won(base, reduced_rate, rate)
    # 예측가가 이미 목표 위험 아래면 금액을 낮추지 않는다. 위험을 줄이는 방향은 올림뿐이다.
    reduced_amount = max(price, target_amount)
    residual_risk = _miss_risk_percent(
        base_amount=base, price=reduced_amount, lwlt_rate=rate, knots=knots
    )

    window_days = int(distribution.get("window_days") or DEFAULT_WINDOW_DAYS)
    period_start, period_end = _period_bounds(distribution)
    scope = str(distribution.get("scope") or "")
    scope_label = _SCOPE_LABELS.get(scope, scope)
    institution_name = str(distribution.get("institution_name") or "")
    basis_parts = [f"{scope_label} 사정률 {sample_count}건", f"최근 {window_days}일"]
    if institution_name and scope == SCOPE_INSTITUTION:
        basis_parts.insert(0, institution_name)
    if period_start and period_end:
        basis_parts.append(f"{period_start} ~ {period_end}")
    basis = " · ".join(basis_parts)

    is_unit_price_basis = (
        base_amount_source == "public_basis"
        and comparison_amount is not None
        and comparison_amount > 0
        and base * 2 < int(comparison_amount)
    )
    unit_price_notice = (
        format_unit_price_notice(
            amount=base,
            comparison_amount=int(comparison_amount or 0),
            comparison_source=comparison_source or "budget",
        )
        if is_unit_price_basis and comparison_amount is not None
        else None
    )
    predicted_rate_percent = _percent_of(price, base, rounding=ROUND_DOWN, places=Decimal("0.001"))
    floor_price = _ceil_won(base, 100.0, rate)
    if price >= floor_price:
        floor_display = float(Decimal(str(rate)).quantize(Decimal("0.001"), rounding=ROUND_CEILING))
        predicted_rate_percent = max(predicted_rate_percent, floor_display)

    return {
        "risk_percent": round(risk_percent, 2),
        "risk_reduced_amount": reduced_amount,
        "risk_reduced_risk_percent": round(residual_risk, 2),
        "target_risk_percent": round(float(target_residual_risk_percent), 2),
        "reference_amount": base,
        "reference_amount_source": base_amount_source,
        "reference_amount_is_public_basis": base_amount_source == "public_basis",
        "is_unit_price_basis": is_unit_price_basis,
        "comparison_amount": int(comparison_amount) if comparison_amount else None,
        "comparison_source": comparison_source,
        "unit_price_notice": unit_price_notice,
        "predicted_rate_percent": predicted_rate_percent,
        "risk_reduced_rate_percent": _percent_of(reduced_amount, base, rounding=ROUND_CEILING),
        "sample_count": sample_count,
        "window_days": window_days,
        "scope": scope,
        "scope_label": scope_label,
        "method_code": str(method_code or distribution.get("method_code") or ""),
        "lwlt_rate": rate,
        "period_start": period_start,
        "period_end": period_end,
        "basis": basis,
        "notice": NOTICE_TEXT,
    }


def build_floor_miss_risk(
    *,
    session: Any,
    institution_name: str | None,
    category: str | None,
    base_amount: int | None,
    predicted_price: int | None,
    raw_data: Mapping[str, Any] | None,
    bid_name: str | None = None,
    min_samples: int = MIN_RISK_SAMPLE_COUNT,
    base_amount_source: str = "budget",
    comparison_amount: int | None = None,
    comparison_source: str | None = None,
) -> dict[str, Any] | None:
    """공고·예측가에서 화면 표시용 하한 미달 위험 재료를 만듭니다.

    대상은 공고 낙찰하한율이 있는 적격심사(낙030001)·제한적최저가(낙030022)·
    소액수의견적(낙030029)이고, 예정가격을 추첨하는 복수예가 공고이며 기준 금액이
    있을 때만입니다. 단일예가·비예가·기준 금액 없음·추정가격뿐인 공고·표본 부족은 None 입니다.
    단가 공고로 판정된 공고는 `amounts_hidden` 을 True 로 돌려 금액 표시를 숨기지만,
    나라장터 공개 기초금액을 쓰는 경우에는 금액을 숨기지 않습니다.
    """
    if base_amount_source == "estimated_price":
        # 추정가격은 부가세를 뺀 금액이라 예정가격과 비교하는 기준이 될 수 없습니다.
        return None
    if not isinstance(raw_data, Mapping):
        return None
    raw = dict(raw_data)
    if base_amount is None or int(base_amount) <= 0:
        return None
    if predicted_price is None or int(predicted_price) <= 0:
        return None
    method_code, lwlt_rate = lowest_bid_floor_terms(raw)
    if method_code not in LOWEST_BID_FLOOR_METHOD_CODES or lwlt_rate is None:
        return None
    if classify_price_decision_method(raw) != PriceDecisionMethod.MULTI:
        return None

    distribution = lookup_floor_miss_distribution(
        session=session,
        institution_name=institution_name,
        category=category,
        method_code=method_code,
        min_samples=min_samples,
    )
    result = compute_floor_miss_risk(
        base_amount=base_amount,
        predicted_price=predicted_price,
        lwlt_rate=lwlt_rate,
        distribution=distribution,
        method_code=method_code,
        base_amount_source=base_amount_source,
        comparison_amount=comparison_amount,
        comparison_source=comparison_source,
    )
    if result is None:
        return None
    result["amounts_hidden"] = (
        False if base_amount_source == "public_basis" else _is_unit_price_announcement(bid_name)
    )
    return result
