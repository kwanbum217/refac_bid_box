"""코파일럿 이용권 수동 부여 스크립트.

결제 없이 관리자가 시범 고객에게 이용권을 부여합니다. 기본은 dry-run 이며
`--execute` 를 붙여야 DB 에 씁니다.

    uv run python scripts/copilot_grant_entitlement.py \
        --user-id 7 --plan light \
        --start 2026-12-01 --end 2026-12-31 \
        --note "시범 고객" --execute

`--start` 와 `--end` 는 KST 달력 날짜이고 끝 날짜를 포함합니다. DB 에는
KST 00:00 을 UTC naive 로 환산해 저장합니다.
"""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from datetime import date, datetime, time, timedelta

from src.app.core.db import SessionLocal
from src.app.services.copilot.entitlements import grant_entitlement

# 이용권 기간은 KST 달력 날짜로 입력받습니다. 한국은 일광절약시간이 없습니다.
SEOUL_UTC_OFFSET = timedelta(hours=9)


def _parse_date(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"YYYY-MM-DD 형식이 아닙니다: {value}") from exc


def _kst_day_start_utc(day: date) -> datetime:
    """KST 달력 날짜의 00:00 을 UTC naive 로 환산합니다."""
    return datetime.combine(day, time.min) - SEOUL_UTC_OFFSET


def _period_bounds(start: date, end: date) -> tuple[datetime, datetime]:
    """시작일 00:00 부터 끝일 다음 날 00:00 까지의 UTC 구간을 만듭니다."""
    if start > end:
        raise ValueError("시작일은 끝일보다 늦을 수 없습니다.")
    return _kst_day_start_utc(start), _kst_day_start_utc(end + timedelta(days=1))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="코파일럿 이용권 수동 부여 (기본 dry-run)",
    )
    parser.add_argument("--user-id", type=int, required=True, help="이용권을 받을 회원 ID")
    parser.add_argument("--plan", required=True, help="copilot_plans.code (예: light, pro)")
    parser.add_argument("--start", type=_parse_date, required=True, help="시작일 YYYY-MM-DD (KST)")
    parser.add_argument(
        "--end",
        type=_parse_date,
        required=True,
        help="끝일 YYYY-MM-DD (KST, 끝일 포함)",
    )
    parser.add_argument("--note", default=None, help="부여 사유·메모")
    parser.add_argument(
        "--execute",
        action="store_true",
        help="실제로 DB 에 기록합니다. 없으면 dry-run 출력만 합니다.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        period_start, period_end = _period_bounds(args.start, args.end)
    except ValueError as exc:
        parser.error(str(exc))

    if not args.execute:
        print("[dry-run] DB 를 바꾸지 않습니다.")
        print(f"user_id={args.user_id}")
        print(f"plan={args.plan}")
        print("granted_by=admin")
        print(f"period_start={period_start.isoformat()}")
        print(f"period_end={period_end.isoformat()}")
        print(f"note={args.note or ''}")
        print("실제로 부여하려면 --execute 를 붙여 다시 실행하십시오.")
        return 0

    session = SessionLocal()
    try:
        row = grant_entitlement(
            session,
            user_id=args.user_id,
            plan_code=args.plan,
            period_start=period_start,
            period_end=period_end,
            granted_by="admin",
            note=args.note,
        )
        print(f"부여 완료: id={row.id}")
        print(f"user_id={row.user_id}")
        print(f"plan={row.plan_code}")
        print(f"period_start={row.period_start.isoformat()}")
        print(f"period_end={row.period_end.isoformat()}")
    except ValueError as exc:
        print(f"오류: {exc}")
        return 1
    finally:
        session.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
