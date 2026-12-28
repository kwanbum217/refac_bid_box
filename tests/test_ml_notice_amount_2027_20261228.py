"""ML 특징용 연도별 고시금액 표의 2027~2028년 값 등록 시험."""

from __future__ import annotations

import pytest


def _feature_map(timestamp: str, price: int) -> dict[str, object]:
    from src.ml.features import build_default_feature_map

    return build_default_feature_map(
        {
            "openg_dt": timestamp,
            "presmpt_prce": price,
            "inst_hist_rate": 0.9,
            "inst_sample_cnt": 10,
            "inst_ewm_rate": 0.9,
            "is_repeat": 0,
            "repeat_cnt": 0,
            "repeat_hist_rate": 0.9,
            "repeat_prev_rate": 0.9,
        }
    )


def test_ml_feature_uses_250m_for_2027_and_2028() -> None:
    from src.ml.notice_amount import NOTICE_AMOUNT_BY_YEAR

    assert NOTICE_AMOUNT_BY_YEAR.get(2027) == 250_000_000
    assert NOTICE_AMOUNT_BY_YEAR.get(2028) == 250_000_000

    for timestamp in ("2027-01-01T00:00:00", "2028-12-31T23:59:59"):
        under = _feature_map(timestamp, 240_000_000)
        over = _feature_map(timestamp, 260_000_000)
        assert under["notice_amt_ratio"] == pytest.approx(240_000_000 / 250_000_000)
        assert under["is_over_notice_amt"] == 0.0
        assert over["notice_amt_ratio"] == pytest.approx(260_000_000 / 250_000_000)
        assert over["is_over_notice_amt"] == 1.0


def test_ml_feature_unchanged_for_2021_to_2026_and_2029() -> None:
    from src.ml.notice_amount import DEFAULT_NOTICE_AMOUNT, NOTICE_AMOUNT_BY_YEAR

    expected_amounts = {
        2021: 220_000_000,
        2022: 220_000_000,
        2023: 220_000_000,
        2024: 220_000_000,
        2025: 230_000_000,
        2026: 230_000_000,
        2029: 220_000_000,
    }
    assert DEFAULT_NOTICE_AMOUNT == 220_000_000
    assert NOTICE_AMOUNT_BY_YEAR.get(2023) == 220_000_000
    assert NOTICE_AMOUNT_BY_YEAR.get(2024) == 220_000_000
    assert NOTICE_AMOUNT_BY_YEAR.get(2025) == 230_000_000
    assert NOTICE_AMOUNT_BY_YEAR.get(2026) == 230_000_000

    for year, amount in expected_amounts.items():
        result = _feature_map(f"{year}-06-01T10:00:00", 240_000_000)
        assert result["notice_amt_ratio"] == pytest.approx(240_000_000 / amount)
        assert result["is_over_notice_amt"] == 1.0


def test_boundary_uses_2026_amount_on_2026_12_31_and_2027_amount_on_2027_01_01() -> None:
    before = _feature_map("2026-12-31T23:59:59", 240_000_000)
    after = _feature_map("2027-01-01T00:00:00", 240_000_000)

    assert before["notice_amt_ratio"] == pytest.approx(240_000_000 / 230_000_000)
    assert before["is_over_notice_amt"] == 1.0
    assert after["notice_amt_ratio"] == pytest.approx(240_000_000 / 250_000_000)
    assert after["is_over_notice_amt"] == 0.0
