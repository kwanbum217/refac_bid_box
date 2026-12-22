"""
src/app/services/sajeong_rate_stats.py

`bid_prearng_prices` 에서 발주처별 사정률 분포를 `institution_sajeong_rate_stats`
로 재집계하고, (수요기관명, category) 로 최저/최상 사정률을 조회합니다.

사정률의 정의는 설계 정본과 같습니다: `plnprc / bssamt * 100` (NUMERIC(10,4)).
대체 순서는 institution -> region(시·도) -> category 이며, 표본이 최소치에
못 미치면 다음 순위로 내려갑니다. 최소 표본은 institution 30, region 50 입니다.

API 응답에는 지역 정보가 없어 발주처명에서 시·도를 유도합니다. 매핑에 실패하면
category 로 떨어집니다. 이 표는 선택된 scope 의 min_rate/max_rate 를 그대로
최저가·최상가 근거로 쓰기 위한 것이며, 평가 엔진 연결은 이 모듈 범위 밖입니다.
"""

from __future__ import annotations

import json
import logging
from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from sqlalchemy import and_, delete, inspect, select

from src.app.core.timeutil import kst_now, utcnow
from src.app.models.bids import BidAnnouncement
from src.app.models.prearng_prices import BidPrearngPrice, InstitutionSajeongRateStat
from src.app.services.demand_institutions import SIDO_ALIASES, SIDO_CODES

logger = logging.getLogger(__name__)

DEFAULT_WINDOW_DAYS = 1095
MIN_INSTITUTION_SAMPLES = 30
MIN_REGION_SAMPLES = 50
MIN_METHOD_SAMPLES = 30

SCOPE_INSTITUTION = "institution"
SCOPE_REGION = "region"
SCOPE_CATEGORY = "category"
SCOPE_METHOD = "method"
SCOPE_NONE = "none"

_RATE_QUANTUM = Decimal("0.0001")


def derive_sido(institution_name: str | None) -> str | None:
    """발주처명에서 현행 시·도 명칭을 유도합니다. 판별 불가면 None 입니다.

    옛 도명·통합시 명칭은 `SIDO_ALIASES` 로 정규화합니다. 기관명에 시·도 명칭이
    포함되면 매칭하며, 여러 개가 걸리면 가장 긴 이름을 고릅니다.
    """
    if not institution_name:
        return None
    normalized = " ".join(str(institution_name).strip().split())
    if not normalized:
        return None
    for alias, current in SIDO_ALIASES.items():
        if alias in normalized:
            return current
    matches = [name for name in SIDO_CODES if name in normalized]
    if not matches:
        return None
    return max(matches, key=len)


def _quantize_rate(value: float | Decimal | None) -> Decimal | None:
    if value is None:
        return None
    return Decimal(str(value)).quantize(_RATE_QUANTUM, rounding=ROUND_HALF_UP)


def _percentile(sorted_values: list[float], quantile: float) -> float | None:
    """선형 보간 백분위수. 빈 목록이면 None 입니다."""
    if not sorted_values:
        return None
    if len(sorted_values) == 1:
        return sorted_values[0]
    position = (len(sorted_values) - 1) * quantile
    lower = int(position)
    upper = min(lower + 1, len(sorted_values) - 1)
    fraction = position - lower
    return sorted_values[lower] * (1.0 - fraction) + sorted_values[upper] * fraction


def _stat_row(
    *,
    scope: str,
    institution_name: str,
    category: str,
    values: list[float],
    window_days: int,
    rebuilt_at: Any,
) -> dict[str, Any]:
    ordered = sorted(values)
    return {
        "scope": scope,
        "institution_name": institution_name or "",
        "category": category or "",
        "window_days": window_days,
        "sample_count": len(ordered),
        "min_rate": _quantize_rate(ordered[0]),
        "max_rate": _quantize_rate(ordered[-1]),
        "p10_rate": _quantize_rate(_percentile(ordered, 0.10)),
        "p50_rate": _quantize_rate(_percentile(ordered, 0.50)),
        "p90_rate": _quantize_rate(_percentile(ordered, 0.90)),
        "rebuilt_at": rebuilt_at,
    }


def _raw_method_code(raw_data: Any) -> str | None:
    """공고 raw_data 에서 낙찰방법 코드를 꺼냅니다."""
    if isinstance(raw_data, str):
        try:
            raw_data = json.loads(raw_data)
        except (TypeError, ValueError):
            return None
    if isinstance(raw_data, list) and raw_data:
        raw_data = raw_data[0]
    if not isinstance(raw_data, dict):
        return None
    code = raw_data.get("sucsfbidMthdCd") or raw_data.get("sucsfbid_mthd_cd")
    code_text = str(code or "").strip()
    return code_text or None


def _has_announcements_table(session: Any) -> bool:
    try:
        return bool(inspect(session.get_bind()).has_table(BidAnnouncement.__tablename__))
    except Exception:
        return False


def rebuild_institution_sajeong_rate_stats(
    session: Any,
    *,
    window_days: int = DEFAULT_WINDOW_DAYS,
    min_institution_samples: int = MIN_INSTITUTION_SAMPLES,
    min_region_samples: int = MIN_REGION_SAMPLES,
    min_method_samples: int = MIN_METHOD_SAMPLES,
) -> dict[str, Any]:
    """`institution_sajeong_rate_stats` 를 통째로 다시 만듭니다.

    institution -> region(시·도) -> category 와 낙찰방법별 전체 분포(method) 를
    한 번의 재집계로 만듭니다. 표본이 최소치 미만인 기관/지역/낙찰방법은 행을
    만들지 않아 위험 비율 계산이 표본 부족으로 표시를 생략합니다. category scope
    는 최소 표본 없이 만듭니다.
    """
    upper_bound = kst_now(utcnow())
    cutoff = upper_bound - timedelta(days=window_days)
    stmt = (
        select(
            BidPrearngPrice.dminstt_nm,
            BidPrearngPrice.category,
            BidPrearngPrice.sajeong_rate,
        )
        .where(
            BidPrearngPrice.sajeong_rate.is_not(None),
            BidPrearngPrice.bssamt > 0,
            BidPrearngPrice.rl_openg_dt.is_not(None),
            BidPrearngPrice.rl_openg_dt >= cutoff,
            BidPrearngPrice.rl_openg_dt <= upper_bound,
        )
        .order_by(
            BidPrearngPrice.dminstt_nm,
            BidPrearngPrice.category,
            BidPrearngPrice.sajeong_rate,
        )
    )

    institution_groups: dict[tuple[str, str], list[float]] = {}
    region_groups: dict[tuple[str, str], list[float]] = {}
    category_groups: dict[str, list[float]] = {}

    for name, category, rate in session.execute(stmt).yield_per(10_000):
        if rate is None:
            continue
        value = float(rate)
        category_key = str(category or "")
        if name:
            institution_groups.setdefault((str(name), category_key), []).append(value)
            sido = derive_sido(str(name))
            if sido:
                region_groups.setdefault((sido, category_key), []).append(value)
        category_groups.setdefault(category_key, []).append(value)

    method_groups: dict[tuple[str, str], list[float]] = {}
    if _has_announcements_table(session):
        method_stmt = (
            select(
                BidPrearngPrice.sajeong_rate,
                BidPrearngPrice.category,
                BidAnnouncement.raw_data,
            )
            .join(
                BidAnnouncement,
                and_(
                    BidAnnouncement.bid_ntce_no == BidPrearngPrice.bid_ntce_no,
                    BidAnnouncement.bid_ntce_ord == BidPrearngPrice.bid_ntce_ord,
                    BidAnnouncement.category == BidPrearngPrice.category,
                ),
            )
            .where(
                BidPrearngPrice.sajeong_rate.is_not(None),
                BidPrearngPrice.bssamt > 0,
                BidPrearngPrice.rl_openg_dt.is_not(None),
                BidPrearngPrice.rl_openg_dt >= cutoff,
                BidPrearngPrice.rl_openg_dt <= upper_bound,
            )
        )
        for rate, category, raw_data in session.execute(method_stmt).yield_per(10_000):
            if rate is None:
                continue
            method_code = _raw_method_code(raw_data)
            if not method_code:
                continue
            category_key = str(category or "")
            method_groups.setdefault((method_code, category_key), []).append(float(rate))

    rebuilt_at = utcnow()
    rows: list[dict[str, Any]] = []
    for (name, category_key), values in institution_groups.items():
        if len(values) >= min_institution_samples:
            rows.append(
                _stat_row(
                    scope=SCOPE_INSTITUTION,
                    institution_name=name,
                    category=category_key,
                    values=values,
                    window_days=window_days,
                    rebuilt_at=rebuilt_at,
                )
            )
    for (sido, category_key), values in region_groups.items():
        if len(values) >= min_region_samples:
            rows.append(
                _stat_row(
                    scope=SCOPE_REGION,
                    institution_name=sido,
                    category=category_key,
                    values=values,
                    window_days=window_days,
                    rebuilt_at=rebuilt_at,
                )
            )
    for category_key, values in category_groups.items():
        if values:
            rows.append(
                _stat_row(
                    scope=SCOPE_CATEGORY,
                    institution_name="",
                    category=category_key,
                    values=values,
                    window_days=window_days,
                    rebuilt_at=rebuilt_at,
                )
            )
    for (method_code, category_key), values in method_groups.items():
        if len(values) >= min_method_samples:
            rows.append(
                _stat_row(
                    scope=SCOPE_METHOD,
                    institution_name=method_code,
                    category=category_key,
                    values=values,
                    window_days=window_days,
                    rebuilt_at=rebuilt_at,
                )
            )

    institution_rows = sum(1 for row in rows if row["scope"] == SCOPE_INSTITUTION)
    region_rows = sum(1 for row in rows if row["scope"] == SCOPE_REGION)
    category_rows = sum(1 for row in rows if row["scope"] == SCOPE_CATEGORY)
    method_rows = sum(1 for row in rows if row["scope"] == SCOPE_METHOD)

    session.execute(delete(InstitutionSajeongRateStat))
    if rows:
        session.bulk_insert_mappings(InstitutionSajeongRateStat, rows)
    session.commit()

    logger.info(
        "기관별 사정률 통계 재집계 완료: 전체 %d행 (기관 %d, 지역 %d, 업종 %d, 낙찰방법 %d), 창 %d일, 기준 %s",
        len(rows),
        institution_rows,
        region_rows,
        category_rows,
        method_rows,
        window_days,
        rebuilt_at.isoformat(),
    )

    return {
        "rows": len(rows),
        "institution_rows": institution_rows,
        "region_rows": region_rows,
        "category_rows": category_rows,
        "method_rows": method_rows,
        "window_days": window_days,
        "rebuilt_at": rebuilt_at.isoformat(),
    }


def lookup_sajeong_rate_range(
    institution_name: str | None,
    category: str | None,
    *,
    session: Any = None,
    window_days: int = DEFAULT_WINDOW_DAYS,
) -> dict[str, Any]:
    """(수요기관명, category) 의 사정률 분포를 대체 순서로 조회합니다.

    institution -> region(시·도) -> category 순으로 찾고, 없으면 scope='none' 을
    돌려줍니다. 최저가·최상가는 선택된 scope 의 min_rate/max_rate 이고, p10_rate·
    p50_rate·p90_rate 는 예상 사정률 중심과 시나리오의 근거가 됩니다.
    """
    result: dict[str, Any] = {
        "scope": SCOPE_NONE,
        "institution_name": "",
        "min_rate": None,
        "max_rate": None,
        "p10_rate": None,
        "p50_rate": None,
        "p90_rate": None,
        "sample_count": 0,
        "window_days": window_days,
    }
    if session is None:
        return result

    category_key = str(category or "")
    name = " ".join(str(institution_name or "").split())
    sido = derive_sido(name)

    candidates: list[tuple[str, str]] = []
    if name:
        candidates.append((SCOPE_INSTITUTION, name))
    if sido:
        candidates.append((SCOPE_REGION, sido))
    candidates.append((SCOPE_CATEGORY, ""))

    for scope, scope_name in candidates:
        row = session.execute(
            select(
                InstitutionSajeongRateStat.min_rate,
                InstitutionSajeongRateStat.max_rate,
                InstitutionSajeongRateStat.p10_rate,
                InstitutionSajeongRateStat.p50_rate,
                InstitutionSajeongRateStat.p90_rate,
                InstitutionSajeongRateStat.sample_count,
            ).where(
                InstitutionSajeongRateStat.scope == scope,
                InstitutionSajeongRateStat.institution_name == scope_name,
                InstitutionSajeongRateStat.category == category_key,
                InstitutionSajeongRateStat.window_days == window_days,
            )
        ).one_or_none()
        if row is None or not row.sample_count:
            continue
        return {
            "scope": scope,
            "institution_name": scope_name,
            "min_rate": row.min_rate,
            "max_rate": row.max_rate,
            "p10_rate": row.p10_rate,
            "p50_rate": row.p50_rate,
            "p90_rate": row.p90_rate,
            "sample_count": int(row.sample_count),
            "window_days": window_days,
        }
    return result


def lookup_floor_miss_distribution(
    *,
    session: Any,
    institution_name: str | None,
    category: str | None,
    method_code: str | None,
    min_samples: int = MIN_INSTITUTION_SAMPLES,
    window_days: int = DEFAULT_WINDOW_DAYS,
) -> dict[str, Any]:
    """낙찰하한 미달 위험 계산용 사정률 분포를 조회합니다.

    기관별 표본이 충분하면 기관 분포를 쓰고, 없거나 부족하면 같은 표의
    낙찰방법별 전체 분포(method)로 물러납니다. 둘 다 부족하면 scope='none' 을
    돌려주어 호출자가 위험 비율을 만들지 않게 합니다. 표본 수와 집계 기간
    (rebuilt_at, window_days)을 함께 돌려줍니다.
    """
    result: dict[str, Any] = {
        "scope": SCOPE_NONE,
        "institution_name": "",
        "method_code": str(method_code or ""),
        "category": str(category or ""),
        "min_rate": None,
        "max_rate": None,
        "p10_rate": None,
        "p50_rate": None,
        "p90_rate": None,
        "sample_count": 0,
        "window_days": window_days,
        "rebuilt_at": None,
    }
    if session is None:
        return result

    category_key = str(category or "")
    name = " ".join(str(institution_name or "").split())
    method_key = str(method_code or "").strip()
    candidates: list[tuple[str, str]] = []
    if name:
        candidates.append((SCOPE_INSTITUTION, name))
    if method_key:
        candidates.append((SCOPE_METHOD, method_key))

    for scope, scope_name in candidates:
        row = session.execute(
            select(
                InstitutionSajeongRateStat.min_rate,
                InstitutionSajeongRateStat.max_rate,
                InstitutionSajeongRateStat.p10_rate,
                InstitutionSajeongRateStat.p50_rate,
                InstitutionSajeongRateStat.p90_rate,
                InstitutionSajeongRateStat.sample_count,
                InstitutionSajeongRateStat.rebuilt_at,
            ).where(
                InstitutionSajeongRateStat.scope == scope,
                InstitutionSajeongRateStat.institution_name == scope_name,
                InstitutionSajeongRateStat.category == category_key,
                InstitutionSajeongRateStat.window_days == window_days,
            )
        ).one_or_none()
        if row is None or not row.sample_count or int(row.sample_count) < min_samples:
            continue
        return {
            "scope": scope,
            "institution_name": scope_name,
            "method_code": method_key,
            "category": category_key,
            "min_rate": row.min_rate,
            "max_rate": row.max_rate,
            "p10_rate": row.p10_rate,
            "p50_rate": row.p50_rate,
            "p90_rate": row.p90_rate,
            "sample_count": int(row.sample_count),
            "window_days": window_days,
            "rebuilt_at": row.rebuilt_at.isoformat() if row.rebuilt_at else None,
        }
    return result
