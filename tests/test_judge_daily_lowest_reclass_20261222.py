"""4개 업종 일일 판정 고리 추가 유형(낙030022·낙030004) 시험.

밝은 판정 대상에 낙찰방법 코드 낙030022(제한적최저가(낙찰하한율))와
낙030004(공고서참조) 공고를 더하되, 기존 `iter_core4_candidates` 모집단과
커버리지 분모는 그대로 둡니다. 지연 판정 집계는 기존 분모와 분리합니다.
"""

from __future__ import annotations

import importlib
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from src.app.models.bid_restrictions import BidAnnouncementLicenseLimit
from src.app.models.bids import BidAnnouncement
from src.app.models.method_reclass import NoticeMethodReclassification
from src.app.services.method_reclass_rules import RULE_VERSION

NOW = datetime(2026, 12, 16, 3, 30)
SINCE = datetime(2026, 12, 2)


@pytest.fixture(autouse=True)
def _sqlite_datetime_adapter() -> Any:
    """다른 시험이 남긴 sqlite3 datetime 어댑터 누수를 정리합니다."""
    adapters = getattr(sqlite3, "adapters", {})
    key = (datetime, sqlite3.PrepareProtocol)
    previous = adapters.get(key)
    sqlite3.register_adapter(datetime, lambda value: value.isoformat(" "))
    yield
    if previous is not None:
        sqlite3.register_adapter(datetime, previous)


def _load_module(name: str) -> Any:
    return importlib.import_module(name)


def _require(module: Any, name: str) -> Any:
    assert hasattr(module, name), f"{module.__name__}.{name} 이(가) 없습니다"
    return getattr(module, name)


def _add_notice(
    session: Any,
    bid_no: str,
    *,
    order: str = "000",
    title: str = "일반 용역",
    dt: datetime = datetime(2026, 12, 5, 1),
    kind: str = "공고",
    mthd_cd: str = "낙030001",
    mthd_nm: str = "적격심사",
    category: str = "Servc",
    with_url: bool = True,
    license_name: str | None = None,
) -> None:
    raw: dict[str, Any] = {"sucsfbidMthdCd": mthd_cd, "sucsfbidMthdNm": mthd_nm}
    if with_url:
        raw["ntceSpecDocUrl1"] = f"https://example.test/{bid_no}-{order}.pdf"
    session.add(
        BidAnnouncement(
            bid_ntce_no=bid_no,
            bid_ntce_ord=order,
            bid_ntce_nm=title,
            bid_ntce_dt=dt,
            ntce_kind_nm=kind,
            category=category,
            raw_data=raw,
        )
    )
    if license_name is not None:
        session.add(
            BidAnnouncementLicenseLimit(
                bid_ntce_no=bid_no,
                bid_ntce_ord=order,
                lmt_grp_no="1",
                lmt_sno="1",
                lcns_lmt_nm=license_name,
            )
        )
    session.flush()


def _keys(targets: list[Any]) -> list[tuple[str, str]]:
    return [(target.bid_ntce_no, target.bid_ntce_ord) for target in targets]


class _FakeTextCache:
    def __init__(self) -> None:
        self.notices: dict[tuple[str, str], list[tuple[str, str]]] = {}
        self.hashes: dict[str, list[tuple[Any, ...]]] = {}

    def load_notice(self, bid_no: str, order: str) -> list[tuple[str, str]] | None:
        return self.notices.get((bid_no, order))

    def save_notice(
        self,
        bid_no: str,
        order: str,
        pairs: Any,
        *,
        backup: bool = False,
    ) -> None:
        self.notices[(bid_no, order)] = list(pairs)

    def load_hash(self, sha: str) -> list[tuple[Any, ...]] | None:
        return self.hashes.get(sha)

    def save_hash(self, sha: str, fields: Any) -> None:
        self.hashes[sha] = list(fields)


def test_extra_selection_keeps_core4_population_and_covers_new_methods(isolated_db) -> None:
    module = _load_module("scripts.reclass_batch")
    base_select = _require(module, "iter_core4_candidates")
    extra_select = _require(module, "iter_core4_extra_candidates")
    daily_select = _require(module, "iter_core4_daily_candidates")

    # 기존 모집단(낙030001 또는 낙찰방법명 적격심사)
    _add_notice(isolated_db, "20261205-001", title="청소 용역", mthd_cd="낙030001")
    _add_notice(
        isolated_db,
        "20261205-007",
        title="파견 용역",
        mthd_cd="낙030022",
        mthd_nm="적격심사",
    )
    # 추가 유형(4개 업종 낙030022·낙030004)
    _add_notice(
        isolated_db,
        "20261205-002",
        title="경비 용역",
        mthd_cd="낙030022",
        mthd_nm="제한적최저가(낙찰하한율)",
    )
    _add_notice(
        isolated_db,
        "20261205-003",
        title="시설관리 용역",
        mthd_cd="낙030004",
        mthd_nm="공고서참조",
        license_name="/1162/ 위생관리업",
    )
    _add_notice(
        isolated_db,
        "20261205-008",
        title="직업소개 용역",
        mthd_cd="낙030004",
        mthd_nm="공고서참조",
        with_url=False,
    )
    # 4개 업종 밖
    _add_notice(
        isolated_db,
        "20261205-004",
        title="시설관리 용역",
        mthd_cd="낙030022",
        mthd_nm="제한적최저가(낙찰하한율)",
    )
    # 최신 차수 취소
    _add_notice(
        isolated_db,
        "20261205-005",
        order="000",
        title="파견 용역",
        mthd_cd="낙030022",
        mthd_nm="제한적최저가(낙찰하한율)",
    )
    _add_notice(
        isolated_db,
        "20261205-005",
        order="001",
        title="파견 용역",
        mthd_cd="낙030022",
        mthd_nm="제한적최저가(낙찰하한율)",
        kind="취소공고",
    )
    # 최신 차수가 추가 유형 밖
    _add_notice(
        isolated_db,
        "20261205-006",
        order="000",
        title="파견 용역",
        mthd_cd="낙030022",
        mthd_nm="제한적최저가(낙찰하한율)",
    )
    _add_notice(
        isolated_db,
        "20261205-006",
        order="001",
        title="파견 용역",
        mthd_cd="낙030003",
        mthd_nm="일반경쟁",
    )
    # 기간 밖
    _add_notice(
        isolated_db,
        "20261201-009",
        title="경비 용역",
        dt=datetime(2026, 12, 1, 1),
        mthd_cd="낙030022",
        mthd_nm="제한적최저가(낙찰하한율)",
    )

    assert set(_keys(base_select(isolated_db, since=SINCE))) == {
        ("20261205-001", "000"),
        ("20261205-007", "000"),
    }
    assert set(_keys(extra_select(isolated_db, since=SINCE))) == {
        ("20261205-002", "000"),
        ("20261205-003", "000"),
        ("20261205-008", "000"),
    }
    daily = daily_select(isolated_db, since=SINCE)
    assert len(_keys(daily)) == 5
    assert set(_keys(daily)) == {
        ("20261205-001", "000"),
        ("20261205-007", "000"),
        ("20261205-002", "000"),
        ("20261205-003", "000"),
        ("20261205-008", "000"),
    }

    # 기간 상한은 반열린 구간(until 미포함)입니다.
    bounded = extra_select(isolated_db, since=SINCE, until=datetime(2026, 12, 5, 1))
    assert bounded == []


def test_run_judge_daily_includes_extra_and_separates_backlog(isolated_db, tmp_path: Path) -> None:
    module = _load_module("src.tasks.judge_daily_task")
    run_daily = _require(module, "_run_judge_daily")
    report_module = _load_module("scripts.report_judge_freshness")
    build_report = _require(report_module, "build_freshness_report")

    _add_notice(
        isolated_db,
        "20261215-001",
        title="청소 용역",
        dt=datetime(2026, 12, 15, 2),
        mthd_cd="낙030001",
        with_url=False,
    )
    _add_notice(
        isolated_db,
        "20261215-002",
        title="경비 용역",
        dt=datetime(2026, 12, 15, 1),
        mthd_cd="낙030022",
        mthd_nm="제한적최저가(낙찰하한율)",
        with_url=False,
    )
    # 판정 창 밖이지만 30일 잔량 창 안의 추가 유형 미판정 공고
    _add_notice(
        isolated_db,
        "20261205-003",
        title="파견 용역",
        dt=datetime(2026, 12, 5, 1),
        mthd_cd="낙030004",
        mthd_nm="공고서참조",
        with_url=False,
    )

    result = run_daily(
        isolated_db,
        since=datetime(2026, 12, 10),
        text_cache=_FakeTextCache(),
        work_dir=tmp_path / "files",
        runtime_dir=tmp_path / "runtime",
        download=lambda _url: None,
        now=NOW,
    )

    assert result.get("candidates") == 2
    assert result.get("core4_candidates") == 1
    assert result.get("extra_candidates") == 1
    assert result.get("judged") == 2
    assert result.get("written") == 2
    assert isolated_db.query(NoticeMethodReclassification).count() == 2

    extra_backlog = result.get("extra_core4_backlog")
    assert isinstance(extra_backlog, dict)
    assert extra_backlog.get("population") == 2
    assert extra_backlog.get("unjudged") == 1
    assert extra_backlog.get("overdue_24h") == 1
    # 기존 잔량 분모는 추가 유형을 세지 않습니다.
    assert result.get("unjudged") == 0
    assert result.get("overdue_24h") == 0

    freshness = build_report(
        isolated_db,
        now=NOW,
        window_days=module.JUDGE_DAILY_BACKLOG_WINDOW_DAYS,
    )
    assert freshness.get("population") == 1
    assert freshness.get("unjudged") == 0


def test_core4_backfill_summary_and_cli_dry_run_separates_extra(
    isolated_db,
    tmp_path: Path,
    monkeypatch,
    capsys,
) -> None:
    module = _load_module("scripts.reclass_batch")
    summary_fn = _require(module, "core4_backfill_summary")

    _add_notice(
        isolated_db,
        "20261205-001",
        title="청소 용역",
        mthd_cd="낙030001",
        with_url=False,
    )
    _add_notice(
        isolated_db,
        "20261205-002",
        title="경비 용역",
        mthd_cd="낙030022",
        mthd_nm="제한적최저가(낙찰하한율)",
    )
    _add_notice(
        isolated_db,
        "20261206-003",
        title="위생 용역",
        dt=datetime(2026, 12, 6, 1),
        mthd_cd="낙030004",
        mthd_nm="공고서참조",
        with_url=False,
    )
    _add_notice(
        isolated_db,
        "20261207-004",
        title="파견 용역",
        dt=datetime(2026, 12, 7, 1),
        mthd_cd="낙030022",
        mthd_nm="제한적최저가(낙찰하한율)",
        with_url=False,
    )

    summary = summary_fn(
        isolated_db,
        since=datetime(2026, 12, 5),
        until=datetime(2026, 12, 7),
    )
    assert summary.get("core4_candidates") == 1
    assert summary.get("core4_pending") == 1
    assert summary.get("extra_candidates") == 2
    assert summary.get("extra_pending") == 2
    assert summary.get("extra_with_attachment") == 1
    assert summary.get("total_candidates") == 3
    assert summary.get("total_pending") == 3

    monkeypatch.setattr("src.app.core.db.SessionLocal", lambda: isolated_db)
    code = module.main(
        [
            "--core4-backfill",
            "--since",
            "2026-12-05",
            "--until",
            "2026-12-06",
            "--dry-run",
            "--text-cache",
            str(tmp_path / "texts"),
        ]
    )
    assert code == 0
    err = capsys.readouterr().err
    assert "추가 유형" in err
    assert "2건" in err
    assert "1건" in err
    # dry-run 은 아무것도 쓰지 않습니다.
    assert isolated_db.query(NoticeMethodReclassification).count() == 0
    assert not (tmp_path / "texts").exists()


def test_run_judge_daily_until_limits_backfill_window(isolated_db, tmp_path: Path) -> None:
    module = _load_module("src.tasks.judge_daily_task")
    run_backfill = _require(module, "run_core4_backfill")

    _add_notice(
        isolated_db,
        "20261205-002",
        title="경비 용역",
        dt=datetime(2026, 12, 5, 1),
        mthd_cd="낙030022",
        mthd_nm="제한적최저가(낙찰하한율)",
        with_url=False,
    )
    _add_notice(
        isolated_db,
        "20261207-003",
        title="위생 용역",
        dt=datetime(2026, 12, 7, 1),
        mthd_cd="낙030004",
        mthd_nm="공고서참조",
        with_url=False,
    )

    result = run_backfill(
        isolated_db,
        since=datetime(2026, 12, 5),
        until=datetime(2026, 12, 6),
        text_cache=_FakeTextCache(),
        work_dir=tmp_path / "files",
        runtime_dir=tmp_path / "runtime",
        download=lambda _url: None,
        now=NOW,
    )

    assert result.get("extra_candidates") == 1
    assert result.get("written") == 1
    rows = isolated_db.query(NoticeMethodReclassification).all()
    assert [row.bid_ntce_no for row in rows] == ["20261205-002"]
    assert all(row.rule_version == RULE_VERSION for row in rows)
