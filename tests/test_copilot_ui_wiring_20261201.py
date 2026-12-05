"""AI 입찰 코파일럿 화면 연결 시험(2026-12-01).

설계 정본: docs/design/ai_bid_copilot_stages_design_20261130.md 6.1(이용 이벤트),
6.4(인쇄용 리포트).

공개 진입점(/bids/ 목록, /bids/{pk}/ 상세, /static)으로 렌더 결과를 받아,
이벤트 전송 헬퍼가 두 화면 스크립트보다 먼저 실리고, 상세 전략 영역에 인쇄
리포트 링크가 있으며, 헬퍼가 5종 이벤트를 sendBeacon 으로 보내는지 단언합니다.
기준 코드에는 이 연결점이 없으므로 각 시험은 단언 실패합니다.
"""

from __future__ import annotations

from fastapi.testclient import TestClient

from src.app.main import app

EVENTS_ENDPOINT = "/api/v1/copilot/events"
EVENT_NAMES = ("chip_open", "card_view", "tab_open", "question_click", "report_print")


def test_bid_list_loads_copilot_events_before_chips(isolated_db, monkeypatch) -> None:
    from src.app.core.config import settings
    from tests.test_copilot_ui_20261201 import _logged_in_client, _seed_bid

    monkeypatch.setattr(settings, "MEILI_ENABLED", False, raising=False)
    _seed_bid(isolated_db)
    client = _logged_in_client(isolated_db)

    response = client.get("/bids/")

    assert response.status_code == 200
    html = response.text
    events_at = html.find("js/copilot-events.js")
    chips_at = html.find("js/copilot-chips.js")
    assert events_at >= 0
    assert chips_at >= 0
    assert events_at < chips_at


def test_bid_detail_loads_copilot_events_before_strategy(isolated_db) -> None:
    from tests.test_copilot_ui_20261201 import _logged_in_client, _seed_bid

    bid = _seed_bid(isolated_db)
    client = _logged_in_client(isolated_db)

    response = client.get(f"/bids/{bid.id}/")

    assert response.status_code == 200
    html = response.text
    events_at = html.find("js/copilot-events.js")
    strategy_at = html.find("js/copilot-strategy.js")
    assert events_at >= 0
    assert strategy_at >= 0
    assert events_at < strategy_at


def test_bid_detail_has_print_report_link(isolated_db) -> None:
    from tests.test_copilot_ui_20261201 import _logged_in_client, _seed_bid

    bid = _seed_bid(isolated_db)
    client = _logged_in_client(isolated_db)

    response = client.get(f"/bids/{bid.id}/")

    assert response.status_code == 200
    html = response.text
    report_href = f"/bids/{bid.id}/report"
    pdf_href = f"/bids/{bid.id}/report.pdf"
    assert f'href="{report_href}"' in html
    assert f'href="{pdf_href}"' in html
    assert "data-copilot-report-print" in html

    start = html.index('id="strategy"')
    section = html[start : html.index("</section>", start)]
    assert report_href in section
    assert pdf_href in section


def test_copilot_events_script_serves_all_five_events(isolated_db) -> None:
    from tests.test_copilot_ui_20261201 import _logged_in_client

    client = _logged_in_client(isolated_db)

    response = client.get("/static/js/copilot-events.js")

    assert response.status_code == 200
    assert "javascript" in response.headers.get("content-type", "")
    body = response.text
    assert EVENTS_ENDPOINT in body
    assert "navigator.sendBeacon" in body
    assert "window.copilotTrack" in body
    for name in EVENT_NAMES:
        assert name in body


def test_copilot_strategy_script_reports_card_views_and_print(isolated_db) -> None:
    client = TestClient(app)

    response = client.get("/static/js/copilot-strategy.js")

    assert response.status_code == 200
    body = response.text
    assert "card_view" in body
    assert "IntersectionObserver" in body
    assert "report_print" in body
    assert "tab_open" in body
