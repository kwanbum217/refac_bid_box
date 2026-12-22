"""적격심사·제한적최저가·소액수의견적 공고의 낙찰하한율 하한 규칙 시험."""

from __future__ import annotations

from decimal import ROUND_CEILING, Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.app.api.v1.evaluations import require_current_user
from src.app.core.timeutil import utcnow
from src.app.main import app
from src.app.models.bids import BidAnnouncement
from src.app.schemas.predictions import PredictPriceResponse

RECOMMEND_URL = "/api/v1/evaluations/recommend"
PREDICT_URL = "/api/v1/predictions/predict-price"
FLOOR_METHOD_CODES = ("낙030001", "낙030022", "낙030029")
REFERENCE_AMOUNT = 333_333_333
LWLT_RATE = "87.745"
EXPECTED_FLOOR_PRICE = int(
    (Decimal(str(REFERENCE_AMOUNT)) * Decimal(LWLT_RATE) / Decimal("100")).to_integral_value(
        rounding=ROUND_CEILING
    )
)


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
    method_code: str | None,
    method_name: str = "적격심사-적격심사",
    lwlt_rate: str | None = LWLT_RATE,
) -> BidAnnouncement:
    now = utcnow()
    raw_data = {
        "prearngPrceDcsnMthdNm": "복수예가",
        "sucsfbidMthdNm": method_name,
        "srvceDivNm": "일반용역",
        "totPrdprcNum": "12",
        "drwtPrdprcNum": "3",
    }
    if method_code is not None:
        raw_data["sucsfbidMthdCd"] = method_code
    if lwlt_rate is not None:
        raw_data["sucsfbidLwltRate"] = lwlt_rate
    bid = BidAnnouncement(
        bid_ntce_nm="낙찰하한율 하한 규칙 시험 공고",
        bid_ntce_no=notice_no,
        bid_ntce_ord="000",
        ntce_instt_nm="테스트 공고기관",
        dminstt_nm="테스트 수요기관",
        base_amount=REFERENCE_AMOUNT,
        presmpt_prce=REFERENCE_AMOUNT,
        bid_ntce_dt=now,
        bid_clse_dt=now,
        openg_dt=now,
        collected_at=now,
        category="Servc",
        raw_data=raw_data,
    )
    db.add(bid)
    db.commit()
    db.refresh(bid)
    return bid


def _stub_model(monkeypatch, *, predicted_rate: float, interval: tuple[float, float]):
    from src.app.api.v1 import predictions

    monkeypatch.setattr(predictions, "enforce_anonymous_api_quota", lambda *a, **k: None)
    monkeypatch.setattr(
        predictions,
        "build_serving_features",
        lambda *a, **k: {"lwlt_rate_missing": 0.0},
    )
    monkeypatch.setattr(
        predictions,
        "predict_optimal_price_with_provenance",
        lambda model, features: SimpleNamespace(
            predicted_rate=predicted_rate,
            actual_model="stub-model",
            requested_model=model,
            fallback_used=False,
            fallback_reason=None,
        ),
    )
    monkeypatch.setattr(
        predictions,
        "predict_interval",
        lambda model, features: (interval[0], interval[1], 0.8),
    )


@pytest.mark.parametrize("method_code", FLOOR_METHOD_CODES)
def test_predict_price_applies_floor_for_three_methods(
    client, isolated_db, monkeypatch, method_code
):
    _stub_model(monkeypatch, predicted_rate=0.876006, interval=(87.5, 92.0))
    bid = _create_bid(isolated_db, notice_no=f"FLOOR-{method_code}", method_code=method_code)

    response = client.post(PREDICT_URL, json={"bid_id": bid.id, "user_price": "0"})
    assert response.status_code == 200, response.text
    body = response.json()

    assert body["floor_applied"] is True
    assert body["floor_rate"] == pytest.approx(87.745)
    assert body["prediction_rate"] == pytest.approx(87.745)
    assert body["optimal_price"] == EXPECTED_FLOOR_PRICE
    assert body["rate_low"] == pytest.approx(87.745)
    assert body["price_low"] == EXPECTED_FLOOR_PRICE
    assert body["rate_high"] == pytest.approx(92.0)
    assert body["raw_prediction_rate"] == pytest.approx(87.6006)
    assert body["raw_optimal_price"] < EXPECTED_FLOOR_PRICE
    assert body["floor_notice"]
    assert "87.6006" in body["floor_notice"]
    assert "87.745" in body["floor_notice"]
    assert "예정가격" in body["floor_notice"]
    assert "보장하지 않습니다" in body["floor_notice"]
    assert body["floor_notice"] in body["message"]


def test_predict_price_leaves_prediction_above_floor_unchanged(client, isolated_db, monkeypatch):
    _stub_model(monkeypatch, predicted_rate=0.91, interval=(90.5, 93.0))
    bid = _create_bid(isolated_db, notice_no="FLOOR-ABOVE", method_code="낙030001")

    response = client.post(PREDICT_URL, json={"bid_id": bid.id, "user_price": "0"})
    assert response.status_code == 200, response.text
    body = response.json()

    assert body["floor_applied"] is False
    assert body["floor_rate"] is None
    assert body["floor_notice"] is None
    assert body["prediction_rate"] == pytest.approx(91.0)
    assert body["raw_prediction_rate"] == pytest.approx(91.0)
    assert body["optimal_price"] == int(REFERENCE_AMOUNT * 0.91)
    assert body["raw_optimal_price"] == body["optimal_price"]
    assert body["rate_low"] == pytest.approx(90.5)
    assert body["rate_high"] == pytest.approx(93.0)
    assert "하한율을 예측값으로 사용" not in body["message"]


@pytest.mark.parametrize(
    ("method_code", "lwlt_rate"),
    [("낙030005", LWLT_RATE), ("낙030001", "0"), ("낙030022", None)],
)
def test_predict_price_skips_floor_when_method_or_lwlt_not_eligible(
    client, isolated_db, monkeypatch, method_code, lwlt_rate
):
    _stub_model(monkeypatch, predicted_rate=0.86, interval=(85.0, 88.0))
    bid = _create_bid(
        isolated_db,
        notice_no=f"FLOOR-SKIP-{method_code}-{lwlt_rate}",
        method_code=method_code,
        lwlt_rate=lwlt_rate,
    )

    response = client.post(PREDICT_URL, json={"bid_id": bid.id, "user_price": "0"})
    assert response.status_code == 200, response.text
    body = response.json()

    assert body["floor_applied"] is False
    assert body["floor_notice"] is None
    assert body["prediction_rate"] == pytest.approx(86.0)
    assert body["optimal_price"] == int(REFERENCE_AMOUNT * 0.86)
    assert body["raw_prediction_rate"] == pytest.approx(86.0)


def test_recommend_prediction_carries_floor_fields(client, isolated_db, as_user, monkeypatch):
    from src.app.api.v1 import evaluations

    as_user(10)

    def _fake_predict(payload, request, db, user=None):
        return PredictPriceResponse(
            status="success",
            optimal_price=EXPECTED_FLOOR_PRICE,
            prediction_rate=87.745,
            rate_low=87.745,
            rate_high=92.0,
            price_low=EXPECTED_FLOOR_PRICE,
            price_high=int(REFERENCE_AMOUNT * 0.92),
            model_name="대역 모델",
            model_id="stub-model",
            requested_model=payload.selected_model or "stub-model",
            fallback_used=False,
            fallback_reason=None,
            message="테스트용 예측 대역 응답",
            floor_applied=True,
            floor_rate=87.745,
            floor_notice="모델 계산값 87.6006%가 공고 낙찰하한율 87.745%보다 낮아 하한율을 예측값으로 사용했습니다.",
            raw_prediction_rate=87.6006,
            raw_optimal_price=292_483_333,
        )

    monkeypatch.setattr(evaluations, "predict_price_api", _fake_predict)
    monkeypatch.setattr(
        evaluations,
        "load_serving_accuracy",
        lambda: {"available": False, "rmse_display": None, "promoted_date": None},
    )
    bid = _create_bid(
        isolated_db,
        notice_no="FLOOR-RECOMMEND-001",
        method_name="제한적최저가(낙찰하한율)-제한적최저가(낙찰하한율)",
        method_code="낙030022",
    )

    response = client.post(RECOMMEND_URL, json={"bid_id": bid.id})
    assert response.status_code == 200, response.text
    prediction = response.json()["prediction"]
    assert prediction["floor_applied"] is True
    assert prediction["floor_rate"] == pytest.approx(87.745)
    assert prediction["raw_prediction_rate"] == pytest.approx(87.6006)
    assert prediction["raw_optimal_price"] == 292_483_333
    assert "87.6006" in prediction["floor_notice"]


def test_report_prediction_section_applies_floor_and_keeps_raw(isolated_db, monkeypatch):
    from src.app.services.report import notice_facts

    def _fake_outcome(model, features):
        return SimpleNamespace(
            predicted_rate=0.876006,
            actual_model="stub-model",
            requested_model=model,
            fallback_used=False,
            fallback_reason=None,
        )

    monkeypatch.setattr(
        notice_facts,
        "build_serving_features",
        lambda *a, **k: {"lwlt_rate_missing": 0.0},
    )
    monkeypatch.setattr(notice_facts, "predict_optimal_price_with_provenance", _fake_outcome)
    monkeypatch.setattr(
        notice_facts,
        "predict_interval",
        lambda model, features: (87.5, 92.0, 0.8),
    )
    monkeypatch.setattr(
        notice_facts,
        "ModelRegistry",
        SimpleNamespace(get_model=lambda model_id: None),
    )
    bid = _create_bid(
        isolated_db,
        notice_no="FLOOR-REPORT-001",
        method_name="제한적최저가(낙찰하한율)",
        method_code="낙030022",
    )

    section = notice_facts._prediction_section(isolated_db, bid, REFERENCE_AMOUNT, 87.745)
    assert section is not None
    assert section["floor_applied"] is True
    assert section["floor_rate"] == pytest.approx(87.745)
    assert section["predicted_rate_percent"] == pytest.approx(87.745)
    assert section["ai_price"] == EXPECTED_FLOOR_PRICE
    assert section["interval_low_price"] == EXPECTED_FLOOR_PRICE
    assert section["raw_predicted_rate_percent"] == pytest.approx(87.6006)
    assert section["raw_ai_price"] < EXPECTED_FLOOR_PRICE
    assert section["below_lower_limit"] is False
    assert "87.6006" in section["floor_notice"]
    assert "87.745" in section["floor_notice"]


def test_report_text_includes_floor_notice():
    from src.app.services.report.report_text import _prediction_texts

    lines = _prediction_texts(
        {
            "prediction": {
                "ai_price": EXPECTED_FLOOR_PRICE,
                "predicted_rate_percent": 87.745,
                "floor_applied": True,
                "floor_notice": "모델 계산값 87.6006%가 공고 낙찰하한율 87.745%보다 낮아 하한율을 예측값으로 사용했습니다.",
            }
        }
    )
    assert any("모델 계산값 87.6006%" in line for line in lines)
    assert any("87.745%" in line for line in lines)


def test_chatbot_formats_applied_floor_to_three_decimals_and_shows_notice():
    from src.app.api.v1.chatbot_format import _build_direct_tool_answer

    notice = (
        "모델 계산값 87.6006%가 공고 낙찰하한율 87.745%보다 낮아 하한율을 예측값으로 사용했습니다."
    )
    answer = _build_direct_tool_answer(
        {
            "tool_results": {
                "bid_prediction": {
                    "status": "success",
                    "bid": {
                        "bid_ntce_nm": "하한 시험 공고",
                        "bid_ntce_no": "20261223-FLOOR-01",
                        "bid_ntce_ord": "000",
                        "dminstt_nm": "테스트 수요기관",
                    },
                    "reference_amount": REFERENCE_AMOUNT,
                    "prediction_rate": 87.745,
                    "optimal_price": EXPECTED_FLOOR_PRICE,
                    "floor_applied": True,
                    "floor_rate": 87.745,
                    "floor_notice": notice,
                    "raw_prediction_rate": 87.6006,
                    "raw_optimal_price": 292_483_333,
                    "model_name": "stub-model",
                }
            }
        }
    )
    assert "87.745%" in answer
    assert notice in answer


def test_templates_and_frontend_show_floor_notice_and_three_decimals():
    detail_html = Path("src/app/templates/bids/detail.html").read_text(encoding="utf-8")
    report_html = Path("src/app/templates/bids/notice_report.html").read_text(encoding="utf-8")
    app_tsx = Path("frontend/src/App.tsx").read_text(encoding="utf-8")

    assert 'id="res-floor-notice"' in detail_html
    assert 'id="res-restricted-floor-notice"' in detail_html
    assert "prediction.floor_applied ? 3 : 2" in detail_html
    assert "floor_notice" in report_html
    assert "floor_notice" in app_tsx
    assert "predicted_rate.toFixed(3)" in app_tsx


def test_prediction_common_function_directly_clamps_interval_and_price():
    from src.ml.prediction_api import apply_lowest_bid_floor

    result = apply_lowest_bid_floor(
        method_code="낙030029",
        lwlt_rate=LWLT_RATE,
        reference_amount=REFERENCE_AMOUNT,
        predicted_rate_percent=87.6,
        optimal_price=292_000_000,
        rate_low=87.0,
        rate_high=87.2,
        price_low=290_000_000,
        price_high=291_000_000,
    )
    assert result.floor_applied is True
    assert result.prediction_rate == pytest.approx(87.745)
    assert result.optimal_price == EXPECTED_FLOOR_PRICE
    assert result.rate_low == pytest.approx(87.745)
    assert result.rate_high == pytest.approx(87.745)
    assert result.price_low == EXPECTED_FLOOR_PRICE
    assert result.price_high == EXPECTED_FLOOR_PRICE


def test_floor_rule_raises_amount_when_rounded_rate_equals_floor():
    from src.ml.prediction_api import apply_lowest_bid_floor

    result = apply_lowest_bid_floor(
        method_code="낙030001",
        lwlt_rate="89.995",
        reference_amount=200_000_000,
        predicted_rate_percent=89.995,
        optimal_price=179_989_920,
    )
    assert result.floor_applied is True
    assert result.floor_rate == pytest.approx(89.995)
    assert result.prediction_rate == pytest.approx(89.995)
    assert result.raw_prediction_rate == pytest.approx(89.995)
    assert result.optimal_price == 179_990_000
    assert result.raw_optimal_price == 179_989_920
    assert result.notice is not None
    assert "179,989,920" in result.notice
    assert "89.995" in result.notice
    assert "예정가격" in result.notice
    assert "보장하지 않습니다" in result.notice
    assert "모델 계산값 89.995%가 공고 낙찰하한율 89.995%보다 낮" not in result.notice
    assert "하한율을 예측값으로 사용" not in result.notice


def test_floor_rule_raises_truncated_amount_at_exact_floor_rate():
    from src.ml.prediction_api import apply_lowest_bid_floor

    reference_amount = 123_456_789
    raw_price = int(Decimal(str(reference_amount)) * Decimal("0.87745"))
    floor_price = int(
        (Decimal(str(reference_amount)) * Decimal("87.745") / Decimal("100")).to_integral_value(
            rounding=ROUND_CEILING
        )
    )
    assert raw_price < floor_price

    result = apply_lowest_bid_floor(
        method_code="낙030022",
        lwlt_rate="87.745",
        reference_amount=reference_amount,
        predicted_rate_percent=87.745,
        optimal_price=raw_price,
    )
    assert result.floor_applied is True
    assert result.floor_rate == pytest.approx(87.745)
    assert result.prediction_rate == pytest.approx(87.745)
    assert result.optimal_price == floor_price
    assert result.raw_optimal_price == raw_price
    # 예측 비율이 그대로이고 원 단위 올림으로 1원만 달라진 경우는 강조하지 않습니다.
    assert result.notice is None
    assert result.price_raised is False
    assert result.interval_notice is None


def test_floor_rule_interval_only_uses_small_notice_without_emphasis():
    from src.ml.prediction_api import apply_lowest_bid_floor

    result = apply_lowest_bid_floor(
        method_code="낙030022",
        lwlt_rate="87.745",
        reference_amount=100_000_000,
        predicted_rate_percent=90.0,
        optimal_price=90_000_000,
        rate_low=85.0,
        rate_high=95.0,
        price_low=85_000_000,
        price_high=95_000_000,
    )
    assert result.floor_applied is True
    assert result.notice is None
    assert result.price_raised is False
    assert result.interval_notice is not None
    assert "87.745" in result.interval_notice
    assert "아래쪽" in result.interval_notice
    assert result.prediction_rate == pytest.approx(90.0)
    assert result.optimal_price == 90_000_000
    assert result.price_low == 87_745_000


def test_floor_rule_keeps_amount_when_reference_or_ratio_is_not_applicable():
    from src.ml.prediction_api import apply_lowest_bid_floor

    zero_reference = apply_lowest_bid_floor(
        method_code="낙030029",
        lwlt_rate="89.995",
        reference_amount=0,
        predicted_rate_percent=89.995,
        optimal_price=100,
    )
    assert zero_reference.floor_applied is False
    assert zero_reference.optimal_price == 100
    assert zero_reference.notice is None

    non_ratio = apply_lowest_bid_floor(
        method_code="낙030029",
        lwlt_rate="89.995",
        reference_amount=200_000_000,
        predicted_rate_percent=89.995,
        optimal_price=100,
    )
    assert non_ratio.floor_applied is False
    assert non_ratio.optimal_price == 100
    assert non_ratio.raw_optimal_price == 100
    assert non_ratio.notice is None


def test_floor_rule_never_leaves_final_amount_below_floor_price():
    from src.ml.prediction_api import apply_lowest_bid_floor

    references = (1, 999, 123_456_789, 200_000_000, 333_333_333)
    floor_rates = ("87.745", "89.995", "90")
    offsets = (
        Decimal("-0.2"),
        Decimal("-0.00004"),
        Decimal("0"),
        Decimal("0.00004"),
        Decimal("0.2"),
    )
    for method_code in FLOOR_METHOD_CODES:
        for reference_amount in references:
            for floor_text in floor_rates:
                floor = Decimal(floor_text)
                floor_price = int(
                    (Decimal(str(reference_amount)) * floor / Decimal("100")).to_integral_value(
                        rounding=ROUND_CEILING
                    )
                )
                for offset in offsets:
                    rate_percent = floor + offset
                    raw_price = int(Decimal(str(reference_amount)) * rate_percent / Decimal("100"))
                    result = apply_lowest_bid_floor(
                        method_code=method_code,
                        lwlt_rate=floor_text,
                        reference_amount=reference_amount,
                        predicted_rate_percent=round(float(rate_percent), 4),
                        optimal_price=raw_price,
                    )
                    assert result.optimal_price >= floor_price, (
                        method_code,
                        reference_amount,
                        rate_percent,
                    )
                    assert result.raw_optimal_price == raw_price
                    if result.optimal_price != raw_price:
                        assert result.floor_applied is True
