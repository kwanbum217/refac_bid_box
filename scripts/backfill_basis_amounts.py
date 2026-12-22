#!/usr/bin/env python3
"""
scripts/backfill_basis_amounts.py

나라장터 용역 기초금액·예비가격 범위 소급 수집 스크립트.

기본은 저장하지 않는 예행이고, `--apply` 일 때만 `bid_basis_amounts` 에 멱등
저장합니다. `--from`·`--to`(YYYY-MM-DD)를 API 상한 이하(7일) 창으로 나눠 각 창을
조회하며, 창별 totalCount 와 실제 수신 건수가 다르면 실패로 끝납니다.
마지막에 수집·저장·갱신·공란 건수를 출력합니다.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from src.app.core.db import SessionLocal
from src.app.services.api_collector import mask_credentials
from src.app.services.basis_amounts import (
    BasisAmountSaveResult,
    collect_basis_amounts,
    split_basis_amount_windows,
    upsert_basis_amounts,
)
from src.tasks.error_payload import summarize_error


@dataclass
class BackfillSummary:
    fetched: int = 0
    inserted: int = 0
    updated: int = 0
    blank: int = 0
    unchanged: int = 0
    stale: int = 0

    def add_save_result(self, result: BasisAmountSaveResult) -> None:
        self.inserted += result.inserted
        self.updated += result.updated
        self.blank += result.blank
        self.unchanged += result.unchanged
        self.stale += result.stale


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="용역 기초금액·예비가격 범위 소급 수집(기본 예행)",
    )
    parser.add_argument("--from", dest="from_date", required=True, help="시작일 YYYY-MM-DD")
    parser.add_argument("--to", dest="to_date", required=True, help="종료일 YYYY-MM-DD")
    parser.add_argument(
        "--apply",
        action="store_true",
        help="실제로 DB 에 저장합니다. 생략하면 예행만 수행합니다.",
    )
    return parser


async def run_backfill(from_date: str, to_date: str, *, apply: bool) -> BackfillSummary:
    # 요청 구간을 먼저 검증하고 7일 이하 창으로 나눕니다.
    split_basis_amount_windows(from_date, to_date)
    summary = BackfillSummary()

    def sink(rows: list[dict[str, Any]]) -> None:
        if not apply:
            summary.blank += sum(1 for row in rows if row.get("bssamt") is None)
            return
        session = SessionLocal()
        try:
            result = upsert_basis_amounts(session, rows)
            session.commit()
            summary.add_save_result(result)
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    collection = await collect_basis_amounts(from_date, to_date, sink)
    summary.fetched = collection.fetched
    return summary


def format_summary(summary: BackfillSummary) -> str:
    return (
        f"수집={summary.fetched} 저장={summary.inserted} 갱신={summary.updated} "
        f"공란={summary.blank} 변경없음={summary.unchanged} 이전값무시={summary.stale}"
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    try:
        summary = asyncio.run(run_backfill(args.from_date, args.to_date, apply=bool(args.apply)))
    except Exception as exc:
        message = mask_credentials(summarize_error(exc))
        print(f"기초금액 소급 수집 실패: {message}", file=sys.stderr)
        return 1
    mode = "적용" if args.apply else "예행"
    print(f"[{mode}] {args.from_date}~{args.to_date} {format_summary(summary)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
