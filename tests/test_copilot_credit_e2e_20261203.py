"""코파일럿 크레딧 1차 통합 검증 시나리오(설계서 7.4 C4).

한 시험 안에서 운영 DB 마이그레이션·플래그 켜기 없이 SQLite 인메모리 앱에만
`COPILOT_CREDITS_ENABLED` 를 켜고 다음 순서를 끝까지 돌립니다.

    관리자 지급(멱등) -> 인쇄 -> PDF -> 같은 공고 재열람 -> 잔액 부족
    -> 마이페이지 -> 관리자 조회 -> 플래그 끄기

수용 기준은 설계서 7.4 와 3.4 입니다. 같은 공고는 같은 달에 한 번만 차감하고,
잔액은 항상 원장 `delta` 합계이며, 플래그를 끄면 크레딧 분기 없이 기존 동작으로
돌아갑니다. 생성 예외로 차감 뒤 응답이 실패하면 환불 행이 남는 경로도 함께
고정합니다. 새 심볼은 모두 시험 함수 안에서 확인하므로 기준 코드에서는 수집
오류가 아니라 단언 실패로 떨어집니다. 운영 DB·MySQL·Redis·Docker·네트워크에
닿지 않습니다.
"""

from __future__ import annotations

import dataclasses
from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from src.app.core.config import settings
from src.app.core.security import SESSION_COOKIE_NAME, create_session, make_password
from src.app.core.timeutil import utcnow
from src.app.main import app
from src.app.models.accounts import CustomUser
from src.app.models.bid_restrictions import (
    BidAnnouncementLicenseLimit,
    BidAnnouncementParticipationRegion,
)
from src.app.models.bids import BidAnnouncement
from src.app.models.copilot import CopilotPlan, CopilotUsageLedger
from src.app.services.bid_preferences import save_bid_preferences
from src.app.services.copilot import features
from tests.test_copilot_print_20261201 import (
    CATEGORY,
    INSTITUTION,
    USER_LICENSE,
    USER_REGION,
    _seed_interval,
)

PRINT_PATH = "/bids/{pk}/report"
PDF_PATH = "/bids/{pk}/report.pdf"
DETAIL_PATH = "/bids/{pk}/"
MYPAGE_PATH = "/accounts/mypage/"
ADMIN_HISTORY_PATH = "/api/v1/copilot/admin/credits"
ADMIN_GRANT_PATH = "/api/v1/copilot/admin/credits/grant"

GRANT_MEMO = "통합 검증 지급"
GRANT_KEY = "e2e-grant-20261203"
QUOTA_TEXT = "이번 달 심층 리포트 사용량을 모두 사용했습니다"


def _ledger_model() -> Any:
    """기준 코드에 원장 모델이 없으면 단언 실패로 알립니다(수집 오류 아님)."""
    from src.app.models import copilot as copilot_models

    model = getattr(copilot_models, "BillingCreditLedger", None)
    assert model is not None, "billing_credit_ledger 모델이 없습니다"
    return model


def _credits_module() -> Any:
    """기준 코드에 크레딧 서비스가 없으면 단언 실패로 알립니다."""
    try:
        from src.app.services.copilot import credits
    except ImportError:
        credits = None

    assert credits is not None, "credits 서비스가 없습니다"
    assert callable(getattr(credits, "balance", None)), "credits.balance 가 없습니다"
    return credits


def _make_user(db: Any, username: str, *, is_staff: bool = False) -> CustomUser:
    user = CustomUser(
        username=username,
        password=make_password("pw-e2e-1234"),
        email=f"{username}@example.com",
        nickname=username,
        is_active=True,
        is_staff=is_staff,
        is_superuser=False,
        date_joined=utcnow(),
    )
    db.add(user)
    db.commit()
    return user


def _login(user: CustomUser) -> TestClient:
    token = create_session(user.id, user.username)
    return TestClient(app, cookies={SESSION_COOKIE_NAME: token})


def _seed_member(db: Any) -> tuple[CustomUser, TestClient]:
    user = _make_user(db, "copilot-e2e-member")
    save_bid_preferences(db, user.id, [USER_LICENSE], USER_REGION)
    db.commit()
    return user, _login(user)


def _seed_staff(db: Any) -> TestClient:
    return _login(_make_user(db, "copilot-e2e-staff", is_staff=True))


def _seed_bid(db: Any, bid_ntce_no: str) -> BidAnnouncement:
    """인쇄·PDF 카드가 만들어지는 최소 공고 1건을 넣습니다."""
    now = utcnow()
    raw_data: dict[str, Any] = {"sucsfbidLwltRate": "87.745"}
    for number in range(1, 3):
        raw_data[f"ntceSpecDocUrl{number}"] = f"https://www.g2b.go.kr/att{number}.pdf"
    row = BidAnnouncement(
        bid_ntce_no=bid_ntce_no,
        bid_ntce_ord="000",
        bid_ntce_nm=f"경비 용역 {bid_ntce_no}",
        dminstt_nm=INSTITUTION,
        category=CATEGORY,
        presmpt_prce=100_000_000,
        base_amount=100_000_000,
        bid_ntce_dt=now,
        bid_clse_dt=now + timedelta(days=7),
        openg_dt=now + timedelta(days=8),
        collected_at=now,
        raw_data=raw_data,
    )
    db.add(row)
    db.add(
        BidAnnouncementLicenseLimit(
            bid_ntce_no=bid_ntce_no,
            bid_ntce_ord="000",
            lmt_grp_no="1",
            lmt_sno="1",
            lcns_lmt_nm="경비업/1164",
            permsn_indstryty_list=None,
        )
    )
    db.add(
        BidAnnouncementParticipationRegion(
            bid_ntce_no=bid_ntce_no,
            bid_ntce_ord="000",
            lmt_sno="1",
            prtcpt_psbl_rgn_nm="서울특별시",
        )
    )
    db.commit()
    return row


def _enable_credits(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "COPILOT_CREDITS_ENABLED", True)


def _set_deep_report_paid(monkeypatch: pytest.MonkeyPatch) -> None:
    """시험 중에만 9.3 등록표의 deep_report 를 paid 로 바꿉니다."""
    monkeypatch.setitem(
        features.FEATURES,
        "deep_report",
        dataclasses.replace(features.FEATURES["deep_report"], tier_now=features.TIER_PAID),
    )


def _seed_free_plan(db: Any, *, quota: int) -> None:
    db.add(CopilotPlan(code="free", monthly_quota=quota, features={}, active=True))
    db.commit()


def _patch_pdf(monkeypatch: pytest.MonkeyPatch) -> None:
    """실제 글꼴·PDF 생성 없이 라우트 분기만 확인합니다."""
    monkeypatch.setattr("src.app.api.ui.resolve_font_path", lambda _path: "/tmp/test-font.ttf")
    monkeypatch.setattr(
        "src.app.api.ui.render_notice_report_pdf",
        lambda *_args, **_kwargs: b"%PDF-1.4 credit-e2e-test",
        raising=False,
    )


def _grant(client: TestClient, *, user_id: int, units: int, key: str) -> dict[str, Any]:
    response = client.post(
        ADMIN_GRANT_PATH,
        json={
            "user_id": user_id,
            "units": units,
            "memo": GRANT_MEMO,
            "idempotency_key": key,
        },
    )
    assert response.status_code == 200, response.text
    return response.json()


def _rows(db: Any, model: Any, *, kind: str | None = None) -> list[Any]:
    stmt = select(model).order_by(model.id)
    if kind is not None:
        stmt = stmt.where(model.kind == kind)
    return list(db.scalars(stmt))


def _usage_rows(db: Any) -> int:
    return int(db.scalar(select(func.count()).select_from(CopilotUsageLedger)) or 0)


def _ledger_sum(db: Any, model: Any, user_id: int) -> int:
    stmt = select(func.coalesce(func.sum(model.delta), 0)).where(model.user_id == user_id)
    return int(db.scalar(stmt) or 0)


def test_credit_scenario_end_to_end(isolated_db: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """지급 -> 인쇄 -> PDF -> 재열람 -> 잔액 부족 -> 마이페이지 -> 관리자 조회 -> 플래그 끄기."""
    ledger_model = _ledger_model()
    credits = _credits_module()

    _enable_credits(monkeypatch)
    _set_deep_report_paid(monkeypatch)
    _seed_free_plan(isolated_db, quota=0)
    _seed_interval(isolated_db)
    member, member_client = _seed_member(isolated_db)
    staff_client = _seed_staff(isolated_db)
    bid_x = _seed_bid(isolated_db, "R26BK00000011")
    bid_y = _seed_bid(isolated_db, "R26BK00000012")
    bid_z = _seed_bid(isolated_db, "R26BK00000013")
    member_id = int(member.id)
    bid_x_id, bid_x_no = int(bid_x.id), bid_x.bid_ntce_no
    bid_y_id, bid_y_no = int(bid_y.id), bid_y.bid_ntce_no
    bid_z_id = int(bid_z.id)
    _patch_pdf(monkeypatch)

    # 1. 관리자 API 지급 2크레딧. 같은 멱등 키 재전송은 새 행을 만들지 않는다.
    first = _grant(staff_client, user_id=member_id, units=2, key=GRANT_KEY)
    duplicated = _grant(staff_client, user_id=member_id, units=2, key=GRANT_KEY)
    assert first["duplicated"] is False
    assert duplicated["duplicated"] is True
    assert duplicated["entry"]["id"] == first["entry"]["id"]
    assert first["balance"] == 2
    assert len(_rows(isolated_db, ledger_model)) == 1
    assert credits.balance(isolated_db, member_id) == 2

    # 2. 이용권 한도가 0인 상태에서 공고 X 인쇄: 크레딧 1행만 차감한다.
    printed = member_client.get(PRINT_PATH.format(pk=bid_x_id))
    assert printed.status_code == 200
    assert "3줄 요약" in printed.text
    spends = _rows(isolated_db, ledger_model, kind="spend")
    assert len(spends) == 1
    assert spends[0].delta == -1
    assert spends[0].feature == "deep_report"
    assert spends[0].bid_ntce_no == bid_x_no
    assert credits.balance(isolated_db, member_id) == 1
    assert _usage_rows(isolated_db) == 0

    # 3. 같은 공고 X PDF: 같은 달·같은 공고이므로 추가 차감이 없다(설계서 3.4).
    downloaded = member_client.get(PDF_PATH.format(pk=bid_x_id))
    assert downloaded.status_code == 200
    assert downloaded.content.startswith(b"%PDF-")
    assert len(_rows(isolated_db, ledger_model, kind="spend")) == 1
    assert credits.balance(isolated_db, member_id) == 1

    # 4. 같은 공고 X 재열람: 상세 화면과 인쇄 재요청 모두 원장 행을 늘리지 않는다.
    detail = member_client.get(DETAIL_PATH.format(pk=bid_x_id))
    assert detail.status_code == 200
    reprinted = member_client.get(PRINT_PATH.format(pk=bid_x_id))
    assert reprinted.status_code == 200
    assert "3줄 요약" in reprinted.text
    assert len(_rows(isolated_db, ledger_model, kind="spend")) == 1
    assert credits.balance(isolated_db, member_id) == 1

    # 5. 다른 공고 Y 인쇄: 남은 1크레딧을 차감해 잔액이 0이 된다.
    printed_y = member_client.get(PRINT_PATH.format(pk=bid_y_id))
    assert printed_y.status_code == 200
    assert "3줄 요약" in printed_y.text
    spends = _rows(isolated_db, ledger_model, kind="spend")
    assert len(spends) == 2
    assert spends[1].bid_ntce_no == bid_y_no
    assert spends[1].delta == -1
    assert credits.balance(isolated_db, member_id) == 0

    # 6. 공고 Z 인쇄: 잔액 부족 안내만 보여 주고 원장 행은 늘지 않는다.
    blocked = member_client.get(PRINT_PATH.format(pk=bid_z_id))
    blocked_detail = blocked.text
    assert blocked.status_code == 403
    assert "text/html" in blocked.headers["content-type"]
    assert QUOTA_TEXT in blocked_detail
    assert "보유 크레딧은 0개" in blocked_detail
    assert "1개가 필요합니다" in blocked_detail
    assert len(_rows(isolated_db, ledger_model)) == 3
    assert credits.balance(isolated_db, member_id) == 0

    # 7. 마이페이지: 잔액 0과 최근 내역 3건(지급 1, 차감 2)을 보여 준다.
    mypage = member_client.get(MYPAGE_PATH)
    assert mypage.status_code == 200
    assert "보유 크레딧 0개" in mypage.text
    assert "최근 3건" in mypage.text
    assert GRANT_MEMO in mypage.text
    assert f"{bid_x_no}-000" in mypage.text
    assert f"{bid_y_no}-000" in mypage.text
    assert "-1" in mypage.text

    # 8. 관리자 조회: 기본 20건 조회에서 원장 합계가 잔액과 같다.
    history = staff_client.get(ADMIN_HISTORY_PATH, params={"user_id": member_id})
    assert history.status_code == 200
    payload = history.json()
    assert payload["balance"] == 0
    assert len(payload["entries"]) == 3
    assert [entry["kind"] for entry in payload["entries"]] == ["spend", "spend", "grant"]
    assert sum(int(entry["delta"]) for entry in payload["entries"]) == payload["balance"]
    assert _ledger_sum(isolated_db, ledger_model, member_id) == payload["balance"]

    # 기본 조회 한도 20건은 21건 이상 쌓인 회원에서 확인한다.
    from src.app.api.v1 import copilot as copilot_api

    default_limit = getattr(copilot_api, "ADMIN_CREDIT_HISTORY_DEFAULT_LIMIT", None)
    assert default_limit == 20
    other = _make_user(isolated_db, "copilot-e2e-limit")
    other_id = int(other.id)
    for index in range(25):
        isolated_db.add(
            ledger_model(
                user_id=other_id,
                kind="grant",
                delta=1,
                source="admin",
                memo=f"한도 확인 {index}",
                idempotency_key=f"e2e-limit-{index}",
                created_at=utcnow(),
            )
        )
    isolated_db.commit()
    limited = staff_client.get(ADMIN_HISTORY_PATH, params={"user_id": other_id})
    assert limited.status_code == 200
    assert limited.json()["balance"] == 25
    assert len(limited.json()["entries"]) == 20

    # 9. 플래그를 끄면 크레딧 분기 없이 기존 동작으로 돌아간다.
    monkeypatch.setattr(settings, "COPILOT_CREDITS_ENABLED", False)
    legacy = member_client.get(PRINT_PATH.format(pk=bid_y_id))
    legacy_detail = legacy.text
    assert legacy.status_code == 403
    assert "text/html" in legacy.headers["content-type"]
    assert QUOTA_TEXT in legacy_detail
    assert "보유 크레딧" not in legacy_detail
    assert "관리자에게 지급을 요청" not in legacy_detail
    member_rows = [row for row in _rows(isolated_db, ledger_model) if row.user_id == member_id]
    assert len(member_rows) == 3
    assert credits.balance(isolated_db, member_id) == 0

    legacy_mypage = member_client.get(MYPAGE_PATH)
    assert legacy_mypage.status_code == 200
    assert "보유 크레딧" not in legacy_mypage.text


def test_generation_failure_refunds_credit(
    isolated_db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """차감 뒤 보고서 렌더가 실패하면 환불 행으로 원장 순변화가 0이 된다."""
    ledger_model = _ledger_model()
    credits = _credits_module()

    _enable_credits(monkeypatch)
    _set_deep_report_paid(monkeypatch)
    _seed_free_plan(isolated_db, quota=0)
    _seed_interval(isolated_db)
    member, member_client = _seed_member(isolated_db)
    staff_client = _seed_staff(isolated_db)
    bid = _seed_bid(isolated_db, "R26BK00000021")
    member_id = int(member.id)
    bid_id = int(bid.id)
    _grant(staff_client, user_id=member_id, units=2, key=f"{GRANT_KEY}-refund")

    def _explode(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("응답 렌더 실패")

    monkeypatch.setattr("src.app.api.ui._render", _explode)

    with pytest.raises(RuntimeError):
        member_client.get(PRINT_PATH.format(pk=bid_id))

    spends = _rows(isolated_db, ledger_model, kind="spend")
    refunds = _rows(isolated_db, ledger_model, kind="refund")
    assert len(spends) == 1
    assert len(refunds) == 1
    assert refunds[0].ref_ledger_id == spends[0].id
    assert refunds[0].delta == 1
    assert credits.balance(isolated_db, member_id) == 2
    assert _ledger_sum(isolated_db, ledger_model, member_id) == 2
