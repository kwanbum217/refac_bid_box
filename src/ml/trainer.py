"""src/ml/trainer.py 특징 단일 공급원 학습기."""

from __future__ import annotations

import gc
import json
import shutil
import tempfile
from pathlib import Path
from typing import Any

import joblib
import numpy as np
import pandas as pd

from src.app.core.config import settings
from src.app.core.timeutil import utcnow
from src.ml.conformal import (
    CALIBRATION_SPLIT,
    INTERVAL_QUANTILES,
    INTERVAL_TARGET_COVERAGE,
    QUANTILE_HYPERPARAM_KEY,
    QUANTILE_PARAM_OVERRIDES,
    _conformal_scale,
    _train_quantile_models,
)
from src.ml.features import (
    CATEGORICAL_FEATURES,
    apply_categorical_dtypes,
    build_feature_frame,
    collect_category_levels,
)
from src.ml.institution_history import attach_institution_history
from src.ml.monitoring import save_baseline_distributions
from src.ml.repeat_history import attach_repeat_history
from src.ml.splitters import (
    DEFAULT_N_FOLDS,
    DEFAULT_VALIDATION_SPLIT,
    MIN_FOLD_SAMPLES,
    TIME_SORT_COLUMN,
    _sorted_positions,
    _time_based_kfold_splits,
    _time_based_split,
    has_time_column,
)
from src.ml.training_config import (
    CATEGORY_HYPERPARAMS,
    CATEGORY_MODEL_NAMES,
    DEFAULT_MODEL_NAME,
    LGB_BASE_PARAMS,
    NUMERIC_FEATURES,
    SERVC_EXTRA_FEATURES,
    TRAINING_FEATURES,
    hyperparams_for_category,
    model_name_for_category,
    training_features_for_category,
)
from src.ml.validate_model import evaluate_model_performance

__all__ = [
    "CALIBRATION_SPLIT",
    "CATEGORY_HYPERPARAMS",
    "CATEGORY_MODEL_NAMES",
    "DEFAULT_MODEL_NAME",
    "DEFAULT_N_FOLDS",
    "DEFAULT_VALIDATION_SPLIT",
    "INTERVAL_QUANTILES",
    "INTERVAL_TARGET_COVERAGE",
    "LGB_BASE_PARAMS",
    "MIN_FOLD_SAMPLES",
    "NUMERIC_FEATURES",
    "QUANTILE_HYPERPARAM_KEY",
    "QUANTILE_PARAM_OVERRIDES",
    "SERVC_EXTRA_FEATURES",
    "TIME_SORT_COLUMN",
    "TRAINING_FEATURES",
    "ModelTrainer",
    "_conformal_scale",
    "_sorted_positions",
    "_time_based_kfold_splits",
    "_time_based_split",
    "_train_quantile_models",
    "has_time_column",
    "hyperparams_for_category",
    "model_name_for_category",
    "trainer",
    "training_features_for_category",
]


def _best_iteration_of(model: Any, model_type: str) -> int | None:
    if model_type == "lightgbm":
        value = getattr(model, "best_iteration_", None)
        return int(value) if value else None
    if model_type == "catboost":
        inner = getattr(model, "model", model)
        getter = getattr(inner, "get_best_iteration", None)
        value = getter() if callable(getter) else None
        return int(value) + 1 if value else None
    return None


def _refit_on_full(
    model_fn: Any,
    model_type: str,
    best_iteration: int | None,
    X: pd.DataFrame,
    y: np.ndarray,
    hyperparams: dict[str, Any] | None,
) -> Any:
    fixed = dict(hyperparams or {})
    if best_iteration:
        fixed["n_estimators" if model_type == "lightgbm" else "iterations"] = best_iteration
    return model_fn(X, y, X, y, fixed or None)


def _present_categoricals(X: pd.DataFrame) -> list[str]:
    return [column for column in CATEGORICAL_FEATURES if column in X.columns]


def _to_numeric_matrix(X: pd.DataFrame) -> np.ndarray:
    columns = list(X.columns)
    categorical = set(_present_categoricals(X))
    matrix = np.empty((len(X), len(columns)), dtype=float, order="F")
    for index, column in enumerate(columns):
        if column in categorical:
            matrix[:, index] = X[column].cat.codes.to_numpy(dtype=float)
        else:
            matrix[:, index] = X[column].to_numpy(dtype=float)
    return matrix


def _train_ridge_cv(
    X_train: pd.DataFrame,
    y_train: np.ndarray,
    X_valid: pd.DataFrame,
    y_valid: np.ndarray,
    hyperparams: dict[str, Any] | None = None,
) -> Any:
    from sklearn.linear_model import Ridge

    params = {"alpha": 1.0, "random_state": 42}
    params.update(hyperparams or {})
    model = Ridge(**params).fit(_to_numeric_matrix(X_train), y_train)
    return _RidgeFrameAdapter(model)


class _RidgeFrameAdapter:
    def __init__(self, model: Any):
        self.model = model

    def predict(self, X: pd.DataFrame) -> np.ndarray:
        return np.asarray(self.model.predict(_to_numeric_matrix(X)))


def _train_lightgbm(
    X_train: pd.DataFrame,
    y_train: np.ndarray,
    X_valid: pd.DataFrame,
    y_valid: np.ndarray,
    hyperparams: dict[str, Any] | None = None,
) -> Any:
    import lightgbm as lgb

    params = {**LGB_BASE_PARAMS, "objective": "huber", "alpha": 1.0}
    params.update(hyperparams or {})
    model = lgb.LGBMRegressor(**params)
    model.fit(
        X_train,
        y_train,
        eval_set=[(X_valid, y_valid)],
        categorical_feature=_present_categoricals(X_train),
        callbacks=[lgb.early_stopping(10, verbose=False)],
    )
    return model


def _train_catboost(
    X_train: pd.DataFrame,
    y_train: np.ndarray,
    X_valid: pd.DataFrame,
    y_valid: np.ndarray,
    hyperparams: dict[str, Any] | None = None,
) -> Any:
    from catboost import CatBoostRegressor

    params = {
        "iterations": 200,
        "learning_rate": 0.05,
        "depth": 6,
        "random_seed": 42,
        "verbose": False,
    }
    params.update(hyperparams or {})
    cat_features = _present_categoricals(X_train)
    train_frame = X_train.copy()
    valid_frame = X_valid.copy()
    for column in cat_features:
        train_frame[column] = train_frame[column].astype(str)
        valid_frame[column] = valid_frame[column].astype(str)
    model = CatBoostRegressor(**params)
    model.fit(
        train_frame,
        y_train,
        eval_set=(valid_frame, y_valid),
        cat_features=cat_features,
        verbose=False,
    )
    return _CatBoostFrameAdapter(model, cat_features)


class _CatBoostFrameAdapter:
    def __init__(self, model: Any, cat_features: list[str]):
        self.model = model
        self.cat_features = cat_features

    def predict(self, X: pd.DataFrame) -> np.ndarray:
        frame = X.copy()
        for column in self.cat_features:
            frame[column] = frame[column].astype(str)
        return np.asarray(self.model.predict(frame))


FEATURE_CHUNK_ROWS = 4_000
ATTACH_INPUT_COLUMNS = ("dminstt_nm", "bid_ntce_nm", "winning_rate", "openg_dt", "category")
ATTACHED_HISTORY_COLUMNS = (
    "inst_hist_rate",
    "inst_sample_cnt",
    "inst_ewm_rate",
    "is_repeat",
    "repeat_cnt",
    "repeat_hist_rate",
    "repeat_prev_rate",
    "repeat_hist_std",
    "repeat_days_since",
)


class _BaselineFrameView:
    def __init__(self, frame: pd.DataFrame, columns: list[str]):
        self._frame = frame
        self.columns = pd.Index(columns)

    def __len__(self) -> int:
        return len(self._frame)

    def __getitem__(self, key):
        return self._frame[key]


def _build_feature_frame_reduced_chunked(
    raw_frame: pd.DataFrame, attached: pd.DataFrame, feature_columns: list[str]
) -> tuple[pd.DataFrame, list[str]]:
    history = [c for c in ATTACHED_HISTORY_COLUMNS if c in attached.columns]
    raw_columns = [c for c in raw_frame.columns if c not in history]
    pieces: dict[str, list[pd.Series]] = {c: [] for c in feature_columns}
    original: list[str] = []
    total = len(raw_frame)
    for start in range(0, total, FEATURE_CHUNK_ROWS):
        end = min(start + FEATURE_CHUNK_ROWS, total)
        chunk = pd.concat(
            [raw_frame.iloc[start:end][raw_columns], attached.iloc[start:end][history]], axis=1
        )
        features_list = build_feature_frame(chunk.to_dict(orient="records"))
        if features_list and not original:
            original = list(features_list[0].keys())
        for column in feature_columns:
            pieces[column].append(_feature_column_series(features_list, column))
    if total == 0:
        return pd.DataFrame(columns=feature_columns), original
    result = pd.DataFrame(index=pd.RangeIndex(total))
    for column in feature_columns:
        result[column] = _concat_series_stable(column, pieces.pop(column))
    return result, original


def _apply_categorical_dtypes_inplace(
    df_feat: pd.DataFrame, category_levels: dict[str, list[str]]
) -> pd.DataFrame:
    for column, categories in category_levels.items():
        if column in df_feat.columns:
            df_feat[column] = apply_categorical_dtypes(df_feat[[column]], {column: categories})[
                column
            ]
    return df_feat


def _feature_column_series(features_list: list[dict[str, Any]], column: str) -> pd.Series:
    values = [row.get(column) for row in features_list]
    types = {type(value) for value in values}
    if len(types) == 1 and next(iter(types)) in {float, int, str, bool}:
        return pd.Series(values)
    return pd.Series(values, dtype=object)


def _concat_series_stable(column: str, pieces: list[pd.Series]) -> pd.Series:
    dtypes = {series.dtype for series in pieces}
    if len(dtypes) == 1 and str(next(iter(dtypes))) != "object":
        return pd.concat(pieces, ignore_index=True)
    values: list[Any] = []
    for series in pieces:
        values.extend(series.tolist())
    return pd.DataFrame({column: values})[column]


def _build_feature_frame_chunked(df: pd.DataFrame) -> pd.DataFrame:
    frames = []
    for start in range(0, len(df), FEATURE_CHUNK_ROWS):
        records = df.iloc[start : start + FEATURE_CHUNK_ROWS].to_dict(orient="records")
        features_list = build_feature_frame(records)
        if features_list:
            columns = list(features_list[0].keys())
            frames.append(
                pd.DataFrame(
                    {column: _feature_column_series(features_list, column) for column in columns},
                    columns=columns,
                )
            )
    if not frames:
        return pd.DataFrame()
    return _assemble_feature_columns(frames, list(frames[0].columns))


def _assemble_feature_columns(frames: list[pd.DataFrame], columns: list[str]) -> pd.DataFrame:
    result = pd.DataFrame(index=pd.RangeIndex(sum(len(frame) for frame in frames)))
    for column in columns:
        pieces = [frame.pop(column) for frame in frames]
        result[column] = _concat_series_stable(column, pieces)
    return result


def _collect_category_levels_chunked(df: pd.DataFrame) -> dict[str, list[str]]:
    seen: dict[str, set[str]] = {}
    for start in range(0, len(df), FEATURE_CHUNK_ROWS):
        chunk_levels = collect_category_levels(df.iloc[start : start + FEATURE_CHUNK_ROWS])
        for column, values in chunk_levels.items():
            seen.setdefault(column, set()).update(values)
    return {column: sorted(values) for column, values in seen.items()}


def _cross_validate_model(
    df: pd.DataFrame,
    y: np.ndarray,
    model_fn,
    hyperparams: dict[str, Any] | None,
    n_folds: int,
    feature_columns: list[str] | None = None,
    splits: list[tuple[np.ndarray, np.ndarray]] | None = None,
) -> dict[str, Any]:
    selection = list(feature_columns or TRAINING_FEATURES)
    X = df if list(df.columns) == selection else df[selection]
    fold_metrics = []
    if splits is None:
        splits = _time_based_kfold_splits(df, n_folds)
    for _fold_idx, (train_idx, valid_idx) in enumerate(splits):
        X_fold_train = X.iloc[train_idx]
        X_fold_valid = X.iloc[valid_idx]
        model = model_fn(
            X_fold_train,
            y[train_idx],
            X_fold_valid,
            y[valid_idx],
            hyperparams,
        )
        preds = model.predict(X_fold_valid)
        metrics = evaluate_model_performance(np.asarray(y[valid_idx]), np.asarray(preds))
        del model, X_fold_train, X_fold_valid
        fold_metrics.append(metrics)
    if not fold_metrics:
        return {}
    aggregated: dict[str, object] = {}
    for key in fold_metrics[0]:
        aggregated[f"avg_{key}"] = round(float(np.mean([m[key] for m in fold_metrics])), 4)
        aggregated[f"std_{key}"] = round(float(np.std([m[key] for m in fold_metrics])), 4)
    aggregated["fold_count"] = len(fold_metrics)
    aggregated["folds"] = fold_metrics
    return aggregated


class ModelTrainer:
    def __init__(
        self,
        model_name: str = DEFAULT_MODEL_NAME,
        registry_dir: str | None = None,
        category_code: str | None = None,
    ):
        self.model_name = model_name
        self.registry_dir = Path(registry_dir or settings.MODEL_REGISTRY_DIR)
        self.category_code = (category_code or "").strip() or None

    @classmethod
    def for_category(cls, category_code: str | None, registry_dir: str | None = None):
        return cls(model_name_for_category(category_code), registry_dir, category_code)

    def train_and_register(
        self,
        df_raw: pd.DataFrame,
        hyperparams: dict[str, Any] | None = None,
        validation_split: float = DEFAULT_VALIDATION_SPLIT,
        n_folds: int = DEFAULT_N_FOLDS,
        seed: int = 42,
    ) -> dict[str, Any]:
        version = f"v_{utcnow().strftime('%Y%m%d_%H%M%S_%f')[:-3]}"
        target_dir = self.registry_dir / self.model_name / version
        suffix = 1
        while target_dir.exists():
            version = f"v_{utcnow().strftime('%Y%m%d_%H%M%S_%f')[:-3]}_{suffix}"
            target_dir = self.registry_dir / self.model_name / version
            suffix += 1
        raw_frame = df_raw
        attach_columns = [column for column in ATTACH_INPUT_COLUMNS if column in raw_frame.columns]
        df_raw = raw_frame[attach_columns].copy()
        df_raw = attach_institution_history(df_raw)
        df_raw = attach_repeat_history(df_raw)
        feature_columns = training_features_for_category(self.category_code)
        effective_hyperparams = hyperparams_for_category(self.category_code, hyperparams, seed)
        has_time = has_time_column(raw_frame)
        time_column = raw_frame[TIME_SORT_COLUMN].to_numpy() if has_time else None
        if "winning_rate" in raw_frame.columns:
            y = raw_frame["winning_rate"].values
        else:
            y = np.full(len(raw_frame), 88.0)
        samples_count = len(raw_frame)
        df_feat, original_feature_columns = _build_feature_frame_reduced_chunked(
            raw_frame, df_raw, feature_columns
        )
        del df_raw, raw_frame
        category_levels = _collect_category_levels_chunked(df_feat)
        _apply_categorical_dtypes_inplace(df_feat, category_levels)
        split_frame = (
            pd.DataFrame({TIME_SORT_COLUMN: time_column})
            if time_column is not None
            else pd.DataFrame(index=pd.RangeIndex(len(df_feat)))
        )

        train_idx, valid_idx, y_train, y_valid = _time_based_split(split_frame, y, validation_split)
        fold_splits = _time_based_kfold_splits(
            split_frame.iloc[train_idx].reset_index(drop=True), n_folds
        )
        X = df_feat
        del df_feat
        X_train, X_valid = X.iloc[train_idx], X.iloc[valid_idx]
        del X

        use_tree_models = len(X_train) >= 2 and len(X_valid) >= 2

        holdout_is_overfit = len(train_idx) == len(valid_idx) and np.array_equal(
            train_idx, valid_idx
        )

        model_fns: dict[str, Any] = {"ridge": _train_ridge_cv}
        if use_tree_models:
            model_fns["lightgbm"] = _train_lightgbm
            model_fns["catboost"] = _train_catboost

        candidates = []
        cv_by_model: dict[str, dict[str, Any]] = {}
        holdout_by_model: dict[str, dict[str, float]] = {}
        for name, model_fn in model_fns.items():
            params = effective_hyperparams[name]
            cv = _cross_validate_model(
                X_train,
                y_train,
                model_fn,
                params,
                n_folds,
                feature_columns,
                splits=fold_splits,
            )
            model = model_fn(X_train, y_train, X_valid, y_valid, params)
            best_iteration = _best_iteration_of(model, name)
            holdout = evaluate_model_performance(
                np.asarray(y_valid), np.asarray(model.predict(X_valid))
            )
            del model
            gc.collect()
            cv_by_model[name] = cv
            holdout_by_model[name] = holdout
            selection_score = cv.get("avg_mape", holdout["mape"])
            candidates.append((selection_score, name, best_iteration, cv, holdout))

        _, model_type, best_iteration, cv_metrics, valid_metrics = min(
            candidates, key=lambda item: item[0]
        )
        if holdout_is_overfit:
            X = X_train
            del X_valid
        else:
            X = pd.concat([X_train, X_valid])
            del X_train, X_valid
        X = X.sort_index()
        del fold_splits, split_frame, time_column

        best_model = _refit_on_full(
            model_fns[model_type],
            model_type,
            best_iteration,
            X,
            y,
            effective_hyperparams.get(model_type),
        )

        model_dir = self.registry_dir / self.model_name
        model_dir.mkdir(parents=True, exist_ok=True)
        staging = Path(tempfile.mkdtemp(dir=str(model_dir), prefix=".train_staging_"))

        try:
            model_file = staging / "model.bin"
            joblib.dump(best_model, model_file)

            interval_meta: dict[str, Any] = {"available": False}
            if use_tree_models:
                quantile_models, _, interval_meta = _train_quantile_models(
                    X, y, effective_hyperparams.get(QUANTILE_HYPERPARAM_KEY)
                )
                for q, model in quantile_models.items():
                    joblib.dump(model, staging / f"model_q{int(q * 100):02d}.bin")
                interval_meta["available"] = True

            metadata = {
                "model_name": self.model_name,
                "version": version,
                "trained_at": utcnow().isoformat(),
                "samples_count": samples_count,
                "train_samples": len(train_idx),
                "validation_samples": len(valid_idx),
                "refit_on_full": True,
                "features": list(feature_columns),
                "categorical_features": list(CATEGORICAL_FEATURES),
                "category_levels": category_levels,
                "model_type": model_type,
                "metrics": valid_metrics,
                "cv_metrics": cv_metrics,
                "candidate_cv_metrics": cv_by_model,
                "candidate_holdout_metrics": holdout_by_model,
                "holdout_is_overfit": holdout_is_overfit,
                "time_sorted_split": bool(has_time),
                "hyperparams": effective_hyperparams,
                "interval": interval_meta,
                "status": "challenger",
            }
            with open(staging / "metadata.json", "w", encoding="utf-8") as f:
                json.dump(metadata, f, indent=2, ensure_ascii=False)

            baseline_staging = staging / "baseline"
            baseline_staging.mkdir(parents=True, exist_ok=True)
            save_baseline_distributions(
                df_feat=_BaselineFrameView(
                    X,
                    [
                        *original_feature_columns,
                        *([TIME_SORT_COLUMN] if has_time else []),
                    ],
                ),
                feature_columns=list(feature_columns),
                target_dir=baseline_staging,
                model_name=self.model_name,
                model_version=version,
            )

            shutil.move(str(staging), str(target_dir))

        except Exception:
            shutil.rmtree(staging, ignore_errors=True)
            raise

        return metadata

    def _update_baseline_atomically(self, source_baseline_dir: Path) -> None:
        model_dir = self.registry_dir / self.model_name
        target_baseline = model_dir / "baseline"
        staging_baseline = Path(tempfile.mkdtemp(dir=str(model_dir), prefix=".baseline_staging_"))
        try:
            for item in source_baseline_dir.iterdir():
                if item.is_file():
                    shutil.copy2(item, staging_baseline / item.name)

            backup_dir = Path(tempfile.mkdtemp(dir=str(model_dir), prefix=".baseline_backup_"))
            try:
                shutil.rmtree(backup_dir, ignore_errors=True)
                if target_baseline.exists():
                    shutil.move(str(target_baseline), str(backup_dir))
                shutil.move(str(staging_baseline), str(target_baseline))
                shutil.rmtree(backup_dir, ignore_errors=True)
            except Exception:
                if backup_dir.exists() and not target_baseline.exists():
                    shutil.move(str(backup_dir), str(target_baseline))
                raise
        finally:
            shutil.rmtree(staging_baseline, ignore_errors=True)


trainer = ModelTrainer()
