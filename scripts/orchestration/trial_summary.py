#!/usr/bin/env python3
"""data/orchestration/ledger.jsonl 의 Astra 체험 요약을 출력한다.

자료가 없거나 분모가 0 이면 비율 대신 "자료 없음"을 적는다. 창이 중간에
리셋된 호출은 사용률 변화 계산에서 빼고 뺀 건수를 함께 적는다.
"""

from __future__ import annotations

import argparse
import json
import math
from collections import Counter
from pathlib import Path
from typing import Any

try:
    from .common import (
        DEFAULT_LEDGER_PATH,
        DEFAULT_ROLES_PATH,
        ConfigError,
        load_roles,
        parse_sheet_config,
        parse_timestamp,
    )
    from .usage_log import load_ledger
except ImportError:
    from common import (  # type: ignore[no-redef]
        DEFAULT_LEDGER_PATH,
        DEFAULT_ROLES_PATH,
        ConfigError,
        load_roles,
        parse_sheet_config,
        parse_timestamp,
    )
    from usage_log import load_ledger  # type: ignore[no-redef]

NO_DATA = "자료 없음"
WINDOW_LABELS = {"five_hour": "5시간", "weekly": "주간"}


def _is_finite_number(value: Any) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return math.isfinite(float(value))


def _is_non_negative_int(value: Any) -> bool:
    return not isinstance(value, bool) and isinstance(value, int) and value >= 0


def _window_usage(entry: dict[str, Any], side: str, name: str) -> tuple[float | None, str | None]:
    side_data = entry.get(side)
    if not isinstance(side_data, dict):
        return None, None
    window = side_data.get(name)
    if not isinstance(window, dict):
        return None, None
    used_raw = window.get("used_percent")
    used: float | None = None
    if _is_finite_number(used_raw) and 0.0 <= float(used_raw) <= 100.0:
        used = float(used_raw)
    resets_raw = window.get("resets_at")
    resets = resets_raw if isinstance(resets_raw, str) and resets_raw.strip() else None
    return used, resets


def _usage_change(entries: list[dict[str, Any]], name: str) -> dict[str, Any]:
    deltas: list[float] = []
    reset_excluded = 0
    incomplete = 0
    for entry in entries:
        start_used, start_resets = _window_usage(entry, "start", name)
        end_used, end_resets = _window_usage(entry, "end", name)
        if start_used is None or end_used is None:
            incomplete += 1
            continue
        if start_resets is None or end_resets is None:
            incomplete += 1
            continue
        if start_resets == end_resets:
            same_window = True
        else:
            try:
                same_window = parse_timestamp(start_resets) == parse_timestamp(end_resets)
            except ValueError:
                incomplete += 1
                continue
        if not same_window:
            reset_excluded += 1
            continue
        deltas.append(end_used - start_used)
    mean = sum(deltas) / len(deltas) if deltas else None
    return {
        "mean": mean,
        "samples": len(deltas),
        "reset_excluded": reset_excluded,
        "incomplete": incomplete,
    }


def _heaviest_task(entries: list[dict[str, Any]]) -> dict[str, Any] | None:
    heaviest: dict[str, Any] | None = None
    for entry in entries:
        tokens = entry.get("tokens")
        total = tokens.get("total_tokens") if isinstance(tokens, dict) else None
        if not _is_non_negative_int(total):
            continue
        if heaviest is None or total > heaviest["value"]:
            heaviest = {
                "task_id": entry.get("task_id"),
                "metric": "total_tokens",
                "value": total,
                "recorded_at": entry.get("recorded_at"),
            }
    if heaviest is not None:
        return heaviest
    for entry in entries:
        duration = entry.get("duration_seconds")
        if not _is_finite_number(duration) or float(duration) < 0:
            continue
        value = float(duration)
        if heaviest is None or value > heaviest["value"]:
            heaviest = {
                "task_id": entry.get("task_id"),
                "metric": "duration_seconds",
                "value": value,
                "recorded_at": entry.get("recorded_at"),
            }
    return heaviest


def _threshold_windows(
    entries: list[dict[str, Any]], sheet: dict[str, Any]
) -> dict[str, dict[str, int]]:
    peaks: dict[tuple[str, str], float] = {}
    for index, entry in enumerate(entries):
        for name in ("five_hour", "weekly"):
            for side in ("start", "end"):
                used, resets = _window_usage(entry, side, name)
                if used is None:
                    continue
                key = resets if resets is not None else f"unknown:{index}:{side}"
                identity = (name, key)
                previous = peaks.get(identity)
                if previous is None or used > previous:
                    peaks[identity] = used
    counts = {
        "warn": {"total": 0, "five_hour": 0, "weekly": 0},
        "block": {"total": 0, "five_hour": 0, "weekly": 0},
    }
    for (name, _), peak in peaks.items():
        config = sheet[name]
        if peak >= config["block_percent"]:
            counts["block"]["total"] += 1
            counts["block"][name] += 1
        elif config["warn_percent"] is not None and peak >= config["warn_percent"]:
            counts["warn"]["total"] += 1
            counts["warn"][name] += 1
    return counts


def summarize(
    entries: list[dict[str, Any]], sheet: dict[str, Any], invalid_lines: int = 0
) -> dict[str, Any]:
    verdict_counter: Counter[str] = Counter()
    block_values: list[int] = []
    recommendation_values: list[int] = []
    confirmed_defects: list[bool] = []
    audit_entries = [entry for entry in entries if entry.get("role") == "audit"]
    judgement_entries = [entry for entry in entries if entry.get("role") != "audit"]
    audit_finding_values: list[int] = []
    for entry in audit_entries:
        finding_count = entry.get("finding_count")
        if not _is_non_negative_int(finding_count):
            finding_count = entry.get("recommendation_count")
        if _is_non_negative_int(finding_count):
            audit_finding_values.append(finding_count)
    for entry in judgement_entries:
        verdict_raw = entry.get("verdict")
        verdict = (
            verdict_raw.strip() if isinstance(verdict_raw, str) and verdict_raw.strip() else "미상"
        )
        verdict_counter[verdict] += 1
        block_count = entry.get("block_count")
        if _is_non_negative_int(block_count):
            block_values.append(block_count)
        recommendation_count = entry.get("recommendation_count")
        if _is_non_negative_int(recommendation_count):
            recommendation_values.append(recommendation_count)
        defect = entry.get("block_was_actual_defect")
        if isinstance(defect, bool):
            confirmed_defects.append(defect)

    confirmed_count = len(confirmed_defects)
    actual_count = sum(1 for value in confirmed_defects if value)
    defect_ratio = actual_count / confirmed_count if confirmed_count else None

    return {
        "record_count": len(entries),
        "invalid_line_count": invalid_lines,
        "audit_call_count": len(audit_entries),
        "audit_finding_count_total": (sum(audit_finding_values) if audit_finding_values else None),
        "audit_finding_count_records": len(audit_finding_values),
        "verdict_counts": dict(verdict_counter),
        "block_count_total": sum(block_values) if block_values else None,
        "block_count_records": len(block_values),
        "recommendation_count_total": (
            sum(recommendation_values) if recommendation_values else None
        ),
        "recommendation_count_records": len(recommendation_values),
        "defect_ratio": defect_ratio,
        "defect_actual": actual_count if confirmed_count else None,
        "defect_confirmed": confirmed_count if confirmed_count else None,
        "usage_change": {
            "five_hour": _usage_change(entries, "five_hour"),
            "weekly": _usage_change(entries, "weekly"),
        },
        "heaviest_task": _heaviest_task(entries),
        "threshold_windows": _threshold_windows(entries, sheet),
        "thresholds": {
            "five_hour": {
                "warn_percent": sheet["five_hour"]["warn_percent"],
                "block_percent": sheet["five_hour"]["block_percent"],
            },
            "weekly": {
                "warn_percent": sheet["weekly"]["warn_percent"],
                "block_percent": sheet["weekly"]["block_percent"],
            },
        },
    }


def _format_change(change: dict[str, Any]) -> str:
    tail = f"리셋 제외 {change['reset_excluded']}건, 자료 부족 {change['incomplete']}건"
    mean = change["mean"]
    if mean is None or change["samples"] == 0:
        return f"{NO_DATA} ({tail})"
    sign = "+" if mean >= 0 else ""
    return f"호출당 평균 {sign}{mean:.2f}%p (표본 {change['samples']}건, {tail})"


def _format_count(value: int | None, records: int | None) -> str:
    if value is None:
        return NO_DATA
    return f"{value} (기록 {records}건)"


def format_human(summary: dict[str, Any]) -> str:
    lines = [f"Astra 체험 요약 (기록 {summary['record_count']}건)"]
    if summary["record_count"] == 0:
        labels = (
            "감사 호출 수",
            "판정별 건수",
            "차단 수 합계",
            "권고 수 합계",
            "확인된 차단 중 실제 결함 비율",
            "5시간 사용률 변화",
            "주간 사용률 변화",
            "가장 무거웠던 작업",
            "경고 기준에 닿은 창",
            "차단 기준에 닿은 창",
        )
        lines.extend(f"{label}: {NO_DATA}" for label in labels)
        return "\n".join(lines)

    verdict_counts = summary["verdict_counts"]
    if verdict_counts:
        verdict_text = ", ".join(f"{key} {value}건" for key, value in verdict_counts.items())
    else:
        verdict_text = NO_DATA
    lines.append(f"판정별 건수: {verdict_text}")
    audit_line = f"감사 호출 수: {summary['audit_call_count']}건"
    if summary["audit_finding_count_total"] is not None:
        audit_line += f" (지적 {summary['audit_finding_count_total']}건)"
    lines.append(audit_line)
    lines.append(
        "차단 수 합계: "
        + _format_count(summary["block_count_total"], summary["block_count_records"])
    )
    lines.append(
        "권고 수 합계: "
        + _format_count(
            summary["recommendation_count_total"],
            summary["recommendation_count_records"],
        )
    )
    if summary["defect_ratio"] is None:
        lines.append(f"확인된 차단 중 실제 결함 비율: {NO_DATA}")
    else:
        lines.append(
            "확인된 차단 중 실제 결함 비율: "
            f"{summary['defect_ratio'] * 100:.1f}% "
            f"({summary['defect_actual']}/{summary['defect_confirmed']})"
        )
    lines.append("5시간 사용률 변화: " + _format_change(summary["usage_change"]["five_hour"]))
    lines.append("주간 사용률 변화: " + _format_change(summary["usage_change"]["weekly"]))
    heaviest = summary["heaviest_task"]
    if heaviest is None:
        lines.append(f"가장 무거웠던 작업: {NO_DATA}")
    else:
        task_label = heaviest["task_id"] if heaviest["task_id"] else "미상"
        lines.append(f"가장 무거웠던 작업: {task_label} ({heaviest['metric']} {heaviest['value']})")
    warn_windows = summary["threshold_windows"]["warn"]
    block_windows = summary["threshold_windows"]["block"]
    lines.append(
        f"경고 기준에 닿은 창: {warn_windows['total']} "
        f"(5시간 {warn_windows['five_hour']}, 주간 {warn_windows['weekly']})"
    )
    lines.append(
        f"차단 기준에 닿은 창: {block_windows['total']} "
        f"(5시간 {block_windows['five_hour']}, 주간 {block_windows['weekly']})"
    )
    if summary["invalid_line_count"]:
        lines.append(f"해석하지 못한 줄: {summary['invalid_line_count']}건")
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Astra 체험 원장 요약을 출력한다.")
    parser.add_argument("--ledger", type=Path, default=DEFAULT_LEDGER_PATH)
    parser.add_argument("--roles", type=Path, default=DEFAULT_ROLES_PATH)
    parser.add_argument("--json", action="store_true", help="JSON 으로 출력")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        roles = load_roles(args.roles)
        sheet = parse_sheet_config(roles)
    except (ConfigError, ValueError) as exc:
        print(f"오류: {exc}")
        return 2
    try:
        entries, invalid_lines = load_ledger(args.ledger)
    except (OSError, ValueError) as exc:
        print(f"오류: {exc}")
        return 2
    summary = summarize(entries, sheet, invalid_lines)
    if args.json:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    else:
        print(format_human(summary))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
