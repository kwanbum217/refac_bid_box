"""
src/app/models/method_reclass.py

낙찰방법 재분류 판정 ORM 모델.

낙찰방법 코드가 적격심사제가 아닌 공고라도 첨부 원문(공고문·과업지시서)에
정량평가로 배점한다는 안내 문구가 있으면 적격심사 평가 공고로 볼 수 있습니다.
이 테이블은 그런 재분류 판정 1건을 보관합니다.

기존 테이블·컬럼은 바꾸지 않고 신규 테이블 `notice_method_reclassifications`
만 추가합니다(G1). 판정 규칙 자체는 이 모듈의 범위가 아닙니다.

시각 컬럼은 앱 공통 규약대로 UTC naive 입니다.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from sqlalchemy import DateTime, ForeignKey, Index, Numeric, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from src.app.core.db import Base, PKBigInteger
from src.app.core.timeutil import utcnow

# 외래키 제약명 상수. MySQL 은 제약명을 요구하므로 명시합니다.
FK_NOTICE_METHOD_RECLASS_FILE = "fk_notice_method_reclassifications_file_id"

# 판정 값. 규칙 미적용·근거 부족은 undetermined 로 남깁니다.
VERDICT_QUALIFICATION = "qualification"
VERDICT_NOT_QUALIFICATION = "not_qualification"
VERDICT_UNDETERMINED = "undetermined"

VERDICTS = frozenset({VERDICT_QUALIFICATION, VERDICT_NOT_QUALIFICATION, VERDICT_UNDETERMINED})

COLLATION_ARGS = {"mysql_charset": "utf8mb4", "mysql_collate": "utf8mb4_unicode_ci"}


class NoticeMethodReclassification(Base):
    """공고 1건의 낙찰방법 재분류 판정."""

    __tablename__ = "notice_method_reclassifications"
    __table_args__ = (
        UniqueConstraint(
            "bid_ntce_no",
            "bid_ntce_ord",
            "rule_version",
            name="uq_notice_method_reclassifications_key",
        ),
        Index(
            "ix_notice_method_reclassifications_verdict_category",
            "verdict",
            "category",
        ),
        Index(
            "ix_notice_method_reclassifications_notice",
            "bid_ntce_no",
            "bid_ntce_ord",
        ),
        COLLATION_ARGS,
    )

    id: Mapped[int] = mapped_column(
        PKBigInteger,
        primary_key=True,
        autoincrement=True,
        comment="기본 키",
    )
    bid_ntce_no: Mapped[str] = mapped_column(String(40), nullable=False, comment="공고번호")
    bid_ntce_ord: Mapped[str] = mapped_column(String(10), nullable=False, comment="공고차수")
    category: Mapped[str] = mapped_column(
        String(20), nullable=False, comment="업무 구분(용역·공사·물품 등)"
    )
    source_method_code: Mapped[str | None] = mapped_column(
        String(20), nullable=True, comment="원래 낙찰방법 코드(raw_data.sucsfbidMthdCd)"
    )
    verdict: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        comment="qualification|not_qualification|undetermined",
    )
    standard_name: Mapped[str | None] = mapped_column(
        String(200), nullable=True, comment="문구가 가리키는 기준명"
    )
    standard_issuer: Mapped[str | None] = mapped_column(
        String(100), nullable=True, comment="기준 발행 기관"
    )
    standard_ref: Mapped[str | None] = mapped_column(
        String(100), nullable=True, comment="별표·조문 번호"
    )
    rule_key: Mapped[str | None] = mapped_column(
        String(100), nullable=True, comment="정량평가 규칙 레지스트리 키(미등록이면 NULL)"
    )
    pass_score: Mapped[Decimal | None] = mapped_column(
        Numeric(6, 2), nullable=True, comment="통과 기준 점수"
    )
    file_id: Mapped[int | None] = mapped_column(
        PKBigInteger,
        ForeignKey(
            "bid_attachment_files.id",
            name=FK_NOTICE_METHOD_RECLASS_FILE,
            ondelete="SET NULL",
        ),
        nullable=True,
        comment="근거 첨부 파일",
    )
    location: Mapped[str | None] = mapped_column(
        String(100), nullable=True, comment="원문 위치(p.12, 문단 3)"
    )
    quote: Mapped[str | None] = mapped_column(Text, nullable=True, comment="근거 원문 인용 1~2문장")
    rule_version: Mapped[str] = mapped_column(String(20), nullable=False, comment="판정 규칙 버전")
    judged_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utcnow, comment="판정 시각(UTC naive)"
    )

    def __str__(self) -> str:
        return f"[{self.bid_ntce_no}-{self.bid_ntce_ord}] {self.verdict} rule={self.rule_version}"
