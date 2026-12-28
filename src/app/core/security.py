"""
src/app/core/security.py

비밀번호 해시와 세션 인증.

비밀번호는 Django 의 `pbkdf2_sha256$<iterations>$<salt>$<hash>` 포맷을 그대로 사용합니다.
원본 accounts_customuser 에 저장된 기존 계정이 그대로 로그인되어야 하기 때문입니다.
표준 라이브러리만 사용하므로 신규 의존성이 없습니다.

세션 저장소는 일반 조회 캐시(src/app/core/cache.py 의 cache)와 다른 객체이며
연결도 따로 씁니다. 조회 캐시의 로컬 degrade 정책이 인증 상태로 전파되면
프로세스마다 다른 세션 집합을 보게 되어 로그인 사용자가 요청마다 임의로
로그아웃됩니다.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import json
import logging
import secrets
import time
from dataclasses import dataclass
from typing import Any

from fastapi import HTTPException
from sqlalchemy import case, select
from sqlalchemy.dialects.mysql import insert as mysql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.sql.dml import Insert

from src.app.core import db as core_db
from src.app.core.cache import RedisConnection
from src.app.core.config import settings
from src.app.core.db import SessionLocal
from src.app.core.timeutil import utcnow
from src.app.models.accounts import SessionGeneration

logger = logging.getLogger(__name__)

_ORIGINAL_SESSION_LOCAL = SessionLocal


def _session_factory() -> Any:
    """요청 세션 팩터리를 해석합니다.

    테스트·E2E 가 core_db.SessionLocal 또는 이 모듈의 SessionLocal 을 바꿔 끼우는
    방식을 모두 존중합니다.
    """
    if SessionLocal is not _ORIGINAL_SESSION_LOCAL:
        return SessionLocal
    return core_db.SessionLocal


ALGORITHM = "pbkdf2_sha256"
DEFAULT_ITERATIONS = 600_000
PASSWORD_SALT_BYTES = 11
PASSWORD_MAX_LENGTH = 4096
SESSION_TTL_SECONDS = 60 * 60 * 24 * 14
SESSION_IDLE_TIMEOUT_SECONDS = 60 * 60 * 24 * 7
SESSION_ACTIVITY_REFRESH_SECONDS = 300
SESSION_ACTIVITY_KEY = "last_activity"
SESSION_COOKIE_NAME = "bidbox_session"
SESSION_CACHE_PREFIX = "auth:session:"
# 세션을 만들 때 그 시점의 세대를 함께 저장하고, 읽을 때 DB 정본의 현재 세대와
# 비교합니다. DB 세대를 1 올리면 그 사용자의 모든 세션이 한 번에 무효가 되며,
# 이것이 전체 로그아웃입니다. 세대 복사본은 Redis 에 두지 않습니다.
SESSION_GENERATION_FIELD = "generation"
_LEGACY_SESSION_GENERATION_UNCHECKED_FIELD = "generation_unchecked"
CSRF_COOKIE_NAME = "bidbox_csrf"
CSRF_HEADER_NAME = "X-CSRF-Token"
CSRF_FORM_FIELD = "csrf_token"
CSRF_SALT = "bidbox.csrf"
CSRF_MAX_AGE = 60 * 60 * 24


def make_csrf_token() -> str:
    """기존 자동화 토큰과 동일한 SECRET_KEY/HMAC 형식의 토큰을 발급합니다."""
    timestamp = str(int(time.time()))
    value = secrets.token_urlsafe(32)
    payload = f"{value}:{timestamp}"
    digest = hmac.new(
        f"{settings.SECRET_KEY}:{CSRF_SALT}".encode(), payload.encode(), hashlib.sha256
    ).digest()
    signature = base64.urlsafe_b64encode(digest).decode().rstrip("=")
    return f"{payload}:{signature}"


def is_csrf_token_usable(token: str | None) -> bool:
    """CSRF 토큰의 서명과 나이를 확인합니다. 해석 불가·만료면 False 입니다."""
    if not token or not isinstance(token, str):
        return False
    try:
        value, timestamp, signature = token.rsplit(":", 2)
        payload = f"{value}:{timestamp}"
        expected = hmac.new(
            f"{settings.SECRET_KEY}:{CSRF_SALT}".encode(), payload.encode(), hashlib.sha256
        ).digest()
        expected_signature = base64.urlsafe_b64encode(expected).decode().rstrip("=")
        if not hmac.compare_digest(signature, expected_signature):
            return False
        return time.time() - int(timestamp) <= CSRF_MAX_AGE
    except (TypeError, ValueError, UnicodeEncodeError):
        return False


def csrf_tokens_match(cookie_token: str | None, request_token: str | None) -> bool:
    """서명된 이중 제출 토큰을 상수 시간으로 비교·검증합니다."""
    if not cookie_token or not request_token:
        return False
    try:
        if not hmac.compare_digest(cookie_token.encode("utf-8"), request_token.encode("utf-8")):
            return False
    except (AttributeError, TypeError, UnicodeEncodeError):
        return False
    return is_csrf_token_usable(cookie_token)


def make_password(
    raw_password: str, salt: str | None = None, iterations: int = DEFAULT_ITERATIONS
) -> str:
    salt = salt or secrets.token_hex(PASSWORD_SALT_BYTES)
    digest = hashlib.pbkdf2_hmac("sha256", raw_password.encode(), salt.encode(), iterations)
    encoded = base64.b64encode(digest).decode().strip()
    return f"{ALGORITHM}${iterations}${salt}${encoded}"


def needs_rehash(encoded: str) -> bool:
    """저장된 해시가 현재 정책보다 약하면 재해시가 필요하다고 알립니다.

    반복 수가 DEFAULT_ITERATIONS 보다 낮으면 True 입니다. 알고리즘이 다르거나
    형식이 깨진 값도 True 로 보지만, 그런 해시는 check_password 가 이미 거짓이므로
    로그인 성공 경로에서는 도달하지 않습니다.
    """
    if not encoded or "$" not in encoded:
        return True
    try:
        algorithm, iterations, _salt, _hash = encoded.split("$", 3)
    except ValueError:
        return True
    if algorithm != ALGORITHM:
        return True
    try:
        return int(iterations) < DEFAULT_ITERATIONS
    except (TypeError, ValueError):
        return True


def rehash_password(raw_password: str) -> str:
    """현재 정책(DEFAULT_ITERATIONS, 늘어난 salt)으로 비밀번호를 다시 해싱합니다."""
    return make_password(raw_password)


def check_password(raw_password: str, encoded: str) -> bool:
    if not encoded or "$" not in encoded:
        return False
    try:
        algorithm, iterations, salt, _hash = encoded.split("$", 3)
    except ValueError:
        return False
    if algorithm != ALGORITHM:
        return False
    try:
        candidate = make_password(raw_password, salt=salt, iterations=int(iterations))
    except (TypeError, ValueError):
        return False
    return hmac.compare_digest(candidate, encoded)


class SessionStoreUnavailable(RuntimeError):
    """세션 저장소에 접근할 수 없습니다.

    세션 없음(정상적인 비로그인)과 저장소 장애를 구분하기 위한 신호입니다.
    호출부는 이 예외를 401 이 아니라 503 으로 다뤄야 합니다.
    """


class SessionStore:
    """인증 세션 전용 저장소. Redis 를 쓸 수 없으면 fail-closed 입니다.

    development 환경에서만 프로세스 로컬 저장소를 허용합니다. 로컬 저장소는
    다중 프로세스에서 세션이 어긋나므로, 내려갈 때 ERROR 로그로 드러냅니다.
    """

    def __init__(
        self,
        connection: RedisConnection | None = None,
        allow_local_fallback: bool | None = None,
    ):
        self._conn = connection or RedisConnection(label="session")
        self._allow_local_fallback = allow_local_fallback
        self._local: dict[str, tuple[float, dict[str, Any]]] = {}
        self._degraded_logged = False

    @property
    def local_fallback_allowed(self) -> bool:
        if self._allow_local_fallback is None:
            return settings.ENVIRONMENT == "development"
        return self._allow_local_fallback

    @staticmethod
    def _key(token: str) -> str:
        return f"{SESSION_CACHE_PREFIX}{token}"

    def _fallback(self, reason: str) -> dict[str, tuple[float, dict[str, Any]]]:
        if not self.local_fallback_allowed:
            logger.error("인증 세션 저장소를 사용할 수 없어 요청을 실패시킵니다: %s", reason)
            raise SessionStoreUnavailable(reason)
        if not self._degraded_logged:
            logger.error(
                "인증 세션이 프로세스 로컬 저장소로 내려갔습니다. "
                "다중 프로세스에서는 세션이 어긋납니다: %s",
                reason,
            )
            self._degraded_logged = True
        return self._local

    def create(self, token: str, payload: dict[str, Any], ttl: int) -> None:
        now = time.time()
        stamped = {**payload, SESSION_ACTIVITY_KEY: now}
        client = self._conn.client()
        if client is None:
            self._fallback("Redis 연결 없음")[token] = (now + ttl, stamped)
            return
        self._degraded_logged = False
        try:
            client.setex(self._key(token), ttl, json.dumps(stamped, ensure_ascii=False))
        except Exception as exc:
            self._conn.invalidate(exc)
            self._fallback(f"세션 저장 실패: {exc}")[token] = (now + ttl, stamped)

    def read(self, token: str) -> dict[str, Any] | None:
        client = self._conn.client()
        if client is None:
            return self._read_local(self._fallback("Redis 연결 없음"), token)
        self._degraded_logged = False
        try:
            raw = client.get(self._key(token))
        except Exception as exc:
            self._conn.invalidate(exc)
            return self._read_local(self._fallback(f"세션 조회 실패: {exc}"), token)
        if not raw:
            return None
        try:
            payload = json.loads(raw)
        except ValueError:
            logger.warning("세션 값 역직렬화 실패")
            return None
        if not isinstance(payload, dict):
            return None
        if not self._check_activity(payload, token, client):
            return None
        return self._public_payload(payload)

    def current_generation(self, user_id: int) -> int:
        """사용자의 현재 세대 번호를 DB 정본 행에서 읽습니다."""
        return self._read_persisted_generation(user_id)

    def current_generation_strict(self, user_id: int) -> int:
        """세션 판정용 세대 조회. DB 조회 실패를 세션 저장소 장애로 알립니다."""
        return self._read_persisted_generation(user_id)

    def bump_generation(self, user_id: int) -> int:
        """세대를 1 올리고 새 값을 돌려줍니다. 전체 로그아웃은 이 커밋이 완료입니다."""
        return self._bump_persisted_generation(user_id)

    @staticmethod
    def _read_persisted_generation(user_id: int) -> int:
        """DB 정본에서 세대를 읽습니다. 행이 없으면 0, 조회 실패는 장애입니다."""
        try:
            with _session_factory()() as db:
                generation = db.execute(
                    select(SessionGeneration.generation).where(SessionGeneration.user_id == user_id)
                ).scalar_one_or_none()
        except SQLAlchemyError as exc:
            logger.error("세션 세대 DB 조회 실패: %s", exc)
            raise SessionStoreUnavailable(f"세대 조회 실패: {exc}") from exc
        return max(0, int(generation)) if generation is not None else 0

    @staticmethod
    def _bump_persisted_generation(user_id: int) -> int:
        """DB 정본의 세대를 한 문장으로 원자적으로 1 올리고 새 값을 돌려줍니다.

        MySQL·MariaDB 는 INSERT ... ON DUPLICATE KEY UPDATE, SQLite(시험)는
        ON CONFLICT DO UPDATE 를 써서 동시 요청에도 증가가 유실되지 않습니다.
        """
        try:
            with _session_factory()() as db:
                now = utcnow()
                statement: Insert
                if db.get_bind().dialect.name in ("mysql", "mariadb"):
                    statement = mysql_insert(SessionGeneration).values(
                        user_id=user_id, generation=1, updated_at=now
                    )
                    next_generation = case(
                        (SessionGeneration.generation < 0, 1),
                        else_=SessionGeneration.generation + 1,
                    )
                    statement = statement.on_duplicate_key_update(
                        generation=next_generation, updated_at=now
                    )
                else:
                    statement = sqlite_insert(SessionGeneration).values(
                        user_id=user_id, generation=1, updated_at=now
                    )
                    next_generation = case(
                        (SessionGeneration.generation < 0, 1),
                        else_=SessionGeneration.generation + 1,
                    )
                    statement = statement.on_conflict_do_update(
                        index_elements=[SessionGeneration.user_id],
                        set_={
                            "generation": next_generation,
                            "updated_at": now,
                        },
                    )
                db.execute(statement)
                db.commit()
                generation = db.execute(
                    select(SessionGeneration.generation).where(SessionGeneration.user_id == user_id)
                ).scalar_one()
        except SQLAlchemyError as exc:
            logger.error("세션 세대를 DB 에 저장하지 못했습니다: %s", exc)
            raise SessionStoreUnavailable(f"세대 저장 실패: {exc}") from exc
        return int(generation)

    def _check_activity(self, payload: dict[str, Any], token: str, client: Any) -> bool:
        """유휴 만료를 검사하고, 필요하면 마지막 활동 시각을 갱신합니다.

        마지막 활동 시각이 없는 기존 세션은 생성 시각을 알 수 없으므로 지금 활동한
        것으로 보아 배포 직후 전원이 로그아웃되지 않게 합니다.
        """
        now = time.time()
        last = payload.get(SESSION_ACTIVITY_KEY)
        if not isinstance(last, (int, float)):
            return True
        if now - float(last) > SESSION_IDLE_TIMEOUT_SECONDS:
            self.destroy(token)
            return False
        if now - float(last) >= SESSION_ACTIVITY_REFRESH_SECONDS:
            payload[SESSION_ACTIVITY_KEY] = now
            if not self._refresh_activity(client, token, payload):
                return False
        return True

    def _refresh_activity(self, client: Any, token: str, payload: dict[str, Any]) -> bool:
        """키가 있을 때만 활동 시각을 원자적으로 다시 씁니다(TTL 유지).

        SET XX KEEPTTL 한 번만 사용하며, 실패하면 요청을 실패시킵니다.
        키가 사라졌으면 False 를 돌려주어 그 요청의 세션을 인정하지 않게 합니다.
        """
        key = self._key(token)
        serialized = json.dumps(payload, ensure_ascii=False)
        try:
            written = client.set(key, serialized, xx=True, keepttl=True)
        except Exception as exc:
            self._conn.invalidate(exc)
            logger.error("세션 활동 시각 갱신 중 Redis 오류 발생: %s", exc)
            raise SessionStoreUnavailable(f"세션 활동 시각 갱신 실패: {exc}") from exc
        return bool(written)

    @staticmethod
    def _public_payload(payload: dict[str, Any]) -> dict[str, Any]:
        """내부 활동 시각 키를 뺀 사본을 돌려줍니다.

        세대 필드는 여기서 지우지 않습니다. `read_session` 이 저장된 세대와 현재
        세대를 대조한 뒤 최종 반환에서 제거합니다.
        """
        return {key: value for key, value in payload.items() if key != SESSION_ACTIVITY_KEY}

    def destroy(self, token: str) -> None:
        client = self._conn.client()
        if client is None:
            self._fallback("Redis 연결 없음").pop(token, None)
            return
        self._degraded_logged = False
        try:
            client.delete(self._key(token))
        except Exception as exc:
            self._conn.invalidate(exc)
            self._fallback(f"세션 삭제 실패: {exc}").pop(token, None)

    def _read_local(
        self, store: dict[str, tuple[float, dict[str, Any]]], token: str
    ) -> dict[str, Any] | None:
        entry = store.get(token)
        if entry is None:
            return None
        expires_at, payload = entry
        now = time.time()
        if expires_at < now:
            store.pop(token, None)
            return None
        last = payload.get(SESSION_ACTIVITY_KEY)
        if isinstance(last, (int, float)):
            if now - float(last) > SESSION_IDLE_TIMEOUT_SECONDS:
                store.pop(token, None)
                return None
            if now - float(last) >= SESSION_ACTIVITY_REFRESH_SECONDS:
                payload[SESSION_ACTIVITY_KEY] = now
        return self._public_payload(payload)


session_store = SessionStore()


def create_session(user_id: int, username: str) -> str:
    """세션을 만들고 그 시점의 사용자 세대를 payload 에 기록합니다.

    세대는 DB 정본에서 읽습니다. 읽지 못하면 세션을 만들지 않고 503 으로
    실패합니다. DB 의 0 이하 값은 0 으로 정규화합니다.
    """
    token = secrets.token_urlsafe(32)
    generation = max(0, session_store.current_generation_strict(int(user_id)))
    payload: dict[str, Any] = {
        "user_id": int(user_id),
        "username": username,
        SESSION_GENERATION_FIELD: generation,
    }
    session_store.create(
        token,
        payload,
        SESSION_TTL_SECONDS,
    )
    return token


def read_session(token: str | None) -> dict[str, Any] | None:
    if not token:
        return None
    payload = session_store.read(token)
    if payload is None:
        return None
    return _apply_generation(payload, token)


def _apply_generation(payload: dict[str, Any], token: str) -> dict[str, Any] | None:
    """저장된 세대가 DB 현재 세대보다 작으면 세션을 파기하고 None 을 돌려줍니다.

    세대 필드가 없는 배포 이전 세션은 세대 0 으로 봅니다. 매번 DB 정본을
    기본 키로 한 번 읽으며, 조회 실패는 세션을 지우지 않고 503 으로 전파합니다.
    """
    user_id = payload.get("user_id")
    if SESSION_GENERATION_FIELD in payload:
        stored = payload[SESSION_GENERATION_FIELD]
        if isinstance(stored, bool) or not isinstance(stored, int) or stored < 0:
            return None
    else:
        stored = 0
    if isinstance(user_id, int) and not isinstance(user_id, bool):
        # 세대는 요청마다 DB 에서 한 번 읽어 판단하므로 로그아웃 커밋 전에 세대를 읽은 요청 한 건은 허용되고 다음 요청부터 막힌다.
        current = session_store.current_generation_strict(user_id)
        if stored < current:
            session_store.destroy(token)
            return None
    return {
        key: value
        for key, value in payload.items()
        if key not in (SESSION_GENERATION_FIELD, _LEGACY_SESSION_GENERATION_UNCHECKED_FIELD)
    }


def destroy_session(token: str | None) -> None:
    if token:
        session_store.destroy(token)


def invalidate_all_sessions(user_id: int) -> int:
    """그 사용자의 모든 세션(현재 세션 포함)을 무효로 만듭니다.

    DB 정본에서 세대 번호를 1 올려 커밋하는 것이 곧 완료입니다. Redis 세대
    복사본이 없으므로 이후 세션 판정에서 즉시 거부됩니다. 돌려주는 값은 새 세대
    번호입니다.
    """
    return session_store.bump_generation(int(user_id))


RATE_LIMIT_IP_PREFIX = "auth:login:attempt:ip:"
RATE_LIMIT_ACCOUNT_PREFIX = "auth:login:attempt:account:"
RATE_LIMIT_IP_SEQUENCE_PREFIX = "auth:login:attempt:sequence:ip:"
RATE_LIMIT_ACCOUNT_SEQUENCE_PREFIX = "auth:login:attempt:sequence:account:"
RATE_LIMIT_EXCEEDED_DETAIL = "너무 많은 로그인 시도가 발생했습니다. 잠시 후 다시 시도해 주십시오."
ANONYMOUS_API_RATE_LIMIT_PREFIX = "api:ratelimit:anonymous:"
ANONYMOUS_API_RATE_LIMIT_EXCEEDED_DETAIL = "요청이 너무 많습니다. 잠시 후 다시 시도해 주십시오."
AUTHENTICATED_API_RATE_LIMIT_PREFIX = "api:ratelimit:user:"
AUTHENTICATED_API_RATE_LIMIT_MAX_REQUESTS = 120
AUTHENTICATED_API_RATE_LIMIT_WINDOW_SECONDS = 60
AUTHENTICATED_API_RATE_LIMIT_EXCEEDED_DETAIL = "요청이 너무 많습니다. 잠시 후 다시 시도해 주십시오."
SIGNUP_RATE_LIMIT_PREFIX = "auth:ratelimit:signup:ip:"
SIGNUP_RATE_LIMIT_EXCEEDED_DETAIL = (
    "너무 많은 회원가입 시도가 발생했습니다. 잠시 후 다시 시도해 주십시오."
)
DOCUMENT_EXTRACTION_RATE_LIMIT_USER_PREFIX = "api:ratelimit:document_extraction:user:"
DOCUMENT_EXTRACTION_RATE_LIMIT_IP_PREFIX = "api:ratelimit:document_extraction:ip:"
DOCUMENT_EXTRACTION_RATE_LIMIT_USER_MAX_REQUESTS = 10
DOCUMENT_EXTRACTION_RATE_LIMIT_IP_MAX_REQUESTS = 30
DOCUMENT_EXTRACTION_RATE_LIMIT_WINDOW_SECONDS = 3600
DOCUMENT_EXTRACTION_RATE_LIMIT_EXCEEDED_DETAIL = (
    "요청이 너무 많습니다. 잠시 후 다시 시도해 주십시오."
)


AUTH_SERVICE_UNAVAILABLE_DETAIL = (
    "일시적으로 인증 요청을 처리할 수 없습니다. 잠시 후 다시 시도해 주십시오."
)


# 한도 검사와 증가, 그리고 첫 증가에서의 만료 설정을 한 번에 처리하는 Lua 스크립트입니다.
# KEYS 에 카운터 키, ARGV 앞쪽에 각 한도, 마지막 ARGV 에 윈도우 초를 넣습니다.
# 반환은 허용 시 {1, 새값...}, 차단 시 {0, 막은 키 인덱스, 현재값} 입니다.
_QUOTA_ACQUIRE_SCRIPT = """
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

# 로그인 시도마다 고유 번호를 만들어 IP·계정 축의 정렬 집합에 넣습니다.
# KEYS 는 축마다 [정렬 집합 키, 순번 키] 쌍이고 ARGV 는 [시도 번호, 윈도우, 축별 한도...] 입니다.
# 반환은 허용 시 {1, 축별 순번...}, 차단 시 {0, 막은 축 인덱스, 현재 개수} 입니다.
_LOGIN_CHECK_SCRIPT = """
local attempt_id = ARGV[1]
local window = tonumber(ARGV[2])
local axes = #KEYS / 2
for i = 1, axes do
  local zkey = KEYS[(i - 1) * 2 + 1]
  local limit = tonumber(ARGV[i + 2])
  local count = redis.call('ZCARD', zkey)
  if count >= limit then
    return {0, i, count}
  end
end
local result = {1}
for i = 1, axes do
  local zkey = KEYS[(i - 1) * 2 + 1]
  local seqkey = KEYS[(i - 1) * 2 + 2]
  local count = redis.call('ZCARD', zkey)
  local score = redis.call('INCR', seqkey)
  redis.call('ZADD', zkey, score, attempt_id)
  if count == 0 or redis.call('TTL', zkey) < 0 then
    redis.call('EXPIRE', zkey, window)
    redis.call('EXPIRE', seqkey, window)
  else
    local z_ttl = redis.call('TTL', zkey)
    local seq_ttl = redis.call('TTL', seqkey)
    if seq_ttl < 0 or (z_ttl >= 0 and seq_ttl < z_ttl) then
      redis.call('EXPIRE', seqkey, z_ttl)
    end
  end
  table.insert(result, score)
end
return result
"""

# 실패 처리는 자기 번호가 정렬 집합에 없으면 새 순번으로 다시 넣고 만료를 연장합니다.
# KEYS 는 축마다 [정렬 집합 키, 순번 키] 쌍이고 ARGV 는 [시도 번호, 윈도우] 입니다.
_LOGIN_FAILURE_SCRIPT = """
local attempt_id = ARGV[1]
local window = tonumber(ARGV[2])
for i = 1, #KEYS, 2 do
  local zkey = KEYS[i]
  local seqkey = KEYS[i + 1]
  if redis.call('ZSCORE', zkey, attempt_id) then
    redis.call('EXPIRE', zkey, window)
    redis.call('EXPIRE', seqkey, window)
  else
    local score = redis.call('INCR', seqkey)
    redis.call('ZADD', zkey, score, attempt_id)
    redis.call('EXPIRE', zkey, window)
    redis.call('EXPIRE', seqkey, window)
  end
end
return 1
"""

# 성공 처리는 IP 축에서 자기 번호만 빼고, 계정 축에서는 같은 세대의 자기 순번 이하를 뺍니다.
# KEYS 는 축 순서의 정렬 집합 키, ARGV 는 [시도 번호, 계정 축 인덱스, 계정 순번] 입니다.
_LOGIN_SUCCESS_SCRIPT = """
local attempt_id = ARGV[1]
local account_index = tonumber(ARGV[2])
local account_score = tonumber(ARGV[3])
for i = 1, #KEYS do
  local zkey = KEYS[i]
  if i == account_index and account_score >= 0 then
    if redis.call('ZSCORE', zkey, attempt_id) then
      redis.call('ZREMRANGEBYSCORE', zkey, '-inf', account_score)
    end
  else
    redis.call('ZREM', zkey, attempt_id)
  end
end
return 1
"""


@dataclass(frozen=True)
class LoginAttemptReservation:
    """로그인 시도 슬롯의 고유 번호와 축별 순번입니다."""

    attempt_id: str
    ip_score: int | None = None
    account_score: int | None = None


def _acquire_quota(
    client: Any, entries: list[tuple[str, int]], window: int
) -> tuple[bool, int | None, list[int]]:
    """한도 검사와 증가를 Lua 한 번으로 처리합니다.

    반환값은 (허용 여부, 막은 키 인덱스, 허용 시 새 카운터 목록)입니다.
    """
    keys = [key for key, _ in entries]
    args = [str(limit) for _, limit in entries] + [str(window)]
    result = client.eval(_QUOTA_ACQUIRE_SCRIPT, len(keys), *keys, *args)
    if not isinstance(result, (list, tuple)) or not result:
        raise RuntimeError("요청 제한 Lua 결과를 해석할 수 없습니다")
    if all(isinstance(value, int) and not isinstance(value, bool) for value in result):
        if int(result[0]) == 0 and len(result) == 3:
            return False, max(0, int(result[1]) - 1), []
        if int(result[0]) == 1 and len(result) == len(entries) + 1:
            return True, None, [int(value) for value in result[1:]]
    raise RuntimeError("요청 제한 Lua 결과를 해석할 수 없습니다")


class LoginRateLimiter:
    """로그인 시도 제한기 (IP 축 및 계정 축).

    Redis 를 사용하여 로그인 실패 횟수를 기록하고 임계치 초과 시 429 로 차단합니다.
    Redis 가 다운되거나 사용 불가할 때는 503 으로 차단합니다 (fail-closed).
    임계값과 잠금 시간은 settings 에서 동적으로 조회하여 변경에 즉각 반응합니다.
    """

    def __init__(self, connection: RedisConnection | None = None):
        self._conn = connection or RedisConnection(label="rate_limit")

    @property
    def ip_max_attempts(self) -> int:
        return int(getattr(settings, "AUTH_RATE_LIMIT_IP_MAX_ATTEMPTS", 10))

    @property
    def account_max_attempts(self) -> int:
        return int(getattr(settings, "AUTH_RATE_LIMIT_ACCOUNT_MAX_ATTEMPTS", 5))

    @property
    def lockout_seconds(self) -> int:
        return int(getattr(settings, "AUTH_RATE_LIMIT_LOCKOUT_SECONDS", 300))

    def _ip_key(self, ip: str) -> str:
        return f"{RATE_LIMIT_IP_PREFIX}{ip}"

    def _account_key(self, username: str) -> str:
        return f"{RATE_LIMIT_ACCOUNT_PREFIX}{username.strip().lower()}"

    def _ip_sequence_key(self, ip: str) -> str:
        return f"{RATE_LIMIT_IP_SEQUENCE_PREFIX}{ip}"

    def _account_sequence_key(self, username: str) -> str:
        return f"{RATE_LIMIT_ACCOUNT_SEQUENCE_PREFIX}{username.strip().lower()}"

    def _client_or_503(self) -> Any:
        client = self._conn.client()
        if client is None:
            raise HTTPException(
                status_code=503,
                detail=AUTH_SERVICE_UNAVAILABLE_DETAIL,
            )
        return client

    def _eval_or_503(self, client: Any, script: str, keys: list[str], *args: Any) -> Any:
        try:
            return client.eval(script, len(keys), *keys, *args)
        except HTTPException:
            raise
        except Exception as exc:
            self._conn.invalidate(exc)
            logger.warning("로그인 시도 제한 처리 중 Redis 오류 발생: %s", exc)
            raise HTTPException(
                status_code=503,
                detail=AUTH_SERVICE_UNAVAILABLE_DETAIL,
            ) from exc

    def check_rate_limit(
        self, ip: str | None, username: str | None
    ) -> LoginAttemptReservation | None:
        """IP 와 계정 정렬 집합을 한 번의 Lua 로 검사하고 자기 시도 슬롯을 넣습니다.

        이 슬롯이 곧 실패 기록입니다. 반환값은 성공·실패 처리에서 쓸 예약 정보이며
        두 축이 모두 비면 None 입니다. 초과 시 429, Redis 미가용·오류 시 503 입니다.
        """
        client = self._client_or_503()
        axes: list[tuple[str, str, str, str, int]] = []
        if ip:
            axes.append(
                (
                    "ip",
                    ip,
                    self._ip_key(ip),
                    self._ip_sequence_key(ip),
                    self.ip_max_attempts,
                )
            )
        if username:
            axes.append(
                (
                    "account",
                    username,
                    self._account_key(username),
                    self._account_sequence_key(username),
                    self.account_max_attempts,
                )
            )
        if not axes:
            return None

        attempt_id = secrets.token_hex(16)
        keys: list[str] = []
        for _kind, _ident, zkey, seqkey, _limit in axes:
            keys.extend([zkey, seqkey])
        args = [attempt_id, str(self.lockout_seconds)] + [str(limit) for *_, limit in axes]
        result = self._eval_or_503(client, _LOGIN_CHECK_SCRIPT, keys, *args)
        if not isinstance(result, (list, tuple)) or not result:
            raise HTTPException(status_code=503, detail=AUTH_SERVICE_UNAVAILABLE_DETAIL)
        if not all(isinstance(value, int) and not isinstance(value, bool) for value in result):
            raise HTTPException(status_code=503, detail=AUTH_SERVICE_UNAVAILABLE_DETAIL)
        if int(result[0]) == 0 and len(result) == 3:
            blocked = max(0, int(result[1]) - 1)
            if 0 <= blocked < len(axes):
                kind, ident = axes[blocked][0], axes[blocked][1]
                if kind == "ip":
                    logger.warning("IP 로그인 시도 제한 초과: %s", ident)
                else:
                    logger.warning("계정 로그인 시도 제한 초과: %s", ident)
            raise HTTPException(
                status_code=429,
                detail=RATE_LIMIT_EXCEEDED_DETAIL,
            )
        if int(result[0]) != 1 or len(result) != len(axes) + 1:
            raise HTTPException(status_code=503, detail=AUTH_SERVICE_UNAVAILABLE_DETAIL)
        ip_score: int | None = None
        account_score: int | None = None
        for index, axis in enumerate(axes):
            score = int(result[index + 1])
            if axis[0] == "ip":
                ip_score = score
            else:
                account_score = score
        return LoginAttemptReservation(
            attempt_id=attempt_id,
            ip_score=ip_score,
            account_score=account_score,
        )

    def _axis_keys(self, ip: str | None, username: str | None) -> tuple[list[str], list[str]]:
        keys: list[str] = []
        labels: list[str] = []
        if ip:
            keys.extend([self._ip_key(ip), self._ip_sequence_key(ip)])
            labels.append("ip")
        if username:
            keys.extend([self._account_key(username), self._account_sequence_key(username)])
            labels.append("account")
        return keys, labels

    def record_failure(
        self,
        ip: str | None,
        username: str | None,
        reservation: LoginAttemptReservation | None = None,
    ) -> None:
        """로그인 실패 시 만료를 연장하고, 자기 번호가 사라졌으면 다시 넣습니다."""
        client = self._client_or_503()
        keys, _labels = self._axis_keys(ip, username)
        if not keys:
            return
        attempt_id = reservation.attempt_id if reservation else secrets.token_hex(16)
        self._eval_or_503(
            client,
            _LOGIN_FAILURE_SCRIPT,
            keys,
            attempt_id,
            self.lockout_seconds,
        )

    def record_success(
        self,
        ip: str | None,
        username: str | None,
        account_reservation: LoginAttemptReservation | None = None,
    ) -> None:
        """로그인 성공 시 IP 는 자기 번호만, 계정은 자기 순번 이하의 실패만 뺍니다."""
        client = self._client_or_503()
        zkeys: list[str] = []
        account_index = 0
        if ip:
            zkeys.append(self._ip_key(ip))
        if username:
            zkeys.append(self._account_key(username))
            account_index = len(zkeys)
        if not zkeys:
            return
        attempt_id = account_reservation.attempt_id if account_reservation else ""
        account_score = -1
        if account_reservation is not None and account_reservation.account_score is not None:
            account_score = int(account_reservation.account_score)
        self._eval_or_503(
            client,
            _LOGIN_SUCCESS_SCRIPT,
            zkeys,
            attempt_id,
            account_index,
            account_score,
        )


login_rate_limiter = LoginRateLimiter()


class AnonymousAPIRateLimiter:
    """익명 챗봇 API 요청 제한기 (IP 축).

    Redis 장애 시에는 요청을 차단하지 않고 제한을 건너뜁니다. 임계값과
    윈도우는 settings 속성으로 읽어 환경별 운영 조정을 허용합니다.
    """

    def __init__(self, connection: RedisConnection | None = None):
        self._conn = connection or RedisConnection(label="anonymous_api_rate_limit")

    @property
    def max_requests(self) -> int:
        return settings.ANONYMOUS_API_RATE_LIMIT_MAX_REQUESTS

    @property
    def window_seconds(self) -> int:
        return settings.ANONYMOUS_API_RATE_LIMIT_WINDOW_SECONDS

    @staticmethod
    def _key(ip: str) -> str:
        return f"{ANONYMOUS_API_RATE_LIMIT_PREFIX}{ip}"

    def check_rate_limit(self, ip: str | None) -> None:
        """현재 익명 요청 수를 검사하고 같은 Lua 로 증가시킵니다."""
        client = self._conn.client()
        if client is None or not ip:
            return
        try:
            allowed, _blocked, _counts = _acquire_quota(
                client, [(self._key(ip), self.max_requests)], self.window_seconds
            )
        except Exception as exc:
            self._conn.invalidate(exc)
            logger.warning("익명 API 요청 제한 조회 중 Redis 오류 발생, 제한을 건너뜁니다: %s", exc)
            return
        if not allowed:
            logger.warning("익명 API 요청 제한 초과: %s", ip)
            raise HTTPException(
                status_code=429,
                detail=ANONYMOUS_API_RATE_LIMIT_EXCEEDED_DETAIL,
            )

    def record_request(self, ip: str | None) -> None:
        """검사가 이미 증가시켰으므로 추가 기록이 없습니다."""


anonymous_api_rate_limiter = AnonymousAPIRateLimiter()


class AuthenticatedAPIRateLimiter:
    """로그인 사용자 API 요청 제한기 (user 축).

    챗봇·예측·평가 API 처럼 비용이 큰 경로가 같은 버킷과 같은 한도를 공유합니다.
    Redis 장애 시에는 익명 제한기와 같이 요청을 차단하지 않고 제한을 건너뜁니다.
    한도와 윈도우는 모듈 상수로 고정합니다.
    """

    def __init__(self, connection: RedisConnection | None = None):
        self._conn = connection or RedisConnection(label="authenticated_api_rate_limit")

    @property
    def max_requests(self) -> int:
        return AUTHENTICATED_API_RATE_LIMIT_MAX_REQUESTS

    @property
    def window_seconds(self) -> int:
        return AUTHENTICATED_API_RATE_LIMIT_WINDOW_SECONDS

    @staticmethod
    def _key(user_id: int) -> str:
        return f"{AUTHENTICATED_API_RATE_LIMIT_PREFIX}{user_id}"

    def check_rate_limit(self, user_id: int | None) -> None:
        """현재 로그인 요청 수를 검사하고 같은 Lua 로 증가시킵니다."""
        client = self._conn.client()
        if client is None or user_id is None:
            return
        try:
            allowed, _blocked, _counts = _acquire_quota(
                client, [(self._key(user_id), self.max_requests)], self.window_seconds
            )
        except Exception as exc:
            self._conn.invalidate(exc)
            logger.warning(
                "로그인 API 요청 제한 조회 중 Redis 오류 발생, 제한을 건너뜁니다: %s", exc
            )
            return
        if not allowed:
            logger.warning("로그인 API 요청 제한 초과: %s", user_id)
            raise HTTPException(
                status_code=429,
                detail=AUTHENTICATED_API_RATE_LIMIT_EXCEEDED_DETAIL,
            )

    def record_request(self, user_id: int | None) -> None:
        """검사가 이미 증가시켰으므로 추가 기록이 없습니다."""


authenticated_api_rate_limiter = AuthenticatedAPIRateLimiter()


class DocumentExtractionRateLimiter:
    """문서 추출 API 요청 제한기 (사용자·IP 축, 고정 윈도우).

    사용자 기준 시간당 10회, IP 기준 시간당 30회로 제한합니다. Redis 를 쓸 수
    없으면 요청을 통과시키지 않고 503 으로 막습니다(fail-closed). 제한을 알 수
    없을 때 통과시키면 문서 추출 남용을 막지 못하므로, 로그인·회원가입 제한기와
    같은 방식으로 막습니다. 카운터 키에는 반드시 TTL 을 겁니다(운영 Redis 는
    volatile-lru).
    """

    def __init__(self, connection: RedisConnection | None = None):
        self._conn = connection or RedisConnection(label="document_extraction_rate_limit")

    @staticmethod
    def _user_key(user_id: int) -> str:
        return f"{DOCUMENT_EXTRACTION_RATE_LIMIT_USER_PREFIX}{user_id}"

    @staticmethod
    def _ip_key(ip: str) -> str:
        return f"{DOCUMENT_EXTRACTION_RATE_LIMIT_IP_PREFIX}{ip}"

    def check_rate_limit(self, user_id: int | None, ip: str | None) -> None:
        """사용자·IP 축 한도를 모두 검사하고 원자적으로 요청을 기록합니다.

        초과 시 429 를 발생시킵니다. Redis 미가용(client None) 또는 조회·기록
        오류 시에는 503 을 발생시킵니다(fail-closed).
        """
        client = self._conn.client()
        if client is None:
            logger.warning("문서 추출 요청 제한 저장소를 사용할 수 없어 요청을 막습니다")
            raise HTTPException(
                status_code=503,
                detail=AUTH_SERVICE_UNAVAILABLE_DETAIL,
            )
        entries: list[tuple[str, int]] = []
        labels: list[tuple[str, Any]] = []
        if user_id is not None:
            entries.append(
                (self._user_key(user_id), DOCUMENT_EXTRACTION_RATE_LIMIT_USER_MAX_REQUESTS)
            )
            labels.append(("사용자", user_id))
        if ip:
            entries.append((self._ip_key(ip), DOCUMENT_EXTRACTION_RATE_LIMIT_IP_MAX_REQUESTS))
            labels.append(("IP", ip))
        if not entries:
            return
        try:
            allowed, blocked_index, _counts = _acquire_quota(
                client, entries, DOCUMENT_EXTRACTION_RATE_LIMIT_WINDOW_SECONDS
            )
        except HTTPException:
            raise
        except Exception as exc:
            self._conn.invalidate(exc)
            logger.warning("문서 추출 요청 제한 처리 중 Redis 오류 발생, 요청을 막습니다: %s", exc)
            raise HTTPException(
                status_code=503,
                detail=AUTH_SERVICE_UNAVAILABLE_DETAIL,
            ) from exc
        if not allowed:
            if blocked_index is not None and 0 <= blocked_index < len(labels):
                kind, ident = labels[blocked_index]
                logger.warning("문서 추출 요청 제한 초과(%s): %s", kind, ident)
            raise HTTPException(
                status_code=429,
                detail=DOCUMENT_EXTRACTION_RATE_LIMIT_EXCEEDED_DETAIL,
            )

    def record_request(self, user_id: int | None, ip: str | None) -> None:
        """검사가 이미 증가시켰으므로 추가 기록이 없습니다."""


document_extraction_rate_limiter = DocumentExtractionRateLimiter()


def enforce_document_extraction_quota(request: Any, user: Any) -> None:
    """문서 추출 요청의 사용자·IP 축 한도를 검사하고 기록합니다."""
    user_id = getattr(user, "id", None)
    peer = request.client.host if request.client and request.client.host else ""
    ip = resolve_client_ip(peer, request.headers.get("x-forwarded-for"))
    document_extraction_rate_limiter.check_rate_limit(user_id, ip)
    document_extraction_rate_limiter.record_request(user_id, ip)


_rate_limit_exempt_production_warned = False


def _parse_rate_limit_exempt_usernames(raw: str) -> set[str]:
    """쉼표 구분 면제 목록을 이름 집합으로 해석합니다. 앞뒤 공백과 빈 항목은 버립니다."""
    return {name.strip() for name in raw.split(",") if name.strip()}


def is_rate_limit_exempt_user(user: Any) -> bool:
    """로그인 사용자 API 한도 면제 대상인지 호출 시점 설정으로 판정합니다."""
    global _rate_limit_exempt_production_warned

    raw = str(getattr(settings, "RATE_LIMIT_EXEMPT_USERNAMES", "") or "")
    exempt = _parse_rate_limit_exempt_usernames(raw)
    if not exempt:
        return False
    if settings.ENVIRONMENT == "production":
        if not _rate_limit_exempt_production_warned:
            _rate_limit_exempt_production_warned = True
            logger.warning(
                "RATE_LIMIT_EXEMPT_USERNAMES 가 설정되었으나 production 에서는 무시합니다."
            )
        return False
    username = getattr(user, "username", None)
    return bool(username) and username in exempt


def enforce_anonymous_api_quota(request: Any, user: Any) -> None:
    """API 요청 쿼터를 적용합니다. 로그인 사용자는 인증 제한기, 아니면 익명 제한기를 씁니다."""
    if user is not None:
        if is_rate_limit_exempt_user(user):
            return
        user_id = getattr(user, "id", None)
        authenticated_api_rate_limiter.check_rate_limit(user_id)
        authenticated_api_rate_limiter.record_request(user_id)
        return
    peer = request.client.host if request.client and request.client.host else ""
    ip = resolve_client_ip(peer, request.headers.get("x-forwarded-for"))
    anonymous_api_rate_limiter.check_rate_limit(ip)
    anonymous_api_rate_limiter.record_request(ip)


class SignupRateLimiter:
    """회원가입 요청 제한기 (IP 축 고정 윈도우).

    Redis 를 사용하여 회원가입 시도 횟수를 기록하고 임계치 초과 시 429 로 차단합니다.
    Redis 가 다운되거나 사용 불가할 때는 503 으로 차단합니다 (fail-closed).
    임계값과 윈도우 시간은 settings 에서 동적으로 조회하여 변경에 즉각 반응합니다.
    """

    def __init__(self, connection: RedisConnection | None = None):
        self._conn = connection or login_rate_limiter._conn

    @property
    def max_attempts(self) -> int:
        return int(getattr(settings, "SIGNUP_RATE_LIMIT_MAX", 10))

    @property
    def window_seconds(self) -> int:
        return int(getattr(settings, "SIGNUP_RATE_LIMIT_WINDOW_SECONDS", 3600))

    def _key(self, ip: str) -> str:
        return f"{SIGNUP_RATE_LIMIT_PREFIX}{ip}"

    def check_rate_limit(self, ip: str | None) -> None:
        """회원가입 요청 수를 검사하고 시도를 원자적으로 기록합니다.

        초과 시 429, Redis 미가용·기록 실패 시 503 입니다(fail-closed).
        """
        client = self._conn.client()
        if client is None:
            raise HTTPException(
                status_code=503,
                detail=AUTH_SERVICE_UNAVAILABLE_DETAIL,
            )
        if not ip:
            return
        try:
            allowed, _blocked, _counts = _acquire_quota(
                client, [(self._key(ip), self.max_attempts)], self.window_seconds
            )
        except HTTPException:
            raise
        except Exception as exc:
            self._conn.invalidate(exc)
            logger.warning("회원가입 시도 제한 처리 중 Redis 오류 발생: %s", exc)
            raise HTTPException(
                status_code=503,
                detail=AUTH_SERVICE_UNAVAILABLE_DETAIL,
            ) from exc
        if not allowed:
            logger.warning("IP 회원가입 시도 제한 초과: %s", ip)
            raise HTTPException(
                status_code=429,
                detail=SIGNUP_RATE_LIMIT_EXCEEDED_DETAIL,
            )

    def record_attempt(self, ip: str | None) -> None:
        """검사가 이미 증가시켰으므로 추가 기록이 없습니다."""


signup_rate_limiter = SignupRateLimiter()


def _parse_trusted_proxies() -> list[ipaddress._BaseNetwork]:
    """settings.TRUSTED_PROXY_IPS 를 네트워크 목록으로 해석합니다.

    잘못된 항목은 조용히 버립니다. 설정 오타 하나로 인증 전체가 죽는 편보다
    그 항목만 신뢰하지 않는 편이 안전합니다.
    """
    networks: list[ipaddress._BaseNetwork] = []
    for raw in str(getattr(settings, "TRUSTED_PROXY_IPS", "") or "").split(","):
        item = raw.strip()
        if not item:
            continue
        try:
            networks.append(ipaddress.ip_network(item, strict=False))
        except ValueError:
            logger.warning("TRUSTED_PROXY_IPS 항목을 해석하지 못해 무시합니다: %s", item)
    return networks


def _is_trusted_proxy(addr: str, networks: list[ipaddress._BaseNetwork]) -> bool:
    if not networks:
        return False
    try:
        parsed = ipaddress.ip_address(addr)
    except ValueError:
        return False
    return any(parsed in net for net in networks)


def resolve_client_ip(peer_ip: str | None, forwarded_for: str | None) -> str:
    """시도 제한에 쓸 클라이언트 IP 를 정합니다.

    직접 연결한 피어가 신뢰 프록시일 때만 X-Forwarded-For 를 해석합니다.
    검증 없이 헤더를 믿으면 공격자가 값을 위조해 IP 축 제한을 우회하거나
    임의의 주소를 잠글 수 있으므로, 신뢰 목록이 비어 있으면 헤더를 무시합니다.

    헤더는 왼쪽이 원 클라이언트이고 오른쪽으로 갈수록 가까운 프록시입니다.
    오른쪽부터 신뢰 프록시를 걷어내고 처음 만나는 비신뢰 주소를 씁니다.
    """
    peer = (peer_ip or "").strip() or "127.0.0.1"
    networks = _parse_trusted_proxies()
    if not _is_trusted_proxy(peer, networks):
        return peer

    hops = [h.strip() for h in str(forwarded_for or "").split(",") if h.strip()]
    for hop in reversed(hops):
        if not _is_trusted_proxy(hop, networks):
            try:
                ipaddress.ip_address(hop)
            except ValueError:
                continue
            return hop
    # 모든 홉이 신뢰 프록시이거나 헤더가 비었으면 피어 주소로 되돌아갑니다.
    return peer
