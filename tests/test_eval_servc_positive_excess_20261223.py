"""scripts/eval_servc_positive_excess.py 의 구조적 양수와 판정 계약 시험."""

from __future__ import annotations

import numpy as np

CANDIDATES = ("사-전체", "사-세방법", "아-전체", "아-세방법", "자")
SEEDS = (42, 7, 2024)
WINDOWS = ("A", "B", "C", "D")
SELECTION_WINDOWS = ("A", "B", "C")


def _make_verdict_inputs() -> tuple[
    list[dict[str, object]],
    list[dict[str, object]],
    list[dict[str, object]],
    dict[str, int],
]:
    results: list[dict[str, object]] = []
    for window in WINDOWS:
        for seed in SEEDS:
            for method in (*CANDIDATES, "가", "나"):
                mae = 0.10
                hit = 95.0
                if method == "가":
                    mae = 0.12
                    hit = 94.0
                elif method == "사-전체":
                    mae = 0.09
                elif method == "자":
                    mae = 0.095
                results.append(
                    {
                        "방식": method,
                        "구간": window,
                        "시드": seed,
                        "MAE": mae,
                        "0.5%p 적중%": hit,
                    }
                )
    paired_selection: list[dict[str, object]] = []
    for candidate in CANDIDATES:
        for seed in SEEDS:
            paired_selection.append(
                {
                    "후보": candidate,
                    "기준선": "가",
                    "시드": seed,
                    "평균차": -0.02,
                    "CI상한": -0.01,
                    "t": -3.0,
                }
            )
            paired_selection.append(
                {
                    "후보": candidate,
                    "기준선": "나",
                    "시드": seed,
                    "평균차": 0.0,
                    "CI상한": 0.001,
                    "t": 0.1,
                }
            )
    paired_remaining = [
        {
            "후보": "자",
            "기준선": "가",
            "시드": seed,
            "평균차": 0.0,
            "CI상한": 0.001,
            "t": 0.1,
        }
        for seed in SEEDS
    ]
    below_floor_counts = dict.fromkeys(CANDIDATES, 0)
    return results, paired_selection, paired_remaining, below_floor_counts


def test_prepare_positive_target_replaces_nonpositive_with_minimum_positive() -> None:
    from scripts.eval_servc_positive_excess import prepare_positive_target

    out = prepare_positive_target([-2.0, 0.0, 0.001, 0.5])
    assert np.allclose(out, [0.001, 0.001, 0.001, 0.5])


def test_log_excess_prediction_is_structurally_positive_without_clipping() -> None:
    from scripts.eval_servc_positive_excess import apply_log_excess_prediction

    base = np.array([87.745, 88.0, 0.0])
    raw = np.array([-20.0, 0.0, -50.0])
    prediction = apply_log_excess_prediction(base, raw)
    assert np.all(prediction >= base)
    assert prediction[0] > base[0]
    assert np.isclose(prediction[0] - base[0], np.exp(-20.0))
    assert np.isclose(prediction[1], 89.0)
    assert prediction[2] > 0.0


def test_unified_base_values_use_floor_or_zero() -> None:
    from scripts.eval_servc_positive_excess import unified_base_values

    out = unified_base_values([87.745, np.nan, 90.0])
    assert np.allclose(out, [87.745, 0.0, 90.0])


def test_below_floor_stats_counts_only_beyond_tolerance() -> None:
    from scripts.eval_servc_positive_excess import below_floor_stats

    lwlt = np.array([87.745, 87.745, 87.745, 87.745])
    prediction = np.array([87.0, 87.745, 87.745 - 1e-10, 90.0])
    stats = below_floor_stats(lwlt, prediction)
    assert stats["n"] == 4
    assert stats["below"] == 1
    assert np.isclose(stats["below_ratio"], 0.25)
    assert np.isclose(stats["shortfall_median"], 0.745)
    assert np.isclose(stats["shortfall_max"], 0.745)


def test_floor_amount_violations_truncates_to_won() -> None:
    from scripts.eval_servc_positive_excess import floor_amount_violations

    base = np.array([10000.0, 10000.0, 10000.0, np.nan])
    lwlt = np.array([87.745, 87.745, 87.745, 87.745])
    prediction = np.array([87.0, 87.7449, 87.745, 90.0])
    stats = floor_amount_violations(base, lwlt, prediction)
    assert stats["n"] == 3
    assert stats["violations"] == 1
    assert np.isclose(stats["violation_ratio"], 1 / 3)


def test_decide_verdict_passes_candidates_and_selects_lowest_mae() -> None:
    from scripts.eval_servc_positive_excess import decide_verdict

    results, paired_selection, paired_remaining, below = _make_verdict_inputs()
    verdict = decide_verdict(results, paired_selection, paired_remaining, below)
    assert verdict["verdict"] == "candidate"
    assert verdict["selected"] == "사-전체"
    assert verdict["passed"] == list(CANDIDATES)
    assert verdict["criteria"]["자"]["6"] is True
    assert verdict["criteria"]["사-전체"]["6"] is None


def test_decide_verdict_rejects_below_floor_prediction() -> None:
    from scripts.eval_servc_positive_excess import decide_verdict

    results, paired_selection, paired_remaining, below = _make_verdict_inputs()
    below["사-전체"] = 1
    verdict = decide_verdict(results, paired_selection, paired_remaining, below)
    assert verdict["criteria"]["사-전체"]["1"] is False
    assert verdict["criteria"]["사-전체"]["2"] is True
    assert "사-전체" not in verdict["passed"]


def test_decide_verdict_requires_all_seed_paired_criteria() -> None:
    from scripts.eval_servc_positive_excess import decide_verdict

    results, paired_selection, paired_remaining, below = _make_verdict_inputs()
    for row in paired_selection:
        if row["후보"] == "아-전체" and row["기준선"] == "가" and row["시드"] == 7:
            row["CI상한"] = 0.0
        if row["후보"] == "아-세방법" and row["기준선"] == "나" and row["시드"] == 7:
            row["CI상한"] = 0.006
    verdict = decide_verdict(results, paired_selection, paired_remaining, below)
    assert verdict["criteria"]["아-전체"]["2"] is False
    assert verdict["criteria"]["아-세방법"]["3"] is False
    assert "아-전체" not in verdict["passed"]
    assert "아-세방법" not in verdict["passed"]


def test_decide_verdict_requires_hit_rate_and_d_confirmation() -> None:
    from scripts.eval_servc_positive_excess import decide_verdict

    results, paired_selection, paired_remaining, below = _make_verdict_inputs()
    for row in results:
        if row["방식"] == "사-세방법" and row["구간"] in SELECTION_WINDOWS:
            row["0.5%p 적중%"] = 90.0
        if row["방식"] == "아-전체" and row["구간"] == "D":
            row["MAE"] = 0.20
    verdict = decide_verdict(results, paired_selection, paired_remaining, below)
    assert verdict["criteria"]["사-세방법"]["4"] is False
    assert verdict["criteria"]["아-전체"]["5"] is False


def test_decide_verdict_unified_requires_remaining_non_inferiority() -> None:
    from scripts.eval_servc_positive_excess import decide_verdict

    results, paired_selection, paired_remaining, below = _make_verdict_inputs()
    for row in paired_remaining:
        if row["시드"] == 7:
            row["CI상한"] = 0.006
    verdict = decide_verdict(results, paired_selection, paired_remaining, below)
    assert verdict["criteria"]["자"]["6"] is False
    assert "자" not in verdict["passed"]
    assert verdict["criteria"]["사-전체"]["6"] is None
