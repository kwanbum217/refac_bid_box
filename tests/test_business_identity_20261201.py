"""AI 입찰 코파일럿 4단계 사업자번호 등록 시험.

정본: `docs/design/ai_bid_copilot_stages_design_20261130.md` 8.1,
결정 D4-1(암호화 저장), D4-2(국세청 상태조회 우선).

- 평문은 DB·응답·템플릿에 남지 않고 암호문과 조회용 해시만 저장된다.
- 같은 번호를 다시 등록하면 해시가 같고 행은 1개다.
- 체크섬 무효·다른 회원 중복·키 미설정은 저장하지 않는다.
- 국세청 상태조회가 계속사업자면 verified, 휴·폐업이면 미확인으로 저장한다.
- 마이페이지 화면은 200, 비로그인 303, CSRF 없는 POST 403 이다.

기준 코드에는 신원 서비스와 화면이 없으므로 각 시험이 단언 실패한다.
운영 DB·Redis·네트워크를 쓰지 않는다.
"""

from __future__ import annotations

import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from src.app.core.security import SESSION_COOKIE_NAME, create_session, make_password
from src.app.core.timeutil import utcnow
from src.app.main import app
from src.app.models.accounts import CustomUser
from src.app.models.business import AccountBusinessIdentity
from tests.test_csrf import csrf_form

BUSINESS_URL = "/accounts/mypage/business/"
MYPAGE_URL = "/accounts/mypage/"
LOGIN_URL = "/accounts/login/"
VALID_BIZNO = "1234567891"
OTHER_VALID_BIZNO = "2208162517"
INVALID_CHECKSUM_BIZNO = "1234567890"
VALID_BIZNO_DASHED = "123-45-67891"
MASKED_VALID_BIZNO = "123-45-*****"


def _create_user(db, *, username: str) -> CustomUser:
    user = CustomUser(
        username=username,
        password=make_password("pw-business-1234"),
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


@pytest.fixture
def user(isolated_db) -> CustomUser:
    return _create_user(isolated_db, username="bizno-a")


@pytest.fixture
def api_client(user) -> TestClient:
    return _auth_client(user)


@pytest.fixture
def encryption_key(monkeypatch) -> str:
    """시험용 Fernet 키. 실제 키 값을 코드에 두지 않는다."""
    from src.app.core.config import settings

    key = Fernet.generate_key().decode("ascii")
    monkeypatch.setattr(settings, "BIZNO_ENCRYPTION_KEY", key)
    monkeypatch.setattr(settings, "NTS_BIZ_STATUS_SERVICE_KEY", "")
    return key


def _register(db, user_id: int, bizno_text: str = VALID_BIZNO, *, client=None):
    from src.app.services.business.identity import register_bizno

    return register_bizno(db, user_id=user_id, bizno_text=bizno_text, now=utcnow(), client=client)


def _nts_client(status_code: str, status_label: str) -> httpx.Client:
    """국세청 상태조회 성공 응답 1건을 돌려주는 시험 클라이언트."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "status_code": "OK",
                "data": [
                    {
                        "b_no": VALID_BIZNO,
                        "b_stt_cd": status_code,
                        "b_stt": status_label,
                        "tax_type": "일반과세자",
                        "end_dt": "",
                    }
                ],
            },
        )

    return httpx.Client(transport=httpx.MockTransport(handler))


# --------------------------------------------------------------------------- #
# 서비스 계약
# --------------------------------------------------------------------------- #


def test_register_stores_ciphertext_and_lookup_hash(isolated_db, user, encryption_key) -> None:
    from src.app.services.business.identity import mask_bizno

    result = _register(isolated_db, user.id, VALID_BIZNO_DASHED)
    row = isolated_db.query(AccountBusinessIdentity).one()

    assert result.saved is True
    assert result.verified is False
    assert result.reason is None
    assert result.masked == MASKED_VALID_BIZNO
    assert mask_bizno(VALID_BIZNO) == MASKED_VALID_BIZNO
    assert VALID_BIZNO not in row.bizno_ciphertext
    assert row.bizno_ciphertext != VALID_BIZNO
    assert row.bizno_hash != VALID_BIZNO
    assert len(row.bizno_hash) == 64
    assert row.method == "checksum"
    assert row.verified is False
    assert row.verified_at is None
    assert Fernet(encryption_key.encode("ascii")).decrypt(row.bizno_ciphertext.encode()) == (
        VALID_BIZNO.encode()
    )


def test_re_registration_keeps_single_row_and_same_hash(isolated_db, user, encryption_key) -> None:
    from src.app.services.business.identity import get_identity

    _register(isolated_db, user.id, VALID_BIZNO_DASHED)
    first_hash = get_identity(isolated_db, user.id).bizno_hash
    _register(isolated_db, user.id, VALID_BIZNO)
    second = get_identity(isolated_db, user.id)

    assert isolated_db.query(AccountBusinessIdentity).count() == 1
    assert second.bizno_hash == first_hash


def test_duplicate_number_owned_by_other_user_is_rejected(
    isolated_db, user, encryption_key
) -> None:
    other = _create_user(isolated_db, username="bizno-b")
    _register(isolated_db, user.id)

    result = _register(isolated_db, other.id)

    assert result.saved is False
    assert result.reason == "duplicate"
    assert isolated_db.query(AccountBusinessIdentity).count() == 1
    assert isolated_db.query(AccountBusinessIdentity).one().user_id == user.id


def test_invalid_checksum_and_format_are_rejected(isolated_db, user, encryption_key) -> None:
    for text in (INVALID_CHECKSUM_BIZNO, "12345", "F123456789", ""):
        result = _register(isolated_db, user.id, text)
        assert result.saved is False
        assert result.reason == "invalid"
    assert isolated_db.query(AccountBusinessIdentity).count() == 0


def test_registration_disabled_without_key(isolated_db, user, monkeypatch) -> None:
    from src.app.core.config import settings
    from src.app.services.business.identity import is_registration_enabled

    monkeypatch.setattr(settings, "BIZNO_ENCRYPTION_KEY", "")

    result = _register(isolated_db, user.id)

    assert is_registration_enabled() is False
    assert result.saved is False
    assert result.reason == "disabled"
    assert isolated_db.query(AccountBusinessIdentity).count() == 0


def test_nts_continued_business_is_verified(isolated_db, user, encryption_key, monkeypatch) -> None:
    from src.app.core.config import settings

    monkeypatch.setattr(settings, "NTS_BIZ_STATUS_SERVICE_KEY", "test-nts-key")
    client = _nts_client("01", "계속사업자")
    try:
        result = _register(isolated_db, user.id, client=client)
    finally:
        client.close()
    row = isolated_db.query(AccountBusinessIdentity).one()

    assert result.saved is True
    assert result.verified is True
    assert result.reason is None
    assert row.verified is True
    assert row.method == "api"
    assert row.verified_at is not None


@pytest.mark.parametrize(
    ("status_code", "status_label"),
    [("02", "휴업자"), ("03", "폐업자")],
)
def test_nts_closed_business_saved_unverified(
    isolated_db, user, encryption_key, monkeypatch, status_code, status_label
) -> None:
    from src.app.core.config import settings

    monkeypatch.setattr(settings, "NTS_BIZ_STATUS_SERVICE_KEY", "test-nts-key")
    client = _nts_client(status_code, status_label)
    try:
        result = _register(isolated_db, user.id, client=client)
    finally:
        client.close()
    row = isolated_db.query(AccountBusinessIdentity).one()

    assert result.saved is True
    assert result.verified is False
    assert result.reason == "closed"
    assert row.verified is False
    assert row.verified_at is None
    assert row.method == "api"


def test_nts_failure_falls_back_to_checksum(isolated_db, user, encryption_key, monkeypatch) -> None:
    from src.app.core.config import settings
    from src.app.services.business import nts_client

    monkeypatch.setattr(settings, "NTS_BIZ_STATUS_SERVICE_KEY", "test-nts-key")
    monkeypatch.setattr(nts_client, "_sleep", lambda seconds: None)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"status_code": "ERROR"})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    try:
        result = _register(isolated_db, user.id, client=client)
    finally:
        client.close()
    row = isolated_db.query(AccountBusinessIdentity).one()

    assert result.saved is True
    assert result.verified is False
    assert result.reason is None
    assert row.verified is False
    assert row.method == "checksum"


def test_get_user_bizno_round_trip_and_delete(
    isolated_db, user, encryption_key, monkeypatch
) -> None:
    from src.app.core.config import settings
    from src.app.services.business.identity import delete_bizno, get_user_bizno

    _register(isolated_db, user.id)

    assert get_user_bizno(isolated_db, user.id) == VALID_BIZNO
    assert delete_bizno(isolated_db, user.id) is True
    assert delete_bizno(isolated_db, user.id) is False
    assert get_user_bizno(isolated_db, user.id) is None

    _register(isolated_db, user.id)
    monkeypatch.setattr(settings, "BIZNO_ENCRYPTION_KEY", "")
    assert get_user_bizno(isolated_db, user.id) is None


# --------------------------------------------------------------------------- #
# 마이페이지 화면
# --------------------------------------------------------------------------- #


def test_business_page_registers_masked_number(
    api_client, isolated_db, user, encryption_key
) -> None:
    page = api_client.get(BUSINESS_URL)
    assert page.status_code == 200
    assert "사업자등록번호" in page.text

    form = csrf_form(
        api_client, BUSINESS_URL, {"action": "bizno_save", "bizno": VALID_BIZNO_DASHED}
    )
    response = api_client.post(BUSINESS_URL, data=form, follow_redirects=True)

    assert response.status_code == 200
    assert "등록했습니다" in response.text
    assert MASKED_VALID_BIZNO in response.text
    assert VALID_BIZNO not in response.text
    assert VALID_BIZNO_DASHED not in response.text
    assert isolated_db.query(AccountBusinessIdentity).count() == 1


def test_business_page_rejects_invalid_and_shows_message(
    api_client, isolated_db, user, encryption_key
) -> None:
    form = csrf_form(
        api_client,
        BUSINESS_URL,
        {"action": "bizno_save", "bizno": INVALID_CHECKSUM_BIZNO},
    )
    response = api_client.post(BUSINESS_URL, data=form, follow_redirects=True)

    assert response.status_code == 200
    assert "형식이 올바르지 않습니다" in response.text
    assert isolated_db.query(AccountBusinessIdentity).count() == 0


def test_business_page_rejects_other_users_number(
    api_client, isolated_db, user, encryption_key
) -> None:
    other = _create_user(isolated_db, username="bizno-c")
    _register(isolated_db, other.id)

    form = csrf_form(api_client, BUSINESS_URL, {"action": "bizno_save", "bizno": VALID_BIZNO})
    response = api_client.post(BUSINESS_URL, data=form, follow_redirects=True)

    assert "이미 다른 회원이 등록한" in response.text
    assert isolated_db.query(AccountBusinessIdentity).count() == 1


def test_business_page_shows_disabled_notice(api_client, monkeypatch) -> None:
    from src.app.core.config import settings

    monkeypatch.setattr(settings, "BIZNO_ENCRYPTION_KEY", "")

    page = api_client.get(BUSINESS_URL)

    assert page.status_code == 200
    assert "관리자 설정 전이라 등록할 수 없습니다" in page.text


def test_business_page_deletes_number(api_client, isolated_db, user, encryption_key) -> None:
    _register(isolated_db, user.id)

    page = api_client.get(BUSINESS_URL)
    assert MASKED_VALID_BIZNO in page.text

    form = csrf_form(api_client, BUSINESS_URL, {"action": "bizno_delete"})
    response = api_client.post(BUSINESS_URL, data=form, follow_redirects=True)

    assert response.status_code == 200
    assert "삭제했습니다" in response.text
    assert isolated_db.query(AccountBusinessIdentity).count() == 0


def test_mypage_links_to_business_page(api_client) -> None:
    page = api_client.get(MYPAGE_URL)

    assert page.status_code == 200
    assert BUSINESS_URL in page.text


def test_business_page_redirects_anonymous(client) -> None:
    for response in (
        client.get(BUSINESS_URL, follow_redirects=False),
        client.post(BUSINESS_URL, data={}, follow_redirects=False),
    ):
        assert response.status_code == 303
        assert response.headers["location"].startswith(LOGIN_URL)


def test_business_post_requires_csrf(api_client, isolated_db, user, encryption_key) -> None:
    response = api_client.post(
        BUSINESS_URL,
        data={"action": "bizno_save", "bizno": VALID_BIZNO},
    )

    assert response.status_code == 403
    assert isolated_db.query(AccountBusinessIdentity).count() == 0
