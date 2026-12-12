"""시·도 별표 미등록 원인 D 회수 시험 (2026-12-08).

4개 업종 공고 중 시·도 기준을 인용하지만 해당 별표 규칙이 레지스트리에 없어 rule_key 가
없던 대상을 고정합니다.

- 광주광역시 예규 제377호 별표 1-1(청소·시설물경비·시설물관리용역) 18건: 별표 번호와
  업무 이름을 적은 문장은 그대로 별표 1-1 키를 내고, 「광주광역시 일반용역 적격심사」만
  인용한 공고는 제목 권역의 청소·환경미화 표지로 별표 1-1 을 보충합니다.
- 인천광역시 예규 제484호 별표 2 폐기물처리용역 2건.
- 경상남도 생활폐기물 수집·운반 기준은 원문 추출본의 별표 제목과 제4조 통과점수가
  잘려 등록하지 않았으므로 이 시험에서 다루지 않습니다.

반례: 같은 광주광역시 안에서 소프트웨어(별표 1-2)·폐기물(별표 1-3)·시설분야 공고가
단순노무 별표 1-1 키를 빼앗기지 않아야 하고, 인천 일반용역 공고는 폐기물 별표 2 키를
빼앗기지 않아야 합니다.

새 심볼 import 는 시험 함수 안에서 합니다. 기준 코드에서 수집 오류가 아니라 단언
실패가 되게 하기 위해서입니다.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

GWANGJU_ATTACH_1_1 = "SERVC_LOCAL_GWANGJU_20221115_ATTACH_1_1"
INCHEON_484_GENERAL = "SERVC_LOCAL_INCHEON_20241204_ATTACH_01"
INCHEON_484_WASTE = "SERVC_LOCAL_INCHEON_20241204_ATTACH_02"
INCHEON_488_GENERAL = "SERVC_LOCAL_INCHEON_20251224_ATTACH_01"

# 공고 원문 인용. .orca/tmp_c2/core4_rule_key_gap_20261208.tsv 의 cause D quote 열입니다.
GWANGJU_ANNEX_QUOTE = (
    "나. 낙찰자 결정은 예정가격 이하로서 낙찰하한율(87.745%) 이상 최저가 입찰자 순으로 "
    "『광주광역시 일반용역 적격심사 세부기준』(광주광역시 예규 제377호) 중 "
    "[별표1-1] 청소, 시설물경비, 시설물관리용역의 추정가격 5억원 미만∼2억원 이상인 "  # noqa: RUF001
    "용역의 평가기준에 따라 적격심사하여 종합평점이 95점 이상인 자를 낙찰자로 결정합니다."
)
GWANGJU_MIDOT_QUOTE = (
    "나. 낙찰자는 「광주광역시 일반용역 적격심사 세부기준」의 청소·시설물경비·"
    "시설물관리용역(추정가격 2억원 미만) 기준에 따라, 예정가격 이하로서 "
    "낙찰하한율(87.745%) 이상 최저가 입찰자 순으로 심사하여 종합평점 95점 이상인 자로 "
    "결정합니다."
)
INCHEON_WASTE_QUOTE_1 = (
    "○ 낙찰자결정은 『인천광역시 일반용역 적격심사 세부기준』"
    "[인천광역시 예규 제484호](추정가격 2억원 미만인 폐기물처리용역)에 의하여 심사합니다."
)
INCHEON_WASTE_QUOTE_2 = (
    "다. 낙찰자결정은 예정가격 이하 최저가(낙찰하한율: 87.745%) 입찰자 순으로 "
    "「인천광역시 일반용역 적격심사 세부기준」(인천광역시 예규) [별표2] "
    "폐기물처리용역 적격심사 세부기준 4. 추정가격 2억원 미만인 폐기물처리용역에 의하여 "
    "심사합니다."
)


def _judge(
    paragraphs: list[str],
    *,
    file_name: str = "1. 입찰공고문.hwp",
    notice_date: date | None = None,
):
    from src.app.services.method_reclass_rules import TextSegment, judge_notice_texts

    segments = [
        TextSegment(file_name, f"문단 {index}", text) for index, text in enumerate(paragraphs)
    ]
    return judge_notice_texts(segments, notice_date=notice_date)


def _rule(rule_id: str):
    from src.app.services.evaluation_rules import LOCAL_RULES

    match = next((rule for rule in LOCAL_RULES if rule.rule_id == rule_id), None)
    assert match is not None, rule_id
    return match


def test_gwangju_attach_1_1_rule_values() -> None:
    """광주 별표 1-1 은 3구간 계수 20·기준비율 88·통과점수 95 입니다."""
    rule = _rule(GWANGJU_ATTACH_1_1)

    assert rule.service_type == "SIMPLE_LABOR"
    assert rule.effective_date == "2022-11-15"
    # 2026-07-16 통합 지침에는 이 별표를 다시 실은 판본이 없어 후속 규칙을 등록하지
    # 않았습니다. 폐지 시행일을 적으면 시행일 이후 판별이 폐지 판본을 그대로 고르므로
    # (tests/test_local_regime_rules.py 불변식) 대표 규칙으로 남깁니다.
    assert rule.superseded_date is None
    assert rule.region_code == "29"
    assert rule.lwlt_rate == Decimal("87.745")
    assert [str(band.base_rate) for band in rule.price_bands] == ["0.88", "0.88", "0.88"]
    assert [
        (str(band.upper_bound), str(band.max_price_score), str(band.multiplier))
        for band in rule.price_bands
    ] == [
        ("200000000", "90", "20"),
        ("500000000", "70", "20"),
        ("None", "50", "20"),
    ]
    assert [str(band.lwlt_rate) for band in rule.price_bands] == [
        "87.745",
        "87.745",
        "87.745",
    ]
    assert [(str(band.upper_bound), str(band.pass_threshold)) for band in rule.threshold_bands] == [
        ("None", "95")
    ]
    assert "5ec07a296ee0_별표.hwp" in rule.source
    assert "제377호" in rule.source


def test_gwangju_annex_cited_notices_recover_attach_1_1() -> None:
    """별표 1-1 과 청소·시설물경비·시설물관리 업무명을 적은 공고가 키를 냅니다."""
    for quote in (GWANGJU_ANNEX_QUOTE, GWANGJU_MIDOT_QUOTE):
        verdict = _judge([quote])
        assert verdict.verdict == "qualification"
        assert verdict.rule_key == GWANGJU_ATTACH_1_1


def test_gwangju_generic_notice_title_fallback() -> None:
    """별표·업무명 없이 일반용역 기준만 인용한 청소·환경미화 공고도 제목으로 키를 냅니다."""
    notice = _judge(
        [
            "노사동반성장지원센터 환경미화(청소) 용역 입찰공고",
            "가. 용 역 명 : 노사동반성장지원센터 환경미화(청소) 용역",
            "나. 본입찰은 적격심사 대상용역이며 예정가격 이하 낙찰하한율(87.745%) 이상 "
            "최저가 입찰한 자 순으로 「광주광역시 일반용역 적격심사」 기준에 의하여 "
            "낙찰자로 결정합니다.",
        ]
    )
    assert notice.verdict == "qualification"
    assert notice.rule_key == GWANGJU_ATTACH_1_1

    school = _judge(
        [
            "2026년 은혜학교",
            "환경미화 용역 입찰공고",
            "가. 용 역 명 : 2026년 은혜학교 환경미화 용역",
            "나. 낙찰자결정은 「지방자치단체 입찰시 낙찰자 결정기준」 및 "
            "「광주광역시 일반용역 적격심사 세부기준」에 따라 예정가격 이하로서 "
            "낙찰하한율(87.745%) 이상 최저가 입찰자부터 순서대로 적격심사하여 종합평점 "
            "95점 이상인 자를 낙찰자로 결정합니다.",
        ]
    )
    assert school.verdict == "qualification"
    assert school.rule_key == GWANGJU_ATTACH_1_1


def test_gwangju_other_service_types_do_not_steal_simple_labor_key() -> None:
    """같은 광주광역시 소프트웨어·폐기물·시설분야 공고는 별표 1-1 키를 받지 않습니다."""

    def decision(annex: str, service: str) -> str:
        return (
            "나. 낙찰자 결정은 예정가격 이하로서 낙찰하한율(87.745%) 이상 최저가 입찰자 "
            "순으로 『광주광역시 일반용역 적격심사 세부기준』(광주광역시 예규 제377호) 중 "
            f"{annex} {service}의 평가기준에 따라 적격심사하여 종합평점이 95점 이상인 자를 "
            "낙찰자로 결정합니다."
        )

    software = _judge([decision("[별표1-2]", "소프트웨어용역")])
    assert software.rule_key != GWANGJU_ATTACH_1_1

    waste = _judge([decision("[별표1-3]", "폐기물처리용역")])
    assert waste.rule_key != GWANGJU_ATTACH_1_1

    facility = _judge(
        [
            "2026년 시설분야 용역 입찰공고",
            "가. 용 역 명 : 2026년 시설분야 용역",
            "나. 낙찰자결정은 예정가격 이하로서 낙찰하한율(87.745%) 이상 최저가 입찰자 "
            "순으로 「광주광역시 일반용역 적격심사 세부기준」에 따라 적격심사하여 "
            "종합평점 95점 이상인 자를 낙찰자로 결정합니다.",
        ]
    )
    assert facility.rule_key != GWANGJU_ATTACH_1_1


def test_incheon_attach_2_waste_rule_values() -> None:
    """인천 별표 2 폐기물은 4구간 B 30/50/70/90·k 1/2/4/20·통과 85/90/95 입니다."""
    rule = _rule(INCHEON_484_WASTE)

    assert rule.service_type == "WASTE"
    assert rule.effective_date == "2024-12-04"
    # 예규 제488호 폐기물 별표 2 는 스캔본이라 값을 확인하지 못해 후속 규칙을 등록하지
    # 않았습니다. 폐지 시행일을 적으면 시행일 이후 판별이 폐지 판본을 그대로 고르므로
    # 대표 규칙으로 남깁니다. 2026년 인천 공고도 이 예규 제484호 별표 2 를 인용합니다.
    assert rule.superseded_date is None
    assert rule.region_code == "28"
    assert rule.lwlt_rate == Decimal("87.745")
    assert [
        (str(band.upper_bound), str(band.max_price_score), str(band.multiplier))
        for band in rule.price_bands
    ] == [
        ("200000000", "90", "20"),
        ("500000000", "70", "4"),
        ("1000000000", "50", "2"),
        ("None", "30", "1"),
    ]
    assert [str(band.lwlt_rate) for band in rule.price_bands] == [
        "87.745",
        "86.745",
        "85.495",
        "77.995",
    ]
    assert [(str(band.upper_bound), str(band.pass_threshold)) for band in rule.threshold_bands] == [
        ("1000000000", "95"),
        ("3000000000", "90"),
        ("None", "85"),
    ]
    assert "4bbef5312883_" in rule.source
    assert "제484호" in rule.source
    assert "87.745" in rule.source


def test_incheon_waste_notices_recover_attach_2() -> None:
    """예규 제484호 별표 2 폐기물처리용역을 인용한 두 공고가 키를 냅니다."""
    expected = INCHEON_484_WASTE
    first = _judge([INCHEON_WASTE_QUOTE_1], notice_date=date(2026, 1, 5))
    assert first.verdict == "qualification"
    assert first.rule_key == expected

    second = _judge(
        [
            INCHEON_WASTE_QUOTE_2,
            "라. 본 용역은 적격심사 대상이며 종합평점 95점 이상인 자를 낙찰자로 결정합니다.",
        ],
        notice_date=date(2026, 12, 1),
    )
    assert second.verdict == "qualification"
    assert second.rule_key == expected


def test_incheon_general_notice_keeps_general_key() -> None:
    """같은 예규의 일반용역 별표 1 인용 공고는 폐기물 별표 2 키를 받지 않습니다."""
    verdict = _judge(
        [
            "나. 낙찰자 결정은 예정가격 이하로서 낙찰하한율(87.745%) 이상 최저가 입찰자 "
            "순으로 「인천광역시 일반용역 적격심사 세부기준」(인천광역시 예규 제484호) "
            "[별표 1] 일반용역 적격심사 세부기준 1. 추정가격 10억원 이상인 일반용역의 "
            "평가기준을 적용하여 종합평점이 85점 이상인 자를 낙찰자로 결정합니다."
        ],
        notice_date=date(2024, 12, 10),
    )
    general_keys = {INCHEON_484_GENERAL, INCHEON_488_GENERAL}
    assert verdict.verdict == "qualification"
    assert verdict.rule_key in general_keys
