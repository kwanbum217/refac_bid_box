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

import contextvars
import importlib
import re
import unicodedata
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from itertools import pairwise
from typing import Any, Protocol

from src.app.services.evaluation_rules_institution import (
    match_institution_registry_rule_key,
)
from src.app.services.judge.types import Finding as JudgeFinding
from src.app.services.judge.types import RuleSpec
from src.app.services.judge.types import Verdict as JudgeVerdict

# 5차판은 2026-12-03 R-13 조사 보고서 5장의 권장 규칙 변경을 적용합니다.
# 기준명 선처리(D5), N1 주어 한정(D4), N5 서류 부정 제외, 비용구간 결합(P1·P5)
# 으로 보류와 오탐을 줄이고, 점수 표현 정규화·가격-only 음성 확장으로 놓친 양성과
# 보류를 회복합니다.
#
# r7 은 R-21 조사 보고서 5절의 추천을 r6 보류 문서에만 적용하는 마지막 단계
# (fallback)입니다. R7-1 저가·소액, R7-2 다른 선정방식, R7-3 적격심사 문맥이며,
# R7-4(기준명 단독 양성 금지)는 R7-3 의 전제입니다. 기존 양성·음성 분기는 그대로
# 두어 r6 확정 판정이 바뀌지 않게 합니다.
#
# r8(R-20)은 제목·머리글만 보고 적격심사로 확정하던 오탐을 막습니다. 머리글 줄
# 안에만 있는 양성 근거는 세지 않고, 같은 문단 범위의 본문이 기존 규칙으로
# 양성·음성·보류를 결정하게 합니다. R7-3 꼬리의 배점표 언급도 결정 문장 없이
# 양성으로 세지 않도록 좁혔습니다.
#
# r9 는 r8 의 머리글 판정이 "라벨 : 본문" 한 줄까지 머리글로 보아 본문 근거를
# 버리던 회귀를 고칩니다. 줄 안에 낙찰 방식이 드러나는 결정 표현이 있으면
# 머리글이 아니라 본문으로 판정합니다.
#
# r10 은 r9 의 위음성을 고칩니다. P1_lock_decision_context 의 '부' 후방탐색이
# '부적격'뿐 아니라 '제2부' 같은 편·부 번호 뒤 적격심사까지 막던 문제를 숫자 뒤
# '부'는 번호 표기로 보아 풉니다. 조건문 비대상 예외는 근거 없이 공고 수준
# 부정을 뒤집어 제거했습니다.
#
# r11 은 R8-B1 저가 어형 안전 확장입니다. 보류(undetermined)로 남은 문서 중
# 적격심사 계열 어구가 전혀 없고 조사에서 반례 0건으로 확인한 좁은 어형 다섯 개가
# 있으면 아님(not_qualification)으로 회복합니다. 확정된 적격 문서는 건드리지
# 않습니다.
# r12 는 r9 감사(docs/analysis/reclass_negative_quote_audit_r9_20261203.md 6장)의
# 인용 선택 교정을 적용합니다. 판정(verdict)은 F1 의 정당한 회복 말고는 바꾸지
# 않고, 부적격 판정의 인용만 근거 등급(A~E)으로 다시 고릅니다. 보일러플레이트만
# 걸린 공고는 인용을 비우고 quote_basis 로 사유를 남깁니다.
#
# r13 은 r11 검수지(reclass_undetermined_review_sheet_r11_20261204.md 6장 표 2 첫
# 행)의 조건부 저가 어형 후보를 보류 문서에만 적용합니다. 문서에 적격심사 계열
# 어구가 있으면 R8-B1 과 같은 가드로 막고, 낙찰하한율 이상 최저가격 제출자를
# 심사하여 낙찰자로 정하는 문장(R25BK00717187·R25BK00794124 형)은 점수·배점이
# 없어도 적격심사 공고이므로 심사 예외로 막습니다.
#
# r14 는 2026-12-04 사용자 검수 정답 18건에서 확인한 두 문구 유형을 보류 문서에만
# 적용합니다. (가) 낙찰자 결정 맥락에서 국가계약법 시행령 제42조와 조달청 일반용역
# 적격심사 세부기준을 함께 인용한 항목은 적격심사로 확정하고, (나) 낙찰하한율
# 이상 최저가격 낙찰(제한적 최저가) 어형은 적격심사 배점 신호가 없으면 아님으로
# 확정합니다. 두 규칙 모두 보류로 끝난 문서에만 호출되어 확정 판정을 뒤집지
# 않습니다.
#
# 2026-12-07 시·도 기준 키 회수 보강: 수기심사 규칙 키 회수 조사
# (.cache/k2/manual_eval_rule_key_gap_20261207.json)의 권장 수정 F1~F3 을 적용합니다.
# 별표가 있는 문장의 키는 종전 그대로 두고, 별표 번호 없이 시·도 기준을 인용한 문장만
# 세부유형이 적용 표기로 확정될 때 키를 냅니다. 노무비·보험료·임금 문맥의 '단순노무'는
# 원가 항목이라 세부유형 근거에서 빼고, 같은 파일 앞뒤 문단에 있는 별표만 보충하며,
# '정보통신용역'을 SW 동의어로 읽습니다. 판정(verdict) 규칙은 바꾸지 않고 rule_key
# 결정만 보강하며, 규칙 표(version)는 r15 판을 그대로 씁니다.
#
# r23 은 4개 업종 공고 29건 조사로 고친 규칙을 묶습니다. 지역 이름만 인용한 기준의
# 기준표 배정, 제한적 최저가 공고의 적격심사 오판정, 첨부 선택 순서를 바로잡았습니다.
#
# r24 는 조달청 시설분야 기준을 적용한다고 적은 공고에 입찰 참가자 소재지 제한 문장의
# 시·도 단순노무 기준표가 붙던 11건을 조달청 기준표로 바로잡습니다. 판정(verdict)과
# 통과점수는 바뀌지 않습니다(docs/analysis/pps_cited_local_20261225.md).
#
# r25 는 기준표가 비어 있던 2025년 공고 3건에 시·도 기준표를 배정하고, 기관 자체 기준의
# 산식이 공고일 판 조달청 규칙과 다른 4건에서 조달청 기준표를 뺍니다. 판정(verdict)과
# 통과점수는 바뀌지 않습니다(docs/analysis/key2025_rules_20261225.md).
#
# r26 은 추정가격 2억원 미만에서 일반과 단순노무 두 행의 값이 같은 울산, 전북, 부산 공고에
# 기준표를 배정합니다. 기준표가 비어 있던 141건만 채워지고 판정(verdict)과 통과점수,
# 이미 정한 기준표는 바뀌지 않습니다(docs/analysis/key_equiv_regions_20261225.md).
#
# r27 은 공고문이 적용 기준으로 지목한 시·도와 기관을 standard_issuer 에 남기고, 지목과
# 다르게 배정됐던 기준표 3건을 바로잡습니다. 판정(verdict)은 바뀌지 않습니다.
#
# r28 은 공고문이 한국환경공단이나 전주·순천 국토관리사무소의 자체 기준을 지목한 공고에
# 그 기관 기준표를 붙입니다. 판정(verdict)은 바뀌지 않습니다
# (docs/analysis/keco_standard_20261226.md, docs/analysis/rest_area_standard_20261226.md).
#
# r29 는 첨부 공고문을 잘못 읽던 네 가지(보증금 상용구, 계약이행능력심사 문장,
# 울산 별표 1 의 3호, 2단 PDF 보험료 조건문)를 고칩니다
# (docs/analysis/judge_read_fix_20261226.md).
#
# r30 은 경상북도 기준 이름과 별표 번호만 적은 공고에 판본별 기준표를 붙입니다
# (docs/analysis/gb_annex_key_20261226.md).
#
# r32 는 강원 별표 3(생활폐기물 수집·운반)을 지목한 공고에 그 기준표를 붙입니다. r31 은 전체 재판정에서 오배정 1건이 나와 쓰지 않았습니다.
#
# r33 은 낙찰자 결정 문장의 시·도 기준만 조달청 기준 지목보다 앞세우고, 단가 공고 인용문에
# 공고문이 적은 추정가격 구간 문장을 덧붙입니다.
RULE_VERSION = "r33-20261228"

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

# 인용 근거 등급. 낮을수록 사용자에게 보여 줄 근거로 낫습니다.
QUOTE_BASIS_EXPLICIT_NEGATION = "explicit_negation"
QUOTE_BASIS_CONTRACT_METHOD = "contract_method"
QUOTE_BASIS_METHOD_MENTION = "method_mention"
QUOTE_BASIS_HEADING_ONLY = "heading_only"
QUOTE_BASIS_BOILERPLATE_ONLY = "boilerplate_only"
QUOTE_BASIS_NO_EVIDENCE = "no_evidence"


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
    quote_basis: str | None = None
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


# 선언적 규칙 표는 judge.plugins.method_reclass 에 있다. 이 모듈의 공개 표는
# 기존 호출부를 유지하기 위해 RuleSpec 표에서 되돌린 튜플이다.
STANDARD_RULES: tuple[StandardRule, ...]
PATTERN_RULES: tuple[PatternRule, ...]


def _standard_rules_from_specs() -> tuple[StandardRule, ...]:
    from src.app.services.judge.plugins.method_reclass import STANDARD_SPECS

    specs: tuple[RuleSpec, ...] = STANDARD_SPECS
    rules: list[StandardRule] = []
    for spec in specs:
        if spec.match is None:
            raise ValueError(f"standard rule has no match: {spec.rule_id}")
        rules.append(
            StandardRule(
                key=spec.rule_id,
                name=spec.params["name"],
                issuer=spec.params["issuer"],
                rule_key=spec.params["rule_key"],
                registry_source=spec.params["registry_source"],
                priority=spec.priority,
                pattern=spec.match,
            )
        )
    return tuple(rules)


def _pattern_rules_from_specs() -> tuple[PatternRule, ...]:
    from src.app.services.judge.plugins.method_reclass import PATTERN_SPECS

    specs: tuple[RuleSpec, ...] = PATTERN_SPECS
    rules: list[PatternRule] = []
    for spec in specs:
        if spec.match is None:
            raise ValueError(f"pattern rule has no match: {spec.rule_id}")
        rules.append(
            PatternRule(
                rule_id=spec.rule_id,
                kind=spec.conclusion,
                pattern=spec.match,
                reason=spec.reason,
                weight=spec.priority,
            )
        )
    return tuple(rules)


# 기준 인용 뒤에 와야 하는 결정 방법 어구입니다. 이 어구 없이 기준 이름만 나오면
# 양성 근거로 세지 않고 보류(D1)로 보냅니다.
_CITATION_VERB = re.compile(
    r"평가|적용|배점|종합평점|낙찰자결정|통과점수|평점|심사|따른|따라|따름|의하|의거"
)


# 5장 1번: 기준명 안의 '협상'을 실제 협상 계약 신호로 세지 않습니다. 기준명·지침
# 머리글의 범위 문구만 골라 D5 판정 전에 제외합니다.
_STANDARD_SCOPE_NEGOTIATION = re.compile(
    r"적격심사(?:에의한)?낙찰자결정(?:과|및|와)?협상에의한계약(?:체결)?(?:에필요한)?(?:세부)?기준"
    r"|적격심사(?:및|과|와)?협상에의한낙찰자결정기준"
)

# D3: 규칙 판정이 보류로 끝난 문서에서만 원문에 드러난 다른 낙찰 방식을 읽습니다.
# 보류 문서 전용이라 확정 판정을 뒤집지 않고, 문구가 직접 방식·대상 결정을 말할
# 때만 적용합니다.
_D3_BODY_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "D3_other_method_two_stage",
        re.compile(r"2단계(?:경쟁|입찰)?[\(\[]?규격[,·\-]?가격(?:분리)?(?:동시)?입찰"),
    ),
    (
        "D3_other_method_private_contract",
        re.compile(r"수의(?:\(소액\))?계약|소액\(수의\)계약|수의시담|전자시담"),
    ),
    (
        "D3_other_method_catalog_contract",
        re.compile(r"카탈로그계약|카탈로그평가서"),
    ),
    (
        "D3_other_method_high_score",
        re.compile(r"고득점자(?:의)?순"),
    ),
)
_D3_FILENAME_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "D3_other_method_filename_private_contract",
        re.compile(r"수의(?:\(소액\))?계약|소액\(수의\)계약|수의시담|전자시담"),
    ),
    (
        "D3_other_method_filename_catalog_contract",
        re.compile(r"카탈로그계약|카탈로그평가서"),
    ),
)
_D3_METHOD_FIELD_LABEL = re.compile(
    r"(?:입찰|계약|낙찰|선정)방법(?:은|는)?(?::|\uff1a)?[\"'「『\[\(○●\-○※]{0,3}$"
)
_D3_TITLE_MARKER = re.compile(r"공고|견적서?제출|안내|전자시담")
_D3_WEAK_MARKER = re.compile(
    r"서약|확인서|결격|제한|위반|금품|유찰|재입찰|아니|않|수있다|경우|고시|특례|해지|제\d+조"
)
_D3_FILENAME_DENY = re.compile(r"서약|확인서|제한|결격|서식|양식|특수조건|유의")
_D3_HIGH_SCORE_WEAK = re.compile(r"서약|금품|결격|위반")
_D3_HIGH_SCORE_VERDICT = re.compile(r"선정|결정|낙찰")


_PASS_SCORE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"통과점수[^0-9]{0,10}(\d{1,3}(?:\.\d+)?)\s*점"),
    re.compile(r"(\d{1,3}(?:\.\d+)?)\s*점\s*이상"),
    re.compile(r"종합평점[^0-9]{0,10}(\d{1,3}(?:\.\d+)?)"),
)
_TABLE_REF = re.compile(r"별표\s*(\d+(?:\s*의\s*\d+)?)")
_ARTICLE_REF = re.compile(r"제\s*(\d+)\s*조")
_SENTENCE_MARKS = frozenset(".!?。")
_INVISIBLE_CHARS = frozenset("\u200b\u200c\u200d\ufeff\u00ad")
# PDF·HWP 추출본은 글자 사이를 NUL(U+0000) 같은 제어문자로 채웁니다. 이 문자를 남기면
# '조달청\x00일반용역\x00적격심사…' 처럼 기준명 패턴이 갈라져 인용 자체가 등록되지
# 않습니다(CITE 조사 원인 A5 16건). 정규화에서 제어문자(Cc)를 지웁니다. 줄바꿈·탭은
# 종전대로 공백 처리하므로 표 셀 경계 표기는 그대로 남고, 압축 문자열은 공백을 담지 않아
# 제어문자를 지운 결과가 다른 공백 처리와 같습니다.
_CONTROL_CHARS = frozenset(chr(code) for code in (*range(0x00, 0x20), *range(0x7F, 0xA0)))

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


def _normalize(text: str, *, keep_control_chars: bool = False) -> _NormalizedText:
    """전각 문자·전각 공백·줄바꿈을 정규화하고 공백 없는 압축 텍스트를 만듭니다.

    positions 는 압축 텍스트의 각 글자가 display 문자열의 어느 위치에 있는지
    기록합니다. 근거 인용 문장을 원문 표기 그대로 잘라 내는 데 씁니다.
    keep_control_chars 는 인용 인식 확장(A5) 이전 시야를 만들 때만 씁니다. 그 시야가
    이 문서에서 이미 나오던 키(main)이므로, 확장이 그 키의 판본을 덮어쓰지 않게
    대조하는 데 씁니다(`_pre_citation_widening_view`).
    """
    decomposed = unicodedata.normalize("NFKC", text)
    display_chars: list[str] = []
    compact_chars: list[str] = []
    positions: list[int] = []
    pending_space = False
    for char in decomposed:
        if char.isspace():
            pending_space = bool(display_chars)
            continue
        if char in _INVISIBLE_CHARS:
            continue
        if char in _CONTROL_CHARS and not keep_control_chars:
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


def _label_prefix_length(compact: str) -> int:
    """라벨:본문 꼴이면 본문이 시작되는 압축 위치를, 아니면 0 을 돌려줍니다."""
    match = _HEADING_LABEL_COLON.search(compact)
    if match is None:
        return 0
    label = compact[: match.start()].rstrip(_LABEL_COLON_STRIP)
    body = compact[match.end() :].strip()
    if not label or not body or len(label) > _HEADING_LABEL_MAX_COMPACT:
        return 0
    if _HEADING_DECISION_BODY.search(body) is None:
        return 0
    if _HEADING_DIRECT_NEGATION.search(body) is not None:
        return 0
    return match.end()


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
    for rule in (*STANDARD_RULES, *INSTITUTION_STANDARD_RULES):
        for match in re.finditer(rule.pattern, segment.compact):
            window = segment.compact[match.end() : match.end() + _CITATION_VERB_WINDOW]
            context = segment.compact[
                max(0, match.start() - 60) : match.end() + _CITATION_VERB_WINDOW
            ]
            if "준용" in window and "행정안전부예규" in context:
                continue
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


def _wide_citation_standard_matches(
    segment: _NormalizedText,
) -> list[tuple[StandardRule, int, int]]:
    """표준 창 밖의 조달청 기준 인용(별표·조문 지목 포함)까지 엽니다."""
    found = _standard_matches(segment)
    seen = {(rule.key, start, end) for rule, start, end in found}
    for rule in STANDARD_RULES:
        if rule.key != "g2b_general_service":
            continue
        for match in re.finditer(rule.pattern, segment.compact):
            after = segment.compact[match.end() : match.end() + _PPS_WIDE_CITATION_WINDOW]
            near = segment.compact[match.end() : match.end() + _PPS_DESIGNATION_NEAR]
            has_designation = (
                _TABLE_REF.search(near) is not None
                or _PPS_FACILITY_ARTICLE.search(near) is not None
            )
            if (
                _PPS_WIDE_CITATION_VERB.search(after) is None and not has_designation
            ) or _pps_boilerplate_citation(segment.compact, match.start(), match.end()):
                continue
            key = (rule.key, match.start(), match.end())
            if key not in seen:
                seen.add(key)
                found.append((rule, match.start(), match.end()))
    return found


def _best_standard(matches: Sequence[tuple[StandardRule, int, int]]) -> StandardRule | None:
    if not matches:
        return None
    return min((item[0] for item in matches), key=lambda rule: rule.priority)


_STRONG_DECISION_RULES = frozenset(
    {
        "P1_screening_composite_score",
        "P1_lock_decision_context",
        "P1_lower_limit_composite_score",
        "P1_composite_decision",
        "P4_lower_limit_screening",
        "P6_designation_screening",
    }
)


def _inside_spans(start: int, end: int, spans: Sequence[tuple[int, int]]) -> bool:
    return any(span_start <= start and end <= span_end for span_start, span_end in spans)


# --------------------------------------------------------------------------- #
# 원문 근거로 별표를 하나로 확정하는 표 (5.3 권장 경로 1~4)
# --------------------------------------------------------------------------- #

# prefix 만 보고 판별기가 기관·판을 가릅니다. 판정기는 판 구분 없이 현행판 ID 를 쓰고,
# 판별기가 공고일 판의 같은 별표를 다시 고릅니다.
PPS_GENERAL_RULE_TEMPLATE = "SERVC_QUAL_POST_20260526_ATTACH_{annex}"
# 원문이 '고시금액 미만'을 명시한 경우에 붙이는 표식입니다. 띠 표기가 없는 키와 구분해
# 판별기가 DB 추정가격으로 상위 띠로 바꾸지 않게 합니다. 접미를 뗀 값이 규칙 ID 입니다.
PPS_DECLARED_UNDER_SUFFIX = "@under"
PPS_TECH_RULE_KEY = "SERVC_TECH_QUAL_ANNOUNCEMENT_LWLT"
MOIS_TECH_RULE_TEMPLATE = "SERVC_TECH_QUAL_MOIS_LOCAL_ATTACH_{annex}"

_PPS_GENERAL_STANDARD = re.compile(r"조달청(?:일반)?용역적격심사세부기준|조달청적격심사세부기준")
_PPS_TECH_STANDARD = re.compile(r"조달청기술용역적격심사세부기준")
_MOIS_STANDARD = re.compile(
    r"지방자치단체입찰시낙찰자결정기준"
    r"|지방자치단체입찰및계약집행기준"
    r"|행정안전부예규"
)
_PQ_TARGET = re.compile(r"P\.?Q\.?(비)?대상")

# 세부유형이 별표 하나를 정하는 표입니다. 둘째·셋째 값이 있으면 고시금액 띠(미만/이상)를
# 함께 봅니다. 원문이 띠를 명시하면 그 별표로 확정하고, 표기가 없으면 하위 띠를 대표값으로
# 둔 뒤 판별기가 DB 추정가격으로 상위 띠를 고릅니다.
_PPS_SINGLE_MARKERS: tuple[tuple[str, str], ...] = (
    ("시설분야", "01"),
    ("보험용역", "02"),
    ("여객", "03"),
)
_PPS_PAIR_MARKERS: tuple[tuple[str, str, str], ...] = (
    ("학술연구", "06", "07"),
    ("폐기물", "08", "09"),
    ("화물", "10", "11"),
    ("수리·점검", "15", "16"),
    ("수리점검", "15", "16"),
    ("임대차", "17", "18"),
    ("수요기관지정형", "19", "20"),
)

# 시·도 일반용역 경로. 원문 표기가 「경기도 일반용역 적격심사 세부기준」처럼 시·도
# 명칭을 앞에 두므로 별도 표로 읽고, 규칙 ID 는 규칙 레지스트리에서 같은 시·도·세부유형의
# 최신판을 찾아 씁니다. 레지스트리에 없는 세부유형은 다른 별표로 근사하지 않고 비웁니다
# (예: 세종·경남·전남광주·충남 단순노무. 경기 단순노무는 별표 1-1 로 등록되어 해석됩니다).
_LOCAL_REGION_ALIASES: dict[str, str] = {
    "서울특별시": "서울특별시",
    "부산광역시": "부산광역시",
    "대구광역시": "대구광역시",
    "인천광역시": "인천광역시",
    "광주광역시": "광주광역시",
    "대전광역시": "대전광역시",
    "울산광역시": "울산광역시",
    "세종특별자치시": "세종특별자치시",
    "경기도": "경기도",
    "강원특별자치도": "강원특별자치도",
    "강원도": "강원특별자치도",
    "충청북도": "충청북도",
    "충청남도": "충청남도",
    "전북특별자치도": "전북특별자치도",
    "전라북도": "전북특별자치도",
    "전라남도": "전라남도",
    "경상북도": "경상북도",
    "경상남도": "경상남도",
    "제주특별자치도": "제주특별자치도",
    "전남광주통합특별시": "전남광주통합특별시",
}
_LOCAL_REGION_PATTERN = re.compile("|".join(sorted(_LOCAL_REGION_ALIASES, key=len, reverse=True)))
# 인천 일반용역 별표 1 은 추정가격 구간 행과 단순노무용역 적용 행을 함께 싣습니다.
# 인용 문장이 '(단순노무용역 적용)' 처럼 적용 세부유형을 밝히면 같은 시·도·판의
# 단순노무 규칙을 골라야 합니다. 이 표기는 문장 분할로 별표 인용 문장과 다른
# 문장에 떨어지거나(같은 문단의 다음 문장), 공고문 다른 문단에 붙기도 합니다.
_SIMPLE_LABOR_APPLIED = re.compile(
    r"단순노무용역(?:을|를)?적용"
    r"|단순노무에의한(?:일반)?용역(?:에의합니다|에의함|에의한다|적용)"
)
# '…단순노무용역 적용의 88.25% 조항은 적용하지 않습니다' 처럼 적용 배제를 밝힌
# 문장은 세부유형 표지가 아닙니다.
_SIMPLE_LABOR_APPLIED_NEGATION = re.compile(r"적용하지않|적용되지않|미적용|적용제외")
# 인천 공고문이 '입찰가격 평가 및 신인도 평가 시 단순노무용역 해당 배점기준 적용'처럼
# 일반용역 행 배점에 단순노무 단서를 붙이는 문장입니다. '단순노무용역 기준 적용'도
# 같은 뜻으로 읽고, 적용 배제 문장은 제외합니다.
_INCHEON_SIMPLE_LABOR_CLAUSE = re.compile(
    "단순노무용역[\u2019'\"\u201d]?(?:해당)?(?:배점기준|기준)?적용"
)
_INCHEON_REGION_NAME = "인천광역시"
_ULSAN_REGION_NAME = "울산광역시"
_SEOUL_REGION_NAME = "서울특별시"
_INCHEON_OLD_EFFECTIVE_DATE = "2024-12-04"
_INCHEON_CURRENT_EFFECTIVE_DATE = "2025-12-24"
_INCHEON_OLD_EDITION = re.compile(r"제484호|2024\.12\.04\.?시행")
_INCHEON_CURRENT_EDITION = re.compile(r"제488호|2025\.12\.24\.?시행")
# 경상북도는 예규 제1571호(시행 2026-01-08)가 제1568호(시행 2024-12-12)를 대체하면서
# 별표 번호가 가리키는 세부유형까지 바뀌었습니다. 공고일로 판본을 먼저 정하고(제1571호
# 인용은 현행 판), 그 판본의 별표 번호 체계로 세부유형을 읽어야 다른 판의 키가 붙지
# 않습니다. 1568 판 공고가 최신판 별표 번호로 해석되던 문제를 여기서 막습니다.
_GB_REGION_NAME = "경상북도"
_GB_OLD_EFFECTIVE_DATE = "2024-12-12"
_GB_CURRENT_EFFECTIVE_DATE = "2026-01-08"
_GB_CURRENT_EDITION_NUMBER = 1571
# 예규 번호는 '예규 제1568호'·'경상북도예규 제1568호'처럼 예규 표기 뒤에 붙습니다.
_GB_EDITION_CITATION = re.compile(r"예규\s*제?\s*(\d{3,4})\s*호")
# 판본별 별표 번호가 가리키는 세부유형입니다. 1568 판은 별표 1 일반·2 단순노무·3 정보통신·
# 4 폐기물이고, 1571 판은 별표 1 단순노무·2 소프트웨어·3 폐기물·4 기타일반입니다
# (.cache/s2/annex_edition_comparison_20261208.md 2.1절, _SRC_GB·_SRC_GB_20241212).
# 1568 판 별표 3 정보통신용역은 코드에서 SW 세부유형이므로 SW 규칙
# SERVC_LOCAL_GB_20241212_ATTACH_03 이 이 별표를 받습니다.
_GB_ANNEX_SERVICE_TYPES: dict[str, dict[str, str]] = {
    _GB_OLD_EFFECTIVE_DATE: {"1": "GENERAL", "2": "SIMPLE_LABOR", "3": "SW", "4": "WASTE"},
    _GB_CURRENT_EFFECTIVE_DATE: {"1": "SIMPLE_LABOR", "2": "SW", "3": "WASTE", "4": "GENERAL"},
}

# 경기도는 예규 제744호(시행 2025-01-14)·제748호(2025-08-08) 판본이 있고, 제751호
# (2026-04-15)는 748 판과 별표 번호·값이 같아 748 판 규칙을 그대로 씁니다. 744 판은 별표
# 1-5 가 기타 일반용역이고 보험용역이 없으며, 748 판은 별표 1-5 보험·1-6 기타 일반용역
# 입니다. 두 판은 별표 1-1~1-4 의 번호와 값이 같으므로, 공고일만으로 판본을 가르면 값이
# 같은 규칙 사이에서 운영 저장 키가 바뀝니다. 그래서 744 판 규칙은 공고일로 고르지 않고,
# 공고 문서가 예규 제744호를 적용 기준으로 명시 인용할 때만 그 인용에 붙은 별표 번호로
# 고릅니다(코디네이터 결정 2026-12-08). 별표 번호가 실제로 달라지는 것은 744 판 별표
# 1-5(기타 일반용역)와 748 판 별표 1-6(같은 세부유형)뿐입니다.
_GG_REGION_NAME = "경기도"
_GG_748_GENERAL_RULE_ID = "SERVC_LOCAL_GG_20250808_ATTACH_1_6"
_GG_748_INSURANCE_RULE_ID = "SERVC_LOCAL_GG_20250808_ATTACH_1_5"
# 문서가 적용 기준으로 인용한 제744호 표기입니다. 판본 개정 이력 줄
# ('(일부개정) 2025-01-14 예규 제 744호')은 744 판 적용 근거가 아니므로 뺍니다. 지침
# 전문을 붙여 넣은 공고가 개정 이력만으로 744 판으로 판정되지 않게 하는 장치입니다.
_GG_744_CITATION = re.compile(r"제\s*744\s*호")
# 문서가 적용 기준으로 인용한 제751호 표기입니다. 개정 이력 줄 제외 규칙은 744호와
# 같습니다(751 판 별표 값은 748 판과 같아 공고일만으로 판본을 가르지 않음).
_GG_751_CITATION = re.compile(r"제\s*751\s*호")
_GG_EDITION_HISTORY = re.compile(r"일부개정|\(제정\)|제정\s*\)")
# 규칙 ID 의 `_ATTACH_nn` 접미가 원문 별표 번호가 아닌 규칙입니다. 대전 `ATTACH_01` 은
# 별표 1 이 아니라 별표 1-1(단순노무)·1-2(소프트웨어)·1-3(폐기물)·1-4(기타일반)를 묶은
# 내부 버킷이므로 별표표에서 뺍니다.
_LOCAL_INTERNAL_BUCKET_RULES = frozenset(
    {
        "SERVC_LOCAL_DAEJEON_20240120_ATTACH_01",
        "SERVC_LOCAL_DAEJEON_20260101_ATTACH_01",
    }
)
# 설명·규칙 ID 에서 읽히지 않는 원문 별표 번호를 규칙별로 선언합니다. 값은 `_annex_token`
# 표기('1-6'·'2')이고, 하위표(1-1-4·4-1-4·5-1-4)와 절 번호(별표 1 5절)는 상위 별표로,
# 별표 안의 단순노무 행은 그 별표 번호로 정규화했습니다
# (docs/analysis/local_annex_edition_mapping_audit_20261208.md 4.1·4.2절).
_LOCAL_RULE_ANNEX_NUMBERS: dict[str, str] = {
    # 전북특별자치도 단순노무는 별표 2 입니다(설명 '별표 1' 정정).
    "SERVC_LOCAL_JEONBUK_20240118_SIMPLE_LABOR": "2",
    # 대전광역시 2024 폐기물은 별표 1-3, 단순노무는 별표 1-1 입니다.
    "SERVC_LOCAL_DAEJEON_20240120_ATTACH_1_3": "1-3",
    "SERVC_LOCAL_DAEJEON_20240120_SIMPLE_LABOR": "1-1",
    "SERVC_LOCAL_DAEJEON_20260101_SIMPLE_LABOR": "1-1",
    # 전라남도 하위표 1-1-4·4-1-4·5-1-4 는 별표 1·4·5 의 입찰가격표입니다.
    "SERVC_LOCAL_JEONNAM_20230302_ATTACH_1_1_4": "1",
    "SERVC_LOCAL_JEONNAM_20230302_ATTACH_4_1_4": "4",
    "SERVC_LOCAL_JEONNAM_20230302_ATTACH_5_1_4": "5",
}
_LOCAL_SERVICE_MARKERS: tuple[tuple[str, str], ...] = (
    ("생활폐기물", "WASTE_HOUSEHOLD"),
    ("청사관리", "BUILDING_MANAGEMENT"),
    ("단순노무", "SIMPLE_LABOR"),
    ("폐기물", "WASTE"),
    ("시설분야", "FACILITY"),
    ("보험용역", "INSURANCE"),
    ("여객", "LAND_TRANSPORT"),
    ("화물", "LAND_TRANSPORT"),
    ("육상운송", "LAND_TRANSPORT"),
    ("소프트웨어", "SW"),
    ("수리·점검", "REPAIR_INSPECTION"),
    ("수리점검", "REPAIR_INSPECTION"),
    ("임대차", "LEASE"),
    ("수요기관지정형", "DEMAND_AGENCY"),
    ("어장", "FISHERY_CLEANUP"),
    ("기타일반", "GENERAL"),
)
# '정보통신'은 부분문자열로 대조하면 정보통신공사·정보통신망·정보통신부 같은 다른
# 업종·기관 낱말까지 SW 세부유형으로 잡습니다. 용역 표기와 붙은 형태만 SW 로 봅니다.
_ICT_SERVICE_MARKER = re.compile(r"정보통신\s*(?:용역|\(?\s*SW\s*\)?|소프트웨어)")
# 광주광역시 별표 1-1 과 대전광역시 별표 6 은 청소·시설물경비·시설물관리용역을 한
# 이름으로 묶어 인쇄합니다. 이 표기는 '단순노무' 낱말 없이 세부유형을 밝히므로, 시·도
# 일반용역 기준 인용 문장에서 단순노무 별표를 고르는 표지로 씁니다. 세 낱말이 구분자와
# 함께 붙은 형태만 읽고, 가운뎃점은 U+00B7·U+318D·U+30FB(・)와 쉼표를 모두 받습니다.
_SIMPLE_LABOR_SERVICE_MARKER = re.compile(r"청소[,·ㆍ・]시설물경비[,·ㆍ・]시설물관리")
# '단순노무 외'처럼 별표 번호 없이 일반용역만 가리키는 문장에서 후보가 되는 세부유형입니다.
# 보험·시설분야·수리점검처럼 고유 표기로 따로 인용하는 유형은 후보에서 뺍니다.
_GENERIC_SERVICE_TYPES = frozenset({"GENERAL", "WASTE", "WASTE_HOUSEHOLD", "LAND_TRANSPORT", "SW"})
# 대전광역시·경상북도는 일반용역 후보가 단순노무와 기타 일반 두 갈래로 갈려, 별표·세부
# 유형 표기가 없는 인용만으로는 어느 쪽인지 정할 수 없습니다. 두 지역만 공고명 낱말로
# 세부유형을 보충합니다(docs/analysis/core4_djgb_keyword_map_20261212.md 6.3절).
# 낱말 목록은 조사 문서의 판정표에서 확정한 업무만 싣고, 한 낱말이 두 묶음에 걸치거나
# 원문 낱말이 아니면 확정하지 않습니다. 본문의 용역내용·업무개요 문장은 업무 범위 소개라
# 근거로 쓰지 않습니다(_local_work_context).
_LOCAL_WORD_RULES: dict[str, dict[str, tuple[str, ...]]] = {
    "대전광역시": {
        "SIMPLE_LABOR": (
            "청소",
            "청결",
            "미화",
            "실내공기정화",
            "시설물경비",
            "시설물관리",
            "시설관리",
            "청사관리",
            "건물관리",
            "경비",
            "경호",
            "방호",
            "순찰",
            "주차관리",
            "주차장관리",
        ),
        "GENERAL": (
            "파견",
            "인력공급",
            "인력파견",
            "직업소개",
            "취업지원",
            "고용지원",
            "행사",
            "검침",
            "컨설팅",
            "통역",
            "번역",
        ),
    },
    "경상북도": {
        # 원가계산서 단순노무종사원 노임단가 조건을 함께 확인한 뒤에만 씁니다.
        "SIMPLE_LABOR": ("청소", "미화", "검침", "단순경비", "행사보조", "인력지원"),
        "GENERAL": (
            "파견",
            "직업소개",
            "시설물관리",
            "시설물경비",
            "방역",
            "소독",
            "행사기획",
            "컨설팅",
        ),
    },
}
# 한 낱말이 두 묶음 사이에서 갈리는 표기입니다. 이 표기가 있으면 업무 낱말 폴백을 쓰지
# 않습니다. 대전의 '방역·소독'은 청소에 부수한 방제인지 독립 용역인지, '보안'은 건물
# 경비인지 정보보안 유지보수인지 원문만으로 정할 수 없습니다. 경북의 '경비시스템'과
# '시설물경비'는 단순경비(별표 1)와 시설물경비(별표 4)의 경계라 확정하지 않습니다.
_LOCAL_WORD_CONFLICTS: dict[str, tuple[str, ...]] = {
    "대전광역시": ("방역", "소독", "보안"),
    "경상북도": ("경비시스템", "시설물경비"),
}
# 공고명 앞에 붙는 발주기관 이름입니다. '대전시설관리공단'처럼 기관명에 업무 낱말이
# 들어 있으면 공고 업무로 오인하므로, 기관 표기를 먼저 지우고 비교합니다.
_LOCAL_ISSUER_NAME = re.compile(
    r"\(재\)|\(주\)|㈜"
    r"|[가-힣]{0,12}(?:공단|공사|시청|구청|군청|도청|교육청|사업소|출장소|재단|진흥원|협회|조합)"
)
# 경상북도 단순노무는 원문 제2조 3이 '원가계산서에 단순노무종사원 노임단가를 인건비
# 기준단가로 적용하는 용역'이라는 산정 조건을 함께 요구합니다. 이 조건이 없으면 청소
# 제목이어도 별표 4 기타 일반용역이므로, 업무 낱말만으로 단순노무를 확정하지 않습니다.
_SIMPLE_LABOR_COST_BASIS = re.compile(
    r"단순노무종사원[^.]{0,40}노임단가|노임단가[^.]{0,40}단순노무종사원"
)
# 판본 시행일 전에는 그 판본의 별표 번호를 재사용하지 않습니다. 경북 예규 제1571호
# (시행 2026-01-08)와 제1568호는 별표 4가 각각 기타 일반용역·폐기물이라, 공고일이
# 시행 전이면 업무 낱말 폴백을 적용하지 않습니다(같은 문서 6.4절).
_LOCAL_WORD_FALLBACK_EDITION_GUARDS: dict[str, str] = {_GB_REGION_NAME: _GB_CURRENT_EFFECTIVE_DATE}
# '단순노무 외'·'단순노무외'·'단순노무 이외'는 단순노무가 아닌 일반용역을 가리킵니다.
# 이 표기를 '단순노무'로 읽으면 시·도 일반용역 별표 대신 단순노무 별표가 붙습니다.
# '단순노무용역은 제외합니다'·'단순노무, 청소, 경비 등은 제외'처럼 업무 범위에서
# 단순노무를 빼는 서술도 같은 뜻이므로 제외 표기로 읽습니다. 다만 실적 인정 범위를
# 열거한 '(내부의 단순노무, 청소, 주차관리, 경비 등은 제외]'처럼 제외가 서술어로
# 끝나지 않는 괄호 안 열거는 적용 세부유형 제외가 아니므로 잡지 않습니다.
_SIMPLE_LABOR_EXCLUSION = re.compile(
    r"단순노무\s*(?:용역)?\s*(?:은|는|이|가|을|를|의)?\s*(?:이외|외)"
    r"|단순노무\s*(?:용역)?\s*(?:은|는|이|가|을|를|의)?\s*제외"
    r"(?:합니다|한다|됩니다|된다|입니다|하며|하고|한|되는|\.|$)"
    r"|단순노무\s*[,·/][^.]{0,30}?제외"
    r"(?:합니다|한다|됩니다|된다|입니다|하며|하고|한|되는|\.|$)"
)
# 같은 문장에서 단순노무와 단순노무 외를 나란히 인용하면(예: '단순노무 및 단순노무 외')
# 어느 별표를 적용하는지 확정하지 않습니다. 실적 인정 범위에서 '내부의 단순노무,
# 청소, 경비 등은 제외'처럼 업무 범위를 열거한 문장은 나란한 인용이 아닙니다.
_SIMPLE_LABOR_MIXED = re.compile(
    r"단순노무\s*(?:및|와|과|,|·|/)\s*단순노무\s*(?:이외|외|제외)"
    r"|단순노무\s*(?:이외|외|제외)\s*(?:및|와|과|,|·|/)\s*단순노무"
)
# 세부유형 자리에 '일반용역'만 적힌 문장은 기타 일반용역(GENERAL)으로 읽습니다.
# 기준 이름 자체에 들어간 '일반용역'(예: 경기도 일반용역 적격심사 세부기준)과
# 구분하려고, 문장에 별표가 하나뿐이고 그 별표 바로 뒤에 '일반용역'이 붙은 경우만
# 세부유형 표기로 인정합니다. 별표가 둘이면 어느 별표인지 확정하지 않습니다.
_LOCAL_GENERAL_AFTER_ANNEX = re.compile(
    r"별표\s*\d+(?:\s*[-\u2013~]\s*\d+)?[^가-힣0-9]{0,4}일반용역"
)


def _local_general_label(compact: str) -> bool:
    refs = {re.sub(r"\s+", "", match.group(1)) for match in _TABLE_REF.finditer(compact)}
    if len(refs) != 1:
        return False
    return _LOCAL_GENERAL_AFTER_ANNEX.search(compact) is not None


# 노무비·보험료·임금 같은 원가 항목 옆에 붙은 '단순노무'는 적용 세부유형 표기가
# 아닙니다. 경기처럼 단순노무(1-1)와 기타일반(1-6)이 함께 등록된 지역에서 일반용역
# 공고가 원가 조항의 '단순노무'를 적용 유형으로 오인해 단순노무 별표로 고정되는 것을
# 막습니다.
_LABOR_COST_WORD = re.compile(
    r"노무비|보험료|임금|인건비|퇴직금|급여|수당|간접비|제경비"
    r"|산재보험|고용보험|국민연금|건강보험|4대보험"
)
_COST_CLAUSE_BREAK = re.compile(r"[,;。/·]")
_LABOR_COST_WINDOW = 30
# '입찰가격:단순노무용역기준적용'처럼 배점 항목의 계산식으로 붙은 표기는 적용
# 세부유형이 아닙니다.
_PRICE_ITEM_BEFORE = re.compile(r"(?:입찰가격|평점|가격점수)[:\uff1a]?$")
_PRICE_ITEM_AFTER = re.compile(r"^용역기준")
# '단순노무용역'·'단순노무용역을'처럼 용역 표기와 붙은 '단순노무'는 원가 항목이 아니라
# 세부유형 표기이므로, 뒤 창에 노무비·보험료가 있어도 마스킹하지 않습니다.
_SERVICE_FORM_AFTER = re.compile(r"^용역")
# '단순노무용역의 경우에는 기초금액 산정 시 적용된 … 보험료'는 시행규칙 제23조의2 의
# 원가 반영 조건문입니다. 2단 PDF 에서 적용 기준 문장 사이에 끼어들어도 적용 유형이
# 아닙니다.
_COST_REFLECTION_CONDITION_AFTER = re.compile(
    r"^(?:용역)?의?경우(?:에는|에|는)?(?:기초금액|예정가격)(?:의)?(?:산정|작성)시(?:에)?적용"
)


def _mask_labor_cost_simple_labor(compact: str) -> str:
    """원가·배점 항목 문맥의 '단순노무'를 세부유형 표기에서 뺍니다."""
    if "단순노무" not in compact:
        return compact
    parts: list[str] = []
    last = 0
    for match in re.finditer("단순노무", compact):
        left = _COST_CLAUSE_BREAK.split(
            compact[max(0, match.start() - _LABOR_COST_WINDOW) : match.start()]
        )[-1]
        right = _COST_CLAUSE_BREAK.split(compact[match.end() : match.end() + _LABOR_COST_WINDOW])[0]
        is_price_item = _PRICE_ITEM_BEFORE.search(left[-12:]) is not None
        is_cost_condition = _COST_REFLECTION_CONDITION_AFTER.match(compact[match.end() :])
        if not is_price_item and not is_cost_condition:
            if _SERVICE_FORM_AFTER.match(right) is not None:
                continue
            if _LABOR_COST_WORD.search(left + right) is None:
                continue
        parts.append(compact[last : match.start()])
        parts.append(" ")
        last = match.end()
    if not parts:
        return compact
    parts.append(compact[last:])
    return "".join(parts)


_LOCAL_CITATION_VERB = re.compile(
    r"적용|의하|의해|의합|의함|의거|따라|따른|따름|따릅|따랐|심사|실시|평가기준|평가근거"
)
# 기준 이름 '적격심사 세부기준'에 들어간 '심사'는 적용 어구가 아닙니다. 이름을 지우지
# 않으면 기준만 나열한 참고 규정 문장도 적용 문장으로 오인합니다. '적격심사하여'처럼
# 이름 밖에서 쓰인 '심사'는 그대로 적용 어구로 셉니다.
_LOCAL_STANDARD_NAME = re.compile(r"적격심사\s*세부(?:기준|지침)")
# 결정 어구 없이 기준 이름과 별표·세부유형만 적은 문장이라도, 낙찰자 결정·평가·입찰
# 서류 제출처럼 그 기준을 실제로 쓰는 문맥이 같은 문장에 있으면 적용 문장으로 봅니다.
# 참고 규정을 이름만 나열한 문단에는 이런 문맥 낱말이 없습니다.
_LOCAL_DECISION_CONTEXT = re.compile(r"낙찰자|결정|평가|입찰|제출|선정|계약|배점|통과점수|대상용역")


def _has_local_citation_verb(compact: str) -> bool:
    """시·도 기준 문장에 적용·준용·의거 같은 결정 어구가 있는지 봅니다.

    기준 이름 안의 '심사'는 결정 어구로 세지 않습니다. 다만 '별표1 일반용역
    적격심사세부기준'처럼 별표 바로 뒤에 일반용역 표기가 붙은 조항 인용은 기준
    이름과 별표만으로 적용 대상이 확정되므로 결정 어구 없이도 인정합니다.
    """
    scan = _LOCAL_STANDARD_NAME.sub(" ", compact)
    if _LOCAL_CITATION_VERB.search(scan) is not None:
        return True
    if "청사관리" in scan:
        # 청사관리용역 기준은 배점기준이 별표 하나뿐이라 기준 이름 인용만으로 확정합니다.
        return True
    if _local_general_label(compact):
        return True
    if scan.count("(") > scan.count(")"):
        # 줄바꿈·쪽 나눔으로 괄호 안에서 끊긴 조각은 적용 어구가 다음 조각에 있습니다.
        return True
    return _LOCAL_DECISION_CONTEXT.search(scan) is not None


_SENTENCE_SPLIT = re.compile(r"(?<=[.!?。])\s+")
# '별표 1-3.'·'제5조.'·'가.' 처럼 열거 항목을 끝내는 마침표는 문장 경계가 아닙니다.
# 여기서 자르면 같은 근거 문장의 세부유형·적용 어구가 다음 문장으로 넘어갑니다.
# 날짜('2025.01.14.', '2026. 01.08.')와 조항 번호('제2절 1.') 뒤 마침표도 마찬가지입니다.
# 여기서 자르면 같은 근거 문단의 시·도·기준 이름과 별표·세부유형이 서로 다른 문장으로
# 갈라져 인용 요건을 어느 쪽도 채우지 못합니다.
_ENUMERATION_TAIL = re.compile(
    r"(?:별표|붙임|제)\s*\d+(?:\s*[-\u2013~]\s*\d+)?\.$"
    r"|(?:^|\s)[가-하]\.$"
    r"|\d{4}\.\s*\d{1,2}\.\s*\d{1,2}\.$"
    r"|제\s*\d+\s*[절조항관장호]\s*\d+\.$"
)

# 날짜·고시번호 표기 꼬리에서 문장이 갈라지는 경우(CITE 조사 원인 A7)는 실측에서 적용
# 어구 창을 넓히는 A1 경로만으로 회복되었고, 문장을 이어 붙이면 시·도 기준 문장 구조가
# 달라져 지역 기준 키가 바뀌었습니다(대상 밖 8건). 그래서 문장 분할은 종전대로 둡니다.


def _split_sentences(display: str) -> list[str]:
    """열거 마침표에서는 자르지 않고 근거 문장을 이어서 자릅니다."""
    sentences: list[str] = []
    start = 0
    for match in _SENTENCE_SPLIT.finditer(display):
        tail = display[max(0, match.start() - 16) : match.start()]
        if _ENUMERATION_TAIL.search(tail) is not None:
            continue
        sentences.append(display[start : match.start()])
        start = match.end()
    sentences.append(display[start:])
    return sentences


@lru_cache(maxsize=1)
def _local_representative_rules() -> dict[tuple[str, str], str | None]:
    """시·도·세부유형별 최신판 규칙 ID 표를 만듭니다.

    같은 시·도·세부유형에 같은 시행일의 규칙이 여럿이면(금액 띠로 갈리는 광주 사례)
    하나를 고르지 않고 None 으로 두어 수동 평가로 남깁니다.
    """
    from src.app.services.evaluation_rules import LOCAL_RULES

    grouped: dict[tuple[str, str], list[object]] = {}
    for rule in LOCAL_RULES:
        region_name = getattr(rule, "region_name", None)
        if not region_name:
            continue
        key = (region_name, getattr(rule, "service_type", ""))
        grouped.setdefault(key, []).append(rule)
    result: dict[tuple[str, str], str | None] = {}
    for key, rules in grouped.items():
        latest = max(getattr(rule, "effective_date", "") for rule in rules)
        top = [rule for rule in rules if getattr(rule, "effective_date", "") == latest]
        result[key] = getattr(top[0], "rule_id", None) if len(top) == 1 else None
    return result


_PPS_CITATION_VERB = re.compile(r"적용|준용|의거|따라|의하|평가기준|기준은")


def _has_citation_verb(compact: str, start: int, end: int) -> bool:
    """기준 이름 앞뒤 80자 안에 적용·준용·의거 같은 결정 어구가 있는지 봅니다.

    '심사'·'평가' 처럼 기준 이름 자체와 겹치는 낱말은 결정 어구로 세지 않습니다.
    참고 규정 목록에 이름만 나열한 문장을 적용 문장으로 오인하지 않기 위해서입니다.
    """
    after = compact[end : end + 80]
    before = compact[max(0, start - 80) : start]
    return (
        _PPS_CITATION_VERB.search(after) is not None
        or _PPS_CITATION_VERB.search(before) is not None
    )


def _annex_token(value: str) -> str:
    """별표 표기를 '1-6'·'3'처럼 한 형태로 맞춥니다."""
    token = re.sub(r"\s+", "", value).replace("_", "-").replace("\u2013", "-").replace("~", "-")
    return "-".join(part.lstrip("0") or "0" for part in token.split("-"))


# 별표 번호를 '1-6'처럼 범위까지 읽습니다. PPS 별표 코드용 _TABLE_REF 는 한 자리
# 번호만 읽으므로 시·도 별표 표에는 이 정규식을 따로 씁니다.
_LOCAL_ANNEX_REF = re.compile(r"별표\s*(\d+(?:\s*[-\u2013~]\s*\d+)?)")
_ANNEX_IN_DESCRIPTION = re.compile(r"별표\s*(\d+(?:\s*[-\u2013~]\s*\d+)?)")
_ANNEX_IN_RULE_ID = re.compile(r"_ATTACH_(\d+(?:_\d+)?)")


@lru_cache(maxsize=1)
def _local_annex_service_types() -> dict[tuple[str, str], str | None]:
    """시·도·별표 번호별 세부유형 표를 만듭니다.

    규칙 ID 의 ATTACH 접미와 설명의 '(별표 n)' 만 읽습니다. 같은 별표 번호에
    세부유형이 둘 이상 걸리면(금액 띠로 나뉜 별표 등) 하나를 고르지 않고 None 입니다.
    감사용 선언표(_LOCAL_RULE_ANNEX_NUMBERS·_LOCAL_INTERNAL_BUCKET_RULES)는 여기서
    읽지 않습니다. 보정 메타데이터가 공고 키를 바꾸지 않게 하기 위해서입니다.
    """
    from src.app.services.evaluation_rules import LOCAL_RULES

    grouped: dict[tuple[str, str], set[str]] = {}
    for rule in LOCAL_RULES:
        region_name = getattr(rule, "region_name", None)
        service_type = getattr(rule, "service_type", "")
        rule_id = getattr(rule, "rule_id", "")
        if not region_name or not service_type:
            continue
        tokens: set[str] = set()
        tokens.update(
            match.group(1)
            for match in _ANNEX_IN_DESCRIPTION.finditer(getattr(rule, "description", ""))
        )
        id_match = _ANNEX_IN_RULE_ID.search(rule_id)
        if id_match is not None:
            tokens.add(id_match.group(1))
        for token in tokens:
            grouped.setdefault((region_name, _annex_token(token)), set()).add(service_type)
    return {key: (next(iter(types)) if len(types) == 1 else None) for key, types in grouped.items()}


def local_rule_annex_number(rule_id: str) -> str | None:
    """규칙의 원문 별표 번호를 돌려줍니다.

    선언표(`_LOCAL_RULE_ANNEX_NUMBERS`)에 있으면 그 값을 먼저 쓰고, 없으면 규칙 설명과
    규칙 ID 의 ATTACH 접미에서 읽습니다. 판정 키 선택에는 쓰지 않습니다. 별표표
    (`_local_annex_service_types`)가 설명·규칙 ID 만 읽으므로 이 값이 달라도 공고 키는
    그대로입니다.
    """
    if rule_id in _LOCAL_INTERNAL_BUCKET_RULES:
        # 내부 버킷의 ATTACH 번호는 원문 별표 번호가 아닙니다.
        return None
    declared = _LOCAL_RULE_ANNEX_NUMBERS.get(rule_id)
    if declared is not None:
        return _annex_token(declared)
    from src.app.services.evaluation_rules import LOCAL_RULES

    rule = next((item for item in LOCAL_RULES if item.rule_id == rule_id), None)
    if rule is None:
        return None
    match = _ANNEX_IN_DESCRIPTION.search(getattr(rule, "description", ""))
    if match is not None:
        return _annex_token(match.group(1))
    id_match = _ANNEX_IN_RULE_ID.search(rule_id)
    return _annex_token(id_match.group(1)) if id_match is not None else None


def local_rule_is_internal_annex_bucket(rule_id: str) -> bool:
    """규칙 ID 의 ATTACH 번호가 원문 별표 번호가 아닌 내부 버킷인지 봅니다."""
    return rule_id in _LOCAL_INTERNAL_BUCKET_RULES


def _single_annex_service_type(compact: str) -> str | None:
    """문장에 별표가 하나뿐이면 그 시·도에서 그 별표가 가리키는 세부유형을 줍니다."""
    region_name = _local_region_name(compact)
    tokens = {_annex_token(match.group(1)) for match in _LOCAL_ANNEX_REF.finditer(compact)}
    if region_name is None or len(tokens) != 1:
        return None
    return _local_annex_service_types().get((region_name, next(iter(tokens))))


# 레지스트리 별표 매핑이 원문과 어긋나는 시·도·별표입니다. 인천 별표1 은 원문이
# 단순노무 적용을 명시하지만 레지스트리가 GENERAL 로만 매핑해, 교차 검증에 쓰면
# 옳은 단순노무 키를 지웁니다. 이런 매핑 오차가 확인된 자리는 교차 검증에서 뺍니다.
_ANNEX_MAPPING_ERRORS = frozenset({("인천광역시", "1")})


def _annex_contradicts_service_type(compact: str, service_type: str) -> bool:
    """문장의 별표 번호가 레지스트리에서 다른 세부유형 하나를 가리키는지 봅니다.

    단순노무 제외 표기로 일반용역을 고른 문장('별표1-1 … 단순노무용역은 제외')은
    제외 표기만 보고 키를 내면 그 별표와 어긋난 키가 됩니다. 별표가 하나이고 그
    별표가 한 세부유형으로만 매핑될 때만 충돌로 보고, 다중 유형(None)이나 매핑
    오차가 알려진 자리는 종전 동작을 둡니다.
    """
    region_name = _local_region_name(compact)
    tokens = {_annex_token(match.group(1)) for match in _LOCAL_ANNEX_REF.finditer(compact)}
    if region_name is None or len(tokens) != 1:
        return False
    token = next(iter(tokens))
    if (region_name, token) in _ANNEX_MAPPING_ERRORS:
        return False
    annex_type = _local_annex_service_types().get((region_name, token))
    return annex_type is not None and annex_type != service_type


def _local_service_type(compact: str) -> str | None:
    """한 문장에서 시·도 별표 세부유형을 하나로 정합니다. 둘 이상이면 None 입니다.

    '단순노무 외'·'단순노무외'처럼 단순노무를 제외한다고 적은 문장은 단순노무 별표가
    아니라 일반용역(단순노무 외) 별표를 가리킵니다. 같은 문장에 단순노무 표기와
    제외 표기가 함께 있으면 어느 별표인지 확정하지 않고 None 입니다.

    노무비·보험료·임금 문맥의 '단순노무'는 원가 항목이므로 별표 유무와 관계없이 적용
    세부유형 표기에서 뺍니다. 원가 항목만 남아 세부유형 낱말이 없으면, 별표 번호가
    하나뿐일 때 그 별표가 가리키는 세부유형을 씁니다(별표 번호 우선). 단순노무 제외
    표기로 일반용역을 고른 문장은 그 별표가 레지스트리에서 다른 세부유형 하나로
    매핑되면 키를 내지 않습니다(_annex_contradicts_service_type).
    """
    excluded_simple = _SIMPLE_LABOR_EXCLUSION.search(compact) is not None
    mixed_simple = excluded_simple and _SIMPLE_LABOR_MIXED.search(compact) is not None
    if "생활폐기물" in compact:
        # 생활폐기물 조항 이름을 적었어도 별표 번호와 행 이름(단순노무 외)이 함께
        # 일반용역 별표를 가리키면 그 별표를 따릅니다.
        if (
            excluded_simple
            and not mixed_simple
            and _single_annex_service_type(compact) == "GENERAL"
        ):
            return "GENERAL"
        return "WASTE_HOUSEHOLD"
    if mixed_simple:
        return None
    # 제외 표기가 있으면 같은 문장의 다른 '단순노무' 언급은 업무 범위 열거(예:
    # '내부의 단순노무, 청소, 경비 등은 제외')일 뿐 두 번째 세부유형이 아닙니다.
    scan = re.sub(r"단순노무", " ", compact) if excluded_simple else compact
    masked = _mask_labor_cost_simple_labor(scan)
    removed_labor_cost = masked != scan
    scan = masked
    found: list[str] = []
    for marker, service_type in _LOCAL_SERVICE_MARKERS:
        if marker in scan and service_type not in found:
            found.append(service_type)
    if _SIMPLE_LABOR_SERVICE_MARKER.search(scan) is not None and "SIMPLE_LABOR" not in found:
        found.append("SIMPLE_LABOR")
    if _ICT_SERVICE_MARKER.search(scan) is not None and "SW" not in found:
        found.append("SW")
    if len(found) == 1:
        return found[0]
    if found:
        return None
    if excluded_simple:
        if _annex_contradicts_service_type(compact, "GENERAL"):
            return None
        return "GENERAL"
    if removed_labor_cost:
        annex_type = _single_annex_service_type(compact)
        if annex_type is not None:
            return annex_type
    if _local_general_label(compact):
        return "GENERAL"
    return None


def _states_simple_labor_applied(compact: str) -> bool:
    """한 문장이 단순노무용역 적용을 밝히는지 봅니다.

    '(단순노무용역 적용)', '단순노무용역 적용', '단순노무에 의한 용역에 의합니다'
    처럼 적용 사실을 적은 형태만 읽습니다. '단순노무 외'·'단순노무 제외' 같은
    제외 표기와 '…조항은 적용하지 않습니다'처럼 적용을 배제한 문장은 읽지
    않습니다(인천테크노파크 공고 5번).
    """
    if "단순노무" not in compact:
        return False
    if _SIMPLE_LABOR_EXCLUSION.search(compact) is not None:
        return False
    for match in _SIMPLE_LABOR_APPLIED.finditer(compact):
        if _SIMPLE_LABOR_APPLIED_NEGATION.search(compact[match.end() : match.end() + 80]) is None:
            return True
    return False


@dataclass(frozen=True)
class _LocalEdition:
    """시·도 세부유형 규칙의 판본 하나. 효력 구간은 시행일 이상, 폐지일 미만입니다."""

    effective_date: str
    superseded_date: str | None
    rule_id: str

    def applies_on(self, day: date) -> bool:
        return date.fromisoformat(self.effective_date) <= day and (
            self.superseded_date is None or day < date.fromisoformat(self.superseded_date)
        )


@lru_cache(maxsize=1)
def _local_rule_editions() -> dict[tuple[str, str], tuple[_LocalEdition, ...]]:
    """시·도·세부유형별로 등록된 판본을 시행일 순으로 모읍니다.

    같은 시행일에 서로 다른 규칙 ID 가 둘 이상이면(금액 띠로 갈리는 지역) 한
    판을 고르지 않고 뺍니다.
    """
    from src.app.services.evaluation_rules import LOCAL_RULES

    grouped: dict[tuple[str, str], dict[str, str | None]] = {}
    superseded: dict[tuple[str, str, str], str | None] = {}
    for rule in LOCAL_RULES:
        region_name = getattr(rule, "region_name", None)
        service_type = getattr(rule, "service_type", "")
        effective_date = getattr(rule, "effective_date", "")
        rule_id = getattr(rule, "rule_id", "")
        if not region_name or not service_type or not effective_date or not rule_id:
            continue
        by_date = grouped.setdefault((region_name, service_type), {})
        if effective_date in by_date and by_date[effective_date] != rule_id:
            by_date[effective_date] = None
        else:
            by_date[effective_date] = rule_id
            superseded[(region_name, service_type, effective_date)] = getattr(
                rule, "superseded_date", None
            )
    editions: dict[tuple[str, str], tuple[_LocalEdition, ...]] = {}
    for key, by_date in grouped.items():
        editions[key] = tuple(
            _LocalEdition(effective_date, superseded.get((*key, effective_date)), rule_id)
            for effective_date, rule_id in sorted(by_date.items())
            if rule_id
        )
    return editions


def _gg_744_rule_by_service_type() -> dict[str, str]:
    """744 판 규칙 ID 를 세부유형으로 찾습니다(748 판과 별도 표로 등록)."""
    from src.app.services.evaluation_rules_local import GG_744_RULES

    return {rule.service_type: rule.rule_id for rule in GG_744_RULES}


def _gg_744_cited_annexes(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
) -> set[str] | None:
    """문서가 적용 기준으로 인용한 제744호 문장의 별표 번호를 모읍니다.

    판본 개정 이력 줄은 인용 근거가 아니므로 뺍니다. 제744호를 인용한 문장이 하나도
    없으면 None 입니다.
    """
    cited: set[str] = set()
    found = False
    for _segment, text in prepared:
        for sentence in _local_sentences(text):
            if not _GG_744_CITATION.search(sentence):
                continue
            if _GG_EDITION_HISTORY.search(sentence):
                continue
            found = True
            cited.update(
                _annex_token(match.group(1)) for match in _LOCAL_ANNEX_REF.finditer(sentence)
            )
    return cited if found else None


def _gg_744_general_annex_cited(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
) -> bool:
    """제744호를 적용 기준으로 인용한 문장이 별표 1-5 를 기타 일반용역으로 가리키는지 봅니다.

    744 판에는 보험용역 별표가 없습니다. 공고문이 '제744호 ... 별표1-5 보험용역'처럼
    보험용역을 함께 적으면 744 판 별표 1-5 로 바꾸지 않고 748 판 보험용역 규칙을
    남깁니다(보험용역 별표 신설 전 판본을 인용한 관행 표기).
    """
    for _segment, text in prepared:
        for sentence in _local_sentences(text):
            if not _GG_744_CITATION.search(sentence):
                continue
            if _GG_EDITION_HISTORY.search(sentence):
                continue
            annexes = {
                _annex_token(match.group(1)) for match in _LOCAL_ANNEX_REF.finditer(sentence)
            }
            if "1-5" in annexes and "보험" not in sentence:
                return True
    return False


def _gg_751_rule_by_annex() -> dict[str, str]:
    """751 판 규칙 ID 를 원문 별표 번호로 찾습니다(별표 1-1 하나).

    751 판은 LOCAL_RULES 밖의 인용 전용 표라 `local_rule_annex_number` 가 레지스트리를
    찾지 못하므로, 이 표의 설명·규칙 ID 에서 별표 번호를 직접 읽습니다.
    """
    from src.app.services.evaluation_rules_local import GG_751_RULES

    table: dict[str, str] = {}
    for rule in GG_751_RULES:
        match = _ANNEX_IN_DESCRIPTION.search(getattr(rule, "description", ""))
        if match is None:
            match = _ANNEX_IN_RULE_ID.search(rule.rule_id)
        if match is not None:
            table[_annex_token(match.group(1))] = rule.rule_id
    return table


# 인용이 PDF 쪽 경계에서 '예규 제' / '751호(2026. 4. 15.)'로 끊긴 문서를 잇습니다.
# 두 조각이 같은 첨부 파일 안에서 이어질 때만 보고, 개정 이력·서식·발령 행은 뺍니다.
_GG_OPEN_EDITION_TAIL = re.compile(r"(?:예규|공고|고시)제$")
_GG_OPEN_EDITION_HEAD = re.compile(r"^\d{1,4}호")


def _gg_751_split_citation_annexes(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
) -> set[str]:
    """첨부 쪽 경계에서 끊긴 제751호 인용의 별표 번호를 모읍니다."""
    cited: set[str] = set()
    for (segment, text), (next_segment, next_text) in pairwise(prepared):
        if segment.file_name != next_segment.file_name:
            continue
        if _GG_OPEN_EDITION_TAIL.search(text.compact) is None:
            continue
        if _GG_OPEN_EDITION_HEAD.match(next_text.compact) is None:
            continue
        window = text.compact[-160:] + next_text.compact[:240]
        if _GG_751_CITATION.search(window) is None:
            continue
        if _GG_EDITION_HISTORY.search(window) is not None:
            continue
        if _is_attached_document_row(window):
            continue
        cited.update(_annex_token(match.group(1)) for match in _LOCAL_ANNEX_REF.finditer(window))
    return cited


def _gg_751_fallback_rule_key(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
) -> str | None:
    """문서가 적용 기준으로 인용한 제751호 별표 1-1 의 751 판 규칙 키를 줍니다.

    다른 경로가 키를 하나도 내지 못한 문서에서만 씁니다. 판본 개정 이력·부칙·서식 행은
    인용 근거가 아니므로 빼고, 인용 문장이 가리킨 별표가 정확히 하나일 때만 그 별표의
    751 판 규칙을 씁니다. 값이 같은 748 판 키를 유지해야 하는 공고(공고일만 2026-04-15
    이후인 문서)는 이 경로에 오지 않습니다.
    """
    cited: set[str] = set()
    for _segment, text in prepared:
        for sentence in _local_sentences(text):
            if _GG_751_CITATION.search(sentence) is None:
                continue
            if _GG_EDITION_HISTORY.search(sentence) is not None:
                continue
            if _is_attached_document_row(sentence):
                continue
            cited.update(
                _annex_token(match.group(1)) for match in _LOCAL_ANNEX_REF.finditer(sentence)
            )
    # 인용 문장이 한 첨부 안에서 끊긴 경우에만 문서 전체 순서로 다시 잇습니다.
    cited = cited or _gg_751_split_citation_annexes(prepared)
    if len(cited) != 1:
        return None
    return _gg_751_rule_by_annex().get(next(iter(cited)))


def _gg_744_cited_key(
    key: str | None,
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
) -> str | None:
    """문서가 제744호를 명시 인용할 때만 744 판 규칙 키로 바꿉니다.

    744 판과 748 판은 별표 1-1~1-4 의 번호와 값이 같아 공고일만으로 판본을 가르면
    운영 저장 키만 바뀝니다. 그래서 공고일로는 744 판을 고르지 않고, 문서가 예규
    제744호를 적용 기준으로 인용하면서 별표 1-5 를 기타 일반용역으로 가리킬 때만 744
    판 별표 1-5(기타 일반용역) 규칙으로 바꿉니다. 748 판에서 같은 세부유형은 별표
    1-6 이므로 그 키도 744 판 별표 1-5 로 맞춥니다. 보험용역은 744 판에 별표가 없어
    748 판 보험용역 키를 남기고, 별표 번호가 같은 나머지 세부유형과 경기도가 아닌 키도
    그대로 둡니다.
    """
    if key is None or not str(key).startswith("SERVC_LOCAL_GG_"):
        return key
    if _gg_744_cited_annexes(prepared) is None:
        return key
    general = _gg_744_rule_by_service_type().get("GENERAL")
    if general is None:
        return key
    if key == _GG_748_GENERAL_RULE_ID:
        return general
    if key == _GG_748_INSURANCE_RULE_ID and _gg_744_general_annex_cited(prepared):
        # 별표 1-5 를 세부유형 없이 적은 인용은 744 판에서 기타 일반용역입니다.
        return general
    return key


def _gg_744_verdict(
    verdict: ReclassVerdict,
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
) -> ReclassVerdict:
    """판정에 실린 경기도 키를 문서가 제744호를 명시 인용할 때만 744 판 키로 맞춥니다."""
    mapped = _gg_744_cited_key(verdict.rule_key, prepared)
    return verdict if mapped == verdict.rule_key else replace(verdict, rule_key=mapped)


def _incheon_annex_editions(service_type: str) -> tuple[_LocalEdition, ...]:
    """인천 별표 하나의 시행 구간을 시행일 순으로 냅니다.

    별표 2 폐기물처리용역은 예규 제488호(시행 2025-12-24) 판의 값이 제484호 판과
    같아 규칙 ID 를 새로 만들지 않았습니다. 그 판의 시행 구간은
    evaluation_rules_local 의 메타데이터에서 읽어 같은 규칙 ID 에 잇습니다.
    """
    if service_type == "WASTE":
        from src.app.services.evaluation_rules_local import (
            INCHEON_WASTE_EDITION_INTERVALS,
            INCHEON_WASTE_RULE_ID,
        )

        return tuple(
            _LocalEdition(effective_date, superseded_date, INCHEON_WASTE_RULE_ID)
            for effective_date, superseded_date in INCHEON_WASTE_EDITION_INTERVALS
        )
    return _local_rule_editions().get((_INCHEON_REGION_NAME, service_type), ())


def _incheon_edition(
    text: _NormalizedText,
    service_type: str,
    notice_date: date | None = None,
) -> _LocalEdition | None:
    """인천 별표의 판본을 인용 예규 번호와 공고일로 고릅니다.

    명시 인용이 우선입니다. 제488호(현행)를 인용하면 현행 판을, 제484호만 인용하면
    구판을 고릅니다. 두 번호가 함께 나오면 현행 인용을 우선합니다. 인용 번호가
    없으면 공고일이 효력 구간에 드는 판본을 고르고, 공고일도 없으면 현행 판을
    고릅니다. 공고일이 첫 판 시행일보다 앞서면 판본을 확정하지 않고 None 입니다.
    """
    editions = _incheon_annex_editions(service_type)
    if not editions:
        return None
    compact = text.compact
    cites_old = _INCHEON_OLD_EDITION.search(compact) is not None
    cites_current = _INCHEON_CURRENT_EDITION.search(compact) is not None
    if cites_current:
        return next(
            (
                edition
                for edition in editions
                if edition.effective_date == _INCHEON_CURRENT_EFFECTIVE_DATE
            ),
            editions[-1],
        )
    if cites_old:
        return next(
            (
                edition
                for edition in editions
                if edition.effective_date == _INCHEON_OLD_EFFECTIVE_DATE
            ),
            None,
        )
    if notice_date is not None:
        in_effect = [edition for edition in editions if edition.applies_on(notice_date)]
        return in_effect[-1] if in_effect else None
    return editions[-1]


def _incheon_simple_labor_key(
    text: _NormalizedText,
    general_key: str,
    notice_date: date | None = None,
) -> str | None:
    """인천 일반용역 키를 인용 예규 판이나 공고일 기준 판본의 단순노무 키로 바꿉니다.

    인용 문장에 제484호(2024.12.04 시행)가 적혀 있으면 구판 단순노무 규칙을,
    제488호(2025.12.24 시행)를 인용하면 현행 단순노무 규칙을 고릅니다. 인용
    예규 번호가 없으면 공고일이 효력 구간에 드는 판본을 고르고, 공고일도 없으면
    종전처럼 현행 판을 고릅니다. 인천 외 시·도나 일반용역이 아닌 키는 바꾸지
    않습니다.
    """
    from src.app.services.evaluation_rules import LOCAL_RULES

    general = next((rule for rule in LOCAL_RULES if rule.rule_id == general_key), None)
    if general is None:
        return None
    if getattr(general, "region_name", None) != _INCHEON_REGION_NAME:
        return None
    if getattr(general, "service_type", "") != "GENERAL":
        return None
    edition = _incheon_edition(text, "SIMPLE_LABOR", notice_date)
    return edition.rule_id if edition is not None else None


def _incheon_split_simple_labor_key(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
    notice_date: date | None,
) -> str | None:
    """인천 484호 별표 1 인용이 발령일에서 끊긴 문서의 단순노무 판본 키를 줍니다.

    공고문이 '인천광역시 일반용역 적격심사 세부기준(인천광역시 예규 제484호, 2024.
    11. 18.) 별표 1 …'처럼 발령일 중간에서 문장이 끊기고, 입찰가격·신인도에
    단순노무용역 배점기준을 적용한다고 밝힌 경우에만 씁니다. 다른 경로가 키를 내지
    못한 문서의 마지막 수단이며, 484호 인용과 단순노무 단서를 함께 확인하므로
    488호 인용 공고나 단서가 없는 공고의 종전 키를 바꾸지 않습니다.
    """
    if notice_date is None:
        return None
    general_key = _local_edition_effective_rule_key(_INCHEON_REGION_NAME, "GENERAL", notice_date)
    if general_key is None:
        return None
    states_applied = False
    for _segment, text in prepared:
        for sentence in _local_sentences(text):
            if "입찰가격" not in sentence or "신인도" not in sentence:
                continue
            for match in _INCHEON_SIMPLE_LABOR_CLAUSE.finditer(sentence):
                if (
                    _SIMPLE_LABOR_APPLIED_NEGATION.search(sentence[match.end() : match.end() + 80])
                    is None
                ):
                    states_applied = True
                    break
            if states_applied:
                break
        if states_applied:
            break
    if not states_applied:
        return None
    for _segment, text in prepared:
        sentences = _local_sentences(text)
        for index, compact in enumerate(sentences):
            if _INCHEON_OLD_EDITION.search(compact) is None:
                continue
            if _INCHEON_OPEN_DATE_FRAGMENT.search(compact) is None:
                continue
            joined = compact
            following = index + 1
            while following < len(sentences) and following <= index + 3:
                piece = sentences[following]
                if _DATE_PIECE.match(piece) is None:
                    break
                joined += piece
                following += 1
                if _DATE_PIECE.search(joined[-4:]) is None:
                    break
            if "인천광역시" not in joined or "일반용역" not in joined:
                continue
            if "적격심사" not in joined or "세부기준" not in joined:
                continue
            annexes = {_annex_token(match.group(1)) for match in _LOCAL_ANNEX_REF.finditer(joined)}
            if annexes != {"1"}:
                continue
            key = _incheon_simple_labor_key(_normalize(joined), general_key, notice_date)
            if key is not None and _local_rule_citation_matches(joined, key):
                return key
    return None


def _incheon_edition_rule_id(
    text: _NormalizedText,
    rule_key: str,
    notice_date: date | None = None,
) -> str | None:
    """인천 규칙 키를 인용 예규 판이나 공고일 기준 판본의 같은 세부유형 키로 바꿉니다.

    일반용역·단순노무·폐기물처리용역 모두 같은 규칙으로 판본을 고릅니다. 별표 2
    폐기물처리용역은 제488호 판이 제484호와 값이 같아 두 판이 같은 규칙 ID 로
    이어집니다. 인천 외 시·도 키는 바꾸지 않고, 공고일이 첫 판 시행일보다 앞서
    판본을 확정하지 못하면 None 을 돌려 키를 그대로 둡니다.
    """
    from src.app.services.evaluation_rules import LOCAL_RULES

    rule = next((item for item in LOCAL_RULES if item.rule_id == rule_key), None)
    if rule is None or getattr(rule, "region_name", None) != _INCHEON_REGION_NAME:
        return None
    edition = _incheon_edition(text, getattr(rule, "service_type", ""), notice_date)
    return edition.rule_id if edition is not None else None


# 경상북도 판본을 확정하지 못했을 때 돌려주는 표식입니다. 호출부는 이 값이면 키를 그대로 둡니다.
_GB_UNHANDLED: object = object()


def _gb_document_edition(compacts: Sequence[str], notice_date: date | None) -> str | None:
    """공고일로 경상북도 판본 시행일을 정합니다.

    판본은 공고일이 어느 판의 효력 구간에 드는지로 정합니다. 제1571호가 시행된
    2026-01-08 이후 공고는 구판 번호를 그대로 인용해도 현행 판을 쓰고, 그 이전 공고는
    제1571호를 인용한 경우만 현행 판입니다. 공고일이 없으면 판본을 확정하지 않고 종전
    동작을 유지합니다.
    """
    if any(
        int(match.group(1)) >= _GB_CURRENT_EDITION_NUMBER
        for compact in compacts
        for match in _GB_EDITION_CITATION.finditer(compact)
    ):
        return _GB_CURRENT_EFFECTIVE_DATE
    if notice_date is None:
        return None
    return (
        _GB_CURRENT_EFFECTIVE_DATE
        if notice_date >= date.fromisoformat(_GB_CURRENT_EFFECTIVE_DATE)
        else _GB_OLD_EFFECTIVE_DATE
    )


def _gb_annex_service_type(sentences: Sequence[str], edition: str, key_type: str) -> str:
    """확정한 판본의 별표 번호 체계로 세부유형을 읽고, 못 읽으면 종전 세부유형을 씁니다.

    경상북도 기준 인용 문장(시·도·적격심사·세부기준이 함께 있는 문장)의 별표 번호를 그
    판본의 별표표에서 읽습니다. 이 키를 만든 문장이 아닌 다른 세부유형 문장과 섞이지 않도록,
    문장이 종전 키와 다른 세부유형을 직접 밝히면 그 문장은 건너뜁니다. 같은 문장의 별표
    번호와 세부유형 이름이 어긋나면(개정 뒤에도 개정 전 별표 번호를 그대로 쓰는 공고)
    공고가 직접 밝힌 이름을 씁니다. 별표 번호가 없거나 둘 이상의 세부유형이 나오면 종전
    세부유형을 그대로 씁니다.
    """
    table = _GB_ANNEX_SERVICE_TYPES.get(edition, {})
    found: set[str] = set()
    for sentence in sentences:
        if _local_region_name(sentence) != _GB_REGION_NAME:
            continue
        if "적격심사" not in sentence:
            continue
        if "세부기준" not in sentence and "세부지침" not in sentence:
            continue
        stated = _local_service_type(sentence)
        if stated is not None and stated != key_type:
            continue
        for match in _LOCAL_ANNEX_REF.finditer(sentence):
            service_type = table.get(_annex_token(match.group(1)))
            if service_type is not None:
                found.add(stated or service_type)
    if len(found) == 1:
        return next(iter(found))
    return key_type


def _gb_edition_rule_key(
    text: _NormalizedText,
    current_key: str,
    edition: str | None,
) -> object:
    """경상북도 키를 확정한 판본의 같은 세부유형 키로 바꿉니다.

    판본은 문서 전체의 인용 예규 번호나 공고일로 이미 정해 둡니다. 그 판본의 별표 번호
    체계로 세부유형을 다시 읽어 판본·세부유형이 모두 맞는 규칙 키를 냅니다. 경상북도 키가
    아니거나 판본을 확정하지 못하면 _GB_UNHANDLED 를 돌려 키를 그대로 둡니다. 그 판본에 그
    세부유형 규칙이 등록돼 있지 않으면 다른 판의 키를 대신 붙이지 않고 None 을 돌려 키를
    비웁니다.
    """
    from src.app.services.evaluation_rules import LOCAL_RULES

    current = next((rule for rule in LOCAL_RULES if rule.rule_id == current_key), None)
    if current is None or getattr(current, "region_name", None) != _GB_REGION_NAME:
        return _GB_UNHANDLED
    if edition != _GB_OLD_EFFECTIVE_DATE:
        return _GB_UNHANDLED
    service_type = _gb_annex_service_type(
        _local_sentences(text), edition, getattr(current, "service_type", "")
    )
    editions = _local_rule_editions().get((_GB_REGION_NAME, service_type), ())
    chosen = next((item for item in editions if item.effective_date == edition), None)
    return chosen.rule_id if chosen is not None else None


@dataclass(frozen=True)
class _LocalEditionScheme:
    """시·도 하나에서 공고일·인용 번호로 고를 수 있는 판본 순서입니다.

    date_order 는 시행일 오름차순이고, citations 는 (인용 패턴, 시행일) 입니다.
    service_type_fallbacks 는 그 판본에 세부유형 규칙이 없을 때 대신 볼 세부유형을
    (시행일, 세부유형, 대체 세부유형) 순서쌍으로 적습니다.
    """

    date_order: tuple[str, ...]
    citations: tuple[tuple[re.Pattern[str], str], ...] = ()
    service_type_fallbacks: tuple[tuple[str, str, str], ...] = ()


# 판본이 둘 이상 등록됐지만 종전에는 최신판만 고르던 지역입니다. 경상북도·인천은
# 각자의 판본 선택 경로가 따로 있으므로 여기에 넣지 않습니다. 인용 패턴에는 그 지역의
# 예규·공고 번호와 시행일만 넣습니다. 경상남도 공고 제2023-23호는 일반용역(2023-01-05)과
# 청사관리용역(2023-01-30) 두 문서에 함께 붙어 번호만으로 판본을 가를 수 없으므로
# 공고일 경로만 씁니다.
_LOCAL_EDITION_SCHEMES: dict[str, _LocalEditionScheme] = {
    "경상남도": _LocalEditionScheme(
        date_order=("2023-01-05", "2023-01-30", "2024-01-01"),
        # 청사관리용역 세부기준은 2023-01-30 시행이므로, 그 이전 공고는 일반용역
        # 별표 1(2023-01-05) 기준으로 평가됩니다.
        service_type_fallbacks=(("2023-01-05", "BUILDING_MANAGEMENT", "GENERAL"),),
    ),
    "광주광역시": _LocalEditionScheme(
        date_order=("2022-11-15", "2025-01-01"),
        citations=((re.compile(r"예규\s*제?\s*377\s*호"), "2022-11-15"),),
    ),
    "대구광역시": _LocalEditionScheme(
        date_order=("2022-09-30", "2026-05-11"),
        citations=(
            (re.compile(r"예규\s*제?\s*223\s*호|2022\.\s*9\.\s*30\.?\s*시행"), "2022-09-30"),
            (re.compile(r"예규\s*제?\s*238\s*호|2026\.\s*5\.\s*11\.?\s*시행"), "2026-05-11"),
        ),
    ),
    "대전광역시": _LocalEditionScheme(
        date_order=("2024-01-20", "2026-01-01"),
        citations=(
            (
                re.compile(r"공고\s*제?\s*2024-2\s*호|2024\.\s*1\.\s*20\.?\s*시행"),
                "2024-01-20",
            ),
            (
                re.compile(r"공고\s*제?\s*2025-9528\s*호|2026\.\s*1\.\s*1\.?\s*시행"),
                "2026-01-01",
            ),
        ),
    ),
    "충청남도": _LocalEditionScheme(
        date_order=("2020-02-01", "2026-07-13"),
        citations=(
            (
                re.compile(r"공고\s*제?\s*2019-2047\s*호|2020\.\s*2\.\s*1\.?\s*시행"),
                "2020-02-01",
            ),
            (
                re.compile(r"공고\s*제?\s*2026-1235\s*호|2026\.\s*7\.\s*13\.?\s*시행"),
                "2026-07-13",
            ),
        ),
    ),
}

# 시·도 판본을 바꾸지 않았을 때 돌려주는 표식입니다. 호출부는 이 값이면 키를 그대로 둡니다.
_LOCAL_EDITION_UNHANDLED: object = object()


@lru_cache(maxsize=1)
def _local_edition_rule_ids() -> dict[tuple[str, str, str], tuple[str, ...]]:
    """(시·도, 세부유형, 시행일)에 등록된 규칙 ID 를 모읍니다."""
    from src.app.services.evaluation_rules import LOCAL_RULES

    grouped: dict[tuple[str, str, str], list[str]] = {}
    for rule in LOCAL_RULES:
        region_name = getattr(rule, "region_name", None)
        service_type = getattr(rule, "service_type", "")
        effective_date = getattr(rule, "effective_date", "")
        rule_id = getattr(rule, "rule_id", "")
        if not region_name or not service_type or not effective_date or not rule_id:
            continue
        grouped.setdefault((region_name, service_type, effective_date), []).append(rule_id)
    return {key: tuple(ids) for key, ids in grouped.items()}


@lru_cache(maxsize=1)
def _local_edition_superseded_dates() -> dict[tuple[str, str], str | None]:
    """(시·도, 시행일) 판본이 끝나는 폐지일을 모읍니다. 없으면 None 입니다."""
    from src.app.services.evaluation_rules import LOCAL_RULES

    ends: dict[tuple[str, str], str | None] = {}
    for rule in LOCAL_RULES:
        region_name = getattr(rule, "region_name", None)
        effective_date = getattr(rule, "effective_date", "")
        if not region_name or not effective_date:
            continue
        end = getattr(rule, "superseded_date", None)
        key = (region_name, effective_date)
        if key in ends and ends[key] is None:
            continue
        if end is None or ends.get(key) is None or end > (ends[key] or ""):
            ends[key] = end
    return ends


def _local_edition_applies(region_name: str, edition: str, day: date) -> bool:
    """시행일이 day 이하이고 다음 판본 시행일(또는 폐지일) 전인지 봅니다."""
    scheme = _LOCAL_EDITION_SCHEMES.get(region_name)
    if scheme is None or edition not in scheme.date_order:
        return False
    start = date.fromisoformat(edition)
    if day < start:
        return False
    index = scheme.date_order.index(edition)
    if index + 1 < len(scheme.date_order):
        return day < date.fromisoformat(scheme.date_order[index + 1])
    end = _local_edition_superseded_dates().get((region_name, edition))
    return end is None or day < date.fromisoformat(end)


def _local_document_editions(
    compacts: Sequence[str],
    notice_date: date | None,
) -> dict[str, str]:
    """문서 전체의 인용 번호나 공고일로 다섯 지역의 판본 시행일을 정합니다.

    공고일이 없으면 판본을 정하지 않아 종전(최신판) 동작을 유지합니다. 공고일이 있으면
    인용 번호가 있을 때 그 판본을, 여럿이면 최신 인용 판본을 씁니다. 인용 번호가 없으면
    공고일이 효력 구간에 드는 판본을 고릅니다.
    """
    editions: dict[str, str] = {}
    if notice_date is None:
        # 공고일이 없으면 인용 번호가 있어도 종전처럼 최신판 키를 유지합니다.
        return editions
    for region_name, scheme in _LOCAL_EDITION_SCHEMES.items():
        cited = [
            edition
            for pattern, edition in scheme.citations
            if any(pattern.search(compact) for compact in compacts)
        ]
        if cited:
            editions[region_name] = max(cited)
            continue
        applying = [
            edition
            for edition in scheme.date_order
            if _local_edition_applies(region_name, edition, notice_date)
        ]
        if applying:
            editions[region_name] = applying[-1]
    return editions


def _local_edition_rule_key(
    current_key: str,
    editions: dict[str, str],
) -> object:
    """현행 키를 공고일·인용 기준 판본의 같은 세부유형 키로 바꿉니다.

    판본이 현행 키의 시행일보다 앞설 때만 바꿉니다. 그 판본에 같은 세부유형 규칙이
    하나 등록돼 있으면 그 키를 내고, 금액 띠로 둘 이상이면 하나를 고르지 않고 현행 키를
    유지합니다(_LOCAL_EDITION_UNHANDLED). 규칙이 없으면 판본별 대체 세부유형(경남
    청사관리 이전 일반용역)을 보고, 그것도 없으면 다른 판의 키를 붙이지 않고 None 을
    돌려 키를 비웁니다. 판본을 정하지 못했거나 판본 선택 대상 지역이 아니면
    _LOCAL_EDITION_UNHANDLED 를 돌려 키를 그대로 둡니다.
    """
    from src.app.services.evaluation_rules import LOCAL_RULES

    current = next((rule for rule in LOCAL_RULES if rule.rule_id == current_key), None)
    if current is None:
        return _LOCAL_EDITION_UNHANDLED
    region_name = getattr(current, "region_name", None)
    if region_name is None:
        return _LOCAL_EDITION_UNHANDLED
    scheme = _LOCAL_EDITION_SCHEMES.get(region_name)
    edition = editions.get(region_name)
    if scheme is None or edition is None:
        return _LOCAL_EDITION_UNHANDLED
    if edition >= getattr(current, "effective_date", ""):
        return _LOCAL_EDITION_UNHANDLED
    service_type = getattr(current, "service_type", "")
    candidates = _local_edition_rule_ids().get((region_name, service_type, edition), ())
    if len(candidates) == 1:
        return candidates[0]
    if len(candidates) > 1:
        # 같은 판본 안에서 금액 띠로 갈리는 규칙은 기존 금액 선택 동작을 유지합니다.
        return _LOCAL_EDITION_UNHANDLED
    fallback = next(
        (
            replacement
            for fallback_edition, fallback_type, replacement in scheme.service_type_fallbacks
            if fallback_edition == edition and fallback_type == service_type
        ),
        None,
    )
    if fallback is None:
        return None
    replacement_ids = _local_edition_rule_ids().get((region_name, fallback, edition), ())
    return replacement_ids[0] if len(replacement_ids) == 1 else None


@lru_cache(maxsize=1)
def _local_generic_rule_counts() -> dict[str, int]:
    """시·도별 일반용역 표준 별표 후보 규칙 수를 셉니다.

    '단순노무 외'만 적고 별표 번호가 없는 문장은 그 시·도에 후보 별표가 하나뿐일 때만
    그 규칙으로 확정합니다. 서울은 일반용역 별표 하나라 서울 일반용역 키로 확정되고,
    경기처럼 1-2~1-6 이 있는 지역은 어느 별표인지 알 수 없으므로 키를 내지 않습니다.
    보험·시설분야처럼 고유 표기로 따로 인용하는 세부유형은 후보에서 뺍니다.
    생활폐기물 수집·운반대행 용역(WASTE_HOUSEHOLD)도 '생활폐기물 수집·운반대행 용역
    적격심사 세부기준'이라는 별도 기준 문서의 별표를 인용하므로 후보에서 뺍니다.
    """
    from src.app.services.evaluation_rules import LOCAL_RULES

    counts: dict[str, int] = {}
    for rule in LOCAL_RULES:
        region_name = getattr(rule, "region_name", None)
        service_type = getattr(rule, "service_type", "")
        if not region_name or service_type not in _GENERIC_SERVICE_TYPES:
            continue
        if service_type == "WASTE_HOUSEHOLD":
            continue
        counts[region_name] = counts.get(region_name, 0) + 1
    return counts


@dataclass(frozen=True)
class _LocalCitation:
    """시·도 일반용역 적격심사 기준 인용 문장 하나에서 확정한 시·도·세부유형입니다."""

    region_name: str
    service_type: str
    has_annex: bool
    from_simple_labor_exclusion: bool = False
    # 청사관리용역 기준은 제2조가 배점기준을 별표 하나로 정해, 기준 이름만 인용한
    # 문장도 그 별표로 해석합니다.
    allow_without_annex: bool = False


def _local_citation(compact: str) -> _LocalCitation | None:
    """한 문장이 시·도 일반용역 적격심사 기준 인용인지 보고 시·도·세부유형을 정합니다."""
    if "적격심사" not in compact:
        return None
    if "일반용역" not in compact and "청사관리" not in compact and "생활폐기물" not in compact:
        return None
    from src.app.services.judge.plugins.method_reclass import LOCAL_QUOTED_SHORT_CITATION

    if (
        "세부기준" not in compact
        and "세부지침" not in compact
        and LOCAL_QUOTED_SHORT_CITATION.search(compact) is None
    ):
        return None
    if not _has_local_citation_verb(compact):
        return None
    region_match = _LOCAL_REGION_PATTERN.search(compact)
    if region_match is None:
        return None
    service_type = _local_service_type(compact)
    if service_type is None:
        return None
    excluded_simple = _SIMPLE_LABOR_EXCLUSION.search(compact) is not None
    return _LocalCitation(
        region_name=_LOCAL_REGION_ALIASES[region_match.group()],
        service_type=service_type,
        has_annex=_TABLE_REF.search(compact) is not None,
        from_simple_labor_exclusion=(
            service_type == "GENERAL" and excluded_simple and "기타일반" not in compact
        ),
        allow_without_annex="청사관리" in compact and "일반용역" not in compact,
    )


def _local_sentences(text: _NormalizedText) -> list[str]:
    sentences: list[str] = []
    for sentence in _split_sentences(text.display):
        compact = _normalize(sentence).compact
        if compact:
            sentences.append(compact)
    return sentences


def _local_rule_key_from_sentences(
    sentences: Sequence[str],
    *,
    require_annex: bool,
) -> str | None:
    """근거 문장들에서 같은 시·도·세부유형의 등록 규칙을 찾습니다."""
    registry = _local_representative_rules()
    for compact in sentences:
        citation = _local_citation(compact)
        if citation is None:
            continue
        if require_annex and not citation.has_annex and not citation.allow_without_annex:
            continue
        if (
            not require_annex
            and citation.from_simple_labor_exclusion
            and _local_generic_rule_counts().get(citation.region_name, 0) != 1
        ):
            continue
        rule_id = registry.get((citation.region_name, citation.service_type))
        if rule_id:
            return rule_id
    return None


def _local_rule_key_with_basis(text: _NormalizedText) -> tuple[str, bool] | None:
    """시·도 규칙 키와 그 근거가 별표 문장인지(True) 아닌지(False)를 함께 줍니다."""
    sentences = _local_sentences(text)
    key = _local_rule_key_from_sentences(sentences, require_annex=True)
    if key is not None:
        return key, True
    key = _local_rule_key_from_sentences(sentences, require_annex=False)
    if key is not None:
        return key, False
    return None


# 참고 근거로 첨부된 규정 문서 자체의 행은 공고의 낙찰자 결정 근거 문단이 아닙니다.
# 표지·개정 전문 행은 파일 이름, '(전부개정)' 같은 개정 이력, '전문 제1조(목적)' 표기로
# 드러나고, 발령 행은 '다음과 같이 발령한다'로 끝납니다. 이런 행을 2단계 분할 인용의
# 앞 조각으로 쓰면 공고가 인용하지 않은 세부유형이 뒤 조각 표에서 붙습니다.
_ATTACHED_DOCUMENT_ROW = re.compile(
    r"\.(?:hwp|hwpx|hml|pdf|xls|xlsx|zip)"
    r"|발령한다|다음과\s*같이\s*발령|개정안|개정\s*\(\s*전문\s*\)|전문\s*제\d+조"
    r"|\(\s*전부개정\s*\)|\(\s*일부개정\s*\)|\(\s*제정\s*\)"
)
# 적용범위·별표 목록 행은 '<세부유형>적격심사세부기준:별표1,별표3…'처럼 콜론 뒤에
# 별표를 나열합니다. 공고의 인용 문장은 별표를 괄호·꺾쇠로 한 번만 적습니다.
_ANNEX_LIST_ROW = re.compile(r"[:\uff1a]\s*별표")
# 폐기물관리법 시행규칙 [별표 7]처럼 다른 법령의 별표는 그 기준의 별표가 아닙니다.
# '법'까지만 보면 '평가방법 별표1' 같은 근거 문장까지 잡으므로 시행규칙·시행령으로 좁힙니다.
_OTHER_LAW_ANNEX = re.compile(r"(?:시행규칙|시행령)\s*[\[〈<【(」』\"'\s]*별표")
# 다른 법령 표기가 별표 바로 앞에 붙은 경우만 그 별표를 다른 법령 별표로 봅니다.
_OTHER_LAW_ANNEX_PREFIX = re.compile(r"(?:시행규칙|시행령)\s*[\[〈<【(」』\"'\s]*$")
_OTHER_LAW_ANNEX_LOOKBACK = 16
# 평가 표 내부 행은 표 머리말이 붙은 형태로 드러납니다. 근거 문장도 '심사항목 및
# 배점한도'·'신인도평가'·'평점산식'처럼 표 항목 낱말을 인용할 수 있으므로, 표 머리말
# 결합형만 표 행으로 봅니다. 낱말 단독 매칭은 공고의 평가 방법 문장을 통째로 버립니다.
_EVALUATION_TABLE_ROW = re.compile(
    r"구분\s*심사분야|심사분야\s*심사항목|심사항목\s*배점한도|배점한도\s*비고"
)
# 문장 경계가 '<별표.' 와 '3>' 사이에 떨어져도 별표 3 인용으로 이어 읽습니다.
_SPLIT_ANNEX_PERIOD = re.compile(r"별표\s*[.·]\s*(?=\d)")


def _has_own_annex_ref(compact: str) -> bool:
    """조각이 인용한 별표 중 다른 법령 별표가 아닌 것이 있는지 봅니다."""
    for match in _TABLE_REF.finditer(compact):
        before = compact[max(0, match.start() - _OTHER_LAW_ANNEX_LOOKBACK) : match.start()]
        if _OTHER_LAW_ANNEX_PREFIX.search(before) is None:
            return True
    return False


def _is_other_law_annex_only(compact: str) -> bool:
    """조각의 별표 인용이 모두 다른 법령(시행규칙·시행령)의 별표인지 봅니다."""
    return _OTHER_LAW_ANNEX.search(compact) is not None and not _has_own_annex_ref(compact)


def _join_split_annex(head: str, tail: str) -> str:
    """줄바꿈·쪽 나눔으로 끊긴 앞뒤 조각을 별표 표기까지 이어 붙입니다."""
    return _SPLIT_ANNEX_PERIOD.sub("별표 ", head + tail)


_ANNEX_LABEL_WINDOW = 14


def _annex_label_service_type(compact: str) -> str | None:
    """별표 인용 바로 뒤에 붙은 세부유형 표기를 읽습니다.

    '[별표1-3] 폐기물처리용역 적격심사세부기준'처럼 별표가 자기 세부유형을 직접
    밝히면, 문장 다른 곳의 상위 표기('생활폐기물')보다 그 표기를 우선합니다.
    """
    for match in _LOCAL_ANNEX_REF.finditer(compact):
        label = _local_service_type(compact[match.end() : match.end() + _ANNEX_LABEL_WINDOW])
        if label is not None:
            return label
    return None


def _is_attached_document_row(compact: str) -> bool:
    """참고 근거 첨부 규정 문서 자체의 표지·발령·목록·표 행인지 봅니다."""
    return (
        _ATTACHED_DOCUMENT_ROW.search(compact) is not None
        or _ANNEX_LIST_ROW.search(compact) is not None
        or _is_other_law_annex_only(compact)
        or _EVALUATION_TABLE_ROW.search(compact) is not None
        or compact.count("○") >= 2
    )


def _local_split_citation_rule_key(
    sentences: Sequence[str],
    *,
    annex_in_tail: bool = False,
) -> str | None:
    """한 문단 안에서 줄바꿈으로 끊긴 시·도 기준 인용을 이어 봅니다.

    PDF·HWP 추출이 '기준 이름 [별표n] 4.' 문장과 '추정가격 … 단순노무에 의한 용역에
    의해 심사' 문장을 따로 끊으면 어느 한 문장에도 시·도·세부유형·적용 어구가 모두
    있지 않습니다. 앞 문장에 세부유형이 없고 뒤 문장에 기준 이름이 없으면서 적용
    어구가 있을 때만 두 문장을 이어 인용으로 읽습니다. 뒤 조각이 다른 시·도를 적은
    경우는 이어 읽지 않고, 문서에 다른 근거 키가 전혀 없을 때만 쓰는 마지막 수단이라
    이미 확정된 키를 바꾸지 않습니다.

    기본은 앞 조각에 별표가 있는 배열만 읽습니다. annex_in_tail 을 켜면 앞 조각에
    별표가 없고 뒤 조각에 별표·세부유형이 있는 배열(기준 이름 괄호 안에서 문장이
    끊긴 경우)도 읽습니다. 이 확장은 기본 배열로 문서 어디에서도 키를 찾지 못했을
    때만 쓰므로, 이미 회수된 키를 바꾸지 않습니다.

    확장 배열은 근거 문단 안 조합만 읽습니다. 참고 근거로 첨부된 규정 문서 자체의
    표지·발령·적용범위·평가 표 행은 앞뒤 조각 어디에도 쓰지 않고, 조각의 별표 인용이
    모두 다른 법령의 별표인 조합은 이어 읽지 않습니다. 문장 경계가 '<별표.' 와 '3>'
    사이에 떨어져도 별표 3 인용으로 이어 읽습니다.
    """
    registry = _local_representative_rules()
    heads = [
        (index, sentence)
        for index, sentence in enumerate(sentences)
        if _local_service_type(sentence) is None
        and _local_region_name(sentence) is not None
        and "적격심사" in sentence
        and "일반용역" in sentence
        and ("세부기준" in sentence or "세부지침" in sentence)
        and (annex_in_tail or _TABLE_REF.search(sentence) is not None)
    ]
    tails = [
        (index, sentence)
        for index, sentence in enumerate(sentences)
        if _local_service_type(sentence) is not None and _has_local_citation_verb(sentence)
    ]
    if annex_in_tail:
        heads = [pair for pair in heads if not _is_attached_document_row(pair[1])]
        tails = [pair for pair in tails if not _is_attached_document_row(pair[1])]
    for head_index, head in heads:
        head_region = _local_region_name(head)
        for tail_index, tail in tails:
            # 경상남도는 같은 문단 뒤쪽의 공고명·실적 안내 문장에 '생활폐기물' 같은
            # 업무 낱말이 섞여 별표 세부유형을 덮어쓸 수 있습니다. 기준 이름과 적용
            # 어구가 문장 경계에서 끊긴 인용은 바로 다음 문장까지만 이어 읽습니다.
            if head_region == "경상남도" and tail_index != head_index + 1:
                continue
            joined = _join_split_annex(head, tail)
            if _TABLE_REF.search(joined) is None:
                continue
            if (
                annex_in_tail
                and _TABLE_REF.search(tail) is None
                and _TABLE_REF.search(head) is not None
            ):
                # 확장 배열은 별표가 뒤 조각에 있는 경우(문장 경계에서 끊긴 별표 표기 포함)
                # 만 이어 읽습니다. 앞 조각에 완전한 별표가 있으면 기본 호출이 이미 봤습니다.
                continue
            tail_regions = {
                _LOCAL_REGION_ALIASES[match.group()]
                for match in _LOCAL_REGION_PATTERN.finditer(tail)
            }
            if not tail_regions <= {head_region}:
                continue
            citation = _local_citation(joined)
            if citation is None:
                continue
            if (
                citation.from_simple_labor_exclusion
                and _local_generic_rule_counts().get(citation.region_name, 0) != 1
            ):
                continue
            service_type = citation.service_type
            if service_type == "WASTE_HOUSEHOLD" and _TABLE_REF.search(tail) is None:
                # 앞 조각이 별표 번호를 직접 적었으면, 뒤 조각의 실적 설명에 나온
                # '생활폐기물' 보다 그 번호가 가리키는 세부유형을 따릅니다.
                service_type = _single_annex_service_type(head) or service_type
            rule_id = registry.get((citation.region_name, service_type))
            if rule_id is None:
                # 별표가 자기 세부유형을 직접 밝힌 경우 그 표기를 씁니다. 문장 다른 곳의
                # 상위 표기('생활폐기물')가 별표 유형을 덮어쓰지 않게 합니다.
                label_type = _annex_label_service_type(joined)
                if label_type is not None:
                    rule_id = registry.get((citation.region_name, label_type))
            if rule_id:
                return rule_id
    return None


# 두 단 교잡으로 문장이 섞이면 적용 어구('적용하여'·'따라')가 반대쪽 단 조각으로
# 밀려납니다. '「경기도 일반용역 적격심사 세부기준 지침」 [별표1-6] 기타 일반용역'처럼
# 시·도·기준 이름·별표·세부유형이 한 조각에 붙은 인용 조각과, '세부기준(…)을 적용하여
# 낙찰하한율 이상'처럼 그 기준을 적용한다고 밝힌 조각이 같은 문단에 따로 남습니다.
_LOCAL_APPLICATION_CLAUSE = re.compile(r"(?:세부기준|세부지침)")


def _local_application_clause_rule_key(sentences: Sequence[str]) -> str | None:
    """인용 조각과 '세부기준을 적용한다' 적용 조각을 이어 시·도 키를 확정합니다.

    적용 어구가 기준 이름 안의 '심사' 하나뿐이던 문장은 참고 규정 나열과 구분하지
    못하므로 그대로 두고, 같은 문단의 다른 조각이 '세부기준/세부지침'을 적용한다고
    밝힐 때만 두 조각을 이어 읽습니다. 시·도와 세부유형·별표는 인용 조각에서 확정하고,
    적용 조각에 다른 시·도가 있거나 참고 근거 첨부 문서의 표지·발령·목록·표 행이면
    잇지 않습니다. 문서에 다른 근거 키가 전혀 없을 때만 쓰는 마지막 수단입니다.
    """
    registry = _local_representative_rules()
    cites = [
        sentence
        for sentence in sentences
        if _local_region_name(sentence) is not None
        and "적격심사" in sentence
        and _LOCAL_APPLICATION_CLAUSE.search(sentence) is not None
        and _has_own_annex_ref(sentence)
        and _local_service_type(sentence) is not None
        and not _has_local_citation_verb(sentence)
        and not _is_attached_document_row(sentence)
    ]
    applications = [
        sentence
        for sentence in sentences
        if _LOCAL_APPLICATION_CLAUSE.search(sentence) is not None
        and _LOCAL_CITATION_VERB.search(_LOCAL_STANDARD_NAME.sub(" ", sentence)) is not None
        and not _is_attached_document_row(sentence)
    ]
    for cite in cites:
        cite_region = _local_region_name(cite)
        for application in applications:
            tail_regions = {
                _LOCAL_REGION_ALIASES[match.group()]
                for match in _LOCAL_REGION_PATTERN.finditer(application)
            }
            if not tail_regions <= {cite_region}:
                continue
            joined = _join_split_annex(cite, application)
            citation = _local_citation(joined)
            if citation is None or citation.region_name != cite_region:
                continue
            if (
                citation.from_simple_labor_exclusion
                and _local_generic_rule_counts().get(citation.region_name, 0) != 1
            ):
                continue
            rule_id = registry.get((citation.region_name, citation.service_type))
            if rule_id is None:
                label_type = _annex_label_service_type(joined)
                if label_type is not None:
                    rule_id = registry.get((citation.region_name, label_type))
            if rule_id:
                return rule_id
    return None


# 시·도 기준을 인용했지만 인용 문장만으로는 세부유형을 확정하지 못한 공고를 별표
# 표기와 공고 문맥의 업무 낱말로 되살립니다. 인용 문장이 세부유형을 적지 않아도
# 그 시·도·판본에서 후보 규칙이 하나뿐이면 기준 인용만으로도 적용 규칙이 정해지기
# 때문입니다. 다만 틀린 키는 낙찰하한율 금액을 틀리게 하므로, 별표가 한 세부유형을
# 가리키거나 업무 낱말이 한 세부유형으로만 읽히고, 후보 규칙이 정확히 하나이며,
# 인용 예규·공고 번호와 추정가격 구간이 그 규칙과 맞을 때만 키를 냅니다.
#
# '청소·시설물경비·시설물관리용역'은 대전처럼 단순노무 계열 별표의 이름입니다.
_LOCAL_SIMPLE_ROW_LABEL = re.compile(r"일반용역\s*\(\s*단순노무용역\s*\)")
_LOCAL_SIMPLE_CATEGORY = re.compile(
    r"청소\s*[·・,]\s*시설물경비\s*[·・,]?\s*시설물관리"
    r"|단순노무용역\s*[을를]?\s*적용"
    r"|단순노무에의한일반용역|단순노무에\s*의한\s*일반용역"
    r"|일반용역\s*\(\s*단순노무용역\s*\)"
)
# 울산은 별표 1 이 '일반용역'(단순노무 외)과 '단순노무용역' 두 구분을 함께 싣고 인용
# 문장이 그 구분을 직접 밝힙니다. 다른 시·도는 기준 이름 자체가 '일반용역 적격심사
# 세부기준'이라 '인 일반용역'을 구분 표기로 쓸 수 없습니다.
_LOCAL_GENERAL_CATEGORY = re.compile(r"인\s*일반용역\s*(?:평가기준|세부기준)?\s*[을를이]?\s*적용")
_LOCAL_GENERAL_CATEGORY_REGIONS = frozenset({_ULSAN_REGION_NAME})
# 한 별표 안에서 '일반용역'과 '단순노무 외의 용역' 행을 함께 나열한 문장은 하나의
# 세부유형으로 확정할 수 없습니다. 이런 문장은 폴백에서 읽지 않습니다.
_LOCAL_MIXED_SUBTYPE = re.compile(r"단순노무\s*외")
# 시·도 기준의 '단순노무에 의한 일반용역' 정의는 청소·검침·시설물경비·시설물관리를
# 듭니다. 공고명이 이 업무만 가리키면 단순노무 계열로 읽고, 기술·전문 용역 표지가
# 함께 있으면 어느 쪽인지 확정하지 않습니다.
_LOCAL_SIMPLE_WORK_WORDS = re.compile(
    r"청소|미화|검침|시설물경비|시설물관리|청사관리|유인경비|경비|주차관리"
    r"|환경미화|건물관리|시설관리"
)
_LOCAL_NON_SIMPLE_WORK_WORDS = re.compile(
    r"정보통신|소프트웨어|전산|유지보수|유지관리|홈페이지|네트워크|통신"
    r"|폐기물|폐토사|잔재물|선별|슬러지|준설|토사|재활용|운반"
    r"|보험|공제"
    r"|방역|소독|해충|구제"
    r"|셔틀|버스|운행|운송|화물|차량|임차|렌터"
    r"|경호|호송"
    r"|설계|감리|컨설팅|연구|조사|교육|강사|상담|번역|통역|디자인|홍보|광고|인쇄|출판"
    r"|회계|법무|세무|학술|훈련|분석|시험|인증|측정|진단|검사|정비|수리"
    r"|설비|기계|전기|소방|승강기|냉난방|보일러|약품|의약|보건|요양|보호"
    r"|운전|기사|안내|접수|사무|경리|비서|급식|조리|도시락|식자재|간병|간호|의료"
    r"|물류|택배|항공|여행|숙박|행사|공연|대행"
    r"|무인|시스템|근태|방범"
    r"|예초|전정|조경|수목|잔디|가로수|화훼|원예|정산"
)
# 공고명에 붙은 발주기관 이름은 업무 낱말이 아닙니다. '서울특별시교육청'의 '교육'이나
# '기술교육원'의 '교육'을 기술·전문 용역 표지로 읽으면 청소·미화 공고를 단순노무로
# 확정하지 못합니다. 기관 이름 꼬리만 지우고 업무 낱말은 그대로 읽습니다.
_LOCAL_ORG_NAME_TOKENS = re.compile(
    r"[가-힣]{0,8}(?:교육청|교육원|기술교육원|푸드통합지원센터|테크노파크|주민센터|보건소)"
)
# '청소대행'·'미화대행'의 '대행'은 업무 방식이지 다른 분야 표지가 아닙니다.
# 업무 낱말은 남기고 '대행'만 지웁니다.
_LOCAL_SIMPLE_WORK_DAESANG = re.compile(r"(청소|미화|환경|건물|시설)\s*대행")
# 부산·서울·울산·전북·충북·인천의 별표 1 은 '단순노무 외'와 '단순노무'를 행으로
# 나눠 싣습니다. 같은 별표 번호가 두 세부유형에 걸려 별표만으로는 고를 수 없으므로,
# 공고명 업무 낱말이 단순노무 하나로 읽히면 단순노무 행, 기술·전문 업무로 읽히면
# 단순노무 외 행을 고릅니다. 어느 쪽인지 확정하지 못하면 키를 내지 않습니다.
# 청사·건물·시설(물)관리는 원문 정의가 단순노무로 드는 시설물관리 업무지만, 과업지시서
# 업무 목록에 설비 운전관리가 들어 있거나 기술 자격자 배치를 요구하면 행을 확정하지
# 않습니다. 공고명·첨부 제목 낱말 하나로 행을 정하지 않고 본문 업무 목록으로 판정합니다
# (_local_context_service_type, _local_facility_work_evidence).
_LOCAL_AMBIGUOUS_ANNEX_ROW_REGIONS = frozenset(
    {
        "부산광역시",
        _SEOUL_REGION_NAME,
        _ULSAN_REGION_NAME,
        "전북특별자치도",
        "충청북도",
        "인천광역시",
    }
)
# 차량·장비·복사기 임차나 물품 구매·납품은 '단순노무 외' 행의 일반용역 업무 근거가
# 아닙니다. 공고명이 이런 임차·구매만 가리키면 별표 1 행을 고르지 않습니다.
_LOCAL_RENTAL_GOODS_WORK = re.compile(r"임차|렌터|버스|장비|복사기|프린터|컴퓨터|PC|물품|구매|납품")
# 부산광역시 일반용역 적격심사 세부기준(공고 제2025-1981호) 제2조②는 '단순노무에 의한
# 일반용역'을 "일반용역 중 청소, 검침, 시설물경비, 시설물관리 등 원가계산서에 보통인부
# 노임단가 등이 적용되는 용역으로서 단순노무에 의하여 이행되는 용역"으로 정의합니다
# (추출 원문 242b87586a42_busan_general_2025_1981.txt:28, 2쪽; hwpx 원문
# a173a04e251b_all_sections.xml 제2조②). 청사관리·건물관리·시설(물)관리는 이 정의가
# 직접 드는 시설물관리 업무이지만, 이름만으로 행을 정하지 않습니다. 과업지시서 업무
# 목록이 청소·경비·검침·순찰뿐이면 단순노무 행이고, 기계·전기·소방·방재실·보일러·공조·
# 승강기 등 설비 운전관리가 들어 있거나 기술 자격자 배치를 요구하면 행을 확정하지
# 않습니다.
_LOCAL_FACILITY_MANAGEMENT_WORK = re.compile(
    r"청사\s*(?:유지\s*)?관리|건물\s*(?:유지\s*)?관리|시설\s*(?:물\s*)?(?:유지\s*)?관리"
)
_LOCAL_FACILITY_TECHNICAL_WORK = re.compile(
    r"설비|기계|전기|소방|승강기|냉난방|보일러|정비|유지보수|방재|영선|건축"
    r"|측정|진단|검사|시험|운전|기사"
)
# 과업지시서·공고문 본문이 설비를 운전·유지·정비하는 업무를 적었는지 봅니다. 낱말
# 하나('전기', '승강기', '냉난방기')가 아니라 설비를 운전·감시·정비하는 업무 형태로
# 읽히는 표기만 받습니다. 청소 대상으로 방 이름만 적은 '방재실', 원가계산서의 직종명은
# 기술 업무 근거가 아닙니다.
_LOCAL_FACILITY_OPERATION_WORK = re.compile(
    r"방재실\s*(?:운영|운전|관리|감시|제어)"
    r"|중앙\s*제어실|통합\s*제어실|통합\s*관제|관제\s*센터\s*(?:운영|운전)"
    r"|기계\s*[·ㆍ‧・,、.]?\s*전기\s*(?:설비|계통)"
    r"|기계\s*설비\s*(?:의\s*)?(?:운전|유지관리|유지보수|정비|점검)"
    r"|설비\s*(?:의\s*)?(?:운전|유지보수|유지관리)"
    r"|운전\s*(?:및|[·ㆍ,])?\s*유지"
    r"|보일러\s*(?:설비|취급|운전|관리|검사|냉난방|급탕)"
    r"|수\s*[·ㆍ‧・.]?\s*변전\s*설비|변압기\s*설비"
    r"|승강\s*(?:기|설비)\s*(?:의\s*)?(?:운전|유지보수|정비|점검)"
    r"|공기\s*조화기\s*(?:의\s*)?(?:운전|유지|정비|점검)"
)
# 기술 자격자 배치를 요구하는 표기입니다. 원가계산서의 직종명(전기기사 등)이나 법정
# 선임자 안내 문구까지 기술 업무로 읽지 않도록, '이상 자격'처럼 배치 요건으로 읽히는
# 표기와 법령상 자격 이름을 함께 적은 것만 받습니다.
_LOCAL_TECHNICAL_QUALIFICATION = re.compile(
    r"(?:전기|소방|가스|승강기|에너지)\s*(?:기능사|산업기사|기사)\s*(?:이상|자격|소지|면허)"
    r"|\d\s*급\s*(?:소방|전기|가스|위험물|에너지)\s*안전\s*관리\s*자"
    r"|(?:소방|전기|가스|승강기|에너지|위험물)\s*안전\s*관리\s*자\s*(?:자격|선임|배치|면허|소지|보유)"
    r"|기계\s*설비\s*유지\s*관리\s*자"
    r"|위험물\s*안전\s*관리\s*자\s*(?:선임|배치|자격)"
    r"|전기\s*안전\s*관리\s*자\s*(?:선임|배치|자격)"
)
# 과업 목록이 단순 노무로만 읽히는 표기입니다. 공고명이 청사·시설물 관리여도 이 업무만
# 적혀 있으면 별표 1 의 단순노무 행을 고릅니다. 이 표는 종전 판정(공고명·업무 목록)이
# 그대로 쓰므로 낱말을 넓히거나 좁히지 않습니다.
_LOCAL_SIMPLE_WORK_LIST = re.compile(r"청소|미화|검침|순찰|시설물\s*경비")
# 공고명이 단순 노무 업무를 함께 열거하면(예: '청사관리(경비·환경)') 그 열거를 업무
# 근거로 인정합니다. 청사관리·시설관리 같은 시설물관리 이름 자체는 근거가 아닙니다.
_LOCAL_SIMPLE_WORK_TITLE_HINT = re.compile(
    r"청소|미화|검침|순찰|시설물\s*경비|경비|방호|주차\s*관리|환경\s*미화"
)
# 첨부 파일 이름에 붙는 문서 종류 표기입니다. 이 표기를 지운 뒤 남은 공고명만 업무
# 낱말로 읽어, '설계내역서(2026년 청소 용역)' 같은 첨부 이름의 문서 종류가 청소 업무를
# 덮거나 '설계' 표지로 잘못 막지 않게 합니다.
_LOCAL_DOC_TITLE_TOKENS = re.compile(
    r"입찰\s*공고문|입찰공고|공고문|공고서|과업지시서|과업내용서|과업설명서"
    r"|설계내역서|설계설명서|원가산출내역|산출내역서|산출내역|내역서"
    r"|제안요청서|입찰안내서|안내서|붙임\s*\d*\s*[.)]?"
)
# 레지스트리 별표 표(규칙 ID·설명)에 없는 시·도 별표를 원문 별표 목록으로 채웁니다.
# 대전 2025-9528호 별표 1-1 은 청소·시설물경비·시설물관리용역(단순노무 계열)입니다.
_LOCAL_ANNEX_SERVICE_TYPE_OVERRIDES: dict[tuple[str, str], str] = {
    ("대전광역시", "1-1"): "SIMPLE_LABOR",
    # 전남광주통합특별시 통합 지침(예규 제3호, 시행 2026-07-16)의 별표는 [별표 1]
    # 시설분야용역부터 [별표 7] 까지이고 별표 1-1 이 없습니다. 공고문이 전신
    # 광주광역시 예규 제377호 표기로 '[별표 1-1] 청소, 시설물경비, 시설물관리용역'을
    # 인용하면 효력판인 통합 지침 [별표 1] 시설분야용역으로 읽습니다. 폐지된 377호
    # 값(신인도 +6.0~△3, 소계 24)으로 보내지 않기 위해 옛 광주 키는 쓰지 않습니다.
    ("전남광주통합특별시", "1-1"): "FACILITY",
}
# 별표 번호만으로 폐기물·시설·보험·소프트웨어 같은 특수 세부유형을 확정하지 않습니다.
# 그 별표가 특수 용역을 싣는 것은 맞아도, 공고 주제가 그 분야라는 표지가 함께 있어야
# 합니다. 표지가 없으면 별표 번호만 보고 낙찰하한율이 다른 키를 내지 않습니다.
_LOCAL_SPECIAL_ANNEX_WORK = {
    "WASTE": re.compile(r"폐기물|폐토사|슬러지|준설|재활용|음식물"),
    "FACILITY": re.compile(
        r"시설|설비|정비|유지보수|방재|영선|건축|전기|소방|기계|측정|진단|검사|시험"
    ),
    "INSURANCE": re.compile(r"보험"),
    "SW": re.compile(r"소프트웨어|정보통신|전산|시스템|홈페이지|네트워크|통신"),
}
# 인용 문장이 밝힌 예규·공고·고시 번호입니다. 후보 규칙의 출처에 같은 번호가 있어야
# 그 판본을 인용한 것으로 봅니다.
_LOCAL_EDITION_NUMBER = re.compile(
    r"(예규|공고|고시|부칙)\s*제?\s*"
    r"(\d{4}\s*호\s*-\s*\d{1,5}|\d{4}\s*-\s*\d{1,5}|\d{1,4})\s*호"
)
# 인용 문장이 밝힌 추정가격 상한입니다. 후보 규칙의 가격 구간에 그 상한이 있어야 합니다.
_LOCAL_STATED_PRICE_UPPER = re.compile(r"추정가격\s*(\d+)\s*억원\s*미만")
_LOCAL_NOTICE_TITLE = re.compile(
    r"(?:용\s*역\s*명|공\s*고\s*명|사\s*업\s*명|건\s*명)\s*(?::|\uff1a)\s*([^\n]{1,80})"
)
_LOCAL_FILE_TITLE = re.compile(r"\[([^\[\]]{2,80})\]")


def _local_edition_numbers(compact: str) -> set[tuple[str, str]]:
    """문장에서 (예규·공고·고시·부칙, 번호) 표기를 모읍니다."""
    numbers: set[tuple[str, str]] = set()
    for match in _LOCAL_EDITION_NUMBER.finditer(compact):
        number = re.sub(r"\s+", "", match.group(2))
        number = re.sub(r"^(\d{4})호-(\d{1,5})$", r"\1-\2", number)
        numbers.add((match.group(1), number))
    return numbers


@lru_cache(maxsize=1)
def _local_rule_cross_check() -> dict[str, tuple[frozenset[tuple[str, str]], frozenset[int]]]:
    """규칙 ID 별로 (출처의 예규·공고 번호, 가격 구간 상한)을 모읍니다.

    예규·공고 번호는 같은 시·도·시행일 판본에 속한 규칙들이 함께 인용합니다. 별표
    1-1 처럼 산식 조각만 출처로 적은 규칙은 그 번호가 출처에 없으므로, 같은
    (시·도, 시행일) 묶음의 번호를 합쳐 판본 인용을 읽습니다.
    """
    from src.app.services.evaluation_rules import LOCAL_RULES

    table: dict[str, tuple[frozenset[tuple[str, str]], frozenset[int]]] = {}
    groups: dict[tuple[str, object], set[tuple[str, str]]] = {}
    for rule in LOCAL_RULES:
        rule_id = getattr(rule, "rule_id", "")
        if not rule_id:
            continue
        numbers = _local_edition_numbers(_normalize(getattr(rule, "source", "")).compact)
        bounds = {
            int(band.upper_bound)
            for band in getattr(rule, "price_bands", ())
            if band.upper_bound is not None
        }
        table[rule_id] = (frozenset(numbers), frozenset(bounds))
        group = (getattr(rule, "region_name", ""), getattr(rule, "effective_date", None))
        groups.setdefault(group, set()).update(numbers)
    for rule in LOCAL_RULES:
        rule_id = getattr(rule, "rule_id", "")
        if not rule_id:
            continue
        group = (getattr(rule, "region_name", ""), getattr(rule, "effective_date", None))
        merged = frozenset(groups.get(group, set()))
        table[rule_id] = (merged, table[rule_id][1])
    return table


def _local_annex_service_type(compact: str, gb_edition: str | None = None) -> str | None:
    """인용 문장의 별표 번호가 그 시·도에서 가리키는 세부유형을 줍니다.

    레지스트리 별표 표에 없거나 한 별표가 두 세부유형에 걸리면 None 입니다. 경상북도는
    판본마다 별표 번호가 다른 세부유형을 가리키므로 인용 예규 번호나 문서 판본으로 판을
    먼저 정하고 그 판본의 별표표로 읽습니다.
    """
    region_name = _local_region_name(compact)
    if region_name is None:
        return None
    tokens = {_annex_token(match.group(1)) for match in _LOCAL_ANNEX_REF.finditer(compact)}
    if len(tokens) != 1:
        return None
    token = next(iter(tokens))
    if region_name == _GB_REGION_NAME:
        editions = [gb_edition] if gb_edition is not None else []
        for match in _GB_EDITION_CITATION.finditer(compact):
            editions = [
                _GB_CURRENT_EFFECTIVE_DATE
                if int(match.group(1)) >= _GB_CURRENT_EDITION_NUMBER
                else _GB_OLD_EFFECTIVE_DATE
            ]
        found = {
            service_type
            for edition in editions
            if (service_type := _GB_ANNEX_SERVICE_TYPES[edition].get(token)) is not None
        }
        return next(iter(found)) if len(found) == 1 else None
    override = _LOCAL_ANNEX_SERVICE_TYPE_OVERRIDES.get((region_name, token))
    if override is not None:
        return override
    return _local_annex_service_types().get((region_name, token))


def _local_notice_titles(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
) -> list[str]:
    """공고명·사업명 표기와 첨부 파일 이름의 제목을 모읍니다.

    첨부 파일 이름 자체가 공고명을 담는 경우가 많고(예: '입찰공고문_2026년 도서관 청소
    용역.hwp'), 본문은 '용 역 명 : …' 표기로 한 줄에 적힙니다. 두 곳만 모으고 본문
    전체는 보지 않습니다. 첨부한 기준 원문의 정의 조항까지 업무 낱말로 읽으면 모든
    공고가 단순노무로 기울기 때문입니다.
    """
    titles: list[str] = []
    for segment, text in prepared:
        kind = _document_kind(segment.file_name)
        if kind in _NON_EVIDENCE_DOCS or kind == DOC_OTHER:
            continue
        stem = segment.file_name.split("#", 1)[0].rsplit(".", 1)[0]
        if stem:
            titles.append(stem)
        titles.extend(match.group(1) for match in _LOCAL_FILE_TITLE.finditer(segment.file_name))
        titles.extend(match.group(1)[:40] for match in _LOCAL_NOTICE_TITLE.finditer(text.display))
    return titles


def _local_facility_work_evidence(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
) -> tuple[bool, bool]:
    """본문 업무 목록이 설비 운전관리인지 단순 노무인지 봅니다.

    (기술 업무, 단순 노무) 순서로 돌려줍니다. 과업지시서·공고문 본문은 공고명·첨부
    제목과 달리 실제 업무 목록을 담으므로, 청사·시설물 관리 공고의 별표 1 행은 이
    목록으로 판정합니다. 계약일반조건·입찰유의서처럼 업무 목록이 아닌 문서는 건너뜁니다.
    """
    technical = False
    simple = False
    for segment, text in prepared:
        kind = _document_kind(segment.file_name)
        if kind in _NON_EVIDENCE_DOCS or kind == DOC_OTHER:
            continue
        compact = text.compact
        if not technical and (
            _LOCAL_FACILITY_OPERATION_WORK.search(compact) is not None
            or _LOCAL_TECHNICAL_QUALIFICATION.search(compact) is not None
        ):
            technical = True
        if not simple and _LOCAL_SIMPLE_WORK_LIST.search(compact) is not None:
            simple = True
        if technical and simple:
            break
    return technical, simple


# 별표 번호도 세부유형 표기도 없이 시·도 기준명만 인용한 공고의 행을 업무 목록으로
# 고를 때, 전문·특수 용역 표지가 붙은 공고는 목록에 청소 낱말이 섞여도 단순노무 행으로
# 보지 않습니다. 방역·보험·급식·셔틀·임차·폐기물·설계·정보통신처럼 직종이나 별도
# 세부기준이 따로 있는 업무이고, 이런 공고의 원문 목록에는 대상 시설 청소가 함께
# 적히는 경우가 많습니다.
_LOCAL_SPECIALIST_SERVICE_WORK = re.compile(
    r"방역|소독|해충|구제|보험|공제|급식|식자재|도시락|셔틀|버스|운행|임차|렌터|차량"
    r"|폐기물|재활용|슬러지|준설|토사|운반|설계|감리|컨설팅|연구|학술|번역|통역"
    r"|행사|공연|디자인|홍보|광고|인쇄|정보통신|소프트웨어|전산|홈페이지|네트워크"
    r"|시스템|유지관리|유지보수|측정|진단|예초|전정|조경|수목|무인|관제|인력수급"
    r"|수리|보수|정비|단속|적치물|이사지원"
)
# 청소 대상 시설 이름에 들어간 교통수단 낱말('시내버스 종점지 청소')은 전문·특수 용역
# 표지가 아닙니다. 제목의 전문 낱말이 이 하나뿐이면 과업 내용으로 행을 정합니다.
_LOCAL_SPECIALIST_FACILITY_NOUN = frozenset({"버스"})
# 근로자파견(업종코드 1172)으로 등록한 업체가 수행하는 파견 용역은 파견 인력의 업무가
# 운전·수행기사처럼 단순 노무뿐이면 단순노무 행 대상입니다(원칙 (가)). 업무 목록
# 낱말(청소·경비)이 없어도 이 표기가 있으면 행을 정합니다.
_LOCAL_DISPATCH_LABOR = re.compile(
    r"근로자파견사업|업종코드\s*1172|파견\s*근로자\s*임금|파견\s*인력"
)
_LOCAL_DISPATCH_OCCUPATION = re.compile(r"수행기사|운전직|운전기사|주차\s*요원|경비원|미화원")
# 공고명에 업무 낱말이 없는 공고에서 본문의 청소·경비 낱말이 실제 업무인지 확인하는
# 표기입니다. 조직 이름('청소행정과')이나 대상 시설 설명('항만순찰선')에 섞인 낱말을
# 업무 근거로 쓰지 않으려면 용역명·과업명으로 시작해 '용역'으로 끝나는 이름 줄에서만
# 읽습니다.
_LOCAL_WORKLIST_SERVICE_NAME = re.compile(
    r"(?:용역명|과업명|사업명|건명)\s*(?::|\uff1a)?\s*([^\n]{0,60})"
)
# 지방자치단체 입찰 및 계약집행기준 같은 예규 전문을 첨부한 공고가 있습니다. 예규
# 본문에는 공법(신기술) 선정 절차 문장이 들어 있어, 청소·경비 용역 공고도 공법선정
# 공고처럼 부정 판정됩니다. 예규 문서 안의 공법선정 문장은 그 공고의 평가 방식이
# 아니므로, 기준명만 인용한 단순 노무 공고에서는 공고 전체 부정에서 뺍니다.
_REFERENCE_GUIDELINE_DOCUMENT = re.compile(
    r"행정안전부\s*예규|지방자치단체\s*입찰\s*및\s*계약집행기준"
)
_METHOD_SELECTION_NEGATION_PHRASE = "공법선정"
# R-H 가 부정 오탐을 되돌릴 대상 업무입니다. 4개 업종(파견·경비·위생관리·유료직업소개)
# 공고의 청소·경비·시설관리 계열 업무만 대상으로 하고, 기술·전문 업무 공고는 제외합니다.
# 낱말 가운데가 다른 낱말과 겹치는 표기는 업무 낱말로 세지 않습니다. 공고명
# '은평청소년센터'(청소년)·'신청사건립사업'(신청사)·담당 부서 '청소과'·'시설비산재'
# (시설+비산재)가 부분 일치로 4개 업종 업무처럼 읽히던 오탐을 막습니다.
_REMAINING_CORE4_WORK = re.compile(
    r"청소(?!년|과)|미화|경비|시설물|시설관리(?!공단|공사)|(?<!신)청사|건물관리|주차관리"
    r"|(?<!시)설비|방역|소독|위생|파견"
)
# 잔여 규칙 대상 게이트는 경비 업무의 다른 이름인 '보안'까지 봅니다('사옥 보안 용역',
# '보안인력 용역'). 부정 오탐 가드(R-H)는 종전 낱말 표를 그대로 씁니다.
_REMAINING_CORE4_GATE_WORK = re.compile(_REMAINING_CORE4_WORK.pattern + r"|보안")
# 부서명 조직명은 '청소행정과'·'시설관리팀'처럼 업종 낱말 뒤에 조직 접미사가 붙어
# 끝납니다. 그 꼬리 안의 낱말은 발주 부서 이름이지 업무가 아니므로 근거로 세지 않습니다.
_REMAINING_HANGUL_RUN = re.compile(r"[가-힣]+")
_REMAINING_DEPARTMENT_SUFFIXES = ("과", "팀", "센터", "실")
_REMAINING_DEPARTMENT_TAIL_MAX = 10


def _remaining_core4_word_in(text: str) -> bool:
    """업종 낱말이 부서명 조직 꼬리 안에 있지 않은지 봅니다.

    '청소(?!년|과)'는 '청소행정과'의 '청소'를 막지 못합니다. 낱말 바로 뒤 한글 꼬리가
    조직 접미사로 끝나면 부서명 안의 낱말로 보고 건너뜁니다. 꼬리에 '용역'이 들면
    업무 이름('청소용역…시설관리팀')이므로 낱말을 그대로 셉니다.
    """
    for match in _REMAINING_CORE4_GATE_WORK.finditer(text):
        tail_match = _REMAINING_HANGUL_RUN.match(text, match.end())
        if tail_match is None:
            return True
        tail = tail_match.group()
        if (
            len(tail) <= _REMAINING_DEPARTMENT_TAIL_MAX
            and "용역" not in tail
            and tail.endswith(_REMAINING_DEPARTMENT_SUFFIXES)
        ):
            continue
        return True
    return False


# 공고명 줄이 추출되지 않는 공고가 있어 '용역명'·'공고명'·'사업명'·'건명' 줄과 문서 제목
# 줄(과업내용서·과업지시서·공고문)을 함께 봅니다. 제목 줄은 길이를 제한해 본문 문장을
# 업무 낱말 근거로 읽지 않습니다.
_REMAINING_WORK_NAME_LINE = re.compile(
    r"용역\s*명|공고\s*명|사업\s*명|건\s*명|과업\s*내용서|과업\s*지시서|입찰\s*공고문|공고문"
)
_REMAINING_TITLE_LINE_MAX = 80
# 서울 원문 별표 1~4 는 낙찰하한율 열을 인쇄하지 않아 등록 규칙의 구간 율이 역산값입니다.
# 부산 원문 과업지시서도 청사·시설물 관리 공고에 설비 운전관리·기술 자격 배치를 함께
# 적는 경우가 많아, 인쇄 87.745% 가 단순노무 행 구간 율과 같아도 업무 목록과 충돌하면
# 행을 확정하지 않습니다. 인천은 예규 별표가 행별 산식·구간을 함께 실어 인쇄율 일치가
# 행 지목이 되므로 이 가드에서 뺍니다.
_REMAINING_TECHNICAL_GUARD_REGIONS = frozenset({_SEOUL_REGION_NAME, "부산광역시"})
# 과업 목록이 설비 운전·기술 자격 배치를 직접 요구하는 표기입니다. '설비유지보수'·
# '설비유지관리 점검'처럼 정기 점검만 적은 문장, 냉난방 설비의 설치·구성 설명, 법정
# 선임자 안내(소방안전관리자)는 인쇄율 근거와 어긋나는 기술 업무로 세지 않습니다.
_REMAINING_STRONG_TECHNICAL_WORK = re.compile(
    r"보일러|공조기|공기\s*조화기|중앙\s*제어실|통합\s*제어|통합\s*관제"
    r"|설비\s*운전|운전\s*[·ㆍ‧・,]?\s*유지|수\s*[·ㆍ‧・.]?\s*변전|변압기\s*설비"
    r"|기계\s*설비\s*(?:의\s*)?(?:운전|유지관리|유지보수|정비)"
    r"|(?:전기|소방|가스|승강기|에너지)\s*(?:기능사|산업기사|기사)\s*(?:이상|자격|소지|면허)"
    r"|자격을\s*갖춘\s*기술자\s*배치"
)
# '과업지시서 및 특수조건'처럼 파일명에 특수조건이 먼저 걸려 계약 문서로 분류되는
# 첨부도 실제 업무 목록을 담습니다. 기술 업무 충돌 가드에서만 이 이름표를 함께 봅니다.
_REMAINING_TASK_SPEC_NAME = re.compile(r"과업|지시서")


def _remaining_technical_work(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
) -> bool:
    """과업 목록이 설비 운전관리·기술 자격 배치를 요구하는지 봅니다.

    `_local_facility_work_evidence` 는 계약일반조건·특수조건 문서를 업무 목록이 아닌
    문서로 건너뜁니다. 다만 파일명에 과업지시서가 함께 적힌 첨부는 업무 목록을 담으므로
    이 가드에서만 함께 읽습니다. 정기 점검만 적은 문장과 법정 선임자 안내는 세지 않습니다.
    """
    for segment, text in prepared:
        kind = _document_kind(segment.file_name)
        if kind in _NON_EVIDENCE_DOCS:
            if _REMAINING_TASK_SPEC_NAME.search(segment.file_name) is None:
                continue
        elif kind == DOC_OTHER:
            continue
        if _REMAINING_STRONG_TECHNICAL_WORK.search(text.compact) is not None:
            return True
    return False


def _notice_positive_evidence(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
) -> bool:
    """공고문 계열 문서 본문에 적격심사 양성 근거 문장이 있는지 봅니다.

    R-H 가 부정 오탐을 되돌릴 때, 첨부 예규에만 근거가 있고 공고 본문에는 적격심사
    결정 문장이 없는 문서를 건드리지 않도록 하는 가드입니다.
    """
    for index, (segment, text) in enumerate(prepared):
        if _document_kind(segment.file_name) != DOC_NOTICE:
            continue
        if _positive_evidence(index, text, _file_priority(segment.file_name), segment.text):
            return True
    return False


def _reference_method_selection_negation(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
    text: _NormalizedText,
    start: int,
    end: int,
    *,
    file_name: str = "",
) -> bool:
    """예규 전문 첨부 문서의 공법선정 부정 문장을 공고 전체 부정에서 뺄지 봅니다.

    과업이 청소·경비처럼 단순 노무뿐이고 기준명만 인용한 공고여야 합니다. 기술 업무가
    섞인 공고나 공법선정이 실제 방식인 공고의 판정은 그대로 둡니다.

    R-H(2026-12-13): 업무가 '단순노무 외'(GENERAL) 행 하나로 읽히는 경우에도, 공고문
    본문에 적격심사 양성 문장이 있으면 같은 부정 오탐으로 봅니다. 예규 전문 첨부의
    공법선정 문장을 공고 전체 부정으로 읽어 `not_qualification` 이 되던 문서를
    되돌리기 위해서입니다. 공고문 본문 근거가 없으면 종전처럼 부정을 유지합니다.

    R-I(2026-12-16): 예규 전문 첨부는 문단 본문이 아니라 첨부 파일 이름으로 드러나는
    경우가 많습니다(`[개정전문] 지방자치단체 입찰 및 계약집행기준.hwpx`). 예규 전문
    문단의 공법선정 문장은 그 문서의 서술이므로, 공고 문서가 적격심사 기준을 인쇄한
    공고에서는 업무 행과 무관하게 공고 전체 부정에서 뺍니다.
    """
    if _METHOD_SELECTION_NEGATION_PHRASE not in text.compact[start:end]:
        return False
    if (
        _REFERENCE_GUIDELINE_DOCUMENT.search(text.compact) is None
        and _REFERENCE_GUIDELINE_DOCUMENT.search(file_name) is None
    ):
        return False
    if _notice_positive_evidence(prepared):
        return True
    technical, simple = _local_facility_work_evidence(prepared)
    row = _local_worklist_service_row(prepared, technical_work=technical, simple_work=simple)
    if row == "SIMPLE_LABOR":
        return True
    if row is not None:
        return False
    if not _notice_positive_evidence(prepared):
        return False
    if not any(
        _REMAINING_CORE4_WORK.search(title) is not None for title in _local_notice_titles(prepared)
    ):
        return False
    return (
        _local_standard_region(prepared) is not None or _remaining_rule_region(prepared) is not None
    )


def _local_standard_region(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
) -> str | None:
    """문서가 적격심사 기준으로 지목한 시·도를 하나로 줍니다.

    인용 문장과 업무 목록이 서로 다른 문단에 흩어져 있으면 문장 단위 인용 검사가 둘을
    잇지 못합니다. 이때 문서 전체에서 적격심사·세부기준을 적은 문장이 지목한 시·도가
    하나이면 그 시·도로 행을 정합니다. 시·도가 둘 이상이면 하나를 고르지 않습니다.
    """
    regions: set[str] = set()
    for _segment, text in prepared:
        for sentence in _local_sentences(text):
            if "적격심사" not in sentence and "세부기준" not in sentence:
                continue
            regions.update(
                _LOCAL_REGION_ALIASES[match.group()]
                for match in _LOCAL_REGION_PATTERN.finditer(sentence)
            )
    if len(regions) != 1:
        return None
    return next(iter(regions))


def _local_dispatch_labor_evidence(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
) -> bool:
    """근로자파견 등록 공고에서 파견 인력 업무가 운전·수행기사뿐인지 봅니다.

    공고문이 '근로자파견사업(업종코드 1172)' 등록을 요구하고 업무 목록이 수행기사·
    운전직 같은 파견 인력이면, 청소·경비 업무 낱말이 없어도 단순노무 행 대상입니다.
    """
    dispatch = False
    occupation = False
    for segment, text in prepared:
        kind = _document_kind(segment.file_name)
        if kind in _NON_EVIDENCE_DOCS or kind in (DOC_OTHER, DOC_GUIDE):
            continue
        compact = text.compact
        if _LOCAL_DISPATCH_LABOR.search(compact) is not None:
            dispatch = True
        if _LOCAL_DISPATCH_OCCUPATION.search(compact) is not None:
            occupation = True
        if dispatch and occupation:
            return True
    return False


def _local_worklist_service_row(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
    *,
    technical_work: bool,
    simple_work: bool,
    require_service_name: bool = False,
) -> str | None:
    """기준명만 인용한 공고의 별표 행을 과업 업무 목록으로 고릅니다.

    인용 문장에 별표 번호도 세부유형 표기도 없으면 문장만으로 '단순노무' 행과
    '단순노무 외' 행을 가를 수 없습니다. 이때 과업지시서·공고문 본문 목록이
    청소·경비·검침·순찰 같은 단순 노무뿐이고 설비 운전·정비나 기술 자격자 배치가
    없으면(technical_work·simple_work 는 _local_facility_work_evidence 가 읽습니다)
    단순노무 행을 고릅니다. 목록이 전문·특수 용역이거나 기술 업무가 섞이면 행을
    정하지 않고 None 입니다. 공고명 낱말 하나로 행을 정하지 않으며, 공고명에 업무
    낱말이 없으면 용역명·과업명 줄이 밝힌 업무만 근거로 씁니다.

    require_service_name 이면 공고명 낱말을 근거로 쓰지 않고 용역명·과업명 줄만
    읽습니다. 인용 문장과 업무 목록이 서로 다른 문단에 흩어진 문서를 문서 단위로
    보충할 때, 공고명만 보고 행을 정하지 않기 위해서입니다.
    """
    if technical_work:
        return None
    if not simple_work and not _local_dispatch_labor_evidence(prepared):
        return None
    titles = _local_notice_titles(prepared)
    labels: list[str] = []
    for title in titles:
        stripped = _LOCAL_DOC_TITLE_TOKENS.sub(" ", title)
        stripped = _LOCAL_ORG_NAME_TOKENS.sub(" ", stripped)
        labels.append(_LOCAL_SIMPLE_WORK_DAESANG.sub(r"\1 ", stripped))
    specialist: set[str] = set()
    for label in labels:
        specialist.update(match.group() for match in _LOCAL_SPECIALIST_SERVICE_WORK.finditer(label))
    if specialist and specialist != _LOCAL_SPECIALIST_FACILITY_NOUN:
        return None
    if _local_dispatch_labor_evidence(prepared):
        return "SIMPLE_LABOR"
    if not require_service_name and any(
        _LOCAL_SIMPLE_WORK_WORDS.search(label) is not None for label in labels
    ):
        return "SIMPLE_LABOR"
    for segment, text in prepared:
        kind = _document_kind(segment.file_name)
        if kind in _NON_EVIDENCE_DOCS or kind in (DOC_OTHER, DOC_GUIDE):
            continue
        for sentence in _local_sentences(text):
            for match in _LOCAL_WORKLIST_SERVICE_NAME.finditer(sentence):
                name = match.group(1)
                if "용역" not in name:
                    continue
                if _LOCAL_SIMPLE_WORK_LIST.search(name) is not None:
                    return "SIMPLE_LABOR"
    return None


def _local_legacy_simple_row(context: Sequence[str]) -> bool:
    """종전(기준 코드) 판정처럼 공고명 낱말만으로 단순노무 행이 확정되는지 봅니다.

    종전 코드는 제목에 기술·전문 낱말이 하나라도 있으면 단순노무로 확정하지 않고,
    없으면 단순노무 업무 낱말만으로 확정했습니다. 이미 단순노무 행 키를 받던 공고에서
    키를 회수하지 않으려면 이 판정을 그대로 재현해야 합니다.
    """
    if any(_LOCAL_NON_SIMPLE_WORK_WORDS.search(text) is not None for text in context):
        return False
    return any(_LOCAL_SIMPLE_WORK_WORDS.search(text) is not None for text in context)


def _local_context_service_type(
    context: Sequence[str],
    region_name: str | None = None,
    *,
    technical_work: bool = False,
    simple_work: bool = False,
    allow_simple_rescue: bool = False,
) -> str | None:
    """공고명 업무 낱말로 별표 1 의 행이나 단순노무 계열을 정합니다.

    문서 종류 표기를 지운 공고명에서 업무 낱말을 읽습니다. 기술·전문 용역 표지가 한
    제목에라도 있으면 그 공고는 단순노무로 확정하지 않습니다. 방역·차량 임차·폐토사
    처리·행사 대행처럼 업무 낱말 하나가 우연히 겹치는 공고를 단순노무로 잘못 읽으면
    낙찰하한율이 달라지므로, 확실할 때만 단순노무로 봅니다.

    부산·서울·울산·전북·충북처럼 별표 1 하나가 '단순노무 외'와 '단순노무' 행을 함께
    싣는 시·도에서는 업무 낱말이 단순노무로 읽히지 않고 기술·전문 업무로만 읽히면
    '단순노무 외' 행(GENERAL)을 고릅니다. 폐기물·보험·소프트웨어처럼 전용 별표가
    따로 있는 유형은 이 폴백으로 확정하지 않습니다.

    다만 청사관리·건물관리·시설(물)관리는 이름만으로 행을 정하지 않습니다. 과업지시서
    업무 목록이 청소·경비·검침·순찰뿐이면 단순노무 행이고, 기계·전기·소방·방재실·
    보일러·공조·승강기 등 설비 운전관리가 들어 있거나 기술 자격자 배치를 요구하면
    공고명이 청사·시설물 관리여도 행을 확정하지 않습니다. 업무 목록을 확인할 수 없으면
    제목이 단순 노무 업무를 함께 열거할 때만 단순노무 행을 고릅니다.
    """
    sanitized = [_LOCAL_DOC_TITLE_TOKENS.sub(" ", text) for text in context]
    sanitized = [_LOCAL_ORG_NAME_TOKENS.sub(" ", text) for text in sanitized]
    sanitized = [_LOCAL_SIMPLE_WORK_DAESANG.sub(r"\1 ", text) for text in sanitized]
    has_non_simple = any(
        _LOCAL_NON_SIMPLE_WORK_WORDS.search(text) is not None for text in sanitized
    )
    has_simple = any(_LOCAL_SIMPLE_WORK_WORDS.search(text) is not None for text in sanitized)
    if region_name in _LOCAL_AMBIGUOUS_ANNEX_ROW_REGIONS:
        facility = any(
            _LOCAL_FACILITY_MANAGEMENT_WORK.search(text) is not None for text in sanitized
        )
        if facility:
            if _local_legacy_simple_row(context):
                # 종전 판정이 이미 단순노무 행으로 확정한 공고는 키를 회수하지 않습니다.
                return "SIMPLE_LABOR"
            if any(_LOCAL_FACILITY_TECHNICAL_WORK.search(text) is not None for text in sanitized):
                return None
            # 과업 목록에 설비 운전관리나 기술 자격자 배치가 있으면 공고명이 청사·시설물
            # 관리여도 확정하지 않습니다. 제목의 청소·경비 열거보다 본문 업무 목록을
            # 먼저 봅니다.
            if technical_work:
                return None
            # 제목이 청소·경비처럼 단순 노무 업무를 함께 열거하면 그 열거를 업무 근거로
            # 봅니다. 청사관리·시설관리라는 이름만 있으면 행을 정하지 않고, 과업 목록이
            # 단순 노무뿐일 때만 단순노무 행을 고릅니다.
            if any(_LOCAL_SIMPLE_WORK_TITLE_HINT.search(text) is not None for text in sanitized):
                return "SIMPLE_LABOR"
            if simple_work and allow_simple_rescue:
                return "SIMPLE_LABOR"
            return None
        if has_non_simple and has_simple:
            # 같은 업무라도 첨부 제목에 기술·전문 낱말이 하나 붙는지로 행이 뒤집히지
            # 않도록, 두 갈래 낱말이 함께 읽히면 행을 확정하지 않습니다.
            return None
    if has_non_simple:
        if region_name not in _LOCAL_AMBIGUOUS_ANNEX_ROW_REGIONS:
            return None
        if any(
            pattern.search(text) is not None
            for text in sanitized
            for pattern in _LOCAL_SPECIAL_ANNEX_WORK.values()
        ):
            return None
        return "GENERAL"
    if has_simple:
        return "SIMPLE_LABOR"
    return None


def _local_edition_effective_rule_key(
    region_name: str,
    service_type: str,
    notice_date: date | None,
) -> str | None:
    """그 시·도·세부유형에서 공고일에 효력이 있는 규칙이 정확히 하나면 그 키를 줍니다."""
    if notice_date is None:
        return _local_representative_rules().get((region_name, service_type))
    editions = _local_rule_editions().get((region_name, service_type), ())
    in_effect = [edition for edition in editions if edition.applies_on(notice_date)]
    return in_effect[0].rule_id if len(in_effect) == 1 else None


def _local_rule_citation_matches(compact: str, rule_id: str) -> bool:
    """인용 문장의 예규·공고 번호와 추정가격 구간이 후보 규칙과 맞는지 봅니다."""
    numbers, bounds = _local_rule_cross_check().get(rule_id, (frozenset(), frozenset()))
    cited = _local_edition_numbers(compact)
    if not cited <= numbers:
        return False
    stated = _LOCAL_STATED_PRICE_UPPER.search(compact)
    if stated is None or not bounds:
        return True
    return int(stated.group(1)) * 100_000_000 in bounds


_LOCAL_CONTEXT_SERVICE_FALLBACKS: dict[str, dict[str, str]] = {
    # 경상남도는 생활폐기물·청사관리 외에 단순노무 전용 별표가 없습니다. 공고명 업무
    # 낱말(청소·경비·시설관리)로 단순노무를 고른 공고가 일반용역 별표 1 의 금액 구간을
    # 인용하면 그 별표의 일반용역 규칙을 씁니다.
    "경상남도": {"SIMPLE_LABOR": "GENERAL"},
    # 전남광주통합특별시와 충청남도는 일반용역·단순노무 행이 따로 없고 시설분야 별표만
    # 등록되어 있습니다. 두 지역 일반용역 기준을 인용한 공고는 시설분야 별표로 읽습니다.
    "전남광주통합특별시": {"GENERAL": "FACILITY", "SIMPLE_LABOR": "FACILITY"},
    "충청남도": {"GENERAL": "FACILITY", "SIMPLE_LABOR": "FACILITY"},
}
# 별표 인용 문장에 금액 구간 표기('5억원 미만')가 함께 있으면 특수 분야 별표라도 그
# 별표가 가리키는 세부유형을 확정할 만큼 구체적입니다. 예: '충청남도 일반용역 적격심사
# 세부기준 [별표1] "5억원 미만" 기준'처럼 공고문이 적용 구간을 직접 밝힌 경우입니다.
_LOCAL_STATED_PRICE_BAND = re.compile(r"\d+\s*억\s*원?\s*미만")
# 인용 문장이 '추정가격 2억원 미만'처럼 금액 구간을 직접 밝히면 그 구간을 실은 별표를
# 씁니다. 원문 표기가 '2억미만'처럼 '원'을 줄여 쓴 경우도 읽습니다.
_LOCAL_CONTEXT_PRICE_BAND = re.compile(r"추정가격\s*(\d+)\s*억(?:원)?\s*미만")
# 금액 구간을 직접 밝힌 일반용역 인용에 쓸 세부유형. 경상남도 일반용역 세부기준은
# 별표 1 이 금액 구간(2억원·5억원·10억원)을 싣고 단순노무 전용 별표가 없어, 공고문이
# '추정가격 2억원 미만'을 적으면 그 별표의 일반용역 표를 적용한 것입니다.
_LOCAL_PRICE_BAND_SERVICE_FALLBACKS: dict[str, str] = {"경상남도": "GENERAL"}
# 문장 경계에서 끊긴 기준 인용(기준 이름과 적용 어구·금액 구간이 서로 다른 문장에 놓인
# 사례)을 다음 문장과 붙여 다시 읽는 지역입니다. SRC1 조사에서 경남·충남 공고문에 그런
# 사례가 확인되어 두 지역만 둡니다. 다른 지역은 홀로 읽은 문장 결과를 그대로 씁니다.
_LOCAL_JOIN_REGIONS = ("경상남도", "충청남도")


def _local_notice_full_titles(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
) -> list[str]:
    """임차·구매 표지를 읽으려고 '용역명' 줄을 줄이지 않고 모읍니다.

    `_local_notice_titles` 는 업무 낱말 판정에 40자까지만 쓰지만, 임차·장비 표지는
    제목 뒤쪽에 붙는 경우가 많아 그 판정에는 잘리지 않은 제목이 필요합니다.
    """
    titles: list[str] = []
    for segment, text in prepared:
        kind = _document_kind(segment.file_name)
        if kind in _NON_EVIDENCE_DOCS or kind == DOC_OTHER:
            continue
        titles.extend(match.group(1) for match in _LOCAL_NOTICE_TITLE.finditer(text.display))
    return titles


def _local_annex_cut_tail(compact: str) -> bool:
    """별표 번호 뒤가 구간 번호뿐인 줄은 종전 규칙이 세부유형을 확정하지 않던 줄입니다."""
    last = list(_LOCAL_ANNEX_REF.finditer(compact))
    if not last:
        return False
    return re.fullmatch(r"[\s\])}]*\d*\s*[.)]?\s*", compact[last[-1].end() :]) is not None


def _local_ambiguous_annex_row(
    citation: str,
    titles: Sequence[str],
    region_name: str,
    rental_titles: Sequence[str] | None = None,
    *,
    new_shape: bool = False,
    technical_work: bool = False,
    simple_work: bool = False,
) -> tuple[bool, str | None]:
    """별표 1 이 '단순노무 외'와 '단순노무' 행을 함께 실은 시·도의 행을 고릅니다.

    새로 인용으로 인정한 문장(결정 어구 없이 별표·구간만 적은 줄이나 다음 줄로 끊긴
    별표 줄)에서 별표 번호가 아니라 공고명 업무 낱말과 본문 업무 목록으로 행을 정합니다.
    인천 별표 1 처럼 레지스트리가 한 세부유형으로만 매핑한 경우에도 행을 나눠 읽어, 같은
    공고의 다른 인용 문장과 세부유형이 갈려 키가 사라지지 않게 합니다. 종전부터 결정
    어구로 인정한 문장은 base 판정을 그대로 두어 기존 키를 지우지 않습니다.
    과업 목록에 설비 운전관리·기술 자격 배치가 있으면(technical_work) 행을 확정하지
    않고, 목록이 단순 노무뿐이면(simple_work) 단순노무 행을 고릅니다.
    handled 가 False 면 이 경로가 문장을 다루지 않으므로 호출부의 기존 경로가 봅니다.
    """
    if not new_shape or region_name not in _LOCAL_AMBIGUOUS_ANNEX_ROW_REGIONS:
        return False, None
    tokens = {_annex_token(match.group(1)) for match in _LOCAL_ANNEX_REF.finditer(citation)}
    if tokens != {"1"}:
        return False, None
    if _LOCAL_SIMPLE_CATEGORY.search(citation) is not None:
        return True, "SIMPLE_LABOR"
    row = _local_context_service_type(
        titles,
        region_name,
        technical_work=technical_work,
        simple_work=simple_work,
        allow_simple_rescue=True,
    )
    work_titles = rental_titles if rental_titles is not None else titles
    registry_row = _local_annex_service_types().get((region_name, "1"))
    if (
        row == "GENERAL"
        and registry_row is None
        and any(_LOCAL_RENTAL_GOODS_WORK.search(title) is not None for title in work_titles)
    ):
        # 레지스트리가 별표 1 을 어느 행으로도 확정하지 않은 시·도에서 임차·구매 공고에
        # 업무 근거 없이 '단순노무 외' 행을 붙이지 않습니다. 인천처럼 레지스트리가
        # 별표 1 을 한 행으로 확정한 시·도는 base 판정을 그대로 둡니다.
        return True, None
    return True, row


def _local_context_rule_key(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
    notice_date: date | None,
    gb_edition: str | None = None,
) -> str | None:
    """별표·업무 낱말로 세부유형을 보충해 시·도 기준 키를 확정합니다.

    문서에 다른 근거 키가 전혀 없을 때만 쓰는 마지막 수단입니다. 인용 문장이 한 시·도만
    지목하고 그 시·도의 일반용역 세부기준을 적용한다고 밝히면, 별표 표기(판본 포함)나
    구분 표기, 공고명 업무 낱말 순서로 세부유형을 정합니다. 업무 낱말은 공고일이 있어야
    쓰며(날짜 없는 정답 세트 평가 동작 보존), 정한 세부유형의 후보 규칙이 정확히 하나이고
    인용 예규·공고 번호와 추정가격 구간이 그 규칙과 맞을 때만 키를 냅니다. 문장마다 다른
    키가 나오면 하나를 고르지 않으며, '단순노무 외'를 함께 실은 별표 목록이나 문장 끝에서
    끊긴 별표 번호, 주제 표지가 없는 특수 분야(폐기물·시설·보험·소프트웨어) 별표는
    세부유형을 확정하지 않습니다.
    """
    titles = _local_notice_titles(prepared)
    full_titles = titles + _local_notice_full_titles(prepared)
    technical_work, simple_work = _local_facility_work_evidence(prepared)
    explicit_types: dict[str, str | None] = {}

    def _resolve(citation: str, compact: str, window: Sequence[str]) -> tuple[str | None, bool]:
        """인용 하나가 확정하는 키와, 그 키가 업무 목록 보충(rescued)인지 함께 줍니다."""
        rescued_row = False
        if not _local_citation_shape(citation) or _is_attached_document_row(citation):
            return None, rescued_row
        regions = {
            _LOCAL_REGION_ALIASES[match.group()]
            for match in _LOCAL_REGION_PATTERN.finditer(citation)
        }
        if len(regions) != 1:
            return None, rescued_row
        region_name = next(iter(regions))
        # 별표 목록은 '4. 추정가격 ... 가-1.단순노무 외의 용역'처럼 다음 문장으로
        # 이어집니다. 인용 문장이나 바로 뒤 문장이 '단순노무 외'를 함께 실으면
        # 한 세부유형으로 확정하지 않습니다.
        if any(_LOCAL_MIXED_SUBTYPE.search(item) is not None for item in window):
            return None, rescued_row
        new_shape = _DANGLING_ANNEX_ENUMERATION.search(
            compact
        ) is not None or not _has_local_citation_verb(compact)
        handled, row_type = _local_ambiguous_annex_row(
            citation,
            titles,
            region_name,
            full_titles,
            new_shape=new_shape,
            technical_work=technical_work,
            simple_work=simple_work,
        )
        annex_type = _local_annex_service_type(citation, gb_edition)
        service_type = row_type if handled else annex_type
        if _LOCAL_SIMPLE_ROW_LABEL.search(citation) is not None:
            # '일반용역(단순노무용역)'처럼 인용 문장이 별표 1 안의 단순노무 행을 직접
            # 적으면, 레지스트리 별표표가 그 별표를 일반용역으로만 매핑해도 단순노무
            # 행을 고릅니다(인천 별표 1).
            service_type = "SIMPLE_LABOR"
        elif (
            handled
            and simple_work
            and annex_type is not None
            and _GENERAL_ROW_UNDER_2EOK.search(citation) is not None
        ):
            # 공고문이 '[별표 1] 4. 추정가격 2억원 미만인 일반용역'처럼 별표 안의
            # 마지막 구간 행을 직접 지목하면 그 별표의 세부유형 매핑을 우선합니다.
            # 이 구간은 인천 별표 1 에서 단순노무용역까지 포함하므로 업무 목록만으로
            # 단순노무 행을 고르면 공고문이 지목한 행과 어긋납니다(인천 가좌 사례).
            # 다른 구간(5억~2억 등)은 종전 판정을 그대로 둡니다.
            service_type = annex_type
        if service_type is not None:
            # '...[별표2]'로 문장이 끊기고 세부유형·구간이 다음 문장으로 넘어가면
            # 별표 번호만으로 세부유형을 확정하지 않습니다. 인용 문장이 다음 줄의
            # 추정가격 구간과 이어 읽힌 경우에는 그 인용을 온전한 문장으로 봅니다.
            # 다만 두 후보 지역(대전·경북)의 현행 판본은 별표표가 세부유형을 하나로
            # 정하므로, 별표가 문장 끝에서 끊겼다고 공고명 업무 낱말로 대신 고르지
            # 않습니다. 대신 _local_word_fallback_rule_key 가 별표표를 먼저 읽습니다.
            annex_text = compact if region_name in _LOCAL_WORD_RULES else citation
            last_annex = list(_LOCAL_ANNEX_REF.finditer(annex_text))
            if (
                last_annex
                and re.fullmatch(r"[\s\])}]*\d*\s*[.)]?\s*", annex_text[last_annex[-1].end() :])
                is not None
            ):
                service_type = None
                if region_name in _LOCAL_WORD_RULES and (
                    region_name != _GB_REGION_NAME or gb_edition == _GB_CURRENT_EFFECTIVE_DATE
                ):
                    return None, rescued_row
        if service_type is not None:
            # 폐기물·시설·보험·소프트웨어 별표는 공고 주제가 그 분야라는 표지가
            # 함께 있어야 합니다. 표지가 없으면 별표 번호만으로 키를 내지 않습니다.
            # 다만 청사 경비처럼 공고명이 시설 표지를 쓰지 않는 시설분야용역 인용이
            # 금액 구간을 직접 밝히면 그 별표를 적용 기준으로 읽습니다.
            special = _LOCAL_SPECIAL_ANNEX_WORK.get(service_type)
            if (
                special is not None
                and not any(special.search(title) is not None for title in titles)
                and (
                    service_type != "FACILITY" or _LOCAL_STATED_PRICE_BAND.search(citation) is None
                )
            ):
                return None, rescued_row
        if service_type is None and _LOCAL_SIMPLE_CATEGORY.search(citation) is not None:
            service_type = "SIMPLE_LABOR"
        if (
            not handled
            and service_type is None
            and region_name in _LOCAL_GENERAL_CATEGORY_REGIONS
            and _LOCAL_GENERAL_CATEGORY.search(citation) is not None
        ):
            service_type = "GENERAL"
        band_fallback = False
        if (
            service_type is None
            and _LOCAL_CONTEXT_PRICE_BAND.search(citation) is not None
            # '정보통신용역 적격심사 세부기준'처럼 문장이 다른 세부유형을 직접 밝히면
            # 금액 구간만 보고 일반용역으로 확정하지 않습니다.
            and _local_service_type(citation) in (None, "GENERAL")
        ):
            service_type = _LOCAL_PRICE_BAND_SERVICE_FALLBACKS.get(region_name)
            # 금액 구간을 직접 밝힌 인용으로 세부유형을 정한 경우는 업무 근거가 있는
            # 인용이므로, 아래 임차·구매 표지 차단을 적용하지 않습니다.
            band_fallback = service_type is not None
        if service_type is None:
            if notice_date is None:
                return None, rescued_row
            service_type = _local_context_service_type(
                titles,
                region_name,
                technical_work=technical_work,
                simple_work=simple_work,
            )
            if service_type is None and _LOCAL_ANNEX_REF.search(citation) is None:
                # 별표·세부유형 표기 없이 기준명만 인용한 문장은 공고명 업무 낱말로
                # 행이 갈리지 않을 때 과업 업무 목록으로 행을 고릅니다. 이 보충은
                # 인용 문장만으로 키를 내지 못한 문서에서만 쓰므로, 같은 문서의 다른
                # 문장이 확정한 키와 경합해 그 키를 지우지 않습니다(rescued).
                service_type = _local_worklist_service_row(
                    prepared,
                    technical_work=technical_work,
                    simple_work=simple_work,
                )
                if service_type is not None:
                    rescued_row = True
            if service_type is not None and region_name in _LOCAL_WORD_RULES:
                # 업무 낱말 폴백 지역에서 인용 문장이 세부유형 낱말을 밝혔는데
                # 공고명 업무 낱말이 다른 세부유형을 가리키면, 낱말로 인용을
                # 뒤집지 않고 키를 비웁니다.
                if region_name not in explicit_types:
                    explicit_types[region_name] = _local_citation_service_type(
                        prepared, region_name
                    )
                explicit_type = explicit_types[region_name]
                if explicit_type is not None and explicit_type != service_type:
                    service_type = None
            # 공고명 업무 낱말이 단순노무로 읽히지 않을 때 '단순노무 외' 행을
            # 고르려면 문장이 그 시·도 별표를 직접 인용하고 업무가 임차·구매가
            # 아니어야 합니다. 근거가 없으면 낙찰하한율이 다른 키를 만들지 않습니다.
            if service_type == "GENERAL" and (
                _LOCAL_ANNEX_REF.search(citation) is None
                or any(_LOCAL_RENTAL_GOODS_WORK.search(title) is not None for title in full_titles)
            ):
                return None, rescued_row
        if service_type is None:
            return None, rescued_row
        key = _local_edition_effective_rule_key(region_name, service_type, notice_date)
        if key is None:
            # 경상남도는 단순노무 전용 별표가 없어, 업무 낱말로 단순노무를 고른 공고가
            # 일반용역 별표 1 의 금액 구간을 인용하면 그 별표의 일반용역 규칙을 씁니다.
            replacement = _LOCAL_CONTEXT_SERVICE_FALLBACKS.get(region_name, {}).get(service_type)
            if replacement is not None:
                key = _local_edition_effective_rule_key(region_name, replacement, notice_date)
        if key is None or not _local_rule_citation_matches(citation, key):
            return None, rescued_row
        # 임차·구매 공고에 '단순노무 외' 행을 붙이지 않습니다. 다만 종전 규칙이
        # 같은 문장을 결정 어구와 함께 인용으로 인정해 이미 키를 내던 경우는
        # 그대로 두어 base 판정 키를 지우지 않습니다.
        if (
            service_type == "GENERAL"
            and not band_fallback
            and any(_LOCAL_RENTAL_GOODS_WORK.search(title) is not None for title in full_titles)
            and not (
                _has_local_citation_verb(compact)
                and not _local_annex_cut_tail(compact)
                and _local_rule_citation_matches(compact, key)
            )
        ):
            return None, rescued_row
        return key, rescued_row

    def _collect(join: bool) -> tuple[list[str], list[str]]:
        found: list[str] = []
        rescued: list[str] = []
        for position, (segment, text) in enumerate(prepared):
            sentences = _local_sentences(text)
            next_sentences: list[str] = []
            if (
                position + 1 < len(prepared)
                and prepared[position + 1][0].file_name == segment.file_name
            ):
                next_sentences = _local_sentences(prepared[position + 1][1])
            for index, compact in enumerate(sentences):
                window = list(sentences[index : index + 2])
                candidates = [compact]
                if join and any(name in compact for name in _LOCAL_JOIN_REGIONS):
                    if index + 1 < len(sentences):
                        candidates.append(compact + sentences[index + 1])
                    if next_sentences:
                        candidates.append(compact + next_sentences[0])
                        window.extend(next_sentences[:1])
                citations: list[str] = []
                for candidate in candidates:
                    citation = (
                        candidate
                        if candidate != compact
                        else _join_local_citation_fragments(compact, sentences, index)
                    )
                    if citation not in citations:
                        citations.append(citation)
                for citation in citations:
                    key, rescued_row = _resolve(citation, compact, window)
                    if key is not None:
                        if rescued_row:
                            # 업무 목록 보충으로 고른 키는 문서의 다른 문장이 인용으로
                            # 확정한 키보다 뒤에 둡니다. 확정 키가 하나라도 있으면 그
                            # 키를 그대로 쓰고, 없을 때만 이 보충 키를 씁니다.
                            if key not in rescued:
                                rescued.append(key)
                        elif key not in found:
                            found.append(key)
                        # 한 문장에서 키가 나오면 이어 붙인 후보는 보지 않습니다.
                        break
        return found, rescued

    # 홀로 읽어 키가 나오는 문장만으로 기준 동작을 그대로 재현합니다. 문장 경계에서
    # 끊긴 인용(예: '4. 추정가격 2억원' / '미만인 일반용역 평가기준')은 그 문장만으로는
    # 키가 나오지 않으므로, 그때만 다음 문장과 붙여 다시 읽습니다.
    found, rescued = _collect(join=False)
    if found:
        if len(found) == 1:
            return found[0]
        return None
    joined, joined_rescued = _collect(join=True)
    if joined:
        if len(joined) == 1:
            return joined[0]
        return None
    rescued = rescued + [key for key in joined_rescued if key not in rescued]
    if len(rescued) == 1:
        return rescued[0]
    if notice_date is not None:
        # 기준 인용과 업무 목록이 서로 다른 문단에 있어 문장 단위 검사가 둘을 잇지
        # 못한 문서는, 문서 전체에서 시·도가 하나로 정해지고 업무 목록이 단순
        # 노무뿐일 때 그 시·도의 단순노무 행을 씁니다.
        document_region = _local_standard_region(prepared)
        if (
            document_region is not None
            and document_region not in _LOCAL_WORD_RULES
            and _local_worklist_service_row(
                prepared,
                technical_work=technical_work,
                simple_work=simple_work,
                require_service_name=True,
            )
            == "SIMPLE_LABOR"
        ):
            return _local_edition_effective_rule_key(document_region, "SIMPLE_LABOR", notice_date)
        # 별표·세부유형 표기 없이 '추정가격 … 미만/이상인 용역' 구간이나 '단순노무 외의
        # 용역' 행 이름만 적은 공고는 그 시·도 판본의 일반용역(단순노무 외) 행을 씁니다.
        # 원문에 그 행이 없거나 인용 구간이 후보 규칙과 맞지 않으면 키를 만들지 않습니다.
        return _local_general_row_rule_key(prepared, notice_date, technical_work=technical_work)
    return None


def _strip_local_issuer_name(text: str) -> str:
    """공고명에서 발주기관 이름을 지웁니다.

    '대전시설관리공단 청소용역'의 '시설관리'는 발주기관 이름이지 업무가 아니므로,
    기관 표기를 먼저 지운 뒤 업무 낱말을 읽습니다.
    """
    return _LOCAL_ISSUER_NAME.sub(" ", text)


def _has_simple_labor_cost_basis(text: str) -> bool:
    """원문이 원가계산서 단순노무종사원 노임단가를 인건비 기준단가로 적용하는지 봅니다."""
    return _SIMPLE_LABOR_COST_BASIS.search(text) is not None


def _local_reference_regions(prepared: Sequence[tuple[TextSegment, _NormalizedText]]) -> set[str]:
    """문서가 인용한 시·도 일반용역 적격심사 세부기준의 시·도 집합입니다.

    기준 이름 인용만 보고 적용 어구는 요구하지 않습니다. 인용 문장에 적용 어구가 없는
    공고도 업무 낱말 폴백 대상이기 때문입니다. 대신 이 폴백은 문서에 키가 하나도 없을
    때만 돌므로, 기준 이름만 나열한 참고 문단은 다른 근거 키를 밀어내지 않습니다.
    """
    regions: set[str] = set()
    for _segment, text in prepared:
        for compact in _local_sentences(text):
            if "적격심사" not in compact or "일반용역" not in compact:
                continue
            if "세부기준" not in compact and "세부지침" not in compact:
                continue
            region_name = _local_region_name(compact)
            if region_name is not None:
                regions.add(region_name)
    return regions


def _local_work_context(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
) -> tuple[str, str]:
    """업무 낱말을 읽을 공고명 문맥과 원가조건 확인용 원문 전체 텍스트를 함께 줍니다.

    업무 낱말은 공고명(용역명·사업명·첨부 제목)에서만 읽습니다. 본문의 용역내용·업무개요
    문장은 업무 범위를 소개하는 서술이라, 같은 공고의 인용 기준이 다른 세부유형을 밝혀도
    (예: 소프트웨어용역 별표 인용 + 본문 '청소' 열거) 적용 세부유형을 뒤집습니다. 그래서
    본문은 경상북도 원가조건(_has_simple_labor_cost_basis)만 확인하고 업무 낱말 근거로
    쓰지 않습니다. 공고명은 발주기관 이름을 지운 뒤 비교합니다.
    """
    titles = [_strip_local_issuer_name(title) for title in _local_notice_titles(prepared)]
    body = " ".join(text.compact for _segment, text in prepared)
    return " ".join(titles), body


def _local_word_fallback_rule_key(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
    notice_date: date | None,
    gb_edition: str | None,
) -> str | None:
    """일반용역 후보가 둘인 대전·경북 공고의 세부유형을 업무 낱말로 보충합니다.

    조건은 조사 문서 6.3·6.4절과 같습니다. 문서가 한 시·도의 일반용역 세부기준만
    인용하고, 공고명 낱말이 한 규칙 묶음에만 걸리며, 충돌 낱말이 없고, 공고일로 판본을
    고를 수 있을 때만 그 규칙 키를 냅니다. 별표 번호가 하나이고 그 시·도의 별표표가
    세부유형을 하나로 정하면 별표를 업무 낱말보다 먼저 쓰며, 인용 문장이 별표나
    세부유형을 명시했는데 낱말 쪽 세부유형과 다르면 키를 내지 않습니다. 경상북도
    단순노무는 원가조건이 함께 있어야 하고, 예규 제1571호 시행 전 공고는 별표 번호
    의미가 달라 폴백을 쓰지 않습니다.
    """
    if notice_date is None:
        return None
    regions = _local_reference_regions(prepared)
    if len(regions) != 1:
        return None
    region_name = next(iter(regions))
    word_rules = _LOCAL_WORD_RULES.get(region_name)
    if word_rules is None:
        return None
    guard = _LOCAL_WORD_FALLBACK_EDITION_GUARDS.get(region_name)
    if guard is not None and notice_date < date.fromisoformat(guard):
        return None
    context, body = _local_work_context(prepared)
    if any(word in context for word in _LOCAL_WORD_CONFLICTS.get(region_name, ())):
        return None
    service_type = _local_single_annex_type(prepared, region_name, gb_edition)
    if service_type is None or service_type not in word_rules:
        hits = {
            candidate
            for candidate, words in word_rules.items()
            if any(word in context for word in words)
        }
        if len(hits) != 1:
            return None
        service_type = hits.pop()
    # 공고문이 별표·세부유형을 명시하면(예: '[별표 1-2] 소프트웨어용역') 업무 낱말이 그와
    # 다른 세부유형을 가리켜도 낱말 쪽 키를 내지 않습니다. 인용이 확정한 세부유형의 규칙이
    # 레지스트리에 없으면(대전 소프트웨어) 다른 별표로 근사하지 않고 키를 비웁니다.
    explicit = _local_citation_service_type(prepared, region_name)
    if explicit is not None and explicit != service_type:
        return None
    if (
        region_name == _GB_REGION_NAME
        and service_type == "SIMPLE_LABOR"
        and not _has_simple_labor_cost_basis(body)
    ):
        return None
    return _local_edition_effective_rule_key(region_name, service_type, notice_date)


def _local_citation_service_type(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
    region_name: str,
) -> str | None:
    """문서의 시·도 기준 인용 문장이 세부유형 낱말로 밝힌 세부유형을 줍니다.

    별표 번호는 읽지 않습니다. 대전 `[별표 6]` 은 입찰가격평가기준을 가리키는 공통
    별표라 세부유형 별표가 아니고, 레지스트리 별표표도 이 번호를 폐기물로 적고 있습니다.
    문장에 적힌 세부유형 낱말(소프트웨어용역·청소·시설물경비·시설물관리용역 등)만 읽고,
    문장마다 다른 세부유형이 나오면 하나를 고르지 않고 None 입니다.
    """
    found: set[str] = set()
    for _segment, text in prepared:
        for compact in _local_sentences(text):
            if _local_region_name(compact) != region_name:
                continue
            if not _local_citation_shape(compact):
                continue
            service_type = _local_service_type(compact)
            if service_type is not None:
                found.add(service_type)
    return next(iter(found)) if len(found) == 1 else None


def _local_single_annex_type(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
    region_name: str,
    gb_edition: str | None,
) -> str | None:
    """문서 인용 문장의 별표 번호 하나가 그 시·도에서 가리키는 세부유형을 줍니다."""
    for _segment, text in prepared:
        for compact in _local_sentences(text):
            if _local_region_name(compact) != region_name:
                continue
            tokens = {_annex_token(match.group(1)) for match in _LOCAL_ANNEX_REF.finditer(compact)}
            if len(tokens) != 1:
                continue
            annex_type = _local_annex_service_type(compact, gb_edition)
            if annex_type is not None:
                return annex_type
    return None


def _local_citation_shape(compact: str) -> bool:
    """문장이 시·도 일반용역 적격심사 세부기준 인용 모양인지 봅니다(세부유형 제외)."""
    if "적격심사" not in compact:
        return False
    if "일반용역" not in compact and "청사관리" not in compact:
        return False
    from src.app.services.judge.plugins.method_reclass import LOCAL_QUOTED_SHORT_CITATION

    if (
        "세부기준" not in compact
        and "세부지침" not in compact
        and LOCAL_QUOTED_SHORT_CITATION.search(compact) is None
    ):
        return False
    # '[별표1]4. 추정가격 5억원 미만 2억원 이상인 용역'처럼 별표 번호와 추정가격
    # 구간을 함께 밝힌 문장은 참고 목록이 아니라 적용 근거 문장입니다. 기준명·별표·
    # 구간이 한 문장에 있으면 결정 어구가 다음 문장으로 넘어가도 인용으로 읽습니다.
    if not _has_local_citation_verb(compact) and (
        _LOCAL_ANNEX_REF.search(compact) is None or "추정가격" not in compact
    ):
        return False
    return _local_region_name_with_shorthand(compact) is not None


# '[별표1]4.'·'〈별표1〉의3.'처럼 별표를 닫은 뒤 구간 번호만 남은 문장은 다음 줄의
# '추정가격 … 구간'과 한 문장입니다. 문장 분할을 바꾸면 같은 단락을 읽는 다른 규칙
# 경로까지 달라지므로, 시·도 기준 인용 폴백 안에서만 두 문장을 이어 읽습니다.
_DANGLING_ANNEX_ENUMERATION = re.compile(r"[\])}〉】>]\s*(?:의\s*)?[^\s.]{0,2}\d+\.$")


def _join_annex_band_sentence(compact: str, sentences: Sequence[str], index: int) -> str:
    """별표 닫힘 뒤 구간 번호만 남은 인용 문장을 다음 추정가격 문장과 잇습니다."""
    if _DANGLING_ANNEX_ENUMERATION.search(compact) is None:
        return compact
    if index + 1 >= len(sentences):
        return compact
    following = sentences[index + 1]
    if not following.startswith("추정가격"):
        return compact
    return compact + following


# 기준 이름 괄호 안 시행일('인천광역시 일반용역 적격심사 세부기준(2025. 12. 24. 시행)')은
# 문장 분할이 날짜마다 마침표를 문장 끝으로 읽어 여러 조각으로 끊습니다. 시·도 기준
# 인용 폴백 안에서만 그 조각을 다시 이어, 별표·구간·세부유형 표기가 같은 인용으로
# 읽히게 합니다.
_OPEN_DATE_FRAGMENT = re.compile(r"\(\s*(?:19|20)\d{2}\.$")
# 인천 공고문은 기준 이름 괄호 안 발령일을 '예규 제484호, 2024. 11. 18.)'처럼 쉼표로
# 적습니다. 이 형태는 문장 분할이 '2024.' 뒤에서 끊어 별표·구간 표기가 다음 조각으로
# 넘어가므로, 인천 단순노무 단서 공고의 인용을 다시 이을 때 씁니다.
_INCHEON_OPEN_DATE_FRAGMENT = re.compile(r",\s*(?:19|20)\d{2}\.$")
_DATE_PIECE = re.compile(r"\d{1,2}\.")


def _join_local_citation_fragments(compact: str, sentences: Sequence[str], index: int) -> str:
    """시행일·별표 구간에서 끊긴 인용 조각을 다음 조각과 잇습니다."""
    citation = compact
    following_index = index + 1
    if _OPEN_DATE_FRAGMENT.search(citation) is not None:
        while following_index < len(sentences) and following_index <= index + 3:
            following = sentences[following_index]
            if _DATE_PIECE.match(following) is None and not following.startswith("추정가격"):
                break
            citation += following
            following_index += 1
            if (
                _DATE_PIECE.search(citation[-4:]) is None
                and _DANGLING_ANNEX_ENUMERATION.search(citation) is None
            ):
                break
    if (
        _DANGLING_ANNEX_ENUMERATION.search(citation) is not None
        and following_index < len(sentences)
        and sentences[following_index].startswith("추정가격")
    ):
        citation += sentences[following_index]
    return citation


# 시·도 기준의 '일반용역(단순노무 외)' 행을 문장 표기만으로 가리키는 인용입니다. 별표
# 번호·세부유형 표기가 없어도 '추정가격 … 미만/이상인 용역' 구간을 함께 적으면 그 기준의
# 일반용역 행을 적용한 문장으로 읽습니다.
_GENERAL_ROW_BAND = re.compile(r"추정가격[^.]{0,40}?(?:미만|이상)[^.]{0,40}?인\s*(?:일반)?\s*용역")
# 시·도 별표 1 의 마지막 구간('추정가격 2억원 미만') 행을 직접 지목한 인용입니다.
# 이 구간은 지역에 따라 일반용역(단순노무 외)과 단순노무용역을 함께 싣습니다.
_GENERAL_ROW_UNDER_2EOK = re.compile(r"2\s*억\s*원?\s*미만[^.]{0,20}?인\s*(?:일반)?\s*용역")
# 문서가 단순노무 행을 직접 지목하는 표기입니다. '단순노무 외' 배제 표기와 달리
# 이 표기가 있으면 일반용역(단순노무 외) 행으로 확정하지 않습니다.
_LOCAL_SIMPLE_ROW_MENTION = re.compile(
    r"단순노무에\s*의한\s*(?:일반)?\s*용역"
    r"|일반용역\s*\(\s*단순노무용역\s*\)"
    r"|단순노무용역\s*[을를]?\s*적용"
)
_LOCAL_SIMPLE_ROW_APPLY = re.compile(r"평가기준\s*[을를]?\s*적용")
# 일반용역(단순노무 외) 행이 아닌 다른 세부유형 기준을 지목하는 표기입니다.
_LOCAL_OTHER_SUBTYPE_STANDARD = re.compile(
    r"(?:정보통신|소프트웨어|폐기물처리|보험)\s*용역\s*적격심사"
    r"|청사\s*관리\s*용역\s*적격심사"
)
# '서울시 일반용역 적격심사 세부기준'은 서울특별시 기준의 줄임 표기입니다. '서울시설…'
# 같은 기관·시설 이름을 시·도로 오인하지 않도록 '일반용역'·'적격심사'가 붙은 형태만 봅니다.
_SEOUL_SHORT_STANDARD = re.compile(r"서울시\s*(?:일반용역|적격심사)")


def _local_region_name_with_shorthand(compact: str) -> str | None:
    """시·도 이름과 서울특별시의 '서울시' 줄임 표기를 하나의 시·도로 읽습니다."""
    region_name = _local_region_name(compact)
    if region_name is not None:
        return region_name
    if _SEOUL_SHORT_STANDARD.search(compact) is not None:
        return _SEOUL_REGION_NAME
    return None


def _local_general_row_evidence(compact: str) -> bool:
    """문장이 일반용역(단순노무 외) 행을 직접 가리키는지 봅니다."""
    return (
        _SIMPLE_LABOR_EXCLUSION.search(compact) is not None
        or _GENERAL_ROW_BAND.search(compact) is not None
    )


def _local_general_row_rule_key(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
    notice_date: date | None,
    *,
    technical_work: bool = False,
) -> str | None:
    """시·도 기준의 '일반용역(단순노무 외)' 행을 문장 표기만으로 확정합니다.

    별표 번호도 세부유형 표기도 없이 시·도 기준명만 인용한 공고 가운데, 인용 문장이
    '추정가격 … 미만/이상인 용역' 구간을 함께 적거나 '[단순노무 외의 용역]'처럼 행
    이름을 직접 적은 공고의 행을 고릅니다. 행 이름을 직접 적었거나(강원특별자치도)
    같은 시·도의 일반용역 후보 규칙이 하나뿐일 때(서울특별시)만 그 GENERAL 규칙을
    씁니다. 단순노무 행을 가리키는 표기가 남아 있으면 GENERAL 로 읽지 않고, 공고일
    판본에 그 행이 없거나 인용 구간·예규가 후보 규칙과 맞지 않으면 키를 만들지 않습니다.
    과업 목록에 설비 운전·기술 자격 배치가 섞인 시설관리 공고는 인용 구간만으로 행을
    확정하지 않습니다(기술 업무 공고는 별표 1 일반용역 행으로 읽지 않는다는 종전 결정).
    """
    if notice_date is None or technical_work:
        return None
    full_titles = _local_notice_titles(prepared) + _local_notice_full_titles(prepared)
    if any(_LOCAL_RENTAL_GOODS_WORK.search(title) is not None for title in full_titles):
        # 임차·구매·운행 공고는 '일반용역(단순노무 외)' 행 대상이 아닙니다. 공고명에
        # 그 표지가 있으면 인용 구간만으로 행을 확정하지 않습니다.
        return None
    for _segment, text in prepared:
        # 같은 문서가 '단순노무에 의한 용역' 행을 적용 대상으로 지목하면 인용 문장 하나만
        # 보고 일반용역(단순노무 외) 행으로 확정하지 않습니다. 기준 원문의 정의 조항
        # ('…이란 … 용역을 말한다')은 지목이 아니므로 적용 어구가 함께 있을 때만 봅니다.
        if any(
            _LOCAL_SIMPLE_ROW_MENTION.search(sentence) is not None
            and _LOCAL_SIMPLE_ROW_APPLY.search(sentence) is not None
            for sentence in _local_sentences(text)
        ):
            return None
    # 과업지시서·특수조건 문서는 'contract' 로 분류될 수 있어 업무 근거 검사에서 빠집니다.
    # 인용 구간만으로 행을 확정하기 전에 공고문·과업지시서·제안요청서·특수조건 본문의
    # 설비 운전·기술 자격 표기를 다시 봅니다(기술 업무 공고는 별표 1 일반용역 행으로 읽지
    # 않는다는 종전 결정 유지).
    for segment, text in prepared:
        if _document_kind(segment.file_name) not in {
            DOC_NOTICE,
            DOC_TASK_SPEC,
            DOC_RFP,
            DOC_CONTRACT,
        }:
            continue
        if (
            _LOCAL_FACILITY_OPERATION_WORK.search(text.compact) is not None
            or _LOCAL_TECHNICAL_QUALIFICATION.search(text.compact) is not None
        ):
            return None
    found: list[str] = []
    generic_counts = _local_generic_rule_counts()
    for _segment, text in prepared:
        sentences = _local_sentences(text)
        for index, compact in enumerate(sentences):
            citation = _join_local_citation_fragments(compact, sentences, index)
            if not _local_citation_shape(citation):
                continue
            region_name = _local_region_name_with_shorthand(citation)
            if region_name is None:
                continue
            if not _local_general_row_evidence(citation):
                continue
            if _LOCAL_OTHER_SUBTYPE_STANDARD.search(citation) is not None:
                # '정보통신용역 적격심사 세부기준'처럼 다른 세부유형 기준을 지목한
                # 문장은 일반용역(단순노무 외) 행 인용으로 읽지 않습니다.
                continue
            if "단순노무" in _SIMPLE_LABOR_EXCLUSION.sub(" ", citation):
                # 같은 문장이 단순노무 행도 가리키면 어느 행인지 확정하지 않습니다.
                continue
            key = _local_edition_effective_rule_key(region_name, "GENERAL", notice_date)
            if (
                _SIMPLE_LABOR_EXCLUSION.search(citation) is None
                and generic_counts.get(region_name, 0) != 1
            ):
                # 행 이름을 직접 적지 않은 문장은 그 시·도의 일반용역 후보가 하나일 때만
                # 확정합니다. 후보가 여럿이면 다른 세부유형 규칙을 잘못 붙일 수 있습니다.
                continue
            if key is None or not _local_rule_citation_matches(citation, key):
                continue
            if key not in found:
                found.append(key)
    return found[0] if len(found) == 1 else None


# 서울특별시 폐기물처리용역 적격심사 세부기준(시행 2021-01-06) 별표1 의 기준 이름입니다.
# 압축 텍스트에는 공백이 없으므로 '서울특별시폐기물처리용역적격심사세부기준' 꼴로 맞춥니다.
_SEOUL_WASTE_STANDARD = re.compile(r"서울(?:특별시|시)폐기물처리용역적격심사(?:세부)?기준")
# 별표1 ① 폐기물처리용역 산식 규칙과 ② 생활폐기물 수집운반용역 산식 규칙입니다.
# evaluation_rules_local.SEOUL_WASTE_RULES(인용 전용 표, 경기 751 판 GG_751_RULES 와 같은 방식)의
# 규칙 ID 와 같은 값이며, 순환 import 를 피하려고 이 모듈에서는 문자열로 둡니다.
_SEOUL_WASTE_RULE_KEY = "SERVC_LOCAL_SEOUL_20210106_ATTACH_01"
_SEOUL_WASTE_HOUSEHOLD_RULE_KEY = "SERVC_LOCAL_SEOUL_20210106_ATTACH_01_HOUSEHOLD"
# ① 폐기물처리용역은 수집·운반이 아니라 처리를 하는 용역입니다. 별표1 이름이 '폐기물 수집운반·
# 처리용역 등'이므로 수집·운반 업무도 ② 가 아닌 한 ① 로 봅니다.
_SEOUL_WASTE_PROCESS_WORDS: tuple[str, ...] = (
    "폐기물처리",
    "처리용역",
    "중간처리",
    "처리시설",
    "소각",
    "매립",
    "재활용",
    "선별",
)
# 수집·운반 업무 표기입니다. 생활폐기물이 아니면(대형폐기물·준설폐기물 등) 별표1 ① 이 적용됩니다.
_SEOUL_WASTE_COLLECT_WORDS: tuple[str, ...] = (
    "수집운반",
    "수집\u00b7운반",
    "수집\u318d운반",
    "수집\u30fb운반",
    "수집및운반",
    "수집",
    "운반",
)
# ② 생활폐기물 수집운반용역은 원문 행 이름 그대로 '생활폐기물'과 수집·운반이 함께 있어야 합니다.
# '대형폐기물 수집운반'처럼 생활폐기물이 아닌 수집·운반은 ① 폐기물처리용역 산식 대상입니다.
_SEOUL_WASTE_HOUSEHOLD_MARKER = "생활폐기물"


def _seoul_waste_household_work(work: str) -> bool:
    """업무명이 별표1 ② 생활폐기물 수집운반용역인지 봅니다."""
    if _SEOUL_WASTE_HOUSEHOLD_MARKER not in work:
        return False
    return any(word in work for word in _SEOUL_WASTE_COLLECT_WORDS)


def _seoul_waste_process_work(work: str, *, household: bool) -> bool:
    """업무명이 별표1 ① 폐기물처리용역인지 봅니다.

    생활폐기물 수집·운반 업무는 ② 가 맡으므로 ① 로 세지 않습니다. 그 밖의 수집·운반 업무
    (대형폐기물·준설폐기물 등)는 별표1 이름의 '폐기물 수집운반· 처리용역' 범위라 ① 입니다.
    """
    if any(word in work for word in _SEOUL_WASTE_PROCESS_WORDS):
        return True
    if household:
        return False
    return any(word in work for word in _SEOUL_WASTE_COLLECT_WORDS)


def _seoul_waste_standard_cited(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
) -> bool:
    """문서가 서울특별시 폐기물처리용역 적격심사 세부기준을 적용 기준으로 지목하는지 봅니다.

    기준 이름만 숙지 목록에 나열한 문장(결정 어구 없음)과 첨부한 기준 원문 표지·발령 행은
    지목으로 세지 않습니다.
    """
    for _segment, text in prepared:
        for compact in _local_sentences(text):
            if _SEOUL_WASTE_STANDARD.search(compact) is None:
                continue
            if _is_attached_document_row(compact):
                continue
            if not _has_local_citation_verb(compact):
                continue
            return True
    return False


def _seoul_waste_work_name(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
) -> str:
    """업무명(공고명·용역명·과업 문장)을 공백 없이 이어 붙입니다.

    업무 낱말은 공고명 계열 제목과 '용역명·과업명·사업명·건명' 라벨 문장에서만 읽습니다.
    첨부한 기준 원문 본문은 문서 종류가 기타(DOC_OTHER)라 제목에서 빠지고, 본문 전체도
    읽지 않으므로 기준 원문의 산식 행 이름('생활폐기물 수집운반용역' 등)이 업무명으로
    새지 않습니다.
    """
    parts = [_strip_local_issuer_name(title) for title in _local_notice_titles(prepared)]
    for segment, text in prepared:
        if _document_kind(segment.file_name) not in {DOC_NOTICE, DOC_TASK_SPEC, DOC_RFP}:
            continue
        for sentence in _local_sentences(text):
            parts.extend(
                match.group(1) for match in _LOCAL_WORKLIST_SERVICE_NAME.finditer(sentence)
            )
    return _normalize(" ".join(parts)).compact


def _seoul_waste_formula_rule_key(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
) -> str | None:
    """서울 폐기물처리용역 기준 별표1 의 두 산식 가운데 업무명이 정하는 하나의 규칙 키를 줍니다.

    기준 인용만으로는 산식을 정할 수 없으므로, 문서가 이 기준을 적용 대상으로 지목하고
    업무명이 한 산식만 가리킬 때만 그 산식의 규칙 키를 냅니다. 업무명이 두 산식을 함께
    가리키거나 어느 쪽도 가리키지 않으면 키를 만들지 않습니다(억지 키 금지).

    업무명과 함께 공고가 인쇄한 낙찰하한율도 대조합니다. 인쇄값이 하나이고 그 값이 인쇄된
    추정가격 구간의 그 산식 하한율과 다르면, 업무명과 인쇄값이 서로 다른 산식을 가리키는
    것이므로 키를 만들지 않습니다(예: 별표1 2구간 + 87.745% 인쇄 + 대형폐기물 수집운반).
    """
    if not _seoul_waste_standard_cited(prepared):
        return None
    work = _seoul_waste_work_name(prepared)
    if not work:
        return None
    household = _seoul_waste_household_work(work)
    process = _seoul_waste_process_work(work, household=household)
    if process == household:
        return None
    key = _SEOUL_WASTE_HOUSEHOLD_RULE_KEY if household else _SEOUL_WASTE_RULE_KEY
    if not _seoul_waste_printed_rate_agrees(prepared, key):
        return None
    return key


def _seoul_waste_printed_rate_agrees(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
    key: str,
) -> bool:
    """공고 인쇄 낙찰하한율이 그 산식의 인쇄 구간 하한율과 맞는지 봅니다.

    인쇄율이 없거나 둘 이상이면 대조하지 않습니다(다른 경로가 이미 판정을 맡습니다).
    """
    from src.app.services.evaluation_rules_local import SEOUL_WASTE_RULES

    rule = next((item for item in SEOUL_WASTE_RULES if item.rule_id == key), None)
    if rule is None:
        return False
    printed = _local_printed_lwlt_rates(prepared)
    if len(printed) != 1:
        return True
    rate = next(iter(printed))
    allowed = _local_rule_band_lwlt_rates(rule, _local_printed_price_band(prepared))
    return rate in allowed


def _local_rule_key(text: _NormalizedText) -> str | None:
    """시·도 일반용역·청사관리용역 문장에서 그 시·도 별표 규칙 ID 를 찾습니다.

    시·도 명칭, '일반용역' 또는 '청사관리용역', 적격심사 세부기준·지침, 세부유형, '별표 n'
    이 같은 문장에 있으면 그 별표를 그대로 씁니다. 별표가 있는 문장의 키를 먼저 확정해
    종전 판정을 그대로 두고, 별표 번호 없이 기준과 세부유형만 인용한 문장은 적용 어구가
    같은 문장에 있을 때만 키를 냅니다. 청사관리용역 기준은 제2조가 배점기준을 별표 1
    하나로 정하므로, '일반용역' 없이 기준 이름만 인용한 문장은 별표 번호 없이도 그
    별표로 해석합니다. 레지스트리에 같은 시·도·세부유형 규칙이 없으면 다른 별표로
    근사하지 않고 None 입니다.
    """
    found = _local_rule_key_with_basis(text)
    return found[0] if found is not None else None


def _pps_general_rule_key(text: _NormalizedText, *, forward_only: bool = False) -> str | None:
    """조달청 일반용역 문장에서 세부유형·고시금액 띠로 별표 하나를 확정합니다.

    앞뒤 문단을 붙여 볼 때는 기준 이름 뒤쪽만 봅니다. 앞 문단의 다른 안내(예:
    투찰하한율 고시금액 띠)를 이 기준의 띠로 잘못 읽지 않기 위해서입니다.
    """
    compact = text.compact
    for match in _PPS_GENERAL_STANDARD.finditer(compact):
        if not _has_citation_verb(compact, match.start(), match.end()):
            continue
        window_start = match.end() if forward_only else max(0, match.start() - 160)
        window = compact[window_start : match.end() + 160]
        families: list[tuple[str, str | None]] = []
        for marker, single_annex in _PPS_SINGLE_MARKERS:
            if marker in window:
                families.append((single_annex, None))
        for marker, low, high_annex in _PPS_PAIR_MARKERS:
            if marker in window and not any(item[0] == low for item in families):
                families.append((low, high_annex))
        if "소프트웨어" in window:
            families.append(("SW", None))
        if "육상운송" in window and "여객" not in window and "화물" not in window:
            families.append(("LAND", None))
        if len(families) != 1:
            continue
        annex, high = families[0]
        if annex == "SW":
            if "비대상" in window:
                annex = "05"
            elif "중소기업자간" in window or "중소기업간" in window:
                annex = "04"
            else:
                continue
        elif annex == "LAND":
            continue
        elif high is not None:
            under = "고시금액미만" in window
            over = "고시금액이상" in window or "고시금액초과" in window
            if under and over:
                continue
            if over:
                annex = high
            elif under:
                # '미만'을 명시한 경우와 띠 표기가 없는 경우를 구분합니다. 명시한 쪽은
                # DB 추정가격이 반대 띠여도 다른 별표로 바꾸지 않고 수동 평가로 남깁니다.
                return PPS_GENERAL_RULE_TEMPLATE.format(annex=annex) + (PPS_DECLARED_UNDER_SUFFIX)
            # 띠 표기가 없으면 하위 띠 ID 를 대표값으로 두고, 판별기가 DB 추정가격으로
            # 같은 별표의 상위 띠 규칙을 고릅니다(5.3 경로 5).
        return PPS_GENERAL_RULE_TEMPLATE.format(annex=annex)
    return None


# --------------------------------------------------------------------------- #
# 조달청 일반용역 기준 인용을 넓게 읽는 경로(CITE 조사 원인 A1·A2·A3·A9)
# --------------------------------------------------------------------------- #

# 기준명 표기가 삽입어·「」·괄호·오타로 달라도 같은 기준으로 읽습니다. 표준 표
# (STANDARD_RULES)는 지문 시험이 전량을 해시하므로 건드리지 않고, 인용 인식 경로에서만
# 이 정규식을 씁니다. '조달청공고'·'조달청「'·'(수요기관지정형평가)'·'세분기준'과
# '적격'이 빠진 표기를 모두 같은 기준명으로 봅니다.
_PPS_GENERAL_STANDARD_WIDE = re.compile(
    r"조달청[「『〈<(\[]?(?:공고|고시)?[」』〉>)\]]?"
    r"(?:일반)?용역(?:\([^()]{0,20}\))?(?:적격)?심사세(?:부|분)기준"
    r"|조달청적격심사세부기준"
)
# 인용 어구를 찾는 창입니다. 공고번호·시행일·별표 표기가 기준명과 적용 어구 사이에 길게
# 끼어드는 공고가 있어 표준 등록 창(40자)보다 넓게 봅니다(A1 18건).
_PPS_WIDE_CITATION_WINDOW = 160
# 세부유형 표기를 찾는 창입니다. 같은 문단 안에서 낙찰하한율 표기처럼 세부유형이 먼저
# 나오고 기준명이 뒤에 오는 공고가 있어 앞뒤로 넓게 봅니다(A4 3건).
_PPS_WIDE_FAMILY_WINDOW = 240
# 기준명 바로 뒤에 별표·조문 지목이 붙었다고 보는 거리입니다. 서술어가 없어도 이 거리
# 안에서 별표·조문을 지목하면 인용으로 인정합니다(A9 4건).
_PPS_DESIGNATION_NEAR = 40
_PPS_WIDE_CITATION_VERB = re.compile(
    r"적용|준용|의거|의하|의해|의함|따라|따른|따름|평가기준|기준은"
)
# 조달청 일반용역 세부기준 제5조제1항제2호는 시설분야용역 평가기준입니다. 별표 번호만
# 적은 인용(A3)과 조문만 적은 인용을 같은 사상표로 읽습니다.
_PPS_FACILITY_ARTICLE = re.compile(r"제5조제1항제2호")
# 별표 번호가 가리키는 세부유형입니다. 둘째 값이 있으면 고시금액 띠(미만/이상)로 별표가
# 갈리는 세부유형입니다. 별표 10·11(신용평가·신인도)처럼 세부유형이 아닌 별표는 없습니다.
_PPS_ANNEX_FAMILIES: dict[str, tuple[str, str | None]] = {
    "1": ("06", "07"),
    "2": ("01", None),
    "3": ("SW", None),
    "4": ("08", "09"),
    "5": ("03", None),
    "5-2": ("10", "11"),
    "6": ("02", None),
    "7": ("15", "16"),
    "8": ("17", "18"),
    "9": ("19", "20"),
}


def _pps_annex_token(value: str) -> str:
    """별표 표기 '5의2'를 사상표 키 '5-2'로 맞춥니다."""
    token = re.sub(r"\s+", "", value).replace("의", "-")
    return "-".join(part.lstrip("0") or "0" for part in token.split("-"))


def _pps_window_markers(window: str) -> list[tuple[str, str | None]]:
    """문장에 적힌 세부유형 낱말을 별표 표로 옮깁니다(둘 이상이면 모두 돌려줍니다)."""
    families: list[tuple[str, str | None]] = []
    for marker, single_annex in _PPS_SINGLE_MARKERS:
        if marker in window:
            families.append((single_annex, None))
    for marker, low, high_annex in _PPS_PAIR_MARKERS:
        if marker in window and not any(item[0] == low for item in families):
            families.append((low, high_annex))
    if "소프트웨어" in window:
        families.append(("SW", None))
    if "육상운송" in window and "여객" not in window and "화물" not in window:
        families.append(("LAND", None))
    return families


# 별표 번호만 적은 인용에서 세부유형을 읽을 때 쓰는 별표 표기입니다. '별표2-2'처럼
# 첨부 기준표가 자기 표를 번호 매긴 표기는 별표 2(시설분야)가 아니므로 읽지 않습니다.
_PPS_ANNEX_ONLY_REF = re.compile(r"별표\s*(\d+(?:\s*의\s*\d+)?)(?!\s*[-\u2013~]\s*\d)")


def _pps_annex_families(compact: str) -> list[tuple[str, str | None]]:
    """문장에 적힌 별표 번호를 세부유형 표로 옮깁니다(모르는 번호는 버립니다)."""
    families: list[tuple[str, str | None]] = []
    for match in _PPS_ANNEX_ONLY_REF.finditer(compact):
        family = _PPS_ANNEX_FAMILIES.get(_pps_annex_token(match.group(1)))
        if family is not None and family not in families:
            families.append(family)
    return families


def _pps_family_rule_key(family: tuple[str, str | None], window: str) -> str | None:
    """세부유형 하나를 별표 규칙 ID 로 옮깁니다. 근거가 모자라면 None 입니다."""
    annex, high = family
    if annex == "SW":
        if "비대상" in window:
            annex = "05"
        elif "중소기업자간" in window or "중소기업간" in window:
            annex = "04"
        else:
            return None
    elif annex == "LAND":
        # 육상운송 낱말만으로는 여객·화물을 가르지 못하므로 별표를 정하지 않습니다.
        return None
    elif high is not None:
        under = "고시금액미만" in window
        over = "고시금액이상" in window or "고시금액초과" in window
        if under and over:
            return None
        if over:
            annex = high
        elif under:
            return PPS_GENERAL_RULE_TEMPLATE.format(annex=annex) + PPS_DECLARED_UNDER_SUFFIX
        elif annex == "19":
            # 수요기관지정형(별표 9)은 금액 띠가 아니라 수요기관이 지정한 심사항목·배점으로
            # 갈립니다. 원문이 그 지목을 밝히지 않으면 별표 19 를 대표값으로 고르지 않고
            # 보류로 남깁니다(원문 지목 없는 공고에 키를 붙이지 않는 원칙).
            return None
    return PPS_GENERAL_RULE_TEMPLATE.format(annex=annex)


# 조달청 일반용역 기준 인용이 판본을 밝힌 경우, 문서 키를 그 판본의 같은 세부유형 규칙
# ID 로 옮깁니다. 인용 고시 번호가 레지스트리에 있는 판본만 다룹니다. 2016-51호 판본은
# 별표 2 가 시설분야용역 적격심사라서 세부유형 번호가 현행판과 다릅니다(현행 01 → 02).
_PPS_CITED_EDITIONS: tuple[tuple[re.Pattern[str], str, dict[str, str]], ...] = (
    (
        re.compile(r"조달청공고제?2016-51호|제2016-51호"),
        "SERVC_QUAL_HIST_2016_51",
        {"01": "02"},
    ),
    (
        re.compile(r"조달청공고제?2023-53호|제2023-53호"),
        "SERVC_QUAL_PRE_20230501",
        {},
    ),
    (
        re.compile(r"조달청공고제?2026-606호|제2026-606호"),
        "SERVC_QUAL_POST_20260526",
        {},
    ),
)
_PPS_CITED_RULE_KEY_PREFIX = "SERVC_QUAL_POST_"


def _pps_cited_edition_rule_key(
    key: str,
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
) -> str:
    """문서가 인용한 고시 판본이 레지스트리에 있으면 그 판본의 같은 별표 키로 옮깁니다.

    판정기는 판 구분 없는 '조달청 일반용역 적격심사 세부기준' 문구에 현행판 키를 붙이고
    판별기가 공고일 판본으로 다시 고릅니다. 원문이 고시 번호로 판본을 밝힌 공고는 그
    판본의 별표 번호 체계(2016-51호 별표 2 = 시설분야)를 써야 같은 세부유형이 됩니다.
    """
    if not key.startswith(_PPS_CITED_RULE_KEY_PREFIX):
        return key
    annex_match = _ANNEX_IN_RULE_ID.search(key)
    if annex_match is None:
        return key
    annex = annex_match.group(1)
    for pattern, prefix, overrides in _PPS_CITED_EDITIONS:
        if any(pattern.search(text.compact) for _segment, text in prepared):
            mapped = overrides.get(annex, annex)
            suffix = key[annex_match.end() :]
            return f"{prefix}_ATTACH_{mapped}{suffix}"
    return key


# 첨부 예규 전문·심사기준표 파일의 머리글은 '[붙임4_심사기준일체/[별표0]시설분야…(조달청일반용역적격심사세부기준).hwpx]'처럼
# 안쪽 파일 이름을 먼저 적습니다. 이런 문단의 기준명은 공고가 적용을 지목한 인용이 아니라
# 첨부 기준표의 표지이므로, 넓은 인용 경로에서 세지 않습니다(원인 C G12와 같은 취지).
_PPS_ATTACHMENT_LABEL = re.compile(r"^\[.{0,200}?\.(?:hwp|hwpx|hml|pdf|xls|xlsx|zip|docx|doc)\]")


def _pps_citation_rule_keys(text: _NormalizedText) -> list[tuple[str, int]]:
    """기준명 표기 변형·긴 인용 어구·별표 지목 인용에서 별표 하나를 확정합니다.

    표준 등록 창(40자)을 넘겨 적용 어구가 나오는 인용(A1), 기준명 표기가 다른 인용(A2),
    별표·조문 번호만 지목한 인용(A3), 서술어 없이 별표와 세부유형만 붙은 인용(A9)을 한
    경로에서 읽습니다. 세부유형을 직접 적은 문장과 별표 번호만 적은 문장이 함께 있으면
    직접 적은 쪽을 쓰도록, 별표 사상만으로 만든 키는 약한 근거 등급으로 돌려줍니다.
    """
    compact = text.compact
    found: list[tuple[str, int]] = []
    attachment_label = _PPS_ATTACHMENT_LABEL.match(compact) is not None
    for match in _PPS_GENERAL_STANDARD_WIDE.finditer(compact):
        after = compact[match.end() : match.end() + _PPS_WIDE_CITATION_WINDOW]
        near = compact[match.end() : match.end() + _PPS_DESIGNATION_NEAR]
        has_verb = _PPS_WIDE_CITATION_VERB.search(after) is not None
        has_designation = (
            _TABLE_REF.search(near) is not None or _PPS_FACILITY_ARTICLE.search(near) is not None
        )
        if not has_verb and not has_designation:
            continue
        if attachment_label:
            # 첨부 기준표 문단은 표지 제목의 세부유형과 별표 번호가 같은 세부유형일 때만
            # 근거로 씁니다. 다른 법령·사설 번호로 매긴 첨부 묶음([별표0]·[별표1] 등)은
            # 공고가 적용을 지목한 인용이 아니므로 세지 않습니다(2.2-4·G12).
            title_families = _pps_window_markers(compact[: match.start()])
            if len(title_families) != 1:
                continue
            if title_families[0] not in _pps_annex_families(compact):
                continue
            key = _pps_family_rule_key(title_families[0], compact)
            if key is not None and (key, _KEY_BASIS_ANNEX) not in found:
                found.append((key, _KEY_BASIS_ANNEX))
            continue
        window = compact[
            max(0, match.start() - _PPS_WIDE_FAMILY_WINDOW) : match.end() + _PPS_WIDE_FAMILY_WINDOW
        ]
        markers = _pps_window_markers(window)
        if len(markers) == 1:
            key = _pps_family_rule_key(markers[0], window)
            if key is not None and (key, _KEY_BASIS_ANNEX) not in found:
                found.append((key, _KEY_BASIS_ANNEX))
            continue
        if markers:
            # 같은 창에 세부유형이 둘 이상이면 어느 별표인지 확정하지 않습니다.
            continue
        if _PPS_FACILITY_ARTICLE.search(window) is not None:
            key = PPS_GENERAL_RULE_TEMPLATE.format(annex="01")
            if (key, _KEY_BASIS_ANNEX) not in found:
                found.append((key, _KEY_BASIS_ANNEX))
            continue
        annexes = _pps_annex_families(window)
        if len(annexes) != 1:
            continue
        key = _pps_family_rule_key(annexes[0], window)
        if key is not None and (key, _KEY_BASIS_SENTENCE) not in found:
            found.append((key, _KEY_BASIS_SENTENCE))
    return found


# 적격심사 평가기준 적용 선언이 아닌 서식 조항·숙지 목록·평가 항목 참조를 가려내는 표지입니다.
# 근로조건 이행확약서 서식의 인건비 지급 문구는 기준의 별표 2 를 '근로조건이행계획의 적정성
# 평가기준' 항목 지목으로 인용할 뿐, 그 별표(시설분야용역)가 이 공고의 적격심사 기준이라는
# 선언이 아닙니다. 이 서식 문구는 실제 평가 기준과 무관하게 널리 배포되므로 선언 문장이 함께
# 있어야 근거로 셉니다. 공고문 숙지 목록의 한 항목, '경영상태: 신용평가등급에의함(…별표7)'
# 같은 평가 항목의 평가방법 지목도 같은 이유로 세지 않습니다.
_PPS_BOILERPLATE_WINDOW = 60
_PPS_WAGE_FORM_ITEM = re.compile(r"근로(?:\([^()]{0,8}\))?조건이행계획")
_PPS_READ_LIST_MARK = re.compile(r"숙지")
_PPS_LIST_ENUMERATOR = re.compile(r"\d{1,2}\.\s*$")
_PPS_ITEM_METHOD_MARK = re.compile(r"경영상태|신용평가등급|신인도")
# '적격심사기준은 「조달청 일반용역 적격심사 세부기준」이며 …'처럼 기준명 앞에서 적용을
# 선언하는 문형입니다.
_PPS_DECLARATION_BEFORE_WINDOW = 30
_PPS_DECLARATION_BEFORE = re.compile(r"(?:적격심사|평가|심사)기준은$")


def _pps_boilerplate_citation(compact: str, start: int, end: int) -> bool:
    """기준명 인용이 적용 선언이 아니라 서식 조항·숙지 목록·평가 항목 참조인지 봅니다."""
    before = compact[max(0, start - _PPS_BOILERPLATE_WINDOW) : start]
    after = compact[end : end + _PPS_BOILERPLATE_WINDOW]
    if _PPS_WAGE_FORM_ITEM.search(after) is not None:
        # 확약서 인건비 조항이 별표를 '근로조건이행계획의 적정성 평가기준' 항목으로 지목한 경우.
        return True
    if (
        _PPS_READ_LIST_MARK.search(before) is not None
        and _PPS_LIST_ENUMERATOR.search(before) is not None
    ):
        # 공고문이 열람·숙지하라고 나열한 문서 목록의 한 항목으로 적힌 기준명.
        return True
    return _PPS_ITEM_METHOD_MARK.search(before) is not None


def _pps_boilerplate_only(text: _NormalizedText) -> bool:
    """문단에 적힌 조달청 기준 인용이 모두 서식·목록·항목 참조인지 봅니다."""
    compact = text.compact
    matches = list(_PPS_GENERAL_STANDARD_WIDE.finditer(compact))
    if not matches:
        return False
    return all(_pps_boilerplate_citation(compact, match.start(), match.end()) for match in matches)


def _pps_key_base(key: str) -> str:
    """'@under' 띠 표식을 뗀 규칙 ID 입니다. 같은 별표인지 비교할 때 씁니다."""
    if key.endswith(PPS_DECLARED_UNDER_SUFFIX):
        return key[: -len(PPS_DECLARED_UNDER_SUFFIX)]
    return key


def _pps_boilerplate_key_supported(
    key: str,
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
) -> bool:
    """서식 조항의 별표 지목을 그 문서의 적용 선언이 뒷받침하는지 봅니다.

    문서가 조달청 일반용역 기준을 적용·준용한다고 밝히면서 그 별표와 다른 세부유형을 지목하지
    않았을 때만 확약서 서식 조항의 별표 지목을 평가표 근거로 인정합니다. '…을 기초로 별도로
    우리 청에서 정한 기준'처럼 조달청 기준을 근거로만 삼은 문장과, 육상운송·화물처럼 다른
    세부유형을 지목한 문장은 이 기준의 적용 선언이 아닙니다.
    """
    base = _pps_key_base(key)
    declared = False
    for _segment, text in prepared:
        compact = text.compact
        for match in _PPS_GENERAL_STANDARD_WIDE.finditer(compact):
            if _pps_boilerplate_citation(compact, match.start(), match.end()):
                continue
            after = compact[match.end() : match.end() + _PPS_WIDE_CITATION_WINDOW]
            before = compact[max(0, match.start() - _PPS_DECLARATION_BEFORE_WINDOW) : match.start()]
            if _PPS_WIDE_CITATION_VERB.search(after) is None and (
                _PPS_DECLARATION_BEFORE.search(before) is None
            ):
                continue
            if "기초로" in compact[match.end() : match.end() + _PPS_DESIGNATION_NEAR]:
                continue
            declared = True
            window = compact[
                max(0, match.start() - _PPS_WIDE_FAMILY_WINDOW) : match.end()
                + _PPS_WIDE_FAMILY_WINDOW
            ]
            for family in _pps_window_markers(window):
                family_key = _pps_family_rule_key(family, window)
                if family_key is None or _pps_key_base(family_key) != base:
                    return False
    return declared


def _pps_declared_keys(
    keys: Sequence[tuple[str, int, int, bool]],
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
) -> list[tuple[str, int, int]]:
    """서식 조항·목록·항목 참조 문단에서만 나온 키를 적용 선언 근거가 있을 때만 남깁니다.

    적용 선언 문단이 낸 키는 그대로 두고, 서식 조항·숙지 목록·평가 항목 참조 문단만 낸 키는
    그 문서에 이 기준의 적용 선언이 있을 때만 남깁니다. 적용 선언과 같은 별표를 가리킨 서식
    조항 키도 함께 두어, 같은 별표의 띠 표기 차이가 붙은 키가 종전처럼 하나로 확정되게 합니다.
    """
    cache: dict[str, bool] = {}
    kept: list[tuple[str, int, int]] = []
    for key, level, priority, boilerplate in keys:
        if boilerplate:
            if key not in cache:
                cache[key] = _pps_boilerplate_key_supported(key, prepared)
            if not cache[key]:
                continue
        kept.append((key, level, priority))
    return kept


def _pps_tech_rule_key(text: _NormalizedText) -> str | None:
    """조달청 기술용역 기준을 적용·준용한다고 적힌 문장을 찾습니다."""
    compact = text.compact
    for match in _PPS_TECH_STANDARD.finditer(compact):
        if _has_citation_verb(compact, match.start(), match.end()):
            return PPS_TECH_RULE_KEY
    return None


def _mois_tech_rule_key(text: _NormalizedText) -> str | None:
    """행안부 결정기준과 P.Q 대상·비대상 표기가 함께 있는 기술용역 별표를 찾습니다."""
    compact = text.compact
    for match in _MOIS_STANDARD.finditer(compact):
        window = compact[max(0, match.start() - 250) : match.end() + 250]
        if "기술용역" not in window:
            continue
        if _PPS_CITATION_VERB.search(window) is None:
            continue
        if "재난복구" in window:
            return MOIS_TECH_RULE_TEMPLATE.format(annex="03")
        pq = {match.group(1) or "" for match in _PQ_TARGET.finditer(window)}
        if len(pq) != 1:
            continue
        annex = "02" if "비" in pq else "01"
        return MOIS_TECH_RULE_TEMPLATE.format(annex=annex)
    return None


# 기관 자체 적격심사 기준 문구를 판정 대상에 더합니다. STANDARD_RULES 는 기존 표의
# 지문 시험(test_judge_stage3a_rule_table_20261205)이 전량을 해시하므로 재배치하지 않고,
# 별도 튜플로 두어 _standard_matches 가 함께 봅니다. rule_key 는 기존 표처럼 표에서
# 직접 쓰지 않고 _standard_path_key 가 이 키로 확정합니다.
INSTITUTION_STANDARD_RULES: tuple[StandardRule, ...] = (
    StandardRule(
        key="mnd_tech_qualification",
        name="국방부 기술용역 적격심사기준에 관한 훈령",
        issuer="국방부",
        rule_key=None,
        registry_source=None,
        priority=25,
        pattern="국방부기술용역적격심사기준",
    ),
    StandardRule(
        key="forest_qualification",
        name="산림청 산림사업 적격심사 세부기준",
        issuer="산림청",
        rule_key=None,
        registry_source=None,
        priority=50,
        pattern="산림청산림사업적격심사세부기준",
    ),
)

# 기관 자체 기준 문구가 가리키는 규칙 레지스트리 키입니다.
MND_TECH_RULE_KEY = "SERVC_INST_MND_20260622_TECH"
FOREST_RULE_KEY = "SERVC_INST_KFS_20251201_FOREST"


def _standard_path_key(
    standard: StandardRule | None,
    text: _NormalizedText,
    *,
    forward_only: bool = False,
) -> str | None:
    """기준 종류에 맞는 조달청·행안부 별표 확정 경로만 실행합니다.

    앞뒤 문단을 붙인 창에서는 일반용역 별표 경로만 봅니다. 기술용역 기준은
    '별도로 정하지 아니한 사항은 …에 의한다' 같은 잔여 조항에도 이름이 나와,
    문단을 넓히면 이 공고의 적용 기준이 아닌 문장을 고정할 수 있습니다.
    """
    if standard is not None and standard.key == "mnd_tech_qualification":
        return MND_TECH_RULE_KEY
    if standard is not None and standard.key == "forest_qualification":
        return FOREST_RULE_KEY
    if standard is not None and standard.key == "g2b_general_service":
        if forward_only:
            return _pps_general_rule_key(text, forward_only=True)
        return _pps_tech_rule_key(text) or _pps_general_rule_key(text)
    if standard is not None and standard.key == "mois_local_decision":
        return _mois_tech_rule_key(text)
    return None


def _standard_rule_key(standard: StandardRule | None, text: _NormalizedText) -> str | None:
    """근거 문단에서 별표를 하나로 확정할 수 있을 때만 규칙 ID 를 돌려줍니다."""
    key = _standard_path_key(standard, text)
    if key is not None:
        return key
    return _local_rule_key(text)


_PPS_NEIGHBOR_STANDARDS = frozenset({"g2b_general_service", "mois_local_decision"})


def _neighbor_text(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
    index: int,
) -> _NormalizedText | None:
    """같은 파일에서 바로 앞뒤 문단을 붙인 근거 창을 돌려줍니다.

    '평가기준 :' 다음 줄에 기준 이름과 세부유형이 나뉘어 적힌 공고를 위해 쓰며,
    다른 파일의 문단은 섞지 않습니다. 세부유형이 둘 이상 잡히면 확정 함수가
    그대로 None 을 돌려줍니다.
    """
    segment = prepared[index][0]
    parts: list[str] = []
    for other_index in range(max(0, index - 1), min(len(prepared), index + 2)):
        other_segment, other_text = prepared[other_index]
        if other_segment.file_name != segment.file_name:
            continue
        parts.append(other_text.compact)
    if len(parts) < 2:
        return None
    joined = "".join(parts)
    return _NormalizedText(compact=joined, display=joined, positions=())


# 이웃 문단에서 별표를 보충할 때 별표와 세부유형 표기가 붙어 있다고 보는 거리입니다.
_NEIGHBOR_ANNEX_WINDOW = 24
# 규칙 키 근거의 강도입니다. 별표가 같은 문장에 있는 키가 가장 강하고, 이웃 문단에서
# 별표만 보충한 키가 그다음, 별표 없이 기준과 세부유형만 인용한 키가 가장 약합니다.
# 한 문서에서 강한 근거 키와 약한 근거 키가 함께 나오면 강한 쪽을 씁니다.
_KEY_BASIS_NONE = 0
_KEY_BASIS_SENTENCE = 1
_KEY_BASIS_NEIGHBOR = 2
_KEY_BASIS_ANNEX = 3


def _local_region_name(compact: str) -> str | None:
    match = _LOCAL_REGION_PATTERN.search(compact)
    return _LOCAL_REGION_ALIASES[match.group()] if match is not None else None


def _annex_next_to_service_marker(compact: str, service_type: str) -> bool:
    """별표 표기가 그 세부유형 표기 바로 옆에 있는지 봅니다.

    이웃 문단에서 별표만 보충할 때 문서 다른 곳의 별표를 끌어오지 않도록
    '[별표1-6] 기타일반용역'처럼 붙어 있는 경우만 인정합니다.
    """
    annexes = [match.start() for match in _TABLE_REF.finditer(compact)]
    if not annexes:
        return False
    positions: list[int] = []
    for marker, marker_type in _LOCAL_SERVICE_MARKERS:
        if marker_type == service_type:
            positions.extend(match.start() for match in re.finditer(re.escape(marker), compact))
    if service_type == "SW":
        positions.extend(match.start() for match in _ICT_SERVICE_MARKER.finditer(compact))
    return any(
        abs(annex - position) <= _NEIGHBOR_ANNEX_WINDOW
        for annex in annexes
        for position in positions
    )


def _local_neighbor_rule_key(
    text: _NormalizedText,
    neighbor: _NormalizedText,
    *,
    gb_edition: str | None = None,
) -> str | None:
    """이웃 문단에서 별표 번호만 보충해 시·도 기준 키를 확정합니다.

    시·도와 세부유형은 근거 문단 안에서 확정하고, 이웃 문단에서는 별표 번호만
    가져옵니다. 근거 문단에 세부유형이 없으면 이웃 문단의 별표 번호가 그 시·도에서
    가리키는 세부유형과 이웃 문단에 적힌 세부유형 표기가 일치할 때만 인정합니다.
    이웃 문단의 다른 세부유형이 근거 문단의 적용 유형을 대신하지 못하게 하기
    위해서입니다. 경상북도는 판본마다 별표 번호가 다른 세부유형을 가리키므로, 판본을
    확정했으면 그 판본의 별표표로 읽습니다.
    """
    compact_own = text.compact
    if "적격심사" not in compact_own:
        return None
    if "세부기준" not in compact_own and "세부지침" not in compact_own:
        return None
    own_region = _local_region_name(compact_own)
    if own_region is None:
        return None
    own_citation = _local_citation(compact_own)
    own_type = own_citation.service_type if own_citation is not None else None
    registry = _local_representative_rules()
    annex_types = _local_annex_service_types()
    for compact in _local_sentences(neighbor):
        regions = {
            _LOCAL_REGION_ALIASES[match.group()]
            for match in _LOCAL_REGION_PATTERN.finditer(compact)
        }
        if not regions <= {own_region}:
            continue
        annexes = {_annex_token(match.group(1)) for match in _LOCAL_ANNEX_REF.finditer(compact)}
        if len(annexes) != 1:
            continue
        token = next(iter(annexes))
        annex_type = annex_types.get((own_region, token))
        if own_region == _GB_REGION_NAME and gb_edition is not None:
            annex_type = _GB_ANNEX_SERVICE_TYPES.get(gb_edition, {}).get(token, annex_type)
        if own_type is not None:
            if annex_type != own_type:
                continue
            rule_id = registry.get((own_region, own_type))
            if rule_id:
                return rule_id
            continue
        neighbor_type = _local_service_type(compact)
        if neighbor_type is None or annex_type != neighbor_type:
            continue
        if not _annex_next_to_service_marker(compact, neighbor_type):
            continue
        rule_id = registry.get((own_region, neighbor_type))
        if rule_id:
            return rule_id
    return None


def _paragraph_index(segment: TextSegment) -> int | None:
    """문단 위치 표기에서 문단 번호를 읽습니다(예: 'file.hwp#문단 12')."""
    match = re.search(r"문단\s*(\d+)", segment.location)
    return int(match.group(1)) if match else None


# 공고문 제목 권역(문단 0~7)에서 업무 이름을 세부유형으로 읽는 표입니다. 제목은
# '청소·미화 용역 입찰공고'처럼 세부기준 인용 문장 밖에 업무 이름을 적는 경우가 있습니다.
_NOTICE_TITLE_MARKERS: tuple[tuple[str, str], ...] = (
    ("생활폐기물", "WASTE_HOUSEHOLD"),
    ("폐기물", "WASTE"),
    ("환경미화", "SIMPLE_LABOR"),
    ("청소", "SIMPLE_LABOR"),
    ("시설분야", "FACILITY"),
    ("소프트웨어", "SW"),
    ("육상운송", "LAND_TRANSPORT"),
)
_GWANGJU_REGION_NAME = "광주광역시"


def _notice_title_service_type(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
) -> str | None:
    """공고문 제목 권역의 업무 표지로 세부유형 하나를 정합니다. 둘 이상이면 None 입니다."""
    found: list[str] = []
    for segment, text in prepared:
        if _document_kind(segment.file_name) != DOC_NOTICE:
            continue
        index = _paragraph_index(segment)
        if index is None or index > 7:
            continue
        for marker, service_type in _NOTICE_TITLE_MARKERS:
            if marker in text.compact and service_type not in found:
                found.append(service_type)
    return found[0] if len(found) == 1 else None


def _local_gwangju_title_rule_key(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
) -> str | None:
    """광주광역시 일반용역 기준을 별표 없이 인용한 청소·미화 공고의 키를 제목으로 보충합니다.

    광주광역시 공고는 「광주광역시 일반용역 적격심사 세부기준」만 인용하고 별표 번호와
    업무 이름을 적지 않는 경우가 있습니다. 공고 제목 권역이 청소·환경미화처럼 단순노무
    업무 하나만 밝히면 그 시·도의 단순노무 별표(별표 1-1)로 확정합니다. 제목이 시설분야·
    폐기물 등 다른 세부유형을 밝히거나 둘 이상이면 키를 내지 않습니다.
    """
    if _notice_title_service_type(prepared) != "SIMPLE_LABOR":
        return None
    regions: set[str] = set()
    for segment, text in prepared:
        if _document_kind(segment.file_name) != DOC_NOTICE:
            continue
        for sentence in _local_sentences(text):
            if "일반용역적격심사" not in sentence:
                continue
            if not _has_local_citation_verb(sentence):
                continue
            if _LOCAL_ANNEX_REF.search(sentence) is not None:
                continue
            if _local_service_type(sentence) is not None:
                continue
            region = _local_region_name(sentence)
            if region is not None:
                regions.add(region)
    if regions != {_GWANGJU_REGION_NAME}:
        return None
    return _local_representative_rules().get((_GWANGJU_REGION_NAME, "SIMPLE_LABOR"))


# 결합 규칙에서 적용 어구로 인정하는 표기입니다. 기준 이름 안의 '심사'나 첨부 기준표 제목의
# '…적격심사항목 및 배점한도'처럼 서술어 없이 표 이름만 적은 행을 적용 지목으로 읽지 않도록,
# 결정 어구만 씁니다.
_LOCAL_PAIR_CITATION_VERB = re.compile(r"적용|의하|의해|의함|의거|따라|따른|따름|평가기준")


def _local_document_pair_rule_key(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
    notice_date: date | None,
) -> str | None:
    """시·도 기준명 문단과 별표·용역유형 문단을 같은 문서 안에서 잇습니다(2026-12-14 K7).

    공고문이 '「경기도 일반용역 적격심사 세부기준 지침」이 적용됩니다'처럼 시·도와 기준명만
    적은 문단과, 다른 문단에서 '평가기준 [별표 1-1] 단순노무 용역 적격심사 세부기준에 의거'
    처럼 별표·세부유형·적용 어구를 적은 문단을 나누어 두면, 문장 단위 인용 검사는 어느 쪽도
    인용 요건을 채우지 못합니다. 두 문장이 같은 파일 안에 있을 때만 짝지어 그 시·도의
    세부유형 규칙을 확정합니다.

    짝은 별표 번호가 그 시·도에서 가리키는 세부유형과 문장이 적은 세부유형이 같을 때만
    인정합니다. 첨부 지침 본문의 '생활폐기물 수집·운반 용역은 별표 1-1을' 같은 다른 업무
    문장은 별표표(별표 1-1 = 단순노무)와 어긋나 짝에서 빠지고, 기준명만 적은 참고 규정
    문단이 공고의 적용 별표를 덮어쓰지 않습니다. 공고가 스스로 발행한 문서(공고문·과업
    지시서·제안요청서·안내서)만 보므로 첨부 예규 전문 안의 인용은 짝이 되지 않습니다.
    """
    heads: list[tuple[str, str]] = []
    for segment, text in prepared:
        if _document_kind(segment.file_name) not in _LOCAL_PRINTED_DOCS:
            continue
        for sentence in _local_sentences(text):
            if _LOCAL_ANNEX_REF.search(sentence) is not None:
                continue
            if _is_attached_document_row(sentence):
                continue
            if not _local_citation_shape(sentence):
                continue
            if _local_service_type(sentence) is not None:
                continue
            region = _local_region_name_with_shorthand(sentence)
            if region is None:
                continue
            heads.append((segment.file_name, region))
    if not heads:
        return None
    annex_types = _local_annex_service_types()
    found: list[str] = []
    for segment, text in prepared:
        if _document_kind(segment.file_name) not in _LOCAL_PRINTED_DOCS:
            continue
        for sentence in _local_sentences(text):
            if _is_attached_document_row(sentence):
                continue
            if _LOCAL_PAIR_CITATION_VERB.search(sentence) is None:
                continue
            service_type = _local_service_type(sentence)
            if service_type is None:
                continue
            tokens = {_annex_token(match.group(1)) for match in _LOCAL_ANNEX_REF.finditer(sentence)}
            if len(tokens) != 1:
                continue
            sentence_regions = {
                _LOCAL_REGION_ALIASES[match.group()]
                for match in _LOCAL_REGION_PATTERN.finditer(sentence)
            }
            for file_name, region in heads:
                if file_name != segment.file_name:
                    continue
                if sentence_regions and sentence_regions != {region}:
                    continue
                if annex_types.get((region, next(iter(tokens)))) != service_type:
                    continue
                key = _local_edition_effective_rule_key(region, service_type, notice_date)
                if key is not None and key not in found:
                    found.append(key)
    return found[0] if len(found) == 1 else None


_MOIS_LOCAL_ANNEX_PREFIX = "SERVC_TECH_QUAL_MOIS_LOCAL_"


def _document_rule_key_base(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
    notice_date: date | None = None,
    *,
    legacy_selection: bool = False,
) -> str | None:
    """문서 전체에서 별표를 하나로 확정합니다.

    근거 문단과 인용 문단이 다른 쪽에 있어도 같은 기준을 찾을 수 있도록 모든 문단을
    봅니다. 조달청·행안부 기준 문단은 세부유형이 다음 문단에 적히는 경우가 있어 같은
    파일의 앞뒤 문단까지 붙여 다시 봅니다. 시·도 기준은 기준 이름 자체에 붙은
    '일반용역'을 세부유형으로 오인하지 않도록 문단 안에서 확정하고, 별표 표기만 같은
    파일 앞뒤 문단에서 보충합니다(_local_neighbor_rule_key). 서로 다른 기준·별표가
    둘 이상 나오면 하나를 고르지 않고 None 입니다. 별표가 있는 문장의 키와 별표 없이
    기준만 인용한 문장의 키가 함께 나오면, 원문 근거가 강한 별표 문장의 키를 씁니다.
    경상북도는 인용 예규 번호나 공고일로 판본을 먼저 정하고 그 판본의 별표 번호 체계로
    세부유형을 다시 읽습니다(_gb_edition_rule_key).

    legacy_selection 은 인용 인식 확장(A6) 이전의 선택 규칙입니다. 등급이 같은 키가
    갈릴 때 근거 파일 우선순위로 고르지 않고(`_pps_declared_keys` 의 서식 조항 판정과
    `@under` 접미 정규화도 쓰지 않습니다) 둘 이상이면 키를 비웁니다. main 의 기준 경로
    선택 규칙과 같으며, 확장이 만든 키의 판본이 main 이 내던 판본을 덮어쓰는지
    대조하는 데만 씁니다(`_pps_facility_edition_by_main_rules`).
    """
    # 판본 표기와 세부유형이 다른 문단에 떨어지므로 판본은 문서 전체에서 한 번만 정합니다.
    compacts = [text.compact for _segment, text in prepared]
    gb_edition = _gb_document_edition(compacts, notice_date)
    local_editions = _local_document_editions(compacts, notice_date)
    keys: list[tuple[str, int, int, bool]] = []
    notice_keys: set[str] = set()

    def _edition_key(key: str | None, text: _NormalizedText) -> str | None:
        if key is None:
            return None
        if gb_edition is not None:
            mapped = _gb_edition_rule_key(text, key, gb_edition)
            if mapped is not _GB_UNHANDLED:
                return mapped  # type: ignore[return-value]
        mapped_local = _local_edition_rule_key(key, local_editions)
        return key if mapped_local is _LOCAL_EDITION_UNHANDLED else mapped_local  # type: ignore[return-value]

    # 공고문 계열 문서가 단순노무용역 적용을 밝히면, 같은 파일의 인천 일반용역
    # 별표 1 인용은 단순노무 행을 고른 것으로 읽습니다. 표기가 별표 인용과 다른
    # 문단에 떨어져도 같은 공고문 안에서 확인된 경우만 반영하고, 첨부 예규 원문
    # 표의 '(단순노무용역 적용)' 행은 세부유형 표지로 세지 않습니다.
    marker_files = {
        segment.file_name
        for segment, text in prepared
        if _document_kind(segment.file_name) == DOC_NOTICE
        and any(_states_simple_labor_applied(sentence) for sentence in _local_sentences(text))
    }
    for index, (_segment, text) in enumerate(prepared):
        standard = _best_standard(_standard_matches(text))
        path_key = _standard_path_key(standard, text)
        edition_handled = False
        if path_key is not None:
            key, level = path_key, _KEY_BASIS_ANNEX
        else:
            local = _local_rule_key_with_basis(text)
            if local is None:
                key, level = None, _KEY_BASIS_NONE
            else:
                key = local[0]
                level = _KEY_BASIS_ANNEX if local[1] else _KEY_BASIS_SENTENCE
                if (
                    level == _KEY_BASIS_ANNEX
                    and _SIMPLE_LABOR_EXCLUSION.search(text.compact) is None
                    and (
                        _segment.file_name in marker_files
                        or any(
                            _states_simple_labor_applied(sentence)
                            for sentence in _local_sentences(text)
                        )
                    )
                ):
                    promoted = _incheon_simple_labor_key(text, key, notice_date)
                    if promoted is not None:
                        key = promoted
                # 인천은 일반용역·폐기물처리용역도 인용 예규 판이나 공고일 기준
                # 판본 키로 맞춥니다. 단순노무 키로 이미 바뀐 경우에는 같은 판본
                # 규칙이 다시 나오므로 결과가 바뀌지 않습니다.
                mapped_incheon = _incheon_edition_rule_id(text, key, notice_date)
                if mapped_incheon is not None:
                    key = mapped_incheon
                if gb_edition is not None:
                    # 판본을 확정했으면 그 판에 없는 세부유형은 다른 판의 키로 대신하지
                    # 않습니다. 이웃 문단 보충도 같은 판본 기준을 우회하므로 건너뜁니다.
                    mapped = _gb_edition_rule_key(text, key, gb_edition)
                    if mapped is not _GB_UNHANDLED:
                        key = mapped  # type: ignore[assignment]
                        edition_handled = True
                if local_editions:
                    # 공고일·인용 기준 판본이 현행 키의 판본보다 앞서면 같은 세부유형의
                    # 그 판본 키로 바꿉니다. 그 판본에 세부유형이 없으면 키를 비우고,
                    # 이웃 문단이 다른 판의 키를 대신 붙이지 못하게 합니다.
                    mapped_local = _local_edition_rule_key(key, local_editions)
                    if mapped_local is not _LOCAL_EDITION_UNHANDLED:
                        key = mapped_local  # type: ignore[assignment]
                        edition_handled = True
        if key is None and not edition_handled:
            neighbor = _neighbor_text(prepared, index)
            if neighbor is not None:
                neighbor_standard = _best_standard(_standard_matches(neighbor))
                if (
                    neighbor_standard is not None
                    and neighbor_standard.key in _PPS_NEIGHBOR_STANDARDS
                ):
                    key = _standard_path_key(neighbor_standard, neighbor, forward_only=True)
                if key is None:
                    key = _local_neighbor_rule_key(
                        text,
                        neighbor,
                        gb_edition=(gb_edition if gb_edition == _GB_OLD_EFFECTIVE_DATE else None),
                    )
                if key is not None and gb_edition == _GB_OLD_EFFECTIVE_DATE:
                    # 이웃 문단에서 가져온 키도 확정한 구판의 별표 번호 체계로 다시 읽습니다.
                    mapped = _gb_edition_rule_key(neighbor, key, gb_edition)
                    if mapped is not _GB_UNHANDLED:
                        key = mapped  # type: ignore[assignment]
                if key is not None and local_editions:
                    mapped_local = _local_edition_rule_key(key, local_editions)
                    if mapped_local is not _LOCAL_EDITION_UNHANDLED:
                        key = mapped_local  # type: ignore[assignment]
            if key is not None:
                level = _KEY_BASIS_NEIGHBOR
        if key is not None:
            # 서식 조항·숙지 목록·항목 참조 문단에서만 나온 키를 가려내도록 표시합니다.
            boilerplate = level != _KEY_BASIS_NEIGHBOR and _pps_boilerplate_only(text)
            item = (key, level, _file_priority(_segment.file_name), boilerplate)
            if item not in keys:
                keys.append(item)
            if _document_kind(_segment.file_name) == DOC_NOTICE:
                notice_keys.add(key)
    declared = (
        [(key, level, priority) for key, level, priority, _boilerplate in keys]
        if legacy_selection
        else _pps_declared_keys(keys, prepared)
    )
    if not declared:
        for _segment, text in prepared:
            split_key = _local_split_citation_rule_key(_local_sentences(text))
            if split_key is not None:
                return _edition_key(split_key, text)
        # 앞 조각에 별표가 없는 분할 인용은 기본 배열로 문서 전체를 다 본 뒤에만 봅니다.
        # 그래야 이미 회수된 다른 근거 키를 이 확장이 덮어쓰지 않습니다.
        for _segment, text in prepared:
            split_key = _local_split_citation_rule_key(_local_sentences(text), annex_in_tail=True)
            if split_key is not None:
                return _edition_key(split_key, text)
        for _segment, text in prepared:
            clause_key = _local_application_clause_rule_key(_local_sentences(text))
            if clause_key is not None:
                return _edition_key(clause_key, text)
        # 광주광역시 공고명이 청소·환경미화만 밝힌 경우 별표 1-1 세부유형을 보충합니다.
        # 등록된 별표 키를 앞 경로가 이미 냈다면 여기까지 오지 않으므로 덮지 않습니다.
        title_key = _local_gwangju_title_rule_key(prepared)
        if title_key is not None:
            return title_key
        # 별표·구분 표기·공고명 업무 낱말로 세부유형을 보충하는 마지막 수단입니다.
        # 앞의 경로가 하나도 키를 내지 못했을 때만 쓰므로 확정된 키를 바꾸지 않습니다.
        context_key = _local_context_rule_key(prepared, notice_date, gb_edition)
        if context_key is not None:
            return context_key
        # 인천 공고문이 484호 별표 1 인용을 발령일 중간에서 끊고 단순노무 적용을
        # 밝힌 문서는 그 판본의 단순노무 키가 맞습니다. 484호 인용과 단서를 함께
        # 확인하므로 다른 인천 공고의 종전 키를 바꾸지 않습니다.
        incheon_key = _incheon_split_simple_labor_key(prepared, notice_date)
        if incheon_key is not None:
            return incheon_key
        # 751 판은 별표 값이 748 판과 같아 공고일로 고르지 않습니다. 공고문이 예규
        # 제751호를 적용 기준으로 인용하며 별표 1-1 을 지목했는데 다른 경로가 키를 내지
        # 못한 문서만 751 판 규칙을 붙입니다.
        gg_751_key = _gg_751_fallback_rule_key(prepared)
        if gg_751_key is not None:
            return gg_751_key
        # 일반용역 후보가 둘인 대전·경북은 공고명 업무 낱말과 공고일 판본으로 고릅니다.
        # 시·도 판정의 마지막 수단이므로 기관 자체 기준 레지스트리보다 먼저 봅니다.
        word_key = _local_word_fallback_rule_key(prepared, notice_date, gb_edition)
        if word_key is not None:
            return word_key
        # 시·도·조달청·행안부 판정이 하나도 확정되지 않은 문서만 기관 자체 기준
        # 레지스트리를 봅니다. 이미 키가 있으면 그 키를 바꾸지 않습니다.
        registry_key = _institution_registry_key(prepared, notice_date)
        if registry_key is not None:
            return registry_key
        return None
    best_level = max(level for _key, level, _priority in declared)
    if legacy_selection:
        # 확장 이전(main) 선택 규칙: 같은 등급의 키가 둘 이상이면 하나를 고르지 않습니다.
        legacy_best = list(
            dict.fromkeys(key for key, level, _priority in declared if level == best_level)
        )
        return legacy_best[0] if len(legacy_best) == 1 else None
    level_keys = [(key, priority) for key, level, priority in declared if level == best_level]
    # 같은 등급에서 키가 갈리면 근거 파일의 우선순위가 높은 쪽을 씁니다(공고문 > 첨부
    # 예규 전문). 첨부 예규 전문의 별표 목록과 공고문의 적용 별표가 동률로 잡히던
    # 공고(CITE 조사 원인 A6)를 공고문 지목으로 확정하기 위해서입니다.
    best_priority = max(priority for _key, priority in level_keys)
    best = list(dict.fromkeys(key for key, priority in level_keys if priority == best_priority))
    if len(best) == 1:
        return best[0]
    # 같은 별표의 띠 표기 차이(@under)만 남았으면 접미를 뗀 규칙 ID 로 확정합니다.
    # 별표 번호가 같으므로 띠는 판별기가 DB 추정가격으로 다시 고릅니다.
    bases = list(
        dict.fromkeys(
            key[: -len(PPS_DECLARED_UNDER_SUFFIX)]
            if key.endswith(PPS_DECLARED_UNDER_SUFFIX)
            else key
            for key in best
        )
    )
    if len(bases) == 1:
        return bases[0]
    # 공고문 밖에 붙인 행정안전부 예규 전문의 별표끼리만 갈린 경우입니다. 공고문이 시·도
    # 기준을 지목했으면 예규 전문의 충돌에 막히지 않고 시·도 문맥으로 확정합니다.
    if all(
        key.startswith(_MOIS_LOCAL_ANNEX_PREFIX) and key not in notice_keys for key in bases
    ) and _remaining_rule_region(prepared):
        return _local_context_rule_key(prepared, notice_date, gb_edition)
    return None


def _wide_document_rule_key(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
) -> str | None:
    """기준 인용을 넓게 읽어 문서의 별표 하나를 회복합니다(원인 A1~A9).

    기존 경로(표준 표·시·도 규칙·잔여 규칙·행 선택 규칙·기관 레지스트리)가 규칙 키를 하나도
    내지 못한 문서에만 호출합니다. 그래야 이미 키가 나온 공고의 판정을 흔들지 않습니다. 후보가
    여럿이면 근거 등급이 높은 쪽, 그다음 근거 파일 우선순위가 높은 쪽을 씁니다.
    """
    keys: list[tuple[str, int, int, bool]] = []
    for segment, text in prepared:
        priority = _file_priority(segment.file_name)
        # 서식 조항·숙지 목록·항목 참조 문단만으로 키를 정하지 않도록 문단 단위로 표시합니다.
        boilerplate = _pps_boilerplate_only(text)
        for wide_key, wide_level in _pps_citation_rule_keys(text):
            item = (wide_key, wide_level, priority, boilerplate)
            if item not in keys:
                keys.append(item)
    declared = _pps_declared_keys(keys, prepared)
    if not declared:
        return None
    best_level = max(level for _key, level, _priority in declared)
    level_keys = [(key, priority) for key, level, priority in declared if level == best_level]
    best_priority = max(priority for _key, priority in level_keys)
    best = list(dict.fromkeys(key for key, priority in level_keys if priority == best_priority))
    if len(best) != 1:
        bases = list(
            dict.fromkeys(
                key[: -len(PPS_DECLARED_UNDER_SUFFIX)]
                if key.endswith(PPS_DECLARED_UNDER_SUFFIX)
                else key
                for key in best
            )
        )
        if len(bases) != 1:
            return None
        best = bases
    return _pps_cited_edition_rule_key(best[0], prepared)


# 공고문이 인쇄한 낙찰하한율입니다. 별표 1 하나가 '단순노무 외'와 '단순노무' 행을
# 함께 실은 시·도에서 두 행의 구간 율이 다르면, 인쇄 율과 같은 행을 고르는 근거가
# 됩니다. 소수점 세 자리까지 적힌 값만 읽어 역산·추정값과 섞이지 않게 합니다.
_LOCAL_PRINTED_LWLT = re.compile(r"낙찰\s*하한\s*[율률][^0-9]{0,12}(\d{2,3}\.\d{3})\s*%")
# 인쇄 하한율을 비교할 추정가격 구간입니다. '5억 원 미만'처럼 '원'과 띄어쓰기가
# 달라도 같은 상한으로 읽습니다.
_LOCAL_PRINTED_BAND_UPPER = re.compile(r"추정가격\s*(\d+)\s*억\s*원?\s*미만")
# 공고문·과업지시서가 단순노무 행 적용을 밝히는 표기입니다. 두 행의 구간 율이 같은
# 금액 띠에서는 인쇄 율만으로 행을 가를 수 없으므로, 이 지목을 함께 근거로 씁니다.
_LOCAL_SIMPLE_ROW_DECLARED = re.compile(
    r"단순노무에\s*의한\s*(?:일반)?\s*용역(?:으로|을|를)?\s*(?:평가|적용|심사)"
    r"|단순노무용역(?:으로|을|를)?\s*(?:평가|적용|반영|심사)"
    r"|단순노무자\s*\d+\s*(?:명|인)"
)
# 인쇄 낙찰하한율과 추정가격 구간을 읽을 공고 문서 종류입니다. 첨부한 다른 용역 배점표나
# 기준 원문(예규 전문)은 공고가 적용하는 행·구간의 근거가 아니므로 뺍니다.
_LOCAL_PRINTED_DOCS = frozenset({DOC_NOTICE, DOC_TASK_SPEC, DOC_RFP, DOC_GUIDE})


def _local_printed_lwlt_rates(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
) -> frozenset[Decimal]:
    """공고 문서가 인쇄한 낙찰하한율을 모읍니다.

    공고문·과업지시서처럼 공고가 스스로 발행한 문서만 봅니다. 첨부한 다른 용역 배점표
    (입찰서류.zip 안 보험용역 적격심사표 등)의 율은 공고가 적용하는 행의 근거가
    아니므로 세지 않습니다.
    """
    rates: set[Decimal] = set()
    for segment, text in prepared:
        if _document_kind(segment.file_name) not in _LOCAL_PRINTED_DOCS:
            continue
        for match in _LOCAL_PRINTED_LWLT.finditer(text.compact):
            rates.add(Decimal(match.group(1)))
    return frozenset(rates)


def _local_printed_price_band(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
) -> int | None:
    """공고 문서가 밝힌 추정가격 상한(원)이 하나면 그 값을 줍니다.

    적격심사·별표를 함께 적은 인용 문장의 구간을 먼저 봅니다. '〈별표1〉4. 추정가격 2억원
    미만'처럼 행 번호에서 문장이 끊기면 바로 앞 문장의 별표 표기를 함께 읽습니다. 그런
    인용이 없을 때만 하한율을 인쇄한 문장의 구간을 봅니다. 첨부한 기준 원문(예규 전문)이나
    다른 용역 배점표가 서술한 금액 띠는 공고가 적용하는 구간이 아니므로 여기서 세지
    않습니다.
    """
    with_rate: set[int] = set()
    cited: set[int] = set()
    for segment, text in prepared:
        if _document_kind(segment.file_name) not in _LOCAL_PRINTED_DOCS:
            continue
        previous = ""
        for sentence in _local_sentences(text):
            bands = {
                int(match.group(1)) * 100_000_000
                for match in _LOCAL_PRINTED_BAND_UPPER.finditer(sentence)
            }
            if bands:
                if (
                    "적격심사" in sentence
                    or _LOCAL_ANNEX_REF.search(sentence) is not None
                    or _LOCAL_ANNEX_REF.search(previous) is not None
                ):
                    cited.update(bands)
                if _LOCAL_PRINTED_LWLT.search(sentence) is not None:
                    with_rate.update(bands)
            previous = sentence
    if len(cited) == 1:
        return next(iter(cited))
    if len(with_rate) == 1:
        return next(iter(with_rate))
    return None


def _local_declares_simple_labor_row(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
) -> bool:
    """공고문·과업지시서가 단순노무 행 적용이나 단순노무자 배치를 밝히는지 봅니다.

    '단순노무 외'처럼 단순노무를 빼는 표기가 같은 문장에 있으면 지목으로 세지 않고,
    적용 배제 어구가 뒤따르는 문장도 세지 않습니다. 기준 원문(예규 전문) 첨부의
    정의·목록 문장은 세부유형 지목이 아니므로 문서 종류로 걸러 냅니다.
    """
    for segment, text in prepared:
        if _document_kind(segment.file_name) not in {
            DOC_NOTICE,
            DOC_TASK_SPEC,
            DOC_RFP,
            DOC_CONTRACT,
        }:
            continue
        for sentence in _local_sentences(text):
            if _SIMPLE_LABOR_EXCLUSION.search(sentence) is not None:
                continue
            match = _LOCAL_SIMPLE_ROW_DECLARED.search(sentence)
            if match is None:
                continue
            if (
                _SIMPLE_LABOR_APPLIED_NEGATION.search(sentence[match.end() : match.end() + 80])
                is not None
            ):
                continue
            return True
    return False


def _local_rule_band_lwlt_rates(rule: object, upper_bound: int | None) -> frozenset[Decimal]:
    """규칙의 인쇄 하한율 집합을 줍니다. 구간을 알면 그 구간 값만 봅니다.

    구간 하한율이 비어 있으면 규칙 대표값을 씁니다. 구간을 특정했는데 그 규칙에 그
    상한의 구간이 없으면 규칙 전체 구간 값을 써서, 구간을 못 찾았다는 이유만으로
    다른 행을 고르지 않게 합니다.
    """
    bands = getattr(rule, "price_bands", None) or ()
    if upper_bound is not None:
        selected = [
            band for band in bands if getattr(band, "upper_bound", None) == Decimal(upper_bound)
        ]
        if selected:
            rates: set[Decimal] = set()
            for band in selected:
                rate = getattr(band, "lwlt_rate", None)
                if rate is None:
                    rate = getattr(rule, "lwlt_rate", None)
                if rate is not None:
                    rates.add(rate)
            if rates:
                return frozenset(rates)
    rates = {rate for band in bands if (rate := getattr(band, "lwlt_rate", None)) is not None}
    if rates:
        return frozenset(rates)
    rate = getattr(rule, "lwlt_rate", None)
    return frozenset({rate}) if rate is not None else frozenset()


def _local_explicit_row_citation(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
    region_name: str,
    service_type: str,
    notice_date: date | None,
) -> bool:
    """공고문이 별표 번호로 그 행을 직접 지목했는지 봅니다.

    별표 번호가 별표표에서 행 하나로 매핑되고 그 행이 지금 세부유형과 같으면, 인쇄
    낙찰하한율보다 별표 지목이 강한 근거입니다. 경상북도처럼 판본마다 별표 번호가 다른
    세부유형을 가리키는 지역은 공고일·인용 예규로 정한 판본의 별표표를 씁니다. 서울처럼
    별표 1 이 두 행을 함께 실어 매핑이 하나로 정해지지 않는 판본은 지목으로 세지 않습니다.
    """
    annex_types = _local_annex_service_types()
    gb_types: dict[str, str] = {}
    if region_name == _GB_REGION_NAME:
        edition = _gb_document_edition([text.compact for _segment, text in prepared], notice_date)
        gb_types = _GB_ANNEX_SERVICE_TYPES.get(edition or "", {})
    for _segment, text in prepared:
        for sentence in _local_sentences(text):
            for match in _LOCAL_ANNEX_REF.finditer(sentence):
                token = _annex_token(match.group(1))
                mapped = gb_types.get(token) if gb_types else annex_types.get((region_name, token))
                if mapped == service_type:
                    return True
    return False


def _local_row_by_printed_lwlt(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
    notice_date: date | None,
    key: str,
) -> str | None:
    """공고문 인쇄 하한율과 맞는 행이 하나뿐이면 그 행의 키로 바꿉니다.

    별표 1 하나가 '단순노무 외'와 '단순노무' 행을 함께 실은 시·도에서, 공고일 판본의
    두 행 규칙이 모두 있고 문서가 하한율을 하나만 인쇄했을 때만 동작합니다. 인쇄 율이
    어느 행과도 맞지 않거나 두 행 모두와 맞거나 인쇄가 없으면 지금 키를 그대로 둡니다.
    두 행의 구간 율이 같은 금액 띠에서는 공고문·과업지시서가 단순노무 행 적용을
    밝힌 경우에만 단순노무 행으로 바꿉니다.
    """
    if notice_date is None:
        return None
    from src.app.services.evaluation_rules import LOCAL_RULES

    current = next(
        (rule for rule in LOCAL_RULES if getattr(rule, "rule_id", "") == key),
        None,
    )
    if current is None:
        return None
    region_name = getattr(current, "region_name", None)
    if not region_name or getattr(current, "service_type", "") not in {
        "GENERAL",
        "SIMPLE_LABOR",
    }:
        return None
    candidates = {
        service_type: candidate
        for service_type in ("GENERAL", "SIMPLE_LABOR")
        if (candidate := _local_edition_effective_rule_key(region_name, service_type, notice_date))
        is not None
    }
    if len(candidates) != 2 or key not in candidates.values():
        return None
    if _local_explicit_row_citation(
        prepared,
        region_name,
        getattr(current, "service_type", ""),
        notice_date,
    ):
        # 공고문이 별표 번호로 지금 행을 직접 지목했으면 인쇄 율보다 그 지목을 먼저
        # 봅니다. 별표 1 이 행 하나로만 매핑된 판본(경북 1568 별표 1 일반용역, 경기
        # 별표 1-1 단순노무)에서 인쇄 율만으로 다른 행을 붙이지 않기 위해서입니다.
        return None
    printed = _local_printed_lwlt_rates(prepared)
    if len(printed) != 1:
        return None
    rate = next(iter(printed))
    upper_bound = _local_printed_price_band(prepared)
    matched: list[str] = []
    for service_type, candidate in candidates.items():
        rule = next(
            (item for item in LOCAL_RULES if getattr(item, "rule_id", "") == candidate),
            None,
        )
        if rule is None:
            continue
        if rate in _local_rule_band_lwlt_rates(rule, upper_bound):
            matched.append(service_type)
    if len(matched) == 1:
        return candidates[matched[0]]
    if matched == ["GENERAL", "SIMPLE_LABOR"] and _local_declares_simple_labor_row(prepared):
        return candidates["SIMPLE_LABOR"]
    return None


# 2026-12-13 4개 업종 잔여 21건 규칙(R-A~R-H)입니다. 문서 기준 키가 하나도 확정되지
# 않은 문서에만 적용해, 이미 키가 있는 공고의 판정은 바꾸지 않습니다. 근거와 공고별
# 기대 행은 .orca/evidence/core4_remaining_bc_20261213.md 5장과 같은 이름의 .tsv 에
# 있습니다. R-F 의 경합 해소 순서는 (1) 별표·금액 구간 지목, (2) 인쇄율 유일 일치,
# (3) 단순노무 행 선언이고, 그래도 갈리면 키를 만들지 않습니다.
_REMAINING_RULE_REGIONS = frozenset(
    {
        "부산광역시",
        _SEOUL_REGION_NAME,
        _INCHEON_REGION_NAME,
        "충청북도",
    }
)
# 서울·인천 별표 1 은 2억원 미만 구간에서 '단순노무 외'와 '단순노무' 두 행의 입찰가격
# 산식·통과점수·인쇄 하한율(87.745%)이 같습니다. 이 구간은 인쇄율로도 업무 낱말로도
# 행을 가를 근거가 없습니다. 공고문이 단순노무 행 적용을 직접 밝히면 그 행을, 밝히지
# 않으면 두 행이 동치이므로 일반용역(단순노무 외) 행을 씁니다(R-G, 2026-12-13 변경).
_REMAINING_EQUIVALENT_RATE_REGIONS = frozenset({_SEOUL_REGION_NAME, _INCHEON_REGION_NAME})
# 충청북도·울산광역시·전북특별자치도·부산광역시도 2억원 미만에서 일반행·단순노무행의
# 하한율·산식·통과점수가 같습니다. 잔여 규칙이 업무 낱말로 행을 고른 공고는 그대로 두고,
# 행을 고르지 못한 문서의 동치 폴백에서만 이 지역들을 허용합니다.
# 울산·전북·부산은 플러그인의 `EQUIVALENT_ROW_EXTENDED_REGIONS` 를 파일 끝에서 합칩니다.
_ROWIMPL_EQUIVALENT_RATE_REGIONS = _REMAINING_EQUIVALENT_RATE_REGIONS | {"충청북도"}
# 두 행 동치로 일반 행 키를 낼 때 판정 근거에 남기는 표기입니다.
_REMAINING_EQUIVALENT_BASIS = "두 행 동치"
# 대전광역시 판본(공고 제2025-9528호)의 별표 6 도 2억원 미만에서 청소·시설물경비·시설물관리
# 행과 소프트웨어·폐기물처리·기타 일반 행의 산식·통과점수(95점)·낙찰하한율(87.745%)이
# 같습니다. 사용자 결정(2026-12-15)에 따라 12-13 두 행 동치 결정을 이 판본까지 넓히므로,
# `_daejeon_equivalent_rule_key` 는 같은 근거 표기를 씁니다.
_DAEJEON_REGION_NAME = "대전광역시"
_DAEJEON_EQUIVALENT_UPPER_BOUND = 200_000_000
# 시·도 기준 인용 문장을 찾는 표지와, 금액 구간·인쇄율을 읽을 문장 표지입니다.
_REMAINING_CITATION_HINTS = ("적격심사", "세부기준")
_REMAINING_BAND_HINTS = ("적격심사", "세부기준", "낙찰하한율", "별표")
# 폐기물처리용역 적격심사 세부기준은 일반용역 기준이 아닙니다. 이 기준을 인용한
# 문장은 잔여 규칙의 시·도 인용으로 세지 않습니다(준설·석면폐기물 공고 보호).
_REMAINING_OTHER_STANDARD = re.compile(r"폐기물\s*처리\s*용역|건설\s*폐기물")
# 위치자격·참가자격 문맥입니다. 본점·사업장 소재지 요건이나 입찰참가자격 등록 요건,
# 영업구역 포함 요건에 든 시·도는 발주 기준의 시·도가 아니므로 인용 지역으로 세지
# 않습니다. 같은 문장에 기준 인용이 섞인 경우 시·도 이름 바로 뒤에 인용 표지
# ('일반용역'·'적격심사'·'세부기준')가 붙은 시·도만 인용 지역으로 셉니다.
_REMAINING_LOCATION_QUALIFICATION = re.compile(r"소재지|소재한업체|영업구역|입찰참가자격")
# 문의처·연락처 문맥의 기관명 안 지역명은 발주 기준의 시·도가 아닙니다.
_REMAINING_CONTACT_CONTEXT = re.compile(r"문의|연락처|전화|팩스|☎")
# '(광주광역시 예규)' 같은 발행처 괄호 안 지역명은 보조 표기로 봅니다.
_REMAINING_ISSUER_NOTE = re.compile(r"예규|공고|고시")
_REMAINING_CITATION_AFTER_REGION = re.compile(r"일반용역|적격심사|세부기준|세부지침")
_REMAINING_CITATION_AFTER_REGION_WINDOW = 12
_REMAINING_PRINTED_LWLT = re.compile(r"(\d{2}\.\d{3})\s*%")
_REMAINING_BAND_UNDER = re.compile(r"(\d+)\s*억\s*원?\s*미만")
_REMAINING_BAND_OVER = re.compile(r"(\d+)\s*억\s*원?\s*이상")
# 공고문이 추정가격을 직접 적으면 그 금액으로 구간을 정합니다. '14억 2,707만원'과
# '1,427,075,981원' 두 표기를 읽습니다.
_REMAINING_PRICE_WON = re.compile(r"추정\s*가격[^0-9]{0,12}(\d{1,3}(?:,\d{3}){1,4})\s*(?:원)?")
_REMAINING_PRICE_EOK = re.compile(
    r"추정\s*가격[^0-9]{0,12}(\d{1,4})\s*억(?:\s*(\d{1,4})\s*만\s*원?)?"
)
# '추정가격 5억원 미만'처럼 금액이 아니라 구간을 지목한 표기는 금액 후보에서 뺍니다.
_REMAINING_BAND_DESIGNATION = re.compile(r"\s*원?\s*(?:미만|이상)")
# 추정가격 표기가 없을 때만 쓰는 기초금액 폴백입니다. 기초금액은 부가가치세를 포함해
# 적는 표기가 있어('206,132,680원 -VAT포함'), 그 표기에서는 추정가격을 역산합니다.
_REMAINING_BUDGET_WON = re.compile(r"기초\s*금액[^0-9]{0,60}?(\d{1,3}(?:,\d{3}){1,4})\s*원")
_REMAINING_BUDGET_VAT = re.compile(r"VAT\s*포함|부가\s*세?\s*포함|부가가치세\s*포함")
_REMAINING_PRICE_THRESHOLDS = (200_000_000, 500_000_000, 1_000_000_000, 3_000_000_000)
# R-C: 종전 선언 정규식은 '단순노무에 의한 일반용역' 뒤에 평가·적용·심사 어미를
# 요구합니다. 부산 공고문처럼 인쇄 하한율 괄호 안에 '(단순노무에의한일반용역)'만
# 적는 표기를 함께 읽습니다. 종전 정규식을 고치면 이미 키가 있는 공고의 행 보정
# (_local_row_by_printed_lwlt)까지 바뀌므로 잔여 규칙 전용 표로 따로 둡니다.
_REMAINING_SIMPLE_ROW_DECLARED = re.compile(
    r"단순노무에\s*의한\s*(?:일반)?\s*용역(?:으로|을|를)?\s*(?:평가|적용|심사)"
    r"|단순노무용역(?:으로|을|를)?\s*(?:평가|적용|반영|심사)"
    r"|단순노무자\s*\d+\s*(?:명|인)"
    r"|\(\s*단순노무에\s*의한\s*(?:일반)?\s*용역\s*\)"
    r"|\d{2}\.\d{3}\s*%\s*\(\s*단순노무(?:에\s*의한\s*(?:일반)?)?\s*용역\s*\)"
    r"|(?:본|동)\s*용역은\s*단순노무"
)


def _remaining_rule_region(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
) -> str | None:
    """적격심사·세부기준을 적은 문장이 지목한 시·도를 하나로 줍니다.

    R-E: '서울시 일반용역 적격심사 세부기준'처럼 줄여 쓴 표기도 서울특별시로 읽습니다.
    시·도가 둘 이상 나오면 하나를 고르지 않습니다. 폐기물처리용역 적격심사
    세부기준처럼 일반용역 기준이 아닌 인용은 세지 않습니다. 본점소재지 요건처럼
    위치자격·참가자격 문맥에 든 시·도는 인용 지역으로 세지 않으며(같은 문장에
    기준 인용이 섞이면 표지가 바로 붙은 시·도만 셉니다), 복수 시·도가 나열되면
    지역을 미확정으로 둡니다.
    """
    regions: set[str] = set()
    for _segment, text in prepared:
        for sentence in _local_sentences(text):
            if not any(hint in sentence for hint in _REMAINING_CITATION_HINTS):
                continue
            if _REMAINING_OTHER_STANDARD.search(sentence) is not None:
                continue
            protected = (
                _REMAINING_LOCATION_QUALIFICATION.search(sentence) is not None
                or _REMAINING_CONTACT_CONTEXT.search(sentence) is not None
            )
            matches = list(_LOCAL_REGION_PATTERN.finditer(sentence))
            issuer_spans = [
                note.span()
                for note in re.finditer(r"\([^)]*\)", sentence)
                if _REMAINING_ISSUER_NOTE.search(note.group()) is not None
            ]
            outside_note = [
                match
                for match in matches
                if not any(start <= match.start() < end for start, end in issuer_spans)
            ]
            for match in matches:
                if outside_note and any(
                    start <= match.start() < end for start, end in issuer_spans
                ):
                    continue
                if (
                    protected
                    and _REMAINING_CITATION_AFTER_REGION.search(
                        sentence[
                            match.end() : match.end() + _REMAINING_CITATION_AFTER_REGION_WINDOW
                        ]
                    )
                    is None
                ):
                    continue
                regions.add(_LOCAL_REGION_ALIASES[match.group()])
            if _SEOUL_SHORT_STANDARD.search(sentence) is not None:
                regions.add(_SEOUL_REGION_NAME)
    if len(regions) != 1:
        return None
    return next(iter(regions))


def _remaining_loose_rates(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
    *,
    include_other: bool = False,
) -> frozenset[Decimal]:
    """적격심사·세부기준·별표 표지가 있는 문장의 소수 세 자리 율을 모읍니다.

    공고가 스스로 발행한 문서를 먼저 봅니다. 그 문서에 율이 없을 때만 첨부 내역서처럼
    문서 종류를 알 수 없는 첨부(`other`)까지 읽습니다(R26BK01401820·R26BK01312798 처럼
    하한율을 내역서에만 적은 공고).
    """
    rates: set[Decimal] = set()
    for segment, text in prepared:
        if not include_other and _document_kind(segment.file_name) not in _LOCAL_PRINTED_DOCS:
            continue
        for sentence in _local_sentences(text):
            if not any(hint in sentence for hint in _REMAINING_BAND_HINTS):
                continue
            rates.update(
                Decimal(match.group(1)) for match in _REMAINING_PRINTED_LWLT.finditer(sentence)
            )
    return frozenset(rates)


def _remaining_printed_rate(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
) -> Decimal | None:
    """공고 문서가 인쇄한 낙찰하한율 하나를 줍니다.

    종전 인쇄율 표('낙찰하한율' 표지 필수)를 먼저 봅니다. 표지 없이 '87.745%'만
    적은 공고문은 적격심사·세부기준·별표가 같은 문장에 있을 때만 소수 세 자리 값을
    읽습니다. 그 문서에 율이 없으면 문서 종류를 알 수 없는 첨부 내역서까지 읽습니다.
    율이 둘 이상이면 하나를 고르지 않습니다.
    """
    rates = _local_printed_lwlt_rates(prepared)
    if rates:
        return next(iter(rates)) if len(rates) == 1 else None
    loose = _remaining_loose_rates(prepared)
    if not loose:
        loose = _remaining_loose_rates(prepared, include_other=True)
    return next(iter(loose)) if len(loose) == 1 else None


def _remaining_annex_band_values(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
    *,
    include_other: bool = False,
) -> tuple[set[int], set[int]]:
    """별표 지목 바로 뒤에 붙은 금액 구간 표기를 상한·하한 집합으로 줍니다(R-A).

    '[별표1 중 3.'과 '추정가격 5억원 미만 2억원 이상인 일반용역]'처럼 표지가 두 문장으로
    갈리면 문장 단위 표지 검사로는 구간을 읽지 못합니다. 압축 텍스트에서 별표 번호 바로
    뒤 80자 안의 구간 표기를 함께 읽습니다.
    """
    under: set[int] = set()
    over: set[int] = set()
    for segment, text in prepared:
        if not include_other and _document_kind(segment.file_name) not in _LOCAL_PRINTED_DOCS:
            continue
        compact = text.compact
        for match in _LOCAL_ANNEX_REF.finditer(compact):
            window = compact[match.end() : match.end() + 80]
            under.update(
                int(item.group(1)) * 100_000_000 for item in _REMAINING_BAND_UNDER.finditer(window)
            )
            over.update(
                int(item.group(1)) * 100_000_000 for item in _REMAINING_BAND_OVER.finditer(window)
            )
    return under, over


def _remaining_band_spec(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
    *,
    include_other: bool = False,
) -> tuple[str, int] | None:
    """공고 문서가 밝힌 추정가격 구간을 ('under'|'over', 금액) 하나로 줍니다.

    '추정가격 5억원 미만 2억원 이상'처럼 상·하한을 함께 적으면 상한을 씁니다. 구간
    표기가 없고 추정가격 금액만 있으면 그 금액이 속하는 구간의 상한을 씁니다. 금액이
    아니라 구간을 지목한 표기('추정가격 2억원 미만인 용역')는 금액으로 읽지 않습니다.
    추정가격 표기가 없으면 기초금액을 금액 후보로 씁니다. 기초금액에 부가가치세 포함
    표기가 붙으면 추정가격을 역산합니다. 후보가 둘 이상이면 구간을 정하지 않습니다.
    """
    under: set[int] = set()
    over: set[int] = set()
    amounts: set[int] = set()
    budgets: set[int] = set()
    for segment, text in prepared:
        if not include_other and _document_kind(segment.file_name) not in _LOCAL_PRINTED_DOCS:
            continue
        for sentence in _local_sentences(text):
            if any(hint in sentence for hint in _REMAINING_BAND_HINTS):
                under.update(
                    int(match.group(1)) * 100_000_000
                    for match in _REMAINING_BAND_UNDER.finditer(sentence)
                )
                over.update(
                    int(match.group(1)) * 100_000_000
                    for match in _REMAINING_BAND_OVER.finditer(sentence)
                )
            amounts.update(
                int(match.group(1).replace(",", ""))
                for match in _REMAINING_PRICE_WON.finditer(sentence)
            )
            for match in _REMAINING_BUDGET_WON.finditer(sentence):
                amount = int(match.group(1).replace(",", ""))
                tail = sentence[match.end() : match.end() + 24]
                if _REMAINING_BUDGET_VAT.search(tail) is not None:
                    amount = amount * 10 // 11
                budgets.add(amount)
            for match in _REMAINING_PRICE_EOK.finditer(sentence):
                if _REMAINING_BAND_DESIGNATION.match(sentence[match.end() :]) is not None:
                    continue
                amount = int(match.group(1)) * 100_000_000
                if match.group(2) is not None:
                    amount += int(match.group(2)) * 10_000
                amounts.add(amount)
    annex_under, annex_over = _remaining_annex_band_values(prepared, include_other=include_other)
    under |= annex_under
    over |= annex_over
    if len(under) == 1:
        return ("under", next(iter(under)))
    if len(over) == 1:
        return ("over", next(iter(over)))
    if len(amounts) == 1:
        return _remaining_amount_band(next(iter(amounts)))
    if len(budgets) == 1:
        return _remaining_amount_band(next(iter(budgets)))
    return None


# 공고 문서가 추정가격을 밝히지 않을 때 쓰는 공고 API 추정가격(presmptPrce)입니다.
# 사용자 결정(2026-12-14)에 따라 잔여 규칙의 금액 구간 폴백에만 씁니다.
_ESTIMATED_PRICE: contextvars.ContextVar[int | None] = contextvars.ContextVar(
    "method_reclass_estimated_price", default=None
)
# 공고 등록 정보(raw_data.sucsfbidMthdAppStd · sucsfbidMthdNm)입니다. 등록 정보는 공고문이
# 아니라 발주기관이 나라장터에 고른 분류값이므로, 첨부 원문이 기준을 지목하지 못한 공고에서
# 사용자 결정(2026-12-15)이 지정한 조건을 모두 채울 때만 시설분야 별표 키의 근거로 씁니다.
# `judge_notice_texts` 호출 안에서만 보이게 두어 다른 공고 판정으로 새지 않게 합니다.
_REGISTRATION_STANDARD: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "method_reclass_registration_standard", default=None
)
_REGISTRATION_METHOD_NAME: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "method_reclass_registration_method_name", default=None
)
# 공고 등록 정보의 낙찰하한율(raw_data.sucsfbidLwltRate)입니다. 조달청 일반용역
# 시설분야 별표를 추정 배정할 때만 읽고, 주지 않으면 종전 판정과 같습니다.
_REGISTRATION_LOWER_RATE: contextvars.ContextVar[Decimal | None] = contextvars.ContextVar(
    "method_reclass_registration_lower_rate", default=None
)


def _estimated_price_band() -> tuple[str, int] | None:
    """공고 API 추정가격이 있으면 그 금액이 속하는 구간을 줍니다."""
    price = _ESTIMATED_PRICE.get()
    if price is None or price <= 0:
        return None
    return _remaining_amount_band(price)


def _remaining_amount_band(amount: int) -> tuple[str, int]:
    """금액 하나가 속하는 구간을 ('under'|'over', 상한)으로 줍니다."""
    for threshold in _REMAINING_PRICE_THRESHOLDS:
        if amount < threshold:
            return ("under", threshold)
    return ("over", _REMAINING_PRICE_THRESHOLDS[-1])


def _remaining_row_rates(
    rule_id: str,
    band: tuple[str, int] | None,
) -> frozenset[Decimal]:
    """그 행 규칙이 밝힌 구간 하한율 집합을 줍니다.

    구간을 특정했는데 그 규칙에 그 상한의 띠가 없으면 규칙 전체 구간 값을 씁니다.
    구간이 없으면 규칙 대표값까지 포함한 전체 값을 씁니다.
    """
    from src.app.services.evaluation_rules import LOCAL_RULES

    rule = next(
        (item for item in LOCAL_RULES if getattr(item, "rule_id", "") == rule_id),
        None,
    )
    if rule is None:
        return frozenset()
    bands = getattr(rule, "price_bands", None) or ()
    if band is not None:
        kind, value = band
        bound = Decimal(value)
        if kind == "under":
            selected = [item for item in bands if getattr(item, "upper_bound", None) == bound]
        else:
            selected = []
            for item in bands:
                upper = getattr(item, "upper_bound", None)
                if upper is not None and upper < bound:
                    continue
                selected.append(item)
        if selected:
            rates: set[Decimal] = set()
            for item in selected:
                rate = getattr(item, "lwlt_rate", None)
                if rate is None:
                    rate = getattr(rule, "lwlt_rate", None)
                if rate is not None:
                    rates.add(rate)
            if rates:
                return frozenset(rates)
    return _local_rule_band_lwlt_rates(
        rule, band[1] if band is not None and band[0] == "under" else None
    )


def _remaining_declares_simple_labor_row(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
) -> bool:
    """공고문·과업지시서가 단순노무 행 적용을 직접 밝히는지 봅니다(R-C).

    제외 표기('단순노무 외')와 적용 배제 어구가 뒤따르는 문장은 지목으로 세지 않습니다.
    """
    for segment, text in prepared:
        if _document_kind(segment.file_name) not in {
            DOC_NOTICE,
            DOC_TASK_SPEC,
            DOC_RFP,
            DOC_CONTRACT,
        }:
            continue
        for sentence in _local_sentences(text):
            if _SIMPLE_LABOR_EXCLUSION.search(sentence) is not None:
                continue
            match = _REMAINING_SIMPLE_ROW_DECLARED.search(sentence)
            if match is None:
                continue
            if (
                _SIMPLE_LABOR_APPLIED_NEGATION.search(sentence[match.end() : match.end() + 80])
                is not None
            ):
                continue
            return True
    return False


def _remaining_annex_band_cited(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
) -> bool:
    """공고 문서가 별표 번호와 금액 구간을 지목했는지 봅니다(R-A).

    문장이 '3.'에서 갈려 별표 번호와 구간 표기가 서로 다른 문장에 있어도, 별표 번호 바로
    뒤에 구간 표기가 붙어 있으면 지목으로 봅니다.
    """
    for segment, text in prepared:
        if _document_kind(segment.file_name) not in _LOCAL_PRINTED_DOCS:
            continue
        for sentence in _local_sentences(text):
            if _LOCAL_ANNEX_REF.search(sentence) is None:
                continue
            if (
                _REMAINING_BAND_UNDER.search(sentence) is not None
                or _REMAINING_BAND_OVER.search(sentence) is not None
            ):
                return True
    annex_under, annex_over = _remaining_annex_band_values(prepared)
    return bool(annex_under or annex_over)


def _remaining_context_row(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
    region_name: str,
) -> str | None:
    """공고명 업무 낱말과 본문 업무 목록으로 행 하나를 고릅니다.

    단순 노무 업무만이면 단순노무 행, 기술·전문 업무 하나면 단순노무 외 행입니다.
    두 갈래가 함께 읽히거나 근거가 없으면 None 입니다. 공고명 낱말이 기관 이름과 겹쳐
    기술 업무처럼 읽히는 경우(단양군보건의료원의 '보건')가 있어, 과업 목록이 단순 노무
    뿐이고 기술 업무가 없으면 그 목록을 먼저 봅니다.
    """
    technical, simple = _local_facility_work_evidence(prepared)
    if simple and not technical:
        return "SIMPLE_LABOR"
    return _local_context_service_type(
        _local_notice_titles(prepared),
        region_name,
        technical_work=technical,
        simple_work=simple,
        allow_simple_rescue=True,
    )


def _remaining_core4_work_present(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
) -> bool:
    """잔여 규칙 대상 4개 업종 업무 낱말이 있는지 봅니다.

    공고명·첨부 제목, 첨부 파일 이름, '용역명'·'공고명'·'사업명'·'건명' 줄을 함께 봅니다.
    공고명 줄이 추출되지 않는 공고(첨부만 있는 공고)와 담당 부서 표기를 제외하기 위해서이고,
    낱말 중간이 다른 낱말과 겹치는 표기는 `_REMAINING_CORE4_GATE_WORK` 가 걸러냅니다.
    부서명(…과·…팀·…센터 등 조직명) 안의 낱말은 `_remaining_core4_word_in` 이
    업무 근거로 세지 않습니다.
    """
    for title in _local_notice_titles(prepared):
        if _remaining_core4_word_in(title):
            return True
    for segment, text in prepared:
        if _remaining_core4_word_in(segment.file_name):
            return True
        for sentence in _local_sentences(text):
            if _REMAINING_WORK_NAME_LINE.search(sentence) is None:
                continue
            if len(sentence) > _REMAINING_TITLE_LINE_MAX:
                continue
            if _remaining_core4_word_in(sentence):
                return True
    return False


def _remaining_rule_key(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
    notice_date: date | None,
) -> tuple[str | None, str | None]:
    """base 키가 비어 있는 문서에만 R-A~R-G 를 적용해 (행 키, 근거)를 냅니다.

    순서는 R-F 를 따릅니다. 대상은 4개 업종 업무 낱말이 공고명·첨부 이름·용역명 줄에 있는
    문서로 한정합니다. 서울·인천 2억원 미만 동일율 구간은 단순노무 행 지목이 있으면
    단순노무 행을, 없으면 두 행이 동치이므로 일반용역(단순노무 외) 행을 고릅니다(R-G).
    인쇄율이 어떤 행과도 맞지 않으면 별표·금액 구간 지목과 업무 목록이 한 행을 가리킬
    때만 키를 냅니다(R-A). 서울 원문처럼 구간 율이 역산값이면 인쇄율이 단순노무 행만
    가리켜도 과업 목록이 설비 운전·기술 자격 배치를 요구할 때 키를 만들지 않습니다.
    그 밖에도 키를 만들지 않습니다.
    """
    if notice_date is None:
        return None, None
    region_name = _remaining_rule_region(prepared)
    if region_name is None or region_name not in _REMAINING_RULE_REGIONS:
        return None, None
    # 4개 업종(파견·경비·위생관리·유료직업소개) 공고만 대상입니다. 버스 임차·운행처럼
    # 시·도 일반용역 기준을 인용하지만 4개 업종 업무가 아닌 공고는 건드리지 않습니다.
    if not _remaining_core4_work_present(prepared):
        return None, None
    candidates: dict[str, str] = {}
    for service_type in ("GENERAL", "SIMPLE_LABOR"):
        key = _local_edition_effective_rule_key(region_name, service_type, notice_date)
        if key is None:
            return None, None
        candidates[service_type] = key
    rate = _remaining_printed_rate(prepared)
    if rate is None:
        return None, None
    band = _remaining_band_spec(prepared)
    if band is None:
        band = _remaining_band_spec(prepared, include_other=True)
    if band is None:
        band = _estimated_price_band()
    rates = {
        service_type: _remaining_row_rates(key, band) for service_type, key in candidates.items()
    }
    matched = [service_type for service_type, values in rates.items() if rate in values]
    if "SIMPLE_LABOR" in matched and _remaining_declares_simple_labor_row(prepared):
        return candidates["SIMPLE_LABOR"], None
    fallback_without_context = (
        region_name in _ROWIMPL_EQUIVALENT_RATE_REGIONS
        and region_name not in _REMAINING_EQUIVALENT_RATE_REGIONS
        and _remaining_context_row(prepared, region_name) is None
    )
    equivalent_band = (
        band == ("under", _REMAINING_PRICE_THRESHOLDS[0])
        and rates["GENERAL"] == rates["SIMPLE_LABOR"]
        and set(matched) == {"GENERAL", "SIMPLE_LABOR"}
        and (region_name in _REMAINING_EQUIVALENT_RATE_REGIONS or fallback_without_context)
    )
    if equivalent_band:
        # 두 행의 인쇄 하한율·산식·통과점수가 같아 행을 가릴 근거가 없습니다. 단순노무
        # 선언이 없으면 일반용역(단순노무 외) 행을 쓰고 근거에 동치임을 남깁니다.
        return candidates["GENERAL"], _REMAINING_EQUIVALENT_BASIS
    # 과업 목록이 설비 운전·기술 자격 배치를 요구하면 단순노무 행과 충돌합니다. 서울·부산
    # 원문은 구간 율이 역산값이거나 청사 관리 공고에 기술 업무를 함께 적으므로, 인쇄율이
    # 단순노무 행만 가리켜도 행을 확정하지 않습니다.
    if (
        region_name in _REMAINING_TECHNICAL_GUARD_REGIONS
        and _remaining_technical_work(prepared)
        and matched == ["SIMPLE_LABOR"]
    ):
        return None, None
    if len(matched) == 1:
        return candidates[matched[0]], None
    if len(matched) == 2:
        if region_name in _REMAINING_EQUIVALENT_RATE_REGIONS:
            return None, None
        row = _remaining_context_row(prepared, region_name)
        return (candidates[row], None) if row is not None else (None, None)
    if _remaining_annex_band_cited(prepared):
        row = _remaining_context_row(prepared, region_name)
        return (candidates[row], None) if row is not None else (None, None)
    return None, None


# 2026-12-13 ROWSEL 원인 C 규칙(G1~G6·G9·G10)입니다. 조사 근거와 공고별 기대 행은
# .orca/evidence/core4_rowsel_20261213.md 3장과 같은 이름의 .tsv 에 있습니다. base 와
# 잔여 규칙이 키를 하나도 내지 못한 문서에만 적용하므로 이미 있는 키를 바꾸지 않습니다.
# 2억원 미만에서 두 행의 하한율·산식·통과점수가 같은 동치 구간은 사용자 결정(2026-12-13)에
# 따라 단순노무 선언이 없으면 일반 행 키를 붙입니다(G11). 결정문장이 없는 미확정
# 공고에는 키를 붙이지 않습니다(G12 는 범위 밖).
_ROWIMPL_EQUIVALENT_UPPER_BOUND = 200_000_000
# 조달청 일반용역 기준 시설분야용역 별표의 인쇄 하한율과 규칙 ID 입니다. 2026-05-26
# 개정 전 판은 87.995%, 이후 판은 89.995%를 인쇄하므로 인쇄율 자체가 판본을 가릅니다.
# 87.995%는 여객·소프트웨어(중소기업자간) 별표와 같은 값이어서 업무·시설 표지를 함께 봅니다.
_ROWIMPL_PPS_FACILITY_KEYS: dict[Decimal, str] = {
    Decimal("87.995"): "SERVC_QUAL_PRE_20250901_ATTACH_01",
    Decimal("89.995"): "SERVC_QUAL_POST_20260526_ATTACH_01",
}
_ROWIMPL_PPS_POST_EFFECTIVE_DATE = "2026-05-26"
# 공고 등록 정보(raw_data.sucsfbidMthdAppStd · sucsfbidMthdNm)를 근거로 시설분야 별표를
# 확정하는 경로(사용자 결정 2026-12-15)의 표기와 값입니다. 등록 정보 값은 띄어쓰기가 달라도
# 같은 뜻이므로 공백을 지운 문자열로 비교하고, 추정가격은 공고 API 값(presmptPrce)을 씁니다.
_PPS_REGISTRATION_STANDARD_NEEDLE = "조달청일반용역적격심사세부기준"
_PPS_REGISTRATION_FACILITY_NEEDLE = "시설분야"
_PPS_REGISTRATION_UNDER_FIVE_NEEDLE = "5억원미만"
_PPS_FACILITY_ESTIMATE_BOUND = 500_000_000
_PPS_FACILITY_PRE_EDITION_RATE = Decimal("87.995")
_PPS_FACILITY_POST_EDITION_RATE = Decimal("89.995")
# 등록 정보를 근거로 키를 낼 때 판정 근거에 남기는 표기입니다.
_REGISTRATION_BASIS = "공고 등록 정보"
_INFERRED_PPS_FACILITY_RULE_ID = "inferred_pps_facility_rate"
_INFERRED_PPS_FACILITY_BASIS_PREFIX = "시설분야 추정: "
_INFERRED_PPS_OTHER_STANDARD = re.compile(
    r"국토교통부[^.]{0,30}?적격심사"
    r"|우리\s*(?:사무소|청|기관|공사|공단)[^.]{0,40}?적격심사"
    r"|시설물\s*청소용역\s*적격심사"
    r"|지방자치단체[^.]{0,30}?적격심사"
    r"|지자체[^.]{0,20}?적격심사"
)
_INFERRED_DIRECT_LOWEST_PRICE_DECISION = re.compile(
    r"최저가(?:격)?(?:으로)?입찰(?:서를)?(?:제출)?한자(?:를|가)?낙찰자로(?:결정|선정)"
)
_CONDITIONAL_P1_BOILERPLATE = re.compile(
    r"적격심사기준[」』]?을적용하여낙찰자를결정할경우"
    r"|적격심사기준[」』]?에의하는경우"
    r"|적격심사제에의한낙찰자선정시"
)
# 첨부 원문이 적용 기준명을 인쇄했는지 보는 표지입니다. 판정 엔진은 기준명 패턴과 인용 어구가
# 함께 있는 문장을 인용으로 읽으므로(`_standard_matches`, `_collect_document_evidence` 의
# citations), 등록 정보 경로는 그 인용이 하나도 없고 기준 문서 이름 꼴 표지('세부기준'·
# '세부지침')도 인쇄되지 않았을 때만 씁니다. 원문이 다른 기준(중소기업자간 경쟁제품 계약
# 이행능력심사 세부기준 등)을 지목한 공고에 등록 정보만으로 조달청 시설분야 키를 붙이지 않기
# 위한 조건입니다(사용자 결정 2026-12-15).
_REGISTRATION_STANDARD_MARK = re.compile(r"세부\s*기준|세부\s*지침")
# 조달청 일반용역 기준에서 시설분야가 아닌 세부유형 표지입니다. 이 표지가 문서에 있으면
# 인쇄율만으로 시설분야 별표를 붙이지 않습니다.
_ROWIMPL_PPS_OTHER_SERVICES = re.compile(
    r"여객|버스|소프트웨어|정보통신|학술연구|폐기물|보험용역|수리·점검|임대차"
)
# 조달청 기준 제2조의 시설분야용역 정의 업무와 시설분야 표기입니다.
_ROWIMPL_FACILITY_WORK = re.compile(
    r"청소|미화|시설물경비|시설물관리|시설관리|경비|보안|건물관리|환경미화"
)
_ROWIMPL_FACILITY_MARK = re.compile(r"시설분야|시설물")
# 과업 목록의 단순 노무 업무 표기입니다. 결격사유 문장 '아동·청소년관련성폭력' 처럼
# '청소년' 에 든 '청소'를 청소 업무로 읽으면 근로자파견 공고가 시설분야 별표 근거를
# 얻습니다. '청소' 뒤에 '년'·'과'가 붙은 복합어는 업무 낱말로 세지 않습니다. 종전 판정이
# 쓰는 `_LOCAL_SIMPLE_WORK_LIST` 는 이미 키가 붙은 공고의 판정을 바꾸지 않도록 두고,
# 시설분야 근거 판정에만 이 가드를 씁니다.
_ROWIMPL_SIMPLE_WORK_LIST = re.compile(r"청소(?!년|과)|미화|검침|순찰|시설물\s*경비")
# '일반용역 중 청소·경비·시설물관리 등 단순노무용역에 적용'처럼 시설분야용역 적용
# 범위를 밝힌 문장입니다. 인쇄율이 없는 공고에서만 근거로 씁니다.
_ROWIMPL_FACILITY_SCOPE = re.compile(
    r"청소[·・,ㆍ]?경비[·・,ㆍ]?시설물관리[^0-9]{0,24}?단순노무용역에적용"
)
# 공고문·과업지시서가 별표 1 안의 단순노무 행을 직접 지목한 문장입니다.
_ROWIMPL_ANNEX_SIMPLE_ROW = re.compile(r"별표\s*1(?:[-\u2013~]\s*1)?[^0-9]{0,14}?단순노무")
# 경기도 일반용역 세부기준 지침 별표 1-1(단순노무) 배점한도표의 소계·이행실적 열입니다.
# 별표 1-6(기타 일반) 표는 소계가 72/67/…로 달라 열 전체가 일치할 때만 적용됩니다.
_ROWIMPL_GG_SCORE_TABLE_SUBTOTAL = re.compile(r"소계\s*67\s*47\s*27\s*10")
_ROWIMPL_GG_SCORE_TABLE_EXECUTION = re.compile(r"이행실적\s*37\s*27\s*12")
# 단순노무 행 적용을 직접 밝히는 표기입니다. G2 는 기준명 인용 문장과 선언 문장이
# 다른 문장·다른 문단에 떨어져도 같은 공고문 안에 있으면 선언을 근거로 씁니다.
# '단순노무 외'·'적용제외'·노무비 문맥은 선언으로 세지 않습니다.
_ROWIMPL_SIMPLE_ROW_DECLARED = re.compile(
    r"(?:본|동)용역은단순노무"
    r"|단순노무에의한(?:일반)?용역(?:으로|을|를)?(?:평가|적용|심사|의함)"
    r"|단순노무(?:일반)?용역(?:으로|을|를)?(?:평가|적용|반영|심사)"
    r"|단순노무용역적격심사"
    r"|단순노무용역(?:평가기준|세부기준)"
    r"|일반용역\(단순노무용역\)"
    r"|\(단순노무에의한(?:일반)?용역\)"
    r"|단순노무자\d+(?:명|인)"
)
# 기준 원문(예규·지침)을 첨부한 파일 이름입니다. 그 문서의 '…(단순노무용역 적용)'은
# 기준 표의 행 이름이지 공고가 고른 행이 아니므로 선언으로 세지 않습니다.
_ROWIMPL_STANDARD_DOCUMENT_NAME = re.compile(r"세부기준|세부지침|적격심사기준")
# 파일 이름에 '청렴'·'서약'이 붙어도 '공고문'이 함께 있으면 공고문 본문입니다. 문서
# 종류 표가 청렴을 먼저 읽어 공고문을 청렴서약 문서로 분류한 경우를 되돌립니다.
_ROWIMPL_NOTICE_NAME = re.compile(r"공고문|공고서|입찰공고")
# 파일 이름에 '공고' 표지가 없어 첨부로 분류된 공고 본문(용역 공고문)을 되돌립니다.
_ROWIMPL_SERVICE_NOTICE_NAME = re.compile(r"용역")
_ROWIMPL_SERVICE_ATTACHMENT_NAME = re.compile(
    r"과업지시서|시방서|특수조건|산출내역|내역서|도면|서식|확약서|서약서"
)
# 공고문이 낙찰자 결정 문장에서 밝힌 낙찰하한율·낙찰하한선 표기입니다.
_ROWIMPL_DECISION_LWLT = re.compile(r"낙찰하한[율률선]")
# 조달청 기준 인용 어구입니다. '…세부기준에 따른다'처럼 '따른' 꼴도 인용으로 읽습니다.
_ROWIMPL_PPS_CITATION_VERB = re.compile(
    r"적용|준용|의거|따라|따른|의하|의한|평가기준|기준은|심사|낙찰"
)
# 임차·구매·운행 공고와 폐기물 수집·수송·처리 공고는 시·도 일반용역 행 대상이
# 아닙니다. 종전 규칙(_local_general_row_rule_key·_remaining_rule_key)과 같은 가드이며,
# 폐기물은 공고명·파일명 기준으로 봅니다(참가자격 문구의 폐기물처리업 표기와 구분).
_ROWIMPL_RENTAL_WORK = re.compile(r"임차|렌터|버스|장비|복사기|프린터|컴퓨터|PC|물품|구매|납품")
_ROWIMPL_WASTE_WORK = re.compile(
    r"폐기물[^\n]{0,16}(?:수집|수송|운반|처리)|(?:수집|수송|운반|처리)[^\n]{0,16}폐기물"
)
# 폐기물처리용역 적격심사 세부기준을 적용 기준으로 인용한 문장입니다.
_ROWIMPL_OTHER_STANDARD = re.compile(r"폐기물\s*처리\s*용역|건설\s*폐기물")
# 시·도 별표 1 의 일반/단순노무 행 구분은 '시·도 일반용역 적격심사 세부기준'에만
# 있습니다. 매장유산조사용역·정보통신용역처럼 분야별로 따로 둔 적격심사 세부기준을
# 인용한 공고는 별표 1 의 행 구분 자체가 적용되지 않으므로, 그 인용으로 지역을
# 세우거나 일반용역 행 키를 만들지 않습니다. 지역 표기만 보고 인쇄율이 우연히 맞는
# 분야별 기준 공고에 시·도 일반용역 행 키가 붙던 오탐을 막습니다.
_ROWIMPL_GENERAL_STANDARD = "일반용역"


def _rowimpl_full_region_cited(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]], region_name: str
) -> bool:
    """시·도 이름이 전체 표기로 적격심사 문장에 있는지 봅니다.

    '서울시 일반용역 적격심사 세부기준'처럼 줄인 표기만 있는 문서는 지방공사가
    서울시 기준을 참고로 인용한 경우와 구분되지 않습니다(예: SH 전자공고). 인쇄율로
    행을 새로 확정하는 경로는 전체 이름('서울특별시') 인용을 요구합니다.
    """
    for _segment, text in prepared:
        for sentence in _local_sentences(text):
            if region_name in sentence and "적격심사" in sentence:
                return True
    return False


def _rowimpl_general_standard_cited(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]], region_name: str
) -> bool:
    """시·도 이름이 일반용역 적격심사 기준명과 붙어 있는지 봅니다.

    분야별 적격심사 세부기준(매장유산조사용역·정보통신용역·생활폐기물 수집·운반대행용역
    등)을 인용한 공고는 시·도 별표 1 의 일반/단순노무 행 구분이 적용되지 않습니다. 지역
    표기만 보고 인쇄율을 대조하면 분야별 기준의 하한율이 시·도 일반용역 행의 율과
    우연히 같을 때 근거 없는 행 키가 붙습니다.

    기준명은 '서울특별시 일반용역 적격심사 세부기준'처럼 시·도 이름 바로 뒤에
    '일반용역'이 붙어 적히고, 표·줄바꿈이 끼어 문장이 끊기는 경우가 있습니다. 그래서
    공백을 지운 압축 텍스트에서 지역 이름 다음 낱말이 '일반용역'인지만 봅니다.
    """
    needle = region_name + _ROWIMPL_GENERAL_STANDARD
    return any(needle in text.compact for _segment, text in prepared)


def _rowimpl_technical_work_present(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
) -> bool:
    """과업 목록에 설비 운전관리·기술 자격 배치가 있는지 봅니다(ANREV2 가드).

    기술 업무 공고는 인쇄율 대조가 그 띠 안에서 단순 행 하나에만 일치할 때만 단순 행을
    확정합니다. 2억원 미만처럼 두 행 율이 같은 구간에서는 종전처럼 행을 확정하지
    않습니다.
    """
    for segment, text in prepared:
        if _document_kind(segment.file_name) not in {
            DOC_NOTICE,
            DOC_TASK_SPEC,
            DOC_RFP,
            DOC_CONTRACT,
        }:
            continue
        if _LOCAL_FACILITY_OPERATION_WORK.search(text.compact) is not None:
            return True
        if _LOCAL_TECHNICAL_QUALIFICATION.search(text.compact) is not None:
            return True
    return False


def _rowimpl_is_notice_document(file_name: str) -> bool:
    """공고가 스스로 발행한 문서인지 봅니다(선언·결정 문장을 읽을 문서).

    '청렴'·'서약' 표기가 파일 이름에 있어 청렴서약 문서로 분류된 공고문도 이름에
    '공고문'이 있으면 공고 본문으로 읽습니다.
    """
    kind = _document_kind(file_name)
    if kind in {DOC_NOTICE, DOC_TASK_SPEC, DOC_RFP, DOC_CONTRACT}:
        return True
    if (
        kind == DOC_OTHER
        and _ROWIMPL_SERVICE_NOTICE_NAME.search(file_name) is not None
        and _ROWIMPL_SERVICE_ATTACHMENT_NAME.search(file_name) is None
    ):
        return True
    return kind == DOC_INTEGRITY and _ROWIMPL_NOTICE_NAME.search(file_name) is not None


def _rowimpl_decision_present(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
) -> bool:
    """공고문이 낙찰하한율을 적은 결정 문장을 갖는지 봅니다.

    결정문장이 없고 첨부 기준 원문만 있는 공고(G12)에는 행 키를 붙이지 않기 위한
    선행 조건입니다.
    """
    for segment, text in prepared:
        if not _rowimpl_is_notice_document(segment.file_name):
            continue
        if _ROWIMPL_STANDARD_DOCUMENT_NAME.search(segment.file_name) is not None:
            continue
        for sentence in _local_sentences(text):
            if _ROWIMPL_DECISION_LWLT.search(sentence) is None:
                continue
            if "적격심사" in sentence:
                return True
    return False


def _rowimpl_declares_simple_row(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
) -> bool:
    """공고문·과업지시서가 단순노무 행 적용을 직접 밝히는지 봅니다(G2).

    기준명만 인용한 문장과 선언 문장이 서로 다른 문장에 떨어져도 같은 공고 문서 안에
    있으면 선언으로 읽습니다. '단순노무 외'처럼 행을 빼는 표기와 '적용하지 않습니다'
    어구가 뒤따르는 문장은 선언으로 세지 않습니다. 기준 원문(예규 전문) 첨부의 정의·
    목록 문장은 문서 종류로 걸러 냅니다.
    """
    for segment, text in prepared:
        if not _rowimpl_is_notice_document(segment.file_name):
            continue
        if _ROWIMPL_STANDARD_DOCUMENT_NAME.search(segment.file_name) is not None:
            continue
        for sentence in _local_sentences(text):
            if _SIMPLE_LABOR_EXCLUSION.search(sentence) is not None:
                continue
            match = _ROWIMPL_SIMPLE_ROW_DECLARED.search(sentence)
            if match is None:
                continue
            tail = sentence[match.end() : match.end() + 80]
            if _SIMPLE_LABOR_APPLIED_NEGATION.search(tail) is not None:
                continue
            return True
    return False


def _rowimpl_annex_simple_cited(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
) -> bool:
    """공고 문서가 별표 1 안의 단순노무 행을 직접 지목했는지 봅니다(G3).

    '【별표1】단순노무일반용역적격심사항목…'처럼 별표 번호 바로 뒤에 단순노무 행 이름이
    붙은 문장만 읽습니다. 별표 목록을 나열한 문장과 '단순노무 외' 행 표기는 세지 않습니다.
    """
    for segment, text in prepared:
        if _document_kind(segment.file_name) not in _LOCAL_PRINTED_DOCS:
            continue
        for sentence in _local_sentences(text):
            if _SIMPLE_LABOR_EXCLUSION.search(sentence) is not None:
                continue
            if _ROWIMPL_ANNEX_SIMPLE_ROW.search(sentence) is None:
                continue
            if _ANNEX_LIST_ROW.search(sentence) is not None:
                continue
            if not any(
                hint in sentence for hint in ("적격심사", "심사", "적용", "따라", "의거", "기준")
            ):
                continue
            return True
    return False


def _rowimpl_gg_score_table_cited(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
) -> bool:
    """경기도 별표 1-1 배점한도표의 소계·이행실적 열이 문서에 그대로 있는지 봅니다(G4)."""
    for segment, text in prepared:
        if _document_kind(segment.file_name) not in _LOCAL_PRINTED_DOCS:
            continue
        compact = text.compact
        if _ROWIMPL_GG_SCORE_TABLE_SUBTOTAL.search(compact) is None:
            continue
        if _ROWIMPL_GG_SCORE_TABLE_EXECUTION.search(compact) is None:
            continue
        return True
    return False


def _rowimpl_facility_simple_work_present(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
) -> bool:
    """과업 목록이 단순 노무 업무인지 봅니다(G5).

    `_local_facility_work_evidence` 와 같은 문서 범위(공고문·과업지시서·계약 문서)를
    보되, '청소년'처럼 복합어 안에 든 '청소'는 업무 낱말로 세지 않습니다.
    """
    for segment, text in prepared:
        kind = _document_kind(segment.file_name)
        if kind in _NON_EVIDENCE_DOCS or kind == DOC_OTHER:
            continue
        if _ROWIMPL_SIMPLE_WORK_LIST.search(text.compact) is not None:
            return True
    return False


def _rowimpl_facility_service_evidence(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
) -> bool:
    """문서가 시설분야용역임을 밝히는지 봅니다(G5).

    시설분야·시설물 표기가 있으면 시설분야로 읽고, 표기가 없으면 공고명 업무 낱말이
    시설분야용역 정의 업무(청소·미화·시설물경비·시설물관리)일 때만 인정합니다. 문서에
    여객·소프트웨어·폐기물처럼 다른 세부유형 표지가 있으면 시설분야로 확정하지 않습니다.
    """
    for _segment, text in prepared:
        if _ROWIMPL_PPS_OTHER_SERVICES.search(text.compact) is not None:
            return False
        if _ROWIMPL_FACILITY_MARK.search(text.compact) is not None:
            return True
    for title in _local_notice_titles(prepared):
        if _ROWIMPL_FACILITY_WORK.search(title) is not None:
            return True
    technical, _simple = _local_facility_work_evidence(prepared)
    return _rowimpl_facility_simple_work_present(prepared) and not technical


def _rowimpl_facility_scope_declared(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
) -> bool:
    """시설분야용역 적용 범위 문장(단순노무용역 적용 대상)이 있는지 봅니다(G5).

    인쇄 하한율이 없는 공고에서만 쓰는 근거입니다. 과업안내서가 조달청 기준의 시설분야
    정의를 그대로 옮겨 적은 경우로 한정합니다.
    """
    for _segment, text in prepared:
        for sentence in _local_sentences(text):
            if _ROWIMPL_FACILITY_SCOPE.search(sentence) is not None:
                return True
    return False


def _rowimpl_pps_cited(
    compact: str,
    pattern: re.Pattern[str],
) -> bool:
    """조달청 기준 이름이 인용 어구와 함께 있는지 봅니다.

    '…세부기준에 따른다'처럼 '따른' 꼴, '…기준에 의한다'처럼 '의한' 꼴도 인용으로
    읽습니다. 기준 이름 뒤 24자 안의 어구만 봅니다.
    """
    for match in pattern.finditer(compact):
        window = compact[max(0, match.start() - 80) : match.end() + 80]
        if _ROWIMPL_PPS_CITATION_VERB.search(window) is not None:
            return True
    return False


# 조달청 일반용역 세부기준은 별표마다 통과점수가 다릅니다. 구판 87.995%는 시설분야(별표 2,
# 통과점수 85점)와 여객·소프트웨어 중소기업자간(별표 5·3의2, 통과점수 88점)가 같은 하한율을
# 인쇄해, 하한율만으로는 별표를 가를 수 없습니다. 통과점수 85점이 함께 인쇄되면 88점 행이
# 빠지고 별표 2 시설분야 행 하나만 남습니다(2026-12-14 K7).
_ROWIMPL_PPS_FACILITY_PASS_SCORE = Decimal("85")
_ROWIMPL_PPS_PASS_SCORE_HINTS = ("적격심사", "종합평점", "통과점수")


def _rowimpl_printed_pass_scores(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
) -> frozenset[Decimal]:
    """공고 문서가 적격심사 결정 문장에서 인쇄한 통과점수를 모읍니다.

    표 셀의 배점·평점 숫자를 통과점수로 오인하지 않도록 적격심사·종합평점·통과점수 표지가
    있는 문장만 읽습니다.
    """
    scores: set[Decimal] = set()
    for segment, text in prepared:
        if not _rowimpl_is_notice_document(segment.file_name):
            continue
        for sentence in _local_sentences(text):
            if not any(hint in sentence for hint in _ROWIMPL_PPS_PASS_SCORE_HINTS):
                continue
            score = _pass_score(sentence)
            if score is not None:
                scores.add(score)
    return frozenset(scores)


def _rowimpl_pps_facility_key(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
    notice_date: date,
    rate: Decimal | None,
) -> str | None:
    """조달청 일반용역 기준 인용과 시설분야 신호로 시설분야 별표를 확정합니다(G5).

    같은 문서에 (조달청 일반용역 적격심사 세부기준 인용)과 (시설분야 표기 또는 시설분야
    정의 업무)가 있을 때, 인쇄율이 판본의 시설분야 하한율과 같으면 그 판본의 시설분야
    별표를 씁니다. 89.995%는 신판 시설분야에만 있는 값이라 인쇄율만으로 판본이 정해지고,
    87.995%는 여객·소프트웨어 별표와 같은 값이므로 시설 업무 표지를 함께 요구합니다.
    인쇄율이 없는 공고는 시설분야용역 적용 범위 문장이 있을 때만 공고일로 판본을 정합니다.
    조달청 기술용역 기준을 적용한다고 밝힌 문서는 대상이 아닙니다. 기관 자체 기준이나
    시·도 기준을 적용 기준으로 지목한 문서와, 산식 값이 공고일 판과 어긋나는 기관 자체
    기준 문서도 대상이 아닙니다.
    """
    if _other_applied_standard_cited(prepared, notice_date):
        return None
    cited = False
    for _segment, text in prepared:
        compact = text.compact
        if _rowimpl_pps_cited(compact, _PPS_TECH_STANDARD):
            return None
        if _rowimpl_pps_cited(compact, _PPS_GENERAL_STANDARD):
            cited = True
    if not cited:
        return None
    if rate in _ROWIMPL_PPS_FACILITY_KEYS:
        if rate == Decimal("89.995"):
            return _ROWIMPL_PPS_FACILITY_KEYS[rate]
        if _rowimpl_facility_service_evidence(prepared):
            return _ROWIMPL_PPS_FACILITY_KEYS[rate]
        return None
    if not _rowimpl_facility_scope_declared(prepared):
        return None
    if notice_date >= date.fromisoformat(_ROWIMPL_PPS_POST_EFFECTIVE_DATE):
        return _ROWIMPL_PPS_FACILITY_KEYS[Decimal("89.995")]
    return _ROWIMPL_PPS_FACILITY_KEYS[Decimal("87.995")]


# 조달청 일반용역 기준 인용과 별표 번호 지목을 이어 별표 하나를 확정하는 경로입니다
# (2026-12-14 K7). 공고문이 기준명만 적고 별표 번호를 적지 않아도, 같은 공고의 다른
# 문서·표가 별표 번호를 하나만 지목하면 그 별표로 행을 확정합니다.
_PPS_ANNEX_DESIGNATION_NUMBER = re.compile(r"별표\s*(\d+(?:\s*[-\u2013~]\s*\d+)?)")
# 수요기관 지정형 평가 표기입니다. 이 표기가 있는 공고는 별표 9 표의 배점을 수요기관이 직접
# 채우므로, 별표 번호 지목과 인쇄 하한율만으로 띠의 규칙을 고를 수 있습니다.
_PPS_DEMAND_AGENCY_MARK = re.compile(r"수요기관\s*지정형")
_PPS_DEMAND_AGENCY_ANNEX = "9"
_PPS_DEMAND_AGENCY_RULE_IDS: tuple[str, ...] = (
    "SERVC_QUAL_POST_20260526_ATTACH_19",
    "SERVC_QUAL_POST_20260526_ATTACH_20",
)
# 현행판(제2026-260호) 시행일입니다. 이 날 이전 공고는 이 경로로 판본을 정하지 않습니다.
_PPS_POST_EFFECTIVE_DATE_VALUE = date(2026, 5, 26)
# r14 회복 판정에서 기준명과 적용 서술어가 여러 문단에 끊긴 조달청 시설분야 별표 인용을
# 확인하는 표지입니다. 적용 서술어는 '평가기준' 같은 명사 표지를 빼고 적용·준용 어형만 봅니다.
_SPLIT_CITATION_FACILITY_MARK = re.compile(r"시설분야")
_SPLIT_CITATION_APPLY_VERB = re.compile(r"적용|준용|의거|의하|의해|의함|따라|따른|따름")


def _split_citation_pps_facility_rule_key(
    verdict: ReclassVerdict,
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
    notice_date: date | None,
) -> str | None:
    """여러 문단에 끊긴 조달청 시설분야 별표 인용에 공고일 판의 별표 키를 붙입니다.

    회복 판정이고 키가 빈 적격심사 확정일 때만, 인용 문단과 같은 파일·같은 절의 뒤
    문단을 이어 읽습니다. 기준명·고시 판본·시설분야 별표 번호·시설분야 표지·적용
    서술어가 모두 확인될 때만 그 별표를 공고일 판의 시설분야 키로 옮기고, 하나라도
    빠지면 키를 비워 둡니다.
    """
    if verdict.verdict != VERDICT_QUALIFICATION or verdict.rule_key is not None:
        return None
    if notice_date is None:
        return None
    window = _r14_split_citation_text(prepared, verdict.file_name, verdict.location)
    if window is None:
        return None
    if _PPS_TECH_STANDARD.search(window) is not None:
        return None
    if _PPS_GENERAL_STANDARD_WIDE.search(window) is None:
        return None
    editions = [
        overrides for pattern, _prefix, overrides in _PPS_CITED_EDITIONS if pattern.search(window)
    ]
    if len(editions) != 1:
        return None
    facility_annex = _pps_annex_token(editions[0].get("01", "01"))
    annex_tokens = {_pps_annex_token(match.group(1)) for match in _TABLE_REF.finditer(window)}
    if facility_annex not in annex_tokens:
        return None
    if _SPLIT_CITATION_FACILITY_MARK.search(window) is None:
        return None
    if _SPLIT_CITATION_APPLY_VERB.search(window) is None:
        return None
    edition_rate = (
        _PPS_FACILITY_POST_EDITION_RATE
        if notice_date >= _PPS_POST_EFFECTIVE_DATE_VALUE
        else _PPS_FACILITY_PRE_EDITION_RATE
    )
    return _ROWIMPL_PPS_FACILITY_KEYS.get(edition_rate)


def _pps_post_rule_lwlt_rate(rule_id: str) -> Decimal | None:
    """현행판(제2026-260호) 규칙의 대표 낙찰하한율을 줍니다."""
    from src.app.services.evaluation_rules import POST_20260526_RULES

    rule = next(
        (item for item in POST_20260526_RULES if getattr(item, "rule_id", "") == rule_id), None
    )
    return None if rule is None else getattr(rule, "lwlt_rate", None)


def _pps_annex_designation_rule_key(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
    notice_date: date | None,
) -> str | None:
    """조달청 기준 인용과 별표 번호 지목을 이어 수요기관 지정형 별표 하나를 확정합니다.

    공고문이 '「조달청 일반용역(수요기관 지정형 평가) 적격심사 세부기준」을 적용'처럼 기준명만
    적고 별표 번호를 적지 않으며, 과업지시서가 '적격심사 기준(조달청 일반용역 적격심사 세부기준
    별표9)'처럼 별표를 지목하는 공고를 같은 공고 안에서 잇습니다. 수요기관 지정형 표기가 문서에
    있고, 적격심사 문맥에서 지목된 별표가 9 하나일 때만 봅니다. 띠는 공고가 인쇄한 낙찰하한율이
    그 별표의 구간 값과 일치하는 쪽으로 정하고, 어느 쪽도 맞지 않으면 키를 만들지 않습니다.
    공고일이 현행판 시행일 이전이면 판본을 정할 근거가 없으므로 이 경로를 쓰지 않습니다.
    """
    if notice_date is None or notice_date < _PPS_POST_EFFECTIVE_DATE_VALUE:
        return None
    marked = False
    cited = False
    tokens: set[str] = set()
    for _segment, text in prepared:
        compact = text.compact
        if _PPS_DEMAND_AGENCY_MARK.search(compact) is not None:
            marked = True
        for match in _PPS_GENERAL_STANDARD_WIDE.finditer(compact):
            after = compact[match.end() : match.end() + _PPS_WIDE_CITATION_WINDOW]
            if _PPS_WIDE_CITATION_VERB.search(after) is not None:
                cited = True
                break
        for sentence in _local_sentences(text):
            if "별표" not in sentence:
                continue
            if not any(
                hint in sentence for hint in ("적격심사", "세부기준", "수요기관지정형", "지정형")
            ):
                continue
            sentence_tokens: set[str] = set()
            for match in _PPS_ANNEX_DESIGNATION_NUMBER.finditer(sentence):
                # 신인도·경영상태 같은 평가 항목의 평가방법으로 붙은 별표 지목은 적용 별표가
                # 아닙니다(예: '신인도 평가는 조달청 일반용역 적격심사 세부기준 [별표11]').
                if _pps_boilerplate_citation(sentence, match.start(), match.end()):
                    continue
                sentence_tokens.add(_pps_annex_token(match.group(1)))
            if len(sentence_tokens) == 1:
                tokens.update(sentence_tokens)
    if not (marked and cited) or tokens != {_PPS_DEMAND_AGENCY_ANNEX}:
        return None
    rate = _remaining_printed_rate(prepared)
    if rate is None:
        return None
    matched = [
        rule_id
        for rule_id in _PPS_DEMAND_AGENCY_RULE_IDS
        if _pps_post_rule_lwlt_rate(rule_id) == rate
    ]
    return matched[0] if len(matched) == 1 else None


# 기관 자체 기준의 자기 지칭입니다. 기관명이 문서에 적혀 있지 않아도 발주기관이 자기 기준을
# 가리키는 문장을 찾을 때 씁니다.
_INSTITUTION_SELF_REFERENCE_MARKS = (
    "우리공사",
    "우리원",
    "우리공단",
    "우리기관",
    "우리회사",
    "우리조합",
    "우리센터",
)
# 기관 기준명의 꼬리입니다. 기준명 자체에 들어간 '심사'를 적용 어구로 세지 않기 위해 씁니다.
_INSTITUTION_STANDARD_SUFFIX = "적격심사세부기준"
_INSTITUTION_ANNEX_NUMBER = re.compile(r"별표\s*(\d+(?:의\s*\d+)?(?:[-\u2013~]\s*\d+)?)")


# 기관 기준명을 인용한 문장에서 기관명·자기 지칭이 붙어 있다고 보는 거리입니다. 문서 다른
# 곳에 기관 이름만 적힌 공고(시·도 기준을 인용하면서 참고 문헌으로 다른 기관 고시를 적은
# 문서)를 그 기관의 기준 인용으로 오인하지 않기 위해 씁니다.
_INSTITUTION_CITATION_WINDOW = 40


def _institution_registry_rules() -> tuple[object, ...]:
    """기관 자체 기준 규칙 전량(자격기준 벌 + 4개 업종 인용 벌)입니다."""
    from src.app.services.evaluation_rules_institution import (
        CORE4_CITATION_INSTITUTION_RULES,
        INSTITUTION_RULES,
    )

    return (*INSTITUTION_RULES, *CORE4_CITATION_INSTITUTION_RULES)


def _institution_rule_applies(rule: object, notice_date: date) -> bool:
    """공고일이 규칙의 시행일 이상·폐지일 미만인지 봅니다."""
    effective = getattr(rule, "effective_date", "") or ""
    if effective and date.fromisoformat(effective) > notice_date:
        return False
    superseded = getattr(rule, "superseded_date", None)
    return not superseded or date.fromisoformat(superseded) > notice_date


def _institution_standard_key(rule: object) -> str | None:
    """규칙 표 이름에서 기관명과 세부유형 괄호를 덜어 기준명만 남깁니다."""
    name = getattr(rule, "table_name", "") or ""
    institution = getattr(rule, "institution_name", "") or ""
    if institution and name.startswith(institution):
        name = name[len(institution) :]
    compact = re.sub(r"\s+", "", name.split("(", 1)[0])
    return compact if "적격심사" in compact else None


def _institution_annex_token(value: str) -> str:
    """별표 표기에서 공백만 지웁니다('5의1' 은 그대로 둡니다)."""
    return re.sub(r"\s+", "", value)


def _institution_rule_annex_token(rule: object) -> str | None:
    """규칙 구간 표기가 가리키는 별표 번호를 공고문 표기 형태로 줍니다."""
    for band in getattr(rule, "price_bands", None) or ():
        match = _INSTITUTION_ANNEX_NUMBER.search(getattr(band, "label", "") or "")
        if match is not None:
            return _institution_annex_token(match.group(1))
    return None


def _institution_annex_rate_rule_key(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
    notice_date: date | None,
) -> str | None:
    """기관 자체 기준명·별표 지목과 인쇄 하한율로 기관 규칙 하나를 확정합니다.

    공고문이 '① 우리공사 일반용역 적격심사 세부기준(입찰공고일 현재용) 제4조 제1항 제2호의
    [별표 2]추정가격 5억원 미만에 의하여 평가합니다'처럼 자기 기준의 별표를 직접 지목하면,
    기준명·별표·자기 지칭이 같은 문단에 있는지만으로 그 기관의 규칙을 고를 수 있습니다.
    다만 별표 번호는 기관마다 다른 세부유형을 가리키므로, 그 기관이 이 공고의 발주기관
    ('한국농어촌공사 평택지사 공고 제2026-23호')이어야 하고, 인쇄 낙찰하한율이 그 규칙의
    구간 값과 같아야 합니다. 다른 기관 고시를 참고 문헌으로만 적은 문서나, 같은 기준명·별표
    번호를 쓰는 다른 기관 규칙이 후보에 남는 문서는 키를 만들지 않습니다.
    """
    if notice_date is None:
        return None
    rate = _remaining_printed_rate(prepared)
    if rate is None:
        return None
    document = "".join(text.compact for _segment, text in prepared)
    sentences = [sentence for _segment, text in prepared for sentence in _local_sentences(text)]
    candidates: list[str] = []
    for rule in _institution_registry_rules():
        institution = getattr(rule, "institution_name", "") or ""
        if not institution or not _institution_rule_applies(rule, notice_date):
            continue
        names = tuple(
            _institution_annex_token(name)
            for name in (institution, *(getattr(rule, "institution_aliases", None) or ()))
            if name
        )
        # 그 기관이 이 공고의 발주기관이어야 합니다. 발주기관 표지('한국농어촌공사 평택지사
        # 공고 제2026-23호')가 확인되어야 하며, 다른 기관 고시를 참고 문헌으로만 적은
        # 문서(시·도 기준을 인용한 지방자치단체·공사 공고)는 세지 않습니다.
        if not any(
            re.search(re.escape(name) + r"[^\n]{0,20}?공고", document) is not None for name in names
        ):
            continue
        standard = _institution_standard_key(rule)
        annex = _institution_rule_annex_token(rule)
        if standard is None or annex is None:
            continue
        cited = False
        for sentence in sentences:
            if _INSTITUTION_STANDARD_SUFFIX not in sentence:
                continue
            position = sentence.find(standard)
            if position < 0:
                continue
            window = sentence[
                max(0, position - _INSTITUTION_CITATION_WINDOW) : position
                + len(standard)
                + _INSTITUTION_CITATION_WINDOW
            ]
            # 기준명 바로 옆에 발주기관의 자기 지칭이 붙어 있어야 합니다. 기관명이 문서 다른
            # 곳에만 적힌 경우(시·도 기준을 인용하면서 다른 기관 고시를 참고 문헌으로 적은
            # 문서)는 그 기관의 기준 인용이 아니므로 세지 않습니다.
            if not any(mark in window for mark in _INSTITUTION_SELF_REFERENCE_MARKS):
                continue
            published = {
                _institution_annex_token(match.group(1))
                for match in _INSTITUTION_ANNEX_NUMBER.finditer(sentence)
            }
            if annex not in published:
                continue
            cited = True
            break
        if not cited or rate not in _local_rule_band_lwlt_rates(rule, None):
            continue
        rule_id = getattr(rule, "rule_id", "")
        if rule_id and rule_id not in candidates:
            candidates.append(rule_id)
    return candidates[0] if len(candidates) == 1 else None


# 공고 첨부가 기관명 없이 기준명만 인쇄한 발췌본일 때 쓰는 표지입니다. 공고문이 붙임
# "적격심사 세부기준"처럼 기관명을 붙이지 않고 기준명만 인용하면, 기관명 결합
# (_institution_annex_rate_rule_key)으로는 기관을 가릴 수 없습니다. 이 경로는
# bare_citation=True 로 선언한 기관 규칙(bare_citation 기본값 False)만 보고, 발췌본이
# 인쇄한 배점한도·기준비율·평점계수·평탄 구간·통과점수·낙찰하한율이 그 규칙 구간 값과
# 모두 같아 후보가 하나로 남을 때만 키를 냅니다.
# 기관명이 기준명 앞에 붙은 인용("한국환경공단 일반용역 적격심사 세부기준",
# "서울특별시 일반용역 적격심사 세부기준", 기관 「일반용역 적격심사 세부기준」)은
# 앞 글자가 한글이므로 아래 lookbehind 에서 걸러집니다.
_BARE_CITATION_STANDARD = re.compile(r"(?<![가-힣])적격심사\s*세부\s*기준")
_BARE_CITATION_PRICE_SCORE = re.compile(r"입찰가격\s*(\d{1,3})")
_BARE_CITATION_TOTAL = re.compile(r"합\s*계\s*100")
# "평점(점) = 배점한도 - 5 x (91/100 - 입찰가격/예정가격) x 100" 의 평점계수와 기준비율입니다.
_BARE_CITATION_FORMULA = re.compile(
    r"배점한도[^0-9]{0,8}(\d{1,3})\s*[x×]\s*\(\s*(\d{1,3})\s*/\s*100\s*-"  # noqa: RUF001 - 원문 곱셈표기
    r"\s*입찰가격\s*/\s*예정가격\s*\)"
)
# "예정가격의 94% 이상인 경우에는 입찰가격이 예정가격의 94%인 경우의 점수로 평가" 평탄 조항입니다.
_BARE_CITATION_FLAT = re.compile(r"(\d{2,3})\s*%\s*이상인\s*경우에는")
_BARE_CITATION_PASS = re.compile(r"(?:종합평점|적격통과점수|통과점수)[이가은는]?\s*(\d{2,3})\s*점")


def _bare_citation_single(
    pattern: re.Pattern[str],
    document: str,
) -> Decimal | None:
    """문서가 인쇄한 값이 하나뿐이면 그 값을 돌려줍니다."""
    values = {Decimal(match.group(1)) for match in pattern.finditer(document)}
    if len(values) != 1:
        return None
    return next(iter(values))


def _bare_citation_band_matches(
    rule: object,
    *,
    lwlt_rate: Decimal,
    price_score: Decimal,
    multiplier: Decimal,
    base_rate: Decimal,
    pass_score: Decimal,
    flat_ratio: Decimal | None,
) -> bool:
    """규칙 구간 하나가 발췌본 인쇄값과 모두 같은지 봅니다."""
    thresholds = {
        getattr(band, "upper_bound", None): getattr(band, "pass_threshold", None)
        for band in (getattr(rule, "threshold_bands", None) or ())
    }
    for band in getattr(rule, "price_bands", None) or ():
        if getattr(band, "lwlt_rate", None) != lwlt_rate:
            continue
        if getattr(band, "max_price_score", None) != price_score:
            continue
        if getattr(band, "multiplier", None) != multiplier:
            continue
        if getattr(band, "base_rate", None) != base_rate:
            continue
        if flat_ratio is not None and getattr(band, "flat_ratio", None) != flat_ratio:
            continue
        if thresholds.get(getattr(band, "upper_bound", None)) != pass_score:
            continue
        return True
    return False


# 발췌본 폴백은 인쇄값 지문만 보므로, 값이 같은 다른 기관 공고에도 같은 키가 붙을 수
# 있습니다. 그래서 문서가 그 기관을 발주기관·수요기관으로 표기했거나("공고기관 한국공항공사
# 김해공항"), 기관명을 붙여 공고했을 때("한국공항공사 김해공항 공고 제2026-47호")만 후보로
# 셉니다. 기관 표기를 찾지 못한 문서는 키를 주지 않습니다(보수적). 하위 조직 표기는 규칙의
# institution_aliases(한국공항공사 김해공항 등)를 그대로 씁니다.
_BARE_CITATION_INSTITUTION_LABELS = (
    "공고기관명",
    "발주기관명",
    "수요기관명",
    "계약기관명",
    "입찰공고기관",
    "공고기관",
    "발주기관",
    "수요기관",
    "계약기관",
)
# 표지 낱말과 기관명 사이에 낄 수 있는 글자 수(쌍점·가운뎃점 등)와, 기관명과 '공고' 사이
# 거리입니다. 발주기관 표지 게이트(_institution_annex_rate_rule_key)와 같은 시야를 씁니다.
_BARE_CITATION_LABEL_GAP = 6
_BARE_CITATION_NOTICE_GAP = 20


def _bare_citation_institution_names(rule: object) -> tuple[str, ...]:
    """규칙 기관명과 하위 조직 별칭을 공고문 표기(공백 제거)로 줍니다."""
    institution = getattr(rule, "institution_name", "") or ""
    names = (institution, *(getattr(rule, "institution_aliases", None) or ()))
    return tuple(token for token in (_institution_annex_token(name) for name in names) if token)


def _bare_citation_institution_bound(document: str, rule: object) -> bool:
    """문서가 그 규칙의 기관을 발주기관·수요기관으로 표기했는지 봅니다.

    표지 낱말 바로 뒤의 기관명('공고기관 한국공항공사 김해공항')과 기관명 뒤 '공고'
    ('한국공항공사 김해공항 공고 제2026-47호')만 인정합니다. 기관명이 참고 문헌으로만
    적힌 문서나 기관 표기가 없는 발췌본은 세지 않습니다.
    """
    for name in _bare_citation_institution_names(rule):
        escaped = re.escape(name)
        if re.search(escaped + rf"[^\n]{{0,{_BARE_CITATION_NOTICE_GAP}}}?공고", document):
            return True
        if any(
            re.search(label + rf"[^가-힣]{{0,{_BARE_CITATION_LABEL_GAP}}}" + escaped, document)
            for label in _BARE_CITATION_INSTITUTION_LABELS
        ):
            return True
    return False


def _institution_bare_citation_rule_key(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
    notice_date: date | None,
) -> str | None:
    """기관명 없는 발췌본 첨부와 인쇄값으로 기관 판본 구간 하나를 확정합니다.

    공고 첨부가 기관명·판본 번호를 인쇄하지 않은 발췌본(한국공항공사 공고
    R26BK01392260_000 의 '적격심사 세부기준' 표)이면, 값만으로 기관을 가릴 근거가
    기준명 인용뿐입니다. 이 함수는 (1) 문서가 기관명을 붙이지 않은 기준명을 인용하고,
    (2) 발췌본이 배점한도 표(입찰가격 배점·합계 100)와 가격 산식(평점계수·기준비율)을
    인쇄하며, (3) 공고문이 인쇄한 낙찰하한율·통과점수가 (2)의 규칙 구간 값과 모두 같아
    후보가 하나로 남을 때만 그 규칙 키를 냅니다. 인쇄값 지문은 기관을 가리지 못하므로,
    (4) 문서가 그 기관을 발주기관·수요기관으로 표기한 규칙만 후보로 셉니다
    (`_bare_citation_institution_bound`). bare_citation=True 로 선언한 규칙만 보므로
    다른 기관·시·도 규칙의 판정은 바뀌지 않습니다.
    """
    if notice_date is None:
        return None
    document = "".join(text.compact for _segment, text in prepared)
    if _BARE_CITATION_STANDARD.search(document) is None:
        return None
    if _BARE_CITATION_TOTAL.search(document) is None:
        return None
    lwlt_rate = _remaining_printed_rate(prepared)
    if lwlt_rate is None:
        return None
    price_score = _bare_citation_single(_BARE_CITATION_PRICE_SCORE, document)
    formula = _BARE_CITATION_FORMULA.search(document)
    pass_score = _bare_citation_single(_BARE_CITATION_PASS, document)
    if price_score is None or formula is None or pass_score is None:
        return None
    multiplier = Decimal(formula.group(1))
    base_rate = Decimal(formula.group(2)) / Decimal("100")
    flat_rate = _bare_citation_single(_BARE_CITATION_FLAT, document)
    flat_ratio = flat_rate / Decimal("100") if flat_rate is not None else None
    candidates: list[str] = []
    for rule in _institution_registry_rules():
        if not getattr(rule, "bare_citation", False):
            continue
        if not _institution_rule_applies(rule, notice_date):
            continue
        # 값 지문이 같아도 다른 기관 공고일 수 있으므로, 문서가 그 기관을 발주기관·수요기관으로
        # 표기한 경우에만 후보로 셉니다.
        if not _bare_citation_institution_bound(document, rule):
            continue
        if not _bare_citation_band_matches(
            rule,
            lwlt_rate=lwlt_rate,
            price_score=price_score,
            multiplier=multiplier,
            base_rate=base_rate,
            pass_score=pass_score,
            flat_ratio=flat_ratio,
        ):
            continue
        rule_id = getattr(rule, "rule_id", "")
        if rule_id and rule_id not in candidates:
            candidates.append(rule_id)
    return candidates[0] if len(candidates) == 1 else None


def _rowimpl_local_facility_key(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
    region_name: str | None,
    notice_date: date,
    rate: Decimal | None,
) -> str | None:
    """시·도 기준명 변형(적격심사기준)과 시설분야 별표 지목으로 별표를 확정합니다(G10).

    '충청남도 일반용역 적격심사기준'처럼 '세부기준' 대신 '적격심사기준'으로 적은 이름은
    기준 인용으로 읽지 못합니다. 같은 문장이 시설분야용역과 별표를 함께 지목하고 그
    시·도에 공고일 판본의 시설분야 규칙이 있으며 인쇄율이 그 규칙과 맞을 때만 씁니다.
    """
    if region_name is None:
        return None
    key = _local_edition_effective_rule_key(region_name, "FACILITY", notice_date)
    if key is None:
        return None
    cited = False
    for _segment, text in prepared:
        for sentence in _local_sentences(text):
            if "적격심사기준" not in sentence:
                continue
            if _ROWIMPL_FACILITY_MARK.search(sentence) is None:
                continue
            if "별표" not in sentence:
                continue
            cited = True
            break
        if cited:
            break
    if not cited:
        return None
    if rate is not None and rate not in _remaining_row_rates(key, None):
        return None
    return key


# '추정가격' 라벨과 금액이 표의 서로 다른 칸으로 추출되면 두 문단이 되어
# `_remaining_band_spec` 이 금액을 읽지 못합니다. 두 행 동치 판정에만 쓰는 좁은 폴백입니다.
_EQUIVALENT_BAND_PRICE_LABEL = "추정가격"
_EQUIVALENT_BAND_CELL_AMOUNT = re.compile(r"(\d{1,3}(?:,\d{3}){1,4})\s*원?")


def _equivalent_band_cell_amount(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
) -> tuple[str, int] | None:
    """'추정가격' 라벨 문단 바로 뒤 금액 문단으로 추정가격 구간을 줍니다.

    표가 칸 단위로 추출된 공고문은 '추정가격'과 금액이 서로 다른 문단이 됩니다. 라벨
    문단 바로 뒤 문단이 금액 하나뿐일 때만 그 금액을 추정가격으로 읽고, 후보가 둘 이상
    이거나 금액이 아닌 표기가 오면 구간을 정하지 않습니다.
    """
    bands: set[tuple[str, int]] = set()
    for index, (_segment, text) in enumerate(prepared):
        if text.compact != _EQUIVALENT_BAND_PRICE_LABEL:
            continue
        if index + 1 >= len(prepared):
            continue
        match = _EQUIVALENT_BAND_CELL_AMOUNT.fullmatch(prepared[index + 1][1].compact)
        if match is None:
            continue
        bands.add(_remaining_amount_band(int(match.group(1).replace(",", ""))))
    if len(bands) != 1:
        return None
    return next(iter(bands))


def _equivalent_band_rule_key(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
    notice_date: date | None,
) -> str | None:
    """2억원 미만 동치 구간의 일반 행 키를 사용자 결정으로 줍니다(G11).

    결정(2026-12-13): 서울 2024-08-12 판과 인천 484/488 판은 추정가격 2억원 미만에서
    일반 행과 단순노무 행의 입찰가격 산식(90 - 20 x |88 - 투찰률|), 통과점수 95점, 인쇄
    하한율 87.745%가 같아 두 행이 동치입니다. 공고 문서가 단순노무 행 적용을 직접 밝히지
    않았으면 일반용역(단순노무 외) 행 키를 붙이고 판정 근거로 '두 행 동치'를 남길 수 있게
    그 키를 돌려줍니다. 단순노무 선언이 있으면 키를 내지 않아 SIMPLE_LABOR 판정을 그대로
    둡니다. 추정가격이 2억원 이상이거나 금액을 원문으로 확정할 수 없으면 키를 붙이지
    않습니다. 대상 시·도는 `_ROWIMPL_EQUIVALENT_RATE_REGIONS` 입니다.
    """
    if notice_date is None:
        return None
    region_name = _remaining_rule_region(prepared)
    if region_name not in _ROWIMPL_EQUIVALENT_RATE_REGIONS:
        return None
    # 줄인 시·도 표기만 있는 문서와 분야별 적격심사 세부기준(폐기물처리용역 등)을 인용한
    # 문서는 시·도 별표 1 의 일반/단순노무 행 구분이 적용되지 않습니다.
    if not _rowimpl_full_region_cited(prepared, region_name):
        return None
    if not _rowimpl_general_standard_cited(prepared, region_name):
        return None
    for _segment, text in prepared:
        if any(
            _ROWIMPL_OTHER_STANDARD.search(sentence) is not None
            and "적격심사" in sentence
            and ("세부기준" in sentence or "세부지침" in sentence)
            for sentence in _local_sentences(text)
        ):
            return None
    if _equivalent_band_other_annex_cited(prepared, region_name):
        return None
    # 공고문이 낙찰하한율을 적은 결정 문장이 있어야 두 행 동치를 적용할 근거가 됩니다.
    if not _rowimpl_decision_present(prepared):
        return None
    if _rowimpl_declares_simple_row(prepared):
        return None
    if _remaining_declares_simple_labor_row(prepared):
        return None
    general_key = _local_edition_effective_rule_key(region_name, "GENERAL", notice_date)
    simple_key = _local_edition_effective_rule_key(region_name, "SIMPLE_LABOR", notice_date)
    if general_key is None or simple_key is None:
        return None
    band = _remaining_band_spec(prepared)
    if band is None:
        band = _equivalent_band_cell_amount(prepared)
    if band != ("under", _ROWIMPL_EQUIVALENT_UPPER_BOUND):
        return None
    general_rates = _remaining_row_rates(general_key, band)
    if not general_rates or general_rates != _remaining_row_rates(simple_key, band):
        return None
    rate = _remaining_printed_rate(prepared)
    if rate is None:
        # 하한율 숫자가 없는 공고문은 두 행의 하한율이 하나로 같을 때만 키를 줍니다.
        if len(general_rates) != 1 or _equivalent_band_other_rate(
            prepared, region_name, general_key, general_rates
        ):
            return None
    elif rate not in general_rates:
        return None
    return general_key


def _equivalent_band_other_annex_cited(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]], region_name: str
) -> bool:
    """확대 지역 공고가 일반·단순노무가 아닌 별표(폐기물처리 등)를 지목했는지 봅니다."""
    from src.app.services.evaluation_rules import LOCAL_RULES

    if region_name not in _method_reclass_plugin.EQUIVALENT_ROW_EXTENDED_REGIONS:
        return False
    other_annexes = {
        "_".join(str(int(part)) for part in match.group(1).split("_"))
        for rule in LOCAL_RULES
        if rule.region_name == region_name
        and rule.service_type not in ("GENERAL", "SIMPLE_LABOR")
        and (match := _ANNEX_IN_RULE_ID.search(rule.rule_id)) is not None
    }
    return any(
        match.group(1).replace("-", "_").replace("\u2013", "_") in other_annexes
        for _segment, text in prepared
        for match in _method_reclass_plugin.EQUIVALENT_ROW_CITED_ANNEX.finditer(text.compact)
    )


def _equivalent_band_other_rate(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
    region_name: str,
    general_key: str,
    band_rates: Collection[Decimal],
) -> bool:
    """이 공고의 구간 하한율과 다른 낙찰하한율이 적혀 있는지 봅니다.

    확대 지역의 공고가 시·도 기준 전문을 첨부하면 별표에 다른 금액 구간의 하한율이 함께
    인쇄됩니다. 기준 첨부에 한해 그 시·도 일반행의 구간 하한율은 다른 하한율로 세지
    않습니다.
    """
    if region_name not in _method_reclass_plugin.EQUIVALENT_ROW_EXTENDED_REGIONS:
        return _other_lower_rate_stated(prepared, band_rates)
    standard: list[tuple[TextSegment, _NormalizedText]] = []
    others: list[tuple[TextSegment, _NormalizedText]] = []
    for segment, text in prepared:
        name = re.sub(r"\s+", "", segment.file_name)
        target = standard if _ROWIMPL_STANDARD_DOCUMENT_NAME.search(name) else others
        target.append((segment, text))
    registered_rates = _remaining_row_rates(general_key, ("over", 0))
    return _other_lower_rate_stated(others, band_rates) or _other_lower_rate_stated(
        standard, registered_rates | frozenset(band_rates)
    )


def _other_lower_rate_stated(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
    allowed: Collection[Decimal],
) -> bool:
    """원문이나 등록 정보에 allowed 밖의 낙찰하한율이 적혀 있는지 봅니다."""
    from src.app.services.judge.plugins.method_reclass import PRINTED_LOWER_RATE_TOKEN

    registered = _REGISTRATION_LOWER_RATE.get()
    if registered is not None and registered not in allowed:
        return True
    return any(
        Decimal(match.group(1)) not in allowed
        for _segment, text in prepared
        for match in PRINTED_LOWER_RATE_TOKEN.finditer(text.compact)
    )


def _pps_formula_conflicts(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
    notice_date: date | None,
    annex: str,
) -> bool:
    """원문의 기준비율·상한 비율이 공고일 판 등록 규칙과 어긋나는지 봅니다.

    공고일 판을 정할 수 없거나 원문에서 산식을 읽지 못하면 어긋남으로 보지 않습니다.
    """
    from src.app.services.evaluation_flat_zones import pps_flat_zone_entries
    from src.app.services.evaluation_rules import rule_for_key
    from src.app.services.judge.plugins.method_reclass import (
        PPS_FORMULA_EDITIONS,
        PRINTED_BASE_RATIO,
        PRINTED_CAP_RATIO,
    )

    if notice_date is None:
        return False
    prefixes = [
        prefix
        for effective, prefix in PPS_FORMULA_EDITIONS
        if date.fromisoformat(effective) <= notice_date
    ]
    if not prefixes:
        return False
    rule_id = f"{prefixes[-1]}_ATTACH_{annex}"
    rule = rule_for_key(rule_id)
    if rule is None:
        return False
    registered = (
        (PRINTED_BASE_RATIO, {rule.base_rate} - {None}),
        (
            PRINTED_CAP_RATIO,
            {zone.flat_ratio for key, _axis, zone in pps_flat_zone_entries() if key == rule_id},
        ),
    )
    return any(
        Decimal(match.group(1)) / 100 not in values
        for pattern, values in registered
        if values
        for _segment, text in prepared
        for match in pattern.finditer(text.compact)
    )


def _other_applied_standard_cited(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
    notice_date: date | None,
    annex: str = "01",
) -> bool:
    """조달청 키를 막을 다른 기준의 적용인지 봅니다.

    시·도 기준 적용은 그대로 막습니다. 기관 자체 기준과 조달청을 기초로 만든 기준은
    산식 값이 공고일 판의 조달청 규칙과 어긋날 때만 막습니다.
    """
    from src.app.services.judge.plugins.method_reclass import (
        PPS_BLOCK_DERIVED_STANDARD,
        PPS_BLOCK_OWN_STANDARD,
        PPS_BLOCK_REGION_STANDARD_GAP,
    )

    region_standard = re.compile(
        f"(?:{_LOCAL_REGION_PATTERN.pattern}){PPS_BLOCK_REGION_STANDARD_GAP}"
    )
    own_standard = False
    for segment, text in prepared:
        if PPS_BLOCK_DERIVED_STANDARD.search(text.compact) is not None:
            own_standard = True
        if not _rowimpl_is_notice_document(segment.file_name):
            continue
        if PPS_BLOCK_OWN_STANDARD.search(text.compact) is not None:
            own_standard = True
        if any(
            region_standard.search(sentence) is not None
            and ("세부기준" in sentence or "세부지침" in sentence)
            and _has_local_citation_verb(sentence)
            for sentence in _local_sentences(text)
        ):
            return True
    return own_standard and _pps_formula_conflicts(prepared, notice_date, annex)


def _daejeon_equivalent_other_subtype_cited(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
) -> bool:
    """문서가 대전 두 행 동치 구간이 아닌 다른 세부유형 기준을 지목했는지 봅니다.

    '소프트웨어용역 적격심사', '정보통신용역 적격심사' 처럼 별표 6 의 일반/단순노무 두 행
    밖의 세부유형을 지목한 문장이 있으면 참입니다. 업무 낱말이 4개 업종에 걸려도 인용문이
    밝힌 세부유형이 우선하므로 두 행 동치 경로는 이 함수가 거짓일 때만 씁니다.
    """
    for _segment, text in prepared:
        if any(
            _LOCAL_OTHER_SUBTYPE_STANDARD.search(sentence) is not None
            for sentence in _local_sentences(text)
        ):
            return True
    return False


def _daejeon_equivalent_rule_key(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
    notice_date: date | None,
) -> str | None:
    """대전광역시 판본 2억원 미만 두 행 동치 구간의 일반 행 키를 줍니다.

    사용자 결정(2026-12-15)에 따라 12-13 서울·인천 두 행 동치 결정을 대전 기준까지
    넓힙니다. 대전광역시 일반용역 적격심사 세부기준(공고 제2025-9528호) 별표 6 의
    청소·시설물경비·시설물관리 행과 소프트웨어·폐기물처리·기타 일반 행은 2억원 미만에서
    입찰가격 산식(90 - 20 x |88 - 투찰률|)·통과점수 95점·낙찰하한율 87.745% 가 같습니다.
    그래서 원문이 별표·금액 구간·낙찰하한율을 하나도 인쇄하지 않아 행을 가릴 근거가 없고,
    추정가격이 2억원 미만이며, 단순노무 행 적용 선언이 없고, 두 행의 등록 하한율이 같을
    때만 일반용역(단순노무 외) 행 키를 냅니다.

    인쇄 하한율이 있는 공고는 이 경로를 쓰지 않습니다. 인쇄값이 한 행만 가리키면 종전 행
    선택 규칙이 그 행을 정하고, 두 행에 함께 맞으면 서울·인천 동치 경로가 판단합니다.
    """
    if notice_date is None:
        return None
    if _remaining_rule_region(prepared) != _DAEJEON_REGION_NAME:
        return None
    if not _rowimpl_full_region_cited(prepared, _DAEJEON_REGION_NAME):
        return None
    if not _rowimpl_general_standard_cited(prepared, _DAEJEON_REGION_NAME):
        return None
    # 폐기물처리용역·건설폐기물 적격심사 세부기준을 함께 인용한 공고는 시·도 일반용역
    # 별표의 두 행 구분이 적용되지 않습니다.
    for _segment, text in prepared:
        if any(
            _ROWIMPL_OTHER_STANDARD.search(sentence) is not None
            and "적격심사" in sentence
            and ("세부기준" in sentence or "세부지침" in sentence)
            for sentence in _local_sentences(text)
        ):
            return None
    # 인쇄 하한율이 있는 공고는 종전 경로가 판단합니다.
    if _remaining_printed_rate(prepared) is not None:
        return None
    # 원문이 다른 세부유형 기준(소프트웨어용역·정보통신용역 등)을 지목하면 별표 6 의
    # 일반/단순노무 두 행 구분을 적용할 근거가 없습니다. 업무 낱말만으로 다른 세부유형을
    # 뒤집지 않도록 이 경로를 쓰지 않습니다(R26BK01809733 오탕).
    if _daejeon_equivalent_other_subtype_cited(prepared):
        return None
    # 4개 업종(파견·경비·위생관리·유료직업소개) 공고만 대상입니다.
    if not _remaining_core4_work_present(prepared):
        return None
    if _rowimpl_declares_simple_row(prepared):
        return None
    if _remaining_declares_simple_labor_row(prepared):
        return None
    band = _remaining_band_spec(prepared)
    if band is None:
        band = _estimated_price_band()
    if band != ("under", _DAEJEON_EQUIVALENT_UPPER_BOUND):
        return None
    general_key = _local_edition_effective_rule_key(_DAEJEON_REGION_NAME, "GENERAL", notice_date)
    simple_key = _local_edition_effective_rule_key(
        _DAEJEON_REGION_NAME, "SIMPLE_LABOR", notice_date
    )
    if general_key is None or simple_key is None:
        return None
    general_rates = _remaining_row_rates(general_key, band)
    if not general_rates or general_rates != _remaining_row_rates(simple_key, band):
        return None
    return general_key


def _rowimpl_rule_key(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
    notice_date: date | None,
) -> str | None:
    """ROWSEL 원인 C 규칙(G1~G6·G9·G10)으로 시·도·조달청 행 키를 확정합니다.

    base 판정과 잔여 규칙이 키를 내지 못한 문서에만 쓰는 마지막 수단입니다. 순서는
    (1) 단순노무 행 선언(G2), (2) 인쇄 하한율과 금액 띠로 한 행만 일치(G1·G6·G9),
    (3) 별표 1 단순노무 행 지목(G3), (4) 경기 배점한도표 소계 열(G4), (5) 시·도
    시설분야 별표(G10), (6) 조달청 시설분야 별표(G5)입니다. 2억원 미만에서 두 행의
    하한율이 같아 인쇄율로 행을 가를 수 없으면 사용자 결정(2026-12-13)에 따라 단순노무
    선언이 없을 때 일반 행 키를 냅니다(`_equivalent_band_rule_key`).
    """
    if notice_date is None:
        return None
    # 임차·구매·운행 공고와 폐기물 수집·수송·처리 공고는 시·도 일반용역 행 대상이
    # 아닙니다.
    titles = _local_notice_titles(prepared) + _local_notice_full_titles(prepared)
    if any(_ROWIMPL_RENTAL_WORK.search(title) is not None for title in titles):
        return None
    if any(_ROWIMPL_WASTE_WORK.search(title) is not None for title in titles):
        return None
    if any(
        _ROWIMPL_WASTE_WORK.search(segment.file_name) is not None for segment, _text in prepared
    ):
        return None
    for _segment, text in prepared:
        if any(
            _ROWIMPL_OTHER_STANDARD.search(sentence) is not None
            and "적격심사" in sentence
            and ("세부기준" in sentence or "세부지침" in sentence)
            for sentence in _local_sentences(text)
        ):
            return None
    region_name = _remaining_rule_region(prepared)
    if region_name is not None and not _rowimpl_full_region_cited(prepared, region_name):
        # 줄인 시·도 표기만 있는 문서는 지방공사 참고 인용과 구분되지 않습니다.
        region_name = None
    if region_name is not None and not _rowimpl_general_standard_cited(prepared, region_name):
        # 분야별 적격심사 세부기준(매장유산조사용역·정보통신용역 등)을 인용한 공고는
        # 시·도 별표 1 의 일반/단순노무 행 구분이 적용되지 않습니다.
        region_name = None
    technical_work = _rowimpl_technical_work_present(prepared)
    general_key: str | None = None
    simple_key: str | None = None
    if region_name is not None:
        general_key = _local_edition_effective_rule_key(region_name, "GENERAL", notice_date)
        simple_key = _local_edition_effective_rule_key(region_name, "SIMPLE_LABOR", notice_date)
    candidates = {
        service_type: key
        for service_type, key in (("GENERAL", general_key), ("SIMPLE_LABOR", simple_key))
        if key is not None
    }
    rate = _remaining_printed_rate(prepared)
    band = _remaining_band_spec(prepared)
    if band is None:
        band = _estimated_price_band()
    resolved: str | None = None
    if candidates:
        if (
            simple_key is not None
            and _rowimpl_decision_present(prepared)
            and _rowimpl_declares_simple_row(prepared)
        ):
            resolved = simple_key
        rates = (
            {
                service_type: _remaining_row_rates(key, band)
                for service_type, key in candidates.items()
            }
            if rate is not None
            else {}
        )
        matched = [service_type for service_type, values in rates.items() if rate in values]
        if (
            resolved is None
            and set(rates) == {"GENERAL", "SIMPLE_LABOR"}
            and rates["GENERAL"] == rates["SIMPLE_LABOR"]
            and band == ("under", _ROWIMPL_EQUIVALENT_UPPER_BOUND)
            and set(matched) == set(rates)
        ):
            # 두 행 동치 구간입니다. 사용자 결정(2026-12-13)에 따라 단순노무 선언이 없으면
            # 일반 행 키를 냅니다.
            return _equivalent_band_rule_key(prepared, notice_date)
        if resolved is None and len(matched) == 1:
            # 후보 행이 하나뿐인 시·도는 인쇄율 일치만으로 확정하지 않고 별표 1 단순노무
            # 행 지목을 함께 요구합니다.
            if len(candidates) == 1 and not _rowimpl_annex_simple_cited(prepared):
                matched = []
            elif not technical_work or (matched == ["SIMPLE_LABOR"] and band is not None):
                # 기술 업무 공고(ANREV2 가드)는 인쇄율이 그 띠 안에서 단순 행 하나에만
                # 일치할 때만 단순 행을 확정합니다. 2억원 미만 동치 구간과 띠를 알 수
                # 없는 문서는 종전처럼 미확정으로 둡니다.
                resolved = candidates[matched[0]]
        if (
            resolved is None
            and simple_key is not None
            and (
                _rowimpl_annex_simple_cited(prepared)
                or (region_name == _GG_REGION_NAME and _rowimpl_gg_score_table_cited(prepared))
            )
        ):
            resolved = simple_key
    if resolved is not None:
        return resolved
    facility_key = _rowimpl_local_facility_key(prepared, region_name, notice_date, rate)
    if facility_key is not None:
        return facility_key
    return _rowimpl_pps_facility_key(prepared, notice_date, rate)


def _pre_citation_widening_view(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
) -> list[tuple[TextSegment, _NormalizedText]]:
    """인용 인식 확장(A5) 이전 시야의 문단 목록입니다.

    제어문자(Cc)를 지우지 않고 정규화합니다. 확장 이전 판정기(main)가 이 문서를 보던
    시야이며, 확장으로 새로 읽힌 인용이 main 이 내던 키의 판본을 덮어쓰는지 대조할 때만
    씁니다. 판정 결과의 근거를 만드는 데는 쓰지 않습니다.
    """
    return [
        (segment, _normalize(segment.text, keep_control_chars=True)) for segment, _text in prepared
    ]


def _pps_facility_edition_by_main_rules(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
    notice_date: date | None,
    key: str,
) -> str:
    """기준 경로가 낸 시설분야 별표를 main 행 선택 규칙의 판본으로 맞춥니다.

    A5(제어문자 제거)·A6(동률 해소)은 키가 하나도 없던 공고를 회복하려고 넣은 인용 인식
    확장입니다. 그 확장이 있어야만 기준 경로가 키를 내는 문서에서는, 기준 경로가 붙이는
    현행판 기본값(`SERVC_QUAL_POST_20260526_ATTACH_01`)이 main 이 행 선택 규칙으로 내던
    판본을 덮어씁니다. 인쇄 하한율 87.995% 는 2025-09-01 판 시설분야 별표의 값이므로
    (`_ROWIMPL_PPS_FACILITY_KEYS`), 확장 이전 시야에서 기준 경로가 키를 내지 못하고
    잔여 규칙·행 선택 규칙이 같은 시설분야 별표를 다른 판본으로 내면 그 판본을 씁니다.

    확장 이전 시야의 기준 경로가 이미 키를 냈으면(그 키는 main 과 같은 키입니다) 지금
    키를 그대로 두고, 행 선택 규칙도 키를 내지 못하면(그 공고는 main 에서도 키가 없었고
    확장이 새로 만든 키입니다) 지금 키를 그대로 둡니다.
    """
    if notice_date is None:
        return key
    if _pps_key_base(key) != _ROWIMPL_PPS_FACILITY_KEYS[Decimal("89.995")]:
        return key
    if _remaining_printed_rate(prepared) != Decimal("87.995"):
        return key
    legacy_prepared = _pre_citation_widening_view(prepared)
    if _document_rule_key_base(legacy_prepared, notice_date, legacy_selection=True) is not None:
        return key
    legacy_key, legacy_basis = _remaining_rule_key(legacy_prepared, notice_date)
    if legacy_key is None and legacy_basis is None:
        legacy_key = _rowimpl_rule_key(legacy_prepared, notice_date)
    if legacy_key is None or legacy_key not in _ROWIMPL_PPS_FACILITY_KEYS.values():
        return key
    return legacy_key


def _pps_facility_rate_score_rule_key(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
    notice_date: date | None,
) -> str | None:
    """조달청 기준 인용과 인쇄 하한율·통과점수 짝으로 시설분야 별표를 확정합니다.

    구판 하한율 87.995%는 시설분야(별표 2, 통과점수 85점)와 여객·소프트웨어 중소기업자간
    (별표 5·3의2, 통과점수 88점)이 함께 인쇄하는 값이라, 하한율만으로는 별표를 가를 수
    없어 시설 업무 표지를 함께 요구했습니다. 공고문이 통과점수 85점을 함께 인쇄하고 문서에
    다른 세부유형 표지가 없으면 88점 행 두 개가 빠져 별표 2 시설분야 행 하나만 남습니다.

    기준 인용은 적용 선언이어야 합니다. 근로조건이행확약서 서식 조항이나 평가 항목의
    평가방법으로 붙은 기준명·별표 지목만 있는 문서와, 조달청 기준을 '기초로' 삼아 자체
    기준을 적용한다고 밝힌 문서는 이 경로로 키를 만들지 않습니다.
    """
    if notice_date is None:
        return None
    rate = _remaining_printed_rate(prepared)
    if rate is None or rate not in _ROWIMPL_PPS_FACILITY_KEYS:
        return None
    if rate == Decimal("89.995"):
        # 신판 하한율은 시설분야 별표에만 있어 기존 경로가 이미 이 별표를 낸다.
        return None
    key = _ROWIMPL_PPS_FACILITY_KEYS[rate]
    if not _pps_boilerplate_key_supported(key, prepared):
        return None
    if _rowimpl_printed_pass_scores(prepared) != frozenset({_ROWIMPL_PPS_FACILITY_PASS_SCORE}):
        return None
    # 공고문이 적용 금액 구간('추정가격 5억원 이상')을 함께 밝혀야 합니다. 기준명과 하한율만
    # 적은 문서는 여객·소프트웨어 별표와 갈릴 근거가 없어 행을 확정하지 않습니다.
    if _remaining_band_spec(prepared) is None:
        return None
    if any(_ROWIMPL_PPS_OTHER_SERVICES.search(text.compact) for _segment, text in prepared):
        return None
    return key


def _registration_compact(value: str | None) -> str:
    """공고 등록 정보 문자열에서 공백을 지운 비교용 문자열을 만듭니다."""
    if not value:
        return ""
    return "".join(value.split())


def _pps_facility_rule_lwlt_rate(rule_id: str) -> Decimal | None:
    """조달청 일반용역 기준 규칙 ID 의 대표 낙찰하한율을 판본과 무관하게 줍니다."""
    from src.app.services.evaluation_rules import POST_20260526_RULES, PRE_20250901_RULES

    for rules in (POST_20260526_RULES, PRE_20250901_RULES):
        rule = next(
            (item for item in rules if getattr(item, "rule_id", "") == rule_id),
            None,
        )
        if rule is not None:
            return getattr(rule, "lwlt_rate", None)
    return None


def _registration_standard_cited(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
) -> bool:
    """첨부 원문이 적용 기준명을 하나라도 인쇄했는지 봅니다.

    판정 엔진이 기준 인용으로 읽는 문장(기준명 패턴과 인용 어구가 함께 있는 문장)이 있으면
    참입니다. 엔진 패턴에 없는 기준 문서(중소기업자간 경쟁제품 계약이행능력심사 세부기준 등)도
    기준명을 인쇄한 것이므로, 기준 문서 이름 꼴 표지('세부기준'·'세부지침')가 있는 문서도
    참으로 봅니다. 등록 정보 경로는 이 함수가 거짓일 때만 씁니다.
    """
    for _segment, text in prepared:
        if _standard_matches(text):
            return True
        if _REGISTRATION_STANDARD_MARK.search(text.compact) is not None:
            return True
    return False


def _registration_pps_facility_key(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
    notice_date: date | None,
) -> str | None:
    """공고 등록 정보와 인쇄 하한율이 함께 맞을 때만 조달청 시설분야 별표 키를 냅니다.

    사용자 결정(2026-12-15): 양재종합사회복지관 경비 공고의 변경(001) 차수는 첨부 원문이
    기준명을 인쇄하지 않지만, 공고 등록 정보가 적용기준을 '조달청 일반용역 적격심사
    세부기준'으로, 낙찰방법명을 '적격심사제-시설분야용역 적격심사 추정가격 5억원 미만'으로
    밝히고, 첨부 원문이 인쇄한 낙찰하한율이 공고일에 효력이 있는 조달청 시설분야 행 값과
    같습니다. 그래서 (1) 등록 적용기준, (2) 등록 낙찰방법명의 시설분야·5억원 미만 표기,
    (3) 추정가격 5억원 미만, (4) 인쇄 하한율과 그 행 값의 일치를 모두 요구하고, 넷이 다
    맞을 때만 그 행 키를 냅니다. 하나라도 어긋나면 종전 판정을 그대로 둡니다(같은 공고의
    최초(000) 차수가 인쇄한 87.745%는 조달청 시설분야 값이 아니라 키를 내지 않습니다).

    원문이 시·도 일반용역 기준을 인용한 공고는 대상이 아닙니다. 발주기관이 나라장터에서
    고른 분류값보다 공고문이 지목한 기준이 우선하기 때문입니다. 조달청 기술용역 기준을
    적용한다고 밝힌 문서도 대상이 아닙니다. 첨부 원문이 어떤 기준명이라도 인쇄했으면
    (`_registration_standard_cited`) 등록 정보 경로를 쓰지 않습니다. 원문이 다른 기준을
    지목한 공고(중소기업자간 경쟁제품 계약이행능력심사 세부기준 등)에 등록 정보만으로
    시설분야 키를 붙이지 않기 위해서입니다.
    """
    if notice_date is None:
        return None
    standard = _registration_compact(_REGISTRATION_STANDARD.get())
    if _PPS_REGISTRATION_STANDARD_NEEDLE not in standard:
        return None
    method_name = _registration_compact(_REGISTRATION_METHOD_NAME.get())
    if _PPS_REGISTRATION_FACILITY_NEEDLE not in method_name:
        return None
    if _PPS_REGISTRATION_UNDER_FIVE_NEEDLE not in method_name:
        return None
    price = _ESTIMATED_PRICE.get()
    if price is None or price <= 0 or price >= _PPS_FACILITY_ESTIMATE_BOUND:
        return None
    if _registration_standard_cited(prepared):
        return None
    if _remaining_rule_region(prepared) is not None:
        return None
    rate = _remaining_printed_rate(prepared)
    if rate is None:
        return None
    edition_rate = (
        _PPS_FACILITY_POST_EDITION_RATE
        if notice_date >= _PPS_POST_EFFECTIVE_DATE_VALUE
        else _PPS_FACILITY_PRE_EDITION_RATE
    )
    key = _ROWIMPL_PPS_FACILITY_KEYS[edition_rate]
    if rate != edition_rate or rate != _pps_facility_rule_lwlt_rate(key):
        return None
    for _segment, text in prepared:
        compact = text.compact
        if _rowimpl_pps_cited(compact, _PPS_TECH_STANDARD):
            return None
        if _ROWIMPL_PPS_OTHER_SERVICES.search(compact) is not None:
            return None
    return key


def _parse_lower_rate(value: Any) -> Decimal | None:
    """등록 하한율 문자열을 Decimal 로 파싱하고 빈 값·숫자 아님은 None 으로 둡니다."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, Decimal):
        return value
    text = str(value).strip().removesuffix("%").strip()
    if not text:
        return None
    try:
        return Decimal(text)
    except ArithmeticError:
        return None


def _inferred_pps_general_standard_declared(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
) -> bool:
    """조달청 일반용역 적격심사 세부기준을 적용한다는 선언이 있는지 봅니다."""
    for _segment, text in prepared:
        compact = text.compact
        if _PPS_TECH_STANDARD.search(compact) is not None:
            continue
        for match in _PPS_GENERAL_STANDARD_WIDE.finditer(compact):
            if _pps_boilerplate_citation(compact, match.start(), match.end()):
                continue
            before = compact[max(0, match.start() - _PPS_DECLARATION_BEFORE_WINDOW) : match.start()]
            after = compact[match.end() : match.end() + _PPS_WIDE_CITATION_WINDOW]
            if _PPS_DECLARATION_BEFORE.search(before) is not None:
                return True
            if _PPS_WIDE_CITATION_VERB.search(after) is not None:
                return True
    return False


def _inferred_pps_other_standard_cited(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
) -> bool:
    """다른 세부유형 별표나 기관 자체 기준 인용, 상충하는 최저가 결정이 있으면 막습니다."""
    for _segment, text in prepared:
        compact = text.compact
        if _PPS_TECH_STANDARD.search(compact) is not None:
            return True
        if _INFERRED_PPS_OTHER_STANDARD.search(compact) is not None:
            return True
        for match in _TABLE_REF.finditer(compact):
            if _pps_annex_token(match.group(1)) != "2":
                return True
        if (
            _INFERRED_DIRECT_LOWEST_PRICE_DECISION.search(compact) is not None
            and re.search(r"적격심사|종합평점|통과점수|평가기준", compact) is None
        ):
            return True
    return False


def _inferred_pps_facility_rule_key(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
    notice_date: date | None,
) -> tuple[str, str] | None:
    """조건을 모두 만족할 때만 조달청 시설분야 별표 키를 추정 배정합니다.

    조달청 일반용역 기준 인용, 청소·경비·시설관리 같은 시설분야 업무, 공고일 판
    시설분야 하한율과 정확히 같은 하한율(원문 또는 등록 정보), 통과 점수 모순 없음,
    다른 별표나 기관 자체 기준 인용 없음이 모두 확인될 때만 씁니다.
    """
    if notice_date is None:
        return None
    printed = _remaining_printed_rate(prepared)
    registered = _REGISTRATION_LOWER_RATE.get()
    if printed is not None and registered is not None and printed != registered:
        return None
    rate = printed if printed is not None else registered
    if rate is None:
        return None
    edition_rate = (
        _PPS_FACILITY_POST_EDITION_RATE
        if notice_date >= _PPS_POST_EFFECTIVE_DATE_VALUE
        else _PPS_FACILITY_PRE_EDITION_RATE
    )
    key = _ROWIMPL_PPS_FACILITY_KEYS[edition_rate]
    if rate != edition_rate or rate != _pps_facility_rule_lwlt_rate(key):
        return None
    _technical, simple_work = _local_facility_work_evidence(prepared)
    if not (_rowimpl_facility_service_evidence(prepared) or simple_work):
        return None
    scores = _rowimpl_printed_pass_scores(prepared)
    if scores and scores != frozenset({Decimal("85")}):
        return None
    if not _inferred_pps_general_standard_declared(prepared):
        return None
    if _inferred_pps_other_standard_cited(prepared) or _other_applied_standard_cited(
        prepared, notice_date
    ):
        return None
    source = "원문" if printed is not None else "공고 등록 정보"
    score_note = "통과점수 85점 일치" if scores else "통과점수 미인쇄"
    basis = (
        f"{_INFERRED_PPS_FACILITY_BASIS_PREFIX}하한율 {rate}%({source}), "
        f"{score_note}, 다른 기준·별표 인용 없음"
    )
    return key, basis


def _with_inferred_pps_facility_key(
    verdict: ReclassVerdict,
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
    notice_date: date | None,
) -> ReclassVerdict:
    """키가 빈 적격심사 확정 판정에만 조건을 모두 만족한 시설분야 추정 키를 붙입니다."""
    if verdict.verdict != VERDICT_QUALIFICATION or verdict.rule_key is not None:
        return verdict
    inferred = _inferred_pps_facility_rule_key(prepared, notice_date)
    if inferred is None:
        return verdict
    key, basis = inferred
    return replace(
        verdict,
        rule_key=key,
        rule_id=_INFERRED_PPS_FACILITY_RULE_ID,
        quote_basis=basis,
    )


def _pps_stated_item_scope(compact: str, start: int, end: int) -> str:
    """조달청 기준 이름 뒤에서 적용 어구를 읽는 범위를 돌려줍니다.

    이름이 목록 항목이면 그 항목 끝(다음 항목 기호나 문장 끝)까지만 읽습니다.
    """
    from src.app.services.judge.plugins.method_reclass import (
        PPS_STATED_LIST_MARKERS,
        PPS_STATED_SENTENCE_END,
    )

    after = compact[end : end + _PPS_WIDE_CITATION_WINDOW]
    before = compact[max(0, start - _PPS_DECLARATION_BEFORE_WINDOW) : start]
    for marker, following in PPS_STATED_LIST_MARKERS:
        if marker.search(before) is None:
            continue
        ends = [len(after)]
        if (found := following.search(after)) is not None:
            ends.append(found.start())
        # 문장 끝 판별은 마침표 앞 글자가 필요해 이름의 마지막 글자부터 찾습니다.
        if (found := PPS_STATED_SENTENCE_END.search(compact, end)) is not None:
            ends.append(found.start() - end)
        return after[: min(ends)]
    return after


def _pps_stated_facility_declared(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
) -> bool:
    """조달청 일반용역 기준의 시설분야 별표를 적용 기준으로 밝혔는지 봅니다.

    관련 규정 목록·숙지 안내에 이름만 나열한 문장은 세지 않습니다.
    """
    from src.app.services.judge.plugins.method_reclass import (
        PPS_STATED_FACILITY_DESIGNATION,
        PPS_STATED_LABEL_BEFORE,
    )

    for _segment, text in prepared:
        compact = text.compact
        for match in _PPS_GENERAL_STANDARD_WIDE.finditer(compact):
            if _pps_boilerplate_citation(compact, match.start(), match.end()):
                continue
            after = _pps_stated_item_scope(compact, match.start(), match.end())
            if after.lstrip("」』〉>)]").startswith("등"):
                continue
            before = compact[max(0, match.start() - _PPS_DECLARATION_BEFORE_WINDOW) : match.start()]
            if (
                _PPS_WIDE_CITATION_VERB.search(after) is None
                and PPS_STATED_LABEL_BEFORE.search(before) is None
            ):
                continue
            if PPS_STATED_FACILITY_DESIGNATION.search(after) is None:
                continue
            window = before + compact[match.start() : match.end()] + after
            if all(annex == "01" for annex, _high in _pps_window_markers(window)):
                return True
    return False


def _pps_stated_over_local_key(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
    notice_date: date | None,
    key: str,
) -> str:
    """시·도 기준 인용 없이 붙은 단순노무 키를 원문이 지목한 조달청 별표로 바로잡습니다.

    시·도 단순노무 키는 문서 어딘가의 시·도 이름(입찰 참가자 소재지 제한 등)으로도
    붙을 수 있습니다. 문서가 시·도 적격심사 기준을 하나도 인용하지 않고 조달청 일반용역
    기준의 시설분야 별표를 적용한다고 밝혔으며, 인쇄 하한율과 통과점수가 공고일 판의
    시설분야 값과 맞을 때만 그 판의 조달청 키를 돌려줍니다.
    """
    from src.app.services.judge.plugins.method_reclass import (
        LOCAL_STANDARD_CITATION,
        LOCAL_STANDARD_DECISION_CONTEXT,
        LOCAL_STANDARD_NON_AWARD_CONTEXT,
        MOIS_QUALIFICATION_CITATION,
        PPS_STATED_FACILITY_EDITIONS,
    )

    if notice_date is None or not (
        key.startswith("SERVC_LOCAL_") and key.endswith("_SIMPLE_LABOR")
    ):
        return key
    editions = [
        (rule_id, Decimal(rate))
        for effective, rule_id, rate in PPS_STATED_FACILITY_EDITIONS
        if date.fromisoformat(effective) <= notice_date
    ]
    if not editions:
        return key
    rule_id, edition_rate = editions[-1]
    if _remaining_printed_rate(prepared) != edition_rate:
        return key
    if _rowimpl_printed_pass_scores(prepared) - {_ROWIMPL_PPS_FACILITY_PASS_SCORE}:
        return key
    for _segment, text in prepared:
        compact = text.compact
        local_decision = any(
            LOCAL_STANDARD_CITATION.search(sentence) is not None
            and LOCAL_STANDARD_DECISION_CONTEXT.search(sentence) is not None
            and LOCAL_STANDARD_NON_AWARD_CONTEXT.search(sentence) is None
            for sentence in _local_sentences(text)
        )
        if (
            local_decision
            or MOIS_QUALIFICATION_CITATION.match(compact) is not None
            or _PPS_TECH_STANDARD.search(compact) is not None
        ):
            return key
    _technical, simple_work = _local_facility_work_evidence(prepared)
    if not (simple_work or _rowimpl_facility_service_evidence(prepared)):
        return key
    return rule_id if _pps_stated_facility_declared(prepared) else key


def _pps_key_blocked(
    key: str,
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
    notice_date: date | None,
) -> bool:
    """키 보충 경로의 조달청 키를 다른 기준을 적용하는 문서에서는 버립니다."""
    return key.startswith("SERVC_QUAL_") and _other_applied_standard_cited(
        prepared, notice_date, key.rsplit("_ATTACH_", 1)[-1]
    )


def _document_rule_key_with_basis(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
    notice_date: date | None = None,
) -> tuple[str | None, str | None]:
    """문서 행 키와 잔여 규칙 근거를 함께 줍니다.

    base 키가 있으면 종전처럼 인쇄 하한율로 행을 다시 맞추고 근거는 비웁니다. base 키가
    없을 때만 잔여 규칙(R-A~R-G)과 ROWSEL 원인 C 규칙(G1~G10)을 차례로 적용하며, 두 행
    동치로 일반 행 키를 낸 경우에만 근거 표기를 실어 판정 결과의 quote_basis 로 남깁니다.
    두 규칙도 키를 내지 못하면 인용 인식 확장(원인 A1~A9)으로 기준 인용에서 별표 하나를
    회복합니다.

    base 키가 인용 인식 확장(A5·A6)으로만 나온 시설분야 별표이고 인쇄율이 다른 판본을
    가리키면, 확장 이전 판정기(main)의 행 선택 규칙이 내던 판본으로 맞춥니다
    (`_pps_facility_edition_by_main_rules`).
    """
    key = _document_rule_key_base(prepared, notice_date)
    if key is None:
        remaining_key, basis = _remaining_rule_key(prepared, notice_date)
        if remaining_key is not None or basis is not None:
            return remaining_key, basis
        # 서울·인천 2억원 미만 동치 구간은 사용자 결정(2026-12-13)에 따라 단순노무 선언이
        # 없으면 일반 행 키를 붙이고 근거에 동치임을 남깁니다. 잔여 규칙의 4개 업종 업무
        # 게이트를 통과하지 못한 공고(음식물류 용기 세척 등)도 이 결정의 대상입니다.
        equivalent_key = _equivalent_band_rule_key(prepared, notice_date)
        if equivalent_key is not None:
            return equivalent_key, _REMAINING_EQUIVALENT_BASIS
        rowimpl_key = _rowimpl_rule_key(prepared, notice_date)
        if rowimpl_key is not None:
            return rowimpl_key, None
        # 잔여 규칙·행 선택 규칙까지 키를 내지 못한 문서에만 인용 인식 확장(원인 A)을 씁니다.
        wide_key = _wide_document_rule_key(prepared)
        if wide_key is not None and not _pps_key_blocked(wide_key, prepared, notice_date):
            return wide_key, None
        # 아래 네 규칙은 2026-12-14 K7 보완입니다. 문서 기준 키와 인용 인식 확장이 모두 키를
        # 내지 못한 문서에만 쓰므로, 이미 키가 있는 공고의 판정을 바꾸지 않습니다.
        # (1) 기준명 문단과 별표·용역유형 문단이 떨어진 시·도 공고를 같은 파일 안에서 잇습니다.
        pair_key = _local_document_pair_rule_key(prepared, notice_date)
        if pair_key is not None:
            return pair_key, None
        # (2) 조달청 기준을 인용한 문서가 별표 번호만 다른 문서·표에서 지목한 공고입니다.
        pps_annex_key = _pps_annex_designation_rule_key(prepared, notice_date)
        if pps_annex_key is not None and not _pps_key_blocked(pps_annex_key, prepared, notice_date):
            return pps_annex_key, None
        # (3) 인쇄 하한율과 통과점수 짝이 조달청 시설분야 별표 하나만 남기는 공고입니다.
        facility_key = _pps_facility_rate_score_rule_key(prepared, notice_date)
        if facility_key is not None and not _pps_key_blocked(facility_key, prepared, notice_date):
            return facility_key, None
        # (4) 기관명(자기 지칭)과 별표 문장이 같은 문단에 있고 인쇄 하한율이 그 별표 구간과
        # 맞는 기관 자체 기준 공고입니다.
        institution_key = _institution_annex_rate_rule_key(prepared, notice_date)
        if institution_key is not None:
            return institution_key, None
        # (5) 대전광역시 판본의 2억원 미만 두 행 동치 구간입니다(사용자 결정 2026-12-15).
        daejeon_key = _daejeon_equivalent_rule_key(prepared, notice_date)
        if daejeon_key is not None:
            return daejeon_key, _REMAINING_EQUIVALENT_BASIS
        # (6) 공고 등록 정보와 인쇄 하한율이 함께 맞는 조달청 시설분야 별표입니다
        # (사용자 결정 2026-12-15).
        registration_key = _registration_pps_facility_key(prepared, notice_date)
        if registration_key is not None and not _pps_key_blocked(
            registration_key, prepared, notice_date
        ):
            return registration_key, _REGISTRATION_BASIS
        # (7) 첨부가 기관명 없이 기준명만 인쇄한 발췌본이고, 인쇄 배점·산식·통과점수·하한율이
        # 기관 규칙 하나의 구간 값과 모두 같은 공고입니다(bare_citation 선언 규칙만 대상).
        bare_key = _institution_bare_citation_rule_key(prepared, notice_date)
        if bare_key is not None:
            return bare_key, None
        # (8) 서울특별시 폐기물처리용역 기준 별표1 은 한 별표가 두 산식(① 폐기물처리용역 /
        # ② 생활폐기물 수집운반용역)을 인쇄해 기준 인용만으로 행을 정할 수 없고, 두 규칙을
        # 인용 전용 표(SEOUL_WASTE_RULES)에 두어 자동 선택 경로가 키를 내지 않습니다. 위의
        # 모든 경로가 키를 내지 못한 문서만 업무명으로 산식을 확정합니다(억지 키 금지).
        seoul_key = _seoul_waste_formula_rule_key(prepared)
        if seoul_key is not None:
            return seoul_key, None
        # (9) 조율된 조건을 모두 만족하는 조달청 시설분야 별표 추정 배정입니다.
        inferred = _inferred_pps_facility_rule_key(prepared, notice_date)
        if inferred is not None:
            return inferred
        return None, None
    key = _pps_facility_edition_by_main_rules(prepared, notice_date, key)
    refined = _local_row_by_printed_lwlt(prepared, notice_date, key)
    resolved = refined if refined is not None else key
    return _pps_stated_over_local_key(prepared, notice_date, resolved), None


def _document_rule_key(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
    notice_date: date | None = None,
) -> str | None:
    """문서 전체에서 별표를 하나로 확정한 뒤 공고 인쇄 하한율로 행을 다시 맞춥니다.

    별표·세부유형 판정은 `_document_rule_key_base` 가 하고, 공고문이 낙찰하한율을
    인쇄했으면 `_local_row_by_printed_lwlt` 가 그 율과 맞는 행이 하나뿐일 때 키를
    바꿉니다. 인쇄 율이 어느 행과도 맞지 않거나 두 행과 함께 맞으면 종전 키를 둡니다.
    base 가 키를 하나도 내지 못한 문서에만 잔여 규칙(R-A~R-G)을 마지막으로 적용합니다.
    """
    return _document_rule_key_with_basis(prepared, notice_date)[0]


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
    segment_text: str,
) -> list[_Evidence]:
    evidence: list[_Evidence] = []
    standards = _standard_matches(text)
    best_standard = _best_standard(standards)
    for positive_rule, start, end in _pattern_matches(text, frozenset({KIND_POSITIVE})):
        if _heading_only(segment_text, start, end):
            continue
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


@dataclass(frozen=True)
class HoldReviewEvidence:
    """규칙 판정에서 만든 보류 검토 후보의 원본 문단 위치."""

    citations: tuple[int, ...]
    mentions: tuple[int, ...]


@dataclass
class _DocumentEvidence:
    positives: list[_Evidence]
    negations: list[_Hit]
    paragraph_negations: list[_Hit]
    boilerplate: list[_Hit]
    negotiation: list[_Hit]
    price_only: list[_Hit]
    citations: list[_Hit]
    mentions: list[tuple[int, int, int]]


@dataclass(frozen=True)
class _QuoteCandidate:
    grade: int
    basis: str
    index: int
    order: int
    quote: str


def _construction_standard_rule() -> StandardRule:
    return next(
        rule for rule in STANDARD_RULES if rule.key == "construction_engineering_qualification"
    )


def _display_sentence_units(text: _NormalizedText) -> list[tuple[str, str]]:
    return [
        (sentence.strip(), _normalize(sentence).compact)
        for sentence in _split_sentences(text.display)
        if sentence.strip()
    ]


def _stated_band_sentence_candidates(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
    *,
    fallback: bool,
) -> list[tuple[str, str]]:
    from src.app.services.evaluation_unit_price import stated_price_range
    from src.app.services.judge.plugins.method_reclass import (
        LOCAL_STANDARD_CITATION,
        LOCAL_STANDARD_NON_AWARD_CONTEXT,
        STATED_PRICE_BAND_ATTACHMENT_FILE,
        STATED_PRICE_BAND_DECISION,
        STATED_PRICE_BAND_FALLBACK,
        STATED_PRICE_BAND_PRIMARY,
    )

    marker = STATED_PRICE_BAND_FALLBACK if fallback else STATED_PRICE_BAND_PRIMARY
    found: list[tuple[str, str]] = []
    for segment, text in prepared:
        if STATED_PRICE_BAND_ATTACHMENT_FILE.search(segment.file_name) is not None:
            continue
        for display, compact in _display_sentence_units(text):
            if marker.search(compact) is None:
                continue
            if STATED_PRICE_BAND_DECISION.search(compact) is None:
                continue
            if LOCAL_STANDARD_NON_AWARD_CONTEXT.search(compact) is not None:
                continue
            if not (
                _STATED_PPS_TITLE.search(compact)
                or _STATED_LOCAL_TITLE.search(compact)
                or _STATED_INSTITUTION_TITLE.search(compact)
                or LOCAL_STANDARD_CITATION.search(compact)
            ):
                continue
            if stated_price_range(display) is None:
                continue
            found.append((display, compact))
    return found


def _stated_price_band_sentence(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
) -> str | None:
    from src.app.services.evaluation_unit_price import stated_price_range

    candidates = _stated_band_sentence_candidates(prepared, fallback=False)
    if not candidates:
        candidates = _stated_band_sentence_candidates(prepared, fallback=True)
    if not candidates:
        return None
    if len({stated_price_range(display) for display, _compact in candidates}) != 1:
        return None
    return candidates[0][0]


def _with_stated_price_band_quote(
    verdict: ReclassVerdict,
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
    estimated_price: int | None,
) -> ReclassVerdict:
    from src.app.services.evaluation_unit_price import UNIT_PRICE_CEILING

    if estimated_price is None:
        return verdict
    try:
        price = Decimal(str(estimated_price))
    except InvalidOperation:
        return verdict
    if not (Decimal("0") < price < UNIT_PRICE_CEILING):
        return verdict
    sentence = _stated_price_band_sentence(prepared)
    if sentence is None:
        return verdict
    if verdict.quote:
        if _normalize(sentence).compact in _normalize(verdict.quote).compact:
            return verdict
        return replace(verdict, quote=f"{verdict.quote}\n{sentence}")
    return replace(verdict, quote=sentence)


def judge_notice_texts(
    segments: Sequence[TextSegment],
    *,
    notice_date: date | None = None,
    estimated_price: int | None = None,
    registration_standard: str | None = None,
    registration_method_name: str | None = None,
    registration_lower_rate: str | Decimal | None = None,
) -> ReclassVerdict:
    """추출 문단 목록으로 정량평가(적격심사) 배점 기준 안내 여부를 판정합니다.

    notice_date 는 공고일입니다. 인용 예규 번호가 없고 공고일이 있으면 그 날짜에
    효력이 있는 판본의 키를 뽑고, None 이면 종전처럼 현행 판을 뽑습니다. 판정
    순서는 5.5절과 같다. 중복 문단 제거와 문서 종류 표시(1), N1 문단 음성 확정(2),
    N2~N6 근거 제외(3), P1~P6 양성 판정(4), 기준명만이면 보류(5), 텍스트 미확보·
    첨부 불일치 보류(6). 보류로 끝난 문서에만 R8-B1 좁은 저가 어형 확장, r13
    조건부 저가 어형 회복, r14 두 문구 유형을 차례로 적용합니다. estimated_price 는
    공고 API 추정가격(presmptPrce)이며, 공고 문서에 금액 구간이 없을 때 잔여 규칙의
    행 선택에만 씁니다(사용자 결정 2026-12-14).

    registration_standard·registration_method_name 은 공고 등록 정보
    (raw_data.sucsfbidMthdAppStd·sucsfbidMthdNm)입니다. 첨부 원문이 기준을 지목하지
    못한 공고 가운데 사용자 결정(2026-12-15)이 정한 조건을 모두 채우는 조달청
    시설분야 별표 하나에만 쓰고, 주지 않으면 종전 판정과 같습니다.
    """
    # 금액 폴백과 등록 정보 근거는 이 호출 안에서만 보이게 합니다. 다른 공고 판정으로
    # 새지 않습니다.
    price_token = _ESTIMATED_PRICE.set(estimated_price)
    standard_token = _REGISTRATION_STANDARD.set(registration_standard)
    method_token = _REGISTRATION_METHOD_NAME.set(registration_method_name)
    lower_rate_token = _REGISTRATION_LOWER_RATE.set(_parse_lower_rate(registration_lower_rate))
    try:
        return _judge_notice_texts_body(segments, notice_date, estimated_price)
    finally:
        _REGISTRATION_LOWER_RATE.reset(lower_rate_token)
        _REGISTRATION_METHOD_NAME.reset(method_token)
        _REGISTRATION_STANDARD.reset(standard_token)
        _ESTIMATED_PRICE.reset(price_token)


def _judge_notice_texts_body(
    segments: Sequence[TextSegment],
    notice_date: date | None,
    estimated_price: int | None = None,
) -> ReclassVerdict:
    prepared = _dedupe_segments(segments)
    verdict = _gg_744_verdict(_judge_document(prepared, notice_date), prepared)
    if verdict.verdict == VERDICT_UNDETERMINED:
        filename_other = _d3_filename_other_method(segments)
        if filename_other is not None:
            verdict = filename_other
    if verdict.verdict == VERDICT_UNDETERMINED:
        criteria_citation_keeps_standard = (
            verdict.reason == REASON_STANDARD_ONLY
            and verdict.rule_key is not None
            and _document_has_explicit_criteria_citation(prepared)
        )
        recovered = None
        if not criteria_citation_keeps_standard:
            recovered = _r8b1_safe_low_price(prepared)
            if recovered is None:
                recovered = _r13_low_price_guarded(prepared)
        if recovered is None:
            recovered = _r14_contract_article_decision(prepared)
        if recovered is None and not criteria_citation_keeps_standard:
            recovered = _r14_limited_low_price(prepared)
        if recovered is not None:
            verdict = _gg_744_verdict(recovered, prepared)
            split_key = _split_citation_pps_facility_rule_key(verdict, prepared, notice_date)
            if split_key is not None:
                verdict = replace(verdict, rule_key=split_key)
    verdict = _with_institution_registry_key(verdict, prepared, notice_date)
    verdict = _with_inferred_pps_facility_key(verdict, prepared, notice_date)
    verdict = _with_annex_item_general_key(verdict, prepared)
    verdict = _with_gb_annex_only_key(verdict, prepared, notice_date)
    verdict = _with_stated_basis(verdict, prepared, notice_date)
    return _with_stated_price_band_quote(verdict, prepared, estimated_price)


# 별표의 뜻이 공고 내용과 맞는지 볼 때 쓰는 공고명·별표 뒤 표기의 업무 낱말입니다.
_GB_ANNEX_WORK_MARKERS = {
    "WASTE": re.compile(r"폐기물|폐목재|재활용|슬러지|분뇨"),
    "SIMPLE_LABOR": re.compile(r"단순노무|청소|경비|미화|위생관리|시설물?관리|주차|파견"),
    "SW": re.compile(r"소프트웨어|정보시스템|정보통신|전산|홈페이지"),
}
_GB_CITED_EFFECTIVE_DATES = (
    (re.compile(r"2024[.\-년]0?12[.\-월]0?12"), _GB_OLD_EFFECTIVE_DATE),
    (re.compile(r"2026[.\-년]0?1[.\-월]0?8"), _GB_CURRENT_EFFECTIVE_DATE),
)


def _gb_cited_edition(parenthesis: str, notice_date: date | None) -> str | None:
    """지목 괄호의 예규 번호·시행일을 우선하고, 없으면 공고일로 판본을 정합니다."""
    cited = {
        _GB_CURRENT_EFFECTIVE_DATE
        if int(match.group(1)) >= _GB_CURRENT_EDITION_NUMBER
        else _GB_OLD_EFFECTIVE_DATE
        for match in _GB_EDITION_CITATION.finditer(parenthesis)
    }
    cited.update(
        edition for pattern, edition in _GB_CITED_EFFECTIVE_DATES if pattern.search(parenthesis)
    )
    if cited:
        return next(iter(cited)) if len(cited) == 1 else None
    return _gb_document_edition((), notice_date)


def _with_gb_annex_only_key(
    verdict: ReclassVerdict,
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
    notice_date: date | None,
) -> ReclassVerdict:
    """키를 내지 못한 적격 판정에 공고문이 지목한 경상북도 별표의 키를 붙입니다.

    별표 번호의 뜻은 판마다 다르므로 판본을 먼저 정합니다. 지목이 둘 이상으로 갈리거나,
    별표의 세부유형이 공고명이 밝힌 업무와 어긋나면 비워 둡니다.
    """
    if verdict.verdict != VERDICT_QUALIFICATION or verdict.rule_key is not None:
        return verdict
    cited: set[tuple[str | None, str, str]] = set()
    for segment, text in prepared:
        if _document_kind(segment.file_name) != DOC_NOTICE:
            continue
        for match in _method_reclass_plugin.GB_ANNEX_ONLY_CITATION.finditer(text.compact):
            edition = _gb_cited_edition(match.group("edition") or "", notice_date)
            cited.add((edition, match.group("annex"), match.group("tail")))
    targets = {(edition, annex) for edition, annex, _tail in cited}
    if len(targets) != 1:
        return verdict
    edition, annex = next(iter(targets))
    service_type = _GB_ANNEX_SERVICE_TYPES.get(edition or "", {}).get(annex)
    if service_type is None:
        return verdict
    work = " ".join(
        [_normalize(title).compact for title in _local_notice_titles(prepared)]
        + [tail for _edition, _annex, tail in cited]
    )
    stated = {name for name, marker in _GB_ANNEX_WORK_MARKERS.items() if marker.search(work)}
    expected = set() if service_type == "GENERAL" else {service_type}
    if stated != expected:
        return verdict
    editions = _local_rule_editions().get((_GB_REGION_NAME, service_type), ())
    chosen = next((item for item in editions if item.effective_date == edition), None)
    return verdict if chosen is None else replace(verdict, rule_key=chosen.rule_id)


# '○○ 일반용역 적격심사 세부기준(…) <별표 1> 3. 추정가격 5억원 미만 2억원 이상인
# 일반용역'처럼 별표의 금액 항목이 '일반용역'으로 끝나는 지목입니다. 별표 하나가
# 일반 행과 단순노무 행을 함께 싣는 시·도가 있어, 이 표기만으로는 행을 가르지 않고
# 인쇄된 낙찰하한율이 그 구간의 일반 행 값과 같을 때만 일반 행으로 읽습니다.
_ANNEX_ITEM_GENERAL = re.compile(
    rf"(?P<region>{_LOCAL_REGION_PATTERN.pattern})일반용역적격심사세부기준(?:\([^()]*\))?"
    r"[<〈\[【(]?별표\d+[>〉\]】)]?\d+\.추정가격(?:이)?"
    r"(?P<upper>\d+)억원미만\d+억원이상인일반용역"
)
_PRINTED_LOWER_LIMIT = re.compile(r"낙찰하한율\(?(\d{2}\.\d{3})%")


def _with_annex_item_general_key(
    verdict: ReclassVerdict,
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
) -> ReclassVerdict:
    """키를 내지 못한 적격 판정에 별표 금액 항목이 지목한 일반 행 키를 붙입니다."""
    if verdict.verdict != VERDICT_QUALIFICATION or verdict.rule_key is not None:
        return verdict
    printed = {
        Decimal(rate)
        for _segment, text in prepared
        for rate in _PRINTED_LOWER_LIMIT.findall(text.compact)
    }
    if len(printed) != 1:
        return verdict
    from src.app.services.evaluation_rules import LOCAL_RULES

    keys: set[str] = set()
    for _segment, text in prepared:
        for match in _ANNEX_ITEM_GENERAL.finditer(text.compact):
            region = _LOCAL_REGION_ALIASES[match.group("region")]
            rule_id = _local_representative_rules().get((region, "GENERAL"))
            upper = Decimal(match.group("upper")) * 100_000_000
            if rule_id and any(
                rule.rule_id == rule_id and band.upper_bound == upper and band.lwlt_rate in printed
                for rule in LOCAL_RULES
                for band in rule.price_bands or ()
            ):
                keys.add(rule_id)
    return replace(verdict, rule_key=keys.pop()) if len(keys) == 1 else verdict


# 낙찰자 결정·적격심사 적용 조항이 기준을 직접 지목했는지 볼 때 버리는 조항입니다.
# 동가 처리·임금·열람·확약 문구에 적힌 기준 이름은 지목이 아닙니다.
_STATED_BASIS_OUTSIDE_CLAUSE = re.compile(
    r"동일가격|동가|동점|인건비|노임|임금|근로조건|열람|계약조건|확약"
)
_STATED_LOCAL_TITLE = re.compile(
    rf"(?P<region>{_LOCAL_REGION_PATTERN.pattern})[^.。]{{0,12}}?(?:일반용역|청사관리용역)"
    r"(?:\([^()]*\))?[^.。]{0,10}?적격심사"
)
_STATED_TIE_BREAK = re.compile(r"동일가격|동가|동점")
_STATED_PPS_TITLE = re.compile(r"조달청[^.。]{0,6}?일반용역적격심사(?:세부)?(?:기준|지침)")
_STATED_INSTITUTION_TITLE = re.compile(
    r"(?<!우리)(?P<name>[가-힣]{2,12}(?:공단|공사))[」｣』\"]?일반용역적격심사(?:세부)?(?:기준|지침)"
)
_STATED_ATTACHED_STANDARD = re.compile(
    r"붙임[\"'\u201c\u2018]?적격심사세부기준|적격심사세부기준(?:\(별도첨부\)|별도첨부)"
)


def _stated_clause_sentences(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
) -> list[tuple[_NormalizedText, str]]:
    return [
        (text, sentence)
        for _segment, text in prepared
        for sentence in _local_sentences(text)
        if "적격심사" in sentence and _STATED_BASIS_OUTSIDE_CLAUSE.search(sentence) is None
    ]


def _attached_institution_standard_key(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
    notice_date: date | None,
) -> str | None:
    """조항이 붙임 세부기준만 가리키는 발주기관 공고의 기관 규칙 키를 찾습니다."""
    if notice_date is None:
        return None
    document = "".join(text.compact for _segment, text in prepared)
    if _STATED_ATTACHED_STANDARD.search(document) is None:
        return None
    lwlt_rate = _remaining_printed_rate(prepared)
    pass_score = _bare_citation_single(_BARE_CITATION_PASS, document)
    if lwlt_rate is None or pass_score is None:
        return None
    candidates = [
        str(getattr(rule, "rule_id", ""))
        for rule in _institution_registry_rules()
        if getattr(rule, "bare_citation", False)
        and _institution_rule_applies(rule, notice_date)
        and _bare_citation_institution_bound(document, rule)
        and any(band.lwlt_rate == lwlt_rate for band in getattr(rule, "price_bands", ()) or ())
        and any(
            band.pass_threshold == pass_score for band in getattr(rule, "threshold_bands", ()) or ()
        )
    ]
    return candidates[0] if len(candidates) == 1 else None


def _with_stated_basis(
    verdict: ReclassVerdict,
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
    notice_date: date | None,
) -> ReclassVerdict:
    """적격심사 판정에 조항이 직접 지목한 시·도·기관을 적고, 어긋난 시·도 키를 바로잡습니다.

    조항이 키의 시·도(기관)를 지목하면 standard_issuer 에 그 이름을 적습니다. 지목이 없는
    시·도 키는 조항이 조달청이나 다른 기관의 기준을 지목했거나 붙임 기관 기준을 가리킬
    때만 바꿉니다.
    """
    key = verdict.rule_key
    if verdict.verdict != VERDICT_QUALIFICATION or key is None:
        return verdict
    from src.app.services.evaluation_rules import LOCAL_RULES
    from src.app.services.evaluation_rules_institution import (
        KECO_FACILITY_RULE,
        REST_AREA_CITATION_INSTITUTION_RULES,
    )

    # 공단·사무소 키는 공고문이 그 기준을 지목한 때만 나오므로 지목 기관을 그대로 적습니다.
    for cited in (KECO_FACILITY_RULE, *REST_AREA_CITATION_INSTITUTION_RULES):
        if key == cited.rule_id:
            return replace(verdict, standard_issuer=cited.institution_name)

    names = {rule.region_name for rule in LOCAL_RULES if rule.rule_id == key}
    if not names:
        for item in _institution_registry_rules():
            if getattr(item, "rule_id", None) == key:
                names = {
                    getattr(item, "institution_name", ""),
                    *(getattr(item, "institution_aliases", None) or ()),
                }
    if not names:
        return verdict
    sentences = _stated_clause_sentences(prepared)
    for _text, sentence in sentences:
        for match in _STATED_LOCAL_TITLE.finditer(sentence):
            region = _LOCAL_REGION_ALIASES[match.group("region")]
            if region in names:
                return replace(verdict, standard_issuer=region)
    if not key.startswith("SERVC_LOCAL_"):
        return verdict
    tie_break_only = any(
        _STATED_TIE_BREAK.search(sentence) is not None
        and any(
            _LOCAL_REGION_ALIASES[match.group("region")] in names
            for match in _STATED_LOCAL_TITLE.finditer(sentence)
        )
        for _segment, text in prepared
        for sentence in _local_sentences(text)
    )
    for text, sentence in sentences:
        if not tie_break_only or _STATED_PPS_TITLE.search(sentence) is None:
            continue
        pps_key = _pps_general_rule_key(_normalize(sentence)) or _pps_general_rule_key(text)
        if pps_key is not None:
            return replace(
                verdict,
                rule_key=_pps_cited_edition_rule_key(pps_key, prepared),
                standard_issuer="조달청",
            )
    for _text, sentence in sentences:
        title = _STATED_INSTITUTION_TITLE.search(sentence)
        if title is not None:
            return replace(
                verdict,
                rule_key=_institution_registry_key(prepared, notice_date),
                standard_issuer=title.group("name"),
            )
    attached_key = _attached_institution_standard_key(prepared, notice_date)
    if attached_key is not None:
        return replace(verdict, rule_key=attached_key)
    return verdict


def _institution_registry_key(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
    notice_date: date | None,
) -> str | None:
    """기관 자체 기준 레지스트리에서 규칙 키 하나를 찾습니다.

    본문 전체에서 인용 문맥을 보고, 발주기관 판단은 공고문 계열 문서만으로 합니다.
    """
    notice_compacts = [
        text.compact
        for segment, text in prepared
        if _document_kind(segment.file_name) == DOC_NOTICE
    ]
    return match_institution_registry_rule_key(
        [text.compact for _segment, text in prepared],
        notice_date=notice_date,
        notice_texts=notice_compacts,
    )


def _with_institution_registry_key(
    verdict: ReclassVerdict,
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
    notice_date: date | None,
) -> ReclassVerdict:
    """규칙 키가 비어 있는 적격심사 확정 판정에만 기관 레지스트리 키를 붙입니다."""
    if verdict.verdict != VERDICT_QUALIFICATION or verdict.rule_key is not None:
        return verdict
    key = _institution_registry_key(prepared, notice_date)
    return replace(verdict, rule_key=key) if key is not None else verdict


def _registered_lowest_price_method() -> bool:
    """등록 낙찰방법명이 적격심사 없는 최저가·제한적최저가 계열인지 봅니다."""
    method = _registration_compact(_REGISTRATION_METHOD_NAME.get())
    return "최저가" in method and "적격심사" not in method


def _price_only_guard_text(raw: str) -> str:
    """머리글 줄과 다음 본문 줄을 가드 문맥으로 잇지 않도록 압축 텍스트를 만듭니다."""
    parts: list[str] = []
    for line in raw.splitlines():
        compact = _normalize(line).compact
        if not compact:
            continue
        parts.append("." if _method_reclass_plugin._is_heading_line(line) else compact)
    return "".join(parts)


_NEGOTIATION_BOILERPLATE_CLAUSE = re.compile(r"협상에의한계약또는2단계경쟁입찰")
_NEGOTIATION_ATTACHMENT_LIST = re.compile(
    r"(?:^|[○◦•·ㆍ.\d])\(계약예규\)협상에의한계약체결기준(?:$|[○◦•·ㆍ\d.])"
)
_CITATION_OVERRIDABLE_BOILERPLATE_RULES = frozenset(
    {
        "N4_submission_clause",
        "negative_boilerplate_contract",
        "negative_boilerplate_documents",
    }
)
_AUTO_DRAW_BOILERPLATE = re.compile(
    r"자동으로추첨|자동추첨|추첨에의하여낙찰자|동일가격입찰.{0,60}?추첨"
)
_QUALIFICATION_LOWEST_METHOD_CITATION = re.compile(
    r"적격심사(?:에의한)?(?:최저가)?낙찰제|적격심사낙찰제"
)


def _local_compact_window(
    text: _NormalizedText, start: int, end: int, *, left: int = 60, right: int = 120
) -> str:
    compact = text.compact
    return compact[max(0, start - left) : min(len(compact), end + right)]


def _negotiation_hit_is_boilerplate(text: _NormalizedText, start: int, end: int) -> bool:
    """협상계약 음성 근거에서 빼는 상투 문단인지 봅니다."""
    around = _local_compact_window(text, start, end, left=60, right=160)
    return (
        _NEGOTIATION_BOILERPLATE_CLAUSE.search(around) is not None
        or _NEGOTIATION_ATTACHMENT_LIST.search(text.compact) is not None
    )


def _r7_quote_is_boilerplate(verdict: ReclassVerdict) -> bool:
    compact = _normalize(verdict.quote or "").compact
    return (
        _NEGOTIATION_BOILERPLATE_CLAUSE.search(compact) is not None
        or _NEGOTIATION_ATTACHMENT_LIST.search(compact) is not None
        or _AUTO_DRAW_BOILERPLATE.search(compact) is not None
    )


_EXPLICIT_CRITERIA_USAGE = re.compile(r"따라|적용|의거|의하|낙찰자로결정|낙찰자를결정|계약상대자")


def _text_has_explicit_criteria_citation(text: _NormalizedText) -> bool:
    """문단이 적격심사 기준 인용이나 적격심사 낙찰제 문장을 명시하는지 봅니다."""
    if _pps_citation_rule_keys(text) and not _pps_boilerplate_only(text):
        return True
    for standard, start, end in _standard_matches(text):
        if standard.key == "g2b_general_service":
            return True
        if "적격심사" not in (standard.name or ""):
            continue
        window = text.compact[end : end + _CITATION_VERB_WINDOW]
        if "준용" in window:
            continue
        context = text.compact[max(0, start - 40) : end + _CITATION_VERB_WINDOW]
        if _EXPLICIT_CRITERIA_USAGE.search(context) is not None:
            return True
    return _QUALIFICATION_LOWEST_METHOD_CITATION.search(text.compact) is not None


def _document_has_explicit_criteria_citation(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
) -> bool:
    return any(
        _document_kind(segment.file_name) == DOC_NOTICE
        and _text_has_explicit_criteria_citation(text)
        for segment, text in prepared
    )


def _notice_criteria_takes_precedence(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
    positives: Sequence[_Evidence],
    mixed_hits: Sequence[_Hit],
) -> bool:
    """공고문 본문이 기준을 지목하고 과업지시서만 협상을 병기한 경우인지 봅니다."""
    if not mixed_hits:
        return False
    if any(
        _document_kind(prepared[hit.segment_index][0].file_name) != DOC_TASK_SPEC
        for hit in mixed_hits
    ):
        return False
    notice_indexes = {
        index
        for index, (segment, _text) in enumerate(prepared)
        if _document_kind(segment.file_name) == DOC_NOTICE
    }
    if not any(pos.segment_index in notice_indexes for pos in positives):
        return False
    return any(
        index in notice_indexes and _text_has_explicit_criteria_citation(text)
        for index, (_segment, text) in enumerate(prepared)
    )


def _r7_fallback_guarded(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
) -> ReclassVerdict | None:
    """기준명·별표가 있는 문서의 저가 어형은 R7-1·R7-2 음성 확정에서 제외합니다."""
    verdict = _r7_fallback(prepared)
    if verdict is None:
        return None
    if (
        verdict.rule_id == R7_OTHER_METHOD_RULE_ID
        and _r7_quote_is_boilerplate(verdict)
        and _document_has_explicit_criteria_citation(prepared)
    ):
        return None
    if verdict.reason != REASON_PRICE_ONLY:
        return verdict
    if _registered_lowest_price_method():
        return verdict
    document = ".".join(_price_only_guard_text(segment.text) for segment, _text in prepared)
    if _method_reclass_plugin._PRICE_ONLY_DOCUMENT_GUARD.search(document) is not None and not any(
        _PARAGRAPH_NEGATION.search(text.compact) for _segment, text in prepared
    ):
        return None
    return verdict


def _r13_low_price_guarded(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
) -> ReclassVerdict | None:
    """같은 문단에서 심사 중인 최저가격 어형은 R13 음성 복구에서 제외합니다."""
    verdict = _r13_conditional_low_price(prepared)
    if verdict is None or verdict.reason != REASON_PRICE_ONLY:
        return verdict
    if _registered_lowest_price_method():
        return verdict
    for segment, _text in prepared:
        if segment.file_name != verdict.file_name or segment.location != verdict.location:
            continue
        if (
            _method_reclass_plugin._PRICE_ONLY_PARAGRAPH_GUARD.search(
                _price_only_guard_text(segment.text)
            )
            is not None
        ):
            return None
    return verdict


def _d3_is_method_field(compact: str, start: int) -> bool:
    return _D3_METHOD_FIELD_LABEL.search(compact[max(0, start - 18) : start]) is not None


def _d3_is_title(compact: str, start: int, end: int) -> bool:
    if start > 80:
        return False
    window_end = min(len(compact), end + 24)
    if _D3_TITLE_MARKER.search(compact[:window_end]) is None:
        return False
    local = compact[max(0, start - 16) : window_end]
    return _D3_WEAK_MARKER.search(local) is None


def _d3_match_is_explicit(rule_id: str, compact: str, match: re.Match[str]) -> bool:
    start, end = match.start(), match.end()
    if rule_id == "D3_other_method_high_score":
        local = compact[max(0, start - 16) : min(len(compact), end + 50)]
        return (
            _D3_HIGH_SCORE_WEAK.search(local) is None
            and _D3_HIGH_SCORE_VERDICT.search(local) is not None
        )
    if rule_id == "D3_other_method_two_stage":
        local = compact[max(0, start - 24) : min(len(compact), end + 24)]
        return _D3_WEAK_MARKER.search(local) is None
    return _d3_is_method_field(compact, start) or _d3_is_title(compact, start, end)


def _d3_explicit_other_method(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
) -> ReclassVerdict | None:
    """보류 문서에서 제목·입찰방법 칸이 직접 밝힌 다른 낙찰 방식만 확정합니다."""
    for segment, text in prepared:
        if _document_kind(segment.file_name) in _NON_EVIDENCE_DOCS:
            continue
        for rule_id, pattern in _D3_BODY_RULES:
            for match in pattern.finditer(text.compact):
                if not _d3_match_is_explicit(rule_id, text.compact, match):
                    continue
                return ReclassVerdict(
                    verdict=VERDICT_NOT_QUALIFICATION,
                    reason=REASON_NEGOTIATION,
                    rule_id=rule_id,
                    quote=_quote(text, match.start(), match.end()),
                    quote_basis=QUOTE_BASIS_METHOD_MENTION,
                    file_name=segment.file_name,
                    location=segment.location,
                )
    return None


def _d3_filename_other_method(
    segments: Sequence[TextSegment],
) -> ReclassVerdict | None:
    """첨부 파일명이 공고 제목으로 방식을 직접 밝힐 때만 근거로 읽습니다."""
    for segment in segments:
        compact_name = re.sub(r"\s+", "", segment.file_name)
        if _D3_FILENAME_DENY.search(compact_name) is not None:
            continue
        if _D3_TITLE_MARKER.search(compact_name) is None and "카탈로그평가서" not in compact_name:
            continue
        for rule_id, pattern in _D3_FILENAME_RULES:
            if pattern.search(compact_name) is None:
                continue
            return ReclassVerdict(
                verdict=VERDICT_NOT_QUALIFICATION,
                reason=REASON_NEGOTIATION,
                rule_id=rule_id,
                quote=segment.file_name,
                quote_basis=QUOTE_BASIS_METHOD_MENTION,
                file_name=segment.file_name,
                location=segment.location,
            )
    return None


def _instruction_conditional_p1(
    segment: TextSegment,
    text: _NormalizedText,
    evidence: _Evidence,
    facility_work: bool,
) -> bool:
    """입찰설명서·유의서의 조건부 적격심사 문형은 강한 양성에서 뺍니다."""
    if not facility_work or evidence.rule_id != "P1_lock_decision_context":
        return False
    if (
        _document_kind(segment.file_name) not in _NON_EVIDENCE_DOCS
        and "입찰설명서" not in segment.file_name
    ):
        return False
    snippet = text.compact[max(0, evidence.start - 20) : evidence.end + 20]
    return _CONDITIONAL_P1_BOILERPLATE.search(snippet) is not None


def _collect_document_evidence(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
) -> _DocumentEvidence:
    positives: list[_Evidence] = []
    negations: list[_Hit] = []
    paragraph_negations: list[_Hit] = []
    boilerplate: list[_Hit] = []
    negotiation: list[_Hit] = []
    price_only: list[_Hit] = []
    citations: list[_Hit] = []
    mentions: list[tuple[int, int, int]] = []
    texts = [text for _segment, text in prepared]
    document_cost = next(
        (cost for text in texts if (cost := _declared_cost(text.compact)) is not None),
        None,
    )
    document_low_cost_price_only = (
        document_cost is not None
        and document_cost < 50_000_000
        and any(
            _BAND_UNDER_50M.search(text.compact) is not None
            and _COST_BAND_PRICE_ONLY.search(text.compact) is not None
            for text in texts
        )
    )
    lowest_price_method = _registered_lowest_price_method()
    document_price_only_guard = (
        not lowest_price_method
        and _method_reclass_plugin._PRICE_ONLY_DOCUMENT_GUARD.search(
            ".".join(_price_only_guard_text(segment.text) for segment, _text in prepared)
        )
        is not None
        and not any(_PARAGRAPH_NEGATION.search(text.compact) for text in texts)
    )
    explicit_criteria_citation = _document_has_explicit_criteria_citation(prepared)

    facility_work = _local_facility_work_evidence(prepared)[1]
    for index, (segment, text) in enumerate(prepared):
        priority = _file_priority(segment.file_name)
        non_evidence = _document_kind(segment.file_name) in _NON_EVIDENCE_DOCS
        if non_evidence:
            # 계약일반조건·유의서 계열은 원칙적으로 근거에서 제외하되, 실제 결정
            # 문장(P1·P4·P6)이 들어 있으면 그 문장만 양성으로 인정합니다.
            positives.extend(
                evidence
                for evidence in _positive_evidence(index, text, priority, segment.text)
                if evidence.rule_id in _STRONG_DECISION_RULES
                and not _instruction_conditional_p1(segment, text, evidence, facility_work)
            )
            continue
        negation_hits = [
            hit
            for hit in _pattern_matches(text, frozenset({KIND_NEGATION}))
            if not _document_negation(text.compact, hit[1], hit[2])
            and not _bidder_scope_negation(text.compact, hit[1], hit[2])
            and not _reference_method_selection_negation(
                prepared, text, hit[1], hit[2], file_name=segment.file_name
            )
        ]
        if negation_hits:
            rule, start, end = negation_hits[0]
            negations.append(_Hit(rule.kind, rule.reason, rule.rule_id, index, start, end))
            continue
        boilerplate_hits = [
            hit
            for hit in _pattern_matches(text, frozenset({KIND_BOILERPLATE}))
            if not _document_negation(text.compact, hit[1], hit[2])
            and not (
                explicit_criteria_citation
                and hit[0].rule_id in _CITATION_OVERRIDABLE_BOILERPLATE_RULES
            )
        ]
        if boilerplate_hits:
            rule, start, end = boilerplate_hits[0]
            boilerplate.append(_Hit(rule.kind, rule.reason, rule.rule_id, index, start, end))
        standard_scopes = [
            match.span() for match in _STANDARD_SCOPE_NEGOTIATION.finditer(text.compact)
        ]
        for rule, start, end in _pattern_matches(text, frozenset({KIND_NEGOTIATION})):
            if _inside_spans(start, end, standard_scopes):
                continue
            if _negotiation_hit_is_boilerplate(text, start, end):
                continue
            negotiation.append(_Hit(rule.kind, rule.reason, rule.rule_id, index, start, end))
        paragraph_price_only_guard = (
            not lowest_price_method
            and _method_reclass_plugin._PRICE_ONLY_PARAGRAPH_GUARD.search(
                _price_only_guard_text(segment.text)
            )
            is not None
            and _PARAGRAPH_NEGATION.search(text.compact) is None
        )
        if (
            not document_price_only_guard and not paragraph_price_only_guard
        ) or _cost_band_price_only(text.compact, document_cost):
            for rule, start, end in _pattern_matches(text, frozenset({KIND_PRICE_ONLY})):
                price_only.append(_Hit(rule.kind, rule.reason, rule.rule_id, index, start, end))
        paragraph_match = _PARAGRAPH_NEGATION.search(text.compact)
        if (
            paragraph_match is not None
            and not _document_negation(text.compact, paragraph_match.start(), paragraph_match.end())
            and not _bidder_scope_negation(
                text.compact, paragraph_match.start(), paragraph_match.end()
            )
        ):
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
        segment_positives = [
            evidence
            for evidence in _positive_evidence(index, text, priority, segment.text)
            if not _instruction_conditional_p1(segment, text, evidence, facility_work)
        ]
        if _cost_band_price_only(text.compact, document_cost) or document_low_cost_price_only:
            # 비용구간 표가 가격순위·평가 생략을 지시하면 상위 구간 배점표 인용은
            # 이 공고의 방식이 아닙니다.
            segment_positives = []
        if segment_positives:
            positives.extend(segment_positives)
        elif _wide_citation_standard_matches(text):
            standard_match = min(
                _wide_citation_standard_matches(text),
                key=lambda item: (item[0].priority, item[1]),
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

    return _DocumentEvidence(
        positives=positives,
        negations=negations,
        paragraph_negations=paragraph_negations,
        boilerplate=boilerplate,
        negotiation=negotiation,
        price_only=price_only,
        citations=citations,
        mentions=mentions,
    )


def hold_review_evidence(texts: Sequence[TextSegment]) -> HoldReviewEvidence:
    """규칙 근거가 만든 표준 인용과 적격심사 언급 위치만 반환한다."""
    prepared = _dedupe_segments(texts)
    evidence = _collect_document_evidence(prepared)
    original_indexes: dict[int, int] = {}
    for index, segment in enumerate(texts):
        original_indexes.setdefault(id(segment), index)

    def original_index(prepared_index: int) -> int:
        return original_indexes[id(prepared[prepared_index][0])]

    return HoldReviewEvidence(
        citations=tuple(original_index(hit.segment_index) for hit in evidence.citations),
        mentions=tuple(original_index(item[0]) for item in evidence.mentions),
    )


def _judge_document(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
    notice_date: date | None = None,
) -> ReclassVerdict:
    """중복 제거가 끝난 문단으로 r9 까지의 규칙을 적용합니다."""
    evidence = _collect_document_evidence(prepared)
    positives = evidence.positives
    negations = evidence.negations
    paragraph_negations = evidence.paragraph_negations
    boilerplate = evidence.boilerplate
    negotiation = evidence.negotiation
    price_only = evidence.price_only
    citations = evidence.citations
    mentions = evidence.mentions
    texts = [text for _segment, text in prepared]

    def _verdict_at(
        verdict: str,
        reason: str,
        index: int,
        start: int,
        end: int,
        *,
        evidence: _Evidence | None = None,
        rule_id: str | None = None,
        kind: str = KIND_NEGOTIATION,
    ) -> ReclassVerdict:
        segment = prepared[index][0]
        text = texts[index]
        standard = evidence.standard if evidence is not None else None
        quote: str | None = _quote(text, start, end)
        quote_basis: str | None = None
        key: str | None = None
        rule_basis: str | None = None
        if verdict == VERDICT_NOT_QUALIFICATION:
            quote, quote_basis = _negative_quote(prepared, index, start, end, kind=kind)
        elif verdict == VERDICT_QUALIFICATION:
            key, rule_basis = _document_rule_key_with_basis(prepared, notice_date)
            if rule_basis is not None and rule_basis.startswith(
                _INFERRED_PPS_FACILITY_BASIS_PREFIX
            ):
                rule_id = _INFERRED_PPS_FACILITY_RULE_ID
        return ReclassVerdict(
            verdict=verdict,
            reason=reason,
            standard_name=standard.name if standard is not None else None,
            standard_issuer=standard.issuer if standard is not None else None,
            standard_ref=_standard_ref(text.display) if standard is not None else None,
            rule_key=key,
            rule_id=rule_id,
            pass_score=_pass_score(text.display),
            quote=quote,
            quote_basis=quote_basis or rule_basis,
            file_name=segment.file_name,
            location=segment.location,
        )

    def _with_document_key(verdict: ReclassVerdict) -> ReclassVerdict:
        """r7 폴백이 낸 적격 판정에도 문서 기준 키를 붙입니다.

        r7 폴백은 기준명 인용 문단을 세부유형까지 읽지 않으므로 키 없이 적격 판정만
        냅니다. 과업 목록이 단순 노무뿐인 공고(원칙 (가))에서만 `_document_rule_key` 가
        정한 키를 싣고, 기술 업무가 섞인 공고에는 키를 붙이지 않습니다.
        """
        if verdict.verdict != VERDICT_QUALIFICATION or verdict.rule_key is not None:
            return verdict
        technical, simple = _local_facility_work_evidence(prepared)
        if (
            _local_worklist_service_row(prepared, technical_work=technical, simple_work=simple)
            != "SIMPLE_LABOR"
        ):
            # 과업 목록에 기술 업무가 섞여 일반 행 키를 붙이지 못하는 경우에도, 2억원 미만
            # 두 행 동치 구간이면 어느 행을 골라도 하한율·산식이 같으므로 일반 행 키를
            # 붙이고 근거에 동치임을 남깁니다.
            remaining_key, basis = _remaining_rule_key(prepared, notice_date)
            if remaining_key is not None and basis == _REMAINING_EQUIVALENT_BASIS:
                return replace(verdict, rule_key=remaining_key, quote_basis=basis)
            return verdict
        key = _document_rule_key(prepared, notice_date)
        return replace(verdict, rule_key=key) if key is not None else verdict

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
            # 5장 2번: 공고 주어에 직접 걸린 명시 부정은 다른 문단의 양성 인용보다
            # 우선합니다. D4 보류로 남기면 실제 음성 공고가 보류로 남습니다.
            hit = negations[0]
            return _verdict_at(
                VERDICT_NOT_QUALIFICATION,
                hit.reason,
                hit.segment_index,
                hit.start,
                hit.end,
                rule_id=hit.rule_id,
                kind=hit.kind,
            )
        positive_segments = {item.segment_index for item in positives}
        mixed_hits = [hit for hit in negotiation if hit.segment_index in positive_segments]
        notice_precedence = _notice_criteria_takes_precedence(prepared, positives, mixed_hits)
        if notice_precedence:
            mixed_hits = []
        mixed_hit = mixed_hits[0] if mixed_hits else None
        if mixed_hit is not None:
            fallback = _r7_fallback_guarded(prepared)
            if fallback is not None:
                return _with_document_key(fallback)
            return _verdict_at(
                VERDICT_UNDETERMINED,
                REASON_CONFLICT,
                mixed_hit.segment_index,
                mixed_hit.start,
                mixed_hit.end,
                rule_id="D5_mixed_system",
            )
        verdict = _verdict_at(
            VERDICT_QUALIFICATION,
            best.reason,
            best.segment_index,
            best.start,
            best.end,
            evidence=best,
            rule_id=best.rule_id,
        )
        if notice_precedence:
            institution_key = _institution_registry_key(prepared, notice_date)
            if institution_key is not None:
                verdict = replace(verdict, rule_key=institution_key)
        return verdict

    if negations:
        hit = negations[0]
        return _verdict_at(
            VERDICT_NOT_QUALIFICATION,
            hit.reason,
            hit.segment_index,
            hit.start,
            hit.end,
            rule_id=hit.rule_id,
            kind=hit.kind,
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
            kind=hit.kind,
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
            kind=hit.kind,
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
            kind=hit.kind,
        )

    if citations:
        fallback = _r7_fallback_guarded(prepared)
        if fallback is not None:
            return fallback
        other_method = _d3_explicit_other_method(prepared)
        if other_method is not None:
            return other_method
        hit = citations[0]
        text = texts[hit.segment_index]
        standard = _best_standard(_wide_citation_standard_matches(text))
        rule_key = _standard_rule_key(standard, text)
        if rule_key is None and standard is not None and standard.key == "g2b_general_service":
            for other in citations[1:]:
                other_text = texts[other.segment_index]
                other_standard = _best_standard(_wide_citation_standard_matches(other_text))
                other_key = _standard_rule_key(other_standard, other_text)
                if other_key is not None:
                    rule_key = other_key
                    break
        if rule_key is None and standard is not None and standard.key == "g2b_general_service":
            document_key, _basis = _document_rule_key_with_basis(prepared, notice_date)
            rule_key = document_key
        return ReclassVerdict(
            verdict=VERDICT_UNDETERMINED,
            reason=REASON_STANDARD_ONLY,
            standard_name=standard.name if standard is not None else None,
            standard_issuer=standard.issuer if standard is not None else None,
            standard_ref=_standard_ref(text.display),
            rule_key=rule_key,
            rule_id=hit.rule_id,
            quote=_quote(text, hit.start, hit.end),
            file_name=prepared[hit.segment_index][0].file_name,
            location=prepared[hit.segment_index][0].location,
        )

    if mentions:
        fallback = _r7_fallback_guarded(prepared)
        if fallback is not None:
            return fallback
        other_method = _d3_explicit_other_method(prepared)
        if other_method is not None:
            return other_method
        index, start, end = mentions[0]
        return _verdict_at(
            VERDICT_UNDETERMINED, REASON_VAGUE, index, start, end, rule_id="D1_mention_only"
        )

    fallback = _r7_fallback_guarded(prepared)
    if fallback is not None:
        return fallback
    other_method = _d3_explicit_other_method(prepared)
    if other_method is not None:
        return other_method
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


def judge_notice_texts_engine(
    segments: Sequence[TextSegment],
    *,
    notice_date: date | None = None,
    estimated_price: int | None = None,
    registration_standard: str | None = None,
    registration_method_name: str | None = None,
    registration_lower_rate: str | Decimal | None = None,
) -> JudgeVerdict:
    """기존 판정 함수를 새 엔진 계약으로 감싸는 어댑터.

    판정은 `judge_notice_texts` 가 한 번만 계산하고, 이 함수는 결과를 `Verdict`·
    `Finding` 으로 옮기기만 합니다. 판정에 쓰이지 않는 출처 필드는 `Finding.location`
    에 그대로 실어 되돌릴 때 잃지 않게 합니다. 금액 폴백(estimated_price)과 공고 등록
    정보(registration_standard·registration_method_name)는 그대로 넘깁니다.
    """
    verdict = judge_notice_texts(
        segments,
        notice_date=notice_date,
        estimated_price=estimated_price,
        registration_standard=registration_standard,
        registration_method_name=registration_method_name,
        registration_lower_rate=registration_lower_rate,
    )
    location: dict[str, Any] = {
        "file_name": verdict.file_name,
        "location": verdict.location,
        "standard_name": verdict.standard_name,
        "standard_issuer": verdict.standard_issuer,
        "standard_ref": verdict.standard_ref,
        "rule_key": verdict.rule_key,
        "rule_id": verdict.rule_id,
        "quote_present": verdict.quote is not None,
    }
    finding = JudgeFinding(
        key=verdict.rule_id or verdict.reason,
        value=verdict.pass_score,
        unit="",
        baseline=None,
        level=verdict.verdict,
        location=location,
        quote=verdict.quote or "",
        quote_basis=verdict.quote_basis,
        rule_id=verdict.rule_id or "",
    )
    return JudgeVerdict(
        verdict=verdict.verdict,
        reason=verdict.reason,
        hits=(),
        findings=(finding,),
        evidence=None,
        version=verdict.rule_version,
    )


def reclass_verdict_from_engine(verdict: JudgeVerdict) -> ReclassVerdict:
    """새 엔진 계약 결과를 기존 `ReclassVerdict` 로 되돌립니다(파리티 시험용)."""
    if not verdict.findings:
        return ReclassVerdict(
            verdict=verdict.verdict,
            reason=verdict.reason,
            rule_version=verdict.version,
        )
    finding = verdict.findings[0]
    location = finding.location
    quote = finding.quote if location.get("quote_present", bool(finding.quote)) else None
    return ReclassVerdict(
        verdict=verdict.verdict,
        reason=verdict.reason,
        standard_name=location.get("standard_name"),
        standard_issuer=location.get("standard_issuer"),
        standard_ref=location.get("standard_ref"),
        rule_key=location.get("rule_key"),
        rule_id=location.get("rule_id", finding.rule_id or None),
        pass_score=finding.value,
        quote=quote,
        file_name=location.get("file_name"),
        location=location.get("location"),
        quote_basis=finding.quote_basis,
        rule_version=verdict.version,
    )


_method_reclass_plugin = importlib.import_module("src.app.services.judge.plugins.method_reclass")
_BAND_UNDER_100M = _method_reclass_plugin._BAND_UNDER_100M
_BAND_UNDER_50M = _method_reclass_plugin._BAND_UNDER_50M
_CITATION_VERB_WINDOW = _method_reclass_plugin._CITATION_VERB_WINDOW
_COST_BAND_PRICE_ONLY = _method_reclass_plugin._COST_BAND_PRICE_ONLY
_DECLARED_COST = _method_reclass_plugin._DECLARED_COST
_DOCUMENT_NEGATION_CONTEXT = _method_reclass_plugin._DOCUMENT_NEGATION_CONTEXT
_GRADE_A = _method_reclass_plugin._GRADE_A
_GRADE_B = _method_reclass_plugin._GRADE_B
_GRADE_C = _method_reclass_plugin._GRADE_C
_GRADE_D = _method_reclass_plugin._GRADE_D
_GRADE_E = _method_reclass_plugin._GRADE_E
_HEADING_CONTENT = _method_reclass_plugin._HEADING_CONTENT
_HEADING_DECISION_BODY = _method_reclass_plugin._HEADING_DECISION_BODY
_HEADING_DECISION_CLAUSE = _method_reclass_plugin._HEADING_DECISION_CLAUSE
_HEADING_DECISION_NOUN_ENDINGS = _method_reclass_plugin._HEADING_DECISION_NOUN_ENDINGS
_HEADING_DIRECT_NEGATION = _method_reclass_plugin._HEADING_DIRECT_NEGATION
_HEADING_LABEL_COLON = _method_reclass_plugin._HEADING_LABEL_COLON
_HEADING_LABEL_MAX_COMPACT = _method_reclass_plugin._HEADING_LABEL_MAX_COMPACT
_HEADING_MARKER = _method_reclass_plugin._HEADING_MARKER
_HEADING_MAX_COMPACT = _method_reclass_plugin._HEADING_MAX_COMPACT
_HEADING_PREDICATE = _method_reclass_plugin._HEADING_PREDICATE
_HEADING_VERBAL_ENDINGS = _method_reclass_plugin._HEADING_VERBAL_ENDINGS
_LABEL_COLON_STRIP = _method_reclass_plugin._LABEL_COLON_STRIP
_PARAGRAPH_NEGATION = _method_reclass_plugin._PARAGRAPH_NEGATION
_PREDICATE_ENDINGS = _method_reclass_plugin._PREDICATE_ENDINGS
_QUOTE_ACCEPTED_METHOD = _method_reclass_plugin._QUOTE_ACCEPTED_METHOD
_QUOTE_DECISION_VERB = _method_reclass_plugin._QUOTE_DECISION_VERB
_QUOTE_NOISE = _method_reclass_plugin._QUOTE_NOISE
_QUOTE_PARENTHESIZED = _method_reclass_plugin._QUOTE_PARENTHESIZED
_QUOTE_STRONG_METHOD = _method_reclass_plugin._QUOTE_STRONG_METHOD
_QUOTE_TITLE_ENDINGS = _method_reclass_plugin._QUOTE_TITLE_ENDINGS
_QUOTE_WEAK_METHOD = _method_reclass_plugin._QUOTE_WEAK_METHOD
_R13_DOCUMENT_GUARD = _method_reclass_plugin._R13_DOCUMENT_GUARD
_R13_LOW_PRICE_PATTERNS = _method_reclass_plugin._R13_LOW_PRICE_PATTERNS
_R13_SCREENING_EXCEPTION = _method_reclass_plugin._R13_SCREENING_EXCEPTION
_R14_CONTEXT_WINDOW = _method_reclass_plugin._R14_CONTEXT_WINDOW
_R14_CONTRACT_ARTICLE = _method_reclass_plugin._R14_CONTRACT_ARTICLE
_R14_CONTRACT_STANDARD = _method_reclass_plugin._R14_CONTRACT_STANDARD
_R14_DECISION_CONTEXT = _method_reclass_plugin._R14_DECISION_CONTEXT
_R14_LIMITED_LOW_PRICE_PATTERNS = _method_reclass_plugin._R14_LIMITED_LOW_PRICE_PATTERNS
_R14_LIMITED_PRICE_IN_ITEM = _method_reclass_plugin._R14_LIMITED_PRICE_IN_ITEM
_R14_SCORING_GUARD = _method_reclass_plugin._R14_SCORING_GUARD
_R14_SECTION_HEADING = _method_reclass_plugin._R14_SECTION_HEADING
_R7_CONTEXT = _method_reclass_plugin._R7_CONTEXT
_R7_LOW_PRICE_PATTERNS = _method_reclass_plugin._R7_LOW_PRICE_PATTERNS
_R7_OTHER_METHOD_PATTERNS = _method_reclass_plugin._R7_OTHER_METHOD_PATTERNS
_R7_QUALIFICATION_CONTEXT_PATTERNS = _method_reclass_plugin._R7_QUALIFICATION_CONTEXT_PATTERNS
_R8B1_DOCUMENT_GUARD = _method_reclass_plugin._R8B1_DOCUMENT_GUARD
_R8B1_LOW_PRICE_PATTERNS = _method_reclass_plugin._R8B1_LOW_PRICE_PATTERNS
_body_compact = _method_reclass_plugin._body_compact
_cost_band_price_only = _method_reclass_plugin._cost_band_price_only
_declared_cost = _method_reclass_plugin._declared_cost
_document_negation = _method_reclass_plugin._document_negation
_bidder_scope_negation = _method_reclass_plugin._bidder_scope_negation
_grade_quote = _method_reclass_plugin._grade_quote
_heading_only = _method_reclass_plugin._heading_only
_heading_spans = _method_reclass_plugin._heading_spans
_is_colonless_decision_heading = _method_reclass_plugin._is_colonless_decision_heading
_is_heading_line = _method_reclass_plugin._is_heading_line
_negative_quote = _method_reclass_plugin._negative_quote
_quote_title_like = _method_reclass_plugin._quote_title_like
_r13_conditional_low_price = _method_reclass_plugin._r13_conditional_low_price
_r14_contract_article_decision = _method_reclass_plugin._r14_contract_article_decision
_r14_split_citation_text = _method_reclass_plugin._r14_split_citation_text
_r14_decision_context = _method_reclass_plugin._r14_decision_context
_r14_limited_low_price = _method_reclass_plugin._r14_limited_low_price
_r7_fallback = _method_reclass_plugin._r7_fallback
_r8b1_safe_low_price = _method_reclass_plugin._r8b1_safe_low_price
_scan_method_quote = _method_reclass_plugin._scan_method_quote
_strip_parentheses = _method_reclass_plugin._strip_parentheses
R7_LOW_PRICE_RULE_ID = _method_reclass_plugin.R7_LOW_PRICE_RULE_ID
R7_OTHER_METHOD_RULE_ID = _method_reclass_plugin.R7_OTHER_METHOD_RULE_ID
R7_QUALIFICATION_CONTEXT_RULE_ID = _method_reclass_plugin.R7_QUALIFICATION_CONTEXT_RULE_ID
R8B1_LOW_PRICE_RULE_ID = _method_reclass_plugin.R8B1_LOW_PRICE_RULE_ID
R13_CONDITIONAL_LOW_PRICE_RULE_ID = _method_reclass_plugin.R13_CONDITIONAL_LOW_PRICE_RULE_ID
R14_CONTRACT_ARTICLE_RULE_ID = _method_reclass_plugin.R14_CONTRACT_ARTICLE_RULE_ID
R14_LIMITED_LOW_PRICE_RULE_ID = _method_reclass_plugin.R14_LIMITED_LOW_PRICE_RULE_ID
_ROWIMPL_EQUIVALENT_RATE_REGIONS |= _method_reclass_plugin.EQUIVALENT_ROW_EXTENDED_REGIONS
if hasattr(_method_reclass_plugin, "STANDARD_SPECS"):
    STANDARD_RULES = _standard_rules_from_specs()
    PATTERN_RULES = _pattern_rules_from_specs()
