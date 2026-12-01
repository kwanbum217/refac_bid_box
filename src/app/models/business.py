"""
src/app/models/business.py

AI 입찰 코파일럿 4단계(신원·제재·실적·팀) ORM 모델.

새 테이블 6개만 추가하며 기존 테이블·컬럼은 바꾸지 않습니다(G1). 결제
(`billing_*` 5종)는 PG 계약 전이라 이 파일에서 만들지 않습니다.

| 테이블 | 내용 |
| --- | --- |
| `account_business_identities` | 회원 사업자번호. 결정 D4-1 에 따라 암호문·조회용 해시만 저장 |
| `g2b_sanctions` | 조달청 공개 부정당 제재 정보 |
| `account_win_records` | 사용자별 낙찰 실적 파생 집계(일 1회 갱신) |
| `organizations` | Pro 요금제 팀 |
| `organization_members` | 팀 구성원과 역할 |

사업자번호 평문은 저장하지 않습니다. `bizno_ciphertext` 는 암호화 저장,
`bizno_hash` 는 같은 번호를 찾기 위한 HMAC-SHA256 자리입니다. `g2b_sanctions.bizno`
는 공개 제재 데이터라 평문을 씁니다.

시각 컬럼은 앱 공통 규약대로 UTC naive, 일자 컬럼은 DATE 입니다.
"""

from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import (
    CHAR,
    BigInteger,
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from src.app.core.db import Base, PKBigInteger
from src.app.core.timeutil import utcnow

# 외래키 제약명 상수. MySQL 은 제약명을 요구하므로 명시합니다.
FK_ACCOUNT_BUSINESS_IDENTITY_USER = "fk_account_business_identities_user_id"
FK_ACCOUNT_WIN_RECORD_USER = "fk_account_win_records_user_id"
FK_ORGANIZATION_BIZNO_IDENTITY = "fk_organizations_bizno_identity_id"
FK_ORGANIZATION_MEMBER_ORG = "fk_organization_members_org_id"
FK_ORGANIZATION_MEMBER_USER = "fk_organization_members_user_id"

# 사업자번호 검증 방식. D4-2(사업자 상태 확인 API) 결정 전에는 형식 검증만입니다.
BIZNO_METHOD_CHECKSUM = "checksum"
BIZNO_METHOD_API = "api"

# 팀 역할.
ORG_ROLE_OWNER = "owner"
ORG_ROLE_MEMBER = "member"

COLLATION_ARGS = {"mysql_charset": "utf8mb4", "mysql_collate": "utf8mb4_unicode_ci"}


class AccountBusinessIdentity(Base):
    """회원 사업자번호. 평문은 저장하지 않습니다(결정 D4-1)."""

    __tablename__ = "account_business_identities"
    __table_args__ = (
        UniqueConstraint(
            "bizno_hash",
            name="uq_account_business_identities_bizno_hash",
        ),
        COLLATION_ARGS,
    )

    id: Mapped[int] = mapped_column(PKBigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        PKBigInteger,
        ForeignKey(
            "accounts_customuser.id",
            name=FK_ACCOUNT_BUSINESS_IDENTITY_USER,
            ondelete="CASCADE",
        ),
        nullable=False,
    )
    bizno_ciphertext: Mapped[str] = mapped_column(
        String(512), nullable=False, comment="암호화한 사업자번호(평문 저장 금지)"
    )
    bizno_hash: Mapped[str] = mapped_column(
        CHAR(64), nullable=False, comment="조회용 HMAC-SHA256(16진 문자열)"
    )
    verified: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, comment="검증 통과 여부"
    )
    verified_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True, comment="검증 시각(UTC naive)"
    )
    method: Mapped[str] = mapped_column(String(30), nullable=False, comment="checksum|api")


class G2BSanction(Base):
    """조달청 공개 부정당 제재 1건."""

    __tablename__ = "g2b_sanctions"
    __table_args__ = (
        Index("ix_g2b_sanctions_bizno_end_date", "bizno", "end_date"),
        COLLATION_ARGS,
    )

    id: Mapped[int] = mapped_column(PKBigInteger, primary_key=True, autoincrement=True)
    bizno: Mapped[str] = mapped_column(
        String(20), nullable=False, comment="사업자번호(공개 제재 데이터라 평문 허용)"
    )
    corp_name: Mapped[str] = mapped_column(String(200), nullable=False, comment="업체명")
    sanction_type: Mapped[str] = mapped_column(String(50), nullable=False, comment="제재 구분")
    start_date: Mapped[date] = mapped_column(Date, nullable=False, comment="제재 시작일")
    end_date: Mapped[date | None] = mapped_column(
        Date, nullable=True, comment="제재 종료일(없으면 기간 미정)"
    )
    reason: Mapped[str | None] = mapped_column(Text, nullable=True, comment="제재 사유")
    source_ref: Mapped[str | None] = mapped_column(
        String(200), nullable=True, comment="출처 참조(공공데이터포털 응답 키)"
    )
    fetched_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utcnow, comment="수집 시각(UTC naive)"
    )


class AccountWinRecord(Base):
    """사용자별 낙찰 실적 파생 집계 1구간."""

    __tablename__ = "account_win_records"
    __table_args__ = (
        UniqueConstraint(
            "user_id",
            "period_start",
            "category",
            name="uq_account_win_records_user_period_category",
        ),
        COLLATION_ARGS,
    )

    id: Mapped[int] = mapped_column(PKBigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        PKBigInteger,
        ForeignKey(
            "accounts_customuser.id",
            name=FK_ACCOUNT_WIN_RECORD_USER,
            ondelete="CASCADE",
        ),
        nullable=False,
    )
    period_start: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, comment="집계 기간 시작(UTC naive)"
    )
    period_end: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, comment="집계 기간 끝(UTC naive)"
    )
    win_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, comment="낙찰 건수")
    win_amount: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, comment="낙찰 금액 합계(원)"
    )
    category: Mapped[str] = mapped_column(String(20), nullable=False, comment="업무구분 코드")
    refreshed_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utcnow, comment="갱신 시각(UTC naive)"
    )


class Organization(Base):
    """Pro 요금제 팀(조직)."""

    __tablename__ = "organizations"
    __table_args__ = (COLLATION_ARGS,)

    id: Mapped[int] = mapped_column(PKBigInteger, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False, comment="조직 이름")
    bizno_identity_id: Mapped[int | None] = mapped_column(
        PKBigInteger,
        ForeignKey(
            "account_business_identities.id",
            name=FK_ORGANIZATION_BIZNO_IDENTITY,
            ondelete="SET NULL",
        ),
        nullable=True,
        comment="대표 사업자번호 식별자",
    )


class OrganizationMember(Base):
    """조직 구성원과 역할."""

    __tablename__ = "organization_members"
    __table_args__ = (
        UniqueConstraint(
            "org_id",
            "user_id",
            name="uq_organization_members_org_user",
        ),
        COLLATION_ARGS,
    )

    id: Mapped[int] = mapped_column(PKBigInteger, primary_key=True, autoincrement=True)
    org_id: Mapped[int] = mapped_column(
        PKBigInteger,
        ForeignKey(
            "organizations.id",
            name=FK_ORGANIZATION_MEMBER_ORG,
            ondelete="CASCADE",
        ),
        nullable=False,
    )
    user_id: Mapped[int] = mapped_column(
        PKBigInteger,
        ForeignKey(
            "accounts_customuser.id",
            name=FK_ORGANIZATION_MEMBER_USER,
            ondelete="CASCADE",
        ),
        nullable=False,
    )
    role: Mapped[str] = mapped_column(String(20), nullable=False, comment="owner|member")
