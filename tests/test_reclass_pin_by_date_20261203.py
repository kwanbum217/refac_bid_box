"""
tests/test_reclass_pin_by_date_20261203.py

첨부 재분류로 적격심사가 된 일반용역 공고가 인용 규칙 키의 판(현행판)을 그대로 쓰지
않고, 공고일이 속한 판의 같은 별표 번호로 고정되는지 검증합니다.

판정기(method_reclass_rules.py)는 판 구분 없는 '조달청 일반용역 적격심사 세부기준'
문구에 현행판 키를 붙이므로 2026-05-26 이전 공고도
SERVC_QUAL_POST_20260526_ATTACH_01 로 고정됩니다. 같은 기간 원래 낙030001 공고는
공고일 판(예: 2025-09-01판)으로 계산하므로, 재분류도 공고일 판의 같은 별표를 써야
시행일 대조(RULE_REGIME_MISMATCH)에서 막히지 않습니다.

새 모듈·새 심볼 import 는 시험 함수 안에서 합니다. 기준 코드에서 수집 오류가 아니라
단언 실패가 되게 하기 위해서입니다.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

POST_20260526_FACILITY = "SERVC_QUAL_POST_20260526_ATTACH_01"
POST_20260526_PASSENGER = "SERVC_QUAL_POST_20260526_ATTACH_03"
POST_20260526_ANNEX_19 = "SERVC_QUAL_POST_20260526_ATTACH_19"
PRE_20250901_FACILITY = "SERVC_QUAL_PRE_20250901_ATTACH_01"
PRE_20250901_PASSENGER = "SERVC_QUAL_PRE_20250901_ATTACH_03"
PRE_20230501_PASSENGER = "SERVC_QUAL_PRE_20230501_ATTACH_03"
POST_20260526_PASSENGER_ID = "SERVC_QUAL_POST_20260526_ATTACH_03"
POST_20260727_PASSENGER = "SERVC_QUAL_POST_20260727_ATTACH_03"
RULE_REGIME_MISMATCH = "RULE_REGIME_MISMATCH"
NOT_QUALIFICATION = "NOT_QUALIFICATION_METHOD"
RECLASS_MARKER = "RECLASS_ATTACHMENT"


def _reclass(rule_key: str | None):
    """저장소가 돌려주는 재분류 판정과 같은 모양의 값입니다."""
    return SimpleNamespace(verdict="qualification", rule_key=rule_key)


def _raw(
    *,
    announced: str,
    method_code: str = "낙030022",
    method_name: str = "제한적최저가(낙찰하한율)-제한적최저가(낙찰하한율)",
    presmpt_prce: str = "400000000",
    notice_institution_name: str = "인천광역시 옹진군",
) -> dict:
    """운영 재분류 양성 73건과 같은 모양의 일반용역 raw_data 를 만듭니다."""
    return {
        "prearngPrceDcsnMthdNm": "복수예가",
        "sucsfbidMthdNm": method_name,
        "sucsfbidMthdCd": method_code,
        "srvceDivNm": "일반용역",
        "sucsfbidLwltRate": "87.745",
        "bidNtceDt": announced,
        "ntceInsttNm": notice_institution_name,
        "dminsttNm": notice_institution_name,
        "presmptPrce": presmpt_prce,
    }


# --------------------------------------------------------------------------- #
# (1) 2026-05-26 이전 공고는 인용 키의 현행판이 아니라 공고일 판의 같은 별표로 고정
# --------------------------------------------------------------------------- #


def test_pre_20260526_announcement_uses_announcement_date_vintage() -> None:
    from src.app.services.evaluation_rules import resolve_evaluation_rule_from_raw_data

    result = resolve_evaluation_rule_from_raw_data(
        "Servc",
        _raw(announced="2026-02-10 11:30:45"),
        method_reclass=_reclass(rule_key=POST_20260526_FACILITY),
    )

    assert result.is_blocked is False
    assert result.block_reason_code is None
    assert result.rule is not None
    assert result.rule.rule_id == PRE_20250901_FACILITY
    assert result.method_reclass_source == RECLASS_MARKER


def test_pre_20260526_reclass_matches_original_qualification_rule_id() -> None:
    """같은 공고일·같은 조건의 원래 낙030001 공고와 rule_id 가 같아야 합니다."""
    from src.app.services.evaluation_rules import resolve_evaluation_rule_from_raw_data

    original = resolve_evaluation_rule_from_raw_data(
        "Servc",
        _raw(
            announced="2026-02-10 11:30:45",
            method_code="낙030001",
            method_name="적격심사제-시설분야용역 적격심사 추정가격 5억원 미만",
        ),
    )
    requalified = resolve_evaluation_rule_from_raw_data(
        "Servc",
        _raw(announced="2026-02-10 11:30:45"),
        method_reclass=_reclass(rule_key=POST_20260526_FACILITY),
    )

    assert original.is_blocked is False
    assert original.rule is not None
    assert requalified.rule is not None
    assert original.rule.rule_id == PRE_20250901_FACILITY
    assert requalified.rule.rule_id == original.rule.rule_id


# --------------------------------------------------------------------------- #
# (2) 2026-05-26 이후 공고는 그 판의 같은 별표를 그대로 쓴다
# --------------------------------------------------------------------------- #


def test_post_20260526_announcement_keeps_post_20260526_annex() -> None:
    from src.app.services.evaluation_rules import resolve_evaluation_rule_from_raw_data

    result = resolve_evaluation_rule_from_raw_data(
        "Servc",
        _raw(announced="2026-06-10 09:00:00"),
        method_reclass=_reclass(rule_key=POST_20260526_FACILITY),
    )

    assert result.is_blocked is False
    assert result.rule is not None
    assert result.rule.rule_id == POST_20260526_FACILITY


# --------------------------------------------------------------------------- #
# (3) 2026-07-27 이후 공고는 2026-07-27판의 같은 별표를 쓴다
# --------------------------------------------------------------------------- #


def test_post_20260727_announcement_uses_post_20260727_annex() -> None:
    from src.app.services.evaluation_rules import resolve_evaluation_rule_from_raw_data

    announced = "2026-08-10 09:00:00"
    original = resolve_evaluation_rule_from_raw_data(
        "Servc",
        _raw(
            announced=announced,
            method_code="낙030001",
            method_name="적격심사제-여객 육상운송용역 적격심사 추정가격 5억원미만",
        ),
    )
    requalified = resolve_evaluation_rule_from_raw_data(
        "Servc",
        _raw(announced=announced),
        method_reclass=_reclass(rule_key=POST_20260526_PASSENGER),
    )

    assert original.is_blocked is False
    assert original.rule is not None
    assert original.rule.rule_id == POST_20260727_PASSENGER
    assert requalified.is_blocked is False
    assert requalified.rule is not None
    assert requalified.rule.rule_id == original.rule.rule_id


def test_post_20260727_shared_annex_object_keeps_same_rule_id() -> None:
    """두 판이 같은 규칙 객체를 공유하는 별표는 결과가 같아도 됩니다."""
    from src.app.services.evaluation_rules import resolve_evaluation_rule_from_raw_data

    result = resolve_evaluation_rule_from_raw_data(
        "Servc",
        _raw(announced="2026-08-10 09:00:00"),
        method_reclass=_reclass(rule_key=POST_20260526_FACILITY),
    )

    assert result.is_blocked is False
    assert result.rule is not None
    assert result.rule.rule_id == POST_20260526_FACILITY


# --------------------------------------------------------------------------- #
# (4) 공고일 판에 같은 별표 번호가 없으면 다른 번호로 근사하지 않고 차단한다
# --------------------------------------------------------------------------- #


def test_missing_annex_in_announcement_vintage_blocks_without_approximation() -> None:
    from src.app.services.evaluation_rules import resolve_evaluation_rule_from_raw_data

    result = resolve_evaluation_rule_from_raw_data(
        "Servc",
        _raw(announced="2026-02-10 11:30:45"),
        method_reclass=_reclass(rule_key=POST_20260526_ANNEX_19),
    )

    assert result.is_blocked is True
    assert result.block_reason_code == RULE_REGIME_MISMATCH
    # 근사한 다른 별표로 계산하지 않았는지 확인합니다(차단 메시지용으로 인용 규칙은 남습니다).
    assert result.rule is None or result.rule.rule_id == POST_20260526_ANNEX_19


# --------------------------------------------------------------------------- #
# (5) 시행일 경계마다 공고일이 속한 판의 같은 별표를 고른다
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("announced", "expected_rule_id"),
    [
        ("2025-08-31 23:59:59", PRE_20230501_PASSENGER),
        ("2025-09-01 00:00:00", PRE_20250901_PASSENGER),
        ("2026-05-25 23:59:59", PRE_20250901_PASSENGER),
        ("2026-05-26 00:00:00", POST_20260526_PASSENGER_ID),
        ("2026-07-26 23:59:59", POST_20260526_PASSENGER_ID),
        ("2026-07-27 00:00:00", POST_20260727_PASSENGER),
    ],
)
def test_boundary_announcement_pins_matching_vintage_annex(
    announced: str, expected_rule_id: str
) -> None:
    from src.app.services.evaluation_rules import resolve_evaluation_rule_from_raw_data

    result = resolve_evaluation_rule_from_raw_data(
        "Servc",
        _raw(announced=announced),
        method_reclass=_reclass(rule_key=POST_20260526_PASSENGER),
    )

    assert result.is_blocked is False
    assert result.rule is not None
    assert result.rule.rule_id == expected_rule_id


# --------------------------------------------------------------------------- #
# (6) 재분류가 아닌 공고는 바뀌지 않는다
# --------------------------------------------------------------------------- #


def test_non_reclass_announcement_is_unchanged() -> None:
    from src.app.services.evaluation_rules import resolve_evaluation_rule_from_raw_data

    plain = resolve_evaluation_rule_from_raw_data("Servc", _raw(announced="2026-02-10 11:30:45"))
    not_qualification = resolve_evaluation_rule_from_raw_data(
        "Servc",
        _raw(announced="2026-02-10 11:30:45"),
        method_reclass=SimpleNamespace(
            verdict="not_qualification", rule_key=POST_20260526_FACILITY
        ),
    )

    assert plain.block_reason_code == NOT_QUALIFICATION
    assert not_qualification.block_reason_code == NOT_QUALIFICATION
    assert not_qualification.method_reclass_source is None
