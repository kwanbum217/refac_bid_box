"""
src/app/services/copilot/market.py

AI 입찰 코파일럿 03 카드(발주처 성향)의 사실 집계 모듈.

설계 정본: docs/design/ai_bid_copilot_stages_design_20261130.md 4.2, 5.3.
카드 조립·API·화면은 이 모듈의 범위가 아니며, 여기서는 지표 값과 evidence 만
만든다. LLM 을 쓰지 않고 기존 통계·원장 테이블을 읽기만 한다.

지표:
  - 대표값: `lookup_win_interval_quantiles` 재사용(낙찰 구간 중앙값 p50)
  - 빈출 구간: 같은 분포의 p25~p75
  - 분포 막대: p05~p95 분위를 같은 폭 구간으로 재구성(표본 10건 미만 숨김)
  - 사정률 보조 줄: `institution_sajeong_rate_stats`, 발주처 -> 시·도 -> 업종
  - 경쟁: `bid_openg_results.prtcpt_cnum` 최근 3년 평균(표본 5건 미만 숨김)
  - 최근 낙찰사: `bid_results` 최근 3년 낙찰 건수 상위 5곳과 평균 투찰률

evidence 의 source 는 4.2 등록 키(`win_interval`, `sajeong_stats`, `openg`,
`bid_results`)만 쓴다.
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from itertools import pairwise
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from src.app.core.cache import RedisConnection
from src.app.models.bids import BidResult
from src.app.models.openg_results import BidOpengResult
from src.app.models.prearng_prices import InstitutionSajeongRateStat, WinIntervalStat
from src.app.services.sajeong_rate_stats import (
    DEFAULT_WINDOW_DAYS as SAJEONG_WINDOW_DAYS,
)
from src.app.services.sajeong_rate_stats import (
    SCOPE_CATEGORY,
    SCOPE_INSTITUTION,
    SCOPE_NONE,
    SCOPE_REGION,
    derive_sido,
    lookup_sajeong_rate_range,
)
from src.app.services.win_interval_stats import (
    CATEGORY,
    WIN_INTERVAL_QUANTILE_COLUMNS,
    lookup_win_interval_quantiles,
)
from src.app.services.win_interval_stats import (
    DEFAULT_WINDOW_DAYS as WIN_INTERVAL_WINDOW_DAYS,
)

logger = logging.getLogger(__name__)

HEADLINE_LABEL = "낙찰 구간(기초금액 대비)"
WINNER_RATE_NOTE = "낙찰자 기준"

RECENT_WINDOW_DAYS = 1095
MIN_BARS_SAMPLES = 10
MIN_COMPETITION_SAMPLES = 5
TOP_WINNER_LIMIT = 5
MAX_BULK_NOTICES = 50
BAR_COUNT = 5

SOURCE_WIN_INTERVAL = "win_interval"
SOURCE_SAJEONG_STATS = "sajeong_stats"
SOURCE_OPENG = "openg"
SOURCE_BID_RESULTS = "bid_results"
ALLOWED_SOURCES = frozenset(
    {SOURCE_WIN_INTERVAL, SOURCE_SAJEONG_STATS, SOURCE_OPENG, SOURCE_BID_RESULTS}
)

SCOPE_LABELS = {
    SCOPE_INSTITUTION: "발주처",
    SCOPE_REGION: "시·도",
    SCOPE_CATEGORY: "업종",
    SCOPE_NONE: "없음",
}

# 발주처 단위 집계 두 질의는 공고가 아니라 (발주처명, category, cutoff 날짜)에만
# 의존하므로 같은 발주처의 다른 공고가 결과를 공유할 수 있습니다. 설계 4.3 의
# 공고 측 사실 6시간 캐시를 이 두 질의에 적용합니다.
MARKET_CACHE_PREFIX = "copilot:market:v1"
MARKET_CACHE_TTL_SECONDS = 6 * 60 * 60

SEOUL_TZ = ZoneInfo("Asia/Seoul")

_market_conn = RedisConnection(label="copilot_market_facts")


def get_market_redis() -> RedisConnection:
    """03 카드 발주처 단위 집계 캐시에 쓰는 Redis 연결을 돌려줍니다."""
    return _market_conn


_LWLT_QUANTUM = Decimal("0.001")
_PERCENT_QUANTUM = Decimal("0.01")
# QUANTILE_PERCENTILES 는 p05~p95 19개입니다. p25 는 5번째, p50 은 10번째,
# p75 는 15번째 값입니다.
_P25_INDEX = 4
_P50_INDEX = 9
_P75_INDEX = 14


@dataclass(frozen=True)
class Evidence:
    """4.2 카드 스키마의 evidence 한 건."""

    source: str
    ref: str
    value: str

    def as_dict(self) -> dict[str, str]:
        return {"source": self.source, "ref": self.ref, "value": self.value}


@dataclass(frozen=True)
class MarketItem:
    """4.2 카드 스키마의 items 한 건."""

    key: str
    status: str
    text: str
    evidence: tuple[Evidence, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "status": self.status,
            "text": self.text,
            "evidence": [item.as_dict() for item in self.evidence],
        }


@dataclass(frozen=True)
class DistributionBar:
    """분위를 같은 폭 구간으로 재구성한 분포 막대 한 칸."""

    low: Decimal
    high: Decimal
    ratio: float


@dataclass(frozen=True)
class WinnerStat:
    """최근 낙찰사 한 곳과 낙찰 건수."""

    bidwinnr_nm: str
    count: int


@dataclass(frozen=True)
class _MarketAggregates:
    """발주처 단위 집계 두 질의의 결과 묶음. 캐시 값과 같은 모양입니다."""

    winners: tuple[WinnerStat, ...]
    winner_sample_count: int
    winner_average_rate: Decimal | None
    competition_sample_count: int
    competition_average: Decimal | None


@dataclass(frozen=True)
class MarketFacts:
    """단일 공고용 03 카드 사실 묶음."""

    institution_name: str
    category: str
    lwlt_rate: Decimal
    scope: str
    scope_label: str
    window_days: int
    sample_count: int
    representative: Decimal | None
    frequent_low: Decimal | None
    frequent_high: Decimal | None
    bars: tuple[DistributionBar, ...] | None
    quantile_reconstructed: bool
    sajeong_scope: str
    sajeong_rate: Decimal | None
    sajeong_sample_count: int
    competition_average: Decimal | None
    competition_sample_count: int
    competition_text: str | None
    winners: tuple[WinnerStat, ...]
    winner_average_rate: Decimal | None
    winner_note: str | None
    headline: str | None
    items: tuple[MarketItem, ...]

    @property
    def evidence(self) -> tuple[Evidence, ...]:
        return tuple(item for entry in self.items for item in entry.evidence)


@dataclass(frozen=True)
class _NoticeQuery:
    key: str
    name: str
    category: str
    rate: Decimal
    sido: str | None


def _normalize_name(value: str | None) -> str:
    return " ".join(str(value or "").split())


def _normalize_lwlt_rate(value: Decimal | float | str) -> Decimal:
    return Decimal(str(value)).quantize(_LWLT_QUANTUM, rounding=ROUND_HALF_UP)


def _to_decimal(value: Any) -> Decimal | None:
    if value is None:
        return None
    return Decimal(str(value))


def _format_percent(value: Decimal | None) -> str:
    if value is None:
        return "-"
    return f"{value.quantize(_PERCENT_QUANTUM, rounding=ROUND_HALF_UP)}"


def _scope_label(scope: str) -> str:
    return SCOPE_LABELS.get(scope, SCOPE_LABELS[SCOPE_NONE])


def _candidates(name: str, category: str) -> list[tuple[str, str]]:
    candidates: list[tuple[str, str]] = []
    if name:
        candidates.append((SCOPE_INSTITUTION, name))
    sido = derive_sido(name)
    if sido:
        candidates.append((SCOPE_REGION, sido))
    candidates.append((SCOPE_CATEGORY, ""))
    return candidates


def _headline(
    representative: Decimal, sample_count: int, scope_label: str, window_days: int
) -> str:
    return (
        f"{HEADLINE_LABEL} {_format_percent(representative)}%"
        f" (표본 {sample_count}건, {scope_label} 기준, 최근 {window_days}일)"
    )


def _reconstruct_bars(quantiles: Sequence[Decimal]) -> tuple[DistributionBar, ...] | None:
    """p05~p95 분위를 같은 폭 구간 막대로 재구성합니다.

    분위 사이 18개 구간의 중점이 어느 막대에 속하는지 세어 비율을 냅니다.
    원자료 히스토그램이 아니므로 호출부가 `quantile_reconstructed` 로 고지합니다.
    """
    if len(quantiles) < 2:
        return None
    low = quantiles[0]
    high = quantiles[-1]
    if high <= low:
        return None
    width = (high - low) / BAR_COUNT
    weights = [0.0] * BAR_COUNT
    for left, right in pairwise(quantiles):
        midpoint = (left + right) / 2
        index = int((midpoint - low) / width)
        index = min(max(index, 0), BAR_COUNT - 1)
        weights[index] += 1.0
    total = sum(weights)
    if total <= 0:
        return None
    bars = tuple(
        DistributionBar(
            low=(low + width * position).quantize(_PERCENT_QUANTUM, rounding=ROUND_HALF_UP),
            high=(low + width * (position + 1)).quantize(_PERCENT_QUANTUM, rounding=ROUND_HALF_UP),
            ratio=round(weights[position] / total, 4),
        )
        for position in range(BAR_COUNT)
    )
    return bars


def _competition_stats(
    session: Session, name: str, category: str, cutoff: datetime
) -> tuple[int, Decimal | None]:
    if not name:
        return 0, None
    row = session.execute(
        select(
            func.count(BidOpengResult.id),
            func.avg(BidOpengResult.prtcpt_cnum),
        ).where(
            BidOpengResult.dminstt_nm == name,
            BidOpengResult.category == category,
            BidOpengResult.openg_dt >= cutoff,
            BidOpengResult.prtcpt_cnum.is_not(None),
            BidOpengResult.prtcpt_cnum > 0,
        )
    ).one()
    return int(row[0] or 0), _to_decimal(row[1])


def _recent_winners(
    session: Session, name: str, category: str, cutoff: datetime
) -> tuple[tuple[WinnerStat, ...], int, Decimal | None]:
    if not name:
        return (), 0, None
    rows = session.execute(
        select(BidResult.bidwinnr_nm, func.count().label("win_count"))
        .where(
            BidResult.dminstt_nm == name,
            BidResult.category == category,
            BidResult.rl_openg_dt >= cutoff,
            BidResult.bidwinnr_nm.is_not(None),
            BidResult.bidwinnr_nm != "",
        )
        .group_by(BidResult.bidwinnr_nm)
        .order_by(func.count().desc(), BidResult.bidwinnr_nm.asc())
        .limit(TOP_WINNER_LIMIT)
    ).all()
    totals = session.execute(
        select(func.count(BidResult.id), func.avg(BidResult.sucsf_bid_rate)).where(
            BidResult.dminstt_nm == name,
            BidResult.category == category,
            BidResult.rl_openg_dt >= cutoff,
        )
    ).one()
    winners = tuple(WinnerStat(bidwinnr_nm=str(row[0]), count=int(row[1])) for row in rows)
    return winners, int(totals[0] or 0), _to_decimal(totals[1])


def market_cache_key(name: str, category: str, now: datetime) -> str:
    """발주처명 원문 대신 해시를 쓰는 캐시 키. 날짜가 바뀌면 새 키입니다."""
    day = (now if now.tzinfo is None else now.astimezone(SEOUL_TZ)).strftime("%Y%m%d")
    digest = hashlib.sha256(name.encode("utf-8")).hexdigest()[:16]
    return f"{MARKET_CACHE_PREFIX}:{category}:{day}:{digest}"


def _market_cache_client(redis: Any) -> Any:
    """RedisConnection 또는 Redis 클라이언트에서 클라이언트를 꺼냅니다."""
    if redis is None:
        return _market_conn.client()
    getter = getattr(redis, "client", None)
    if callable(getter):
        return getter()
    return redis


def _aggregates_payload(aggregates: _MarketAggregates) -> str:
    return json.dumps(
        {
            "winners": [
                {"bidwinnr_nm": winner.bidwinnr_nm, "count": winner.count}
                for winner in aggregates.winners
            ],
            "winner_sample_count": aggregates.winner_sample_count,
            "winner_average_rate": _decimal_text(aggregates.winner_average_rate),
            "competition_sample_count": aggregates.competition_sample_count,
            "competition_average": _decimal_text(aggregates.competition_average),
        },
        ensure_ascii=False,
        separators=(",", ":"),
    )


def _decimal_text(value: Decimal | None) -> str | None:
    return None if value is None else str(value)


def _parse_aggregates(raw: Any) -> _MarketAggregates:
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8")
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("캐시 값이 객체가 아닙니다.")
    winners = tuple(
        WinnerStat(bidwinnr_nm=str(item["bidwinnr_nm"]), count=int(item["count"]))
        for item in data["winners"]
    )
    return _MarketAggregates(
        winners=winners,
        winner_sample_count=int(data["winner_sample_count"]),
        winner_average_rate=_to_decimal(data["winner_average_rate"]),
        competition_sample_count=int(data["competition_sample_count"]),
        competition_average=_to_decimal(data["competition_average"]),
    )


def _invalidate_market_redis(redis: Any, exc: Exception) -> None:
    if isinstance(redis, RedisConnection):
        redis.invalidate(exc)


def _market_aggregates(
    session: Session,
    name: str,
    category: str,
    cutoff: datetime,
    *,
    now: datetime,
    redis: Any = None,
) -> _MarketAggregates:
    """최근 낙찰사·경쟁 집계를 6시간 Redis 캐시로 덮습니다.

    Redis 가 없거나 오류면 캐시 없이 기존처럼 DB 를 읽습니다. 캐시 값이
    손상되어도 요청을 실패시키지 않고 DB 결과로 대체합니다.
    """
    if not name:
        return _MarketAggregates((), 0, None, 0, None)

    key = market_cache_key(name, category, now)
    client: Any = None
    try:
        client = _market_cache_client(redis)
    except Exception as exc:
        logger.warning("코파일럿 03 카드 집계 캐시 연결 실패, DB 로 진행합니다: %s", exc)

    if client is not None:
        try:
            raw = client.get(key)
        except Exception as exc:
            _invalidate_market_redis(redis, exc)
            logger.warning("코파일럿 03 카드 집계 캐시 조회 실패, DB 로 진행합니다: %s", exc)
            raw = None
        if raw is not None:
            try:
                return _parse_aggregates(raw)
            except Exception as exc:
                logger.warning("코파일럿 03 카드 집계 캐시 값이 손상되어 무시합니다: %s", exc)

    competition_sample_count, competition_average = _competition_stats(
        session, name, category, cutoff
    )
    winners, winner_sample_count, winner_average_rate = _recent_winners(
        session, name, category, cutoff
    )
    aggregates = _MarketAggregates(
        winners=winners,
        winner_sample_count=winner_sample_count,
        winner_average_rate=winner_average_rate,
        competition_sample_count=competition_sample_count,
        competition_average=competition_average,
    )
    if client is not None:
        try:
            client.set(key, _aggregates_payload(aggregates), ex=MARKET_CACHE_TTL_SECONDS)
        except Exception as exc:
            _invalidate_market_redis(redis, exc)
            logger.warning("코파일럿 03 카드 집계 캐시 저장 실패, 무시합니다: %s", exc)
    return aggregates


def market_facts(
    session: Session,
    *,
    institution_name: str | None,
    category: str = CATEGORY,
    lwlt_rate: Decimal | float | str,
    now: datetime,
    redis: Any = None,
) -> MarketFacts:
    """단일 공고의 발주처 성향 사실을 모읍니다.

    대표 지표는 `lookup_win_interval_quantiles` 가 이미 발주처 -> 시·도 -> 업종
    순 대체를 수행하므로 그 결과(scope)를 그대로 쓰고, 기준을 결과에 담습니다.
    최근 낙찰사·경쟁 집계는 `redis`(없으면 모듈 연결)의 6시간 캐시를 거칩니다.
    """
    name = _normalize_name(institution_name)
    category_key = str(category or CATEGORY)
    rate = _normalize_lwlt_rate(lwlt_rate)
    cutoff = now - timedelta(days=RECENT_WINDOW_DAYS)

    interval = lookup_win_interval_quantiles(session, name or None, rate, category_key)
    quantiles: tuple[Decimal, ...] = ()
    if interval is None:
        scope = SCOPE_NONE
        window_days = WIN_INTERVAL_WINDOW_DAYS
        sample_count = 0
        representative = None
        frequent_low = None
        frequent_high = None
        bars = None
        headline = None
        win_item = MarketItem(
            key=SOURCE_WIN_INTERVAL,
            status="unknown",
            text="낙찰 구간 통계 없음",
        )
    else:
        scope = str(interval["scope"])
        window_days = int(interval["window_days"])
        sample_count = int(interval["sample_count"])
        quantiles = tuple(interval["quantiles"])
        representative = quantiles[_P50_INDEX]
        frequent_low = quantiles[_P25_INDEX]
        frequent_high = quantiles[_P75_INDEX]
        bars = _reconstruct_bars(quantiles) if sample_count >= MIN_BARS_SAMPLES else None
        headline = _headline(representative, sample_count, _scope_label(scope), window_days)
        win_item = MarketItem(
            key=SOURCE_WIN_INTERVAL,
            status="ok",
            text=headline,
            evidence=(
                Evidence(
                    source=SOURCE_WIN_INTERVAL,
                    ref=(
                        f"scope={scope}, institution_name={interval['institution_name'] or ''}, "
                        f"category={category_key}, lwlt_rate={rate}, window_days={window_days}"
                    ),
                    value=(
                        f"sample={sample_count}, p50={_format_percent(representative)}%, "
                        f"p25={_format_percent(frequent_low)}%, "
                        f"p75={_format_percent(frequent_high)}%"
                    ),
                ),
            ),
        )

    sajeong = lookup_sajeong_rate_range(name or None, category_key, session=session)
    sajeong_scope = str(sajeong["scope"])
    sajeong_rate = sajeong["p50_rate"]
    sajeong_sample_count = int(sajeong["sample_count"] or 0)
    if sajeong_scope == SCOPE_NONE or sajeong_rate is None:
        sajeong_item = MarketItem(
            key="sajeong",
            status="unknown",
            text="사정률 통계 없음",
        )
    else:
        sajeong_item = MarketItem(
            key="sajeong",
            status="ok",
            text=(
                f"사정률 중앙값 {_format_percent(sajeong_rate)}%"
                f" (표본 {sajeong_sample_count}건, {_scope_label(sajeong_scope)} 기준)"
            ),
            evidence=(
                Evidence(
                    source=SOURCE_SAJEONG_STATS,
                    ref=(
                        f"scope={sajeong_scope}, "
                        f"institution_name={sajeong['institution_name'] or ''}, "
                        f"category={category_key}, window_days={sajeong['window_days']}"
                    ),
                    value=(f"sample={sajeong_sample_count}, p50={_format_percent(sajeong_rate)}%"),
                ),
            ),
        )

    aggregates = _market_aggregates(session, name, category_key, cutoff, now=now, redis=redis)
    competition_sample_count = aggregates.competition_sample_count
    competition_average = aggregates.competition_average
    if competition_average is None or competition_sample_count < MIN_COMPETITION_SAMPLES:
        competition_average = None
        competition_text = None
        competition_item = MarketItem(
            key="competition",
            status="unknown",
            text="경쟁 통계 없음(표본 부족)",
        )
    else:
        competition_text = f"평균 참가 {competition_average:.1f}개사"
        competition_item = MarketItem(
            key="competition",
            status="ok",
            text=f"{competition_text} (표본 {competition_sample_count}건, 최근 3년)",
            evidence=(
                Evidence(
                    source=SOURCE_OPENG,
                    ref=(
                        f"bid_openg_results dminstt_nm={name}, category={category_key}, "
                        f"days={RECENT_WINDOW_DAYS}"
                    ),
                    value=(
                        f"sample={competition_sample_count}, "
                        f"avg_participants={competition_average:.1f}"
                    ),
                ),
            ),
        )

    winners = aggregates.winners
    winner_sample_count = aggregates.winner_sample_count
    winner_average_rate = aggregates.winner_average_rate
    if winners:
        winner_note: str | None = WINNER_RATE_NOTE if winner_average_rate is not None else None
        winner_text = "최근 낙찰사 상위 {}곳: {}".format(
            len(winners), ", ".join(f"{winner.bidwinnr_nm}({winner.count}건)" for winner in winners)
        )
        if winner_average_rate is not None:
            winner_text += (
                f" · 평균 투찰률 {_format_percent(winner_average_rate)}% ({WINNER_RATE_NOTE})"
            )
        winner_item = MarketItem(
            key="recent_winners",
            status="ok",
            text=winner_text,
            evidence=(
                Evidence(
                    source=SOURCE_BID_RESULTS,
                    ref=(
                        f"bid_results dminstt_nm={name}, category={category_key}, "
                        f"days={RECENT_WINDOW_DAYS}"
                    ),
                    value=(
                        f"sample={winner_sample_count}, winners={len(winners)}, "
                        f"avg_rate={_format_percent(winner_average_rate)}%"
                    ),
                ),
            ),
        )
    else:
        winner_note = None
        winner_item = MarketItem(
            key="recent_winners",
            status="unknown",
            text="낙찰 이력 없음",
        )

    items = (win_item, sajeong_item, competition_item, winner_item)

    return MarketFacts(
        institution_name=name,
        category=category_key,
        lwlt_rate=rate,
        scope=scope,
        scope_label=_scope_label(scope),
        window_days=window_days,
        sample_count=sample_count,
        representative=representative,
        frequent_low=frequent_low,
        frequent_high=frequent_high,
        bars=bars,
        quantile_reconstructed=True,
        sajeong_scope=sajeong_scope,
        sajeong_rate=_to_decimal(sajeong_rate),
        sajeong_sample_count=sajeong_sample_count,
        competition_average=competition_average,
        competition_sample_count=competition_sample_count,
        competition_text=competition_text,
        winners=winners,
        winner_average_rate=winner_average_rate,
        winner_note=winner_note,
        headline=headline,
        items=items,
    )


def _bulk_interval_index(
    session: Session,
    names: set[str],
    sidos: set[str],
    categories: set[str],
    rates: set[Decimal],
) -> dict[tuple[str, str, str, Decimal], dict[str, Any]]:
    """win_interval_stats 를 후보 키 IN 한 번으로 읽어 대체 순서를 파이썬에서 적용합니다."""
    quantile_columns = [
        getattr(WinIntervalStat, column) for column in WIN_INTERVAL_QUANTILE_COLUMNS
    ]
    statement = select(
        WinIntervalStat.scope,
        WinIntervalStat.institution_name,
        WinIntervalStat.category,
        WinIntervalStat.lwlt_rate,
        WinIntervalStat.window_days,
        WinIntervalStat.sample_count,
        *quantile_columns,
    ).where(
        WinIntervalStat.window_days == WIN_INTERVAL_WINDOW_DAYS,
        WinIntervalStat.category.in_(categories),
        WinIntervalStat.lwlt_rate.in_(rates),
        or_(
            and_(
                WinIntervalStat.scope == SCOPE_INSTITUTION,
                WinIntervalStat.institution_name.in_(names),
            ),
            and_(
                WinIntervalStat.scope == SCOPE_REGION,
                WinIntervalStat.institution_name.in_(sidos),
            ),
            and_(
                WinIntervalStat.scope == SCOPE_CATEGORY,
                WinIntervalStat.institution_name == "",
            ),
        ),
    )
    index: dict[tuple[str, str, str, Decimal], dict[str, Any]] = {}
    for row in session.execute(statement):
        scope = str(row[0])
        institution = str(row[1])
        category = str(row[2])
        row_rate = _normalize_lwlt_rate(row[3])
        window_days = int(row[4])
        sample_count = int(row[5])
        quantiles: list[Decimal] = []
        for value in row[6:]:
            converted = _to_decimal(value)
            if converted is None:
                quantiles = []
                break
            quantiles.append(converted)
        if len(quantiles) != len(WIN_INTERVAL_QUANTILE_COLUMNS):
            continue
        index[(scope, institution, category, row_rate)] = {
            "window_days": window_days,
            "sample_count": sample_count,
            "quantiles": tuple(quantiles),
        }
    return index


def _bulk_sajeong_index(
    session: Session,
    names: set[str],
    sidos: set[str],
    categories: set[str],
) -> dict[tuple[str, str, str], dict[str, Any]]:
    statement = select(
        InstitutionSajeongRateStat.scope,
        InstitutionSajeongRateStat.institution_name,
        InstitutionSajeongRateStat.category,
        InstitutionSajeongRateStat.window_days,
        InstitutionSajeongRateStat.sample_count,
        InstitutionSajeongRateStat.p50_rate,
    ).where(
        InstitutionSajeongRateStat.window_days == SAJEONG_WINDOW_DAYS,
        InstitutionSajeongRateStat.category.in_(categories),
        or_(
            and_(
                InstitutionSajeongRateStat.scope == SCOPE_INSTITUTION,
                InstitutionSajeongRateStat.institution_name.in_(names),
            ),
            and_(
                InstitutionSajeongRateStat.scope == SCOPE_REGION,
                InstitutionSajeongRateStat.institution_name.in_(sidos),
            ),
            and_(
                InstitutionSajeongRateStat.scope == SCOPE_CATEGORY,
                InstitutionSajeongRateStat.institution_name == "",
            ),
        ),
    )
    index: dict[tuple[str, str, str], dict[str, Any]] = {}
    for scope, institution, category, window_days, sample_count, p50_rate in session.execute(
        statement
    ):
        if not sample_count:
            continue
        index[(str(scope), str(institution), str(category))] = {
            "window_days": int(window_days),
            "sample_count": int(sample_count),
            "p50_rate": _to_decimal(p50_rate),
        }
    return index


def _bulk_competition_index(
    session: Session, names: set[str], categories: set[str], cutoff: datetime
) -> dict[tuple[str, str], tuple[int, Decimal | None]]:
    statement = (
        select(
            BidOpengResult.dminstt_nm,
            BidOpengResult.category,
            func.count(BidOpengResult.id),
            func.avg(BidOpengResult.prtcpt_cnum),
        )
        .where(
            BidOpengResult.dminstt_nm.in_(names),
            BidOpengResult.category.in_(categories),
            BidOpengResult.openg_dt >= cutoff,
            BidOpengResult.prtcpt_cnum.is_not(None),
            BidOpengResult.prtcpt_cnum > 0,
        )
        .group_by(BidOpengResult.dminstt_nm, BidOpengResult.category)
    )
    index: dict[tuple[str, str], tuple[int, Decimal | None]] = {}
    for institution, category, sample_count, average in session.execute(statement):
        index[(str(institution), str(category))] = (
            int(sample_count or 0),
            _to_decimal(average),
        )
    return index


def _bulk_winner_index(
    session: Session, names: set[str], categories: set[str], cutoff: datetime
) -> dict[tuple[str, str], tuple[tuple[WinnerStat, ...], int, Decimal | None]]:
    statement = (
        select(
            BidResult.dminstt_nm,
            BidResult.category,
            BidResult.bidwinnr_nm,
            func.count(BidResult.id),
            func.count(BidResult.sucsf_bid_rate),
            func.avg(BidResult.sucsf_bid_rate),
        )
        .where(
            BidResult.dminstt_nm.in_(names),
            BidResult.category.in_(categories),
            BidResult.rl_openg_dt >= cutoff,
            BidResult.bidwinnr_nm.is_not(None),
            BidResult.bidwinnr_nm != "",
        )
        .group_by(BidResult.dminstt_nm, BidResult.category, BidResult.bidwinnr_nm)
    )
    grouped: dict[tuple[str, str], list[tuple[str, int, int, Decimal | None]]] = {}
    for institution, category, winner, sample_count, rate_count, rate_average in session.execute(
        statement
    ):
        grouped.setdefault((str(institution), str(category)), []).append(
            (str(winner), int(sample_count), int(rate_count or 0), _to_decimal(rate_average))
        )

    index: dict[tuple[str, str], tuple[tuple[WinnerStat, ...], int, Decimal | None]] = {}
    for group_key, rows in grouped.items():
        ordered = sorted(rows, key=lambda row: (-row[1], row[0]))
        winners = tuple(
            WinnerStat(bidwinnr_nm=row[0], count=row[1]) for row in ordered[:TOP_WINNER_LIMIT]
        )
        sample_count = sum(row[1] for row in rows)
        weighted = sum(
            (row[3] * row[2] for row in rows if row[3] is not None and row[2] > 0),
            Decimal("0"),
        )
        rate_samples = sum(row[2] for row in rows if row[3] is not None and row[2] > 0)
        average = weighted / rate_samples if rate_samples else None
        index[group_key] = (winners, sample_count, average)
    return index


def _parse_notice_queries(
    notices: Iterable[tuple[str, str | None, str, Decimal | float | str]],
) -> list[_NoticeQuery]:
    parsed = [
        _NoticeQuery(
            key=str(key),
            name=_normalize_name(institution_name),
            category=str(category or CATEGORY),
            rate=_normalize_lwlt_rate(lwlt_rate),
            sido=derive_sido(_normalize_name(institution_name)),
        )
        for key, institution_name, category, lwlt_rate in notices
    ]
    if len(parsed) > MAX_BULK_NOTICES:
        raise ValueError(f"공고는 최대 {MAX_BULK_NOTICES}건까지 한 번에 조회합니다.")
    return parsed


def _headline_candidates(
    interval_index: dict[tuple[str, str, str, Decimal], dict[str, Any]],
    notice: _NoticeQuery,
) -> tuple[str, dict[str, Any]] | None:
    """발주처 -> 시·도 -> 업종 순으로 처음 맞는 대표값 행을 고릅니다."""
    for candidate_scope, candidate_name in _candidates(notice.name, notice.category):
        row = interval_index.get((candidate_scope, candidate_name, notice.category, notice.rate))
        if row is not None:
            return candidate_scope, row
    return None


def market_headline_bulk(
    session: Session,
    notices: Iterable[tuple[str, str | None, str, Decimal | float | str]],
    *,
    now: datetime,
) -> dict[str, dict[str, Any]]:
    """목록 칩·3줄 요약의 대표값만 읽습니다. 질의는 1회입니다.

    사정률·경쟁·낙찰사 지표는 03 카드 전용이라 이 경로에서는 조회하지 않습니다
    (설계 5.5 목록 칩 질의 예산). 결과 키와 값은 `market_headlines_bulk` 의
    대표값 부분과 같습니다.
    """
    parsed = _parse_notice_queries(notices)
    if not parsed:
        return {}

    names = {notice.name for notice in parsed if notice.name}
    sidos = {notice.sido for notice in parsed if notice.sido}
    categories = {notice.category for notice in parsed}
    rates = {notice.rate for notice in parsed}
    interval_index = _bulk_interval_index(session, names, sidos, categories, rates)

    results: dict[str, dict[str, Any]] = {}
    for notice in parsed:
        scope = SCOPE_NONE
        window_days = WIN_INTERVAL_WINDOW_DAYS
        sample_count = 0
        representative: Decimal | None = None
        selected = _headline_candidates(interval_index, notice)
        if selected is not None:
            scope, row = selected
            window_days = int(row["window_days"])
            sample_count = int(row["sample_count"])
            representative = row["quantiles"][_P50_INDEX]
        results[notice.key] = {
            "key": notice.key,
            "scope": scope,
            "scope_label": _scope_label(scope),
            "window_days": window_days,
            "sample_count": sample_count,
            "representative": representative,
        }
    return results


def market_headlines_bulk(
    session: Session,
    notices: Iterable[tuple[str, str | None, str, Decimal | float | str]],
    *,
    now: datetime,
) -> dict[str, dict[str, Any]]:
    """공고 최대 50건의 대표값 한 줄용 결과를 만듭니다.

    공고 수와 무관하게 질의는 4회 이하입니다. 발주처·시·도·업종 후보를 IN 으로
    한 번에 읽고 대체 순서는 파이썬에서 적용합니다.
    """
    parsed = _parse_notice_queries(notices)
    if not parsed:
        return {}

    names = {notice.name for notice in parsed if notice.name}
    sidos = {notice.sido for notice in parsed if notice.sido}
    categories = {notice.category for notice in parsed}
    rates = {notice.rate for notice in parsed}
    cutoff = now - timedelta(days=RECENT_WINDOW_DAYS)

    interval_index = _bulk_interval_index(session, names, sidos, categories, rates)
    sajeong_index = _bulk_sajeong_index(session, names, sidos, categories)
    competition_index = _bulk_competition_index(session, names, categories, cutoff)
    winner_index = _bulk_winner_index(session, names, categories, cutoff)

    results: dict[str, dict[str, Any]] = {}
    for notice in parsed:
        scope = SCOPE_NONE
        window_days = WIN_INTERVAL_WINDOW_DAYS
        sample_count = 0
        representative: Decimal | None = None
        frequent_low: Decimal | None = None
        frequent_high: Decimal | None = None
        headline: str | None = None
        evidence: list[Evidence] = []
        for candidate_scope, candidate_name in _candidates(notice.name, notice.category):
            row = interval_index.get(
                (candidate_scope, candidate_name, notice.category, notice.rate)
            )
            if row is None:
                continue
            scope = candidate_scope
            window_days = int(row["window_days"])
            sample_count = int(row["sample_count"])
            quantiles: tuple[Decimal, ...] = row["quantiles"]
            representative = quantiles[_P50_INDEX]
            frequent_low = quantiles[_P25_INDEX]
            frequent_high = quantiles[_P75_INDEX]
            headline = _headline(representative, sample_count, _scope_label(scope), window_days)
            evidence.append(
                Evidence(
                    source=SOURCE_WIN_INTERVAL,
                    ref=(
                        f"scope={scope}, institution_name={candidate_name}, "
                        f"category={notice.category}, lwlt_rate={notice.rate}, "
                        f"window_days={window_days}"
                    ),
                    value=(
                        f"sample={sample_count}, p50={_format_percent(representative)}%, "
                        f"p25={_format_percent(frequent_low)}%, "
                        f"p75={_format_percent(frequent_high)}%"
                    ),
                )
            )
            break

        sajeong_scope = SCOPE_NONE
        sajeong_rate: Decimal | None = None
        sajeong_sample_count = 0
        for candidate_scope, candidate_name in _candidates(notice.name, notice.category):
            sajeong_row = sajeong_index.get((candidate_scope, candidate_name, notice.category))
            if sajeong_row is None or sajeong_row["p50_rate"] is None:
                continue
            sajeong_scope = candidate_scope
            sajeong_rate = sajeong_row["p50_rate"]
            sajeong_sample_count = int(sajeong_row["sample_count"])
            evidence.append(
                Evidence(
                    source=SOURCE_SAJEONG_STATS,
                    ref=(
                        f"scope={sajeong_scope}, institution_name={candidate_name}, "
                        f"category={notice.category}, window_days={sajeong_row['window_days']}"
                    ),
                    value=(f"sample={sajeong_sample_count}, p50={_format_percent(sajeong_rate)}%"),
                )
            )
            break

        competition_sample_count, competition_average = competition_index.get(
            (notice.name, notice.category), (0, None)
        )
        competition_text: str | None = None
        if competition_average is not None and competition_sample_count >= MIN_COMPETITION_SAMPLES:
            competition_text = f"평균 참가 {competition_average:.1f}개사"
            evidence.append(
                Evidence(
                    source=SOURCE_OPENG,
                    ref=(
                        f"bid_openg_results dminstt_nm={notice.name}, "
                        f"category={notice.category}, days={RECENT_WINDOW_DAYS}"
                    ),
                    value=(
                        f"sample={competition_sample_count}, "
                        f"avg_participants={competition_average:.1f}"
                    ),
                )
            )
        else:
            competition_average = None

        winners, winner_sample_count, winner_average_rate = winner_index.get(
            (notice.name, notice.category), ((), 0, None)
        )
        winner_top = [
            {"bidwinnr_nm": winner.bidwinnr_nm, "count": winner.count} for winner in winners
        ]
        if winners:
            evidence.append(
                Evidence(
                    source=SOURCE_BID_RESULTS,
                    ref=(
                        f"bid_results dminstt_nm={notice.name}, "
                        f"category={notice.category}, days={RECENT_WINDOW_DAYS}"
                    ),
                    value=(
                        f"sample={winner_sample_count}, winners={len(winners)}, "
                        f"avg_rate={_format_percent(winner_average_rate)}%"
                    ),
                )
            )

        results[notice.key] = {
            "key": notice.key,
            "headline": headline,
            "scope": scope,
            "scope_label": _scope_label(scope),
            "window_days": window_days,
            "sample_count": sample_count,
            "representative": representative,
            "frequent_low": frequent_low,
            "frequent_high": frequent_high,
            "quantile_reconstructed": True,
            "sajeong_scope": sajeong_scope,
            "sajeong_scope_label": _scope_label(sajeong_scope),
            "sajeong_rate": sajeong_rate,
            "sajeong_sample_count": sajeong_sample_count,
            "competition_average": competition_average,
            "competition_sample_count": competition_sample_count,
            "competition_text": competition_text,
            "winner_top": winner_top,
            "winner_average_rate": winner_average_rate,
            "winner_note": WINNER_RATE_NOTE if winner_average_rate is not None else None,
            "evidence": [entry.as_dict() for entry in evidence],
        }
    return results
