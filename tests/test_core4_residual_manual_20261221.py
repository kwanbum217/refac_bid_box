"""4개 업종 잔여 수기심사·별표 미확정 16건 재판정 회귀 시험.

새 심볼은 시험 함수 안에서 import 해 기준 코드에서도 수집 오류 없이 돌게 한다.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest


@pytest.fixture(autouse=True)
def _enable_manual_eval_pin(monkeypatch):
    from src.app.core.config import settings

    monkeypatch.setattr(settings, "MANUAL_EVAL_RECLASS_PIN_ENABLED", True, raising=False)


def _resolve(raw_data: dict, rule_key: str, quote: str, pass_score: str | None):
    from src.app.services.evaluation_rules import resolve_evaluation_rule_from_raw_data

    reclass = SimpleNamespace(
        verdict="qualification",
        rule_key=rule_key,
        quote=quote,
        pass_score=pass_score,
    )
    return resolve_evaluation_rule_from_raw_data(
        category="Servc",
        raw_data=raw_data,
        method_reclass=reclass,
        method_reclass_rule_key=rule_key,
    )


def _manual_raw(**overrides):
    raw = {
        "bidNtceNm": "2027년 청소용역",
        "dminsttNm": "강원특별자치도 강릉시",
        "sucsfbidMthdNm": "적격심사제-관리규정외 수기심사(총점입력)",
        "sucsfbidLwltRate": "87.745",
        "bidNtceDt": "2026-12-17 19:50:37",
        "presmptPrce": "254138545",
        "srvceDivNm": "일반용역",
        "sucsfbidMthdAppStd": "관리규정외(기타)",
        "pubPrcrmntClsfcNm": "건물청소서비스",
    }
    raw.update(overrides)
    return raw


def test_gangneung_reclass_resolves_local_gangwon_simple_labor():
    raw = _manual_raw()
    result = _resolve(
        raw,
        "SERVC_QUAL_POST_20260526_ATTACH_01",
        "추정가격 5억원 미만 2억원 이상인 일반용역(단순노무에 의한 용역)을 적용하며, "
        "예정가격 이하로서 낙찰하한율(87.745%) 이상 최저가로 입찰한 자 순으로 심사하여 "
        "종합평점이 95점 이상인 자를 낙찰자로 결정합니다.",
        "95.00",
    )
    assert not result.is_blocked
    assert result.rule is not None
    assert result.rule.rule_id == "SERVC_LOCAL_GANGWON_20230611_SIMPLE_LABOR"
    assert str(result.effective_lwlt_rate) == "87.745"


def test_asan_reclass_resolves_local_chungnam_facility():
    for price in ("853941982", "600688145"):
        raw = _manual_raw(
            bidNtceNm="2027년 시립도서관 청소관리 용역",
            dminsttNm="충청남도 아산시",
            sucsfbidLwltRate="87.995",
            bidNtceDt="2026-12-07 11:22:01",
            presmptPrce=price,
        )
        result = _resolve(
            raw,
            "SERVC_QUAL_POST_20260526_ATTACH_01",
            ") [별표1] 시설 분야 용역, 추정가격 5억원 이상을 적용하여 적격심사하여 "
            "종합평점이 85점 이상인 자를 낙찰자로 결정합니다.",
            "85.00",
        )
        assert not result.is_blocked
        assert result.rule is not None
        assert result.rule.rule_id == "SERVC_LOCAL_CHUNGNAM_20260713_ATTACH_01"


def test_gwangju_reclass_resolves_local_jngj_facility():
    raw = _manual_raw(
        bidNtceNm="2027년 광주음악산업진흥센터 시설물관리(경비·청소) 용역",
        dminsttNm="재단법인 광주정보.문화산업진흥원",
        sucsfbidLwltRate="87.745",
        bidNtceDt="2026-11-16 10:28:12",
        presmptPrce="204118182",
    )
    result = _resolve(
        raw,
        "SERVC_QUAL_POST_20260526_ATTACH_01",
        "3) 시행령 제42조 제1항 본문에 따른 적격심사 입찰의 경우 : 이행능력 심사결과 "
        "최고점수인 자를 낙찰자로 결정하되, 이행능력 심사결과도 같은 경우에는 추첨으로 "
        "낙찰자를 결정할 것",
        None,
    )
    assert not result.is_blocked
    assert result.rule is not None
    assert result.rule.rule_id == "SERVC_LOCAL_JNGJ_20260716_ATTACH_01"


def test_sr_freight_reclass_skips_passenger_correction():
    for date_text in ("2026-02-20 09:36:33", "2026-03-05 16:02:14"):
        raw = _manual_raw(
            bidNtceNm="2026년 현금수입금 수납 및 지폐·주화교환 위탁용역",
            dminsttNm="주식회사 에스알",
            sucsfbidMthdNm="적격심사제-화물 육상운송용역 적격심사 추정가격 고시금액미만",
            sucsfbidLwltRate="84.245",
            bidNtceDt=date_text,
            presmptPrce="52438887",
            sucsfbidMthdAppStd="조달청 일반용역 적격심사 세부기준",
            pubPrcrmntClsfcNm="도로여객운송서비스",
        )
        result = _resolve(
            raw,
            "SERVC_QUAL_POST_20260526_ATTACH_10",
            "종합평점이 85점 이상인 경우 낙찰자로 결정합니다.",
            "85.00",
        )
        assert not result.is_blocked
        assert result.rule is not None
        assert result.rule.rule_id == "SERVC_QUAL_PRE_20250901_ATTACH_10"
        assert str(result.effective_lwlt_rate) == "84.245"


def test_venture_annex9_mismatch_stays_blocked():
    raw = _manual_raw(
        bidNtceNm="「2026년 벤처창업진흥 유공 포상」 인력 파견 및 관리위탁 용역",
        dminsttNm="(사)벤처기업협회",
        sucsfbidLwltRate="87.995",
        bidNtceDt="2026-02-19 11:25:23",
        presmptPrce="54545455",
        pubPrcrmntClsfcNm="인력공급서비스",
    )
    result = _resolve(
        raw,
        "SERVC_QUAL_POST_20260526_ATTACH_19",
        "낙찰자 선정방법 : 적격심사에 의한 최저가낙찰자 결정",
        None,
    )
    assert result.is_blocked
    assert result.block_reason_code == "MANUAL_EVALUATION"
