"""이용권 시계 중복 조회와 HWP 감점 부호 유실 회귀 시험."""

from __future__ import annotations

import dataclasses
from datetime import datetime
from typing import Any

import pytest
from sqlalchemy import select

from scripts.extract_score_params import _hwp_para_text, _hwp_section_flat
from src.app.models.copilot import CopilotPlan, CopilotUsageLedger
from src.app.services.copilot import entitlements, features

# KST 2027-01-31 23:59:59 와 2027-02-01 00:00:00
BEFORE_MONTH_END = datetime(2027, 1, 31, 14, 59, 59)
AFTER_MONTH_END = datetime(2027, 1, 31, 15, 0, 0)


def test_consume_without_now_reads_clock_once(
    isolated_db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(
        features.FEATURES,
        "deep_report",
        dataclasses.replace(features.FEATURES["deep_report"], tier_now=features.TIER_PAID),
    )
    isolated_db.add(CopilotPlan(code="free", monthly_quota=1, features={}, active=True))
    isolated_db.add(
        CopilotUsageLedger(
            user_id=1,
            period_start=entitlements.usage_period_start(AFTER_MONTH_END),
            bid_ntce_no="R27BK00000001",
            bid_ntce_ord="000",
            feature="deep_report",
            units=1,
        )
    )
    isolated_db.commit()

    reads: list[datetime] = []

    def ticking_clock() -> datetime:
        reads.append(BEFORE_MONTH_END if not reads else AFTER_MONTH_END)
        return reads[-1]

    monkeypatch.setattr(entitlements, "utcnow", ticking_clock)

    result = entitlements.consume(
        isolated_db,
        user_id=1,
        feature="deep_report",
        bid_ntce_no="R27BK00000002",
        bid_ntce_ord="000",
    )

    assert len(reads) == 1
    assert (result.allowed, result.charged, result.used) == (True, True, 1)
    row = isolated_db.scalars(
        select(CopilotUsageLedger).where(CopilotUsageLedger.bid_ntce_no == "R27BK00000002")
    ).one()
    assert row.period_start == entitlements.usage_period_start(BEFORE_MONTH_END)


# △ ▲ ▽ ▼ 와 수학 빼기 기호
@pytest.mark.parametrize("sign", ["\u25b3", "\u25b2", "\u25bd", "\u25bc", "\u2212"])
def test_hwp_text_keeps_deduction_sign(sign: str) -> None:
    text = f"신인도 +4.5 ~ {sign}7"
    payload = text.encode("utf-16le")

    assert _hwp_para_text(payload) == text
    assert _hwp_section_flat(payload, records=[]) == text
