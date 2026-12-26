"""
광주 지역제한 금액이 갈리는 두 규칙(시 본청·사업소용, 자치구용)을 수요기관으로 고릅니다.

어느 쪽인지 알 수 없는 기관은 고르지 않고 수동 평가로 남깁니다. 새 동작은 공개 진입점으로만
시험합니다.
"""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace

import pytest

METRO_KEY = "SERVC_LOCAL_GWANGJU_20221115_ATTACH_1_3_METRO_350"
DISTRICT_KEY = "SERVC_LOCAL_GWANGJU_20221115_ATTACH_1_3"
WASTE_METHOD = "적격심사제-관리규정외 수기심사(총점입력)"


def _resolve(monkeypatch, institution: str, price: str, lwlt: str):
    from src.app.core.config import settings
    from src.app.services.evaluation_rules import resolve_evaluation_rule_from_raw_data

    monkeypatch.setattr(settings, "MANUAL_EVAL_RECLASS_PIN_ENABLED", True)
    raw = {
        "prearngPrceDcsnMthdNm": "복수예가",
        "sucsfbidMthdNm": WASTE_METHOD,
        "sucsfbidMthdCd": "낙030001",
        "srvceDivNm": "일반용역",
        "sucsfbidLwltRate": lwlt,
        "bidNtceDt": "2026-01-13 10:00:00",
        "ntceInsttNm": institution,
        "dminsttNm": institution,
        "presmptPrce": price,
    }
    return resolve_evaluation_rule_from_raw_data(
        "Servc", raw, method_reclass=SimpleNamespace(verdict="qualification", rule_key=METRO_KEY)
    )


@pytest.mark.parametrize(
    ("institution", "price", "lwlt", "expected"),
    [
        ("광주광역시 서구시설관리공단", "849420000", "82.995", DISTRICT_KEY),
        ("광주광역시 서구시설관리공단", "438600000", "87.745", DISTRICT_KEY),
        ("전남광주통합특별시 광산구", "438600000", "87.745", DISTRICT_KEY),
        ("전남광주통합특별시 광주청사", "272727273", "87.745", METRO_KEY),
        ("전남광주통합특별시 상수도사업본부 용연정수사업소", "272727273", "87.745", METRO_KEY),
        ("광주광역시", "438600000", "82.995", METRO_KEY),
    ],
)
def test_demand_institution_picks_band_rule(monkeypatch, institution, price, lwlt, expected):
    result = _resolve(monkeypatch, institution, price, lwlt)

    assert not result.is_blocked, result.block_reason_message
    assert result.rule.rule_id == expected


@pytest.mark.parametrize(
    "institution",
    [
        "광주광역시 도시공사",
        "광주광역시 관광공사",
        "광주광역시사회서비스원 빛고을노인건강타운",
        "광주광역시체육회",
        "광주광역시교육청 광주광역시서부교육지원청",
        "전남광주통합특별시 무안청사",
        "전남광주통합특별시 목포시 맑은물사업단",
        "부산광역시 서구",
        "한국환경공단",
    ],
)
def test_unknown_institution_stays_manual(monkeypatch, institution):
    result = _resolve(monkeypatch, institution, "272727273", "87.745")

    assert result.is_blocked


def test_picked_band_with_other_lower_rate_stays_manual(monkeypatch):
    result = _resolve(monkeypatch, "전남광주통합특별시 광주청사", "438600000", "87.745")

    assert result.is_blocked


def test_unit_price_with_two_bands_of_same_rate_stays_manual(monkeypatch):
    result = _resolve(
        monkeypatch, "전남광주통합특별시 상수도사업본부 용연정수사업소", "95754", "87.745"
    )

    assert result.is_blocked
    assert "1단위 단가" in result.block_reason_message


def test_unit_price_with_single_band_rate_is_calculated(monkeypatch):
    result = _resolve(monkeypatch, "전남광주통합특별시 북구", "220000", "82.995")

    assert result.rule.rule_id == DISTRICT_KEY
    assert result.unit_price_band_amount == 500000000


@pytest.mark.parametrize(
    ("institution", "expected"),
    [
        ("광주광역시 서구시설관리공단", DISTRICT_KEY),
        ("전남광주통합특별시 광주청사", METRO_KEY),
        ("광주광역시 도시공사", None),
    ],
)
def test_shadow_key_resolves_by_demand_institution(institution, expected):
    from src.app.services.judge.key_shadow import NoticeContext, resolve_shadow_rule

    notice = NoticeContext(
        bid_ntce_no="R26BK00000000",
        bid_ntce_ord="000",
        institution=institution,
        announced=date(2026, 1, 13),
        estimated_price=438600000,
    )

    rule = resolve_shadow_rule(METRO_KEY, notice)

    assert (rule.rule_id if rule else None) == expected
