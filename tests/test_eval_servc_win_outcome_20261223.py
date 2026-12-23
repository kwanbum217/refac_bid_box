from __future__ import annotations

import importlib
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load(module_name: str):
    assert (ROOT / "scripts" / f"{module_name}.py").exists()
    return importlib.import_module(f"scripts.{module_name}")


def test_required_scripts_exist():
    for name in (
        "eval_servc_win_outcome.py",
        "eval_servc_notice_time_history.py",
        "eval_servc_competition_interval.py",
    ):
        assert (ROOT / "scripts" / name).exists()


def test_win_simulation_matches_twelve_hand_calculations():
    module = _load("eval_servc_win_outcome")
    cases = [
        # (B, P, W, L, pred, sajeong, expected_win, expected_floor_fail, expected_high_fail)
        (1000, 1000, 900, 80.0, 80.0, None, True, False, False),
        (1000, 1000, 900, 80.0, 79.9, None, False, True, False),
        (1000, 1000, 900, 80.0, 90.0, None, False, False, True),
        (1000, 1000, 900, 80.0, 89.9, None, True, False, False),
        (1000, 1000, 900, 80.0, 80.0, 100.0, True, False, False),
        (1000, 1000, 900, 80.0, 80.0, 99.0, False, True, False),
        (1000, 1000, 900, 80.0, 89.0, 101.0, True, False, False),
        (1000, 1000, 900, 80.0, 89.0, 102.0, False, False, True),
        (2000, 1800, 1650, 87.745, 87.745, None, False, False, True),
        (2000, 1800, 1650, 87.745, 80.0, None, True, False, False),
        (2000, 1800, 1650, 87.745, 80.0, 95.0, False, True, False),
        (2000, 1800, 1650, 87.745, 80.0, 100.0, True, False, False),
    ]
    for index, (
        base,
        price,
        win_amt,
        floor,
        pred,
        sajeong,
        exp_win,
        exp_floor,
        exp_high,
    ) in enumerate(cases):
        out = module.simulate_bid_outcomes(
            base_amount=base,
            presumed_price=price,
            winning_amount=win_amt,
            floor_rate=floor,
            predicted_rate=pred,
            sajeong_rate=sajeong,
        )
        assert bool(out["win"][0]) is exp_win, f"case {index}"
        assert bool(out["fail_floor"][0]) is exp_floor, f"case {index}"
        assert bool(out["fail_high"][0]) is exp_high, f"case {index}"
        assert np.isclose(
            out["floor_amount"][0],
            price * floor / 100.0,
        )
        expected_bid = base * pred / 100.0
        if sajeong is not None:
            expected_bid *= sajeong / 100.0
        assert np.isclose(out["bid_amount"][0], expected_bid)


def test_win_verdict_and_paired_binary_test_boundaries():
    module = _load("eval_servc_win_outcome")
    assert module.judge_win_verdict(0.0100, 0.049, 0.004, 0.006) == "우세"
    assert module.judge_win_verdict(0.0099, 0.001, 0.004, 0.006) != "우세"
    assert module.judge_win_verdict(-0.0100, 0.049, -0.004, -0.006) == "열세"
    assert module.judge_win_verdict(0.0200, 0.200, 0.004, 0.006) != "우세"

    base = np.array([0, 0, 1, 1, 0, 0, 0, 0], dtype=bool)
    candidate = np.array([1, 0, 1, 1, 1, 0, 0, 0], dtype=bool)
    result = module.paired_binary_test(base, candidate)
    assert result["n_01"] == 2
    assert result["n_10"] == 0
    assert np.isclose(result["diff"], 0.25)
    assert 0.0 < result["p_value"] < 1.0


def test_error_diagnostics_marks_small_groups_underpowered():
    module = _load("eval_servc_win_outcome")
    actual = np.array([90.0, 91.0, 92.0, 93.0])
    predicted = np.array([90.5, 90.0, 93.5, 93.0])
    result = module.diagnostic_summary(actual, predicted)
    assert result["n"] == 4
    assert result["sufficient"] is False
    assert np.isclose(result["mae"], 0.75)
    assert np.isclose(result["bias"], 0.25)
    assert np.isclose(result["error_gt_1pct"], 0.25)

    big = module.diagnostic_summary(np.zeros(30), np.ones(30))
    assert big["n"] == 30
    assert big["sufficient"] is True


def test_announcement_history_uses_strictly_prior_openings_only():
    module = _load("eval_servc_notice_time_history")
    rows = []
    for day in range(1, 9):
        rows.append(
            {
                "bid_ntce_no": f"N{day}",
                "dminstt_nm": "기관A",
                "bid_ntce_nm": "2025학년도 등굣길 통학버스 임차 용역",
                "bid_ntce_dt": pd.Timestamp(f"2024-12-{day:02d} 09:00:00"),
                "openg_dt": pd.Timestamp(f"2025-01-{day:02d} 10:00:00"),
                "winning_rate": 78.0 + 2.0 * day,
                "lwlt_rate": 87.0,
            }
        )
    target = {
        "bid_ntce_no": "NT",
        "dminstt_nm": "기관A",
        "bid_ntce_nm": "2025학년도 등굣길 통학버스 임차 용역",
        "bid_ntce_dt": pd.Timestamp("2025-01-06 12:00:00"),
        "openg_dt": pd.Timestamp("2025-01-10 10:00:00"),
        "winning_rate": 90.0,
        "lwlt_rate": 87.0,
    }
    frame = pd.DataFrame([target, *reversed(rows)])
    out = module.attach_announcement_history(frame)
    got = out.set_index("bid_ntce_no").loc["NT"]
    # 1~5일 개찰 5건은 1/6 12:00 이전이지만 6일 10:00 개찰 결과는 포함한다.
    # 7~8일 개찰 결과는 제외한다.
    assert got["inst_sample_cnt"] == 6
    assert got["inst_hist_rate"] == pytest.approx(np.mean([80, 82, 84, 86, 88, 90]) / 100.0)
    decay = 0.5 ** (1.0 / 20.0)
    numerator = denominator = 0.0
    for rate in [80.0, 82.0, 84.0, 86.0, 88.0, 90.0]:
        numerator = rate + decay * numerator
        denominator = 1.0 + decay * denominator
    assert got["inst_ewm_rate"] == pytest.approx(numerator / denominator / 100.0)
    assert got["repeat_cnt"] == 6
    assert got["repeat_hist_rate"] == pytest.approx(0.85)
    assert got["repeat_prev_rate"] == pytest.approx(0.90)
    assert got["repeat_days_since"] == pytest.approx(0.0833333333, abs=1e-6)


def test_time_history_verdict_uses_upper_bound_threshold():
    module = _load("eval_servc_notice_time_history")
    assert module.time_history_verdict({"현재": 0.0050, "새": 0.0049}) == "채택 권고"
    assert module.time_history_verdict({"현재": 0.0051, "새": 0.0049}) == "기각"
    assert module.time_history_verdict({"현재": None, "새": 0.0}) == "판정 불가"


def test_competition_quantile_loss_and_decision_boundaries():
    module = _load("eval_servc_competition_interval")
    y = np.array([1.0, 3.0])
    preds = {0.1: np.array([0.0, 2.0]), 0.5: np.array([1.0, 2.0]), 0.9: np.array([2.0, 4.0])}
    loss = module.mean_pinball_loss(y, preds)
    manual = (
        module.pinball_loss(y, preds[0.1], 0.1).mean()
        + module.pinball_loss(y, preds[0.5], 0.5).mean()
        + module.pinball_loss(y, preds[0.9], 0.9).mean()
    ) / 3.0
    assert loss == pytest.approx(manual)
    assert module.judge_competition_result(0.0100, -1e-9, 0.88) == "성공"
    assert module.judge_competition_result(0.0100, -1e-9, 0.92) == "성공"
    assert module.judge_competition_result(0.0100, -1e-9, 0.9201) == "기각"
    assert module.judge_competition_result(0.0099, -1.0, 0.90) == "기각"
    assert module.judge_competition_result(0.0500, 0.0, 0.90) == "기각"


def test_competition_log_excess_target_clips_nonpositive_to_epsilon():
    module = _load("eval_servc_competition_interval")
    winning = np.array([90.0, 88.0, 87.0], dtype=float)
    lwlt = np.array([88.0, 88.0, 88.0], dtype=float)
    got = module.log_excess_target(winning, lwlt)
    assert np.allclose(got, np.log(np.array([2.0, 0.001, 0.001])))


def test_diagnostic_grouping_suppresses_small_groups():
    module = _load("eval_servc_win_outcome")
    frame = pd.DataFrame(
        {
            "group": ["a"] * 10 + ["b"] * 30,
            "actual": [90.0] * 40,
            "predicted": [90.5] * 10 + [91.5] * 30,
        }
    )
    table = module.grouped_diagnostics(frame, "group", "actual", "predicted")
    rows = {str(row["group"]): row for row in table}
    assert rows["a"]["sufficient"] is False
    assert rows["b"]["sufficient"] is True
    assert np.isclose(rows["b"]["mae"], 1.5)


def test_ten_real_notices_match_hand_calculated_bid_outcomes():
    module = _load("eval_servc_win_outcome")
    rows = [
        (
            "R25BK01116940",
            482565120.0,
            481597600.0,
            423830960.0,
            87.995,
            88.00254503181947,
            88.00027432535444,
            (False, False, True),
            (False, False, True),
        ),
        (
            "R25BK01156039",
            368933000.0,
            368969950.0,
            323768820.0,
            87.745,
            87.76167116393258,
            87.75008108610142,
            (False, False, True),
            (False, True, False),
        ),
        (
            "R25BK01169598",
            416744000.0,
            416779475.0,
            365711200.0,
            87.745,
            87.745,
            87.75548704122019,
            (False, True, False),
            (False, False, True),
        ),
        (
            "R25BK01116971",
            353633390.0,
            357571150.0,
            314784999.0,
            87.995,
            88.00219398690723,
            88.00050028091532,
            (False, True, False),
            (False, True, False),
        ),
        (
            "R25BK01125158",
            8464104000.0,
            8423243600.0,
            7484800000.0,
            87.995,
            88.60160623170647,
            88.07050586164468,
            (False, False, True),
            (True, False, False),
        ),
        (
            "R25BK01194422",
            100557820.0,
            100574975.0,
            88529550.0,
            88.0,
            88.0,
            88.02554960899121,
            (False, True, False),
            (True, False, False),
        ),
        (
            "R25BK01174910",
            783318000.0,
            780760475.0,
            687470200.0,
            87.745,
            87.745,
            87.78640490820744,
            (True, False, False),
            (False, False, True),
        ),
        (
            "R25BK01188291",
            521385000.0,
            522623325.0,
            460521100.0,
            87.745,
            87.9715855481084,
            87.88912640337365,
            (True, False, False),
            (False, True, False),
        ),
        (
            "R25BK01128363",
            318144000.0,
            315601275.0,
            281606000.0,
            87.745,
            87.76640404673788,
            87.7674936717333,
            (True, False, False),
            (True, False, False),
        ),
        (
            "R26BK01532964",
            1100426000.0,
            1111581625.0,
            999710000.0,
            87.995,
            88.25134374368591,
            88.02880858976091,
            (False, True, False),
            (False, True, False),
        ),
    ]
    assert len(rows) == 10
    for (
        notice,
        base,
        price,
        winning,
        floor,
        na_rate,
        sa_rate,
        expected_na,
        expected_sa,
    ) in rows:
        for predicted, expected in ((na_rate, expected_na), (sa_rate, expected_sa)):
            out = module.simulate_bid_outcomes(
                base_amount=base,
                presumed_price=price,
                winning_amount=winning,
                floor_rate=floor,
                predicted_rate=predicted,
            )
            got = (
                bool(out["win"][0]),
                bool(out["fail_floor"][0]),
                bool(out["fail_high"][0]),
            )
            assert got == expected, notice
