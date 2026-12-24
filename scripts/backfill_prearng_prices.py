#!/usr/bin/env python3
"""
scripts/backfill_prearng_prices.py

나라장터 개찰결과 예비가격 상세(용역) 소급 수집 스크립트.

기본은 dry-run 입니다. `--execute` 를 명시할 때만 실제 API 호출과 적재를 합니다.
API 창 상한이 약 1개월이라 --start/--end(YYYY-MM) 구간을 달력 월 단위로 쪼개
공고당 1행으로 집약해 `bid_prearng_prices` 에 `INSERT IGNORE` 로 멱등 적재합니다.

서비스 키 값은 로그·표준출력에 기록하지 않습니다.

실행:
    uv run python scripts/backfill_prearng_prices.py --start 2026-01 --end 2026-03
    uv run python scripts/backfill_prearng_prices.py --start 2026-01 --end 2026-03 --execute
"""

from __future__ import annotations

import argparse
import asyncio
import math
import sys
from collections import Counter
from collections.abc import Sequence
from datetime import date, datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from sqlalchemy import func, select  # noqa: E402

from src.app.core.db import SessionLocal  # noqa: E402
from src.app.models.bids import BidAnnouncement  # noqa: E402
from src.app.models.prearng_prices import BidPrearngPrice  # noqa: E402
from src.app.services.api_collector import (  # noqa: E402
    PrearngResponseError,
    RangeCollectionError,
    stream_servc_prearng_range,
)
from src.app.services.collector_service import _bulk_insert  # noqa: E402

QUOTA_ERROR_TYPES = frozenset({"PrearngResponseError:429", "PrearngResponseError:22"})


def _is_quota_error(error_types: dict[str, str]) -> bool:
    return any(value in QUOTA_ERROR_TYPES for value in error_types.values())


def _describe_error_types(error_types: dict[str, str]) -> str:
    counts = Counter(error_types.values())
    if not counts:
        return "원인 미상"
    return ", ".join(f"{name} {count}건" for name, count in sorted(counts.items()))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="개찰결과 예비가격 상세(용역) 소급 수집 (기본 dry-run)"
    )
    parser.add_argument("--start", required=True, help="시작 월 (YYYY-MM)")
    parser.add_argument("--end", required=True, help="종료 월 (YYYY-MM)")
    parser.add_argument(
        "--max-calls",
        type=int,
        default=2000,
        help="이번 실행에서 예상 호출 수 상한. 기본 2000",
    )
    parser.add_argument(
        "--delay-seconds",
        type=float,
        default=2.0,
        help="월 창 사이 대기 초. 기본 2.0",
    )
    parser.add_argument(
        "--execute",
        action="store_true",
        help="실제 API 호출과 적재를 수행합니다. 기본은 dry-run 입니다.",
    )
    return parser


def _month_from_window(window_bgn: str) -> str:
    return f"{window_bgn[:4]}-{window_bgn[4:6]}"


def _estimate_calls_for_windows(windows: list[tuple[str, str]]) -> tuple[int, bool]:
    """DB SELECT 로 월별 개찰 용역 공고 수를 세어 예상 호출 수를 추정합니다.

    구간 API 는 예비가격 상세 행(공고당 약 15행)을 페이지 500행 단위로
    내려주므로 공고 수 x 15 / 500 을 창별 최소 1회로 올림합니다. DB 에 닿지
    못하면 호출 수를 알 수 없으므로 창 수를 최소값으로 둡니다.
    """
    estimated = 0
    session = None
    try:
        session = SessionLocal()
        for window_bgn, window_end in windows:
            start = datetime.strptime(window_bgn[:6] + "01", "%Y%m%d")
            end_year = int(window_end[:4])
            end_month = int(window_end[4:6])
            end = date(end_year + (end_month == 12), (end_month % 12) + 1, 1)
            count = session.scalar(
                select(func.count(func.distinct(BidAnnouncement.bid_ntce_no))).where(
                    BidAnnouncement.category == "Servc",
                    BidAnnouncement.openg_dt >= start,
                    BidAnnouncement.openg_dt < datetime.combine(end, datetime.min.time()),
                )
            )
            notices = int(count or 0)
            estimated += max(1, math.ceil(notices * 15 / 500))
        return estimated, True
    except Exception:
        if session is not None:
            session.close()
            session = None
        return len(windows), False
    finally:
        if session is not None:
            session.close()


async def _execute_range(start_month: str, end_month: str) -> int:
    session = SessionLocal()
    try:
        return await stream_servc_prearng_range(
            start_month,
            end_month,
            lambda rows: _bulk_insert(session, BidPrearngPrice, rows),
        )
    finally:
        session.close()


async def _execute_windows(
    windows: list[tuple[str, str]], *, max_calls: int, delay_seconds: float
) -> tuple[int, list[str]]:
    """창을 하나씩 순차 실행해 호출 상한과 속도 제한을 지킵니다.

    한도 초과(재시도 후에도 계속되는 HTTP 429 또는 결과코드 22) 응답을 만나면 남은 창을 호출하지
    않고 중단합니다. 그 밖의 실패는 해당 창만 실패로 남기고 다음 창으로
    넘어갑니다.
    """
    saved_total = 0
    failed_months: list[str] = []
    spent = 0
    for index, (window_bgn, _window_end) in enumerate(windows):
        month = _month_from_window(window_bgn)
        month_estimate, _known = _estimate_calls_for_windows([(window_bgn, _window_end)])
        if spent + month_estimate > max_calls:
            print(
                f"호출 상한({max_calls}회)에 닿아 {month} 창부터 남겨 둡니다. "
                "다음 실행에서 --start 로 이어서 받으십시오.",
                file=sys.stderr,
            )
            break
        if index and delay_seconds > 0:
            await asyncio.sleep(delay_seconds)
        remaining_windows = len(windows) - index - 1
        try:
            saved_total += await _execute_range(month, month)
        except RangeCollectionError as exc:
            saved_total += exc.saved
            failed_months.append(month)
            if _is_quota_error(exc.failed_error_types):
                print(
                    f"한도 초과 응답(재시도 후에도 HTTP 429 또는 결과코드 22)으로 {month} 창에서 "
                    f"중단합니다(사유: {_describe_error_types(exc.failed_error_types)}). "
                    f"남은 창 {remaining_windows}개는 다음 실행에서 "
                    "이어서 받으십시오.",
                    file=sys.stderr,
                )
                break
            print(
                f"{month} 창 실패({_describe_error_types(exc.failed_error_types)}): "
                "다음 창으로 계속합니다.",
                file=sys.stderr,
            )
        except PrearngResponseError as exc:
            failed_months.append(month)
            if exc.quota_exceeded:
                print(
                    f"한도 초과 응답(재시도 후에도 HTTP 429 또는 결과코드 22)으로 {month} 창에서 "
                    f"중단합니다(사유: PrearngResponseError:{exc.result_code}). "
                    f"남은 창 {remaining_windows}개는 다음 실행에서 "
                    "이어서 받으십시오.",
                    file=sys.stderr,
                )
                break
            print(
                f"{month} 창 실패(PrearngResponseError:{exc.result_code}): 다음 창으로 계속합니다.",
                file=sys.stderr,
            )
        spent += month_estimate
    return saved_total, failed_months


def run(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    from src.app.services.api_collector import split_prearng_month_windows

    try:
        windows = split_prearng_month_windows(args.start, args.end)
    except ValueError as exc:
        print(f"입력 오류: {exc}", file=sys.stderr)
        return 2

    if args.max_calls < 1:
        print("입력 오류: --max-calls 는 1 이상이어야 합니다.", file=sys.stderr)
        return 2
    if args.delay_seconds < 0:
        print("입력 오류: --delay-seconds 는 0 이상이어야 합니다.", file=sys.stderr)
        return 2

    print(f"대상 월 창 {len(windows)}개: {args.start} ~ {args.end}")
    for window_bgn, window_end in windows:
        print(f"  - {window_bgn} ~ {window_end}")
    estimated_calls, known = _estimate_calls_for_windows(windows)
    estimate_label = "예상 호출" if known else "최소 호출"
    print(
        f"{estimate_label} {estimated_calls}회 (건당 약 15행·페이지 500행 가정, "
        f"호출 상한 {args.max_calls}회, 창 사이 {args.delay_seconds:g}초 대기)"
    )
    print(
        "중단 뒤에는 마지막으로 받은 월 다음 달을 --start 로 지정해 이어서 받습니다. "
        "이미 적재된 공고는 INSERT IGNORE 로 중복되지 않습니다."
    )

    if not args.execute:
        print("dry-run 입니다. 실제 호출·적재는 --execute 를 명시해야 수행합니다.")
        return 0

    saved, failed_months = asyncio.run(
        _execute_windows(windows, max_calls=args.max_calls, delay_seconds=args.delay_seconds)
    )
    if failed_months:
        print(
            f"부분 실패: 적재 {saved}건, 실패 월 {len(failed_months)}개 ({', '.join(failed_months)})",
            file=sys.stderr,
        )
        return 1
    print(f"적재 완료: {saved}건")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    return run(argv)


if __name__ == "__main__":
    raise SystemExit(main())
