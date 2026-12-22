"""자동 승격 워커 연결·로컬 포인터·앱 재로드·예측 비적용 표본 제외 시험 (2026-12-23).

새 모듈 심볼은 기준 코드에서 수집 오류를 내지 않도록 시험 함수 안에서 import 합니다.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import joblib
import pandas as pd
import pytest
from sklearn.linear_model import LinearRegression

MODEL_NAME = "test_model"
SERVABLE_FEATURES = ["log_price", "month", "inst_hist_rate"]
INDUSTRIES = ("dispatch", "security", "sanitation", "job_placement")
REPO_ROOT = Path(__file__).resolve().parents[1]


def _training_metadata(version: str) -> dict:
    return {
        "model_name": MODEL_NAME,
        "version": version,
        "model_type": "lightgbm",
        "features": SERVABLE_FEATURES,
        "samples_count": 1000,
        "metrics": {"r2": 0.68, "rmse": 2.7, "mape": 1.46},
        "time_sorted_split": True,
        "holdout_is_overfit": False,
        "cv_metrics": {"folds": [{"r2": 0.67}, {"r2": 0.69}]},
    }


def _make_linearModel():
    return LinearRegression().fit([[0.0, 1.0, 0.9], [1.0, 2.0, 0.8]], [1.0, 2.0])


def _write_training_model(path: Path, version: str, model=None) -> None:
    path.mkdir(parents=True, exist_ok=True)
    joblib.dump(model or _make_linearModel(), path / "model.bin")
    (path / "metadata.json").write_text(
        json.dumps(_training_metadata(version), ensure_ascii=False), encoding="utf-8"
    )


def _write_joblib_generation(path: Path, version: str, coefficient: float) -> None:
    from src.ml.model_integrity import write_manifest

    path.mkdir(parents=True, exist_ok=True)
    model = LinearRegression().fit(pd.DataFrame({"x": [0.0, 1.0]}), [0.0, coefficient])
    joblib.dump(model, path / "model.bin")
    (path / "metadata.json").write_text(
        json.dumps(
            {
                "model_name": "m",
                "version": version,
                "type": "joblib",
                "features": ["x"],
                "required_features": ["x"],
            }
        ),
        encoding="utf-8",
    )
    write_manifest(path)


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603
        ["git", *args],  # noqa: S607
        cwd=repo,
        text=True,
        capture_output=True,
        check=False,
    )


def test_auto_promotion_defaults_cron_and_config_surface(monkeypatch):
    from src.app.core.config import settings
    from src.tasks import scheduled_tasks, worker

    # 기본값은 꺼짐이어야 합니다.
    assert getattr(settings, "ML_AUTO_PROMOTION_ENABLED", None) is False
    task = getattr(scheduled_tasks, "ml_auto_promotion_task", None)
    assert task is not None
    registered = [
        function
        for function in worker.WorkerSettings.functions
        if getattr(function, "name", None) == "ml_auto_promotion_task"
    ]
    assert len(registered) == 1

    jobs = [
        job
        for job in worker.WorkerSettings.cron_jobs
        if getattr(job.coroutine, "__name__", "") == "ml_auto_promotion_task"
    ]
    assert len(jobs) == 1
    job = jobs[0]
    assert job.hour == 5
    assert job.minute == 30
    assert job.run_at_startup is False
    assert job.timeout_s == 3600
    assert scheduled_tasks.ML_AUTO_PROMOTION_HOUR == 5
    assert scheduled_tasks.ML_AUTO_PROMOTION_MINUTE == 30

    env_example = (REPO_ROOT / ".env.example").read_text(encoding="utf-8")
    assert "ML_AUTO_PROMOTION_ENABLED=false" in env_example
    for compose in ("docker-compose.yml", "docker-compose.prod.yml"):
        text = (REPO_ROOT / compose).read_text(encoding="utf-8")
        assert "ML_AUTO_PROMOTION_ENABLED=${ML_AUTO_PROMOTION_ENABLED:-false}" in text
    env_docs = (REPO_ROOT / "docs/ops/environment_variables.md").read_text(encoding="utf-8")
    assert "ML_AUTO_PROMOTION_ENABLED" in env_docs
    runbook = (REPO_ROOT / "docs/ops/model_promotion_runbook.md").read_text(encoding="utf-8")
    assert "LIVE.local" in runbook


async def test_disabled_auto_promotion_task_skips_without_engine_or_writes(tmp_path, monkeypatch):
    from src.app.core.config import settings
    from src.tasks import scheduled_tasks, worker

    task = getattr(scheduled_tasks, "ml_auto_promotion_task", None)
    assert task is not None
    assert hasattr(scheduled_tasks, "ML_AUTO_PROMOTION_SUCCESS_STATUSES")

    calls: list[str] = []
    monkeypatch.setattr(worker, "record_schedule_result", lambda *a, **k: None)
    monkeypatch.setattr(settings, "ML_AUTO_PROMOTION_ENABLED", False)
    monkeypatch.setattr(
        scheduled_tasks,
        "_acquire_ml_auto_promotion_claim",
        lambda: calls.append("claim"),
    )

    import src.ml.auto_promotion as auto_promotion

    monkeypatch.setattr(
        auto_promotion, "run_auto_promotion", lambda *a, **k: calls.append("engine")
    )
    model_dir = tmp_path / "model_files" / MODEL_NAME
    model_dir.mkdir(parents=True)
    sentinel = model_dir / "LIVE"
    sentinel.write_text("tracked_generation\n", encoding="utf-8")
    before = {str(p): p.read_bytes() for p in sorted(tmp_path.rglob("*")) if p.is_file()}

    result = await task({})

    assert result["status"] == "skipped"
    assert result["reason"] == "disabled"
    assert calls == []
    after = {str(p): p.read_bytes() for p in sorted(tmp_path.rglob("*")) if p.is_file()}
    assert after == before


def test_local_pointer_priority_and_broken_pointer_falls_back_with_warning(tmp_path, caplog):
    from src.ml.model_registry import resolve_serving_tree

    slot = tmp_path / MODEL_NAME
    old_gen = slot / "generations" / "v_old"
    new_gen = slot / "generations" / "v_new"
    for gen in (old_gen, new_gen):
        gen.mkdir(parents=True)
        (gen / "metadata.json").write_text(json.dumps({"version": gen.name}), encoding="utf-8")
    (slot / "LIVE").write_text("v_old\n", encoding="utf-8")
    (slot / "LIVE.local").write_text("v_new\n", encoding="utf-8")

    assert resolve_serving_tree(slot) == new_gen

    (slot / "LIVE.local").write_text("v_missing\n", encoding="utf-8")
    with caplog.at_level("WARNING"):
        assert resolve_serving_tree(slot) == old_gen
    assert any(
        "LIVE.local" in record.getMessage() or "로컬 LIVE 포인터" in record.getMessage()
        for record in caplog.records
    )

    (slot / "LIVE.local").unlink()
    assert resolve_serving_tree(slot) == old_gen
    from src.ml.model_registry import LOCAL_LIVE_FILENAME

    assert LOCAL_LIVE_FILENAME == "LIVE.local"


def test_git_repo_promotion_and_rollback_keep_tracked_files_and_prune_auto_only(tmp_path):
    import inspect

    from src.ml import promotion
    from src.ml.model_integrity import write_manifest
    from src.ml.model_registry import AUTO_PROMOTED_MARKER, resolve_serving_tree

    assert hasattr(promotion, "live_pointer_write_path")
    assert "mark_auto_promoted" in inspect.signature(promotion.promote).parameters
    assert "mark_auto_promoted" in inspect.signature(promotion.rollback).parameters
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / ".gitignore").write_text(
        (REPO_ROOT / ".gitignore").read_text(encoding="utf-8"), encoding="utf-8"
    )
    assert _git(repo, "init", "-q").returncode == 0
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "tester")

    serving_dir = repo / "data/model_files"
    slot = serving_dir / MODEL_NAME
    tracked_gen = slot / "generations" / "v_tracked_000"
    _write_training_model(tracked_gen, "v_tracked_000")
    write_manifest(tracked_gen)
    (slot / "LIVE").write_text("v_tracked_000\n", encoding="utf-8")
    tracked_live = slot / "LIVE"
    tracked_live_before = tracked_live.read_bytes()

    _git(repo, "add", "-f", ".gitignore", "data/model_files")
    assert _git(repo, "commit", "-q", "-m", "baseline").returncode == 0

    registry_dir = tmp_path / "registry"
    version_one = "v_20260801_000000_000"
    version_two = "v_20260802_000000_000"
    _write_training_model(registry_dir / MODEL_NAME / version_one, version_one)
    _write_training_model(registry_dir / MODEL_NAME / version_two, version_two)
    backup_dir = tmp_path / "backup"
    audit_path = tmp_path / "audit.log"

    first = promotion.promote(
        MODEL_NAME,
        version_one,
        registry_dir=registry_dir,
        serving_dir=serving_dir,
        backup_dir=backup_dir,
        audit_log_path=audit_path,
        force=True,
        mark_auto_promoted=True,
    )
    assert first["version"] == version_one
    assert tracked_live.read_bytes() == tracked_live_before
    local_pointer = slot / "LIVE.local"
    assert local_pointer.is_file()
    first_generation = local_pointer.read_text(encoding="utf-8").strip()
    first_tree = slot / "generations" / first_generation
    assert resolve_serving_tree(slot) == first_tree
    assert (first_tree / AUTO_PROMOTED_MARKER).is_file()
    assert _git(repo, "status", "--porcelain").stdout.strip() == ""

    # 자동 표식이 있는 오래된 세대만 지우고, 표식 없는 세대와 직전 세대는 보존합니다.
    auto_old = slot / "generations" / "v_auto_old_000"
    auto_old.mkdir(parents=True)
    (auto_old / "metadata.json").write_text("{}", encoding="utf-8")
    (auto_old / AUTO_PROMOTED_MARKER).write_text("auto\n", encoding="utf-8")
    manual_old = slot / "generations" / "v_manual_old_000"
    manual_old.mkdir(parents=True)
    (manual_old / "metadata.json").write_text("{}", encoding="utf-8")

    promotion.promote(
        MODEL_NAME,
        version_two,
        registry_dir=registry_dir,
        serving_dir=serving_dir,
        backup_dir=backup_dir,
        audit_log_path=audit_path,
        force=True,
        mark_auto_promoted=True,
    )
    second_generation = local_pointer.read_text(encoding="utf-8").strip()
    assert second_generation != first_generation
    assert tracked_live.read_bytes() == tracked_live_before
    assert (slot / "generations" / second_generation).is_dir()
    assert first_tree.is_dir()
    assert tracked_gen.is_dir()
    assert manual_old.is_dir()
    assert not auto_old.exists()
    assert _git(repo, "status", "--porcelain").stdout.strip() == ""

    rolled = promotion.rollback(
        MODEL_NAME,
        serving_dir=serving_dir,
        backup_dir=backup_dir,
        mark_auto_promoted=True,
    )
    assert rolled["restored_version"] == version_one
    restored_tree = resolve_serving_tree(slot)
    assert restored_tree.parent.name == "generations"
    assert restored_tree != first_tree
    assert (restored_tree / AUTO_PROMOTED_MARKER).is_file()
    assert tracked_live.read_bytes() == tracked_live_before
    assert local_pointer.is_file()
    assert local_pointer.read_text(encoding="utf-8").strip() == restored_tree.name
    assert _git(repo, "status", "--porcelain").stdout.strip() == ""


def test_gitignore_covers_local_pointer_and_new_generations(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / ".gitignore").write_text(
        (REPO_ROOT / ".gitignore").read_text(encoding="utf-8"), encoding="utf-8"
    )
    assert _git(repo, "init", "-q").returncode == 0
    for relative in (
        "data/model_files/test_model/LIVE.local",
        "data/model_files/test_model/generations/v_new/metadata.json",
    ):
        result = _git(repo, "check-ignore", "-q", relative)
        assert result.returncode == 0, relative


def test_model_registry_reloads_on_pointer_change_and_keeps_old_on_failure(
    tmp_path, monkeypatch, caplog
):
    from src.ml.model_registry import ModelRegistry

    assert hasattr(ModelRegistry, "_serving_pointer_signature")
    root = tmp_path / "model_files"
    slot = root / "m"
    _write_joblib_generation(slot / "generations" / "v_old_000", "v_old_000", 1.0)
    _write_joblib_generation(
        slot / "generations" / "v_new_generation_000", "v_new_generation_000", 3.0
    )
    (slot / "LIVE.local").write_text("v_old_000\n", encoding="utf-8")

    monkeypatch.setattr(ModelRegistry, "_get_model_root", classmethod(lambda cls: str(root)))
    monkeypatch.setattr(ModelRegistry, "_models", {})
    monkeypatch.setattr(ModelRegistry, "_serving_signature", None)
    monkeypatch.setenv("SKIP_MODEL_LOAD", "false")

    old_wrapper = ModelRegistry.get_model("m")
    assert old_wrapper is not None
    frame = pd.DataFrame([{"x": 2.0}])
    assert old_wrapper.predict(frame) == pytest_approx(2.0)

    (slot / "LIVE.local").write_text("v_new_generation_000\n", encoding="utf-8")
    new_wrapper = ModelRegistry.get_model("m")
    assert new_wrapper is not old_wrapper
    assert new_wrapper.predict(frame) == pytest_approx(6.0)

    bad_dir = slot / "generations" / "v_bad_generation_000"
    _write_joblib_generation(bad_dir, "v_bad_generation_000", 9.0)
    (bad_dir / "model.bin").write_bytes(b"corrupted")
    (slot / "LIVE.local").write_text("v_bad_generation_000\n", encoding="utf-8")
    with caplog.at_level("WARNING"):
        kept_wrapper = ModelRegistry.get_model("m")
    assert kept_wrapper is new_wrapper
    assert kept_wrapper.predict(frame) == pytest_approx(6.0)
    assert any("기존 모델을 유지" in record.getMessage() for record in caplog.records)


def pytest_approx(value: float):
    import pytest

    return pytest.approx(value)


def _make_env(tmp_path: Path) -> dict:
    from src.ml.model_integrity import write_manifest

    registry = tmp_path / "registry"
    serving = tmp_path / "serving"
    backup = tmp_path / "backup"
    audit = tmp_path / "promotion_audit.log"
    champion_meta = _training_metadata("v_20260101_000000_000")
    candidate_meta = _training_metadata("v_20260201_000000_000")
    champion_dir = registry / MODEL_NAME / "v_20260101_000000_000"
    candidate_dir = registry / MODEL_NAME / "v_20260201_000000_000"
    _write_training_model(champion_dir, champion_meta["version"])
    _write_training_model(candidate_dir, candidate_meta["version"])
    serving_slot = serving / MODEL_NAME
    serving_slot.mkdir(parents=True)
    joblib.dump(_make_linearModel(), serving_slot / "model.bin")
    from src.ml import promotion

    payload = promotion.build_serving_metadata(champion_meta, "Servc")
    payload["promoted_at"] = "2026-01-02T00:00:00"
    (serving_slot / "metadata.json").write_text(
        json.dumps(payload, ensure_ascii=False), encoding="utf-8"
    )
    write_manifest(serving_slot)
    return {
        "registry": registry,
        "serving": serving,
        "backup": backup,
        "audit": audit,
        "serving_slot": serving_slot,
        "candidate_dir": candidate_dir,
    }


def _samples(count: int, start_id: int = 1) -> list[dict]:
    return [
        {
            "bid_id": start_id + index,
            "actual_rate": 90.0,
            "opened_at": "2026-03-01T00:00:00",
            "openg_dt": "2026-02-15T00:00:00",
            "institution_name": "테스트기관",
            "industry_keys": (INDUSTRIES[index % 4],),
        }
        for index in range(count)
    ]


def _spcc_samples(count: int) -> list[dict]:
    samples = _samples(count)
    for index, sample in enumerate(samples):
        sample["raw_data"] = {
            "sucsfbidMthdCd": "낙030002" if index % 2 == 0 else "낙030005",
        }
    return samples


def _good_predictor(worse: bool = False):
    def _predict(session, bid_id: int, model_id: str):
        del session
        parity = bid_id % 2
        if model_id.endswith("_base"):
            error = 2.0 + parity * 0.1
        elif model_id.endswith("_challenger"):
            error = (3.0 + parity * 0.2) if worse else (1.0 + parity * 0.2)
        else:
            error = 1.0 + parity * 0.1
        return {
            "pred": 90.0 + error,
            "model": model_id,
            "low": None,
            "high": None,
            "model_id": model_id,
            "requested_model": model_id,
            "fallback_used": False,
            "missing_provenance": False,
        }

    return _predict


def test_not_applicable_samples_excluded_before_candidate_gate_with_reason_metrics(tmp_path):
    from src.ml.auto_promotion import run_auto_promotion

    env = _make_env(tmp_path)
    samples = _samples(1200) + _spcc_samples_extra(150)
    excluded_ids = {sample["bid_id"] for sample in samples if sample.get("raw_data")}
    good = _good_predictor()

    def _predict(session, bid_id, model_id):
        if bid_id in excluded_ids:
            return None
        return good(session, bid_id, model_id)

    result = run_auto_promotion(
        model_name=MODEL_NAME,
        category_code="Servc",
        registry_dir=env["registry"],
        serving_dir=env["serving"],
        backup_dir=env["backup"],
        audit_log_path=env["audit"],
        session=object(),
        collect_fn=lambda *a, **k: samples,
        predict_fn=_predict,
        asof_fn=lambda *a, **k: {
            "inst_hist_rate": 0.9,
            "inst_sample_cnt": 10,
            "inst_ewm_rate": 0.9,
        },
        reload_fn=lambda serving_root: None,
        code_commit="test-commit",
        min_eval_samples=1000,
        min_industry_samples=100,
        apply=True,
        enabled=True,
    )
    assert result["status"] == "promoted"
    metrics = result["metrics"]
    assert metrics["not_applicable_excluded_count"] == 150
    assert metrics["not_applicable_exclusion_reasons"] == {"PREDICTION_NOT_APPLICABLE": 150}
    assert metrics["api_error_count"] == 0


def _spcc_samples_extra(count: int, start_id: int = 5000) -> list[dict]:
    samples = _samples(count, start_id=start_id)
    for sample in samples:
        sample["raw_data"] = {"sucsfbidMthdCd": "낙030002"}
    return samples


def test_not_applicable_helper_respects_method_reclassification_and_real_error_limit():
    from src.ml import auto_promotion

    helper = getattr(auto_promotion, "_exclude_not_applicable_samples", None)
    assert helper is not None
    samples = [
        {"bid_id": 1, "raw_data": {"sucsfbidMthdCd": "낙030002"}},
        {
            "bid_id": 2,
            "raw_data": {"sucsfbidMthdCd": "낙030002"},
            "method_reclass": "qualification",
        },
        {"bid_id": 3, "raw_data": {"sucsfbidMthdCd": "낙030005"}},
    ]
    kept, excluded, reasons = helper(samples)
    assert [sample["bid_id"] for sample in kept] == [2, 3]
    assert excluded == 1
    assert reasons == {"PREDICTION_NOT_APPLICABLE": 1}


def test_post_promotion_shared_error_at_or_below_one_percent_continues_above_pending(tmp_path):
    from src.ml.auto_promotion import _evaluate_post_promotion

    env = _make_env(tmp_path)
    good = _good_predictor(worse=False)
    samples = _samples(220)
    not_applicable = _samples(15, start_id=9000)
    for sample in not_applicable:
        sample["raw_data"] = {"sucsfbidMthdCd": "낙030002"}
    all_samples = samples + not_applicable

    def _predict_with_fail(fail_ids: set[int]):
        def _predict(session, bid_id, model_id):
            if bid_id in fail_ids:
                return None
            return good(session, bid_id, model_id)

        return _predict

    under_limit = _evaluate_post_promotion(
        all_samples,
        model_name=MODEL_NAME,
        serving_tree=env["serving_slot"],
        backup_tree=env["candidate_dir"],
        category_code="Servc",
        session=object(),
        predict_fn=_predict_with_fail({1, 2}),
        t_threshold=2.0,
        min_samples=200,
    )
    assert under_limit["status"] == "passed"
    assert under_limit["metrics"]["not_applicable_excluded_count"] == 15
    assert under_limit["metrics"]["not_applicable_exclusion_reasons"] == {
        "PREDICTION_NOT_APPLICABLE": 15
    }

    over_limit = _evaluate_post_promotion(
        all_samples,
        model_name=MODEL_NAME,
        serving_tree=env["serving_slot"],
        backup_tree=env["candidate_dir"],
        category_code="Servc",
        session=object(),
        predict_fn=_predict_with_fail({1, 2, 3}),
        t_threshold=2.0,
        min_samples=200,
    )
    assert over_limit["status"] == "pending"
    assert over_limit["reason"] == "post_promotion_shared_error"


def test_floor_rule_shared_for_both_models_in_operating_path(monkeypatch):
    from types import SimpleNamespace

    from src.app.api.v1 import predictions as predictions_module
    from src.ml import auto_promotion
    from src.ml.prediction_api import apply_lowest_bid_floor as shared_floor
    from src.tasks import scheduled_tasks

    assert getattr(scheduled_tasks, "ml_auto_promotion_task", None) is not None
    # 운영 예측 API 는 prediction_api 의 공용 하한율 함수 하나를 그대로 씁니다.
    assert predictions_module.apply_lowest_bid_floor is shared_floor
    source = Path(predictions_module.__file__).read_text(encoding="utf-8")
    assert "from src.ml.prediction_api import apply_lowest_bid_floor" in source
    assert source.count("apply_lowest_bid_floor(") == 1

    captured: list[str] = []

    def _stub_predict_price_api(request, _request, db=None):
        del db
        captured.append(request.selected_model)
        return SimpleNamespace(
            prediction_rate=88.0,
            model_name="stub",
            rate_low=None,
            rate_high=None,
            model_id=request.selected_model,
            requested_model=request.selected_model,
            fallback_used=False,
        )

    monkeypatch.setattr(predictions_module, "predict_price_api", _stub_predict_price_api)
    base = auto_promotion._call_predict_price_api(object(), 1, "ml_auto_promote_base")
    challenger = auto_promotion._call_predict_price_api(object(), 1, "ml_auto_promote_challenger")
    assert captured == ["ml_auto_promote_base", "ml_auto_promote_challenger"]
    assert base is not None
    assert challenger is not None
    assert base["pred"] == 88.0
    assert challenger["pred"] == 88.0


def test_post_promotion_memory_version_mismatch_rolls_back(tmp_path, monkeypatch):
    from src.ml.auto_promotion import run_auto_promotion
    from src.ml.model_registry import ModelRegistry

    env = _make_env(tmp_path)
    calls: list[str] = []

    def _stale_version(cls, model_id):
        calls.append(model_id)
        return {
            "id": model_id,
            "loaded_version": "v_20250101_000000_000",
            "disk_version": "v_20260201_000000_000",
            "status": "mismatch",
        }

    monkeypatch.setattr(ModelRegistry, "get_served_version", classmethod(_stale_version))

    result = run_auto_promotion(
        model_name=MODEL_NAME,
        category_code="Servc",
        registry_dir=env["registry"],
        serving_dir=env["serving"],
        backup_dir=env["backup"],
        audit_log_path=env["audit"],
        session=object(),
        collect_fn=lambda *a, **k: _samples(120),
        predict_fn=_good_predictor(),
        asof_fn=lambda *a, **k: {
            "inst_hist_rate": 0.9,
            "inst_sample_cnt": 10,
            "inst_ewm_rate": 0.9,
        },
        reload_fn=lambda serving_root: None,
        code_commit="test-commit",
        min_eval_samples=100,
        min_industry_samples=30,
        apply=True,
        enabled=True,
    )

    assert result["status"] == "rolled_back"
    assert result["reason"] == "smoke:serving_version_mismatch"
    entries = [
        json.loads(line) for line in env["audit"].read_text(encoding="utf-8").splitlines() if line
    ]
    assert not any(entry.get("result") == "smoke_passed" for entry in entries)
    assert not any(entry.get("action") == "post_promotion_smoke" for entry in entries)
    assert any(entry.get("result") == "rolled_back" for entry in entries)
    assert calls


@pytest.mark.parametrize("broken", ["missing", "stale"])
def test_unreadable_previous_model_does_not_excuse_new_model_failures(
    tmp_path, monkeypatch, broken
):
    from src.ml import auto_promotion
    from src.ml.model_registry import ModelRegistry

    backup = tmp_path / "backup"
    backup.mkdir()
    (backup / "metadata.json").write_text(json.dumps({"version": "v_old"}), encoding="utf-8")
    legacy_id = auto_promotion.ENGINE_NAME + "_legacy"
    available = [] if broken == "missing" else [legacy_id]
    monkeypatch.setattr(ModelRegistry, "load_all_models", classmethod(lambda cls, force=False: 0))
    monkeypatch.setattr(ModelRegistry, "available_models", classmethod(lambda cls: available))
    monkeypatch.setattr(
        ModelRegistry,
        "get_served_version",
        classmethod(lambda cls, model_id: {"loaded_version": "v_other"}),
    )

    excused = auto_promotion._legacy_smoke_failed_bids(
        backup_tree=backup,
        session=object(),
        predictor=lambda session, bid_id, model_id: None,
        bid_ids={1, 2},
    )

    assert excused == set()
