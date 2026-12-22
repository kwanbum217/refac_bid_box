"""
src/app/schemas/bids.py

입찰 도메인 응답 스키마. 원본 템플릿 컨텍스트가 사용하던 표시용 필드
(category_label, display_*, prediction_reference_amount)를 응답 계약에 포함합니다.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class BidAnnouncementBase(BaseModel):
    bid_ntce_no: str = Field(..., description="입찰공고번호")
    bid_ntce_ord: str = Field("000", description="입찰공고차수")
    bid_ntce_nm: str | None = Field(None, description="입찰공고명")
    dminstt_nm: str | None = Field(None, description="수요기관명")
    ntce_instt_nm: str | None = Field(None, description="공고기관명")
    category: str = Field("Thng", description="업무구분 (Thng/Servc/Cnstwk/Frgcpt)")
    base_amount: int | None = Field(None, description="기초금액(사업예산)")
    presmpt_prce: int | None = Field(None, description="원본 참고금액")


class BidAnnouncementCreate(BidAnnouncementBase):
    pass


class BidAnnouncementResponse(BidAnnouncementBase):
    id: int
    bid_ntce_dt: datetime | None = None
    bid_clse_dt: datetime | None = None
    openg_dt: datetime | None = None
    ntce_kind_nm: str | None = None
    bid_methd_nm: str | None = None
    cntrct_mthd_nm: str | None = None
    collected_at: datetime | None = None
    category_label: str = Field("", description="업무구분 한글 라벨")
    resolved_base_amount: int | None = Field(None, description="raw_data 기준 확정 기초금액")
    display_base_amount: int | None = Field(
        None, description="화면 표시 기준 금액(공개 기초금액 우선)"
    )
    has_base_amount: bool = Field(False, description="기준 금액 확정 가능 여부")
    base_amount_source: str | None = Field(
        None, description="기준 금액 출처 (public_basis/budget/estimated_price)"
    )
    base_amount_is_public: bool = Field(False, description="나라장터 공개 기초금액이 있는지")
    base_amount_field_label: str = Field("", description="화면에서 쓸 기준 금액 칸 이름")
    base_amount_is_unit_price: bool = Field(
        False, description="공개 기초금액이 비교 금액의 50% 미만인 1단위 단가 기준인지"
    )
    base_amount_comparison_amount: int | None = Field(
        None, description="단가 기준 판정에 비교한 예산금액 또는 추정가격 (원)"
    )
    base_amount_comparison_source: str | None = Field(
        None, description="비교 금액 출처 (budget/estimated_price)"
    )
    base_amount_unit_price_notice: str | None = Field(
        None, description="1단위 단가 기준이며 총사업비가 아님을 알리는 안내"
    )
    prediction_reference_amount: int | None = Field(None, description="예측 기준 금액")

    model_config = ConfigDict(from_attributes=True)


class BidResultResponse(BaseModel):
    id: int
    bid_ntce_no: str
    bid_ntce_ord: str = "00"
    bid_ntce_nm: str | None = None
    bidwinnr_nm: str | None = None
    sucsf_bid_amt: int | None = None
    sucsf_bid_rate: float | None = None
    rl_openg_dt: datetime | None = None
    dminstt_nm: str | None = None
    category: str = "Thng"
    collected_at: datetime | None = None
    category_label: str = Field("", description="업무구분 한글 라벨")
    display_bid_ntce_nm: str = Field("", description="정제된 공고명")
    display_dminstt_nm: str = Field("", description="정제된 수요기관명")
    display_bidwinnr_nm: str = Field("", description="정제된 낙찰업체명")
    has_corrupted_display_text: bool = Field(False, description="원문 인코딩 손상 여부")
    display_winning_rate: float | None = Field(None, description="기초금액 기준 재계산 낙찰률")
    institution_match_label: str = Field(
        "", description="과거 사례 기관 일치 표지 (같은 기관/유사 기관)"
    )

    model_config = ConfigDict(from_attributes=True)


class PageMeta(BaseModel):
    number: int
    per_page: int
    has_next: bool
    has_previous: bool
    previous_page_number: int
    next_page_number: int
    start_index: int
    end_index: int


class RegionGroupItem(BaseModel):
    code: str
    label: str


class RegionGroup(BaseModel):
    label: str
    items: list[RegionGroupItem]


class BidListResponse(BaseModel):
    """GET /api/v1/bids 응답 계약.

    SSR 화면보다 좁은 응답이며 기관 지역, 참가 지역, 계약 체계, 낙찰 방식,
    후속 공고, 제한 사항은 포함하지 않습니다(2026-11-13 결정).
    """

    bids: list[BidAnnouncementResponse]
    page_obj: PageMeta
    is_paginated: bool
    q: str = ""
    cat: str = ""
    sort: str = "notice"
    region: str = ""
    region_groups: list[RegionGroup] = Field(default_factory=list)


class BidResultListResponse(BaseModel):
    results: list[BidResultResponse]
    page_obj: PageMeta
    is_paginated: bool
    q: str = ""
    cat: str = ""
    sort: str = "opening"
    region: str = ""
    region_groups: list[RegionGroup] = Field(default_factory=list)


class BidDetailResponse(BaseModel):
    """GET /api/v1/bids/{pk} 응답 계약.

    SSR 화면보다 좁은 응답이며 기관 지역, 참가 지역, 계약 체계, 낙찰 방식,
    후속 공고, 제한 사항은 포함하지 않습니다(2026-11-13 결정).
    """

    bid: BidAnnouncementResponse
    similar_bids: list[BidAnnouncementResponse] = Field(default_factory=list)
    past_results: list[BidResultResponse] = Field(default_factory=list)
    default_prediction_model: str


class BidResultDetailResponse(BaseModel):
    result: BidResultResponse
    related_results: list[BidResultResponse] = Field(default_factory=list)
    raw_json: dict[str, Any] | None = None


class HomeCategorySection(BaseModel):
    code: str
    label: str
    entries: list[BidAnnouncementResponse] = Field(default_factory=list)


class HomeContextResponse(BaseModel):
    recent_bids: list[BidAnnouncementResponse] = Field(default_factory=list)
    recent_results: list[BidResultResponse] = Field(default_factory=list)
    recent_bid_sections: list[HomeCategorySection] = Field(default_factory=list)
    announcement_total: int = Field(
        0,
        description=(
            "수집 행 수(bid_announcements 전체 행, 같은 공고의 차수별 행과 취소공고 포함). "
            "서로 다른 공고 수가 아닙니다."
        ),
    )
    result_total: int = 0
    latest_result_rate: float | None = None
    latest_collected_at: datetime | None = None


class CompareStatsMonthlyPoint(BaseModel):
    month: str = Field(..., description="귀속 월 (YYYY-MM)")
    count: int = Field(..., description="해당 월 건수")


class CompareStatsAgencyItem(BaseModel):
    name: str | None = Field(None, description="수요기관명")
    total_base_amount: int = Field(..., description="최근 1년 기초금액 합계")
    total_prce: int = Field(..., description="기초금액 합계 (레거시 별칭)")
    count: int = Field(..., description="최근 1년 공고 건수")


class CompareStatsResponse(BaseModel):
    """GET /api/v1/bids/compare-stats 응답 계약.

    announce_count, result_count, matched_count 는 기존 의미를 그대로 둡니다.
    announce_count_1y 와 matched_count_1y 는 매칭률의 분자·분모로, 둘 다
    bid_ntce_dt 가 최근 365일인 공고를 기준으로 셉니다.
    """

    announce_count: int = Field(..., description="전체 기간 입찰공고 건수")
    announce_total_base_amount: int = Field(..., description="전체 기간 기초금액 합계")
    announce_total_prce: int = Field(..., description="전체 기간 기초금액 합계 (레거시 별칭)")
    result_count: int = Field(..., description="전체 기간 낙찰 건수")
    result_total_amt: int = Field(..., description="전체 기간 낙찰금액 합계")
    matched_count: int = Field(..., description="최근 1년 개찰 결과가 있는 매칭 공고 수")
    announce_count_1y: int = Field(0, description="최근 1년 공고 수 (매칭률 분모)")
    matched_count_1y: int = Field(
        0, description="최근 1년 공고 중 결과가 있는 공고 수 (매칭률 분자)"
    )
    announce_by_month: list[CompareStatsMonthlyPoint] = Field(default_factory=list)
    result_by_month: list[CompareStatsMonthlyPoint] = Field(default_factory=list)
    agency_announce_top10: list[CompareStatsAgencyItem] = Field(default_factory=list)
    pending: bool = Field(False, description="스냅숏이 준비되지 않아 집계 중인지 여부 (값은 0)")
    stale: bool = Field(False, description="직전 정상 집계를 대신 보여 주는지 여부")
