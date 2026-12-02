"""공고 첨부 텍스트에서 정량평가(적격심사) 배점 기준 안내 문구를 판정합니다.

추출 텍스트 문단을 받아 "어떤 기준으로 정량평가·적격심사 배점을 하는가" 를
결정론적으로 판정합니다. DB·네트워크·파일 I/O·시스템 시각에 접근하지 않는 순수
함수 계층이며, 판정 규칙은 코드가 아니라 아래 패턴 표(STANDARD_RULES,
PATTERN_RULES)에 두어 조사 결과로 보강할 수 있게 했습니다.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Protocol

RULE_VERSION = "r1-20261203"

VERDICT_QUALIFICATION = "qualification"
VERDICT_NOT_QUALIFICATION = "not_qualification"
VERDICT_UNDETERMINED = "undetermined"

KIND_STANDARD = "standard"
KIND_POSITIVE = "positive"
KIND_NEGOTIATION = "negotiation"
KIND_PRICE_ONLY = "price_only"
KIND_BOILERPLATE = "boilerplate"

REASON_STANDARD_CITATION = "standard_citation"
REASON_QUANTITATIVE_SCORING = "quantitative_scoring"
REASON_QUALIFICATION_DECISION = "qualification_decision"
REASON_THRESHOLD_SCORE = "pass_threshold"
REASON_NEGOTIATION = "negotiation"
REASON_PRICE_ONLY = "price_only"
REASON_BOILERPLATE = "boilerplate"
REASON_CONFLICT = "conflict"
REASON_VAGUE = "vague_mention"
REASON_NO_SIGNAL = "no_signal"


@dataclass(frozen=True)
class TextSegment:
    """인용 단위 하나. file_name 은 첨부 파일명, location 은 쪽·문단 표기입니다."""

    file_name: str
    location: str
    text: str


@dataclass(frozen=True)
class ReclassVerdict:
    """판정 결과. verdict 는 qualification·not_qualification·undetermined 입니다."""

    verdict: str
    reason: str
    standard_name: str | None = None
    standard_issuer: str | None = None
    standard_ref: str | None = None
    rule_key: str | None = None
    pass_score: Decimal | None = None
    quote: str | None = None
    file_name: str | None = None
    location: str | None = None
    rule_version: str = RULE_VERSION


@dataclass(frozen=True)
class StandardRule:
    """정량평가 기준 이름 하나. rule_key 는 규칙 레지스트리의 rule_id 입니다."""

    key: str
    name: str
    issuer: str | None
    rule_key: str | None
    registry_source: str | None
    priority: int
    pattern: str


@dataclass(frozen=True)
class PatternRule:
    """양성·음성 신호 패턴 하나. pattern 은 공백을 제거한 압축 텍스트에 적용합니다."""

    rule_id: str
    kind: str
    pattern: str
    reason: str
    weight: int = 50


# 기준 이름 패턴 표. 조사 결과로 기준이 늘면 이 표에 한 줄을 더합니다.
# rule_key 는 evaluation_rules.py 가 정의한 rule_id 이며, 대응 규칙이 없는 기관
# 자체 기준은 None 으로 둡니다.
STANDARD_RULES: tuple[StandardRule, ...] = (
    StandardRule(
        key="g2b_general_service",
        name="조달청 일반용역 적격심사 세부기준",
        issuer="조달청",
        rule_key="SERVC_QUAL_POST_20260526_ATTACH_01",
        registry_source="조달청 공고 제2026-260호",
        priority=10,
        pattern=(
            r"조달청(?:일반)?용역적격심사세부기준"
            r"|조달청적격심사세부기준"
            r"|조달청공고제2026-260호"
            r"|조달청공고제2026-390호"
        ),
    ),
    StandardRule(
        key="mois_local_decision",
        name="행정안전부 지방자치단체 입찰시 낙찰자 결정기준",
        issuer="행정안전부",
        rule_key="SERVC_LOCAL_MOIS_TECH_20250701_1E_2E",
        registry_source="행정안전부 예규 제325호",
        priority=20,
        pattern=(
            r"지방자치단체입찰시낙찰자결정기준"
            r"|지방자치단체입찰및계약집행기준"
            r"|행정안전부예규"
        ),
    ),
    StandardRule(
        key="institution_qualification",
        name="기관 적격심사 세부기준",
        issuer=None,
        rule_key=None,
        registry_source=None,
        priority=60,
        pattern=r"적격심사세부기준",
    ),
    StandardRule(
        key="generic_qualification",
        name="적격심사 세부기준",
        issuer=None,
        rule_key=None,
        registry_source=None,
        priority=90,
        pattern=r"적격심사기준",
    ),
)

# 판정 신호 패턴 표. kind 는 standard 제외 신호 분류입니다.
PATTERN_RULES: tuple[PatternRule, ...] = (
    PatternRule(
        rule_id="positive_quantitative_scoring",
        kind=KIND_POSITIVE,
        pattern=r"정량평가(?:배점|표|항목|기준)|정량평가[^.]{0,30}?배점",
        reason=REASON_QUANTITATIVE_SCORING,
        weight=70,
    ),
    PatternRule(
        rule_id="positive_qualification_decision",
        kind=KIND_POSITIVE,
        pattern=(
            r"적격심사[^.]{0,20}?낙찰자(?:를)?결정"
            r"|낙찰자(?:를)?결정[^.]{0,20}?적격심사"
        ),
        reason=REASON_QUALIFICATION_DECISION,
        weight=75,
    ),
    PatternRule(
        rule_id="positive_pass_threshold",
        kind=KIND_POSITIVE,
        pattern=r"(?:적격심사)?통과점수[^.]{0,10}?\d+(?:\.\d+)?점이상",
        reason=REASON_THRESHOLD_SCORE,
        weight=76,
    ),
    PatternRule(
        rule_id="positive_composite_score",
        kind=KIND_POSITIVE,
        pattern=(
            r"적격심사[^.]{0,15}?종합평점"
            r"|종합평점[^.]{0,15}?(?:적격심사|낙찰자)"
        ),
        reason=REASON_QUALIFICATION_DECISION,
        weight=74,
    ),
    PatternRule(
        rule_id="positive_qualification_evaluation",
        kind=KIND_POSITIVE,
        pattern=r"적격심사[^.]{0,20}?(?:평가하여|평가해|평가한다|평가한)",
        reason=REASON_QUALIFICATION_DECISION,
        weight=60,
    ),
    PatternRule(
        rule_id="negative_negotiation",
        kind=KIND_NEGOTIATION,
        pattern=r"협상에의한계약",
        reason=REASON_NEGOTIATION,
        weight=60,
    ),
    PatternRule(
        rule_id="negative_price_only",
        kind=KIND_PRICE_ONLY,
        pattern=(
            r"최저가격(?:으로)?낙찰"
            r"|최저가낙찰"
            r"|최저입찰가격"
            r"|최저가(?:격)?(?:입찰자|낙찰)"
            r"|추첨(?:에의|으로|방식)"
            r"|수의견적"
        ),
        reason=REASON_PRICE_ONLY,
        weight=60,
    ),
    PatternRule(
        rule_id="negative_boilerplate_ineligible",
        kind=KIND_BOILERPLATE,
        pattern=(
            r"적격심사결과부적격"
            r"|부적격판정"
            r"|적격심사탈락"
            r"|적격심사미통과"
            r"|적격심사[^.]{0,20}?(?:제외|면제)"
            r"|입찰참가자격[^.]{0,20}?적격심사"
        ),
        reason=REASON_BOILERPLATE,
    ),
    PatternRule(
        rule_id="negative_boilerplate_documents",
        kind=KIND_BOILERPLATE,
        pattern=(
            r"적격심사(?:에필요한|에관한|관련)?서류"
            r"|적격심사[^.]{0,30}?(?:서류제출|제출기한)"
        ),
        reason=REASON_BOILERPLATE,
    ),
    PatternRule(
        rule_id="negative_boilerplate_contract",
        kind=KIND_BOILERPLATE,
        pattern=(
            r"계약일반조건[^.]{0,40}?적격심사"
            r"|적격심사[^.]{0,40}?계약일반조건"
            r"|적격심사[^.]{0,30}?(?:이의제기|이의신청)"
        ),
        reason=REASON_BOILERPLATE,
    ),
)

# 기준 인용 뒤에 와야 하는 결정 방법 어구입니다. 이 어구 없이 기준 이름만 나오면
# 양성 근거로 세지 않습니다.
_CITATION_VERB = re.compile(r"평가|적용|배점|종합평점|낙찰자결정|통과점수|평점")
_CITATION_VERB_WINDOW = 40

_PASS_SCORE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"통과점수[^0-9]{0,10}(\d{1,3}(?:\.\d+)?)\s*점"),
    re.compile(r"(\d{1,3}(?:\.\d+)?)\s*점\s*이상"),
    re.compile(r"종합평점[^0-9]{0,10}(\d{1,3}(?:\.\d+)?)"),
)
_TABLE_REF = re.compile(r"별표\s*(\d+(?:\s*의\s*\d+)?)")
_ARTICLE_REF = re.compile(r"제\s*(\d+)\s*조")
_SENTENCE_MARKS = frozenset(".!?。")
_INVISIBLE_CHARS = frozenset("\u200b\u200c\u200d\ufeff\u00ad")

_NOTICE_FILE_MARKERS = ("입찰공고", "공고문", "공고")
_TASK_FILE_MARKERS = ("과업지시서", "과업")


class TextUnitLike(Protocol):
    """attachments.extract.TextUnit 과 같은 모양의 추출 단위입니다."""

    unit_type: str
    index: int
    text: str
    table_index: int | None
    cell_index: int | None


@dataclass(frozen=True)
class _NormalizedText:
    compact: str
    display: str
    positions: tuple[int, ...]


@dataclass(frozen=True)
class _Evidence:
    segment_index: int
    file_priority: int
    weight: int
    start: int
    end: int
    reason: str
    standard: StandardRule | None


def _normalize(text: str) -> _NormalizedText:
    """전각 문자·전각 공백·줄바꿈을 정규화하고 공백 없는 압축 텍스트를 만듭니다.

    positions 는 압축 텍스트의 각 글자가 display 문자열의 어느 위치에 있는지
    기록합니다. 근거 인용 문장을 원문 표기 그대로 잘라 내는 데 씁니다.
    """
    decomposed = unicodedata.normalize("NFKC", text)
    display_chars: list[str] = []
    compact_chars: list[str] = []
    positions: list[int] = []
    pending_space = False
    for char in decomposed:
        if char in _INVISIBLE_CHARS:
            continue
        if char.isspace():
            pending_space = bool(display_chars)
            continue
        if pending_space:
            display_chars.append(" ")
            pending_space = False
        display_chars.append(char)
        compact_chars.append(char)
        positions.append(len(display_chars) - 1)
    return _NormalizedText(
        compact="".join(compact_chars),
        display="".join(display_chars),
        positions=tuple(positions),
    )


def _quote(text: _NormalizedText, start: int, end: int) -> str:
    if not text.compact or start >= len(text.positions) or end <= 0:
        return ""
    display_start = text.positions[start]
    display_end = text.positions[end - 1] + 1
    left = display_start
    while left > 0 and display_start - left < 160:
        if text.display[left - 1] in _SENTENCE_MARKS:
            break
        left -= 1
    right = display_end
    while right < len(text.display) and right - display_end < 160:
        if text.display[right] in _SENTENCE_MARKS:
            right += 1
            break
        right += 1
    return text.display[left:right].strip()


def _file_priority(file_name: str) -> int:
    """공고문 계열 파일의 근거를 과업지시서보다 우선합니다."""
    if any(marker in file_name for marker in _NOTICE_FILE_MARKERS):
        return 2
    if any(marker in file_name for marker in _TASK_FILE_MARKERS):
        return 1
    return 0


def _pass_score(display: str) -> Decimal | None:
    for pattern in _PASS_SCORE_PATTERNS:
        match = pattern.search(display)
        if match is not None:
            return Decimal(match.group(1))
    return None


def _standard_ref(display: str) -> str | None:
    table_match = _TABLE_REF.search(display)
    if table_match is not None:
        number = re.sub(r"\s+", "", table_match.group(1))
        return f"별표 {number}"
    article_match = _ARTICLE_REF.search(display)
    if article_match is not None:
        return f"제{article_match.group(1)}조"
    return None


def _standard_matches(segment: _NormalizedText) -> list[tuple[StandardRule, int, int]]:
    found: list[tuple[StandardRule, int, int]] = []
    for rule in STANDARD_RULES:
        for match in re.finditer(rule.pattern, segment.compact):
            window = segment.compact[match.end() : match.end() + _CITATION_VERB_WINDOW]
            if _CITATION_VERB.search(window) is not None:
                found.append((rule, match.start(), match.end()))
    return found


def _pattern_matches(
    segment: _NormalizedText, kinds: frozenset[str]
) -> list[tuple[PatternRule, int, int]]:
    found: list[tuple[PatternRule, int, int]] = []
    for rule in PATTERN_RULES:
        if rule.kind not in kinds:
            continue
        for match in re.finditer(rule.pattern, segment.compact):
            found.append((rule, match.start(), match.end()))
    return found


def _best_standard(matches: Sequence[tuple[StandardRule, int, int]]) -> StandardRule | None:
    if not matches:
        return None
    return min((item[0] for item in matches), key=lambda rule: rule.priority)


def _positive_evidence(
    segment_index: int, text: _NormalizedText, file_priority: int
) -> list[_Evidence]:
    evidence: list[_Evidence] = []
    standards = _standard_matches(text)
    best_standard = _best_standard(standards)
    if standards:
        standard_rule, start, end = min(standards, key=lambda item: (item[0].priority, item[1]))
        evidence.append(
            _Evidence(
                segment_index=segment_index,
                file_priority=file_priority,
                weight=100 - standard_rule.priority,
                start=start,
                end=end,
                reason=REASON_STANDARD_CITATION,
                standard=best_standard,
            )
        )
    for positive_rule, start, end in _pattern_matches(text, frozenset({KIND_POSITIVE})):
        evidence.append(
            _Evidence(
                segment_index=segment_index,
                file_priority=file_priority,
                weight=positive_rule.weight,
                start=start,
                end=end,
                reason=positive_rule.reason,
                standard=best_standard,
            )
        )
    return evidence


def judge_notice_texts(segments: Sequence[TextSegment]) -> ReclassVerdict:
    """추출 문단 목록으로 정량평가(적격심사) 배점 기준 안내 여부를 판정합니다."""
    positives: list[_Evidence] = []
    negatives: list[tuple[str, str, int, int, int]] = []
    vague: list[tuple[int, int, int]] = []
    normalized: list[_NormalizedText] = []

    for index, segment in enumerate(segments):
        text = _normalize(segment.text)
        normalized.append(text)
        priority = _file_priority(segment.file_name)
        segment_positives = _positive_evidence(index, text, priority)
        positives.extend(segment_positives)
        segment_negatives = _pattern_matches(
            text,
            frozenset({KIND_NEGOTIATION, KIND_PRICE_ONLY, KIND_BOILERPLATE}),
        )
        for rule, start, end in segment_negatives:
            negatives.append((rule.kind, rule.reason, index, start, end))
        if not segment_positives and not segment_negatives and "적격심사" in text.compact:
            mention = text.compact.find("적격심사")
            vague.append((index, mention, mention + len("적격심사")))

    negotiation = [item for item in negatives if item[0] == KIND_NEGOTIATION]
    price_only = [item for item in negatives if item[0] == KIND_PRICE_ONLY]
    boilerplate = [item for item in negatives if item[0] == KIND_BOILERPLATE]

    if positives:
        best = max(
            positives,
            key=lambda item: (
                item.file_priority,
                item.weight,
                -item.segment_index,
                -item.start,
            ),
        )
        text = normalized[best.segment_index]
        segment = segments[best.segment_index]
        quote = _quote(text, best.start, best.end)
        pass_score = _pass_score(text.display)
        if negotiation or price_only:
            return ReclassVerdict(
                verdict=VERDICT_UNDETERMINED,
                reason=REASON_CONFLICT,
                pass_score=pass_score,
                quote=quote,
                file_name=segment.file_name,
                location=segment.location,
            )
        standard = best.standard
        return ReclassVerdict(
            verdict=VERDICT_QUALIFICATION,
            reason=best.reason,
            standard_name=standard.name if standard is not None else None,
            standard_issuer=standard.issuer if standard is not None else None,
            standard_ref=_standard_ref(text.display),
            rule_key=standard.rule_key if standard is not None else None,
            pass_score=pass_score,
            quote=quote,
            file_name=segment.file_name,
            location=segment.location,
        )

    if negotiation or price_only or boilerplate:
        _kind, reason, index, start, end = (negotiation or price_only or boilerplate)[0]
        text = normalized[index]
        segment = segments[index]
        return ReclassVerdict(
            verdict=VERDICT_NOT_QUALIFICATION,
            reason=reason,
            quote=_quote(text, start, end),
            file_name=segment.file_name,
            location=segment.location,
        )

    if vague:
        index, start, end = vague[0]
        text = normalized[index]
        segment = segments[index]
        return ReclassVerdict(
            verdict=VERDICT_UNDETERMINED,
            reason=REASON_VAGUE,
            quote=_quote(text, start, end),
            file_name=segment.file_name,
            location=segment.location,
        )

    return ReclassVerdict(
        verdict=VERDICT_UNDETERMINED,
        reason=REASON_NO_SIGNAL,
    )


def _unit_location(unit: TextUnitLike) -> str:
    if unit.unit_type == "page":
        return f"쪽 {unit.index}"
    if unit.unit_type == "para":
        return f"문단 {unit.index}"
    if unit.unit_type == "cell" and unit.table_index is not None and unit.cell_index is not None:
        return f"표 {unit.table_index} 셀 {unit.cell_index}"
    return f"{unit.unit_type} {unit.index}"


def segments_from_extraction(file_name: str, units: Iterable[TextUnitLike]) -> list[TextSegment]:
    """attachments.extract 가 돌려주는 추출 단위를 TextSegment 목록으로 바꿉니다."""
    return [
        TextSegment(
            file_name=file_name,
            location=_unit_location(unit),
            text=unit.text,
        )
        for unit in units
    ]
