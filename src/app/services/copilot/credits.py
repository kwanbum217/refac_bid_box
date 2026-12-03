"""코파일럿 크레딧 원장 서비스.

설계 정본: `docs/design/copilot_credit_plan_20261203.md` 2.1·3장·5장·7.1·8.1.

잔액은 별도 컬럼이 아니라 `billing_credit_ledger.delta` 합계입니다. 지급·차감·
환불·조정이 각각 1행이며 행을 고치거나 지우지 않습니다. 잘못 지급한 크레딧은
`adjust` 음수 행으로 회수합니다(C-8).

| 규칙 | 구현 |
| --- | --- |
| 잔액 | `SELECT COALESCE(SUM(delta), 0)` |
| 멱등 | `idempotency_key` 유일 제약. 중복이면 `duplicated` 결과 |
| 잔액 부족 | 차감 거부, 행을 쓰지 않음 |
| 음수 잔액 | 조정 거부, 행을 쓰지 않음 |
| 동시성 | 잔액 변경 전 사용자 행 `SELECT ... FOR UPDATE` |
| 재열람 | 같은 KST 달 같은 공고·차수·기능은 1회만 차감. 환불 뒤에는 다시 차감 |
| 지급 상한 | 관리자 1회 1~`COPILOT_CREDIT_GRANT_MAX`, 사유 필수(C-7) |
| 자동 지급·유효기간·판매 | 없음(C-1, C-2, C-6) |

시각은 모두 UTC naive 입니다. `now` 를 넘기지 않으면 `utcnow()` 를 씁니다.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, aliased

from src.app.core.config import settings
from src.app.core.timeutil import utcnow
from src.app.models.accounts import CustomUser
from src.app.models.copilot import (
    CREDIT_KIND_ADJUST,
    CREDIT_KIND_GRANT,
    CREDIT_KIND_REFUND,
    CREDIT_KIND_SPEND,
    CREDIT_SOURCE_ADMIN,
    CREDIT_SOURCE_PAYMENT,
    CREDIT_SOURCE_PROMOTION,
    CREDIT_SOURCE_SYSTEM,
    FEATURE_DEEP_REPORT,
    BillingCreditLedger,
)

# 한국은 일광절약시간이 없어 고정 +9시간입니다. `entitlements.usage_period_start`
# 와 같은 규칙이며, 두 모듈이 서로를 import 하지 않도록 여기서 다시 계산합니다.
SEOUL_UTC_OFFSET = timedelta(hours=9)

CREDIT_SOURCES = (
    CREDIT_SOURCE_ADMIN,
    CREDIT_SOURCE_PAYMENT,
    CREDIT_SOURCE_PROMOTION,
    CREDIT_SOURCE_SYSTEM,
)

REASON_GRANTED = "granted"
REASON_SPENT = "spent"
REASON_REFUNDED = "refunded"
REASON_ADJUSTED = "adjusted"
REASON_DUPLICATED = "duplicated"
REASON_ALREADY_CHARGED = "already_charged"
REASON_INSUFFICIENT_CREDITS = "insufficient_credits"
REASON_NEGATIVE_BALANCE = "negative_balance"
REASON_NO_CHARGE = "no_charge"

DEFAULT_HISTORY_LIMIT = 10
MAX_HISTORY_LIMIT = 100


@dataclass(frozen=True)
class CreditResult:
    """크레딧 변경 1회의 결과.

    `ok` 가 False 이면 거부되어 원장에 행이 없습니다. `duplicated` 는 같은
    멱등 키(또는 이미 차감한 공고)로 새 행을 만들지 않았다는 뜻입니다.
    """

    ok: bool
    duplicated: bool
    balance: int
    entry: BillingCreditLedger | None
    reason: str


def period_bounds(now: datetime) -> tuple[datetime, datetime]:
    """`now` 가 속한 KST 달력 월의 `[시작, 끝)` 을 UTC naive 로 돌려줍니다.

    차감 기준 월은 이용권 한도와 같습니다. KST 1일 00:00~09:00 사용량이 전월로
    새지 않도록 KST 월 1일 00:00 을 UTC 로 환산합니다.
    """
    kst = now + SEOUL_UTC_OFFSET
    start_kst = datetime(kst.year, kst.month, 1)
    if kst.month == 12:
        end_kst = datetime(kst.year + 1, 1, 1)
    else:
        end_kst = datetime(kst.year, kst.month + 1, 1)
    return start_kst - SEOUL_UTC_OFFSET, end_kst - SEOUL_UTC_OFFSET


def credit_units(feature: str) -> int:
    """기능 1회 차감 단가(C-3). `deep_report` 만 1이고 나머지는 0 입니다."""
    if feature == FEATURE_DEEP_REPORT:
        return int(settings.COPILOT_CREDIT_DEEP_REPORT_UNITS)
    return 0


def balance(session: Session, user_id: int) -> int:
    """원장 `delta` 합계. 잔액 컬럼이 없으므로 항상 이 값이 정본입니다."""
    stmt = select(func.coalesce(func.sum(BillingCreditLedger.delta), 0)).where(
        BillingCreditLedger.user_id == user_id
    )
    return int(session.scalar(stmt) or 0)


def history(
    session: Session,
    user_id: int,
    *,
    limit: int = DEFAULT_HISTORY_LIMIT,
) -> list[BillingCreditLedger]:
    """최근 원장 행을 최신순으로 돌려줍니다."""
    if limit < 1 or limit > MAX_HISTORY_LIMIT:
        raise ValueError(f"조회 건수는 1~{MAX_HISTORY_LIMIT} 이어야 합니다.")
    stmt = (
        select(BillingCreditLedger)
        .where(BillingCreditLedger.user_id == user_id)
        .order_by(BillingCreditLedger.created_at.desc(), BillingCreditLedger.id.desc())
        .limit(limit)
    )
    return list(session.scalars(stmt))


def _lock_user(session: Session, user_id: int) -> None:
    """잔액을 바꾸기 전에 사용자 행을 잠급니다. 없으면 `ValueError` 입니다."""
    found = session.scalar(select(CustomUser.id).where(CustomUser.id == user_id).with_for_update())
    if found is None:
        raise ValueError(f"사용자를 찾을 수 없습니다: {user_id}")


def entry_by_key(session: Session, idempotency_key: str) -> BillingCreditLedger | None:
    """멱등 키로 기존 원장 행을 찾습니다. 없으면 None 입니다."""
    stmt = (
        select(BillingCreditLedger)
        .where(BillingCreditLedger.idempotency_key == idempotency_key)
        .limit(1)
    )
    return session.scalars(stmt).first()


def _entry_by_key(session: Session, idempotency_key: str) -> BillingCreditLedger | None:
    return entry_by_key(session, idempotency_key)


def _duplicated(
    session: Session,
    *,
    user_id: int,
    reason: str = REASON_DUPLICATED,
    entry: BillingCreditLedger | None = None,
) -> CreditResult:
    """중복 요청 결과입니다. `entry` 는 기존 행이며, 있으면 그대로 돌려줍니다."""
    return CreditResult(
        ok=True,
        duplicated=True,
        balance=balance(session, user_id),
        entry=entry,
        reason=reason,
    )


def _commit(
    session: Session,
    row: BillingCreditLedger,
    *,
    user_id: int,
    reason: str,
) -> CreditResult:
    """행을 커밋하고 결과를 돌려줍니다. 유일 제약 충돌은 중복으로 봅니다."""
    key = row.idempotency_key
    session.add(row)
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        return _duplicated(
            session,
            user_id=user_id,
            entry=entry_by_key(session, key),
        )
    return CreditResult(
        ok=True,
        duplicated=False,
        balance=balance(session, user_id),
        entry=row,
        reason=reason,
    )


def _validate_source(source: str) -> None:
    if source not in CREDIT_SOURCES:
        raise ValueError(f"알 수 없는 크레딧 공급 경로입니다: {source}")


def _require_memo(memo: str | None) -> str:
    text = (memo or "").strip()
    if not text:
        raise ValueError("지급·조정 사유는 필수입니다.")
    return text


def grant(
    session: Session,
    *,
    user_id: int,
    amount: int,
    idempotency_key: str,
    source: str = CREDIT_SOURCE_ADMIN,
    source_ref: str | None = None,
    actor_user_id: int | None = None,
    memo: str | None = None,
    now: datetime | None = None,
) -> CreditResult:
    """크레딧을 지급합니다. 관리자 1회 지급은 1~상한이고 사유가 필수입니다."""
    _validate_source(source)
    max_grant = int(settings.COPILOT_CREDIT_GRANT_MAX)
    if amount < 1:
        raise ValueError("지급 수량은 1 이상이어야 합니다.")
    if source == CREDIT_SOURCE_ADMIN and amount > max_grant:
        raise ValueError(f"관리자 1회 지급 상한은 {max_grant}개입니다.")
    reason = _require_memo(memo)
    if not idempotency_key:
        raise ValueError("멱등 키는 필수입니다.")

    moment = utcnow() if now is None else now
    _lock_user(session, user_id)
    existing = _entry_by_key(session, idempotency_key)
    if existing is not None:
        return _duplicated(session, user_id=user_id, entry=existing)

    row = BillingCreditLedger(
        user_id=user_id,
        kind=CREDIT_KIND_GRANT,
        delta=amount,
        feature=None,
        bid_ntce_no=None,
        bid_ntce_ord=None,
        source=source,
        source_ref=source_ref,
        ref_ledger_id=None,
        actor_user_id=actor_user_id,
        memo=reason,
        idempotency_key=idempotency_key,
        created_at=moment,
    )
    return _commit(session, row, user_id=user_id, reason=REASON_GRANTED)


def _active_spend(
    session: Session,
    *,
    user_id: int,
    feature: str,
    bid_ntce_no: str,
    bid_ntce_ord: str,
    period_start: datetime,
    period_end: datetime,
) -> BillingCreditLedger | None:
    """이번 달 같은 공고·차수·기능의 차감 중 환불되지 않은 행 1건."""
    refund = aliased(BillingCreditLedger)
    stmt = (
        select(BillingCreditLedger)
        .outerjoin(refund, refund.ref_ledger_id == BillingCreditLedger.id)
        .where(
            BillingCreditLedger.user_id == user_id,
            BillingCreditLedger.kind == CREDIT_KIND_SPEND,
            BillingCreditLedger.feature == feature,
            BillingCreditLedger.bid_ntce_no == bid_ntce_no,
            BillingCreditLedger.bid_ntce_ord == bid_ntce_ord,
            BillingCreditLedger.created_at >= period_start,
            BillingCreditLedger.created_at < period_end,
            refund.id.is_(None),
        )
        .limit(1)
    )
    return session.scalars(stmt).first()


def active_spend(
    session: Session,
    *,
    user_id: int,
    feature: str,
    bid_ntce_no: str,
    bid_ntce_ord: str,
    now: datetime | None = None,
) -> BillingCreditLedger | None:
    """이번 KST 달 같은 공고·차수·기능의 환불되지 않은 크레딧 차감 1건.

    `entitlements` 가 차감 없이 재열람 여부만 확인할 때 씁니다. 행을 쓰지
    않으므로 읽기 전용 판정에 안전합니다.
    """
    moment = utcnow() if now is None else now
    period_start, period_end = period_bounds(moment)
    return _active_spend(
        session,
        user_id=user_id,
        feature=feature,
        bid_ntce_no=bid_ntce_no,
        bid_ntce_ord=bid_ntce_ord,
        period_start=period_start,
        period_end=period_end,
    )


def _spend_attempt(session: Session, *, user_id: int, period_start: datetime) -> int:
    stmt = (
        select(func.count())
        .select_from(BillingCreditLedger)
        .where(
            BillingCreditLedger.user_id == user_id,
            BillingCreditLedger.kind == CREDIT_KIND_SPEND,
            BillingCreditLedger.created_at >= period_start,
        )
    )
    return int(session.scalar(stmt) or 0) + 1


def spend(
    session: Session,
    *,
    user_id: int,
    feature: str,
    bid_ntce_no: str,
    bid_ntce_ord: str,
    idempotency_key: str | None = None,
    now: datetime | None = None,
) -> CreditResult:
    """기능 1회 열람을 크레딧으로 차감합니다.

    무료 기능(단가 0)은 원장에 쓰지 않습니다. 같은 KST 달 같은 공고·차수·기능은
    1회만 차감하고, 환불된 차감은 다시 차감할 수 있습니다. 잔액보다 큰 차감은
    거부하며 행을 쓰지 않습니다.
    """
    units = credit_units(feature)
    moment = utcnow() if now is None else now
    period_start, period_end = period_bounds(moment)

    if units <= 0:
        return CreditResult(
            ok=True,
            duplicated=False,
            balance=balance(session, user_id),
            entry=None,
            reason=REASON_NO_CHARGE,
        )

    _lock_user(session, user_id)
    key = idempotency_key or (
        f"spend:{user_id}:{feature}:{bid_ntce_no}:{bid_ntce_ord}:"
        f"{period_start:%Y%m%d}:{_spend_attempt(session, user_id=user_id, period_start=period_start)}"
    )
    existing = _entry_by_key(session, key)
    if existing is not None:
        return CreditResult(
            ok=True,
            duplicated=True,
            balance=balance(session, user_id),
            entry=existing,
            reason=REASON_DUPLICATED,
        )

    active = _active_spend(
        session,
        user_id=user_id,
        feature=feature,
        bid_ntce_no=bid_ntce_no,
        bid_ntce_ord=bid_ntce_ord,
        period_start=period_start,
        period_end=period_end,
    )
    if active is not None:
        return CreditResult(
            ok=True,
            duplicated=True,
            balance=balance(session, user_id),
            entry=active,
            reason=REASON_ALREADY_CHARGED,
        )

    current = balance(session, user_id)
    if current < units:
        return CreditResult(
            ok=False,
            duplicated=False,
            balance=current,
            entry=None,
            reason=REASON_INSUFFICIENT_CREDITS,
        )

    row = BillingCreditLedger(
        user_id=user_id,
        kind=CREDIT_KIND_SPEND,
        delta=-units,
        feature=feature,
        bid_ntce_no=bid_ntce_no,
        bid_ntce_ord=bid_ntce_ord,
        source=CREDIT_SOURCE_SYSTEM,
        source_ref=None,
        ref_ledger_id=None,
        actor_user_id=None,
        memo=None,
        idempotency_key=key,
        created_at=moment,
    )
    return _commit(session, row, user_id=user_id, reason=REASON_SPENT)


def refund(
    session: Session,
    *,
    user_id: int,
    ledger_id: int,
    idempotency_key: str | None = None,
    memo: str | None = None,
    actor_user_id: int | None = None,
    now: datetime | None = None,
) -> CreditResult:
    """차감 1건을 환불합니다. 같은 차감은 두 번 환불되지 않습니다."""
    spend_row = session.scalars(
        select(BillingCreditLedger)
        .where(
            BillingCreditLedger.id == ledger_id,
            BillingCreditLedger.user_id == user_id,
            BillingCreditLedger.kind == CREDIT_KIND_SPEND,
        )
        .limit(1)
    ).first()
    if spend_row is None:
        raise ValueError(f"환불할 차감 행이 없습니다: {ledger_id}")
    if spend_row.delta >= 0:
        raise ValueError(f"차감 행의 delta 가 음수가 아닙니다: {ledger_id}")

    moment = utcnow() if now is None else now
    _lock_user(session, user_id)
    key = idempotency_key or f"refund:{spend_row.id}"
    existing = _entry_by_key(session, key)
    if existing is not None:
        return CreditResult(
            ok=True,
            duplicated=True,
            balance=balance(session, user_id),
            entry=existing,
            reason=REASON_DUPLICATED,
        )
    already = session.scalars(
        select(BillingCreditLedger)
        .where(
            BillingCreditLedger.user_id == user_id,
            BillingCreditLedger.kind == CREDIT_KIND_REFUND,
            BillingCreditLedger.ref_ledger_id == spend_row.id,
        )
        .limit(1)
    ).first()
    if already is not None:
        return CreditResult(
            ok=True,
            duplicated=True,
            balance=balance(session, user_id),
            entry=already,
            reason=REASON_DUPLICATED,
        )

    row = BillingCreditLedger(
        user_id=user_id,
        kind=CREDIT_KIND_REFUND,
        delta=-spend_row.delta,
        feature=spend_row.feature,
        bid_ntce_no=spend_row.bid_ntce_no,
        bid_ntce_ord=spend_row.bid_ntce_ord,
        source=CREDIT_SOURCE_SYSTEM,
        source_ref=None,
        ref_ledger_id=spend_row.id,
        actor_user_id=actor_user_id,
        memo=(memo or "").strip() or None,
        idempotency_key=key,
        created_at=moment,
    )
    return _commit(session, row, user_id=user_id, reason=REASON_REFUNDED)


def adjust(
    session: Session,
    *,
    user_id: int,
    delta: int,
    idempotency_key: str,
    memo: str | None,
    source: str = CREDIT_SOURCE_ADMIN,
    source_ref: str | None = None,
    actor_user_id: int | None = None,
    now: datetime | None = None,
) -> CreditResult:
    """원장에 조정 행을 남깁니다. 음수 조정은 잘못 지급한 크레딧 회수입니다.

    조정 뒤 잔액이 0 미만이면 거부하며 행을 쓰지 않습니다. 사유는 필수입니다.
    """
    _validate_source(source)
    if delta == 0:
        raise ValueError("조정 수량은 0 이 될 수 없습니다.")
    reason = _require_memo(memo)
    if not idempotency_key:
        raise ValueError("멱등 키는 필수입니다.")

    moment = utcnow() if now is None else now
    _lock_user(session, user_id)
    existing = _entry_by_key(session, idempotency_key)
    if existing is not None:
        return _duplicated(session, user_id=user_id, entry=existing)

    current = balance(session, user_id)
    if current + delta < 0:
        return CreditResult(
            ok=False,
            duplicated=False,
            balance=current,
            entry=None,
            reason=REASON_NEGATIVE_BALANCE,
        )

    row = BillingCreditLedger(
        user_id=user_id,
        kind=CREDIT_KIND_ADJUST,
        delta=delta,
        feature=None,
        bid_ntce_no=None,
        bid_ntce_ord=None,
        source=source,
        source_ref=source_ref,
        ref_ledger_id=None,
        actor_user_id=actor_user_id,
        memo=reason,
        idempotency_key=idempotency_key,
        created_at=moment,
    )
    return _commit(session, row, user_id=user_id, reason=REASON_ADJUSTED)
