"""
tests/test_catboost_memory_20261224.py

용역 재학습 CatBoost 단계 최고 메모리 축소 회귀 시험.
이전 구현을 시험 안에 복사해 두고 예측 결과와 메모리 사용을 비교합니다.
"""

from __future__ import annotations

import gc
import tracemalloc

import numpy as np
import pandas as pd
from pandas.testing import assert_frame_equal

from src.ml.features import CATEGORICAL_FEATURES


def _catboost_frame(rows: int, seed: int) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    srvce = rng.choice(["기술용역", "일반용역", "미상"], rows)
    lrg = rng.choice(["청소", "경비", "시설", "미상"], rows)
    intrbid = rng.choice([0, 1], rows)
    method = rng.choice(["일반경쟁", "제한경쟁", "수의계약"], rows)
    data: dict[str, object] = {
        "srvce_div_nm": pd.Categorical(srvce, categories=["기술용역", "일반용역", "미상"]),
        "lrg_clsfc_nm": pd.Categorical(lrg, categories=["청소", "경비", "시설", "미상"]),
        "intrbid_yn": pd.Categorical(intrbid, categories=[0, 1]),
        "bid_methd_nm": method,
    }
    numeric_columns = ["presmpt_prce", *[f"num_{index}" for index in range(20)]]
    for column in numeric_columns:
        values = rng.normal(loc=80.0, scale=10.0, size=rows)
        if column != "num_0":
            values[::9] = np.nan
        data[column] = values
    frame = pd.DataFrame(data)
    frame["bid_methd_nm"] = frame["bid_methd_nm"].astype(object)
    return frame


def _legacy_catboost_model(
    X_train: pd.DataFrame,
    y_train: np.ndarray,
    X_valid: pd.DataFrame,
    y_valid: np.ndarray,
    hyperparams: dict,
):
    from catboost import CatBoostRegressor

    cat_features = [column for column in CATEGORICAL_FEATURES if column in X_train.columns]
    train_frame = X_train.copy()
    valid_frame = X_valid.copy()
    for column in cat_features:
        train_frame[column] = train_frame[column].astype(str)
        valid_frame[column] = valid_frame[column].astype(str)
    params = {
        "iterations": 200,
        "learning_rate": 0.05,
        "depth": 6,
        "random_seed": 42,
        "verbose": False,
    }
    params.update(hyperparams or {})
    model = CatBoostRegressor(**params)
    model.fit(
        train_frame,
        y_train,
        eval_set=(valid_frame, y_valid),
        cat_features=cat_features,
        verbose=False,
    )
    return model, valid_frame, cat_features


class _LegacyFrameAdapter:
    def __init__(self, model, cat_features: list[str]):
        self.model = model
        self.cat_features = cat_features

    def predict(self, X: pd.DataFrame) -> np.ndarray:
        frame = X.copy()
        for column in self.cat_features:
            frame[column] = frame[column].astype(str)
        return np.asarray(self.model.predict(frame))


def test_catboost_predictions_match_legacy_copy_with_categories_and_missing():
    """범주형·결측·정수 범주 표본에서 새 경로와 이전 전체 복사 경로의 예측이 같습니다."""
    from src.ml.trainer import _train_catboost

    X_train = _catboost_frame(rows=320, seed=7)
    X_valid = _catboost_frame(rows=120, seed=11)
    X_train_before = X_train.copy(deep=True)
    X_valid_before = X_valid.copy(deep=True)
    y_train = np.linspace(60.0, 95.0, len(X_train))
    y_valid = np.linspace(60.0, 95.0, len(X_valid))
    hyperparams = {"iterations": 20, "depth": 4, "random_seed": 42}

    legacy_model, legacy_valid, cat_features = _legacy_catboost_model(
        X_train, y_train, X_valid, y_valid, hyperparams
    )
    legacy_adapter = _LegacyFrameAdapter(legacy_model, cat_features)
    legacy_predictions = legacy_adapter.predict(X_valid)

    adapter = _train_catboost(X_train, y_train, X_valid, y_valid, hyperparams)
    new_predictions = adapter.predict(X_valid)

    assert np.array_equal(new_predictions, legacy_predictions)
    assert np.array_equal(new_predictions, np.asarray(legacy_model.predict(legacy_valid)))
    assert_frame_equal(X_train, X_train_before, check_exact=True, check_dtype=True)
    assert_frame_equal(X_valid, X_valid_before, check_exact=True, check_dtype=True)


def test_legacy_saved_catboost_adapter_loads_and_predicts_same(tmp_path):
    """이전 클래스 구조로 저장한 CatBoost 어댑터를 새 코드가 읽어 같은 예측을 냅니다."""
    import joblib

    import src.ml.trainer as trainer_module

    X_train = _catboost_frame(rows=280, seed=13)
    X_valid = _catboost_frame(rows=90, seed=17)
    y_train = np.linspace(60.0, 95.0, len(X_train))
    y_valid = np.linspace(60.0, 95.0, len(X_valid))
    legacy_model, legacy_valid, cat_features = _legacy_catboost_model(
        X_train, y_train, X_valid, y_valid, {"iterations": 15, "depth": 4}
    )
    legacy_adapter = _LegacyFrameAdapter(legacy_model, cat_features)
    legacy_predictions = legacy_adapter.predict(X_valid)

    legacy_class = _LegacyFrameAdapter
    legacy_class.__module__ = "src.ml.trainer"
    legacy_class.__name__ = "_CatBoostFrameAdapter"
    legacy_class.__qualname__ = "_CatBoostFrameAdapter"
    current_class = trainer_module._CatBoostFrameAdapter
    saved_path = tmp_path / "legacy_catboost_adapter.joblib"
    try:
        trainer_module._CatBoostFrameAdapter = legacy_class
        joblib.dump(legacy_adapter, saved_path)
    finally:
        trainer_module._CatBoostFrameAdapter = current_class

    loaded = joblib.load(saved_path)
    assert isinstance(loaded, current_class)
    assert loaded.cat_features == cat_features
    assert np.array_equal(loaded.predict(X_valid), legacy_predictions)
    assert np.array_equal(loaded.predict(X_valid), np.asarray(legacy_model.predict(legacy_valid)))


class _FakeCatBoostRegressor:
    last_fit_frame: pd.DataFrame | None = None

    def __init__(self, **params: object) -> None:
        self.params = params

    def fit(self, X, y, eval_set=None, cat_features=None, verbose=False):
        type(self).last_fit_frame = X
        return self

    def predict(self, X):
        return np.zeros(len(X), dtype=float)


def _measure_peak_bytes(function) -> int:
    gc.collect()
    tracemalloc.start()
    try:
        function()
        return tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()


def _memory_frames():
    rows = 40_000
    rng = np.random.default_rng(19)
    data: dict[str, object] = {
        "srvce_div_nm": pd.Categorical(rng.choice(["기술용역", "일반용역"], rows)),
        "lrg_clsfc_nm": pd.Categorical(rng.choice(["청소", "경비"], rows)),
    }
    for index in range(20):
        data[f"num_{index}"] = rng.normal(size=rows)
    return (
        pd.DataFrame(data),
        pd.DataFrame({column: frame.copy() for column, frame in data.items()}),
    )


def test_catboost_fit_reuses_caller_arrays_and_lowers_peak_memory(monkeypatch):
    """CatBoost 학습 중간 자료가 호출자 배열을 공유해 복사본과 추적 최고값이 줄어듭니다."""
    import catboost

    from src.ml.trainer import _train_catboost

    X_train, X_valid = _memory_frames()
    y_train = np.linspace(70.0, 90.0, len(X_train))
    y_valid = np.linspace(70.0, 90.0, len(X_valid))
    X_train_before = X_train.copy(deep=True)
    X_valid_before = X_valid.copy(deep=True)
    params = {"iterations": 1}

    def legacy_fit():
        legacy_model, _, _ = _legacy_catboost_model(X_train, y_train, X_valid, y_valid, params)
        return legacy_model

    monkeypatch.setattr(catboost, "CatBoostRegressor", _FakeCatBoostRegressor)
    _FakeCatBoostRegressor.last_fit_frame = None
    legacy_peak = _measure_peak_bytes(legacy_fit)

    _FakeCatBoostRegressor.last_fit_frame = None
    new_peak = _measure_peak_bytes(
        lambda: _train_catboost(X_train, y_train, X_valid, y_valid, params)
    )

    fitted_frame = _FakeCatBoostRegressor.last_fit_frame
    assert fitted_frame is not None
    assert np.shares_memory(fitted_frame["num_0"].to_numpy(), X_train["num_0"].to_numpy())
    assert legacy_peak > 1_000_000
    assert new_peak <= legacy_peak * 0.7
    assert_frame_equal(X_train, X_train_before, check_exact=True, check_dtype=True)
    assert_frame_equal(X_valid, X_valid_before, check_exact=True, check_dtype=True)


def test_catboost_predict_reuses_caller_arrays_and_lowers_peak_memory():
    """CatBoost 예측 입력도 호출자 배열을 공유해 전체 프레임 복사본이 생기지 않습니다."""
    from src.ml.trainer import _CatBoostFrameAdapter

    _, X_valid = _memory_frames()
    X_pred_before = X_valid.copy(deep=True)
    cat_features = ["srvce_div_nm", "lrg_clsfc_nm"]
    legacy_adapter = _LegacyFrameAdapter(_FakeCatBoostRegressor(), cat_features)
    new_adapter = _CatBoostFrameAdapter(_FakeCatBoostRegressor(), cat_features)

    legacy_peak = _measure_peak_bytes(lambda: legacy_adapter.predict(X_valid))
    new_peak = _measure_peak_bytes(lambda: new_adapter.predict(X_valid))

    assert legacy_peak > 1_000_000
    assert new_peak <= legacy_peak * 0.7
    assert_frame_equal(X_valid, X_pred_before, check_exact=True, check_dtype=True)
