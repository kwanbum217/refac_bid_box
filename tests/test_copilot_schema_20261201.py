"""
tests/test_copilot_schema_20261201.py

AI 입찰 코파일럿 2~4단계 신규 테이블 15개와 크레딧 원장 1개의 모델·마이그레이션 계약 검증.

SQLite(임시 파일)와 인메모리 SQLite 만 씁니다. 운영 DB·Redis·Docker 를 쓰지
않습니다.

| 단계 | 리비전 | 테이블 |
| --- | --- | --- |
| 2 | e2f3a4b5c6d7 | copilot_usage_events, copilot_plans, account_copilot_entitlements, copilot_usage_ledger, account_held_licenses, account_performance_records |
| 3 | e3f4a5b6c7d8 | bid_attachment_files, bid_attachment_texts, bid_risk_findings |
| 4 | e5f6a7b8c9d0 | account_business_identities, g2b_sanctions, account_win_records, copilot_plan_prices, organizations, organization_members |
| 크레딧 | f1a2b3c4d5e6 | billing_credit_ledger |
| 기초금액 | a2b3c4d5e6f7 | bid_basis_amounts |

기준선 리비전(0001_django_baseline)은 MySQL 전용 타입을 써서 SQLite 로 그대로
올릴 수 없습니다. 그래서 기존 테이블은 ORM 메타데이터로 만들고 직전 head 를
스탬프한 뒤 신규 리비전만 적용합니다(tests/test_signup_company_profile.py 와
같은 방식).
"""

from __future__ import annotations

import importlib
import importlib.util
import io
import logging
from contextlib import redirect_stdout
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.dialects import mysql
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError

from src.app.core.config import settings
from src.app.core.db import Base

PROJECT_ROOT = Path(__file__).resolve().parents[1]
BASE_REVISION = "c9d0e1f2a3b4"
STAGE2_REVISION = "e2f3a4b5c6d7"
STAGE3_REVISION = "e3f4a5b6c7d8"
STAGE4_REVISION = "e5f6a7b8c9d0"
METHOD_RECLASS_REVISION = "b3c4d5e6f7a8"
BILLING_CREDIT_REVISION = "f1a2b3c4d5e6"
BILLING_CREDIT_TABLE = "billing_credit_ledger"
BASIS_AMOUNT_REVISION = "a2b3c4d5e6f7"
BASIS_AMOUNT_TABLE = "bid_basis_amounts"
BASIS_AMOUNT_TABLES = ("bid_basis_amounts",)
BILLING_CREDIT_INDEXES = (
    "ix_billing_credit_ledger_user_created",
    "ix_billing_credit_ledger_notice",
)

STAGE2_TABLES = (
    "copilot_usage_events",
    "copilot_plans",
    "account_copilot_entitlements",
    "copilot_usage_ledger",
    "account_held_licenses",
    "account_performance_records",
)
STAGE3_TABLES = (
    "bid_attachment_files",
    "bid_attachment_texts",
    "bid_risk_findings",
)
STAGE4_TABLES = (
    "account_business_identities",
    "g2b_sanctions",
    "account_win_records",
    "copilot_plan_prices",
    "organizations",
    "organization_members",
)
BILLING_CREDIT_TABLES = ("billing_credit_ledger",)
NEW_TABLES = (
    STAGE2_TABLES + STAGE3_TABLES + STAGE4_TABLES + BILLING_CREDIT_TABLES + BASIS_AMOUNT_TABLES
)

NEW_MODEL_CLASSES = {
    "copilot_usage_events": ("src.app.models.copilot", "CopilotUsageEvent"),
    "copilot_plans": ("src.app.models.copilot", "CopilotPlan"),
    "account_copilot_entitlements": (
        "src.app.models.copilot",
        "AccountCopilotEntitlement",
    ),
    "copilot_usage_ledger": ("src.app.models.copilot", "CopilotUsageLedger"),
    "account_held_licenses": ("src.app.models.copilot", "AccountHeldLicense"),
    "account_performance_records": (
        "src.app.models.copilot",
        "AccountPerformanceRecord",
    ),
    "copilot_plan_prices": ("src.app.models.copilot", "CopilotPlanPrice"),
    "bid_attachment_files": ("src.app.models.attachments", "BidAttachmentFile"),
    "bid_attachment_texts": ("src.app.models.attachments", "BidAttachmentText"),
    "bid_risk_findings": ("src.app.models.attachments", "BidRiskFinding"),
    "account_business_identities": (
        "src.app.models.business",
        "AccountBusinessIdentity",
    ),
    "g2b_sanctions": ("src.app.models.business", "G2BSanction"),
    "account_win_records": ("src.app.models.business", "AccountWinRecord"),
    "organizations": ("src.app.models.business", "Organization"),
    "organization_members": ("src.app.models.business", "OrganizationMember"),
    "billing_credit_ledger": ("src.app.models.copilot", "BillingCreditLedger"),
    "bid_basis_amounts": ("src.app.models.basis_amounts", "BidBasisAmount"),
}

EXPECTED_UNIQUE_CONSTRAINTS = {
    "copilot_plans": {
        "uq_copilot_plans_code": ("code",),
    },
    "copilot_usage_ledger": {
        "uq_copilot_usage_ledger_period_feature": (
            "user_id",
            "period_start",
            "bid_ntce_no",
            "bid_ntce_ord",
            "feature",
        ),
    },
    "bid_attachment_files": {
        "uq_bid_attachment_files_notice_seq": ("bid_ntce_no", "bid_ntce_ord", "seq"),
    },
    "account_business_identities": {
        "uq_account_business_identities_bizno_hash": ("bizno_hash",),
    },
    "account_win_records": {
        "uq_account_win_records_user_period_category": (
            "user_id",
            "period_start",
            "category",
        ),
    },
    "copilot_plan_prices": {
        "uq_copilot_plan_prices_effective": (
            "plan_code",
            "billing_period",
            "effective_from",
        ),
    },
    "organization_members": {
        "uq_organization_members_org_user": ("org_id", "user_id"),
    },
    "billing_credit_ledger": {
        "uq_billing_credit_ledger_idempotency": ("idempotency_key",),
    },
    "bid_basis_amounts": {
        "uq_bid_basis_amounts": ("bid_ntce_no", "bid_ntce_ord", "category"),
    },
}

EXPECTED_INDEXES = {
    "copilot_usage_events": {
        "ix_copilot_usage_events_user_created": ("user_id", "created_at"),
        "ix_copilot_usage_events_notice": ("bid_ntce_no", "bid_ntce_ord"),
    },
    "bid_risk_findings": {
        "ix_bid_risk_findings_notice": ("bid_ntce_no", "bid_ntce_ord"),
    },
    "g2b_sanctions": {
        "ix_g2b_sanctions_bizno_end_date": ("bizno", "end_date"),
    },
    "billing_credit_ledger": {
        "ix_billing_credit_ledger_user_created": ("user_id", "created_at"),
        "ix_billing_credit_ledger_notice": (
            "user_id",
            "feature",
            "bid_ntce_no",
            "bid_ntce_ord",
        ),
    },
    "bid_basis_amounts": {
        "ix_bid_basis_amounts_open_dt": ("bssamt_open_dt",),
        "ix_bid_basis_amounts_category_collected": ("category", "collected_at"),
    },
}

EXPECTED_FOREIGN_KEYS = {
    "copilot_usage_events": {("user_id", "accounts_customuser", "id")},
    "account_copilot_entitlements": {("user_id", "accounts_customuser", "id")},
    "copilot_usage_ledger": {("user_id", "accounts_customuser", "id")},
    "account_held_licenses": {("user_id", "accounts_customuser", "id")},
    "account_performance_records": {("user_id", "accounts_customuser", "id")},
    "bid_attachment_texts": {("file_id", "bid_attachment_files", "id")},
    "bid_risk_findings": {("file_id", "bid_attachment_files", "id")},
    "account_business_identities": {("user_id", "accounts_customuser", "id")},
    "account_win_records": {("user_id", "accounts_customuser", "id")},
    "organizations": {
        ("bizno_identity_id", "account_business_identities", "id"),
    },
    "organization_members": {
        ("org_id", "organizations", "id"),
        ("user_id", "accounts_customuser", "id"),
    },
    "billing_credit_ledger": {
        ("user_id", "accounts_customuser", "id"),
        ("ref_ledger_id", "billing_credit_ledger", "id"),
        ("actor_user_id", "accounts_customuser", "id"),
    },
}


def _load_migration(revision: str) -> Any:
    paths = sorted((PROJECT_ROOT / "migrations" / "versions").glob(f"{revision}_*.py"))
    assert len(paths) == 1, f"{revision} 리비전 파일이 {len(paths)}개입니다"
    spec = importlib.util.spec_from_file_location(f"migration_{revision}", paths[0])
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _load_new_models() -> dict[str, Any]:
    modules: dict[str, Any] = {}
    loaded: dict[str, Any] = {}
    for table, (module_name, class_name) in NEW_MODEL_CLASSES.items():
        if module_name not in modules:
            try:
                modules[module_name] = importlib.import_module(module_name)
            except ImportError:
                return {}
        model = getattr(modules[module_name], class_name, None)
        if model is None:
            return {}
        loaded[table] = model
    return loaded


def _prepare_database(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Engine:
    """기존 테이블만 ORM 으로 만들고 직전 head 를 스탬프한 DB 를 만듭니다."""
    url = f"sqlite:///{tmp_path / 'copilot_schema.db'}"
    monkeypatch.setattr(settings, "DATABASE_URL", url, raising=False)

    engine = create_engine(url)
    legacy_tables = [
        table for name, table in Base.metadata.tables.items() if name not in NEW_TABLES
    ]
    Base.metadata.create_all(engine, tables=legacy_tables)
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL)"))
        conn.execute(
            text("INSERT INTO alembic_version (version_num) VALUES (:revision)"),
            {"revision": BASE_REVISION},
        )
    return engine


def _alembic_config(monkeypatch: pytest.MonkeyPatch) -> Config:
    # migrations/env.py 의 fileConfig 가 전역 로깅을 재설정해 이후 테스트의 caplog 를
    # 비웁니다. 로깅 재설정만 no-op 으로 막고 마이그레이션은 그대로 실행합니다.
    monkeypatch.setattr(logging.config, "fileConfig", lambda *args, **kwargs: None)
    return Config(str(PROJECT_ROOT / "alembic.ini"))


def _offline_mysql_sql(
    monkeypatch: pytest.MonkeyPatch,
    action: str,
    revision_range: str,
) -> tuple[str, Exception | None]:
    """DB 에 연결하지 않고 MySQL 방언 오프라인 SQL 을 만듭니다."""
    monkeypatch.setattr(
        settings,
        "DATABASE_URL",
        "mysql+pymysql://worker:worker@localhost:3306/procurement",
        raising=False,
    )
    config = _alembic_config(monkeypatch)
    output = io.StringIO()
    try:
        with redirect_stdout(output):
            if action == "upgrade":
                command.upgrade(config, revision_range, sql=True)
            else:
                command.downgrade(config, revision_range, sql=True)
    except Exception as exc:
        return "", exc
    return output.getvalue(), None


def _columns(engine: Engine, table: str) -> tuple[str, ...]:
    return tuple(column["name"] for column in inspect(engine).get_columns(table))


def test_revisions_chain_in_stage_order():
    """2단계 -> 3단계 -> 4단계 -> 재분류 테이블 순서로 연결되고 head 가 하나여야 합니다."""
    stage2 = _load_migration(STAGE2_REVISION)
    stage3 = _load_migration(STAGE3_REVISION)
    stage4 = _load_migration(STAGE4_REVISION)
    method_reclass = _load_migration(METHOD_RECLASS_REVISION)
    billing_credit = _load_migration(BILLING_CREDIT_REVISION)
    basis_amount = _load_migration(BASIS_AMOUNT_REVISION)

    assert stage2.down_revision == BASE_REVISION
    assert stage3.down_revision == STAGE2_REVISION
    assert stage4.down_revision == STAGE3_REVISION
    assert method_reclass.down_revision == STAGE4_REVISION
    assert billing_credit.down_revision == METHOD_RECLASS_REVISION
    assert basis_amount.down_revision == BILLING_CREDIT_REVISION

    script = ScriptDirectory.from_config(Config(str(PROJECT_ROOT / "alembic.ini")))
    assert len(script.get_heads()) == 1
    assert script.get_current_head() == BASIS_AMOUNT_REVISION


def test_upgrade_head_creates_all_new_tables(tmp_path, monkeypatch):
    """upgrade head 가 신규 테이블을 만들고 기존 테이블은 건드리지 않는다."""
    engine = _prepare_database(tmp_path, monkeypatch)
    config = _alembic_config(monkeypatch)
    try:
        before_tables = set(inspect(engine).get_table_names())
        before_columns = {table: _columns(engine, table) for table in before_tables}

        command.upgrade(config, "head")

        inspector = inspect(engine)
        after_tables = set(inspector.get_table_names())
        assert after_tables - before_tables == set(NEW_TABLES)
        assert before_tables <= after_tables

        for table in sorted(before_tables):
            assert _columns(engine, table) == before_columns[table], f"{table} 이 변경됐습니다"

        for table, expected in EXPECTED_UNIQUE_CONSTRAINTS.items():
            actual = {
                constraint["name"]: tuple(constraint["column_names"])
                for constraint in inspector.get_unique_constraints(table)
            }
            assert actual == expected, f"{table} 유일 제약 불일치"

        for table, expected_indexes in EXPECTED_INDEXES.items():
            actual_indexes = {
                index["name"]: tuple(index["column_names"])
                for index in inspector.get_indexes(table)
            }
            assert actual_indexes == expected_indexes, f"{table} 인덱스 불일치"

        for table, expected_keys in EXPECTED_FOREIGN_KEYS.items():
            actual_keys = {
                (
                    foreign_key["constrained_columns"][0],
                    foreign_key["referred_table"],
                    foreign_key["referred_columns"][0],
                )
                for foreign_key in inspector.get_foreign_keys(table)
            }
            assert actual_keys == expected_keys, f"{table} 외래키 불일치"
    finally:
        engine.dispose()


def test_downgrade_removes_each_stage_only(tmp_path, monkeypatch):
    """단계별 downgrade 가 그 단계 테이블만 지우고 기존 테이블은 남긴다."""
    engine = _prepare_database(tmp_path, monkeypatch)
    config = _alembic_config(monkeypatch)
    try:
        command.upgrade(config, "head")
        account_columns = _columns(engine, "accounts_customuser")

        command.downgrade(config, METHOD_RECLASS_REVISION)
        tables = set(inspect(engine).get_table_names())
        assert not set(BILLING_CREDIT_TABLES) & tables
        assert not set(BASIS_AMOUNT_TABLES) & tables
        assert set(STAGE2_TABLES + STAGE3_TABLES + STAGE4_TABLES) <= tables

        command.downgrade(config, STAGE2_REVISION)
        tables = set(inspect(engine).get_table_names())
        assert not set(STAGE3_TABLES) & tables
        assert not set(STAGE4_TABLES) & tables
        assert not set(BILLING_CREDIT_TABLES) & tables
        assert not set(BASIS_AMOUNT_TABLES) & tables
        assert set(STAGE2_TABLES) <= tables
        assert "win_interval_stats" in tables

        command.downgrade(config, BASE_REVISION)
        tables = set(inspect(engine).get_table_names())
        assert not set(NEW_TABLES) & tables
        assert "accounts_customuser" in tables
        assert "win_interval_stats" in tables
        assert _columns(engine, "accounts_customuser") == account_columns
    finally:
        engine.dispose()


def test_offline_mysql_downgrade_drops_table_without_index_drops(monkeypatch):
    """MySQL 오프라인 downgrade SQL 이 인덱스를 따로 지우지 않고 테이블만 지운다.

    MySQL 8 은 외래 키가 쓰는 인덱스를 먼저 지우면 error 1553 으로 거부합니다.
    DROP TABLE 은 인덱스와 외래 키를 함께 정리하므로 인덱스 선제 삭제가 없어야
    계획서 9절의 alembic downgrade -1 롤백 경로가 운영 엔진에서 동작합니다.
    """
    upgrade_output, upgrade_error = _offline_mysql_sql(
        monkeypatch,
        "upgrade",
        f"{METHOD_RECLASS_REVISION}:{BILLING_CREDIT_REVISION}",
    )
    assert upgrade_error is None, f"MySQL 오프라인 upgrade SQL 생성 실패: {upgrade_error!r}"
    upgrade_sql = upgrade_output.upper()
    assert "CREATE TABLE BILLING_CREDIT_LEDGER" in upgrade_sql
    assert upgrade_sql.count("CREATE TABLE") == 1
    assert "CHARSET=UTF8MB4" in upgrade_sql
    assert "COLLATE UTF8MB4_UNICODE_CI" in upgrade_sql

    downgrade_output, downgrade_error = _offline_mysql_sql(
        monkeypatch,
        "downgrade",
        f"{BILLING_CREDIT_REVISION}:{METHOD_RECLASS_REVISION}",
    )
    assert downgrade_error is None, f"MySQL 오프라인 downgrade SQL 생성 실패: {downgrade_error!r}"
    downgrade_sql = downgrade_output.upper()
    assert "DROP TABLE BILLING_CREDIT_LEDGER" in downgrade_sql
    assert downgrade_sql.count("DROP TABLE") == 1
    assert "DROP INDEX" not in downgrade_sql
    assert "IX_BILLING_CREDIT_LEDGER" not in downgrade_sql


def test_downgrade_only_drops_the_new_table(monkeypatch):
    """downgrade 본문이 인덱스·외래 키를 따로 건드리지 않고 테이블만 지운다."""
    migration = _load_migration(BILLING_CREDIT_REVISION)
    calls: list[tuple[str, str]] = []
    fake_op = SimpleNamespace(
        get_context=lambda: SimpleNamespace(as_sql=False),
        get_bind=lambda: None,
        drop_index=lambda name, **kwargs: calls.append(("drop_index", name)),
        drop_constraint=lambda name, **kwargs: calls.append(("drop_constraint", name)),
        drop_table=lambda name: calls.append(("drop_table", name)),
    )
    monkeypatch.setattr(migration, "op", fake_op)
    monkeypatch.setattr(migration, "_existing_tables", lambda: {BILLING_CREDIT_TABLE})
    monkeypatch.setattr(
        migration,
        "_existing_indexes",
        lambda: set(BILLING_CREDIT_INDEXES),
        raising=False,
    )

    migration.downgrade()

    assert calls == [("drop_table", BILLING_CREDIT_TABLE)]


def test_migration_create_table_matches_model(monkeypatch):
    """리비전의 create_table 인자와 모델 선언의 컬럼·타입·널 허용이 일치한다."""
    models = _load_new_models()
    assert set(models) == set(NEW_TABLES)

    created: dict[str, list[sa.Column]] = {}
    options: dict[str, dict[str, Any]] = {}

    def fake_create_table(name: str, *columns: Any, **table_options: Any) -> None:
        created[name] = [column for column in columns if isinstance(column, sa.Column)]
        options[name] = table_options

    for revision in (
        STAGE2_REVISION,
        STAGE3_REVISION,
        STAGE4_REVISION,
        BILLING_CREDIT_REVISION,
        BASIS_AMOUNT_REVISION,
    ):
        migration = _load_migration(revision)
        monkeypatch.setattr(
            migration,
            "op",
            SimpleNamespace(
                create_table=fake_create_table,
                create_index=lambda *args, **kwargs: None,
                get_context=lambda: SimpleNamespace(as_sql=False),
            ),
        )
        monkeypatch.setattr(migration, "_existing_tables", lambda: set())
        migration.upgrade()

    assert set(created) == set(NEW_TABLES)
    for table in NEW_TABLES:
        assert options[table]["mysql_charset"] == "utf8mb4"
        assert options[table]["mysql_collate"] == "utf8mb4_unicode_ci"

        model_columns = models[table].__table__.columns
        assert [column.name for column in created[table]] == list(model_columns.keys())
        for column in created[table]:
            model_column = model_columns[column.name]
            assert str(column.type.compile(dialect=mysql.dialect())) == str(
                model_column.type.compile(dialect=mysql.dialect())
            ), f"{table}.{column.name} 타입 불일치"
            assert column.nullable == model_column.nullable, f"{table}.{column.name} 널 불일치"


def test_upgrade_bodies_are_idempotent(monkeypatch):
    """같은 리비전 본문을 두 번 실행해도 오류 없이 같은 테이블만 남는다."""
    engine = create_engine("sqlite:///:memory:")
    migrations = [
        _load_migration(revision)
        for revision in (
            STAGE2_REVISION,
            STAGE3_REVISION,
            STAGE4_REVISION,
            BILLING_CREDIT_REVISION,
            BASIS_AMOUNT_REVISION,
        )
    ]
    try:
        with engine.begin() as connection:
            operations = Operations(MigrationContext.configure(connection))
            for migration in migrations:
                monkeypatch.setattr(migration, "op", operations)
                migration.upgrade()
                migration.upgrade()

            assert set(inspect(connection).get_table_names()) == set(NEW_TABLES)
    finally:
        engine.dispose()


def test_new_tables_use_utf8mb4_unicode_ci_in_mysql():
    """신규 테이블의 MySQL DDL 이 모두 utf8mb4 / utf8mb4_unicode_ci 를 명시한다."""
    models = _load_new_models()
    assert set(models) == set(NEW_TABLES)

    for table in NEW_TABLES:
        ddl = str(sa.schema.CreateTable(models[table].__table__).compile(dialect=mysql.dialect()))
        assert "CHARSET=utf8mb4" in ddl, f"{table} 문자셋 누락"
        assert "COLLATE utf8mb4_unicode_ci" in ddl, f"{table} 콜레이션 누락"


def test_model_columns_follow_design():
    """설계서가 정한 민감정보·본문·금액 컬럼 타입을 지킨다."""
    models = _load_new_models()
    assert set(models) == set(NEW_TABLES)

    identity_columns = set(models["account_business_identities"].__table__.columns.keys())
    assert "bizno" not in identity_columns
    assert {"bizno_ciphertext", "bizno_hash", "verified", "verified_at", "method"} <= (
        identity_columns
    )

    text_type = models["bid_attachment_texts"].__table__.c.text.type
    assert str(text_type.compile(dialect=mysql.dialect())) == "LONGTEXT"
    assert (
        str(models["bid_attachment_files"].__table__.c.sha256.type.compile(dialect=mysql.dialect()))
        == "CHAR(64)"
    )

    assert (
        str(
            models["copilot_plan_prices"].__table__.c.price_krw.type.compile(
                dialect=mysql.dialect()
            )
        )
        == "BIGINT"
    )
    assert (
        str(
            models["account_win_records"].__table__.c.win_amount.type.compile(
                dialect=mysql.dialect()
            )
        )
        == "BIGINT"
    )
    assert (
        str(
            models["account_performance_records"].__table__.c.contract_amount.type.compile(
                dialect=mysql.dialect()
            )
        )
        == "BIGINT"
    )


def test_ledger_unique_constraint_rejects_duplicate_charge():
    """같은 사용자·기간·공고·기능 원장 행은 유일 제약이 거부한다(멱등 차감 근거)."""
    models = _load_new_models()
    assert set(models) == set(NEW_TABLES)

    ledger = models["copilot_usage_ledger"].__table__
    engine = create_engine("sqlite:///:memory:")
    try:
        ledger.create(engine)
        insert = sa.insert(ledger).values(
            user_id=1,
            period_start=datetime(2026, 12, 1),
            bid_ntce_no="R26BK01506722",
            bid_ntce_ord="000",
            feature="deep_report",
            units=1,
            created_at=datetime(2026, 12, 1),
        )
        with engine.begin() as connection:
            connection.execute(insert)

        with pytest.raises(IntegrityError), engine.begin() as connection:
            connection.execute(insert)
    finally:
        engine.dispose()
