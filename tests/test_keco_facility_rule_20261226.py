"""한국환경공단 일반용역 적격심사 세부기준 [별표 2] 시설분야용역 등록 시험.

지목 문장은 docs/analysis/keco_standard_20261226.md 8장의 실제 공고 인용입니다.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from src.app.core.config import settings
from src.app.services.evaluation_rules import (
    quant_band_scored_limit_total,
    quant_score_table_for_rule,
    resolve_evaluation_rule_from_raw_data,
    resolve_score_params,
    rule_for_key,
)
from src.app.services.method_reclass_rules import TextSegment, judge_notice_texts

RULE_ID = "SERVC_INST_KECO_20230501_ATTACH_02"
NOTICE_FILE = "[공고문] 시설분야 용역.hwp"
HEADER = "한국환경공단 입찰공고번호 : N1-20251659-01"
FULL = (
    "나. 적격심사대상 용역입니다. ｢한국환경공단 일반용역 적격심사 세부기준｣ 제5조 제1항 제2호에 따른 "
    "“[별표2] (시설분야용역 적격심사: 추정가격 5억원 미만)”을 적용하며 낙찰하한율은 87.995%입니다."
)
SELF = (
    "나. 적격심사대상 용역입니다 [우리공단 일반용역적격심사세부기준 별표2 "
    "시설분야용역(추정가격 5억원 미만) 적용] 낙찰하한율 87.995%"
)
SELF_SPACED = (
    "나. 적격심사대상 용역입니다.[우리 공단 일반용역 적격심사 세부기준 [별표2] "
    "시설분야용역 적격심사 적용] 낙찰하한율 87.995%"
)
PPS = (
    "나. 적격심사대상 용역입니다. 조달청 일반용역 적격심사 세부기준 제5조 제1항 제2호 [별표2] "
    "(시설분야용역 적격심사: 추정가격 5억원 미만)을 적용하며 낙찰하한율은 87.995%입니다."
)


def _key(*texts: str, notice_date: date = date(2025, 6, 1)) -> str | None:
    segments = [TextSegment(NOTICE_FILE, f"para{i}", text) for i, text in enumerate(texts, 1)]
    return judge_notice_texts(segments, notice_date=notice_date).rule_key


@pytest.mark.parametrize("clause", [FULL, SELF, SELF_SPACED])
def test_keco_citation_assigns_rule(clause: str) -> None:
    assert _key(HEADER, clause) == RULE_ID


def test_other_targets_are_not_assigned() -> None:
    assert _key(HEADER, FULL) == RULE_ID
    assert _key(HEADER, PPS) != RULE_ID
    assert _key(HEADER, PPS, "동가 처리는 우리공단 일반용역적격심사세부기준 별표2") != RULE_ID
    for other in ("부산환경공단", "해양환경공단", "국립공원공단"):
        assert _key(f"{other} 입찰공고번호 : 1", SELF) != RULE_ID
        assert _key(f"{other} 입찰공고번호 : 1", FULL.replace("한국환경공단", other)) != RULE_ID
    # 발주기관 표기가 없는 "우리 공단" 은 읽지 않습니다.
    assert _key(SELF) != RULE_ID
    assert _key(HEADER, FULL.replace("[별표2]", "[별표4]")) != RULE_ID


def test_effective_period() -> None:
    assert _key(HEADER, FULL, notice_date=date(2026, 12, 31)) == RULE_ID
    assert _key(HEADER, FULL, notice_date=date(2027, 1, 1)) != RULE_ID
    assert _key(HEADER, FULL, notice_date=date(2023, 4, 30)) != RULE_ID


def _resolve(rule_key: str | None, price: str, announced: str = "2026-01-30"):
    return resolve_evaluation_rule_from_raw_data(
        category="Servc",
        raw_data={
            "bidNtceNo": "R26BK01303323",
            "bidNtceDt": announced,
            "bidNtceNm": "청소용역",
            "prearngPrceDcsnMthdNm": "복수예가",
            "sucsfbidMthdNm": "적격심사제-시설분야용역 적격심사 추정가격 5억원 미만",
            "sucsfbidMthdCd": "낙030001",
            "sucsfbidLwltRate": "87.995",
            "srvceDivNm": "일반용역",
            "presmptPrce": price,
            "dminsttNm": "한국환경공단",
        },
        method_reclass="qualification" if rule_key else None,
        method_reclass_rule_key=rule_key,
    )


@pytest.mark.parametrize(
    ("price", "max_score", "flat_score"),
    [("300000000", "70", "55"), ("500000000", "60", "45")],
)
def test_cited_rule_is_used_for_calculation(
    monkeypatch: pytest.MonkeyPatch, price: str, max_score: str, flat_score: str
) -> None:
    monkeypatch.setattr(settings, "MANUAL_EVAL_RECLASS_PIN_ENABLED", True, raising=False)
    result = _resolve(RULE_ID, price)
    assert result.rule is not None
    assert result.rule.rule_id == RULE_ID
    assert result.effective_lwlt_rate == Decimal("87.995")
    params = resolve_score_params(result.rule, price, "2026-01-30", "적격심사제")
    assert params.max_price_score == Decimal(max_score)
    band = result.rule.price_bands[params.price_band_index]
    assert (band.multiplier, band.base_rate) == (Decimal("5"), Decimal("0.91"))
    assert (band.flat_ratio, band.flat_score) == (Decimal("0.94"), Decimal(flat_score))
    assert {item.pass_threshold for item in result.rule.threshold_bands} == {Decimal("85")}

    # 지목 키가 없으면 수요기관 이름만으로는 공단 규칙을 고르지 않습니다.
    name_only = _resolve(None, price)
    assert name_only.rule is not None
    assert name_only.rule.rule_id.startswith("SERVC_QUAL_")


def test_quant_table_bands() -> None:
    rule = rule_for_key(RULE_ID)
    assert rule is not None
    table = quant_score_table_for_rule(rule)
    assert table is not None
    assert "2026-01-01" in table.source
    limits = {
        band.band_key: {item.item_key: item.limit for item in band.items} for band in table.bands
    }
    assert limits["under_500m"]["management"] == Decimal("20")
    assert "performance" not in limits["under_500m"]
    assert limits["over_500m"]["performance"] == Decimal("20")
    assert limits["over_500m"]["management"] == Decimal("10")
    for band in table.bands:
        assert quant_band_scored_limit_total(band) == band.total_limit == Decimal("100")
