"""4개 업종·하한율 보유 용역 공고 하한율 초과분 모델 시험.

새 심볼은 시험 함수 안에서 import 하고, 기준 코드에서는 단언 실패로 떨어지게
가드를 둔다. 실제 모델 파일이나 외부 DB 없이 동작한다.
"""

from __future__ import annotations

import math
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from src.app.api.v1.predictions import build_serving_features
from src.app.core import config as app_config
from src.app.core.timeutil import utcnow
from src.app.models.bid_restrictions import BidAnnouncementLicenseLimit
from src.app.models.bids import BidAnnouncement
from src.app.services.report import notice_facts
from src.app.services.tools.bid_prediction_tool import _build_prediction_features
from src.ml.model_registry import ModelRegistry, predict_optimal_price_with_provenance

SERVING_MODEL = "servc_institution_v1"
CANDIDATE_MODEL = "servc_core4_floor_v1"
FALLBACK_MODEL = "v13_hybrid"
APPLICABLE_KEY = "_servc_core4_floor_applicable"


def _set_floor_flag(monkeypatch, value: bool) -> None:
    """기준 코드에는 없는 설정 필드라 단언으로 먼저 막는다."""
    assert hasattr(app_config, "ML_CORE4_FLOOR_MODEL_ENABLED")
    monkeypatch.setattr(app_config, "ML_CORE4_FLOOR_MODEL_ENABLED", value)


def _create_bid(
    db,
    *,
    notice_no: str,
    method_code: str | None = "낙030029",
    lwlt_rate: str | None = "88",
    category: str = "Servc",
) -> BidAnnouncement:
    now = utcnow()
    raw_data = {
        "prearngPrceDcsnMthdNm": "복수예가",
        "sucsfbidMthdNm": "소액수의견적-소액수의견적",
        "srvceDivNm": "일반용역",
        "totPrdprcNum": "12",
        "drwtPrdprcNum": "3",
    }
    if method_code is not None:
        raw_data["sucsfbidMthdCd"] = method_code
    if lwlt_rate is not None:
        raw_data["sucsfbidLwltRate"] = lwlt_rate
    bid = BidAnnouncement(
        bid_ntce_nm="하한율 초과분 모델 시험 공고",
        bid_ntce_no=notice_no,
        bid_ntce_ord="000",
        ntce_instt_nm="테스트 공고기관",
        dminstt_nm="테스트 수요기관",
        base_amount=110_000_000,
        presmpt_prce=100_000_000,
        bid_ntce_dt=now,
        bid_clse_dt=now,
        openg_dt=now,
        collected_at=now,
        category=category,
        raw_data=raw_data,
    )
    db.add(bid)
    db.commit()
    db.refresh(bid)
    return bid


def _add_license(db, bid: BidAnnouncement, license_code: str) -> None:
    db.add(
        BidAnnouncementLicenseLimit(
            bid_ntce_no=bid.bid_ntce_no,
            bid_ntce_ord=bid.bid_ntce_ord,
            lmt_grp_no="1",
            lmt_sno="1",
            lcns_lmt_nm=f"/{license_code}/시험면허",
            collected_at=utcnow(),
        )
    )
    db.commit()


def test_flag_defaults_off():
    assert getattr(app_config, "ML_CORE4_FLOOR_MODEL_ENABLED", None) is False


def test_target_scope_requires_core4_industry_floor_and_method(isolated_db):
    try:
        from src.ml.floor_excess_model import core4_floor_applicable
    except ImportError:
        core4_floor_applicable = None
    assert core4_floor_applicable is not None

    target = _create_bid(isolated_db, notice_no="CORE4-OK")
    _add_license(isolated_db, target, "1172")
    assert (
        core4_floor_applicable(
            category=target.category,
            raw_data=target.raw_data,
            db=isolated_db,
            bid_ntce_no=target.bid_ntce_no,
            bid_ntce_ord=target.bid_ntce_ord,
        )
        is True
    )

    outside = _create_bid(isolated_db, notice_no="CORE4-OUT")
    _add_license(isolated_db, outside, "9999")
    assert (
        core4_floor_applicable(
            category=outside.category,
            raw_data=outside.raw_data,
            db=isolated_db,
            bid_ntce_no=outside.bid_ntce_no,
            bid_ntce_ord=outside.bid_ntce_ord,
        )
        is False
    )

    no_floor = _create_bid(isolated_db, notice_no="CORE4-NOFLOOR", lwlt_rate=None)
    _add_license(isolated_db, no_floor, "1172")
    assert (
        core4_floor_applicable(
            category=no_floor.category,
            raw_data=no_floor.raw_data,
            db=isolated_db,
            bid_ntce_no=no_floor.bid_ntce_no,
            bid_ntce_ord=no_floor.bid_ntce_ord,
        )
        is False
    )

    other_method = _create_bid(isolated_db, notice_no="CORE4-METHOD", method_code="낙030099")
    _add_license(isolated_db, other_method, "1172")
    assert (
        core4_floor_applicable(
            category=other_method.category,
            raw_data=other_method.raw_data,
            db=isolated_db,
            bid_ntce_no=other_method.bid_ntce_no,
            bid_ntce_ord=other_method.bid_ntce_ord,
        )
        is False
    )


def test_model_selection_only_swaps_default_for_target():
    try:
        from src.ml.floor_excess_model import resolve_model_for_features
    except ImportError:
        resolve_model_for_features = None
    assert resolve_model_for_features is not None

    target_features = {APPLICABLE_KEY: True}
    assert (
        resolve_model_for_features(SERVING_MODEL, SERVING_MODEL, target_features, enabled=True)
        == CANDIDATE_MODEL
    )
    assert (
        resolve_model_for_features(SERVING_MODEL, SERVING_MODEL, target_features, enabled=False)
        == SERVING_MODEL
    )
    assert resolve_model_for_features("v25", SERVING_MODEL, target_features, enabled=True) == "v25"
    assert (
        resolve_model_for_features(
            SERVING_MODEL, SERVING_MODEL, {APPLICABLE_KEY: False}, enabled=True
        )
        == SERVING_MODEL
    )


def test_floor_excess_math_and_missing_floor_failure():
    try:
        from src.ml.floor_excess_model import (
            floor_rate_from_features,
            log_excess_target,
            restore_floor_excess_prediction,
        )
    except ImportError:
        floor_rate_from_features = log_excess_target = restore_floor_excess_prediction = None
    assert floor_rate_from_features is not None
    assert log_excess_target is not None
    assert restore_floor_excess_prediction is not None

    assert log_excess_target(88.0, 88.0) == pytest.approx(math.log(0.001))
    assert restore_floor_excess_prediction(88.0, -2.0) == pytest.approx(88.0 + math.exp(-2.0))
    assert restore_floor_excess_prediction(88.0, -10.0) > 88.0
    assert floor_rate_from_features({"lwlt_rate": 88.0, "lwlt_rate_missing": 0.0}) == 88.0
    with pytest.raises(ValueError):
        floor_rate_from_features({"lwlt_rate": 0.0, "lwlt_rate_missing": 1.0})
    with pytest.raises(ValueError):
        floor_rate_from_features({"lwlt_rate_missing": 0.0})


def _floor_excess_stub_wrapper(interval_meta, quantiles):
    try:
        from src.ml.floor_excess_model import FloorExcessModelWrapper
    except ImportError:
        FloorExcessModelWrapper = None
    assert FloorExcessModelWrapper is not None

    class _StubModel:
        feature_name_ = ("lwlt_rate",)

        def __init__(self, value: float):
            self.value = value

        def predict(self, frame):
            return np.array([self.value], dtype=float)

    wrapper = object.__new__(FloorExcessModelWrapper)
    wrapper.model_dir = "stub"
    wrapper.metadata = {
        "target_transform": {"type": "floor_excess_log"},
        "interval": interval_meta,
        "category_levels": {},
    }
    wrapper.model = _StubModel(-2.0)
    wrapper._quantile_models = {q: _StubModel(v) for q, v in quantiles.items()}
    frame = pd.DataFrame([{"lwlt_rate": 88.0, "lwlt_rate_missing": 0.0}])
    frame.attrs["feature_defaults"] = {"lwlt_rate": 88.0, "lwlt_rate_missing": 0.0}
    return wrapper, frame


def test_floor_excess_wrapper_restores_point_and_interval():
    try:
        from src.ml.conformal import FLOOR_EXCESS_INTERVAL_METHOD
        from src.ml.floor_excess_model import FloorExcessModelWrapper
    except ImportError:
        FLOOR_EXCESS_INTERVAL_METHOD = None
        FloorExcessModelWrapper = None
    assert FLOOR_EXCESS_INTERVAL_METHOD is not None
    assert FloorExcessModelWrapper is not None

    wrapper, frame = _floor_excess_stub_wrapper(
        {
            "method": FLOOR_EXCESS_INTERVAL_METHOD,
            "conformal_delta": 0.3,
            "target_coverage": 0.9,
            "quantiles": [0.9],
        },
        {0.9: -1.0},
    )
    point = wrapper.predict(frame)
    bounds = wrapper.predict_interval(frame)
    assert point == pytest.approx(88.0 + math.exp(-2.0))
    assert bounds is not None
    low, high = bounds
    assert low == 88.0
    assert high == pytest.approx(88.0 + math.exp(-0.7))
    assert point >= low
    assert point <= high


def test_floor_excess_interval_includes_floor_equal_winning_and_negative_delta():
    try:
        from src.ml.conformal import FLOOR_EXCESS_INTERVAL_METHOD
    except ImportError:
        FLOOR_EXCESS_INTERVAL_METHOD = None
    assert FLOOR_EXCESS_INTERVAL_METHOD is not None

    wrapper, frame = _floor_excess_stub_wrapper(
        {
            "method": FLOOR_EXCESS_INTERVAL_METHOD,
            "conformal_delta": -0.4,
            "target_coverage": 0.9,
            "quantiles": [0.9],
        },
        {0.9: -1.0},
    )
    bounds = wrapper.predict_interval(frame)
    assert bounds is not None
    low, high = bounds
    # 하한율과 정확히 같은 낙찰률(하한율 이상 조건의 경계)을 구간이 포함합니다.
    assert low == 88.0
    assert high == pytest.approx(88.0 + math.exp(-1.4))
    assert low <= 88.0 <= high
    assert high > low


def test_floor_excess_interval_rejects_missing_or_unknown_method():
    try:
        from src.ml.conformal import FLOOR_EXCESS_INTERVAL_METHOD, restore_floor_excess_interval
    except ImportError:
        FLOOR_EXCESS_INTERVAL_METHOD = None
        restore_floor_excess_interval = None
    assert FLOOR_EXCESS_INTERVAL_METHOD is not None
    assert restore_floor_excess_interval is not None

    for interval_meta in (
        {},
        {"conformal_delta": 0.3},
        {"method": "bidirectional_quantile", "conformal_delta": 0.3},
        {"method": FLOOR_EXCESS_INTERVAL_METHOD},
    ):
        wrapper, frame = _floor_excess_stub_wrapper(interval_meta, {0.9: -1.0})
        assert wrapper.predict_interval(frame) is None
        assert restore_floor_excess_interval(88.0, -1.0, {"interval": interval_meta}) is None


def test_conformal_one_sided_log_excess_delta_uses_finite_sample_quantile():
    try:
        from src.ml.conformal import one_sided_log_excess_delta
    except ImportError:
        one_sided_log_excess_delta = None
    assert one_sided_log_excess_delta is not None

    y = np.array([-3.0, -2.0, -1.5, -1.4, -1.1])
    q90 = np.array([-1.0, -1.0, -1.0, -1.0, -1.0])
    # 점수 [-2,-1,-0.5,-0.4,-0.1], n=5, 표본 유한 보정 90% 는 최댓값이고 음수다.
    assert one_sided_log_excess_delta(y, q90) == pytest.approx(-0.1)
    assert one_sided_log_excess_delta(y, q90) <= 0.0


def test_conformal_log_excess_training_returns_log_space_calibration():
    try:
        from src.ml.conformal import (
            FLOOR_EXCESS_INTERVAL_METHOD,
            train_log_excess_quantile_models,
        )
    except ImportError:
        FLOOR_EXCESS_INTERVAL_METHOD = None
        train_log_excess_quantile_models = None
    assert FLOOR_EXCESS_INTERVAL_METHOD is not None
    assert train_log_excess_quantile_models is not None

    rng = np.random.default_rng(7)
    X = pd.DataFrame(
        {
            "lwlt_rate": rng.uniform(80.0, 90.0, size=120),
            "month_sin": rng.normal(size=120),
        }
    )
    y = np.log(np.maximum(rng.uniform(0.0, 1.0, size=120), 0.001))
    models, calibration = train_log_excess_quantile_models(
        X,
        y,
        calibration_fraction=0.2,
        num_boost_rounds={0.9: 5},
        n_jobs=1,
    )
    assert set(models) == {0.9}
    assert calibration["calibrated"] is True
    assert calibration["method"] == FLOOR_EXCESS_INTERVAL_METHOD
    assert calibration["conformal_space"] == "log_excess"
    assert calibration["quantiles"] == [0.9]
    assert calibration["lower_bound"] == "floor_rate"
    assert isinstance(calibration["conformal_delta"], float)


def test_provenance_swaps_to_candidate_and_falls_back(monkeypatch):
    class _FakeWrapper:
        def __init__(self, model_id: str, rate: float):
            self.model_id = model_id
            self.rate = rate

        def run_preprocess(self, features_dict):
            return pd.DataFrame([{"x": 1.0}])

        def predict(self, frame):
            return self.rate

        def get_display_name(self):
            return self.model_id

    def _registry(mapping):
        return lambda model_id: mapping.get(model_id)

    _set_floor_flag(monkeypatch, True)
    monkeypatch.setattr(
        ModelRegistry,
        "get_model",
        _registry(
            {
                SERVING_MODEL: _FakeWrapper(SERVING_MODEL, 0.88),
                CANDIDATE_MODEL: _FakeWrapper(CANDIDATE_MODEL, 0.89),
                FALLBACK_MODEL: _FakeWrapper(FALLBACK_MODEL, 0.90),
            }
        ),
    )
    features = {"category": "Servc", APPLICABLE_KEY: True}
    outcome = predict_optimal_price_with_provenance(SERVING_MODEL, features)
    assert outcome.actual_model == CANDIDATE_MODEL
    assert outcome.predicted_rate == pytest.approx(0.89)

    monkeypatch.setattr(
        ModelRegistry,
        "get_model",
        _registry(
            {
                SERVING_MODEL: _FakeWrapper(SERVING_MODEL, 0.88),
                FALLBACK_MODEL: _FakeWrapper(FALLBACK_MODEL, 0.90),
            }
        ),
    )
    fallback_outcome = predict_optimal_price_with_provenance(SERVING_MODEL, features)
    assert fallback_outcome.actual_model == SERVING_MODEL
    assert fallback_outcome.fallback_used is True


def test_serving_and_tool_features_carry_same_applicability_marker(isolated_db, monkeypatch):
    _set_floor_flag(monkeypatch, True)
    bid = _create_bid(isolated_db, notice_no="CORE4-MARKER")
    _add_license(isolated_db, bid, "1172")

    serving_features = build_serving_features(bid, isolated_db, 110_000_000.0)
    tool_features = _build_prediction_features(bid, isolated_db)

    assert serving_features.get(APPLICABLE_KEY) is True
    assert tool_features.get(APPLICABLE_KEY) is True


def test_flag_off_keeps_model_selection_unchanged(monkeypatch):
    _set_floor_flag(monkeypatch, False)

    class _FakeWrapper:
        def __init__(self, model_id: str):
            self.model_id = model_id

        def run_preprocess(self, features_dict):
            return pd.DataFrame([{"x": 1.0}])

        def predict(self, frame):
            return 0.88

        def get_display_name(self):
            return self.model_id

    monkeypatch.setattr(
        ModelRegistry,
        "get_model",
        lambda model_id: (
            _FakeWrapper(model_id) if model_id in {SERVING_MODEL, CANDIDATE_MODEL} else None
        ),
    )
    outcome = predict_optimal_price_with_provenance(
        SERVING_MODEL, {"category": "Servc", APPLICABLE_KEY: True}
    )
    assert outcome.actual_model == SERVING_MODEL
    assert outcome.fallback_used is False


def test_notice_facts_uses_build_serving_features_with_marker(isolated_db, monkeypatch):
    _set_floor_flag(monkeypatch, True)
    bid = _create_bid(isolated_db, notice_no="CORE4-NOTICE")
    _add_license(isolated_db, bid, "1172")

    captured: dict = {}

    def _fake_provenance(model_id, features):
        captured["model_id"] = model_id
        captured["features"] = features
        return SimpleNamespace(
            predicted_rate=0.88,
            actual_model=CANDIDATE_MODEL,
            requested_model=model_id,
            fallback_used=False,
            fallback_reason=None,
        )

    monkeypatch.setattr(notice_facts, "predict_optimal_price_with_provenance", _fake_provenance)
    monkeypatch.setattr(notice_facts, "predict_interval", lambda model_id, features: None)

    notice_facts._prediction_section(isolated_db, bid, 110_000_000, 88.0)

    assert captured["features"].get(APPLICABLE_KEY) is True


def test_three_entry_points_share_model_selection_and_interval_functions():
    from src.app.api.v1 import predictions as predictions_module
    from src.app.services.report import notice_facts as notice_facts_module
    from src.app.services.tools import bid_prediction_tool as tool_module

    assert (
        predictions_module.predict_optimal_price_with_provenance
        is notice_facts_module.predict_optimal_price_with_provenance
    )
    assert (
        predictions_module.predict_optimal_price_with_provenance
        is tool_module.predict_optimal_price_with_provenance
    )
    assert getattr(tool_module, "predict_interval", None) is not None
    assert tool_module.predict_interval is notice_facts_module.predict_interval
    assert tool_module.predict_interval is predictions_module.predict_interval
