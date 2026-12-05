"""
tests/test_method_reclass_resolver_20261203.py

첨부 문구 재분류(verdict='qualification')가 적격심사 규칙 판별기와
목록·검색·상세 분석 경로에 흐르는지 검증합니다.

새 모듈·새 심볼 import 는 시험 함수 안에서 합니다. 기준 코드에서 수집 오류가 아니라
단언 실패가 되게 하기 위해서입니다. SQLite 인메모리 DB 만 사용합니다.
"""

from __future__ import annotations

import importlib
from datetime import datetime
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

BLOCK_NOT_QUALIFICATION = "NOT_QUALIFICATION_METHOD"
RECLASS_MARKER = "RECLASS_ATTACHMENT"
ANALYZE_URL = "/api/v1/evaluations/analyze"


def _tech_raw(code: str) -> dict:
    """기술용역 낙찰하한율이 있는 공고서참조 raw_data. 코드만 갈아 끼웁니다."""
    return {
        "prearngPrceDcsnMthdNm": "복수예가",
        "sucsfbidMthdNm": "공고서참조",
        "sucsfbidMthdCd": code,
        "srvceDivNm": "기술용역",
        "sucsfbidLwltRate": "79.995",
        "bidNtceDt": "2026-07-10 11:30:45",
        # 조달청 대행 공고는 원래 낙030001 기술용역도 조달청 총괄 규칙을 씁니다.
        # 기관 공고 재분류의 수동 평가 경로는 별도 시험에서 다룹니다.
        "ntceInsttNm": "조달청",
    }


def _general_raw(code: str) -> dict:
    """일반용역 공고서참조 raw_data. 코드 계열이 곧 낙찰방법 판정입니다."""
    return {
        "prearngPrceDcsnMthdNm": "복수예가",
        "sucsfbidMthdNm": "공고서참조",
        "sucsfbidMthdCd": code,
        "srvceDivNm": "일반용역",
        "bidNtceDt": "2026-07-10 11:30:45",
    }


# --------------------------------------------------------------------------- #
# (1) 재분류가 qualification 이면 낙030001 공고와 같은 규칙으로 풀린다
# --------------------------------------------------------------------------- #


def test_qualification_reclass_resolves_like_qualification_code() -> None:
    from src.app.services.evaluation_rules import resolve_evaluation_rule_from_raw_data

    blocked = resolve_evaluation_rule_from_raw_data("Servc", _tech_raw("낙030022"))
    assert blocked.is_blocked is True
    assert blocked.block_reason_code == BLOCK_NOT_QUALIFICATION

    reference = resolve_evaluation_rule_from_raw_data("Servc", _tech_raw("낙030001"))
    requalified = resolve_evaluation_rule_from_raw_data(
        "Servc", _tech_raw("낙030022"), method_reclass="qualification"
    )

    assert requalified.is_blocked is False
    assert requalified.rule is not None
    assert reference.rule is not None
    assert requalified.rule.rule_id == reference.rule.rule_id
    assert requalified.method_reclass_source == RECLASS_MARKER


def test_qualification_reclass_removes_non_qualification_block() -> None:
    """일반용역은 별표를 확정하지 못해도 코드 계열 차단에서는 빠져야 합니다."""
    from src.app.services.evaluation_rules import resolve_evaluation_rule_from_raw_data

    blocked = resolve_evaluation_rule_from_raw_data("Servc", _general_raw("낙030022"))
    assert blocked.block_reason_code == BLOCK_NOT_QUALIFICATION

    requalified = resolve_evaluation_rule_from_raw_data(
        "Servc", _general_raw("낙030022"), method_reclass="qualification"
    )

    assert requalified.block_reason_code != BLOCK_NOT_QUALIFICATION
    assert requalified.method_reclass_source == RECLASS_MARKER


def _limited_lowest_announcement_raw() -> dict:
    """운영 DB 재분류 양성 662건과 같은 모양의 낙찰방법명 원문 raw_data."""
    return {
        "prearngPrceDcsnMthdNm": "복수예가",
        "sucsfbidMthdNm": "제한적최저가(낙찰하한율)-제한적최저가(낙찰하한율)",
        "sucsfbidMthdCd": "낙030022",
        "srvceDivNm": "기술용역",
        "sucsfbidLwltRate": "79.995",
        "bidNtceDt": "2026-07-10 11:30:45",
        "ntceInsttNm": "조달청",
    }


def test_qualification_reclass_applies_to_announcement_source() -> None:
    """원문 낙찰방법명이 실린 공고(ANNOUNCEMENT 출처)에도 재분류가 적용됩니다."""
    from src.app.models.bids import BidAnnouncement
    from src.app.services.bid_queries import is_qualification_analyzable
    from src.app.services.evaluation_rules import resolve_evaluation_rule_from_raw_data

    raw = _limited_lowest_announcement_raw()
    without_reclass = resolve_evaluation_rule_from_raw_data("Servc", raw)
    assert without_reclass.method_source == "ANNOUNCEMENT"
    assert without_reclass.block_reason_code == BLOCK_NOT_QUALIFICATION
    assert without_reclass.method_reclass_source is None

    requalified = resolve_evaluation_rule_from_raw_data(
        "Servc", raw, method_reclass="qualification"
    )
    assert requalified.method_source == "ANNOUNCEMENT"
    assert requalified.is_blocked is False
    assert requalified.rule is not None
    assert requalified.method_reclass_source == RECLASS_MARKER

    bid = BidAnnouncement(
        id=2,
        bid_ntce_nm="재분류 원문 낙찰방법명 시험 공고",
        bid_ntce_no="R26BK800000002",
        bid_ntce_ord="000",
        dminstt_nm="테스트 수요기관",
        category="Servc",
        base_amount=500_000_000,
        presmpt_prce=500_000_000,
        raw_data=raw,
    )
    assert is_qualification_analyzable(bid, None, None) is False
    assert is_qualification_analyzable(bid, None, "qualification") is True


def test_reclass_leaves_native_qualification_announcement_unchanged() -> None:
    """원문이 이미 적격심사 계열이면 재분류 판정이 있어도 이름과 차단을 바꾸지 않습니다."""
    from src.app.services.evaluation_rules import resolve_evaluation_rule_from_raw_data

    raw = {
        "prearngPrceDcsnMthdNm": "복수예가",
        "sucsfbidMthdNm": "적격심사제-관리규정외 수기심사",
        "bidNtceDt": "2026-07-10 11:30:45",
    }

    plain = resolve_evaluation_rule_from_raw_data("Servc", raw)
    requalified = resolve_evaluation_rule_from_raw_data(
        "Servc", raw, method_reclass="qualification"
    )

    assert requalified.block_reason_code == plain.block_reason_code == "MANUAL_EVALUATION"
    assert requalified.method_reclass_source is None


# --------------------------------------------------------------------------- #
# (2) 그 밖의 판정값과 판정 없음은 기존 차단을 유지한다
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("verdict", ["not_qualification", "undetermined", None])
def test_other_verdicts_keep_non_qualification_block(verdict: str | None) -> None:
    from src.app.services.evaluation_rules import resolve_evaluation_rule_from_raw_data

    result = resolve_evaluation_rule_from_raw_data(
        "Servc", _general_raw("낙030022"), method_reclass=verdict
    )

    assert result.block_reason_code == BLOCK_NOT_QUALIFICATION
    assert result.method_reclass_source is None


def test_non_qualification_announcement_is_unchanged() -> None:
    """원문이 비적격 계열을 명시하면 재분류 판정이 없을 때 종전과 같이 차단합니다."""
    from src.app.services.evaluation_rules import resolve_evaluation_rule_from_raw_data

    raw = {
        "prearngPrceDcsnMthdNm": "복수예가",
        "sucsfbidMthdNm": "제한적최저가(낙찰하한율)",
        "bidNtceDt": "2026-07-10 11:30:45",
    }

    result = resolve_evaluation_rule_from_raw_data("Servc", raw)

    assert result.block_reason_code == BLOCK_NOT_QUALIFICATION
    assert result.method_reclass_source is None


# --------------------------------------------------------------------------- #
# (3) 조회 함수: 최신 판정과 테이블 부재
# --------------------------------------------------------------------------- #


def _reclass_engine() -> Engine:
    from src.app.models.attachments import BidAttachmentFile
    from src.app.models.method_reclass import NoticeMethodReclassification

    engine = create_engine("sqlite:///:memory:")
    BidAttachmentFile.__table__.create(engine)
    table = NoticeMethodReclassification.__table__
    unique_constraint = next(
        constraint
        for constraint in table.constraints
        if constraint.name == "uq_notice_method_reclassifications_key"
    )
    table.constraints.remove(unique_constraint)
    try:
        table.create(engine)
    finally:
        table.constraints.add(unique_constraint)
    return engine


def _reclass_row(**overrides):
    from src.app.models.method_reclass import NoticeMethodReclassification
    from src.app.services.method_reclass_rules import RULE_VERSION

    values = {
        "bid_ntce_no": "R26BK90000001",
        "bid_ntce_ord": "000",
        "category": "Servc",
        "verdict": "not_qualification",
        "rule_version": RULE_VERSION,
        "judged_at": datetime(2026, 12, 1, 9, 0, 0),
    }
    values.update(overrides)
    return NoticeMethodReclassification(**values)


def test_lookup_returns_latest_verdict_per_notice() -> None:
    store = importlib.import_module("src.app.services.method_reclass_store")
    engine = _reclass_engine()
    with Session(engine) as session:
        session.add_all(
            [
                _reclass_row(),
                _reclass_row(
                    verdict="qualification",
                    rule_key="SERVC_QUAL_POST_20260526_ATTACH_01",
                    judged_at=datetime(2026, 12, 2, 9, 0, 0),
                ),
                _reclass_row(
                    bid_ntce_no="R26BK90000002",
                    verdict="undetermined",
                    judged_at=datetime(2026, 12, 1, 9, 0, 0),
                ),
                _reclass_row(
                    bid_ntce_no="R26BK90000003",
                    category="Cnstwk",
                    verdict="qualification",
                ),
            ]
        )
        session.commit()

        keys = [
            ("R26BK90000001", "000", "Servc"),
            ("R26BK90000002", "000", "Servc"),
            ("R26BK90000003", "000", "Servc"),
            ("R26BK99999999", "000", "Servc"),
        ]
        found = store.lookup_method_reclassifications(session, keys)

    assert found[("R26BK90000001", "000", "Servc")].verdict == "qualification"
    assert found[("R26BK90000001", "000", "Servc")].rule_key == "SERVC_QUAL_POST_20260526_ATTACH_01"
    assert found[("R26BK90000002", "000", "Servc")].verdict == "undetermined"
    # 업무구분이 다르면 다른 키다.
    assert ("R26BK90000003", "000", "Servc") not in found
    assert store.lookup_method_reclassifications(session, []) == {}


def test_missing_table_returns_empty_and_keeps_session_usable() -> None:
    store = importlib.import_module("src.app.services.method_reclass_store")
    engine = create_engine("sqlite:///:memory:")
    probe = sa.Table("probe", sa.MetaData(), sa.Column("id", sa.Integer, primary_key=True))
    probe.create(engine)

    with Session(engine) as session:
        assert (
            store.lookup_method_reclassifications(session, [("R26BK90000001", "000", "Servc")])
            == {}
        )
        # 테이블 부재 확인이 실패한 SELECT 를 남기지 않아 다른 조회가 그대로 동작한다.
        assert session.execute(sa.select(probe.c.id)).all() == []


# --------------------------------------------------------------------------- #
# (4) 목록 판정 집합이 재분류 매핑을 받는다
# --------------------------------------------------------------------------- #


def _bid(bid_id: int, code: str):
    from src.app.models.bids import BidAnnouncement

    return BidAnnouncement(
        id=bid_id,
        bid_ntce_nm="재분류 연결 시험 공고",
        bid_ntce_no=f"R26BK80{bid_id:06d}",
        bid_ntce_ord="000",
        dminstt_nm="테스트 수요기관",
        category="Servc",
        base_amount=500_000_000,
        presmpt_prce=500_000_000,
        raw_data=_tech_raw(code),
    )


def test_qualification_analyzable_ids_honors_reclass_mapping() -> None:
    from src.app.services.band_regime_lookup import attachment_regime_key
    from src.app.services.bid_queries import qualification_analyzable_ids

    bid = _bid(1, "낙030022")
    key = attachment_regime_key(bid)

    assert qualification_analyzable_ids([bid], None, {key: "qualification"}) == {1}
    assert qualification_analyzable_ids([bid], None, {key: "not_qualification"}) == set()
    assert qualification_analyzable_ids([bid], None, None) == set()


# --------------------------------------------------------------------------- #
# (5) 상세 분석 API 응답에 재분류 표시가 실린다
# --------------------------------------------------------------------------- #


@pytest.fixture
def as_user():
    from src.app.api.v1.evaluations import require_current_user
    from src.app.main import app

    app.dependency_overrides[require_current_user] = lambda: SimpleNamespace(id=7)
    yield
    app.dependency_overrides.pop(require_current_user, None)


@pytest.fixture
def stub_prediction(monkeypatch):
    from src.app.api.v1 import evaluations
    from src.app.schemas.predictions import PredictPriceResponse

    def _fake_predict(payload, request, db):
        return PredictPriceResponse(
            status="success",
            optimal_price=440_000_000,
            prediction_rate=88.0,
            model_name="테스트 대역 모델",
            model_id=payload.selected_model or "default-model",
            requested_model=payload.selected_model or "default-model",
            fallback_used=False,
            fallback_reason=None,
            message="테스트용 예측 대역 응답",
        )

    monkeypatch.setattr(evaluations, "predict_price_api", _fake_predict)


def _create_bid(db, code: str):
    from src.app.models.bids import BidAnnouncement

    bid = BidAnnouncement(
        bid_ntce_nm="상세 분석 재분류 시험 공고",
        bid_ntce_no="R26BK70000001",
        bid_ntce_ord="000",
        ntce_instt_nm="테스트 공고기관",
        dminstt_nm="테스트 수요기관",
        category="Servc",
        base_amount=500_000_000,
        presmpt_prce=500_000_000,
        bid_ntce_dt=datetime(2026, 7, 10, 11, 30, 45),
        raw_data=_general_raw(code),
    )
    db.add(bid)
    db.commit()
    db.refresh(bid)
    return bid


def test_analyze_response_carries_reclass_marker(
    client, isolated_db, as_user, stub_prediction
) -> None:
    from src.app.models.method_reclass import NoticeMethodReclassification
    from src.app.services.method_reclass_rules import RULE_VERSION

    bid = _create_bid(isolated_db, "낙030022")
    isolated_db.add(
        NoticeMethodReclassification(
            bid_ntce_no=bid.bid_ntce_no,
            bid_ntce_ord=bid.bid_ntce_ord,
            category=bid.category,
            source_method_code="낙030022",
            verdict="qualification",
            rule_version=RULE_VERSION,
            judged_at=datetime(2026, 12, 3, 9, 0, 0),
        )
    )
    isolated_db.commit()
    bid_id = bid.id

    response = client.post(
        ANALYZE_URL,
        json={
            "bid_id": bid_id,
            "candidate_bid_amount": 407_448_800,
            "qualification_input": {
                "quant_items": {"performance": 20, "labor_plan": 10},
                "management_grade": "AAA ~ A-",
                "disqualification": False,
            },
        },
    )

    assert response.status_code == 200, response.text
    payload = response.json()
    assert BLOCK_NOT_QUALIFICATION not in (payload.get("blocked_reason") or "")
    assert "첨부 문구 재분류" in (payload.get("rule_basis") or "")
