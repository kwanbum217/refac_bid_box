"""add billing_credit_ledger

Revision ID: f1a2b3c4d5e6
Revises: b3c4d5e6f7a8
Create Date: 2026-12-03 00:00:00.000000

코파일럿 크레딧 원장 테이블 1개를 추가합니다.

- billing_credit_ledger

기존 테이블·컬럼은 변경하지 않고 신규 테이블만 만듭니다(G1). 잔액 컬럼은 두지
않고 `delta` 합계로 구합니다. 회수는 행 삭제가 아니라 음수 `adjust` 행입니다.
결제(billing_customers 등) 테이블과 PG 연동은 이 리비전의 범위가 아닙니다.

본 리비전은 멱등입니다. 테이블이 이미 있으면 건너뛰며, downgrade 는 이 테이블의
인덱스를 먼저 지우고 테이블만 지웁니다.

문자열 컬럼은 테이블 수준 `utf8mb4_unicode_ci` 로 명시합니다. 운영 스키마
기본 콜레이션이 `utf8mb4_0900_ai_ci` 라 생략하면 다른 테이블과 조인할 때
콜레이션 충돌이 납니다.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "f1a2b3c4d5e6"
down_revision: str | Sequence[str] | None = "b3c4d5e6f7a8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

PK = sa.BigInteger().with_variant(sa.Integer(), "sqlite")

TABLE = "billing_credit_ledger"
INDEXES = (
    "ix_billing_credit_ledger_user_created",
    "ix_billing_credit_ledger_notice",
)


def _existing_tables() -> set[str]:
    return set(sa.inspect(op.get_bind()).get_table_names())


def _existing_indexes() -> set[str]:
    return {index["name"] for index in sa.inspect(op.get_bind()).get_indexes(TABLE)}


def _create_billing_credit_ledger() -> None:
    op.create_table('billing_credit_ledger',
        sa.Column("id", PK, autoincrement=True, nullable=False),
        sa.Column("user_id", PK, nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("delta", sa.Integer(), nullable=False),
        sa.Column("feature", sa.String(length=20), nullable=True),
        sa.Column("bid_ntce_no", sa.String(length=40), nullable=True),
        sa.Column("bid_ntce_ord", sa.String(length=10), nullable=True),
        sa.Column("source", sa.String(length=20), nullable=False),
        sa.Column("source_ref", sa.String(length=100), nullable=True),
        sa.Column("ref_ledger_id", PK, nullable=True),
        sa.Column("actor_user_id", PK, nullable=True),
        sa.Column("memo", sa.String(length=255), nullable=True),
        sa.Column("idempotency_key", sa.String(length=100), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["accounts_customuser.id"],
            name="fk_billing_credit_ledger_user_id",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["ref_ledger_id"],
            [f"{TABLE}.id"],
            name="fk_billing_credit_ledger_ref_ledger_id",
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["actor_user_id"],
            ["accounts_customuser.id"],
            name="fk_billing_credit_ledger_actor_user_id",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "idempotency_key",
            name="uq_billing_credit_ledger_idempotency",
        ),
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_unicode_ci",
    )
    op.create_index(
        "ix_billing_credit_ledger_user_created",
        TABLE,
        ["user_id", "created_at"],
        unique=False,
    )
    op.create_index(
        "ix_billing_credit_ledger_notice",
        TABLE,
        ["user_id", "feature", "bid_ntce_no", "bid_ntce_ord"],
        unique=False,
    )


def upgrade() -> None:
    if TABLE not in _existing_tables():
        _create_billing_credit_ledger()


def downgrade() -> None:
    if TABLE not in _existing_tables():
        return
    existing_indexes = _existing_indexes()
    for index_name in INDEXES:
        if index_name in existing_indexes:
            op.drop_index(index_name, table_name=TABLE)
    op.drop_table(TABLE)
