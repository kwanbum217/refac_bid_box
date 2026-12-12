"""기관 자체 적격심사 기준 레지스트리(evaluation_rules_institution) 연결 시험 (2026-12-12).

정본:
 - .orca/capsules/task_institution_registry_wiring_20261212/capsule.yaml
 - docs/analysis/core4_inst_b_job_20261212.md (kwanbum217/src-inst)

공고 판정 경로(judge_notice_texts)는 원문으로 등록된 기관 자체 기준을 인용한 공고에
그 기관 규칙의 rule_key 를 주지 않았다. 이 시험은 기관명·기준명이 함께 확인되고
공고일이 그 판본 시행 구간에 들 때만 기관 레지스트리 키를 주는지, 기관명이 없거나
별표 인용이 없거나 공고일이 시행 전이면 키를 주지 않는지, 그리고 기존 시·도 키가
그대로인지 확인합니다.

새 심볼 import 는 시험 함수 안에서 합니다(기준 코드에서 수집 오류가 아니라 단언
실패가 되게 하기 위해서입니다).
"""

from __future__ import annotations

from datetime import date

IIAFM_INSURANCE = "SERVC_INST_IIAFM_20250901_INSURANCE"
IIAFM_OTHER = "SERVC_INST_IIAFM_20250901_OTHER"
KNOC_FACILITY = "SERVC_INST_KNOC_20190930_FACILITY"
GN_BUILDING_MANAGEMENT = "SERVC_LOCAL_GN_20230130_ATTACH_01"

_IIAFM_HEAD = (
    "인천공항시설관리(주) 제 2026-009 호 용역 입찰공고",
    "나. 낙찰자 결정방법 : 적격심사 낙찰제. 본 입찰은 예정가격 이하로서 최저금액으로 "
    "투찰한 자 순으로 적격심사를 실시하되, 심사결과 종합평점이 85점 이상인 자를 "
    "낙찰자로 결정합니다.",
)
_KNOC = (
    "한국석유공사 용역 입찰공고. 나. 입찰방법 : 제한경쟁입찰(실적) / 적격심사 / "
    "총액입찰 / 전자입찰",
    "가. 우리공사의「용역 적격심사 세부기준」 제5조(평가기준) 제1항 제2호 나목 "
    "“시설분야용역 평가기준 : 별표 6”에 따라, 예정가격 이하로서 최저가격 입찰자순으로 "
    "적격심사(적격통과점수 : 종합평점 85점 이상)하여 낙찰자를 결정합니다.",
)


def _judge(
    paragraphs: tuple[str, ...],
    notice_date: date | None = None,
):
    from src.app.services.method_reclass_rules import TextSegment, judge_notice_texts

    segments = [
        TextSegment("입찰공고문.pdf", f"쪽 {index + 1}", paragraph)
        for index, paragraph in enumerate(paragraphs)
    ]
    return judge_notice_texts(segments, notice_date=notice_date)


def _expect_rule_key(verdict, expected: str | None) -> None:
    """규칙 키를 비교합니다. gitleaks 의 key=value 오탐을 피하려고 변수로 받습니다."""
    assert verdict.rule_key == expected


def test_iiacm_insurance_notice_gets_registry_rule_key() -> None:
    """인천공항시설관리 보험용역 공고가 기관 레지스트리 별표6 키를 받는다."""
    verdict = _judge(
        (
            *_IIAFM_HEAD,
            "2. 적격심사기준 및 배점한도 : 우리 회사 「일반용역 적격심사 세부기준」 "
            "[별표6] 보험용역 적격심사 항목 및 배점한도 적용",
        ),
        notice_date=date(2026, 4, 29),
    )
    assert verdict.verdict == "qualification"
    _expect_rule_key(verdict, IIAFM_INSURANCE)


def test_iiacm_other_service_notice_gets_registry_rule_key() -> None:
    """인천공항시설관리 기타용역 공고가 기관 레지스트리 별표9 키를 받는다."""
    verdict = _judge(
        (
            *_IIAFM_HEAD,
            "2. 적격심사기준 및 배점한도 : 우리 회사 「일반용역 적격심사 세부기준」 "
            "[별표9] 기타용역 적격심사 항목 및 배점한도 적용",
        ),
        notice_date=date(2026, 3, 18),
    )
    assert verdict.verdict == "qualification"
    _expect_rule_key(verdict, IIAFM_OTHER)


def test_knoc_facility_notice_gets_registry_rule_key() -> None:
    """한국석유공사 시설분야용역 공고가 기관 레지스트리 별표6 키를 받는다."""
    verdict = _judge(_KNOC, notice_date=date(2026, 5, 14))
    assert verdict.verdict == "qualification"
    _expect_rule_key(verdict, KNOC_FACILITY)


def test_notice_before_edition_effective_date_stays_unmapped() -> None:
    """공고일이 기관 기준 시행일보다 앞서면 판본을 확정하지 않고 키를 주지 않는다."""
    verdict = _judge(_KNOC, notice_date=date(2019, 1, 1))
    assert verdict.verdict == "qualification"
    _expect_rule_key(verdict, None)


def test_notice_without_notice_date_stays_unmapped() -> None:
    """공고일이 없으면 판본 조건을 확인할 수 없어 기관 키를 주지 않는다."""
    verdict = _judge(_KNOC, notice_date=None)
    assert verdict.verdict == "qualification"
    _expect_rule_key(verdict, None)


def test_unregistered_institution_stays_unmapped() -> None:
    """기관 레지스트리에 없는 기관(대구교통공사)은 종전처럼 키를 주지 않는다."""
    verdict = _judge(
        (
            "대구교통공사 용역 입찰공고. 나. 낙찰자 결정방법 : 적격심사 낙찰제",
            "본 입찰은 예정가격 이하로서 최저금액으로 투찰한 자 순으로 적격심사를 "
            "실시하되, 심사결과 종합평점이 85점 이상인 자를 낙찰자로 결정합니다.",
            "2. 적격심사기준 및 배점한도 : 우리 사 「일반용역 적격심사 세부기준」 "
            "[별표6] 보험용역 적격심사 항목 및 배점한도 적용",
        ),
        notice_date=date(2026, 3, 19),
    )
    assert verdict.verdict == "qualification"
    _expect_rule_key(verdict, None)


def test_institution_name_without_annex_citation_stays_unmapped() -> None:
    """기관명과 기준명만 있고 별표 인용이 없으면 세부유형을 확정하지 않는다."""
    verdict = _judge(
        (
            "한국석유공사 용역 입찰공고. 나. 입찰방법 : 적격심사 / 총액입찰",
            "우리공사의「용역 적격심사 세부기준」에 의하여 심사한 결과 종합평점 85점 "
            "이상인 자를 낙찰자로 결정합니다.",
        ),
        notice_date=date(2026, 5, 14),
    )
    assert verdict.verdict == "qualification"
    _expect_rule_key(verdict, None)


def test_institution_name_with_unregistered_service_type_stays_unmapped() -> None:
    """기관명이 맞아도 등록된 세부유형이 아닌 별표 인용에는 키를 주지 않는다."""
    verdict = _judge(
        (
            "한국석유공사 용역 입찰공고. 나. 입찰방법 : 적격심사 / 총액입찰",
            "우리공사의「용역 적격심사 세부기준」 [별표 3] 청소용역 평가기준에 따라 "
            "심사한 결과 종합평점 85점 이상인 자를 낙찰자로 결정합니다.",
        ),
        notice_date=date(2026, 5, 14),
    )
    assert verdict.verdict == "qualification"
    _expect_rule_key(verdict, None)


def test_existing_local_rule_key_is_unchanged() -> None:
    """시·도 판정이 이미 준 키는 기관 레지스트리 연결 뒤에도 그대로다."""
    verdict = _judge(
        (
            "나. 낙찰자 결정은 「경상남도 청사관리용역 적격심사 세부기준」 [별표 1] "
            "청사관리용역 적격심사 세부기준에 의합니다.",
            "심사 결과 종합평점이 85점 이상인 자를 낙찰자로 결정합니다.",
        ),
        notice_date=date(2026, 5, 14),
    )
    assert verdict.verdict == "qualification"
    _expect_rule_key(verdict, GN_BUILDING_MANAGEMENT)
