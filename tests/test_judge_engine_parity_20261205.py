"""판정 엔진 2단계 골격 어댑터 파리티 시험(2026-12-05).

기존 판정 함수(`judge_notice_texts`, `scan_risks`)와 새 엔진 계약 어댑터를 같은
입력에 실행해 결과가 같은지 확인합니다. 어댑터 결과는 새 자료형을 기존 형식으로
되돌린 뒤 기존 함수 결과와 자료형 전체를 비교합니다.

입력 문장은 `tests/test_reclass_*`, `tests/test_method_reclass_*`,
`tests/test_copilot_risk_*`, `tests/test_risk_scan_*` 의 기존 입력을 재사용합니다.
r14 사용자 검수 시험의 12개 입력과 저가 어형 시험 입력을 포함합니다.

새 심볼 import 는 기준 코드에서 수집 오류가 나지 않도록 시험 함수 안에서 합니다.
"""

from __future__ import annotations

import pytest

# r14 사용자 검수 시험(tests/test_reclass_user_gold_r14_20261204.py)의 입력입니다.
R14_GOLD_CASES = (
    (
        ("입찰공고문.hwp", "문단 21", "5. 예정가격 및 낙찰자 결정방법"),
        (
            "입찰공고문.hwp",
            "문단 25",
            "나. 국가를 당사자로 하는 계약에 관한 법률 시행령 제42조 및 "
            "조달청 일반용역 적격심사 세부기준",
        ),
    ),
    (
        (
            "공고문.pdf",
            "쪽 1",
            "라. 낙찰자 결정 기준은 「국가를 당사자로 하는 계약에 관한 법률 "
            "시행령」 제42조 및 조달청 일반용역 적격심사 세부기준을 따릅니다.",
        ),
    ),
    (
        ("공고문.pdf", "쪽 2", "8. 계약상대자 결정"),
        (
            "공고문.pdf",
            "쪽 3",
            "가. 국가를 당사자로 하는 계약에 관한 법률 제42조 및 "
            "조달청 일반용역 적격심사 세부기준을 적용합니다.",
        ),
    ),
    (
        ("공고문.pdf", "쪽 1", "6. 입찰참가자격"),
        (
            "공고문.pdf",
            "쪽 2",
            "가. 국가를 당사자로 하는 계약에 관한 법률 시행령 제42조 및 "
            "조달청 일반용역 적격심사 세부기준에 따른 자격을 갖춘 자",
        ),
    ),
    (
        (
            "공고문.pdf",
            "쪽 1",
            "제출서류: 국가를 당사자로 하는 계약에 관한 법률 제42조 및 "
            "조달청 일반용역 적격심사 세부기준 사본 1부",
        ),
    ),
    (
        ("공고문.pdf", "쪽 1", "5. 예정가격 및 낙찰자 결정방법"),
        (
            "공고문.pdf",
            "쪽 2",
            "나. 국가를 당사자로 하는 계약에 관한 법률 시행령 제42조에 따릅니다.",
        ),
    ),
    (
        ("공고문.pdf", "쪽 1", "본 용역은 적격심사를 실시합니다."),
        (
            "공고문.pdf",
            "쪽 2",
            "다. 낙찰자 결정은 예정가격 이하로서 제한최저가(낙찰하한율 87.745% "
            "적용)로 입찰한 자 순으로 결정합니다.",
        ),
    ),
    (
        (
            "입찰공고문.hwp",
            "문단 23",
            "나. 본 입찰은 조달청 일반용역 적격심사 세부기준에 의하여 87.995% "
            "이상으로 입찰서를 제출한 자 중 최저가격으로 제출한 자를 낙찰자로 "
            "선정합니다.",
        ),
    ),
    (
        ("공고문.pdf", "쪽 1", "본 용역은 적격심사를 실시합니다."),
        (
            "공고문.pdf",
            "쪽 2",
            "나. 낙찰자의 결정은 예정가격 이하로써 낙찰하한율(87.995%) 이상 "
            "최저가격으로 입찰한 낙찰자가 됩니다.",
        ),
    ),
    (
        (
            "공고문.pdf",
            "쪽 1",
            "낙찰하한율 87% 이상 최저가격으로 입찰한 자 중 종합평점이 85점 "
            "이상인 자를 낙찰자로 결정합니다.",
        ),
    ),
    (
        ("공고문.pdf", "쪽 1", "6. 입찰참가자격"),
        (
            "공고문.pdf",
            "쪽 2",
            "라. 본 입찰은 적격심사 세부기준에 따라 87.995% 이상으로 입찰서를 "
            "제출한 자 중 최저가격으로 제출한 자가 참가할 수 있습니다.",
        ),
    ),
    (
        ("공고문.pdf", "쪽 1", "2. 입찰에 부치는 사항"),
        (
            "공고문.pdf",
            "쪽 2",
            "라. 본 입찰은 적격심사 세부기준에 따라 87.995% 이상 최저가격으로 "
            "제출한 자를 대상으로 합니다.",
        ),
    ),
)

# tests/test_reclass_lowprice_safe_forms_20261204.py 의 입력입니다.
SAFE_LOW_PRICE_CASES = (
    (
        (
            "입찰공고문.pdf",
            "쪽 1",
            "가. 낙찰자 결정은 예정가격 이하 낙찰 하한율(88%) 이상 투찰자중 "
            "직상위자를 낙찰자로 결정합니다.",
        ),
    ),
    (
        (
            "입찰공고문.pdf",
            "쪽 1",
            "2. 입찰 및 낙찰업체 선정: 경쟁입찰 o 예정가격 이하 최저가 제시업체 선정",
        ),
    ),
    (("입찰공고문.pdf", "쪽 1", "2. 입찰방법: 일반경쟁, 총액-최저가, 전자입찰"),),
    (
        (
            "입찰공고문.pdf",
            "쪽 1",
            "가. 낙찰자 결정 근거: 최저입찰대상자를 낙찰자로 선정",
        ),
    ),
    (
        (
            "입찰공고문.pdf",
            "쪽 1",
            "나) 정량적 평가 시 점수가 동일한 경우에는 최저가 공사비 업체로 선정",
        ),
    ),
    (
        ("입찰공고문.pdf", "쪽 1", "최저입찰대상자를 낙찰자로 선정"),
        ("입찰공고문.pdf", "쪽 2", "본 입찰은 적격심사 대상 용역입니다."),
    ),
    (
        ("입찰공고문.pdf", "쪽 1", "최저입찰대상자를 낙찰자로 선정"),
        (
            "입찰공고문.pdf",
            "쪽 2",
            "적격심사 결과 종합평점이 85점 이상인 자를 낙찰자로 결정합니다.",
        ),
    ),
    (("입찰공고문.pdf", "쪽 1", "입찰방법: 예정가격 이하 최저가"),),
    (("입찰공고문.pdf", "쪽 1", "낙찰자 결정은 예정가격 이하 최저가로 입찰한 자"),),
    (("입찰공고문.pdf", "쪽 1", "라. 낙찰방법: 제한적 최저가"),),
)

RECLASS_CASES = (*R14_GOLD_CASES, *SAFE_LOW_PRICE_CASES)

# tests/test_copilot_risk_scan_20261201.py 와 업종 조항 시험의 입력입니다.
# (문단 목록, 계약 종류, 발주기관 유형, 업종 조항 플래그)
RISK_CASES = (
    (("지체상금은 계약금액의 1천분의 2.0으로 한다.",), "service", "national", False),
    (("지체상금률은 1천분의 1.25이다.",), "service", "national", False),
    (("지체상금률은 1천분의 1.3이다.",), "service", "national", False),
    (("지체상금률은 1천분의 1.3이다.",), "service", "local", False),
    (("지체상금률은 1천분의 0.75로 한다.",), "goods", "national", False),
    (("지연배상금은 1,000분의 1.25로 한다.",), "goods", "local", False),
    (("지체상금은 1.3/1000으로 계산한다.",), "service", "national", False),
    (("지체상금률은 1일 0.05퍼센트로 한다.",), "service", "national", False),
    (("지연배상금은 0.13%로 한다.",), "service", "national", False),
    (("하자보수 기간은 준공일로부터 24개월로 한다.",), "service", "national", False),
    (("하자담보책임기간은 3년으로 한다.",), "goods", "local", False),
    (("하자보수 기간은 1년 6개월로 한다.",), "goods", "local", False),
    (("하자담보 기간은 6개월이다.",), "goods", "local", False),
    (("사업은 착수일로부터 90일 이내에 완료하여야 한다.",), "service", "national", False),
    (("계약기간은 계약일로부터 120일로 한다.",), "service", "national", False),
    (
        ("발주기관이 필요하다고 인정하는 경우 과업 내용을 변경할 수 있다.",),
        "service",
        "national",
        False,
    ),
    (("계약상대자는 이의를 제기할 수 없다.",), "service", "national", False),
    (("추가 비용 없이 과업을 수행하여야 한다.",), "service", "national", False),
    (("과업 내용은 발주기관과 협의하여 변경할 수 있다.",), "service", "national", False),
    (("최근 3년 이내 동일 사업 실적이 5억원 이상이어야 한다.",), "service", "national", False),
    (("최근 2년간 실적 금액이 1,500만원 이상인 자",), "service", "national", False),
    (("최근 1년 실적이 3,000,000원 이상인 자",), "service", "national", False),
    (("본 사업은 소프트웨어 개발 사업이다.",), "service", "national", False),
    (
        ("지체상금률은 1천분의 2.0으로 한다.", "하자보수 기간은 24개월로 한다."),
        "service",
        "national",
        False,
    ),
    (
        ("사업수행자는 인력의 교체를 요구할 수 있고 공급자는 즉시 이에 응하여야 한다.",),
        "service",
        "national",
        True,
    ),
    (
        ("발주기관은 사전 통지 없이 계약을 즉시 해지할 수 있다.",),
        "service",
        "national",
        False,
    ),
    (
        ("발주기관은 즉시 해지할 수 있으며 이로 인하여 발생한 일체의 배상책임을 지지 아니한다.",),
        "service",
        "national",
        True,
    ),
    (
        ("결원이 발생한 경우 결원 일수에 해당하는 대가를 공제한다.",),
        "service",
        "national",
        True,
    ),
    (
        (
            "계약상대자의 귀책사유로 용역대가의 삭감이 필요할 경우 정산 처리할 수 "
            "있으며 이의를 제기할 수 없다.",
        ),
        "service",
        "national",
        True,
    ),
)


def test_input_counts_cover_both_domains() -> None:
    assert len(RECLASS_CASES) >= 20
    assert len(RISK_CASES) >= 20
    assert len(R14_GOLD_CASES) >= 12


@pytest.mark.parametrize("segments", RECLASS_CASES)
def test_reclass_adapter_matches_existing_judge(
    segments: tuple[tuple[str, str, str], ...],
) -> None:
    from src.app.services.method_reclass_rules import (
        TextSegment,
        judge_notice_texts,
        judge_notice_texts_engine,
        reclass_verdict_from_engine,
    )

    typed = [TextSegment(*segment) for segment in segments]
    original = judge_notice_texts(typed)
    adapted = reclass_verdict_from_engine(judge_notice_texts_engine(typed))

    assert adapted == original


@pytest.mark.parametrize(("texts", "kind", "scope", "industry"), RISK_CASES)
def test_risk_adapter_matches_existing_scan(
    texts: tuple[str, ...],
    kind: str,
    scope: str,
    industry: bool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.app.core.config import settings
    from src.app.services.attachments.extract import TextUnit
    from src.app.services.copilot.risk_scan import (
        risk_findings_from_engine,
        scan_risks,
        scan_risks_engine,
    )

    monkeypatch.setattr(
        settings,
        "COPILOT_RISK_INDUSTRY_CLAUSES_ENABLED",
        industry,
        raising=False,
    )
    units = [TextUnit("page", index, text) for index, text in enumerate(texts, start=1)]
    original = scan_risks(units, contract_kind=kind, contract_scope=scope)
    adapted = risk_findings_from_engine(
        scan_risks_engine(units, contract_kind=kind, contract_scope=scope),
        contract_kind=kind,
    )

    assert adapted == original
