"""AI 입찰 코파일럿 3단계 독소조항 규칙 스캐너.

첨부 텍스트(TextUnit)를 문장 단위로 나눠 지체상금률, 하자담보책임기간,
납기·계약기간, 일방적 과업 변경, 실적 제한을 규칙으로 찾고 법정 기준표와
비교합니다. DB·네트워크·LLM 을 쓰지 않는 순수 함수이며, 판정은 기준과의
비교만 하고 법적 효력을 단정하지 않습니다.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

from src.app.services.attachments.extract import TextUnit

RULE_VERSION = "v1"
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

MAX_QUOTE_LENGTH = 200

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
_RECENT_YEARS = re.compile(r"최근\s*([0-9]+)\s*년")
_AMOUNT_EOK = re.compile(r"([0-9][0-9,]*(?:\.[0-9]+)?)\s*억\s*원")
_AMOUNT_MAN = re.compile(r"([0-9][0-9,]*(?:\.[0-9]+)?)\s*만\s*원")
_AMOUNT_WON = re.compile(r"([0-9][0-9,]*(?:\.[0-9]+)?)\s*원")
_PERIOD_ANCHORS = ("착수일로부터", "계약일로부터", "계약기간")
_UNILATERAL_PHRASES = ("이의를 제기할 수 없다", "추가 비용 없이")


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
    findings: list[RiskFinding] = []
    seen: set[tuple[str, str]] = set()
    for unit in units:
        for sentence in _split_sentences(unit.text):
            for finding in _scan_sentence(sentence, unit, contract_kind, contract_scope, table):
                key = (finding.clause, finding.quote)
                if key in seen:
                    continue
                seen.add(key)
                findings.append(finding)
    return findings


def _split_sentences(text: str) -> list[str]:
    parts = _SENTENCE_BOUNDARY.split(text.replace("\u00a0", " "))
    return [part.strip() for part in parts if part.strip()]


def _scan_sentence(
    sentence: str,
    unit: TextUnit,
    contract_kind: str,
    contract_scope: str,
    baselines: Baselines,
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
    days = _DAY_COUNT.findall(sentence)
    if not days:
        return None
    return _finding(
        PERIOD,
        unit,
        sentence,
        value=_decimal(days[-1]),
        unit_name="days",
        baseline=None,
        level="info",
        message=PERIOD_NO_BASELINE,
    )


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
