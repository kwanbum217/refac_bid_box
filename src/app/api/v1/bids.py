"""
src/app/api/v1/bids.py

입찰공고/낙찰결과 API (원본 apps/bids/urls.py 8개 라우트 1:1 대응).

| 원본 Django 라우트 | 본 API |
| --- | --- |
| `bids:bid_list` | `GET /api/v1/bids` |
| `bids:result_list` | `GET /api/v1/bids/results` |
| `bids:bid_detail` | `GET /api/v1/bids/{pk}` |
| `bids:result_detail` | `GET /api/v1/bids/results/{pk}` |
| `bids:api_stats` | `GET /api/v1/bids/stats` |
| `bids:api_compare_stats` | `GET /api/v1/bids/compare-stats` |
| `index` (홈 컨텍스트) | `GET /api/v1/bids/home` |

SSR 메인 화면은 한 화면 요약(`home_summary`)으로 바뀌었습니다. `/api/v1/bids/home`
은 외부 응답 계약(`HomeContextResponse`)을 유지해야 하므로 기존 최근 수집 문맥을
그대로 돌려줍니다.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Sequence
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from src.app.api.v1.accounts import get_current_user, require_current_user
from src.app.core.config import settings
from src.app.core.db import get_db
from src.app.core.security import enforce_anonymous_api_quota
from src.app.models.accounts import CustomUser
from src.app.models.bids import BidAnnouncement, BidResult, preload_matching_announcements
from src.app.schemas.bids import (
    BidDetailResponse,
    BidListResponse,
    BidResultDetailResponse,
    BidResultListResponse,
    CompareStatsResponse,
    HomeContextResponse,
)
from src.app.services import bid_queries
from src.app.services.basis_amounts import attach_base_amount_resolutions
from src.app.services.dashboard import get_compare_stats_data, get_dashboard_stats
from src.app.services.home_context import (
    DEFAULT_HOME_ANNOUNCEMENT_CATEGORIES,
    get_home_page_context,
)
from src.app.services.prediction_applicability import resolve_prediction_reference_amount
from src.app.services.search_index import SearchBackendUnavailable

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/bids", tags=["Bids"])


def _serialize_announcement(bid: BidAnnouncement) -> dict[str, Any]:
    return {
        "id": bid.id,
        "bid_ntce_no": bid.bid_ntce_no,
        "bid_ntce_ord": bid.bid_ntce_ord or "000",
        "bid_ntce_nm": bid.bid_ntce_nm,
        "dminstt_nm": bid.dminstt_nm,
        "ntce_instt_nm": bid.ntce_instt_nm,
        "category": bid.category,
        "base_amount": bid.base_amount,
        "presmpt_prce": bid.presmpt_prce,
        "bid_ntce_dt": bid.bid_ntce_dt,
        "bid_clse_dt": bid.bid_clse_dt,
        "openg_dt": bid.openg_dt,
        "ntce_kind_nm": bid.ntce_kind_nm,
        "bid_methd_nm": bid.bid_methd_nm,
        "cntrct_mthd_nm": bid.cntrct_mthd_nm,
        "collected_at": bid.collected_at,
        "category_label": bid.category_label,
        "resolved_base_amount": bid.resolved_base_amount,
        "display_base_amount": bid.display_base_amount,
        "has_base_amount": bid.has_base_amount,
        "base_amount_source": bid.base_amount_source,
        "base_amount_is_public": bid.base_amount_is_public,
        "base_amount_field_label": bid.base_amount_field_label,
        "prediction_reference_amount": resolve_prediction_reference_amount(bid),
        "base_amount_is_unit_price": bool(
            getattr(getattr(bid, "_base_amount_resolution_cache", None), "is_unit_price", False)
        ),
        "base_amount_comparison_amount": getattr(
            getattr(bid, "_base_amount_resolution_cache", None), "comparison_amount", None
        ),
        "base_amount_comparison_source": getattr(
            getattr(bid, "_base_amount_resolution_cache", None), "comparison_source", None
        ),
        "base_amount_unit_price_notice": getattr(
            getattr(bid, "_base_amount_resolution_cache", None), "unit_price_notice", None
        ),
    }


def _serialize_result(db: Session, result: BidResult) -> dict[str, Any]:
    winning_rate = result.display_winning_rate(db)
    return {
        "id": result.id,
        "bid_ntce_no": result.bid_ntce_no,
        "bid_ntce_ord": result.bid_ntce_ord or "00",
        "bid_ntce_nm": result.bid_ntce_nm,
        "bidwinnr_nm": result.bidwinnr_nm,
        "sucsf_bid_amt": result.sucsf_bid_amt,
        "sucsf_bid_rate": float(result.sucsf_bid_rate)
        if result.sucsf_bid_rate is not None
        else None,
        "rl_openg_dt": result.rl_openg_dt,
        "dminstt_nm": result.dminstt_nm,
        "category": result.category,
        "collected_at": result.collected_at,
        "category_label": result.category_label,
        "display_bid_ntce_nm": result.display_bid_ntce_nm,
        "display_dminstt_nm": result.display_dminstt_nm,
        "display_bidwinnr_nm": result.display_bidwinnr_nm,
        "has_corrupted_display_text": result.has_corrupted_display_text,
        "display_winning_rate": float(winning_rate) if winning_rate is not None else None,
        "institution_match_label": getattr(result, "institution_match_label", ""),
    }


def _serialize_results(db: Session, results: Sequence[BidResult]) -> list[dict[str, Any]]:
    if settings.READ_PATH_PRELOAD_ANNOUNCEMENTS:
        preload_matching_announcements(db, results)
    return [_serialize_result(db, row) for row in results]


@router.get("", response_model=BidListResponse, summary="입찰공고 목록")
def list_bids(
    request: Request,
    q: str = Query("", description="공고명/공고번호/수요기관명 검색어"),
    cat: str = Query("", description="업무구분 코드 (Thng/Servc/Cnstwk/Frgcpt)"),
    region: str = Query("", description="참가가능지역 코드"),
    sort: str = Query(
        bid_queries.DEFAULT_BID_LIST_SORT, description="정렬 키 (notice/deadline/amount/region)"
    ),
    page: int = Query(1, ge=1),
    lic: str = Query("", description="면허 업종 코드 (쉼표 구분, 미지정 시 업종 제한 없음)"),
    amount: str = Query(
        "",
        description="금액 구간 (under_100m/100m_500m/500m_1b/over_1b, 미지정 시 전체)",
    ),
    contract: str = Query(
        "",
        description="계약방법 (exclude_private/only_private, 미지정 시 전체)",
    ),
    db: Session = Depends(get_db),
    user: CustomUser | None = Depends(get_current_user),
):
    """입찰공고 목록을 반환합니다.

    REST 응답은 SSR 화면보다 좁습니다. 기관 지역, 참가 지역, 계약 체계,
    낙찰 방식, 후속 공고, 제한 사항은 포함하지 않습니다(2026-11-13 결정).
    """
    enforce_anonymous_api_quota(request, user)
    try:
        page_obj = bid_queries.list_announcements(
            db,
            q=q,
            cat=cat,
            region=region,
            sort=sort,
            page=page,
            lic=",".join(bid_queries.normalize_license_codes(lic)),
            amount=amount,
            contract=contract,
        )
    except SearchBackendUnavailable as exc:
        logger.exception("공고 목록 검색 백엔드 실패")
        raise HTTPException(
            status_code=503,
            detail="공고 검색 인덱스를 사용할 수 없습니다. 잠시 후 다시 시도해 주세요.",
        ) from exc
    return BidListResponse(
        bids=[_serialize_announcement(bid) for bid in page_obj.object_list],
        page_obj=page_obj.as_dict(),
        is_paginated=page_obj.has_previous or page_obj.has_next,
        q=q or "",
        cat=cat or "",
        sort=bid_queries.normalize_bid_sort(sort),
        region=bid_queries.normalize_region_code(region),
        region_groups=bid_queries.region_groups_payload(),
    )


@router.get("/results", response_model=BidResultListResponse, summary="낙찰결과 목록")
def list_bid_results(
    request: Request,
    q: str = Query("", description="공고명/공고번호/수요기관명/낙찰업체명 검색어"),
    cat: str = Query("", description="업무구분 코드"),
    region: str = Query("", description="지역 코드"),
    sort: str = Query(
        bid_queries.DEFAULT_RESULT_LIST_SORT, description="정렬 키 (opening/amount/rate)"
    ),
    page: int = Query(1, ge=1),
    db: Session = Depends(get_db),
    user: CustomUser | None = Depends(get_current_user),
):
    enforce_anonymous_api_quota(request, user)
    try:
        page_obj = bid_queries.list_results(db, q=q, cat=cat, region=region, sort=sort, page=page)
    except SearchBackendUnavailable as exc:
        logger.exception("낙찰 목록 검색 백엔드 실패")
        raise HTTPException(
            status_code=503,
            detail="낙찰 검색 인덱스를 사용할 수 없습니다. 잠시 후 다시 시도해 주세요.",
        ) from exc
    return BidResultListResponse(
        results=_serialize_results(db, page_obj.object_list),
        page_obj=page_obj.as_dict(),
        is_paginated=page_obj.has_previous or page_obj.has_next,
        q=q or "",
        cat=cat or "",
        sort=bid_queries.normalize_result_sort(sort),
        region=bid_queries.normalize_region_code(region),
        region_groups=bid_queries.region_groups_payload(),
    )


def _stats_error(message: str) -> JSONResponse:
    """원본 JsonResponse 오류 계약입니다.

    화면(compare.html)이 `data.message` 를 읽습니다. FastAPI 기본 `detail` 로
    돌려주면 사유가 표시되지 않고 fallback 문구만 뜹니다.
    """
    return JSONResponse(status_code=500, content={"status": "error", "message": message})


@router.get("/stats", summary="대시보드 통계")
def api_stats(
    request: Request,
    db: Session = Depends(get_db),
    user: CustomUser | None = Depends(get_current_user),
):
    enforce_anonymous_api_quota(request, user)
    try:
        return get_dashboard_stats(db)
    except Exception:
        logger.exception("대시보드 통계 API 처리 실패")
        return _stats_error("대시보드 통계 데이터를 불러오지 못했습니다.")


@router.get(
    "/compare-stats",
    response_model=CompareStatsResponse,
    summary="공고 대비 낙찰 비교 통계",
)
def api_compare_stats(
    request: Request,
    db: Session = Depends(get_db),
    user: CustomUser | None = Depends(get_current_user),
):
    enforce_anonymous_api_quota(request, user)
    try:
        return get_compare_stats_data(db)
    except Exception:
        logger.exception("비교 분석 통계 API 처리 실패")
        return _stats_error("비교 분석 데이터를 불러오지 못했습니다.")


@router.get("/home", response_model=HomeContextResponse, summary="홈 화면 컨텍스트")
def api_home_context(
    request: Request,
    db: Session = Depends(get_db),
    user: CustomUser | None = Depends(get_current_user),
):
    enforce_anonymous_api_quota(request, user)
    context = get_home_page_context(db, DEFAULT_HOME_ANNOUNCEMENT_CATEGORIES)
    home_bids = [
        *context["recent_bids"],
        *[bid for section in context["recent_bid_sections"] for bid in section["entries"]],
    ]
    attach_base_amount_resolutions(db, home_bids)
    return HomeContextResponse(
        recent_bids=[_serialize_announcement(bid) for bid in context["recent_bids"]],
        recent_results=_serialize_results(db, context["recent_results"]),
        recent_bid_sections=[
            {
                "code": section["code"],
                "label": section["label"],
                "entries": [_serialize_announcement(bid) for bid in section["entries"]],
            }
            for section in context["recent_bid_sections"]
        ],
        announcement_total=context["announcement_total"] or 0,
        result_total=context["result_total"] or 0,
        latest_result_rate=context["latest_result_rate"],
        latest_collected_at=context["latest_collected_at"],
    )


@router.get("/results/{pk}", response_model=BidResultDetailResponse, summary="낙찰결과 상세")
def get_bid_result_detail(
    pk: int,
    request: Request,
    db: Session = Depends(get_db),
    user: CustomUser | None = Depends(get_current_user),
):
    enforce_anonymous_api_quota(request, user)
    detail = bid_queries.get_result_detail(db, pk)
    if detail is None:
        raise HTTPException(status_code=404, detail="낙찰 결과를 찾을 수 없습니다.")
    return BidResultDetailResponse(
        result=_serialize_result(db, detail["result"]),
        related_results=_serialize_results(db, detail["related_results"]),
        raw_json=detail["raw_json"] if isinstance(detail["raw_json"], dict) else None,
    )


@router.get("/{pk}", response_model=BidDetailResponse, summary="입찰공고 상세")
def get_bid_detail(
    pk: int,
    request: Request,
    db: Session = Depends(get_db),
    user: CustomUser | None = Depends(get_current_user),
):
    """입찰공고 상세를 반환합니다.

    REST 응답은 SSR 화면보다 좁습니다. 기관 지역, 참가 지역, 계약 체계,
    낙찰 방식, 후속 공고, 제한 사항은 포함하지 않습니다(2026-11-13 결정).
    """
    enforce_anonymous_api_quota(request, user)
    detail = bid_queries.get_announcement_detail(db, pk)
    if detail is None:
        raise HTTPException(status_code=404, detail="공고를 찾을 수 없습니다.")
    return BidDetailResponse(
        bid=_serialize_announcement(detail["bid"]),
        similar_bids=[_serialize_announcement(bid) for bid in detail["similar_bids"]],
        past_results=_serialize_results(db, detail["past_results"]),
        default_prediction_model=detail["default_prediction_model"],
    )


@router.post("/collect", summary="G2B 데이터 수집 실행")
def collect_bids_api(
    start_date: Annotated[
        str, Query(pattern=r"^(\d{8})?$", description="수집 시작일 (YYYYMMDD, 미지정 시 어제)")
    ] = "",
    end_date: Annotated[
        str, Query(pattern=r"^(\d{8})?$", description="수집 종료일 (YYYYMMDD, 미지정 시 어제)")
    ] = "",
    fetch_type: Annotated[
        Literal["both", "announce", "result"], Query(description="both/announce/result")
    ] = "both",
    db: Session = Depends(get_db),
    user: CustomUser = Depends(require_current_user),
) -> dict[str, Any]:
    """원본 collect_bids 관리 명령 대응. 장시간 수집은 자동화 큐를 사용하십시오.

    collect_bids 는 동기 Session 으로 DB 를 쓰는 경로(체크포인트 조회, 배치 적재,
    집계 예열, 실패 롤백)를 가집니다. 동기 엔드포인트로 두어 FastAPI 스레드풀에서
    실행하고 async 서비스는 전용 이벤트 루프로 구동해 요청 루프를 막지 않습니다.
    """
    if not (user.is_staff or user.is_superuser):
        raise HTTPException(status_code=403, detail="관리자 권한이 필요합니다.")

    from src.app.services.collector_service import collect_bids, validate_explicit_date_range

    try:
        validate_explicit_date_range(start_date or None, end_date or None)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    return asyncio.run(
        collect_bids(
            db,
            start_date=start_date or None,
            end_date=end_date or None,
            fetch_type=fetch_type,
        )
    )
