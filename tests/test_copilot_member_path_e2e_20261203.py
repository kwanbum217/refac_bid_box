"""코파일럿 4단계 실회원 경로 연결 시험.

R-15 조사(`docs/analysis/copilot_sanction_cases_20261203.md` 5장 F4)는
`BIZNO_ENCRYPTION_KEY` 미설정으로 회원 사업자번호 저장·복호화·정규화를 거쳐
01 카드 제재 판정에 이르는 경로를 검증하지 못했다. 이 시험은 시험용 Fernet 키를
넣고 마이페이지 등록 화면 POST, 저장·복호화, 01 카드 판정, PDF 내려받기 라우트를
한 흐름으로 확인합니다.

- 키가 없으면 등록 화면이 비활성 안내를 내고 저장하지 않는다.
- 등록 POST 뒤 DB 에는 암호문과 조회용 해시만 있고 평문은 DB·화면·로그에 없다.
- 같은 회원의 복호화된 번호로 제재 기간 안 fail, 기간 밖 warn, 제재 없는 번호 ok.
- 키를 바꾸면 복호화 실패가 예외로 죽지 않고 unknown 으로 떨어진다.
- 삭제 POST 뒤 판정이 회원 정보 없음 상태로 돌아간다.
- 글꼴이 있으면 PDF 라우트가 PDF 바이트를, 없으면 404 를 준다.

운영 DB·Redis·국세청 API 를 쓰지 않고 SQLite 인메모리와 시험용 글꼴만 씁니다.
"""

from __future__ import annotations

import json
import logging
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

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
from src.app.models.business import AccountBusinessIdentity, G2BSanction
from src.app.services.business.nts_client import BusinessStatus
from tests.test_csrf import csrf_form

BUSINESS_URL = "/accounts/mypage/business/"
USER_LICENSE = "1164"
USER_REGION = "seoul"
CATEGORY = "Servc"

# 체크섬이 맞는 가상 번호다. 실제 사업자번호가 아니다.
MEMBER_BIZNO = "1234567891"
CLEAN_BIZNO = "9876543215"
MEMBER_MASKED = "123-45-*****"
CLEAN_MASKED = "987-65-*****"

INSIDE_NOTICE_NO = "R26BK00000011"
OUTSIDE_NOTICE_NO = "R26BK00000012"
INSTITUTION = "서울특별시교육청"
NOTICE_AT = datetime(2026, 11, 20, 10, 0, 0)
SANCTION_START = date(2026, 12, 1)
SANCTION_END = date(2026, 12, 31)
INSIDE_CLOSE_AT = datetime(2026, 12, 20, 18, 0, 0)
OUTSIDE_CLOSE_AT = datetime(2026, 11, 15, 18, 0, 0)

SANCTION_FAIL_TEXT = "입찰마감일이 부정당 제재 기간에 포함됩니다"
SANCTION_WARN_TEXT = "제재 이력이 있습니다(기간 밖)"
SANCTION_OK_TEXT = "확인된 제재 없음(조달청 공개 정보 기준)"
SANCTION_NO_BIZNO_TEXT = "마이페이지에서 사업자번호를 등록하면 확인합니다"
DISABLED_TEXT = "관리자 설정 전이라 등록할 수 없습니다"


def _create_user(db, *, username: str = "copilot-member") -> CustomUser:
    user = CustomUser(
        username=username,
        password=make_password("pw-member-1234"),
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
def member(isolated_db) -> CustomUser:
    return _create_user(isolated_db)


@pytest.fixture
def member_client(member) -> TestClient:
    return _auth_client(member)


@pytest.fixture
def member_key(monkeypatch) -> str:
    """시험용 Fernet 키와 국세청 상태조회 대역. 실제 키 값은 코드에 두지 않는다."""
    from src.app.services.business import identity

    key = Fernet.generate_key().decode("ascii")
    monkeypatch.setattr(settings, "BIZNO_ENCRYPTION_KEY", key)
    monkeypatch.setattr(settings, "NTS_BIZ_STATUS_SERVICE_KEY", "test-nts-key")

    def _status(
        biznos,
        *,
        client=None,
        service_key: str = "",
        chunk_size: int = 100,
    ) -> list[BusinessStatus]:
        return [
            BusinessStatus(
                bizno=bizno,
                status_code="01",
                status_label="계속사업자",
                tax_type="일반과세자",
                closed_on=None,
            )
            for bizno in biznos
        ]

    monkeypatch.setattr(identity, "fetch_business_status", _status)
    return key


def _post_bizno(client: TestClient, value: str | None, *, action: str = "bizno_save"):
    data: dict[str, str] = {"action": action}
    if value is not None:
        data["bizno"] = value
    form = csrf_form(client, BUSINESS_URL, data)
    return client.post(BUSINESS_URL, data=form, follow_redirects=True)


def _seed_preferences(db, user_id: int) -> None:
    from src.app.services.bid_preferences import save_bid_preferences

    save_bid_preferences(db, user_id, [USER_LICENSE], USER_REGION)
    db.commit()


def _seed_sanction(db) -> None:
    db.add(
        G2BSanction(
            bizno=MEMBER_BIZNO,
            corp_name="테스트 주식회사",
            sanction_type="입찰참가자격 제한",
            start_date=SANCTION_START,
            end_date=SANCTION_END,
            reason="시험 데이터",
            source_ref=f"{MEMBER_BIZNO}:{SANCTION_START.isoformat()}:2026-12-01",
            fetched_at=utcnow(),
        )
    )
    db.commit()


def _seed_notice(db, *, bid_ntce_no: str, close_at: datetime) -> int:
    row = BidAnnouncement(
        bid_ntce_no=bid_ntce_no,
        bid_ntce_ord="000",
        bid_ntce_nm="경비 용역",
        dminstt_nm=INSTITUTION,
        category=CATEGORY,
        presmpt_prce=100_000_000,
        base_amount=100_000_000,
        bid_ntce_dt=NOTICE_AT,
        bid_clse_dt=close_at,
        openg_dt=close_at + timedelta(days=1),
        collected_at=utcnow(),
        raw_data={},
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
    db.refresh(row)
    return row.id


def _print_path(pk: int) -> str:
    return f"/bids/{pk}/report"


def _cards_body(db, notice_no: str, user_id: int) -> str:
    """카드 응답을 문자열로 모읍니다(옛 인쇄 화면 대신 같은 회원 경로를 검사)."""
    from src.app.services.copilot.cards import load_cards

    payload = load_cards(db, notice_no, "000", user_id=user_id)
    assert payload is not None
    return json.dumps(payload, ensure_ascii=False)


def _pdf_path(pk: int) -> str:
    return f"/bids/{pk}/report.pdf"


def _reportlab_font_path() -> str:
    import reportlab

    return str(Path(reportlab.__file__).resolve().parent / "fonts" / "Vera.ttf")


def _identity_table_text(db) -> str:
    """등록 테이블의 모든 행·열 값을 한 문자열로 모읍니다(평문 잔존 검사)."""
    from sqlalchemy import select

    rows = db.execute(select(AccountBusinessIdentity)).scalars().all()
    values: list[str] = []
    for row in rows:
        for column in AccountBusinessIdentity.__table__.columns:
            values.append(str(getattr(row, column.name)))
    return "\n".join(values)


# --------------------------------------------------------------------------- #
# 1. 키 미설정
# --------------------------------------------------------------------------- #


def test_registration_page_is_disabled_without_key(
    member, member_client, isolated_db, monkeypatch
) -> None:
    monkeypatch.setattr(settings, "BIZNO_ENCRYPTION_KEY", "")

    page = member_client.get(BUSINESS_URL)

    assert page.status_code == 200
    assert DISABLED_TEXT in page.text
    assert 'name="action" value="bizno_save"' not in page.text

    response = _post_bizno(member_client, MEMBER_BIZNO)

    assert response.status_code == 200
    assert DISABLED_TEXT in response.text
    assert isolated_db.query(AccountBusinessIdentity).count() == 0


# --------------------------------------------------------------------------- #
# 2. 등록 저장·마스킹
# --------------------------------------------------------------------------- #


def test_registration_stores_ciphertext_and_masks_output(
    member, member_client, isolated_db, member_key, caplog
) -> None:
    caplog.set_level(logging.DEBUG, logger="src.app")

    response = _post_bizno(member_client, "123-45-67891")

    assert response.status_code == 200
    assert "사업자등록번호를 등록했습니다." in response.text
    assert MEMBER_MASKED in response.text
    assert MEMBER_BIZNO not in response.text
    assert "123-45-67891" not in response.text

    rows = isolated_db.query(AccountBusinessIdentity).all()
    assert len(rows) == 1
    row = rows[0]
    assert row.user_id == member.id
    assert row.method == "api"
    assert row.verified is True
    assert MEMBER_BIZNO not in _identity_table_text(isolated_db)
    assert MEMBER_BIZNO not in row.bizno_ciphertext
    assert MEMBER_BIZNO not in row.bizno_hash
    assert Fernet(member_key.encode("ascii")).decrypt(
        row.bizno_ciphertext.encode("utf-8")
    ) == MEMBER_BIZNO.encode("utf-8")

    # 로그에는 평문이 남지 않는다. 마스킹 값은 화면에서만 확인한다.
    assert MEMBER_BIZNO not in caplog.text
    assert "123-45-67891" not in caplog.text


# --------------------------------------------------------------------------- #
# 3. 복호화된 회원 번호로 01 카드 판정
# --------------------------------------------------------------------------- #


def test_card_judgement_uses_decrypted_member_bizno(
    member, member_client, isolated_db, member_key
) -> None:
    _seed_preferences(isolated_db, member.id)
    _seed_sanction(isolated_db)
    _seed_notice(isolated_db, bid_ntce_no=INSIDE_NOTICE_NO, close_at=INSIDE_CLOSE_AT)
    _seed_notice(isolated_db, bid_ntce_no=OUTSIDE_NOTICE_NO, close_at=OUTSIDE_CLOSE_AT)

    registered = _post_bizno(member_client, MEMBER_BIZNO)
    assert "사업자등록번호를 등록했습니다." in registered.text

    inside_body = _cards_body(isolated_db, INSIDE_NOTICE_NO, member.id)
    assert SANCTION_FAIL_TEXT in inside_body
    assert "부정당 제재 기간" in inside_body
    assert MEMBER_MASKED in inside_body
    assert MEMBER_BIZNO not in inside_body

    outside_body = _cards_body(isolated_db, OUTSIDE_NOTICE_NO, member.id)
    assert SANCTION_WARN_TEXT in outside_body
    assert MEMBER_MASKED in outside_body
    assert MEMBER_BIZNO not in outside_body

    # 제재 행은 남아 있고, 제재 없는 번호를 등록하면 같은 회원이라도 ok 다.
    replaced = _post_bizno(member_client, CLEAN_BIZNO)
    assert "사업자등록번호를 등록했습니다." in replaced.text
    clean_body = _cards_body(isolated_db, INSIDE_NOTICE_NO, member.id)
    assert SANCTION_OK_TEXT in clean_body
    assert CLEAN_MASKED in clean_body
    assert MEMBER_MASKED not in clean_body
    assert CLEAN_BIZNO not in clean_body
    assert isolated_db.query(G2BSanction).count() == 1


# --------------------------------------------------------------------------- #
# 4. 키 교체
# --------------------------------------------------------------------------- #


def test_key_rotation_degrades_to_unknown_without_crash(
    member, member_client, isolated_db, member_key, monkeypatch
) -> None:
    _seed_preferences(isolated_db, member.id)
    _seed_sanction(isolated_db)
    _seed_notice(isolated_db, bid_ntce_no=INSIDE_NOTICE_NO, close_at=INSIDE_CLOSE_AT)
    registered = _post_bizno(member_client, MEMBER_BIZNO)
    assert "사업자등록번호를 등록했습니다." in registered.text
    assert SANCTION_FAIL_TEXT in _cards_body(isolated_db, INSIDE_NOTICE_NO, member.id)

    monkeypatch.setattr(
        settings,
        "BIZNO_ENCRYPTION_KEY",
        Fernet.generate_key().decode("ascii"),
    )

    page = member_client.get(BUSINESS_URL)
    assert page.status_code == 200
    assert "번호 표시 불가" in page.text
    assert MEMBER_BIZNO not in page.text

    body = _cards_body(isolated_db, INSIDE_NOTICE_NO, member.id)

    assert SANCTION_NO_BIZNO_TEXT in body
    assert SANCTION_FAIL_TEXT not in body
    assert "부정당 제재 기간" not in body
    assert MEMBER_BIZNO not in body
    assert isolated_db.query(AccountBusinessIdentity).count() == 1


# --------------------------------------------------------------------------- #
# 5. 삭제
# --------------------------------------------------------------------------- #


def test_delete_returns_to_no_identity_state(
    member, member_client, isolated_db, member_key
) -> None:
    _seed_preferences(isolated_db, member.id)
    _seed_sanction(isolated_db)
    _seed_notice(isolated_db, bid_ntce_no=INSIDE_NOTICE_NO, close_at=INSIDE_CLOSE_AT)
    _post_bizno(member_client, MEMBER_BIZNO)
    assert SANCTION_FAIL_TEXT in _cards_body(isolated_db, INSIDE_NOTICE_NO, member.id)

    response = _post_bizno(member_client, None, action="bizno_delete")

    assert response.status_code == 200
    assert "사업자등록번호를 삭제했습니다." in response.text
    assert "등록한 사업자등록번호가 없습니다." in response.text
    assert isolated_db.query(AccountBusinessIdentity).count() == 0

    body = _cards_body(isolated_db, INSIDE_NOTICE_NO, member.id)
    assert SANCTION_NO_BIZNO_TEXT in body
    assert SANCTION_FAIL_TEXT not in body
    assert MEMBER_BIZNO not in body


# --------------------------------------------------------------------------- #
# 6. PDF 라우트
# --------------------------------------------------------------------------- #


def test_pdf_route_serves_report_for_registered_member(
    member, member_client, isolated_db, member_key, monkeypatch
) -> None:
    _seed_preferences(isolated_db, member.id)
    _seed_sanction(isolated_db)
    inside = _seed_notice(isolated_db, bid_ntce_no=INSIDE_NOTICE_NO, close_at=INSIDE_CLOSE_AT)
    _post_bizno(member_client, MEMBER_BIZNO)

    font_path = _reportlab_font_path()
    assert Path(font_path).is_file()
    monkeypatch.setattr(settings, "COPILOT_PDF_FONT_PATH", font_path)

    response = member_client.get(_pdf_path(inside))

    assert response.status_code == 200
    assert response.headers["content-type"] == "application/pdf"
    assert response.headers["content-disposition"] == (
        f'attachment; filename="{INSIDE_NOTICE_NO}-000.pdf"'
    )
    assert response.content.startswith(b"%PDF-")
    assert b"%%EOF" in response.content[-1024:]
    assert len(response.content) > 2_000
    assert MEMBER_BIZNO.encode("utf-8") not in response.content

    monkeypatch.setattr(settings, "COPILOT_PDF_FONT_PATH", "")

    disabled = member_client.get(_pdf_path(inside))

    assert disabled.status_code == 404
