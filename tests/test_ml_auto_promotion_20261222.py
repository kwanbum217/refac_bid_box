"""자동 승격 엔진 시험 (2026-12-22).

새 모듈 심볼은 기준 코드에서 수집 오류를 내지 않도록 시험 함수 안에서 import 합니다.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import joblib
import pandas as pd

MODEL_NAME = "servc_institution_v1"
CHAMPION_VERSION = "v_20260101_000000_000"
CHALLENGER_VERSION = "v_20260201_000000_000"
INDUSTRIES = ("dispatch", "security", "sanitation", "job_placement")


def _gate_frame(
    base_errs: list[float],
    chal_errs: list[float],
    industry_keys: list[str] | None = None,
) -> pd.DataFrame:
    size = len(base_errs)
    keys = industry_keys or [INDUSTRIES[index % 4] for index in range(size)]
    return pd.DataFrame(
        {
            "actual": [90.0] * size,
            "base_err": base_errs,
            "chal_err": chal_errs,
            "base_width": [2.0] * size,
            "chal_width": [1.8] * size,
            "base_covered": [True] * size,
            "chal_covered": [True] * size,
            "base_fallback": [False] * size,
            "challenger_fallback": [False] * size,
            "same_actual_model": [False] * size,
            "missing_provenance": [False] * size,
            "industry_keys": [(key,) for key in keys],
        }
    )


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


def _make_env(
    tmp_path: Path,
    *,
    candidate_metadata: dict | None = None,
    serving_trained_at: str = "2026-01-01T00:00:00",
) -> dict:
    from src.ml.model_integrity import write_manifest

    registry = tmp_path / "registry"
    serving = tmp_path / "serving"
    backup = tmp_path / "backup"
    audit = tmp_path / "promotion_audit.log"
    champion_meta = _model_metadata(CHAMPION_VERSION, serving_trained_at)
    candidate_meta = candidate_metadata or _model_metadata(
        CHALLENGER_VERSION, "2026-02-01T00:00:00"
    )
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
        "champion_dir": champion_dir,
        "candidate_dir": candidate_dir,
        "serving_slot": serving_slot,
        "candidate_meta": candidate_meta,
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


def _good_predictor(mode: dict | None = None):
    state = mode if mode is not None else {"worse": False}

    def _predict(session, bid_id: int, model_id: str):
        del session
        parity = bid_id % 2
        if model_id.endswith("_base"):
            error = 2.0 + parity * 0.1
        elif model_id.endswith("_challenger"):
            error = (3.0 + parity * 0.2) if state["worse"] else (1.0 + parity * 0.2)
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


def _snapshot(root: Path) -> dict[str, bytes]:
    return {
        str(path.relative_to(root)): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def _read_audit(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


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
        "predict_fn": _good_predictor(),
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


def test_gate_approves_only_when_all_criteria_pass():
    from src.ml.auto_promotion import (
        MIN_EVAL_SAMPLES,
        MIN_INDUSTRY_SAMPLES,
        PAIRED_T_THRESHOLD,
        evaluate_promotion_gate,
    )

    assert MIN_EVAL_SAMPLES == 1000
    assert MIN_INDUSTRY_SAMPLES == 100
    assert PAIRED_T_THRESHOLD == 2.0

    base = [2.0 if i % 2 == 0 else 2.1 for i in range(120)]
    chal = [1.0 if i % 2 == 0 else 1.2 for i in range(120)]
    result = evaluate_promotion_gate(
        _gate_frame(base, chal),
        min_eval_samples=100,
        min_industry_samples=30,
    )

    assert result["status"] == "approved"
    assert result["reason_codes"] == []
    assert result["metrics"]["valid_pairs"] == 120
    assert result["metrics"]["mae_diff"] < 0
    assert abs(result["metrics"]["mae_t"]) > 2.0
    assert result["metrics"]["industry_counts"] == dict.fromkeys(INDUSTRIES, 30)


def test_gate_rejects_when_not_significantly_better():
    from src.ml.auto_promotion import evaluate_promotion_gate

    base = [1.0 if i % 2 == 0 else 1.1 for i in range(120)]
    chal = [1.0 if i % 2 == 0 else 1.1 for i in range(120)]
    result = evaluate_promotion_gate(
        _gate_frame(base, chal),
        min_eval_samples=100,
        min_industry_samples=30,
    )

    assert result["status"] == "rejected"
    assert "not_significantly_better" in result["reason_codes"]

    worse = evaluate_promotion_gate(
        _gate_frame(base, [1.5 if i % 2 == 0 else 1.6 for i in range(120)]),
        min_eval_samples=100,
        min_industry_samples=30,
    )
    assert worse["status"] == "rejected"
    assert "not_significantly_better" in worse["reason_codes"]


def test_gate_rejects_when_squared_error_significantly_worse():
    from src.ml.auto_promotion import evaluate_promotion_gate

    base = [0.5] * 100 + [5.0] * 15
    chal = [0.1] * 100 + [5.5] * 15
    result = evaluate_promotion_gate(
        _gate_frame(base, chal),
        min_eval_samples=100,
        min_industry_samples=20,
    )

    assert result["status"] == "rejected"
    assert "squared_error_worse" in result["reason_codes"]
    assert "not_significantly_better" not in result["reason_codes"]


def test_gate_rejects_when_an_industry_degrades():
    from src.ml.auto_promotion import evaluate_promotion_gate

    industries = [key for key in INDUSTRIES for _ in range(30)]
    base = []
    chal = []
    for key in INDUSTRIES:
        if key == "dispatch":
            base.extend([1.0, 1.1] * 15)
            chal.extend([1.2, 1.3] * 15)
        else:
            base.extend([2.0, 2.1] * 15)
            chal.extend([1.0, 1.1] * 15)
    result = evaluate_promotion_gate(
        _gate_frame(base, chal, industries),
        min_eval_samples=100,
        min_industry_samples=30,
    )

    assert result["status"] == "rejected"
    assert "industry_degraded:dispatch" in result["reason_codes"]
    assert "not_significantly_better" not in result["reason_codes"]


def test_gate_holds_when_samples_short_or_fail_closed():
    from src.ml.auto_promotion import evaluate_promotion_gate

    base = [2.0 if i % 2 == 0 else 2.1 for i in range(40)]
    chal = [1.0 if i % 2 == 0 else 1.2 for i in range(40)]
    short_all = evaluate_promotion_gate(
        _gate_frame(base, chal),
        min_eval_samples=41,
        min_industry_samples=5,
    )
    assert short_all["status"] == "held"
    assert "insufficient_samples" in short_all["reason_codes"]

    short_industry = evaluate_promotion_gate(
        _gate_frame(base, chal),
        min_eval_samples=40,
        min_industry_samples=41,
    )
    assert short_industry["status"] == "held"
    assert "industry_samples_insufficient:combined" in short_industry["reason_codes"]

    frame = _gate_frame(base, chal)
    frame.loc[0, "challenger_fallback"] = True
    fallback = evaluate_promotion_gate(frame, min_eval_samples=40, min_industry_samples=5)
    assert fallback["status"] == "held"
    assert "fail_closed" in fallback["reason_codes"]

    api_error = evaluate_promotion_gate(
        _gate_frame(base, chal),
        min_eval_samples=40,
        min_industry_samples=5,
        api_error_count=1,
    )
    assert api_error["status"] == "held"
    assert "fail_closed" in api_error["reason_codes"]


def test_cutoff_uses_later_of_both_trained_at_and_collect_filters(tmp_path):
    env = _make_env(tmp_path, serving_trained_at="2026-03-15T00:00:00")
    captured: dict = {}

    def _collect(session, *, since, category_code, limit):
        del session, category_code, limit
        captured["since"] = since
        return []

    result = _run(env, collect_fn=_collect)

    assert result["status"] == "held"
    assert "insufficient_samples" in result["reason_codes"]
    assert captured["since"] == datetime(2026, 3, 15, 9, 0, 0)
    assert not (env["candidate_dir"] / "paired_verdict.json").exists()


def test_engine_promotes_passing_candidate(tmp_path):
    from src.ml import promotion
    from src.ml.auto_promotion import run_auto_promotion
    from src.ml.model_registry import resolve_serving_tree

    env = _make_env(tmp_path)
    captured: dict = {}

    def _collect(session, *, since, category_code, limit):
        del session, category_code, limit
        captured["since"] = since
        return _samples()

    reload_calls: list[Path] = []
    result = run_auto_promotion(
        model_name=MODEL_NAME,
        category_code="Servc",
        apply=True,
        enabled=True,
        session=object(),
        registry_dir=env["registry"],
        serving_dir=env["serving"],
        backup_dir=env["backup"],
        audit_log_path=env["audit"],
        min_eval_samples=100,
        min_industry_samples=30,
        collect_fn=_collect,
        predict_fn=_good_predictor(),
        asof_fn=lambda *a, **k: {
            "inst_hist_rate": 0.9,
            "inst_sample_cnt": 10,
            "inst_ewm_rate": 0.9,
        },
        reload_fn=reload_calls.append,
        code_commit="test-commit",
    )

    assert result["status"] == "promoted"
    assert result["promoted"] is True
    assert captured["since"] == datetime(2026, 2, 1, 9, 0, 0)
    assert reload_calls == [env["serving"]]
    serving_tree = resolve_serving_tree(env["serving"] / MODEL_NAME)
    serving_meta = json.loads((serving_tree / "metadata.json").read_text(encoding="utf-8"))
    assert serving_meta["version"] == CHALLENGER_VERSION
    backup_meta = json.loads(
        (env["backup"] / MODEL_NAME / "metadata.json").read_text(encoding="utf-8")
    )
    assert backup_meta["version"] == CHAMPION_VERSION

    verdict = promotion.read_paired_verdict(MODEL_NAME, CHALLENGER_VERSION, env["registry"])
    assert verdict is not None
    assert verdict["verdict"] == "approved"
    assert verdict["engine"] == "ml_auto_promote"
    assert verdict["champion_version"] == CHAMPION_VERSION
    assert verdict["challenger_version"] == CHALLENGER_VERSION
    assert verdict["champion_checksum"] == promotion.compute_artifact_checksum(env["champion_dir"])
    assert verdict["challenger_checksum"] == promotion.compute_artifact_checksum(
        env["candidate_dir"]
    )
    entries = _read_audit(env["audit"])
    results = [entry["result"] for entry in entries]
    assert "approved" in results
    assert "promoted" in results
    assert "smoke_passed" in results
    assert any(entry.get("action") == "post_promotion_smoke" for entry in entries)


def test_dry_run_changes_no_file(tmp_path):
    env = _make_env(tmp_path)
    before = _snapshot(tmp_path)

    result = _run(env, apply=False, enabled=False, collect_fn=lambda *a, **k: _samples())

    assert result["status"] == "would_promote"
    assert result["writes"] is False
    assert not env["audit"].exists()
    assert not (env["candidate_dir"] / "paired_verdict.json").exists()
    assert _snapshot(tmp_path) == before


def test_apply_requires_enabled_and_cli_refuses_without_enabled(tmp_path, capsys):
    env = _make_env(tmp_path)
    before = _snapshot(tmp_path)
    called = {"collect": 0}

    def _collect(*args, **kwargs):
        called["collect"] += 1
        return _samples()

    result = _run(env, apply=True, enabled=False, collect_fn=_collect)

    assert result["status"] == "disabled"
    assert called["collect"] == 0
    assert _snapshot(tmp_path) == before

    from scripts.ml_auto_promote import main

    code = main(["--apply"])
    assert code == 2
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "disabled"
    assert _snapshot(tmp_path) == before


def test_existing_rejected_verdict_is_preserved_and_blocks(tmp_path):
    env = _make_env(tmp_path)
    verdict_path = env["candidate_dir"] / "paired_verdict.json"
    original = {
        "verdict": "rejected",
        "champion_version": CHAMPION_VERSION,
        "challenger_version": CHALLENGER_VERSION,
        "champion_checksum": "",
        "challenger_checksum": "",
        "sample_hash": "",
        "code_commit": "",
        "decided_at": "2026-02-02",
        "evidence": "수동 기각",
    }
    verdict_path.write_text(json.dumps(original, indent=2, ensure_ascii=False), encoding="utf-8")
    before = verdict_path.read_bytes()

    result = _run(env, collect_fn=lambda *a, **k: _samples())

    assert result["status"] == "rejected"
    assert result["reason_codes"] == ["existing_verdict_not_approved"]
    assert verdict_path.read_bytes() == before
    assert json.loads((env["serving_slot"] / "metadata.json").read_text())["version"] == (
        CHAMPION_VERSION
    )


def test_existing_verdict_checksum_mismatch_blocks_without_overwrite(tmp_path):
    env = _make_env(tmp_path)
    verdict_path = env["candidate_dir"] / "paired_verdict.json"
    stale = {
        "verdict": "approved",
        "champion_version": CHAMPION_VERSION,
        "challenger_version": CHALLENGER_VERSION,
        "champion_checksum": "stale-champion",
        "challenger_checksum": "stale-challenger",
        "sample_hash": "stale",
        "code_commit": "stale",
        "decided_at": "2026-02-02",
        "evidence": "오래된 승인",
    }
    verdict_path.write_text(json.dumps(stale, indent=2, ensure_ascii=False), encoding="utf-8")
    before = verdict_path.read_bytes()

    result = _run(env, collect_fn=lambda *a, **k: _samples())

    assert result["status"] == "held"
    assert "challenger_checksum_mismatch" in result["reason_codes"]
    assert "champion_checksum_mismatch" in result["reason_codes"]
    assert verdict_path.read_bytes() == before
    assert json.loads((env["serving_slot"] / "metadata.json").read_text())["version"] == (
        CHAMPION_VERSION
    )


def test_existing_promotion_criteria_gate_failure_rejects(tmp_path):
    env = _make_env(
        tmp_path,
        candidate_metadata={
            **_model_metadata(CHALLENGER_VERSION, "2026-02-01T00:00:00"),
            "time_sorted_split": False,
        },
    )

    result = _run(env, collect_fn=lambda *a, **k: _samples())

    assert result["status"] == "rejected"
    assert result["reason_codes"] == ["existing_gate_failed"]
    assert any("시계열 분할" in reason for reason in result["reasons"])
    assert (
        json.loads((env["candidate_dir"] / "paired_verdict.json").read_text())["verdict"]
        == "rejected"
    )
    assert json.loads((env["serving_slot"] / "metadata.json").read_text())["version"] == (
        CHAMPION_VERSION
    )


def test_smoke_failure_rolls_back_and_blocks_repeat_promotion(tmp_path):
    env = _make_env(tmp_path)

    def _bad_smoke_predictor(session, bid_id, model_id):
        if model_id == MODEL_NAME:
            return {
                "pred": 125.0,
                "model": model_id,
                "low": None,
                "high": None,
                "model_id": model_id,
                "requested_model": model_id,
                "fallback_used": False,
                "missing_provenance": False,
            }
        return _good_predictor()(session, bid_id, model_id)

    first = _run(env, collect_fn=lambda *a, **k: _samples(), predict_fn=_bad_smoke_predictor)
    assert first["status"] == "rolled_back"
    assert first["reason"] == "smoke:out_of_valid_range"
    assert json.loads((env["serving_slot"] / "metadata.json").read_text())["version"] == (
        CHAMPION_VERSION
    )
    entries = _read_audit(env["audit"])
    assert any(
        entry["result"] == "rolled_back" and entry["version"] == CHALLENGER_VERSION
        for entry in entries
    )

    second = _run(env, collect_fn=lambda *a, **k: _samples(), predict_fn=_bad_smoke_predictor)
    assert second["status"] == "held"
    assert "rolled_back_version_blocked" in second["reason_codes"]
    assert json.loads((env["serving_slot"] / "metadata.json").read_text())["version"] == (
        CHAMPION_VERSION
    )


def test_rollback_failure_is_reported_as_failure_with_alert(tmp_path, monkeypatch):
    from src.ml import promotion

    env = _make_env(tmp_path)

    def _bad_smoke_predictor(session, bid_id, model_id):
        if model_id == MODEL_NAME:
            return {
                "pred": 90.0,
                "model": model_id,
                "low": None,
                "high": None,
                "model_id": model_id,
                "requested_model": model_id,
                "fallback_used": True,
                "missing_provenance": False,
            }
        return _good_predictor()(session, bid_id, model_id)

    def _fail_rollback(*args, **kwargs):
        raise promotion.RollbackUnavailable("백업 없음")

    monkeypatch.setattr("src.ml.promotion.rollback", _fail_rollback)

    result = _run(env, collect_fn=lambda *a, **k: _samples(), predict_fn=_bad_smoke_predictor)

    assert result["status"] == "rollback_failed"
    assert result["alert"]["needs_attention"] is True
    assert "백업 없음" in result["alert"]["error"]
    entries = _read_audit(env["audit"])
    assert any(entry["result"] == "rollback_failed" for entry in entries)


def test_post_promotion_degradation_rolls_back_and_blocks_repeat(tmp_path):
    env = _make_env(tmp_path)
    stage = {"worse": False}
    predictor = _good_predictor(stage)

    first = _run(env, collect_fn=lambda *a, **k: _samples(), predict_fn=predictor)
    assert first["status"] == "promoted"

    stage["worse"] = True
    second = _run(env, collect_fn=lambda *a, **k: _samples(220), predict_fn=predictor)
    assert second["status"] == "rolled_back"
    assert second["reason"] == "post_promotion_degraded"
    assert json.loads((env["serving_slot"] / "metadata.json").read_text())["version"] == (
        CHAMPION_VERSION
    )

    third = _run(env, collect_fn=lambda *a, **k: [], predict_fn=predictor)
    assert third["status"] == "held"
    assert "rolled_back_version_blocked" in third["reason_codes"]
    assert json.loads((env["serving_slot"] / "metadata.json").read_text())["version"] == (
        CHAMPION_VERSION
    )


def test_collect_reuses_industry_license_match_and_maps_keys():
    from src.ml.auto_promotion import collect_recent_won_bids

    class _Result:
        def all(self):
            return [
                (
                    7,
                    90.5,
                    datetime(2026, 3, 1, 10, 0, 0),
                    datetime(2026, 3, 2, 10, 0, 0),
                    "테스트기관",
                    True,
                    False,
                    True,
                    False,
                )
            ]

    class _Session:
        def __init__(self):
            self.statement = None

        def execute(self, statement):
            self.statement = statement
            return _Result()

    session = _Session()
    rows = collect_recent_won_bids(
        session,
        since=datetime(2026, 2, 1, 9, 0, 0),
        category_code="Servc",
        limit=250,
    )

    assert len(rows) == 1
    assert rows[0]["bid_id"] == 7
    assert rows[0]["actual_rate"] == 90.5
    assert rows[0]["openg_dt"] == "2026-03-02T10:00:00"
    assert rows[0]["institution_name"] == "테스트기관"
    assert rows[0]["industry_keys"] == ("dispatch", "sanitation")
    sql = str(session.statement)
    assert "EXISTS" in sql
    assert "bid_results.rl_openg_dt >" in sql


def test_asof_history_excludes_same_time_and_future_results():
    from sqlalchemy import create_engine, text

    from scripts.eval_servc_asof import asof_history

    engine = create_engine("sqlite://")
    reference = datetime(2026, 2, 1, 0, 0, 0)
    with engine.begin() as conn:
        conn.execute(
            text(
                "CREATE TABLE bid_results ("
                "dminstt_nm TEXT, category TEXT, rl_openg_dt DATETIME, "
                "sucsf_bid_rate FLOAT)"
            )
        )
        for index in range(40):
            conn.execute(
                text("INSERT INTO bid_results VALUES (:inst, 'Servc', :opened, 80.0)"),
                {"inst": "기관A", "opened": datetime(2026, 1, 1 + index % 20, 9, 0, 0)},
            )
        for opened, rate in (
            (reference, 100.0),
            (datetime(2026, 2, 1, 0, 0, 1), 100.0),
            (datetime(2026, 2, 2, 0, 0, 0), 100.0),
            (datetime(2026, 3, 1, 0, 0, 0), 100.0),
        ):
            conn.execute(
                text("INSERT INTO bid_results VALUES (:inst, 'Servc', :opened, :rate)"),
                {"inst": "기관A", "opened": opened, "rate": rate},
            )
        result = asof_history(conn, "기관A", reference)

    assert result is not None
    assert result["inst_sample_cnt"] == 40.0
    assert abs(result["inst_hist_rate"] - 0.8) < 1e-9


def test_predict_override_is_injected_before_feature_build(monkeypatch):
    from src.app.api.v1 import predictions as predictions_module
    from src.ml import auto_promotion as ap

    captured: dict = {}
    original_build = predictions_module.build_feature_dict

    def _fake_predict_price_api(payload, request, db=None):
        del request, db
        features = predictions_module.build_feature_dict(
            {"dminstt_nm": "기관A", "openg_dt": datetime(2026, 2, 1)}, object()
        )
        captured["features"] = features

        class _Response:
            prediction_rate = 95.0
            model_name = "served"
            rate_low = None
            rate_high = None
            model_id = payload.selected_model
            requested_model = payload.selected_model
            fallback_used = False

        return _Response()

    def _fake_build(request_data, session=None):
        del session
        captured["input"] = request_data
        return {
            "inst_hist_rate": float(request_data["inst_hist_rate"]),
            "inst_sample_cnt": float(request_data["inst_sample_cnt"]),
            "inst_ewm_rate": float(request_data["inst_ewm_rate"]),
        }

    monkeypatch.setattr(predictions_module, "predict_price_api", _fake_predict_price_api)
    monkeypatch.setattr(predictions_module, "build_feature_dict", _fake_build)

    result = ap._predict_with_feature_overrides(
        object(),
        1,
        "candidate",
        {"inst_hist_rate": 0.81, "inst_sample_cnt": 12.0, "inst_ewm_rate": 0.77},
    )

    assert result is not None
    assert result["pred"] == 95.0
    assert captured["input"]["inst_hist_rate"] == 0.81
    assert captured["input"]["inst_sample_cnt"] == 12.0
    assert captured["input"]["inst_ewm_rate"] == 0.77
    assert captured["features"]["inst_ewm_rate"] == 0.77
    assert predictions_module.build_feature_dict is _fake_build
    assert original_build is not _fake_build


def test_asof_exclusion_ratio_high_holds_without_promotion(tmp_path):
    env = _make_env(tmp_path)

    def _mostly_missing(session, *, institution_name, reference, category_code):
        del session, institution_name, reference, category_code
        return None

    result = _run(
        env,
        collect_fn=lambda *a, **k: _samples(),
        asof_fn=_mostly_missing,
    )

    assert result["status"] == "held"
    assert result["reason_codes"] == ["asof_exclusion_ratio_high"]
    assert result["metrics"]["asof_excluded_count"] == 120
    assert result["metrics"]["asof_exclusion_ratio"] == 1.0
    assert not (env["candidate_dir"] / "paired_verdict.json").exists()
    assert json.loads((env["serving_slot"] / "metadata.json").read_text())["version"] == (
        CHAMPION_VERSION
    )


def test_missing_reference_is_excluded_not_silently_filled():
    from src.ml.auto_promotion import resolve_asof_overrides

    samples = _samples(10)
    samples[0] = {**samples[0], "openg_dt": None, "reference_date": None}
    samples[1] = {**samples[1], "institution_name": ""}

    overrides, excluded, reasons = resolve_asof_overrides(
        object(),
        samples,
        category_code="Servc",
        asof_fn=lambda *a, **k: {
            "inst_hist_rate": 0.9,
            "inst_sample_cnt": 3,
            "inst_ewm_rate": 0.9,
        },
    )

    assert len(overrides) == 8
    assert len(excluded) == 2
    assert reasons["missing_reference_date"] == 1
    assert reasons["missing_institution"] == 1


def test_small_asof_exclusion_is_recorded_and_continues(tmp_path):
    env = _make_env(tmp_path)
    state = {"first": True}

    def _asof_with_one_missing(session, *, institution_name, reference, category_code):
        del session, institution_name, reference, category_code
        if state["first"]:
            state["first"] = False
            return None
        return {"inst_hist_rate": 0.9, "inst_sample_cnt": 10, "inst_ewm_rate": 0.9}

    result = _run(
        env,
        min_industry_samples=25,
        collect_fn=lambda *a, **k: _samples(),
        asof_fn=_asof_with_one_missing,
    )

    assert result["status"] == "promoted"
    verdict = json.loads((env["candidate_dir"] / "paired_verdict.json").read_text(encoding="utf-8"))
    judgment = verdict["judgment"]
    assert judgment["asof_excluded_count"] == 1
    assert judgment["included_samples"] == 119
    assert judgment["primary"]["valid_pairs"] == 119
    assert "secondary" in judgment


def test_secondary_operating_path_significantly_worse_blocks_promotion(tmp_path):
    from src.ml import auto_promotion as ap

    env = _make_env(tmp_path)

    def _predictor(session, bid_id, model_id):
        del session
        parity = bid_id % 2
        if model_id == MODEL_NAME:
            error = 1.0 + parity * 0.1
        elif model_id.endswith("_base"):
            error = 2.0 + parity * 0.1
        elif model_id.endswith("_challenger"):
            if ap.active_asof_overrides() is not None:
                error = 1.0 + parity * 0.2
            else:
                error = 3.0 + parity * 0.2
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

    result = _run(
        env,
        collect_fn=lambda *a, **k: _samples(),
        predict_fn=_predictor,
    )

    assert result["status"] == "rejected"
    assert "secondary_operating_path_worse" in result["reason_codes"]
    verdict = json.loads((env["candidate_dir"] / "paired_verdict.json").read_text(encoding="utf-8"))
    assert verdict["verdict"] == "rejected"
    assert verdict["judgment"]["primary"]["mae_diff"] < 0
    assert verdict["judgment"]["secondary"]["significantly_worse"] is True
    assert json.loads((env["serving_slot"] / "metadata.json").read_text())["version"] == (
        CHAMPION_VERSION
    )


def test_gate_allows_zero_samples_in_one_core_industry():
    from src.ml.auto_promotion import INDUSTRY_KEYS, evaluate_promotion_gate

    keys = [INDUSTRY_KEYS[index % 3] for index in range(90)]  # 유료직업소개 0건
    base = [2.0 if index % 2 == 0 else 2.1 for index in range(90)]
    chal = [1.0 if index % 2 == 0 else 1.2 for index in range(90)]
    result = evaluate_promotion_gate(
        _gate_frame(base, chal, keys),
        min_eval_samples=40,
        min_industry_samples=30,
    )
    assert result["status"] == "approved"
    assert result["metrics"]["industry_counts"]["job_placement"] == 0
    assert result["metrics"]["industries"]["job_placement"]["used_for_decision"] is False


def test_gate_rejects_when_combined_four_industries_degrade():
    from src.ml.auto_promotion import evaluate_promotion_gate

    base = [2.0] * 240
    chal = [2.1] * 240
    keys = [INDUSTRIES[index % 4] for index in range(240)]
    result = evaluate_promotion_gate(
        _gate_frame(base, chal, keys),
        min_eval_samples=200,
        min_industry_samples=100,
    )
    assert result["status"] == "rejected"
    assert "industry_degraded:combined" in result["reason_codes"]


def test_retraining_evaluates_previous_candidate_with_enough_unlearned_samples(tmp_path):
    from src.ml.model_integrity import write_manifest

    env = _make_env(tmp_path)
    newest_version = "v_20260301_000000"
    newest_dir = env["registry"] / MODEL_NAME / newest_version
    _write_model_dir(newest_dir, _model_metadata(newest_version, "2026-03-01T00:00:00"))
    write_manifest(newest_dir)
    captured: list[datetime] = []

    def _collect(session, *, since, category_code, limit):
        del session, category_code, limit
        captured.append(since)
        if since >= datetime(2026, 3, 1):
            return []
        return _samples()

    result = _run(env, apply=False, collect_fn=_collect)

    assert result["status"] == "would_promote"
    assert result["candidate_version"] == CHALLENGER_VERSION
    assert any(
        item["version"] == newest_version and item["reason"] == "insufficient_unlearned_samples"
        for item in result["skipped_candidates"]
    )
    assert not (newest_dir / "paired_verdict.json").exists()


def test_post_promotion_two_samples_does_not_rollback(tmp_path):
    env = _make_env(tmp_path)
    stage = {"worse": False}
    predictor = _good_predictor(stage)
    first = _run(env, collect_fn=lambda *a, **k: _samples(120), predict_fn=predictor)
    assert first["status"] == "promoted"

    stage["worse"] = True
    second = _run(env, collect_fn=lambda *a, **k: _samples(2), predict_fn=predictor)
    assert second["status"] == "pending"
    from src.ml.promotion import resolve_serving_tree

    served = resolve_serving_tree(env["serving_slot"]) / "metadata.json"
    assert json.loads(served.read_text())["version"] == CHALLENGER_VERSION


def test_post_promotion_shared_error_does_not_rollback(tmp_path):
    env = _make_env(tmp_path)
    stage = {"worse": False, "fail_ids": set()}
    base_predictor = _good_predictor(stage)

    def _predictor(session, bid_id, model_id):
        if bid_id in stage["fail_ids"]:
            return None
        return base_predictor(session, bid_id, model_id)

    first = _run(env, collect_fn=lambda *a, **k: _samples(220), predict_fn=_predictor)
    assert first["status"] == "promoted"

    stage["worse"] = True
    stage["fail_ids"] = {1}
    second = _run(env, collect_fn=lambda *a, **k: _samples(220), predict_fn=_predictor)
    assert second["status"] == "pending"
    assert "post_promotion_shared_error" in second["reason_codes"]
    from src.ml.promotion import resolve_serving_tree

    served = resolve_serving_tree(env["serving_slot"]) / "metadata.json"
    assert json.loads(served.read_text())["version"] == CHALLENGER_VERSION


def test_collect_caps_all_servc_keeping_core_industries_and_fixed_seed():
    from src.ml.auto_promotion import collect_recent_won_bids

    rows = [
        (
            index,
            90.0,
            datetime(2026, 3, 1, 10, 0, 0),
            datetime(2026, 3, 2, 10, 0, 0),
            "기관",
            index <= 2,
            False,
            False,
            False,
        )
        for index in range(1, 11)
    ]

    class _Result:
        def all(self):
            return rows

    class _Session:
        def __init__(self):
            self.statement = None

        def execute(self, statement):
            self.statement = statement
            return _Result()

    first_session = _Session()
    first = collect_recent_won_bids(
        first_session,
        since=datetime(2026, 2, 1, 0, 0, 0),
        category_code="Servc",
        limit=5,
    )
    second = collect_recent_won_bids(
        _Session(),
        since=datetime(2026, 2, 1, 0, 0, 0),
        category_code="Servc",
        limit=5,
    )
    core_ids = {1, 2}
    assert len(first) == 5
    assert core_ids.issubset({row["bid_id"] for row in first})
    assert [row["bid_id"] for row in first] == [row["bid_id"] for row in second]
    assert " limit " not in str(first_session.statement).lower()


def test_legacy_compare_scripts_import_reexported_evaluate_scope():
    import importlib

    price_basis = importlib.import_module("scripts.compare_servc_price_basis_paired")
    inst_fallback = importlib.import_module("scripts.compare_servc_inst_fallback_paired")
    assert callable(price_basis._evaluate_scope)
    assert callable(inst_fallback._evaluate_scope)

    from scripts.compare_servc_models_paired import __all__, _evaluate_scope

    assert "_evaluate_scope" in __all__
    assert callable(_evaluate_scope)


def test_gate_judges_when_exclusions_are_within_one_percent():
    from src.ml.auto_promotion import evaluate_promotion_gate

    base = [2.0 if index % 2 == 0 else 2.1 for index in range(1000)]
    chal = [1.0 if index % 2 == 0 else 1.2 for index in range(1000)]
    frame = _gate_frame(base, chal)
    frame.loc[0, "challenger_fallback"] = True
    result = evaluate_promotion_gate(
        frame,
        min_eval_samples=40,
        min_industry_samples=30,
        api_error_count=1,
        requested_pairs=1001,
    )
    assert result["status"] == "approved"
    assert result["metrics"]["excluded_count"] == 2
    assert result["metrics"]["exclusion_ratio"] < 0.01


def test_smoke_ignores_failure_also_seen_on_old_model(tmp_path, monkeypatch):
    from src.ml import auto_promotion
    from src.ml.model_registry import ModelRegistry

    # 가짜 가중치라 실제로 읽히지 않으므로 직전 모델이 정상으로 읽힌 상태를 만듭니다.
    monkeypatch.setattr(
        ModelRegistry,
        "available_models",
        classmethod(lambda cls: [auto_promotion.ENGINE_NAME + "_legacy"]),
    )
    env = _make_env(tmp_path)

    def _predictor(session, bid_id, model_id):
        if bid_id == 1 and not (model_id.endswith("_base") or model_id.endswith("_challenger")):
            return {
                "pred": 125.0,
                "model": model_id,
                "low": None,
                "high": None,
                "model_id": model_id,
                "requested_model": model_id,
                "fallback_used": False,
                "missing_provenance": False,
            }
        return _good_predictor()(session, bid_id, model_id)

    result = _run(
        env,
        collect_fn=lambda *a, **k: _samples(),
        predict_fn=_predictor,
    )
    assert result["status"] == "promoted"
    assert any(item.get("ignored_legacy_failure") for item in result["smoke_results"])


def test_post_promotion_challenger_only_failures_rollback(tmp_path):
    env = _make_env(tmp_path)
    stage = {"worse": False, "fail_challenger_ids": set()}
    base_predictor = _good_predictor(stage)

    def _predictor(session, bid_id, model_id):
        if not model_id.endswith("_base") and bid_id in stage["fail_challenger_ids"]:
            return None
        return base_predictor(session, bid_id, model_id)

    first = _run(env, collect_fn=lambda *a, **k: _samples(220), predict_fn=_predictor)
    assert first["status"] == "promoted"

    stage["worse"] = True
    stage["fail_challenger_ids"] = set(range(1, 6))
    second = _run(env, collect_fn=lambda *a, **k: _samples(220), predict_fn=_predictor)
    assert second["status"] == "rolled_back"
    assert second["reason"] == "post_promotion_challenger_error_rate"
