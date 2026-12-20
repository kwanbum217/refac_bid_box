#!/usr/bin/env python3
"""판정 엔진 변경을 명령 하나로 검증합니다.

한 번 실행으로 세 가지를 냅니다.
1. 고정 골든 공고 세트(원문 인용 근거로 정답이 확정된 4개 업종 공고와 기존 합의
   골드) 판정 정확도.
2. 4개 업종 적격심사 모집단의 `rule_key` 커버리지.
3. 기준 덤프 대비 전체 판정 비교(전이표, 대상 목록 밖 변화 수).

기준 대비 회귀가 있으면 종료 코드 1, 입력·환경 문제면 2 로 끝납니다.

사용법:
    uv run python scripts/judge_verify.py --baseline base.tsv
    uv run python scripts/judge_verify.py base.tsv --targets expected_changes.txt
    uv run python scripts/judge_verify.py --baseline base.tsv --dump-out current.tsv
"""

from __future__ import annotations

import argparse
import contextlib
import csv
import json
import sys
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from scripts.judge_coverage import (  # noqa: E402
    DEFAULT_SINCE,
    Core4Coverage,
    coverage_from_dump,
    load_population_keys,
)
from scripts.judge_dump import (  # noqa: E402
    DumpRow,
    NoticeMeta,
    dump_notices,
    iter_store_keys,
    load_db_meta,
    load_meta,
    normalize_key,
    parse_day,
    read_dump,
    split_key,
    write_dump,
)
from scripts.text_store import resolve_text_store_root  # noqa: E402

SCHEMA = "JUDGE_VERIFY_V1"
DEFAULT_CITATION_GOLDEN = PROJECT_ROOT / "docs" / "analysis" / "core4_cite_20261213.tsv"
DEFAULT_GOLD_RESULTS = PROJECT_ROOT / "data" / "judge_autopilot" / "gold_results.json"
DEFAULT_GOLD_STORE = PROJECT_ROOT / "data" / "judge_gold"
VERDICT_CODES = frozenset({"qualification", "not_qualification", "undetermined"})
GATE_VERDICT_MAP = {
    "positive": "qualification",
    "negative": "not_qualification",
    "partial_reference": "undetermined",
}


@dataclass(frozen=True)
class GoldenCase:
    key: str
    expected_verdict: str
    expected_rule_key: str
    source: str
    notice_date: date | None = None
    estimated_price: int | None = None


@dataclass(frozen=True)
class GoldenReport:
    total: int
    correct: int
    missing: int
    baseline_correct: int
    by_source: dict[str, dict[str, int]]
    mismatches: list[dict[str, str]]
    regressed: list[str]
    improved: list[str]

    @property
    def accuracy(self) -> float:
        return self.correct / self.total if self.total else 0.0

    @property
    def baseline_accuracy(self) -> float:
        return self.baseline_correct / self.total if self.total else 0.0

    def as_dict(self) -> dict[str, Any]:
        return {
            "total": self.total,
            "correct": self.correct,
            "missing": self.missing,
            "accuracy": self.accuracy,
            "baseline_correct": self.baseline_correct,
            "baseline_accuracy": self.baseline_accuracy,
            "by_source": self.by_source,
            "mismatches": self.mismatches,
            "regressed": self.regressed,
            "improved": self.improved,
        }


@dataclass(frozen=True)
class DiffReport:
    baseline_rows: int
    current_rows: int
    shared: int
    baseline_only: list[str]
    current_only: list[str]
    changes: list[dict[str, Any]]
    transitions: list[dict[str, Any]]
    changed_transitions: list[dict[str, Any]]
    rule_key_changed: int
    outside_targets: list[str]
    targeted_changes: list[str]
    targets: int

    @property
    def changed(self) -> int:
        return len(self.changes)

    def as_dict(self) -> dict[str, Any]:
        return {
            "baseline_rows": self.baseline_rows,
            "current_rows": self.current_rows,
            "shared": self.shared,
            "baseline_only": self.baseline_only,
            "current_only": self.current_only,
            "changed": self.changed,
            "rule_key_changed": self.rule_key_changed,
            "outside_targets": len(self.outside_targets),
            "outside_target_keys": self.outside_targets,
            "targeted_changes": self.targeted_changes,
            "targets": self.targets,
            "transitions": self.transitions,
            "changed_transitions": self.changed_transitions,
            "changes": self.changes,
        }


def _parse_price(value: Any) -> int | None:
    if value in (None, ""):
        return None
    try:
        price = int(Decimal(str(value).replace(",", "").replace("원", "").strip()))
    except (InvalidOperation, ValueError):
        return None
    return price if price > 0 else None


def _field(record: Mapping[str, Any], *names: str) -> str:
    for name in names:
        value = record.get(name)
        if value is not None and str(value).strip():
            return str(value).strip()
    return ""


def load_citation_golden(path: Path) -> list[GoldenCase]:
    """`core4_cite_20261213.tsv` 형식의 고정 인용 정답표를 읽습니다."""
    cases: list[GoldenCase] = []
    with Path(path).open(encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle, delimiter="\t")
        for row in reader:
            cleaned = {str(key).strip(): (value or "") for key, value in row.items() if key}
            if _field(cleaned, "판정") != "확정":
                continue
            expected_key = _field(cleaned, "기대 키")
            key = normalize_key(_field(cleaned, "공고번호_차수", "공고번호:차수", "key"))
            if not expected_key or split_key(key) is None:
                continue
            cases.append(
                GoldenCase(
                    key=key,
                    expected_verdict="qualification",
                    expected_rule_key=expected_key,
                    source="citation",
                    notice_date=parse_day(_field(cleaned, "공고일")),
                    estimated_price=_parse_price(_field(cleaned, "추정가격")),
                )
            )
    return cases


def load_gold_results(path: Path) -> list[GoldenCase]:
    """합의 골드 결과(`gold_results.json`) 또는 게이트 골드 목록을 읽습니다."""
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    records: Sequence[Any]
    if isinstance(payload, Mapping) and isinstance(payload.get("cases"), list):
        records = payload["cases"]
    elif isinstance(payload, list):
        records = payload
    else:
        records = []
    cases: list[GoldenCase] = []
    for record in records:
        if not isinstance(record, Mapping):
            continue
        if record.get("bid_no") and record.get("ord") and record.get("verdict"):
            key = normalize_key(f"{record['bid_no']}_{record['ord']}")
            verdict = GATE_VERDICT_MAP.get(str(record["verdict"]))
            if verdict is None or split_key(key) is None:
                continue
            cases.append(
                GoldenCase(
                    key=key,
                    expected_verdict=verdict,
                    expected_rule_key="",
                    source="consensus",
                )
            )
            continue
        key = normalize_key(str(record.get("key") or ""))
        expected = str(record.get("expected") or "").strip()
        if not key or expected not in VERDICT_CODES or split_key(key) is None:
            continue
        cases.append(
            GoldenCase(
                key=key,
                expected_verdict=expected,
                expected_rule_key="",
                source=str(record.get("source") or "consensus"),
            )
        )
    return cases


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    records: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        with contextlib.suppress(json.JSONDecodeError):
            parsed = json.loads(line)
            if isinstance(parsed, dict):
                records.append(parsed)
    return records


def load_gold_store(root: Path) -> list[GoldenCase]:
    """사람 검수와 자동 합의 골드 저장소(`data/judge_gold`)를 읽습니다."""
    base = Path(root)
    if base.is_dir():
        auto_path = base / "auto_method_reclass.jsonl"
        human_path = base / "human_method_reclass.jsonl"
    else:
        auto_path = base
        human_path = Path()
    expected: dict[str, tuple[str, str]] = {}
    for record in _read_jsonl(auto_path):
        if record.get("invalidated"):
            continue
        key = normalize_key(str(record.get("key") or ""))
        code = str(record.get("code") or "").strip()
        if key and code in VERDICT_CODES and split_key(key) is not None:
            expected[key] = (code, "auto_gold")
    for record in _read_jsonl(human_path):
        key = normalize_key(str(record.get("key") or ""))
        code = str(record.get("code") or "").strip()
        if key and code in VERDICT_CODES and split_key(key) is not None:
            expected[key] = (code, "human_gold")
    return [
        GoldenCase(
            key=key,
            expected_verdict=code,
            expected_rule_key="",
            source=source,
        )
        for key, (code, source) in sorted(expected.items())
    ]


def load_target_list(path: Path) -> list[str]:
    targets: list[str] = []
    seen: set[str] = set()
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        raw_key = stripped.split("\t")[0]
        key = normalize_key(raw_key)
        if key and key not in seen:
            seen.add(key)
            targets.append(key)
    return targets


def _matches_case(case: GoldenCase, row: DumpRow | None) -> bool:
    if row is None:
        return False
    if row.verdict != case.expected_verdict:
        return False
    return not case.expected_rule_key or row.rule_key == case.expected_rule_key


def evaluate_golden(
    cases: Sequence[GoldenCase],
    current_rows: Mapping[str, DumpRow],
    baseline_rows: Mapping[str, DumpRow],
) -> GoldenReport:
    total = len(cases)
    correct = 0
    missing = 0
    baseline_correct = 0
    by_source: dict[str, dict[str, int]] = {}
    mismatches: list[dict[str, str]] = []
    regressed: list[str] = []
    improved: list[str] = []
    seen_regressed: set[str] = set()
    seen_improved: set[str] = set()
    for case in cases:
        source_stats = by_source.setdefault(
            case.source,
            {"total": 0, "correct": 0, "missing": 0, "baseline_correct": 0},
        )
        source_stats["total"] += 1
        current = current_rows.get(case.key)
        baseline = baseline_rows.get(case.key)
        current_ok = _matches_case(case, current)
        baseline_ok = _matches_case(case, baseline)
        if current is None:
            missing += 1
            source_stats["missing"] += 1
        if current_ok:
            correct += 1
            source_stats["correct"] += 1
        else:
            mismatches.append(
                {
                    "key": case.key,
                    "source": case.source,
                    "expected_verdict": case.expected_verdict,
                    "expected_rule_key": case.expected_rule_key,
                    "actual_verdict": current.verdict if current else "",
                    "actual_rule_key": current.rule_key if current else "",
                }
            )
        if baseline_ok:
            baseline_correct += 1
            source_stats["baseline_correct"] += 1
        if baseline_ok and not current_ok and case.key not in seen_regressed:
            seen_regressed.add(case.key)
            regressed.append(case.key)
        if current_ok and not baseline_ok and case.key not in seen_improved:
            seen_improved.add(case.key)
            improved.append(case.key)
    return GoldenReport(
        total=total,
        correct=correct,
        missing=missing,
        baseline_correct=baseline_correct,
        by_source=by_source,
        mismatches=mismatches,
        regressed=regressed,
        improved=improved,
    )


def _counter_rows(counter: Counter[tuple[str, str]]) -> list[dict[str, Any]]:
    return [
        {"from": before, "to": after, "count": count}
        for (before, after), count in sorted(counter.items())
    ]


def compare_dump(
    baseline_rows: Mapping[str, DumpRow],
    current_rows: Mapping[str, DumpRow],
    targets: Sequence[str],
) -> DiffReport:
    baseline_keys = set(baseline_rows)
    current_keys = set(current_rows)
    shared = sorted(baseline_keys & current_keys)
    target_set = set(targets)
    transitions: Counter[tuple[str, str]] = Counter()
    changed_transitions: Counter[tuple[str, str]] = Counter()
    changes: list[dict[str, Any]] = []
    outside: list[str] = []
    targeted: list[str] = []
    rule_key_changed = 0
    for key in shared:
        before = baseline_rows[key]
        after = current_rows[key]
        transitions[(before.verdict, after.verdict)] += 1
        if before.rule_key != after.rule_key:
            rule_key_changed += 1
        if before.verdict == after.verdict and before.rule_key == after.rule_key:
            continue
        changed_transitions[(before.verdict, after.verdict)] += 1
        is_targeted = key in target_set
        changes.append(
            {
                "key": key,
                "from_verdict": before.verdict,
                "to_verdict": after.verdict,
                "from_rule_key": before.rule_key,
                "to_rule_key": after.rule_key,
                "targeted": is_targeted,
            }
        )
        if is_targeted:
            targeted.append(key)
        else:
            outside.append(key)
    return DiffReport(
        baseline_rows=len(baseline_rows),
        current_rows=len(current_rows),
        shared=len(shared),
        baseline_only=sorted(baseline_keys - current_keys),
        current_only=sorted(current_keys - baseline_keys),
        changes=changes,
        transitions=_counter_rows(transitions),
        changed_transitions=_counter_rows(changed_transitions),
        rule_key_changed=rule_key_changed,
        outside_targets=outside,
        targeted_changes=targeted,
        targets=len(target_set),
    )


def _coverage_lost_keys(baseline: Core4Coverage, current: Core4Coverage) -> list[str]:
    current_covered = set(current.covered_keys)
    return [key for key in baseline.covered_keys if key not in current_covered]


def format_report(
    golden: GoldenReport,
    coverage_baseline: Core4Coverage,
    coverage_current: Core4Coverage,
    diff: DiffReport,
    regressions: Sequence[Mapping[str, Any]],
) -> str:
    lines: list[str] = ["[골든 정확도]"]
    lines.append(
        f"  전체 {golden.correct}/{golden.total} ({golden.accuracy * 100:.1f}%), "
        f"기준 {golden.baseline_correct}/{golden.total} ({golden.baseline_accuracy * 100:.1f}%)"
    )
    for source, stats in sorted(golden.by_source.items()):
        total = stats["total"] or 1
        lines.append(
            f"  {source}: {stats['correct']}/{stats['total']} "
            f"({stats['correct'] / total * 100:.1f}%), 누락 {stats['missing']}건"
        )
    if golden.regressed:
        lines.append(f"  회귀한 골든 키 {len(golden.regressed)}건: {', '.join(golden.regressed)}")
    if golden.mismatches:
        lines.append("  불일치:")
        for item in golden.mismatches[:20]:
            expected = item["expected_verdict"]
            if item["expected_rule_key"]:
                expected = f"{expected}/{item['expected_rule_key']}"
            actual = item["actual_verdict"] or "누락"
            if item["actual_rule_key"]:
                actual = f"{actual}/{item['actual_rule_key']}"
            lines.append(f"    - {item['key']} ({item['source']}): 기대 {expected}, 실제 {actual}")

    lines.append("[4개 업종 키 커버리지]")
    lines.append(
        f"  모집단 {coverage_current.total}건, 원문 있음 {coverage_current.text_available}건, "
        f"키 있음 {coverage_current.covered}건 ({coverage_current.rate * 100:.1f}%)"
    )
    lines.append(
        f"  기준 키 있음 {coverage_baseline.covered}건 "
        f"({coverage_baseline.rate * 100:.1f}%) -> 현재 {coverage_current.covered}건 "
        f"({coverage_current.rate * 100:.1f}%)"
    )
    lost = _coverage_lost_keys(coverage_baseline, coverage_current)
    if lost:
        lines.append(f"  잃은 키 {len(lost)}건: {', '.join(lost)}")

    lines.append("[기준 덤프 비교]")
    lines.append(f"  기준 {diff.baseline_rows}행, 현재 {diff.current_rows}행, 공유 {diff.shared}건")
    lines.append(
        f"  변화 {diff.changed}건 (대상 목록 밖 {len(diff.outside_targets)}건, "
        f"대상 목록 안 {len(diff.targeted_changes)}건), rule_key 변화 {diff.rule_key_changed}건"
    )
    lines.append("  수집 변동(회귀 판정 제외):")
    lines.append(f"    기준에만 있는 키 {len(diff.baseline_only)}건")
    if diff.baseline_only:
        lines.append(f"      - {', '.join(diff.baseline_only[:20])}")
    lines.append(f"    현재에만 있는 키 {len(diff.current_only)}건")
    if diff.current_only:
        lines.append(f"      - {', '.join(diff.current_only[:20])}")
    if diff.changed_transitions:
        lines.append("  전이표(변화):")
        for item in diff.changed_transitions:
            lines.append(f"    {item['from']} -> {item['to']}: {item['count']}건")
    else:
        lines.append("  전이표(변화): 없음")
    if diff.transitions:
        lines.append("  전이표(전체):")
        for item in diff.transitions:
            lines.append(f"    {item['from']} -> {item['to']}: {item['count']}건")

    lines.append("[판정]")
    if regressions:
        lines.append(f"  회귀 {len(regressions)}건 (종료 코드 1)")
        for item in regressions:
            detail = item.get("detail") or ""
            keys = item.get("keys") or []
            suffix = f": {', '.join(keys[:10])}" if keys else ""
            lines.append(f"    - {item['kind']}{suffix} {detail}".rstrip())
    else:
        lines.append("  회귀 없음 (종료 코드 0)")
    return "\n".join(lines)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="판정 엔진 변경을 골든 정확도·4개 업종 키 커버리지·기준 덤프 비교로 검증합니다.",
    )
    parser.add_argument("baseline_positional", nargs="?", help="기준 덤프 TSV 경로")
    parser.add_argument(
        "--baseline", dest="baseline_option", default=None, help="기준 덤프 TSV 경로"
    )
    parser.add_argument("--text-store", default=None, help="공고 첨부 텍스트 저장소 경로")
    parser.add_argument("--meta", default=None, help="공고 메타 JSON 경로")
    parser.add_argument(
        "--golden",
        default=None,
        help="고정 골든 정답표 TSV 경로(기본 docs/analysis/core4_cite_20261213.tsv)",
    )
    parser.add_argument(
        "--gold-results",
        default=None,
        help="합의 골드 결과 JSON 경로(기본 data/judge_autopilot/gold_results.json, 있으면)",
    )
    parser.add_argument(
        "--gold-store",
        default=None,
        help="골드 저장소 경로(기본 data/judge_gold, 있으면)",
    )
    parser.add_argument("--population", default=None, help="4개 업종 모집단 키 목록 파일(DB 대신)")
    parser.add_argument("--since", default=DEFAULT_SINCE, help="모집단 공고일 하한 YYYY-MM-DD")
    parser.add_argument("--until", default=None, help="모집단 공고일 상한 YYYY-MM-DD(포함)")
    parser.add_argument("--targets", default=None, help="변화가 허용된 대상 키 목록 파일")
    parser.add_argument("--dump-out", default=None, help="현재 판정 덤프를 쓸 경로")
    parser.add_argument("--json-out", default=None, help="검증 결과 JSON 을 쓸 경로")
    return parser


def _resolve_arg_path(value: str | None) -> Path | None:
    if value is None:
        return None
    path = Path(value).expanduser()
    return path if path.is_absolute() else Path.cwd() / path


def _load_golden_cases(
    golden_arg: str | None,
    gold_results_arg: str | None,
    gold_store_arg: str | None,
) -> list[GoldenCase]:
    cases: list[GoldenCase] = []
    citation_path = (
        _resolve_arg_path(golden_arg)
        if golden_arg is not None
        else DEFAULT_CITATION_GOLDEN
        if DEFAULT_CITATION_GOLDEN.is_file()
        else None
    )
    if golden_arg is not None and (citation_path is None or not citation_path.is_file()):
        raise FileNotFoundError(f"골든 정답표가 없습니다: {golden_arg}")
    if citation_path is not None:
        cases.extend(load_citation_golden(citation_path))

    if gold_results_arg is not None:
        results_path = _resolve_arg_path(gold_results_arg)
        if results_path is not None and results_path.is_file():
            cases.extend(load_gold_results(results_path))
    elif DEFAULT_GOLD_RESULTS.is_file():
        cases.extend(load_gold_results(DEFAULT_GOLD_RESULTS))

    if gold_store_arg is not None:
        store_path = _resolve_arg_path(gold_store_arg)
        if store_path is not None and store_path.exists():
            cases.extend(load_gold_store(store_path))
    elif DEFAULT_GOLD_STORE.exists():
        cases.extend(load_gold_store(DEFAULT_GOLD_STORE))
    return cases


def _merge_golden_meta(metas: dict[str, NoticeMeta], cases: Sequence[GoldenCase]) -> None:
    for case in cases:
        existing = metas.get(case.key)
        if existing is None:
            metas[case.key] = NoticeMeta(
                notice_date=case.notice_date,
                estimated_price=case.estimated_price,
            )
            continue
        if existing.notice_date is None and case.notice_date is not None:
            metas[case.key] = NoticeMeta(
                notice_date=case.notice_date,
                estimated_price=existing.estimated_price or case.estimated_price,
                registration_standard=existing.registration_standard,
                registration_method_name=existing.registration_method_name,
            )


def _write_json(path: Path, payload: Mapping[str, Any]) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    if args.baseline_positional and args.baseline_option:
        print("기준 덤프 경로를 위치 인자와 --baseline 에 동시에 줄 수 없습니다.", file=sys.stderr)
        return 2
    baseline_arg = args.baseline_option or args.baseline_positional
    if not baseline_arg:
        print("기준 덤프 경로가 필요합니다(--baseline 또는 위치 인자).", file=sys.stderr)
        return 2
    baseline_path = _resolve_arg_path(baseline_arg)
    if baseline_path is None or not baseline_path.is_file():
        print(f"기준 덤프 파일이 없습니다: {baseline_arg}", file=sys.stderr)
        return 2

    root = resolve_text_store_root(args.text_store)
    if not root.is_dir():
        print(f"텍스트 저장소가 없습니다: {root}", file=sys.stderr)
        return 2

    try:
        baseline_rows = read_dump(baseline_path)
        golden_cases = _load_golden_cases(args.golden, args.gold_results, args.gold_store)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"입력 파일을 읽을 수 없습니다: {exc}", file=sys.stderr)
        return 2
    if not golden_cases:
        print("골든 공고 세트가 비어 있습니다.", file=sys.stderr)
        return 2

    if args.meta:
        try:
            metas = load_meta(_resolve_arg_path(args.meta))
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            print(f"메타 파일을 읽을 수 없습니다: {exc}", file=sys.stderr)
            return 2
    else:
        store_keys = iter_store_keys(root)
        metas = load_db_meta([*store_keys, *(case.key for case in golden_cases)])
    _merge_golden_meta(metas, golden_cases)

    store_keys = iter_store_keys(root)
    current_rows = dump_notices(root, metas=metas, keys=store_keys)
    if args.dump_out:
        write_dump(_resolve_arg_path(args.dump_out) or Path(args.dump_out), current_rows)

    try:
        population_keys = load_population_keys(
            population_path=_resolve_arg_path(args.population) if args.population else None,
            since=args.since,
            until=args.until,
        )
    except Exception as exc:
        print(f"4개 업종 모집단을 읽을 수 없습니다: {exc}", file=sys.stderr)
        return 2
    targets = load_target_list(_resolve_arg_path(args.targets)) if args.targets else []

    golden = evaluate_golden(golden_cases, current_rows, baseline_rows)
    coverage_baseline = coverage_from_dump(population_keys, baseline_rows)
    coverage_current = coverage_from_dump(population_keys, current_rows)
    diff = compare_dump(baseline_rows, current_rows, targets)

    regressions: list[dict[str, Any]] = []
    if golden.regressed:
        regressions.append(
            {
                "kind": "golden_regression",
                "detail": f"기준이 맞히고 후보가 틀린 골든 {len(golden.regressed)}건: "
                f"{', '.join(golden.regressed)} (정확도 "
                f"{golden.baseline_correct}/{golden.total} -> {golden.correct}/{golden.total})",
                "keys": golden.regressed,
            }
        )
    lost_keys = _coverage_lost_keys(coverage_baseline, coverage_current)
    if coverage_current.covered < coverage_baseline.covered or lost_keys:
        regressions.append(
            {
                "kind": "coverage_drop",
                "detail": f"키 커버리지 {coverage_baseline.covered} -> {coverage_current.covered}",
                "keys": lost_keys,
            }
        )
    if diff.outside_targets:
        regressions.append(
            {
                "kind": "outside_target_changes",
                "detail": f"대상 목록 밖 변화 {len(diff.outside_targets)}건",
                "keys": diff.outside_targets,
            }
        )
    exit_code = 1 if regressions else 0

    report: dict[str, Any] = {
        "schema": SCHEMA,
        "text_store": str(root),
        "baseline": str(baseline_path),
        "population_source": str(args.population) if args.population else "db",
        "since": args.since,
        "until": args.until,
        "golden": golden.as_dict(),
        "coverage": {
            "population": coverage_current.total,
            "text_available": coverage_current.text_available,
            "baseline_covered": coverage_baseline.covered,
            "current_covered": coverage_current.covered,
            "baseline_rate": coverage_baseline.rate,
            "current_rate": coverage_current.rate,
            "lost_keys": lost_keys,
            "missing_text_keys": list(coverage_current.missing_text_keys),
            "missing_key_keys": list(coverage_current.missing_key_keys),
        },
        "diff": diff.as_dict(),
        "collection_drift": {
            "baseline_only": diff.baseline_only,
            "current_only": diff.current_only,
        },
        "regressions": regressions,
        "exit_code": exit_code,
    }
    print(format_report(golden, coverage_baseline, coverage_current, diff, regressions))
    if args.json_out:
        _write_json(_resolve_arg_path(args.json_out) or Path(args.json_out), report)
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
