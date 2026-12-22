"""
src/app/models/basis_amounts.py

나라장터가 개찰 전에 공개하는 용역 기초금액과 예비가격 범위 원장.

기존 표는 건드리지 않고 신규 표 `bid_basis_amounts` 하나만 정의합니다.
공고번호·차수·업무구분을 고유 키로 두어 같은 공고를 반복 수집해도 중복 행을
만들지 않고, 정정 공개일시가 더 늦은 응답만 같은 행의 금액을 갱신합니다.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import JSON, BigInteger, DateTime, Index, Numeric, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from src.app.core.db import Base, PKBigInteger
from src.app.core.timeutil import utcnow


class BidBasisAmount(Base):
    """용역 기초금액·예비가격 범위 공고당 1행.

    `bssamt` 가 공란인 응답은 행을 만들지 않으며, 기존 금액을 공란으로 지우지
    않습니다. `rsrvtn_prce_rng_bgn_rate`·`rsrvtn_prce_rng_end_rate` 는 공란이면
    NULL 입니다. 문자열 컬럼 콜레이션은 다른 표와 조인할 때 충돌하지 않도록
    `utf8mb4_unicode_ci` 로 명시합니다.
    """

    __tablename__ = "bid_basis_amounts"
    __table_args__ = (
        UniqueConstraint(
            "bid_ntce_no",
            "bid_ntce_ord",
            "category",
            name="uq_bid_basis_amounts",
        ),
        Index("ix_bid_basis_amounts_open_dt", "bssamt_open_dt"),
        Index("ix_bid_basis_amounts_category_collected", "category", "collected_at"),
        {"mysql_charset": "utf8mb4", "mysql_collate": "utf8mb4_unicode_ci"},
    )

    id: Mapped[int] = mapped_column(PKBigInteger, primary_key=True, autoincrement=True)
    bid_ntce_no: Mapped[str] = mapped_column(String(50), nullable=False, comment="입찰공고번호")
    bid_ntce_ord: Mapped[str] = mapped_column(
        String(10), nullable=False, default="000", comment="입찰공고차수"
    )
    bid_clsfc_no: Mapped[str] = mapped_column(
        String(20), nullable=False, default="0", comment="입찰분류번호"
    )
    category: Mapped[str] = mapped_column(
        String(10), nullable=False, default="Servc", comment="업무구분"
    )
    bid_ntce_nm: Mapped[str | None] = mapped_column(String(500), nullable=True, comment="공고명")
    bssamt: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="기초금액")
    bssamt_open_dt: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True, comment="기초금액 공개일시(KST naive)"
    )
    rsrvtn_prce_rng_bgn_rate: Mapped[Decimal | None] = mapped_column(
        Numeric(8, 3), nullable=True, comment="예비가격 범위 시작 비율"
    )
    rsrvtn_prce_rng_end_rate: Mapped[Decimal | None] = mapped_column(
        Numeric(8, 3), nullable=True, comment="예비가격 범위 끝 비율"
    )
    inpt_dt: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, comment="입력일시")
    raw_data: Mapped[dict[str, Any] | None] = mapped_column(
        JSON, nullable=True, comment="응답 원본 항목"
    )
    collected_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utcnow, comment="수집일시"
    )

    def __str__(self) -> str:
        return f"[{self.category}] {self.bid_ntce_no}-{self.bid_ntce_ord} 기초금액 {self.bssamt}"
