"""대가 삭감(payment_deduction) 오탐 유형 회귀 시험 (2026-12-07).

정답 세트 밖 실제 공고 100건 표본에서 확인한 오탐 유형마다
오탐 예(탐지되면 안 됨)와 참 예(계속 탐지되어야 함)를 함께 고정합니다.

오탐 유형:
  - 보험·공제 상품의 자기부담금·보장 한도 문구
  - 상생결제·세액공제 같은 세제·금융 혜택 문구
  - 안전보건관리비 미사용분 정산 문구
  - 설계변경·단가·계약금액 산정 문구
  - 상계·하자보수보증금·증빙 정산 문구
  - 수량·기간 조정과 예산 사정에 따른 계약금액 조정 문구
  - 서약서·조세포탈·부정당업자 제재 문구
"""

import pytest

from src.app.services.attachments.extract import TextUnit


@pytest.fixture
def industry_flag(monkeypatch):
    from src.app.core.config import settings

    def _set(value: bool) -> None:
        monkeypatch.setattr(settings, "COPILOT_RISK_INDUSTRY_CLAUSES_ENABLED", value)

    return _set


def _units(*texts: str) -> list[TextUnit]:
    return [TextUnit("page", index, text) for index, text in enumerate(texts, start=1)]


def _scan(texts: list[TextUnit]) -> list:
    from src.app.services.copilot.risk_scan import scan_risks

    return scan_risks(texts, contract_kind="service", contract_scope="national")


def _payment_matches(texts: list[TextUnit]) -> list:
    return [finding for finding in _scan(texts) if finding.clause == "payment_deduction"]


class TestPaymentDeductionFalsePositiveTypes:
    """표본에서 확인한 오탐 유형입니다. 기준 코드에서는 탐지됩니다."""

    @pytest.mark.parametrize(
        "sentence",
        [
            # 보험·공제 상품의 자기부담금과 보장 한도
            "비급여 치료를 받은 경우 공제금액 3만원과 보상대상 의료비의 30% 중 큰 금액을 공제한다.",
            # 상생결제·세액공제 금융 혜택
            "상생결제 지급액의 0.2%를 세액공제하고 구매대금을 감액한다.",
            # 안전보건관리비 미사용분 정산
            "안전보건관리비 미사용분은 계약단가 기준으로 감액 정산한다.",
            # 설계변경·단가 조정
            "설계변경으로 삭제된 품목은 당초 감액 조정한 단가를 적용한다.",
            # 상계·하자보수보증금 정산
            (
                "용역대금 상계: 하자보수보증금은 계약의 해제·해지 시 기성금과 상계·공제처리할 수 있으며, "
                "계약상대자의 귀책사유로 하자가 발생하지 아니하였다는 것을 증명하지 못하면 보수의 책임을 진다."
            ),
            # 증빙·실비 정산
            (
                "증빙자료가 제출되지 않거나 실제 지출금액이 계약금액 산정 기준에 미달하는 경우 "
                "그 차액에 대하여 대가 지급이 제한되거나 감액 정산될 수 있다."
            ),
            # 용역 수행 불가 기간 정산
            "용역 수행 불가 기간이 발생하면 계약단가에 해당 기간을 곱해 감액 정산한다.",
            # 예산 사정에 따른 계약금액 조정
            "예산이 확정되지 않거나 감액되는 경우 계약단가를 조정할 수 있다.",
        ],
    )
    def test_not_detected(self, industry_flag, sentence: str):
        industry_flag(True)
        assert not _payment_matches(_units(sentence)), f"오탐: {sentence}"

    def test_seoyak_tax_deduction_not_detected(self, industry_flag):
        """서약서의 조세포탈 해제·해지 문구는 대가 삭감이 아닙니다."""
        industry_flag(True)
        sentence = (
            "당사는 「지방계약법」제31조의5에 따른 조세포탈 등을 한 자가 아님을 서약합니다. "
            "만일 서약내용이 허위로 판명되거나 계약조건을 위반한 사실이 발견된 때에는 "
            "계약금액을 감액하거나 계약을 해제ㆍ해지하는 등의 불이익을 감수하겠으며, "
            "부정당업자의 입찰참가자격제한 처분을 받겠습니다."
        )
        assert not _payment_matches(_units(sentence)), "서약서 문장을 대가 삭감으로 오탐"


class TestDeductionExcludeMarkerContext:
    """제외 마커가 있어도 같은 절의 귀책 감액·이의 제한은 걸러내지 않아야 합니다.

    마커별로 '마커 + 귀책 감액/이의 제한'은 참 대가 삭감이고,
    '마커만 있는 정상 정산'은 대가 삭감이 아닙니다.
    """

    @pytest.mark.parametrize(
        "sentence",
        [
            # 미사용분 + 일방 감액 + 이의 제한
            "안전보건관리비 미사용분이라도 계약금액을 일방적으로 감액하며 이의를 제기할 수 없다.",
            # 손해액 + 귀책 배상액 공제
            "계약상대자의 귀책사유로 발생한 손해액을 계약금액에서 공제한다.",
            # 증빙자료 + 귀책 감액
            "증빙자료를 제출하지 않은 귀책사유가 있는 경우 계약금액을 감액한다.",
            # 보험가입 + 귀책 감액
            "보험가입 증권을 제출한 귀책사유 발생 시 계약금액을 감액한다.",
        ],
    )
    def test_marker_with_fault_detected(self, industry_flag, sentence: str):
        industry_flag(True)
        assert _payment_matches(_units(sentence)), f"마커 충돌 참 대가 삭감 미탐지: {sentence}"

    @pytest.mark.parametrize(
        "sentence",
        [
            # 미사용분만 있는 정상 정산
            "안전보건관리비 미사용분은 계약단가 기준으로 감액 정산한다.",
            # 손해액·보험가입만 있는 보험 정산
            "계약상대자의 손해액을 보험가입 한도 내에서 공제한다.",
            # 증빙자료·실지출 정산
            (
                "증빙자료가 제출되지 않거나 실제 지출금액이 계약금액 산정 기준에 미달하는 경우 "
                "그 차액에 대하여 대가 지급이 제한되거나 감액 정산될 수 있다."
            ),
        ],
    )
    def test_marker_without_fault_not_detected(self, industry_flag, sentence: str):
        industry_flag(True)
        assert not _payment_matches(_units(sentence)), f"정상 정산 오탐: {sentence}"


class TestPaymentDeductionTruePositives:
    """오탐 유형을 제외해도 참 대가 삭감은 계속 탐지되어야 합니다."""

    @pytest.mark.parametrize(
        "sentence,expected_level",
        [
            ("결원이 발생한 경우 결원 일수에 해당하는 대가를 공제한다.", "caution"),
            ("귀책사유로 용역대가를 삭감하며 이의를 제기할 수 없다.", "high"),
            ("계약조건을 위반한 경우 계약금액의 1%를 삭감한다.", "caution"),
            ("차량을 무단 결행한 경우 1일 단가의 200%에 해당하는 금액을 공제한다.", "caution"),
            ("민원이 발생하면 당월 용역비에서 감액하여 지급할 수 있다.", "caution"),
            # 목적 외 사용은 귀책이므로 정상 미사용분과 달리 계속 잡습니다.
            (
                "안전보건관리비를 목적 외로 사용한 경우 해당 금액을 감액하고 위약벌을 부과한다.",
                "caution",
            ),
            # 상계 문구가 섞여도 귀책 손해를 대가에서 깎으면 잡습니다.
            ("계약상대자의 귀책사유로 하자가 발생한 경우 계약금액을 감액한다.", "caution"),
        ],
    )
    def test_detected(self, industry_flag, sentence: str, expected_level: str):
        industry_flag(True)
        matches = _payment_matches(_units(sentence))
        assert matches, f"참 대가 삭감 탐지 실패: {sentence}"
        assert matches[0].level == expected_level, (
            f"레벨 불일치: {matches[0].level} vs {expected_level}"
        )


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
