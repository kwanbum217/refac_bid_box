"""새 코어4 모델 슬롯이 설치돼도 스위치가 꺼져 있으면 사용자 모델 목록이 그대로여야 한다."""

from __future__ import annotations


class _StubWrapper:
    def __init__(self, name: str, version: str) -> None:
        self.metadata = {
            "name": name,
            "version": version,
            "type": "joblib",
            "description": "stub",
            "specialization": "",
            "specialized_categories": [],
            "required_features": [],
            "training_rows": 1,
        }
        self.model_dir = "."

    def get_display_name(self) -> str:
        return str(self.metadata["name"])


def test_list_models_hides_core4_slot_when_switch_is_off(monkeypatch):
    from src.app.core import config as app_config
    from src.ml import model_registry
    from src.ml.model_registry import ModelRegistry

    models = {
        "v25": _StubWrapper("통합 예측 엔진 v25", "v25.0"),
        "servc_institution_v1": _StubWrapper("용역 기관 이력 모델", "v1"),
        "servc_core4_floor_v1": _StubWrapper("코어4 하한율 초과분 모델", "v1"),
    }
    monkeypatch.setattr(ModelRegistry, "_sync_registry", classmethod(lambda cls: None))
    monkeypatch.setattr(ModelRegistry, "_models", models)
    monkeypatch.setattr(model_registry, "_load_champion_metrics", lambda _d: {})

    monkeypatch.setattr(app_config, "ML_CORE4_FLOOR_MODEL_ENABLED", False)
    off_ids = [item["id"] for item in ModelRegistry.list_models_info()]
    assert "servc_core4_floor_v1" not in off_ids
    assert off_ids == ["v25", "servc_institution_v1"]

    monkeypatch.setattr(app_config, "ML_CORE4_FLOOR_MODEL_ENABLED", True)
    on_ids = [item["id"] for item in ModelRegistry.list_models_info()]
    assert "servc_core4_floor_v1" in on_ids


def test_switch_off_keeps_model_selection_unchanged(monkeypatch):
    from src.app.core import config as app_config
    from src.ml import floor_excess_model

    monkeypatch.setattr(app_config, "ML_CORE4_FLOOR_MODEL_ENABLED", False)
    features = {floor_excess_model.CORE4_FLOOR_APPLICABLE_KEY: True}
    assert (
        floor_excess_model.select_model_for_features(
            "servc_institution_v1", "servc_institution_v1", features
        )
        == "servc_institution_v1"
    )
