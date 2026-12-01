"""AI 입찰 코파일럿 이용권·사용량 원장 서비스.

설계 정본: `docs/design/ai_bid_copilot_stages_design_20261130.md` 6.2.

결제는 없습니다. 시범 고객에게는 관리자가 이용권을 수동 부여합니다.

| 규칙 | 구현 |
| --- | --- |
| 차감 대상 | `features.py` 9.3 등록표에서 `tier_now == "paid"` 인 기능의 첫 열람 |
| 월 기준 | 달력 월 1일 00:00 Asia/Seoul 을 UTC naive 로 환산한 시점 |
| 재열람 | 같은 사용자·월·공고·차수·기능은 원장 1건이므로 다시 차감하지 않음 |
| 한도 | 이번 달 `units` 합 + 기능 차감 단위가 요금제 `monthly_quota` 를 넘으면 거부 |
| 동시성 | 유일 제약 INSERT 로 멱등. 한도 검사와 INSERT 는 한 트랜잭션 |
| 무료 기능 | 원장에 쓰지 않고 항상 허용 |

시각은 모두 UTC naive 입니다. `now` 를 넘기지 않으면 `utcnow()` 를 씁니다.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from src.app.core.timeutil import utcnow
from src.app.models.copilot import (
    PLAN_FREE,
    AccountCopilotEntitlement,
    CopilotPlan,
    CopilotUsageLedger,
)
from src.app.services.copilot import features

# 한국은 일광절약시간이 없어 고정 +9시간입니다. `src/app/core/timeutil.py` 의
# kst_now 와 같은 규칙이며, 여기서는 월 경계 계산에만 씁니다.
SEOUL_UTC_OFFSET = timedelta(hours=9)

# 무료 요금제 행이 아직 없을 때 쓰는 기본 한도. 1·2단계 무료 기능은 한도와
# 무관하게 동작하므로 값이 0 이어도 화면이 막히지 않습니다.
FREE_MONTHLY_QUOTA = 0

REASON_FREE = "free"
REASON_CHARGED = "charged"
REASON_ALREADY_CHARGED = "already_charged"
REASON_QUOTA_EXCEEDED = "quota_exceeded"


@dataclass(frozen=True)
class Entitlement:
    """현재 적용 중인 이용권 1구간.

    활성 이용권이 없으면 `plan_code` 가 `free` 인 기본값을 돌려주며
    `is_default` 가 True 입니다.
    """

    plan_code: str
    monthly_quota: int
    period_start: datetime
    period_end: datetime
    granted_by: str | None
    note: str | None
    is_default: bool = False


@dataclass(frozen=True)
class ConsumeResult:
    """유료 기능 1회 열람의 차감 결과."""

    allowed: bool
    charged: bool
    used: int
    quota: int
    reason: str


def usage_period_start(now: datetime) -> datetime:
    """`now` 가 속한 달력 월의 시작(UTC naive)을 돌려줍니다.

    이용권 기간 시작이 아니라 월 한도 기준입니다. KST 달력 월 1일 00:00 을
    UTC 로 환산하므로, KST 1일 00:00~09:00 사용량이 전월로 새지 않습니다.
    """
    kst = now + SEOUL_UTC_OFFSET
    month_start_kst = datetime(kst.year, kst.month, 1)
    return month_start_kst - SEOUL_UTC_OFFSET


def _next_month_start(now: datetime) -> datetime:
    """`usage_period_start(now)` 의 다음 달 시작(UTC naive)을 돌려줍니다."""
    kst = now + SEOUL_UTC_OFFSET
    if kst.month == 12:
        next_start_kst = datetime(kst.year + 1, 1, 1)
    else:
        next_start_kst = datetime(kst.year, kst.month + 1, 1)
    return next_start_kst - SEOUL_UTC_OFFSET


def _load_plan(session: Session, plan_code: str) -> CopilotPlan | None:
    stmt = select(CopilotPlan).where(CopilotPlan.code == plan_code).limit(1)
    return session.scalars(stmt).first()


def _free_plan_quota(session: Session) -> int:
    plan = _load_plan(session, PLAN_FREE)
    return plan.monthly_quota if plan is not None else FREE_MONTHLY_QUOTA


def current_entitlement(
    session: Session,
    user_id: int,
    *,
    now: datetime | None = None,
) -> Entitlement:
    """`now` 에 적용 중인 이용권을 돌려줍니다.

    `period_start <= now < period_end` 인 이용권 중 가장 늦게 시작한 것을
    고릅니다. 활성 이용권이 없으면 무료 기본값을 돌려줍니다.
    """
    moment = utcnow() if now is None else now
    stmt = (
        select(AccountCopilotEntitlement)
        .where(
            AccountCopilotEntitlement.user_id == user_id,
            AccountCopilotEntitlement.period_start <= moment,
            AccountCopilotEntitlement.period_end > moment,
        )
        .order_by(
            AccountCopilotEntitlement.period_start.desc(),
            AccountCopilotEntitlement.id.desc(),
        )
        .limit(1)
    )
    row = session.scalars(stmt).first()
    if row is None:
        return Entitlement(
            plan_code=PLAN_FREE,
            monthly_quota=_free_plan_quota(session),
            period_start=usage_period_start(moment),
            period_end=_next_month_start(moment),
            granted_by=None,
            note=None,
            is_default=True,
        )

    plan = _load_plan(session, row.plan_code)
    return Entitlement(
        plan_code=row.plan_code,
        monthly_quota=plan.monthly_quota if plan is not None else FREE_MONTHLY_QUOTA,
        period_start=row.period_start,
        period_end=row.period_end,
        granted_by=row.granted_by,
        note=row.note,
    )


def grant_entitlement(
    session: Session,
    *,
    user_id: int,
    plan_code: str,
    period_start: datetime,
    period_end: datetime,
    granted_by: str = "admin",
    note: str | None = None,
) -> AccountCopilotEntitlement:
    """이용권 1구간을 부여합니다. 결제 없이 관리자가 수동으로 실행합니다.

    `copilot_plans` 에 활성 상태인 `plan_code` 가 없거나 기간이 비어 있으면
    `ValueError` 입니다.
    """
    if period_start >= period_end:
        raise ValueError("이용권 기간 시작은 끝보다 앞서야 합니다.")

    plan = _load_plan(session, plan_code)
    if plan is None or not plan.active:
        raise ValueError(f"사용할 수 없는 요금제입니다: {plan_code}")

    row = AccountCopilotEntitlement(
        user_id=user_id,
        plan_code=plan_code,
        period_start=period_start,
        period_end=period_end,
        granted_by=granted_by,
        note=note,
    )
    session.add(row)
    session.commit()
    return row


def _existing_ledger_entry(
    session: Session,
    *,
    user_id: int,
    period_start: datetime,
    bid_ntce_no: str,
    bid_ntce_ord: str,
    feature: str,
) -> CopilotUsageLedger | None:
    stmt = (
        select(CopilotUsageLedger)
        .where(
            CopilotUsageLedger.user_id == user_id,
            CopilotUsageLedger.period_start == period_start,
            CopilotUsageLedger.bid_ntce_no == bid_ntce_no,
            CopilotUsageLedger.bid_ntce_ord == bid_ntce_ord,
            CopilotUsageLedger.feature == feature,
        )
        .limit(1)
    )
    return session.scalars(stmt).first()


def _month_units(session: Session, user_id: int, period_start: datetime) -> int:
    stmt = select(func.coalesce(func.sum(CopilotUsageLedger.units), 0)).where(
        CopilotUsageLedger.user_id == user_id,
        CopilotUsageLedger.period_start == period_start,
    )
    return int(session.scalar(stmt) or 0)


def monthly_usage(
    session: Session,
    user_id: int,
    *,
    now: datetime | None = None,
) -> tuple[int, int]:
    """이번 달 사용량과 한도를 `(used, quota)` 로 돌려줍니다.

    `used` 는 `usage_period_start(now)` 가 속한 달의 원장 `units` 합이고,
    `quota` 는 그 시점에 적용 중인 이용권의 `monthly_quota` 입니다. 마이페이지
    사용량 막대(설계서 6.2)가 이 값을 읽습니다.
    """
    moment = utcnow() if now is None else now
    used = _month_units(session, user_id, usage_period_start(moment))
    quota = current_entitlement(session, user_id, now=moment).monthly_quota
    return used, quota


def consume(
    session: Session,
    *,
    user_id: int,
    feature: str,
    bid_ntce_no: str,
    bid_ntce_ord: str,
    now: datetime | None = None,
) -> ConsumeResult:
    """기능 1회 열람을 정산합니다.

    무료 기능은 원장에 쓰지 않습니다. 유료 기능은 같은 사용자·월·공고·차수·
    기능의 첫 열람만 차감하고, 재열람은 차감하지 않습니다. 이번 달 사용량에
    차감 단위를 더해 한도를 넘으면 `quota_exceeded` 로 거부합니다.

    한도 검사와 INSERT 는 한 트랜잭션입니다. 동시 요청이 유일 제약을 먼저
    통과하면(IntegrityError) 롤백하고 이미 차감된 것으로 봅니다.
    """
    moment = utcnow() if now is None else now
    period_start = usage_period_start(moment)
    spec = features.get_feature(feature)
    entitlement = current_entitlement(session, user_id, now=moment)
    quota = entitlement.monthly_quota
    used = _month_units(session, user_id, period_start)

    if spec.tier_now != features.TIER_PAID:
        return ConsumeResult(
            allowed=True,
            charged=False,
            used=used,
            quota=quota,
            reason=REASON_FREE,
        )

    existing = _existing_ledger_entry(
        session,
        user_id=user_id,
        period_start=period_start,
        bid_ntce_no=bid_ntce_no,
        bid_ntce_ord=bid_ntce_ord,
        feature=feature,
    )
    if existing is not None:
        return ConsumeResult(
            allowed=True,
            charged=False,
            used=used,
            quota=quota,
            reason=REASON_ALREADY_CHARGED,
        )

    if used + spec.units > quota:
        return ConsumeResult(
            allowed=False,
            charged=False,
            used=used,
            quota=quota,
            reason=REASON_QUOTA_EXCEEDED,
        )

    session.add(
        CopilotUsageLedger(
            user_id=user_id,
            period_start=period_start,
            bid_ntce_no=bid_ntce_no,
            bid_ntce_ord=bid_ntce_ord,
            feature=feature,
            units=spec.units,
        )
    )
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        return ConsumeResult(
            allowed=True,
            charged=False,
            used=_month_units(session, user_id, period_start),
            quota=quota,
            reason=REASON_ALREADY_CHARGED,
        )

    return ConsumeResult(
        allowed=True,
        charged=True,
        used=_month_units(session, user_id, period_start),
        quota=quota,
        reason=REASON_CHARGED,
    )
