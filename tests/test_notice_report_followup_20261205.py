"""공고분석 보고서의 운영 LLM 요약과 웹 한도 초과 안내 시험 (2026-12-05).

운영 LLM 백엔드가 없으면 문장 틀로 안전하게 대체하고, 웹 한도 초과 응답은
JSON 오류가 아니라 이용량 안내 HTML이어야 합니다. PDF 한도 초과 응답과 사용량
원장은 기존 계약을 그대로 유지합니다. SQLite 인메모리 DB만 사용하며 운영
DB·Redis·Docker·Ollama에는 닿지 않습니다.
"""

from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy import func, select


def _allowed_consume(*_args: Any, **_kwargs: Any):
    from src.app.services.copilot.entitlements import ConsumeResult

    return ConsumeResult(
        allowed=True,
        charged=True,
        used=0,
        quota=1,
        reason="quota",
        credit_balance=0,
        credit_required=1,
    )


def _blocked_consume(*_args: Any, **_kwargs: Any):
    from src.app.services.copilot.entitlements import ConsumeResult

    return ConsumeResult(
        allowed=False,
        charged=False,
        used=1,
        quota=1,
        reason="quota_exceeded",
        credit_balance=2,
        credit_required=1,
    )


def test_web_report_uses_operational_llm_backend(
    isolated_db, monkeypatch: pytest.MonkeyPatch
) -> None:
    """운영 백엔드가 고른 후보 문장이 웹 보고서의 3줄 요약에 들어간다."""
    from src.app.api import ui
    from src.app.services.report.report_text import summary_candidates
    from tests.test_copilot_print_20261201 import _seed_interval, _seed_notice
    from tests.test_notice_report_integration_20261205 import (
        _logged_in_client,
        _synthetic_facts,
    )

    class FakeBackend:
        name = "fake"

        def generate(self, *_args: Any, **_kwargs: Any) -> str:
            return "1, 3, 5"

    backend = FakeBackend()
    facts = _synthetic_facts()

    def fake_backend_factory():
        return backend

    fake_backend_factory.cache_clear = lambda: None
    monkeypatch.setattr(ui, "_report_llm_backend", fake_backend_factory)
    monkeypatch.setattr(ui, "build_notice_report_facts", lambda _db, _pk: facts)
    monkeypatch.setattr(ui.entitlements, "preview", _allowed_consume)
    monkeypatch.setattr(ui.entitlements, "consume", _allowed_consume)
    bid = _seed_notice(isolated_db)
    _seed_interval(isolated_db)
    client = _logged_in_client(isolated_db)
    ui._report_llm_backend.cache_clear()

    try:
        summary = ui._report_summary(facts)
        response = client.get(f"/bids/{bid.id}/report")
    finally:
        ui._report_llm_backend.cache_clear()

    candidates = summary_candidates(facts)
    assert summary.source == "llm"
    assert summary.lines == [candidates[0], candidates[2], candidates[4]]
    assert response.status_code == 200
    assert "text/html" in response.headers["content-type"]
    for line in summary.lines:
        assert line in response.text


def test_web_report_falls_back_to_template_without_backend(
    isolated_db, monkeypatch: pytest.MonkeyPatch
) -> None:
    """운영 LLM 백엔드가 없으면 3줄 요약은 문장 틀로 되돌아간다."""
    from src.app.api import ui
    from tests.test_copilot_print_20261201 import _seed_interval, _seed_notice
    from tests.test_notice_report_integration_20261205 import (
        _logged_in_client,
        _synthetic_facts,
    )

    facts = _synthetic_facts()
    monkeypatch.setattr(ui, "build_notice_report_facts", lambda _db, _pk: facts)
    monkeypatch.setattr(ui.entitlements, "preview", _allowed_consume)
    monkeypatch.setattr(ui.entitlements, "consume", _allowed_consume)
    bid = _seed_notice(isolated_db)
    _seed_interval(isolated_db)
    client = _logged_in_client(isolated_db)
    ui._report_llm_backend.cache_clear()

    try:
        summary = ui._report_summary(facts)
        response = client.get(f"/bids/{bid.id}/report")
    finally:
        ui._report_llm_backend.cache_clear()

    assert summary.source == "template"
    assert summary.reason == "backend_unavailable"
    assert response.status_code == 200
    for line in summary.lines:
        assert line in response.text


def test_web_report_never_builds_external_llm_backend(
    isolated_db, monkeypatch: pytest.MonkeyPatch
) -> None:
    """전역 시험 격리가 설정에 따라 실제 LLM 백엔드를 만들지 못하게 한다."""
    from src.app.api import ui
    from src.rag import llm as rag_llm
    from tests.test_copilot_print_20261201 import _seed_notice
    from tests.test_notice_report_integration_20261205 import (
        _logged_in_client,
        _synthetic_facts,
    )

    def fail_build_backend(*_args: Any, **_kwargs: Any):
        raise AssertionError("시험에서 실제 LLM 백엔드를 만들 수 없습니다")

    monkeypatch.setattr(rag_llm, "build_backend", fail_build_backend)
    monkeypatch.setattr(ui, "build_notice_report_facts", lambda _db, _pk: _synthetic_facts())
    monkeypatch.setattr(ui.entitlements, "preview", _allowed_consume)
    monkeypatch.setattr(ui.entitlements, "consume", _allowed_consume)
    bid = _seed_notice(isolated_db)
    client = _logged_in_client(isolated_db)

    response = client.get(f"/bids/{bid.id}/report")

    assert response.status_code == 200
    assert "text/html" in response.headers["content-type"]


def test_web_report_quota_block_returns_guide_without_charge(
    isolated_db, monkeypatch: pytest.MonkeyPatch
) -> None:
    """웹 한도 초과는 403 JSON이 아니라 이용량·크레딧 안내 HTML을 돌려준다."""
    from src.app.api import ui
    from src.app.core.config import settings
    from src.app.models.copilot import BillingCreditLedger
    from tests.test_copilot_print_20261201 import _seed_notice
    from tests.test_notice_report_integration_20261205 import (
        _logged_in_client,
        _synthetic_facts,
    )

    monkeypatch.setattr(settings, "COPILOT_CREDITS_ENABLED", True)
    monkeypatch.setattr(ui, "build_notice_report_facts", lambda _db, _pk: _synthetic_facts())
    monkeypatch.setattr(ui.entitlements, "preview", _blocked_consume)
    bid = _seed_notice(isolated_db)
    client = _logged_in_client(isolated_db)
    before = int(isolated_db.scalar(select(func.count()).select_from(BillingCreditLedger)) or 0)

    response = client.get(f"/bids/{bid.id}/report")

    after = int(isolated_db.scalar(select(func.count()).select_from(BillingCreditLedger)) or 0)
    assert response.status_code == 403
    assert "text/html" in response.headers["content-type"]
    assert "이번 달 심층 리포트 사용량을 모두 사용했습니다" in response.text
    assert "1 / 1" in response.text
    assert "보유 크레딧은 2개" in response.text
    assert "1개가 필요합니다" in response.text
    assert 'href="/accounts/mypage/"' in response.text
    assert after == before


def test_pdf_report_quota_block_keeps_json_response(
    isolated_db, monkeypatch: pytest.MonkeyPatch
) -> None:
    """PDF 한도 초과는 기존 403 JSON 계약을 바꾸지 않는다."""
    from src.app.api import ui
    from tests.test_copilot_print_20261201 import _seed_notice
    from tests.test_notice_report_integration_20261205 import (
        _logged_in_client,
        _synthetic_facts,
    )

    monkeypatch.setattr(ui, "resolve_font_path", lambda _path: "reportlab-font.ttf")
    monkeypatch.setattr(ui, "build_notice_report_facts", lambda _db, _pk: _synthetic_facts())
    monkeypatch.setattr(ui.entitlements, "preview", _blocked_consume)
    bid = _seed_notice(isolated_db)
    client = _logged_in_client(isolated_db)

    response = client.get(f"/bids/{bid.id}/report.pdf")

    assert response.status_code == 403
    assert response.headers["content-type"].startswith("application/json")
    assert "이번 달 심층 리포트 사용량을 모두 사용했습니다" in response.json()["detail"]
