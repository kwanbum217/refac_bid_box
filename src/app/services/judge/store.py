"""판정 저장소 계약과 승격 버전 조회 구현.

설계 정본 6.2절의 저장소 계약과 2-1단계의 승격 버전 조회를 구현한다. 새
테이블·컬럼·마이그레이션은 만들지 않고, 기존 섀도 행은 그대로 둔다.

`latest_rows`·`keys_by_verdict` 는 `version` 인자를 키워드 필수로 받는다. SQL
구현에서 값이 `None` 이면 버전 무관하게 `judged_at` 기준 최신 행을, 문자열이면
해당 버전의 행만 조회한다.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from sqlalchemy import func, select, tuple_
from sqlalchemy.engine import Connection
from sqlalchemy.orm import Session

ROW_KEY_FIELD = "key"
ROW_PARTITION_FIELD = "partition"
ROW_VERDICT_FIELD = "verdict"
REQUIRED_ROW_FIELDS = (ROW_PARTITION_FIELD, ROW_KEY_FIELD, ROW_VERDICT_FIELD)


class SqlAlchemyVerdictStore:
    """SQLAlchemy 판정 저장소의 버전 필터·최신 행 조회 구현.

    버전 필터와 최신 행 순위 계산을 한곳에 두어, 세부 저장소들이 같은 쿼리를
    중복 작성하지 않게 합니다. ``version``이 ``None``이면 버전과 무관하게 가장
    최근 행을, 문자열이면 해당 버전의 행만 조회합니다.
    """

    def __init__(
        self,
        model: Any,
        *,
        partition_columns: Sequence[str],
        order_columns: Sequence[str] = ("judged_at", "id"),
        version_column: str = "rule_version",
        verdict_column: str = "verdict",
        partition_column: str | None = None,
    ) -> None:
        self.model = model
        self.partition_columns = tuple(partition_columns)
        self.order_columns = tuple(order_columns)
        self.version_column = version_column
        self.verdict_column = verdict_column
        self.partition_column = partition_column

    def _ranked(self, db: Session | Connection, filters: Sequence[Any]) -> Any:
        model = self.model
        partition = tuple(getattr(model, name) for name in self.partition_columns)
        order = tuple(getattr(model, name).desc() for name in self.order_columns)
        partition_columns = [getattr(model, name).label(name) for name in self.partition_columns]
        return (
            select(
                *partition_columns,
                getattr(model, self.verdict_column).label("verdict"),
                model.id.label("id"),
                func.row_number().over(partition_by=partition, order_by=order).label("rn"),
            )
            .where(*filters)
            .subquery()
        )

    def latest_rows(
        self,
        db: Session | Connection,
        keys: Sequence[tuple[Any, ...]],
        *,
        version: str | None,
    ) -> Sequence[Any]:
        """키별 최신 행을 반환합니다. ``version``은 키워드 필수입니다."""
        if not keys:
            return ()
        model = self.model
        columns = tuple(getattr(model, name) for name in self.partition_columns)
        filters: list[Any] = [tuple_(*columns).in_(keys)]
        if version is not None:
            filters.append(getattr(model, self.version_column) == version)
        ranked = self._ranked(db, filters)
        stmt = select(model).join(ranked, model.id == ranked.c.id).where(ranked.c.rn == 1)
        return tuple(db.execute(stmt).scalars().all())

    def keys_by_verdict(
        self,
        db: Session | Connection,
        verdict: str,
        *,
        partition: str,
        version: str | None,
    ) -> Sequence[tuple[str, ...]]:
        """판정값이 같은 최신 행의 키를 반환합니다. ``version``은 키워드 필수입니다."""
        model = self.model
        filters: list[Any] = []
        if self.partition_column is not None:
            filters.append(getattr(model, self.partition_column) == partition)
        if version is not None:
            filters.append(getattr(model, self.version_column) == version)
        ranked = self._ranked(db, filters)
        columns = [ranked.c[name] for name in self.partition_columns]
        stmt = (
            select(*columns).where(ranked.c.rn == 1, ranked.c.verdict == verdict).order_by(*columns)
        )
        return tuple(tuple(row) for row in db.execute(stmt))


class InMemoryVerdictStore:
    """`VerdictStore` 계약의 메모리 구현 골격. 영속화는 하지 않습니다."""

    def __init__(self) -> None:
        self._rows: dict[tuple[str, str, str, str], dict[str, Any]] = {}

    def upsert(self, rows: Sequence[Mapping[str, Any]], *, version: str) -> int:
        written = 0
        for row in rows:
            missing = [name for name in REQUIRED_ROW_FIELDS if row.get(name) in (None, "")]
            if missing:
                raise ValueError(f"필수 열이 없습니다: {', '.join(missing)}")
            partition = str(row[ROW_PARTITION_FIELD])
            key = str(row[ROW_KEY_FIELD])
            stored = dict(row)
            stored[ROW_PARTITION_FIELD] = partition
            stored[ROW_KEY_FIELD] = key
            self._rows[(version, partition, key, str(row[ROW_VERDICT_FIELD]))] = stored
            written += 1
        return written

    def latest(
        self, keys: Sequence[tuple[str, str]], *, version: str | None
    ) -> Mapping[tuple[str, str], Mapping[str, Any]]:
        latest: dict[tuple[str, str], Mapping[str, Any]] = {}
        for partition, key in keys:
            matches = [
                (row_version, row)
                for (row_version, row_partition, row_key, _verdict), row in self._rows.items()
                if row_partition == partition
                and row_key == key
                and (version is None or row_version == version)
            ]
            if not matches:
                continue
            latest[(partition, key)] = max(matches, key=lambda item: item[0])[1]
        return latest

    def keys_by_verdict(
        self, verdict: str, *, partition: str, version: str | None
    ) -> Sequence[tuple[str, str]]:
        keys = {
            (row_partition, row_key)
            for (row_version, row_partition, row_key, row_verdict) in self._rows
            if row_partition == partition
            and row_verdict == verdict
            and (version is None or row_version == version)
        }
        return sorted(keys)


__all__ = ["InMemoryVerdictStore", "SqlAlchemyVerdictStore"]
