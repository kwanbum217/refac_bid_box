"""운영 환경 예시가 화면·계산 기능과 자동 작업 스위치를 빠뜨리지 않는지 확인합니다."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / ".env.prod.example"
COMPOSE = ROOT / "docker-compose.prod.yml"


def _active_values() -> dict[str, str]:
    lines = EXAMPLE.read_text(encoding="utf-8").splitlines()
    return dict(line.split("=", 1) for line in lines if re.match(r"[A-Z][A-Z0-9_]*=", line))


@pytest.mark.parametrize(
    "key",
    [
        "MANUAL_EVAL_RECLASS_PIN_ENABLED",
        "ML_CORE4_FLOOR_MODEL_ENABLED",
        "COPILOT_CREDITS_ENABLED",
        "COPILOT_RISK_INDUSTRY_CLAUSES_ENABLED",
        "DOCUMENT_EXTRACTION_ENABLED",
        "DOCUMENT_OCR_ENABLED",
    ],
)
def test_screen_feature_switch_is_on_in_production_example(key: str) -> None:
    assert _active_values().get(key) == "true"


def test_every_switch_defaulting_to_off_is_documented_in_example() -> None:
    compose = COMPOSE.read_text(encoding="utf-8")
    example = EXAMPLE.read_text(encoding="utf-8")
    switches = set(re.findall(r"\$\{([A-Z][A-Z0-9_]*_ENABLED):-false\}", compose))
    documented = set(re.findall(r"^(?:# )?([A-Z][A-Z0-9_]*)=", example, re.MULTILINE))

    assert switches
    assert sorted(switches - documented) == []
