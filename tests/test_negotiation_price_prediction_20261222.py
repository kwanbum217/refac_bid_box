"""협상에의한계약(낙030005) 가격평가 배점 AI 예측 표기 계약 시험."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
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


@pytest.fixture
def as_user():
    def _set_user(user_id: int) -> None:
        app.dependency_overrides[require_current_user] = lambda: SimpleNamespace(id=user_id)

    yield _set_user
    app.dependency_overrides.pop(require_current_user, None)


def _create_bid(
    db,
    *,
    notice_no: str,
    method_name: str | None = "협상에의한계약-협상에 의한 낙찰자 결정",
    method_code: str | None = "낙030005",
    raw_data_overrides: dict | None = None,
) -> BidAnnouncement:
    now = utcnow()
    raw_data = {
        "prearngPrceDcsnMthdNm": "복수예가",
        "srvceDivNm": "일반용역",
        "totPrdprcNum": "12",
        "drwtPrdprcNum": "3",
    }
    if method_name is not None:
        raw_data["sucsfbidMthdNm"] = method_name
    if method_code is not None:
        raw_data["sucsfbidMthdCd"] = method_code
    if raw_data_overrides:
        raw_data.update(raw_data_overrides)
    bid = BidAnnouncement(
        bid_ntce_no=notice_no,
        bid_ntce_ord="00",
        bid_ntce_nm="협상에의한계약 가격평가 예측 시험 공고",
        dminstt_nm="테스트 수요기관",
        ntce_instt_nm="조달청",
        category="Servc",
        presmpt_prce=400_000_000,
        base_amount=400_000_000,
        bid_ntce_dt=now - timedelta(days=2),
        bid_clse_dt=now + timedelta(days=3),
        openg_dt=now + timedelta(days=4),
        collected_at=now,
        raw_data=raw_data,
    )
    db.add(bid)
    db.commit()
    db.refresh(bid)
    return bid


def _stub_prediction(monkeypatch):
    def _fake_predict(payload, request, db, user=None):
        return PredictPriceResponse(
            status="success",
            optimal_price=440_000_000,
            prediction_rate=88.0,
            rate_low=87.0,
            rate_high=89.0,
            price_low=435_000_000,
            price_high=445_000_000,
            model_name="테스트 예측 모델",
            model_id=payload.selected_model or "test-model",
            requested_model=payload.selected_model or "test-model",
            fallback_used=False,
            fallback_reason=None,
            message="테스트 stub 응답",
        )

    monkeypatch.setattr(evaluations, "predict_price_api", _fake_predict)
    monkeypatch.setattr(
        evaluations,
        "load_serving_accuracy",
        lambda: {"available": False, "rmse_display": None, "promoted_date": None},
    )


def test_negotiation_price_prediction_uses_code_and_rates_only():
    from src.app.services import prediction_applicability

    judge = getattr(prediction_applicability, "negotiation_price_prediction", None)
    assert callable(judge), "협상 가격평가 예측 판정 함수가 없습니다"

    notice = judge(
        {
            "sucsfbidMthdCd": "낙030005",
            "sucsfbidMthdNm": "협상에의한계약",
            "techAbltEvlRt": "70",
            "bidPrceEvlRt": "30",
        }
    )
    assert notice is not None
    assert notice.method_code == "낙030005"
    assert notice.tech_eval_rate == Decimal("70")
    assert notice.price_eval_rate == Decimal("30")
    assert notice.price_eval_rate_text == "30"
    assert notice.tech_eval_rate_text == "70"
    assert "가격평가 30점" in notice.message
    assert "제안서 점수" in notice.message
    assert "낙찰을 뜻하지 않습니다" in notice.message

    # 공고명에 협상에의한계약이 있어도 코드가 다르면 표기하지 않는다.
    assert (
        judge(
            {
                "sucsfbidMthdCd": "낙030022",
                "sucsfbidMthdNm": "협상에의한계약",
                "techAbltEvlRt": "80",
                "bidPrceEvlRt": "20",
            }
        )
        is None
    )
    assert (
        judge({"sucsfbidMthdNm": "협상에의한계약", "techAbltEvlRt": "80", "bidPrceEvlRt": "20"})
        is None
    )
    # 가격 비율이 0 이거나 없거나 잘못된 값이면 표기하지 않는다.
    for price_rate in ("0", "0.0", "", None, "not-a-number"):
        assert (
            judge(
                {
                    "sucsfbidMthdCd": "낙030005",
                    "techAbltEvlRt": "80",
                    "bidPrceEvlRt": price_rate,
                }
            )
            is None
        )
    # 적격심사로 재분류된 공고는 기존 동작을 유지한다.
    assert (
        judge(
            {
                "sucsfbidMthdCd": "낙030005",
                "techAbltEvlRt": "80",
                "bidPrceEvlRt": "20",
            },
            method_reclass="qualification",
        )
        is None
    )
    assert judge(None) is None


def test_negotiation_price_prediction_keeps_announcement_rates():
    from src.app.services import prediction_applicability

    judge = getattr(prediction_applicability, "negotiation_price_prediction", None)
    assert callable(judge)

    ratio_90 = judge(
        {
            "sucsfbidMthdCd": "낙030005",
            "techAbltEvlRt": "90",
            "bidPrceEvlRt": "10",
        }
    )
    ratio_70 = judge(
        {
            "sucsfbidMthdCd": "낙030005",
            "techAbltEvlRt": "70",
            "bidPrceEvlRt": "30",
        }
    )
    assert ratio_90 is not None
    assert ratio_70 is not None
    assert ratio_90.price_eval_rate == Decimal("10")
    assert ratio_70.price_eval_rate == Decimal("30")
    assert ratio_90.message != ratio_70.message


def test_recommend_returns_negotiation_price_prediction_notice(
    client, isolated_db, as_user, monkeypatch
):
    as_user(10)
    _stub_prediction(monkeypatch)
    bid = _create_bid(
        isolated_db,
        notice_no="NEGO-PRICE-REC-001",
        raw_data_overrides={"techAbltEvlRt": "70", "bidPrceEvlRt": "30"},
    )

    response = client.post(RECOMMEND_URL, json={"bid_id": bid.id})

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["blocked"] is True
    assert body["blocked_reason"].startswith("NEGOTIATION_CONTRACT")
    assert body["prediction"] is not None
    assert body["prediction"]["optimal_price"] == 440_000_000
    assert body.get("prediction_not_applicable") is None
    notice = body.get("negotiation_price_prediction")
    assert notice is not None, "협상 공고 가격평가 예측 안내가 응답에 없습니다"
    assert notice["method_code"] == "낙030005"
    assert notice["method_family"] == "협상에의한계약"
    assert notice["tech_eval_rate"] == 70.0
    assert notice["price_eval_rate"] == 30.0
    assert "가격평가 30점" in notice["message"]
    assert "낙찰을 뜻하지 않습니다" in notice["message"]


def test_recommend_omits_notice_for_zero_missing_and_reclassified_negotiation(
    client, isolated_db, as_user, monkeypatch
):
    from src.app.models.method_reclass import NoticeMethodReclassification
    from src.app.services.method_reclass_rules import RULE_VERSION

    as_user(10)
    _stub_prediction(monkeypatch)
    zero_rate = _create_bid(
        isolated_db,
        notice_no="NEGO-PRICE-REC-ZERO",
        raw_data_overrides={"techAbltEvlRt": "100", "bidPrceEvlRt": "0"},
    )
    missing_rate = _create_bid(
        isolated_db,
        notice_no="NEGO-PRICE-REC-MISS",
        raw_data_overrides={"techAbltEvlRt": "80"},
    )
    reclassified = _create_bid(
        isolated_db,
        notice_no="NEGO-PRICE-REC-QUAL",
        raw_data_overrides={"techAbltEvlRt": "80", "bidPrceEvlRt": "20"},
    )
    isolated_db.add(
        NoticeMethodReclassification(
            bid_ntce_no=reclassified.bid_ntce_no,
            bid_ntce_ord=reclassified.bid_ntce_ord,
            category=reclassified.category,
            source_method_code="낙030005",
            verdict="qualification",
            rule_key=None,
            rule_version=RULE_VERSION,
            judged_at=utcnow(),
        )
    )
    isolated_db.commit()

    zero_rate_id = zero_rate.id
    missing_rate_id = missing_rate.id
    reclassified_id = reclassified.id
    for bid_id, notice_no in (
        (zero_rate_id, "NEGO-PRICE-REC-ZERO"),
        (missing_rate_id, "NEGO-PRICE-REC-MISS"),
        (reclassified_id, "NEGO-PRICE-REC-QUAL"),
    ):
        body = client.post(RECOMMEND_URL, json={"bid_id": bid_id}).json()
        assert body.get("negotiation_price_prediction") is None, (
            f"{notice_no} 공고에는 가격평가 예측 표기가 붙으면 안 됩니다"
        )
        if notice_no != "NEGO-PRICE-REC-QUAL":
            assert body.get("prediction") is None, (
                f"{notice_no} 공고에는 가격평가 예측가가 붙으면 안 됩니다"
            )

    reclassified_body = client.post(RECOMMEND_URL, json={"bid_id": reclassified_id}).json()
    assert reclassified_body["prediction"] is not None
    assert reclassified_body.get("negotiation_price_prediction") is None


def test_recommend_keeps_other_methods_unchanged(client, isolated_db, as_user, monkeypatch):
    as_user(10)
    _stub_prediction(monkeypatch)
    limited = _create_bid(
        isolated_db,
        notice_no="NEGO-PRICE-REC-OTHER",
        method_name="제한적최저가(낙찰하한율)",
        method_code="낙030022",
        raw_data_overrides={"sucsfbidLwltRate": "87.745"},
    )
    spcc = _create_bid(
        isolated_db,
        notice_no="NEGO-PRICE-REC-SPCC",
        method_name="규격가격동시입찰",
        method_code="낙030002",
        raw_data_overrides={"techAbltEvlRt": "80", "bidPrceEvlRt": "20"},
    )

    limited_body = client.post(RECOMMEND_URL, json={"bid_id": limited.id}).json()
    assert limited_body["prediction"]["optimal_price"] == 440_000_000
    assert limited_body.get("negotiation_price_prediction") is None
    assert limited_body.get("prediction_not_applicable") is None

    spcc_body = client.post(RECOMMEND_URL, json={"bid_id": spcc.id}).json()
    assert spcc_body["prediction"] is None
    assert spcc_body.get("prediction_not_applicable") is not None
    assert spcc_body.get("negotiation_price_prediction") is None


def test_list_badge_mapping_marks_only_negotiation_with_price_rate(isolated_db):
    from src.app.services import bid_queries

    badge_rates = getattr(bid_queries, "negotiation_price_badge_rates", None)
    assert callable(badge_rates), "목록 배지용 판정 함수가 없습니다"

    marked = _create_bid(
        isolated_db,
        notice_no="NEGO-PRICE-LIST-OK",
        raw_data_overrides={"techAbltEvlRt": "90", "bidPrceEvlRt": "10"},
    )
    zero_rate = _create_bid(
        isolated_db,
        notice_no="NEGO-PRICE-LIST-ZERO",
        raw_data_overrides={"techAbltEvlRt": "100", "bidPrceEvlRt": "0"},
    )
    other = _create_bid(
        isolated_db,
        notice_no="NEGO-PRICE-LIST-OTHER",
        method_name="제한적최저가(낙찰하한율)",
        method_code="낙030022",
        raw_data_overrides={"techAbltEvlRt": "80", "bidPrceEvlRt": "20"},
    )

    badges = badge_rates([marked, zero_rate, other], {})

    assert badges == {marked.id: "10"}


@pytest.mark.parametrize(
    ("raw_data", "method_reclass", "expected"),
    [
        (
            {"sucsfbidMthdCd": "낙030022", "sucsfbidLwltRate": "87.745"},
            None,
            "제한적최저가 AI 예측",
        ),
        ({"sucsfbidMthdCd": "낙030022"}, None, None),
        (
            {"sucsfbidMthdCd": "낙030022", "sucsfbidLwltRate": "87.745"},
            "qualification",
            None,
        ),
        (
            {"sucsfbidMthdCd": "낙030002", "sucsfbidLwltRate": "87.745"},
            None,
            None,
        ),
    ],
)
def test_restricted_lowest_price_list_badge_conditions(raw_data, method_reclass, expected):
    from src.app.services import prediction_applicability

    judge = getattr(prediction_applicability, "restricted_lowest_price_prediction_badge", None)
    assert callable(judge), "제한적최저가 목록 표기 판정 함수가 없습니다"
    assert judge(raw_data, method_reclass=method_reclass) == expected


def test_list_badge_mapping_marks_restricted_lowest_price(isolated_db):
    from src.app.services import bid_queries

    badge_labels = getattr(bid_queries, "restricted_lowest_price_badge_labels", None)
    assert callable(badge_labels), "제한적최저가 목록 배지 함수가 없습니다"

    marked = _create_bid(
        isolated_db,
        notice_no="NEGO-PRICE-LIST-LWLT-OK",
        method_name="제한적최저가(낙찰하한율)",
        method_code="낙030022",
        raw_data_overrides={"sucsfbidLwltRate": "87.745"},
    )
    no_lwlt = _create_bid(
        isolated_db,
        notice_no="NEGO-PRICE-LIST-LWLT-NONE",
        method_name="제한적최저가(낙찰하한율)",
        method_code="낙030022",
    )
    spcc = _create_bid(
        isolated_db,
        notice_no="NEGO-PRICE-LIST-LWLT-SPCC",
        method_name="규격가격동시입찰",
        method_code="낙030002",
        raw_data_overrides={"sucsfbidLwltRate": "87.745"},
    )

    labels = badge_labels([marked, no_lwlt, spcc], {})

    assert labels == {marked.id: "제한적최저가 AI 예측"}


def test_detail_template_has_negotiation_price_panel_and_wording():
    source = Path("src/app/templates/bids/detail.html").read_text(encoding="utf-8")

    for element_id in (
        "res-negotiation-price",
        "res-negotiation-price-rate",
        "res-negotiation-optimal-price",
        "res-negotiation-prediction-rate",
        "res-negotiation-price-range",
        "res-negotiation-price-message",
        "negotiation-price-prediction-note",
    ):
        assert f'id="{element_id}"' in source
    assert "negotiation_price_prediction" in source
    assert "function negotiationPriceReady" in source
    assert "function renderNegotiationPricePrediction" in source
    assert "$('#res-negotiation-price-message').text(notice.message" in source
    assert "$('#negotiation-price-prediction-note')" in source
    assert "negotiation_price_notice_message" in source


def test_list_template_has_negotiation_price_badge():
    source = Path("src/app/templates/bids/list.html").read_text(encoding="utf-8")

    assert "negotiation_price_badges" in source
    assert "가격평가 {{ negotiation_price_badges[bid.id] }}점 AI 예측" in source
    assert "restricted_lowest_price_badges" in source
    assert "{{ restricted_lowest_price_badges[bid.id] }}" in source
