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
    """합성 10만행 이력 표본의 tracemalloc 최고값이 이전 구현보다 30% 이상 낮아야 합니다."""
    import importlib.util
    from pathlib import Path

    helper_path = Path(__file__).resolve().parent / "test_history_memory_20261224.py"
    spec = importlib.util.spec_from_file_location("_history_memory_reference", helper_path)
    assert spec is not None
    assert spec.loader is not None
    reference = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(reference)
    from src.ml.institution_history import attach_institution_history
    from src.ml.repeat_history import attach_repeat_history

    frame = reference._make_memory_frame(100_000)
    for legacy_function, new_function in (
        (
            reference._legacy_attach_institution_history,
            attach_institution_history,
        ),
        (reference._legacy_attach_repeat_history, attach_repeat_history),
    ):
        legacy_peak = reference._measure_tracemalloc_peak_mb(legacy_function, frame)
        new_peak = reference._measure_tracemalloc_peak_mb(new_function, frame)
        assert legacy_peak > 0
        assert new_peak <= legacy_peak * 0.7


def test_chunked_feature_frame_preserves_whole_column_dtypes(monkeypatch):
    """묶음별 자료형이 갈려도 전체 열 기준 추론과 dtype·값이 같아야 합니다."""
    import src.ml.trainer as trainer_module
    from src.ml.trainer import _build_feature_frame_chunked

    monkeypatch.setattr(trainer_module, "FEATURE_CHUNK_ROWS", 20)
    raw = _frame(rows=240)
    raw["row_tag"] = range(len(raw))
    original_build = trainer_module.build_feature_frame
    seen_lengths: list[int] = []

    def shaped(records):
        seen_lengths.append(len(records))
        features = original_build(records)
        for record, feature in zip(records, features, strict=True):
            tag = record["row_tag"]
            if tag < 20:
                feature["tech_ablt_evl_rt"] = None
            elif tag < 40:
                feature["tech_ablt_evl_rt"] = tag
            elif tag < 60:
                feature["tech_ablt_evl_rt"] = tag + 0.5
            else:
                feature["tech_ablt_evl_rt"] = 80.0

            if tag < 20:
                feature["lrg_clsfc_nm"] = None
            elif tag < 40:
                feature["lrg_clsfc_nm"] = tag % 7
            elif tag < 60:
                feature["lrg_clsfc_nm"] = tag + 0.25
            elif tag < 80:
                feature["lrg_clsfc_nm"] = None if tag % 2 else "청소"
            else:
                feature["lrg_clsfc_nm"] = "경비" if tag % 3 else None

            if tag < 20:
                feature["srvce_div_nm"] = None
            elif tag < 60:
                feature["srvce_div_nm"] = None if tag % 2 else "기술용역"
            else:
                feature["srvce_div_nm"] = "일반용역"
        return features

    monkeypatch.setattr(trainer_module, "build_feature_frame", shaped)
    batch = pd.DataFrame(shaped(raw.to_dict(orient="records")))
    chunked = _build_feature_frame_chunked(raw)
    assert_frame_equal(chunked, batch, check_exact=True, check_dtype=True)


def test_training_reduced_frame_preserves_mixed_dtype_chunks(tmp_path, monkeypatch):
    """학습이 쓰는 축소 특징 프레임도 작은 묶음에서 dtype·값이 유지됩니다."""
    import src.ml.trainer as trainer_module
    from src.ml.training_config import training_features_for_category

    monkeypatch.setattr(trainer_module, "FEATURE_CHUNK_ROWS", 20)
    raw = _frame(rows=240)
    raw["row_tag"] = range(len(raw))
    feature_columns = list(training_features_for_category(None))
    original_build = trainer_module.build_feature_frame
    seen_lengths: list[int] = []

    def shaped(records):
        seen_lengths.append(len(records))
        features = original_build(records)
        for record, feature in zip(records, features, strict=True):
            tag = record["row_tag"]
            if tag < 20:
                feature["lrg_clsfc_nm"] = None
            elif tag < 40:
                feature["lrg_clsfc_nm"] = tag % 7
            elif tag < 60:
                feature["lrg_clsfc_nm"] = tag + 0.25
            elif tag < 80:
                feature["lrg_clsfc_nm"] = None if tag % 2 else "청소"
            else:
                feature["lrg_clsfc_nm"] = "경비" if tag % 3 else None
        return features

    monkeypatch.setattr(trainer_module, "build_feature_frame", shaped)
    from src.ml.institution_history import attach_institution_history
    from src.ml.repeat_history import attach_repeat_history

    attached = attach_repeat_history(attach_institution_history(raw.copy()))
    expected = pd.DataFrame(shaped(attached.to_dict(orient="records")))[feature_columns]
    expected_calls = len(seen_lengths)
    captured: dict[str, pd.DataFrame] = {}
    original_collect = trainer_module._collect_category_levels_chunked

    def spy_collect(df, *args, **kwargs):
        captured["df"] = df.copy()
        return original_collect(df, *args, **kwargs)

    monkeypatch.setattr(trainer_module, "_collect_category_levels_chunked", spy_collect)

    ModelTrainer(registry_dir=str(tmp_path)).train_and_register(
        raw, hyperparams=_fast_hyperparams(), n_folds=3
    )

    assert_frame_equal(captured["df"], expected, check_exact=True, check_dtype=True)
    training_chunks = seen_lengths[expected_calls:]
    assert training_chunks
    assert sum(training_chunks) == len(raw)
    assert max(training_chunks) <= 20


def _legacy_dataset_frame(rows: list[dict], columns: list[str]) -> pd.DataFrame:
    from src.ml.dataset import (
        MAX_PRESMPT_PRCE,
        MAX_WINNING_RATE,
        MIN_PRESMPT_PRCE,
        MIN_WINNING_RATE,
    )

    df = pd.DataFrame([dict(row) for row in rows], columns=columns)
    df["winning_rate"] = pd.to_numeric(df["winning_rate"], errors="coerce")
    df = df[df["winning_rate"].between(MIN_WINNING_RATE, MAX_WINNING_RATE)]
    df = df.dropna(subset=["sucsf_bid_amt", "winning_rate"])
    df["presmpt_prce"] = pd.to_numeric(df["presmpt_prce"], errors="coerce")
    df = df[df["presmpt_prce"].between(MIN_PRESMPT_PRCE, MAX_PRESMPT_PRCE)]
    for column in ("lwlt_rate", "tech_ablt_evl_rt", "bid_prce_evl_rt"):
        df[column] = pd.to_numeric(df[column], errors="coerce")
    for column in ("tot_prdprc_num", "drwt_prdprc_num"):
        df[column] = pd.to_numeric(df[column], errors="coerce")
    df.loc[df["lwlt_rate"] == 0, "lwlt_rate"] = pd.NA
    return df


def test_default_dataset_matches_legacy_frame_parquet_and_closes_cursor(tmp_path):
    """기본 경로가 이전 dict 목록 방식과 프레임·parquet·커서 정리를 같게 합니다."""
    import numpy as np

    from src.ml.dataset import TRAINING_COLUMNS, build_training_dataset

    columns = list(TRAINING_COLUMNS)
    rows: list[dict] = []
    for index in range(24):
        row = dict.fromkeys(columns)
        row.update(
            {
                "bid_ntce_no": f"S{index:06d}",
                "bid_ntce_nm": f"용역 {index}",
                "ntce_instt_nm": None if index % 4 == 0 else f"기관{index % 3}",
                "dminstt_nm": None if index % 7 == 0 else f"기관{index % 5}",
                "category": "Servc",
                "cntrct_mthd_nm": None if index % 3 == 0 else "제한경쟁",
                "ntce_kind_nm": "등록공고",
                "bid_methd_nm": "전자입찰",
                "presmpt_prce": 110_000_000 + index * 1_000,
                "base_amount": 105_000_000 + index * 1_000,
                "bid_ntce_dt": f"2024-01-{index % 20 + 1:02d} 09:00:00",
                "bid_clse_dt": f"2024-02-{index % 20 + 1:02d} 09:00:00",
                "openg_dt": f"2024-03-{index % 20 + 1:02d} 09:00:00",
                "sucsf_bid_amt": None if index == 23 else 100_000_000 + index * 1_000,
                "winning_rate": 88.0 + index * 0.1,
                "lwlt_rate": None if index % 5 == 0 else (0.0 if index % 6 == 0 else 87.7),
                "prearng_mthd": None if index % 2 else "복수예가",
                "sucsfbid_mthd_nm": "적격심사",
                "srvce_div_nm": None if index % 8 == 0 else "기술용역",
                "lrg_clsfc_nm": "청소",
                "mid_clsfc_nm": None,
                "clsfc_nm": "소분류",
                "intrbid_yn": "N",
                "ppsw_gnrl_srvce_yn": "N",
                "tech_ablt_evl_rt": None if index % 3 == 0 else (90 if index % 2 else 90.5),
                "bid_prce_evl_rt": None if index % 4 == 0 else 10.0,
                "tot_prdprc_num": np.nan if index % 5 == 0 else 15,
                "drwt_prdprc_num": 4,
            }
        )
        rows.append(row)

    class _Row:
        def __init__(self, values):
            self._values = values

        def keys(self):
            return columns

        def __getitem__(self, key):
            return self._values[key]

    class _Result:
        def __init__(self, data, session):
            self._data = data
            self._session = session
            self.open = False
            self.closed = False

        def keys(self):
            return columns

        def mappings(self):
            self.open = True
            self._session.open_results.add(self)
            return self

        def __iter__(self):
            return iter(_Row(row) for row in self._data)

        def all(self):
            return list(self)

        def close(self):
            self.open = False
            self.closed = True
            self._session.open_results.discard(self)

    class _Session:
        def __init__(self, data):
            self._data = data
            self.open_results: set[_Result] = set()
            self.results: list[_Result] = []

        def execute(self, stmt):
            if self.open_results:
                raise RuntimeError("이전 서버 커서가 닫히지 않았습니다")
            result = _Result(self._data, self)
            self.results.append(result)
            return result

    session = _Session(rows)
    df = build_training_dataset(
        session,
        category_code="Servc",
        output_dir=tmp_path,
        require_announcement=False,
        persist=True,
    )
    expected = _legacy_dataset_frame(rows, columns)
    assert_frame_equal(df, expected, check_exact=True, check_dtype=True)
    parquet_path = tmp_path / "dataset_Servc.parquet"
    assert parquet_path.exists()
    assert_frame_equal(pd.read_parquet(parquet_path), expected, check_exact=True, check_dtype=True)
    legacy_dir = tmp_path / "legacy"
    legacy_dir.mkdir()
    legacy_path = legacy_dir / "dataset_Servc.parquet"
    expected.to_parquet(legacy_path, index=False)
    assert parquet_path.read_bytes() == legacy_path.read_bytes()
    assert session.results
    assert all(result.closed for result in session.results)
    assert not session.open_results
    followup = session.execute(object())
    assert followup.open is False


def test_default_dataset_session_can_run_followup_query(isolated_db, tmp_path):
    """스트림 커서를 닫은 뒤 같은 SQLAlchemy 세션에서 다음 질의가 됩니다."""
    from datetime import datetime

    from sqlalchemy import text

    from src.app.models.bids import BidAnnouncement, BidResult
    from src.ml.dataset import build_training_dataset

    base = datetime(2024, 1, 1, 9, 0, 0)
    isolated_db.add(
        BidResult(
            bid_ntce_no="CUR01",
            bid_ntce_ord="00",
            category="Servc",
            bid_ntce_nm="용역 커서",
            dminstt_nm="기관1",
            sucsf_bid_amt=100_000_000,
            sucsf_bid_rate=88.5,
            rl_openg_dt=base,
            collected_at=base,
        )
    )
    isolated_db.add(
        BidAnnouncement(
            bid_ntce_no="CUR01",
            bid_ntce_ord="000",
            category="Servc",
            bid_ntce_nm="용역 커서",
            ntce_instt_nm="발주기관1",
            dminstt_nm="기관1",
            presmpt_prce=110_000_000,
            base_amount=105_000_000,
            bid_ntce_dt=base,
            bid_clse_dt=base,
            collected_at=base,
        )
    )
    isolated_db.commit()

    df = build_training_dataset(
        isolated_db, category_code="Servc", output_dir=tmp_path, persist=False
    )
    assert len(df) == 1
    assert isolated_db.execute(text("SELECT 1")).scalar() == 1


def test_numeric_matrix_keeps_legacy_memory_order_and_ridge_predictions():
    """수치 행렬이 이전 DataFrame.to_numpy 와 같은 F 순서·값·Ridge 예측을 냅니다."""
    import numpy as np
    from sklearn.linear_model import Ridge

    import src.ml.trainer as trainer_module

    X = pd.DataFrame(
        {
            "tech_ablt_evl_rt": [1.0, 2.5, 3.0, 4.25, 5.5],
            "tot_prdprc_num": [10.0, 20.0, 30.0, 40.0, 50.0],
            "srvce_div_nm": pd.Categorical(["가", "나", "가", "다", "나"]),
            "lrg_clsfc_nm": pd.Categorical(["x", "y", "y", "x", "x"]),
        }
    )
    y = np.asarray([85.0, 87.5, 90.0, 92.5, 95.0])

    legacy = X.copy()
    for column in trainer_module._present_categoricals(legacy):
        legacy[column] = legacy[column].cat.codes.astype(float)
    legacy_matrix = np.asarray(legacy.to_numpy(dtype=float))
    matrix = trainer_module._to_numeric_matrix(X)

    assert legacy_matrix.flags.f_contiguous is True
    assert matrix.flags.f_contiguous is True
    assert np.array_equal(matrix, legacy_matrix)

    legacy_model = Ridge(alpha=1.0, random_state=42).fit(legacy_matrix, y)
    legacy_pred = legacy_model.predict(legacy_matrix)
    branch_model = trainer_module._train_ridge_cv(X, y, X, y, {"alpha": 1.0, "random_state": 42})
    assert np.array_equal(branch_model.predict(X), legacy_pred)


def test_trainer_chunk_rows_patch_reaches_training_frames(monkeypatch):
    """trainer 의 FEATURE_CHUNK_ROWS·build_feature_frame 바꿔치기가 새 모듈에 적용됩니다."""
    import src.ml.trainer as trainer_module
    from src.ml.trainer import _build_feature_frame_chunked

    monkeypatch.setattr(trainer_module, "FEATURE_CHUNK_ROWS", 2)
    seen: list[int] = []
    original_build = trainer_module.build_feature_frame

    def spy_build(records):
        seen.append(len(records))
        return original_build(records)

    monkeypatch.setattr(trainer_module, "build_feature_frame", spy_build)
    _build_feature_frame_chunked(_frame(rows=5))
    assert seen == [2, 2, 1]
