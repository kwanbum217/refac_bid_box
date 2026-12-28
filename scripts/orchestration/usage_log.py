#!/usr/bin/env python3
"""Astra 호출 결과를 data/orchestration/ledger.jsonl 에 한 줄씩 남긴다.

모르는 값은 추측하지 않고 null 로 둔다. 동시에 기록해도 줄이 깨지지 않도록
별도 잠금 파일로 직렬화하고, Windows 에서도 동작하는 방식만 쓴다.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

try:
    import fcntl
except ImportError:  # Windows
    fcntl = None  # type: ignore[assignment]
    import msvcrt

try:
    from .common import DEFAULT_LEDGER_PATH, iso_utc, parse_timestamp
except ImportError:
    from common import DEFAULT_LEDGER_PATH, iso_utc, parse_timestamp  # type: ignore[no-redef]

ROLES = ("design", "gate", "audit")
TOKEN_FIELDS = (
    "input_tokens",
    "cached_input_tokens",
    "output_tokens",
    "reasoning_output_tokens",
    "total_tokens",
)
WINDOW_NAMES = ("five_hour", "weekly")
WINDOW_SIDES = ("start", "end")
BINARY_FLAG = getattr(os, "O_BINARY", 0)


def _is_finite_number(value: Any) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return math.isfinite(float(value))


def _lock_path(ledger_path: Path) -> Path:
    resolved = str(ledger_path.resolve())
    digest = hashlib.sha256(resolved.encode("utf-8")).hexdigest()[:16]
    return Path(tempfile.gettempdir()) / f"orchestration-ledger-{digest}.lock"


@contextmanager
def ledger_lock(ledger_path: Path) -> Iterator[None]:
    ledger_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(_lock_path(ledger_path)), os.O_CREAT | os.O_RDWR, 0o644)
    locked = False
    try:
        if fcntl is not None:
            fcntl.flock(fd, fcntl.LOCK_EX)
            locked = True
        else:
            os.lseek(fd, 0, os.SEEK_SET)
            while True:
                try:
                    msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
                    locked = True
                    break
                except OSError:
                    continue
        yield
    finally:
        try:
            if locked:
                if fcntl is not None:
                    fcntl.flock(fd, fcntl.LOCK_UN)
                else:
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        finally:
            os.close(fd)


def append_entry(ledger_path: Path | str, entry: dict[str, Any]) -> dict[str, Any]:
    target = Path(ledger_path)
    line = json.dumps(entry, ensure_ascii=False, separators=(",", ":")) + "\n"
    payload = line.encode("utf-8")
    with ledger_lock(target):
        fd = os.open(
            str(target),
            os.O_WRONLY | os.O_CREAT | os.O_APPEND | BINARY_FLAG,
            0o644,
        )
        try:
            if os.fstat(fd).st_size > 0:
                with target.open("rb") as reader:
                    reader.seek(-1, os.SEEK_END)
                    if reader.read(1) != b"\n":
                        payload = b"\n" + payload
            view = memoryview(payload)
            while view:
                written = os.write(fd, view)
                if written <= 0:
                    raise OSError("원장에 쓰지 못했습니다.")
                view = view[written:]
            os.fsync(fd)
        finally:
            os.close(fd)
    return entry


def _optional_text(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _optional_int(value: Any, label: str, *, minimum: int = 0) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{label} 는 정수여야 합니다.")
    if value < minimum:
        raise ValueError(f"{label} 는 {minimum} 이상이어야 합니다.")
    return value


def _optional_float(value: Any, label: str, *, minimum: float = 0.0) -> float | None:
    if value is None:
        return None
    if not _is_finite_number(value):
        raise ValueError(f"{label} 는 숫자여야 합니다.")
    number = float(value)
    if number < minimum:
        raise ValueError(f"{label} 는 {minimum} 이상이어야 합니다.")
    return number


def _optional_percent(value: Any, label: str) -> float | None:
    number = _optional_float(value, label, minimum=0.0)
    if number is not None and number > 100.0:
        raise ValueError(f"{label} 는 100 이하여야 합니다.")
    return number


def _optional_timestamp(value: Any, label: str) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        return iso_utc(datetime.fromtimestamp(float(text), tz=UTC))
    except (ValueError, OverflowError, OSError):
        pass
    try:
        return iso_utc(parse_timestamp(text))
    except ValueError as exc:
        raise ValueError(f"{label} 는 ISO 8601 또는 유닉스 초여야 합니다: {exc}") from exc


def _normalize_tokens(raw: Any) -> dict[str, int | None]:
    source = raw if isinstance(raw, dict) else {}
    return {
        name: _optional_int(source.get(name), f"tokens.{name}", minimum=0) for name in TOKEN_FIELDS
    }


def _normalize_side(raw: Any, side: str) -> dict[str, dict[str, float | str | None]]:
    source = raw if isinstance(raw, dict) else {}
    result: dict[str, dict[str, float | str | None]] = {}
    for name in WINDOW_NAMES:
        window = source.get(name)
        data = window if isinstance(window, dict) else {}
        used = _optional_percent(data.get("used_percent"), f"{side}.{name}.used_percent")
        resets = _optional_timestamp(data.get("resets_at"), f"{side}.{name}.resets_at")
        result[name] = {"used_percent": used, "resets_at": resets}
    return result


def _optional_bool(value: Any, label: str) -> bool | None:
    if value is None:
        return None
    if not isinstance(value, bool):
        raise ValueError(f"{label} 는 true, false 또는 null 이어야 합니다.")
    return value


def _normalize_blocking_checks(raw: Any) -> list[dict[str, Any]] | None:
    if raw is None:
        return None
    if not isinstance(raw, list):
        raise ValueError("blocking_checks 는 배열이어야 합니다.")
    checks: list[dict[str, Any]] = []
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            raise ValueError(f"blocking_checks[{index}] 는 객체여야 합니다.")
        line = _optional_int(item.get("line"), f"blocking_checks[{index}].line", minimum=1)
        checks.append(
            {
                "file": _optional_text(item.get("file")),
                "line": line,
                "claim": _optional_text(item.get("claim")),
                "test_added": _optional_bool(
                    item.get("test_added"), f"blocking_checks[{index}].test_added"
                ),
                "failed_without_fix": _optional_bool(
                    item.get("failed_without_fix"),
                    f"blocking_checks[{index}].failed_without_fix",
                ),
            }
        )
    return checks


def _optional_text_list(value: Any, label: str) -> list[str] | None:
    if value is None:
        return None
    if not isinstance(value, list):
        raise ValueError(f"{label} 는 배열이어야 합니다.")
    items: list[str] = []
    for index, item in enumerate(value):
        if not isinstance(item, str):
            raise ValueError(f"{label}[{index}] 는 문자열이어야 합니다.")
        items.append(item)
    return items


def make_entry(
    *,
    role: str,
    task_id: str | None = None,
    field: str | None = None,
    model: str | None = None,
    effort: str | None = None,
    recorded_at: str | None = None,
    tokens: dict[str, Any] | None = None,
    start: dict[str, Any] | None = None,
    end: dict[str, Any] | None = None,
    duration_seconds: float | None = None,
    attempt: int | None = None,
    verdict: str | None = None,
    block_count: int | None = None,
    recommendation_count: int | None = None,
    block_was_actual_defect: bool | None = None,
    blocking_checks: list[dict[str, Any]] | None = None,
    merged: bool | None = None,
    finding_count: int | None = None,
    files_reviewed: list[str] | None = None,
    not_reviewed: list[str] | None = None,
) -> dict[str, Any]:
    if role not in ROLES:
        raise ValueError("role 은 design, gate 또는 audit 여야 합니다.")
    if block_was_actual_defect is not None and not isinstance(block_was_actual_defect, bool):
        raise ValueError("block_was_actual_defect 는 true, false 또는 null 이어야 합니다.")
    if merged is not None and not isinstance(merged, bool):
        raise ValueError("merged 는 true, false 또는 null 이어야 합니다.")
    normalized_recorded_at = _optional_timestamp(recorded_at, "recorded_at")
    if normalized_recorded_at is None:
        normalized_recorded_at = iso_utc(datetime.now(UTC))
    entry = {
        "recorded_at": normalized_recorded_at,
        "task_id": _optional_text(task_id),
        "role": role,
        "field": _optional_text(field),
        "model": _optional_text(model),
        "effort": _optional_text(effort),
        "tokens": _normalize_tokens(tokens),
        "start": _normalize_side(start, "start"),
        "end": _normalize_side(end, "end"),
        "duration_seconds": _optional_float(duration_seconds, "duration_seconds", minimum=0.0),
        "attempt": _optional_int(attempt, "attempt", minimum=0),
        "verdict": _optional_text(verdict),
        "block_count": _optional_int(block_count, "block_count", minimum=0),
        "recommendation_count": _optional_int(
            recommendation_count, "recommendation_count", minimum=0
        ),
        "block_was_actual_defect": block_was_actual_defect,
        "blocking_checks": _normalize_blocking_checks(blocking_checks),
        "merged": merged,
    }
    if (
        role == "audit"
        or finding_count is not None
        or files_reviewed is not None
        or not_reviewed is not None
    ):
        entry["finding_count"] = _optional_int(finding_count, "finding_count", minimum=0)
        entry["files_reviewed"] = _optional_text_list(files_reviewed, "files_reviewed")
        entry["not_reviewed"] = _optional_text_list(not_reviewed, "not_reviewed")
    return entry


def record_call(ledger_path: Path | str, *, role: str, **kwargs: Any) -> dict[str, Any]:
    entry = make_entry(role=role, **kwargs)
    return append_entry(ledger_path, entry)


def load_ledger(ledger_path: Path | str) -> tuple[list[dict[str, Any]], int]:
    target = Path(ledger_path)
    if not target.is_file():
        return [], 0
    with ledger_lock(target):
        text = target.read_text(encoding="utf-8")
    entries: list[dict[str, Any]] = []
    invalid = 0
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            invalid += 1
            continue
        if isinstance(obj, dict):
            entries.append(obj)
        else:
            invalid += 1
    return entries, invalid


def update_defect(
    ledger_path: Path | str,
    *,
    actual_defect: bool,
    recorded_at: str | None = None,
    task_id: str | None = None,
) -> dict[str, Any]:
    target = Path(ledger_path)
    if recorded_at is None and task_id is None:
        raise ValueError("--recorded-at 또는 --task-id 중 하나는 필요합니다.")
    normalized_at = _optional_timestamp(recorded_at, "recorded_at")
    normalized_task = _optional_text(task_id)
    if not target.is_file():
        raise ValueError("원장 파일이 없습니다.")
    with ledger_lock(target):
        raw_lines = target.read_text(encoding="utf-8").splitlines(keepends=True)
        matches: list[tuple[int, dict[str, Any], str]] = []
        for index, raw in enumerate(raw_lines):
            if not raw.strip():
                continue
            try:
                obj = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if not isinstance(obj, dict):
                continue
            if normalized_at is not None and obj.get("recorded_at") != normalized_at:
                continue
            if normalized_task is not None and obj.get("task_id") != normalized_task:
                continue
            matches.append((index, obj, raw))
        if not matches:
            raise ValueError("일치하는 원장 기록이 없습니다.")
        if len(matches) > 1:
            raise ValueError(
                "일치하는 원장 기록이 여러 건입니다. --recorded-at 으로 한 건을 지정하세요."
            )
        index, obj, raw = matches[0]
        updated = dict(obj)
        updated["block_was_actual_defect"] = actual_defect
        ending = ""
        if raw.endswith("\r\n"):
            ending = "\r\n"
        elif raw.endswith("\n"):
            ending = "\n"
        else:
            ending = "\n"
        raw_lines[index] = json.dumps(updated, ensure_ascii=False, separators=(",", ":")) + ending
        temp_path = target.with_name(f".{target.name}.{os.getpid()}.tmp")
        try:
            with temp_path.open("w", encoding="utf-8", newline="") as handle:
                handle.write("".join(raw_lines))
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_path, target)
        finally:
            if temp_path.exists():
                temp_path.unlink()
    return updated


def update_blocking_proof(
    ledger_path: Path | str,
    *,
    index: int,
    test_added: bool | None = None,
    failed_without_fix: bool | None = None,
    recorded_at: str | None = None,
    task_id: str | None = None,
) -> dict[str, Any]:
    target = Path(ledger_path)
    if recorded_at is None and task_id is None:
        raise ValueError("--recorded-at 또는 --task-id 중 하나는 필요합니다.")
    normalized_at = _optional_timestamp(recorded_at, "recorded_at")
    normalized_task = _optional_text(task_id)
    if not target.is_file():
        raise ValueError("원장 파일이 없습니다.")
    with ledger_lock(target):
        raw_lines = target.read_text(encoding="utf-8").splitlines(keepends=True)
        matches: list[tuple[int, dict[str, Any], str]] = []
        for line_index, raw in enumerate(raw_lines):
            if not raw.strip():
                continue
            try:
                obj = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if not isinstance(obj, dict):
                continue
            if normalized_at is not None and obj.get("recorded_at") != normalized_at:
                continue
            if normalized_task is not None and obj.get("task_id") != normalized_task:
                continue
            matches.append((line_index, obj, raw))
        if not matches:
            raise ValueError("일치하는 원장 기록이 없습니다.")
        if len(matches) > 1:
            raise ValueError(
                "일치하는 원장 기록이 여러 건입니다. --recorded-at 으로 한 건을 지정하세요."
            )
        line_index, obj, raw = matches[0]
        checks = obj.get("blocking_checks")
        if not isinstance(checks, list) or not 0 <= index < len(checks):
            raise ValueError("해당 차단 결함 항목이 없습니다.")
        updated_checks = [dict(item) if isinstance(item, dict) else {} for item in checks]
        item = updated_checks[index]
        if test_added is not None:
            item["test_added"] = test_added
        if failed_without_fix is not None:
            item["failed_without_fix"] = failed_without_fix
        updated = dict(obj)
        updated["blocking_checks"] = updated_checks
        ending = ""
        if raw.endswith("\r\n"):
            ending = "\r\n"
        elif raw.endswith("\n"):
            ending = "\n"
        else:
            ending = "\n"
        raw_lines[line_index] = (
            json.dumps(updated, ensure_ascii=False, separators=(",", ":")) + ending
        )
        temp_path = target.with_name(f".{target.name}.{os.getpid()}.tmp")
        try:
            with temp_path.open("w", encoding="utf-8", newline="") as handle:
                handle.write("".join(raw_lines))
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_path, target)
        finally:
            if temp_path.exists():
                temp_path.unlink()
    return updated


def _arg_percent(value: str) -> float:
    try:
        number = float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("사용률은 숫자여야 합니다.") from exc
    if not math.isfinite(number) or not 0.0 <= number <= 100.0:
        raise argparse.ArgumentTypeError("사용률은 0 이상 100 이하여야 합니다.")
    return number


def _arg_non_negative_int(value: str) -> int:
    try:
        number = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("정수여야 합니다.") from exc
    if number < 0:
        raise argparse.ArgumentTypeError("0 이상이어야 합니다.")
    return number


def _arg_non_negative_float(value: str) -> float:
    try:
        number = float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("숫자여야 합니다.") from exc
    if not math.isfinite(number) or number < 0:
        raise argparse.ArgumentTypeError("0 이상의 숫자여야 합니다.")
    return number


def _arg_timestamp(value: str) -> str:
    try:
        return _optional_timestamp(value, "시각") or ""
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def _add_window_arguments(parser: argparse.ArgumentParser) -> None:
    for side, label in (("start", "시작"), ("end", "끝")):
        for name, window_label in (("five_hour", "5시간"), ("weekly", "주간")):
            flag_base = f"--{side}-{name.replace('_', '-')}"
            parser.add_argument(
                f"{flag_base}-used-percent",
                dest=f"{side}_{name}_used_percent",
                type=_arg_percent,
                default=None,
                help=f"{label} {window_label} 사용률",
            )
            parser.add_argument(
                f"{flag_base}-resets-at",
                dest=f"{side}_{name}_resets_at",
                type=_arg_timestamp,
                default=None,
                help=f"{label} {window_label} 창 리셋 시각 (ISO 8601 또는 유닉스 초)",
            )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Astra 호출 결과를 data/orchestration/ledger.jsonl 에 기록한다."
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    add = subparsers.add_parser("add", help="원장에 호출 기록 한 줄을 더한다")
    add.add_argument("--ledger", type=Path, default=DEFAULT_LEDGER_PATH)
    add.add_argument("--recorded-at", type=_arg_timestamp, default=None)
    add.add_argument("--task-id", default=None)
    add.add_argument("--role", choices=ROLES, required=True)
    add.add_argument("--field", default=None, help="분야")
    add.add_argument("--model", default=None)
    add.add_argument("--effort", default=None)
    add.add_argument("--input-tokens", type=_arg_non_negative_int, default=None)
    add.add_argument("--cached-input-tokens", type=_arg_non_negative_int, default=None)
    add.add_argument("--output-tokens", type=_arg_non_negative_int, default=None)
    add.add_argument("--reasoning-output-tokens", type=_arg_non_negative_int, default=None)
    add.add_argument("--total-tokens", type=_arg_non_negative_int, default=None)
    _add_window_arguments(add)
    add.add_argument("--duration-seconds", type=_arg_non_negative_float, default=None)
    add.add_argument("--attempt", type=_arg_non_negative_int, default=None)
    add.add_argument("--verdict", default=None)
    add.add_argument("--block-count", type=_arg_non_negative_int, default=None)
    add.add_argument("--recommendation-count", type=_arg_non_negative_int, default=None)
    add.add_argument(
        "--block-was-actual-defect",
        choices=("yes", "no", "unset"),
        default="unset",
        help="확인 전이면 unset (null)",
    )
    add.add_argument(
        "--blocking-checks-file",
        type=Path,
        default=None,
        help="차단 결함별 추가 검사 기록 JSON 배열 파일",
    )
    add.add_argument(
        "--merged", choices=("yes", "no", "unset"), default="unset", help="미상이면 unset (null)"
    )

    defect = subparsers.add_parser("defect", help="기록된 차단이 실제 결함이었는지 나중에 적는다")
    defect.add_argument("--ledger", type=Path, default=DEFAULT_LEDGER_PATH)
    defect.add_argument("--recorded-at", type=_arg_timestamp, default=None)
    defect.add_argument("--task-id", default=None)
    defect.add_argument("--actual-defect", choices=("yes", "no"), required=True)

    proof = subparsers.add_parser(
        "proof", help="차단 결함별 추가 검사와 수정 없이 실패함을 나중에 적는다"
    )
    proof.add_argument("--ledger", type=Path, default=DEFAULT_LEDGER_PATH)
    proof.add_argument("--recorded-at", type=_arg_timestamp, default=None)
    proof.add_argument("--task-id", default=None)
    proof.add_argument("--index", type=_arg_non_negative_int, required=True)
    proof.add_argument("--test-added", choices=("yes", "no", "unset"), default="unset")
    proof.add_argument("--failed-without-fix", choices=("yes", "no", "unset"), default="unset")
    return parser


def _bool_from_choice(value: str) -> bool | None:
    if value == "yes":
        return True
    if value == "no":
        return False
    return None


def _entry_from_add_args(args: argparse.Namespace) -> dict[str, Any]:
    tokens = {
        "input_tokens": args.input_tokens,
        "cached_input_tokens": args.cached_input_tokens,
        "output_tokens": args.output_tokens,
        "reasoning_output_tokens": args.reasoning_output_tokens,
        "total_tokens": args.total_tokens,
    }
    start = {
        name: {
            "used_percent": getattr(args, f"start_{name}_used_percent"),
            "resets_at": getattr(args, f"start_{name}_resets_at"),
        }
        for name in WINDOW_NAMES
    }
    end = {
        name: {
            "used_percent": getattr(args, f"end_{name}_used_percent"),
            "resets_at": getattr(args, f"end_{name}_resets_at"),
        }
        for name in WINDOW_NAMES
    }
    blocking_checks = None
    if args.blocking_checks_file is not None:
        try:
            blocking_checks = json.loads(args.blocking_checks_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError(f"차단 결함 검사 파일을 읽지 못했습니다: {exc}") from exc
    return make_entry(
        role=args.role,
        task_id=args.task_id,
        field=args.field,
        model=args.model,
        effort=args.effort,
        recorded_at=args.recorded_at,
        tokens=tokens,
        start=start,
        end=end,
        duration_seconds=args.duration_seconds,
        attempt=args.attempt,
        verdict=args.verdict,
        block_count=args.block_count,
        recommendation_count=args.recommendation_count,
        block_was_actual_defect=_bool_from_choice(args.block_was_actual_defect),
        blocking_checks=blocking_checks,
        merged=_bool_from_choice(args.merged),
    )


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "add":
            entry = _entry_from_add_args(args)
            append_entry(args.ledger, entry)
        elif args.command == "defect":
            entry = update_defect(
                args.ledger,
                actual_defect=args.actual_defect == "yes",
                recorded_at=args.recorded_at,
                task_id=args.task_id,
            )
        else:
            entry = update_blocking_proof(
                args.ledger,
                index=args.index,
                test_added=_bool_from_choice(args.test_added),
                failed_without_fix=_bool_from_choice(args.failed_without_fix),
                recorded_at=args.recorded_at,
                task_id=args.task_id,
            )
    except (ValueError, OSError) as exc:
        print(f"오류: {exc}")
        return 2
    print(json.dumps(entry, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
