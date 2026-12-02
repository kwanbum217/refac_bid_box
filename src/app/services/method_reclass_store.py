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

import logging
from collections.abc import Iterable, Mapping, Sequence
from typing import Any, NamedTuple
from weakref import WeakKeyDictionary

from sqlalchemy import func, inspect, select, tuple_
from sqlalchemy.dialects.mysql import insert as mysql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.engine import Connection
from sqlalchemy.orm import Session

from src.app.core.timeutil import utcnow
from src.app.models.method_reclass import (
    VERDICT_QUALIFICATION,
    VERDICTS,
    NoticeMethodReclassification,
)

logger = logging.getLogger(__name__)

# 조회 키. 첨부 판별 갈래와 같은 (공고번호, 차수, 업무구분) 튜플입니다.
ReclassKey = tuple[str, str, str]
LookupExecutor = Session | Connection


class MethodReclassification(NamedTuple):
    """공고 키 하나의 최신 재분류 판정과 그 판정이 인용한 규칙 키입니다.

    판정값만 필요하던 호출부는 `.verdict` 를 쓰고, 재분류 공고의 별표 고정이 필요한
    판별기는 `.rule_key` 를 함께 넘깁니다. 규칙 키가 없는 판정은 None 입니다.
    """

    verdict: str
    rule_key: str | None = None


def reclass_verdict_and_rule_key(
    value: MethodReclassification | str | None,
    rule_key: str | None = None,
) -> tuple[str | None, str | None]:
    """저장소 조회 값이나 문자열 판정값에서 판정과 인용 규칙 키를 꺼냅니다.

    판정값 문자열을 그대로 넘기는 기존 호출과 MethodReclassification 을 넘기는 새 호출을
    모두 받습니다. 명시한 rule_key 가 있으면 그 값을 우선합니다.
    """
    verdict = getattr(value, "verdict", value)
    key = rule_key if rule_key is not None else getattr(value, "rule_key", None)
    verdict_text = verdict if isinstance(verdict, str) else None
    key_text = key.strip() if isinstance(key, str) and key.strip() else None
    return verdict_text, key_text


# 공고번호 IN 조건이 지나치게 길어지지 않도록 한 번에 조회할 번호 수를 제한합니다.
LOOKUP_CHUNK_SIZE = 500

# 운영 DB 에 아직 테이블이 없을 수 있으므로 존재 여부를 프로세스 안에서 캐시합니다.
# 엔진 수명에 묶어 두어 엔진 식별자 재사용으로 다른 DB 의 판정을 물려받지 않게 합니다.
_TABLE_PRESENCE: WeakKeyDictionary[Any, bool] = WeakKeyDictionary()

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


def _reclass_key(bid_ntce_no: Any, bid_ntce_ord: Any, category: Any) -> ReclassKey:
    """공고 키를 첨부 판별 갈래와 같은 모양의 조회용 튜플로 맞춥니다."""
    return (
        str(bid_ntce_no or "").strip(),
        str(bid_ntce_ord or "").strip(),
        str(category or "").strip(),
    )


def _bind_engine(bind: Any) -> Any:
    return getattr(bind, "engine", None) or bind


def _table_present(db: LookupExecutor) -> bool:
    """판정 테이블 존재 여부를 엔진별로 캐시해 돌려줍니다.

    운영 DB 에는 아직 테이블이 없을 수 있습니다. 없는 상태에서 SELECT 를 보내면
    세션 트랜잭션이 실패 상태가 되어 이어지는 조회까지 막히므로, 먼저 존재를 확인하고
    없는 동안에는 조회 자체를 보내지 않습니다.
    """
    bind = db.get_bind() if isinstance(db, Session) else db
    engine = _bind_engine(bind)
    if engine in _TABLE_PRESENCE:
        return _TABLE_PRESENCE[engine]
    try:
        present = inspect(bind).has_table(NoticeMethodReclassification.__tablename__)
    except Exception:
        logger.warning("낙찰방법 재분류 테이블 존재 확인에 실패했습니다.", exc_info=True)
        return False
    _TABLE_PRESENCE[engine] = present
    return present


def lookup_method_reclassifications(
    db: LookupExecutor,
    keys: Iterable[ReclassKey],
) -> dict[ReclassKey, MethodReclassification]:
    """공고 키별 최신 판정 verdict 와 인용 규칙 키를 한 번에 돌려줍니다.

    키는 첨부 판별 갈래와 같은 (공고번호, 차수, 업무구분) 튜플입니다. 같은 키에 판정이
    여러 건이면 `latest_verdicts` 와 같은 순위 규칙(판정 시각 내림차순, 같으면 id 내림차순)
    으로 가장 최근 행의 verdict·rule_key 를 씁니다. 요청 키와 정확히 일치하는 행만 담고,
    없는 키는 결과에서 빠집니다. 판정 테이블이 없는 DB 에서는 예외 없이 빈 dict 입니다.
    """
    wanted = {_reclass_key(*key) for key in keys}
    wanted = {key for key in wanted if all(key)}
    if not wanted or not _table_present(db):
        return {}

    model = NoticeMethodReclassification
    numbers = sorted({key[0] for key in wanted})
    categories = sorted({key[2] for key in wanted})
    found: dict[ReclassKey, MethodReclassification] = {}
    for start in range(0, len(numbers), LOOKUP_CHUNK_SIZE):
        chunk = numbers[start : start + LOOKUP_CHUNK_SIZE]
        ranked = (
            select(
                model.bid_ntce_no.label("bid_ntce_no"),
                model.bid_ntce_ord.label("bid_ntce_ord"),
                model.category.label("category"),
                model.verdict.label("verdict"),
                model.rule_key.label("rule_key"),
                func.row_number()
                .over(
                    partition_by=(model.bid_ntce_no, model.bid_ntce_ord, model.category),
                    order_by=(model.judged_at.desc(), model.id.desc()),
                )
                .label("rn"),
            )
            .where(
                model.bid_ntce_no.in_(chunk),
                model.category.in_(categories),
            )
            .subquery()
        )
        stmt = select(
            ranked.c.bid_ntce_no,
            ranked.c.bid_ntce_ord,
            ranked.c.category,
            ranked.c.verdict,
            ranked.c.rule_key,
        ).where(ranked.c.rn == 1)
        for row in db.execute(stmt):
            key = _reclass_key(row.bid_ntce_no, row.bid_ntce_ord, row.category)
            if key in wanted:
                found[key] = MethodReclassification(row.verdict, row.rule_key)
    return found


def lookup_method_reclassification(
    db: LookupExecutor,
    bid_ntce_no: str | None,
    bid_ntce_ord: str | None,
    category: str | None,
) -> MethodReclassification | None:
    """같은 차수·업무구분의 최신 판정을 돌려줍니다. 행이 없으면 None 입니다."""
    key = _reclass_key(bid_ntce_no, bid_ntce_ord, category)
    if not all(key):
        return None
    return lookup_method_reclassifications(db, (key,)).get(key)


def lookup_method_reclassification_for_bid(
    db: LookupExecutor, bid: Any
) -> MethodReclassification | None:
    """공고 객체로 최신 재분류 판정을 조회하고, 실패는 None 으로 삼킵니다.

    재분류 판정은 계산을 바꾸는 보조 입력이므로, 조회 실패가 상세 분석 API 자체를
    깨뜨리지 않도록 기존 해석 경로로 되돌립니다.
    """
    try:
        return lookup_method_reclassification(
            db,
            bid_ntce_no=getattr(bid, "bid_ntce_no", None),
            bid_ntce_ord=getattr(bid, "bid_ntce_ord", None),
            category=getattr(bid, "category", None),
        )
    except Exception:
        logger.warning(
            "낙찰방법 재분류 조회에 실패해 재분류 없이 해석합니다: %s",
            getattr(bid, "bid_ntce_no", None),
            exc_info=True,
        )
        return None
