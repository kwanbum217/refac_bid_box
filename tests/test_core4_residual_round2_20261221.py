"""4개 업종 잔여 수기심사 11건의 원문 근거 계산 지원 회귀 시험 (2026-12-21).

1차 재판정에서 차단을 유지한 지역 키 7건과 조달청 별표9 2건은 공고문·첨부 원문으로
하한율·통과점수·적용 별표의 계산 가능성을 확인해 계산 지원으로 바꿉니다. 한국해운조합
2건은 공고문·첨부에 조달청 기준 준용 문구가 없고 자체 적격심사 기준표에 입찰가격
점수가 없어 수기심사 확정으로 남깁니다.
"""

from __future__ import annotations

from decimal import Decimal

import pytest


def _raw_data(
    *,
    no: str,
    order_: str,
    announced: str,
    price: str,
    lwlt: str,
    name: str,
    institution: str,
    attachments: dict[str, str] | None = None,
) -> dict[str, str]:
    data = {
        "bidNtceNo": no,
        "bidNtceOrd": order_,
        "bidNtceDt": announced,
        "bidNtceNm": name,
        "dminsttNm": institution,
        "ntceInsttNm": institution,
        "prearngPrceDcsnMthdNm": "복수예가",
        "sucsfbidMthdNm": "적격심사제-관리규정외 수기심사(총점입력)",
        "sucsfbidMthdCd": "낙030001",
        "sucsfbidLwltRate": lwlt,
        "srvceDivNm": "일반용역",
        "sucsfbidMthdAppStd": "관리규정외(기타)",
        "presmptPrce": price,
        "pubPrcrmntClsfcNm": "인력공급서비스",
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


CONFIRMED_CASES = [
    (
        "R26BK01908279",
        "000",
        "2026-12-16 18:33:44",
        "557613000",
        "89.995",
        "㈜엑스코 사무보조 단기인력 파견용역",
        "(주)엑스코",
        "SERVC_LOCAL_DAEGU_20260511_ATTACH_01",
        "89.995",
    ),
    (
        "R26BK01916637",
        "000",
        "2026-12-21 13:18:02",
        "277375455",
        "86.745",
        "2027년도 경주시 시립도서관 청소 용역 시행",
        "경상북도 경주시 시립도서관",
        "SERVC_LOCAL_GB_20260108_ATTACH_01",
        "86.745",
    ),
    (
        "R26BK01851765",
        "000",
        "2026-11-25 08:34:16",
        "203810000",
        "89.995",
        "2027년 연수구시설안전관리공단 옹암체육센터 청소용역",
        "인천광역시 연수구 시설안전관리공단",
        "SERVC_LOCAL_INCHEON_20251224_SIMPLE_LABOR",
        "89.995",
    ),
    (
        "R26BK01851771",
        "000",
        "2026-11-25 08:35:21",
        "203810000",
        "89.995",
        "2027년 연수구시설안전관리공단 연수행복체육센터 청소용역",
        "인천광역시 연수구 시설안전관리공단",
        "SERVC_LOCAL_INCHEON_20251224_SIMPLE_LABOR",
        "89.995",
    ),
    (
        "R26BK01780875",
        "000",
        "2026-10-20 13:48:29",
        "489732273",
        "89.995",
        "과천국민체육센터 환경미화 및 야간시설관리 용역(긴급)",
        "과천시체육회",
        "SERVC_LOCAL_GG_20250808_ATTACH_1_1",
        "89.995",
    ),
    (
        "R26BK01525592",
        "000",
        "2026-05-15 13:29:01",
        "61181818",
        "87.745",
        "2026 경기 농촌융복합산업 하나로마트 안테나숍 판촉 사원 운영 대행 용역",
        "경기도농수산진흥원",
        "SERVC_LOCAL_GG_20250808_ATTACH_1_1",
        "87.745",
    ),
    (
        "R26BK01282333",
        "000",
        "2026-01-19 17:18:43",
        "460283636",
        "86.745",
        "은평주거안심종합센터 건물관리 종합 위수탁 용역",
        "서울주택도시개발공사",
        "SERVC_LOCAL_SEOUL_20240812_SIMPLE_LABOR",
        "86.745",
    ),
    (
        "R26BK01341524",
        "000",
        "2026-02-19 11:25:23",
        "54545455",
        "87.995",
        "「2026년 벤처창업진흥 유공 포상」 인력 파견 및 관리위탁 용역",
        "(사)벤처기업협회",
        "SERVC_QUAL_POST_20260526_ATTACH_19",
        "87.995",
    ),
    (
        "R26BK01367637",
        "000",
        "2026-03-04 13:55:23",
        "54545455",
        "87.995",
        "2026년 벤처창업진흥 유공 포상 인력 파견 및 관리 위탁 용역",
        "(사)벤처기업협회",
        "SERVC_QUAL_POST_20260526_ATTACH_19",
        "87.995",
    ),
]


@pytest.mark.parametrize(
    (
        "no",
        "order_",
        "announced",
        "price",
        "lwlt",
        "name",
        "institution",
        "rule_key",
        "effective_lwlt",
    ),
    CONFIRMED_CASES,
)
def test_residual_round2_calculation_supported(
    no,
    order_,
    announced,
    price,
    lwlt,
    name,
    institution,
    rule_key,
    effective_lwlt,
    monkeypatch,
) -> None:
    result = _resolve(
        _raw_data(
            no=no,
            order_=order_,
            announced=announced,
            price=price,
            lwlt=lwlt,
            name=name,
            institution=institution,
        ),
        rule_key,
        monkeypatch,
    )

    assert not result.is_blocked
    assert result.rule is not None
    assert str(result.effective_lwlt_rate) == effective_lwlt
    if rule_key == "SERVC_QUAL_POST_20260526_ATTACH_19":
        assert result.rule.rule_id == "SERVC_QUAL_PRE_20250901_ATTACH_17"
        assert str(result.rule.pass_threshold) == "85"
    else:
        assert result.rule.rule_id == rule_key


@pytest.mark.parametrize(
    ("no", "order_", "announced", "lwlt", "name"),
    [
        (
            "R26BK01890920",
            "001",
            "2026-12-15 14:53:23",
            "89.6",
            "한국해운조합 2027년도 등촌동 사옥 청소 용역",
        ),
        (
            "R26BK01891364",
            "000",
            "2026-12-09 12:30:20",
            "93",
            "한국해운조합 2027년도 등촌동 사옥 경비 용역",
        ),
    ],
)
def test_kss_manual_evaluation_stays_blocked(
    no, order_, announced, lwlt, name, monkeypatch
) -> None:
    result = _resolve(
        _raw_data(
            no=no,
            order_=order_,
            announced=announced,
            price="100000000",
            lwlt=lwlt,
            name=name,
            institution="한국해운조합",
        ),
        "SERVC_INST_KSS_20261209_CLEANING_SECURITY",
        monkeypatch,
    )

    assert result.is_blocked
    assert result.block_reason_code == "MANUAL_EVALUATION"


def test_attached_own_standard_control_stays_blocked(monkeypatch) -> None:
    result = _resolve(
        _raw_data(
            no="R26BK01592990",
            order_="001",
            announced="2026-06-19 10:00:00",
            price="5639946709",
            lwlt="87.745",
            name="인천테크노파크 종합시설관리용역",
            institution="인천테크노파크",
            attachments={
                "ntceSpecFileNm1": "별첨 인천광역시 일반용역 적격심사 세부기준.pdf",
            },
        ),
        "SERVC_LOCAL_INCHEON_20251224_ATTACH_01",
        monkeypatch,
    )

    assert result.is_blocked
    assert result.block_reason_code == "MANUAL_EVALUATION"


def test_2025_venture_annex9_not_in_audit_stays_blocked(monkeypatch) -> None:
    result = _resolve(
        _raw_data(
            no="R25BK01239158",
            order_="000",
            announced="2025-12-24 16:39:10",
            price="54545455",
            lwlt="87.995",
            name="벤처기업협회 기획혁신팀 육아휴직 대체인력 파견 및 관리위탁 용역",
            institution="(사)벤처기업협회",
        ),
        "SERVC_QUAL_POST_20260526_ATTACH_19",
        monkeypatch,
    )

    assert result.is_blocked
    assert result.block_reason_code == "MANUAL_EVALUATION"
