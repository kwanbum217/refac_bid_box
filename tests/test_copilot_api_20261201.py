"""AI 입찰 코파일럿 1단계 v1 API 시험.

설계서 5.8 엔드포인트 3개(요약·카드·목록 칩 일괄)의 인증·404·422 계약과,
칩 계산 질의 수가 공고 수와 무관하게 8회 이하인지 고정합니다. SQLite 인메모리
DB 만 쓰고 운영 DB·Redis·Docker 에 붙지 않습니다. 기준 코드에는 라우트가 없어
각 시험이 404 응답으로 단언 실패합니다(수집 오류 아님).
"""

from __future__ import annotations

import json
from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event

from src.app.core.security import SESSION_COOKIE_NAME, create_session, make_password
from src.app.core.timeutil import utcnow
from src.app.main import app
from src.app.models.accounts import CustomUser
from src.app.models.bid_restrictions import (
    BidAnnouncementLicenseLimit,
    BidAnnouncementParticipationRegion,
)
from src.app.models.bids import BidAnnouncement
from src.app.models.prearng_prices import WinIntervalStat
from src.app.services.bid_preferences import save_bid_preferences
from src.app.services.win_interval_stats import WIN_INTERVAL_QUANTILE_COLUMNS

USER_LICENSE = "1164"
USER_REGION = "seoul"
NOTICE_NO = "R26BK00000001"
INSTITUTION = "서울특별시교육청"
CATEGORY = "Servc"
LWLT_RATE = Decimal("87.745")


def _quantile_values(base: str = "90") -> dict[str, Decimal]:
    start = Decimal(base)
    return {
        column: start + Decimal(int(column[1:])) / Decimal("10")
        for column in WIN_INTERVAL_QUANTILE_COLUMNS
    }


@pytest.fixture
def api_client(isolated_db):
    user = CustomUser(
        username="copilot-a4",
        password=make_password("pw-a4-1234"),
        email="copilot-a4@example.com",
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


def _seed_interval(
    db: Any,
    *,
    name: str = INSTITUTION,
    sample: int = 40,
    window_days: int = 365,
    rate: Decimal = LWLT_RATE,
) -> None:
    db.add(
        WinIntervalStat(
            scope="institution",
            institution_name=name,
            category=CATEGORY,
            lwlt_rate=rate,
            window_days=window_days,
            sample_count=sample,
            rebuilt_at=utcnow(),
            **_quantile_values(),
        )
    )
    db.commit()


def _seed_notice(
    db: Any,
    no: str = NOTICE_NO,
    ord_: str = "000",
    *,
    institution: str = INSTITUTION,
    raw_rate: str | None = "87.745",
    license_name: str | None = "경비업/1164",
    region_name: str | None = "서울특별시",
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
        category=CATEGORY,
        presmpt_prce=100_000_000,
        base_amount=100_000_000,
        bid_ntce_dt=now,
        bid_clse_dt=now + timedelta(days=7),
        collected_at=now,
        raw_data=raw_data,
    )
    db.add(row)
    if license_name is not None:
        db.add(
            BidAnnouncementLicenseLimit(
                bid_ntce_no=no,
                bid_ntce_ord=ord_,
                lmt_grp_no="1",
                lmt_sno="1",
                lcns_lmt_nm=license_name,
                permsn_indstryty_list=None,
            )
        )
    if region_name is not None:
        db.add(
            BidAnnouncementParticipationRegion(
                bid_ntce_no=no,
                bid_ntce_ord=ord_,
                lmt_sno="1",
                prtcpt_psbl_rgn_nm=region_name,
            )
        )
    db.commit()
    return row


def _summary_url(no: str = NOTICE_NO, ord_: str | None = None) -> str:
    url = f"/api/v1/copilot/notices/{no}/summary"
    return f"{url}?ord={ord_}" if ord_ is not None else url


def _cards_url(no: str = NOTICE_NO, ord_: str | None = None) -> str:
    url = f"/api/v1/copilot/notices/{no}/cards"
    return f"{url}?ord={ord_}" if ord_ is not None else url


# --------------------------------------------------------------------------- #
# 인증·404·422
# --------------------------------------------------------------------------- #


def test_endpoints_require_authentication(client) -> None:
    assert client.get(_summary_url()).status_code == 401
    assert client.get(_cards_url()).status_code == 401
    assert (
        client.post("/api/v1/copilot/chips", json={"notices": [{"no": NOTICE_NO}]}).status_code
        == 401
    )


def test_summary_returns_404_for_unknown_notice(api_client) -> None:
    response = api_client.get(_summary_url("R26BK99999999"))

    assert response.status_code == 404
    assert response.json()["detail"] == "공고를 찾을 수 없습니다."


def test_cards_returns_404_for_unknown_notice(api_client) -> None:
    response = api_client.get(_cards_url("R26BK99999999"))

    assert response.status_code == 404


def test_chips_rejects_more_than_50_notices(api_client) -> None:
    notices = [{"no": f"R26BK{index:08d}"} for index in range(51)]

    response = api_client.post("/api/v1/copilot/chips", json={"notices": notices})

    assert response.status_code == 422


def test_chips_rejects_empty_notice_list(api_client) -> None:
    response = api_client.post("/api/v1/copilot/chips", json={"notices": []})

    assert response.status_code == 422


# --------------------------------------------------------------------------- #
# 3줄 요약
# --------------------------------------------------------------------------- #


def test_summary_endpoint_returns_three_lines_and_chips(api_client, isolated_db) -> None:
    _seed_notice(isolated_db, attachments=2)
    _seed_interval(isolated_db)

    response = api_client.get(_summary_url())

    assert response.status_code == 200
    payload = response.json()
    assert payload["notice"] == {
        "bid_ntce_no": NOTICE_NO,
        "bid_ntce_ord": "000",
        "bid_ntce_nm": "경비 용역",
    }
    assert [line["key"] for line in payload["lines"]] == [
        "qualification",
        "risk",
        "market",
    ]
    assert payload["lines"][0]["text"] == (
        "경비업 필요, 서울특별시 지역 제한. 관심 업종 기준 면허·지역 충족"
    )
    assert payload["lines"][1]["text"] == "원문 리스크 분석 준비 중 · 첨부 2건"
    assert payload["lines"][2]["text"] == (
        "최근 1년 유사 공고 낙찰 구간(기초금액 대비) 95.00% (표본 40건, 발주처)"
    )
    assert [chip["key"] for chip in payload["chips"]] == ["ai_summary", "qualification_ok"]
    assert payload["chips"][0]["hint"] == "낙찰 구간(기초금액 대비) 95.00%"
    assert payload["tier"] == "free"
    assert "확률" not in json.dumps(payload, ensure_ascii=False)


def test_summary_without_market_stats_says_sample_shortage(api_client, isolated_db) -> None:
    _seed_notice(isolated_db, raw_rate=None)

    response = api_client.get(_summary_url())

    assert response.status_code == 200
    payload = response.json()
    assert payload["lines"][2]["text"] == "시장 통계 표본 부족"
    assert "hint" not in payload["chips"][0]


def test_summary_matches_requested_order(api_client, isolated_db) -> None:
    _seed_notice(isolated_db, ord_="001")

    assert api_client.get(_summary_url()).status_code == 404
    assert api_client.get(_summary_url(ord_="001")).status_code == 200


# --------------------------------------------------------------------------- #
# 카드
# --------------------------------------------------------------------------- #


def test_cards_endpoint_returns_three_cards(api_client, isolated_db, monkeypatch) -> None:
    from src.app.services.copilot import cards as cards_module

    monkeypatch.setattr(
        cards_module,
        "request_collection",
        lambda *args, **kwargs: "queued",
        raising=False,
    )
    _seed_notice(isolated_db, attachments=1)
    _seed_interval(isolated_db)

    response = api_client.get(_cards_url())

    assert response.status_code == 200
    payload = response.json()
    assert [card["card"] for card in payload["cards"]] == [
        "qualification",
        "risk",
        "market",
    ]
    qualification, risk, market = payload["cards"]
    assert qualification["verdict"]["code"] == "GO_SCOPE"
    assert qualification["version"] == 1
    assert qualification["notice"] == {"bid_ntce_no": NOTICE_NO, "bid_ntce_ord": "000"}
    # 사업자번호를 등록하지 않은 회원은 제재를 'ok' 로 단정하지 않습니다(8.2).
    sanction_item = next(item for item in qualification["items"] if item["key"] == "sanction")
    assert sanction_item["status"] == "unknown"
    assert sanction_item["text"] == "마이페이지에서 사업자번호를 등록하면 확인합니다"
    assert sanction_item["evidence"] == []
    assert risk["status"] == "collecting"
    assert risk["items"][0]["text"] == "원문을 가져오는 중입니다. 잠시 뒤 다시 확인합니다."
    assert market["verdict"]["code"] == "OK"
    assert market["details"]["scope_label"] == "발주처"
    assert market["details"]["sample_count"] == 40
    win_item = next(item for item in market["items"] if item["key"] == "win_interval")
    assert win_item["evidence"][0]["source"] == "win_interval"

    evidence_count = sum(
        len(item["evidence"]) for card in payload["cards"] for item in card["items"]
    )
    assert payload["verdict_summary"]["evidence_count"] == evidence_count
    assert payload["verdict_summary"]["text"] == f"나라장터 근거 {evidence_count}건"

    questions = payload["questions"]
    assert [question["enabled"] for question in questions] == [True, True, True, False]
    assert questions[-1]["key"] == "toxicity"
    assert payload["disclaimer"].startswith("이 정보는 나라장터 공개 데이터")
    assert "확률" not in json.dumps(payload, ensure_ascii=False)


# --------------------------------------------------------------------------- #
# 목록 칩 일괄
# --------------------------------------------------------------------------- #


def test_chips_bulk_keeps_query_count_constant(api_client, isolated_db) -> None:
    for index in range(5):
        _seed_notice(isolated_db, no=f"R26BK0000000{index}")
    _seed_interval(isolated_db)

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
            json={"notices": [{"no": f"R26BK0000000{index}"} for index in range(5)]},
        )
    finally:
        event.remove(engine, "before_cursor_execute", _before_cursor_execute)

    assert response.status_code == 200
    payload = response.json()
    assert len(payload["notices"]) == 5
    for entry in payload["notices"]:
        assert entry["found"] is True
        assert [chip["key"] for chip in entry["chips"]] == ["ai_summary", "qualification_ok"]
        assert entry["chips"][0]["hint"] == "낙찰 구간(기초금액 대비) 95.00%"
    # 5.5 질의 예산은 칩 계산 경로만 셉니다. 요청마다 한 번씩 도는 세션 사용자
    # 조회(accounts_customuser)는 인증 비용이라 제외합니다. 3단계 독소조항 결과
    # 일괄 조회 1회가 더해져 상한은 9회입니다(7.4).
    chip_statements = [
        statement for statement in statements if "accounts_customuser" not in statement
    ]
    assert len(chip_statements) <= 9, chip_statements


def test_chips_bulk_marks_missing_notices(api_client, isolated_db) -> None:
    _seed_notice(isolated_db)

    response = api_client.post(
        "/api/v1/copilot/chips",
        json={"notices": [{"no": NOTICE_NO}, {"no": "R26BK99999999", "ord": "001"}]},
    )

    assert response.status_code == 200
    found, missing = response.json()["notices"]
    assert found["found"] is True
    assert found["chips"][0]["key"] == "ai_summary"
    assert missing == {
        "bid_ntce_no": "R26BK99999999",
        "bid_ntce_ord": "001",
        "found": False,
        "chips": [],
    }


def test_chips_bulk_handles_notice_without_license_and_region(api_client, isolated_db) -> None:
    _seed_notice(isolated_db, license_name=None, region_name=None)

    response = api_client.post("/api/v1/copilot/chips", json={"notices": [{"no": NOTICE_NO}]})

    assert response.status_code == 200
    chips = response.json()["notices"][0]["chips"]
    assert [chip["key"] for chip in chips] == ["ai_summary", "qualification_ok"]


def test_admin_credit_routes_require_staff(client, isolated_db) -> None:
    """관리자 크레딧 경로는 비로그인 401, 일반 회원 403 이다."""
    assert client.get("/api/v1/copilot/admin/credits", params={"user_id": 1}).status_code == 401
    assert (
        client.post(
            "/api/v1/copilot/admin/credits/grant",
            json={
                "user_id": 1,
                "units": 1,
                "memo": "시험",
                "idempotency_key": "api-guard",
            },
        ).status_code
        == 401
    )

    user = CustomUser(
        username="copilot-admin-guard",
        password=make_password("pw-guard-1234"),
        email="copilot-admin-guard@example.com",
        nickname="가드",
        is_active=True,
        is_staff=False,
        is_superuser=False,
        date_joined=utcnow(),
    )
    isolated_db.add(user)
    isolated_db.commit()
    token = create_session(user.id, user.username)
    member_client = TestClient(app, cookies={SESSION_COOKIE_NAME: token})

    assert (
        member_client.get("/api/v1/copilot/admin/credits", params={"user_id": user.id}).status_code
        == 403
    )
    assert (
        member_client.post(
            "/api/v1/copilot/admin/credits/adjust",
            json={
                "user_id": user.id,
                "delta": 1,
                "memo": "시험",
                "idempotency_key": "api-guard-2",
            },
        ).status_code
        == 403
    )
