"""docs/orchestration/roles.yaml 로딩과 공통 시각 파싱.

YAML 읽기는 scripts/orca_risk_tier.py 와 같은 yaml.safe_load 방식을 쓰며
새 의존성을 더하지 않는다.
"""

from __future__ import annotations

import math
import subprocess  # nosec B404 - 주 저장소 경로를 확인하는 git 호출용
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_ROLES_PATH = REPO_ROOT / "docs" / "orchestration" / "roles.yaml"
DEFAULT_SESSIONS_ROOT = Path.home() / ".codex" / "sessions"


def main_repo_root(repo: Path | None = None) -> Path:
    """git worktree 안에서도 주 저장소 루트를 돌려줍니다."""
    base = (repo or REPO_ROOT).resolve()
    try:
        completed = subprocess.run(  # nosec B603 B607 - 고정 인자 목록으로 git 을 shell 없이 실행한다
            ["git", "rev-parse", "--git-common-dir"],
            cwd=base,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return base
    raw = completed.stdout.strip()
    if completed.returncode != 0 or not raw:
        return base
    common = Path(raw)
    common = (base / common).resolve() if not common.is_absolute() else common.resolve()
    return common.parent if common.name == ".git" else common


DEFAULT_LEDGER_PATH = main_repo_root(REPO_ROOT) / "data" / "orchestration" / "ledger.jsonl"


class ConfigError(ValueError):
    """설정 파일이 없거나 필요한 값이 잘못된 경우."""


def load_roles(path: Path | None = None) -> dict[str, Any]:
    roles_path = path or DEFAULT_ROLES_PATH
    if not roles_path.is_file():
        raise ConfigError(f"설정 파일이 없습니다: {roles_path}")
    try:
        with roles_path.open("r", encoding="utf-8") as handle:
            data = yaml.safe_load(handle)
    except (OSError, yaml.YAMLError) as exc:
        raise ConfigError(f"설정 파일을 읽지 못했습니다: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError("설정 파일의 최상위가 객체가 아닙니다.")
    return data


def _finite_number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    if not math.isfinite(number):
        return None
    return number


def _required_number(mapping: dict[str, Any], key: str, label: str) -> float:
    if key not in mapping:
        raise ConfigError(f"설정에 {label}.{key} 가 없습니다.")
    number = _finite_number(mapping[key])
    if number is None:
        raise ConfigError(f"설정 {label}.{key} 는 숫자여야 합니다.")
    return number


def _required_int(mapping: dict[str, Any], key: str, label: str) -> int:
    if key not in mapping:
        raise ConfigError(f"설정에 {label}.{key} 가 없습니다.")
    value = mapping[key]
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError(f"설정 {label}.{key} 는 정수여야 합니다.")
    return value


def _parse_window(raw: Any, label: str, *, require_warn: bool) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ConfigError(f"설정에 {label} 객체가 없습니다.")
    minutes = _required_int(raw, "window_minutes", label)
    if minutes <= 0:
        raise ConfigError(f"설정 {label}.window_minutes 는 양수여야 합니다.")
    block = _required_number(raw, "block_percent", label)
    if not 0.0 < block <= 100.0:
        raise ConfigError(f"설정 {label}.block_percent 는 0 초과 100 이하여야 합니다.")
    warn_raw = raw.get("warn_percent")
    if warn_raw is None:
        if require_warn:
            raise ConfigError(f"설정에 {label}.warn_percent 가 없습니다.")
        warn: float | None = None
    else:
        warn_value = _finite_number(warn_raw)
        if warn_value is None or not 0.0 <= warn_value < block:
            raise ConfigError(
                f"설정 {label}.warn_percent 는 0 이상 block_percent 미만이어야 합니다."
            )
        warn = warn_value
    return {"window_minutes": minutes, "warn_percent": warn, "block_percent": block}


def parse_sheet_config(roles: dict[str, Any]) -> dict[str, Any]:
    sheet = roles.get("sheet")
    if not isinstance(sheet, dict):
        raise ConfigError("설정에 sheet 객체가 없습니다.")
    plan_type = sheet.get("plan_type")
    limit_id = sheet.get("limit_id")
    if not isinstance(plan_type, str) or not plan_type.strip():
        raise ConfigError("설정 sheet.plan_type 이 비어 있습니다.")
    if not isinstance(limit_id, str) or not limit_id.strip():
        raise ConfigError("설정 sheet.limit_id 가 비어 있습니다.")
    five_hour = _parse_window(sheet.get("five_hour"), "sheet.five_hour", require_warn=True)
    weekly = _parse_window(sheet.get("weekly"), "sheet.weekly", require_warn=False)
    if five_hour["window_minutes"] == weekly["window_minutes"]:
        raise ConfigError("설정의 5시간 창과 주간 창 window_minutes 가 같습니다.")
    return {
        "plan_type": plan_type,
        "limit_id": limit_id,
        "five_hour": five_hour,
        "weekly": weekly,
    }


def parse_timestamp(value: str) -> datetime:
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise ValueError(f"시각 형식이 아닙니다: {value}") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def parse_now(value: str | None) -> datetime:
    if value is None:
        return datetime.now(UTC)
    text = value.strip()
    try:
        return datetime.fromtimestamp(float(text), tz=UTC)
    except (ValueError, OverflowError, OSError):
        pass
    return parse_timestamp(text)


def iso_utc(value: datetime) -> str:
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")
