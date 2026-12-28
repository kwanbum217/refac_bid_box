"""목록 칩 일괄 경로의 질의 예산과 응답 고정 시험(2026-12-03).

설계 정본: `docs/design/ai_bid_copilot_stages_design_20261130.md` 5.5, 5.9.

기준 커밋 23fd1432 에서 같은 픽스처로 받은 칩 응답을
`BASE_COMMIT_CHIPS_RESPONSE` 로 고정합니다. 질의를 3회로 통합하면서 응답의 키와
값이 달라지지 않았음을 이 값과 대조합니다. SQLite 인메모리 DB 만 씁니다.
"""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy import event

from src.app.core.timeutil import utcnow
from src.app.models.attachments import BidRiskFinding
from src.app.services.copilot.risk_scan import RULE_VERSION
from tests.test_copilot_api_20261201 import (
    _seed_interval,
    _seed_notice,
    api_client,  # noqa: F401 - pytest fixture
)

QUERY_BUDGET = 3
VARIED_NOTICES = [f"R26T2A{index:08d}" for index in range(1, 7)]

# 기준 커밋 23fd1432 에서 같은 픽스처로 받은 응답(테스트 파일 안에 고정).
BASE_COMMIT_CHIPS_RESPONSE = json.loads(
    """{"notices": [{"bid_ntce_no": "R26T2A00000001", "bid_ntce_ord": "000", "chips": [{"hint": "낙찰 구간(기초금액 대비) 95.00%", "key": "ai_summary", "label": "AI 요약", "tone": "blue"}, {"key": "qualification_ok", "label": "자격충족", "tone": "green"}], "found": true}, {"bid_ntce_no": "R26T2A00000002", "bid_ntce_ord": "000", "chips": [{"hint": "낙찰 구간(기초금액 대비) 95.00%", "key": "ai_summary", "label": "AI 요약", "tone": "blue"}, {"key": "region_limit", "label": "지역제한", "tone": "orange"}, {"key": "license_mismatch", "label": "면허불일치", "tone": "red"}], "found": true}, {"bid_ntce_no": "R26T2A00000003", "bid_ntce_ord": "000", "chips": [{"key": "ai_summary", "label": "AI 요약", "tone": "blue"}, {"key": "qualification_ok", "label": "자격충족", "tone": "green"}], "found": true}, {"bid_ntce_no": "R26T2A00000004", "bid_ntce_ord": "000", "chips": [{"hint": "낙찰 구간(기초금액 대비) 95.00%", "key": "ai_summary", "label": "AI 요약", "tone": "blue"}, {"key": "qualification_check", "label": "자격주의", "tone": "orange"}], "found": true}, {"bid_ntce_no": "R26T2A00000005", "bid_ntce_ord": "000", "chips": [{"hint": "리스크 높음 1건", "key": "ai_summary", "label": "AI 요약", "tone": "blue"}, {"key": "qualification_ok", "label": "자격충족", "tone": "green"}], "found": true}, {"bid_ntce_no": "R26T2A00000006", "bid_ntce_ord": "000", "chips": [], "found": false}], "tier": "free"}"""
)


def _seed_varied_notices(db: Any) -> None:
    """판정·시장·리스크 경우를 고루 담은 6건을 넣습니다. 6번은 일부러 비웁니다."""
    _seed_notice(db, no=VARIED_NOTICES[0])
    _seed_notice(
        db,
        no=VARIED_NOTICES[1],
        license_name="청소업/1265",
        region_name="부산광역시",
    )
    _seed_notice(
        db,
        no=VARIED_NOTICES[2],
        license_name=None,
        region_name=None,
        raw_rate=None,
    )
    _seed_notice(db, no=VARIED_NOTICES[3], region_name="서울특별시 강남구")
    _seed_notice(db, no=VARIED_NOTICES[4], institution="다른기관")
    db.add(
        BidRiskFinding(
            bid_ntce_no=VARIED_NOTICES[4],
            bid_ntce_ord="000",
            clause="unilateral_change",
            value="2.0",
            unit="‰",
            baseline="1.0",
            level="high",
            method="rule",
            rule_version=RULE_VERSION,
            created_at=utcnow(),
        )
    )
    db.commit()
    _seed_interval(db)


def test_chips_thirty_notices_stay_within_three_queries(
    api_client,  # noqa: F811 - pytest fixture
    isolated_db,
) -> None:
    for index in range(30):
        _seed_notice(isolated_db, no=f"R26T2{index:08d}")
    _seed_interval(isolated_db)

    statements: list[str] = []
    engine = isolated_db.get_bind()

    def _before_cursor_execute(conn, cursor, statement, parameters, context, executemany) -> None:
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", _before_cursor_execute)
    try:
        response = api_client.post(
            "/api/v1/copilot/chips",
            json={"notices": [{"no": f"R26T2{index:08d}"} for index in range(30)]},
        )
    finally:
        event.remove(engine, "before_cursor_execute", _before_cursor_execute)

    assert response.status_code == 200
    generation_statements = [
        statement for statement in statements if "accounts_session_generation" in statement
    ]
    counted = [
        statement
        for statement in statements
        if "accounts_customuser" not in statement and "accounts_session_generation" not in statement
    ]
    assert len(generation_statements) == 1, generation_statements
    assert len(counted) <= QUERY_BUDGET


def test_chips_response_matches_base_commit_snapshot(
    api_client,  # noqa: F811 - pytest fixture
    isolated_db,
) -> None:
    _seed_varied_notices(isolated_db)

    response = api_client.post(
        "/api/v1/copilot/chips",
        json={"notices": [{"no": no} for no in VARIED_NOTICES]},
    )

    assert response.status_code == 200
    assert response.json() == BASE_COMMIT_CHIPS_RESPONSE
