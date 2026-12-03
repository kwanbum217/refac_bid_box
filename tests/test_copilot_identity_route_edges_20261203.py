"""코파일럿 회원 사업자번호 등록의 경계 경로 화면(라우트) 시험.

정본: `docs/design/ai_bid_copilot_stages_design_20261130.md` 8.1,
`docs/context/CURRENT_STATE.md`. 서비스 단위 시험
(`tests/test_business_identity_20261201.py`)이 보지 않는 화면 경계를 고정한다.

- 다른 회원이 쓰는 번호를 등록하면 안내 문구가 보이고 행이 생기지 않는다.
- 국세청이 휴·폐업을 알리면 저장하되 화면은 미확인으로 표시한다.
- 국세청의 상태 코드와 라벨이 어긋나거나 한쪽만 비어도 라우트가 현재
  운영 규칙(코드 01 또는 라벨 계속사업자면 확인)대로 판정한다.
- 미확인 회원의 01 카드 제재 판정은 확인 회원과 같다. 카드는 `verified`
  플래그를 읽지 않고 복호화한 사업자번호로만 제재를 판정한다
  (`src/app/services/copilot/cards.py:347`, `:403`).
- 국세청 조회 예외·시간 초과가 등록 500 으로 번지지 않는다.
- 형식 오류는 저장 없이 안내로 끝나고, CSRF 없는 등록·삭제는 403 이다.

국세청 호출은 `identity.fetch_business_status` 바인딩만 바꾸고 등록 서비스와
라우트는 실제 경로를 그대로 지난다. 운영 DB·Redis·네트워크를 쓰지 않는다.
"""

from __future__ import annotations

import importlib
from datetime import date, datetime

import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from src.app.core.security import SESSION_COOKIE_NAME, create_session, make_password
from src.app.core.timeutil import utcnow
from src.app.main import app
from src.app.models.accounts import CustomUser
from src.app.models.bids import BidAnnouncement
from src.app.models.business import AccountBusinessIdentity, G2BSanction
from src.app.services.business.nts_client import BusinessStatus, NTSClientError
from tests.test_csrf import csrf_form

BUSINESS_URL = "/accounts/mypage/business/"
VALID_BIZNO = "1112233443"
OTHER_VALID_BIZNO = "2223344552"
INVALID_CHECKSUM_BIZNO = "1112233444"
NINE_DIGIT_BIZNO = "111223344"
LETTER_BIZNO = "11122abc43"
MASKED_VALID_BIZNO = "111-22-*****"

NOTICE_NO = "R26BK00000002"
CATEGORY = "Servc"
CLOSE_AT = datetime(2026, 12, 20, 18, 0, 0)
NOW = datetime(2026, 12, 3, 10, 0, 0)
SANCTION_START = date(2026, 12, 1)
SANCTION_END = date(2026, 12, 31)


def _create_user(db, *, username: str) -> CustomUser:
    user = CustomUser(
        username=username,
        password=make_password("pw-identity-edge-1234"),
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


def _auth_client(user: CustomUser, *, raise_server_exceptions: bool = True) -> TestClient:
    token = create_session(user.id, user.username)
    return TestClient(
        app,
        cookies={SESSION_COOKIE_NAME: token},
        raise_server_exceptions=raise_server_exceptions,
    )


@pytest.fixture
def encryption_key(monkeypatch) -> str:
    """시험용 Fernet 키. 실제 키 값을 코드에 두지 않는다."""
    from src.app.core.config import settings

    key = Fernet.generate_key().decode("ascii")
    monkeypatch.setattr(settings, "BIZNO_ENCRYPTION_KEY", key)
    monkeypatch.setattr(settings, "NTS_BIZ_STATUS_SERVICE_KEY", "")
    return key


def _register_bizno(db, user_id: int, bizno_text: str):
    from src.app.services.business.identity import register_bizno

    return register_bizno(db, user_id=user_id, bizno_text=bizno_text, now=utcnow())


def _status(bizno: str, status_code: str, status_label: str) -> BusinessStatus:
    return BusinessStatus(
        bizno=bizno,
        status_code=status_code,
        status_label=status_label,
        tax_type=None,
        closed_on=None,
    )


def _patch_nts(monkeypatch, *, bizno: str, status_code: str, status_label: str) -> None:
    from src.app.services.business import identity

    monkeypatch.setattr(
        identity,
        "fetch_business_status",
        lambda biznos, *, client, service_key: [_status(bizno, status_code, status_label)],
    )


# --------------------------------------------------------------------------- #
# 1. 중복 번호 등록
# --------------------------------------------------------------------------- #


def test_duplicate_number_route_shows_message_without_plaintext(
    isolated_db, encryption_key
) -> None:
    owner = _create_user(isolated_db, username="edge-owner")
    intruder = _create_user(isolated_db, username="edge-intruder")
    owner_id, intruder_id = owner.id, intruder.id
    _register_bizno(isolated_db, owner_id, VALID_BIZNO)

    client = _auth_client(intruder)
    form = csrf_form(client, BUSINESS_URL, {"action": "bizno_save", "bizno": VALID_BIZNO})
    response = client.post(BUSINESS_URL, data=form, follow_redirects=True)

    assert response.status_code == 200
    assert "이미 다른 회원이 등록한 사업자등록번호입니다." in response.text
    assert isolated_db.query(AccountBusinessIdentity).filter_by(user_id=owner_id).count() == 1
    assert isolated_db.query(AccountBusinessIdentity).filter_by(user_id=intruder_id).count() == 0
    assert VALID_BIZNO not in response.text
    assert "111-22-***" not in response.text


# --------------------------------------------------------------------------- #
# 2. 휴·폐업(미확인) 등록 화면
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("status_code", "status_label"),
    [("02", "휴업자"), ("03", "폐업자")],
)
def test_closed_business_route_saves_and_shows_unverified(
    isolated_db, encryption_key, monkeypatch, status_code: str, status_label: str
) -> None:
    from src.app.core.config import settings

    monkeypatch.setattr(settings, "NTS_BIZ_STATUS_SERVICE_KEY", "test-nts-key")
    _patch_nts(monkeypatch, bizno=VALID_BIZNO, status_code=status_code, status_label=status_label)
    user = _create_user(isolated_db, username="edge-closed")
    user_id = user.id

    client = _auth_client(user)
    form = csrf_form(client, BUSINESS_URL, {"action": "bizno_save", "bizno": VALID_BIZNO})
    response = client.post(BUSINESS_URL, data=form, follow_redirects=True)

    assert response.status_code == 200
    assert "휴업·폐업 상태로 확인되어 저장했습니다" in response.text
    assert "미확인" in response.text
    assert '<span class="font-bold text-emerald-700">확인 완료</span>' not in response.text
    assert MASKED_VALID_BIZNO in response.text
    assert VALID_BIZNO not in response.text

    row = isolated_db.query(
        AccountBusinessIdentity.user_id,
        AccountBusinessIdentity.verified,
        AccountBusinessIdentity.verified_at,
        AccountBusinessIdentity.method,
    ).one()
    assert row.user_id == user_id
    assert row.verified is False
    assert row.verified_at is None
    assert row.method == "api"


# --------------------------------------------------------------------------- #
# 2-1. 국세청 코드·라벨이 어긋난 쌍
# --------------------------------------------------------------------------- #


# 운영 판정은 `status_code == "01" or status_label == "계속사업자"` 다
# (`src/app/services/business/identity.py:132-133`). 국세청 응답의 `b_stt_cd` 와
# `b_stt` 는 독립 필드라 한쪽만 오거나 서로 어긋날 수 있다
# (`src/app/services/business/nts_client.py:134-137`). 조건 한쪽을 지우는 변이가
# 살아남지 않도록, 코드·라벨을 일부러 어긋나게 준 쌍을 실제 라우트로 흘린다.
@pytest.mark.parametrize(
    ("status_code", "status_label", "expected_verified", "expected_method", "expected_notice"),
    [
        ("01", "", True, "api", "사업자등록번호를 등록했습니다."),
        ("", "계속사업자", True, "api", "사업자등록번호를 등록했습니다."),
        ("01", "휴업자", True, "api", "사업자등록번호를 등록했습니다."),
        ("02", "계속사업자", True, "api", "사업자등록번호를 등록했습니다."),
        ("02", "", False, "api", "휴업·폐업 상태로 확인되어 저장했습니다"),
        ("03", "폐업자", False, "api", "휴업·폐업 상태로 확인되어 저장했습니다"),
        ("", "", False, "checksum", "사업자등록번호를 등록했습니다."),
    ],
    ids=[
        "code-only-continued",
        "label-only-continued",
        "continued-code-with-closed-label",
        "closed-code-with-continued-label",
        "closed-code-empty-label",
        "closed-pair",
        "blank-pair-falls-back",
    ],
)
def test_divergent_status_pairs_route_judgment(
    isolated_db,
    encryption_key,
    monkeypatch,
    status_code: str,
    status_label: str,
    expected_verified: bool,
    expected_method: str,
    expected_notice: str,
) -> None:
    from src.app.core.config import settings
    from src.app.services.business import identity

    monkeypatch.setattr(settings, "NTS_BIZ_STATUS_SERVICE_KEY", "test-nts-key")
    _patch_nts(monkeypatch, bizno=VALID_BIZNO, status_code=status_code, status_label=status_label)
    user = _create_user(isolated_db, username="edge-divergent")

    client = _auth_client(user)
    form = csrf_form(client, BUSINESS_URL, {"action": "bizno_save", "bizno": VALID_BIZNO})
    response = client.post(BUSINESS_URL, data=form, follow_redirects=True)

    assert response.status_code == 200
    assert expected_notice in response.text
    assert MASKED_VALID_BIZNO in response.text
    assert VALID_BIZNO not in response.text
    if expected_verified:
        assert '<span class="font-bold text-emerald-700">확인 완료</span>' in response.text
        assert '<span class="font-bold text-amber-700">미확인</span>' not in response.text
    else:
        assert '<span class="font-bold text-amber-700">미확인</span>' in response.text
        assert '<span class="font-bold text-emerald-700">확인 완료</span>' not in response.text

    row = isolated_db.query(
        AccountBusinessIdentity.verified,
        AccountBusinessIdentity.verified_at,
        AccountBusinessIdentity.method,
    ).one()
    assert row.verified is expected_verified
    assert (row.verified_at is not None) is expected_verified
    assert row.method == expected_method

    stored = identity.get_user_bizno(isolated_db, user.id)
    assert stored == VALID_BIZNO


# --------------------------------------------------------------------------- #
# 3. 미확인 회원의 01 카드 제재 판정
# --------------------------------------------------------------------------- #


def _seed_notice(db) -> None:
    from src.app.models.bid_restrictions import (
        BidAnnouncementLicenseLimit,
        BidAnnouncementParticipationRegion,
    )

    db.add(
        BidAnnouncement(
            bid_ntce_no=NOTICE_NO,
            bid_ntce_ord="000",
            bid_ntce_nm="경비 용역",
            dminstt_nm="서울특별시교육청",
            category=CATEGORY,
            presmpt_prce=100_000_000,
            base_amount=100_000_000,
            bid_ntce_dt=NOW,
            bid_clse_dt=CLOSE_AT,
            collected_at=utcnow(),
            raw_data={},
        )
    )
    db.add(
        BidAnnouncementLicenseLimit(
            bid_ntce_no=NOTICE_NO,
            bid_ntce_ord="000",
            lmt_grp_no="1",
            lmt_sno="1",
            lcns_lmt_nm="경비업/1164",
            permsn_indstryty_list=None,
        )
    )
    db.add(
        BidAnnouncementParticipationRegion(
            bid_ntce_no=NOTICE_NO,
            bid_ntce_ord="000",
            lmt_sno="1",
            prtcpt_psbl_rgn_nm="서울특별시",
        )
    )
    db.commit()


def _seed_sanction(db, bizno: str) -> None:
    db.add(
        G2BSanction(
            bizno=bizno,
            corp_name="테스트 주식회사",
            sanction_type="입찰참가자격 제한",
            start_date=SANCTION_START,
            end_date=SANCTION_END,
            reason="시험 데이터",
            source_ref=f"{bizno}:{SANCTION_START.isoformat()}:2026-12-03",
            fetched_at=utcnow(),
        )
    )
    db.commit()


def _load_qualification(db, user_id: int, monkeypatch) -> dict:
    from src.app.services.bid_preferences import save_bid_preferences

    save_bid_preferences(db, user_id, ["1164"], "seoul")
    db.commit()
    cards = importlib.import_module("src.app.services.copilot.cards")
    monkeypatch.setattr(
        cards, "request_collection", lambda *args, **kwargs: "queued", raising=False
    )
    payload = cards.load_cards(db, NOTICE_NO, "000", user_id=user_id, now=NOW, redis=None)
    assert payload is not None
    return next(card for card in payload["cards"] if card["card"] == "qualification")


def _sanction_item(qualification: dict) -> dict:
    return next(item for item in qualification["items"] if item["key"] == "sanction")


def test_unverified_member_gets_same_sanction_judgment_as_verified(
    isolated_db, encryption_key, monkeypatch
) -> None:
    from src.app.core.config import settings
    from src.app.services.business import identity

    monkeypatch.setattr(settings, "NTS_BIZ_STATUS_SERVICE_KEY", "test-nts-key")
    verified_user = _create_user(isolated_db, username="edge-verified")
    closed_user = _create_user(isolated_db, username="edge-unverified")

    _patch_nts(monkeypatch, bizno=VALID_BIZNO, status_code="01", status_label="계속사업자")
    _register_bizno(isolated_db, verified_user.id, VALID_BIZNO)
    _patch_nts(monkeypatch, bizno=OTHER_VALID_BIZNO, status_code="03", status_label="폐업자")
    _register_bizno(isolated_db, closed_user.id, OTHER_VALID_BIZNO)

    verified_row = identity.get_identity(isolated_db, verified_user.id)
    closed_row = identity.get_identity(isolated_db, closed_user.id)
    assert verified_row is not None
    assert verified_row.verified is True
    assert closed_row is not None
    assert closed_row.verified is False

    _seed_notice(isolated_db)
    _seed_sanction(isolated_db, VALID_BIZNO)
    _seed_sanction(isolated_db, OTHER_VALID_BIZNO)

    verified_qualification = _load_qualification(isolated_db, verified_user.id, monkeypatch)
    closed_qualification = _load_qualification(isolated_db, closed_user.id, monkeypatch)
    verified_sanction = _sanction_item(verified_qualification)
    closed_sanction = _sanction_item(closed_qualification)

    assert verified_sanction["status"] == "fail"
    assert closed_sanction["status"] == "fail"
    # Q-25(d66c622f) 이후 미확인 회원은 판정 값은 같고 안내 문장만 덧붙습니다.
    assert closed_sanction["text"] == (
        f"{verified_sanction['text']} · 국세청 상태조회에서 계속사업자로 확인되지 않은 번호"
    )
    assert closed_qualification["verdict"] == verified_qualification["verdict"]
    assert closed_qualification["verdict"]["code"] == "NO_GO"
    assert closed_sanction["evidence"][0]["ref"] == "222-33-*****"
    assert VALID_BIZNO not in str(closed_sanction)
    assert OTHER_VALID_BIZNO not in str(closed_sanction)


# --------------------------------------------------------------------------- #
# 4. 국세청 조회 예외·시간 초과
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "error",
    [NTSClientError("국세청 응답 오류"), httpx.ReadTimeout("시간 초과")],
    ids=["client-error", "timeout"],
)
def test_nts_exception_does_not_break_registration_route(
    isolated_db, encryption_key, monkeypatch, error
) -> None:
    from src.app.core.config import settings
    from src.app.services.business import identity

    monkeypatch.setattr(settings, "NTS_BIZ_STATUS_SERVICE_KEY", "test-nts-key")

    def _raise(biznos, *, client, service_key):
        raise error

    monkeypatch.setattr(identity, "fetch_business_status", _raise)
    user = _create_user(isolated_db, username="edge-nts-fail")

    client = _auth_client(user, raise_server_exceptions=False)
    form = csrf_form(client, BUSINESS_URL, {"action": "bizno_save", "bizno": VALID_BIZNO})
    response = client.post(BUSINESS_URL, data=form, follow_redirects=True)

    assert response.status_code == 200
    assert "등록했습니다" in response.text
    assert MASKED_VALID_BIZNO in response.text
    assert VALID_BIZNO not in response.text

    row = isolated_db.query(AccountBusinessIdentity.verified, AccountBusinessIdentity.method).one()
    assert row.verified is False
    assert row.method == "checksum"


# --------------------------------------------------------------------------- #
# 5. 형식 오류
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "bizno_text",
    [INVALID_CHECKSUM_BIZNO, NINE_DIGIT_BIZNO, LETTER_BIZNO],
    ids=["checksum", "nine-digit", "letters"],
)
def test_malformed_number_route_shows_error_without_saving(
    isolated_db, encryption_key, bizno_text: str
) -> None:
    user = _create_user(isolated_db, username="edge-malformed")
    client = _auth_client(user)

    form = csrf_form(client, BUSINESS_URL, {"action": "bizno_save", "bizno": bizno_text})
    response = client.post(BUSINESS_URL, data=form, follow_redirects=True)

    assert response.status_code == 200
    assert "형식이 올바르지 않습니다" in response.text
    assert bizno_text not in response.text
    assert isolated_db.query(AccountBusinessIdentity).count() == 0


# --------------------------------------------------------------------------- #
# 6. CSRF 없는 등록·삭제
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("submitted_token", [None, "forged-token"])
def test_register_and_delete_without_csrf_are_rejected(
    isolated_db, encryption_key, submitted_token
) -> None:
    user = _create_user(isolated_db, username="edge-csrf")
    user_id = user.id
    _register_bizno(isolated_db, user_id, VALID_BIZNO)
    client = _auth_client(user)

    register_data = {"action": "bizno_save", "bizno": OTHER_VALID_BIZNO}
    delete_data = {"action": "bizno_delete"}
    if submitted_token is not None:
        register_data["csrf_token"] = submitted_token
        delete_data["csrf_token"] = submitted_token

    register_response = client.post(BUSINESS_URL, data=register_data)
    delete_response = client.post(BUSINESS_URL, data=delete_data)

    assert register_response.status_code == 403
    assert delete_response.status_code == 403
    assert isolated_db.query(AccountBusinessIdentity).filter_by(user_id=user_id).count() == 1


# --------------------------------------------------------------------------- #
# 7. 암호화 키가 없을 때(등록 비활성) 안내
# --------------------------------------------------------------------------- #


def test_disabled_registration_route_shows_setting_notice_without_saving(
    isolated_db, monkeypatch
) -> None:
    from src.app.core.config import settings

    monkeypatch.setattr(settings, "BIZNO_ENCRYPTION_KEY", "")
    user = _create_user(isolated_db, username="edge-disabled")
    client = _auth_client(user)

    page = client.get(BUSINESS_URL)
    assert page.status_code == 200
    assert "관리자 설정 전이라 등록할 수 없습니다." in page.text
    assert 'name="action" value="bizno_save"' not in page.text

    form = csrf_form(client, BUSINESS_URL, {"action": "bizno_save", "bizno": VALID_BIZNO})
    response = client.post(BUSINESS_URL, data=form, follow_redirects=True)

    assert response.status_code == 200
    assert "관리자 설정 전이라 등록할 수 없습니다." in response.text
    assert VALID_BIZNO not in response.text
    assert isolated_db.query(AccountBusinessIdentity).count() == 0
