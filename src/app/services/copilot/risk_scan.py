"""AI 입찰 코파일럿 3단계 독소조항 규칙 스캐너.

첨부 텍스트(TextUnit)를 문장 단위로 나눠 지체상금률, 하자담보책임기간,
납기·계약기간, 일방적 과업 변경, 실적 제한을 규칙으로 찾고 법정 기준표와
비교합니다. DB·네트워크·LLM 을 쓰지 않는 순수 함수이며, 판정은 기준과의
비교만 하고 법적 효력을 단정하지 않습니다.

서비스 4개 업종(파견, 경비, 위생관리, 유료직업소개) 과업지시서에서 자주
나오는 불리한 조항 5개는 `COPILOT_RISK_INDUSTRY_CLAUSES_ENABLED` 가 켜졌을
때만 함께 찾습니다. 정답 세트 채점 전까지 기본값은 꺼짐입니다.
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

from src.app.core.config import settings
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
)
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
_REPLACEMENT_REQUEST = ("요구", "요청", "지시")
_REPLACEMENT_URGENT = ("즉시", "지체 없이", "지체없이", "기한 내", "이내")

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
    for unit in units:
        for sentence in _split_sentences(unit.text):
            for finding in _scan_sentence(
                sentence, unit, contract_kind, contract_scope, table, include_industry
            ):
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
    if include_industry:
        for rule in (
            _staff_replacement,
            _unilateral_termination,
            _payment_deduction,
            _liability_shift,
            _extra_compensation,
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


def _staff_replacement(
    sentence: str,
    unit: TextUnit,
    contract_kind: str,
    contract_scope: str,
    baselines: Baselines,
) -> RiskFinding | None:
    """인력 교체를 요구하고 즉시 응하도록 강제하는 문구입니다."""
    if "교체" not in sentence:
        return None
    person = any(marker in sentence for marker in _REPLACEMENT_PERSON)
    if not person and any(marker in sentence for marker in _REPLACEMENT_THINGS):
        return None
    if _has_legal_duty(sentence):
        return None
    if any(phrase in sentence for phrase in _REPLACEMENT_WEAK):
        return _industry_finding(STAFF_REPLACEMENT, unit, sentence, "info")
    requested = any(phrase in sentence for phrase in _REPLACEMENT_REQUEST)
    urgent = any(phrase in sentence for phrase in _REPLACEMENT_URGENT)
    if any(phrase in sentence for phrase in _REPLACEMENT_STRONG):
        return _industry_finding(STAFF_REPLACEMENT, unit, sentence, "caution")
    if requested and person:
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
    if any(marker in sentence for marker in _TERMINATION_EXCLUDES):
        return None
    if _has_legal_duty(sentence):
        return None
    unilateral = any(marker in sentence for marker in _TERMINATION_UNILATERAL)
    immunity = any(marker in sentence for marker in _TERMINATION_IMMUNITY)
    if not unilateral and not immunity:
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
