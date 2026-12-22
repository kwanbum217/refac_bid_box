"""규격가격동시입찰(낙030002) 공고 AI 예측가 차단 계약 시험."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.app.api.v1 import evaluations, predictions
from src.app.api.v1.evaluations import require_current_user
from src.app.core.timeutil import utcnow
from src.app.main import app
from src.app.models.bids import BidAnnouncement
from src.app.schemas.predictions import PredictPriceResponse

RECOMMEND_URL = "/api/v1/evaluations/recommend"
PREDICT_URL = "/api/v1/predictions/predict-price"
SPCC_FAMILY = "규격가격동시입찰"
SPCC_REASON = "낙찰하한율 없이 제안서 통과 업체 중 예정가격 이하 최저가 낙찰"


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
    method_name: str | None = "규격가격동시입찰",
    method_code: str | None = "낙030002",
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
    else:
        raw_data["sucsfbidMthdNm"] = "공고서참조"
    if method_code is not None:
        raw_data["sucsfbidMthdCd"] = method_code
    if raw_data_overrides:
        raw_data.update(raw_data_overrides)
    bid = BidAnnouncement(
        bid_ntce_no=notice_no,
        bid_ntce_ord="00",
        bid_ntce_nm="규격가격동시입찰 시험 공고",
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


def test_prediction_applicability_flags_only_spec_price_simultaneous_bid():
    assert Path("src/app/services/prediction_applicability.py").exists(), (
        "예측 불가 판정 단일 함수 모듈이 없습니다"
    )
    from src.app.services.prediction_applicability import prediction_not_applicable

    notice = prediction_not_applicable(
        {"sucsfbidMthdCd": "낙030002", "sucsfbidMthdNm": "규격가격동시입찰"}
    )
    assert notice is not None
    assert notice.code == "PREDICTION_NOT_APPLICABLE"
    assert notice.method_family == SPCC_FAMILY
    assert notice.message == SPCC_REASON

    assert (
        prediction_not_applicable(
            {"sucsfbidMthdCd": "낙030002", "sucsfbidMthdNm": "규격가격동시입찰"},
            method_reclass="qualification",
        )
        is None
    )
    assert (
        prediction_not_applicable({"sucsfbidMthdCd": "낙030002", "sucsfbidMthdNm": "공고서참조"})
        is not None
    )
    assert (
        prediction_not_applicable(
            {
                "sucsfbidMthdCd": "낙030004",
                "sucsfbidMthdNm": "규격가격동시입찰-제안적격자 중 예가 내 최저가 투찰자",
            }
        )
        is not None
    )
    assert (
        prediction_not_applicable(
            {"sucsfbidMthdCd": "낙030022", "sucsfbidMthdNm": "제한적최저가(낙찰하한율)"}
        )
        is None
    )
    assert (
        prediction_not_applicable({"sucsfbidMthdCd": "낙030001", "sucsfbidMthdNm": "적격심사제"})
        is None
    )
    assert (
        prediction_not_applicable(
            {"sucsfbidMthdCd": "낙030005", "sucsfbidMthdNm": "협상에의한계약"}
        )
        is None
    )
    assert prediction_not_applicable({"sucsfbidMthdNm": ""}) is None
    assert prediction_not_applicable(None) is None


def test_predict_api_returns_422_for_spec_price_without_model_call(
    client, isolated_db, monkeypatch
):
    bid = _create_bid(isolated_db, notice_no="SPCC-PRED-001")
    monkeypatch.setattr(predictions, "enforce_anonymous_api_quota", lambda *a, **k: None)

    def _boom(*args, **kwargs):
        raise AssertionError("규격가격동시입찰 공고는 예측 모델을 호출하면 안 됩니다")

    monkeypatch.setattr(predictions, "build_serving_features", _boom)
    monkeypatch.setattr(predictions, "predict_optimal_price_with_provenance", _boom)

    response = client.post(PREDICT_URL, json={"bid_id": bid.id, "user_price": "400000000"})

    assert response.status_code == 422, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "PREDICTION_NOT_APPLICABLE"
    assert detail["method_family"] == SPCC_FAMILY
    assert detail["message"] == SPCC_REASON


def test_predict_api_does_not_block_other_methods(client, isolated_db, monkeypatch):
    bid = _create_bid(
        isolated_db,
        notice_no="SPCC-PRED-OTHER-001",
        method_name="제한적최저가(낙찰하한율)",
        method_code="낙030022",
    )
    seen: dict[str, bool] = {"called": False}
    monkeypatch.setattr(predictions, "enforce_anonymous_api_quota", lambda *a, **k: None)

    def _fake_features(*args, **kwargs):
        return SimpleNamespace(values=[0.0], pass_ratio=0.9, as_dict=lambda: {})

    def _fake_predict(model, features):
        seen["called"] = True
        raise RuntimeError("stub 이후 예측 경로에서 멈춥니다")

    monkeypatch.setattr(predictions, "build_serving_features", _fake_features)
    monkeypatch.setattr(predictions, "predict_optimal_price_with_provenance", _fake_predict)

    response = client.post(PREDICT_URL, json={"bid_id": bid.id, "user_price": "400000000"})

    assert response.status_code != 422, response.text
    assert seen["called"] is True


def test_recommend_returns_type_and_reason_without_prediction_for_spec_price(
    client, isolated_db, as_user, monkeypatch
):
    as_user(10)
    bid = _create_bid(isolated_db, notice_no="SPCC-REC-001")

    def _fail(*args, **kwargs):
        raise AssertionError("규격가격동시입찰 추천은 예측 API를 호출하면 안 됩니다")

    monkeypatch.setattr(evaluations, "predict_price_api", _fail)
    monkeypatch.setattr(
        evaluations,
        "load_serving_accuracy",
        lambda: {"available": False, "rmse_display": None, "promoted_date": None},
    )

    response = client.post(RECOMMEND_URL, json={"bid_id": bid.id})

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["blocked"] is True
    assert body["blocked_reason"].startswith("NOT_QUALIFICATION_METHOD")
    assert body["prediction"] is None
    notice = body["prediction_not_applicable"]
    assert notice is not None
    assert notice["code"] == "PREDICTION_NOT_APPLICABLE"
    assert notice["method_family"] == SPCC_FAMILY
    assert notice["message"] == SPCC_REASON
    assert body.get("restricted_lowest_price") is None
    assert body.get("lower_bound_rate") is None


def test_recommend_keeps_spcc_reclassified_to_qualification_prediction(
    client, isolated_db, as_user, monkeypatch
):
    from src.app.models.method_reclass import NoticeMethodReclassification
    from src.app.services.method_reclass_rules import RULE_VERSION

    as_user(10)
    _stub_prediction(monkeypatch)
    bid = _create_bid(isolated_db, notice_no="SPCC-REC-QUAL-001")
    isolated_db.add(
        NoticeMethodReclassification(
            bid_ntce_no=bid.bid_ntce_no,
            bid_ntce_ord=bid.bid_ntce_ord,
            category=bid.category,
            source_method_code="낙030002",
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
    assert body["prediction"] is not None
    assert body["prediction"]["optimal_price"] == 440_000_000
    assert body.get("prediction_not_applicable") is None


def test_recommend_other_methods_unchanged(client, isolated_db, as_user, monkeypatch):
    as_user(10)
    _stub_prediction(monkeypatch)
    limited = _create_bid(
        isolated_db,
        notice_no="SPCC-REC-OTHER-001",
        method_name="제한적최저가(낙찰하한율)",
        method_code="낙030022",
        raw_data_overrides={"sucsfbidLwltRate": "87.745"},
    )
    negotiation = _create_bid(
        isolated_db,
        notice_no="SPCC-REC-OTHER-002",
        method_name="협상에의한계약",
        method_code="낙030005",
    )

    limited_body = client.post(RECOMMEND_URL, json={"bid_id": limited.id}).json()
    assert limited_body["prediction"]["optimal_price"] == 440_000_000
    assert limited_body["restricted_lowest_price"] is not None
    assert limited_body.get("prediction_not_applicable") is None

    negotiation_body = client.post(RECOMMEND_URL, json={"bid_id": negotiation.id}).json()
    assert negotiation_body["blocked"] is True
    assert negotiation_body.get("prediction_not_applicable") is None


def test_chatbot_prediction_tool_reports_type_and_reason_without_model(isolated_db, monkeypatch):
    from src.app.services.tools import bid_prediction_tool

    bid = _create_bid(isolated_db, notice_no="SPCC-TOOL-001")

    def _fail(*args, **kwargs):
        raise AssertionError("규격가격동시입찰 공고는 특징·모델을 계산하면 안 됩니다")

    monkeypatch.setattr(bid_prediction_tool, "_build_prediction_features", _fail)

    result = bid_prediction_tool.execute(db=isolated_db, bid_ntce_no=bid.bid_ntce_no)

    assert result["status"] == "success", result
    assert result["skipped"] is True
    assert result["method_family"] == SPCC_FAMILY
    assert SPCC_FAMILY in result["skip_reason"]
    assert SPCC_REASON in result["skip_reason"]
    assert result["predictions"][0]["skipped"] is True

    from src.app.api.v1.chatbot_format import _build_direct_tool_answer

    answer = _build_direct_tool_answer({"tool_results": {"bid_prediction": result}})
    assert SPCC_FAMILY in answer
    assert SPCC_REASON in answer
    assert "산출 불가" in answer
    assert "440,000,000" not in answer


def test_react_dashboard_handles_422_with_type_and_reason():
    source = Path("frontend/src/App.tsx").read_text(encoding="utf-8")

    assert "res.status === 422" in source
    assert "detail.code === 'PREDICTION_NOT_APPLICABLE'" in source
    assert "detail.method_family" in source
    assert "detail.message" in source
    assert "{predictionNotApplicable.method_family}" in source
    assert "{predictionNotApplicable.message}" in source
    assert "setPredictionResult(null)" in source
    assert "{predictionNotApplicable ? (" in source
    not_applicable_index = source.index("{predictionNotApplicable ? (")
    prediction_index = source.index(") : predictionResult ? (")
    assert not_applicable_index < prediction_index


def test_detail_template_renders_type_and_reason_only():
    source = Path("src/app/templates/bids/detail.html").read_text(encoding="utf-8")

    assert "res-prediction-not-applicable" in source
    assert "res-prediction-not-applicable-family" in source
    assert "res-prediction-not-applicable-message" in source
    assert "prediction_not_applicable" in source
    assert "function renderPredictionNotApplicable" in source
    assert "function predictionNotApplicableReady" in source
    start = source.index("function renderPredictionNotApplicable(data)")
    end = source.index("function restrictedLowestPriceReady", start)
    block = source[start:end]
    assert "#res-standard-result" in block
    assert "#res-restricted-lowest" in block
    assert "#res-member-recommendation" in block
    assert "#bid-quantile-curve" in block
    assert "#res-prediction-not-applicable').removeClass('hidden')" in block
    assert "notice.method_family" in block
    assert "notice.message" in block


def test_report_facts_spec_price_returns_type_and_reason_without_prediction(
    isolated_db, monkeypatch
):
    from src.app.services.report import notice_facts

    bid = _create_bid(isolated_db, notice_no="SPCC-REPORT-001")

    def _fail(*args, **kwargs):
        raise AssertionError("규격가격동시입찰 공고 보고서는 예측 모델을 호출하면 안 됩니다")

    monkeypatch.setattr(notice_facts, "build_serving_features", _fail)
    monkeypatch.setattr(notice_facts, "predict_optimal_price_with_provenance", _fail)
    monkeypatch.setattr(notice_facts, "predict_interval", _fail)

    facts = notice_facts.build_notice_report_facts(isolated_db, bid.id)
    prediction = facts["prediction"]

    assert prediction is not None
    assert prediction["applicable"] is False
    assert prediction["code"] == "PREDICTION_NOT_APPLICABLE"
    assert prediction["method_family"] == SPCC_FAMILY
    assert prediction["message"] == SPCC_REASON
    for key in (
        "ai_price",
        "predicted_rate_percent",
        "interval_low_price",
        "interval_high_price",
        "base_amount",
        "lower_limit_price",
        "minimum_bid_price",
        "diff_amount",
        "model_name",
    ):
        assert key not in prediction
    assert "prediction" not in facts["missing"]


def test_report_web_and_pdf_show_type_and_reason_instead_of_prediction(isolated_db, monkeypatch):
    from fastapi.testclient import TestClient

    from src.app.api import ui
    from src.app.core.security import SESSION_COOKIE_NAME, create_session, make_password
    from src.app.main import app
    from src.app.models.accounts import CustomUser
    from src.app.services.report import notice_facts, notice_report_pdf
    from src.app.services.report.report_text import SummaryResult

    bid = _create_bid(isolated_db, notice_no="SPCC-REPORT-002")

    def _fail(*args, **kwargs):
        raise AssertionError("규격가격동시입찰 공고 보고서는 예측 모델을 호출하면 안 됩니다")

    monkeypatch.setattr(notice_facts, "build_serving_features", _fail)
    monkeypatch.setattr(notice_facts, "predict_optimal_price_with_provenance", _fail)
    monkeypatch.setattr(notice_facts, "predict_interval", _fail)
    monkeypatch.setattr(
        ui,
        "llm_summary",
        lambda _facts, backend=None: SummaryResult(lines=["요약"], source="template"),
        raising=False,
    )
    facts = notice_facts.build_notice_report_facts(isolated_db, bid.id)

    user = CustomUser(
        username="spcc-report-user",
        password=make_password("pw-spcc-1234"),
        email="spcc-report@example.com",
        nickname="규격 예측 차단 검증",
        is_active=True,
        is_staff=False,
        is_superuser=False,
        date_joined=utcnow(),
    )
    isolated_db.add(user)
    isolated_db.commit()
    token = create_session(user.id, user.username)
    web_client = TestClient(app, cookies={SESSION_COOKIE_NAME: token})

    page = web_client.get(f"/bids/{bid.id}/report")
    assert page.status_code == 200, page.text
    body = page.text
    assert SPCC_FAMILY in body
    assert SPCC_REASON in body
    assert "AI 예측가" not in body
    assert "AI 예측 낙찰률" not in body

    api_response = web_client.get(f"/api/v1/reports/notices/{bid.id}/facts")
    assert api_response.status_code == 200, api_response.text
    api_prediction = api_response.json()["prediction"]
    assert api_prediction["code"] == "PREDICTION_NOT_APPLICABLE"
    assert api_prediction["method_family"] == SPCC_FAMILY
    assert api_prediction["message"] == SPCC_REASON
    assert "ai_price" not in api_prediction
    assert "predicted_rate_percent" not in api_prediction

    rows = notice_report_pdf._prediction_rows(
        facts["prediction"], notice_report_pdf._build_styles("Helvetica")
    )
    table = rows[0]
    flattened = " ".join(
        str(cell.text if hasattr(cell, "text") else cell)
        for row in table._cellvalues
        for cell in row
    )
    assert SPCC_FAMILY in flattened
    assert SPCC_REASON in flattened
    assert "AI 예측가" not in flattened

    pdf_bytes = notice_report_pdf.render_notice_report_pdf(
        facts,
        summary_lines=["요약"],
        font_path=None,
    )
    assert pdf_bytes.startswith(b"%PDF-")
    assert b"%%EOF" in pdf_bytes[-2048:]
