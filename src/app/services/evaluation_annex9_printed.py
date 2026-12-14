"""
src/app/services/evaluation_annex9_printed.py

조달청 일반용역 적격심사 세부기준 별표 9(수요기관 지정형 평가) 공고의 인쇄값 해석.

별표 9 는 수요기관이 배점을 지정하는 표라 규칙 레지스트리의 가격 구간 값(낙찰하한율·
통과점수·입찰가격 배점한도·평점계수·기준비율)이 공고마다 달라질 수 있습니다. 그래서 이
모듈은 재분류 판정 행(`notice_method_reclassifications`)에 이미 저장된 `quote`(근거 원문
인용)와 `pass_score`(통과점수) 열에서 공고 원문에 인쇄된 값을 읽어 계산 입력으로 돌려주고,
인쇄값이 없으면 규칙 레지스트리 기본값을 쓰되 그 사실을 계산 근거 문장으로 남깁니다.

새 열·새 테이블을 만들지 않습니다(G1). 이 모듈은 순수 함수만 담으며 DB·HTTP·파일 I/O 에
의존하지 않습니다. 별표 9 키가 아닌 규칙은 `resolve_annex9_values` 가 None 을 돌려주어
기존 계산 경로가 그대로 유지됩니다.

근거:
 - docs/analysis/core4_annex9_printed_20261214.md
 - docs/analysis/core4_k7_20261214.md 3.4절(국방전직교육원 R26BK01891031_000 인쇄값)
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from decimal import Decimal

from src.app.services.evaluation_scoring import format_decimal_plain

# 별표 9 는 개정 후(제2026-260호·제2026-390호) 벌에서 고시금액 미만·이상 두 행으로 나뉩니다.
# 개정 전 벌에는 별표 9 행이 없으므로 접미 둘만 봅니다.
ANNEX9_RULE_KEY_SUFFIXES = ("_ATTACH_19", "_ATTACH_20")

ANNEX9_AXIS_LWLT_RATE = "낙찰하한율"
ANNEX9_AXIS_PASS_THRESHOLD = "통과점수"  # noqa: S105  # nosec B105 - 배점표 항목의 한국어 표기
ANNEX9_AXIS_MAX_PRICE_SCORE = "입찰가격 배점한도"
ANNEX9_AXIS_MULTIPLIER = "평점계수"
ANNEX9_AXIS_BASE_RATE = "기준비율"

# 값의 출처. 인쇄값이 가장 강한 근거이고, 그다음이 공고 API 하한율(sucsfbidLwltRate),
# 마지막이 규칙 레지스트리 기본값입니다.
ANNEX9_SOURCE_PRINTED = "ANNOUNCEMENT_PRINTED"
ANNEX9_SOURCE_ANNOUNCEMENT = "ANNOUNCEMENT"
ANNEX9_SOURCE_REGISTRY = "REGISTRY_DEFAULT"
ANNEX9_SOURCE_UNRESOLVED = "UNRESOLVED"

# 인쇄값 문장은 표지 바로 뒤에 값이 붙는 형태만 읽습니다. "낙찰하한율 이상 82.495%" 처럼
# 표지와 값 사이에 다른 말이 끼면 읽지 않고 기본값 경로로 넘겨 오독을 막습니다.
_LWLT_RATE_PATTERN = re.compile(r"낙찰하한율\s*[은는이가]?\s*[(]?\s*(\d{1,3}(?:\.\d{1,4})?)\s*%")
_PASS_THRESHOLD_PATTERN = re.compile(
    r"(?:종합평점|통과점수)\s*[은는이가]?\s*[(]?\s*(\d{1,3}(?:\.\d{1,2})?)\s*점"
)
_PRICE_SCORE_LIMIT_PATTERN = re.compile(
    r"입찰가격\s*배점한도\s*[은는이가]?\s*[(]?\s*(\d{1,3}(?:\.\d{1,2})?)\s*점"
)
_MULTIPLIER_PATTERN = re.compile(r"평점계수\s*[은는이가]?\s*[(]?\s*(\d{1,2}(?:\.\d{1,3})?)")
_BASE_RATE_PATTERN = re.compile(r"기준비율\s*[은는이가]?\s*[(]?\s*(\d{1,3}(?:\.\d{1,3})?)\s*%")


@dataclass(frozen=True)
class PrintedAxes:
    """공고 원문 인쇄 문장에서 읽은 별표 9 가격 구간 값입니다. 읽지 못한 축은 None."""

    lwlt_rate: Decimal | None = None
    pass_threshold: Decimal | None = None
    max_price_score: Decimal | None = None
    multiplier: Decimal | None = None
    base_rate: Decimal | None = None


@dataclass(frozen=True)
class Annex9Values:
    """별표 9 공고 하나의 계산 입력 확정 결과와 그 근거입니다.

    `basis` 는 응답 근거(경고 문구)로 그대로 실리는 한국어 문장이며, 어떤 축이 인쇄값·
    공고 API 값·레지스트리 기본값 가운데 무엇으로 정해졌는지 밝힙니다.
    """

    rule_key: str
    lwlt_rate: Decimal | None
    pass_threshold: Decimal | None
    max_price_score: Decimal | None
    multiplier: Decimal | None
    base_rate: Decimal | None
    printed_axes: tuple[str, ...] = ()
    announcement_axes: tuple[str, ...] = ()
    registry_axes: tuple[str, ...] = ()
    unresolved_axes: tuple[str, ...] = ()
    basis: tuple[str, ...] = field(default_factory=tuple)

    @property
    def has_printed(self) -> bool:
        """인쇄값으로 정한 축이 하나라도 있는지 여부입니다."""
        return bool(self.printed_axes)


def is_annex9_rule_key(rule_key: str | None) -> bool:
    """규칙 키가 별표 9(수요기관 지정형, 고시금액 미만·이상) 행인지 봅니다."""
    key = (rule_key or "").strip()
    return bool(key) and key.endswith(ANNEX9_RULE_KEY_SUFFIXES)


def _bounded_decimal(
    match: re.Match[str] | None, *, minimum: Decimal, maximum: Decimal
) -> Decimal | None:
    """정규식 결과를 범위 안의 Decimal 로 바꿉니다. 범위를 벗어나면 None 입니다."""
    if match is None:
        return None
    try:
        value = Decimal(match.group(1))
    except (ArithmeticError, TypeError, ValueError):
        return None
    if value < minimum or value >= maximum:
        return None
    return value


def parse_printed_axes(text: str | None) -> PrintedAxes:
    """인쇄 문장에서 별표 9 가격 구간 값을 읽습니다. 읽지 못한 축은 None 입니다.

    표지(낙찰하한율·종합평점·입찰가격 배점한도·평점계수·기준비율)에 값이 바로 붙은 형태만
    읽으므로, 예정가격 비율이나 부가세율처럼 다른 숫자를 잘못 집지 않습니다.
    """
    if not text:
        return PrintedAxes()
    return PrintedAxes(
        lwlt_rate=_bounded_decimal(
            _LWLT_RATE_PATTERN.search(text),
            minimum=Decimal("0"),
            maximum=Decimal("100"),
        ),
        pass_threshold=_bounded_decimal(
            _PASS_THRESHOLD_PATTERN.search(text),
            minimum=Decimal("0"),
            maximum=Decimal("100"),
        ),
        max_price_score=_bounded_decimal(
            _PRICE_SCORE_LIMIT_PATTERN.search(text),
            minimum=Decimal("0"),
            maximum=Decimal("100"),
        ),
        multiplier=_bounded_decimal(
            _MULTIPLIER_PATTERN.search(text),
            minimum=Decimal("0.001"),
            maximum=Decimal("100"),
        ),
        base_rate=_bounded_decimal(
            _BASE_RATE_PATTERN.search(text),
            minimum=Decimal("0"),
            maximum=Decimal("100"),
        ),
    )


def _join_axes(parts: Sequence[str]) -> str:
    return ", ".join(parts)


def _printed_parts(values: Annex9Values) -> list[str]:
    """인쇄값으로 정한 축을 '축 이름 값' 문구로 만듭니다."""
    parts: list[str] = []
    if values.lwlt_rate is not None and ANNEX9_AXIS_LWLT_RATE in values.printed_axes:
        parts.append(f"{ANNEX9_AXIS_LWLT_RATE} {format_decimal_plain(values.lwlt_rate)}%")
    if values.pass_threshold is not None and ANNEX9_AXIS_PASS_THRESHOLD in values.printed_axes:
        parts.append(
            f"{ANNEX9_AXIS_PASS_THRESHOLD} {format_decimal_plain(values.pass_threshold)}점"
        )
    if values.max_price_score is not None and ANNEX9_AXIS_MAX_PRICE_SCORE in values.printed_axes:
        parts.append(
            f"{ANNEX9_AXIS_MAX_PRICE_SCORE} {format_decimal_plain(values.max_price_score)}점"
        )
    if values.multiplier is not None and ANNEX9_AXIS_MULTIPLIER in values.printed_axes:
        parts.append(f"{ANNEX9_AXIS_MULTIPLIER} {format_decimal_plain(values.multiplier)}")
    if values.base_rate is not None and ANNEX9_AXIS_BASE_RATE in values.printed_axes:
        parts.append(
            f"{ANNEX9_AXIS_BASE_RATE} {format_decimal_plain(values.base_rate * Decimal('100'))}%"
        )
    return parts


def _basis_sentences(values: Annex9Values) -> tuple[str, ...]:
    """계산 근거 문장을 만듭니다. 축마다 어떤 출처를 썼는지 밝힙니다."""
    sentences: list[str] = []
    printed_parts = _printed_parts(values)
    if printed_parts:
        sentences.append(
            f"별표 9(수요기관 지정형) 공고 원문 인쇄값을 적용했습니다: {_join_axes(printed_parts)}."
        )
    fallback_parts: list[str] = []
    if values.lwlt_rate is not None and ANNEX9_AXIS_LWLT_RATE in values.announcement_axes:
        sentences.append(
            "별표 9(수요기관 지정형) 원문 인쇄 낙찰하한율이 없어 공고 API 낙찰하한율"
            f"({format_decimal_plain(values.lwlt_rate)}%)을 적용했습니다."
        )
    if values.lwlt_rate is not None and ANNEX9_AXIS_LWLT_RATE in values.registry_axes:
        fallback_parts.append(f"{ANNEX9_AXIS_LWLT_RATE} {format_decimal_plain(values.lwlt_rate)}%")
    if values.pass_threshold is not None and ANNEX9_AXIS_PASS_THRESHOLD in values.registry_axes:
        fallback_parts.append(
            f"{ANNEX9_AXIS_PASS_THRESHOLD} {format_decimal_plain(values.pass_threshold)}점"
        )
    if fallback_parts:
        sentences.append(
            "별표 9(수요기관 지정형) 원문 인쇄값이 없어 규칙 레지스트리 기본값을 적용했습니다: "
            f"{_join_axes(fallback_parts)}."
        )
    if values.unresolved_axes:
        sentences.append(
            "별표 9(수요기관 지정형)는 수요기관이 배점을 정하는 표라 "
            f"{_join_axes(values.unresolved_axes)} 값이 원문 인쇄값·레지스트리에 없습니다. "
            "공고 배점표 값을 입력해야 계산합니다."
        )
    return tuple(sentences)


def resolve_annex9_values(
    rule_key: str | None,
    *,
    quote: str | None = None,
    printed_pass_score: Decimal | None = None,
    announcement_lwlt_rate: Decimal | None = None,
    registry_lwlt_rate: Decimal | None = None,
    registry_pass_threshold: Decimal | None = None,
    registry_max_price_score: Decimal | None = None,
    registry_multiplier: Decimal | None = None,
    registry_base_rate: Decimal | None = None,
) -> Annex9Values | None:
    """별표 9 공고의 계산 입력을 인쇄값·공고 API 값·레지스트리 기본값 순으로 확정합니다.

    규칙 키가 별표 9 행이 아니면 None 을 돌려주어 호출부의 기존 계산 경로를 바꾸지
    않습니다. 인쇄값은 재분류 판정 행의 근거 인용(`quote`)과 통과점수(`pass_score`)에서
    읽습니다. 인쇄값이 없는 축은 공고 API 하한율과 레지스트리 선언값으로 채우고, 그 사실을
    `basis` 문장에 남깁니다. 어느 출처에도 없는 축은 `unresolved_axes` 에 남깁니다.
    """
    if not is_annex9_rule_key(rule_key):
        return None
    assert rule_key is not None
    printed = parse_printed_axes(quote)
    printed_threshold = printed.pass_threshold
    if (
        printed_threshold is None
        and printed_pass_score is not None
        and Decimal("0") < printed_pass_score <= Decimal("100")
    ):
        # 재분류 판정 행의 통과점수 열은 판정기가 원문 문장에서 읽어 저장한 값입니다.
        printed_threshold = printed_pass_score

    if printed.lwlt_rate is not None:
        lwlt_rate, lwlt_source = printed.lwlt_rate, ANNEX9_SOURCE_PRINTED
    elif announcement_lwlt_rate is not None and announcement_lwlt_rate > Decimal("0"):
        lwlt_rate, lwlt_source = announcement_lwlt_rate, ANNEX9_SOURCE_ANNOUNCEMENT
    elif registry_lwlt_rate is not None:
        lwlt_rate, lwlt_source = registry_lwlt_rate, ANNEX9_SOURCE_REGISTRY
    else:
        lwlt_rate, lwlt_source = None, ANNEX9_SOURCE_UNRESOLVED

    if printed_threshold is not None:
        pass_threshold, pass_threshold_source = printed_threshold, ANNEX9_SOURCE_PRINTED
    elif registry_pass_threshold is not None:
        pass_threshold, pass_threshold_source = (
            registry_pass_threshold,
            ANNEX9_SOURCE_REGISTRY,
        )
    else:
        pass_threshold, pass_threshold_source = None, ANNEX9_SOURCE_UNRESOLVED

    if printed.max_price_score is not None:
        max_price_score, max_price_score_source = (
            printed.max_price_score,
            ANNEX9_SOURCE_PRINTED,
        )
    elif registry_max_price_score is not None:
        max_price_score, max_price_score_source = (
            registry_max_price_score,
            ANNEX9_SOURCE_REGISTRY,
        )
    else:
        max_price_score, max_price_score_source = None, ANNEX9_SOURCE_UNRESOLVED

    if printed.multiplier is not None:
        multiplier, multiplier_source = printed.multiplier, ANNEX9_SOURCE_PRINTED
    elif registry_multiplier is not None:
        multiplier, multiplier_source = registry_multiplier, ANNEX9_SOURCE_REGISTRY
    else:
        multiplier, multiplier_source = None, ANNEX9_SOURCE_UNRESOLVED

    if printed.base_rate is not None:
        base_rate, base_rate_source = (
            printed.base_rate / Decimal("100"),
            ANNEX9_SOURCE_PRINTED,
        )
    elif registry_base_rate is not None:
        base_rate, base_rate_source = registry_base_rate, ANNEX9_SOURCE_REGISTRY
    else:
        base_rate, base_rate_source = None, ANNEX9_SOURCE_UNRESOLVED

    axis_sources = (
        (ANNEX9_AXIS_LWLT_RATE, lwlt_source),
        (ANNEX9_AXIS_PASS_THRESHOLD, pass_threshold_source),
        (ANNEX9_AXIS_MAX_PRICE_SCORE, max_price_score_source),
        (ANNEX9_AXIS_MULTIPLIER, multiplier_source),
        (ANNEX9_AXIS_BASE_RATE, base_rate_source),
    )

    def axes_for(source: str) -> tuple[str, ...]:
        return tuple(label for label, axis_source in axis_sources if axis_source == source)

    values = Annex9Values(
        rule_key=rule_key,
        lwlt_rate=lwlt_rate,
        pass_threshold=pass_threshold,
        max_price_score=max_price_score,
        multiplier=multiplier,
        base_rate=base_rate,
        printed_axes=axes_for(ANNEX9_SOURCE_PRINTED),
        announcement_axes=axes_for(ANNEX9_SOURCE_ANNOUNCEMENT),
        registry_axes=axes_for(ANNEX9_SOURCE_REGISTRY),
        unresolved_axes=axes_for(ANNEX9_SOURCE_UNRESOLVED),
    )
    return replace(values, basis=_basis_sentences(values))
