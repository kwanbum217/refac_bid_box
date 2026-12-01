"""add copilot stage3 tables

Revision ID: e3f4a5b6c7d8
Revises: e2f3a4b5c6d7
Create Date: 2026-12-01 00:00:00.000000

AI 입찰 코파일럿 3단계(공고 원문 분석) 테이블 3개를 추가합니다.

- bid_attachment_files
- bid_attachment_texts
- bid_risk_findings

기존 테이블·컬럼은 변경하지 않고 신규 테이블만 만듭니다(G1). `bid_attachment_texts.text`
는 MySQL LONGTEXT 입니다. 기본 TEXT(64KB)는 긴 공고문을 잘라냅니다.

본 리비전은 멱등입니다. 테이블이 이미 있으면 그 테이블만 건너뛰며, downgrade 는
자식 테이블(bid_attachment_texts, bid_risk_findings)을 먼저 지우고 부모
(bid_attachment_files)를 지웁니다.

문자열 컬럼은 테이블 수준 `utf8mb4_unicode_ci` 로 명시합니다. 운영 스키마
기본 콜레이션이 `utf8mb4_0900_ai_ci` 라 생략하면 다른 테이블과 조인할 때
콜레이션 충돌이 납니다.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

revision: str = "e3f4a5b6c7d8"
down_revision: str | Sequence[str] | None = "e2f3a4b5c6d7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

PK = sa.BigInteger().with_variant(sa.Integer(), "sqlite")
LONGTEXT = sa.Text().with_variant(mysql.LONGTEXT(), "mysql", "mariadb")

TABLE_INDEXES = {
    "bid_risk_findings": ("ix_bid_risk_findings_notice",),
}
TABLES = (
    "bid_attachment_files",
    "bid_attachment_texts",
    "bid_risk_findings",
)


def _existing_tables() -> set[str]:
    return set(sa.inspect(op.get_bind()).get_table_names())


def _existing_indexes(table: str) -> set[str]:
    return {index["name"] for index in sa.inspect(op.get_bind()).get_indexes(table)}


def _create_bid_attachment_files() -> None:
    op.create_table('bid_attachment_files',
        sa.Column("id", PK, autoincrement=True, nullable=False),
        sa.Column("bid_ntce_no", sa.String(length=40), nullable=False),
        sa.Column("bid_ntce_ord", sa.String(length=10), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("file_name", sa.String(length=255), nullable=False),
        sa.Column("ext", sa.String(length=20), nullable=False),
        sa.Column("size", sa.BigInteger(), nullable=False),
        sa.Column("sha256", sa.CHAR(length=64), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("stored_path", sa.String(length=500), nullable=True),
        sa.Column("fetched_at", sa.DateTime(), nullable=True),
        sa.Column("error", sa.String(length=500), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "bid_ntce_no",
            "bid_ntce_ord",
            "seq",
            name="uq_bid_attachment_files_notice_seq",
        ),
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_unicode_ci",
    )


def _create_bid_attachment_texts() -> None:
    op.create_table('bid_attachment_texts',
        sa.Column("id", PK, autoincrement=True, nullable=False),
        sa.Column("file_id", PK, nullable=False),
        sa.Column("page_or_para", sa.Integer(), nullable=True),
        sa.Column("text", LONGTEXT, nullable=False),
        sa.Column("extractor", sa.String(length=20), nullable=False),
        sa.Column("extracted_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["file_id"],
            ["bid_attachment_files.id"],
            name="fk_bid_attachment_texts_file_id",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_unicode_ci",
    )


def _create_bid_risk_findings() -> None:
    op.create_table('bid_risk_findings',
        sa.Column("id", PK, autoincrement=True, nullable=False),
        sa.Column("bid_ntce_no", sa.String(length=40), nullable=False),
        sa.Column("bid_ntce_ord", sa.String(length=10), nullable=False),
        sa.Column("clause", sa.String(length=100), nullable=False),
        sa.Column("value", sa.String(length=100), nullable=False),
        sa.Column("unit", sa.String(length=20), nullable=True),
        sa.Column("baseline", sa.String(length=200), nullable=True),
        sa.Column("level", sa.String(length=20), nullable=False),
        sa.Column("file_id", PK, nullable=True),
        sa.Column("location", sa.String(length=100), nullable=True),
        sa.Column("quote", sa.Text(), nullable=True),
        sa.Column("method", sa.String(length=20), nullable=False),
        sa.Column("rule_version", sa.String(length=20), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["file_id"],
            ["bid_attachment_files.id"],
            name="fk_bid_risk_findings_file_id",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id"),
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_unicode_ci",
    )
    op.create_index(
        "ix_bid_risk_findings_notice",
        "bid_risk_findings",
        ["bid_ntce_no", "bid_ntce_ord"],
        unique=False,
    )


CREATORS = {
    "bid_attachment_files": _create_bid_attachment_files,
    "bid_attachment_texts": _create_bid_attachment_texts,
    "bid_risk_findings": _create_bid_risk_findings,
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
