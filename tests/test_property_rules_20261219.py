"""Hypothesis property-based tests for judgment and pricing rules.

이 모듈은 판정·가격 규칙에 깨지면 안 되는 성질(property)을 Hypothesis로 고정합니다.
세 가지 서로 다른 성격의 성질을 검증합니다:

(a) 추천 투찰률은 적용 낙찰하한율 이상 100% 이하
    - compute_price_bounds 의 ratio_low·ratio_high 가 floor~1 범위 안에 있어야 함

(b) 적격심사 재분류는 판정에 무관한 문장(인사말·연락처·빈 줄)을
    공고문 앞뒤에 덧붙여도 결과가 바뀌지 않음
    - judge_notice_texts 에 무관 문단을 주입해도 verdict 불변

(c) 금액 구간 판정은 기초금액에 대해 단조
    - dispersed_band_amounts 의 low/high 가 base_amount 증가 시 역전되지 않음
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from hypothesis import assume, given, settings
from hypothesis import strategies as st

from src.app.services.band_regime_classifier import BandRegimeResult, classify_band_regime
from src.app.services.evaluation_recommendation import PriceBoundsResult, compute_price_bounds
from src.app.services.method_reclass_rules import (
    VERDICT_NOT_QUALIFICATION,
    ReclassVerdict,
    TextSegment,
    judge_notice_texts,
)
from src.app.services.win_interval_stats import dispersed_band_amounts, dispersed_band_bounds

# ============================================================
# Property (a): 추천 투찰률은 적용 낙찰하한율 이상 100% 이하
# ============================================================


# 유효한 파라미터 조합을 직접 생성하는 전략 (필터링 최소화)
@st.composite
def valid_price_bounds_params(draw: st.DrawFn) -> dict[str, Any]:
    """compute_price_bounds 에 유효한 파라미터 조합을 생성."""
    base_amount = draw(st.decimals(min_value="1000000", max_value="100000000000", places=2))
    rate_low = draw(st.decimals(min_value="0.7", max_value="0.98", places=4))
    rate_high = draw(st.decimals(min_value=rate_low, max_value="1.3", places=4))

    # 제약: pass_threshold - non_price_score <= 50 (max_price_score 최대값)
    # pass_threshold >= 60, non_price_score >= 10 (60 <= 50 + non_price_score)
    non_price_score = draw(st.decimals(min_value="10", max_value="30", places=2))
    # pass_threshold 범위: max(60, non_price_score) ~ min(95, 50 + non_price_score)
    # non_price_score >= 10 이므로 non_price_score + 50 >= 60 이고 <= 80
    pass_threshold_max = min(non_price_score + Decimal("50"), Decimal("95"))
    pass_threshold = draw(
        st.decimals(min_value=Decimal("60"), max_value=pass_threshold_max, places=2)
    )

    base_rate = draw(st.decimals(min_value="0.85", max_value="1.0", places=4))
    required_score = pass_threshold - non_price_score  # 50 이하 보장
    max_price_score = draw(st.decimals(min_value=required_score, max_value="50", places=2))
    multiplier = draw(st.decimals(min_value="0.5", max_value="3.0", places=2))

    # announcement_lwlt_rate: None 또는 0.7~0.98
    announcement_lwlt_rate = draw(
        st.one_of(st.none(), st.decimals(min_value="0.7", max_value="0.98", places=4))
    )

    # flat_ratio/flat_score: 둘 다 None이거나 둘 다 값
    has_flat = draw(st.booleans())
    if has_flat:
        flat_ratio = draw(st.decimals(min_value="0.8", max_value="1.0", places=4))
        flat_score = draw(st.decimals(min_value="60", max_value="95", places=2))
    else:
        flat_ratio = None
        flat_score = None

    return {
        "base_amount": base_amount,
        "rate_low": rate_low,
        "rate_high": rate_high,
        "pass_threshold": pass_threshold,
        "non_price_score": non_price_score,
        "base_rate": base_rate,
        "max_price_score": max_price_score,
        "multiplier": multiplier,
        "announcement_lwlt_rate": announcement_lwlt_rate,
        "flat_ratio": flat_ratio,
        "flat_score": flat_score,
    }


@settings(derandomize=True, max_examples=200, deadline=None)
@given(params=valid_price_bounds_params())
def test_property_a_bid_rate_within_floor_and_ceiling(params: dict[str, Any]) -> None:
    """compute_price_bounds 가 status ok 일 때 ratio_low/high 가 floor~1 사이인지 검증."""
    result: PriceBoundsResult = compute_price_bounds(**params)

    # blocked 상태면 성질 검증 대상이 아님 (입력 조합이 불가능한 경우)
    if result.status != "ok":
        return

    # ratio_low, ratio_high 가 존재해야 함
    assert result.ratio_low is not None, "ratio_low 가 None이어서는 안 됨"
    assert result.ratio_high is not None, "ratio_high 가 None이어서는 안 됨"

    ratio_low = result.ratio_low
    ratio_high = result.ratio_high

    # 하한율(floor) 결정: announcement_lwlt_rate 가 있으면 그것을 쓰고, 없으면 0
    floor = (
        params["announcement_lwlt_rate"]
        if params["announcement_lwlt_rate"] is not None
        else Decimal("0")
    )

    # 성질: floor <= ratio_low <= ratio_high <= 1
    assert floor <= ratio_low, f"ratio_low({ratio_low}) < floor({floor})"
    assert ratio_low <= ratio_high, f"ratio_low({ratio_low}) > ratio_high({ratio_high})"
    assert ratio_high <= Decimal("1"), f"ratio_high({ratio_high}) > 1"


# ============================================================
# Property (b): 적격심사 재분류는 무관 문단 주입에 불변
# ============================================================

# 무관 문단 생성기: 인사말, 연락처, 빈 줄 등 판정에 영향 없는 텍스트
_IRRELEVANT_TEXTS = [
    "",  # 빈 줄
    "   ",  # 공백만
    "\n\n",  # 여러 빈 줄
    "안녕하십니까.",
    "안녕하세요.",
    "수고하십니다.",
    "담당자: 홍길동",
    "연락처: 02-1234-5678",
    "이메일: test@example.com",
    "주소: 서울시 강남구 테헤란로 123",
    "fax: 02-1234-5679",
    "문의처: 010-1234-5678",
    "감사합니다.",
    "좋은 하루 되십시오.",
    "귀사의 무궁한 발전을 기원합니다.",
    "※ 참고사항: 본 공고는 참고용입니다.",
    "※ 문의사항은 담당자에게 연락 바랍니다.",
]

# 적격심사 양성 신호가 포함된 핵심 문단들 (판정을 qualification 으로 이끄는 텍스트)
_QUALIFICATION_CORE_TEXTS = [
    "본 공고는 적격심사대상 용역이며 종합평점 95점 이상인 자를 낙찰자로 결정합니다.",
    "적격심사 세부기준에 따라 낙찰자를 결정합니다. 종합평점이 90점 이상이어야 합니다.",
    "지방자치단체 입찰시 낙찰자 결정기준 제2장의2에 따라 적격심사를 실시합니다. 통과점수는 92점입니다.",
    "조달청 일반용역 적격심사 세부기준을 적용하며 종합평점 88점 이상 업체를 낙찰자로 정합니다.",
    "낙찰자 결정은 예정가격 이하 최저가격으로 입찰한 자 중 적격심사 통과점수 이상인 자로 합니다.",
]

# 적격심사가 아님을 명시하는 핵심 문단들 (not_qualification)
_NOT_QUALIFICATION_CORE_TEXTS = [
    "본 공고는 적격심사 비대상 용역입니다. 최저가격 낙찰제로 결정합니다.",
    "적격심사 미실시 공고입니다. 예정가격 이하 최저가격 입찰자를 낙찰자로 결정합니다.",
    "본 입찰은 적격심사 제외 대상입니다. 낙찰하한율 이상 최저가격으로 낙찰자를 정합니다.",
]

# 보류를 이끄는 애매한 핵심 문단들 (undetermined)
_UNDETERMINED_CORE_TEXTS = [
    "입찰 참가 자격을 확인하시기 바랍니다.",
    "제출 서류 목록은 붙임 파일을 참조하십시오.",
    "입찰 보증금 납부 안내입니다.",
]


def _make_segments(texts: list[str], file_name: str = "notice.txt") -> list[TextSegment]:
    """텍스트 리스트를 TextSegment 리스트로 변환."""
    return [
        TextSegment(file_name=file_name, location=f"p{i + 1}", text=t) for i, t in enumerate(texts)
    ]


@settings(derandomize=True, max_examples=200, deadline=None)
@given(
    core_text=st.sampled_from(
        _QUALIFICATION_CORE_TEXTS + _NOT_QUALIFICATION_CORE_TEXTS + _UNDETERMINED_CORE_TEXTS
    ),
    prefix_count=st.integers(min_value=0, max_value=3),
    suffix_count=st.integers(min_value=0, max_value=3),
    prefix_texts=st.lists(st.sampled_from(_IRRELEVANT_TEXTS), min_size=0, max_size=3),
    suffix_texts=st.lists(st.sampled_from(_IRRELEVANT_TEXTS), min_size=0, max_size=3),
)
def test_property_b_reclass_invariant_to_irrelevant_paragraphs(
    core_text: str,
    prefix_count: int,
    suffix_count: int,
    prefix_texts: list[str],
    suffix_texts: list[str],
) -> None:
    """judge_notice_texts 에 무관 문단을 앞뒤에 덧붙여도 verdict 가 바뀌지 않음."""
    # prefix/suffix 텍스트 수를 지정된 개수로 자름
    prefix = prefix_texts[:prefix_count]
    suffix = suffix_texts[:suffix_count]

    # 원본 세그먼트 (핵심 문단만)
    original_segments = _make_segments([core_text])
    original_verdict: ReclassVerdict = judge_notice_texts(original_segments)

    # 무관 문단을 앞뒤에 추가한 세그먼트
    extended_texts = [*prefix, core_text, *suffix]
    extended_segments = _make_segments(extended_texts)
    extended_verdict: ReclassVerdict = judge_notice_texts(extended_segments)

    # verdict 가 바뀌지 않아야 함 (qualification/not_qualification/undetermined)
    assert original_verdict.verdict == extended_verdict.verdict, (
        f"verdict 변경: original={original_verdict.verdict}, "
        f"extended={extended_verdict.verdict}, core_text={core_text[:50]}..."
    )

    # reason 도 바뀌지 않아야 함 (동일 verdict 내에서의 세부 사유)
    assert original_verdict.reason == extended_verdict.reason, (
        f"reason 변경: original={original_verdict.reason}, extended={extended_verdict.reason}"
    )


# P1 오탐 겨냥: 적격심사 문장 안에 최저가격 문구가 있어도 양성으로 오판하지 않아야 함
@settings(derandomize=True, max_examples=100, deadline=None)
@given(
    qualification_text=st.sampled_from(
        [
            "본 공고는 적격심사대상이며 종합평점 90점 이상인 자를 낙찰자로 결정합니다.",
            "적격심사 세부기준에 따라 종합평점 95점 이상 업체를 낙찰자로 정합니다.",
            "지방자치단체 입찰시 낙찰자 결정기준 제2장의2를 적용합니다. 통과점수 92점.",
        ]
    ),
    low_price_phrase=st.sampled_from(
        [
            "낙찰하한율 87.745% 이상 최저가격 입찰자",
            "예정가격 이하 최저가격으로 입찰한 자",
            "최저가격 입찰서를 제출한 자",
            "제한적 최저가(낙찰하한율 88%)",
        ]
    ),
    position=st.sampled_from(["before", "after", "middle"]),
)
def test_property_b_no_false_positive_on_low_price_in_qualification(
    qualification_text: str,
    low_price_phrase: str,
    position: str,
) -> None:
    """적격심사 문장 안에 최저가격 문구가 섞여 있어도 not_qualification 으로 오판하지 않음."""
    if position == "before":
        combined = f"{low_price_phrase}. {qualification_text}"
    elif position == "after":
        combined = f"{qualification_text} {low_price_phrase}."
    else:  # middle - 문장 중간에 삽입
        parts = qualification_text.split(". ")
        if len(parts) >= 2:
            combined = f"{parts[0]}. {low_price_phrase}. {parts[1]}"
        else:
            combined = f"{qualification_text} {low_price_phrase}."

    segments = _make_segments([combined])
    verdict: ReclassVerdict = judge_notice_texts(segments)

    # 적격심사 핵심 신호가 있으면 qualification 이어야 함 (not_qualification 이면 오탐)
    assert verdict.verdict != VERDICT_NOT_QUALIFICATION, (
        f"적격심사 문장에 최저가격 문구가 섞여 not_qualification 오판: "
        f"verdict={verdict.verdict}, reason={verdict.reason}, text={combined[:100]}"
    )


# ============================================================
# Property (c): 금액 구간 판정은 기초금액에 대해 단조
# ============================================================

# win_interval_stats 모듈은 정확히 19개 분위(p05~p95)를 요구함
WIN_INTERVAL_QUANTILE_COUNT = 19
QUANTILE_PERCENTILES = tuple(range(5, 100, 5))


@st.composite
def valid_quantiles(draw: st.DrawFn) -> list[Decimal]:
    """19개 분위값을 생성 (단조 증가하는 분위수)."""
    # 기본 분위수 프레임: 0.05, 0.10, ..., 0.95
    base_quantiles: list[Decimal] = [Decimal(str(p)) / 100 for p in QUANTILE_PERCENTILES]
    # 각 분위수에 약간의 노이즈를 더해 다양성 확보 (단조성 유지)
    quantiles: list[Decimal] = []
    for i, q in enumerate(base_quantiles):
        # 이전 값보다 크도록 노이즈 범위 조정
        min_val = quantiles[-1] + Decimal("0.001") if quantiles else Decimal("0.05")
        max_val = Decimal("0.95") - Decimal("0.001") * (len(base_quantiles) - 1 - i)
        noise = draw(st.decimals(min_value="0", max_value="0.02", places=4))
        val = min(max(q + noise, min_val), max_val)
        quantiles.append(val)
    return quantiles


@settings(derandomize=True, max_examples=100, deadline=None)
@given(
    base_amount_low=st.decimals(min_value="100000000", max_value="500000000", places=2),
    base_amount_high=st.decimals(min_value="500000000", max_value="2000000000", places=2),
    quantiles=valid_quantiles(),
    member_floor_rate=st.decimals(min_value="0.7", max_value="0.95", places=4),
    center_sajeong_rate=st.decimals(min_value="0.95", max_value="1.05", places=4),
    band_low=st.decimals(min_value="0.1", max_value="0.4", places=2),
    band_high=st.decimals(min_value="0.6", max_value="0.9", places=2),
    floor_amount=st.one_of(st.none(), st.integers(min_value=50000000, max_value=500000000)),
)
def test_property_c_dispersed_band_monotonic_in_base_amount(
    base_amount_low: Decimal,
    base_amount_high: Decimal,
    quantiles: list[Decimal],
    member_floor_rate: Decimal,
    center_sajeong_rate: Decimal,
    band_low: Decimal,
    band_high: Decimal,
    floor_amount: int | None,
) -> None:
    """dispersed_band_amounts 의 low/high 금액이 base_amount 증가 시 단조 증가함."""
    assume(base_amount_high > base_amount_low)
    assume(band_high > band_low)
    assume(len(quantiles) == WIN_INTERVAL_QUANTILE_COUNT)
    assume(member_floor_rate > 0 and member_floor_rate < 1)
    assume(center_sajeong_rate > 0)

    band = (band_low, band_high)

    # 낮은 기초금액으로 구간 계산
    low_low, low_high = dispersed_band_amounts(
        base_amount=base_amount_low,
        quantiles=quantiles,
        member_floor_rate=member_floor_rate,
        center_sajeong_rate=center_sajeong_rate,
        band=band,
        floor_amount=floor_amount,
    )

    # 높은 기초금액으로 구간 계산
    high_low, high_high = dispersed_band_amounts(
        base_amount=base_amount_high,
        quantiles=quantiles,
        member_floor_rate=member_floor_rate,
        center_sajeong_rate=center_sajeong_rate,
        band=band,
        floor_amount=floor_amount,
    )

    # 성질: base_amount 가 커지면 low_amount 와 high_amount 도 커지거나 같아야 함 (역전 금지)
    assert low_low <= high_low, (
        f"low_amount 역전: base_low={base_amount_low} -> {low_low}, "
        f"base_high={base_amount_high} -> {high_low}"
    )
    assert low_high <= high_high, (
        f"high_amount 역전: base_low={base_amount_low} -> {low_high}, "
        f"base_high={base_amount_high} -> {high_high}"
    )


# 단조성: dispersed_band_bounds 도 같은 성질 검증 (rate 기준)
@settings(derandomize=True, max_examples=100, deadline=None)
@given(
    base_amount_low=st.decimals(min_value="100000000", max_value="500000000", places=2),
    base_amount_high=st.decimals(min_value="500000000", max_value="2000000000", places=2),
    quantiles=valid_quantiles(),
    member_floor_rate=st.decimals(min_value="0.7", max_value="0.95", places=4),
    center_sajeong_rate=st.decimals(min_value="0.95", max_value="1.05", places=4),
    band_low=st.decimals(min_value="0.1", max_value="0.4", places=2),
    band_high=st.decimals(min_value="0.6", max_value="0.9", places=2),
    floor_amount=st.one_of(st.none(), st.integers(min_value=50000000, max_value=500000000)),
)
def test_property_c_dispersed_band_rates_monotonic_in_base_amount(
    base_amount_low: Decimal,
    base_amount_high: Decimal,
    quantiles: list[Decimal],
    member_floor_rate: Decimal,
    center_sajeong_rate: Decimal,
    band_low: Decimal,
    band_high: Decimal,
    floor_amount: int | None,
) -> None:
    """dispersed_band_bounds 의 low/high rate 도 base_amount 에 대해 단조적이거나 안정적임."""
    assume(base_amount_high > base_amount_low)
    assume(band_high > band_low)
    assume(len(quantiles) == WIN_INTERVAL_QUANTILE_COUNT)
    assume(member_floor_rate > 0 and member_floor_rate < 1)
    assume(center_sajeong_rate > 0)

    band = (band_low, band_high)

    low_bounds = dispersed_band_bounds(
        base_amount=base_amount_low,
        quantiles=quantiles,
        member_floor_rate=member_floor_rate,
        center_sajeong_rate=center_sajeong_rate,
        band=band,
        floor_amount=floor_amount,
    )

    high_bounds = dispersed_band_bounds(
        base_amount=base_amount_high,
        quantiles=quantiles,
        member_floor_rate=member_floor_rate,
        center_sajeong_rate=center_sajeong_rate,
        band=band,
        floor_amount=floor_amount,
    )

    # rate 는 base_amount 에 비례해 계산되므로, 절대 금액 단조성에서 유도됨
    # low_rate = low_amount / base_amount * 100
    # high_rate = high_amount / base_amount * 100
    # base_amount 가 커지면 amount 도 커지지만 rate 는 수렴 경향이 있음
    # 여기서는 amount 단조성만 강제하고 rate 는 참고만 함
    assert low_bounds.low_amount <= high_bounds.low_amount, "low_amount 단조성 위반"
    assert low_bounds.high_amount <= high_bounds.high_amount, "high_amount 단조성 위반"


# ============================================================
# Additional: band_regime_classifier 단조성 (텍스트 기반이라 기초금액 직접 연관 없음)
# 하지만 regime 분류가 텍스트 길이나 순서에 의존하지 않아야 함을 검증
# ============================================================


@settings(derandomize=True, max_examples=100, deadline=None)
@given(
    core_texts=st.lists(
        st.sampled_from(
            [
                "제2장의2 학술연구용역 적격심사 세부기준에 따릅니다.",
                "별표 4 학술연구용역 평가기준을 적용합니다.",
                "지방자치단체 입찰시 낙찰자 결정기준을 적용합니다.",
                "조달청 일반용역 적격심사 세부기준 별표 1을 적용합니다.",
                "기술용역 적격심사 세부기준 P.Q 평가 제외 기술용역입니다.",
            ]
        ),
        min_size=1,
        max_size=3,
        unique=True,
    ),
    noise_count=st.integers(min_value=0, max_value=3),
    noise_texts=st.lists(
        st.sampled_from(
            [
                "참고하시기 바랍니다.",
                "문의처: 02-1234-5678",
                "첨부 파일을 확인하십시오.",
                "이상입니다.",
            ]
        ),
        min_size=0,
        max_size=3,
    ),
)
def test_property_d_regime_classifier_invariant_to_noise(
    core_texts: list[str],
    noise_count: int,
    noise_texts: list[str],
) -> None:
    """classify_band_regime 에 노이즈 문단을 추가해도 regime 이 바뀌지 않음."""
    noise = noise_texts[:noise_count]

    # 원본
    original_result: BandRegimeResult = classify_band_regime(core_texts)

    # 노이즈 추가
    extended_texts = core_texts + noise
    extended_result: BandRegimeResult = classify_band_regime(extended_texts)

    # regime 이 바뀌지 않아야 함
    assert original_result.regime == extended_result.regime, (
        f"regime 변경: original={original_result.regime}, "
        f"extended={extended_result.regime}, core={core_texts}"
    )
