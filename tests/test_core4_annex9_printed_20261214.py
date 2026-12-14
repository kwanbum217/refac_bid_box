"""조달청 일반용역 별표 9(수요기관 지정형) 공고 인쇄값 반영 계약 시험 (2026-12-14).

정본:
 - .orca/capsules/task_f7650d9a2fc0/capsule.yaml
 - docs/analysis/core4_annex9_printed_20261214.md

별표 9(SERVC_QUAL_*_ATTACH_19 고시금액 미만, *_ATTACH_20 고시금액 이상)는 수요기관이
배점을 지정하는 표라 가격 구간 값이 공고마다 다를 수 있습니다. 이 파일은

 (a) 공고 원문 인쇄 문장에서 낙찰하한율·통과점수를 읽고,
 (b) 그 값이 공고 API 하한율·레지스트리 기본값보다 우선하며,
 (c) 인쇄값이 레지스트리 값과 다르면 인쇄값으로 계산하고,
 (d) 인쇄값이 없으면 레지스트리 기본값을 쓰되 그 사실을 계산 근거에 남기며,
 (e) 별표 9 키가 아닌 공고의 계산 결과는 바뀌지 않는다

를 고정합니다. 원문 문장은 주 저장소 원문 추출본(.cache/k2/texts)에서 그대로 옮겼습니다.

실물 모델·Redis·MySQL 은 호출하지 않습니다. API 시험은 conftest 의 isolated_db(SQLite)
위에서 돌고, predict_price_api 는 대역으로 덮습니다.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest

from src.app.api.v1 import evaluations
from src.app.api.v1.evaluations import require_current_user
from src.app.core.timeutil import utcnow
from src.app.main import app
from src.app.models.bids import BidAnnouncement
from src.app.models.method_reclass import (
    VERDICT_QUALIFICATION,
    NoticeMethodReclassification,
)
from src.app.schemas.predictions import PredictPriceResponse

ANALYZE_URL = "/api/v1/evaluations/analyze"
ANNEX19 = "SERVC_QUAL_POST_20260526_ATTACH_19"
ANNEX20 = "SERVC_QUAL_POST_20260526_ATTACH_20"
LEASE_OVER = "SERVC_QUAL_POST_20260526_ATTACH_18"
DEMAND_METHOD_OVER = "적격심사제-수요기관 지정형 적격심사  추정가격 고시금액 이상"
LEASE_METHOD_OVER = "적격심사제-임대차 적격심사 추정가격 고시금액 이상"

# R26BK01891031_000 국방전직교육원 공고문#문단 29 원문입니다.
PRINTED_SENTENCE = (
    "○ 적격심사는 낙찰하한율(82.495%)이상 예정가격이하 최저가 입찰자순으로 실시하며, "
    "심사결과 종합평점이 85점 이상인 자를 낙찰자로 결정   [붙임]"
)
# 같은 공고의 [붙임] 분야별 낙찰하한율 안내는 여러 별표 값을 함께 인쇄하므로, 적용 문장이
# 아닌 이 안내표 문장만으로는 값을 확정하지 않는다는 사실을 음성으로 고정합니다.
ANNEX_GUIDE_SENTENCE = (
    "조달청 일반용역 적격심사 세부기준 분야별 낙찰하한율 안내(2026. 7. 27. 이후 최초 "
    "공고분부터 적용) 고시금액 미만 86.245% 고시금액 이상 82.495% [별표2] 시설분야용역 89.995%"
)


def _demand_raw_data(
    *,
    lwlt_rate: str = "82.495",
    method: str = DEMAND_METHOD_OVER,
    announced: str = "2026-11-20 10:00:00",
) -> dict:
    """수요기관 지정형 공고의 raw_data 입니다. 값은 운영 DB 실측 표기에서 옮겼습니다."""
    return {
        "sucsfbidMthdNm": method,
        "sucsfbidLwltRate": lwlt_rate,
        "prearngPrceDcsnMthdNm": "복수예가",
        "bidNtceDt": announced,
    }


@pytest.fixture
def as_user():
    def _set_user(user_id: int) -> None:
        app.dependency_overrides[require_current_user] = lambda: SimpleNamespace(id=user_id)

    yield _set_user
    app.dependency_overrides.pop(require_current_user, None)


@pytest.fixture(autouse=True)
def auto_stub_prediction(monkeypatch):
    def _fake_predict(payload, request, db, user=None):
        return PredictPriceResponse(
            status="success",
            optimal_price=290_000_000,
            prediction_rate=88.0,
            model_name="기본 대역 모델",
            model_id="default-model",
            requested_model=payload.selected_model or "default-model",
            fallback_used=False,
            fallback_reason=None,
            message="테스트용 예측 대역 응답",
        )

    monkeypatch.setattr(evaluations, "predict_price_api", _fake_predict)


def _bid_model(*, notice_no: str, raw_data: dict, base_amount: int = 302_000_000):
    return BidAnnouncement(
        bid_ntce_nm="국방전직교육원 객실관리 및 청소용역",
        bid_ntce_no=notice_no,
        bid_ntce_ord="000",
        ntce_instt_nm="국방전직교육원",
        dminstt_nm="국방전직교육원",
        base_amount=base_amount,
        presmpt_prce=base_amount,
        bid_ntce_dt=utcnow(),
        bid_clse_dt=utcnow(),
        openg_dt=utcnow(),
        category="Servc",
        raw_data=raw_data,
    )


def _create_bid(db, *, notice_no: str, raw_data: dict) -> BidAnnouncement:
    bid = _bid_model(notice_no=notice_no, raw_data=raw_data)
    db.add(bid)
    db.commit()
    db.refresh(bid)
    return bid


def _add_reclass_row(
    db,
    bid: BidAnnouncement,
    *,
    rule_key: str,
    quote: str | None = None,
    pass_score: Decimal | None = None,
) -> None:
    """재분류 판정 행을 넣습니다. 새 열 없이 기존 quote·pass_score 열만 씁니다."""
    from src.app.services.method_reclass_rules import RULE_VERSION

    db.add(
        NoticeMethodReclassification(
            bid_ntce_no=bid.bid_ntce_no,
            bid_ntce_ord=bid.bid_ntce_ord,
            category=bid.category,
            verdict=VERDICT_QUALIFICATION,
            rule_key=rule_key,
            pass_score=pass_score,
            quote=quote,
            rule_version=RULE_VERSION,
        )
    )
    db.commit()


def _analyze(client, bid_id: int, **qualification):
    body: dict = {
        "bid_id": bid_id,
        "selected_model": "requested-evaluation-model",
        "candidate_bid_amount": 280_000_000,
        "qualification_input": {"disqualification": False, **qualification},
    }
    return client.post(ANALYZE_URL, json=body)


# --------------------------------------------------------------------------- #
# (a) 인쇄 문장에서 값 읽기
# --------------------------------------------------------------------------- #


def test_printed_sentence_yields_rate_and_pass_threshold() -> None:
    """공고문 문단 29 문장에서 낙찰하한율 82.495%와 통과점수 85점을 읽는다."""
    from src.app.services.evaluation_annex9_printed import parse_printed_axes

    axes = parse_printed_axes(PRINTED_SENTENCE)

    assert axes.lwlt_rate == Decimal("82.495")
    assert axes.pass_threshold == Decimal("85")


def test_annex_guide_table_does_not_decide_single_value() -> None:
    """여러 별표 값을 함께 인쇄한 안내표만으로는 적용 값을 확정하지 않는다."""
    from src.app.services.evaluation_annex9_printed import resolve_annex9_values

    values = resolve_annex9_values(
        ANNEX20,
        quote=ANNEX_GUIDE_SENTENCE,
        announcement_lwlt_rate=Decimal("86.245"),
        registry_lwlt_rate=Decimal("82.495"),
        registry_pass_threshold=Decimal("85"),
        registry_base_rate=Decimal("0.90"),
    )

    assert values is not None
    # 표지에 붙은 첫 값만 읽고, 레지스트리 기본값보다 공고 API 값을 먼저 쓴다.
    assert values.lwlt_rate == Decimal("86.245")
    assert values.announcement_axes == ("낙찰하한율",)
    assert "공고 API 낙찰하한율(86.245%)을 적용했습니다." in " ".join(values.basis)


# --------------------------------------------------------------------------- #
# (b) 인쇄값 우선 - 분석 API
# --------------------------------------------------------------------------- #


def test_analyze_uses_printed_rate_over_announcement_api(client, isolated_db, as_user) -> None:
    """공고 API 하한율이 다른 띠 값이어도 원문 인쇄값으로 계산한다."""
    as_user(10)
    # API 하한율은 고시금액 미만 띠 값(86.245%)이지만 원문 인쇄값은 82.495%입니다.
    bid = _create_bid(
        isolated_db,
        notice_no="EVAL-ANNEX9-PRINTED-001",
        raw_data=_demand_raw_data(lwlt_rate="86.245"),
    )
    _add_reclass_row(
        isolated_db,
        bid,
        rule_key=ANNEX20,
        quote=PRINTED_SENTENCE,
        pass_score=Decimal("85"),
    )

    response = _analyze(client, bid.id, max_price_score=60.0, multiplier=4.0)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "success", body.get("blocked_reason")
    assert body["rule_id"] == ANNEX20
    assert body["lower_bound_rate"] == 82.495
    assert body["score_table"]["pass_threshold"] == "85"  # noqa: S105
    assert (
        "별표 9(수요기관 지정형) 공고 원문 인쇄값을 적용했습니다: "
        "낙찰하한율 82.495%, 통과점수 85점."
    ) in body["warnings"]


def test_analyze_uses_printed_value_when_it_differs_from_registry(
    client, isolated_db, as_user
) -> None:
    """인쇄값이 레지스트리 값과 다르면 인쇄값으로 계산한다."""
    as_user(10)
    bid = _create_bid(
        isolated_db,
        notice_no="EVAL-ANNEX9-DIFF-001",
        raw_data=_demand_raw_data(lwlt_rate="86.245"),
    )
    printed = (
        "○ 적격심사는 낙찰하한율(83.745%) 이상 예정가격 이하 최저가 입찰자순으로 실시하며, "
        "심사결과 종합평점이 88점 이상인 자를 낙찰자로 결정"
    )
    _add_reclass_row(isolated_db, bid, rule_key=ANNEX20, quote=printed)

    response = _analyze(client, bid.id, max_price_score=60.0, multiplier=4.0)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "success", body.get("blocked_reason")
    assert body["lower_bound_rate"] == 83.745
    assert body["score_table"]["pass_threshold"] == "88"  # noqa: S105
    assert (
        "별표 9(수요기관 지정형) 공고 원문 인쇄값을 적용했습니다: "
        "낙찰하한율 83.745%, 통과점수 88점."
    ) in body["warnings"]


# --------------------------------------------------------------------------- #
# (c) 인쇄값 부재 - 기본값과 근거 표기
# --------------------------------------------------------------------------- #


def test_missing_printed_value_marks_registry_default_in_basis(
    client, isolated_db, as_user
) -> None:
    """인쇄값이 없으면 레지스트리 기본값을 쓰고 그 사실을 계산 근거에 남긴다."""
    as_user(10)
    bid = _create_bid(
        isolated_db,
        notice_no="EVAL-ANNEX9-FALLBACK-001",
        raw_data=_demand_raw_data(lwlt_rate=""),
    )

    bid_id = bid.id
    # 배점한도·평점계수는 별표 9 가 수요기관 지정이라 인쇄값이 없으면 차단이 유지됩니다.
    blocked = _analyze(client, bid_id)
    assert blocked.status_code == 200, blocked.text
    blocked_body = blocked.json()
    assert blocked_body["status"] == "blocked"
    assert "MISSING_SCORE_TABLE" in (blocked_body.get("blocked_reason") or "")
    assert any(
        "원문 인쇄값이 없어 규칙 레지스트리 기본값을 적용했습니다" in warning
        for warning in blocked_body["warnings"]
    )
    assert any(
        "공고 배점표 값을 입력해야 계산합니다" in warning for warning in blocked_body["warnings"]
    )

    # 배점표를 입력하면 통과점수는 레지스트리 기본값(85)으로 계산되고 근거가 남습니다.
    supplied = _analyze(client, bid_id, max_price_score=60.0, multiplier=4.0)
    assert supplied.status_code == 200, supplied.text
    body = supplied.json()
    assert body["status"] == "success", body.get("blocked_reason")
    assert body["score_table"]["pass_threshold"] == "85"  # noqa: S105
    assert any(
        "원문 인쇄값이 없어 규칙 레지스트리 기본값을 적용했습니다: "
        "낙찰하한율 82.495%, 통과점수 85점." in warning
        for warning in body["warnings"]
    )


# --------------------------------------------------------------------------- #
# (d) 별표 9 밖 공고 불변과 띠 선택
# --------------------------------------------------------------------------- #


def test_non_annex9_notice_keeps_previous_calculation(client, isolated_db, as_user) -> None:
    """별표 9 가 아닌 공고는 인쇄값 경로를 타지 않아 계산 결과가 바뀌지 않는다."""
    as_user(10)
    bid = _create_bid(
        isolated_db,
        notice_no="EVAL-LEASE-PRINTED-001",
        raw_data={
            "sucsfbidMthdNm": LEASE_METHOD_OVER,
            "sucsfbidLwltRate": "82.495",
            "prearngPrceDcsnMthdNm": "복수예가",
            "bidNtceDt": "2026-11-20 10:00:00",
        },
    )
    _add_reclass_row(
        isolated_db,
        bid,
        rule_key=LEASE_OVER,
        quote="○ 적격심사는 낙찰하한율(47.995%) 이상 종합평점이 85점 이상인 자를 낙찰자로 결정",
        pass_score=Decimal("95"),
    )

    response = _analyze(client, bid.id)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["rule_id"] == LEASE_OVER
    assert body["lower_bound_rate"] == 82.495
    assert body["score_table"]["pass_threshold"] == "85"  # noqa: S105
    assert not any("별표 9(수요기관 지정형)" in warning for warning in body["warnings"])


def test_annex9_rule_key_detection_covers_both_bands() -> None:
    """별표 9 두 행만 인쇄값 경로 대상이다."""
    from src.app.services.evaluation_annex9_printed import is_annex9_rule_key

    assert is_annex9_rule_key(ANNEX19) is True
    assert is_annex9_rule_key(ANNEX20) is True
    assert is_annex9_rule_key("SERVC_QUAL_POST_20260526_ATTACH_18") is False
    assert is_annex9_rule_key("SERVC_QUAL_PRE_20250901_ATTACH_17") is False
    assert is_annex9_rule_key(None) is False


def test_registry_defaults_are_used_for_both_bands() -> None:
    """인쇄값이 없을 때 두 행의 레지스트리 기본값이 각각 유지된다."""
    from src.app.services.evaluation_annex9_printed import resolve_annex9_values

    under = resolve_annex9_values(
        ANNEX19,
        registry_lwlt_rate=Decimal("86.245"),
        registry_pass_threshold=Decimal("85"),
        registry_base_rate=Decimal("0.90"),
    )
    over = resolve_annex9_values(
        ANNEX20,
        registry_lwlt_rate=Decimal("82.495"),
        registry_pass_threshold=Decimal("85"),
        registry_base_rate=Decimal("0.90"),
    )

    assert under is not None
    assert over is not None
    assert under.lwlt_rate == Decimal("86.245")
    assert over.lwlt_rate == Decimal("82.495")
    assert under.pass_threshold == Decimal("85")
    assert over.pass_threshold == Decimal("85")
    assert under.printed_axes == ()
    assert under.unresolved_axes == ("입찰가격 배점한도", "평점계수")
    assert "낙찰하한율 86.245%, 통과점수 85점" in " ".join(under.basis)


def test_printed_band_switches_with_method_name() -> None:
    """낙찰방법명 띠에 따라 별표 9 두 행 가운데 하나가 선택된다."""
    from src.app.services.evaluation_rules import resolve_evaluation_rule_from_raw_data

    under = resolve_evaluation_rule_from_raw_data(
        "Servc",
        _demand_raw_data(
            method="적격심사제-수요기관 지정형 적격심사  추정가격 고시금액 미만",
            lwlt_rate="86.245",
        ),
        estimated_price=Decimal("150000000"),
    )
    over = resolve_evaluation_rule_from_raw_data(
        "Servc",
        _demand_raw_data(method=DEMAND_METHOD_OVER, lwlt_rate="82.495"),
        estimated_price=Decimal("302000000"),
    )

    assert under.rule is not None
    assert over.rule is not None
    assert under.rule.rule_id == ANNEX19
    assert over.rule.rule_id == ANNEX20
    assert under.rule.lwlt_rate == Decimal("86.245")
    assert over.rule.lwlt_rate == Decimal("82.495")
    assert under.rule.effective_date == date(2026, 5, 26).isoformat()
