"""AI 입찰 코파일럿 4단계 사업자번호 등록.

정본: `docs/design/ai_bid_copilot_stages_design_20261130.md` 8.1,
결정 D4-1(암호화 저장), D4-2(국세청 상태조회 우선).

| 함수 | 설명 |
| --- | --- |
| `get_user_bizno` | 복호화한 10자리 사업자번호. 없거나 키가 없으면 None |
| `get_identity` | 저장된 사업자번호 행. 다른 Task 가 검증 상태를 읽을 때 쓴다 |
| `register_bizno` | 형식 검증, 중복 확인, 국세청 상태조회, 암호문·해시 저장 |
| `delete_bizno` | 본인 사업자번호 삭제 |
| `mask_bizno` | 화면 표시용 마스킹(`123-45-*****`) |
| `is_registration_enabled` | 암호화 키가 올바르게 설정되어 등록 기능이 켜졌는지 |

평문은 DB·로그·응답에 남기지 않는다. `bizno_ciphertext` 는 Fernet 암호문,
`bizno_hash` 는 같은 번호를 찾기 위한 HMAC-SHA256 이다. 조회용 해시 비밀은
`SECRET_KEY` 가 아니라 `BIZNO_ENCRYPTION_KEY` 에서 HMAC 으로 파생해,
세션 시크릿을 교체해도 등록·조회가 깨지지 않게 한다.
"""

from __future__ import annotations

import hashlib
import hmac
from dataclasses import dataclass
from datetime import datetime

import httpx
from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import select
from sqlalchemy.orm import Session

from src.app.core.config import settings
from src.app.models.business import (
    BIZNO_METHOD_API,
    BIZNO_METHOD_CHECKSUM,
    AccountBusinessIdentity,
)
from src.app.services.business.bizno import (
    bizno_lookup_hash,
    is_valid_bizno,
    normalize_bizno,
)
from src.app.services.business.nts_client import (
    NTSClientError,
    fetch_business_status,
)

REASON_DISABLED = "disabled"
REASON_INVALID = "invalid"
REASON_DUPLICATE = "duplicate"
REASON_CLOSED = "closed"

NTS_CONTINUED_STATUS_CODE = "01"
NTS_CONTINUED_STATUS_LABEL = "계속사업자"

# 같은 키에서 조회용 해시 비밀을 분리 파생할 때 쓰는 문맥 문자열이다.
_LOOKUP_SECRET_CONTEXT = b"bidbox-bizno-lookup-v1"


@dataclass(frozen=True)
class IdentityResult:
    """등록 결과. 화면과 다른 서비스가 저장 여부·검증 상태를 읽는다."""

    saved: bool
    masked: str | None
    verified: bool
    reason: str | None


def _encryption_key() -> str:
    return settings.BIZNO_ENCRYPTION_KEY.strip()


def _fernet(key: str) -> Fernet | None:
    """키가 비었거나 Fernet 형식이 아니면 None. 잘못된 키로 예외를 내지 않는다."""
    if not key:
        return None
    try:
        return Fernet(key.encode("ascii"))
    except (ValueError, TypeError):
        return None


def is_registration_enabled() -> bool:
    """암호화 키가 설정되어 등록 기능이 켜졌는지."""
    return _fernet(_encryption_key()) is not None


def _lookup_secret(key: str) -> str:
    """조회용 해시 비밀. `SECRET_KEY` 와 무관하게 같은 키에서만 재현된다."""
    return hmac.new(key.encode("utf-8"), _LOOKUP_SECRET_CONTEXT, hashlib.sha256).hexdigest()


def mask_bizno(bizno_text: str | None) -> str:
    """화면 표시용 마스킹. 정규화할 수 없는 값은 빈 문자열이다."""
    normalized = normalize_bizno(bizno_text)
    if normalized is None:
        return ""
    return f"{normalized[:3]}-{normalized[3:5]}-*****"


def get_identity(session: Session, user_id: int) -> AccountBusinessIdentity | None:
    """본인 사업자번호 행. 계약대로 사용자당 1행만 쓰지만, 과거 중복이 있으면 최신 행이다."""
    return (
        session.execute(
            select(AccountBusinessIdentity)
            .where(AccountBusinessIdentity.user_id == user_id)
            .order_by(AccountBusinessIdentity.id.desc())
            .limit(1)
        )
        .scalars()
        .first()
    )


def get_user_bizno(session: Session, user_id: int) -> str | None:
    """복호화한 10자리 사업자번호. 없거나, 키가 없거나, 복호화에 실패하면 None."""
    row = get_identity(session, user_id)
    if row is None:
        return None
    fernet = _fernet(_encryption_key())
    if fernet is None:
        return None
    try:
        plaintext = fernet.decrypt(row.bizno_ciphertext.encode("utf-8")).decode("utf-8")
    except (InvalidToken, UnicodeDecodeError):
        return None
    return normalize_bizno(plaintext)


def _status_is_continued(status_code: str, status_label: str) -> bool:
    return status_code == NTS_CONTINUED_STATUS_CODE or status_label == NTS_CONTINUED_STATUS_LABEL


def _lookup_nts_status(bizno: str, *, client: httpx.Client | None) -> bool | None:
    """국세청 상태조회 1회. 계속사업자면 True, 휴·폐업이면 False.

    키가 없거나 호출이 실패하면 None 을 돌려주어 체크섬 검증으로 남긴다.
    """
    service_key = settings.NTS_BIZ_STATUS_SERVICE_KEY.strip()
    if not service_key:
        return None
    try:
        if client is not None:
            statuses = fetch_business_status([bizno], client=client, service_key=service_key)
        else:
            with httpx.Client() as http_client:
                statuses = fetch_business_status(
                    [bizno], client=http_client, service_key=service_key
                )
    except (NTSClientError, httpx.HTTPError):
        return None
    for status in statuses:
        if status.bizno != bizno:
            continue
        if not status.status_code and not status.status_label:
            return None
        return _status_is_continued(status.status_code, status.status_label)
    return None


def register_bizno(
    session: Session,
    *,
    user_id: int,
    bizno_text: str | None,
    now: datetime,
    client: httpx.Client | None = None,
) -> IdentityResult:
    """본인 사업자번호를 등록하거나 교체한다.

    - 암호화 키가 없으면 저장하지 않고 `disabled`
    - 체크섬이 틀리면 저장하지 않고 `invalid`
    - 같은 번호를 다른 회원이 쓰면 저장하지 않고 `duplicate`
    - 국세청 상태조회가 휴·폐업을 알리면 저장하되 `verified=False`, `closed`
    - 키가 없거나 호출이 실패하면 체크섬 검증만 하고 미확인으로 저장

    사용자당 1행을 유지하므로 재등록은 기존 행을 교체한다.
    """
    key = _encryption_key()
    fernet = _fernet(key)
    if fernet is None:
        return IdentityResult(saved=False, masked=None, verified=False, reason=REASON_DISABLED)

    normalized = normalize_bizno(bizno_text)
    if normalized is None or not is_valid_bizno(normalized):
        return IdentityResult(saved=False, masked=None, verified=False, reason=REASON_INVALID)

    lookup_hash = bizno_lookup_hash(normalized, secret=_lookup_secret(key))
    conflict = session.execute(
        select(AccountBusinessIdentity.id).where(
            AccountBusinessIdentity.bizno_hash == lookup_hash,
            AccountBusinessIdentity.user_id != user_id,
        )
    ).first()
    if conflict is not None:
        return IdentityResult(saved=False, masked=None, verified=False, reason=REASON_DUPLICATE)

    verified = False
    reason: str | None = None
    method = BIZNO_METHOD_CHECKSUM
    continued = _lookup_nts_status(normalized, client=client)
    if continued is not None:
        method = BIZNO_METHOD_API
        if continued:
            verified = True
        else:
            reason = REASON_CLOSED

    ciphertext = fernet.encrypt(normalized.encode("utf-8")).decode("ascii")
    row = get_identity(session, user_id)
    if row is None:
        row = AccountBusinessIdentity(
            user_id=user_id,
            bizno_ciphertext=ciphertext,
            bizno_hash=lookup_hash,
            verified=verified,
            verified_at=now if verified else None,
            method=method,
        )
        session.add(row)
    else:
        row.bizno_ciphertext = ciphertext
        row.bizno_hash = lookup_hash
        row.verified = verified
        row.verified_at = now if verified else None
        row.method = method
    session.commit()
    return IdentityResult(
        saved=True,
        masked=mask_bizno(normalized),
        verified=verified,
        reason=reason,
    )


def delete_bizno(session: Session, user_id: int) -> bool:
    """본인 사업자번호 행을 지운다. 지울 행이 없으면 False."""
    rows = (
        session.execute(
            select(AccountBusinessIdentity).where(AccountBusinessIdentity.user_id == user_id)
        )
        .scalars()
        .all()
    )
    if not rows:
        return False
    for row in rows:
        session.delete(row)
    session.commit()
    return True
