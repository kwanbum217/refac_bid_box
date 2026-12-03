#!/usr/bin/env python3
"""과거 부정당제재 기간 소급 수집.

일일 수집(`sanction_sync_task`)은 직전 성공 회차 다음 날부터의 증분만 봅니다.
첫 배포 전에 시작해 아직 유효한 제재는 그 범위 밖이라 영구 누락되므로, 이
스크립트로 제재 시작일 기준 과거 구간을 한 번 훑습니다.

기본 범위는 오늘부터 3년 전까지입니다. 부정당업자 입찰참가자격 제한의 법정
상한이 2년(국가계약법 시행령 제76조)이므로, 공고 게시·마감 여유 1년을 더하면
아직 유효할 수 있는 과거 제재를 모두 덮습니다.

지정 기간은 `--window-days`(기본 90일) 창으로 잘라 순서대로 수집합니다. 실측
에서 API 가 3년 창도 받았지만, 한 창의 페이지 순회와 중단 뒤 재실행 비용을
줄이려고 90일로 나눕니다. 요청 간격은 1초 이상이며, 같은 창을 다시 돌려도
저장 키(`source_ref`)가 같아 행이 늘지 않습니다.

`--dry-run` 은 DB 에 쓰지 않고 창별 수집 건수만 셉니다. 서비스 키 값은 코드,
표준출력, 로그 어디에도 남기지 않습니다.

실행:
    uv run python scripts/backfill_sanctions.py --dry-run
    uv run python scripts/backfill_sanctions.py --start-date 2023-12-01
    uv run python scripts/backfill_sanctions.py --start-date 2023-12-01 --end-date 2024-03-01

설계 정본: docs/analysis/copilot_sanction_cases_20261203.md 5장 F1.
"""

from __future__ import annotations

import argparse
import logging
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy.orm import Session

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.app.core.config import settings  # noqa: E402
from src.app.core.db import SessionLocal  # noqa: E402
from src.app.services.business.sanction_client import fetch_sanctions  # noqa: E402
from src.app.services.business.sanction_store import (  # noqa: E402
    INGEST_STATUS_SUCCESS,
    ingest_sanctions,
    record_coverage_start,
)

logger = logging.getLogger(__name__)

DEFAULT_BACKFILL_YEARS = 3
DEFAULT_WINDOW_DAYS = 90
MIN_REQUEST_INTERVAL_SECONDS = 1.0

Window = tuple[date, date]


@dataclass(frozen=True)
class BackfillResult:
    """백필 1회의 요약."""

    windows: int
    fetched: int
    inserted: int
    updated: int
    dry_run: bool


def default_start_date(today: date) -> date:
    """오늘 기준 3년 전 날짜. 2월 29일은 2월 28일로 보정한다."""
    try:
        return today.replace(year=today.year - DEFAULT_BACKFILL_YEARS)
    except ValueError:
        return today.replace(year=today.year - DEFAULT_BACKFILL_YEARS, day=28)


def iter_windows(start: date, end: date, window_days: int = DEFAULT_WINDOW_DAYS) -> list[Window]:
    """[start, end] 를 window_days 이하의 연속 창으로 나눈다."""
    if start > end:
        raise ValueError("start-date 가 end-date 보다 늦습니다")
    if window_days < 1:
        raise ValueError("window-days 는 1 이상이어야 합니다")

    windows: list[Window] = []
    cursor = start
    while cursor <= end:
        window_end = min(cursor + timedelta(days=window_days - 1), end)
        windows.append((cursor, window_end))
        cursor = window_end + timedelta(days=1)
    return windows


def run_backfill(
    *,
    start_date: date,
    end_date: date,
    dry_run: bool = False,
    window_days: int = DEFAULT_WINDOW_DAYS,
    service_key: str | None = None,
    session_factory: Callable[[], Session] | None = None,
    sleep: Callable[[float], None] | None = None,
    now: date | None = None,
) -> BackfillResult:
    """기간을 창으로 나눠 수집·저장한다.

    dry-run 은 세션을 만들지 않고 `fetch_sanctions` 건수만 합산한다. 실제
    저장은 창마다 커밋하므로 중단 뒤 같은 명령을 다시 돌려도 안전하다.
    """
    windows = iter_windows(start_date, end_date, window_days)
    key = settings.G2B_USRINFO_SERVICE_KEY if service_key is None else service_key
    if not key.strip():
        raise RuntimeError("G2B_USRINFO_SERVICE_KEY 가 비어 있어 백필을 건너뜁니다")

    pause = sleep or _sleep_between_requests
    fetched = inserted = updated = 0

    if dry_run:
        with httpx.Client() as client:
            for index, (window_start, window_end) in enumerate(windows):
                if index:
                    pause(MIN_REQUEST_INTERVAL_SECONDS)
                fetched += len(
                    fetch_sanctions(
                        client=client,
                        service_key=key,
                        start_date=window_start,
                        end_date=window_end,
                        request_interval_seconds=MIN_REQUEST_INTERVAL_SECONDS,
                    )
                )
        return BackfillResult(
            windows=len(windows),
            fetched=fetched,
            inserted=0,
            updated=0,
            dry_run=True,
        )

    factory = session_factory or SessionLocal
    session = factory()
    try:
        with httpx.Client() as client:
            for index, (window_start, window_end) in enumerate(windows):
                if index:
                    pause(MIN_REQUEST_INTERVAL_SECONDS)
                result = ingest_sanctions(
                    session,
                    client=client,
                    service_key=key,
                    start_date=window_start,
                    end_date=window_end,
                    now=_now_datetime(now),
                    request_interval_seconds=MIN_REQUEST_INTERVAL_SECONDS,
                )
                if result.status == INGEST_STATUS_SUCCESS:
                    fetched += result.fetched
                    inserted += result.inserted
                    updated += result.updated
    finally:
        session.close()

    record_coverage_start(start_date)
    return BackfillResult(
        windows=len(windows),
        fetched=fetched,
        inserted=inserted,
        updated=updated,
        dry_run=False,
    )


def build_parser(today: date | None = None) -> argparse.ArgumentParser:
    base = today or date.today()
    parser = argparse.ArgumentParser(
        description="부정당제재 제재 시작일 기준 과거 구간 소급 수집",
    )
    parser.add_argument(
        "--start-date",
        default=default_start_date(base).isoformat(),
        help="시작일 YYYY-MM-DD. 기본 오늘 기준 3년 전",
    )
    parser.add_argument(
        "--end-date",
        default=base.isoformat(),
        help="종료일 YYYY-MM-DD. 기본 오늘",
    )
    parser.add_argument(
        "--window-days",
        type=int,
        default=DEFAULT_WINDOW_DAYS,
        help=f"한 번에 조회할 기간(일). 기본 {DEFAULT_WINDOW_DAYS}",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="DB 에 쓰지 않고 수집 건수만 확인",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    # httpx 는 INFO 에서 요청 URL 을 남기고, 그 쿼리에 ServiceKey 가 들어 있다.
    # 키 값이 표준출력·로그에 새지 않도록 요청 로거를 경고 이상만 내보낸다.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        start_date = date.fromisoformat(args.start_date)
        end_date = date.fromisoformat(args.end_date)
        iter_windows(start_date, end_date, args.window_days)
    except ValueError as exc:
        parser.error(str(exc))

    try:
        result = run_backfill(
            start_date=start_date,
            end_date=end_date,
            dry_run=args.dry_run,
            window_days=args.window_days,
        )
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except Exception:
        logger.exception("부정당제재 백필 실패")
        return 1

    mode = "dry-run" if result.dry_run else "저장"
    print(
        f"부정당제재 백필 {mode} 완료: 창 {result.windows}개, 수집 {result.fetched}건, "
        f"신규 {result.inserted}건, 갱신 {result.updated}건"
    )
    return 0


def _sleep_between_requests(seconds: float) -> None:
    import time

    time.sleep(seconds)


def _now_datetime(today: date | None) -> Any:
    if today is None:
        return None
    from datetime import datetime, time

    return datetime.combine(today, time.min)


if __name__ == "__main__":
    raise SystemExit(main())
