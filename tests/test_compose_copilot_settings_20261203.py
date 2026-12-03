"""코파일럿 운영 설정이 app·worker 컨테이너에 전달되는지 검증합니다."""

from pathlib import Path

import pytest

COMPOSE_FILE = Path(__file__).resolve().parents[1] / "docker-compose.yml"

EXPECTED = (
    "BIZNO_ENCRYPTION_KEY=${BIZNO_ENCRYPTION_KEY:-}",
    "NTS_BIZ_STATUS_SERVICE_KEY=${NTS_BIZ_STATUS_SERVICE_KEY:-}",
    "CHATBOT_UI_ENABLED=${CHATBOT_UI_ENABLED:-true}",
    "COPILOT_PDF_FONT_PATH=${COPILOT_PDF_FONT_PATH:-}",
)


def _service(name: str, next_name: str) -> str:
    compose = COMPOSE_FILE.read_text(encoding="utf-8")
    return compose.split(f"\n  {name}:\n", maxsplit=1)[1].split(f"\n  {next_name}:\n", maxsplit=1)[
        0
    ]


@pytest.mark.parametrize(("name", "next_name"), [("app", "worker"), ("worker", "frontend")])
def test_copilot_settings_reach_container(name: str, next_name: str) -> None:
    service = _service(name, next_name)
    for line in EXPECTED:
        assert line in service, f"{name} 에 {line} 이 없습니다"


def test_downloaded_fonts_are_not_tracked() -> None:
    gitignore = (COMPOSE_FILE.parent / ".gitignore").read_text(encoding="utf-8")
    assert "data/fonts/" in gitignore.splitlines()
