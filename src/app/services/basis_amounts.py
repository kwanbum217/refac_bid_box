"""
src/app/services/basis_amounts.py

나라장터 용역 기초금액·예비가격 범위 수집(조회·저장)과 조회 함수.

- 수집: `getBidPblancListInfoServcBsisAmount` 를 7일 이하 창으로 나눠 페이지를
  조회합니다. `_make_request_with_retry`·`get_service_key`·`mask_credentials` 와
  예비가격 수집의 응답 해석 구조를 재사용합니다.
- 저장: `bid_basis_amounts` 고유 키(bid_ntce_no, bid_ntce_ord, category) 로
  멱등 upsert 합니다. 금액이 공란이면 행을 만들지 않고, 공개일시가 더 늦은
  응답만 기존 금액을 갱신합니다.
- 조회: 요청 경로에서 외부 API 를 부르지 않고 DB 만 읽습니다. 표가 없거나 값이
  없으면 None 을 돌려줍니다.
- 기준 금액: 예측·위험·챗봇·보고서가 함께 쓰는 기준 금액은 공개 기초금액 ->
  예산금액 -> 추정가격 순으로 고르며, 출처를 함께 돌려줍니다.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any

import httpx
from sqlalchemy import and_, or_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from src.app.core.timeutil import utcnow
from src.app.models.basis_amounts import BidBasisAmount
from src.app.models.bids import normalize_bid_ntce_ord
from src.app.services.api_collector import (
    _make_request_with_retry,
    ensure_range_within_limit,
    get_service_key,
    mask_credentials,
    split_date_range,
)

logger = logging.getLogger(__name__)

BASIS_AMOUNT_API_URL = (
    "https://apis.data.go.kr/1230000/ad/BidPublicInfoService/getBidPblancListInfoServcBsisAmount"
)
BASIS_AMOUNT_PAGE_SIZE = 999
BASIS_AMOUNT_MAX_CONCURRENT = 2
BASIS_AMOUNT_CATEGORY = "Servc"
BASIS_AMOUNT_DEFAULT_ORD = "000"
BASIS_AMOUNT_TABLE_NAME = BidBasisAmount.__tablename__

BASE_AMOUNT_SOURCE_PUBLIC_BASIS = "public_basis"
BASE_AMOUNT_SOURCE_BUDGET = "budget"
BASE_AMOUNT_SOURCE_ESTIMATED_PRICE = "estimated_price"

BASE_AMOUNT_NOTICE_LABELS = {
    BASE_AMOUNT_SOURCE_PUBLIC_BASIS: "공개 기초금액",
    BASE_AMOUNT_SOURCE_BUDGET: "예산금액",
    BASE_AMOUNT_SOURCE_ESTIMATED_PRICE: "추정가격",
}
BASE_AMOUNT_FIELD_LABELS = {
    BASE_AMOUNT_SOURCE_PUBLIC_BASIS: "기초금액",
    BASE_AMOUNT_SOURCE_BUDGET: "예산금액",
    BASE_AMOUNT_SOURCE_ESTIMATED_PRICE: "추정가격",
}


class BasisAmountResponseError(RuntimeError):
    """나라장터 응답 봉투의 resultCode 가 00 이 아니거나 응답 형식이 잘못된 경우."""

    def __init__(self, result_code: str, message: str) -> None:
        self.result_code = result_code
        self.message = mask_credentials(message)
        prefix = f"[{result_code}] " if result_code else ""
        super().__init__(f"기초금액 API 오류 {prefix}{self.message}".strip())


class BasisAmountCountMismatchError(RuntimeError):
    """창별 totalCount 와 실제로 받은 건수가 달라 조용히 넘길 수 없는 경우."""

    def __init__(self, window_label: str, expected: int, received: int) -> None:
        self.window_label = window_label
        self.expected = expected
        self.received = received
        super().__init__(
            f"기초금액 응답 건수 불일치({window_label}): totalCount={expected}, 수신={received}"
        )


@dataclass(frozen=True)
class BasisAmountInfo:
    """공고 하나의 기초금액·공개일시·예비가격 범위 비율."""

    bid_ntce_no: str
    bid_ntce_ord: str
    category: str
    bssamt: int | None
    bssamt_open_dt: datetime | None
    rsrvtn_prce_rng_bgn_rate: Decimal | None
    rsrvtn_prce_rng_end_rate: Decimal | None

    @property
    def amount(self) -> int | None:
        return self.bssamt

    @property
    def open_dt(self) -> datetime | None:
        return self.bssamt_open_dt

    @property
    def range_begin_rate(self) -> Decimal | None:
        return self.rsrvtn_prce_rng_bgn_rate

    @property
    def range_end_rate(self) -> Decimal | None:
        return self.rsrvtn_prce_rng_end_rate

    def __getitem__(self, key: str) -> Any:
        return getattr(self, key)

    def get(self, key: str, default: Any = None) -> Any:
        return getattr(self, key, default)

    def as_dict(self) -> dict[str, Any]:
        return {
            "bid_ntce_no": self.bid_ntce_no,
            "bid_ntce_ord": self.bid_ntce_ord,
            "category": self.category,
            "bssamt": self.bssamt,
            "bssamt_open_dt": self.bssamt_open_dt,
            "rsrvtn_prce_rng_bgn_rate": self.rsrvtn_prce_rng_bgn_rate,
            "rsrvtn_prce_rng_end_rate": self.rsrvtn_prce_rng_end_rate,
        }


@dataclass
class BasisAmountSaveResult:
    """저장 함수가 센 신규·갱신·공란·변경 없음 건수."""

    inserted: int = 0
    updated: int = 0
    blank: int = 0
    unchanged: int = 0
    stale: int = 0

    @property
    def saved(self) -> int:
        return self.inserted

    def add(self, other: BasisAmountSaveResult) -> None:
        self.inserted += other.inserted
        self.updated += other.updated
        self.blank += other.blank
        self.unchanged += other.unchanged
        self.stale += other.stale

    def as_dict(self) -> dict[str, int]:
        return {
            "inserted": self.inserted,
            "updated": self.updated,
            "blank": self.blank,
            "unchanged": self.unchanged,
            "stale": self.stale,
        }


@dataclass(frozen=True)
class BasisAmountCollectionResult:
    """한 번의 수집 실행 결과 요약."""

    fetched: int
    windows: int


def _clean_text(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _parse_amount(value: Any) -> int | None:
    text = _clean_text(value)
    if text is None:
        return None
    compact = text.replace(",", "").replace(" ", "")
    try:
        return int(compact)
    except ValueError:
        try:
            decimal_value = Decimal(compact)
        except InvalidOperation:
            return None
        if decimal_value != decimal_value.to_integral_value():
            return None
        return int(decimal_value)


def _parse_decimal(value: Any) -> Decimal | None:
    text = _clean_text(value)
    if text is None:
        return None
    try:
        return Decimal(text.replace(",", "").replace("%", "").strip())
    except InvalidOperation:
        return None


def _parse_datetime_text(value: Any) -> datetime | None:
    text = _clean_text(value)
    if text is None:
        return None
    for fmt in (
        "%Y-%m-%d %H:%M:%S",
        "%Y/%m/%d %H:%M:%S",
        "%Y%m%d%H%M%S",
        "%Y-%m-%d %H:%M",
        "%Y-%m-%d",
    ):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    return None


def parse_basis_amount_date(value: str) -> str:
    """YYYY-MM-DD 또는 YYYYMMDD 를 YYYYMMDD 로 정규화합니다."""
    text = value.strip()
    for fmt in ("%Y-%m-%d", "%Y%m%d"):
        try:
            return datetime.strptime(text, fmt).strftime("%Y%m%d")
        except ValueError:
            continue
    raise ValueError(f"날짜 형식이 올바르지 않습니다(YYYY-MM-DD 또는 YYYYMMDD): {value}")


def split_basis_amount_windows(start_date: str, end_date: str) -> list[tuple[str, str]]:
    """시작·종료일을 API 상한(7일) 이하 창의 YYYYMMDDHHMM 쌍으로 나눕니다."""
    normalized_start = parse_basis_amount_date(start_date)
    normalized_end = parse_basis_amount_date(end_date)
    if normalized_end < normalized_start:
        raise ValueError(f"조회 시작일이 종료일보다 늦습니다: {start_date}~{end_date}")
    return [
        (f"{window_start}0000", f"{window_end}2359")
        for window_start, window_end in split_date_range(normalized_start, normalized_end)
    ]


def map_basis_amount_item(
    item: Mapping[str, Any], *, category: str = BASIS_AMOUNT_CATEGORY
) -> dict[str, Any]:
    """API 응답 항목 하나를 저장 행 모양으로 변환합니다.

    금액·범위 비율 공란은 0 이 아니라 None 으로 둡니다. 공개일시·입력일시는
    나라장터 원문 벽시계 시각(KST naive)을 그대로 유지합니다.
    """
    bid_ntce_no = _clean_text(item.get("bidNtceNo")) or ""
    bid_clsfc_no = _clean_text(item.get("bidClsfcNo")) or "0"
    return {
        "bid_ntce_no": bid_ntce_no,
        "bid_ntce_ord": normalize_bid_ntce_ord(item.get("bidNtceOrd")),
        "bid_clsfc_no": bid_clsfc_no,
        "category": category,
        "bid_ntce_nm": _clean_text(item.get("bidNtceNm")),
        "bssamt": _parse_amount(item.get("bssamt")),
        "bssamt_open_dt": _parse_datetime_text(item.get("bssamtOpenDt")),
        "rsrvtn_prce_rng_bgn_rate": _parse_decimal(item.get("rsrvtnPrceRngBgnRate")),
        "rsrvtn_prce_rng_end_rate": _parse_decimal(item.get("rsrvtnPrceRngEndRate")),
        "inpt_dt": _parse_datetime_text(item.get("inptDt")),
        "raw_data": dict(item),
    }


def parse_basis_amount_payload(payload: Any) -> tuple[list[dict[str, Any]], int]:
    """응답 본문에서 항목 목록과 totalCount 를 꺼내고 오류 봉투를 거부합니다."""
    if not isinstance(payload, Mapping):
        raise BasisAmountResponseError("", "기초금액 응답이 JSON 객체가 아닙니다")

    gateway_error = payload.get("nkoneps.com.response.ResponseError")
    if gateway_error is not None:
        if isinstance(gateway_error, Mapping):
            header = gateway_error.get("header")
            error_body = header if isinstance(header, Mapping) else gateway_error
            result_code = str(error_body.get("resultCode") or "")
            result_message = str(error_body.get("resultMsg") or gateway_error)
        else:
            result_code = ""
            result_message = str(gateway_error)
        raise BasisAmountResponseError(result_code, result_message)

    response_part = payload.get("response")
    envelope: Mapping[str, Any] = response_part if isinstance(response_part, Mapping) else payload
    header = envelope.get("header")
    header_map = header if isinstance(header, Mapping) else {}
    result_code = str(header_map.get("resultCode") or "")
    if result_code != "00":
        raise BasisAmountResponseError(
            result_code,
            str(header_map.get("resultMsg") or "resultCode 가 00 이 아닙니다"),
        )

    body = envelope.get("body")
    body_map = body if isinstance(body, Mapping) else {}
    total_raw = body_map.get("totalCount")
    if total_raw is None:
        total_count = 0
    else:
        try:
            total_count = int(str(total_raw).strip())
        except ValueError as exc:
            raise BasisAmountResponseError(
                "", f"totalCount 형식이 올바르지 않습니다: {total_raw!r}"
            ) from exc

    items_wrapper = body_map.get("items")
    raw_items: Any = (
        items_wrapper.get("item") if isinstance(items_wrapper, Mapping) else items_wrapper
    )
    if raw_items is None:
        entries: list[dict[str, Any]] = []
    elif isinstance(raw_items, Mapping):
        entries = [dict(raw_items)]
    elif isinstance(raw_items, list):
        entries = [dict(entry) for entry in raw_items if isinstance(entry, Mapping)]
    else:
        entries = []
    return entries, total_count


async def fetch_basis_amount_page(
    client: httpx.AsyncClient,
    semaphore: asyncio.Semaphore,
    *,
    page_no: int,
    num_of_rows: int = BASIS_AMOUNT_PAGE_SIZE,
    inqry_div: str = "1",
    inqry_bgn_dt: str | None = None,
    inqry_end_dt: str | None = None,
    bid_ntce_no: str | None = None,
    category: str = BASIS_AMOUNT_CATEGORY,
) -> tuple[list[dict[str, Any]], int]:
    """기초금액 API 한 페이지를 조회해 저장 행과 totalCount 를 돌려줍니다."""
    params: dict[str, Any] = {
        "serviceKey": get_service_key(),
        "pageNo": page_no,
        "numOfRows": num_of_rows,
        "inqryDiv": inqry_div,
        "type": "json",
    }
    if inqry_bgn_dt is not None:
        params["inqryBgnDt"] = inqry_bgn_dt
    if inqry_end_dt is not None:
        params["inqryEndDt"] = inqry_end_dt
    if bid_ntce_no is not None:
        params["bidNtceNo"] = bid_ntce_no

    async with semaphore:
        response = await _make_request_with_retry(client, BASIS_AMOUNT_API_URL, params)
    try:
        payload = response.json()
    except ValueError as exc:
        raise BasisAmountResponseError("", f"응답 JSON 파싱 실패: {mask_credentials(exc)}") from exc
    entries, total_count = parse_basis_amount_payload(payload)
    return [map_basis_amount_item(entry, category=category) for entry in entries], total_count


def _dedupe_basis_amount_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """페이지 경계에서 겹친 행을 공고 키로 합칩니다. 먼저 받은 행을 남깁니다."""
    deduped: list[dict[str, Any]] = []
    seen: set[tuple[Any, ...]] = set()
    for row in rows:
        key = (
            row.get("category"),
            row.get("bid_ntce_no"),
            row.get("bid_ntce_ord"),
            row.get("bid_clsfc_no"),
        )
        if key in seen:
            continue
        seen.add(key)
        deduped.append(row)
    return deduped


async def _fetch_basis_amount_window(
    client: httpx.AsyncClient,
    semaphore: asyncio.Semaphore,
    *,
    window_bgn: str,
    window_end: str,
    num_of_rows: int,
    category: str,
) -> list[dict[str, Any]]:
    label = f"{window_bgn}~{window_end}"
    ensure_range_within_limit(window_bgn[:8], window_end[:8])

    first_rows, total_count = await fetch_basis_amount_page(
        client,
        semaphore,
        page_no=1,
        num_of_rows=num_of_rows,
        inqry_bgn_dt=window_bgn,
        inqry_end_dt=window_end,
        category=category,
    )
    if total_count == 0:
        if first_rows:
            return _dedupe_basis_amount_rows(first_rows)
        return []
    if total_count < 0:
        raise BasisAmountResponseError("", f"totalCount 가 음수입니다: {total_count}")

    total_pages = (total_count + num_of_rows - 1) // num_of_rows
    page_results: list[tuple[list[dict[str, Any]], int]] = []
    if total_pages > 1:
        page_results = list(
            await asyncio.gather(
                *[
                    fetch_basis_amount_page(
                        client,
                        semaphore,
                        page_no=page_no,
                        num_of_rows=num_of_rows,
                        inqry_bgn_dt=window_bgn,
                        inqry_end_dt=window_end,
                        category=category,
                    )
                    for page_no in range(2, total_pages + 1)
                ]
            )
        )

    rows = list(first_rows)
    expected_total = total_count
    for page_rows, page_total in page_results:
        rows.extend(page_rows)
        if page_total > expected_total:
            expected_total = page_total

    unique_rows = _dedupe_basis_amount_rows(rows)
    if len(unique_rows) < expected_total:
        raise BasisAmountCountMismatchError(label, expected_total, len(unique_rows))
    return unique_rows


async def collect_basis_amounts(
    start_date: str,
    end_date: str,
    sink: Callable[[list[dict[str, Any]]], Any] | None = None,
    *,
    category: str = BASIS_AMOUNT_CATEGORY,
    num_of_rows: int = BASIS_AMOUNT_PAGE_SIZE,
    client: httpx.AsyncClient | None = None,
) -> BasisAmountCollectionResult:
    """기간을 7일 이하 창으로 나눠 조회하고 창마다 sink 로 저장합니다.

    API 오류 응답·resultCode 실패·창별 totalCount 불일치는 예외로 올려 실패를
    성공으로 바꾸지 않습니다. sink 는 asyncio.to_thread 로 실행됩니다.
    """
    windows = split_basis_amount_windows(start_date, end_date)
    semaphore = asyncio.Semaphore(BASIS_AMOUNT_MAX_CONCURRENT)
    sink_lock = asyncio.Lock()
    fetched = 0

    async def run_with_client(active_client: httpx.AsyncClient) -> None:
        nonlocal fetched
        for window_bgn, window_end in windows:
            rows = await _fetch_basis_amount_window(
                active_client,
                semaphore,
                window_bgn=window_bgn,
                window_end=window_end,
                num_of_rows=num_of_rows,
                category=category,
            )
            fetched += len(rows)
            if sink is not None and rows:
                async with sink_lock:
                    await asyncio.to_thread(sink, rows)

    if client is not None:
        await run_with_client(client)
    else:
        async with httpx.AsyncClient() as own_client:
            await run_with_client(own_client)
    return BasisAmountCollectionResult(fetched=fetched, windows=len(windows))


async def fetch_basis_amounts(
    start_date: str,
    end_date: str,
    *,
    category: str = BASIS_AMOUNT_CATEGORY,
    num_of_rows: int = BASIS_AMOUNT_PAGE_SIZE,
    client: httpx.AsyncClient | None = None,
) -> list[dict[str, Any]]:
    """기간 전체의 저장 행을 메모리로 모아 돌려줍니다(시험·진단용)."""
    rows: list[dict[str, Any]] = []

    def sink(batch: list[dict[str, Any]]) -> None:
        rows.extend(batch)

    await collect_basis_amounts(
        start_date,
        end_date,
        sink,
        category=category,
        num_of_rows=num_of_rows,
        client=client,
    )
    return rows


def _row_key(row: Mapping[str, Any], category: str | None) -> tuple[str, str, str] | None:
    bid_ntce_no = _clean_text(row.get("bid_ntce_no"))
    if bid_ntce_no is None:
        return None
    bid_ntce_ord = normalize_bid_ntce_ord(row.get("bid_ntce_ord"))
    row_category = (
        _clean_text(category) or _clean_text(row.get("category")) or BASIS_AMOUNT_CATEGORY
    )
    return bid_ntce_no, bid_ntce_ord, row_category


def _is_newer(incoming: datetime | None, existing: datetime | None) -> bool:
    if incoming is None:
        return False
    if existing is None:
        return True
    return incoming > existing


def upsert_basis_amounts(
    session: Session,
    rows: Sequence[Mapping[str, Any]],
    *,
    category: str | None = None,
) -> BasisAmountSaveResult:
    """공고 기초금액 행을 멱등 저장합니다.

    금액이 공란이면 기존 행을 만들지도, 지우지도 않습니다. 기존 행과 비교해
    `bssamt_open_dt` 가 더 늦은 응답만 금액을 갱신합니다.
    """
    result = BasisAmountSaveResult()
    pending: dict[tuple[str, str, str], Mapping[str, Any]] = {}

    for row in rows:
        amount = _parse_amount(row.get("bssamt"))
        if amount is None:
            result.blank += 1
            continue
        key = _row_key(row, category)
        if key is None:
            result.unchanged += 1
            continue
        normalized_row = dict(row)
        normalized_row["bssamt"] = amount
        normalized_row["bssamt_open_dt"] = (
            row.get("bssamt_open_dt")
            if isinstance(row.get("bssamt_open_dt"), datetime)
            else _parse_datetime_text(row.get("bssamt_open_dt"))
        )
        previous = pending.get(key)
        if previous is None:
            pending[key] = normalized_row
            continue
        if _is_newer(
            normalized_row["bssamt_open_dt"],
            previous.get("bssamt_open_dt"),
        ):
            pending[key] = normalized_row
            result.stale += 1
        else:
            result.stale += 1

    if not pending:
        return result

    existing_rows: list[BidBasisAmount] = []
    keys = list(pending.keys())
    chunk_size = 200
    for offset in range(0, len(keys), chunk_size):
        chunk = keys[offset : offset + chunk_size]
        condition = or_(
            *[
                and_(
                    BidBasisAmount.bid_ntce_no == key[0],
                    BidBasisAmount.bid_ntce_ord == key[1],
                    BidBasisAmount.category == key[2],
                )
                for key in chunk
            ]
        )
        existing_rows.extend(session.scalars(select(BidBasisAmount).where(condition)).all())
    existing_map = {(row.bid_ntce_no, row.bid_ntce_ord, row.category): row for row in existing_rows}

    for key, row in pending.items():
        amount = int(row["bssamt"])
        incoming_dt = row["bssamt_open_dt"]
        existing = existing_map.get(key)
        if existing is None:
            session.add(
                BidBasisAmount(
                    bid_ntce_no=key[0],
                    bid_ntce_ord=key[1],
                    category=key[2],
                    bid_clsfc_no=_clean_text(row.get("bid_clsfc_no")) or "0",
                    bid_ntce_nm=_clean_text(row.get("bid_ntce_nm")),
                    bssamt=amount,
                    bssamt_open_dt=incoming_dt,
                    rsrvtn_prce_rng_bgn_rate=_parse_decimal(row.get("rsrvtn_prce_rng_bgn_rate")),
                    rsrvtn_prce_rng_end_rate=_parse_decimal(row.get("rsrvtn_prce_rng_end_rate")),
                    inpt_dt=row.get("inpt_dt")
                    if isinstance(row.get("inpt_dt"), datetime)
                    else _parse_datetime_text(row.get("inpt_dt")),
                    raw_data=row.get("raw_data") if isinstance(row.get("raw_data"), dict) else None,
                    collected_at=utcnow(),
                )
            )
            result.inserted += 1
            continue

        if _is_newer(incoming_dt, existing.bssamt_open_dt):
            existing.bssamt = amount
            existing.bssamt_open_dt = incoming_dt
            existing.bid_clsfc_no = _clean_text(row.get("bid_clsfc_no")) or existing.bid_clsfc_no
            existing.bid_ntce_nm = _clean_text(row.get("bid_ntce_nm")) or existing.bid_ntce_nm
            existing.rsrvtn_prce_rng_bgn_rate = _parse_decimal(row.get("rsrvtn_prce_rng_bgn_rate"))
            existing.rsrvtn_prce_rng_end_rate = _parse_decimal(row.get("rsrvtn_prce_rng_end_rate"))
            incoming_inpt_dt = row.get("inpt_dt")
            if not isinstance(incoming_inpt_dt, datetime):
                incoming_inpt_dt = _parse_datetime_text(incoming_inpt_dt)
            if incoming_inpt_dt is not None:
                existing.inpt_dt = incoming_inpt_dt
            raw_data = row.get("raw_data")
            if isinstance(raw_data, dict):
                existing.raw_data = raw_data
            existing.collected_at = utcnow()
            result.updated += 1
        elif incoming_dt is None and existing.bssamt_open_dt is None and existing.bssamt == amount:
            result.unchanged += 1
        elif existing.bssamt_open_dt is not None and incoming_dt == existing.bssamt_open_dt:
            if existing.bssamt == amount:
                result.unchanged += 1
            else:
                result.stale += 1
        else:
            result.stale += 1

    session.flush()
    return result


save_basis_amount_rows = upsert_basis_amounts


def _to_info(row: BidBasisAmount) -> BasisAmountInfo:
    return BasisAmountInfo(
        bid_ntce_no=row.bid_ntce_no,
        bid_ntce_ord=row.bid_ntce_ord,
        category=row.category,
        bssamt=row.bssamt,
        bssamt_open_dt=row.bssamt_open_dt,
        rsrvtn_prce_rng_bgn_rate=row.rsrvtn_prce_rng_bgn_rate,
        rsrvtn_prce_rng_end_rate=row.rsrvtn_prce_rng_end_rate,
    )


def get_basis_amount(
    session: Session,
    bid_ntce_no: str,
    bid_ntce_ord: str = BASIS_AMOUNT_DEFAULT_ORD,
    *,
    category: str = BASIS_AMOUNT_CATEGORY,
) -> BasisAmountInfo | None:
    """공고 하나의 기초금액 정보를 DB 에서 조회합니다. 없으면 None."""
    normalized_no = _clean_text(bid_ntce_no)
    if normalized_no is None:
        return None
    normalized_ord = normalize_bid_ntce_ord(bid_ntce_ord)
    try:
        row = session.scalars(
            select(BidBasisAmount)
            .where(
                BidBasisAmount.bid_ntce_no == normalized_no,
                BidBasisAmount.bid_ntce_ord == normalized_ord,
                BidBasisAmount.category == category,
            )
            .limit(1)
        ).first()
    except SQLAlchemyError:
        logger.warning("bid_basis_amounts 조회 실패로 None 을 돌려줍니다", exc_info=True)
        return None
    return _to_info(row) if row is not None else None


get_basis_amount_for_notice = get_basis_amount


def _normalize_notice_entry(entry: Any) -> tuple[str, str] | None:
    if isinstance(entry, str):
        bid_ntce_no = _clean_text(entry)
        return (bid_ntce_no, BASIS_AMOUNT_DEFAULT_ORD) if bid_ntce_no else None
    if isinstance(entry, Mapping):
        bid_ntce_no = _clean_text(entry.get("bid_ntce_no"))
        if bid_ntce_no is None:
            return None
        return bid_ntce_no, normalize_bid_ntce_ord(entry.get("bid_ntce_ord"))
    if isinstance(entry, Sequence) and not isinstance(entry, (bytes, bytearray)):
        if not entry:
            return None
        bid_ntce_no = _clean_text(entry[0])
        if bid_ntce_no is None:
            return None
        ord_value = entry[1] if len(entry) > 1 else BASIS_AMOUNT_DEFAULT_ORD
        return bid_ntce_no, normalize_bid_ntce_ord(ord_value)
    return None


def get_basis_amounts(
    session: Session,
    notices: Iterable[Any],
    *,
    category: str = BASIS_AMOUNT_CATEGORY,
) -> dict[tuple[str, str], BasisAmountInfo | None]:
    """여러 공고의 기초금액 정보를 한 번의 DB 조회로 돌려줍니다.

    반환 dict 는 정규화된 `(bid_ntce_no, bid_ntce_ord)` 를 키로 하고, 표가 없거나
    값이 없는 공고는 None 입니다. 외부 API 는 호출하지 않습니다.
    """
    normalized_keys: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for entry in notices:
        normalized = _normalize_notice_entry(entry)
        if normalized is None or normalized in seen:
            continue
        seen.add(normalized)
        normalized_keys.append(normalized)

    result: dict[tuple[str, str], BasisAmountInfo | None] = dict.fromkeys(normalized_keys)
    if not normalized_keys:
        return result

    try:
        existing_rows: list[BidBasisAmount] = []
        for offset in range(0, len(normalized_keys), 200):
            chunk = normalized_keys[offset : offset + 200]
            condition = or_(
                *[
                    and_(
                        BidBasisAmount.bid_ntce_no == key[0],
                        BidBasisAmount.bid_ntce_ord == key[1],
                        BidBasisAmount.category == category,
                    )
                    for key in chunk
                ]
            )
            existing_rows.extend(session.scalars(select(BidBasisAmount).where(condition)).all())
    except SQLAlchemyError:
        logger.warning("bid_basis_amounts 묶음 조회 실패로 None 을 돌려줍니다", exc_info=True)
        return result

    for row in existing_rows:
        key = (row.bid_ntce_no, row.bid_ntce_ord)
        if key in result:
            result[key] = _to_info(row)
    return result


get_basis_amounts_for_notices = get_basis_amounts


@dataclass(frozen=True)
class BaseAmountResolution:
    """예측 금액에 곱한 기준 금액과 그 출처. 단가 기준 여부도 함께 판정합니다."""

    amount: int | None
    source: str | None
    basis_amount: BasisAmountInfo | None = None
    comparison_amount: int | None = None
    comparison_source: str | None = None
    is_unit_price: bool = False

    @property
    def is_unit_price_basis(self) -> bool:
        return self.is_unit_price

    @property
    def is_public_basis(self) -> bool:
        return self.source == BASE_AMOUNT_SOURCE_PUBLIC_BASIS

    @property
    def source_label(self) -> str:
        if self.source is None:
            return ""
        return BASE_AMOUNT_NOTICE_LABELS.get(self.source, "")

    @property
    def field_label(self) -> str:
        if self.source is None:
            return ""
        return BASE_AMOUNT_FIELD_LABELS.get(self.source, "")

    @property
    def comparison_label(self) -> str:
        if self.comparison_source is None:
            return ""
        return BASE_AMOUNT_NOTICE_LABELS.get(self.comparison_source, "")

    @property
    def unit_price_notice(self) -> str | None:
        if (
            not self.is_unit_price
            or self.amount is None
            or self.comparison_amount is None
            or self.comparison_source is None
        ):
            return None
        return format_unit_price_notice(
            amount=self.amount,
            comparison_amount=self.comparison_amount,
            comparison_source=self.comparison_source,
        )


def cached_base_amount_resolution(bid: Any) -> BaseAmountResolution | None:
    """요청 경로에서 이미 붙인 기준 금액 결정을 꺼냅니다."""
    resolution = getattr(bid, "_base_amount_resolution_cache", None)
    return resolution if isinstance(resolution, BaseAmountResolution) else None


def _amount_int(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float, str, Decimal)):
        return None
    try:
        parsed = int(value)
    except (ArithmeticError, TypeError, ValueError):
        return None
    return parsed if parsed > 0 else None


def _resolution_from_basis_info(bid: Any, info: BasisAmountInfo | None) -> BaseAmountResolution:
    raw_budget = bid.resolved_base_amount
    budget = _amount_int(raw_budget)
    estimated = _amount_int(getattr(bid, "presmpt_prce", None))
    public_amount = _amount_int(info.amount) if info is not None else None
    if public_amount is not None:
        comparison_source: str | None = None
        comparison_amount: int | None = None
        if budget is not None:
            comparison_source = BASE_AMOUNT_SOURCE_BUDGET
            comparison_amount = budget
        elif estimated is not None:
            comparison_source = BASE_AMOUNT_SOURCE_ESTIMATED_PRICE
            comparison_amount = estimated
        is_unit_price = comparison_amount is not None and public_amount * 2 < comparison_amount
        return BaseAmountResolution(
            public_amount,
            BASE_AMOUNT_SOURCE_PUBLIC_BASIS,
            info,
            comparison_amount=comparison_amount,
            comparison_source=comparison_source,
            is_unit_price=is_unit_price,
        )
    if raw_budget is not None:
        # 예산금액이 0 원이면 그대로 0 원을 쓰고 추정가격으로 대체하지 않습니다.
        return BaseAmountResolution(
            int(raw_budget) if _is_number(raw_budget) else 0, BASE_AMOUNT_SOURCE_BUDGET, info
        )
    if estimated is not None:
        return BaseAmountResolution(int(estimated), BASE_AMOUNT_SOURCE_ESTIMATED_PRICE, info)
    return BaseAmountResolution(None, None, info)


def _is_number(value: Any) -> bool:
    return not isinstance(value, bool) and isinstance(value, (int, float, str, Decimal))


def register_basis_amount_info(bid: Any, info: BasisAmountInfo | None) -> BaseAmountResolution:
    """공고 객체에 기준 금액 결정을 캐시해 다른 접근자가 같은 값을 쓰게 합니다."""
    resolution = _resolution_from_basis_info(bid, info)
    bid._base_amount_resolution_cache = resolution
    return resolution


def resolve_base_amount(session: Session, bid: Any) -> BaseAmountResolution:
    """공고 하나의 기준 금액을 정합니다. 공개 기초금액 -> 예산금액 -> 추정가격."""
    cached = cached_base_amount_resolution(bid)
    if cached is not None:
        return cached
    info = get_basis_amount(
        session,
        getattr(bid, "bid_ntce_no", ""),
        getattr(bid, "bid_ntce_ord", BASIS_AMOUNT_DEFAULT_ORD),
        category=getattr(bid, "category", None) or BASIS_AMOUNT_CATEGORY,
    )
    return register_basis_amount_info(bid, info)


def _bid_basis_key(bid: Any) -> tuple[str, str, str] | None:
    bid_ntce_no = _clean_text(getattr(bid, "bid_ntce_no", None))
    if bid_ntce_no is None:
        return None
    ord_value = normalize_bid_ntce_ord(getattr(bid, "bid_ntce_ord", BASIS_AMOUNT_DEFAULT_ORD))
    category = _clean_text(getattr(bid, "category", None)) or BASIS_AMOUNT_CATEGORY
    return bid_ntce_no, ord_value, category


def _fetch_basis_infos_for_keys(
    session: Session, keys: list[tuple[str, str, str]]
) -> dict[tuple[str, str, str], BasisAmountInfo]:
    if not keys:
        return {}
    found: dict[tuple[str, str, str], BasisAmountInfo] = {}
    try:
        for offset in range(0, len(keys), 200):
            chunk = keys[offset : offset + 200]
            condition = or_(
                *[
                    and_(
                        BidBasisAmount.bid_ntce_no == key[0],
                        BidBasisAmount.bid_ntce_ord == key[1],
                        BidBasisAmount.category == key[2],
                    )
                    for key in chunk
                ]
            )
            rows = session.scalars(select(BidBasisAmount).where(condition)).all()
            for row in rows:
                found[(row.bid_ntce_no, row.bid_ntce_ord, row.category)] = _to_info(row)
    except SQLAlchemyError:
        logger.warning("bid_basis_amounts 묶음 조회 실패로 예산금액으로 진행합니다", exc_info=True)
        return {}
    return found


def attach_base_amount_resolutions(
    session: Session, bids: Iterable[Any]
) -> list[BaseAmountResolution]:
    """목록 공고들의 기준 금액을 묶음 조회 한 번으로 붙입니다."""
    bid_list = list(bids)
    if not bid_list:
        return []
    key_by_index: dict[int, tuple[str, str, str]] = {}
    for index, bid in enumerate(bid_list):
        key = _bid_basis_key(bid)
        if key is not None:
            key_by_index[index] = key
    unique_keys = list(dict.fromkeys(key_by_index.values()))
    infos = _fetch_basis_infos_for_keys(session, unique_keys)
    resolutions: list[BaseAmountResolution] = []
    for index, bid in enumerate(bid_list):
        key = key_by_index.get(index)
        info = infos.get(key) if key is not None else None
        resolutions.append(register_basis_amount_info(bid, info))
    return resolutions


def format_unit_price_notice(
    *,
    amount: int,
    comparison_amount: int,
    comparison_source: str = BASE_AMOUNT_SOURCE_BUDGET,
) -> str:
    """공개 기초금액이 비교 금액의 50% 미만이면 1단위 단가 기준임을 알립니다."""
    label = BASE_AMOUNT_NOTICE_LABELS.get(comparison_source, "예산금액")
    return (
        f"공개 기초금액 {amount:,}원은 {label} {comparison_amount:,}원의 50% 미만입니다. "
        "1단위 단가 기준이며 총사업비가 아닙니다."
    )


def format_base_amount_notice(
    resolution: BaseAmountResolution, predicted_rate_percent: float
) -> str | None:
    """공개 기초금액이 없을 때 예산금액·추정가격 기준임을 비율과 함께 알립니다."""
    if resolution.amount is None or resolution.is_public_basis:
        return None
    rate_text = f"{predicted_rate_percent:g}"
    return (
        f"나라장터에 기초금액이 아직 공개되지 않아 {resolution.source_label} "
        f"{resolution.amount:,}원에 예측 낙찰률 {rate_text}%를 곱해 계산했습니다. "
        "기초금액이 공개되면 예측가가 달라질 수 있습니다."
    )


__all__ = [
    "BASE_AMOUNT_FIELD_LABELS",
    "BASE_AMOUNT_NOTICE_LABELS",
    "BASE_AMOUNT_SOURCE_BUDGET",
    "BASE_AMOUNT_SOURCE_ESTIMATED_PRICE",
    "BASE_AMOUNT_SOURCE_PUBLIC_BASIS",
    "BASIS_AMOUNT_API_URL",
    "BASIS_AMOUNT_CATEGORY",
    "BASIS_AMOUNT_DEFAULT_ORD",
    "BASIS_AMOUNT_MAX_CONCURRENT",
    "BASIS_AMOUNT_PAGE_SIZE",
    "BaseAmountResolution",
    "BasisAmountCollectionResult",
    "BasisAmountCountMismatchError",
    "BasisAmountInfo",
    "BasisAmountResponseError",
    "BasisAmountSaveResult",
    "attach_base_amount_resolutions",
    "cached_base_amount_resolution",
    "collect_basis_amounts",
    "fetch_basis_amount_page",
    "fetch_basis_amounts",
    "format_base_amount_notice",
    "format_unit_price_notice",
    "get_basis_amount",
    "get_basis_amount_for_notice",
    "get_basis_amounts",
    "get_basis_amounts_for_notices",
    "map_basis_amount_item",
    "parse_basis_amount_date",
    "parse_basis_amount_payload",
    "register_basis_amount_info",
    "resolve_base_amount",
    "save_basis_amount_rows",
    "split_basis_amount_windows",
    "upsert_basis_amounts",
]
