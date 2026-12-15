"""가격 평점이 없는 최저가 적격형 기관 기준의 비가격 심사 계산.

한국해운조합 적격심사 기준표(안)처럼 입찰가격 항목·산식·낙찰하한율이 원문에 없고
"예정가격 이하 최저가격 입찰자 순"으로 심사하는 기준표를 계산합니다. 가격 평점을
만들지 않고, 비가격 항목(이행실적·경영상태)만 원문 행 순서대로 채점해 통과 여부를
정합니다. 투찰률 역산은 이 규칙에 적용하지 않습니다.

정본:
 - .orca/capsules/task_848a8aae0e1c/capsule.yaml
 - docs/analysis/core4_kss_rule_20261214.md
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal

from src.app.services.evaluation_rules_core import EvaluationRule, NonPriceItem

# 원문이 인쇄한 신용평가등급 순서(높은 등급부터)입니다. 기준표 행은 "A- 이상",
# "BBB+ ~ BBB-", "CCC+ 이하"처럼 이 순서의 구간으로 인쇄됩니다.
CREDIT_GRADE_ORDER: tuple[str, ...] = (
    "AAA",
    "AA+",
    "AA",
    "AA-",
    "A+",
    "A",
    "A-",
    "BBB+",
    "BBB",
    "BBB-",
    "BB+",
    "BB",
    "BB-",
    "B+",
    "B",
    "B-",
    "CCC+",
    "CCC",
    "CCC-",
    "CC",
    "C",
    "D",
)

PERFORMANCE_ITEM = "이행실적"
MANAGEMENT_ITEM = "경영상태"

# 계산 결과 문장에 항상 남기는 낙찰 방식 표기입니다.
NO_PRICE_SCORE_NOTICE = "가격 평점 없음, 예정가격 이하 최저가, 비가격 85점 통과"


class MinPriceQualificationError(ValueError):
    """기준표 행으로 채점할 수 없는 입력입니다(등급 표기 오류 등)."""


@dataclass(frozen=True)
class NonPriceScore:
    """비가격 항목 하나의 채점 결과입니다."""

    item: str
    score: Decimal
    max_score: Decimal
    tier: str | None = None


@dataclass(frozen=True)
class MinPriceQualificationResult:
    """가격 평점 없는 적격심사 판정 결과입니다."""

    price_score_absent: bool
    award_basis: str
    items: tuple[NonPriceScore, ...]
    non_price_total: Decimal
    pass_threshold: Decimal
    disqualifications: tuple[str, ...]
    passed: bool
    summary: str


def is_min_price_qualification(rule: EvaluationRule | None) -> bool:
    """규칙이 가격 평점 없는 최저가 적격형인지 봅니다."""
    return bool(rule is not None and rule.price_score_absent)


def normalize_credit_grade(value: str | None) -> str | None:
    """신용평가등급 표기를 대조 가능한 형태로 정규화합니다(공백·기호 제거, 대문자)."""
    if value is None:
        return None
    text = value.strip().upper().replace(" ", "")
    if not text:
        return None
    return text


def credit_grade_rank(value: str | None) -> int | None:
    """등급 표기의 순위(0 이 가장 높음)를 돌려줍니다. 모르는 표기는 None 입니다."""
    normalized = normalize_credit_grade(value)
    if normalized is None:
        return None
    for index, grade in enumerate(CREDIT_GRADE_ORDER):
        if normalized == grade or normalized.startswith(grade):
            return index
    return None


def performance_ratio_score(item: NonPriceItem, ratio: Decimal | None) -> NonPriceScore:
    """이행실적 배수(실적 합계 ÷ 예정가격)를 원문 행에 맞춰 채점합니다."""
    if ratio is None:
        raise MinPriceQualificationError("이행실적 배수를 계산할 실적 합계·예정가격이 없습니다.")
    for tier in item.tiers:
        if tier.lower_ratio is not None and ratio < tier.lower_ratio:
            continue
        if tier.upper_ratio is not None and ratio >= tier.upper_ratio:
            continue
        return NonPriceScore(
            item=item.item, score=tier.score, max_score=item.max_score, tier=tier.label
        )
    raise MinPriceQualificationError(f"이행실적 배수({ratio})에 해당하는 기준표 행이 없습니다.")


def credit_grade_score(item: NonPriceItem, grade: str | None) -> NonPriceScore:
    """신용평가등급을 원문 행에 맞춰 채점합니다."""
    rank = credit_grade_rank(grade)
    if rank is None:
        raise MinPriceQualificationError(
            f"신용평가등급 표기를 읽지 못했습니다: {grade!r}. "
            "기준표 등급(A-·BBB+ ~ BBB- 등)으로 입력해야 합니다."
        )
    for tier in item.tiers:
        floor_rank = credit_grade_rank(tier.grade_floor)
        ceiling_rank = credit_grade_rank(tier.grade_ceiling)
        if floor_rank is not None and rank > floor_rank:
            continue
        if ceiling_rank is not None and rank < ceiling_rank:
            continue
        return NonPriceScore(
            item=item.item, score=tier.score, max_score=item.max_score, tier=tier.label
        )
    raise MinPriceQualificationError(
        f"신용평가등급({grade})에 해당하는 기준표 행이 없습니다. "
        "기준표는 CCC+ 이하까지만 인쇄합니다."
    )


def evaluate_min_price_qualification(
    rule: EvaluationRule,
    *,
    performance_total: Decimal | None = None,
    estimated_price: Decimal | None = None,
    credit_grade: str | None = None,
    item_scores: Mapping[str, Decimal] | None = None,
    disqualifications: Mapping[str, bool] | None = None,
) -> MinPriceQualificationResult:
    """가격 평점 없이 비가격 항목만 채점해 85점 통과 여부를 판정합니다.

    item_scores 로 항목 평점을 직접 줄 수 있고(원문 행을 이미 골랐거나 심사표 값을 그대로
    받은 경우), 주지 않으면 performance_total·estimated_price 로 이행실적 배수를,
    credit_grade 로 경영상태 등급을 원문 행에 맞춰 채점합니다. 신인도 적/부 항목이 하나라도
    부적격이면 종합평점과 무관하게 탈락입니다.
    """
    if not rule.price_score_absent:
        raise MinPriceQualificationError("가격 평점이 있는 규칙에는 이 계산을 적용하지 않습니다.")
    if not rule.non_price_items:
        raise MinPriceQualificationError("규칙에 비가격 배점표가 없습니다.")

    ratio: Decimal | None = None
    if performance_total is not None and estimated_price is not None and estimated_price > 0:
        ratio = performance_total / estimated_price

    scores: list[NonPriceScore] = []
    for item in rule.non_price_items:
        supplied = None if item_scores is None else item_scores.get(item.item)
        if supplied is not None:
            scores.append(
                NonPriceScore(
                    item=item.item, score=Decimal(str(supplied)), max_score=item.max_score
                )
            )
            continue
        if item.item == PERFORMANCE_ITEM:
            scores.append(performance_ratio_score(item, ratio))
            continue
        if item.item == MANAGEMENT_ITEM:
            scores.append(credit_grade_score(item, credit_grade))
            continue
        raise MinPriceQualificationError(f"채점 방식을 정하지 못한 비가격 항목입니다: {item.item}")

    total = sum((score.score for score in scores), Decimal("0"))
    failed = tuple(name for name, disqualified in (disqualifications or {}).items() if disqualified)
    passed = not failed and total >= (rule.pass_threshold or Decimal("0"))
    return MinPriceQualificationResult(
        price_score_absent=True,
        award_basis=rule.award_basis or "예정가격 이하 최저가격 입찰자 순 적격심사",
        items=tuple(scores),
        non_price_total=total,
        pass_threshold=rule.pass_threshold or Decimal("0"),
        disqualifications=failed,
        passed=passed,
        summary=_summary(rule, total, failed, passed),
    )


def _plain(value: Decimal) -> str:
    return format(value.normalize(), "f")


def _summary(
    rule: EvaluationRule,
    total: Decimal,
    failed: tuple[str, ...],
    passed: bool,
) -> str:
    items = " + ".join(f"{item.item} {_plain(item.max_score)}" for item in rule.non_price_items)
    max_total = sum((item.max_score for item in rule.non_price_items), Decimal("0"))
    head = (
        f"{NO_PRICE_SCORE_NOTICE}: "
        f"{rule.award_basis or '예정가격 이하 최저가격 입찰자 순 적격심사'}, "
        f"비가격 {items} = {_plain(max_total)}"
    )
    if failed:
        return f"{head}. 신인도 부적격({', '.join(failed)})으로 탈락합니다."
    verdict = "통과" if passed else "탈락"
    return (
        f"{head}. 비가격 {_plain(total)}점 / 통과점수 "
        f"{_plain(rule.pass_threshold or Decimal('0'))}점 으로 {verdict}입니다."
    )


def min_price_qualification_rule(
    rules: Sequence[EvaluationRule], rule_key: str | None
) -> EvaluationRule | None:
    """규칙 키가 가리키는 가격 평점 없는 기관 규칙을 찾습니다."""
    if not rule_key:
        return None
    for rule in rules:
        if rule.rule_id == rule_key and rule.price_score_absent:
            return rule
    return None


def _score_span(item: NonPriceItem) -> str:
    """항목 배점 행의 최고·최저 점수를 원문 행 표기와 함께 씁니다."""
    if not item.tiers:
        return f"{item.item} {_plain(item.max_score)}점 만점"
    top = max(item.tiers, key=lambda tier: tier.score)
    bottom = min(item.tiers, key=lambda tier: tier.score)
    return (
        f"{item.item} {_plain(item.max_score)}점 만점"
        f"({top.label} {_plain(top.score)}점 ~ {bottom.label} {_plain(bottom.score)}점)"
    )


def min_price_qualification_lines(
    rule: EvaluationRule, lwlt_rate: Decimal | None = None
) -> tuple[str, ...]:
    """화면·API 차단 사유를 항목별 한 줄씩 담아 돌려줍니다.

    문장 안의 항목 이름·배점·구간·통과점수는 모두 규칙 값에서 만들고 하드코딩하지
    않습니다. 하한율 줄만 공고 공개 여부에 따라 달라지고 앞 6줄은 같습니다.
    """
    items = " + ".join(f"{item.item} {_plain(item.max_score)}" for item in rule.non_price_items)
    max_total = _plain(sum((item.max_score for item in rule.non_price_items), Decimal("0")))
    threshold = _plain(rule.pass_threshold or Decimal("0"))
    lines = [
        f"이 공고는 {rule.table_name} 방식입니다.",
        f"판정 요약: {NO_PRICE_SCORE_NOTICE}.",
        "총액입찰로 예정가격 이하 최저가격 입찰자 순으로 적격심사를 실시해, "
        f"신인도 부적격 사유가 없고 종합평점 {threshold}점 이상이면 낙찰자로 결정합니다.",
        f"비가격 배점표는 {items}이고, 합계 {max_total}점입니다. 입찰가격 평점은 없습니다.",
        "항목별 점수 범위는 "
        + ", ".join(_score_span(item) for item in rule.non_price_items)
        + "입니다.",
    ]
    if rule.disqualification_items:
        lines.append(
            "신인도는 점수 없이 적/부로만 보고 다음 중 하나라도 해당하면 탈락합니다: "
            + ", ".join(rule.disqualification_items)
            + "."
        )
    if lwlt_rate is not None:
        lines.append(
            "입찰가격 평점과 산식이 기준표에 없어 투찰률 추천 계산은 하지 않습니다. "
            f"공고에 공개된 낙찰하한율 {_plain(lwlt_rate)}%는 참고로만 표시하고 투찰가 계산에는 "
            "쓰지 않습니다. 직접노무비와 법정 보험료는 감액할 수 없어 계약금액에 그대로 "
            "반영됩니다."
        )
    else:
        lines.append(
            "입찰가격 평점과 산식이 기준표에 없어 투찰률 추천 계산은 하지 않습니다. "
            "낙찰하한율은 공고에 공개되지 않아 표시하지 않습니다. 직접노무비와 법정 보험료는 "
            "감액할 수 없어 계약금액에 그대로 반영됩니다."
        )
    return tuple(lines)


def min_price_qualification_message(rule: EvaluationRule, lwlt_rate: Decimal | None = None) -> str:
    """화면·API 차단 사유에 쓸 원문 판정 방식을 항목별 줄로 만듭니다."""
    return "\n".join(min_price_qualification_lines(rule, lwlt_rate))


def min_price_qualification_tier_total(item: NonPriceItem) -> Decimal:
    """항목의 모든 행 평점 합(원문 배점과 대조할 때 씁니다)."""
    return sum((tier.score for tier in item.tiers), Decimal("0"))


# 화면·API 근거 표기에 쓰는 짧은 원문 위치입니다(정본은 규칙 source 필드).
MIN_PRICE_SOURCE_HINT = (
    "근거: 나라장터 공고 R26BK01890920_000·R26BK01891364_000 첨부 "
    "'적격심사 기준표(안)' 쪽 13(이행실적·경영상태·신인도, 합계 100, 85점)과 "
    "공고문 '11. 낙찰자 결정'(총액입찰, 예정가격 이하 최저가격 입찰자 순)"
)
