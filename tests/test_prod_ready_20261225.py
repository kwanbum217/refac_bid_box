"""운영 compose 리눅스 기동·준비 상태·챗봇 배경 작업·cgroup 메모리 가드 회귀 시험."""

from __future__ import annotations

import asyncio
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]

ALLOWED_PROD_ONLY: dict[str, dict[str, str]] = {
    "app": {
        "CHATBOT_BACKGROUND_ENABLED": "운영 기본 비활성 스위치",
        "EMBEDDING_MODEL": "운영 컨테이너에 임베딩 모델명 명시 전달",
        "EMBEDDING_PROVIDER": "운영 컨테이너에 임베딩 제공자 명시 전달",
        "GEMINI_API_KEY": "운영 Gemini 대체 백엔드 키 전달",
        "GEMINI_MODEL": "운영 Gemini 대체 모델명 전달",
        "LLM_API_BASE_URL": "API LLM 공통 접속 변수 전달",
        "LLM_API_KEY": "API LLM 공통 인증 변수 전달",
        "LLM_API_MODEL": "API LLM 공통 모델 변수 전달",
        "LLM_API_TIMEOUT_SECONDS": "API LLM 공통 타임아웃 전달",
        "OTEL_SAMPLING_RATIO": "운영 추적 샘플링 비율",
        "READINESS_REQUIRE_LLM": "운영 준비 상태 LLM 필수 여부",
        "READINESS_REQUIRE_WARMUP": "운영 준비 상태 예열 필수 여부",
        "TRUSTED_PROXY_IPS": "운영 프록시 신뢰 대역",
    },
    "worker": {
        "BACKUP_SCHEDULE_ENABLED": "운영 백업 워커 분리 스위치",
        "CHATBOT_BACKGROUND_ENABLED": "운영 기본 비활성 스위치",
        "EMBEDDING_MODEL": "운영 컨테이너에 임베딩 모델명 명시 전달",
        "EMBEDDING_PROVIDER": "운영 컨테이너에 임베딩 제공자 명시 전달",
        "GEMINI_API_KEY": "운영 Gemini 대체 백엔드 키 전달",
        "GEMINI_MODEL": "운영 Gemini 대체 모델명 전달",
        "LLM_API_BASE_URL": "API LLM 공통 접속 변수 전달",
        "LLM_API_KEY": "API LLM 공통 인증 변수 전달",
        "LLM_API_MODEL": "API LLM 공통 모델 변수 전달",
        "LLM_API_TIMEOUT_SECONDS": "API LLM 공통 타임아웃 전달",
        "OTEL_SAMPLING_RATIO": "운영 추적 샘플링 비율",
        "WORKER_HEARTBEAT_MAX_AGE_SECONDS": "운영 워커 heartbeat 판정 기준",
    },
}

REQUIRED_FORWARDED_KEYS = {
    "BIZNO_ENCRYPTION_KEY",
    "COPILOT_CREDITS_ENABLED",
    "COPILOT_PDF_FONT_PATH",
    "COPILOT_RISK_INDUSTRY_CLAUSES_ENABLED",
    "COPILOT_RISK_INDUSTRY_CLAUSES_VISIBLE",
    "MANUAL_EVAL_RECLASS_PIN_ENABLED",
    "ML_CORE4_FLOOR_MODEL_ENABLED",
    "NTS_BIZ_STATUS_SERVICE_KEY",
    "OTEL_METRIC_EXPORT_INTERVAL_MILLIS",
    "READ_PATH_PRELOAD_ANNOUNCEMENTS",
    "CHATBOT_UI_ENABLED",
    "CHATBOT_BACKGROUND_ENABLED",
    "GEMINI_API_KEY",
    "GEMINI_MODEL",
    "LLM_API_BASE_URL",
    "LLM_API_MODEL",
    "LLM_API_KEY",
    "LLM_API_TIMEOUT_SECONDS",
    "EMBEDDING_PROVIDER",
    "EMBEDDING_MODEL",
}

APP_ONLY_REQUIRED_KEYS = {
    "RATE_LIMIT_EXEMPT_USERNAMES",
}

WORKER_ONLY_REQUIRED_KEYS = {
    "AUTOMATION_SCHEDULE_CATCHUP_COOLDOWN_HOURS",
    "AUTOMATION_SCHEDULE_CATCHUP_THRESHOLD_HOURS",
    "AUTOMATION_STALE_CLEANUP_ENABLED",
    "AUTOMATION_STALE_CLEANUP_GRACE_SECONDS",
    "INTRADAY_SEARCH_INDEX_SYNC_TIMES",
    "ML_WEEKLY_RETRAIN_CATEGORIES",
}


def _compose(path: str) -> dict:
    return yaml.safe_load((ROOT / path).read_text(encoding="utf-8"))


def _env_map(service: dict) -> dict[str, str]:
    raw = service.get("environment", [])
    if isinstance(raw, dict):
        return {str(k): str(v) for k, v in raw.items()}
    out: dict[str, str] = {}
    for entry in raw:
        text = str(entry)
        if "=" in text:
            key, value = text.split("=", 1)
            out[key] = value
        else:
            out[text] = ""
    return out


def test_prod_compose_meilisearch_volume_permissions_are_initialized_for_non_root():
    services = _compose("docker-compose.prod.yml")["services"]
    init_service = services["meilisearch-init"]
    meili = services["meilisearch"]

    assert init_service["user"] == "0:0"
    command = init_service.get("command", [])
    joined = " ".join(command) if isinstance(command, list) else str(command)
    assert "chown" in joined
    assert "1000:1000" in joined
    assert "/meili_data" in joined
    assert any("meilisearch_data:/meili_data" in str(v) for v in init_service["volumes"])

    assert meili["user"] == "1000:1000"
    assert meili["depends_on"]["meilisearch-init"]["condition"] == "service_completed_successfully"


def test_prod_compose_app_worker_use_runtime_target_and_env_memory_limits():
    services = _compose("docker-compose.prod.yml")["services"]
    for name, env_name in (("app", "APP_MEMORY_LIMIT"), ("worker", "WORKER_MEMORY_LIMIT")):
        service = services[name]
        assert service["build"]["target"] == "runtime"
        raw_limit = str(service["deploy"]["resources"]["limits"]["memory"])
        assert raw_limit == f"${{{env_name}:-6G}}"

    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "AS runtime" in dockerfile
    release_workflow = (ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8")
    assert "--target runtime" in release_workflow


def test_prod_compose_env_keys_do_not_silently_drop_dev_settings():
    dev = _compose("docker-compose.yml")["services"]
    prod = _compose("docker-compose.prod.yml")["services"]
    for service_name in ("app", "worker"):
        dev_keys = set(_env_map(dev[service_name]))
        prod_keys = set(_env_map(prod[service_name]))
        assert dev_keys - prod_keys == set(), (
            f"{service_name} 운영 compose 에서 빠진 개발 키: {sorted(dev_keys - prod_keys)}"
        )
        unexpected = prod_keys - dev_keys - set(ALLOWED_PROD_ONLY[service_name])
        assert unexpected == set(), (
            f"{service_name} 운영 전용 허용 목록에 없는 키: {sorted(unexpected)}"
        )


def test_prod_compose_forwards_required_settings_and_chatbot_defaults_off():
    prod = _compose("docker-compose.prod.yml")["services"]
    for service_name in ("app", "worker"):
        env = _env_map(prod[service_name])
        required = REQUIRED_FORWARDED_KEYS | (
            WORKER_ONLY_REQUIRED_KEYS if service_name == "worker" else APP_ONLY_REQUIRED_KEYS
        )
        assert required - set(env) == set(), (
            f"{service_name} 누락 키: {sorted(required - set(env))}"
        )
        assert env["CHATBOT_UI_ENABLED"].endswith(":-false}")
        assert env["CHATBOT_BACKGROUND_ENABLED"].endswith(":-false}")
        assert env["LLM_API_KEY"].endswith(":-}")

    meili_env = _env_map(prod["meilisearch"])
    assert "${MEILI_MASTER_KEY:?" in meili_env["MEILI_MASTER_KEY"]


def test_readiness_warmup_optional_failure_is_degraded_but_predictor_blocks():
    from src.app.api.v1 import health
    from src.app.api.v1.health import WarmupState, _determine_readiness_status
    from src.app.core.config import settings

    checks = {
        "mysql": {"ok": True},
        "redis": {"ok": True},
        "model_registry": {"ok": True},
        "warmup": {"ok": True},
        "llm": {"ok": True},
    }
    original_require_warmup = settings.READINESS_REQUIRE_WARMUP
    original_require_llm = settings.READINESS_REQUIRE_LLM
    try:
        settings.READINESS_REQUIRE_WARMUP = True
        settings.READINESS_REQUIRE_LLM = False

        state = WarmupState()
        state.start()
        state.mark_llm_done(success=True)
        state.mark_vector_done(success=True)
        state.mark_search_done(success=True)
        assert _determine_readiness_status(checks, state.get_summary(), {"ok": True}) == (
            "not_ready",
            True,
        )

        state.mark_predictor_done(success=True)
        state.mark_vector_done(success=False, error="vector warmup failed")
        summary = state.get_summary()
        assert summary["finished"] is True
        assert summary["details"]["vector_search"]["ok"] is False
        status, is_503 = _determine_readiness_status(checks, summary, {"ok": True})
        assert (status, is_503) == ("degraded", False)

        state.mark_predictor_done(success=False, error="predictor failed")
        status, is_503 = _determine_readiness_status(checks, state.get_summary(), {"ok": True})
        assert (status, is_503) == ("not_ready", True)

        # 예열이 오래 끝나지 않으면 남은 작업을 실패로 간주한다.
        timed = WarmupState()
        timed.start()
        timed._started_at -= health.WARMUP_TIMEOUT_SECONDS + 1
        timed.mark_llm_done(success=True)
        timed.mark_predictor_done(success=True)
        timed_summary = timed.get_summary()
        assert timed_summary["finished"] is True
        assert timed_summary["details"]["vector_search"]["ok"] is False
        assert timed_summary["details"]["vector_search"]["error"] == "warmup_timeout"
        status, is_503 = _determine_readiness_status(checks, timed_summary, {"ok": True})
        assert (status, is_503) == ("degraded", False)

        timed.mark_predictor_done(success=False, error="still failed")
        timed2 = WarmupState()
        timed2.start()
        timed2._started_at -= health.WARMUP_TIMEOUT_SECONDS + 1
        timed2.mark_llm_done(success=True)
        timed2.mark_vector_done(success=True)
        timed2.mark_search_done(success=True)
        status, is_503 = _determine_readiness_status(checks, timed2.get_summary(), {"ok": True})
        assert (status, is_503) == ("not_ready", True)
    finally:
        settings.READINESS_REQUIRE_WARMUP = original_require_warmup
        settings.READINESS_REQUIRE_LLM = original_require_llm


def test_config_defaults_keep_dev_behavior_and_define_api_settings():
    from src.app.core.config import Settings

    defaults = Settings.model_fields
    assert defaults["CHATBOT_BACKGROUND_ENABLED"].default is True
    assert defaults["CHATBOT_UI_ENABLED"].default is True
    assert defaults["LLM_API_BASE_URL"].default == ""
    assert defaults["LLM_API_MODEL"].default == ""
    assert defaults["LLM_API_KEY"].default == ""
    assert defaults["LLM_API_TIMEOUT_SECONDS"].default == 120.0

    env_example = (ROOT / ".env.example").read_text(encoding="utf-8")
    for key in (
        "CHATBOT_BACKGROUND_ENABLED",
        "LLM_API_BASE_URL",
        "LLM_API_MODEL",
        "LLM_API_KEY",
        "LLM_API_TIMEOUT_SECONDS",
    ):
        assert f"\n{key}=" in env_example

    env_doc = (ROOT / "docs/ops/environment_variables.md").read_text(encoding="utf-8")
    for key in (
        "CHATBOT_BACKGROUND_ENABLED",
        "LLM_API_BASE_URL",
        "LLM_API_MODEL",
        "LLM_API_KEY",
        "LLM_API_TIMEOUT_SECONDS",
        "APP_MEMORY_LIMIT",
        "WORKER_MEMORY_LIMIT",
    ):
        assert f"`{key}`" in env_doc


def test_chatbot_background_switch_gates_cron_enqueue_nightly_and_vector_warmup(monkeypatch):
    from src.app.core.config import settings

    monkeypatch.setattr(settings, "CHATBOT_BACKGROUND_ENABLED", False, raising=False)

    from src.app.main import _warm_vector_search
    from src.tasks.run_mode_matrix import get_run_mode_steps, should_run_step
    from src.tasks.scheduled_tasks import _enqueue_rag_stats_warm, _run_rag_stats_warm
    from src.tasks.worker import _rag_stats_warm_cron_jobs

    assert _rag_stats_warm_cron_jobs() == []
    assert get_run_mode_steps("nightly_schedule") == (
        "collect",
        "search",
        "predict",
        "inspect",
    )
    assert should_run_step("nightly_schedule", "rag") is False
    assert asyncio.run(_enqueue_rag_stats_warm({})) == {
        "status": "skipped",
        "reason": "chatbot_background_disabled",
    }
    assert asyncio.run(_run_rag_stats_warm()) == {
        "status": "skipped",
        "reason": "chatbot_background_disabled",
    }

    import sys
    import types

    called: list[str] = []
    fake_module = types.ModuleType("src.rag.vector_store")

    def _fake_retrieve(plan):
        called.append("retrieve")
        return []

    fake_module.retrieve_semantic_context = _fake_retrieve  # type: ignore[attr-defined]
    original_vector_store = sys.modules.get("src.rag.vector_store")
    sys.modules["src.rag.vector_store"] = fake_module
    try:
        from src.app.api.v1.health import warmup_state

        warmup_state.start()
        asyncio.run(_warm_vector_search())
        assert called == []
        summary = warmup_state.get_summary()
        assert summary["details"]["vector_search"]["ok"] is True
        assert summary["started"] is True
    finally:
        if original_vector_store is None:
            sys.modules.pop("src.rag.vector_store", None)
        else:
            sys.modules["src.rag.vector_store"] = original_vector_store
        warmup_state.reset()

    monkeypatch.setattr(settings, "CHATBOT_BACKGROUND_ENABLED", True, raising=False)
    assert len(_rag_stats_warm_cron_jobs()) == 1
    assert "rag" in get_run_mode_steps("nightly_schedule")


def test_retrain_memory_guard_respects_cgroup_limit_max_and_missing(tmp_path, monkeypatch):
    from src.app.core.config import settings
    from src.tasks import retrain_task

    meminfo = tmp_path / "meminfo"
    meminfo.write_text(
        "MemTotal: 16777216 kB\n"
        "MemAvailable: 8388608 kB\n"
        "AnonPages: 1024 kB\n"
        "Cached: 2048 kB\n"
        "SwapFree: 0 kB\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(retrain_task, "PROC_MEMINFO_PATH", str(meminfo))
    monkeypatch.setattr(retrain_task, "PROC_SELF_STATUS_PATH", str(tmp_path / "no-status"))
    monkeypatch.setattr(settings, "ML_RETRAIN_MIN_AVAILABLE_MEMORY_MB", 5000)

    max_path = tmp_path / "memory.max"
    current_path = tmp_path / "memory.current"
    monkeypatch.setattr(retrain_task, "CGROUP_MEMORY_MAX_PATH", str(max_path))
    monkeypatch.setattr(retrain_task, "CGROUP_MEMORY_CURRENT_PATH", str(current_path))

    # memory.max 가 max 이면 host MemAvailable 기준을 쓴다.
    max_path.write_text("max\n", encoding="utf-8")
    current_path.write_text(str(2 * 1024**3), encoding="utf-8")
    max_result = retrain_task._assess_retrain_memory()
    assert max_result["available_memory_mb"] == 8192
    assert max_result["should_skip"] is False
    assert max_result["cgroup_memory_limit_mb"] is None

    # 한도와 사용량이 있으면 남은 cgroup 한도가 host 보다 작을 때 그 값을 쓴다.
    max_path.write_text(str(2 * 1024**3), encoding="utf-8")
    current_path.write_text(str(1536 * 1024**2), encoding="utf-8")
    limited = retrain_task._assess_retrain_memory()
    assert limited["available_memory_mb"] == 512
    assert limited["cgroup_memory_limit_mb"] == 2048
    assert limited["cgroup_memory_current_mb"] == 1536
    assert limited["should_skip"] is True
    assert limited["reason"] == retrain_task.MEMORY_REASON_LOW

    # cgroup 파일이 없으면 지금처럼 host MemAvailable 기준을 유지한다.
    max_path.unlink()
    current_path.unlink()
    missing = retrain_task._assess_retrain_memory()
    assert missing["available_memory_mb"] == 8192
    assert missing["should_skip"] is False
    assert missing["cgroup_memory_available_mb"] is None
