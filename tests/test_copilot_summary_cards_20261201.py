"""AI 입찰 코파일럿 1단계 3줄 요약·목록 칩·카드 조립 단위 시험.

설계서 5.4(3줄 요약), 5.5(목록 칩), 4.2(카드 공통 스키마), 5.7(추천 질문)을
고정합니다. 새 모듈은 시험 함수 안에서 import 해서, 기준 코드에서는 수집 오류가
아니라 단언 실패로 드러나게 합니다. 운영 DB·Redis·Docker 를 쓰지 않습니다.
"""

from __future__ import annotations

import importlib
import importlib.util
import json
import re
from datetime import datetime
from decimal import Decimal
from typing import Any

from src.app.services.copilot.qualification import (
    LicenseRow,
    RegionRow,
    judge_qualification,
)

USER_LICENSE = ["1164"]
USER_REGION = "seoul"

REGISTERED_EVIDENCE_SOURCES = {
    "g2b_license_limit",
    "g2b_region",
    "sajeong_stats",
    "win_interval",
    "openg",
    "bid_results",
    "user_preference",
}


def _module(name: str) -> Any:
    path = f"src.app.services.copilot.{name}"
    spec = importlib.util.find_spec(path)
    assert spec is not None, f"copilot.{name} 모듈이 없습니다."
    return importlib.import_module(path)


def _license_row(grp_no: str, sno: str, name: str | None) -> LicenseRow:
    return LicenseRow(lmt_grp_no=grp_no, lmt_sno=sno, lcns_lmt_nm=name)


def _region_row(sno: str, name: str | None) -> RegionRow:
    return RegionRow(lmt_sno=sno, prtcpt_psbl_rgn_nm=name)


def _judge(
    license_rows: list[LicenseRow],
    region_rows: list[RegionRow],
    *,
    user_license_codes: list[str] | None = USER_LICENSE,
    user_region_code: str | None = USER_REGION,
):
    return judge_qualification(
        license_rows,
        region_rows,
        user_license_codes=user_license_codes,
        user_region_code=user_region_code,
    )


def _headline(
    *,
    window_days: int = 1095,
    sample_count: int = 12,
    scope_label: str = "발주처",
    representative: Decimal | None = Decimal("90.12"),
):
    s = _module("summary")
    return s.MarketHeadline(
        window_days=window_days,
        sample_count=sample_count,
        scope_label=scope_label,
        representative=representative,
    )


# --------------------------------------------------------------------------- #
# 3줄 요약
# --------------------------------------------------------------------------- #


def test_summary_lines_follow_design_templates() -> None:
    s = _module("summary")
    judgment = _judge(
        [_license_row("1", "1", "경비업/1164")],
        [_region_row("1", "서울특별시")],
    )

    lines = s.build_summary_lines(
        license_rows=[_license_row("1", "1", "경비업/1164")],
        region_rows=[_region_row("1", "서울특별시")],
        judgment=judgment,
        attachment_count=3,
        market=_headline(),
    )

    assert [line["key"] for line in lines] == ["qualification", "risk", "market"]
    assert [line["label"] for line in lines] == ["참가자격", "리스크", "시장"]
    assert lines[0]["text"] == ("경비업 필요, 서울특별시 지역 제한. 관심 업종 기준 면허·지역 충족")
    assert lines[1]["text"] == "원문 리스크 분석 준비 중 · 첨부 3건"
    assert lines[2]["text"] == (
        "최근 3년 유사 공고 낙찰 구간(기초금액 대비) 90.12% (표본 12건, 발주처)"
    )


def test_summary_lines_without_restrictions() -> None:
    s = _module("summary")
    judgment = _judge([], [])

    lines = s.build_summary_lines(
        license_rows=[],
        region_rows=[],
        judgment=judgment,
        attachment_count=0,
        market=None,
    )

    assert lines[0]["text"] == "면허 제한 없음, 지역 제한 없음. 관심 업종 기준 면허·지역 충족"
    assert lines[2]["text"] == "시장 통계 표본 부족"


def test_market_line_window_and_empty_value() -> None:
    s = _module("summary")

    assert s.format_window(365) == "1년"
    assert s.format_window(730) == "2년"
    assert s.format_window(1095) == "3년"
    assert s.format_window(45) == "45일"

    assert (
        s.build_market_line(_headline(window_days=365, scope_label="업종"))
        == "최근 1년 유사 공고 낙찰 구간(기초금액 대비) 90.12% (표본 12건, 업종)"
    )
    assert s.build_market_line(_headline(representative=None)) == "시장 통계 표본 부족"
    assert s.build_market_line(None) == "시장 통계 표본 부족"


def test_summary_never_says_probability() -> None:
    s = _module("summary")
    judgment = _judge([_license_row("1", "1", "경비업/1164")], [])

    lines = s.build_summary_lines(
        license_rows=[_license_row("1", "1", "경비업/1164")],
        region_rows=[],
        judgment=judgment,
        attachment_count=1,
        market=_headline(),
    )

    assert re.search("확률", json.dumps(lines, ensure_ascii=False)) is None


# --------------------------------------------------------------------------- #
# 목록 칩
# --------------------------------------------------------------------------- #


def test_chips_for_go_scope_include_market_hint() -> None:
    s = _module("summary")
    judgment = _judge([_license_row("1", "1", "경비업/1164")], [_region_row("1", "서울특별시")])

    chips = s.build_chips(judgment, market=_headline())

    assert [chip["key"] for chip in chips] == ["ai_summary", "qualification_ok"]
    assert chips[0] == {
        "key": "ai_summary",
        "label": "AI 요약",
        "tone": "blue",
        "hint": "낙찰 구간(기초금액 대비) 90.12%",
    }
    assert chips[1]["label"] == "자격충족"
    assert chips[1]["tone"] == "green"


def test_chips_for_check_and_mismatch_conditions() -> None:
    s = _module("summary")

    unchecked_rows = _judge(
        [_license_row("1", "1", "경비업/1164")],
        [_region_row("1", "서울특별시")],
        user_license_codes=None,
        user_region_code=None,
    )
    check_chips = s.build_chips(unchecked_rows, market=None)
    assert [chip["key"] for chip in check_chips] == ["ai_summary", "qualification_check"]
    assert check_chips[1]["tone"] == "orange"
    assert "hint" not in check_chips[0]

    license_miss = _judge(
        [_license_row("1", "1", "경비업/1164")],
        [],
        user_license_codes=["9999"],
    )
    license_chips = s.build_chips(license_miss, market=None)
    assert [chip["key"] for chip in license_chips] == ["ai_summary", "license_mismatch"]
    assert license_chips[1]["label"] == "면허불일치"
    assert license_chips[1]["tone"] == "red"

    region_miss = _judge(
        [_license_row("1", "1", "경비업/1164")],
        [_region_row("1", "서울특별시")],
        user_region_code="busan",
    )
    region_chips = s.build_chips(region_miss, market=None)
    assert [chip["key"] for chip in region_chips] == ["ai_summary", "region_limit"]
    assert region_chips[1]["label"] == "지역제한"
    assert region_chips[1]["tone"] == "orange"


def test_chips_do_not_use_risk_wording() -> None:
    s = _module("summary")
    judgment = _judge([_license_row("1", "1", "경비업/1164")], [])

    chips = s.build_chips(judgment, market=_headline())

    assert "리스크" not in json.dumps(chips, ensure_ascii=False)


# --------------------------------------------------------------------------- #
# 카드 조립
# --------------------------------------------------------------------------- #


def _assemble(market: Any = None, *, attachment_count: int = 2) -> list[dict[str, Any]]:
    c = _module("cards")
    judgment = _judge([_license_row("1", "1", "경비업/1164")], [_region_row("1", "서울특별시")])
    return c.assemble_cards(
        notice={"bid_ntce_no": "R26BK00000001", "bid_ntce_ord": "000"},
        judgment=judgment,
        market=market,
        attachment_count=attachment_count,
        computed_at="2026-12-01T10:00:00+09:00",
    )


def test_cards_follow_common_schema() -> None:
    cards = _assemble()

    assert [card["card"] for card in cards] == ["qualification", "risk", "market"]
    assert [item["key"] for item in cards[0]["items"]] == [
        "license",
        "region",
        "performance",
        "sanction",
    ]
    for card in cards:
        assert card["version"] == 1
        assert card["notice"] == {
            "bid_ntce_no": "R26BK00000001",
            "bid_ntce_ord": "000",
        }
        assert set(card["verdict"]) == {"code", "label", "level"}
        assert card["basis"]["computed_at"] == "2026-12-01T10:00:00+09:00"
        assert card["tier"] == "free"
        assert isinstance(card["notices"], list)
        for item in card["items"]:
            assert item["key"]
            assert item["text"]
            for evidence in item["evidence"]:
                assert evidence["source"] in REGISTERED_EVIDENCE_SOURCES


def test_risk_card_is_pending_until_stage3() -> None:
    cards = _assemble()
    risk = cards[1]

    assert risk["status"] == "pending"
    assert risk["verdict"] == {"code": "PENDING", "label": "준비 중", "level": "unknown"}
    assert risk["items"] == [
        {"key": "risk_scan", "status": "pending", "text": "준비 중", "evidence": []}
    ]
    assert "첨부 2건" in risk["notices"][0]


def test_market_card_without_stats_is_unknown() -> None:
    cards = _assemble(market=None)
    market = cards[2]

    assert market["verdict"]["code"] == "NO_DATA"
    assert market["details"] is None
    assert market["items"][0]["status"] == "unknown"
    assert market["items"][0]["evidence"] == []


def test_market_card_from_market_facts_keeps_registered_sources(isolated_db) -> None:
    m = _module("market")

    facts = m.market_facts(
        isolated_db,
        institution_name="서울특별시교육청",
        category="Servc",
        lwlt_rate=Decimal("87.745"),
        now=datetime(2026, 12, 1, 10, 0, 0),
    )

    cards = _assemble(market=facts)
    market = cards[2]

    assert market["card"] == "market"
    assert market["verdict"]["code"] == "NO_DATA"
    assert {item["key"] for item in market["items"]} == {
        "win_interval",
        "sajeong",
        "competition",
        "recent_winners",
    }
    for item in market["items"]:
        for evidence in item["evidence"]:
            assert evidence["source"] in REGISTERED_EVIDENCE_SOURCES
    assert market["details"]["institution_name"] == "서울특별시교육청"
    assert market["details"]["quantile_reconstructed"] is True


def test_cards_response_questions_and_evidence_count() -> None:
    c = _module("cards")
    judgment = _judge([_license_row("1", "1", "경비업/1164")], [_region_row("1", "서울특별시")])

    response = c.build_cards_response(
        notice={"bid_ntce_no": "R26BK00000001", "bid_ntce_ord": "000"},
        bid_ntce_nm="경비 용역",
        judgment=judgment,
        market=None,
        attachment_count=1,
        computed_at="2026-12-01T10:00:00+09:00",
    )

    questions = response["questions"]
    assert [question["key"] for question in questions] == [
        "qualification",
        "evaluation",
        "competitor",
        "toxicity",
    ]
    assert [question["enabled"] for question in questions] == [True, True, True, False]

    evidence_count = sum(
        len(item["evidence"]) for card in response["cards"] for item in card["items"]
    )
    assert response["verdict_summary"]["evidence_count"] == evidence_count
    assert response["verdict_summary"]["text"] == f"나라장터 근거 {evidence_count}건"
    assert response["verdict_summary"]["code"] == "GO_SCOPE"
    assert response["disclaimer"].startswith("이 정보는 나라장터 공개 데이터")
    assert response["tier"] == "free"
