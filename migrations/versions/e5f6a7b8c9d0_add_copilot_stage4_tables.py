"""add copilot stage4 tables

Revision ID: e5f6a7b8c9d0
Revises: e3f4a5b6c7d8
Create Date: 2026-12-01 00:00:00.000000

AI 입찰 코파일럿 4단계(신원·제재·실적·팀) 테이블 6개를 추가합니다.

- account_business_identities
- g2b_sanctions
- account_win_records
- copilot_plan_prices
- organizations
- organization_members

결제(billing_*) 테이블 5종은 PG 계약 전이라 만들지 않습니다. 기존 테이블·컬럼은
변경하지 않고 신규 테이블만 만듭니다(G1).

사업자번호는 결정 D4-1 에 따라 평문 컬럼을 두지 않습니다. `bizno_ciphertext` 는
암호문, `bizno_hash` 는 같은 번호 조회용 HMAC-SHA256 자리입니다. 공개 제재
데이터인 `g2b_sanctions.bizno` 만 평문입니다.

본 리비전은 멱등입니다. 테이블이 이미 있으면 그 테이블만 건너뛰며, downgrade 는
자식(organization_members, organizations)을 먼저 지우고 부모
(account_business_identities)를 지웁니다.

문자열 컬럼은 테이블 수준 `utf8mb4_unicode_ci` 로 명시합니다. 운영 스키마
기본 콜레이션이 `utf8mb4_0900_ai_ci` 라 생략하면 다른 테이블과 조인할 때
콜레이션 충돌이 납니다.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "e5f6a7b8c9d0"
down_revision: str | Sequence[str] | None = "e3f4a5b6c7d8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

PK = sa.BigInteger().with_variant(sa.Integer(), "sqlite")

TABLE_INDEXES = {
    "g2b_sanctions": ("ix_g2b_sanctions_bizno_end_date",),
}
TABLES = (
    "account_business_identities",
    "g2b_sanctions",
    "account_win_records",
    "copilot_plan_prices",
    "organizations",
    "organization_members",
)
# organizations 가 account_business_identities 를 참조하므로 부모보다 먼저 지웁니다.
DROP_ORDER = (
    "organization_members",
    "copilot_plan_prices",
    "account_win_records",
    "g2b_sanctions",
    "organizations",
    "account_business_identities",
)


def _existing_tables() -> set[str]:
    return set(sa.inspect(op.get_bind()).get_table_names())


def _existing_indexes(table: str) -> set[str]:
    return {index["name"] for index in sa.inspect(op.get_bind()).get_indexes(table)}


def _create_account_business_identities() -> None:
    op.create_table('account_business_identities',
        sa.Column("id", PK, autoincrement=True, nullable=False),
        sa.Column("user_id", PK, nullable=False),
        sa.Column("bizno_ciphertext", sa.String(length=512), nullable=False),
        sa.Column("bizno_hash", sa.CHAR(length=64), nullable=False),
        sa.Column("verified", sa.Boolean(), nullable=False),
        sa.Column("verified_at", sa.DateTime(), nullable=True),
        sa.Column("method", sa.String(length=30), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["accounts_customuser.id"],
            name="fk_account_business_identities_user_id",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "bizno_hash",
            name="uq_account_business_identities_bizno_hash",
        ),
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_unicode_ci",
    )


def _create_g2b_sanctions() -> None:
    op.create_table('g2b_sanctions',
        sa.Column("id", PK, autoincrement=True, nullable=False),
        sa.Column("bizno", sa.String(length=20), nullable=False),
        sa.Column("corp_name", sa.String(length=200), nullable=False),
        sa.Column("sanction_type", sa.String(length=50), nullable=False),
        sa.Column("start_date", sa.Date(), nullable=False),
        sa.Column("end_date", sa.Date(), nullable=True),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("source_ref", sa.String(length=200), nullable=True),
        sa.Column("fetched_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_unicode_ci",
    )
    op.create_index(
        "ix_g2b_sanctions_bizno_end_date",
        "g2b_sanctions",
        ["bizno", "end_date"],
        unique=False,
    )


def _create_account_win_records() -> None:
    op.create_table('account_win_records',
        sa.Column("id", PK, autoincrement=True, nullable=False),
        sa.Column("user_id", PK, nullable=False),
        sa.Column("period_start", sa.DateTime(), nullable=False),
        sa.Column("period_end", sa.DateTime(), nullable=False),
        sa.Column("win_count", sa.Integer(), nullable=False),
        sa.Column("win_amount", sa.BigInteger(), nullable=False),
        sa.Column("category", sa.String(length=20), nullable=False),
        sa.Column("refreshed_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["accounts_customuser.id"],
            name="fk_account_win_records_user_id",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "user_id",
            "period_start",
            "category",
            name="uq_account_win_records_user_period_category",
        ),
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_unicode_ci",
    )


def _create_copilot_plan_prices() -> None:
    op.create_table('copilot_plan_prices',
        sa.Column("id", PK, autoincrement=True, nullable=False),
        sa.Column("plan_code", sa.String(length=20), nullable=False),
        sa.Column("price_krw", sa.BigInteger(), nullable=False),
        sa.Column("billing_period", sa.String(length=20), nullable=False),
        sa.Column("effective_from", sa.Date(), nullable=False),
        sa.Column("effective_to", sa.Date(), nullable=True),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "plan_code",
            "billing_period",
            "effective_from",
            name="uq_copilot_plan_prices_effective",
        ),
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_unicode_ci",
    )


def _create_organizations() -> None:
    op.create_table('organizations',
        sa.Column("id", PK, autoincrement=True, nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("bizno_identity_id", PK, nullable=True),
        sa.ForeignKeyConstraint(
            ["bizno_identity_id"],
            ["account_business_identities.id"],
            name="fk_organizations_bizno_identity_id",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id"),
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_unicode_ci",
    )


def _create_organization_members() -> None:
    op.create_table('organization_members',
        sa.Column("id", PK, autoincrement=True, nullable=False),
        sa.Column("org_id", PK, nullable=False),
        sa.Column("user_id", PK, nullable=False),
        sa.Column("role", sa.String(length=20), nullable=False),
        sa.ForeignKeyConstraint(
            ["org_id"],
            ["organizations.id"],
            name="fk_organization_members_org_id",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["accounts_customuser.id"],
            name="fk_organization_members_user_id",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "org_id",
            "user_id",
            name="uq_organization_members_org_user",
        ),
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_unicode_ci",
    )


CREATORS = {
    "account_business_identities": _create_account_business_identities,
    "g2b_sanctions": _create_g2b_sanctions,
    "account_win_records": _create_account_win_records,
    "copilot_plan_prices": _create_copilot_plan_prices,
    "organizations": _create_organizations,
    "organization_members": _create_organization_members,
}


def upgrade() -> None:
    existing = _existing_tables()
    for table in TABLES:
        if table not in existing:
            CREATORS[table]()


def downgrade() -> None:
    existing = _existing_tables()
    for table in DROP_ORDER:
        if table not in existing:
            continue
        for index_name in TABLE_INDEXES.get(table, ()):
            if index_name in _existing_indexes(table):
                op.drop_index(index_name, table_name=table)
        op.drop_table(table)
