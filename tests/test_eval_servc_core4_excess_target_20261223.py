"""core4 낙찰하한율 초과분 타깃 오프라인 실험의 순수 로직 시험."""

from __future__ import annotations

import numpy as np
import pandas as pd


def test_award_family_separates_three_award_methods():
    from scripts.eval_servc_core4_excess_target import award_family

    assert award_family("적격심사제-추정가격 2억원 미만인 용역") == "적격심사"
    assert award_family("제한적최저가(낙찰하한율)-제한적최저가(낙찰하한율)") == "제한적최저가"
    assert award_family("소액수의견적-소액수의견적(2인 이상 견적 제출)") == "소액수의견적"
    assert award_family("공고서참조") == "기타"
    assert award_family(None) == "기타"


def test_assign_window_boundaries_match_predeclared_dates():
    from scripts.eval_servc_core4_excess_target import assign_window

    assert assign_window("2025-10-31 23:59:59") is None
    assert assign_window("2025-11-01 00:00:00") == "A"
    assert assign_window("2025-12-31 23:59:59") == "A"
    assert assign_window("2026-01-01 00:00:00") == "B"
    assert assign_window("2026-05-25 23:59:59") == "B"
    assert assign_window("2026-05-26 00:00:00") == "C"
    assert assign_window("2026-11-15 23:59:59") == "C"
    assert assign_window("2026-11-16 00:00:00") == "D"
    assert assign_window("2026-12-31 00:00:00") == "D"
    assert assign_window(None) is None


def test_floor_and_excess_predictions_clamp_to_zero_excess():
    from scripts.eval_servc_core4_excess_target import (
        apply_excess_prediction,
        apply_floor_rule,
    )

    lwlt = np.array([80.0, 85.5, 90.0])
    assert np.allclose(apply_floor_rule([79.0, 86.0, 90.0], lwlt), [80.0, 86.0, 90.0])
    assert np.allclose(apply_excess_prediction(lwlt, [-0.5, 0.0, 0.25]), [80.0, 85.5, 90.25])


def test_median_excess_uses_only_lwlt_present_rows_and_falls_back():
    from scripts.eval_servc_core4_excess_target import (
        apply_median_excess,
        training_excess_medians,
    )

    frame = pd.DataFrame(
        {
            "winning_rate": [90.2, 90.4, 90.1, 99.0, 80.5],
            "raw_lwlt": [90.0, 90.0, 90.0, 40.0, np.nan],
            "family": ["적격심사", "적격심사", "적격심사", "소액수의견적", "적격심사"],
        }
    )
    medians, fallback = training_excess_medians(frame)

    assert np.isclose(medians["적격심사"], 0.2)
    assert np.isclose(medians["소액수의견적"], 59.0)
    assert np.isclose(fallback, 0.3)

    result = apply_median_excess(
        [90.0, 90.0, 90.0],
        ["적격심사", "소액수의견적", "제한적최저가"],
        {"적격심사": 0.2, "소액수의견적": -3.0},
        fallback,
    )
    assert np.allclose(result, [90.2, 90.0, 90.3])


def test_score_predictions_reports_mae_median_and_hit_rates():
    from scripts.eval_servc_core4_excess_target import score_predictions

    actual = np.array([90.0, 90.0, 90.0, 90.0])
    prediction = np.array([90.05, 90.4, 91.0, 92.0])

    score = score_predictions(actual, prediction)

    assert score["n"] == 4
    assert np.isclose(score["MAE"], (0.05 + 0.4 + 1.0 + 2.0) / 4)
    assert np.isclose(score["중앙오차"], np.median([0.05, 0.4, 1.0, 2.0]))
    assert np.isclose(score["0.1%p 적중%"], 25.0)
    assert np.isclose(score["0.5%p 적중%"], 50.0)


def test_paired_stats_uses_notice_level_bootstrap_and_significance():
    from scripts.eval_servc_core4_excess_target import paired_stats

    rng = np.random.default_rng(7)
    notices = [f"N{idx}" for idx in range(60)]
    base_err = rng.uniform(0.4, 0.8, size=60)
    cand_err = base_err - 0.15

    result = paired_stats(base_err, cand_err, notices, rounds=300, seed=42)

    assert result["공고수"] == 60
    assert result["평균차"] < 0
    assert result["CI상한"] < 0
    assert result["t"] < -1.96
    assert result["유의"] is True

    worse = paired_stats(base_err, base_err + 0.15, notices, rounds=300, seed=42)
    assert worse["유의"] is False

    noise_cand = base_err + rng.normal(0.0, 0.05, size=60)
    noise = paired_stats(base_err, noise_cand, notices, rounds=300, seed=42)
    assert noise["유의"] is False


def test_paired_stats_bootstrap_is_notice_grouped_and_deterministic():
    from scripts.eval_servc_core4_excess_target import paired_stats

    notices = ["A", "A", "B", "C", "D", "E"]
    base = np.array([0.5, 0.5, 0.4, 0.6, 0.5, 0.7])
    cand = np.array([0.3, 0.3, 0.3, 0.5, 0.4, 0.6])

    first = paired_stats(base, cand, notices, rounds=200, seed=11)
    second = paired_stats(base, cand, notices, rounds=200, seed=11)
    doubled = paired_stats(
        np.repeat(base, 2), np.repeat(cand, 2), np.repeat(notices, 2), rounds=200, seed=11
    )

    assert first["공고수"] == 5
    assert first["CI하한"] == second["CI하한"]
    assert first["CI상한"] == second["CI상한"]
    assert np.isclose(first["CI하한"], doubled["CI하한"])
    assert np.isclose(first["CI상한"], doubled["CI상한"])


def _verdict_rows_and_pairs() -> tuple[list[dict], list[dict]]:
    methods = ("가", "나", "다", "라", "마", "바")
    base_mae = {"가": 1.0, "나": 0.9, "다": 0.8, "라": 0.7, "마": 0.5, "바": 0.6}
    hits = {"가": 60.0, "나": 61.0, "다": 62.0, "라": 63.0, "마": 70.0, "바": 68.0}
    rows = []
    for window in ("A", "B", "C", "D"):
        for seed in (42, 7, 2024):
            for method in methods:
                rows.append(
                    {
                        "방식": method,
                        "구간": window,
                        "시드": seed,
                        "MAE": base_mae[method],
                        "0.5%p 적중%": hits[method],
                    }
                )
    pairs = []
    for cand in ("마", "바"):
        for base in ("나", "다", "라"):
            for seed in (42, 7, 2024):
                pairs.append(
                    {
                        "후보": cand,
                        "기준선": base,
                        "시드": seed,
                        "평균차": base_mae[cand] - base_mae[base],
                        "CI상한": -0.05,
                        "t": -4.0,
                    }
                )
    return rows, pairs


def test_decide_verdict_accepts_candidate_that_beats_all_baselines_in_all_windows():
    from scripts.eval_servc_core4_excess_target import decide_verdict

    rows, pairs = _verdict_rows_and_pairs()

    verdict = decide_verdict(rows, pairs)

    assert verdict["verdict"] == "candidate"
    assert verdict["selected"] == "마"
    assert verdict["passed"] == ["마", "바"]


def test_decide_verdict_rejects_when_direction_breaks_in_one_window_or_seed():
    from scripts.eval_servc_core4_excess_target import decide_verdict

    rows, pairs = _verdict_rows_and_pairs()
    for row in rows:
        if row["방식"] == "마" and row["구간"] == "B" and row["시드"] == 7:
            row["MAE"] = 0.85

    verdict = decide_verdict(rows, pairs, candidates=("마",))

    assert verdict["verdict"] == "rejected"
    assert verdict["passed"] == []
    assert verdict["reasons"]["마"]


def test_decide_verdict_rejects_when_paired_difference_not_significant():
    from scripts.eval_servc_core4_excess_target import decide_verdict

    rows, pairs = _verdict_rows_and_pairs()
    for pair in pairs:
        if pair["후보"] == "마" and pair["기준선"] == "라" and pair["시드"] == 7:
            pair["CI상한"] = 0.01

    verdict = decide_verdict(rows, pairs, candidates=("마",))

    assert verdict["verdict"] == "rejected"


def test_decide_verdict_rejects_when_half_point_hit_rate_degrades():
    from scripts.eval_servc_core4_excess_target import decide_verdict

    rows, pairs = _verdict_rows_and_pairs()
    for row in rows:
        if row["방식"] == "마":
            row["0.5%p 적중%"] = 55.0

    verdict = decide_verdict(rows, pairs, candidates=("마",))

    assert verdict["verdict"] == "rejected"


def test_decide_verdict_rejects_when_confirmation_window_direction_breaks():
    from scripts.eval_servc_core4_excess_target import decide_verdict

    rows, pairs = _verdict_rows_and_pairs()
    for row in rows:
        if row["방식"] == "마" and row["구간"] == "D" and row["시드"] == 42:
            row["MAE"] = 0.71

    verdict = decide_verdict(rows, pairs, candidates=("마",))

    assert verdict["verdict"] == "rejected"
