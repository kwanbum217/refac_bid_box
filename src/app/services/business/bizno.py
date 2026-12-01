"""사업자등록번호 정규화·체크섬 검증·조회용 해시.

설계서 8.1 과 결정 D4-1(암호화 저장 별도)에 따라 이 모듈은 평문을 보관하지 않고
조회·대조에 필요한 해시만 만든다.
"""

from __future__ import annotations

import hashlib
import hmac
import re

_BIZNO_PATTERN = re.compile(r"^\d{10}$")
_CHECKSUM_WEIGHTS = (1, 3, 7, 1, 3, 7, 1, 3, 5)
_SEPARATORS = re.compile(r"[\s-]")
_FOREIGN_CORP_PREFIXES = ("F", "f")


def normalize_bizno(text: str | None) -> str | None:
    """하이픈·공백을 제거해 10자리 숫자로 정규화한다.

    외국법인 번호(`F` 로 시작)와 형식이 맞지 않는 값은 None 을 돌려준다.
    """
    if text is None:
        return None
    compact = _SEPARATORS.sub("", str(text))
    if not compact or compact[0] in _FOREIGN_CORP_PREFIXES:
        return None
    if _BIZNO_PATTERN.match(compact) is None:
        return None
    return compact


def is_valid_bizno(bizno: str | None) -> bool:
    """국세청 체크섬 공식으로 사업자등록번호를 검증한다."""
    normalized = normalize_bizno(bizno)
    if normalized is None:
        return False
    digits = [int(ch) for ch in normalized]
    total = sum(weight * digit for weight, digit in zip(_CHECKSUM_WEIGHTS, digits, strict=False))
    total += (digits[8] * 5) // 10
    check_digit = (10 - total % 10) % 10
    return check_digit == digits[9]


def bizno_lookup_hash(bizno: str | None, *, secret: str) -> str:
    """조회 대조용 HMAC-SHA256 hex. secret 은 호출자가 settings.SECRET_KEY 를 넘긴다."""
    normalized = normalize_bizno(bizno)
    if normalized is None:
        raise ValueError("정규화할 수 없는 사업자등록번호입니다.")
    if not secret:
        raise ValueError("HMAC 시크릿이 비어 있습니다.")
    return hmac.new(
        secret.encode("utf-8"),
        normalized.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
