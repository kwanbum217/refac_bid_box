"""tests/test_router_cline_pass_20261214.py

2026-12-13 사용자 결정 ClinePass 워커 두 모델(빌더 deepseek-v4.1-flash-1017, 리뷰어
glm-5.3-flash)의 라우터 등록과 런처 배정을 검증합니다. 모델 하위 프로세스를 호출하지
않습니다(probe=False).
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

_scripts = Path(__file__).resolve().parent.parent / "scripts"
if str(_scripts) not in sys.path:
    sys.path.insert(0, str(_scripts))

BUILDER_POOL = "cline-pass-deepseek-v41-1017"
BUILDER_ID = "cline-pass/deepseek-v4.1-flash-1017"
REVIEWER_POOL = "cline-pass-glm-flash"
REVIEWER_ID = "cline-pass/glm-5.3-flash"


def test_cline_pass_models_are_registered_for_explicit_selection():
    from scripts.orca_model_router import MODEL_POOL, model_family, provider_for_model

    expected = {
        BUILDER_POOL: (BUILDER_ID, "deepseek"),
        REVIEWER_POOL: (REVIEWER_ID, "glm"),
    }
    for pool_name, (model_id, family) in expected.items():
        assert pool_name in MODEL_POOL
        info = MODEL_POOL[pool_name]
        assert info["id"] == model_id
        assert info["provider"] == "cline"
        assert info["auto_selectable"] is False
        assert model_family(model_id) == family
        assert provider_for_model(model_id) == "cline"
    assert "reviewer" in MODEL_POOL[REVIEWER_POOL]["suitable_for"]
    assert "builder" in MODEL_POOL[BUILDER_POOL]["suitable_for"]


def test_cline_pass_models_stay_out_of_automatic_assignment():
    from scripts.orca_model_router import (
        FREE_BUILDER_ORDER,
        FREE_INVESTIGATOR_ORDER,
        FREE_POOL_ORDER,
        TIER_POLICY,
    )

    tier_values = [model for models in TIER_POLICY.values() for model in models]
    for order in (tier_values, FREE_POOL_ORDER, FREE_BUILDER_ORDER, FREE_INVESTIGATOR_ORDER):
        assert BUILDER_POOL not in order
        assert REVIEWER_POOL not in order


def test_cline_provider_routes_to_cline_launcher():
    from scripts.orca_taskctl import LAUNCHER_ROUTING_BY_PROVIDER

    assert LAUNCHER_ROUTING_BY_PROVIDER.get("cline") == ("scripts/orca_cline_launch.py", "cline")


@pytest.mark.parametrize("model", [BUILDER_ID, REVIEWER_ID])
def test_dispatch_explicit_cline_model_resolves(model: str):
    from scripts.orca_taskctl import resolve_dispatch_model

    result = resolve_dispatch_model(
        args_model=model,
        capsule_text="role: builder\nrisk: medium\n",
    )
    assert result["model"] == model
    assert result["source"] == "explicit"


def test_reviewer_independence_cline_glm_after_deepseek_builder():
    from scripts.orca_model_router import route

    result = route(
        role="reviewer",
        risk="high",
        explicit_model=REVIEWER_ID,
        builder_model=BUILDER_ID,
        builder_provider="cline",
        probe=False,
    )
    assert result.primary_model == REVIEWER_ID


def test_reviewer_independence_cline_same_family_rejected():
    from scripts.orca_model_router import ModelRoutingError, route

    with pytest.raises(ModelRoutingError):
        route(
            role="reviewer",
            risk="high",
            explicit_model=BUILDER_ID,
            builder_model=BUILDER_ID,
            builder_provider="cline",
            probe=False,
        )


def test_dispatch_reviewer_glm_after_deepseek_builder_same_provider_allowed():
    """같은 cline 실행기라도 리뷰어 glm 과 빌더 deepseek 은 계열이 달라 독립 리뷰로 인정됩니다."""
    from scripts.orca_taskctl import resolve_dispatch_model

    result = resolve_dispatch_model(
        args_model=REVIEWER_ID,
        capsule_text=f'role: reviewer\nrisk: medium\nbuilder_model: "{BUILDER_ID}"\n',
    )
    assert result["model"] == REVIEWER_ID


def test_dispatch_reviewer_same_family_same_provider_rejected():
    """빌더와 같은 계열을 리뷰어로 명시하면 거부됩니다."""
    from scripts.orca_model_router import ModelRoutingError
    from scripts.orca_taskctl import resolve_dispatch_model

    with pytest.raises(ModelRoutingError):
        resolve_dispatch_model(
            args_model=BUILDER_ID,
            capsule_text=f'role: reviewer\nrisk: medium\nbuilder_model: "{BUILDER_ID}"\n',
        )
