"""worker 는 .env 를 읽지 않으므로 알림 주소와 자동화 스위치를 compose 가 넘기는지 검증합니다."""

from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
REQUIRED = {
    "MLOPS_WEBHOOK_URL": "${MLOPS_WEBHOOK_URL:-}",
    "ML_DRIFT_AUTO_RETRAIN_ENABLED": "${ML_DRIFT_AUTO_RETRAIN_ENABLED:-false}",
    "ML_DRIFT_AUTO_RETRAIN_MIN_INTERVAL_DAYS": "${ML_DRIFT_AUTO_RETRAIN_MIN_INTERVAL_DAYS:-3}",
}


@pytest.mark.parametrize("compose_name", ["docker-compose.yml", "docker-compose.prod.yml"])
@pytest.mark.parametrize("key", sorted(REQUIRED))
def test_worker_receives_notification_and_drift_settings(compose_name: str, key: str) -> None:
    compose = yaml.safe_load((ROOT / compose_name).read_text(encoding="utf-8"))
    environment = dict(
        item.split("=", 1) for item in compose["services"]["worker"]["environment"] if "=" in item
    )
    assert environment.get(key) == REQUIRED[key]


@pytest.mark.parametrize("compose_name", ["docker-compose.yml", "docker-compose.prod.yml"])
def test_backup_service_receives_webhook_url_when_present(compose_name: str) -> None:
    compose = yaml.safe_load((ROOT / compose_name).read_text(encoding="utf-8"))
    backup = compose["services"].get("backup")
    if backup is None:
        assert compose_name == "docker-compose.yml"
        return
    environment = dict(item.split("=", 1) for item in backup["environment"] if "=" in item)
    assert environment.get("MLOPS_WEBHOOK_URL") == REQUIRED["MLOPS_WEBHOOK_URL"]
