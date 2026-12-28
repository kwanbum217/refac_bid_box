"""
src/app/api/ui.py

원본 Django SSR 화면(templates/ 12종)에 대응하는 FastAPI 라우트입니다.
경로와 로그인 요구 여부, 컨텍스트 변수명을 원본 뷰와 1:1로 맞췄습니다.
데이터 조회는 이미 이식된 서비스 계층(bid_queries, home_context)을 재사용합니다.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime
from functools import lru_cache
from typing import Any
from urllib.parse import parse_qs, quote

from fastapi import APIRouter, Cookie, Depends, HTTPException, Query, Request, Response
from fastapi.responses import RedirectResponse
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from src.app.api.v1.accounts import (
    _DUMMY_PASSWORD_HASH,
    MyPageEditRequest,
    SignUpRequest,
    _serialize,
    get_current_user,
    me_profile,
    register_user,
    update_mypage_profile,
)
from src.app.core.cache import cache
from src.app.core.config import settings
from src.app.core.db import get_db, open_thread_session
from src.app.core.security import (
    CSRF_COOKIE_NAME,
    CSRF_FORM_FIELD,
    PASSWORD_MAX_LENGTH,
    SESSION_COOKIE_NAME,
    SESSION_TTL_SECONDS,
    SessionStoreUnavailable,
    check_password,
    create_session,
    csrf_tokens_match,
    destroy_session,
    invalidate_all_sessions,
    is_csrf_token_usable,
    login_rate_limiter,
    make_csrf_token,
    needs_rehash,
    rehash_password,
    resolve_client_ip,
    signup_rate_limiter,
)
from src.app.core.templating import templates
from src.app.core.timeutil import kst_now, utcnow
from src.app.models.accounts import CustomUser
from src.app.models.bids import CATEGORY_LABELS, BidResult
from src.app.models.chatbot import ChatSessionState
from src.app.services import bid_queries
from src.app.services.announcement_attachments import describe_announcement_links
from src.app.services.auth_forms import (
    CREDIT_GRADE_CHOICES,
    build_reputation_fields,
    login_form,
    signup_form,
)
from src.app.services.automation_jobs import _enqueue_arq_job
from src.app.services.band_regime_lookup import (
    attachment_regime_key,
    lookup_attachment_regimes,
)
from src.app.services.bid_preferences import (
    get_bid_preferences,
    read_closing_soon_notice,
    save_bid_preferences,
)
from src.app.services.business.identity import (
    REASON_CLOSED,
    REASON_DISABLED,
    REASON_DUPLICATE,
    REASON_INVALID,
    delete_bizno,
    get_identity,
    get_user_bizno,
    is_registration_enabled,
    mask_bizno,
    register_bizno,
)
from src.app.services.copilot import credits, entitlements, features, preanalyze
from src.app.services.copilot.qualification import SEOUL_TZ
from src.app.services.copilot.self_report import (
    SelfReportValidationError,
    add_held_license,
    add_performance_record,
    delete_held_license,
    delete_performance_record,
    license_choices,
    list_held_licenses,
    list_performance_records,
    performance_category_choices,
    recent_performance_count,
)
from src.app.services.evaluation_rules import (
    BLOCK_CODE_MANUAL_EVALUATION,
    METHOD_FAMILY_BY_CODE,
    METHOD_FAMILY_QUALIFICATION,
    display_rule_name_for_key,
    find_reputation_item,
    is_qualification_method_name,
)
from src.app.services.evaluation_unit_price import (
    UNIT_PRICE_CEILING,
    UNIT_PRICE_UNRESOLVED_MESSAGE,
)
from src.app.services.home_summary import get_home_summary
from src.app.services.method_reclass_store import (
    lookup_method_reclassifications,
    reclass_verdict_and_rule_key,
)
from src.app.services.prediction_applicability import negotiation_price_prediction
from src.app.services.report import charts as report_charts
from src.app.services.report.notice_facts import (
    NoticeNotFoundError,
    build_notice_report_facts,
)
from src.app.services.report.notice_report_pdf import (
    DEFAULT_DISCLAIMER,
    chart_drawings,
    render_notice_report_pdf,
    resolve_font_path,
)
from src.app.services.report.report_text import llm_summary, section_texts
from src.app.services.search_index import SearchBackendUnavailable
from src.app.services.search_index_parity import count_db_announcements

logger = logging.getLogger(__name__)
router = APIRouter(tags=["ui"])


def _llm_model_label() -> str:
    """화면에 적는 생성 모델 이름입니다. `build_backend` 와 같은 공급자 값을 봅니다."""
    provider = (settings.LLM_PROVIDER or "ollama").strip().lower()
    if provider == "gemini":
        return settings.GEMINI_MODEL
    if provider in ("openai_compatible", "anthropic"):
        return settings.LLM_API_MODEL or "모델 미설정"
    return f"Ollama {settings.OLLAMA_MODEL}"


def require_chatbot_ui_access(user: CustomUser | None = Depends(get_current_user)) -> None:
    """CHATBOT_UI_ENABLED 가 False 이면 관리자 외 접근을 404 로 숨깁니다."""
    if settings.CHATBOT_UI_ENABLED or (user is not None and user.is_staff):
        return
    raise HTTPException(status_code=404, detail="Not Found")


# 채팅 화면의 '색인 공고 N건' 은 색인 문서 수, 곧 서로 다른 공고 수입니다
# (search_index.py 의 색인 문서 정의: 공고번호+카테고리별 최신 차수 1행).
# 전체 행 수를 세면 같은 공고의 차수만큼 부풀려집니다.
# count_db_announcements 는 운영 규모(약 560만 행)에서 20초 넘게 걸려 요청마다
# 돌릴 수 없으므로 색인 정의가 그대로인 동안 값을 캐시합니다. 키의 v1 접미가
# 정의 버전이며, 정의를 바꾸면 접미를 올려 이전 값을 버립니다.
CHAT_INDEXED_RECORDS_CACHE_KEY = "bids:chat:indexed_records:distinct_announcement:v1"
CHAT_INDEXED_RECORDS_CACHE_TTL = 60 * 60 * 24


def _indexed_announcement_count(db: Session) -> int:
    """채팅 헤더에 표시할 색인 문서 수(서로 다른 공고 수)를 돌려줍니다."""
    cached = cache.get(CHAT_INDEXED_RECORDS_CACHE_KEY)
    if isinstance(cached, int):
        return cached

    count = count_db_announcements(db)
    cache.set(CHAT_INDEXED_RECORDS_CACHE_KEY, count, CHAT_INDEXED_RECORDS_CACHE_TTL)
    return count


def _compact_count(value: int) -> str:
    """색인 공고 수를 세 자리 쉼표로 표기합니다(예: 505,271). 단위 축약(K·M)은 쓰지 않습니다."""
    return f"{value:,}"


def _login_redirect(request: Request) -> RedirectResponse:
    """원본 LoginRequiredMixin 과 동일하게 next 파라미터를 붙여 로그인으로 보냅니다."""
    next_path = request.url.path
    if request.url.query:
        next_path = f"{next_path}?{request.url.query}"
    return RedirectResponse(
        url=f"/accounts/login/?next={quote(next_path, safe='/')}", status_code=303
    )


def _compat_redirect(request: Request, target: str) -> RedirectResponse:
    """이식 과도기에 쓰던 단축 경로를 원본 경로로 되돌립니다.

    정본은 원본 Django URL(apps/bids/urls.py) 입니다. 화면 링크는 전부 원본
    경로를 직접 가리키므로 이 리다이렉트는 옛 주소를 저장해 둔 요청에만 걸립니다.
    """
    query = f"?{request.url.query}" if request.url.query else ""
    return RedirectResponse(url=f"{target}{query}", status_code=307)


def _safe_next_path(value: str | None) -> str:
    candidate = (value or "/").strip()
    if not candidate.startswith("/") or candidate.startswith("//"):
        return "/"
    # 브라우저는 백슬래시를 슬래시로 정규화하므로 /\evil.com 같은 값이 외부
    # 호스트로 해석됩니다. 제어문자도 같은 이유로 거부합니다.
    if "\\" in candidate or any(ord(char) < 32 or ord(char) == 127 for char in candidate):
        return "/"
    return candidate


# 원본은 django-allauth 소셜 로그인을 붙였습니다. 이식본에는 소셜 인증이 없으므로
# 전부 비활성으로 두어 동작하지 않는 버튼이 노출되지 않게 합니다.
SOCIAL_LOGIN_PROVIDERS = {"kakao": False, "naver": False, "google": False}


def _closing_soon_notice_context(db: Session, user_id: int) -> dict[str, Any] | None:
    """헤더 종 알림에 쓸 마감 임박 건수·목록을 캐시에서만 읽습니다.

    관심 조건 1행(PK)만 DB 에서 읽고, 집계는 worker 예열 캐시에서만 읽습니다.
    알림 때문에 페이지가 실패하면 안 되므로 예외는 삼키고 로그만 남깁니다.
    관심 조건이 없거나 비어 있으면 알림을 넣지 않습니다(None).
    """
    try:
        prefs = get_bid_preferences(db, user_id)
        if prefs is None or prefs.is_empty:
            return None
        notice = read_closing_soon_notice(prefs)
        if notice is None:
            # 예열 전이거나 캐시가 만료된 상태입니다. 화면은 '알림 준비 중' 입니다.
            return {"count": None, "items": []}
        return notice
    except Exception:
        logger.warning("마감 임박 알림을 읽지 못했습니다 (user_id=%s)", user_id, exc_info=True)
        return None


def _csrf_token_for_request(request: Request) -> tuple[str, bool]:
    """써도 되는 CSRF 토큰을 돌려주고, 새로 발급했으면 True 를 돌려줍니다."""
    cookie_token = request.cookies.get(CSRF_COOKIE_NAME)
    if is_csrf_token_usable(cookie_token):
        return str(cookie_token), False
    return make_csrf_token(), True


def _render(
    request: Request,
    name: str,
    context: dict,
    user,
    active_nav: str = "",
    *,
    db: Session | None = None,
):
    csrf_token, issued_csrf = _csrf_token_for_request(request)
    payload = {
        "user": user,
        "active_nav": active_nav,
        "csrf_token": csrf_token,
        "social_login_providers": SOCIAL_LOGIN_PROVIDERS,
        "industry_names": "·".join(bid_queries.industry_short_names()),
        "industry_count": len(bid_queries.BID_INDUSTRY_GROUPS),
        **context,
    }
    if user is not None and db is not None:
        notice = _closing_soon_notice_context(db, user.id)
        if notice is not None:
            payload["closing_soon_notice"] = notice
    response = templates.TemplateResponse(request, name, payload)
    if issued_csrf:
        response.set_cookie(
            CSRF_COOKIE_NAME,
            csrf_token,
            httponly=False,
            samesite="lax",
            secure=settings.ENVIRONMENT != "development",
        )
    return response


async def _verify_ssr_csrf(request: Request) -> None:
    if not settings.CSRF_PROTECTION_ENABLED:
        return
    cookie_token = request.cookies.get(CSRF_COOKIE_NAME)
    form_data = parse_qs((await request.body()).decode("utf-8"), keep_blank_values=True)
    request_token = (form_data.get(CSRF_FORM_FIELD) or [""])[0]
    if not csrf_tokens_match(cookie_token, request_token):
        raise HTTPException(status_code=403, detail="CSRF 토큰이 유효하지 않습니다.")


def _result_analysis_prompt(db: Session, result_id: int | None) -> str:
    """낙찰 상세에서 챗봇으로 넘길 분석 문맥을 만듭니다."""
    if result_id is None:
        return ""

    result = db.get(BidResult, result_id)
    if result is None:
        return ""

    def value(raw) -> str:
        return str(raw) if raw not in (None, "") else "정보 없음"

    winning_rate = result.display_winning_rate(db)
    return "\n".join(
        [
            "다음 낙찰 결과 상세를 기준으로 AI 인텔리전스 분석을 시작해 주세요.",
            "낙찰 결과의 가격 적정성, 경쟁 강도, 유사 사례와 향후 투찰 전략을 구체적으로 분석해 주세요.",
            "",
            f"- 결과 ID: {result.id}",
            f"- 공고번호: {value(result.bid_ntce_no)}-{value(result.bid_ntce_ord)}",
            f"- 공고명: {result.display_bid_ntce_nm}",
            f"- 업무구분: {result.category_label}",
            f"- 수요기관: {result.display_dminstt_nm}",
            f"- 낙찰업체: {result.display_bidwinnr_nm}",
            f"- 낙찰금액: {value(result.sucsf_bid_amt)}원",
            f"- 낙찰률: {value(winning_rate)}%",
            f"- 개찰일시: {value(result.rl_openg_dt)}",
        ]
    )


@router.get("/")
def index(
    request: Request,
    db: Session = Depends(get_db),
    user: CustomUser | None = Depends(get_current_user),
):
    if user is None:
        return _login_redirect(request)
    return _render(request, "index.html", get_home_summary(db, user.id), user, "index", db=db)


@router.get("/bids/")
def bid_list(
    request: Request,
    q: str = Query(""),
    cat: str = Query(""),
    region: str = Query(""),
    sort: str = Query(""),
    lic: list[str] = Query(default=[]),
    qual: str = Query(""),
    amount: str = Query(""),
    contract: str = Query(""),
    page: int = Query(1),
    db: Session = Depends(get_db),
    user: CustomUser | None = Depends(get_current_user),
):
    if user is None:
        return _login_redirect(request)
    industry_codes = bid_queries.industry_filter_codes(",".join(lic))
    normalized_lic = ",".join(industry_codes)
    # 질의 조건은 업종을 고르지 않아도 대상 업종 전체(industry_codes)지만, 화면 체크
    # 상태는 사용자가 실제로 고른 코드만 반영합니다. 첫 화면에서는 모두 해제됩니다.
    selected_industry_codes = [
        code
        for code in bid_queries.normalize_license_codes(",".join(lic))
        if code in bid_queries.BID_INDUSTRY_CODE_SET
    ]
    # qual 필터: 빈 값은 전체, 1 은 적격심사 공고 전체(점수 계산이 차단된 공고 포함),
    # calc 는 계산 가능한 공고만입니다. 뱃지 표시는 계산 가능 여부와 무관합니다.
    qualification_scope = qual if qual in {"1", "calc"} else ""
    qualification_include_blocked = qualification_scope == "1"
    qualification_only = qualification_scope == "calc"
    amount_band = bid_queries.normalize_amount_band(amount)
    contract_filter = bid_queries.normalize_contract_filter(contract)
    try:
        page_obj = bid_queries.list_announcements(
            db,
            q=q,
            cat=cat,
            region=region,
            sort=sort,
            page=page,
            lic=normalized_lic,
            qualification_only=qualification_only,
            qualification_include_blocked=qualification_include_blocked,
            amount=amount_band,
            contract=contract_filter,
        )
    except SearchBackendUnavailable as exc:
        logger.exception("공고 SSR 목록 검색 백엔드 실패")
        raise HTTPException(
            status_code=503,
            detail="공고 검색 인덱스를 사용할 수 없습니다. 잠시 후 다시 시도해 주세요.",
        ) from exc
    bid_queries.load_announcement_region_display(db, page_obj.object_list)
    # 목록 배지도 상세 분석과 같은 판정을 내리도록 저장된 첨부 판별 갈래와 재분류
    # 판정(판정값·인용 규칙 키)을 페이지 단위로 한 번만 조회해 넘깁니다. 공고별 단건
    # 질의로 늘리지 않습니다.
    page_keys = [attachment_regime_key(bid) for bid in page_obj.object_list]
    attachment_regimes = lookup_attachment_regimes(db, page_keys)
    method_reclassifications = lookup_method_reclassifications(db, page_keys)
    context = {
        "bids": page_obj.object_list,
        "qualification_badges": bid_queries.qualification_badge_labels(
            page_obj.object_list,
            attachment_regimes=attachment_regimes,
            method_reclassifications=method_reclassifications,
        ),
        "negotiation_price_badges": bid_queries.negotiation_price_badge_rates(
            page_obj.object_list,
            method_reclassifications=method_reclassifications,
        ),
        "restricted_lowest_price_badges": bid_queries.restricted_lowest_price_badge_labels(
            page_obj.object_list,
            method_reclassifications=method_reclassifications,
        ),
        "page_obj": page_obj,
        "max_page": bid_queries.MAX_LIST_PAGE,
        "is_paginated": page_obj.has_previous or page_obj.has_next,
        "q": q,
        "cat": cat,
        "sort": bid_queries.normalize_bid_sort(sort),
        "region": bid_queries.normalize_region_code(region),
        "lic": normalized_lic,
        "qual": qualification_scope,
        "amount": amount_band,
        "contract": contract_filter,
        "amount_choices": [
            {"code": code, "label": label}
            for code, label, _lower, _upper in bid_queries.AMOUNT_BAND_CHOICES
        ],
        "contract_choices": [
            {"code": code, "label": label} for code, label in bid_queries.CONTRACT_FILTER_CHOICES
        ],
        "industry_groups": bid_queries.industry_groups_payload(selected_industry_codes),
        "region_groups": bid_queries.region_groups_payload(),
    }
    return _render(request, "bids/list.html", context, user, "bids", db=db)


# 아래 네 경로는 /bids/{pk} 보다 먼저 등록해야 합니다. 뒤에 두면 "results" 같은
# 문자열이 pk 로 해석되어 422 가 납니다.
@router.get("/bids/results/")
def result_list(
    request: Request,
    q: str = Query(""),
    cat: str = Query(""),
    region: str = Query(""),
    sort: str = Query(""),
    page: int = Query(1),
    db: Session = Depends(get_db),
    user: CustomUser | None = Depends(get_current_user),
):
    if user is None:
        return _login_redirect(request)
    try:
        page_obj = bid_queries.list_results(
            db, q=q, cat="Servc", region=region, sort=sort, page=page
        )
    except SearchBackendUnavailable as exc:
        logger.exception("낙찰 SSR 목록 검색 백엔드 실패")
        raise HTTPException(
            status_code=503,
            detail="낙찰 검색 인덱스를 사용할 수 없습니다. 잠시 후 다시 시도해 주세요.",
        ) from exc
    context = {
        "results": page_obj.object_list,
        "page_obj": page_obj,
        "max_page": bid_queries.MAX_LIST_PAGE,
        "is_paginated": page_obj.has_previous or page_obj.has_next,
        "q": q,
        "sort": bid_queries.normalize_result_sort(sort),
        "region": bid_queries.normalize_region_code(region),
        "region_groups": bid_queries.region_groups_payload(),
    }
    return _render(request, "bids/results.html", context, user, "results", db=db)


@router.get("/bids/result/{pk}/")
def result_detail(
    request: Request,
    pk: int,
    db: Session = Depends(get_db),
    user: CustomUser | None = Depends(get_current_user),
):
    if user is None:
        return _login_redirect(request)
    detail = bid_queries.get_result_detail(db, pk)
    if detail is None:
        raise HTTPException(status_code=404, detail="대상을 찾을 수 없습니다.")
    return _render(request, "bids/result_detail.html", detail, user, "results", db=db)


@router.get("/bids/dashboard/")
def dashboard(request: Request, user: CustomUser | None = Depends(get_current_user)):
    if user is None:
        return _login_redirect(request)
    return RedirectResponse(url="/", status_code=302)


@router.get("/bids/compare/")
def compare(
    request: Request,
    db: Session = Depends(get_db),
    user: CustomUser | None = Depends(get_current_user),
):
    if user is None:
        return _login_redirect(request)
    return _render(request, "bids/compare.html", {}, user, "compare", db=db)


def _apply_reclass_display_overrides(detail: dict[str, Any]) -> None:
    """재분류 안내의 표시 문구와 기준 이름을 화면 기준으로 다듬습니다.

    원 낙찰방법이 이미 적격심사 계열(수기심사)인지 템플릿이 구분할 수 있도록 값을
    붙이고, 규칙 키가 가리키는 레지스트리 기준 이름이 있으면 총칭 대신 보여 줍니다.
    저장된 판정 행이나 계산 결과는 바꾸지 않습니다.
    """
    reclass = detail.get("method_reclass")
    if not isinstance(reclass, dict):
        return
    bid = detail["bid"]
    raw = bid.raw_data if isinstance(bid.raw_data, dict) else {}
    method_code = str(raw.get("sucsfbidMthdCd") or "").strip()
    method_name = str(raw.get("sucsfbidMthdNm") or "")
    reclass["original_qualification"] = METHOD_FAMILY_BY_CODE.get(
        method_code
    ) == METHOD_FAMILY_QUALIFICATION or is_qualification_method_name(method_name)
    if reclass.get("rule_key"):
        display_name = display_rule_name_for_key(reclass.get("rule_key"))
        if display_name:
            reclass["standard_name"] = display_name


@router.get("/bids/{pk}/")
def bid_detail(
    request: Request,
    pk: int,
    db: Session = Depends(get_db),
    user: CustomUser | None = Depends(get_current_user),
):
    if user is None:
        return _login_redirect(request)
    detail = bid_queries.get_announcement_detail(db, pk)
    if detail is None:
        raise HTTPException(status_code=404, detail="대상을 찾을 수 없습니다.")
    _apply_reclass_display_overrides(detail)
    detail["announcement_links"] = describe_announcement_links(detail["bid"].raw_data)
    detail["unit_price_ceiling"] = int(UNIT_PRICE_CEILING)
    detail["unit_price_unresolved_reason"] = (
        f"{BLOCK_CODE_MANUAL_EVALUATION}: {UNIT_PRICE_UNRESOLVED_MESSAGE}"
    )
    detail["show_followup_bids"] = bid_queries.is_non_pred_price_blocked(detail["bid"])
    # 상세 머리글도 목록과 같은 판정을 씁니다. 적격심사 공고이면 뱃지를 달고, 점수를
    # 계산할 수 없으면 그 사유를 뱃지 옆에 짧게 붙입니다.
    detail_keys = [attachment_regime_key(detail["bid"])]
    detail_regimes = lookup_attachment_regimes(db, detail_keys)
    detail_reclasses = lookup_method_reclassifications(db, detail_keys)
    qualification_labels = bid_queries.qualification_badge_labels(
        [detail["bid"]],
        attachment_regimes=detail_regimes,
        method_reclassifications=detail_reclasses,
    )
    detail["qualification_badge"] = qualification_labels.get(detail["bid"].id)
    detail["is_qualification_badge"] = detail["bid"].id in qualification_labels
    # 순위별 고정 입찰가격 점수형 기관 기준은 하한율·통과 판정이 없어, 화면이 순위별
    # 가격점수와 원문 위치를 안내할 수 있도록 서버에서 한 번만 확인해 넘깁니다.
    verdict, rule_key = reclass_verdict_and_rule_key(detail_reclasses.get(detail_keys[0]))
    detail["qualification_rank_guidance"] = bid_queries.qualification_rank_price_guidance(
        detail["bid"], detail_regimes.get(detail_keys[0]), verdict, rule_key
    )
    negotiation_notice = negotiation_price_prediction(
        detail["bid"].raw_data if isinstance(detail["bid"].raw_data, dict) else None,
        method_reclass=verdict,
    )
    detail["negotiation_price_notice"] = (
        negotiation_notice.as_detail() if negotiation_notice is not None else None
    )
    detail["negotiation_price_notice_message"] = (
        negotiation_notice.message if negotiation_notice is not None else ""
    )
    return _render(request, "bids/detail.html", detail, user, "bids", db=db)


def _seoul_label(value: datetime | None, fmt: str = "%Y.%m.%d") -> str:
    """DB 의 naive UTC 시각을 Asia/Seoul 표기로 바꿉니다. 값이 없으면 '-' 입니다."""
    if value is None:
        return "-"
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(SEOUL_TZ).strftime(fmt)


def _report_quota_message(usage: Any) -> str:
    """보고서 화면·PDF 라우트의 403 안내. 크레딧이 켜져 있으면 보유·필요 수량을 더합니다."""
    message = (
        f"이번 달 심층 리포트 사용량을 모두 사용했습니다({usage.used}/{usage.quota}). "
        "다음 달 1일에 이용량이 다시 채워집니다."
    )
    if settings.COPILOT_CREDITS_ENABLED:
        message += (
            f" 보유 크레딧은 {usage.credit_balance}개이며 이 리포트에 "
            f"{usage.credit_required}개가 필요합니다. 크레딧은 관리자에게 지급을 요청해 주세요."
        )
    return message


def _refund_credit_after_failure(db: Session, user_id: int, usage: Any) -> None:
    """차감 성공 뒤 응답 생성이 실패하면 크레딧 차감을 상쇄 행으로 되돌립니다."""
    entry_id = getattr(usage, "credit_entry_id", None)
    if getattr(usage, "source", "") != entitlements.SOURCE_CREDIT or entry_id is None:
        return
    credits.refund(
        db,
        user_id=user_id,
        ledger_id=entry_id,
        memo="리포트 응답 생성 실패 환원",
    )


def _report_bid(db: Session, pk: int) -> Any:
    """보고서 대상 공고를 읽고 없으면 404 로 끝냅니다."""
    detail = bid_queries.get_announcement_detail(db, pk)
    if detail is None:
        raise HTTPException(status_code=404, detail="대상을 찾을 수 없습니다.")
    return detail["bid"]


def _report_facts(db: Session, pk: int) -> dict[str, Any]:
    """보고서 데이터 계약 dict 를 읽고 없으면 404 로 끝냅니다."""
    try:
        return build_notice_report_facts(db, pk)
    except NoticeNotFoundError as exc:
        raise HTTPException(status_code=404, detail="공고를 찾을 수 없습니다.") from exc


def _report_chart_items(facts: dict[str, Any]) -> list[dict[str, Any]]:
    """계약 dict 의 절별 그래프를 인라인 SVG 문자열로 바꿉니다."""
    items: list[dict[str, Any]] = []
    for entry in chart_drawings(facts):
        drawing = entry["drawing"]
        items.append(
            {
                "key": entry["key"],
                "title": entry["title"],
                "svg": report_charts.drawing_to_svg(drawing) if drawing is not None else None,
            }
        )
    return items


def _report_context(bid: Any, facts: dict[str, Any], summary_lines: list[str]) -> dict[str, Any]:
    """웹 보고서 템플릿에 넘길 문맥을 만듭니다."""
    charts = _report_chart_items(facts)
    return {
        "bid": bid,
        "facts": facts,
        "summary_lines": summary_lines,
        "texts": section_texts(facts),
        "charts": charts,
        "chart_map": {item["key"]: item for item in charts},
        "generated_at": facts.get("generated_at") or "-",
        "data_as_of": facts.get("data_as_of") or "-",
        "disclaimer": DEFAULT_DISCLAIMER,
        "pdf_available": resolve_font_path(settings.COPILOT_PDF_FONT_PATH) is not None,
    }


def _pdf_filename(bid: Any) -> str:
    """Content-Disposition 에 넣을 ASCII 파일명을 공고번호-차수로 만듭니다."""
    stem = f"{bid.bid_ntce_no}-{bid.bid_ntce_ord}".strip("-")
    safe = "".join(char for char in stem if char.isascii() and (char.isalnum() or char in "-_"))
    return f"{safe or 'notice-report'}.pdf"


@lru_cache(maxsize=1)
def _report_llm_backend() -> Any:
    """운영 LLM 백엔드를 처음 한 번만 만듭니다.

    `build_backend()` 는 Ollama·Gemini 설정에 따라 백엔드나 None 을 돌려줍니다.
    결과를 캐시해 요청마다 다시 만들거나, 백엔드가 없을 때 매 요청 재시도하지
    않습니다. 시험은 `_report_llm_backend.cache_clear()` 로 초기화합니다.
    """
    from src.rag.llm import build_backend

    return build_backend()


def _report_summary(facts: dict[str, Any]) -> Any:
    """웹 화면과 PDF 가 같은 운영 LLM 백엔드로 3줄 요약을 만듭니다.

    Ollama 백엔드는 후보 번호를 JSON 스키마로 고정한 구조화 출력 경로를 쓰고,
    그 경로가 없는 백엔드(Gemini)는 기존 자유 텍스트 경로를 그대로 씁니다.
    """
    return llm_summary(facts, backend=_report_llm_backend())


def _report_blocked_response(
    request: Request,
    bid: Any,
    usage: Any,
    user: CustomUser,
):
    """웹 보고서 한도 초과 안내를 403 HTML 로 그립니다. 정산은 하지 않습니다."""
    csrf_token, issued_csrf = _csrf_token_for_request(request)
    payload = {
        "user": user,
        "active_nav": "bids",
        "csrf_token": csrf_token,
        "bid": bid,
        "quota_blocked": True,
        "usage_used": usage.used,
        "usage_quota": usage.quota,
        "credits_enabled": bool(settings.COPILOT_CREDITS_ENABLED),
        "credit_balance": usage.credit_balance,
        "credit_required": usage.credit_required,
        "pdf_available": resolve_font_path(settings.COPILOT_PDF_FONT_PATH) is not None,
    }
    response = templates.TemplateResponse(
        request,
        "bids/notice_report_blocked.html",
        payload,
        status_code=403,
    )
    if issued_csrf:
        response.set_cookie(
            CSRF_COOKIE_NAME,
            csrf_token,
            httponly=False,
            samesite="lax",
            secure=settings.ENVIRONMENT != "development",
        )
    return response


@router.get("/bids/{pk}/report", include_in_schema=False)
def bid_notice_report(
    request: Request,
    pk: int,
    db: Session = Depends(get_db),
    user: CustomUser | None = Depends(get_current_user),
):
    """공고분석 보고서 웹 화면.

    3줄 요약, 공고내용·심사방법·AI 예측가·AI 추천근거 절, 그래프 4종,
    독소조항 절을 한 문서로 렌더합니다. AI 예측가가 낙찰하한가 미만이면
    적격심사 경고와 최소 투찰 금액을 같은 표에 함께 찍습니다. 열람은 기존
    리포트와 같이 `deep_report` 기능으로 정산하며, 한도를 넘으면 같은 403
    안내를 돌려줍니다.
    """
    if user is None:
        return _login_redirect(request)
    bid = _report_bid(db, pk)
    facts = _report_facts(db, pk)

    usage_preview = entitlements.preview(
        db,
        user_id=user.id,
        feature="deep_report",
        bid_ntce_no=bid.bid_ntce_no,
        bid_ntce_ord=bid.bid_ntce_ord,
    )
    if not usage_preview.allowed:
        return _report_blocked_response(request, bid, usage_preview, user)

    summary = _report_summary(facts)
    usage = entitlements.consume(
        db,
        user_id=user.id,
        feature="deep_report",
        bid_ntce_no=bid.bid_ntce_no,
        bid_ntce_ord=bid.bid_ntce_ord,
    )
    if not usage.allowed:
        return _report_blocked_response(request, bid, usage, user)

    preanalyze.request_on_report_view(db.get_bind(), bid.bid_ntce_no, bid.bid_ntce_ord)
    context = _report_context(bid, facts, summary.lines)
    try:
        return _render(request, "bids/notice_report.html", context, user, "bids", db=db)
    except Exception:
        _refund_credit_after_failure(db, user.id, usage)
        raise


@router.get("/bids/{pk}/report.pdf", include_in_schema=False)
def bid_notice_report_pdf(
    request: Request,
    pk: int,
    db: Session = Depends(get_db),
    user: CustomUser | None = Depends(get_current_user),
):
    """공고분석 보고서 서버 PDF.

    웹 화면과 같은 계약 dict·문장·그래프로 요청 시점에 PDF 를 만들고 저장하지
    않습니다. 한글 글꼴 설정(`COPILOT_PDF_FONT_PATH`)이 비었거나 파일이 없으면
    PDF 만 404 로 끄고(웹 화면은 동작), 이용량은 웹 화면과 같은 `deep_report`
    기능으로 차감하며 한도를 넘으면 403 과 안내 문구를 돌려줍니다.
    """
    if user is None:
        return _login_redirect(request)
    if resolve_font_path(settings.COPILOT_PDF_FONT_PATH) is None:
        raise HTTPException(status_code=404, detail="PDF 리포트를 사용할 수 없습니다.")
    bid = _report_bid(db, pk)
    facts = _report_facts(db, pk)

    usage_preview = entitlements.preview(
        db,
        user_id=user.id,
        feature="deep_report",
        bid_ntce_no=bid.bid_ntce_no,
        bid_ntce_ord=bid.bid_ntce_ord,
    )
    if not usage_preview.allowed:
        raise HTTPException(status_code=403, detail=_report_quota_message(usage_preview))

    summary = _report_summary(facts)
    pdf_bytes = render_notice_report_pdf(
        facts,
        summary_lines=summary.lines,
        font_path=settings.COPILOT_PDF_FONT_PATH,
        disclaimer=DEFAULT_DISCLAIMER,
    )

    usage = entitlements.consume(
        db,
        user_id=user.id,
        feature="deep_report",
        bid_ntce_no=bid.bid_ntce_no,
        bid_ntce_ord=bid.bid_ntce_ord,
    )
    if not usage.allowed:
        raise HTTPException(status_code=403, detail=_report_quota_message(usage))

    preanalyze.request_on_report_view(db.get_bind(), bid.bid_ntce_no, bid.bid_ntce_ord)
    try:
        return Response(
            content=pdf_bytes,
            media_type="application/pdf",
            headers={"Content-Disposition": f'attachment; filename="{_pdf_filename(bid)}"'},
        )
    except Exception:
        _refund_credit_after_failure(db, user.id, usage)
        raise


@router.get("/bids/{pk}/strategy/print", include_in_schema=False)
def bid_strategy_print(pk: int):
    """옛 인쇄용 리포트 주소. 새 보고서 화면으로 307 리다이렉트만 합니다."""
    return RedirectResponse(url=f"/bids/{pk}/report", status_code=307)


@router.get("/bids/{pk}/strategy/report.pdf", include_in_schema=False)
def bid_strategy_pdf(pk: int):
    """옛 서버 PDF 주소. 새 보고서 PDF 로 307 리다이렉트만 합니다."""
    return RedirectResponse(url=f"/bids/{pk}/report.pdf", status_code=307)


@router.get("/results/", include_in_schema=False)
def compat_result_list(request: Request):
    return _compat_redirect(request, "/bids/results/")


@router.get("/results/{pk}/", include_in_schema=False)
def compat_result_detail(request: Request, pk: int):
    return _compat_redirect(request, f"/bids/result/{pk}/")


@router.get("/dashboard/", include_in_schema=False)
def compat_dashboard(request: Request):
    return RedirectResponse(url="/", status_code=302)


@router.get("/compare/", include_in_schema=False)
def compat_compare(request: Request):
    return _compat_redirect(request, "/bids/compare/")


@router.get("/chatbot/", dependencies=[Depends(require_chatbot_ui_access)])
def chat_page(
    request: Request,
    result_id: int | None = Query(None),
    db: Session = Depends(get_db),
    user: CustomUser | None = Depends(get_current_user),
    bidbox_session: str | None = Cookie(None),
):
    """원본 chatbot_page 대응. 사이드바에 최근 대화 세션 20건을 싣습니다."""
    if user is None:
        return _login_redirect(request)

    sessions = (
        db.execute(
            select(ChatSessionState)
            .where(
                ChatSessionState.user_id == user.id,
                ChatSessionState.last_query != "",
                ChatSessionState.session_key.not_like("user:%"),
            )
            .order_by(ChatSessionState.updated_at.desc())
            .limit(20)
        )
        .scalars()
        .all()
    )
    # 원본은 모델명과 색인 건수가 하드코딩("Gemini 3.1 Flash-Lite preview", "842K")되어
    # 있었습니다. LLM 백엔드를 Ollama 로 바꾼 이상 그대로 두면 사실과 달라지므로
    # 실제 설정값과 실집계로 연결합니다.
    llm_model_label = _llm_model_label()

    # 색인 문서 수는 서로 다른 공고 수입니다. 같은 공고의 차수 행을 모두 세는
    # 전체 행 수를 쓰면 화면 값이 색인 실체와 어긋납니다.
    indexed_records = _indexed_announcement_count(db)

    context = {
        "sessions": list(sessions),
        "current_session_key": bidbox_session or f"user:{user.id}",
        "llm_model_label": llm_model_label,
        "indexed_record_label": _compact_count(indexed_records),
        "initial_message": _result_analysis_prompt(db, result_id),
    }
    return _render(request, "chatbot/chat.html", context, user, "chatbot", db=db)


@router.get(
    "/chat/",
    include_in_schema=False,
    dependencies=[Depends(require_chatbot_ui_access)],
)
def compat_chat_page(request: Request):
    return _compat_redirect(request, "/chatbot/")


@router.get("/accounts/login/")
def login_page(
    request: Request,
    next: str = Query("/"),
    user: CustomUser | None = Depends(get_current_user),
):
    if user is not None:
        return RedirectResponse(url="/", status_code=303)
    context = {"hide_sidebar": True, "form": login_form(), "next": _safe_next_path(next)}
    return _render(request, "accounts/login.html", context, None)


@router.get("/accounts/signup/")
def signup_page(request: Request, user: CustomUser | None = Depends(get_current_user)):
    if user is not None:
        return RedirectResponse(url="/", status_code=303)
    context = {"hide_sidebar": True, "form": signup_form()}
    return _render(request, "accounts/signup.html", context, None)


def _reputation_rows(
    items: dict[str, float] | list[str] | None,
) -> list[dict[str, Any]]:
    """신인도 원자료를 항목명·평점 표시 행으로 바꿉니다.

    저장 형식(dict 평점 / 구형 list 코드)만 맞추고 조회·직렬화는 accounts 의
    me_profile 결과를 그대로 씁니다. 항목 코드의 사람이 읽는 이름은
    정량평가 레지스트리에서 가져옵니다.
    """
    if not items:
        return []
    entries: list[tuple[str, float | None]] = (
        list(items.items()) if isinstance(items, dict) else [(code, None) for code in items]
    )
    rows: list[dict[str, Any]] = []
    for code, score in entries:
        item = find_reputation_item(code)
        rows.append({"label": item.item_name if item is not None else code, "score": score})
    return rows


def _bid_license_codes_from_form(form_data: dict[str, list[str]]) -> list[str]:
    """관심 업종 체크박스 값을 공고 탐색과 같은 코드 목록으로 정규화합니다."""
    return bid_queries.normalize_license_codes(",".join(form_data.get("bid_license_codes") or []))


def _bid_industry_labels(codes: list[str]) -> list[str]:
    selected = set(codes)
    return [
        str(group["label"])
        for group in bid_queries.industry_groups_payload(codes)
        if selected.intersection(group["codes"])
    ]


def _bid_region_label(region_code: str) -> str:
    if not region_code:
        return ""
    for group in bid_queries.region_groups_payload():
        for item in group["items"]:
            if item["code"] == region_code:
                return str(item["label"])
    return ""


@router.get("/accounts/mypage/")
def mypage(
    request: Request,
    db: Session = Depends(get_db),
    user: CustomUser | None = Depends(get_current_user),
):
    """로그인 회원이 자기 회원정보를 조회 전용으로 확인합니다."""
    if user is None:
        return _login_redirect(request)
    profile = me_profile(user=user, db=db)
    qualification = profile.qualification
    prefs = get_bid_preferences(db, user.id)
    usage_used, usage_quota = entitlements.monthly_usage(db, user.id)
    usage_percent = min(100, round(usage_used / usage_quota * 100)) if usage_quota > 0 else 0
    deep_report_free = features.get_feature("deep_report").tier_now != features.TIER_PAID
    credits_enabled = bool(settings.COPILOT_CREDITS_ENABLED)
    credit_balance = credits.balance(db, user.id) if credits_enabled else 0
    credit_entries = [
        {
            "created_at": _seoul_label(entry.created_at, "%Y.%m.%d %H:%M"),
            "delta": entry.delta,
            "memo": entry.memo or "",
            "notice": (f"{entry.bid_ntce_no}-{entry.bid_ntce_ord}" if entry.bid_ntce_no else ""),
        }
        for entry in (credits.history(db, user.id, limit=10) if credits_enabled else [])
    ]
    context = {
        "account": _serialize(user),
        "company": profile.company,
        "qualification": qualification,
        "reputation_rows": _reputation_rows(
            qualification.reputation_items if qualification is not None else None
        ),
        "bid_preferences": prefs,
        "bid_industry_labels": _bid_industry_labels(prefs.license_codes) if prefs else [],
        "bid_region_label": _bid_region_label(prefs.region_code) if prefs else "",
        "copilot_usage": {
            "used": usage_used,
            "quota": usage_quota,
            "percent": usage_percent,
            "free": deep_report_free,
        },
        "copilot_credits": {
            "enabled": credits_enabled,
            "balance": credit_balance,
            "entries": credit_entries,
        },
    }
    return _render(request, "accounts/mypage.html", context, user, "mypage", db=db)


MYPAGE_LICENSES_URL = "/accounts/mypage/licenses/"


def _mypage_licenses_context(
    user: CustomUser,
    db: Session,
    *,
    license_form: dict[str, str] | None = None,
    performance_form: dict[str, str] | None = None,
    errors: dict[str, list[str]] | None = None,
) -> dict[str, Any]:
    """보유 면허·실적 화면의 렌더 문맥입니다. 오류 재렌더는 제출값을 그대로 씁니다."""
    errors = errors or {}
    return {
        "account": _serialize(user),
        "held_licenses": list_held_licenses(db, user.id),
        "license_choices": license_choices(),
        "license_form": license_form
        or {"license_code": "", "license_name": "", "registered_on": ""},
        "performance_records": list_performance_records(db, user.id),
        "performance_count": recent_performance_count(db, user.id, now=kst_now()),
        "performance_categories": performance_category_choices(),
        "category_labels": CATEGORY_LABELS,
        "performance_form": performance_form
        or {
            "category": "",
            "title": "",
            "client_name": "",
            "contract_amount": "",
            "start_date": "",
            "end_date": "",
            "is_public_sector": False,
        },
        "errors": errors,
        "non_field_errors": errors.get("__all__", []),
    }


def _mypage_licenses_submitted_forms(
    form_data: dict[str, list[str]],
) -> tuple[dict[str, str], dict[str, Any]]:
    """제출값을 화면 필드 이름으로 평탄화합니다. 오류가 있어도 입력을 잃지 않습니다."""
    license_form = {
        "license_code": _form_value(form_data, "license_code"),
        "license_name": _form_value(form_data, "license_name"),
        "registered_on": _form_value(form_data, "registered_on"),
    }
    performance_form = {
        "category": _form_value(form_data, "category"),
        "title": _form_value(form_data, "title"),
        "client_name": _form_value(form_data, "client_name"),
        "contract_amount": _form_value(form_data, "contract_amount"),
        "start_date": _form_value(form_data, "start_date"),
        "end_date": _form_value(form_data, "end_date"),
        "is_public_sector": _form_value(form_data, "is_public_sector") in {"1", "on", "true"},
    }
    return license_form, performance_form


def _form_record_id(form_data: dict[str, list[str]]) -> int:
    """삭제 폼의 레코드 번호를 읽습니다. 숫자가 아니면 400 입니다."""
    text = _form_value(form_data, "record_id").strip()
    try:
        return int(text)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="잘못된 요청입니다.") from exc


@router.get("/accounts/mypage/licenses/", include_in_schema=False)
def mypage_licenses(
    request: Request,
    db: Session = Depends(get_db),
    user: CustomUser | None = Depends(get_current_user),
):
    """로그인 회원이 자기 보유 면허·공공 실적을 등록·삭제합니다."""
    if user is None:
        return _login_redirect(request)
    return _render(
        request,
        "accounts/held_licenses.html",
        _mypage_licenses_context(user, db),
        user,
        "mypage",
        db=db,
    )


@router.post("/accounts/mypage/licenses/", include_in_schema=False)
async def mypage_licenses_submit(
    request: Request,
    db: Session = Depends(get_db),
    user: CustomUser | None = Depends(get_current_user),
):
    """보유 면허·실적 등록과 삭제를 한 화면에서 처리합니다. 항상 로그인 user 행만 씁니다."""
    if user is None:
        return _login_redirect(request)
    await _verify_ssr_csrf(request)
    form_data = parse_qs((await request.body()).decode("utf-8"), keep_blank_values=True)
    action = _form_value(form_data, "action")
    try:
        if action == "license_add":
            add_held_license(
                db,
                user.id,
                license_code=_form_value(form_data, "license_code"),
                license_name=_form_value(form_data, "license_name"),
                registered_on=_form_value(form_data, "registered_on"),
            )
        elif action == "license_delete":
            if not delete_held_license(db, user.id, _form_record_id(form_data)):
                raise HTTPException(status_code=404, detail="보유 면허를 찾을 수 없습니다.")
        elif action == "performance_add":
            add_performance_record(
                db,
                user.id,
                category=_form_value(form_data, "category"),
                title=_form_value(form_data, "title"),
                client_name=_form_value(form_data, "client_name"),
                contract_amount=_form_value(form_data, "contract_amount"),
                start_date=_form_value(form_data, "start_date"),
                end_date=_form_value(form_data, "end_date"),
                is_public_sector=_form_value(form_data, "is_public_sector") in {"1", "on", "true"},
            )
        elif action == "performance_delete":
            if not delete_performance_record(db, user.id, _form_record_id(form_data)):
                raise HTTPException(status_code=404, detail="공공 실적을 찾을 수 없습니다.")
        else:
            raise HTTPException(status_code=400, detail="잘못된 요청입니다.")
    except SelfReportValidationError as exc:
        license_form, performance_form = _mypage_licenses_submitted_forms(form_data)
        response = _render(
            request,
            "accounts/held_licenses.html",
            _mypage_licenses_context(
                user,
                db,
                license_form=license_form,
                performance_form=performance_form,
                errors={exc.field: [exc.message]},
            ),
            user,
            "mypage",
            db=db,
        )
        response.status_code = 200
        return response
    return RedirectResponse(url=MYPAGE_LICENSES_URL, status_code=303)


MYPAGE_BUSINESS_URL = "/accounts/mypage/business/"

_BUSINESS_NOTICES = {
    "saved": "사업자등록번호를 등록했습니다.",
    "closed": "휴업·폐업 상태로 확인되어 저장했습니다. 확인 완료로 표시되지 않습니다.",
    "deleted": "사업자등록번호를 삭제했습니다.",
}

_BUSINESS_ERRORS = {
    "invalid": "사업자등록번호 형식이 올바르지 않습니다. 10자리 숫자와 체크섬을 확인해 주세요.",
    "duplicate": "이미 다른 회원이 등록한 사업자등록번호입니다.",
    "disabled": "관리자 설정 전이라 등록할 수 없습니다.",
}

_BUSINESS_STATUS_BY_REASON = {
    None: "saved",
    REASON_CLOSED: "closed",
    REASON_INVALID: "invalid",
    REASON_DUPLICATE: "duplicate",
    REASON_DISABLED: "disabled",
}


def _mypage_business_context(user: CustomUser, db: Session, *, status: str = "") -> dict[str, Any]:
    """사업자번호 화면 문맥. 평문 대신 마스킹된 번호와 확인 상태만 넘긴다."""
    row = get_identity(db, user.id)
    decrypted = get_user_bizno(db, user.id) if row is not None else None
    return {
        "account": _serialize(user),
        "identity_enabled": is_registration_enabled(),
        "has_identity": row is not None,
        "bizno_masked": mask_bizno(decrypted) if decrypted else "",
        "bizno_verified": bool(row.verified) if row is not None else False,
        "bizno_method": row.method if row is not None else "",
        "bizno_verified_at": (
            row.verified_at.strftime("%Y-%m-%d %H:%M")
            if row is not None and row.verified_at is not None
            else ""
        ),
        "notice": _BUSINESS_NOTICES.get(status, ""),
        "business_error": _BUSINESS_ERRORS.get(status, ""),
    }


@router.get("/accounts/mypage/business/", include_in_schema=False)
def mypage_business(
    request: Request,
    status: str = "",
    db: Session = Depends(get_db),
    user: CustomUser | None = Depends(get_current_user),
):
    """로그인 회원이 자기 사업자번호와 확인 상태를 조회합니다."""
    if user is None:
        return _login_redirect(request)
    return _render(
        request,
        "accounts/business_identity.html",
        _mypage_business_context(user, db, status=status),
        user,
        "mypage",
        db=db,
    )


@router.post("/accounts/mypage/business/", include_in_schema=False)
async def mypage_business_submit(
    request: Request,
    db: Session = Depends(get_db),
    user: CustomUser | None = Depends(get_current_user),
):
    """사업자번호 등록·삭제. 항상 로그인 user 행만 쓰고 평문은 응답에 돌려주지 않는다."""
    if user is None:
        return _login_redirect(request)
    await _verify_ssr_csrf(request)
    form_data = parse_qs((await request.body()).decode("utf-8"), keep_blank_values=True)
    action = _form_value(form_data, "action")
    if action == "bizno_delete":
        delete_bizno(db, user.id)
        return RedirectResponse(url=f"{MYPAGE_BUSINESS_URL}?status=deleted", status_code=303)
    if action != "bizno_save":
        raise HTTPException(status_code=400, detail="잘못된 요청입니다.")
    result = register_bizno(
        db,
        user_id=user.id,
        bizno_text=_form_value(form_data, "bizno"),
        now=utcnow(),
    )
    status = _BUSINESS_STATUS_BY_REASON.get(result.reason, "invalid")
    return RedirectResponse(url=f"{MYPAGE_BUSINESS_URL}?status={status}", status_code=303)


def _mypage_edit_default_form(user: CustomUser, db: Session) -> dict[str, Any]:
    """저장된 현재값을 수정 폼 초기값(문자열)으로 만듭니다."""
    profile = me_profile(user=user, db=db)
    company = profile.company
    qualification = profile.qualification
    prefs = get_bid_preferences(db, user.id)
    evaluated_on = qualification.credit_evaluated_on if qualification is not None else None
    return {
        "nickname": user.nickname,
        "email": user.email,
        "company_name": company.company_name if company is not None else "",
        "representative_name": company.representative_name if company is not None else "",
        "address": company.address if company is not None else "",
        "phone": company.phone if company is not None else "",
        "fax": company.fax if company is not None else "",
        "company_email": company.email if company is not None else "",
        "contact_name": company.contact_name if company is not None else "",
        "contact_position": company.contact_position if company is not None else "",
        "contact_department": company.contact_department if company is not None else "",
        "contact_phone": company.contact_phone if company is not None else "",
        "contact_email": company.contact_email if company is not None else "",
        "credit_grade": qualification.credit_grade if qualification is not None else "",
        "credit_evaluated_on": evaluated_on.isoformat() if evaluated_on else "",
        "reputation_items": (qualification.reputation_items if qualification is not None else None),
        "non_price_quant_score": (
            qualification.non_price_quant_score
            if qualification is not None and qualification.non_price_quant_score is not None
            else ""
        ),
        "bid_license_codes": list(prefs.license_codes) if prefs is not None else [],
        "bid_region_code": prefs.region_code if prefs is not None else "",
    }


def _mypage_edit_submitted_form(form_data: dict[str, list[str]]) -> dict[str, Any]:
    """오류 재렌더용으로 제출값을 폼 필드 이름으로 평탄화합니다."""
    company = _company_profile_form(form_data)
    qualification = _qualification_facts_form(form_data)
    return {
        "nickname": _form_value(form_data, "nickname"),
        "email": _form_value(form_data, "email"),
        "company_name": company["company_name"],
        "representative_name": company["representative_name"],
        "address": company["address"],
        "phone": company["phone"],
        "fax": company["fax"],
        "company_email": company["email"],
        "contact_name": company["contact_name"],
        "contact_position": company["contact_position"],
        "contact_department": company["contact_department"],
        "contact_phone": company["contact_phone"],
        "contact_email": company["contact_email"],
        "credit_grade": qualification["credit_grade"],
        "credit_evaluated_on": qualification["credit_evaluated_on"],
        "reputation_items": qualification["reputation_items"],
        "non_price_quant_score": qualification["non_price_quant_score"] or "",
        "bid_license_codes": _bid_license_codes_from_form(form_data),
        "bid_region_code": _form_value(form_data, "bid_region_code"),
    }


# 회사 이메일은 폼에서 company_email, Pydantic 에서 email 이라 이름을 되돌립니다.
_COMPANY_FORM_FIELD_ALIASES = {"email": "company_email"}


def _mypage_edit_errors(exc: ValidationError) -> dict[str, list[str]]:
    """Pydantic 오류를 화면 필드 이름으로 매핑합니다."""
    errors: dict[str, list[str]] = {}
    for item in exc.errors():
        loc = item.get("loc") or ()
        if loc and loc[0] == "company":
            field_name = _COMPANY_FORM_FIELD_ALIASES.get(str(loc[-1]), str(loc[-1]))
        elif loc:
            field_name = str(loc[-1])
        else:
            field_name = "__all__"
        errors.setdefault(field_name, []).append(str(item.get("msg", "입력값을 확인해주세요.")))
    return errors


def _mypage_edit_context(
    user: CustomUser,
    db: Session,
    *,
    form_values: dict[str, Any] | None = None,
    errors: dict[str, list[str]] | None = None,
) -> dict[str, Any]:
    """수정 폼의 렌더 문맥입니다. form_values 가 없으면 저장된 현재값을 씁니다."""
    if form_values is None:
        form_values = _mypage_edit_default_form(user, db)
    errors = errors or {}
    return {
        "account": _serialize(user),
        "form": form_values,
        "errors": errors,
        "non_field_errors": errors.get("__all__", []),
        "credit_grade_choices": CREDIT_GRADE_CHOICES,
        "reputation_fields": build_reputation_fields(form_values),
        "bid_industry_groups": bid_queries.industry_groups_payload(
            form_values.get("bid_license_codes") or []
        ),
        "bid_region_groups": bid_queries.region_groups_payload(),
        "document_extraction_enabled": bool(
            getattr(settings, "DOCUMENT_EXTRACTION_ENABLED", False)
        ),
    }


@router.get("/accounts/mypage/edit/")
def mypage_edit(
    request: Request,
    db: Session = Depends(get_db),
    user: CustomUser | None = Depends(get_current_user),
):
    """로그인 회원이 자기 회원정보를 수정 폼에서 편집합니다. 아이디는 표시만 합니다."""
    if user is None:
        return _login_redirect(request)
    return _render(
        request,
        "accounts/mypage_edit.html",
        _mypage_edit_context(user, db),
        user,
        "mypage",
        db=db,
    )


def _enqueue_bid_preference_warm(user_id: int) -> bool:
    """저장된 관심 조건 하나만 예열하는 Arq 작업을 넣습니다.

    등록 실패로 저장 응답이 실패하면 안 되므로 예외도 False 로 바꿉니다.
    """
    try:
        return _enqueue_arq_job("warm_bid_preference_task", user_id=user_id)
    except Exception:
        logger.warning("관심 조건 예열 작업 등록 실패 (user_id=%s)", user_id, exc_info=True)
        return False


@router.post("/accounts/mypage/edit/")
async def mypage_edit_submit(
    request: Request,
    db: Session = Depends(get_db),
    user: CustomUser | None = Depends(get_current_user),
):
    """SSR 수정 폼을 처리합니다. 성공하면 마이페이지로 돌려보냅니다."""
    if user is None:
        return _login_redirect(request)
    await _verify_ssr_csrf(request)
    form_data = parse_qs((await request.body()).decode("utf-8"))
    payload: dict[str, Any] = {
        "nickname": _form_value(form_data, "nickname"),
        "email": _form_value(form_data, "email"),
        "company": _company_profile_form(form_data),
        "qualification": _qualification_facts_form(form_data),
    }
    try:
        edit_payload = MyPageEditRequest.model_validate(payload)
    except ValidationError as exc:
        # 본문 user_id 류 값은 쓰지 않고 항상 로그인 user 행만 대상으로 합니다.
        response = _render(
            request,
            "accounts/mypage_edit.html",
            _mypage_edit_context(
                user,
                db,
                form_values=_mypage_edit_submitted_form(form_data),
                errors=_mypage_edit_errors(exc),
            ),
            user,
            "mypage",
            db=db,
        )
        response.status_code = 200
        return response
    save_bid_preferences(
        db,
        user.id,
        _bid_license_codes_from_form(form_data),
        _form_value(form_data, "bid_region_code"),
    )
    update_mypage_profile(db, user, edit_payload)
    # 저장이 커밋된 뒤에만 예열을 넣습니다. 다음 10분 주기를 기다리지 않고
    # '내 조건 입찰 중' 을 채우며, 등록 실패는 저장 결과를 바꾸지 않습니다.
    await asyncio.to_thread(_enqueue_bid_preference_warm, user.id)
    return RedirectResponse(url="/accounts/mypage/", status_code=303)


def _register_user_sync(payload: SignUpRequest, response: Response) -> bool:
    db, should_close = open_thread_session()
    try:
        _user, session_issued = register_user(payload, response, db)
        return session_issued
    finally:
        if should_close:
            db.close()


def _reputation_items_from_form(
    form_data: dict[str, list[str]],
) -> dict[str, str] | list[str] | None:
    """SSR 폼의 신인도 입력을 항목별 평점(dict) 또는 구형 코드 목록(list)으로 모읍니다.

    새 화면은 복수 선택지·구간 항목을 reputation_score__<코드> 필드로 보내고, 선택지가
    하나뿐인 항목은 reputation_items 코드로 보냅니다. 새 필드가 하나도 없으면 구형 폼으로
    보고 코드 목록을 그대로 돌려줍니다(단일 선택지 자동 환산은 추천 계산이 담당).
    """
    scored: dict[str, str] = {}
    has_score_fields = False
    for key, values in form_data.items():
        if not key.startswith("reputation_score__"):
            continue
        has_score_fields = True
        code = key[len("reputation_score__") :].strip()
        raw = (values or [""])[0].strip()
        if code and raw:
            scored[code] = raw
    codes = [code for code in (form_data.get("reputation_items") or []) if code]
    if not has_score_fields:
        return codes or None
    ratings: dict[str, str] = dict(scored)
    for code in codes:
        item = find_reputation_item(code)
        if item is not None and len(item.options) == 1:
            ratings[code] = str(item.options[0])
    return ratings or None


def _form_value(form_data: dict[str, list[str]], name: str) -> str:
    """SSR 폼 본문에서 단일 값을 꺼냅니다. 없으면 빈 문자열입니다."""
    return (form_data.get(name) or [""])[0]


def _company_profile_form(form_data: dict[str, list[str]]) -> dict[str, str]:
    """가입·수정 화면이 공유하는 회사·담당자 필드 파싱입니다.

    키는 CompanyProfileRequest 가 받는 이름으로 맞춥니다(회사 이메일은 email).
    """
    return {
        "company_name": _form_value(form_data, "company_name"),
        "representative_name": _form_value(form_data, "representative_name"),
        "address": _form_value(form_data, "address"),
        "phone": _form_value(form_data, "phone"),
        "fax": _form_value(form_data, "fax"),
        "email": _form_value(form_data, "company_email"),
        "contact_name": _form_value(form_data, "contact_name"),
        "contact_position": _form_value(form_data, "contact_position"),
        "contact_department": _form_value(form_data, "contact_department"),
        "contact_phone": _form_value(form_data, "contact_phone"),
        "contact_email": _form_value(form_data, "contact_email"),
    }


def _qualification_facts_form(form_data: dict[str, list[str]]) -> dict[str, Any]:
    """가입·수정 화면이 공유하는 정량 원자료 필드 파싱입니다."""
    return {
        "credit_grade": _form_value(form_data, "credit_grade"),
        "credit_evaluated_on": _form_value(form_data, "credit_evaluated_on"),
        "reputation_items": _reputation_items_from_form(form_data),
        "non_price_quant_score": _form_value(form_data, "non_price_quant_score") or None,
    }


@router.post("/accounts/signup/")
async def signup_submit(request: Request):
    """JavaScript 없이도 원본 SSR 회원가입 폼을 처리합니다."""
    await _verify_ssr_csrf(request)
    form_data = parse_qs((await request.body()).decode("utf-8"))

    def value(name: str) -> str:
        return (form_data.get(name) or [""])[0]

    payload: dict[str, Any] = {
        "username": value("username"),
        "password1": value("password1"),
        "password2": value("password2"),
        "nickname": value("nickname"),
        "email": value("email"),
        "birth_date": value("birth_date"),
        "gender": value("gender"),
        "agree_terms": "agree_terms" in form_data,
        "agree_privacy": "agree_privacy" in form_data,
        "company": _company_profile_form(form_data),
        "qualification": _qualification_facts_form(form_data),
    }

    ip = resolve_client_ip(
        request.client.host if request.client and request.client.host else "",
        request.headers.get("x-forwarded-for"),
    )

    try:
        # 회원가입 제한기는 Redis 를 동기 호출하므로 이벤트 루프 밖으로 넘깁니다.
        await asyncio.to_thread(signup_rate_limiter.check_rate_limit, ip)
        await asyncio.to_thread(signup_rate_limiter.record_attempt, ip)
        signup_payload = SignUpRequest.model_validate(payload)
        response = RedirectResponse(url="/", status_code=303)
        # register_user 는 동기 DB 트랜잭션과 PBKDF2 해싱을 함께 수행합니다.
        session_issued = await asyncio.to_thread(_register_user_sync, signup_payload, response)
        if not session_issued:
            redirect = RedirectResponse(url="/accounts/login/", status_code=303)
            for cookie_header in response.headers.getlist("set-cookie"):
                redirect.headers.append("set-cookie", cookie_header)
            return redirect
        return response
    except ValidationError as exc:
        errors: dict[str, list[str]] = {}
        for item in exc.errors():
            # 중첩 입력(company/qualification)의 오류는 마지막 위치 조각이 필드명입니다.
            loc = item.get("loc") or ("__all__",)
            field_name = str(loc[-1]) if loc else "__all__"
            errors.setdefault(field_name, []).append(str(item.get("msg", "입력값을 확인해주세요.")))
        status_code = 422
        non_field_errors = errors.get("__all__", [])
    except HTTPException as exc:
        errors = {}
        non_field_errors = []
        if exc.status_code == 409:
            errors["username"] = [str(exc.detail)]
        else:
            errors["__all__"] = [str(exc.detail)]
            non_field_errors = [str(exc.detail)]
        status_code = exc.status_code

    # 오류 재렌더 시 제출값을 되돌려 주기 위해 중첩 섹션을 평탄화합니다.
    company_input = payload["company"]
    qualification_input = payload["qualification"]
    render_form_data: dict[str, Any] = {
        key: val
        for key, val in payload.items()
        if key not in ("company", "qualification", "password1", "password2")
    }
    render_form_data.update(company_input)
    render_form_data["company_email"] = company_input["email"]
    render_form_data["contact_email"] = company_input["contact_email"]
    render_form_data.update(
        {key: val for key, val in qualification_input.items() if key != "reputation_items"}
    )
    render_form_data["reputation_items"] = qualification_input["reputation_items"] or []

    render_response = _render(
        request,
        "accounts/signup.html",
        {
            "hide_sidebar": True,
            "form": signup_form(
                data=render_form_data,
                errors=errors,
                non_field_errors=non_field_errors or None,
            ),
        },
        None,
    )
    render_response.status_code = status_code
    return render_response


def _authenticate_and_update_login(username: str, password: str) -> dict[str, Any]:
    """계정 조회, 비밀번호 검증, last_login 갱신을 스레드 내 전용 세션에서 수행합니다.

    check_password 는 PBKDF2 600,000 회로 CPU 를 수백 밀리초 점유합니다.
    조회와 검증을 따로 오프로드하면 왕복이 두 번이라 한 번에 묶습니다.
    반환값은 순수 데이터(dict)이며 ORM 인스턴스는 스레드 경계를 넘지 않습니다.
    """
    db, should_close = open_thread_session()
    try:
        account = db.execute(
            select(CustomUser).where(CustomUser.username == username)
        ).scalar_one_or_none()
        if account is None:
            # 계정이 없어도 더미 해시로 한 번 검증해 응답 시간으로 아이디 존재
            # 여부를 알 수 없게 합니다.
            check_password(password, _DUMMY_PASSWORD_HASH)
            return {"status": "not_found"}
        if not check_password(password, account.password):
            return {"status": "invalid_password"}
        if not account.is_active:
            return {"status": "inactive"}
        if needs_rehash(account.password):
            account.password = rehash_password(password)
        account.last_login = utcnow()
        db.commit()
        return {
            "status": "success",
            "user_id": account.id,
            "username": account.username,
        }
    finally:
        if should_close:
            db.close()


@router.post("/accounts/login/")
async def login_submit(
    request: Request,
    next: str = Query("/"),
):
    """원본 Django LoginView 대응. 실패 시 폼 오류와 함께 같은 화면을 다시 그립니다.

    원본 폼은 application/x-www-form-urlencoded 이므로 표준 라이브러리로 직접
    파싱합니다. Starlette 의 request.form() 은 python-multipart 를 요구하는데,
    신규 의존성 추가는 사전 합의가 필요하므로 회피했습니다.
    """
    await _verify_ssr_csrf(request)
    form_data = parse_qs((await request.body()).decode("utf-8"))
    username = (form_data.get("username") or [""])[0]
    password = (form_data.get("password") or [""])[0]
    # 상한을 넘는 입력은 PBKDF2 를 계산하기 전에 폼 오류로 끝냅니다. API 의
    # LoginRequest max_length 와 같은 값이라 두 경로의 판정이 일치합니다.
    if len(password) > PASSWORD_MAX_LENGTH:
        context = {
            "hide_sidebar": True,
            "form": login_form(
                data={"username": username},
                non_field_errors=["비밀번호가 너무 깁니다."],
            ),
            "next": _safe_next_path(next),
        }
        response = _render(request, "accounts/login.html", context, None)
        response.status_code = 422
        return response
    ip = resolve_client_ip(
        request.client.host if request.client and request.client.host else "",
        request.headers.get("x-forwarded-for"),
    )

    try:
        # 로그인 제한기는 Redis 를 동기 호출하므로 이벤트 루프 밖으로 넘깁니다.
        login_reservation = await asyncio.to_thread(
            login_rate_limiter.check_rate_limit, ip, username
        )
    except HTTPException as exc:
        context = {
            "hide_sidebar": True,
            "form": login_form(
                data={"username": username},
                non_field_errors=[str(exc.detail)],
            ),
            "next": _safe_next_path(next),
        }
        response = _render(request, "accounts/login.html", context, None)
        response.status_code = exc.status_code
        return response

    # 동기 DB 조회와 PBKDF2 검증을 루프 스레드에서 하면 무인증 요청만으로
    # 이벤트 루프를 점유할 수 있습니다.
    auth_result = await asyncio.to_thread(_authenticate_and_update_login, username, password)

    if auth_result["status"] in ("not_found", "invalid_password"):
        await asyncio.to_thread(login_rate_limiter.record_failure, ip, username, login_reservation)
        context = {
            "hide_sidebar": True,
            "form": login_form(
                data={"username": username},
                non_field_errors=["아이디 또는 비밀번호가 올바르지 않습니다."],
            ),
            "next": _safe_next_path(next),
        }
        response = _render(request, "accounts/login.html", context, None)
        response.status_code = 401
        return response

    if auth_result["status"] == "inactive":
        await asyncio.to_thread(login_rate_limiter.record_failure, ip, username, login_reservation)
        context = {
            "hide_sidebar": True,
            "form": login_form(
                data={"username": username},
                non_field_errors=["비활성화된 계정입니다."],
            ),
            "next": _safe_next_path(next),
        }
        response = _render(request, "accounts/login.html", context, None)
        response.status_code = 403
        return response

    await asyncio.to_thread(login_rate_limiter.record_success, ip, username, login_reservation)

    try:
        token = await asyncio.to_thread(
            create_session, auth_result["user_id"], auth_result["username"]
        )
    except SessionStoreUnavailable as exc:
        logger.exception("SSR 로그인 세션 저장 실패")
        raise HTTPException(
            status_code=503,
            detail="세션 저장소를 사용할 수 없습니다. 잠시 후 다시 시도해 주십시오.",
        ) from exc

    redirect = RedirectResponse(url=_safe_next_path(next), status_code=303)
    redirect.set_cookie(
        SESSION_COOKIE_NAME,
        token,
        max_age=SESSION_TTL_SECONDS,
        httponly=True,
        samesite="lax",
        secure=settings.ENVIRONMENT != "development",
    )
    return redirect


@router.post("/accounts/logout/")
async def logout_submit(
    request: Request,
    session_token: str | None = Cookie(None, alias=SESSION_COOKIE_NAME),
):
    """POST 로그아웃만 허용하여 GET 기반 CSRF 로그아웃 통로를 차단합니다.

    저장소 장애 시 서버측 무효화 없이 쿠키만 지우면 복구 후 토큰이 되살아납니다.
    API 경로와 동일하게 503 으로 차단합니다.
    """
    await _verify_ssr_csrf(request)
    try:
        # destroy_session 은 Redis·DB 를 동기 호출하므로 이벤트 루프 밖으로 넘깁니다.
        await asyncio.to_thread(destroy_session, session_token)
    except SessionStoreUnavailable as exc:
        logger.exception("SSR 로그아웃 세션 삭제 실패")
        raise HTTPException(
            status_code=503,
            detail="세션 저장소를 사용할 수 없습니다. 잠시 후 다시 시도해 주십시오.",
        ) from exc
    response = RedirectResponse(url="/accounts/login/", status_code=303)
    response.delete_cookie(SESSION_COOKIE_NAME)
    return response


@router.post("/accounts/mypage/logout-all/")
async def mypage_logout_all(
    request: Request,
    user: CustomUser | None = Depends(get_current_user),
    session_token: str | None = Cookie(None, alias=SESSION_COOKIE_NAME),
):
    """모든 기기의 세션을 무효화하고 로그인 화면으로 보냅니다.

    세대 번호를 1 올리면 현재 세션을 포함한 그 사용자의 모든 세션이 무효가
    됩니다. 저장소 장애 시 일부만 로그아웃된 것처럼 보이지 않도록 503 으로
    차단합니다.
    """
    if user is None:
        return _login_redirect(request)
    await _verify_ssr_csrf(request)
    try:
        # 세대 갱신과 세션 삭제 모두 Redis·DB 를 동기 호출합니다. 로그인 경로와
        # 같은 관례로 이벤트 루프 밖에서 실행합니다.
        await asyncio.to_thread(invalidate_all_sessions, user.id)
        await asyncio.to_thread(destroy_session, session_token)
    except SessionStoreUnavailable as exc:
        logger.exception("전체 로그아웃 세션 무효화 실패")
        raise HTTPException(
            status_code=503,
            detail="세션 저장소를 사용할 수 없습니다. 잠시 후 다시 시도해 주십시오.",
        ) from exc
    response = RedirectResponse(url="/accounts/login/", status_code=303)
    response.delete_cookie(SESSION_COOKIE_NAME)
    return response
