"""r12 부적격 인용 선택 교정 시험.

r9 근거 인용 감사(docs/analysis/reclass_negative_quote_audit_r9_20261203.md 6장)의
F1~F4 를 합성 문장으로 고정합니다. 실제 공고 원문·업체명·사업자번호는 쓰지 않으며,
판정(verdict)은 그대로 두고 인용(quote)과 사유 코드(quote_basis)만 달라지는지
확인합니다. 새 심볼은 시험 함수 안에서 import 합니다.
"""

from __future__ import annotations

import re


def _judge(*segments: tuple[str, str, str]):
    from src.app.services.method_reclass_rules import TextSegment, judge_notice_texts

    return judge_notice_texts([TextSegment(*segment) for segment in segments])


HEADQUARTERS_CLAUSE = (
    "입찰공고일 전일부터 입찰일(낙찰자는 계약체결일, 적격심사대상자는 적격심사서류 "
    "제출일)까지 법인등기부상 본점이 서울특별시에 소재한 업체이어야 합니다."
)


def test_rule_version_is_r12() -> None:
    from src.app.services.method_reclass_rules import RULE_VERSION

    assert re.fullmatch(r"r\d+-\d{8}", RULE_VERSION)


def test_absent_screening_quote_wins_over_headquarters_clause() -> None:
    verdict = _judge(
        ("공고문.hwp", "문단 1", "※ 본 공고는 적격심사가 없는 전자공개 수의계약입니다."),
        ("공고문.hwp", "문단 2", HEADQUARTERS_CLAUSE),
    )

    assert verdict.verdict == "not_qualification"
    assert "적격심사가 없는" in (verdict.quote or "")
    assert "본점" not in (verdict.quote or "")
    assert verdict.quote_basis == "explicit_negation"


def test_not_performed_negation_is_quoted_instead_of_headquarters() -> None:
    verdict = _judge(
        ("공고문.hwp", "문단 1", "※ 적격심사는 시행하지 않습니다."),
        ("공고문.hwp", "문단 2", HEADQUARTERS_CLAUSE),
    )

    assert verdict.verdict == "not_qualification"
    assert "시행하지 않" in (verdict.quote or "")
    assert "본점" not in (verdict.quote or "")


def test_call_center_boilerplate_quote_is_empty() -> None:
    verdict = _judge(
        (
            "공고문.hwp",
            "문단 1",
            "입찰참가자격, 적격심사, 계약 등의 정보는 나라장터 콜센터에 문의하시기 바랍니다.",
        )
    )

    assert verdict.verdict == "not_qualification"
    assert verdict.quote is None
    assert verdict.quote_basis == "boilerplate_only"


def test_tech_eval_table_header_is_replaced_by_contract_method() -> None:
    verdict = _judge(
        ("공고문.pdf", "표 1 셀 1", "제안서 기술평가 후 개찰"),
        ("공고문.pdf", "문단 2", "낙찰방식 : 협상에 의한 계약 체결"),
    )

    assert verdict.verdict == "not_qualification"
    assert "협상에 의한 계약" in (verdict.quote or "")
    assert "제안서 기술평가" not in (verdict.quote or "")


def test_designation_title_alone_leaves_quote_empty() -> None:
    verdict = _judge(("공고문.hwp", "문단 1", "건설공사 안전점검 수행기관 지정 공고"))

    assert verdict.verdict == "not_qualification"
    assert verdict.quote is None
    assert verdict.quote_basis in {"no_evidence", "heading_only"}


def test_designation_title_uses_body_designation_sentence() -> None:
    verdict = _judge(
        ("공고문.hwp", "문단 1", "건설공사 안전점검 수행기관 지정 공고"),
        ("공고문.hwp", "문단 2", "안전점검 수행기관을 지정하고자 다음과 같이 공고합니다."),
    )

    assert verdict.verdict == "not_qualification"
    assert "지정하고자" in (verdict.quote or "")


def test_strong_method_title_is_replaced_by_body_decision_sentence() -> None:
    verdict = _judge(
        ("공고문.hwp", "문단 1", "용역 소액수의 견적서 제출안내 공고"),
        (
            "공고문.hwp",
            "문단 2",
            "최저가격으로 견적서를 제출한 자를 계약상대자로 결정합니다.",
        ),
    )

    assert verdict.verdict == "not_qualification"
    assert "계약상대자로 결정" in (verdict.quote or "")
    assert "제출안내" not in (verdict.quote or "")


def test_integrity_pledge_with_parenthesized_method_is_not_quoted() -> None:
    verdict = _judge(
        (
            "공고문.hwp",
            "문단 1",
            "입찰참가자격 및 적격심사와 관련하여 입찰(수의계약 포함)에 참여할 때 "
            "청렴계약 서약과 부패 방지 의무를 이행할 것을 약속합니다.",
        ),
        (
            "공고문.hwp",
            "문단 2",
            "최저가격으로 견적서를 제출한 자를 계약상대자로 결정합니다.",
        ),
    )

    assert verdict.verdict == "not_qualification"
    assert "청렴" not in (verdict.quote or "")
    assert "부패" not in (verdict.quote or "")
    assert "계약상대자로 결정" in (verdict.quote or "")


def test_market_research_title_alone_leaves_quote_empty() -> None:
    verdict = _judge(("공고문.hwp", "문단 1", "2027년 세탁물 처리 용역 시장조사 공고"))

    assert verdict.verdict == "not_qualification"
    assert verdict.quote is None


def test_qualification_quote_is_unchanged() -> None:
    text = "적격심사 결과 종합평점이 95점 이상인 자를 낙찰자로 결정합니다."
    verdict = _judge(("공고문.hwp", "문단 1", text))

    assert verdict.verdict == "qualification"
    assert verdict.quote == text
    assert verdict.quote_basis is None


def test_batch_record_carries_quote_basis_and_rule_id() -> None:
    from scripts.reclass_batch import NoticeTarget, build_record
    from src.app.services.method_reclass_rules import TextSegment, judge_notice_texts

    verdict = judge_notice_texts(
        [
            TextSegment(
                "공고문.hwp",
                "문단 1",
                "입찰참가자격, 적격심사, 계약 등의 정보는 나라장터 콜센터에 문의하시기 바랍니다.",
            )
        ]
    )
    record = build_record(
        NoticeTarget("R26BK00000000", "000", "Servc", "낙030022", {}),
        verdict,
        files_total=1,
        files_used=1,
        extract_failed=False,
        error=None,
    )

    assert record["quote"] is None
    assert record["quote_basis"] == "boilerplate_only"
    assert record["rule_id"] == "negative_boilerplate_ineligible"
