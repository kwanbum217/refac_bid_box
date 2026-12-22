"""챗봇 예측 답변의 기준 금액·단가·예측 구간 안내 문장."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

_LABELS = {
    "public_basis": "기초금액",
    "budget": "예산금액",
    "estimated_price": "추정가격",
}
_MULTI_SECTIONS = (
    ("unit_price_notice", "1단위 단가 기준 안내:"),
    ("base_amount_notice", "기준 금액 안내:"),
    ("floor_interval_notice", "예측 구간 보정 안내:"),
)


def base_amount_table_label(prediction: dict[str, Any]) -> str:
    if prediction.get("base_amount_is_public_basis"):
        return "기초금액"
    return _LABELS.get(str(prediction.get("base_amount_source") or ""), "기준 금액")


def multi_amount_notice_lines(
    predictions: list[dict[str, Any]], format_bid_number: Callable[[dict[str, Any]], str]
) -> list[str]:
    lines: list[str] = []
    for key, title in _MULTI_SECTIONS:
        items = [item for item in predictions if item.get(key)]
        if items:
            lines.extend(["", title])
            lines.extend(
                f"- {format_bid_number(item.get('bid') or {})}: {item[key]}" for item in items
            )
    return lines


def single_amount_notice_lines(prediction: dict[str, Any]) -> list[str]:
    lines: list[str] = []
    for key, _title in _MULTI_SECTIONS:
        notice = str(prediction.get(key) or "").strip()
        if notice:
            lines.extend(["", notice])
    return lines


def multi_floor_notice_lines(
    predictions: list[dict[str, Any]], markdown_cell: Callable[[Any], str]
) -> list[str]:
    items = [item for item in predictions if item.get("floor_notice")]
    if not items:
        return []
    return ["", "> 낙찰하한율 하한 적용 안내:"] + [
        f"> - {markdown_cell(item['floor_notice'])}" for item in items
    ]
