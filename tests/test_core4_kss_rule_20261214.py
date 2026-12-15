"""한국해운조합 적격심사 기준표(안) 기관 키 등록과 비가격 85점 판정 시험 (2026-12-14).

정본:
 - .orca/capsules/task_848a8aae0e1c/capsule.yaml
 - docs/analysis/core4_kss_rule_20261214.md

원문 추출본(R26BK01890920_000 등촌동 사옥 청소, R26BK01891364_000 경비)의 공고문
11. 낙찰자 결정과 첨부 "적격심사 기준표(안)"(쪽 13)은 입찰가격 평점·산식·낙찰하한율을
인쇄하지 않고 이행실적 50 + 경영상태 50 + 신인도 적/부, 합계 100, 종합평점 85점 이상을
인쇄합니다. 이 시험은 (1) 두 공고가 기관 키를 받는지, (2) 기관 이름이 없는 발췌문과 다른
기관 공고는 키를 받지 않는지, (3) 선언한 비가격 배점표가 원문 값 그대로인지, (4) 원문
행으로 채점한 85점 통과·탈락과 신인도 부적격 탈락이 동작하는지 확인합니다.

아래 문단은 원문 추출본에서 옮긴 실제 인용문입니다. 새 심볼 import 는 시험 함수 안에서
합니다(기준 코드에서 수집 오류가 아니라 단언 실패가 되게 하기 위해서입니다).
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

KSS_RULE_ID = "SERVC_INST_KSS_20261209_CLEANING_SECURITY"

_CLEANING_FILE = "1. 입찰공고문_2027년도 등촌동 사옥 청소 용역.pdf"
_SECURITY_FILE = "1. 입찰공고문_2027년도 등촌동 사옥 경비 용역.pdf"

# 원문 캐시 R26BK01890920_000 공고문[문단 40·44·74, 쪽 13]입니다.
_CLEANING = (
    (
        _CLEANING_FILE,
        "문단 40",
        "입찰보증금은 입찰 금액의 100분의 5이상에 해당하는 현금 또는 보증보험증권을 "
        "입찰등록시 납부하여야 하며, 낙찰자가 정당한 사유 없이 소정기일내에 계약을 체결하지 "
        "아니할 때에는 납부한 입찰보증금은 한국해운조합에 귀속한다.",
    ),
    (
        _CLEANING_FILE,
        "문단 44",
        "가. 본 입찰은 총액입찰로서 예정가격 이하 최저가격 입찰자 순으로 적격심사를 실시하여, "
        "신인도 부적격 사유가 없고 종합평점 85점 이상인 자를 낙찰자로 결정한다."
        "(붙임 적격심사 기준표)",
    ),
    (
        _CLEANING_FILE,
        "문단 74",
        "6. 적격심사 기준표 1부.",
    ),
    (
        _CLEANING_FILE,
        "쪽 13",
        "2027년도 등촌동 사옥 청소 용역 적격심사 기준표(안) 심사항목 배점 평가기준 평점 "
        "① 이행실적 50 최근 3년간 동종 용역 수행 실적 합계액 ÷ 이번 입찰 용역의 예정가격 "
        "200% 이상 50 ∼ 150% 이상 200%미만 45 ∼ 100% 이상 150%미만 40 100% 미만 35 "  # noqa: RUF001
        "② 경영상태 50 신용평가등급(공고일 기준 유효한 기업신용평가등급) A- 이상 50 "
        "BBB+ ~ BBB- 45 BB+ ~ BB- 40 B+ ~ B- 35 CCC+ 이하 30 ③ 신인도 적/부 "
        "합 계 100 부적격 사항 없이 종합평점 85점 이상인 자를 낙찰자로 결정",
    ),
)
# 원문 캐시 R26BK01891364_000 공고문[문단 39·48·72, 쪽 13]입니다.
_SECURITY = (
    (
        _SECURITY_FILE,
        "문단 39",
        "입찰보증금은 입찰 금액의 100분의 5이상에 해당하는 현금 또는 보증보험증권을 "
        "입찰등록시 납부하여야 하며, 낙찰자가 정당한 사유 없이 소정기일내에 계약을 체결하지 "
        "아니할 때에는 납부한 입찰보증금은 한국해운조합에 귀속한다.",
    ),
    (
        _SECURITY_FILE,
        "문단 48",
        "가. 본 입찰은 총액입찰로서 예정가격 이하 최저가격 입찰자 순으로 적격심사를 실시하여, "
        "신인도 부적격 사유가 없고 종합평점 85점 이상인 자를 낙찰자로 결정한다."
        "(붙임 적격심사 기준표)",
    ),
    (
        _SECURITY_FILE,
        "문단 72",
        "6. 적격심사 기준표 1부.",
    ),
    (
        _SECURITY_FILE,
        "쪽 13",
        "2027년도 등촌동 사옥 경비 용역 적격심사 기준표(안) 심사항목 배점 평가기준 평점 "
        "① 이행실적 50 최근 3년간 동종 용역 수행 실적 합계액 ÷ 이번 입찰 용역의 예정가격 "
        "200% 이상 50 ∼ 150% 이상 200%미만 45 ∼ 100% 이상 150%미만 40 100% 미만 35 "  # noqa: RUF001
        "② 경영상태 50 신용평가등급(공고일 기준 유효한 기업신용평가등급) A- 이상 50 "
        "BBB+ ~ BBB- 45 BB+ ~ BB- 40 B+ ~ B- 35 CCC+ 이하 30 ③ 신인도 적/부 "
        "합 계 100 부적격 사항 없이 종합평점 85점 이상인 자를 낙찰자로 결정",
    ),
)


def _judge(segments: tuple[tuple[str, str, str], ...], notice_date: date | None):
    from src.app.services.method_reclass_rules import TextSegment, judge_notice_texts

    prepared = [TextSegment(file_name, location, text) for file_name, location, text in segments]
    return judge_notice_texts(prepared, notice_date=notice_date)


def _rule():
    from src.app.services import evaluation_rules_institution as registry

    found = [
        rule
        for rule in registry.QUALIFICATION_STANDARD_INSTITUTION_RULES
        if rule.rule_id == KSS_RULE_ID
    ]
    assert len(found) == 1
    assert KSS_RULE_ID in {rule.rule_id for rule in registry.CORE4_CITATION_INSTITUTION_RULES}
    return found[0]


def test_cleaning_notice_gets_institution_rule_key() -> None:
    """등촌동 사옥 청소 공고가 기준표(안)과 낙찰자 결정 문구를 인쇄하면 키를 받는다."""
    verdict = _judge(_CLEANING, date(2026, 12, 9))
    assert verdict.verdict == "qualification"
    assert verdict.rule_key == KSS_RULE_ID


def test_security_notice_gets_institution_rule_key() -> None:
    """등촌동 사옥 경비 공고도 같은 기준표로 같은 키를 받는다."""
    verdict = _judge(_SECURITY, date(2026, 12, 9))
    assert verdict.verdict == "qualification"
    assert verdict.rule_key == KSS_RULE_ID


def test_notice_without_institution_name_stays_unmapped() -> None:
    """같은 결정 문구만 있고 발주기관 이름이 없는 발췌문에는 키를 주지 않는다."""
    excerpt = (
        (
            _CLEANING_FILE,
            "문단 44",
            "가. 본 입찰은 총액입찰로서 예정가격 이하 최저가격 입찰자 순으로 적격심사를 실시하여, "
            "신인도 부적격 사유가 없고 종합평점 85점 이상인 자를 낙찰자로 결정한다. "
            "2027년도 등촌동 사옥 청소 용역 적격심사 기준표(안) 합 계 100",
        ),
    )
    from src.app.services.evaluation_rules_institution import (
        match_institution_registry_rule_key,
    )

    text = "".join(segment[2] for segment in excerpt)
    assert match_institution_registry_rule_key((text,), notice_date=date(2026, 12, 9)) is None


def test_other_institution_notice_stays_unmapped() -> None:
    """다른 기관의 적격심사 공고 문구에는 해운조합 키가 붙지 않는다."""
    other = (
        (
            "0. 입찰공고문.pdf",
            "쪽 3",
            "6. 낙찰자 결정: 우리 대학교에서 정하는 예정가격(단일예가, 비공개) 이하의 유효한 "
            "입찰로서 최저가격으로 입찰한 자의 순으로 계약이행능력 등을 심사하여 종합평점이 "
            "85점 이상인 최저가 입찰자를 낙찰자로 결정 ※ 단, 낙찰하한율은 예정가격의 "
            "87.995%임",
        ),
    )
    verdict = _judge(other, date(2026, 1, 9))
    assert verdict.rule_key != KSS_RULE_ID


def test_registered_non_price_values_match_source_document() -> None:
    """선언한 비가격 배점표·통과점수·신인도 항목이 기준표 원문 값과 같다."""
    rule = _rule()
    assert rule.effective_date == "2026-12-09"
    assert rule.superseded_date is None
    assert rule.institution_name == "한국해운조합"
    assert rule.price_score_absent is True
    # 기준표에 입찰가격 평점·산식·낙찰하한율·금액 구간이 없어 모두 비어 있어야 합니다.
    assert rule.price_bands is None
    assert rule.max_price_score is None
    assert rule.multiplier is None
    assert rule.lwlt_rate is None
    assert rule.threshold_bands is None
    assert str(rule.pass_threshold) == "85"
    assert rule.award_basis == "예정가격 이하 최저가격 입찰자 순 적격심사"
    items = {item.item: item for item in rule.non_price_items}
    assert set(items) == {"이행실적", "경영상태"}
    performance = items["이행실적"]
    assert str(performance.max_score) == "50"
    assert [(tier.label, str(tier.score)) for tier in performance.tiers] == [
        ("200% 이상", "50"),
        ("150% 이상 200%미만", "45"),
        ("100% 이상 150%미만", "40"),
        ("100% 미만", "35"),
    ]
    assert [str(tier.lower_ratio) for tier in performance.tiers] == ["2", "1.5", "1", "None"]
    assert [str(tier.upper_ratio) for tier in performance.tiers] == ["None", "2", "1.5", "1"]
    management = items["경영상태"]
    assert str(management.max_score) == "50"
    assert [(tier.label, str(tier.score)) for tier in management.tiers] == [
        ("A- 이상", "50"),
        ("BBB+ ~ BBB-", "45"),
        ("BB+ ~ BB-", "40"),
        ("B+ ~ B-", "35"),
        ("CCC+ 이하", "30"),
    ]
    assert len(rule.disqualification_items) == 5
    assert "4대 사회보험료 완납" in rule.disqualification_items


def test_non_price_scores_follow_source_rows() -> None:
    """이행실적 배수와 신용평가등급을 기준표 행 그대로 채점한다."""
    from src.app.services.evaluation_min_price_qualification import (
        credit_grade_score,
        performance_ratio_score,
    )

    items = {item.item: item for item in _rule().non_price_items}
    performance = items["이행실적"]
    assert str(performance_ratio_score(performance, Decimal("2.5")).score) == "50"
    assert str(performance_ratio_score(performance, Decimal("2")).score) == "50"
    assert str(performance_ratio_score(performance, Decimal("1.7")).score) == "45"
    assert str(performance_ratio_score(performance, Decimal("1.2")).score) == "40"
    assert str(performance_ratio_score(performance, Decimal("0.9")).score) == "35"
    management = items["경영상태"]
    assert str(credit_grade_score(management, "A-").score) == "50"
    assert str(credit_grade_score(management, "A+").score) == "50"
    assert str(credit_grade_score(management, "BBB").score) == "45"
    assert str(credit_grade_score(management, "BB+").score) == "40"
    assert str(credit_grade_score(management, "B").score) == "35"
    assert str(credit_grade_score(management, "CCC+").score) == "30"


def test_pass_line_is_non_price_85_without_price_score() -> None:
    """비가격 85점은 통과, 80점은 탈락이며 신인도 부적격이면 탈락한다."""
    from src.app.services.evaluation_min_price_qualification import (
        evaluate_min_price_qualification,
    )

    rule = _rule()
    passed = evaluate_min_price_qualification(
        rule,
        item_scores={"이행실적": Decimal("40"), "경영상태": Decimal("45")},
    )
    assert passed.price_score_absent is True
    assert str(passed.non_price_total) == "85"
    assert str(passed.pass_threshold) == "85"
    assert passed.passed is True
    assert "가격 평점 없음" in passed.summary
    assert "예정가격 이하 최저가" in passed.summary

    dropped = evaluate_min_price_qualification(
        rule,
        item_scores={"이행실적": Decimal("40"), "경영상태": Decimal("40")},
    )
    assert str(dropped.non_price_total) == "80"
    assert dropped.passed is False

    disqualified = evaluate_min_price_qualification(
        rule,
        item_scores={"이행실적": Decimal("40"), "경영상태": Decimal("45")},
        disqualifications={"4대 사회보험료 완납": True},
    )
    assert disqualified.passed is False
    assert disqualified.disqualifications == ("4대 사회보험료 완납",)
    assert "신인도 부적격" in disqualified.summary


def test_pass_line_from_ratio_and_grade_inputs() -> None:
    """실적 합계·예정가격·신용평가등급만으로도 기준표 행 점수와 통과 여부를 낸다."""
    from src.app.services.evaluation_min_price_qualification import (
        evaluate_min_price_qualification,
    )

    qualified = evaluate_min_price_qualification(
        _rule(),
        performance_total=Decimal("120000000"),
        estimated_price=Decimal("100000000"),
        credit_grade="BBB+",
    )
    assert {score.item: str(score.score) for score in qualified.items} == {
        "이행실적": "40",
        "경영상태": "45",
    }
    assert qualified.passed is True

    short = evaluate_min_price_qualification(
        _rule(),
        performance_total=Decimal("90000000"),
        estimated_price=Decimal("100000000"),
        credit_grade="BB",
    )
    assert {score.item: str(score.score) for score in short.items} == {
        "이행실적": "35",
        "경영상태": "40",
    }
    assert short.passed is False


def test_price_absent_rule_cannot_declare_price_formula() -> None:
    """가격 평점이 없는 규칙에 가격 배점한도·평점계수를 끼워 넣으면 선언이 거부된다."""
    import pytest

    from src.app.services.evaluation_rules_core import EvaluationRule

    with pytest.raises(ValueError, match="입찰가격 배점"):
        EvaluationRule(
            rule_id="SERVC_INST_TEST_PRICE_ABSENT",
            service_type="CLEANING_SECURITY",
            table_name="시험 기준표",
            description="시험",
            effective_date="2026-12-09",
            source="시험",
            patterns=("시험",),
            lwlt_rate=None,
            max_price_score=Decimal("50"),
            multiplier=Decimal("10"),
            pass_threshold=Decimal("85"),
            price_score_absent=True,
            non_price_items=_rule().non_price_items,
        )


def test_api_inputs_block_with_min_price_code_and_announcement_lwlt() -> None:
    """API 공통 입력이 가격 평점 없는 규칙을 만나면 원문 판정 방식만 남기고 멈춘다."""
    from types import SimpleNamespace

    from src.app.api.v1.evaluations import _resolve_evaluation_inputs
    from src.app.schemas.evaluations import QualificationInput

    raw_data = {
        "bidNtceDt": "2026-12-09 10:00:00",
        "sucsfbidMthdNm": "적격심사제-관리규정외 수기심사(총점입력)",
        "sucsfbidLwltRate": "89.6",
        "presmptPrce": "200000000",
        "bidNtceNm": "2027년도 등촌동 사옥 청소 용역",
    }
    bid = SimpleNamespace(
        category="Servc",
        raw_data=raw_data,
        dminstt_nm="한국해운조합",
        cntrct_mthd_nm=None,
    )
    inputs = _resolve_evaluation_inputs(
        bid=bid,
        qualification=QualificationInput(),
        raw_data=raw_data,
        institution=None,
        institution_regime=None,
        estimated_price=None,
        estimated_price_source="announcement",
        method_reclass="qualification",
        method_reclass_rule_key=KSS_RULE_ID,
    )
    assert inputs.is_blocked is True
    assert inputs.block_code == "MIN_PRICE_QUALIFICATION_NO_PRICE_SCORE"
    assert inputs.rule is not None
    assert inputs.rule.rule_id == KSS_RULE_ID
    assert str(inputs.effective_lwlt) == "89.6"
    message = inputs.block_message or ""
    assert "이 공고는 입찰가격 점수가 없는 최저가 적격심사입니다" in message
    assert "투찰률 추천을 하지 않는 이유" in message
    warnings = inputs.rule_result.warnings if inputs.rule_result is not None else []
    assert any("적격심사 기준표(안)" in warning for warning in warnings)


def test_screen_message_is_seven_lines_with_item_breaks() -> None:
    """화면·API 안내 문구는 항목별 7줄로 나뉘고 빈 줄이 없다."""
    from decimal import Decimal

    from src.app.services.evaluation_min_price_qualification import (
        min_price_qualification_message,
    )

    message = min_price_qualification_message(_rule(), Decimal("89.6"))
    lines = message.split("\n")
    assert len(lines) == 7
    assert all(line.strip() for line in lines)
    assert _rule().table_name in lines[0]


def test_screen_message_hides_internal_field_names() -> None:
    """안내 문구에 내부 필드명·수집 경로 이름이 남지 않는다."""
    from decimal import Decimal

    from src.app.services.evaluation_min_price_qualification import (
        min_price_qualification_message,
    )

    rule = _rule()
    for lwlt_rate in (Decimal("89.6"), None):
        message = min_price_qualification_message(rule, lwlt_rate)
        for internal_name in ("sucsfbidLwltRate", "API", "rule_key", "price_score_absent"):
            assert internal_name not in message
    # 하한율이 있으면 값만 문장에 남고, 없으면 값을 만들지 않는다.
    assert "89.6%" in min_price_qualification_message(rule, Decimal("89.6"))
    assert "89.6" not in min_price_qualification_message(rule, None)


def test_screen_message_matches_approved_seven_lines() -> None:
    """화면·API 안내 문구는 승인된 7줄과 값 자리만 채운 결과가 글자 그대로 같다."""
    from decimal import Decimal

    from src.app.services.evaluation_min_price_qualification import (
        min_price_qualification_lines,
    )

    def _num(value: Decimal) -> str:
        return format(value.normalize(), "f")

    rule = _rule()
    spans = " + ".join(
        f"{item.item} {_num(item.max_score)}점"
        f"(구간별 {_num(min(tier.score for tier in item.tiers))}~"
        f"{_num(max(tier.score for tier in item.tiers))}점)"
        for item in rule.non_price_items
    )
    total = _num(sum((item.max_score for item in rule.non_price_items), Decimal("0")))
    approved = (
        f"이 공고는 입찰가격 점수가 없는 최저가 적격심사입니다({rule.table_name}).",
        "낙찰자 결정: 예정가격 이하로 입찰한 업체 중 가장 낮은 가격을 써낸 업체부터 차례로 "
        f"적격심사를 합니다. 신인도에서 부적격 사유가 없고 종합평점이 "
        f"{_num(rule.pass_threshold)}점 이상이면 그 업체가 낙찰자가 됩니다.",
        "입찰가격 점수가 없다는 뜻: 일반 적격심사는 입찰가격을 점수(입찰가격 평점)로 바꿔 "
        "다른 점수와 더하지만, 이 기준은 입찰가격 점수와 산식이 없습니다. 입찰가격은 점수가 "
        "아니라 심사 순서를 정하는 데만 쓰입니다.",
        f"평가 항목: {spans} = {total}점, 신인도는 적격·부적격만 봅니다.",
        "투찰률 추천을 하지 않는 이유: 투찰률을 거꾸로 계산할 가격 산식이 없어, 이 화면은 "
        "추천 투찰률과 예상 점수를 계산하지 않습니다.",
        "낙찰하한율: 나라장터 공고에 표시된 89.6%를 참고로 보여 드립니다. "
        "이 기관 기준에는 낙찰하한율이 따로 정해져 있지 않습니다.",
        "유의 사항: 직접노무비와 법정 보험료는 깎을 수 없어 계약금액에 그대로 반영됩니다.",
    )
    assert min_price_qualification_lines(rule, Decimal("89.6")) == approved


def test_screen_message_numbers_come_from_rule_values() -> None:
    """항목 이름·배점·구간·통과점수는 규칙 값에서 만들고 하드코딩하지 않는다."""
    from dataclasses import replace
    from decimal import Decimal

    from src.app.services.evaluation_min_price_qualification import (
        min_price_qualification_lines,
    )

    rule = _rule()
    changed_items = tuple(
        replace(
            item,
            max_score=item.max_score + Decimal("5"),
            tiers=tuple(replace(tier, score=tier.score + Decimal("1")) for tier in item.tiers),
        )
        for item in rule.non_price_items
    )
    changed_rule = replace(rule, non_price_items=changed_items, pass_threshold=Decimal("90"))
    changed_lines = min_price_qualification_lines(changed_rule, Decimal("88"))
    assert "종합평점이 90점 이상이면" in changed_lines[1]
    for item in changed_rule.non_price_items:
        bottom = min(tier.score for tier in item.tiers)
        top = max(tier.score for tier in item.tiers)
        assert f"{item.item} {item.max_score}점(구간별 {bottom}~{top}점)" in changed_lines[3]
    total = sum((item.max_score for item in changed_rule.non_price_items), Decimal("0"))
    assert f"= {total}점" in changed_lines[3]
    assert "88%" in changed_lines[5]
    # 신인도 세부 항목은 승인 문구에 나열하지 않는다.
    for disqualification in rule.disqualification_items:
        assert disqualification not in "\n".join(changed_lines)


def test_screen_message_keeps_six_lines_when_lwlt_is_missing() -> None:
    """하한율 유무와 상관없이 6줄만 달라지고 나머지 6줄은 같다."""
    from decimal import Decimal

    from src.app.services.evaluation_min_price_qualification import (
        min_price_qualification_lines,
    )

    rule = _rule()
    announced = min_price_qualification_lines(rule, Decimal("89.6"))
    missing = min_price_qualification_lines(rule, None)
    assert len(announced) == 7
    assert len(missing) == 7
    assert announced[:5] == missing[:5]
    assert announced[5] != missing[5]
    assert announced[6] == missing[6]
    assert "표시된 89.6%를 참고로 보여 드립니다" in announced[5]
    assert "표시된 값이 없고" in missing[5]
    assert "89.6" not in "\n".join(missing)
    assert announced[6].startswith("유의 사항: 직접노무비")


# 판정에 쓰는 price_score_absent·non_price_items·disqualification_items·award_basis 는
# EvaluationRule 에서 repr=False 입니다. 그래서 규칙 상수의 repr 을 해시하는 규칙표 지문
# (tests/test_evaluation_rules_split_invariance.py)에는 이 값들이 드러나지 않습니다.
# 아래 지문은 dataclasses.fields 전체를 이름과 값으로 직렬화해 해시하므로, 판정용 필드가
# 바뀌면 시험이 실패합니다. 기존 규칙 지문 기대값은 건드리지 않습니다.
EXPECTED_KSS_RULE_FIELD_FINGERPRINT = "5655c85bd3cdbdf7"
EXPECTED_KSS_JUDGING_FIELDS_FINGERPRINT = "8332a45b8222bb52"

# 이 규칙의 통과·탈락과 API 차단 분기가 실제로 읽는 필드입니다.
_JUDGING_FIELDS = ("price_score_absent", "non_price_items")


def _field_payload(value: object) -> str:
    """dataclass 필드를 repr=False 까지 포함해 이름=값 문자열로 직렬화합니다."""
    import dataclasses

    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        rows = "; ".join(
            f"{dataclass_field.name}={_field_payload(getattr(value, dataclass_field.name))}"
            for dataclass_field in dataclasses.fields(value)
        )
        return f"{type(value).__name__}({rows})"
    if isinstance(value, tuple):
        return "(" + ", ".join(_field_payload(item) for item in value) + ")"
    return repr(value)


def _field_fingerprint(payload: str) -> str:
    import hashlib

    return hashlib.sha256(payload.encode()).hexdigest()[:16]


def test_kss_rule_all_dataclass_fields_fingerprint_is_pinned() -> None:
    """KSS 규칙은 repr 에서 빠진 필드까지 값이 바뀌면 지문이 달라진다."""
    import dataclasses

    rule = _rule()
    payload = _field_payload(rule)
    field_names = {dataclass_field.name for dataclass_field in dataclasses.fields(rule)}
    serialized_names = {
        dataclass_field.name
        for dataclass_field in dataclasses.fields(rule)
        if f"{dataclass_field.name}=" in payload
    }
    assert serialized_names == field_names
    # repr=False 로 빠진 판정용 필드도 지문 입력에 실제로 들어 있어야 합니다.
    assert "price_score_absent=True" in payload
    assert "NonPriceItem(item='이행실적'" in payload
    assert "NonPriceItem(item='경영상태'" in payload
    actual = _field_fingerprint(payload)
    assert actual == EXPECTED_KSS_RULE_FIELD_FINGERPRINT, (
        "KSS 규칙 필드 값이 바뀌었습니다. 변경이 의도라면 지문 기대값과 "
        f"docs/analysis/core4_kss_rule_20261214.md 를 함께 갱신하세요: {actual}"
    )


def test_kss_rule_judging_fields_fingerprint_is_pinned() -> None:
    """판정에 쓰는 price_score_absent·non_price_items 값이 바뀌면 실패한다."""
    rule = _rule()
    payload = "|".join(f"{name}={_field_payload(getattr(rule, name))}" for name in _JUDGING_FIELDS)
    assert "price_score_absent=True" in payload
    assert "item='이행실적'" in payload
    assert "item='경영상태'" in payload
    actual = _field_fingerprint(payload)
    assert actual == EXPECTED_KSS_JUDGING_FIELDS_FINGERPRINT, (
        "KSS 규칙 판정용 필드 값이 바뀌었습니다. 변경이 의도라면 지문 기대값과 "
        f"docs/analysis/core4_kss_rule_20261214.md 를 함께 갱신하세요: {actual}"
    )
