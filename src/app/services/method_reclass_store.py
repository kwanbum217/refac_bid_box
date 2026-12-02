"""
src/app/services/method_reclass_store.py

낙찰방법 재분류 판정의 저장·조회 계층.

판정 규칙은 이 모듈의 범위가 아닙니다. 규칙 엔진이 만든 행을 모아 upsert 하고,
공고별 최신 판정과 적격심사로 재분류된 공고 키를 돌려줍니다.

같은 (공고번호, 차수, 규칙 버전) 판정은 행을 늘리지 않고 마지막 판정으로
갱신합니다. 일괄 INSERT 에서 None 열이 빠져 MySQL 1054 가 나던 사고를 막기 위해
모든 행을 같은 열 집합으로 정규화한 뒤 넣습니다.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from sqlalchemy import func, select, tuple_
from sqlalchemy.dialects.mysql import insert as mysql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from src.app.core.timeutil import utcnow
from src.app.models.method_reclass import (
    VERDICT_QUALIFICATION,
    VERDICTS,
    NoticeMethodReclassification,
)

# 한 번에 넣는 행 수. MySQL max_allowed_packet 과 플레이스홀더 한도를 피합니다.
BATCH_ROWS = 500

# 충돌 키. 이 열들이 같으면 같은 판정으로 보고 갱신합니다.
UPSERT_KEY_COLUMNS = ("bid_ntce_no", "bid_ntce_ord", "rule_version")
REQUIRED_COLUMNS = (*UPSERT_KEY_COLUMNS, "category", "verdict")

# id 를 뺀 모든 열. 행마다 같은 열 집합을 채워 None 누락을 막습니다.
WRITABLE_COLUMNS = tuple(
    column.name for column in NoticeMethodReclassification.__table__.columns if column.name != "id"
)
UPDATE_COLUMNS = tuple(name for name in WRITABLE_COLUMNS if name not in UPSERT_KEY_COLUMNS)


def _normalize_row(row: Mapping[str, Any]) -> dict[str, Any]:
    """행을 모델의 전체 열 집합으로 정규화합니다."""
    missing = [name for name in REQUIRED_COLUMNS if row.get(name) in (None, "")]
    if missing:
        raise ValueError(f"필수 열이 없습니다: {', '.join(missing)}")

    verdict = row["verdict"]
    if verdict not in VERDICTS:
        raise ValueError(f"알 수 없는 판정입니다: {verdict}")

    normalized = {name: row.get(name) for name in WRITABLE_COLUMNS}
    if normalized["judged_at"] is None:
        normalized["judged_at"] = utcnow()
    return normalized


def upsert_reclassifications(db: Session, rows: Sequence[Mapping[str, Any]]) -> int:
    """판정 행을 (공고번호, 차수, 규칙 버전) 기준으로 넣거나 갱신합니다.

    같은 키가 한 번의 호출에 두 번 들어와도 마지막 행으로 갱신되며, 같은 입력을
    다시 넣어도 행이 늘지 않습니다. 처리한 행 수를 돌려줍니다.
    """
    if not rows:
        return 0

    payload = [_normalize_row(row) for row in rows]
    dialect = db.get_bind().dialect.name

    for start in range(0, len(payload), BATCH_ROWS):
        chunk = payload[start : start + BATCH_ROWS]
        if dialect in ("mysql", "mariadb"):
            mysql_stmt = mysql_insert(NoticeMethodReclassification).values(chunk)
            mysql_stmt = mysql_stmt.on_duplicate_key_update(
                **{name: mysql_stmt.inserted[name] for name in UPDATE_COLUMNS}
            )
            db.execute(mysql_stmt)
        else:
            sqlite_stmt = sqlite_insert(NoticeMethodReclassification).values(chunk)
            sqlite_stmt = sqlite_stmt.on_conflict_do_update(
                index_elements=list(UPSERT_KEY_COLUMNS),
                set_={name: sqlite_stmt.excluded[name] for name in UPDATE_COLUMNS},
            )
            db.execute(sqlite_stmt)

    db.commit()
    return len(payload)


def _latest_ranked_rows(
    db: Session,
    filters: Sequence[Any],
) -> Any:
    """공고별 가장 최근 판정만 rn=1 로 남긴 서브쿼리를 돌려줍니다."""
    model = NoticeMethodReclassification
    ranked = (
        select(
            model.id.label("id"),
            model.bid_ntce_no.label("bid_ntce_no"),
            model.bid_ntce_ord.label("bid_ntce_ord"),
            model.verdict.label("verdict"),
            func.row_number()
            .over(
                partition_by=(model.bid_ntce_no, model.bid_ntce_ord),
                order_by=(model.judged_at.desc(), model.id.desc()),
            )
            .label("rn"),
        )
        .where(*filters)
        .subquery()
    )
    return ranked


def latest_verdicts(
    db: Session, keys: Sequence[tuple[str, str]]
) -> dict[tuple[str, str], NoticeMethodReclassification]:
    """공고 키별로 judged_at 이 가장 늦은 판정 행을 돌려줍니다.

    같은 시각이면 id 가 큰 행(나중에 저장된 행)을 씁니다.
    """
    notice_keys = list(dict.fromkeys(keys))
    if not notice_keys:
        return {}

    model = NoticeMethodReclassification
    ranked = _latest_ranked_rows(
        db,
        [tuple_(model.bid_ntce_no, model.bid_ntce_ord).in_(notice_keys)],
    )
    stmt = select(model).join(ranked, model.id == ranked.c.id).where(ranked.c.rn == 1)
    rows = db.execute(stmt).scalars().all()
    return {(row.bid_ntce_no, row.bid_ntce_ord): row for row in rows}


def qualification_notice_keys(
    db: Session, category: str, rule_version: str | None = None
) -> list[tuple[str, str]]:
    """최신 판정이 적격심사(qualification)인 공고 키를 정렬해 돌려줍니다.

    rule_version 을 주면 그 규칙 버전의 판정만 봅니다. 한 공고를 나중에
    not_qualification 으로 다시 판정했다면 목록에서 빠집니다.
    """
    model = NoticeMethodReclassification
    filters: list[Any] = [model.category == category]
    if rule_version is not None:
        filters.append(model.rule_version == rule_version)

    ranked = _latest_ranked_rows(db, filters)
    stmt = (
        select(ranked.c.bid_ntce_no, ranked.c.bid_ntce_ord)
        .where(ranked.c.rn == 1, ranked.c.verdict == VERDICT_QUALIFICATION)
        .order_by(ranked.c.bid_ntce_no, ranked.c.bid_ntce_ord)
    )
    return [(row[0], row[1]) for row in db.execute(stmt)]
