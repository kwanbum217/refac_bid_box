"""AI 입찰 코파일럿 01 카드 4단계 항목(부정당 제재·낙찰 실적) 시험.

설계서 8.2(부정당 제재)·8.3(낙찰 실적 자동 산출)과 5.2.2(실적·부정당은 verdict
를 GO 로 올리지 못함)를 고정합니다. 공개 서비스 진입점 `cards.load_cards` 로
시험하고, 새 인자(`bizno_lookup`)는 시그니처를 확인해 넘기므로 기준 코드에서는
수집 오류가 아니라 단언 실패로 드러납니다. SQLite 인메모리 DB 만 씁니다.
"""

from __future__ import annotations

import importlib
import importlib.util
import inspect
import json
from datetime import date, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import event

from src.app.core.security import make_password
from src.app.core.timeutil import utcnow
from src.app.models.accounts import CustomUser
from src.app.models.bid_restrictions import (
    BidAnnouncementLicenseLimit,
    BidAnnouncementParticipationRegion,
)
from src.app.models.bids import BidAnnouncement
from src.app.models.business import AccountWinRecord, G2BSanction
from src.app.models.copilot import AccountPerformanceRecord

NOTICE_NO = "R26BK00000001"
INSTITUTION = "서울특별시교육청"
CATEGORY = "Servc"
USER_BIZNO = "1234567891"
OTHER_BIZNO = "9876543215"
MASKED_BIZNO = "123-45-*****"
CLOSE_AT = datetime(2026, 12, 20, 18, 0, 0)
NOW = datetime(2026, 12, 1, 10, 0, 0)


def _module(name: str) -> Any:
    path = f"src.app.services.copilot.{name}"
    spec = importlib.util.find_spec(path)
    assert spec is not None, f"copilot.{name} 모듈이 없습니다."
    return importlib.import_module(path)


def _invoke(fn: Any, *args: Any, **kwargs: Any) -> Any:
    """함수가 받는 인자만 넘깁니다. 기준 코드에는 새 인자가 없습니다."""
    accepted = inspect.signature(fn).parameters
    return fn(*args, **{key: value for key, value in kwargs.items() if key in accepted})


def _load_cards(
    db: Any,
    *,
    user_id: int,
    bizno_lookup: Any = None,
    monkeypatch: pytest.MonkeyPatch | None = None,
) -> dict[str, Any]:
    cards = _module("cards")
    if monkeypatch is not None:
        monkeypatch.setattr(
            cards, "request_collection", lambda *args, **kwargs: "queued", raising=False
        )
    payload = _invoke(
        cards.load_cards,
        db,
        NOTICE_NO,
        "000",
        user_id=user_id,
        now=NOW,
        redis=None,
        bizno_lookup=bizno_lookup,
    )
    assert payload is not None
    return payload


def _qualification(payload: dict[str, Any]) -> dict[str, Any]:
    return next(card for card in payload["cards"] if card["card"] == "qualification")


def _item(payload: dict[str, Any], key: str) -> dict[str, Any]:
    return next(item for item in _qualification(payload)["items"] if item["key"] == key)


def _seed_user(db: Any) -> CustomUser:
    user = CustomUser(
        username="copilot-d2b",
        password=make_password("pw-d2b-1234"),
        email="copilot-d2b@example.com",
        nickname="코파일럿",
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


def _seed_sanction(
    db: Any,
    bizno: str,
    *,
    start: date,
    end: date | None,
) -> None:
    db.add(
        G2BSanction(
            bizno=bizno,
            corp_name="테스트 주식회사",
            sanction_type="입찰참가자격 제한",
            start_date=start,
            end_date=end,
            reason="시험 데이터",
            source_ref=f"{bizno}:{start.isoformat()}:2026-12-01",
            fetched_at=utcnow(),
        )
    )
    db.commit()


def _seed_win_record(
    db: Any,
    user_id: int,
    *,
    count: int,
    amount: int,
    period_start: datetime = datetime(2025, 1, 1, 0, 0, 0),
) -> None:
    db.add(
        AccountWinRecord(
            user_id=user_id,
            period_start=period_start,
            period_end=period_start + timedelta(days=180),
            win_count=count,
            win_amount=amount,
            category=CATEGORY,
            refreshed_at=utcnow(),
        )
    )
    db.commit()


def _bizno(value: str | None) -> Any:
    return lambda session, user_id: value


# --------------------------------------------------------------------------- #
# 부정당 제재
# --------------------------------------------------------------------------- #


def test_sanction_without_bizno_asks_for_registration(
    isolated_db, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = _seed_user(isolated_db)
    _seed_notice(isolated_db)
    _seed_preferences(isolated_db, user.id)

    payload = _load_cards(
        isolated_db, user_id=user.id, bizno_lookup=_bizno(None), monkeypatch=monkeypatch
    )

    sanction = _item(payload, "sanction")
    assert sanction["status"] == "unknown"
    assert sanction["text"] == "마이페이지에서 사업자번호를 등록하면 확인합니다"
    assert sanction["evidence"] == []
    assert _qualification(payload)["verdict"]["code"] == "GO_SCOPE"


def test_sanction_without_collected_data_is_not_ok(isolated_db, monkeypatch) -> None:
    user = _seed_user(isolated_db)
    _seed_notice(isolated_db)
    _seed_preferences(isolated_db, user.id)

    payload = _load_cards(
        isolated_db, user_id=user.id, bizno_lookup=_bizno(USER_BIZNO), monkeypatch=monkeypatch
    )

    sanction = _item(payload, "sanction")
    assert sanction["status"] == "unknown"
    assert sanction["text"] == "제재 정보 수집 전입니다"
    assert "확인된 제재 없음" not in json.dumps(payload, ensure_ascii=False)


def test_sanction_fail_makes_verdict_no_go(isolated_db, monkeypatch) -> None:
    user = _seed_user(isolated_db)
    _seed_notice(isolated_db)
    _seed_preferences(isolated_db, user.id)
    _seed_sanction(
        isolated_db,
        USER_BIZNO,
        start=date(2026, 12, 1),
        end=date(2026, 12, 31),
    )

    payload = _load_cards(
        isolated_db, user_id=user.id, bizno_lookup=_bizno(USER_BIZNO), monkeypatch=monkeypatch
    )

    sanction = _item(payload, "sanction")
    assert sanction["status"] == "fail"
    assert sanction["text"] == "입찰마감일이 부정당 제재 기간에 포함됩니다"
    assert sanction["evidence"] == [
        {"source": "sanction", "ref": MASKED_BIZNO, "value": "제재 기간 내"}
    ]
    assert _qualification(payload)["verdict"] == {
        "code": "NO_GO",
        "label": "부정당 제재 기간",
        "level": "fail",
    }
    assert payload["verdict_summary"]["code"] == "NO_GO"

    body = json.dumps(payload, ensure_ascii=False)
    assert USER_BIZNO not in body
    assert "123-45-67891" not in body
    assert MASKED_BIZNO in body


def test_sanction_warn_keeps_verdict(isolated_db, monkeypatch) -> None:
    user = _seed_user(isolated_db)
    _seed_notice(isolated_db)
    _seed_preferences(isolated_db, user.id)
    _seed_sanction(
        isolated_db,
        USER_BIZNO,
        start=date(2025, 1, 1),
        end=date(2025, 6, 30),
    )

    payload = _load_cards(
        isolated_db, user_id=user.id, bizno_lookup=_bizno(USER_BIZNO), monkeypatch=monkeypatch
    )

    sanction = _item(payload, "sanction")
    assert sanction["status"] == "warn"
    assert sanction["text"] == "제재 이력이 있습니다(기간 밖)"
    assert sanction["evidence"][0]["value"] == "제재 기간 밖"
    assert _qualification(payload)["verdict"]["code"] == "GO_SCOPE"


def test_sanction_ok_when_data_exists_for_other_bizno(isolated_db, monkeypatch) -> None:
    user = _seed_user(isolated_db)
    _seed_notice(isolated_db)
    _seed_preferences(isolated_db, user.id)
    _seed_sanction(
        isolated_db,
        OTHER_BIZNO,
        start=date(2025, 1, 1),
        end=date(2025, 12, 31),
    )

    payload = _load_cards(
        isolated_db, user_id=user.id, bizno_lookup=_bizno(USER_BIZNO), monkeypatch=monkeypatch
    )

    sanction = _item(payload, "sanction")
    assert sanction["status"] == "ok"
    assert sanction["text"] == "확인된 제재 없음(조달청 공개 정보 기준)"
    assert sanction["evidence"][0]["ref"] == MASKED_BIZNO
    assert _qualification(payload)["verdict"]["code"] == "GO_SCOPE"


# --------------------------------------------------------------------------- #
# 낙찰 실적
# --------------------------------------------------------------------------- #


def test_performance_from_win_records(isolated_db, monkeypatch) -> None:
    user = _seed_user(isolated_db)
    _seed_notice(isolated_db)
    _seed_preferences(isolated_db, user.id)
    _seed_win_record(isolated_db, user.id, count=2, amount=200_000_000)
    _seed_win_record(
        isolated_db,
        user.id,
        count=1,
        amount=300_000_000,
        period_start=datetime(2025, 7, 1, 0, 0, 0),
    )

    payload = _load_cards(
        isolated_db, user_id=user.id, bizno_lookup=_bizno(USER_BIZNO), monkeypatch=monkeypatch
    )

    performance = _item(payload, "performance")
    assert performance["status"] == "info"
    assert performance["text"] == "낙찰 실적 3건, 5억원(2025-01 이후 자동 산출)"
    assert performance["evidence"] == []
    assert _qualification(payload)["verdict"]["code"] == "GO_SCOPE"


def test_performance_with_bizno_without_records_waits_for_refresh(isolated_db, monkeypatch) -> None:
    user = _seed_user(isolated_db)
    _seed_notice(isolated_db)
    _seed_preferences(isolated_db, user.id)

    payload = _load_cards(
        isolated_db, user_id=user.id, bizno_lookup=_bizno(USER_BIZNO), monkeypatch=monkeypatch
    )

    performance = _item(payload, "performance")
    assert performance["status"] == "unknown"
    assert performance["text"] == "다음 갱신 때 반영됩니다"


def test_performance_without_bizno_keeps_self_report(isolated_db, monkeypatch) -> None:
    user = _seed_user(isolated_db)
    _seed_notice(isolated_db)
    _seed_preferences(isolated_db, user.id)
    isolated_db.add(
        AccountPerformanceRecord(
            user_id=user.id,
            category=CATEGORY,
            title="경비 용역",
            client_name=INSTITUTION,
            contract_amount=100_000_000,
            start_date=NOW.date() - timedelta(days=30),
            end_date=NOW.date() - timedelta(days=1),
            is_public_sector=True,
        )
    )
    isolated_db.commit()

    payload = _load_cards(
        isolated_db, user_id=user.id, bizno_lookup=_bizno(None), monkeypatch=monkeypatch
    )

    performance = _item(payload, "performance")
    assert performance["status"] == "unknown"
    assert performance["text"] == "신고 실적 1건(최근 3년)"


# --------------------------------------------------------------------------- #
# 목록 칩 경로
# --------------------------------------------------------------------------- #


def test_chips_path_does_not_query_stage4_tables(isolated_db) -> None:
    user = _seed_user(isolated_db)
    _seed_notice(isolated_db)
    _seed_preferences(isolated_db, user.id)
    _seed_sanction(isolated_db, USER_BIZNO, start=date(2026, 12, 1), end=date(2026, 12, 31))
    _seed_win_record(isolated_db, user.id, count=1, amount=100_000_000)

    summary = _module("summary")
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
        facts = summary.load_notice_facts(
            isolated_db, [(NOTICE_NO, "000")], user_id=user.id, now=NOW
        )[(NOTICE_NO, "000")]
        entry = summary.notice_chip_entry(facts)
    finally:
        event.remove(engine, "before_cursor_execute", _before_cursor_execute)

    assert entry["found"] is True
    assert [chip["key"] for chip in entry["chips"]] == ["ai_summary", "qualification_ok"]
    assert len(statements) <= 9
    joined = " ".join(statements).lower()
    assert "g2b_sanctions" not in joined
    assert "account_win_records" not in joined
