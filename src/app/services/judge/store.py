"""판정 저장소 계약의 골격 구현.

설계 정본 6.2절에 따라 이 단계에서는 승격 버전 기준 조회 계약만 구현합니다.
새 테이블·컬럼·마이그레이션은 만들지 않고, 기존 생산 호출부
(`method_reclass_store.py`, `copilot.risk_findings.py`)도 바꾸지 않습니다.
버전 필터 전환은 2-1단계에서 합니다.

`latest`·`keys_by_verdict` 는 `version` 인자를 키워드 필수로 받습니다. 값이
`None` 이면 같은 키의 행 중 버전 문자열이 가장 큰 행을 씁니다.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

ROW_KEY_FIELD = "key"
ROW_PARTITION_FIELD = "partition"
ROW_VERDICT_FIELD = "verdict"
REQUIRED_ROW_FIELDS = (ROW_PARTITION_FIELD, ROW_KEY_FIELD, ROW_VERDICT_FIELD)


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


__all__ = ["InMemoryVerdictStore"]
