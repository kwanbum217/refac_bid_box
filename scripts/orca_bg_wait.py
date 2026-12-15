#!/usr/bin/env python3
"""배경 작업이 끝날 때까지 화면을 붙잡고 기다리는 확인 명령.

Cline CLI 3.0.76 의 run_commands 도구는 timeoutMs 기본값이 30000 이고, 도구 설명이
"긴 명령은 배경으로 돌리고 나중에 tmp 파일에서 읽으라"고 안내합니다. 그래서 워커는
전량 시험을 배경으로 돌린 뒤 `sleep 28; grep ... /tmp/x.log` 같은 30초 미만 확인을
반복하다가 "기다리겠다"는 텍스트만 쓰고 턴을 끝내고, 대화형(-i) 모드에서 입력이
올 때까지 멈춥니다(2026-12-15 하루 정체 5건).

scripts/orca_cline_hooks/PreToolUse.py 훅이 그 sleep 을 이 스크립트 호출로 바꿉니다.

    python3 scripts/orca_bg_wait.py --max-seconds 25 --log /tmp/pytest_full.log

로그에 pytest 요약줄(passed|failed|error ... in N.NNs)이나 --marker 정규식이
나오면 즉시 DONE 을, --max-seconds 가 지나면 STILL_RUNNING 을 출력합니다. 두 경우
모두 "텍스트만 쓰고 턴을 끝내지 말라"는 안내를 함께 출력하므로 워커는 같은 확인
명령을 이어서 실행합니다. 종료 코드는 항상 0 이며, 어떤 예외에서도 도구 출력이
깨지지 않게 합니다.
"""

from __future__ import annotations

import argparse
import re
import time
from pathlib import Path

TAIL_BYTES = 8000
DEFAULT_POLL_SECONDS = 2.0

# pytest -q 마지막 줄: "1 failed, 12 passed, 2 warnings in 3.45s"
SUMMARY_RE = re.compile(
    r"\b\d+\s+(?:passed|failed|error|errors|skipped|xfailed|xpassed|warning|warnings)\b"
    r"[^\n]*\bin\s+\d+(?:\.\d+)?s\b"
)
ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")

DONE_GUIDANCE = (
    "로그에 끝 표지가 나왔습니다. 같은 명령을 다시 실행하지 말고 이 결과로 다음 단계를 진행하십시오. "
    "결과를 텍스트로만 쓰고 턴을 끝내지 마십시오."
)
STILL_RUNNING_GUIDANCE = (
    "STILL_RUNNING 이면 같은 명령을 다시 실행하십시오. 텍스트만 쓰고 턴을 끝내지 마십시오."
)


def strip_ansi(text: str) -> str:
    """로그에서 터미널 제어문자를 걷어냅니다."""
    return ANSI_RE.sub("", text)


def log_tail(path: Path, limit: int = TAIL_BYTES) -> str:
    """로그 파일 끝부분만 읽습니다. 없거나 읽을 수 없으면 빈 문자열입니다."""
    try:
        with Path(path).open("rb") as handle:
            handle.seek(0, 2)
            size = handle.tell()
            handle.seek(max(0, size - limit))
            return handle.read().decode("utf-8", "replace")
    except OSError:
        return ""


def find_summary(text: str, marker: str | None = None) -> str:
    """끝 표지 줄을 찾습니다. --marker 가 있으면 그 정규식을 먼저 봅니다."""
    lines = text.splitlines()
    if marker:
        pattern = re.compile(marker)
        for line in reversed(lines):
            if pattern.search(line):
                return strip_ansi(line).strip()
    for line in reversed(lines):
        if SUMMARY_RE.search(line):
            return strip_ansi(line).strip()
    return ""


def wait_for_finish(
    log: Path | None,
    max_seconds: float,
    *,
    marker: str | None = None,
    poll_seconds: float = DEFAULT_POLL_SECONDS,
) -> tuple[bool, str, float]:
    """로그에 끝 표지가 나오거나 max_seconds 가 지날 때까지 블로킹 대기합니다.

    돌려주는 값은 (끝났는지, 마지막 요약줄, 실제 대기 초) 입니다. 로그가 없으면
    끝 표지를 볼 수 없으므로 시간만 채우고 False 를 돌려줍니다.
    """
    budget = max(0.0, float(max_seconds))
    deadline = time.monotonic() + budget
    started = time.monotonic()
    while True:
        if log is not None:
            summary = find_summary(log_tail(Path(log)), marker)
            if summary:
                return True, summary, time.monotonic() - started
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False, "", time.monotonic() - started
        time.sleep(min(max(poll_seconds, 0.05), remaining))


def build_report(
    done: bool, summary: str, elapsed: float, *, log: Path | None, max_seconds: float
) -> str:
    """워커에게 돌려줄 상태 보고 문자열을 조립합니다."""
    if done:
        return f"DONE\n요약: {summary}\n{DONE_GUIDANCE}"
    target = f"로그 {log}" if log is not None else "로그 경로 없음"
    return (
        f"STILL_RUNNING\n"
        f"대기: {elapsed:.1f}초/{int(max_seconds)}초, {target} 에 아직 끝 표지가 없습니다.\n"
        f"{STILL_RUNNING_GUIDANCE}"
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="배경 작업 로그가 끝날 때까지 블로킹 대기")
    parser.add_argument("--max-seconds", type=float, default=25.0)
    parser.add_argument("--log", type=Path, default=None)
    parser.add_argument("--marker", default=None, help="끝 표지 정규식(기본: pytest 요약줄)")
    parser.add_argument("--poll-seconds", type=float, default=DEFAULT_POLL_SECONDS)
    args = parser.parse_args(argv)

    done, summary, elapsed = wait_for_finish(
        args.log,
        args.max_seconds,
        marker=args.marker,
        poll_seconds=args.poll_seconds,
    )
    print(
        build_report(done, summary, elapsed, log=args.log, max_seconds=args.max_seconds),
        flush=True,
    )
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except BaseException:  # 확인 명령은 어떤 예외에서도 도구 출력을 깨지 않습니다
        raise SystemExit(0) from None
