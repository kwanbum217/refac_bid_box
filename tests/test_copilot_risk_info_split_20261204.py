"""02 카드 독소조항·계약 조건 정보 분리 시험 (2026-12-04).

값 정보 4종(지체상금률·하자담보책임기간·용역·계약기간·실적 제한)은 화면의
'계약 조건 정보' 구역으로만 보이고, 독소조항 건수·고위험 칩·요약에는 나머지
6종만 센다. 저장값·스캐너는 바꾸지 않으므로 SQLite 인메모리 DB 에 결과 행을
직접 넣어 표시·집계 경로만 검증한다.
"""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient

from src.app.core.security import SESSION_COOKIE_NAME, create_session, make_password
from src.app.core.timeutil import utcnow
from src.app.main import app
from src.app.models.accounts import CustomUser
from src.app.models.attachments import BidRiskFinding
from src.app.models.bids import BidAnnouncement
from src.app.services.bid_preferences import save_bid_preferences
from src.app.services.copilot.risk_scan import RULE_VERSION as CURRENT_RISK_VERSION

CATEGORY = "Servc"
INSTITUTION = "서울특별시교육청"
DELAY_TEXT = "지체상금률은 지체일수 1일당 1.5/1000로 한다."
STAFF_TEXT = "계약상대자는 요청 시 즉시 인력 교체에 응하여야 한다."


@pytest.fixture
def api_client(isolated_db):
    user = CustomUser(
        username="copilot-risk-info",
        password=make_password("pw-risk-info-1234"),
        email="copilot-risk-info@example.com",
        nickname="독소조항 분리",
        is_active=True,
        is_staff=False,
        is_superuser=False,
        date_joined=utcnow(),
    )
    isolated_db.add(user)
    isolated_db.commit()
    save_bid_preferences(isolated_db, user.id, ["1164"], "seoul")
    isolated_db.commit()
    token = create_session(user.id, user.username)
    return TestClient(app, cookies={SESSION_COOKIE_NAME: token})


def _seed_notice(db: Any, no: str) -> BidAnnouncement:
    now = utcnow()
    row = BidAnnouncement(
        bid_ntce_no=no,
        bid_ntce_ord="000",
        bid_ntce_nm="청사 경비 용역",
        dminstt_nm=INSTITUTION,
        category=CATEGORY,
        base_amount=100_000_000,
        presmpt_prce=100_000_000,
        bid_ntce_dt=now - timedelta(days=5),
        bid_clse_dt=now + timedelta(days=7),
        collected_at=now,
        raw_data={},
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def _seed_finding(
    db: Any,
    no: str,
    clause: str,
    level: str,
    *,
    value: str = "",
    unit: str | None = None,
    baseline: str | None = None,
    quote: str = "",
) -> None:
    db.add(
        BidRiskFinding(
            bid_ntce_no=no,
            bid_ntce_ord="000",
            clause=clause,
            value=value,
            unit=unit,
            baseline=baseline,
            level=level,
            file_id=None,
            location="page:1",
            quote=quote,
            method="rule",
            rule_version=CURRENT_RISK_VERSION,
            created_at=utcnow(),
        )
    )
    db.commit()


def _risk_card(client: TestClient, no: str) -> dict[str, Any]:
    payload = client.get(f"/api/v1/copilot/notices/{no}/cards").json()
    return next(card for card in payload["cards"] if card["card"] == "risk")


def test_value_info_is_not_counted_as_risk(api_client, isolated_db) -> None:
    from src.app.services.copilot.risk_findings import count_high, load_findings

    no = "R26IS00000001"
    _seed_notice(isolated_db, no)
    _seed_finding(
        isolated_db,
        no,
        "delay_penalty",
        "high",
        value="1.5",
        unit="per_mille_per_day",
        baseline="1.3",
        quote=DELAY_TEXT,
    )
    _seed_finding(
        isolated_db,
        no,
        "period",
        "high",
        value="30",
        unit="days",
        baseline="20",
    )

    assert count_high(load_findings(isolated_db, [(no, "000")])[(no, "000")]) == 0

    risk = _risk_card(api_client, no)
    assert risk["verdict"] == {"code": "OK", "label": "통상 기준 이내", "level": "ok"}
    assert [item["key"] for item in risk["items"]] == ["risk_scan"]
    assert risk["items"][0]["text"] == "확인된 독소조항 없음"
    assert {item["key"] for item in risk["contract_terms"]} == {"delay_penalty", "period"}

    summary = api_client.get(f"/api/v1/copilot/notices/{no}/summary").json()
    assert summary["lines"][1]["text"] == "통상 기준 이내 · 발견 0건"
    assert "hint" not in summary["chips"][0]

    chips = api_client.post("/api/v1/copilot/chips", json={"notices": [{"no": no}]}).json()
    assert "hint" not in chips["notices"][0]["chips"][0]
    assert "확률" not in json.dumps(chips, ensure_ascii=False)


def test_risk_clause_high_is_counted_and_displayed(api_client, isolated_db, monkeypatch) -> None:
    from src.app.core.config import settings
    from src.app.services.copilot.risk_findings import count_high, load_findings

    monkeypatch.setattr(settings, "COPILOT_RISK_INDUSTRY_CLAUSES_ENABLED", True)
    monkeypatch.setattr(settings, "COPILOT_RISK_INDUSTRY_CLAUSES_VISIBLE", "staff_replacement")
    no = "R26IS00000002"
    _seed_notice(isolated_db, no)
    _seed_finding(isolated_db, no, "staff_replacement", "high", quote=STAFF_TEXT)

    assert count_high(load_findings(isolated_db, [(no, "000")])[(no, "000")]) == 1

    risk = _risk_card(api_client, no)
    assert risk["verdict"] == {"code": "CHECK", "label": "확인 필요", "level": "warn"}
    items = {item["key"]: item for item in risk["items"]}
    assert items["staff_replacement"]["status"] == "warn"
    assert "인력 교체 요구" in items["staff_replacement"]["text"]
    assert risk["contract_terms"] == []

    summary = api_client.get(f"/api/v1/copilot/notices/{no}/summary").json()
    assert "인력 교체 요구" in summary["lines"][1]["text"]
    assert "hint" in summary["chips"][0]

    chips = api_client.post("/api/v1/copilot/chips", json={"notices": [{"no": no}]}).json()
    assert chips["notices"][0]["chips"][0]["hint"] == "리스크 높음 1건"


def test_report_facts_expose_both_lists(api_client, isolated_db) -> None:
    from src.app.services.report.notice_facts import build_notice_report_facts

    bid = _seed_notice(isolated_db, "R26IS00000003")
    _seed_finding(
        isolated_db,
        bid.bid_ntce_no,
        "delay_penalty",
        "high",
        value="1.5",
        unit="per_mille_per_day",
        baseline="1.3",
        quote=DELAY_TEXT,
    )
    _seed_finding(
        isolated_db,
        bid.bid_ntce_no,
        "unilateral_change",
        "caution",
        quote="발주기관이 필요하다고 인정하는 경우 과업을 변경할 수 있다.",
    )

    facts = build_notice_report_facts(isolated_db, bid.id)

    risk = facts["risk"]
    assert risk is not None
    assert [item["clause_label"] for item in risk["risk_findings"]] == ["일방적 과업 변경"]
    assert [item["clause_label"] for item in risk["contract_terms"]] == ["지체상금률"]
    # 기존 키를 쓰는 소비자를 위해 전체 목록도 그대로 둔다.
    assert {item["clause_label"] for item in risk["items"]} == {
        "지체상금률",
        "일방적 과업 변경",
    }
