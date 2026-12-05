"""AI 입찰 코파일럿 3단계 독소조항 규칙 스캐너.

첨부 텍스트(TextUnit)를 문장 단위로 나눠 지체상금률, 하자담보책임기간,
납기·계약기간, 일방적 과업 변경, 실적 제한을 규칙으로 찾고 법정 기준표와
비교합니다. DB·네트워크·LLM 을 쓰지 않는 순수 함수이며, 판정은 기준과의
비교만 하고 법적 효력을 단정하지 않습니다.

서비스 4개 업종(근로자파견사업, 경비업, 건물위생관리업, 직업소개사업)
과업지시서에서 자주 나오는 불리한 조항 5개는
`COPILOT_RISK_INDUSTRY_CLAUSES_ENABLED` 가 켜졌을 때만 함께 찾습니다. 정답 세트 채점 전까지 기본값은 꺼짐입니다.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from functools import lru_cache
from itertools import pairwise
from pathlib import Path
from typing import Any

import yaml

from src.app.core.config import settings
from src.app.services.attachments.extract import TextUnit
from src.app.services.judge.types import Finding as JudgeFinding
from src.app.services.judge.types import Verdict as JudgeVerdict

RULE_VERSION = "v2"
METHOD = "rule"

DELAY_PENALTY = "delay_penalty"
DEFECT_LIABILITY = "defect_liability"
PERIOD = "period"
UNILATERAL_CHANGE = "unilateral_change"
PERFORMANCE_LIMIT = "performance_limit"

CLAUSES = (
    DELAY_PENALTY,
    DEFECT_LIABILITY,
    PERIOD,
    UNILATERAL_CHANGE,
    PERFORMANCE_LIMIT,
)

# 서비스 4개 업종 과업지시서의 불리한 조항입니다. 플래그가 켜졌을 때만
# 기존 5개 조항 결과에 더해 찾습니다.
STAFF_REPLACEMENT = "staff_replacement"
UNILATERAL_TERMINATION = "unilateral_termination"
PAYMENT_DEDUCTION = "payment_deduction"
LIABILITY_SHIFT = "liability_shift"
EXTRA_COMPENSATION = "extra_compensation"

INDUSTRY_CLAUSES = (
    STAFF_REPLACEMENT,
    UNILATERAL_TERMINATION,
    PAYMENT_DEDUCTION,
    LIABILITY_SHIFT,
    EXTRA_COMPENSATION,
)

# 02 카드의 '계약 조건 정보' 구역입니다. 값과 기준만 비교하고 독소조항 건수·
# 고위험 칩·요약에는 넣지 않습니다.
INFO_CLAUSES = (
    DELAY_PENALTY,
    DEFECT_LIABILITY,
    PERIOD,
    PERFORMANCE_LIMIT,
)
# 독소조항으로 세는 조항입니다. 업체에 불리한 문구만 담습니다.
RISK_CLAUSES = (UNILATERAL_CHANGE, *INDUSTRY_CLAUSES)
CONTRACT_KINDS = ("service", "goods", "construction")
CONTRACT_SCOPES = ("national", "local")
LEVELS = ("high", "caution", "normal", "info")

DELAY_HIGH = "통상 기준보다 높음"
DELAY_NORMAL = "기준과 같음"
DELAY_LOW = "기준보다 낮음"
DELAY_NO_BASELINE = "기준 없음"
DEFECT_NO_BASELINE = "법정 기준 없음"
DEFECT_KIND_UNKNOWN = "공종별 기준 확인 필요"
PERIOD_NO_BASELINE = "자체 통계 비교는 후속"
UNILATERAL_MESSAGE = "과업 변경 문구 존재"
PERFORMANCE_MESSAGE = "실적 제한 문구 존재"
INDUSTRY_MESSAGES = {
    STAFF_REPLACEMENT: "인력 교체 요구 문구 존재",
    UNILATERAL_TERMINATION: "일방 해지 문구 존재",
    PAYMENT_DEDUCTION: "대가 삭감 문구 존재",
    LIABILITY_SHIFT: "책임 전가 문구 존재",
    EXTRA_COMPENSATION: "추가 변상 문구 존재",
}

MAX_QUOTE_LENGTH = 200
_LEVEL_RANK = {"high": 0, "caution": 1, "normal": 2, "info": 3}

# R1: 문장 종결 부호 뒤가 아닌 단일 줄바꿈은 PDF 하드랩으로 보고 공백으로 잇습니다.
_LINE_WRAP = re.compile(r"(?<![\n.!?。])\n(?!\n)")
# R3: 다른 조항의 머리글(제N조)은 문장 창을 끊는 경계로 씁니다.
_CLAUSE_HEADING = re.compile(r"^\s*제\s*\d+\s*조")
# R2: 60자 이하이고 문장 종결 부호가 없는 조항 머리글 후보입니다.
_HEADING_START = re.compile(r"^\s*(?:제\s*\d+\s*조|\[|\d+\s*\.|\(?\d+\)|[①-⑳㉑-㉟]|[-•·ㅇ○◦]\s*)")
_HEADING_NOUNS = ("해지", "교체", "배상", "위약")

# 계약 종류별 지체상금률 기준표 키. YAML 은 물품을 제조·구매 호로 적습니다.
_DELAY_KIND_KEYS = {
    "construction": "construction",
    "goods": "goods_manufacture_purchase",
    "service": "service",
}

BaselineKey = tuple[str, str, str]
Baselines = Mapping[BaselineKey, Decimal]

_DEFAULT_BASELINE_PATH = (
    Path(__file__).resolve().parents[4] / "data" / "reference" / "contract_risk_baselines.yaml"
)

_SENTENCE_BOUNDARY = re.compile(r"(?<=[.!?。])(?<![0-9]\.)\s+|\n+")
_DELAY_FRACTION = re.compile(r"(?:1\s*천\s*분의|1,?000\s*분의)\s*([0-9]+(?:\.[0-9]+)?)")
_DELAY_SLASH = re.compile(r"([0-9]+(?:\.[0-9]+)?)\s*/\s*1,?000(?![0-9])")
_DELAY_PERCENT = re.compile(r"([0-9]+(?:\.[0-9]+)?)\s*(?:%|퍼센트|프로)")
_DEFECT_YEARS = re.compile(r"([0-9]+(?:\.[0-9]+)?)\s*년")
_DEFECT_MONTHS = re.compile(r"([0-9]+(?:\.[0-9]+)?)\s*개월")
_DAY_COUNT = re.compile(r"([0-9]+)\s*일")
# 달력 날짜입니다. 날짜의 일(day)은 기간 일수로 쓰지 않습니다.
_DATE_FULL = re.compile(
    r"[0-9]{4}\s*(?:년\s*[0-9]{1,2}\s*월\s*[0-9]{1,2}\s*일"
    r"|\.\s*[0-9]{1,2}\s*\.\s*[0-9]{1,2}\s*\.?"
    r"|-\s*[0-9]{1,2}\s*-\s*[0-9]{1,2})"
)
_DATE_MONTH_DAY = re.compile(r"[0-9]{1,2}\s*월\s*[0-9]{1,2}\s*일")
# 매월 10일, 매월 1일과 15일처럼 반복되는 일(day)도 달력 날짜입니다.
_RECURRING_DAY_LIST = re.compile(
    r"(?:매월|매달)\s*(?:[0-9]{1,2}\s*일|말일)"
    r"(?:\s*(?:,|、|·|/|과|와|및)\s*(?:[0-9]{1,2}\s*일|말일))*"
)
# 월(month) 뒤에 붙은 일(day)입니다. 개월 단위 기간(1개월 30일)은 제외합니다.
_MONTH_DAY_SUFFIX = re.compile(r"(?<!개)월\s*[0-9]{1,2}\s*일")
_DATE_RANGE_TOKEN = re.compile(
    r"(?P<year>[0-9]{4})\s*(?:"
    r"년\s*(?P<ko_month>[0-9]{1,2})\s*월\s*(?P<ko_day>[0-9]{1,2})\s*일"
    r"|\.\s*(?P<dot_month>[0-9]{1,2})\s*\.\s*(?P<dot_day>[0-9]{1,2})\s*\.?"
    r"|-\s*(?P<iso_month>[0-9]{1,2})\s*-\s*(?P<iso_day>[0-9]{1,2})"
    r")"
)
_INVALID_DATE_RANGE = -1
_DATE_RANGE_SEPARATORS = ("~", "\uff5e", "\u223c")
_RECENT_YEARS = re.compile(r"최근\s*([0-9]+)\s*년")
_AMOUNT_EOK = re.compile(r"([0-9][0-9,]*(?:\.[0-9]+)?)\s*억\s*원")
_AMOUNT_MAN = re.compile(r"([0-9][0-9,]*(?:\.[0-9]+)?)\s*만\s*원")
_AMOUNT_WON = re.compile(r"([0-9][0-9,]*(?:\.[0-9]+)?)\s*원")
_PERIOD_ANCHORS = ("착수일로부터", "계약일로부터", "계약기간")
_UNILATERAL_PHRASES = ("이의를 제기할 수 없다", "추가 비용 없이")

# 법령이 이미 정한 의무를 따르는 정상 문장은 업종 조항으로 잡지 않습니다.
_LEGAL_DUTY_MARKERS = ("법령상", "법령에 따라", "근로기준법", "최저임금")
# 보험료 사후정산처럼 정상 절차인 정산·감액 문장도 대금 삭감으로 보지 않습니다.
_NORMAL_SETTLEMENT_MARKERS = ("보험료", "사후정산")

_REPLACEMENT_DUTY = ("응하여야", "응할 의무", "수용하여야")
_REPLACEMENT_STRONG = ("즉시", "이의를 제기할 수 없", "이의 없이")
_REPLACEMENT_WEAK = ("상당한 이유가 없는 한",)
# 교체 대상이 사람인지 확인합니다. 장비·소모품 교체는 인력 교체가 아닙니다.
_REPLACEMENT_PERSON = (
    "근로자",
    "인력",
    "관리원",
    "경비원",
    "종사원",
    "직원",
    "근무자",
    "인원",
    "용역수행자",
    "기술자",
    "작업자",
    "종업원",
    "적임자",
    "관리책임자",
    "감리원",
    "관계자",
    "책임자",
)
# 대체 게이트를 넓히면서 장비·휴일 대체까지 인력 교체로 읽지 않도록 막습니다.
_REPLACEMENT_FALSE_GATES = ("대체공휴일", "대체수단", "대체복무")
_REPLACEMENT_THINGS = (
    "장비",
    "공구",
    "소모품",
    "보호구",
    "시설물",
    "부품",
    "등기구",
    "필터",
    "배터리",
    "안정기",
    "복장",
)
_REPLACEMENT_REQUEST = ("요구", "요청", "지시", "투입", "충원")
_REPLACEMENT_URGENT = ("즉시", "지체 없이", "지체없이", "기한 내", "이내")
_REPLACEMENT_GATES = ("교체", "대체", "충원", "변경")

_TERMINATION_MARKERS = ("해지", "해약", "해제", "계약을 종료")
_TERMINATION_UNILATERAL = (
    "즉시 해지",
    "즉시 해제",
    "즉시 계약",
    "즉시 종료",
    "즉시 해약",
    "일방적으로",
    "사전 통지 없이",
    "별도의 통지 없이",
    "아무런 통지 없이",
    "동의 없이",
    "재량",
    "사유를 묻지",
    "통보만으로",
    "중도 계약해지",
    "중도계약해지",
    "중도 해지",
    "자동 해지",
    "계약기간 중이라도",
)
# 법정 제재·청렴 서약·최고 절차·쌍방 합의에 따른 해지는 일방 해지가 아닙니다.
_TERMINATION_EXCLUDES = (
    "부정당업자",
    "청렴",
    "조세포탈",
    "서약",
    "직접생산",
    "입찰참가자격",
    "최고",
    "허위",
    "부정한 방법",
    "불공정행위",
    "감수하겠",
    "부패",
    "담합",
    "쌍방의 합의",
    "합의로 계약을 해지",
    "합의하여 계약을 해지",
)
# 서약·감수 문구는 문장 전체가 법정 제재에 대한 약정이라 절 단위로 나누지 않습니다.
_TERMINATION_GLOBAL_EXCLUDES = ("서약", "감수하겠")
_TERMINATION_IMMUNITY = (
    "배상책임을 지지 아니",
    "배상 책임을 지지 아니",
    "배상책임을 지지 않",
    "배상 책임을 지지 않",
    "배상하지 아니",
    "손해배상을 청구할 수 없",
    "이의를 제기할 수 없",
    "책임 및 보상을 요구하지 못",
    "청구할 수 없",
    "책임을 지지 아니",
    "책임을 지지 않",
)
# R5.1: 통지·최고 절차 없이 해지와 벌점·감액·환수를 함께 붙이는 제재 조치형입니다.
_SANCTION_MARKERS = ("벌점", "감액", "환수")
_NORMAL_PROCEDURE_MARKERS = (
    "사전 통지",
    "사전통지",
    "1개월 전",
    "1개월전",
    "최고",
    "이의",
)

_DEDUCTION_AMOUNT = ("대가", "대금", "용역비", "계약금액", "기성금", "단가", "금액")
_DEDUCTION_WORDS = ("삭감", "감액", "공제", "차감")
_DEDUCTION_NO_OBJECTION = ("이의를 제기할 수 없", "이의 없이", "이의를 제기하지")
# 대금 삭감이 아닌 정상 산정·정산·법정 공제 문구입니다.
_DEDUCTION_EXCLUDES = (
    "계약보증금",
    "보험료",
    "사후정산",
    "4대보험",
    "4대 보험",
    "원천세",
    "실투입",
    "실제 투입",
    "지체상금",
    "지체배상금",
    "지연배상",
)
# 부가가치세·이윤을 빼고 계약금액을 정하는 표준 문구입니다.
_DEDUCTION_TAX_EXCLUDES = ("면세사업자", "면세자", "비영리법인", "이윤")
# 업체 귀책으로 대금을 깎는 경우에만 삭감으로 봅니다.
_DEDUCTION_FAULT = (
    "결원",
    "미투입",
    "미배치",
    "귀책",
    "민원",
    "불성실",
    "근무태도",
    "태만",
    "복무",
    "지시 불이행",
    "업무 수행 불성실",
    "목적 외",
    "벌점",
    "위반",
    "착오",
)
# 산식이 명시된 감액도 귀책 삭감으로 봅니다.
_DEDUCTION_FORMULA = ("산식", "%", "퍼센트", "일수", "1일", "점 이상", "비율", "단가")

_LIABILITY_MARKERS = (
    "불문하고",
    "불문하며",
    "원인여하",
    "원인 여하",
    "일체의 배상책임을 지지",
    "모든 배상책임을 지지",
    "어떠한 배상책임도 지지",
)
_EXTRA_COMPENSATION_MARKERS = ("추가", "별도", "부과", "부담")


def industry_clauses_enabled() -> bool:
    """업종 조항 스캔·노출 플래그입니다. 호출 시점 설정을 읽습니다."""
    return bool(settings.COPILOT_RISK_INDUSTRY_CLAUSES_ENABLED)


@dataclass(frozen=True, slots=True)
class RiskFinding:
    """규칙 스캔 결과 하나. `message` 는 화면 문구가 아니라 비교 근거 요약입니다."""

    clause: str
    value: Decimal | None
    unit: str
    baseline: Decimal | None
    level: str
    location: dict[str, Any]
    quote: str
    method: str = METHOD
    rule_version: str = RULE_VERSION
    message: str = ""


def load_baselines(path: str | Path) -> dict[BaselineKey, Decimal]:
    """기준표 YAML 을 (조항, 발주기관 유형, 계약 종류) 키의 표로 읽습니다.

    하자담보책임기간은 YAML 에 년 단위로 적혀 있으므로 개월로 환산합니다.
    """
    document = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    table: dict[BaselineKey, Decimal] = {}
    for entry in document.get("entries") or []:
        clause = str(entry["clause"])
        scope = str(entry["contract_scope"])
        kind = str(entry["contract_kind"])
        value = Decimal(str(entry["value"]))
        if clause == DEFECT_LIABILITY and str(entry.get("unit", "")) == "years":
            value *= 12
        table[(clause, scope, kind)] = value
    return table


@lru_cache(maxsize=1)
def _default_baselines() -> dict[BaselineKey, Decimal]:
    return load_baselines(_DEFAULT_BASELINE_PATH)


def scan_risks(
    units: Sequence[TextUnit],
    *,
    contract_kind: str,
    contract_scope: str,
    baselines: Baselines | None = None,
) -> list[RiskFinding]:
    """첨부 텍스트에서 독소조항 후보를 찾아 기준과 비교합니다.

    같은 조항이 서로 다른 문장에 나오면 각각 결과를 남기고, 완전히 같은
    문장이 여러 번 나오면 하나로 합칩니다.
    """
    if contract_kind not in CONTRACT_KINDS:
        raise ValueError(f"지원하지 않는 계약 종류입니다: {contract_kind}")
    if contract_scope not in CONTRACT_SCOPES:
        raise ValueError(f"지원하지 않는 발주기관 유형입니다: {contract_scope}")

    table = _default_baselines() if baselines is None else baselines
    include_industry = industry_clauses_enabled()
    findings: list[RiskFinding] = []
    seen: set[tuple[str, str]] = set()
    # R7: 업종 조항은 같은 단위 안에서 가장 높은 심각도 하나만 남깁니다.
    industry_seen: dict[tuple[str, str, int], int] = {}
    heading = ""
    for unit in units:
        text = unit.text
        if include_industry:
            text = _normalize_line_wraps(text, unit_type=str(unit.unit_type))
        sentences = _split_sentences(text)
        for index, sentence in enumerate(sentences):
            context = _sentence_window(sentences, index, heading) if include_industry else sentence
            for finding in _scan_sentence(
                sentence, context, unit, contract_kind, contract_scope, table, include_industry
            ):
                if include_industry and finding.clause in INDUSTRY_CLAUSES:
                    unit_key = (finding.clause, str(unit.unit_type), int(unit.index))
                    previous = industry_seen.get(unit_key)
                    if previous is None:
                        industry_seen[unit_key] = len(findings)
                        findings.append(finding)
                    elif _LEVEL_RANK.get(finding.level, 99) < _LEVEL_RANK.get(
                        findings[previous].level, 99
                    ):
                        findings[previous] = finding
                    continue
                key = (finding.clause, finding.quote)
                if key in seen:
                    continue
                seen.add(key)
                findings.append(finding)
        heading = _clause_heading(unit.text) if include_industry else ""
    return findings


def _normalize_line_wraps(text: str, *, unit_type: str) -> str:
    """R1. 표 셀이 아닌 단위의 하드랩 줄바꿈을 공백으로 잇습니다."""
    normalized = text.replace("\u00a0", " ")
    if unit_type == "cell":
        return normalized
    return _LINE_WRAP.sub(" ", normalized)


def _clause_heading(text: str) -> str:
    """R2. 앞 단위가 붙여 줄 조항 머리글이면 그 텍스트를 돌려줍니다."""
    stripped = text.strip()
    if not stripped or len(stripped) > 60:
        return ""
    if stripped[-1] in ".!?。":
        return ""
    if _CLAUSE_HEADING.match(stripped) or _HEADING_START.match(stripped):
        return stripped
    if stripped.endswith(_HEADING_NOUNS):
        return stripped
    return ""


def _is_clause_heading(sentence: str) -> bool:
    return _CLAUSE_HEADING.match(sentence.strip()) is not None


def _sentence_window(sentences: Sequence[str], index: int, heading: str) -> str:
    """R3. 현재 문장 앞뒤 한 문장을 이어 붙이고 머리글을 앞에 둡니다."""
    parts: list[str] = []
    if index > 0 and not _is_clause_heading(sentences[index - 1]):
        parts.append(sentences[index - 1])
    parts.append(sentences[index])
    if index + 1 < len(sentences) and not _is_clause_heading(sentences[index + 1]):
        parts.append(sentences[index + 1])
    body = ", ".join(parts)
    if heading and heading not in body:
        return f"{heading}, {body}"
    return body


def _split_sentences(text: str) -> list[str]:
    parts = _SENTENCE_BOUNDARY.split(text.replace("\u00a0", " "))
    return [part.strip() for part in parts if part.strip()]


def _split_top_level(sentence: str) -> list[str]:
    """괄호 안 쉼표는 나누지 않고 최상위 쉼표에서 절을 나눕니다."""
    parts: list[str] = []
    depth = 0
    start = 0
    for position, char in enumerate(sentence):
        if char in "([{":
            depth += 1
        elif char in ")]}":
            depth = max(0, depth - 1)
        elif char == "," and depth == 0:
            parts.append(sentence[start:position])
            start = position + 1
    parts.append(sentence[start:])
    return parts


def _strip_excluded_clauses(sentence: str) -> str:
    """R5.2. 제외어가 있는 절만 버리고 나머지 해지 절은 살립니다."""
    kept = [
        segment.strip()
        for segment in _split_top_level(sentence)
        if segment.strip() and not any(marker in segment for marker in _TERMINATION_EXCLUDES)
    ]
    return ", ".join(kept)


def _scan_sentence(
    sentence: str,
    context: str,
    unit: TextUnit,
    contract_kind: str,
    contract_scope: str,
    baselines: Baselines,
    include_industry: bool,
) -> list[RiskFinding]:
    findings: list[RiskFinding] = []
    for rule in (
        _delay_penalty,
        _defect_liability,
        _period,
        _unilateral_change,
        _performance_limit,
    ):
        finding = rule(sentence, unit, contract_kind, contract_scope, baselines)
        if finding is not None:
            findings.append(finding)
    if include_industry and not _clause_heading(sentence):
        for rule in (
            _staff_replacement,
            _unilateral_termination,
            _payment_deduction,
            _liability_shift,
            _extra_compensation,
        ):
            finding = rule(context, unit, contract_kind, contract_scope, baselines)
            if finding is not None:
                findings.append(finding)
    return findings


def _delay_penalty(
    sentence: str,
    unit: TextUnit,
    contract_kind: str,
    contract_scope: str,
    baselines: Baselines,
) -> RiskFinding | None:
    if "지체상금" not in sentence and "지연배상" not in sentence:
        return None
    value = _per_mille_rate(sentence)
    if value is None:
        return None
    baseline = baselines.get((DELAY_PENALTY, contract_scope, _DELAY_KIND_KEYS[contract_kind]))
    level, message = _compare(value, baseline)
    return _finding(
        DELAY_PENALTY,
        unit,
        sentence,
        value=value,
        unit_name="per_mille_per_day",
        baseline=baseline,
        level=level,
        message=message,
    )


def _per_mille_rate(sentence: str) -> Decimal | None:
    """1일 비율을 퍼밀(1,000분의 1)로 정규화합니다."""
    matched = _DELAY_FRACTION.search(sentence) or _DELAY_SLASH.search(sentence)
    if matched is not None:
        return _decimal(matched.group(1))
    matched = _DELAY_PERCENT.search(sentence)
    if matched is None:
        return None
    percent = _decimal(matched.group(1))
    # 일 단위 비율은 1퍼센트 미만으로 표기됩니다. 그보다 큰 값은 상한 등
    # 다른 문맥의 비율이므로 일 비율로 읽지 않습니다.
    if percent <= 0 or percent >= 1:
        return None
    return percent * 10


def _compare(value: Decimal, baseline: Decimal | None) -> tuple[str, str]:
    if baseline is None:
        return "info", DELAY_NO_BASELINE
    if value > baseline:
        return "high", DELAY_HIGH
    if value == baseline:
        return "normal", DELAY_NORMAL
    return "info", DELAY_LOW


def _defect_liability(
    sentence: str,
    unit: TextUnit,
    contract_kind: str,
    contract_scope: str,
    baselines: Baselines,
) -> RiskFinding | None:
    if "하자보수" not in sentence and "하자담보" not in sentence:
        return None
    value = _defect_months(sentence)
    if value is None:
        return None
    baseline = baselines.get((DEFECT_LIABILITY, contract_scope, contract_kind))
    message = DEFECT_KIND_UNKNOWN if contract_kind == "construction" else DEFECT_NO_BASELINE
    return _finding(
        DEFECT_LIABILITY,
        unit,
        sentence,
        value=value,
        unit_name="months",
        baseline=baseline,
        level="info",
        message=message,
    )


def _defect_months(sentence: str) -> Decimal | None:
    years = _DEFECT_YEARS.search(sentence)
    months = _DEFECT_MONTHS.search(sentence)
    if years is None and months is None:
        return None
    total = Decimal("0")
    if years is not None:
        total += _decimal(years.group(1)) * 12
    if months is not None:
        total += _decimal(months.group(1))
    return total


def _period(
    sentence: str,
    unit: TextUnit,
    contract_kind: str,
    contract_scope: str,
    baselines: Baselines,
) -> RiskFinding | None:
    if not any(anchor in sentence for anchor in _PERIOD_ANCHORS):
        return None
    range_days = _date_range_days(sentence)
    if range_days == _INVALID_DATE_RANGE:
        return None
    if range_days is not None:
        value = Decimal(range_days)
    else:
        days = _DAY_COUNT.findall(_without_dates(sentence))
        if not days:
            return None
        value = _decimal(days[-1])
    return _finding(
        PERIOD,
        unit,
        sentence,
        value=value,
        unit_name="days",
        baseline=None,
        level="info",
        message=PERIOD_NO_BASELINE,
    )


def _without_dates(sentence: str) -> str:
    """날짜 표기를 지운 문장입니다. 날짜의 일(day)을 기간 일수로 세지 않습니다."""
    without_recurring = _RECURRING_DAY_LIST.sub(" ", sentence)
    without_full = _DATE_FULL.sub(" ", without_recurring)
    without_month_day = _DATE_MONTH_DAY.sub(" ", without_full)
    return _MONTH_DAY_SUFFIX.sub(" ", without_month_day)


def _date_range_days(sentence: str) -> int | None:
    """날짜 범위의 양 끝 날짜 차이(종료일 포함)를 일수로 돌려줍니다.

    범위 표기가 없으면 None, 범위 표기가 있는데 날짜가 유효하지 않으면
    `_INVALID_DATE_RANGE` 를 돌려줍니다.
    """
    matches = list(_DATE_RANGE_TOKEN.finditer(sentence))
    for start, end in pairwise(matches):
        between = sentence[start.end() : end.start()]
        after = sentence[end.end() : end.end() + 16]
        separated = any(mark in between for mark in _DATE_RANGE_SEPARATORS)
        if "부터" in between:
            if "까지" not in after:
                continue
        elif not separated:
            continue
        begin = _parse_date(start)
        finish = _parse_date(end)
        if begin is None or finish is None or finish < begin:
            return _INVALID_DATE_RANGE
        return (finish - begin).days + 1
    return None


def _parse_date(match: re.Match[str]) -> date | None:
    groups = match.groupdict()
    year = int(groups["year"])
    for prefix in ("ko", "dot", "iso"):
        month_raw = groups[f"{prefix}_month"]
        if month_raw is None:
            continue
        try:
            return date(year, int(month_raw), int(groups[f"{prefix}_day"]))
        except ValueError:
            return None
    return None


def _unilateral_change(
    sentence: str,
    unit: TextUnit,
    contract_kind: str,
    contract_scope: str,
    baselines: Baselines,
) -> RiskFinding | None:
    if not _has_unilateral_change(sentence):
        return None
    return _finding(
        UNILATERAL_CHANGE,
        unit,
        sentence,
        value=None,
        unit_name="",
        baseline=None,
        level="caution",
        message=UNILATERAL_MESSAGE,
    )


def _has_unilateral_change(sentence: str) -> bool:
    if any(phrase in sentence for phrase in _UNILATERAL_PHRASES):
        return True
    return (
        "발주기관" in sentence
        and "필요하다고 인정" in sentence
        and "과업" in sentence
        and "변경" in sentence
    )


def _performance_limit(
    sentence: str,
    unit: TextUnit,
    contract_kind: str,
    contract_scope: str,
    baselines: Baselines,
) -> RiskFinding | None:
    if "실적" not in sentence or _RECENT_YEARS.search(sentence) is None:
        return None
    value = _amount_won(sentence)
    if value is None:
        return None
    return _finding(
        PERFORMANCE_LIMIT,
        unit,
        sentence,
        value=value,
        unit_name="krw",
        baseline=None,
        level="info",
        message=PERFORMANCE_MESSAGE,
    )


def _amount_won(sentence: str) -> Decimal | None:
    for pattern, multiplier in (
        (_AMOUNT_EOK, Decimal("100000000")),
        (_AMOUNT_MAN, Decimal("10000")),
        (_AMOUNT_WON, Decimal("1")),
    ):
        matched = pattern.search(sentence)
        if matched is not None:
            amount = _decimal(matched.group(1)) * multiplier
            if amount == amount.to_integral_value():
                amount = amount.to_integral_value()
            return amount
    return None


def _staff_replacement(
    sentence: str,
    unit: TextUnit,
    contract_kind: str,
    contract_scope: str,
    baselines: Baselines,
) -> RiskFinding | None:
    """인력 교체를 요구하고 즉시 응하도록 강제하는 문구입니다."""
    if not any(gate in sentence for gate in _REPLACEMENT_GATES):
        return None
    if any(phrase in sentence for phrase in _REPLACEMENT_FALSE_GATES):
        return None
    person = any(marker in sentence for marker in _REPLACEMENT_PERSON)
    if not person:
        return None
    if any(marker in sentence for marker in _REPLACEMENT_THINGS):
        return None
    if _has_legal_duty(sentence):
        return None
    if any(phrase in sentence for phrase in _REPLACEMENT_WEAK):
        return _industry_finding(STAFF_REPLACEMENT, unit, sentence, "info")
    requested = any(phrase in sentence for phrase in _REPLACEMENT_REQUEST)
    urgent = any(phrase in sentence for phrase in _REPLACEMENT_URGENT)
    if any(phrase in sentence for phrase in _REPLACEMENT_STRONG):
        return _industry_finding(STAFF_REPLACEMENT, unit, sentence, "caution")
    if requested:
        level = "caution" if urgent else "info"
        return _industry_finding(STAFF_REPLACEMENT, unit, sentence, level)
    if "새로운 적임자" in sentence:
        return _industry_finding(STAFF_REPLACEMENT, unit, sentence, "caution")
    return None


def _unilateral_termination(
    sentence: str,
    unit: TextUnit,
    contract_kind: str,
    contract_scope: str,
    baselines: Baselines,
) -> RiskFinding | None:
    """통지 없이 즉시 해지하거나 해지 뒤 발주기관 면책을 붙인 문구입니다."""
    if not any(marker in sentence for marker in _TERMINATION_MARKERS):
        return None
    if any(marker in sentence for marker in _TERMINATION_GLOBAL_EXCLUDES):
        return None
    text = _strip_excluded_clauses(sentence)
    if not text or not any(marker in text for marker in _TERMINATION_MARKERS):
        return None
    if _has_legal_duty(text):
        return None
    unilateral = any(marker in text for marker in _TERMINATION_UNILATERAL)
    immunity = any(marker in text for marker in _TERMINATION_IMMUNITY)
    if not unilateral and not immunity:
        sanction = any(marker in text for marker in _SANCTION_MARKERS)
        normal_procedure = any(marker in text for marker in _NORMAL_PROCEDURE_MARKERS)
        if sanction and not normal_procedure:
            return _industry_finding(UNILATERAL_TERMINATION, unit, sentence, "caution")
        return None
    level = "high" if immunity else "caution"
    return _industry_finding(UNILATERAL_TERMINATION, unit, sentence, level)


def _payment_deduction(
    sentence: str,
    unit: TextUnit,
    contract_kind: str,
    contract_scope: str,
    baselines: Baselines,
) -> RiskFinding | None:
    """귀책 대가 삭감과 이의 불가, 결원 공제 문구입니다.

    부가가치세·이윤 차감, 계약보증금 정산, 보험료 사후정산처럼 정상 절차인
    산정·감액 문장은 제외하고, 업체 귀책 사유가 함께 있는 문장만 잡습니다.
    """
    if any(marker in sentence for marker in _NORMAL_SETTLEMENT_MARKERS):
        return None
    if any(marker in sentence for marker in _DEDUCTION_EXCLUDES):
        return None
    if any(marker in sentence for marker in _DEDUCTION_TAX_EXCLUDES):
        return None
    if any(marker in sentence for marker in ("부가가치세", "부가세")) and "계약금액" in sentence:
        return None
    if not any(word in sentence for word in _DEDUCTION_AMOUNT):
        return None
    if not any(word in sentence for word in _DEDUCTION_WORDS):
        return None
    if _has_legal_duty(sentence):
        return None
    if not any(marker in sentence for marker in _DEDUCTION_FAULT) and not any(
        marker in sentence for marker in _DEDUCTION_FORMULA
    ):
        return None
    level = "high" if any(phrase in sentence for phrase in _DEDUCTION_NO_OBJECTION) else "caution"
    return _industry_finding(PAYMENT_DEDUCTION, unit, sentence, level)


def _liability_shift(
    sentence: str,
    unit: TextUnit,
    contract_kind: str,
    contract_scope: str,
    baselines: Baselines,
) -> RiskFinding | None:
    """원인을 가리지 않고 배상하게 하거나 발주기관 책임을 면제한 문구입니다."""
    if "배상" not in sentence:
        return None
    # 해지 후 면책은 발주기관 일방 해지 조항으로 판정합니다.
    if any(marker in sentence for marker in _TERMINATION_MARKERS):
        return None
    if not any(marker in sentence for marker in _LIABILITY_MARKERS):
        return None
    if _has_legal_duty(sentence):
        return None
    return _industry_finding(LIABILITY_SHIFT, unit, sentence, "high")


def _extra_compensation(
    sentence: str,
    unit: TextUnit,
    contract_kind: str,
    contract_scope: str,
    baselines: Baselines,
) -> RiskFinding | None:
    """계약보증금을 넘는 추가 변상이나 별도 위약금 문구입니다."""
    if _has_legal_duty(sentence):
        return None
    if "추가" in sentence and "변상" in sentence:
        return _industry_finding(EXTRA_COMPENSATION, unit, sentence, "caution")
    if (
        "계약보증금" in sentence
        and ("초과" in sentence or "이상" in sentence)
        and ("변상" in sentence or "배상" in sentence)
    ):
        return _industry_finding(EXTRA_COMPENSATION, unit, sentence, "caution")
    if "위약금" in sentence and any(marker in sentence for marker in _EXTRA_COMPENSATION_MARKERS):
        return _industry_finding(EXTRA_COMPENSATION, unit, sentence, "caution")
    # R4: 위약금과 같은 구조의 위약벌·벌칙금·벌과금 부과 문구입니다.
    if any(word in sentence for word in ("위약벌", "벌칙금", "벌과금")) and any(
        marker in sentence for marker in ("부과", "부담", "징수", "납부")
    ):
        return _industry_finding(EXTRA_COMPENSATION, unit, sentence, "caution")
    # R6: 용역비·계약금액을 넘는 배상금 납부는 상한 없는 변상 후보입니다.
    if (
        "초과" in sentence
        and ("배상금" in sentence or "변상" in sentence)
        and "납부" in sentence
        and ("용역비" in sentence or "계약금액" in sentence)
    ):
        return _industry_finding(EXTRA_COMPENSATION, unit, sentence, "caution")
    return None


def _has_legal_duty(sentence: str) -> bool:
    """법령상 책임을 준수한다는 정상 문장인지 확인합니다."""
    return "책임" in sentence and any(marker in sentence for marker in _LEGAL_DUTY_MARKERS)


def _industry_finding(clause: str, unit: TextUnit, sentence: str, level: str) -> RiskFinding:
    return _finding(
        clause,
        unit,
        sentence,
        value=None,
        unit_name="",
        baseline=None,
        level=level,
        message=INDUSTRY_MESSAGES[clause],
    )


def _decimal(raw: str) -> Decimal:
    return Decimal(raw.replace(",", ""))


def _finding(
    clause: str,
    unit: TextUnit,
    sentence: str,
    *,
    value: Decimal | None,
    unit_name: str,
    baseline: Decimal | None,
    level: str,
    message: str,
) -> RiskFinding:
    return RiskFinding(
        clause=clause,
        value=value,
        unit=unit_name,
        baseline=baseline,
        level=level,
        location=_location(unit),
        quote=sentence[:MAX_QUOTE_LENGTH],
        method=METHOD,
        rule_version=RULE_VERSION,
        message=message,
    )


def _location(unit: TextUnit) -> dict[str, Any]:
    location: dict[str, Any] = {
        "unit_type": str(unit.unit_type),
        "index": int(unit.index),
    }
    table_index = getattr(unit, "table_index", None)
    cell_index = getattr(unit, "cell_index", None)
    if table_index is not None:
        location["table_index"] = int(table_index)
    if cell_index is not None:
        location["cell_index"] = int(cell_index)
    return location


def scan_risks_engine(
    units: Sequence[TextUnit],
    *,
    contract_kind: str,
    contract_scope: str,
    baselines: Baselines | None = None,
) -> JudgeVerdict:
    """기존 `scan_risks` 결과를 새 엔진 계약으로 감싸는 어댑터.

    조항 판정은 `scan_risks` 가 한 번만 계산하고, 이 함수는 결과를 `Verdict`·
    `Finding` 으로 옮기기만 합니다. 조항 식별자는 `Finding.key`·`rule_id` 에 둡니다.
    """
    findings = scan_risks(
        units,
        contract_kind=contract_kind,
        contract_scope=contract_scope,
        baselines=baselines,
    )
    return JudgeVerdict(
        verdict="risk_findings" if findings else "no_risk_findings",
        reason="",
        hits=(),
        findings=tuple(
            JudgeFinding(
                key=finding.clause,
                value=finding.value,
                unit=finding.unit,
                baseline=finding.baseline,
                level=finding.level,
                location=finding.location,
                quote=finding.quote,
                quote_basis=None,
                rule_id=finding.clause,
            )
            for finding in findings
        ),
        evidence=None,
        version=RULE_VERSION,
    )


def risk_findings_from_engine(verdict: JudgeVerdict, *, contract_kind: str) -> list[RiskFinding]:
    """새 엔진 계약 결과를 기존 `RiskFinding` 목록으로 되돌립니다(파리티 시험용)."""
    return [
        RiskFinding(
            clause=finding.key,
            value=finding.value,
            unit=finding.unit,
            baseline=finding.baseline,
            level=finding.level,
            location=dict(finding.location),
            quote=finding.quote,
            method=METHOD,
            rule_version=verdict.version,
            message=_risk_message(finding.key, finding.value, finding.baseline, contract_kind),
        )
        for finding in verdict.findings
    ]


def _risk_message(
    clause: str,
    value: Decimal | None,
    baseline: Decimal | None,
    contract_kind: str,
) -> str:
    """이미 계산된 조항 결과에서 화면 비교 요약 문구를 복원합니다."""
    if clause in INDUSTRY_CLAUSES:
        return INDUSTRY_MESSAGES[clause]
    if clause == DEFECT_LIABILITY:
        return DEFECT_KIND_UNKNOWN if contract_kind == "construction" else DEFECT_NO_BASELINE
    if clause == DELAY_PENALTY:
        if not isinstance(value, Decimal):
            return ""
        return _compare(value, baseline)[1]
    if clause == PERIOD:
        return PERIOD_NO_BASELINE
    if clause == UNILATERAL_CHANGE:
        return UNILATERAL_MESSAGE
    if clause == PERFORMANCE_LIMIT:
        return PERFORMANCE_MESSAGE
    return ""
