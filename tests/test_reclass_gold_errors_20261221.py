from __future__ import annotations

import pytest


def _judge(file_name: str, text: str):
    from src.app.services.method_reclass_rules import TextSegment, judge_notice_texts

    return judge_notice_texts([TextSegment(file_name=file_name, location="본문 1", text=text)])


def test_p1_lock_standard_citation_is_not_qualification() -> None:
    from src.app.services.method_reclass_rules import TextSegment, judge_notice_texts

    verdict = judge_notice_texts(
        [
            TextSegment(
                file_name="입찰공고문.hwpx",
                location="문단 70",
                text=(
                    "라. 낙찰자 결정은「국가를 당사자로 하는 계약에 관한 법률 시행령」제42조 및 "
                    "「기술용역 적격심사 및 협상에 의한 낙찰자 결정기준(환경부훈령 제1565호, "
                    "2022.9.6.)」에 따릅니다."
                ),
            ),
            TextSegment(
                file_name="입찰공고문.hwpx",
                location="문단 71",
                text=(
                    "- 동일가격의 전자입찰자가 2인 이상인 경우는 「국가를 당사자로 하는 계약에 "
                    "관한 법률 시행령」제47조의 낙찰자 결정방법을 따르며, 추첨은 시스템에 의한 "
                    "자동추첨방식으로 진행합니다."
                ),
            ),
        ]
    )
    assert verdict.verdict == "qualification"


@pytest.mark.parametrize(
    ("file_name", "text"),
    [
        (
            "공고문.hwp",
            '○ 입찰방법 : "2단계 경쟁(규격-가격 분리 동시입찰)"로 규격과 가격입찰서를 '
            "동시에 제출하여 입찰참가자격 및 제안서 평가 후 가격입찰을 개찰합니다.",
        ),
        (
            "공고서.hwp",
            "○ 입찰방법 : 수의계약\n○ 수의계약 사유 : 국가계약법 시행령 제26조 제1항 제5호 가목",
        ),
        (
            "공고서.hwp",
            "용역 수의(소액)계약 전자시담 안내 공고서\n전자시담 및 계약 방식 안내",
        ),
        (
            "과업지시서.hwp",
            "「지적확정측량 업무수행자 선정 심사표」에 의거 심사에 따른 평가점수 평점이 "
            "고득점자 순으로 지적확정측량 업무수행자 선정",
        ),
    ],
)
def test_explicit_other_method_evidence_becomes_negative(file_name: str, text: str) -> None:
    verdict = _judge(file_name, text)
    assert verdict.verdict == "not_qualification"


@pytest.mark.parametrize(
    ("file_name", "text"),
    [
        ("용역개요.hwp", "제출서류: 6. 서울특별시교육청 수의계약 통합서약서 1부(서식 붙임)"),
        (
            "퇴직자영입현황확인서(양식).hwp",
            "상기 수의계약 건과 관련하여 당사는 퇴직자 영입현황을 확인합니다.",
        ),
        (
            "공고문.hwp",
            "제4조(계약해지 등) 입찰, 낙찰, 수의 시담, 계약체결 등과 관련하여 "
            "금품을 제공하지 않겠습니다.",
        ),
        (
            "공고문.hwp",
            "지방자치단체 수의계약 운영요령에 규정한 결격사유에 해당하지 않습니다.",
        ),
        (
            "공고문.hwp",
            "계약 담당자는 제25조(수의계약에 의할 수 있는 경우)에 따라 계약할 수 있다.",
        ),
        (
            "공고문.hwp",
            "재입찰에서도 낙찰자가 결정되지 아니할 경우 최저가 투찰자 순으로 "
            "수의 시담하여 낙찰자를 결정할 수 있다.",
        ),
        (
            "공고문.hwp",
            "유찰된 경우 1회에 한하여 재입찰을 실시하며, 재입찰 시에도 유찰될 경우 "
            "수의계약으로 처리할 수 있다.",
        ),
    ],
)
def test_weak_method_mentions_stay_undetermined(file_name: str, text: str) -> None:
    verdict = _judge(file_name, text)
    assert verdict.verdict == "undetermined"


def test_filename_private_contract_notice_becomes_negative() -> None:
    verdict = _judge("수의계약 가격협상 안내.hwp", "")
    assert verdict.verdict == "not_qualification"


def test_catalog_contract_file_becomes_negative() -> None:
    verdict = _judge(
        "공고문.hwp",
        "○ 입찰방법 : 카탈로그계약\n○ 적용 대상: 디지털서비스",
    )
    assert verdict.verdict == "not_qualification"


def test_quantitative_qualification_sentence_stays_positive() -> None:
    text = (
        "「건설엔지니어링 적격심사 및 협상에 의한 낙찰자 결정기준」에 의거 예정가격 이하 "
        "최저가격으로 입찰한 자의 순으로 사업수행능력을 심사하여 종합평점이 95점 이상인 "
        "자를 낙찰자로 결정합니다."
    )
    verdict = _judge("공고문.hwp", text)
    assert verdict.verdict == "qualification"


def test_standard_mention_without_decision_stays_undetermined() -> None:
    text = "「건설엔지니어링 적격심사 및 협상에 의한 낙찰자 결정기준」의 배점표에 따라 평가합니다."
    verdict = _judge("공고문.hwp", text)
    assert verdict.verdict == "undetermined"


def test_task_spec_without_method_signal_stays_undetermined() -> None:
    text = "과업의 개요: 본 용역은 하천환경정비사업 건설사업관리 용역이며 과업지시서에 따른다."
    verdict = _judge("과업지시서.hwp", text)
    assert verdict.verdict == "undetermined"
