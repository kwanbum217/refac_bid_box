"""4개 업종 학습 범위 비교 실험의 순수 로직과 경계 누출 방지 시험."""

from __future__ import annotations

import numpy as np
import pandas as pd


def _estimation_frame() -> pd.DataFrame:
    rows = [
        # 2025-07-09 이전: 면허 표시가 없어 추정 대상 기간
        ("2025-07-08 10:00:00", "인력공급서비스", "시설 경비 파견 용역", 0.0, False),
        ("2025-07-08 11:00:00", "시설물경비서비스", "청사 경비 용역", 0.0, False),
        ("2025-07-08 12:00:00", "건물청소서비스", "청사 청소 및 미화 용역", 0.0, False),
        # 분류명은 맞지만 공고명 단어가 없으면 추정하지 않는다
        ("2025-07-08 13:00:00", "건물청소서비스", "청사 시설관리 용역", 0.0, False),
        # 공고명 단어는 있지만 분류명이 다르면 추정하지 않는다
        ("2025-07-08 14:00:00", "학술연구서비스", "청사 청소 용역", 0.0, False),
        # 2025-07-09 이후: 면허 확인 기간이라 규칙이 맞아도 추정으로 표시하지 않는다
        ("2025-07-09 00:00:00", "건물청소서비스", "청사 청소 용역", 0.0, False),
        ("2025-07-10 10:00:00", "시설물경비서비스", "청사 경비 용역", 0.0, True),
        ("2025-07-10 11:00:00", "학술연구서비스", "연구 용역", 0.0, False),
    ]
    return pd.DataFrame(
        rows,
        columns=["openg_dt", "clsfc_nm", "bid_ntce_nm", "winning_rate", "any4"],
    ).assign(
        openg_dt=lambda df: pd.to_datetime(df["openg_dt"]),
        raw_lwlt=[80.0] * len(rows),
        family=["적격심사"] * len(rows),
        dispatch=[False] * len(rows),
        security=[False] * len(rows),
        sanitation=[False] * len(rows),
        job_placement=[False] * len(rows),
    )


def test_estimation_rule_uses_only_classification_and_notice_text():
    from scripts.eval_servc_core4_training_scope import estimate_core4_industries

    frame = _estimation_frame()
    first = estimate_core4_industries(frame)
    assert first.loc[0, "est_dispatch"]
    assert first.loc[1, "est_security"]
    assert first.loc[2, "est_sanitation"]
    assert not first.loc[3, "est_any4"]
    assert not first.loc[4, "est_any4"]
    assert not first.loc[:, "est_job_placement"].any()

    changed = frame.copy()
    changed["winning_rate"] = [99.0, 10.0, 55.0, 1.0, 95.0, 20.0, 70.0, 30.0]
    second = estimate_core4_industries(changed)
    pd.testing.assert_frame_equal(first, second)


def test_prepare_columns_estimates_only_before_license_labels_and_unions_confirmed():
    from scripts.eval_servc_core4_training_scope import prepare_core4_columns

    prepared = prepare_core4_columns(_estimation_frame())
    assert prepared.loc[0, "estimated_core4"]
    assert prepared.loc[0, "combined_core4"]
    assert not prepared.loc[5, "estimated_core4"]
    assert not prepared.loc[5, "combined_core4"]
    assert prepared.loc[6, "confirmed_core4"]
    assert prepared.loc[6, "combined_core4"]
    assert not prepared.loc[7, "combined_core4"]


def test_arm_masks_and_weights_follow_training_scope_only():
    from scripts.eval_servc_core4_training_scope import (
        arm_mask_and_weights,
        prepare_core4_columns,
    )

    prepared = prepare_core4_columns(_estimation_frame())
    confirmed = prepared["any4"].to_numpy(dtype=bool)
    estimated = prepared["estimated_core4"].to_numpy(dtype=bool)
    combined = confirmed | estimated
    assert confirmed.tolist() == [False, False, False, False, False, False, True, False]
    assert combined.sum() == 4

    mask_a, weights_a = arm_mask_and_weights(prepared, "A")
    assert mask_a.all()
    assert np.allclose(weights_a, 1.0)

    mask_b1, weights_b1 = arm_mask_and_weights(prepared, "B1")
    assert mask_b1.tolist() == confirmed.tolist()
    assert np.allclose(weights_b1, 1.0)

    mask_b2, weights_b2 = arm_mask_and_weights(prepared, "B2")
    assert mask_b2.tolist() == combined.tolist()
    assert np.allclose(weights_b2, 1.0)

    for arm, weight in (("C3", 3.0), ("C10", 10.0), ("C30", 30.0)):
        mask_c, weights_c = arm_mask_and_weights(prepared, arm)
        assert mask_c.all()
        assert np.allclose(weights_c, np.where(combined, weight, 1.0))


def test_estimation_report_has_precision_and_recall_by_industry():
    from scripts.eval_servc_core4_training_scope import estimation_report

    frame = _estimation_frame()
    # 규칙을 정한 기간(2025-07-09~2025-10-31) 행을 추가해 TP/FP/FN 을 만든다.
    tuning_rows = pd.DataFrame(
        [
            (
                "2025-08-01",
                "건물청소서비스",
                "청소 용역",
                80.0,
                90.0,
                "적격심사",
                False,
                False,
                True,
                False,
            ),
            (
                "2025-08-02",
                "건물청소서비스",
                "청소 용역",
                80.0,
                90.0,
                "적격심사",
                False,
                False,
                False,
                False,
            ),
            (
                "2025-08-03",
                "기타서비스",
                "일반 용역",
                80.0,
                90.0,
                "적격심사",
                False,
                False,
                True,
                False,
            ),
        ],
        columns=[
            "openg_dt",
            "clsfc_nm",
            "bid_ntce_nm",
            "raw_lwlt",
            "winning_rate",
            "family",
            "dispatch",
            "security",
            "sanitation",
            "job_placement",
        ],
    )
    tuning_rows["openg_dt"] = pd.to_datetime(tuning_rows["openg_dt"])
    tuning_rows["any4"] = True
    combined = pd.concat([frame, tuning_rows], ignore_index=True)
    report = estimation_report(combined)
    tune = report["periods"]["rule_tuning"]["industries"]["sanitation"]
    assert tune["actual"] == 2
    assert tune["tp"] == 1
    assert tune["fp"] == 1
    assert tune["fn"] == 1
    assert tune["precision"] == 0.5
    assert tune["recall"] == 0.5
    assert report["periods"]["rule_tuning"]["industries"]["job_placement"]["status"] == (
        "excluded_from_estimation"
    )
    assert report["rule"]["uses_winning_rate"] is False


def test_selection_segments_exclude_eval_rows_from_training_and_calibration():
    from scripts.eval_servc_core4_training_scope import (
        SELECTION_SEGMENTS,
        arm_training_rows,
        calibration_rows_from_training,
        prepare_core4_columns,
        select_training_rows,
        selection_eval_mask,
    )

    timestamps = [
        "2025-10-31 23:59:59",
        "2025-11-01 00:00:00",
        "2025-11-02 00:00:00",
        "2025-12-31 23:59:59",
        "2026-01-01 00:00:00",
        "2026-05-25 23:59:59",
        "2026-05-26 00:00:00",
        "2026-11-15 23:59:59",
        "2026-11-16 00:00:00",
    ]
    frame = pd.DataFrame(
        {
            "openg_dt": pd.to_datetime(timestamps),
            "raw_lwlt": [80.0] * len(timestamps),
            "winning_rate": [90.0] * len(timestamps),
            "any4": [True] * len(timestamps),
            "family": ["적격심사"] * len(timestamps),
            "clsfc_nm": ["건물청소서비스"] * len(timestamps),
            "bid_ntce_nm": ["청소 용역"] * len(timestamps),
        }
    )
    prepared = prepare_core4_columns(frame)
    for segment, (start, end) in SELECTION_SEGMENTS.items():
        train_full = select_training_rows(prepared, start, inclusive=False)
        assert len(train_full) >= 0
        if len(train_full):
            assert (train_full["openg_dt"] < start).all()
        eval_mask = selection_eval_mask(prepared, segment)
        eval_rows = prepared.loc[eval_mask]
        assert (eval_rows["openg_dt"] >= start).all()
        assert (eval_rows["openg_dt"] < end).all()
        eval_times = set(eval_rows["openg_dt"])
        assert not set(train_full["openg_dt"]) & eval_times
        cal_rows, _scope = calibration_rows_from_training(train_full)
        if len(cal_rows):
            assert (cal_rows["openg_dt"] < start).all()
            assert not set(cal_rows["openg_dt"]) & eval_times
        for arm in ("A", "B1", "B2", "C3", "C10", "C30"):
            arm_rows, weights = arm_training_rows(train_full, arm)
            if len(arm_rows):
                assert (arm_rows["openg_dt"] < start).all()
                assert not set(arm_rows["openg_dt"]) & eval_times
            assert len(weights) == len(arm_rows)


def test_final_evaluation_rows_never_enter_training_early_stopping_or_calibration():
    from scripts.eval_servc_core4_training_scope import (
        EVAL_START,
        arm_training_rows,
        calibration_rows_from_training,
        final_eval_mask,
        prepare_core4_columns,
        select_training_rows,
    )

    timestamps = [
        "2026-11-16 13:34:44",
        "2026-11-16 13:34:45",
        "2026-11-16 13:34:46",
        "2026-12-01 10:00:00",
    ]
    frame = pd.DataFrame(
        {
            "openg_dt": pd.to_datetime(timestamps),
            "raw_lwlt": [80.0] * len(timestamps),
            "winning_rate": [90.0] * len(timestamps),
            "any4": [True] * len(timestamps),
            "family": ["적격심사"] * len(timestamps),
            "clsfc_nm": ["건물청소서비스"] * len(timestamps),
            "bid_ntce_nm": ["청소 용역"] * len(timestamps),
        }
    )
    prepared = prepare_core4_columns(frame)
    train_full = select_training_rows(prepared, EVAL_START, inclusive=True)
    eval_rows = prepared.loc[final_eval_mask(prepared)]
    assert (train_full["openg_dt"] <= EVAL_START).all()
    assert (eval_rows["openg_dt"] > EVAL_START).all()
    assert not set(train_full["openg_dt"]) & set(eval_rows["openg_dt"])
    assert len(eval_rows) == 2
    cal_rows, _scope = calibration_rows_from_training(train_full)
    assert (cal_rows["openg_dt"] <= EVAL_START).all()
    assert not set(cal_rows["openg_dt"]) & set(eval_rows["openg_dt"])
    for arm in ("A", "B1", "B2", "C3", "C10", "C30"):
        arm_rows, _weights = arm_training_rows(train_full, arm)
        assert (arm_rows["openg_dt"] <= EVAL_START).all()
        assert not set(arm_rows["openg_dt"]) & set(eval_rows["openg_dt"])


def test_score_predictions_reports_error_hit_coverage_width_and_floor():
    from scripts.eval_servc_core4_training_scope import score_predictions

    actual = np.array([90.0, 92.0, 85.0])
    floor = np.array([80.0, 80.0, 80.0])
    point = np.array([90.02, 92.4, 84.0])
    lower = np.array([80.0, 80.0, 80.0])
    upper = np.array([90.1, 93.0, 84.5])
    metrics = score_predictions(actual, floor, point, lower, upper)
    assert math_almost(metrics["mae"], (0.02 + 0.4 + 1.0) / 3)
    assert metrics["hit_rate_005"] == 1.0 / 3.0
    assert metrics["hit_rate_05"] == 2.0 / 3.0
    assert metrics["coverage"] == 2.0 / 3.0
    assert math_almost(metrics["mean_width"], (10.1 + 13.0 + 4.5) / 3)
    assert metrics["below_floor_point"] == 0
    assert metrics["below_floor_low"] == 0


def math_almost(left: float, right: float) -> bool:
    return abs(float(left) - float(right)) < 1e-9


def test_paired_comparison_applies_predeclared_criteria():
    from scripts.eval_servc_core4_training_scope import paired_comparison

    size = 40
    actual = np.full(size, 90.0)
    floor = np.full(size, 80.0)
    base_point = np.full(size, 91.2)
    candidate_point = np.full(size, 90.1)
    base_low = floor.copy()
    candidate_low = floor.copy()
    base_high = np.full(size, 90.0)
    candidate_high = np.full(size, 90.2)
    result = paired_comparison(
        actual,
        base_point,
        candidate_point,
        base_low,
        base_high,
        candidate_low,
        candidate_high,
        floor,
        floor,
    )
    assert result["criteria"]["abs_error_ci_upper_below_zero"] is True
    assert result["criteria"]["hit_rate_diff_ci_lower_ge_minus_1pp"] is True
    assert result["criteria"]["coverage_ge_0_88"] is True
    assert result["criteria"]["width_ratio_le_1_05"] is True
    assert result["criteria"]["below_floor_zero"] is True
    assert result["verdict"] == "pass"

    wide = paired_comparison(
        actual,
        base_point,
        candidate_point,
        base_low,
        base_high,
        candidate_low,
        np.full(size, 91.5),
        floor,
        floor,
    )
    assert wide["criteria"]["width_ratio_le_1_05"] is False
    assert wide["verdict"] == "fail"

    worse = paired_comparison(
        actual,
        base_point,
        np.full(size, 91.6),
        base_low,
        base_high,
        candidate_low,
        candidate_high,
        floor,
        floor,
    )
    assert worse["criteria"]["abs_error_ci_upper_below_zero"] is False
    assert worse["verdict"] == "fail"

    below = paired_comparison(
        actual,
        base_point,
        candidate_point,
        base_low,
        base_high,
        candidate_low,
        candidate_high,
        floor,
        np.full(size, 81.0),
    )
    assert below["criteria"]["below_floor_zero"] is False


def test_selection_summary_chooses_lowest_mean_absolute_error_across_segments_and_seeds():
    from scripts.eval_servc_core4_training_scope import ARMS, summarize_selection

    rows = []
    for arm in ARMS:
        for segment in ("A", "B", "C"):
            for seed in (42, 7, 2024):
                base = 1.0 if arm != "B2" else 0.7
                rows.append(
                    {
                        "segment": segment,
                        "arm": arm,
                        "seed": seed,
                        "mae": base + (0.01 if seed != 42 else 0.0),
                        "hit_rate_005": 0.4,
                        "hit_rate_05": 0.8,
                        "coverage": 0.9,
                        "mean_width": 5.0,
                        "train_rows": 100,
                        "core4_rows": 10,
                    }
                )
    summary, selected = summarize_selection(rows)
    assert selected == "B2"
    assert len(summary) == len(ARMS)
    assert summary[2]["arm"] == "B2"
    assert summary[2]["mean_mae"] < summary[0]["mean_mae"]
    assert summary[2]["mean_train_rows"] == 100.0
    assert summary[2]["mean_core4_rows"] == 10.0
