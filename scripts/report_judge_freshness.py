#!/usr/bin/env python3
"""대상 업종 판정 신선도 리포트(읽기 전용).

모집단 대비 현 규칙 버전 판정률, 24시간 초과 미판정 건수, 최장 지연을 셉니다.
`AGENTS.md` 2026-12-16 결정(설계 A안 + B3)의 지표이며, 일일 판정 고리
(`src/tasks/judge_daily_task.py`)가 알림 여부를 판단할 때 이 모듈의 정의를
그대로 읽습니다. 정의가 두 곳으로 갈라지지 않게 여기에만 둡니다.

DB 는 SELECT 만 합니다. 행을 쓰거나 고치지 않습니다.

- 모집단: 대상 업종(파견·경비·위생관리·유료직업소개·시설관리) 적격심사 공고의 최신 차수
  (`scripts.reclass_batch.iter_core4_candidates`, 정본 `coverage.py` 와 같은 정의)
- 판정: `notice_method_reclassifications` 에 현 `RULE_VERSION` 행이 있는지
- 지연: 공고일시부터 지금까지 시간. 24시간을 넘긴 미판정을 `overdue_24h` 로 셉니다.

사용법:
    uv run python scripts/report_judge_freshness.py
    uv run python scripts/report_judge_freshness.py --window-days 7 --json
    uv run python scripts/report_judge_freshness.py --out .orca/reports/judge_freshness.json
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from sqlalchemy.orm import Session  # noqa: E402

from scripts.reclass_batch import (  # noqa: E402
    find_judged_notice_keys,
    iter_core4_candidates,
)
from src.app.core.timeutil import utcnow  # noqa: E402
from src.app.services.method_reclass_rules import RULE_VERSION  # noqa: E402

DEFAULT_WINDOW_DAYS = 30
OVERDUE_HOURS = 24
MAX_LISTED = 20


def _as_naive_utc(value: datetime) -> datetime:
    """aware 시각을 UTC naive 로 맞춥니다. DB 열은 UTC naive 입니다."""
    if value.tzinfo is None:
        return value
    return value.astimezone(UTC).replace(tzinfo=None)


def _delay_hours(bid_ntce_dt: datetime | None, *, now: datetime) -> float | None:
    """공고일시부터 지금까지 시간입니다. 공고일시가 없으면 None 입니다."""
    if bid_ntce_dt is None:
        return None
    return round((now - _as_naive_utc(bid_ntce_dt)).total_seconds() / 3600, 1)


def build_freshness_report(
    db: Session,
    *,
    now: datetime | None = None,
    window_days: int = DEFAULT_WINDOW_DAYS,
    rule_version: str | None = None,
    limit: int = MAX_LISTED,
) -> dict[str, Any]:
    """판정 신선도 지표를 계산합니다. DB 를 바꾸지 않습니다."""
    moment = _as_naive_utc(now or utcnow())
    days = max(1, int(window_days))
    rule = rule_version or RULE_VERSION
    since = moment - timedelta(days=days)

    candidates = iter_core4_candidates(db, since=since)
    keys = [(target.bid_ntce_no, target.bid_ntce_ord) for target in candidates]
    judged_keys = find_judged_notice_keys(db, keys, rule_version=rule)
    unjudged = [
        target
        for target in candidates
        if (target.bid_ntce_no, target.bid_ntce_ord) not in judged_keys
    ]

    delayed: list[dict[str, Any]] = []
    overdue = 0
    max_delay = 0.0
    for target in unjudged:
        hours = _delay_hours(target.bid_ntce_dt, now=moment)
        if hours is None:
            continue
        max_delay = max(max_delay, hours)
        if hours >= OVERDUE_HOURS:
            overdue += 1
        delayed.append(
            {
                "bid_ntce_no": target.bid_ntce_no,
                "bid_ntce_ord": target.bid_ntce_ord,
                "bid_ntce_dt": target.bid_ntce_dt.isoformat() if target.bid_ntce_dt else None,
                "delay_hours": hours,
            }
        )
    delayed.sort(key=lambda item: (-float(item["delay_hours"]), str(item["bid_ntce_no"])))

    population = len(candidates)
    judged = population - len(unjudged)
    return {
        "generated_at": moment.isoformat(timespec="seconds"),
        "rule_version": rule,
        "window_days": days,
        "since": since.isoformat(timespec="seconds"),
        "population": population,
        "judged": judged,
        "unjudged": len(unjudged),
        "judged_ratio": round(judged / population, 4) if population else None,
        "overdue_hours": OVERDUE_HOURS,
        "overdue_24h": overdue,
        "max_delay_hours": round(max_delay, 1),
        "oldest_unjudged": delayed[: max(0, int(limit))],
    }


def _format_text(report: dict[str, Any]) -> str:
    ratio = report.get("judged_ratio")
    ratio_text = f"{float(ratio) * 100:.1f}%" if ratio is not None else "측정 불가"
    lines = [
        f"규칙 버전 {report['rule_version']} / 창 {report['window_days']}일"
        f" (공고일 {report['since']} 이후)",
        f"모집단 {report['population']:,}건 · 판정 {report['judged']:,}건"
        f" ({ratio_text}) · 미판정 {report['unjudged']:,}건",
        f"24시간 초과 미판정 {report['overdue_24h']:,}건"
        f" · 최장 지연 {report['max_delay_hours']}시간",
    ]
    if report["oldest_unjudged"]:
        lines.append("")
        lines.append("가장 오래된 미판정:")
        for item in report["oldest_unjudged"]:
            lines.append(
                f"- {item['bid_ntce_no']}_{item['bid_ntce_ord']} "
                f"{item['bid_ntce_dt']} ({item['delay_hours']}시간)"
            )
    return "\n".join(lines)


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="대상 업종 판정 신선도 리포트(읽기 전용)")
    parser.add_argument(
        "--window-days",
        type=int,
        default=DEFAULT_WINDOW_DAYS,
        help=f"모집단 공고일 창(일). 기본 {DEFAULT_WINDOW_DAYS}",
    )
    parser.add_argument("--limit", type=int, default=MAX_LISTED, help="오래된 미판정 목록 길이")
    parser.add_argument("--json", action="store_true", help="JSON 으로 출력")
    parser.add_argument("--out", default=None, help="리포트 JSON 을 저장할 경로")
    return parser.parse_args(argv)


def main(
    argv: list[str] | None = None,
    *,
    session_factory: Any = None,
    now: datetime | None = None,
) -> int:
    args = _parse_args(argv)
    factory = session_factory
    if factory is None:
        from src.app.core.db import SessionLocal

        factory = SessionLocal
    db = factory()
    try:
        report = build_freshness_report(
            db,
            now=now,
            window_days=args.window_days,
            limit=args.limit,
        )
    finally:
        db.close()

    print(json.dumps(report, ensure_ascii=False, indent=2) if args.json else _format_text(report))
    if args.out:
        path = Path(args.out)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
