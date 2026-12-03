"""4단계 낙찰 실적 자동 산출(설계서 8.3).

사업자번호를 등록한 회원의 낙찰 실적을 `bid_results.raw_data` 의
`bidwinnrBizno` 로 찾아 `account_win_records` 에 사용자·업무구분 단위로 다시
쓴다. 집계 기간은 설계서 8.3 의 "최근 3년" 을 따르되, 조사 보고서
`.orca/reports/copilot_r2_sanction_bizno_20261201.md` 4절에 따라 2024년 이전
`raw_data` 가 비어 있으므로 2025-01-01 을 하한으로 둔다. 즉 시작은
`max(2025-01-01, 기준일 3년 전 같은 날짜)` 이고 끝은 기준일 다음 날 0시
미만이다. 2024년 이전분은 자기 신고(설계 6.3)를 유지한다. 화면·카드 연결은
D2b 범위다.

사용자 수와 무관하게 `bid_results` 를 id 순서로 한 번만 훑는다. `raw_data`
JSON 전체를 파이썬으로 올리지 않고 방언별 JSON 함수로 `bidwinnrBizno` 와
`sucsfbidAmt` 키만 꺼낸다. 낙찰금액 컬럼 `sucsf_bid_amt` 가 NULL 이면 원문
`sucsfbidAmt` 를 정수로 파싱해 대신 쓴다. 외국법인 번호(`F` 로 시작)는
`normalize_bizno` 가 None 을 돌려주므로 집계에서 빠진다.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from src.app.core.timeutil import utcnow
from src.app.models.bids import BidResult
from src.app.models.business import AccountBusinessIdentity, AccountWinRecord
from src.app.services.business.bizno import normalize_bizno

# 조사 결과 2024년 이전 raw_data 가 비어 있어 자동 산출 하한을 2025-01-01 로
# 둔다. 설계서 8.3 의 "최근 3년" 창과 이 하한 중 늦은 쪽이 실제 시작이 된다.
WIN_RECORDS_PERIOD_START = datetime(2025, 1, 1)
WIN_RECORDS_SCAN_CHUNK_SIZE = 20000
_BIZNO_JSON_PATH = "$.bidwinnrBizno"
_AMOUNT_JSON_PATH = "$.sucsfbidAmt"

# 사업자번호 복호화 함수 계약. D1 이 만드는 identity 모듈의 get_user_bizno 와
# 같은 서명이며, 시험에서는 가짜 함수를 넣는다.
BiznoLookup = Callable[[Session, int], "str | None"]


@dataclass(frozen=True)
class RefreshResult:
    """낙찰 실적 산출 1회의 결과 요약."""

    users: int
    rows_scanned: int
    records_written: int


def refresh_win_records(
    session: Session,
    *,
    now: datetime | None = None,
    bizno_lookup: BiznoLookup | None = None,
    chunk_size: int = WIN_RECORDS_SCAN_CHUNK_SIZE,
) -> RefreshResult:
    """등록 회원의 낙찰 실적을 다시 계산해 `account_win_records` 를 갱신한다.

    `bizno_lookup` 이 없으면 복호화 모듈(`identity.get_user_bizno`)을 지연
    import 한다. 모듈이 없으면 ImportError 를 그대로 올려 호출자가 disabled 로
    처리하게 한다. 쓰기는 마지막 한 트랜잭션으로 모으고, 실적이 사라졌거나
    사업자번호를 해제한 사용자의 기존 행은 지운다.
    """
    if chunk_size <= 0:
        raise ValueError("chunk_size 는 1 이상이어야 합니다.")
    if bizno_lookup is None:
        from src.app.services.business.identity import get_user_bizno

        bizno_lookup = get_user_bizno

    refreshed_at = (now or utcnow()).replace(microsecond=0)
    period_end = datetime(refreshed_at.year, refreshed_at.month, refreshed_at.day)
    period_start = _win_records_period_start(period_end)
    period_end_exclusive = period_end + timedelta(days=1)

    user_ids = list(
        session.execute(
            select(AccountBusinessIdentity.user_id)
            .distinct()
            .order_by(AccountBusinessIdentity.user_id)
        )
        .scalars()
        .all()
    )
    bizno_to_user: dict[str, int] = {}
    for user_id in user_ids:
        normalized = normalize_bizno(bizno_lookup(session, user_id))
        if normalized is not None:
            bizno_to_user.setdefault(normalized, user_id)

    aggregates: dict[tuple[int, str], tuple[int, int]] = {}
    rows_scanned = 0
    last_id = 0
    bizno_expression = _bizno_json_expression(session)
    amount_expression = _amount_json_expression(session)
    while True:
        rows = session.execute(
            select(
                BidResult.id,
                BidResult.category,
                BidResult.sucsf_bid_amt,
                bizno_expression.label("bidwinnr_bizno"),
                amount_expression.label("raw_sucsf_amt"),
            )
            .where(
                BidResult.id > last_id,
                BidResult.rl_openg_dt.is_not(None),
                BidResult.rl_openg_dt >= period_start,
                BidResult.rl_openg_dt < period_end_exclusive,
            )
            .order_by(BidResult.id)
            .limit(chunk_size)
        ).all()
        if not rows:
            break

        for row in rows:
            rows_scanned += 1
            normalized = normalize_bizno(row.bidwinnr_bizno)
            if normalized is None:
                continue
            matched_user_id = bizno_to_user.get(normalized)
            if matched_user_id is None:
                continue
            key = (matched_user_id, row.category)
            count, amount = aggregates.get(key, (0, 0))
            win_amount = (
                row.sucsf_bid_amt
                if row.sucsf_bid_amt is not None
                else _parse_amount(row.raw_sucsf_amt)
            )
            aggregates[key] = (count + 1, amount + int(win_amount))

        last_id = rows[-1].id
        if len(rows) < chunk_size:
            break

    return RefreshResult(
        users=len(user_ids),
        rows_scanned=rows_scanned,
        records_written=_write_records(
            session,
            aggregates=aggregates,
            period_start=period_start,
            period_end=period_end,
            refreshed_at=refreshed_at,
        ),
    )


def _win_records_period_start(period_end: datetime) -> datetime:
    """3년 전 같은 날짜와 2025-01-01 하한 중 늦은 쪽을 돌려준다."""
    try:
        three_years_ago = period_end.replace(year=period_end.year - 3)
    except ValueError:
        # 윤년 2월 29일 기준일은 3년 전에 같은 날짜가 없으므로 2월 28일로 둔다.
        three_years_ago = period_end.replace(year=period_end.year - 3, day=28)
    return max(WIN_RECORDS_PERIOD_START, three_years_ago)


def _parse_amount(raw: Any) -> int:
    """원문 낙찰금액 문자열을 정수로 파싱한다. 빈 값·비숫자는 0."""
    if raw is None:
        return 0
    text = str(raw).strip().replace(",", "")
    if not text:
        return 0
    try:
        return int(text)
    except ValueError:
        return 0


def _write_records(
    session: Session,
    *,
    aggregates: dict[tuple[int, str], tuple[int, int]],
    period_start: datetime,
    period_end: datetime,
    refreshed_at: datetime,
) -> int:
    """집계 결과를 upsert 하고 사라진 행을 지운 뒤 한 번만 커밋한다."""
    existing: dict[tuple[int, str], AccountWinRecord] = {
        (row.user_id, row.category): row
        for row in session.execute(
            select(AccountWinRecord).where(AccountWinRecord.period_start == period_start)
        )
        .scalars()
        .all()
    }

    for key, stale_row in list(existing.items()):
        if key not in aggregates:
            session.delete(stale_row)

    written = 0
    for (user_id, category), (count, amount) in aggregates.items():
        row: AccountWinRecord | None = existing.get((user_id, category))
        if row is None:
            session.add(
                AccountWinRecord(
                    user_id=user_id,
                    period_start=period_start,
                    period_end=period_end,
                    category=category,
                    win_count=count,
                    win_amount=amount,
                    refreshed_at=refreshed_at,
                )
            )
        else:
            row.period_end = period_end
            row.win_count = count
            row.win_amount = amount
            row.refreshed_at = refreshed_at
        written += 1

    session.commit()
    return written


def _bizno_json_expression(session: Session) -> Any:
    """`raw_data` 에서 `bidwinnrBizno` 값만 꺼내는 방언별 SQL 식."""
    dialect = session.get_bind().dialect.name
    extracted = func.json_extract(BidResult.raw_data, _BIZNO_JSON_PATH)
    if dialect == "mysql":
        return func.json_unquote(extracted)
    return extracted


def _amount_json_expression(session: Session) -> Any:
    """`raw_data` 에서 `sucsfbidAmt` 원문만 꺼내는 방언별 SQL 식."""
    dialect = session.get_bind().dialect.name
    extracted = func.json_extract(BidResult.raw_data, _AMOUNT_JSON_PATH)
    if dialect == "mysql":
        return func.json_unquote(extracted)
    return extracted


__all__ = [
    "WIN_RECORDS_PERIOD_START",
    "WIN_RECORDS_SCAN_CHUNK_SIZE",
    "BiznoLookup",
    "RefreshResult",
    "refresh_win_records",
]
