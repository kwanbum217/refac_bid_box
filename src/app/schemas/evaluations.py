"""
src/app/schemas/evaluations.py

일반용역 적격심사 정량평가 및 투찰 금액 분석 Pydantic 입출력 스키마.
분석 요청(EvaluationRequest)과 분석 결과 응답(EvaluationResponse),
사용자 평가 프로필, 증빙 메타데이터, 복수예가 시나리오 평가 스키마를 정의합니다.

설계 문서: docs/design/servc_qualification_evaluation_design_20260909.md
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from src.app.core.timeutil import utcnow

# ============================================================================
# 증빙 서류 메타데이터 스키마
# ============================================================================


class EvidenceMetadata(BaseModel):
    """적격심사 증빙 서류 메타데이터.

    원문 파일 경로나 바이너리 데이터는 저장하지 않고 메타데이터만 관리합니다.
    """

    model_config = ConfigDict(from_attributes=True)

    item_code: str = Field(
        ...,
        description="평가 항목 코드 (performance/management/labor_plan/credibility)",
        examples=["performance", "management", "labor_plan"],
    )
    issuer: str = Field(..., description="발급기관명", examples=["한국소프트웨어산업협회"])
    reference_no: str = Field(..., description="문서/증빙 일련번호", examples=["KOSA-2026-00123"])
    valid_from: date | None = Field(None, description="유효기간 시작일 (YYYY-MM-DD)")
    valid_to: date | None = Field(None, description="유효기간 만료일 (YYYY-MM-DD)")
    note: str | None = Field(None, description="비고 및 메모")


# ============================================================================
# 사용자 정량평가 자격심사 입력 스키마
# ============================================================================


class QualificationInput(BaseModel):
    """사용자 적격심사 정량평가 자격 입력값.

    입력 항목 구성과 배점한도는 적용 별표의 규칙 선언(quant_score_table)이 정본입니다.
    경영상태는 자유 입력 대신 별표 10 신용평가등급 선택(management_grade)으로 받고,
    신인도는 단일 가감점 입력 대신 별표 11 가점·감점 항목 합계(reputation_items)로 받습니다.
    배점표에 없는 항목에 값을 넣거나 배점한도를 넘기면 서버가 계산을 막고 사유를 알립니다.
    """

    model_config = ConfigDict(from_attributes=True)

    quant_items: dict[str, float] = Field(
        default_factory=dict,
        description=(
            "적용 별표 배점표의 심사항목별 입력값. 키는 quant_score_table 의 item_key"
            "(performance/equipment/technical_capacity/labor_plan/insurance_payment_ability 등), "
            "값은 점수입니다. 시·도 배점표의 equipment(수집·운반차량 확보)와 technical_capacity 도 "
            "표에 있을 때만 받습니다. "
            "배점표에 없는 항목 키나 배점한도 초과 값은 서버가 계산을 막습니다."
        ),
    )
    management_grade: str | None = Field(
        default=None,
        description=(
            "경영상태 신용평가등급 표기(별표 10). 예: 'BBB+', 'AAA'. 배점한도 20점 기준과 "
            "10점 기준을 서버가 구분해 점수로 환산합니다. 별표 9 는 상대 감점 방식으로 환산합니다."
        ),
    )
    reputation_items: dict[str, float] | None = Field(
        default=None,
        description=(
            "신인도 가점·감점 항목별 선택값(별표 11). 키는 항목 코드, 값은 평점입니다. "
            "서버가 합계를 내고 가점 상한 4.25(산업재해 감점 시 3.0)·감점 상한 -5.0 을 적용합니다."
        ),
    )
    estimated_price: int | None = Field(
        default=None,
        gt=0,
        description="공고에 추정가격이 없을 때만 구간 판정에 쓰고, 공고 값이 있으면 무시합니다.",
    )
    # 구형 경로 호환 필드입니다. quant_items·management_grade·reputation_items 가 없을 때만
    # 쓰이며, 값은 여전히 적용 별표 배점한도로 검증되어 초과하면 계산이 막힙니다.
    performance_score: float = Field(
        default=0.0,
        ge=0.0,
        description="(구형) 이행실적 점수. quant_items 가 있으면 쓰지 않습니다.",
    )
    management_score: float = Field(
        default=0.0,
        ge=0.0,
        description="(구형) 경영상태 점수. management_grade 가 있으면 쓰지 않습니다.",
    )
    labor_plan_score: float = Field(
        default=0.0, ge=0.0, description="(구형) 근로조건 이행계획 점수. 별표 2 에만 허용됩니다."
    )
    credibility_score: float = Field(
        default=0.0, description="(구형) 신인도 가감점. reputation_items 가 있으면 쓰지 않습니다."
    )
    disqualification: bool | None = Field(
        default=None,
        description=(
            "결격사유 해당 여부. True/False 를 명시하면 그 값을 그대로 계산에 쓰고, 필드를 "
            "생략하면 '미확인'으로 보아 결격 없이 점수를 계산합니다. 계산 결과는 같지만 응답의 "
            "disqualification_status 가 not_checked 로 달라집니다(결격 체크박스 제거 대응)."
        ),
    )
    evidence_date: date | None = Field(
        default=None,
        description="증빙 서류 기준일 (입찰공고일 또는 마감일 기준 확인)",
    )
    # 아래 셋은 공고문의 적격심사 배점표에서 사용자가 읽어 입력합니다.
    # 규칙 레지스트리에 넣지 않는 이유는 실측으로 확정하지 못했기 때문입니다.
    # DB 550만 건에서 확정한 것은 별표 식별 문자열과 낙찰하한율 둘뿐이고,
    # 가격배점과 계수와 통과점수는 별표마다 다른데 공고 데이터에 들어 있지
    # 않습니다. 참고 자료의 배점표는 추정가격 구간축이라 용역 종류별 별표축과
    # 대응하지 않으며 그 값으로 실측 하한율이 재현되지도 않습니다. 추측한 값을
    # 레지스트리에 박으면 전 별표에 틀린 점수가 적용되므로 사용자 입력으로
    # 받습니다. 셋 중 하나라도 없으면 점수 계산을 차단합니다.
    max_price_score: float | None = Field(
        default=None,
        gt=0.0,
        le=100.0,
        description="가격 배점한도 B. 공고문 적격심사 배점표에서 입력",
    )
    multiplier: float | None = Field(
        default=None,
        gt=0.0,
        le=100.0,
        description="가격평점 계수 k. 공고문 적격심사 배점표에서 입력",
    )
    pass_threshold: float | None = Field(
        default=None,
        gt=0.0,
        le=100.0,
        description="적격 통과점수 T. 공고문 적격심사 배점표에서 입력",
    )
    base_rate: float | None = Field(
        default=None,
        ge=0.80,
        le=0.95,
        description=(
            "가격점수 산식 기준비율(소수, 예: 0.88). 지방계약에서 시·도 기준이 확보되지 않아 "
            "사용자가 B·k·통과점수와 함께 직접 입력할 때만 씁니다."
        ),
    )
    manual_non_price_score: float | None = Field(
        default=None,
        ge=0.0,
        le=100.0,
        description=(
            "LOCAL 규칙에서 사용자가 직접 입력하는 비가격 정량점수(Q)입니다. 배점표가 있는 "
            "시·도도 총점을 입력하면 항목 입력 대신 씁니다. 서버가 검증하지 않습니다."
        ),
    )
    local_service_type: str | None = Field(
        default=None,
        description=(
            "LOCAL 시·도 별표의 용역 세부유형 선택값(예: GENERAL, SIMPLE_LABOR). "
            "단순노무 여부처럼 적용 별표가 갈리는데 낙찰방법명으로 확정되지 않을 때 씁니다."
        ),
    )


# ============================================================================
# 복수예가 시나리오 입력 및 결과 스키마
# ============================================================================


class PriceScenarioConfig(BaseModel):
    """복수예가 시나리오 구성 파라미터.

    기초금액 기준 사정율 변동 범위(예: 국가계약 +-2%, 지방계약 +-3%)를 반영한 시나리오입니다.
    """

    model_config = ConfigDict(from_attributes=True)

    scenario_name: str = Field(
        ...,
        description="시나리오명 (하단/기준/상단 또는 사용자 지정 명칭)",
        examples=["하단", "기준", "상단"],
    )
    scenario_type: str = Field(
        default="base",
        description="시나리오 구분 (lower/base/upper/custom)",
        examples=["lower", "base", "upper"],
    )
    estimated_price: int = Field(
        ...,
        gt=0,
        description="시나리오 예정가격 (원)",
    )
    variance_rate: float | None = Field(
        default=None,
        description="기초금액 대비 사정율/변동율 (예: -0.02, 0.0, +0.02)",
    )


class ScenarioEvaluationResult(BaseModel):
    """시나리오별 적격심사 가격점수 및 총점 평가 결과."""

    model_config = ConfigDict(from_attributes=True)

    scenario_name: str = Field(
        ...,
        description="시나리오명 (하단/기준/상단 등)",
    )
    scenario_type: str = Field(
        default="base",
        description="시나리오 구분 (lower/base/upper/custom)",
    )
    estimated_price: int = Field(
        ...,
        description="해당 시나리오의 예정가격 (원)",
    )
    bid_to_estimated_ratio: float = Field(
        ...,
        description="투찰율/사정율 비율 x = ROUND_HALF_UP(입찰금액 / 예정가격, 4자리)",
    )
    price_score: float | None = Field(
        default=None,
        description="입찰가격 평점 P = B - k * |(기준비율 - x) * 100|",
    )
    qualification_score: float | None = Field(
        default=None,
        description="정량평가 종합점수 Q (수행능력 + 근로조건이행계획 + 신인도)",
    )
    total_score: float | None = Field(
        default=None,
        description="종합평가 점수 (총점 = Q + P)",
    )
    pass_threshold: float | None = Field(
        default=None,
        description="적격심사 통과 기준 점수 T (예: 95점 또는 85점)",
    )
    is_qualified: bool | None = Field(
        default=None,
        description="적격 통과 여부 (결격사유 없음 AND 입찰금액 <= 예정가격 AND 총점 >= T)",
    )
    warnings: list[str] = Field(
        default_factory=list,
        description="해당 시나리오 산출 시 발생한 개별 경고 목록",
    )


# ============================================================================
# 분석 요청 및 응답 스키마
# ============================================================================


class NegotiationRateDistribution(BaseModel):
    """협상 공고 변종의 과거 낙찰률 실측 분포."""

    valid_count: int = Field(..., description="유효 집계 건수")
    average: float | None = Field(None, description="평균 낙찰률 (%)")
    median: float | None = Field(None, description="중앙값 낙찰률 (%)")
    minimum: float | None = Field(None, description="최소 낙찰률 (%)")
    maximum: float | None = Field(None, description="최대 낙찰률 (%)")


class EvaluationRequest(BaseModel):
    """적격심사 정량평가 및 투찰 분석 요청.

    공고 ID와 후보 투찰금액, 사용자 정량평가 입력값, 복수예가 시나리오 구성을 전달받습니다.
    """

    model_config = ConfigDict(from_attributes=True)

    bid_id: int = Field(
        ...,
        description="입찰공고 식별자 ID",
    )
    selected_model: str | None = Field(
        default=None,
        description="선택된 추천 모델 ID (미지정 시 카테고리 기본 모델)",
    )
    candidate_bid_amount: int = Field(
        ...,
        gt=0,
        description="검토 대상 후보 투찰 금액 (원)",
    )
    qualification_input: QualificationInput = Field(
        ...,
        description="사용자 적격심사 정량평가 자격 입력값",
    )
    price_scenarios: list[PriceScenarioConfig] | None = Field(
        default=None,
        description="복수예가 시나리오 목록 (미지정 시 공고 기초금액 및 규정 범위로 자동 구성)",
    )


class PriceCompensationScenario(BaseModel):
    """시나리오 예정가격 한 건에 대한 가격 보완 판정 응답.

    점수·투찰률은 서버가 지수 표기 없이 만든 문자열이고, 금액만 정수입니다.
    """

    model_config = ConfigDict(from_attributes=True)

    scenario_name: str = Field(..., description="시나리오명 (하단/기준/상단 등)")
    scenario_type: str = Field(..., description="시나리오 구분 (lower/base/upper/custom)")
    estimated_price: int = Field(..., description="시나리오 예정가격 (원)")
    row_status: Literal["already_sufficient", "compensate", "impossible"] = Field(
        ..., description="행 판정 상태"
    )
    verified_price_ratio: str | None = Field(
        None, description="채택 금액의 순방향 투찰률 비율 x (소수점 4자리 고정 문자열)"
    )
    bid_rate_percent: str | None = Field(None, description="채택 금액의 투찰률 (%)")
    verified_price_score: str | None = Field(None, description="채택 금액의 가격점수")
    complement_bid_amount: int | None = Field(None, description="보완 입찰금액 (원)")
    ratio_steps_raised: int = Field(..., description="역산 하한 비율 대비 4자리 격자 상승 횟수")
    meets_p_req: bool = Field(..., description="필요 가격점수 P_req 충족 여부")


class PriceCompensation(BaseModel):
    """정량점수 부족분을 입찰가격으로 보완하는 판정 응답.

    score_status 와 amount_status 와 floor_score_basis 가 판정의 세 축이며,
    p_req·score_gap·score_slack 등 점수와 퍼센트는 도메인 Decimal 을 평문 문자열로 옮긴 값입니다.
    """

    model_config = ConfigDict(from_attributes=True)

    score_status: Literal["already_sufficient", "compensate", "impossible"] = Field(
        ..., description="전역 판정 상태"
    )
    score_status_label: str = Field(..., description="전역 판정 상태의 한국어 표기")
    amount_status: Literal["verified", "rate_only"] = Field(
        ..., description="금액 순방향 검증 여부"
    )
    floor_score_basis: Literal["forward_verified", "algebraic"] = Field(
        ..., description="하한 가격점수 산출 근거"
    )
    pass_threshold: str = Field(..., description="통과점수 T")
    non_price_score: str = Field(..., description="정량점수 합계 Q")
    p_req: str = Field(..., description="필요 가격점수 P_req = T - Q")
    max_price_score: str = Field(..., description="가격 배점한도 B")
    score_gap: str = Field(..., description="P_req 대비 확보 가능 최고 점수의 부족분")
    score_slack: str | None = Field(None, description="이미 충족한 경우의 점수 여유")
    floor_price_score: str | None = Field(None, description="하한 금액의 가격점수")
    base_rate_percent: str = Field(..., description="기준비율 (%)")
    announcement_lwlt_rate: str = Field(..., description="공고 낙찰하한율 (%)")
    calculated_rate_percent: str = Field(..., description="역산 최저 투찰률 (%)")
    effective_rate_percent: str = Field(..., description="실질 구속 하한 투찰률 (%)")
    binding_constraint: Literal["ANNOUNCEMENT_LWLT_RATE", "CALCULATED_SCORE_RATE"] = Field(
        ..., description="실질 구속 하한의 출처"
    )
    score_floor_amount: int | None = Field(None, description="기준 예정가격의 최저 투찰금액 (원)")
    guidance: str = Field(..., description="판정 상태에 따른 한 문장 안내")
    scenarios: list[PriceCompensationScenario] = Field(
        default_factory=list, description="시나리오별 보완 판정 목록"
    )


class MemberBidRecommendation(BaseModel):
    """보완 투찰률 기반 '내 조건 추천 투찰가'.

    회원 정량점수 Q 로 필요한 가격점수 T-Q 를 만족하는 최저 투찰률과, 그 투찰률을
    예상 예정가격에 적용해 확정한 추천 금액을 담습니다. 금액·시나리오 판정은
    PriceCompensation 을 그대로 재사용하고, 화면에 필요한 중심 사정률과 1점 민감도만
    덧붙입니다.
    """

    model_config = ConfigDict(from_attributes=True)

    status: Literal["already_sufficient", "compensate", "impossible", "unverifiable"] = Field(
        ..., description="추천 판정 상태. unverifiable 은 공고 하한율 미상"
    )
    reason: str | None = Field(None, description="추천 불가·미확정 사유")
    bid_amount: int | None = Field(None, description="추천 투찰금액 (원)")
    bid_rate_percent: str | None = Field(
        None, description="추천 투찰률 (%). 소수점 넷째 자리 격자 기준"
    )
    center_rate_percent: str | None = Field(None, description="예상 사정률 중심 (%)")
    center_rate_source: Literal["p50", "theoretical"] | None = Field(
        None, description="중심 사정률 출처. p50 은 과거 실측 중앙값, theoretical 은 이론 범위 중심"
    )
    rate_change_per_point_pp: str | None = Field(
        None, description="정량점수 1점 상승 시 투찰률 변화 (%p). 계산 불가면 null"
    )
    compensation: PriceCompensation | None = Field(
        None, description="시나리오별 보완 판정. 하한율 미상이면 null"
    )


class RuleScoreTable(BaseModel):
    """규칙이 선언한 배점표(B·k·T)와 출처, 미확정·덮어쓰기 표시.

    값은 규칙 레지스트리 선언값을 지수 표기 없는 문자열로 옮긴 것이고(미확정은 null),
    사용자 직접 입력은 이 선언값을 덮어쓰는 용도입니다. missing_fields 는 규칙이
    확정하지 못해 사용자가 입력해야 하는 필드, override_fields 는 사용자가 선언값과
    다르게 입력한 필드입니다.
    """

    model_config = ConfigDict(from_attributes=True)

    max_price_score: str | None = Field(None, description="선택된 가격배점한도 B (미선택이면 null)")
    max_price_score_basis: str | None = Field(None, description="B 선택 근거")
    multiplier: str | None = Field(None, description="선택된 평점계수 k (미선택이면 null)")
    multiplier_basis: str | None = Field(None, description="k 선택 근거")
    pass_threshold: str | None = Field(None, description="규칙 선언 통과점수 T (미확정이면 null)")
    price_band_label: str | None = Field(
        None, description="선택된 B·k 추정가격 구간 표기 (구간 규칙에서만)"
    )
    threshold_band_label: str | None = Field(
        None, description="선택된 통과점수 T 추정가격 구간 표기 (B·k 경계와 다를 수 있음)"
    )
    flat_ratio: str | None = Field(
        None, description="선택된 구간의 평탄 시작 비율 x (평탄 규정이 없으면 null)"
    )
    flat_score: str | None = Field(
        None, description="평탄 시작 비율 이상에서 고정되는 평점 (평탄 규정이 없으면 null)"
    )
    source: str | None = Field(None, description="선언값 또는 미확정 사유의 근거 (문서 경로)")
    missing_fields: list[str] = Field(
        default_factory=list, description="규칙이 확정하지 못해 사용자 입력이 필요한 필드"
    )
    override_fields: list[str] = Field(
        default_factory=list, description="사용자가 규칙 선언값과 다르게 입력한 필드"
    )


class QuantScoreItemPayload(BaseModel):
    """별표 심사항목 한 줄. (심사분야 번호, 항목명, 배점한도)를 그대로 전달합니다."""

    model_config = ConfigDict(from_attributes=True)

    section_no: str = Field(..., description="심사분야 번호 (로마 숫자 I, II, III)")
    section_name: str = Field(..., description="심사분야 명칭")
    item_key: str = Field(..., description="입력 항목 식별자")
    item_name: str = Field(..., description="원문 항목명")
    limit: str | None = Field(None, description="배점한도 (미표기면 null)")
    limit_min: str | None = Field(None, description="범위 하한 (신인도 감점 상한, 별표 9 하한)")
    limit_kind: str = Field(
        ...,
        description="입력 방식 (score/absent/range/credit_grade/reputation/price/disqualification)",
    )
    source: str = Field(..., description="배점 값 근거 문서 경로")
    note: str | None = Field(None, description="미표기·범위 사유")


class QuantScoreBandPayload(BaseModel):
    """추정가격 구간 하나의 심사항목 배점한도."""

    model_config = ConfigDict(from_attributes=True)

    band_key: str = Field(..., description="구간 키 (over_500m/under_500m/single)")
    band_label: str = Field(..., description="구간 표기")
    total_limit: str = Field(..., description="합계 배점한도")
    items: list[QuantScoreItemPayload] = Field(default_factory=list, description="심사항목 목록")


class CreditGradePayload(BaseModel):
    """별표 10 신용평가등급 점수 한 줄."""

    model_config = ConfigDict(from_attributes=True)

    grade_group: str = Field(..., description="등급군 표기")
    grade_codes: list[str] = Field(default_factory=list, description="포함 등급 코드")
    score_at_20: str = Field(..., description="배점한도 20점 기준 점수")
    score_at_10: str = Field(..., description="배점한도 10점 기준 점수")
    source: str = Field(..., description="근거 문서 경로")


class ReputationItemPayload(BaseModel):
    """별표 11 신인도 가점·감점 항목 한 줄."""

    model_config = ConfigDict(from_attributes=True)

    item_code: str = Field(..., description="항목 코드")
    item_name: str = Field(..., description="항목명")
    option_kind: str = Field(..., description="선택 방식 (choice/range)")
    options: list[str] = Field(
        default_factory=list, description="선택 가능한 평점 또는 (하한,상한)"
    )
    source: str = Field(..., description="근거 문서 경로")
    note: str | None = Field(None, description="비고")


class QuantScoreTablePayload(BaseModel):
    """적용 별표의 정량평가 심사항목 배점한도와 입력 구성.

    화면은 이 선언을 그대로 그려 입력란을 만들고, 서버는 같은 선언으로 초과·미표기 항목을
    검증합니다. active_band_key 는 공고 추정가격으로 고른 구간이며, 확정하지 못하면 null 과
    band_note 사유가 함께 나옵니다.
    """

    model_config = ConfigDict(from_attributes=True)

    attachment: str = Field(..., description="별표 번호 (예: 별표 2)")
    table_name: str = Field(..., description="별표 명칭")
    source: str = Field(..., description="배점한도 근거 문서 경로")
    note: str | None = Field(None, description="별표 구조 비고")
    bands: list[QuantScoreBandPayload] = Field(default_factory=list, description="구간별 배점한도")
    active_band_key: str | None = Field(None, description="공고 추정가격으로 고른 구간 키")
    band_note: str | None = Field(None, description="구간 확정 실패 사유")
    credit_grades: list[CreditGradePayload] = Field(
        default_factory=list, description="별표 10 신용평가등급 점수표"
    )
    reputation_items: list[ReputationItemPayload] = Field(
        default_factory=list, description="별표 11 신인도 가점·감점 항목표"
    )
    reputation_max_bonus: str = Field(..., description="신인도 가점 상한")
    reputation_max_penalty: str = Field(..., description="신인도 감점 상한")
    local_input: bool = Field(
        False,
        description=(
            "시·도 배점표 여부. True 면 0점 입력을 그대로 보내고 총점 직접 입력란을 함께 둡니다."
        ),
    )


class ContractRegimeDescription(BaseModel):
    regime: str | None = None
    label: str
    basis: str | None = None
    basis_text: str | None = None
    jurisdiction: str | None = None
    range_rate_label: str


class EvaluationResponse(BaseModel):
    """적격심사 정량평가 및 투찰 분석 응답.

    적용된 심사 규칙, 규칙 판별 근거, 계산 차단 여부 및 사유, 모델 출처,
    A값 관련 예약 필드(용역에서는 미사용), 최저 가능 투찰률 역산값, 시나리오별 평가 결과 및 경고를
    반환합니다.
    """

    model_config = ConfigDict(from_attributes=True)

    contract_regime: ContractRegimeDescription | None = Field(
        default=None, description="계약 법령 판정·근거 및 복수예가 범위"
    )

    status: str = Field(
        default="success",
        description="분석 상태 (success / blocked / error)",
    )
    rule_id: str | None = Field(
        default=None,
        description="적용된 적격심사 세부 규칙 식별자 (예: servc_facility_under_500m)",
    )
    rule_name: str | None = Field(
        default=None,
        description="적용된 적격심사 세부 규칙 명칭",
    )
    rule_basis: str | None = Field(
        default=None,
        description="적격심사 규칙 판별 근거 (낙찰방법 식별문자열 매칭 근거 등)",
    )
    negotiation_variant: str | None = Field(
        default=None,
        description="협상에의한계약 변종 식별자 (STANDARD/SW/ENGINEERING/CONSTRUCTION_ENGINEERING)",
    )
    negotiation_tech_eval_rate: float | None = Field(
        default=None,
        description="협상에의한계약 기술능력 평가비율 (%)",
    )
    negotiation_price_eval_rate: float | None = Field(
        default=None,
        description="협상에의한계약 입찰가격 평가비율 (%)",
    )
    negotiation_rate_distribution: NegotiationRateDistribution | None = Field(
        default=None, description="협상 공고 변종의 과거 낙찰률 실측 분포 참고값"
    )
    blocked: bool = Field(
        default=False,
        description="계산 차단 여부 (지원 범위 밖, 비예가, 수기심사 등 계산 불가 조건 시 True)",
    )
    blocked_reason: str | None = Field(
        default=None,
        description="계산 차단 세부 사유",
    )
    requested_model: str | None = Field(
        default=None,
        description="요청된 추천 모델 식별자",
    )
    actual_model: str | None = Field(
        default=None,
        description="실제 적용된 추천 모델 식별자",
    )
    fallback_used: bool = Field(
        default=False,
        description="대체 모델 사용 여부",
    )
    fallback_reason: str | None = Field(
        default=None,
        description="대체 모델 사용 사유",
    )
    base_rate: float | None = Field(
        default=None,
        description="가격점수 산식 기준비율 (%)",
    )
    lower_bound_rate: float | None = Field(
        default=None,
        description="낙찰하한율 (%)",
    )
    a_value_amount: int | None = Field(
        default=None,
        description=(
            "A값 (국민연금, 건강보험, 퇴직급여충당금 등 비투찰/고정비용 합산액). "
            "용역 적격심사는 A값을 적용하지 않아 항상 null 입니다. 공사 확장용 예약 필드"
        ),
    )
    min_bid_amount_with_a: int | None = Field(
        default=None,
        description=(
            "A값 반영 최저 투찰금액 (원). "
            "용역 적격심사는 A값을 적용하지 않아 항상 null 입니다. 공사 확장용 예약 필드"
        ),
    )
    min_possible_bid_rate: float | None = Field(
        default=None,
        description="정량점수 충족을 위한 최저 가능 투찰률 역산 결과 (%)",
    )
    scenario_results: list[ScenarioEvaluationResult] = Field(
        default_factory=list,
        description="복수예가 시나리오별 평가 결과 목록",
    )
    price_compensation: PriceCompensation | None = Field(
        default=None,
        description=(
            "정량점수 부족분의 입찰가격 보완 판정. 계산을 차단한 응답이나 공고 낙찰하한율이 "
            "미상인 응답에서는 null 입니다."
        ),
    )
    score_table: RuleScoreTable | None = Field(
        default=None,
        description="규칙이 선언한 배점표(B·k·T)·출처·미확정/덮어쓰기 표시",
    )
    quant_score_table: QuantScoreTablePayload | None = Field(
        default=None,
        description="적용 별표의 정량평가 심사항목 배점한도와 입력 구성(별표 1~9·10·11)",
    )
    quant_source: Literal["REGISTRY_TABLE", "USER_INPUT_UNVERIFIED", "NONE"] | None = Field(
        default=None,
        description="정량점수 출처. LOCAL 시·도 규칙은 배점표 미반영이라 USER_INPUT_UNVERIFIED 입니다.",
    )
    quant_notice: str | None = Field(
        default=None, description="정량점수 출처 안내(미검증 입력 고지 등)"
    )
    disqualification_status: Literal["not_checked", "clear", "disqualified"] | None = Field(
        default=None,
        description=(
            "결격 확인 상태. 입력을 생략하면 not_checked, 명시 True 는 disqualified, "
            "명시 False 는 clear 입니다. 점수 계산은 세 경우 모두 결격 없이 수행합니다."
        ),
    )
    warnings: list[str] = Field(
        default_factory=list,
        description="전체 종합 경고 메시지 목록",
    )
    created_at: datetime = Field(
        default_factory=utcnow,
        description="분석 일시",
    )


# ============================================================================
# 무상태 투찰가 추천 계산 스키마 (설계 5장, D-W4)
# ============================================================================


class RecommendationOverrides(BaseModel):
    """추천 계산에서 회원 원자료를 덮어쓰는 선택 입력.

    None 인 필드는 회원 원자료(account_qualification_facts)를 쓰고, 값이 있으면 요청 값이
    우선합니다(우선순위: 요청 수정값 > 회원 원자료 > 빈 값).
    """

    model_config = ConfigDict(from_attributes=True)

    quant_items: dict[str, float] | None = Field(
        default=None, description="(수정값) 적용 별표 심사항목별 점수"
    )
    management_grade: str | None = Field(
        default=None, description="(수정값) 경영상태 신용평가등급 표기"
    )
    reputation_items: dict[str, float] | None = Field(
        default=None,
        description=(
            "(수정값) 신인도 항목별 평점. 회원 원자료는 항목 코드만 저장되어 복수 선택지·구간 "
            "항목의 평점을 정할 수 없으므로, 그 항목의 평점은 이 값으로만 지정합니다."
        ),
    )
    estimated_price: int | None = Field(
        default=None, gt=0, description="(수정값) 공고에 추정가격이 없을 때 쓰는 추정가격"
    )
    manual_non_price_score: float | None = Field(
        default=None,
        ge=0.0,
        le=100.0,
        description="(수정값) 기관 원문 미반영 공고의 비가격 정량점수",
    )
    local_service_type: str | None = Field(
        default=None, description="(수정값) LOCAL 시·도 별표 용역 세부유형"
    )
    max_price_score: float | None = Field(
        default=None, gt=0.0, le=100.0, description="(수정값) 가격 배점한도 B"
    )
    multiplier: float | None = Field(
        default=None, gt=0.0, le=100.0, description="(수정값) 평점 계수 k"
    )
    pass_threshold: float | None = Field(
        default=None, gt=0.0, le=100.0, description="(수정값) 적격 통과점수 T"
    )
    base_rate: float | None = Field(
        default=None, ge=0.80, le=0.95, description="(수정값) 지방계약 가격점수 기준비율"
    )
    disqualification: bool | None = Field(
        default=None,
        description="(수정값) 결격사유 해당 여부. 생략하면 '미확인'으로 계산합니다.",
    )


class EvaluationRecommendRequest(BaseModel):
    """무상태 투찰가 추천 계산 요청.

    공고 키(bid_id 또는 bid_ntce_no+bid_ntce_ord)와 선택적 수정값만 받습니다. 서버는 저장하지
    않습니다. 회원 원자료가 있으면 그 값으로 정량점수를 자동 기입합니다.
    """

    model_config = ConfigDict(from_attributes=True)

    bid_id: int | None = Field(default=None, description="입찰공고 식별자 ID")
    bid_ntce_no: str | None = Field(default=None, description="입찰공고번호")
    bid_ntce_ord: str | None = Field(default=None, description="입찰공고차수")
    selected_model: str | None = Field(default=None, description="선택된 추천 모델 ID")
    with_prediction: bool = Field(
        default=True,
        description=(
            "AI 예측가를 함께 계산할지. false 면 정량평가 입력표를 그리는 데 필요한 "
            "규칙·배점표와 차단 안내만 돌려줍니다."
        ),
    )
    overrides: RecommendationOverrides = Field(
        default_factory=RecommendationOverrides, description="회원 원자료를 덮어쓰는 수정값"
    )


class NonPriceScoreItem(BaseModel):
    """회원 정량점수 항목별 내역 한 줄 (근거 문장 재료)."""

    model_config = ConfigDict(from_attributes=True)

    item_key: str = Field(
        ..., description="항목 식별자(performance/management/labor_plan/reputation)"
    )
    item_name: str = Field(..., description="항목명")
    score: str = Field(..., description="환산 점수(지수 표기 없는 문자열)")


class FloorMissRiskNotice(BaseModel):
    """AI 예측가의 낙찰하한 미달 위험과 예정가격 변동 반영 완화 참고 금액."""

    model_config = ConfigDict(from_attributes=True)

    risk_percent: float = Field(..., description="현재 AI 예측가의 낙찰하한 미달 위험 비율 (%)")
    risk_reduced_amount: int = Field(
        ..., description="과거 예정가격 변동을 반영해 위험을 낮춘 참고 금액 (원)"
    )
    risk_reduced_risk_percent: float = Field(..., description="완화 금액의 잔여 미달 위험 비율 (%)")
    target_risk_percent: float = Field(..., description="완화 금액이 목표한 잔여 위험 비율 (%)")
    reference_amount: int = Field(..., description="비율과 금액 계산의 기준이 된 금액 (원)")
    reference_amount_source: str = Field(
        ..., description="기준 금액 출처 (public_basis/budget/estimated_price)"
    )
    reference_amount_is_public_basis: bool = Field(
        False, description="나라장터에 공개된 기초금액을 기준으로 계산했는지"
    )
    is_unit_price_basis: bool = Field(
        False, description="공개 기초금액이 비교 금액의 50% 미만인 1단위 단가 기준인지"
    )
    comparison_amount: int | None = Field(
        None, description="단가 기준 판정에 비교한 예산금액 또는 추정가격 (원)"
    )
    comparison_source: str | None = Field(
        None, description="비교 금액 출처 (budget/estimated_price)"
    )
    unit_price_notice: str | None = Field(
        None, description="1단위 단가 기준이며 총사업비가 아님을 알리는 안내"
    )
    predicted_rate_percent: float = Field(
        ..., description="기준 금액 대비 현재 AI 예측가 비율 (%, 셋째 자리까지)"
    )
    risk_reduced_rate_percent: float = Field(
        ..., description="기준 금액 대비 위험 완화 금액 비율 (%, 셋째 자리에서 올림)"
    )
    amounts_hidden: bool = Field(
        False, description="단가 공고 등 금액 단위가 달라 화면에서 금액 표시를 숨길지 여부"
    )
    sample_count: int = Field(..., description="위험 계산에 쓴 사정률 표본 수")
    window_days: int = Field(..., description="사정률 집계 기간 (일)")
    scope: str = Field(..., description="분포 출처: institution 또는 method")
    scope_label: str = Field(..., description="분포 출처 표시명")
    method_code: str = Field(..., description="공고 낙찰방법 코드")
    lwlt_rate: float = Field(..., description="공고 낙찰하한율 (%)")
    period_start: str | None = Field(None, description="집계 기간 시작일 (YYYY-MM-DD)")
    period_end: str | None = Field(None, description="집계 기간 종료일 (YYYY-MM-DD)")
    basis: str = Field(..., description="표본 수와 집계 기간을 포함한 근거 문장")
    notice: str = Field(..., description="위험 완화 금액의 한계 안내 문장")


class RecommendationPrediction(BaseModel):
    """AI 예측가와 근거 재료(대체 여부, 발주처 과거 낙찰률·표본 수)."""

    model_config = ConfigDict(from_attributes=True)

    optimal_price: int | None = Field(None, description="AI 예측가 (원)")
    predicted_rate: float | None = Field(None, description="예측 낙찰률 (%)")
    requested_model: str | None = Field(None, description="요청 모델")
    actual_model: str | None = Field(None, description="실제 적용 모델")
    fallback_used: bool = Field(False, description="대체 모델 사용 여부")
    fallback_reason: str | None = Field(None, description="대체 사유")
    institution_average_rate: float | None = Field(None, description="발주처 과거 평균 낙찰률 (%)")
    institution_sample_count: int = Field(0, description="발주처 낙찰 이력 유효 표본 수")
    institution_rate_is_fallback: bool = Field(
        False, description="이력 표본 부족으로 카테고리 기본값을 썼는지"
    )
    # 예측 불확실성 경고. predict_price_api 응답의 경고를 화면까지 전달합니다.
    extreme_prediction_warning: bool = Field(
        False, description="클리핑 전 예측 낙찰률이 정상 범위(80%~100%) 이탈 여부"
    )
    wide_interval_warning: bool = Field(False, description="예측 구간 폭이 임계값(15%p) 초과 여부")
    # 분위 모델의 예측 구간. 구 모델은 None 이며 화면은 그 띠를 그리지 않습니다.
    predicted_rate_low: float | None = Field(None, description="예측 낙찰률 하단 (%)")
    predicted_rate_high: float | None = Field(None, description="예측 낙찰률 상단 (%)")
    predicted_price_low: int | None = Field(None, description="예측 낙찰가 하단 (원)")
    predicted_price_high: int | None = Field(None, description="예측 낙찰가 상단 (원)")
    lwlt_missing: bool = Field(False, description="낙찰하한율 결측 여부 (제도적 부재)")
    uncertainty_warning: str | None = Field(None, description="불확실성 안내 및 경고 메시지")
    floor_applied: bool = Field(False, description="낙찰하한율 하한 규칙 적용 여부")
    floor_rate: float | None = Field(None, description="적용한 공고 낙찰하한율 (%)")
    floor_notice: str | None = Field(
        None, description="예측가(비율 또는 금액)를 실제로 올린 경우에만 내는 강조 안내"
    )
    floor_interval_notice: str | None = Field(
        None, description="예측 구간의 아래쪽만 낙찰하한에 맞췄을 때 쓰는 보통 글씨 안내"
    )
    floor_price_raised: bool = Field(
        False, description="낙찰하한 때문에 예측가(비율 또는 금액)가 실제로 올라갔는지"
    )
    base_amount: int | None = Field(None, description="예측가에 곱한 기준 금액 (원)")
    base_amount_source: str | None = Field(
        None, description="기준 금액 출처 (public_basis/budget/estimated_price)"
    )
    base_amount_is_public_basis: bool = Field(
        False, description="나라장터에 공개된 기초금액을 기준 금액으로 썼는지"
    )
    base_amount_notice: str | None = Field(
        None, description="공개 기초금액이 없을 때 예산금액 기준과 예측 비율을 함께 알리는 안내"
    )
    is_unit_price_basis: bool = Field(
        False,
        description="공개 기초금액이 비교 금액(예산금액·추정가격)의 50% 미만인 1단위 단가 기준인지",
    )
    comparison_amount: int | None = Field(
        None, description="단가 기준 판정에 비교한 예산금액 또는 추정가격 (원)"
    )
    comparison_source: str | None = Field(
        None, description="비교 금액 출처 (budget/estimated_price)"
    )
    unit_price_notice: str | None = Field(
        None, description="1단위 단가 기준이며 총사업비가 아님을 알리는 안내"
    )
    floor_miss_risk: FloorMissRiskNotice | None = Field(
        None, description="낙찰하한 미달 위험 비율과 위험 완화 참고 금액"
    )
    raw_prediction_rate: float | None = Field(
        None, description="하한 규칙 적용 전 모델 계산 낙찰률 (%)"
    )
    raw_optimal_price: int | None = Field(
        None, description="하한 규칙 적용 전 모델 계산 투찰가 (원)"
    )


class RestrictedLowestPriceNotice(BaseModel):
    """제한적최저가(낙찰하한율) 차단 응답에서 예측가를 표시할 때 쓰는 서버 판정."""

    model_config = ConfigDict(from_attributes=True)

    method_family: str = Field(..., description="낙찰방법 계열명")
    method_reclass_verdict: str | None = Field(
        None, description="저장된 첨부 원문 재분류 판정. 판정이 없으면 None"
    )


class ParticipantCountStats(BaseModel):
    """발주처 과거 참가업체 수(prtcptCnum) 요약. 금액 산식에는 넣지 않는다."""

    model_config = ConfigDict(from_attributes=True)

    sample_count: int = Field(0, description="유효 표본 수")
    average: str | None = Field(None, description="평균 참가업체 수")
    minimum: int | None = Field(None, description="최소 참가업체 수")
    maximum: int | None = Field(None, description="최대 참가업체 수")


class RecommendationPriceBounds(BaseModel):
    """사정률 시나리오별 통과 투찰금액 구간.

    최저가는 사정률 하한 예정가격에서, 최상가는 사정률 상한 예정가격에서 통과점수를 넘기는
    금액입니다. 두 금액 모두 낙찰하한율 이상이며, rate_source 가 theoretical 이면 과거 실측이
    아닌 이론 범위(기초금액 ±2%/±3%)입니다.
    """

    model_config = ConfigDict(from_attributes=True)

    status: Literal["ok", "blocked"] = Field(..., description="구간 확정 상태")
    min_bid_amount: int | None = Field(None, description="최저가 (원)")
    max_bid_amount: int | None = Field(None, description="최상가 (원)")
    min_pred_price: int | None = Field(None, description="사정률 하한 예정가격 (원)")
    max_pred_price: int | None = Field(None, description="사정률 상한 예정가격 (원)")
    ratio_low: str | None = Field(None, description="통과 투찰률 구간 하한 (비율)")
    ratio_high: str | None = Field(None, description="통과 투찰률 구간 상한 (비율)")
    rate_low_percent: str | None = Field(None, description="사정률 하한 (%)")
    rate_high_percent: str | None = Field(None, description="사정률 상한 (%)")
    reasons: list[str] = Field(default_factory=list, description="차단·제한 사유")


class DispersedBidPayload(BaseModel):
    """사용자별 분산 추천 투찰가와 공개 근거.

    같은 정량점수의 서로 다른 사용자가 같은 공고에서 같은 금액을 받지 않도록,
    과거 낙찰 실적으로 측정한 승리 구간 분포(분위표) 안에서 사용자·공고 조합으로
    한 지점을 결정론적으로 고른 결과입니다. AI 예측가(모델 출력)는 이 값과 무관하게
    모든 사용자에게 같은 값으로 따로 표시합니다.
    """

    model_config = ConfigDict(from_attributes=True)

    amount: int = Field(..., description="분산 추천 투찰금액 (원)")
    rate_percent: str = Field(..., description="분산 추천 투찰률 (%). 기초금액 대비")
    quantile: str = Field(..., description="분포에서 고른 지점의 분위 (0~1)")
    source: Literal["interval", "fallback"] = Field(
        ..., description="분포 사용 여부. interval 은 승리 구간 분위표, fallback 은 하한 금액"
    )
    clipped: bool = Field(..., description="회원 최저 통과 금액 때문에 금액을 올렸는지")
    band_low_amount: int = Field(..., description="낙찰 가능 구간 하한 (원, 25분위)")
    band_high_amount: int = Field(..., description="낙찰 가능 구간 상한 (원, 75분위)")
    band_low_rate: str | None = Field(
        None,
        description="낙찰 가능 구간 하한 투찰률 (%, 기초금액 대비, band_low_amount 와 같은 기준)",
    )
    band_high_rate: str | None = Field(
        None,
        description="낙찰 가능 구간 상한 투찰률 (%, 기초금액 대비, band_high_amount 와 같은 기준)",
    )
    quantile_rates: list[str] | None = Field(
        None, description="과거 낙찰 실적 분위표 투찰률 (%, p05~p95 오름차순)"
    )
    quantile_percentiles: list[int] | None = Field(
        None, description="quantile_rates 의 분위 (5~95)"
    )
    sample_count: int = Field(..., description="분위표를 만든 과거 낙찰 표본 수")
    scope: Literal["institution", "region", "category"] = Field(
        ..., description="분위표 범위. 발주처 -> 시·도 -> 업종 순으로 대체"
    )
    scope_name: str | None = Field(
        None, description="분위표 기준 이름. 발주처명 또는 시·도명, 업종은 빈 문자열"
    )
    window_days: int = Field(365, description="분위표 집계 기간 (일)")


class WinDistributionPayload(BaseModel):
    """회원 입력과 무관한 과거 낙찰 실적 분포.

    추천 계산이 차단되거나 회원 하한(내 조건 추천가)이 없어도 화면이 분위 곡선과
    낙찰 가능 구간을 그릴 수 있도록 분포만 따로 담습니다. 25~75% 구간은 과거
    분위표의 p25·p75 그대로이며 회원 하한 때문에 옮기지 않습니다. 금액은
    기초금액(예정가격 기준 금액)을 알 때만 같은 투찰률로 계산합니다.
    """

    model_config = ConfigDict(from_attributes=True)

    quantile_rates: list[str] = Field(
        ..., description="과거 낙찰 실적 분위표 투찰률 (%, p05~p95 오름차순)"
    )
    quantile_percentiles: list[int] = Field(..., description="quantile_rates 의 분위 (5~95)")
    band_low_rate: str = Field(
        ..., description="낙찰 가능 구간 하한 투찰률 (%, p25, 기초금액 대비)"
    )
    band_high_rate: str = Field(
        ..., description="낙찰 가능 구간 상한 투찰률 (%, p75, 기초금액 대비)"
    )
    band_low_amount: int | None = Field(
        None, description="낙찰 가능 구간 하한 금액 (원, 25분위). 기초금액을 모르면 null"
    )
    band_high_amount: int | None = Field(
        None, description="낙찰 가능 구간 상한 금액 (원, 75분위). 기초금액을 모르면 null"
    )
    sample_count: int = Field(..., description="분위표를 만든 과거 낙찰 표본 수")
    scope: Literal["institution", "region", "category"] = Field(
        ..., description="분위표 범위. 발주처 -> 시·도 -> 업종 순으로 대체"
    )
    scope_name: str | None = Field(
        None, description="분위표 기준 이름. 발주처명 또는 시·도명, 업종은 빈 문자열"
    )
    window_days: int = Field(365, description="분위표 집계 기간 (일)")


class PredictionNotApplicableNotice(BaseModel):
    """AI 예측가를 산출하지 않는 낙찰방법 안내. 해당 없으면 null."""

    model_config = ConfigDict(from_attributes=True)

    code: str = Field(..., description="예측 불가 판정 코드")
    method_family: str = Field(..., description="낙찰방법 계열명")
    message: str = Field(..., description="예측가를 산출하지 않는 이유")


class NegotiationPricePredictionNotice(BaseModel):
    """협상에의한계약(낙030005) 공고 가격평가 배점의 AI 예측 안내. 해당 없으면 null."""

    model_config = ConfigDict(from_attributes=True)

    method_code: str = Field(..., description="낙찰방법 코드")
    method_family: str = Field(..., description="낙찰방법 계열명")
    tech_eval_rate: float | None = Field(None, description="제안서(기술능력) 평가비율 (%)")
    price_eval_rate: float = Field(..., description="입찰가격 평가비율 (%)")
    message: str = Field(..., description="가격평가 배점 AI 예측 안내 문구")


class EvaluationRecommendResponse(BaseModel):
    """무상태 투찰가 추천 계산 응답. 저장하지 않으며 근거 문장 재료를 구조화해 돌려줍니다."""

    model_config = ConfigDict(from_attributes=True)

    status: Literal["success", "blocked"] = Field(..., description="계산 상태")
    blocked: bool = Field(False, description="계산 차단 여부")
    blocked_reason: str | None = Field(None, description="차단 사유")
    rule_id: str | None = Field(None, description="적용 규칙 식별자")
    rule_name: str | None = Field(None, description="적용 규칙 명칭")
    rule_basis: str | None = Field(None, description="규칙 판별 근거")
    contract_regime: ContractRegimeDescription | None = Field(None, description="계약 법령 판정")
    disqualification_status: Literal["not_checked", "clear", "disqualified"] = Field(
        "not_checked", description="결격 확인 상태"
    )
    rate_source: Literal["theoretical", "measured"] = Field(
        "theoretical", description="사정률 범위 출처. theoretical 은 이론 범위"
    )
    rate_notice: str | None = Field(None, description="사정률 범위 주의 문구")
    base_rate: float | None = Field(None, description="가격점수 기준비율 (%)")
    lower_bound_rate: float | None = Field(None, description="낙찰하한율 (%)")
    max_price_score: str | None = Field(None, description="가격 배점한도 B")
    non_price_score: str | None = Field(None, description="회원 정량점수 S")
    pass_threshold: str | None = Field(None, description="적격 통과점수 T")
    required_price_score: str | None = Field(None, description="필요 가격점수 P = T - S")
    non_price_items: list[NonPriceScoreItem] = Field(
        default_factory=list, description="회원 정량점수 항목별 내역"
    )
    reputation_grade_required: list[str] = Field(
        default_factory=list,
        description="회원 원자료만으로 평점을 정할 수 없어 선택이 필요한 신인도 항목 코드",
    )
    applied_management_grade: str | None = Field(
        None,
        description="계산에 적용한 신용평가등급. 회원 원자료와 이 공고 수정값을 합친 별표 10 등급군",
    )
    applied_reputation_items: dict[str, str] = Field(
        default_factory=dict,
        description="계산에 적용한 신인도 항목별 평점. 회원 원자료와 이 공고 수정값을 합친 값",
    )
    quant_source: Literal["REGISTRY_TABLE", "USER_INPUT_UNVERIFIED", "NONE"] | None = Field(
        None, description="정량점수 출처"
    )
    quant_notice: str | None = Field(None, description="정량점수 출처 안내")
    score_table: RuleScoreTable | None = Field(None, description="규칙 선언 배점표(B·k·T)")
    quant_score_table: QuantScoreTablePayload | None = Field(
        None, description="적용 별표 정량평가 배점표"
    )
    local_quant_input_table: QuantScoreTablePayload | None = Field(
        None,
        description="총점 직접 입력으로 계산한 시·도 공고의 항목별 입력 배점표. 계산에는 쓰지 않음",
    )
    prediction: RecommendationPrediction | None = Field(None, description="AI 예측가와 근거 재료")
    restricted_lowest_price: RestrictedLowestPriceNotice | None = Field(
        None,
        description="제한적최저가(낙찰하한율) 공고 차단 응답의 예측가 표시 판정. 해당 없으면 None",
    )
    prediction_not_applicable: PredictionNotApplicableNotice | None = Field(
        None,
        description="규격가격동시입찰처럼 AI 예측가를 산출하지 않는 공고의 유형 안내. 해당 없으면 None",
    )
    negotiation_price_prediction: NegotiationPricePredictionNotice | None = Field(
        None,
        description="협상에의한계약 공고 가격평가 배점의 AI 예측 안내. 해당 없으면 None",
    )
    price_bounds: RecommendationPriceBounds | None = Field(None, description="최저가·최상가 구간")
    member_bid: MemberBidRecommendation | None = Field(
        None, description="보완 투찰률 기반 내 조건 추천 투찰가. 하한율 미상이면 unverifiable"
    )
    dispersed_bid: DispersedBidPayload | None = Field(
        None,
        description="사용자별 분산 추천 투찰가. 승리 구간 분위표가 없거나 추천 불가면 null",
    )
    win_distribution: WinDistributionPayload | None = Field(
        None,
        description="회원 입력과 무관한 과거 낙찰 실적 분포. 하한율이 확정되고 분위표가 있으면 "
        "성공·차단 응답 모두에 실린다",
    )
    member_recommended_price: int | None = Field(
        None,
        description="내 조건 추천가 (원). AI 예측가를 회원 정량점수 기준 통과 구간 안으로 옮긴 값",
    )
    member_recommendation_basis: Literal["ai", "raised_to_min", "lowered_to_max"] | None = Field(
        None,
        description="내 조건 추천가 근거. ai 는 예측가 그대로, raised_to_min 은 최저가로 올림, "
        "lowered_to_max 는 최상가로 내림",
    )
    member_recommended_low: int | None = Field(
        None, description="내 조건 추천가 범위 하한 (원). 서빙 모델 실측 오차를 반영한 값"
    )
    member_recommended_high: int | None = Field(
        None, description="내 조건 추천가 범위 상한 (원). 서빙 모델 실측 오차를 반영한 값"
    )
    member_recommended_error_pp: float | None = Field(
        None, description="범위에 쓴 서빙 모델 실측 오차 RMSE (%p)"
    )
    member_range_clipped_by_score: bool | None = Field(
        None,
        description="정량점수 기준 통과 구간이 내 조건 추천 구간을 실제로 잘랐는지. "
        "true 면 점수에 따라 구간이 달라지고, false 면 현재 점수에서는 시장 예측 범위 전체가 "
        "통과 구간 안이며, null 이면 구간 자체가 없음",
    )
    participant_stats: ParticipantCountStats = Field(
        default_factory=ParticipantCountStats, description="발주처 과거 참여업체 수 요약"
    )
    warnings: list[str] = Field(default_factory=list, description="경고 목록")
    created_at: datetime = Field(default_factory=utcnow, description="계산 일시")


# ============================================================================
# 사용자 프로필 CRUD 스키마
# ============================================================================


class EvaluationProfileCreate(BaseModel):
    """사용자 정량평가 프로필 생성 요청."""

    name: str = Field(..., max_length=100, description="프로필 명칭")
    framework: str = Field(
        default="servc_qualification",
        max_length=50,
        description="평가 기준 프레임워크",
    )
    input_schema_version: str = Field(
        default="1.0",
        max_length=20,
        description="입력 스키마 버전",
    )
    input_json: dict[str, Any] = Field(
        ...,
        description="사용자 정량평가 기본 입력값 딕셔너리",
    )


class EvaluationProfileUpdate(BaseModel):
    """사용자 정량평가 프로필 수정 요청."""

    name: str | None = Field(None, max_length=100, description="프로필 명칭")
    framework: str | None = Field(None, max_length=50, description="평가 기준 프레임워크")
    input_schema_version: str | None = Field(None, max_length=20, description="입력 스키마 버전")
    input_json: dict[str, Any] | None = Field(
        None, description="사용자 정량평가 기본 입력값 딕셔너리"
    )


class EvaluationProfileResponse(BaseModel):
    """사용자 정량평가 프로필 응답."""

    model_config = ConfigDict(from_attributes=True)

    id: int = Field(..., description="프로필 식별자 ID")
    user_id: int = Field(..., description="소유자 사용자 ID")
    name: str = Field(..., description="프로필 명칭")
    framework: str = Field(..., description="평가 기준 프레임워크")
    input_schema_version: str = Field(..., description="입력 스키마 버전")
    input_json: dict[str, Any] = Field(..., description="사용자 정량평가 기본 입력값")
    created_at: datetime = Field(..., description="생성 일시")
    updated_at: datetime = Field(..., description="수정 일시")


# ============================================================================
# 분석 스냅샷 CRUD 스키마
# ============================================================================


class EvaluationSnapshotCreate(BaseModel):
    """분석 스냅샷 저장 요청."""

    bid_id: int = Field(..., description="입찰공고 식별자 ID")
    rule_id: str = Field(..., max_length=100, description="적용된 심사 규칙 ID")
    model_id: str = Field(..., max_length=100, description="적용된 추천 모델 ID")
    model_version: str = Field(..., max_length=50, description="추천 모델 버전")
    input_json: dict[str, Any] = Field(..., description="분석에 사용된 전체 입력 스냅샷")
    result_json: dict[str, Any] = Field(..., description="산출된 분석 결과 스냅샷")
    evidence_items: list[EvidenceMetadata] = Field(
        default_factory=list,
        description="함께 보존할 증빙 서류 메타데이터 목록",
    )


class EvaluationSnapshotResponse(BaseModel):
    """분석 스냅샷 응답."""

    model_config = ConfigDict(from_attributes=True)

    id: int = Field(..., description="스냅샷 식별자 ID")
    bid_id: int = Field(..., description="입찰공고 식별자 ID")
    user_id: int = Field(..., description="소유자 사용자 ID")
    rule_id: str = Field(..., description="적용된 심사 규칙 ID")
    model_id: str = Field(..., description="적용된 추천 모델 ID")
    model_version: str = Field(..., description="추천 모델 버전")
    input_json: dict[str, Any] = Field(..., description="분석 입력 스냅샷")
    result_json: dict[str, Any] = Field(..., description="분석 결과 스냅샷")
    created_at: datetime = Field(..., description="스냅샷 생성 일시")
    evidence_items: list[EvidenceMetadata] = Field(
        default_factory=list,
        description="증빙 서류 메타데이터 목록",
    )
