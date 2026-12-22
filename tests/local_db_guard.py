"""단위 시험의 로컬 운영 DB 접속 차단기.

conftest.py 는 `conftest` 와 `tests.conftest` 두 이름으로 적재될 수 있습니다. 차단기와
현재 시험의 표지 상태를 이 모듈 하나에 두어 이벤트가 중복 등록되지 않게 합니다.
"""

from __future__ import annotations

import os

from sqlalchemy import event
from sqlalchemy.engine import URL, Engine, make_url
from sqlalchemy.exc import SQLAlchemyError

from src.app.core.config import settings as _settings

_LOCAL_DB_HOSTS = frozenset({"127.0.0.1", "localhost", "::1", "db"})
_LOCAL_DB_ALLOW_MARKERS = frozenset(
    {"allow_local_db", "data_assets", "mysql_integration", "mysql_real"}
)
active_markers: frozenset[str] = frozenset()


def _production_database_names() -> frozenset[str]:
    names = {"procurement"}
    raw = getattr(_settings, "DATABASE_URL", "") or ""
    if raw:
        try:
            url = make_url(raw)
        except Exception:
            url = None
        if url is not None and url.get_backend_name() in {"mysql", "mariadb"} and url.database:
            names.add(url.database)
    db_name = getattr(_settings, "DB_NAME", None)
    if db_name:
        names.add(db_name)
    return frozenset(names)


_PRODUCTION_DATABASE_NAMES = _production_database_names()


def _explicit_local_test_db_targets() -> list[URL]:
    targets: list[URL] = []
    for env_name in ("MYSQL_TEST_URL", "TEST_DATABASE_URL"):
        raw = os.getenv(env_name)
        if not raw:
            continue
        try:
            url = make_url(raw)
        except Exception:
            url = None
        if url is None or url.get_backend_name() not in {"mysql", "mariadb"}:
            continue
        targets.append(url)
    return targets


def _local_db_block_message(
    dialect_name: str,
    host: str | None,
    port: int | None,
    database: str | None,
    markers: frozenset[str],
) -> str | None:
    if dialect_name not in {"mysql", "mariadb"}:
        return None
    if host not in _LOCAL_DB_HOSTS and host:
        return None
    if not database or database not in _PRODUCTION_DATABASE_NAMES:
        return None
    if database == "mysql" or database.startswith("test_mysql_real_"):
        return None
    if markers & _LOCAL_DB_ALLOW_MARKERS:
        return None
    target_port = port or 3306
    for target in _explicit_local_test_db_targets():
        if target.database is not None and target.database != database:
            continue
        if (target.host or "") not in _LOCAL_DB_HOSTS:
            continue
        if (target.port or 3306) != target_port:
            continue
        return None
    return (
        "단위 시험이 로컬 운영 DB 에 접속하려 해 차단했습니다 "
        f"(host={host or 'localhost'}, port={target_port}, database={database}). "
        "실제 MySQL 이 필요하면 MYSQL_TEST_URL 이나 test_mysql_real_* 전용 스키마를 쓰고, "
        "의도한 접속이면 @pytest.mark.allow_local_db 를 붙이십시오."
    )


class LocalProductionDatabaseBlockedError(RuntimeError, SQLAlchemyError):
    """단위 시험이 로컬 운영 DB 에 접속하려 할 때 즉시 알리기 위한 예외입니다."""


def _guard_local_production_db_connect(dialect, conn_rec, cargs, cparams) -> None:
    message = _local_db_block_message(
        dialect.name,
        cparams.get("host"),
        cparams.get("port"),
        cparams.get("database"),
        active_markers,
    )
    if message:
        raise LocalProductionDatabaseBlockedError(message)


event.listen(Engine, "do_connect", _guard_local_production_db_connect)
