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


def test_registered_institution_with_other_annex_stays_unmapped() -> None:
    """대구교통공사는 등록됐지만 보험용역 별표 6 은 그 기관 규칙의 별표 1 이 아니라 키를 주지 않는다."""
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


# 2026-12-12 재작업(반려) 회귀: 기관 키는 (a) 그 기관 기준명·별표를 적격심사 문맥에서
# 인용하거나 (b) 그 기관이 발주한 공고가 자기 기준을 지칭할 때만 준다. 기관명이 다른
# 맥락에서 한 번 언급된 것만으로는 주지 않는다. 아래 문단은 원문 캐시에서 옮긴 인용입니다.
MOLIT_GENERAL = "SERVC_INST_MOLIT_20180104_GENERAL"
KHS_BURIAL = "SERVC_INST_KHS_20240517_BURIAL"


def test_molit_mention_in_vehicle_rule_does_not_get_molit_key() -> None:
    """인천광역시교육청 공고는 인천광역시 기준을 인용하고 국토교통부는 자동차 규칙에서만 언급한다."""
    verdict = _judge(
        (
            "인천광역시남부교육지원청공고 제2025-287호 [긴급]일반용역 전자입찰 공고",
            "다. 적격심사 대상 용역이며, 「인천광역시 일반용역 적격심사 세부기준」"
            "[별표1] 4. 추정가격 2억원 미만인 일반용역 평가기준이 적용됩니다.",
            "다. 낙찰자 결정은 「지방계약법」 시행령 제42조 및 「인천광역시 일반용역 "
            "적격심사 세부기준」[별표1] 4. 추정가격 2억원 미만인 일반용역의 평가기준을 "
            "적용하며 예정가격 이하로서 낙찰하한율 이상 최저가격으로 입찰한 자 순으로 "
            "심사하여 종합점수 95점 이상인 자를 낙찰자로 결정합니다.",
            "* 관련 근거 : 국토교통부령 자동차 및 자동차부품의 성능과 기준에 관한 규칙 "
            "제25조의2(접이식 좌석) ② 어린이운송용 승합자동차에 접이식 좌석을 설치함에 "
            "있어서는 외부에서 이를 조작할 수 있도록 하여야 한다.",
        ),
        notice_date=date(2025, 12, 10),
    )
    assert verdict.verdict == "qualification"
    assert verdict.rule_key != MOLIT_GENERAL
    _expect_rule_key(verdict, None)


def test_seoul_standard_with_molit_regulation_mention_does_not_get_molit_key() -> None:
    """서울주택도시개발공사 공고는 서울시 기준을 인용하고 국토교통부령은 참가자격 문구에만 있다."""
    verdict = _judge(
        (
            "SH 전자공고 제2025-565호",
            "(제한(실적)경쟁, 총액입찰, 공동계약불허, 적격심사(낙찰하한율 87.745%))",
            "나. 본 용역은 적격심사 대상용역으로서 「서울시 일반용역 적격심사 세부기준」"
            "(‘24.08.12. 시행) 〈별표1〉 ’2. 추정가격 10억원 미만 5억원 이상인 용역’에 "  # noqa: RUF001 - 원문 인용
            "의해 심사하고, 적격심사 대상자 중 예정가격 이하로서 낙찰하한율(87.745%) "
            "이상 최저가격 입찰자부터 순서대로 적격심사합니다.",
            "5) 다른 법률에 따라 등록하거나 인가 또는 허가를 받은 자로서 국토교통부령으로 "
            "정하는 자",
        ),
        notice_date=date(2025, 12, 5),
    )
    assert verdict.verdict == "qualification"
    assert verdict.rule_key != MOLIT_GENERAL
    _expect_rule_key(verdict, None)


def test_generic_standard_name_inside_other_standard_does_not_match() -> None:
    """'일반용역 적격심사'처럼 앞에 다른 낱말이 붙은 기준명은 '용역적격심사' 인용이 아니다."""
    verdict = _judge(
        (
            "경기주택도시공사 공고 제2025-0796호",
            "7. 경기도 일반용역 적격심사 세부기준(경기도 예규)",
            "나. 적격심사는 “평가기준”[별표1-6] 기타 일반용역 적격심사 세부기준 중 "
            "‘추정가격 5억원 미만 2억원 이상’을 적용합니다.",  # noqa: RUF001 - 원문 인용
            "가. 계약담당자(사업담당자)는 「건설기술진흥법」 제50조 및 국토교통부 고시 "
            "「건설엔지니어링 및 시공 평가지침」에 정한 대상에 해당하는 공사에 대하여는 "
            "해당 규정에 따라 시공에 대한 평가를 하여야 합니다.",
        ),
        notice_date=date(2025, 12, 20),
    )
    assert verdict.rule_key != MOLIT_GENERAL


def test_notice_citing_other_institution_standard_gets_that_institution_key() -> None:
    """대구광역시 공고가 국가유산청 고시 기준명·별표를 적격심사 문맥에서 인용하면 그 키를 준다."""
    verdict = _judge(
        (
            "대구광역시 공고 제2026-716호 [입찰공고] 성서자원회수시설 주민편익시설 "
            "예정부지 문화유산 시굴조사 용역",
            "본 입찰은 적격심사 대상으로, 「매장유산조사용역적격심사세부기준」의 "
            "[별표5] <추정가격 1억원 미만 매장문화재조사용역 적격심사 항목 및 "
            "배점기준>을 적용하여 평가합니다.",
            "○ 「매장유산조사용역적격심사세부기준」(국가유산청고시 제2024-6호, "
            "2024.5.17.)의 [별표5] <추정가격 1억원 미만 매장문화재조사용역 적격심사 "
            "항목 및 배점기준>에 의함",
            "○ 「매장유산보호및조사에관한법률」제24조(매장유산조사기관의 등록)에 따라 "
            "국가유산청에 등록된 매장유산조사기관으로 신고를 필한 업체",
        ),
        notice_date=date(2026, 5, 8),
    )
    assert verdict.verdict == "qualification"
    _expect_rule_key(verdict, KHS_BURIAL)


def test_institution_registration_mention_without_standard_citation_stays_unmapped() -> None:
    """국가유산청에 등록한 업체라는 언급만 있고 그 기준명·별표 인용이 없으면 키를 주지 않는다."""
    verdict = _judge(
        (
            "대구광역시 공고 제2026-717호 [입찰공고] 문화유산 시굴조사 용역",
            "본 입찰은 적격심사 대상으로, 「매장유산조사용역적격심사세부기준」의 "
            "[별표5] <추정가격 1억원 미만 매장문화재조사용역 적격심사 항목 및 "
            "배점기준>을 적용하여 평가합니다.",
            "○ 「매장유산보호및조사에관한법률」제24조에 따라 국가유산청에 등록된 "
            "매장유산조사기관으로 신고를 필한 업체",
        ),
        notice_date=date(2026, 5, 8),
    )
    assert verdict.verdict == "qualification"
    _expect_rule_key(verdict, None)
