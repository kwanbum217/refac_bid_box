#!/usr/bin/env python3
"""AI 입찰 코파일럿 독소조항 정답 세트 채점.

`copilot_gold_candidates.py` 가 만든 labels.csv 에서 사람이 채운
`gold_present`·`gold_value` 행만 사용해 조항별 정밀도·재현율·값 일치율을
계산합니다. 정밀도는 스캐너가 찾은 것 중 정답인 비율, 재현율은 정답 중
스캐너가 찾은 비율이며, 값 비교는 단위를 정규화해 합니다(지체상금 퍼밀,
하자담보 개월, 기간 일수, 실적 금액 원). 설계서 7.5 의 통과 기준은
정밀도 95%·재현율 85% 이상입니다.

사용법:
    uv run python scripts/copilot_gold_score.py \
        --labels data/gold/copilot_risk_20261201/labels.csv
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from collections.abc import Mapping, Sequence
from decimal import Decimal, InvalidOperation
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.app.services.copilot.risk_scan import (  # noqa: E402
    CLAUSES,
    DEFECT_LIABILITY,
    DELAY_PENALTY,
    EXTRA_COMPENSATION,
    INDUSTRY_CLAUSES,
    LIABILITY_SHIFT,
    PAYMENT_DEDUCTION,
    PERFORMANCE_LIMIT,
    PERIOD,
    STAFF_REPLACEMENT,
    UNILATERAL_CHANGE,
    UNILATERAL_TERMINATION,
)

MIN_PRECISION = Decimal("0.95")
MIN_RECALL = Decimal("0.85")
PRESENT_COLUMN_SUFFIX = "_gold_present"

CLAUSE_LABELS = {
    DELAY_PENALTY: "지체상금률",
    DEFECT_LIABILITY: "하자담보책임기간",
    PERIOD: "납기·계약기간",
    UNILATERAL_CHANGE: "일방적 과업 변경",
    PERFORMANCE_LIMIT: "실적 제한",
    STAFF_REPLACEMENT: "인력 교체 강요",
    UNILATERAL_TERMINATION: "일방 해지",
    PAYMENT_DEDUCTION: "대가 삭감",
    LIABILITY_SHIFT: "책임 전가",
    EXTRA_COMPENSATION: "추가 변상",
}
TRUTHY = frozenset({"y", "yes", "true", "1", "t"})
FALSY = frozenset({"n", "no", "false", "0", "f"})

_NUMBER = r"([0-9][0-9,]*(?:\.[0-9]+)?)"
_YEARS = re.compile(_NUMBER + r"\s*년")
_MONTHS = re.compile(_NUMBER + r"\s*개월")
_DAYS = re.compile(_NUMBER + r"\s*일")
_PERCENT = re.compile(_NUMBER + r"\s*(?:%|퍼센트|프로)")
_FRACTION = re.compile(_NUMBER + r"\s*/\s*1,?000")
_FRACTION_KOREAN = re.compile(r"(?:1\s*천\s*분의|1,?000\s*분의)\s*" + _NUMBER)
_EOK = re.compile(_NUMBER + r"\s*억\s*원")
_MAN = re.compile(_NUMBER + r"\s*만\s*원")
_WON = re.compile(_NUMBER + r"\s*원")
_BARE = re.compile(r"^\s*" + _NUMBER + r"\s*$")


def _number(raw: str) -> Decimal:
    return Decimal(raw.replace(",", "").strip())


def _first(pattern: re.Pattern[str], text: str) -> Decimal | None:
    matched = pattern.search(text)
    return _number(matched.group(1)) if matched is not None else None


def normalize_value(clause: str, raw: str) -> Decimal | None:
    """조항별 값을 비교 가능한 단위로 정규화합니다.

    지체상금은 퍼밀(1/1000), 하자담보는 개월, 기간은 일수, 실적은 원입니다.
    `1/1000`·`0.1%` 는 같은 1.0 퍼밀이며, 단위 없는 수는 조항 기본 단위로
    읽습니다. 일방적 과업 변경은 값이 없으므로 None 입니다.
    """
    text = (raw or "").strip()
    if not text:
        return None
    if clause == DELAY_PENALTY:
        value = _first(_FRACTION_KOREAN, text)
        if value is None:
            value = _first(_FRACTION, text)
        if value is not None:
            return value
        percent = _first(_PERCENT, text)
        if percent is not None:
            return percent * Decimal("10")
        return _first(_BARE, text)
    if clause == DEFECT_LIABILITY:
        years = _first(_YEARS, text)
        months = _first(_MONTHS, text)
        if years is None and months is None:
            return _first(_BARE, text)
        total = Decimal("0")
        if years is not None:
            total += years * 12
        if months is not None:
            total += months
        return total
    if clause == PERIOD:
        days = _first(_DAYS, text)
        return days if days is not None else _first(_BARE, text)
    if clause == PERFORMANCE_LIMIT:
        eok = _first(_EOK, text)
        man = _first(_MAN, text)
        if eok is not None:
            amount = eok * Decimal("100000000")
            additional = _first(_MAN, text[text.find("억") :]) if "억" in text else None
            return amount + (additional or 0) * Decimal("10000")
        if man is not None:
            return man * Decimal("10000")
        won = _first(_WON, text)
        if won is not None:
            return won
        return _first(_BARE, text)
    return None


def parse_presence(raw: str) -> bool | None:
    """`gold_present` 를 Y/N 불리언으로 읽습니다. 빈 칸은 None 입니다."""
    value = (raw or "").strip().lower()
    if value in TRUTHY:
        return True
    if value in FALSY:
        return False
    return None


def _ratio(numerator: int, denominator: int) -> Decimal | None:
    if denominator == 0:
        return None
    return Decimal(numerator) / Decimal(denominator)


def _clause_row_usable(row: Mapping[str, str], clause: str) -> tuple[bool, str]:
    """채점 대상 행인지와 gold_present 원문을 돌려줍니다.

    `gold_present` 가 비어 있으면 아직 라벨링하지 않은 행이라 제외합니다.
    정답이 Y 인데 `gold_value` 가 비어 있으면 값 비교에서만 빠집니다.
    """
    return parse_presence(row.get(f"{clause}_gold_present", "")) is not None, row.get(
        f"{clause}_gold_present", ""
    )


def _scanner_present(row: Mapping[str, str], clause: str) -> bool:
    return any(
        (row.get(f"{clause}_{suffix}", "") or "").strip()
        for suffix in ("scanner_value", "scanner_level", "scanner_quote")
    )


def _industry_columns_present(rows: Sequence[Mapping[str, str]]) -> bool:
    """labels.csv 행에 업종 조항 gold 열이 있는지 확인합니다."""
    return any(
        f"{clause}{PRESENT_COLUMN_SUFFIX}" in row for row in rows for clause in INDUSTRY_CLAUSES
    )


def score_labels(
    rows: Sequence[Mapping[str, str]],
    *,
    min_precision: Decimal = MIN_PRECISION,
    min_recall: Decimal = MIN_RECALL,
    include_industry: bool | None = None,
) -> dict[str, object]:
    """labels.csv 행들로 조항별 정밀도·재현율·값 일치율을 계산합니다.

    업종 조항 gold 열이 있는 파일이면 업종 조항 5개도 채점합니다. 업종 조항은
    규칙 스캐너가 값을 내지 않으므로 존재 여부만 보고 값 일치율은 None 입니다.
    """
    if include_industry is None:
        include_industry = _industry_columns_present(rows)
    scored_clauses = list(CLAUSES)
    if include_industry:
        scored_clauses.extend(INDUSTRY_CLAUSES)

    clauses: dict[str, dict[str, object]] = {}
    below: list[str] = []
    for clause in scored_clauses:
        labelled = 0
        tp = fp = fn = tn = 0
        value_checked = 0
        value_matched = 0
        compare_value = clause in CLAUSES
        for row in rows:
            usable, presence_raw = _clause_row_usable(row, clause)
            if not usable:
                continue
            labelled += 1
            gold_present = parse_presence(presence_raw)
            scanner_present = _scanner_present(row, clause)
            if scanner_present and gold_present:
                tp += 1
                if not compare_value:
                    continue
                scanner_value = normalize_value(clause, row.get(f"{clause}_scanner_value", ""))
                gold_value = normalize_value(clause, row.get(f"{clause}_gold_value", ""))
                if scanner_value is not None and gold_value is not None:
                    value_checked += 1
                    if scanner_value == gold_value:
                        value_matched += 1
            elif scanner_present and not gold_present:
                fp += 1
            elif not scanner_present and gold_present:
                fn += 1
            else:
                tn += 1

        precision = _ratio(tp, tp + fp)
        recall = _ratio(tp, tp + fn)
        value_match_rate = _ratio(value_matched, value_checked)
        insufficient = labelled == 0
        passed = (
            not insufficient
            and precision is not None
            and recall is not None
            and precision >= min_precision
            and recall >= min_recall
        )
        if not passed and not insufficient:
            below.append(clause)
        clauses[clause] = {
            "labelled": labelled,
            "insufficient": insufficient,
            "tp": tp,
            "fp": fp,
            "fn": fn,
            "tn": tn,
            "precision": _decimal_out(precision),
            "recall": _decimal_out(recall),
            "value_checked": value_checked,
            "value_matched": value_matched,
            "value_match_rate": _decimal_out(value_match_rate),
            "passed": passed,
        }
    return {
        "clauses": clauses,
        "below": below,
        "include_industry": bool(include_industry),
        "min_precision": _decimal_out(min_precision),
        "min_recall": _decimal_out(min_recall),
        "rows": len(rows),
    }


def _decimal_out(value: Decimal | None) -> float | None:
    if value is None:
        return None
    return float(value.quantize(Decimal("0.0001")))


def load_labels(path: str | Path) -> list[dict[str, str]]:
    with Path(path).open("r", encoding="utf-8-sig", newline="") as handle:
        return [dict(row) for row in csv.DictReader(handle)]


def _format_rate(value: object) -> str:
    if value is None:
        return "-"
    return f"{float(str(value)) * 100:.2f}%"


def _format_clause_row(clauses: Mapping[str, object], clause: str) -> str:
    entry = clauses[clause]
    assert isinstance(entry, dict)
    verdict = "자료 없음" if entry["insufficient"] else ("통과" if entry["passed"] else "미달")
    return "\t".join(
        [
            CLAUSE_LABELS.get(clause, clause),
            str(entry["labelled"]),
            _format_rate(entry["precision"]),
            _format_rate(entry["recall"]),
            _format_rate(entry["value_match_rate"]),
            verdict,
        ]
    )


def format_report(report: Mapping[str, object]) -> str:
    """조항별 채점 결과를 사람이 읽는 표로 만듭니다.

    업종 조항을 채점했으면 기존 5개 조항 아래에 `업종 조항` 묶음으로 따로
    놓습니다.
    """
    clauses = report["clauses"]
    assert isinstance(clauses, dict)
    lines = [
        "조항\t라벨\t정밀도\t재현율\t값 일치\t판정",
    ]
    for clause in CLAUSES:
        lines.append(_format_clause_row(clauses, clause))
    if report.get("include_industry"):
        lines.append("업종 조항")
        for clause in INDUSTRY_CLAUSES:
            lines.append(_format_clause_row(clauses, clause))
    below = report["below"]
    assert isinstance(below, list)
    if below:
        names = ", ".join(CLAUSE_LABELS.get(str(clause), str(clause)) for clause in below)
        lines.append(f"기준 미달: {names}")
    else:
        lines.append("기준 미달: 없음")
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="독소조항 정답 세트 정밀도·재현율 채점")
    parser.add_argument("--labels", required=True, help="labels.csv 경로")
    parser.add_argument("--min-precision", default=str(MIN_PRECISION))
    parser.add_argument("--min-recall", default=str(MIN_RECALL))
    parser.add_argument("--json", action="store_true", help="결과를 JSON 으로 출력합니다.")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        min_precision = Decimal(args.min_precision)
        min_recall = Decimal(args.min_recall)
    except InvalidOperation:
        print("기준 값이 숫자가 아닙니다.", file=sys.stderr)
        return 2
    report = score_labels(
        load_labels(args.labels), min_precision=min_precision, min_recall=min_recall
    )
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(format_report(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
