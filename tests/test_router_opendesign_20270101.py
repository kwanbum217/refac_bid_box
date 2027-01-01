"""tests/test_router_opendesign_20270101.py

2027-01-01 사용자 지정 OpenDesign 워커 두 모델의 등록과 배정 정책을 검증합니다.
이 시험은 모델 하위 프로세스를 호출하지 않습니다(subprocess 는 모의 객체).
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

_scripts = Path(__file__).resolve().parent.parent / "scripts"
if str(_scripts) not in sys.path:
    sys.path.insert(0, str(_scripts))

from scripts.orca_model_router import (
    FREE_BUILDER_ORDER,
    FREE_INVESTIGATOR_ORDER,
    FREE_POOL_ORDER,
    MODEL_POOL,
    TIER_POLICY,
    ModelRoutingError,
    effort_for_model,
    model_family,
    pool_for_model,
    probe_model,
    provider_for_model,
    route,
)
from scripts.orca_taskctl import resolve_dispatch_model

BUILDER_POOL = "opendesign-deepseek-flash"
BUILDER_ID = "opendesign/deepseek-v4.1-flash"
REVIEWER_POOL = "opendesign-kimi-flash"
REVIEWER_ID = "opendesign/kimi-k3.2-flash"


def test_opendesign_models_resolve_from_pool_name_and_model_id():
    for pool_name, model_id in ((BUILDER_POOL, BUILDER_ID), (REVIEWER_POOL, REVIEWER_ID)):
        assert pool_for_model(pool_name) == pool_name
        assert pool_for_model(model_id) == pool_name
        assert provider_for_model(model_id, strict=False) == "opendesign"


def test_opendesign_families_are_distinct():
    """제공자는 같아도 계열이 달라야 독립 리뷰로 인정됩니다."""
    assert model_family(BUILDER_ID) == "deepseek"
    assert model_family(REVIEWER_ID) == "kimi"


def test_unregistered_opendesign_model_keeps_opendesign_provider():
    """새 모델을 등록 전에 지정해도 제공자를 미상으로 떨어뜨리지 않습니다."""
    assert provider_for_model("opendesign/glm-5.4", strict=False) == "opendesign"


def test_opendesign_roles_and_manual_only():
    builder = MODEL_POOL.get(BUILDER_POOL, {})
    reviewer = MODEL_POOL.get(REVIEWER_POOL, {})
    assert "builder" in builder.get("suitable_for", [])
    assert "reviewer" not in builder.get("suitable_for", [])
    assert "reviewer" in reviewer.get("suitable_for", [])
    assert builder.get("auto_selectable") is False
    assert reviewer.get("auto_selectable") is False

    orders = [*TIER_POLICY.values(), FREE_POOL_ORDER, FREE_BUILDER_ORDER, FREE_INVESTIGATOR_ORDER]
    for order in orders:
        assert BUILDER_POOL not in order
        assert REVIEWER_POOL not in order


@pytest.mark.parametrize(
    ("model", "expected"),
    [
        (BUILDER_ID, {"low": "high", "medium": "high", "high": "max"}),
        (REVIEWER_ID, {"low": "high", "medium": "high", "high": "high"}),
    ],
)
def test_opendesign_effort_follows_documented_levels(model: str, expected: dict[str, str]):
    """공식 문서 기준 DeepSeek 은 low·medium·high·max, Kimi 는 high 만 받습니다."""
    assert {risk: effort_for_model(model, risk) for risk in expected} == expected


def test_opendesign_effort_levels_match_provider_docs():
    assert MODEL_POOL.get(BUILDER_POOL, {}).get("effort_levels") == (
        "low",
        "medium",
        "high",
        "max",
    )
    assert MODEL_POOL.get(REVIEWER_POOL, {}).get("effort_levels") == ("high",)


@pytest.mark.parametrize("model", [BUILDER_ID, REVIEWER_ID])
def test_opendesign_probe_runs_through_pi(monkeypatch, model: str):
    """opencode 로 떨어지면 살아 있는 모델을 사용 불가로 오판합니다."""
    run = MagicMock(return_value=MagicMock(returncode=0, stdout="pong", stderr=""))
    monkeypatch.setattr(subprocess, "run", run)
    available, _detail = probe_model(model)
    command = run.call_args.args[0]
    assert command[0] == "pi"
    assert command[command.index("--model") + 1] == model
    assert "--no-session" in command
    assert available is True


def test_reviewer_independence_opendesign_kimi_reviews_deepseek():
    result = route(
        role="reviewer",
        risk="high",
        explicit_model=REVIEWER_ID,
        builder_model=BUILDER_ID,
        builder_provider="opendesign",
        probe=False,
    )
    assert result.primary_model == REVIEWER_ID


def test_reviewer_independence_opendesign_same_family_rejected():
    with pytest.raises(ModelRoutingError, match="독립"):
        route(
            role="reviewer",
            risk="high",
            explicit_model=BUILDER_ID,
            builder_model=BUILDER_ID,
            builder_provider="opendesign",
            probe=False,
        )


@pytest.mark.parametrize("model", [BUILDER_ID, REVIEWER_ID])
def test_dispatch_explicit_opendesign_model_is_accepted(model: str):
    try:
        result = resolve_dispatch_model(
            args_model=model,
            capsule_text="role: builder\nrisk: medium\n",
        )
    except ModelRoutingError as error:
        pytest.fail(f"명시 지정이 거부됨: {error}")
    assert result["model"] == model
    assert result["source"] == "explicit"
