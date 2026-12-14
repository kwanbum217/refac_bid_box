"""한국공항공사 지침 제777호 [별표 2] 시설분야용역 5억원 미만 판본 등록 시험 (2026-12-14).

정본:
 - .orca/capsules/task_ec09fdc0bdf2/capsule.yaml
 - docs/analysis/core4_inst_source_20261214.md 5.2·5.3절 (지침 제777호 [별표 2] 원문 값)
 - docs/analysis/core4_kac_777_rule_20261214.md (등록 값·판정 범위·회귀)
 - docs/analysis/core4_last22_20261214.md 5.4·5.5절 (대상 공고와 키 자리)

지침 제777호(2026-02-27 개정, 부칙 "2026년 3월 2일 이후 입찰공고하는 적격심사 대상
용역부터 적용")의 [별표 2] 시설분야용역 추정가격 5억원 미만 열을 기관 규칙 판본
(SERVC_INST_KAC_20260302_FACILITY)으로 등록하고, 대상 공고 R26BK01392260_000
(한국공항공사 김해공항, 공고일 2026-03-13)이 그 키를 받는지 확인합니다. 공고 첨부는
기관명·판본 번호를 인쇄하지 않은 발췌본이므로, 판정은 인쇄 배점·산식·통과점수·낙찰하한율이
규칙 구간 값과 모두 같고 후보가 하나로 남을 때만 키를 냅니다. 값 지문은 기관을 가리지
못하므로, 공고문 표지의 발주기관·수요기관 표기(한국공항공사 김해공항)가 함께 있어야 하며
표기가 없거나 타기관인 발췌본은 키를 받지 않습니다(2026-12-14 리뷰 결함 보완).

새 심볼 import 는 시험 함수 안에서 합니다(기준 코드에서 수집 오류가 아니라 단언 실패가
되게 하기 위해서입니다). 아래 문단은 원문 추출본에서 옮긴 실제 인용문입니다.
"""

from __future__ import annotations

from datetime import date

KAC_777_FACILITY = "SERVC_INST_KAC_20260302_FACILITY"

_NOTICE_FILE = (
    "입찰공고 제2026-47호(김해공항 직원 휴게시설 및 근무시설 위탁관리(시설관리ㆍ미화)용역).pdf"
)
_CRITERIA_FILE = (
    "적격심사 세부기준표(김해공항 직원 휴게시설 및 근무시설 위탁관리(시설관리ㆍ미화)용역).pdf"
)
# 원문 캐시 R26BK01392260 공고문[쪽 1] 표지의 발주기관·수요기관 표기입니다.
_INSTITUTION_LINE = "공고기관 한국공항공사 김해공항 수요기관 한국공항공사 김해공항"
# 원문 캐시 R26BK01392260 공고문[쪽 4]과 첨부 적격심사 세부기준표[쪽 2]입니다.
_KIMHAE = (
    (_NOTICE_FILE, "쪽 1", _INSTITUTION_LINE),
    (
        _NOTICE_FILE,
        "쪽 4",
        "예정가격 이하로서 낙찰하한율(87.995%) 이상 최저가격으로 입찰한 자 순으로 붙임 "
        "“적격심사 세부기준”에 의거 심사하여 종합평점이 85점 이상인 업체를 낙찰자로 결정",
    ),
    (
        _CRITERIA_FILE,
        "쪽 2",
        "Ⅰ. 심사항목 및 배점한도 1.경영상태 20 근로조건 이행계획의 적정성 10 Ⅲ.입찰가격 70 "  # noqa: RUF001
        "합 계 100 [별표 1] 신용평가등급 [별표 2] 신인도 [별표 3] 근로조건 이행계획 "
        "3. 입찰가격 평가(70점) 평점(점) = 배점한도 - 5 × (91/100 - 입찰가격/예정가격) × 100 "  # noqa: RUF001
        "(단, 입찰가격이 예정가격 이하로서 예정가격의 94% 이상인 경우에는 입찰가격이 "
        "예정가격의 94%인 경우의 점수로 평가) - 최저평점은 2점으로 함.",
    ),
)
# 표지 기관 표기가 빠진 발췌본입니다. 값 지문만으로는 기관을 가릴 수 없습니다.
_EXCERPT_WITHOUT_MARKER = tuple(segment for segment in _KIMHAE if segment[2] != _INSTITUTION_LINE)
# 같은 값 지문을 인쇄한 타기관 공고입니다(발주기관·수요기관은 한국서부발전).
_OTHER_INSTITUTION_LINE = "공고기관 한국서부발전 주식회사 수요기관 한국서부발전 주식회사"


def _judge(segments: tuple[tuple[str, str, str], ...], notice_date: date | None):
    from src.app.services.method_reclass_rules import TextSegment, judge_notice_texts

    prepared = [TextSegment(file_name, location, text) for file_name, location, text in segments]
    return judge_notice_texts(prepared, notice_date=notice_date)


def _expect_rule_key(verdict, expected: str | None) -> None:
    """규칙 키를 비교합니다. gitleaks 의 key=value 오탐을 피하려고 변수로 받습니다."""
    assert verdict.rule_key == expected


def test_kimhae_notice_gets_777_facility_key() -> None:
    """R26BK01392260_000 이 2026-03-02 판 시설분야 5억원 미만 규칙 키를 받는다."""
    verdict = _judge(_KIMHAE, date(2026, 3, 13))
    assert verdict.verdict == "qualification"
    _expect_rule_key(verdict, KAC_777_FACILITY)


def test_notice_before_edition_stays_unmapped() -> None:
    """공고일이 부칙 시행일(2026-03-02)보다 앞서면 이 판본의 키를 주지 않는다."""
    verdict = _judge(_KIMHAE, date(2026, 3, 1))
    assert verdict.verdict == "qualification"
    _expect_rule_key(verdict, None)


def test_notice_after_superseded_date_stays_unmapped() -> None:
    """다음 판(2026-08-14) 시행일 이후 공고는 이 구판 규칙으로 판정하지 않는다."""
    verdict = _judge(_KIMHAE, date(2026, 8, 14))
    assert verdict.verdict == "qualification"
    _expect_rule_key(verdict, None)


def test_notice_without_printed_band_values_stays_unmapped() -> None:
    """배점한도 표·가격 산식이 인쇄되지 않은 문서는 값 대조 근거가 없어 키를 주지 않는다."""
    only_decision = (_KIMHAE[0], _KIMHAE[1])
    verdict = _judge(only_decision, date(2026, 3, 13))
    assert verdict.verdict == "qualification"
    _expect_rule_key(verdict, None)


def test_excerpt_without_institution_marker_stays_unmapped() -> None:
    """발주기관·수요기관 표기가 없는 발췌본은 값 지문이 같아도 키를 주지 않는다."""
    verdict = _judge(_EXCERPT_WITHOUT_MARKER, date(2026, 3, 13))
    assert verdict.verdict == "qualification"
    _expect_rule_key(verdict, None)


def test_other_institution_excerpt_with_same_fingerprint_stays_unmapped() -> None:
    """같은 값 지문을 인쇄한 타기관 발췌본 공고는 공항공사 키를 받지 않는다."""
    body = " ".join((_OTHER_INSTITUTION_LINE, _KIMHAE[1][2], _KIMHAE[2][2]))
    verdict = _judge(((_NOTICE_FILE, "쪽 1", body),), date(2026, 4, 1))
    assert verdict.verdict == "qualification"
    _expect_rule_key(verdict, None)


def test_named_standard_citation_is_not_taken_as_unnamed_source() -> None:
    """기관명을 붙인 기준 인용(다른 기관 기준)은 발췌본 인용 경로로 이 키를 받지 않는다."""
    body = (
        "「한국환경공단 일반용역 적격심사 세부기준」 제5조 제1항 제2호 [별표2] 시설분야 "
        "추정가격 5억원 미만에 따라 종합평점 85점 이상인 자를 낙찰자로 결정한다. "
        "낙찰하한율은 87.995% 이다. 경영상태 20 근로조건 이행계획의 적정성 10 입찰가격 70 "
        "합 계 100 평점(점) = 배점한도 - 5 × (91/100 - 입찰가격/예정가격) × 100 "  # noqa: RUF001
        "예정가격의 94% 이상인 경우에는 94%인 경우의 점수로 평가한다."
    )
    verdict = _judge((("공고문.hwp", "문단 9", body),), date(2026, 1, 30))
    assert verdict.verdict == "qualification"
    assert verdict.rule_key != KAC_777_FACILITY


def _rule():
    from src.app.services import evaluation_rules_institution as registry

    # 기관 규칙 선택과 화면 기준 이름 조회가 보는 벌입니다.
    found = [
        rule
        for rule in registry.QUALIFICATION_STANDARD_INSTITUTION_RULES
        if rule.rule_id == KAC_777_FACILITY
    ]
    assert len(found) == 1
    # 기관 인용 기준 벌에도 함께 실려 낙찰방법명 없이 인용 문맥으로도 고를 수 있어야 합니다.
    assert KAC_777_FACILITY in {rule.rule_id for rule in registry.CORE4_CITATION_INSTITUTION_RULES}
    return found[0]


def test_registered_band_values_match_source_document() -> None:
    """등록한 배점한도·계수·기준비율·통과점수·평탄 구간·하한율이 원문 값과 같다."""
    rule = _rule()
    assert rule.effective_date == "2026-03-02"
    assert rule.superseded_date == "2026-08-14"
    assert rule.institution_name == "한국공항공사"
    assert rule.institution_code == "B551178"
    assert rule.service_type == "FACILITY"
    assert rule.bare_citation is True
    # 5억원 이상 열을 등록하지 않았으므로 그보다 큰 추정가격은 구간을 고르지 못합니다.
    assert rule.bounded_price_top is True
    band = rule.price_bands[0]
    assert str(band.upper_bound) == "500000000"
    assert str(band.max_price_score) == "70"
    assert str(band.multiplier) == "5"
    assert str(band.base_rate) == "0.91"
    assert str(band.flat_ratio) == "0.94"
    assert str(band.flat_score) == "55"
    assert str(band.lwlt_rate) == "87.995"
    assert str(rule.threshold_bands[0].pass_threshold) == "85"


def test_score_params_follow_registered_band() -> None:
    """추정가격 5억원 미만은 인쇄값으로 계산하고, 5억원 이상은 구간이 없어 비운다."""
    from decimal import Decimal

    from src.app.services.evaluation_rules import resolve_score_params

    rule = _rule()
    under = resolve_score_params(rule, Decimal("300000000"), None, None)
    assert under.max_price_score == Decimal("70")
    assert under.multiplier == Decimal("5")
    assert under.pass_threshold == Decimal("85")
    assert under.base_rate == Decimal("0.91")
    assert under.flat_ratio == Decimal("0.94")
    assert under.flat_score == Decimal("55")
    over = resolve_score_params(rule, Decimal("600000000"), None, None)
    assert over.max_price_score is None
    assert over.pass_threshold is None
