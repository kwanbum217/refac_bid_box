#!/usr/bin/env python3
"""ChatGPT Business Standard 시트 사용률로 Astra 호출 허용·경고·차단을 판정한다.

실제 기록은 ~/.codex/sessions/<연>/<월>/<일>/*.jsonl 의 token_count 줄에서
숫자 필드만 읽는다. 대화 내용, 이메일, 계정 식별자는 읽어서 출력하거나
저장하지 않는다.
"""

from __future__ import annotations

import argparse
import json
import math
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

try:
    from .common import (
        DEFAULT_ROLES_PATH,
        DEFAULT_SESSIONS_ROOT,
        ConfigError,
        iso_utc,
        load_roles,
        parse_now,
        parse_sheet_config,
        parse_timestamp,
    )
except ImportError:
    from common import (  # type: ignore[no-redef]
        DEFAULT_ROLES_PATH,
        DEFAULT_SESSIONS_ROOT,
        ConfigError,
        iso_utc,
        load_roles,
        parse_now,
        parse_sheet_config,
        parse_timestamp,
    )

EXIT_ALLOW = 0
EXIT_WARN = 10
EXIT_BLOCK = 20
EXIT_ERROR = 2

WEB_CHAT_NOTE = (
    "이 판정은 마지막 Codex 세션 기록 기준이며, 그 이후의 웹 채팅 사용은 반영되지 않는다."
)
NO_RECORD_REASON = (
    "유효한 ChatGPT Business Standard 시트 기록을 찾지 못했다. "
    "기록이 없다는 이유로 허용하지 않는다."
)
WINDOW_LABELS = {"five_hour": "5시간", "weekly": "주간"}
DECISION_LABELS = {"allow": "허용", "warn": "경고", "block": "차단", "error": "오류"}
DECISION_EXIT_CODES = {"allow": EXIT_ALLOW, "warn": EXIT_WARN, "block": EXIT_BLOCK}


def _is_number(value: Any) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return math.isfinite(float(value))


def _extract_windows(rate_limits: dict[str, Any]) -> list[dict[str, Any]]:
    windows: list[dict[str, Any]] = []
    for key in ("primary", "secondary"):
        window = rate_limits.get(key)
        if isinstance(window, dict):
            windows.append(window)
    return windows


def _parse_record(obj: Any, sheet: dict[str, Any]) -> dict[str, Any] | None:
    if not isinstance(obj, dict) or obj.get("type") != "event_msg":
        return None
    payload = obj.get("payload")
    if not isinstance(payload, dict) or payload.get("type") != "token_count":
        return None
    timestamp_raw = obj.get("timestamp")
    if not isinstance(timestamp_raw, str):
        return None
    try:
        recorded_at = parse_timestamp(timestamp_raw)
    except ValueError:
        return None
    rate_limits = payload.get("rate_limits")
    if not isinstance(rate_limits, dict):
        return None
    if rate_limits.get("limit_id") != sheet["limit_id"]:
        return None
    if rate_limits.get("plan_type") != sheet["plan_type"]:
        return None

    by_minutes: dict[int, list[dict[str, float]]] = {}
    for window in _extract_windows(rate_limits):
        minutes = window.get("window_minutes")
        used = window.get("used_percent")
        resets = window.get("resets_at")
        if isinstance(minutes, bool) or not isinstance(minutes, int):
            continue
        if not _is_number(used) or not _is_number(resets):
            continue
        used_value = float(used)
        resets_value = float(resets)
        if not 0.0 <= used_value <= 100.0:
            continue
        if resets_value <= 0:
            continue
        by_minutes.setdefault(minutes, []).append(
            {"used_percent": used_value, "resets_at": resets_value}
        )

    five_minutes = sheet["five_hour"]["window_minutes"]
    weekly_minutes = sheet["weekly"]["window_minutes"]
    five_matches = by_minutes.get(five_minutes, [])
    weekly_matches = by_minutes.get(weekly_minutes, [])
    if len(five_matches) != 1 or len(weekly_matches) != 1:
        return None
    return {
        "recorded_at": recorded_at,
        "limit_id": rate_limits["limit_id"],
        "plan_type": rate_limits["plan_type"],
        "five_hour": five_matches[0],
        "weekly": weekly_matches[0],
    }


def iter_sheet_records(sessions_root: Path, sheet: dict[str, Any]) -> Iterator[dict[str, Any]]:
    if not sessions_root.is_dir():
        return
    for path in sorted(sessions_root.glob("*/*/*/*.jsonl")):
        try:
            with path.open("r", encoding="utf-8", errors="replace") as handle:
                for line in handle:
                    if "token_count" not in line:
                        continue
                    try:
                        obj = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    record = _parse_record(obj, sheet)
                    if record is not None:
                        yield record
        except OSError:
            continue


def find_latest_record(sessions_root: Path, sheet: dict[str, Any]) -> dict[str, Any] | None:
    latest: dict[str, Any] | None = None
    for record in iter_sheet_records(sessions_root, sheet):
        if latest is None or record["recorded_at"] >= latest["recorded_at"]:
            latest = record
    return latest


def classify_usage(used_percent: float, window_config: dict[str, Any]) -> str:
    if used_percent >= window_config["block_percent"]:
        return "block"
    warn_percent = window_config.get("warn_percent")
    if warn_percent is not None and used_percent >= warn_percent:
        return "warn"
    return "allow"


def evaluate_record(record: dict[str, Any], sheet: dict[str, Any], now: datetime) -> dict[str, Any]:
    notes = [WEB_CHAT_NOTE]
    windows: dict[str, Any] = {}
    decisions: list[str] = []
    block_reasons: list[str] = []
    warn_reasons: list[str] = []
    any_estimated = False

    for key in ("five_hour", "weekly"):
        config = sheet[key]
        label = WINDOW_LABELS[key]
        raw = record[key]
        reset_time = datetime.fromtimestamp(raw["resets_at"], tz=UTC)
        reset_passed = now >= reset_time
        recorded_used = raw["used_percent"]
        if reset_passed:
            used = 0.0
            estimated = True
            any_estimated = True
            notes.append(
                f"{label} 창은 리셋 시각이 지나 새 창으로 0.0% 로 추정했다 "
                f"(마지막 기록 {recorded_used}%)."
            )
        else:
            used = recorded_used
            estimated = False
        decision = classify_usage(used, config)
        decisions.append(decision)
        if decision == "block":
            block_reasons.append(
                f"{label} 사용률 {used}% 가 차단 기준 {config['block_percent']}% 에 닿았다"
            )
        elif decision == "warn":
            warn_reasons.append(
                f"{label} 사용률 {used}% 가 경고 기준 {config['warn_percent']}% 에 닿았다"
            )
        windows[key] = {
            "used_percent": used,
            "recorded_used_percent": recorded_used,
            "resets_at": iso_utc(reset_time),
            "resets_at_unix": raw["resets_at"],
            "reset_passed": reset_passed,
            "estimated": estimated,
            "decision": decision,
            "thresholds": {
                "warn_percent": config["warn_percent"],
                "block_percent": config["block_percent"],
            },
        }

    if "block" in decisions:
        overall = "block"
    elif "warn" in decisions:
        overall = "warn"
    else:
        overall = "allow"

    if overall == "block":
        reason = "; ".join(block_reasons + warn_reasons)
    elif overall == "warn":
        reason = "; ".join(warn_reasons)
    elif any_estimated:
        reason = "리셋이 지난 창은 새 창으로 0.0% 로 추정했으며 모든 창이 기준 미만이다."
    else:
        reason = "모든 창이 기준 미만이다."

    return {
        "decision": overall,
        "exit_code": DECISION_EXIT_CODES[overall],
        "reason": reason,
        "evidence": {
            "recorded_at": iso_utc(record["recorded_at"]),
            "limit_id": record["limit_id"],
            "plan_type": record["plan_type"],
            "five_hour": windows["five_hour"],
            "weekly": windows["weekly"],
        },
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
        "notes": notes,
    }


def format_human(result: dict[str, Any]) -> str:
    decision = str(result.get("decision", "error"))
    lines = [
        f"판정: {DECISION_LABELS.get(decision, decision)} "
        f"(종료 코드 {result.get('exit_code', EXIT_ERROR)})",
        f"이유: {result.get('reason', '')}",
    ]
    evidence = result.get("evidence")
    if isinstance(evidence, dict):
        lines.append(f"근거 기록 시각: {evidence.get('recorded_at')}")
        for key in ("five_hour", "weekly"):
            window = evidence[key]
            label = WINDOW_LABELS[key]
            thresholds = window["thresholds"]
            text = f"{label} 사용률: {window['used_percent']}%"
            if window["estimated"]:
                text += f" (추정, 마지막 기록 {window['recorded_used_percent']}%)"
            if thresholds["warn_percent"] is not None:
                limits = f"경고 {thresholds['warn_percent']}%, 차단 {thresholds['block_percent']}%"
            else:
                limits = f"차단 {thresholds['block_percent']}%"
            text += f" / 기준 {limits} / 리셋 {window['resets_at']}"
            lines.append(text)
    for note in result.get("notes", []):
        lines.append(f"참고: {note}")
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="ChatGPT Business Standard 시트 사용률로 Astra 호출을 판정한다."
    )
    parser.add_argument(
        "--sessions-root",
        type=Path,
        default=DEFAULT_SESSIONS_ROOT,
        help="Codex 세션 기록 폴더 (기본 ~/.codex/sessions)",
    )
    parser.add_argument(
        "--roles",
        type=Path,
        default=DEFAULT_ROLES_PATH,
        help="docs/orchestration/roles.yaml 경로",
    )
    parser.add_argument(
        "--now",
        default=None,
        help="판정 기준 시각 (ISO 8601 또는 유닉스 초). 생략하면 현재 시각",
    )
    parser.add_argument("--json", action="store_true", help="JSON 으로 출력")
    return parser


def _emit(result: dict[str, Any], as_json: bool) -> None:
    if as_json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(format_human(result))


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        roles = load_roles(args.roles)
        sheet = parse_sheet_config(roles)
        now = parse_now(args.now)
    except (ConfigError, ValueError) as exc:
        result = {
            "decision": "error",
            "exit_code": EXIT_ERROR,
            "reason": str(exc),
            "evidence": None,
            "thresholds": None,
            "notes": [WEB_CHAT_NOTE],
        }
        _emit(result, args.json)
        return EXIT_ERROR

    record = find_latest_record(args.sessions_root, sheet)
    if record is None:
        result = {
            "decision": "block",
            "exit_code": EXIT_BLOCK,
            "reason": NO_RECORD_REASON,
            "evidence": None,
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
            "notes": [WEB_CHAT_NOTE],
        }
        _emit(result, args.json)
        return EXIT_BLOCK

    result = evaluate_record(record, sheet, now)
    _emit(result, args.json)
    return int(result["exit_code"])


if __name__ == "__main__":
    raise SystemExit(main())
