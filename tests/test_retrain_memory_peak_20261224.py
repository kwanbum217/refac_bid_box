"""
tests/test_retrain_memory_peak_20261224.py

용역 재학습 최고 메모리 축소와 학습 결과 보존 회귀 시험.
기존 시험 파일은 수정하지 않고 새 파일로 추가합니다.
"""

from __future__ import annotations

import gc
import weakref
from datetime import datetime, timedelta

import pandas as pd
import pytest
from pandas.testing import assert_frame_equal

from src.ml.features import (
    apply_categorical_dtypes,
    build_feature_frame,
    collect_category_levels,
)
from src.ml.trainer import ModelTrainer


def _frame(rows: int = 240) -> pd.DataFrame:
    base = datetime(2024, 1, 1, 9, 0, 0)
    return pd.DataFrame(
        {
            "presmpt_prce": [100_000_000 + i * 7_000 for i in range(rows)],
            "base_amount": [95_000_000 + i * 7_000 for i in range(rows)],
            "category": ["Servc"] * rows,
            "winning_rate": [85.0 + (i % 12) for i in range(rows)],
            "openg_dt": [base + timedelta(days=i) for i in range(rows)],
            "dminstt_nm": [f"기관{i % 5}" for i in range(rows)],
            "bid_ntce_nm": [f"용역 {i % 40}" for i in range(rows)],
        }
    )


def _fast_hyperparams() -> dict:
    return {
        "lightgbm": {"n_estimators": 8},
        "catboost": {"iterations": 8},
        "lightgbm_quantile": {"n_estimators": 8},
    }


def test_attached_frame_is_released_before_refit(tmp_path, monkeypatch):
    """이력 첨부 중간 프레임이 전량 재적합 시점에 살아 있으면 안 됩니다."""
    import src.ml.trainer as trainer_module

    attached_refs: list[weakref.ref] = []
    original_repeat = trainer_module.attach_repeat_history

    def spy_repeat(*args, **kwargs):
        result = original_repeat(*args, **kwargs)
        attached_refs.append(weakref.ref(result))
        return result

    monkeypatch.setattr(trainer_module, "attach_repeat_history", spy_repeat)

    state: dict[str, bool] = {"released_at_refit": False}
    original_refit = trainer_module._refit_on_full

    def spy_refit(*args, **kwargs):
        gc.collect()
        state["released_at_refit"] = bool(attached_refs) and all(
            ref() is None for ref in attached_refs
        )
        return original_refit(*args, **kwargs)

    monkeypatch.setattr(trainer_module, "_refit_on_full", spy_refit)

    ModelTrainer(registry_dir=str(tmp_path)).train_and_register(
        _frame(rows=240), hyperparams=_fast_hyperparams(), n_folds=3
    )

    assert state["released_at_refit"] is True


def test_training_feeds_only_feature_columns_and_legacy_frames(tmp_path, monkeypatch):
    """학습 경로가 전체 특징 사전 프레임을 끌고 가지 않고 원본 입력만큼만 넘깁니다.

    기준 코드는 97열 특징 프레임과 그 사본을 후보 평가와 재적합에 넘깁니다.
    필요한 열만 남긴 프레임이 이전 경로와 같은 값·순서·분할을 내는지 단언합니다.
    """
    import numpy as np

    import src.ml.trainer as trainer_module
    from src.ml.institution_history import attach_institution_history
    from src.ml.repeat_history import attach_repeat_history
    from src.ml.splitters import (
        TIME_SORT_COLUMN,
        _time_based_kfold_splits,
        _time_based_split,
    )
    from src.ml.training_config import training_features_for_category

    raw = _frame(rows=300)
    raw_before = raw.copy(deep=True)
    feature_columns = list(training_features_for_category(None))

    legacy = attach_repeat_history(attach_institution_history(raw.copy()))
    feat_full = pd.DataFrame(build_feature_frame(legacy.to_dict(orient="records")))
    levels = collect_category_levels(feat_full)
    feat_full = apply_categorical_dtypes(feat_full, levels)
    feat_full[TIME_SORT_COLUMN] = legacy[TIME_SORT_COLUMN].to_numpy()
    y_ref = legacy["winning_rate"].to_numpy()
    train_idx, _, _, _ = _time_based_split(feat_full, y_ref, 0.2)
    X_ref = feat_full[feature_columns]
    df_train_ref = feat_full.iloc[train_idx].reset_index(drop=True)
    folds_ref = _time_based_kfold_splits(df_train_ref, 3)

    captured: dict[str, object] = {"collect_columns": [], "attach_columns": []}
    original_collect = trainer_module._collect_category_levels_chunked

    def spy_collect(df, *args, **kwargs):
        captured["collect_columns"].append(list(df.columns))
        return original_collect(df, *args, **kwargs)

    monkeypatch.setattr(trainer_module, "_collect_category_levels_chunked", spy_collect)

    original_attach = trainer_module.attach_institution_history

    def spy_attach(df, *args, **kwargs):
        captured["attach_columns"].append(list(df.columns))
        return original_attach(df, *args, **kwargs)

    monkeypatch.setattr(trainer_module, "attach_institution_history", spy_attach)

    original_cv = trainer_module._cross_validate_model

    def spy_cv(df, y, model_fn, params, n_folds, feature_columns=None, *args, **kwargs):
        captured["cv_columns"] = list(df.columns)
        captured["cv_y"] = np.asarray(y).copy()
        captured["cv_splits"] = kwargs.get("splits")
        return original_cv(df, y, model_fn, params, n_folds, feature_columns, *args, **kwargs)

    monkeypatch.setattr(trainer_module, "_cross_validate_model", spy_cv)

    original_refit = trainer_module._refit_on_full

    def spy_refit(model_fn, model_type, best_iteration, X, y, hyperparams):
        captured["refit_X"] = X
        captured["refit_y"] = np.asarray(y).copy()
        return original_refit(model_fn, model_type, best_iteration, X, y, hyperparams)

    monkeypatch.setattr(trainer_module, "_refit_on_full", spy_refit)

    ModelTrainer(registry_dir=str(tmp_path)).train_and_register(
        raw, hyperparams=_fast_hyperparams(), n_folds=3
    )

    assert_frame_equal(raw, raw_before)
    expected_attach_columns = [
        column
        for column in ("dminstt_nm", "bid_ntce_nm", "winning_rate", "openg_dt", "category")
        if column in raw.columns
    ]
    assert captured["attach_columns"] == [expected_attach_columns]
    assert captured["collect_columns"] == [feature_columns]
    assert captured["cv_columns"] == feature_columns
    assert np.array_equal(captured["cv_y"], y_ref[train_idx])
    assert len(captured["cv_splits"]) == len(folds_ref)
    for (left_train, left_valid), (right_train, right_valid) in zip(
        captured["cv_splits"], folds_ref, strict=True
    ):
        assert np.array_equal(left_train, right_train)
        assert np.array_equal(left_valid, right_valid)
    assert_frame_equal(captured["refit_X"], X_ref, check_exact=True, check_dtype=True)
    assert np.array_equal(captured["refit_y"], y_ref)


def test_predictions_metrics_metadata_and_baseline_match_legacy(tmp_path, monkeypatch):
    """고정 표본에서 예측값·지표·메타데이터·baseline 이 이전 경로와 같습니다."""
    import json
    import tempfile
    from pathlib import Path

    import joblib
    import numpy as np

    import src.ml.trainer as trainer_module
    from src.ml.institution_history import attach_institution_history
    from src.ml.monitoring import save_baseline_distributions
    from src.ml.repeat_history import attach_repeat_history
    from src.ml.splitters import TIME_SORT_COLUMN, _time_based_split
    from src.ml.training_config import training_features_for_category
    from src.ml.validate_model import evaluate_model_performance

    raw = _frame(rows=300)
    feature_columns = list(training_features_for_category(None))
    legacy = attach_repeat_history(attach_institution_history(raw.copy()))
    feat_full = pd.DataFrame(build_feature_frame(legacy.to_dict(orient="records")))
    levels_ref = collect_category_levels(feat_full)
    feat_full = apply_categorical_dtypes(feat_full, levels_ref)
    feat_full[TIME_SORT_COLUMN] = legacy[TIME_SORT_COLUMN].to_numpy()
    y_ref = legacy["winning_rate"].to_numpy()
    train_idx, valid_idx, y_train_ref, y_valid_ref = _time_based_split(feat_full, y_ref, 0.2)
    X_ref = feat_full[feature_columns]
    X_train_ref = X_ref.iloc[train_idx]
    X_valid_ref = X_ref.iloc[valid_idx]
    df_train_ref = feat_full.iloc[train_idx].reset_index(drop=True)

    eval_calls: list[tuple[np.ndarray, np.ndarray, dict]] = []
    original_eval = trainer_module.evaluate_model_performance

    def spy_eval(y_true, y_pred):
        result = original_eval(y_true, y_pred)
        eval_calls.append((np.asarray(y_true).copy(), np.asarray(y_pred).copy(), result))
        return result

    monkeypatch.setattr(trainer_module, "evaluate_model_performance", spy_eval)

    fast = _fast_hyperparams()
    metadata = ModelTrainer(registry_dir=str(tmp_path)).train_and_register(
        raw, hyperparams=fast, n_folds=3
    )

    assert metadata["features"] == feature_columns
    assert metadata["category_levels"] == levels_ref
    assert metadata["samples_count"] == len(raw)
    assert metadata["train_samples"] == len(train_idx)
    assert metadata["validation_samples"] == len(valid_idx)
    assert metadata["time_sorted_split"] is True

    model_fns = {
        "ridge": trainer_module._train_ridge_cv,
        "lightgbm": trainer_module._train_lightgbm,
        "catboost": trainer_module._train_catboost,
    }
    for name, model_fn in model_fns.items():
        if name not in metadata["candidate_cv_metrics"]:
            continue
        params = metadata["hyperparams"][name]
        cv_ref = trainer_module._cross_validate_model(
            df_train_ref, y_train_ref, model_fn, params, 3, feature_columns
        )
        assert metadata["candidate_cv_metrics"][name] == cv_ref
        model_ref = model_fn(X_train_ref, y_train_ref, X_valid_ref, y_valid_ref, params)
        holdout_ref = evaluate_model_performance(y_valid_ref, model_ref.predict(X_valid_ref))
        assert metadata["candidate_holdout_metrics"][name] == holdout_ref
        if name == metadata["model_type"]:
            assert any(
                result == metadata["metrics"]
                and np.array_equal(y_true, y_valid_ref)
                and np.array_equal(y_pred, model_ref.predict(X_valid_ref))
                for y_true, y_pred, result in eval_calls
            )

    selected_fn = model_fns[metadata["model_type"]]
    selected_params = metadata["hyperparams"][metadata["model_type"]]
    refit_model = trainer_module._refit_on_full(
        selected_fn,
        metadata["model_type"],
        trainer_module._best_iteration_of(
            selected_fn(X_train_ref, y_train_ref, X_valid_ref, y_valid_ref, selected_params),
            metadata["model_type"],
        ),
        X_ref,
        y_ref,
        selected_params,
    )
    saved_model = joblib.load(tmp_path / metadata["model_name"] / metadata["version"] / "model.bin")
    assert np.array_equal(saved_model.predict(X_ref), refit_model.predict(X_ref))

    with tempfile.TemporaryDirectory() as legacy_baseline_dir:
        save_baseline_distributions(
            feat_full,
            feature_columns,
            legacy_baseline_dir,
            metadata["model_name"],
            metadata["version"],
        )
        legacy_payload = json.loads(
            (Path(legacy_baseline_dir) / "feature_distributions_v1.json").read_text(
                encoding="utf-8"
            )
        )
    branch_baseline_dir = tmp_path / metadata["model_name"] / metadata["version"] / "baseline"
    branch_payload = json.loads(
        (branch_baseline_dir / "feature_distributions_v1.json").read_text(encoding="utf-8")
    )
    for payload in (legacy_payload, branch_payload):
        payload.pop("created_at", None)
    assert legacy_payload == branch_payload


@pytest.mark.skipif(
    __import__("sys").platform == "win32",
    reason="RSS 측정은 POSIX 에서만 가능합니다",
)
def test_synthetic_peak_increase_is_at_least_30_percent_lower():
    """합성 3만행 표본의 최고 메모리 증가분이 기준 코드보다 30% 이상 작아야 합니다.

    같은 측정기에서 기준 코드는 540.1 MB, 브랜치 코드는 347.2 MB 였습니다.
    """
    import json
    import subprocess
    import sys
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    probe = Path(__file__).resolve().parent / "retrain_memory_probe.py"
    completed = subprocess.run(  # noqa: S603
        [sys.executable, str(probe), "--rows", "30000", "--fast"],
        cwd=str(root),
        capture_output=True,
        text=True,
        timeout=180,
        check=True,
    )
    result = json.loads(completed.stdout.strip().splitlines()[-1])
    assert result["peak_increase_mb"] <= 430.0, result
