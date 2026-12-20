"""
tests/test_ml_seed_feature_gate_20261216.py

학습 시드 재현성과 특징 단일 공급원 게이트를 시험으로 고정합니다.
data/model_files 자산 없이 합성 소형 데이터만 사용합니다.
"""

from __future__ import annotations

import inspect
import json
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from src.ml.trainer import ModelTrainer

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _frame(rows: int = 32) -> pd.DataFrame:
    base = datetime(2024, 1, 1, 9, 0, 0)
    return pd.DataFrame(
        {
            "presmpt_prce": [100_000_000 + i * 7_000 for i in range(rows)],
            "base_amount": [95_000_000 + i * 7_000 for i in range(rows)],
            "category": ["Servc"] * rows,
            "winning_rate": [84.0 + (i % 9) for i in range(rows)],
            "openg_dt": [base + timedelta(days=i) for i in range(rows)],
            "dminstt_nm": [f"기관{i % 5}" for i in range(rows)],
            "bid_ntce_nm": [f"용역 {i % 20}" for i in range(rows)],
        }
    )


def _seed_of(model: object) -> object:
    for candidate in (model, getattr(model, "model", None)):
        if candidate is None:
            continue
        get_params = getattr(candidate, "get_params", None)
        if callable(get_params):
            params = get_params()
            for key in ("random_state", "random_seed"):
                if key in params:
                    return params[key]
        get_all_params = getattr(candidate, "get_all_params", None)
        if callable(get_all_params):
            params = get_all_params()
            for key in ("random_state", "random_seed"):
                if key in params:
                    return params[key]
    return None


def _assert_no_catboost_info() -> None:
    """시험이 저장소 루트에 CatBoost 학습 로그 디렉터리를 남기지 않아야 합니다."""
    leaked = PROJECT_ROOT / "catboost_info"
    assert not leaked.exists(), f"시험 학습 뒤 저장소 루트에 catboost_info 가 남았습니다: {leaked}"


def test_training_entrypoint_exposes_seed_default_42():
    signature = inspect.signature(ModelTrainer.train_and_register)
    assert "seed" in signature.parameters, "학습 진입점에 seed 인자가 있어야 합니다"
    assert signature.parameters["seed"].default == 42


def test_same_seed_trains_identical_predictions(tmp_path):
    signature = inspect.signature(ModelTrainer.train_and_register)
    assert "seed" in signature.parameters, "학습 진입점에 seed 인자가 있어야 합니다"
    assert signature.parameters["seed"].default == 42

    import joblib

    from src.ml.features import apply_categorical_dtypes, build_feature_frame

    frame = _frame(rows=32)
    small_trees = {
        "lightgbm": {"n_estimators": 15},
        "catboost": {"iterations": 15},
        "lightgbm_quantile": {"n_estimators": 15},
    }
    trainer = ModelTrainer(model_name="seed_gate_model", registry_dir=str(tmp_path))
    first = trainer.train_and_register(frame, hyperparams=small_trees, n_folds=2, seed=42)
    second = trainer.train_and_register(frame, hyperparams=small_trees, n_folds=2, seed=42)

    assert first["hyperparams"] == second["hyperparams"]
    assert first["hyperparams"]["lightgbm"]["random_state"] == 42
    assert first["hyperparams"]["catboost"]["random_seed"] == 42
    assert first["hyperparams"]["lightgbm_quantile"]["random_state"] == 42
    assert set(first["candidate_cv_metrics"]) == {"ridge", "lightgbm", "catboost"}

    first_dir = tmp_path / "seed_gate_model" / first["version"]
    second_dir = tmp_path / "seed_gate_model" / second["version"]
    first_model = joblib.load(first_dir / "model.bin")
    second_model = joblib.load(second_dir / "model.bin")

    records = frame.to_dict(orient="records")
    features = pd.DataFrame(build_feature_frame(records))
    metadata = json.loads((first_dir / "metadata.json").read_text(encoding="utf-8"))
    features = apply_categorical_dtypes(features, metadata["category_levels"])
    X = features[metadata["features"]]

    first_pred = np.asarray(first_model.predict(X))
    second_pred = np.asarray(second_model.predict(X))
    assert np.array_equal(first_pred, second_pred), "같은 시드인데 예측이 달라졌습니다"
    _assert_no_catboost_info()


def test_new_training_path_without_seed_fails():
    signature = inspect.signature(ModelTrainer.train_and_register)
    assert "seed" in signature.parameters, "학습 진입점에 seed 인자가 있어야 합니다"

    import src.ml.trainer as trainer_module
    from src.ml.conformal import QUANTILE_HYPERPARAM_KEY, _train_quantile_models
    from src.ml.training_config import SEED_PARAM_BY_MODEL, apply_training_seed

    trainers = {
        name.removeprefix("_train_").removesuffix("_cv"): fn
        for name, fn in vars(trainer_module).items()
        if name.startswith("_train_") and name != "_train_quantile_models" and callable(fn)
    }
    assert {"ridge", "lightgbm", "catboost"} <= set(trainers)
    model_names = set(trainers) | {QUANTILE_HYPERPARAM_KEY}
    missing = sorted(model_names - set(SEED_PARAM_BY_MODEL))
    assert not missing, f"새 학습 경로에 시드 매핑이 없습니다: {missing}"

    seeded = apply_training_seed({}, seed=31415)
    for name in model_names:
        seed_key = SEED_PARAM_BY_MODEL[name]
        assert seeded[name][seed_key] == 31415

    tiny = pd.DataFrame(
        {
            "log_price": [1.0, 2.0, 3.0, 4.0],
            "month_sin": [0.0, 0.5, -0.5, 0.0],
            "month_cos": [1.0, 0.5, 0.5, -1.0],
        }
    )
    y = np.array([80.0, 82.0, 84.0, 83.0])
    small_params = {
        "ridge": {},
        "lightgbm": {"n_estimators": 8},
        "catboost": {"iterations": 8},
    }
    for name, train_fn in trainers.items():
        hyperparams = {**seeded[name], **small_params.get(name, {})}
        model = train_fn(tiny, y, tiny, y, hyperparams)
        assert _seed_of(model) == 31415, f"{name} 학습 경로가 시드를 받지 않았습니다"

    quantile_X = pd.concat([tiny] * 3, ignore_index=True)
    quantile_y = np.tile(y, 3)
    quantile_params = {**seeded[QUANTILE_HYPERPARAM_KEY], "n_estimators": 6}
    quantile_models, _, _ = _train_quantile_models(quantile_X, quantile_y, quantile_params)
    assert quantile_models
    for quantile_model in quantile_models.values():
        assert quantile_model.get_params()["random_state"] == 31415


def test_feature_single_source_gate_and_allowlist(tmp_path):
    script = PROJECT_ROOT / "scripts" / "check_feature_single_source.py"
    assert script.exists(), "특징 단일 공급원 검사 스크립트가 있어야 합니다"

    from scripts import check_feature_single_source as gate

    feature_keys = gate.load_feature_keys(PROJECT_ROOT)
    assert {"log_price", "inst_hist_rate", "weekday_sin"} <= feature_keys
    assert gate.find_violations(PROJECT_ROOT, feature_keys) == []

    for relative, reason in {**gate.FEATURE_ALLOWLIST, **gate.RAW_INPUT_PROVIDERS}.items():
        assert reason.strip(), f"허용 사유가 비었습니다: {relative}"
        assert (PROJECT_ROOT / relative).exists(), f"허용 목록 파일이 없습니다: {relative}"

    rejected = tmp_path / "scripts" / "new_offline_feature.py"
    rejected.parent.mkdir(parents=True)
    rejected.write_text(
        'def build_new_features(frame):\n    frame["log_price"] = 1.0\n',
        encoding="utf-8",
    )
    violations = gate.find_violations(tmp_path, feature_keys)
    assert violations, "허용 목록 밖의 특징 생성이 통과했습니다"
    assert any("log_price" in item.reason for item in violations)
    assert {item.path for item in violations} == {"scripts/new_offline_feature.py"}

    custom = tmp_path / "src" / "ml" / "custom_features.py"
    custom.parent.mkdir(parents=True)
    custom.write_text(
        'def attach_custom(features):\n    features["custom_win_flag"] = 1.0\n',
        encoding="utf-8",
    )
    violations = gate.find_violations(tmp_path, feature_keys)
    assert any("custom_win_flag" in item.reason for item in violations)

    allow_root = tmp_path / "allowlisted"
    allowlisted = allow_root / "scripts" / "eval_servc_flag_features.py"
    allowlisted.parent.mkdir(parents=True)
    allowlisted.write_text(
        'def add_flags(frame):\n    frame["log_price"] = 1.0\n',
        encoding="utf-8",
    )
    assert gate.find_violations(allow_root, feature_keys) == []
    unallowed = gate.find_violations(allow_root, feature_keys, allowlist={})
    assert any(item.path == "scripts/eval_servc_flag_features.py" for item in unallowed)


def test_missing_model_seed_hyperparams_raises_runtime_error(tmp_path, monkeypatch):
    import pytest

    from src.ml import training_config

    assert hasattr(training_config, "SEED_PARAM_BY_MODEL")
    patched = {
        name: key for name, key in training_config.SEED_PARAM_BY_MODEL.items() if name != "lightgbm"
    }
    monkeypatch.setattr(training_config, "SEED_PARAM_BY_MODEL", patched)
    trainer = ModelTrainer(model_name="missing_seed_model", registry_dir=str(tmp_path))
    with pytest.raises(RuntimeError) as excinfo:
        trainer.train_and_register(_frame(rows=16), hyperparams={}, n_folds=2, seed=42)
    assert "lightgbm" in str(excinfo.value), "누락된 모델 이름이 오류에 있어야 합니다"


def test_feature_gate_catches_direct_dict_and_dataframe_returns(tmp_path):
    script = PROJECT_ROOT / "scripts" / "check_feature_single_source.py"
    assert script.exists(), "특징 단일 공급원 검사 스크립트가 있어야 합니다"

    from scripts import check_feature_single_source as gate

    feature_keys = gate.load_feature_keys(PROJECT_ROOT)

    dict_return = tmp_path / "scripts" / "direct_dict_features.py"
    dict_return.parent.mkdir(parents=True)
    dict_return.write_text(
        "def build_custom_features(row):\n"
        "    return {'custom_win_flag': 1.0, 'custom_margin': 0.5}\n",
        encoding="utf-8",
    )
    frame_return = tmp_path / "src" / "ml" / "direct_frame_features.py"
    frame_return.parent.mkdir(parents=True)
    frame_return.write_text(
        "import pandas as pd\n"
        "def build_custom_feature_frame(rows):\n"
        "    return pd.DataFrame([{'custom_win_flag': 1.0} for _ in rows])\n",
        encoding="utf-8",
    )
    key_return = tmp_path / "scripts" / "direct_feature_key.py"
    key_return.write_text(
        "def build_feature_payload():\n    return {'log_price': 1.0}\n",
        encoding="utf-8",
    )

    violations = gate.find_violations(tmp_path, feature_keys)
    by_path = {item.path: item.reason for item in violations}
    assert "scripts/direct_dict_features.py" in by_path
    assert "dict 리터럴" in by_path["scripts/direct_dict_features.py"]
    assert "src/ml/direct_frame_features.py" in by_path
    assert "DataFrame" in by_path["src/ml/direct_frame_features.py"]
    assert "scripts/direct_feature_key.py" in by_path
    assert "log_price" in by_path["scripts/direct_feature_key.py"]


def test_feature_gate_scans_additions_after_delegate_call(tmp_path):
    script = PROJECT_ROOT / "scripts" / "check_feature_single_source.py"
    assert script.exists(), "특징 단일 공급원 검사 스크립트가 있어야 합니다"

    from scripts import check_feature_single_source as gate

    feature_keys = gate.load_feature_keys(PROJECT_ROOT)

    delegate_then_assign = tmp_path / "scripts" / "delegate_then_assign.py"
    delegate_then_assign.parent.mkdir(parents=True)
    delegate_then_assign.write_text(
        "from src.ml.features import build_feature_frame\n"
        "def build_features(frame):\n"
        "    frame = build_feature_frame([frame])[0]\n"
        "    frame['custom_win_flag'] = 1.0\n"
        "    return frame\n",
        encoding="utf-8",
    )
    violations = gate.find_violations(tmp_path, feature_keys)
    assert "scripts/delegate_then_assign.py" in {item.path for item in violations}
    assert any(
        "custom_win_flag" in item.reason
        for item in violations
        if item.path == "scripts/delegate_then_assign.py"
    )

    delegate_contract = tmp_path / "scripts" / "delegate_then_contract_assign.py"
    delegate_contract.parent.mkdir(parents=True, exist_ok=True)
    delegate_contract.write_text(
        "from src.ml.features import build_feature_frame\n"
        "def build_contract_features(frame):\n"
        "    frame = build_feature_frame([frame])[0]\n"
        "    frame['log_price'] = 2.0\n"
        "    return frame\n",
        encoding="utf-8",
    )
    contract_violations = gate.find_violations(tmp_path, feature_keys)
    assert any(
        item.path == "scripts/delegate_then_contract_assign.py" and "log_price" in item.reason
        for item in contract_violations
    ), "delegate 이후 계약 키 덮어쓰기를 잡지 못했습니다"

    delegates_root = tmp_path / "delegates"
    variants = {
        "scripts/update_features.py": (
            "from src.ml.features import build_feature_dict\n"
            "def make_features(row, session):\n"
            "    features = build_feature_dict(row, session)\n"
            "    features.update({'custom_margin': 0.5})\n"
            "    return features\n"
        ),
        "scripts/assign_features.py": (
            "from src.ml.features import build_feature_frame\n"
            "def derive_features(frame):\n"
            "    frame = build_feature_frame(frame)\n"
            "    return frame.assign(custom_margin=0.5)\n"
        ),
        "src/ml/insert_features.py": (
            "from src.ml.features import build_feature_frame\n"
            "def compute_features(frame):\n"
            "    frame = build_feature_frame(frame)\n"
            "    frame.insert(0, 'custom_extra', 1.0)\n"
            "    return frame\n"
        ),
    }
    for relative, source in variants.items():
        target = delegates_root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(source, encoding="utf-8")
    variant_violations = gate.find_violations(delegates_root, feature_keys)
    paths = {item.path for item in variant_violations}
    assert "scripts/update_features.py" in paths
    assert "scripts/assign_features.py" in paths
    assert "src/ml/insert_features.py" in paths
    assert any("custom_margin" in item.reason for item in variant_violations)
    assert any("custom_extra" in item.reason for item in variant_violations)

    allowed_root = tmp_path / "allowed"
    allowed = allowed_root / "scripts" / "delegate_only.py"
    allowed.parent.mkdir(parents=True)
    allowed.write_text(
        "import pandas as pd\n"
        "from src.ml.features import build_feature_frame\n"
        "def build_features(records):\n"
        "    return pd.DataFrame(build_feature_frame(records))\n"
        "def build_serving_features(bid):\n"
        "    merged = build_feature_frame([bid])[0]\n"
        "    merged['_internal_marker'] = True\n"
        "    return merged\n",
        encoding="utf-8",
    )
    assert gate.find_violations(allowed_root, feature_keys) == []


def test_non_default_seed_reaches_model_constructors(tmp_path, monkeypatch):
    signature = inspect.signature(ModelTrainer.train_and_register)
    assert "seed" in signature.parameters, "학습 진입점에 seed 인자가 있어야 합니다"

    import catboost
    import lightgbm
    import sklearn.linear_model

    captured: dict[str, list[dict[str, object]]] = {
        "ridge": [],
        "lightgbm": [],
        "catboost": [],
    }
    real_ridge = sklearn.linear_model.Ridge
    real_lightgbm = lightgbm.LGBMRegressor
    real_catboost = catboost.CatBoostRegressor

    def make_spy(name: str, factory):
        def spy(*args, **kwargs):
            captured[name].append(dict(kwargs))
            return factory(*args, **kwargs)

        return spy

    monkeypatch.setattr(sklearn.linear_model, "Ridge", make_spy("ridge", real_ridge))
    monkeypatch.setattr(lightgbm, "LGBMRegressor", make_spy("lightgbm", real_lightgbm))
    monkeypatch.setattr(catboost, "CatBoostRegressor", make_spy("catboost", real_catboost))

    frame = _frame(rows=32)
    hyperparams = {
        "ridge": {"alpha": 1.0},
        "lightgbm": {"n_estimators": 8},
        "catboost": {"iterations": 8},
        "lightgbm_quantile": {"n_estimators": 6},
    }
    trainer = ModelTrainer(model_name="non_default_seed_model", registry_dir=str(tmp_path))
    result = trainer.train_and_register(frame, hyperparams=hyperparams, n_folds=2, seed=7)

    for name in ("ridge", "lightgbm", "catboost"):
        assert captured[name], f"{name} 모델 생성자를 가로채지 못했습니다"
    assert all(item.get("random_state") == 7 for item in captured["ridge"])
    assert all(item.get("random_state") == 7 for item in captured["lightgbm"])
    assert all(item.get("random_seed") == 7 for item in captured["catboost"])
    assert result["hyperparams"]["ridge"]["random_state"] == 7
    assert result["hyperparams"]["lightgbm"]["random_state"] == 7
    assert result["hyperparams"]["catboost"]["random_seed"] == 7
    assert result["hyperparams"]["lightgbm_quantile"]["random_state"] == 7
    _assert_no_catboost_info()


def test_seed_gate_docs_describe_known_limits():
    doc = PROJECT_ROOT / "docs" / "ops" / "ml_seed_feature_gate_20261216.md"
    assert doc.exists(), "시드·특징 게이트 문서가 있어야 합니다"
    text = doc.read_text(encoding="utf-8")
    assert "알려진 한계" in text
    assert "tests/test_serving_feature_parity.py" in text
    assert "동적" in text
    assert "unpack" in text
    assert "tuple slice" in text
