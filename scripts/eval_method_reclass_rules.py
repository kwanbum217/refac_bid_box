"""정량평가(적격심사) 판정 규칙 엔진의 정밀도·재현율을 실측합니다.

조사 표본 240건의 수동 판정(.cache/q1b_gold)을 정답으로 삼아 규칙 엔진
(method_reclass_rules.judge_notice_texts)을 판정하고 혼동표와 지표를 냅니다.
DB·네트워크에 접근하지 않으며, 입력은 골드 JSON 과 gz 텍스트 디렉터리뿐입니다.

사용 예:
    uv run python scripts/eval_method_reclass_rules.py \
        --gold .cache/q1b_gold/raw_results.json \
        --texts .cache/q1b_gold/texts \
        --out .cache/q1b_gold/eval_r2.json
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import sys
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from src.app.services.method_reclass_rules import (
    RULE_VERSION,
    TextSegment,
    judge_notice_texts,
)

SPLIT_SEED = "q2b20261203"
SPLIT_DEV = "dev"
SPLIT_HOLDOUT = "holdout"
SPLIT_ALL = "all"
SPLIT_RATIO_NUMERATOR = 2
SPLIT_RATIO_DENOMINATOR = 3

LABEL_POSITIVE = "positive"
LABEL_NEGATIVE = "negative"
LABEL_HOLD = "hold"
LABELS: tuple[str, ...] = (LABEL_POSITIVE, LABEL_NEGATIVE, LABEL_HOLD)

# 수동 판정 -> 평가 정답. partial_reference 는 부분 준용이므로 보류로 본다.
GOLD_LABELS: Mapping[str, str] = {
    "positive": LABEL_POSITIVE,
    "partial_reference": LABEL_HOLD,
    "false_positive_candidate": LABEL_NEGATIVE,
    "negative": LABEL_NEGATIVE,
    "negative_explicit": LABEL_NEGATIVE,
    "mention_only": LABEL_NEGATIVE,
}

# 엔진 판정 -> 평가 라벨. undetermined 는 보류다.
ENGINE_LABELS: Mapping[str, str] = {
    "qualification": LABEL_POSITIVE,
    "not_qualification": LABEL_NEGATIVE,
    "undetermined": LABEL_HOLD,
}


@dataclass(frozen=True)
class GoldRecord:
    """골드 표본 한 건."""

    code: str
    bid_no: str
    ord: str
    verdict: str

    @property
    def key(self) -> str:
        return f"{self.bid_no}_{self.ord}"


@dataclass(frozen=True)
class JudgeResult:
    """표본 한 건의 엔진 판정 요약."""

    verdict: str
    reason: str
    rule_id: str | None
    quote: str | None


def load_gold(path: Path) -> list[GoldRecord]:
    """골드 JSON 을 읽어 표본 목록으로 바꿉니다."""
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise ValueError("gold JSON must be a list")
    records: list[GoldRecord] = []
    for item in data:
        records.append(
            GoldRecord(
                code=str(item["code"]),
                bid_no=str(item["bid_no"]),
                ord=str(item["ord"]),
                verdict=str(item["verdict"]),
            )
        )
    return records


def split_key(record: GoldRecord) -> str:
    """시드 문자열과 공고번호·차수의 MD5 로 분할 순서를 정합니다."""
    payload = f"{SPLIT_SEED}{record.bid_no}{record.ord}".encode()
    return hashlib.md5(payload, usedforsecurity=False).hexdigest()


def assign_splits(records: Sequence[GoldRecord]) -> dict[str, str]:
    """코드 비율을 유지하며 개발용/확인용으로 나눕니다.

    코드마다 MD5 순서로 앞쪽 2/3 을 개발용으로 둡니다. 전체 개발용 목표 건수는
    2/3 비율로 계산하고, 나머지를 코드 순서대로 한 건씩 더 배분합니다.
    """
    grouped: dict[str, list[GoldRecord]] = defaultdict(list)
    for record in records:
        grouped[record.code].append(record)
    targets = _dev_targets({code: len(items) for code, items in grouped.items()})
    assigned: dict[str, str] = {}
    for code in sorted(grouped):
        ordered = sorted(grouped[code], key=split_key)
        dev_count = targets[code]
        for index, record in enumerate(ordered):
            assigned[record.key] = SPLIT_DEV if index < dev_count else SPLIT_HOLDOUT
    return assigned


def _dev_targets(sizes: Mapping[str, int]) -> dict[str, int]:
    total = sum(sizes.values())
    dev_total = total * SPLIT_RATIO_NUMERATOR // SPLIT_RATIO_DENOMINATOR
    codes = sorted(sizes)
    base = dev_total // len(codes)
    remainder = dev_total - base * len(codes)
    targets: dict[str, int] = {}
    for index, code in enumerate(codes):
        dev_count = base + (1 if index < remainder else 0)
        targets[code] = min(dev_count, sizes[code])
    return targets


def load_segments(texts_dir: Path, record: GoldRecord) -> list[TextSegment] | None:
    """gz 텍스트 파일을 읽어 문단 목록으로 바꿉니다. 파일이 없으면 None 입니다."""
    path = texts_dir / f"{record.bid_no}_{record.ord}.json.gz"
    if not path.is_file():
        return None
    with gzip.open(path, "rt", encoding="utf-8") as handle:
        payload = json.load(handle)
    units = payload.get("units", [])
    segments: list[TextSegment] = []
    for unit in units:
        if not isinstance(unit, (list, tuple)) or len(unit) != 2:
            continue
        location, text = str(unit[0]), str(unit[1])
        file_name, _separator, _tail = location.rpartition("#")
        segments.append(
            TextSegment(
                file_name=file_name or location,
                location=location,
                text=text,
            )
        )
    return segments


def judge_record(texts_dir: Path, record: GoldRecord) -> JudgeResult:
    """한 표본을 판정합니다. 텍스트가 없으면 보류(no_text)로 둡니다."""
    segments = load_segments(texts_dir, record)
    if not segments:
        return JudgeResult("undetermined", "no_text", None, None)
    verdict = judge_notice_texts(segments)
    return JudgeResult(verdict.verdict, verdict.reason, verdict.rule_id, verdict.quote)


def _empty_confusion() -> dict[str, dict[str, int]]:
    return {gold: dict.fromkeys(LABELS, 0) for gold in LABELS}


def _confusion(rows: Iterable[tuple[str, str]]) -> dict[str, dict[str, int]]:
    table = _empty_confusion()
    for gold, engine in rows:
        table[gold][engine] += 1
    return table


def _metrics(table: Mapping[str, Mapping[str, int]]) -> dict[str, Any]:
    true_positive = table[LABEL_POSITIVE][LABEL_POSITIVE]
    false_positive = table[LABEL_NEGATIVE][LABEL_POSITIVE]
    false_negative = table[LABEL_POSITIVE][LABEL_NEGATIVE]
    predicted_positive = true_positive + false_positive
    gold_positive = true_positive + false_negative + table[LABEL_POSITIVE][LABEL_HOLD]
    precision = true_positive / predicted_positive if predicted_positive else None
    recall = true_positive / gold_positive if gold_positive else None
    return {
        "true_positive": true_positive,
        "false_positive": false_positive,
        "false_negative": false_negative,
        "true_negative": table[LABEL_NEGATIVE][LABEL_NEGATIVE],
        "gold_positive": gold_positive,
        "predicted_positive": predicted_positive,
        "precision": round(precision, 4) if precision is not None else None,
        "recall": round(recall, 4) if recall is not None else None,
    }


def _verdict_entry(record: GoldRecord, result: JudgeResult, split: str) -> dict[str, Any]:
    return {
        "code": record.code,
        "bid_no": record.bid_no,
        "ord": record.ord,
        "split": split,
        "gold_verdict": record.verdict,
        "gold_label": GOLD_LABELS.get(record.verdict, LABEL_NEGATIVE),
        "engine_verdict": result.verdict,
        "engine_label": ENGINE_LABELS.get(result.verdict, LABEL_HOLD),
        "engine_reason": result.reason,
        "rule_id": result.rule_id,
        "quote": result.quote,
    }


def evaluate(records: Sequence[GoldRecord], texts_dir: Path) -> dict[str, Any]:
    """전체 표본을 판정하고 분할별·코드별 혼동표와 지표를 계산합니다."""
    splits = assign_splits(records)
    entries: list[dict[str, Any]] = []
    for record in records:
        result = judge_record(texts_dir, record)
        entries.append(_verdict_entry(record, result, splits[record.key]))

    split_confusions: dict[str, dict[str, dict[str, int]]] = {}
    split_metrics: dict[str, dict[str, Any]] = {}
    for split in (SPLIT_DEV, SPLIT_HOLDOUT, SPLIT_ALL):
        rows = [
            (entry["gold_label"], entry["engine_label"])
            for entry in entries
            if split == SPLIT_ALL or entry["split"] == split
        ]
        table = _confusion(rows)
        split_confusions[split] = table
        split_metrics[split] = _metrics(table)

    code_confusions: dict[str, dict[str, dict[str, int]]] = {}
    for code in sorted({record.code for record in records}):
        rows = [
            (entry["gold_label"], entry["engine_label"])
            for entry in entries
            if entry["code"] == code
        ]
        code_confusions[code] = _confusion(rows)

    split_code_confusions: dict[str, dict[str, dict[str, dict[str, int]]]] = {}
    for split in (SPLIT_DEV, SPLIT_HOLDOUT):
        split_code_confusions[split] = {}
        for code in sorted({record.code for record in records}):
            rows = [
                (entry["gold_label"], entry["engine_label"])
                for entry in entries
                if entry["code"] == code and entry["split"] == split
            ]
            split_code_confusions[split][code] = _confusion(rows)

    errors = [
        entry
        for entry in entries
        if entry["gold_label"] != entry["engine_label"] and entry["gold_label"] != LABEL_HOLD
    ]
    errors.sort(key=lambda entry: (entry["split"], entry["code"], entry["bid_no"]))

    return {
        "rule_version": RULE_VERSION,
        "seed": SPLIT_SEED,
        "counts": {
            "records": len(records),
            "dev": sum(1 for split in splits.values() if split == SPLIT_DEV),
            "holdout": sum(1 for split in splits.values() if split == SPLIT_HOLDOUT),
            "gold_labels": dict(
                Counter(GOLD_LABELS.get(record.verdict, LABEL_NEGATIVE) for record in records)
            ),
        },
        "splits": {
            split: {
                "records": sum(
                    1 for entry in entries if split == SPLIT_ALL or entry["split"] == split
                ),
                "confusion": split_confusions[split],
                "metrics": split_metrics[split],
            }
            for split in (SPLIT_DEV, SPLIT_HOLDOUT, SPLIT_ALL)
        },
        "by_code": {
            code: {"confusion": table, "metrics": _metrics(table)}
            for code, table in code_confusions.items()
        },
        "by_split_code": split_code_confusions,
        "errors": errors,
    }


def _print_confusion(title: str, table: Mapping[str, Mapping[str, int]]) -> None:
    print(f"[{title}]")
    header = "gold\\engine  " + "  ".join(f"{label:>10}" for label in LABELS)
    print(header)
    for gold in LABELS:
        cells = "  ".join(f"{table[gold][engine]:>10}" for engine in LABELS)
        print(f"{gold:>11}  {cells}")


def print_report(report: Mapping[str, Any], error_limit: int = 10) -> None:
    """혼동표와 지표, 오판 상위 건을 표준출력으로 냅니다."""
    print(f"rule_version={report['rule_version']} seed={report['seed']}")
    print(f"records={report['counts']['records']} gold={report['counts']['gold_labels']}")
    for split in (SPLIT_DEV, SPLIT_HOLDOUT, SPLIT_ALL):
        section = report["splits"][split]
        metrics = section["metrics"]
        print(
            f"\n== {split} (n={section['records']}) "
            f"precision={metrics['precision']} recall={metrics['recall']} "
            f"TP={metrics['true_positive']} FP={metrics['false_positive']} "
            f"FN={metrics['false_negative']} TN={metrics['true_negative']}"
        )
        _print_confusion(split, section["confusion"])
    print("\n[by_code precision/recall]")
    for code, section in report["by_code"].items():
        metrics = section["metrics"]
        print(
            f"{code}: n={sum(sum(row.values()) for row in section['confusion'].values())} "
            f"precision={metrics['precision']} recall={metrics['recall']} "
            f"TP={metrics['true_positive']} FP={metrics['false_positive']} "
            f"FN={metrics['false_negative']}"
        )
    print(
        f"\n[errors] total={len(report['errors'])} showing={min(error_limit, len(report['errors']))}"
    )
    for entry in report["errors"][:error_limit]:
        quote = (entry["quote"] or "").replace("\n", " ")[:90]
        print(
            f"{entry['bid_no']} {entry['code']} {entry['split']} "
            f"gold={entry['gold_label']}({entry['gold_verdict']}) "
            f"engine={entry['engine_label']}({entry['engine_reason']}) "
            f"rule={entry['rule_id']} | {quote}"
        )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gold", required=True, type=Path, help="골드 JSON 경로")
    parser.add_argument("--texts", required=True, type=Path, help="gz 텍스트 디렉터리")
    parser.add_argument("--out", type=Path, help="결과 JSON 저장 경로")
    parser.add_argument("--error-limit", type=int, default=10, help="표준출력에 보일 오판 수")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    if not args.gold.is_file():
        print(f"gold not found: {args.gold}", file=sys.stderr)
        return 2
    if not args.texts.is_dir():
        print(f"texts dir not found: {args.texts}", file=sys.stderr)
        return 2
    report = evaluate(load_gold(args.gold), args.texts)
    print_report(report, error_limit=args.error_limit)
    if args.out is not None:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        print(f"\nwrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
