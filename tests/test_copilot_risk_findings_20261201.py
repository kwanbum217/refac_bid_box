"""AI 입찰 코파일럿 3단계 02 리스크 카드 연결 시험.

설계서 7.3(독소조항 스캔), 7.4(3줄 요약 리스크 줄·목록 칩), 7.6(새 테이블),
9.1(문구 정책)을 고정합니다. 새 모듈은 시험 함수 안에서 import 해서 기준 코드에서
수집 오류가 아니라 단언 실패로 드러나게 합니다. SQLite 인메모리 DB 만 쓰고 운영
DB·Redis·Docker 에 붙지 않습니다.
"""

from __future__ import annotations

import importlib
import importlib.util
import json
from datetime import datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event

from src.app.core.security import SESSION_COOKIE_NAME, create_session, make_password
from src.app.core.timeutil import utcnow
from src.app.main import app
from src.app.models.accounts import CustomUser
from src.app.models.attachments import (
    ATTACHMENT_STATUS_STORED,
    BidAttachmentFile,
    BidAttachmentText,
    BidRiskFinding,
)
from src.app.models.bids import BidAnnouncement
from src.app.services.bid_preferences import save_bid_preferences
from src.app.services.copilot.risk_scan import RULE_VERSION as CURRENT_RISK_VERSION

USER_LICENSE = "1164"
USER_REGION = "seoul"
INSTITUTION = "서울특별시교육청"
CATEGORY = "Servc"
NOTICE_NO = "R26BK00000021"

DELAY_TEXT = "지체상금률은 지체일수 1일당 1.5/1000로 한다."
DELAY_SECOND_TEXT = "지연배상금은 2/1000으로 한다."
UNILATERAL_TEXT = "발주기관이 필요하다고 인정하는 경우 과업을 변경할 수 있다."


def _risk_module() -> Any:
    path = "src.app.services.copilot.risk_findings"
    spec = importlib.util.find_spec(path)
    assert spec is not None, "copilot.risk_findings 모듈이 없습니다."
    return importlib.import_module(path)


@pytest.fixture
def api_client(isolated_db):
    user = CustomUser(
        username="copilot-e1",
        password=make_password("pw-e1-1234"),
        email="copilot-e1@example.com",
        nickname="코파일럿",
        is_active=True,
        is_staff=False,
        is_superuser=False,
        date_joined=utcnow(),
    )
    isolated_db.add(user)
    isolated_db.commit()
    save_bid_preferences(isolated_db, user.id, [USER_LICENSE], USER_REGION)
    isolated_db.commit()
    token = create_session(user.id, user.username)
    return TestClient(app, cookies={SESSION_COOKIE_NAME: token})


def _seed_notice(
    db: Any,
    no: str = NOTICE_NO,
    ord_: str = "000",
    *,
    institution: str = INSTITUTION,
    category: str | None = CATEGORY,
    raw_rate: str | None = None,
    attachments: int = 0,
) -> BidAnnouncement:
    now = utcnow()
    raw_data: dict[str, Any] = {}
    if raw_rate is not None:
        raw_data["sucsfbidLwltRate"] = raw_rate
    for number in range(1, attachments + 1):
        raw_data[f"ntceSpecDocUrl{number}"] = f"https://www.g2b.go.kr/att{number}.pdf"
    row = BidAnnouncement(
        bid_ntce_no=no,
        bid_ntce_ord=ord_,
        bid_ntce_nm="경비 용역",
        dminstt_nm=institution,
        category=category,
        presmpt_prce=100_000_000,
        base_amount=100_000_000,
        bid_ntce_dt=now,
        bid_clse_dt=now + timedelta(days=7),
        collected_at=now,
        raw_data=raw_data,
    )
    db.add(row)
    db.commit()
    return row


def _seed_attachment(
    db: Any,
    no: str = NOTICE_NO,
    ord_: str = "000",
    *,
    seq: int = 1,
    texts: list[tuple[str, int, str]] | None = None,
    status: str = ATTACHMENT_STATUS_STORED,
) -> BidAttachmentFile:
    stored = BidAttachmentFile(
        bid_ntce_no=no,
        bid_ntce_ord=ord_,
        seq=seq,
        file_name="공고문.pdf",
        ext="pdf",
        size=1024,
        sha256="a" * 64,
        status=status,
        stored_path=f"data/attachments/{no}/{ord_}/{seq}.pdf",
        fetched_at=utcnow(),
    )
    db.add(stored)
    db.flush()
    for extractor, page, text in texts or []:
        db.add(
            BidAttachmentText(
                file_id=stored.id,
                page_or_para=page,
                text=text,
                extractor=extractor,
                extracted_at=utcnow(),
            )
        )
    db.commit()
    return stored


def _analyze(
    db: Any,
    no: str = NOTICE_NO,
    ord_: str = "000",
    *,
    contract_kind: str | None = "service",
    contract_scope: str = "local",
) -> list[Any]:
    module = _risk_module()
    findings = module.analyze_notice(
        db,
        bid_ntce_no=no,
        bid_ntce_ord=ord_,
        contract_kind=contract_kind,
        contract_scope=contract_scope,
        now=datetime(2026, 12, 1, 10, 0, 0),
    )
    db.commit()
    return findings


def _cards_url(no: str = NOTICE_NO) -> str:
    return f"/api/v1/copilot/notices/{no}/cards"


def _summary_url(no: str = NOTICE_NO) -> str:
    return f"/api/v1/copilot/notices/{no}/summary"


# --------------------------------------------------------------------------- #
# 7.3 기록 서비스
# --------------------------------------------------------------------------- #


def test_analyze_notice_records_findings_with_quote_and_location(isolated_db) -> None:
    _seed_notice(isolated_db)
    stored = _seed_attachment(
        isolated_db,
        texts=[("pdfplumber", 3, DELAY_TEXT), ("pdfplumber", 4, UNILATERAL_TEXT)],
    )

    findings = _analyze(isolated_db)

    by_clause = {finding.clause: finding for finding in findings}
    assert set(by_clause) == {"delay_penalty", "unilateral_change"}
    delay = by_clause["delay_penalty"]
    assert delay.value == "1.5"
    assert delay.unit == "per_mille_per_day"
    assert delay.baseline == "1.3"
    assert delay.level == "high"
    assert delay.location == "page:3"
    assert delay.file_id == stored.id
    assert delay.quote == DELAY_TEXT
    assert delay.method == "rule"
    assert delay.rule_version == CURRENT_RISK_VERSION
    assert delay.created_at == datetime(2026, 12, 1, 10, 0, 0)

    unilateral = by_clause["unilateral_change"]
    assert unilateral.level == "caution"
    assert unilateral.location == "page:4"


def test_analyze_notice_is_idempotent_and_keeps_other_notices(isolated_db) -> None:
    _seed_notice(isolated_db, no="R26BK00000031")
    _seed_attachment(isolated_db, no="R26BK00000031", texts=[("pdfplumber", 2, DELAY_TEXT)])
    _seed_notice(isolated_db, no="R26BK00000032")
    _seed_attachment(isolated_db, no="R26BK00000032", texts=[("hwpx", 7, UNILATERAL_TEXT)])
    other = _analyze(isolated_db, no="R26BK00000032")

    first = _analyze(isolated_db, no="R26BK00000031")
    second = _analyze(isolated_db, no="R26BK00000031")

    rows = (
        isolated_db.query(BidRiskFinding)
        .filter(BidRiskFinding.bid_ntce_no == "R26BK00000031")
        .all()
    )
    assert len(first) == len(second) == len(rows) == 1
    assert rows[0].location == "page:2"
    surviving = (
        isolated_db.query(BidRiskFinding)
        .filter(BidRiskFinding.bid_ntce_no == "R26BK00000032")
        .all()
    )
    assert [row.id for row in surviving] == [row.id for row in other]


def test_analyze_notice_reads_only_stored_attachments(isolated_db) -> None:
    _seed_notice(isolated_db)
    _seed_attachment(
        isolated_db,
        seq=1,
        status="failed",
        texts=[("pdfplumber", 1, DELAY_TEXT)],
    )

    findings = _analyze(isolated_db)

    assert findings == []


# --------------------------------------------------------------------------- #
# 7.3 02 카드 세 상태
# --------------------------------------------------------------------------- #


def _risk_card(payload: dict[str, Any]) -> dict[str, Any]:
    return payload["cards"][1]


def test_risk_card_is_collecting_without_stored_attachment(
    api_client, isolated_db, monkeypatch
) -> None:
    from src.app.services.copilot import cards as cards_module

    monkeypatch.setattr(
        cards_module,
        "request_collection",
        lambda *args, **kwargs: "queued",
        raising=False,
    )
    _seed_notice(isolated_db, no="R26BK00000041", attachments=2)

    payload = api_client.get(_cards_url("R26BK00000041")).json()

    risk = _risk_card(payload)
    assert risk["status"] == "collecting"
    assert risk["items"][0]["text"] == "원문을 가져오는 중입니다. 잠시 뒤 다시 확인합니다."
    assert risk["items"][0]["evidence"] == []
    assert "리스크" not in risk["verdict"]["label"]


def test_risk_card_is_ready_when_stored_attachment_has_no_finding(api_client, isolated_db) -> None:
    _seed_notice(isolated_db, no="R26BK00000042", attachments=1)
    _seed_attachment(isolated_db, no="R26BK00000042", texts=[("pdfplumber", 1, "일반 조항입니다.")])

    payload = api_client.get(_cards_url("R26BK00000042")).json()

    risk = _risk_card(payload)
    assert risk["status"] == "ready"
    assert len(risk["items"]) == 1
    assert risk["items"][0]["text"] == "확인된 독소조항 없음"
    assert risk["items"][0]["evidence"] == []
    assert risk["contract_terms"] == []
    assert risk["verdict"] == {"code": "OK", "label": "통상 기준 이내", "level": "ok"}
    assert "확률" not in json.dumps(payload, ensure_ascii=False)


def test_risk_card_lists_findings_with_quote_and_location(api_client, isolated_db) -> None:
    _seed_notice(isolated_db, no="R26BK00000043", attachments=1)
    _seed_attachment(
        isolated_db,
        no="R26BK00000043",
        texts=[("pdfplumber", 3, DELAY_TEXT), ("pdfplumber", 4, UNILATERAL_TEXT)],
    )
    _analyze(isolated_db, no="R26BK00000043")

    payload = api_client.get(_cards_url("R26BK00000043")).json()

    risk = _risk_card(payload)
    assert risk["status"] == "ready"
    assert risk["verdict"] == {"code": "OK", "label": "통상 기준 이내", "level": "ok"}
    items = {item["key"]: item for item in risk["items"]}
    assert set(items) == {"unilateral_change"}
    assert items["unilateral_change"]["status"] == "warn"
    assert items["unilateral_change"]["evidence"][0]["ref"] == "page:4"

    terms = {item["key"]: item for item in risk["contract_terms"]}
    delay = terms["delay_penalty"]
    assert "status" not in delay
    assert delay["text"] == "지체상금률 일 1.5‰ — 통상 기준(1.3‰)보다 높음"
    assert delay["evidence"] == [{"source": "attachment", "ref": "page:3", "value": DELAY_TEXT}]
    assert "독소조항입니다" not in json.dumps(payload, ensure_ascii=False)
    assert "확률" not in json.dumps(payload, ensure_ascii=False)


# --------------------------------------------------------------------------- #
# 7.4 3줄 요약 2번 줄과 목록 칩
# --------------------------------------------------------------------------- #


def test_summary_second_line_ignores_value_info_high(api_client, isolated_db) -> None:
    _seed_notice(isolated_db, no="R26BK00000051")
    _seed_attachment(
        isolated_db,
        no="R26BK00000051",
        texts=[("pdfplumber", 3, DELAY_TEXT), ("pdfplumber", 5, DELAY_SECOND_TEXT)],
    )
    _analyze(isolated_db, no="R26BK00000051")

    payload = api_client.get(_summary_url("R26BK00000051")).json()

    assert payload["lines"][1]["text"] == "통상 기준 이내 · 발견 0건"
    assert "확률" not in json.dumps(payload, ensure_ascii=False)


def test_summary_second_line_uses_ready_card_without_high(api_client, isolated_db) -> None:
    _seed_notice(isolated_db, no="R26BK00000052", attachments=2)
    _seed_attachment(isolated_db, no="R26BK00000052", texts=[("pdfplumber", 1, UNILATERAL_TEXT)])
    _analyze(isolated_db, no="R26BK00000052")

    payload = api_client.get(_summary_url("R26BK00000052")).json()

    assert payload["lines"][1]["text"] == "통상 기준 이내 · 발견 1건"


def test_chips_add_risk_hint_only_for_high_findings(api_client, isolated_db) -> None:
    _seed_notice(isolated_db, no="R26BK00000061")
    _seed_attachment(isolated_db, no="R26BK00000061", texts=[("pdfplumber", 1, UNILATERAL_TEXT)])
    _analyze(isolated_db, no="R26BK00000061")

    _seed_notice(isolated_db, no="R26BK00000062")
    isolated_db.add(
        BidRiskFinding(
            bid_ntce_no="R26BK00000062",
            bid_ntce_ord="000",
            clause="unilateral_change",
            value="",
            unit=None,
            baseline=None,
            level="high",
            file_id=None,
            location="page:2",
            quote=UNILATERAL_TEXT,
            method="rule",
            rule_version=CURRENT_RISK_VERSION,
            created_at=utcnow(),
        )
    )
    isolated_db.commit()

    caution = api_client.post(
        "/api/v1/copilot/chips", json={"notices": [{"no": "R26BK00000061"}]}
    ).json()["notices"][0]
    assert "hint" not in caution["chips"][0]
    assert "리스크" not in json.dumps(caution, ensure_ascii=False)

    high = api_client.post(
        "/api/v1/copilot/chips", json={"notices": [{"no": "R26BK00000062"}]}
    ).json()["notices"][0]
    assert high["chips"][0]["hint"] == "리스크 높음 1건"
    assert "확률" not in json.dumps(high, ensure_ascii=False)


def test_chips_bulk_query_count_stays_within_budget(api_client, isolated_db) -> None:
    for index in range(5):
        no = f"R26BK0000007{index}"
        _seed_notice(isolated_db, no=no, raw_rate="87.745")
        isolated_db.add(
            BidRiskFinding(
                bid_ntce_no=no,
                bid_ntce_ord="000",
                clause="unilateral_change",
                value="",
                unit=None,
                baseline=None,
                level="high",
                file_id=None,
                location="page:1",
                quote=DELAY_TEXT,
                method="rule",
                rule_version=CURRENT_RISK_VERSION,
                created_at=utcnow(),
            )
        )
    isolated_db.commit()

    engine = isolated_db.get_bind()
    statements: list[str] = []

    def _before_cursor_execute(
        conn: Any,
        cursor: Any,
        statement: str,
        parameters: Any,
        context: Any,
        executemany: bool,
    ) -> None:
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", _before_cursor_execute)
    try:
        response = api_client.post(
            "/api/v1/copilot/chips",
            json={"notices": [{"no": f"R26BK0000007{index}"} for index in range(5)]},
        )
    finally:
        event.remove(engine, "before_cursor_execute", _before_cursor_execute)

    assert response.status_code == 200
    entries = response.json()["notices"]
    assert len(entries) == 5
    for entry in entries:
        assert entry["chips"][0].get("hint", "").endswith("리스크 높음 1건")
    chip_statements = [
        statement for statement in statements if "accounts_customuser" not in statement
    ]
    assert len(chip_statements) <= 9, chip_statements


# --------------------------------------------------------------------------- #
# 7.3 비교 기준 입력
# --------------------------------------------------------------------------- #


def test_contract_kind_and_scope_classification() -> None:
    module = _risk_module()

    assert module.contract_kind_for_category("Servc") == "service"
    assert module.contract_kind_for_category("Thng") == "goods"
    assert module.contract_kind_for_category("Frgcpt") == "goods"
    assert module.contract_kind_for_category("Cnstwk") == "construction"
    assert module.contract_kind_for_category("Etc") is None
    assert module.contract_kind_for_category(None) is None

    assert module.contract_scope_for_institution("서울특별시교육청") == "local"
    assert module.contract_scope_for_institution("성남시청") == "local"
    assert module.contract_scope_for_institution("부산광역시") == "local"
    assert module.contract_scope_for_institution("전라남도청") == "local"
    assert module.contract_scope_for_institution("행정안전부") == "national"
    assert module.contract_scope_for_institution(None) == "national"


def test_goods_notice_delay_penalty_compares_against_goods_baseline(isolated_db) -> None:
    module = _risk_module()
    _seed_notice(
        isolated_db,
        no="R26BK00000081",
        category="Thng",
        institution="행정안전부",
    )
    _seed_attachment(
        isolated_db,
        no="R26BK00000081",
        texts=[("pdfplumber", 2, "지체상금률은 지체일수 1일당 1.0/1000로 한다.")],
    )

    kind = module.contract_kind_for_category("Thng")
    scope = module.contract_scope_for_institution("행정안전부")
    findings = _analyze(
        isolated_db,
        no="R26BK00000081",
        contract_kind=kind,
        contract_scope=scope,
    )

    delay = {finding.clause: finding for finding in findings}["delay_penalty"]
    assert kind == "goods"
    assert scope == "national"
    assert delay.baseline == "0.75"
    assert delay.level == "high"


def test_unknown_category_keeps_delay_penalty_without_baseline(isolated_db) -> None:
    module = _risk_module()
    _seed_notice(
        isolated_db,
        no="R26BK00000082",
        category="Etc",
        institution="행정안전부",
    )
    _seed_attachment(
        isolated_db,
        no="R26BK00000082",
        texts=[("pdfplumber", 2, "지체상금률은 지체일수 1일당 1.5/1000로 한다.")],
    )

    kind = module.contract_kind_for_category("Etc")
    findings = _analyze(
        isolated_db,
        no="R26BK00000082",
        contract_kind=kind,
        contract_scope="national",
    )

    delay = {finding.clause: finding for finding in findings}["delay_penalty"]
    assert kind is None
    assert delay.baseline is None
    assert delay.level == "info"
    assert module.finding_text(delay) == "지체상금률 일 1.5‰ — 기준 없음"
