"""인증·세션·요청 제한·입력 검증 결함 19건 회귀 시험."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import threading
import time
from typing import Any
from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from pydantic import BaseModel, ValidationError
from sqlalchemy.exc import IntegrityError, OperationalError

from src.app.core import security
from src.app.core.config import Settings
from src.app.core.origin_guard import is_origin_allowed, origin_of
from src.app.core.security import (
    SESSION_CACHE_PREFIX,
    SESSION_TTL_SECONDS,
    SessionStoreUnavailable,
    create_session,
    csrf_tokens_match,
    invalidate_all_sessions,
    read_session,
    session_store,
)
from src.app.main import create_app
from src.app.services.auth_forms import BoundField
from src.app.services.automation_tokens import (
    AutomationError,
    make_callback_token,
    resolve_confirmation_token,
    verify_callback_token,
)
from tests.conftest import FailingRedis, InMemoryRedis, StubRedisConnection
from tests.test_csrf import csrf_form


@pytest.fixture(autouse=True)
def _reset_local_sessions(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(session_store, "_local", {})


def _isolated_session_store(monkeypatch: pytest.MonkeyPatch, fake: Any) -> StubRedisConnection:
    connection = StubRedisConnection(fake)
    monkeypatch.setattr(session_store, "_conn", connection)
    return connection


def _session_key(token: str) -> str:
    return f"{SESSION_CACHE_PREFIX}{token}"


def _has_generation_cache_key(fake: InMemoryRedis) -> bool:
    return any("user_epoch" in key for key in fake.store)


class _Clock:
    def __init__(self, now: float = 1_700_000_000.0) -> None:
        self.now = now

    def time(self) -> float:
        return self.now


def _create_user_row(db: Any, username: str) -> Any:
    from src.app.models.accounts import CustomUser

    user = CustomUser(
        username=username,
        password=security.make_password("StrongPass123!!"),
        nickname=username,
        email=f"{username}@example.com",
        is_active=True,
        is_staff=False,
        is_superuser=False,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


# --------------------------------------------------------------------------- #
# (1) 세션 세대는 DB 정본만 읽고, Redis 세대 복사본을 두지 않는다
# --------------------------------------------------------------------------- #


def test_session_validation_reads_db_every_time_without_generation_cache(
    isolated_db, monkeypatch: pytest.MonkeyPatch
):
    fake = InMemoryRedis()
    _isolated_session_store(monkeypatch, fake)
    user = _create_user_row(isolated_db, "session-db-read")
    token = create_session(user.id, user.username)
    assert not _has_generation_cache_key(fake)

    import src.app.core.security as security_module

    original_session_local = security_module.SessionLocal
    opened = {"count": 0}

    def counting_session_local():
        opened["count"] += 1
        return original_session_local()

    monkeypatch.setattr(security_module, "SessionLocal", counting_session_local)
    assert read_session(token) == {"user_id": user.id, "username": user.username}
    assert read_session(token) == {"user_id": user.id, "username": user.username}
    assert opened["count"] == 2
    assert not _has_generation_cache_key(fake)


def test_create_session_db_failure_does_not_create_session(
    isolated_db, monkeypatch: pytest.MonkeyPatch
):
    fake = InMemoryRedis()
    _isolated_session_store(monkeypatch, fake)

    def unavailable_session() -> Any:
        raise OperationalError("SELECT generation", {}, Exception("DB 사용 불가"))

    monkeypatch.setattr(security, "SessionLocal", unavailable_session)
    with pytest.raises(SessionStoreUnavailable):
        create_session(91, "db-fail-issue")
    assert fake.store == {}


def test_read_session_db_failure_keeps_session_and_raises(
    isolated_db, monkeypatch: pytest.MonkeyPatch
):
    fake = InMemoryRedis()
    _isolated_session_store(monkeypatch, fake)
    user = _create_user_row(isolated_db, "session-db-fail-read")
    token = create_session(user.id, user.username)
    assert not _has_generation_cache_key(fake)
    key = _session_key(token)

    def unavailable_session() -> Any:
        raise OperationalError("SELECT generation", {}, Exception("DB 사용 불가"))

    monkeypatch.setattr(security, "SessionLocal", unavailable_session)
    with pytest.raises(SessionStoreUnavailable):
        read_session(token)
    assert key in fake.store


def test_invalidate_all_sessions_bumps_db_without_touching_redis(
    isolated_db, monkeypatch: pytest.MonkeyPatch
):
    fake = InMemoryRedis()
    _isolated_session_store(monkeypatch, fake)
    user = _create_user_row(isolated_db, "session-bump-db-only")
    token = create_session(user.id, user.username)

    fake_client = MagicMock()
    monkeypatch.setattr(session_store, "_conn", StubRedisConnection(fake_client))
    assert invalidate_all_sessions(user.id) == 1
    assert fake_client.mock_calls == []

    _isolated_session_store(monkeypatch, fake)
    assert read_session(token) is None
    fresh = create_session(user.id, user.username)
    assert read_session(fresh) == {"user_id": user.id, "username": user.username}


def test_negative_generation_is_normalized_to_zero_on_issue(
    isolated_db, monkeypatch: pytest.MonkeyPatch
):
    from src.app.models.accounts import SessionGeneration

    fake = InMemoryRedis()
    _isolated_session_store(monkeypatch, fake)
    user = _create_user_row(isolated_db, "session-negative-gen")
    isolated_db.add(SessionGeneration(user_id=user.id, generation=-5))
    isolated_db.commit()

    token = create_session(user.id, user.username)
    payload = json.loads(fake.store[_session_key(token)])
    assert payload["generation"] == 0
    assert read_session(token) == {"user_id": user.id, "username": user.username}


def test_old_session_without_generation_is_zero_and_invalidated_by_logout_all(
    isolated_db, monkeypatch: pytest.MonkeyPatch
):
    fake = InMemoryRedis()
    _isolated_session_store(monkeypatch, fake)
    user = _create_user_row(isolated_db, "session-legacy-gen")
    token = "legacy-session-token"  # noqa: S105
    session_store.create(
        token, {"user_id": user.id, "username": user.username}, SESSION_TTL_SECONDS
    )
    assert read_session(token) == {"user_id": user.id, "username": user.username}

    invalidate_all_sessions(user.id)
    assert read_session(token) is None
    assert not _has_generation_cache_key(fake)


# --------------------------------------------------------------------------- #
# (2) 활동 시각 갱신은 SET XX KEEPTTL 한 번만, 실패하면 요청 실패
# --------------------------------------------------------------------------- #


def test_activity_refresh_uses_single_xx_keepttl_and_keeps_deadline(
    isolated_db, monkeypatch: pytest.MonkeyPatch
):
    clock = _Clock()
    monkeypatch.setattr(security, "time", clock)
    monkeypatch.setattr(security, "SESSION_ACTIVITY_REFRESH_SECONDS", 30)
    fake = InMemoryRedis(now_fn=lambda: clock.now)
    _isolated_session_store(monkeypatch, fake)
    user = _create_user_row(isolated_db, "activity-refresh-ttl")
    token = create_session(user.id, user.username)
    key = _session_key(token)
    original_deadline = fake.deadlines[key]
    clock.now += 31

    assert read_session(token) == {"user_id": user.id, "username": user.username}
    assert fake.deadlines[key] == original_deadline
    assert not _has_generation_cache_key(fake)
    assert invalidate_all_sessions(user.id) == 1
    assert not _has_generation_cache_key(fake)


def test_session_generation_must_match_db_exactly(isolated_db, monkeypatch: pytest.MonkeyPatch):
    from sqlalchemy import delete, select

    from src.app.models.accounts import SessionGeneration

    fake = InMemoryRedis()
    _isolated_session_store(monkeypatch, fake)
    user = _create_user_row(isolated_db, "session-generation-exact")
    token = create_session(user.id, user.username)
    key = _session_key(token)
    payload = json.loads(fake.store[key])
    assert payload["generation"] == 0

    # 세대를 올리지 않고 Redis 세대만 높이면(저장 세대 > DB 세대) 거부하고 파기합니다.
    payload["generation"] = 2
    fake.store[key] = json.dumps(payload)
    assert read_session(token) is None
    assert key not in fake.store

    # DB 세대와 저장 세대가 정확히 같을 때만 통과합니다.
    isolated_db.add(SessionGeneration(user_id=user.id, generation=2))
    isolated_db.commit()
    matched = create_session(user.id, user.username)
    matched_payload = json.loads(fake.store[_session_key(matched)])
    assert matched_payload["generation"] == 2
    assert read_session(matched) == {"user_id": user.id, "username": user.username}

    # DB 세대가 다시 낮아지면 저장 세대가 더 높아도 거부하고 파기합니다.
    isolated_db.execute(delete(SessionGeneration).where(SessionGeneration.user_id == user.id))
    isolated_db.commit()
    assert (
        isolated_db.execute(
            select(SessionGeneration).where(SessionGeneration.user_id == user.id)
        ).scalar_one_or_none()
        is None
    )
    matched_key = _session_key(matched)
    assert read_session(matched) is None
    assert matched_key not in fake.store


def test_activity_refresh_does_not_revive_session_deleted_by_logout(
    isolated_db, monkeypatch: pytest.MonkeyPatch
):
    clock = _Clock()
    monkeypatch.setattr(security, "time", clock)
    monkeypatch.setattr(security, "SESSION_ACTIVITY_REFRESH_SECONDS", 30)
    fake = InMemoryRedis(now_fn=lambda: clock.now)
    _isolated_session_store(monkeypatch, fake)
    user = _create_user_row(isolated_db, "activity-logout-race")
    token = create_session(user.id, user.username)
    key = _session_key(token)
    clock.now += 31

    def logout_just_before_write(write_key: str) -> None:
        if write_key == key:
            session_store.destroy(token)

    fake.before_set = logout_just_before_write
    assert read_session(token) is None
    assert key not in fake.store
    assert not _has_generation_cache_key(fake)
    clock.now += 31
    assert read_session(token) is None
    clock.now += 86400
    assert read_session(token) is None
    assert invalidate_all_sessions(user.id) == 1
    assert not _has_generation_cache_key(fake)


def test_activity_refresh_failure_fails_request_without_ttl_fallback(
    isolated_db, monkeypatch: pytest.MonkeyPatch
):
    clock = _Clock()
    monkeypatch.setattr(security, "time", clock)
    monkeypatch.setattr(security, "SESSION_ACTIVITY_REFRESH_SECONDS", 30)
    fake = InMemoryRedis(now_fn=lambda: clock.now)
    _isolated_session_store(monkeypatch, fake)
    user = _create_user_row(isolated_db, "activity-refresh-fail")
    token = create_session(user.id, user.username)
    clock.now += 31

    def failing_set(*args: Any, **kwargs: Any) -> bool:
        raise RuntimeError("set 실패")

    monkeypatch.setattr(fake, "set", failing_set)
    with pytest.raises(SessionStoreUnavailable):
        read_session(token)


# --------------------------------------------------------------------------- #
# (3) 세션 연산 도중 다른 요청이 끼어드는 네 경합 시험 + 31초/하루 뒤 무효 확인
# --------------------------------------------------------------------------- #


def test_read_during_bump_uses_database_not_stale_cache(
    isolated_db, monkeypatch: pytest.MonkeyPatch
):
    clock = _Clock()
    monkeypatch.setattr(security, "time", clock)
    fake = InMemoryRedis(now_fn=lambda: clock.now)
    _isolated_session_store(monkeypatch, fake)
    user = _create_user_row(isolated_db, "read-logout-all-race")
    token = create_session(user.id, user.username)
    original = security.SessionStore._read_persisted_generation
    interleaved = {"done": False}

    def racing_read(self: Any, user_id: int) -> int:
        if not interleaved["done"]:
            interleaved["done"] = True
            invalidate_all_sessions(user_id)
        return original(user_id)

    monkeypatch.setattr(security.SessionStore, "_read_persisted_generation", racing_read)
    assert read_session(token) is None
    assert not _has_generation_cache_key(fake)
    clock.now += 31
    assert read_session(token) is None
    clock.now += 86400
    assert read_session(token) is None


def test_request_reading_generation_before_logout_commit_is_allowed_once(
    isolated_db, monkeypatch: pytest.MonkeyPatch
):
    fake = InMemoryRedis()
    _isolated_session_store(monkeypatch, fake)
    user = _create_user_row(isolated_db, "read-before-logout-commit")
    token = create_session(user.id, user.username)
    original = security.SessionStore._read_persisted_generation
    raced = {"done": False}

    def read_then_commit_logout(self: Any, user_id: int) -> int:
        generation = original(user_id)
        if not raced["done"]:
            raced["done"] = True
            invalidate_all_sessions(user_id)
        return generation

    monkeypatch.setattr(
        security.SessionStore, "_read_persisted_generation", read_then_commit_logout
    )
    assert read_session(token) == {"user_id": user.id, "username": user.username}
    assert read_session(token) is None


def test_generation_cache_never_regresses_under_interleaved_bumps(
    isolated_db, monkeypatch: pytest.MonkeyPatch
):
    clock = _Clock()
    monkeypatch.setattr(security, "time", clock)
    fake = InMemoryRedis(now_fn=lambda: clock.now)
    _isolated_session_store(monkeypatch, fake)
    user = _create_user_row(isolated_db, "create-logout-all-race")
    original = security.SessionStore._read_persisted_generation
    interleaved = {"done": False}

    def racing_read(self: Any, user_id: int) -> int:
        value = original(user_id)
        if not interleaved["done"]:
            interleaved["done"] = True
            invalidate_all_sessions(user_id)
        return value

    monkeypatch.setattr(security.SessionStore, "_read_persisted_generation", racing_read)
    token = create_session(user.id, user.username)
    assert not _has_generation_cache_key(fake)
    assert read_session(token) is None
    clock.now += 31
    assert read_session(token) is None
    clock.now += 86400
    assert read_session(token) is None


def test_legacy_session_interleaved_with_logout_all_rejects_session(
    isolated_db, monkeypatch: pytest.MonkeyPatch
):
    clock = _Clock()
    monkeypatch.setattr(security, "time", clock)
    fake = InMemoryRedis(now_fn=lambda: clock.now)
    _isolated_session_store(monkeypatch, fake)
    user = _create_user_row(isolated_db, "legacy-logout-all-race")
    token = "legacy-race-token"  # noqa: S105
    session_store.create(
        token, {"user_id": user.id, "username": user.username}, SESSION_TTL_SECONDS
    )
    original = security.SessionStore._read_persisted_generation
    interleaved = {"done": False}

    def racing_read(self: Any, user_id: int) -> int:
        if not interleaved["done"]:
            interleaved["done"] = True
            invalidate_all_sessions(user_id)
        return original(user_id)

    monkeypatch.setattr(security.SessionStore, "_read_persisted_generation", racing_read)
    assert read_session(token) is None
    assert not _has_generation_cache_key(fake)
    clock.now += 31
    assert read_session(token) is None
    clock.now += 86400
    assert read_session(token) is None


def test_activity_refresh_interleaved_with_logout_all_rejects_old_session(
    isolated_db, monkeypatch: pytest.MonkeyPatch
):
    clock = _Clock()
    monkeypatch.setattr(security, "time", clock)
    monkeypatch.setattr(security, "SESSION_ACTIVITY_REFRESH_SECONDS", 30)
    fake = InMemoryRedis(now_fn=lambda: clock.now)
    _isolated_session_store(monkeypatch, fake)
    user = _create_user_row(isolated_db, "refresh-logout-all-race")
    token = create_session(user.id, user.username)
    clock.now += 31

    def logout_all_before_write(write_key: str) -> None:
        if write_key == _session_key(token):
            invalidate_all_sessions(user.id)

    fake.before_set = logout_all_before_write
    read_session(token)
    assert not _has_generation_cache_key(fake)
    clock.now += 31
    assert read_session(token) is None
    clock.now += 86400
    assert read_session(token) is None


# --------------------------------------------------------------------------- #
# (4) 요청 제한 검사와 증가는 원자적이며, 기록 함수는 검사 증가를 되풀이하지 않는다
# --------------------------------------------------------------------------- #


def test_anonymous_limiter_check_increments_atomically_and_record_is_noop(
    monkeypatch: pytest.MonkeyPatch,
):
    clock = _Clock()
    fake = InMemoryRedis(now_fn=lambda: clock.now)
    limiter = security.AnonymousAPIRateLimiter(connection=StubRedisConnection(fake))
    key = limiter._key("203.0.113.30")
    limiter.check_rate_limit("203.0.113.30")
    assert fake.store[key] == "1"
    assert not hasattr(limiter, "_reservations")
    limiter.record_request("203.0.113.30")
    assert fake.store[key] == "1"
    assert not hasattr(security, "_RATE_LIMIT_PENDING_LOCK")

    fallback_client = MagicMock()
    fallback_client.eval.return_value = None
    fallback_client.get.return_value = None
    fallback_limiter = security.AnonymousAPIRateLimiter(
        connection=StubRedisConnection(fallback_client)
    )
    fallback_limiter.check_rate_limit("203.0.113.30")
    fallback_client.get.assert_not_called()
    fallback_client.pipeline.assert_not_called()


def test_authenticated_limiter_expires_only_at_window_start():
    clock = _Clock()
    fake = InMemoryRedis(now_fn=lambda: clock.now)
    limiter = security.AuthenticatedAPIRateLimiter(connection=StubRedisConnection(fake))
    blocked: list[int] = []
    for index in range(121):
        clock.now = 1_700_000_000.0 + index * 2
        try:
            limiter.check_rate_limit(77)
            limiter.record_request(77)
        except HTTPException as exc:
            blocked.append(exc.status_code)

    assert blocked == []


def test_concurrent_anonymous_quota_requests_cannot_exceed_limit(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(security.settings, "ANONYMOUS_API_RATE_LIMIT_MAX_REQUESTS", 3)
    fake = InMemoryRedis()
    barrier = threading.Barrier(10, timeout=5)

    def wait_for_quota(script: str, numkeys: int) -> None:
        if script == security._QUOTA_ACQUIRE_SCRIPT:
            barrier.wait(timeout=5)

    fake.before_eval = wait_for_quota
    limiter = security.AnonymousAPIRateLimiter(connection=StubRedisConnection(fake))
    allowed: list[int] = []
    errors: list[BaseException] = []

    def worker(index: int) -> None:
        try:
            limiter.check_rate_limit("203.0.113.10")
            limiter.record_request("203.0.113.10")
            allowed.append(index)
        except HTTPException:
            pass
        except BaseException as exc:  # pragma: no cover - 진단용
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(index,)) for index in range(10)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)

    assert errors == []
    assert len(allowed) == 3


def test_concurrent_login_attempts_cannot_exceed_failure_limit(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(security.settings, "AUTH_RATE_LIMIT_IP_MAX_ATTEMPTS", 3)
    fake = InMemoryRedis()
    barrier = threading.Barrier(8, timeout=5)

    def wait_for_quota(script: str, numkeys: int) -> None:
        if script == security._LOGIN_CHECK_SCRIPT:
            barrier.wait(timeout=5)

    fake.before_eval = wait_for_quota
    limiter = security.LoginRateLimiter(connection=StubRedisConnection(fake))
    passed: list[int] = []
    errors: list[BaseException] = []

    def worker(index: int) -> None:
        try:
            reservation = limiter.check_rate_limit("198.51.100.7", f"user-{index}")
            limiter.record_failure("198.51.100.7", f"user-{index}", reservation)
            passed.append(index)
        except HTTPException:
            pass
        except BaseException as exc:  # pragma: no cover - 진단용
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(index,)) for index in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)

    assert errors == []
    assert len(passed) == 3
    assert fake.scard(security.RATE_LIMIT_IP_PREFIX + "198.51.100.7") == 3


def test_login_check_counts_attempt_and_failure_only_extends_lockout(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(security.settings, "AUTH_RATE_LIMIT_LOCKOUT_SECONDS", 300)
    clock = _Clock()
    fake = InMemoryRedis(now_fn=lambda: clock.now)
    limiter = security.LoginRateLimiter(connection=StubRedisConnection(fake))
    ip_key = security.RATE_LIMIT_IP_PREFIX + "198.51.100.11"
    account_key = security.RATE_LIMIT_ACCOUNT_PREFIX + "attempt-user"

    reservation = limiter.check_rate_limit("198.51.100.11", "attempt-user")
    assert getattr(reservation, "attempt_id", None) is not None
    assert fake.scard(ip_key) == 1
    assert fake.scard(account_key) == 1
    assert fake.sismember(ip_key, reservation.attempt_id) == 1
    assert fake.sismember(account_key, reservation.attempt_id) == 1
    assert not hasattr(limiter, "_reservations")
    assert not hasattr(security, "_RATE_LIMIT_PENDING_LOCK")
    deadline = fake.deadlines[ip_key]
    clock.now += 10
    limiter.record_failure("198.51.100.11", "attempt-user", reservation)
    assert fake.scard(ip_key) == 1
    assert fake.scard(account_key) == 1
    assert fake.deadlines[ip_key] == deadline + 10


def test_login_success_subtracts_reservation_leaving_later_failures(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(security.settings, "AUTH_RATE_LIMIT_IP_MAX_ATTEMPTS", 10)
    monkeypatch.setattr(security.settings, "AUTH_RATE_LIMIT_ACCOUNT_MAX_ATTEMPTS", 10)
    fake = InMemoryRedis()
    limiter = security.LoginRateLimiter(connection=StubRedisConnection(fake))
    ip = "198.51.100.12"
    username = "reservation-user"
    ip_key = security.RATE_LIMIT_IP_PREFIX + ip
    account_key = security.RATE_LIMIT_ACCOUNT_PREFIX + username
    first = limiter.check_rate_limit(ip, username)
    assert getattr(first, "attempt_id", None) is not None
    limiter.record_failure(ip, username, first)
    second = limiter.check_rate_limit(ip, username)
    assert getattr(second, "attempt_id", None) is not None
    limiter.record_failure(ip, username, second)

    reservation = limiter.check_rate_limit(ip, username)
    assert getattr(reservation, "attempt_id", None)
    later_failure = limiter.check_rate_limit(ip, username)  # 다른 요청이 뒤에 끼어든 실패
    limiter.record_success(ip, username, reservation)
    assert reservation.attempt_id not in fake.sets[account_key]
    assert reservation.attempt_id not in fake.sets[ip_key]
    assert fake.scard(account_key) == 3
    assert fake.scard(ip_key) == 3
    assert later_failure.attempt_id in fake.sets[account_key]
    assert later_failure.attempt_id in fake.sets[ip_key]


def test_login_overlapping_successes_keep_later_failure(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(security.settings, "AUTH_RATE_LIMIT_IP_MAX_ATTEMPTS", 10)
    monkeypatch.setattr(security.settings, "AUTH_RATE_LIMIT_ACCOUNT_MAX_ATTEMPTS", 10)
    monkeypatch.setattr(security.settings, "AUTH_RATE_LIMIT_LOCKOUT_SECONDS", 300)
    fake = InMemoryRedis()
    limiter = security.LoginRateLimiter(connection=StubRedisConnection(fake))
    ip = "198.51.100.21"
    username = "overlap-user"
    ip_key = limiter._ip_key(ip)
    account_key = limiter._account_key(username)

    first = limiter.check_rate_limit(ip, username)
    second = limiter.check_rate_limit(ip, username)
    later_failure = limiter.check_rate_limit(ip, username)
    assert getattr(first, "attempt_id", None) is not None
    assert getattr(second, "attempt_id", None) is not None
    assert getattr(later_failure, "attempt_id", None) is not None
    limiter.record_failure(ip, username, later_failure)
    limiter.record_success(ip, username, second)
    limiter.record_success(ip, username, first)

    assert ip_key.startswith("auth:login:attempts:ip:")
    assert account_key.startswith("auth:login:attempts:account:")
    assert fake.scard(ip_key) == 1
    assert fake.scard(account_key) == 1
    assert fake.sismember(ip_key, later_failure.attempt_id) == 1
    assert fake.sismember(account_key, later_failure.attempt_id) == 1


def test_login_expiry_boundary_keeps_new_epoch_failures_after_stale_success(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(security.settings, "AUTH_RATE_LIMIT_IP_MAX_ATTEMPTS", 10)
    monkeypatch.setattr(security.settings, "AUTH_RATE_LIMIT_ACCOUNT_MAX_ATTEMPTS", 10)
    monkeypatch.setattr(security.settings, "AUTH_RATE_LIMIT_LOCKOUT_SECONDS", 300)
    clock = _Clock()
    fake = InMemoryRedis(now_fn=lambda: clock.now)
    limiter = security.LoginRateLimiter(connection=StubRedisConnection(fake))
    ip = "198.51.100.22"
    username = "expiry-boundary-user"
    ip_key = limiter._ip_key(ip)
    account_key = limiter._account_key(username)

    stale = limiter.check_rate_limit(ip, username)
    assert getattr(stale, "attempt_id", None) is not None
    clock.now += 301
    first = limiter.check_rate_limit(ip, username)
    assert getattr(first, "attempt_id", None) is not None
    limiter.record_failure(ip, username, first)
    second = limiter.check_rate_limit(ip, username)
    assert getattr(second, "attempt_id", None) is not None
    limiter.record_failure(ip, username, second)

    limiter.record_success(ip, username, stale)
    assert fake.scard(ip_key) == 2
    assert fake.scard(account_key) == 2
    assert fake.sismember(ip_key, first.attempt_id) == 1
    assert fake.sismember(ip_key, second.attempt_id) == 1
    assert fake.sismember(account_key, first.attempt_id) == 1
    assert fake.sismember(account_key, second.attempt_id) == 1
    assert fake.sismember(ip_key, stale.attempt_id) == 0
    touched = set(fake.store) | set(fake.zsets) | set(fake.sets)
    assert touched
    assert all(fake.ttl(key) > 0 for key in touched)
    assert all(key in fake.deadlines for key in touched)


def test_login_concurrent_40_requests_preserve_limit_exactly(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(security.settings, "AUTH_RATE_LIMIT_IP_MAX_ATTEMPTS", 7)
    monkeypatch.setattr(security.settings, "AUTH_RATE_LIMIT_ACCOUNT_MAX_ATTEMPTS", 100)
    fake = InMemoryRedis()
    barrier = threading.Barrier(40, timeout=10)

    def wait_for_check(script: str, numkeys: int) -> None:
        if script == security._LOGIN_CHECK_SCRIPT:
            barrier.wait(timeout=10)

    fake.before_eval = wait_for_check
    limiter = security.LoginRateLimiter(connection=StubRedisConnection(fake))
    ip = "198.51.100.23"
    allowed: list[int] = []
    errors: list[BaseException] = []

    def worker(index: int) -> None:
        try:
            reservation = limiter.check_rate_limit(ip, f"user-{index}")
            assert getattr(reservation, "attempt_id", None) is not None
            limiter.record_failure(ip, f"user-{index}", reservation)
            allowed.append(index)
        except HTTPException as exc:
            if exc.status_code != 429:
                errors.append(exc)
        except BaseException as exc:  # pragma: no cover - 진단용
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(index,)) for index in range(40)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=15)

    assert errors == []
    assert len(allowed) == 7
    assert fake.scard(limiter._ip_key(ip)) == 7
    touched = set(fake.store) | set(fake.zsets) | set(fake.sets)
    assert all(fake.ttl(key) > 0 for key in touched)


def test_login_record_failure_and_success_return_503_when_redis_unavailable():
    limiter = security.LoginRateLimiter(connection=StubRedisConnection(None))
    for call in (
        lambda: limiter.record_failure("198.51.100.13", "down-user"),
        lambda: limiter.record_success("198.51.100.13", "down-user", None),
    ):
        with pytest.raises(HTTPException) as exc_info:
            call()
        assert exc_info.value.status_code == 503


def test_login_limiter_write_failure_returns_503():
    limiter = security.LoginRateLimiter(connection=StubRedisConnection(FailingRedis()))

    status_code = None
    try:
        limiter.check_rate_limit("198.51.100.8", "write-fail-user")
    except HTTPException as exc:
        status_code = exc.status_code

    assert status_code == 503


def test_login_failure_extends_lockout_and_success_removes_only_own_attempt(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(security.settings, "AUTH_RATE_LIMIT_IP_MAX_ATTEMPTS", 5)
    monkeypatch.setattr(security.settings, "AUTH_RATE_LIMIT_ACCOUNT_MAX_ATTEMPTS", 3)
    monkeypatch.setattr(security.settings, "AUTH_RATE_LIMIT_LOCKOUT_SECONDS", 300)
    clock = _Clock()
    fake = InMemoryRedis(now_fn=lambda: clock.now)
    limiter = security.LoginRateLimiter(connection=StubRedisConnection(fake))
    ip = "198.51.100.9"
    username = "lockout-user"
    ip_key = security.RATE_LIMIT_IP_PREFIX + ip
    account_key = security.RATE_LIMIT_ACCOUNT_PREFIX + username

    first = limiter.check_rate_limit(ip, username)
    assert getattr(first, "attempt_id", None) is not None
    limiter.record_failure(ip, username, first)
    first_deadline = fake.deadlines[ip_key]
    clock.now += 10
    second = limiter.check_rate_limit(ip, username)
    assert getattr(second, "attempt_id", None) is not None
    limiter.record_failure(ip, username, second)
    assert fake.deadlines[ip_key] == first_deadline + 10

    import inspect

    assert "account_reservation" not in inspect.signature(limiter.record_success).parameters
    reservation = limiter.check_rate_limit(ip, username)
    limiter.record_success(ip, username, reservation)
    assert reservation.attempt_id not in fake.sets[account_key]
    assert reservation.attempt_id not in fake.sets[ip_key]
    assert fake.scard(account_key) == 2
    assert fake.scard(ip_key) == 2
    assert first.attempt_id in fake.sets[account_key]
    assert second.attempt_id in fake.sets[account_key]


def test_login_failure_extends_lockout_and_success_clears_account(
    monkeypatch: pytest.MonkeyPatch,
):
    """이전 이름 호환용이며 새 동작 시험을 그대로 호출한다."""
    test_login_failure_extends_lockout_and_success_removes_only_own_attempt(monkeypatch)


def test_login_account_limit_allows_one_attempt_after_only_e_succeeds(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(security.settings, "AUTH_RATE_LIMIT_IP_MAX_ATTEMPTS", 100)
    monkeypatch.setattr(security.settings, "AUTH_RATE_LIMIT_ACCOUNT_MAX_ATTEMPTS", 5)
    fake = InMemoryRedis()
    limiter = security.LoginRateLimiter(connection=StubRedisConnection(fake))
    ip = "198.51.100.30"
    username = "five-attempt-user"
    account_key = security.RATE_LIMIT_ACCOUNT_PREFIX + username

    reservations = [limiter.check_rate_limit(ip, username) for _ in range(5)]
    limiter.record_success(ip, username, reservations[-1])
    assert fake.scard(account_key) == 4

    first_new = limiter.check_rate_limit(ip, username)
    assert getattr(first_new, "attempt_id", None) is not None
    assert fake.scard(account_key) == 5
    with pytest.raises(HTTPException) as exc_info:
        limiter.check_rate_limit(ip, username)
    assert exc_info.value.status_code == 429


def test_login_expired_reservations_reenter_on_failure_as_two_entries(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(security.settings, "AUTH_RATE_LIMIT_IP_MAX_ATTEMPTS", 100)
    monkeypatch.setattr(security.settings, "AUTH_RATE_LIMIT_ACCOUNT_MAX_ATTEMPTS", 100)
    monkeypatch.setattr(security.settings, "AUTH_RATE_LIMIT_LOCKOUT_SECONDS", 300)
    clock = _Clock()
    fake = InMemoryRedis(now_fn=lambda: clock.now)
    limiter = security.LoginRateLimiter(connection=StubRedisConnection(fake))
    ip = "198.51.100.31"
    username = "expired-pair-user"
    ip_key = security.RATE_LIMIT_IP_PREFIX + ip
    account_key = security.RATE_LIMIT_ACCOUNT_PREFIX + username

    first = limiter.check_rate_limit(ip, username)
    second = limiter.check_rate_limit(ip, username)
    clock.now += 301
    assert fake.scard(ip_key) == 0
    assert fake.scard(account_key) == 0

    limiter.record_failure(ip, username, first)
    limiter.record_failure(ip, username, second)
    assert fake.scard(ip_key) == 2
    assert fake.scard(account_key) == 2
    assert fake.sismember(ip_key, first.attempt_id) == 1
    assert fake.sismember(ip_key, second.attempt_id) == 1
    assert fake.ttl(ip_key) > 0
    assert fake.ttl(account_key) > 0


def test_login_repeated_successes_never_lock_out(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(security.settings, "AUTH_RATE_LIMIT_IP_MAX_ATTEMPTS", 5)
    monkeypatch.setattr(security.settings, "AUTH_RATE_LIMIT_ACCOUNT_MAX_ATTEMPTS", 3)
    fake = InMemoryRedis()
    limiter = security.LoginRateLimiter(connection=StubRedisConnection(fake))
    ip = "198.51.100.32"
    username = "repeated-login-user"
    ip_key = security.RATE_LIMIT_IP_PREFIX + ip
    account_key = security.RATE_LIMIT_ACCOUNT_PREFIX + username

    for _ in range(10):
        reservation = limiter.check_rate_limit(ip, username)
        assert getattr(reservation, "attempt_id", None) is not None
        limiter.record_success(ip, username, reservation)
        assert fake.scard(ip_key) == 0
        assert fake.scard(account_key) == 0


def test_login_lua_script_constants_are_stable():
    assert (
        security._LOGIN_CHECK_SCRIPT
        == """
local attempt_id = ARGV[1]
local window = tonumber(ARGV[2])
local axes = #KEYS
for i = 1, axes do
  local count = redis.call('SCARD', KEYS[i])
  if count >= tonumber(ARGV[i + 2]) then
    return {0, i, count}
  end
end
for i = 1, axes do
  local key = KEYS[i]
  local count = redis.call('SCARD', key)
  redis.call('SADD', key, attempt_id)
  if count == 0 or redis.call('TTL', key) < 0 then
    redis.call('EXPIRE', key, window)
  end
end
return {1}
"""
    )
    assert (
        security._LOGIN_FAILURE_SCRIPT
        == """
local attempt_id = ARGV[1]
local window = tonumber(ARGV[2])
for i = 1, #KEYS do
  local key = KEYS[i]
  if redis.call('SISMEMBER', key, attempt_id) == 0 then
    redis.call('SADD', key, attempt_id)
  end
  redis.call('EXPIRE', key, window)
end
return 1
"""
    )
    assert (
        security._LOGIN_SUCCESS_SCRIPT
        == """
local attempt_id = ARGV[1]
for i = 1, #KEYS do
  redis.call('SREM', KEYS[i], attempt_id)
end
return 1
"""
    )


_QUOTA_ACQUIRE_SCRIPT_COPY = """
for i = 1, #KEYS do
  local current = tonumber(redis.call('GET', KEYS[i]) or '0')
  if current >= tonumber(ARGV[i]) then
    return {0, i, current}
  end
end
local result = {1}
for i = 1, #KEYS do
  local updated = redis.call('INCR', KEYS[i])
  if updated == 1 or redis.call('TTL', KEYS[i]) < 0 then
    redis.call('EXPIRE', KEYS[i], tonumber(ARGV[#KEYS + 1]))
  end
  table.insert(result, updated)
end
return result
"""


def test_quota_lua_script_constant_is_stable():
    assert security._QUOTA_ACQUIRE_SCRIPT == _QUOTA_ACQUIRE_SCRIPT_COPY


class _EvalSpyConnection:
    def __init__(self, inner: InMemoryRedis) -> None:
        self.inner = inner
        self.calls: list[tuple[str, int, tuple[Any, ...]]] = []
        self.started = 0
        self.finished = 0

    def client(self) -> _EvalSpyConnection:
        return self

    def invalidate(self, exc: Exception) -> None:
        return None

    def eval(self, script: str, numkeys: int, *args: Any) -> Any:
        self.started += 1
        self.calls.append((script, numkeys, args))
        try:
            return self.inner.eval(script, numkeys, *args)
        finally:
            self.finished += 1


def test_login_limiter_runs_one_complete_eval_per_phase(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(security.settings, "AUTH_RATE_LIMIT_IP_MAX_ATTEMPTS", 7)
    monkeypatch.setattr(security.settings, "AUTH_RATE_LIMIT_ACCOUNT_MAX_ATTEMPTS", 5)
    monkeypatch.setattr(security.settings, "AUTH_RATE_LIMIT_LOCKOUT_SECONDS", 900)
    fake = InMemoryRedis()
    spy = _EvalSpyConnection(fake)
    limiter = security.LoginRateLimiter(spy)

    reservation = limiter.check_rate_limit("203.0.113.9", "spy-user")
    assert reservation is not None
    assert spy.started == 1
    assert spy.finished == 1
    script, numkeys, args = spy.calls[0]
    assert script == security._LOGIN_CHECK_SCRIPT
    assert numkeys == 2
    assert args[:numkeys] == (
        "auth:login:attempts:ip:203.0.113.9",
        "auth:login:attempts:account:spy-user",
    )
    assert args[numkeys:] == (reservation.attempt_id, "900", "7", "5")

    limiter.record_success("203.0.113.9", "spy-user", reservation)
    assert spy.started == 2
    assert spy.finished == 2
    success_script, success_numkeys, success_args = spy.calls[1]
    assert success_script == security._LOGIN_SUCCESS_SCRIPT
    assert success_numkeys == 2
    assert success_args[success_numkeys:] == (reservation.attempt_id,)


def test_inmemory_redis_matches_login_scripts_by_constant_equality():
    fake = InMemoryRedis()
    with pytest.raises(NotImplementedError):
        fake.eval(
            security._LOGIN_CHECK_SCRIPT + "\n-- ZCARD ZADD ZSCORE ZREMRANGEBYSCORE",
            1,
            "lookalike-key",
            "attempt",
            300,
            5,
        )
    assert fake.eval(security._LOGIN_CHECK_SCRIPT, 1, "exact-key", "attempt", 300, 5) == [1]


# --------------------------------------------------------------------------- #
# (5) 문서 추출·회원가입 제한은 검사가 곧 기록이고 실패는 503
# --------------------------------------------------------------------------- #


def test_document_extraction_check_increments_and_record_is_noop():
    fake = InMemoryRedis()
    limiter = security.DocumentExtractionRateLimiter(connection=StubRedisConnection(fake))
    limiter.check_rate_limit(7, "203.0.113.40")
    user_key = limiter._user_key(7)
    assert fake.store[user_key] == "1"
    assert not hasattr(limiter, "_reservations")
    limiter.record_request(7, "203.0.113.40")
    assert fake.store[user_key] == "1"
    assert not hasattr(security, "_RATE_LIMIT_PENDING_LOCK")


def test_document_extraction_limiter_write_failure_is_503():
    limiter = security.DocumentExtractionRateLimiter(connection=StubRedisConnection(FailingRedis()))
    status_code = None
    try:
        limiter.check_rate_limit(1, "203.0.113.20")
    except HTTPException as exc:
        status_code = exc.status_code
    assert status_code == 503


def test_signup_check_increments_and_record_attempt_is_noop():
    fake = InMemoryRedis()
    limiter = security.SignupRateLimiter(connection=StubRedisConnection(fake))
    limiter.check_rate_limit("203.0.113.41")
    assert fake.store[security.SIGNUP_RATE_LIMIT_PREFIX + "203.0.113.41"] == "1"
    assert not hasattr(limiter, "_reservations")
    limiter.record_attempt("203.0.113.41")
    assert fake.store[security.SIGNUP_RATE_LIMIT_PREFIX + "203.0.113.41"] == "1"
    assert not hasattr(security, "_RATE_LIMIT_PENDING_LOCK")


def test_signup_limiter_write_failure_is_503():
    limiter = security.SignupRateLimiter(connection=StubRedisConnection(FailingRedis()))
    status_code = None
    try:
        limiter.check_rate_limit("203.0.113.21")
    except HTTPException as exc:
        status_code = exc.status_code
    assert status_code == 503


# --------------------------------------------------------------------------- #
# (6) Origin 와인드카드 분기 제거, 설정 정규화
# --------------------------------------------------------------------------- #


def test_origin_guard_does_not_treat_wildcard_entry_as_match():
    assert is_origin_allowed("https://evil.example", "app.example.com", ["*"]) is False


def test_production_rejects_trailing_slash_wildcard_and_normalizes_config():
    with pytest.raises(ValidationError, match="와일드카드"):
        Settings(
            ENVIRONMENT="production",
            DEBUG=False,
            SECRET_KEY="test-only-secret-key-at-least-32-characters",
            DATABASE_URL="mysql+pymysql://app:strong-password@db:3306/procurement",
            DB_PASSWORD="strong-password",
            CORS_ALLOWED_ORIGINS="*/",
            _env_file=None,
        )
    development = Settings(
        ENVIRONMENT="development",
        SECRET_KEY="test-only-secret-key-at-least-32-characters",
        CORS_ALLOWED_ORIGINS=" https://app.example.com/ , http://localhost:5173/ ",
        _env_file=None,
    )
    assert development.cors_allowed_origins == [
        "https://app.example.com/",
        "http://localhost:5173/",
    ]


# --------------------------------------------------------------------------- #
# (11) CSRF 토큰: 비ASCII 는 False, 만료 쿠키는 새로 발급
# --------------------------------------------------------------------------- #


def test_csrf_tokens_match_non_ascii_returns_false():
    result: Any = None
    try:
        result = csrf_tokens_match("한글토큰", "한글토큰")
    except Exception as exc:
        result = exc
    assert result is False


def _expired_csrf_token() -> str:
    timestamp = str(int(time.time()) - security.CSRF_MAX_AGE - 60)
    value = "expired-value"
    payload = f"{value}:{timestamp}"
    digest = hmac.new(
        f"{security.settings.SECRET_KEY}:{security.CSRF_SALT}".encode(),
        payload.encode(),
        hashlib.sha256,
    ).digest()
    signature = base64.urlsafe_b64encode(digest).decode().rstrip("=")
    return f"{payload}:{signature}"


def test_ui_replaces_expired_csrf_cookie_and_keeps_valid_one(client):
    expired = _expired_csrf_token()
    client.cookies.clear()
    client.cookies.set(security.CSRF_COOKIE_NAME, expired)
    response = client.get("/accounts/login/")
    assert response.status_code == 200
    assert "set-cookie" in {key.lower() for key in response.headers}
    assert expired not in response.text

    valid = security.make_csrf_token()
    client.cookies.clear()
    client.cookies.set(security.CSRF_COOKIE_NAME, valid)
    stable = client.get("/accounts/login/")
    assert stable.status_code == 200
    assert "set-cookie" not in {key.lower() for key in stable.headers}
    assert valid in stable.text


# --------------------------------------------------------------------------- #
# (12) 가입 후 세션 발급 실패: 계정은 커밋, 미로그인 상태로 성공 응답
# --------------------------------------------------------------------------- #


def _signup_payload(**overrides: Any) -> dict[str, Any]:
    payload = {
        "username": "signup-session-fail",
        "password1": "StrongPass123!!",
        "password2": "StrongPass123!!",
        "nickname": "테스터",
        "email": "signup-session-fail@example.com",
        "birth_date": "1999-05-17",
        "gender": "F",
        "agree_terms": True,
        "agree_privacy": True,
    }
    payload.update(overrides)
    return payload


def _disable_signup_rate_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(security.signup_rate_limiter, "check_rate_limit", lambda ip: None)
    monkeypatch.setattr(security.signup_rate_limiter, "record_attempt", lambda ip: None)


def test_api_signup_succeeds_without_session_when_store_unavailable(
    client, isolated_db, monkeypatch: pytest.MonkeyPatch
):
    from src.app.api.v1 import accounts as accounts_module

    _disable_signup_rate_limit(monkeypatch)

    def failing_create_session(*args: Any, **kwargs: Any) -> str:
        raise SessionStoreUnavailable("세션 저장소 장애")

    monkeypatch.setattr(accounts_module, "create_session", failing_create_session)
    response = client.post(
        "/api/v1/accounts/signup",
        json=_signup_payload(username="session-fail-api", email="sf-api@example.com"),
    )

    assert response.status_code == 200
    assert response.json()["username"] == "session-fail-api"
    set_cookie = response.headers.get("set-cookie", "").lower()
    assert security.SESSION_COOKIE_NAME in set_cookie
    assert "max-age=0" in set_cookie


def test_ssr_signup_redirects_to_login_when_session_issue_fails(
    client, isolated_db, monkeypatch: pytest.MonkeyPatch
):
    from src.app.api.v1 import accounts as accounts_module

    _disable_signup_rate_limit(monkeypatch)

    def failing_create_session(*args: Any, **kwargs: Any) -> str:
        raise SessionStoreUnavailable("세션 저장소 장애")

    monkeypatch.setattr(accounts_module, "create_session", failing_create_session)
    form = csrf_form(
        client,
        "/accounts/signup/",
        {
            "username": "session-fail-ssr",
            "password1": "StrongPass123!!",
            "password2": "StrongPass123!!",
            "nickname": "테스터",
            "email": "sf-ssr@example.com",
            "birth_date": "1999-05-17",
            "gender": "F",
            "agree_terms": "on",
            "agree_privacy": "on",
        },
    )
    response = client.post("/accounts/signup/", data=form, follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["location"] == "/accounts/login/"
    set_cookie = response.headers.get("set-cookie", "").lower()
    assert security.SESSION_COOKIE_NAME in set_cookie
    assert "max-age=0" in set_cookie


def test_signup_session_failure_clears_existing_login_cookie(
    client, isolated_db, monkeypatch: pytest.MonkeyPatch
):
    from src.app.api.v1 import accounts as accounts_module

    _disable_signup_rate_limit(monkeypatch)
    client.cookies.set(security.SESSION_COOKIE_NAME, "stale-session-value")

    def failing_create_session(*args: Any, **kwargs: Any) -> str:
        raise SessionStoreUnavailable("세션 저장소 장애")

    monkeypatch.setattr(accounts_module, "create_session", failing_create_session)
    form = csrf_form(
        client,
        "/accounts/signup/",
        {
            "username": "session-fail-stale",
            "password1": "StrongPass123!!",
            "password2": "StrongPass123!!",
            "nickname": "테스터",
            "email": "sf-stale@example.com",
            "birth_date": "1999-05-17",
            "gender": "F",
            "agree_terms": "on",
            "agree_privacy": "on",
        },
    )
    response = client.post("/accounts/signup/", data=form, follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["location"] == "/accounts/login/"
    set_cookie = response.headers.get("set-cookie", "").lower()
    assert security.SESSION_COOKIE_NAME in set_cookie
    assert "max-age=0" in set_cookie


def test_signup_session_failure_does_not_leave_user_a_logged_in(
    client, isolated_db, monkeypatch: pytest.MonkeyPatch
):
    from src.app.api.v1 import accounts as accounts_module

    _disable_signup_rate_limit(monkeypatch)
    _create_user_row(isolated_db, "session-owner-a")
    login = client.post(
        "/api/v1/accounts/login",
        json={"username": "session-owner-a", "password": "StrongPass123!!"},
    )
    assert login.status_code == 200, login.text
    me_before = client.get("/api/v1/accounts/me")
    assert me_before.status_code == 200
    assert me_before.json()["username"] == "session-owner-a"

    original_create_session = accounts_module.create_session

    def failing_create_session(*args: Any, **kwargs: Any) -> str:
        raise SessionStoreUnavailable("세션 저장소 장애")

    monkeypatch.setattr(accounts_module, "create_session", failing_create_session)
    api_response = client.post(
        "/api/v1/accounts/signup",
        json=_signup_payload(username="session-new-b", email="session-new-b@example.com"),
    )
    assert api_response.status_code == 200
    assert api_response.json()["username"] == "session-new-b"
    me_after_api = client.get("/api/v1/accounts/me")
    assert (
        me_after_api.status_code != 200 or me_after_api.json().get("username") != "session-owner-a"
    )

    # 화면 회원가입 경로도 새 사용자로 로그인되지 않고 A 세션을 지웁니다.
    monkeypatch.setattr(accounts_module, "create_session", original_create_session)
    relogin = client.post(
        "/api/v1/accounts/login",
        json={"username": "session-owner-a", "password": "StrongPass123!!"},
    )
    assert relogin.status_code == 200, relogin.text
    form = csrf_form(
        client,
        "/accounts/signup/",
        {
            "username": "session-new-c",
            "password1": "StrongPass123!!",
            "password2": "StrongPass123!!",
            "nickname": "테스터",
            "email": "session-new-c@example.com",
            "birth_date": "1999-05-17",
            "gender": "F",
            "agree_terms": "on",
            "agree_privacy": "on",
        },
    )
    monkeypatch.setattr(accounts_module, "create_session", failing_create_session)
    ssr_response = client.post("/accounts/signup/", data=form, follow_redirects=False)
    assert ssr_response.status_code == 303
    assert ssr_response.headers["location"] == "/accounts/login/"
    me_after_ssr = client.get("/api/v1/accounts/me")
    assert (
        me_after_ssr.status_code != 200 or me_after_ssr.json().get("username") != "session-owner-a"
    )

    # 발급이 성공하면 새 사용자 B 로 로그인됩니다.
    monkeypatch.setattr(accounts_module, "create_session", original_create_session)
    api_success = client.post(
        "/api/v1/accounts/signup",
        json=_signup_payload(username="session-new-d", email="session-new-d@example.com"),
    )
    assert api_success.status_code == 200
    me_after_success = client.get("/api/v1/accounts/me")
    assert me_after_success.status_code == 200
    assert me_after_success.json()["username"] == "session-new-d"


# --------------------------------------------------------------------------- #
# (13) 가입 무결성 오류: 아이디 중복만 409, 다른 제약 위반은 숨기지 않는다
# --------------------------------------------------------------------------- #


def test_signup_integrity_error_maps_only_duplicate_username_to_409(
    isolated_db, monkeypatch: pytest.MonkeyPatch
):
    from src.app.api.v1 import accounts as accounts_module
    from src.app.api.v1.accounts import SignUpRequest, register_user

    payload = _signup_payload(username="integrity-dup", email="dup1@example.com")
    register_user(SignUpRequest.model_validate(payload), MagicMock(), isolated_db)
    original_execute = isolated_db.execute
    skipped = {"done": False}

    def fake_execute(statement: Any, *args: Any, **kwargs: Any) -> Any:
        text = str(statement).lower()
        if not skipped["done"] and "customuser" in text and "username" in text:
            skipped["done"] = True

            class _EmptyResult:
                def scalar_one_or_none(self) -> None:
                    return None

            return _EmptyResult()
        return original_execute(statement, *args, **kwargs)

    monkeypatch.setattr(isolated_db, "execute", fake_execute)
    duplicate_payload = SignUpRequest.model_validate(
        _signup_payload(username="integrity-dup", email="dup2@example.com")
    )
    status_code: Any = None
    try:
        register_user(duplicate_payload, MagicMock(), isolated_db)
    except HTTPException as exc:
        status_code = exc.status_code
    except Exception as exc:  # 기준 코드에서는 IntegrityError 가 그대로 올라온다
        status_code = type(exc).__name__
    assert status_code == 409

    monkeypatch.setattr(
        accounts_module,
        "_persist_signup_relations",
        lambda db, user_id, payload: (_ for _ in ()).throw(
            IntegrityError("INSERT", {}, Exception("FOREIGN KEY constraint failed"))
        ),
    )
    other_payload = SignUpRequest.model_validate(
        _signup_payload(username="integrity-other", email="dup3@example.com")
    )
    outcome: Any = None
    try:
        register_user(other_payload, MagicMock(), isolated_db)
    except HTTPException as exc:
        outcome = exc.status_code
    except IntegrityError:
        outcome = "integrity"
    assert outcome == "integrity"


# --------------------------------------------------------------------------- #
# (14) 신인도 목록 검증: 잘못된 타입·과다 항목은 422, 정리는 선형
# --------------------------------------------------------------------------- #


def test_reputation_items_reject_non_list_type_with_validation_error():
    from src.app.api.v1.accounts import QualificationFactsRequest

    error_seen = False
    try:
        QualificationFactsRequest.model_validate({"reputation_items": 123})
    except ValidationError:
        error_seen = True
    except Exception:
        error_seen = False
    assert error_seen is True


def test_reputation_items_reject_more_than_registered_count_before_cleanup():
    from src.app.api.v1.accounts import QualificationFactsRequest
    from src.app.services.evaluation_rules import REPUTATION_ITEMS_BY_CODE

    code = next(iter(REPUTATION_ITEMS_BY_CODE))
    too_many = [code] * (len(REPUTATION_ITEMS_BY_CODE) + 1)
    error_seen = False
    try:
        QualificationFactsRequest.model_validate({"reputation_items": too_many})
    except ValidationError:
        error_seen = True
    except Exception:
        error_seen = False
    assert error_seen is True


# --------------------------------------------------------------------------- #
# (15) 비밀번호 입력은 어떤 폼에서도 다시 그리지 않는다
# --------------------------------------------------------------------------- #


def test_password_bound_field_never_renders_or_exposes_value():
    field = BoundField(
        name="password1",
        label="비밀번호",
        value="super-secret-value",
        input_type="password",
    )
    assert "super-secret-value" not in str(field)
    assert "super-secret-value" not in str(field.value)


def test_signup_error_page_does_not_echo_passwords(client, monkeypatch: pytest.MonkeyPatch):
    _disable_signup_rate_limit(monkeypatch)
    secret = "SuperSecretPass!42"  # noqa: S105
    form = csrf_form(
        client,
        "/accounts/signup/",
        {
            "username": "echo-check",
            "password1": secret,
            "password2": secret + "x",
            "nickname": "테스터",
            "email": "echo@example.com",
            "birth_date": "1999-05-17",
            "gender": "F",
            "agree_terms": "on",
            "agree_privacy": "on",
        },
    )
    response = client.post("/accounts/signup/", data=form, follow_redirects=False)
    assert response.status_code in (200, 400)
    assert secret not in response.text


# --------------------------------------------------------------------------- #
# (16) 422 응답에 입력 원문과 ctx 를 남기지 않는다
# --------------------------------------------------------------------------- #


def test_422_response_drops_input_and_ctx_and_preserves_shape(
    client, caplog: pytest.LogCaptureFixture
):
    secret = "LeakSecret" + "x" * 5000
    payload = _signup_payload(
        username="validation-shape",
        email="shape@example.com",
        password1=secret,
        password2=secret,
        company={"email": "not-an-email"},
    )
    with caplog.at_level("WARNING"):
        response = client.post("/api/v1/accounts/signup", json=payload)
    assert response.status_code == 422
    detail = response.json()["detail"]
    assert detail
    for item in detail:
        assert {"type", "loc", "msg"}.issubset(item.keys())
        assert "input" not in item
        assert "ctx" not in item
    assert secret not in response.text
    assert secret not in caplog.text


def test_422_response_sanitizes_request_dict_keys_and_extra_field_names(
    client, caplog: pytest.LogCaptureFixture
):
    payload = _signup_payload(
        username="validation-dict-key",
        email="dict-key@example.com",
        qualification={"reputation_items": {"SECRET_CODE_LEAK": "not-a-number"}},
    )
    with caplog.at_level("WARNING"):
        response = client.post("/api/v1/accounts/signup", json=payload)
    assert response.status_code == 422
    detail = response.json()["detail"]
    locs = [item["loc"] for item in detail]
    assert any(loc[:3] == ["body", "qualification", "reputation_items"] for loc in locs)
    assert "SECRET_CODE_LEAK" not in response.text
    assert "SECRET_CODE_LEAK" not in caplog.text
    assert "dict[str,float]" not in response.text
    assert "dict[str,float]" not in caplog.text
    assert "<key>" in response.text


@pytest.mark.parametrize("leaked_key", ["email", "username", "company", "body", "12345"])
def test_422_response_hides_all_reputation_dict_keys(
    client, caplog: pytest.LogCaptureFixture, leaked_key: str
):
    payload = _signup_payload(
        username=f"validation-key-{leaked_key}",
        email=f"key-{leaked_key}@example.com",
        qualification={"reputation_items": {leaked_key: "not-a-number"}},
    )
    with caplog.at_level("WARNING"):
        response = client.post("/api/v1/accounts/signup", json=payload)
    assert response.status_code == 422
    detail = response.json()["detail"]
    matching = [
        item["loc"]
        for item in detail
        if item["loc"][:3] == ["body", "qualification", "reputation_items"]
    ]
    assert matching
    for loc in matching:
        assert loc == ["body", "qualification", "reputation_items", "<key>"]
    for item in detail:
        if item["loc"][:3] == ["body", "qualification", "reputation_items"]:
            assert leaked_key not in item["msg"]
    if leaked_key != "body":
        assert leaked_key not in caplog.text
        assert leaked_key not in response.text


def test_422_response_keeps_declared_field_locations_and_hides_extra_fields(
    client, caplog: pytest.LogCaptureFixture
):
    payload = _signup_payload(
        username="validation-extra-field",
        email="not-an-email",
        SECRET_EXTRA_FIELD="x",
        company={"email": "also-not-an-email", "SECRET_COMPANY_FIELD": "y"},
    )
    with caplog.at_level("WARNING"):
        response = client.post("/api/v1/accounts/signup", json=payload)
    assert response.status_code == 422
    detail = response.json()["detail"]
    locs = [item["loc"] for item in detail]
    assert ["body", "email"] in locs
    assert ["body", "company", "email"] in locs
    for name in ("SECRET_EXTRA_FIELD", "SECRET_COMPANY_FIELD"):
        assert name not in response.text
        assert name not in caplog.text


def test_422_log_uses_route_template_instead_of_raw_path(client, caplog: pytest.LogCaptureFixture):
    secret_path = "SecretPathLeak123"  # noqa: S105
    secret_query = "SecretQueryLeak456"  # noqa: S105
    with caplog.at_level("WARNING"):
        response = client.get(f"/api/v1/bids/{secret_path}/?page={secret_query}")
    assert response.status_code == 422
    assert secret_path not in response.text
    assert secret_path not in caplog.text
    assert secret_query not in response.text
    assert secret_query not in caplog.text
    assert "/bids/{pk}" in caplog.text
    assert "GET" in caplog.text


class _ValidationLeaf(BaseModel):
    name: str
    mapping: dict[str, float] | None = None
    items: list[_ValidationLeaf] | None = None
    pair: tuple[int, str] | None = None
    alias_field: str = ""


class _ValidationEnvelope(BaseModel):
    leaf: _ValidationLeaf | None = None
    leaves: list[_ValidationLeaf] | None = None


def test_validation_sanitizer_follows_nested_structure_union_and_sequences():
    from fastapi import Body
    from fastapi.routing import APIRoute

    from src.app.main import _sanitize_validation_error, _validation_roots_from_dependant

    def direct_endpoint(payload: _ValidationEnvelope):
        return payload

    def multi_endpoint(first: _ValidationEnvelope, reason: str = Body("", embed=True)):
        return first, reason

    single_route = APIRoute("/synthetic-single", direct_endpoint, methods=["POST"])
    multi_route = APIRoute("/synthetic-multi", multi_endpoint, methods=["POST"])
    roots = _validation_roots_from_dependant(single_route.dependant)
    multi_roots = _validation_roots_from_dependant(multi_route.dependant)

    def sanitize(
        loc: list[Any],
        msg: str = "bad value",
        active_roots: dict[str, tuple[str, Any]] = roots,
    ) -> dict[str, Any]:
        return _sanitize_validation_error(
            {"type": "value_error", "loc": loc, "msg": msg}, active_roots
        )

    assert sanitize(["body", "leaf", "name"])["loc"] == ["body", "leaf", "name"]
    # 본문 파라미터가 여러 개면 파라미터 이름을 거쳐 모델로 들어간다.
    assert sanitize(["body", "first", "leaf", "name"], active_roots=multi_roots)["loc"] == [
        "body",
        "first",
        "leaf",
        "name",
    ]
    assert sanitize(["body", "reason"], active_roots=multi_roots)["loc"] == [
        "body",
        "reason",
    ]
    # 선언되지 않은 중간 칸을 만나면 그 지점에서 멈추고 뒤 칸도 버린다.
    assert sanitize(["body", "leaf", "SECRET_MID", "name"])["loc"] == [
        "body",
        "leaf",
        "<key>",
    ]
    # 사전 타입 아래의 키는 가리고 뒤 칸을 버리며 msg 안의 원문도 바꾼다.
    dict_error = sanitize(
        ["body", "leaf", "mapping", "SECRET_KEY", "value"],
        msg="input SECRET_KEY is not a number",
    )
    assert dict_error["loc"] == ["body", "leaf", "mapping", "<key>"]
    assert "SECRET_KEY" not in dict_error["msg"]
    assert "<key>" in dict_error["msg"]
    # 목록/tuple 은 정수만 남기고 요소 타입으로 내려간다.
    assert sanitize(["body", "leaf", "items", 0, "name"])["loc"] == [
        "body",
        "leaf",
        "items",
        0,
        "name",
    ]
    assert sanitize(["body", "leaves", 0, "items", 1, "alias_field"])["loc"] == [
        "body",
        "leaves",
        0,
        "items",
        1,
        "alias_field",
    ]
    assert sanitize(["body", "leaf", "items", 0, "SECRET_IN_LIST"])["loc"] == [
        "body",
        "leaf",
        "items",
        0,
        "<key>",
    ]
    assert sanitize(["body", "leaf", "pair", 1])["loc"] == [
        "body",
        "leaf",
        "pair",
        1,
    ]
    assert sanitize(["body", "leaf", "pair", "SECRET_INDEX"])["loc"] == [
        "body",
        "leaf",
        "pair",
        "<key>",
    ]
    # 선언되지 않은 최상위 칸은 고정 문구로 가리고 뒤를 버린다.
    assert sanitize(["body", "SECRET_FIELD"])["loc"] == ["body", "<key>"]
    # 쿼리 파라미터는 공개 이름을 유지하고 없는 이름은 가린다.
    assert sanitize(["query", "SECRET_QUERY"])["loc"] == ["query", "<key>"]


# --------------------------------------------------------------------------- #
# (17) 잘못된 Origin/Referer 는 403, 개발 기본 로컬 오리진은 CORS 와 같은 정책
# --------------------------------------------------------------------------- #


def test_origin_guard_and_cors_never_allow_more_than_main():
    from urllib.parse import urlsplit

    def main_allowed(origin: str, host: str, allowed_origins: list[str]) -> bool:
        normalized = origin.strip().rstrip("/").lower()
        if not normalized:
            return False
        allowed = {o.strip().rstrip("/").lower() for o in allowed_origins if o.strip()}
        if normalized in allowed:
            return True
        request_host = host.strip().lower()
        if not request_host:
            return False
        try:
            origin_netloc = urlsplit(normalized).netloc
        except ValueError:
            return False
        return bool(origin_netloc) and origin_netloc == request_host

    common = {
        "SECRET_KEY": "test-only-secret-key-at-least-32-characters",
        "DEBUG": False,
        "DATABASE_URL": "mysql+pymysql://app:strong-password@db:3306/procurement",
        "DB_PASSWORD": "strong-password",
        "_env_file": None,
    }
    settings_cases = [
        Settings(
            ENVIRONMENT="development",
            CORS_ALLOWED_ORIGINS="",
            CORS_DEV_ALLOW_ALL=False,
            **common,
        ),
        Settings(
            ENVIRONMENT="development",
            CORS_ALLOWED_ORIGINS="",
            CORS_DEV_ALLOW_ALL=True,
            **common,
        ),
        Settings(
            ENVIRONMENT="development",
            CORS_ALLOWED_ORIGINS=" https://app.example.com/ , http://localhost:5173/ ",
            **common,
        ),
        Settings(
            ENVIRONMENT="production",
            CORS_ALLOWED_ORIGINS="https://app.example.com,https://app.example.com/",
            **common,
        ),
        Settings(
            ENVIRONMENT="staging",
            CORS_ALLOWED_ORIGINS="https://staging.example.com/",
            **common,
        ),
    ]
    origins = [
        "http://localhost:5173",
        "http://localhost:8000",
        "https://app.example.com",
        "https://app.example.com/",
        "https://staging.example.com",
        "https://evil.example",
        "null",
        "",
    ]
    hosts = ["app.example.com", "localhost:8000", "evil.example", ""]
    from src.app.core.origin_guard import effective_cors_origins

    for case in settings_cases:
        main_origins = [
            origin.strip() for origin in case.CORS_ALLOWED_ORIGINS.split(",") if origin.strip()
        ]
        assert case.cors_allowed_origins == main_origins
        if case.ENVIRONMENT != "development" or main_origins:
            assert effective_cors_origins(case) == main_origins
        for origin in origins:
            for host in hosts:
                assert not (
                    is_origin_allowed(origin, host, case.cors_allowed_origins)
                    and not main_allowed(origin, host, main_origins)
                ), (case.ENVIRONMENT, case.CORS_ALLOWED_ORIGINS, origin, host)


def test_malformed_origin_and_referer_do_not_raise():
    parsed: Any = None
    try:
        parsed = origin_of("http://[broken")
    except Exception as exc:
        parsed = exc
    assert parsed is None

    allowed: Any = None
    try:
        allowed = is_origin_allowed("http://[broken", "example.com", [])
    except Exception as exc:
        allowed = exc
    assert allowed is False


def test_production_origin_allowlist_does_not_widen():
    production = Settings(
        ENVIRONMENT="production",
        DEBUG=False,
        SECRET_KEY="test-only-secret-key-at-least-32-characters",
        DATABASE_URL="mysql+pymysql://app:strong-password@db:3306/procurement",
        DB_PASSWORD="strong-password",
        CORS_ALLOWED_ORIGINS="https://app.example.com",
        _env_file=None,
    )
    assert (
        is_origin_allowed(
            "http://localhost:5173",
            "app.example.com",
            production.cors_allowed_origins,
        )
        is False
    )
    assert (
        is_origin_allowed(
            "https://app.example.com",
            "app.example.com",
            production.cors_allowed_origins,
        )
        is True
    )
    with pytest.raises(ValidationError, match="와일드카드"):
        Settings(
            ENVIRONMENT="production",
            DEBUG=False,
            SECRET_KEY="test-only-secret-key-at-least-32-characters",
            DATABASE_URL="mysql+pymysql://app:strong-password@db:3306/procurement",
            DB_PASSWORD="strong-password",
            CORS_ALLOWED_ORIGINS="*",
            _env_file=None,
        )


def test_development_origin_guard_accepts_local_default_origin(
    monkeypatch: pytest.MonkeyPatch,
):
    from src.app.core import origin_guard

    configured = Settings(
        ENVIRONMENT="development",
        SECRET_KEY="test-only-secret-key-at-least-32-characters",
        CORS_ALLOWED_ORIGINS="",
        CORS_DEV_ALLOW_ALL=False,
        _env_file=None,
    )
    # 다른 설정을 쓰는 앱에서도 OriginGuard 가 앱의 CORS 정책을 따라야 한다.
    monkeypatch.setattr(
        origin_guard,
        "settings",
        Settings(
            ENVIRONMENT="development",
            SECRET_KEY="test-only-secret-key-at-least-32-characters",
            CORS_ALLOWED_ORIGINS="https://other.example",
            CORS_DEV_ALLOW_ALL=False,
            _env_file=None,
        ),
    )
    local_client = TestClient(create_app(configured))
    response = local_client.post(
        "/api/v1/health",
        headers={
            "Origin": "http://localhost:5173",
            "Cookie": f"{security.SESSION_COOKIE_NAME}=dummy",
        },
    )
    assert response.status_code is not None
    assert response.status_code != 403


# --------------------------------------------------------------------------- #
# (18) 자동화 소유자 없는 작업은 관리자만
# --------------------------------------------------------------------------- #


def _ownerless_request():
    from types import SimpleNamespace

    return SimpleNamespace(
        request_id="job-ownerless",
        user_id=None,
        intent_type="full_validation",
        action_key="full_validation",
        pipeline_name="bidbox_staging",
        status="pending_confirmation",
        plan_execution_id="plan-job-ownerless",
        execution_url="",
        requires_confirmation=True,
        created_at=None,
        confirmed_at=None,
        started_at=None,
        completed_at=None,
        result_summary="",
        result_payload={"steps": {}},
        error_message="",
    )


def _seed_user_and_session(db: Any, username: str, *, staff: bool = False) -> Any:
    from src.app.models.accounts import CustomUser

    user = CustomUser(
        username=username,
        password=security.make_password("StrongPass123!!"),
        nickname=username,
        email=f"{username}@example.com",
        is_active=True,
        is_staff=staff,
        is_superuser=False,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def test_ownerless_automation_job_is_404_for_regular_user_and_visible_to_admin(
    client, isolated_db, monkeypatch: pytest.MonkeyPatch
):
    from src.app.api.v1 import automation as automation_module

    monkeypatch.setattr(
        automation_module,
        "get_automation_request",
        lambda db, job_id: _ownerless_request(),
    )
    monkeypatch.setattr(
        automation_module,
        "sync_automation_status",
        lambda db, request_obj: request_obj,
    )
    monkeypatch.setattr(
        automation_module, "_envelope", lambda db, request_obj: {"status": "success"}
    )
    regular = _seed_user_and_session(isolated_db, "ownerless-regular")
    token = create_session(regular.id, regular.username)
    client.cookies.clear()
    client.cookies.set(security.SESSION_COOKIE_NAME, token)
    regular_response = client.get("/api/v1/automation/job/job-ownerless/status")
    assert regular_response.status_code == 404

    admin = _seed_user_and_session(isolated_db, "ownerless-admin", staff=True)
    admin_token = create_session(admin.id, admin.username)
    client.cookies.set(security.SESSION_COOKIE_NAME, admin_token)
    admin_response = client.get("/api/v1/automation/job/job-ownerless/status")
    assert admin_response.status_code == 200


# --------------------------------------------------------------------------- #
# (19) 자동화 토큰 서명 비ASCII 는 AutomationError 로 처리
# --------------------------------------------------------------------------- #


def test_automation_token_non_ascii_signature_is_rejected():
    token = make_callback_token("42")
    value, timestamp, _signature = token.split(":")
    bad = f"{value}:{timestamp}:비ASCII서명"
    verified: Any = None
    try:
        verified = verify_callback_token("42", bad)
    except Exception as exc:
        verified = exc
    assert verified is False

    raised = False
    try:
        resolve_confirmation_token("job:1700000000:비ASCII")
    except AutomationError:
        raised = True
    except Exception:
        raised = False
    assert raised is True


def _signup_table_counts(db: Any) -> tuple[int, int]:
    from sqlalchemy import func, select

    from src.app.models.accounts import CustomUser
    from src.app.models.company_profiles import AccountConsentEvent

    users = db.execute(select(func.count()).select_from(CustomUser)).scalar_one()
    consents = db.execute(select(func.count()).select_from(AccountConsentEvent)).scalar_one()
    return users, consents


def _counting_username_execute(db: Any) -> tuple[Any, dict[str, Any]]:
    original_execute = db.__class__.execute
    state: dict[str, Any] = {"count": 0, "hidden": False}

    def counting_execute(statement: Any, *args: Any, **kwargs: Any) -> Any:
        state["count"] += 1
        text = str(statement).lower()
        if not state["hidden"] and "customuser" in text and "username" in text:
            state["hidden"] = True

            class _EmptyResult:
                def scalar_one_or_none(self) -> None:
                    return None

            return _EmptyResult()
        return original_execute(db, statement, *args, **kwargs)

    return counting_execute, state


def test_message_only_unique_error_is_not_mapped_to_409_without_requery(
    isolated_db, monkeypatch: pytest.MonkeyPatch
):
    from src.app.api.v1.accounts import SignUpRequest, register_user

    _create_user_row(isolated_db, "msg-only-existing")
    counting_execute, state = _counting_username_execute(isolated_db)

    def raising_flush() -> None:
        raise IntegrityError(
            "INSERT",
            {},
            Exception("Duplicate entry 'msg-only-existing' for key 'accounts_customuser.username'"),
        )

    monkeypatch.setattr(isolated_db, "execute", counting_execute)
    monkeypatch.setattr(isolated_db, "flush", raising_flush)
    payload = SignUpRequest.model_validate(
        _signup_payload(username="msg-only-existing", email="msg-only2@example.com")
    )
    outcome: Any = None
    try:
        register_user(payload, MagicMock(), isolated_db)
    except IntegrityError:
        outcome = "integrity"
    except HTTPException as exc:
        outcome = exc.status_code
    observed_calls = state["count"]
    assert outcome == "integrity"
    assert observed_calls == 1
    assert _signup_table_counts(isolated_db) == (1, 0)


def test_duplicate_username_integrity_shapes_return_409_without_requery(
    isolated_db, monkeypatch: pytest.MonkeyPatch
):
    test_message_only_unique_error_is_not_mapped_to_409_without_requery(isolated_db, monkeypatch)


@pytest.mark.parametrize(
    "error_message",
    ["FOREIGN KEY constraint failed", "NOT NULL constraint failed"],
)
def test_first_flush_constraint_error_is_not_mapped_to_409(
    error_message: str,
    isolated_db,
    monkeypatch: pytest.MonkeyPatch,
):
    from src.app.api.v1.accounts import SignUpRequest, register_user

    _create_user_row(isolated_db, "flush-existing")
    counting_execute, state = _counting_username_execute(isolated_db)

    def raising_flush() -> None:
        raise IntegrityError("INSERT", {}, Exception(error_message))

    monkeypatch.setattr(isolated_db, "execute", counting_execute)
    monkeypatch.setattr(isolated_db, "flush", raising_flush)
    payload = SignUpRequest.model_validate(
        _signup_payload(username="flush-existing", email="flush-existing@example.com")
    )
    outcome: Any = None
    try:
        register_user(payload, MagicMock(), isolated_db)
    except IntegrityError:
        outcome = "integrity"
    except HTTPException as exc:
        outcome = exc.status_code
    observed_calls = state["count"]
    assert outcome == "integrity"
    assert observed_calls == 1
    assert _signup_table_counts(isolated_db) == (1, 0)


@pytest.mark.parametrize(
    "error_message",
    ["FOREIGN KEY constraint failed", "NOT NULL constraint failed"],
)
def test_integrity_error_maps_to_409_when_username_exists_after_rollback(
    error_message: str,
    isolated_db,
    monkeypatch: pytest.MonkeyPatch,
):
    test_first_flush_constraint_error_is_not_mapped_to_409(error_message, isolated_db, monkeypatch)


def test_relation_persistence_integrity_error_is_not_mapped_to_409(
    isolated_db, monkeypatch: pytest.MonkeyPatch
):
    from src.app.api.v1 import accounts as accounts_module
    from src.app.api.v1.accounts import SignUpRequest, register_user
    from src.app.core.timeutil import utcnow
    from src.app.models.company_profiles import AccountConsentEvent

    existing = _create_user_row(isolated_db, "relation-existing")
    counting_execute, state = _counting_username_execute(isolated_db)

    def noop_flush() -> None:
        return None

    def failing_relations(db: Any, user_id: int, payload: Any) -> None:
        db.add(
            AccountConsentEvent(
                user_id=existing.id,
                consent_kind="terms",
                terms_version="v1",
                consented_at=utcnow(),
            )
        )
        raise IntegrityError("INSERT", {}, Exception("FOREIGN KEY constraint failed"))

    monkeypatch.setattr(isolated_db, "execute", counting_execute)
    monkeypatch.setattr(isolated_db, "flush", noop_flush)
    monkeypatch.setattr(accounts_module, "_persist_signup_relations", failing_relations)
    payload = SignUpRequest.model_validate(
        _signup_payload(username="relation-existing", email="relation-existing2@example.com")
    )
    outcome: Any = None
    try:
        register_user(payload, MagicMock(), isolated_db)
    except IntegrityError:
        outcome = "integrity"
    except HTTPException as exc:
        outcome = exc.status_code
    observed_calls = state["count"]
    assert outcome == "integrity"
    assert observed_calls == 1
    assert _signup_table_counts(isolated_db) == (1, 0)


def test_commit_integrity_error_is_not_mapped_to_409(isolated_db, monkeypatch: pytest.MonkeyPatch):
    from src.app.api.v1 import accounts as accounts_module
    from src.app.api.v1.accounts import SignUpRequest, register_user
    from src.app.core.timeutil import utcnow
    from src.app.models.company_profiles import AccountConsentEvent

    existing = _create_user_row(isolated_db, "commit-existing")
    counting_execute, state = _counting_username_execute(isolated_db)

    def noop_flush() -> None:
        return None

    def adding_relations(db: Any, user_id: int, payload: Any) -> None:
        db.add(
            AccountConsentEvent(
                user_id=existing.id,
                consent_kind="terms",
                terms_version="v1",
                consented_at=utcnow(),
            )
        )

    def failing_commit() -> None:
        raise IntegrityError("INSERT", {}, Exception("FOREIGN KEY constraint failed"))

    monkeypatch.setattr(isolated_db, "execute", counting_execute)
    monkeypatch.setattr(isolated_db, "flush", noop_flush)
    monkeypatch.setattr(accounts_module, "_persist_signup_relations", adding_relations)
    monkeypatch.setattr(isolated_db, "commit", failing_commit)
    payload = SignUpRequest.model_validate(
        _signup_payload(username="commit-existing", email="commit-existing2@example.com")
    )
    outcome: Any = None
    try:
        register_user(payload, MagicMock(), isolated_db)
    except IntegrityError:
        outcome = "integrity"
    except HTTPException as exc:
        outcome = exc.status_code
    observed_calls = state["count"]
    assert outcome == "integrity"
    assert observed_calls == 1
    assert _signup_table_counts(isolated_db) == (1, 0)


def test_relation_failure_rolls_back_account_and_relations(
    isolated_db, monkeypatch: pytest.MonkeyPatch
):
    from src.app.api.v1 import accounts as accounts_module
    from src.app.api.v1.accounts import SignUpRequest, register_user
    from src.app.core.timeutil import utcnow
    from src.app.models.company_profiles import AccountConsentEvent

    def failing_relations(db: Any, user_id: int, payload: Any) -> None:
        db.add(
            AccountConsentEvent(
                user_id=user_id,
                consent_kind="terms",
                terms_version="v1",
                consented_at=utcnow(),
            )
        )
        raise IntegrityError("INSERT", {}, Exception("FOREIGN KEY constraint failed"))

    monkeypatch.setattr(accounts_module, "_persist_signup_relations", failing_relations)
    payload = SignUpRequest.model_validate(
        _signup_payload(username="relation-rollback", email="relation-rollback@example.com")
    )
    with pytest.raises(IntegrityError):
        register_user(payload, MagicMock(), isolated_db)
    assert _signup_table_counts(isolated_db) == (0, 0)


def test_commit_failure_rolls_back_account_and_relations(
    isolated_db, monkeypatch: pytest.MonkeyPatch
):
    from src.app.api.v1.accounts import SignUpRequest, register_user

    def failing_commit() -> None:
        raise IntegrityError("INSERT", {}, Exception("FOREIGN KEY constraint failed"))

    monkeypatch.setattr(isolated_db, "commit", failing_commit)
    payload = SignUpRequest.model_validate(
        _signup_payload(username="commit-rollback", email="commit-rollback@example.com")
    )
    with pytest.raises(IntegrityError):
        register_user(payload, MagicMock(), isolated_db)
    assert _signup_table_counts(isolated_db) == (0, 0)


def test_mysql_1062_unique_violation_maps_to_409_when_username_exists(
    isolated_db, monkeypatch: pytest.MonkeyPatch
):
    from src.app.api.v1.accounts import SignUpRequest, register_user

    _create_user_row(isolated_db, "mysql-1062-existing")
    counting_execute, state = _counting_username_execute(isolated_db)

    def raising_flush() -> None:
        raise IntegrityError(
            "INSERT",
            {},
            Exception(
                1062,
                "Duplicate entry 'mysql-1062-existing' for key 'accounts_customuser.username'",
            ),
        )

    monkeypatch.setattr(isolated_db, "execute", counting_execute)
    monkeypatch.setattr(isolated_db, "flush", raising_flush)
    payload = SignUpRequest.model_validate(
        _signup_payload(username="mysql-1062-existing", email="mysql-1062b@example.com")
    )
    with pytest.raises(HTTPException) as exc_info:
        register_user(payload, MagicMock(), isolated_db)
    observed_calls = state["count"]
    assert exc_info.value.status_code == 409
    assert observed_calls == 2
    assert _signup_table_counts(isolated_db) == (1, 0)


def test_real_sqlite_unique_violation_maps_to_409_when_username_exists(
    isolated_db, monkeypatch: pytest.MonkeyPatch
):
    from src.app.api.v1.accounts import SignUpRequest, register_user

    _create_user_row(isolated_db, "sqlite-real-existing")
    counting_execute, state = _counting_username_execute(isolated_db)
    monkeypatch.setattr(isolated_db, "execute", counting_execute)
    payload = SignUpRequest.model_validate(
        _signup_payload(username="sqlite-real-existing", email="sqlite-real2@example.com")
    )
    with pytest.raises(HTTPException) as exc_info:
        register_user(payload, MagicMock(), isolated_db)
    observed_calls = state["count"]
    assert exc_info.value.status_code == 409
    assert observed_calls == 2
    assert _signup_table_counts(isolated_db) == (1, 0)


def test_mysql_1062_without_existing_username_propagates_original(
    isolated_db, monkeypatch: pytest.MonkeyPatch
):
    from src.app.api.v1.accounts import SignUpRequest, register_user

    def raising_flush() -> None:
        raise IntegrityError("INSERT", {}, Exception(1062, "Duplicate entry"))

    monkeypatch.setattr(isolated_db, "flush", raising_flush)
    payload = SignUpRequest.model_validate(
        _signup_payload(username="mysql-1062-missing", email="mysql-1062-missing@example.com")
    )
    with pytest.raises(IntegrityError) as exc_info:
        register_user(payload, MagicMock(), isolated_db)
    assert exc_info.value.orig.args[0] == 1062
    assert _signup_table_counts(isolated_db) == (0, 0)


def test_mysql_1062_requery_failure_propagates_original(
    isolated_db, monkeypatch: pytest.MonkeyPatch
):
    from src.app.api.v1.accounts import SignUpRequest, register_user

    state = {"count": 0}
    original_execute = isolated_db.__class__.execute

    def failing_requery(statement: Any, *args: Any, **kwargs: Any) -> Any:
        state["count"] += 1
        text = str(statement).lower()
        if "customuser" in text and "username" in text:
            if state["count"] == 1:

                class _EmptyResult:
                    def scalar_one_or_none(self) -> None:
                        return None

                return _EmptyResult()
            raise RuntimeError("재조회 실패")
        return original_execute(isolated_db, statement, *args, **kwargs)

    def raising_flush() -> None:
        raise IntegrityError("INSERT", {}, Exception(1062, "Duplicate entry"))

    monkeypatch.setattr(isolated_db, "execute", failing_requery)
    monkeypatch.setattr(isolated_db, "flush", raising_flush)
    payload = SignUpRequest.model_validate(
        _signup_payload(username="mysql-1062-requery-fail", email="mysql-1062-rf@example.com")
    )
    with pytest.raises(IntegrityError) as exc_info:
        register_user(payload, MagicMock(), isolated_db)
    assert state["count"] == 2
    assert exc_info.value.orig.args[0] == 1062
    assert _signup_table_counts(isolated_db) == (0, 0)


def test_integrity_error_requery_failure_propagates_original(
    isolated_db, monkeypatch: pytest.MonkeyPatch
):
    from src.app.api.v1.accounts import SignUpRequest, register_user

    checks = {"remaining": 1}
    original_execute = isolated_db.__class__.execute

    def failing_requery(statement: Any, *args: Any, **kwargs: Any) -> Any:
        text = str(statement).lower()
        if "customuser" in text and "username" in text:
            if checks["remaining"]:
                checks["remaining"] -= 1

                class _EmptyResult:
                    def scalar_one_or_none(self) -> None:
                        return None

                return _EmptyResult()
            raise RuntimeError("재조회 실패")
        return original_execute(isolated_db, statement, *args, **kwargs)

    def raising_flush() -> None:
        raise IntegrityError("INSERT", {}, Exception("UNIQUE constraint failed"))

    monkeypatch.setattr(isolated_db, "execute", failing_requery)
    monkeypatch.setattr(isolated_db, "flush", raising_flush)
    payload = SignUpRequest.model_validate(
        _signup_payload(username="requery-fail", email="requery-fail@example.com")
    )
    with pytest.raises(IntegrityError):
        register_user(payload, MagicMock(), isolated_db)


def test_non_username_integrity_error_is_not_mapped_to_409(
    isolated_db, monkeypatch: pytest.MonkeyPatch
):
    from src.app.api.v1.accounts import SignUpRequest, register_user

    def raising_flush() -> None:
        raise IntegrityError(
            "INSERT",
            {},
            Exception("Duplicate entry 'x' for key 'accounts_customuser.email_username'"),
        )

    monkeypatch.setattr(isolated_db, "flush", raising_flush)
    payload = SignUpRequest.model_validate(
        _signup_payload(username="other-shape", email="other-shape@example.com")
    )
    with pytest.raises(IntegrityError):
        register_user(payload, MagicMock(), isolated_db)


def test_reputation_validation_messages_use_index_and_never_echo_user_value():
    from src.app.api.v1.accounts import QualificationFactsRequest
    from src.app.services.evaluation_rules import REPUTATION_ITEMS_BY_CODE

    valid_code = next(iter(REPUTATION_ITEMS_BY_CODE))
    cases = [
        {"reputation_items": {"SECRET_CODE_LEAK": 5}},
        {"reputation_items": ["SECRET_CODE_LEAK"]},
        {"reputation_items": {valid_code: "SECRET_SCORE_LEAK"}},
        {"credit_grade": "SECRET_GRADE_LEAK"},
    ]
    for case in cases:
        with pytest.raises(ValidationError) as exc_info:
            QualificationFactsRequest.model_validate(case)
        message = exc_info.value.errors()[0]["msg"]
        assert "SECRET_CODE_LEAK" not in message
        assert "SECRET_SCORE_LEAK" not in message
        assert "SECRET_GRADE_LEAK" not in message
    with pytest.raises(ValidationError) as exc_info:
        QualificationFactsRequest.model_validate({"reputation_items": {"SECRET_CODE_LEAK": 5}})
    assert "1번째" in exc_info.value.errors()[0]["msg"]


def test_unknown_generation_rejects_session_without_deleting_it(
    isolated_db, monkeypatch: pytest.MonkeyPatch
):
    fake = InMemoryRedis()
    _isolated_session_store(monkeypatch, fake)
    user = _create_user_row(isolated_db, "unknown-generation-session")
    token = "unknown-generation-token"  # noqa: S105
    key = _session_key(token)
    for bad_generation in ("not-an-int", -1, True, 1.5):
        session_store.create(
            token,
            {
                "user_id": user.id,
                "username": user.username,
                "generation": bad_generation,
            },
            SESSION_TTL_SECONDS,
        )
        assert read_session(token) is None
        assert key in fake.store

    invalidate_all_sessions(user.id)
    session_store.create(
        token,
        {"user_id": user.id, "username": user.username, "generation": 0},
        SESSION_TTL_SECONDS,
    )
    assert read_session(token) is None
    assert key not in fake.store
    assert not _has_generation_cache_key(fake)


@pytest.mark.parametrize("bad_user_id", ["1", True, False, None, 0, -5])
def test_invalid_user_id_session_is_rejected_without_generation_dependency(
    bad_user_id: Any,
    isolated_db,
    monkeypatch: pytest.MonkeyPatch,
):
    fake = InMemoryRedis()
    _isolated_session_store(monkeypatch, fake)
    suffix = hashlib.sha256(repr(bad_user_id).encode()).hexdigest()[:8]
    user = _create_user_row(isolated_db, f"invalid-user-id-{suffix}")
    token = f"invalid-user-id-token-{suffix}"
    session_store.create(
        token,
        {
            "user_id": bad_user_id,
            "username": user.username,
            "generation": 0,
        },
        SESSION_TTL_SECONDS,
    )
    assert read_session(token) is None


def test_unparseable_cached_generation_reads_database_canonical(
    isolated_db, monkeypatch: pytest.MonkeyPatch
):
    fake = InMemoryRedis()
    _isolated_session_store(monkeypatch, fake)
    user = _create_user_row(isolated_db, "unparseable-cache-gen")
    legacy_key = f"auth:user_epoch:{user.id}"
    fake.store[legacy_key] = "not-an-int"
    token = create_session(user.id, user.username)
    assert read_session(token) == {"user_id": user.id, "username": user.username}
    assert fake.store[legacy_key] == "not-an-int"

    assert invalidate_all_sessions(user.id) == 1
    assert fake.store[legacy_key] == "not-an-int"
    assert read_session(token) is None


def test_failed_cache_write_keeps_dirty_marker_and_reads_database(
    isolated_db, monkeypatch: pytest.MonkeyPatch
):
    fake = InMemoryRedis()
    _isolated_session_store(monkeypatch, fake)
    user = _create_user_row(isolated_db, "failed-cache-write")
    token = create_session(user.id, user.username)

    failing_client = MagicMock()
    failing_client.set.side_effect = RuntimeError("generation cache write fail")
    failing_client.delete.side_effect = RuntimeError("generation cache delete fail")
    monkeypatch.setattr(session_store, "_conn", StubRedisConnection(failing_client))
    assert invalidate_all_sessions(user.id) == 1

    _isolated_session_store(monkeypatch, fake)
    assert read_session(token) is None
    assert not _has_generation_cache_key(fake)
