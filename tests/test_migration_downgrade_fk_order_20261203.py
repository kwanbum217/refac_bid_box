"""
tests/test_migration_downgrade_fk_order_20261203.py

MySQL 8 에서 error 1553 으로 막히는 downgrade 인덱스 삭제 순서를 전수로 검사한다.

MySQL 은 외래 키가 쓰는 인덱스를 `drop_index` 로 지우면
`Cannot drop index ...: needed in a foreign key constraint`(1553) 로 거부한다.
`drop_table` 은 자기 인덱스를 함께 지우므로, 같은 downgrade 에서 곧 지울
테이블의 인덱스를 먼저 지울 이유가 없다. SQLite 는 이 순서를 문제 삼지 않아
기존 시험이 결함을 가렸다.

검사 방식은 실제 DB 를 쓰지 않는다. 리비전 모듈의 `op` 를 호출 순서만 기록하는
가짜 객체로 바꾸고, DB 를 조회하는 `_existing_*`/`_has_index` 헬퍼는 "모두 있다"로
치환한 뒤 `downgrade()` 를 직접 호출한다.
"""

from __future__ import annotations

import contextlib
import importlib.util
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa

PROJECT_ROOT = Path(__file__).resolve().parents[1]
VERSIONS_DIR = PROJECT_ROOT / "migrations" / "versions"

# C1 리뷰(2026-12-03)가 MySQL 8 에서 1553 을 실측한 리비전.
MEASURED_REVISION = "e2f3a4b5c6d7"
MEASURED_TABLE = "copilot_usage_events"
MEASURED_INDEXES = (
    "ix_copilot_usage_events_user_created",
    "ix_copilot_usage_events_notice",
)

REVISION_FILE = re.compile(r"^(?P<rev>[0-9a-z]{12})_.*\.py$")


class _AllExisting(set[str]):
    """DB 조회 헬퍼 대역. 어떤 이름을 물어도 '있다'로 답한다."""

    def __contains__(self, item: object) -> bool:
        return True


class _CallRecorder:
    """alembic `op` 대역. 호출 이름과 인자만 순서대로 기록한다."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []

    def __getattr__(self, name: str) -> Any:
        def record(*args: Any, **kwargs: Any) -> None:
            self.calls.append((name, args, kwargs))

        return record


def _load_revision(path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(f"downgrade_order_{path.stem}", path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _record_downgrade(module: Any) -> _CallRecorder:
    recorder = _CallRecorder()
    module.op = recorder
    for name in dir(module):
        if name.startswith("_existing"):
            setattr(module, name, lambda *args, **kwargs: _AllExisting())
        elif name == "_has_index":
            setattr(module, name, lambda *args, **kwargs: True)
    module.downgrade()
    return recorder


def _record_upgrade(module: Any) -> _CallRecorder:
    recorder = _CallRecorder()
    module.op = recorder
    for name in dir(module):
        if name.startswith("_existing"):
            # upgrade 는 "아무것도 없다"로 두어야 생성 호출이 모두 기록된다.
            setattr(module, name, lambda *args, **kwargs: set())
    # 방언 전용 변경처럼 대역으로 끝까지 돌지 않는 리비전은 기록분만 쓴다.
    with contextlib.suppress(Exception):
        module.upgrade()
    return recorder


def _dropped_tables(calls: list[tuple[str, tuple[Any, ...], dict[str, Any]]]) -> set[str]:
    return {args[0] for name, args, _ in calls if name == "drop_table" and args}


def _index_table(name: str, args: tuple[Any, ...], kwargs: dict[str, Any]) -> str | None:
    table = kwargs.get("table_name")
    if table is None and len(args) > 1:
        table = args[1]
    return table


def _index_name(args: tuple[Any, ...], kwargs: dict[str, Any]) -> str | None:
    name = kwargs.get("index_name")
    if name is None and args:
        name = args[0]
    return name


def _index_columns_by_table(
    upgrade_calls: list[tuple[str, tuple[Any, ...], dict[str, Any]]],
) -> dict[tuple[str, str], list[str]]:
    columns: dict[tuple[str, str], list[str]] = {}
    for name, args, kwargs in upgrade_calls:
        if name != "create_index" or not args:
            continue
        table = kwargs.get("table_name")
        if table is None and len(args) > 1:
            table = args[1]
        index_columns = kwargs.get("columns")
        if index_columns is None and len(args) > 2:
            index_columns = args[2]
        if table is None or index_columns is None:
            continue
        columns[(table, args[0])] = [str(column) for column in index_columns]
    return columns


def _fk_columns_by_table(
    upgrade_calls: list[tuple[str, tuple[Any, ...], dict[str, Any]]],
) -> dict[str, set[str]]:
    columns: dict[str, set[str]] = {}
    for name, args, _ in upgrade_calls:
        if name != "create_table" or not args:
            continue
        table = args[0]
        for item in args[1:]:
            if isinstance(item, sa.ForeignKeyConstraint):
                columns.setdefault(table, set()).update(column.name for column in item.columns)
    return columns


def _revision_modules() -> Iterator[tuple[str, Any]]:
    for path in sorted(VERSIONS_DIR.glob("*.py")):
        match = REVISION_FILE.match(path.name)
        if match is None:
            continue
        yield match.group("rev"), _load_revision(path)


def test_downgrade_does_not_drop_index_of_table_it_drops() -> None:
    """모든 downgrade 는 곧 지울 테이블의 인덱스를 먼저 지우지 않는다."""
    violations: list[str] = []
    checked = 0

    for revision, module in _revision_modules():
        if not hasattr(module, "downgrade"):
            continue
        recorder = _record_downgrade(module)
        checked += 1
        dropped = _dropped_tables(recorder.calls)
        for name, args, kwargs in recorder.calls:
            if name != "drop_index":
                continue
            table = _index_table(name, args, kwargs)
            if table in dropped:
                violations.append(f"{revision}:{table}:{_index_name(args, kwargs)}")

    assert checked >= 30, f"검사한 downgrade 가 너무 적습니다: {checked}"
    assert violations == [], "drop_index 뒤 drop_table 순서가 남아 있습니다: " + ", ".join(
        violations
    )


def test_retained_table_index_drop_drops_covering_fk_constraint_first() -> None:
    """테이블을 남기는 downgrade 는 그 인덱스를 쓰는 외래 키를 먼저 뗀다."""
    violations: list[str] = []

    for revision, module in _revision_modules():
        if not hasattr(module, "downgrade"):
            continue
        upgrade_calls = _record_upgrade(module).calls
        fk_columns = _fk_columns_by_table(upgrade_calls)
        index_columns = _index_columns_by_table(upgrade_calls)

        recorder = _record_downgrade(module)
        dropped = _dropped_tables(recorder.calls)
        released: set[str] = set()

        for name, args, kwargs in recorder.calls:
            if name == "drop_constraint":
                table = kwargs.get("table_name")
                if table is None and len(args) > 1:
                    table = args[1]
                if table is not None:
                    released.add(table)
            if name != "drop_index":
                continue
            table = _index_table(name, args, kwargs)
            if table is None or table in dropped:
                continue
            leading = (index_columns.get((table, _index_name(args, kwargs) or "")) or [None])[0]
            if leading is None or leading not in fk_columns.get(table, set()):
                continue
            if table not in released:
                violations.append(f"{revision}:{table}:{leading}")

    assert violations == [], "외래 키가 쓰는 인덱스를 먼저 지웁니다: " + ", ".join(violations)


def test_measured_revision_drops_indexes_with_their_table() -> None:
    """C1 이 1553 을 실측한 리비전은 인덱스를 따로 지우지 않고 테이블과 함께 지운다."""
    module = _load_revision(VERSIONS_DIR / f"{MEASURED_REVISION}_add_copilot_stage2_tables.py")

    upgrade_calls = _record_upgrade(module).calls
    created = {args[0] for name, args, _ in upgrade_calls if name == "create_index" and args}
    assert set(MEASURED_INDEXES) <= created, "upgrade 의 인덱스 생성이 사라졌습니다"

    calls = _record_downgrade(module).calls
    assert ("drop_table", (MEASURED_TABLE,), {}) in calls
    dropped_indexes = [
        _index_name(args, kwargs)
        for name, args, kwargs in calls
        if name == "drop_index" and _index_table(name, args, kwargs) == MEASURED_TABLE
    ]
    assert dropped_indexes == [], f"{MEASURED_TABLE} 인덱스를 먼저 지웁니다: {dropped_indexes}"


def test_every_revision_downgrade_runs_without_db() -> None:
    """DB 조회 헬퍼를 대역으로 바꾸면 모든 리비전의 downgrade 가 실행된다."""
    failures: list[str] = []

    for revision, module in _revision_modules():
        if not hasattr(module, "downgrade"):
            continue
        try:
            _record_downgrade(module)
        except Exception as exc:
            failures.append(f"{revision}:{type(exc).__name__}")

    assert failures == [], "downgrade 실행 실패: " + ", ".join(failures)


@pytest.mark.parametrize("revision", [MEASURED_REVISION])
def test_measured_revision_is_present(revision: str) -> None:
    """실측 리비전 파일이 사라지지 않았는지 확인한다."""
    assert list(VERSIONS_DIR.glob(f"{revision}_*.py"))
