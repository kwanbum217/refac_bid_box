"""조달청 일반용역 적격심사 세부기준 미등록 판본 2종 등록 시험 (2026-12-13).

정본:
 - .orca/capsules/task_core4_edition_20261213/capsule.yaml
 - .orca/evidence/core4_cite_20261213.md:216 (판본 미등록 3건)
 - docs/analysis/core4_edition_20261213.md (등록 값과 원문 인용)

CITE 조사가 미등록으로 지목한 두 판본을 원문으로 확인해 판본 레지스트리에 등록했습니다.
 (1) 조달청공고 제2026-15호(발령 2026-01-08, 부칙 시행 2026-03-01) - 별표 값이
     제2025-257호(PRE_20250901)와 같아 14개 별표를 기존 키에 연결했습니다.
 (2) 조달청공고 제2022-42호(발령 2022-02-10, 시행 2022-02-11~2023-04-30) - 별표 1
     고시금액 이상만 배점한도가 B 40 으로 제2023-53호(B 60/70, 5억원 축)와 달라
     SERVC_QUAL_PRE_20220211_ATTACH_07 로 새 규칙을 등록하고, 나머지 10개 별표는
     제2023-53호(PRE_20230501) 키에 연결했습니다.

이 시험은 (1) 두 판본의 발령·시행·종료일, (2) 2026-15호의 14개 별표 연결, (3) 2022-42호의
연결 10건과 새 규칙 1건, (4) 연결·신설 규칙의 배점·계수·통과점수·하한율이 원문 값 그대로인지,
(5) 새 벌이 날짜 구간 선택에 들어가지 않아 기존 판정이 바뀌지 않는지, (6) 대상 공고 3건의
판정이 등록 전과 같이 유지되는지 확인합니다. 다만 R26BK01533291 은 이 브랜치의 행 규칙
(ROWIMPL G5)이 문단 159 가 지목한 별표 2 시설분야 행 키를 회복하므로, 기대 키를 비우지
않고 등록된 연결 키 `SERVC_QUAL_PRE_20250901_ATTACH_01` 로 둡니다(8절 판정 참조).

새 심볼은 시험 함수 안에서 getattr 로 읽습니다. 기준 코드에서 수집 오류가 아니라 단언
실패가 되게 하기 위해서입니다.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from src.app.services import evaluation_rules

EDITION_2026_15 = "조달청공고 제2026-15호"
EDITION_2022_42 = "조달청공고 제2022-42호"
NEW_RULE_ID = "SERVC_QUAL_PRE_20220211_ATTACH_07"
# 제2026-15호 별표 2(시설분야)에 연결한 규칙입니다. 규칙 ID 접미는 별표 번호가 아닙니다.
PPS_PRE_FACILITY = "SERVC_QUAL_PRE_20250901_ATTACH_01"


def _edition(notice: str):
    lookup = getattr(evaluation_rules, "pps_servc_edition", None)
    assert lookup is not None, "판본 조회 함수가 없습니다."
    edition = lookup(notice)
    assert edition is not None, f"등록 판본을 찾지 못했습니다: {notice}"
    return edition


def _edition_rule_ids(notice: str) -> tuple[str, ...]:
    lookup = getattr(evaluation_rules, "pps_servc_edition_rule_ids", None)
    assert lookup is not None, "판본 규칙 키 조회 함수가 없습니다."
    return lookup(notice)


def _rules_by_id() -> dict[str, evaluation_rules.EvaluationRule]:
    rules: dict[str, evaluation_rules.EvaluationRule] = {}
    for collection in (
        evaluation_rules.PRE_20250901_RULES,
        evaluation_rules.PRE_20230501_RULES,
        getattr(evaluation_rules, "PPS_SERVC_EDITION_RULES", ()),
    ):
        rules.update({rule.rule_id: rule for rule in collection})
    return rules


def _judge(segments: tuple[tuple[str, str, str], ...], notice_date: date):
    from src.app.services.method_reclass_rules import TextSegment, judge_notice_texts

    prepared = [TextSegment(file_name, location, text) for file_name, location, text in segments]
    return judge_notice_texts(prepared, notice_date=notice_date)


def test_editions_carry_publication_and_effect_dates() -> None:
    editions = getattr(evaluation_rules, "PPS_SERVC_EDITIONS", None)
    assert editions is not None, "판본 레지스트리가 없습니다."
    by_key = {edition.notice_key: edition for edition in editions}
    assert set(by_key) == {"2026-15", "2022-42"}

    edition_15 = by_key["2026-15"]
    assert edition_15.notice_no == "조달청공고 제2026-15호"
    assert edition_15.promulgated == date(2026, 1, 8)
    assert edition_15.effective_from == date(2026, 3, 1)
    assert edition_15.effective_to == date(2026, 5, 25)

    edition_22 = by_key["2022-42"]
    assert edition_22.notice_no == "조달청공고 제2022-42호"
    assert edition_22.promulgated == date(2022, 2, 10)
    assert edition_22.effective_from == date(2022, 2, 11)
    assert edition_22.effective_to == date(2023, 4, 30)


def test_2026_15_links_all_fourteen_annexes_to_pre_20250901() -> None:
    edition = _edition(EDITION_2026_15)
    assert len(edition.annexes) == 14
    linked = {rule_id for annex in edition.annexes for rule_id in annex.rule_ids}
    expected = {
        f"SERVC_QUAL_PRE_20250901_ATTACH_{number:02d}"
        for number in (1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 15, 16, 17)
    }
    assert linked == expected
    assert all(annex.values_identical for annex in edition.annexes)
    assert set(_edition_rule_ids("제2026-15호")) == expected


def test_2022_42_links_ten_annexes_and_registers_one_new_rule() -> None:
    edition = _edition("조달청공고 제2022-42호, 2022. 2. 10.")
    linked = {rule_id for annex in edition.annexes for rule_id in annex.rule_ids}
    expected_linked = {
        f"SERVC_QUAL_PRE_20230501_ATTACH_{number:02d}"
        for number in (1, 2, 3, 4, 5, 6, 8, 9, 10, 11)
    }
    assert linked - {NEW_RULE_ID} == expected_linked
    assert NEW_RULE_ID in linked
    different = [annex for annex in edition.annexes if not annex.values_identical]
    assert [annex.rule_ids for annex in different] == [(NEW_RULE_ID,)]


def test_linked_and_new_rule_values_match_original_annexes() -> None:
    rules = _rules_by_id()

    facility_pre_2025 = rules["SERVC_QUAL_PRE_20250901_ATTACH_01"]
    assert facility_pre_2025.max_price_score_by_500m == (Decimal("70"), Decimal("60"))
    assert facility_pre_2025.multiplier == Decimal("5")
    assert facility_pre_2025.pass_threshold == Decimal("85")
    assert facility_pre_2025.lwlt_rate == Decimal("87.995")
    assert facility_pre_2025.base_rate == Decimal("0.91")

    facility_pre_2023 = rules["SERVC_QUAL_PRE_20230501_ATTACH_01"]
    assert facility_pre_2023.multiplier == Decimal("5")
    assert facility_pre_2023.pass_threshold == Decimal("85")
    assert facility_pre_2023.lwlt_rate == Decimal("87.995")

    new_rule = rules.get(NEW_RULE_ID)
    assert new_rule is not None, "새 규칙이 없습니다."
    assert new_rule.effective_date == "2022-02-11"
    assert new_rule.max_price_score == Decimal("40")
    assert new_rule.multiplier == Decimal("2")
    assert new_rule.pass_threshold == Decimal("85")
    assert new_rule.lwlt_rate == Decimal("80.495")
    assert new_rule.base_rate == Decimal("0.88")
    assert "B=40" in (new_rule.score_table_source or "")


def test_edition_rules_stay_out_of_regime_boundaries() -> None:
    edition_rules = getattr(evaluation_rules, "PPS_SERVC_EDITION_RULES", None)
    assert edition_rules is not None
    assert len(edition_rules) == 1
    assert all(rules is not edition_rules for _, rules in evaluation_rules.RULE_REGIME_BOUNDARIES)
    assert len(evaluation_rules.PRE_20230501_RULES) == 14
    assert len(evaluation_rules.PRE_20250901_RULES) == 14


def test_unknown_edition_returns_nothing() -> None:
    lookup = getattr(evaluation_rules, "pps_servc_edition", None)
    assert lookup is not None
    assert lookup("조달청공고 제2025-257호") is None
    assert _edition_rule_ids("조달청공고 제2025-257호") == ()


# 대상 공고 3건의 원문 인용 문단과 기대 키입니다. R26BK01338106_000 은 기준 이름과 인쇄율만
# 있고 별표·시설분야 지목이 없어 행을 가릴 근거가 없고, R26BK01382153_000 은 2022-42호를
# 인용하지만 별표를 지목하지 않아 두 공고 모두 키가 비어 있어야 합니다.
# R26BK01533291_000 은 문단 159 가 「조달청 일반용역 적격심사 세부기준(조달청공고
# 제2026-15호) [별표 2] 추정가격이 5억원 이상인 시설분야용역 적격심사 기준을 적용함」이라
# 지목하고, 문단 156 이 낙찰하한율 87.995%·종합평점 85점 이상을 적으므로 그 별표의 행 키가
# 맞습니다. 규칙 ID 접미 _ATTACH_nn 은 원문 별표 번호가 아닙니다(별표 2 시설분야 →
# ATTACH_01, 별표 6 보험 → ATTACH_02). 근거 판정은 docs/analysis/core4_rowimpl_20261213.md
# 8절에 있습니다.
_TARGET_NOTICES = (
    (
        "R26BK01338106_000",
        date(2026, 2, 13),
        (
            (
                "공고문",
                "문단 169",
                "나. 예정가격 이하로서 87.995%이상 최저가격으로 입찰한 자의 순으로「조달청 "
                "일반용역 적격심사 세부기준」(조달청공고 제2026-15호, 2026. 1. 8.)에 의"
                "거 심사하여 종합평점이 85점 이상인 자를 낙찰자로 결정합니다.",
            ),
        ),
        None,
    ),
    (
        "R26BK01533291_000",
        date(2026, 5, 20),
        (
            (
                "공고문",
                "문단 156",
                "4) 예정가격 이하 최저가 입찰자(낙찰하한율 87.995%) 순으로 심사하며, "
                "적격심사결과 종합평점이 85점 이상이면 낙찰자로 결정함",
            ),
            (
                "공고문",
                "문단 159",
                "7) 조달청 일반용역 적격심사 세부기준[시행 2026.01.08.] (조달청공고 "
                "제2026-15호, 2026.01.08. 일부개정) [별표 2] 추정가격이 5억원 이상인 "
                "시설분야용역 적격심사 기준을 적용함",
            ),
        ),
        PPS_PRE_FACILITY,
    ),
    (
        "R26BK01382153_000",
        date(2026, 3, 10),
        (
            (
                "공고문",
                "문단 44",
                "10-1. 본 입찰은 조달청 일반용역 적격심사 세부기준(조달청 공고 제2022-42호, "
                "2022. 2.10)에 의한 적격심사 대상입니다.",
            ),
        ),
        None,
    ),
)


def test_target_notices_keep_their_current_rule_keys() -> None:
    for notice, notice_date, segments, expected_key in _TARGET_NOTICES:
        verdict = _judge(segments, notice_date)
        assert verdict.verdict == "qualification", notice
        assert verdict.rule_key == expected_key, notice
