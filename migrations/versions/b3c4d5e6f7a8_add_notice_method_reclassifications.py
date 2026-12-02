"""add notice_method_reclassifications

Revision ID: b3c4d5e6f7a8
Revises: e5f6a7b8c9d0
Create Date: 2026-12-03 00:00:00.000000

낙찰방법 코드가 적격심사제가 아닌 공고를 첨부 원문의 정량평가 안내 문구로
'적격심사 평가 공고' 로 재분류한 판정을 담는 테이블 1개를 추가합니다.

- notice_method_reclassifications

기존 테이블·컬럼은 변경하지 않고 신규 테이블만 만듭니다(G1). 판정 규칙과
운영 DB 적용은 이 리비전의 범위가 아닙니다.

본 리비전은 멱등입니다. 테이블이 이미 있으면 건너뛰며, downgrade 는 이 테이블의
인덱스를 먼저 지우고 테이블만 지웁니다.

문자열 컬럼은 테이블 수준 `utf8mb4_unicode_ci` 로 명시합니다. 운영 스키마
기본 콜레이션이 `utf8mb4_0900_ai_ci` 라 생략하면 다른 테이블과 조인할 때
콜레이션 충돌이 납니다.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "b3c4d5e6f7a8"
down_revision: str | Sequence[str] | None = "e5f6a7b8c9d0"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

PK = sa.BigInteger().with_variant(sa.Integer(), "sqlite")

TABLE = "notice_method_reclassifications"
INDEXES = (
    "ix_notice_method_reclassifications_verdict_category",
    "ix_notice_method_reclassifications_notice",
)


def _existing_tables() -> set[str]:
    return set(sa.inspect(op.get_bind()).get_table_names())


def _existing_indexes() -> set[str]:
    return {index["name"] for index in sa.inspect(op.get_bind()).get_indexes(TABLE)}


def _create_notice_method_reclassifications() -> None:
    op.create_table('notice_method_reclassifications',
        sa.Column("id", PK, autoincrement=True, nullable=False),
        sa.Column("bid_ntce_no", sa.String(length=40), nullable=False),
        sa.Column("bid_ntce_ord", sa.String(length=10), nullable=False),
        sa.Column("category", sa.String(length=20), nullable=False),
        sa.Column("source_method_code", sa.String(length=20), nullable=True),
        sa.Column("verdict", sa.String(length=20), nullable=False),
        sa.Column("standard_name", sa.String(length=200), nullable=True),
        sa.Column("standard_issuer", sa.String(length=100), nullable=True),
        sa.Column("standard_ref", sa.String(length=100), nullable=True),
        sa.Column("rule_key", sa.String(length=100), nullable=True),
        sa.Column("pass_score", sa.Numeric(precision=6, scale=2), nullable=True),
        sa.Column("file_id", PK, nullable=True),
        sa.Column("location", sa.String(length=100), nullable=True),
        sa.Column("quote", sa.Text(), nullable=True),
        sa.Column("rule_version", sa.String(length=20), nullable=False),
        sa.Column("judged_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["file_id"],
            ["bid_attachment_files.id"],
            name="fk_notice_method_reclassifications_file_id",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "bid_ntce_no",
            "bid_ntce_ord",
            "rule_version",
            name="uq_notice_method_reclassifications_key",
        ),
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_unicode_ci",
    )
    op.create_index(
        "ix_notice_method_reclassifications_verdict_category",
        TABLE,
        ["verdict", "category"],
        unique=False,
    )
    op.create_index(
        "ix_notice_method_reclassifications_notice",
        TABLE,
        ["bid_ntce_no", "bid_ntce_ord"],
        unique=False,
    )


def upgrade() -> None:
    if TABLE not in _existing_tables():
        _create_notice_method_reclassifications()


def downgrade() -> None:
    if TABLE not in _existing_tables():
        return
    existing_indexes = _existing_indexes()
    for index_name in INDEXES:
        if index_name in existing_indexes:
            op.drop_index(index_name, table_name=TABLE)
    op.drop_table(TABLE)
