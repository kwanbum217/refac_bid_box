"""
tests/test_pps_annex_pin_20261226.py

낙찰방법명이 다른 조달청 별표로 잘못 등록된 공고에서 공고문이 지목한 별표, 통과점수,
하한율이 판정 기록과 모두 맞을 때만 판정 별표로 계산하는지 검증합니다.
재현 공고: R26BK01915933_000.
"""

from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace

import pytest

ATTACH_01 = "SERVC_QUAL_POST_20260526_ATTACH_01"
ATTACH_03_KEY = "SERVC_QUAL_POST_20260526_ATTACH_03"
ATTACH_04 = "SERVC_QUAL_POST_20260727_ATTACH_04"
BUSAN_RULE = "SERVC_LOCAL_BUSAN_20250626_SIMPLE_LABOR"
SOFTWARE_METHOD = (
    "적격심사제-소프트웨어용역(중소기업자간 경쟁제품 대상) 적격심사 추정가격 5억원 미만"
)
FACILITY_METHOD = "적격심사제-시설분야용역 적격심사 추정가격 5억원 미만"
ANNEX_WARNING = "공고문 기준으로 계산했습니다"


def _resolve(monkeypatch, *, rule_key=ATTACH_01, issuer="조달청", pass_score="85.00", **raw):  # noqa: S107
    from src.app.core.config import settings
    from src.app.services.evaluation_rules import resolve_evaluation_rule_from_raw_data

    monkeypatch.setattr(settings, "MANUAL_EVAL_RECLASS_PIN_ENABLED", True)
    notice = {
        "srvceDivNm": "일반용역",
        "sucsfbidMthdNm": SOFTWARE_METHOD,
        "sucsfbidMthdCd": "낙030001",
        "sucsfbidLwltRate": "89.995",
        "presmptPrce": "44563636",
        "bidNtceDt": "2026-12-20 10:00:00",
        "prearngPrceDcsnMthdNm": "복수예가",
        "sucsfbidMthdAppStd": "조달청 일반용역 적격심사 세부기준",
        **raw,
    }
    reclass = SimpleNamespace(
        verdict="qualification",
        rule_key=rule_key,
        quote=None,
        pass_score=None if pass_score is None else Decimal(pass_score),
        standard_issuer=issuer,
    )
    return resolve_evaluation_rule_from_raw_data("Servc", notice, method_reclass=reclass)


def test_stated_pps_annex_replaces_misregistered_annex(monkeypatch) -> None:
    result = _resolve(monkeypatch)

    assert result.rule is not None
    assert result.rule.rule_id == ATTACH_01
    assert result.rule.pass_threshold == Decimal("85")
    assert result.effective_lwlt_rate == Decimal("89.995")
    assert sum(ANNEX_WARNING in warning for warning in result.warnings) == 1


def test_edition_follows_announcement_date_not_key(monkeypatch) -> None:
    old_edition = "_".join(("SERVC_QUAL_PRE_20250901", "ATTACH", "01"))
    result = _resolve(monkeypatch, rule_key=old_edition)

    assert result.rule is not None
    assert result.rule.rule_id == ATTACH_01


@pytest.mark.parametrize(
    "overrides",
    [
        {"pass_score": None},
        {"pass_score": "88"},
        {"pass_score": "95"},
        {"issuer": None},
        {"issuer": "부산광역시"},
        {"sucsfbidLwltRate": "87.995"},
        {"sucsfbidLwltRate": ""},
        {"rule_key": None},
        {"rule_key": BUSAN_RULE},
    ],
)
def test_incomplete_evidence_keeps_current_annex(monkeypatch, overrides) -> None:
    result = _resolve(monkeypatch, **overrides)

    assert result.rule is not None
    assert result.rule.rule_id == ATTACH_04
    assert not any(ANNEX_WARNING in warning for warning in result.warnings)


@pytest.mark.parametrize(
    "rule_key",
    [
        # 판정 별표의 통과점수(88)가 공고문(85)과 다른 R26BK01901944 형태입니다.
        ATTACH_04,
        # 공고문과 낙찰방법명이 시설분야이고 판정 키만 다른 R26BK01340869 형태입니다.
        ATTACH_03_KEY,
    ],
)
def test_key_annex_disagreeing_with_pass_score_is_ignored(monkeypatch, rule_key) -> None:
    result = _resolve(monkeypatch, rule_key=rule_key, sucsfbidMthdNm=FACILITY_METHOD)

    assert result.rule is not None
    assert result.rule.rule_id == ATTACH_01
    assert not any(ANNEX_WARNING in warning for warning in result.warnings)


def test_price_band_conflict_keeps_current_annex(monkeypatch) -> None:
    # 별표 7 은 고시금액 이상 띠라 추정가격 44,563,636원과 어긋납니다.
    result = _resolve(
        monkeypatch,
        rule_key="SERVC_QUAL_POST_20260526_ATTACH_07@under",
        sucsfbidLwltRate="82.495",
    )

    assert result.rule is not None
    assert result.rule.rule_id == ATTACH_04
