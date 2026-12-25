"""
src/app/services/evaluation_rules_core.py

적격심사 규칙 레지스트리의 공통 자료형과 상수.
시·도 규칙 모듈과 기관 규칙 모듈이 함께 쓰는 EvaluationRule 자료형과 구간 검증
도우미를 담습니다. 순환 import 를 피하기 위해 조달청 규칙과 선택 로직은 이
모듈에 두지 않습니다.
"""

from __future__ import annotations

import itertools
from collections.abc import Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

RULE_SCOPE_ALL = "ALL"
RULE_SCOPE_INSTITUTION = "INSTITUTION"
RULE_SCOPE_REGION = "REGION"
RULE_SCOPE_VALUES = frozenset({RULE_SCOPE_ALL, RULE_SCOPE_INSTITUTION, RULE_SCOPE_REGION})

QUANT_BASIS_REGISTRY = "REGISTRY"
QUANT_BASIS_AGENCY_DOCUMENT_NOT_LOADED = "AGENCY_DOCUMENT_NOT_LOADED"

# 시·도 정량 배점표 식별자. 규칙 ID 와의 대응은 evaluation_rules_local 이 선언합니다.
LOCAL_QUANT_GG_SIMPLE = "gg_simple_labor"
LOCAL_QUANT_GG_GENERAL = "gg_general"
LOCAL_QUANT_SEOUL = "seoul_general"
LOCAL_QUANT_INCHEON_484 = "incheon_484"
LOCAL_QUANT_INCHEON_488 = "incheon_488"

# 입찰가격 평점 유무. 기존 규칙은 모두 FORMULA(입찰가격 산식 배점)이고, 기준표가
# 입찰가격 항목 없이 이행실적·경영상태 등 비가격 항목만 인쇄하고 "예정가격 이하 최저가격
# 입찰자 순"으로 심사하는 기관 기준만 NONE 입니다. NONE 규칙은 가격 배점한도·평점계수를
# 선언하지 않고 비가격 배점표(non_price_items)와 통과점수만 선언합니다.
PRICE_SCORE_FORMULA = "FORMULA"
PRICE_SCORE_NONE = "NONE"


@dataclass(frozen=True)
class PriceBand:
    """입찰가격 평점(B·k) 구간 하나.

    upper_bound 는 이 구간의 추정가격 상한(원)이며 이 값 **미만**이 이 구간에 들어갑니다.
    원문 표기가 "10억원 미만 5억원 이상"이면 upper_bound=10억, "5억원 미만 2억원 이상"이면
    5억이므로, 경계값은 상위 구간(이상 쪽)에 속합니다. None 은 상한 없음(마지막 구간)입니다.
    """

    upper_bound: Decimal | None
    # 원문이 배점한도를 용역 유형(계량화 정도 등)별로 여러 값으로 인쇄한 구간은 하나를
    # 고르지 않고 None 으로 두며, 그 사실을 label·source 에 남깁니다(예: 한국가스공사).
    max_price_score: Decimal | None
    multiplier: Decimal
    base_rate: Decimal | None = None
    # 원문이 "입찰가격이 예정가격의 X% 이상이면 가격평점 Y점" 처럼 인쇄한 평탄 조항입니다.
    # flat_ratio 는 그 비율(예: 0.9025), flat_score 는 고정 점수입니다. 둘은 함께 선언하며,
    # None 이면 평탄을 적용하지 않아 기존 규칙 결과가 그대로 유지됩니다. repr 에서는 빼서
    # 기존 규칙 상수의 지문(repr 기반)이 바뀌지 않게 합니다.
    flat_ratio: Decimal | None = field(default=None, repr=False)
    flat_score: Decimal | None = None
    label: str = ""
    source: str | None = None
    # 이 구간에 인쇄된 낙찰하한율(%). 원문이 구간마다 다른 하한율을 인쇄한 별표만 값을
    # 가지며, None 이면 규칙 대표값(EvaluationRule.lwlt_rate)을 씁니다. 공고 하한율이
    # 있으면 언제나 공고값이 우선입니다. 별표가 하한율을 인쇄하지 않아도 기준비율·통과점수·
    # 평점계수가 모두 인쇄되어 계산값이 하나로 확정되는 경우에는 그 계산값을 담습니다.
    lwlt_rate: Decimal | None = None


@dataclass(frozen=True)
class NonPriceTier:
    """비가격 심사항목 안의 한 행(평점 구간)입니다.

    기준표가 인쇄한 행 순서를 그대로 옮깁니다. 이행실적처럼 금액 배수로 갈리는 항목은
    lower_ratio(이상)·upper_ratio(미만)를, 경영상태처럼 신용평가등급으로 갈리는 항목은
    grade_floor(허용되는 가장 낮은 등급)·grade_ceiling(허용되는 가장 높은 등급)을 씁니다.
    배수가 아닌 항목에 배수를, 등급이 아닌 항목에 등급을 적지 않도록 규칙 선언에서
    검사합니다.
    """

    label: str
    score: Decimal
    lower_ratio: Decimal | None = None
    upper_ratio: Decimal | None = None
    grade_floor: str | None = None
    grade_ceiling: str | None = None


@dataclass(frozen=True)
class NonPriceItem:
    """가격 평점이 없는 기준표의 비가격 심사항목 하나(예: 이행실적 50, 경영상태 50)."""

    item: str
    max_score: Decimal
    basis: str
    tiers: tuple[NonPriceTier, ...] = ()
    source: str | None = None


@dataclass(frozen=True)
class ThresholdBand:
    """통과점수(T) 구간 하나. 경계가 PriceBand 와 다를 수 있습니다."""

    upper_bound: Decimal | None
    pass_threshold: Decimal
    label: str = ""
    source: str | None = None


@dataclass(frozen=True)
class PriceRankScore:
    """입찰가격 순위 하나에 인쇄된 고정 점수.

    원문이 입찰가격 배점을 산식이 아니라 순위별 평점표(예: 1순위 30.0, 2순위 27.0)로만
    인쇄한 기관 기준에 씁니다. rank 는 1부터 시작하는 유효 입찰자 순위입니다.
    """

    rank: int
    score: Decimal


def _validate_bands(bands: Sequence[Any], *, axis: str, allow_bounded_top: bool = False) -> None:
    """구간 목록의 순서와 상한 규칙을 검사합니다.

    원칙적으로 마지막 구간은 상한이 없어야 합니다. 원문이 마지막 구간의 상한까지 인쇄한
    규칙만 allow_bounded_top 으로 그 사실을 선언하며, 그보다 큰 추정가격은 구간을 고르지
    못해 계산이 차단됩니다.
    """
    open_upper = 0
    previous: Decimal | None = None
    for band in bands:
        if band.upper_bound is None:
            open_upper += 1
            continue
        if previous is not None and band.upper_bound <= previous:
            raise ValueError(f"{axis} 구간이 추정가격 오름차순이 아닙니다.")
        previous = band.upper_bound
    if open_upper > 1:
        raise ValueError(f"{axis} 구간에서 상한 없는 구간은 마지막 하나만 허용합니다.")
    if not allow_bounded_top and bands and bands[-1].upper_bound is not None:
        raise ValueError(f"{axis} 구간의 마지막은 상한 없는 구간이어야 합니다.")


@dataclass(frozen=True)
class EvaluationRule:
    """일반용역 적격심사 별표 평가 규칙 선언형 객체.

    버전이 고정된 선언형 규칙으로, 규칙 ID, 시행일, 출처, 식별 문자열, 낙찰하한율을 관리합니다.
    """

    rule_id: str
    service_type: str
    table_name: str
    description: str
    effective_date: str
    source: str
    patterns: tuple[str, ...]
    lwlt_rate: Decimal | None
    base_rate: Decimal = Decimal("0.90")
    sample_count: int = 0
    # 가격배점한도(B)·평점계수(k)·통과점수(T). 규칙 레지스트리가 원문으로 확정한 규칙만 값을 갖고,
    # 확정 근거가 없는 규칙은 추측하지 않고 None 으로 둡니다. 사용자 직접 입력은 이 선언값을
    # 덮어쓰는 용도로만 남습니다. 출처(또는 미확인 사유)는 score_table_source 에 남깁니다.
    max_price_score: Decimal | None = None
    multiplier: Decimal | None = None
    max_price_score_by_500m: tuple[Decimal, Decimal] | None = None
    multiplier_by_notice: tuple[Decimal, Decimal] | None = None
    pass_threshold: Decimal | None = None
    # 시·도 자체 별표처럼 추정가격 3~4구간으로 B·k·T 가 갈리는 규칙은 위 단일·2구간 필드 대신
    # 아래 두 구간 목록으로 표현합니다. 기존 규칙은 모두 None 이라 기존 경로가 그대로 유지됩니다.
    price_bands: tuple[PriceBand, ...] | None = None
    threshold_bands: tuple[ThresholdBand, ...] | None = None
    # 원문이 마지막 구간의 상한까지 인쇄한 규칙은 True 로 두어, 그보다 큰 추정가격이 어느
    # 구간에도 들지 않아 계산이 차단됨을 선언합니다(예: 국토교통부 감리용역 10억원 미만).
    bounded_price_top: bool = False
    quant_basis: str = QUANT_BASIS_REGISTRY
    score_table_source: str | None = None
    contract_regime: str | None = None
    institution_scope: str = RULE_SCOPE_ALL
    institution_code: str | None = None
    institution_name: str | None = None
    # 원문이 함께 쓰는 기관 이름(예: 국가유산청-문화재청). 공고에 코드가 없을 때만 씁니다.
    institution_aliases: tuple[str, ...] = ()
    # 이 규칙의 효력이 끝나는 시행일. 시·도 구판 별표처럼 후속 규칙이 시행돼 폐지된 규칙에만
    # 적고, 공고일이 그 날짜 이상이면 같은 세부유형 후보에서 밀립니다(현행 규칙은 None).
    superseded_date: str | None = None
    # 원문 적용 범위 조항이 적용 주체에 하위 조직(지역본부·지사·사업소·소속기관)을 명시한
    # 기관만 선언합니다. 정확 일치가 실패한 뒤의 2차 판정에만 쓰며, 코드 대역을 선언한
    # 규칙은 코드가 이름보다 우선합니다.
    subunit_name_prefixes: tuple[str, ...] = ()
    subunit_code_prefixes: tuple[str, ...] = ()
    region_code: str | None = None
    region_name: str | None = None
    # 세부기준 원문이 '폐기물처리용역 … 건설폐기물 처리용역은 제외한다' 고 정의했거나, 공고문이
    # 환경부고시 「건설폐기물처리용역 적격업체 평가기준」을 인용하는 규칙은 아래 값 하나로
    # 선언합니다. _select_local_rule 은 낙찰방법명이 고시 띠 표기에 맞고 건설폐기물 신호가
    # 확인될 때 그 규칙을 후보에서 빼 환경부고시 경로로 넘깁니다.
    # - "band": 낙찰방법명 일치만으로 제외(대구, 원문에 제외 조항 명시)
    # - "named": 공고명(bidNtceNm)에 '건설폐기물' 또는 조달분류에 '건설폐기물처리서비스'
    # - "named_except_haul": "named" 신호에 더해 공고명에 '처리' 가 있을 때만 제외(울산)
    # - "notice_cited": 원문 제외 문구는 없으나 공고문이 고시를 인용하는 시·도(서울·부산·
    #   제주·경남·충남). 신호 판정은 "named" 와 같고 선언 근거만 다릅니다.
    cdw_exclusion: str | None = None
    # 입찰가격 배점을 순위별 고정점수로 인쇄한 기관 기준(예: 주택관리공단 적격심사
    # 세부기준 2024.4)의 순위별 점수입니다. 값이 있으면 가격 배점한도·평점계수·기준비율·
    # 가격 구간·통과점수·낙찰하한율을 선언하지 않고, 가격 산식 계산 경로를 타지 않습니다.
    # 선정 방식은 "최고점자 선정"이고 순위별 점수만 안내합니다. repr 에서는 빼서 기존
    # 규칙 상수의 지문(repr 기반)이 바뀌지 않게 합니다.
    price_rank_scores: tuple[PriceRankScore, ...] = field(default=(), repr=False)
    # 공고 첨부가 기관명 없이 기준명만 인쇄한 발췌본(예: '적격심사 세부기준' 표)이어도
    # 판정 키를 줄 수 있는 규칙임을 선언합니다. 판정 경로는 그 발췌본이 인쇄한 배점한도·
    # 기준비율·평점계수·통과점수·낙찰하한율이 이 규칙의 구간 값과 모두 같고 후보가 하나로
    # 남을 때만 키를 내므로, 선언한 규칙 밖으로는 번지지 않습니다. 기본 False 이며 repr 에서는
    # 빼서 기존 규칙 상수의 지문(repr 기반)이 바뀌지 않게 합니다.
    bare_citation: bool = field(default=False, repr=False)
    # 입찰가격 평점이 없는 최저가 적격형 기준표(예: 한국해운조합 적격심사 기준표)를
    # 표현합니다. True 면 가격 배점한도·평점계수·기준비율·가격 구간을 선언하지 않고,
    # 비가격 배점표(non_price_items)와 통과점수로만 심사합니다. 낙찰자는 "예정가격 이하
    # 최저가격 입찰자 순"으로 정해지므로 투찰률을 역산하지 않습니다.
    # 네 필드는 repr 에서 빼서 기존 규칙 상수의 repr 기반 지문이 바뀌지 않게 합니다
    # (PriceBand.flat_ratio 와 같은 처리).
    price_score_absent: bool = field(default=False, repr=False)
    non_price_items: tuple[NonPriceItem, ...] = field(default=(), repr=False)
    # 기준표가 적/부로 인쇄한 신인도 항목 이름입니다. 하나라도 부적격이면 종합평점과
    # 무관하게 낙찰자로 결정하지 않습니다.
    disqualification_items: tuple[str, ...] = field(default=(), repr=False)
    # 낙찰자 결정 방식을 원문 문장으로 남깁니다(예: "예정가격 이하 최저가격 입찰자 순").
    award_basis: str | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        if self.max_price_score is not None and self.max_price_score_by_500m is not None:
            raise ValueError("B 단일값과 추정가격 조건부 값은 동시에 선언할 수 없습니다.")
        if self.multiplier is not None and self.multiplier_by_notice is not None:
            raise ValueError("k 단일값과 고시금액 조건부 값은 동시에 선언할 수 없습니다.")
        if self.price_bands is not None:
            if any(
                value is not None
                for value in (
                    self.max_price_score,
                    self.max_price_score_by_500m,
                    self.multiplier,
                    self.multiplier_by_notice,
                )
            ):
                raise ValueError("price_bands 와 기존 B·k 필드는 동시에 선언할 수 없습니다.")
            if not self.price_bands:
                raise ValueError("price_bands 는 최소 한 구간이 필요합니다.")
            if not self.threshold_bands:
                raise ValueError("price_bands 규칙은 threshold_bands 를 함께 선언해야 합니다.")
            if any(band.multiplier <= 0 for band in self.price_bands):
                raise ValueError("PriceBand 의 평점계수(k)는 0보다 커야 합니다.")
            for band in self.price_bands:
                if (band.flat_ratio is None) != (band.flat_score is None):
                    raise ValueError(
                        "PriceBand 의 flat_ratio 와 flat_score 는 함께 선언해야 합니다."
                    )
                if (
                    band.flat_ratio is not None
                    and band.base_rate is not None
                    and band.flat_ratio <= band.base_rate
                ):
                    raise ValueError("PriceBand 의 flat_ratio 는 기준비율보다 커야 합니다.")
                if (
                    band.flat_score is not None
                    and band.max_price_score is not None
                    and band.flat_score > band.max_price_score
                ):
                    raise ValueError("PriceBand 의 flat_score 는 배점한도(B)보다 클 수 없습니다.")
            _validate_bands(
                self.price_bands, axis="PriceBand", allow_bounded_top=self.bounded_price_top
            )
        if self.threshold_bands is not None:
            if self.pass_threshold is not None:
                raise ValueError("threshold_bands 와 pass_threshold 는 동시에 선언할 수 없습니다.")
            if not self.threshold_bands:
                raise ValueError("threshold_bands 는 최소 한 구간이 필요합니다.")
            _validate_bands(
                self.threshold_bands, axis="ThresholdBand", allow_bounded_top=self.bounded_price_top
            )
        if self.institution_scope not in RULE_SCOPE_VALUES:
            raise ValueError(f"지원하지 않는 기관 범위입니다: {self.institution_scope}")
        if self.bare_citation and self.institution_scope != RULE_SCOPE_INSTITUTION:
            raise ValueError(
                "기관명 없는 발췌본 인용 매칭은 INSTITUTION 규칙에만 선언할 수 있습니다."
            )
        if self.institution_scope == RULE_SCOPE_INSTITUTION and not (
            self.institution_code or self.institution_name
        ):
            raise ValueError("INSTITUTION 규칙은 기관 코드 또는 기관명이 필요합니다.")
        if self.institution_scope == RULE_SCOPE_REGION and not (
            self.region_code or self.region_name
        ):
            raise ValueError("REGION 규칙은 지역 코드 또는 지역명이 필요합니다.")
        if (self.subunit_name_prefixes or self.subunit_code_prefixes) and (
            self.institution_scope != RULE_SCOPE_INSTITUTION
        ):
            raise ValueError("하위 조직 확장은 INSTITUTION 규칙에만 선언할 수 있습니다.")
        self._validate_rank_price_scores()
        self._validate_non_price_basis()

    def _validate_rank_price_scores(self) -> None:
        """순위별 고정 입찰가격 점수 선언의 짝과 순서를 검사합니다.

        순위별 점수는 가격 산식이 없는 규칙이므로 가격 배점한도·평점계수·가격 구간·
        통과점수·낙찰하한율과 함께 선언할 수 없습니다. 이 검사가 없으면 원문에 없는
        산식이나 통과점수가 순위 규칙에 섞여 화면 계산이 두 갈래로 갈립니다.
        """
        if not self.price_rank_scores:
            return
        price_params = (
            self.max_price_score,
            self.max_price_score_by_500m,
            self.multiplier,
            self.multiplier_by_notice,
            self.price_bands,
        )
        if any(value is not None for value in price_params):
            raise ValueError("순위별 가격점수 규칙에는 입찰가격 배점·산식을 선언할 수 없습니다.")
        if self.pass_threshold is not None or self.threshold_bands is not None:
            raise ValueError("순위별 가격점수 규칙에는 통과점수를 선언할 수 없습니다.")
        if self.lwlt_rate is not None:
            raise ValueError("순위별 가격점수 규칙에는 낙찰하한율을 선언할 수 없습니다.")
        ranks = [item.rank for item in self.price_rank_scores]
        if ranks != list(range(1, len(ranks) + 1)):
            raise ValueError("순위별 가격점수의 순위는 1부터 빠짐없이 이어져야 합니다.")
        scores = [item.score for item in self.price_rank_scores]
        if any(score < 0 for score in scores):
            raise ValueError("순위별 가격점수는 0 이상이어야 합니다.")
        if any(later > earlier for earlier, later in itertools.pairwise(scores)):
            raise ValueError("순위별 가격점수는 순위가 낮을수록 커질 수 없습니다.")

    def _validate_non_price_basis(self) -> None:
        """입찰가격 평점 없음(non_price_items) 선언의 짝을 검사합니다.

        가격 평점이 없는 규칙은 가격 배점한도·평점계수·가격 구간을 함께 선언할 수 없고,
        비가격 배점표와 통과점수를 반드시 함께 가져야 합니다. 반대로 비가격 배점표는
        가격 평점이 없는 규칙에만 붙습니다. 이 검사가 없으면 원문에 없는 가격 산식을
        규칙에 끼워 넣거나, 통과점수 없이 비가격 표만 남는 선언이 통과합니다.
        """
        price_params = (
            self.max_price_score,
            self.max_price_score_by_500m,
            self.multiplier,
            self.multiplier_by_notice,
            self.price_bands,
        )
        if not self.price_score_absent:
            if self.non_price_items:
                raise ValueError("비가격 배점표는 가격 평점이 없는 규칙에만 선언할 수 있습니다.")
            if self.disqualification_items:
                raise ValueError(
                    "신인도 적/부 항목은 가격 평점이 없는 규칙에만 선언할 수 있습니다."
                )
            return
        if any(value is not None for value in price_params):
            raise ValueError("가격 평점이 없는 규칙에는 입찰가격 배점·산식을 선언할 수 없습니다.")
        if not self.non_price_items:
            raise ValueError("가격 평점이 없는 규칙은 비가격 배점표를 함께 선언해야 합니다.")
        if self.pass_threshold is None:
            raise ValueError("가격 평점이 없는 규칙은 비가격 통과점수를 함께 선언해야 합니다.")
        for item in self.non_price_items:
            if item.max_score <= 0:
                raise ValueError(f"비가격 항목 배점은 0보다 커야 합니다: {item.item}")
            for tier in item.tiers:
                if (
                    tier.lower_ratio is not None
                    and tier.upper_ratio is not None
                    and tier.lower_ratio >= tier.upper_ratio
                ):
                    raise ValueError(f"비가격 항목 구간의 하한이 상한 이상입니다: {item.item}")
                if tier.grade_floor is not None and tier.grade_ceiling is not None:
                    raise ValueError(
                        f"신용평가등급 구간은 허용 등급 하나로만 선언합니다: {item.item}"
                    )
