"""하한율 모델 감시 기본 예측 함수의 전역 복원과 익명 쿼터 차단 검증."""

from __future__ import annotations


def test_default_predict_fn_restores_swapped_globals_when_prediction_raises(monkeypatch):
    from src.app.api.v1 import predictions as predictions_module
    from src.ml.core4_floor_monitor import _default_predict_fn

    def sentinel_build(request_data, session=None):
        return dict(request_data)

    def sentinel_quota(request, user):
        raise AssertionError("original quota must not run")

    def failing_predict(*args, **kwargs):
        raise RuntimeError("prediction exploded")

    monkeypatch.setattr(predictions_module, "build_feature_dict", sentinel_build)
    monkeypatch.setattr(predictions_module, "enforce_anonymous_api_quota", sentinel_quota)
    monkeypatch.setattr(predictions_module, "predict_price_api", failing_predict)

    result = _default_predict_fn(object(), 101, {"inst_hist_rate": 1.0})

    assert result["error"].startswith("RuntimeError")
    assert result["error_code"] == "RuntimeError"
    assert predictions_module.build_feature_dict is sentinel_build
    assert predictions_module.enforce_anonymous_api_quota is sentinel_quota


def test_default_predict_fn_never_writes_anonymous_quota_store(monkeypatch):
    from src.app.api.v1 import predictions as predictions_module
    from src.ml.core4_floor_monitor import _default_predict_fn

    quota_calls: list[tuple[object, object]] = []
    built_payloads: list[dict] = []

    def original_build(request_data, session=None):
        built_payloads.append(dict(request_data))
        return {"built": True}

    def original_quota(request, user):
        quota_calls.append((request, user))

    class FakeResponse:
        def model_dump(self, mode="json"):
            return {
                "prediction_rate": 91.0,
                "rate_low": 85.0,
                "rate_high": 95.0,
                "floor_applied": True,
            }

    def fake_predict(*args, **kwargs):
        # `_default_predict_fn` 은 이 전역을 no-op 으로 바꿔 끼운 상태여야 합니다.
        predictions_module.enforce_anonymous_api_quota(object(), None)
        injected = predictions_module.build_feature_dict({"bid_id": 102}, None)
        assert injected == {"built": True}
        return FakeResponse()

    monkeypatch.setattr(predictions_module, "build_feature_dict", original_build)
    monkeypatch.setattr(predictions_module, "enforce_anonymous_api_quota", original_quota)
    monkeypatch.setattr(predictions_module, "predict_price_api", fake_predict)

    result = _default_predict_fn(object(), 102, {"inst_hist_rate": 2.0})

    assert result["prediction_rate"] == 91.0
    assert quota_calls == []
    assert built_payloads
    assert predictions_module.build_feature_dict is original_build
    assert predictions_module.enforce_anonymous_api_quota is original_quota
