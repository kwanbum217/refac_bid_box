"""전체 로그아웃 세대의 DB 정본 시험.

정본: .orca/capsules/task_b99779b7e7fc/capsule.yaml.
 - 세대의 정본은 accounts_session_generation 이고 Redis 에 세대 복사본을 두지 않는다.
 - 세션 판정은 매번 DB 정본 행을 기본 키로 한 번 읽어 비교한다.
 - Redis 를 비워도 이미 무효화한 세션은 되살아나지 않는다.
 - 행 없는 사용자는 0 이고 캐시하지 않는다.
 - 연속 전체 로그아웃은 세대를 1, 2 로 올린다.
 - 사용자가 삭제되면 세대 행도 CASCADE 로 사라진다.
 - DB 조회·저장 실패는 0 이나 값 모름으로 바꾸지 않고 저장소 장애로 알린다.
"""

from __future__ import annotations

import json

import pytest
from sqlalchemy import create_engine, event, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from src.app.core import security
from src.app.core.db import Base
from src.app.core.security import (
    SESSION_CACHE_PREFIX,
    SESSION_TTL_SECONDS,
    SessionStoreUnavailable,
    create_session,
    invalidate_all_sessions,
    read_session,
)
from src.app.core.timeutil import utcnow
from src.app.models.accounts import CustomUser, SessionGeneration
from tests.conftest import InMemoryRedis, StubRedisConnection


class _GenerationEnv:
    def __init__(self, session: Session, session_open_count: dict[str, int]) -> None:
        self.session = session
        self.session_open_count = session_open_count


@pytest.fixture(autouse=True)
def _reset_local_sessions(monkeypatch):
    """Redis 대체 저장소(프로세스 로컬 dict)를 시험마다 비웁니다."""
    monkeypatch.setattr(security.session_store, "_local", {})


@pytest.fixture
def fake_redis(monkeypatch):
    """session_store 의 Redis 연결을 공용 인메모리 대역으로 바꿉니다."""
    client = InMemoryRedis()
    monkeypatch.setattr(security.session_store, "_conn", StubRedisConnection(client))
    return client


@pytest.fixture
def generation_env(monkeypatch):
    """FK CASCADE 가 켜진 인메모리 DB 로 SessionLocal 을 바꿔 끼웁니다.

    운영 코드는 src/app/core/security.py 안에서 SessionLocal 로 세션을 직접
    열므로, 같은 엔진을 내주는 팩터로 바꾸고 호출 횟수를 세어 요청 경로가
    매번 DB 를 치는지 확인합니다.
    """
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    @event.listens_for(engine, "connect")
    def _enable_foreign_keys(dbapi_connection, _record) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autocommit=False, autoflush=False)
    session_open_count = {"count": 0}

    def counting_factory() -> Session:
        session_open_count["count"] += 1
        return factory()

    monkeypatch.setattr(security, "SessionLocal", counting_factory)
    session = factory()
    yield _GenerationEnv(session, session_open_count)
    session.close()
    Base.metadata.drop_all(engine)
    engine.dispose()


def _create_user(db: Session, username: str) -> CustomUser:
    user = CustomUser(
        username=username,
        password="pbkdf2_sha256$1$testsalt$testhash",
        email=f"{username}@example.com",
        nickname=username,
        is_active=True,
        is_staff=False,
        is_superuser=False,
        date_joined=utcnow(),
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def _stored_generation(db: Session, user_id: int) -> int | None:
    return db.execute(
        select(SessionGeneration.generation).where(SessionGeneration.user_id == user_id)
    ).scalar_one_or_none()


def _has_generation_cache_key(fake_redis: InMemoryRedis) -> bool:
    return any("user_epoch" in key for key in fake_redis.store)


def test_flushed_generation_key_does_not_revive_invalidated_session(generation_env, fake_redis):
    """Redis 세대 캐시가 없어도 DB 정본 기준으로 옛 세션은 파기된다."""
    user = _create_user(generation_env.session, "gen_flush")
    token = create_session(user.id, user.username)
    assert not _has_generation_cache_key(fake_redis)

    assert invalidate_all_sessions(user.id) == 1
    session_key = f"{SESSION_CACHE_PREFIX}{token}"
    for key in list(fake_redis.store):
        if key != session_key:
            fake_redis.store.pop(key, None)
    assert session_key in fake_redis.store

    assert read_session(token) is None
    assert session_key not in fake_redis.store
    assert not _has_generation_cache_key(fake_redis)

    fresh_token = create_session(user.id, user.username)
    assert read_session(fresh_token) == {"user_id": user.id, "username": user.username}


def test_each_session_validation_reads_database_once_without_redis_cache(
    generation_env, fake_redis
):
    """세션 판정은 매번 DB 정본 행을 기본 키로 한 번만 읽는다."""
    user = _create_user(generation_env.session, "gen_read")
    token = create_session(user.id, user.username)
    before = generation_env.session_open_count["count"]

    assert read_session(token) == {"user_id": user.id, "username": user.username}
    assert generation_env.session_open_count["count"] == before + 1
    assert read_session(token) == {"user_id": user.id, "username": user.username}
    assert generation_env.session_open_count["count"] == before + 2
    assert not _has_generation_cache_key(fake_redis)


def test_missing_row_reads_zero_every_time_and_is_not_cached(generation_env, fake_redis):
    """행 없는 사용자는 매번 0 이고 캐시하지 않는다."""
    user = _create_user(generation_env.session, "gen_zero")
    opened = generation_env.session_open_count["count"]

    assert security.session_store.current_generation(user.id) == 0
    assert generation_env.session_open_count["count"] == opened + 1
    assert security.session_store.current_generation(user.id) == 0
    assert generation_env.session_open_count["count"] == opened + 2
    assert not _has_generation_cache_key(fake_redis)


def test_consecutive_bumps_increment_db_without_redis_generation_key(generation_env, fake_redis):
    """연속 전체 로그아웃은 세대를 1, 2 로 올리고 Redis 캐시를 쓰지 않는다."""
    user = _create_user(generation_env.session, "gen_bump")

    assert invalidate_all_sessions(user.id) == 1
    assert invalidate_all_sessions(user.id) == 2

    assert _stored_generation(generation_env.session, user.id) == 2
    assert not _has_generation_cache_key(fake_redis)


def test_deleting_user_cascades_generation_row(generation_env, fake_redis):
    """사용자가 삭제되면 세대 행도 CASCADE 로 함께 사라진다."""
    user = _create_user(generation_env.session, "gen_cascade")
    invalidate_all_sessions(user.id)
    db = generation_env.session
    assert _stored_generation(db, user.id) == 1

    db.delete(user)
    db.commit()

    assert _stored_generation(db, user.id) is None


def test_db_read_failure_is_fail_closed_and_keeps_session(generation_env, fake_redis, monkeypatch):
    """DB 조회 실패를 0 이나 값 모름으로 바꾸지 않고 503 장애로 알리며 세션을 지우지 않는다."""
    user = _create_user(generation_env.session, "gen_db_read_fail")
    token = create_session(user.id, user.username)
    session_key = f"{SESSION_CACHE_PREFIX}{token}"

    def unavailable_session() -> Session:
        raise OperationalError("SELECT generation", {}, Exception("DB 사용 불가"))

    monkeypatch.setattr(security, "SessionLocal", unavailable_session)

    with pytest.raises(SessionStoreUnavailable):
        security.session_store.current_generation(777001)
    with pytest.raises(SessionStoreUnavailable):
        security.session_store.current_generation_strict(777001)
    with pytest.raises(SessionStoreUnavailable):
        create_session(777001, "cannot-issue")
    with pytest.raises(SessionStoreUnavailable):
        read_session(token)
    assert session_key in fake_redis.store


def test_db_write_failure_is_fail_closed(monkeypatch, fake_redis):
    """DB 저장에 실패하면 무효화를 삼키지 않고 저장소 장애로 실패시킨다."""

    def unavailable_session() -> Session:
        raise OperationalError("INSERT generation", {}, Exception("DB 사용 불가"))

    monkeypatch.setattr(security, "SessionLocal", unavailable_session)

    with pytest.raises(SessionStoreUnavailable):
        invalidate_all_sessions(777002)


def test_negative_generation_is_normalized_to_zero_and_legacy_session_is_zero(
    generation_env, fake_redis
):
    """0 이하 세대는 발급 시 0 으로 정규화하고 세대 필드 없는 옛 세션은 세대 0 이다."""
    user = _create_user(generation_env.session, "gen_negative")
    generation_env.session.add(SessionGeneration(user_id=user.id, generation=-5))
    generation_env.session.commit()

    token = create_session(user.id, user.username)
    payload = json.loads(fake_redis.store[f"{SESSION_CACHE_PREFIX}{token}"])
    assert payload["generation"] == 0
    assert read_session(token) == {"user_id": user.id, "username": user.username}

    legacy_token = "legacy-token"  # noqa: S105
    security.session_store.create(
        legacy_token,
        {"user_id": user.id, "username": user.username},
        SESSION_TTL_SECONDS,
    )
    assert read_session(legacy_token) == {"user_id": user.id, "username": user.username}
    assert invalidate_all_sessions(user.id) == 1
    assert read_session(legacy_token) is None
