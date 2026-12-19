"""판정 스냅샷 덤프 키 목록 조회 묶음 시험 (DB 없이).

dump --keys-input 이 키 수만큼 거대한 OR 조건 하나를 만들지 않고, 키를 여러 묶음으로
나눠 bid_announcements 를 직접 (bid_ntce_no, bid_ntce_ord, category) 인덱스로 조회하는지
검사합니다. 묶음 경계(묶음 크기 배수, ord 없는 키 섞임, 빈 목록)에서도 기존 의미(같은
공고의 최신 차수, ord 없는 키는 그 공고번호의 모든 차수)를 지키는지 함께 봅니다.
"""

from __future__ import annotations

from datetime import date
from typing import Any

import pytest

from scripts import judge_snapshot_diff as script


class _FakeAnnouncement:
    def __init__(
        self,
        bid_ntce_no: str,
        bid_ntce_ord: str,
        *,
        method_code: str = "낙030001",
        category: str = "Servc",
    ) -> None:
        self.bid_ntce_no = bid_ntce_no
        self.bid_ntce_ord = bid_ntce_ord
        self.category = category
        self.dminstt_nm = "기관A"
        self.cntrct_mthd_nm = "일반경쟁"
        self.presmpt_prce = None
        self.raw_data = {
            "bidNtceNo": bid_ntce_no,
            "bidNtceOrd": bid_ntce_ord,
            "sucsfbidMthdCd": method_code,
        }


class _FakeResult:
    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    def mappings(self) -> _FakeResult:
        return self

    def all(self) -> list[Any]:
        return self._rows

    def execution_options(self, **_kwargs: Any) -> _FakeResult:
        return self

    def close(self) -> None:
        return None

    def __iter__(self) -> Any:
        return iter(self._rows)


class _FakeConnection:
    def __init__(self, announcement_rows: list[Any]) -> None:
        self._announcement_rows = announcement_rows
        self.statements: list[tuple[str, dict[str, Any]]] = []

    def execute(self, statement: Any, params: Any = None) -> _FakeResult:
        sql = str(statement)
        bound = dict(params or {})
        self.statements.append((sql, bound))
        if "g2b_demand_institutions" in sql:
            return _FakeResult([])
        if "FROM bid_announcements" in sql:
            if "bid_ntce_no IN" in sql:
                numbers = {value for key, value in bound.items() if key.startswith("no_")}
                rows = [row for row in self._announcement_rows if row.bid_ntce_no in numbers]
                return _FakeResult(rows)
            return _FakeResult(list(self._announcement_rows))
        return _FakeResult([])

    def execution_options(self, **_kwargs: Any) -> _FakeConnection:
        return self

    def __enter__(self) -> _FakeConnection:
        return self

    def __exit__(self, *exc_info: Any) -> bool:
        return False

    @property
    def announcement_statements(self) -> list[tuple[str, dict[str, Any]]]:
        return [item for item in self.statements if "FROM bid_announcements" in item[0]]


class _FakeEngine:
    def __init__(self, connection: _FakeConnection) -> None:
        self._connection = connection

    def connect(self) -> _FakeConnection:
        return self._connection


def _collect(
    monkeypatch: pytest.MonkeyPatch,
    announcements: list[Any],
    keys: list[tuple[str, str]],
) -> tuple[list[dict[str, Any]], _FakeConnection]:
    monkeypatch.setattr(script.coverage, "lookup_attachment_regimes", lambda db, keys: {})
    connection = _FakeConnection(announcements)
    records = script.collect_judgments(
        months=12,
        category="Servc",
        method_code="낙030001",
        today=date(2026, 11, 15),
        engine=_FakeEngine(connection),
        keys=keys,
    )
    return records, connection


def test_collect_judgments_splits_keys_into_index_chunks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    chunk_size = getattr(script, "KEY_CHUNK_SIZE", None)
    assert isinstance(chunk_size, int)
    assert chunk_size > 1

    announcements = [
        _FakeAnnouncement("N00001", "000"),
        _FakeAnnouncement(f"N{chunk_size:05d}", "000"),
    ]
    keys = [("N00001", "000")]
    keys.extend((f"K{index:05d}", "000") for index in range(chunk_size - 1))

    records_at_boundary, boundary_connection = _collect(monkeypatch, announcements, keys)
    boundary_statements = boundary_connection.announcement_statements

    assert len(boundary_statements) == 1
    assert [row["bid_ntce_no"] for row in records_at_boundary] == ["N00001"]

    over_boundary_keys = [*keys, ("K99999", "000")]
    records_over, over_connection = _collect(monkeypatch, announcements, over_boundary_keys)
    over_statements = over_connection.announcement_statements

    assert len(over_statements) == 2
    assert [row["bid_ntce_no"] for row in records_over] == ["N00001"]
    for sql, _params in over_statements:
        assert " AS announcements" not in sql
        assert "bid_ntce_no IN (" in sql
        assert " OR (bid_ntce_no =" not in sql


def test_collect_judgments_mixed_ord_keys_keep_existing_meaning(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    announcements = [
        _FakeAnnouncement("A1", "000"),
        _FakeAnnouncement("A1", "001"),
        _FakeAnnouncement("A1", "002"),
        _FakeAnnouncement("B1", "000"),
        _FakeAnnouncement("B1", "001"),
        _FakeAnnouncement("C1", "001"),
    ]
    keys = [("A1", ""), ("B1", "000"), ("C1", "002"), ("MISSING", "")]

    records, connection = _collect(monkeypatch, announcements, keys)

    assert [(row["bid_ntce_no"], row["bid_ntce_ord"]) for row in records] == [
        ("A1", "002"),
        ("B1", "000"),
    ]
    assert len(connection.announcement_statements) == 1


def test_collect_judgments_empty_keys_runs_no_announcement_query(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    announcements = [_FakeAnnouncement("A1", "000")]

    records, connection = _collect(monkeypatch, announcements, [])

    assert records == []
    assert connection.announcement_statements == []


def test_chunk_keys_boundaries() -> None:
    chunk_keys = getattr(script, "chunk_keys", None)
    assert callable(chunk_keys)

    keys = [
        ("A1", "000"),
        ("A1", "001"),
        ("B1", ""),
        ("C1", "000"),
        ("D1", "000"),
    ]
    assert chunk_keys([], chunk_size=2) == []
    assert chunk_keys(keys, chunk_size=5) == [keys]
    assert chunk_keys(keys, chunk_size=4) == [
        [("A1", "000"), ("A1", "001"), ("B1", ""), ("C1", "000")],
        [("D1", "000")],
    ]
    assert chunk_keys(keys, chunk_size=2) == [
        [("A1", "000"), ("A1", "001")],
        [("B1", ""), ("C1", "000")],
        [("D1", "000")],
    ]
    assert chunk_keys([("A1", "000"), ("A1", "000"), ("B1", "")], chunk_size=2) == [
        [("A1", "000"), ("B1", "")]
    ]
