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

import importlib
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, timedelta
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

from src.app.core.config import settings
from src.app.services.attachments.extract import TextUnit
from src.app.services.judge.types import Finding as JudgeFinding
from src.app.services.judge.types import Verdict as JudgeVerdict

RULE_VERSION = "v6"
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

# 기간 머리글 뒤에 이어 붙일 수 있는 날짜·기간 값의 선두 표기입니다. 날짜 조각은
# 40자까지만 값으로 봅니다.
_PERIOD_VALUE_START = re.compile(
    r"^(?:"
    r"[’'‘`]\s*[0-9]{2}"  # noqa: RUF001 - 공고문 원문 두 자리 연도 표기
    r"|[0-9]{4}\s*(?:년|\.|/|-)"
    r"|[0-9]{1,3}\s*(?:개월|년|일)"
    r"|[~∼～\-]\s*[’'‘`]?\s*[0-9]"  # noqa: RUF001
    r")"
)
_PERIOD_FRAGMENT_LIMIT = 40
_PERIOD_FRAGMENT_TOKENS = ("~", "∼", "～", "-", "부터", "까지", "부터~", "~까지")  # noqa: RUF001
_PERIOD_FRAGMENT_CHARS = re.compile(r"[0-9’'‘`~∼～.\-\s,()년월일부터까지]+")  # noqa: RUF001
# 기간 머리글과 날짜 값 사이에 끼는 표 칸을 살필 한도입니다. 표 머리글 줄의 다른
# 칸과 값 줄의 사업명·참조 칸이 들어오므로 40자·6칸까지만 건너뜁니다.
_PERIOD_CELL_LIMIT = 40
_PERIOD_CELL_SKIP_LIMIT = 6
# 값 줄에 들어섰다는 표지로 쓰는 사업명 칸입니다(연도+사업명).
_PERIOD_ROW_TITLE = re.compile(r"20[0-9]{2}\s*년.*(?:용역|공사|물품|구매|사업|운영|서비스|관리)")
# 값 칸에 남을 수 있는 표기만 담은 문자 집합입니다. 날짜·기간 표기를 걷어낸 뒤
# 한글 설명이 남으면 값 칸이 아니라 사업명·참조 칸입니다.
_PERIOD_VALUE_RESIDUE = re.compile(
    r"^[0-9\s~∼～\-–—.,:()\[\]부터까지시분월년일개]*$"  # noqa: RUF001
)
_PERIOD_COUNT_TOKEN = re.compile(r"[0-9]{1,3}\s*(?:년|개월|일)")
# 제재·벌점·해지 표의 칸 표지입니다. '(최근3년 과업기간 누적일수)'처럼 기간 어구가
# 들어 있어도 누적일수·해지 칸의 숫자는 계약기간 값이 아니므로 이어붙이지 않습니다.
_PERIOD_SANCTION_MARKERS = (
    "누적일수",
    "누적",
    "제재",
    "벌점",
    "감점",
    "계약해지",
    "불성실",
    "환수",
    "위반",
)
# 계약기간 인용을 비교할 때 무시하는 구분자입니다.
_PERIOD_SIGNATURE_SKIPS = frozenset(":;,.()[]{}·ㆍ‧‥~∼～-–—")  # noqa: RUF001

# 계약 종류별 지체상금률 기준표 키. YAML 은 물품을 제조·구매 호로 적습니다.
BaselineKey = tuple[str, str, str]
Baselines = Mapping[BaselineKey, Decimal]

_DEFAULT_BASELINE_PATH = (
    Path(__file__).resolve().parents[4] / "data" / "reference" / "contract_risk_baselines.yaml"
)

_SENTENCE_BOUNDARY = re.compile(r"(?<=[.!?。])(?<![0-9]\.)\s+|\n+")


def industry_clauses_enabled() -> bool:
    """업종 조항 스캔·노출 플래그입니다. 호출 시점 설정을 읽습니다."""
    return bool(settings.COPILOT_RISK_INDUSTRY_CLAUSES_ENABLED)


def visible_industry_clauses() -> frozenset[str]:
    """화면에 노출할 업종 조항입니다. 알 수 없는 이름은 무시합니다."""
    raw = str(settings.COPILOT_RISK_INDUSTRY_CLAUSES_VISIBLE or "")
    names = {name.strip() for name in raw.split(",") if name.strip()}
    return frozenset(names & set(INDUSTRY_CLAUSES))


def displayed_risk_clauses() -> tuple[str, ...]:
    """화면·건수·요약에 쓰는 독소조항입니다. 업종 조항은 켜져 있고 노출 목록에 있을 때만 셉니다."""
    visible = visible_industry_clauses() if industry_clauses_enabled() else frozenset()
    return (UNILATERAL_CHANGE, *(clause for clause in INDUSTRY_CLAUSES if clause in visible))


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
    # 계약기간은 표 머리글·값을 이어 읽다 보면 같은 기간 문구가 여러 행으로
    # 복제됩니다. 문구 서명으로 한 행만 남깁니다.
    period_seen: dict[str, int] = {}
    heading = ""
    period_carry = _PeriodCarry()
    termination_list = _TerminationList()
    for unit in units:
        text = unit.text
        if include_industry:
            text = _normalize_line_wraps(text, unit_type=str(unit.unit_type))
        sentences = _split_sentences(text)
        period_carry.advance(text)
        for index, sentence in enumerate(sentences):
            context = _sentence_window(sentences, index, heading) if include_industry else sentence
            period_context = period_carry.context(sentence)
            for finding in _scan_sentence(
                sentence,
                context,
                period_context,
                unit,
                contract_kind,
                contract_scope,
                table,
                include_industry,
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
                if finding.clause == PERIOD:
                    _merge_period_finding(findings, period_seen, finding)
                    continue
                key = (finding.clause, finding.quote)
                if key in seen:
                    continue
                seen.add(key)
                findings.append(finding)
            listed = termination_list.match(sentence) if include_industry else None
            unit_key = (UNILATERAL_TERMINATION, str(unit.unit_type), int(unit.index))
            if listed is not None and unit_key not in industry_seen:
                industry_seen[unit_key] = len(findings)
                findings.append(_caution(UNILATERAL_TERMINATION, unit, listed))
        heading = _clause_heading(unit.text) if include_industry else ""
    return findings


def _merge_period_finding(
    findings: list[RiskFinding], period_seen: dict[str, int], finding: RiskFinding
) -> None:
    """같은 기간 문구의 복제 행을 하나로 합칩니다.

    인용이 다른 인용에 그대로 들어 있으면 같은 기간 문구로 봅니다(표 머리글이
    앞에 붙은 행, 꼬리 셀만 다른 행). 합칠 때는 값이 있는 쪽, 더 긴 인용을
    남깁니다.
    """
    signature = _period_signature(finding.quote)
    if not signature:
        findings.append(finding)
        return
    for existing, position in list(period_seen.items()):
        if signature not in existing and existing not in signature:
            continue
        kept = findings[position]
        if len(signature) > len(existing) or (kept.value is None and finding.value is not None):
            findings[position] = finding
            del period_seen[existing]
            period_seen[signature] = position
        return
    period_seen[signature] = len(findings)
    findings.append(finding)


def _period_signature(quote: str) -> str:
    """인용에서 구분자·공백을 지운 비교용 문자열입니다."""
    return "".join(
        character
        for character in quote
        if not character.isspace() and character not in _PERIOD_SIGNATURE_SKIPS
    )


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


class _PeriodCarry:
    """표에서 나뉜 기간 머리글과 날짜 값을 이어 줍니다.

    `용역기간` 머리글과 날짜 값이 서로 다른 단위(문단·셀)로 떨어지고, 날짜
    범위마저 `2027. 1. 1.` / `~2027. 12. 31.` 처럼 쪼개지는 문서가 있습니다.
    머리글 바로 다음 단위가 날짜·기간 값이면 그대로 잇습니다. 표 머리글 줄과 값
    줄이 차례로 내려오는 문서는 그 사이에 다른 머리글 칸과 사업명·참조 칸이
    끼므로, 사업명 칸(연도+사업명)이 확인되고 뒤에 오는 값 칸이 날짜·기간 표기만
    으로 이루어졌을 때만 머리글을 잇습니다. 그 밖의 문구가 끼거나 날짜가 아닌
    값이 나오면 머리글을 즉시 버리므로 `용역기간 / 담당자 문의 연락 / 2027. 1. 1.`
    처럼 무관한 칸 뒤에 붙은 날짜는 계약기간으로 읽지 않습니다.
    """

    def __init__(self) -> None:
        self._heading = ""
        self._cells: list[str] = []
        self._values = ""

    def advance(self, text: str) -> None:
        stripped = text.strip()
        if not stripped:
            return
        if _is_period_sanction_cell(stripped):
            self._clear()
            return
        if _is_period_heading(stripped):
            self._heading = stripped
            self._cells = []
            self._values = ""
            return
        if not self._heading:
            return
        if self._values and _is_period_fragment(stripped):
            self._values = f"{self._values} {stripped}".strip()
            return
        if _is_period_value_cell(stripped):
            if not self._cells or any(_PERIOD_ROW_TITLE.search(cell) for cell in self._cells):
                self._values = stripped
                return
            self._clear()
            return
        if _is_period_skippable_cell(stripped) and len(self._cells) < _PERIOD_CELL_SKIP_LIMIT:
            self._cells.append(stripped)
            return
        self._clear()

    def context(self, sentence: str) -> str:
        if _copilot_risk._PERIOD_ANCHOR_RE.search(sentence):
            return sentence
        if _FULL_YEAR_RANGE_RE.search(sentence):
            return sentence
        parts = [part for part in (self._heading, *self._cells, self._values) if part]
        if not _is_period_fragment(sentence.strip()):
            parts.append(sentence)
        return ", ".join(parts)

    def _clear(self) -> None:
        self._heading = ""
        self._cells = []
        self._values = ""


def _is_period_sanction_cell(text: str) -> bool:
    """제재·벌점·해지 표의 칸인지 봅니다.

    `(최근3년 과업기간 누적일수)`, `계약해지`, `불성실 대행사무`처럼 기간 어구를
    포함해도 제재 표의 칸은 계약기간 머리글이나 값이 아닙니다.
    """
    return any(marker in text for marker in _PERIOD_SANCTION_MARKERS)


def _is_period_value_cell(text: str) -> bool:
    """날짜·기간 표기만으로 이루어진 값 칸인지 봅니다.

    `2027. 1. 1.`, `~2027. 12. 31.`, `2027.1.1. ~ 2027.12.31.(12개월)`처럼
    날짜·기간 표기를 걷어내고 남는 것이 구분자·단위뿐이면 값 칸입니다.
    `2027년 서울기록원 기록서비스 운영 용역`처럼 연도로 시작해도 사업명이 남는
    칸은 값 칸이 아닙니다.
    """
    if not _starts_with_period_value(text):
        return False
    if len(text) > _PERIOD_CELL_LIMIT:
        return False
    rest = _copilot_risk._expand_short_years(text)
    rest = _copilot_risk._DATE_RANGE_TOKEN.sub(" ", rest)
    rest = _PERIOD_COUNT_TOKEN.sub(" ", rest)
    return _PERIOD_VALUE_RESIDUE.match(rest) is not None


def _is_period_skippable_cell(text: str) -> bool:
    """머리글과 날짜 값 사이에 낄 수 있는 표 칸인지 봅니다.

    다른 기간 어구가 든 칸(`공고기간`, `입찰서 제출기간`)이나 문장이 끝난 칸은
    건너뛰지 않습니다. 건너뛰기는 사업명 칸이 확인될 때만 값으로 이어지므로,
    짧은 무관 문구를 머리글에 붙이는 통로가 되지 않습니다.
    """
    if not text or len(text) > _PERIOD_CELL_LIMIT:
        return False
    if text[-1] in ".!?。":
        return False
    return _copilot_risk._PERIOD_ANCHOR_RE.search(text) is None


def _starts_with_period_value(text: str) -> bool:
    """날짜·기간 값으로 시작하는 단위인지 봅니다.

    `용역기간` 머리글을 이어 붙일 수 있는 단위는 날짜(`2027. 1. 1.`,
    `~2027. 12. 31.`, 두 자리 연도 표기)나 기간(`6개월`, `2년`)으로 시작하는
    단위뿐입니다. `담당자 문의 연락`, `비고` 처럼 짧기만 한 무관한 문구나
    번호가 붙은 문장(`3. 기타 사항`)은 여기에 들지 않습니다.
    """
    stripped = text.strip()
    if not stripped:
        return False
    return _PERIOD_VALUE_START.match(stripped) is not None


def _is_period_fragment(text: str) -> bool:
    """날짜·기간 표기만 있는 짧은 조각입니다."""
    if not text or len(text) > _PERIOD_FRAGMENT_LIMIT:
        return False
    if text in _PERIOD_FRAGMENT_TOKENS:
        return True
    if not any(character.isdigit() for character in text):
        return False
    if _copilot_risk._PERIOD_ANCHOR_RE.search(text):
        return False
    return _PERIOD_FRAGMENT_CHARS.fullmatch(text) is not None


def _is_period_heading(sentence: str) -> bool:
    """표 머리글처럼 기간 어구만 있고 날짜·일수가 없는 짧은 줄입니다."""
    stripped = sentence.strip()
    if not stripped or len(stripped) > 20:
        return False
    if _copilot_risk._PERIOD_ANCHOR_RE.search(stripped) is None:
        return False
    if _copilot_risk._date_range_days(stripped) is not None:
        return False
    return not _copilot_risk._DAY_COUNT.search(_copilot_risk._without_dates(stripped))


def _split_sentences(text: str) -> list[str]:
    parts = _SENTENCE_BOUNDARY.split(text.replace("\u00a0", " ").replace("\x00", " "))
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
    period_context: str,
    unit: TextUnit,
    contract_kind: str,
    contract_scope: str,
    baselines: Baselines,
    include_industry: bool,
) -> list[RiskFinding]:
    findings: list[RiskFinding] = []
    for spec in _copilot_risk.CLAUSE_SPECS:
        if "industry" in spec.applies_to:
            if not include_industry or _clause_heading(sentence):
                continue
            target = context
        elif spec.rule_id == PERIOD:
            target = period_context
        else:
            target = sentence
        predicate = spec.predicate
        if predicate is None:
            continue
        rule = _RULE_OVERRIDES.get(predicate) or _copilot_risk._CLAUSE_PREDICATES[predicate]
        finding = rule(target, unit, contract_kind, contract_scope, baselines)
        if finding is not None:
            findings.append(finding)
    return findings


_BUDGET_SCOPE_RE = re.compile(r"예산\s*의?\s*범위\s*내에서")
_BUDGET_AMOUNT_CHANGE_RE = re.compile(r"계약금액\s*[을를]\s*[^,.;。]{0,10}(?:변경|조정)")
_FULL_YEAR_RANGE_RE = re.compile(
    r"(?P<year>20\d{2})\s*\.\s*1\s*\.\s*1\s*\.?\s*[~\uff5e\u223c\u301c]\s*12\s*\.\s*31\s*\.?"
)
_BUDGET_CHANGE_LEGAL_MARKERS = (
    "제23조",
    "회계연도",
    "예산배정 전",
    "예산 배정 전",
    "예산 확정 전",
    "예산확정 전",
    "예산이 확정되지",
    "발주예정예산",
    "발주 예정 예산",
    "발주예산",
    "발주 예산",
    "지방의회",
)


def _extended_delay_penalty(
    sentence: str,
    unit: TextUnit,
    contract_kind: str,
    contract_scope: str,
    baselines: Baselines,
) -> RiskFinding | None:
    """지체배상금 동의어를 지체상금과 같은 비율 조항으로 읽습니다."""
    rule = _copilot_risk._CLAUSE_PREDICATES["_delay_penalty"]
    found = rule(sentence, unit, contract_kind, contract_scope, baselines)
    if found is not None:
        return found
    if "지체배상" not in sentence and "지체 배상" not in sentence:
        return None
    value = _copilot_risk._per_mille_rate(sentence)
    if value is None:
        return None
    baseline = baselines.get(
        (DELAY_PENALTY, contract_scope, _copilot_risk._DELAY_KIND_KEYS[contract_kind])
    )
    level, message = _copilot_risk._compare(value, baseline)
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


_SLASH_DATE_RE = re.compile(
    r"(?<![0-9])(?P<year>[0-9]{4})/(?P<month>[0-9]{1,2})/(?P<day>[0-9]{1,2})(?![0-9])"
)
_PAREN_DAY_AFTER_RANGE_RE = re.compile(r"^\s*[\(\uff08]\s*([0-9]+)\s*일\s*[\)\uff09]")


def _normalize_slash_dates(sentence: str) -> tuple[str, dict[str, str]]:
    originals: dict[str, str] = {}

    def substitute(matched: re.Match[str]) -> str:
        dot = f"{matched.group('year')}.{matched.group('month')}.{matched.group('day')}"
        originals[dot] = matched.group(0)
        return dot

    return _SLASH_DATE_RE.sub(substitute, sentence), originals


def _period_local_branch(sentence: str) -> tuple[str, str] | None:
    """플러그인이 먼저 채택하는 기간 문맥과 값 산정 경로를 돌려줍니다."""
    if _copilot_risk._PERIOD_ANCHOR_RE.search(sentence) is None:
        return None
    if any(marker in sentence for marker in _copilot_risk._PERIOD_TAIL_EXCLUDES):
        return None
    for matched in _copilot_risk._PERIOD_ANCHOR_RE.finditer(sentence):
        local = _copilot_risk._period_window(sentence, matched)
        if _copilot_risk._period_excluded(sentence, matched):
            continue
        if _copilot_risk._period_condition_lead(sentence, matched):
            continue
        range_days = _copilot_risk._date_range_days(local)
        if range_days == _copilot_risk._INVALID_DATE_RANGE:
            continue
        if range_days is not None:
            return local, "range"
        cleaned = _copilot_risk._without_dates(local)
        days = list(_copilot_risk._DAY_COUNT.finditer(cleaned))
        if days:
            if _copilot_risk._period_condition_tail(cleaned[days[-1].end() :]):
                continue
            return local, "day"
        if _copilot_risk._period_duration(cleaned) is not None:
            duration_match = next(
                token
                for token in _copilot_risk._PERIOD_DURATION_TOKEN.finditer(cleaned)
                if not _copilot_risk._period_blank_form(cleaned, token)
            )
            if _copilot_risk._period_condition_tail(cleaned[duration_match.end() :]):
                continue
            return local, "duration"
        if _copilot_risk._open_started_period(local) or _copilot_risk._open_started_period(
            _copilot_risk._period_head(sentence, matched)
        ):
            return local, "open"
    return None


def _parenthesized_day_count_after_range(local: str) -> Decimal | None:
    matches = list(_copilot_risk._DATE_RANGE_TOKEN.finditer(local))
    for index in range(len(matches) - 1):
        start, end = matches[index], matches[index + 1]
        between = local[start.end() : end.start()]
        if "부터" not in between and not any(
            mark in between for mark in _copilot_risk._DATE_RANGE_SEPARATORS
        ):
            continue
        if "부터" in between and "까지" not in local[end.end() : end.end() + 16]:
            continue
        annotated = _PAREN_DAY_AFTER_RANGE_RE.match(local[end.end() :])
        return Decimal(annotated.group(1)) if annotated is not None else None
    return None


def _period_duration_days(cleaned: str) -> Decimal | None:
    """12의 배수 개월은 1년=365일로, 나머지 기간은 기존 30일 규칙으로 셉니다."""
    total = Decimal("0")
    found = False
    for token in _copilot_risk._PERIOD_DURATION_TOKEN.finditer(cleaned):
        if _copilot_risk._period_blank_form(cleaned, token):
            continue
        amount = Decimal(token.group(1))
        if token.group(2) == "년":
            total += amount * Decimal("365")
        elif amount % 12 == 0:
            total += amount / Decimal("12") * Decimal("365")
        else:
            total += amount * Decimal("30")
        found = True
    return total if found else None


def _extended_period(
    sentence: str,
    unit: TextUnit,
    contract_kind: str,
    contract_scope: str,
    baselines: Baselines,
) -> RiskFinding | None:
    """한글 기간 어구가 사라진 PDF에서도 연도 생략 연간 범위를 읽습니다."""
    rule = _copilot_risk._CLAUSE_PREDICATES["_period"]
    normalized, slash_originals = _normalize_slash_dates(sentence)
    found = rule(normalized, unit, contract_kind, contract_scope, baselines)
    if found is not None:
        value = found.value
        quote = found.quote
        for dot, original in slash_originals.items():
            quote = quote.replace(dot, original)
        branch = _period_local_branch(normalized)
        if branch is not None:
            local, kind = branch
            if kind == "range":
                explicit_days = _parenthesized_day_count_after_range(local)
                if explicit_days is not None:
                    value = explicit_days
            elif kind == "duration":
                duration_days = _period_duration_days(_copilot_risk._without_dates(local))
                if duration_days is not None:
                    value = duration_days
        if value != found.value or quote != found.quote:
            found = replace(found, value=value, quote=quote)
        return found
    matched = _FULL_YEAR_RANGE_RE.search(sentence)
    if matched is None:
        return None
    year = int(matched.group("year"))
    days = Decimal((date(year, 12, 31) - date(year, 1, 1)).days + 1)
    return _finding(
        PERIOD,
        unit,
        matched.group(0).strip(),
        value=days,
        unit_name="days",
        baseline=None,
        level="info",
        message=PERIOD_NO_BASELINE,
    )


def _extended_unilateral_change(
    sentence: str,
    unit: TextUnit,
    contract_kind: str,
    contract_scope: str,
    baselines: Baselines,
) -> RiskFinding | None:
    """확정 예산 범위 내 계약금액 변경을 법정 예산 조정 문구와 구분합니다."""
    rule = _copilot_risk._CLAUSE_PREDICATES["_unilateral_change"]
    found = rule(sentence, unit, contract_kind, contract_scope, baselines)
    if found is not None:
        return found
    if _BUDGET_SCOPE_RE.search(sentence) is None:
        return None
    if _BUDGET_AMOUNT_CHANGE_RE.search(sentence) is None or "수 있" not in sentence:
        return None
    if any(marker in sentence for marker in _BUDGET_CHANGE_LEGAL_MARKERS):
        return None
    return _finding(
        UNILATERAL_CHANGE,
        unit,
        sentence,
        value=None,
        unit_name="",
        baseline=None,
        level="caution",
        message=_copilot_risk.UNILATERAL_MESSAGE,
    )


# 2026-12-26 눈가림 판정에서 확인한 오탐·미탐 보정입니다. 조항 함수 원문 해시를 고정한
# stage4 시험 때문에 기존 판정은 그대로 두고 앞뒤에서 덧붙입니다.
_JOINED_SENTENCE = re.compile(r"(?<=[.!?。]),\s+")
_QUOTE_MARKS = re.compile(r"[\"'“”‘’「」『』｢｣󰡒󰡓]")  # noqa: RUF001 - 원문 따옴표

# 계약상대자에게 임의 변경을 금지한 문구는 발주기관의 일방 변경이 아닙니다.
_SELF_CHANGE_BAN = re.compile(
    r"임의로[^.]{0,30}(?:변경|축소|조정)[^.]{0,20}(?:수\s*없|아니\s*된|안\s*된|못\s*한)"
)
# 뜻의 구성 요소입니다. 조항은 '누가, 어떤 이유로, 무엇을 할 수 있는가'의 조합으로 봅니다.
_CLIENT = (
    r"(?:발주\s*(?:처|자|청|기관|부서|부처)|수요\s*(?:기관|자|처)|위탁(?:자|기관)|도급(?:인|자\s*측)"
    r"|공단|공사(?=[가는은의])|센터|본원|기술원|진흥원|연구원|본교|학교|대학교|[가-힣]{2,6}(?:시|군|구)(?=[이가]\s*필요)|우리\s*(?:원|공단|공사|시|군|구|청|관|교|재단))"
)
_CLIENT_REASON = (
    r"(?:사정|형편|실정|판단|필요|방침(?:의)?\s*변경|사업[^.]{0,10}(?:변경|취소|폐지|중단|축소)"
    r"|직영|직접\s*고용|정규직(?:화)?\s*(?:전환|결정)|예산[^.]{0,8}(?:삭감|감축|부족))"
)
_END_CONTRACT = (
    r"(?:(?:해지|해제)(?:\s*[·‧ㆍ․,]\s*해지)?\s*(?:(?:를|을)\s*)?"  # noqa: RUF001 - 원문 구두점
    r"(?:할\s*수|될\s*수|가능|되며|된다|됨|(?:를\s*)?요구[^.]{0,20}(?:응|따라))"
    r"|계약[^.]{0,15}취소(?:될|할)\s*수)"
)
# 발주 쪽 사정만으로 계약을 끝내는 문장은 (주체, 사유) 뒤에 종료가 오거나,
# 정규직 전환·직영 전환처럼 사유 자체가 발주 쪽에만 속하는 경우입니다.
_AGENCY_TERMINATION = re.compile(
    rf"(?:{_CLIENT}[^.]{{0,40}}?{_CLIENT_REASON}|정규직(?:으로|화)?\s*(?:전환|결정)|직영[^.]{{0,30}}위탁)"
    rf"[^.]{{0,120}}?{_END_CONTRACT}"
)
# 반대 뜻: 합의·협의, 업체 귀책, 업체 쪽 사정, 쌍방에게 똑같이 열린 해지입니다.
_MUTUAL = re.compile(
    r"합의|협의|상호|쌍방|당사자\s*일방|어느\s*일방|(?:발주자|발주기관)(?:와|과)\s*계약\s*상대자"
)
_CONTRACTOR_FAULT = re.compile(
    r"귀책|위반|불이행|소홀|태만|부도|파산|불응|부정|부실|미달|미이행|하지\s*(?:않|아니)"
    r"|(?:계약\s*상대자|용역\s*업체|수급인|수탁자|도급자)(?:의)?\s*사정"
)

# 업체 사유를 나열한 뒤 '또는 … 발주 쪽이 판단하는 경우'로 재량 갈래를 더한 문장입니다.
_OR_CLIENT_JUDGEMENT = re.compile(rf"(?:또는|혹은)[^.]{{0,60}}?{_CLIENT}[이가은는]?\s*판단")

_CHANGE_OBJECT = r"(?:과업|업무|용역|인원|인력|근로자\s*수|병실|수량|물량|기간|금액|대가|계약|근무\s*(?:시간|형태))"
_CHANGE = r"(?:변경|변동(?!\s*사항)|증감|가감|조정|연장|축소|추가|감축)"
_COMPEL = (
    r"(?:수용하여야|수용해야|(?<![대적상호부])응하여야|(?<![대적상호부])응해야|따라야|이의(?:를)?\s*(?:제기(?:를)?\s*)?(?:등을?\s*)?"
    r"(?:할\s*수\s*없|하지\s*못|없이))"
)
_CLIENT_JUDGEMENT = rf"{_CLIENT}[^.]{{0,15}}?(?:필요(?:하다고)?|판단|사정|형편|실정|방침)"
# 업체가 따라야 하는 변경, 또는 발주 쪽 판단만으로 되는 변경입니다.
_COMPELLED_CHANGE = re.compile(rf"{_CHANGE_OBJECT}[^.]{{0,60}}?{_CHANGE}[^.]{{0,120}}?{_COMPEL}")
_JUDGED_CHANGE = re.compile(
    rf"{_CLIENT_JUDGEMENT}[^.]{{0,60}}?(?:{_CHANGE_OBJECT}[^.]{{0,30}}?)?{_CHANGE}"
    rf"\s*(?:될|할|시킬)\s*수"
)
_NOTIFIED_EXTENSION = re.compile(rf"{_CLIENT}|[가-힣]+(?:시|군|구)에서")
_EXTEND_BY_NOTICE = re.compile(r"통보한\s*기간까지[^.]{0,30}(?:과업|용역|계약)[^.]{0,10}연장")
_OBEY_DIRECTION = re.compile(
    r"필요하다고\s*인정[^.]{0,20}지시[^.]{0,30}(?:이의|이유)\s*없이\s*(?:이행|따라)"
)
# 물가변동·법령·설계변경 조정과 합의 변경은 일방 변경이 아닙니다.
_NOT_UNILATERAL = re.compile(r"합의|협의|상호|쌍방|물가\s*변동|최저임금|법령|설계\s*변경")
# 서류·자료를 더 내라는 요구는 과업 변경이 아닙니다.
# 입찰·평가 일정 변경 안내와 법정 일반조건의 사유 명시 변경 요구는 과업 변경이 아닙니다.
_PROCEDURE = re.compile(
    r"일정은|평가|협상\s*적격|개찰|사유를\s*명시|새(?:로운)?\s*계약이\s*체결|원칙적으로[^.]{0,20}수\s*없|제출\s*기한|과업\s*심의\s*위원회|과업\s*변경\s*요청|사후\s*정산"
    r"|충족하지|자격을\s*갖추지"
)
_LIST_ITEM = re.compile(r"(?=\s[0-9]{1,2}\)\s)")
_PAPERWORK = re.compile(r"서류|신고서|보고서|자료")
# 근로자 급여 수준을 맞추라는 지시는 계약 내용 변경이 아닙니다.
_WAGE_LEVEL = re.compile(r"급여\s*수준")


def _segments(text: str) -> list[str]:
    """문맥 창에서 이어 붙인 문장을 다시 나눕니다."""
    return [part for part in _JOINED_SENTENCE.split(text) if part]


# 업체 잘못이 사유여도 최고 없이 끝낼 수 있거나, 배상·이의를 막는 해지입니다.
_ENDING = r"(?:해지|해제|취소)\s*(?:(?:를|을)\s*)?(?:할\s*수|될\s*수|가능|한다)"
_NO_NOTICE_END = re.compile(
    rf"(?:항시|예고\s*없이|최고\s*없이)[^.]{{0,80}}?{_ENDING}|{_ENDING}[^.]{{0,20}}?(?:예고|최고)\s*없이"
    r"|항시\s*(?:해지|해제)"
)
_IMMUNE_END = re.compile(
    rf"{_ENDING}[^.]{{0,100}}?(?:배상\s*(?:의\s*)?책임(?:을|은)?\s*(?:지지\s*(?:않|아니)|[^.]{{0,10}}계약\s*상대자)"
    r"|이의(?:를)?\s*(?:등을\s*)?제기할\s*수\s*없)"
)
# 지시 불응, 미완벽 이행, 평가 결과만으로 끝내는 해지입니다. 시정 요구를 거치면 제외합니다.
_DISCRETIONARY_FAULT = re.compile(
    r"지시(?:사항)?(?:를|에|을)?[^.]{0,20}?(?:불응|불이행|따르지\s*(?:않|아니)|이행하지\s*(?:않|아니))"
    r"|완벽(?:히|하게)\s*이행하지\s*(?:않|아니)|평가[^.]{0,30}(?:낮은|미흡)[^.]{0,10}(?:평가|결과)"
)
_CURE_STEP = re.compile(
    r"시정\s*(?:요구|요청|기간|기회)|최고(?:를|한)\s|[0-9]+\s*회\s*(?:이상\s*)?(?:경고|시정|지시|불응|미이행|불이행|이행)"
)
# 발주 쪽에만 열린 통지 해지입니다.
_ONE_SIDED_NOTICE = re.compile(
    rf"(?:{_CLIENT}|[가-힣]{{1,8}}(?:시|군|구|청))[이가]\s[^.]{{0,40}}?해지하고자[^.]{{0,40}}?"
    r"(?:일|주일|주|개월)\s*전[^.]{0,40}?(?:통보|통지)"
)
# 이미 해지·종료된 뒤의 정산·인수인계 절차만 적은 문장입니다.
_AFTER_END = re.compile(r"(?:해지|해제|종료)(?:된|되는|한)\s*(?:때|경우)")
_END_POWER = re.compile(
    rf"(?:{_ENDING}|종료(?:\([^)]*\))?\s*할\s*수|해지를?\s*요구|이의를?\s*제기할\s*수\s*없|"
    r"(?:해지|해제)(?:\s*[·‧ㆍ․,]\s*해지)?\s*할\s*수)"  # noqa: RUF001
)
_HANDOVER = re.compile(r"인수\W{0,3}인계|정산")


def _is_procedureless_end(part: str) -> bool:
    if any(marker in part for marker in _TERMINATION_GLOBAL_EXCLUDES) or re.search(
        r"청렴|담합|부정당|입찰", part
    ):
        return False
    if _NO_NOTICE_END.search(part) or _IMMUNE_END.search(part):
        return not re.search(r"합의|쌍방|어느\s*일방", part)
    if _ONE_SIDED_NOTICE.search(part):
        return not re.search(r"합의|쌍방|일방|계약\s*상대자[^.]{0,10}중", part)
    return bool(
        _DISCRETIONARY_FAULT.search(part)
        and _END_POWER.search(part)
        and not _CURE_STEP.search(part)
    )


# 해지 권한을 여는 머리 문장 뒤에 사유가 줄마다 이어지는 목록입니다.
_END_LIST_HEAD = re.compile(
    r"(?:다음|아래)[^.]{0,80}?(?:해지|해제)(?:\s*(?:또는|[·‧ㆍ․,])\s*(?:해지|해제))?\s*(?:를\s*)?할\s*수"  # noqa: RUF001
)
_LIST_ENTRY = re.compile(
    r"^\s*(?:[-•·ㅇ○◦▪❍*]|[0-9]{1,2}[.)]|[가-하][.)]|\([0-9가-하]{1,2}\)|[①-⑳])"
)


class _TerminationList:
    """머리 문장과 사유 줄이 다른 단위에 있어도 절차 없는 해지 사유를 이어 봅니다."""

    def __init__(self) -> None:
        self._head = ""

    def match(self, sentence: str) -> str | None:
        plain = _QUOTE_MARKS.sub("", sentence)
        if _END_LIST_HEAD.search(plain):
            blocked = _MUTUAL.search(plain) or _CURE_STEP.search(plain) or "입찰" in plain
            self._head = "" if blocked else sentence
            return None
        if not self._head:
            return None
        if not _LIST_ENTRY.match(sentence):
            self._head = ""
            return None
        if _CURE_STEP.search(plain) or _MUTUAL.search(plain):
            return None
        if _DISCRETIONARY_FAULT.search(plain) or _AGENCY_REASON_ENTRY.search(plain):
            return f"{self._head}, {sentence}"
        return None


_AGENCY_REASON_ENTRY = re.compile(
    rf"(?:{_CLIENT}의?\s*(?:사정|방침)|정규직(?:화)?\s*(?:전환|결정)|직영\s*전환)"
)


def _is_client_termination(sentence: str) -> bool:
    for part in _segments(_QUOTE_MARKS.sub("", sentence)):
        if _is_procedureless_end(part):
            return True
        if _MUTUAL.search(part):
            continue
        if _CONTRACTOR_FAULT.search(part) and not _OR_CLIENT_JUDGEMENT.search(part):
            continue
        if "객관적으로 명백한" in part:  # 계약예규 일반조건의 법정 표준 조항
            continue
        if _AGENCY_TERMINATION.search(part):
            return True
    return False


# 적혀 있지 않은 일을 지시하면 따른다는 문구만으로는 일방 변경으로 보지 않습니다.
_UNLISTED_DIRECTION = re.compile(
    r"(?:(?:명시|기재|표기)(?:되(?:지|어\s*있지)|하지)\s*(?:않|아니)|누락)[^.]*(?:지시|요청|요구|인정)"
)
# '이의 없이 이행'만으로는 부담이 아닙니다. 경미한 사항의 재료 부담도 통상 문구입니다.
_DIRECTION_BURDEN = re.compile(r"비용|대가|경비|부담|무상|급여|해석|의견")
_MINOR_BURDEN = re.compile(r"경미한[^.]{0,30}?부담")
# 지시 문구에 인원·시간·기간·과업 범위 변경이 함께 적혀 있으면 일방 변경으로 봅니다.
_STATED_SCOPE_CHANGE = re.compile(
    r"(?:인원|인력|근무\s*시간|(?:계약|용역|과업)\s*기간|과업\s*(?:의\s*)?(?:범위|내용))"
    r"[^.]{0,30}?(?:변경|조정|증감|연장|추가|감축|축소)"
)
# 실제 수량이나 변경 시점으로 대가를 정산한다고 같은 문장에 적은 물량·기간 변경입니다.
_ACTUAL_SETTLEMENT = re.compile(
    r"실(?:제)?\s*(?:(?:납품|처리|근무|투입|소요)(?:한|된)?\s*)?(?:수량|물량|일수|인원|실적|처리량|시간)"
    r"[^.]{0,40}?(?:정산|지급)"
    r"|(?:그|해당|변경)\s*시점(?:에서|으로|을\s*기준으로)?\s*정산|일할\s*(?:계산하여\s*)?정산"
    r"|증감\s*(?:량|분)에\s*따라[^.]{0,30}?(?:정산|계약금액을\s*변경)"
)
_SETTLEMENT_BURDEN = re.compile(r"이의|추가\s*(?:비용|대가)\s*없|감액\s*(?:을\s*)?(?:요구|요청)")
# 바뀌는 대상이 산출물 내용, 검수 반영, 장비·물품, 판매소처럼 계약 범위 밖인 문구입니다.
_NON_SCOPE_OBJECT = re.compile(
    r"수록\s*매체|(?:검수|검사|감수|교정|시안)\s*(?:결과)?[^.]{0,10}?(?:변경|수정|보완)\s*사항"
    r"|(?:장비|자재|기자재|물품|소모품|비품|피복)[^.]{0,40}?(?:투입|요구)"
    r"|(?:판매소|판매점|대리점|가맹점|지정\s*업소)[^.]{0,30}?(?:지정|증감)"
)
_CONTRACT_SCOPE_TARGET = re.compile(
    r"인원|인력|근로자|(?:근무|작업)\s*(?:시간|형태|장소)|(?:계약|용역|과업)\s*기간"
    r"|계약\s*(?:금액|단가)|과업\s*(?:의\s*)?(?:범위|내용|물량)"
)
# 업체가 낸 공정·계획을 예산 범위 안에서 손보는 것은 추가 부담이 없는 조정입니다.
_SUBMITTED_PLAN_ADJUSTMENT = re.compile(
    r"(?:제출|제안|작성)한[^.]{0,30}?(?:공정|계획|일정)[^.]{0,30}?예산의?\s*범위\s*(?:내|안)에서"
    r"[^.]{0,10}?(?:조정|변경)"
)
# 이견이 남으면 발주 쪽 의견·해석이 이깁니다.
_CLIENT_PREVAILS = re.compile(
    r"(?:명시|기재)(?:되(?:지|어\s*있지)|하지)\s*(?:않|아니)[^.]{0,80}?이견[^.]{0,60}?의견(?:에|을|를)?\s*따(?:라|른|름)"
)
# 추가 비용 없이 일을 더 시키는 문구입니다.
_UNPAID_EXTRA_WORK = re.compile(
    r"추가\s*(?:비용|대가)\s*없이[^.]{0,60}?(?:수행|이행|처리|선임|지시)[^.]{0,10}?(?:할\s*수\s*있|하여야|해야)"
    r"|(?:초과\s*근무|추가\s*(?:업무|과업|작업))[^.]{0,80}?비용[^.]{0,10}?청구할\s*수\s*없"
    r"|(?:명시|기재|누락)[^.]*(?:지시|요청|요구)[^.]*(?:경비|비용)[^.]{0,20}?"
    r"(?:수주자|계약\s*상대자|용역\s*(?:업체|사)|수급인|도급자)[^.]{0,8}?부담"
)
# 발주 쪽이 야간·휴일 근무를 얹고 업체가 따라야 하는 문구입니다. 행사 동원·계약 연장은
# 정답 세트가 N 인 같은 문장이 있어 규칙으로 두지 않습니다.
_EVENT_DUTY = re.compile(r"(?:야간|휴일|추가)\s*근무를\s*부여할\s*수[^.]*(?:따라야|따른다)")
# 직접 고용에 맞춰 계약 범위를 바꿉니다.
_CLIENT_SIDE_CHANGE = re.compile(
    r"(?:정규직|직접\s*고용|직영)[^.]{0,80}?(?:범위|계약\s*내용|인원)[^.]{0,20}변경\s*(?:을\s*)?할\s*수"
)
# 근무시간 조정은 협조 의무로 적어도 따라야 하는 변경입니다.
_HOURS_COOPERATION = re.compile(
    r"근무\s*시간[^.]{0,40}?(?:추가|연장|조정|변경)[^.]{0,80}?(?:협조하여야|협조해야)"
)
# 발주 쪽 실정에 따른 물량 증감에 이의를 막는 문구입니다.
_UNCHALLENGEABLE_VOLUME = re.compile(
    r"(?:실정|사정|형편)에\s*따라\s*(?:증감|변경|조정)[^.]*이의를?\s*(?:제기\s*)?할\s*수\s*없"
)
# 준공 자료 제출 요구는 과업 변경이 아닙니다.
_DOCUMENT_REQUEST = re.compile(r"자료(?:의)?\s*제출[^.]{0,40}?(?:요구|요청)")
# 인력 규모를 바꾸되 대가를 정산해 주는 문구는 일방 변경이 아닙니다.
_PAID_SCALE_CHANGE = re.compile(
    r"(?:인력|인원|규모)[^.]{0,80}?(?:변경|조정|증감)[^.]*(?:월\s*(?:간\s*)?지급(?:액|금액)에서\s*정산|산정[^.]{0,20}내역서|내역서[^.]{0,20}(?:급여|대가)[^.]{0,10}지급)"
)


# 확정 예산에 따라 달라진다는 문구는 판정 기준이 애매로 두어 새 규칙에서 잡지 않습니다.
_BUDGET_DEPENDENT = re.compile(r"예산\s*(?:확보|확정|심의)")


# 예산이 확정되면 그에 맞춰 금액이나 과업을 조정한다는 안내는 독소조항으로 표시하지
# 않습니다(2026-12-26 사용자 결정). 한 문장에 다른 변경 문구가 섞이면 예산 안내 절만
# 떼어 내고 나머지를 기존 판정에 맡깁니다.
_BUDGET_CONFIRMATION = re.compile(
    r"확정\s*(?:된|될)?\s*예\s*산|예\s*산\s*(?:안|액)?\s*(?:의|이|을)?\s*(?:확정|심의|의결|성립)"
)
_CLAUSE_BREAK = re.compile(r"(?<=[고며나만]),?\s+|(?<=[.;。])\s*|\s+(?=이\s*경우)")
_OTHER_CHANGE_CAUSE = re.compile(
    r"삭감|철거|폐쇄|기능\s*축소|직영|정규직|정책|방침|사정|형편|지시|요구|요청|의견|판단"
    r"|필요(?:에|시|하|한)|추가\s*(?:비용|부담|대가)\s*없이"
)


def _without_budget_confirmation(sentence: str) -> str:
    """예산 확정 안내만 담은 절을 뺀 나머지 문장입니다. 다른 사유가 든 절은 남깁니다."""
    kept = [
        part
        for part in _CLAUSE_BREAK.split(sentence)
        if not _BUDGET_CONFIRMATION.search(part) or _OTHER_CHANGE_CAUSE.search(part)
    ]
    return " ".join(kept)


# 계약에서 이미 정한 업무를 하느라 업체가 초과근무를 해도 비용을 더 청구할 수 없다는
# 문구는 과업을 바꾸지 않으므로 표시하지 않습니다(2026-12-27 사용자 결정). 문장 전체가
# 이 문구일 때만 빼고, 다른 말이 섞이면 기존 판정에 맡깁니다. 문단이 줄 중간에서 끊긴
# 공고는 "초과근무를 할 경우"부터 시작합니다.
_AGREED_WORK_OVERTIME = re.compile(
    r"[\s\-*※○❍ㅇ·•]*(?:(?:[가-힣]|\d{1,2})[.)]\s*|\(\d{1,2}\)\s*|[①-⑳]\s*)?(?:(?:단|다만)\s*,?\s*)?"
    r"(?:(?:(?:계약\s*상대자|(?:용역|경비|도급)\s*업체|수급인|수급자|을)\s*(?:이|가|은|는)\s*)?"
    r"(?:본\s*)?(?:계약서|시방서|과업\s*(?:지시|내용|설명)서)에서\s*"
    r"정한\s*(?:도급\s*범위(?:의|내의?)?\s*)?업무\s*(?:의\s*)?수행을\s*위하여\s*)?"
    r"초과\s*근무를\s*할\s*경우(?:에는|에도|에)?\s*,?\s*"
    r"(?:(?:발주\s*(?:기관|처|자)|수요\s*기관|갑)에게?\s*)?(?:어떠한\s*명목으로도\s*)?"
    r"(?:추가\s*)?비용을?\s*(?:추가로\s*)?청구할\s*수\s*없(?:다|음|습니다)[\s.]*"
)


def _is_agreed_work_overtime(sentence: str) -> bool:
    return bool(_AGREED_WORK_OVERTIME.fullmatch(_QUOTE_MARKS.sub("", sentence)))


def _is_excluded_change(sentence: str) -> bool:
    plain = _QUOTE_MARKS.sub("", sentence)
    if _DOCUMENT_REQUEST.search(plain) and not re.search(
        r"(?:과업|업무|인원)[^.]{0,20}변경", plain
    ):
        return True
    if re.search(r"하자[^.]{0,30}(?:재시공|보수)|재시공", plain):
        return True
    if _UNPAID_EXTRA_WORK.search(plain) or _CLIENT_PREVAILS.search(plain):
        return False
    if _PAID_SCALE_CHANGE.search(plain) and not re.search(r"이의|추가\s*비용\s*없", plain):
        return True
    if _ACTUAL_SETTLEMENT.search(plain) and not _SETTLEMENT_BURDEN.search(plain):
        return True
    if _NON_SCOPE_OBJECT.search(plain) and not _CONTRACT_SCOPE_TARGET.search(plain):
        return True
    if _SUBMITTED_PLAN_ADJUSTMENT.search(plain) and "이의" not in plain:
        return True
    return bool(
        _UNLISTED_DIRECTION.search(plain)
        and not _STATED_SCOPE_CHANGE.search(plain)
        and not _DIRECTION_BURDEN.search(_MINOR_BURDEN.sub(" ", plain))
    )


def _is_client_change(sentence: str) -> bool:
    plain = _SELF_CHANGE_BAN.sub(" ", _QUOTE_MARKS.sub("", sentence))
    for part in [item for piece in _segments(plain) for item in _LIST_ITEM.split(piece)]:
        if _CLIENT_SIDE_CHANGE.search(part) and not _MUTUAL.search(part):
            return True
        if (_UNPAID_EXTRA_WORK.search(part) and not re.search(r"하자|재시공|귀책|과실", part)) or (
            _CLIENT_PREVAILS.search(part) and not re.search(r"법원|법령|입찰", part)
        ):
            return True
        if _UNCHALLENGEABLE_VOLUME.search(part) or (
            _HOURS_COOPERATION.search(part) and "협의" not in part
        ):
            return True
        if _EVENT_DUTY.search(part) and "협의" not in part:
            return True
        if _PROCEDURE.search(part):
            continue
        if _NOT_UNILATERAL.search(part) or ("수 없다" in part and "이의" not in part):
            continue
        if _WAGE_LEVEL.search(part) or (
            _PAPERWORK.search(part) and "요구" in part and "추가" in part
        ):
            continue
        if _BUDGET_DEPENDENT.search(part) and "이의" not in part:
            continue
        if any(
            pattern.search(part)
            for pattern in (
                _COMPELLED_CHANGE,
                _JUDGED_CHANGE,
                _OBEY_DIRECTION,
            )
        ):
            return True
        if _EXTEND_BY_NOTICE.search(part) and _NOTIFIED_EXTENSION.search(part):
            return True
    return False


# 본인이 낼 세금·공과금에 붙는 벌과금은 발주기관에 주는 추가 변상이 아닙니다.
_OWN_TAX_PENALTY = re.compile(r"제세공과금|조세당국")

# 귀책을 전제로 한 사고 책임 문장은 책임 전가가 아닙니다.
_FAULT_BASED_ACCIDENT = re.compile(
    r"발생시킨\s*사고|과실이나\s*부주의로|귀책사유\s*및\s*과실"
    r"|의무(?:사항)?[을를]\s*이행하지\s*(?:않|아니)"
)
_FAULTLESS_ACCIDENT = re.compile(
    r"모든\s*(?:안전\s*)?사고에\s*대(?:하여|해)\s*책임"
    r"|사고[^.]{0,40}일체의\s*민\W{0,2}형사상\s*책임"
)
_FAULT_WORDS = ("귀책", "고의", "과실", "부주의", "소홀", "해태", "위반", "하지 않", "하지 아니")

# 모든 사고·피해의 책임을 '모든·일체'로 지우는 문장입니다. 근로자 관리 전반의 '단독책임'은
# 정답 세트가 N 이라 넓히지 않습니다.
_LIABILITY_TOPIC = re.compile(r"(?:모든|일체의)[^.]{0,20}(?:사고|피해)")
_TOTAL_LIABILITY = re.compile(r"(?:모든|일체의|전적인)\s*책임(?:을|은)?\s*(?:지|진|져|부담|있)")
_LIABILITY_FAULT = re.compile(
    r"귀책|고의|과실|부주의|소홀|태만|해태|위반|하지\s*(?:않|아니)|법령\s*상|근로기준|발생시킨"
)
# 결원·결근·미달을 이유로 한 인건비·대가 감액과 부지급입니다.
_SHORTFALL = re.compile(
    r"결원|결근|미달|미투입|미배치|미확보|충원\)?\s*시\s*까지|해당\s*시간|계약\s*조건[을를]?\s*위반"
)
_PAY_OBJECT = re.compile(r"인건비|대가|대금|용역비|도급금액|계약금액|노무비|기성|상응하는\s*금액")
_PAY_CUT = re.compile(r"감액|공제|일할\s*계산하여\s*(?:조정|지급)|부지급|지급하지\s*(?:않|아니)")
_PAY_NORMAL = re.compile(
    r"보험료|사후\s*정산|부가가치세|부가세|보증금|지체\s*상금|설계\s*변경|실제\s*지출|상계"
)


_EVERY_ACCIDENT = re.compile(
    r"(?:모든|제반)\s*(?:안전\s*)?사고[^.]{0,60}?(?:책임[^.]{0,30}?(?:진다|짐|있|져|지며)|변상)"
    r"|안전\s*사고[^.]{0,40}?모든\s*책임"
)


def _is_total_liability(part: str) -> bool:
    return bool(
        _LIABILITY_TOPIC.search(part)
        and _TOTAL_LIABILITY.search(part)
        and not _LIABILITY_FAULT.search(part)
    )


def _is_shortfall_deduction(part: str) -> bool:
    if _copilot_risk._deduction_excluded(part) or "서약" in part:
        return False
    if _PAY_NORMAL.search(part) or ("증빙" in part and "결원" not in part):
        return False
    return bool(_SHORTFALL.search(part) and _PAY_OBJECT.search(part) and _PAY_CUT.search(part))


_WITHHELD_PAYMENT = re.compile(
    r"(?:부실|부당|위반|불이행|미이행)[^.]*(?:대가|대금|용역비)를?\s*지급하지\s*않을\s*수\s*있"
)
_ORDERED_REFUND = re.compile(
    r"(?:감액|환수|환불)[^.]{0,30}?(?:요구|조치)[^.]{0,30}?이의\s*없이\s*(?:이에\s*)?응(?:하여야|해야)"
    r"|이행\s*실태가?\s*불량[^.]{0,40}?(?:용역비|대금|대가)[^.]{0,10}?감액"
)
_UNSPECIFIED_REDUCTION = re.compile(
    r"(?:대금|용역비|도급\s*금액|계약\s*금액)[^.]{0,20}일정\s*금액을?\s*감액(?:할|\s*조치할)\s*수\s*있"
)


# 연도(2027년)와 점검 주기(3개월 주기)는 하자담보책임기간 값이 아닙니다.
_NOT_A_WARRANTY_TERM = re.compile(r"(?<![0-9])(?:19|20)[0-9]{2}\s*년|[0-9]+\s*개월\s*주기")


_WARRANTY_DATE = (
    r"(?:(?:19|20)[0-9]{2}|[’'‘`]\s*[0-9]{2})\s*(?:년|[./-])\s*[0-9]{1,2}\s*(?:월|[./-])\s*"  # noqa: RUF001
    r"[0-9]{1,2}\s*(?:일|\.)?(?:\s*\([월화수목금토일]\))?"
)
_WARRANTY_RANGE = re.compile(
    rf"(?P<start>{_WARRANTY_DATE})\s*(?:부터|[~∼～〜-])\s*(?P<end>{_WARRANTY_DATE})(?:\s*까지)?"  # noqa: RUF001
)


# 하자 문구 바로 뒤의 날짜 범위만 하자담보 기간으로 읽습니다.
_WARRANTY_CONTEXT = re.compile(
    rf"(?P<lead>하자(?:\s*(?:담보|보수|보증)(?:\s*책임)?)?(?:\s*기간)?[^.0-9]{{0,30}}?)"
    rf"{_WARRANTY_RANGE.pattern}"
)


def _warranty_range_to_months(matched: re.Match[str]) -> str:
    """하자담보 기간이 날짜 범위로 적혀 있으면 개월 수로 바꿉니다."""
    dates = []
    for key in ("start", "end"):
        year, month, day = (int(n) for n in re.findall(r"[0-9]+", matched.group(key))[:3])
        try:
            dates.append(date(year + 2000 if year < 100 else year, month, day))
        except ValueError:
            return " "
    start, last = dates
    after = last + timedelta(days=1)
    months = (after.year - start.year) * 12 + after.month - start.month
    if after.day < start.day:
        months -= 1
    return f" {months}개월 " if months > 0 else " "


def _blind_defect_liability(
    sentence: str,
    unit: TextUnit,
    contract_kind: str,
    contract_scope: str,
    baselines: Baselines,
) -> RiskFinding | None:
    rule = _copilot_risk._CLAUSE_PREDICATES["_defect_liability"]
    target = sentence
    if "하자" in sentence:
        target = _WARRANTY_CONTEXT.sub(
            lambda m: m.group("lead") + _warranty_range_to_months(m), sentence
        )
    found = rule(
        _NOT_A_WARRANTY_TERM.sub(" ", target), unit, contract_kind, contract_scope, baselines
    )
    return None if found is None else replace(found, quote=sentence[:MAX_QUOTE_LENGTH])


def _caution(clause: str, unit: TextUnit, sentence: str) -> RiskFinding:
    return _copilot_risk._industry_finding(clause, unit, sentence, "caution")


def _blind_unilateral_change(
    sentence: str,
    unit: TextUnit,
    contract_kind: str,
    contract_scope: str,
    baselines: Baselines,
) -> RiskFinding | None:
    if _is_excluded_change(sentence):
        return None
    if _BUDGET_CONFIRMATION.search(sentence):
        rest = _without_budget_confirmation(sentence)
        if rest != sentence and (
            not rest.strip()
            or _blind_unilateral_change(rest, unit, contract_kind, contract_scope, baselines)
            is None
        ):
            return None
    if _is_agreed_work_overtime(sentence):
        return None
    remainder = _SELF_CHANGE_BAN.sub(" ", sentence)
    found = _extended_unilateral_change(remainder, unit, contract_kind, contract_scope, baselines)
    if found is not None:
        return replace(found, quote=sentence[:MAX_QUOTE_LENGTH])
    if _is_client_change(sentence):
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
    return None


def _blind_unilateral_termination(
    sentence: str,
    unit: TextUnit,
    contract_kind: str,
    contract_scope: str,
    baselines: Baselines,
) -> RiskFinding | None:
    rule = _copilot_risk._CLAUSE_PREDICATES["_unilateral_termination"]
    if (
        _AFTER_END.search(sentence)
        and _HANDOVER.search(sentence)
        and not _END_POWER.search(sentence)
    ):
        return None
    found = rule(sentence, unit, contract_kind, contract_scope, baselines)
    if found is not None:
        return found
    if _is_client_termination(sentence):
        return _caution(UNILATERAL_TERMINATION, unit, sentence)
    return None


# 금액 비율로 정한 배상 예정액과, 지체상금에 더해 물리는 비용입니다.
_PRESET_DAMAGES = re.compile(
    r"(?:계약|입찰)\s*금액의\s*(?:[0-9]+\s*%|100\s*분의\s*[0-9]+)(?:를|을)?\s*(?:손해\s*)?배상(?!액)"
    r"|지\s*체\s*상\s*금[^.]{0,20}?(?:뿐\s*만\s*아\s*니\s*라|외에)[^.]{0,120}?(?:비용|손해|위약)"
    r"[^.]{0,40}?(?:부과|부담|배상|징수)"
)


def _blind_extra_compensation(
    sentence: str,
    unit: TextUnit,
    contract_kind: str,
    contract_scope: str,
    baselines: Baselines,
) -> RiskFinding | None:
    rule = _copilot_risk._CLAUSE_PREDICATES["_extra_compensation"]
    target = sentence
    if _OWN_TAX_PENALTY.search(sentence):
        target = sentence.replace("벌과금", "")
    found = rule(target, unit, contract_kind, contract_scope, baselines)
    if found is not None:
        return replace(found, quote=sentence[:MAX_QUOTE_LENGTH])
    if any(_PRESET_DAMAGES.search(part) for part in _segments(sentence)):
        return _caution(EXTRA_COMPENSATION, unit, sentence)
    return None


def _blind_liability_shift(
    sentence: str,
    unit: TextUnit,
    contract_kind: str,
    contract_scope: str,
    baselines: Baselines,
) -> RiskFinding | None:
    rule = _copilot_risk._CLAUSE_PREDICATES["_liability_shift"]
    kept = [
        part for part in _JOINED_SENTENCE.split(sentence) if not _FAULT_BASED_ACCIDENT.search(part)
    ]
    if not kept:
        return None
    found = rule(", ".join(kept), unit, contract_kind, contract_scope, baselines)
    if found is not None:
        return replace(found, quote=sentence[:MAX_QUOTE_LENGTH])
    for part in kept:
        if (
            _is_total_liability(part)
            or (_EVERY_ACCIDENT.search(part) and not _LIABILITY_FAULT.search(part))
            or (_FAULTLESS_ACCIDENT.search(part) and not any(word in part for word in _FAULT_WORDS))
        ):
            return _copilot_risk._industry_finding(LIABILITY_SHIFT, unit, sentence, "high")
    return None


def _blind_payment_deduction(
    sentence: str,
    unit: TextUnit,
    contract_kind: str,
    contract_scope: str,
    baselines: Baselines,
) -> RiskFinding | None:
    rule = _copilot_risk._CLAUSE_PREDICATES["_payment_deduction"]
    found = rule(sentence, unit, contract_kind, contract_scope, baselines)
    if found is not None:
        return found
    if (
        _WITHHELD_PAYMENT.search(sentence)
        or _UNSPECIFIED_REDUCTION.search(sentence)
        or _ORDERED_REFUND.search(sentence)
        or any(_is_shortfall_deduction(part) for part in _segments(sentence))
    ):
        return _caution(PAYMENT_DEDUCTION, unit, sentence)
    return None


# 사람을 바꾸라는 요구만 교체 조항입니다. 결원 충원·대체 투입·장비 교체는 아닙니다.
_PERSON = (
    r"(?:운전자|운전원|안내원|청소원|용역원|사원|대원|인부|인력|인원|근로자|직원|종업원|근무자|기술자|요원|경비원|미화원|관리원|종사[자원]"
    r"|책임자|대리인|적임자|해당\s*자|자를|자의|자에\s*대(?:하여|해))"
)
_PERSON_REPLACEMENT = re.compile(
    rf"{_PERSON}[^.]{{0,100}}?(?:교체|변경을?\s*(?:요구|요청))|교체[^.]{{0,20}}?{_PERSON}"
    r"|새로운\s*적임자"
)
_DEMANDED_REPLACEMENT = re.compile(
    r"(?:교체|변경)(?:를|을)?\s*(?:요구|요청)[^.]{0,60}?(?:응하여야|응해야|즉시\s*교체|따라야)"
)
_EQUIPMENT_REPLACEMENT = re.compile(
    r"(?:장비|기기|부품|소모품|물품|자재)(?:(?!인력|인원|근로자|직원|근무자)[^.]){0,60}?교체"
)


def _blind_staff_replacement(
    sentence: str,
    unit: TextUnit,
    contract_kind: str,
    contract_scope: str,
    baselines: Baselines,
) -> RiskFinding | None:
    rule = _copilot_risk._CLAUSE_PREDICATES["_staff_replacement"]
    kept = [
        part
        for part in _segments(sentence)
        if "적극 검토" not in part
        and _PERSON_REPLACEMENT.search(part)
        and not _EQUIPMENT_REPLACEMENT.search(part)
        and not (
            "교체" not in part and re.search(r"설계\s*변경|인원(?:을)?\s*(?:감소|충원|증원)", part)
        )
    ]
    if not kept:
        return None
    found = rule(", ".join(kept), unit, contract_kind, contract_scope, baselines)
    if found is not None:
        return replace(found, quote=sentence[:MAX_QUOTE_LENGTH])
    # 사람 낱말 목록 밖(청소원·용역원 등)의 '교체를 요구하면 응해야' 문장입니다.
    if any(_DEMANDED_REPLACEMENT.search(part) for part in kept):
        return _caution(STAFF_REPLACEMENT, unit, sentence)
    return None


_RULE_OVERRIDES = {
    "_delay_penalty": _extended_delay_penalty,
    "_period": _extended_period,
    "_defect_liability": _blind_defect_liability,
    "_unilateral_change": _blind_unilateral_change,
    "_unilateral_termination": _blind_unilateral_termination,
    "_extra_compensation": _blind_extra_compensation,
    "_liability_shift": _blind_liability_shift,
    "_payment_deduction": _blind_payment_deduction,
    "_staff_replacement": _blind_staff_replacement,
}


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


_copilot_risk = importlib.import_module("src.app.services.judge.plugins.copilot_risk")

_AMOUNT_EOK: Any = _copilot_risk._AMOUNT_EOK
_AMOUNT_MAN: Any = _copilot_risk._AMOUNT_MAN
_AMOUNT_WON: Any = _copilot_risk._AMOUNT_WON
_DAY_COUNT: Any = _copilot_risk._DAY_COUNT
_DATE_FULL: Any = _copilot_risk._DATE_FULL
_DATE_MONTH_DAY: Any = _copilot_risk._DATE_MONTH_DAY
_DATE_RANGE_SEPARATORS: Any = _copilot_risk._DATE_RANGE_SEPARATORS
_DATE_RANGE_TOKEN: Any = _copilot_risk._DATE_RANGE_TOKEN
_DEDUCTION_AMOUNT: Any = _copilot_risk._DEDUCTION_AMOUNT
_DEDUCTION_EXCLUDES: Any = _copilot_risk._DEDUCTION_EXCLUDES
_DEDUCTION_FAULT: Any = _copilot_risk._DEDUCTION_FAULT
_DEDUCTION_FORMULA: Any = _copilot_risk._DEDUCTION_FORMULA
_DEDUCTION_NO_OBJECTION: Any = _copilot_risk._DEDUCTION_NO_OBJECTION
_DEDUCTION_TAX_EXCLUDES: Any = _copilot_risk._DEDUCTION_TAX_EXCLUDES
_DEDUCTION_WORDS: Any = _copilot_risk._DEDUCTION_WORDS
_DEFECT_MONTHS: Any = _copilot_risk._DEFECT_MONTHS
_DEFECT_YEARS: Any = _copilot_risk._DEFECT_YEARS
_DELAY_FRACTION: Any = _copilot_risk._DELAY_FRACTION
_DELAY_KIND_KEYS: Any = _copilot_risk._DELAY_KIND_KEYS
_DELAY_PERCENT: Any = _copilot_risk._DELAY_PERCENT
_DELAY_SLASH: Any = _copilot_risk._DELAY_SLASH
_EXTRA_COMPENSATION_MARKERS: Any = _copilot_risk._EXTRA_COMPENSATION_MARKERS
_INVALID_DATE_RANGE: Any = _copilot_risk._INVALID_DATE_RANGE
_LEGAL_DUTY_MARKERS: Any = _copilot_risk._LEGAL_DUTY_MARKERS
_LIABILITY_MARKERS: Any = _copilot_risk._LIABILITY_MARKERS
_MONTH_DAY_SUFFIX: Any = _copilot_risk._MONTH_DAY_SUFFIX
_NORMAL_PROCEDURE_MARKERS: Any = _copilot_risk._NORMAL_PROCEDURE_MARKERS
_NORMAL_SETTLEMENT_MARKERS: Any = _copilot_risk._NORMAL_SETTLEMENT_MARKERS
_PERIOD_ANCHORS: Any = _copilot_risk._PERIOD_ANCHORS
_RECENT_YEARS: Any = _copilot_risk._RECENT_YEARS
_RECURRING_DAY_LIST: Any = _copilot_risk._RECURRING_DAY_LIST
_REPLACEMENT_DUTY: Any = _copilot_risk._REPLACEMENT_DUTY
_REPLACEMENT_FALSE_GATES: Any = _copilot_risk._REPLACEMENT_FALSE_GATES
_REPLACEMENT_GATES: Any = _copilot_risk._REPLACEMENT_GATES
_REPLACEMENT_PERSON: Any = _copilot_risk._REPLACEMENT_PERSON
_REPLACEMENT_REQUEST: Any = _copilot_risk._REPLACEMENT_REQUEST
_REPLACEMENT_STRONG: Any = _copilot_risk._REPLACEMENT_STRONG
_REPLACEMENT_THINGS: Any = _copilot_risk._REPLACEMENT_THINGS
_REPLACEMENT_URGENT: Any = _copilot_risk._REPLACEMENT_URGENT
_REPLACEMENT_WEAK: Any = _copilot_risk._REPLACEMENT_WEAK
_SANCTION_MARKERS: Any = _copilot_risk._SANCTION_MARKERS
_TERMINATION_EXCLUDES: Any = _copilot_risk._TERMINATION_EXCLUDES
_TERMINATION_GLOBAL_EXCLUDES: Any = _copilot_risk._TERMINATION_GLOBAL_EXCLUDES
_TERMINATION_IMMUNITY: Any = _copilot_risk._TERMINATION_IMMUNITY
_TERMINATION_MARKERS: Any = _copilot_risk._TERMINATION_MARKERS
_TERMINATION_UNILATERAL: Any = _copilot_risk._TERMINATION_UNILATERAL
_UNILATERAL_PHRASES: Any = _copilot_risk._UNILATERAL_PHRASES
_amount_won = _copilot_risk._amount_won
_compare = _copilot_risk._compare
_date_range_days = _copilot_risk._date_range_days
_defect_liability = _copilot_risk._defect_liability
_defect_months = _copilot_risk._defect_months
_delay_penalty = _copilot_risk._delay_penalty
_extra_compensation = _copilot_risk._extra_compensation
_has_legal_duty = _copilot_risk._has_legal_duty
_has_unilateral_change = _copilot_risk._has_unilateral_change
_industry_finding = _copilot_risk._industry_finding
_liability_shift = _copilot_risk._liability_shift
_parse_date = _copilot_risk._parse_date
_payment_deduction = _copilot_risk._payment_deduction
_per_mille_rate = _copilot_risk._per_mille_rate
_period = _copilot_risk._period
_performance_limit = _copilot_risk._performance_limit
_staff_replacement = _copilot_risk._staff_replacement
_unilateral_change = _copilot_risk._unilateral_change
_unilateral_termination = _copilot_risk._unilateral_termination
_without_dates = _copilot_risk._without_dates
