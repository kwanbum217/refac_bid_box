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
from pydantic import ValidationError
from sqlalchemy.exc import IntegrityError

from src.app.core import security
from src.app.core.config import Settings
from src.app.core.origin_guard import is_origin_allowed, origin_of
from src.app.core.security import (
    SESSION_ACTIVITY_REFRESH_SECONDS,
    SESSION_CACHE_PREFIX,
    SESSION_GENERATION_PREFIX,
    SESSION_GENERATION_TTL_SECONDS,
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
from tests.test_csrf import csrf_form

# --------------------------------------------------------------------------- #
# 공용 대역
# --------------------------------------------------------------------------- #


class _SessionFakeRedis:
    """세션·세대 시험용 인메모리 Redis 대역. xx/keepttl/SET NX EX 계약을 지킨다."""

    def __init__(self, now: float | None = None) -> None:
        self.store: dict[str, str] = {}
        self.deadlines: dict[str, float] = {}
        self.fail_setex = False
        self.now = lambda: now if now is not None else time.time()
        self.before_write: Any = None

    def _purge(self, *keys: str) -> None:
        current = self.now()
        for key in keys:
            deadline = self.deadlines.get(key)
            if deadline is not None and deadline <= current:
                self.store.pop(key, None)
                self.deadlines.pop(key, None)

    def get(self, key: str) -> str | None:
        self._purge(key)
        return self.store.get(key)

    def set(
        self,
        key: str,
        value: Any,
        ex: int | None = None,
        nx: bool = False,
        xx: bool = False,
        keepttl: bool = False,
    ) -> bool | None:
        self._purge(key)
        if self.before_write is not None:
            self.before_write(key)
            self._purge(key)
        if nx and key in self.store:
            return None
        if xx and key not in self.store:
            return None
        self.store[key] = str(value)
        if not keepttl:
            if ex is None:
                self.deadlines.pop(key, None)
            else:
                self.deadlines[key] = self.now() + int(ex)
        return True

    def setex(self, key: str, ttl: int, value: Any) -> bool:
        if self.fail_setex:
            raise RuntimeError("setex 실패 모사")
        self._purge(key)
        if self.before_write is not None:
            self.before_write(key)
        self.store[key] = str(value)
        self.deadlines[key] = self.now() + int(ttl)
        return True

    def delete(self, *keys: str) -> int:
        removed = 0
        for key in keys:
            if key in self.store:
                removed += 1
            self.store.pop(key, None)
            self.deadlines.pop(key, None)
        return removed

    def ttl(self, key: str) -> int:
        self._purge(key)
        if key not in self.store:
            return -2
        deadline = self.deadlines.get(key)
        if deadline is None:
            return -1
        return max(0, int(deadline - self.now()))


class _StubConnection:
    def __init__(self, client: Any) -> None:
        self._client = client
        self.invalidations: list[BaseException] = []

    def client(self) -> Any:
        return self._client

    def invalidate(self, exc: BaseException) -> None:
        self.invalidations.append(exc)


class _RatePipeline:
    def __init__(self, outer: _RateFakeRedis) -> None:
        self.outer = outer
        self.ops: list[tuple[str, Any]] = []

    def incr(self, key: str, amount: int = 1) -> _RatePipeline:
        self.ops.append(("incr", (key, amount)))
        return self

    def expire(self, key: str, ttl: int) -> _RatePipeline:
        self.ops.append(("expire", (key, ttl)))
        return self

    def execute(self) -> list[int]:
        results: list[int] = []
        with self.outer.lock:
            for kind, args in self.ops:
                if kind == "incr":
                    key, amount = args
                    self.outer._purge(key)
                    current = int(self.outer.store.get(key, "0")) + int(amount)
                    if current <= 0:
                        self.outer.store.pop(key, None)
                        self.outer.deadlines.pop(key, None)
                        current = 0
                    else:
                        self.outer.store[key] = str(current)
                    results.append(current)
                else:
                    key, ttl = args
                    self.outer._purge(key)
                    if key in self.outer.store:
                        self.outer.deadlines[key] = self.outer.now() + int(ttl)
                    results.append(1)
        return results


class _RateFakeRedis:
    """한도 시험용 인메모리 Redis 대역. Lua 대신 같은 계약을 원자적으로 흉내 낸다."""

    def __init__(self, now_func: Any | None = None) -> None:
        self.store: dict[str, str] = {}
        self.deadlines: dict[str, float] = {}
        self.lock = threading.RLock()
        self.fail_pipeline = False
        self.now = now_func or time.time
        self.get_barrier: threading.Barrier | None = None
        self.barrier_key: str | None = None

    def _purge(self, key: str) -> None:
        deadline = self.deadlines.get(key)
        if deadline is not None and deadline <= self.now():
            self.store.pop(key, None)
            self.deadlines.pop(key, None)

    def get(self, key: str) -> str | None:
        self._purge(key)
        value = self.store.get(key)
        if self.get_barrier is not None and (self.barrier_key is None or self.barrier_key == key):
            self.get_barrier.wait(timeout=5)
        return value

    def set(self, key: str, value: Any, ex: int | None = None, nx: bool = False) -> bool | None:
        with self.lock:
            self._purge(key)
            if nx and key in self.store:
                return None
            self.store[key] = str(value)
            if ex is None:
                self.deadlines.pop(key, None)
            else:
                self.deadlines[key] = self.now() + int(ex)
            return True

    def setex(self, key: str, ttl: int, value: Any) -> bool:
        with self.lock:
            self.store[key] = str(value)
            self.deadlines[key] = self.now() + int(ttl)
            return True

    def delete(self, *keys: str) -> int:
        with self.lock:
            removed = 0
            for key in keys:
                if key in self.store:
                    removed += 1
                self.store.pop(key, None)
                self.deadlines.pop(key, None)
            return removed

    def ttl(self, key: str) -> int:
        self._purge(key)
        if key not in self.store:
            return -2
        deadline = self.deadlines.get(key)
        if deadline is None:
            return -1
        return max(0, int(deadline - self.now()))

    def pipeline(self) -> _RatePipeline:
        return _RatePipeline(self)

    def eval(self, script: str, numkeys: int, *args: Any) -> list[int]:
        keys = list(args[:numkeys])
        rest = args[numkeys:]
        limits = [int(value) for value in rest[:numkeys]]
        window = int(rest[numkeys])
        with self.lock:
            for index, key in enumerate(keys):
                self._purge(key)
                current = int(self.store.get(key, "0"))
                if current >= limits[index]:
                    return [0, index + 1, current]
            result = [1]
            for key in keys:
                self._purge(key)
                updated = int(self.store.get(key, "0")) + 1
                self.store[key] = str(updated)
                if updated == 1:
                    self.deadlines[key] = self.now() + window
                result.append(updated)
            return result


class _WriteFailPipeline:
    def incr(self, key: str, amount: int = 1) -> _WriteFailPipeline:
        return self

    def expire(self, key: str, ttl: int) -> _WriteFailPipeline:
        return self

    def execute(self) -> list[int]:
        raise RuntimeError("쓰기 실패 모사")


class _WriteFailClient:
    """조회는 되고 쓰기만 실패하는 Redis 대역."""

    def get(self, key: str) -> str | None:
        return None

    def pipeline(self) -> _WriteFailPipeline:
        return _WriteFailPipeline()


def _isolated_session_store(monkeypatch: pytest.MonkeyPatch, fake: Any) -> None:
    monkeypatch.setattr(session_store, "_conn", _StubConnection(fake))
    monkeypatch.setattr(session_store, "_local", {})
    monkeypatch.setattr(session_store, "_degraded_logged", False)


def _session_key(token: str) -> str:
    return f"{SESSION_CACHE_PREFIX}{token}"


def _generation_key(user_id: int) -> str:
    return f"{SESSION_GENERATION_PREFIX}{user_id}"


# --------------------------------------------------------------------------- #
# (1) 활동 시각 갱신은 키가 있을 때만, 원자적으로
# --------------------------------------------------------------------------- #


def test_activity_refresh_does_not_revive_session_deleted_by_logout(
    monkeypatch: pytest.MonkeyPatch,
):
    class _Clock:
        now = 1_700_000_000.0

        def time(self) -> float:
            return self.now

    clock = _Clock()
    monkeypatch.setattr(security, "time", clock)
    fake = _SessionFakeRedis()
    fake.now = clock.time
    _isolated_session_store(monkeypatch, fake)
    monkeypatch.setattr(
        security.SessionStore,
        "_read_persisted_generation",
        lambda self, user_id: 0,
    )
    token = create_session(1, "activity-user")
    key = _session_key(token)
    clock.now += SESSION_ACTIVITY_REFRESH_SECONDS + 1

    def logout_just_before_write(write_key: str) -> None:
        if write_key == key:
            fake.store.pop(key, None)
            fake.deadlines.pop(key, None)

    fake.before_write = logout_just_before_write
    read_session(token)

    assert key not in fake.store


# --------------------------------------------------------------------------- #
# (2) 세대를 모를 때는 세션을 인정하지 않는다 (지우지도 않는다)
# --------------------------------------------------------------------------- #


def test_unknown_generation_rejects_session_without_deleting_it(
    monkeypatch: pytest.MonkeyPatch,
):
    fake = _SessionFakeRedis()
    _isolated_session_store(monkeypatch, fake)
    monkeypatch.setattr(
        security.SessionStore,
        "_read_persisted_generation",
        lambda self, user_id: None,
    )
    token = "session-with-generation"  # noqa: S105
    key = _session_key(token)
    fake.store[key] = json.dumps(
        {
            "user_id": 1,
            "username": "u",
            "generation": 0,
            "last_activity": time.time(),
        }
    )
    fake.deadlines[key] = time.time() + SESSION_TTL_SECONDS

    raised = False
    try:
        read_session(token)
    except SessionStoreUnavailable:
        raised = True
    except Exception:
        raised = False

    assert raised is True
    assert key in fake.store


# --------------------------------------------------------------------------- #
# (3) Redis 에 해석할 수 없는 세대 값이 있으면 DB 정본을 읽는다
# --------------------------------------------------------------------------- #


def test_unparseable_cached_generation_reads_database_canonical(
    monkeypatch: pytest.MonkeyPatch,
):
    fake = _SessionFakeRedis()
    _isolated_session_store(monkeypatch, fake)
    monkeypatch.setattr(
        security.SessionStore,
        "_read_persisted_generation",
        lambda self, user_id: 4,
    )
    key = _generation_key(9)
    fake.store[key] = "not-a-number"
    fake.deadlines[key] = time.time() + SESSION_GENERATION_TTL_SECONDS

    assert session_store.current_generation(9) == 4


# --------------------------------------------------------------------------- #
# (4) 세대 캐시는 증가 방향으로만 쓴다
# --------------------------------------------------------------------------- #


def test_generation_cache_never_regresses_under_interleaved_bumps(
    monkeypatch: pytest.MonkeyPatch,
):
    fake = _SessionFakeRedis()
    _isolated_session_store(monkeypatch, fake)
    values = iter([1, 2])

    def racing_persisted_bump(self: Any, user_id: int) -> int:
        value = next(values)
        if value == 1:
            invalidate_all_sessions(user_id)
        return value

    monkeypatch.setattr(security.SessionStore, "_bump_persisted_generation", racing_persisted_bump)
    invalidate_all_sessions(3)

    assert fake.store[_generation_key(3)] == "2"


# --------------------------------------------------------------------------- #
# (5) 세대 증가가 진행 중이면 캐시를 신뢰하지 않고 DB 정본을 본다
# --------------------------------------------------------------------------- #


def test_read_during_bump_uses_database_not_stale_cache(
    monkeypatch: pytest.MonkeyPatch,
):
    fake = _SessionFakeRedis()
    _isolated_session_store(monkeypatch, fake)
    db_generation = {"value": 0}
    monkeypatch.setattr(
        security.SessionStore,
        "_read_persisted_generation",
        lambda self, user_id: db_generation["value"],
    )
    token = "session-during-bump"  # noqa: S105
    session_key = _session_key(token)
    fake.store[session_key] = json.dumps(
        {
            "user_id": 1,
            "username": "bump-user",
            "generation": 0,
            "last_activity": time.time(),
        }
    )
    fake.deadlines[session_key] = time.time() + SESSION_TTL_SECONDS
    gen_key = _generation_key(1)
    fake.store[gen_key] = "0"
    fake.deadlines[gen_key] = time.time() + SESSION_GENERATION_TTL_SECONDS
    observed: dict[str, Any] = {}

    def persisted_bump_with_reader(self: Any, user_id: int) -> int:
        db_generation["value"] = 1
        fake.store[gen_key] = "0"
        observed["payload"] = read_session(token)
        return 1

    monkeypatch.setattr(
        security.SessionStore, "_bump_persisted_generation", persisted_bump_with_reader
    )
    invalidate_all_sessions(1)

    assert observed["payload"] is None


# --------------------------------------------------------------------------- #
# (6) 캐시 기록이 실패한 동안에는 읽는 쪽이 DB 정본을 본다
# --------------------------------------------------------------------------- #


def test_failed_cache_write_keeps_dirty_marker_and_reads_database(
    monkeypatch: pytest.MonkeyPatch,
):
    fake = _SessionFakeRedis()
    _isolated_session_store(monkeypatch, fake)
    db_generation = {"value": 0}
    monkeypatch.setattr(
        security.SessionStore,
        "_read_persisted_generation",
        lambda self, user_id: db_generation["value"],
    )

    def bump_to_one(self: Any, user_id: int) -> int:
        db_generation["value"] = 1
        return 1

    monkeypatch.setattr(security.SessionStore, "_bump_persisted_generation", bump_to_one)
    fake.fail_setex = True
    invalidate_all_sessions(2)
    # 동시에 읽던 요청이 옛 값을 캐시에 남긴 경쟁 상황을 모사한다.
    gen_key = _generation_key(2)
    fake.store[gen_key] = "0"
    fake.deadlines[gen_key] = time.time() + SESSION_GENERATION_TTL_SECONDS

    assert session_store.current_generation(2) == 1


# --------------------------------------------------------------------------- #
# (7) 만료는 창이 시작될 때만 걸어 2초 간격 사용자도 121번째에 막히지 않는다
# --------------------------------------------------------------------------- #


def test_authenticated_limiter_expires_only_at_window_start():
    clock = {"now": 1_700_000_000.0}
    fake = _RateFakeRedis(now_func=lambda: clock["now"])
    limiter = security.AuthenticatedAPIRateLimiter(connection=_StubConnection(fake))
    blocked: list[int] = []
    for index in range(121):
        clock["now"] = 1_700_000_000.0 + index * 2
        try:
            limiter.check_rate_limit(77)
            limiter.record_request(77)
        except HTTPException as exc:
            blocked.append(exc.status_code)

    assert blocked == []


# --------------------------------------------------------------------------- #
# (8) 동시 요청이 한도를 넘지 못한다 (검사와 증가가 원자적)
# --------------------------------------------------------------------------- #


def test_concurrent_anonymous_quota_requests_cannot_exceed_limit(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(security.settings, "ANONYMOUS_API_RATE_LIMIT_MAX_REQUESTS", 3)
    fake = _RateFakeRedis()
    barrier = threading.Barrier(10, timeout=5)
    fake.get_barrier = barrier
    ip_key = security.AnonymousAPIRateLimiter._key("203.0.113.10")
    fake.barrier_key = ip_key
    limiter = security.AnonymousAPIRateLimiter(connection=_StubConnection(fake))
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


# --------------------------------------------------------------------------- #
# (9) 로그인 제한: 동시 실패 한도 보장과 실패 시 503
# --------------------------------------------------------------------------- #


def test_concurrent_login_attempts_cannot_exceed_failure_limit(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(security.settings, "AUTH_RATE_LIMIT_IP_MAX_ATTEMPTS", 3)
    fake = _RateFakeRedis()
    barrier = threading.Barrier(8, timeout=5)
    fake.get_barrier = barrier
    fake.barrier_key = security.RATE_LIMIT_IP_PREFIX + "198.51.100.7"
    limiter = security.LoginRateLimiter(connection=_StubConnection(fake))
    passed: list[int] = []
    errors: list[BaseException] = []

    def worker(index: int) -> None:
        try:
            limiter.check_rate_limit("198.51.100.7", f"user-{index}")
            limiter.record_failure("198.51.100.7", f"user-{index}")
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


def test_login_limiter_write_failure_returns_503():
    limiter = security.LoginRateLimiter(connection=_StubConnection(_WriteFailClient()))

    status_code = None
    try:
        limiter.check_rate_limit("198.51.100.8", "write-fail-user")
    except HTTPException as exc:
        status_code = exc.status_code

    assert status_code == 503


def test_login_failure_extends_lockout_and_success_clears_account(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(security.settings, "AUTH_RATE_LIMIT_IP_MAX_ATTEMPTS", 5)
    monkeypatch.setattr(security.settings, "AUTH_RATE_LIMIT_ACCOUNT_MAX_ATTEMPTS", 3)
    monkeypatch.setattr(security.settings, "AUTH_RATE_LIMIT_LOCKOUT_SECONDS", 300)
    clock = {"now": 1_700_000_000.0}
    fake = _RateFakeRedis(now_func=lambda: clock["now"])
    limiter = security.LoginRateLimiter(connection=_StubConnection(fake))
    ip = "198.51.100.9"
    username = "lockout-user"
    ip_key = security.RATE_LIMIT_IP_PREFIX + ip
    account_key = security.RATE_LIMIT_ACCOUNT_PREFIX + username

    limiter.check_rate_limit(ip, username)
    limiter.record_failure(ip, username)
    first_deadline = fake.deadlines[ip_key]
    clock["now"] += 10
    limiter.check_rate_limit(ip, username)
    limiter.record_failure(ip, username)
    assert fake.deadlines[ip_key] == first_deadline + 10

    limiter.check_rate_limit(ip, username)
    limiter.record_success(ip, username)
    assert account_key not in fake.store
    assert int(fake.store[ip_key]) == 2


# --------------------------------------------------------------------------- #
# (10) 문서 추출·회원가입 기록 실패는 503
# --------------------------------------------------------------------------- #


def test_document_extraction_limiter_write_failure_is_503():
    limiter = security.DocumentExtractionRateLimiter(connection=_StubConnection(_WriteFailClient()))
    status_code = None
    try:
        limiter.check_rate_limit(1, "203.0.113.20")
    except HTTPException as exc:
        status_code = exc.status_code
    assert status_code == 503


def test_signup_limiter_write_failure_is_503():
    limiter = security.SignupRateLimiter(connection=_StubConnection(_WriteFailClient()))
    status_code = None
    try:
        limiter.check_rate_limit("203.0.113.21")
    except HTTPException as exc:
        status_code = exc.status_code
    assert status_code == 503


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
    assert security.SESSION_COOKIE_NAME not in response.cookies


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


# --------------------------------------------------------------------------- #
# (17) 잘못된 Origin/Referer 는 403, 개발 기본 로컬 오리진은 CORS 와 같은 정책
# --------------------------------------------------------------------------- #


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
