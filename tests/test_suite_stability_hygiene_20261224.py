"""전량 시험 장비 속도 의존 대기를 막는 정적 위생 시험.

배경 작업을 `for _ in range(N): await asyncio.sleep(0.01)` 처럼 고정 횟수와
짧은 대기로 기다리면 느린 장비나 부하가 큰 러너에서 시간이 모자라 가끔
실패합니다. 대기는 조건이나 사건을 기다리고, 상한은 무한 대기 방지용으로만
둡니다. 정당한 예외가 생기면 이유를 목록에 적습니다.
"""

from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MAX_SHORT_SLEEP_SECONDS = 0.1
# (tests 기준 상대 경로, 루프 줄, 반복 횟수, 대기 초) -> 정당한 이유
ALLOWED_FIXED_COUNT_WAITS: dict[tuple[str, int, int, float], str] = {}


def _literal_range_count(iter_node: ast.expr) -> int | None:
    if not (
        isinstance(iter_node, ast.Call)
        and isinstance(iter_node.func, ast.Name)
        and iter_node.func.id == "range"
        and len(iter_node.args) == 1
    ):
        return None
    arg = iter_node.args[0]
    if (
        isinstance(arg, ast.Constant)
        and isinstance(arg.value, int)
        and not isinstance(arg.value, bool)
    ):
        return arg.value
    return None


def _short_sleep_delay(call: ast.Call) -> float | None:
    if not (isinstance(call.func, ast.Attribute) and call.func.attr == "sleep"):
        return None
    if not call.args:
        return None
    arg = call.args[0]
    if not (isinstance(arg, ast.Constant) and isinstance(arg.value, (int, float))):
        return None
    if isinstance(arg.value, bool):
        return None
    delay = float(arg.value)
    if 0 < delay <= MAX_SHORT_SLEEP_SECONDS:
        return delay
    return None


def _fixed_count_short_wait_violations(
    source: str,
) -> list[tuple[int, int, float]]:
    tree = ast.parse(source)
    violations: list[tuple[int, int, float]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.For):
            continue
        count = _literal_range_count(node.iter)
        if count is None or count < 2:
            continue
        delays = [
            delay
            for child in ast.walk(node)
            if isinstance(child, ast.Call)
            for delay in [_short_sleep_delay(child)]
            if delay is not None
        ]
        if delays:
            violations.append((node.lineno, count, max(delays)))
    return violations


def test_fixed_count_short_wait_detector_flags_pattern() -> None:
    bad_source = """
import asyncio
import time

async def a():
    for _ in range(300):
        await asyncio.sleep(0.01)

def b():
    for _ in range(100):
        time.sleep(0.05)
"""
    assert _fixed_count_short_wait_violations(bad_source) == [
        (6, 300, 0.01),
        (10, 100, 0.05),
    ]


def test_condition_and_event_waits_are_allowed() -> None:
    good_source = """
import asyncio
import time

async def a(event, deadline):
    while time.monotonic() < deadline:
        await asyncio.sleep(0.01)
    await asyncio.wait_for(event.wait(), timeout=30)
    for _ in range(3):
        process_next()
"""
    assert _fixed_count_short_wait_violations(good_source) == []


def test_no_fixed_count_short_wait_loops_in_tests() -> None:
    violations: list[str] = []
    for path in sorted((ROOT / "tests").rglob("*.py")):
        relative = path.relative_to(ROOT).as_posix()
        source = path.read_text(encoding="utf-8")
        for lineno, count, delay in _fixed_count_short_wait_violations(source):
            key = (relative, lineno, count, delay)
            if ALLOWED_FIXED_COUNT_WAITS.get(key):
                continue
            violations.append(
                f"{relative}:{lineno} 고정 {count}회 반복과 {delay}초 대기로 배경 작업을 기다립니다"
            )
    assert not violations, (
        "고정 횟수 짧은 대기 루프를 condition/event 대기로 바꾸거나 이유를 "
        "ALLOWED_FIXED_COUNT_WAITS 에 적으십시오:\n" + "\n".join(violations)
    )


_CLOCK_PATCH_ATTRS = frozenset(
    {"utcnow", "kst_now", "_get_reference_timestamp", "Timestamp", "_now", "time"}
)
_FEATURE_DATE_KEYS = frozenset({"openg_dt", "bid_clse_dt", "bid_ntce_dt", "rl_openg_dt"})
_FEATURE_CLOCK_ASSERT_KEYS = frozenset({"month", "is_post_regime_shift"})


def _call_name(node: ast.Call) -> str:
    if isinstance(node.func, ast.Name):
        return node.func.id
    if isinstance(node.func, ast.Attribute):
        return node.func.attr
    return ""


def _is_fixed_calendar_call(call: ast.Call) -> bool:
    if _call_name(call) not in {"datetime", "date", "Timestamp"}:
        return False
    int_args = [
        arg.value
        for arg in call.args
        if isinstance(arg, ast.Constant)
        and isinstance(arg.value, int)
        and not isinstance(arg.value, bool)
    ]
    return len(int_args) >= 2 and 2020 <= int_args[0] <= 2035


def _is_clock_patch_call(call: ast.Call) -> bool:
    if _call_name(call) != "setattr":
        return False
    for node in ast.walk(call):
        if (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and node.value in _CLOCK_PATCH_ATTRS
        ):
            return True
    return False


def _route_period_clock_violations(source: str) -> list[int]:
    """경로 시험인데 달력 시각을 고정하지 않아 월이 바뀌면 깨지는 파일을 찾습니다."""
    tree = ast.parse(source)
    has_testclient = False
    has_period_start = False
    fixed_dt_line: int | None = None
    has_clock_patch = False
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            if _call_name(node) == "TestClient":
                has_testclient = True
            if _call_name(node) == "setattr" and _is_clock_patch_call(node):
                has_clock_patch = True
            if fixed_dt_line is None and _is_fixed_calendar_call(node):
                fixed_dt_line = node.lineno
        elif (
            (isinstance(node, ast.Name) and node.id == "period_start")
            or (isinstance(node, ast.Constant) and node.value == "period_start")
            or (isinstance(node, ast.keyword) and node.arg == "period_start")
        ):
            has_period_start = True
    if has_testclient and has_period_start and fixed_dt_line is not None and not has_clock_patch:
        return [fixed_dt_line]
    return []


def _feature_clock_violations(source: str) -> list[int]:
    """공고일 없는 특징 생성을 요청 시각에 맡기고 시계를 고정하지 않는 파일을 찾습니다."""
    tree = ast.parse(source)
    violations: list[int] = []
    has_clock_patch = False
    has_clock_assert = False
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            if _call_name(node) == "setattr" and _is_clock_patch_call(node):
                has_clock_patch = True
            if _call_name(node) == "build_feature_dict":
                first = node.args[0] if node.args else None
                if isinstance(first, ast.Dict):
                    keys = {
                        key.value
                        for key in first.keys
                        if isinstance(key, ast.Constant) and isinstance(key.value, str)
                    }
                    if keys & _FEATURE_DATE_KEYS:
                        continue
                violations.append(node.lineno)
        elif (
            isinstance(node, ast.Subscript)
            and isinstance(node.slice, ast.Constant)
            and node.slice.value in _FEATURE_CLOCK_ASSERT_KEYS
        ):
            has_clock_assert = True
    if has_clock_patch or not has_clock_assert:
        return []
    return violations


def test_route_period_clock_detector_flags_fixed_period_without_clock_patch() -> None:
    bad_source = """
from datetime import datetime
NOW = datetime(2026, 12, 1, 3, 0, 0)
PERIOD_START = datetime(2026, 11, 30, 15, 0, 0)

def test_route(isolated_db, monkeypatch):
    def _seed():
        return ledger(period_start=PERIOD_START)
    client = TestClient(app)
    client.get("/accounts/mypage/")
"""
    good_source = """
from datetime import datetime
NOW = datetime(2026, 12, 1, 3, 0, 0)

def test_route(isolated_db, monkeypatch):
    monkeypatch.setattr(entitlements, "utcnow", lambda: NOW)
    ledger(period_start=NOW)
    client = TestClient(app)
    client.get("/accounts/mypage/")
"""
    assert _route_period_clock_violations(bad_source) == [3]
    assert _route_period_clock_violations(good_source) == []


def test_feature_clock_detector_flags_wall_clock_month_assertion() -> None:
    bad_source = """
def test_feature():
    without_dt = build_feature_dict(dict(base), None)
    assert without_dt["month"] == 12.0
"""
    good_source = """
def test_feature():
    without_dt = build_feature_dict({**base, "bid_clse_dt": "2026-12-15"}, None)
    assert without_dt["month"] == 12.0
"""
    assert _feature_clock_violations(bad_source) == [3]
    assert _feature_clock_violations(good_source) == []


def test_no_wall_clock_date_bombs_in_route_and_feature_tests() -> None:
    violations: list[str] = []
    for path in sorted((ROOT / "tests").rglob("*.py")):
        relative = path.relative_to(ROOT).as_posix()
        source = path.read_text(encoding="utf-8")
        for lineno in _route_period_clock_violations(source):
            violations.append(
                f"{relative}:{lineno} 고정 기간 원장을 심고 경로를 부르지만 시계를 고정하지 않습니다"
            )
        for lineno in _feature_clock_violations(source):
            violations.append(
                f"{relative}:{lineno} 공고일 없는 특징 생성을 현재 시각에 맡기지만 시계를 고정하지 않습니다"
            )
    assert not violations, (
        "달력 월·연도 경계에 좌우되는 시험은 monkeypatch 로 운영 시계를 고정하거나 "
        "기준 시각을 인자로 넘기십시오:\n" + "\n".join(violations)
    )
