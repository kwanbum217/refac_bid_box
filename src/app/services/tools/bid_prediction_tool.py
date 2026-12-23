"""
src/app/services/tools/bid_prediction_tool.py

공고 투찰가 예측 도구 (원본 apps/chatbot/tools/bid_prediction_tool.py 1:1 이식).

A4 교정:
- 비예가 판정을 model_registry.classify_price_decision_method 단일 함수로 통합.
- 도달 불가 재시도 패턴을 제거하고 predict_optimal_price_with_provenance 사용.
- actual_model, fallback_used, fallback_reason 이 실제 예측 모델을 가리키게 한다.
"""

from __future__ import annotations

import re
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from src.app.core import config as app_config
from src.app.models.bids import BidAnnouncement
from src.app.services.basis_amounts import (
    BaseAmountResolution,
    attach_base_amount_resolutions,
    cached_base_amount_resolution,
    format_base_amount_notice,
    register_basis_amount_info,
    resolve_base_amount,
)
from src.app.services.bid_queries import (
    CANCELLED_NTCE_KIND,
    not_cancelled_clause,
    similar_announcement_latest_filter,
)
from src.app.services.method_reclass_store import (
    lookup_method_reclassification_for_bid,
    reclass_verdict_and_rule_key,
)
from src.app.services.prediction_applicability import (
    lowest_bid_floor_terms,
    prediction_not_applicable,
)
from src.ml.dataset import announcement_feature_payload
from src.ml.features import build_feature_dict
from src.ml.institution_history import lookup_institution_stats
from src.ml.model_registry import (
    CATEGORY_DEFAULT_MODELS,
    ModelRegistry,
    PriceDecisionMethod,
    UnsupportedPredictionCategoryError,
    classify_price_decision_method,
    predict_interval,
    predict_optimal_price_with_provenance,
)
from src.ml.prediction_api import apply_lowest_bid_floor
from src.ml.repeat_history import (
    DEFAULT_REPEAT_RATE,
    NO_HISTORY_DAYS,
    lookup_repeat_history,
)

# 정본은 model_registry 입니다.
DEFAULT_MODEL_BY_CATEGORY = CATEGORY_DEFAULT_MODELS

MODEL_ALIASES = {
    "quantum_leap_v25_pro": "quantum_leap_v25_pro",
    "ssh_hist_premium": "ssh_hist_premium",
    "ssh": "ssh_hist_premium",
    "servc_institution_v1": "servc_institution_v1",
    "servc": "servc_institution_v1",
    "v13_hybrid": "v13_hybrid",
    "v13": "v13_hybrid",
    "v25": "v25",
}
KOREAN_LIMIT_WORDS = {
    "한": 1,
    "하나": 1,
    "두": 2,
    "둘": 2,
    "세": 3,
    "셋": 3,
    "네": 4,
    "넷": 4,
    "다섯": 5,
    "여섯": 6,
    "일곱": 7,
    "여덟": 8,
    "아홉": 9,
    "열": 10,
}
MAX_PREDICTION_LIMIT = 10

# raw_data 예산이 "0" 인 건이 섞여 있어 SQL 필터만으로는 요청 건수를 못 채웁니다.
# 여유분을 더 읽고 파이썬에서 최종 판정한 뒤 자릅니다.
CANDIDATE_OVERSAMPLE = 3

# DB 파생 특징의 정의는 features.py 하나입니다(AGENTS.md 6항). 이 도구는 공고 K건을
# 한 번에 예측하므로 같은 기관·같은 조건의 조회가 K번 반복됩니다. 정의를 건드리지
# 않고 중복 조회만 걷어내려고, 한 번의 도구 호출 안에서만 사는 재사용 캐시를 둡니다.
INSTITUTION_FEATURE_KEYS = ("inst_hist_rate", "inst_sample_cnt", "inst_ewm_rate")
REPEAT_FEATURE_KEYS = (
    "is_repeat",
    "repeat_cnt",
    "repeat_hist_rate",
    "repeat_prev_rate",
    "repeat_hist_std",
    "repeat_days_since",
)
# features.py 의 _repeat_features 가 "이력 없음" 일 때 돌려주는 값과 같아야 합니다.
DEFAULT_REPEAT_FEATURES = {
    "is_repeat": 0.0,
    "repeat_cnt": 0.0,
    "repeat_hist_rate": DEFAULT_REPEAT_RATE,
    "repeat_prev_rate": DEFAULT_REPEAT_RATE,
    "repeat_hist_std": 0.0,
    "repeat_days_since": NO_HISTORY_DAYS,
}


def _institution_cache_key(features: dict[str, Any]) -> tuple[Any, ...]:
    """기관 이력 조회 결과를 좌우하는 입력을 원값 그대로 모읍니다.

    lookup_institution_stats 는 기관명 후보 4종 중 첫 값, 업무구분 후보 2종 중 첫
    값, 기준일 후보 3종 중 첫 값으로 조회합니다. 우선순위·정규화·플레이스홀더
    제외 규칙을 여기서 다시 구현하면 정의가 갈리므로, 후보를 전부 넣어 해석
    결과가 같으면 키도 같게 만듭니다. 후보를 넓게 잡는 쪽은 재사용이 줄 뿐
    다른 입력이 같은 값을 받는 일은 없습니다.
    """
    return (
        features.get("dminstt_nm"),
        features.get("order_institution"),
        features.get("ntce_instt_nm"),
        features.get("ntceInsttNm"),
        features.get("category"),
        features.get("category_code"),
        features.get("openg_dt"),
        features.get("bid_clse_dt"),
        features.get("bid_ntce_dt"),
    )


def _repeat_cache_key(features: dict[str, Any]) -> tuple[Any, ...]:
    """재발주 이력 조회 결과를 좌우하는 입력을 원값 그대로 모읍니다.

    lookup_repeat_history 는 기관명 후보 2종, 공고명 후보 2종, 업무구분 후보 2종,
    기준일 후보 2종을 읽고 공고명을 normalize_title 로 정규화해 매칭합니다.
    정규화된 제목 대신 원제목을 키에 넣어, 같은 사업이라도 원문이 다르면
    재사용하지 않습니다(정의를 다시 구현하지 않기 위한 보수적 선택).
    """
    return (
        features.get("dminstt_nm"),
        features.get("ntceInsttNm"),
        features.get("bid_ntce_nm"),
        features.get("bidNtceNm"),
        features.get("category"),
        features.get("category_code"),
        features.get("openg_dt"),
        features.get("bid_ntce_dt"),
    )


class _PredictionFeatureCache:
    """한 번의 도구 호출(execute) 안에서만 사는 DB 파생 특징 재사용 캐시.

    낙찰 이력은 수집으로 계속 바뀌므로 호출 간에 남기지 않습니다. 모듈 전역이나
    lru_cache 로 프로세스 수명 동안 유지하면 낡은 값이 그대로 서빙됩니다.
    """

    def __init__(self, db: Session) -> None:
        self._db = db
        self._institution: dict[tuple[Any, ...], dict[str, float]] = {}
        self._repeat: dict[tuple[Any, ...], dict[str, float]] = {}

    def fill(self, features: dict[str, Any]) -> None:
        """features 에 DB 파생 특징을 제자리에서 채웁니다.

        build_feature_dict 는 이 값들이 이미 있으면 같은 조회를 하지 않습니다
        (features.py 의 None 검사). 조회 결과를 그대로 되돌려 넣으므로 특징 값은
        재사용 여부와 무관하게 같습니다.
        """
        self._fill_institution(features)
        self._fill_repeat(features)

    def _fill_institution(self, features: dict[str, Any]) -> None:
        # features.py 와 같은 조건(셋 중 하나라도 없을 때)에만 조회합니다.
        if all(features.get(key) is not None for key in INSTITUTION_FEATURE_KEYS):
            return
        key = _institution_cache_key(features)
        stats = self._institution.get(key)
        if stats is None:
            stats = lookup_institution_stats(features, self._db)
            self._institution[key] = stats
        for name in INSTITUTION_FEATURE_KEYS:
            if features.get(name) is None:
                features[name] = stats[name]

    def _fill_repeat(self, features: dict[str, Any]) -> None:
        if features.get("is_repeat") is not None:
            return
        key = _repeat_cache_key(features)
        found = self._repeat.get(key)
        if found is None:
            lookup = lookup_repeat_history(features, self._db)
            found = dict(lookup) if lookup is not None else dict(DEFAULT_REPEAT_FEATURES)
            self._repeat[key] = found
        for name in REPEAT_FEATURE_KEYS:
            features[name] = found[name]


def _default_model_for_bid(bid: BidAnnouncement) -> str:
    return DEFAULT_MODEL_BY_CATEGORY.get(bid.category, "v25")


def _resolve_model_id(query: str, model_id: str = "") -> str:
    normalized = f"{model_id} {query}".strip().lower()
    for alias, resolved in MODEL_ALIASES.items():
        if alias in normalized:
            return resolved
    return ""


def coerce_limit(value: Any, query: str = "") -> int:
    try:
        limit = int(value)
    except (TypeError, ValueError):
        limit = 0
    if limit <= 0:
        match = re.search(r"(?<![a-zA-Z])(\d{1,2})\s*(?:개|건)\s*(?:만)?", query)
        if match:
            limit = int(match.group(1))
    if limit <= 0:
        normalized = query.replace(" ", "")
        for word, number in KOREAN_LIMIT_WORDS.items():
            if f"{word}개" in normalized or f"{word}건" in normalized:
                limit = number
                break
    if limit <= 0:
        limit = 1
    return max(1, min(limit, MAX_PREDICTION_LIMIT))


def _build_prediction_features(
    bid: BidAnnouncement,
    db: Session | None = None,
    cache: _PredictionFeatureCache | None = None,
) -> dict[str, Any]:
    """공고 상세 API 와 같은 특징을 만듭니다.

    제도 특징은 raw_data JSON 안에 있어 공고 컬럼만으로는 채울 수 없습니다.
    기관 이력과 재발주 이력은 DB 조회가 필요하므로 db 세션을 넘겨
    build_feature_dict 로 채웁니다.
    원본 키 위에 덮어씁니다. 통째로 갈아끼우면 규칙 기반 구 모델이 쓰는
    title / agency_name / scenario_mode 가 사라집니다.

    두 경로가 다른 특징을 쓰는 것은 AGENTS.md 가 금지한 train/serve skew 입니다.

    cache 가 있으면 호출 범위 안에서 같은 조건의 기관·재발주 이력 조회를 한 번만
    실행하고, 그 결과를 features 에 되돌려 넣어 build_feature_dict 가 같은 조회를
    다시 하지 않게 합니다. 특징 값 자체는 캐시 유무와 무관하게 같습니다.
    """
    # 상세 API(build_serving_features)와 같은 규칙으로 금액 특징은 추정가격을 씁니다.
    # 낙찰률에 곱하는 기준 금액(reference_amount)만 공개 기초금액 -> 예산금액 순입니다.
    resolution = cached_base_amount_resolution(bid) or register_basis_amount_info(bid, None)
    reference_amount = float(resolution.amount or 0)
    presmpt_amount = float(bid.presmpt_prce or 0.0)
    feature_amount = reference_amount if presmpt_amount <= 0 else presmpt_amount
    features = {
        **announcement_feature_payload(bid),
        "title": bid.bid_ntce_nm or "",
        "agency_name": bid.dminstt_nm or bid.ntce_instt_nm or "",
        "scenario_mode": "2",
        "presmpt_prce": feature_amount,
        "presmptPrce": feature_amount,
        "real_budget": feature_amount,
        "bid_ntce_nm": bid.bid_ntce_nm or "",
        "ntce_instt_nm": bid.ntce_instt_nm or "",
        "ntceInsttNm": bid.ntce_instt_nm or "",
        "dminstt_nm": bid.dminstt_nm or "",
        "bidMethdNm": bid.bid_methd_nm or "",
        "cntrctCnclsMthdNm": bid.cntrct_mthd_nm or "",
        "category": bid.category or "",
        "bid_ntce_dt": bid.bid_ntce_dt,
        "bid_clse_dt": bid.bid_clse_dt,
        "openg_dt": bid.openg_dt,
    }
    if cache is not None:
        cache.fill(features)
    merged = {**features, **build_feature_dict(features, db)}
    if app_config.ML_CORE4_FLOOR_MODEL_ENABLED:
        from src.ml.floor_excess_model import (
            CORE4_FLOOR_APPLICABLE_KEY,
            core4_floor_applicable,
        )

        merged[CORE4_FLOOR_APPLICABLE_KEY] = core4_floor_applicable(
            category=bid.category,
            raw_data=bid.raw_data,
            db=db,
            bid_ntce_no=bid.bid_ntce_no,
            bid_ntce_ord=bid.bid_ntce_ord,
        )
    return merged


def _latest_predictable_bids(db: Session, category: str = "", limit: int = 1):
    # 금액이 0 인 공고는 추천 투찰가가 0 원이 되므로 제외하지만, 공개 기초금액
    # 표에만 금액이 있는 공고를 살리려고 SQL 금액 필터를 쓰지 않고 공용 함수로
    # 기준 금액을 정한 뒤 거릅니다.
    stmt = select(BidAnnouncement)
    if category:
        stmt = stmt.where(BidAnnouncement.category == category)
    # 같은 공고의 이전 차수를 후보에 두면 최신 차수 대신 옛 차수로 예측합니다.
    # 목록·상세와 같은 bid_queries 정의로 최신 차수만 남기고, 최신 차수가
    # 취소공고인 번호는 뺍니다(취소 조건을 최신 차수 판정 뒤에 적용).
    stmt = similar_announcement_latest_filter(stmt).where(not_cancelled_clause())
    stmt = stmt.order_by(
        BidAnnouncement.collected_at.desc(),
        BidAnnouncement.bid_ntce_dt.desc(),
        BidAnnouncement.id.desc(),
    ).limit(limit * CANDIDATE_OVERSAMPLE * 10)

    candidates = list(db.execute(stmt).scalars().all())
    resolutions = attach_base_amount_resolutions(db, candidates)
    rows = [
        row
        for row, resolution in zip(candidates, resolutions, strict=True)
        if resolution.amount is not None and resolution.amount > 0
    ]
    return rows[:limit]


def _bid_for_notice_no(
    db: Session, bid_ntce_no: str, category: str = ""
) -> tuple[BidAnnouncement | None, str]:
    """지정 공고번호의 최신 차수 한 건과 판정 사유를 돌려줍니다.

    최신 차수 판정은 목록과 같은 bid_queries 정의를 씁니다. 취소·기준 금액 0 을
    걸러 빈 결과로 만들면 호출자가 "없는 공고" 와 구분할 수 없고, 다른 공고로
    대체할 위험도 생깁니다. 그래서 거르지 않고 사유를 함께 돌려줍니다.
    """
    stmt = select(BidAnnouncement).where(BidAnnouncement.bid_ntce_no == bid_ntce_no)
    if category:
        stmt = stmt.where(BidAnnouncement.category == category)
    latest = (
        db.execute(
            similar_announcement_latest_filter(stmt).order_by(
                BidAnnouncement.bid_ntce_ord.desc(),
                BidAnnouncement.bid_ntce_dt.desc(),
                BidAnnouncement.id.desc(),
            )
        )
        .scalars()
        .first()
    )
    if latest is None:
        return None, "bid_not_found"
    resolution = resolve_base_amount(db, latest)
    if latest.ntce_kind_nm == CANCELLED_NTCE_KIND:
        return latest, "cancelled_latest_order"
    if float(resolution.amount or 0) <= 0:
        return latest, "zero_reference_amount"
    return latest, ""


_TARGET_BID_ERROR_MESSAGES = {
    "bid_not_found": "지정한 공고번호의 공고를 찾지 못했습니다.",
    "cancelled_latest_order": "지정한 공고번호의 최신 차수가 취소공고라 예측할 수 없습니다.",
    "zero_reference_amount": "지정한 공고번호의 예측 기준 금액이 0 이라 예측할 수 없습니다.",
}


def _target_bid_error(
    reason: str,
    *,
    query: str,
    category: str,
    bid_ntce_no: str,
    requested_count: int,
) -> dict[str, Any]:
    """지정 공고를 예측할 수 없을 때 다른 공고로 대체하지 않고 사유를 알립니다."""
    return {
        "status": "error",
        "reason": reason,
        "message": _TARGET_BID_ERROR_MESSAGES[reason],
        "query": query,
        "category": category,
        "bid_ntce_no": bid_ntce_no,
        "requested_count": requested_count,
        "result_count": 0,
    }


def _model_display_name(model_id: str) -> str:
    wrapper = ModelRegistry.get_model(model_id)
    return wrapper.get_display_name() if wrapper else model_id


def _base_resolution_for_bid(
    bid: BidAnnouncement, db: Session | None = None
) -> BaseAmountResolution:
    cached = cached_base_amount_resolution(bid)
    if cached is not None:
        return cached
    if db is not None:
        return resolve_base_amount(db, bid)
    return register_basis_amount_info(bid, None)


def _base_amount_response_fields(
    resolution: BaseAmountResolution, prediction_rate_percent: float | None = None
) -> dict[str, Any]:
    return {
        "base_amount": resolution.amount,
        "base_amount_source": resolution.source,
        "base_amount_is_public_basis": resolution.is_public_basis,
        "base_amount_notice": (
            format_base_amount_notice(resolution, prediction_rate_percent)
            if prediction_rate_percent is not None
            else None
        ),
        "is_unit_price_basis": resolution.is_unit_price,
        "comparison_amount": resolution.comparison_amount,
        "comparison_source": resolution.comparison_source,
        "comparison_label": resolution.comparison_label,
        "unit_price_notice": resolution.unit_price_notice,
    }


def _predict_bid(
    bid: BidAnnouncement,
    requested_model: str,
    db: Session | None = None,
    cache: _PredictionFeatureCache | None = None,
) -> dict[str, Any]:
    """공고 한 건에 대해 투찰가를 예측한다.

    비예가 공고는 낙찰률 모델로 보내지 않고 사유를 반환한다.
    모델 출처는 predict_optimal_price_with_provenance 가 추적하므로
    이 함수에서 별도 재시도를 하지 않는다.
    """
    raw: dict[str, Any] = bid.raw_data if isinstance(bid.raw_data, dict) else {}
    method_reclass = None
    if db is not None:
        method_reclass_row = lookup_method_reclassification_for_bid(db, bid)
        method_reclass, _ = reclass_verdict_and_rule_key(method_reclass_row)
    exemption = prediction_not_applicable(raw, method_reclass=method_reclass)
    resolution = _base_resolution_for_bid(bid, db)
    if exemption is not None:
        reference_amount = float(resolution.amount or 0)
        return {
            "bid": {
                "id": bid.id,
                "bid_ntce_no": bid.bid_ntce_no,
                "bid_ntce_ord": bid.bid_ntce_ord,
                "bid_ntce_nm": bid.bid_ntce_nm or "",
                "dminstt_nm": bid.dminstt_nm or "",
                "ntce_instt_nm": bid.ntce_instt_nm or "",
                "category": bid.category,
                "category_label": bid.category_label,
                "bid_ntce_dt": (bid.bid_ntce_dt.isoformat() if bid.bid_ntce_dt else ""),
                "collected_at": (bid.collected_at.isoformat() if bid.collected_at else ""),
            },
            "model_id": "",
            "model_name": "",
            "requested_model": requested_model,
            "fallback_used": False,
            "fallback_reason": "",
            "reference_amount": int(reference_amount),
            **_base_amount_response_fields(resolution),
            "optimal_price": 0,
            "prediction_rate": 0,
            "skipped": True,
            "method_family": exemption.method_family,
            "skip_reason": (
                f"{exemption.method_family} 공고는 AI 예측가를 산출하지 않습니다. "
                f"{exemption.message}"
            ),
        }

    features = _build_prediction_features(bid, db, cache)

    # 비예가 판정: model_registry.classify_price_decision_method 단일 함수 사용.
    # 명시적 Servc 비예가만 차단하고 missing/unknown/non-Servc는 pass-through 한다.
    method_class = classify_price_decision_method(raw)
    if method_class == PriceDecisionMethod.NON_PREARNG and bid.category == "Servc":
        reference_amount = float(resolution.amount or 0)
        return {
            "bid": {
                "id": bid.id,
                "bid_ntce_no": bid.bid_ntce_no,
                "bid_ntce_ord": bid.bid_ntce_ord,
                "bid_ntce_nm": bid.bid_ntce_nm or "",
                "dminstt_nm": bid.dminstt_nm or "",
                "ntce_instt_nm": bid.ntce_instt_nm or "",
                "category": bid.category,
                "category_label": bid.category_label,
                "bid_ntce_dt": (bid.bid_ntce_dt.isoformat() if bid.bid_ntce_dt else ""),
                "collected_at": (bid.collected_at.isoformat() if bid.collected_at else ""),
            },
            "model_id": "",
            "model_name": "",
            "requested_model": requested_model,
            "fallback_used": False,
            "fallback_reason": "",
            "reference_amount": int(reference_amount),
            **_base_amount_response_fields(resolution),
            "optimal_price": 0,
            "prediction_rate": 0,
            "skipped": True,
            "skip_reason": (
                "비예가 공고는 예정가격을 작성하지 않는 제도라 "
                "낙찰률 기반 투찰가를 산출할 수 없습니다."
            ),
        }

    # predict_optimal_price_with_provenance 를 사용하여 actual_model,
    # fallback_used, fallback_reason 이 실제 예측 모델을 가리키게 한다.
    # 종전의 도달 불가 재시도 패턴(요청 모델 실패 -> 카테고리 기본 모델 재시도)은
    # provenance 함수 내부의 후보 순회와 중복이므로 제거한다.
    try:
        outcome = predict_optimal_price_with_provenance(requested_model, features)
    except UnsupportedPredictionCategoryError as exc:
        # 전용 모델이 없는 분야는 오류가 아니라 안내 대상입니다. 챗봇은 예외를
        # 올리지 않고 공용 문구를 그대로 돌려줍니다.
        reference_amount = float(resolution.amount or 0)
        return {
            "bid": {
                "id": bid.id,
                "bid_ntce_no": bid.bid_ntce_no,
                "bid_ntce_ord": bid.bid_ntce_ord,
                "bid_ntce_nm": bid.bid_ntce_nm or "",
                "dminstt_nm": bid.dminstt_nm or "",
                "ntce_instt_nm": bid.ntce_instt_nm or "",
                "category": bid.category,
                "category_label": bid.category_label,
                "bid_ntce_dt": (bid.bid_ntce_dt.isoformat() if bid.bid_ntce_dt else ""),
                "collected_at": (bid.collected_at.isoformat() if bid.collected_at else ""),
            },
            "model_id": "",
            "model_name": "",
            "requested_model": requested_model,
            "fallback_used": False,
            "fallback_reason": str(exc),
            "reference_amount": int(reference_amount),
            **_base_amount_response_fields(resolution),
            "optimal_price": 0,
            "prediction_rate": 0,
            "skipped": True,
            "skip_reason": str(exc),
        }
    except Exception:
        # 후보 전량 실패 시 챗봇은 오류 대신 사유를 반환한다.
        reference_amount = float(resolution.amount or 0)
        return {
            "bid": {
                "id": bid.id,
                "bid_ntce_no": bid.bid_ntce_no,
                "bid_ntce_ord": bid.bid_ntce_ord,
                "bid_ntce_nm": bid.bid_ntce_nm or "",
                "dminstt_nm": bid.dminstt_nm or "",
                "ntce_instt_nm": bid.ntce_instt_nm or "",
                "category": bid.category,
                "category_label": bid.category_label,
                "bid_ntce_dt": (bid.bid_ntce_dt.isoformat() if bid.bid_ntce_dt else ""),
                "collected_at": (bid.collected_at.isoformat() if bid.collected_at else ""),
            },
            "model_id": "",
            "model_name": "",
            "requested_model": requested_model,
            "fallback_used": True,
            "fallback_reason": "모델 후보 전량 실패",
            "reference_amount": int(reference_amount),
            **_base_amount_response_fields(resolution),
            "optimal_price": 0,
            "prediction_rate": 0,
            "skipped": True,
            "skip_reason": "예측 모델을 사용할 수 없어 투찰가를 산출하지 못했습니다.",
        }

    predicted_rate = outcome.predicted_rate
    actual_model = outcome.actual_model
    model_name = _model_display_name(actual_model)
    if outcome.fallback_used:
        model_name = f"{model_name} (Fallback)"

    reference_amount = float(resolution.amount or 0)
    if predicted_rate < 2.0:
        optimal_price = int(reference_amount * predicted_rate)
        prediction_rate_percent = round(predicted_rate * 100, 4)
    else:
        optimal_price = int(predicted_rate)
        prediction_rate_percent = round(predicted_rate, 4)

    floor_method_code, floor_lwlt_rate = lowest_bid_floor_terms(raw)
    floor_result = apply_lowest_bid_floor(
        method_code=floor_method_code,
        lwlt_rate=floor_lwlt_rate,
        reference_amount=reference_amount,
        predicted_rate_percent=prediction_rate_percent,
        optimal_price=optimal_price,
    )
    optimal_price = floor_result.optimal_price
    prediction_rate_percent = floor_result.prediction_rate

    interval_fields: dict[str, Any] = {}
    from src.ml.floor_excess_model import CORE4_FLOOR_MODEL_ID

    if actual_model == CORE4_FLOOR_MODEL_ID:
        bounds = predict_interval(actual_model, features)
        if bounds is not None:
            low, high, coverage = bounds
            interval_fields = {
                "rate_low": round(low, 4),
                "rate_high": round(high, 4),
                "interval_coverage": coverage,
            }

    return {
        "bid": {
            "id": bid.id,
            "bid_ntce_no": bid.bid_ntce_no,
            "bid_ntce_ord": bid.bid_ntce_ord,
            "bid_ntce_nm": bid.bid_ntce_nm or "",
            "dminstt_nm": bid.dminstt_nm or "",
            "ntce_instt_nm": bid.ntce_instt_nm or "",
            "category": bid.category,
            "category_label": bid.category_label,
            "bid_ntce_dt": bid.bid_ntce_dt.isoformat() if bid.bid_ntce_dt else "",
            "collected_at": bid.collected_at.isoformat() if bid.collected_at else "",
        },
        "model_id": actual_model,
        "model_name": model_name,
        "requested_model": outcome.requested_model,
        "fallback_used": outcome.fallback_used,
        "fallback_reason": outcome.fallback_reason or "",
        "reference_amount": int(reference_amount),
        "optimal_price": optimal_price,
        "prediction_rate": prediction_rate_percent,
        **_base_amount_response_fields(resolution, prediction_rate_percent),
        "floor_applied": floor_result.floor_applied,
        "floor_rate": floor_result.floor_rate,
        "floor_notice": floor_result.notice,
        "floor_interval_notice": floor_result.interval_notice,
        "floor_price_raised": floor_result.price_raised,
        "raw_prediction_rate": floor_result.raw_prediction_rate,
        "raw_optimal_price": floor_result.raw_optimal_price,
        **interval_fields,
    }


def execute(
    *,
    db: Session,
    query: str = "",
    category: str = "",
    model_id: str = "",
    limit: int = 1,
    bid_ntce_no: str = "",
    **_ignored: Any,
) -> dict[str, Any]:
    resolved_limit = coerce_limit(limit, query)
    target_no = (bid_ntce_no or "").strip()
    if target_no:
        # 번호가 지정되면 그 공고의 최신 차수만 예측합니다. limit 이 더 커도
        # 다른 공고를 채워 넣지 않고, 예측할 수 없으면 오류로 알립니다.
        target, reason = _bid_for_notice_no(db, target_no, category)
        if target is None or reason:
            return _target_bid_error(
                reason,
                query=query,
                category=category,
                bid_ntce_no=target_no,
                requested_count=resolved_limit,
            )
        bids = [target]
    else:
        bids = _latest_predictable_bids(db, category, resolved_limit)
    if not bids:
        return {
            "status": "error",
            "message": "예측 가능한 최근 공고를 찾지 못했습니다.",
            "query": query,
            "category": category,
            "requested_count": resolved_limit,
            "result_count": 0,
        }

    first_model = _resolve_model_id(query, model_id) or _default_model_for_bid(bids[0])
    # 캐시 수명은 이 호출 하나입니다. 반환 뒤에는 참조가 사라집니다.
    cache = _PredictionFeatureCache(db)
    predictions = [_predict_bid(bid, first_model, db=db, cache=cache) for bid in bids]
    first_prediction = predictions[0]

    return {
        "status": "success",
        "query": query,
        "requested_count": resolved_limit,
        "result_count": len(predictions),
        "predictions": predictions,
        **first_prediction,
    }
