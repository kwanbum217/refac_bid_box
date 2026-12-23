#!/usr/bin/env python3
"""워커 강제 종료로 running 에 남은 자동화 실행의 정리 대상을 미리 본다.

읽기 전용이다. DB 행을 갱신하지 않고 실행 식별자, 시작 시각, 정리 이유만 JSON 으로 출력한다.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime

from src.app.core.db import SessionLocal
from src.app.services.automation_stale_cleanup import (
    get_cleanup_redis_client,
    preview_stale_executions,
)


def _parse_now(value: str | None) -> datetime | None:
    if not value:
        return None
    return datetime.fromisoformat(value)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="오래된 running 자동화 실행 정리 대상 미리보기 (읽기 전용)"
    )
    parser.add_argument(
        "--now",
        default=None,
        help="기준 시각 ISO8601 (생략 시 현재 UTC)",
    )
    parser.add_argument(
        "--grace-seconds",
        type=int,
        default=None,
        help="최대 실행 시간에 더할 여유 초 (생략 시 설정값)",
    )
    args = parser.parse_args(argv)
    now = _parse_now(args.now)

    session = SessionLocal()
    try:
        candidates = preview_stale_executions(
            session,
            now=now,
            grace_seconds=args.grace_seconds,
            redis_client=get_cleanup_redis_client(),
        )
        payload = {
            "dry_run": True,
            "read_only": True,
            "count": len(candidates),
            "candidates": [candidate.as_dict() for candidate in candidates],
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    except Exception as exc:
        print(f"미리보기 실패: {exc}", file=sys.stderr)
        return 1
    finally:
        session.close()


if __name__ == "__main__":
    raise SystemExit(main())
