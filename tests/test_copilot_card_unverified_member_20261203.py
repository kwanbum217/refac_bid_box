"""01 카드 제재 항목이 회원 사업자번호의 국세청 확인 상태를 반영하는지 시험.

T-4(2026-12-03) 재현: 휴·폐업으로 미확인(`verified=False`) 저장된 회원도
확인 회원과 똑같이 판정되어, 제재 판정 결과만 보고 사업자 상태를 알 수 없었다.

- 미확인 회원: 판정 값(fail·warn·ok)은 확인 회원과 같고, 제재 항목 안내 문장에
  `국세청 상태조회에서 계속사업자로 확인되지 않은 번호` 가 덧붙는다.
- 확인 회원: 안내 문장이 없다.
- 회원 정보 없음·등록 비활성: 기존 결과(문구·판정)가 그대로다.
- 안내 문장과 응답 JSON 에 평문 사업자번호가 없다.

공개 진입점 `cards.load_cards` 로 시험하므로 기준 코드에서는 수집 오류가 아니라
단언 실패로 드러난다. SQLite 인메모리 DB 만 쓰고 네트워크를 호출하지 않는다.
"""

from __future__ import annotations

import json
from datetime import date, datetime
from typing import Any

import httpx
import pytest
from cryptography.fernet import Fernet

from src.app.core.security import make_password
from src.app.core.timeutil import utcnow
from src.app.models.accounts import CustomUser
from src.app.models.bid_restrictions import (
    BidAnnouncementLicenseLimit,
    BidAnnouncementParticipationRegion,
)
from src.app.models.bids import BidAnnouncement
from src.app.models.business import G2BSanction

NOTICE_NO = "R26BK00000009"
INSTITUTION = "서울특별시교육청"
CATEGORY = "Servc"
USER_BIZNO = "1234567891"
OTHER_BIZNO = "2208162517"
MASKED_BIZNO = "123-45-*****"
UNVERIFIED_NOTE = "국세청 상태조회에서 계속사업자로 확인되지 않은 번호"
CLOSE_AT = datetime(2026, 12, 20, 18, 0, 0)
NOW = datetime(2026, 12, 3, 10, 0, 0)

SANCTION_TEXT_FAIL = "입찰마감일이 부정당 제재 기간에 포함됩니다"
SANCTION_TEXT_WARN = "제재 이력이 있습니다(기간 밖)"
SANCTION_TEXT_OK = "확인된 제재 없음(조달청 공개 정보 기준)"


@pytest.fixture
def encryption_key(monkeypatch: pytest.MonkeyPatch) -> str:
    """시험용 Fernet 키. 실제 키 값을 코드에 두지 않는다."""
    from src.app.core.config import settings

    key = Fernet.generate_key().decode("ascii")
    monkeypatch.setattr(settings, "BIZNO_ENCRYPTION_KEY", key)
    monkeypatch.setattr(settings, "NTS_BIZ_STATUS_SERVICE_KEY", "test-nts-key")
    return key


def _seed_user(db: Any) -> CustomUser:
    user = CustomUser(
        username="copilot-unverified",
        password=make_password("pw-unverified-1234"),
        email="copilot-unverified@example.com",
        nickname="미확인회원",
        is_active=True,
        is_staff=False,
        is_superuser=False,
        date_joined=utcnow(),
    )
    db.add(user)
    db.commit()
    return user


def _seed_notice(db: Any) -> None:
    db.add(
        BidAnnouncement(
            bid_ntce_no=NOTICE_NO,
            bid_ntce_ord="000",
            bid_ntce_nm="경비 용역",
            dminstt_nm=INSTITUTION,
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


def _seed_preferences(db: Any, user_id: int) -> None:
    from src.app.services.bid_preferences import save_bid_preferences

    save_bid_preferences(db, user_id, ["1164"], "seoul")
    db.commit()


def _seed_sanction(db: Any, bizno: str, *, start: date, end: date | None) -> None:
    db.add(
        G2BSanction(
            bizno=bizno,
            corp_name="테스트 주식회사",
            sanction_type="입찰참가자격 제한",
            start_date=start,
            end_date=end,
            reason="시험 데이터",
            source_ref=f"{bizno}:{start.isoformat()}:2026-12-03",
            fetched_at=utcnow(),
        )
    )
    db.commit()


def _nts_client(bizno: str, status_code: str, status_label: str) -> httpx.Client:
    """국세청 상태조회 성공 응답 1건을 돌려주는 시험 클라이언트."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "status_code": "OK",
                "data": [
                    {
                        "b_no": bizno,
                        "b_stt_cd": status_code,
                        "b_stt": status_label,
                        "tax_type": "일반과세자",
                        "end_dt": "",
                    }
                ],
            },
        )

    return httpx.Client(transport=httpx.MockTransport(handler))


def _register(db: Any, user_id: int, bizno: str, *, continued: bool) -> None:
    """계속사업자면 확인, 휴업자면 미확인으로 사업자번호를 저장한다."""
    from src.app.services.business.identity import register_bizno

    if continued:
        client = _nts_client(bizno, "01", "계속사업자")
    else:
        client = _nts_client(bizno, "02", "휴업자")
    try:
        result = register_bizno(db, user_id=user_id, bizno_text=bizno, now=utcnow(), client=client)
    finally:
        client.close()
    assert result.saved is True
    assert result.verified is continued


def _load_cards(db: Any, user_id: int, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    from src.app.services.copilot import cards

    monkeypatch.setattr(cards, "request_collection", lambda *args, **kwargs: "queued")
    payload = cards.load_cards(db, NOTICE_NO, "000", user_id=user_id, now=NOW, redis=None)
    assert payload is not None
    return payload


def _sanction(payload: dict[str, Any]) -> dict[str, Any]:
    qualification = next(card for card in payload["cards"] if card["card"] == "qualification")
    return next(item for item in qualification["items"] if item["key"] == "sanction")


def _qualification_verdict(payload: dict[str, Any]) -> dict[str, Any]:
    return next(card for card in payload["cards"] if card["card"] == "qualification")["verdict"]


@pytest.mark.parametrize(
    ("from_bizno", "start", "end", "expected_status", "expected_text"),
    [
        (USER_BIZNO, date(2026, 12, 1), date(2026, 12, 31), "fail", SANCTION_TEXT_FAIL),
        (USER_BIZNO, date(2025, 1, 1), date(2025, 6, 30), "warn", SANCTION_TEXT_WARN),
        (OTHER_BIZNO, date(2025, 1, 1), date(2025, 12, 31), "ok", SANCTION_TEXT_OK),
    ],
)
def test_unverified_member_gets_note_and_keeps_judgment(
    isolated_db,
    monkeypatch: pytest.MonkeyPatch,
    encryption_key: str,
    from_bizno: str,
    start: date,
    end: date,
    expected_status: str,
    expected_text: str,
) -> None:
    user = _seed_user(isolated_db)
    _seed_notice(isolated_db)
    _seed_preferences(isolated_db, user.id)
    _seed_sanction(isolated_db, from_bizno, start=start, end=end)

    _register(isolated_db, user.id, USER_BIZNO, continued=False)
    unverified = _sanction(_load_cards(isolated_db, user.id, monkeypatch))
    unverified_verdict = _qualification_verdict(_load_cards(isolated_db, user.id, monkeypatch))

    _register(isolated_db, user.id, USER_BIZNO, continued=True)
    verified = _sanction(_load_cards(isolated_db, user.id, monkeypatch))
    verified_verdict = _qualification_verdict(_load_cards(isolated_db, user.id, monkeypatch))

    assert unverified["status"] == verified["status"] == expected_status
    assert verified["text"] == expected_text
    assert UNVERIFIED_NOTE not in verified["text"]
    assert unverified["text"].startswith(expected_text)
    assert UNVERIFIED_NOTE in unverified["text"]
    assert unverified_verdict == verified_verdict


def test_unverified_fail_member_is_no_go_and_has_no_plaintext_bizno(
    isolated_db, monkeypatch: pytest.MonkeyPatch, encryption_key: str
) -> None:
    user = _seed_user(isolated_db)
    _seed_notice(isolated_db)
    _seed_preferences(isolated_db, user.id)
    _seed_sanction(isolated_db, USER_BIZNO, start=date(2026, 12, 1), end=date(2026, 12, 31))

    _register(isolated_db, user.id, USER_BIZNO, continued=False)
    payload = _load_cards(isolated_db, user.id, monkeypatch)
    sanction = _sanction(payload)

    assert sanction["status"] == "fail"
    assert UNVERIFIED_NOTE in sanction["text"]
    assert _qualification_verdict(payload) == {
        "code": "NO_GO",
        "label": "부정당 제재 기간",
        "level": "fail",
    }

    body = json.dumps(payload, ensure_ascii=False)
    assert USER_BIZNO not in body
    assert "123-45-67891" not in body
    assert MASKED_BIZNO in body
    assert UNVERIFIED_NOTE in body


def test_member_without_identity_keeps_previous_result(
    isolated_db, monkeypatch: pytest.MonkeyPatch, encryption_key: str
) -> None:
    user = _seed_user(isolated_db)
    _seed_notice(isolated_db)
    _seed_preferences(isolated_db, user.id)
    _seed_sanction(isolated_db, USER_BIZNO, start=date(2026, 12, 1), end=date(2026, 12, 31))

    sanction = _sanction(_load_cards(isolated_db, user.id, monkeypatch))

    assert sanction["status"] == "unknown"
    assert sanction["text"] == "마이페이지에서 사업자번호를 등록하면 확인합니다"
    assert UNVERIFIED_NOTE not in sanction["text"]


def test_disabled_registration_keeps_previous_result(
    isolated_db, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.app.core.config import settings

    key = Fernet.generate_key().decode("ascii")
    monkeypatch.setattr(settings, "BIZNO_ENCRYPTION_KEY", key)
    user = _seed_user(isolated_db)
    _seed_notice(isolated_db)
    _seed_preferences(isolated_db, user.id)
    _seed_sanction(isolated_db, USER_BIZNO, start=date(2026, 12, 1), end=date(2026, 12, 31))
    _register(isolated_db, user.id, USER_BIZNO, continued=False)

    monkeypatch.setattr(settings, "BIZNO_ENCRYPTION_KEY", "")
    sanction = _sanction(_load_cards(isolated_db, user.id, monkeypatch))

    assert sanction["status"] == "unknown"
    assert sanction["text"] == "마이페이지에서 사업자번호를 등록하면 확인합니다"
    assert UNVERIFIED_NOTE not in sanction["text"]
