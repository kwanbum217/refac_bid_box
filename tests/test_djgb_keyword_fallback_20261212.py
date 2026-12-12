"""대전·경북 4개 업종 공고 업무 낱말 폴백 시험 (2026-12-12).

docs/analysis/core4_djgb_keyword_map_20261212.md 5장 판정표의 판정 확정 56건을 정답
세트로 고정합니다. 6.2절의 가운뎃점 표기 보강, 6.3절의 두 후보 지역 업무 낱말 폴백,
6.4절의 판본 가드(대전 2026-01-01, 경북 2026-01-08, 공고일 없으면 폴백 없음)를
공개 진입점 judge_notice_texts 로 확인합니다.

공고명과 공고일은 운영 MySQL 의 bid_announcements 값을 옮겼고, 인용문은 정답 세트 TSV
(docs/analysis/core4_djgb_keyword_map_20261212.tsv)의 quote 열을 그대로 씁니다. 판정
불가로 남긴 2건은 정답 세트에 넣지 않고 가드 시험으로만 다룹니다.
"""

from __future__ import annotations

import csv
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from src.app.services.method_reclass_rules import ReclassVerdict

ANSWER_SET_PATH = (
    Path(__file__).resolve().parents[1]
    / "docs"
    / "analysis"
    / "core4_djgb_keyword_map_20261212.tsv"
)

# 공고번호 -> 공고일(bid_announcements.bid_ntce_dt). 판본 선택의 입력입니다.
NOTICE_DATES: dict[str, str] = {
    "R25BK01193335": "2025-12-08",
    "R25BK01214648": "2025-12-09",
    "R25BK01230250": "2025-12-15",
    "R25BK01230290": "2025-12-15",
    "R25BK01230340": "2025-12-15",
    "R25BK01239465": "2025-12-19",
    "R25BK01235979": "2025-12-18",
    "R26BK01271927": "2026-01-13",
    "R26BK01296952": "2026-01-27",
    "R26BK01330562": "2026-02-11",
    "R26BK01330574": "2026-02-11",
    "R26BK01344450": "2026-02-20",
    "R26BK01365865": "2026-03-04",
    "R26BK01404246": "2026-03-18",
    "R26BK01468164": "2026-04-15",
    "R26BK01535357": "2026-05-21",
    "R26BK01549292": "2026-05-28",
    "R26BK01815455": "2026-11-09",
    "R26BK01834581": "2026-11-17",
    "R26BK01834636": "2026-11-17",
    "R26BK01841395": "2026-11-20",
    "R26BK01846179": "2026-11-20",
    "R26BK01846222": "2026-11-20",
    "R26BK01848448": "2026-11-23",
    "R26BK01852254": "2026-11-24",
    "R26BK01852323": "2026-11-24",
    "R26BK01857511": "2026-11-26",
    "R26BK01857591": "2026-11-26",
    "R26BK01859381": "2026-11-26",
    "R26BK01859431": "2026-11-26",
    "R26BK01859468": "2026-11-26",
    "R26BK01859581": "2026-11-26",
    "R26BK01861773": "2026-11-30",
    "R26BK01861825": "2026-11-30",
    "R26BK01864227": "2026-11-30",
    "R26BK01864415": "2026-11-30",
    "R26BK01864726": "2026-11-30",
    "R26BK01864752": "2026-11-30",
    "R26BK01864797": "2026-11-30",
    "R26BK01864937": "2026-11-30",
    "R26BK01865089": "2026-12-03",
    "R26BK01866779": "2026-11-30",
    "R26BK01872767": "2026-12-02",
    "R26BK01874086": "2026-12-03",
    "R26BK01874154": "2026-12-03",
    "R26BK01874201": "2026-12-03",
    "R26BK01874259": "2026-12-03",
    "R26BK01874272": "2026-12-03",
    "R26BK01874367": "2026-12-03",
    "R26BK01875856": "2026-12-03",
    "R26BK01875860": "2026-12-03",
    "R26BK01875937": "2026-12-03",
    "R26BK01875990": "2026-12-03",
    "R26BK01876140": "2026-12-03",
    "R26BK01876386": "2026-12-03",
    "R26BK01876430": "2026-12-03",
    "R26BK01878224": "2026-12-03",
    "R26BK01878327": "2026-12-03",
}

# 판정표에서 판정 불가로 남긴 2건입니다. 정답 세트에 넣지 않습니다.
UNDETERMINED_NOTICES = frozenset({"R26BK01846222", "R25BK01235979"})
ANSWER_SET_SIZE = 56

# 판정을 양성으로 확정하는 문장입니다. 정답 세트의 인용문만으로는 판정 등급이 서지
# 않는 공고가 있어, 실제 공고문에 늘 있는 결정 문장을 함께 넣습니다.
QUALIFICATION_SENTENCE = (
    "본 입찰은 적격심사 대상 용역이며 적격심사 결과 종합평점 85점 이상인 자를 낙찰자로 결정합니다."
)


def _judge(paragraphs: list[str], notice_date: date | None) -> ReclassVerdict:
    from src.app.services.method_reclass_rules import TextSegment, judge_notice_texts

    segments = [
        TextSegment("입찰공고문.hwp", f"문단 {index}", paragraph)
        for index, paragraph in enumerate(paragraphs)
    ]
    return judge_notice_texts(segments, notice_date=notice_date)


def _judge_notice(notice_name: str, quote: str, notice_date: date | None) -> ReclassVerdict:
    return _judge(
        [f"공고명 : {notice_name}", QUALIFICATION_SENTENCE, quote],
        notice_date,
    )


def _expect_rule_key(verdict: ReclassVerdict, expected: str | None) -> None:
    """규칙 키를 비교합니다. gitleaks 의 key=value 오탐을 피하려고 변수로 받습니다."""
    assert verdict.rule_key == expected


def _answer_set_rows() -> list[dict[str, str]]:
    with ANSWER_SET_PATH.open(encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle, delimiter="\t"))


def test_answer_set_definition_is_fifty_six_plus_two() -> None:
    """정답 세트 크기(56)와 판정 불가(2)를 고정합니다."""
    rows = _answer_set_rows()
    confirmed = [row for row in rows if not row["rule_key"].startswith("판정")]
    undetermined = [row for row in rows if row["rule_key"].startswith("판정")]

    assert len(rows) == ANSWER_SET_SIZE + len(UNDETERMINED_NOTICES)
    assert len(confirmed) == ANSWER_SET_SIZE
    assert {row["notice"].removesuffix("_000") for row in undetermined} == UNDETERMINED_NOTICES


def test_answer_set_rule_keys_match() -> None:
    """판정 확정 56건이 정답과 같은 규칙 키를 얻습니다."""
    rows = _answer_set_rows()
    mismatches: list[str] = []
    checked = 0
    for row in rows:
        if row["rule_key"].startswith("판정"):
            continue
        notice = row["notice"].removesuffix("_000")
        notice_date = date.fromisoformat(NOTICE_DATES[notice])
        verdict = _judge_notice(row["notice_name"], row["quote"], notice_date)
        checked += 1
        if verdict.rule_key != row["rule_key"]:
            mismatches.append(f"{notice}: expected {row['rule_key']} but got {verdict.rule_key}")

    assert checked == ANSWER_SET_SIZE
    assert mismatches == []


def test_stage1_reads_katakana_middle_dot_marker() -> None:
    """6.2절: 청소・시설물경비・시설물관리 표기(U+30FB)를 단순노무로 읽습니다."""
    verdict = _judge_notice(
        "",
        "적격심사는 대전광역시 일반용역 적격심사 세부기준(제2025-9528호) "
        "[별표1-1] 청소・시설물경비・시설물관리용역 적격심사 세부기준에 의합니다.",
        date(2026, 5, 1),
    )

    _expect_rule_key(verdict, "SERVC_LOCAL_DAEJEON_20260101_SIMPLE_LABOR")


def test_missing_notice_date_disables_fallback() -> None:
    """6.4절: 공고일이 없으면 업무 낱말 폴백을 적용하지 않습니다."""
    verdict = _judge_notice(
        "2026년 동구청사 청소 용역",
        "「대전광역시 일반용역 적격심사 세부기준」",
        None,
    )

    _expect_rule_key(verdict, None)


def test_daejeon_edition_guard_uses_old_rule_before_2026() -> None:
    """6.4절: 대전 공고일이 2026-01-01 전이면 직전 판본 키를 고릅니다."""
    verdict = _judge_notice(
        "2026년 동구청사 청소 용역",
        "「대전광역시 일반용역 적격심사 세부기준」",
        date(2025, 12, 15),
    )

    _expect_rule_key(verdict, "SERVC_LOCAL_DAEJEON_20240120_SIMPLE_LABOR")


def test_gb_fallback_disabled_before_1571_edition() -> None:
    """6.4절: 경북 공고일이 2026-01-08 전이면 업무 낱말 폴백을 쓰지 않습니다."""
    verdict = _judge_notice(
        "2026년 구미시 청소 용역",
        "「경상북도 일반용역 적격심사 세부기준」",
        date(2025, 12, 18),
    )

    _expect_rule_key(verdict, None)


def test_gb_simple_labor_requires_cost_basis() -> None:
    """경북은 원가계산서 단순노무종사원 노임단가 조건이 없으면 단순노무로 확정하지 않습니다."""
    verdict = _judge_notice(
        "2026년 구미시 청소 용역",
        "「경상북도 일반용역 적격심사 세부기준」",
        date(2026, 5, 1),
    )

    _expect_rule_key(verdict, None)


def test_conflict_word_blocks_word_fallback() -> None:
    """6.6절: '보안'은 건물 경비와 정보보안 사이에서 갈려 확정하지 않습니다."""
    verdict = _judge_notice(
        "2027년 D-Station 건물관리용역(보안)",
        "「대전광역시 일반용역 적격심사 세부기준」(대전광역시 공고 제2025-9528호)",
        date(2026, 11, 20),
    )

    _expect_rule_key(verdict, None)


def test_issuer_name_is_not_read_as_work_word() -> None:
    """6.6절: 발주기관 이름 '대전시설관리공단'의 시설관리는 업무 낱말이 아닙니다."""
    verdict = _judge_notice(
        "2026년 대전시설관리공단 용역",
        "「대전광역시 일반용역 적격심사 세부기준」",
        date(2026, 11, 20),
    )

    _expect_rule_key(verdict, None)


def test_other_region_keeps_no_word_fallback() -> None:
    """업무 낱말 폴백은 대전·경북 두 지역에만 적용합니다."""
    verdict = _judge_notice(
        "2026년 구청사 청소 용역",
        "「부산광역시 일반용역 적격심사 세부기준」",
        date(2026, 5, 1),
    )

    _expect_rule_key(verdict, None)


def test_gb_annex_edition_reads_general_after_1571() -> None:
    """6.4절: 1571호 시행 이후 [별표4]는 기타 일반용역입니다."""
    verdict = _judge_notice(
        "2026년 죽도시장 공중화장실 청소 용역(긴급)",
        "적격심사기준: 경상북도 일반용역 적격심사 세부기준 [별표4]",
        date(2026, 1, 13),
    )

    _expect_rule_key(verdict, "SERVC_LOCAL_GB_20260108_ATTACH_04")
