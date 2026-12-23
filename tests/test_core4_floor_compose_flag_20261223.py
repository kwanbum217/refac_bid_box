"""코어4 하한율 모델 스위치의 compose 전달·환경변수 문서·감사 문서 계약을 검증한다."""

from __future__ import annotations

import re
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
FLAG = "ML_CORE4_FLOOR_MODEL_ENABLED"
AUDIT_DOC = PROJECT_ROOT / "docs" / "ops" / "core4_floor_activation_audit_20261223.md"


def _service_block(text: str, service: str) -> str:
    match = re.search(
        rf"^  {re.escape(service)}:\n(?P<body>.*?)(?=^  [A-Za-z0-9_-]+:\n|\Z)",
        text,
        flags=re.MULTILINE | re.DOTALL,
    )
    assert match is not None, f"{service} 서비스 블록을 찾지 못했습니다"
    return match.group("body")


def test_compose_forwards_switch_to_app_and_worker_with_false_default():
    for filename in ("docker-compose.yml",):
        text = (PROJECT_ROOT / filename).read_text(encoding="utf-8")
        expected = f"{FLAG}=${{{FLAG}:-false}}"
        for service in ("app", "worker"):
            block = _service_block(text, service)
            assert expected in block, f"{filename} {service} 에 {expected} 가 없습니다"


def test_env_example_and_environment_docs_declare_switch():
    env_example = (PROJECT_ROOT / ".env.example").read_text(encoding="utf-8").splitlines()
    stripped = [line.strip() for line in env_example]
    assert f"# {FLAG}=false" in stripped
    assert f"{FLAG}=false" not in stripped

    env_doc = (PROJECT_ROOT / "docs" / "ops" / "environment_variables.md").read_text(
        encoding="utf-8"
    )
    assert FLAG in env_doc


def test_activation_audit_doc_records_callers_and_conclusions():
    assert AUDIT_DOC.is_file(), "코어4 하한율 활성화 감사 문서가 없습니다"
    text = AUDIT_DOC.read_text(encoding="utf-8")
    for token in (
        "predict_price_api",
        "auto_promotion",
        "scheduled_tasks",
        "serving_metrics",
        "list_models_info",
        "available_models",
    ):
        assert token in text, f"감사 문서에 {token} 호출 경로가 기록되지 않았습니다"
    assert "스위치" in text
