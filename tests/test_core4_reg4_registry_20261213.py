"""core4 4차 원문 조사 판정과 시험 빈틈 2건 고정 시험 (2026-12-13).

`docs/analysis/core4_src4_20261213.md` 결론을 공고문 문단으로 재현합니다.

- 경기도 예규 제751호(시행 2026-04-15) 별표 1-1 을 적용 기준으로 인용한
  생활폐기물 수집·운반 공고는 751 판 규칙 키를 냅니다. 751 판은 748 판과 값이
  같아 공고일 자동 선택에는 넣지 않고, 인용 문장이 751호와 별표 1-1 을 함께
  지목했는데 다른 경로가 키를 내지 못할 때만 붙습니다.
- 전남광주통합특별시 일반용역 적격심사 세부지침 별표 1-1(청소·시설물경비·
  시설물관리용역)을 인용한 공고는 통합 지침 시설분야 규칙 키를 냅니다.
- 인천광역시 예규 제484호 별표 1 '5억원 미만 2억원 이상' 인용이 발령일에서
  끊기고 입찰가격·신인도에 단순노무용역 배점기준을 적용한다고 밝힌 공고는 484호
  단순노무 판본 키를 냅니다.
- 서울특별시 일반용역 적격심사 세부기준만 인용하고 별표 1 금액 구간을 함께 적은
  공고는 인쇄 낙찰하한율 87.745% 로 단순노무 행을 고릅니다.
- 울산광역시 일반용역 적격심사 세부기준 별표 1 3번 구간을 '[단순노무용역]'으로
  지목한 공고는 울산 단순노무 규칙 키를 냅니다.

새 심볼은 시험 함수 안에서 읽지 않고 기존 판정 함수만 씁니다. 기준 코드에서
수집 오류가 아니라 단언 실패가 되게 하기 위해서입니다.
"""

from __future__ import annotations

from datetime import date

from src.app.services.method_reclass_rules import TextSegment, judge_notice_texts

GG_751_SIMPLE_ID = "SERVC_LOCAL_GG_20260415_ATTACH_1_1"
JNGJ_FACILITY_ID = "SERVC_LOCAL_JNGJ_20260716_ATTACH_01"
INCHEON_484_SIMPLE_ID = "SERVC_LOCAL_INCHEON_20241204_SIMPLE_LABOR"
SEOUL_SIMPLE_ID = "SERVC_LOCAL_SEOUL_20240812_SIMPLE_LABOR"
ULSAN_SIMPLE_ID = "SERVC_LOCAL_ULSAN_20220810_SIMPLE_LABOR"


def _judge(notice_date: date, paragraphs: tuple[str, ...]) -> object:
    segments = [
        TextSegment("입찰공고문.hwp", f"문단 {index}", text)
        for index, text in enumerate(paragraphs)
    ]
    return judge_notice_texts(segments, notice_date=notice_date)


def test_gg_751_annex_1_1_notice_uses_751_rule() -> None:
    """경기도 751호 별표 1-1 인용 공고가 751 판 규칙 키를 냅니다.

    인용이 PDF 쪽 경계에서 '예규제'와 '751호'로 끊긴 실제 형태를 두 문단으로
    재현합니다. 748 판과 값이 같아 공고일 자동 선택은 748 판에 두고, 이 인용만
    751 판 키를 고르는지 고정합니다.
    """
    verdict = _judge(
        date(2026, 11, 30),
        (
            "가. 용 역 명 : 2026년 생활폐기물 수집·운반 용역",
            "나. 적격심사기준 및 낙찰자결정은 “경기도 일반용역 적격심사 세부기준 지침"
            "[경기도 예규 제",
            "751호(2026. 4. 15.) <별표 1-1>단순노무 용역 적격심사 세부기준 "
            "추정가격 10억원 이상인 용역”이 적용됩니다.",
            "본 입찰은 적격심사 대상 용역입니다.",
        ),
    )
    assert verdict.verdict == "qualification"
    assert verdict.rule_key == GG_751_SIMPLE_ID


def test_gwangju_joint_annex_1_1_notice_uses_facility_rule() -> None:
    """전남광주통합특별시 별표 1-1 시설분야 인용 공고가 통합 지침 규칙 키를 냅니다."""
    verdict = _judge(
        date(2026, 11, 16),
        (
            "가. 용 역 명 : 2027년 광주음악산업진흥센터 시설물관리(경비·청소) 용역",
            "다. 적격심사 대상 용역입니다. 적격심사 기준은 전남광주통합특별시 일반용역 "
            "적격심사 세부지침 [별표 1-1] 청소, 시설물경비, 시설물관리용역 적격심사 "
            "항목 및 배점한도 5억원미만 2억원이상을 적용합니다.",
            "다. 입찰자 중 예정가격 이하로서 낙찰하한율(87.745%) 이상 최저가 입찰자 "
            "순으로 심사하여 종합평점이 95점 이상인 최저가 입찰자를 낙찰자로 "
            "결정합니다.",
        ),
    )
    assert verdict.verdict == "qualification"
    assert verdict.rule_key == JNGJ_FACILITY_ID


def test_incheon_484_split_citation_simple_labor_clause_uses_484_simple_rule() -> None:
    """인천 484호 별표 1 인용이 끊기고 단순노무 단서가 있으면 484호 단순노무 키입니다."""
    verdict = _judge(
        date(2025, 12, 16),
        (
            "가. 용 역 명 : 2026년 인천관광공사 근로자 파견 용역",
            "가. 적격심사 심사기준은 「인천광역시 일반용역 적격심사 세부기준"
            "(인천광역시 예규 제484호, 2024. 11. 18.) 별표 1 \u2018추정가격 5억원 미만 "
            "2억원 이상인 일반용역\u2019」을 적용합니다.",
            "    ※ 입찰가격 평가 및 신인도 평가 시 \u2018단순노무용역\u2019 해당 배점기준 적용",
            "나. 낙찰자는 예정가격 이하 입찰자 중 낙찰하한율(87.745%) 이상 최저가로 "
            "입찰한 업체 순으로 적격심사를 실시하여 종합평점이 95점 이상인 자로 "
            "결정합니다.",
        ),
    )
    assert verdict.verdict == "qualification"
    assert verdict.rule_key == INCHEON_484_SIMPLE_ID


def test_seoul_r26bk01815358_gap_uses_simple_labor_rule() -> None:
    """서울 1815358 공고의 별표 1 구간 인용과 인쇄 하한율이 단순노무 행을 고릅니다."""
    verdict = _judge(
        date(2026, 11, 11),
        (
            "가. 용 역 명 : 2027년 DDP패션몰 보안 및 안전관리 대행 용역",
            "라. 당해 용역 적격심사에 적용되는 세부기준은 아래와 같습니다."
            "(상세내용은「서울특별시 일반용역 적격심사 세부기준」원문 참고) "
            "○ 평가기준 : <별표1> 2. 추정가격 10억원미만 5억 원 이상인 용역",
            "다. 본 입찰은 적격심사 대상으로 「서울특별시 일반용역 적격심사 "
            "세부기준」 (2024.8.12. 시행)을 적용하여 적격심사대상자 중 예정가격 "
            "이하로서 낙찰하한율 87.745%이상 최저가격으로 입찰한 순으로 "
            "적격심사하여 종합평점 95점 이상을 얻은 자를 낙찰자로 결정합니다.",
        ),
    )
    assert verdict.verdict == "qualification"
    assert verdict.rule_key == SEOUL_SIMPLE_ID


def test_ulsan_r26bk01859944_gap_uses_simple_labor_rule() -> None:
    """울산 1859944 공고의 별표 1 3번 구간 '[단순노무용역]' 지목이 단순노무 키를 냅니다."""
    verdict = _judge(
        date(2026, 11, 26),
        (
            "가. 용 역 명 : 2027~2028년도 울산도시공사 사옥관리(경비·미화) 용역",
            "나. 낙찰자 결정은 예정가격 이하 낙찰하한율(87.745%) 이상 최저가 입찰자 "
            "순으로 「울산광역시 일반용역 적격심사 세부기준」(울산광역시 공고 "
            "제2022-1100호, 2022. 8. 10. 시행) [별표1] 일반용역 적격심사, "
            "3. 추정가격 5억원 미만 2억원 이상인 일반용역[단순노무용역] "
            "평가기준에 의거 평가한 결과 종합평점이 95점 이상인 자를 낙찰자로 "
            "결정하고, 95점을 얻지 못하면 차순위 최저가 입찰자를 같은 방식으로 "
            "심사하여 결정합니다",
        ),
    )
    assert verdict.verdict == "qualification"
    assert verdict.rule_key == ULSAN_SIMPLE_ID
