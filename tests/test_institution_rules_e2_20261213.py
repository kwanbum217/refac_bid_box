"""4개 업종 기관 자체 기준(E) 보류 3건 등록 시험 (2026-12-13).

정본:
 - .orca/capsules/task_institution_rules_e2_20261213/capsule.yaml
 - docs/analysis/core4_inst_b_job_20261212.md 3.1~3.3절, core4_inst_b_job_20261212.tsv
 - 원문 캐시 R26BK01819294(한국부동산원), R26BK01857655(대구애락원), R26BK01270427(우면산)

한국부동산원·재단법인 대구 애락원·우면산인프라웨이(주)는 원문 값을 확보하고도 매칭 구조
때문에 등록을 보류했던 기관이다. 이 시험은 (1) 세 기관이 자기 기준을 인용한 대상 공고가
등록한 규칙 키를 받는지, (2) 첨부 세부기준 전문에 모든 별표가 실려 있어도 공고문 본문이
다른 별표를 인용하면 키를 비우는지, (3) 공고일이 판본 시행 전이거나 발주기관 이름이
기준명 옆에 없으면 키를 비우는지, (4) 등록한 배점한도·평점계수·기준비율·통과점수·
낙찰하한율이 원문 값 그대로인지 확인합니다.

아래 공고 문단은 원문 캐시에서 옮긴 실제 인용문입니다. 새 심볼 import 는 시험 함수 안에서
합니다(기준 코드에서 수집 오류가 아니라 단언 실패가 되게 하기 위해서입니다).
"""

from __future__ import annotations

from datetime import date

REB_CLEANING = "SERVC_INST_REB_20260813_CLEANING_SECURITY"
AERAKWON_SIMPLE_LABOR = "SERVC_INST_AERAKWON_20261126_SIMPLE_LABOR"
WOOMYEONSAN_FACILITY = "SERVC_INST_WOOMYEONSAN_20260113_FACILITY"

# 원문 캐시 R26BK01819294 공고문[쪽 3]. 제4조 제1항(별표 3, 용역)을 인용한 운전직 파견 공고입니다.
_REB = (
    (
        "1.입찰공고문(운전직파견).pdf",
        "쪽 3",
        "5. 낙찰자 결정방법 가. 예정가격이하로서 최저가격(낙찰하한율 87.995%)*으로 "
        "입찰한 자 순으로 우리 원 적격심사 세부기준 제4조(세부심사기준) 제1항(별표3, 용역) "
        "및 제8조(낙찰자 결정)에 의거 적격심사를 실시하여 종합평점이 85점 이상인 자를 "
        "낙찰자로 결정합니다.",
    ),
    (
        "1.입찰공고문(운전직파견).pdf",
        "쪽 4",
        "나. 동일가격의 최저가 입찰한 자가 2인 이상인 경우에는 적격심사 결과 종합평점이 "
        "85점 이상인 자 중에서 최고점수인 자를 낙찰자로 결정함",
    ),
    (
        "첨부서류.zip",
        "file 3",
        "[별표 3] 적격심사 항목 및 배점한도(제4조제3항에서 정한 입찰(용역)- 청소, 경비) "
        "1. 이행실적 20 15 2. 경영상태 15 10 3. 신인도 +3~-2 +3~-2",
    ),
)
# 원문 캐시 R26BK01857655 공고문[문단 26~27]. 기준명을 직접 인용한 경비용역 공고입니다.
_AERAKWON = (
    (
        "애락원 경비용역 입찰공고문.pdf",
        "문단 26",
        "나. 낙찰하한율 : 예정가격의 100%",
    ),
    (
        "애락원 경비용역 입찰공고문.pdf",
        "문단 27",
        "다. 적격심사는 「(재)애락원 단순노무용역 적격심사 세부기준」에 따라 실시하며, "
        "종합평점 85점 이상인 자 중 최고점자를 낙찰자로 결정합니다.",
    ),
    (
        "애락원 단순노무용역 적격심사 세부기준.hwp",
        "문단 1",
        "(재)대구애락원 단순노무용역 적격심사 세부기준",
    ),
)
# 원문 캐시 R26BK01270427. 공고문 첨부 없이 과업지시서와 세부평가기준만 붙은 공고입니다.
_WOOMYEONSAN = (
    (
        "과업지시서_우면산터널 및 도로 청소용역.hwp",
        "문단 53",
        "가. 예정가격이하 최저가격으로 입찰한자 순으로 적격심사기준에 의거 평가한 결과 "
        "종합평점이 90점 이상인 자를 낙찰자로 결정합니다.",
    ),
    (
        "과업지시서_우면산터널 및 도로 청소용역.hwp",
        "문단 54",
        "나. 입찰집행 후 낙찰하한선미만(입찰가격/예정가격이 87.745%미만)으로 입찰한 업체는 "
        "적격심사 대상에서 제외합니다.",
    ),
    (
        "과업지시서_우면산터널 및 도로 청소용역.hwp",
        "문단 57",
        "가. 이행실적평가는 최근 3년간 수행한 도로터널 및 지하차도의 준공실적 합계액으로 "
        "평가한다.(적격심사 세부평가기준 참조)",
    ),
    (
        "적격심사 세부평가기준_우면산인프라웨이(주).hwp",
        "문단 5",
        "1. 적격심사의 배점기준 및 평가기준은 [별표1] 시설분야 일반용역 평가기준에 따른다.",
    ),
    (
        "적격심사 세부평가기준_우면산인프라웨이(주).hwp",
        "문단 80",
        "우면산인프라웨이주식회사 대표이사",
    ),
)


def _judge(segments: tuple[tuple[str, str, str], ...], notice_date: date | None):
    from src.app.services.method_reclass_rules import TextSegment, judge_notice_texts

    prepared = [TextSegment(file_name, location, text) for file_name, location, text in segments]
    return judge_notice_texts(prepared, notice_date=notice_date)


def _expect_rule_key(verdict, expected: str | None) -> None:
    """규칙 키를 비교합니다. gitleaks 의 key=value 오탐을 피하려고 변수로 받습니다."""
    assert verdict.rule_key == expected


def test_reb_cleaning_notice_gets_registry_rule_key() -> None:
    """한국부동산원 공고문이 제4조 제1항(별표 3, 용역)을 인용하면 청소·경비 기관 키를 받는다."""
    verdict = _judge(_REB, date(2026, 11, 10))
    assert verdict.verdict == "qualification"
    _expect_rule_key(verdict, REB_CLEANING)


def test_reb_general_service_notice_stays_unmapped() -> None:
    """같은 전문이 첨부되어도 공고문이 별표 2를 인용하면 청소·경비 키를 주지 않는다."""
    verdict = _judge(
        (
            (
                "1.입찰공고문(보험).pdf",
                "쪽 3",
                "5. 낙찰자 결정방법 가. 예정가격이하로서 최저가격(낙찰하한율 84.995%)으로 "
                "입찰한 자 순으로 우리 원 적격심사 세부기준 제4조(세부심사기준) 제2항"
                "(별표2, 추정가격 1억이상 기준) 및 제8조(낙찰자 결정)에 의거 적격심사를 "
                "실시하여 종합평점이 85점 이상인 자를 낙찰자로 결정합니다.",
            ),
            (
                "첨부서류.zip",
                "file 3",
                "[별표 3] 적격심사 항목 및 배점한도(제4조제3항에서 정한 입찰(용역)- 청소, 경비)",
            ),
        ),
        date(2026, 8, 25),
    )
    assert verdict.verdict == "qualification"
    _expect_rule_key(verdict, None)


def test_reb_notice_before_edition_stays_unmapped() -> None:
    """공고일이 타법개정 시행일(2026-08-13)보다 앞서면 판본을 고를 수 없어 키를 주지 않는다."""
    verdict = _judge(_REB, date(2026, 8, 1))
    assert verdict.verdict == "qualification"
    _expect_rule_key(verdict, None)


def test_aerakwon_notice_gets_registry_rule_key() -> None:
    """애락원 공고문이 자기 기준명을 인용하면 단순노무용역 기관 키를 받는다."""
    verdict = _judge(_AERAKWON, date(2026, 11, 26))
    assert verdict.verdict == "qualification"
    _expect_rule_key(verdict, AERAKWON_SIMPLE_LABOR)


def test_aerakwon_notice_without_institution_name_stays_unmapped() -> None:
    """기준명만 인용하고 발주기관 이름이 없으면 제정 기관을 확인할 수 없어 키를 주지 않는다."""
    verdict = _judge(
        (
            ("입찰공고문.pdf", "문단 26", "나. 낙찰하한율 : 예정가격의 100%"),
            (
                "입찰공고문.pdf",
                "문단 27",
                "다. 적격심사는 「단순노무용역 적격심사 세부기준」에 따라 실시하며, "
                "종합평점 85점 이상인 자 중 최고점자를 낙찰자로 결정합니다.",
            ),
            (
                "애락원 단순노무용역 적격심사 세부기준.hwp",
                "문단 1",
                "(재)대구애락원 단순노무용역 적격심사 세부기준",
            ),
        ),
        date(2026, 11, 26),
    )
    assert verdict.verdict == "qualification"
    _expect_rule_key(verdict, None)


def test_woomyeonsan_notice_gets_registry_rule_key() -> None:
    """공고문 없이 과업지시서와 세부평가기준만 붙은 우면산 공고도 발주기관 서명으로 키를 받는다."""
    verdict = _judge(_WOOMYEONSAN, date(2026, 1, 13))
    assert verdict.verdict == "qualification"
    _expect_rule_key(verdict, WOOMYEONSAN_FACILITY)


def test_woomyeonsan_notice_without_signature_stays_unmapped() -> None:
    """발주기관 서명이 없으면 발주기관과 제정 기관이 같은지 확인할 수 없어 키를 주지 않는다."""
    verdict = _judge(_WOOMYEONSAN[:-1], date(2026, 1, 13))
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


def test_registered_band_values_match_source_documents() -> None:
    """등록한 배점한도·계수·기준비율·통과점수·낙찰하한율·평탄구간이 원문 값과 같다."""
    reb = _rule(REB_CLEANING)
    assert reb.effective_date == "2026-08-13"
    assert _band_values(reb) == [
        ("70", "5", "0.91", "85", "87.995", "0.94", "55"),
        ("60", "5", "0.91", "85", None, "0.94", "45"),
    ]
    aerakwon = _rule(AERAKWON_SIMPLE_LABOR)
    assert aerakwon.effective_date == "2026-11-26"
    assert _band_values(aerakwon) == [
        ("70", "20", "1", "85", "100", None, None),
        ("50", "20", "1", "85", None, None, None),
    ]
    woomyeonsan = _rule(WOOMYEONSAN_FACILITY)
    assert woomyeonsan.effective_date == "2026-01-13"
    assert _band_values(woomyeonsan) == [
        ("60", "4", "0.88", "90", "87.745", "0.8925", "55"),
    ]
