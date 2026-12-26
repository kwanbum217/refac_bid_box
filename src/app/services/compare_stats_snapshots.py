"""
src/app/services/compare_stats_snapshots.py

비교 통계 사전 집계 스냅샷의 재집계와 조회.

GET /api/v1/bids/compare-stats 의 두 무거운 집계(기관별 상위 10,
매칭 건수)는 하루 한 번 도는 수집 크론으로만 바뀌는 데이터를 매 요청
실시간으로 다시 셉니다. 응답 캐시가 이미 24시간 TTL 이므로 인덱스가
아니라 사전 집계로 해결합니다.

스냅샷은 다섯입니다. snapshot_key='agency_announce_top10' 의 payload 는
응답의 agency_announce_top10 리스트와 똑같은 배열이며 각 항목은 name,
total_base_amount, total_prce, count 네 키를 가집니다.
snapshot_key='matched_count' 의 payload 는 기존 매칭 건수 value 와 함께
같은 1년 공고 창의 매칭률 분자·분모인 matched_count_1y, announce_count_1y 를
가집니다. snapshot_key='announce_by_month' 및 snapshot_key='result_by_month' 의
payload 는 각각 공고/개찰결과 월별 추세 배열이며 각 항목은 month, count 두 키를
가집니다. snapshot_key='industry_totals' 의 payload 는 전체 기간 응답 필드인
announce_count, announce_total_base_amount, result_count, result_total_amt 를
가집니다. 모든 수치는 대상 업종(bid_queries.BID_INDUSTRY_GROUPS: 파견·경비·
위생관리·직업소개·시설관리) 업종 제한이 걸린 공고와 그 공고의 낙찰 결과만 셉니다. 공고 집계는 같은
공고번호·업무구분의 최신 차수 한 행만 세고, 최신 차수가 취소공고인 공고는
뺍니다(`announcement_scope`). window_days 는 앞의 넷이 365 이고 전체 기간
집계인 industry_totals 는 0 입니다.

금액 집계는 dashboard._announcement_amount_expr 를 그대로 재사용합니다.
다시 구현하면 이상치 상한 규칙이 갈라져 같은 화면에 다른 금액이 나옵니다.
기관명 손상값 제외는 넣지 않습니다. 현재 compare-stats 경로는 손상값을
거르지 않으며 여기서 새로 거르면 화면 순위가 바뀌는 별개 결정입니다.

나이 판정과 폴백 결정은 호출부(dashboard.get_compare_stats_data)가 합니다.
이 모듈은 재집계(upsert)와 스냅샷+나이 조회까지만 맡습니다.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from src.app.core.timeutil import kst_now, utcnow
from src.app.models.bid_restrictions import BidAnnouncementLicenseLimit
from src.app.models.bids import (
    BidAnnouncement,
    BidCompareStatsSnapshot,
    BidResult,
)

logger = logging.getLogger(__name__)

# 집계 정의 버전입니다. v2 에서 4대 업종(근로자파견사업, 경비업, 건물위생관리업,
# 직업소개사업) 업종 제한이 걸린 공고와 그 공고의 낙찰 결과만 세도록 바꿨고,
# v3 에서 공고 집계를 최신 차수 한 행으로 줄이고 최신 차수가 취소공고인 공고를
# 제외했습니다. v4 에서 경비업 묶음에 1166 신변보호업무를 더해 집계 대상이
# 달라졌습니다. v5 에서 시설관리(1260)를 더했습니다. 스냅샷 키에 버전을 넣어 옛 정의 payload 가 재사용되지 않게 합니다.
COMPARE_STATS_DEFINITION_VERSION = 5

SNAPSHOT_KEY_AGENCY_TOP10 = f"agency_announce_top10:v{COMPARE_STATS_DEFINITION_VERSION}"
SNAPSHOT_KEY_MATCHED_COUNT = f"matched_count:v{COMPARE_STATS_DEFINITION_VERSION}"
SNAPSHOT_KEY_ANNOUNCE_BY_MONTH = f"announce_by_month:v{COMPARE_STATS_DEFINITION_VERSION}"
SNAPSHOT_KEY_RESULT_BY_MONTH = f"result_by_month:v{COMPARE_STATS_DEFINITION_VERSION}"
SNAPSHOT_KEY_INDUSTRY_TOTALS = f"industry_totals:v{COMPARE_STATS_DEFINITION_VERSION}"


def industry_announcement_scope():
    """대상 업종 제한이 걸린 공고만 통과시키는 EXISTS 절입니다.

    업종 코드 정본과 판정 규칙은 bid_queries.license_match_clause 하나를
    그대로 씁니다. 여기서 다시 적으면 코드 목록이나 LIKE 패턴이 갈라집니다.
    """
    from src.app.services.bid_queries import BID_INDUSTRY_CODES, license_match_clause

    return license_match_clause(BID_INDUSTRY_CODES)


def announcement_scope(stmt):
    """비교 통계 공고 범위를 문장에 적용합니다.

    같은 공고번호·업무구분의 최신 차수 한 행만 남기고, 최신 차수가 취소공고인
    공고를 뺍니다. 최신 차수 판정과 취소공고 판정은 공고 목록·홈 집계가 쓰는
    bid_queries.similar_announcement_latest_filter, not_cancelled_clause 를
    그대로 씁니다. 스냅숏 재집계와 실시간 폴백이 이 함수 하나를 공유하므로 두
    경로의 범위 정의가 갈라지지 않습니다.

    BidAnnouncement 를 FROM 으로 하는 문장에만 적용합니다. 취소공고 제외는
    최신 차수 필터 뒤에 붙여, 취소된 이전 차수를 대신 노출하지 않습니다.
    """
    from src.app.services.bid_queries import (
        not_cancelled_clause,
        similar_announcement_latest_filter,
    )

    return similar_announcement_latest_filter(stmt).where(not_cancelled_clause())


def industry_result_scope():
    """대상 업종 제한이 걸린 공고의 낙찰 결과만 통과시키는 EXISTS 절입니다.

    낙찰 결과는 공고와 (bid_ntce_no, bid_ntce_ord) 로 잇고, 판정 규칙은
    license_match_clause 와 같게 lcns_lmt_nm, permsn_indstryty_list 의
    '/코드' 포함 여부로 봅니다.
    """
    from src.app.services.bid_queries import BID_INDUSTRY_CODES

    like_clauses = []
    for code in BID_INDUSTRY_CODES:
        pattern = f"%/{code}%"
        like_clauses.append(BidAnnouncementLicenseLimit.lcns_lmt_nm.like(pattern))
        like_clauses.append(BidAnnouncementLicenseLimit.permsn_indstryty_list.like(pattern))
    return (
        select(1)
        .where(
            BidAnnouncementLicenseLimit.bid_ntce_no == BidResult.bid_ntce_no,
            BidAnnouncementLicenseLimit.bid_ntce_ord == BidResult.bid_ntce_ord,
            or_(*like_clauses),
        )
        .exists()
    )


# 기관 payload 한 항목이 가져야 하는 키입니다. 리스트라는 것만 보고 항목을 그대로
# 인덱싱하면 키가 빠진 항목에서 KeyError 가 나 compare-stats 전체가 실패합니다.
# 작성기는 이 형태만 쓰지만, 손으로 넣은 행이나 옛 형태가 남을 수 있으므로
# 사용 판정에서 항목까지 봅니다.
AGENCY_ITEM_KEYS = ("name", "total_base_amount", "total_prce", "count")


def is_agency_payload_usable(payload: object) -> bool:
    """기관 상위 10 payload 를 그대로 쓸 수 있는 형태인지 판정합니다."""
    if not isinstance(payload, list):
        return False
    return all(
        isinstance(item, dict) and all(key in item for key in AGENCY_ITEM_KEYS) for item in payload
    )


# 매칭 payload 가 가져야 하는 키입니다. value 는 기존 응답 필드용 매칭 건수이고,
# 나머지 둘은 같은 1년 공고 창을 쓰는 매칭률의 분자·분모입니다. 새 키가 없는
# 옛 스냅샷은 매칭률 두 값을 낼 수 없으므로 실시간 폴백으로 보냅니다.
MATCHED_ITEM_KEYS = ("value", "announce_count_1y", "matched_count_1y")


def is_matched_payload_usable(payload: object) -> bool:
    """매칭 payload 를 그대로 쓸 수 있는 형태인지 판정합니다."""
    if not isinstance(payload, dict):
        return False
    return all(isinstance(payload.get(key), int) for key in MATCHED_ITEM_KEYS)


# 월별 payload 한 항목이 가져야 하는 키입니다.
# 항목이 dict 이고 month 와 count 키를 모두 가지며 올바른 타입인지 확인합니다.
MONTHLY_ITEM_KEYS = ("month", "count")


def is_monthly_payload_usable(payload: object) -> bool:
    """월별 집계 payload 를 그대로 쓸 수 있는 형태인지 판정합니다."""
    if not isinstance(payload, list):
        return False
    return all(
        isinstance(item, dict)
        and all(key in item for key in MONTHLY_ITEM_KEYS)
        and isinstance(item.get("month"), str)
        and isinstance(item.get("count"), int)
        for item in payload
    )


# 전체 기간 업종 합계 payload 가 가져야 하는 키입니다. 응답의 전체 기간 필드와
# 같은 이름을 씁니다. 옛 형태나 손으로 넣은 행에서 KeyError 가 나지 않도록
# 사용 판정에서 값 타입까지 봅니다.
INDUSTRY_TOTALS_ITEM_KEYS = (
    "announce_count",
    "announce_total_base_amount",
    "result_count",
    "result_total_amt",
)


def is_industry_totals_payload_usable(payload: object) -> bool:
    """전체 기간 업종 합계 payload 를 그대로 쓸 수 있는 형태인지 판정합니다."""
    if not isinstance(payload, dict):
        return False
    return all(isinstance(payload.get(key), int) for key in INDUSTRY_TOTALS_ITEM_KEYS)


# 스냅샷의 집계 창(일). 응답의 최근 1년 구간과 같습니다.
COMPARE_STATS_WINDOW_DAYS = 365

# 스냅샷 신선도 임계(일). 수집 크론이 매일 02:00 에 돌므로 하루 거르는 것은
# 허용하고 이틀은 허용하지 않습니다. 판정은 호출부가 합니다.
COMPARE_STATS_SNAPSHOT_MAX_AGE_DAYS = 2


def is_snapshot_fresh(
    rebuilt_at: datetime | None,
    now: datetime | None = None,
    max_age_days: int = COMPARE_STATS_SNAPSHOT_MAX_AGE_DAYS,
) -> bool:
    """스냅샷 시각이 임계 이내인지 판정합니다. 없으면 낡은 것으로 봅니다."""
    if rebuilt_at is None:
        return False
    reference = now or utcnow()
    rebuilt = rebuilt_at
    if rebuilt.tzinfo is not None:
        rebuilt = rebuilt.astimezone(UTC).replace(tzinfo=None)
    base = reference
    if base.tzinfo is not None:
        base = base.astimezone(UTC).replace(tzinfo=None)
    age_days = (base - rebuilt).total_seconds() / 86400.0
    return age_days <= max_age_days


def get_compare_stats_snapshot(db: Session, snapshot_key: str) -> BidCompareStatsSnapshot | None:
    """스냅샷 행 하나를 읽습니다. 없으면 None 을 돌려 호출부가 폴백합니다."""
    return db.get(BidCompareStatsSnapshot, snapshot_key)


def get_snapshot_with_age(
    db: Session, snapshot_key: str
) -> tuple[Any, datetime | None, float | None]:
    """스냅샷 payload 와 갱신 시각, 나이(일)를 함께 돌려줍니다.

    나이 판정과 폴백 결정은 호출부가 합니다. 스냅샷이 없으면 payload 와
    시각, 나이 모두 None 입니다.
    """
    row = db.get(BidCompareStatsSnapshot, snapshot_key)
    if row is None:
        return None, None, None
    rebuilt_at = row.rebuilt_at
    if rebuilt_at is None:
        return row.payload, None, None
    normalized = rebuilt_at
    if normalized.tzinfo is not None:
        normalized = normalized.astimezone(UTC).replace(tzinfo=None)
    age_days = (utcnow() - normalized).total_seconds() / 86400.0
    return row.payload, rebuilt_at, age_days


_SNAPSHOT_PAYLOAD_VALIDATORS = (
    (SNAPSHOT_KEY_AGENCY_TOP10, is_agency_payload_usable),
    (SNAPSHOT_KEY_MATCHED_COUNT, is_matched_payload_usable),
    (SNAPSHOT_KEY_ANNOUNCE_BY_MONTH, is_monthly_payload_usable),
    (SNAPSHOT_KEY_RESULT_BY_MONTH, is_monthly_payload_usable),
    (SNAPSHOT_KEY_INDUSTRY_TOTALS, is_industry_totals_payload_usable),
)


def missing_or_stale_snapshot_keys(db: Session) -> list[str]:
    """없거나 낡았거나 형태가 깨진 스냅숏 키 목록을 돌려줍니다.

    요청 경로가 pending 으로 답하는 조건과 같은 판정을 씁니다. 5분 주기
    worker 는 이 목록이 비어 있으면 PK 조회 5건만 하고 재집계를 건너뜁니다.
    """
    missing: list[str] = []
    for snapshot_key, validator in _SNAPSHOT_PAYLOAD_VALIDATORS:
        payload, rebuilt_at, _age = get_snapshot_with_age(db, snapshot_key)
        if not is_snapshot_fresh(rebuilt_at) or not validator(payload):
            missing.append(snapshot_key)
    return missing


def _compute_agency_top10_payload(db: Session, one_year_ago: datetime) -> list[dict[str, Any]]:
    """기관별 상위 10 payload 를 실시간 집계와 같은 식으로 계산합니다.

    손상된 기관명을 제외하지 않습니다. 같은 파일 대시보드 by_agency 의
    가독성 필터와 ranking_snapshots 의 손상 제외를 이 경로에 새로 넣으면
    화면 순위가 바뀌므로 두지 않습니다.
    """
    from src.app.services.dashboard import _announcement_amount_expr

    amount_expr = _announcement_amount_expr(db)
    stmt = announcement_scope(
        select(
            BidAnnouncement.dminstt_nm,
            func.sum(amount_expr).label("total_base_amount"),
            func.count(BidAnnouncement.id).label("cnt"),
        )
        .where(
            BidAnnouncement.bid_ntce_dt >= one_year_ago,
            BidAnnouncement.dminstt_nm.is_not(None),
            industry_announcement_scope(),
        )
        .group_by(BidAnnouncement.dminstt_nm)
        .order_by(func.sum(amount_expr).desc())
        .limit(10)
    )
    rows = db.execute(stmt).all()
    return [
        {
            "name": row.dminstt_nm,
            "total_base_amount": int(row.total_base_amount or 0),
            "total_prce": int(row.total_base_amount or 0),
            "count": row.cnt,
        }
        for row in rows
    ]


def _compute_matched_count_payload(db: Session, one_year_ago: datetime) -> dict[str, int]:
    """매칭 payload 를 실시간 집계와 같은 식으로 계산합니다.

    value 는 기존 응답 필드용 매칭 건수이고, 나머지 둘은 같은 1년 공고 창을
    쓰는 매칭률의 분자·분모입니다. 매칭률 두 값은 실시간 폴백과 정의가 갈라지지
    않도록 dashboard._query_match_rate_1y_realtime 하나만 부릅니다.
    """
    from src.app.services.dashboard import _query_match_rate_1y_realtime

    matched_stmt = announcement_scope(
        select(func.count(BidAnnouncement.id)).where(
            industry_announcement_scope(),
            select(BidResult.id)
            .where(
                BidResult.bid_ntce_no == BidAnnouncement.bid_ntce_no,
                BidResult.rl_openg_dt >= one_year_ago,
            )
            .exists(),
        )
    )
    matched_count = db.scalar(matched_stmt)
    return {"value": int(matched_count or 0), **_query_match_rate_1y_realtime(db, one_year_ago)}


def _compute_announce_by_month_payload(db: Session, one_year_ago: datetime) -> list[dict[str, Any]]:
    """공고 월별 건수 payload 를 기존 _build_monthly_counts 로 계산합니다."""
    from src.app.services.dashboard import _build_monthly_counts

    return _build_monthly_counts(
        db,
        announcement_scope(
            select(BidAnnouncement.id, BidAnnouncement.bid_ntce_dt).where(
                BidAnnouncement.bid_ntce_dt >= one_year_ago,
                industry_announcement_scope(),
            )
        ),
        BidAnnouncement.bid_ntce_dt,
    )


def _compute_result_by_month_payload(db: Session, one_year_ago: datetime) -> list[dict[str, Any]]:
    """개찰결과 월별 건수 payload 를 기존 _build_monthly_counts 로 계산합니다."""
    from src.app.services.dashboard import _build_monthly_counts

    return _build_monthly_counts(
        db,
        select(BidResult.id, BidResult.rl_openg_dt).where(
            BidResult.rl_openg_dt >= one_year_ago,
            industry_result_scope(),
        ),
        BidResult.rl_openg_dt,
    )


def _compute_industry_totals_payload(db: Session) -> dict[str, int]:
    """전체 기간 응답 필드를 대상 업종 기준으로 계산합니다.

    기존 파생 요약 테이블(bid_dataset_summaries)은 업종 무관 전체값이라 그대로
    쓰면 화면 숫자가 업종 밖 공고를 포함합니다. 요약 테이블 정의는 건드리지
    않고, 이 전용 집계를 스냅샷에 담아 요청 경로의 대형 질의를 막습니다.
    공고 건수·금액은 최신 차수 한 행만 세고 최신 차수가 취소공고인 공고를
    뺍니다. 낙찰 결과는 결과 행이 공고 차수와 1:1 이라 그대로 셉니다.
    """
    from src.app.services.dashboard import _announcement_amount_expr

    announce_stmt = announcement_scope(
        select(
            func.count(BidAnnouncement.id).label("announce_count"),
            func.sum(_announcement_amount_expr(db)).label("announce_total"),
        ).where(industry_announcement_scope())
    )
    announce_row = db.execute(announce_stmt).one()
    result_row = db.execute(
        select(
            func.count(BidResult.id).label("result_count"),
            func.sum(BidResult.sucsf_bid_amt).label("result_total"),
        ).where(industry_result_scope())
    ).one()
    return {
        "announce_count": int(announce_row.announce_count or 0),
        "announce_total_base_amount": int(announce_row.announce_total or 0),
        "result_count": int(result_row.result_count or 0),
        "result_total_amt": int(result_row.result_total or 0),
    }


def rebuild_compare_stats_snapshots(db: Session) -> dict[str, Any]:
    """스냅샷을 다시 계산해 upsert 합니다. 야간과 수집 직후 경로에서 부릅니다."""
    started = utcnow()
    one_year_ago = kst_now(started) - timedelta(days=COMPARE_STATS_WINDOW_DAYS)
    agency_payload = _compute_agency_top10_payload(db, one_year_ago)
    matched_payload = _compute_matched_count_payload(db, one_year_ago)
    announce_by_month_payload = _compute_announce_by_month_payload(db, one_year_ago)
    result_by_month_payload = _compute_result_by_month_payload(db, one_year_ago)
    industry_totals_payload = _compute_industry_totals_payload(db)
    rebuilt_at = utcnow()
    for snapshot_key, payload, window_days in (
        (SNAPSHOT_KEY_AGENCY_TOP10, agency_payload, COMPARE_STATS_WINDOW_DAYS),
        (SNAPSHOT_KEY_MATCHED_COUNT, matched_payload, COMPARE_STATS_WINDOW_DAYS),
        (SNAPSHOT_KEY_ANNOUNCE_BY_MONTH, announce_by_month_payload, COMPARE_STATS_WINDOW_DAYS),
        (SNAPSHOT_KEY_RESULT_BY_MONTH, result_by_month_payload, COMPARE_STATS_WINDOW_DAYS),
        (SNAPSHOT_KEY_INDUSTRY_TOTALS, industry_totals_payload, 0),
    ):
        row = db.get(BidCompareStatsSnapshot, snapshot_key)
        if row is None:
            row = BidCompareStatsSnapshot(
                snapshot_key=snapshot_key,
                payload=payload,
                window_days=window_days,
                rebuilt_at=rebuilt_at,
            )
            db.add(row)
        else:
            row.payload = payload
            row.window_days = window_days
            row.rebuilt_at = rebuilt_at
    db.commit()
    elapsed = (utcnow() - started).total_seconds()
    logger.info(
        "비교 통계 스냅샷 재집계 완료 (5건, %.1fs)",
        elapsed,
    )
    return {
        "status": "success",
        "snapshots": [
            SNAPSHOT_KEY_AGENCY_TOP10,
            SNAPSHOT_KEY_MATCHED_COUNT,
            SNAPSHOT_KEY_ANNOUNCE_BY_MONTH,
            SNAPSHOT_KEY_RESULT_BY_MONTH,
            SNAPSHOT_KEY_INDUSTRY_TOTALS,
        ],
        "window_days": COMPARE_STATS_WINDOW_DAYS,
        "rebuilt_at": rebuilt_at.isoformat(),
        "elapsed_seconds": elapsed,
    }


__all__ = [
    "COMPARE_STATS_DEFINITION_VERSION",
    "COMPARE_STATS_SNAPSHOT_MAX_AGE_DAYS",
    "COMPARE_STATS_WINDOW_DAYS",
    "INDUSTRY_TOTALS_ITEM_KEYS",
    "MATCHED_ITEM_KEYS",
    "MONTHLY_ITEM_KEYS",
    "SNAPSHOT_KEY_AGENCY_TOP10",
    "SNAPSHOT_KEY_ANNOUNCE_BY_MONTH",
    "SNAPSHOT_KEY_INDUSTRY_TOTALS",
    "SNAPSHOT_KEY_MATCHED_COUNT",
    "SNAPSHOT_KEY_RESULT_BY_MONTH",
    "announcement_scope",
    "get_compare_stats_snapshot",
    "get_snapshot_with_age",
    "industry_announcement_scope",
    "industry_result_scope",
    "is_agency_payload_usable",
    "is_industry_totals_payload_usable",
    "is_matched_payload_usable",
    "is_monthly_payload_usable",
    "is_snapshot_fresh",
    "missing_or_stale_snapshot_keys",
    "rebuild_compare_stats_snapshots",
]
