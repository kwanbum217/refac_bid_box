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
from functools import lru_cache
from typing import Any, Protocol

from src.app.services.judge.types import Finding as JudgeFinding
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
RULE_VERSION = "r14-20261204"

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
        key="construction_engineering_qualification",
        name="건설엔지니어링 적격심사 및 협상에 의한 낙찰자 결정기준",
        issuer="국토교통부",
        rule_key=None,
        registry_source=None,
        priority=30,
        pattern=(
            r"건설엔지니어링적격심사(?:및|과|와)?협상에의한낙찰자결정기준"
            r"|건설엔지니어링적격심사(?:및|과|와)?낙찰자결정기준"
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
# r10: '부적격'의 부만 배제하고 '제2부', '10부'처럼 숫자 뒤에 붙은 편·부 번호
# 표기의 적격심사는 살립니다.
_NOT_BU_PREFIX = r"(?:(?<=\d부)|(?<!부))"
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
            _NOT_BU_PREFIX + r"적격심사[^.]{0,60}?낙찰자(?:로|를|가)?"
            r"(?:결정|선정|지정)(?!기준|방법|절차|에서|관련|예정|공고|내용|통보|서류|사항)"
            r"|낙찰자(?:로|를|가)?(?:결정|선정|지정)"
            r"(?!기준|방법|절차|에서|관련|예정|공고|내용|통보|서류|사항)[^.]{0,60}?"
            + _NOT_BU_PREFIX
            + r"적격심사"
        ),
        reason=REASON_QUALIFICATION_DECISION,
        weight=92,
    ),
    # R-13 4.2: 가격 문구가 먼저 나와도 낙찰하한율 뒤에 종합평점·낙찰자 결정이
    # 이어지면 적격심사 양성입니다. 순수 가격-only 공고에는 종합평점이 없습니다.
    PatternRule(
        rule_id="P1_lower_limit_composite_score",
        kind=KIND_POSITIVE,
        pattern=(r"낙찰하한율.{0,200}?종합평점[^.]{0,40}?(?:이상|이내)"),
        reason=REASON_QUALIFICATION_DECISION,
        weight=85,
    ),
    # 보고서 5장 6번: 배점 산식을 풀어 쓴 표현을 양성으로 인식합니다.
    PatternRule(
        rule_id="P1_scoring_formula",
        kind=KIND_POSITIVE,
        pattern=(
            r"(?:수행능력|기술능력|사업수행능력)\d{1,3}점[^.]{0,20}?입찰가격\d{1,3}점"
            r"|[Pp][Qq]평가[^.]{0,20}?가격점수"
        ),
        reason=REASON_QUANTITATIVE_SCORING,
        weight=82,
    ),
    PatternRule(
        rule_id="P1_composite_decision",
        kind=KIND_POSITIVE,
        pattern=(
            r"(?:입찰가격점수|용역수행능력점수|수행능력점수)[^.]{0,80}?"
            r"종합평점[^.]{0,30}?(?:이상|이내)[^.]{0,40}?낙찰자"
        ),
        reason=REASON_QUALIFICATION_DECISION,
        weight=83,
    ),
    # r8 재작업(리뷰 B1): 문단 경계나 날짜 마침표 때문에 "적격심사 ... 종합평점"
    # 연결이 끊긴 실제 결정 문장을 잡습니다. 예: "...적격심사(제출서류 ...)하여"
    # 문단이 끝나고 다음 문단이 "종합평점이 85점 이상인 자를 낙찰자로 결정합니다."
    # 로 시작하는 경우입니다. 종합평점 기준선과 낙찰자 결정이 함께 있을 때만
    # 인정하므로 가격-only 공고에는 걸리지 않습니다.
    PatternRule(
        rule_id="P1_composite_acceptance",
        kind=KIND_POSITIVE,
        pattern=(
            r"(?:종합평점|종합점수)[^.]{0,60}?(?:이상|이내)"
            r"[^.]{0,60}?(?:낙찰자|업체|자)[를로]?(?:결정|선정|합니다)"
        ),
        reason=REASON_QUALIFICATION_DECISION,
        weight=83,
    ),
    # r8 재작업(리뷰 B1): 종합평점 표기가 없어도 적격심사·이행능력심사 기준선
    # (85/90/95점 이상)과 낙찰자 결정이 한 문장에 있으면 실제 결정 문장입니다.
    # 날짜·소수점 안의 마침표는 문장 경계가 아니므로 통과시킵니다.
    PatternRule(
        rule_id="P1_score_threshold_decision",
        kind=KIND_POSITIVE,
        pattern=(
            r"(?:적격심사|이행능력심사)(?:[^.]|(?<=\d)\.(?=\d)){0,150}?"
            r"\d{2,3}(?:\.\d+)?점이상"
            r"(?:(?:[^.]|(?<=\d)\.(?=\d)){0,60}?"
            r"(?:낙찰자|업체|자)[를로]?(?:결정|선정|합니다)"
            r"|인자(?:다|임)?$)"
        ),
        reason=REASON_QUALIFICATION_DECISION,
        weight=82,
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
    # R-13 4.2: 소방 감리용역처럼 '사업수행능력 배점 + 종합평점'만 적고 결정 문장을
    # 생략한 공고를 가격-only 로 오판하지 않도록 양성 신호로 봅니다.
    PatternRule(
        rule_id="P5_performance_score",
        kind=KIND_POSITIVE,
        pattern=(r"사업수행능력[^.]{0,20}?배점[^.]{0,40}?종합평점[^.]{0,16}?\d{1,3}(?:\.\d+)?점"),
        reason=REASON_SCORE_TABLE,
        weight=83,
    ),
    PatternRule(
        rule_id="P5_qualification_composite",
        kind=KIND_POSITIVE,
        pattern=(
            r"사업수행능력[^.]{0,60}?종합평점[^.]{0,30}?(?:이상|이내)"
            r"[^.]{0,40}?(?:지정|선정|결정)"
        ),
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
    # R-13 4.2: '감리자 적격심사 및 지정 등' 머리글은 종합평점 문장과 떨어져 있어도
    # 적격심사로 감리자를 지정한다는 결정 신호입니다.
    PatternRule(
        rule_id="P6_qualification_designation",
        kind=KIND_POSITIVE,
        pattern=(
            r"적격심사(?:및|과|와)?(?:지정|선정)"
            r"(?!기준|방법|절차|제외|대상|서류|통보|신청)"
        ),
        reason=REASON_DESIGNATION,
        weight=85,
    ),
    PatternRule(
        rule_id="N1_explicit_negation",
        kind=KIND_NEGATION,
        pattern=(
            r"적격심사(?:는|를|가|대상|대상은|대상이)?"
            r"(?:비대상|생략|미적용|제외대상|대상아님|대상이아님|아닙니다|아님|면제|없이"
            r"|없는|없음|미실시|적용되지않|대상이아닌)"
            r"|적격심사(?:는|를|가)?(?:하지않|하지아니|실시하지않|시행하지않)"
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
            r"|입찰가격100점|가격평가100%|가격순위"
            r"|수행능력평가(?:생략|없음|미실시)"
            r"|최저가격으로입찰한(?:자|업체)"
            r"|기술제안서[^.]{0,20}?평가후최저가"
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
    r"|적용하지않|적용하지아니|실시하지않|시행하지않|없이|없는|없음|미실시|적용되지않|대상이아닌"
    r")"
)

# R7 규칙 표(보고서 표 8 rev.2). r6 보류 문서에만 적용하며, 같은 문단에 적격심사
# 문맥이 있으면 음성(R7-1·R7-2)으로 확정하지 않습니다. 문단에 양성 문맥이 하나라도
# 있으면 음성보다 먼저 양성으로 확정합니다. 기준명 단독은 양성이 아닙니다(R7-4).
_R7_CONTEXT = re.compile(r"적격심사|종합평점|통과점수|배점|평점|세부기준")

# r8(R-20): "낙찰자 결정 및 적격심사 방법" 같은 머리글만으로 양성이 되지 않게
# 합니다. 번호·기호로 시작하고 서술어 없이 끝나는 짧은 줄을 머리글로 봅니다.
# 머리글 바로 뒤 본문은 기존 문단 판정(양성·음성·보류)이 그대로 처리합니다.
_HEADING_MARKER = re.compile(
    r"^(?:\d{1,3}\s*[.)]|\d{1,3}\s|[①-⑳]|[가-힣][.)]"
    r"|[○●◦•▪■□◆◇▣▶▷※*\-])"
)
_HEADING_MAX_COMPACT = 40
# 점수 기준선·조건이 붙은 줄은 머리글이 아니라 실제 판정 문장입니다. 예:
# "4) 사업수행능력과 입찰가격의 종합평점이 90점 이상인 경우 수행기관으로 지정"
_HEADING_CONTENT = re.compile(r"\d{1,3}(?:\.\d+)?점|이상|이내|경우")
# r9: "낙찰자 선정방법 : 예정가격 최저가로 입찰한자를 낙찰자로 결정",
# "낙찰업체 결정: 예정가격이하 최저가격 입찰업체"처럼 라벨 뒤에 낙찰 방식이
# 붙은 줄은 머리글이 아니라 실제 결정 본문입니다. 줄 전체를 머리글로 지우면
# R7-1 저가 근거가 사라지므로, 결정 표현이 있으면 본문으로 판정합니다.
_HEADING_DECISION_BODY = re.compile(r"최저가|낙찰하한율|예정가격이하|최저금액")
# 콜론이 없어도 결정 표현이 명사구 제목으로 끝나지 않으면 실제 결정 본문입니다.
# 예: "가. 일반경쟁 입찰(예정가격 이하의 총액 최저가 입찰)",
# "※ 제한(지역)경쟁, 단독이행, 총액입찰, 제한적 최저가(낙찰하한율 88%)",
# "다. 낙찰자 결정은 예정가격 이하로서 최저가로 입찰한 자를 낙찰(예정)자로 결정".
# 반대로 "6. 낙찰하한율 심사 후 낙찰자 결정"처럼 '결정·선정' 명사로 끝나는
# 제목 꼴은 머리글로 남깁니다.
_HEADING_DECISION_NOUN_ENDINGS = ("결정", "선정")
# 콜론 없이도 주제·목적격 조사가 붙어 문장으로 읽히는 줄은 제목이 아닙니다.
_HEADING_DECISION_CLAUSE = re.compile(r"결정은|선정은|로서|자로")
# 다만 "적격심사미실시"처럼 직접 부정이 함께 있는 줄은 양성 근거가 될 수
# 없으므로 종전처럼 머리글로 두어 근거에서 제외합니다.
_HEADING_DIRECT_NEGATION = re.compile(r"미실시|비대상|대상아님|대상이아님|생략|없이|제외")
# "라벨 : 본문"에서 라벨은 머리글이므로 본문 근거만 인정합니다. 라벨이 짧고
# 콜론 뒤에 결정 표현이 있을 때 라벨 구간만 근거에서 제외합니다.
_HEADING_LABEL_COLON = re.compile("[:\uff1a]")
_HEADING_LABEL_MAX_COMPACT = 20
_LABEL_COLON_STRIP = ".,:;·…\"')]}>"
# r8 재작업(리뷰 B1): 머리글은 명사구입니다. 줄 안에 서술어·연결어미가 있거나
# 서술어가 명사형(함·임·됨)으로 끝나면 실제 본문 문장으로 봅니다. 예:
# "가. 적격심사대상 용역이며, ... 전자입찰로만", "2. 적격심사에 따라 낙찰자를
# 선정함", "나. 낙찰자 결정은 ... 세부기준(예규)」에 따라".
_HEADING_PREDICATE = re.compile(
    r"하며|이며|이고|하여|되어|의한|의해|따라|의거|대하여|관하여|기로"
    r"|합니다|입니다|습니다|됩니다|한다|된다|이다|아니다"
    r"|이상인|이내인|미만인|초과인|로만"
)
_HEADING_VERBAL_ENDINGS = (
    "함",
    "임",
    "됨",
    "음",
    "만",
    "까지",
    "부터",
    "따라",
    "따름",
    "의해",
    "의한",
)
_PREDICATE_ENDINGS = (
    "합니다",
    "입니다",
    "습니다",
    "됩니다",
    "한다",
    "된다",
    "이다",
    "아니다",
    "있다",
    "없다",
    "하며",
    "하고",
    "하여",
    "되어",
    "이며",
    "이고",
    "해요",
    "예요",
    "이에요",
    "세요",
    "어요",
    "아요",
    "지요",
    "네요",
)

_R7_QUALIFICATION_CONTEXT_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(pattern)
    for pattern in (
        r"적격심사[^.]{0,80}?종합평점[^.]{0,30}?(?:이상|이내)",
        r"적격심사[^.]{0,40}?세부기준[^.]{0,40}?에준",
        # Q-23 관찰: 기준명 뒤 꼬리는 서류·배점표를 단순 언급해도 양성이 됐습니다.
        # 종합평점 기준선, 낙찰자 결정, 배점과 결정이 함께 있는 문장만 인정합니다.
        r"(?:건설엔지니어링|건설기술|기술·학술|기술학술)[^.]{0,30}?적격심사"
        r"[^.]{0,40}?(?:낙찰자)?결정기준"
        r"[\s\S]{0,200}?(?:"
        r"종합평점[^.]{0,30}?(?:이상|이내)"
        r"|낙찰자(?:로|를|가)?(?:결정|선정)"
        r"(?!기준|방법|절차|에서|관련|예정|공고|내용|통보|서류|사항)"
        r"|배점[^.]{0,20}?(?:종합평점|낙찰자)"
        r")",
        r"적격심사대상(?:용역|자)?[^.]{0,80}?종합평점[^.]{0,30}?(?:이상|이내)",
    )
)

_R7_LOW_PRICE_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(pattern)
    for pattern in (
        r"낙찰하한율[^.]{0,30}?(?:최저가격|최저가)",
        r"\d{1,3}(?:\.\d+)?%이상(?:견적제출자|견적서제출자|입찰자)[^.]{0,20}?최저가",
        r"최저가견적서제출자",
        r"최저가격(?:을|으로)?(?:제출|입찰)한(?:자|업체)",
        r"최저가격(?:으로)?(?:견적서를)?제출한자",
        r"최저가격입찰서",
        r"최저가격으로제출한자",
        r"최저가로입찰한자",
        r"예정가격이하최저가격",
        r"제한적최저가",
        r"최저가입찰(?:이다|방식|제|로)",
        r"예산금액이하최저가",
        r"총액최저가",
    )
)

_R7_OTHER_METHOD_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(pattern)
    for pattern in (
        r"우선협상대상자",
        r"협상에의한(?:낙찰자|계약)",
        r"설계공모",
        r"간이공모",
        r"시장조사",
        r"취소공고",
        r"공고(?:를)?취소",
        r"등록명부공고",
        r"수행기관지정",
        r"지정및평가방법",
        r"소액수의",
    )
)

R7_LOW_PRICE_RULE_ID = "R7-1_low_price"
R7_OTHER_METHOD_RULE_ID = "R7-2_other_method"
R7_QUALIFICATION_CONTEXT_RULE_ID = "R7-3_qualification_context"

# R8-B1(2026-12-04): 보류 문서에 남은 저가 어형 가운데 조사 6.1절 표 11 에서
# 현재 qualification 반례 0건으로 확인한 다섯 어형만 넣습니다. 띄어쓰기와
# 비율 괄호 표기는 압축 텍스트에서 자동으로 흡수되므로, 단어 범위를 넓히지
# 않습니다. '예정가격 이하 최저가' 단독, '제한적 최저가' 단독처럼 반례가 많은
# 어형은 넣지 않습니다.
_R8B1_LOW_PRICE_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(pattern)
    for pattern in (
        r"낙찰하한율(?:\(\d{1,3}(?:\.\d+)?%\))?이상투찰자중(?:에서)?직상위자(?:를|가|는)?"
        r"낙찰자(?:로|를)?(?:결정|선정)",
        r"예정가격이하(?:로서|서|의)?최저가(?:격)?(?:을)?제시업체(?:를|가|는)?"
        r"(?:낙찰자(?:로|를)?(?:결정|선정)|선정)",
        r"총액-최저가",
        r"최저입찰대상자(?:를|가|는)?낙찰자(?:로|를)?(?:선정|결정)",
        r"점수가동일한경우(?:에는|에|는)?최저가공사비업체(?:로|를|가)?(?:선정|결정)",
    )
)
# 문서 단위 가드입니다. 어느 문단이든 적격심사 계열 어구가 있으면 적용하지
# 않습니다. 이 규칙은 보류로 끝난 문서에만 호출되므로 적격 확정을 뒤집지 않습니다.
_R8B1_DOCUMENT_GUARD = re.compile(r"적격심사|종합평점|통과점수|배점|평점|세부기준")
R8B1_LOW_PRICE_RULE_ID = "R8-B1_low_price_safe"

# r13(2026-12-04): r11 검수지 6장 표 2 첫 행의 조건부 후보입니다. 보류 문서에
# 남은 저가 낙찰 어형 세 갈래를 문서 단위로 좁혀 회복합니다.
#   - 예정가격 이하 ... 최저가
#   - 최저가(격)으로 입찰
#   - 최저가격 (으로) (견적서를) 제출한 자
# R8-B1 과 같은 적격심사 계열 문서 가드를 먼저 적용하고, 아래 심사 예외도 함께
# 봅니다. 이 규칙은 보류로 끝난 문서에만 호출되므로 확정 판정을 뒤집지 않습니다.
_R13_LOW_PRICE_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(pattern)
    for pattern in (
        r"예정가격이하[^.]{0,24}?최저가(?:격)?",
        r"최저가(?:격)?(?:으로|로)입찰",
        r"최저가격(?:으로)?(?:견적서를)?제출(?:한)?자",
    )
)
_R13_DOCUMENT_GUARD = _R8B1_DOCUMENT_GUARD
# 심사해 낙찰자를 정하는 문장은 점수·배점이 없어도 자격 심사 절차이므로 저가
# 낙찰 어형만으로 아님을 확정하지 않습니다. 압축 텍스트에는 공백이 없으므로
# '심사하여'와 '심사를 하여'를 모두 `심사(?:를)?하여`로 잡고, '입찰자격심사'와
# '입찰자격 심사'는 뒤따르는 낙찰자 결정 어구와 함께 걸립니다. 원문 캐시 전수
# 측정에서 반례를 막는 어구는 이 하나뿐이어서 가장 좁은 집합으로 둡니다.
_R13_SCREENING_EXCEPTION = re.compile(r"심사(?:를)?하여[^.]{0,60}?낙찰자")
R13_CONDITIONAL_LOW_PRICE_RULE_ID = "R13-1_low_price_conditional"

# r14(2026-12-04): 사용자 검수 정답에서 확인한 두 문구 유형입니다.
# (가) "국가를 당사자로 하는 계약에 관한 법률 시행령 제42조 및 조달청 일반용역
# 적격심사 세부기준"처럼 법령 조항과 적격심사 기준을 함께 인용한 항목이 낙찰자
# 결정·낙찰 방식 맥락에 있으면 적격심사로 확정합니다. 참가자격·서류 제출 맥락의
# 단순 인용은 확정하지 않습니다.
R14_CONTRACT_ARTICLE_RULE_ID = "R14-1_contract_article_decision"
_R14_CONTRACT_ARTICLE = re.compile(
    r"국가를당사자로하는계약에관한법률[「」『』\[\]()<>《》]{0,4}"
    r"(?:시행령)?[「」『』\[\]()<>《》]{0,4}제42조(?:제\d+항)?"
)
_R14_CONTRACT_STANDARD = re.compile(r"조달청(?:일반)?용역적격심사세부기준|일반용역적격심사세부기준")

# (나) "제한적 최저가(낙찰하한율)" 계열 낙찰 방식 표현입니다. 낙찰하한율 이상
# 최저가격 낙찰, 87.995% 이상 제출자 중 최저가격 낙찰, 제한적·제한 최저가 어형을
# 잡습니다. 같은 문서에 종합평점·배점·심사표 같은 적격심사 배점 신호가 있으면
# 실제 적격심사 문서일 수 있으므로 확정하지 않습니다. 기준 이름만 인용한 문장은
# 낙찰 방식이 최저가이면 배점 신호로 보지 않습니다.
R14_LIMITED_LOW_PRICE_RULE_ID = "R14-2_limited_low_price"
_R14_LIMITED_LOW_PRICE_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(pattern)
    for pattern in (
        r"제한적최저가(?:\(낙찰하한율[^)]*\))?|제한최저가(?:\(낙찰하한율[^)]*\))?",
        r"낙찰하한율(?:\(\d{1,3}(?:\.\d+)?%\))?이상.{0,40}?최저가",
        r"\d{1,3}(?:\.\d+)?%이상(?:으로)?.{0,30}?최저가격",
    )
)
_R14_SCORING_GUARD = re.compile(
    r"종합평점|통과점수|배점|평점|심사표"
    r"|\d{2,3}(?:\.\d+)?점(?:이상|이내)"
    r"|심사(?:하며|하여)[^.]{0,60}?낙찰자"
)
_R14_LIMITED_PRICE_IN_ITEM = re.compile(r"(?:낙찰하한율|%이상).{0,40}?최저가")
_R14_DECISION_CONTEXT = re.compile(
    r"낙찰자(?:의|로|를|가)?(?:결정|선정|지정)"
    r"|낙찰방법|낙찰방식"
    r"|계약상대자(?:의|로|를|가)?(?:결정|선정)"
)
_R14_SECTION_HEADING = re.compile(r"^\d{1,3}[.)]")
_R14_CONTEXT_WINDOW = 12

# 5장 1번: 기준명 안의 '협상'을 실제 협상 계약 신호로 세지 않습니다. 기준명·지침
# 머리글의 범위 문구만 골라 D5 판정 전에 제외합니다.
_STANDARD_SCOPE_NEGOTIATION = re.compile(
    r"적격심사(?:에의한)?낙찰자결정(?:과|및|와)?협상에의한계약(?:체결)?(?:에필요한)?(?:세부)?기준"
    r"|적격심사(?:및|과|와)?협상에의한낙찰자결정기준"
)

# 5장 2·3번: 서류·입찰자처럼 다른 대상에 걸린 제외는 공고 전체의 적격심사 부정이
# 아닙니다. '서류 미첨부시 적격심사 대상에서 제외(실격처리)' 유형을 걸러 냅니다.
_DOCUMENT_NEGATION_CONTEXT = re.compile(
    r"서류|미첨부|미제출|첨부하지|제출하지|신청서|증빙|평가대상"
)

# 5장 4·5번: 안전점검 비용구간 표가 실제 방식을 정하는 경우입니다. 1억원 미만은
# 사업수행능력 평가 없이 가격순위로, 5천만원 미만은 입찰가격으로만 평가합니다.
_COST_BAND_PRICE_ONLY = re.compile(
    r"사업수행능력(?:평가)?(?:없이|없음|생략)|평가없이|평가생략"
    r"|입찰가격으로만평가|가격순위"
)
_DECLARED_COST = re.compile(
    r"(?:점검비용|안전점검비용|용역비|사업비)[^0-9]{0,12}"
    r"(\d{1,3}(?:,\d{3})+|\d{4,})\s*원"
)
_BAND_UNDER_100M = re.compile(r"(?:점검비용)?1억원미만|1억미만")
_BAND_UNDER_50M = re.compile(r"\[?점검비용5천만원미만\]?")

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


def _is_colonless_decision_heading(compact: str) -> bool:
    """콜론 없는 줄이 결정 표현을 담은 명사구 머리글 꼴인지 판정합니다."""
    body = compact.rstrip(_LABEL_COLON_STRIP)
    if not body.endswith(_HEADING_DECISION_NOUN_ENDINGS):
        return False
    return _HEADING_DECISION_CLAUSE.search(body) is None


def _is_heading_line(line: str) -> bool:
    """번호·기호로 시작하는 명사구 머리글인지 판정합니다.

    서술어나 연결어미가 있는 실제 본문 문장(문단 경계 절단, 괄호 꼬리, 함·임
    어미 포함), 낙찰 방식이 붙은 "라벨 : 본문" 줄, 결정 방식을 나열한 줄은
    머리글로 보지 않습니다.
    """
    normalized = unicodedata.normalize("NFKC", line).strip()
    compact = "".join(normalized.split())
    if not compact or len(compact) > _HEADING_MAX_COMPACT:
        return False
    if _HEADING_MARKER.match(normalized) is None:
        return False
    if _HEADING_CONTENT.search(compact) is not None:
        return False
    if _label_prefix_length(compact):
        return False
    if (
        _HEADING_LABEL_COLON.search(compact) is None
        and _HEADING_DECISION_BODY.search(compact) is not None
        and _HEADING_DIRECT_NEGATION.search(compact) is None
        and not _is_colonless_decision_heading(compact)
    ):
        return False
    body = compact.rstrip(".,:;·…\"')]}>")
    if body.endswith(_PREDICATE_ENDINGS) or body.endswith("다"):
        return False
    if _HEADING_PREDICATE.search(body) is not None:
        return False
    return not body.endswith(_HEADING_VERBAL_ENDINGS)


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


def _heading_spans(raw_text: str) -> list[tuple[int, int]]:
    """머리글 줄과 라벨 구간이 차지하는 압축 텍스트 구간을 돌려줍니다."""
    spans: list[tuple[int, int]] = []
    start = 0
    for line in raw_text.splitlines():
        compact = _normalize(line).compact
        length = len(compact)
        if length:
            if _is_heading_line(line):
                spans.append((start, start + length))
            else:
                prefix = _label_prefix_length(compact)
                if prefix:
                    spans.append((start, start + prefix))
        start += length
    return spans


def _heading_only(segment_text: str, start: int, end: int) -> bool:
    """근거 구간이 머리글 줄 안에만 있으면 양성 근거로 세지 않습니다."""
    return any(
        span_start <= start and end <= span_end
        for span_start, span_end in _heading_spans(segment_text)
    )


def _body_compact(compact: str, segment_text: str) -> str:
    """머리글 줄을 지운 본문 압축 텍스트를 돌려줍니다. 위치는 보존합니다."""
    spans = _heading_spans(segment_text)
    if not spans:
        return compact
    chars = list(compact)
    for start, end in spans:
        for offset in range(start, min(end, len(chars))):
            chars[offset] = " "
    return "".join(chars)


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


def _document_negation(compact: str, start: int, end: int) -> bool:
    """서류·입찰자 등 다른 대상의 제외를 공고 전체 부정으로 읽지 않습니다."""
    phrase = compact[start:end]
    # '비대상·대상아님'은 문서가 아니라 적격심사 자체에 걸린 직접 부정입니다.
    # 문서 미첨부 문맥이 앞에 있어도 이 부정은 공고 전체 판정을 뒤집습니다.
    if "비대상" in phrase or "대상아님" in phrase or "대상이아님" in phrase:
        return False
    before = compact[max(0, start - 30) : start]
    after = compact[end : end + 20]
    return _DOCUMENT_NEGATION_CONTEXT.search(before) is not None or "실격" in after


def _declared_cost(compact: str) -> int | None:
    match = _DECLARED_COST.search(compact)
    if match is None:
        return None
    return int(match.group(1).replace(",", ""))


def _cost_band_price_only(compact: str, declared_cost: int | None = None) -> bool:
    """안전점검 비용구간이 가격순위·평가 생략을 지시하면 그 구간 방식을 따릅니다."""
    if _COST_BAND_PRICE_ONLY.search(compact) is None:
        return False
    if _BAND_UNDER_100M.search(compact) is not None:
        return True
    if _BAND_UNDER_50M.search(compact) is None:
        return False
    cost = _declared_cost(compact)
    if cost is None:
        cost = declared_cost
    return cost is not None and cost < 50_000_000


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
# 최신판을 찾아 씁니다. 레지스트리에 없는 세부유형(예: 경기 단순노무)은 추정하지 않습니다.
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
_LOCAL_SERVICE_MARKERS: tuple[tuple[str, str], ...] = (
    ("생활폐기물", "WASTE_HOUSEHOLD"),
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


_LOCAL_CITATION_VERB = re.compile(r"적용|의하|의거|따라|심사")
_SENTENCE_SPLIT = re.compile(r"(?<=[.!?。])\s+")
# '별표 1-3.'·'제5조.'·'가.' 처럼 열거 항목을 끝내는 마침표는 문장 경계가 아닙니다.
# 여기서 자르면 같은 근거 문장의 세부유형·적용 어구가 다음 문장으로 넘어갑니다.
_ENUMERATION_TAIL = re.compile(
    r"(?:별표|붙임|제)\s*\d+(?:\s*[-\u2013~]\s*\d+)?\.$|(?:^|\s)[가-하]\.$"
)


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


def _local_service_type(compact: str) -> str | None:
    """한 문장에서 시·도 별표 세부유형을 하나로 정합니다. 둘 이상이면 None 입니다."""
    if "생활폐기물" in compact:
        return "WASTE_HOUSEHOLD"
    found: list[str] = []
    for marker, service_type in _LOCAL_SERVICE_MARKERS:
        if marker in compact and service_type not in found:
            found.append(service_type)
    if len(found) == 1:
        return found[0]
    if not found and _local_general_label(compact):
        return "GENERAL"
    return None


def _local_rule_key(text: _NormalizedText) -> str | None:
    """시·도 일반용역 문장에서 그 시·도 별표 규칙 ID 를 찾습니다.

    시·도 명칭, '일반용역', 적격심사 세부기준·지침, 세부유형, '별표 n' 이 같은 문장에
    있어야 합니다. 레지스트리에 같은 시·도·세부유형 규칙이 없으면 다른 별표로
    근사하지 않고 None 입니다.
    """
    for sentence in _split_sentences(text.display):
        compact = _normalize(sentence).compact
        if not compact:
            continue
        if "적격심사" not in compact or "일반용역" not in compact:
            continue
        if "세부기준" not in compact and "세부지침" not in compact:
            continue
        if _TABLE_REF.search(compact) is None:
            continue
        if _LOCAL_CITATION_VERB.search(compact) is None:
            continue
        region_match = _LOCAL_REGION_PATTERN.search(compact)
        if region_match is None:
            continue
        service_type = _local_service_type(compact)
        if service_type is None:
            continue
        region_name = _LOCAL_REGION_ALIASES[region_match.group()]
        rule_id = _local_representative_rules().get((region_name, service_type))
        if rule_id:
            return rule_id
    return None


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


def _document_rule_key(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
) -> str | None:
    """문서 전체에서 별표를 하나로 확정합니다.

    근거 문단과 인용 문단이 다른 쪽에 있어도 같은 기준을 찾을 수 있도록 모든 문단을
    봅니다. 조달청·행안부 기준 문단은 세부유형이 다음 문단에 적히는 경우가 있어 같은
    파일의 앞뒤 문단까지 붙여 다시 봅니다. 시·도 기준은 기준 이름 자체에 붙은
    '일반용역'을 세부유형으로 오인하지 않도록 문단 안에서만 봅니다. 서로 다른
    기준·별표가 둘 이상 나오면 하나를 고르지 않고 None 입니다.
    """
    keys: list[str] = []
    for index, (_segment, text) in enumerate(prepared):
        standard = _best_standard(_standard_matches(text))
        key = _standard_rule_key(standard, text)
        if key is None:
            neighbor = _neighbor_text(prepared, index)
            if neighbor is not None:
                neighbor_standard = _best_standard(_standard_matches(neighbor))
                if (
                    neighbor_standard is not None
                    and neighbor_standard.key in _PPS_NEIGHBOR_STANDARDS
                ):
                    key = _standard_path_key(neighbor_standard, neighbor, forward_only=True)
        if key is not None and key not in keys:
            keys.append(key)
    return keys[0] if len(keys) == 1 else None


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


# 인용 등급표(감사 6.3). A=직접 부정, B=방식 문장+결정 동사, C=본문 방식 어구,
# D=제목·머리글, E=보일러플레이트. 점수가 낮을수록 좋은 인용입니다.
_GRADE_A = 0
_GRADE_B = 1
_GRADE_C = 2
_GRADE_D = 3
_GRADE_E = 4

# 계약 방식이 드러나는 어구입니다. 제목에만 있는 약한 어구(시장조사·지정공고·
# 취소공고·등록명부·재공고)는 강한 어구로 세지 않습니다.
_QUOTE_STRONG_METHOD = re.compile(
    r"수의계약|수의견적|소액수의|협상에의한|협상적격자|우선협상|최저가|추첨"
    r"|입찰취소|취소합니다|설계공모|제안공모|가격평가100|가격순위|지명경쟁"
    r"|견적제출|견적공고|전자견적|소액견적"
)
_QUOTE_WEAK_METHOD = re.compile(
    r"시장조사|수행기관|지정공고|취소공고|등록명부|모집공고|재공고|공모"
)
# 기존 인용이 이미 3.1 분류의 방식 어구를 담고 있으면 그대로 둡니다. 인용 교정은
# 근거가 전혀 없는 2.5% 만 건드립니다.
_QUOTE_ACCEPTED_METHOD = re.compile(
    r"수의계약|수의견적|소액수의|협상에의한|협상적격자|우선협상|최저가|추첨"
    r"|입찰취소|취소합니다|취소공고|재공고|설계공모|제안공모|가격평가100"
    r"|가격순위|지명경쟁|견적제출|견적공고|전자견적|소액견적|공모|지정공고"
    r"|모집공고"
)
_QUOTE_TITLE_ENDINGS = ("공고", "공지", "안내", "알림", "모집", "통보")


def _quote_title_like(quote: str) -> bool:
    """짧고 명사형 공고 제목 꼴이면 제목으로 봅니다."""
    compact = re.sub(r"\s+", "", quote).rstrip(".,:;·…\"')]}>")
    if len(compact) > 60:
        return False
    return compact.endswith(_QUOTE_TITLE_ENDINGS)


_QUOTE_DECISION_VERB = re.compile(
    r"낙찰자(?:로|를|가)?(?:결정|선정)"
    r"|낙찰(?:업체|자)(?:로|를)?(?:결정|선정)"
    r"|계약(?:상대자|대상자)(?:로|를)?(?:결정|선정)"
    r"|(?:결정|선정|지정)(?:합니다|한다|하였|됨|됩니다|되며)"
    r"|입찰(?:을)?취소(?:합니다|한다|하였|됨|공고)"
    r"|협상에의한[^.]{0,20}?체결"
    r"|지정(?:하고자|하며)"
)
# 자격·서류·안내 문장은 방식 어구가 섞여 있어도 인용으로 쓰지 않습니다.
_QUOTE_NOISE = re.compile(
    r"본점|소재지|콜센터|금품|향응|이해충돌|입찰참가자격|숙지|이의신청"
    r"|제출서류|제출기한|확인서|계약체결에필요한서류|부패|뇌물|청렴"
    r"|사업자등록증|위임장|제출부탁|제출하여야|참가자격|제출일시"
)


@dataclass(frozen=True)
class _QuoteCandidate:
    grade: int
    basis: str
    index: int
    order: int
    quote: str


_QUOTE_PARENTHESIZED = re.compile(r"\([^()]*\)")


def _strip_parentheses(compact: str) -> str:
    """괄호 안 내용을 지운 문자열을 돌려줍니다. 괄호는 겹칠 수 있습니다."""
    while True:
        stripped = _QUOTE_PARENTHESIZED.sub("", compact)
        if stripped == compact:
            return compact
        compact = stripped


def _grade_quote(quote: str | None, kind: str, heading: bool) -> tuple[int, str]:
    """인용 문자열의 근거 등급과 사유 코드를 돌려줍니다."""
    compact = re.sub(r"\s+", "", quote or "")
    if kind == KIND_BOILERPLATE:
        return _GRADE_E, QUOTE_BASIS_BOILERPLATE_ONLY
    if kind == KIND_NEGATION and compact:
        # 제목·머리글에 있어도 "적격심사 비대상" 같은 직접 부정은 A 등급입니다.
        return _GRADE_A, QUOTE_BASIS_EXPLICIT_NEGATION
    # 청렴서약문의 "입찰(수의계약 포함)"처럼 괄호 안에만 방식 어구가 있으면
    # 부적격 근거가 아니므로 방식 어구로 세지 않습니다.
    evidence = _strip_parentheses(compact)
    strong = _QUOTE_STRONG_METHOD.search(evidence) is not None
    weak = _QUOTE_WEAK_METHOD.search(evidence) is not None
    decision = _QUOTE_DECISION_VERB.search(compact) is not None
    noise = _QUOTE_NOISE.search(compact) is not None
    if noise:
        return _GRADE_E, QUOTE_BASIS_NO_EVIDENCE
    if (
        "추첨" in compact
        and re.search(r"예비가격|기초금액", compact) is not None
        and re.search(r"낙찰자|계약상대자|우선협상", compact) is None
    ):
        # 예비가격 추첨은 낙찰자 선정 방식이 아니라 가격 산정 절차입니다.
        return _GRADE_E, QUOTE_BASIS_NO_EVIDENCE
    if strong:
        grade = _GRADE_B if decision else _GRADE_C
    elif weak and decision and len(compact) <= 140:
        grade = _GRADE_B
    else:
        return _GRADE_E, QUOTE_BASIS_NO_EVIDENCE
    if heading or _quote_title_like(quote or ""):
        return _GRADE_D, QUOTE_BASIS_HEADING_ONLY
    if grade == _GRADE_B:
        return grade, QUOTE_BASIS_CONTRACT_METHOD
    return grade, QUOTE_BASIS_METHOD_MENTION


def _scan_method_quote(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
) -> _QuoteCandidate | None:
    """문서 전체에서 등급이 가장 좋은 방식 문장을 찾습니다."""
    best: _QuoteCandidate | None = None
    for index, (segment, text) in enumerate(prepared):
        priority = _file_priority(segment.file_name)
        for order, sentence in enumerate(_SENTENCE_SPLIT.split(text.display)):
            quote = sentence.strip()
            if not quote:
                continue
            grade, basis = _grade_quote(quote, KIND_NEGOTIATION, _is_heading_line(quote))
            if grade > _GRADE_C:
                continue
            candidate = _QuoteCandidate(grade, basis, index, order, quote)
            if best is None or (
                candidate.grade,
                -priority,
                candidate.index,
                candidate.order,
            ) < (
                best.grade,
                -_file_priority(prepared[best.index][0].file_name),
                best.index,
                best.order,
            ):
                best = candidate
    return best


def _negative_quote(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
    index: int,
    start: int,
    end: int,
    *,
    kind: str,
) -> tuple[str | None, str]:
    """부적격 판정의 인용을 등급표에 따라 다시 고릅니다(감사 6.3~6.5)."""
    segment, text = prepared[index]
    quote = _quote(text, start, end)
    heading = _heading_only(segment.text, start, end)
    title_like = _quote_title_like(quote or "")
    grade, basis = _grade_quote(quote, kind, heading)
    if grade <= _GRADE_C:
        return quote, basis
    # 이미 3.1 방식·부정 어구를 담은 인용은 교정 대상이 아닙니다. 다만 제목·머리글,
    # 보일러플레이트성 문장은 다시 고릅니다.
    compact = re.sub(r"\s+", "", quote or "")
    evidence = _strip_parentheses(compact)
    if (
        kind != KIND_NEGATION
        and quote
        and not heading
        and not title_like
        and _QUOTE_NOISE.search(compact) is None
        and _QUOTE_ACCEPTED_METHOD.search(evidence)
    ):
        return quote, QUOTE_BASIS_METHOD_MENTION
    best = _scan_method_quote(prepared)
    if best is not None:
        return best.quote, best.basis
    if kind == KIND_BOILERPLATE:
        return None, QUOTE_BASIS_BOILERPLATE_ONLY
    if heading:
        return None, QUOTE_BASIS_HEADING_ONLY
    return None, QUOTE_BASIS_NO_EVIDENCE


def _construction_standard_rule() -> StandardRule:
    return next(
        rule for rule in STANDARD_RULES if rule.key == "construction_engineering_qualification"
    )


def _r7_fallback(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
) -> ReclassVerdict | None:
    """r6 보류 문서에만 적용하는 r7 규칙(R7-1·R7-2·R7-3)입니다.

    문단 단위로 양성을 먼저 모으고, 양성 문단이 없을 때만 음성을 봅니다. 같은
    문단에 적격심사·배점 문맥이 있으면 저가·다른 방식으로 확정하지 않습니다.
    기준명만 있는 문단은 어느 쪽으로도 확정하지 않습니다(R7-4).
    """
    positives: list[tuple[int, int, int]] = []
    negatives: list[tuple[int, int, int, str, str]] = []
    for index, (segment, text) in enumerate(prepared):
        body = _body_compact(text.compact, segment.text)
        matched_positive = None
        for pattern in _R7_QUALIFICATION_CONTEXT_PATTERNS:
            match = pattern.search(body)
            if match is not None:
                matched_positive = (index, match.start(), match.end())
                break
        if matched_positive is not None:
            positives.append(matched_positive)
            continue
        if _R7_CONTEXT.search(body) is not None:
            continue
        for pattern in _R7_LOW_PRICE_PATTERNS:
            match = pattern.search(body)
            if match is not None:
                negatives.append(
                    (
                        index,
                        match.start(),
                        match.end(),
                        R7_LOW_PRICE_RULE_ID,
                        REASON_PRICE_ONLY,
                    )
                )
                break
        else:
            for pattern in _R7_OTHER_METHOD_PATTERNS:
                match = pattern.search(body)
                if match is not None:
                    negatives.append(
                        (
                            index,
                            match.start(),
                            match.end(),
                            R7_OTHER_METHOD_RULE_ID,
                            REASON_NEGOTIATION,
                        )
                    )
                    break

    def _negative_verdict(
        index: int, start: int, end: int, rule_id: str, reason: str
    ) -> ReclassVerdict:
        segment = prepared[index][0]
        quote, quote_basis = _negative_quote(prepared, index, start, end, kind=KIND_NEGOTIATION)
        return ReclassVerdict(
            verdict=VERDICT_NOT_QUALIFICATION,
            reason=reason,
            rule_id=rule_id,
            quote=quote,
            quote_basis=quote_basis,
            file_name=segment.file_name,
            location=segment.location,
        )

    if positives:
        index, start, end = positives[0]
        segment, text = prepared[index]
        standard = _best_standard(_standard_matches(text))
        if standard is None and "건설엔지니어링" in text.compact[start:end]:
            standard = _construction_standard_rule()
        return ReclassVerdict(
            verdict=VERDICT_QUALIFICATION,
            reason=REASON_QUALIFICATION_DECISION,
            standard_name=standard.name if standard is not None else None,
            standard_issuer=standard.issuer if standard is not None else None,
            standard_ref=_standard_ref(text.display) if standard is not None else None,
            rule_key=_standard_rule_key(standard, text),
            rule_id=R7_QUALIFICATION_CONTEXT_RULE_ID,
            pass_score=_pass_score(text.display),
            quote=_quote(text, start, end),
            file_name=segment.file_name,
            location=segment.location,
        )
    if negatives:
        index, start, end, rule_id, reason = negatives[0]
        return _negative_verdict(index, start, end, rule_id, reason)
    return None


def _r8b1_safe_low_price(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
) -> ReclassVerdict | None:
    """보류 문서에서 R8-B1 의 좁은 저가 어형 다섯 개만 아님으로 회복합니다.

    문서 어디든 적격심사 계열 어구가 있으면 적용하지 않습니다. 호출부가 보류로
    끝난 문서에만 부르므로, 이미 확정된 적격 판정을 뒤집지 않습니다.
    """
    document = "".join(text.compact for _segment, text in prepared)
    if _R8B1_DOCUMENT_GUARD.search(document) is not None:
        return None
    for segment, text in prepared:
        for pattern in _R8B1_LOW_PRICE_PATTERNS:
            match = pattern.search(text.compact)
            if match is None:
                continue
            return ReclassVerdict(
                verdict=VERDICT_NOT_QUALIFICATION,
                reason=REASON_PRICE_ONLY,
                rule_id=R8B1_LOW_PRICE_RULE_ID,
                quote=_quote(text, match.start(), match.end()),
                file_name=segment.file_name,
                location=segment.location,
            )
    return None


def _r13_conditional_low_price(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
) -> ReclassVerdict | None:
    """보류 문서에서 저가 낙찰 어형 세 갈래를 조건부로 아님으로 회복합니다.

    문서 어디든 적격심사 계열 어구가 있거나 심사로 낙찰자를 정하는 문장이
    있으면 적용하지 않습니다. 호출부가 보류로 끝난 문서에만 부르므로,
    이미 확정된 적격·비적격 판정을 뒤집지 않습니다.
    """
    document = "".join(text.compact for _segment, text in prepared)
    if _R13_DOCUMENT_GUARD.search(document) is not None:
        return None
    if _R13_SCREENING_EXCEPTION.search(document) is not None:
        return None
    for segment, text in prepared:
        body = _body_compact(text.compact, segment.text)
        for pattern in _R13_LOW_PRICE_PATTERNS:
            match = pattern.search(body)
            if match is None:
                continue
            return ReclassVerdict(
                verdict=VERDICT_NOT_QUALIFICATION,
                reason=REASON_PRICE_ONLY,
                rule_id=R13_CONDITIONAL_LOW_PRICE_RULE_ID,
                quote=_quote(text, match.start(), match.end()),
                file_name=segment.file_name,
                location=segment.location,
            )
    return None


def _r14_decision_context(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
    index: int,
) -> bool:
    """r14 항목이 낙찰자 결정·낙찰 방식 맥락에 있는지 판정합니다.

    같은 항목에 결정 표현이 있으면 참이고, 없으면 같은 파일의 앞선 항목을
    거슬러 올라가 가장 가까운 번호 절 머리글이 결정 맥락인지 봅니다. 번호 절
    머리글을 만나면 그 절 안에서만 판단하므로 입찰참가자격 절의 인용은
    확정하지 않습니다.
    """
    segment, text = prepared[index]
    if _R14_DECISION_CONTEXT.search(text.compact) is not None:
        return True
    lower = max(-1, index - _R14_CONTEXT_WINDOW - 1)
    for cursor in range(index - 1, lower, -1):
        previous_segment, previous_text = prepared[cursor]
        if previous_segment.file_name != segment.file_name:
            return False
        compact = previous_text.compact
        if _R14_SECTION_HEADING.match(compact) is not None:
            return _R14_DECISION_CONTEXT.search(compact) is not None
    return False


def _r14_contract_article_decision(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
) -> ReclassVerdict | None:
    """보류 문서에서 제42조·적격심사 기준 동시 인용을 적격심사로 회복합니다.

    법령 조항과 조달청 일반용역 적격심사 세부기준이 같은 항목에 함께 있고 그
    항목이 낙찰자 결정·낙찰 방식 맥락일 때만 확정합니다. 호출부가 보류로
    끝난 문서에만 부르므로 기존 확정 판정을 뒤집지 않습니다.
    """
    for index, (segment, text) in enumerate(prepared):
        article = _R14_CONTRACT_ARTICLE.search(text.compact)
        if article is None:
            continue
        standard = _R14_CONTRACT_STANDARD.search(text.compact)
        if standard is None:
            continue
        if not _r14_decision_context(prepared, index):
            continue
        document = " ".join(item.compact for _segment, item in prepared)
        if (
            _R14_LIMITED_PRICE_IN_ITEM.search(text.compact) is not None
            and _R14_SCORING_GUARD.search(document) is None
        ):
            # 같은 항목이 낙찰하한율 이상 최저가격 낙찰을 지시하고 배점 신호가
            # 문서에 없으면 제한적 최저가 공고이므로 기준 인용만으로 확정하지
            # 않습니다.
            continue
        matched = _best_standard(_standard_matches(text))
        start = min(article.start(), standard.start())
        end = max(article.end(), standard.end())
        return ReclassVerdict(
            verdict=VERDICT_QUALIFICATION,
            reason=REASON_QUALIFICATION_DECISION,
            standard_name=matched.name if matched is not None else None,
            standard_issuer=matched.issuer if matched is not None else None,
            standard_ref=_standard_ref(text.display) if matched is not None else None,
            rule_key=_standard_rule_key(matched, text),
            rule_id=R14_CONTRACT_ARTICLE_RULE_ID,
            pass_score=_pass_score(text.display),
            quote=_quote(text, start, end),
            file_name=segment.file_name,
            location=segment.location,
        )
    return None


def _r14_limited_low_price(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
) -> ReclassVerdict | None:
    """보류 문서에서 제한적 최저가(낙찰하한율) 낙찰 어형을 아님으로 회복합니다.

    같은 문서에 종합평점·배점 같은 적격심사 배점 신호가 있으면 실제 적격심사
    문서일 수 있으므로 적용하지 않습니다. 호출부가 보류로 끝난 문서에만
    부르므로 기존 확정 판정을 뒤집지 않습니다.
    """
    document = "".join(text.compact for _segment, text in prepared)
    if _R14_SCORING_GUARD.search(document) is not None:
        return None
    for index, (segment, text) in enumerate(prepared):
        if not _r14_decision_context(prepared, index):
            continue
        body = _body_compact(text.compact, segment.text)
        for pattern in _R14_LIMITED_LOW_PRICE_PATTERNS:
            match = pattern.search(body)
            if match is None:
                continue
            return ReclassVerdict(
                verdict=VERDICT_NOT_QUALIFICATION,
                reason=REASON_PRICE_ONLY,
                rule_id=R14_LIMITED_LOW_PRICE_RULE_ID,
                quote=_quote(text, match.start(), match.end()),
                file_name=segment.file_name,
                location=segment.location,
            )
    return None


def judge_notice_texts(segments: Sequence[TextSegment]) -> ReclassVerdict:
    """추출 문단 목록으로 정량평가(적격심사) 배점 기준 안내 여부를 판정합니다.

    적용 순서는 5.5절과 같다. 중복 문단 제거와 문서 종류 표시(1), N1 문단
    음성 확정(2), N2~N6 근거 제외(3), P1~P6 양성 판정(4), 기준명만이면
    보류(5), 텍스트 미확보·첨부 불일치 보류(6). 보류로 끝난 문서에만 R8-B1
    좁은 저가 어형 확장, r13 조건부 저가 어형 회복, r14 두 문구 유형을
    차례로 적용합니다.
    """
    prepared = _dedupe_segments(segments)
    verdict = _judge_document(prepared)
    if verdict.verdict != VERDICT_UNDETERMINED:
        return verdict
    recovered = _r8b1_safe_low_price(prepared)
    if recovered is not None:
        return recovered
    recovered = _r13_conditional_low_price(prepared)
    if recovered is not None:
        return recovered
    recovered = _r14_contract_article_decision(prepared)
    if recovered is not None:
        return recovered
    recovered = _r14_limited_low_price(prepared)
    return recovered if recovered is not None else verdict


def _judge_document(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
) -> ReclassVerdict:
    """중복 제거가 끝난 문단으로 r9 까지의 규칙을 적용합니다."""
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
            )
            continue
        negation_hits = [
            hit
            for hit in _pattern_matches(text, frozenset({KIND_NEGATION}))
            if not _document_negation(text.compact, hit[1], hit[2])
        ]
        if negation_hits:
            rule, start, end = negation_hits[0]
            negations.append(_Hit(rule.kind, rule.reason, rule.rule_id, index, start, end))
            continue
        boilerplate_hits = [
            hit
            for hit in _pattern_matches(text, frozenset({KIND_BOILERPLATE}))
            if not _document_negation(text.compact, hit[1], hit[2])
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
            negotiation.append(_Hit(rule.kind, rule.reason, rule.rule_id, index, start, end))
        for rule, start, end in _pattern_matches(text, frozenset({KIND_PRICE_ONLY})):
            price_only.append(_Hit(rule.kind, rule.reason, rule.rule_id, index, start, end))
        paragraph_match = _PARAGRAPH_NEGATION.search(text.compact)
        if paragraph_match is not None and not _document_negation(
            text.compact, paragraph_match.start(), paragraph_match.end()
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
        segment_positives = _positive_evidence(index, text, priority, segment.text)
        if _cost_band_price_only(text.compact, document_cost) or document_low_cost_price_only:
            # 비용구간 표가 가격순위·평가 생략을 지시하면 상위 구간 배점표 인용은
            # 이 공고의 방식이 아닙니다.
            segment_positives = []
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
        kind: str = KIND_NEGOTIATION,
    ) -> ReclassVerdict:
        segment = prepared[index][0]
        text = texts[index]
        standard = evidence.standard if evidence is not None else None
        quote: str | None = _quote(text, start, end)
        quote_basis: str | None = None
        if verdict == VERDICT_NOT_QUALIFICATION:
            quote, quote_basis = _negative_quote(prepared, index, start, end, kind=kind)
        return ReclassVerdict(
            verdict=verdict,
            reason=reason,
            standard_name=standard.name if standard is not None else None,
            standard_issuer=standard.issuer if standard is not None else None,
            standard_ref=_standard_ref(text.display) if standard is not None else None,
            rule_key=(_document_rule_key(prepared) if verdict == VERDICT_QUALIFICATION else None),
            rule_id=rule_id,
            pass_score=_pass_score(text.display),
            quote=quote,
            quote_basis=quote_basis,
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
        mixed_hit = next(
            (hit for hit in negotiation if hit.segment_index in positive_segments),
            None,
        )
        if mixed_hit is not None:
            fallback = _r7_fallback(prepared)
            if fallback is not None:
                return fallback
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
        fallback = _r7_fallback(prepared)
        if fallback is not None:
            return fallback
        hit = citations[0]
        text = texts[hit.segment_index]
        standard = _best_standard(_standard_matches(text))
        return ReclassVerdict(
            verdict=VERDICT_UNDETERMINED,
            reason=REASON_STANDARD_ONLY,
            standard_name=standard.name if standard is not None else None,
            standard_issuer=standard.issuer if standard is not None else None,
            standard_ref=_standard_ref(text.display),
            rule_key=_standard_rule_key(standard, text),
            rule_id=hit.rule_id,
            quote=_quote(text, hit.start, hit.end),
            file_name=prepared[hit.segment_index][0].file_name,
            location=prepared[hit.segment_index][0].location,
        )

    if mentions:
        fallback = _r7_fallback(prepared)
        if fallback is not None:
            return fallback
        index, start, end = mentions[0]
        return _verdict_at(
            VERDICT_UNDETERMINED, REASON_VAGUE, index, start, end, rule_id="D1_mention_only"
        )

    fallback = _r7_fallback(prepared)
    if fallback is not None:
        return fallback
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


def judge_notice_texts_engine(segments: Sequence[TextSegment]) -> JudgeVerdict:
    """기존 판정 함수를 새 엔진 계약으로 감싸는 어댑터.

    판정은 `judge_notice_texts` 가 한 번만 계산하고, 이 함수는 결과를 `Verdict`·
    `Finding` 으로 옮기기만 합니다. 판정에 쓰이지 않는 출처 필드는 `Finding.location`
    에 그대로 실어 되돌릴 때 잃지 않게 합니다.
    """
    verdict = judge_notice_texts(segments)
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
