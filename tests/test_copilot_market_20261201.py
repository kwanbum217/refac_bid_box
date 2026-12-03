"""
tests/test_copilot_market_20261201.py

AI 입찰 코파일럿 03 카드(발주처 성향)의 사실 집계 모듈
`src/app/services/copilot/market.py` 를 검증합니다.

막으려는 사고:
  - 대표 지표를 lookup_win_interval_quantiles 대신 다시 구현해 대체 순서가 다른 것
  - 표본 부족 기준(막대 10건, 경쟁 5건)이 설계 5.3 과 다른 것
  - 참가업체 수 0/NULL 을 경쟁 평균에 넣는 것
  - 3년 창 경계를 벗어난 행을 포함하거나 경계 행을 빠뜨리는 것
  - 최근 낙찰사 상위 5곳 정렬이 건수·이름 순이 아닌 것
  - bulk 경로가 공고 수에 비례해 질의하는 것
  - 출력 문자열에 '확률' 을 쓰는 것

시험은 SQLite 인메모리 DB 만 쓰고 운영 DB·Redis·Docker 에 붙지 않습니다.
기준 코드에는 새 모듈이 없으므로 각 시험이 단언 실패로 떨어집니다(수집 오류 아님).
"""

from __future__ import annotations

import importlib.util
import itertools
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import event

from src.app.models.bids import BidResult
from src.app.models.openg_results import BidOpengResult
from src.app.models.prearng_prices import InstitutionSajeongRateStat, WinIntervalStat
from src.app.services.sajeong_rate_stats import derive_sido
from src.app.services.win_interval_stats import WIN_INTERVAL_QUANTILE_COLUMNS

NOW = datetime(2026, 12, 1, 10, 0, 0)
CATEGORY = "Servc"
INSTITUTION = "서울특별시교육청"
LWLT_RATE = Decimal("87.745")

_counter = itertools.count(1)


def _load_market() -> Any:
    """기준 코드에서는 모듈이 없으므로 단언 실패로 끝납니다."""

    try:
        spec = importlib.util.find_spec("src.app.services.copilot.market")
    except ModuleNotFoundError:
        spec = None
    assert spec is not None, "copilot.market 서비스 모듈이 없습니다."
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
    scope: str = "institution",
    name: str = INSTITUTION,
    sample: int = 40,
    window_days: int = 365,
    rate: Decimal = LWLT_RATE,
    category: str = CATEGORY,
) -> None:
    session.add(
        WinIntervalStat(
            scope=scope,
            institution_name=name,
            category=category,
            lwlt_rate=rate,
            window_days=window_days,
            sample_count=sample,
            rebuilt_at=NOW,
            **_quantile_values(),
        )
    )


def _seed_sajeong(
    session: Any,
    *,
    scope: str = "institution",
    name: str = INSTITUTION,
    sample: int = 40,
    window_days: int = 1095,
    p50: str = "87.6",
    category: str = CATEGORY,
) -> None:
    session.add(
        InstitutionSajeongRateStat(
            scope=scope,
            institution_name=name,
            category=category,
            window_days=window_days,
            sample_count=sample,
            min_rate=Decimal("80.0"),
            max_rate=Decimal("95.0"),
            p10_rate=Decimal("84.0"),
            p50_rate=Decimal(p50),
            p90_rate=Decimal("91.0"),
            rebuilt_at=NOW,
        )
    )


def _seed_openg(
    session: Any,
    *,
    name: str = INSTITUTION,
    participants: int | None,
    days_ago: int = 30,
    category: str = CATEGORY,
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
    winner: str,
    rate: str = "88.0",
    days_ago: int = 30,
    category: str = CATEGORY,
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


def _facts(market: Any, session: Any, name: str = INSTITUTION) -> Any:
    return market.market_facts(
        session,
        institution_name=name,
        category=CATEGORY,
        lwlt_rate=LWLT_RATE,
        now=NOW,
    )


def test_headline_uses_institution_scope_and_registered_evidence(isolated_db) -> None:
    market = _load_market()
    _seed_interval(isolated_db, scope="institution", name=INSTITUTION, sample=40)
    _seed_interval(isolated_db, scope="region", name="서울특별시", sample=80)
    _seed_interval(isolated_db, scope="category", name="", sample=400)
    _seed_sajeong(isolated_db)
    isolated_db.flush()

    facts = _facts(market, isolated_db)

    assert facts.scope == "institution"
    assert facts.scope_label == "발주처"
    assert facts.sample_count == 40
    assert facts.representative == Decimal("95")
    assert facts.frequent_low == Decimal("92.5")
    assert facts.frequent_high == Decimal("97.5")
    assert facts.headline is not None
    assert "낙찰 구간(기초금액 대비)" in facts.headline
    assert "표본 40건" in facts.headline
    assert "발주처 기준" in facts.headline
    sources = {evidence.source for evidence in facts.evidence}
    assert sources <= market.ALLOWED_SOURCES
    assert "win_interval" in sources
    assert facts.quantile_reconstructed is True


def test_falls_back_to_region_when_institution_row_missing(isolated_db) -> None:
    market = _load_market()
    sido = derive_sido(INSTITUTION)
    assert sido is not None
    _seed_interval(isolated_db, scope="region", name=sido, sample=60)
    _seed_interval(isolated_db, scope="category", name="", sample=300)
    _seed_sajeong(isolated_db, scope="region", name=sido, sample=70)
    isolated_db.flush()

    facts = _facts(market, isolated_db)

    assert facts.scope == "region"
    assert facts.scope_label == "시·도"
    assert facts.sample_count == 60
    assert facts.sajeong_scope == "region"
    assert facts.headline is not None
    assert "시·도 기준" in facts.headline


def test_bars_hidden_below_ten_samples(isolated_db) -> None:
    market = _load_market()
    _seed_interval(isolated_db, name="표본적은기관", sample=9)
    _seed_interval(isolated_db, name="표본충분기관", sample=10)
    isolated_db.flush()

    low = _facts(market, isolated_db, "표본적은기관")
    assert low.bars is None
    assert low.quantile_reconstructed is True

    enough = _facts(market, isolated_db, "표본충분기관")
    assert enough.bars is not None
    assert len(enough.bars) == market.BAR_COUNT
    assert abs(sum(bar.ratio for bar in enough.bars) - 1.0) < 1e-6
    assert enough.bars[0].low == Decimal("90.50")
    assert enough.bars[-1].high == Decimal("99.50")
    assert enough.quantile_reconstructed is True


def test_competition_hidden_below_five_rows(isolated_db) -> None:
    market = _load_market()
    for participants in (4, 5, 4, 5):
        _seed_openg(isolated_db, participants=participants)
    isolated_db.flush()

    facts = _facts(market, isolated_db)
    assert facts.competition_average is None
    assert facts.competition_text is None
    assert facts.competition_sample_count == 4
    competition_item = next(item for item in facts.items if item.key == "competition")
    assert competition_item.status == "unknown"

    _seed_openg(isolated_db, participants=4)
    isolated_db.flush()

    facts = _facts(market, isolated_db)
    assert facts.competition_text == "평균 참가 4.4개사"
    assert facts.competition_sample_count == 5
    competition_item = next(item for item in facts.items if item.key == "competition")
    assert competition_item.status == "ok"


def test_competition_excludes_zero_and_null_participants(isolated_db) -> None:
    market = _load_market()
    for _ in range(5):
        _seed_openg(isolated_db, participants=4)
    _seed_openg(isolated_db, participants=0)
    _seed_openg(isolated_db, participants=0)
    _seed_openg(isolated_db, participants=None)
    isolated_db.flush()

    facts = _facts(market, isolated_db)

    assert facts.competition_sample_count == 5
    assert facts.competition_text == "평균 참가 4.0개사"
    openg_evidence = next(evidence for evidence in facts.evidence if evidence.source == "openg")
    assert "sample=5" in openg_evidence.value


def test_three_year_window_boundary(isolated_db) -> None:
    market = _load_market()
    for _ in range(5):
        _seed_openg(isolated_db, name="경계기관", participants=4, days_ago=1095)
        _seed_openg(isolated_db, name="이전기관", participants=4, days_ago=1096)
    isolated_db.flush()

    on_boundary = _facts(market, isolated_db, "경계기관")
    assert on_boundary.competition_sample_count == 5
    assert on_boundary.competition_text == "평균 참가 4.0개사"

    too_old = _facts(market, isolated_db, "이전기관")
    assert too_old.competition_sample_count == 0
    assert too_old.competition_text is None


def test_recent_winners_top_five_and_winner_basis_note(isolated_db) -> None:
    market = _load_market()
    counts = {"가업체": 5, "나업체": 4, "다업체": 3, "라업체": 2, "마업체": 2, "바업체": 1}
    for winner, count in counts.items():
        for _ in range(count):
            _seed_result(isolated_db, winner=winner, rate="88.0")
    isolated_db.flush()

    facts = _facts(market, isolated_db)

    assert [winner.bidwinnr_nm for winner in facts.winners] == [
        "가업체",
        "나업체",
        "다업체",
        "라업체",
        "마업체",
    ]
    assert [winner.count for winner in facts.winners] == [5, 4, 3, 2, 2]
    assert facts.winner_average_rate == Decimal("88")
    assert facts.winner_note == market.WINNER_RATE_NOTE
    winner_item = next(item for item in facts.items if item.key == "recent_winners")
    assert "낙찰자 기준" in winner_item.text


def _seeded_notices(session: Any) -> list[tuple[str, str, str, Decimal]]:
    notices: list[tuple[str, str, str, Decimal]] = []
    for index in range(3):
        name = f"기관{index}"
        _seed_interval(session, name=name, sample=40 + index)
        _seed_sajeong(session, name=name, sample=40)
        for _ in range(5):
            _seed_openg(session, name=name, participants=4)
            _seed_result(session, name=name, winner=f"업체{index}", rate="88.0")
        notices.append((f"notice-{index}", name, CATEGORY, LWLT_RATE))
    session.flush()
    return notices


def test_bulk_query_count_is_constant(isolated_db) -> None:
    market = _load_market()
    notices = _seeded_notices(isolated_db)

    statements: list[str] = []
    engine = isolated_db.get_bind()

    def _before_cursor_execute(
        conn: Any,
        cursor: Any,
        statement: str,
        parameters: Any,
        context: Any,
        executemany: bool,
    ) -> None:
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", _before_cursor_execute)
    try:
        result = market.market_headlines_bulk(isolated_db, notices, now=NOW)
    finally:
        event.remove(engine, "before_cursor_execute", _before_cursor_execute)

    assert len(statements) <= 4
    assert len(result) == 3
    for index in range(3):
        entry = result[f"notice-{index}"]
        assert entry["scope"] == "institution"
        assert entry["sample_count"] == 40 + index
        assert entry["representative"] == Decimal("95")
        assert entry["sajeong_rate"] is not None
        assert entry["competition_text"] == "평균 참가 4.0개사"
        assert entry["winner_top"][0]["bidwinnr_nm"] == f"업체{index}"


def test_bulk_matches_single_notice_facts(isolated_db) -> None:
    market = _load_market()
    sido = derive_sido(INSTITUTION)
    assert sido is not None
    _seed_interval(isolated_db, scope="region", name=sido, sample=55)
    _seed_sajeong(isolated_db, scope="region", name=sido, sample=70)
    isolated_db.flush()

    facts = _facts(market, isolated_db)
    bulk = market.market_headlines_bulk(
        isolated_db,
        [("notice-1", INSTITUTION, CATEGORY, LWLT_RATE)],
        now=NOW,
    )["notice-1"]

    assert bulk["scope"] == facts.scope == "region"
    assert bulk["sample_count"] == facts.sample_count
    assert bulk["representative"] == facts.representative
    assert bulk["headline"] == facts.headline
    assert bulk["sajeong_scope"] == facts.sajeong_scope
    assert bulk["sajeong_rate"] == facts.sajeong_rate


def test_output_text_has_no_probability_wording(isolated_db) -> None:
    market = _load_market()
    _seed_interval(isolated_db)
    _seed_sajeong(isolated_db)
    for _ in range(5):
        _seed_openg(isolated_db, participants=4)
        _seed_result(isolated_db, winner="가업체", rate="88.0")
    isolated_db.flush()

    facts = _facts(market, isolated_db)
    bulk = market.market_headlines_bulk(
        isolated_db,
        [("notice-1", INSTITUTION, CATEGORY, LWLT_RATE)],
        now=NOW,
    )["notice-1"]

    texts: list[str] = [facts.headline or ""]
    texts.extend(item.text for item in facts.items)
    for evidence in facts.evidence:
        texts.extend([evidence.source, evidence.ref, evidence.value])
    texts.append(bulk["headline"] or "")
    for evidence in bulk["evidence"]:
        texts.extend([evidence["ref"], evidence["value"]])

    assert all("확률" not in text for text in texts)


def test_bulk_rejects_more_than_fifty_notices() -> None:
    market = _load_market()
    notices = [(f"notice-{index}", INSTITUTION, CATEGORY, LWLT_RATE) for index in range(51)]
    with pytest.raises(ValueError):
        market.market_headlines_bulk(object(), notices, now=NOW)


class _MemoryRedis:
    """캐시 시험용 최소 Redis 대역. client() 는 자기 자신입니다."""

    def __init__(self) -> None:
        self.store: dict[str, str] = {}

    def client(self) -> _MemoryRedis:
        return self

    def get(self, key: str) -> str | None:
        return self.store.get(key)

    def set(self, key: str, value: str, ex: int | None = None, nx: bool = False) -> bool:
        del ex, nx
        self.store[key] = value
        return True


def test_repeat_call_reuses_cached_aggregate_queries(isolated_db, monkeypatch) -> None:
    market = _load_market()
    _seed_interval(isolated_db)
    _seed_sajeong(isolated_db)
    for _ in range(5):
        _seed_openg(isolated_db, participants=4)
    _seed_result(isolated_db, winner="가업체", rate="88.0")
    isolated_db.flush()
    monkeypatch.setattr(market, "_market_conn", _MemoryRedis(), raising=False)

    _facts(market, isolated_db)

    statements: list[str] = []
    engine = isolated_db.get_bind()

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
        _facts(market, isolated_db)
    finally:
        event.remove(engine, "before_cursor_execute", _capture)

    assert not [
        statement
        for statement in statements
        if "bid_results" in statement or "bid_openg_results" in statement
    ]
