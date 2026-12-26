"""독소조항 스캐너 남은 미탐 규칙 보정 회귀 시험 (2026-12-07).

사람 검수 정답 세트(4개 업종 100공고) 재채점에서 남은 미탐 8건 중 규칙으로
고칠 수 있는 네 건을 좁게 고정합니다.

- 대가 삭감: 과업지시서 미준수·이행실태 불량을 이유로 용역비 지급을 유보하거나
  감액하는 문단이 문장 조각으로 나뉘어 내려온 경우
- 책임 전가: 두 단 PDF가 섞여 앞 칸의 '근로자'가 사고 책임 문장에 딸려 들어온 경우
- 추가 변상: 담합처럼 위반이라는 말 없이 위법 행위를 적고 손해배상액을 부과하는 문장
- 계약기간: 종료 시점을 날짜가 아니라 '결과 보고 완료 시까지' 같은 사건으로 적은 문장

정상 문장(법정 대금 지급 제한, 이행실태 점검 후 정산, 안전사고 예방 의무,
귀책 기반 손해배상, 기간 문구만 있고 종료 조건이 없는 문장)은 잡지 않는지도
함께 봅니다. SQLite·운영 DB·Redis·Docker·네트워크에 닿지 않는 단위 시험입니다.
"""

from __future__ import annotations

import pytest

from src.app.core.config import settings
from src.app.services.copilot.risk_scan import (
    EXTRA_COMPENSATION,
    LIABILITY_SHIFT,
    PAYMENT_DEDUCTION,
    PERIOD,
    TextUnit,
    scan_risks,
)

# 정답 세트 원문에서 문장 조각으로 끊겨 내려온 대가 삭감 문구입니다.
PAYMENT_WITHHOLD_FRAGMENT = (
    "때까지 용역비의 전부 또는 일부를 지급 유보할 수 있으며, 용역계약의 이행실태가 불량한 경우"
)
# 두 단 PDF가 섞이며 앞 칸의 '근로자'·'교체 요구'가 사고 책임 문장에 붙은 문장입니다.
LIABILITY_ACCIDENT_INTERLEAVED = (
    "③“본회”가 근로자 중 부적당한 자가 있어 교체를 요구하면“계약상대자”는 "
    "②“계약상대자”는 용역업무 수행 중 발생한 사고에 대하여 책임을 지며, "
    "근무소홀로 상당한 이유가 없는 한 이에 응하여야 한다."
)
# 담합이라는 말로 위법 행위를 적고 손해배상액 부과를 정한 문장입니다.
EXTRA_COLLUSION_DAMAGES = (
    "입찰가격의 사전 협의 또는 특정인의 낙찰을 위한 담합 등 공정한 경쟁을 방해한 행위를 "
    "한 사실이 드러날 경우 조선대학교에서 청구한 손해배상액(입찰자의 경우 입찰금액의 "
    "100분의 5, 계약상대자의 경우 100분의 10의 금액)을 부과토록 하는데 일절 이의를 "
    "제기하지 않겠으며"
)
# 시작·종료 시점을 계약 체결일과 사건 완료 시점으로 적어 일수를 셀 수 없는 문장입니다.
PERIOD_EVENT_END = "다. 과업기간: 계약 체결일 ~ 2027년 2차 정기 채용 필기전형 결과 보고 완료 시까지"
# 안전 의무 문구가 섞여 있어도 사고 책임을 계약상대자에게 지우는 문장입니다.
LIABILITY_SAFETY_ACCIDENT_EQUIPMENT = (
    "본 용역 작업 시 발생되는 제반사고 (기기 파손, 안전사고 등)에 대하여 "
    "용역 업체가 일체의 민·형사상 책임을 지며"
)
LIABILITY_PLAIN_SAFETY_ACCIDENT = "용역 수행 중 안전사고에 대하여 모든 책임을 지며"
LIABILITY_TRAFFIC_ACCIDENT_DAMAGE = (
    "운행 도중 공사 및 제3자에게 발생한 모든 사고재해 및 손해일체를 단독으로 "
    "보상하여야 하며, 민·형사상의 책임을 진다"
)

POSITIVE_CASES = (
    (PAYMENT_DEDUCTION, PAYMENT_WITHHOLD_FRAGMENT),
    (LIABILITY_SHIFT, LIABILITY_ACCIDENT_INTERLEAVED),
    (LIABILITY_SHIFT, LIABILITY_SAFETY_ACCIDENT_EQUIPMENT),
    (LIABILITY_SHIFT, LIABILITY_PLAIN_SAFETY_ACCIDENT),
    (LIABILITY_SHIFT, LIABILITY_TRAFFIC_ACCIDENT_DAMAGE),
    (EXTRA_COMPENSATION, EXTRA_COLLUSION_DAMAGES),
    (PERIOD, PERIOD_EVENT_END),
)

# 정상 문장입니다. 대금 지급 유보·감액이라는 말이 있어도 법정 제한 절차나
# 이행실태 점검, 귀책 기반 배상, 안전 예방 의무는 독소조항이 아닙니다.
NEGATIVE_CASES = (
    (
        PAYMENT_DEDUCTION,
        "위탁자는 국세·지방세·4대보험 체납 사실이 확인되면 대금 지급을 유보할 수 있다.",
    ),
    (PAYMENT_DEDUCTION, "위탁자는 용역 이행실태를 점검한 뒤 대금을 정산한다."),
    (
        LIABILITY_SHIFT,
        "계약상대자는 안전사고 예방 활동과 안전대책을 강구하여야 하며, "
        "사고 발생에 대한 책임을 진다.",
    ),
    (
        LIABILITY_SHIFT,
        "계약상대자는 자기 근로자의 고의 또는 과실로 발생한 사고에 대하여 책임을 진다.",
    ),
    (EXTRA_COMPENSATION, "계약상대자의 귀책사유로 인한 손해배상액은 계약금액의 10%로 한다."),
    (PERIOD, "과업기간은 계약 체결일부터 개시된다."),
)


def _units(*texts: str) -> list[TextUnit]:
    return [TextUnit("page", index, text) for index, text in enumerate(texts, start=1)]


def _findings(texts: tuple[str, ...], clause: str) -> list:
    return [
        finding
        for finding in scan_risks(
            _units(*texts), contract_kind="service", contract_scope="national"
        )
        if finding.clause == clause
    ]


@pytest.fixture
def industry_flag(monkeypatch):
    from src.app.core.config import settings

    def _set(value: bool) -> None:
        monkeypatch.setattr(
            settings,
            "COPILOT_RISK_INDUSTRY_CLAUSES_ENABLED",
            value,
            raising=False,
        )

    return _set


@pytest.mark.parametrize(("clause", "sentence"), POSITIVE_CASES)
def test_missed_clause_is_found(industry_flag, clause: str, sentence: str) -> None:
    industry_flag(True)

    found = _findings((sentence,), clause)

    assert len(found) == 1, [(finding.clause, finding.quote) for finding in found]
    assert found[0].quote
    assert found[0].quote in sentence


@pytest.mark.parametrize(("clause", "sentence"), NEGATIVE_CASES)
def test_normal_clause_is_not_found(industry_flag, clause: str, sentence: str) -> None:
    industry_flag(True)

    assert _findings((sentence,), clause) == []


def test_period_ends_at_event_keeps_phrase_without_days(industry_flag) -> None:
    # 종료 시점이 사건이면 일수를 셀 수 없으므로 값은 비우되 기간 조항은 남깁니다.
    industry_flag(True)

    found = _findings((PERIOD_EVENT_END,), PERIOD)

    assert len(found) == 1
    assert found[0].value is None


def test_period_binds_values_across_table_header_and_value_rows(industry_flag) -> None:
    # 표 머리글 줄(용역기간·용역금액) 다음에 값 줄(사업명·과업내용서 참조·기간)이
    # 내려온 문서입니다. 사업명 칸이 값 줄 진입을 알려 주므로 기간을 이어 읽습니다.
    industry_flag(True)

    found = _findings(
        (
            "용역기간",
            "용 역 금 액(원)",
            "2027년 서울기록원 기록서비스 운영 용역",
            "과업내용서",
            "참조",
            "2027.1.1.",
            "~",
            "2027.12.31.",
        ),
        PERIOD,
    )

    assert len(found) == 1
    assert int(found[0].value) == 365


def test_period_heading_does_not_bind_date_after_unrelated_cells(industry_flag) -> None:
    # 사업명 칸이 없으면 표 칸이 여러 개 끼어도 뒤 날짜를 계약기간으로 잇지 않습니다.
    industry_flag(True)

    assert (
        _findings(("용역기간", "담당자 문의 연락", "비고", "2027. 1. 1.", "~2027. 12. 31."), PERIOD)
        == []
    )


def test_period_heading_does_not_bind_other_column_date(industry_flag) -> None:
    # 사업명 칸이 있어도 다른 기간 칸(입찰서 제출기간) 뒤 날짜는 잇지 않습니다.
    industry_flag(True)

    assert (
        _findings(
            (
                "용역기간",
                "용 역 금 액(원)",
                "2027년 개포디지털혁신파크 시설관리 용역",
                "입찰서 제출기간",
                "2026. 11. 11.",
                "~2026. 11. 23.",
            ),
            PERIOD,
        )
        == []
    )


def test_period_ignores_sanction_table_count_columns(industry_flag) -> None:
    # 제재 표의 '(최근3년 과업기간 누적일수)' 칸은 기간 어구를 품고 있어도
    # 계약기간이 아닙니다. R25BK01223257 공고에서 3년을 1095일로 잘못 읽었습니다.
    industry_flag(True)

    found = _findings(
        (
            "과업 미수행 금액 환수",
            "10일 이상",
            "(최근3년 과업기간 누적일수)",
            "(조례 제21조 2호)",
            "계약해지",
            "-",
            "-",
            "불성실 대행사무",
        ),
        PERIOD,
    )

    assert [finding for finding in found if finding.value is not None] == []


def test_faultless_accident_duty_is_liability_shift(monkeypatch: pytest.MonkeyPatch) -> None:
    """'모든 안전사고에 대하여 책임'은 귀책을 묻지 않는 책임 전가입니다(2026-12-26)."""
    monkeypatch.setattr(settings, "COPILOT_RISK_INDUSTRY_CLAUSES_ENABLED", True)
    units = [
        TextUnit(
            unit_type="paragraph",
            index=0,
            text="계약상대자는 작업 중 발생하는 모든 안전사고에 대하여 책임을 져야 한다.",
        )
    ]
    found = scan_risks(units, contract_kind="service", contract_scope="local")
    assert LIABILITY_SHIFT in {finding.clause for finding in found}
