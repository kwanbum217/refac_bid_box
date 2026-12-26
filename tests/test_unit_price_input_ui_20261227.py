"""공고 상세의 추정가격 줄이 단가 기준 금액을 서버에서 받는지 확인합니다."""

from __future__ import annotations

from src.app.api import ui
from tests.test_bid_detail_local_input_ui import _render_bid, auth_client  # noqa: F401


def test_detail_passes_unit_price_ceiling_from_server(
    auth_client,  # noqa: F811
    isolated_db,
    monkeypatch,
):
    bid = _render_bid(isolated_db)
    monkeypatch.setattr(ui, "UNIT_PRICE_CEILING", 1234567, raising=False)

    body = auth_client.get(f"/bids/{bid.id}/").text

    assert "const unitPriceCeiling = 1234567;" in body
