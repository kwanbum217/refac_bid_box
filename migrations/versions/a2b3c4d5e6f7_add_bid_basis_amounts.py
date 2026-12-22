"""add bid_basis_amounts

Revision ID: a2b3c4d5e6f7
Revises: f1a2b3c4d5e6
Create Date: 2026-12-23

나라장터가 개찰 전에 공개하는 용역 기초금액과 예비가격 범위를 저장하는 신규 표.
기존 표와 컬럼은 바꾸지 않습니다.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "a2b3c4d5e6f7"
down_revision: str | Sequence[str] | None = "f1a2b3c4d5e6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE_NAME = "bid_basis_amounts"


def _offline() -> bool:
    """오프라인 SQL 생성 모드(--sql)에서는 DB 를 조회할 수 없습니다."""
    return bool(getattr(op.get_context(), "as_sql", False))


def _existing_tables() -> set[str]:
    inspector = sa.inspect(op.get_bind())
    return set(inspector.get_table_names())


def upgrade() -> None:
    """Create bid_basis_amounts without touching existing tables."""
    if not _offline() and TABLE_NAME in _existing_tables():
        return
    op.create_table('bid_basis_amounts',
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("bid_ntce_no", sa.String(length=50), nullable=False),
        sa.Column("bid_ntce_ord", sa.String(length=10), nullable=False),
        sa.Column("bid_clsfc_no", sa.String(length=20), nullable=False),
        sa.Column("category", sa.String(length=10), nullable=False),
        sa.Column("bid_ntce_nm", sa.String(length=500), nullable=True),
        sa.Column("bssamt", sa.BigInteger(), nullable=True),
        sa.Column("bssamt_open_dt", sa.DateTime(), nullable=True),
        sa.Column("rsrvtn_prce_rng_bgn_rate", sa.Numeric(precision=8, scale=3), nullable=True),
        sa.Column("rsrvtn_prce_rng_end_rate", sa.Numeric(precision=8, scale=3), nullable=True),
        sa.Column("inpt_dt", sa.DateTime(), nullable=True),
        sa.Column("raw_data", sa.JSON(), nullable=True),
        sa.Column("collected_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "bid_ntce_no",
            "bid_ntce_ord",
            "category",
            name="uq_bid_basis_amounts",
        ),
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_unicode_ci",
    )
    op.create_index(
        "ix_bid_basis_amounts_open_dt",
        TABLE_NAME,
        ["bssamt_open_dt"],
        unique=False,
    )
    op.create_index(
        "ix_bid_basis_amounts_category_collected",
        TABLE_NAME,
        ["category", "collected_at"],
        unique=False,
    )


def downgrade() -> None:
    """Drop bid_basis_amounts."""
    if not _offline() and TABLE_NAME not in _existing_tables():
        return
    op.drop_table(TABLE_NAME)
