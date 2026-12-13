"""4개 업종(위생관리) 서울 폐기물처리용역 기준 인용 공고의 키 판정 기록 시험 (2026-12-14).

정본:
 - .orca/capsules/task_core4_seoulwaste_20261214/capsule.yaml
 - docs/analysis/core4_instreg_20261213.md 3절·5절 (서울 폐기물처리용역 기준 미등록 기록)
 - docs/analysis/core4_seoulwaste_20261214.md (원문 줄 인용과 판정)

공고 R26BK01897527_000(2027~2028년 공중화장실등 청소용역, 공고일 2026-12-11)은 적용 기준으로
「서울특별시 폐기물처리용역 적격심사 세부기준」(별표1) 3. 구간을 지목합니다. 다만 인쇄된
평가기준(낙찰하한율 87.745%, 평점 70-20x|88-투찰률|, 입찰가격 70점, 지역업체 참여도 3점,
최근 5년 청소용역 이행실적, 기준비율 N74-76)은 서울특별시 일반용역 적격심사 세부기준 별표
3구간 단순노무 행과 값이 같고, 인용한 폐기물처리용역 기준 별표1 3구간(이행실적 및 능력 20점·
재무상태 10점·입찰가격 70점, 지역업체 참여도 항목 없음)과는 다릅니다. 규칙 키는 하한율·평점
산식·배점·통과점수를 정하는 값이므로 인쇄값이 맞는 현행 키를 유지합니다(판정 (a)).

이 시험은 그 판정을 고정합니다. (1) 대상 공고가 서울특별시 일반용역 단순노무 행 키를 받는지,
(2) 그 규칙의 5억원 미만 2억원 이상 구간 값이 공고 인쇄값과 같은지 확인합니다. 코드 동작을
바꾸지 않았으므로 기준 코드에서도 통과합니다.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

NOTICE_DATE = date(2026, 12, 11)
SEOUL_SIMPLE_LABOR = "SERVC_LOCAL_SEOUL_20240812_SIMPLE_LABOR"

_NOTICE = "2027~2028년 공중화장실등 청소용역 공고문(최종).hwpx"
_TASK_SPEC = "과업지시서.hwpx"
# 원문 추출본 R26BK01897527_000 공고문[문단 56]입니다.
_CITATION = (
    "○ 적격심사는 「서울특별시 폐기물처리용역 적격심사 세부기준」 (별표1) 3. 추정가격 5억 원 "
    "미만 2억 원 이상인 용역(단순노무에 의한 용역)이 적용되며, 예정가격이하로서 "
    "낙찰하한율(87.745%)이상의 최저가로서 입찰자 순으로 적격심사하여 종합평점이 95점 이상인 "
    "자를 낙찰자로 결정합니다. 종합평점 95점이 안되면 차순위 최저가 입찰자를 같은 방식으로 "
    "심사결정 합니다."
)
# 같은 공고의 나머지 문단(23·54·58·65·68·69·70)과 과업지시서[문단 2·10]를 원문 추출본에서
# 그대로 옮겼습니다.
_NOTICE_SEGMENTS = (
    (_NOTICE, "문단 23", "적격심사 대상(낙찰하한율 87.745%, 단순노무)"),
    (_NOTICE, "문단 54", "○ 본 용역은 적격심사대상입니다."),
    (_NOTICE, "문단 56", _CITATION),
    (
        _NOTICE,
        "문단 58",
        "1) 이행실적: 입찰공고일 기준 최근 5년 이내 완성(준공)된 청소용역 이행실적으로 "
        "당해용역 금액(241,964,320원) 기준으로 평가",
    ),
    (
        _NOTICE,
        "문단 65",
        "※ 기준비율은 최근년도 한국은행 발행 기업경영분석 자료의 “N74-76 사업시설관리, "
        "사업지원 및 임대서비스업(중소기업)”을 적용합니다.",
    ),
    (_NOTICE, "문단 68", "3) 지역업체 참여도: 공동수급을 허용하지 않으므로 배점한도(3점) 부여"),
    (_NOTICE, "문단 69", "4) 입찰가격: 단순노무에 의한 용역"),
    (_NOTICE, "문단 70", "※ 평점 = 70-20 x l(88/100-입찰가격/예정가격)x100l"),
    (_TASK_SPEC, "문단 2", "(건명: 2027~2028년 공중화장실등 청소 용역)"),
    (
        _TASK_SPEC,
        "문단 10",
        "나. 인력투입시기 및 규모 등은 발주기관의 사정에 따라 변경할 수 있으며, "
        "과업량(개소수 등) 또는 계약조건의 변경이 필요한 경우 발주기관과 계약상대자가 "
        "협의하여 처리한다.",
    ),
)


def _judge(segments: tuple[tuple[str, str, str], ...], notice_date: date | None):
    from src.app.services.method_reclass_rules import TextSegment, judge_notice_texts

    prepared = [TextSegment(file_name, location, text) for file_name, location, text in segments]
    return judge_notice_texts(prepared, notice_date=notice_date)


def test_target_notice_keeps_seoul_simple_labor_key() -> None:
    """폐기물처리용역 기준을 인용한 대상 공고가 서울 일반용역 단순노무 행 키를 유지한다."""
    verdict = _judge(_NOTICE_SEGMENTS, NOTICE_DATE)
    assert verdict.verdict == "qualification"
    assert verdict.rule_key == SEOUL_SIMPLE_LABOR
    assert str(verdict.pass_score) == "95"


def test_rule_band_matches_notice_printed_values() -> None:
    """규칙의 5억원 미만 2억원 이상 구간 값이 공고 인쇄값(70·20·88·87.745·95)과 같다."""
    from src.app.services import evaluation_rules_local as registry

    rule = next(item for item in registry.LOCAL_RULES if item.rule_id == SEOUL_SIMPLE_LABOR)
    band = next(item for item in rule.price_bands if str(item.max_price_score) == "70")
    assert str(band.upper_bound) == "500000000"
    assert str(band.multiplier) == "20"
    assert str(band.base_rate) == "0.88"
    assert str(rule.lwlt_rate) == "87.745"
    assert {str(item.pass_threshold) for item in rule.threshold_bands} == {"95"}


def test_rule_flat_zone_matches_printed_88_25_clause() -> None:
    """규칙의 평탄 구간이 원문 별표의 '88.25% 이상 65점'과 같다."""
    from src.app.services import evaluation_flat_zones as flat_zones

    zone = flat_zones._FLAT_ZONES[SEOUL_SIMPLE_LABOR][Decimal("500000000")]
    assert str(zone.flat_ratio) == "0.8825"
    assert str(zone.flat_score) == "65"
