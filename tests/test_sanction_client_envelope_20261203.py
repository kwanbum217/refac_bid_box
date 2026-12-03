"""부정당제재 응답 봉투 해석 시험 (2026-12-03).

같은 게이트웨이(UsrInfoService02)의 실제 성공 응답은 `response.header/body`
로 한 번 감싸서 오고, 인증·한도 오류는 `OpenAPI_ServiceResponse` 봉투로 온다.
기존 클라이언트는 최상위 `body` 만 읽어 매일 `body 가 없습니다` 로 실패했다.
응답 원문의 키·사업자번호·대표자명은 모두 가짜 값으로 바꿔 쓴다.
"""

from __future__ import annotations

from datetime import date
from typing import Any

import httpx

FAKE_BIZNO = "1234567891"


def _client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def _json_handler(payload: dict[str, Any], status_code: int = 200):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            status_code,
            json=payload,
            headers={"content-type": "application/json"},
        )

    return handler


def _wrapped(items: list[dict[str, Any]], total_count: int | None = None) -> dict[str, Any]:
    return {
        "response": {
            "header": {"resultCode": "00", "resultMsg": "NORMAL SERVICE."},
            "body": {
                "numOfRows": len(items),
                "pageNo": 1,
                "totalCount": len(items) if total_count is None else total_count,
                "items": {"item": items},
            },
        }
    }


def _item() -> dict[str, Any]:
    return {
        "bizno": FAKE_BIZNO,
        "corpNm": "가짜산업",
        "rsttBgnDate": "20260101",
        "rsttEndDate": "20260630",
        "unptRsttDocNm": "부정당업자 제재",
        "lawordNm": "국가를 당사자로 하는 계약에 관한 법률",
        "lawordArtclClause": "제27조제1항",
        "ntfcnDt": "20251220",
    }


def _fetch(payload: dict[str, Any], *, status_code: int = 200):
    from src.app.services.business.sanction_client import fetch_sanctions

    with _client(_json_handler(payload, status_code)) as client:
        return fetch_sanctions(
            client=client,
            service_key="unit-key",
            start_date=date(2026, 1, 1),
            end_date=date(2026, 1, 31),
        )


def test_response_wrapped_success_is_parsed() -> None:
    result = _fetch(_wrapped([_item()]))

    assert len(result) == 1
    assert result[0].bizno == FAKE_BIZNO
    assert result[0].corp_name == "가짜산업"
    assert result[0].start_date == date(2026, 1, 1)
    assert result[0].end_date == date(2026, 6, 30)


def test_response_wrapped_empty_result_returns_empty_list() -> None:
    result = _fetch(_wrapped([], total_count=0))

    assert result == []


def test_openapi_error_envelope_reports_reason_code() -> None:
    import pytest

    from src.app.services.business.sanction_client import SanctionClientError

    payload = {
        "OpenAPI_ServiceResponse": {
            "cmmMsgHeader": {
                "errMsg": "SERVICE_KEY_IS_NOT_REGISTERED_ERROR",
                "returnAuthMsg": "등록되지 않은 서비스키",
                "returnReasonCode": "30",
            }
        }
    }

    with pytest.raises(SanctionClientError) as exc_info:
        _fetch(payload)

    message = str(exc_info.value)
    assert "returnReasonCode=30" in message
    assert "SERVICE_KEY_IS_NOT_REGISTERED_ERROR" in message


def test_http_error_envelope_reports_reason_code() -> None:
    import pytest

    from src.app.services.business.sanction_client import SanctionClientError

    payload = {
        "OpenAPI_ServiceResponse": {
            "cmmMsgHeader": {
                "errMsg": "SERVICE_KEY_IS_NOT_REGISTERED_ERROR",
                "returnAuthMsg": "등록되지 않은 서비스키",
                "returnReasonCode": "30",
            }
        }
    }

    with pytest.raises(SanctionClientError) as exc_info:
        _fetch(payload, status_code=403)

    message = str(exc_info.value)
    assert "HTTP 403" in message
    assert "returnReasonCode=30" in message


def test_legacy_unwrapped_body_still_parses() -> None:
    payload = {
        "header": {"resultCode": "00", "resultMsg": "NORMAL SERVICE."},
        "body": {
            "numOfRows": 1,
            "pageNo": 1,
            "totalCount": 1,
            "items": {"item": [_item()]},
        },
    }

    result = _fetch(payload)

    assert [item.bizno for item in result] == [FAKE_BIZNO]


def test_missing_body_with_normal_header_returns_empty_list() -> None:
    payload = {"response": {"header": {"resultCode": "00", "resultMsg": "NORMAL SERVICE."}}}

    assert _fetch(payload) == []
