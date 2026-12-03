"""4단계 외부 연동 순수 계층 시험.

사업자번호 정규화·체크섬, 국세청 상태조회 클라이언트, 부정당제재 클라이언트와
판정 함수를 네트워크 없이 검증한다. 새 심볼은 기준 코드에서 수집 오류가 나지
않도록 각 시험 함수 안에서 import 한다.
"""

from __future__ import annotations

import hashlib
import hmac
import json
from datetime import date

import httpx
import pytest

CHECKSUM_WEIGHTS = (1, 3, 7, 1, 3, 7, 1, 3, 5)


def _client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def _nts_item(bizno: str, *, status_code: str = "01", status_label: str = "계속사업자") -> dict:
    return {
        "b_no": bizno,
        "b_stt": status_label,
        "b_stt_cd": status_code,
        "tax_type": "부가가치세 일반과세자",
        "end_dt": "",
    }


def _sanction_item(
    bizno: str,
    *,
    start: str = "20260101",
    end: str = "20260630",
    corp_name: str = "한빛산업",
) -> dict:
    return {
        "bizno": bizno,
        "corpNm": corp_name,
        "rsttBgnDate": start,
        "rsttEndDate": end,
        "unptRsttDocNm": "부정당업자 제재",
        "lawordNm": "국가를 당사자로 하는 계약에 관한 법률",
        "lawordArtclClause": "제27조제1항",
        "ntfcnDt": "20251220",
    }


def _nts_handler(calls: list[dict], *, status_code: int = 200, items_from_body: bool = True):
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        calls.append(
            {
                "service_key": request.url.params.get("serviceKey"),
                "biznos": list(body.get("b_no", [])),
            }
        )
        if status_code != 200:
            return httpx.Response(status_code, json={"error": "boom"})
        items = [_nts_item(bizno) for bizno in body["b_no"]] if items_from_body else []
        return httpx.Response(
            200,
            json={"status_code": "OK", "match_cnt": len(items), "data": items},
        )

    return handler


def test_normalize_bizno_strips_separators_and_rejects_foreign() -> None:
    from src.app.services.business.bizno import normalize_bizno

    assert normalize_bizno(" 124-81-00998 ") == "1248100998"
    assert normalize_bizno("124 81 00998") == "1248100998"
    assert normalize_bizno("F124810099") is None
    assert normalize_bizno("12345") is None
    assert normalize_bizno("") is None
    assert normalize_bizno(None) is None


def test_is_valid_bizno_matches_official_checksum() -> None:
    from src.app.services.business.bizno import is_valid_bizno

    # 손 계산: 1+6+21+4+15+42+7+24+45=165, +4=169, 10-9=1 이므로 10번째 자리는 1.
    assert is_valid_bizno("1234567891") is True
    assert is_valid_bizno("123-45-67891") is True
    assert is_valid_bizno("1234567890") is False
    assert is_valid_bizno("1234567892") is False
    assert is_valid_bizno("F123456789") is False


def test_bizno_lookup_hash_is_deterministic_hmac() -> None:
    from src.app.services.business.bizno import bizno_lookup_hash

    expected = hmac.new(b"unit-secret", b"1248100998", hashlib.sha256).hexdigest()
    assert bizno_lookup_hash("124-81-00998", secret="unit-secret") == expected
    assert bizno_lookup_hash("1248100998", secret="unit-secret") == expected
    assert bizno_lookup_hash("1248100998", secret="other-secret") != expected

    with pytest.raises(ValueError):
        bizno_lookup_hash("F124810099", secret="unit-secret")


def test_nts_blank_key_returns_disabled_without_http_call() -> None:
    from src.app.services.business.nts_client import (
        DISABLED_STATUS_CODE,
        fetch_business_status,
    )

    calls: list[dict] = []
    with _client(_nts_handler(calls)) as client:
        result = fetch_business_status(["124-81-00998"], client=client, service_key="  ")

    assert calls == []
    assert len(result) == 1
    assert result[0].bizno == "1248100998"
    assert result[0].status_code == DISABLED_STATUS_CODE
    assert result[0].tax_type is None
    assert result[0].closed_on is None


def test_nts_splits_requests_above_hundred_biznos() -> None:
    from src.app.services.business.nts_client import fetch_business_status

    calls: list[dict] = []
    biznos = [f"12345{index:05d}" for index in range(150)]
    with _client(_nts_handler(calls)) as client:
        result = fetch_business_status(biznos, client=client, service_key="key")

    assert [len(call["biznos"]) for call in calls] == [100, 50]
    assert len(result) == 150
    assert result[0].bizno == "1234500000"
    assert all(call["service_key"] == "key" for call in calls)


def test_nts_maps_status_fields_and_closed_on() -> None:
    from src.app.services.business.nts_client import fetch_business_status

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "status_code": "OK",
                "match_cnt": 1,
                "data": [
                    {
                        "b_no": "1248100998",
                        "b_stt": "폐업자",
                        "b_stt_cd": "03",
                        "tax_type": "국세청에 등록되지 않은 사업자등록번호입니다",
                        "end_dt": "20250131",
                    }
                ],
            },
        )

    with _client(handler) as client:
        result = fetch_business_status(["1248100998"], client=client, service_key="key")

    assert len(result) == 1
    status = result[0]
    assert status.status_code == "03"
    assert status.status_label == "폐업자"
    assert status.tax_type == "국세청에 등록되지 않은 사업자등록번호입니다"
    assert status.closed_on == date(2025, 1, 31)


def test_nts_retries_server_error_three_times_then_raises(monkeypatch) -> None:
    from src.app.services.business import nts_client

    monkeypatch.setattr(nts_client, "_sleep", lambda _seconds: None)
    calls: list[dict] = []
    with (
        _client(_nts_handler(calls, status_code=503)) as client,
        pytest.raises(nts_client.NTSClientError) as excinfo,
    ):
        nts_client.fetch_business_status(
            ["1248100998"], client=client, service_key="unit-key-value"
        )

    assert len(calls) == nts_client.MAX_RETRY_ATTEMPTS + 1
    assert "unit-key-value" not in str(excinfo.value)
    assert "1248100998" not in str(excinfo.value)


def test_nts_client_error_is_raised_immediately(monkeypatch) -> None:
    from src.app.services.business import nts_client

    monkeypatch.setattr(nts_client, "_sleep", lambda _seconds: None)
    calls: list[dict] = []
    with (
        _client(_nts_handler(calls, status_code=400)) as client,
        pytest.raises(nts_client.NTSClientError),
    ):
        nts_client.fetch_business_status(["1248100998"], client=client, service_key="key")

    assert len(calls) == 1


def test_sanction_blank_key_returns_empty_list_without_http_call() -> None:
    from src.app.services.business.sanction_client import fetch_sanctions

    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json={"body": {}})

    with _client(handler) as client:
        result = fetch_sanctions(
            client=client,
            service_key="",
            start_date=date(2026, 1, 1),
            end_date=date(2026, 1, 31),
        )

    assert calls == []
    assert result == []


def test_sanction_pages_and_maps_response_fields() -> None:
    from src.app.services.business.sanction_client import fetch_sanctions

    calls: list[httpx.URL] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url)
        page_no = int(request.url.params["pageNo"])
        items = (
            [
                _sanction_item("124-81-00998", corp_name="한빛산업"),
                _sanction_item("1234567891", corp_name="두리건설", start="20260210"),
            ]
            if page_no == 1
            else [_sanction_item("1111111111", corp_name="세모기술", start="20260301")]
        )
        return httpx.Response(
            200,
            json={
                "header": {"resultCode": "00", "resultMsg": "정상"},
                "body": {
                    "numOfRows": 2,
                    "pageNo": page_no,
                    "totalCount": 3,
                    "items": {"item": items},
                },
            },
        )

    with _client(handler) as client:
        result = fetch_sanctions(
            client=client,
            service_key="unit-key-value",
            start_date=date(2026, 1, 1),
            end_date=date(2026, 1, 31),
            page_size=2,
        )

    assert len(calls) == 2
    assert calls[0].params["inqryBgnDt"] == "202601010000"
    assert calls[0].params["inqryEndDt"] == "202601312359"
    assert calls[0].params["numOfRows"] == "2"
    assert calls[0].params["ServiceKey"] == "unit-key-value"
    assert [item.bizno for item in result] == ["1248100998", "1234567891", "1111111111"]
    assert result[0].corp_name == "한빛산업"
    assert result[0].sanction_type == "부정당제재"
    assert result[0].start_date == date(2026, 1, 1)
    assert result[0].end_date == date(2026, 6, 30)
    assert result[0].reason == (
        "처분 문서: 부정당업자 제재 국가를 당사자로 하는 계약에 관한 법률 제27조제1항"
    )
    assert result[0].source_ref == "1248100998:20260101:20251220"


def test_sanction_single_item_object_and_missing_end_date() -> None:
    from src.app.services.business.sanction_client import fetch_sanctions

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "header": {"resultCode": "00"},
                "body": {
                    "numOfRows": 100,
                    "pageNo": 1,
                    "totalCount": 1,
                    "items": {"item": _sanction_item("1248100998", end="")},
                },
            },
        )

    with _client(handler) as client:
        result = fetch_sanctions(
            client=client,
            service_key="key",
            start_date=date(2026, 1, 1),
            end_date=date(2026, 1, 31),
        )

    assert len(result) == 1
    assert result[0].end_date is None


def test_sanction_retries_server_error_and_raises_on_client_error(monkeypatch) -> None:
    from src.app.services.business import sanction_client

    monkeypatch.setattr(sanction_client, "_sleep", lambda _seconds: None)

    retry_calls: list[httpx.Request] = []

    def failing(request: httpx.Request) -> httpx.Response:
        retry_calls.append(request)
        return httpx.Response(500, json={"error": "boom"})

    with _client(failing) as client, pytest.raises(sanction_client.SanctionClientError) as excinfo:
        sanction_client.fetch_sanctions(
            client=client,
            service_key="unit-key-value",
            start_date=date(2026, 1, 1),
            end_date=date(2026, 1, 31),
        )

    assert len(retry_calls) == sanction_client.MAX_RETRY_ATTEMPTS + 1
    assert "unit-key-value" not in str(excinfo.value)

    client_error_calls: list[httpx.Request] = []

    def rejecting(request: httpx.Request) -> httpx.Response:
        client_error_calls.append(request)
        return httpx.Response(403, json={"error": "forbidden"})

    with _client(rejecting) as client, pytest.raises(sanction_client.SanctionClientError):
        sanction_client.fetch_sanctions(
            client=client,
            service_key="key",
            start_date=date(2026, 1, 1),
            end_date=date(2026, 1, 31),
        )

    assert len(client_error_calls) == 1


def test_judge_sanction_boundaries_and_history() -> None:
    from src.app.services.business.sanction_client import Sanction, judge_sanction

    sanction = Sanction(
        bizno="1248100998",
        corp_name="한빛산업",
        sanction_type="부정당업자 제재",
        start_date=date(2026, 1, 1),
        end_date=date(2026, 6, 30),
        reason=None,
        source_ref="1248100998:20260101:20251220",
    )

    assert judge_sanction([sanction], bid_close_date=date(2026, 1, 1)) == "fail"
    assert judge_sanction([sanction], bid_close_date=date(2026, 3, 15)) == "fail"
    assert judge_sanction([sanction], bid_close_date=date(2026, 6, 30)) == "fail"
    assert judge_sanction([sanction], bid_close_date=date(2025, 12, 31)) == "warn"
    assert judge_sanction([sanction], bid_close_date=date(2026, 7, 1)) == "warn"
    assert judge_sanction([], bid_close_date=date(2026, 3, 15)) == "ok"

    ongoing = Sanction(
        bizno="1248100998",
        corp_name="한빛산업",
        sanction_type="부정당업자 제재",
        start_date=date(2026, 1, 1),
        end_date=None,
        reason=None,
        source_ref="1248100998:20260101:",
    )
    assert judge_sanction([ongoing], bid_close_date=date(2027, 1, 1)) == "fail"
    assert judge_sanction([ongoing], bid_close_date=date(2025, 12, 31)) == "warn"
