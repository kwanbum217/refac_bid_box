"""공고분석 보고서 데이터 계약(`notice_report_facts.v1`) 시험 (2026-12-04).

서비스 `build_notice_report_facts` 와 읽기 API 계약을 SQLite 인메모리 DB 로
검증합니다. 업체명·실명은 넣지 않습니다. 기준 코드에는 서비스·라우트가 없어
각 시험이 단언 실패(수집 오류 아님)로 떨어집니다.
"""

from __future__ import annotations

import json
from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event

from src.app.core.security import SESSION_COOKIE_NAME, create_session, make_password
from src.app.core.timeutil import utcnow
from src.app.main import app
from src.app.models.accounts import CustomUser
from src.app.models.attachments import BidRiskFinding
from src.app.models.bid_restrictions import (
    BidAnnouncementLicenseLimit,
    BidAnnouncementParticipationRegion,
)
from src.app.models.bids import BidAnnouncement, BidResult
from src.app.models.prearng_prices import WinIntervalStat
from src.app.services.copilot.risk_scan import RULE_VERSION as CURRENT_RISK_VERSION
from src.app.services.win_interval_stats import WIN_INTERVAL_QUANTILE_COLUMNS

CATEGORY = "Servc"
INSTITUTION = "서울특별시교육청"
OTHER_INSTITUTION = "부산광역시교육청"
LWLT_RATE = Decimal("87.745")
QUERY_BUDGET = 15

CONTRACT_KEYS = {
    "schema",
    "generated_at",
    "data_as_of",
    "notice",
    "evaluation",
    "prediction",
    "distribution",
    "institution_history",
    "competition",
    "risk",
    "missing",
}

FIXED_PREDICTED_RATE = 0.9
FIXED_MODEL_NAME = "고정 예측 모델"


@pytest.fixture(autouse=True)
def fixed_prediction(monkeypatch):
    """실제 모델 가중치 없이 고정 예측 값을 주입합니다.

    격리 작업 트리에는 data/model_files 가중치가 없어 예측 서비스가 조용히
    None 을 돌려줍니다. 그러면 보고서 예측 절을 검증할 수 없으므로, 서빙 특징
    생성과 모델 추론만 고정 값으로 바꿉니다. 계약 모양·분포·질의 예산 단언은
    그대로 둡니다.
    """
    from src.app.services.report import notice_facts
    from src.ml.prediction_api import PredictionOutcome

    def _predict_optimal_price(model_id: str, features: dict[str, Any]) -> PredictionOutcome:
        return PredictionOutcome(
            predicted_rate=FIXED_PREDICTED_RATE,
            requested_model=model_id,
            actual_model=model_id,
            fallback_used=False,
        )

    def _predict_interval(model_id: str, features: dict[str, Any]) -> tuple[float, float, float]:
        return 85.0, 95.0, 0.9

    wrapper = type("FixedWrapper", (), {"get_display_name": lambda self: FIXED_MODEL_NAME})()

    monkeypatch.setattr(notice_facts, "build_serving_features", lambda *args, **kwargs: {})
    monkeypatch.setattr(
        notice_facts, "predict_optimal_price_with_provenance", _predict_optimal_price
    )
    monkeypatch.setattr(notice_facts, "predict_interval", _predict_interval)
    monkeypatch.setattr(notice_facts.ModelRegistry, "get_model", lambda model_id: wrapper)


@pytest.fixture
def seeded_user(isolated_db):
    user = CustomUser(
        username="report-facts-tester",
        password=make_password("pw-facts-1234"),
        email="report-facts@example.com",
        nickname="보고서 계약",
        is_active=True,
        is_staff=False,
        is_superuser=False,
        date_joined=utcnow(),
    )
    isolated_db.add(user)
    isolated_db.commit()
    isolated_db.refresh(user)
    return user


@pytest.fixture
def api_client(seeded_user):
    token = create_session(seeded_user.id, seeded_user.username)
    return TestClient(app, cookies={SESSION_COOKIE_NAME: token})


def _seed_notice(
    db: Any,
    *,
    no: str = "R26RP00000001",
    institution: str = INSTITUTION,
    base_amount: int = 100_000_000,
    lower_limit_rate: str | None = "87.745",
) -> BidAnnouncement:
    now = utcnow()
    raw_data: dict[str, Any] = {"sucsfbidMthdNm": "적격심사제"}
    if lower_limit_rate is not None:
        raw_data["sucsfbidLwltRate"] = lower_limit_rate
    row = BidAnnouncement(
        bid_ntce_no=no,
        bid_ntce_ord="000",
        bid_ntce_nm="청사 경비 용역",
        ntce_instt_nm=institution,
        dminstt_nm=institution,
        category=CATEGORY,
        base_amount=base_amount,
        presmpt_prce=base_amount,
        bid_ntce_dt=now - timedelta(days=5),
        bid_clse_dt=now - timedelta(days=2),
        openg_dt=now - timedelta(days=1),
        cntrct_mthd_nm="일반경쟁",
        collected_at=now,
        raw_data=raw_data,
    )
    db.add(row)
    db.add(
        BidAnnouncementLicenseLimit(
            bid_ntce_no=no,
            bid_ntce_ord="000",
            lmt_grp_no="1",
            lmt_sno="1",
            lcns_lmt_nm="경비업",
            permsn_indstryty_list=None,
        )
    )
    db.add(
        BidAnnouncementParticipationRegion(
            bid_ntce_no=no,
            bid_ntce_ord="000",
            lmt_sno="1",
            prtcpt_psbl_rgn_nm="서울특별시",
        )
    )
    db.commit()
    db.refresh(row)
    return row


def _seed_result(
    db: Any,
    *,
    no: str,
    institution: str,
    days_ago: int,
    participants: str = "5",
    rate: Decimal = Decimal("95.123"),
) -> None:
    db.add(
        BidResult(
            bid_ntce_no=no,
            bid_ntce_ord="000",
            bid_ntce_nm="청사 경비 용역",
            dminstt_nm=institution,
            category=CATEGORY,
            sucsf_bid_rate=rate,
            sucsf_bid_amt=95_000_000,
            rl_openg_dt=utcnow() - timedelta(days=days_ago),
            raw_data={"prtcptCnum": participants},
        )
    )


def _seed_interval(db: Any, *, rate: Decimal = LWLT_RATE) -> None:
    start = Decimal("90")
    values = {
        column: start + Decimal(int(column[1:])) / Decimal("10")
        for column in WIN_INTERVAL_QUANTILE_COLUMNS
    }
    db.add(
        WinIntervalStat(
            scope="institution",
            institution_name=INSTITUTION,
            category=CATEGORY,
            lwlt_rate=rate,
            window_days=365,
            sample_count=40,
            rebuilt_at=utcnow(),
            **values,
        )
    )


def _seed_risk(db: Any, no: str) -> None:
    db.add(
        BidRiskFinding(
            bid_ntce_no=no,
            bid_ntce_ord="000",
            clause="delay_penalty",
            value="2.0",
            unit="per_mille_per_day",
            baseline="1.0",
            level="high",
            method="rule",
            rule_version=CURRENT_RISK_VERSION,
            created_at=utcnow(),
        )
    )


def test_contract_shape_and_json_serializable(api_client, isolated_db) -> None:
    from src.app.services.report.notice_facts import build_notice_report_facts

    bid = _seed_notice(isolated_db)
    _seed_result(isolated_db, no="R26RP00000002", institution=INSTITUTION, days_ago=30)
    _seed_result(isolated_db, no="R26RP00000003", institution=INSTITUTION, days_ago=60)
    _seed_result(isolated_db, no="R26RP00000004", institution=INSTITUTION, days_ago=90)
    _seed_risk(isolated_db, bid.bid_ntce_no)
    isolated_db.commit()

    facts = build_notice_report_facts(isolated_db, bid.id)

    assert facts["schema"] == "notice_report_facts.v1"
    assert set(facts) == CONTRACT_KEYS
    assert json.loads(json.dumps(facts, ensure_ascii=False))["schema"] == facts["schema"]
    assert facts["notice"]["bid_id"] == bid.id
    labels = [row["label"] for row in facts["notice"]["rows"]]
    assert "공고명" in labels
    assert "공고번호" in labels
    assert "낙찰하한가" in labels
    assert "업종제한" in labels
    assert facts["evaluation"]["lower_limit_rate_percent"] == pytest.approx(87.745)
    assert facts["risk"]["items"][0]["level"] == "high"
    # 지체상금률은 계약 조건 정보라 독소조항 표가 빈 이유를 따로 적습니다.
    assert "계약 조건 정보만" in facts["risk"].get("empty_notice", "")
    assert facts["prediction"]["predicted_rate_percent"] == pytest.approx(90.0)
    assert facts["prediction"]["ai_price"] == 90_000_000
    assert facts["prediction"]["model_name"] == FIXED_MODEL_NAME
    assert facts["prediction"]["interval_low_price"] == 85_000_000
    assert facts["prediction"]["interval_high_price"] == 95_000_000
    assert "prediction" not in facts["missing"]


def test_institution_without_results_returns_none_and_missing(api_client, isolated_db) -> None:
    from src.app.services.report.notice_facts import build_notice_report_facts

    bid = _seed_notice(isolated_db, no="R26RP00000010", institution="이력없는기관")
    isolated_db.commit()

    facts = build_notice_report_facts(isolated_db, bid.id)

    assert facts["institution_history"] is None
    assert "institution_history" in facts["missing"]
    assert facts["missing"]["institution_history"]


def test_competition_falls_back_to_category_scope(api_client, isolated_db) -> None:
    from src.app.services.report.notice_facts import build_notice_report_facts

    bid = _seed_notice(isolated_db, no="R26RP00000020")
    _seed_result(
        isolated_db,
        no="R26RP00000021",
        institution=INSTITUTION,
        days_ago=10,
        participants="4",
    )
    for index in range(10):
        _seed_result(
            isolated_db,
            no=f"R26RP000001{index:02d}",
            institution=OTHER_INSTITUTION,
            days_ago=20 + index,
            participants=str(3 + index),
        )
    isolated_db.commit()

    facts = build_notice_report_facts(isolated_db, bid.id)

    assert facts["competition"]["scope"] == "category"
    assert facts["competition"]["scope_name"] == CATEGORY
    assert len(facts["competition"]["participant_counts"]) >= 10
    assert facts["competition"]["participant_summary"]["n"] == len(
        facts["competition"]["participant_counts"]
    )


def test_distribution_has_19_ascending_quantiles(api_client, isolated_db) -> None:
    from src.app.services.report.notice_facts import build_notice_report_facts

    bid = _seed_notice(isolated_db, no="R26RP00000030")
    _seed_interval(isolated_db)
    isolated_db.commit()

    facts = build_notice_report_facts(isolated_db, bid.id)
    distribution = facts["distribution"]

    assert distribution is not None
    assert distribution["quantile_percentiles"] == list(range(5, 100, 5))
    assert len(distribution["quantile_rates_percent"]) == 19
    assert distribution["quantile_rates_percent"] == sorted(distribution["quantile_rates_percent"])
    assert distribution["scope"] == "institution"


def test_query_budget_under_limit(api_client, isolated_db) -> None:
    from src.app.services.report.notice_facts import build_notice_report_facts

    bid = _seed_notice(isolated_db, no="R26RP00000040")
    _seed_result(isolated_db, no="R26RP00000041", institution=INSTITUTION, days_ago=30)
    _seed_interval(isolated_db)
    _seed_risk(isolated_db, bid.bid_ntce_no)
    isolated_db.commit()

    statements: list[str] = []
    engine = isolated_db.get_bind()

    def _before_cursor_execute(conn, cursor, statement, parameters, context, executemany) -> None:
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", _before_cursor_execute)
    try:
        build_notice_report_facts(isolated_db, bid.id)
    finally:
        event.remove(engine, "before_cursor_execute", _before_cursor_execute)

    counted = [statement for statement in statements if "accounts_customuser" not in statement]
    assert len(counted) <= QUERY_BUDGET


def test_api_requires_login(isolated_db) -> None:
    bid = _seed_notice(isolated_db, no="R26RP00000050")
    isolated_db.commit()

    response = TestClient(app).get(f"/api/v1/reports/notices/{bid.id}/facts")

    assert response.status_code == 401


def test_api_returns_facts_for_logged_in_user(api_client, isolated_db) -> None:
    bid = _seed_notice(isolated_db, no="R26RP00000060")
    _seed_result(isolated_db, no="R26RP00000061", institution=INSTITUTION, days_ago=30)
    _seed_interval(isolated_db)
    isolated_db.commit()

    response = api_client.get(f"/api/v1/reports/notices/{bid.id}/facts")

    assert response.status_code == 200
    body = response.json()
    assert body["schema"] == "notice_report_facts.v1"
    assert set(body) == CONTRACT_KEYS
    assert body["notice"]["bid_id"] == bid.id
    assert body["prediction"]["predicted_rate_percent"] == pytest.approx(90.0)
