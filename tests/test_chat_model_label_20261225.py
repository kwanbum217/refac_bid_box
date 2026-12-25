"""챗봇 화면의 모델 이름이 실제 설정을 따르는지 확인합니다."""

from types import SimpleNamespace

import pytest

from src.app.api import ui


@pytest.mark.parametrize(
    ("provider", "expected"),
    [
        ("openai_compatible", "api-model-x"),
        ("anthropic", "api-model-x"),
        (" Gemini ", "gemini-x"),
        ("ollama", "Ollama local-x"),
    ],
)
def test_chat_page_shows_configured_model(monkeypatch, provider, expected):
    monkeypatch.setattr(ui.settings, "LLM_PROVIDER", provider)
    monkeypatch.setattr(ui.settings, "LLM_API_MODEL", "api-model-x", raising=False)
    monkeypatch.setattr(ui.settings, "GEMINI_MODEL", "gemini-x")
    monkeypatch.setattr(ui.settings, "OLLAMA_MODEL", "local-x")
    monkeypatch.setattr(ui, "_indexed_announcement_count", lambda _db: 0)
    monkeypatch.setattr(ui, "_result_analysis_prompt", lambda _db, _id: "")
    captured = {}
    monkeypatch.setattr(
        ui, "_render", lambda _req, _tpl, context, *_a, **_k: captured.update(context)
    )
    rows = SimpleNamespace(scalars=lambda: SimpleNamespace(all=list))
    db = SimpleNamespace(execute=lambda _stmt: rows)
    user = SimpleNamespace(id=1, is_staff=True)
    ui.chat_page(SimpleNamespace(), result_id=None, db=db, user=user, bidbox_session=None)
    assert captured["llm_model_label"] == expected
