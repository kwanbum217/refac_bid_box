"""깨진 모델 폴더와 없는 모델 요청에서 전체 재로드 폭주를 막고 자가 회복을 검증합니다."""

import json

import joblib
import pytest
from sklearn.linear_model import LinearRegression


def _write_model(root, model_id, *, broken=False):
    slot = root / model_id
    slot.mkdir(parents=True, exist_ok=True)
    if broken:
        (slot / "model.bin").write_bytes(b"corrupted")
    else:
        joblib.dump(LinearRegression().fit([[0.0], [1.0]], [0.0, 1.0]), slot / "model.bin")
    metadata = {"id": model_id, "name": model_id, "type": "joblib", "features": ["x"]}
    (slot / "metadata.json").write_text(json.dumps(metadata), encoding="utf-8")
    return slot


def _write_generation(slot, version):
    gen_dir = slot / "generations" / version
    gen_dir.mkdir(parents=True, exist_ok=True)
    joblib.dump(LinearRegression().fit([[0.0], [1.0]], [0.0, 1.0]), gen_dir / "model.bin")
    metadata = {
        "id": slot.name,
        "name": slot.name,
        "type": "joblib",
        "features": ["x"],
        "version": version,
    }
    (gen_dir / "metadata.json").write_text(json.dumps(metadata), encoding="utf-8")
    return gen_dir


def _count_discover(monkeypatch, registry):
    loads: list[int] = []
    original = registry.discover_models.__func__

    def counted(cls, registry=None):
        loads.append(1)
        return original(cls, registry=registry)

    monkeypatch.setattr(registry, "discover_models", classmethod(counted))
    return loads


@pytest.fixture
def registry(tmp_path, monkeypatch):
    from src.ml.model_registry import ModelRegistry

    monkeypatch.setattr(ModelRegistry, "_get_model_root", classmethod(lambda cls: str(tmp_path)))
    monkeypatch.setattr(ModelRegistry, "_models", {})
    monkeypatch.setattr(ModelRegistry, "_serving_signature", None, raising=False)
    monkeypatch.setattr(ModelRegistry, "_serving_state", None, raising=False)
    monkeypatch.setattr(ModelRegistry, "_last_load_attempt", None, raising=False)
    monkeypatch.setattr(ModelRegistry, "_failed_model_ids", frozenset(), raising=False)
    monkeypatch.setattr(ModelRegistry, "_quiet_failed_ids", frozenset(), raising=False)
    monkeypatch.setenv("SKIP_MODEL_LOAD", "false")
    return ModelRegistry


def test_broken_model_requests_do_not_repeat_full_reload(tmp_path, registry, monkeypatch):
    _write_model(tmp_path, "good")
    _write_model(tmp_path, "bad", broken=True)
    loads = _count_discover(monkeypatch, registry)

    for _ in range(20):
        assert registry.get_model("good") is not None
        assert registry.get_model("bad") is None

    assert len(loads) <= 1


def test_missing_model_requests_do_not_repeat_full_reload(tmp_path, registry, monkeypatch):
    _write_model(tmp_path, "good")
    assert registry.load_all_models() == 1
    loads = _count_discover(monkeypatch, registry)

    for _ in range(20):
        assert registry.get_model("ghost") is None

    assert len(loads) == 0


def test_fixing_broken_file_recovers_without_restart(tmp_path, registry, monkeypatch):
    _write_model(tmp_path, "good")
    bad_slot = _write_model(tmp_path, "bad", broken=True)
    loads = _count_discover(monkeypatch, registry)

    for _ in range(5):
        assert registry.get_model("bad") is None
    assert registry.get_model("good") is not None
    assert len(loads) == 1

    joblib.dump(LinearRegression().fit([[0.0], [1.0]], [0.0, 1.0]), bad_slot / "model.bin")

    assert registry.get_model("bad") is not None
    assert len(loads) == 2


def test_force_reload_ignores_suppression(tmp_path, registry, monkeypatch):
    _write_model(tmp_path, "good")
    _write_model(tmp_path, "bad", broken=True)
    assert registry.get_model("good") is not None
    loads = _count_discover(monkeypatch, registry)

    assert registry.load_all_models(force=True) == 1
    assert len(loads) == 1


def test_retry_runs_once_after_minimum_interval(tmp_path, registry, monkeypatch):
    from src.ml import model_registry

    interval = getattr(model_registry, "RELOAD_RETRY_INTERVAL_SECONDS", 60.0)
    now = [1000.0]
    monkeypatch.setattr(model_registry, "_now", lambda: now[0], raising=False)
    _write_model(tmp_path, "good")
    _write_model(tmp_path, "bad", broken=True)
    loads = _count_discover(monkeypatch, registry)

    assert registry.get_model("good") is not None
    assert len(loads) == 1
    now[0] += interval - 1.0
    assert registry.get_model("good") is not None
    assert len(loads) == 1
    now[0] += 2.0
    assert registry.get_model("good") is not None
    assert len(loads) == 2


def test_failed_model_error_logged_once_per_state(tmp_path, registry, caplog):
    _write_model(tmp_path, "good")
    _write_model(tmp_path, "bad", broken=True)

    with caplog.at_level("ERROR"):
        assert registry.get_model("good") is not None
        for _ in range(5):
            assert registry.get_model("bad") is None

    errors = [record for record in caplog.records if "모델 로드 오류" in record.getMessage()]
    assert len(errors) == 1


def test_pointer_change_reloads_without_restart(tmp_path, registry):
    root = tmp_path
    slot = root / "m"
    _write_generation(slot, "v_old")
    _write_generation(slot, "v_new")
    (slot / "LIVE.local").write_text("v_old\n", encoding="utf-8")

    old_wrapper = registry.get_model("m")
    assert old_wrapper is not None
    assert old_wrapper.metadata["version"] == "v_old"

    (slot / "LIVE.local").write_text("v_new\n", encoding="utf-8")
    new_wrapper = registry.get_model("m")
    assert new_wrapper is not None
    assert new_wrapper is not old_wrapper
    assert new_wrapper.metadata["version"] == "v_new"
