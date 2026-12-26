#!/usr/bin/env python3
"""입찰 중인 대상 업종 공고의 독소조항 사전 분석을 지금 한 번 실행합니다.

기본은 대상 수만 세는 드라이런이고 `--apply` 일 때만 내려받아 분석합니다.
정기 작업과 같은 함수를 씁니다.

    uv run python scripts/copilot_risk_preanalyze.py
    uv run python scripts/copilot_risk_preanalyze.py --apply --limit 20
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.app.core.config import settings
from src.app.core.db import SessionLocal
from src.app.services.copilot import collect_trigger as trigger
from src.app.services.copilot import preanalyze


def _dry_run(limit: int) -> dict[str, Any]:
    client = trigger.get_collect_redis().client()
    session = SessionLocal()
    try:
        targets = preanalyze.find_targets(session, client)
    finally:
        session.close()
    return {
        "mode": "dry-run",
        "targets": len(targets),
        "would_run": min(limit, len(targets)),
        "suppression_checked": client is not None,
    }


async def _apply(limit: int) -> dict[str, Any]:
    from redis import asyncio as aioredis

    from src.tasks.scheduled_tasks import analyze_stored_notice, collect_and_analyze_notice

    redis = aioredis.from_url(settings.REDIS_URL)
    try:
        return await preanalyze.run_preanalyze(
            {"redis": redis},
            limit=limit,
            interval_seconds=settings.COPILOT_RISK_PREANALYZE_INTERVAL_SECONDS,
            collect=collect_and_analyze_notice,
            reanalyze=analyze_stored_notice,
        )
    finally:
        await redis.aclose()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--apply", action="store_true", help="실제로 내려받아 분석합니다")
    parser.add_argument("--limit", type=int, default=settings.COPILOT_RISK_PREANALYZE_LIMIT)
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO)

    result = asyncio.run(_apply(args.limit)) if args.apply else _dry_run(args.limit)
    print(json.dumps(result, ensure_ascii=False))
    return 1 if result.get("status") == "failed" else 0


if __name__ == "__main__":
    raise SystemExit(main())
