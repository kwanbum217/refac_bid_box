"""단가계약 공고의 금액 구간을 공고 낙찰하한율로 정합니다.

단가계약은 DB 추정가격 칸에 1단위 단가(예: 톤당 150,000원)가 들어 있어 그대로 쓰면
항상 가장 낮은 금액 구간이 잡힙니다. 공고 하한율과 같은 구간이 기준표에 하나뿐이면
그 구간의 금액을 씁니다. 그 밖에는 첨부 인용문이 지목한 구간, 총액 예산이 드는 구간
순으로 쓰고, 둘 다 없으면 후보 구간의 계산 조건이 모두 같을 때만 계산합니다.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Hashable, Iterable, Sequence
from dataclasses import dataclass
from decimal import ROUND_DOWN, Decimal, InvalidOperation
from typing import Any

from src.app.services.evaluation_rules_core import PriceBand

# 적격심사 용역의 총액 추정가격은 이보다 작지 않아, 이 아래 값은 1단위 단가로 봅니다.
UNIT_PRICE_CEILING = Decimal("1000000")
# 예산 칸도 단가를 담는 공고가 있어 이 금액 이상일 때만 총액으로 믿습니다.
TOTAL_BUDGET_FLOOR = Decimal("10000000")
_VAT_DIVISOR = Decimal("1.1")
UNIT_PRICE_UNRESOLVED_MESSAGE = (
    "공고의 추정가격 칸에 1단위 단가가 적혀 있어 금액 구간을 정할 수 없습니다. "
    "공고문에 적힌 총 추정가격을 입력해 주십시오."
)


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


def unit_price_of(raw_data: Any) -> Decimal | None:
    """추정가격 칸이 1단위 단가이면 그 값을 돌려줍니다."""
    raw = raw_data if isinstance(raw_data, dict) else {}
    price = _amount(raw.get("presmptPrce"))
    return price if price is not None and price < UNIT_PRICE_CEILING else None


def _total_budgets(raw: dict[str, Any]) -> tuple[Decimal, ...]:
    budget = _amount(raw.get("asignBdgtAmt")) or _amount(raw.get("bdgtAmt"))
    if budget is None or budget < TOTAL_BUDGET_FLOOR:
        return ()
    return ((budget / _VAT_DIVISOR).to_integral_value(ROUND_DOWN), budget)


_STATED_PHRASE = re.compile(r"(?:추정\s*가격|사업\s*예산|용역\s*예정\s*금액)[^.」\]>』)]{0,30}")
_STATED_LIMIT = re.compile(r"(\d+(?:\.\d+)?)\s*억\s*원?\s*(미만|이상)")
# '추정가격' 말이 없어도 "5억원 미만 2억원 이상" 처럼 위아래가 함께 적히면 구간 지목입니다.
_STATED_PAIR = re.compile(
    r"\d+(?:\.\d+)?\s*억\s*원?\s*(?:미만\s*~?\s*\d+(?:\.\d+)?\s*억\s*원?\s*이상"
    r"|이상\s*~?\s*\d+(?:\.\d+)?\s*억\s*원?\s*미만)"
)


def stated_price_range(quote: str | None) -> tuple[Decimal, Decimal | None] | None:
    """인용문이 '추정가격 N억원 이상·미만' 으로 지목한 범위입니다. 서로 어긋나면 None 입니다."""
    limits = [
        (Decimal(value) * Decimal("100000000"), side)
        for phrase in (*_STATED_PHRASE.findall(quote or ""), *_STATED_PAIR.findall(quote or ""))
        for value, side in _STATED_LIMIT.findall(phrase)
    ]
    if not limits:
        return None
    lower = max((value for value, side in limits if side == "이상"), default=Decimal("0"))
    upper = min((value for value, side in limits if side == "미만"), default=None)
    return (lower, upper) if upper is None or lower < upper else None


def stated_range_contains(stated: tuple[Decimal, Decimal | None], amount: Decimal) -> bool:
    """금액이 인용문이 지목한 추정가격 구간 안에 있는지 봅니다."""
    lower, upper = stated
    return amount >= lower and (upper is None or amount < upper)


def unit_price_out_of_band_message(stated: tuple[Decimal, Decimal | None], entered: Decimal) -> str:
    return (
        f"입력한 총액 {entered:,.0f}원은 공고문이 적은 추정가격 구간 "
        f"{_won_range(*stated)} 밖입니다. 공고문이 지목한 구간 안의 총액을 입력해 주십시오."
    )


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


def settle_unit_price(
    breakpoints: Iterable[Decimal],
    price_band_of: Callable[[Decimal], tuple[Decimal, Decimal | None]],
    lwlt_of: Callable[[Decimal], Decimal | None],
    conditions_of: Callable[[Decimal], Hashable],
    announced_lwlt: Any,
    raw_data: dict[str, Any],
    quote: str | None = None,
) -> tuple[UnitPriceBand, bool] | None:
    """단가 공고의 구간 판정 금액과, 단가를 그대로 쓸 때와 결과가 달라지는지를 돌려줍니다.

    breakpoints 는 계산 조건이 바뀔 수 있는 모든 금액 경계입니다. 공고 하한율과 같은 구간을
    후보로 삼고(없으면 전부), 인용문이 지목한 범위가 있으면 그 안으로 좁힙니다. 총액 예산이
    드는 후보를 쓰고, 아니면 후보의 계산 조건이 모두 같을 때만 정합니다. 정할 수 없으면
    None 입니다.
    """
    unit_price = unit_price_of(raw_data)
    assert unit_price is not None
    stated = stated_price_range(quote)
    edges = [Decimal("0"), *sorted(set(breakpoints) | set(filter(None, stated or ())))]
    intervals = list(zip(edges, [*edges[1:], None], strict=True))

    def sample(lower: Decimal, upper: Decimal | None) -> Decimal:
        if lower:
            return lower
        return upper - 1 if upper is not None else unit_price

    lwlt = _amount(announced_lwlt)
    candidates = [item for item in intervals if lwlt_of(sample(*item)) == lwlt] or intervals
    if stated is not None:
        candidates = [
            (lower, upper)
            for lower, upper in candidates
            if lower >= stated[0]
            and (stated[1] is None or (upper is not None and upper <= stated[1]))
        ]
        if not candidates:
            return None
    amount = next(
        (
            total
            for total in _total_budgets(raw_data)
            for lower, upper in candidates
            if lower <= total and (upper is None or total < upper)
        ),
        None,
    )
    if amount is None:
        lowest_only = {price_band_of(sample(*item)) for item in candidates} == {
            price_band_of(unit_price)
        }
        if stated is None and _total_budgets(raw_data) and not lowest_only:
            return None
        if len({conditions_of(sample(*item)) for item in candidates}) != 1:
            return None
        amount = sample(*candidates[0])
    changed = conditions_of(amount) != conditions_of(unit_price)
    lower, upper = price_band_of(amount)
    basis = (
        f"추정가격 {_won_range(lower, upper)} 구간으로"
        if lower or upper is not None
        else "총액 기준으로"
    )
    return (
        UnitPriceBand(
            amount=amount,
            notice=(
                f"공고의 추정가격 칸에는 1단위 단가({unit_price:,.0f}원)가 적혀 있어, "
                f"{basis} 계산했습니다."
            ),
        ),
        changed,
    )
