#!/usr/bin/env python3
"""
scripts/backfill_prearng_by_notices.py

용역 예비가격 상세를 공고번호 단건 조회(inqryDiv=2)로 소급 수집하는 수동 스크립트.

월 단위 구간 소급(scripts/backfill_prearng_prices.py)이 나라장터에서
'[07] 입력범위값 초과' 로 거부될 때 씁니다. 개찰일 범위에서 예비가격 행이 아직
없는 용역 공고만 골라 호출 상한(--limit) 안에서 수집하고, 적재가 있으면
수요기관명 연결과 기관별 사정률 재집계를 이어서 실행합니다.

기본은 dry-run 입니다. `--execute` 를 명시할 때만 실제 API 호출과 적재를 합니다.

실행:
    python3 scripts/backfill_prearng_by_notices.py --since 2026-10-12
    python3 scripts/backfill_prearng_by_notices.py \
        --since 2026-10-12 --until 2026-11-10 --limit 2000 --execute
"""

from __future__ import annotations

import argparse
import asyncio
import inspect
import sys
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from sqlalchemy import func, select  # noqa: E402
from sqlalchemy.exc import OperationalError  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from src.app.core import config as app_config  # noqa: E402
from src.app.core.db import SessionLocal  # noqa: E402
from src.app.core.timeutil import kst_today, utcnow  # noqa: E402
from src.app.models.bids import BidAnnouncement  # noqa: E402
from src.app.services.api_collector import (  # noqa: E402
    RangeCollectionError,
    stream_servc_prearng_by_notices,
)
from src.app.services.bid_queries import industry_code_match_clause  # noqa: E402
from src.tasks.scheduled_tasks import (  # noqa: E402
    _persist_prearng_rows,
    _run_sajeong_stats_followup,
    select_new_servc_notices,
)

DEFAULT_LIMIT = 2000
MAX_LIMIT = 5000
CANDIDATE_POOL_LIMIT = 50_000
SAMPLE_SIZE = 10
DEFAULT_CHUNK_SIZE = 200
DEFAULT_DELAY_SECONDS = 2.0
# 2026-12-24 감사에서 실측한 500건/720초(약 0.70회/초)를 dry-run 소요 예측에 씁니다.
OBSERVED_CALLS_PER_SECOND = 500 / 720
QUOTA_DEFER_REASON = "quota_limit"
QUOTA_ERROR_TYPES = frozenset({"PrearngResponseError:429", "PrearngResponseError:22"})


@dataclass
class CollectResult:
    saved: int
    failed: list[str] = field(default_factory=list)
    failed_error_types: dict[str, str] = field(default_factory=dict)
    deferred: list[str] = field(default_factory=list)
    deferred_reasons: dict[str, str] = field(default_factory=dict)
    followup: dict[str, Any] = field(default_factory=dict)
    quota_stopped: bool = False


def _is_quota_error(error_types: dict[str, str]) -> bool:
    return any(value in QUOTA_ERROR_TYPES for value in error_types.values())


def _supports_deferred_kwargs(func: Any) -> bool:
    try:
        parameters = inspect.signature(func).parameters
    except (TypeError, ValueError):
        return False
    if "deferred_out" in parameters:
        return True
    has_var_keyword = any(
        parameter.kind is inspect.Parameter.VAR_KEYWORD for parameter in parameters.values()
    )
    has_var_positional = any(
        parameter.kind is inspect.Parameter.VAR_POSITIONAL for parameter in parameters.values()
    )
    return has_var_keyword and not has_var_positional


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="용역 예비가격 상세 공고 단건 소급 수집 (기본 dry-run)"
    )
    parser.add_argument("--since", required=True, help="개찰일 시작 (YYYY-MM-DD)")
    parser.add_argument(
        "--until",
        default=None,
        help="개찰일 종료 (YYYY-MM-DD). 기본은 어제입니다.",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=DEFAULT_LIMIT,
        help=f"호출 상한. 기본 {DEFAULT_LIMIT}, 최대 {MAX_LIMIT}",
    )
    parser.add_argument(
        "--chunk-size",
        type=int,
        default=DEFAULT_CHUNK_SIZE,
        help=f"한 묶음의 공고 호출 수. 기본 {DEFAULT_CHUNK_SIZE}",
    )
    parser.add_argument(
        "--delay-seconds",
        type=float,
        default=DEFAULT_DELAY_SECONDS,
        help=f"묶음 사이 대기 초. 기본 {DEFAULT_DELAY_SECONDS}",
    )
    parser.add_argument(
        "--core4-only",
        action="store_true",
        help="4개 업종(파견·경비·위생관리·유료직업소개) 공고만 대상으로 합니다.",
    )
    parser.add_argument(
        "--execute",
        action="store_true",
        help="실제 API 호출과 적재를 수행합니다. 기본은 dry-run 입니다.",
    )
    return parser


def select_backfill_candidates(
    db: Session,
    *,
    since: date,
    until: date,
    limit: int,
    excluded_out: list[int] | None = None,
    core4_only: bool = False,
) -> list[tuple[str, datetime]]:
    """일일 증분과 같은 후보 조건에 개찰일 범위와 정렬을 더합니다.

    후보 조건(용역, 예비가격 없음)은 일일 증분 `select_new_servc_notices` 를
    그대로 import 해 씁니다. 그 함수는 하한만 받으므로 상한과 최근순 정렬은
    돌려받은 공고번호에 개찰일 범위를 걸어 좁힙니다. 자료 없음으로 기록된
    공고를 빼는 것도 그 함수 안에서 함께 적용됩니다.
    """
    until_dt = datetime.combine(until, time.max)
    since_dt = datetime.combine(since, time.min)
    pool = select_new_servc_notices(
        db,
        now=until_dt,
        lookback_days=(until - since).days + 1,
        limit=CANDIDATE_POOL_LIMIT,
        excluded_out=excluded_out,
    )
    if not pool:
        return []
    if len(pool) >= CANDIDATE_POOL_LIMIT:
        print(
            f"경고: 후보 조회가 상한 {CANDIDATE_POOL_LIMIT}건에 걸렸습니다. "
            "범위를 나눠 실행하십시오.",
            file=sys.stderr,
        )

    filters = [
        BidAnnouncement.category == "Servc",
        BidAnnouncement.bid_ntce_no.in_(pool),
        BidAnnouncement.openg_dt >= since_dt,
        BidAnnouncement.openg_dt <= until_dt,
    ]
    if core4_only:
        filters.append(industry_code_match_clause())
    stmt = (
        select(BidAnnouncement.bid_ntce_no, func.max(BidAnnouncement.openg_dt))
        .where(*filters)
        .group_by(BidAnnouncement.bid_ntce_no)
    )
    try:
        rows = db.execute(stmt).all()
    except OperationalError as exc:
        if core4_only and "bid_announcement_license_limits" in str(exc).lower():
            print(
                "경고: 업종 제한 표가 없어 4개 업종만 선택할 수 없습니다.",
                file=sys.stderr,
            )
            return []
        raise
    by_notice = {row[0]: row[1] for row in rows if row[0]}
    # pool 이 이미 4개 업종 우선, 최근 개찰 순이므로 그 순서를 유지한 채 자릅니다.
    return [(notice, by_notice[notice]) for notice in pool if notice in by_notice][:limit]


async def _collect(
    notices: list[str],
    *,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
    delay_seconds: float = DEFAULT_DELAY_SECONDS,
) -> CollectResult:
    """공고번호 단건 수집을 묶음으로 나눠 속도를 제한하며 수행합니다."""
    result = CollectResult(saved=0)
    size = max(1, chunk_size)
    chunks = [notices[index : index + size] for index in range(0, len(notices), size)]
    accepts_deferred = _supports_deferred_kwargs(stream_servc_prearng_by_notices)
    for index, chunk in enumerate(chunks):
        if index and delay_seconds > 0:
            await asyncio.sleep(delay_seconds)
        chunk_deferred: list[str] = []
        chunk_reasons: dict[str, str] = {}
        kwargs: dict[str, Any] = {
            "min_request_interval_seconds": app_config.PREARNG_REQUEST_INTERVAL_SECONDS
        }
        if accepts_deferred:
            kwargs.update(
                deferred_out=chunk_deferred,
                deferred_reasons_out=chunk_reasons,
            )
        try:
            saved = await stream_servc_prearng_by_notices(chunk, _persist_prearng_rows, **kwargs)
        except RangeCollectionError as exc:
            _merge_deferred(
                result.deferred,
                result.deferred_reasons,
                chunk_deferred,
                chunk_reasons,
            )
            result.saved += exc.saved
            result.failed.extend(notice for notice, _ in exc.failed_ranges)
            result.failed_error_types.update(exc.failed_error_types)
            quota_seen = _is_quota_error(exc.failed_error_types) or any(
                reason == QUOTA_DEFER_REASON for reason in chunk_reasons.values()
            )
            if quota_seen:
                result.quota_stopped = True
                _defer_remaining(chunks[index + 1 :], result)
            break
        _merge_deferred(
            result.deferred,
            result.deferred_reasons,
            chunk_deferred,
            chunk_reasons,
        )
        result.saved += saved
        if any(reason == QUOTA_DEFER_REASON for reason in chunk_reasons.values()):
            result.quota_stopped = True
            _defer_remaining(chunks[index + 1 :], result)
            break

    if result.saved >= 1:
        result.followup = await _run_sajeong_stats_followup(result.saved)
    return result


def _merge_deferred(
    deferred: list[str],
    reasons: dict[str, str],
    chunk_deferred: list[str],
    chunk_reasons: dict[str, str],
) -> None:
    for notice in chunk_deferred:
        if notice not in reasons:
            deferred.append(notice)
        reason = chunk_reasons.get(notice)
        if reason is not None:
            reasons[notice] = reason


def _defer_remaining(remaining_chunks: list[list[str]], result: CollectResult) -> None:
    for chunk in remaining_chunks:
        for notice in chunk:
            if notice not in result.deferred_reasons:
                result.deferred.append(notice)
                result.deferred_reasons[notice] = QUOTA_DEFER_REASON


def _print_distribution(candidates: list[tuple[str, datetime]]) -> None:
    counts = Counter(openg_dt.date() for _, openg_dt in candidates)
    print("개찰일별 분포:")
    for day in sorted(counts, reverse=True):
        print(f"  {day}: {counts[day]}건")


def _parse_date(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise ValueError(f"{value} 는 YYYY-MM-DD 형식이 아닙니다.") from None


def run(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    try:
        since = _parse_date(args.since)
        until = _parse_date(args.until) if args.until else kst_today(utcnow()) - timedelta(days=1)
    except ValueError as exc:
        print(f"입력 오류: {exc}", file=sys.stderr)
        return 2

    if since > until:
        print("입력 오류: --since 는 --until 보다 늦을 수 없습니다.", file=sys.stderr)
        return 2
    if not 1 <= args.limit <= MAX_LIMIT:
        print(f"입력 오류: --limit 은 1 이상 {MAX_LIMIT} 이하여야 합니다.", file=sys.stderr)
        return 2
    if args.chunk_size < 1:
        print("입력 오류: --chunk-size 는 1 이상이어야 합니다.", file=sys.stderr)
        return 2
    if args.delay_seconds < 0:
        print("입력 오류: --delay-seconds 는 0 이상이어야 합니다.", file=sys.stderr)
        return 2

    session = SessionLocal()
    excluded: list[int] = []
    try:
        candidates = select_backfill_candidates(
            session,
            since=since,
            until=until,
            limit=args.limit,
            excluded_out=excluded,
            core4_only=args.core4_only,
        )
    finally:
        session.close()

    print(
        f"후보 공고 {len(candidates)}건 (개찰일 {since} ~ {until}, 상한 {args.limit}건), "
        f"자료 없음 제외 {excluded[0] if excluded else 0}건"
    )
    if not candidates:
        print("수집할 공고가 없습니다.")
        return 0

    _print_distribution(candidates)
    print(f"표본 {min(SAMPLE_SIZE, len(candidates))}건:")
    for notice, openg_dt in candidates[:SAMPLE_SIZE]:
        print(f"  {notice}  {openg_dt:%Y-%m-%d %H:%M}")
    estimated_minutes = max(1, round(len(candidates) / OBSERVED_CALLS_PER_SECOND / 60))
    print(
        f"예상 호출 {len(candidates)}회 (공고당 1회, 이번 실행 상한 {args.limit}회), "
        f"예상 소요 약 {estimated_minutes}분 (실측 {OBSERVED_CALLS_PER_SECOND:.2f}회/초 기준), "
        f"묶음 {args.chunk_size}건·묶음 사이 {args.delay_seconds:g}초 대기"
    )
    scope_label = "4개 업종만 대상" if args.core4_only else "4개 업종 우선"
    print(
        f"{scope_label}·최근 개찰 순으로 조회하며, 중단 뒤 다시 실행하면 "
        "이미 적재된 공고는 후보에서 빠지고 남은 공고부터 이어서 수집합니다."
    )

    if not args.execute:
        print("dry-run 입니다. 실제 호출·적재는 --execute 를 명시해야 수행합니다.")
        return 0

    notices = [notice for notice, _ in candidates]
    result = asyncio.run(
        _collect(notices, chunk_size=args.chunk_size, delay_seconds=args.delay_seconds)
    )
    print(f"적재 완료: {result.saved}건 (조회 {len(notices)}건)")
    if result.saved >= 1:
        print(
            "사정률 후속 단계: "
            f"수요기관명 연결 {result.followup.get('linked')}건, "
            f"기관별 사정률 재집계 {result.followup.get('stats_rebuilt')}"
        )
    deferred_count = len(result.deferred)
    time_count = sum(1 for reason in result.deferred_reasons.values() if reason == "time_budget")
    quota_count = sum(
        1 for reason in result.deferred_reasons.values() if reason == QUOTA_DEFER_REASON
    )
    failure_reasons = Counter(result.failed_error_types.values())
    deferred_reason_text = (
        f"호출 한도 초과(429/22) {quota_count}건, 시간 예산 {time_count}건"
        if deferred_count
        else "없음"
    )
    failure_reason_text = (
        ", ".join(f"{name} {count}건" for name, count in sorted(failure_reasons.items()))
        if failure_reasons
        else "없음"
    )
    print(
        f"결과: 적재 {result.saved}건, 미룬 {deferred_count}건 (사유: {deferred_reason_text}), "
        f"실패 {len(result.failed)}건 (사유: {failure_reason_text})"
    )
    if result.quota_stopped:
        print(
            "한도 초과 응답(HTTP 429 또는 결과코드 22)을 만나 남은 묶음을 호출하지 않고 중단했습니다.",
            file=sys.stderr,
        )
    if result.failed:
        print(f"실패 공고 {len(result.failed)}건:", file=sys.stderr)
        for notice in result.failed:
            error_type = result.failed_error_types.get(notice)
            suffix = f" [{error_type}]" if error_type else ""
            print(f"  {notice}{suffix}", file=sys.stderr)
    if result.failed or deferred_count or result.quota_stopped:
        return 1
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    return run(argv)


if __name__ == "__main__":
    raise SystemExit(main())
