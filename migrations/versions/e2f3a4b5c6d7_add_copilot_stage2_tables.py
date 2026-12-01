"""add copilot stage2 tables

Revision ID: e2f3a4b5c6d7
Revises: c9d0e1f2a3b4
Create Date: 2026-12-01 00:00:00.000000

AI 입찰 코파일럿 2단계(측정·이용권·자기 신고) 테이블 6개를 추가합니다.

- copilot_usage_events
- copilot_plans
- account_copilot_entitlements
- copilot_usage_ledger
- account_held_licenses
- account_performance_records

기존 테이블·컬럼은 변경하지 않고 신규 테이블만 만듭니다(G1). 결제(billing_*)
테이블은 PG 계약 전이라 이 리비전에 넣지 않습니다.

본 리비전은 멱등입니다. 테이블이 이미 있으면 그 테이블만 건너뛰며, downgrade 는
있을 때만 지웁니다. 운영 DB 적용은 별도 승인 절차를 따릅니다.

문자열 컬럼은 테이블 수준 `utf8mb4_unicode_ci` 로 명시합니다. 운영 스키마
기본 콜레이션이 `utf8mb4_0900_ai_ci` 라 생략하면 다른 테이블과 조인할 때
콜레이션 충돌이 납니다.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "e2f3a4b5c6d7"
down_revision: str | Sequence[str] | None = "c9d0e1f2a3b4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

PK = sa.BigInteger().with_variant(sa.Integer(), "sqlite")

TABLE_INDEXES = {
    "copilot_usage_events": (
        "ix_copilot_usage_events_user_created",
        "ix_copilot_usage_events_notice",
    ),
}
TABLES = (
    "copilot_usage_events",
    "copilot_plans",
    "account_copilot_entitlements",
    "copilot_usage_ledger",
    "account_held_licenses",
    "account_performance_records",
)


def _existing_tables() -> set[str]:
    return set(sa.inspect(op.get_bind()).get_table_names())


def _existing_indexes(table: str) -> set[str]:
    return {index["name"] for index in sa.inspect(op.get_bind()).get_indexes(table)}


def _create_copilot_usage_events() -> None:
    op.create_table('copilot_usage_events',
        sa.Column("id", PK, autoincrement=True, nullable=False),
        sa.Column("user_id", PK, nullable=False),
        sa.Column("event", sa.String(length=20), nullable=False),
        sa.Column("bid_ntce_no", sa.String(length=40), nullable=False),
        sa.Column("bid_ntce_ord", sa.String(length=10), nullable=False),
        sa.Column("card", sa.String(length=20), nullable=True),
        sa.Column("dwell_ms", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["accounts_customuser.id"],
            name="fk_copilot_usage_events_user_id",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_unicode_ci",
    )
    op.create_index(
        "ix_copilot_usage_events_user_created",
        "copilot_usage_events",
        ["user_id", "created_at"],
        unique=False,
    )
    op.create_index(
        "ix_copilot_usage_events_notice",
        "copilot_usage_events",
        ["bid_ntce_no", "bid_ntce_ord"],
        unique=False,
    )


def _create_copilot_plans() -> None:
    op.create_table('copilot_plans',
        sa.Column("id", PK, autoincrement=True, nullable=False),
        sa.Column("code", sa.String(length=20), nullable=False),
        sa.Column("monthly_quota", sa.Integer(), nullable=False),
        sa.Column("features", sa.JSON(), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("code", name="uq_copilot_plans_code"),
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_unicode_ci",
    )


def _create_account_copilot_entitlements() -> None:
    op.create_table('account_copilot_entitlements',
        sa.Column("id", PK, autoincrement=True, nullable=False),
        sa.Column("user_id", PK, nullable=False),
        sa.Column("plan_code", sa.String(length=20), nullable=False),
        sa.Column("period_start", sa.DateTime(), nullable=False),
        sa.Column("period_end", sa.DateTime(), nullable=False),
        sa.Column("granted_by", sa.String(length=20), nullable=False),
        sa.Column("note", sa.String(length=255), nullable=True),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["accounts_customuser.id"],
            name="fk_account_copilot_entitlements_user_id",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_unicode_ci",
    )


def _create_copilot_usage_ledger() -> None:
    op.create_table('copilot_usage_ledger',
        sa.Column("id", PK, autoincrement=True, nullable=False),
        sa.Column("user_id", PK, nullable=False),
        sa.Column("period_start", sa.DateTime(), nullable=False),
        sa.Column("bid_ntce_no", sa.String(length=40), nullable=False),
        sa.Column("bid_ntce_ord", sa.String(length=10), nullable=False),
        sa.Column("feature", sa.String(length=20), nullable=False),
        sa.Column("units", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["accounts_customuser.id"],
            name="fk_copilot_usage_ledger_user_id",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "user_id",
            "period_start",
            "bid_ntce_no",
            "bid_ntce_ord",
            "feature",
            name="uq_copilot_usage_ledger_period_feature",
        ),
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_unicode_ci",
    )


def _create_account_held_licenses() -> None:
    op.create_table('account_held_licenses',
        sa.Column("id", PK, autoincrement=True, nullable=False),
        sa.Column("user_id", PK, nullable=False),
        sa.Column("license_code", sa.String(length=20), nullable=False),
        sa.Column("license_name", sa.String(length=200), nullable=False),
        sa.Column("registered_on", sa.Date(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["accounts_customuser.id"],
            name="fk_account_held_licenses_user_id",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_unicode_ci",
    )


def _create_account_performance_records() -> None:
    op.create_table('account_performance_records',
        sa.Column("id", PK, autoincrement=True, nullable=False),
        sa.Column("user_id", PK, nullable=False),
        sa.Column("category", sa.String(length=20), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("client_name", sa.String(length=200), nullable=False),
        sa.Column("contract_amount", sa.BigInteger(), nullable=False),
        sa.Column("start_date", sa.Date(), nullable=True),
        sa.Column("end_date", sa.Date(), nullable=True),
        sa.Column("is_public_sector", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["accounts_customuser.id"],
            name="fk_account_performance_records_user_id",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_unicode_ci",
    )


CREATORS = {
    "copilot_usage_events": _create_copilot_usage_events,
    "copilot_plans": _create_copilot_plans,
    "account_copilot_entitlements": _create_account_copilot_entitlements,
    "copilot_usage_ledger": _create_copilot_usage_ledger,
    "account_held_licenses": _create_account_held_licenses,
    "account_performance_records": _create_account_performance_records,
}


def upgrade() -> None:
    existing = _existing_tables()
    for table in TABLES:
        if table not in existing:
            CREATORS[table]()


def downgrade() -> None:
    existing = _existing_tables()
    for table in reversed(TABLES):
        if table not in existing:
            continue
        for index_name in TABLE_INDEXES.get(table, ()):
            if index_name in _existing_indexes(table):
                op.drop_index(index_name, table_name=table)
        op.drop_table(table)
