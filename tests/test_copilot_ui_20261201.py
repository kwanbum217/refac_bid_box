"""AI 입찰 코파일럿 1단계 화면 시험.

설계 정본: docs/design/ai_bid_copilot_stages_design_20261130.md 5.5(목록 칩),
5.6(상세 AI 입찰 전략 영역), 9.1(문구 정책), 9.2(고지 문구).

공개 진입점인 /bids/ 목록과 /bids/{pk}/ 상세를 앱 시험 클라이언트로 렌더해,
새 화면 연결점(칩 자리·속성·스크립트·전략 영역·고지 문구)이 실제 HTML 에
있고 새 영역 문구에 '확률' 이 없는지 단언합니다. 기준 코드에는 이 연결점이
없으므로 각 시험은 단언 실패합니다(수집 오류 아님).
"""

from __future__ import annotations

from datetime import timedelta

from fastapi.testclient import TestClient

from src.app.core.config import settings
from src.app.core.security import SESSION_COOKIE_NAME, create_session, make_password
from src.app.core.timeutil import utcnow
from src.app.main import app
from src.app.models.accounts import CustomUser
from src.app.models.bid_restrictions import BidAnnouncementLicenseLimit
from src.app.models.bids import BidAnnouncement

NOTICE_NO = "R26BK00000001"
DISCLAIMER = (
    "이 정보는 나라장터 공개 데이터와 사용자 등록 정보를 바탕으로 자동 계산한 "
    "참고 자료입니다. 입찰 참가 판단과 그 결과의 책임은 사용자에게 있습니다."
)


def _logged_in_client(db) -> TestClient:
    user = CustomUser(
        username="copilot-a5-ui",
        password=make_password("pw-a5-ui-1234"),
        email="copilot-a5-ui@example.com",
        nickname="코파일럿 화면",
        is_active=True,
        is_staff=False,
        is_superuser=False,
        date_joined=utcnow(),
    )
    db.add(user)
    db.commit()
    token = create_session(user.id, user.username)
    return TestClient(app, cookies={SESSION_COOKIE_NAME: token})


def _seed_bid(db) -> BidAnnouncement:
    now = utcnow()
    row = BidAnnouncement(
        bid_ntce_no=NOTICE_NO,
        bid_ntce_ord="000",
        bid_ntce_nm="경비 용역 공고",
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
    db.commit()
    db.add(
        BidAnnouncementLicenseLimit(
            bid_ntce_no=NOTICE_NO,
            bid_ntce_ord="000",
            lmt_grp_no="1",
            lmt_sno="1",
            lcns_lmt_nm="파견업/1172",
            collected_at=now,
        )
    )
    db.commit()
    db.refresh(row)
    return row


def test_bid_list_rows_carry_copilot_chip_hooks(isolated_db, monkeypatch) -> None:
    monkeypatch.setattr(settings, "MEILI_ENABLED", False, raising=False)
    _seed_bid(isolated_db)
    client = _logged_in_client(isolated_db)

    response = client.get("/bids/")

    assert response.status_code == 200
    html = response.text
    assert "data-copilot-chips" in html
    assert f'data-bid-ntce-no="{NOTICE_NO}"' in html
    assert 'data-bid-ntce-ord="000"' in html
    assert "js/copilot-chips.js" in html
    assert "확률" not in html


def test_bid_detail_has_strategy_section_and_disclaimer(isolated_db) -> None:
    bid = _seed_bid(isolated_db)
    client = _logged_in_client(isolated_db)

    response = client.get(f"/bids/{bid.id}/")

    assert response.status_code == 200
    html = response.text
    assert 'id="strategy"' in html
    assert "data-copilot-strategy" in html
    assert f'data-bid-ntce-no="{NOTICE_NO}"' in html
    assert "data-copilot-strategy-summary" in html
    assert "data-copilot-strategy-cards" in html
    assert "data-copilot-questions" in html
    assert "js/copilot-strategy.js" in html
    assert DISCLAIMER in html

    start = html.index('id="strategy"')
    section = html[start : html.index("</section>", start)]
    assert "확률" not in section
    assert "리스크 보통" not in section


def test_copilot_scripts_are_served(isolated_db) -> None:
    client = _logged_in_client(isolated_db)

    for path in ("/static/js/copilot-chips.js", "/static/js/copilot-strategy.js"):
        response = client.get(path)
        assert response.status_code == 200
        assert "javascript" in response.headers.get("content-type", "")
