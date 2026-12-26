"""
src/app/api/v1/evaluations.py

일반용역 적격심사 정량평가 통합 분석 API 및 프로필/스냅샷 CRUD.

| 기능 | 엔드포인트 |
| --- | --- |
| 통합 분석 | POST /api/v1/evaluations/analyze |
| 별표 규칙 메타 | GET /api/v1/evaluations/rules |
| 프로필 목록 | GET /api/v1/evaluations/profiles |
| 프로필 생성 | POST /api/v1/evaluations/profiles |
| 프로필 조회 | GET /api/v1/evaluations/profiles/{profile_id} |
| 프로필 수정 | PUT /api/v1/evaluations/profiles/{profile_id} |
| 프로필 삭제 | DELETE /api/v1/evaluations/profiles/{profile_id} |
| 스냅샷 목록 | GET /api/v1/evaluations/snapshots |
| 스냅샷 저장 | POST /api/v1/evaluations/snapshots |
| 스냅샷 조회 | GET /api/v1/evaluations/snapshots/{snapshot_id} |
| 스냅샷 삭제 | DELETE /api/v1/evaluations/snapshots/{snapshot_id} |

설계 문서: docs/design/servc_qualification_evaluation_design_20260909.md

본 파일은 산식 상수를 하나도 가지지 않습니다. 규칙 판별과 낙찰하한율은 evaluation_rules,
점수 계산과 적격 판정과 역산은 evaluation_scoring, 모델 출처는 predict_price_api 가 정본입니다.
가격배점한도(B)·평점계수(k)·통과점수(T) 는 규칙 레지스트리가 원문으로 확정한 규칙만 선언값을
갖고, 확정하지 못한 규칙은 사용자가 공고문 배점표로 입력합니다. 사용자 입력은 규칙 선언값을
덮어쓰는 용도이며, 선언값도 입력도 없으면 추측 대신 점수 계산만 차단합니다.

차단 코드:
- 규칙 판별 차단 (evaluation_rules): NOT_SERVC, NON_PRED_PRICE, MANUAL_EVALUATION, RULE_NOT_FOUND,
  NEGOTIATION_CONTRACT, TECH_SERVICE_MISSING_LWLT, NOT_QUALIFICATION_METHOD, RULE_REGIME_MISMATCH
- 입력·데이터 부족 차단 (본 파일): MISSING_SCORE_TABLE, PRED_PRICE_UNAVAILABLE,
  QUANT_BAND_UNRESOLVED, LWLT_RATE_UNRESOLVED
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field, replace
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from src.app.api.v1.accounts import get_current_user, require_current_user
from src.app.api.v1.predictions import predict_price_api
from src.app.core.db import get_db
from src.app.core.security import enforce_anonymous_api_quota
from src.app.models.accounts import CustomUser
from src.app.models.bids import BidAnnouncement, BidResult
from src.app.models.company_profiles import AccountQualificationFact
from src.app.models.demand_institutions import G2BDemandInstitution
from src.app.models.evaluations import (
    BidEvaluationEvidence,
    BidEvaluationProfile,
    BidEvaluationSnapshot,
)
from src.app.schemas.evaluations import (
    ContractRegimeDescription,
    CreditGradePayload,
    DispersedBidPayload,
    EvaluationProfileCreate,
    EvaluationProfileResponse,
    EvaluationProfileUpdate,
    EvaluationRecommendRequest,
    EvaluationRecommendResponse,
    EvaluationRequest,
    EvaluationResponse,
    EvaluationSnapshotCreate,
    EvaluationSnapshotResponse,
    EvidenceMetadata,
    FloorMissRiskNotice,
    MemberBidRecommendation,
    NegotiationPricePredictionNotice,
    NegotiationRateDistribution,
    NonPriceScoreItem,
    ParticipantCountStats,
    PredictionNotApplicableNotice,
    PriceCompensation,
    PriceCompensationScenario,
    PriceScenarioConfig,
    QualificationInput,
    QuantScoreBandPayload,
    QuantScoreItemPayload,
    QuantScoreTablePayload,
    RecommendationOverrides,
    RecommendationPrediction,
    RecommendationPriceBounds,
    ReputationItemPayload,
    RestrictedLowestPriceNotice,
    RuleScoreTable,
    ScenarioEvaluationResult,
    WinDistributionPayload,
)
from src.app.schemas.predictions import PredictPriceRequest
from src.app.services.band_regime_lookup import lookup_attachment_regime_for_bid
from src.app.services.basis_amounts import resolve_base_amount
from src.app.services.demand_institutions import (
    classify_contract_regime,
    describe_contract_regime,
    institution_sido,
    is_education_institution,
)
from src.app.services.evaluation_annex9_printed import (
    ANNEX9_AXIS_BASE_RATE,
    ANNEX9_AXIS_MAX_PRICE_SCORE,
    ANNEX9_AXIS_MULTIPLIER,
    ANNEX9_AXIS_PASS_THRESHOLD,
    Annex9Values,
    resolve_annex9_values,
)
from src.app.services.evaluation_flat_zones import (
    FlatZone,
    flat_zone_for,
    pps_axis_side,
    pps_flat_zone_for,
    servc_tech_flat_zone_for,
)
from src.app.services.evaluation_min_price_qualification import (
    MIN_PRICE_SOURCE_HINT,
    min_price_qualification_message,
    min_price_qualification_rule,
)
from src.app.services.evaluation_quant_institution_citation import (
    InstitutionCitationQuantScoreTable,
)

# 앞 단계(조달청) 결과가 남긴 하한율 경고를 인쇄값으로 덮어쓸 때 함께 거릅니다.
from src.app.services.evaluation_quant_local import (
    QUANT_ITEM_REGION,
    QUANT_LIMIT_KIND_FIXED,
    LocalQuantScoreTable,
    apply_notice_facts,
    find_local_credit_grade,
)
from src.app.services.evaluation_recommendation import (
    RATE_SOURCE_MEASURED,
    RATE_SOURCE_THEORETICAL,
    THEORETICAL_RATE_NOTICE,
    NonPriceBreakdown,
    build_non_price_breakdown,
    compute_price_bounds,
    convert_reputation_codes,
    disqualification_status,
    extract_participant_count,
    has_disqualification,
    member_recommended_band,
    member_recommended_price,
    summarize_participant_counts,
    theoretical_rate_range,
)
from src.app.services.evaluation_rules import (
    BLOCK_CODE_LOCAL_RULE_NOT_FOUND,
    BLOCK_CODE_MANUAL_EVALUATION,
    BLOCK_CODE_MIN_PRICE_QUALIFICATION,
    BLOCK_CODE_NOT_QUALIFICATION_METHOD,
    CREDIT_GRADE_SCORES,
    METHOD_FAMILY_BY_CODE,
    METHOD_SOURCE_CODE,
    METHOD_SOURCE_RECLASS,
    POST_20260727_RULES,
    QUANT_BASIS_AGENCY_DOCUMENT_NOT_LOADED,
    QUANT_BASIS_TECH_USER_INPUT,
    QUANT_ITEM_EQUIPMENT,
    QUANT_ITEM_LABOR_PLAN,
    QUANT_ITEM_MANAGEMENT,
    QUANT_ITEM_PERFORMANCE,
    QUANT_ITEM_REPUTATION,
    QUANT_ITEM_TECHNICAL,
    QUANT_LIMIT_KIND_ABSENT,
    QUANT_LIMIT_KIND_RANGE,
    QUANT_LIMIT_KIND_SCORE,
    REPUTATION_INDUSTRIAL_ACCIDENT_MAX_BONUS,
    REPUTATION_ITEM_INDUSTRIAL_ACCIDENT,
    REPUTATION_ITEMS,
    REPUTATION_MAX_BONUS,
    REPUTATION_MAX_PENALTY,
    REPUTATION_OPTION_CHOICE,
    RULE_SCOPE_ALL,
    EvaluationRule,
    PriceBand,
    QuantScoreBand,
    QuantScoreItem,
    QuantScoreTable,
    RuleResolutionResult,
    ScoreParamResolution,
    ThresholdBand,
    _drop_stale_lwlt_warnings,
    credit_score_for_grade,
    demand_agency_credit_deduction,
    extract_contract_regime,
    find_credit_grade,
    find_reputation_item,
    is_servc_tech_qualification,
    local_quant_score_table_for_rule,
    method_name_500m_side,
    quant_score_table_for_rule,
    resolve_evaluation_rule_from_raw_data,
    resolve_method_name,
    resolve_score_params,
    select_quant_band,
)
from src.app.services.evaluation_rules_institution import (
    QUALIFICATION_STANDARD_INSTITUTION_RULES,
)
from src.app.services.evaluation_scoring import (
    InvertRateResult,
    PriceCompensationResult,
    calculate_min_bid_amount,
    calculate_price_score,
    compute_price_ratio,
    evaluate_qualification,
    format_decimal_plain,
    generate_pred_price_scenarios,
    invert_lowest_bid_rate,
    resolve_price_compensation,
)
from src.app.services.evaluation_unit_price import (
    UNIT_PRICE_CEILING,
    UNIT_PRICE_UNRESOLVED_MESSAGE,
)
from src.app.services.floor_miss_risk import build_floor_miss_risk
from src.app.services.home_summary import load_serving_accuracy
from src.app.services.method_reclass_store import (
    MethodReclassification,
    lookup_method_reclassification_for_bid,
    reclass_verdict_and_rule_key,
)
from src.app.services.negotiation_stats import get_negotiation_stats
from src.app.services.prediction_applicability import (
    negotiation_price_prediction,
    negotiation_price_prediction_excluded,
    prediction_not_applicable,
    resolve_prediction_reference_amount,
)
from src.app.services.sajeong_rate_stats import (
    SCOPE_CATEGORY,
    SCOPE_INSTITUTION,
    SCOPE_NONE,
    SCOPE_REGION,
    lookup_sajeong_rate_range,
)
from src.app.services.win_interval_stats import (
    dispersed_band_bounds,
    lookup_win_interval_quantiles,
    user_dispersed_bid,
    win_distribution,
)
from src.ml.institution_history import lookup_institution_stats
from src.ml.model_registry import UNSUPPORTED_CATEGORY_PREDICTION_MESSAGE

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/evaluations", tags=["Evaluations"])


# =============================================================================
# 헬퍼 함수
# =============================================================================

# 규칙 레지스트리는 별표 식별 문자열과 낙찰하한율을 실측으로 확정했고, 가격배점한도(B)·
# 평점계수(k)·통과점수(T) 는 원문 별표 문서로 확정된 규칙만 선언값을 갖습니다. 확정하지
# 못한 규칙은 사용자가 공고문 배점표를 입력하며, 사용자 입력은 규칙 선언값을 덮어씁니다.
# 이 계층은 선언값도 입력도 없는 값을 추측하지 않습니다.
SCORE_TABLE_LABELS: dict[str, str] = {
    "max_price_score": "가격배점한도",
    "multiplier": "평점계수",
    "pass_threshold": "통과점수",  # nosec B105 - 배점표 항목의 한국어 표기이지 비밀번호가 아닙니다
}

# 규칙 판별(도메인)이 아니라 입력·데이터 부족으로 계산을 멈추는 코드입니다.
BLOCK_CODE_MISSING_SCORE_TABLE = "MISSING_SCORE_TABLE"
BLOCK_CODE_PRED_PRICE_UNAVAILABLE = "PRED_PRICE_UNAVAILABLE"
# 적용 별표 배점표에 없는 항목 입력 또는 배점한도 초과를 막는 코드입니다(조용히 자르지 않습니다).
BLOCK_CODE_QUANT_LIMIT_EXCEEDED = "QUANT_LIMIT_EXCEEDED"
BLOCK_CODE_QUANT_ITEM_NOT_IN_TABLE = "QUANT_ITEM_NOT_IN_TABLE"
BLOCK_CODE_QUANT_GRADE_UNKNOWN = "QUANT_GRADE_UNKNOWN"
BLOCK_CODE_QUANT_BAND_UNRESOLVED = "QUANT_BAND_UNRESOLVED"
# LOCAL 시·도 규칙의 정량 배점표가 기관 원문 미반영이라 정량점수 직접 입력이 필요할 때입니다.
BLOCK_CODE_LOCAL_QUANT_REQUIRED = "LOCAL_QUANT_REQUIRED"
# 기술용역 적격심사는 비가격 점수를 공고마다 평가하므로 공고별 입력이 필요할 때입니다.
BLOCK_CODE_TECH_NON_PRICE_REQUIRED = "TECH_NON_PRICE_REQUIRED"
# 구간별로 인쇄된 낙찰하한율이 서로 다른 규칙인데 추정가격을 몰라 구간을 고르지 못했을 때입니다.
BLOCK_CODE_LWLT_RATE_UNRESOLVED = "LWLT_RATE_UNRESOLVED"

QUANT_SOURCE_REGISTRY_TABLE = "REGISTRY_TABLE"
QUANT_SOURCE_USER_INPUT_UNVERIFIED = "USER_INPUT_UNVERIFIED"
QUANT_SOURCE_NONE = "NONE"
QUANT_NOTICE_LOCAL_UNVERIFIED = (
    "정량평가 배점표는 기관 원문 미반영입니다. 입력한 정량점수는 서버가 검증하지 않습니다."
)
QUANT_NOTICE_TECH_UNVERIFIED = (
    "기술용역 비가격 점수는 공고별 사업수행능력평가 등으로 평가됩니다. "
    "입력한 점수는 서버가 검증하지 않습니다."
)
QUANT_NOTICE_LOCAL_DIRECT = "직접 입력한 정량점수는 서버가 검증하지 않습니다."
QUANT_NOTICE_LOCAL_TABLE = "시·도 적격심사 별표의 배점한도와 신용평가등급 점수로 계산했습니다."
QUANT_NOTICE_INSTITUTION_TABLE = "기관 적격심사 별표의 배점한도와 신용평가등급 점수로 계산했습니다."
LOCAL_REPUTATION_SKIPPED_WARNING = (
    "신인도 가점·감점은 입력하지 않아 0점으로 계산했습니다(반영하지 않음)."
)
LOCAL_PPS_REPUTATION_WARNING = (
    "조달청 별표 11 신인도 항목은 시·도 배점표에 없어 적용하지 않았습니다."
)
INSTITUTION_PPS_REPUTATION_WARNING = (
    "조달청 별표 11 신인도 항목은 기관 적격심사 별표에 적용하지 않았습니다."
)
TECH_NON_PRICE_REQUIRED_MESSAGE = (
    "기술용역은 사업수행능력평가 등 비가격 점수를 공고마다 입력해야 통과 금액을 계산합니다."
)
LOCAL_USER_INPUT_SOURCE = "사용자 입력(지자체 기준 미확보)"
# 별표 9(수요기관 지정형) 공고의 원문 인쇄값을 계산에 쓸 때 배점표 근거에 남기는 문구입니다.
ANNEX9_PRINTED_BASIS = "공고 원문 인쇄값(별표 9 수요기관 지정형)"
# 관리규정외 수기심사 공고는 발주기관 자체 심사기준표가 정본이라, 사용자가 그 값을 입력하면
# 가격점수 경로를 열고 결과 근거에 사용자 입력임을 남깁니다.
MANUAL_USER_INPUT_RULE_ID = "SERVC_MANUAL_USER_INPUT"
MANUAL_USER_INPUT_SOURCE = "수기심사 공고: 사용자 입력 기준"
MANUAL_USER_INPUT_NOTICE = f"{MANUAL_USER_INPUT_SOURCE}으로 계산합니다."
MANUAL_INPUT_LABELS: dict[str, str] = {
    "max_price_score": "가격배점한도(B)",
    "multiplier": "평점계수(k)",
    "pass_threshold": "통과점수",  # nosec B105 - 배점표 항목의 한국어 표기이지 비밀번호가 아닙니다
    "base_rate": "기준비율",
}
# 공고에 낙찰하한율이 없으면 하한율을 0 으로 대체하면 최저 투찰금액이 0 으로 노출됩니다.
# 두 사용자 입력 경로는 값을 확정하지 못했다는 사실을 경고로 남기고 금액을 비웁니다.
LWLT_RATE_UNKNOWN_WARNING = (
    "낙찰하한율 미상: 공고에 낙찰하한율이 없어 최저 투찰금액을 계산하지 않았습니다."
)


@dataclass(frozen=True)
class ScoreTable:
    """가격점수 계산 파라미터. B·k·T 는 사용자 입력, 기준비율은 규칙 레지스트리 선언값입니다.

    flat_ratio·flat_score 는 선택된 규칙·구간의 원문 평탄 규정입니다. 평탄 데이터가 없는
    규칙·구간이면 None 이며, 이때 점수·구간 계산은 기존과 완전히 같습니다.
    """

    max_price_score: Decimal
    multiplier: Decimal
    pass_threshold: Decimal
    base_rate: Decimal
    flat_ratio: Decimal | None = None
    flat_score: Decimal | None = None


@dataclass(frozen=True)
class ScenarioPrice:
    """시나리오별 예정가격 입력. 값의 계산은 evaluation_scoring 이 수행합니다."""

    scenario_name: str
    scenario_type: str
    pred_price: Decimal


@dataclass(frozen=True)
class ModelProvenance:
    """predict_price_api 로부터 전달받은 모델 출처."""

    requested_model: str | None
    actual_model: str | None
    fallback_used: bool
    fallback_reason: str | None


def _get_bid_or_404(db: Session, bid_id: int) -> BidAnnouncement:
    """공고 조회 또는 404."""
    bid = db.get(BidAnnouncement, bid_id)
    if bid is None:
        raise HTTPException(status_code=404, detail="공고를 찾을 수 없습니다.")
    return bid


def _get_profile_or_404(db: Session, profile_id: int, user_id: int) -> BidEvaluationProfile:
    """본인 소유 프로필 조회 또는 404 (타 사용자 자원 접근 차단)."""
    profile = db.get(BidEvaluationProfile, profile_id)
    if profile is None or profile.user_id != user_id:
        raise HTTPException(status_code=404, detail="프로필을 찾을 수 없습니다.")
    return profile


def _get_snapshot_or_404(db: Session, snapshot_id: int, user_id: int) -> BidEvaluationSnapshot:
    """본인 소유 스냅샷 조회 또는 404 (타 사용자 자원 접근 차단)."""
    snapshot = db.get(BidEvaluationSnapshot, snapshot_id)
    if snapshot is None or snapshot.user_id != user_id:
        raise HTTPException(status_code=404, detail="스냅샷을 찾을 수 없습니다.")
    return snapshot


def _selected_flat_zone(
    rule: EvaluationRule,
    resolution: ScoreParamResolution,
    *,
    max_price_score: Decimal | None = None,
    multiplier: Decimal | None = None,
) -> FlatZone | None:
    """선택된 규칙·가격 구간의 원문 평탄 규정을 찾습니다.

    지방 규칙은 price_bands 의 추정가격 구간으로, 조달청 일반용역 규칙은 B(5억)·k(고시금액)
    두 축의 해당 여부로 조회합니다. 기술용역은 고시금액 경계가 연도별로 달라
    price_band_index 로 조회합니다. 평탄 데이터가 없으면 None 입니다.
    """
    if rule.price_bands is not None:
        if resolution.price_band_index is None:
            return None
        tech_zone = servc_tech_flat_zone_for(rule.rule_id, resolution.price_band_index)
        if tech_zone is not None:
            return tech_zone
        try:
            band = rule.price_bands[resolution.price_band_index]
        except IndexError:
            return None
        table_zone = flat_zone_for(rule.rule_id, band.upper_bound)
        if table_zone is not None:
            return table_zone
        # 평탄 표에 아직 올리지 않은 규칙은 규칙 선언(PriceBand.flat_ratio·flat_score)을
        # 그대로 씁니다. 선언이 없는 기존 규칙은 None 이라 응답이 바뀌지 않습니다.
        if resolution.flat_ratio is None or resolution.flat_score is None:
            return None
        return FlatZone(
            flat_ratio=resolution.flat_ratio,
            flat_score=resolution.flat_score,
            source=band.source or f"{rule.rule_id} 가격 구간 평탄 조항",
        )
    effective_b = max_price_score if max_price_score is not None else resolution.max_price_score
    effective_k = multiplier if multiplier is not None else resolution.multiplier
    return pps_flat_zone_for(
        rule.rule_id,
        above_500m=pps_axis_side(rule.max_price_score_by_500m, effective_b),
        above_notice=pps_axis_side(rule.multiplier_by_notice, effective_k),
        max_price_score=effective_b,
        multiplier=effective_k,
        base_rate=resolution.base_rate if resolution.base_rate is not None else rule.base_rate,
    )


def _score_table(
    qualification: QualificationInput,
    rule: EvaluationRule,
    bid: BidAnnouncement,
    estimated_price: Decimal | None = None,
    estimated_price_source: str | None = None,
    *,
    annex9_values: Annex9Values | None = None,
) -> tuple[ScoreTable | None, list[str], list[str], ScoreParamResolution]:
    """가격점수에 필요한 배점표 파라미터를 규칙 선언값과 사용자 입력으로 정합니다.

    규칙 레지스트리가 원문으로 확정한 선언값이 기본이고, 사용자 직접 입력은 그 선언값을
    덮어쓰는 용도입니다. 선언값도 입력도 없는 필드는 추측하지 않고, 결측 필드명과 사용자가
    선언값과 다르게 입력한 필드명을 함께 돌려 점수 계산을 차단합니다. 기준비율은 규칙
    객체의 선언값을 씁니다.

    annex9_values 는 별표 9(수요기관 지정형) 공고의 공고 원문 인쇄값입니다. 주어지면 규칙
    선언값보다 우선하고, 인쇄값이 없는 축은 선언값 그대로 씁니다.

    유효 추정가격을 넘기지 않으면 공고와 자격 입력에서 직접 구합니다(구 호출부 호환).
    """
    if estimated_price_source is None:
        estimated_price, estimated_price_source = _effective_estimated_price(bid, qualification)
    raw_data = getattr(bid, "raw_data", None) or {}
    resolution = resolve_score_params(
        rule,
        estimated_price,
        getattr(bid, "bid_ntce_dt", None),
        getattr(bid, "sucsfbid_mthd_nm", None)
        or raw_data.get("sucsfbidMthdNm")
        or raw_data.get("sucsfbid_mthd_nm"),
    )
    if annex9_values is not None:
        # 인쇄값으로 확정한 축만 덮어씁니다. 인쇄값이 없는 축은 규칙 선언값과 사용자 입력
        # 경로를 그대로 쓰고, 기본값을 쓴 사실은 판정 근거(경고)에 별도로 남습니다.
        printed_axes = annex9_values.printed_axes
        if ANNEX9_AXIS_MAX_PRICE_SCORE in printed_axes and annex9_values.max_price_score:
            resolution = replace(
                resolution,
                max_price_score=annex9_values.max_price_score,
                max_price_score_basis=ANNEX9_PRINTED_BASIS,
            )
        if ANNEX9_AXIS_MULTIPLIER in printed_axes and annex9_values.multiplier:
            resolution = replace(
                resolution,
                multiplier=annex9_values.multiplier,
                multiplier_basis=ANNEX9_PRINTED_BASIS,
            )
        if ANNEX9_AXIS_PASS_THRESHOLD in printed_axes and annex9_values.pass_threshold:
            resolution = replace(
                resolution,
                pass_threshold=annex9_values.pass_threshold,
                pass_threshold_basis=ANNEX9_PRINTED_BASIS,
            )
        if ANNEX9_AXIS_BASE_RATE in printed_axes and annex9_values.base_rate:
            resolution = replace(resolution, base_rate=annex9_values.base_rate)
    declared: dict[str, Decimal | None] = {
        "max_price_score": resolution.max_price_score,
        "multiplier": resolution.multiplier,
        "pass_threshold": resolution.pass_threshold,
    }
    supplied: dict[str, float | None] = {
        "max_price_score": qualification.max_price_score,
        "multiplier": qualification.multiplier,
        "pass_threshold": qualification.pass_threshold,
    }
    resolved: dict[str, Decimal] = {}
    missing: list[str] = []
    overridden: list[str] = []
    for field_name, declared_value in declared.items():
        user_value = supplied[field_name]
        if user_value is None:
            if declared_value is None:
                missing.append(field_name)
            else:
                resolved[field_name] = declared_value
            continue
        user_decimal = Decimal(str(user_value))
        resolved[field_name] = user_decimal
        if declared_value is not None and user_decimal != declared_value:
            overridden.append(field_name)
    if missing:
        return None, missing, overridden, resolution

    flat_zone = _selected_flat_zone(
        rule,
        resolution,
        max_price_score=resolved["max_price_score"],
        multiplier=resolved["multiplier"],
    )

    return (
        ScoreTable(
            max_price_score=resolved["max_price_score"],
            multiplier=resolved["multiplier"],
            pass_threshold=resolved["pass_threshold"],
            base_rate=resolution.base_rate or rule.base_rate,
            flat_ratio=flat_zone.flat_ratio if flat_zone is not None else None,
            flat_score=flat_zone.flat_score if flat_zone is not None else None,
        ),
        [],
        overridden,
        resolution,
    )


def _rule_score_table_payload(
    rule: EvaluationRule,
    missing_fields: list[str],
    override_fields: list[str],
    resolution: ScoreParamResolution | None = None,
    estimated_price_source: str = "announcement",
    *,
    applied_max_price_score: Decimal | None = None,
    applied_multiplier: Decimal | None = None,
) -> RuleScoreTable:
    """규칙 선언 배점표와 미확정·덮어쓰기 표시를 응답 스키마로 옮깁니다.

    applied_max_price_score·applied_multiplier 는 실제 점수 계산에 쓴 B·k 입니다. 주어지면
    평탄 표시도 그 값으로 조회해, 계산에 적용하지 않은 평탄이 표시되는 불일치를 막습니다.
    주지 않으면 종전처럼 규칙 선언 배점표 값으로 조회합니다.
    """
    flat_zone = (
        _selected_flat_zone(
            rule,
            resolution,
            max_price_score=applied_max_price_score,
            multiplier=applied_multiplier,
        )
        if resolution is not None
        else None
    )
    return RuleScoreTable(
        max_price_score=(
            format_decimal_plain(resolution.max_price_score)
            if resolution and resolution.max_price_score is not None
            else (
                format_decimal_plain(rule.max_price_score)
                if rule.max_price_score is not None
                else None
            )
        ),
        max_price_score_basis=_score_param_basis(resolution, "B", estimated_price_source),
        multiplier=(
            format_decimal_plain(resolution.multiplier)
            if resolution and resolution.multiplier is not None
            else (format_decimal_plain(rule.multiplier) if rule.multiplier is not None else None)
        ),
        multiplier_basis=_score_param_basis(resolution, "k", estimated_price_source),
        pass_threshold=(
            format_decimal_plain(resolution.pass_threshold)
            if resolution and resolution.pass_threshold is not None
            else (
                format_decimal_plain(rule.pass_threshold)
                if rule.pass_threshold is not None
                else None
            )
        ),
        price_band_label=resolution.price_band_label if resolution else None,
        threshold_band_label=resolution.threshold_band_label if resolution else None,
        flat_ratio=(format_decimal_plain(flat_zone.flat_ratio) if flat_zone is not None else None),
        flat_score=(format_decimal_plain(flat_zone.flat_score) if flat_zone is not None else None),
        source=rule.score_table_source,
        missing_fields=list(missing_fields),
        override_fields=list(override_fields),
    )


def _score_param_basis(
    resolution: ScoreParamResolution | None, axis: str, estimated_price_source: str
) -> str | None:
    if resolution is None:
        return None
    if axis == "B":
        value, basis, boundary = (
            resolution.max_price_score,
            resolution.max_price_score_basis,
            resolution.max_price_score_boundary,
        )
    else:
        value, basis, boundary = (
            resolution.multiplier,
            resolution.multiplier_basis,
            resolution.multiplier_boundary,
        )
    if value is None or basis is None:
        return None
    if basis == "FIXED":
        return "규칙 고정값"
    if basis == "METHOD_NAME":
        return f"낙찰방법명 구간 표기 → {value}"
    if basis not in {"ESTIMATED_PRICE"} and not basis.startswith("추정가격"):
        return basis
    if resolution.estimated_price is None or boundary is None:
        return None
    comparison = "≥" if resolution.estimated_price >= boundary else "<"
    price_label = f"{resolution.estimated_price:,.0f}"
    boundary_label = f"{boundary:,.0f}"
    source_label = "사용자 입력 추정가격" if estimated_price_source == "user" else "추정가격"
    return f"{source_label} {price_label} {comparison} {boundary_label} → {value}"


def _local_user_input_rule(qualification: QualificationInput) -> EvaluationRule | None:
    """시·도 기준이 없을 때 사용자가 입력한 B·k·기준비율·통과점수로 만든 임시 규칙.

    넷 중 하나라도 비면 None 을 돌려주어 차단을 유지합니다(설계 0.1).
    """
    values = (
        qualification.max_price_score,
        qualification.multiplier,
        qualification.pass_threshold,
        qualification.base_rate,
    )
    if any(value is None for value in values):
        return None
    base_rate = Decimal(str(qualification.base_rate))
    return EvaluationRule(
        rule_id="SERVC_LOCAL_USER_INPUT",
        service_type="GENERAL",
        table_name="지방계약 가격점수 사용자 입력 기준",
        description="지자체 기준 미확보 — 사용자 입력 가격점수 파라미터",
        effective_date="2000-01-01",
        source=LOCAL_USER_INPUT_SOURCE,
        patterns=(),
        lwlt_rate=None,
        base_rate=base_rate,
        price_bands=(
            PriceBand(
                upper_bound=None,
                max_price_score=Decimal(str(qualification.max_price_score)),
                multiplier=Decimal(str(qualification.multiplier)),
                base_rate=base_rate,
                label="사용자 입력",
                source=LOCAL_USER_INPUT_SOURCE,
            ),
        ),
        threshold_bands=(
            ThresholdBand(
                upper_bound=None,
                pass_threshold=Decimal(str(qualification.pass_threshold)),
                label="사용자 입력",
                source=LOCAL_USER_INPUT_SOURCE,
            ),
        ),
        quant_basis=QUANT_BASIS_AGENCY_DOCUMENT_NOT_LOADED,
        score_table_source=LOCAL_USER_INPUT_SOURCE,
        institution_scope=RULE_SCOPE_ALL,
    )


def _manual_user_input_rule(qualification: QualificationInput) -> EvaluationRule | None:
    """수기심사 공고에서 사용자가 입력한 자체 심사기준표 값으로 만든 임시 규칙.

    B·k·기준비율·통과점수 넷 중 하나라도 비면 None 을 돌려주어 차단을 유지합니다.
    LOCAL_RULE_NOT_FOUND 경로(_local_user_input_rule)와 같은 구조이며, 근거 표기만
    수기심사 공고임을 밝힙니다.
    """
    values = (
        qualification.max_price_score,
        qualification.multiplier,
        qualification.pass_threshold,
        qualification.base_rate,
    )
    if any(value is None for value in values):
        return None
    base_rate = Decimal(str(qualification.base_rate))
    return EvaluationRule(
        rule_id=MANUAL_USER_INPUT_RULE_ID,
        service_type="GENERAL",
        table_name="수기심사 자체 심사기준 (사용자 입력)",
        description="적격심사제-관리규정외 수기심사 — 사용자 입력 심사기준",
        effective_date="2000-01-01",
        source=MANUAL_USER_INPUT_SOURCE,
        patterns=(),
        lwlt_rate=None,
        base_rate=base_rate,
        price_bands=(
            PriceBand(
                upper_bound=None,
                max_price_score=Decimal(str(qualification.max_price_score)),
                multiplier=Decimal(str(qualification.multiplier)),
                base_rate=base_rate,
                label="사용자 입력",
                source=MANUAL_USER_INPUT_SOURCE,
            ),
        ),
        threshold_bands=(
            ThresholdBand(
                upper_bound=None,
                pass_threshold=Decimal(str(qualification.pass_threshold)),
                label="사용자 입력",
                source=MANUAL_USER_INPUT_SOURCE,
            ),
        ),
        quant_basis=QUANT_BASIS_AGENCY_DOCUMENT_NOT_LOADED,
        score_table_source=MANUAL_USER_INPUT_SOURCE,
        institution_scope=RULE_SCOPE_ALL,
    )


def _manual_missing_labels(qualification: QualificationInput) -> list[str]:
    """수기심사 자체 심사기준 입력에서 비어 있는 항목의 표기 목록입니다."""
    supplied: dict[str, float | None] = {
        "max_price_score": qualification.max_price_score,
        "multiplier": qualification.multiplier,
        "pass_threshold": qualification.pass_threshold,
        "base_rate": qualification.base_rate,
    }
    return [
        MANUAL_INPUT_LABELS[field_name] for field_name, value in supplied.items() if value is None
    ]


def _announcement_lwlt_rate(raw_data: dict[str, Any]) -> Decimal | None:
    """공고에 적힌 낙찰하한율(%)을 읽습니다. 없거나 0 이하이면 None(미상)입니다.

    사용자 입력 경로에서 0 을 하한율로 대체하면 최저 투찰금액이 0 으로 계산되므로,
    미상인 경우는 None 으로 구분해 그대로 알립니다.
    """
    raw = raw_data.get("sucsfbidLwltRate")
    if raw is None:
        return None
    try:
        text = str(raw).strip()
        if not text:
            return None
        rate = Decimal(text)
    except (ArithmeticError, TypeError, ValueError):
        return None
    return rate if rate > Decimal("0") else None


def _restricted_lowest_price_notice(
    raw_data: dict[str, Any],
    block_code: str | None,
    method_reclass: str | None,
) -> RestrictedLowestPriceNotice | None:
    """제한적최저가(낙찰하한율) 차단 응답에서 예측가를 표시할지 서버가 판정합니다.

    적격심사가 아닌 낙찰방법 계열을 NOT_QUALIFICATION_METHOD 로 막아도 제한적최저가
    (낙030022)는 공고 낙찰하한율과 함께 AI 예측가를 참고로 보여 줄 수 있습니다.
    첨부 원문으로 적격심사에 재분류된 공고는 기존 차단 화면을 유지합니다.
    """
    if block_code != BLOCK_CODE_NOT_QUALIFICATION_METHOD:
        return None
    if method_reclass == "qualification":
        return None
    method_code = str(raw_data.get("sucsfbidMthdCd") or "").strip()
    method_name, _, _ = resolve_method_name(
        raw_data.get("sucsfbidMthdNm"), raw_data.get("sucsfbidMthdCd")
    )
    method_family = str(method_name or "").split("-", 1)[0].strip()
    expected_family = METHOD_FAMILY_BY_CODE["낙030022"]
    if method_code != "낙030022" and method_family != expected_family:
        return None
    return RestrictedLowestPriceNotice(
        method_family=expected_family,
        method_reclass_verdict=method_reclass,
    )


# =============================================================================
# 정량평가 배점표(별표 1~9) 해석·검증
# =============================================================================

# 별표 배점표에서 사용자가 점수로 입력하는 항목 종류입니다. 경영상태(등급 선택), 신인도
# (항목 합계), 입찰가격, 결격사유는 별도 경로로 처리합니다.
_QUANT_INPUT_KINDS = frozenset(
    {QUANT_LIMIT_KIND_SCORE, QUANT_LIMIT_KIND_ABSENT, QUANT_LIMIT_KIND_RANGE}
)


@dataclass(frozen=True)
class QuantInputScores:
    """별표 배점표 검증을 통과한 정량평가 입력 점수(수행능력 계/근로조건/신인도).

    performance 는 경영상태를 포함한 수행능력 계이고, management 는 그중 경영상태 몫입니다.
    내역 표시용으로만 분리하며 점수 합계는 기존과 같습니다.
    """

    performance: Decimal
    labor_plan: Decimal
    reputation: Decimal
    has_labor_item: bool
    management: Decimal = Decimal("0")


def _bid_estimated_price(bid: BidAnnouncement) -> Decimal | None:
    """제2026-390호 별표 배점한도 열은 추정가격 기준이며 제2조 제12호가 이를 정의합니다."""
    raw = getattr(bid, "presmpt_prce", None)
    if raw is None:
        return None
    try:
        value = Decimal(str(raw))
    except (ArithmeticError, TypeError, ValueError):
        return None
    return value if value > Decimal("0") else None


def _effective_estimated_price(
    bid: BidAnnouncement, qualification: QualificationInput
) -> tuple[Decimal | None, str]:
    """공고 추정가격을 우선하고 없거나 1단위 단가일 때만 사용자 입력을 구간 판정에 씁니다."""
    announced_price = _bid_estimated_price(bid)
    user_price = qualification.estimated_price
    if announced_price is not None and not (
        announced_price < UNIT_PRICE_CEILING
        and user_price is not None
        and user_price >= UNIT_PRICE_CEILING
    ):
        return announced_price, "announcement"
    if user_price is not None and user_price > 0:
        return Decimal(user_price), "user"
    return None, "none"


def _quant_item_payload(item: QuantScoreItem) -> QuantScoreItemPayload:
    """심사항목 한 줄을 응답 스키마로 옮깁니다. 값은 지수 표기 없는 문자열입니다."""
    return QuantScoreItemPayload(
        section_no=item.section_no,
        section_name=item.section_name,
        item_key=item.item_key,
        item_name=item.item_name,
        limit=(format_decimal_plain(item.limit) if item.limit is not None else None),
        limit_min=(format_decimal_plain(item.limit_min) if item.limit_min is not None else None),
        limit_kind=item.limit_kind,
        source=item.source,
        note=item.note,
    )


def _quant_table_payload(
    table: QuantScoreTable,
    band: QuantScoreBand | None,
    band_note: str | None,
) -> QuantScoreTablePayload:
    """규칙이 선언한 별표 배점표와 별표 10·11 표를 응답으로 옮깁니다.

    화면은 이 선언으로 입력란을 그리고, 서버는 같은 선언으로 입력을 검증합니다.
    """
    if isinstance(table, LocalQuantScoreTable):
        return _local_quant_table_payload(table, band, band_note)
    return QuantScoreTablePayload(
        attachment=table.attachment,
        table_name=table.table_name,
        source=table.source,
        note=table.note,
        bands=[
            QuantScoreBandPayload(
                band_key=table_band.band_key,
                band_label=table_band.band_label,
                total_limit=format_decimal_plain(table_band.total_limit),
                items=[_quant_item_payload(item) for item in table_band.items],
            )
            for table_band in table.bands
        ],
        active_band_key=band.band_key if band is not None else None,
        band_note=band_note,
        # 기관 배점표는 경영상태·신인도를 기관 원문 등급표·신인도표로 평가하므로 조달청
        # 별표 10·11 입력표를 노출하지 않습니다. 배점표 항목을 숫자로 입력합니다.
        credit_grades=(
            []
            if table.is_institution
            else [
                CreditGradePayload(
                    grade_group=grade.grade_group,
                    grade_codes=list(grade.grade_codes),
                    score_at_20=format_decimal_plain(grade.score_at_20),
                    score_at_10=format_decimal_plain(grade.score_at_10),
                    source=grade.source,
                )
                for grade in CREDIT_GRADE_SCORES
            ]
        ),
        reputation_items=(
            []
            if table.is_institution
            else [
                ReputationItemPayload(
                    item_code=item.item_code,
                    item_name=item.item_name,
                    option_kind=item.option_kind,
                    options=[format_decimal_plain(value) for value in item.options],
                    source=item.source,
                    note=item.note,
                )
                for item in REPUTATION_ITEMS
            ]
        ),
        reputation_max_bonus=format_decimal_plain(REPUTATION_MAX_BONUS),
        reputation_max_penalty=format_decimal_plain(REPUTATION_MAX_PENALTY),
    )


def _local_quant_table_payload(
    table: LocalQuantScoreTable,
    band: QuantScoreBand | None,
    band_note: str | None,
) -> QuantScoreTablePayload:
    """시·도 배점표 응답. 신용평가등급 점수는 고른 구간의 값이고 조달청 신인도표는 싣지 않습니다."""
    reputation = next(
        (item for item in (band or table.bands[0]).items if item.item_key == QUANT_ITEM_REPUTATION),
        None,
    )
    reputation_bonus = reputation_penalty = "0"
    if reputation is not None:
        assert reputation.limit is not None
        assert reputation.limit_min is not None
        reputation_bonus = format_decimal_plain(reputation.limit)
        reputation_penalty = format_decimal_plain(reputation.limit_min)
    grades = []
    if band is not None:
        for grade in table.grades:
            score = format_decimal_plain(grade.score_for(band.band_key))
            grades.append(
                CreditGradePayload(
                    grade_group=grade.grade_group,
                    grade_codes=list(grade.grade_codes),
                    score_at_20=score,
                    score_at_10=score,
                    source=table.source,
                )
            )
    return QuantScoreTablePayload(
        attachment=table.attachment,
        table_name=table.table_name,
        source=table.source,
        note=table.note,
        bands=[
            QuantScoreBandPayload(
                band_key=table_band.band_key,
                band_label=table_band.band_label,
                total_limit=format_decimal_plain(table_band.total_limit),
                items=[_quant_item_payload(item) for item in table_band.items],
            )
            for table_band in table.bands
        ],
        active_band_key=band.band_key if band is not None else None,
        band_note=band_note,
        credit_grades=grades,
        reputation_items=[],
        reputation_max_bonus=reputation_bonus,
        reputation_max_penalty=reputation_penalty,
        local_input=True,
    )


_LOCAL_CAPACITY_ITEMS = (QUANT_ITEM_EQUIPMENT, QUANT_ITEM_TECHNICAL)


def _resolve_local_quant_inputs(
    qualification: QualificationInput,
    table: LocalQuantScoreTable,
    band: QuantScoreBand,
) -> tuple[QuantInputScores | None, list[tuple[str, str]], list[str]]:
    """시·도 배점표의 항목 입력을 검증해 합산합니다.

    돌려주는 값은 (점수, 위반 목록, 비어 있는 필수 항목명)입니다. 빠진 항목은 만점이나 0점으로
    가정하지 않습니다. 신인도 가점은 수행능력 배점한도의 남는 몫까지만 더하고 감점은 그대로 뺍니다.
    """
    limits = {item.item_key: item for item in band.items}
    violations: list[tuple[str, str]] = []
    missing: list[str] = []
    items: dict[str, float] = dict(qualification.quant_items)
    if QUANT_ITEM_PERFORMANCE not in items and qualification.performance_score:
        items[QUANT_ITEM_PERFORMANCE] = qualification.performance_score
    if (
        QUANT_ITEM_LABOR_PLAN in limits
        and QUANT_ITEM_LABOR_PLAN not in items
        and qualification.labor_plan_score
    ):
        items[QUANT_ITEM_LABOR_PLAN] = qualification.labor_plan_score

    accepted = [QUANT_ITEM_PERFORMANCE, QUANT_ITEM_REGION]
    if QUANT_ITEM_REPUTATION in limits:
        accepted.append(QUANT_ITEM_REPUTATION)
    if QUANT_ITEM_LABOR_PLAN in limits:
        accepted.append(QUANT_ITEM_LABOR_PLAN)
    capacity_keys = [key for key in _LOCAL_CAPACITY_ITEMS if key in limits]
    accepted += capacity_keys
    unusable = [
        key
        for key, value in items.items()
        if _quant_value(value) != Decimal("0") and key not in accepted
    ]
    unusable += [
        key
        for key in (QUANT_ITEM_PERFORMANCE, QUANT_ITEM_REGION)
        if key in items and key not in limits
    ]
    legacy_labor = 0.0 if QUANT_ITEM_LABOR_PLAN in limits else qualification.labor_plan_score
    for name, value in (
        ("labor_plan_score", legacy_labor),
        ("management_score", qualification.management_score),
        ("credibility_score", qualification.credibility_score),
    ):
        if value:
            unusable.append(name)
    for key in unusable:
        _append_quant_violation(
            violations,
            BLOCK_CODE_QUANT_ITEM_NOT_IN_TABLE,
            f"{key}: {band.band_label} 배점표에 없는 항목이라 입력할 수 없습니다.",
        )

    def entered(key: str) -> Decimal:
        item = limits[key]
        if key not in items:
            missing.append(item.item_name)
            return Decimal("0")
        value = _quant_value(items[key])
        _check_quant_item(
            {key: replace(item, limit_kind=QUANT_LIMIT_KIND_SCORE)},
            key,
            value,
            item.item_name,
            band.band_label,
            violations,
        )
        return value

    performance = (
        entered(QUANT_ITEM_PERFORMANCE) if QUANT_ITEM_PERFORMANCE in limits else Decimal("0")
    )
    capacity = sum((entered(key) for key in capacity_keys), Decimal("0"))

    management = Decimal("0")
    grade = find_local_credit_grade(table, qualification.management_grade)
    if grade is not None:
        management = grade.score_for(band.band_key)
    elif qualification.management_grade:
        _append_quant_violation(
            violations,
            BLOCK_CODE_QUANT_GRADE_UNKNOWN,
            f"신용평가등급 '{qualification.management_grade}' 를 {table.table_name} 등급표에서 "
            "해석하지 못했습니다.",
        )
    else:
        missing.append(limits[QUANT_ITEM_MANAGEMENT].item_name)

    region = Decimal("0")
    region_item = limits.get(QUANT_ITEM_REGION)
    if region_item is not None:
        if region_item.limit_kind == QUANT_LIMIT_KIND_FIXED:
            assert region_item.limit is not None
            region = region_item.limit
        else:
            region = entered(QUANT_ITEM_REGION)

    reputation = Decimal("0")
    if QUANT_ITEM_REPUTATION in items and QUANT_ITEM_REPUTATION in limits:
        reputation = entered(QUANT_ITEM_REPUTATION)

    labor_item = limits.get(QUANT_ITEM_LABOR_PLAN)
    labor_plan = entered(QUANT_ITEM_LABOR_PLAN) if labor_item is not None else Decimal("0")

    if violations or missing:
        return None, violations, missing

    ability = performance + capacity + management
    if table.ability_includes_region:
        ability += region
    if table.ability_includes_labor:
        ability += labor_plan
    if reputation > 0:
        cap = sum(
            (
                limits[key].limit or Decimal("0")
                for key in (QUANT_ITEM_PERFORMANCE, QUANT_ITEM_MANAGEMENT, *capacity_keys)
                if key in limits
            ),
            Decimal("0"),
        )
        if table.ability_includes_region and region_item is not None:
            cap += region_item.limit or Decimal("0")
        if table.ability_includes_labor and labor_item is not None:
            cap += labor_item.limit or Decimal("0")
        reputation = min(reputation, max(cap - ability, Decimal("0")))
    return (
        QuantInputScores(
            performance=performance + capacity + management + region,
            management=management,
            labor_plan=labor_plan,
            reputation=reputation,
            has_labor_item=labor_item is not None,
        ),
        [],
        [],
    )


def _quant_value(raw: float | None) -> Decimal:
    return Decimal(str(raw)) if raw is not None else Decimal("0")


def _append_quant_violation(violations: list[tuple[str, str]], code: str, message: str) -> None:
    violations.append((code, message))


def _check_quant_item(
    limits: dict[str, QuantScoreItem],
    item_key: str,
    value: Decimal,
    fallback_name: str,
    band_label: str,
    violations: list[tuple[str, str]],
) -> None:
    """항목값이 배점표에 있는지, 배점한도를 넘는지 검사합니다. 조용히 자르지 않습니다."""
    item = limits.get(item_key)
    if item is None or item.limit_kind not in _QUANT_INPUT_KINDS:
        if value != Decimal("0"):
            name = item.item_name if item is not None else fallback_name
            _append_quant_violation(
                violations,
                BLOCK_CODE_QUANT_ITEM_NOT_IN_TABLE,
                f"{name}: {band_label} 배점표에 없는 항목이라 입력할 수 없습니다.",
            )
        return
    if item.limit is not None and value > item.limit:
        _append_quant_violation(
            violations,
            BLOCK_CODE_QUANT_LIMIT_EXCEEDED,
            f"{item.item_name}: 입력값 {format_decimal_plain(value)} 가 배점한도 "
            f"{format_decimal_plain(item.limit)} 를 초과합니다.",
        )
    if item.limit_min is not None and value < item.limit_min:
        _append_quant_violation(
            violations,
            BLOCK_CODE_QUANT_LIMIT_EXCEEDED,
            f"{item.item_name}: 입력값 {format_decimal_plain(value)} 가 하한 "
            f"{format_decimal_plain(item.limit_min)} 미만입니다.",
        )


def _management_quant_score(
    qualification: QualificationInput,
    limits: dict[str, QuantScoreItem],
    table: QuantScoreTable,
    band_label: str,
    violations: list[tuple[str, str]],
) -> Decimal:
    """경영상태 점수. 신용평가등급 선택이 정본이고 배점한도 기준을 서버가 구분합니다.

    구형 경로의 management_score 직접 입력은 배점한도 안에서만 허용합니다.
    """
    item = limits.get(QUANT_ITEM_MANAGEMENT)
    if qualification.management_grade:
        if item is None:
            _append_quant_violation(
                violations,
                BLOCK_CODE_QUANT_ITEM_NOT_IN_TABLE,
                f"경영상태: {band_label} 배점표에 없는 항목이라 신용평가등급을 적용할 수 없습니다.",
            )
            return Decimal("0")
        if table.attachment == "별표 9":
            deduction = demand_agency_credit_deduction(qualification.management_grade)
            if deduction is None or item.limit is None:
                _append_quant_violation(
                    violations,
                    BLOCK_CODE_QUANT_GRADE_UNKNOWN,
                    f"신용평가등급 '{qualification.management_grade}' 를 별표 9 기준에서 해석하지 못했습니다.",
                )
                return Decimal("0")
            return item.limit - deduction
        if item.limit is None:
            _append_quant_violation(
                violations,
                BLOCK_CODE_QUANT_ITEM_NOT_IN_TABLE,
                f"경영상태: {band_label} 배점표에 경영상태 배점한도가 없습니다.",
            )
            return Decimal("0")
        score = credit_score_for_grade(qualification.management_grade, item.limit)
        if score is None:
            _append_quant_violation(
                violations,
                BLOCK_CODE_QUANT_GRADE_UNKNOWN,
                f"신용평가등급 '{qualification.management_grade}' 를 별표 10 에서 해석하지 못했습니다.",
            )
            return Decimal("0")
        return score
    manual = _quant_value(qualification.management_score)
    if manual == Decimal("0"):
        return Decimal("0")
    if item is None or item.limit is None:
        _append_quant_violation(
            violations,
            BLOCK_CODE_QUANT_ITEM_NOT_IN_TABLE,
            f"경영상태: {band_label} 배점표에 없는 항목이라 입력할 수 없습니다.",
        )
        return Decimal("0")
    if manual > item.limit:
        _append_quant_violation(
            violations,
            BLOCK_CODE_QUANT_LIMIT_EXCEEDED,
            f"{item.item_name}: 입력값 {format_decimal_plain(manual)} 가 배점한도 "
            f"{format_decimal_plain(item.limit)} 를 초과합니다.",
        )
    return manual


def _reputation_quant_score(
    qualification: QualificationInput,
    band_label: str,
    violations: list[tuple[str, str]],
) -> Decimal:
    """신인도 점수. 별표 11 항목 합계를 내고 가점·감점 상한을 적용합니다(가감 상계)."""
    reputation_items = qualification.reputation_items
    if not reputation_items:
        # 구형 경로 단일 가감점 입력도 가점·감점 상한 안에서만 허용합니다.
        legacy = _quant_value(qualification.credibility_score)
        if legacy == Decimal("0"):
            return Decimal("0")
        if legacy > REPUTATION_MAX_BONUS:
            _append_quant_violation(
                violations,
                BLOCK_CODE_QUANT_LIMIT_EXCEEDED,
                f"신인도: 입력값 {format_decimal_plain(legacy)} 가 가점 상한 "
                f"{format_decimal_plain(REPUTATION_MAX_BONUS)} 를 초과합니다.",
            )
        elif legacy < REPUTATION_MAX_PENALTY:
            _append_quant_violation(
                violations,
                BLOCK_CODE_QUANT_LIMIT_EXCEEDED,
                f"신인도: 입력값 {format_decimal_plain(legacy)} 가 감점 상한 "
                f"{format_decimal_plain(REPUTATION_MAX_PENALTY)} 미만입니다.",
            )
        return legacy
    total = Decimal("0")
    has_accident_penalty = False
    for code, raw_value in reputation_items.items():
        item = find_reputation_item(code)
        if item is None:
            _append_quant_violation(
                violations,
                BLOCK_CODE_QUANT_ITEM_NOT_IN_TABLE,
                f"신인도 항목 '{code}' 는 별표 11 항목표에 없습니다.",
            )
            continue
        value = _quant_value(raw_value)
        if item.option_kind == REPUTATION_OPTION_CHOICE:
            if value not in item.options:
                _append_quant_violation(
                    violations,
                    BLOCK_CODE_QUANT_LIMIT_EXCEEDED,
                    f"{item.item_name}: {format_decimal_plain(value)} 는 선택 가능한 평점이 아닙니다.",
                )
                continue
        else:
            low, high = item.options[0], item.options[-1]
            if value < low or value > high:
                _append_quant_violation(
                    violations,
                    BLOCK_CODE_QUANT_LIMIT_EXCEEDED,
                    f"{item.item_name}: {format_decimal_plain(value)} 가 범위 "
                    f"{format_decimal_plain(low)}~{format_decimal_plain(high)} 밖입니다.",
                )
                continue
        if code == REPUTATION_ITEM_INDUSTRIAL_ACCIDENT and value < Decimal("0"):
            has_accident_penalty = True
        total += value
    bonus_cap = (
        REPUTATION_INDUSTRIAL_ACCIDENT_MAX_BONUS if has_accident_penalty else REPUTATION_MAX_BONUS
    )
    return min(max(total, REPUTATION_MAX_PENALTY), bonus_cap)


def _resolve_institution_quant_inputs(
    qualification: QualificationInput,
    band: QuantScoreBand,
    limits: dict[str, QuantScoreItem],
    items: dict[str, float],
) -> tuple[QuantInputScores | None, list[tuple[str, str]]]:
    """기관 배점표 입력을 심사항목 배점한도로 검증하고 합산합니다.

    기관 원문의 경영상태 등급표·신인도표는 아직 반영하지 않았습니다. 그래서 조달청 별표
    10·11 을 쓰는 등급 선택(management_grade)·신인도 항목(reputation_items)은 받지 않고,
    배점표에 적힌 경영상태·기술능력 등의 항목을 숫자로 직접 받아 배점한도로 검증합니다.
    신인도 항목은 명세에 배점한도(숫자)가 없어 입력을 막고 합계에서 제외합니다(추정 금지).
    """
    violations: list[tuple[str, str]] = []
    if qualification.management_grade:
        _append_quant_violation(
            violations,
            BLOCK_CODE_QUANT_ITEM_NOT_IN_TABLE,
            "경영상태: 기관 원문 등급표가 반영되지 않아 신용평가등급 선택을 적용할 수 "
            "없습니다. 배점표 항목에 점수를 직접 입력하십시오.",
        )
    if qualification.management_score:
        _append_quant_violation(
            violations,
            BLOCK_CODE_QUANT_ITEM_NOT_IN_TABLE,
            "경영상태: 기관 배점표는 항목 점수로 입력해야 하며 management_score 를 쓸 수 없습니다.",
        )
    if qualification.reputation_items or qualification.credibility_score:
        _append_quant_violation(
            violations,
            BLOCK_CODE_QUANT_ITEM_NOT_IN_TABLE,
            "신인도: 기관 원문 신인도표가 반영되지 않아 항목 입력을 적용할 수 없습니다.",
        )

    performance = Decimal("0")
    labor_plan = Decimal("0")
    for item_key, raw_value in items.items():
        value = _quant_value(raw_value)
        _check_quant_item(limits, item_key, value, item_key, band.band_label, violations)
        if item_key == QUANT_ITEM_LABOR_PLAN:
            labor_plan += value
        else:
            performance += value

    has_labor_item = any(
        item.item_key == QUANT_ITEM_LABOR_PLAN and item.limit_kind in _QUANT_INPUT_KINDS
        for item in band.items
    )
    if violations:
        return None, violations
    return (
        QuantInputScores(
            performance=performance,
            labor_plan=labor_plan,
            reputation=Decimal("0"),
            has_labor_item=has_labor_item,
        ),
        [],
    )


def _unentered_pps_quant_items(
    qualification: QualificationInput, band: QuantScoreBand
) -> list[QuantScoreItem]:
    """조달청 배점표 항목 중 입력이 없어 0점으로 계산되는 항목입니다. 신인도는 제외합니다."""
    # 구형 필드의 0.0 은 기본값이라 입력하지 않은 것으로 봅니다.
    entered = set(qualification.quant_items)
    if qualification.performance_score:
        entered.add(QUANT_ITEM_PERFORMANCE)
    if qualification.labor_plan_score:
        entered.add(QUANT_ITEM_LABOR_PLAN)
    if qualification.management_grade or qualification.management_score:
        entered.add(QUANT_ITEM_MANAGEMENT)
    return [
        item
        for item in band.items
        if item.item_key not in entered
        and (item.item_key == QUANT_ITEM_MANAGEMENT or item.limit_kind in _QUANT_INPUT_KINDS)
        and item.limit is not None
        and item.limit > 0
    ]


def _resolve_quant_inputs(
    qualification: QualificationInput,
    table: QuantScoreTable,
    band: QuantScoreBand,
) -> tuple[QuantInputScores | None, list[tuple[str, str]]]:
    """정량평가 입력을 적용 별표 배점표로 검증하고 점수로 환산합니다.

    배점표에 없는 항목 키나 배점한도 초과·하한 미만이면 자르지 않고 위반 목록을 돌려줍니다.
    위반이 하나라도 있으면 점수를 확정하지 않고 (None, 위반) 을 반환합니다.
    """
    limits = {item.item_key: item for item in band.items}
    violations: list[tuple[str, str]] = []

    # 구형 경로 필드는 quant_items 가 그 항목을 담고 있지 않을 때만 대체 입력으로 씁니다.
    items: dict[str, float] = dict(qualification.quant_items)
    if QUANT_ITEM_PERFORMANCE not in items and qualification.performance_score:
        items[QUANT_ITEM_PERFORMANCE] = qualification.performance_score
    if QUANT_ITEM_LABOR_PLAN not in items and qualification.labor_plan_score:
        items[QUANT_ITEM_LABOR_PLAN] = qualification.labor_plan_score

    if table.is_institution:
        return _resolve_institution_quant_inputs(qualification, band, limits, items)

    performance = Decimal("0")
    labor_plan = Decimal("0")
    for item_key, raw_value in items.items():
        value = _quant_value(raw_value)
        if item_key == QUANT_ITEM_MANAGEMENT:
            # 경영상태는 신용평가등급 선택이 정본이라 점수 직접 입력을 받지 않습니다.
            if value != Decimal("0"):
                _append_quant_violation(
                    violations,
                    BLOCK_CODE_QUANT_ITEM_NOT_IN_TABLE,
                    "경영상태: 신용평가등급 선택으로 입력해야 하며 점수를 직접 넣을 수 없습니다.",
                )
            continue
        if item_key == QUANT_ITEM_REPUTATION:
            if value != Decimal("0"):
                _append_quant_violation(
                    violations,
                    BLOCK_CODE_QUANT_ITEM_NOT_IN_TABLE,
                    "신인도: 항목별 선택값(reputation_items)으로 입력해야 하며 합계를 직접 넣을 수 없습니다.",
                )
            continue
        _check_quant_item(limits, item_key, value, item_key, band.band_label, violations)
        if item_key == QUANT_ITEM_LABOR_PLAN:
            labor_plan += value
        else:
            performance += value

    management = _management_quant_score(qualification, limits, table, band.band_label, violations)
    reputation = _reputation_quant_score(qualification, band.band_label, violations)
    performance += management

    has_labor_item = any(
        item.item_key == QUANT_ITEM_LABOR_PLAN and item.limit_kind in _QUANT_INPUT_KINDS
        for item in band.items
    )

    if violations:
        return None, violations
    return (
        QuantInputScores(
            performance=performance,
            labor_plan=labor_plan,
            reputation=reputation,
            has_labor_item=has_labor_item,
            management=management,
        ),
        [],
    )


def _announcement_pred_price(bid: BidAnnouncement) -> Decimal | None:
    """공고의 예정가격 기준액. 기준 금액 공용 결정을 단일 진입점으로 읽습니다."""
    reference = resolve_prediction_reference_amount(bid)
    if reference is None:
        return None
    value = Decimal(str(reference))
    return value if value > Decimal("0") else None


def _raw_int(raw_data: dict[str, Any], key: str) -> int | None:
    """공고 raw_data 의 정수 필드. 결측이면 None 을 돌려 도메인 기본값에 맡깁니다."""
    try:
        value = int(str(raw_data.get(key, "")).strip())
    except (ArithmeticError, TypeError, ValueError):
        return None
    return value if value > 0 else None


def _is_local_contract(bid: BidAnnouncement, institution_regime: str | None = None) -> bool:
    """계약 방법 명칭 또는 수요기관 기준정보에서 지방계약 여부를 판단합니다."""
    raw_data = bid.raw_data if isinstance(bid.raw_data, dict) else {}
    return extract_contract_regime(raw_data, bid.cntrct_mthd_nm, institution_regime) == "LOCAL"


def _demand_institution_for_bid(db: Session, bid: BidAnnouncement) -> G2BDemandInstitution | None:
    raw_data = bid.raw_data if isinstance(bid.raw_data, dict) else {}
    code = str(raw_data.get("dminsttCd") or "").strip()
    return db.get(G2BDemandInstitution, code) if code else None


def _scenario_prices(
    bid: BidAnnouncement,
    request_scenarios: list[PriceScenarioConfig] | None,
    institution_regime: str | None = None,
) -> list[ScenarioPrice]:
    """복수예가 3 시나리오 예정가격을 구성합니다.

    복수예가 총수와 추첨수는 공고의 totPrdprcNum·drwtPrdprcNum 을 우선하고,
    결측일 때만 evaluation_scoring.generate_pred_price_scenarios 의 기본값이 적용됩니다.
    """
    if request_scenarios:
        return [
            ScenarioPrice(
                scenario_name=scenario.scenario_name,
                scenario_type=scenario.scenario_type,
                pred_price=Decimal(str(scenario.estimated_price)),
            )
            for scenario in request_scenarios
        ]

    base_amount = _announcement_pred_price(bid)
    if base_amount is None:
        return []

    raw_data = bid.raw_data if isinstance(bid.raw_data, dict) else {}
    is_local = _is_local_contract(bid, institution_regime)
    tot_prdprc_num = _raw_int(raw_data, "totPrdprcNum")
    drwt_prdprc_num = _raw_int(raw_data, "drwtPrdprcNum")
    if tot_prdprc_num is not None and drwt_prdprc_num is not None:
        scenarios = generate_pred_price_scenarios(
            base_amount,
            tot_prdprc_num=tot_prdprc_num,
            drwt_prdprc_num=drwt_prdprc_num,
            is_local_contract=is_local,
        )
    else:
        # 공고에 필드가 없으면 evaluation_scoring.generate_pred_price_scenarios
        # 의 기본값 계약에 맡깁니다. 이 계층에서 수치를 복제하지 않습니다.
        scenarios = generate_pred_price_scenarios(base_amount, is_local_contract=is_local)
    return [
        ScenarioPrice("하단", "lower", scenarios.scenario_lower),
        ScenarioPrice("기준", "base", scenarios.scenario_base),
        ScenarioPrice("상단", "upper", scenarios.scenario_upper),
    ]


def _qualification_scores(scores: QuantInputScores) -> tuple[Decimal, Decimal, Decimal]:
    """검증된 입력 점수를 수행능력(실적+기술능력+경영상태), 근로조건, 신인도로 나눕니다.

    구분은 적용 별표 배점표의 심사분야가 정본이며(별표 2 만 근로조건이 별도 심사번호),
    평가_qualification 도메인 함수의 성능/근로조건/신인도 인자에 그대로 대응합니다.
    """
    return scores.performance, scores.labor_plan, scores.reputation


def _as_percent(value: Decimal) -> float:
    """비율을 응답 스키마가 요구하는 퍼센트 숫자로 바꿉니다."""
    return float(value * Decimal("100")) if value <= Decimal("1") else float(value)


def _evaluate_scenario(
    scenario: ScenarioPrice,
    candidate_bid_amount: Decimal,
    scores: tuple[Decimal, Decimal, Decimal],
    qualification: QualificationInput,
    table: ScoreTable,
    has_labor_item: bool,
) -> ScenarioEvaluationResult:
    """단일 시나리오의 가격점수와 적격 판정을 evaluation_scoring 에 위임합니다.

    근로조건 이행계획이 없는 별표에서는 도메인의 '근로조건 0점' 경고를 내보내지 않습니다.
    """
    performance_score, labor_score, credibility_score = scores
    price = calculate_price_score(
        bid_price=candidate_bid_amount,
        pred_price=scenario.pred_price,
        base_rate=table.base_rate,
        max_price_score=table.max_price_score,
        multiplier=table.multiplier,
        flat_ratio=table.flat_ratio,
        flat_score=table.flat_score,
    )
    judgement = evaluate_qualification(
        bid_price=candidate_bid_amount,
        pred_price=scenario.pred_price,
        pass_threshold=table.pass_threshold,
        price_score=price.score,
        performance_score=performance_score,
        labor_condition_score=labor_score,
        reputation_score=credibility_score,
        has_disqualification=has_disqualification(qualification.disqualification),
    )
    warnings = [
        warning
        for warning in judgement.warnings
        if has_labor_item or "근로조건 이행계획" not in warning
    ]
    return ScenarioEvaluationResult(
        scenario_name=scenario.scenario_name,
        scenario_type=scenario.scenario_type,
        estimated_price=int(scenario.pred_price),
        bid_to_estimated_ratio=float(price.price_ratio),
        price_score=float(price.score),
        qualification_score=float(judgement.non_price_score),
        total_score=float(judgement.total_score),
        pass_threshold=float(judgement.pass_threshold),
        is_qualified=judgement.is_qualified,
        warnings=warnings,
    )


def _rule_basis(bid: BidAnnouncement, rule_result: RuleResolutionResult) -> str:
    """규칙 판별 근거. 매칭에 쓴 낙찰방법 식별 문자열과 별표명을 그대로 노출합니다."""
    raw_data = bid.raw_data if isinstance(bid.raw_data, dict) else {}
    method_name = raw_data.get("sucsfbidMthdNm") or "N/A"
    if rule_result.method_source == METHOD_SOURCE_CODE:
        method_code = raw_data.get("sucsfbidMthdCd")
        family = METHOD_FAMILY_BY_CODE.get(method_code or "", "N/A")
        method_name = f"{method_name}, 코드 {method_code} 에서 '{family}' 로 추정"
    if rule_result.method_reclass_source == METHOD_SOURCE_RECLASS:
        method_name = f"{method_name} (첨부 문구 재분류로 적격심사제 적용)"
    if rule_result.rule is None:
        return f"낙찰방법: {method_name}"
    return f"낙찰방법 '{method_name}' → 별표 '{rule_result.rule.table_name}' 매칭"


def _blocked_response(
    bid: BidAnnouncement,
    rule_result: RuleResolutionResult,
    code: str,
    message: str,
) -> EvaluationResponse:
    """계산 차단은 500 이 아니라 사유가 적힌 정상 응답 상태로 전달됩니다."""
    return EvaluationResponse(
        status="blocked",
        rule_id=rule_result.rule.rule_id if rule_result.rule else None,
        rule_name=rule_result.rule.description if rule_result.rule else None,
        rule_basis=_rule_basis(bid, rule_result),
        negotiation_variant=rule_result.negotiation_variant,
        negotiation_tech_eval_rate=(
            float(rule_result.negotiation_tech_eval_rate)
            if rule_result.negotiation_tech_eval_rate is not None
            else None
        ),
        negotiation_price_eval_rate=(
            float(rule_result.negotiation_price_eval_rate)
            if rule_result.negotiation_price_eval_rate is not None
            else None
        ),
        blocked=True,
        blocked_reason=f"{code}: {message}",
        warnings=list(rule_result.warnings),
    )


def _prediction_error_reason(exc: HTTPException) -> str:
    """예측 호출 실패 사유 문장.

    전용 모델이 없는 분야는 422 와 함께 공용 안내 문구가 오므로, 모델 오류로
    뭉개지 않고 그 문구를 그대로 전달합니다.
    """
    if exc.status_code == 422 and exc.detail == UNSUPPORTED_CATEGORY_PREDICTION_MESSAGE:
        return UNSUPPORTED_CATEGORY_PREDICTION_MESSAGE
    return f"예측 모델을 확인할 수 없습니다 ({exc.status_code}: {exc.detail})"


def _model_provenance(
    payload: EvaluationRequest,
    request: Request,
    db: Session,
) -> ModelProvenance:
    """모델 출처는 predict_price_api 산출물을 그대로 전달합니다. 이 계층에서 합성하지 않습니다."""
    try:
        prediction = predict_price_api(
            PredictPriceRequest(
                bid_id=payload.bid_id,
                selected_model=payload.selected_model,
                user_price=str(payload.candidate_bid_amount),
            ),
            request,
            db,
        )
    except HTTPException as exc:
        return ModelProvenance(
            requested_model=payload.selected_model,
            actual_model=None,
            fallback_used=True,
            fallback_reason=_prediction_error_reason(exc),
        )
    return ModelProvenance(
        requested_model=prediction.requested_model,
        actual_model=prediction.model_id,
        fallback_used=prediction.fallback_used,
        fallback_reason=prediction.fallback_reason,
    )


def _unscored_scenario_results(
    scenarios: list[ScenarioPrice],
    candidate_bid_amount: Decimal,
) -> list[ScenarioEvaluationResult]:
    """배점표 없이도 확정되는 시나리오 예정가격과 투찰률. 점수 계열은 계산하지 않았으므로 None 입니다."""
    return [
        ScenarioEvaluationResult(
            scenario_name=scenario.scenario_name,
            scenario_type=scenario.scenario_type,
            estimated_price=int(scenario.pred_price),
            bid_to_estimated_ratio=float(
                compute_price_ratio(candidate_bid_amount, scenario.pred_price)
            ),
            price_score=None,
            qualification_score=None,
            total_score=None,
            pass_threshold=None,
            is_qualified=None,
            warnings=[],
        )
        for scenario in scenarios
    ]


def _score_table_missing_response(
    bid: BidAnnouncement,
    payload: EvaluationRequest,
    rule_result: RuleResolutionResult,
    pred_price: Decimal,
    scenarios: list[ScenarioPrice],
    missing_fields: list[str],
    override_fields: list[str],
    quant_table: QuantScoreTable | None,
    band: QuantScoreBand | None,
    band_note: str | None,
    resolution: ScoreParamResolution,
    estimated_price_source: str,
) -> EvaluationResponse:
    """배점표 입력이 없어 점수는 계산하지 않습니다. 하한율과 시나리오 구간은 그대로 전달합니다."""
    assert rule_result.rule is not None
    assert rule_result.effective_lwlt_rate is not None
    rule = rule_result.rule
    effective_lwlt = rule_result.effective_lwlt_rate
    candidate_bid_amount = Decimal(str(payload.candidate_bid_amount))
    # 용역 적격심사는 A값을 적용하지 않습니다. 최저 투찰금액은 예정가격 * 하한율입니다.
    min_bid_result = calculate_min_bid_amount(
        pred_price=pred_price,
        lwlt_rate=effective_lwlt,
    )
    floor_note = (
        f"낙찰하한율 {min_bid_result.lwlt_rate_pct}% 적용 최저 투찰금액: "
        f"{int(min_bid_result.min_bid_amount):,}원"
    )

    labels = ", ".join(SCORE_TABLE_LABELS.get(name, name) for name in missing_fields)
    warnings = [
        *rule_result.warnings,
        *resolution.warnings,
        floor_note,
        "가격점수·종합점수·적격 판정·최저 투찰률 역산은 배점표를 입력한 뒤에 계산됩니다.",
        f"집중 미확인: 규칙이 확정하지 못한 배점표 항목({labels})은 공고문 적격심사 "
        "별표에서 확인해 입력해야 합니다.",
    ]
    if rule.score_table_source:
        warnings.append(f"배점표 근거: {rule.score_table_source}")
    return EvaluationResponse(
        status="blocked",
        rule_id=rule.rule_id,
        rule_name=rule.description,
        rule_basis=_rule_basis(bid, rule_result),
        blocked=True,
        blocked_reason=(
            f"{BLOCK_CODE_MISSING_SCORE_TABLE}: 공고문의 적격심사 배점표({labels})을 입력해야 "
            "점수를 계산할 수 있습니다."
        ),
        requested_model=payload.selected_model,
        actual_model=None,
        fallback_used=False,
        fallback_reason="점수 계산을 하지 않아 예측 모델을 호출하지 않았습니다.",
        lower_bound_rate=float(effective_lwlt),
        a_value_amount=None,
        min_bid_amount_with_a=None,
        scenario_results=_unscored_scenario_results(scenarios, candidate_bid_amount),
        score_table=_rule_score_table_payload(
            rule, missing_fields, override_fields, resolution, estimated_price_source
        ),
        quant_score_table=(
            _quant_table_payload(quant_table, band, band_note) if quant_table is not None else None
        ),
        warnings=warnings,
    )


def _quant_violation_response(
    bid: BidAnnouncement,
    payload: EvaluationRequest,
    rule_result: RuleResolutionResult,
    pred_price: Decimal,
    scenarios: list[ScenarioPrice],
    quant_table: QuantScoreTable,
    band: QuantScoreBand,
    band_note: str | None,
    violations: list[tuple[str, str]],
) -> EvaluationResponse:
    """정량평가 입력이 배점표를 벗어나면 자르지 않고 사유와 함께 계산을 막습니다."""
    assert rule_result.rule is not None
    assert rule_result.effective_lwlt_rate is not None
    rule = rule_result.rule
    effective_lwlt = rule_result.effective_lwlt_rate
    candidate_bid_amount = Decimal(str(payload.candidate_bid_amount))
    min_bid_result = calculate_min_bid_amount(pred_price=pred_price, lwlt_rate=effective_lwlt)
    headline_code = violations[0][0]
    detail = " ".join(message for _, message in violations)
    warnings = [
        *rule_result.warnings,
        f"낙찰하한율 {min_bid_result.lwlt_rate_pct}% 적용 최저 투찰금액: "
        f"{int(min_bid_result.min_bid_amount):,}원",
        "정량평가 입력을 적용 별표 배점표와 대조해 계산을 막았습니다. 입력값을 고쳐 다시 실행하십시오.",
    ]
    return EvaluationResponse(
        status="blocked",
        rule_id=rule.rule_id,
        rule_name=rule.description,
        rule_basis=_rule_basis(bid, rule_result),
        blocked=True,
        blocked_reason=f"{headline_code}: {detail}",
        requested_model=payload.selected_model,
        actual_model=None,
        fallback_used=False,
        fallback_reason="정량평가 입력 검증에서 막혀 예측 모델을 호출하지 않았습니다.",
        lower_bound_rate=float(effective_lwlt),
        a_value_amount=None,
        min_bid_amount_with_a=None,
        scenario_results=_unscored_scenario_results(scenarios, candidate_bid_amount),
        score_table=_rule_score_table_payload(rule, [], []),
        quant_score_table=_quant_table_payload(quant_table, band, band_note),
        warnings=warnings,
    )


def _quant_band_unresolved_response(
    bid: BidAnnouncement,
    payload: EvaluationRequest,
    rule_result: RuleResolutionResult,
    pred_price: Decimal,
    scenarios: list[ScenarioPrice],
    quant_table: QuantScoreTable,
    band_note: str | None,
) -> EvaluationResponse:
    """추정가격 구간을 확정하지 못하면 임의 구간으로 계산하지 않고 막습니다."""
    assert rule_result.rule is not None
    assert rule_result.effective_lwlt_rate is not None
    rule = rule_result.rule
    effective_lwlt = rule_result.effective_lwlt_rate
    candidate_bid_amount = Decimal(str(payload.candidate_bid_amount))
    min_bid_result = calculate_min_bid_amount(pred_price=pred_price, lwlt_rate=effective_lwlt)
    reason = band_note or "추정가격 구간을 확정할 수 없습니다."
    warnings = [
        *rule_result.warnings,
        f"낙찰하한율 {min_bid_result.lwlt_rate_pct}% 적용 최저 투찰금액: "
        f"{int(min_bid_result.min_bid_amount):,}원",
        reason,
    ]
    return EvaluationResponse(
        status="blocked",
        rule_id=rule.rule_id,
        rule_name=rule.description,
        rule_basis=_rule_basis(bid, rule_result),
        blocked=True,
        blocked_reason=f"{BLOCK_CODE_QUANT_BAND_UNRESOLVED}: {reason}",
        requested_model=payload.selected_model,
        actual_model=None,
        fallback_used=False,
        fallback_reason="배점표 구간을 확정하지 못해 예측 모델을 호출하지 않았습니다.",
        lower_bound_rate=float(effective_lwlt),
        a_value_amount=None,
        min_bid_amount_with_a=None,
        scenario_results=_unscored_scenario_results(scenarios, candidate_bid_amount),
        score_table=_rule_score_table_payload(rule, [], []),
        quant_score_table=_quant_table_payload(quant_table, None, band_note),
        warnings=warnings,
    )


_PRICE_COMPENSATION_STATUS_LABELS: dict[str, str] = {
    "already_sufficient": "하한율로 이미 통과",
    "compensate": "입찰가격으로 보완",
    "impossible": "보완 불가",
}


def _price_compensation_guidance(result: PriceCompensationResult) -> str:
    """판정 상태별 안내 한 문장. P_req > B 사유와 그 밖의 불가 사유를 구분합니다."""
    if result.score_status == "already_sufficient":
        return "낙찰하한율 금액으로 이미 필요 가격점수를 충족합니다. 금액을 더 올리지 않습니다."
    if result.score_status == "compensate":
        return (
            "정량점수 부족분을 입찰가격으로 보완하려면 "
            "시나리오별 보완 금액 이상으로 투찰해야 합니다."
        )
    if result.p_req > result.max_price_score:
        return "가격점수 만점으로도 통과점수에 닿지 않습니다. 대수 투찰률은 투찰 권고가 아닙니다."
    return "기준비율 이하의 합법 금액으로는 필요 가격점수에 닿지 않습니다."


def _price_compensation_payload(result: PriceCompensationResult) -> PriceCompensation:
    """도메인 판정 결과를 지수 표기 없는 문자열·정수 JSON 으로 옮깁니다.

    점수·퍼센트는 format_decimal_plain, verified_price_ratio 는 4자리 고정 문자열,
    금액은 int 를 씁니다. float() 는 거치지 않습니다.
    """
    return PriceCompensation(
        score_status=result.score_status,
        score_status_label=_PRICE_COMPENSATION_STATUS_LABELS[result.score_status],
        amount_status=result.amount_status,
        floor_score_basis=result.floor_score_basis,
        pass_threshold=format_decimal_plain(result.pass_threshold),
        non_price_score=format_decimal_plain(result.non_price_score),
        p_req=format_decimal_plain(result.p_req),
        max_price_score=format_decimal_plain(result.max_price_score),
        score_gap=format_decimal_plain(result.score_gap),
        score_slack=(
            format_decimal_plain(result.score_slack) if result.score_slack is not None else None
        ),
        floor_price_score=(
            format_decimal_plain(result.floor_price_score)
            if result.floor_price_score is not None
            else None
        ),
        base_rate_percent=format_decimal_plain(result.base_rate_percent),
        announcement_lwlt_rate=format_decimal_plain(result.announcement_lwlt_rate_percent),
        calculated_rate_percent=format_decimal_plain(result.calculated_rate_percent),
        effective_rate_percent=format_decimal_plain(result.effective_rate_percent),
        binding_constraint=result.binding_constraint,
        score_floor_amount=(
            int(result.score_floor_amount) if result.score_floor_amount is not None else None
        ),
        guidance=_price_compensation_guidance(result),
        scenarios=[
            PriceCompensationScenario(
                scenario_name=row.scenario_name,
                scenario_type=row.scenario_type,
                estimated_price=int(row.estimated_price),
                row_status=row.row_status,
                verified_price_ratio=(
                    format(row.verified_price_ratio, "f")
                    if row.verified_price_ratio is not None
                    else None
                ),
                bid_rate_percent=(
                    format_decimal_plain(row.bid_rate_percent)
                    if row.bid_rate_percent is not None
                    else None
                ),
                verified_price_score=(
                    format_decimal_plain(row.verified_price_score)
                    if row.verified_price_score is not None
                    else None
                ),
                complement_bid_amount=(
                    int(row.complement_bid_amount)
                    if row.complement_bid_amount is not None
                    else None
                ),
                ratio_steps_raised=row.ratio_steps_raised,
                meets_p_req=row.meets_p_req,
            )
            for row in result.scenarios
        ],
    )


def _invert_without_announcement_rate(
    *,
    pass_threshold: Decimal,
    non_price_score: Decimal,
    base_rate: Decimal,
    max_price_score: Decimal,
    multiplier: Decimal,
) -> InvertRateResult:
    """공고 낙찰하한율이 미상이면 점수 역산 최저 투찰률만 구합니다.

    하한율은 역산에 쓰이지 않으므로 0 을 넘겨 계산하고, 실질 구속 하한을 공고 하한율이
    아니라 점수 역산값으로 고정합니다. 0 은 응답에 노출하지 않습니다.
    """
    result = invert_lowest_bid_rate(
        pass_threshold=pass_threshold,
        non_price_score=non_price_score,
        base_rate=base_rate,
        max_price_score=max_price_score,
        multiplier=multiplier,
        announcement_lwlt_rate=Decimal("0"),
    )
    return replace(
        result,
        effective_rate_pct=result.calculated_rate_pct,
        effective_rate_ratio=result.calculated_rate_ratio,
        binding_constraint="CALCULATED_SCORE_RATE",
        binding_constraint_kr="점수 역산 최저 투찰률",
    )


def _success_response(
    bid: BidAnnouncement,
    payload: EvaluationRequest,
    rule_result: RuleResolutionResult,
    table: ScoreTable,
    pred_price: Decimal,
    scenarios: list[ScenarioPrice],
    provenance: ModelProvenance,
    override_fields: list[str],
    quant_scores: QuantInputScores,
    quant_table: QuantScoreTable | None,
    band: QuantScoreBand | None,
    band_note: str | None,
    resolution: ScoreParamResolution,
    estimated_price_source: str,
    quant_source: str | None = None,
    quant_notice: str | None = None,
) -> EvaluationResponse:
    """규칙 판별 결과와 evaluation_scoring 계산 결과를 응답 스키마로 담습니다."""
    assert rule_result.rule is not None
    rule = rule_result.rule
    # 공고 낙찰하한율이 미상이면 None 입니다. 하한율을 0 으로 대체하지 않습니다.
    effective_lwlt = rule_result.effective_lwlt_rate
    candidate_bid_amount = Decimal(str(payload.candidate_bid_amount))
    qualification = payload.qualification_input
    scores = _qualification_scores(quant_scores)
    non_price_score = scores[0] + scores[1] + scores[2]

    warnings = [*rule_result.warnings, *resolution.warnings]
    if provenance.actual_model is None:
        warnings.append(f"모델 출처를 확정할 수 없습니다. {provenance.fallback_reason}")
    if override_fields:
        override_labels = ", ".join(SCORE_TABLE_LABELS.get(name, name) for name in override_fields)
        warnings.append(f"사용자 입력이 규칙 선언 배점표를 덮어썼습니다: {override_labels}")

    # 용역 적격심사는 A값을 적용하지 않습니다. 최저 투찰금액은 예정가격 * 하한율입니다.
    compensation_result: PriceCompensationResult | None
    if effective_lwlt is None:
        # 공고 하한율이 없으면 하한 금액을 만들지 않습니다. 점수 역산 최저 투찰률만 남깁니다.
        invert_result = _invert_without_announcement_rate(
            pass_threshold=table.pass_threshold,
            non_price_score=non_price_score,
            base_rate=table.base_rate,
            max_price_score=table.max_price_score,
            multiplier=table.multiplier,
        )
        compensation_result = None
    else:
        min_bid_result = calculate_min_bid_amount(
            pred_price=pred_price,
            lwlt_rate=effective_lwlt,
        )
        warnings.append(
            f"낙찰하한율 {min_bid_result.lwlt_rate_pct}% 적용 최저 투찰금액: "
            f"{int(min_bid_result.min_bid_amount):,}원"
        )
        invert_result = invert_lowest_bid_rate(
            pass_threshold=table.pass_threshold,
            non_price_score=non_price_score,
            base_rate=table.base_rate,
            max_price_score=table.max_price_score,
            multiplier=table.multiplier,
            announcement_lwlt_rate=effective_lwlt,
        )
        compensation_result = resolve_price_compensation(
            pass_threshold=table.pass_threshold,
            non_price_score=non_price_score,
            base_rate=table.base_rate,
            max_price_score=table.max_price_score,
            multiplier=table.multiplier,
            announcement_lwlt_rate=effective_lwlt,
            reference_pred_price=pred_price,
            scenarios=[(s.scenario_name, s.scenario_type, s.pred_price) for s in scenarios],
            flat_ratio=table.flat_ratio,
            flat_score=table.flat_score,
        )
    warnings.extend(invert_result.warnings)
    if compensation_result is not None:
        for warning in compensation_result.warnings:
            if warning not in warnings:
                warnings.append(warning)

    return EvaluationResponse(
        status="success",
        rule_id=rule.rule_id,
        rule_name=rule.description,
        rule_basis=_rule_basis(bid, rule_result),
        blocked=False,
        requested_model=provenance.requested_model,
        actual_model=provenance.actual_model,
        fallback_used=provenance.fallback_used,
        fallback_reason=provenance.fallback_reason,
        base_rate=_as_percent(table.base_rate),
        lower_bound_rate=(float(effective_lwlt) if effective_lwlt is not None else None),
        a_value_amount=None,
        min_bid_amount_with_a=None,
        min_possible_bid_rate=float(invert_result.effective_rate_pct),
        scenario_results=[
            _evaluate_scenario(
                scenario=scenario,
                candidate_bid_amount=candidate_bid_amount,
                scores=scores,
                qualification=qualification,
                table=table,
                has_labor_item=quant_scores.has_labor_item,
            )
            for scenario in scenarios
        ],
        price_compensation=(
            _price_compensation_payload(compensation_result)
            if compensation_result is not None
            else None
        ),
        score_table=_rule_score_table_payload(
            rule,
            [],
            override_fields,
            resolution,
            estimated_price_source,
            applied_max_price_score=table.max_price_score,
            applied_multiplier=table.multiplier,
        ),
        quant_score_table=(
            _quant_table_payload(quant_table, band, band_note) if quant_table is not None else None
        ),
        quant_source=quant_source,
        quant_notice=quant_notice,
        warnings=warnings,
    )


def _save_snapshot_async(
    db: Session,
    user_id: int,
    bid_id: int,
    rule_id: str,
    model_id: str,
    model_version: str,
    input_json: dict[str, Any],
    result_json: dict[str, Any],
    evidence_items: list[EvidenceMetadata],
    contract_regime: str | None = None,
    institution_code: str | None = None,
    institution_name: str | None = None,
    region_code: str | None = None,
    region_name: str | None = None,
) -> BidEvaluationSnapshot | None:
    """분석 스냅샷 저장. 실패해도 분석 응답을 막지 않고 로그만 남김."""
    try:
        snapshot = BidEvaluationSnapshot(
            bid_id=bid_id,
            user_id=user_id,
            rule_id=rule_id,
            contract_regime=contract_regime,
            institution_code=institution_code,
            institution_name=institution_name,
            region_code=region_code,
            region_name=region_name,
            model_id=model_id,
            model_version=model_version,
            input_json=input_json,
            result_json=result_json,
        )
        db.add(snapshot)
        db.flush()  # ID 확보

        # 증빙 메타데이터 저장
        for evidence in evidence_items:
            evidence_obj = BidEvaluationEvidence(
                snapshot_id=snapshot.id,
                item_code=evidence.item_code,
                issuer=evidence.issuer,
                reference_no=evidence.reference_no,
                valid_from=evidence.valid_from,
                valid_to=evidence.valid_to,
                note=evidence.note,
            )
            db.add(evidence_obj)

        db.commit()
        db.refresh(snapshot)
        return snapshot
    except Exception as exc:
        logger.warning("분석 스냅샷 저장 실패 (응답은 정상 반환): %s", exc)
        db.rollback()
        return None


# =============================================================================
# 통합 분석·추천 공통 입력 확정
# =============================================================================


@dataclass
class _EvaluationInputs:
    """규칙 판별·정량 점수·배점표까지 확정된 공통 입력.

    is_blocked=True 면 block_kind 와 사유로 어느 단계에서 막혔는지 담고, 나머지 필드는
    부분적으로만 채워집니다. /analyze 와 /recommend 가 같은 판별·계산 함수를 공유합니다.
    """

    is_blocked: bool
    block_kind: str | None = None
    rule_result: RuleResolutionResult | None = None
    block_code: str | None = None
    block_message: str | None = None
    rule: EvaluationRule | None = None
    effective_lwlt: Decimal | None = None
    pred_price: Decimal | None = None
    estimated_price: Decimal | None = None
    estimated_price_source: str = "announcement"
    quant_table: QuantScoreTable | None = None
    band: QuantScoreBand | None = None
    band_note: str | None = None
    quant_source: str | None = None
    quant_notice: str | None = None
    quant_scores: QuantInputScores | None = None
    table: ScoreTable | None = None
    missing_fields: list[str] = field(default_factory=list)
    override_fields: list[str] = field(default_factory=list)
    resolution: ScoreParamResolution | None = None
    violations: list[tuple[str, str]] = field(default_factory=list)
    # 총점 직접 입력으로 계산할 때 화면이 함께 보여 줄 시·도 배점표입니다. 계산에는 쓰지 않습니다.
    local_input_table: LocalQuantScoreTable | None = None
    unentered_items: list[QuantScoreItem] = field(default_factory=list)


def _blocked_inputs(
    kind: str,
    code: str,
    message: str,
    rule_result: RuleResolutionResult,
    **extras: Any,
) -> _EvaluationInputs:
    """차단 단계와 사유를 담은 공통 입력 결과를 만듭니다."""
    return _EvaluationInputs(
        is_blocked=True,
        block_kind=kind,
        rule_result=rule_result,
        block_code=code,
        block_message=message,
        **extras,
    )


def _min_price_blocked_inputs(
    rule: EvaluationRule,
    raw_data: dict[str, Any],
    warnings: list[str],
) -> _EvaluationInputs:
    """가격 평점 없는 최저가 적격형 규칙의 차단 입력을 만듭니다.

    가격 평점·산식이 없어 투찰률을 역산하지 않습니다. 낙찰하한율은 기준표에 인쇄되지
    않았으므로 공고에 공개된 값만 참고로 표시하고, 없으면 표시하지 않습니다. 안내 문구는
    항목별 한 줄씩 만들며 내부 필드명을 화면에 내보내지 않습니다.
    """
    announcement_lwlt = _announcement_lwlt_rate(raw_data)
    result = RuleResolutionResult(
        is_blocked=True,
        block_reason_code=BLOCK_CODE_MIN_PRICE_QUALIFICATION,
        block_reason_message=min_price_qualification_message(rule, announcement_lwlt),
        rule=rule,
        effective_lwlt_rate=announcement_lwlt,
        rate_source="ANNOUNCEMENT" if announcement_lwlt is not None else None,
        warnings=[*warnings, MIN_PRICE_SOURCE_HINT],
    )
    return _blocked_inputs(
        "rule",
        BLOCK_CODE_MIN_PRICE_QUALIFICATION,
        result.block_reason_message or "",
        result,
        rule=rule,
        effective_lwlt=announcement_lwlt,
    )


def _resolve_evaluation_inputs(
    bid: BidAnnouncement,
    qualification: QualificationInput,
    raw_data: dict[str, Any],
    institution: G2BDemandInstitution | None,
    institution_regime: str | None,
    estimated_price: Decimal | None,
    estimated_price_source: str,
    attachment_regime: str | None = None,
    method_reclass: str | None = None,
    method_reclass_rule_key: str | None = None,
    method_reclass_row: MethodReclassification | None = None,
    manual_score_from_member: bool = False,
) -> _EvaluationInputs:
    """규칙 판별·정량 점수·배점표를 확정합니다. 막히면 단계와 사유를 담아 돌려줍니다.

    /analyze 와 /recommend 가 같은 함수를 쓰며, 판별은 evaluation_rules, 정량 입력 검증은
    _resolve_quant_inputs, 배점표 확정은 _score_table 이 정본입니다. 이 계층은 값을 만들지
    않고 위임 결과를 조립만 합니다. attachment_regime·method_reclass·method_reclass_rule_key
    는 호출부가 한 번 조회한 첨부 판별 갈래와 재분류 판정(인용 규칙 키 포함)이며, 여기서
    다시 DB 를 보지 않습니다.
    """
    sido_code, sido_name = institution_sido(institution)
    rule_result = resolve_evaluation_rule_from_raw_data(
        category=bid.category,
        raw_data=raw_data,
        institution_name_fallback=bid.dminstt_nm,
        cntrct_mthd_nm=bid.cntrct_mthd_nm,
        institution_regime=institution_regime,
        region_code=sido_code,
        region_name=sido_name,
        local_service_type=qualification.local_service_type,
        estimated_price=estimated_price,
        education_institution=is_education_institution(institution),
        attachment_regime=attachment_regime,
        method_reclass=method_reclass_row or method_reclass,
        method_reclass_rule_key=method_reclass_rule_key,
    )
    user_input_lwlt_unknown = False
    effective_lwlt: Decimal | None
    rate_source: str | None
    # 가격 평점이 없는 최저가 적격형 기관 기준(한국해운조합 적격심사 기준표(안))은 가격
    # 산식이 없어 투찰률을 역산하지 않습니다. 사용자가 B·k·T 를 입력해도 계산하지 않도록
    # 수기심사 사용자 입력 구제보다 앞에서 원문 판정 방식만 안내하고 멈춥니다.
    min_price_rule = min_price_qualification_rule(
        QUALIFICATION_STANDARD_INSTITUTION_RULES, method_reclass_rule_key
    )
    if min_price_rule is not None:
        return _min_price_blocked_inputs(min_price_rule, raw_data, list(rule_result.warnings))
    if rule_result.is_blocked:
        # 지방계약에서 시·도 기준이 없을 때, 사용자가 B·k·기준비율·통과점수를 모두 입력하면
        # 그 값으로 가격점수를 계산합니다(설계 0.1). 하나라도 비면 차단을 유지합니다.
        if rule_result.block_reason_code == BLOCK_CODE_LOCAL_RULE_NOT_FOUND:
            synthetic_rule = _local_user_input_rule(qualification)
            if synthetic_rule is not None:
                user_lwlt = _announcement_lwlt_rate(raw_data)
                if user_lwlt is None:
                    # 공고에 하한율이 없으면 0 으로 대체하지 않고 미상으로 남깁니다.
                    effective_lwlt = None
                    rate_source = None
                    lwlt_warnings = [LWLT_RATE_UNKNOWN_WARNING, *rule_result.warnings]
                else:
                    effective_lwlt = user_lwlt
                    rate_source = "ANNOUNCEMENT"
                    lwlt_warnings = list(rule_result.warnings)
                lwlt_warnings.append(
                    f"{LOCAL_USER_INPUT_SOURCE} — 사용자가 입력한 B·k·기준비율·통과점수로 계산합니다."
                )
                rule_result = replace(
                    rule_result,
                    is_blocked=False,
                    block_reason_code=None,
                    block_reason_message=None,
                    rule=synthetic_rule,
                    effective_lwlt_rate=effective_lwlt,
                    rate_source=rate_source,
                    warnings=lwlt_warnings,
                )
                user_input_lwlt_unknown = user_lwlt is None
        # 관리규정외 수기심사는 발주기관 자체 심사기준표가 정본이라, 사용자가 가격배점한도(B)·
        # 평점계수(k)·기준비율·통과점수를 모두 입력하면 그 값으로 계산합니다. 일부만 들어오면
        # 부족한 항목을 안내하고 차단을 유지합니다.
        elif rule_result.block_reason_code == BLOCK_CODE_MANUAL_EVALUATION:
            manual_rule = _manual_user_input_rule(qualification)
            if manual_rule is None:
                if rule_result.block_reason_message == UNIT_PRICE_UNRESOLVED_MESSAGE:
                    return _blocked_inputs(
                        "rule",
                        BLOCK_CODE_MANUAL_EVALUATION,
                        UNIT_PRICE_UNRESOLVED_MESSAGE,
                        rule_result,
                    )
                labels = ", ".join(_manual_missing_labels(qualification))
                return _blocked_inputs(
                    "rule",
                    BLOCK_CODE_MANUAL_EVALUATION,
                    "수기심사 공고입니다. 발주기관 자체 심사기준표의 가격배점한도(B)·"
                    f"평점계수(k)·기준비율·통과점수를 모두 입력해야 계산합니다. 부족한 항목: {labels}.",
                    rule_result,
                )
            manual_lwlt = _announcement_lwlt_rate(raw_data)
            if manual_lwlt is None:
                # 공고에 하한율이 없으면 0 으로 대체하지 않고 미상으로 남깁니다.
                effective_lwlt = None
                rate_source = None
                manual_warnings = [LWLT_RATE_UNKNOWN_WARNING, *rule_result.warnings]
            else:
                effective_lwlt = manual_lwlt
                rate_source = "ANNOUNCEMENT"
                manual_warnings = list(rule_result.warnings)
            manual_warnings.append(MANUAL_USER_INPUT_NOTICE)
            rule_result = replace(
                rule_result,
                is_blocked=False,
                block_reason_code=None,
                block_reason_message=None,
                rule=manual_rule,
                effective_lwlt_rate=effective_lwlt,
                rate_source=rate_source,
                warnings=manual_warnings,
            )
            user_input_lwlt_unknown = manual_lwlt is None
        if rule_result.is_blocked:
            return _blocked_inputs(
                "rule",
                str(rule_result.block_reason_code),
                rule_result.block_reason_message or "계산 조건을 충족하지 않았습니다.",
                rule_result,
            )

    assert rule_result.rule is not None
    rule = rule_result.rule
    if rule_result.unit_price_band_amount is not None:
        estimated_price = rule_result.unit_price_band_amount
    if rule.price_score_absent:
        # 낙찰방법명이 적격심사제로 풀려 이 규칙이 직접 선택된 경우에도 가격 산식이 없어
        # 투찰률을 역산하지 않습니다.
        return _min_price_blocked_inputs(rule, raw_data, list(rule_result.warnings))
    # 별표 9(수요기관 지정형)는 수요기관이 배점을 정하는 표라 공고 원문 인쇄값을 먼저 봅니다.
    # 인쇄값이 없는 축은 규칙 레지스트리 기본값을 쓰고, 어느 출처를 썼는지 근거로 남깁니다.
    annex9_values = resolve_annex9_values(
        rule.rule_id,
        quote=getattr(method_reclass_row, "quote", None),
        printed_pass_score=getattr(method_reclass_row, "pass_score", None),
        announcement_lwlt_rate=_announcement_lwlt_rate(raw_data),
        registry_lwlt_rate=rule.lwlt_rate,
        registry_pass_threshold=rule.pass_threshold,
        registry_max_price_score=rule.max_price_score,
        registry_multiplier=rule.multiplier,
        registry_base_rate=rule.base_rate,
    )
    if annex9_values is not None:
        if annex9_values.lwlt_rate is not None:
            stale_warnings = (
                _drop_stale_lwlt_warnings(list(rule_result.warnings))
                if rule_result.rate_source == "RULE_DEFAULT"
                else list(rule_result.warnings)
            )
            rule_result = replace(
                rule_result,
                effective_lwlt_rate=annex9_values.lwlt_rate,
                rate_source=(
                    "ANNOUNCEMENT"
                    if rule_result.rate_source == "RULE_DEFAULT"
                    else rule_result.rate_source
                ),
                warnings=stale_warnings,
            )
        rule_result = replace(
            rule_result,
            warnings=[*rule_result.warnings, *annex9_values.basis],
        )
    effective_lwlt = rule_result.effective_lwlt_rate
    if effective_lwlt is None and not user_input_lwlt_unknown:
        # 구간별로 인쇄된 낙찰하한율이 서로 다른 규칙인데 추정가격을 몰라 구간을 고르지
        # 못한 경우입니다. 규칙 대표값으로 추측하지 않고 추정가격 입력을 요구합니다.
        return _blocked_inputs(
            "lwlt",
            BLOCK_CODE_LWLT_RATE_UNRESOLVED,
            "추정가격이 없어 적용할 구간 낙찰하한율을 확정하지 못했습니다. "
            "추정가격을 입력해 주십시오.",
            rule_result,
            rule=rule,
        )

    pred_price = _announcement_pred_price(bid)
    if pred_price is None:
        return _blocked_inputs(
            "pred_price",
            BLOCK_CODE_PRED_PRICE_UNAVAILABLE,
            "공고에 예정가격(기초금액)이 공개되지 않아 최저 투찰금액과 시나리오를 계산할 분모가 없습니다.",
            rule_result,
            rule=rule,
            effective_lwlt=effective_lwlt,
        )

    # 정량평가 입력은 적용 별표의 선언 배점표로 검증합니다. LOCAL 시·도 규칙은 기관 정량
    # 배점표가 아직 반영되지 않아(quant_basis != REGISTRY) 사용자가 정량점수를 직접 입력합니다.
    quant_table = quant_score_table_for_rule(rule)
    band: QuantScoreBand | None = None
    band_note: str | None = None
    quant_source: str | None = QUANT_SOURCE_NONE
    quant_notice: str | None = None
    quant_scores = QuantInputScores(
        performance=Decimal("0"),
        labor_plan=Decimal("0"),
        reputation=Decimal("0"),
        has_labor_item=False,
    )
    local_table = local_quant_score_table_for_rule(rule)
    local_input_table: LocalQuantScoreTable | None = None
    unentered_items: list[QuantScoreItem] = []
    manual_score = qualification.manual_non_price_score
    # 기관 별표는 원문이 인쇄한 추정가격 범위 밖 공고에는 쓰지 않습니다.
    if isinstance(local_table, InstitutionCitationQuantScoreTable) and not local_table.covers(
        estimated_price
    ):
        local_table = None
    if isinstance(local_table, LocalQuantScoreTable):
        local_table = apply_notice_facts(local_table, raw_data)
        # 회원 프로필 총점은 기본값일 뿐이라 이 공고의 항목 입력이 있으면 항목 입력을 씁니다.
        if manual_score_from_member and qualification.quant_items:
            manual_score = None
    if isinstance(local_table, LocalQuantScoreTable) and manual_score is None:
        band, band_note = select_quant_band(local_table, estimated_price)
        quant_table = local_table
        if band is None and qualification.quant_items:
            return _blocked_inputs(
                "band",
                BLOCK_CODE_QUANT_BAND_UNRESOLVED,
                band_note or "추정가격 구간을 확정할 수 없습니다.",
                rule_result,
                rule=rule,
                effective_lwlt=effective_lwlt,
                pred_price=pred_price,
                quant_table=quant_table,
                band_note=band_note,
            )
        resolved, violations, missing = (
            _resolve_local_quant_inputs(qualification, local_table, band)
            if band is not None
            else (None, [], ["추정가격"])
        )
        if violations:
            assert band is not None
            return _blocked_inputs(
                "quant_violation",
                violations[0][0],
                " ".join(message for _, message in violations),
                rule_result,
                rule=rule,
                effective_lwlt=effective_lwlt,
                pred_price=pred_price,
                quant_table=quant_table,
                band=band,
                band_note=band_note,
                violations=violations,
            )
        if resolved is None:
            return _blocked_inputs(
                "local_quant",
                BLOCK_CODE_LOCAL_QUANT_REQUIRED,
                f"다음 항목을 입력해야 계산합니다: {', '.join(missing)}. "
                "정량점수 총점(manual_non_price_score)을 직접 입력해도 됩니다.",
                rule_result,
                rule=rule,
                effective_lwlt=effective_lwlt,
                pred_price=pred_price,
                quant_table=quant_table,
                band=band,
                band_note=band_note,
            )
        quant_scores = resolved
        quant_source = QUANT_SOURCE_REGISTRY_TABLE
        is_institution_table = isinstance(local_table, InstitutionCitationQuantScoreTable)
        quant_notice = (
            QUANT_NOTICE_INSTITUTION_TABLE if is_institution_table else QUANT_NOTICE_LOCAL_TABLE
        )
        extra_warnings: list[str] = []
        assert band is not None
        if (
            any(item.item_key == QUANT_ITEM_REPUTATION for item in band.items)
            and QUANT_ITEM_REPUTATION not in qualification.quant_items
        ):
            extra_warnings.append(LOCAL_REPUTATION_SKIPPED_WARNING)
        if qualification.reputation_items:
            extra_warnings.append(
                INSTITUTION_PPS_REPUTATION_WARNING
                if is_institution_table
                else LOCAL_PPS_REPUTATION_WARNING
            )
        rule_result = replace(rule_result, warnings=[*rule_result.warnings, *extra_warnings])
    elif rule.quant_basis == QUANT_BASIS_AGENCY_DOCUMENT_NOT_LOADED or isinstance(
        local_table, InstitutionCitationQuantScoreTable
    ):
        # 기관 별표가 등록된 규칙은 quant_basis 와 무관하게 총점 직접 입력을 같은 방식으로 씁니다.
        if isinstance(local_table, InstitutionCitationQuantScoreTable):
            quant_table = None
        quant_source = QUANT_SOURCE_USER_INPUT_UNVERIFIED
        quant_notice = QUANT_NOTICE_LOCAL_UNVERIFIED
        if isinstance(local_table, LocalQuantScoreTable):
            local_input_table = local_table
            band, band_note = select_quant_band(local_table, estimated_price)
            quant_notice = QUANT_NOTICE_LOCAL_DIRECT
        if manual_score is None:
            return _blocked_inputs(
                "local_quant",
                BLOCK_CODE_LOCAL_QUANT_REQUIRED,
                "적용 규칙의 정량평가 배점표가 기관 원문 미반영이라 정량점수"
                "(manual_non_price_score)를 직접 입력해야 합니다.",
                rule_result,
                rule=rule,
                effective_lwlt=effective_lwlt,
                pred_price=pred_price,
                quant_table=quant_table,
            )
        quant_scores = QuantInputScores(
            performance=Decimal(str(manual_score)),
            labor_plan=Decimal("0"),
            reputation=Decimal("0"),
            has_labor_item=False,
        )
    elif rule.quant_basis == QUANT_BASIS_TECH_USER_INPUT:
        # 기술용역 비가격 점수는 일반용역 정량점수와 달리 공고마다 사업수행능력평가 등으로
        # 달라집니다. 회원 프로필 값으로 대체하지 않고 이 공고의 입력만 씁니다.
        quant_source = QUANT_SOURCE_USER_INPUT_UNVERIFIED
        quant_notice = QUANT_NOTICE_TECH_UNVERIFIED
        manual_score = qualification.manual_non_price_score
        if manual_score is None:
            return _blocked_inputs(
                "tech_non_price",
                BLOCK_CODE_TECH_NON_PRICE_REQUIRED,
                TECH_NON_PRICE_REQUIRED_MESSAGE,
                rule_result,
                rule=rule,
                effective_lwlt=effective_lwlt,
                pred_price=pred_price,
                quant_table=quant_table,
            )
        quant_scores = QuantInputScores(
            performance=Decimal(str(manual_score)),
            labor_plan=Decimal("0"),
            reputation=Decimal("0"),
            has_labor_item=False,
        )
    elif quant_table is None:
        if any(_quant_value(value) != Decimal("0") for value in qualification.quant_items.values()):
            return _blocked_inputs(
                "quant_table",
                BLOCK_CODE_QUANT_ITEM_NOT_IN_TABLE,
                "적용 별표의 귀속이 미확인이라 정량평가 입력 항목을 검증할 수 없습니다.",
                rule_result,
                rule=rule,
                effective_lwlt=effective_lwlt,
                pred_price=pred_price,
            )
    else:
        quant_source = QUANT_SOURCE_REGISTRY_TABLE
        method_name = (
            getattr(bid, "sucsfbid_mthd_nm", None)
            or raw_data.get("sucsfbidMthdNm")
            or raw_data.get("sucsfbid_mthd_nm")
        )
        band, band_note = select_quant_band(quant_table, estimated_price, method_name)
        if (
            estimated_price_source == "user"
            and method_name_500m_side(method_name) is None
            and band is not None
        ):
            user_note = (
                f"사용자 입력 추정가격 {estimated_price:,.0f}원으로 배점표 구간을 판정했습니다."
            )
            band_note = f"{band_note} {user_note}" if band_note else user_note
        if band is None:
            return _blocked_inputs(
                "band",
                BLOCK_CODE_QUANT_BAND_UNRESOLVED,
                band_note or "추정가격 구간을 확정할 수 없습니다.",
                rule_result,
                rule=rule,
                effective_lwlt=effective_lwlt,
                pred_price=pred_price,
                quant_table=quant_table,
                band_note=band_note,
            )
        resolved, violations = _resolve_quant_inputs(qualification, quant_table, band)
        if resolved is None:
            return _blocked_inputs(
                "quant_violation",
                violations[0][0] if violations else BLOCK_CODE_QUANT_ITEM_NOT_IN_TABLE,
                " ".join(message for _, message in violations),
                rule_result,
                rule=rule,
                effective_lwlt=effective_lwlt,
                pred_price=pred_price,
                quant_table=quant_table,
                band=band,
                band_note=band_note,
                violations=violations,
            )
        quant_scores = resolved
        total_entered = manual_score is not None and not manual_score_from_member
        if not quant_table.is_institution and not total_entered:
            unentered_items = _unentered_pps_quant_items(qualification, band)
            rule_result = replace(
                rule_result,
                warnings=[
                    *rule_result.warnings,
                    *(
                        f"배점표 항목 '{item.item_name}': 입력하지 않아 0점으로 계산했습니다."
                        for item in unentered_items
                    ),
                ],
            )

    table, missing_fields, override_fields, resolution = _score_table(
        qualification,
        rule,
        bid,
        estimated_price,
        estimated_price_source,
        annex9_values=annex9_values,
    )
    if table is None:
        return _blocked_inputs(
            "score_table",
            BLOCK_CODE_MISSING_SCORE_TABLE,
            "공고문 적격심사 배점표를 입력해야 점수를 계산할 수 있습니다.",
            rule_result,
            rule=rule,
            effective_lwlt=effective_lwlt,
            pred_price=pred_price,
            quant_table=quant_table,
            band=band,
            band_note=band_note,
            quant_source=quant_source,
            quant_notice=quant_notice,
            quant_scores=quant_scores,
            missing_fields=missing_fields,
            override_fields=override_fields,
            resolution=resolution,
        )

    return _EvaluationInputs(
        is_blocked=False,
        rule_result=rule_result,
        rule=rule,
        effective_lwlt=effective_lwlt,
        pred_price=pred_price,
        estimated_price=estimated_price,
        estimated_price_source=estimated_price_source,
        quant_table=quant_table,
        band=band,
        band_note=band_note,
        quant_source=quant_source,
        quant_notice=quant_notice,
        quant_scores=quant_scores,
        table=table,
        missing_fields=missing_fields,
        override_fields=override_fields,
        resolution=resolution,
        local_input_table=local_input_table,
        unentered_items=unentered_items,
    )


def _blocked_inputs_response(
    bid: BidAnnouncement,
    payload: EvaluationRequest,
    inputs: _EvaluationInputs,
    institution_regime: str | None,
    db: Session,
) -> EvaluationResponse:
    """공통 입력 확정이 막힌 단계에 맞는 차단 응답을 조립합니다."""
    rule_result = inputs.rule_result
    assert rule_result is not None
    if inputs.block_kind == "rule":
        response = _blocked_response(
            bid,
            rule_result,
            str(inputs.block_code),
            inputs.block_message or "계산 조건을 충족하지 않았습니다.",
        )
        if rule_result.negotiation_variant is not None:
            response.negotiation_rate_distribution = NegotiationRateDistribution(
                **get_negotiation_stats(db, rule_result.negotiation_variant)
            )
        return response
    if inputs.block_kind in {
        "lwlt",
        "pred_price",
        "local_quant",
        "tech_non_price",
        "quant_table",
    }:
        response = _blocked_response(
            bid,
            rule_result,
            str(inputs.block_code),
            inputs.block_message or "계산 조건을 충족하지 않았습니다.",
        )
        if isinstance(inputs.quant_table, LocalQuantScoreTable):
            response.quant_score_table = _quant_table_payload(
                inputs.quant_table, inputs.band, inputs.band_note
            )
        return response

    scenarios = _scenario_prices(bid, payload.price_scenarios, institution_regime)
    assert inputs.pred_price is not None
    if inputs.block_kind == "band":
        assert inputs.quant_table is not None
        return _quant_band_unresolved_response(
            bid,
            payload,
            rule_result,
            inputs.pred_price,
            scenarios,
            inputs.quant_table,
            inputs.band_note,
        )
    if inputs.block_kind == "quant_violation":
        assert inputs.quant_table is not None
        assert inputs.band is not None
        return _quant_violation_response(
            bid,
            payload,
            rule_result,
            inputs.pred_price,
            scenarios,
            inputs.quant_table,
            inputs.band,
            inputs.band_note,
            inputs.violations,
        )
    assert inputs.block_kind == "score_table"
    assert inputs.resolution is not None
    return _score_table_missing_response(
        bid=bid,
        payload=payload,
        rule_result=rule_result,
        pred_price=inputs.pred_price,
        scenarios=scenarios,
        missing_fields=inputs.missing_fields,
        override_fields=inputs.override_fields,
        quant_table=inputs.quant_table,
        band=inputs.band,
        band_note=inputs.band_note,
        resolution=inputs.resolution,
        estimated_price_source=inputs.estimated_price_source,
    )


def _analyze_bid(
    bid: BidAnnouncement,
    payload: EvaluationRequest,
    request: Request,
    db: Session,
    institution: G2BDemandInstitution | None = None,
    institution_loaded: bool = False,
    attachment_regime: str | None = None,
    method_reclass: str | None = None,
    method_reclass_rule_key: str | None = None,
    method_reclass_row: MethodReclassification | None = None,
) -> EvaluationResponse:
    """규칙 판별과 점수 계산을 도메인 모듈에 위임한 채 분석 응답을 조립합니다.

    판별은 evaluation_rules, 계산은 evaluation_scoring, 모델 출처는 predict_price_api 가 정본이며,
    그들이 값을 주지 못하는 구간은 추측하지 않고 차단합니다. attachment_regime·method_reclass 는
    호출부가 한 번 조회해 넘긴 첨부 판별 갈래와 재분류 판정이며, 여기서 다시 조회하지 않습니다.
    """
    raw_data = bid.raw_data if isinstance(bid.raw_data, dict) else {}
    estimated_price, estimated_price_source = _effective_estimated_price(
        bid, payload.qualification_input
    )
    ignored_user_price = (
        estimated_price_source == "announcement"
        and payload.qualification_input.estimated_price is not None
    )
    if not institution_loaded:
        institution = _demand_institution_for_bid(db, bid)
    institution_regime = classify_contract_regime(institution)
    contract_regime = describe_contract_regime(raw_data, bid.cntrct_mthd_nm, institution)

    def with_contract_regime(response: EvaluationResponse) -> EvaluationResponse:
        response.contract_regime = ContractRegimeDescription(**contract_regime)
        response.disqualification_status = disqualification_status(
            payload.qualification_input.disqualification
        )
        if ignored_user_price:
            response.warnings.append(
                "공고 추정가격이 있어 사용자 입력 추정가격은 구간 판정에 사용하지 않았습니다."
            )
        return response

    inputs = _resolve_evaluation_inputs(
        bid=bid,
        qualification=payload.qualification_input,
        raw_data=raw_data,
        institution=institution,
        institution_regime=institution_regime,
        estimated_price=estimated_price,
        estimated_price_source=estimated_price_source,
        attachment_regime=attachment_regime,
        method_reclass=method_reclass,
        method_reclass_rule_key=method_reclass_rule_key,
        method_reclass_row=method_reclass_row,
    )
    if inputs.is_blocked:
        return with_contract_regime(
            _blocked_inputs_response(bid, payload, inputs, institution_regime, db)
        )

    assert inputs.rule_result is not None
    assert inputs.table is not None
    assert inputs.quant_scores is not None
    assert inputs.resolution is not None
    assert inputs.pred_price is not None
    scenarios = _scenario_prices(bid, payload.price_scenarios, institution_regime)

    return with_contract_regime(
        _success_response(
            bid=bid,
            payload=payload,
            rule_result=inputs.rule_result,
            table=inputs.table,
            pred_price=inputs.pred_price,
            scenarios=scenarios,
            provenance=_model_provenance(payload, request, db),
            override_fields=inputs.override_fields,
            quant_scores=inputs.quant_scores,
            quant_table=inputs.quant_table,
            band=inputs.band,
            band_note=inputs.band_note,
            resolution=inputs.resolution,
            estimated_price_source=inputs.estimated_price_source,
            quant_source=inputs.quant_source,
            quant_notice=inputs.quant_notice,
        )
    )


@router.post("/analyze", response_model=EvaluationResponse, summary="적격심사 정량평가 통합 분석")
def analyze_evaluation(
    payload: EvaluationRequest,
    request: Request,
    db: Session = Depends(get_db),
    user: CustomUser = Depends(require_current_user),
) -> EvaluationResponse:
    """
    적격심사 정량평가 및 투찰 금액 통합 분석.

    서버가 다음을 한 번에 수행:
    1. 공고 조회 (bid_id)
    2. 적격심사 규칙 판별 (category, 낙찰방법, 하한율 등)
    3. 가격점수, 낙찰하한율 기준 최저 투찰금액, 최저 투찰률 역산 계산
    4. 복수예가 시나리오별 종합 평가
    5. 분석 성공 시 스냅샷 저장 (실패해도 응답은 정상 반환)

    소유권: 요청 사용자 본인만 접근 가능 (인증된 사용자에서 user_id 추출).
    """
    enforce_anonymous_api_quota(request, user)
    bid = _get_bid_or_404(db, payload.bid_id)
    institution = _demand_institution_for_bid(db, bid)
    # 같은 요청에서 분석과 스냅샷 문맥이 같은 공고를 두 번 해석하므로 조회는 한 번만 합니다.
    attachment_regime = lookup_attachment_regime_for_bid(db, bid)
    # 판정 행의 근거 인용·통과점수는 별표 9(수요기관 지정형) 공고의 인쇄값 근거로 함께 씁니다.
    method_reclass_row = lookup_method_reclassification_for_bid(db, bid)
    method_reclass, method_reclass_rule_key = reclass_verdict_and_rule_key(method_reclass_row)
    response = _analyze_bid(
        bid,
        payload,
        request,
        db,
        institution,
        institution_loaded=True,
        attachment_regime=attachment_regime,
        method_reclass=method_reclass,
        method_reclass_rule_key=method_reclass_rule_key,
        method_reclass_row=method_reclass_row,
    )

    # 차단된 경우도 스냅샷으로 남깁니다. 저장 실패가 응답을 막지는 못합니다.
    if response.status in ("success", "blocked"):
        raw_data = bid.raw_data if isinstance(bid.raw_data, dict) else {}
        institution_regime = classify_contract_regime(institution)
        sido_code, sido_name = institution_sido(institution)
        rule_context = resolve_evaluation_rule_from_raw_data(
            category=bid.category,
            raw_data=raw_data,
            institution_name_fallback=bid.dminstt_nm,
            cntrct_mthd_nm=bid.cntrct_mthd_nm,
            institution_regime=institution_regime,
            region_code=sido_code,
            region_name=sido_name,
            local_service_type=payload.qualification_input.local_service_type,
            education_institution=is_education_institution(institution),
            attachment_regime=attachment_regime,
            method_reclass=method_reclass_row or method_reclass,
            method_reclass_rule_key=method_reclass_rule_key,
        )
        input_json = {
            "bid_id": payload.bid_id,
            "selected_model": payload.selected_model,
            "candidate_bid_amount": payload.candidate_bid_amount,
            "qualification_input": payload.qualification_input.model_dump(mode="json"),
            "price_scenarios": (
                [s.model_dump(mode="json") for s in payload.price_scenarios]
                if payload.price_scenarios
                else None
            ),
        }
        _save_snapshot_async(
            db=db,
            user_id=user.id,
            bid_id=bid.id,
            rule_id=response.rule_id or "BLOCKED",
            model_id=response.actual_model or "unknown",
            model_version="1.0",
            input_json=input_json,
            result_json=response.model_dump(mode="json"),
            evidence_items=[],  # 증빙은 별도 API로 관리
            contract_regime=rule_context.contract_regime,
            institution_code=rule_context.institution_code,
            institution_name=rule_context.institution_name,
            region_code=rule_context.region_code,
            region_name=rule_context.region_name,
        )

    return response


# =============================================================================
# 무상태 투찰가 추천 계산 엔드포인트
# =============================================================================

# 발주처 참가업체 수 요약에 쓰는 최근 낙찰 결과 표본 상한. 금액 산식에는 넣지 않습니다.
PARTICIPANT_COUNT_SAMPLE_LIMIT = 500


def _resolve_recommend_bid(db: Session, payload: EvaluationRecommendRequest) -> BidAnnouncement:
    """공고 키(bid_id 또는 bid_ntce_no+차수)로 공고를 찾습니다. 없으면 404."""
    if payload.bid_id is not None:
        return _get_bid_or_404(db, payload.bid_id)
    if payload.bid_ntce_no:
        query = select(BidAnnouncement).where(BidAnnouncement.bid_ntce_no == payload.bid_ntce_no)
        if payload.bid_ntce_ord:
            query = query.where(BidAnnouncement.bid_ntce_ord == payload.bid_ntce_ord)
        bid = db.execute(query.order_by(BidAnnouncement.id.desc())).scalars().first()
        if bid is None:
            raise HTTPException(status_code=404, detail="공고를 찾을 수 없습니다.")
        return bid
    raise HTTPException(status_code=422, detail="bid_id 또는 bid_ntce_no 중 하나는 필요합니다.")


def _member_qualification_facts(db: Session, user_id: int) -> AccountQualificationFact | None:
    """로그인 회원의 정량 원자료. 없으면 None."""
    return db.execute(
        select(AccountQualificationFact).where(AccountQualificationFact.user_id == user_id)
    ).scalar_one_or_none()


@dataclass(frozen=True)
class _RecommendInputs:
    """추천 계산용으로 합쳐진 정량 입력과 부가 정보."""

    qualification: QualificationInput
    reputation_grade_required: list[str]
    warnings: list[str]
    manual_score_from_member: bool = False


def _is_tech_qualification_bid(bid: BidAnnouncement) -> bool:
    """기술용역 적격심사 공고인지 판별합니다. 회원 정량값 대체 여부를 가릅니다."""
    raw_data = bid.raw_data if isinstance(bid.raw_data, dict) else {}
    method_name, _, _ = resolve_method_name(
        raw_data.get("sucsfbidMthdNm"), raw_data.get("sucsfbidMthdCd")
    )
    return is_servc_tech_qualification(raw_data.get("srvceDivNm"), method_name)


def _build_recommend_inputs(
    overrides: RecommendationOverrides,
    facts: AccountQualificationFact | None,
    *,
    allow_member_non_price: bool = True,
) -> _RecommendInputs:
    """요청 수정값 > 회원 원자료 > 빈 값 우선순위로 추천 입력을 만듭니다.

    회원 신인도 원자료는 항목별로 고른 평점(dict)이면 그대로 쓰고, 구형 항목 코드
    목록(list)이면 선택지가 하나인 항목만 레지스트리로 환산하고 나머지는 '평점 선택
    필요'로 남깁니다. 요청 수정값 reputation_items 는 항목별로 회원 값보다 우선하며,
    수정값이 없는 항목은 회원 저장 평점을 그대로 씁니다.
    allow_member_non_price 가 False 인 기술용역 공고는 회원 프로필의 일반용역 정량점수를
    비가격 점수로 대체하지 않습니다. 비가격 점수는 공고마다 평가되기 때문입니다.
    """
    warnings: list[str] = []
    stored_values: dict[str, float] = {}
    stored_needs: list[str] = []
    if facts is not None and facts.reputation_items:
        conversion = convert_reputation_codes(facts.reputation_items)
        stored_values = dict(conversion.values)
        stored_needs = list(conversion.needs_grade_selection)
    override_items = dict(overrides.reputation_items or {})
    reputation_items = {**stored_values, **override_items} or None
    reputation_grade_required = [code for code in stored_needs if code not in override_items]
    if reputation_grade_required:
        warnings.append(
            "회원 신인도 항목 중 평점 선택이 필요한 항목이 있습니다: "
            + ", ".join(reputation_grade_required)
            + ". 요청 수정값(reputation_items)으로 지정해야 합니다."
        )

    management_grade = overrides.management_grade
    if management_grade is None and facts is not None:
        management_grade = facts.credit_grade

    manual_score = overrides.manual_non_price_score
    manual_score_from_member = False
    if (
        manual_score is None
        and allow_member_non_price
        and facts is not None
        and facts.non_price_quant_score is not None
    ):
        manual_score = float(facts.non_price_quant_score)
        manual_score_from_member = True

    return _RecommendInputs(
        qualification=QualificationInput(
            quant_items=dict(overrides.quant_items or {}),
            management_grade=management_grade,
            reputation_items=reputation_items,
            estimated_price=overrides.estimated_price,
            manual_non_price_score=manual_score,
            local_service_type=overrides.local_service_type,
            max_price_score=overrides.max_price_score,
            multiplier=overrides.multiplier,
            pass_threshold=overrides.pass_threshold,
            base_rate=overrides.base_rate,
            disqualification=overrides.disqualification,
        ),
        reputation_grade_required=reputation_grade_required,
        warnings=warnings,
        manual_score_from_member=manual_score_from_member,
    )


def _recommend_institution_features(bid: BidAnnouncement) -> dict[str, Any]:
    """기관 이력 조회에 필요한 최소 특징만 모읍니다(features.py 와 같은 입력 키)."""
    return {
        "dminstt_nm": bid.dminstt_nm,
        "ntce_instt_nm": bid.ntce_instt_nm,
        "category": bid.category,
        "openg_dt": bid.openg_dt,
        "bid_clse_dt": bid.bid_clse_dt,
        "bid_ntce_dt": bid.bid_ntce_dt,
    }


def _recommend_prediction(
    bid: BidAnnouncement,
    selected_model: str | None,
    request: Request,
    db: Session,
    user: CustomUser,
) -> RecommendationPrediction:
    """AI 예측가와 근거 재료를 조회합니다. 예측 실패도 사유만 담고 예외를 올리지 않습니다."""
    requested_model = selected_model
    actual_model: str | None = None
    fallback_used = False
    fallback_reason: str | None = None
    optimal_price: int | None = None
    predicted_rate: float | None = None
    predicted_rate_low: float | None = None
    predicted_rate_high: float | None = None
    predicted_price_low: int | None = None
    predicted_price_high: int | None = None
    extreme_prediction_warning = False
    wide_interval_warning = False
    lwlt_missing = False
    uncertainty_warning: str | None = None
    floor_applied = False
    floor_rate: float | None = None
    floor_notice: str | None = None
    floor_interval_notice: str | None = None
    floor_price_raised = False
    raw_prediction_rate: float | None = None
    raw_optimal_price: int | None = None
    base_resolution = resolve_base_amount(db, bid)
    response_base_amount_notice: str | None = None
    try:
        response = predict_price_api(
            PredictPriceRequest(bid_id=bid.id, selected_model=selected_model, user_price=None),
            request,
            db,
            user,
        )
    except HTTPException as exc:
        if exc.status_code == 429:
            # 쿼터 초과는 예측 불가가 아닙니다. 대체 응답으로 숨기면 한도가
            # 적용되지 않은 것과 같으므로 그대로 올립니다.
            raise
        fallback_used = True
        fallback_reason = _prediction_error_reason(exc)
    else:
        requested_model = response.requested_model
        actual_model = response.model_id
        fallback_used = response.fallback_used
        fallback_reason = response.fallback_reason
        optimal_price = response.optimal_price
        predicted_rate = response.prediction_rate
        predicted_rate_low = response.rate_low
        predicted_rate_high = response.rate_high
        predicted_price_low = response.price_low
        predicted_price_high = response.price_high
        extreme_prediction_warning = response.extreme_prediction_warning
        wide_interval_warning = response.wide_interval_warning
        lwlt_missing = response.lwlt_missing
        uncertainty_warning = response.uncertainty_warning
        floor_applied = response.floor_applied
        floor_rate = response.floor_rate
        floor_notice = response.floor_notice
        floor_interval_notice = response.floor_interval_notice
        floor_price_raised = response.floor_price_raised
        raw_prediction_rate = response.raw_prediction_rate
        raw_optimal_price = response.raw_optimal_price
        response_base_amount_notice = response.base_amount_notice

    stats = lookup_institution_stats(_recommend_institution_features(bid), db)
    sample_count = int(stats.get("inst_sample_cnt", 0.0))
    average_rate = float(stats.get("inst_hist_rate", 0.0)) * 100.0
    return RecommendationPrediction(
        optimal_price=optimal_price,
        predicted_rate=predicted_rate,
        predicted_rate_low=predicted_rate_low,
        predicted_rate_high=predicted_rate_high,
        predicted_price_low=predicted_price_low,
        predicted_price_high=predicted_price_high,
        requested_model=requested_model,
        actual_model=actual_model,
        fallback_used=fallback_used,
        fallback_reason=fallback_reason,
        institution_average_rate=round(average_rate, 4),
        institution_sample_count=sample_count,
        institution_rate_is_fallback=sample_count <= 0,
        extreme_prediction_warning=extreme_prediction_warning,
        wide_interval_warning=wide_interval_warning,
        lwlt_missing=lwlt_missing,
        uncertainty_warning=uncertainty_warning,
        floor_applied=floor_applied,
        floor_rate=floor_rate,
        floor_notice=floor_notice,
        floor_interval_notice=floor_interval_notice,
        floor_price_raised=floor_price_raised,
        base_amount=base_resolution.amount,
        base_amount_source=base_resolution.source,
        base_amount_is_public_basis=base_resolution.is_public_basis,
        base_amount_notice=response_base_amount_notice,
        is_unit_price_basis=base_resolution.is_unit_price,
        comparison_amount=base_resolution.comparison_amount,
        comparison_source=base_resolution.comparison_source,
        unit_price_notice=base_resolution.unit_price_notice,
        raw_prediction_rate=raw_prediction_rate,
        raw_optimal_price=raw_optimal_price,
    )


def _participant_count_stats(db: Session, bid: BidAnnouncement) -> ParticipantCountStats:
    """발주처 과거 참가업체 수(prtcptCnum) 요약. 금액 산식에는 넣지 않습니다."""
    if not bid.dminstt_nm:
        return ParticipantCountStats()
    rows = (
        db.execute(
            select(BidResult.raw_data)
            .where(BidResult.dminstt_nm == bid.dminstt_nm, BidResult.category == bid.category)
            .order_by(BidResult.rl_openg_dt.desc())
            .limit(PARTICIPANT_COUNT_SAMPLE_LIMIT)
        )
        .scalars()
        .all()
    )
    summary = summarize_participant_counts(
        [count for count in map(extract_participant_count, rows) if count is not None]
    )
    return ParticipantCountStats(
        sample_count=summary.sample_count,
        average=(format_decimal_plain(summary.average) if summary.average is not None else None),
        minimum=summary.minimum,
        maximum=summary.maximum,
    )


def _non_price_score_items(breakdown: NonPriceBreakdown) -> list[NonPriceScoreItem]:
    """항목별 내역을 근거 문장 재료로 옮깁니다. 경영상태는 수행능력에서 분리합니다."""
    rows = (
        ("performance", "수행능력", breakdown.performance - breakdown.management),
        ("management", "경영상태", breakdown.management),
        ("labor_plan", "근로조건 이행계획", breakdown.labor_plan),
        ("reputation", "신인도", breakdown.reputation),
    )
    return [
        NonPriceScoreItem(item_key=key, item_name=name, score=format_decimal_plain(value))
        for key, name, value in rows
    ]


# 사정률 실측 범위의 대체 scope 를 근거 문장에 쓸 명칭으로 옮깁니다.
SAJEONG_SCOPE_LABELS: dict[str, str] = {
    SCOPE_INSTITUTION: "발주처",
    SCOPE_REGION: "시·도",
    SCOPE_CATEGORY: "업종",
}


@dataclass(frozen=True)
class _MeasuredRateRange:
    """사정률 실측 분포. 최저·최고와 10·50·90분위 예정가격 배수, 근거 문장."""

    rate_low: Decimal
    rate_high: Decimal
    p10_ratio: Decimal | None
    p50_ratio: Decimal | None
    p90_ratio: Decimal | None
    notice: str


def _rate_ratio(value: Any) -> Decimal | None:
    """저장된 사정률 퍼센트를 0 초과 100 이하 예정가격 배수로 바꿉니다."""
    if value is None:
        return None
    try:
        percent = Decimal(str(value))
    except (ArithmeticError, TypeError, ValueError):
        return None
    if percent <= 0 or percent > 100:
        return None
    return percent / Decimal("100")


def _measured_rate_range(db: Session, bid: BidAnnouncement) -> _MeasuredRateRange | None:
    """사정률 실측 최솟값·최댓값과 분위수를 예정가격 배수로 바꿔 돌려줍니다.

    `institution_sajeong_rate_stats` 를 발주처 -> 시·도 -> 업종 순으로 조회해 선택된 scope 의
    min_rate/max_rate 를 씁니다. p10_rate/p50_rate/p90_rate 가 있으면 예상 사정률 중심과
    시나리오 근거로 함께 넘깁니다. 표본이 없거나 비율이 0 이하 또는 100 초과이거나 최솟값이
    최댓값보다 크면 None 을 돌려주어 호출자가 이론 범위를 유지하게 합니다. 저장값은 퍼센트
    포인트이므로 100 으로 나눠 compute_price_bounds 가 받는 예정가격 배수로 맞춥니다.
    """
    stats = lookup_sajeong_rate_range(bid.dminstt_nm, bid.category, session=db)
    scope = str(stats.get("scope") or SCOPE_NONE)
    min_rate = stats.get("min_rate")
    max_rate = stats.get("max_rate")
    if scope == SCOPE_NONE or min_rate is None or max_rate is None:
        return None
    try:
        low_pct = Decimal(str(min_rate))
        high_pct = Decimal(str(max_rate))
    except (ArithmeticError, TypeError, ValueError):
        return None
    if low_pct <= 0 or high_pct <= 0 or low_pct > 100 or high_pct > 100 or high_pct < low_pct:
        return None

    sample_count = int(stats.get("sample_count") or 0)
    scope_label = SAJEONG_SCOPE_LABELS.get(scope, "업종")
    scope_name = str(stats.get("institution_name") or "").strip()
    subject = f"{scope_label} '{scope_name}'" if scope_name else scope_label
    notice = (
        f"과거 실측 사정률입니다. {subject} 기준 표본 {sample_count}건의 "
        f"예정가격/기초금액 최저 {format_decimal_plain(low_pct)}%·"
        f"최고 {format_decimal_plain(high_pct)}%를 적용했습니다."
    )
    return _MeasuredRateRange(
        rate_low=low_pct / Decimal("100"),
        rate_high=high_pct / Decimal("100"),
        p10_ratio=_rate_ratio(stats.get("p10_rate")),
        p50_ratio=_rate_ratio(stats.get("p50_rate")),
        p90_ratio=_rate_ratio(stats.get("p90_rate")),
        notice=notice,
    )


@dataclass(frozen=True)
class _MemberPricePlan:
    """보완 투찰률 계산에 쓰는 예상 사정률 중심과 시나리오 예정가격."""

    center_rate: Decimal
    center_rate_source: Literal["p50", "theoretical"]
    reference_pred_price: Decimal
    scenarios: tuple[tuple[str, str, Decimal], ...]


def _won_amount(amount: Decimal) -> Decimal:
    """금액을 원 단위로 ROUND_HALF_UP 확정합니다."""
    return amount.quantize(Decimal("1"), rounding=ROUND_HALF_UP)


def _member_price_plan(
    base_amount: Decimal,
    measured: _MeasuredRateRange | None,
    rate_low: Decimal,
    rate_high: Decimal,
) -> _MemberPricePlan:
    """예상 사정률 중심과 하단·기준·상단 시나리오 예정가격을 정합니다.

    실측 50분위가 있으면 그 값을 중심으로 p10·p50·p90 을 씁니다. 없으면 이론 범위
    중심(기초금액 그대로, 배수 1.0)과 사정률 하한·상한을 씁니다. 분위 순서가 깨진
    저장값은 신뢰하지 않고 이론 범위로 물러납니다.
    """
    if measured is not None and measured.p50_ratio is not None:
        center = measured.p50_ratio
        low = measured.p10_ratio if measured.p10_ratio is not None else rate_low
        high = measured.p90_ratio if measured.p90_ratio is not None else rate_high
        source: Literal["p50", "theoretical"] = "p50"
        if low > center or center > high:
            center, low, high, source = Decimal("1"), rate_low, rate_high, "theoretical"
    else:
        center, low, high, source = Decimal("1"), rate_low, rate_high, "theoretical"

    scenarios = (
        ("하단", "lower", _won_amount(base_amount * low)),
        ("기준", "base", _won_amount(base_amount * center)),
        ("상단", "upper", _won_amount(base_amount * high)),
    )
    reference_pred_price = next(price for _, kind, price in scenarios if kind == "base")
    return _MemberPricePlan(
        center_rate=center,
        center_rate_source=source,
        reference_pred_price=reference_pred_price,
        scenarios=scenarios,
    )


def _build_member_bid(
    *,
    table: ScoreTable,
    non_price_score: Decimal,
    band: QuantScoreBand | None,
    effective_lwlt: Decimal | None,
    plan: _MemberPricePlan,
) -> MemberBidRecommendation:
    """resolve_price_compensation 을 추천 경로에 연결해 보완 투찰가를 만듭니다.

    공고 낙찰하한율이 없으면 하한율을 추측하지 않고 unverifiable 로 남깁니다.
    추천 금액·투찰률은 기준(중심) 시나리오의 판정 결과를 그대로 옮기며, 여기서 다시
    계산하지 않습니다. 정량점수 1점 민감도는 Q+1 로 한 번 더 판정한 effective_rate_percent
    차이입니다. Q+1 이 정량 배점 합계를 넘으면 계산하지 않습니다.
    """
    center_percent = format_decimal_plain(plan.center_rate * Decimal("100"))
    if effective_lwlt is None:
        return MemberBidRecommendation(
            status="unverifiable",
            reason="공고에 낙찰하한율이 없어 보완 투찰률과 추천 금액을 확정하지 못했습니다.",
            center_rate_percent=center_percent,
            center_rate_source=plan.center_rate_source,
        )

    result = resolve_price_compensation(
        pass_threshold=table.pass_threshold,
        non_price_score=non_price_score,
        base_rate=table.base_rate,
        max_price_score=table.max_price_score,
        multiplier=table.multiplier,
        announcement_lwlt_rate=effective_lwlt,
        reference_pred_price=plan.reference_pred_price,
        scenarios=plan.scenarios,
        flat_ratio=table.flat_ratio,
        flat_score=table.flat_score,
    )
    base_row = next(
        (row for row in result.scenarios if row.scenario_type == "base"),
        None,
    )
    bid_amount = (
        int(base_row.complement_bid_amount)
        if base_row is not None and base_row.complement_bid_amount is not None
        else None
    )
    bid_rate_percent = (
        format(base_row.verified_price_ratio * Decimal("100"), "f")
        if base_row is not None and base_row.verified_price_ratio is not None
        else None
    )

    rate_change: str | None = None
    if result.score_status != "impossible" and (
        band is None or non_price_score + Decimal("1") <= band.total_limit
    ):
        next_result = resolve_price_compensation(
            pass_threshold=table.pass_threshold,
            non_price_score=non_price_score + Decimal("1"),
            base_rate=table.base_rate,
            max_price_score=table.max_price_score,
            multiplier=table.multiplier,
            announcement_lwlt_rate=effective_lwlt,
            reference_pred_price=plan.reference_pred_price,
            scenarios=plan.scenarios,
            flat_ratio=table.flat_ratio,
            flat_score=table.flat_score,
        )
        rate_change = format_decimal_plain(
            next_result.effective_rate_percent - result.effective_rate_percent
        )

    reason = (
        "필요 가격점수가 배점한도를 넘어 통과할 수 없습니다. 투찰을 권장하지 않습니다."
        if result.score_status == "impossible"
        else None
    )
    return MemberBidRecommendation(
        status=result.score_status,
        reason=reason,
        bid_amount=bid_amount,
        bid_rate_percent=bid_rate_percent,
        center_rate_percent=center_percent,
        center_rate_source=plan.center_rate_source,
        rate_change_per_point_pp=rate_change,
        compensation=_price_compensation_payload(result),
    )


def _lookup_win_distribution_stats(
    *,
    db: Session,
    bid: BidAnnouncement,
    lwlt_rate: Decimal | None,
) -> dict[str, Any] | None:
    """확정된 낙찰하한율의 승리 구간 분위표를 한 번만 조회합니다.

    분포와 분산 추천가가 같은 조회 결과를 쓰도록 호출부가 이 값을 넘깁니다.
    """
    if lwlt_rate is None:
        return None
    return lookup_win_interval_quantiles(
        db,
        bid.dminstt_nm,
        lwlt_rate,
        category=bid.category or "Servc",
    )


def _win_distribution_payload(
    *,
    stats: dict[str, Any] | None,
    base_amount: Decimal | None,
) -> WinDistributionPayload | None:
    """분위 조회 결과를 회원 입력과 무관한 분포 응답으로 바꿉니다."""
    if stats is None:
        return None
    distribution = win_distribution(stats, base_amount=base_amount)
    return WinDistributionPayload(
        quantile_rates=[format_decimal_plain(value) for value in distribution.quantiles],
        quantile_percentiles=list(distribution.percentiles),
        band_low_rate=format_decimal_plain(distribution.band_low_rate),
        band_high_rate=format_decimal_plain(distribution.band_high_rate),
        band_low_amount=distribution.band_low_amount,
        band_high_amount=distribution.band_high_amount,
        sample_count=distribution.sample_count,
        scope=distribution.scope,
        scope_name=distribution.scope_name,
        window_days=distribution.window_days,
    )


def _build_dispersed_bid(
    *,
    bid: BidAnnouncement,
    base_amount: Decimal,
    lwlt_rate: Decimal | None,
    member_bid: MemberBidRecommendation,
    user_key: str,
    stats: dict[str, Any] | None,
) -> DispersedBidPayload | None:
    """승리 구간 분위표에서 사용자·공고별로 다른 지점을 골라 추천가를 만듭니다.

    AI 예측가와 정량점수 기준 최저 통과 금액은 바꾸지 않습니다. 분위표가 없거나
    보완 투찰가를 확정하지 못하면 None 을 돌려주어 화면이 기존 표시를 유지하게
    합니다. 같은 사용자가 같은 공고를 다시 계산하면 같은 금액이 나옵니다.
    """
    if lwlt_rate is None or member_bid.status in ("impossible", "unverifiable"):
        return None
    if (
        member_bid.bid_amount is None
        or member_bid.bid_rate_percent is None
        or member_bid.center_rate_percent is None
    ):
        return None

    if stats is None:
        return None
    quantiles = tuple(stats["quantiles"])
    if not quantiles:
        return None

    # user_dispersed_bid 는 회원 보완 투찰률을 퍼센트로 받습니다. 비율로 바꿔
    # 넘기면 내부 회원 하한이 실제 금액의 1/100 로 줄어 클립이 걸리지 않습니다.
    floor_rate_percent = Decimal(str(member_bid.bid_rate_percent))
    center_rate = Decimal(str(member_bid.center_rate_percent))
    # 보완 투찰가의 금액은 4자리 비율 격자를 거치므로 분위 보간 금액과 원 단위에서
    # 어긋날 수 있습니다. 화면과 시험이 보는 하한은 member_bid 금액으로 맞춥니다.
    floor_amount = int(member_bid.bid_amount)
    try:
        dispersed = user_dispersed_bid(
            base_amount=base_amount,
            quantiles=quantiles,
            member_floor_rate=floor_rate_percent,
            center_sajeong_rate=center_rate,
            user_key=user_key,
            notice_key=f"{bid.bid_ntce_no}-{bid.bid_ntce_ord or ''}",
            floor_amount=floor_amount,
        )
    except ValueError:
        logger.warning("분산 추천가 계산을 건너뜁니다: 공고 %s", bid.bid_ntce_no, exc_info=True)
        return None

    # 분산 금액을 회원 하한으로 다시 덮어쓰지 않습니다. 하한은 계산 입력으로만
    # 쓰고, 표시 하한보다 낮게 나온 한 건만 그 금액으로 올립니다.
    amount = dispersed.amount
    if amount < floor_amount:
        amount = floor_amount
    clipped = dispersed.clipped
    # 표시 투찰률은 항상 표시 금액에서 다시 계산합니다. 분위 투찰률을 그대로 쓰면
    # 화면의 금액과 투찰률이 서로 다른 근원이 됩니다.
    rate_percent = (Decimal(amount) / base_amount * Decimal("100")).quantize(
        Decimal("0.0001"), rounding=ROUND_HALF_UP
    )
    band = dispersed_band_bounds(
        base_amount=base_amount,
        quantiles=quantiles,
        member_floor_rate=floor_rate_percent,
        center_sajeong_rate=center_rate,
        floor_amount=floor_amount,
    )
    distribution = win_distribution(stats, base_amount=base_amount)

    return DispersedBidPayload(
        amount=amount,
        rate_percent=format_decimal_plain(rate_percent),
        quantile=format_decimal_plain(
            dispersed.quantile.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
        ),
        source=dispersed.source,
        clipped=clipped,
        band_low_amount=band.low_amount,
        band_high_amount=band.high_amount,
        band_low_rate=format_decimal_plain(band.low_rate),
        band_high_rate=format_decimal_plain(band.high_rate),
        quantile_rates=[format_decimal_plain(value) for value in distribution.quantiles],
        quantile_percentiles=list(distribution.percentiles),
        sample_count=distribution.sample_count,
        scope=distribution.scope,
        scope_name=distribution.scope_name,
        window_days=distribution.window_days,
    )


def _recommend_price_bounds(
    inputs: _EvaluationInputs,
    breakdown: NonPriceBreakdown,
    rate_low: Decimal,
    rate_high: Decimal,
) -> RecommendationPriceBounds:
    """사정률 범위로 최저가·최상가를 확정합니다. 범위 산출은 호출자가 정합니다.

    실측 범위가 있으면 그 값을, 없으면 이론 범위(기초금액 ±2%/±3%)를 호출자가 넘깁니다.
    범위를 인자로 받는 순수 함수 compute_price_bounds 에 금액 계산을 위임하며, 그 산식은
    바꾸지 않습니다.
    공고 낙찰하한율이 미상이면 하한 제약 없이 점수 조건으로만 구간을 계산하고, 하한율
    보증이 없는 최저가는 비워 둡니다.
    """
    assert inputs.table is not None
    assert inputs.pred_price is not None
    lwlt_unknown = inputs.effective_lwlt is None
    bounds = compute_price_bounds(
        base_amount=inputs.pred_price,
        rate_low=rate_low,
        rate_high=rate_high,
        pass_threshold=inputs.table.pass_threshold,
        non_price_score=breakdown.total,
        base_rate=inputs.table.base_rate,
        max_price_score=inputs.table.max_price_score,
        multiplier=inputs.table.multiplier,
        # 하한율 미상은 '하한 제약 없음' 으로 계산합니다. 역산 함수가 None 을 받으면
        # 하한율을 적용하지 않은 통과 구간을 돌려줍니다.
        announcement_lwlt_rate=None if lwlt_unknown else inputs.effective_lwlt,
        flat_ratio=inputs.table.flat_ratio,
        flat_score=inputs.table.flat_score,
    )
    reasons = list(bounds.reasons)
    if lwlt_unknown:
        reasons.append("공고에 낙찰하한율이 없어 하한율 보증이 있는 최저가를 확정하지 못했습니다.")
    return RecommendationPriceBounds(
        status=bounds.status,
        min_bid_amount=(
            None
            if lwlt_unknown
            else (int(bounds.min_bid_amount) if bounds.min_bid_amount is not None else None)
        ),
        max_bid_amount=(int(bounds.max_bid_amount) if bounds.max_bid_amount is not None else None),
        min_pred_price=(int(bounds.min_pred_price) if bounds.min_pred_price is not None else None),
        max_pred_price=(int(bounds.max_pred_price) if bounds.max_pred_price is not None else None),
        ratio_low=(
            format_decimal_plain(bounds.ratio_low) if bounds.ratio_low is not None else None
        ),
        ratio_high=(
            format_decimal_plain(bounds.ratio_high) if bounds.ratio_high is not None else None
        ),
        rate_low_percent=format_decimal_plain(rate_low * Decimal("100")),
        rate_high_percent=format_decimal_plain(rate_high * Decimal("100")),
        reasons=reasons,
    )


def _applied_member_quant(
    qualification: QualificationInput, quant_table: QuantScoreTable | None = None
) -> dict[str, Any]:
    """화면에 되돌릴 경영상태·신인도. 계산에 쓴 회원 원자료와 공고 수정값의 합입니다."""
    if isinstance(quant_table, LocalQuantScoreTable):
        local_grade = find_local_credit_grade(quant_table, qualification.management_grade)
        return {
            "applied_management_grade": (
                local_grade.grade_group
                if local_grade is not None
                else qualification.management_grade
            ),
            "applied_reputation_items": {},
        }
    grade = find_credit_grade(qualification.management_grade)
    applied_items: dict[str, str] = {}
    for code, raw in (qualification.reputation_items or {}).items():
        applied_items[str(code)] = format_decimal_plain(Decimal(str(raw)))
    return {
        "applied_management_grade": (
            grade.grade_group if grade is not None else qualification.management_grade
        ),
        "applied_reputation_items": applied_items,
    }


@router.post(
    "/recommend",
    response_model=EvaluationRecommendResponse,
    summary="무상태 투찰가 추천 계산",
)
def recommend_evaluation(
    payload: EvaluationRecommendRequest,
    request: Request,
    db: Session = Depends(get_db),
    user: CustomUser = Depends(require_current_user),
) -> EvaluationRecommendResponse:
    """로그인 회원의 정량 원자료를 자동 기입해 AI 예측가·최저가·최상가 근거 재료를 계산합니다.

    저장하지 않습니다(무상태). 규칙 판별·정량 환산·통과 구간 역산은 /analyze 와 같은 함수를
    재사용하며, 결격 입력을 생략하면 '미확인'으로 계산합니다. 사정률 범위는 발주처 -> 시·도
    -> 업종 순으로 조회한 과거 실측 최솟값·최댓값을 쓰고, 표본이 없으면 이론 범위(기초금액
    ±2%/±3%)로 물러납니다. 어느 쪽을 썼는지 rate_source·rate_notice 로 알립니다.
    """
    # 쿼터는 아래 _recommend_prediction 이 부르는 predict_price_api 가 한 번만
    # 차감합니다. 여기서 또 차감하면 같은 사용자 버킷이 두 번 늘어 실효 한도가
    # 절반으로 줄어듭니다.
    bid = _resolve_recommend_bid(db, payload)
    base_resolution = resolve_base_amount(db, bid)
    facts = _member_qualification_facts(db, user.id)
    built = _build_recommend_inputs(
        payload.overrides,
        facts,
        allow_member_non_price=not _is_tech_qualification_bid(bid),
    )
    qualification = built.qualification

    raw_data = bid.raw_data if isinstance(bid.raw_data, dict) else {}
    institution = _demand_institution_for_bid(db, bid)
    institution_regime = classify_contract_regime(institution)
    contract_regime = describe_contract_regime(raw_data, bid.cntrct_mthd_nm, institution)
    estimated_price, estimated_price_source = _effective_estimated_price(bid, qualification)
    ignored_user_price = (
        estimated_price_source == "announcement" and qualification.estimated_price is not None
    )

    # 입력표를 그리는 사전 요청은 AI 예측가를 조회하지 않습니다. 예측은 사용자가
    # [점수 반영해 다시 계산]을 누른 분석 요청에서만 수행합니다.
    method_reclass_row = lookup_method_reclassification_for_bid(db, bid)
    method_reclass, method_reclass_rule_key = reclass_verdict_and_rule_key(method_reclass_row)
    not_applicable = prediction_not_applicable(raw_data, method_reclass=method_reclass)
    negotiation_prediction_excluded = negotiation_price_prediction_excluded(
        raw_data, method_reclass=method_reclass
    )
    prediction = (
        _recommend_prediction(bid, payload.selected_model, request, db, user)
        if payload.with_prediction
        and not_applicable is None
        and not negotiation_prediction_excluded
        else None
    )
    if prediction is not None and prediction.optimal_price is not None:
        floor_miss_risk = build_floor_miss_risk(
            session=db,
            institution_name=bid.dminstt_nm,
            category=bid.category,
            base_amount=base_resolution.amount,
            predicted_price=prediction.optimal_price,
            raw_data=raw_data,
            bid_name=bid.bid_ntce_nm,
            base_amount_source=base_resolution.source or "budget",
            comparison_amount=base_resolution.comparison_amount,
            comparison_source=base_resolution.comparison_source,
        )
        if floor_miss_risk is not None:
            prediction = prediction.model_copy(
                update={"floor_miss_risk": FloorMissRiskNotice(**floor_miss_risk)}
            )
    prediction_not_applicable_notice = (
        PredictionNotApplicableNotice(**not_applicable.as_detail())
        if not_applicable is not None
        else None
    )
    negotiation_notice = negotiation_price_prediction(raw_data, method_reclass=method_reclass)
    negotiation_notice_payload = (
        NegotiationPricePredictionNotice(**negotiation_notice.as_detail())
        if negotiation_notice is not None
        else None
    )
    participant_stats = _participant_count_stats(db, bid)
    measured_rate = _measured_rate_range(db, bid)
    rate_source = RATE_SOURCE_MEASURED if measured_rate is not None else RATE_SOURCE_THEORETICAL
    rate_notice = measured_rate.notice if measured_rate is not None else THEORETICAL_RATE_NOTICE
    inputs = _resolve_evaluation_inputs(
        bid=bid,
        qualification=qualification,
        raw_data=raw_data,
        institution=institution,
        institution_regime=institution_regime,
        estimated_price=estimated_price,
        estimated_price_source=estimated_price_source,
        attachment_regime=lookup_attachment_regime_for_bid(db, bid),
        method_reclass=method_reclass,
        method_reclass_rule_key=method_reclass_rule_key,
        method_reclass_row=method_reclass_row,
        manual_score_from_member=built.manual_score_from_member,
    )
    warnings = list(built.warnings)
    reputation_grade_required = built.reputation_grade_required
    # 시·도 배점표로 계산하는 공고는 조달청 별표 11 평점 선택을 요구하지 않습니다.
    if isinstance(inputs.quant_table, LocalQuantScoreTable):
        reputation_grade_required = []
        warnings = [w for w in warnings if not w.startswith("회원 신인도 항목 중")]
    local_input_payload = (
        _quant_table_payload(inputs.local_input_table, inputs.band, inputs.band_note)
        if inputs.local_input_table is not None
        else None
    )
    if ignored_user_price:
        warnings.append(
            "공고 추정가격이 있어 사용자 입력 추정가격은 구간 판정에 사용하지 않았습니다."
        )

    rule_result = inputs.rule_result
    if inputs.is_blocked:
        restricted_notice = (
            _restricted_lowest_price_notice(raw_data, inputs.block_code, method_reclass)
            if prediction is not None
            else None
        )
        blocked_lower_bound = inputs.effective_lwlt
        if blocked_lower_bound is None and restricted_notice is not None:
            blocked_lower_bound = _announcement_lwlt_rate(raw_data)
        win_distribution_view = _win_distribution_payload(
            stats=_lookup_win_distribution_stats(
                db=db,
                bid=bid,
                lwlt_rate=inputs.effective_lwlt,
            ),
            base_amount=inputs.pred_price or _announcement_pred_price(bid),
        )
        return EvaluationRecommendResponse(
            status="blocked",
            blocked=True,
            blocked_reason=f"{inputs.block_code}: {inputs.block_message}",
            rule_id=inputs.rule.rule_id if inputs.rule is not None else None,
            rule_name=inputs.rule.description if inputs.rule is not None else None,
            rule_basis=_rule_basis(bid, rule_result) if rule_result is not None else None,
            contract_regime=ContractRegimeDescription(**contract_regime),
            disqualification_status=disqualification_status(qualification.disqualification),
            rate_source=rate_source,
            rate_notice=rate_notice,
            base_rate=(_as_percent(inputs.rule.base_rate) if inputs.rule is not None else None),
            lower_bound_rate=(
                float(blocked_lower_bound) if blocked_lower_bound is not None else None
            ),
            prediction=prediction,
            restricted_lowest_price=restricted_notice,
            prediction_not_applicable=prediction_not_applicable_notice,
            negotiation_price_prediction=negotiation_notice_payload,
            win_distribution=win_distribution_view,
            participant_stats=participant_stats,
            warnings=[*warnings, *(rule_result.warnings if rule_result is not None else [])],
            quant_score_table=(
                _quant_table_payload(inputs.quant_table, inputs.band, inputs.band_note)
                if isinstance(inputs.quant_table, LocalQuantScoreTable)
                else None
            ),
            reputation_grade_required=reputation_grade_required,
            **_applied_member_quant(qualification, inputs.quant_table),
        )

    assert inputs.rule is not None
    assert inputs.table is not None
    assert inputs.quant_scores is not None
    assert inputs.rule_result is not None
    assert inputs.pred_price is not None

    breakdown = build_non_price_breakdown(
        performance=inputs.quant_scores.performance,
        management=inputs.quant_scores.management,
        labor_plan=inputs.quant_scores.labor_plan,
        reputation=inputs.quant_scores.reputation,
    )
    non_price_score = breakdown.total
    required_price_score = inputs.table.pass_threshold - non_price_score
    if measured_rate is not None:
        rate_low = measured_rate.rate_low
        rate_high = measured_rate.rate_high
    else:
        theoretical = generate_pred_price_scenarios(
            inputs.pred_price,
            is_local_contract=_is_local_contract(bid, institution_regime),
        )
        rate_low, rate_high = theoretical_rate_range(theoretical.range_rate)
    price_bounds = _recommend_price_bounds(inputs, breakdown, rate_low, rate_high)
    bounds_blocked = price_bounds.status != "ok"
    unentered_note = ""
    shortfall = required_price_score - inputs.table.max_price_score
    unentered_limit = sum(
        (item.limit or Decimal("0") for item in inputs.unentered_items), Decimal("0")
    )
    if bounds_blocked and Decimal("0") < shortfall <= unentered_limit:
        unentered_names = ", ".join(item.item_name for item in inputs.unentered_items)
        unentered_note = f" (배점표 항목 {unentered_names}: 입력하지 않아 0점으로 계산했습니다.)"
    # 보완 투찰률 기반 추천가는 통과 구간 확정 여부와 별개로 계산합니다. 필요 가격점수가
    # 배점한도를 넘으면 이 결과가 impossible 로 남아 화면이 투찰 비권장을 표시합니다.
    member_plan = _member_price_plan(inputs.pred_price, measured_rate, rate_low, rate_high)
    member_bid = _build_member_bid(
        table=inputs.table,
        non_price_score=non_price_score,
        band=inputs.band,
        effective_lwlt=inputs.effective_lwlt,
        plan=member_plan,
    )
    distribution_stats = _lookup_win_distribution_stats(
        db=db,
        bid=bid,
        lwlt_rate=inputs.effective_lwlt,
    )
    win_distribution_view = _win_distribution_payload(
        stats=distribution_stats,
        base_amount=inputs.pred_price,
    )
    dispersed_bid = _build_dispersed_bid(
        bid=bid,
        base_amount=inputs.pred_price,
        lwlt_rate=inputs.effective_lwlt,
        member_bid=member_bid,
        user_key=str(user.id),
        stats=distribution_stats,
    )
    member_recommendation = (
        None
        if bounds_blocked or prediction is None
        else member_recommended_price(
            prediction.optimal_price, price_bounds.min_bid_amount, price_bounds.max_bid_amount
        )
    )
    # 범위 폭은 AI 예측가를 만든 기준 금액(predictions.py 와 같은 공고 기준액)에
    # 서빙 모델 실측 오차를 곱해 정합니다. 오차를 읽지 못하면 범위를 비웁니다.
    accuracy = load_serving_accuracy() if member_recommendation is not None else None
    member_band = member_recommended_band(
        member_price=(member_recommendation.price if member_recommendation is not None else None),
        reference_amount=_announcement_pred_price(bid),
        error_pp=(
            accuracy.get("rmse_display")
            if accuracy is not None and accuracy.get("available")
            else None
        ),
        min_bid_amount=price_bounds.min_bid_amount,
        max_bid_amount=price_bounds.max_bid_amount,
    )

    return EvaluationRecommendResponse(
        status="blocked" if bounds_blocked else "success",
        blocked=bounds_blocked,
        blocked_reason=(
            "PRICE_BOUNDS_UNRESOLVED: " + "; ".join(price_bounds.reasons) + unentered_note
            if bounds_blocked
            else None
        ),
        rule_id=inputs.rule.rule_id,
        rule_name=inputs.rule.description,
        rule_basis=_rule_basis(bid, inputs.rule_result),
        contract_regime=ContractRegimeDescription(**contract_regime),
        disqualification_status=disqualification_status(qualification.disqualification),
        rate_source=rate_source,
        rate_notice=rate_notice,
        base_rate=_as_percent(inputs.table.base_rate),
        lower_bound_rate=(
            float(inputs.effective_lwlt) if inputs.effective_lwlt is not None else None
        ),
        max_price_score=format_decimal_plain(inputs.table.max_price_score),
        non_price_score=format_decimal_plain(non_price_score),
        pass_threshold=format_decimal_plain(inputs.table.pass_threshold),
        required_price_score=format_decimal_plain(required_price_score),
        non_price_items=_non_price_score_items(breakdown),
        reputation_grade_required=reputation_grade_required,
        **_applied_member_quant(qualification, inputs.quant_table),
        local_quant_input_table=local_input_payload,
        quant_source=inputs.quant_source,
        quant_notice=inputs.quant_notice,
        score_table=_rule_score_table_payload(
            inputs.rule,
            [],
            inputs.override_fields,
            inputs.resolution,
            inputs.estimated_price_source,
            applied_max_price_score=inputs.table.max_price_score,
            applied_multiplier=inputs.table.multiplier,
        ),
        quant_score_table=(
            _quant_table_payload(inputs.quant_table, inputs.band, inputs.band_note)
            if inputs.quant_table is not None
            else None
        ),
        prediction=prediction,
        prediction_not_applicable=prediction_not_applicable_notice,
        negotiation_price_prediction=negotiation_notice_payload,
        price_bounds=price_bounds,
        member_bid=member_bid,
        dispersed_bid=dispersed_bid,
        win_distribution=win_distribution_view,
        member_recommended_price=(
            member_recommendation.price if member_recommendation is not None else None
        ),
        member_recommendation_basis=(
            member_recommendation.basis if member_recommendation is not None else None
        ),
        member_recommended_low=(member_band.low if member_band is not None else None),
        member_recommended_high=(member_band.high if member_band is not None else None),
        member_recommended_error_pp=(
            float(member_band.error_pp) if member_band is not None else None
        ),
        member_range_clipped_by_score=(
            None
            if member_band is None
            else bool(
                (
                    member_recommendation is not None
                    and member_recommendation.basis in ("raised_to_min", "lowered_to_max")
                )
                or member_band.clipped_low
                or member_band.clipped_high
            )
        ),
        participant_stats=participant_stats,
        warnings=[
            *warnings,
            *inputs.rule_result.warnings,
            *(inputs.resolution.warnings if inputs.resolution is not None else []),
        ],
    )


# =============================================================================
# 별표 규칙 메타 엔드포인트
# =============================================================================

# 산식 카드의 별표 표를 채우는 메타. 규칙 값은 evaluation_rules.py 가 유일한 정본이며
# 이 계층은 값을 만들지 않고 직렬화만 합니다. 이 목록은 조달청 별표 20종만 노출하며,
# 지방계약 시·도 규칙은 계산 경로에 있지만 목록에는 넣지 않아 범위를 응답에 명시합니다.
SERVC_RULE_META_SCOPE_NOTE = (
    "이 목록은 조달청 일반용역 적격심사 별표 20종만 담습니다. 지방계약 시·도 자체 별표 "
    "규칙과 공기업·공단 등 확인된 기관 12곳의 자체 산식은 낙찰하한율 계산에 쓰지만 이 "
    "목록에는 넣지 않았습니다. 확인 기관 중 국토교통부·환경부·한국석유공사 3곳은 원문 "
    "적용 범위 조항이 하위 조직(소속기관·지사·사무소)을 적용 주체로 명시해, 그 하위 조직 "
    "공고에도 각 기관 규칙으로 판정합니다."
)


def _rule_band_rates(rule: EvaluationRule) -> list[str]:
    """규칙의 추정가격 구간에 인쇄된 낙찰하한율을 중복 없이 내림차순으로 모읍니다.

    대표값(lwlt_rate)이 None 인 지방·기관 규칙은 구간값으로만 하한율을 알 수 있습니다.
    값은 float 를 거치지 않고 format_decimal_plain 문자열로 내보냅니다.
    """
    rates = {
        format_decimal_plain(band.lwlt_rate)
        for band in (rule.price_bands or ())
        if band.lwlt_rate is not None
    }
    return sorted(rates, key=Decimal, reverse=True)


def _serialize_rule_meta(
    rule: EvaluationRule, *, include_band_rates: bool = True
) -> dict[str, str | list[str] | None]:
    """규칙 객체를 산식 표 여섯 열과 식별자, 그리고 선언 배점표로 옮깁니다.

    기준비율·낙찰하한율과 배점표(B·k·T)는 float 를 거치지 않고 format_decimal_plain
    문자열로 내거나, 규칙이 확정하지 못한 값은 null 로 냅니다. float 로 바꾸면 표시에
    반올림 오차가 생깁니다. 구간 하한율은 선택 필드 lwlt_band_rates 로 내보내며, 구간
    값이 없는 규칙은 빈 목록입니다. 조달청 별표 20종 목록은 종전과 같은 키 집합을
    유지하도록 include_band_rates=False 로 호출합니다(그 20종에는 구간값이 없습니다).
    """
    payload: dict[str, str | list[str] | None] = {
        "rule_id": rule.rule_id,
        "service_type": rule.service_type,
        "table_name": rule.table_name,
        "description": rule.description,
        "effective_date": rule.effective_date,
        "source": rule.source,
        "base_rate": format_decimal_plain(rule.base_rate),
        "lwlt_rate": (format_decimal_plain(rule.lwlt_rate) if rule.lwlt_rate is not None else None),
        "max_price_score": (
            format_decimal_plain(rule.max_price_score) if rule.max_price_score is not None else None
        ),
        "multiplier": (
            format_decimal_plain(rule.multiplier) if rule.multiplier is not None else None
        ),
        "pass_threshold": (
            format_decimal_plain(rule.pass_threshold) if rule.pass_threshold is not None else None
        ),
        "score_table_source": rule.score_table_source,
    }
    if include_band_rates:
        payload["lwlt_band_rates"] = _rule_band_rates(rule)
    return payload


@router.get("/rules", summary="일반용역 적격심사 별표 규칙 메타 목록")
def list_evaluation_rules_meta(
    request: Request,
    bid_id: int | None = None,
    db: Session = Depends(get_db),
    user: CustomUser | None = Depends(get_current_user),
) -> dict[str, Any]:
    """산식 카드의 별표 표를 채울 조달청 일반용역 적격심사 별표 20종 메타를 돌려줍니다.

    값은 evaluation_rules.py 의 현행 규칙 상수에서 그대로 읽습니다. 여기서 값을 만들지 않습니다.
    지방계약 시·도 자체 별표 규칙과 공기업·공단 등 확인된 기관 12곳의 자체 산식은 코드에
    있으나 이 목록에는 넣지 않고 scope_note 로 그 범위를 알립니다. 그중 국토교통부·환경부·
    한국석유공사는 원문 적용 범위가 하위 조직까지 미쳐 그 하위 조직 공고도 기관 규칙으로
    판정한다는 사실을 scope_note 에 함께 밝힙니다.
    bid_id 가 주어지면 그 공고에 매칭된 별표를 matched_rule 로 함께 돌려주고, 매칭되지
    않으면 null 로 두고 목록만 돌려줍니다. 규칙 목록은 공개 정보라 인증 없이 열리지만,
    bid_id 로 공고·첨부 판별 정보를 조회하는 경로는 로그인과 API 쿼터를 요구합니다.
    """
    matched_rule: dict[str, str | list[str] | None] | None = None
    if bid_id is not None:
        if user is None:
            raise HTTPException(status_code=401, detail="로그인이 필요합니다.")
        enforce_anonymous_api_quota(request, user)
        bid = _get_bid_or_404(db, bid_id)
        raw_data = bid.raw_data if isinstance(bid.raw_data, dict) else {}
        institution = _demand_institution_for_bid(db, bid)
        institution_regime = classify_contract_regime(institution)
        sido_code, sido_name = institution_sido(institution)
        method_reclass_row = lookup_method_reclassification_for_bid(db, bid)
        method_reclass, method_reclass_rule_key = reclass_verdict_and_rule_key(method_reclass_row)
        resolution = resolve_evaluation_rule_from_raw_data(
            category=bid.category,
            raw_data=raw_data,
            institution_name_fallback=bid.dminstt_nm,
            cntrct_mthd_nm=bid.cntrct_mthd_nm,
            institution_regime=institution_regime,
            region_code=sido_code,
            region_name=sido_name,
            education_institution=is_education_institution(institution),
            attachment_regime=lookup_attachment_regime_for_bid(db, bid),
            method_reclass=method_reclass_row or method_reclass,
            method_reclass_rule_key=method_reclass_rule_key,
        )
        matched = resolution.rule
        if matched is not None:
            matched_rule = _serialize_rule_meta(matched)

    return {
        "scope_note": SERVC_RULE_META_SCOPE_NOTE,
        "rules": [
            _serialize_rule_meta(rule, include_band_rates=False) for rule in POST_20260727_RULES
        ],
        "matched_rule": matched_rule,
    }


# =============================================================================
# 프로필 CRUD
# =============================================================================


@router.get(
    "/profiles", response_model=list[EvaluationProfileResponse], summary="내 평가 프로필 목록"
)
def list_evaluation_profiles(
    db: Session = Depends(get_db),
    user: CustomUser = Depends(require_current_user),
):
    """로그인한 사용자의 적격심사 정량평가 프로필 목록을 조회합니다."""
    profiles = (
        db.execute(
            select(BidEvaluationProfile)
            .where(BidEvaluationProfile.user_id == user.id)
            .order_by(BidEvaluationProfile.created_at.desc())
        )
        .scalars()
        .all()
    )

    return [
        EvaluationProfileResponse(
            id=p.id,
            user_id=p.user_id,
            name=p.name,
            framework=p.framework,
            input_schema_version=p.input_schema_version,
            input_json=p.input_json,
            created_at=p.created_at,
            updated_at=p.updated_at,
        )
        for p in profiles
    ]


@router.post(
    "/profiles",
    response_model=EvaluationProfileResponse,
    status_code=201,
    summary="평가 프로필 생성",
)
def create_evaluation_profile(
    payload: EvaluationProfileCreate,
    db: Session = Depends(get_db),
    user: CustomUser = Depends(require_current_user),
):
    """새 평가 프로필을 생성합니다. 동일 사용자 내 프로필명은 유일해야 합니다."""
    # 동일명 중복 검사
    existing = db.execute(
        select(BidEvaluationProfile).where(
            BidEvaluationProfile.user_id == user.id,
            BidEvaluationProfile.name == payload.name,
        )
    ).scalar_one_or_none()
    if existing:
        raise HTTPException(status_code=409, detail="이미 사용 중인 프로필명입니다.")

    profile = BidEvaluationProfile(
        user_id=user.id,
        name=payload.name,
        framework=payload.framework,
        input_schema_version=payload.input_schema_version,
        input_json=payload.input_json,
    )
    db.add(profile)
    db.commit()
    db.refresh(profile)

    return EvaluationProfileResponse(
        id=profile.id,
        user_id=profile.user_id,
        name=profile.name,
        framework=profile.framework,
        input_schema_version=profile.input_schema_version,
        input_json=profile.input_json,
        created_at=profile.created_at,
        updated_at=profile.updated_at,
    )


@router.get(
    "/profiles/{profile_id}", response_model=EvaluationProfileResponse, summary="평가 프로필 상세"
)
def get_evaluation_profile(
    profile_id: int,
    db: Session = Depends(get_db),
    user: CustomUser = Depends(require_current_user),
):
    """내 프로필 하나를 조회합니다. 타 사용자 프로필은 404로 차단합니다."""
    profile = _get_profile_or_404(db, profile_id, user.id)
    return EvaluationProfileResponse(
        id=profile.id,
        user_id=profile.user_id,
        name=profile.name,
        framework=profile.framework,
        input_schema_version=profile.input_schema_version,
        input_json=profile.input_json,
        created_at=profile.created_at,
        updated_at=profile.updated_at,
    )


@router.put(
    "/profiles/{profile_id}", response_model=EvaluationProfileResponse, summary="평가 프로필 수정"
)
def update_evaluation_profile(
    profile_id: int,
    payload: EvaluationProfileUpdate,
    db: Session = Depends(get_db),
    user: CustomUser = Depends(require_current_user),
):
    """내 프로필을 수정합니다. 타 사용자 프로필은 404로 차단합니다."""
    profile = _get_profile_or_404(db, profile_id, user.id)

    if payload.name is not None:
        # 변경하려는 이름이 다른 내 프로필과 중복되는지 확인
        existing = db.execute(
            select(BidEvaluationProfile).where(
                BidEvaluationProfile.user_id == user.id,
                BidEvaluationProfile.name == payload.name,
                BidEvaluationProfile.id != profile_id,
            )
        ).scalar_one_or_none()
        if existing:
            raise HTTPException(status_code=409, detail="이미 사용 중인 프로필명입니다.")
        profile.name = payload.name

    if payload.framework is not None:
        profile.framework = payload.framework
    if payload.input_schema_version is not None:
        profile.input_schema_version = payload.input_schema_version
    if payload.input_json is not None:
        profile.input_json = payload.input_json

    db.commit()
    db.refresh(profile)

    return EvaluationProfileResponse(
        id=profile.id,
        user_id=profile.user_id,
        name=profile.name,
        framework=profile.framework,
        input_schema_version=profile.input_schema_version,
        input_json=profile.input_json,
        created_at=profile.created_at,
        updated_at=profile.updated_at,
    )


@router.delete("/profiles/{profile_id}", status_code=204, summary="평가 프로필 삭제")
def delete_evaluation_profile(
    profile_id: int,
    db: Session = Depends(get_db),
    user: CustomUser = Depends(require_current_user),
):
    """내 프로필을 삭제합니다. 타 사용자 프로필은 404로 차단합니다."""
    profile = _get_profile_or_404(db, profile_id, user.id)
    db.delete(profile)
    db.commit()
    return None


# =============================================================================
# 스냅샷 CRUD
# =============================================================================


@router.get(
    "/snapshots", response_model=list[EvaluationSnapshotResponse], summary="내 분석 스냅샷 목록"
)
def list_evaluation_snapshots(
    bid_id: int | None = None,
    db: Session = Depends(get_db),
    user: CustomUser = Depends(require_current_user),
):
    """로그인한 사용자의 분석 스냅샷 목록을 조회합니다. bid_id로 필터링 가능."""
    query = (
        select(BidEvaluationSnapshot)
        .options(selectinload(BidEvaluationSnapshot.evidence_items))
        .where(BidEvaluationSnapshot.user_id == user.id)
    )
    if bid_id is not None:
        query = query.where(BidEvaluationSnapshot.bid_id == bid_id)
    query = query.order_by(BidEvaluationSnapshot.created_at.desc())

    snapshots = db.execute(query).scalars().all()

    return [
        EvaluationSnapshotResponse(
            id=s.id,
            bid_id=s.bid_id,
            user_id=s.user_id,
            rule_id=s.rule_id,
            model_id=s.model_id,
            model_version=s.model_version,
            input_json=s.input_json,
            result_json=s.result_json,
            created_at=s.created_at,
            evidence_items=[
                EvidenceMetadata(
                    item_code=e.item_code,
                    issuer=e.issuer,
                    reference_no=e.reference_no,
                    valid_from=e.valid_from,
                    valid_to=e.valid_to,
                    note=e.note,
                )
                for e in s.evidence_items
            ],
        )
        for s in snapshots
    ]


@router.post(
    "/snapshots",
    response_model=EvaluationSnapshotResponse,
    status_code=201,
    summary="분석 스냅샷 저장",
)
def create_evaluation_snapshot(
    payload: EvaluationSnapshotCreate,
    request: Request,
    db: Session = Depends(get_db),
    user: CustomUser = Depends(require_current_user),
):
    """분석 스냅샷을 직접 저장합니다. (통합 분석 API가 자동 저장하므로 보통은 불필요)"""
    enforce_anonymous_api_quota(request, user)
    # 공고 존재 확인
    _get_bid_or_404(db, payload.bid_id)

    snapshot = BidEvaluationSnapshot(
        bid_id=payload.bid_id,
        user_id=user.id,
        rule_id=payload.rule_id,
        model_id=payload.model_id,
        model_version=payload.model_version,
        input_json=payload.input_json,
        result_json=payload.result_json,
    )
    db.add(snapshot)
    db.flush()

    for evidence in payload.evidence_items:
        evidence_obj = BidEvaluationEvidence(
            snapshot_id=snapshot.id,
            item_code=evidence.item_code,
            issuer=evidence.issuer,
            reference_no=evidence.reference_no,
            valid_from=evidence.valid_from,
            valid_to=evidence.valid_to,
            note=evidence.note,
        )
        db.add(evidence_obj)

    db.commit()
    db.refresh(snapshot)

    return EvaluationSnapshotResponse(
        id=snapshot.id,
        bid_id=snapshot.bid_id,
        user_id=snapshot.user_id,
        rule_id=snapshot.rule_id,
        model_id=snapshot.model_id,
        model_version=snapshot.model_version,
        input_json=snapshot.input_json,
        result_json=snapshot.result_json,
        created_at=snapshot.created_at,
        evidence_items=[
            EvidenceMetadata(
                item_code=e.item_code,
                issuer=e.issuer,
                reference_no=e.reference_no,
                valid_from=e.valid_from,
                valid_to=e.valid_to,
                note=e.note,
            )
            for e in snapshot.evidence_items
        ],
    )


@router.get(
    "/snapshots/{snapshot_id}",
    response_model=EvaluationSnapshotResponse,
    summary="분석 스냅샷 상세",
)
def get_evaluation_snapshot(
    snapshot_id: int,
    db: Session = Depends(get_db),
    user: CustomUser = Depends(require_current_user),
):
    """내 스냅샷 하나를 조회합니다. 타 사용자 스냅샷은 404로 차단합니다."""
    snapshot = _get_snapshot_or_404(db, snapshot_id, user.id)
    return EvaluationSnapshotResponse(
        id=snapshot.id,
        bid_id=snapshot.bid_id,
        user_id=snapshot.user_id,
        rule_id=snapshot.rule_id,
        model_id=snapshot.model_id,
        model_version=snapshot.model_version,
        input_json=snapshot.input_json,
        result_json=snapshot.result_json,
        created_at=snapshot.created_at,
        evidence_items=[
            EvidenceMetadata(
                item_code=e.item_code,
                issuer=e.issuer,
                reference_no=e.reference_no,
                valid_from=e.valid_from,
                valid_to=e.valid_to,
                note=e.note,
            )
            for e in snapshot.evidence_items
        ],
    )


@router.delete("/snapshots/{snapshot_id}", status_code=204, summary="분석 스냅샷 삭제")
def delete_evaluation_snapshot(
    snapshot_id: int,
    db: Session = Depends(get_db),
    user: CustomUser = Depends(require_current_user),
):
    """내 스냅샷을 삭제합니다. 타 사용자 스냅샷은 404로 차단합니다."""
    snapshot = _get_snapshot_or_404(db, snapshot_id, user.id)
    db.delete(snapshot)
    db.commit()
    return None
