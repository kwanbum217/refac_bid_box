"""
tests/test_stated_basis_pin_20261225.py

낙찰방법명이 조달청 이름이어도 공고문이 시·도·기관 기준을 지목했거나 판정 키 규칙과
공고 하한율이 맞으면 그 규칙으로 계산하는지, 판정기가 지목 기관을 적고 어긋난 시·도 키를
바로잡는지 검증합니다(2026-12-25 원문 조사 39건).
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest

BUSAN_RULE = "SERVC_LOCAL_BUSAN_20250626_SIMPLE_LABOR"
GB_RULE = "SERVC_LOCAL_GB_20241212_ATTACH_02"
GG_TECH_RULE = "SERVC_LOCAL_GG_20250808_ATTACH_1_6"
KAC_RULE = "_".join(("SERVC_INST_KAC", "20260302", "FACILITY"))
PPS_METHOD = "적격심사제-시설분야용역 적격심사 추정가격 5억원 미만"


def _set_pin(monkeypatch, enabled: bool = True) -> None:
    from src.app.core.config import settings

    monkeypatch.setattr(settings, "MANUAL_EVAL_RECLASS_PIN_ENABLED", enabled)


def _raw(lwlt: str, **overrides: str) -> dict[str, str]:
    raw = {
        "srvceDivNm": "일반용역",
        "sucsfbidMthdNm": PPS_METHOD,
        "sucsfbidMthdCd": "낙030001",
        "sucsfbidLwltRate": lwlt,
        "presmptPrce": "71061636",
        "bidNtceDt": "2026-06-24 07:53:21",
        "prearngPrceDcsnMthdNm": "복수예가",
        "sucsfbidMthdAppStd": "조달청 일반용역 적격심사 세부기준",
    }
    raw.update(overrides)
    return raw


def _resolve(raw, rule_key, issuer=None, pass_score=None):
    from src.app.services.evaluation_rules import resolve_evaluation_rule_from_raw_data

    reclass = SimpleNamespace(
        verdict="qualification",
        rule_key=rule_key,
        quote=None,
        pass_score=pass_score,
        standard_issuer=issuer,
    )
    return resolve_evaluation_rule_from_raw_data("Servc", raw, method_reclass=reclass)


def test_stated_local_basis_wins_over_different_announced_rate(monkeypatch) -> None:
    _set_pin(monkeypatch)
    result = _resolve(_raw("89.995"), BUSAN_RULE, issuer="부산광역시")

    assert result.rule is not None
    assert result.rule.rule_id == BUSAN_RULE
    assert result.effective_lwlt_rate == Decimal("89.995")
    assert any("89.995" in warning and "일치하지 않아" in warning for warning in result.warnings)


def test_matching_rate_pins_key_rule(monkeypatch) -> None:
    _set_pin(monkeypatch)
    result = _resolve(_raw("87.745"), BUSAN_RULE)

    assert result.rule is not None
    assert result.rule.rule_id == BUSAN_RULE


@pytest.mark.parametrize("issuer", [None, "조달청", "경상북도"])
def test_unstated_basis_with_different_rate_is_unchanged(monkeypatch, issuer) -> None:
    _set_pin(monkeypatch)
    result = _resolve(_raw("89.995"), BUSAN_RULE, issuer=issuer)

    assert result.rule is not None
    assert result.rule.rule_id.startswith("SERVC_QUAL_")


def test_flag_off_is_unchanged(monkeypatch) -> None:
    _set_pin(monkeypatch, False)
    result = _resolve(_raw("87.745"), BUSAN_RULE, issuer="부산광역시")

    assert result.rule is not None
    assert result.rule.rule_id.startswith("SERVC_QUAL_")


def test_printed_pass_score_conflict_keeps_current_rule_with_warning(monkeypatch) -> None:
    _set_pin(monkeypatch)
    raw = _raw("87.745", bidNtceDt="2026-01-02 13:29:03", presmptPrce="40909091")
    result = _resolve(raw, GB_RULE, issuer="경상북도", pass_score=Decimal("85"))

    assert result.rule is not None
    assert result.rule.rule_id.startswith("SERVC_QUAL_")
    assert any("통과점수(85점)" in warning for warning in result.warnings)


def test_general_local_key_replaces_technical_rule(monkeypatch) -> None:
    _set_pin(monkeypatch)
    raw = _raw(
        "87.745",
        srvceDivNm="기술용역",
        sucsfbidMthdNm="적격심사제-추정가격이 1억원 미만인 P.Q비대상 기술용역의 평가기준",
        sucsfbidMthdAppStd="지방자치단체 입찰시 낙찰자 결정기준",
        presmptPrce="72120000",
    )
    result = _resolve(raw, GG_TECH_RULE, issuer="경기도")

    assert result.rule is not None
    assert result.rule.rule_id == GG_TECH_RULE


def test_institution_key_is_used_for_stated_basis(monkeypatch) -> None:
    _set_pin(monkeypatch)
    raw = _raw("87.995", bidNtceDt="2026-03-10 11:11:17", presmptPrce="44139000")
    result = _resolve(raw, KAC_RULE)

    assert result.rule is not None
    assert result.rule.rule_id == KAC_RULE


def _judge(paragraphs: list[str], notice_date: date = date(2026, 2, 2)):
    from src.app.services.method_reclass_rules import TextSegment, judge_notice_texts

    segments = [
        TextSegment(file_name="공고문.hwp", location=f"문단 {index}", text=text)
        for index, text in enumerate(paragraphs)
    ]
    return judge_notice_texts(segments, notice_date=notice_date)


def test_judge_records_stated_region() -> None:
    verdict = _judge(
        [
            "낙찰자 결정은 부산광역시 일반용역 적격심사 세부기준 <별표 1> 추정가격 2억원 미만 "
            "단순노무 용역에 의거 적격심사를 하여 종합평점 95점 이상인 자를 낙찰자로 결정합니다."
        ]
    )

    assert verdict.standard_issuer == "부산광역시"


def test_judge_prefers_pps_clause_over_tie_break_region() -> None:
    from src.app.services.method_reclass_rules import TextSegment, judge_notice_texts

    # 원문 줄바꿈 그대로입니다. 줄바꿈 위치가 바뀌면 시·도 키가 재현되지 않습니다.
    page = (
        "7. 낙찰자 결정방법\n"
        "가. 낙찰자 결정방법 : 예정가격이하로서 낙찰하한율(87.995%)이상 투찰자 중 최저가 "
        "입찰자 순으로 조\n"
        "달청 일반용역 적격심사 세부기준(조달청 공고 제2016-51호, 2016.4.26.) [별표 2] "
        "추정가격 5억원\n"
        "미만의 시설분야용역 심사기준 에 의거 적격심사를 하여 종합평점 85점 이상인 자를 "
        "낙찰자로 결정\n"
        "합니다.\n"
        "나. 낙찰이 될 수 있는 동일가격 입찰자가 2인 이상인 때에는 지방자치단체를 당사자로 "
        "하는 계약에 관\n"
        "한 법률 시행령 제48조 및 서울특별시 일반용역 적격심사 세부기준에 따라 적격심사결과 "
        "최고 점수\n"
        "인자를 낙찰자로 결정하며, 적격심사 결과도 같은 경우에는 전자조달시스템을 통한 자동 "
        "추첨 방식\n"
        "으로 낙찰자를 결정합니다.\n"
        "에 반드시 적격심사 자료를 제출하여야 합니다. 적격심사는 1순위부터 실시하여 심사결과 "
        "낙찰되"
    )
    segments = [
        TextSegment(file_name="과업지시서(청소용역).pdf", location="쪽 5", text="- 5 -"),
        TextSegment(file_name="산출내역서(공내역서).xlsx", location="쪽 3", text=page),
    ]

    verdict = judge_notice_texts(segments, notice_date=date(2026, 2, 2))

    assert verdict.standard_issuer == "조달청"
    assert str(verdict.rule_key).endswith("HIST_2016_51_ATTACH_02")


def test_judge_drops_region_key_when_clause_names_unregistered_institution() -> None:
    verdict = _judge(
        [
            "다. 적격심사 대상입니다.",
            "다. 입찰공고일 전일부터 입찰일(낙찰자는 계약체결일, 적격심사 대상자는 "
            "적격심사서류 제출일)까지 법인등기부상 본점 소재지를 계속 “대구광역시”에 소재한 자",
            "1-1. 용역명: 2026년 대구경북환경본부 성서청사 청소 용역",
            "입찰자는 「한국환경공단 일반용역 적격심사 세부기준」 관련 특수조건을 알고 "
            "입찰에 참가하여야 합니다.",
        ],
        date(2026, 1, 23),
    )

    assert verdict.verdict == "qualification"
    assert verdict.standard_issuer == "한국환경공단"
    assert verdict.rule_key is None


def test_judge_does_not_record_region_from_wage_clause() -> None:
    verdict = _judge(
        [
            "적격심사를 거쳐 종합평점 85점 이상인 자를 낙찰자로 결정합니다.",
            "인건비는 부산광역시 일반용역 적격심사 세부기준에 따라 노임 이상을 지급하겠습니다.",
        ]
    )

    assert verdict.standard_issuer != "부산광역시"
