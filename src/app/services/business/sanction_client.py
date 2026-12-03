"""조달청 부정당제재 API(getUnptRsttCorpInfo02) 클라이언트와 판정.

설계서 8.2 와 조사 보고서 2절·5.1 매핑을 따른다. API 는 조회 시점에 유효한
제재만 반환하므로 이력 누적은 호출자 몫이며, 이 모듈은 응답 파싱과 페이지
순회까지만 담당한다.
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

import httpx

from src.app.services.business.bizno import normalize_bizno

logger = logging.getLogger(__name__)

SANCTION_API_URL = "https://apis.data.go.kr/1230000/ao/UsrInfoService02/getUnptRsttCorpInfo02"
# 조회구분(inqryDiv). 명세상 1 은 사업자등록번호 단건 조회이고, 2 는
# 제재시작일자(rsttBgnDate) 기간 조회다. 실제 응답으로 확인했다: 2 로
# 2026-11-20~21 창을 조회하면 rsttBgnDate 가 그 구간인 행이 오고,
# 같은 창을 1·3 으로 조회하면 0건이다. 3 의 날짜 축은 명세에 없고
# 제재 시작·통보·종료일 창 모두 0건이라 쓰지 않는다. 일일 수집은
# 제재시작일 구간을 이어 붙이는 방식이므로 2 를 쓴다.
SANCTION_INQUIRY_DIV_START_DATE = "2"
DEFAULT_PAGE_SIZE = 100
MAX_PAGES = 1000
MAX_RETRY_ATTEMPTS = 3
RETRY_BACKOFF_SECONDS = 0.5
REQUEST_TIMEOUT_SECONDS = 10.0
JUDGEMENT_FAIL = "fail"
JUDGEMENT_WARN = "warn"
JUDGEMENT_OK = "ok"

# g2b_sanctions 모델의 String 길이 상한. 실제 응답의 unptRsttDocNm 은 처분 문서명
# 전체라 50자를 넘으므로, 제재 구분에는 문서명에서 뽑은 짧은 처분 유형만 넣는다.
SANCTION_TYPE_MAX_LENGTH = 50
CORP_NAME_MAX_LENGTH = 200
BIZNO_MAX_LENGTH = 20
SOURCE_REF_MAX_LENGTH = 200
# 처분 유형을 문서명에서 뽑지 못하고 응답의 진행 구분도 비었을 때 쓰는 값.
DEFAULT_SANCTION_TYPE = "부정당제재"

_DATE_FORMATS = ("%Y%m%d", "%Y-%m-%d", "%Y%m%d%H%M%S")
_WHITESPACE = re.compile(r"\s+")
# 실제 응답 문서명에 나타나는 처분 유형 표기. 왼쪽 규칙부터 먼저 맞춘다.
# '입찰참가자격 제한'을 '입찰참가 제한'보다 먼저 두어 부분 일치로 새지 않게 한다.
_SANCTION_TYPE_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"입찰\s*참가\s*자격\s*제한"), "입찰참가자격 제한"),
    (re.compile(r"입찰\s*참가\s*제한"), "입찰참가자격 제한"),
    (re.compile(r"과징금"), "과징금"),
    (re.compile(r"영업\s*정지"), "영업정지"),
    (re.compile(r"등록\s*취소"), "등록취소"),
    (re.compile(r"자격\s*정지"), "자격정지"),
    (re.compile(r"부정당\s*업자\s*제재|부정당\s*제재"), "부정당제재"),
)


class SanctionClientError(RuntimeError):
    """부정당제재 조회 호출·응답 오류."""


@dataclass(frozen=True)
class Sanction:
    bizno: str
    corp_name: str
    sanction_type: str
    start_date: date
    end_date: date | None
    reason: str | None
    source_ref: str


def fit_column(value: str, limit: int) -> str:
    """모델 String(length) 상한에 맞춰 자른다. 말줄임표 없이 앞부분만 남긴다."""
    return value[:limit]


def fetch_sanctions(
    *,
    client: httpx.Client,
    service_key: str,
    start_date: date,
    end_date: date,
    page_size: int = DEFAULT_PAGE_SIZE,
    request_interval_seconds: float = 0.0,
) -> list[Sanction]:
    """제재 시작일 구간으로 조회해 페이지를 순회한다. 키가 비면 빈 목록이다.

    `request_interval_seconds` 가 0보다 크면 다음 페이지를 요청하기 전에 그만큼
    쉽니다. 대량 백필처럼 호출 간격을 지켜야 하는 경로가 쓴다.
    """
    if start_date > end_date:
        raise ValueError("start_date 가 end_date 보다 늦습니다.")
    if page_size < 1:
        raise ValueError("page_size 는 1 이상이어야 합니다.")
    if request_interval_seconds < 0:
        raise ValueError("request_interval_seconds 는 0 이상이어야 합니다.")
    if not service_key.strip():
        return []

    sanctions: list[Sanction] = []
    for page_no in range(1, MAX_PAGES + 1):
        if page_no > 1 and request_interval_seconds > 0:
            _sleep(request_interval_seconds)
        payload = _request_page(
            client,
            service_key=service_key,
            start_date=start_date,
            end_date=end_date,
            page_no=page_no,
            page_size=page_size,
        )
        body = _extract_body(payload)
        items = _extract_items(body)
        sanctions.extend(_parse_items(items))

        total_count = _to_int(body.get("totalCount"))
        if not items:
            return sanctions
        if total_count > 0:
            if len(sanctions) >= total_count:
                return sanctions
        elif len(items) < page_size:
            return sanctions

    raise SanctionClientError(f"부정당제재 페이지 순회 상한({MAX_PAGES})을 넘었습니다.")


def judge_sanction(
    sanctions_for_bizno: Sequence[Sanction],
    *,
    bid_close_date: date,
) -> str:
    """입찰마감일이 제재 기간 안이면 fail, 이력만 있으면 warn, 없으면 ok."""
    for sanction in sanctions_for_bizno:
        effective_end = sanction.end_date or date.max
        if sanction.start_date <= bid_close_date <= effective_end:
            return JUDGEMENT_FAIL
    return JUDGEMENT_WARN if sanctions_for_bizno else JUDGEMENT_OK


def _request_page(
    client: httpx.Client,
    *,
    service_key: str,
    start_date: date,
    end_date: date,
    page_no: int,
    page_size: int,
) -> Any:
    params: dict[str, str | int] = {
        "ServiceKey": service_key,
        "numOfRows": page_size,
        "pageNo": page_no,
        "type": "json",
        # inqryDiv 누락 시 게이트웨이가 resultCode=04(HTTP_ERROR) 오류 봉투를
        # 200 으로 돌려주고, 예전 코드는 이를 "body 없음" 으로만 보고했다.
        "inqryDiv": SANCTION_INQUIRY_DIV_START_DATE,
        "inqryBgnDt": f"{start_date:%Y%m%d}0000",
        "inqryEndDt": f"{end_date:%Y%m%d}2359",
    }
    last_error = "응답 없음"
    for attempt in range(1, MAX_RETRY_ATTEMPTS + 2):
        try:
            response = client.get(
                SANCTION_API_URL,
                params=params,
                timeout=REQUEST_TIMEOUT_SECONDS,
            )
        except (httpx.TimeoutException, httpx.TransportError):
            last_error = "연결 실패"
        else:
            if response.status_code >= 500:
                last_error = f"HTTP {response.status_code}"
            elif response.status_code >= 400:
                detail = _error_detail(response)
                raise SanctionClientError(
                    f"부정당제재 조회 응답 오류(HTTP {response.status_code}{detail})"
                ) from None
            else:
                return _decode_json(response)

        if attempt <= MAX_RETRY_ATTEMPTS:
            _sleep(RETRY_BACKOFF_SECONDS * attempt)

    raise SanctionClientError(f"부정당제재 조회 호출이 실패했습니다({last_error}).")


def _decode_json(response: httpx.Response) -> dict[str, Any]:
    try:
        payload = response.json()
    except ValueError:
        raise SanctionClientError("부정당제재 응답을 JSON 으로 해석할 수 없습니다.") from None
    if not isinstance(payload, dict):
        raise SanctionClientError("부정당제재 응답 형식이 올바르지 않습니다.")
    return payload


def _extract_body(payload: dict[str, Any]) -> dict[str, Any]:
    """응답 봉투에서 body 를 꺼낸다.

    data.go.kr 사용자정보 서비스는 성공 응답을 `response` 로 한 번 감싸서
    돌려준다. 기존 시험·모듈 호환을 위해 감싸지 않은 `header`/`body` 형태도
    받아들인다. 인증·한도 오류는 `OpenAPI_ServiceResponse` 봉투로 오므로
    resultCode 를 담은 예외로 바꿔 원인이 로그에 드러나게 한다.
    """
    _raise_envelope_error(payload)

    envelope = payload.get("response")
    if isinstance(envelope, dict):
        header = envelope.get("header")
        body = envelope.get("body")
    else:
        header = payload.get("header")
        body = payload.get("body")

    _check_result_code(header)

    if body in (None, ""):
        return {}
    if not isinstance(body, dict):
        raise SanctionClientError(
            f"부정당제재 응답 body 형식이 올바르지 않습니다({type(body).__name__})."
        )
    return body


def _raise_envelope_error(payload: dict[str, Any]) -> None:
    openapi = payload.get("OpenAPI_ServiceResponse")
    if openapi is not None:
        header = openapi.get("cmmMsgHeader") if isinstance(openapi, dict) else None
        _raise_detail_error("부정당제재 오류 응답", header, "returnReasonCode")
    response_error = payload.get("nkoneps.com.response.ResponseError")
    if response_error is not None:
        header = response_error.get("header") if isinstance(response_error, dict) else None
        _raise_detail_error("부정당제재 오류 응답", header, "returnReasonCode")


def _raise_detail_error(prefix: str, header: Any, reason_field: str) -> None:
    detail = header if isinstance(header, dict) else {}
    parts = []
    reason = str(detail.get(reason_field) or "").strip()
    if reason:
        parts.append(f"{reason_field}={reason}")
    result_code = str(detail.get("resultCode") or "").strip()
    if result_code:
        parts.append(f"resultCode={result_code}")
    message = str(
        detail.get("errMsg") or detail.get("resultMsg") or detail.get("returnAuthMsg") or ""
    ).strip()
    if message:
        parts.append(f"errMsg={message}")
    suffix = f"({', '.join(parts)})" if parts else ""
    raise SanctionClientError(f"{prefix}{suffix}")


def _check_result_code(header: Any) -> None:
    if not isinstance(header, dict):
        return
    result_code = str(header.get("resultCode") or "").strip()
    if result_code and result_code not in ("00", "0"):
        message = str(header.get("resultMsg") or header.get("errMsg") or "").strip()
        suffix = f", resultMsg={message}" if message else ""
        raise SanctionClientError(f"부정당제재 조회 오류 응답(resultCode={result_code}{suffix})")


def _error_detail(response: httpx.Response) -> str:
    """4xx/5xx 응답이 오류 봉투면 사유 코드를 덧붙인다."""
    try:
        payload = response.json()
    except ValueError:
        return ""
    if not isinstance(payload, dict):
        return ""
    for key, header_key, reason_field in (
        ("OpenAPI_ServiceResponse", "cmmMsgHeader", "returnReasonCode"),
        ("nkoneps.com.response.ResponseError", "header", "returnReasonCode"),
    ):
        detail = payload.get(key)
        if not isinstance(detail, dict):
            continue
        header = detail.get(header_key)
        if not isinstance(header, dict):
            continue
        parts = []
        reason = str(header.get(reason_field) or "").strip()
        if reason:
            parts.append(f"{reason_field}={reason}")
        message = str(header.get("errMsg") or header.get("resultMsg") or "").strip()
        if message:
            parts.append(f"errMsg={message}")
        if parts:
            return f", {', '.join(parts)}"
    return ""


def _extract_items(body: dict[str, Any]) -> list[dict[str, Any]]:
    items = body.get("items")
    if isinstance(items, dict):
        items = items.get("item")
    if isinstance(items, dict):
        return [items]
    if isinstance(items, list):
        return [item for item in items if isinstance(item, dict)]
    return []


def _parse_items(items: list[dict[str, Any]]) -> list[Sanction]:
    sanctions: list[Sanction] = []
    for item in items:
        start_date = _parse_date(item.get("rsttBgnDate"))
        if start_date is None:
            continue
        raw_bizno = normalize_bizno(item.get("bizno")) or str(item.get("bizno") or "").strip()
        bizno = fit_column(raw_bizno, BIZNO_MAX_LENGTH)
        doc_name = str(item.get("unptRsttDocNm") or "").strip()
        sanction_type = _sanction_type_from_doc(
            doc_name,
            progress_name=str(item.get("rsttProgrsNm") or ""),
        )
        sanctions.append(
            Sanction(
                bizno=bizno,
                corp_name=fit_column(str(item.get("corpNm") or "").strip(), CORP_NAME_MAX_LENGTH),
                sanction_type=sanction_type,
                start_date=start_date,
                end_date=_parse_date(item.get("rsttEndDate")),
                reason=_build_reason(item, doc_name=doc_name, sanction_type=sanction_type),
                source_ref=_build_source_ref(
                    bizno=bizno,
                    start_date=start_date,
                    notification_date=item.get("ntfcnDt"),
                ),
            )
        )
    return sanctions


def _sanction_type_from_doc(doc_name: str, *, progress_name: str = "") -> str:
    """처분 문서명에서 짧은 제재 구분을 뽑는다.

    실제 응답의 unptRsttDocNm 은 '기관-문서번호(날짜)' 처럼 문서명만 오는 경우가
    대부분이고, 일부만 '입찰참가자격 제한처분' 같은 처분 유형을 포함한다. 문서명
    전체를 제재 구분으로 쓰면 값이 문서마다 달라져 통계에 쓸 수 없으므로, 알려진
    처분 유형 표기를 먼저 찾는다. 못 찾으면 응답의 진행 구분(rstmtProgrsNm)을,
    그것도 없으면 고정 기본값을 쓴다. 원문서명은 호출부가 reason 에 보존한다.
    """
    normalized = _WHITESPACE.sub(" ", doc_name)
    for pattern, label in _SANCTION_TYPE_RULES:
        if pattern.search(normalized):
            return fit_column(label, SANCTION_TYPE_MAX_LENGTH)

    progress = _WHITESPACE.sub(" ", progress_name).strip()
    candidate = progress or DEFAULT_SANCTION_TYPE
    return fit_column(candidate, SANCTION_TYPE_MAX_LENGTH)


def _build_reason(
    item: dict[str, Any],
    *,
    doc_name: str,
    sanction_type: str,
) -> str | None:
    parts: list[str] = []
    # 제재 구분에서 잘려 나간 원문서명은 사유 앞부분에 그대로 보존한다.
    if doc_name and doc_name != sanction_type:
        parts.append(f"처분 문서: {doc_name}")
    parts.extend(
        [
            str(item.get("lawordNm") or "").strip(),
            str(item.get("lawordArtclClause") or "").strip(),
        ]
    )
    reason = " ".join(part for part in parts if part)
    return reason or None


def _build_source_ref(*, bizno: str, start_date: date, notification_date: Any) -> str:
    notification = str(notification_date or "").strip()
    return fit_column(f"{bizno}:{start_date:%Y%m%d}:{notification}", SOURCE_REF_MAX_LENGTH)


def _to_int(value: Any) -> int:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return 0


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
