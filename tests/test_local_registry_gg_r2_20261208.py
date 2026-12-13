"""경기도 일반용역 적격심사 744 판 등록과 별표 번호 메타데이터 회귀 시험 (2026-12-08).

경기도 예규 제744호(시행 2025-01-14) 판 규칙 5종을 별도 표(GG_744_RULES)로
등록했습니다. 744 판은 별표 1-5 가 기타 일반용역이고 보험용역이 없으며, 748 판은
별표 1-5 보험·1-6 기타 일반용역입니다.

제744호와 제748호는 별표 1-1~1-4 의 번호와 값이 같습니다. 공고일만으로 판본을
가르면 값이 같은 규칙 사이에서 운영 저장 키만 바뀌므로, 744 판 규칙은 LOCAL_RULES 에
넣지 않고(공고일 기반 자동 선택 대상에서 제외) 공고 문서가 예규 제744호를 적용
기준으로 명시 인용하면서 별표 1-5 를 가리킬 때만 고릅니다. 제751호(시행
2026-04-15)도 748 판과 별표 번호·값이 같은 용어 일괄정비 개정입니다. 별표 1-1 만
별도 표(GG_751_RULES)로 등록하고, 공고일 자동 선택에는 넣지 않습니다. 값을 같게 둔
판본을 공고일로 고르면 경기 단순노무 판정 282건의 저장 키만 748 판에서 751 판으로
바뀌기 때문입니다. 751 판 키는 문서가 제751호를 적용 기준으로 인용하면서 별표 1-1 을
지목했는데 다른 경로가 키를 내지 못할 때만 붙습니다. 이 시험은 751 판 규칙이
LOCAL_RULES 에 들어가지 않았고 748 판이 계속 현행인지를 고정합니다.

원문 인용:
- 744 판 본문: data/sources/qualification/files/gg/7b83c72394bf_elis_gg_748_hist004.txt
  :158-160(판본), :175-195(제3조: 1~5호 별표 1-1~1-4, 6호 기타 일반용역 -> 별표 1-5),
  :225(제8조 통과점수 10억원 이상 90·10억원 미만 95·단순노무 95)
- 744 판 별표 값: 744 본문 파일에 별표 표가 없어, 744 개정 표시가 남은
  data/sources/qualification/files/gg/be1882f40f86_gg_20260415.txt 의 별표 표로
  대조했습니다(:84-195 별표 1-1, :196-307 별표 1-2, :308-419 별표 1-3,
  :420-531 별표 1-4, :598-709 별표 1-6 = 744 판 별표 1-5 기타 일반용역).

새 심볼은 시험 함수 안에서 읽습니다. 기준 코드에서 수집 오류가 아니라 단언 실패가
되게 하기 위해서입니다.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

GG_744 = "SERVC_LOCAL_GG_20250114"
GG_748 = "SERVC_LOCAL_GG_20250808"
GG_751 = "SERVC_LOCAL_GG_20260415"

M200 = Decimal("200000000")
M500 = Decimal("500000000")
M1000 = Decimal("1000000000")

# (상한, 배점한도, 계수, 기준비율, 구간 하한율, 평점 하한)
BAND_744 = {
    "SIMPLE_LABOR": (
        (M200, "90", "5", "0.89", "87.995", "85"),
        (M500, "70", "5", "0.89", "87.995", "65"),
        (M1000, "50", "5", "0.89", "87.995", "45"),
        (None, "30", "5", "0.89", "87.995", "25"),
    ),
    "SW": (
        (M200, "90", "20", "0.88", "87.745", None),
        (M500, "50", "4", "0.88", "86.745", None),
        (M1000, "50", "2", "0.88", "85.495", None),
        (None, "30", "1", "0.88", "77.995", None),
    ),
    "WASTE": (
        (M200, "70", "20", "0.88", "87.745", None),
        (M500, "60", "4", "0.88", "86.745", None),
        (M1000, "50", "2", "0.88", "85.495", None),
        (None, "30", "1", "0.88", "77.995", None),
    ),
    "LAND_TRANSPORT": (
        (M200, "90", "20", "0.88", "87.745", None),
        (M500, "70", "20", "0.88", "87.745", None),
        (M1000, "50", "4", "0.88", "86.745", None),
        (None, "30", "4", "0.88", "85.495", None),
    ),
    "GENERAL": (
        (M200, "90", "20", "0.88", "87.745", None),
        (M500, "70", "4", "0.88", "86.745", None),
        (M1000, "50", "2", "0.88", "85.495", None),
        (None, "30", "1", "0.88", "77.995", None),
    ),
}

THRESHOLD_BAND = (
    (M1000, "95"),
    (None, "90"),
)

# 규칙 접미, 세부유형, 하한율, 통과점수 띠
CASES_744 = (
    ("1_1", "SIMPLE_LABOR", "87.995", ((None, "95"),)),
    ("1_2", "SW", "87.995", THRESHOLD_BAND),
    ("1_3", "WASTE", "84.245", THRESHOLD_BAND),
    ("1_4", "LAND_TRANSPORT", "87.995", THRESHOLD_BAND),
    # 744 판 별표 1-5 는 기타 일반용역입니다(보험용역은 748 판에서 신설).
    ("1_5", "GENERAL", "87.995", THRESHOLD_BAND),
)

# 4.1 불일치와 4.2 부분 일치 가운데 설명·규칙 ID 로는 읽히지 않아 선언이 필요한
# 7건입니다. 나머지 사례는 설명·규칙 ID 에서 이미 읽히므로 선언표에 넣지 않습니다.
# 선언표는 감사용 메타데이터이며 공고 키 선택에는 쓰지 않습니다.
ANNEX_NUMBER_CASES = {
    # 4.1 불일치: 전북 단순노무는 별표 2, 대전 2024 폐기물 설명의 '별표 6'은 별표 1-3 오기.
    "SERVC_LOCAL_JEONBUK_20240118_SIMPLE_LABOR": "2",
    "SERVC_LOCAL_DAEJEON_20240120_ATTACH_1_3": "1-3",
    # 4.2-1 단순노무 행(별표 접미 없음) 가운데 선언이 필요한 2건.
    "SERVC_LOCAL_DAEJEON_20240120_SIMPLE_LABOR": "1-1",
    "SERVC_LOCAL_DAEJEON_20260101_SIMPLE_LABOR": "1-1",
    # 4.2-2 하위표 번호를 별표 번호처럼 쓴 3건.
    "SERVC_LOCAL_JEONNAM_20230302_ATTACH_1_1_4": "1",
    "SERVC_LOCAL_JEONNAM_20230302_ATTACH_4_1_4": "4",
    "SERVC_LOCAL_JEONNAM_20230302_ATTACH_5_1_4": "5",
}

INTERNAL_BUCKET_RULES = {
    "SERVC_LOCAL_DAEJEON_20240120_ATTACH_01",
    "SERVC_LOCAL_DAEJEON_20260101_ATTACH_01",
}

METHOD_UNDER_2E = "적격심사제-추정가격 2억미만 1억이상"


def _gg_744_rules() -> dict[str, object]:
    from src.app.services import evaluation_rules_local as module

    rules = getattr(module, "GG_744_RULES", None)
    assert rules is not None, "GG_744_RULES 가 없습니다"
    return {rule.rule_id: rule for rule in rules}


def _bands(rule) -> tuple[tuple, ...]:
    return tuple(
        (
            band.upper_bound,
            str(band.max_price_score),
            str(band.multiplier),
            str(band.base_rate),
            None if band.lwlt_rate is None else str(band.lwlt_rate),
            None if band.flat_score is None else str(band.flat_score),
        )
        for band in rule.price_bands or ()
    )


def _thresholds(rule) -> tuple[tuple, ...]:
    return tuple(
        (
            None if band.upper_bound is None else band.upper_bound,
            str(band.pass_threshold),
        )
        for band in rule.threshold_bands or ()
    )


def _assert_rule(
    rule,
    *,
    service_type: str,
    lwlt: str | None,
    bands: tuple[tuple, ...],
    thresholds: tuple[tuple, ...],
) -> None:
    assert rule.service_type == service_type, rule.rule_id
    assert rule.lwlt_rate == (None if lwlt is None else Decimal(lwlt)), rule.rule_id
    assert _bands(rule) == bands, rule.rule_id
    assert _thresholds(rule) == thresholds, rule.rule_id


def _judge(paragraphs: list[str], notice_date: date | None = None):
    from src.app.services.method_reclass_rules import TextSegment, judge_notice_texts

    segments = [
        TextSegment("입찰공고문.hwp", f"문단 {index}", paragraph)
        for index, paragraph in enumerate(paragraphs)
    ]
    return judge_notice_texts(segments, notice_date=notice_date)


def _annex_sentence(annex: str, service_name: str) -> str:
    return (
        "나. 낙찰자 결정은 「경기도 일반용역 적격심사 세부기준」"
        f"(경기도 예규, 추정가격 5억원 미만) [별표 {annex}] {service_name}"
        " 적격심사 세부기준을 적용하여 종합평점이 95점 이상인 자로 결정합니다."
    )


def _cited_sentence(annex: str, service_name: str, edition: str) -> str:
    return (
        "나. 낙찰자 결정은 「경기도 일반용역 적격심사 세부기준 지침"
        f"(경기도 예규 {edition}) <별표{annex}> {service_name}"
        " 적격심사 세부기준」에 따라 적격심사를 실시하여 종합평점이 95점 이상인 자로 "
        "결정합니다."
    )


def _expect_key(verdict, expected: str) -> None:
    assert verdict.verdict == "qualification"
    assert verdict.rule_key == expected


def test_gg_744_rules_match_source_values() -> None:
    """744 판 5개 규칙의 하한율·금액 띠·산식·통과점수가 원문 값과 같습니다."""
    rules = _gg_744_rules()
    expected_ids = {f"{GG_744}_ATTACH_{suffix}" for suffix, *_ in CASES_744}
    assert set(rules) == expected_ids

    for suffix, service_type, lwlt, thresholds in CASES_744:
        rule = rules[f"{GG_744}_ATTACH_{suffix}"]
        _assert_rule(
            rule,
            service_type=service_type,
            lwlt=lwlt,
            bands=BAND_744[service_type],
            thresholds=thresholds,
        )
        assert rule.effective_date == "2025-01-14", rule.rule_id
        assert rule.superseded_date == "2025-08-08", rule.rule_id
        assert rule.contract_regime == "LOCAL", rule.rule_id


def test_gg_744_and_751_are_not_date_selectable() -> None:
    """744·751 판은 공고일 자동 선택 대상이 아니고 748 판이 계속 현행입니다."""
    from src.app.services import evaluation_rules_local as local_module
    from src.app.services.evaluation_rules import LOCAL_RULES, resolve_evaluation_rule

    local_ids = {rule.rule_id for rule in LOCAL_RULES}
    assert not [rule_id for rule_id in local_ids if rule_id.startswith(GG_744)]
    # 751 판은 별표 1-1 만 별도 표(GG_751_RULES)로 등록하고, 값이 748 판과 같아
    # 공고일 자동 선택 대상(LOCAL_RULES)에는 넣지 않습니다.
    assert not [rule_id for rule_id in local_ids if rule_id.startswith("SERVC_LOCAL_GG_20260415")]
    gg_751 = getattr(local_module, "GG_751_RULES", ())
    assert [rule.rule_id for rule in gg_751] == [f"{GG_751}_ATTACH_1_1"]
    assert gg_751[0].effective_date == "2026-04-15"
    assert gg_751[0].superseded_date is None

    # 공고일만으로는 744 판을 고르지 않고 현행 748 판 기타 일반용역 규칙을 씁니다.
    for bid_date in ("2025-06-30", "2025-08-08", "2026-05-01"):
        result = resolve_evaluation_rule(
            category="Servc",
            prearng_prce_dcsn_mthd_nm="복수예가",
            sucsfbid_mthd_nm=METHOD_UNDER_2E,
            contract_regime="LOCAL",
            region_code="41",
            region_name="경기도",
            bid_ntce_dt=bid_date,
            estimated_price="150000000",
            local_service_type="GENERAL",
        )
        assert result.rule is not None, bid_date
        assert result.rule.rule_id == f"{GG_748}_ATTACH_1_6", bid_date

    # 748 판 6종은 751 판 시행일 이후에도 계속 현행입니다.
    current_748 = {
        "1_1": "SIMPLE_LABOR",
        "1_2": "SW",
        "1_3": "WASTE",
        "1_4": "LAND_TRANSPORT",
        "1_5": "INSURANCE",
        "1_6": "GENERAL",
    }
    by_id = {rule.rule_id: rule for rule in LOCAL_RULES}
    for suffix, service_type in current_748.items():
        rule = by_id.get(f"{GG_748}_ATTACH_{suffix}")
        assert rule is not None, suffix
        assert rule.service_type == service_type, suffix
        assert rule.superseded_date is None, suffix


def test_gg_744_citation_selects_744_general_annex() -> None:
    """제744호를 명시 인용한 공고만 744 판 별표 1-5(기타 일반용역) 키를 받습니다."""
    sentence = _cited_sentence("1-5", "기타 일반용역", "제744호")
    for notice_date in (None, date(2025, 1, 14), date(2025, 6, 30), date(2026, 5, 1)):
        _expect_key(_judge([sentence], notice_date=notice_date), f"{GG_744}_ATTACH_1_5")


def test_gg_744_citation_keeps_same_annex_number_keys() -> None:
    """별표 번호가 같은 세부유형은 744 판을 인용해도 저장 키를 바꾸지 않습니다."""
    cases = (
        ("1-4", "육상운송용역", f"{GG_748}_ATTACH_1_4"),
        ("1-3", "폐기물처리용역", f"{GG_748}_ATTACH_1_3"),
        ("1-1", "단순노무용역", f"{GG_748}_ATTACH_1_1"),
    )
    for annex, name, expected in cases:
        sentence = _cited_sentence(annex, name, "제744호")
        _expect_key(_judge([sentence], notice_date=date(2025, 6, 30)), expected)


def test_gg_744_insurance_citation_keeps_748_insurance_key() -> None:
    """제744호 인용이라도 보험용역을 함께 적으면 748 판 보험용역 키를 남깁니다."""
    for notice_date in (date(2025, 6, 30), date(2026, 1, 16)):
        _expect_key(
            _judge(
                [_cited_sentence("1-5", "보험용역", "제744호")],
                notice_date=notice_date,
            ),
            f"{GG_748}_ATTACH_1_5",
        )


def test_gg_748_citation_keeps_748_keys() -> None:
    """제748호를 인용한 공고는 현행 748 판 별표 번호를 그대로 씁니다."""
    _expect_key(
        _judge(
            [_cited_sentence("1-6", "기타 일반용역", "제748호")],
            notice_date=date(2026, 5, 1),
        ),
        f"{GG_748}_ATTACH_1_6",
    )
    _expect_key(
        _judge(
            [_cited_sentence("1-5", "보험용역", "제748호")],
            notice_date=date(2026, 5, 1),
        ),
        f"{GG_748}_ATTACH_1_5",
    )


def test_gg_edition_history_line_does_not_select_744() -> None:
    """지침 전문에 붙은 개정 이력 줄만으로는 744 판을 고르지 않습니다."""
    history = (
        "경기도 일반용역 적격심사 세부기준 지침 | (제정) 2022-06-03 예규 제 729호 | "
        "(일부개정) 2025-01-14 예규 제 744호 | (일부개정) 2025-07-18 예규 제 748호"
    )
    sentence = _annex_sentence("1-6", "기타 일반용역")
    for notice_date in (date(2025, 6, 30), date(2026, 5, 1)):
        _expect_key(_judge([history, sentence], notice_date=notice_date), f"{GG_748}_ATTACH_1_6")


def test_annex_numbers_exposed_for_mismatch_and_partial_cases() -> None:
    """4.1·4.2절 별표 번호 선언 7건과 대전 내부 버킷 2건을 공개 도우미로 읽습니다."""
    from src.app.services import method_reclass_rules as module

    assert hasattr(module, "local_rule_annex_number"), "별표 번호 도우미가 없습니다"
    assert hasattr(module, "local_rule_is_internal_annex_bucket"), "내부 버킷 도우미가 없습니다"
    local_rule_annex_number = module.local_rule_annex_number
    local_rule_is_internal_annex_bucket = module.local_rule_is_internal_annex_bucket

    for rule_id, expected in ANNEX_NUMBER_CASES.items():
        assert local_rule_annex_number(rule_id) == expected, rule_id

    for rule_id in INTERNAL_BUCKET_RULES:
        assert local_rule_is_internal_annex_bucket(rule_id), rule_id
        # 내부 버킷의 ATTACH 번호는 원문 별표 번호가 아닙니다.
        assert local_rule_annex_number(rule_id) is None, rule_id

    for rule_id in (
        "SERVC_LOCAL_JEONNAM_20230302_ATTACH_4_1_4",
        "SERVC_LOCAL_GANGWON_20230611_ATTACH_01",
    ):
        assert not local_rule_is_internal_annex_bucket(rule_id), rule_id


def test_annex_table_ignores_declared_numbers(monkeypatch) -> None:
    """별표표는 선언표를 읽지 않으므로 선언을 바꿔도 표와 공고 키가 그대로입니다."""
    from src.app.services import method_reclass_rules as module

    assert hasattr(module, "_LOCAL_RULE_ANNEX_NUMBERS"), "별표 번호 선언표가 없습니다"
    table = module._local_annex_service_types()
    assert table[("경기도", "1-1")] == "SIMPLE_LABOR"
    assert table[("경기도", "1-3")] == "WASTE"
    assert table[("경기도", "1-4")] == "LAND_TRANSPORT"
    # 경기 별표 1-5 는 748 판 기준 보험용역입니다. 744 판 별표 1-5(기타 일반용역)는
    # 인용 재매핑이 따로 고르므로 별표표에 넣지 않습니다.
    assert table[("경기도", "1-5")] == "INSURANCE"
    assert table[("경기도", "1-6")] == "GENERAL"
    assert table[("대전광역시", "1-3")] == "WASTE"

    sentence = _annex_sentence("1-3", "폐기물처리용역")
    before = _judge([sentence], notice_date=date(2026, 5, 1)).rule_key

    monkeypatch.setitem(
        module._LOCAL_RULE_ANNEX_NUMBERS,
        "SERVC_LOCAL_JEONBUK_20240118_SIMPLE_LABOR",
        "9",
    )
    monkeypatch.setitem(
        module._LOCAL_RULE_ANNEX_NUMBERS,
        "SERVC_LOCAL_DAEJEON_20240120_ATTACH_1_3",
        "9-9",
    )
    module._local_annex_service_types.cache_clear()
    try:
        assert module._local_annex_service_types() == table
        assert _judge([sentence], notice_date=date(2026, 5, 1)).rule_key == before
    finally:
        module._local_annex_service_types.cache_clear()


def test_non_gg_documents_ignore_gg_editions() -> None:
    """공고일을 줘도 경기 외 시·도 공고의 키는 그대로입니다."""
    cases = (
        (
            "나. 낙찰자 결정은 「전라남도 일반용역 적격심사 세부기준」[별표 3]"
            " 폐기물처리용역 적격심사 세부기준을 적용하여 종합평점이 95점 이상인 자로 결정합니다.",
            "SERVC_LOCAL_JEONNAM_20230302_ATTACH_4_1_4",
        ),
        (
            "나. 낙찰자 결정은 「서울특별시 일반용역 적격심사 세부기준」[별표 1]"
            " 일반용역 적격심사 세부기준을 적용하여 종합평점이 95점 이상인 자로 결정합니다.",
            "SERVC_LOCAL_SEOUL_20240812_ATTACH_01",
        ),
        (
            "나. 낙찰자 결정은 「강원특별자치도 일반용역 적격심사 세부기준」[별표 2]"
            " 폐기물처리용역 적격심사 세부기준을 적용하여 종합평점이 95점 이상인 자로 결정합니다.",
            "SERVC_LOCAL_GANGWON_20230611_ATTACH_02",
        ),
    )
    for paragraph, expected in cases:
        for notice_date in (None, date(2025, 3, 1), date(2025, 9, 1), date(2026, 5, 1)):
            _expect_key(_judge([paragraph], notice_date=notice_date), expected)
