"""
src/app/models/attachments.py

AI 입찰 코파일럿 3단계(공고 원문 분석) ORM 모델.

새 테이블 3개만 추가하며 기존 테이블·컬럼은 바꾸지 않습니다(G1).

| 테이블 | 내용 |
| --- | --- |
| `bid_attachment_files` | 공고 첨부 파일 수집 상태와 저장 경로·해시 |
| `bid_attachment_texts` | 첨부에서 추출한 쪽·문단 단위 원문 |
| `bid_risk_findings` | 독소조항 스캔 결과 1건 |

원문 본문은 LONGTEXT 입니다. SQLAlchemy 기본 Text 는 MySQL 에서 TEXT(64KB)라
긴 공고문이 잘리므로 `src.app.core.db.LongText` 를 씁니다.

시각 컬럼은 앱 공통 규약대로 UTC naive 입니다.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    CHAR,
    BigInteger,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from src.app.core.db import Base, LongText, PKBigInteger
from src.app.core.timeutil import utcnow

# 외래키 제약명 상수. MySQL 은 제약명을 요구하므로 명시합니다.
FK_BID_ATTACHMENT_TEXT_FILE = "fk_bid_attachment_texts_file_id"
FK_BID_RISK_FINDING_FILE = "fk_bid_risk_findings_file_id"

# 첨부 수집 상태.
ATTACHMENT_STATUS_PENDING = "pending"
ATTACHMENT_STATUS_STORED = "stored"
ATTACHMENT_STATUS_FAILED = "failed"

# 텍스트 추출기.
EXTRACTOR_PDFPLUMBER = "pdfplumber"
EXTRACTOR_OCR = "ocr"
EXTRACTOR_HWPX = "hwpx"
EXTRACTOR_HWP = "hwp"

# 독소조항 판정 등급. 설계서의 높음·주의·정상에 대응합니다.
RISK_LEVEL_HIGH = "high"
RISK_LEVEL_CAUTION = "caution"
RISK_LEVEL_NORMAL = "normal"

# 판정 방식.
RISK_METHOD_RULE = "rule"
RISK_METHOD_LLM_CANDIDATE = "llm_candidate"

COLLATION_ARGS = {"mysql_charset": "utf8mb4", "mysql_collate": "utf8mb4_unicode_ci"}


class BidAttachmentFile(Base):
    """공고 첨부 파일 1건의 수집 상태."""

    __tablename__ = "bid_attachment_files"
    __table_args__ = (
        UniqueConstraint(
            "bid_ntce_no",
            "bid_ntce_ord",
            "seq",
            name="uq_bid_attachment_files_notice_seq",
        ),
        COLLATION_ARGS,
    )

    id: Mapped[int] = mapped_column(PKBigInteger, primary_key=True, autoincrement=True)
    bid_ntce_no: Mapped[str] = mapped_column(String(40), nullable=False, comment="공고번호")
    bid_ntce_ord: Mapped[str] = mapped_column(String(10), nullable=False, comment="공고차수")
    seq: Mapped[int] = mapped_column(Integer, nullable=False, comment="첨부 순번(1~10)")
    file_name: Mapped[str] = mapped_column(String(255), nullable=False, comment="원본 파일명")
    ext: Mapped[str] = mapped_column(String(20), nullable=False, comment="확장자")
    size: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="파일 크기(바이트)")
    sha256: Mapped[str] = mapped_column(
        CHAR(64), nullable=False, comment="파일 SHA-256(16진 문자열)"
    )
    status: Mapped[str] = mapped_column(String(20), nullable=False, comment="pending|stored|failed")
    stored_path: Mapped[str | None] = mapped_column(
        String(500), nullable=True, comment="저장 경로(data/attachments 아래)"
    )
    fetched_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True, comment="내려받기 완료 시각(UTC naive)"
    )
    error: Mapped[str | None] = mapped_column(String(500), nullable=True, comment="실패 사유")


class BidAttachmentText(Base):
    """첨부 파일에서 추출한 쪽·문단 단위 텍스트."""

    __tablename__ = "bid_attachment_texts"
    __table_args__ = (COLLATION_ARGS,)

    id: Mapped[int] = mapped_column(PKBigInteger, primary_key=True, autoincrement=True)
    file_id: Mapped[int] = mapped_column(
        PKBigInteger,
        ForeignKey(
            "bid_attachment_files.id",
            name=FK_BID_ATTACHMENT_TEXT_FILE,
            ondelete="CASCADE",
        ),
        nullable=False,
    )
    page_or_para: Mapped[int | None] = mapped_column(
        Integer, nullable=True, comment="PDF 쪽 번호 또는 HWP·HWPX 문단 번호"
    )
    text: Mapped[str] = mapped_column(LongText, nullable=False, comment="추출한 원문")
    extractor: Mapped[str] = mapped_column(
        String(20), nullable=False, comment="pdfplumber|ocr|hwpx|hwp"
    )
    extracted_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utcnow, comment="추출 시각(UTC naive)"
    )


class BidRiskFinding(Base):
    """공고 독소조항 스캔 결과 1건."""

    __tablename__ = "bid_risk_findings"
    __table_args__ = (
        Index("ix_bid_risk_findings_notice", "bid_ntce_no", "bid_ntce_ord"),
        COLLATION_ARGS,
    )

    id: Mapped[int] = mapped_column(PKBigInteger, primary_key=True, autoincrement=True)
    bid_ntce_no: Mapped[str] = mapped_column(String(40), nullable=False, comment="공고번호")
    bid_ntce_ord: Mapped[str] = mapped_column(String(10), nullable=False, comment="공고차수")
    clause: Mapped[str] = mapped_column(
        String(100), nullable=False, comment="조항 종류(지체상금률 등)"
    )
    value: Mapped[str] = mapped_column(String(100), nullable=False, comment="추출한 값")
    unit: Mapped[str | None] = mapped_column(String(20), nullable=True, comment="값 단위")
    baseline: Mapped[str | None] = mapped_column(
        String(200), nullable=True, comment="비교 기준과 출처"
    )
    level: Mapped[str] = mapped_column(String(20), nullable=False, comment="high|caution|normal")
    file_id: Mapped[int | None] = mapped_column(
        PKBigInteger,
        ForeignKey(
            "bid_attachment_files.id",
            name=FK_BID_RISK_FINDING_FILE,
            ondelete="SET NULL",
        ),
        nullable=True,
        comment="근거 첨부 파일",
    )
    location: Mapped[str | None] = mapped_column(
        String(100), nullable=True, comment="원문 위치(p.12, 문단 3)"
    )
    quote: Mapped[str | None] = mapped_column(Text, nullable=True, comment="원문 인용 1문장")
    method: Mapped[str] = mapped_column(String(20), nullable=False, comment="rule|llm_candidate")
    rule_version: Mapped[str] = mapped_column(String(20), nullable=False, comment="규칙 사전 버전")
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow)
