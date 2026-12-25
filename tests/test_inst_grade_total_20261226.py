"""환경공단과 졸음쉼터 기준의 정량점수 총점 직접 입력 시험."""

from __future__ import annotations

import pytest

from tests.test_inst_grade_tables_20261226 import (
    JEONJU,
    KECO,
    SUNCHEON,
    _bid,
    _recommend,
    _stubs,  # noqa: F401
    as_user,  # noqa: F401
)


@pytest.mark.parametrize("rule_id", [KECO, JEONJU, SUNCHEON])
@pytest.mark.parametrize("price", [300_000_000, 500_000_000])
@pytest.mark.parametrize(
    "extra", [{}, {"management_grade": "BBB0"}, {"quant_items": {"labor_plan": 10}}]
)
def test_manual_total_is_used(client, isolated_db, as_user, rule_id, price, extra):  # noqa: F811
    bid = _bid(isolated_db, rule_id, price)

    payload = _recommend(client, bid, manual_non_price_score=30, **extra)

    assert payload["rule_id"] == rule_id, payload
    assert payload["status"] == "success", payload
    assert payload["non_price_score"] == "30", payload
    assert payload["quant_source"] == "USER_INPUT_UNVERIFIED"
    assert payload["quant_score_table"] is None
    assert payload["local_quant_input_table"]["local_input"] is True
    assert payload["local_quant_input_table"]["credit_grades"]
