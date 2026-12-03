"""부정당제재 응답 필드 길이 매핑 시험 (2026-12-03).

실제 응답의 `unptRsttDocNm` 은 '기관-문서번호(날짜)[처분명]' 형태의 문서명
전체라 `sanction_type String(50)` 을 넘겨 DataError 1406 으로 일일 수집이
실패했다. 응답의 업체명·사업자번호·문서명은 모두 가상값을 쓴다. SQLite 는
VARCHAR 길이를 강제하지 않으므로 매핑 결과 길이를 모델 컬럼 상한과 직접
대조한다.
"""

from __future__ import annotations

from datetime import date
from typing import Any

import httpx

FAKE_BIZNO = "1234567891"
BRACKET_DOC = (
    "서울특별시교육청 교육재정과-25684(2026.10.2.)[부정당업자 입찰 참가자격 제한 처분 실시]"
)
LAW_NAME = "국가를 당사자로 하는 계약에 관한 법률"
LAW_CLAUSE = "제27조제1항"


def _client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def _item(**overrides: Any) -> dict[str, Any]:
    item: dict[str, Any] = {
        "bizno": FAKE_BIZNO,
        "corpNm": "가상산업",
        "rsttBgnDate": "2026-11-20",
        "rsttEndDate": "2027-05-19",
        "unptRsttDocNm": "부정당업자 제재",
        "lawordNm": LAW_NAME,
        "lawordArtclClause": LAW_CLAUSE,
        "ntfcnDt": "2026-11-12 13:51",
    }
    item.update(overrides)
    return item


def _fetch(items: list[dict[str, Any]]):
    from src.app.services.business.sanction_client import fetch_sanctions

    payload = {
        "response": {
            "header": {"resultCode": "00", "resultMsg": "정상"},
            "body": {
                "numOfRows": len(items),
                "pageNo": 1,
                "totalCount": len(items),
                "items": items,
            },
        }
    }

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payload)

    with _client(handler) as client:
        return fetch_sanctions(
            client=client,
            service_key="unit-key",
            start_date=date(2026, 11, 1),
            end_date=date(2026, 12, 3),
        )


def _model_limits() -> dict[str, int]:
    from src.app.models.business import G2BSanction

    columns = G2BSanction.__table__.columns
    return {
        "bizno": columns["bizno"].type.length,
        "corp_name": columns["corp_name"].type.length,
        "sanction_type": columns["sanction_type"].type.length,
        "source_ref": columns["source_ref"].type.length,
    }


def test_real_shape_document_name_fits_sanction_type() -> None:
    items = _fetch([_item(unptRsttDocNm=BRACKET_DOC)])

    assert len(items) == 1
    sanction = items[0]
    assert sanction.sanction_type == "입찰참가자격 제한"
    assert len(sanction.sanction_type) <= 50


def test_original_document_name_is_kept_in_reason() -> None:
    items = _fetch([_item(unptRsttDocNm=BRACKET_DOC)])

    reason = items[0].reason or ""
    assert reason.startswith(f"처분 문서: {BRACKET_DOC}")
    assert LAW_NAME in reason
    assert LAW_CLAUSE in reason


def test_all_mapped_text_fields_fit_model_columns() -> None:
    limits = _model_limits()
    items = _fetch(
        [
            _item(
                corpNm="가상긴업체명" * 40,
                unptRsttDocNm="가" * 300,
                ntfcnDt="9" * 300,
            )
        ]
    )

    sanction = items[0]
    assert len(sanction.bizno) <= limits["bizno"]
    assert len(sanction.corp_name) <= limits["corp_name"]
    assert len(sanction.sanction_type) <= limits["sanction_type"]
    assert len(sanction.source_ref) <= limits["source_ref"]


def test_progress_name_boundary_lengths() -> None:
    items = _fetch(
        [
            _item(bizno="1234567891", unptRsttDocNm="문서-1", rsttProgrsNm="나" * 49),
            _item(bizno="1234567892", unptRsttDocNm="문서-2", rsttProgrsNm="다" * 50),
            _item(bizno="1234567893", unptRsttDocNm="문서-3", rsttProgrsNm="라" * 51),
        ]
    )

    assert [len(item.sanction_type) for item in items] == [49, 50, 50]
    assert items[0].sanction_type == "나" * 49
    assert items[1].sanction_type == "다" * 50
    assert items[2].sanction_type == "라" * 50
    assert items[2].reason is not None
    assert "문서-3" in items[2].reason


def test_document_name_without_disposition_uses_fixed_type() -> None:
    items = _fetch([_item(unptRsttDocNm="부정당업자 제재")])

    assert items[0].sanction_type == "부정당제재"
    assert items[0].reason == f"처분 문서: 부정당업자 제재 {LAW_NAME} {LAW_CLAUSE}"


def test_empty_document_name_uses_fixed_sanction_type() -> None:
    items = _fetch([_item(unptRsttDocNm="")])

    assert items[0].sanction_type == "부정당제재"
    assert items[0].reason == f"{LAW_NAME} {LAW_CLAUSE}"


def test_long_bracket_name_keeps_fixed_type_and_reason() -> None:
    doc_name = "고양시청 감사담당관-1(2026.1.1.)[" + "마" * 70 + "]"
    items = _fetch([_item(unptRsttDocNm=doc_name)])

    assert items[0].sanction_type == "부정당제재"
    assert items[0].reason is not None
    assert doc_name in items[0].reason


def test_store_fits_sanction_built_without_client(monkeypatch) -> None:
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import StaticPool

    from src.app.core.db import Base
    from src.app.models.business import G2BSanction
    from src.app.services.business import sanction_store
    from src.app.services.business.sanction_client import Sanction

    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine, tables=[G2BSanction.__table__])
    factory = sessionmaker(bind=engine, expire_on_commit=False)

    long_sanction = Sanction(
        bizno="9" * 30,
        corp_name="마" * 300,
        sanction_type="바" * 300,
        start_date=date(2026, 11, 20),
        end_date=None,
        reason="사유",
        source_ref="사" * 300,
    )
    monkeypatch.setattr(sanction_store, "fetch_sanctions", lambda **kwargs: [long_sanction])

    limits = _model_limits()
    session = factory()
    try:
        with _client(lambda request: httpx.Response(200, json={})) as client:
            result = sanction_store.ingest_sanctions(
                session,
                client=client,
                service_key="unit-key",
                start_date=date(2026, 11, 1),
                end_date=date(2026, 12, 3),
            )
        rows = session.query(G2BSanction).all()
    finally:
        session.close()

    assert result.inserted == 1
    assert len(rows) == 1
    row = rows[0]
    assert len(row.bizno) <= limits["bizno"]
    assert len(row.corp_name) <= limits["corp_name"]
    assert len(row.sanction_type) <= limits["sanction_type"]
    assert len(row.source_ref or "") <= limits["source_ref"]
