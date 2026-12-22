"""제한적최저가(낙찰하한율) 공고의 AI 예측가 표시 계약 시험."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from src.app.api.v1 import evaluations
from src.app.api.v1.evaluations import require_current_user
from src.app.core.timeutil import utcnow
from src.app.main import app
from src.app.models.bids import BidAnnouncement
from src.app.schemas.predictions import PredictPriceResponse

RECOMMEND_URL = "/api/v1/evaluations/recommend"
TEMPLATE_PATH = Path("src/app/templates/bids/detail.html")


@pytest.fixture
def as_user():
    def _set_user(user_id: int) -> None:
        app.dependency_overrides[require_current_user] = lambda: SimpleNamespace(id=user_id)

    yield _set_user
    app.dependency_overrides.pop(require_current_user, None)


@pytest.fixture(autouse=True)
def stub_prediction(monkeypatch):
    def _fake_predict(payload, request, db, user=None):
        return PredictPriceResponse(
            status="success",
            optimal_price=440_000_000,
            prediction_rate=87.8,
            rate_low=87.8,
            rate_high=87.9,
            price_low=439_000_000,
            price_high=441_000_000,
            model_name="대역 모델",
            model_id="stub-model",
            requested_model=payload.selected_model or "stub-model",
            fallback_used=False,
            fallback_reason=None,
            message="테스트용 예측 대역 응답",
        )

    monkeypatch.setattr(evaluations, "predict_price_api", _fake_predict)


def _create_bid(
    db,
    *,
    notice_no: str,
    method_name: str,
    method_code: str,
    lwlt_rate: str = "87.745",
) -> BidAnnouncement:
    bid = BidAnnouncement(
        bid_ntce_nm="제한적최저가 표시 시험 공고",
        bid_ntce_no=notice_no,
        bid_ntce_ord="000",
        ntce_instt_nm="테스트 공고기관",
        dminstt_nm="테스트 수요기관",
        base_amount=400_000_000,
        presmpt_prce=400_000_000,
        bid_ntce_dt=utcnow(),
        bid_clse_dt=utcnow(),
        openg_dt=utcnow(),
        category="Servc",
        raw_data={
            "prearngPrceDcsnMthdNm": "복수예가",
            "sucsfbidMthdNm": method_name,
            "sucsfbidMthdCd": method_code,
            "sucsfbidLwltRate": lwlt_rate,
            "srvceDivNm": "일반용역",
            "totPrdprcNum": "12",
            "drwtPrdprcNum": "3",
        },
    )
    db.add(bid)
    db.commit()
    db.refresh(bid)
    return bid


def test_recommend_marks_restricted_lowest_price_with_prediction(client, isolated_db, as_user):
    as_user(10)
    bid = _create_bid(
        isolated_db,
        notice_no="LP-UI-001",
        method_name="제한적최저가(낙찰하한율)-제한적최저가(낙찰하한율)",
        method_code="낙030022",
    )

    response = client.post(RECOMMEND_URL, json={"bid_id": bid.id})
    assert response.status_code == 200, response.text
    body = response.json()

    assert body["blocked"] is True
    assert body["blocked_reason"].startswith("NOT_QUALIFICATION_METHOD")
    assert body["prediction"]["optimal_price"] == 440_000_000
    assert body["lower_bound_rate"] == pytest.approx(87.745)
    notice = body["restricted_lowest_price"]
    assert notice is not None
    assert notice["method_family"] == "제한적최저가(낙찰하한율)"
    assert notice["method_reclass_verdict"] is None


def test_recommend_keeps_reclassified_qualification_blocked(client, isolated_db, as_user):
    from src.app.models.method_reclass import NoticeMethodReclassification
    from src.app.services.method_reclass_rules import RULE_VERSION

    as_user(10)
    bid = _create_bid(
        isolated_db,
        notice_no="LP-UI-QUAL-001",
        method_name="제한적최저가(낙찰하한율)",
        method_code="낙030022",
    )
    isolated_db.add(
        NoticeMethodReclassification(
            bid_ntce_no=bid.bid_ntce_no,
            bid_ntce_ord=bid.bid_ntce_ord,
            category=bid.category,
            source_method_code="낙030022",
            verdict="qualification",
            rule_key=None,
            rule_version=RULE_VERSION,
            judged_at=utcnow(),
        )
    )
    isolated_db.commit()

    response = client.post(RECOMMEND_URL, json={"bid_id": bid.id})
    assert response.status_code == 200, response.text
    body = response.json()

    assert body["blocked"] is True
    assert body.get("restricted_lowest_price") is None


def test_recommend_leaves_other_non_qualification_methods_unchanged(client, isolated_db, as_user):
    as_user(10)
    bid = _create_bid(
        isolated_db,
        notice_no="LP-UI-OTHER-001",
        method_name="소액수의견적-소액수의견적",
        method_code="낙030029",
    )

    response = client.post(RECOMMEND_URL, json={"bid_id": bid.id})
    assert response.status_code == 200, response.text
    body = response.json()

    assert body["blocked"] is True
    assert body["blocked_reason"].startswith("NOT_QUALIFICATION_METHOD")
    assert body.get("restricted_lowest_price") is None
    assert body.get("lower_bound_rate") is None


def test_detail_template_renders_restricted_lowest_price_guidance():
    html = TEMPLATE_PATH.read_text(encoding="utf-8")

    for element_id in (
        "res-restricted-lowest",
        "res-restricted-lwlt",
        "res-restricted-optimal-price",
        "res-restricted-price-range",
        "res-restricted-reclass-notice",
        "res-prediction-warning",
    ):
        assert f'id="{element_id}"' in html
    assert "낙찰하한율 (예정가격 기준)" in html
    assert 'AI 예측가 (<span id="res-restricted-base-label">기준 금액</span> 기준)' in html
    assert "이 공고는 나라장터에 제한적최저가(낙찰하한율)로 등록된 공고입니다" in html
    assert (
        "적격심사 점수 없이, 낙찰하한율 이상으로 투찰한 업체 중 최저가가 낙찰자가 되는 방식" in html
    )
    assert "실제 낙찰을 보장하지 않으므로" in html
    assert "첨부 원문의 낙찰방법 판정이 없어 실제 적격심사 공고일 수 있습니다" in html
    assert "function restrictedLowestPriceReady(data)" in html
    assert "function renderRestrictedLowestPrice(data)" in html
    assert "notice.method_family !== '제한적최저가(낙찰하한율)'" in html
    assert "data.lower_bound_rate == null" in html
    assert "prediction.optimal_price != null" in html

    restricted_source = html.split("function renderRestrictedLowestPrice(data)", 1)[1].split(
        "function renderRecommendAmounts(data)", 1
    )[0]
    assert "$('#res-standard-result').addClass('hidden')" in restricted_source
    assert "renderPredictionWarnings(prediction);" in restricted_source
    assert "innerHTML" not in restricted_source
    assert "renderMemberRecommendation" not in restricted_source

    restricted_html = html.split('id="res-restricted-lowest"', 1)[1].split("<!-- 보완 투찰률", 1)[0]
    assert "적격심사가 아닌" not in restricted_html
    assert "나라장터에 제한적최저가(낙찰하한율)로 등록된 공고입니다" in restricted_html
    assert "실제 적격심사 공고일 수 있습니다" in restricted_html
