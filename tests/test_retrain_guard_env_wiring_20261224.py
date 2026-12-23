"""재학습 시작 전 메모리·신선도 기준의 compose worker 전달과 문서 계약을 검증한다."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
COMPOSE_FILES = ("docker-compose.yml", "docker-compose.prod.yml")
KEYS = (
    "ML_RETRAIN_MIN_AVAILABLE_MEMORY_MB",
    "ML_RETRAIN_FRESHNESS_MAX_AGE_DAYS",
)


def _worker_environment(compose_name: str) -> dict[str, str]:
    compose = yaml.safe_load((ROOT / compose_name).read_text(encoding="utf-8"))
    entries = compose["services"]["worker"]["environment"]
    return dict(item.split("=", 1) for item in entries if "=" in item)


def _compose_default(expression: str, key: str) -> str:
    match = re.fullmatch(r"\$\{" + re.escape(key) + r":-([^}]*)\}", expression)
    assert match is not None, f"{key} 전달식이 기본값을 가진 형태가 아닙니다: {expression}"
    return match.group(1)


def _resolve_compose_default(expression: str, key: str, env_value: str | None) -> str:
    """Compose 의 :- 문법처럼 미지정과 빈 값을 모두 기본값으로 바꿉니다."""
    default = _compose_default(expression, key)
    if env_value is None or env_value == "":
        return default
    return env_value


@pytest.mark.parametrize("compose_name", COMPOSE_FILES)
@pytest.mark.parametrize("key", KEYS)
def test_worker_receives_retrain_guard_settings(compose_name: str, key: str) -> None:
    environment = _worker_environment(compose_name)
    expression = environment.get(key)
    assert expression is not None, f"{compose_name} worker 에 {key} 전달이 없습니다"
    assert _compose_default(expression, key) != ""


@pytest.mark.parametrize("compose_name", COMPOSE_FILES)
@pytest.mark.parametrize("key", KEYS)
def test_worker_compose_default_matches_settings_default(compose_name: str, key: str) -> None:
    from src.app.core.config import Settings

    expression = _worker_environment(compose_name).get(key)
    assert expression is not None, f"{compose_name} worker 에 {key} 전달이 없습니다"
    compose_default = int(_compose_default(expression, key))
    code_default = Settings.model_fields[key].default
    assert compose_default == code_default, (
        f"{compose_name} worker 의 {key} 기본값 {compose_default} 이 "
        f"Settings 기본값 {code_default} 과 다릅니다"
    )


@pytest.mark.parametrize("compose_name", COMPOSE_FILES)
@pytest.mark.parametrize("key", KEYS)
def test_worker_setting_resolves_for_provided_empty_and_unset_values(
    compose_name: str, key: str
) -> None:
    from src.app.core.config import Settings

    expression = _worker_environment(compose_name).get(key)
    assert expression is not None, f"{compose_name} worker 에 {key} 전달이 없습니다"
    default = str(Settings.model_fields[key].default)

    unset = _resolve_compose_default(expression, key, None)
    empty = _resolve_compose_default(expression, key, "")
    provided = _resolve_compose_default(expression, key, "1234")

    assert unset == default
    assert empty == default
    assert provided == "1234"

    for resolved, expected in ((unset, int(default)), (empty, int(default)), (provided, 1234)):
        settings = Settings(
            _env_file=None,
            SECRET_KEY="x" * 32,
            **{key: resolved},
        )
        assert getattr(settings, key) == expected


def test_operations_doc_explains_recreating_only_worker() -> None:
    doc = (ROOT / "docs" / "ops" / "weekly_retrain_verification.md").read_text(encoding="utf-8")
    env_doc = (ROOT / "docs" / "ops" / "environment_variables.md").read_text(encoding="utf-8")
    for key in KEYS:
        assert key in doc
        assert key in env_doc
    assert "worker" in doc
    assert "--no-deps" in doc
    assert "--force-recreate" in doc
    assert "docker-compose.prod.yml" in doc
