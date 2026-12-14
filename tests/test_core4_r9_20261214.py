"""4개 업종 R 9건 가운데 원문 값이 확정된 계명대학교 기준 등록 시험 (2026-12-14).

정본:
 - .orca/capsules/task_core4_r9_20261214/capsule.yaml
 - docs/analysis/core4_last22_20261214.md 5.3절
 - docs/analysis/core4_r9_20261214.md (등록 값과 원문 인용)

LAST22 조사가 R(기준 지목은 있으나 레지스트리에 기준 없음)로 남긴 9건 가운데 계명대학교 1건을
등록했습니다. 한국해운조합 2건은 기준표에 입찰가격 배점·산식·낙찰하한율·금액 구간·시행일이
인쇄되지 않았고, 주택관리공단 5건은 통과점수와 낙찰하한율이 없는 최고점자 선정 구조입니다.
한국공항공사 1건은 이 작업에서 미등록으로 남겼다가, 지침 제777호 [별표 2] 원문을 확보한
2026-12-14 후속 작업에서 `SERVC_INST_KAC_20260302_FACILITY` 로 등록했습니다
(tests/test_core4_kac_777_20261214.py, docs/analysis/core4_kac_777_rule_20261214.md).
이 시험은 (1) 계명대학교 공고가 등록한 기관 키를 받는지, (2) 공고일이 판본 효력 시작보다
앞서면 키를 주지 않는지, (3) 등록한 배점한도·평점계수·기준비율·통과점수·평탄 구간이 원문
값 그대로인지, (4) 등록하지 않은 두 기관의 지목 문장에 키가 붙지 않는지, (5) 한국공항공사
공고가 등록한 2026-03-02 판 시설분야 키를 받는지 확인합니다.

아래 공고 문단은 원문 추출본에서 옮긴 실제 인용문입니다. 새 심볼 import 는 시험 함수 안에서
합니다(기준 코드에서 수집 오류가 아니라 단언 실패가 되게 하기 위해서입니다).
"""

from __future__ import annotations

from datetime import date

KEIMYUNG_FACILITY = "SERVC_INST_KEIMYUNG_20260109_FACILITY"
# 2026-12-14 후속 작업에서 등록한 한국공항공사 지침 제777호 시설분야 5억원 미만 판본입니다.
KAC_777_FACILITY = "SERVC_INST_KAC_20260302_FACILITY"

_KEIMYUNG_CRITERIA_FILE = "2. 계명대학교 일반용역 적격심사기준(시설분야, 추정가격 5억원 미만).hwp"
# 원문 캐시 R26BK01266300 공고문[쪽 1·2·3]과 첨부 세부기준[문단 5·8·24]입니다.
_KEIMYUNG = (
    (
        "0. 입찰공고문.pdf",
        "쪽 1",
        "제목 [긴급][입찰][POST-BI] 2026년 계명대 기업도약지원센터 청소 용역 첨부파일 "
        "2. 계명대학교 일반용역 적격심사기준(시설분야, 추정가격 5억원 미만).hwp 미리보기 "
        "입찰공고 제B202505219호 [긴급]계명대학교 입찰공고 1. 입찰에 부치는 사항",
    ),
    (
        "0. 입찰공고문.pdf",
        "쪽 2",
        "2. 입찰 및 계약방법: 제한경쟁입찰, 적격심사 낙찰제",
    ),
    (
        "0. 입찰공고문.pdf",
        "쪽 3",
        "6. 낙찰자 결정: 우리 대학교에서 정하는 예정가격(단일예가, 비공개) 이하의 유효한 "
        "입찰로서 최저가격으로 입찰한 자의 순으로 계약이행능력 등을 심사하여 종합평점이 "
        "85점 이상인 최저가 입찰자를 낙찰자로 결정 ※ 단, 낙찰하한율은 예정가격의 "
        "87.995%임",
    ),
    (
        _KEIMYUNG_CRITERIA_FILE,
        "문단 5",
        "① 심사기준은 “별표 1”과 같다.",
    ),
    (
        _KEIMYUNG_CRITERIA_FILE,
        "문단 8",
        "① 최저가 입찰자부터 해당용역수행능력, 근로조건 이행계획의 적정성과 입찰가격의 "
        "평가점수를 합산하여 예상종합평점이 적격통과점수인 85점 이상인 최저가 입찰자를 "
        "적격심사 대상자로 선정한다.",
    ),
    (
        _KEIMYUNG_CRITERIA_FILE,
        "문단 24",
        "① 계약담당직원은 심사결과 종합평점이 85점 이상인 자를 낙찰자로 결정한다.",
    ),
)
# 원문 캐시 R26BK01890920 공고문[문단 44]과 첨부 기준표[쪽 13]입니다.
_HAEWOON = (
    "가. 본 입찰은 총액입찰로서 예정가격 이하 최저가격 입찰자 순으로 적격심사를 실시하여, "
    "신인도 부적격 사유가 없고 종합평점 85점 이상인 자를 낙찰자로 결정한다."
    "(붙임 적격심사 기준표) 2027년도 등촌동 사옥 청소 용역 적격심사 기준표(안) "
    "심사항목 배점 평가기준 평점 ① 이행실적 50 ② 경영상태 50 ③ 신인도 적/부 합 계 100 "
    "부적격 사항 없이 종합평점 85점 이상인 자를 낙찰자로 결정"
)
# 원문 캐시 R26BK01294956 계약서 및 지침서[문단 15]입니다.
_HOUSING = (
    "「주택관리업자 및 사업자 선정지침」(국토교통부고시 제2024-196호, 2024.04.11.) "
    "[별표 6] 및 당사의 적격심사 세부기준에 따라 제출된 서류(적격심사 서류 포함)를 심사하여 "
    "적격업체를 낙찰자로 선정"
)
# 원문 캐시 R26BK01392260 공고문[쪽 1] 표지(발주기관·수요기관 표기)와 공고문[쪽 4]·첨부
# 기준표[쪽 2]입니다. 발췌본 인용 경로는 기관 표기가 있어야 키를 내므로 표지 줄을 함께 싣습니다.
_KAC = (
    "공고기관 한국공항공사 김해공항 수요기관 한국공항공사 김해공항 "
    "예정가격 이하로서 낙찰하한율(87.995%) 이상 최저가격으로 입찰한 자 순으로 붙임 "
    "“적격심사 세부기준”에 의거 심사하여 종합평점이 85점 이상인 업체를 낙찰자로 결정 "
    "적격심사 세부기준 Ⅰ. 심사항목 및 배점한도 1.경영상태 20 근로조건 이행계획의 적정성 "  # noqa: RUF001
    "10 Ⅲ.입찰가격 70 합 계 100 "
    "평점(점) = 배점한도 - 5 × (91/100 - 입찰가격/예정가격) × 100 "  # noqa: RUF001
    "(단, 입찰가격이 예정가격 이하로서 예정가격의 94% 이상인 경우에는 입찰가격이 예정가격의 "
    "94%인 경우의 점수로 평가) - 최저평점은 2점으로 함."
)


def _judge(segments: tuple[tuple[str, str, str], ...], notice_date: date | None):
    from src.app.services.method_reclass_rules import TextSegment, judge_notice_texts

    prepared = [TextSegment(file_name, location, text) for file_name, location, text in segments]
    return judge_notice_texts(prepared, notice_date=notice_date)


def _expect_rule_key(verdict, expected: str | None) -> None:
    """규칙 키를 비교합니다. gitleaks 의 key=value 오탐을 피하려고 변수로 받습니다."""
    assert verdict.rule_key == expected


def test_keimyung_notice_gets_registry_rule_key() -> None:
    """계명대학교 공고가 기준 문서 이름과 별표 1 을 인쇄하면 신설 기관 키를 받는다."""
    verdict = _judge(_KEIMYUNG, date(2026, 1, 9))
    assert verdict.verdict == "qualification"
    _expect_rule_key(verdict, KEIMYUNG_FACILITY)


def test_keimyung_notice_before_edition_stays_unmapped() -> None:
    """공고일이 판본 효력 시작(2026-01-09)보다 앞서면 키를 주지 않는다."""
    verdict = _judge(_KEIMYUNG, date(2026, 1, 5))
    assert verdict.verdict == "qualification"
    _expect_rule_key(verdict, None)


def _registry_key(text: str, notice_date: date | None) -> str | None:
    from src.app.services.evaluation_rules_institution import match_institution_registry_rule_key

    return match_institution_registry_rule_key((text,), notice_date=notice_date)


def test_unsupported_institution_standards_stay_unregistered() -> None:
    """기준표 값이 원문에 다 실리지 않은 두 기관은 기준 수준 키를 주지 않는다.

    한국해운조합은 입찰가격 배점·산식·낙찰하한율·금액 구간·시행일이, 주택관리공단은
    통과점수·낙찰하한율이 기준표에 없습니다. 값이 일부 인쇄되어도 규칙 구간을 만들 수 없어
    등록하지 않았고, 그 상태를 고정해 둡니다. 한국공항공사는 2026-12-14 후속 작업에서
    지침 제777호 [별표 2] 원문 근거로 등록했으므로 아래 별도 시험이 확인합니다.
    """
    assert _registry_key(_HAEWOON, date(2026, 12, 9)) is None
    assert _registry_key(_HOUSING, date(2026, 1, 27)) is None


def test_kac_notice_gets_777_facility_key() -> None:
    """한국공항공사 김해공항 공고(R26BK01392260_000)가 2026-03-02 판 키를 받는다."""
    verdict = _judge((("0. 입찰공고문.pdf", "쪽 4", _KAC),), date(2026, 3, 13))
    assert verdict.verdict == "qualification"
    _expect_rule_key(verdict, KAC_777_FACILITY)


def _rule(rule_id: str):
    from src.app.services import evaluation_rules_institution as registry

    # 기관 규칙 선택(_select_institution_rule)과 화면 기준 이름 조회가 보는 벌입니다.
    # 기준 코드에도 있는 이름이라, 등록 전이면 아래 단언에서 길이 0 으로 떨어집니다.
    found = [
        rule
        for rule in registry.QUALIFICATION_STANDARD_INSTITUTION_RULES
        if rule.rule_id == rule_id
    ]
    assert len(found) == 1
    # 4개 업종 인용 기준 전용 벌에도 함께 실려야 합니다.
    assert rule_id in {
        rule.rule_id for rule in getattr(registry, "CORE4_CITATION_INSTITUTION_RULES", ())
    }
    return found[0]


def test_registered_band_values_match_source_document() -> None:
    """등록한 배점한도·계수·기준비율·통과점수·평탄 구간·구간 상한이 원문 값과 같다."""
    rule = _rule(KEIMYUNG_FACILITY)
    assert rule.effective_date == "2026-01-09"
    assert rule.superseded_date is None
    assert rule.lwlt_rate is None
    assert rule.bounded_price_top is True
    band = rule.price_bands[0]
    assert str(band.upper_bound) == "500000000"
    assert str(band.max_price_score) == "70"
    assert str(band.multiplier) == "5"
    assert str(band.base_rate) == "0.91"
    assert str(band.flat_ratio) == "0.94"
    assert str(band.flat_score) == "55"
    assert band.lwlt_rate is None
    assert str(rule.threshold_bands[0].pass_threshold) == "85"
