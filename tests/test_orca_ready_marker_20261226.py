"""오픈코드 준비 표지, 리뷰어 모델 등록, 화면 시험 행 정리의 빈틈을 막는 시험."""

from __future__ import annotations

import inspect

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from scripts.orca_model_router import MODEL_POOL, TIER_POLICY, provider_for_model
from scripts.orca_taskctl import agent_prompt_ready
from src.app.core.db import Base
from src.app.models.basis_amounts import BidBasisAmount
from src.app.models.bids import BidResult

REVIEWER_MODEL = "gemini-4-hydrogen-high"


@pytest.mark.parametrize("hint", ["ctrl+p menu", "ctrl+p commands"])
def test_opencode_status_line_is_ready(hint: str) -> None:
    assert agent_prompt_ready(f"Build · Iceman Free · 101.6K (39%) · OpenCode · {hint}")


def test_reviewer_model_is_registered_without_auto_assignment() -> None:
    pools = {name: info for name, info in MODEL_POOL.items() if info["id"] == REVIEWER_MODEL}
    assert len(pools) == 1
    name, info = next(iter(pools.items()))
    assert "reviewer" in info["suitable_for"]
    assert info["auto_selectable"] is False
    assert provider_for_model(REVIEWER_MODEL) == "gemini"
    assert all(name not in candidates for candidates in TIER_POLICY.values())


def test_e2e_row_restore_removes_results_and_basis_amounts() -> None:
    from tests.e2e.conftest import restore_e2e_bid_rows

    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        restore = inspect.unwrap(restore_e2e_bid_rows)(session)
        next(restore)
        session.add(BidResult(bid_ntce_no="E2E-RESTORE", bid_ntce_ord="00", category="Servc"))
        session.add(BidBasisAmount(bid_ntce_no="E2E-RESTORE", bid_ntce_ord="00", category="Servc"))
        session.commit()
        next(restore, None)

        assert session.query(BidResult).count() == 0
        assert session.query(BidBasisAmount).count() == 0
    engine.dispose()
