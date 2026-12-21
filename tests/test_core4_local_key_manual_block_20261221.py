"""4개 업종 지역 규칙 키 수기심사 공고의 계산 차단 원인 회귀 시험 (2026-12-21).

지역 규칙 키가 적재된 수기심사 공고 중 시·도 별표의 일반용역 총칭 인용만 보고
GENERAL 키가 붙어 하한율 가드에 막히던 공고를, 같은 판본 단순노무 행의 하한율과
공고 하한율이 정확히 일치하고 공고명이 4개 업종 업무를 가리킬 때 그 행으로
보정합니다. 기술용역으로 적재된 지역 단순노무 키도 같은 업무 표지가 있으면
지역 규칙으로 풉니다. 자체 기준을 첨부한 공고와 하한율이 어느 행과도 맞지 않는
공고는 종전처럼 차단을 유지합니다.
"""

from __future__ import annotations

from decimal import Decimal


def _raw_data(
    *,
    announced: str,
    price: str,
    lwlt: str,
    name: str,
    srvce_div_nm: str = "일반용역",
    attachments: dict[str, str] | None = None,
) -> dict[str, str]:
    data = {
        "bidNtceDt": f"{announced} 10:00:00",
        "bidNtceNm": name,
        "prearngPrceDcsnMthdNm": "복수예가",
        "sucsfbidMthdNm": "적격심사제-관리규정외 수기심사",
        "sucsfbidMthdCd": "낙030001",
        "sucsfbidLwltRate": lwlt,
        "srvceDivNm": srvce_div_nm,
        "sucsfbidMthdAppStd": "관리규정외(기타)",
        "dminsttCd": "3530000",
        "dminsttNm": "인천광역시",
        "presmptPrce": price,
    }
    if attachments:
        data.update(attachments)
    return data


def _resolve(raw_data: dict[str, str], rule_key: str, monkeypatch):
    from src.app.core.config import settings
    from src.app.services.evaluation_rules import resolve_evaluation_rule_from_raw_data

    monkeypatch.setattr(settings, "MANUAL_EVAL_RECLASS_PIN_ENABLED", True, raising=False)
    return resolve_evaluation_rule_from_raw_data(
        category="Servc",
        raw_data=raw_data,
        estimated_price=Decimal(raw_data["presmptPrce"]),
        method_reclass="qualification",
        method_reclass_rule_key=rule_key,
    )


def test_incheon_general_key_uses_same_edition_simple_labor_row(monkeypatch) -> None:
    """인천 일반용역 키에 87.745%가 실리면 같은 판본 단순노무 행으로 계산합니다."""
    result = _resolve(
        _raw_data(
            announced="2026-12-09",
            price="219908727",
            lwlt="87.745",
            name="(긴급)2027~2028년 서창버스공영차고지 주차 및 시설물 관리용역",
        ),
        "SERVC_LOCAL_INCHEON_20251224_ATTACH_01",
        monkeypatch,
    )

    assert not result.is_blocked
    assert result.rule is not None
    assert result.rule.rule_id == "SERVC_LOCAL_INCHEON_20251224_SIMPLE_LABOR"
    assert str(result.effective_lwlt_rate) == "87.745"


def test_attached_own_standard_stays_blocked(monkeypatch) -> None:
    """자체 적격심사 기준을 첨부한 수기심사 공고는 세부유형 보정을 하지 않습니다."""
    result = _resolve(
        _raw_data(
            announced="2026-06-19",
            price="5639946709",
            lwlt="87.745",
            name="인천테크노파크 종합시설관리용역",
            attachments={
                "ntceSpecFileNm1": "별첨 인천광역시 일반용역 적격심사 세부기준.pdf",
            },
        ),
        "SERVC_LOCAL_INCHEON_20251224_ATTACH_01",
        monkeypatch,
    )

    assert result.is_blocked
    assert result.block_reason_code == "MANUAL_EVALUATION"


def test_lwlt_matching_no_local_row_stays_blocked(monkeypatch) -> None:
    """하한율이 어느 같은 판본 행과도 맞지 않으면 차단을 유지합니다."""
    result = _resolve(
        _raw_data(
            announced="2026-10-20",
            price="489732273",
            lwlt="89.995",
            name="과천국민체육센터 환경미화 및 야간시설관리 용역",
        ),
        "SERVC_LOCAL_GG_20250808_ATTACH_1_1",
        monkeypatch,
    )

    assert result.is_blocked
    assert result.block_reason_code == "MANUAL_EVALUATION"


def test_non_core4_title_does_not_reconcile_subtype(monkeypatch) -> None:
    """공원 조경처럼 4개 업종 표지가 없는 공고는 규칙 선택을 바꾸지 않습니다."""
    result = _resolve(
        _raw_data(
            announced="2026-02-10",
            price="238636364",
            lwlt="87.745",
            name="2026년 인천대공원 수목휴양시설 유지관리 용역",
        ),
        "SERVC_LOCAL_INCHEON_20251224_ATTACH_01",
        monkeypatch,
    )

    assert result.is_blocked
    assert result.block_reason_code == "MANUAL_EVALUATION"


def test_tech_division_local_simple_labor_key_resolves(monkeypatch) -> None:
    """기술용역으로 적재돼도 지역 단순노무 키와 업무 표지가 맞으면 계산합니다."""
    result = _resolve(
        _raw_data(
            announced="2026-12-10",
            price="142096364",
            lwlt="87.745",
            name="2027년도 의회 청사 청소용역 시행 계획",
            srvce_div_nm="기술용역",
        ),
        "SERVC_LOCAL_SEOUL_20240812_SIMPLE_LABOR",
        monkeypatch,
    )

    assert not result.is_blocked
    assert result.rule is not None
    assert result.rule.rule_id == "SERVC_LOCAL_SEOUL_20240812_SIMPLE_LABOR"


def test_tech_division_non_core4_title_stays_blocked(monkeypatch) -> None:
    """기술용역 지역 키라도 4개 업종 업무 표지가 없으면 기존 차단을 유지합니다."""
    result = _resolve(
        _raw_data(
            announced="2026-08-06",
            price="63181818",
            lwlt="87.745",
            name="2026년 항만순찰선(만덕호) 상가수리 용역",
            srvce_div_nm="기술용역",
        ),
        "SERVC_LOCAL_JEJU_20240101_ATTACH_01",
        monkeypatch,
    )

    assert result.is_blocked
    assert result.block_reason_code == "MANUAL_EVALUATION"


def test_control_gg_simple_labor_still_resolves(monkeypatch) -> None:
    """대조군 경기 단순노무 공고는 종전처럼 계산 지원을 유지합니다."""
    result = _resolve(
        _raw_data(
            announced="2026-12-21",
            price="305248182",
            lwlt="87.995",
            name="2027년 도로변 청소용역(효행구)",
        ),
        "SERVC_LOCAL_GG_20250808_ATTACH_1_1",
        monkeypatch,
    )

    assert not result.is_blocked
    assert result.rule is not None
    assert result.rule.rule_id == "SERVC_LOCAL_GG_20250808_ATTACH_1_1"


def test_pre2026_gangwon_security_service_resolves(monkeypatch) -> None:
    """2026 이전 강원 경비용역도 원문이 단순노무 행을 인용하면 계산합니다."""
    result = _resolve(
        _raw_data(
            announced="2025-12-17",
            price="260322945",
            lwlt="87.745",
            name="2026년 도원동 청원건널목 위탁관리 경비용역",
            srvce_div_nm="기술용역",
        ),
        "SERVC_LOCAL_GANGWON_20230611_SIMPLE_LABOR",
        monkeypatch,
    )

    assert not result.is_blocked
    assert result.rule is not None
    assert result.rule.rule_id == "SERVC_LOCAL_GANGWON_20230611_SIMPLE_LABOR"


def test_pre2026_gn_facility_management_resolves(monkeypatch) -> None:
    """2025년 12월 경남 시설물 종합관리도 청사관리 기준을 인용하면 계산합니다."""
    result = _resolve(
        _raw_data(
            announced="2025-12-19",
            price="7835276536",
            lwlt="87.745",
            name="창원컨벤션센터 시설물 종합관리 용역(긴급)",
            srvce_div_nm="기술용역",
            attachments={
                "ntceSpecFileNm3": (
                    "(붙임3) 경상남도 청사관리용역 적격심사 세부기준(제2023-23호).hwp"
                ),
            },
        ),
        "SERVC_LOCAL_GN_20230130_ATTACH_01",
        monkeypatch,
    )

    assert not result.is_blocked
    assert result.rule is not None
    assert result.rule.rule_id == "SERVC_LOCAL_GN_20230130_ATTACH_01"


def test_pre2026_integrated_environment_permit_stays_blocked(monkeypatch) -> None:
    """통합환경허가 기술용역은 4개 업종이 아니므로 환경 표지만으로 열지 않습니다."""
    result = _resolve(
        _raw_data(
            announced="2025-12-22",
            price="34181818",
            lwlt="87.745",
            name="마산자원회수시설 통합환경허가 재검토 기술용역",
            srvce_div_nm="기술용역",
        ),
        "SERVC_LOCAL_GN_20230105_ATTACH_01",
        monkeypatch,
    )

    assert result.is_blocked
    assert result.block_reason_code == "MANUAL_EVALUATION"
