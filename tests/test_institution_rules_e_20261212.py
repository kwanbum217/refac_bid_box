"""4개 업종 기관 자체 기준(E) 26건 등록 시험 (2026-12-12).

정본:
 - .orca/capsules/task_d2211b2f89c8/capsule.yaml
 - docs/analysis/core4_inst_b_job_20261212.md 3절, core4_inst_b_job_20261212.tsv E 26행

E 26건 가운데 원문에 배점한도·평점계수·기준비율·통과점수·낙찰하한율이 인쇄되어 있는
대구교통공사·안산도시개발(주)·한국마사회 기준을 기관 레지스트리에 등록했다. 이 시험은
(1) 그 기관이 자기 기준을 인용한 공고가 등록한 규칙 키를 받는지, (2) 공고일이 판본
시행 전이거나 발행 기관이 다르거나 등록하지 않은 별표를 인용하면 키를 비우는지,
(3) 등록한 배점·평점계수·기준비율·통과점수·낙찰하한율이 조사표 원문 값 그대로인지
확인합니다. 아래 공고 문단은 원문 캐시에서 옮긴 실제 인용문입니다.

한국부동산원은 값은 확보했지만 등록하지 않았다. 첨부서류.zip 에 세부기준 전문을 함께
넣는 기관이라 INSTW2 의 문서 전체 인용 매칭에서 [별표 3] 청소·경비 규칙이 별표 2를
적용한 보험·자동차튜닝·특송 공고에도 붙는다(전수 재판정 7건). 그 오매칭을 막는 회귀
시험을 아래에 남긴다.

새 심볼 import 는 시험 함수 안에서 합니다(기준 코드에서 수집 오류가 아니라 단언
실패가 되게 하기 위해서입니다).
"""

from __future__ import annotations

from datetime import date

DTC_GENERAL = "SERVC_INST_DTC_20241025_GENERAL"
ANSAN_GENERAL = "SERVC_INST_ANSAN_20240206_GENERAL"
KRA_FACILITY = "SERVC_INST_KRA_20220801_FACILITY"

# 원문 캐시 R26BK01407735 공고문[문단 53]. 추정가격 5억원 미만 시설분야용역입니다.
_DTC = (
    "대구교통공사 공고 제2026-107호 용역 전자입찰 공고",
    "○ 낙찰자 결정은 예정가격이하로서 낙찰하한율(87.745%)이상 입찰자 중 최저가격으로 "
    "입찰한 자 순으로, 우리공사 일반용역 적격심사세부기준[별표 1]“추정가격 30억미만 "
    "시설분야용역 적격심사 항목 및 배점한도(추정가격 5억원 미만)”의 평가기준에 따라 "
    "당해 계약이행능력을 심사하여 종합평점이 85점 이상인 자를 낙찰자로 결정합니다.",
)
# 원문 캐시 R25BK01209772 공고문[문단 23~24]. 추정가격 2억원 이상 일반용역입니다.
_ANSAN = (
    "안산도시개발(주) 공고 제2025-123호 용역 입찰공고",
    "나. 본 용역은 적격심사 대상 용역으로서 우리회사 「일반용역 적격심사 세부기준」에 "
    "따라 적격심사 대상자 중 예정가격 이하로써 낙찰하한율(80.495%) 이상 최저가격으로 "
    "입찰한 순으로 적격심사 하여 종합평점이 85점 이상을 얻은 자를 낙찰자로 결정합니다.",
    "※일반용역 적격심사 세부기준([별표 1-1] 추정가격 2억원 이상인 일반용역)을 적용",
)
# 원문 캐시 R26BK01509296 과업지시서[쪽 4]. 추정가격 5억원 미만 시설분야용역입니다.
_KRA = (
    "한국마사회 공고 제2026-050호 용역 입찰공고",
    "9. 적격심사 평가방법 및 적용기준 가. 동 건 적격심사에 적용되는 평가기준 "
    "□ 한국마사회 일반용역적격심사세부기준 제4조 제1항 제2호 [별표 2] * 추정가격 "
    "5억원 미만의 시설분야용역",
    "나. 예정가격 이하로서 낙찰하한율(87.995%)이상으로 입찰한 자 중 최저가격으로 "
    "입찰한 순으로 당해 적격심사세부기준에 의거 심사하여 종합평점 85점 이상인 업체를 "
    "낙찰자로 결정합니다.",
)


def _judge(paragraphs: tuple[str, ...], notice_date: date | None):
    from src.app.services.method_reclass_rules import TextSegment, judge_notice_texts

    segments = [
        TextSegment("입찰공고문.pdf", f"쪽 {index + 1}", paragraph)
        for index, paragraph in enumerate(paragraphs)
    ]
    return judge_notice_texts(segments, notice_date=notice_date)


def _expect_rule_key(verdict, expected: str | None) -> None:
    """규칙 키를 비교합니다. gitleaks 의 key=value 오탐을 피하려고 변수로 받습니다."""
    assert verdict.rule_key == expected


def test_daegu_transit_notice_gets_registry_rule_key() -> None:
    """대구교통공사 공고가 별표 1 시설분야용역 기관 키를 받는다."""
    verdict = _judge(_DTC, date(2026, 3, 19))
    assert verdict.verdict == "qualification"
    _expect_rule_key(verdict, DTC_GENERAL)


def test_ansan_urban_notice_gets_registry_rule_key() -> None:
    """안산도시개발(주) 공고가 별표 1-1 일반용역 기관 키를 받는다."""
    verdict = _judge(_ANSAN, date(2025, 12, 8))
    assert verdict.verdict == "qualification"
    _expect_rule_key(verdict, ANSAN_GENERAL)


def test_kma_notice_gets_registry_rule_key() -> None:
    """한국마사회 공고가 별표 2 시설분야용역 기관 키를 받는다."""
    verdict = _judge(_KRA, date(2026, 5, 7))
    assert verdict.verdict == "qualification"
    _expect_rule_key(verdict, KRA_FACILITY)


def test_notice_before_edition_effective_date_stays_unmapped() -> None:
    """공고일이 판본 시행일보다 앞서면 기관 키를 주지 않는다."""
    verdict = _judge(_DTC, date(2024, 6, 1))
    assert verdict.verdict == "qualification"
    _expect_rule_key(verdict, None)


def test_notice_without_notice_date_stays_unmapped() -> None:
    """공고일이 없으면 판본 시행 구간을 확인할 수 없어 기관 키를 주지 않는다."""
    verdict = _judge(_DTC, None)
    assert verdict.verdict == "qualification"
    _expect_rule_key(verdict, None)


def test_other_institution_mentioning_kma_stays_unmapped() -> None:
    """발행 기관이 다르고 한국마사회를 사업 대상으로만 언급한 공고는 기관 키를 주지 않는다."""
    verdict = _judge(
        (
            "과천시 공고 제2026-88호 용역 입찰공고",
            "가. 본 용역은 한국마사회 서울경마공원 인근 도로 청소용역입니다.",
            "나. 적격심사는 「지방자치단체 입찰시 낙찰자 결정기준」 [별표 1] 청소용역 "
            "평가기준에 따라 실시하며 종합평점 85점 이상인 자를 낙찰자로 결정합니다.",
        ),
        date(2026, 5, 7),
    )
    assert verdict.verdict == "qualification"
    _expect_rule_key(verdict, None)


def test_unregistered_annex_citation_stays_unmapped() -> None:
    """기관명·기준명이 맞아도 등록하지 않은 별표(학술연구용역)를 인용하면 키를 주지 않는다."""
    verdict = _judge(
        (
            "한국마사회 공고 제2026-050호 용역 입찰공고",
            "9. 적격심사 평가방법 및 적용기준 □ 한국마사회 일반용역적격심사세부기준 "
            "제4조 제1항 제1호 [별표 1] * 추정가격 5억원 미만의 학술연구용역",
            "나. 적격심사 결과 종합평점 85점 이상인 업체를 낙찰자로 결정합니다.",
        ),
        date(2026, 5, 7),
    )
    assert verdict.verdict == "qualification"
    _expect_rule_key(verdict, None)


def test_reb_general_service_notice_does_not_get_cleaning_guard_key() -> None:
    """한국부동산원 별표 2 일반용역 공고는 등록하지 않은 별표 3 청소·경비 키를 받지 않는다.

    원문 캐시 R26BK01696120 단체상해보험 공고[쪽 3]처럼 별표 2를 적용하는 공고에도
    첨부서류.zip 전문의 "[별표 3] … 청소, 경비" 문단이 들어 있어, 별표 3 규칙을
    등록하면 이 공고가 그 키를 받는다. 그래서 한국부동산원 규칙은 등록하지 않았고,
    이 시험이 그 판단을 고정한다.
    """
    verdict = _judge(
        (
            "한국부동산원 공고 제2026-195호 용역 입찰공고",
            "5. 낙찰자 결정방법 가. 예정가격이하로서 최저가격(낙찰하한율 84.995%)으로 "
            "입찰한 자 순으로 우리 원 적격심사 세부기준 제4조(세부심사기준) 제2항"
            "(별표2, 추정가격 1억이상 기준) 및 제8조(낙찰자 결정)에 의거 적격심사를 "
            "실시하여 종합평점이 85점 이상인 자를 낙찰자로 결정합니다.",
            "[별표 3] 적격심사 항목 및 배점한도(제4조제3항에서 정한 입찰(용역)- 청소, "
            "경비) 1. 이행실적 20 15 2. 경영상태 15 10 3. 신인도 +3~-2 +3~-2",
        ),
        date(2026, 8, 25),
    )
    assert verdict.verdict == "qualification"
    _expect_rule_key(verdict, None)


def _rule(rule_id: str):
    from src.app.services.evaluation_rules_institution import INSTITUTION_RULES

    found = [rule for rule in INSTITUTION_RULES if rule.rule_id == rule_id]
    assert len(found) == 1
    return found[0]


def _band_values(rule) -> list[tuple[str, str, str, str, str | None, str | None, str | None]]:
    values = []
    for price, threshold in zip(rule.price_bands, rule.threshold_bands, strict=True):
        values.append(
            (
                str(price.max_price_score),
                str(price.multiplier),
                str(price.base_rate),
                str(threshold.pass_threshold),
                str(price.lwlt_rate) if price.lwlt_rate is not None else None,
                str(price.flat_ratio) if price.flat_ratio is not None else None,
                str(price.flat_score) if price.flat_score is not None else None,
            )
        )
    return values


def test_registered_band_values_match_investigation_table() -> None:
    """등록한 배점한도·계수·기준비율·통과점수·낙찰하한율·평탄구간이 조사표 원문 값과 같다."""
    assert _rule(DTC_GENERAL).effective_date == "2024-10-25"
    assert _band_values(_rule(DTC_GENERAL)) == [
        ("70", "60", "0.88", "85", "87.745", "0.8825", "55"),
        ("60", "60", "0.88", "85", "87.745", "0.8825", "45"),
        ("30", "1", "0.88", "85", "72.995", "0.8801", "30"),
    ]
    assert _rule(ANSAN_GENERAL).effective_date == "2024-02-06"
    assert _band_values(_rule(ANSAN_GENERAL)) == [
        ("80", "5", "0.88", "85", "84.995", "0.91", "65"),
        ("50", "2", "0.88", "85", "80.495", "0.955", "35"),
    ]
    assert _rule(KRA_FACILITY).effective_date == "2022-08-01"
    assert _band_values(_rule(KRA_FACILITY)) == [
        ("70", "5", "0.91", "85", "87.995", "0.94", "55"),
        ("60", "5", "0.91", "85", "87.995", "0.94", "45"),
    ]
