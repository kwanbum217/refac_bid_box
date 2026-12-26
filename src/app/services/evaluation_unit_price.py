"""단가계약 공고의 금액 구간을 공고 낙찰하한율로 정합니다.

단가계약은 DB 추정가격 칸에 1단위 단가(예: 톤당 150,000원)가 들어 있어 그대로 쓰면
항상 가장 낮은 금액 구간이 잡힙니다. 공고 하한율과 같은 구간이 기준표에 하나뿐이면
그 구간의 금액을 씁니다.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import ROUND_DOWN, Decimal, InvalidOperation
from typing import Any

from src.app.services.evaluation_rules_core import PriceBand

# 적격심사 용역의 총액 추정가격은 이보다 작지 않아, 이 아래 값은 1단위 단가로 봅니다.
UNIT_PRICE_CEILING = Decimal("1000000")
# 예산 칸도 단가를 담는 공고가 있어 이 금액 이상일 때만 총액으로 믿습니다.
TOTAL_BUDGET_FLOOR = Decimal("10000000")
_VAT_DIVISOR = Decimal("1.1")


@dataclass(frozen=True)
class UnitPriceBand:
    """단가 대신 구간 판정에 쓸 금액과 사용자 안내."""

    amount: Decimal
    notice: str


def _amount(value: Any) -> Decimal | None:
    try:
        parsed = Decimal(str(value).replace(",", "").strip())
    except InvalidOperation:
        return None
    return parsed if parsed.is_finite() and parsed > 0 else None


def _won_range(lower: Decimal, upper: Decimal | None) -> str:
    def text(value: Decimal) -> str:
        return f"{(value / Decimal('100000000')).normalize():f}억원"

    if not lower and upper is not None:
        return f"{text(upper)} 미만"
    if upper is None:
        return f"{text(lower)} 이상"
    return f"{text(lower)} 이상 {text(upper)} 미만"


def unit_price_band(
    bands: Sequence[PriceBand],
    announced_lwlt: Any,
    raw_data: dict[str, Any] | None,
) -> UnitPriceBand | None:
    """단가 공고에서 공고 하한율과 같은 구간이 정확히 하나면 그 구간의 금액을 돌려줍니다.

    총액 예산이 있으면 부가세를 뺀 금액이나 예산이 그 구간에 들어야 하며, 어긋나면 None
    입니다. 총액 예산이 없으면 구간의 경계 금액을 씁니다.
    """
    raw = raw_data if isinstance(raw_data, dict) else {}
    unit_price = _amount(raw.get("presmptPrce"))
    lwlt = _amount(announced_lwlt)
    if unit_price is None or unit_price >= UNIT_PRICE_CEILING or lwlt is None:
        return None
    matches = [index for index, band in enumerate(bands) if band.lwlt_rate == lwlt]
    if len(matches) != 1:
        return None
    index = matches[0]
    lower = bands[index - 1].upper_bound if index else Decimal("0")
    upper = bands[index].upper_bound
    assert lower is not None

    budget = _amount(raw.get("asignBdgtAmt")) or _amount(raw.get("bdgtAmt"))
    if budget is not None and budget >= TOTAL_BUDGET_FLOOR:
        totals = ((budget / _VAT_DIVISOR).to_integral_value(ROUND_DOWN), budget)
        amount = next(
            (total for total in totals if lower <= total and (upper is None or total < upper)),
            None,
        )
        if amount is None:
            return None
    else:
        amount = lower or upper - 1 if upper is not None else lower

    return UnitPriceBand(
        amount=amount,
        notice=(
            f"공고의 추정가격 칸에는 1단위 단가({unit_price:,.0f}원)가 적혀 있어, 공고 "
            f"낙찰하한율({lwlt:f}%)이 적용되는 추정가격 {_won_range(lower, upper)} 구간으로 "
            "계산했습니다."
        ),
    )
