"""부정당제재 수집·저장과 사업자번호 판정 조회.

설계서 8.2 와 조사 보고서 2.4·5.1 을 따른다. 조달청 API 는 조회 시점에 유효한
제재만 돌려주고 만료·해제 건은 제공하지 않으므로, 응답에서 사라진 행은 지우지
않고 일 1회 응답을 누적한다. 저장 키는 `source_ref`(bizno:제재시작일:게재일)이며
같은 키가 있으면 바뀐 컬럼만 갱신한다.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from src.app.core.cache import cache
from src.app.core.timeutil import utcnow
from src.app.models.business import G2BSanction
from src.app.services.business.bizno import is_valid_bizno, normalize_bizno
from src.app.services.business.sanction_client import (
    BIZNO_MAX_LENGTH,
    CORP_NAME_MAX_LENGTH,
    JUDGEMENT_FAIL,
    JUDGEMENT_OK,
    JUDGEMENT_WARN,
    SANCTION_TYPE_MAX_LENGTH,
    SOURCE_REF_MAX_LENGTH,
    Sanction,
    fetch_sanctions,
    fit_column,
    judge_sanction,
)

INGEST_STATUS_SUCCESS = "success"
INGEST_STATUS_DISABLED = "disabled"
# 형식이 무효라 판정 자체를 할 수 없는 상태. 클라이언트의 fail/warn/ok 와 달리
# 저장 계층에서만 쓰므로 여기서 정의한다.
JUDGEMENT_UNKNOWN = "unknown"

# source_ref IN 조회를 한 번에 보내는 상한. MySQL max_allowed_packet 과
# 플레이스홀더 한도를 넘지 않도록 1,000건 단위로 나눈다.
SOURCE_REF_BATCH_SIZE = 1000

# 수집 범위(가장 이른 수집 창 시작일)를 카드 판정에 쓰기 위한 캐시 키. 스키마를
# 바꾸지 않고 기록·조회하려고 기존 CacheLayer(Redis, 미가용 시 프로세스 메모리)를
# 쓴다. 값은 ISO 날짜 문자열 하나다.
SANCTION_COVERAGE_CACHE_KEY = "sanction:coverage:start:v1"
SANCTION_COVERAGE_TTL_SECONDS = 10 * 365 * 24 * 60 * 60

_COMPARED_COLUMNS = (
    "bizno",
    "corp_name",
    "sanction_type",
    "start_date",
    "end_date",
    "reason",
)


@dataclass(frozen=True)
class IngestResult:
    """수집 1회의 결과 요약."""

    fetched: int
    inserted: int
    updated: int
    status: str


def ingest_sanctions(
    session: Session,
    *,
    client: httpx.Client,
    service_key: str,
    start_date: date,
    end_date: date,
    now: datetime | None = None,
    request_interval_seconds: float = 0.0,
) -> IngestResult:
    """제재 기간 조회 결과를 `g2b_sanctions` 에 누적 저장한다.

    키가 비어 있으면 HTTP 를 호출하지 않고 `disabled` 를 돌려준다. 응답에서
    사라진 기존 행은 삭제하지 않는다. `request_interval_seconds` 는 대량
    백필에서 페이지 요청 간격을 지키기 위해 클라이언트로 넘긴다.
    """
    if not service_key.strip():
        return IngestResult(fetched=0, inserted=0, updated=0, status=INGEST_STATUS_DISABLED)

    sanctions = [
        _fit_sanction(sanction)
        for sanction in fetch_sanctions(
            client=client,
            service_key=service_key,
            start_date=start_date,
            end_date=end_date,
            request_interval_seconds=request_interval_seconds,
        )
    ]
    fetched_at = now or utcnow()
    existing = _load_existing(session, (sanction.source_ref for sanction in sanctions))

    inserted = 0
    updated = 0
    for sanction in sanctions:
        row = existing.get(sanction.source_ref)
        if row is None:
            row = G2BSanction(fetched_at=fetched_at)
            _apply_sanction(row, sanction)
            session.add(row)
            existing[sanction.source_ref] = row
            inserted += 1
        elif _apply_sanction(row, sanction):
            row.fetched_at = fetched_at
            updated += 1

    session.commit()
    return IngestResult(
        fetched=len(sanctions),
        inserted=inserted,
        updated=updated,
        status=INGEST_STATUS_SUCCESS,
    )


def sanctions_for_bizno(session: Session, bizno: str | None) -> list[Sanction]:
    """사업자번호의 누적 제재 이력을 최신 제재시작일 순으로 읽는다."""
    normalized = normalize_bizno(bizno)
    if normalized is None:
        return []
    rows = (
        session.execute(
            select(G2BSanction)
            .where(G2BSanction.bizno == normalized)
            .order_by(G2BSanction.start_date.desc(), G2BSanction.id.desc())
        )
        .scalars()
        .all()
    )
    return [_to_sanction(row) for row in rows]


def judge_bizno(
    session: Session,
    bizno: str | None,
    *,
    bid_close_date: date,
) -> str:
    """입찰마감일 기준 제재 판정. 형식이 무효인 번호는 `unknown` 이다."""
    normalized = normalize_bizno(bizno)
    if normalized is None or not is_valid_bizno(normalized):
        return JUDGEMENT_UNKNOWN
    return judge_sanction(
        sanctions_for_bizno(session, normalized),
        bid_close_date=bid_close_date,
    )


def record_coverage_start(start_date: date) -> None:
    """수집 범위의 가장 이른 시작일을 기록한다. 기존 값보다 이르면 갱신한다.

    첫 수집(또는 백필)이 닿은 범위를 남겨, 카드가 그 이전에 시작한 제재를
    '없음'으로 단정하지 않도록 안내 근거로 쓴다. 캐시를 쓸 수 없어도 호출자의
    수집을 막지 않는다.
    """
    current = get_coverage_start()
    if current is not None and current <= start_date:
        return
    try:
        cache.set(
            SANCTION_COVERAGE_CACHE_KEY,
            start_date.isoformat(),
            SANCTION_COVERAGE_TTL_SECONDS,
        )
    except Exception:
        return


def get_coverage_start() -> date | None:
    """기록된 수집 범위 시작일. 없거나 형식이 깨졌으면 None 이다."""
    try:
        raw = cache.get(SANCTION_COVERAGE_CACHE_KEY)
    except Exception:
        return None
    if not isinstance(raw, str):
        return None
    try:
        return date.fromisoformat(raw)
    except ValueError:
        return None


def _load_existing(
    session: Session,
    source_refs: Iterable[str],
) -> dict[str, G2BSanction]:
    """source_ref 를 1,000건 단위 IN 조회해 기존 행을 한 번에 읽는다."""
    unique_refs = list(dict.fromkeys(source_refs))
    existing: dict[str, G2BSanction] = {}
    for offset in range(0, len(unique_refs), SOURCE_REF_BATCH_SIZE):
        chunk = unique_refs[offset : offset + SOURCE_REF_BATCH_SIZE]
        rows = (
            session.execute(select(G2BSanction).where(G2BSanction.source_ref.in_(chunk)))
            .scalars()
            .all()
        )
        for row in rows:
            if row.source_ref is not None:
                existing[row.source_ref] = row
    return existing


def _fit_sanction(sanction: Sanction) -> Sanction:
    """쓰기 경계에서도 모델 String 상한을 지킨다.

    파서가 이미 자르지만, Sanction 을 직접 만들어 넘기는 호출자도 MySQL 엄격
    모드의 DataError 1406 을 일으키지 않도록 마지막 지점에서 한 번 더 맞춘다.
    """
    return Sanction(
        bizno=fit_column(sanction.bizno, BIZNO_MAX_LENGTH),
        corp_name=fit_column(sanction.corp_name, CORP_NAME_MAX_LENGTH),
        sanction_type=fit_column(sanction.sanction_type, SANCTION_TYPE_MAX_LENGTH),
        start_date=sanction.start_date,
        end_date=sanction.end_date,
        reason=sanction.reason,
        source_ref=fit_column(sanction.source_ref, SOURCE_REF_MAX_LENGTH),
    )


def _apply_sanction(row: G2BSanction, sanction: Sanction) -> bool:
    """바뀐 컬럼만 채우고 갱신 여부를 돌려준다."""
    changed = False
    values: dict[str, Any] = {
        "bizno": sanction.bizno,
        "corp_name": sanction.corp_name,
        "sanction_type": sanction.sanction_type,
        "start_date": sanction.start_date,
        "end_date": sanction.end_date,
        "reason": sanction.reason,
    }
    for column in _COMPARED_COLUMNS:
        if getattr(row, column) != values[column]:
            setattr(row, column, values[column])
            changed = True
    if row.source_ref != sanction.source_ref:
        row.source_ref = sanction.source_ref
        changed = True
    return changed


def _to_sanction(row: G2BSanction) -> Sanction:
    return Sanction(
        bizno=row.bizno,
        corp_name=row.corp_name,
        sanction_type=row.sanction_type,
        start_date=row.start_date,
        end_date=row.end_date,
        reason=row.reason,
        source_ref=row.source_ref or "",
    )


__all__ = [
    "INGEST_STATUS_DISABLED",
    "INGEST_STATUS_SUCCESS",
    "JUDGEMENT_FAIL",
    "JUDGEMENT_OK",
    "JUDGEMENT_UNKNOWN",
    "JUDGEMENT_WARN",
    "SANCTION_COVERAGE_CACHE_KEY",
    "IngestResult",
    "get_coverage_start",
    "ingest_sanctions",
    "judge_bizno",
    "record_coverage_start",
    "sanctions_for_bizno",
]
