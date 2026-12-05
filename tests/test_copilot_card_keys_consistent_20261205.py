"""02 카드 반환 경로의 키 구성 일관성 시험 (2026-12-05).

`contract_terms` 는 카드 소비자가 방어적으로 읽지만, 상태별로 키가 빠지면
응답 모양이 달라집니다. pending 을 포함한 모든 상태 경로가 같은 키 집합을
돌려주는지 공개 카드 조립 함수로 확인합니다.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from src.app.services.copilot.cards import _risk_card

NOTICE = {"bid_ntce_no": "R26RP00000001", "bid_ntce_ord": "000"}
COMPUTED_AT = "2026-12-05T09:00:00+09:00"

CARD_KEYS = {
    "card",
    "version",
    "status",
    "notice",
    "verdict",
    "items",
    "contract_terms",
    "basis",
    "notices",
    "tier",
}


def _assert_consistent(card: dict[str, Any]) -> None:
    assert "contract_terms" in card
    assert card["contract_terms"] == []
    assert set(card) == CARD_KEYS


def test_pending_card_has_contract_terms() -> None:
    card = _risk_card(NOTICE, 0, COMPUTED_AT)

    assert card["status"] == "pending"
    _assert_consistent(card)


def test_collecting_card_has_contract_terms() -> None:
    card = _risk_card(NOTICE, 2, COMPUTED_AT, collect_status="collecting")

    assert card["status"] == "collecting"
    _assert_consistent(card)


def test_unavailable_card_has_contract_terms() -> None:
    card = _risk_card(NOTICE, 2, COMPUTED_AT, collect_status="unavailable")

    assert card["status"] == "unavailable"
    _assert_consistent(card)


def test_ready_card_with_stored_attachment_has_contract_terms() -> None:
    card = _risk_card(NOTICE, 1, COMPUTED_AT, stored_attachment=True)

    assert card["status"] == "ready"
    _assert_consistent(card)


def test_ready_card_with_findings_has_contract_terms() -> None:
    from src.app.services.copilot.risk_findings import DELAY_PENALTY, RULE_VERSION

    finding = SimpleNamespace(
        rule_version=RULE_VERSION,
        clause=DELAY_PENALTY,
        value="2.0",
        unit="per_mille_per_day",
        baseline="1.0",
        level="high",
        location="제12조",
        quote="지체상금률은 2.0/1000 로 한다",
    )

    card = _risk_card(NOTICE, 1, COMPUTED_AT, findings=[finding])

    assert card["status"] == "ready"
    assert "contract_terms" in card
    assert isinstance(card["contract_terms"], list)
    assert set(card) == CARD_KEYS
