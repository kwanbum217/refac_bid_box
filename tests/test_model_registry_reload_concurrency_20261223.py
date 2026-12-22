"""모델 재로드 중 동시 요청의 안정성을 검증합니다."""

import json
import threading
import time

import joblib
import pytest
from sklearn.linear_model import LinearRegression

THREAD_COUNT = 8
# 정상일 때는 바로 풀리는 대기의 상한입니다. 과부하에서도 실패하지 않게 넉넉히 둡니다.
WAIT_SECONDS = 30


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
    generation = slot / "generations" / version
    generation.mkdir(parents=True, exist_ok=True)
    joblib.dump(LinearRegression().fit([[0.0], [1.0]], [0.0, 1.0]), generation / "model.bin")
    metadata = {
        "id": slot.name,
        "name": slot.name,
        "type": "joblib",
        "features": ["x"],
        "version": version,
    }
    (generation / "metadata.json").write_text(json.dumps(metadata), encoding="utf-8")


def _new_registry(tmp_path, monkeypatch):
    from src.ml.model_registry import ModelRegistry

    monkeypatch.setattr(ModelRegistry, "_get_model_root", classmethod(lambda cls: str(tmp_path)))
    monkeypatch.setattr(ModelRegistry, "_models", {})
    monkeypatch.setattr(ModelRegistry, "_serving_signature", None, raising=False)
    monkeypatch.setattr(ModelRegistry, "_serving_state", None, raising=False)
    monkeypatch.setattr(ModelRegistry, "_last_load_attempt", None, raising=False)
    monkeypatch.setattr(ModelRegistry, "_failed_model_ids", frozenset(), raising=False)
    monkeypatch.setattr(ModelRegistry, "_quiet_failed_ids", frozenset(), raising=False)
    monkeypatch.setattr(ModelRegistry, "_loaded_model_root", None, raising=False)
    monkeypatch.setenv("SKIP_MODEL_LOAD", "false")
    return ModelRegistry


def _concurrent_requests(registry, model_id, *, before_release=None):
    barrier = threading.Barrier(THREAD_COUNT + 1)
    results = [None] * THREAD_COUNT
    errors = []

    def request(index):
        try:
            barrier.wait(timeout=WAIT_SECONDS)
            results[index] = registry.get_model(model_id)
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=request, args=(index,)) for index in range(THREAD_COUNT)]
    for thread in threads:
        thread.start()
    if before_release is not None:
        before_release()
    barrier.wait(timeout=WAIT_SECONDS)
    deadline = time.monotonic() + WAIT_SECONDS
    for thread in threads:
        thread.join(max(0, deadline - time.monotonic()))
    assert not any(thread.is_alive() for thread in threads)
    assert not errors
    return results


@pytest.fixture
def registry(tmp_path, monkeypatch):
    return _new_registry(tmp_path, monkeypatch)


def test_concurrent_broken_model_requests_do_not_repeat_full_reload(
    tmp_path, registry, monkeypatch
):
    _write_model(tmp_path, "good")
    _write_model(tmp_path, "bad", broken=True)
    discoveries = []
    original_discover = registry.discover_models.__func__

    def count_discover(cls, registry=None):
        discoveries.append(1)
        return original_discover(cls, registry=registry)

    monkeypatch.setattr(registry, "discover_models", classmethod(count_discover))
    results = _concurrent_requests(registry, "bad")

    assert results == [None] * THREAD_COUNT
    assert len(discoveries) == 1
    assert registry.get_model("good") is not None


def test_concurrent_requests_serve_old_or_new_version_during_pointer_reload(
    tmp_path, registry, monkeypatch
):
    slot = tmp_path / "m"
    _write_generation(slot, "v_old")
    _write_generation(slot, "v_new")
    pointer = slot / "LIVE.local"
    pointer.write_text("v_old\n", encoding="utf-8")
    assert registry.get_model("m").metadata["version"] == "v_old"

    reload_started = threading.Event()
    release_reload = threading.Event()
    all_requests_checked_state = threading.Event()
    checked_thread_ids = set()
    checked_lock = threading.Lock()
    discoveries = []
    original_discover = registry.discover_models.__func__
    original_disk_state = registry._disk_state.__func__

    def block_discover(cls, registry=None):
        discoveries.append(1)
        reload_started.set()
        if not release_reload.wait(timeout=WAIT_SECONDS):
            raise AssertionError("재로드 대기 해제 시간 초과")
        return original_discover(cls, registry=registry)

    def track_disk_state(cls, model_ids):
        state = original_disk_state(cls, model_ids)
        with checked_lock:
            checked_thread_ids.add(threading.get_ident())
            if len(checked_thread_ids) == THREAD_COUNT:
                all_requests_checked_state.set()
        return state

    monkeypatch.setattr(registry, "discover_models", classmethod(block_discover))
    monkeypatch.setattr(registry, "_disk_state", classmethod(track_disk_state))

    barrier = threading.Barrier(THREAD_COUNT + 1)
    results = [None] * THREAD_COUNT
    errors = []

    def request(index):
        try:
            barrier.wait(timeout=WAIT_SECONDS)
            results[index] = registry.get_model("m")
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=request, args=(index,)) for index in range(THREAD_COUNT)]
    for thread in threads:
        thread.start()
    pointer.write_text("v_new\n", encoding="utf-8")
    barrier.wait(timeout=WAIT_SECONDS)
    try:
        assert reload_started.wait(timeout=WAIT_SECONDS)
        assert all_requests_checked_state.wait(timeout=WAIT_SECONDS)
    finally:
        release_reload.set()

    deadline = time.monotonic() + WAIT_SECONDS
    for thread in threads:
        thread.join(max(0, deadline - time.monotonic()))

    assert not any(thread.is_alive() for thread in threads)
    assert not errors
    assert all(result is not None for result in results)
    assert {result.metadata["version"] for result in results} <= {"v_old", "v_new"}
    assert len(discoveries) == 1
    assert registry.get_model("m").metadata["version"] == "v_new"
