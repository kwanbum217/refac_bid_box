"""코어4 하한율 모델 스위치가 켜져도 기존 모델 평가·점검·승격이 오염되지 않는지 검증한다."""

from __future__ import annotations

import json
import threading
from pathlib import Path
from types import SimpleNamespace

import joblib

MODEL_NAME = "servc_institution_v1"
CHAMPION_VERSION = "v_20260101_000000_000"
CHALLENGER_VERSION = "v_20260201_000000_000"
INDUSTRIES = ("dispatch", "security", "sanitation", "job_placement")
APPLICABLE_KEY = "_servc_core4_floor_applicable"
CORE4_MODEL_ID = "servc_core4_floor_v1"


def _model_metadata(version: str, trained_at: str) -> dict:
    return {
        "model_name": MODEL_NAME,
        "version": version,
        "model_type": "servc_institution",
        "features": ["presumed_price"],
        "trained_at": trained_at,
        "time_sorted_split": True,
        "holdout_is_overfit": False,
        "cv_metrics": {"folds": []},
        "metrics": {},
    }


def _write_model_dir(
    path: Path,
    metadata: dict,
    *,
    serving: bool = False,
    promoted_at: str = "2026-01-02T00:00:00",
) -> None:
    from src.ml import promotion

    path.mkdir(parents=True, exist_ok=True)
    joblib.dump({"stub": True}, path / "model.bin")
    if serving:
        payload = promotion.build_serving_metadata(metadata, "Servc")
        payload["promoted_at"] = promoted_at
    else:
        payload = metadata
    (path / "metadata.json").write_text(
        json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8"
    )


def _make_env(tmp_path: Path) -> dict:
    from src.ml.model_integrity import write_manifest

    registry = tmp_path / "registry"
    serving = tmp_path / "serving"
    backup = tmp_path / "backup"
    audit = tmp_path / "promotion_audit.log"
    champion_meta = _model_metadata(CHAMPION_VERSION, "2026-01-01T00:00:00")
    candidate_meta = _model_metadata(CHALLENGER_VERSION, "2026-02-01T00:00:00")
    champion_dir = registry / MODEL_NAME / CHAMPION_VERSION
    candidate_dir = registry / MODEL_NAME / CHALLENGER_VERSION
    _write_model_dir(champion_dir, champion_meta)
    _write_model_dir(candidate_dir, candidate_meta)
    serving_slot = serving / MODEL_NAME
    _write_model_dir(serving_slot, champion_meta, serving=True)
    write_manifest(serving_slot)
    return {
        "registry": registry,
        "serving": serving,
        "backup": backup,
        "audit": audit,
        "candidate_dir": candidate_dir,
    }


def _samples(count: int = 120) -> list[dict]:
    return [
        {
            "bid_id": index + 1,
            "actual_rate": 90.0,
            "opened_at": "2026-03-01T00:00:00",
            "openg_dt": "2026-02-15T00:00:00",
            "institution_name": "테스트기관",
            "industry_keys": (INDUSTRIES[index % 4],),
        }
        for index in range(count)
    ]


def _switch_aware_predictor(*, fallback_on_smoke: bool = False):
    """운영 API 처럼 스위치가 켜지면 기존 모델 요청을 새 모델로 바꿔 응답한다."""

    def _predict(session, bid_id: int, model_id: str):
        from src.ml.floor_excess_model import select_model_for_features

        del session
        actual = select_model_for_features(
            model_id,
            MODEL_NAME,
            {APPLICABLE_KEY: True},
        )
        parity = bid_id % 2
        if model_id.endswith("_base"):
            error = 2.0 + parity * 0.1
        elif model_id.endswith("_challenger"):
            error = 1.0 + parity * 0.2
        else:
            error = 1.0 + parity * 0.1
        fallback_used = bool(fallback_on_smoke and model_id == MODEL_NAME)
        return {
            "pred": 90.0 + error,
            "model": actual,
            "low": None,
            "high": None,
            "model_id": actual,
            "requested_model": actual,
            "fallback_used": fallback_used,
            "missing_provenance": False,
        }

    return _predict


def _run(env: dict, **kwargs):
    from src.ml.auto_promotion import run_auto_promotion

    defaults = {
        "model_name": MODEL_NAME,
        "category_code": "Servc",
        "apply": True,
        "enabled": True,
        "session": object(),
        "registry_dir": env["registry"],
        "serving_dir": env["serving"],
        "backup_dir": env["backup"],
        "audit_log_path": env["audit"],
        "min_eval_samples": 100,
        "min_industry_samples": 30,
        "collect_fn": lambda *args, **kwargs: _samples(),
        "predict_fn": _switch_aware_predictor(),
        "asof_fn": lambda *args, **kwargs: {
            "inst_hist_rate": 0.9,
            "inst_sample_cnt": 10,
            "inst_ewm_rate": 0.9,
        },
        "reload_fn": lambda serving_root: None,
        "code_commit": "test-commit",
    }
    defaults.update(kwargs)
    return run_auto_promotion(**defaults)


def test_suppression_is_scoped_and_restores_after_exception():
    from src.app.core import config as app_config
    from src.ml import floor_excess_model

    previous = app_config.ML_CORE4_FLOOR_MODEL_ENABLED
    app_config.ML_CORE4_FLOOR_MODEL_ENABLED = True
    try:
        features = {APPLICABLE_KEY: True}
        assert (
            floor_excess_model.select_model_for_features(MODEL_NAME, MODEL_NAME, features)
            == CORE4_MODEL_ID
        )
        with floor_excess_model.suppress_core4_floor_selection():
            assert (
                floor_excess_model.select_model_for_features(MODEL_NAME, MODEL_NAME, features)
                == MODEL_NAME
            )

            observed: list[str] = []
            started = threading.Event()

            def _other_thread() -> None:
                started.set()
                observed.append(
                    floor_excess_model.select_model_for_features(MODEL_NAME, MODEL_NAME, features)
                )

            thread = threading.Thread(target=_other_thread)
            thread.start()
            assert started.wait(2.0)
            thread.join(timeout=2.0)
            assert observed == [CORE4_MODEL_ID]

            try:
                with floor_excess_model.suppress_core4_floor_selection():
                    raise RuntimeError("평가 실패")
            except RuntimeError:
                pass
            assert (
                floor_excess_model.select_model_for_features(MODEL_NAME, MODEL_NAME, features)
                == MODEL_NAME
            )
        assert (
            floor_excess_model.select_model_for_features(MODEL_NAME, MODEL_NAME, features)
            == CORE4_MODEL_ID
        )
    finally:
        app_config.ML_CORE4_FLOOR_MODEL_ENABLED = previous


def test_default_predict_path_keeps_existing_model_with_switch_on(monkeypatch):
    from src.app.api.v1 import predictions as predictions_module
    from src.app.core import config as app_config
    from src.ml import auto_promotion, floor_excess_model

    monkeypatch.setattr(app_config, "ML_CORE4_FLOOR_MODEL_ENABLED", True)

    def _fake_api(payload, request, db=None):
        actual = floor_excess_model.select_model_for_features(
            payload.selected_model or MODEL_NAME,
            MODEL_NAME,
            {APPLICABLE_KEY: True},
        )
        return SimpleNamespace(
            prediction_rate=91.0,
            model_name=actual,
            rate_low=89.0,
            rate_high=93.0,
            model_id=actual,
            requested_model=actual,
            fallback_used=False,
        )

    monkeypatch.setattr(predictions_module, "predict_price_api", _fake_api)
    result = auto_promotion._call_predict_price_api(None, 1, MODEL_NAME)
    assert result is not None
    assert result["model_id"] == MODEL_NAME
    assert result["requested_model"] == MODEL_NAME


def test_promotion_with_switch_on_promotes_using_existing_model(tmp_path, monkeypatch):
    from src.app.core import config as app_config
    from src.ml import floor_excess_model

    monkeypatch.setattr(app_config, "ML_CORE4_FLOOR_MODEL_ENABLED", True)
    assert hasattr(floor_excess_model, "suppress_core4_floor_selection")
    env = _make_env(tmp_path)
    result = _run(env)
    assert result["status"] == "promoted", result


def test_real_fallback_still_fails_smoke_with_switch_on(tmp_path, monkeypatch):
    from src.app.core import config as app_config

    monkeypatch.setattr(app_config, "ML_CORE4_FLOOR_MODEL_ENABLED", True)
    env = _make_env(tmp_path)
    result = _run(env, predict_fn=_switch_aware_predictor(fallback_on_smoke=True))
    assert result["status"] == "rolled_back", result
    assert result.get("reason") == "smoke:fallback_used", result
