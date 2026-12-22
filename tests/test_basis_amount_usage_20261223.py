"""공개 기초금액 사용과 낙찰하한 안내 강조 기준 시험.

정본: .orca/capsules/task_basis_amount_usage_20261223/capsule.yaml
- 공개 기초금액 -> 예산금액 -> 추정가격 순으로 기준 금액을 정하고 모든 경로가 같은 금액을 쓴다.
- 공개 전이면 예산금액 기준과 예측 비율을 함께 알린다.
- 공개 기초금액이 비교 금액의 50% 미만이면 1단위 단가 기준임을 알린다.
- 낙찰하한 강조 안내는 예측가가 실제로 올라간 경우에만 낸다.
"""

from __future__ import annotations

from decimal import ROUND_CEILING, Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import event

from src.app.core.timeutil import utcnow
from src.app.models.basis_amounts import BidBasisAmount
from src.app.models.bids import BidAnnouncement

PREDICT_URL = "/api/v1/predictions/predict-price"

_BASE_DISTRIBUTION = {
    "scope": "institution",
    "institution_name": "테스트 수요기관",
    "category": "Servc",
    "window_days": 1095,
    "sample_count": 120,
    "min_rate": 99.0,
    "p10_rate": 99.8,
    "p50_rate": 100.2,
    "p90_rate": 100.8,
    "max_rate": 101.4,
    "rebuilt_at": "2026-12-23T00:00:00",
}


def _create_bid(
    db,
    *,
    notice_no: str,
    budget: int | str | None = 100_000_000,
    presmpt: int | None = 90_000_000,
    base_amount: int | None = None,
    bid_name: str = "기준 금액 시험 공고",
    method: str = "복수예가",
) -> BidAnnouncement:
    now = utcnow()
    raw_data: dict[str, object] = {"prearngPrceDcsnMthdNm": method}
    if budget is not None:
        raw_data["bdgtAmt"] = budget
    bid = BidAnnouncement(
        bid_ntce_no=notice_no,
        bid_ntce_ord="000",
        bid_ntce_nm=bid_name,
        dminstt_nm="테스트 수요기관",
        ntce_instt_nm="테스트 공고기관",
        category="Servc",
        presmpt_prce=presmpt,
        base_amount=base_amount if base_amount is not None else (int(budget) if budget else None),
        bid_ntce_dt=now,
        bid_clse_dt=now,
        openg_dt=now,
        collected_at=now,
        raw_data=raw_data,
    )
    db.add(bid)
    db.commit()
    db.refresh(bid)
    return bid


def _add_basis(db, *, notice_no: str, amount: int, category: str = "Servc") -> BidBasisAmount:
    row = BidBasisAmount(
        bid_ntce_no=notice_no,
        bid_ntce_ord="000",
        category=category,
        bssamt=amount,
        collected_at=utcnow(),
    )
    db.add(row)
    db.commit()
    return row


def _stub_prediction_model(
    monkeypatch, *, predicted_rate: float = 0.9, interval: tuple[float, float] = (88.0, 92.0)
) -> None:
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


def _stub_report_model(monkeypatch, *, predicted_rate: float = 0.9) -> None:
    from src.app.services.report import notice_facts

    monkeypatch.setattr(
        notice_facts,
        "build_serving_features",
        lambda *a, **k: {"lwlt_rate_missing": 0.0},
    )
    monkeypatch.setattr(
        notice_facts,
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
        notice_facts,
        "predict_interval",
        lambda model, features: (88.0, 92.0, 0.8),
    )
    monkeypatch.setattr(
        notice_facts,
        "ModelRegistry",
        SimpleNamespace(get_model=lambda model_id: None),
    )


def test_public_basis_amount_drives_prediction_report_and_chatbot_same_amount(
    client, isolated_db, monkeypatch
):
    _stub_prediction_model(monkeypatch, predicted_rate=0.9)
    _stub_report_model(monkeypatch, predicted_rate=0.9)
    bid = _create_bid(isolated_db, notice_no="BASIS-SAME-001")
    _add_basis(isolated_db, notice_no=bid.bid_ntce_no, amount=150_000_000)

    response = client.post(PREDICT_URL, json={"bid_id": bid.id, "user_price": "0"})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body.get("optimal_price") == 135_000_000
    assert body.get("base_amount") == 150_000_000
    assert body.get("base_amount_source") == "public_basis"
    assert body.get("base_amount_is_public_basis") is True
    assert body.get("base_amount_notice") is None
    assert body.get("is_unit_price_basis") is False

    from src.app.services.report.notice_facts import build_notice_report_facts

    facts = build_notice_report_facts(isolated_db, bid.id)
    prediction = facts.get("prediction") or {}
    assert prediction.get("ai_price") == 135_000_000
    assert prediction.get("base_amount") == 150_000_000
    assert prediction.get("base_amount_source") == "public_basis"
    assert prediction.get("base_amount_is_public_basis") is True
    assert prediction.get("base_amount_notice") is None
    assert "공개 기초금액" in str(prediction.get("formula_text") or "")
    assert "150,000,000" in str(prediction.get("formula_text") or "")

    from src.app.services.tools import bid_prediction_tool as tool
    from src.ml.model_registry import PredictionOutcome

    class _Dummy:
        def get_display_name(self) -> str:
            return "스텁 모델"

    monkeypatch.setattr(tool, "classify_price_decision_method", lambda raw: "복수예가")
    monkeypatch.setattr(tool.ModelRegistry, "get_model", lambda model_id: _Dummy())
    monkeypatch.setattr(
        tool,
        "predict_optimal_price_with_provenance",
        lambda model, features: PredictionOutcome(
            predicted_rate=0.9,
            requested_model=model,
            actual_model="stub-model",
            fallback_used=False,
            fallback_reason=None,
        ),
    )
    isolated_db.expire_all()
    chat_bid = isolated_db.get(BidAnnouncement, bid.id)
    chat_result = tool._predict_bid(chat_bid, "stub-model", db=isolated_db)
    assert chat_result.get("optimal_price") == 135_000_000
    assert chat_result.get("reference_amount") == 150_000_000
    assert chat_result.get("base_amount") == 150_000_000
    assert chat_result.get("base_amount_source") == "public_basis"
    assert chat_result.get("base_amount_notice") is None


def test_chatbot_features_keep_estimated_price_and_multiplier_uses_public_basis(
    isolated_db, monkeypatch
):
    from src.app.services.tools import bid_prediction_tool as tool
    from src.ml.model_registry import PredictionOutcome

    bid = _create_bid(
        isolated_db, notice_no="BASIS-FEATURE-001", budget=100_000_000, presmpt=90_000_000
    )
    _add_basis(isolated_db, notice_no=bid.bid_ntce_no, amount=150_000_000)
    resolve = getattr(
        __import__("src.app.services.basis_amounts", fromlist=["resolve_base_amount"]),
        "resolve_base_amount",
        None,
    )
    assert resolve is not None
    resolve(isolated_db, bid)
    features = tool._build_prediction_features(bid, isolated_db)
    assert float(features["presmpt_prce"]) == pytest.approx(90_000_000.0)
    assert float(features["real_budget"]) == pytest.approx(90_000_000.0)

    class _Dummy:
        def get_display_name(self) -> str:
            return "스텁 모델"

    monkeypatch.setattr(tool, "classify_price_decision_method", lambda raw: "복수예가")
    monkeypatch.setattr(tool.ModelRegistry, "get_model", lambda model_id: _Dummy())
    monkeypatch.setattr(
        tool,
        "predict_optimal_price_with_provenance",
        lambda model, features: PredictionOutcome(
            predicted_rate=0.9,
            requested_model=model,
            actual_model="stub-model",
            fallback_used=False,
            fallback_reason=None,
        ),
    )
    result = tool._predict_bid(bid, "stub-model", db=isolated_db)
    assert result.get("reference_amount") == 150_000_000
    assert result.get("optimal_price") == 135_000_000


def test_budget_fallback_notice_carries_rate_and_all_paths_agree(client, isolated_db, monkeypatch):
    _stub_prediction_model(monkeypatch, predicted_rate=0.9)
    _stub_report_model(monkeypatch, predicted_rate=0.9)
    bid = _create_bid(
        isolated_db, notice_no="BASIS-BUDGET-001", budget=100_000_000, presmpt=90_000_000
    )

    response = client.post(PREDICT_URL, json={"bid_id": bid.id, "user_price": "0"})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body.get("optimal_price") == 90_000_000
    assert body.get("base_amount") == 100_000_000
    assert body.get("base_amount_source") == "budget"
    assert body.get("base_amount_is_public_basis") is False
    notice = body.get("base_amount_notice")
    assert notice is not None
    assert "예산금액" in notice
    assert "90%" in notice
    assert "기초금액이 아직 공개되지 않아" in notice
    assert notice in body.get("message", "")

    from src.app.services.report.notice_facts import build_notice_report_facts
    from src.app.services.report.report_text import _prediction_texts

    facts = build_notice_report_facts(isolated_db, bid.id)
    prediction = facts.get("prediction") or {}
    assert prediction.get("ai_price") == 90_000_000
    assert prediction.get("base_amount_source") == "budget"
    assert prediction.get("base_amount_notice") == notice
    assert "예산금액" in str(prediction.get("formula_text") or "")
    texts = _prediction_texts(facts)
    assert any("예산금액" in line and "90%" in line for line in texts)

    from src.app.api.v1.chatbot_format import _build_direct_tool_answer
    from src.app.services.tools import bid_prediction_tool as tool
    from src.ml.model_registry import PredictionOutcome

    class _Dummy:
        def get_display_name(self) -> str:
            return "스텁 모델"

    monkeypatch.setattr(tool, "classify_price_decision_method", lambda raw: "복수예가")
    monkeypatch.setattr(tool.ModelRegistry, "get_model", lambda model_id: _Dummy())
    monkeypatch.setattr(
        tool,
        "predict_optimal_price_with_provenance",
        lambda model, features: PredictionOutcome(
            predicted_rate=0.9,
            requested_model=model,
            actual_model="stub-model",
            fallback_used=False,
            fallback_reason=None,
        ),
    )
    isolated_db.expire_all()
    chat_bid = isolated_db.get(BidAnnouncement, bid.id)
    chat_result = tool._predict_bid(chat_bid, "stub-model", db=isolated_db)
    assert chat_result.get("optimal_price") == 90_000_000
    assert chat_result.get("base_amount_notice") == notice
    answer = _build_direct_tool_answer(
        {
            "tool_results": {
                "bid_prediction": {
                    **chat_result,
                    "status": "success",
                }
            }
        }
    )
    assert "| 예산금액 | 100,000,000원 |" in answer
    assert notice in answer


def test_unit_price_public_basis_below_half_is_flagged_with_comparison(
    client, isolated_db, monkeypatch
):
    _stub_prediction_model(monkeypatch, predicted_rate=0.9)
    bid = _create_bid(
        isolated_db,
        notice_no="R26BK01911625",
        budget=119_920_000,
        presmpt=119_920_000,
        bid_name="단가 시험 공고",
    )
    _add_basis(isolated_db, notice_no=bid.bid_ntce_no, amount=788)

    response = client.post(PREDICT_URL, json={"bid_id": bid.id, "user_price": "0"})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body.get("base_amount") == 788
    assert body.get("base_amount_source") == "public_basis"
    assert body.get("optimal_price") == 709
    assert body.get("is_unit_price_basis") is True
    assert body.get("comparison_amount") == 119_920_000
    assert body.get("comparison_source") == "budget"
    unit_notice = body.get("unit_price_notice")
    assert unit_notice is not None
    assert "1단위 단가 기준이며 총사업비가 아닙니다" in unit_notice
    assert "119,920,000" in unit_notice

    _stub_report_model(monkeypatch, predicted_rate=0.9)
    from src.app.services.report.notice_facts import build_notice_report_facts

    facts = build_notice_report_facts(isolated_db, bid.id)
    prediction = facts.get("prediction") or {}
    assert prediction.get("is_unit_price_basis") is True
    assert prediction.get("unit_price_notice") == unit_notice
    assert prediction.get("comparison_amount") == 119_920_000
    rows = (facts.get("notice") or {}).get("rows") or []
    row_map = {
        row.get("label"): " ".join(row.get("value_lines") or [])
        for row in rows
        if isinstance(row, dict)
    }
    assert "기초금액 단가 기준" in row_map
    assert "1단위 단가 기준이며 총사업비가 아닙니다" in row_map["기초금액 단가 기준"]
    assert "119,920,000" in row_map["기초금액 단가 기준"]

    from src.app.api.v1.chatbot_format import _build_direct_tool_answer
    from src.app.services.tools import bid_prediction_tool as tool
    from src.ml.model_registry import PredictionOutcome

    class _Dummy:
        def get_display_name(self) -> str:
            return "스텁 모델"

    monkeypatch.setattr(tool, "classify_price_decision_method", lambda raw: "복수예가")
    monkeypatch.setattr(tool.ModelRegistry, "get_model", lambda model_id: _Dummy())
    monkeypatch.setattr(
        tool,
        "predict_optimal_price_with_provenance",
        lambda model, features: PredictionOutcome(
            predicted_rate=0.9,
            requested_model=model,
            actual_model="stub-model",
            fallback_used=False,
            fallback_reason=None,
        ),
    )
    isolated_db.expire_all()
    chat_bid = isolated_db.get(BidAnnouncement, bid.id)
    chat_result = tool._predict_bid(chat_bid, "stub-model", db=isolated_db)
    assert chat_result.get("is_unit_price_basis") is True
    assert chat_result.get("unit_price_notice") == unit_notice
    answer = _build_direct_tool_answer(
        {
            "tool_results": {
                "bid_prediction": {
                    **chat_result,
                    "status": "success",
                }
            }
        }
    )
    assert "1단위 단가 기준이며 총사업비가 아닙니다" in answer
    assert "119,920,000원" in answer


def test_unit_price_flag_respects_half_boundary_and_requires_comparison(
    client, isolated_db, monkeypatch
):
    _stub_prediction_model(monkeypatch, predicted_rate=0.9)
    boundary = _create_bid(isolated_db, notice_no="BASIS-BOUNDARY-001", budget=100_000_000)
    _add_basis(isolated_db, notice_no=boundary.bid_ntce_no, amount=50_000_000)
    response = client.post(PREDICT_URL, json={"bid_id": boundary.id, "user_price": "0"})
    assert response.status_code == 200, response.text
    assert response.json().get("is_unit_price_basis") is False
    assert response.json().get("unit_price_notice") is None

    no_comparison = _create_bid(
        isolated_db,
        notice_no="BASIS-NOCOMPARE-001",
        budget=None,
        presmpt=None,
        base_amount=None,
    )
    _add_basis(isolated_db, notice_no=no_comparison.bid_ntce_no, amount=788)
    response = client.post(PREDICT_URL, json={"bid_id": no_comparison.id, "user_price": "0"})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body.get("base_amount") == 788
    assert body.get("is_unit_price_basis") is False
    assert body.get("comparison_amount") is None
    assert body.get("unit_price_notice") is None


def test_estimated_price_comparison_marks_unit_price_when_budget_absent(
    client, isolated_db, monkeypatch
):
    _stub_prediction_model(monkeypatch, predicted_rate=0.9)
    bid = _create_bid(
        isolated_db,
        notice_no="BASIS-ESTIMATE-001",
        budget=None,
        presmpt=400_000_000,
        base_amount=None,
    )
    _add_basis(isolated_db, notice_no=bid.bid_ntce_no, amount=788)
    response = client.post(PREDICT_URL, json={"bid_id": bid.id, "user_price": "0"})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body.get("is_unit_price_basis") is True
    assert body.get("comparison_amount") == 400_000_000
    assert body.get("comparison_source") == "estimated_price"
    assert "추정가격 400,000,000원" in str(body.get("unit_price_notice") or "")


def test_zero_budget_is_not_replaced_by_estimated_price(client, isolated_db):
    bid = _create_bid(
        isolated_db,
        notice_no="BASIS-ZERO-001",
        budget="0",
        presmpt=90_000_000,
        base_amount=0,
    )
    from src.app.services import basis_amounts

    assert hasattr(basis_amounts, "resolve_base_amount")
    resolution = basis_amounts.resolve_base_amount(isolated_db, bid)
    assert resolution.amount == 0
    assert resolution.source == "budget"
    response = client.post(PREDICT_URL, json={"bid_id": bid.id, "user_price": "0"})
    assert response.status_code == 422


def test_floor_miss_risk_uses_three_decimals_public_premise_and_unit_notice():
    from src.app.services.floor_miss_risk import build_floor_miss_risk, compute_floor_miss_risk

    reference = 123_456_789
    floor_price = int(
        (Decimal(str(reference)) * Decimal("87.745") / Decimal("100")).to_integral_value(
            rounding=ROUND_CEILING
        )
    )
    result = compute_floor_miss_risk(
        base_amount=reference,
        predicted_price=floor_price,
        lwlt_rate=87.745,
        distribution=_BASE_DISTRIBUTION,
        method_code="낙030022",
        base_amount_source="public_basis",
        comparison_amount=300_000_000,
        comparison_source="budget",
    )
    assert result is not None
    assert result["predicted_rate_percent"] == pytest.approx(87.745)
    assert result["predicted_rate_percent"] >= 87.745
    reduced_ratio = (
        Decimal(str(result["risk_reduced_amount"])) * Decimal("100") / Decimal(str(reference))
    )
    expected_reduced_rate = float(reduced_ratio.quantize(Decimal("0.01"), rounding=ROUND_CEILING))
    assert result["risk_reduced_rate_percent"] == pytest.approx(expected_reduced_rate)
    assert result["reference_amount_is_public_basis"] is True
    assert result["reference_amount_source"] == "public_basis"
    assert result["is_unit_price_basis"] is True
    assert "1단위 단가 기준이며 총사업비가 아닙니다" in str(result["unit_price_notice"])
    assert "300,000,000" in str(result["unit_price_notice"])

    from src.app.services import floor_miss_risk

    monkeypatch = pytest.MonkeyPatch()
    try:
        monkeypatch.setattr(
            floor_miss_risk,
            "lookup_floor_miss_distribution",
            lambda **kwargs: _BASE_DISTRIBUTION,
        )
        built = build_floor_miss_risk(
            session=object(),
            institution_name="테스트 수요기관",
            category="Servc",
            base_amount=reference,
            predicted_price=floor_price,
            raw_data={
                "prearngPrceDcsnMthdNm": "복수예가",
                "sucsfbidMthdCd": "낙030022",
                "sucsfbidLwltRate": "87.745",
            },
            bid_name="단가 공고 키워드",
            base_amount_source="public_basis",
            comparison_amount=300_000_000,
            comparison_source="budget",
        )
    finally:
        monkeypatch.undo()
    assert built is not None
    assert built["amounts_hidden"] is False
    assert "1단위 단가 기준이며 총사업비가 아닙니다" in str(built["unit_price_notice"])


def test_lowest_bid_floor_emphasis_only_when_price_raised():
    from src.ml.prediction_api import apply_lowest_bid_floor

    interval_only = apply_lowest_bid_floor(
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
    assert interval_only.floor_applied is True
    assert interval_only.notice is None
    assert interval_only.price_raised is False
    assert interval_only.interval_notice is not None
    assert "구간" not in interval_only.interval_notice or "아래쪽" in interval_only.interval_notice
    assert "87.745" in interval_only.interval_notice

    rounding_only = apply_lowest_bid_floor(
        method_code="낙030022",
        lwlt_rate="87.745",
        reference_amount=123_456_789,
        predicted_rate_percent=87.745,
        optimal_price=int(Decimal("123456789") * Decimal("0.87745")),
    )
    assert rounding_only.floor_applied is True
    assert rounding_only.notice is None
    assert rounding_only.price_raised is False
    assert rounding_only.interval_notice is None

    raised = apply_lowest_bid_floor(
        method_code="낙030022",
        lwlt_rate="87.745",
        reference_amount=100_000_000,
        predicted_rate_percent=85.0,
        optimal_price=85_000_000,
    )
    assert raised.floor_applied is True
    assert raised.price_raised is True
    assert raised.notice is not None
    assert "모델 계산값" in raised.notice


def test_list_attaches_basis_amounts_in_one_bulk_query(isolated_db):
    from src.app.services import basis_amounts, bid_queries

    assert hasattr(basis_amounts, "attach_base_amount_resolutions")
    for index in range(3):
        notice_no = f"BASIS-LIST-{index:03d}"
        _create_bid(isolated_db, notice_no=notice_no, budget=100_000_000)
        _add_basis(isolated_db, notice_no=notice_no, amount=150_000_000 + index)

    statements: list[str] = []

    def _capture(conn, cursor, statement, parameters, context, executemany):
        if "FROM bid_basis_amounts" in statement:
            statements.append(statement)

    engine = isolated_db.get_bind()
    event.listen(engine, "before_cursor_execute", _capture)
    try:
        page = bid_queries.list_announcements(isolated_db, q="BASIS-LIST", page=1)
    finally:
        event.remove(engine, "before_cursor_execute", _capture)

    assert len(statements) <= 1
    by_no = {bid.bid_ntce_no: bid for bid in page.object_list}
    assert len(by_no) == 3
    for index, (_notice_no, bid) in enumerate(sorted(by_no.items())):
        assert bid.base_amount_is_public is True
        assert bid.prediction_reference_amount == 150_000_000 + index
        assert bid.base_amount_field_label == "기초금액"


def test_templates_show_source_unit_notice_and_interval_small_text():
    detail_html = Path("src/app/templates/bids/detail.html").read_text(encoding="utf-8")
    list_html = Path("src/app/templates/bids/list.html").read_text(encoding="utf-8")
    report_html = Path("src/app/templates/bids/notice_report.html").read_text(encoding="utf-8")
    app_tsx = Path("frontend/src/App.tsx").read_text(encoding="utf-8")

    assert 'id="res-base-label"' in detail_html
    assert 'id="res-restricted-floor-interval-notice"' in detail_html
    assert 'id="res-restricted-base-notice"' in detail_html
    assert "renderBaseAmountDetails" in detail_html
    assert "base_amount_notice" in detail_html
    assert "unit_price_notice" in detail_html
    assert "기준 금액" in list_html
    assert "base_amount_field_label" in list_html
    assert "unit_price_notice" in list_html
    assert "floor_interval_notice" in report_html
    assert "unit_price_notice" in report_html
    assert "base_amount_notice" in report_html
    assert "floor_interval_notice" in app_tsx
    assert "unit_price_notice" in app_tsx
    assert "base_amount_notice" in app_tsx


def test_band_price_uses_budget_when_public_basis_is_unit_price():
    from decimal import Decimal

    from src.app.api.v1.predictions import _band_estimated_price
    from src.app.models.bids import BidAnnouncement
    from src.app.services.basis_amounts import BaseAmountResolution

    bid = BidAnnouncement(bid_ntce_no="R26BK00000001", bid_ntce_ord="000", category="Servc")
    bid._base_amount_resolution_cache = BaseAmountResolution(
        788,
        "public_basis",
        comparison_amount=119_920_000,
        comparison_source="budget",
        is_unit_price=True,
    )
    assert _band_estimated_price(bid) == Decimal("119920000")

    bid._base_amount_resolution_cache = BaseAmountResolution(
        110_000_000,
        "public_basis",
        comparison_amount=119_920_000,
        comparison_source="budget",
    )
    assert _band_estimated_price(bid) == Decimal("110000000")


def test_floor_miss_risk_is_hidden_when_only_estimated_price_exists(monkeypatch):
    from src.app.services import floor_miss_risk

    monkeypatch.setattr(
        floor_miss_risk,
        "compute_floor_miss_risk",
        lambda **_kwargs: {"risk_percent": 50.0},
    )
    for name in dir(floor_miss_risk):
        if "distribution" in name and callable(getattr(floor_miss_risk, name)):
            monkeypatch.setattr(floor_miss_risk, name, lambda *_a, **_k: {"sample_count": 60})
    common = {
        "session": None,
        "institution_name": "테스트 수요기관",
        "category": "Servc",
        "base_amount": 400_000_000,
        "predicted_price": 360_000_000,
        "raw_data": {
            "sucsfbidMthdCd": "낙030001",
            "sucsfbidLwltRate": "87.745",
            "prearngPrceDcsnMthdNm": "복수예가",
        },
    }
    shown = floor_miss_risk.build_floor_miss_risk(**common, base_amount_source="budget")
    hidden = floor_miss_risk.build_floor_miss_risk(**common, base_amount_source="estimated_price")
    assert shown is not None
    assert hidden is None


def test_winning_rate_uses_public_basis_in_single_and_batch_paths():
    from decimal import Decimal

    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session

    from src.app.core.db import Base
    from src.app.models.basis_amounts import BidBasisAmount
    from src.app.models.bids import BidAnnouncement, BidResult, preload_matching_announcements

    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(
            BidAnnouncement(
                bid_ntce_no="R26BK00000009",
                bid_ntce_ord="000",
                bid_ntce_nm="낙찰률 경로 공고",
                category="Servc",
                base_amount=200_000_000,
            )
        )
        session.add(
            BidBasisAmount(
                bid_ntce_no="R26BK00000009",
                bid_ntce_ord="000",
                category="Servc",
                bssamt=100_000_000,
            )
        )
        result = BidResult(
            bid_ntce_no="R26BK00000009",
            bid_ntce_ord="000",
            category="Servc",
            sucsf_bid_amt=88_000_000,
        )
        session.add(result)
        session.commit()
        single = result.display_winning_rate(session)
        session.expunge_all()
        batch_row = session.query(BidResult).one()
        preload_matching_announcements(session, [batch_row])
        batch = batch_row.display_winning_rate(session)
    assert single == batch == Decimal("88.0000")
