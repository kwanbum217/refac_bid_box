"""인천 일반용역 별표 1 세부유형 표기와 판본 키 회귀 시험 (2026-12-08).

인천 일반용역 세부기준 [별표 1] 을 인용하면서 '(단순노무용역 적용)' 처럼 단순노무
세부유형을 밝힌 수기심사 공고가 일반용역 키로 고정돼 하한율 가드에 막히던 문제를
고정합니다. 단순노무 적용 표지가 별표 인용과 다른 문장·문단에 떨어져도 같은
공고문 안에서 확인되면 단순노무 키를 내고, 인용 예규 판(제484호/제488호)에 맞는
판본 키를 고릅니다. 적용을 배제한 문장('…조항은 적용하지 않습니다')과 '단순노무 외'
제외 표기, 노무비 문맥은 단순노무 적용으로 읽지 않습니다.

새 심볼 import 는 시험 함수 안에서 합니다. 기준 코드에서 수집 오류가 아니라 단언
실패가 되게 하기 위해서입니다.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

INCHEON_OLD_SIMPLE = "SERVC_LOCAL_INCHEON_20241204_SIMPLE_LABOR"
INCHEON_SIMPLE = "SERVC_LOCAL_INCHEON_20251224_SIMPLE_LABOR"
INCHEON_GENERAL = "SERVC_LOCAL_INCHEON_20251224_ATTACH_01"
SEOUL_GENERAL = "SERVC_LOCAL_SEOUL_20240812_ATTACH_01"

# 1~3번 공고(제484호 인용)의 문단 구조: 별표 인용 문장 뒤 다음 문장에 적용 표지.
TEXT_484 = (
    "나. 예정가격 이하로서 낙찰하한율(87.745%) 이상 최저가격으로 입찰한 자의 순으로 "
    "인천광역시 예규 제484호(2024.12.04. 시행) 「인천광역시 일반용역 적격심사 세부기준」 "
    "[별표 1] 일반용역 적격심사 세부기준 3. 추정가격 5억원 미만 2억원 이상인 일반용역"
    "(단순노무용역 적용)의 평가기준을 적용하여 종합평점이 95점 이상인 자를 낙찰자로 결정합니다."
)

# 6번 공고(제488호 인용)의 문단 구조.
TEXT_488 = (
    "나. 예정가격 이하로서 낙찰하한율(87.745%) 이상 최저가격으로 입찰한 자의 순으로 "
    "인천광역시 예규 제488호(2025.12.24. 시행) 「인천광역시 일반용역 적격심사 세부기준」 "
    "[별표 1] 일반용역 적격심사 세부기준 2. 추정가격 10억원 미만 5억원 이상인 일반용역"
    "(단순노무용역 적용)의 평가기준을 적용하여 종합평점이 95점 이상인 자를 낙찰자로 결정합니다."
)

# 4번 공고: 별표 인용 문단과 적용 표지 문단이 따로 떨어져 있다.
TEXT_4_CITATION = (
    "다. 적격심사 대상이며, 「인천광역시 일반용역 적격심사 세부기준」 [별표 1] "
    "일반용역 적격심사 세부기준(3. 추정가격 5억원 미만 2억원 이상 일반용역)이 적용됩니다."
)
TEXT_4_MARKER = "※ 입찰가격 평점산식은 단순노무에 의한 용역에 의합니다."
TEXT_4_DECISION = (
    "다. 낙찰자결정은 「지방계약법」시행령 제42조 및 「인천광역시 일반용역 적격심사 세부기준」을 "
    "적용하며 예정가격 이하로서 낙찰하한율(87.745%) 이상 최저가격으로 입찰한 자 순으로 "
    "심사하여 종합점수 95점 이상인 자를 낙찰자로 결정합니다."
)

# 5번 공고: 단순노무용역 적용 조항을 적용하지 않는다고 밝힌 문단.
TEXT_5 = (
    "○ 「지방계약법 시행령」 제42조 및 「인천광역시 일반용역 적격심사 세부기준」"
    "(인천광역시 예규) 제3조 제1항 제4호에 의거 [별표 1] 일반용역 적격심사 세부기준 "
    "1. 추정가격 10억원 이상인 일반용역 평가기준을 적용합니다. "
    "○ 예정가격 이하로서 낙찰하한율(87.745%) 이상 최저가 입찰자순으로 적격심사를 실시하여 "
    "종합평점이 95점 이상인 자를 최종 낙찰자로 결정합니다. "
    "○ 본 입찰은 관리규정외 수기심사로 진행되며, 기초금액 기준으로 평가하므로, "
    "[별표 1] 추정가격 10억원 이상인 일반용역 배점한도의 단순노무용역 적용의 "
    "'88.25% 이상 투찰 시 25점 부여'는 적용하지 않습니다."
)


def _judge(
    paragraphs: list[str],
    *,
    file_name: str = "입찰공고문.hwp",
    notice_date: date | None = None,
):
    from src.app.services.method_reclass_rules import TextSegment, judge_notice_texts

    segments = [
        TextSegment(file_name, f"문단 {index}", text) for index, text in enumerate(paragraphs)
    ]
    return judge_notice_texts(segments, notice_date=notice_date)


def _raw_data(*, announced: str, price: str) -> dict[str, str]:
    return {
        "bidNtceDt": f"{announced} 10:00:00",
        "prearngPrceDcsnMthdNm": "복수예가",
        "sucsfbidMthdNm": "적격심사제-관리규정외 수기심사",
        "sucsfbidMthdCd": "낙030001",
        "sucsfbidLwltRate": "87.745",
        "srvceDivNm": "일반용역",
        "sucsfbidMthdAppStd": "관리규정외(기타)",
        "dminsttCd": "3530000",
        "dminsttNm": "인천광역시",
        "presmptPrce": price,
    }


def test_incheon_484_marker_pins_old_simple_labor_key() -> None:
    """제484호를 인용한 2025년 공고는 구판 단순노무 키를 냅니다."""
    verdict = _judge([TEXT_484])

    assert verdict.verdict == "qualification"
    assert verdict.rule_key == INCHEON_OLD_SIMPLE


def test_incheon_488_marker_pins_current_simple_labor_key() -> None:
    """제488호를 인용한 공고는 현행 단순노무 키를 냅니다."""
    verdict = _judge([TEXT_488])

    assert verdict.verdict == "qualification"
    assert verdict.rule_key == INCHEON_SIMPLE


def test_incheon_marker_in_next_paragraph_pins_simple_labor_key() -> None:
    """별표 인용과 적용 표지가 다른 문단에 떨어져도 같은 공고문이면 단순노무 키입니다."""
    verdict = _judge([TEXT_4_CITATION, TEXT_4_MARKER, TEXT_4_DECISION])

    assert verdict.verdict == "qualification"
    assert verdict.rule_key == INCHEON_SIMPLE


def test_incheon_negated_simple_labor_clause_keeps_general_key() -> None:
    """5번 공고처럼 적용을 배제한 단순노무용역 조항은 단순노무 키가 아닙니다."""
    verdict = _judge([TEXT_5])

    assert verdict.verdict == "qualification"
    assert verdict.rule_key == INCHEON_GENERAL
    assert verdict.rule_key != INCHEON_SIMPLE
    assert verdict.rule_key != INCHEON_OLD_SIMPLE


def test_incheon_simple_labor_exclusion_does_not_pin_simple_key() -> None:
    """'단순노무 외' 제외 표기는 단순노무 적용으로 읽지 않습니다."""
    verdict = _judge(
        [
            "인천광역시 일반용역 적격심사 세부기준 [별표 1] 3. 추정가격 5억원 미만 "
            "2억원 이상 일반용역(단순노무 외) 평가기준을 적용합니다. "
            "적격심사를 거쳐 낙찰자를 결정합니다."
        ]
    )

    assert verdict.verdict == "qualification"
    assert verdict.rule_key not in {INCHEON_SIMPLE, INCHEON_OLD_SIMPLE}


def test_incheon_labor_cost_simple_labor_does_not_pin_simple_key() -> None:
    """노무비 문맥의 '단순노무'는 세부유형 표지가 아닙니다."""
    verdict = _judge(
        [
            "인천광역시 일반용역 적격심사 세부기준 [별표 1] 3. 추정가격 5억원 미만 "
            "2억원 이상 일반용역 평가기준을 적용합니다. "
            "단순노무 노무비 및 보험료는 별도 계상합니다. 적격심사를 거쳐 낙찰자를 결정합니다."
        ]
    )

    assert verdict.verdict == "qualification"
    assert verdict.rule_key not in {INCHEON_SIMPLE, INCHEON_OLD_SIMPLE}


def test_other_region_key_is_not_rewritten_to_incheon() -> None:
    """단순노무 적용 표지가 있어도 인천 외 시·도의 일반용역 키는 그대로 둡니다."""
    verdict = _judge(
        [
            "서울특별시 일반용역 적격심사 세부기준 별표 1.4 추정가격 2억원 미만인 용역 중 "
            "단순노무 외의 용역 평가 기준을 적용합니다. 적격심사를 거쳐 낙찰자를 결정합니다.",
            "본 용역은 단순노무용역 적용 대상입니다.",
        ]
    )

    assert verdict.verdict == "qualification"
    assert verdict.rule_key == SEOUL_GENERAL


def test_screen_path_unblocks_marker_notices(monkeypatch) -> None:
    """플래그를 켜면 1~4·6번 화면 계산 경로가 단순노무 규칙으로 차단 해제됩니다."""
    from src.app.core.config import settings
    from src.app.services.evaluation_rules import resolve_evaluation_rule_from_raw_data

    monkeypatch.setattr(settings, "MANUAL_EVAL_RECLASS_PIN_ENABLED", True, raising=False)

    cases = (
        ([TEXT_484], "2025-12-10", "365320000", INCHEON_OLD_SIMPLE),
        ([TEXT_488], "2026-12-03", "610320000", INCHEON_SIMPLE),
        (
            [TEXT_4_CITATION, TEXT_4_MARKER, TEXT_4_DECISION],
            "2026-01-14",
            "272618182",
            INCHEON_SIMPLE,
        ),
    )
    for paragraphs, announced, price, expected_rule in cases:
        verdict = _judge(paragraphs)
        assert verdict.rule_key == expected_rule
        result = resolve_evaluation_rule_from_raw_data(
            category="Servc",
            raw_data=_raw_data(announced=announced, price=price),
            region_code="28",
            region_name="인천광역시",
            estimated_price=price,
            method_reclass=verdict.verdict,
            method_reclass_rule_key=verdict.rule_key,
        )
        assert not result.is_blocked
        assert result.rule is not None
        assert result.rule.rule_id == expected_rule
        assert result.rule.lwlt_rate == Decimal("87.745")


def test_screen_path_keeps_negated_marker_blocked(monkeypatch) -> None:
    """5번처럼 적용 표지가 없는 공고는 기존 일반용역 키와 차단을 유지합니다."""
    from src.app.core.config import settings
    from src.app.services.evaluation_rules import resolve_evaluation_rule_from_raw_data

    monkeypatch.setattr(settings, "MANUAL_EVAL_RECLASS_PIN_ENABLED", True, raising=False)

    verdict = _judge([TEXT_5])
    assert verdict.rule_key == INCHEON_GENERAL
    result = resolve_evaluation_rule_from_raw_data(
        category="Servc",
        raw_data=_raw_data(announced="2026-06-19", price="5639946709"),
        region_code="28",
        region_name="인천광역시",
        estimated_price="5639946709",
        method_reclass=verdict.verdict,
        method_reclass_rule_key=verdict.rule_key,
    )
    assert result.is_blocked


TEXT_NO_CITATION = (
    "가. 본 입찰은 지방자치단체를 당사자로 하는 계약에 관한 법률 시행령 제42조에 따라 "
    "예정가격 이하 입찰자 중 낙찰하한율(87.745%) 이상 최저가로 입찰한 자 순으로 "
    "「인천광역시 일반용역 등 적격심사 세부기준」<별표1> 일반용역 적격심사 세부기준, "
    "3. 추정가격 5억원 미만 2억원 이상인 일반용역(단순노무용역 적용)에 의한 평가 결과 "
    "종합평점이 95점 이상인 자를 낙찰자로 결정합니다."
)


def test_incheon_notice_date_none_keeps_previous_key() -> None:
    """공고일을 주지 않으면 예규 번호 없는 인천 공고의 키가 종전과 같습니다."""
    verdict = _judge([TEXT_NO_CITATION])
    explicit_none = _judge([TEXT_NO_CITATION], notice_date=None)

    assert verdict.verdict == "qualification"
    assert verdict.rule_key == INCHEON_SIMPLE
    assert explicit_none.rule_key == verdict.rule_key


def test_incheon_notice_date_selects_edition_without_citation() -> None:
    """예규 번호가 없으면 공고일에 효력이 있는 판본 키를 냅니다."""
    before_488 = _judge([TEXT_NO_CITATION], notice_date=date(2025, 12, 15))
    after_488 = _judge([TEXT_NO_CITATION], notice_date=date(2026, 1, 15))

    assert before_488.verdict == "qualification"
    assert before_488.rule_key == INCHEON_OLD_SIMPLE
    assert after_488.verdict == "qualification"
    assert after_488.rule_key == INCHEON_SIMPLE


def test_incheon_citation_wins_over_notice_date() -> None:
    """인용 예규 번호가 있으면 공고일과 무관하게 그 판본 키를 냅니다."""
    cited_484 = _judge([TEXT_484], notice_date=date(2026, 1, 15))
    cited_488 = _judge([TEXT_488], notice_date=date(2025, 12, 15))

    assert cited_484.rule_key == INCHEON_OLD_SIMPLE
    assert cited_488.rule_key == INCHEON_SIMPLE


def test_incheon_engine_passes_notice_date() -> None:
    """판정 엔진 어댑터도 같은 공고일을 받아 같은 판본 키를 냅니다."""
    from src.app.services.method_reclass_rules import (
        TextSegment,
        judge_notice_texts_engine,
        reclass_verdict_from_engine,
    )

    segments = [TextSegment("입찰공고문.hwp", "문단 1", TEXT_NO_CITATION)]
    verdict = reclass_verdict_from_engine(
        judge_notice_texts_engine(segments, notice_date=date(2025, 12, 15))
    )

    assert verdict.rule_key == INCHEON_OLD_SIMPLE


def test_reclass_batch_passes_notice_date_to_judge(tmp_path: Path) -> None:
    """배치가 공고일(bid_ntce_dt)을 판정 함수에 키워드 인자로 넘깁니다."""
    from scripts.reclass_batch import NoticeTarget, TextCache, run_batch
    from src.app.services.attachments.extract import TextUnit
    from src.app.services.method_reclass_rules import ReclassVerdict

    seen: list[date | None] = []

    def fake_judge(
        segments,
        *,
        notice_date: date | None = None,
        estimated_price: int | None = None,
        **registration: str | None,
    ) -> ReclassVerdict:
        seen.append(notice_date)
        return ReclassVerdict(verdict="qualification", reason="fixture", rule_key=INCHEON_SIMPLE)

    raw = {
        "stdNtceDocUrl": "https://www.g2b.go.kr/a.hwp",
        "ntceSpecFileNm1": "입찰공고문.hwp",
    }
    targets = [
        NoticeTarget(
            bid_ntce_no="DATE-1",
            bid_ntce_ord="000",
            category="Servc",
            source_method_code="낙030022",
            raw_data=raw,
            bid_ntce_dt=datetime(2025, 12, 15, 10, 0, 0),
        ),
        NoticeTarget(
            bid_ntce_no="DATE-2",
            bid_ntce_ord="000",
            category="Servc",
            source_method_code="낙030022",
            raw_data=raw,
            bid_ntce_dt=None,
        ),
    ]
    run_batch(
        targets,
        out_path=tmp_path / "out.jsonl",
        text_cache=TextCache(tmp_path / "texts"),
        work_dir=tmp_path / "files",
        download=lambda url: b"%PDF-1.4 fake",
        extractor=lambda data, name: [TextUnit("para", 1, TEXT_NO_CITATION)],
        judge=fake_judge,
    )

    assert seen == [date(2025, 12, 15), None]


_CACHED_NOTICES = {
    "R25BK01219067_000": INCHEON_OLD_SIMPLE,
    "R25BK01233284_000": INCHEON_OLD_SIMPLE,
    "R25BK01238527_000": INCHEON_OLD_SIMPLE,
    "R26BK01269486_000": INCHEON_SIMPLE,
    "R26BK01592990_001": INCHEON_GENERAL,
    "R26BK01873515_000": INCHEON_SIMPLE,
}


def test_cached_priority_notices_rule_keys() -> None:
    """공유 텍스트 저장소에 원문이 있으면 대상 6건의 실제 문단으로 키를 다시 확인합니다."""
    import gzip
    import json

    import pytest

    from scripts.text_store import find_notice_file, resolve_text_store_root
    from src.app.services.method_reclass_rules import TextSegment, judge_notice_texts

    store = resolve_text_store_root()
    paths = {name: find_notice_file(store, *name.rsplit("_", 1)) for name in _CACHED_NOTICES}
    missing = [name for name, path in paths.items() if path is None]
    if missing:
        pytest.skip(f"공유 텍스트 저장소에 첨부 원문 없음: {missing}")

    for name, expected in _CACHED_NOTICES.items():
        with gzip.open(paths[name], "rt", encoding="utf-8") as handle:
            payload = json.load(handle)
        segments = [
            TextSegment(
                file_name=str(location).rpartition("#")[0] or str(location),
                location=str(location),
                text=str(text),
            )
            for location, text in payload["units"]
        ]
        verdict = judge_notice_texts(segments)
        assert verdict.verdict == "qualification"
        assert verdict.rule_key == expected, name
