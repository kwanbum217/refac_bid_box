"""AI 입찰 코파일럿 2단계 보유 면허·공공 실적 자기 신고 시험.

정본: `docs/design/ai_bid_copilot_stages_design_20261130.md` 6.3.

- 보유 면허가 1건 이상이면 01 카드가 관심 업종 대신 보유 면허로 판정하고
  `basis.user_basis` 가 `held_licenses`, 고지가 사용자 신고 기준으로 바뀐다.
- 보유 면허가 없으면 기존 관심 업종 기준을 유지한다.
- 실적은 최근 3년 건수만 01 카드 실적 항목에 표시한다.
- 마이페이지 화면은 등록·삭제를 처리하고, 비로그인 리다이렉트와 CSRF 거부,
  다른 회원 행 삭제 거부를 지킨다.

기준 코드에는 자기 신고 서비스와 화면이 없으므로 각 시험이 단언 실패한다.
운영 DB·Redis·Docker 를 쓰지 않는다.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient

from src.app.core.security import SESSION_COOKIE_NAME, create_session, make_password
from src.app.core.timeutil import kst_now, utcnow
from src.app.main import app
from src.app.models.accounts import CustomUser
from src.app.models.bid_restrictions import (
    BidAnnouncementLicenseLimit,
    BidAnnouncementParticipationRegion,
)
from src.app.models.bids import BidAnnouncement
from src.app.models.copilot import AccountHeldLicense, AccountPerformanceRecord
from src.app.services.bid_preferences import save_bid_preferences
from tests.test_csrf import csrf_form

INTEREST_CODE = "1172"
HELD_CODE = "1164"
USER_REGION = "seoul"
NOTICE_NO = "R26BK00000001"
NOTICE_ORD = "000"
LICENSES_URL = "/accounts/mypage/licenses/"
LOGIN_URL = "/accounts/login/"


def _create_user(db, *, username: str) -> CustomUser:
    user = CustomUser(
        username=username,
        password=make_password("pw-self-report-1234"),
        email=f"{username}@example.com",
        nickname=username,
        is_active=True,
        is_staff=False,
        is_superuser=False,
        date_joined=utcnow(),
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def _auth_client(user: CustomUser) -> TestClient:
    token = create_session(user.id, user.username)
    return TestClient(app, cookies={SESSION_COOKIE_NAME: token})


def _seed_notice(db, *, license_name: str | None = "경비업/1164") -> None:
    now = utcnow()
    row = BidAnnouncement(
        bid_ntce_no=NOTICE_NO,
        bid_ntce_ord=NOTICE_ORD,
        bid_ntce_nm="경비 용역",
        dminstt_nm="서울특별시교육청",
        category="Servc",
        presmpt_prce=100_000_000,
        base_amount=100_000_000,
        bid_ntce_dt=now,
        bid_clse_dt=now + timedelta(days=7),
        collected_at=now,
        raw_data={"sucsfbidLwltRate": "87.745"},
    )
    db.add(row)
    if license_name is not None:
        db.add(
            BidAnnouncementLicenseLimit(
                bid_ntce_no=NOTICE_NO,
                bid_ntce_ord=NOTICE_ORD,
                lmt_grp_no="1",
                lmt_sno="1",
                lcns_lmt_nm=license_name,
                permsn_indstryty_list=None,
            )
        )
    db.add(
        BidAnnouncementParticipationRegion(
            bid_ntce_no=NOTICE_NO,
            bid_ntce_ord=NOTICE_ORD,
            lmt_sno="1",
            prtcpt_psbl_rgn_nm="서울특별시",
        )
    )
    db.commit()


def _add_held_license(db, user: CustomUser, code: str = HELD_CODE) -> AccountHeldLicense:
    row = AccountHeldLicense(
        user_id=user.id,
        license_code=code,
        license_name="경비업",
        registered_on=date(2024, 3, 2),
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def _add_performance(
    db,
    user: CustomUser,
    *,
    end_date: date | None,
    start_date: date | None = None,
    title: str = "청사 경비 용역",
) -> AccountPerformanceRecord:
    row = AccountPerformanceRecord(
        user_id=user.id,
        category="Servc",
        title=title,
        client_name="서울특별시교육청",
        contract_amount=120_000_000,
        start_date=start_date,
        end_date=end_date,
        is_public_sector=True,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


@pytest.fixture
def user(isolated_db) -> CustomUser:
    account = _create_user(isolated_db, username="self-report-a")
    save_bid_preferences(isolated_db, account.id, [INTEREST_CODE], USER_REGION)
    isolated_db.commit()
    return account


@pytest.fixture
def api_client(user) -> TestClient:
    return _auth_client(user)


def _cards(user: CustomUser) -> dict[str, Any]:
    client = _auth_client(user)
    response = client.get(f"/api/v1/copilot/notices/{NOTICE_NO}/cards?ord={NOTICE_ORD}")
    assert response.status_code == 200
    return response.json()


def _qualification_card(payload: dict[str, Any]) -> dict[str, Any]:
    return next(card for card in payload["cards"] if card["card"] == "qualification")


def _performance_item(card: dict[str, Any]) -> dict[str, Any]:
    return next(item for item in card["items"] if item["key"] == "performance")


# --------------------------------------------------------------------------- #
# 01 판정 기준 전환
# --------------------------------------------------------------------------- #


def test_interest_basis_stays_without_held_license(api_client, isolated_db, user) -> None:
    _seed_notice(isolated_db)

    payload = _cards(user)
    card = _qualification_card(payload)

    assert card["verdict"]["code"] == "NO_GO"
    assert card["basis"]["user_basis"] == "interest_licenses"
    assert card["notices"][0] == "관심 업종 기준 판정입니다. 보유 면허를 등록하면 정확해집니다."
    assert _performance_item(card)["text"] == "신고 실적 0건(최근 3년)"

    summary = api_client.get(f"/api/v1/copilot/notices/{NOTICE_NO}/summary?ord={NOTICE_ORD}").json()
    qualification_line = next(line for line in summary["lines"] if line["key"] == "qualification")
    assert "관심 업종 기준" in qualification_line["text"]


def test_held_license_switches_judgment_basis(api_client, isolated_db, user) -> None:
    _seed_notice(isolated_db)
    _add_held_license(isolated_db, user)

    payload = _cards(user)
    card = _qualification_card(payload)

    assert card["verdict"]["code"] == "GO_SCOPE"
    assert card["verdict"]["label"] == "면허·지역 충족"
    assert card["basis"]["user_basis"] == "held_licenses"
    assert card["notices"][0] == "사용자 신고 기준 판정입니다. 신고한 보유 면허로 판정했습니다."
    assert _performance_item(card)["status"] == "unknown"

    summary = api_client.get(f"/api/v1/copilot/notices/{NOTICE_NO}/summary?ord={NOTICE_ORD}").json()
    qualification_line = next(line for line in summary["lines"] if line["key"] == "qualification")
    assert "보유 면허 기준" in qualification_line["text"]


def test_recent_performance_count_marks_three_year_boundary(api_client, isolated_db, user) -> None:
    _seed_notice(isolated_db)
    _add_held_license(isolated_db, user)
    cutoff = kst_now().date() - timedelta(days=365 * 3)
    _add_performance(isolated_db, user, end_date=cutoff, title="경계 안 실적")
    _add_performance(isolated_db, user, end_date=cutoff - timedelta(days=1), title="경계 밖 실적")
    _add_performance(isolated_db, user, end_date=None, start_date=None, title="기간 없는 실적")

    other = _create_user(isolated_db, username="self-report-other")
    _add_performance(isolated_db, other, end_date=cutoff, title="다른 회원 실적")

    card = _qualification_card(_cards(user))

    assert _performance_item(card)["text"] == "신고 실적 1건(최근 3년)"


# --------------------------------------------------------------------------- #
# 마이페이지 화면
# --------------------------------------------------------------------------- #


def test_mypage_licenses_page_lists_and_registers_license(api_client, isolated_db, user) -> None:
    existing = _add_held_license(isolated_db, user)

    page = api_client.get(LICENSES_URL)
    assert page.status_code == 200
    assert "보유 면허" in page.text
    assert existing.license_name in page.text
    assert "신고 실적 0건(최근 3년)" in page.text

    form = csrf_form(
        api_client,
        LICENSES_URL,
        {
            "action": "license_add",
            "license_code": "1172",
            "license_name": "근로자파견사업",
            "registered_on": "2025-01-15",
        },
    )
    response = api_client.post(LICENSES_URL, data=form, follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == LICENSES_URL

    codes = {row.license_code for row in isolated_db.query(AccountHeldLicense).all()}
    assert codes == {"1164", "1172"}

    updated = api_client.get(LICENSES_URL)
    assert "근로자파견사업" in updated.text

    added = (
        isolated_db.query(AccountHeldLicense)
        .filter(AccountHeldLicense.license_code == "1172")
        .one()
    )
    delete_form = csrf_form(
        api_client,
        LICENSES_URL,
        {"action": "license_delete", "record_id": str(added.id)},
    )
    deleted = api_client.post(LICENSES_URL, data=delete_form, follow_redirects=False)
    assert deleted.status_code == 303
    assert isolated_db.get(AccountHeldLicense, added.id) is None


def test_mypage_licenses_registers_and_deletes_performance(api_client, isolated_db, user) -> None:
    form = csrf_form(
        api_client,
        LICENSES_URL,
        {
            "action": "performance_add",
            "category": "Servc",
            "title": "청사 경비 용역",
            "client_name": "서울특별시교육청",
            "contract_amount": "120,000,000",
            "start_date": "2024-01-01",
            "end_date": "2024-12-31",
            "is_public_sector": "1",
        },
    )
    response = api_client.post(LICENSES_URL, data=form, follow_redirects=False)
    assert response.status_code == 303

    rows = isolated_db.query(AccountPerformanceRecord).all()
    assert len(rows) == 1
    assert rows[0].contract_amount == 120_000_000
    assert rows[0].is_public_sector is True
    record_id = rows[0].id

    page = api_client.get(LICENSES_URL)
    assert "신고 실적 1건(최근 3년)" in page.text

    delete_form = csrf_form(
        api_client,
        LICENSES_URL,
        {"action": "performance_delete", "record_id": str(record_id)},
    )
    deleted = api_client.post(LICENSES_URL, data=delete_form, follow_redirects=False)
    assert deleted.status_code == 303
    assert isolated_db.query(AccountPerformanceRecord).count() == 0


def test_mypage_licenses_rejects_invalid_performance(api_client, isolated_db, user) -> None:
    form = csrf_form(
        api_client,
        LICENSES_URL,
        {
            "action": "performance_add",
            "category": "Servc",
            "title": "청사 경비 용역",
            "client_name": "서울특별시교육청",
            "contract_amount": "0",
            "start_date": "2025-01-01",
            "end_date": "2024-01-01",
        },
    )
    response = api_client.post(LICENSES_URL, data=form)

    assert response.status_code == 200
    assert "계약 금액은 0보다 커야 합니다." in response.text
    assert isolated_db.query(AccountPerformanceRecord).count() == 0

    reversed_form = csrf_form(
        api_client,
        LICENSES_URL,
        {
            "action": "performance_add",
            "category": "Servc",
            "title": "청사 경비 용역",
            "client_name": "서울특별시교육청",
            "contract_amount": "120000000",
            "start_date": "2025-01-01",
            "end_date": "2024-01-01",
        },
    )
    reversed_response = api_client.post(LICENSES_URL, data=reversed_form)

    assert reversed_response.status_code == 200
    assert "계약 시작일은 종료일보다 늦을 수 없습니다." in reversed_response.text
    assert isolated_db.query(AccountPerformanceRecord).count() == 0


def test_mypage_licenses_rejects_other_users_records(api_client, isolated_db, user) -> None:
    other = _create_user(isolated_db, username="self-report-b")
    other_license = _add_held_license(isolated_db, other)
    other_record = _add_performance(
        isolated_db, other, end_date=date(2025, 6, 30), title="다른 회원 실적"
    )

    license_form = csrf_form(
        api_client,
        LICENSES_URL,
        {"action": "license_delete", "record_id": str(other_license.id)},
    )
    license_response = api_client.post(LICENSES_URL, data=license_form, follow_redirects=False)
    assert license_response.status_code == 404
    assert license_response.json()["detail"] == "보유 면허를 찾을 수 없습니다."
    assert isolated_db.get(AccountHeldLicense, other_license.id) is not None

    record_form = csrf_form(
        api_client,
        LICENSES_URL,
        {"action": "performance_delete", "record_id": str(other_record.id)},
    )
    record_response = api_client.post(LICENSES_URL, data=record_form, follow_redirects=False)
    assert record_response.status_code == 404
    assert record_response.json()["detail"] == "공공 실적을 찾을 수 없습니다."
    assert isolated_db.get(AccountPerformanceRecord, other_record.id) is not None


def test_mypage_licenses_redirects_anonymous(client) -> None:
    for response in (
        client.get(LICENSES_URL, follow_redirects=False),
        client.post(LICENSES_URL, data={}, follow_redirects=False),
    ):
        assert response.status_code == 303
        assert response.headers["location"].startswith(LOGIN_URL)


def test_mypage_licenses_post_requires_csrf(api_client, isolated_db, user) -> None:
    response = api_client.post(
        LICENSES_URL,
        data={"action": "license_add", "license_code": HELD_CODE},
    )

    assert response.status_code == 403
    assert isolated_db.query(AccountHeldLicense).count() == 0
