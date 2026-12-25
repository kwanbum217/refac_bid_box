"""운영 compose 첫 기동에서 드러난 결함의 회귀 시험."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]


def _services() -> dict[str, Any]:
    text = (ROOT / "docker-compose.prod.yml").read_text(encoding="utf-8")
    services: dict[str, Any] = yaml.safe_load(text)["services"]
    return services


@pytest.mark.parametrize("name", ["app", "worker", "backup"])
def test_python_services_receive_production_required_origins(name: str) -> None:
    keys = {entry.split("=", 1)[0] for entry in _services()[name]["environment"]}

    assert "CORS_ALLOWED_ORIGINS" in keys


def test_new_database_uses_the_collation_declared_by_migrations() -> None:
    options = _services()["db"]["command"].split()

    assert "--character-set-server=utf8mb4" in options
    assert "--collation-server=utf8mb4_unicode_ci" in options


def test_db_healthcheck_ignores_the_socket_only_init_server() -> None:
    command = _services()["db"]["healthcheck"]["test"][1]

    assert "-h 127.0.0.1" in command
    assert "localhost" not in command
