"""공고분석 보고서 통합(웹 화면·서버 PDF) 시험 (2026-12-05).

데이터(`notice_facts`)·차트(`charts`)·문장(`report_text`) 세 모듈을 묶은 통합
계층을 고정합니다. 합성 계약 dict 로 PDF 조립을 확인하고, 웹 경로는 인라인 SVG
그래프와 3줄 요약을 내보내는지 확인합니다. 비로그인 로그인 유도, 한도 초과 403,
글꼴 미설정 시 PDF 만 404 인지도 함께 봅니다. SQLite 인메모리 DB 만 쓰고
운영 DB·Redis·Docker·Ollama 에 닿지 않습니다. 새 심볼은 시험 함수 안에서
import 하므로 기준 코드에서는 수집 오류가 아니라 단언 실패로 떨어집니다.
"""

from __future__ import annotations

import asyncio
import re
from typing import Any

import pytest
from fastapi.testclient import TestClient

from src.app.core.security import SESSION_COOKIE_NAME, create_session, make_password
from src.app.core.timeutil import utcnow
from src.app.main import app
from src.app.models.accounts import CustomUser
from src.app.services.bid_preferences import save_bid_preferences
from src.app.services.copilot.entitlements import ConsumeResult
from tests.test_copilot_print_20261201 import (
    USER_LICENSE,
    USER_REGION,
    _seed_interval,
    _seed_notice,
)

NOTICE_VALUES = tuple(str(percent) for percent in range(5, 100, 5))


def _quantile_rates() -> list[float]:
    return [round(88.0 + index * 0.4, 2) for index in range(len(NOTICE_VALUES))]


def _synthetic_facts() -> dict[str, Any]:
    rates = _quantile_rates()
    return {
        "schema": "notice_report_facts.v1",
        "generated_at": "2026-12-05T10:00:00+09:00",
        "data_as_of": "2026-12-05T08:30:00+09:00",
        "notice": {
            "bid_id": 1,
            "bid_ntce_no": "R26BK00000001",
            "bid_ntce_ord": "000",
            "bid_ntce_nm": "경비 용역",
            "ntce_instt_nm": "서울특별시교육청",
            "dminstt_nm": "서울특별시교육청",
            "category": "Servc",
            "rows": [
                {"label": "공고명", "value_lines": ["경비 용역"]},
                {"label": "공고번호", "value_lines": ["R26BK00000001-000"]},
                {"label": "기초금액", "value_lines": ["100,000,000원"]},
            ],
        },
        "evaluation": {
            "rule_name": "적격심사",
            "rule_basis": "용역 적격심사 세부기준",
            "pass_score": 95.0,
            "lower_limit_rate_percent": 87.745,
            "rows": [{"label": "적용 규칙", "value_lines": ["적격심사"]}],
            "notes": [],
        },
        "prediction": {
            "model_name": "LightGBM",
            "fallback_used": False,
            "predicted_rate_percent": 91.5,
            "ai_price": 91_500_000,
            "base_amount": 100_000_000,
            "lower_limit_rate_percent": 87.745,
            "lower_limit_price": 87_745_000,
            "diff_amount": 3_755_000,
            "diff_percent_point": 3.755,
            "interval_low_price": 89_000_000,
            "interval_high_price": 94_000_000,
            "formula_text": "기준금액 100,000,000원 x AI 예측 낙찰률 91.5% = 91,500,000원",
        },
        "distribution": {
            "quantile_percentiles": [int(value) for value in NOTICE_VALUES],
            "quantile_rates_percent": rates,
            "band_low_rate_percent": rates[0],
            "band_high_rate_percent": rates[-1],
            "sample_count": 40,
            "scope": "institution",
            "scope_name": "서울특별시교육청",
            "window_days": 365,
        },
        "institution_history": {
            "institution_name": "서울특별시교육청",
            "window_years": 3,
            "points": [
                {"date": "2024-01-05", "rate_percent": 90.5},
                {"date": "2024-07-11", "rate_percent": 91.7},
                {"date": "2025-03-02", "rate_percent": 89.9},
            ],
            "monthly": [
                {"month": "2024-01", "median_rate_percent": 90.5, "count": 2},
                {"month": "2025-03", "median_rate_percent": 89.9, "count": 1},
            ],
            "lower_limit_rate_percent": 87.745,
        },
        "competition": {
            "scope": "institution",
            "scope_name": "서울특별시교육청",
            "participant_counts": [3, 4, 5, 3, 4, 6, 2, 4],
            "participant_summary": {"n": 8, "mean": 3.88, "median": 4.0},
            "sajeong_rates_percent": [99.1, 99.5, 100.2, 98.9, 100.6],
            "sajeong_range": {
                "low_percent": 98.5,
                "high_percent": 100.8,
                "source": "measured",
            },
        },
        "risk": {
            "rule_version": "r1",
            "items": [{"clause_label": "지체상금률", "value_text": "0.15%", "level": "warn"}],
            "risk_findings": [
                {"clause_label": "지체상금률", "value_text": "0.15%", "level": "warn"}
            ],
            "contract_terms": [],
        },
        "missing": {},
    }


def _logged_in_client(db: Any) -> TestClient:
    user = CustomUser(
        username="notice-report-w4",
        password=make_password("pw-w4-1234"),
        email="notice-report-w4@example.com",
        nickname="보고서 검증",
        is_active=True,
        is_staff=False,
        is_superuser=False,
        date_joined=utcnow(),
    )
    db.add(user)
    db.commit()
    save_bid_preferences(db, user.id, [USER_LICENSE], USER_REGION)
    db.commit()
    token = create_session(user.id, user.username)
    return TestClient(app, cookies={SESSION_COOKIE_NAME: token})


def test_pdf_assembler_writes_pdf_without_font() -> None:
    """합성 계약 dict 로 글꼴 없이도 %PDF 로 시작하는 바이트를 만든다."""
    from src.app.services.report.notice_report_pdf import render_notice_report_pdf

    facts = _synthetic_facts()
    pdf_bytes = render_notice_report_pdf(
        facts,
        summary_lines=["첫째 요약", "둘째 요약", "셋째 요약"],
        font_path=None,
        disclaimer="참고 자료입니다.",
    )

    assert pdf_bytes.startswith(b"%PDF-")
    assert b"%%EOF" in pdf_bytes[-2048:]
    assert len(pdf_bytes) > 2_000


def test_report_page_shows_summary_lines_and_inline_svg(
    isolated_db, monkeypatch: pytest.MonkeyPatch
) -> None:
    """웹 보고서는 3줄 요약과 절별 인라인 SVG 그래프를 함께 렌더한다."""
    from src.app.api import ui
    from src.app.services.report.report_text import SummaryResult

    facts = _synthetic_facts()
    facts["missing"] = {"institution_history": "최근 3년 낙찰 결과가 없습니다."}
    monkeypatch.setattr(ui, "build_notice_report_facts", lambda _db, _pk: facts, raising=False)
    monkeypatch.setattr(
        ui,
        "llm_summary",
        lambda _facts, backend=None: SummaryResult(
            lines=["첫째 요약", "둘째 요약", "셋째 요약"], source="template"
        ),
        raising=False,
    )
    bid = _seed_notice(isolated_db)
    _seed_interval(isolated_db)
    client = _logged_in_client(isolated_db)

    response = client.get(f"/bids/{bid.id}/report")

    assert response.status_code == 200
    body = response.text
    assert "text/html" in response.headers["content-type"]
    assert "공고분석 보고서" in body
    assert "3줄 요약" in body
    summary_block = re.search(
        r'<ol class="detail-report-summary">(.*?)</ol>', body, flags=re.DOTALL
    )
    assert summary_block is not None
    assert summary_block.group(1).count("<li>") == 3
    assert "첫째 요약" in body
    assert "둘째 요약" in body
    assert "셋째 요약" in body
    assert "<svg" in body
    assert "낙찰 예상금액 범위" in body
    assert "과거 낙찰 분위 곡선" in body
    assert "발주처 과거 낙찰률 추이" in body
    assert "경쟁 강도·사정률 분포" in body
    assert "독소조항" in body
    assert "지체상금률" in body
    assert "기관 낙찰 이력: 최근 3년 낙찰 결과가 없습니다." in body
    assert "institution_history:" not in body


def test_report_page_redirects_anonymous_to_login(client, isolated_db) -> None:
    """비로그인은 새 보고서에서도 로그인으로 보낸다."""
    bid = _seed_notice(isolated_db)

    response = client.get(f"/bids/{bid.id}/report", follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["location"].startswith("/accounts/login/?next=")
    assert f"/bids/{bid.id}/report" in response.headers["location"]


def test_report_page_returns_403_when_quota_exceeded(
    isolated_db, monkeypatch: pytest.MonkeyPatch
) -> None:
    """한도를 다 쓴 회원은 보고서 본문 대신 403 과 같은 이용량 안내를 받는다."""
    from src.app.api import ui

    def _blocked(*_args: Any, **_kwargs: Any) -> ConsumeResult:
        return ConsumeResult(
            allowed=False,
            charged=False,
            used=1,
            quota=1,
            reason="quota_exceeded",
            credit_balance=0,
            credit_required=1,
        )

    monkeypatch.setattr(ui.entitlements, "preview", _blocked)
    bid = _seed_notice(isolated_db)
    client = _logged_in_client(isolated_db)

    response = client.get(f"/bids/{bid.id}/report")

    assert response.status_code == 403
    assert "text/html" in response.headers["content-type"]
    assert "이번 달 심층 리포트 사용량을 모두 사용했습니다" in response.text
    assert "1 / 1" in response.text
    assert 'href="/accounts/mypage/"' in response.text


def test_report_pdf_only_disabled_without_font(
    isolated_db, monkeypatch: pytest.MonkeyPatch
) -> None:
    """글꼴 설정이 없으면 PDF 만 404 이고 웹 보고서는 그대로 동작한다."""
    from src.app.api import ui
    from src.app.core.config import settings

    facts = _synthetic_facts()
    monkeypatch.setattr(ui, "build_notice_report_facts", lambda _db, _pk: facts, raising=False)
    monkeypatch.setattr(settings, "COPILOT_PDF_FONT_PATH", "")
    bid = _seed_notice(isolated_db)
    client = _logged_in_client(isolated_db)

    page = client.get(f"/bids/{bid.id}/report")
    pdf = client.get(f"/bids/{bid.id}/report.pdf")

    assert page.status_code == 200
    assert pdf.status_code == 404
    assert pdf.json()["detail"] == "PDF 리포트를 사용할 수 없습니다."


def test_legacy_strategy_paths_redirect_to_report(isolated_db) -> None:
    """옛 전략 리포트 두 주소는 새 보고서 주소로 307 만 돌려준다."""
    bid = _seed_notice(isolated_db)
    client = TestClient(app)

    printed = client.get(f"/bids/{bid.id}/strategy/print", follow_redirects=False)
    downloaded = client.get(f"/bids/{bid.id}/strategy/report.pdf", follow_redirects=False)

    assert printed.status_code == 307
    assert printed.headers["location"] == f"/bids/{bid.id}/report"
    assert downloaded.status_code == 307
    assert downloaded.headers["location"] == f"/bids/{bid.id}/report.pdf"


def test_detail_page_links_to_new_report(isolated_db) -> None:
    """공고 상세의 링크는 새 웹 보고서와 PDF 주소를 가리킨다."""
    bid = _seed_notice(isolated_db)
    client = _logged_in_client(isolated_db)

    body = client.get(f"/bids/{bid.id}/").text

    assert f'href="/bids/{bid.id}/report"' in body
    assert f'href="/bids/{bid.id}/report.pdf"' in body
    assert f"/bids/{bid.id}/strategy/print" not in body
    start = body.index('id="strategy"')
    section = body[start : body.index("</section>", start)]
    assert f"/bids/{bid.id}/report" in section
    assert f"/bids/{bid.id}/report.pdf" in section


class _FakeRedis:
    def __init__(self) -> None:
        self.data: dict[str, str] = {}

    def get(self, key: str) -> str | None:
        return self.data.get(key)

    def set(self, key: str, value: str, ex: int | None = None, nx: bool = False) -> bool:
        if nx and key in self.data:
            return False
        self.data[key] = value
        return True

    def delete(self, key: str) -> None:
        self.data.pop(key, None)


def _prepare_report(
    isolated_db, monkeypatch: pytest.MonkeyPatch, *, enqueue, redis: _FakeRedis
) -> Any:
    from src.app.api import ui
    from src.app.services.copilot import collect_trigger as trigger
    from src.app.services.report.report_text import SummaryResult

    facts = _synthetic_facts()
    monkeypatch.setattr(ui, "build_notice_report_facts", lambda _db, _pk: facts)
    monkeypatch.setattr(
        ui,
        "llm_summary",
        lambda _facts, backend=None: SummaryResult(lines=["가", "나", "다"], source="template"),
    )
    monkeypatch.setattr(trigger, "get_collect_redis", lambda: redis)
    monkeypatch.setattr(trigger, "_redis_client", lambda _redis: redis)
    monkeypatch.setattr(trigger, "_enqueue_collect_job", enqueue)
    bid = _seed_notice(isolated_db)
    return bid, _logged_in_client(isolated_db)


def _open_report(isolated_db, monkeypatch: pytest.MonkeyPatch, *, enqueue) -> Any:
    bid, client = _prepare_report(isolated_db, monkeypatch, enqueue=enqueue, redis=_FakeRedis())
    return bid, client.get(f"/bids/{bid.id}/report")


def test_report_page_requests_analysis_for_unanalyzed_notice(
    isolated_db, monkeypatch: pytest.MonkeyPatch
) -> None:
    queued: list[tuple[str, str]] = []

    def _enqueue(number: str, order: str) -> bool:
        queued.append((number, order))
        return True

    bid, response = _open_report(isolated_db, monkeypatch, enqueue=_enqueue)

    assert response.status_code == 200
    assert queued == [(bid.bid_ntce_no, bid.bid_ntce_ord)]


def test_report_page_requests_reanalysis_for_legacy_only_findings(
    isolated_db, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.app.models.attachments import BidAttachmentFile, BidRiskFinding
    from src.app.services.copilot import collect_trigger as trigger

    reanalyzed: list[str] = []

    def _reanalyze(number: str, order: str) -> bool:
        reanalyzed.append(number)
        return True

    def _seed_legacy(db: Any) -> Any:
        bid = seed(db)
        db.add(
            BidAttachmentFile(
                bid_ntce_no=bid.bid_ntce_no,
                bid_ntce_ord=bid.bid_ntce_ord,
                seq=1,
                file_name="a.hwp",
                ext="hwp",
                size=1,
                sha256="0" * 64,
                status="stored",
            )
        )
        db.add(
            BidRiskFinding(
                bid_ntce_no=bid.bid_ntce_no,
                bid_ntce_ord=bid.bid_ntce_ord,
                clause="delay_penalty",
                value="1",
                level="info",
                method="rule",
                rule_version="v0",
            )
        )
        db.commit()
        return bid

    seed = _seed_notice
    monkeypatch.setitem(globals(), "_seed_notice", _seed_legacy)
    monkeypatch.setattr(trigger, "_enqueue_reanalyze_job", _reanalyze)

    bid, response = _open_report(isolated_db, monkeypatch, enqueue=lambda *_: True)

    assert response.status_code == 200
    assert reanalyzed == [bid.bid_ntce_no]


def test_report_page_survives_analysis_request_failure(
    isolated_db, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.app.services.copilot import collect_trigger as trigger

    calls: list[str] = []

    def _broken(*_args: Any, **_kwargs: Any) -> str:
        calls.append("requested")
        raise RuntimeError("queue down")

    monkeypatch.setattr(trigger, "request_collection", _broken)

    _, response = _open_report(isolated_db, monkeypatch, enqueue=lambda *_: True)

    assert calls == ["requested"]
    assert response.status_code == 200
    assert "공고분석 보고서" in response.text


def _prepare_stored_without_findings(
    isolated_db, monkeypatch: pytest.MonkeyPatch, *, redis: _FakeRedis
) -> Any:
    from src.app.models.attachments import BidAttachmentFile
    from src.app.services.copilot import collect_trigger as trigger

    reanalyzed: list[str] = []

    def _reanalyze(number: str, order: str) -> bool:
        reanalyzed.append(number)
        return True

    monkeypatch.setattr(trigger, "_enqueue_reanalyze_job", _reanalyze)
    bid, client = _prepare_report(isolated_db, monkeypatch, enqueue=lambda *_: True, redis=redis)
    isolated_db.add(
        BidAttachmentFile(
            bid_ntce_no=bid.bid_ntce_no,
            bid_ntce_ord=bid.bid_ntce_ord,
            seq=1,
            file_name="a.hwp",
            ext="hwp",
            size=1,
            sha256="0" * 64,
            status="stored",
        )
    )
    isolated_db.commit()
    return bid, client, reanalyzed


def test_report_page_queues_stored_notice_without_findings_only_once(
    isolated_db, monkeypatch: pytest.MonkeyPatch
) -> None:
    bid, client, reanalyzed = _prepare_stored_without_findings(
        isolated_db, monkeypatch, redis=_FakeRedis()
    )

    responses = [client.get(f"/bids/{bid.id}/report") for _ in range(2)]

    assert [response.status_code for response in responses] == [200, 200]
    assert reanalyzed == [bid.bid_ntce_no]


def test_report_page_does_not_requeue_after_empty_reanalysis(
    isolated_db, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sqlalchemy.orm import sessionmaker

    from src.app.services.copilot import collect_trigger as trigger
    from src.tasks import scheduled_tasks

    redis = _FakeRedis()

    class _AsyncRedis:
        async def set(self, key: str, value: str, ex: int | None = None) -> None:
            redis.set(key, value, ex=ex)

        async def delete(self, key: str) -> None:
            redis.delete(key)

    bid, client, reanalyzed = _prepare_stored_without_findings(
        isolated_db, monkeypatch, redis=redis
    )
    monkeypatch.setattr(scheduled_tasks, "SessionLocal", sessionmaker(bind=isolated_db.get_bind()))

    client.get(f"/bids/{bid.id}/report")
    result = asyncio.run(
        scheduled_tasks.analyze_stored_notice(
            {"redis": _AsyncRedis()}, bid.bid_ntce_no, bid.bid_ntce_ord
        )
    )
    response = client.get(f"/bids/{bid.id}/report")

    assert result["findings"] == 0
    assert trigger.failed_key(bid.bid_ntce_no, bid.bid_ntce_ord) in redis.data
    assert response.status_code == 200
    assert reanalyzed == [bid.bid_ntce_no]


def test_report_page_opens_when_redis_fails_for_stored_notice(
    isolated_db, monkeypatch: pytest.MonkeyPatch
) -> None:
    reads: list[str] = []

    class _BrokenRedis(_FakeRedis):
        def get(self, key: str) -> str | None:
            reads.append(key)
            raise ConnectionError("redis down")

    bid, client, reanalyzed = _prepare_stored_without_findings(
        isolated_db, monkeypatch, redis=_BrokenRedis()
    )

    response = client.get(f"/bids/{bid.id}/report")

    assert response.status_code == 200
    assert reads
    assert reanalyzed == []


def _force_paid_deep_report(monkeypatch: pytest.MonkeyPatch) -> None:
    import dataclasses

    from src.app.services.copilot import features

    monkeypatch.setitem(
        features.FEATURES,
        "deep_report",
        dataclasses.replace(features.FEATURES["deep_report"], tier_now=features.TIER_PAID),
    )


@pytest.mark.parametrize("suffix", ["report", "report.pdf"])
@pytest.mark.parametrize("ledger", ["quota", "credit"])
def test_report_keeps_usage_ledger_when_analysis_request_fails(
    isolated_db, monkeypatch: pytest.MonkeyPatch, suffix: str, ledger: str
) -> None:
    from sqlalchemy import func, select
    from sqlalchemy.orm import Session

    from src.app.api import ui
    from src.app.core.config import settings
    from src.app.models.copilot import BillingCreditLedger, CopilotPlan, CopilotUsageLedger
    from src.app.services.copilot import collect_trigger as trigger
    from src.app.services.copilot import credits

    calls: list[str] = []
    rollbacks: list[str] = []

    def _broken(*_args: Any, **_kwargs: Any) -> str:
        calls.append("requested")
        raise RuntimeError("queue down")

    bid, client = _prepare_report(
        isolated_db, monkeypatch, enqueue=lambda *_: True, redis=_FakeRedis()
    )
    _force_paid_deep_report(monkeypatch)
    monkeypatch.setattr(settings, "COPILOT_CREDITS_ENABLED", True)
    monkeypatch.setattr(ui, "resolve_font_path", lambda _path: "font.ttf")
    monkeypatch.setattr(ui, "render_notice_report_pdf", lambda *_a, **_k: b"%PDF-1.4")
    user_id = isolated_db.scalar(select(CustomUser.id))
    if ledger == "quota":
        isolated_db.add(CopilotPlan(code="free", monthly_quota=5))
        isolated_db.commit()
    else:
        credits.grant(
            isolated_db, user_id=user_id, amount=3, idempotency_key="g-1", memo="시험 지급"
        )
    monkeypatch.setattr(trigger, "request_collection", _broken)
    monkeypatch.setattr(isolated_db, "rollback", lambda: rollbacks.append("rollback"))

    response = client.get(f"/bids/{bid.id}/{suffix}")

    assert response.status_code == 200
    assert calls == ["requested"]
    assert rollbacks == []
    with Session(bind=isolated_db.get_bind()) as check:
        if ledger == "quota":
            assert check.scalar(select(func.count()).select_from(CopilotUsageLedger)) == 1
        else:
            spends = select(func.count()).where(BillingCreditLedger.kind == "spend")
            assert check.scalar(spends) == 1
