"""
tests/test_method_reclass_store_20261203.py

낙찰방법 재분류 판정 테이블·저장 함수 계약 검증.

SQLite 인메모리 DB 와 정적 파일 검사만 씁니다. 운영 DB·Docker 에 접속하지
않습니다. 새 모듈 import 는 기준 코드에서 수집 오류가 아니라 단언 실패가 되도록
시험 함수 안에서 합니다.
"""

from __future__ import annotations

import importlib
import importlib.util
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy import create_engine
from sqlalchemy.dialects import mysql
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

PROJECT_ROOT = Path(__file__).resolve().parents[1]
MODEL_MODULE = "src.app.models.method_reclass"
STORE_MODULE = "src.app.services.method_reclass_store"
TABLE = "notice_method_reclassifications"
REVISION = "b3c4d5e6f7a8"
PREVIOUS_REVISION = "e5f6a7b8c9d0"
REVISION_PATH = (
    PROJECT_ROOT / "migrations" / "versions" / f"{REVISION}_add_notice_method_reclassifications.py"
)

EXPECTED_COLUMNS = (
    "id",
    "bid_ntce_no",
    "bid_ntce_ord",
    "category",
    "source_method_code",
    "verdict",
    "standard_name",
    "standard_issuer",
    "standard_ref",
    "rule_key",
    "pass_score",
    "file_id",
    "location",
    "quote",
    "rule_version",
    "judged_at",
)
EXPECTED_INDEXES = {
    "ix_notice_method_reclassifications_verdict_category": ("verdict", "category"),
    "ix_notice_method_reclassifications_notice": ("bid_ntce_no", "bid_ntce_ord"),
}
EXPECTED_UNIQUE = ("bid_ntce_no", "bid_ntce_ord", "rule_version")


def _import_model() -> Any:
    try:
        return importlib.import_module(MODEL_MODULE)
    except ImportError:
        pytest.fail("재분류 판정 모델 모듈이 없습니다")


def _import_store() -> Any:
    try:
        return importlib.import_module(STORE_MODULE)
    except ImportError:
        pytest.fail("재분류 판정 저장 모듈이 없습니다")


def _load_revision() -> Any:
    assert REVISION_PATH.exists(), f"리비전 파일이 없습니다: {REVISION_PATH.name}"
    spec = importlib.util.spec_from_file_location(f"migration_{REVISION}", REVISION_PATH)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _engine() -> Engine:
    from src.app.models.attachments import BidAttachmentFile

    model = _import_model().NoticeMethodReclassification
    engine = create_engine("sqlite:///:memory:")
    BidAttachmentFile.__table__.create(engine)
    model.__table__.create(engine)
    return engine


def _row(**overrides: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "bid_ntce_no": "R26BK01506722",
        "bid_ntce_ord": "000",
        "category": "servc",
        "source_method_code": "02",
        "verdict": "qualification",
        "standard_name": "용역 적격심사 세부기준",
        "standard_issuer": "기획재정부",
        "standard_ref": "별표 2",
        "rule_key": "servc_quant_pass_85",
        "pass_score": Decimal("85.00"),
        "file_id": None,
        "location": "p.3",
        "quote": "정량평가 배점 합계 85점 이상이면 적격으로 본다.",
        "rule_version": "v1",
        "judged_at": datetime(2026, 12, 1, 9, 0, 0),
    }
    row.update(overrides)
    return row


def _all_rows(engine: Engine) -> list[Any]:
    model = _import_model().NoticeMethodReclassification
    with Session(engine) as session:
        return list(
            session.execute(sa.select(model).order_by(model.bid_ntce_no, model.rule_version))
            .scalars()
            .all()
        )


def test_upsert_inserts_rows_and_preserves_none_columns() -> None:
    """여러 행을 넣을 때 None 열이 누락되지 않고 그대로 저장된다."""
    store = _import_store()
    engine = _engine()
    try:
        session = Session(engine)
        saved = store.upsert_reclassifications(
            session,
            [
                _row(),
                _row(
                    bid_ntce_no="R26BK01506723",
                    source_method_code=None,
                    standard_name=None,
                    standard_issuer=None,
                    standard_ref=None,
                    rule_key=None,
                    pass_score=None,
                    file_id=None,
                    location=None,
                    quote=None,
                    verdict="undetermined",
                ),
            ],
        )
        session.close()

        rows = _all_rows(engine)
        assert saved == 2
        assert len(rows) == 2
        minimal = next(row for row in rows if row.bid_ntce_no == "R26BK01506723")
        assert minimal.source_method_code is None
        assert minimal.standard_name is None
        assert minimal.standard_issuer is None
        assert minimal.standard_ref is None
        assert minimal.rule_key is None
        assert minimal.pass_score is None
        assert minimal.file_id is None
        assert minimal.location is None
        assert minimal.quote is None
        assert minimal.verdict == "undetermined"
    finally:
        engine.dispose()


def test_upsert_updates_same_key_without_duplicating_rows() -> None:
    """같은 키를 다시 넣으면 행이 늘지 않고 마지막 판정으로 갱신된다."""
    store = _import_store()
    engine = _engine()
    try:
        session = Session(engine)
        store.upsert_reclassifications(session, [_row()])
        saved = store.upsert_reclassifications(
            session,
            [
                _row(
                    verdict="not_qualification",
                    pass_score=Decimal("90.00"),
                    file_id=None,
                    judged_at=datetime(2026, 12, 2, 9, 0, 0),
                    rule_key=None,
                    quote="정량평가 기준이 없다.",
                ),
                _row(
                    bid_ntce_no="R26BK01506724",
                    verdict="qualification",
                    judged_at=datetime(2026, 12, 2, 10, 0, 0),
                ),
            ],
        )
        session.close()

        rows = _all_rows(engine)
        assert saved == 2
        assert len(rows) == 2
        updated = next(
            row
            for row in rows
            if (row.bid_ntce_no, row.bid_ntce_ord, row.rule_version)
            == ("R26BK01506722", "000", "v1")
        )
        assert updated.verdict == "not_qualification"
        assert Decimal(updated.pass_score) == Decimal("90.00")
        assert updated.rule_key is None
        assert updated.quote == "정량평가 기준이 없다."
        assert updated.judged_at == datetime(2026, 12, 2, 9, 0, 0)
    finally:
        engine.dispose()


def test_upsert_duplicate_key_in_one_batch_keeps_one_row() -> None:
    """한 번의 호출에 같은 키가 두 번 들어와도 마지막 행 하나만 남는다."""
    store = _import_store()
    engine = _engine()
    try:
        session = Session(engine)
        saved = store.upsert_reclassifications(
            session,
            [
                _row(verdict="not_qualification"),
                _row(verdict="qualification", judged_at=datetime(2026, 12, 3, 9, 0, 0)),
            ],
        )
        session.close()

        rows = _all_rows(engine)
        assert saved == 2
        assert len(rows) == 1
        assert rows[0].verdict == "qualification"
        assert rows[0].judged_at == datetime(2026, 12, 3, 9, 0, 0)
    finally:
        engine.dispose()


def test_unique_constraint_rejects_direct_duplicate() -> None:
    """(공고번호, 차수, 규칙 버전) 유일 제약이 직접 중복 삽입을 거부한다."""
    model = _import_model().NoticeMethodReclassification
    engine = _engine()
    try:
        insert = sa.insert(model.__table__).values(**_row())
        with engine.begin() as connection:
            connection.execute(insert)
        with pytest.raises(IntegrityError), engine.begin() as connection:
            connection.execute(insert)
    finally:
        engine.dispose()


def test_upsert_applies_judged_at_default_and_rejects_bad_input() -> None:
    """judged_at 이 없으면 채우고, 필수 열 누락·알 수 없는 판정은 거부한다."""
    store = _import_store()
    engine = _engine()
    try:
        session = Session(engine)
        row = _row()
        row.pop("judged_at")
        store.upsert_reclassifications(session, [row])
        session.close()

        rows = _all_rows(engine)
        assert len(rows) == 1
        assert rows[0].judged_at is not None

        session = Session(engine)
        with pytest.raises(ValueError, match="필수 열"):
            store.upsert_reclassifications(session, [{"bid_ntce_no": "R26BK01506725"}])
        with pytest.raises(ValueError, match="알 수 없는 판정"):
            store.upsert_reclassifications(
                session, [_row(bid_ntce_no="R26BK01506726", verdict="maybe")]
            )
        session.close()
    finally:
        engine.dispose()


def test_latest_verdicts_returns_most_recent_row_per_notice() -> None:
    """공고별로 judged_at 이 가장 늦은 판정을 돌려준다."""
    store = _import_store()
    engine = _engine()
    try:
        session = Session(engine)
        store.upsert_reclassifications(
            session,
            [
                _row(rule_version="v1", verdict="not_qualification"),
                _row(
                    rule_version="v2",
                    verdict="qualification",
                    judged_at=datetime(2026, 12, 2, 9, 0, 0),
                ),
                _row(
                    bid_ntce_no="R26BK01506723",
                    verdict="not_qualification",
                    judged_at=datetime(2026, 12, 1, 9, 0, 0),
                ),
                _row(
                    bid_ntce_no="R26BK01506724",
                    verdict="undetermined",
                    judged_at=datetime(2026, 12, 3, 9, 0, 0),
                ),
            ],
        )
        latest = store.latest_verdicts(
            session,
            [
                ("R26BK01506722", "000"),
                ("R26BK01506723", "000"),
                ("R26BK01506724", "000"),
                ("R26BK01506722", "000"),
                ("R26BK01509999", "000"),
            ],
        )
        session.close()

        assert set(latest) == {
            ("R26BK01506722", "000"),
            ("R26BK01506723", "000"),
            ("R26BK01506724", "000"),
        }
        assert latest[("R26BK01506722", "000")].rule_version == "v2"
        assert latest[("R26BK01506722", "000")].verdict == "qualification"
        assert latest[("R26BK01506723", "000")].verdict == "not_qualification"
        assert latest[("R26BK01506724", "000")].verdict == "undetermined"
    finally:
        engine.dispose()


def test_latest_verdicts_prefers_later_id_on_same_judged_at() -> None:
    """judged_at 이 같으면 나중에 저장된 행(id 가 큰 행)을 쓴다."""
    store = _import_store()
    engine = _engine()
    try:
        session = Session(engine)
        store.upsert_reclassifications(
            session,
            [
                _row(rule_version="v1", verdict="not_qualification"),
                _row(rule_version="v2", verdict="qualification"),
            ],
        )
        latest = store.latest_verdicts(session, [("R26BK01506722", "000")])
        session.close()

        assert latest[("R26BK01506722", "000")].rule_version == "v2"
    finally:
        engine.dispose()


def test_qualification_notice_keys_uses_latest_verdict() -> None:
    """최신 판정이 적격심사인 공고만 업무 구분별로 돌려준다."""
    store = _import_store()
    engine = _engine()
    try:
        session = Session(engine)
        store.upsert_reclassifications(
            session,
            [
                _row(bid_ntce_no="R26BK01506722", verdict="qualification"),
                _row(
                    bid_ntce_no="R26BK01506723",
                    verdict="qualification",
                    rule_version="v1",
                    judged_at=datetime(2026, 12, 1, 10, 0, 0),
                ),
                _row(
                    bid_ntce_no="R26BK01506723",
                    verdict="not_qualification",
                    rule_version="v2",
                    judged_at=datetime(2026, 12, 2, 10, 0, 0),
                ),
                _row(
                    bid_ntce_no="R26BK01506724",
                    verdict="qualification",
                    category="cnst",
                ),
                _row(
                    bid_ntce_no="R26BK01506725",
                    verdict="undetermined",
                    rule_version="v1",
                ),
            ],
        )
        keys = store.qualification_notice_keys(session, "servc")
        v1_keys = store.qualification_notice_keys(session, "servc", rule_version="v1")
        session.close()

        assert keys == [("R26BK01506722", "000")]
        assert v1_keys == [("R26BK01506722", "000"), ("R26BK01506723", "000")]
    finally:
        engine.dispose()


def test_model_contract_matches_capsule() -> None:
    """모델의 열·제약·인덱스·콜레이션이 사양과 일치한다."""
    model = _import_model().NoticeMethodReclassification
    table = model.__table__

    assert model.__tablename__ == TABLE
    assert tuple(table.columns.keys()) == EXPECTED_COLUMNS
    assert tuple(table.primary_key.columns.keys()) == ("id",)

    for column in table.columns:
        assert column.comment, f"{column.name} 한국어 comment 누락"

    nullable = {column.name: column.nullable for column in table.columns}
    for name in (
        "bid_ntce_no",
        "bid_ntce_ord",
        "category",
        "verdict",
        "rule_version",
        "judged_at",
    ):
        assert nullable[name] is False, f"{name} 은 NOT NULL 이어야 합니다"
    for name in (
        "source_method_code",
        "standard_name",
        "standard_issuer",
        "standard_ref",
        "rule_key",
        "pass_score",
        "file_id",
        "location",
        "quote",
    ):
        assert nullable[name] is True, f"{name} 은 NULL 허용이어야 합니다"

    uniques = {
        constraint.name: tuple(column.name for column in constraint.columns)
        for constraint in table.constraints
        if isinstance(constraint, sa.UniqueConstraint)
    }
    assert uniques == {"uq_notice_method_reclassifications_key": EXPECTED_UNIQUE}

    indexes = {
        index.name: tuple(column.name for column in index.columns) for index in table.indexes
    }
    assert indexes == EXPECTED_INDEXES

    foreign_keys = list(table.foreign_keys)
    assert len(foreign_keys) == 1
    foreign_key = foreign_keys[0]
    assert foreign_key.parent.name == "file_id"
    assert foreign_key.target_fullname == "bid_attachment_files.id"
    assert foreign_key.ondelete == "SET NULL"
    assert foreign_key.constraint.name == "fk_notice_method_reclassifications_file_id"

    assert str(table.c.pass_score.type.compile(dialect=mysql.dialect())) == "NUMERIC(6, 2)"
    assert str(table.c.quote.type.compile(dialect=mysql.dialect())) == "TEXT"


def test_model_ddl_uses_utf8mb4_unicode_ci() -> None:
    """신규 테이블 MySQL DDL 이 utf8mb4 / utf8mb4_unicode_ci 를 명시한다."""
    model = _import_model().NoticeMethodReclassification
    ddl = str(sa.schema.CreateTable(model.__table__).compile(dialect=mysql.dialect()))
    assert "CHARSET=utf8mb4" in ddl
    assert "COLLATE utf8mb4_unicode_ci" in ddl


def test_revision_creates_only_this_table_with_matching_columns() -> None:
    """리비전이 이 테이블만 만들고 모델과 열·타입·널 허용이 일치한다."""
    migration = _load_revision()
    model = _import_model().NoticeMethodReclassification

    assert migration.revision == REVISION
    assert migration.down_revision == PREVIOUS_REVISION

    created: dict[str, list[sa.Column]] = {}
    options: dict[str, dict[str, Any]] = {}
    table_constraints: dict[str, list[sa.Constraint]] = {}
    indexes: list[tuple[str, str, tuple[str, ...]]] = []

    def fake_create_table(name: str, *columns: Any, **table_options: Any) -> None:
        created[name] = [column for column in columns if isinstance(column, sa.Column)]
        table_constraints[name] = [item for item in columns if isinstance(item, sa.Constraint)]
        options[name] = table_options

    def fake_create_index(name: str, table_name: str, columns_: list[str], **kwargs: Any) -> None:
        assert table_name == TABLE
        indexes.append((name, table_name, tuple(columns_)))

    migration.op = SimpleNamespace(
        create_table=fake_create_table,
        create_index=fake_create_index,
    )
    migration._existing_tables = lambda: set()
    migration.upgrade()

    assert set(created) == {TABLE}
    assert options[TABLE]["mysql_charset"] == "utf8mb4"
    assert options[TABLE]["mysql_collate"] == "utf8mb4_unicode_ci"
    assert [column.name for column in created[TABLE]] == list(EXPECTED_COLUMNS)
    assert {name: columns_ for name, _, columns_ in indexes} == EXPECTED_INDEXES

    model_columns = model.__table__.columns
    for column in created[TABLE]:
        model_column = model_columns[column.name]
        assert str(column.type.compile(dialect=mysql.dialect())) == str(
            model_column.type.compile(dialect=mysql.dialect())
        ), f"{column.name} 타입 불일치"
        assert column.nullable == model_column.nullable, f"{column.name} 널 불일치"

    unique_names = {
        constraint.name
        for constraint in table_constraints[TABLE]
        if isinstance(constraint, sa.UniqueConstraint)
    }
    assert "uq_notice_method_reclassifications_key" in unique_names


def test_revision_upgrade_is_idempotent_and_downgrade_drops_only_this_table() -> None:
    """같은 리비전을 두 번 올려도 한 번만 만들고, downgrade 는 이 테이블만 지운다."""
    migration = _load_revision()
    calls: list[tuple[Any, ...]] = []
    created: dict[str, int] = {}
    existing: set[str] = set()

    def fake_create_table(name: str, *columns: Any, **table_options: Any) -> None:
        created[name] = created.get(name, 0) + 1
        existing.add(name)
        calls.append(("create_table", name))

    def fake_create_index(name: str, table_name: str, columns_: list[str], **kwargs: Any) -> None:
        calls.append(("create_index", name, table_name))

    def fake_drop_index(name: str, table_name: str) -> None:
        calls.append(("drop_index", name, table_name))

    def fake_drop_table(name: str) -> None:
        calls.append(("drop_table", name))

    migration.op = SimpleNamespace(
        create_table=fake_create_table,
        create_index=fake_create_index,
        drop_index=fake_drop_index,
        drop_table=fake_drop_table,
    )
    migration._existing_tables = lambda: set(existing)
    migration.upgrade()
    migration.upgrade()
    assert created == {TABLE: 1}

    migration._existing_tables = lambda: {TABLE}
    migration._existing_indexes = lambda: set(EXPECTED_INDEXES)
    migration.downgrade()

    assert ("drop_table", TABLE) in calls
    dropped_tables = [name for kind, *rest in calls if kind == "drop_table" for name in rest]
    assert dropped_tables == [TABLE]
    touched_tables = {rest[-1] for kind, *rest in calls if kind in {"create_index", "drop_index"}}
    assert touched_tables <= {TABLE}
    assert not any(kind in {"alter_column", "drop_column"} for kind, *_ in calls)


def test_revision_does_not_reference_other_tables() -> None:
    """리비전의 op 호출이 이 테이블 밖의 테이블을 바꾸지 않는다."""
    source = REVISION_PATH.read_text(encoding="utf-8")

    for forbidden in ("op.alter_column", "op.drop_column"):
        assert forbidden not in source, f"{forbidden} 호출이 있습니다"
    assert source.count("op.create_table(") == 1
    assert source.count("op.drop_table(") == 1
    assert '"bid_attachment_files.id"' in source


def test_store_module_exports_contract() -> None:
    """저장 모듈이 사양의 세 함수를 공개한다."""
    store = _import_store()
    assert callable(store.upsert_reclassifications)
    assert callable(store.latest_verdicts)
    assert callable(store.qualification_notice_keys)
