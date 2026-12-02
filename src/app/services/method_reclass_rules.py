"""공고 첨부 텍스트에서 정량평가(적격심사) 배점 기준 안내 문구를 판정합니다.

추출 텍스트 문단을 받아 "어떤 기준으로 정량평가·적격심사 배점을 하는가" 를
결정론적으로 판정합니다. DB·네트워크·파일 I/O·시스템 시각에 접근하지 않는 순수
함수 계층이며, 판정 규칙은 코드가 아니라 아래 패턴 표(PATTERN_RULES)에 두어
조사 결과로 보강할 수 있게 했습니다.

3차판은 2026-12-03 조사 보고서 5절의 규칙 초안과 2차판 리뷰 관찰을 따른다.
적용 순서는 5.5절과 같다. 중복 문단 제거 -> 문서 종류 표시 -> N1 문단 음성 ->
N2~N6 제외 -> P1~P6 양성 판정 -> 기준명만이면 보류 -> 텍스트 미확보 보류.

3차판 변경 요약:
  - N1 문단 음성: 적격심사에 직접 서술되는 생략·비대상·미적용·제외 어구를
    문단 안에서도 잡는다. 제출 서류 생략이나 입찰자 제외처럼 다른 대상에 걸린
    어구는 음성으로 보지 않는다.
  - D5 혼합: 협상 신호만 있고 적격심사 낙찰자 결정 신호(P1~P6)가 없으면 보류가
    아니라 음성이다. D5 는 같은 문단에 P 신호와 협상 신호가 함께 있을 때만 쓴다.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Protocol

RULE_VERSION = "r3-20261203"

VERDICT_QUALIFICATION = "qualification"
VERDICT_NOT_QUALIFICATION = "not_qualification"
VERDICT_UNDETERMINED = "undetermined"

KIND_STANDARD = "standard"
KIND_POSITIVE = "positive"
KIND_NEGOTIATION = "negotiation"
KIND_PRICE_ONLY = "price_only"
KIND_BOILERPLATE = "boilerplate"
KIND_NEGATION = "negation"

DOC_NOTICE = "notice"
DOC_TASK_SPEC = "task_spec"
DOC_RFP = "rfp"
DOC_GUIDE = "guide"
DOC_CONTRACT = "contract"
DOC_INSTRUCTIONS = "instructions"
DOC_INTEGRITY = "integrity"
DOC_OTHER = "other"

REASON_STANDARD_CITATION = "standard_citation"
REASON_STANDARD_ONLY = "standard_name_only"
REASON_TARGET_DECLARATION = "target_declaration"
REASON_CONTRACT_METHOD = "contract_method"
REASON_LOWER_LIMIT = "lower_limit_screening"
REASON_SCORE_TABLE = "score_table"
REASON_DESIGNATION = "designation_screening"
REASON_QUANTITATIVE_SCORING = "quantitative_scoring"
REASON_QUALIFICATION_DECISION = "qualification_decision"
REASON_THRESHOLD_SCORE = "pass_threshold"
REASON_NEGOTIATION = "negotiation"
REASON_PRICE_ONLY = "price_only"
REASON_BOILERPLATE = "boilerplate"
REASON_NEGATION = "explicit_negation"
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
    rule_id: str | None = None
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
            r"|조달청기술용역적격심사세부기준"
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

# 판정 신호 패턴 표. 5.1 양성(P1~P6), 5.2 음성(N1~N6), 5.3 보류(D1, D5)를
# 항목으로 옮겼다. kind 가 positive 인 규칙이 하나라도 성립하면 양성 후보다.
PATTERN_RULES: tuple[PatternRule, ...] = (
    PatternRule(
        rule_id="P1_screening_composite_score",
        kind=KIND_POSITIVE,
        pattern=r"적격심사[^.]{0,80}?종합평점[^.]{0,30}?(?:이상|이내)",
        reason=REASON_QUALIFICATION_DECISION,
        weight=94,
    ),
    PatternRule(
        rule_id="P1_lock_decision_context",
        kind=KIND_POSITIVE,
        pattern=(
            r"적격심사[^.]{0,60}?낙찰자(?:로|를|가)?"
            r"(?:결정|선정|지정)(?!기준|방법|절차|에서|관련|예정|공고|내용|통보|서류|사항)"
            r"|낙찰자(?:로|를|가)?(?:결정|선정|지정)"
            r"(?!기준|방법|절차|에서|관련|예정|공고|내용|통보|서류|사항)[^.]{0,60}?적격심사"
        ),
        reason=REASON_QUALIFICATION_DECISION,
        weight=92,
    ),
    PatternRule(
        rule_id="P1_pass_threshold",
        kind=KIND_POSITIVE,
        pattern=r"적격심사통과점수|통과점수[^.]{0,10}?\d+(?:\.\d+)?점",
        reason=REASON_THRESHOLD_SCORE,
        weight=90,
    ),
    PatternRule(
        rule_id="P2_target_declaration",
        kind=KIND_POSITIVE,
        pattern=(
            r"적격심사대상(?=[^가-힣]|입니다|으로서|으로써|이며|이고|용역|입찰|계약|공고)"
            r"|적격심사대상$"
        ),
        reason=REASON_TARGET_DECLARATION,
        weight=88,
    ),
    PatternRule(
        rule_id="P3_contract_method",
        kind=KIND_POSITIVE,
        pattern=(
            r"(?:계약|낙찰)방법[^.]{0,12}?적격심사"
            r"|적격심사(?:에의한)?(?:계약|낙찰제)"
            r"|적격심사낙찰제"
        ),
        reason=REASON_CONTRACT_METHOD,
        weight=90,
    ),
    PatternRule(
        rule_id="P4_lower_limit_screening",
        kind=KIND_POSITIVE,
        pattern=r"낙찰하한율[^.]{0,80}?심사[^.]{0,60}?낙찰자",
        reason=REASON_LOWER_LIMIT,
        weight=86,
    ),
    PatternRule(
        rule_id="P5_score_table",
        kind=KIND_POSITIVE,
        pattern=r"적격심사항목및배점기준|적격심사(?:항목|배점)기준",
        reason=REASON_SCORE_TABLE,
        weight=84,
    ),
    PatternRule(
        rule_id="P6_designation_screening",
        kind=KIND_POSITIVE,
        pattern=(
            r"적격심사(?:결과|에의한|의한)?종합평점[^.]{0,40}?"
            r"(?:지정|선정|결정|최고|가장높)"
        ),
        reason=REASON_DESIGNATION,
        weight=86,
    ),
    PatternRule(
        rule_id="N1_explicit_negation",
        kind=KIND_NEGATION,
        pattern=(
            r"적격심사(?:는|를|가|대상|대상은|대상이)?"
            r"(?:비대상|생략|미적용|제외대상|대상아님|대상이아님|아닙니다|아님|면제)"
            r"|적격심사(?:는|를|가)?(?:하지않|하지아니|실시하지않)"
        ),
        reason=REASON_NEGATION,
        weight=90,
    ),
    PatternRule(
        rule_id="N2_contract_boilerplate",
        kind=KIND_BOILERPLATE,
        pattern=(
            r"적격심사관련사항(?:의)?이행"
            r"|적격심사(?:관련)?사항의이행"
            r"|계약예규[^.]{0,10}?적격심사기준"
        ),
        reason=REASON_BOILERPLATE,
    ),
    PatternRule(
        rule_id="N3_negotiation_tech_eval",
        kind=KIND_NEGOTIATION,
        pattern=(
            r"협상에의한계약"
            r"|협상적격자"
            r"|제안서[^.]{0,10}?(?:정량|기술)평가"
        ),
        reason=REASON_NEGOTIATION,
    ),
    PatternRule(
        rule_id="N4_submission_clause",
        kind=KIND_BOILERPLATE,
        pattern=(
            r"기술자보유현황(?:의)?심사"
            r"|적격심사서류(?:제출마감일|제출일|제출기한)"
            r"|적격심사(?:신청서|포기서|신청용)"
            r"|적격심사(?:대상자|대상자는|당시)[^.]{0,40}?"
            r"(?:본점|소재지|제출일|통보일|제출마감)"
            r"|적격심사당시제출한내용"
        ),
        reason=REASON_BOILERPLATE,
    ),
    PatternRule(
        rule_id="N5_guide_listing",
        kind=KIND_BOILERPLATE,
        pattern=(
            r"낙찰자가없는경우[^.]{0,30}?재공고"
            r"|입찰(?:관련)?규정을숙지"
            r"|관련법령에따라입찰관련규정"
        ),
        reason=REASON_BOILERPLATE,
    ),
    PatternRule(
        rule_id="N6_post_contract_evaluation",
        kind=KIND_BOILERPLATE,
        pattern=(
            r"계약(?:이행)?(?:완료)?후[^.]{0,20}?적격심사"
            r"|적격심사[^.]{0,20}?(?:이행평가|성과평가)"
        ),
        reason=REASON_BOILERPLATE,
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
    ),
)

# 기준 인용 뒤에 와야 하는 결정 방법 어구입니다. 이 어구 없이 기준 이름만 나오면
# 양성 근거로 세지 않고 보류(D1)로 보냅니다.
_CITATION_VERB = re.compile(
    r"평가|적용|배점|종합평점|낙찰자결정|통과점수|평점|심사|따른|따라|따름|의하|의거"
)
_CITATION_VERB_WINDOW = 40

# 문단 안에서 적격심사에 직접 서술되는 음성 어구입니다. 입찰자·서류처럼 다른
# 대상에 걸린 "제외·생략" 은 잡지 않도록 사이에 조사·한정어만 허용합니다.
_PARAGRAPH_NEGATION = re.compile(
    r"적격심사(?:는|은|이|가|를|의)?"
    r"(?:본|이번|금번|해당|당해)?"
    r"(?:공고|입찰|용역|사업|건|계약)?"
    r"(?:에서는|에서|에는|에|은|는|이|가)?"
    r"(?:비대상|미적용|생략|제외대상|제외|대상아님|대상이아님"
    r"|적용하지않|적용하지아니|실시하지않)"
)

_PASS_SCORE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"통과점수[^0-9]{0,10}(\d{1,3}(?:\.\d+)?)\s*점"),
    re.compile(r"(\d{1,3}(?:\.\d+)?)\s*점\s*이상"),
    re.compile(r"종합평점[^0-9]{0,10}(\d{1,3}(?:\.\d+)?)"),
)
_TABLE_REF = re.compile(r"별표\s*(\d+(?:\s*의\s*\d+)?)")
_ARTICLE_REF = re.compile(r"제\s*(\d+)\s*조")
_SENTENCE_MARKS = frozenset(".!?。")
_INVISIBLE_CHARS = frozenset("\u200b\u200c\u200d\ufeff\u00ad")

# 문서 종류 표. 앞에서부터 먼저 맞는 표기를 씁니다. 계약일반조건·입찰유의서·
# 청렴서약 계열은 판정 근거에서 제외합니다(5.2 N2, 5.5 1~3).
_DOCUMENT_MARKERS: tuple[tuple[str, str], ...] = (
    ("계약일반조건", DOC_CONTRACT),
    ("일반조건", DOC_CONTRACT),
    ("특수조건", DOC_CONTRACT),
    ("청렴", DOC_INTEGRITY),
    ("서약", DOC_INTEGRITY),
    ("하도급", DOC_INTEGRITY),
    ("입찰유의서", DOC_INSTRUCTIONS),
    ("유의서", DOC_INSTRUCTIONS),
    ("과업지시서", DOC_TASK_SPEC),
    ("과업", DOC_TASK_SPEC),
    ("지시서", DOC_TASK_SPEC),
    ("제안요청서", DOC_RFP),
    ("입찰안내서", DOC_GUIDE),
    ("안내서", DOC_GUIDE),
    ("입찰공고", DOC_NOTICE),
    ("공고문", DOC_NOTICE),
    ("공고서", DOC_NOTICE),
    ("공고", DOC_NOTICE),
)
_DOC_PRIORITY = {
    DOC_NOTICE: 3,
    DOC_TASK_SPEC: 2,
    DOC_GUIDE: 2,
    DOC_RFP: 2,
    DOC_OTHER: 1,
    DOC_CONTRACT: 0,
    DOC_INSTRUCTIONS: 0,
    DOC_INTEGRITY: 0,
}
_NON_EVIDENCE_DOCS = frozenset({DOC_CONTRACT, DOC_INSTRUCTIONS, DOC_INTEGRITY})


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
    rule_id: str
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


def _document_kind(file_name: str) -> str:
    """첨부 파일명으로 문서 종류를 표시합니다(5.5 1단계)."""
    for marker, kind in _DOCUMENT_MARKERS:
        if marker in file_name:
            return kind
    return DOC_OTHER


def _file_priority(file_name: str) -> int:
    """공고문 계열 파일의 근거를 과업지시서보다 우선합니다."""
    return _DOC_PRIORITY[_document_kind(file_name)]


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


def _dedupe_segments(
    segments: Sequence[TextSegment],
) -> list[tuple[TextSegment, _NormalizedText]]:
    """중복 문단을 제거하고 공고문 계열 근거를 앞에 둡니다(5.5 1단계, D3).

    같은 문장이 PDF와 HWP에 겹쳐 수록되어도 근거를 두 번 세지 않습니다. 남길
    사본은 문서 우선순위가 높은 파일의 것을 씁니다.
    """
    ordered = sorted(
        enumerate(segments),
        key=lambda item: (-_file_priority(item[1].file_name), item[0]),
    )
    seen: set[str] = set()
    prepared: list[tuple[TextSegment, _NormalizedText]] = []
    for _index, segment in ordered:
        text = _normalize(segment.text)
        if not text.compact or text.compact in seen:
            continue
        seen.add(text.compact)
        prepared.append((segment, text))
    return prepared


def _positive_evidence(
    segment_index: int,
    text: _NormalizedText,
    file_priority: int,
) -> list[_Evidence]:
    evidence: list[_Evidence] = []
    standards = _standard_matches(text)
    best_standard = _best_standard(standards)
    for positive_rule, start, end in _pattern_matches(text, frozenset({KIND_POSITIVE})):
        evidence.append(
            _Evidence(
                segment_index=segment_index,
                file_priority=file_priority,
                weight=positive_rule.weight,
                start=start,
                end=end,
                reason=positive_rule.reason,
                rule_id=positive_rule.rule_id,
                standard=best_standard,
            )
        )
    return evidence


@dataclass(frozen=True)
class _Hit:
    """음성·보류 후보 근거 하나."""

    kind: str
    reason: str
    rule_id: str
    segment_index: int
    start: int
    end: int


def judge_notice_texts(segments: Sequence[TextSegment]) -> ReclassVerdict:
    """추출 문단 목록으로 정량평가(적격심사) 배점 기준 안내 여부를 판정합니다.

    적용 순서는 5.5절과 같다. 중복 문단 제거와 문서 종류 표시(1), N1 문단
    음성 확정(2), N2~N6 근거 제외(3), P1~P6 양성 판정(4), 기준명만이면
    보류(5), 텍스트 미확보·첨부 불일치 보류(6).
    """
    prepared = _dedupe_segments(segments)
    positives: list[_Evidence] = []
    negations: list[_Hit] = []
    paragraph_negations: list[_Hit] = []
    boilerplate: list[_Hit] = []
    negotiation: list[_Hit] = []
    price_only: list[_Hit] = []
    citations: list[_Hit] = []
    mentions: list[tuple[int, int, int]] = []
    texts = [text for _segment, text in prepared]

    for index, (segment, text) in enumerate(prepared):
        priority = _file_priority(segment.file_name)
        negation_hits = _pattern_matches(text, frozenset({KIND_NEGATION}))
        if negation_hits:
            rule, start, end = negation_hits[0]
            negations.append(_Hit(rule.kind, rule.reason, rule.rule_id, index, start, end))
            continue
        boilerplate_hits = _pattern_matches(text, frozenset({KIND_BOILERPLATE}))
        if boilerplate_hits:
            rule, start, end = boilerplate_hits[0]
            boilerplate.append(_Hit(rule.kind, rule.reason, rule.rule_id, index, start, end))
        for rule, start, end in _pattern_matches(text, frozenset({KIND_NEGOTIATION})):
            negotiation.append(_Hit(rule.kind, rule.reason, rule.rule_id, index, start, end))
        for rule, start, end in _pattern_matches(text, frozenset({KIND_PRICE_ONLY})):
            price_only.append(_Hit(rule.kind, rule.reason, rule.rule_id, index, start, end))
        if _document_kind(segment.file_name) in _NON_EVIDENCE_DOCS:
            continue
        paragraph_match = _PARAGRAPH_NEGATION.search(text.compact)
        if paragraph_match is not None:
            paragraph_negations.append(
                _Hit(
                    KIND_NEGATION,
                    REASON_NEGATION,
                    "N1_explicit_negation",
                    index,
                    paragraph_match.start(),
                    paragraph_match.end(),
                )
            )
        segment_positives = _positive_evidence(index, text, priority)
        if segment_positives:
            positives.extend(segment_positives)
        elif _standard_matches(text):
            standard_match = min(
                _standard_matches(text), key=lambda item: (item[0].priority, item[1])
            )
            citations.append(
                _Hit(
                    KIND_STANDARD,
                    REASON_STANDARD_CITATION,
                    "D1_standard_only",
                    index,
                    standard_match[1],
                    standard_match[2],
                )
            )
        elif "적격심사" in text.compact:
            mention = text.compact.find("적격심사")
            mentions.append((index, mention, mention + len("적격심사")))

    def _verdict_at(
        verdict: str,
        reason: str,
        index: int,
        start: int,
        end: int,
        *,
        evidence: _Evidence | None = None,
        rule_id: str | None = None,
    ) -> ReclassVerdict:
        segment = prepared[index][0]
        text = texts[index]
        standard = evidence.standard if evidence is not None else None
        return ReclassVerdict(
            verdict=verdict,
            reason=reason,
            standard_name=standard.name if standard is not None else None,
            standard_issuer=standard.issuer if standard is not None else None,
            standard_ref=_standard_ref(text.display) if standard is not None else None,
            rule_key=standard.rule_key if standard is not None else None,
            rule_id=rule_id,
            pass_score=_pass_score(text.display),
            quote=_quote(text, start, end),
            file_name=segment.file_name,
            location=segment.location,
        )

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
        if negations:
            hit = negations[0]
            return _verdict_at(
                VERDICT_UNDETERMINED,
                REASON_CONFLICT,
                hit.segment_index,
                hit.start,
                hit.end,
                rule_id="D4_text_conflict",
            )
        positive_segments = {item.segment_index for item in positives}
        mixed_hit = next(
            (hit for hit in negotiation if hit.segment_index in positive_segments),
            None,
        )
        if mixed_hit is not None:
            return _verdict_at(
                VERDICT_UNDETERMINED,
                REASON_CONFLICT,
                mixed_hit.segment_index,
                mixed_hit.start,
                mixed_hit.end,
                rule_id="D5_mixed_system",
            )
        return _verdict_at(
            VERDICT_QUALIFICATION,
            best.reason,
            best.segment_index,
            best.start,
            best.end,
            evidence=best,
            rule_id=best.rule_id,
        )

    if negations:
        hit = negations[0]
        return _verdict_at(
            VERDICT_NOT_QUALIFICATION,
            hit.reason,
            hit.segment_index,
            hit.start,
            hit.end,
            rule_id=hit.rule_id,
        )

    if paragraph_negations:
        hit = paragraph_negations[0]
        return _verdict_at(
            VERDICT_NOT_QUALIFICATION,
            hit.reason,
            hit.segment_index,
            hit.start,
            hit.end,
            rule_id=hit.rule_id,
        )

    if negotiation or price_only:
        hit = (negotiation or price_only)[0]
        return _verdict_at(
            VERDICT_NOT_QUALIFICATION,
            hit.reason,
            hit.segment_index,
            hit.start,
            hit.end,
            rule_id=hit.rule_id,
        )

    if boilerplate:
        hit = boilerplate[0]
        return _verdict_at(
            VERDICT_NOT_QUALIFICATION,
            hit.reason,
            hit.segment_index,
            hit.start,
            hit.end,
            rule_id=hit.rule_id,
        )

    if citations:
        hit = citations[0]
        text = texts[hit.segment_index]
        standard = _best_standard(_standard_matches(text))
        return ReclassVerdict(
            verdict=VERDICT_UNDETERMINED,
            reason=REASON_STANDARD_ONLY,
            standard_name=standard.name if standard is not None else None,
            standard_issuer=standard.issuer if standard is not None else None,
            standard_ref=_standard_ref(text.display),
            rule_key=standard.rule_key if standard is not None else None,
            rule_id=hit.rule_id,
            quote=_quote(text, hit.start, hit.end),
            file_name=prepared[hit.segment_index][0].file_name,
            location=prepared[hit.segment_index][0].location,
        )

    if mentions:
        index, start, end = mentions[0]
        return _verdict_at(
            VERDICT_UNDETERMINED, REASON_VAGUE, index, start, end, rule_id="D1_mention_only"
        )

    return ReclassVerdict(
        verdict=VERDICT_UNDETERMINED,
        reason=REASON_NO_SIGNAL,
        rule_id="D2_no_signal",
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
