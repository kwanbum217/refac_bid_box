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
import threading
import time
from typing import Any

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.dialects.mysql import insert as mysql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.sql.dml import Insert

from src.app.core.cache import RedisConnection
from src.app.core.config import settings
from src.app.core.db import SessionLocal
from src.app.core.timeutil import utcnow
from src.app.models.accounts import SessionGeneration

logger = logging.getLogger(__name__)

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
# 사용자별 세대 번호. 세션을 만들 때 그 시점의 세대를 함께 저장하고, 읽을 때
# 저장된 세대가 현재보다 작으면 그 세션을 파기합니다. 세대를 1 올리면 그
# 사용자의 모든 세션이 한 번에 무효가 되며, 이것이 전체 로그아웃입니다.
# 정본은 accounts_session_generation 테이블이고 Redis 는 캐시입니다. 운영 Redis 는
# volatile-lru 라 TTL 없는 키는 축출되지 않고 쌓이므로 캐시에는 만료를 둡니다.
# 만료는 세션 절대 수명(14일)보다 길게 잡아 캐시가 살아 있는 동안 세대가 유지되게 합니다.
SESSION_GENERATION_PREFIX = "auth:user_epoch:"
SESSION_GENERATION_TTL_SECONDS = 60 * 60 * 24 * 30
SESSION_GENERATION_FIELD = "generation"
_SESSION_GENERATION_UNCHECKED_FIELD = "generation_unchecked"
SESSION_GENERATION_MARKER_PREFIX = "auth:user_epoch_marker:"
SESSION_GENERATION_MARKER_TTL_SECONDS = 30
SESSION_GENERATION_DIRTY_PREFIX = "dirty:"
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

    @staticmethod
    def _generation_key(user_id: int) -> str:
        return f"{SESSION_GENERATION_PREFIX}{user_id}"

    @staticmethod
    def _generation_marker_key(user_id: int) -> str:
        return f"{SESSION_GENERATION_MARKER_PREFIX}{user_id}"

    @staticmethod
    def _decode_redis_text(raw: Any) -> str | None:
        if raw is None:
            return None
        if isinstance(raw, bytes):
            return raw.decode("utf-8", errors="replace")
        return str(raw)

    def _read_generation_marker(self, client: Any, user_id: int) -> str | None:
        return self._decode_redis_text(client.get(self._generation_marker_key(user_id)))

    def _set_generation_marker(self, client: Any, user_id: int, value: str) -> None:
        key = self._generation_marker_key(user_id)
        try:
            client.set(key, value, ex=SESSION_GENERATION_MARKER_TTL_SECONDS)
        except (AttributeError, TypeError):
            client.setex(key, SESSION_GENERATION_MARKER_TTL_SECONDS, value)

    def _clear_generation_marker(self, client: Any, user_id: int, expected: str) -> None:
        key = self._generation_marker_key(user_id)
        eval_fn = getattr(client, "eval", None)
        if callable(eval_fn):
            try:
                result = eval_fn(
                    "if redis.call('GET', KEYS[1]) == ARGV[1] then "
                    "return redis.call('DEL', KEYS[1]) else return 0 end",
                    1,
                    key,
                    expected,
                )
            except Exception as exc:
                self._conn.invalidate(exc)
                logger.warning("세대 갱신 표시 정리 중 Redis 오류 발생: %s", exc)
                return
            if isinstance(result, int) and not isinstance(result, bool):
                return
        try:
            if self._decode_redis_text(client.get(key)) == expected:
                client.delete(key)
        except Exception as exc:
            self._conn.invalidate(exc)
            logger.warning("세대 갱신 표시 정리 중 Redis 오류 발생: %s", exc)

    def current_generation(self, user_id: int) -> int:
        """사용자의 현재 세대 번호. 정본은 DB 이고 Redis 는 캐시입니다.

        캐시에 값이 있으면 요청 경로에서 DB 를 조회하지 않습니다. 캐시가 비어
        있을 때만 DB(정본)에서 읽어 같은 TTL 로 다시 채우므로, Redis 데이터가
        지워져도 다음 요청에서 세대가 복원되고 이미 무효화한 세션이 되살아나지
        않습니다. 행이 없는 사용자는 세대 0 이며 그 0 도 캐시합니다.

        캐시를 채울 때는 키가 없을 때만 씁니다. DB 를 읽은 직후 전체 로그아웃이
        새 세대를 캐시했을 수 있는데, 그때 덮어쓰면 옛 값이 남아 무효화한 세션이
        되살아납니다. 키가 이미 있으면 그 값을 다시 읽어 최신 세대를 돌려줍니다.

        기존 세션(세대 필드 없음)은 세대 0 으로 보므로, 배포 직후에는 현재
        세대도 0 이라 종전 세션이 일괄 로그아웃되지 않습니다. Redis 를 쓸 수
        없으면 종전과 같이 fail-closed(개발 환경 로컬 대체)로 0 을 돌려줍니다.
        DB 조회가 실패하면 경고 로그 후 0 을 돌려주되 캐시에 채우지 않습니다.
        """
        return self._current_generation_value(user_id, strict=False)

    def current_generation_strict(self, user_id: int) -> int:
        """세션 판정용 세대 조회. DB 조회 실패를 0 이 아니라 저장소 장애로 알립니다."""
        return self._current_generation_value(user_id, strict=True)

    def _current_generation_value(self, user_id: int, *, strict: bool) -> int:
        client = self._conn.client()
        if client is None:
            self._fallback("Redis 연결 없음")
            return 0
        self._degraded_logged = False
        try:
            marker = self._read_generation_marker(client, user_id)
        except Exception as exc:
            self._conn.invalidate(exc)
            self._fallback(f"세대 조회 실패: {exc}")
            return 0
        if marker is not None:
            return self._resolve_generation_with_marker(client, user_id, marker, strict=strict)
        key = self._generation_key(user_id)
        try:
            raw = client.get(key)
        except Exception as exc:
            self._conn.invalidate(exc)
            self._fallback(f"세대 조회 실패: {exc}")
            return 0
        if raw is not None:
            try:
                cached_generation = int(raw)
            except (TypeError, ValueError):
                logger.warning("세대 캐시 값을 해석할 수 없어 DB 정본을 읽습니다")
                try:
                    client.delete(key)
                except Exception as exc:
                    self._conn.invalidate(exc)
            else:
                try:
                    marker_after = self._read_generation_marker(client, user_id)
                except Exception as exc:
                    self._conn.invalidate(exc)
                    self._fallback(f"세대 조회 실패: {exc}")
                    return 0
                if marker_after is None:
                    return cached_generation
                return self._resolve_generation_with_marker(
                    client, user_id, marker_after, strict=strict
                )
        generation = self._read_persisted_generation(user_id)
        if generation is None:
            if strict:
                raise SessionStoreUnavailable("세대 DB 조회 실패")
            return 0
        cached = self._cache_generation(client, user_id, generation)
        return generation if cached is None else cached

    def _resolve_generation_with_marker(
        self, client: Any, user_id: int, marker: str, *, strict: bool
    ) -> int:
        generation = self._read_persisted_generation(user_id)
        if generation is None:
            if strict:
                raise SessionStoreUnavailable("세대 DB 조회 실패")
            return 0
        if not marker.startswith(SESSION_GENERATION_DIRTY_PREFIX):
            # 갱신이 진행 중인 동안에는 캐시를 신뢰하지 않고 DB 정본만 본다.
            return generation
        cached = self._cache_generation(client, user_id, generation)
        if cached is not None and cached >= generation:
            self._clear_generation_marker(client, user_id, marker)
            return cached
        return generation

    def bump_generation(self, user_id: int) -> int:
        """세대를 1 올리고 새 값을 돌려줍니다. 전체 로그아웃이 이 값을 씁니다.

        순서가 중요합니다. 먼저 세대 캐시 키를 지우고(삭제 실패는 Redis 장애로
        처리하며 DB 를 올리지 않습니다), 다음으로 DB 정본에서 그 사용자의 행을
        원자적으로 1 올려 커밋하고(행이 없으면 1 로 생성), 마지막으로 새 값을
        TTL 과 함께 캐시에 씁니다. 캐시 기록이 실패해도 키가 이미 지워져 있어
        옛 값이 남지 않으므로 다음 읽기가 DB 정본에서 복원합니다. DB 저장에
        실패하면 무효화를 기록하지 못한 것이므로 SessionStoreUnavailable 로
        실패시킵니다. Redis 장애 처리는 다른 세션 연산과 같게 맞춥니다
        (fail-closed, 개발 환경에서만 프로세스 로컬 대체). 유휴·절대 만료
        동작은 건드리지 않습니다.
        """
        client = self._conn.client()
        if client is None:
            self._fallback("Redis 연결 없음")
            return self._discard_local_sessions(user_id)
        self._degraded_logged = False
        token = secrets.token_hex(8)
        progress = f"progress:{token}"
        try:
            self._set_generation_marker(client, user_id, progress)
        except Exception as exc:
            self._conn.invalidate(exc)
            self._fallback(f"세대 갱신 표시 실패: {exc}")
            return self._discard_local_sessions(user_id)
        try:
            client.delete(self._generation_key(user_id))
        except Exception as exc:
            self._conn.invalidate(exc)
            self._fallback(f"세대 캐시 삭제 실패: {exc}")
            return self._discard_local_sessions(user_id)
        value = self._bump_persisted_generation(user_id)
        if self._write_generation_cache(client, user_id, value):
            self._clear_generation_marker(client, user_id, progress)
            return value
        try:
            self._set_generation_marker(
                client, user_id, f"{SESSION_GENERATION_DIRTY_PREFIX}{token}"
            )
        except Exception as exc:
            logger.warning("세대 캐시 불신 표시를 남기지 못했습니다: %s", exc)
        return value

    @staticmethod
    def _read_persisted_generation(user_id: int) -> int | None:
        """DB 정본에서 세대를 읽습니다. 행이 없으면 0, 조회 실패면 None 입니다.

        None 은 값을 모른다는 뜻이라 호출부가 캐시를 채우지 않습니다. 0(행 없음)은
        정상 값이므로 캐시에 채웁니다.
        """
        try:
            with SessionLocal() as db:
                generation = db.execute(
                    select(SessionGeneration.generation).where(SessionGeneration.user_id == user_id)
                ).scalar_one_or_none()
        except SQLAlchemyError as exc:
            logger.warning("세션 세대 DB 조회 실패, 0 으로 처리합니다: %s", exc)
            return None
        return 0 if generation is None else int(generation)

    @staticmethod
    def _bump_persisted_generation(user_id: int) -> int:
        """DB 정본의 세대를 한 문장으로 원자적으로 1 올리고 새 값을 돌려줍니다.

        MySQL·MariaDB 는 INSERT ... ON DUPLICATE KEY UPDATE, SQLite(시험)는
        ON CONFLICT DO UPDATE 를 써서 동시 요청에도 증가가 유실되지 않습니다.
        """
        try:
            with SessionLocal() as db:
                now = utcnow()
                statement: Insert
                if db.get_bind().dialect.name in ("mysql", "mariadb"):
                    statement = mysql_insert(SessionGeneration).values(
                        user_id=user_id, generation=1, updated_at=now
                    )
                    statement = statement.on_duplicate_key_update(
                        generation=SessionGeneration.generation + 1, updated_at=now
                    )
                else:
                    statement = sqlite_insert(SessionGeneration).values(
                        user_id=user_id, generation=1, updated_at=now
                    )
                    statement = statement.on_conflict_do_update(
                        index_elements=[SessionGeneration.user_id],
                        set_={
                            "generation": SessionGeneration.generation + 1,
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

    def _cache_generation(self, client: Any, user_id: int, generation: int) -> int | None:
        """DB 정본에서 읽은 세대를 캐시에 채우고 캐시에 있는 값을 돌려줍니다.

        키가 없을 때만 씁니다(nx). 캐시 미스로 DB 를 읽은 사이에 전체 로그아웃이
        세대를 올리고 새 값을 캐시했을 수 있는데, 그때 덮어쓰면 옛 값이 TTL 동안
        캐시에 남아 이미 무효화한 세션이 되살아납니다. 키가 이미 있으면 그 값을
        다시 읽어 돌려주므로 경쟁 중인 요청도 최신 세대를 봅니다.

        캐시 기록·재조회 실패는 삼키고 None 을 돌려줍니다. 호출부는 DB 에서 읽은
        값을 그대로 쓰고, 다음 요청이 다시 DB 에서 읽어 캐시를 채웁니다.
        """
        key = self._generation_key(user_id)
        eval_fn = getattr(client, "eval", None)
        if callable(eval_fn):
            try:
                result = eval_fn(
                    "local current = redis.call('GET', KEYS[1]) "
                    "if current then local n = tonumber(current) "
                    "if n and n >= tonumber(ARGV[1]) then return n end end "
                    "redis.call('SET', KEYS[1], ARGV[1], 'EX', ARGV[2]) "
                    "return tonumber(ARGV[1])",
                    1,
                    key,
                    str(generation),
                    str(SESSION_GENERATION_TTL_SECONDS),
                )
            except Exception as exc:
                self._conn.invalidate(exc)
                logger.warning("세대 캐시 기록 중 Redis 오류 발생: %s", exc)
                return None
            if isinstance(result, int) and not isinstance(result, bool):
                return result
        try:
            raw = client.get(key)
        except Exception as exc:
            self._conn.invalidate(exc)
            logger.warning("세대 캐시 조회 중 Redis 오류 발생: %s", exc)
            return None
        if raw is not None:
            try:
                existing = int(raw)
            except (TypeError, ValueError):
                existing = None
            if existing is not None and existing >= generation:
                return existing
        try:
            written = client.set(key, str(generation), ex=SESSION_GENERATION_TTL_SECONDS)
        except AttributeError:
            try:
                client.setex(key, SESSION_GENERATION_TTL_SECONDS, str(generation))
                return generation
            except Exception as exc:
                self._conn.invalidate(exc)
                logger.warning("세대 캐시 기록 중 Redis 오류 발생: %s", exc)
                return None
        except Exception as exc:
            self._conn.invalidate(exc)
            logger.warning("세대 캐시 기록 중 Redis 오류 발생: %s", exc)
            return None
        return generation if written else None

    def _write_generation_cache(self, client: Any, user_id: int, generation: int) -> bool:
        """bump 로 올린 새 세대를 캐시에 씁니다. 성공 여부를 돌려줍니다."""
        key = self._generation_key(user_id)
        eval_fn = getattr(client, "eval", None)
        if callable(eval_fn):
            try:
                result = eval_fn(
                    "local current = redis.call('GET', KEYS[1]) "
                    "if current then local n = tonumber(current) "
                    "if n and n >= tonumber(ARGV[1]) then return 1 end end "
                    "redis.call('SETEX', KEYS[1], ARGV[2], ARGV[1]) return 1",
                    1,
                    key,
                    str(generation),
                    str(SESSION_GENERATION_TTL_SECONDS),
                )
            except Exception as exc:
                self._conn.invalidate(exc)
                logger.warning(
                    "세대 캐시 기록 중 Redis 오류 발생, 다음 읽기가 DB 에서 복원합니다: %s",
                    exc,
                )
                return False
            if isinstance(result, int) and not isinstance(result, bool):
                return True
        try:
            raw = client.get(key)
        except Exception as exc:
            self._conn.invalidate(exc)
            logger.warning(
                "세대 캐시 조회 중 Redis 오류 발생, 다음 읽기가 DB 에서 복원합니다: %s", exc
            )
            return False
        if raw is not None:
            try:
                existing = int(raw)
            except (TypeError, ValueError):
                existing = None
            if existing is not None and existing >= generation:
                return True
        try:
            client.setex(key, SESSION_GENERATION_TTL_SECONDS, str(generation))
            return True
        except Exception as exc:
            self._conn.invalidate(exc)
            logger.warning(
                "세대 캐시 기록 중 Redis 오류 발생, 다음 읽기가 DB 에서 복원합니다: %s", exc
            )
            return False

    def _discard_local_sessions(self, user_id: int) -> int:
        """로컬 대체 저장소에서 그 사용자의 세션을 모두 지웁니다.

        Redis 를 쓸 수 없는 개발 환경에서는 세대 키 대신 직접 삭제로 같은
        효과를 냅니다. 돌려주는 값은 세대가 아니라 삭제 결과 표시인 1 입니다.
        """
        victims = [
            key for key, (_, payload) in self._local.items() if payload.get("user_id") == user_id
        ]
        for key in victims:
            self._local.pop(key, None)
        return 1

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
            self._refresh_activity(client, token, payload)
        return True

    def _refresh_activity(self, client: Any, token: str, payload: dict[str, Any]) -> None:
        """절대 만료(남은 TTL)를 유지한 채 활동 시각만 다시 씁니다.

        갱신은 쓰기 부담을 줄이려 일정 간격이 지났을 때만 부르며, 실패해도 이미
        유효성이 확인된 세션을 로그아웃시키지 않도록 삼킵니다.
        """
        key = self._key(token)
        serialized = json.dumps(payload, ensure_ascii=False)
        set_fn = getattr(client, "set", None)
        if callable(set_fn):
            try:
                set_fn(key, serialized, xx=True, keepttl=True)
                return
            except TypeError:
                pass
            except Exception as exc:
                self._conn.invalidate(exc)
                logger.warning("세션 활동 시각 갱신 중 Redis 오류 발생: %s", exc)
                return
        eval_fn = getattr(client, "eval", None)
        if callable(eval_fn):
            try:
                result = eval_fn(
                    "if redis.call('EXISTS', KEYS[1]) == 1 then "
                    "redis.call('SET', KEYS[1], ARGV[1], 'KEEPTTL') return 1 end return 0",
                    1,
                    key,
                    serialized,
                )
            except Exception as exc:
                self._conn.invalidate(exc)
                logger.warning("세션 활동 시각 갱신 중 Redis 오류 발생: %s", exc)
                return
            if isinstance(result, int) and not isinstance(result, bool):
                return
        try:
            ttl = client.ttl(key)
            if ttl is None or int(ttl) <= 0:
                return
            if client.get(key) is None:
                return
            ttl = client.ttl(key)
            if ttl is None or int(ttl) <= 0:
                return
            client.setex(key, int(ttl), serialized)
        except Exception as exc:
            self._conn.invalidate(exc)
            logger.warning("세션 활동 시각 갱신 중 Redis 오류 발생: %s", exc)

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

    세대를 세션 값에 남겨 두면 전체 로그아웃 뒤 이전 세션을 읽을 때 현재
    세대와 대조해 파기할 수 있습니다. 현재 세대는 Redis 캐시를 먼저 보고
    캐시 미스일 때만 DB 정본을 읽습니다. 세션 저장소 호출은 create 한 번뿐이라
    저장소 연산별 장애 처리 계약(invalidate 1회)이 그대로 유지됩니다.
    """
    token = secrets.token_urlsafe(32)
    payload: dict[str, Any] = {"user_id": int(user_id), "username": username}
    try:
        payload[SESSION_GENERATION_FIELD] = session_store.current_generation_strict(int(user_id))
    except SessionStoreUnavailable:
        # 세대를 확인하지 못한 채 세션을 만들면 알 수 없음 표시를 남깁니다.
        payload[_SESSION_GENERATION_UNCHECKED_FIELD] = True
        logger.warning("세션 생성 시 세대를 확인하지 못해 세대 필드 없이 만듭니다")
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
    """저장된 세대가 현재 세대보다 작으면 세션을 파기하고 None 을 돌려줍니다.

    세대 필드가 없는 배포 이전 세션은 세대 0 으로 봅니다. 최종 반환값에서는
    세대 필드를 제거해 세션 payload 계약을 바꾸지 않습니다.
    """
    user_id = payload.get("user_id")
    has_generation = SESSION_GENERATION_FIELD in payload
    stored = payload.get(SESSION_GENERATION_FIELD, 0)
    if isinstance(user_id, int) and isinstance(stored, int):
        if has_generation:
            current: int | None = session_store.current_generation_strict(user_id)
        else:
            try:
                current = session_store.current_generation_strict(user_id)
            except SessionStoreUnavailable:
                if not payload.get(_SESSION_GENERATION_UNCHECKED_FIELD):
                    raise
                current = None
        if isinstance(current, int) and stored < current:
            session_store.destroy(token)
            return None
    return {
        key: value
        for key, value in payload.items()
        if key not in (SESSION_GENERATION_FIELD, _SESSION_GENERATION_UNCHECKED_FIELD)
    }


def destroy_session(token: str | None) -> None:
    if token:
        session_store.destroy(token)


def invalidate_all_sessions(user_id: int) -> int:
    """그 사용자의 모든 세션(현재 세션 포함)을 무효로 만듭니다.

    DB 정본에서 세대 번호를 1 올려 커밋하고 그 값을 Redis 캐시에 TTL 과 함께
    씁니다. 이전 세대로 만들어진 세션은 읽을 때 파기되므로 Redis 캐시가
    사라져도 무효화는 유지됩니다. Redis 를 쓸 수 없는 개발 환경에서는 그
    사용자의 로컬 세션을 직접 지웁니다. 돌려주는 값은 새 세대 번호입니다.
    """
    return session_store.bump_generation(int(user_id))


RATE_LIMIT_IP_PREFIX = "auth:ratelimit:ip:"
RATE_LIMIT_ACCOUNT_PREFIX = "auth:ratelimit:account:"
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
  if updated == 1 then
    redis.call('EXPIRE', KEYS[i], tonumber(ARGV[#KEYS + 1]))
  end
  table.insert(result, updated)
end
return result
"""

_RATE_LIMIT_PENDING_LOCK = threading.RLock()
_FALLBACK_RATE_LIMIT_LOCK = threading.RLock()


def _quota_eval_result(client: Any, entries: list[tuple[str, int]], window: int) -> Any:
    """Lua 로 한도 검사·증가를 원자적으로 수행합니다. 지원 안 하면 None 입니다."""
    eval_fn = getattr(client, "eval", None)
    if not callable(eval_fn):
        return None
    keys = [key for key, _ in entries]
    args = [str(limit) for _, limit in entries] + [str(window)]
    result = eval_fn(_QUOTA_ACQUIRE_SCRIPT, len(keys), *keys, *args)
    if (
        isinstance(result, (list, tuple))
        and result
        and all(isinstance(value, int) and not isinstance(value, bool) for value in result)
    ):
        if int(result[0]) == 1:
            return ("allowed", [int(value) for value in result[1:]])
        if int(result[0]) == 0 and len(result) >= 2:
            return ("blocked", int(result[1]) - 1)
    return None


def _acquire_quota(
    client: Any, entries: list[tuple[str, int]], window: int
) -> tuple[tuple[str, Any], bool]:
    """한도 검사와 증가를 수행합니다.

    반환값은 ((결과, 상세), 기록완료여부) 입니다. 기록완료여부가 False 이면
    종전 get 검사 경로(시험용 Mock 등)이므로 record_* 가 직접 기록합니다.
    """
    evaluated = _quota_eval_result(client, entries, window)
    if evaluated is not None:
        return evaluated, True
    if callable(getattr(client, "eval", None)):
        for index, (key, limit) in enumerate(entries):
            raw = client.get(key)
            if raw is not None and int(raw) >= limit:
                return ("blocked", index), False
        return ("allowed", None), False
    with _FALLBACK_RATE_LIMIT_LOCK:
        priors: list[int] = []
        for index, (key, limit) in enumerate(entries):
            raw = client.get(key)
            current = 0 if raw is None else int(raw)
            if current >= limit:
                return ("blocked", index), False
            priors.append(current)
        pipe = client.pipeline()
        for (key, _limit), current in zip(entries, priors, strict=True):
            pipe.incr(key)
            if current == 0:
                pipe.expire(key, window)
        pipe.execute()
    return ("allowed", None), True


def _remember_rate_limit_reservation(limiter: Any, signature: tuple[Any, ...]) -> None:
    with _RATE_LIMIT_PENDING_LOCK:
        pending = getattr(limiter, "_reservations", None)
        if pending is None:
            pending = {}
            limiter._reservations = pending
        queue = pending.setdefault(signature, [])
        queue.append(True)


def _consume_rate_limit_reservation(limiter: Any, signature: tuple[Any, ...]) -> bool:
    with _RATE_LIMIT_PENDING_LOCK:
        pending = getattr(limiter, "_reservations", None)
        if not pending:
            return False
        queue = pending.get(signature)
        if not queue:
            return False
        queue.pop(0)
        if not queue:
            pending.pop(signature, None)
        return True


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

    def _signature(self, ip: str | None, username: str | None) -> tuple[Any, ...]:
        return (
            self._ip_key(ip) if ip else None,
            self._account_key(username) if username else None,
        )

    def check_rate_limit(self, ip: str | None, username: str | None) -> None:
        """시도 제한 초과 여부를 검사하고 시도 슬롯을 원자적으로 예약합니다.

        비밀번호를 시험하기 전에 이 슬롯을 예약하므로 동시 요청도 실패 허용
        횟수를 넘길 수 없습니다. 초과 시 429, Redis 미가용·기록 실패 시 503 입니다.
        """
        client = self._conn.client()
        if client is None:
            raise HTTPException(
                status_code=503,
                detail=AUTH_SERVICE_UNAVAILABLE_DETAIL,
            )
        entries: list[tuple[str, int]] = []
        labels: list[tuple[str, str]] = []
        if ip:
            entries.append((self._ip_key(ip), self.ip_max_attempts))
            labels.append(("ip", ip))
        if username:
            entries.append((self._account_key(username), self.account_max_attempts))
            labels.append(("account", username))
        if not entries:
            return

        try:
            (outcome, detail), recorded = _acquire_quota(client, entries, self.lockout_seconds)
        except HTTPException:
            raise
        except Exception as exc:
            self._conn.invalidate(exc)
            logger.warning("로그인 시도 제한 처리 중 Redis 오류 발생: %s", exc)
            raise HTTPException(
                status_code=503,
                detail=AUTH_SERVICE_UNAVAILABLE_DETAIL,
            ) from exc
        if outcome == "blocked":
            kind, ident = labels[int(detail)]
            if kind == "ip":
                logger.warning("IP 로그인 시도 제한 초과: %s", ident)
            else:
                logger.warning("계정 로그인 시도 제한 초과: %s", ident)
            raise HTTPException(
                status_code=429,
                detail=RATE_LIMIT_EXCEEDED_DETAIL,
            )
        if recorded:
            _remember_rate_limit_reservation(self, self._signature(ip, username))

    def record_failure(self, ip: str | None, username: str | None) -> None:
        """로그인 실패 시 잠금 시간을 갱신합니다.

        check_rate_limit 이 이미 슬롯을 예약했다면 그 예약을 소비하고 만료만
        연장합니다. 예약 없이 직접 불린 경우의 종전 동작은 유지합니다.
        """
        client = self._conn.client()
        if client is None:
            return
        signature = self._signature(ip, username)
        reserved = _consume_rate_limit_reservation(self, signature)
        lockout = self.lockout_seconds
        if reserved:
            try:
                pipe = client.pipeline()
                if ip:
                    pipe.expire(self._ip_key(ip), lockout)
                if username:
                    pipe.expire(self._account_key(username), lockout)
                pipe.execute()
            except Exception as exc:
                self._conn.invalidate(exc)
                logger.warning("로그인 실패 카운터 만료 연장 중 Redis 오류 발생: %s", exc)
                raise HTTPException(
                    status_code=503,
                    detail=AUTH_SERVICE_UNAVAILABLE_DETAIL,
                ) from exc
            return

        try:
            pipe = client.pipeline()
            if ip:
                key_ip = self._ip_key(ip)
                pipe.incr(key_ip)
                pipe.expire(key_ip, lockout)
            if username:
                key_acc = self._account_key(username)
                pipe.incr(key_acc)
                pipe.expire(key_acc, lockout)
            pipe.execute()
        except Exception as exc:
            self._conn.invalidate(exc)
            logger.warning("로그인 실패 카운터 기록 중 Redis 오류 발생: %s", exc)

    @staticmethod
    def _revert_reserved_counter(client: Any, key: str) -> None:
        raw = client.get(key)
        if raw is None:
            return
        current = int(raw)
        if current <= 1:
            client.delete(key)
            return
        try:
            pipe = client.pipeline()
            pipe.incr(key, -1)
            pipe.execute()
            return
        except TypeError:
            pass
        set_fn = getattr(client, "set", None)
        if callable(set_fn):
            set_fn(key, str(current - 1))
            return
        client.delete(key)

    def record_success(self, ip: str | None, username: str | None) -> None:
        """로그인 성공 시 계정 카운터를 지우고 예약한 IP 슬롯을 되돌립니다."""
        client = self._conn.client()
        if client is None:
            return
        signature = self._signature(ip, username)
        reserved = _consume_rate_limit_reservation(self, signature)
        try:
            if reserved and ip:
                self._revert_reserved_counter(client, self._ip_key(ip))
            if username:
                client.delete(self._account_key(username))
        except Exception as exc:
            self._conn.invalidate(exc)
            logger.warning("로그인 카운터 초기화 중 Redis 오류 발생: %s", exc)
            if reserved:
                raise HTTPException(
                    status_code=503,
                    detail=AUTH_SERVICE_UNAVAILABLE_DETAIL,
                ) from exc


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
        """현재 익명 요청 수를 검사하고 같은 동작으로 증가시킵니다."""
        client = self._conn.client()
        if client is None or not ip:
            return
        try:
            (outcome, _detail), recorded = _acquire_quota(
                client, [(self._key(ip), self.max_requests)], self.window_seconds
            )
        except HTTPException:
            raise
        except Exception as exc:
            self._conn.invalidate(exc)
            logger.warning("익명 API 요청 제한 조회 중 Redis 오류 발생, 제한을 건너뜁니다: %s", exc)
            return
        if outcome == "blocked":
            logger.warning("익명 API 요청 제한 초과: %s", ip)
            raise HTTPException(
                status_code=429,
                detail=ANONYMOUS_API_RATE_LIMIT_EXCEEDED_DETAIL,
            )
        if recorded:
            _remember_rate_limit_reservation(self, (self._key(ip),))

    def record_request(self, ip: str | None) -> None:
        """익명 요청을 현재 윈도우에 기록합니다."""
        client = self._conn.client()
        if client is None or not ip:
            return
        if _consume_rate_limit_reservation(self, (self._key(ip),)):
            return
        try:
            pipe = client.pipeline()
            key = self._key(ip)
            pipe.incr(key)
            pipe.expire(key, self.window_seconds)
            pipe.execute()
        except Exception as exc:
            self._conn.invalidate(exc)
            logger.warning("익명 API 요청 제한 기록 중 Redis 오류 발생, 제한을 건너뜁니다: %s", exc)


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
        """현재 로그인 요청 수를 검사하고 같은 동작으로 증가시킵니다."""
        client = self._conn.client()
        if client is None or user_id is None:
            return
        try:
            (outcome, _detail), recorded = _acquire_quota(
                client, [(self._key(user_id), self.max_requests)], self.window_seconds
            )
        except HTTPException:
            raise
        except Exception as exc:
            self._conn.invalidate(exc)
            logger.warning(
                "로그인 API 요청 제한 조회 중 Redis 오류 발생, 제한을 건너뜁니다: %s", exc
            )
            return
        if outcome == "blocked":
            logger.warning("로그인 API 요청 제한 초과: %s", user_id)
            raise HTTPException(
                status_code=429,
                detail=AUTHENTICATED_API_RATE_LIMIT_EXCEEDED_DETAIL,
            )
        if recorded:
            _remember_rate_limit_reservation(self, (self._key(user_id),))

    def record_request(self, user_id: int | None) -> None:
        """로그인 요청을 현재 윈도우에 기록합니다."""
        client = self._conn.client()
        if client is None or user_id is None:
            return
        if _consume_rate_limit_reservation(self, (self._key(user_id),)):
            return
        try:
            pipe = client.pipeline()
            key = self._key(user_id)
            pipe.incr(key)
            pipe.expire(key, self.window_seconds)
            pipe.execute()
        except Exception as exc:
            self._conn.invalidate(exc)
            logger.warning(
                "로그인 API 요청 제한 기록 중 Redis 오류 발생, 제한을 건너뜁니다: %s", exc
            )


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
            (outcome, detail), recorded = _acquire_quota(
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
        if outcome == "blocked":
            kind, ident = labels[int(detail)]
            logger.warning("문서 추출 요청 제한 초과(%s): %s", kind, ident)
            raise HTTPException(
                status_code=429,
                detail=DOCUMENT_EXTRACTION_RATE_LIMIT_EXCEEDED_DETAIL,
            )
        if recorded:
            _remember_rate_limit_reservation(self, self._signature(user_id, ip))

    def _signature(self, user_id: int | None, ip: str | None) -> tuple[Any, ...]:
        return (
            self._user_key(user_id) if user_id is not None else None,
            self._ip_key(ip) if ip else None,
        )

    def record_request(self, user_id: int | None, ip: str | None) -> None:
        """요청을 사용자·IP 축 카운터에 기록합니다. 두 키 모두 TTL 을 겁니다."""
        client = self._conn.client()
        if client is None:
            return
        if _consume_rate_limit_reservation(self, self._signature(user_id, ip)):
            return
        try:
            pipe = client.pipeline()
            if user_id is not None:
                key = self._user_key(user_id)
                pipe.incr(key)
                pipe.expire(key, DOCUMENT_EXTRACTION_RATE_LIMIT_WINDOW_SECONDS)
            if ip:
                key = self._ip_key(ip)
                pipe.incr(key)
                pipe.expire(key, DOCUMENT_EXTRACTION_RATE_LIMIT_WINDOW_SECONDS)
            pipe.execute()
        except Exception as exc:
            self._conn.invalidate(exc)
            logger.warning(
                "문서 추출 요청 제한 기록 중 Redis 오류 발생, 제한을 건너뜁니다: %s", exc
            )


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
            (outcome, _detail), recorded = _acquire_quota(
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
        if outcome == "blocked":
            logger.warning("IP 회원가입 시도 제한 초과: %s", ip)
            raise HTTPException(
                status_code=429,
                detail=SIGNUP_RATE_LIMIT_EXCEEDED_DETAIL,
            )
        if recorded:
            _remember_rate_limit_reservation(self, (self._key(ip),))

    def record_attempt(self, ip: str | None) -> None:
        """회원가입 시도를 기록합니다.

        check_rate_limit 이 이미 원자적으로 기록했으면 중복 증가하지 않고,
        예약 없이 직접 불린 경우에는 종전처럼 1회 기록합니다.
        """
        client = self._conn.client()
        if client is None or not ip:
            return
        if _consume_rate_limit_reservation(self, (self._key(ip),)):
            return

        key = self._key(ip)
        window = self.window_seconds
        try:
            pipe = client.pipeline()
            pipe.incr(key)
            pipe.expire(key, window)
            pipe.execute()
        except Exception as exc:
            self._conn.invalidate(exc)
            logger.warning("회원가입 시도 카운터 기록 중 Redis 오류 발생: %s", exc)
            raise HTTPException(
                status_code=503,
                detail=AUTH_SERVICE_UNAVAILABLE_DETAIL,
            ) from exc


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
