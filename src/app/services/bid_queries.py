"""
src/app/services/bid_queries.py

입찰공고/낙찰결과 목록 조회 (원본 apps/bids/views.py 질의 로직 1:1 이식).
지역 그룹, 정렬 키, 최신 차수, count 없는 offset 페이지네이션을 그대로 보존합니다.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from weakref import WeakKeyDictionary

from sqlalchemy import Integer, and_, case, exists, func, inspect, or_, select, tuple_
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, aliased

from src.app.core.cache import cache
from src.app.core.config import settings
from src.app.core.timeutil import kst_now, utcnow
from src.app.models.attachments import BidAttachmentFile
from src.app.models.bid_restrictions import (
    BidAnnouncementLicenseLimit,
    BidAnnouncementParticipationRegion,
)
from src.app.models.bids import (
    BidAnnouncement,
    BidResult,
    preload_matching_announcements,
)
from src.app.models.demand_institutions import G2BDemandInstitution
from src.app.models.method_reclass import VERDICT_QUALIFICATION, NoticeMethodReclassification
from src.app.services.band_regime_lookup import (
    RegimeKey,
    attachment_regime_key,
    lookup_attachment_regimes,
)
from src.app.services.basis_amounts import attach_base_amount_resolutions
from src.app.services.demand_institutions import describe_contract_regime
from src.app.services.evaluation_rules import (
    BLOCK_CODE_LOCAL_RULE_NOT_FOUND,
    BLOCK_CODE_LOCAL_SERVICE_TYPE_UNRESOLVED,
    BLOCK_CODE_MANUAL_EVALUATION,
    BLOCK_CODE_NON_PRED_PRICE,
    BLOCK_CODE_NOT_SERVC,
    BLOCK_CODE_RANK_PRICE_SCORES,
    BLOCK_CODE_RULE_NOT_FOUND,
    BLOCK_CODE_RULE_REGIME_MISMATCH,
    BLOCK_CODE_RULE_SCOPE_AMBIGUOUS,
    BLOCK_CODE_TECH_SERVICE_MISSING_LWLT,
    METHOD_FAMILY_BY_CODE,
    METHOD_FAMILY_QUALIFICATION,
    METHOD_NAME_PLACEHOLDER,
    METHOD_SOURCE_CODE,
    resolve_evaluation_rule_from_raw_data,
    resolve_method_name,
    rule_for_key,
)
from src.app.services.method_reclass_rules import RULE_VERSION
from src.app.services.method_reclass_store import (
    MethodReclassification,
    ReclassKey,
    lookup_method_reclassifications,
    reclass_verdict_and_rule_key,
)
from src.app.services.prediction_applicability import (
    negotiation_price_prediction,
    resolve_prediction_reference_amount,
    restricted_lowest_price_prediction_badge,
)
from src.ml.model_registry import (
    CATEGORY_DEFAULT_MODELS,
    UNSUPPORTED_CATEGORY_PREDICTION_MESSAGE,
    prediction_supported_for_category,
)

# 매핑을 여기 다시 적으면 모델 교체 때 한쪽만 바뀝니다. 정본은 model_registry 입니다.
DEFAULT_PREDICTION_MODEL_BY_CATEGORY = CATEGORY_DEFAULT_MODELS
DEFAULT_PREDICTION_MODEL = "v25"
DEFAULT_BID_LIST_SORT = "notice"
DEFAULT_RESULT_LIST_SORT = "opening"
DEFAULT_REGION_SORT_RANK = 999
# 나라장터가 취소를 새 차수로 남기는 공고종류명입니다. 행은 지우지 않습니다(G1).
# 공고 탐색 목록과 홈 집계(bid_preferences)가 not_cancelled_clause() 로 함께 씁니다.
CANCELLED_NTCE_KIND = "취소공고"
BID_LIST_SORT_CHOICES = ("notice", "deadline", "amount", "region")
RESULT_LIST_SORT_CHOICES = ("opening", "amount", "rate")
# 금액 구간 필터입니다. 사용자 결정(2026-10-31)의 금액대 4구간과 같은 축이며,
# 금액은 추정가격(presmpt_prce), 없으면 기초금액(base_amount)입니다. 경계값은
# 상위 구간에 들어갑니다(1억 정확히는 '1억~5억'). SQL·Meilisearch 두 경로가
# 이 상수 하나를 같이 쓰므로 경계가 갈라지지 않습니다.
AMOUNT_BAND_CHOICES: tuple[tuple[str, str, int | None, int | None], ...] = (
    ("under_100m", "1억 미만", None, 100_000_000),
    ("100m_500m", "1억~5억", 100_000_000, 500_000_000),
    ("500m_1b", "5억~10억", 500_000_000, 1_000_000_000),
    ("over_1b", "10억 이상", 1_000_000_000, None),
)
AMOUNT_BAND_BOUNDS: dict[str, tuple[int | None, int | None]] = {
    code: (lower, upper) for code, _label, lower, upper in AMOUNT_BAND_CHOICES
}
CONTRACT_FILTER_ALL = ""
CONTRACT_FILTER_EXCLUDE_PRIVATE = "exclude_private"
CONTRACT_FILTER_ONLY_PRIVATE = "only_private"
CONTRACT_FILTER_CHOICES: tuple[tuple[str, str], ...] = (
    (CONTRACT_FILTER_ALL, "전체"),
    (CONTRACT_FILTER_EXCLUDE_PRIVATE, "수의계약 제외"),
    (CONTRACT_FILTER_ONLY_PRIVATE, "수의계약만"),
)
CONTRACT_FILTER_CODES = frozenset(code for code, _label in CONTRACT_FILTER_CHOICES)
# 계약방법명에 이 표기가 있으면 수의계약입니다(소액수의 포함). 수집기는
# G2B cntrctCnclsMthdNm 을 cntrct_mthd_nm 에 그대로 저장합니다.
PRIVATE_CONTRACT_MARKER = "수의"
PAGE_SIZE = 20
# 정렬된 목록의 깊은 offset 은 Meilisearch 에서 깊이에 비례해 비싸집니다.
# 같은 색인(공고 483만 건)에서 공고일 정렬 기준 page 1000 은 12ms, page 5000 은
# 56ms, page 100000 은 1310ms 입니다(2026-08-11 실측). 화면 페이지네이션은
# 이전/다음만 제공하므로 그 깊이는 주소를 직접 고쳐야 닿습니다. 도달 가능한
# 마지막 페이지를 여기서 끊어 비용의 꼬리를 잘라냅니다.
MAX_LIST_PAGE = 1_000
MYSQL_FALLBACK_MAX_EXECUTION_TIME_MS = 5_000
MYSQL_QUERY_TIMEOUT_ERROR_CODE = 3024

logger = logging.getLogger(__name__)

# 목록 검색 결과(검색이 정한 id 목록과 다음 페이지 여부)만 짧게 캐시합니다. 같은
# 검색 조건의 페이지 이동·뒤로 가기·새로고침이 Meilisearch 를 다시 부르지 않게 하려는
# 것이고, 행은 지금처럼 id 로 DB 에서 읽으므로 화면 결과는 달라지지 않습니다.
# 색인 동기화(sync_search_index)가 10분 주기로 돌기 때문에 300초 캐시는 그보다 짧아,
# 새 문서가 늦게 보이는 지연이 최대 5분을 넘지 않습니다. 이 지연은 허용 범위이며
# 명시적 무효화는 두지 않습니다.
SEARCH_RESULT_CACHE_PREFIX = "search_ids:v1:"
SEARCH_RESULT_CACHE_TTL_SECONDS = 300


def _meili_enabled() -> bool:
    return settings.MEILI_ENABLED


BID_REGION_GROUPS = (
    ("특별시", (("seoul", "서울특별시", ("서울특별시", "서울")),)),
    (
        "광역시",
        (
            ("busan", "부산광역시", ("부산광역시", "부산")),
            ("daegu", "대구광역시", ("대구광역시", "대구")),
            ("incheon", "인천광역시", ("인천광역시", "인천")),
            ("gwangju", "광주광역시", ("광주광역시", "광주")),
            ("daejeon", "대전광역시", ("대전광역시", "대전")),
            ("ulsan", "울산광역시", ("울산광역시", "울산")),
        ),
    ),
    ("특별자치시", (("sejong", "세종특별자치시", ("세종특별자치시", "세종")),)),
    (
        "도",
        (
            ("gyeonggi", "경기도", ("경기도", "경기")),
            ("chungbuk", "충청북도", ("충청북도", "충북")),
            ("chungnam", "충청남도", ("충청남도", "충남")),
            ("jeonnam", "전라남도", ("전라남도", "전남")),
            ("gyeongbuk", "경상북도", ("경상북도", "경북")),
            ("gyeongnam", "경상남도", ("경상남도", "경남")),
        ),
    ),
    (
        "특별자치도",
        (
            ("jeju", "제주특별자치도", ("제주특별자치도", "제주")),
            ("gangwon", "강원특별자치도", ("강원특별자치도", "강원도", "강원")),
            ("jeonbuk", "전북특별자치도", ("전북특별자치도", "전라북도", "전북")),
        ),
    ),
)
_BID_REGION_FLAT_CHOICES = [
    item for _group_label, group_items in BID_REGION_GROUPS for item in group_items
]
BID_REGION_CHOICES: list[dict[str, Any]] = [
    {"code": code, "label": label, "aliases": aliases, "rank": rank}
    for rank, (code, label, aliases) in enumerate(_BID_REGION_FLAT_CHOICES, start=1)
]
BID_REGION_BY_CODE = {item["code"]: item for item in BID_REGION_CHOICES}


@dataclass
class OffsetPage:
    """count 쿼리를 발생시키지 않는 페이지 객체 (원본 OffsetPage 동일)."""

    object_list: list
    number: int
    per_page: int
    has_next: bool

    @property
    def has_previous(self) -> bool:
        return self.number > 1

    @property
    def previous_page_number(self) -> int:
        return max(self.number - 1, 1)

    @property
    def next_page_number(self) -> int:
        return self.number + 1

    @property
    def start_index(self) -> int:
        if not self.object_list:
            return 0
        return ((self.number - 1) * self.per_page) + 1

    @property
    def end_index(self) -> int:
        if not self.object_list:
            return 0
        return self.start_index + len(self.object_list) - 1

    def as_dict(self) -> dict[str, Any]:
        return {
            "number": self.number,
            "per_page": self.per_page,
            "has_next": self.has_next,
            "has_previous": self.has_previous,
            "previous_page_number": self.previous_page_number,
            "next_page_number": self.next_page_number,
            "start_index": self.start_index,
            "end_index": self.end_index,
        }


def region_groups_payload() -> list[dict[str, Any]]:
    return [
        {
            "label": group_label,
            "items": [{"code": code, "label": label} for code, label, _aliases in group_items],
        }
        for group_label, group_items in BID_REGION_GROUPS
    ]


def normalize_region_code(region_code: str | None) -> str:
    region_code = (region_code or "").strip()
    return region_code if region_code in BID_REGION_BY_CODE else ""


def normalize_bid_sort(sort_key: str | None) -> str:
    return sort_key if sort_key in BID_LIST_SORT_CHOICES else DEFAULT_BID_LIST_SORT


def normalize_result_sort(sort_key: str | None) -> str:
    return sort_key if sort_key in RESULT_LIST_SORT_CHOICES else DEFAULT_RESULT_LIST_SORT


def normalize_amount_band(amount_band: str | None) -> str:
    """금액 구간 코드를 정규화합니다. 모르는 값은 전체(빈 문자열)입니다."""
    return amount_band if amount_band in AMOUNT_BAND_BOUNDS else ""


def normalize_contract_filter(contract: str | None) -> str:
    """계약방법 필터 코드를 정규화합니다. 모르는 값은 전체(빈 문자열)입니다."""
    return contract if contract in CONTRACT_FILTER_CODES else CONTRACT_FILTER_ALL


def amount_band_bounds(amount_band: str | None) -> tuple[int | None, int | None] | None:
    """금액 구간의 (하한, 상한)을 돌려줍니다. 하한 미만·상한 이상은 제외입니다."""
    return AMOUNT_BAND_BOUNDS.get(normalize_amount_band(amount_band))


def is_private_contract(cntrct_mthd_nm: str | None) -> bool:
    """계약방법명에 '수의'가 들어 있으면 수의계약으로 판정합니다."""
    return PRIVATE_CONTRACT_MARKER in (cntrct_mthd_nm or "")


def filter_amount_value(presmpt_prce: int | None, base_amount: int | None) -> int | None:
    """금액 구간 필터가 쓰는 금액입니다. 추정가격, 없으면 기초금액입니다."""
    return presmpt_prce if presmpt_prce is not None else base_amount


def _announcement_amount_clause(amount_band: str) -> Any:
    bounds = AMOUNT_BAND_BOUNDS[amount_band]
    amount_expr = func.coalesce(BidAnnouncement.presmpt_prce, BidAnnouncement.base_amount)
    clauses = []
    if bounds[0] is not None:
        clauses.append(amount_expr >= bounds[0])
    if bounds[1] is not None:
        clauses.append(amount_expr < bounds[1])
    return and_(*clauses)


def _announcement_contract_clause(contract: str) -> Any:
    if contract == CONTRACT_FILTER_ONLY_PRIVATE:
        return BidAnnouncement.cntrct_mthd_nm.contains(PRIVATE_CONTRACT_MARKER)
    if contract == CONTRACT_FILTER_EXCLUDE_PRIVATE:
        # 계약방법명이 비어 있는 공고도 수의계약은 아니므로 남깁니다. NULL 은
        # NOT LIKE 결과가 NULL 이 되어 그냥 두면 빠지므로 명시적으로 포함합니다.
        return or_(
            BidAnnouncement.cntrct_mthd_nm.is_(None),
            ~BidAnnouncement.cntrct_mthd_nm.contains(PRIVATE_CONTRACT_MARKER),
        )
    return None


def normalize_license_code(lic: str | None) -> str:
    candidate = (lic or "").strip()
    return candidate if len(candidate) == 4 and candidate.isdigit() else ""


# 가격 예측 모델이 학습·평가·승격하는 4개 업종(근로자파견사업, 경비업,
# 건물위생관리업, 직업소개사업)의 확정 면허 코드 매핑입니다.
# 라벨은 조달청 '업종 및 근거법규 내역'(UI-ADOBAA-001R) 공식 표기를 따릅니다.
# 명칭 부분 문자열로 연결하지 않고 코드 묶음으로만 판정합니다. 7740 가축방역위생관리업은
# 별개 업종이라 포함하지 않습니다.
MODEL_INDUSTRY_GROUPS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("dispatch", "근로자파견사업", ("1172",)),
    ("security", "경비업", ("1164", "1167", "1165", "1168", "2775", "1166")),
    ("sanitation", "건물위생관리업", ("1162",)),
    ("job_placement", "직업소개사업", ("5603", "5604", "5601", "5602")),
)
MODEL_INDUSTRY_CODES: tuple[str, ...] = tuple(
    code for _key, _label, codes in MODEL_INDUSTRY_GROUPS for code in codes
)
# 화면·통계·판정 대상은 시설관리(1260, 건물(시설)관리용역)까지 다섯 업종이고, 가격 모델
# 모집단은 MODEL_INDUSTRY_GROUPS 4개 그대로여서 두 목록을 나눕니다.
BID_INDUSTRY_GROUPS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    *MODEL_INDUSTRY_GROUPS,
    ("facility", "시설관리", ("1260",)),
)
BID_INDUSTRY_CODES: tuple[str, ...] = tuple(
    code for _key, _label, codes in BID_INDUSTRY_GROUPS for code in codes
)
BID_INDUSTRY_CODE_SET = frozenset(BID_INDUSTRY_CODES)
# 대상 업종을 모두 고르면 합집합 전체를 넘겨야 하므로 상한은 합집합 크기 이상입니다.
MAX_LICENSE_FILTER_CODES = max(10, len(BID_INDUSTRY_CODES))


def industry_short_names() -> list[str]:
    """화면 문구에 나열할 대상 업종의 짧은 이름입니다('…사업', '…업' 접미를 뗍니다)."""
    return [label.removesuffix("사업").removesuffix("업") for _key, label, _ in BID_INDUSTRY_GROUPS]


def industry_filter_codes(lic: str | None) -> list[str]:
    """업종 선택값을 대상 업종 확정 코드 안으로 좁힌 목록으로 돌려줍니다.

    선택이 없거나 모두 대상 업종 밖이면 대상 업종 전체를 돌려줍니다. 이 값이 목록
    질의의 기본 조건이 되어, 업종 제한 행이 없는 공고는 목록에서 빠집니다.
    """
    selected = [code for code in normalize_license_codes(lic) if code in BID_INDUSTRY_CODE_SET]
    return selected or list(BID_INDUSTRY_CODES)


def industry_groups_payload(selected_codes: Iterable[str] | None = None) -> list[dict[str, Any]]:
    """화면의 업종 선택 위젯이 쓸 그룹 목록입니다."""
    selected = set(selected_codes) if selected_codes is not None else set(BID_INDUSTRY_CODES)
    return [
        {
            "key": key,
            "label": label,
            "codes": list(codes),
            "codes_csv": ",".join(codes),
            "selected": set(codes) <= selected,
        }
        for key, label, codes in BID_INDUSTRY_GROUPS
    ]


def normalize_license_codes(lic: str | None) -> list[str]:
    """쉼표로 구분한 업종 코드를 정규화합니다.

    각 토큰의 앞뒤 공백을 제거해 4자리 숫자만 남기고, 처음 나온 순서를 유지하며
    중복을 제거합니다. 필터 문자열이 비대해지지 않도록 최대 MAX_LICENSE_FILTER_CODES
    개까지만 받습니다.
    """
    codes: list[str] = []
    seen: set[str] = set()
    for token in (lic or "").split(","):
        candidate = token.strip()
        if len(candidate) != 4 or not candidate.isdigit():
            continue
        if candidate in seen:
            continue
        seen.add(candidate)
        codes.append(candidate)
        if len(codes) >= MAX_LICENSE_FILTER_CODES:
            break
    return codes


def license_match_clause(
    license_codes: Iterable[str],
    *,
    bid_ntce_no_column: Any = BidAnnouncement.bid_ntce_no,
    bid_ntce_ord_column: Any = BidAnnouncement.bid_ntce_ord,
) -> Any:
    """업종 코드 중 하나라도 참가자격에 들어 있는 공고만 통과시키는 EXISTS 절입니다.

    공고 탐색 DB 경로와 회원 관심 조건 셈이 같은 정의를 쓰도록 한 곳에 둡니다.
    낙찰 결과 목록처럼 다른 테이블을 기준으로 삼을 때는 잇는 키 열만 바꿔 넘깁니다.
    기본값을 그대로 쓰면 공고 기준 SQL 이 이전과 같습니다.
    """
    like_clauses: list[Any] = []
    for code in license_codes:
        pattern = f"%/{code}%"
        like_clauses.append(BidAnnouncementLicenseLimit.lcns_lmt_nm.like(pattern))
        like_clauses.append(BidAnnouncementLicenseLimit.permsn_indstryty_list.like(pattern))
    return (
        select(1)
        .where(
            BidAnnouncementLicenseLimit.bid_ntce_no == bid_ntce_no_column,
            BidAnnouncementLicenseLimit.bid_ntce_ord == bid_ntce_ord_column,
            or_(*like_clauses),
        )
        .exists()
    )


def industry_code_match_clause(
    *,
    bid_ntce_no_column: Any = BidAnnouncement.bid_ntce_no,
    bid_ntce_ord_column: Any = BidAnnouncement.bid_ntce_ord,
) -> Any:
    """모델 대상 4개 업종 코드가 붙은 공고인지 확인하는 EXISTS 절입니다.

    RAG 낱말 규칙은 제목만 보므로, 코드가 붙은 복합 계약을 잡음으로 잘못 빼지
    않도록 잡음 제외를 면제할 때 이 절을 씁니다. 챗봇 검색 결과와 예비가격 수집
    우선순위가 바뀌지 않게 MODEL_INDUSTRY_GROUPS 를 읽습니다.
    """
    return license_match_clause(
        MODEL_INDUSTRY_CODES,
        bid_ntce_no_column=bid_ntce_no_column,
        bid_ntce_ord_column=bid_ntce_ord_column,
    )


def _region_match_clause(aliases) -> Any:
    clauses = []
    for alias in aliases:
        clauses.append(BidAnnouncement.dminstt_nm.contains(alias))
        clauses.append(BidAnnouncement.ntce_instt_nm.contains(alias))
    return or_(*clauses)


def _result_region_match_clause(aliases) -> Any:
    return or_(*[BidResult.dminstt_nm.contains(alias) for alias in aliases])


def _participation_region_match_clause(region_code: str) -> Any:
    """참가가능지역 행이 선택 지역을 포함하는 공고만 통과시킵니다.

    기존 기관명 기반 지역 필터와 달리 참가가능지역 테이블을 기준으로 봅니다.
    행이 없는 공고는 어떤 지역을 골라도 통과하지 못합니다.
    """
    aliases = BID_REGION_BY_CODE[region_code]["aliases"]
    like_clauses = [
        BidAnnouncementParticipationRegion.prtcpt_psbl_rgn_nm.contains(alias) for alias in aliases
    ]
    return (
        select(1)
        .where(
            BidAnnouncementParticipationRegion.bid_ntce_no == BidAnnouncement.bid_ntce_no,
            BidAnnouncementParticipationRegion.bid_ntce_ord == BidAnnouncement.bid_ntce_ord,
            or_(*like_clauses),
        )
        .exists()
    )


def institution_region_label(dminstt_nm: str | None, ntce_instt_nm: str | None) -> str:
    """수요기관·공고기관명에서 발주처 지역(시·도) 라벨을 찾습니다."""
    text = f"{dminstt_nm or ''} {ntce_instt_nm or ''}"
    for item in BID_REGION_CHOICES:
        if any(alias in text for alias in item["aliases"]):
            return str(item["label"])
    return ""


# 목록 지역 칸의 참가가능 한 줄에 들어가는 글자 수다. 이 안에 끝나는 지역명만
# 그대로 두고, 나머지가 있으면 말줄임을 붙여 행이 아래로 늘지 않게 한다.
PARTICIPATION_REGION_PREVIEW_CHARS = 12


def participation_region_preview(names: Iterable[str]) -> str:
    """참가가능지역을 목록 한 줄용 문자열로 줄입니다."""
    cleaned = list(dict.fromkeys(name.strip() for name in names if name and name.strip()))
    if not cleaned:
        return ""
    shown: list[str] = []
    used = 0
    for name in cleaned:
        extra = len(name) if not shown else len(name) + 2
        if shown and used + extra > PARTICIPATION_REGION_PREVIEW_CHARS:
            break
        shown.append(name)
        used += extra
    if len(shown) == len(cleaned):
        return ", ".join(shown)
    if not shown:
        shown = [cleaned[0]]
    return f"{', '.join(shown)}..."


def load_announcement_region_display(db: Session, bids: Iterable[BidAnnouncement]) -> None:
    """목록 행에 발주처 지역과 참가가능지역 표시값을 붙입니다.

    발주처 지역은 기관명 기반(정렬·표시용)이고, 참가가능지역은 참가가능지역
    테이블에서 읽습니다. 행이 없으면 빈 목록으로 두어 화면이 '참가 지역 제한 정보
    없음' 을 표시할 수 있게 합니다.
    """
    rows = list(bids)
    for bid in rows:
        bid.institution_region = institution_region_label(  # type: ignore[attr-defined]
            bid.dminstt_nm, bid.ntce_instt_nm
        )
        bid.participation_regions = []  # type: ignore[attr-defined]
        bid.participation_region_preview = ""  # type: ignore[attr-defined]

    pairs = {(bid.bid_ntce_no, bid.bid_ntce_ord or "000") for bid in rows}
    if not pairs:
        return

    region_rows = (
        db.execute(
            select(BidAnnouncementParticipationRegion).where(
                tuple_(
                    BidAnnouncementParticipationRegion.bid_ntce_no,
                    BidAnnouncementParticipationRegion.bid_ntce_ord,
                ).in_(pairs)
            )
        )
        .scalars()
        .all()
    )

    def _region_order(row: BidAnnouncementParticipationRegion) -> tuple[int, str, int]:
        sno = row.lmt_sno or ""
        return (int(sno) if sno.isdigit() else 10**9, sno, row.id)

    names_by_key: dict[tuple[str, str], list[str]] = {}
    for row in sorted(region_rows, key=_region_order):
        if not row.prtcpt_psbl_rgn_nm:
            continue
        names_by_key.setdefault((row.bid_ntce_no, row.bid_ntce_ord), []).append(
            row.prtcpt_psbl_rgn_nm
        )

    for bid in rows:
        names = names_by_key.get((bid.bid_ntce_no, bid.bid_ntce_ord or "000"))
        if names:
            regions = list(dict.fromkeys(names))
            bid.participation_regions = regions  # type: ignore[attr-defined]
            bid.participation_region_preview = participation_region_preview(regions)  # type: ignore[attr-defined]


def _region_sort_rank():
    return case(
        *[(_region_match_clause(item["aliases"]), item["rank"]) for item in BID_REGION_CHOICES],
        else_=DEFAULT_REGION_SORT_RANK,
    ).cast(Integer)


def latest_announcement_filter(stmt, *, collected_since: datetime | None = None):
    """공고번호+카테고리별 최신 차수 ID를 한 번만 계산해 결합합니다.

    `collected_since` 를 주면 이번 수집분이 들어 있는 공고번호·카테고리 파티션만
    순위를 매깁니다. 파티션 안의 다른 차수도 그대로 순위 대상이므로, 고르는 행은
    전체를 순위 매긴 뒤 수집일 조건으로 거른 것과 같습니다.
    """
    ranked = select(
        BidAnnouncement.id.label("id"),
        func.row_number()
        .over(
            partition_by=(BidAnnouncement.bid_ntce_no, BidAnnouncement.category),
            order_by=(
                BidAnnouncement.bid_ntce_ord.desc(),
                BidAnnouncement.bid_ntce_dt.desc(),
                BidAnnouncement.collected_at.desc(),
                BidAnnouncement.id.desc(),
            ),
        )
        .label("latest_rank"),
    )
    if collected_since is not None:
        incremental = aliased(BidAnnouncement, name="incremental_ann")
        ranked = ranked.where(
            exists(
                select(1).where(
                    incremental.collected_at >= collected_since,
                    incremental.bid_ntce_no == BidAnnouncement.bid_ntce_no,
                    incremental.category == BidAnnouncement.category,
                )
            )
        )
    ranked_ids = ranked.subquery("latest_ann")
    return stmt.join(ranked_ids, ranked_ids.c.id == BidAnnouncement.id).where(
        ranked_ids.c.latest_rank == 1
    )


def not_cancelled_clause() -> Any:
    """최신 차수가 취소공고인 행을 거르는 조건이다.

    값이 없는 행(NULL)은 유지하고 '취소공고'만 제외합니다. `notin_` 은 SQL 3값 논리로
    NULL 행까지 탈락시키므로 쓰지 않습니다. 재공고·변경공고는 유효하므로 남깁니다.
    공고 탐색 목록, 홈 입찰 중 건수·마감 구간, '내 조건 입찰 중' 건수·목록이 이
    정의 하나를 씁니다. 최신 차수 필터 뒤에 적용해야 이전 차수를 대신 노출하지 않습니다.
    """
    return or_(
        BidAnnouncement.ntce_kind_nm.is_(None),
        BidAnnouncement.ntce_kind_nm != CANCELLED_NTCE_KIND,
    )


def _is_newer_announcement_clause(other, current) -> Any:
    return or_(
        other.bid_ntce_ord > current.bid_ntce_ord,
        and_(
            other.bid_ntce_ord == current.bid_ntce_ord,
            or_(
                and_(other.bid_ntce_dt.is_not(None), current.bid_ntce_dt.is_(None)),
                and_(
                    other.bid_ntce_dt.is_not(None),
                    current.bid_ntce_dt.is_not(None),
                    other.bid_ntce_dt > current.bid_ntce_dt,
                ),
            ),
        ),
        and_(
            other.bid_ntce_ord == current.bid_ntce_ord,
            or_(
                other.bid_ntce_dt == current.bid_ntce_dt,
                and_(other.bid_ntce_dt.is_(None), current.bid_ntce_dt.is_(None)),
            ),
            other.collected_at > current.collected_at,
        ),
        and_(
            other.bid_ntce_ord == current.bid_ntce_ord,
            or_(
                other.bid_ntce_dt == current.bid_ntce_dt,
                and_(other.bid_ntce_dt.is_(None), current.bid_ntce_dt.is_(None)),
            ),
            other.collected_at == current.collected_at,
            other.id > current.id,
        ),
    )


def similar_announcement_latest_filter(stmt):
    """테이블 전체 랭킹 대신 후보 공고를 먼저 좁힌 뒤 동일 그룹 내 최신 차수 존재 여부를 NOT EXISTS로 판정합니다.
    다른 차수에서 기관이 변경된 공고를 배제하는 기존 window 함수의 결과 의미를 완전히 보존합니다.
    """
    newer_ann = aliased(BidAnnouncement)
    has_newer = (
        select(1)
        .where(
            newer_ann.bid_ntce_no == BidAnnouncement.bid_ntce_no,
            newer_ann.category == BidAnnouncement.category,
            _is_newer_announcement_clause(newer_ann, BidAnnouncement),
        )
        .exists()
    )
    return stmt.where(~has_newer)


def latest_announcement_for_instance(db: Session, instance: BidAnnouncement | None):
    if instance is None:
        return None
    latest = (
        db.query(BidAnnouncement)
        .filter(
            BidAnnouncement.bid_ntce_no == instance.bid_ntce_no,
            BidAnnouncement.category == instance.category,
        )
        .order_by(
            BidAnnouncement.bid_ntce_ord.desc(),
            BidAnnouncement.bid_ntce_dt.desc(),
            BidAnnouncement.collected_at.desc(),
            BidAnnouncement.id.desc(),
        )
        .first()
    )
    return latest or instance


def _with_mysql_execution_limit(stmt):
    """MySQL fallback SELECT가 요청 수명보다 오래 실행되지 않게 제한합니다."""
    return stmt.prefix_with(
        f"/*+ MAX_EXECUTION_TIME({MYSQL_FALLBACK_MAX_EXECUTION_TIME_MS}) */",
        dialect="mysql",
    )


def _is_mysql_query_timeout(exc: DBAPIError) -> bool:
    # DBAPI 오류 사유코드는 args[0] 에 담깁니다. 빈 튜플(마이그레이션 실패 등)은
    # args[0] 을 읽지 않도록 bool(args) 로 먼저 걸러내므로 타입은 넓게 둡니다.
    args: tuple[Any, ...] = getattr(exc.orig, "args", ())
    return bool(args) and args[0] == MYSQL_QUERY_TIMEOUT_ERROR_CODE


def _page_beyond_limit(page_number: int) -> OffsetPage:
    """상한 밖 페이지는 검색 백엔드를 부르지 않고 빈 페이지로 끊습니다."""
    return OffsetPage(object_list=[], number=page_number, per_page=PAGE_SIZE, has_next=False)


def _apply_page_limit(page: OffsetPage) -> OffsetPage:
    """마지막 도달 가능 페이지에서 다음 링크를 내려 상한을 화면에 노출합니다."""
    if page.number >= MAX_LIST_PAGE:
        page.has_next = False
    return page


def _with_announcement_basis(db: Session, page: OffsetPage) -> OffsetPage:
    """공고 목록 한 페이지의 기준 금액을 묶음 조회 한 번으로 붙입니다."""
    attach_base_amount_resolutions(db, page.object_list)
    return page


def _paginate_without_count(db: Session, stmt, page_number: int) -> OffsetPage:
    page_number = max(page_number, 1)
    offset = (page_number - 1) * PAGE_SIZE
    stmt = _with_mysql_execution_limit(stmt.offset(offset).limit(PAGE_SIZE + 1))
    try:
        rows = db.execute(stmt).scalars().all()
    except DBAPIError as exc:
        if not _is_mysql_query_timeout(exc):
            raise
        from src.app.services.search_index import SearchBackendUnavailable

        raise SearchBackendUnavailable("MySQL 검색 fallback 실행시간을 초과했습니다.") from exc
    has_next = len(rows) > PAGE_SIZE
    return OffsetPage(
        object_list=list(rows[:PAGE_SIZE]),
        number=page_number,
        per_page=PAGE_SIZE,
        has_next=has_next,
    )


# 적격심사 뱃지 옆에 붙는 '계산 불가' 문구입니다. 뱃지는 적격심사 공고 전체에
# 달고, 점수를 계산할 수 없을 때만 차단 사유별 짧은 문구를 함께 보입니다.
QUALIFICATION_BLOCK_NO_BASE_AMOUNT = "NO_BASE_AMOUNT"
QUALIFICATION_BLOCK_UNKNOWN = "UNKNOWN"
QUALIFICATION_BLOCK_DEFAULT_LABEL = "계산 불가"
QUALIFICATION_BLOCK_LABELS: dict[str, str] = {
    BLOCK_CODE_MANUAL_EVALUATION: "기관 기준·계산 불가",
    QUALIFICATION_BLOCK_NO_BASE_AMOUNT: "예정가격 기준액 없음·계산 불가",
    BLOCK_CODE_NOT_SERVC: "일반용역 아님·계산 불가",
    BLOCK_CODE_NON_PRED_PRICE: "비예가·계산 불가",
    BLOCK_CODE_RANK_PRICE_SCORES: "최고점자 선정·순위별 가격점수",
    BLOCK_CODE_RULE_NOT_FOUND: "별표 미확정·계산 불가",
    BLOCK_CODE_RULE_REGIME_MISMATCH: "공고일 기준 불일치·계산 불가",
    BLOCK_CODE_RULE_SCOPE_AMBIGUOUS: "별표 범위 불명·계산 불가",
    BLOCK_CODE_LOCAL_RULE_NOT_FOUND: "기관 별표 없음·계산 불가",
    BLOCK_CODE_LOCAL_SERVICE_TYPE_UNRESOLVED: "기관 유형 미확정·계산 불가",
    BLOCK_CODE_TECH_SERVICE_MISSING_LWLT: "낙찰하한율 없음·계산 불가",
}


def qualification_block_text(reason_code: str | None) -> str:
    """차단 사유 코드를 뱃지 옆에 붙일 짧은 문구로 바꿉니다."""
    return QUALIFICATION_BLOCK_LABELS.get(reason_code or "", QUALIFICATION_BLOCK_DEFAULT_LABEL)


def is_qualification_announcement(
    bid: BidAnnouncement,
    method_reclass: MethodReclassification | str | None = None,
    method_reclass_rule_key: str | None = None,
) -> bool:
    """이 공고가 적격심사 공고인지 봅니다. 점수 계산 가능 여부와는 별개입니다.

    판정 근거는 셋입니다. 나라장터 낙찰방법 코드가 적격심사 계열이거나, 낙찰방법명의
    계열명에 '적격심사' 가 들어 있거나, 첨부 문구 재분류 판정이 qualification 입니다.
    기관 자체 기준으로 차단되는 공고(MANUAL_EVALUATION)도 적격심사 공고이므로 여기서는
    참이고, 계산 불가 표시는 qualification_calculation_block 이 따로 정합니다.
    """
    method_reclass, _ = reclass_verdict_and_rule_key(method_reclass, method_reclass_rule_key)
    if method_reclass == VERDICT_QUALIFICATION:
        return True
    raw_data = bid.raw_data if isinstance(bid.raw_data, dict) else {}
    code = str(raw_data.get("sucsfbidMthdCd") or "").strip()
    if METHOD_FAMILY_BY_CODE.get(code) == METHOD_FAMILY_QUALIFICATION:
        return True
    method_name, _source, _warnings = resolve_method_name(
        raw_data.get("sucsfbidMthdNm"), raw_data.get("sucsfbidMthdCd")
    )
    # '제한적최저가(낙찰하한율)-...' 처럼 계열명이 알려진 비적격 계열이면 뒤에
    # 적격심사 표기가 붙어도 적격심사 공고로 보지 않습니다.
    family = method_name.split("-", 1)[0].strip() if method_name else ""
    if family in METHOD_FAMILY_BY_CODE.values():
        return family == METHOD_FAMILY_QUALIFICATION
    return "적격심사" in family


def qualification_calculation_block(
    bid: BidAnnouncement,
    attachment_regime: str | None = None,
    method_reclass: MethodReclassification | str | None = None,
    method_reclass_rule_key: str | None = None,
) -> str | None:
    """화면에서 적격심사 계산 지원이 불가하면 사유 코드를, 가능하면 None 을 돌려줍니다.

    규칙 판별이 차단되면 그 차단 코드가 사유이고, 차단되지 않았는데 예정가격 기준액이
    없으면 NO_BASE_AMOUNT 입니다. 예외로 순위별 고정점수형(`price_rank_scores`)은 저장된
    재분류 판정이 그 순위표 규칙 키를 인용하면 화면의 순위별 가격점수 표·목표 총점 기준
    최소 순위/가격점수 계산을 지원하므로 차단하지 않습니다(서버 가격 산식 역산은 하지
    않습니다). DB 를 조회하지 않으므로 목록 한 페이지분이나 검색 문서 생성에 쓸 수
    있습니다.
    """
    method_reclass_value = method_reclass
    _, method_reclass_rule_key = reclass_verdict_and_rule_key(
        method_reclass, method_reclass_rule_key
    )
    raw_data = bid.raw_data if isinstance(bid.raw_data, dict) else {}
    rule = resolve_evaluation_rule_from_raw_data(
        category=bid.category,
        raw_data=raw_data,
        attachment_regime=attachment_regime,
        method_reclass=method_reclass_value,
        method_reclass_rule_key=method_reclass_rule_key,
    )
    if rule.is_blocked:
        if (
            rule.block_reason_code == BLOCK_CODE_RANK_PRICE_SCORES
            and rule.rule is not None
            and rule.rule.price_rank_scores
            and method_reclass_rule_key == rule.rule.rule_id
        ):
            # 저장된 재분류 판정이 순위표 규칙 키를 인용한 공고는 단일 금액 대신 화면에서
            # 순위별 가격점수 표와 목표 총점 기준 최소 순위·가격점수 계산을 지원합니다.
            reference = resolve_prediction_reference_amount(bid)
            if reference is None or reference <= 0:
                return QUALIFICATION_BLOCK_NO_BASE_AMOUNT
            return None
        return rule.block_reason_code or QUALIFICATION_BLOCK_UNKNOWN
    reference = resolve_prediction_reference_amount(bid)
    if reference is None or reference <= 0:
        return QUALIFICATION_BLOCK_NO_BASE_AMOUNT
    return None


def is_qualification_analyzable(
    bid: BidAnnouncement,
    attachment_regime: str | None = None,
    method_reclass: MethodReclassification | str | None = None,
    method_reclass_rule_key: str | None = None,
) -> bool:
    """공고 상세의 적격심사 화면 계산 지원이 가능한지 단건 판정합니다.

    규칙 판별이 차단되지 않고 예정가격 기준액이 있거나, 순위별 고정점수형처럼 화면
    결정 지원 계산을 제공하는 규칙이면 참입니다. DB 를 조회하지 않으므로 목록 한
    페이지분이나 검색 문서 생성에 쓸 수 있습니다. '계산 가능만' qual 필터와 검색 문서의
    qualification_analyzable 이 이 함수 하나를 씁니다. 적격심사 공고 여부(뱃지 대상)는
    is_qualification_announcement 가 따로 정합니다.
    DB 세션이 있는 호출부는 저장된 첨부 판별 갈래와 재분류 판정을 각각
    attachment_regime·method_reclass 로 넘기고, 없는 호출부는 넘기지 않습니다(None).
    재분류 판정이 인용 규칙 키를 함께 가진 경우(또는 method_reclass_rule_key 로
    명시하면) 조달청 별표 고정 판별에 그 키를 넘깁니다.
    """
    return (
        qualification_calculation_block(
            bid,
            attachment_regime,
            method_reclass,
            method_reclass_rule_key,
        )
        is None
    )


def qualification_rank_price_guidance(
    bid: BidAnnouncement,
    attachment_regime: str | None = None,
    method_reclass: MethodReclassification | str | None = None,
    method_reclass_rule_key: str | None = None,
) -> dict[str, Any] | None:
    """순위별 고정 입찰가격 점수형 규칙의 안내 자료를 돌려줍니다.

    최고점자 선정 방식이라 통과점수·낙찰하한율이 없고 가격 산식도 없습니다. 화면은
    하한율·통과 판정 대신 이 함수가 돌려주는 순위별 점수와 원문 위치를 보여 줍니다.
    규칙은 판별 결과에서 먼저 찾고, 없으면 첨부 판정의 규칙 키로 찾습니다. 어느 쪽도
    순위별 점수형이 아니면 None 입니다. DB 를 조회하지 않습니다.
    """
    method_reclass_value = method_reclass
    _, method_reclass_rule_key = reclass_verdict_and_rule_key(
        method_reclass, method_reclass_rule_key
    )
    raw_data = bid.raw_data if isinstance(bid.raw_data, dict) else {}
    resolution = resolve_evaluation_rule_from_raw_data(
        category=bid.category,
        raw_data=raw_data,
        attachment_regime=attachment_regime,
        method_reclass=method_reclass_value,
        method_reclass_rule_key=method_reclass_rule_key,
    )
    rule = resolution.rule
    if rule is None or not rule.price_rank_scores:
        rule = rule_for_key(method_reclass_rule_key)
    if rule is None or not rule.price_rank_scores:
        return None
    return {
        "rule_id": rule.rule_id,
        "table_name": rule.table_name,
        "institution_name": rule.institution_name,
        "description": rule.description,
        "effective_date": rule.effective_date,
        "source": rule.source,
        "award_basis": "최고점자 선정",
        "no_threshold_note": "통과점수·낙찰하한율 없음",
        "scores": [
            {"rank": item.rank, "score": f"{item.score:.1f}"} for item in rule.price_rank_scores
        ],
        "decision_support": {
            "heading": "투찰 순위별 가격점수 표 · 최소 순위/점수 계산",
            "input_note": (
                "다른 업체 가격이 없으면 단일 투찰 금액을 정할 수 없습니다. "
                "내 비가격 점수와 목표 총점을 입력하면 필요한 최소 가격점수와 "
                "상위 순위 한계를 계산합니다."
            ),
            "non_price_label": "내 비가격 점수(기업신뢰도·업무수행능력·사업제안 합계)",
            "target_label": "목표 총점(경쟁 예상 총점 등)",
            "no_threshold_note": (
                "원문에 통과점수가 없어 절대 최소 순위·점수 기준은 없습니다. "
                "입력한 목표 총점에 도달하는 최소 순위와 가격점수만 계산합니다."
            ),
            "initial_result": (
                "내 비가격 점수와 목표 총점을 입력하면 필요한 최소 순위와 "
                "가격점수를 계산합니다. 추천 금액을 지어내지 않습니다."
            ),
        },
    }


def restricted_lowest_price_badge_labels(
    bids: Iterable[BidAnnouncement],
    method_reclassifications: Mapping[ReclassKey, MethodReclassification | str] | None = None,
) -> dict[int, str]:
    """목록에서 제한적최저가(낙030022) AI 예측 표기를 달 공고의 id → 표기 문구입니다.

    상세와 같은 판정 함수를 쓰며, 페이지 단위로 이미 조회한 재분류 매핑만 씁니다.
    """
    reclasses = method_reclassifications or {}
    badges: dict[int, str] = {}
    for bid in bids:
        key = attachment_regime_key(bid)
        verdict, _ = reclass_verdict_and_rule_key(reclasses.get(key))
        label = restricted_lowest_price_prediction_badge(
            bid.raw_data if isinstance(bid.raw_data, dict) else None,
            method_reclass=verdict,
        )
        if label is not None:
            badges[bid.id] = label
    return badges


def qualification_badge_labels(
    bids: Iterable[BidAnnouncement],
    attachment_regimes: Mapping[RegimeKey, str] | None = None,
    method_reclassifications: Mapping[ReclassKey, MethodReclassification | str] | None = None,
) -> dict[int, str | None]:
    """적격심사 뱃지를 달 공고의 id → 계산 불가 문구를 돌려줍니다(계산 가능하면 None).

    적격심사 공고가 아닌 공고는 키에 없으므로, 키의 유무가 뱃지 대상 여부입니다.
    attachment_regimes·method_reclassifications 는 페이지 단위로 한 번만 조회해 넘깁니다.
    """
    regimes = attachment_regimes or {}
    reclasses = method_reclassifications or {}
    labels: dict[int, str | None] = {}
    for bid in bids:
        key = attachment_regime_key(bid)
        method_reclass = reclasses.get(key)
        verdict, rule_key = reclass_verdict_and_rule_key(method_reclass)
        if not is_qualification_announcement(bid, verdict, rule_key):
            continue
        reason = qualification_calculation_block(bid, regimes.get(key), method_reclass, rule_key)
        labels[bid.id] = qualification_block_text(reason) if reason else None
    return labels


def negotiation_price_badge_rates(
    bids: Iterable[BidAnnouncement],
    method_reclassifications: Mapping[ReclassKey, MethodReclassification | str] | None = None,
) -> dict[int, str]:
    """목록에서 가격평가 AI 예측 표기를 달 공고의 id → 가격평가 배점 표기입니다.

    상세와 같은 판정 함수를 쓰며, 재분류 판정은 페이지 단위로 이미 조회한 매핑을 씁니다.
    공고별 추가 질의를 만들지 않습니다.
    """
    reclasses = method_reclassifications or {}
    badges: dict[int, str] = {}
    for bid in bids:
        key = attachment_regime_key(bid)
        verdict, _ = reclass_verdict_and_rule_key(reclasses.get(key))
        notice = negotiation_price_prediction(
            bid.raw_data if isinstance(bid.raw_data, dict) else None,
            method_reclass=verdict,
        )
        if notice is not None:
            badges[bid.id] = notice.price_eval_rate_text
    return badges


def qualification_analyzable_ids(
    bids: Iterable[BidAnnouncement],
    attachment_regimes: Mapping[RegimeKey, str] | None = None,
    method_reclassifications: Mapping[ReclassKey, MethodReclassification | str] | None = None,
) -> set[int]:
    """적격심사 분석이 계산되는 공고의 id 집합입니다. 판정은 단건 함수에 위임합니다.

    attachment_regimes 는 공고 키별 첨부 판별 갈래이며, 없는 공고는 판별 없이 판정합니다.
    method_reclassifications 는 같은 키의 최신 재분류 판정(판정값과 인용 규칙 키)입니다.
    판정값 문자열만 넘기는 기존 매핑도 받습니다.
    """
    regimes = attachment_regimes or {}
    reclasses = method_reclassifications or {}
    analyzable: set[int] = set()
    for bid in bids:
        key = attachment_regime_key(bid)
        method_reclass = reclasses.get(key)
        _, rule_key = reclass_verdict_and_rule_key(method_reclass)
        if is_qualification_analyzable(
            bid,
            regimes.get(key),
            method_reclass,
            rule_key,
        ):
            analyzable.add(bid.id)
    return analyzable


# DB 대체 경로는 판정이 파이썬 함수라 SQL 조건으로 밀어 넣을 수 없어, 정렬 순서대로
# 후보를 훑으며 통과 행을 모읍니다. 후보를 끝까지 훑으면 페이지 하나에 목록 전체를
# 읽게 되므로 스캔 상한을 둡니다. 상한에 닿으면 그때까지 모은 행으로 페이지를 만들고
# 다음 페이지는 없다고 봅니다(개발·테스트 대체 경로라 정확도보다 비용을 우선합니다).
QUALIFICATION_ONLY_CANDIDATE_LIMIT = 5_000
QUALIFICATION_ONLY_CHUNK_SIZE = 200


def _paginate_qualification(
    db: Session, stmt, page_number: int, *, include_blocked: bool = False
) -> OffsetPage:
    """적격심사 공고만 모아 페이지를 만드는 개발·테스트용 DB 대체 경로입니다.

    include_blocked 가 참이면 적격심사 공고 전체(점수 계산이 차단된 공고 포함)이고,
    거짓이면 계산 가능한 공고만입니다. 운영 목록은 Meilisearch 경로를 타므로 이
    함수는 MEILI_ENABLED 가 거짓일 때만 쓰입니다. 정렬 순서대로 후보를
    QUALIFICATION_ONLY_CHUNK_SIZE 행씩 읽으며 판정을 통과한 행을 모으고, 앞 페이지의
    통과 행은 건너뜁니다. 통과 행이 PAGE_SIZE 를 넘으면 다음 페이지가 있다고 표시합니다.
    """
    page_number = max(page_number, 1)
    skip_remaining = (page_number - 1) * PAGE_SIZE
    collected: list[BidAnnouncement] = []
    has_next = False
    scanned = 0
    offset = 0
    while scanned < QUALIFICATION_ONLY_CANDIDATE_LIMIT:
        chunk = _with_mysql_execution_limit(
            stmt.offset(offset).limit(QUALIFICATION_ONLY_CHUNK_SIZE)
        )
        try:
            rows = db.execute(chunk).scalars().all()
        except DBAPIError as exc:
            if not _is_mysql_query_timeout(exc):
                raise
            from src.app.services.search_index import SearchBackendUnavailable

            raise SearchBackendUnavailable("MySQL 검색 fallback 실행시간을 초과했습니다.") from exc
        if not rows:
            break
        scanned += len(rows)
        offset += len(rows)
        attach_base_amount_resolutions(db, rows)
        regimes = lookup_attachment_regimes(db, (attachment_regime_key(row) for row in rows))
        reclasses = lookup_method_reclassifications(
            db, (attachment_regime_key(row) for row in rows)
        )
        for row in rows:
            verdict, rule_key = reclass_verdict_and_rule_key(
                reclasses.get(attachment_regime_key(row))
            )
            if include_blocked:
                matched = is_qualification_announcement(row, verdict, rule_key)
            else:
                matched = is_qualification_analyzable(
                    row, regimes.get(attachment_regime_key(row)), verdict, rule_key
                )
            if not matched:
                continue
            if skip_remaining > 0:
                skip_remaining -= 1
                continue
            if len(collected) >= PAGE_SIZE:
                has_next = True
                break
            collected.append(row)
        if has_next or len(rows) < QUALIFICATION_ONLY_CHUNK_SIZE:
            break
    return OffsetPage(
        object_list=collected, number=page_number, per_page=PAGE_SIZE, has_next=has_next
    )


def _page_from_search_ids(
    db: Session, model, ids: list[int], page_number: int, has_next: bool
) -> OffsetPage:
    if not ids:
        return OffsetPage(object_list=[], number=page_number, per_page=PAGE_SIZE, has_next=False)
    rows = db.execute(select(model).where(model.id.in_(ids))).scalars().all()
    by_id = {row.id: row for row in rows}
    return OffsetPage(
        object_list=[by_id[row_id] for row_id in ids if row_id in by_id],
        number=page_number,
        per_page=PAGE_SIZE,
        has_next=has_next,
    )


def _search_result_cache_key(search_kwargs: Mapping[str, Any]) -> str:
    """검색 조건 전체를 정렬된 JSON 으로 직렬화한 해시 키입니다.

    dataset·검색어·정렬·오프셋·필터가 하나라도 다르면 다른 키가 됩니다. license_codes
    는 순서만 다른 같은 조합이 같은 키가 되도록 정렬합니다.
    """
    payload = dict(search_kwargs)
    codes = payload.get("license_codes")
    if codes:
        payload["license_codes"] = sorted(codes)
    serialized = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
    digest = hashlib.sha256(serialized.encode("utf-8")).hexdigest()
    return f"{SEARCH_RESULT_CACHE_PREFIX}{digest}"


def _read_search_result_cache(key: str) -> tuple[list[int], bool] | None:
    """캐시에 저장된 (id 목록, 다음 페이지 여부)를 돌려줍니다. 없거나 깨졌으면 None.

    캐시 장애는 검색 실패로 이어지면 안 되므로 어떤 예외든 캐시 미스로 취급하고
    경고만 남깁니다.
    """
    try:
        cached = cache.get(key)
    except Exception as exc:
        logger.warning("검색 결과 캐시 조회 실패, 검색으로 진행합니다 (%s): %s", key, exc)
        return None
    if not isinstance(cached, dict):
        return None
    ids = cached.get("ids")
    has_next = cached.get("has_next")
    if not isinstance(ids, list) or not isinstance(has_next, bool):
        return None
    if not all(isinstance(item, int) and not isinstance(item, bool) for item in ids):
        return None
    return ids, has_next


def _write_search_result_cache(key: str, ids: list[int], has_next: bool) -> None:
    """검색 결과를 TTL 동안 저장합니다. 저장 실패는 검색 결과를 막지 않습니다."""
    try:
        cache.set(
            key,
            {"ids": list(ids), "has_next": has_next},
            SEARCH_RESULT_CACHE_TTL_SECONDS,
        )
    except Exception as exc:
        logger.warning("검색 결과 캐시 저장 실패 (%s): %s", key, exc)


def _search_index_page(
    db: Session,
    *,
    model,
    query: str,
    dataset: str,
    category: str | None,
    region: str | None,
    sort: list[str],
    page_number: int,
    license_codes: list[str] | None = None,
    qualification_only: bool = False,
    qualification_include_blocked: bool = False,
    amount_band: str = "",
    contract: str = "",
) -> OffsetPage:
    from src.app.services.search_index import MeiliSearchClient

    search_kwargs: dict[str, Any] = {
        "query": query,
        "dataset": dataset,
        "category": category,
        "region": region,
        "sort": sort,
        "offset": (page_number - 1) * PAGE_SIZE,
        "limit": PAGE_SIZE,
    }
    # 코드 하나면 기존 단일 코드 인자를 그대로 써 검색 필터 문자열을 보존합니다.
    if license_codes:
        if len(license_codes) == 1:
            search_kwargs["license_code"] = license_codes[0]
        else:
            search_kwargs["license_codes"] = license_codes
    # 적격심사 조건은 검색 계층에서 '적격심사 공고만'으로 켜고, 차단 공고 포함 여부를
    # qualification_include_blocked 로 따로 넘깁니다. 계산 가능한 공고만 고를 때는
    # include_blocked 를 넘기지 않아 기존 검색 필터·캐시 키가 그대로 유지됩니다.
    if qualification_only or qualification_include_blocked:
        search_kwargs["qualification_only"] = True
    if qualification_include_blocked:
        search_kwargs["qualification_include_blocked"] = True
    # 비어 있는 필터는 search 인자로 넘기지 않아 기존 검색 조건·캐시 키를 보존합니다.
    if amount_band:
        search_kwargs["amount_band"] = amount_band
    if contract:
        search_kwargs["contract"] = contract
    cache_key = _search_result_cache_key(search_kwargs)
    cached = _read_search_result_cache(cache_key)
    if cached is not None:
        cached_ids, cached_has_next = cached
        return _page_from_search_ids(db, model, cached_ids, page_number, cached_has_next)
    result = MeiliSearchClient().search(**search_kwargs)
    # 검색 백엔드가 실패하면 위에서 예외가 올라오므로 실패 결과는 캐시되지 않습니다.
    _write_search_result_cache(cache_key, result.ids, result.has_next)
    return _page_from_search_ids(db, model, result.ids, page_number, result.has_next)


def _announcement_search_sort(sort_key: str) -> list[str]:
    if sort_key == "deadline":
        return ["bid_clse_dt:asc", "source_id:desc"]
    if sort_key == "amount":
        return ["base_amount:desc", "source_id:desc"]
    if sort_key == "region":
        return ["region_rank:asc", "bid_ntce_dt:desc", "source_id:desc"]
    return ["bid_ntce_dt:desc", "source_id:desc"]


def _result_search_sort(sort_key: str) -> list[str]:
    if sort_key == "amount":
        return ["sucsf_bid_amt:desc", "source_id:desc"]
    if sort_key == "rate":
        return ["sucsf_bid_rate:asc", "source_id:asc"]
    return ["rl_openg_dt:desc", "source_id:desc"]


def list_announcements(
    db: Session,
    *,
    q: str | None = None,
    cat: str | None = None,
    region: str | None = None,
    sort: str | None = None,
    page: int = 1,
    lic: str | None = None,
    qualification_only: bool = False,
    qualification_include_blocked: bool = False,
    amount: str | None = None,
    contract: str | None = None,
) -> OffsetPage:
    region_code = normalize_region_code(region)
    license_codes = normalize_license_codes(lic)
    sort_key = normalize_bid_sort(sort)
    amount_band = normalize_amount_band(amount)
    contract_filter = normalize_contract_filter(contract)
    page_number = max(page, 1)
    query = (q or "").strip()

    if page_number > MAX_LIST_PAGE:
        return _page_beyond_limit(page_number)

    if _meili_enabled():
        return _with_announcement_basis(
            db,
            _apply_page_limit(
                _search_index_page(
                    db,
                    model=BidAnnouncement,
                    query=query,
                    dataset="announcement",
                    category=cat or None,
                    region=region_code or None,
                    license_codes=license_codes or None,
                    qualification_only=qualification_only,
                    qualification_include_blocked=qualification_include_blocked,
                    sort=_announcement_search_sort(sort_key),
                    page_number=page_number,
                    amount_band=amount_band,
                    contract=contract_filter,
                )
            ),
        )

    stmt = select(BidAnnouncement)

    if query:
        # 사용자 검색어의 % 와 _ 는 LIKE 와일드카드이므로 autoescape 로 리터럴 처리합니다.
        # 숫자로만 이루어지거나 하이픈 포함 숫자인 경우 공고번호 전용 검색으로 인덱스 타게 함
        if query.replace("-", "").isdigit():
            stmt = stmt.where(BidAnnouncement.bid_ntce_no.contains(query, autoescape=True))
        else:
            stmt = stmt.where(
                or_(
                    BidAnnouncement.bid_ntce_nm.contains(query, autoescape=True),
                    BidAnnouncement.bid_ntce_no.contains(query, autoescape=True),
                    BidAnnouncement.dminstt_nm.contains(query, autoescape=True),
                )
            )

    if cat:
        stmt = stmt.where(BidAnnouncement.category == cat)

    if region_code:
        stmt = stmt.where(_participation_region_match_clause(region_code))

    if license_codes:
        stmt = stmt.where(license_match_clause(license_codes))

    if amount_band:
        stmt = stmt.where(_announcement_amount_clause(amount_band))

    contract_clause = _announcement_contract_clause(contract_filter)
    if contract_clause is not None:
        stmt = stmt.where(contract_clause)

    # 필터와 무관하게 동일 공고번호·업무구분의 최신 차수만 노출합니다.
    stmt = latest_announcement_filter(stmt)
    # 홈 '더보기'로 이어지는 목록이 이미 취소된 공고를 재공고와 함께 보여주지 않도록
    # 최신 차수가 취소공고인 행은 기본으로 뺍니다. 이전 차수 행은 취소되지 않았더라도
    # 최신 차수 필터에서 이미 빠졌으므로 되살아나지 않습니다.
    stmt = stmt.where(not_cancelled_clause())

    if sort_key == "deadline":
        missing = case((BidAnnouncement.bid_clse_dt.is_(None), 1), else_=0)
        stmt = stmt.order_by(missing, BidAnnouncement.bid_clse_dt, BidAnnouncement.id.desc())
    elif sort_key == "amount":
        missing = case((BidAnnouncement.base_amount.is_(None), 1), else_=0)
        stmt = stmt.order_by(missing, BidAnnouncement.base_amount.desc(), BidAnnouncement.id.desc())
    elif sort_key == "region":
        stmt = stmt.order_by(
            _region_sort_rank(), BidAnnouncement.bid_ntce_dt.desc(), BidAnnouncement.id.desc()
        )
    else:
        stmt = stmt.order_by(BidAnnouncement.bid_ntce_dt.desc(), BidAnnouncement.id.desc())

    if qualification_include_blocked:
        # 적격심사 공고 전체는 업종·계산 가능 여부로 후보를 좁히지 않습니다.
        return _with_announcement_basis(
            db,
            _apply_page_limit(_paginate_qualification(db, stmt, page_number, include_blocked=True)),
        )

    if qualification_only:
        # 적격심사 분석 대상은 용역(Servc) 공고에서만 계산되므로 후보를 먼저 좁힙니다.
        stmt = stmt.where(BidAnnouncement.category == "Servc")
        return _with_announcement_basis(
            db, _apply_page_limit(_paginate_qualification(db, stmt, page_number))
        )

    return _with_announcement_basis(
        db, _apply_page_limit(_paginate_without_count(db, stmt, page_number))
    )


def list_results(
    db: Session,
    *,
    q: str | None = None,
    cat: str | None = None,
    region: str | None = None,
    sort: str | None = None,
    page: int = 1,
    lic: str | None = None,
) -> OffsetPage:
    """낙찰 결과 목록을 대상 업종(파견·경비·위생관리·직업소개·시설관리) 제한 공고로 좁혀 돌려줍니다.

    업종 선택 UI 는 아직 없으므로 `lic` 를 넘기지 않으면 대상 업종 전체가 기본 조건입니다.
    공고 탐색과 달리 업종 제한 행이 없는 결과는 두 경로 모두에서 빠집니다.
    """
    region_code = normalize_region_code(region)
    sort_key = normalize_result_sort(sort)
    page_number = max(page, 1)
    query = (q or "").strip()
    license_codes = industry_filter_codes(lic)

    if page_number > MAX_LIST_PAGE:
        return _page_beyond_limit(page_number)

    if _meili_enabled():
        return _apply_page_limit(
            _search_index_page(
                db,
                model=BidResult,
                query=query,
                dataset="result",
                category=cat or None,
                region=region_code or None,
                license_codes=license_codes,
                sort=_result_search_sort(sort_key),
                page_number=page_number,
            )
        )

    stmt = select(BidResult)

    if query:
        # 사용자 검색어의 % 와 _ 는 LIKE 와일드카드이므로 autoescape 로 리터럴 처리합니다.
        if query.replace("-", "").isdigit():
            stmt = stmt.where(BidResult.bid_ntce_no.contains(query, autoescape=True))
        else:
            stmt = stmt.where(
                or_(
                    BidResult.bid_ntce_nm.contains(query, autoescape=True),
                    BidResult.bid_ntce_no.contains(query, autoescape=True),
                    BidResult.dminstt_nm.contains(query, autoescape=True),
                    BidResult.bidwinnr_nm.contains(query, autoescape=True),
                )
            )

    if cat:
        stmt = stmt.where(BidResult.category == cat)

    if region_code:
        stmt = stmt.where(_result_region_match_clause(BID_REGION_BY_CODE[region_code]["aliases"]))

    stmt = stmt.where(
        license_match_clause(
            license_codes,
            bid_ntce_no_column=BidResult.bid_ntce_no,
            bid_ntce_ord_column=BidResult.bid_ntce_ord,
        )
    )

    if sort_key == "amount":
        stmt = stmt.order_by(BidResult.sucsf_bid_amt.desc(), BidResult.id.desc())
    elif sort_key == "rate":
        stmt = stmt.where(BidResult.sucsf_bid_rate.is_not(None)).order_by(
            BidResult.sucsf_bid_rate, BidResult.id
        )
    else:
        stmt = stmt.order_by(BidResult.rl_openg_dt.desc(), BidResult.id.desc())

    return _apply_page_limit(_paginate_without_count(db, stmt, page_number))


def describe_award_method(raw_data: Any) -> dict[str, Any]:
    """공고 원본 raw_data 에서 낙찰 방법 표기와 출처를 계산합니다.

    원문 이름이 있으면 그대로, '공고서참조'이거나 비어 코드 계열명으로 찾으면 계열명과
    CODE 출처, 원문·코드가 모두 없으면 '-', 그 밖에는 '공고서 참조'를 돌려줍니다.
    DB 없이 시험할 수 있도록 순수 함수로 둡니다.
    """
    if not isinstance(raw_data, dict):
        return {"label": "-", "source": None}
    raw_name = raw_data.get("sucsfbidMthdNm")
    raw_code = raw_data.get("sucsfbidMthdCd")
    name = raw_name if isinstance(raw_name, str) else ""
    code = raw_code if isinstance(raw_code, str) else ""
    label, source, _warnings = resolve_method_name(name or None, code or None)
    if source == METHOD_SOURCE_CODE and label:
        return {"label": label, "source": source}
    if label and label.strip() and label != METHOD_NAME_PLACEHOLDER:
        return {"label": label, "source": source}
    if not name.strip() and not code.strip():
        return {"label": "-", "source": None}
    return {"label": "공고서 참조", "source": None}


RECOMMENDATION_LIMIT = 5
SAME_INSTITUTION_POOL_LIMIT = 200
RECENT_CATEGORY_POOL_LIMIT = 500
RECENT_CATEGORY_WINDOW_DAYS = 30
PAST_SAME_INSTITUTION_POOL_LIMIT = 200
PAST_RELATED_POOL_LIMIT = 1_000
PAST_RELATED_WINDOW_DAYS = 365
PAST_RELATED_MIN_SIMILARITY = 0.5
SAME_INSTITUTION_BONUS = 0.2

# 괄호 안 표기는 사업명이 아니라 표기 부가정보라 유사도 계산에서 뺍니다.
_BRACKET_CONTENT_PATTERN = re.compile(r"\([^)]*\)|\[[^\]]*\]|\{[^}]*\}")
# 2026, 2026년, 2026학년도, 26년 같은 연도 표기를 뺍니다.
_YEAR_PATTERN = re.compile(r"(?:19|20)\d{2}\s*(?:학년도|년도|년)?|\b\d{2}\s*년")
# 1차, 2단계 같은 차수 표기를 뺍니다.
_ORDINAL_PATTERN = re.compile(r"\d+\s*(?:차|단계)")
_TOKEN_PATTERN = re.compile(r"[0-9A-Za-z가-힣]+")
_TITLE_NORMALIZE_PATTERN = re.compile(r"[\s()\[\]{}·,.;:/\-]+")
_GENERIC_NAME_TOKENS = frozenset(
    {
        "용역",
        "공사",
        "구매",
        "구입",
        "입찰",
        "공고",
        "긴급",
        "재공고",
        "위탁",
        "사업",
        "연간",
        "단가",
        "물품",
        "건설",
        "외자",
        "계약",
        "제조",
        "납품",
        "설치",
        "교체",
        "선정",
        "안내",
        "모집",
        "공모",
        "시행",
        "규격",
        "가격",
        "동시",
        "소액",
        "수의",
        "전자",
        "견적",
        "제출",
        "유찰",
        "일반",
        "지역",
        "제한",
        "업체",
        "대행",
    }
)


def announcement_name_tokens(name: str | None) -> set[str]:
    """공고명에서 유사도 비교용 핵심어만 남깁니다.

    괄호 표기, 연도, 차수, 조달 일반어를 빼고 2자 이상 토큰만 남깁니다. 두 목록이
    같은 함수를 공유해야 추천과 과거 사례의 유사도 기준이 어긋나지 않습니다.
    """
    if not name:
        return set()
    text = _BRACKET_CONTENT_PATTERN.sub(" ", str(name))
    text = _YEAR_PATTERN.sub(" ", text)
    text = _ORDINAL_PATTERN.sub(" ", text)
    return {
        token
        for token in _TOKEN_PATTERN.findall(text)
        if len(token) >= 2 and token not in _GENERIC_NAME_TOKENS
    }


def announcement_name_similarity(left: str | None, right: str | None) -> float:
    """두 공고명 핵심어 집합의 겹침 비율(교집합 / 작은 집합 크기)입니다."""
    left_tokens = announcement_name_tokens(left)
    right_tokens = announcement_name_tokens(right)
    if not left_tokens or not right_tokens:
        return 0.0
    return len(left_tokens & right_tokens) / min(len(left_tokens), len(right_tokens))


def _normalized_announcement_title(name: str | None) -> str:
    """공백과 괄호 표기를 지워 같은 제목을 하나로 묶는 키를 만듭니다."""
    text = _BRACKET_CONTENT_PATTERN.sub(" ", str(name or ""))
    return _TITLE_NORMALIZE_PATTERN.sub("", text).casefold()


def _institution_stable_filter(stmt):
    """차수에서 기관이 바뀐 공고 그룹을 후보에서 뺍니다.

    similar_announcement_latest_filter 는 최신 차수만 남기지만, 최신 차수의
    기관이 다른 기관으로 바뀐 경우 그 공고는 원래 기관의 공고가 아닙니다.
    다른 기관까지 후보로 보는 추천 목록에서도 이 의미를 유지합니다.
    """
    other = aliased(BidAnnouncement)
    has_changed_institution = (
        select(1)
        .where(
            other.bid_ntce_no == BidAnnouncement.bid_ntce_no,
            other.category == BidAnnouncement.category,
            other.dminstt_nm.is_not(None),
            other.dminstt_nm != BidAnnouncement.dminstt_nm,
        )
        .exists()
    )
    return stmt.where(~has_changed_institution)


def _open_announcement_query(bid: BidAnnouncement, now: datetime):
    return _institution_stable_filter(
        similar_announcement_latest_filter(
            select(BidAnnouncement).where(
                BidAnnouncement.category == bid.category,
                BidAnnouncement.id != bid.id,
                BidAnnouncement.bid_clse_dt.is_not(None),
                BidAnnouncement.bid_clse_dt >= now,
            )
        ).order_by(BidAnnouncement.bid_ntce_dt.desc(), BidAnnouncement.id.desc())
    )


def _recommended_announcements(
    db: Session, bid: BidAnnouncement, now: datetime
) -> list[BidAnnouncement]:
    """분야가 같고 아직 마감 전인 공고를 공고명 유사도와 기관 일치로 고릅니다."""
    same_institution = (
        _open_announcement_query(bid, now)
        .where(BidAnnouncement.dminstt_nm == bid.dminstt_nm)
        .limit(SAME_INSTITUTION_POOL_LIMIT)
    )
    recent_category = (
        _open_announcement_query(bid, now)
        .where(BidAnnouncement.bid_ntce_dt >= now - timedelta(days=RECENT_CATEGORY_WINDOW_DAYS))
        .limit(RECENT_CATEGORY_POOL_LIMIT)
    )

    scored: dict[int, tuple[BidAnnouncement, float]] = {}
    for row in db.execute(same_institution).scalars().all():
        score = (
            announcement_name_similarity(bid.bid_ntce_nm, row.bid_ntce_nm) + SAME_INSTITUTION_BONUS
        )
        scored[row.id] = (row, score)

    for row in db.execute(recent_category).scalars().all():
        similarity = announcement_name_similarity(bid.bid_ntce_nm, row.bid_ntce_nm)
        if similarity <= 0:
            continue
        score = similarity
        if row.dminstt_nm == bid.dminstt_nm:
            score += SAME_INSTITUTION_BONUS
        current = scored.get(row.id)
        if current is None or score > current[1]:
            scored[row.id] = (row, score)

    ordered = sorted(
        scored.values(),
        key=lambda item: (item[1], item[0].bid_ntce_dt or datetime.min, item[0].id),
        reverse=True,
    )

    picked: list[BidAnnouncement] = []
    seen_titles: set[str] = set()
    for row, _score in ordered:
        title_key = _normalized_announcement_title(row.bid_ntce_nm)
        if title_key and title_key in seen_titles:
            continue
        if title_key:
            seen_titles.add(title_key)
        picked.append(row)
        if len(picked) >= RECOMMENDATION_LIMIT:
            break
    return picked


def _past_result_candidates(db: Session, bid: BidAnnouncement, now: datetime) -> list[BidResult]:
    """같은 분야 낙찰 이력을 고르고, 부족하면 유사한 다른 기관 결과로 채웁니다."""
    same_institution = (
        db.execute(
            select(BidResult)
            .where(
                BidResult.dminstt_nm == bid.dminstt_nm,
                BidResult.category == bid.category,
            )
            .order_by(BidResult.rl_openg_dt.desc(), BidResult.id.desc())
            .limit(PAST_SAME_INSTITUTION_POOL_LIMIT)
        )
        .scalars()
        .all()
    )

    scored = [
        (row, announcement_name_similarity(bid.bid_ntce_nm, row.bid_ntce_nm))
        for row in same_institution
    ]
    scored.sort(
        key=lambda item: (item[1], item[0].rl_openg_dt or datetime.min, item[0].id),
        reverse=True,
    )
    picked: list[tuple[BidResult, str]] = [
        (row, "같은 기관") for row, _score in scored[:RECOMMENDATION_LIMIT]
    ]

    if len(picked) < RECOMMENDATION_LIMIT:
        picked_ids = {row.id for row, _label in picked}
        related_rows = (
            db.execute(
                select(BidResult)
                .where(
                    BidResult.category == bid.category,
                    BidResult.dminstt_nm != bid.dminstt_nm,
                    BidResult.rl_openg_dt.is_not(None),
                    BidResult.rl_openg_dt >= now - timedelta(days=PAST_RELATED_WINDOW_DAYS),
                )
                .order_by(BidResult.rl_openg_dt.desc(), BidResult.id.desc())
                .limit(PAST_RELATED_POOL_LIMIT)
            )
            .scalars()
            .all()
        )

        related = []
        for row in related_rows:
            if row.id in picked_ids:
                continue
            similarity = announcement_name_similarity(bid.bid_ntce_nm, row.bid_ntce_nm)
            if similarity >= PAST_RELATED_MIN_SIMILARITY:
                related.append((row, similarity))
        related.sort(
            key=lambda item: (item[1], item[0].rl_openg_dt or datetime.min, item[0].id),
            reverse=True,
        )
        for row, _score in related:
            picked.append((row, "유사 기관"))
            if len(picked) >= RECOMMENDATION_LIMIT:
                break

    results = []
    for row, label in picked:
        row.institution_match_label = label  # type: ignore[attr-defined]
        results.append(row)
    return results


FOLLOWUP_MATCH_WINDOW_DAYS = 365
FOLLOWUP_CANDIDATE_LIMIT = 300


def _spec_registration_no(raw_data: Any) -> str:
    """raw_data 의 사전규격등록번호(bfSpecRgstNo)를 문자열로 정규화합니다."""
    data = raw_data if isinstance(raw_data, dict) else {}
    return str(data.get("bfSpecRgstNo") or "").strip()


def is_non_pred_price_blocked(bid: BidAnnouncement) -> bool:
    """예정가격 미공개(비예가)로 계산이 차단되는 공고인지 단건 판정합니다."""
    raw_data = bid.raw_data if isinstance(bid.raw_data, dict) else {}
    rule = resolve_evaluation_rule_from_raw_data(category=bid.category, raw_data=raw_data)
    return rule.is_blocked and rule.block_reason_code == BLOCK_CODE_NON_PRED_PRICE


def get_followup_announcements(db: Session, bid: BidAnnouncement) -> list[BidAnnouncement]:
    """비예가(PQ) 공고의 후속 가격입찰 공고를 사전규격등록번호로 찾습니다.

    매칭 키는 raw_data.bfSpecRgstNo 정확 일치 하나만 씁니다. 이름·기관·추정가격
    보조 규칙은 같은 기관이 같은 금액으로 낸 다른 발주를 붙일 수 있어 쓰지 않습니다.
    한 사전규격이 분할 발주되면 후속 공고가 1:N 이 되므로 전부 목록으로 돌려줍니다.

    raw_data 전체를 SQL 로 훑지 않습니다. 같은 수요기관·분야이고 공고일이 현재 공고
    이후 365일 안인 최신 차수 후보만 좁혀 읽고, bfSpecRgstNo 비교는 파이썬에서 합니다.
    비예가 차단이 아닌 공고에서는 질의를 실행하지 않습니다.
    """
    if bid.bid_ntce_dt is None or not is_non_pred_price_blocked(bid):
        return []
    spec_no = _spec_registration_no(bid.raw_data)
    if not spec_no:
        return []

    candidate_stmt = similar_announcement_latest_filter(
        select(BidAnnouncement).where(
            BidAnnouncement.category == bid.category,
            BidAnnouncement.dminstt_nm == bid.dminstt_nm,
            BidAnnouncement.id != bid.id,
            BidAnnouncement.bid_ntce_dt.is_not(None),
            BidAnnouncement.bid_ntce_dt >= bid.bid_ntce_dt,
            BidAnnouncement.bid_ntce_dt
            < bid.bid_ntce_dt + timedelta(days=FOLLOWUP_MATCH_WINDOW_DAYS),
        )
    ).order_by(BidAnnouncement.bid_ntce_dt.desc(), BidAnnouncement.id.desc())

    rows = db.execute(candidate_stmt.limit(FOLLOWUP_CANDIDATE_LIMIT)).scalars().all()
    followups = [row for row in rows if _spec_registration_no(row.raw_data) == spec_no]
    followups.sort(key=lambda row: (row.bid_ntce_dt or datetime.min, row.id))
    return followups


RECLASS_QUOTE_DISPLAY_LIMIT = 200

# 재분류 판정 테이블 존재 여부를 엔진 수명에 묶어 캐시합니다. 운영 DB 에 아직
# 테이블이 없어도 상세가 깨지지 않게 하고, 존재 확인을 요청마다 되풀이하지 않습니다.
_RECLASS_TABLE_PRESENT: WeakKeyDictionary[Any, bool] = WeakKeyDictionary()


def _display_reclass_quote(value: str | None) -> str | None:
    """근거 인용을 상세 화면 길이(200자)로 줄입니다.

    인용 원문에 업체명·사업자번호가 들어갈 수 있지만 본문 마스킹 유틸은 없으므로
    길이만 제한하고, HTML 이스케이프는 템플릿 자동 이스케이프에 맡깁니다.
    """
    text = (value or "").strip()
    if not text:
        return None
    if len(text) <= RECLASS_QUOTE_DISPLAY_LIMIT:
        return text
    return text[:RECLASS_QUOTE_DISPLAY_LIMIT].rstrip() + "..."


def _reclass_table_present(db: Session) -> bool:
    """재분류 판정 테이블 존재 여부를 엔진별로 캐시해 돌려줍니다."""
    bind = db.get_bind()
    engine = getattr(bind, "engine", None) or bind
    if engine in _RECLASS_TABLE_PRESENT:
        return _RECLASS_TABLE_PRESENT[engine]
    try:
        present = inspect(bind).has_table(NoticeMethodReclassification.__tablename__)
    except Exception:
        logger.warning("재분류 판정 테이블 존재 확인에 실패했습니다.", exc_info=True)
        return False
    _RECLASS_TABLE_PRESENT[engine] = present
    return present


def _method_reclass_context(db: Session, bid: BidAnnouncement) -> dict[str, Any] | None:
    """첨부 원문으로 적격심사에 재분류된 공고의 출처·근거를 상세 문맥으로 만듭니다.

    운영 판정 버전의 최신 한 건을 첨부 파일명과 함께 질의 1회로 읽습니다. 재분류
    verdict 가 qualification 일 때만 블록을 만들고, not_qualification·undetermined·
    판정 없음은 None 입니다. rule_key 가 없으면 수동 평가로 안내합니다.
    """
    if not _reclass_table_present(db):
        return None
    model = NoticeMethodReclassification
    stmt = (
        select(
            model.id,
            model.judged_at,
            model.verdict,
            model.rule_key,
            model.standard_name,
            model.standard_issuer,
            model.standard_ref,
            model.quote,
            model.location,
            model.rule_version,
            BidAttachmentFile.file_name,
        )
        .select_from(model)
        .outerjoin(BidAttachmentFile, model.file_id == BidAttachmentFile.id)
        .where(
            model.bid_ntce_no == bid.bid_ntce_no,
            model.bid_ntce_ord == bid.bid_ntce_ord,
            model.category == bid.category,
            model.rule_version == RULE_VERSION,
        )
        .order_by(model.judged_at.desc(), model.id.desc())
        .limit(1)
    )
    try:
        row = db.execute(stmt).first()
    except Exception:
        logger.warning(
            "상세 재분류 근거 조회에 실패해 안내 없이 계속합니다: %s",
            bid.bid_ntce_no,
            exc_info=True,
        )
        return None
    if row is None or row[2] != VERDICT_QUALIFICATION:
        return None
    return {
        "verdict": row[2],
        # rule_key 가 있으면 공고일 판 별표로 자동 계산하고, 없으면 수동 평가입니다.
        "rule_key": row[3],
        "rule_fixed": bool(row[3]),
        "standard_name": row[4],
        "standard_issuer": row[5],
        "standard_ref": row[6],
        "quote": _display_reclass_quote(row[7]),
        "location": row[8],
        "rule_version": row[9],
        "file_name": row[10],
    }


def get_announcement_detail(db: Session, pk: int) -> dict[str, Any] | None:
    """공고 상세 + 비슷한 진행 중 공고 + 같은 분야 과거 낙찰 이력."""
    instance = db.get(BidAnnouncement, pk)
    if instance is None:
        return None

    bid = latest_announcement_for_instance(db, instance)
    raw_data = bid.raw_data if isinstance(bid.raw_data, dict) else {}
    institution_code = str(raw_data.get("dminsttCd") or "").strip()
    institution = db.get(G2BDemandInstitution, institution_code) if institution_code else None

    now = kst_now(utcnow())
    similar_bids = _recommended_announcements(db, bid, now)
    past_results = _past_result_candidates(db, bid, now)
    followup_bids = get_followup_announcements(db, bid)
    attach_base_amount_resolutions(db, [bid, *similar_bids, *followup_bids])

    return {
        "bid": bid,
        "contract_regime": describe_contract_regime(raw_data, bid.cntrct_mthd_nm, institution),
        "award_method": describe_award_method(raw_data),
        "similar_bids": list(similar_bids),
        "past_results": past_results,
        "followup_bids": followup_bids,
        "restrictions": get_announcement_restrictions(db, bid),
        "method_reclass": _method_reclass_context(db, bid),
        "is_negotiation": _is_negotiation(bid),
        "default_prediction_model": DEFAULT_PREDICTION_MODEL_BY_CATEGORY.get(
            bid.category, DEFAULT_PREDICTION_MODEL
        ),
        # 전용 모델이 없는 분야는 화면에서도 투찰가 추천을 감추고 안내만 보여 줍니다.
        # 분야 판정은 model_registry 의 공용 함수가 정본이며, 템플릿에 분야 목록을
        # 두지 않습니다.
        "prediction_supported": prediction_supported_for_category(bid.category),
        "prediction_unsupported_message": UNSUPPORTED_CATEGORY_PREDICTION_MESSAGE,
    }


def _is_negotiation(bid: BidAnnouncement) -> bool:
    raw = bid.raw_data if isinstance(bid.raw_data, dict) else {}
    sucsfbid = str(raw.get("sucsfbidMthdNm") or "")
    cntrct = str(bid.cntrct_mthd_nm or "")
    bid_methd = str(raw.get("bidMethdNm") or "")
    return "협상" in sucsfbid or "협상" in cntrct or "협상" in bid_methd


def _sort_key(value: str | None) -> tuple[int, str]:
    text = value or ""
    return (int(text), text) if text.isdigit() else (10**9, text)


def get_announcement_restrictions(db: Session, bid: BidAnnouncement) -> dict[str, Any]:
    """공고의 면허제한 그룹과 참가가능지역.

    그룹 간 결합 의미(AND/OR)는 확인되지 않아 해석하지 않고 그룹별로 나열합니다.
    수집은 2026-09-14 이후 신규 공고부터라, 과거 공고는 공고 API 의 제한 여부만 남습니다.
    """
    license_rows = (
        db.execute(
            select(BidAnnouncementLicenseLimit).where(
                BidAnnouncementLicenseLimit.bid_ntce_no == bid.bid_ntce_no,
                BidAnnouncementLicenseLimit.bid_ntce_ord == bid.bid_ntce_ord,
            )
        )
        .scalars()
        .all()
    )
    region_rows = (
        db.execute(
            select(BidAnnouncementParticipationRegion).where(
                BidAnnouncementParticipationRegion.bid_ntce_no == bid.bid_ntce_no,
                BidAnnouncementParticipationRegion.bid_ntce_ord == bid.bid_ntce_ord,
            )
        )
        .scalars()
        .all()
    )

    groups: dict[str, list[BidAnnouncementLicenseLimit]] = {}
    for row in sorted(license_rows, key=lambda r: (_sort_key(r.lmt_grp_no), _sort_key(r.lmt_sno))):
        groups.setdefault(row.lmt_grp_no, []).append(row)

    raw = bid.raw_data if isinstance(bid.raw_data, dict) else {}
    industry_limited = (raw.get("indstrytyLmtYn") or "").strip().upper() or None
    collected = bool(license_rows or region_rows)

    uncollected_legacy = False
    if not collected and bid.bid_ntce_dt is not None and bid.bid_clse_dt is not None:
        ntce_dt = (
            bid.bid_ntce_dt.replace(tzinfo=None) if bid.bid_ntce_dt.tzinfo else bid.bid_ntce_dt
        )
        clse_dt = (
            bid.bid_clse_dt.replace(tzinfo=None) if bid.bid_clse_dt.tzinfo else bid.bid_clse_dt
        )
        uncollected_legacy = (ntce_dt < datetime(2025, 7, 1, 0, 0)) and (
            clse_dt >= kst_now(utcnow())
        )

    return {
        "license_groups": [
            {
                "group_no": group_no,
                "licenses": [
                    {"name": row.lcns_lmt_nm, "permitted": row.permsn_indstryty_list}
                    for row in rows
                    if row.lcns_lmt_nm or row.permsn_indstryty_list
                ],
            }
            for group_no, rows in groups.items()
        ],
        "regions": [
            row.prtcpt_psbl_rgn_nm
            for row in sorted(region_rows, key=lambda r: _sort_key(r.lmt_sno))
            if row.prtcpt_psbl_rgn_nm
        ],
        "industry_limited": industry_limited,
        "collected": collected,
        "uncollected_legacy": uncollected_legacy,
    }


def get_result_detail(db: Session, pk: int) -> dict[str, Any] | None:
    """낙찰 상세 + 동일 기관/카테고리 관련 사례 (원본 BidResultDetailView 이식)."""
    result = db.get(BidResult, pk)
    if result is None:
        return None

    related_results = (
        db.query(BidResult)
        .filter(
            and_(
                BidResult.dminstt_nm == result.dminstt_nm,
                BidResult.category == result.category,
                BidResult.id != result.id,
            )
        )
        .order_by(BidResult.rl_openg_dt.desc())
        .limit(5)
        .all()
    )

    # 본건 및 관련 낙찰 공고를 일괄 선채움하여 N+1 질의를 방지합니다.
    preload_matching_announcements(db, [result, *related_results])

    # 낙찰률은 공고 기준금액을 다시 조회해야 나오므로 원본과 달리 property 가
    # 아니라 db 를 받는 메서드입니다. Jinja2 는 속성 접근으로 메서드를 호출하지
    # 않으므로, 템플릿이 쓸 값을 여기서 미리 확정해 붙입니다.
    # DDL 보존을 위해 모델에 비영속 필드를 추가하지 않고 동적 할당합니다.
    result.resolved_winning_rate = result.display_winning_rate(db)  # type: ignore[attr-defined]
    for row in related_results:
        row.resolved_winning_rate = row.display_winning_rate(db)  # type: ignore[attr-defined]

    return {
        "result": result,
        "related_results": related_results,
        "raw_json": result.raw_data,
    }
