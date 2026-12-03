"""AI 입찰 코파일럿 1단계 v1 API.

설계 정본: `docs/design/ai_bid_copilot_stages_design_20261130.md` 5.8.

| 메서드 | 경로 | 설명 |
| --- | --- | --- |
| GET | `/api/v1/copilot/notices/{bid_ntce_no}/summary?ord=` | 3줄 요약 + 칩 |
| GET | `/api/v1/copilot/notices/{bid_ntce_no}/cards?ord=` | 01·02·03 카드 |
| POST | `/api/v1/copilot/chips` | 목록 칩 일괄(최대 50건) |
| POST | `/api/v1/copilot/events` | 화면 동작 이용 이벤트 기록(2단계, 설계서 6.1) |
| GET | `/api/v1/copilot/admin/metrics?days=7` | 관리자 전용 요청 지표·판정 분포·첨부 추출 손실 조회(설계서 9.4) |

인증은 기존 v1 과 같습니다. 미인증 401, 공고 없음 404, 50건 초과 422 입니다.
관리자 지표는 staff 또는 superuser 가 아니면 403 입니다. 코파일럿 v1 요청은
엔드포인트별 지연·상태 코드로 집계하고, 카드·칩 응답의 01 판정을 판정
분포에 남깁니다(설계서 9.4). 계측 실패는 응답에 영향을 주지 않습니다.
이용 이벤트는 등록된 5종 외 값이면 422 이고, 한도 초과·기록 실패도 화면을
깨뜨리지 않도록 204 로 조용히 끝냅니다(`navigator.sendBeacon` 은 응답을 읽지
않습니다).
"""

from __future__ import annotations

import functools
import logging
import time
from collections.abc import Callable
from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.orm import Session

from src.app.api.v1.accounts import require_current_user, require_staff_user
from src.app.core.cache import RedisConnection
from src.app.core.db import get_db
from src.app.core.timeutil import utcnow
from src.app.models.accounts import CustomUser
from src.app.models.copilot import CREDIT_KIND_ADJUST, CREDIT_KIND_GRANT, BillingCreditLedger
from src.app.services.copilot import credits as credit_ledger
from src.app.services.copilot import metrics as copilot_metrics
from src.app.services.copilot.cards import load_cards
from src.app.services.copilot.collect_trigger import get_collect_redis
from src.app.services.copilot.events import record_event
from src.app.services.copilot.qualification import MAX_BULK_NOTICES, SEOUL_TZ
from src.app.services.copilot.summary import (
    load_notice_facts,
    normalize_notice_keys,
    notice_chip_entry,
    notice_summary,
)

router = APIRouter(prefix="/copilot", tags=["Copilot"])

logger = logging.getLogger(__name__)

NOTICE_NOT_FOUND = "공고를 찾을 수 없습니다."


def _measured(endpoint: str) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """엔드포인트 요청의 지연과 상태 코드를 관측 지표에 남깁니다.

    HTTPException 은 원래 상태 코드로, 그 밖의 예외는 5xx 로 기록한 뒤 그대로
    다시 던집니다. 기록 오류는 metrics 쪽에서 삼키므로 응답 계약을 바꾸지
    않습니다.
    """

    def decorator(func: Callable[..., Any]) -> Callable[..., Any]:
        @functools.wraps(func)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            started = time.perf_counter()
            status_code = 500
            try:
                result = func(*args, **kwargs)
            except HTTPException as exc:
                status_code = exc.status_code
                raise
            except Exception:
                status_code = 500
                raise
            else:
                status_code = result.status_code if isinstance(result, Response) else 200
                return result
            finally:
                copilot_metrics.record_request(
                    copilot_metrics.get_metrics_redis(),
                    endpoint=endpoint,
                    status_code=status_code,
                    elapsed_ms=(time.perf_counter() - started) * 1000.0,
                    now=utcnow(),
                )

        return wrapper

    return decorator


CopilotEventKind = Literal[
    "chip_open",
    "card_view",
    "tab_open",
    "question_click",
    "report_print",
]


class ChipNoticeRef(BaseModel):
    """목록 칩 요청의 공고 한 건."""

    no: str = Field(min_length=1, max_length=50)
    ord: str = Field(default="000", max_length=10)


class ChipsRequest(BaseModel):
    """목록 칩 일괄 요청. 5.8 의 최대 50건을 넘으면 422 입니다."""

    notices: list[ChipNoticeRef] = Field(min_length=1, max_length=MAX_BULK_NOTICES)


class UsageEventRequest(BaseModel):
    """화면 동작 이용 이벤트 1건. 설계서 6.1 의 5종 외 값은 422 입니다."""

    event: CopilotEventKind
    bid_ntce_no: str | None = Field(default=None, max_length=40)
    bid_ntce_ord: str | None = Field(default=None, max_length=10)
    card: str | None = Field(default=None, max_length=20)
    dwell_ms: int | None = Field(default=None, ge=0)


MAX_CREDIT_GRANT_UNITS = 1000
MAX_CREDIT_ADJUST_DELTA = 1000
MAX_CREDIT_IDEMPOTENCY_KEY = 100
MAX_CREDIT_MEMO = 255


class CreditGrantRequest(BaseModel):
    """관리자 크레딧 지급 요청. 1회 1~1000개, 사유·멱등 키가 필수입니다."""

    user_id: int = Field(ge=1)
    units: int = Field(ge=1, le=MAX_CREDIT_GRANT_UNITS)
    memo: str = Field(min_length=1, max_length=MAX_CREDIT_MEMO)
    idempotency_key: str = Field(min_length=1, max_length=MAX_CREDIT_IDEMPOTENCY_KEY)


class CreditAdjustRequest(BaseModel):
    """관리자 크레딧 조정 요청. 0 이 아닌 -1000~1000, 사유·멱등 키가 필수입니다."""

    user_id: int = Field(ge=1)
    delta: int = Field(ge=-MAX_CREDIT_ADJUST_DELTA, le=MAX_CREDIT_ADJUST_DELTA)
    memo: str = Field(min_length=1, max_length=MAX_CREDIT_MEMO)
    idempotency_key: str = Field(min_length=1, max_length=MAX_CREDIT_IDEMPOTENCY_KEY)

    @field_validator("delta")
    @classmethod
    def _reject_zero(cls, value: int) -> int:
        if value == 0:
            raise ValueError("조정 수량은 0 이 될 수 없습니다.")
        return value


MEMBERSHIP_NOT_FOUND = "회원을 찾을 수 없습니다."
CREDIT_KEY_CONFLICT = "같은 멱등 키로 다른 내용의 요청이 이미 처리되었습니다."
CREDIT_NEGATIVE_BALANCE = "조정 뒤 잔액이 0 미만이 되어 처리할 수 없습니다."


def _credit_entry_payload(row: BillingCreditLedger) -> dict[str, Any]:
    """원장 1행을 설계서 3.8 의 내역 항목으로 바꿉니다."""
    return {
        "id": row.id,
        "kind": row.kind,
        "delta": row.delta,
        "feature": row.feature,
        "bid_ntce_no": row.bid_ntce_no,
        "bid_ntce_ord": row.bid_ntce_ord,
        "memo": row.memo,
        "created_at": row.created_at,
    }


def _require_membership(session: Session, user_id: int) -> None:
    """대상 회원이 없으면 404 입니다."""
    if session.get(CustomUser, user_id) is None:
        raise HTTPException(status_code=404, detail=MEMBERSHIP_NOT_FOUND)


def _existing_credit_entry(
    session: Session,
    *,
    user_id: int,
    idempotency_key: str,
    kind: str,
    delta: int,
) -> BillingCreditLedger | None:
    """같은 멱등 키의 기존 행을 확인합니다. 내용이 다르면 409 입니다.

    같은 키로 같은 요청을 다시 보내면 기존 행을 그대로 돌려주고 새 행을 만들지
    않습니다. 키만 같고 회원·종류·수량이 다르면 중복이 아니라 충돌입니다.
    """
    existing = credit_ledger.entry_by_key(session, idempotency_key)
    if existing is None:
        return None
    if existing.user_id != user_id or existing.kind != kind or existing.delta != delta:
        raise HTTPException(status_code=409, detail=CREDIT_KEY_CONFLICT)
    return existing


# 설계서 3.8: 관리자 조회 기본 20건. 마이페이지 최근 내역(10건)과 따로 둔다.
ADMIN_CREDIT_HISTORY_DEFAULT_LIMIT = 20


@router.get("/admin/credits")
def copilot_admin_credits_endpoint(
    user_id: int = Query(ge=1),
    limit: int = Query(
        default=ADMIN_CREDIT_HISTORY_DEFAULT_LIMIT, ge=1, le=credit_ledger.MAX_HISTORY_LIMIT
    ),
    db: Session = Depends(get_db),
    user: CustomUser = Depends(require_staff_user),
) -> dict[str, Any]:
    """관리자 전용 회원 크레딧 잔액·최근 내역 조회(설계서 3.8)."""
    _require_membership(db, user_id)
    rows = credit_ledger.history(db, user_id, limit=limit)
    return {
        "user_id": user_id,
        "balance": credit_ledger.balance(db, user_id),
        "entries": [_credit_entry_payload(row) for row in rows],
    }


@router.post("/admin/credits/grant")
def copilot_admin_credit_grant_endpoint(
    payload: CreditGrantRequest,
    db: Session = Depends(get_db),
    user: CustomUser = Depends(require_staff_user),
) -> dict[str, Any]:
    """관리자 전용 크레딧 지급. 같은 멱등 키는 기존 행을 돌려줍니다."""
    _require_membership(db, payload.user_id)
    existing = _existing_credit_entry(
        db,
        user_id=payload.user_id,
        idempotency_key=payload.idempotency_key,
        kind=CREDIT_KIND_GRANT,
        delta=payload.units,
    )
    if existing is not None:
        return {
            "entry": _credit_entry_payload(existing),
            "balance": credit_ledger.balance(db, payload.user_id),
            "duplicated": True,
        }

    try:
        result = credit_ledger.grant(
            db,
            user_id=payload.user_id,
            amount=payload.units,
            idempotency_key=payload.idempotency_key,
            actor_user_id=user.id,
            memo=payload.memo,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    entry = result.entry or credit_ledger.entry_by_key(db, payload.idempotency_key)
    if entry is None:
        raise HTTPException(status_code=422, detail=CREDIT_KEY_CONFLICT)
    return {
        "entry": _credit_entry_payload(entry),
        "balance": result.balance,
        "duplicated": result.duplicated,
    }


@router.post("/admin/credits/adjust")
def copilot_admin_credit_adjust_endpoint(
    payload: CreditAdjustRequest,
    db: Session = Depends(get_db),
    user: CustomUser = Depends(require_staff_user),
) -> dict[str, Any]:
    """관리자 전용 크레딧 조정. 잔액을 음수로 만드는 조정은 거부합니다."""
    _require_membership(db, payload.user_id)
    existing = _existing_credit_entry(
        db,
        user_id=payload.user_id,
        idempotency_key=payload.idempotency_key,
        kind=CREDIT_KIND_ADJUST,
        delta=payload.delta,
    )
    if existing is not None:
        return {
            "entry": _credit_entry_payload(existing),
            "balance": credit_ledger.balance(db, payload.user_id),
            "duplicated": True,
        }

    try:
        result = credit_ledger.adjust(
            db,
            user_id=payload.user_id,
            delta=payload.delta,
            idempotency_key=payload.idempotency_key,
            memo=payload.memo,
            actor_user_id=user.id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    if not result.ok:
        raise HTTPException(status_code=422, detail=CREDIT_NEGATIVE_BALANCE)
    entry = result.entry or credit_ledger.entry_by_key(db, payload.idempotency_key)
    if entry is None:
        raise HTTPException(status_code=422, detail=CREDIT_KEY_CONFLICT)
    return {
        "entry": _credit_entry_payload(entry),
        "balance": result.balance,
        "duplicated": result.duplicated,
    }


@router.get("/notices/{bid_ntce_no}/summary")
@_measured("summary")
def notice_summary_endpoint(
    bid_ntce_no: str,
    ord: str = Query(default="000", max_length=10),
    db: Session = Depends(get_db),
    user: CustomUser = Depends(require_current_user),
) -> dict[str, Any]:
    key = normalize_notice_keys([(bid_ntce_no, ord)])[0]
    facts = load_notice_facts(db, [key], user_id=user.id, now=datetime.now(SEOUL_TZ)).get(key)
    if facts is None:
        raise HTTPException(status_code=404, detail=NOTICE_NOT_FOUND)
    return notice_summary(facts)


@router.get("/notices/{bid_ntce_no}/cards")
@_measured("cards")
def notice_cards_endpoint(
    bid_ntce_no: str,
    ord: str = Query(default="000", max_length=10),
    db: Session = Depends(get_db),
    user: CustomUser = Depends(require_current_user),
    redis: RedisConnection = Depends(get_collect_redis),
) -> dict[str, Any]:
    payload = load_cards(
        db,
        bid_ntce_no,
        ord,
        user_id=user.id,
        now=datetime.now(SEOUL_TZ),
        redis=redis,
    )
    if payload is None:
        raise HTTPException(status_code=404, detail=NOTICE_NOT_FOUND)
    copilot_metrics.record_verdicts(
        copilot_metrics.get_metrics_redis(),
        verdict_codes=[str(payload.get("verdict_summary", {}).get("code", ""))],
        now=utcnow(),
    )
    return payload


@router.post("/chips")
@_measured("chips")
def notice_chips_endpoint(
    payload: ChipsRequest,
    db: Session = Depends(get_db),
    user: CustomUser = Depends(require_current_user),
) -> dict[str, Any]:
    requested = normalize_notice_keys([(item.no, item.ord) for item in payload.notices])
    facts_map = load_notice_facts(
        db,
        requested,
        user_id=user.id,
        now=datetime.now(SEOUL_TZ),
        include_risk_details=False,
    )
    entries: list[dict[str, Any]] = []
    for key in requested:
        facts = facts_map.get(key)
        if facts is None:
            entries.append(
                {
                    "bid_ntce_no": key[0],
                    "bid_ntce_ord": key[1],
                    "found": False,
                    "chips": [],
                }
            )
            continue
        entries.append(notice_chip_entry(facts))
    verdict_codes: list[str] = []
    for key in requested:
        facts = facts_map.get(key)
        if facts is not None:
            verdict_codes.append(str(facts.judgment.verdict.get("code", "")))
    copilot_metrics.record_verdicts(
        copilot_metrics.get_metrics_redis(),
        verdict_codes=verdict_codes,
        now=utcnow(),
    )
    return {"notices": entries, "tier": "free"}


@router.post("/events", status_code=204)
@_measured("events")
def record_usage_event_endpoint(
    payload: UsageEventRequest,
    db: Session = Depends(get_db),
    user: CustomUser = Depends(require_current_user),
) -> Response:
    """화면 동작 이용 이벤트를 기록합니다. 실패해도 화면에는 영향이 없습니다.

    분당 한도를 넘긴 요청은 기록하지 않고 204 로 버립니다. 기록 실패도 204 로
    끝내 `sendBeacon` 쪽에 오류 화면이 생기지 않게 합니다.
    """
    try:
        record_event(db, user_id=user.id, payload=payload.model_dump(), now=utcnow())
    except Exception:
        db.rollback()
        logger.warning("코파일럿 이용 이벤트 기록 실패 (무시됨)", exc_info=True)
    return Response(status_code=204)


@router.get("/admin/metrics")
def copilot_admin_metrics_endpoint(
    days: int = Query(default=7, ge=1, le=copilot_metrics.MAX_DAYS),
    db: Session = Depends(get_db),
    user: CustomUser = Depends(require_staff_user),
) -> dict[str, Any]:
    """관리자 전용 코파일럿 지표 조회(설계서 9.4).

    최근 days 일(오늘 포함)의 엔드포인트별 호출 수·오류율·지연 구간과
    일별 01 판정 분포를 돌려줍니다. Redis 를 쓸 수 없으면 available=false 와
    빈 지표를 돌려주고 200 을 유지합니다. 같은 기간의 첨부 수집·추출 손실
    지표는 Redis 상태와 무관하게 `attachments` 로 덧붙입니다.
    """
    report = copilot_metrics.read_metrics(
        copilot_metrics.get_metrics_redis(), days=days, now=utcnow()
    )
    from src.app.services.attachments import metrics as attachment_metrics

    report["attachments"] = attachment_metrics.collect_attachment_loss(db, days=days, now=utcnow())
    return report
