"""국세청 사업자등록 상태조회 API 클라이언트 (결정 D4-2).

상태조회는 사업자번호만으로 휴업·폐업·과세유형을 확인한다. 키가 비어 있으면
HTTP 를 호출하지 않고 status_code 'disabled' 결과를 돌려준다. 이 모듈은 응답
파싱까지만 담당하며 DB 저장·스케줄은 범위 밖이다.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

import httpx

from src.app.services.business.bizno import normalize_bizno

logger = logging.getLogger(__name__)

NTS_STATUS_URL = "https://api.odcloud.kr/api/nts-businessman/v1/status"
MAX_BIZNOS_PER_REQUEST = 100
MAX_RETRY_ATTEMPTS = 3
RETRY_BACKOFF_SECONDS = 0.5
REQUEST_TIMEOUT_SECONDS = 10.0
DISABLED_STATUS_CODE = "disabled"
DISABLED_STATUS_LABEL = "기능 꺼짐 (키 미설정)"

_DATE_FORMATS = ("%Y%m%d", "%Y-%m-%d", "%Y%m%d%H%M%S")


class NTSClientError(RuntimeError):
    """국세청 상태조회 호출·응답 오류."""


@dataclass(frozen=True)
class BusinessStatus:
    bizno: str
    status_code: str
    status_label: str
    tax_type: str | None
    closed_on: date | None


def fetch_business_status(
    biznos: Iterable[str],
    *,
    client: httpx.Client,
    service_key: str,
    chunk_size: int = MAX_BIZNOS_PER_REQUEST,
) -> list[BusinessStatus]:
    """사업자번호 상태를 조회한다. 100건을 넘으면 나눠 호출한다."""
    normalized = [value for raw in biznos if (value := normalize_bizno(raw)) is not None]
    if not service_key.strip():
        return [_disabled_status(bizno) for bizno in normalized]
    if not normalized:
        return []
    if chunk_size < 1:
        raise ValueError("chunk_size 는 1 이상이어야 합니다.")

    results: list[BusinessStatus] = []
    for index in range(0, len(normalized), chunk_size):
        chunk = normalized[index : index + chunk_size]
        payload = _request_page(client, service_key=service_key, biznos=chunk)
        results.extend(_parse_status_payload(payload))
    return results


def _disabled_status(bizno: str) -> BusinessStatus:
    return BusinessStatus(
        bizno=bizno,
        status_code=DISABLED_STATUS_CODE,
        status_label=DISABLED_STATUS_LABEL,
        tax_type=None,
        closed_on=None,
    )


def _request_page(
    client: httpx.Client,
    *,
    service_key: str,
    biznos: list[str],
) -> Any:
    last_error = "응답 없음"
    for attempt in range(1, MAX_RETRY_ATTEMPTS + 2):
        try:
            response = client.post(
                NTS_STATUS_URL,
                params={"serviceKey": service_key},
                json={"b_no": biznos},
                timeout=REQUEST_TIMEOUT_SECONDS,
            )
        except (httpx.TimeoutException, httpx.TransportError):
            last_error = "연결 실패"
        else:
            if response.status_code >= 500:
                last_error = f"HTTP {response.status_code}"
            elif response.status_code >= 400:
                raise NTSClientError(
                    f"국세청 상태조회 응답 오류(HTTP {response.status_code})"
                ) from None
            else:
                return _decode_json(response)

        if attempt <= MAX_RETRY_ATTEMPTS:
            _sleep(RETRY_BACKOFF_SECONDS * attempt)

    raise NTSClientError(f"국세청 상태조회 호출이 실패했습니다({last_error}).")


def _decode_json(response: httpx.Response) -> Any:
    try:
        return response.json()
    except ValueError:
        raise NTSClientError("국세청 상태조회 응답을 JSON 으로 해석할 수 없습니다.") from None


def _parse_status_payload(payload: Any) -> list[BusinessStatus]:
    if not isinstance(payload, dict):
        raise NTSClientError("국세청 상태조회 응답 형식이 올바르지 않습니다.")
    data = payload.get("data")
    if not isinstance(data, list):
        raise NTSClientError("국세청 상태조회 응답에 data 배열이 없습니다.")

    statuses: list[BusinessStatus] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        raw_bizno = str(item.get("b_no") or "").strip()
        statuses.append(
            BusinessStatus(
                bizno=normalize_bizno(raw_bizno) or raw_bizno,
                status_code=str(item.get("b_stt_cd") or "").strip(),
                status_label=str(item.get("b_stt") or "").strip(),
                tax_type=str(item.get("tax_type") or "").strip() or None,
                closed_on=_parse_date(item.get("end_dt")),
            )
        )
    return statuses


def _parse_date(value: Any) -> date | None:
    if value in (None, ""):
        return None
    text = str(value).strip()
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def _sleep(seconds: float) -> None:
    time.sleep(seconds)
