"""조달청 배점표에서 입력하지 않아 0점으로 계산한 항목을 이름으로 알리는지 시험한다."""

from __future__ import annotations

import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.app.api.v1.evaluations import require_current_user
from src.app.main import app
from tests.test_evaluation_recommend import (  # noqa: F401
    ATTACH_01_RULE_ID,
    SCORE_TABLE_OVERRIDES,
    _add_member_facts,
    _create_bid,
    _create_local_bid,
    _recommend,
    auto_stub_prediction,
)

DETAIL_TEMPLATE = Path(__file__).resolve().parents[1] / "src/app/templates/bids/detail.html"
PERFORMANCE = "이행실적"
LABOR_PLAN = "근로조건 이행계획의 적정성"
MANAGEMENT = "경영상태(신용평가등급)"
NOTICE = "입력하지 않아 0점으로 계산했습니다"


@pytest.fixture
def as_user():
    def _set_user(user_id: int) -> None:
        app.dependency_overrides[require_current_user] = lambda: SimpleNamespace(id=user_id)

    yield _set_user
    app.dependency_overrides.pop(require_current_user, None)


def _missing_warnings(payload: dict, name: str | None = None) -> list[str]:
    found = [warning for warning in payload["warnings"] if NOTICE in warning]
    return [warning for warning in found if name is None or f"'{name}'" in warning]


def _post(client, bid, **overrides) -> dict:
    response = _recommend(client, bid, overrides={**SCORE_TABLE_OVERRIDES, **overrides})
    assert response.status_code == 200, response.text
    return response.json()


def _small_bid(db):
    return _create_bid(
        db,
        method="시설분야용역 적격심사 추정가격 5억원 미만",
        base_amount=400_000_000,
        notice_no="EVAL-MISSING-SMALL",
    )


def test_each_missing_item_is_named_once_and_blocked_reason_explains(client, isolated_db, as_user):
    as_user(10)
    bid = _create_bid(isolated_db)

    payload = _post(client, bid, management_grade="AAA")

    assert payload["rule_id"] == ATTACH_01_RULE_ID
    assert payload["status"] == "blocked", payload
    assert payload["non_price_score"] == "10"
    assert len(_missing_warnings(payload, PERFORMANCE)) == 1
    assert len(_missing_warnings(payload, LABOR_PLAN)) == 1
    assert len(_missing_warnings(payload)) == 2
    assert payload["blocked_reason"].startswith("PRICE_BOUNDS_UNRESOLVED: ")
    assert f"{PERFORMANCE}, {LABOR_PLAN}" in payload["blocked_reason"]
    assert "0점으로 계산" in payload["blocked_reason"]


def test_under_500m_omits_absent_performance_item(client, isolated_db, as_user):
    as_user(10)

    payload = _post(client, _small_bid(isolated_db), management_grade="AAA")

    assert len(_missing_warnings(payload, LABOR_PLAN)) == 1
    assert len(_missing_warnings(payload)) == 1


def test_missing_management_grade_is_named(client, isolated_db, as_user):
    as_user(10)

    payload = _post(
        client, _create_bid(isolated_db), quant_items={"performance": 20.0, "labor_plan": 10.0}
    )

    assert len(_missing_warnings(payload, MANAGEMENT)) == 1
    assert len(_missing_warnings(payload)) == 1


def test_explicit_zero_and_member_grade_are_not_missing(client, isolated_db, as_user):
    as_user(10)
    _add_member_facts(isolated_db, 10, credit_grade="AAA ~ A-")
    bid = _create_bid(isolated_db)

    zero = _post(client, bid, quant_items={"performance": 0.0})

    assert _missing_warnings(zero, PERFORMANCE) == []
    assert _missing_warnings(zero, MANAGEMENT) == []
    assert len(_missing_warnings(zero, LABOR_PLAN)) == 1


def test_legacy_fields_are_not_missing(client, isolated_db, as_user):
    as_user(10)
    bid = _create_bid(isolated_db)
    body = {
        "bid_id": bid.id,
        "candidate_bid_amount": 450_000_000,
        "qualification_input": {
            **SCORE_TABLE_OVERRIDES,
            "performance_score": 20.0,
            "labor_plan_score": 10.0,
        },
    }

    payload = client.post("/api/v1/evaluations/analyze", json=body).json()

    assert payload["status"] == "success", payload
    assert _missing_warnings(payload, PERFORMANCE) == []
    assert _missing_warnings(payload, LABOR_PLAN) == []
    assert len(_missing_warnings(payload, MANAGEMENT)) == 1


def test_direct_total_and_local_table_stay_silent(client, isolated_db, as_user):
    as_user(10)

    total = _post(client, _create_bid(isolated_db), manual_non_price_score=30.0)
    local = _recommend(client, _create_local_bid(isolated_db)).json()
    named = _post(client, _small_bid(isolated_db))

    assert _missing_warnings(total) == []
    assert _missing_warnings(local) == []
    assert len(_missing_warnings(named)) == 2


def test_screen_warning_list_does_not_hide_missing_item_warnings(client, isolated_db, as_user):
    as_user(10)
    payload = _post(client, _create_bid(isolated_db))
    source = DETAIL_TEMPLATE.read_text(encoding="utf-8")
    body = source.split("function renderEvaluationWarnings", 1)[1].split("toggleClass", 1)[0]
    hidden_words = re.findall(r"w\.includes\('([^']+)'\)", body)

    missing = _missing_warnings(payload)

    assert hidden_words
    assert len(missing) == 3
    assert not [w for w in missing for word in hidden_words if word in w]
