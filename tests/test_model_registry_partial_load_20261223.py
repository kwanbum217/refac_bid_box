"""모델 하나가 깨졌을 때 첫 적재와 실행 중 재로드의 동작을 검증합니다."""

import json

import joblib
import pytest
from sklearn.linear_model import LinearRegression


def _write_model(root, model_id, *, broken=False):
    slot = root / model_id
    slot.mkdir(parents=True)
    if broken:
        (slot / "model.bin").write_bytes(b"corrupted")
    else:
        joblib.dump(LinearRegression().fit([[0.0], [1.0]], [0.0, 1.0]), slot / "model.bin")
    metadata = {"id": model_id, "name": model_id, "type": "joblib", "features": ["x"]}
    (slot / "metadata.json").write_text(json.dumps(metadata), encoding="utf-8")
    return slot


@pytest.fixture
def registry(tmp_path, monkeypatch):
    from src.ml.model_registry import ModelRegistry

    monkeypatch.setattr(ModelRegistry, "_get_model_root", classmethod(lambda cls: str(tmp_path)))
    monkeypatch.setattr(ModelRegistry, "_models", {})
    monkeypatch.setattr(ModelRegistry, "_serving_signature", None, raising=False)
    monkeypatch.setenv("SKIP_MODEL_LOAD", "false")
    return ModelRegistry


def test_first_load_serves_healthy_models_when_one_is_broken(tmp_path, registry):
    _write_model(tmp_path, "good")
    _write_model(tmp_path, "bad", broken=True)

    registry.load_all_models()

    assert sorted(registry._models) == ["good"]


def test_failed_reload_is_not_repeated_until_pointer_changes(tmp_path, registry, monkeypatch):
    slot = _write_model(tmp_path, "good")
    registry.load_all_models()
    kept = registry._models["good"]

    (slot / "model.bin").write_bytes(b"corrupted")
    (slot / "LIVE").write_text("missing_generation\n", encoding="utf-8")
    loads: list[int] = []
    original = registry.discover_models.__func__

    def _counted(cls, registry=None):
        loads.append(1)
        return original(cls, registry=registry)

    monkeypatch.setattr(registry, "discover_models", classmethod(_counted))
    for _ in range(3):
        registry._sync_registry()

    assert registry._models["good"] is kept
    assert len(loads) == 1


def test_partial_first_load_is_not_repeated_every_sync(tmp_path, registry, monkeypatch):
    _write_model(tmp_path, "good")
    _write_model(tmp_path, "bad", broken=True)
    registry.load_all_models()
    loads: list[int] = []
    original = registry.discover_models.__func__

    def _counted(cls, registry=None):
        loads.append(1)
        return original(cls, registry=registry)

    monkeypatch.setattr(registry, "discover_models", classmethod(_counted))
    for _ in range(10):
        registry._sync_registry()

    assert sorted(registry._models) == ["good"]
    assert len(loads) == 0
