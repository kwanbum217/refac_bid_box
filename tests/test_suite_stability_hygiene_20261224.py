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
