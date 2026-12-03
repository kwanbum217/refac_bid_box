"""
tests/test_copilot_market_cache_20261203.py

AI 입찰 코파일럿 03 카드(발주처 성향)의 발주처 단위 집계 Redis 캐시를 검증합니다.

막으려는 사고:
  - 같은 발주처를 다시 조회할 때 `_recent_winners`·`_competition_stats` 두 질의가
    매번 실행되어 첫 호출 지연이 반복되는 것
  - 캐시 적중 결과가 미적중 결과와 다른 것(Decimal 정밀도, None, 빈 목록, 순서)
  - Redis 오류·손상된 캐시 값이 카드 요청 자체를 실패시키는 것
  - 날짜·category 가 다른데 같은 키를 쓰는 것

시험은 SQLite 인메모리 DB 와 가짜 Redis 만 씁니다. 운영 DB·실제 Redis 에 붙지
않습니다. 캐시 모듈 연결은 monkeypatch 로 대체하므로 새 심볼을 맨 위에서
import 하지 않습니다(기준 코드에서 수집 오류가 아니라 단언 실패로 끝납니다).
"""

from __future__ import annotations

import itertools
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import event

from src.app.models.bids import BidResult
from src.app.models.openg_results import BidOpengResult
from src.app.models.prearng_prices import InstitutionSajeongRateStat, WinIntervalStat
from src.app.services.win_interval_stats import WIN_INTERVAL_QUANTILE_COLUMNS

NOW = datetime(2026, 12, 3, 10, 0, 0)
CATEGORY = "Servc"
INSTITUTION = "서울특별시교육청"
LWLT_RATE = Decimal("87.745")
TTL_SECONDS = 6 * 60 * 60
CACHE_PREFIX = "copilot:market:v1:"

_counter = itertools.count(1)


class _FakeRedis:
    """redis-py 의 get/set 만 흉내 내는 대역. client() 는 자기 자신입니다."""

    def __init__(
        self,
        *,
        fail_get: bool = False,
        fail_set: bool = False,
        corrupt: bool = False,
    ) -> None:
        self.store: dict[str, str] = {}
        self.fail_get = fail_get
        self.fail_set = fail_set
        self.corrupt = corrupt
        self.get_calls: list[str] = []
        self.set_calls: list[tuple[str, str, int | None]] = []

    def client(self) -> _FakeRedis:
        return self

    def get(self, key: str) -> Any:
        self.get_calls.append(key)
        if self.fail_get:
            raise ConnectionError("redis down")
        if self.corrupt:
            return "{not-json"
        return self.store.get(key)

    def set(self, key: str, value: str, ex: int | None = None, nx: bool = False) -> bool:
        del nx
        if self.fail_set:
            raise ConnectionError("redis down")
        self.set_calls.append((key, value, ex))
        self.store[key] = value
        return True


def _load_market() -> Any:
    import importlib.util

    try:
        spec = importlib.util.find_spec("src.app.services.copilot.market")
    except ModuleNotFoundError:
        spec = None
    assert spec is not None, "copilot.market 서비스 모듈이 없습니다."
    import importlib

    return importlib.import_module("src.app.services.copilot.market")


def _quantile_values(base: str = "90") -> dict[str, Decimal]:
    start = Decimal(base)
    return {
        column: start + Decimal(int(column[1:])) / Decimal("10")
        for column in WIN_INTERVAL_QUANTILE_COLUMNS
    }


def _seed_interval(
    session: Any,
    *,
    name: str = INSTITUTION,
    category: str = CATEGORY,
    sample: int = 40,
) -> None:
    session.add(
        WinIntervalStat(
            scope="institution",
            institution_name=name,
            category=category,
            lwlt_rate=LWLT_RATE,
            window_days=365,
            sample_count=sample,
            rebuilt_at=NOW,
            **_quantile_values(),
        )
    )


def _seed_sajeong(session: Any, *, name: str = INSTITUTION, category: str = CATEGORY) -> None:
    session.add(
        InstitutionSajeongRateStat(
            scope="institution",
            institution_name=name,
            category=category,
            window_days=1095,
            sample_count=40,
            min_rate=Decimal("80.0"),
            max_rate=Decimal("95.0"),
            p10_rate=Decimal("84.0"),
            p50_rate=Decimal("87.6"),
            p90_rate=Decimal("91.0"),
            rebuilt_at=NOW,
        )
    )


def _seed_openg(
    session: Any,
    *,
    name: str = INSTITUTION,
    category: str = CATEGORY,
    participants: int | None = 4,
    days_ago: int = 30,
) -> None:
    session.add(
        BidOpengResult(
            bid_ntce_no=f"R26BK{next(_counter):08d}",
            bid_ntce_ord="000",
            rbid_no="000",
            bid_clsfc_no="0",
            category=category,
            progrs_div_cd_nm="개찰완료",
            prtcpt_cnum=participants,
            dminstt_nm=name,
            openg_dt=NOW - timedelta(days=days_ago),
        )
    )


def _seed_result(
    session: Any,
    *,
    name: str = INSTITUTION,
    category: str = CATEGORY,
    winner: str,
    rate: str = "88.0",
    days_ago: int = 30,
) -> None:
    session.add(
        BidResult(
            bid_ntce_no=f"R26BK{next(_counter):08d}",
            bid_ntce_ord="000",
            category=category,
            dminstt_nm=name,
            bidwinnr_nm=winner,
            sucsf_bid_rate=Decimal(rate),
            rl_openg_dt=NOW - timedelta(days=days_ago),
        )
    )


def _seed_all(session: Any, *, name: str = INSTITUTION, category: str = CATEGORY) -> None:
    _seed_interval(session, name=name, category=category)
    _seed_sajeong(session, name=name, category=category)
    for _ in range(5):
        _seed_openg(session, name=name, category=category, participants=4)
    for _ in range(2):
        _seed_result(session, name=name, category=category, winner="가업체", rate="88.0")
        _seed_result(session, name=name, category=category, winner="나업체", rate="89.0")
    session.flush()


def _facts(market: Any, session: Any, name: str = INSTITUTION, **kwargs: Any) -> Any:
    return market.market_facts(
        session,
        institution_name=name,
        category=kwargs.pop("category", CATEGORY),
        lwlt_rate=LWLT_RATE,
        now=kwargs.pop("now", NOW),
        **kwargs,
    )


def _aggregate_query_count(session: Any, action: Any) -> int:
    statements: list[str] = []
    engine = session.get_bind()

    def _capture(
        conn: Any,
        cursor: Any,
        statement: str,
        parameters: Any,
        context: Any,
        executemany: bool,
    ) -> None:
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", _capture)
    try:
        action()
    finally:
        event.remove(engine, "before_cursor_execute", _capture)
    return sum(
        1
        for statement in statements
        if "bid_results" in statement or "bid_openg_results" in statement
    )


def test_second_call_skips_aggregate_queries(isolated_db, monkeypatch) -> None:
    market = _load_market()
    _seed_all(isolated_db)
    fake = _FakeRedis()
    monkeypatch.setattr(market, "_market_conn", fake, raising=False)

    _facts(market, isolated_db)

    warm_queries = _aggregate_query_count(isolated_db, lambda: _facts(market, isolated_db))

    assert warm_queries == 0
    assert len(fake.set_calls) == 1
    assert fake.set_calls[0][2] == TTL_SECONDS
    assert fake.set_calls[0][0].startswith(CACHE_PREFIX)
    assert INSTITUTION not in fake.set_calls[0][0]


def test_cache_hit_matches_db_result(isolated_db, monkeypatch) -> None:
    market = _load_market()
    _seed_all(isolated_db)
    db_only = _facts(market, isolated_db)

    fake = _FakeRedis()
    monkeypatch.setattr(market, "_market_conn", fake, raising=False)
    cold = _facts(market, isolated_db)
    assert cold == db_only
    assert [winner.bidwinnr_nm for winner in cold.winners] == ["가업체", "나업체"]
    assert cold.winner_average_rate == Decimal("88.5")

    warm = _facts(market, isolated_db)
    assert warm == cold
    assert warm.winner_average_rate == Decimal("88.5")
    assert warm.competition_average == Decimal("4")


def test_redis_failure_falls_back_to_db(isolated_db, monkeypatch) -> None:
    market = _load_market()
    _seed_all(isolated_db)
    expected = _facts(market, isolated_db)

    fake = _FakeRedis(fail_get=True, fail_set=True)
    monkeypatch.setattr(market, "_market_conn", fake, raising=False)
    facts = _facts(market, isolated_db)

    assert fake.get_calls
    assert facts == expected
    assert facts.competition_text == "평균 참가 4.0개사"


def test_corrupt_cache_value_is_ignored(isolated_db, monkeypatch) -> None:
    market = _load_market()
    _seed_all(isolated_db)
    expected = _facts(market, isolated_db)

    fake = _FakeRedis(corrupt=True)
    monkeypatch.setattr(market, "_market_conn", fake, raising=False)
    facts = _facts(market, isolated_db)

    assert fake.get_calls
    assert facts == expected


def test_different_day_and_category_use_different_keys(isolated_db, monkeypatch) -> None:
    market = _load_market()
    _seed_all(isolated_db)
    fake = _FakeRedis()
    monkeypatch.setattr(market, "_market_conn", fake, raising=False)

    _facts(market, isolated_db)
    _facts(market, isolated_db)
    _facts(market, isolated_db, now=NOW + timedelta(days=1))
    _facts(market, isolated_db, category="Servc2")

    keys = [call[0] for call in fake.set_calls]
    assert len(keys) == 3
    assert len(set(keys)) == 3
    assert all(key.startswith(CACHE_PREFIX) for key in keys)
    assert all(INSTITUTION not in key for key in keys)


def test_empty_institution_does_not_touch_cache(isolated_db, monkeypatch) -> None:
    market = _load_market()
    fake = _FakeRedis()
    monkeypatch.setattr(market, "_market_conn", fake, raising=False)

    facts = _facts(market, isolated_db, name="  ")

    assert facts.winners == ()
    assert facts.competition_sample_count == 0
    assert facts.competition_average is None
    assert fake.get_calls == []
    assert fake.set_calls == []
