"""원문 근거로 별표를 확정한 재분류 공고의 rule_key 고정 시험.

조사 보고서 `docs/analysis/manual_reclass_evidence_20261203.md` 5.3 의 다섯 권장
경로를 검증합니다.

- 판정기(method_reclass_rules.py)는 원문에서 별표를 하나로 확정할 수 있을 때만
  rule_key 를 채우고, 근거가 모자라거나 여러 기준을 나열만 하면 비웁니다.
- 판별기(evaluation_rules.py)는 그 rule_key 를 공고일 판의 같은 별표로 고정하고,
  추정가격 띠는 DB presmptPrce 로 고릅니다. 원문 띠와 DB 가 충돌하면 수동 평가입니다.

새 모듈·새 심볼 import 는 시험 함수 안에서 합니다. 기준 코드에서 수집 오류가 아니라
단언 실패가 되게 하기 위해서입니다.
"""

from __future__ import annotations

from types import SimpleNamespace

LOCAL_INCHEON_CURRENT = "SERVC_LOCAL_INCHEON_20251224_ATTACH_01"
LOCAL_INCHEON_PREVIOUS = "SERVC_LOCAL_INCHEON_20241204_ATTACH_01"
LOCAL_GYEONGGI_WASTE = "SERVC_LOCAL_GG_20250808_ATTACH_1_3"
PPS_ACADEMIC_UNDER = "SERVC_QUAL_POST_20260526_ATTACH_06"
PPS_ACADEMIC_OVER = "SERVC_QUAL_POST_20260526_ATTACH_07"
PPS_FACILITY = "SERVC_QUAL_POST_20260526_ATTACH_01"
PPS_TECH = "SERVC_TECH_QUAL_ANNOUNCEMENT_LWLT"
PPS_TECH_PREVIOUS = "SERVC_TECH_QUAL_ANNOUNCEMENT_LWLT_PRE_20260526"
MOIS_ANNEX_01 = "SERVC_TECH_QUAL_MOIS_LOCAL_ATTACH_01"
MOIS_ANNEX_02 = "SERVC_TECH_QUAL_MOIS_LOCAL_ATTACH_02"
MOIS_ANNEX_03 = "SERVC_TECH_QUAL_MOIS_LOCAL_ATTACH_03"
MANUAL_EVALUATION = "MANUAL_EVALUATION"
RECLASS_MARKER = "RECLASS_ATTACHMENT"
RULE_SCOPE_REGION = "REGION"


def _judge(*segments: tuple[str, str, str]):
    from src.app.services.method_reclass_rules import TextSegment, judge_notice_texts

    return judge_notice_texts([TextSegment(*segment) for segment in segments])


def _decision(sentence: str) -> str:
    """양성(P1) 판정을 함께 넣어 rule_key 만 따로 볼 수 있게 합니다."""
    return f"{sentence} 적격심사를 거쳐 낙찰자를 결정합니다."


def _reclass(rule_key: str | None):
    return SimpleNamespace(verdict="qualification", rule_key=rule_key)


def _raw(
    *,
    service: str,
    announced: str,
    presmpt_prce: str = "400000000",
    institution_name: str = "인천광역시",
) -> dict:
    return {
        "prearngPrceDcsnMthdNm": "복수예가",
        "sucsfbidMthdNm": "제한적최저가(낙찰하한율)-제한적최저가(낙찰하한율)",
        "sucsfbidMthdCd": "낙030022",
        "srvceDivNm": service,
        "sucsfbidLwltRate": "87.745",
        "bidNtceDt": announced,
        "ntceInsttNm": institution_name,
        "dminsttNm": institution_name,
        "presmptPrce": presmpt_prce,
    }


# --------------------------------------------------------------------------- #
# (1) 기술용역 행안부 경로: 행안부 문구와 P.Q 대상/비대상(또는 재난복구)
# --------------------------------------------------------------------------- #


def test_mois_tech_pq_target_pins_annex_01() -> None:
    verdict = _judge(
        (
            "입찰공고문.pdf",
            "쪽 1",
            _decision(
                "지방자치단체 입찰시 낙찰자 결정기준 제2장의2 기술용역 적격심사 "
                "세부기준 [별표 1] 추정가격이 5억원 미만인 P.Q 대상 기술용역의 "
                "평가기준을 준용한다."
            ),
        )
    )
    assert verdict.verdict == "qualification"
    assert verdict.rule_key == MOIS_ANNEX_01


def test_mois_tech_pq_non_target_pins_annex_02() -> None:
    verdict = _judge(
        (
            "입찰공고문.pdf",
            "쪽 1",
            _decision(
                "지방자치단체 입찰시 낙찰자 결정기준 제2장의2 기술용역 적격심사 "
                "세부기준 [별표 2] 추정가격이 5억원 미만인 P.Q 비대상 기술용역의 "
                "평가기준을 준용한다."
            ),
        )
    )
    assert verdict.rule_key == MOIS_ANNEX_02


def test_mois_tech_disaster_recovery_pins_annex_03() -> None:
    verdict = _judge(
        (
            "입찰공고문.pdf",
            "쪽 1",
            _decision(
                "지방자치단체 입찰시 낙찰자 결정기준 제2장의2 기술용역 적격심사 "
                "세부기준 [별표 3] 재난복구 기술용역 평가기준을 준용한다."
            ),
        )
    )
    assert verdict.rule_key == MOIS_ANNEX_03


def test_mois_tech_without_pq_or_disaster_leaves_rule_key_empty() -> None:
    verdict = _judge(
        (
            "입찰공고문.pdf",
            "쪽 1",
            _decision(
                "지방자치단체 입찰시 낙찰자 결정기준 제2장의2 기술용역 적격심사 "
                "세부기준을 적용한다."
            ),
        )
    )
    assert verdict.verdict == "qualification"
    assert verdict.rule_key is None


# --------------------------------------------------------------------------- #
# (2) 기술용역 조달청 경로: 기준 이름 앞뒤의 적용·준용
# --------------------------------------------------------------------------- #


def test_pps_tech_applied_pins_technical_rule() -> None:
    verdict = _judge(
        (
            "입찰공고문.pdf",
            "쪽 1",
            _decision(
                "평가기준은 조달청 기술용역 적격심사 세부기준(조달청지침 제654호)을 적용한다."
            ),
        )
    )
    assert verdict.rule_key == PPS_TECH


def test_pps_tech_reference_list_does_not_pin() -> None:
    verdict = _judge(
        (
            "입찰공고문.pdf",
            "쪽 1",
            _decision(
                "입찰 참가자는 조달청 기술용역 적격심사 세부기준, 용역계약일반조건, "
                "입찰유의서를 숙지하여야 한다."
            ),
        )
    )
    assert verdict.verdict == "qualification"
    assert verdict.rule_key is None


# --------------------------------------------------------------------------- #
# (3) 일반용역 시·도 경로: 시·도 + 일반용역 + 세부기준/지침 + 세부유형 + 별표
# --------------------------------------------------------------------------- #


def test_local_general_waste_pins_region_annex() -> None:
    verdict = _judge(
        (
            "입찰공고문.pdf",
            "쪽 1",
            _decision(
                "적격심사기준은 경기도 일반용역 적격심사 세부기준지침(경기도예규 "
                "제748호) 『별표1-3: 폐기물처리용역 적격심사 세부기준』의 추정가격 "
                "10억원 이상 항목에 따라 적격심사를 한다."
            ),
        )
    )
    assert verdict.rule_key == LOCAL_GYEONGGI_WASTE


def test_local_general_missing_registered_service_type_leaves_rule_key_empty() -> None:
    """경남 단순노무 별표는 원문 산식 미확인으로 레지스트리에 없어 다른 별표로 근사하지 않습니다."""
    verdict = _judge(
        (
            "입찰공고문.pdf",
            "쪽 1",
            _decision(
                "적격심사기준은 경상남도 일반용역 등 적격심사 세부기준 "
                "『별표1: 단순노무용역 적격심사 세부기준』을 적용한다."
            ),
        )
    )
    assert verdict.verdict == "qualification"
    assert verdict.rule_key is None


def test_local_general_without_annex_does_not_pin() -> None:
    verdict = _judge(
        (
            "입찰공고문.pdf",
            "쪽 1",
            _decision("적격심사기준은 인천광역시 일반용역 적격심사 세부기준을 적용한다."),
        )
    )
    assert verdict.rule_key is None


# --------------------------------------------------------------------------- #
# (4) 일반용역 조달청 경로: 기준 + 적용 문맥 + 세부유형
# --------------------------------------------------------------------------- #


def test_pps_general_facility_pins_annex_01() -> None:
    verdict = _judge(
        (
            "입찰공고문.pdf",
            "쪽 1",
            _decision(
                "조달청 일반용역 적격심사 세부기준 [별표2] 추정가격 5억원 미만의 "
                "시설분야용역 평가기준을 적용한다."
            ),
        )
    )
    assert verdict.rule_key == PPS_FACILITY


def test_pps_general_academic_without_band_pins_lower_band_representative() -> None:
    verdict = _judge(
        (
            "입찰공고문.pdf",
            "쪽 1",
            _decision(
                "조달청 일반용역 적격심사 세부기준 [별표1] 학술연구용역 평가기준을 적용한다."
            ),
        )
    )
    assert verdict.rule_key == PPS_ACADEMIC_UNDER


def test_pps_general_academic_with_upper_band_pins_upper_annex() -> None:
    verdict = _judge(
        (
            "입찰공고문.pdf",
            "쪽 1",
            _decision(
                "조달청 일반용역 적격심사 세부기준의 학술연구용역 중 추정가격 "
                "고시금액 이상인 용역 평가기준을 적용한다."
            ),
        )
    )
    assert verdict.rule_key == PPS_ACADEMIC_OVER


def test_pps_general_academic_with_lower_band_stamps_declared_under() -> None:
    """'미만'을 명시한 키는 띠 미표기 키와 구분해 DB 가격으로 상위 띠를 고르지 않습니다."""
    verdict = _judge(
        (
            "입찰공고문.pdf",
            "쪽 1",
            _decision(
                "조달청 일반용역 적격심사 세부기준의 학술연구용역 중 추정가격 "
                "고시금액 미만인 용역 평가기준을 적용한다."
            ),
        )
    )
    assert verdict.rule_key == f"{PPS_ACADEMIC_UNDER}@under"


def test_pps_general_multiple_annexes_do_not_pin() -> None:
    verdict = _judge(
        (
            "입찰공고문.pdf",
            "쪽 1",
            _decision(
                "사업 특성을 고려하여 조달청 일반용역 적격심사 세부기준 [별표9]와 "
                "[별표11]을 준용한다."
            ),
        )
    )
    assert verdict.rule_key is None


def test_pps_general_without_service_type_does_not_pin() -> None:
    verdict = _judge(
        (
            "입찰공고문.pdf",
            "쪽 1",
            _decision("조달청 일반용역 적격심사 세부기준에 따라 계약이행능력을 심사한다."),
        )
    )
    assert verdict.rule_key is None


# --------------------------------------------------------------------------- #
# 압축 텍스트 변형: 띄어쓰기·줄바꿈이 흩어져도 같은 별표를 찾는다
# --------------------------------------------------------------------------- #


def test_spaced_and_broken_text_pins_same_annex() -> None:
    verdict = _judge(
        (
            "입찰공고문.pdf",
            "쪽 1",
            _decision(
                "적 격 심 사 기 준 은\n경 기 도 일 반 용 역 적 격 심 사 세 부 기 준 지 침\n"
                "『별 표 1-3: 폐 기 물 처 리 용 역 적 격 심 사 세 부 기 준』을 적 용 한 다."
            ),
        )
    )
    assert verdict.rule_key == LOCAL_GYEONGGI_WASTE


# --------------------------------------------------------------------------- #
# 판별기: 공고일 판 고정과 추정가격 띠
# --------------------------------------------------------------------------- #


def test_local_rule_key_is_pinned_to_announcement_date_vintage() -> None:
    from src.app.services.evaluation_rules import resolve_evaluation_rule_from_raw_data

    result = resolve_evaluation_rule_from_raw_data(
        "Servc",
        _raw(service="일반용역", announced="2025-01-10 09:00:00"),
        method_reclass=_reclass(LOCAL_INCHEON_CURRENT),
    )

    assert result.is_blocked is False
    assert result.rule is not None
    assert result.rule.rule_id == LOCAL_INCHEON_PREVIOUS
    assert result.method_reclass_source == RECLASS_MARKER
    assert result.scope_stage == RULE_SCOPE_REGION


def test_pps_tech_rule_key_is_pinned_to_announcement_date_vintage() -> None:
    from src.app.services.evaluation_rules import resolve_evaluation_rule_from_raw_data

    current = resolve_evaluation_rule_from_raw_data(
        "Servc",
        _raw(service="기술용역", announced="2026-08-27 09:25:24"),
        method_reclass=_reclass(PPS_TECH),
    )
    previous = resolve_evaluation_rule_from_raw_data(
        "Servc",
        _raw(service="기술용역", announced="2025-03-10 09:25:24"),
        method_reclass=_reclass(PPS_TECH),
    )

    assert current.is_blocked is False
    assert current.rule is not None
    assert current.rule.rule_id == PPS_TECH
    assert previous.is_blocked is False
    assert previous.rule is not None
    assert previous.rule.rule_id == PPS_TECH_PREVIOUS


def test_pps_general_annex_band_is_selected_by_presmpt_prce() -> None:
    """원문 띠 표기가 없으면 DB presmptPrce 가 상위 띠 별표를 고릅니다."""
    from src.app.services.evaluation_rules import resolve_evaluation_rule_from_raw_data

    result = resolve_evaluation_rule_from_raw_data(
        "Servc",
        _raw(
            service="일반용역",
            announced="2026-08-27 09:25:24",
            presmpt_prce="400000000",
            institution_name="서울특별시",
        ),
        method_reclass=_reclass(PPS_ACADEMIC_UNDER),
    )

    assert result.is_blocked is False
    assert result.rule is not None
    # 2026년 고시금액(2.3억) 이상이므로 학술연구용역 상위 띠 별표를 씁니다.
    assert result.rule.rule_id == PPS_ACADEMIC_OVER


def test_declared_upper_band_with_lower_price_stays_manual() -> None:
    """원문이 고시금액 이상 별표를 지목했는데 DB 가 미만이면 수동 평가로 남깁니다."""
    from src.app.services.evaluation_rules import resolve_evaluation_rule_from_raw_data

    result = resolve_evaluation_rule_from_raw_data(
        "Servc",
        _raw(
            service="일반용역",
            announced="2026-08-27 09:25:24",
            presmpt_prce="100000000",
            institution_name="서울특별시",
        ),
        method_reclass=_reclass(PPS_ACADEMIC_OVER),
    )

    assert result.is_blocked is True
    assert result.block_reason_code == MANUAL_EVALUATION


def test_declared_lower_band_with_upper_price_stays_manual() -> None:
    """원문이 고시금액 미만 별표를 지목했는데 DB 가 이상이면 상위 별표로 바꾸지 않습니다."""
    from src.app.services.evaluation_rules import resolve_evaluation_rule_from_raw_data

    result = resolve_evaluation_rule_from_raw_data(
        "Servc",
        _raw(
            service="일반용역",
            announced="2026-08-27 09:25:24",
            presmpt_prce="400000000",
            institution_name="서울특별시",
        ),
        method_reclass=_reclass(f"{PPS_ACADEMIC_UNDER}@under"),
    )

    assert result.is_blocked is True
    assert result.block_reason_code == MANUAL_EVALUATION


def test_declared_lower_band_with_lower_price_uses_lower_annex() -> None:
    from src.app.services.evaluation_rules import resolve_evaluation_rule_from_raw_data

    result = resolve_evaluation_rule_from_raw_data(
        "Servc",
        _raw(
            service="일반용역",
            announced="2026-08-27 09:25:24",
            presmpt_prce="100000000",
            institution_name="서울특별시",
        ),
        method_reclass=_reclass(f"{PPS_ACADEMIC_UNDER}@under"),
    )

    assert result.is_blocked is False
    assert result.rule is not None
    assert result.rule.rule_id == PPS_ACADEMIC_UNDER


# --------------------------------------------------------------------------- #
# 재분류가 아닌 공고는 그대로 둔다
# --------------------------------------------------------------------------- #


def test_not_qualification_verdict_keeps_rule_key_unused() -> None:
    from src.app.services.evaluation_rules import resolve_evaluation_rule_from_raw_data

    result = resolve_evaluation_rule_from_raw_data(
        "Servc",
        _raw(service="일반용역", announced="2026-08-27 09:25:24"),
        method_reclass=SimpleNamespace(verdict="not_qualification", rule_key=PPS_FACILITY),
    )

    assert result.method_reclass_source is None
    assert result.rule is None or result.rule.rule_id != PPS_FACILITY
