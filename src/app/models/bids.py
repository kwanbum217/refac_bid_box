"""
src/app/models/bids.py

입찰 도메인 ORM (원본 apps/bids/models.py 1:1 이식).
테이블명, 컬럼명, 타입, 인덱스, 유니크 제약을 원본 그대로 보존합니다.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import datetime
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    DateTime,
    Index,
    Integer,
    Numeric,
    String,
    UniqueConstraint,
    tuple_,
)
from sqlalchemy.orm import Mapped, Session, mapped_column

from src.app.core.db import Base, PKBigInteger
from src.app.core.timeutil import utcnow

CATEGORY_LABELS = {
    "Thng": "물품",
    "Cnstwk": "건설",
    "Servc": "용역",
    "Frgcpt": "외자",
}
CORRUPTED_TEXT_FALLBACKS = {
    "title": "낙찰 결과 원문 인코딩 확인 필요",
    "agency": "기관 정보 확인 필요",
    "winner": "업체 정보 확인 필요",
}
SUSPICIOUS_TEXT_PATTERN = re.compile(r"[�À-ɏͰ-Ͽ]")
HANGUL_SYLLABLE_PATTERN = re.compile(r"[가-힣]")

BUSINESS_BUDGET_RAW_KEYS = (
    "asignBdgtAmt",
    "bdgtAmt",
)

DATASET_ANNOUNCEMENT = "announcement"
DATASET_RESULT = "result"
DATASET_LABELS = {
    DATASET_ANNOUNCEMENT: "입찰공고",
    DATASET_RESULT: "낙찰결과",
}


def _coerce_amount(value: Any) -> int | None:
    if value in (None, ""):
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        if value < 0:
            return None
        return value

    # Decimal 로 파싱을 통일하여 2^53 초과 자릿수 손실이나 지수 표기 왜곡을 방지합니다.
    try:
        text = str(value).replace(",", "").strip()
        if not text:
            return None
        dec = Decimal(text)
    except (InvalidOperation, ValueError, TypeError):
        return None

    # NaN, Infinity, 음수는 공고 금액으로 유효하지 않으므로 명시적으로 제외합니다.
    if dec.is_nan() or dec.is_infinite() or dec < Decimal(0):
        return None

    # 소수점 표기는 Decimal 로 읽은 뒤 정수부를 취합니다.
    # 기존 불일치 107건이 소수점 절단(내림)으로 저장되어 있으므로,
    # 과거 적재 데이터와의 정합성 및 일관성을 위해 내림(ROUND_DOWN) 규칙을 적용합니다.
    try:
        truncated = dec.to_integral_value(rounding=ROUND_DOWN)
        return int(truncated)
    except (InvalidOperation, ValueError):
        return None


def _coerce_decimal(value: Any) -> Decimal | None:
    if value in (None, ""):
        return None
    try:
        return Decimal(str(value).replace(",", "").strip())
    except (InvalidOperation, ValueError):
        return None


def _format_rate(value: Any) -> Decimal | None:
    numeric = _coerce_decimal(value)
    if numeric is None:
        return None
    return numeric.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)


def normalize_bid_ntce_ord(value: Any) -> str:
    """차수를 3자리로 맞춥니다.

    공고 API 는 3자리(`000`), 낙찰 API 는 2자리(`00`) 로 같은 차수를 내려줍니다.
    정규화 없이 두 테이블을 문자열로 이으면 거의 모든 행이 어긋납니다.
    SQL 조인 쪽 대응은 `src/ml/dataset.py` 의 `_normalized_ord` 입니다.
    """
    text = str(value or "").strip()
    return text.zfill(3)[-3:] if text else "000"


def extract_business_budget(raw_data: Any, fallback: Any = None) -> Any:
    """기초금액은 예산금액/배정예산금액만 사용한다."""
    if isinstance(raw_data, dict):
        for key in BUSINESS_BUDGET_RAW_KEYS:
            amount = _coerce_amount(raw_data.get(key))
            if amount is not None:
                return amount
    return fallback


def _is_heavily_corrupted_text(value: Any) -> bool:
    if not value:
        return False
    text = str(value)
    compact_length = len("".join(text.split()))
    if compact_length == 0:
        return False

    replacement_count = text.count("�")
    suspicious_count = len(SUSPICIOUS_TEXT_PATTERN.findall(text))
    hangul_count = len(HANGUL_SYLLABLE_PATTERN.findall(text))
    return (
        replacement_count >= 2
        or suspicious_count >= 4
        or suspicious_count / compact_length > 0.12
        or (replacement_count >= 1 and hangul_count == 0)
    )


def is_corrupted_display_text(value: Any) -> bool:
    """표시하기 어려울 만큼 인코딩이 깨진 값인지 판정합니다.

    parquet 복구분 1,244,778행(`bid_results` 의 41%)이 원본 바이트를 U+FFFD 로
    잃은 상태이고 `raw_data` 도 비어 있어 복구가 불가능합니다. 집계·순위에서
    걸러내는 용도로 쓰며, 판정 기준은 화면 표시용 `clean_display_text` 와 같습니다.
    """
    return _is_heavily_corrupted_text(value)


def clean_display_text(value: Any, fallback: str = "") -> str:
    if value in (None, ""):
        return fallback
    text = re.sub(r"\s+", " ", str(value)).strip()
    if _is_heavily_corrupted_text(text):
        return fallback
    return text.replace("�", "·")


class BidResult(Base):
    """조달청 낙찰 결과 테이블"""

    __tablename__ = "bid_results"
    __table_args__ = (
        # 이름이 긴 것은 원본 Django unique_together 가 만든 실제 인덱스명이기 때문입니다.
        UniqueConstraint(
            "bid_ntce_no",
            "bid_ntce_ord",
            "category",
            name="bid_results_bid_ntce_no_bid_ntce_ord_category_94d04c58_uniq",
        ),
        Index("ix_bid_results_bidwinnr_nm", "bidwinnr_nm"),
        Index("ix_bid_results_dt_cat", "rl_openg_dt", "category"),
        Index("ix_bid_results_amt_id", "sucsf_bid_amt", "id"),
        Index("ix_bid_results_rate_id", "sucsf_bid_rate", "id"),
        Index("bid_results_dminstt_nm_1b809760", "dminstt_nm"),
        Index("bid_results_category_981358ae", "category"),
        Index("bid_results_collected_at_25a564b9", "collected_at"),
        Index("bid_results_rl_openg_dt_00b70e7a", "rl_openg_dt"),
        # 챗봇 통계 질의(업무구분 + 기간별 건수/평균낙찰률/합계금액) 전용 커버링
        # 인덱스입니다. 집계 컬럼까지 넣어야 테이블을 읽지 않습니다. 앞의
        # category 단일 인덱스만으로는 옵티마이저가 340만 행 풀스캔을 택합니다.
        Index(
            "ix_bid_results_cat_dt_stats",
            "category",
            "rl_openg_dt",
            "sucsf_bid_rate",
            "sucsf_bid_amt",
        ),
        # RAG 정형 검색의 기관명 조건 금액 집계와 낙찰업체 집계가 본문을 읽지 않게 합니다
        # (migrations/versions/c38ebe417cf3).
        Index(
            "ix_bid_results_inst_cat_stats",
            "dminstt_nm",
            "category",
            "bidwinnr_nm",
            "sucsf_bid_rate",
            "sucsf_bid_amt",
        ),
        # 공고 상세의 기관 과거 낙찰 5건 조회(기관 등치 + 개찰일시 정렬)가 기관 전체 행을
        # 읽고 filesort 하지 않게 합니다 (migrations/versions/e4f5a6b7c8d9).
        Index("ix_bid_results_inst_dt", "dminstt_nm", "rl_openg_dt"),
        # predict-price 첫 요청의 재발주 이력 조회가 본문을 읽지 않게 합니다
        # (migrations/versions/a6b7c8d9e0f1). 등치 두 열 뒤에 정렬 키를 두어
        # filesort 를 없애고, SELECT 하는 공고명·낙찰률·개찰일시까지 담아 커버링합니다.
        Index(
            "ix_bid_results_repeat_hist",
            "dminstt_nm",
            "category",
            "rl_openg_dt",
            "sucsf_bid_rate",
            "bid_ntce_nm",
        ),
    )

    id: Mapped[int] = mapped_column(PKBigInteger, primary_key=True, autoincrement=True)
    bid_ntce_nm: Mapped[str | None] = mapped_column(
        String(500), nullable=True, comment="입찰공고명"
    )
    bid_ntce_no: Mapped[str] = mapped_column(String(50), nullable=False, comment="입찰공고번호")
    bid_ntce_ord: Mapped[str] = mapped_column(
        String(10), nullable=False, default="00", comment="입찰공고차수"
    )
    bidwinnr_nm: Mapped[str | None] = mapped_column(
        String(200), nullable=True, comment="낙찰업체명"
    )
    sucsf_bid_amt: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="낙찰금액")
    sucsf_bid_rate: Mapped[Decimal | None] = mapped_column(
        Numeric(10, 4), nullable=True, comment="낙찰률"
    )
    rl_openg_dt: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True, comment="개찰일시"
    )
    dminstt_nm: Mapped[str | None] = mapped_column(String(200), nullable=True, comment="수요기관명")
    category: Mapped[str] = mapped_column(
        String(10), nullable=False, default="Thng", comment="업무구분(Thng/Cnstwk/Servc/Frgcpt)"
    )
    raw_data: Mapped[dict[str, Any] | None] = mapped_column(
        JSON, nullable=True, comment="전체 원본 데이터"
    )
    collected_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utcnow, comment="수집일시"
    )

    def __str__(self) -> str:
        return f"[{self.category}] {self.bid_ntce_no} - {self.bidwinnr_nm}"

    @property
    def category_label(self) -> str:
        return CATEGORY_LABELS.get(self.category, self.category)

    @property
    def display_bid_ntce_nm(self) -> str:
        return clean_display_text(self.bid_ntce_nm, CORRUPTED_TEXT_FALLBACKS["title"])

    @property
    def display_dminstt_nm(self) -> str:
        return clean_display_text(self.dminstt_nm, CORRUPTED_TEXT_FALLBACKS["agency"])

    @property
    def display_bidwinnr_nm(self) -> str:
        return clean_display_text(self.bidwinnr_nm, CORRUPTED_TEXT_FALLBACKS["winner"])

    @property
    def has_corrupted_display_text(self) -> bool:
        return any(
            _is_heavily_corrupted_text(value)
            for value in (self.bid_ntce_nm, self.dminstt_nm, self.bidwinnr_nm)
        )

    def matching_announcement(self, db) -> BidAnnouncement | None:
        """동일 공고번호/카테고리 공고를 차수 정규화까지 고려해 탐색합니다."""
        if hasattr(self, "_matching_announcement_cache"):
            # 첫 호출 뒤 인스턴스에 채워지는 동적 캐시입니다. 클래스 주석을
            # 달면 ORM 매퍼가 오류를 내므로 여기서만 추론 한계를 무시합니다.
            return self._matching_announcement_cache  # type: ignore[has-type]

        query = db.query(BidAnnouncement).filter(
            BidAnnouncement.bid_ntce_no == self.bid_ntce_no,
            BidAnnouncement.category == self.category,
        )
        announcement = query.filter(BidAnnouncement.bid_ntce_ord == self.bid_ntce_ord).first()
        if announcement is None:
            normalized_ord = (self.bid_ntce_ord or "").lstrip("0") or "0"
            for candidate in query.limit(10).all():
                candidate_ord = (candidate.bid_ntce_ord or "").lstrip("0") or "0"
                if candidate_ord == normalized_ord:
                    announcement = candidate
                    break

        if announcement is not None:
            from src.app.services.basis_amounts import resolve_base_amount

            resolve_base_amount(db, announcement)

        self._matching_announcement_cache = announcement
        return announcement

    def reference_basis_winning_rate(self, db) -> Decimal | None:
        announcement = self.matching_announcement(db)
        reference_amount = announcement.prediction_reference_amount if announcement else None
        awarded_amount = _coerce_decimal(self.sucsf_bid_amt)
        reference_value = _coerce_decimal(reference_amount)
        if awarded_amount is None or reference_value in (None, Decimal("0")):
            return _format_rate(self.sucsf_bid_rate)
        return _format_rate((awarded_amount / reference_value) * Decimal("100"))

    def display_winning_rate(self, db) -> Decimal | None:
        return self.reference_basis_winning_rate(db) or _format_rate(self.sucsf_bid_rate)

    @classmethod
    def preload_matching_announcements(cls, db: Session, results: Sequence[BidResult]) -> None:
        """낙찰 목록의 매칭 공고를 일괄(IN 절)로 조회하여 _matching_announcement_cache 에 미리 채웁니다."""
        preload_matching_announcements(db, results)


class BidAnnouncement(Base):
    """조달청 입찰공고 테이블"""

    __tablename__ = "bid_announcements"
    __table_args__ = (
        # 이름이 긴 것은 원본 Django unique_together 가 만든 실제 인덱스명이기 때문입니다.
        UniqueConstraint(
            "bid_ntce_no",
            "bid_ntce_ord",
            "category",
            name="bid_announcements_bid_ntce_no_bid_ntce_ord_5d538568_uniq",
        ),
        Index("ix_bid_ann_dt_cat", "bid_ntce_dt", "category"),
        Index("bid_announcements_dminstt_nm_952da702", "dminstt_nm"),
        Index("bid_announcements_bid_ntce_dt_c42f1afb", "bid_ntce_dt"),
        Index("bid_announcements_category_02e9e006", "category"),
        Index("ix_bid_ann_collected", "collected_at"),
        # 홈 화면의 카테고리별 최신 공고 표본 조회 전용 복합 인덱스입니다.
        # category 등치 조건과 collected_at 기간 조건을 선두에서 줄여
        # 대량 행 filesort 및 반복적인 범위 스캔을 방지합니다.
        Index(
            "ix_bid_ann_category_collected_dt",
            "category",
            "collected_at",
            "bid_ntce_dt",
            "id",
        ),
        # 카테고리 공통 최근 공고 조회에서 수집일 범위와 정렬을 함께 사용합니다.
        Index("ix_bid_ann_collected_dt", "collected_at", "bid_ntce_dt", "id"),
        # RAG 정형 검색의 기관명 조건 COUNT 와 기관별·공고명별 집계가 본문을 읽지 않게 합니다
        # (migrations/versions/afc72b545c6a).
        Index("ix_bid_ann_inst_cat_ntce", "dminstt_nm", "category", "bid_ntce_nm"),
        # 공고 상세의 유사 공고 5건을 기관·분야 등치 조건 뒤 최신 공고일시 내림차순으로
        # 정렬 비용 없이 읽게 합니다 (migrations/versions/f5a6b7c8d9e0).
        Index("ix_bid_ann_inst_cat_dt", "dminstt_nm", "category", "bid_ntce_dt"),
    )

    id: Mapped[int] = mapped_column(PKBigInteger, primary_key=True, autoincrement=True)
    bid_ntce_nm: Mapped[str | None] = mapped_column(
        String(500), nullable=True, comment="입찰공고명"
    )
    bid_ntce_no: Mapped[str] = mapped_column(String(50), nullable=False, comment="입찰공고번호")
    bid_ntce_ord: Mapped[str] = mapped_column(
        String(10), nullable=False, default="000", comment="입찰공고차수"
    )
    ntce_instt_nm: Mapped[str | None] = mapped_column(
        String(200), nullable=True, comment="공고기관명"
    )
    dminstt_nm: Mapped[str | None] = mapped_column(String(200), nullable=True, comment="수요기관명")
    base_amount: Mapped[int | None] = mapped_column(
        BigInteger, nullable=True, comment="기초금액(사업예산)"
    )
    presmpt_prce: Mapped[int | None] = mapped_column(
        BigInteger, nullable=True, comment="원본 참고금액"
    )
    bid_ntce_dt: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True, comment="입찰공고일시"
    )
    bid_clse_dt: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True, comment="입찰마감일시"
    )
    openg_dt: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, comment="개찰일시")
    ntce_kind_nm: Mapped[str | None] = mapped_column(
        String(100), nullable=True, comment="공고종류명"
    )
    bid_methd_nm: Mapped[str | None] = mapped_column(
        String(100), nullable=True, comment="입찰방식명"
    )
    cntrct_mthd_nm: Mapped[str | None] = mapped_column(
        String(100), nullable=True, comment="계약방법명"
    )
    category: Mapped[str] = mapped_column(
        String(10), nullable=False, default="Thng", comment="업무구분(Thng/Cnstwk/Servc/Frgcpt)"
    )
    raw_data: Mapped[dict[str, Any] | None] = mapped_column(
        JSON, nullable=True, comment="전체 원본 데이터"
    )
    collected_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utcnow, comment="수집일시"
    )

    def __str__(self) -> str:
        return f"[{self.category}] {self.bid_ntce_no} - {self.bid_ntce_nm}"

    @property
    def category_label(self) -> str:
        return CATEGORY_LABELS.get(self.category, self.category)

    @property
    def resolved_base_amount(self) -> int | None:
        raw_amount = extract_business_budget(self.raw_data)
        if raw_amount is not None:
            return raw_amount
        if self.raw_data is None:
            return self.base_amount
        return None

    @property
    def _base_amount_resolution(self):
        resolution = getattr(self, "_base_amount_resolution_cache", None)
        return resolution if resolution is not None and hasattr(resolution, "amount") else None

    @property
    def display_base_amount(self) -> int | None:
        resolution = self._base_amount_resolution
        if resolution is not None and resolution.is_public_basis:
            return resolution.amount
        return self.resolved_base_amount

    @property
    def has_base_amount(self) -> bool:
        return self.display_base_amount is not None

    @property
    def base_amount_source(self) -> str | None:
        resolution = self._base_amount_resolution
        if resolution is not None:
            return resolution.source
        if self.resolved_base_amount is not None:
            return "budget"
        if self.presmpt_prce is not None:
            return "estimated_price"
        return None

    @property
    def base_amount_is_public(self) -> bool:
        return self.base_amount_source == "public_basis"

    @property
    def base_amount_field_label(self) -> str:
        resolution = self._base_amount_resolution
        if resolution is not None:
            return resolution.field_label
        return {
            "budget": "예산금액",
            "estimated_price": "추정가격",
        }.get(self.base_amount_source or "", "")

    @property
    def base_amount_is_unit_price(self) -> bool:
        resolution = self._base_amount_resolution
        return bool(resolution is not None and getattr(resolution, "is_unit_price", False))

    @property
    def base_amount_comparison_amount(self) -> int | None:
        resolution = self._base_amount_resolution
        return getattr(resolution, "comparison_amount", None) if resolution is not None else None

    @property
    def base_amount_comparison_source(self) -> str | None:
        resolution = self._base_amount_resolution
        return getattr(resolution, "comparison_source", None) if resolution is not None else None

    @property
    def base_amount_comparison_label(self) -> str:
        resolution = self._base_amount_resolution
        return getattr(resolution, "comparison_label", "") if resolution is not None else ""

    @property
    def base_amount_unit_price_notice(self) -> str | None:
        resolution = self._base_amount_resolution
        return getattr(resolution, "unit_price_notice", None) if resolution is not None else None

    @property
    def prediction_reference_amount(self) -> int | None:
        resolution = self._base_amount_resolution
        if resolution is not None:
            return resolution.amount
        resolved = self.resolved_base_amount
        return resolved if resolved is not None else self.presmpt_prce


def preload_matching_announcements(db: Session, results: Sequence[BidResult]) -> None:
    """낙찰 목록의 매칭 공고를 일괄(IN 절)로 조회하여 N+1 쿼리를 방지합니다.

    각 BidResult 인스턴스의 `_matching_announcement_cache` 속성에 결과를 캐싱하여,
    이후 display_winning_rate -> reference_basis_winning_rate -> matching_announcement
    호출 시 추가 SQL 질의가 발생하지 않도록 합니다.

    1차로 (bid_ntce_no, category) 조건으로 공고 후보군을 일괄 조회한 뒤,
    2차로 차수(bid_ntce_ord) 완전 일치 -> 선행 0을 제거한 정규화 차수 일치 순으로 매칭합니다.
    """
    unloaded = [
        row
        for row in results
        if row is not None and not hasattr(row, "_matching_announcement_cache")
    ]
    if not unloaded:
        return

    # 공고번호나 카테고리가 없는 행은 매칭 불가로 즉시 캐시 처리
    for row in unloaded:
        if not row.bid_ntce_no or not row.category:
            row._matching_announcement_cache = None

    pairs = {
        (row.bid_ntce_no, row.category) for row in unloaded if row.bid_ntce_no and row.category
    }
    if not pairs:
        return

    pair_list = list(pairs)
    announcements: list[BidAnnouncement] = []
    chunk_size = 500
    for idx in range(0, len(pair_list), chunk_size):
        chunk = pair_list[idx : idx + chunk_size]
        announcements.extend(
            db.query(BidAnnouncement)
            .filter(tuple_(BidAnnouncement.bid_ntce_no, BidAnnouncement.category).in_(chunk))
            .order_by(BidAnnouncement.bid_ntce_no, BidAnnouncement.bid_ntce_ord)
            .all()
        )

    if announcements:
        from src.app.services.basis_amounts import attach_base_amount_resolutions

        attach_base_amount_resolutions(db, announcements)

    candidates_by_pair: dict[tuple[str, str], list[BidAnnouncement]] = {}
    for ann in announcements:
        candidates_by_pair.setdefault((ann.bid_ntce_no, ann.category), []).append(ann)

    for row in unloaded:
        if hasattr(row, "_matching_announcement_cache"):
            continue
        candidates = candidates_by_pair.get((row.bid_ntce_no, row.category), [])
        matched: BidAnnouncement | None = None

        # 1차: 차수 완전 일치
        for candidate in candidates:
            if candidate.bid_ntce_ord == row.bid_ntce_ord:
                matched = candidate
                break

        # 2차: 차수 정규화(선행 0 제거) 일치 (최대 10개 후보)
        if matched is None:
            normalized_ord = (row.bid_ntce_ord or "").lstrip("0") or "0"
            for candidate in candidates[:10]:
                candidate_ord = (candidate.bid_ntce_ord or "").lstrip("0") or "0"
                if candidate_ord == normalized_ord:
                    matched = candidate
                    break

        row._matching_announcement_cache = matched


class BidDatasetSummary(Base):
    """대시보드용 전용 집계 스냅샷."""

    __tablename__ = "bid_dataset_summaries"
    __table_args__ = (Index("bid_dataset_summaries_rebuilt_at_8d77f9db", "rebuilt_at"),)

    # 조회 시점에 계산되는 신선도 표시입니다. 컬럼이 아니므로 저장되지 않습니다.
    # 애노테이션을 붙이지 않는 것이 의도입니다. Mapped 가 아닌 애노테이션은
    # 선언형 매핑이 컬럼으로 해석하려다 실패합니다. 기본값 False 를 클래스에 두어
    # 재집계 경로를 거치지 않은 인스턴스도 이 속성을 안전하게 읽을 수 있습니다.
    is_stale = False

    dataset: Mapped[str] = mapped_column(String(20), primary_key=True, comment="집계 대상")
    total_count: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, comment="전체 건수"
    )
    total_amount: Mapped[Decimal] = mapped_column(
        Numeric(30, 0), nullable=False, default=0, comment="전체 금액 합계"
    )
    avg_rate: Mapped[Decimal | None] = mapped_column(
        Numeric(10, 4), nullable=True, comment="평균 낙찰률"
    )
    source_latest_collected_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True, comment="원본 최신 수집 시각"
    )
    rebuilt_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
        default=utcnow,
        onupdate=utcnow,
        comment="집계 갱신 시각",
    )
    aggregation_version: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=1,
        comment="집계 알고리즘 버전",
    )

    def __str__(self) -> str:
        return f"{DATASET_LABELS.get(self.dataset, self.dataset)} 요약"


class BidRankingSnapshot(Base):
    """상위 N 집계 스냅샷.

    원본에는 없는 테이블입니다. `retrieve_structured_data` 가 매 질의마다
    300만 행에 GROUP BY 를 걸어 33초를 쓰던 문제를 해결하기 위해 추가했습니다.
    (docs/ops/latency_benchmark.md)

    `bid_dataset_summaries` 와 같은 사전 집계 방식이며, 필터가 category 뿐인
    질의만 대상으로 합니다. 날짜나 기관명이 걸린 질의는 조합이 무한하므로
    기존 실시간 집계 경로를 그대로 씁니다.
    """

    __tablename__ = "bid_ranking_snapshots"
    __table_args__ = (
        UniqueConstraint("dataset", "dimension", "category", "rank", name="uq_bid_ranking_slot"),
        Index("ix_bid_ranking_lookup", "dataset", "dimension", "category", "rank"),
    )

    id: Mapped[int] = mapped_column(PKBigInteger, primary_key=True, autoincrement=True)
    dataset: Mapped[str] = mapped_column(
        String(20), nullable=False, comment="집계 대상 (announcement/result)"
    )
    dimension: Mapped[str] = mapped_column(String(30), nullable=False, comment="집계 축 컬럼명")
    # 전체 집계는 빈 문자열로 둡니다. NULL 은 유니크 제약에서 중복을 허용해 못 씁니다.
    category: Mapped[str] = mapped_column(
        String(10), nullable=False, default="", comment="업무구분 (전체는 빈 문자열)"
    )
    rank: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="순위 (1부터)")
    label: Mapped[str | None] = mapped_column(String(500), nullable=True, comment="집계 축 값")
    metric_count: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0, comment="건수")
    rebuilt_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
        default=utcnow,
        onupdate=utcnow,
        comment="집계 갱신 시각",
    )

    def __str__(self) -> str:
        scope = self.category or "전체"
        return f"[{self.dataset}/{self.dimension}/{scope}] {self.rank}위 {self.label}"


class BidCompareStatsSnapshot(Base):
    """비교 통계 사전 집계 스냅샷.

    GET /api/v1/bids/compare-stats 의 두 무거운 집계(기관별 상위 10,
    매칭 건수)를 매 요청 실시간 계산 대신 하루 한 번 재집계해 둡니다.
    기존 테이블은 절대 건드리지 않으며 이 테이블만 새로 둡니다.
    조회는 스냅샷이 있고 2일 이내면 쓰고, 없거나 낡으면 실시간 폴백합니다.
    """

    __tablename__ = "bid_compare_stats_snapshots"

    snapshot_key: Mapped[str] = mapped_column(String(50), primary_key=True, comment="스냅샷 키")
    payload: Mapped[dict[str, Any] | list[Any]] = mapped_column(
        JSON, nullable=False, comment="사전 집계 결과 원문"
    )
    window_days: Mapped[int] = mapped_column(
        Integer, nullable=False, default=365, comment="집계 창(일)"
    )
    rebuilt_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
        default=utcnow,
        onupdate=utcnow,
        comment="집계 갱신 시각",
    )

    def __str__(self) -> str:
        return f"비교 통계 스냅샷 {self.snapshot_key}"


class InstitutionWinRateStat(Base):
    """기관별 낙찰률 이력 사전 집계.

    원본에는 없는 테이블입니다. `inst_hist_rate` 는 낙찰률 예측의 유일한 실질
    신호이지만(단독 R2 0.33), 추론 때마다 bid_results 를 COUNT + AVG 하면
    건당 150ms 가 걸립니다. 학습은 pandas 배치로 처리하고, 추론은 이 표를
    PK 조회합니다.

    학습과 같은 정의를 씁니다. "해당 기관의 기준 시점 이전 낙찰률 평균"이며,
    이 표는 그 정의의 현재 시점 값입니다. 정의가 갈리면 train/serve skew 가
    생겨 운영 성능이 무너집니다 (AGENTS.md 6항).

    야간 스케줄에서 갱신합니다.
    """

    __tablename__ = "institution_win_rate_stats"
    __table_args__ = (
        UniqueConstraint("institution_name", "category", name="uq_inst_win_rate_scope"),
    )

    id: Mapped[int] = mapped_column(PKBigInteger, primary_key=True, autoincrement=True)
    institution_name: Mapped[str] = mapped_column(String(200), nullable=False, comment="수요기관명")
    # 전체 집계는 빈 문자열로 둡니다. NULL 은 유니크 제약에서 중복을 허용해 못 씁니다.
    category: Mapped[str] = mapped_column(
        String(10), nullable=False, default="", comment="업무구분 (전체는 빈 문자열)"
    )
    sample_count: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, comment="집계에 쓴 낙찰 건수"
    )
    avg_rate: Mapped[Decimal] = mapped_column(
        Numeric(10, 4), nullable=False, comment="평균 낙찰률 (퍼센트)"
    )
    ewm_rate: Mapped[Decimal | None] = mapped_column(
        Numeric(10, 4),
        nullable=True,
        comment="지수감쇠 낙찰률 (퍼센트, 반감기 20건)",
    )
    rebuilt_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
        default=utcnow,
        onupdate=utcnow,
        comment="집계 갱신 시각",
    )

    def __str__(self) -> str:
        scope = self.category or "전체"
        return f"[{scope}] {self.institution_name} {self.avg_rate}% ({self.sample_count}건)"
