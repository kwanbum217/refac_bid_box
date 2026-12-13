"""시·도 기준명만 인용한 일반용역(단순노무 외) 공고의 행 선택 시험 (2026-12-13).

4개 업종 적격심사 공고 가운데 시·도 기준의 '일반용역(단순노무 외)' 행을 인용했지만
별표 번호·세부유형 표기가 없어 rule_key 가 비어 있던 20건을 고정합니다. 인용 문장이
'추정가격 … 미만/이상인 용역' 구간을 함께 적거나 '[단순노무 외의 용역]'처럼 행 이름을
직접 적으면 그 시·도 판본의 일반용역(단순노무 외) 행을 고릅니다. 인천처럼 별표 1 안의
'일반용역(단순노무용역)' 행을 직접 적은 문장은 단순노무 행을 고릅니다. 충청남도처럼
인용한 지침 원문이 저장소에 없는 경우에는 키를 만들지 않습니다.

공고문이 낙찰하한율을 인쇄하면 그 율과 맞는 행을 먼저 봅니다. 서울 5억~2억 구간처럼
두 행의 구간 율이 다른 금액 띠에서는 인쇄 율이 한 행과만 같을 때 그 행을 고르고,
2억 미만처럼 두 행의 율이 같은 띠에서는 공고문·과업지시서가 단순노무 행 적용을
밝힐 때만 단순노무 행을 고릅니다.

기준 코드(`12e02eba`)에서는 같은 문단이 키를 내지 못하거나 다른 행을 내므로, 아래 행
기대값 시험은
기준 코드에서 단언 실패로 떨어지고 이 브랜치에서 통과합니다.
"""

from __future__ import annotations

from datetime import date

import pytest

from src.app.services.method_reclass_rules import TextSegment, judge_notice_texts

SEOUL_GENERAL_ID = "SERVC_LOCAL_SEOUL_20240812_ATTACH_01"
SEOUL_SIMPLE_ID = "SERVC_LOCAL_SEOUL_20240812_SIMPLE_LABOR"
GANGWON_GENERAL_ID = "SERVC_LOCAL_GANGWON_20230611_ATTACH_01"
INCHEON_OLD_SIMPLE_ID = "SERVC_LOCAL_INCHEON_20241204_SIMPLE_LABOR"
INCHEON_CURRENT_SIMPLE_ID = "SERVC_LOCAL_INCHEON_20251224_SIMPLE_LABOR"


def _judge(notice_date: date, segments: tuple[tuple[str, str, str], ...]) -> object:
    return judge_notice_texts(
        [TextSegment(*segment) for segment in segments], notice_date=notice_date
    )


# 서울특별시 일반용역 적격심사 세부기준을 인용하면서 별표 번호 없이 추정가격 구간만
# 적은 공고입니다. 구간이 세부기준의 일반용역(단순노무 외) 행과 맞으므로 그 행을
# 고릅니다. 세 구간(10억~5억, 5억~2억, 2억 미만)을 모두 고정합니다.
SEOUL_BAND_CASES = (
    (
        date(2025, 12, 11),
        (
            (
                "공고문.hwp",
                "문단 0",
                "-평가기준:서울특별시일반용역적격심사세부기준/(추정가격10억원미만5억원이상인용역)",
            ),
            (
                "공고문.hwp",
                "문단 1",
                "○개찰한 후 예정가격 이하로서 최저가입찰자 순으로 서울특별시 일반용역 적격심사 "
                "세부기준에 따라 적격심사를 실시하여 종합평점이 95점 이상인 자를 낙찰자로 결정합니다.",
            ),
        ),
    ),
    (
        date(2026, 1, 29),
        (
            (
                "공고문.hwp",
                "문단 0",
                "라.본입찰은적격심사대상용역으로적격심사기준은서울특별시일반용역적격심사"
                "세부기준의추정가격5억원미만2억원이상인용역을적용하며,적격심사대상자는"
                "서류제출통보를받은날로부터7일이내적격심사서류를제출하여야합니다.",
            ),
        ),
    ),
    (
        date(2026, 11, 26),
        (
            (
                "공고문.hwp",
                "문단 0",
                "3지방자치단체를당사자로하는계약에관한법률시행령제42조및서울특별시일반용역"
                "적격심사세부기준(추정가격2억원미만인용역)에의거,입찰집행후입찰가격이"
                "『입찰가격/예정가격(87.745%)』미만에해당하는입찰서를제출한업체는부적격자로"
                "별도통보하지않으며,적격심사대상자중최저가입찰자순으로적격심사실시하여"
                "종합평점이95점이상인자를낙찰자로결정합니다.",
            ),
        ),
    ),
)


@pytest.mark.parametrize(("notice_date", "segments"), SEOUL_BAND_CASES)
def test_seoul_band_rows_select_general_row(
    notice_date: date, segments: tuple[tuple[str, str, str], ...]
) -> None:
    verdict = _judge(notice_date, segments)
    assert verdict.verdict == "qualification"
    assert verdict.rule_key == SEOUL_GENERAL_ID


# 공고문이 기준 이름을 '서울시 일반용역 적격심사세부기준'으로 줄여 적은 경우입니다.
# '서울시설…' 같은 기관·시설 이름을 서울특별시로 오인하지 않으면서, 일반용역·적격심사가
# 붙은 줄임 표기만 서울특별시 기준으로 읽어야 합니다.
def test_seoul_shorthand_standard_selects_general_row() -> None:
    verdict = _judge(
        date(2026, 10, 7),
        (
            (
                "공고문.hwp",
                "문단 0",
                "-「서울시일반용역적격심사세부기준」추정가격2억원미만인용역적용",
            ),
            (
                "공고문.hwp",
                "문단 1",
                "본 입찰은 적격심사 대상 용역이며 종합평점 95점 이상인 자를 낙찰자로 결정합니다.",
            ),
        ),
    )
    assert verdict.verdict == "qualification"
    assert verdict.rule_key == SEOUL_GENERAL_ID


# 강원특별자치도는 인용 문장이 '[단순노무 외의 용역]' 행 이름과 추정가격 구간을 함께
# 적습니다. 같은 문장이 '단순노무 외'를 밝히므로 일반용역 행을 고릅니다.
def test_gangwon_named_row_selects_general_row() -> None:
    verdict = _judge(
        date(2025, 12, 10),
        (
            (
                "공고문.hwp",
                "문단 0",
                "나.본입찰은적격심사대상용역으로예정가격이하로서낙찰하한율(86.745%)이상"
                "최저가격으로입찰한자의순으로지방자치단체를당사자로하는계약에관한법률시행령"
                "제42조및강원특별자치도일반용역등적격심사세부기준(예규제832호,2023.05.26.)/"
                "추정가격5억원미만2억원이상인용역[단순노무외의용역]에의하여적격심사를실시하여"
                "종합평점이95점이상인자를낙찰자로결정하며적격심사대상자로통보받은입찰자는"
                "통보받은날로부터7일이내에관련서류를제출하여야합니다.",
            ),
        ),
    )
    assert verdict.verdict == "qualification"
    assert verdict.rule_key == GANGWON_GENERAL_ID


# 인천광역시 공고문은 기준 이름 괄호 안 시행일('(2025. 12. 24. 시행)')의 마침표마다
# 문장이 끊겨 별표 1 행 표기가 다음 조각으로 흩어집니다. 조각을 이어 읽어 별표 1의
# '4. 추정가격 2억원 미만인 일반용역(단순노무용역)' 행, 즉 단순노무 행을 고릅니다.
# 일반용역(단순노무 외) 행으로 읽으면 다른 규칙을 붙이게 됩니다.
def test_incheon_split_citation_selects_simple_labor_row() -> None:
    verdict = _judge(
        date(2026, 5, 28),
        (
            (
                "공고문.pdf",
                "문단 1",
                "○낙찰자결정은지방자치단체를당사자로하는계약에관한법률시행령제42조및"
                "인천광역시일반용역적격심사세부기준(2025. 12. 24. 시행)[별표 1] 4. "
                "추정가격 2억원 미만인 일반용역(단순노무용역)에 의하여 예정가격 이하로서 "
                "낙찰하한율(87.745%) 이상 투찰한 자 중 최저가로 입찰한 자 순으로 적격심사를 "
                "실시하여 적격심사 결과 종합평점 95점 이상인 자를 낙찰자로 결정합니다.",
            ),
        ),
    )
    assert verdict.verdict == "qualification"
    assert verdict.rule_key == INCHEON_CURRENT_SIMPLE_ID
    assert verdict.rule_key != "SERVC_LOCAL_INCHEON_20251224_ATTACH_01"


# 공고일이 2025-12-24 시행 전이면 같은 별표 1 행이라도 직전 판본(2024-12-04)의
# 단순노무 규칙을 골라야 합니다. 판본 선택이 공고일을 따르는지 고정합니다.
def test_incheon_old_edition_selects_old_simple_labor_row() -> None:
    verdict = _judge(
        date(2025, 12, 16),
        (
            (
                "공고문.pdf",
                "문단 1",
                "○낙찰자결정은지방자치단체를당사자로하는계약에관한법률시행령제42조및"
                "인천광역시일반용역적격심사세부기준(2024. 12. 4. 시행)[별표 1] 4. "
                "추정가격 2억원 미만인 일반용역(단순노무용역)에 의하여 예정가격 이하로서 "
                "낙찰하한율(87.745%) 이상 투찰한 자 중 최저가로 입찰한 자 순으로 적격심사를 "
                "실시하여 적격심사 결과 종합평점 95점 이상인 자를 낙찰자로 결정합니다.",
            ),
        ),
    )
    assert verdict.verdict == "qualification"
    assert verdict.rule_key == INCHEON_OLD_SIMPLE_ID


# 충청남도 6건이 인용한 '기타 일반용역 적격심사 세부기준(추정가격 2억원 미만)' 행은
# 충청남도 일반용역 적격심사 세부기준 지침 어느 판본(2016-1454, 2019-2047, 2021-1670,
# 2026-1235)에도 없습니다. 원문이 없으므로 키를 만들지 않고 비워 둡니다.
def test_chungnam_missing_source_keeps_key_empty() -> None:
    verdict = _judge(
        date(2026, 5, 13),
        (
            (
                "공고문.pdf",
                "문단 0",
                "나.낙찰자결정은예정가격이하로서낙찰하한율(87.745%)이상가격으로입찰한자중"
                "최저가입찰자순으로「충청남도일반용역적격심사세부기준지침」'기타일반용역"
                "적격심사세부기준(추정가격2억원미만)'에따라적격심사하여종합평점이95점이상인"
                "자를낙찰자로결정합니다.",
            ),
        ),
    )
    assert verdict.verdict == "qualification"
    assert verdict.rule_key is None


# 인용한 추정가격 구간이 세부기준의 어느 가격 구간에도 없으면 행을 확정하지 않습니다.
# 구간을 읽지 않고 시·도만 보고 키를 붙이지 않는지 고정합니다.
def test_seoul_unknown_band_keeps_key_empty() -> None:
    verdict = _judge(
        date(2026, 11, 26),
        (
            (
                "공고문.hwp",
                "문단 0",
                "라.본입찰은적격심사대상용역으로서울특별시일반용역적격심사세부기준의"
                "추정가격50억원미만인용역을적용하여종합평점이95점이상인자를낙찰자로"
                "결정합니다.",
            ),
        ),
    )
    assert verdict.verdict == "qualification"
    assert verdict.rule_key is None


# 인천 가좌국민체육센터 청소 공고는 적용 행을 두 문장에서 직접 지목합니다.
# '[별표1] 4. 추정가격 2억원 미만인 일반용역'과 조각난 '[별표 1의 4.' 가 같은 행을
# 가리키므로, 업무 목록 보충(단순노무)보다 공고문이 명시한 행의 세부유형을 먼저 씁니다.
def test_incheon_explicit_annex_row_wins_over_worklist() -> None:
    verdict = _judge(
        date(2026, 5, 26),
        (
            (
                "가좌국민체육센터 청소 위탁관리 전자입찰 공고문.pdf",
                "쪽 2",
                "5. 예정가격 및 계약상대자 결정\n"
                "○ 예정가격은 기초금액의 ± 3% 범위 내에서 작성된 15개의 예비가격 중 입찰에 "
                "참여하는 각 업체가 2개씩 선택한 후, 가장 많이 선택한 4개의 예비가격을 "
                "산술평균한 금액으로 결정합니다.\n"
                "○ 적격심사 평가기준은 ｢인천광역시 일반용역 적격심사 세부기준(2025.12.08.)｣ "
                "[별표1]\n"
                "4. 추정가격 2억원 미만인 일반용역 에 의해 심사하며, 예정가격 이하로서 "
                "낙찰하한율\n"
                "(예정가격의 87.745%) 이상 금액 중 최저가격으로 입찰한 자 순으로 적격심사하여\n"
                "종합평점이 95점 이상인 자를 낙찰자로 결정합니다.",
            ),
            (
                "가좌국민체육센터 청소 위탁관리 전자입찰 공고문.pdf",
                "쪽 3",
                "○ 당해 용역 적격심사에 적용되는 세부기준은 아래와 같습니다.\n"
                "1) 평가기준: 인천광역시 일반용역 적격심사 세부기준\n"
                "[별표 1의 4. 추정가격 2억원 미만인 일반용역]",
            ),
            (
                "가좌국민체육센터 청소 위탁관리 용역 과업지시서.pdf",
                "문단 0",
                "가좌국민체육센터 건물 및 주변 청소 4명",
            ),
        ),
    )
    assert verdict.verdict == "qualification"
    assert verdict.rule_key == "SERVC_LOCAL_INCHEON_20251224_ATTACH_01"


# 청주시 시내버스 종점지 청소 공고는 청소 대상 시설 이름에 '버스'가 들어갑니다.
# 낱말 하나로 전문·특수 용역이라 막지 않고, 과업지시서 목록(주차장·휴게실·화장실
# 청소)과 용역명 줄로 판정해 형제 '종점지 청소' 공고와 같이 단순노무 행을 고릅니다.
def test_bus_terminal_cleaning_gets_simple_labor_row() -> None:
    verdict = _judge(
        date(2026, 11, 25),
        (
            (
                "(공고문) 2027년 청주시 시내버스 종점지 청소용역.hwp",
                "문단 0",
                "2027년 청주시 시내버스 종점지 청소용역 입찰공고",
            ),
            (
                "(공고문) 2027년 청주시 시내버스 종점지 청소용역.hwp",
                "문단 1",
                "가. 용역명: 2027년 청주시 시내버스 종점지 청소용역",
            ),
            (
                "(공고문) 2027년 청주시 시내버스 종점지 청소용역.hwp",
                "문단 2",
                "나. 예정가격 이하로 유효하게 입찰한 업체 중 최저가 입찰자 순으로"
                "(낙찰하한율 87.745%이상)적격심사하여 95점 이상인 업체를 낙찰자로 결정합니다.",
            ),
            (
                "(공고문) 2027년 청주시 시내버스 종점지 청소용역.hwp",
                "문단 3",
                "다. 적격심사 세부평가는「충청북도 일반용역 적격심사 세부기준」"
                "(충청북도 공고 제2023-1428호, 2023.10.18.)의 별표1 적격심사항목 및 "
                "배점한도(추정가격 5억원 미만 2억원 이상)을 적용하여 평가합니다.",
            ),
            (
                "과업지시서.hwp",
                "문단 0",
                "종점지 주차장, 휴게실, 화장실 청소 및 쓰레기 정리",
            ),
        ),
    )
    assert verdict.verdict == "qualification"
    assert verdict.rule_key == "SERVC_LOCAL_CB_20231020_SIMPLE_LABOR"


# 공고문이 인쇄한 낙찰하한율이 별표 1 의 두 행 가운데 한 행의 구간 율과만 같으면 그
# 행을 고릅니다. 서울 5억~2억 구간에서 단순노무 외 행은 86.745, 단순노무 행은 87.745
# 이므로, 인쇄 율 87.745 는 단순노무 행을 가리킵니다(R26BK01341171_000 유형).
def test_seoul_five_eok_band_printed_simple_rate_selects_simple_row() -> None:
    verdict = _judge(
        date(2026, 2, 19),
        (
            (
                "공고문.hwp",
                "문단 0",
                "다. 본 용역은 적격심사 대상 용역으로서 낙찰자 결정은 지방자치단체를 당사자로 "
                "하는 계약에 관한 법률 시행령 제42조에 의거 예정가격 이하로써 낙찰하한율 이상 "
                "최저가격으로 입찰한 자의 순으로 『서울특별시 일반용역 적격심사 세부기준』"
                "추정가격 5억원미만 2억원 이상인 용역에 따라 심사하여 종합평점 95점 이상을 "
                "얻은 자를 낙찰자로 결정합니다.(낙찰하한율 87.745%)",
            ),
            (
                "과업지시서.hwp",
                "문단 0",
                "가. 하수시설물 작업원 인력은 단순노무자 7명을 배치하여야 한다.",
            ),
        ),
    )
    assert verdict.verdict == "qualification"
    assert verdict.rule_key == SEOUL_SIMPLE_ID


# 같은 5억~2억 구간이라도 공고문이 인쇄한 율이 86.745 면 단순노무 외 행을 그대로
# 씁니다. 인쇄 율이 단순노무 행과 맞지 않는데도 행을 바꾸지 않는지 고정합니다.
def test_seoul_five_eok_band_printed_general_rate_keeps_general_row() -> None:
    verdict = _judge(
        date(2025, 12, 15),
        (
            (
                "공고문.hwp",
                "문단 0",
                "다. 본 용역은 적격심사 대상 용역으로 「서울특별시 일반용역 적격심사 "
                "세부기준」<별표1> '3. 추정가격 5억 원 미만 2억 원 이상인 용역'에 따라 "
                "심사하며 낙찰하한율(86.745%) 이상 최저가격으로 입찰한 순으로 종합평점이 "
                "95점 이상을 얻은 자를 낙찰자로 결정합니다.",
            ),
        ),
    )
    assert verdict.verdict == "qualification"
    assert verdict.rule_key == SEOUL_GENERAL_ID


# 서울 2억 미만 구간은 단순노무 외 행과 단순노무 행의 율이 87.745 로 같아 인쇄 율만으로
# 행을 가를 수 없습니다. 공고문이 '단순노무에 의한 용역으로 평가'한다고 밝히면
# 단순노무 행을 고릅니다(R26BK01360712_000·R26BK01364984_000 유형).
def test_seoul_under_two_eok_simple_declaration_selects_simple_row() -> None:
    verdict = _judge(
        date(2026, 2, 27),
        (
            (
                "공고문.hwp",
                "문단 0",
                "다. 본 용역은 적격심사 대상 용역으로서 「지방자치단체를 당사자로 하는 계약에 "
                "관한 법률 시행령」 제42조 및 「서울특별시 일반용역 적격심사 세부기준」 "
                "<추정가격 2억원 미만인 용역>에 따라 낙찰하한율(87.745%) 이상 최저가격으로 "
                "입찰한 순으로 적격심사 하여 종합평점이 95점 이상인 자를 낙찰자로 결정합니다.",
            ),
            (
                "공고문.hwp",
                "문단 1",
                "나) 입찰가격(90점) : 단순노무에 의한 용역으로 평가",
            ),
        ),
    )
    assert verdict.verdict == "qualification"
    assert verdict.rule_key == SEOUL_SIMPLE_ID


# 율이 같은 2억 미만 구간에서 과업지시서가 단순노무자 배치를 밝히는 경우도 단순노무
# 행을 고릅니다(R26BK01414607_000 유형).
def test_seoul_under_two_eok_task_spec_simple_staffing_selects_simple_row() -> None:
    verdict = _judge(
        date(2026, 3, 23),
        (
            (
                "공고문.pdf",
                "쪽 3",
                "다. 본 용역은 적격심사 대상 용역으로서 『서울특별시 일반용역 적격심사 "
                "세부기준』추정가격 2억원 미만인 용역에 따라 심사하여 종합평점 95점 이상을 "
                "얻은 자를 낙찰자로 결정합니다.(낙찰하한율 87.745%)",
            ),
            (
                "과업지시서.hwp",
                "문단 0",
                "가. 포장도로 작업원 인력은 단순노무자 4명을 배치하여야 한다.",
            ),
        ),
    )
    assert verdict.verdict == "qualification"
    assert verdict.rule_key == SEOUL_SIMPLE_ID


# 2억 미만 구간에서 인쇄 율만 있고 단순노무 행 지목이 없으면 두 행의 율이 같으므로
# 종전처럼 단순노무 외 행을 둡니다. 인쇄 율만으로 행을 바꾸지 않는지 고정합니다.
def test_seoul_under_two_eok_same_rate_without_declaration_keeps_general_row() -> None:
    verdict = _judge(
        date(2026, 5, 13),
        (
            (
                "공고문.hwp",
                "문단 0",
                "라. 본 입찰은 적격심사 대상 용역으로 서울특별시 일반용역 적격심사 세부기준의 "
                "추정가격 2억원 미만인 용역을 적용하며, 낙찰하한율(87.745%) 이상 최저가격으로 "
                "입찰한 자 중 종합평점이 95점 이상인 자를 낙찰자로 결정합니다.",
            ),
        ),
    )
    assert verdict.verdict == "qualification"
    assert verdict.rule_key == SEOUL_GENERAL_ID


# 근로자파견사업(업종코드 1172)으로 등록한 업체가 수행하는 수행기사(운전직) 파견
# 용역은 파견 인력의 업무가 단순 노무뿐이므로 단순노무 행 대상입니다. 청소·경비 업무
# 낱말이 없어도 파견 표기와 직종 낱말을 함께 읽어 행을 정합니다.
def test_dispatch_driver_gets_simple_labor_row() -> None:
    verdict = _judge(
        date(2026, 10, 7),
        (
            (
                "입찰공고문.pdf",
                "문단 0",
                "세종문화회관 기관장 수행기사(운전직) 파견 용역",
            ),
            (
                "입찰공고문.pdf",
                "문단 1",
                "나. 「국가종합전자조달시스템 입찰참가자격등록규정」에 따라 입찰서 제출 마감일 "
                "전일까지 국가종합전자조달시스템(나라장터)에 '근로자파견사업(업종코드 1172)'"
                "으로 입찰참가자격을 등록한 자",
            ),
            (
                "입찰공고문.pdf",
                "문단 2",
                "라. 본 입찰은 적격심사 대상 용역으로 「서울시 일반용역 적격심사 세부기준」"
                "추정가격 2억원 미만인 용역 적용하며 낙찰하한율은 87.745%이고 종합평점이 "
                "95점 이상인 자를 낙찰자로 결정합니다.",
            ),
            (
                "입찰공고문.pdf",
                "문단 3",
                "마. 서류제출 안내: 서울특별시 일반용역 적격심사 세부기준에 따른 서류를 "
                "제출합니다.",
            ),
        ),
    )
    assert verdict.verdict == "qualification"
    assert verdict.rule_key == "SERVC_LOCAL_SEOUL_20240812_SIMPLE_LABOR"
