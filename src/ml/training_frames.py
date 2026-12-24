"""
src/ml/training_frames.py

학습 프레임 조립과 범주형 적용을 메모리 상한 안에서 수행하는 보조 모듈.
특징 생성 자체는 src/ml/features.py 단일 공급원 함수만 사용합니다.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from src.ml.splitters import TIME_SORT_COLUMN, _time_based_kfold_splits, _time_based_split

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
    """baseline 계약의 열 목록은 유지하고 요약은 필요한 열만 담은 프레임으로 합니다.

    save_baseline_distributions 는 excluded_features 를 df_feat.columns 에서
    계산하지만 특징 요약과 lwlt_rate_missing 분리에는 특징 열만 씁니다.
    """

    def __init__(self, frame: pd.DataFrame, columns: list[str]):
        self._frame = frame
        self.columns = pd.Index(columns)

    def __len__(self) -> int:
        return len(self._frame)

    def __getitem__(self, key):
        return self._frame[key]


def _feature_column_series(features_list: list[dict[str, Any]], column: str) -> pd.Series:
    """묶음 하나의 특징 열을 원래 값 구분을 보존하는 Series 로 만듭니다.

    전부 None, 정수/실수 혼합, 문자열+None 처럼 묶음별 자료형이 갈리는 값은
    object 로 원본 객체를 그대로 보관해, 합칠 때 전체 열 기준 추론과 같아지게 합니다.
    """
    values = [row.get(column) for row in features_list]
    types = {type(value) for value in values}
    if len(types) == 1 and next(iter(types)) in {float, int, str, bool}:
        return pd.Series(values)
    return pd.Series(values, dtype=object)


def _concat_series_stable(column: str, pieces: list[pd.Series]) -> pd.Series:
    """청크별 자료형이 갈려도 전체 열 기준 추론 결과와 같게 합칩니다.

    전부 None 인 묶음(object)과 숫자 묶음(int/float), 문자열+None 묶음이 이어지면
    pandas concat 은 object 로 뭉쳐 전체 표본을 한 번에 만들 때와 dtype 이 달라집니다.
    """
    dtypes = {series.dtype for series in pieces}
    if len(dtypes) == 1 and str(next(iter(dtypes))) != "object":
        return pd.concat(pieces, ignore_index=True)
    values: list[Any] = []
    for series in pieces:
        values.extend(series.tolist())
    return pd.DataFrame({column: values})[column]


def _assemble_feature_columns(frames: list[pd.DataFrame], columns: list[str]) -> pd.DataFrame:
    result = pd.DataFrame(index=pd.RangeIndex(sum(len(frame) for frame in frames)))
    for column in columns:
        pieces = [frame.pop(column) for frame in frames]
        result[column] = _concat_series_stable(column, pieces)
    return result


def _build_feature_frame_chunked(
    df: pd.DataFrame,
    chunk_rows: int,
    feature_builder,
) -> pd.DataFrame:
    """특징 구축을 청크로 나눠 처리합니다.

    build_feature_frame 은 행별로 독립적이라 나눠도 결과가 같습니다. 행 dict
    와 특징 dict 를 통째로 만들면 수 GiB 가 동시에 살아 있으므로 동시 상주분을
    청크 크기로 제한합니다.
    """
    frames = []
    for start in range(0, len(df), chunk_rows):
        records = df.iloc[start : start + chunk_rows].to_dict(orient="records")
        features_list = feature_builder(records)
        if features_list:
            columns = list(features_list[0].keys())
            frames.append(
                pd.DataFrame(
                    {column: _feature_column_series(features_list, column) for column in columns},
                    columns=columns,
                )
            )
        del records, features_list
    if not frames:
        return pd.DataFrame()
    return _assemble_feature_columns(frames, list(frames[0].columns))


def _collect_category_levels_chunked(
    df: pd.DataFrame,
    chunk_rows: int,
    collector,
) -> dict[str, list[str]]:
    """범주 수준 수집도 청크로 나눠 합니다.

    각 청크의 수준 집합을 합쳐 정렬하면 전체 수집 목록과 같고, 열별 문자열
    사본이 청크 크기로 제한됩니다.
    """
    seen: dict[str, set[str]] = {}
    for start in range(0, len(df), chunk_rows):
        chunk_levels = collector(df.iloc[start : start + chunk_rows])
        for column, values in chunk_levels.items():
            seen.setdefault(column, set()).update(values)
    return {column: sorted(values) for column, values in seen.items()}


def _build_feature_frame_reduced_chunked(
    raw_frame: pd.DataFrame,
    attached: pd.DataFrame,
    feature_columns: list[str],
    chunk_rows: int,
    feature_builder,
) -> tuple[pd.DataFrame, list[str]]:
    """학습에 필요한 특징 열만 청크로 쌓고 마지막에 한 번 조립합니다.

    build_feature_frame 은 항상 전체 특징 사전을 주지만 모델과 baseline 이 쓰는
    열은 일부입니다. 청크별 열 조각을 모아 두었다가 열 단위로 합치면 전체
    특징 프레임과 concat 복사본이 동시에 살아남지 않습니다.
    """
    history = [c for c in ATTACHED_HISTORY_COLUMNS if c in attached.columns]
    raw_columns = [c for c in raw_frame.columns if c not in history]
    pieces: dict[str, list[pd.Series]] = {c: [] for c in feature_columns}
    original: list[str] = []
    total = len(raw_frame)
    for start in range(0, total, chunk_rows):
        end = min(start + chunk_rows, total)
        chunk = pd.concat(
            [raw_frame.iloc[start:end][raw_columns], attached.iloc[start:end][history]], axis=1
        )
        features_list = feature_builder(chunk.to_dict(orient="records"))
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
    df_feat: pd.DataFrame,
    category_levels: dict[str, list[str]],
    applier,
) -> pd.DataFrame:
    """학습기가 직접 만든 프레임을 한 열씩 제자리에서 범주형으로 바꿉니다.

    전체 프레임 사본을 만들지 않도록 단일 공급원 함수를 한 열씩 호출합니다.
    """
    for column, categories in category_levels.items():
        if column in df_feat.columns:
            df_feat[column] = applier(df_feat[[column]], {column: categories})[column]
    return df_feat


def time_split_frames(
    n_rows: int,
    time_column,
    y,
    validation_split: float,
    n_folds: int,
):
    split_frame = pd.DataFrame(
        {TIME_SORT_COLUMN: time_column} if time_column is not None else {},
        index=pd.RangeIndex(n_rows),
    )
    train_idx, valid_idx, y_train, y_valid = _time_based_split(split_frame, y, validation_split)
    fold_splits = _time_based_kfold_splits(
        split_frame.iloc[train_idx].reset_index(drop=True), n_folds
    )
    return train_idx, valid_idx, y_train, y_valid, fold_splits


def baseline_view(frame: pd.DataFrame, original_columns: list[str], has_time: bool):
    columns = [*original_columns, *([TIME_SORT_COLUMN] if has_time else [])]
    return _BaselineFrameView(frame, columns)


def numeric_matrix(X: pd.DataFrame, categorical_columns) -> np.ndarray:
    """범주형을 정수 코드로 바꾼 수치 행렬입니다.

    이전 DataFrame.to_numpy(dtype=float) 와 같은 F 순서(열 우선)를 유지해야
    Ridge 내부 선형대수 순서가 같아 예측값이 비트 단위로 같습니다.
    """
    columns = list(X.columns)
    categorical = set(categorical_columns)
    matrix = np.empty((len(X), len(columns)), dtype=float, order="F")
    for index, column in enumerate(columns):
        values = X[column].cat.codes if column in categorical else X[column]
        matrix[:, index] = values.to_numpy(dtype=float)
    return matrix


def _needs_catboost_string_cast(series: pd.Series) -> bool:
    if isinstance(series.dtype, pd.CategoricalDtype):
        return not all(isinstance(value, str) for value in series.cat.categories)
    return True


def prepare_catboost_frame(
    X: pd.DataFrame, cat_features: list[str] | tuple[str, ...]
) -> pd.DataFrame:
    """CatBoost 입력 범주형 열을 최소 사본으로 준비합니다.

    문자열 수준만 가진 범주형 열은 CatBoost 가 범주형 dtype 을 그대로 읽으므로
    변환하지 않고 원본 프레임을 돌려줍니다. 그 밖의 cat_features 열만 얕은
    사본에서 astype(str) 로 바꿔 호출자 프레임을 바꾸지 않습니다.
    """
    cast_columns = [column for column in cat_features if _needs_catboost_string_cast(X[column])]
    if not cast_columns:
        return X
    frame = X.copy(deep=False)
    for column in cast_columns:
        frame[column] = X[column].astype(str)
    return frame


def restore_feature_frame(X_train: pd.DataFrame, X_valid: pd.DataFrame, overfit: bool):
    frame = X_train if overfit else pd.concat([X_train, X_valid])
    return frame.sort_index()
