"""
src/app/models/copilot.py

AI 입찰 코파일럿 2단계(측정·이용권·자기 신고) ORM 모델.

새 테이블 6개와 요금제 가격 테이블 1개만 추가하며 기존 테이블·컬럼은 바꾸지
않습니다(G1). 서비스·API·화면은 이 파일의 범위가 아닙니다.

| 테이블 | 카디널리티 | 내용 |
| --- | --- | --- |
| `copilot_usage_events` | 화면 동작 1건당 1행 | 칩·카드·탭·질문·인쇄 열람 기록 |
| `copilot_plans` | 요금제 1종당 1행 | 월 이용 한도·기능 플래그 |
| `account_copilot_entitlements` | 기간 1구간당 1행 | 관리자 수동 부여 이용권 |
| `copilot_usage_ledger` | 공고·기능 1건당 1행 | 유료 기능 차감 원장. 유일 제약으로 멱등 차감 |
| `account_held_licenses` | 보유 면허 1건당 1행 | 자기 신고 면허 |
| `account_performance_records` | 실적 1건당 1행 | 자기 신고 실적 |
| `copilot_plan_prices` | 가격 1구간당 1행 | 목업 가격을 코드에 박지 않기 위한 가격표 |
| `billing_credit_ledger` | 원장 1행당 1행 | 크레딧 지급·차감·환불·조정. 잔액은 `delta` 합계 |

시각 컬럼은 앱 공통 규약대로 UTC naive 입니다. 금액은 BIGINT, 일자는 DATE 입니다.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from src.app.core.db import Base, PKBigInteger
from src.app.core.timeutil import utcnow

# 외래키 제약명 상수. MySQL 은 제약명을 요구하므로 명시합니다.
FK_COPILOT_USAGE_EVENT_USER = "fk_copilot_usage_events_user_id"
FK_ACCOUNT_COPILOT_ENTITLEMENT_USER = "fk_account_copilot_entitlements_user_id"
FK_COPILOT_USAGE_LEDGER_USER = "fk_copilot_usage_ledger_user_id"
FK_ACCOUNT_HELD_LICENSE_USER = "fk_account_held_licenses_user_id"
FK_ACCOUNT_PERFORMANCE_RECORD_USER = "fk_account_performance_records_user_id"
FK_BILLING_CREDIT_LEDGER_USER = "fk_billing_credit_ledger_user_id"
FK_BILLING_CREDIT_LEDGER_REF = "fk_billing_credit_ledger_ref_ledger_id"
FK_BILLING_CREDIT_LEDGER_ACTOR = "fk_billing_credit_ledger_actor_user_id"

# 크레딧 원장 행 종류. 회수는 삭제가 아니라 음수 `adjust` 행입니다.
CREDIT_KIND_GRANT = "grant"
CREDIT_KIND_SPEND = "spend"
CREDIT_KIND_REFUND = "refund"
CREDIT_KIND_ADJUST = "adjust"

# 크레딧 공급·차감 경로.
CREDIT_SOURCE_ADMIN = "admin"
CREDIT_SOURCE_PAYMENT = "payment"
CREDIT_SOURCE_PROMOTION = "promotion"
CREDIT_SOURCE_SYSTEM = "system"

# 2단계 화면 동작. 브라우저 sendBeacon 이 보내는 값과 같습니다.
EVENT_CHIP_OPEN = "chip_open"
EVENT_CARD_VIEW = "card_view"
EVENT_TAB_OPEN = "tab_open"
EVENT_QUESTION_CLICK = "question_click"
EVENT_REPORT_PRINT = "report_print"

# 요금제 코드. `copilot_plans.code` 와 `account_copilot_entitlements.plan_code` 가 공유합니다.
PLAN_FREE = "free"
PLAN_LIGHT = "light"
PLAN_PRO = "pro"

# 이용권 부여 경로.
GRANTED_BY_ADMIN = "admin"
GRANTED_BY_PAYMENT = "payment"

# 원장 차감 대상 기능. 9.3 기능 등록표에서 `paid` 인 기능의 첫 열람만 차감합니다.
FEATURE_DEEP_REPORT = "deep_report"

# 가격표 청구 주기. `monthly` 는 구독, `single` 은 단건 크레딧입니다.
BILLING_PERIOD_MONTHLY = "monthly"
BILLING_PERIOD_SINGLE = "single"

COLLATION_ARGS = {"mysql_charset": "utf8mb4", "mysql_collate": "utf8mb4_unicode_ci"}


class CopilotUsageEvent(Base):
    """코파일럿 화면 동작 1건의 이용 기록."""

    __tablename__ = "copilot_usage_events"
    __table_args__ = (
        Index("ix_copilot_usage_events_user_created", "user_id", "created_at"),
        Index("ix_copilot_usage_events_notice", "bid_ntce_no", "bid_ntce_ord"),
        COLLATION_ARGS,
    )

    id: Mapped[int] = mapped_column(PKBigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        PKBigInteger,
        ForeignKey(
            "accounts_customuser.id",
            name=FK_COPILOT_USAGE_EVENT_USER,
            ondelete="CASCADE",
        ),
        nullable=False,
        comment="행위자",
    )
    event: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        comment="chip_open|card_view|tab_open|question_click|report_print",
    )
    bid_ntce_no: Mapped[str] = mapped_column(String(40), nullable=False, comment="공고번호")
    bid_ntce_ord: Mapped[str] = mapped_column(String(10), nullable=False, comment="공고차수")
    card: Mapped[str | None] = mapped_column(
        String(20), nullable=True, comment="카드 식별자(01·02·03)"
    )
    dwell_ms: Mapped[int | None] = mapped_column(
        Integer, nullable=True, comment="체류 시간(밀리초)"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utcnow, comment="기록 시각(UTC naive)"
    )


class CopilotPlan(Base):
    """요금제 정의. 가격은 `copilot_plan_prices` 에서 읽습니다."""

    __tablename__ = "copilot_plans"
    __table_args__ = (
        UniqueConstraint("code", name="uq_copilot_plans_code"),
        COLLATION_ARGS,
    )

    id: Mapped[int] = mapped_column(PKBigInteger, primary_key=True, autoincrement=True)
    code: Mapped[str] = mapped_column(String(20), nullable=False, comment="free|light|pro")
    monthly_quota: Mapped[int] = mapped_column(Integer, nullable=False, comment="월 이용 한도(회)")
    features: Mapped[dict[str, Any]] = mapped_column(
        JSON, nullable=False, default=dict, comment="기능 플래그. 9.3 등록표와 대응"
    )
    active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, comment="판매·부여 가능 여부"
    )


class AccountCopilotEntitlement(Base):
    """회원에게 부여한 코파일럿 이용권 1구간."""

    __tablename__ = "account_copilot_entitlements"
    __table_args__ = (COLLATION_ARGS,)

    id: Mapped[int] = mapped_column(PKBigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        PKBigInteger,
        ForeignKey(
            "accounts_customuser.id",
            name=FK_ACCOUNT_COPILOT_ENTITLEMENT_USER,
            ondelete="CASCADE",
        ),
        nullable=False,
    )
    plan_code: Mapped[str] = mapped_column(String(20), nullable=False, comment="copilot_plans.code")
    period_start: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, comment="이용 기간 시작(UTC naive)"
    )
    period_end: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, comment="이용 기간 끝(UTC naive)"
    )
    granted_by: Mapped[str] = mapped_column(String(20), nullable=False, comment="admin|payment")
    note: Mapped[str | None] = mapped_column(String(255), nullable=True, comment="부여 사유·메모")


class CopilotUsageLedger(Base):
    """유료 기능 차감 원장. 같은 공고·기간 재열람은 1회만 차감합니다."""

    __tablename__ = "copilot_usage_ledger"
    __table_args__ = (
        UniqueConstraint(
            "user_id",
            "period_start",
            "bid_ntce_no",
            "bid_ntce_ord",
            "feature",
            name="uq_copilot_usage_ledger_period_feature",
        ),
        COLLATION_ARGS,
    )

    id: Mapped[int] = mapped_column(PKBigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        PKBigInteger,
        ForeignKey(
            "accounts_customuser.id",
            name=FK_COPILOT_USAGE_LEDGER_USER,
            ondelete="CASCADE",
        ),
        nullable=False,
    )
    period_start: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, comment="차감 기준 기간 시작(UTC naive)"
    )
    bid_ntce_no: Mapped[str] = mapped_column(String(40), nullable=False)
    bid_ntce_ord: Mapped[str] = mapped_column(String(10), nullable=False)
    feature: Mapped[str] = mapped_column(
        String(20), nullable=False, comment="차감 기능(deep_report)"
    )
    units: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, comment="차감 단위(기본 1)"
    )
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow)


class AccountHeldLicense(Base):
    """회원이 자기 신고한 보유 면허 1건."""

    __tablename__ = "account_held_licenses"
    __table_args__ = (COLLATION_ARGS,)

    id: Mapped[int] = mapped_column(PKBigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        PKBigInteger,
        ForeignKey(
            "accounts_customuser.id",
            name=FK_ACCOUNT_HELD_LICENSE_USER,
            ondelete="CASCADE",
        ),
        nullable=False,
    )
    license_code: Mapped[str] = mapped_column(
        String(20), nullable=False, comment="공고 탐색 업종(면허) 필터와 같은 코드"
    )
    license_name: Mapped[str] = mapped_column(
        String(200), nullable=False, comment="신고한 면허 이름"
    )
    registered_on: Mapped[date | None] = mapped_column(Date, nullable=True, comment="면허 등록일")
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow)


class AccountPerformanceRecord(Base):
    """회원이 자기 신고한 수행 실적 1건."""

    __tablename__ = "account_performance_records"
    __table_args__ = (COLLATION_ARGS,)

    id: Mapped[int] = mapped_column(PKBigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        PKBigInteger,
        ForeignKey(
            "accounts_customuser.id",
            name=FK_ACCOUNT_PERFORMANCE_RECORD_USER,
            ondelete="CASCADE",
        ),
        nullable=False,
    )
    category: Mapped[str] = mapped_column(String(20), nullable=False, comment="업무구분 코드")
    title: Mapped[str] = mapped_column(String(200), nullable=False, comment="용역명")
    client_name: Mapped[str] = mapped_column(String(200), nullable=False, comment="발주처")
    contract_amount: Mapped[int] = mapped_column(
        BigInteger, nullable=False, comment="계약 금액(원)"
    )
    start_date: Mapped[date | None] = mapped_column(Date, nullable=True, comment="계약 시작일")
    end_date: Mapped[date | None] = mapped_column(Date, nullable=True, comment="계약 종료일")
    is_public_sector: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, comment="공공 발주 여부"
    )
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow)


class CopilotPlanPrice(Base):
    """요금제 가격표 1구간. 가격은 코드가 아니라 이 테이블에서 읽습니다."""

    __tablename__ = "copilot_plan_prices"
    __table_args__ = (
        UniqueConstraint(
            "plan_code",
            "billing_period",
            "effective_from",
            name="uq_copilot_plan_prices_effective",
        ),
        COLLATION_ARGS,
    )

    id: Mapped[int] = mapped_column(PKBigInteger, primary_key=True, autoincrement=True)
    plan_code: Mapped[str] = mapped_column(String(20), nullable=False, comment="copilot_plans.code")
    price_krw: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="가격(원)")
    billing_period: Mapped[str] = mapped_column(
        String(20), nullable=False, comment="monthly|single"
    )
    effective_from: Mapped[date] = mapped_column(Date, nullable=False, comment="적용 시작일")
    effective_to: Mapped[date | None] = mapped_column(
        Date, nullable=True, comment="적용 종료일(없으면 현재)"
    )
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, comment="사용 여부")


class BillingCreditLedger(Base):
    """코파일럿 크레딧 원장 1행. 잔액은 이 테이블 `delta` 합계입니다.

    지급(`grant`), 차감(`spend`), 환불(`refund`), 조정(`adjust`)이 각각 1행이며
    행을 지우거나 고치지 않습니다. 회수는 음수 `adjust` 행으로 남깁니다.
    같은 `idempotency_key` 는 유일 제약으로 두 행이 될 수 없습니다.
    """

    __tablename__ = "billing_credit_ledger"
    __table_args__ = (
        UniqueConstraint(
            "idempotency_key",
            name="uq_billing_credit_ledger_idempotency",
        ),
        Index("ix_billing_credit_ledger_user_created", "user_id", "created_at"),
        Index(
            "ix_billing_credit_ledger_notice",
            "user_id",
            "feature",
            "bid_ntce_no",
            "bid_ntce_ord",
        ),
        COLLATION_ARGS,
    )

    id: Mapped[int] = mapped_column(PKBigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        PKBigInteger,
        ForeignKey(
            "accounts_customuser.id",
            name=FK_BILLING_CREDIT_LEDGER_USER,
            ondelete="CASCADE",
        ),
        nullable=False,
    )
    kind: Mapped[str] = mapped_column(
        String(16), nullable=False, comment="grant|spend|refund|adjust"
    )
    delta: Mapped[int] = mapped_column(
        Integer, nullable=False, comment="부호 있는 증감. 지급·환불은 +, 차감은 -"
    )
    feature: Mapped[str | None] = mapped_column(
        String(20), nullable=True, comment="차감 기능(deep_report)"
    )
    bid_ntce_no: Mapped[str | None] = mapped_column(String(40), nullable=True)
    bid_ntce_ord: Mapped[str | None] = mapped_column(String(10), nullable=True)
    source: Mapped[str] = mapped_column(
        String(20), nullable=False, comment="admin|payment|promotion|system"
    )
    source_ref: Mapped[str | None] = mapped_column(
        String(100), nullable=True, comment="관리자 지급 요청 키, 향후 PG 결제 ID"
    )
    ref_ledger_id: Mapped[int | None] = mapped_column(
        PKBigInteger,
        ForeignKey(
            "billing_credit_ledger.id",
            name=FK_BILLING_CREDIT_LEDGER_REF,
            ondelete="SET NULL",
        ),
        nullable=True,
        comment="환불이 가리키는 차감 행",
    )
    actor_user_id: Mapped[int | None] = mapped_column(
        PKBigInteger,
        ForeignKey(
            "accounts_customuser.id",
            name=FK_BILLING_CREDIT_LEDGER_ACTOR,
            ondelete="SET NULL",
        ),
        nullable=True,
        comment="지급·조정한 관리자",
    )
    memo: Mapped[str | None] = mapped_column(
        String(255), nullable=True, comment="지급 사유·정정 사유"
    )
    idempotency_key: Mapped[str] = mapped_column(
        String(100), nullable=False, comment="유일 제약. 중복 지급·환불 방지"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utcnow, comment="기록 시각(UTC naive)"
    )
