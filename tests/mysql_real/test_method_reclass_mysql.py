"""적격심사 판정 저장·조회 질의를 실제 MySQL 8 에서 검증합니다.

MySQL 전용 `ON DUPLICATE KEY UPDATE`, 영향 행 수, `ROW_NUMBER()` 창 함수,
`utf8mb4` 튜플 IN 비교를 전용 스키마의 MySQL 에서 실행합니다.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from src.app.models.method_reclass import (
    VERDICT_NOT_QUALIFICATION,
    VERDICT_QUALIFICATION,
    VERDICT_UNDETERMINED,
    NoticeMethodReclassification,
)
from src.app.services.method_reclass_rules import RULE_VERSION
from src.app.services.method_reclass_store import (
    MethodReclassification,
    insert_reclassifications_if_absent,
    latest_verdicts,
    lookup_method_reclassification,
    lookup_method_reclassifications,
    qualification_notice_keys,
    upsert_reclassifications,
)

pytestmark = pytest.mark.mysql_real

NOTICE_A = ("R26BK00000101", "000")
NOTICE_B = ("R26BK00000102", "000")
NOTICE_C = ("R26BK00000103", "000")
NOTICE_D = ("R26BK00000104", "000")


def _row(**overrides: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "bid_ntce_no": NOTICE_A[0],
        "bid_ntce_ord": NOTICE_A[1],
        "category": "용역",
        "source_method_code": "02",
        "verdict": VERDICT_QUALIFICATION,
        "standard_name": "용역 적격심사 세부기준",
        "standard_issuer": "기획재정부",
        "standard_ref": "별표 2",
        "rule_key": "servc_quant_pass_85",
        "pass_score": Decimal("85.00"),
        "file_id": None,
        "location": "p.3",
        "quote": "정량평가 배점 합계 85점 이상이면 적격으로 본다.",
        "rule_version": RULE_VERSION,
        "judged_at": datetime(2026, 12, 1, 9, 0, 0),
    }
    row.update(overrides)
    return row


def _all_rows(session: Session) -> list[NoticeMethodReclassification]:
    return list(
        session.execute(
            select(NoticeMethodReclassification).order_by(
                NoticeMethodReclassification.bid_ntce_no,
                NoticeMethodReclassification.rule_version,
            )
        )
        .scalars()
        .all()
    )


def test_upsert_uses_mysql_on_duplicate_key_update(mysql_real_session: Session) -> None:
    session = mysql_real_session
    assert session.get_bind().dialect.name == "mysql"

    saved = upsert_reclassifications(session, [_row()])
    assert saved == 1
    rows = _all_rows(session)
    assert len(rows) == 1
    assert rows[0].verdict == VERDICT_QUALIFICATION
    assert rows[0].standard_name == "용역 적격심사 세부기준"
    assert Decimal(rows[0].pass_score) == Decimal("85.00")

    saved = upsert_reclassifications(
        session,
        [
            _row(
                verdict=VERDICT_NOT_QUALIFICATION,
                rule_key=None,
                pass_score=Decimal("90.00"),
                quote="정량평가 기준이 없다.",
                judged_at=datetime(2026, 12, 2, 9, 0, 0),
            )
        ],
    )
    assert saved == 1
    rows = _all_rows(session)
    assert len(rows) == 1
    assert rows[0].verdict == VERDICT_NOT_QUALIFICATION
    assert rows[0].rule_key is None
    assert Decimal(rows[0].pass_score) == Decimal("90.00")
    assert rows[0].quote == "정량평가 기준이 없다."
    assert rows[0].judged_at == datetime(2026, 12, 2, 9, 0, 0)

    saved = upsert_reclassifications(
        session,
        [
            _row(verdict=VERDICT_NOT_QUALIFICATION, quote="첫 행"),
            _row(
                verdict=VERDICT_QUALIFICATION,
                quote="마지막 행",
                judged_at=datetime(2026, 12, 3, 9, 0, 0),
            ),
        ],
    )
    assert saved == 2
    rows = _all_rows(session)
    assert len(rows) == 1
    assert rows[0].verdict == VERDICT_QUALIFICATION
    assert rows[0].quote == "마지막 행"
    assert rows[0].judged_at == datetime(2026, 12, 3, 9, 0, 0)

    upsert_reclassifications(
        session,
        [
            _row(
                bid_ntce_no=NOTICE_B[0],
                bid_ntce_ord=NOTICE_B[1],
                source_method_code=None,
                verdict=VERDICT_UNDETERMINED,
                standard_name=None,
                standard_issuer=None,
                standard_ref=None,
                rule_key=None,
                pass_score=None,
                file_id=None,
                location=None,
                quote=None,
            )
        ],
    )
    minimal = next(row for row in _all_rows(session) if row.bid_ntce_no == NOTICE_B[0])
    assert minimal.source_method_code is None
    assert minimal.standard_name is None
    assert minimal.standard_issuer is None
    assert minimal.standard_ref is None
    assert minimal.rule_key is None
    assert minimal.pass_score is None
    assert minimal.file_id is None
    assert minimal.location is None
    assert minimal.quote is None
    assert minimal.verdict == VERDICT_UNDETERMINED


def test_insert_if_absent_keeps_existing_row_on_mysql(mysql_real_session: Session) -> None:
    session = mysql_real_session
    assert session.get_bind().dialect.name == "mysql"

    assert insert_reclassifications_if_absent(session, [_row()]) == 1
    rows = _all_rows(session)
    assert len(rows) == 1
    assert rows[0].verdict == VERDICT_QUALIFICATION

    inserted = insert_reclassifications_if_absent(
        session,
        [
            _row(
                verdict=VERDICT_NOT_QUALIFICATION,
                quote="기존 행을 바꾸면 안 된다.",
                judged_at=datetime(2026, 12, 5, 9, 0, 0),
            )
        ],
    )
    assert inserted == 0
    rows = _all_rows(session)
    assert len(rows) == 1
    assert rows[0].verdict == VERDICT_QUALIFICATION
    assert rows[0].quote == "정량평가 배점 합계 85점 이상이면 적격으로 본다."
    assert rows[0].judged_at == datetime(2026, 12, 1, 9, 0, 0)

    assert (
        insert_reclassifications_if_absent(
            session,
            [
                _row(bid_ntce_no=NOTICE_C[0], bid_ntce_ord=NOTICE_C[1]),
                _row(bid_ntce_no=NOTICE_C[0], bid_ntce_ord=NOTICE_C[1], quote="중복 행"),
            ],
        )
        == 1
    )
    rows = _all_rows(session)
    assert len(rows) == 2
    duplicated = next(row for row in rows if row.bid_ntce_no == NOTICE_C[0])
    assert duplicated.quote == "정량평가 배점 합계 85점 이상이면 적격으로 본다."


def test_insert_if_absent_counts_collation_equivalent_keys_on_mysql(
    mysql_real_session: Session,
) -> None:
    session = mysql_real_session
    assert session.get_bind().dialect.name == "mysql"

    inserted = insert_reclassifications_if_absent(
        session,
        [
            _row(bid_ntce_no="R26BK00000801", bid_ntce_ord="000", quote="대문자 키"),
            _row(bid_ntce_no="r26bk00000801", bid_ntce_ord="000", quote="소문자 키"),
            _row(bid_ntce_no="R26BK00000802", bid_ntce_ord="000", quote="기준 키"),
            _row(bid_ntce_no="R26BK00000802 ", bid_ntce_ord="000", quote="후행 공백 키"),
        ],
    )
    assert inserted == 2
    rows = _all_rows(session)
    assert len(rows) == 2
    by_key = {row.bid_ntce_no.strip().casefold(): row for row in rows}
    assert by_key["r26bk00000801"].quote == "대문자 키"
    assert by_key["r26bk00000802"].quote == "기준 키"

    inserted = insert_reclassifications_if_absent(
        session,
        [
            _row(bid_ntce_no="r26bk00000801 ", bid_ntce_ord="000", quote="기존 키와 동등"),
            _row(bid_ntce_no="R26BK00000803", bid_ntce_ord="000", quote="새 키"),
            _row(bid_ntce_no="r26bk00000803", bid_ntce_ord="000", quote="새 키의 소문자"),
        ],
    )
    assert inserted == 1
    rows = _all_rows(session)
    assert len(rows) == 3
    by_key = {row.bid_ntce_no.strip().casefold(): row for row in rows}
    assert by_key["r26bk00000801"].quote == "대문자 키"
    assert by_key["r26bk00000803"].quote == "새 키"


def test_latest_verdicts_and_qualification_keys_use_mysql_window_functions(
    mysql_real_session: Session,
) -> None:
    session = mysql_real_session
    assert session.get_bind().dialect.name == "mysql"

    upsert_reclassifications(
        session,
        [
            _row(
                bid_ntce_no=NOTICE_A[0],
                bid_ntce_ord=NOTICE_A[1],
                category="용역",
                verdict=VERDICT_QUALIFICATION,
                judged_at=datetime(2026, 12, 1, 9, 0, 0),
            ),
            _row(
                bid_ntce_no=NOTICE_B[0],
                bid_ntce_ord=NOTICE_B[1],
                category="용역",
                rule_version="r16-old",
                verdict=VERDICT_QUALIFICATION,
                judged_at=datetime(2026, 12, 1, 10, 0, 0),
            ),
            _row(
                bid_ntce_no=NOTICE_B[0],
                bid_ntce_ord=NOTICE_B[1],
                category="용역",
                rule_version=RULE_VERSION,
                verdict=VERDICT_NOT_QUALIFICATION,
                judged_at=datetime(2026, 12, 1, 11, 0, 0),
            ),
            _row(
                bid_ntce_no=NOTICE_C[0],
                bid_ntce_ord=NOTICE_C[1],
                category="공사",
                verdict=VERDICT_QUALIFICATION,
                judged_at=datetime(2026, 12, 1, 9, 0, 0),
            ),
            _row(
                bid_ntce_no=NOTICE_D[0],
                bid_ntce_ord=NOTICE_D[1],
                category="용역",
                rule_version="r16-old",
                verdict=VERDICT_NOT_QUALIFICATION,
                judged_at=datetime(2026, 12, 1, 12, 0, 0),
            ),
            _row(
                bid_ntce_no=NOTICE_D[0],
                bid_ntce_ord=NOTICE_D[1],
                category="용역",
                rule_version=RULE_VERSION,
                verdict=VERDICT_QUALIFICATION,
                judged_at=datetime(2026, 12, 1, 12, 0, 0),
            ),
        ],
    )

    latest = latest_verdicts(
        session,
        [NOTICE_A, NOTICE_B, NOTICE_C, NOTICE_D, ("R26BK00000999", "000")],
    )
    assert set(latest) == {NOTICE_A, NOTICE_B, NOTICE_C, NOTICE_D}
    assert latest[NOTICE_A].verdict == VERDICT_QUALIFICATION
    assert latest[NOTICE_B].verdict == VERDICT_NOT_QUALIFICATION
    assert latest[NOTICE_B].rule_version == RULE_VERSION
    assert latest[NOTICE_C].category == "공사"
    assert latest[NOTICE_D].rule_version == RULE_VERSION
    assert latest[NOTICE_D].verdict == VERDICT_QUALIFICATION

    latest_current = latest_verdicts(
        session,
        [NOTICE_A, NOTICE_B, NOTICE_C, NOTICE_D],
        rule_version=RULE_VERSION,
    )
    assert set(latest_current) == {NOTICE_A, NOTICE_B, NOTICE_C, NOTICE_D}

    assert qualification_notice_keys(session, "용역", rule_version=RULE_VERSION) == [
        NOTICE_A,
        NOTICE_D,
    ]
    assert qualification_notice_keys(session, "용역") == [NOTICE_A, NOTICE_D]
    assert qualification_notice_keys(session, "공사", rule_version=RULE_VERSION) == [NOTICE_C]


def test_lookup_method_reclassifications_reads_mysql_numeric_and_quote(
    mysql_real_session: Session,
) -> None:
    session = mysql_real_session
    assert session.get_bind().dialect.name == "mysql"

    upsert_reclassifications(
        session,
        [
            _row(
                bid_ntce_no=NOTICE_A[0],
                bid_ntce_ord=NOTICE_A[1],
                category="용역",
                verdict=VERDICT_QUALIFICATION,
                rule_key="servc_quant_pass_85",
                pass_score=Decimal("85.00"),
                quote="정량평가 배점 합계 85점 이상이면 적격으로 본다.",
            )
        ],
    )

    found = lookup_method_reclassifications(
        session,
        [
            (NOTICE_A[0], NOTICE_A[1], "용역"),
            (NOTICE_A[0], NOTICE_A[1], "공사"),
            ("R26BK00000999", "000", "용역"),
        ],
    )
    assert found == {
        (NOTICE_A[0], NOTICE_A[1], "용역"): MethodReclassification(
            verdict=VERDICT_QUALIFICATION,
            rule_key="servc_quant_pass_85",
            quote="정량평가 배점 합계 85점 이상이면 적격으로 본다.",
            pass_score=Decimal("85.00"),
            standard_issuer="기획재정부",
        )
    }
    assert (
        lookup_method_reclassification(session, NOTICE_A[0], NOTICE_A[1], "용역")
        == found[(NOTICE_A[0], NOTICE_A[1], "용역")]
    )
    assert lookup_method_reclassification(session, NOTICE_A[0], NOTICE_A[1], "공사") is None
