"""계약기간·실적 제한 규칙 개선 회귀 시험.

사람 검수 정답 세트(4개 업종 100공고)에서 드러난 오답 유형을 문장 단위로
고정합니다. 표 머리글과 날짜 값이 다른 단위로 나뉘는 문서, 시작일이 미정인
기간 문구, 한 줄로 합쳐진 공고문에서 입찰일정 날짜가 섞이는 경우를 다룹니다.
"""

import pytest

from src.app.services.copilot.risk_scan import (
    PERFORMANCE_LIMIT,
    PERIOD,
    TextUnit,
    scan_risks,
)


def _units(*texts: str) -> list[TextUnit]:
    return [TextUnit("para", index, text) for index, text in enumerate(texts)]


def _clause_findings(texts: tuple[str, ...], clause: str) -> list:
    findings = scan_risks(_units(*texts), contract_kind="service", contract_scope="national")
    return [finding for finding in findings if finding.clause == clause]


@pytest.mark.parametrize(
    "text, expected_days",
    [
        ("용역기간: 2027.1.1. ~ 2027.12.31.", 365),
        ("계약기간: 2027.1.1.부터 2027.12.31.까지", 365),
        ("과업기간 : 2027. 1. 1 ～ 2027. 12. 31(1년)", 365),  # noqa: RUF001 - 공고문 원문 표기
        ("용역기간: 2027.1.1. ~ 2028.12.31.(24개월)", 731),
        ("과업기간 : 2027. 1. 1 ~ 2027. 12. 31.(사업정산내역 제출 후 확정통지까지)", 365),
        (
            "제20조(계약기간) 이 계약의 기간은 2026년 12월 1일부터 2027년 11월 30일까지 1년으로 한다.",
            365,
        ),
    ],
)
def test_period_reads_date_range_days(text: str, expected_days: int) -> None:
    findings = _clause_findings((text,), PERIOD)

    assert len(findings) == 1
    assert findings[0].value is not None
    assert int(findings[0].value) == expected_days


@pytest.mark.parametrize(
    "text",
    [
        "계약기간: 계약체결일로부터 2026. 12. 17.까지 (협의를 통해 조정 가능)",
        "과업기간: 계약체결일 ∼ 2026. 12. 31.",  # noqa: RUF001 - 공고문 원문 표기
        "계약기간 : 계약일 ~ 2027. 2. 28.",
    ],
)
def test_period_reads_open_started_period(text: str) -> None:
    findings = _clause_findings((text,), PERIOD)

    assert len(findings) == 1
    assert findings[0].value is None


@pytest.mark.parametrize(
    "texts, expected_days",
    [
        (
            ("용역기간", "‘27. 1. 1.부터", "’27. 12. 31.까지"),  # noqa: RUF001 - 두 자리 연도 표기
            365,
        ),
        (
            ("계약기간", "2027.1.1.", "~", "2027.12.31."),
            365,
        ),
    ],
)
def test_period_joins_table_cells(texts: tuple[str, ...], expected_days: int) -> None:
    findings = _clause_findings(texts, PERIOD)

    assert len(findings) == 1
    assert findings[0].value is not None
    assert int(findings[0].value) == expected_days


def test_period_stops_at_bid_schedule_after_duration() -> None:
    text = (
        "□ 용역기간 : 계약체결일로부터 12개월 "
        "2 입찰일정 및 개찰 □ 가격입찰서 제출기간 : 2026. 10. 21.(수요일) 15:00 ~ "
        "2026.10.29.(목요일) 15:00"
    )

    findings = _clause_findings((text,), PERIOD)

    # 정답 세트 기준 통일(12개월=1년 365일)로 환산하고, 뒤따르는 입찰일정 날짜는 값으로 읽지 않습니다.
    assert len(findings) == 1
    assert int(findings[0].value) == 365


@pytest.mark.parametrize(
    "text",
    [
        (
            "계약상대자는 영업배상 책임보험에 가입한 업체이어야 하고, 손해 배상을 담보하기 "
            "위하여 손해배상 책임보험에 가입하고 계약일로부터 5일 이내로 그 증서 사본을 "
            "제출하여야 합니다."
        ),
        "지체상금은 1일당 0.1%로 한다.",
        "하자담보책임기간은 1년으로 한다.",
        "입찰서 제출기간은 2026. 10. 21. ~ 2026. 10. 29.까지이다.",
        "유효기간은 2027. 1. 1. ~ 2027. 12. 31.까지이다.",
        "보증기간은 12개월로 한다.",
        "평가기간은 2026. 12. 1. ~ 2026. 12. 31.까지이다.",
        "공고기간은 2026. 11. 1. ~ 2026. 11. 10.까지이다.",
    ],
)
def test_period_ignores_other_periods(text: str) -> None:
    assert _clause_findings((text,), PERIOD) == []


def test_period_ignores_bid_schedule_table_after_heading() -> None:
    texts = ("용역기간", "입찰서 제출기간", "2026. 10. 21.", "~2026. 10. 29.")

    assert _clause_findings(texts, PERIOD) == []


@pytest.mark.parametrize(
    "text, expected_amount",
    [
        (
            "3) 입찰공고일 전일 기준 최근 3년 이내에 계약 1건당 19억원(부가세 포함) 이상의 "
            "특수경비 실적이 있어야 합니다.",
            1900000000,
        ),
        (
            "입찰공고일 기준 최근 5년간 단일계약으로 8억원 이상의 시설관리 용역 실적을 보유한 업체",
            800000000,
        ),
    ],
)
def test_performance_limit_detects_qualification_bound(
    text: str, expected_amount: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.app.core.config import settings

    monkeypatch.setattr(settings, "COPILOT_RISK_INDUSTRY_CLAUSES_ENABLED", True)

    findings = _clause_findings((text,), PERFORMANCE_LIMIT)

    assert len(findings) == 1
    assert int(findings[0].value) == expected_amount


@pytest.mark.parametrize(
    "text",
    [
        (
            "1) 이행 실적 : 평가기준금액은 667,330,909원이며 입찰공고일 기준 완성(준공)된 "
            "최근 5년 내의 집단급식소 파견(위탁) 사업 용역 실적 합계액으로 평가"
        ),
        (
            "2) 특별신인도 : 입찰공고일 기준 완성(준공)된 최근 5년간 건물(시설물) 청소용역 "
            "실적 합계액이 124,860,000원(기초금액) 이상인 경우만 해당"
        ),
        (
            "※ 이행실적 : 기준금액(1,125,089,305원 부가가치세 포함) 대비 최근 5년간 "
            "이행실적비율로 평가"
        ),
        (
            "가) 이행실적(17점) : 입찰공고일 기준 단일계약 건으로 최근 5년간 완성(준공)된 "
            "시설, 청소, 경비 용역이행실적(기준금액:867,361,000원)"
        ),
        (
            "- 이행실적(17점) : 입찰공고일 기준 최근 5년간 완성(준공)된 시설관리 용역 "
            "이행실적으로 당해용역 금액(570,103,000원) 기준으로 평가"
        ),
    ],
)
def test_performance_limit_ignores_evaluation_amounts(
    text: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.app.core.config import settings

    monkeypatch.setattr(settings, "COPILOT_RISK_INDUSTRY_CLAUSES_ENABLED", True)

    assert _clause_findings((text,), PERFORMANCE_LIMIT) == []


@pytest.mark.parametrize(
    "text, expected_days",
    [
        ("나. 과업기간 : 착수일로부터 6개월", 180),
        ("용역기간 : 착공일로부터 20개월", 600),
        ("용역기간 : 착수일로부터 37개월", 1110),
        ("계약기간은 계약체결일로부터 2년으로 한다.", 730),
    ],
)
def test_period_converts_month_and_year_duration_to_days(text: str, expected_days: int) -> None:
    findings = _clause_findings((text,), PERIOD)

    assert len(findings) == 1
    assert findings[0].value is not None
    assert int(findings[0].value) == expected_days


def test_period_collapses_repeated_phrase_with_different_tails() -> None:
    texts = (
        "나. 과업기간 : 착수일로부터 6개월, - 공동조사 : 122.44km(차도)",
        "나. 과업기간 : 착수일로부터 6개월, - 목표공동 : 18개",
        "나. 과업기간 : 착수일로부터 6개월, - 신속복구 : 친환경 유동성채움재 주입 16개",
        "나. 과업기간 : 착수일로부터 6개월, 4. 주요업무 사전승인",
        "나. 과업기간 : 착수일로부터 6개월, a.",
    )

    findings = _clause_findings(texts, PERIOD)

    assert len(findings) == 1
    assert int(findings[0].value) == 180


def test_period_collapses_repeated_work_period_rows() -> None:
    texts = (
        "- 작업기간 : 착수일로부터 12개월",
        "- 작업기간 : 착수일로부터 12개월, - 발주청 지원 사항 등",
        "- 작업기간 : 착수일로부터 12개월, ․ 투입장비 : 덤프트럭(2.5톤) 1대",  # noqa: RUF001
    )

    findings = _clause_findings(texts, PERIOD)

    # 정답 세트 기준 통일(12개월=1년 365일)을 반영합니다.
    assert len(findings) == 1
    assert int(findings[0].value) == 365


@pytest.mark.parametrize(
    "text",
    [
        (
            "운반업자는 폐기물의 수집‧운반을 위탁한 자와 상호‧소재지‧대표자 및 위탁계약기간, "
            "폐기물의 종류별 수량, 운반단가(또는 운반비), 폐기물의 성상 및 취급시 주의사항, "
            "폐기물의 종류별 운반장소(출발지 및 도착지) 등의 내용을 기재한 위탁운반계약서를 "
            "작성‧체결하여야 하고, 그 계약서를 3년간 보관하여야 한다."
        ),
        (
            "종처리업자 또는 종합처리업자는 폐기물배출자와 상호‧소재지‧대표자 및 위탁계약기간, "
            "폐기물의 종류별 수량, 처리단가(또는 처리비), 폐기물의 성상 및 취급시 주의사항, "
            "폐기물의 종류별 처리방법 등의 내용을 기재한 위탁처리계약서를 작성‧체결하고, "
            "그 계약서를 3년간 보관하여야 한다."
        ),
    ],
)
def test_period_ignores_document_retention_wording(text: str) -> None:
    assert _clause_findings((text,), PERIOD) == []


@pytest.mark.parametrize(
    "text",
    [
        (
            "가) 실행공정률이 계획공정률(장기계속공사의 차수별 계획공정률)에 비해 10%p 이상 "
            "지연된 경우. 단, 계약기간이 100일 미만인 공사의 경우에는 30%p 이상 지연된 경우"
        ),
        (
            "5) 계약담당자는 시행령 제75조 및 시행령 제75조의2에 따라 계약내용의 변경 및 "
            "계약기간 연장을 한 때에는 15일이내에 관련 하도급 업체에 통보하여야 한다."
        ),
        "2) 계약기간이 정해지지 아니하거나 불분명한 계약의 경우에는 1개월분의 추정지급액에 48을 곱한 금액",
        (
            '라. "최근 5년간"이란 계약일자와 계약기간에 관계없이 해당 수리가 준공된 시점이 '
            "입찰공고일로부터 5년 이내를 말한다."
        ),
    ],
)
def test_period_ignores_law_example_condition_clause(text: str) -> None:
    # 법령·일반조건 본문의 예시·기준 숫자는 그 공고의 계약기간이 아닙니다.
    # 어구와 값 사이('~한 때에는', '~의 경우에는', '~에 관계없이')나 값 뒤
    # ('100일 미만인 공사의 경우')에 조건절이 붙습니다.
    assert _clause_findings((text,), PERIOD) == []


def test_period_ignores_blank_form_contract_period() -> None:
    # 채우지 않은 서식의 연도(20 년)를 20년 기간으로 환산하지 않습니다.
    assert _clause_findings(("계약 기간 : 20 년 월 일 ~ 20 년 월 일",), PERIOD) == []


def test_period_reads_insurance_notice_contract_dates() -> None:
    findings = _clause_findings(("계약기간 2027. 1. 1.(00:00) ~ 2028. 1. 1.(00:00)",), PERIOD)

    assert len(findings) == 1
    assert findings[0].value is not None
    assert int(findings[0].value) == 366


def test_period_reads_insurance_table_row_between_headings() -> None:
    # 저장 첨부 원문은 표 행이 줄바꿈으로 흩어져 있습니다. 기간 어구와 날짜가
    # 같은 행에 있어도 앞 줄의 다른 항목·입찰일정에 값이 흔들리지 않아야 합니다.
    text = (
        "구분 내용 비고\n"
        "2027년도 한국조폐공사 입찰개시 : 2026.12.3. 18:00\n"
        "입찰건명\n"
        "재산종합보험 가입사 선정 입찰마감 : 2026.12.11. 10:00\n"
        "계약기간 2027. 1. 1.(00:00) ~ 2028. 1. 1.(00:00)\n"
        "기초금액 금 698,552,000원 부가가치세 면세\n"
        "계약방법 및\n"
        "일반경쟁입찰, 총액입찰, 적격심사 -\n"
        "낙찰자선정방법\n"
    )

    findings = _clause_findings((text,), PERIOD)

    assert len(findings) == 1
    assert findings[0].value is not None
    assert int(findings[0].value) == 366


@pytest.mark.parametrize(
    "between",
    [
        "담당자 문의 연락",
        "비고",
        "참고",
        "용 역 금 액(원)",
        "참고사항: 계약 관련 문의는 담당부서로 연락",
        "기타 문의 사항은 담당부서로 연락",
    ],
)
def test_period_heading_resets_on_unrelated_phrase(between: str) -> None:
    # 기간 머리글은 바로 다음 단위가 날짜·기간 값으로 시작할 때만 이어 붙입니다.
    # 길이·토큰 모양으로 머리글 칸을 추정하지 않으므로 `담당자 문의 연락` 처럼
    # 짧기만 한 무관한 문구나 다른 머리글 칸이 끼면 머리글은 즉시 버려집니다.
    # 버리지 않으면 뒤에 나온 날짜가 계약기간으로 둔갑합니다.
    texts = ("용역기간", between, "2027. 1. 1.", "~2027. 12. 31.")

    assert _clause_findings(texts, PERIOD) == []


def test_period_heading_attaches_to_next_date_cell() -> None:
    # 머리글 바로 다음 단위가 날짜 값이면 표 머리글-값 연결로 보아 그대로 읽습니다.
    findings = _clause_findings(("용역기간", "2027. 1. 1.", "~2027. 12. 31."), PERIOD)

    assert len(findings) == 1
    assert int(findings[0].value) == 365


def test_period_heading_attaches_to_full_range_cell() -> None:
    # 머리글 바로 다음 단위가 기간 전체를 담은 값 칸이면 그대로 읽습니다.
    findings = _clause_findings(("용역기간", "2027.1.1. ~ 2027.12.31.(12개월)"), PERIOD)

    assert len(findings) == 1
    assert int(findings[0].value) == 365
