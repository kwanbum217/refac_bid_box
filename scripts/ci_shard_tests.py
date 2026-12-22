#!/usr/bin/env python3
"""전량 시험을 결정적 조각으로 나누고 조각 결과를 대조하는 시험용 도구.

- plan: 시험 파일을 저장된 소요 시간 가중치로 8개 조각에 배분합니다.
- 조각 실행: pytest 플러그인으로 각 조각의 시험 ID, 결과, 파일별 소요 시간을 JSON 으로 남깁니다.
- verify: 조각 결과를 한 번에 수집한 전체 시험 목록과 대조합니다.
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import re
import sys
import time
from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any

SHARD_IDS: tuple[str, ...] = (
    "unit-0",
    "unit-1",
    "unit-2",
    "unit-3",
    "unit-4",
    "unit-5",
    "mysql",
    "e2e",
)
MYSQL_SHARD_ID = "mysql"
E2E_SHARD_ID = "e2e"
CROSS_PLATFORM_SHARD_IDS: tuple[str, ...] = (
    "unit-0",
    "unit-1",
    "unit-2",
    "unit-3",
    "unit-4",
    "unit-5",
    MYSQL_SHARD_ID,
)
SUITE_SHARD_IDS: dict[str, tuple[str, ...]] = {
    "full": SHARD_IDS,
    "cross-platform": CROSS_PLATFORM_SHARD_IDS,
}
SUITE_EXCLUDED_CATEGORIES: dict[str, frozenset[str]] = {
    "full": frozenset(),
    "cross-platform": frozenset({E2E_SHARD_ID}),
}
SPLIT_TEST_FILES: frozenset[str] = frozenset({"tests/test_retrain_pipeline_e2e.py"})
# MYSQL_TEST_URL 과 ngram 초기 스키마로 실제 통과가 확인된 파일만 mysql 조각에 둡니다.
# 2026-12-22 GitHub Actions run 51007585936 에서 91건 통과한 파일들입니다.
# tests/test_rag_parallel_aggregates.py 는 sucsf_bid_rate 열이 없어 실패했으므로
# 환경변수 없는 단위 조각에서 건너뛰게 둡니다.
MYSQL_SHARD_FILES: frozenset[str] = frozenset(
    {
        "tests/mysql_real/test_method_reclass_mysql.py",
        "tests/mysql_real/test_scope_union_mysql.py",
        "tests/test_institution_name_resolution.py",
        "tests/test_mysql_concurrency.py",
        "tests/test_mysql_industry_noise_equiv_20261221.py",
        "tests/test_mysql_integration_queries.py",
        "tests/test_ngram_prefilter_equivalence.py",
    }
)
DEFAULT_WEIGHTS_PATH = Path("scripts/ci_shard_weights.json")
RESULT_FILE_TEMPLATE = "shard-result-{shard}.json"
RESULT_PATH_ENV = "CI_SHARD_RESULT_PATH"
SHARD_ID_ENV = "CI_SHARD_ID"
_ANSI_PATTERN = re.compile(r"\x1b\[[0-9;]*m")


def discover_test_files(root: Path, tests_dir: str = "tests") -> list[str]:
    """저장소 기준 상대 경로로 모든 test_*.py 파일을 정렬해 돌려줍니다."""
    base = Path(root) / tests_dir
    if not base.is_dir():
        return []
    return sorted(
        path.relative_to(root).as_posix() for path in base.rglob("test_*.py") if path.is_file()
    )


def classify_test_file(root: Path, rel_path: str) -> str:
    """시험 파일을 unit, mysql, e2e 조각 종류로 분류합니다."""
    del root
    if rel_path.startswith("tests/e2e/"):
        return "e2e"
    if rel_path in MYSQL_SHARD_FILES:
        return "mysql"
    return "unit"


def normalize_node_id(node_id: str) -> str:
    """첫 '::' 앞의 파일 경로 구분자만 '/' 로 맞추고 시험 이름은 원문을 유지합니다."""
    cleaned = _ANSI_PATTERN.sub("", str(node_id)).strip()
    file_part, separator, test_part = cleaned.partition("::")
    normalized_file = file_part.replace("\\", "/")
    return normalized_file + separator + test_part


def split_test_node_names(path: Path) -> list[str]:
    """파일 최상위의 test_ 함수 이름을 AST 로 뽑아 시험 단위 ID 를 만듭니다."""
    tree = ast.parse(Path(path).read_text(encoding="utf-8"))
    return [
        node.name
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name.startswith("test_")
    ]


def load_weights(weights_path: Path) -> dict[str, float]:
    path = Path(weights_path)
    if not path.is_file():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    raw: dict[str, Any]
    if isinstance(data, dict) and isinstance(data.get("weights"), dict):
        raw = data["weights"]
    elif isinstance(data, dict):
        raw = data
    else:
        raw = {}
    weights: dict[str, float] = {}
    for key, value in raw.items():
        if isinstance(key, str) and isinstance(value, (int, float)) and value > 0:
            weights[key.replace("\\", "/")] = float(value)
    return weights


def load_split_node_weights(weights_path: Path) -> dict[str, float]:
    """나눈 시험 파일의 노드별 실측 가중치를 읽습니다."""
    path = Path(weights_path)
    if not path.is_file():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    raw = data.get("split_nodes") if isinstance(data, dict) else None
    if not isinstance(raw, dict):
        return {}
    node_weights: dict[str, float] = {}
    for key, value in raw.items():
        if isinstance(key, str) and isinstance(value, (int, float)) and value > 0:
            node_weights[key.replace("\\", "/")] = float(value)
    return node_weights


def median_weight(weights: dict[str, float]) -> float:
    """가중치가 없는 새 파일에 적용할 중앙값을 계산합니다."""
    if not weights:
        return 1.0
    values = sorted(weights.values())
    middle = len(values) // 2
    if len(values) % 2:
        return round(values[middle], 6)
    return round((values[middle - 1] + values[middle]) / 2, 6)


def build_plan(
    root: Path = Path("."),
    weights_path: Path | None = None,
    shard_ids: Sequence[str] | None = None,
    suite: str = "full",
) -> dict[str, Any]:
    """모든 시험 파일을 정확히 한 조각에 배정한 결정적 계획을 돌려줍니다."""
    root = Path(root)
    if suite not in SUITE_SHARD_IDS:
        raise ValueError(f"알 수 없는 시험 묶음입니다: {suite}")
    shard_ids = SUITE_SHARD_IDS[suite] if shard_ids is None else tuple(shard_ids)
    excluded_categories = SUITE_EXCLUDED_CATEGORIES[suite]
    if weights_path is None:
        weights_path = root / DEFAULT_WEIGHTS_PATH
    weights = load_weights(Path(weights_path))
    split_node_weights = load_split_node_weights(Path(weights_path))
    median = median_weight(weights)
    discovered = [
        rel
        for rel in discover_test_files(root)
        if classify_test_file(root, rel) not in excluded_categories
    ]
    unknown_weight_files = [rel for rel in discovered if rel not in weights]

    unit_ids = [sid for sid in shard_ids if sid not in {MYSQL_SHARD_ID, E2E_SHARD_ID}]
    if not unit_ids:
        raise ValueError("일반 조각 ID 가 하나도 없습니다")
    if len(shard_ids) != len(set(shard_ids)):
        raise ValueError("조각 ID 가 중복되었습니다")

    unit_units: list[tuple[str, str, float]] = []
    specialized: dict[str, list[tuple[str, float]]] = {
        MYSQL_SHARD_ID: [],
        E2E_SHARD_ID: [],
    }
    split_node_counts: dict[str, int] = {}

    for rel_path in discovered:
        weight = weights.get(rel_path, median)
        category = classify_test_file(root, rel_path)
        if category in specialized:
            specialized[category].append((rel_path, weight))
            continue
        if rel_path in SPLIT_TEST_FILES:
            names = split_test_node_names(root / rel_path)
            if not names:
                raise ValueError(f"나눌 시험 단위가 없습니다: {rel_path}")
            split_node_counts[rel_path] = len(names)
            known = [split_node_weights.get(f"{rel_path}::{name}") for name in names]
            known_sum = sum(value for value in known if value is not None)
            unknown_count = sum(1 for value in known if value is None)
            fallback = max((weight - known_sum) / unknown_count, 0.01) if unknown_count else 0.01
            for name, node_weight in zip(names, known, strict=True):
                resolved = node_weight if node_weight is not None else fallback
                unit_units.append((f"{rel_path}::{name}", rel_path, resolved))
        else:
            unit_units.append((rel_path, rel_path, weight))

    loads: dict[str, float] = dict.fromkeys(shard_ids, 0.0)
    targets: dict[str, list[str]] = {sid: [] for sid in shard_ids}
    shard_files: dict[str, list[str]] = {sid: [] for sid in shard_ids}

    unit_index = {sid: index for index, sid in enumerate(unit_ids)}
    for target, rel_path, weight in sorted(unit_units, key=lambda item: (-item[2], item[0])):
        chosen = min(unit_ids, key=lambda sid: (round(loads[sid], 9), unit_index[sid]))
        loads[chosen] += weight
        targets[chosen].append(target)
        if rel_path not in shard_files[chosen]:
            shard_files[chosen].append(rel_path)

    for sid in (MYSQL_SHARD_ID, E2E_SHARD_ID):
        if sid not in targets:
            continue
        for rel_path, weight in sorted(specialized[sid]):
            targets[sid].append(rel_path)
            shard_files[sid].append(rel_path)
            loads[sid] += weight

    assigned_counts: Counter[str] = Counter()
    for sid in shard_ids:
        for target in targets[sid]:
            assigned_counts[target.split("::", 1)[0]] += 1
    for rel_path in discovered:
        expected_count = split_node_counts.get(rel_path, 1)
        if assigned_counts[rel_path] != expected_count:
            raise ValueError(
                f"시험 파일 배정이 정확히 한 조각이 아닙니다: {rel_path} "
                f"({assigned_counts[rel_path]} != {expected_count})"
            )

    shards = {
        sid: {
            "targets": sorted(targets[sid]),
            "files": sorted(set(shard_files[sid])),
            "total_weight": round(loads[sid], 6),
        }
        for sid in shard_ids
    }
    return {
        "schema": 1,
        "suite": suite,
        "excluded_categories": sorted(excluded_categories),
        "shard_ids": list(shard_ids),
        "shard_count": len(shard_ids),
        "shards": shards,
        "unknown_weight_files": sorted(unknown_weight_files),
        "median_weight": median,
    }


def parse_collected_node_ids(collection_text: str) -> list[str]:
    node_ids: list[str] = []
    for raw_line in collection_text.splitlines():
        line = normalize_node_id(raw_line)
        if line.startswith("tests/") and "::" in line:
            node_ids.append(line)
    return node_ids


def _escape_table_cell(value: str) -> str:
    return " ".join(str(value).split()).replace("|", "\\|")


def verify_results(
    collection_text: str,
    results_dir: Path,
    shard_ids: Sequence[str] = SHARD_IDS,
) -> tuple[bool, list[str], str]:
    """조각 결과가 전체 수집 목록과 정확히 일치하는지 검사하고 요약을 만듭니다."""
    results_dir = Path(results_dir)
    errors: list[str] = []
    expected_list = parse_collected_node_ids(collection_text)
    expected_set = set(expected_list)
    if not expected_list:
        errors.append("전체 시험 목록이 비어 있습니다(수집 결과 파일 확인 필요)")

    executed: list[tuple[str, str, str]] = []
    skipped: list[tuple[str, str, str]] = []
    per_shard: dict[str, dict[str, int]] = {}
    file_durations: defaultdict[str, float] = defaultdict(float)

    for shard_id in shard_ids:
        result_path = results_dir / RESULT_FILE_TEMPLATE.format(shard=shard_id)
        counts = {"passed": 0, "failed": 0, "skipped": 0, "error": 0}
        per_shard[shard_id] = counts
        if not result_path.is_file():
            errors.append(
                f"{shard_id} 조각 결과 파일이 없습니다(취소되었거나 업로드되지 않음): "
                f"{result_path.name}"
            )
            continue
        try:
            payload = json.loads(result_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            errors.append(f"{shard_id} 조각 결과 파일을 읽지 못했습니다: {exc}")
            continue
        if not isinstance(payload, dict):
            errors.append(f"{shard_id} 조각 결과 형식이 객체가 아닙니다")
            continue
        if payload.get("shard") != shard_id:
            errors.append(f"{shard_id} 조각 결과의 shard 값이 다릅니다: {payload.get('shard')!r}")
        if payload.get("complete") is not True:
            errors.append(
                f"{shard_id} 조각이 완료되지 않았습니다(complete != true, "
                f"exitstatus={payload.get('pytest_exitstatus')})"
            )
        tests = payload.get("tests")
        if not isinstance(tests, list):
            errors.append(f"{shard_id} 조각 결과에 tests 목록이 없습니다")
            tests = []
        for item in tests:
            if not isinstance(item, dict):
                errors.append(f"{shard_id} 조각 결과 항목 형식이 잘못되었습니다")
                continue
            raw_node_id = item.get("nodeid")
            outcome = str(item.get("outcome", "unknown"))
            if not isinstance(raw_node_id, str) or not raw_node_id:
                errors.append(f"{shard_id} 조각 결과에 nodeid 가 없는 항목이 있습니다")
                continue
            node_id = normalize_node_id(raw_node_id)
            executed.append((node_id, shard_id, outcome))
            if outcome == "passed":
                counts["passed"] += 1
            elif outcome == "failed":
                counts["failed"] += 1
            elif outcome in {"skipped", "xfailed", "xfail"}:
                counts["skipped"] += 1
                skipped.append((node_id, shard_id, str(item.get("reason", ""))))
            else:
                counts["error"] += 1
        durations = payload.get("file_durations")
        if isinstance(durations, dict):
            for file_path, seconds in durations.items():
                if isinstance(file_path, str) and isinstance(seconds, (int, float)):
                    file_durations[file_path.replace("\\", "/")] += float(seconds)

    executed_ids = [node_id for node_id, _shard, _outcome in executed]
    executed_counts = Counter(executed_ids)
    duplicates = sorted(node_id for node_id, count in executed_counts.items() if count > 1)
    if duplicates:
        errors.append(
            f"중복 실행된 시험이 {len(duplicates)}건 있습니다: " + ", ".join(duplicates[:10])
        )
    missing = sorted(expected_set - set(executed_ids))
    if missing:
        errors.append(f"빠진 시험이 {len(missing)}건 있습니다: " + ", ".join(missing[:10]))
    extra = sorted(set(executed_ids) - expected_set)
    if extra:
        errors.append(f"예상하지 않은 시험이 {len(extra)}건 있습니다: " + ", ".join(extra[:10]))

    lines: list[str] = [
        "# 전량 시험 조각 대조 요약",
        "",
        f"- 전체 수집 시험: {len(expected_set)}건",
        f"- 조각 수: {len(shard_ids)}개",
        f"- 조각이 보고한 시험: {len(executed_ids)}건",
        f"- 건너뛴 시험: {len(skipped)}건",
        f"- 판정: {'통과' if not errors else '실패'}",
    ]
    if errors:
        lines.extend(["", "## 실패 사유", ""])
        lines.extend(f"- {error}" for error in errors)

    lines.extend(
        [
            "",
            "## 조각별 결과",
            "",
            "| 조각 | 통과 | 실패 | 건너뜀 | 오류 |",
            "| --- | --- | --- | --- | --- |",
        ]
    )
    for shard_id in shard_ids:
        counts = per_shard[shard_id]
        lines.append(
            f"| {shard_id} | {counts['passed']} | {counts['failed']} | "
            f"{counts['skipped']} | {counts['error']} |"
        )

    lines.extend(
        [
            "",
            "## 건너뛴 시험",
            "",
            f"총 {len(skipped)}건입니다. 로컬에서는 통과하지만 CI 환경에서 건너뛴 "
            "시험도 이 목록의 사유로 확인합니다.",
            "",
        ]
    )
    if skipped:
        lines.extend(["| 시험 | 조각 | 사유 |", "| --- | --- | --- |"])
        for node_id, shard_id, reason in skipped:
            lines.append(
                f"| {_escape_table_cell(node_id)} | {shard_id} | "
                f"{_escape_table_cell(reason) or '사유 없음'} |"
            )
    else:
        lines.append("건너뛴 시험이 없습니다.")

    if file_durations:
        lines.extend(
            [
                "",
                "## 오래 걸린 파일 상위 15",
                "",
                "가중치 파일 갱신용 파일별 소요 시간입니다.",
                "",
                "| 파일 | 초 |",
                "| --- | --- |",
            ]
        )
        for file_path, seconds in sorted(
            file_durations.items(), key=lambda item: (-item[1], item[0])
        )[:15]:
            lines.append(f"| {_escape_table_cell(file_path)} | {seconds:.2f} |")

    return len(errors) == 0, errors, "\n".join(lines) + "\n"


# --------------------------------------------------------------------------- #
# pytest 플러그인: 조각별 시험 ID, 결과, 파일별 소요 시간 기록
# --------------------------------------------------------------------------- #

_PLUGIN_RECORDS: dict[str, dict[str, Any]] = {}
_PLUGIN_FILE_DURATIONS: dict[str, float] = {}
_PLUGIN_STARTED_AT: float | None = None


def _plugin_reset() -> None:
    global _PLUGIN_STARTED_AT
    _PLUGIN_RECORDS.clear()
    _PLUGIN_FILE_DURATIONS.clear()
    _PLUGIN_STARTED_AT = None


def _report_reason(report: Any) -> str:
    if report.skipped:
        longrepr = getattr(report, "longrepr", "")
        if isinstance(longrepr, tuple) and len(longrepr) >= 3:
            return str(longrepr[2])
        return str(longrepr)
    if report.failed:
        longrepr_text = getattr(report, "longreprtext", "") or str(getattr(report, "longrepr", ""))
        return " ".join(longrepr_text.splitlines()[:3])[:500]
    return ""


def pytest_configure(config: Any) -> None:
    if os.environ.get(RESULT_PATH_ENV):
        _plugin_reset()
        global _PLUGIN_STARTED_AT
        _PLUGIN_STARTED_AT = time.monotonic()


def pytest_runtest_logreport(report: Any) -> None:
    if not os.environ.get(RESULT_PATH_ENV):
        return
    node_id = normalize_node_id(str(report.nodeid))
    record = _PLUGIN_RECORDS.setdefault(
        node_id,
        {"nodeid": node_id, "outcome": "passed", "reason": "", "duration": 0.0},
    )
    duration = float(getattr(report, "duration", 0.0) or 0.0)
    record["duration"] = round(float(record["duration"]) + duration, 6)
    file_path = node_id.split("::", 1)[0].replace("\\", "/")
    _PLUGIN_FILE_DURATIONS[file_path] = round(
        _PLUGIN_FILE_DURATIONS.get(file_path, 0.0) + duration, 6
    )

    if report.when == "setup":
        if report.skipped:
            record["outcome"] = "skipped"
            record["reason"] = _report_reason(report)
        elif report.failed:
            record["outcome"] = "error"
            record["reason"] = _report_reason(report)
    elif report.when == "call":
        was_xfail = getattr(report, "wasxfail", None)
        if was_xfail:
            if report.skipped:
                record["outcome"] = "xfailed"
                record["reason"] = str(was_xfail)
            elif report.failed:
                record["outcome"] = "failed"
                record["reason"] = _report_reason(report)
            else:
                record["outcome"] = "passed"
        elif report.skipped:
            record["outcome"] = "skipped"
            record["reason"] = _report_reason(report)
        elif report.failed:
            record["outcome"] = "failed"
            record["reason"] = _report_reason(report)
        elif record["outcome"] not in {"failed", "error", "skipped", "xfailed"}:
            record["outcome"] = "passed"
    elif report.when == "teardown" and report.failed:
        record["outcome"] = "error"
        record["reason"] = _report_reason(report)


def write_text_lf(path: Path, text: str) -> None:
    """운영체제와 무관하게 LF 바이트로 UTF-8 텍스트를 씁니다."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)


def pytest_sessionfinish(session: Any, exitstatus: int) -> None:
    result_path_value = os.environ.get(RESULT_PATH_ENV)
    if not result_path_value:
        return
    shard_id = os.environ.get(SHARD_ID_ENV, "")
    duration = 0.0
    if _PLUGIN_STARTED_AT is not None:
        duration = round(time.monotonic() - _PLUGIN_STARTED_AT, 3)
    payload = {
        "schema": 1,
        "shard": shard_id,
        "complete": int(exitstatus) in (0, 1),
        "pytest_exitstatus": int(exitstatus),
        "tests": list(_PLUGIN_RECORDS.values()),
        "file_durations": {
            key: round(value, 4) for key, value in sorted(_PLUGIN_FILE_DURATIONS.items())
        },
        "duration_seconds": duration,
    }
    result_path = Path(result_path_value)
    write_text_lf(result_path, json.dumps(payload, ensure_ascii=False, indent=2))


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #


def _cmd_plan(args: argparse.Namespace) -> int:
    plan = build_plan(
        root=Path(args.root),
        weights_path=Path(args.weights) if args.weights else None,
        suite=args.suite,
    )
    if args.shard not in plan["shards"]:
        print(
            f"알 수 없는 조각 ID 입니다: {args.shard} (가능: {', '.join(plan['shard_ids'])})",
            file=sys.stderr,
        )
        return 2
    targets = plan["shards"][args.shard]["targets"]
    output_text = "\n".join(targets) + ("\n" if targets else "")
    if args.output:
        output_path = Path(args.output)
        write_text_lf(output_path, output_text)
    else:
        print(output_text, end="")
    return 0


def _cmd_verify(args: argparse.Namespace) -> int:
    collection_path = Path(args.collection_file)
    if not collection_path.is_file():
        print(f"전체 시험 목록 파일이 없습니다: {collection_path}", file=sys.stderr)
        return 2
    collection_text = collection_path.read_text(encoding="utf-8", errors="replace")
    shard_ids = tuple(args.shard_ids) if args.shard_ids else SHARD_IDS
    ok, _errors, summary = verify_results(
        collection_text, Path(args.results_dir), shard_ids=shard_ids
    )
    if args.summary_file:
        summary_path = Path(args.summary_file)
        write_text_lf(summary_path, summary)
    print(summary)
    return 0 if ok else 1


def _cmd_plan_json(args: argparse.Namespace) -> int:
    plan = build_plan(
        root=Path(args.root),
        weights_path=Path(args.weights) if args.weights else None,
        suite=args.suite,
    )
    print(json.dumps(plan, ensure_ascii=False, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    plan_parser = subparsers.add_parser("plan", help="한 조각의 시험 대상을 출력합니다")
    plan_parser.add_argument("--shard", required=True, choices=SHARD_IDS)
    plan_parser.add_argument("--suite", choices=sorted(SUITE_SHARD_IDS), default="full")
    plan_parser.add_argument("--output", default="")
    plan_parser.add_argument("--root", default=".")
    plan_parser.add_argument("--weights", default="")
    plan_parser.set_defaults(func=_cmd_plan)

    plan_json_parser = subparsers.add_parser(
        "plan-json", help="전체 조각 계획을 JSON 으로 출력합니다"
    )
    plan_json_parser.add_argument("--suite", choices=sorted(SUITE_SHARD_IDS), default="full")
    plan_json_parser.add_argument("--root", default=".")
    plan_json_parser.add_argument("--weights", default="")
    plan_json_parser.set_defaults(func=_cmd_plan_json)

    verify_parser = subparsers.add_parser("verify", help="조각 결과를 전체 목록과 대조합니다")
    verify_parser.add_argument("--collection-file", required=True)
    verify_parser.add_argument("--results-dir", required=True)
    verify_parser.add_argument("--summary-file", default="")
    verify_parser.add_argument("--shard-ids", nargs="*", default=[])
    verify_parser.set_defaults(func=_cmd_verify)
    return parser


def main(argv: Iterable[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
