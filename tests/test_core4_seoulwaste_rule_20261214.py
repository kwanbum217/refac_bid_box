"""서울특별시 폐기물처리용역 적격심사 세부기준 별표1 두 산식의 등록·판정 시험 (2026-12-14).

정본:
 - .orca/capsules/task_f2800f81d540/capsule.yaml
 - docs/handoff/handoff_20261214_close.md 4절 4번
 - docs/analysis/core4_seoulwaste_rule_20261214.md (원문 줄 인용과 판정 축)

별표1 은 추정가격 4구간마다 두 산식을 함께 인쇄합니다. ① 폐기물처리용역은 평점계수
1/2/4/20 이고, ② 생활폐기물 수집운반용역은 같은 배점한도에서 계수 60/40/20/20/20 이며
투찰률 88.25% 이상 평점 고정 조항이 붙습니다. 기준 인용 문장만으로는 어느 산식인지 정할 수
없으므로 판정기는 공고명·과업 문장의 업무명으로 산식을 확정하고, 확정하지 못하면 키를 붙이지
않습니다. R26BK01897527_000(공중화장실 청소)은 업무명이 두 산식 어느 쪽도 가리키지 않고
인쇄 배점이 서울특별시 일반용역 단순노무 행과 같으므로 현행 키
SERVC_LOCAL_SEOUL_20240812_SIMPLE_LABOR 를 그대로 유지합니다.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

SEOUL_SIMPLE_LABOR = "SERVC_LOCAL_SEOUL_20240812_SIMPLE_LABOR"
SEOUL_WASTE = "SERVC_LOCAL_SEOUL_20210106_ATTACH_01"
SEOUL_WASTE_HOUSEHOLD = "SERVC_LOCAL_SEOUL_20210106_ATTACH_01_HOUSEHOLD"

_NOTICE_DATE = date(2026, 12, 11)
_NOTICE = "입찰공고문.hwpx"
_TASK_SPEC = "과업지시서.hwpx"
_CITATION = (
    "○ 적격심사는 「서울특별시 폐기물처리용역 적격심사 세부기준」 (별표1) 3. 추정가격 5억 원 "
    "미만 2억 원 이상인 용역이 적용되며, 예정가격 이하로서 낙찰하한율 이상의 최저가 입찰자 "
    "순으로 적격심사합니다."
)


def _judge(segments: tuple[tuple[str, str, str], ...], notice_date: date | None = _NOTICE_DATE):
    from src.app.services.method_reclass_rules import TextSegment, judge_notice_texts

    prepared = [TextSegment(file_name, location, text) for file_name, location, text in segments]
    return judge_notice_texts(prepared, notice_date=notice_date)


def _notice_with_work_name(work_name: str) -> tuple[tuple[str, str, str], ...]:
    """서울 폐기물처리용역 기준 별표1 을 지목하고 업무명만 다른 공고 문서를 만듭니다."""
    return (
        (_NOTICE, "문단 3", "○ 본 용역은 적격심사 대상입니다."),
        (_NOTICE, "문단 5", _CITATION),
        (_TASK_SPEC, "문단 2", f"(건명: {work_name})"),
    )


def test_process_formula_rule_key_from_work_name() -> None:
    """업무명이 폐기물처리용역이면 별표1 ① 산식 규칙 키를 붙인다."""
    verdict = _judge(_notice_with_work_name("2027년 강북구 폐기물처리용역"))
    assert verdict.verdict == "qualification"
    assert verdict.rule_key == SEOUL_WASTE


def test_household_formula_rule_key_from_work_name() -> None:
    """업무명이 생활폐기물 수집운반용역이면 별표1 ② 산식 규칙 키를 붙인다."""
    verdict = _judge(_notice_with_work_name("2028년 생활폐기물 수집·운반 대행 용역"))
    assert verdict.verdict == "qualification"
    assert verdict.rule_key == SEOUL_WASTE_HOUSEHOLD


def test_work_name_without_waste_task_keeps_key_empty() -> None:
    """업무명이 두 산식 어느 쪽도 가리키지 않으면 키를 붙이지 않는다."""
    verdict = _judge(_notice_with_work_name("2027년 청년정책 연구용역"))
    assert verdict.verdict == "qualification"
    assert verdict.rule_key is None


def test_work_name_with_both_formulas_keeps_key_empty() -> None:
    """업무명이 수집·운반과 처리를 함께 가리키면 산식을 확정하지 않고 키를 비운다."""
    verdict = _judge(_notice_with_work_name("2027년 생활폐기물 수집·운반 및 처리시설 운영 용역"))
    assert verdict.verdict == "qualification"
    assert verdict.rule_key is None


def test_target_notice_keeps_seoul_simple_labor_key() -> None:
    """R26BK01897527_000 은 업무명이 산식을 정하지 못해 현행 단순노무 키를 유지한다."""
    task_spec = "과업지시서.hwpx"
    notice = "2027~2028년 공중화장실등 청소용역 공고문(최종).hwpx"
    segments = (
        (notice, "문단 23", "적격심사 대상(낙찰하한율 87.745%, 단순노무)"),
        (notice, "문단 54", "○ 본 용역은 적격심사대상입니다."),
        (
            notice,
            "문단 56",
            "○ 적격심사는 「서울특별시 폐기물처리용역 적격심사 세부기준」 (별표1) 3. 추정가격 "
            "5억 원 미만 2억 원 이상인 용역(단순노무에 의한 용역)이 적용되며, 예정가격이하로서 "
            "낙찰하한율(87.745%)이상의 최저가로서 입찰자 순으로 적격심사하여 종합평점이 95점 "
            "이상인 자를 낙찰자로 결정합니다.",
        ),
        (
            notice,
            "문단 58",
            "1) 이행실적: 입찰공고일 기준 최근 5년 이내 완성(준공)된 청소용역 이행실적으로 "
            "당해용역 금액(241,964,320원) 기준으로 평가",
        ),
        (
            notice,
            "문단 68",
            "3) 지역업체 참여도: 공동수급을 허용하지 않으므로 배점한도(3점) 부여",
        ),
        (notice, "문단 69", "4) 입찰가격: 단순노무에 의한 용역"),
        (notice, "문단 70", "※ 평점 = 70-20 x l(88/100-입찰가격/예정가격)x100l"),
        (task_spec, "문단 2", "(건명: 2027~2028년 공중화장실등 청소 용역)"),
    )
    verdict = _judge(segments)
    assert verdict.verdict == "qualification"
    assert verdict.rule_key == SEOUL_SIMPLE_LABOR
    assert str(verdict.pass_score) == "95"


def test_seoul_waste_rule_follows_printed_formula_rows() -> None:
    """① 폐기물처리용역 규칙의 구간 값이 원문 별표1 인쇄값과 같다."""
    from src.app.services import evaluation_rules_local as registry

    rule = next(item for item in registry.SEOUL_WASTE_RULES if item.rule_id == SEOUL_WASTE)
    assert rule.effective_date == "2021-01-06"
    assert rule.service_type == "WASTE"
    assert [(str(band.max_price_score), str(band.multiplier)) for band in rule.price_bands] == [
        ("90", "20"),
        ("70", "4"),
        ("50", "2"),
        ("30", "1"),
        ("30", "1"),
    ]
    assert [str(band.lwlt_rate) for band in rule.price_bands] == [
        "87.745",
        "86.745",
        "85.495",
        "77.995",
        "72.995",
    ]
    # 원문 ① 의 투찰률 고정 조항은 2억/5억/10억원 미만 세 구간뿐입니다.
    assert [
        (str(band.flat_ratio), str(band.flat_score)) if band.flat_ratio is not None else None
        for band in rule.price_bands
    ] == [("0.8825", "85"), ("0.8925", "65"), ("0.905", "45"), None, None]
    assert {(str(band.upper_bound), str(band.pass_threshold)) for band in rule.threshold_bands} == {
        ("1000000000", "95"),
        ("3000000000", "90"),
        ("None", "85"),
    }


def test_seoul_waste_household_rule_follows_printed_formula_rows() -> None:
    """② 생활폐기물 수집운반용역 규칙의 구간 값이 원문 별표1 인쇄값과 같다."""
    from src.app.services import evaluation_rules_local as registry

    rule = next(
        item for item in registry.SEOUL_WASTE_RULES if item.rule_id == SEOUL_WASTE_HOUSEHOLD
    )
    assert rule.service_type == "WASTE_HOUSEHOLD"
    assert [(str(band.max_price_score), str(band.multiplier)) for band in rule.price_bands] == [
        ("90", "20"),
        ("70", "20"),
        ("50", "20"),
        ("30", "40"),
        ("30", "60"),
    ]
    assert {str(band.lwlt_rate) for band in rule.price_bands} == {"87.745"}
    assert str(rule.lwlt_rate) == "87.745"
    # ② 는 전 구간 88.25% 이상 평점을 B-5(85/65/45/20/15)로 고정합니다.
    assert [(str(band.flat_ratio), str(band.flat_score)) for band in rule.price_bands] == [
        ("0.8825", "85"),
        ("0.8825", "65"),
        ("0.8825", "45"),
        ("0.8825", "20"),
        ("0.8825", "15"),
    ]


def test_seoul_waste_rules_stay_out_of_automatic_selection() -> None:
    """두 규칙은 자동 선택 표(LOCAL_RULES)에 없고 인용 전용 표에만 있다."""
    from src.app.services import evaluation_rules_local as registry

    local_ids = {rule.rule_id for rule in registry.LOCAL_RULES}
    citation_ids = {rule.rule_id for rule in registry.SEOUL_WASTE_RULES}
    assert citation_ids == {SEOUL_WASTE, SEOUL_WASTE_HOUSEHOLD}
    assert not citation_ids & local_ids
    # 평가 해석도 열지 않습니다(경기 751 판 GG_751_RULES 와 같은 방식).
    from src.app.services.evaluation_flat_zones import flat_zone_for

    assert flat_zone_for(SEOUL_WASTE, Decimal("200000000")) is None
    assert flat_zone_for(SEOUL_WASTE_HOUSEHOLD, Decimal("200000000")) is None
