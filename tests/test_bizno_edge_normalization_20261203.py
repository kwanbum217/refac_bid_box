"""사업자등록번호 정규화·검증의 경계 시험.

정본: T-4 리뷰 관찰 후속. `src/app/services/business/bizno.py` 의 두 결함을 고정한다.

- 전각 숫자, 전각·유니코드 대시, 전각 공백, 탭·줄바꿈 혼합 입력도 반각 입력과
  같은 정규화 결과와 같은 조회 해시를 낸다.
- 정규화 결과가 `0000000000` 이면 국세청 체크섬을 통과하더라도 무효다.
- 반각 입력의 기존 정규화 결과·검증 결과는 바뀌지 않는다.
- 외국법인 접두 F 와 전각 F 는 계속 None 이다.

실제 사업자등록번호는 쓰지 않고 체크섬을 맞춘 합성 번호만 쓴다.
기준 코드에서는 전각·대시·전부 0 시험이 단언 실패한다.
"""

from __future__ import annotations

import pytest

from src.app.services.business.bizno import (
    bizno_lookup_hash,
    is_valid_bizno,
    normalize_bizno,
)

HASH_KEY = "unit-test-secret"
VALID_BIZNO = "1234567891"
OTHER_VALID_BIZNO = "2208162517"
INVALID_CHECKSUM_BIZNO = "1234567890"

# 전각 숫자와 전각 영문자는 소스에 그대로 쓰면 린터가 혼동 문자로 막으므로
# 이스케이프로 적는다.
FULLWIDTH_VALID_BIZNO = "\uff11\uff12\uff13\uff14\uff15\uff16\uff17\uff18\uff19\uff11"
FULLWIDTH_OTHER_VALID_BIZNO = "\uff12\uff12\uff10\uff18\uff11\uff16\uff12\uff15\uff11\uff17"
FULLWIDTH_ALL_ZERO_BIZNO = "\uff10" * 10
FULLWIDTH_F_PREFIX = "\uff26"

# 반각 표기 기준 결과와 같아야 하는 전각·유니코드 표기들.
EQUIVALENT_SPELLINGS = [
    FULLWIDTH_VALID_BIZNO,
    "\uff11\uff12\uff13\uff0d\uff14\uff15\uff0d\uff16\uff17\uff18\uff19\uff11",
    "\uff11\uff12\uff13-\uff14\uff15-\uff16\uff17\uff18\uff19\uff11",
    "123\uff0d45\uff0d67891",
    "123\u201045\u201067891",
    "123\u201145\u201167891",
    "123\u201245\u201267891",
    "123\u201345\u201367891",
    "123\u201445\u201467891",
    "123\u201545\u201567891",
    "123\u221245\u221267891",
    "123\ufe6345\ufe6367891",
    "123\uff0d45\uff0d67891",
    "123\u300045\u300067891",
    "123\t45\n67891",
    "123\r\n45 67891",
    " 123-45-67891 ",
]


@pytest.mark.parametrize("spelling", EQUIVALENT_SPELLINGS)
def test_normalize_equivalent_spellings(spelling: str) -> None:
    assert normalize_bizno(spelling) == VALID_BIZNO


@pytest.mark.parametrize("spelling", EQUIVALENT_SPELLINGS)
def test_lookup_hash_unchanged_for_equivalent_spellings(spelling: str) -> None:
    assert bizno_lookup_hash(spelling, secret=HASH_KEY) == bizno_lookup_hash(
        VALID_BIZNO, secret=HASH_KEY
    )


def test_fullwidth_digits_validate() -> None:
    assert is_valid_bizno(FULLWIDTH_VALID_BIZNO) is True
    assert is_valid_bizno(FULLWIDTH_OTHER_VALID_BIZNO) is True


def test_all_zero_is_invalid() -> None:
    assert normalize_bizno("0000000000") == "0000000000"
    assert is_valid_bizno("0000000000") is False
    assert is_valid_bizno("000-00-00000") is False
    assert is_valid_bizno(FULLWIDTH_ALL_ZERO_BIZNO) is False


def test_existing_examples_unchanged() -> None:
    assert normalize_bizno(VALID_BIZNO) == VALID_BIZNO
    assert normalize_bizno("123-45-67891") == VALID_BIZNO
    assert normalize_bizno(" 123 45 67891 ") == VALID_BIZNO
    assert is_valid_bizno(VALID_BIZNO) is True
    assert is_valid_bizno(OTHER_VALID_BIZNO) is True
    assert is_valid_bizno("123-45-67891") is True
    assert is_valid_bizno(INVALID_CHECKSUM_BIZNO) is False
    assert is_valid_bizno(None) is False
    assert is_valid_bizno("") is False


def test_foreign_corp_prefix_is_none() -> None:
    assert normalize_bizno("F1234567891") is None
    assert normalize_bizno("f1234567891") is None
    assert normalize_bizno(FULLWIDTH_F_PREFIX + FULLWIDTH_VALID_BIZNO) is None
    assert is_valid_bizno(FULLWIDTH_F_PREFIX + FULLWIDTH_VALID_BIZNO) is False
