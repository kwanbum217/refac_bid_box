"""기초금액 적용 공백 시험: 예산금액 대체 안내와 기초금액 표 조회 실패.

정본: .orca/capsules/task_basis_amount_gap_tests_20261223/capsule.yaml
- 첫째 공백: src/app/api/v1/predictions.py 의 _BAND_PRICE_BUDGET_NOTICE.
  공개 기초금액이 단가이고 추정가격이 없으면 규모 구간을 예산금액으로 판정하고
  이 안내를 응답에 넣는다. 추정가격이 있으면 넣지 않는다. 두 경우를 API 응답으로 단언한다.
- 둘째 공백: src/app/services/basis_amounts.py 의 단건 조회, 묶음 조회,
  공고별 묶음 조회 세 함수는 SQLAlchemyError 를 잡아 예산금액으로 돌아간다.
  SQLite 시험 DB 에서 bid_basis_amounts 표를 지운 상태(OperationalError)로
  세 함수가 예외 없이 예산금액 결과를 내고, 같은 세션으로 다음 조회가 되는지 단언한다.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from sqlalchemy import text

from src.app.api.v1 import predictions
from src.app.core.timeutil import utcnow
from src.app.models.bids import BidAnnouncement
from src.app.services.basis_amounts import (
    attach_base_amount_resolutions,
    get_basis_amount,
    get_basis_amounts,
    resolve_base_amount,
)
from src.ml.model_registry import PredictionOutcome

PREDICT_URL = "/api/v1/predictions/predict-price"

# 예측 스텁 공통 설정
_STUB_OUTCOME = PredictionOutcome(
    predicted_rate=0.88,
    requested_model="test-model",
    actual_model="test-model",
    fallback_used=False,
    fallback_reason=None,
)
_STUB_MODEL = SimpleNamespace(get_display_name=lambda: "테스트 모델")


@pytest.fixture(autouse=True)
def _stub_prediction_models(monkeypatch):
    """예측 모델만 대역으로 바꾸고 규칙 판별·구간 경로는 실제 코드를 쓴다."""
    monkeypatch.setattr(
        "src.app.api.v1.predictions.predict_optimal_price_with_provenance",
        lambda *args, **kwargs: _STUB_OUTCOME,
    )
    monkeypatch.setattr(
        "src.app.api.v1.predictions.predict_interval",
        lambda *args, **kwargs: (80.0, 85.0, 0.9),
    )
    monkeypatch.setattr(
        "src.app.api.v1.predictions.ModelRegistry.get_model",
        lambda *args, **kwargs: _STUB_MODEL,
    )
    monkeypatch.setattr(predictions, "enforce_anonymous_api_quota", lambda *a, **k: None)


def _create_bid(
    db,
    *,
    notice_no: str,
    budget: int | str | None = 100_000_000,
    presmpt: int | None = 90_000_000,
    base_amount: int | None = None,
    bid_name: str = "기초금액 공백 시험 공고",
    method: str = "복수예가",
    raw_data: dict | None = None,
) -> BidAnnouncement:
    now = utcnow()
    raw: dict[str, object] = {"prearngPrceDcsnMthdNm": method}
    if budget is not None:
        raw["bdgtAmt"] = budget
    if raw_data:
        raw.update(raw_data)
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
        raw_data=raw,
    )
    db.add(bid)
    db.commit()
    db.refresh(bid)
    return bid


# --------------------------------------------------------------------------- #
# 1. 예산금액 대체 안내 (_BAND_PRICE_BUDGET_NOTICE) - API 응답으로 단언
# --------------------------------------------------------------------------- #

BUDGET_NOTICE_PHRASE = "공개 기초금액이 1단위 단가라 예산금액으로 규모 구간을 판정했습니다"
SUBSTITUTION_NOTICE_PHRASE = "예측 기준금액으로 규모 구간을 판정했습니다"


def test_budget_notice_when_unit_price_and_no_estimated_price(client, isolated_db) -> None:
    """
    공개 기초금액이 단가(비교 금액의 50% 미만)이고 추정가격이 없으면
    _BAND_PRICE_BUDGET_NOTICE 가 uncertainty_warning 에 포함된다.
    """
    # 공개 기초금액 40,000,000, 예산금액 100,000,000 -> 단가 기준 (40M < 50M)
    bid = _create_bid(
        isolated_db,
        notice_no="BUDGET-NOTICE-001",
        budget=100_000_000,
        presmpt=None,  # 추정가격 없음
        base_amount=40_000_000,  # 공개 기초금액 (단가)
    )
    # 기초금액 표에 공개 기초금액 저장
    from src.app.services.basis_amounts import BidBasisAmount as SvcBidBasisAmount

    row = SvcBidBasisAmount(
        bid_ntce_no=bid.bid_ntce_no,
        bid_ntce_ord=bid.bid_ntce_ord,
        category=bid.category,
        bssamt=40_000_000,
        collected_at=utcnow(),
    )
    isolated_db.add(row)
    isolated_db.commit()

    response = client.post(PREDICT_URL, json={"bid_id": bid.id, "user_price": "0"})

    assert response.status_code == 200, response.text
    data = response.json()
    warning = data.get("uncertainty_warning") or ""
    assert BUDGET_NOTICE_PHRASE in warning, f"예산금액 대체 안내가 누락됨: {warning}"
    # 단가 기준 플래그도 확인
    assert data.get("is_unit_price_basis") is True
    # 기준 금액 출처는 public_basis 여야 함
    assert data.get("base_amount_source") == "public_basis"


def test_no_budget_notice_when_estimated_price_exists(client, isolated_db) -> None:
    """
    공개 기초금액이 단가여도 추정가격이 있으면 _BAND_PRICE_BUDGET_NOTICE 가
    붙지 않고 _BAND_PRICE_SUBSTITUTION_NOTICE 도 붙지 않는다.
    """
    # 공개 기초금액 40,000,000, 예산금액 100,000,000 -> 단가 기준
    # 하지만 추정가격 90,000,000 이 있음
    bid = _create_bid(
        isolated_db,
        notice_no="BUDGET-NOTICE-002",
        budget=100_000_000,
        presmpt=90_000_000,  # 추정가격 있음
        base_amount=40_000_000,  # 공개 기초금액 (단가)
    )
    from src.app.services.basis_amounts import BidBasisAmount as SvcBidBasisAmount

    row = SvcBidBasisAmount(
        bid_ntce_no=bid.bid_ntce_no,
        bid_ntce_ord=bid.bid_ntce_ord,
        category=bid.category,
        bssamt=40_000_000,
        collected_at=utcnow(),
    )
    isolated_db.add(row)
    isolated_db.commit()

    response = client.post(PREDICT_URL, json={"bid_id": bid.id, "user_price": "0"})

    assert response.status_code == 200, response.text
    data = response.json()
    warning = data.get("uncertainty_warning") or ""
    assert BUDGET_NOTICE_PHRASE not in warning, f"예산금액 대체 안내가 잘못 포함됨: {warning}"
    assert SUBSTITUTION_NOTICE_PHRASE not in warning, f"대체 안내가 잘못 포함됨: {warning}"
    # 단가 기준 플래그는 여전히 True
    assert data.get("is_unit_price_basis") is True


def test_substitution_notice_when_not_unit_price_and_no_estimated_price(
    client, isolated_db
) -> None:
    """
    공개 기초금액이 단가가 아니고(비교 금액의 50% 이상) 추정가격이 없으면
    _BAND_PRICE_SUBSTITUTION_NOTICE 가 포함된다.
    """
    # 공개 기초금액 80,000,000, 예산금액 100,000,000 -> 단가 아님 (80M >= 50M)
    # 추정가격 없음
    bid = _create_bid(
        isolated_db,
        notice_no="BUDGET-NOTICE-003",
        budget=100_000_000,
        presmpt=None,
        base_amount=80_000_000,  # 공개 기초금액 (단가 아님)
    )
    from src.app.services.basis_amounts import BidBasisAmount as SvcBidBasisAmount

    row = SvcBidBasisAmount(
        bid_ntce_no=bid.bid_ntce_no,
        bid_ntce_ord=bid.bid_ntce_ord,
        category=bid.category,
        bssamt=80_000_000,
        collected_at=utcnow(),
    )
    isolated_db.add(row)
    isolated_db.commit()

    response = client.post(PREDICT_URL, json={"bid_id": bid.id, "user_price": "0"})

    assert response.status_code == 200, response.text
    data = response.json()
    warning = data.get("uncertainty_warning") or ""
    assert SUBSTITUTION_NOTICE_PHRASE in warning, f"대체 안내가 누락됨: {warning}"
    assert BUDGET_NOTICE_PHRASE not in warning, f"예산금액 대체 안내가 잘못 포함됨: {warning}"
    # 단가 기준 플래그는 False
    assert data.get("is_unit_price_basis") is False


# --------------------------------------------------------------------------- #
# 2. 기초금액 표 조회 실패 시 예산금액 폴백 및 세션 재사용
# --------------------------------------------------------------------------- #


def _drop_basis_table(db) -> None:
    """SQLite 에서 bid_basis_amounts 표를 지워 OperationalError 를 유발한다."""
    db.execute(text("DROP TABLE IF EXISTS bid_basis_amounts"))
    db.commit()


def test_get_basis_amount_fallback_on_missing_table(isolated_db) -> None:
    """
    get_basis_amount: bid_basis_amounts 표가 없으면 OperationalError 가 발생하지만
    함수는 예외 없이 None 을 돌려주고, 같은 세션으로 다음 조회가 된다.
    """
    bid = _create_bid(isolated_db, notice_no="FALLBACK-001", budget=100_000_000, presmpt=90_000_000)

    # 표가 있을 때 조회 (None 반환)
    result = get_basis_amount(isolated_db, bid.bid_ntce_no, bid.bid_ntce_ord, category=bid.category)
    assert result is None

    # 표 삭제
    _drop_basis_table(isolated_db)

    # 표가 없을 때 조회 - OperationalError 가 발생하지만 함수가 잡아서 None 반환
    result = get_basis_amount(isolated_db, bid.bid_ntce_no, bid.bid_ntce_ord, category=bid.category)
    assert result is None

    # 같은 세션으로 다른 쿼리(공고 조회)가 여전히 동작하는지 확인
    fetched = isolated_db.get(BidAnnouncement, bid.id)
    assert fetched is not None
    assert fetched.bid_ntce_no == "FALLBACK-001"


def test_get_basis_amounts_fallback_on_missing_table(isolated_db) -> None:
    """
    get_basis_amounts: bid_basis_amounts 표가 없으면 OperationalError 가 발생하지만
    함수는 예외 없이 빈 결과(dict of None) 를 돌려주고, 같은 세션으로 다음 조회가 된다.
    """
    bid1 = _create_bid(isolated_db, notice_no="FALLBACK-002", budget=100_000_000)
    bid2 = _create_bid(isolated_db, notice_no="FALLBACK-003", budget=200_000_000)

    # 표가 있을 때 묶음 조회
    result = get_basis_amounts(
        isolated_db,
        [(bid1.bid_ntce_no, bid1.bid_ntce_ord), (bid2.bid_ntce_no, bid2.bid_ntce_ord)],
        category="Servc",
    )
    assert all(v is None for v in result.values())

    # 표 삭제
    _drop_basis_table(isolated_db)

    # 표가 없을 때 묶음 조회 - OperationalError 가 발생하지만 함수가 잡아서 None dict 반환
    result = get_basis_amounts(
        isolated_db,
        [(bid1.bid_ntce_no, bid1.bid_ntce_ord), (bid2.bid_ntce_no, bid2.bid_ntce_ord)],
        category="Servc",
    )
    assert all(v is None for v in result.values())

    # 같은 세션으로 다른 쿼리가 여전히 동작하는지 확인
    fetched = isolated_db.get(BidAnnouncement, bid1.id)
    assert fetched is not None


def test_attach_base_amount_resolutions_fallback_on_missing_table(isolated_db) -> None:
    """
    attach_base_amount_resolutions (공고별 묶음 조회): bid_basis_amounts 표가 없으면
    OperationalError 가 발생하지만 함수는 예외 없이 예산금액 기준 BaseAmountResolution
    리스트를 돌려주고, 같은 세션으로 다음 조회가 된다.
    """
    bid1 = _create_bid(
        isolated_db, notice_no="FALLBACK-004", budget=100_000_000, presmpt=90_000_000
    )
    bid2 = _create_bid(
        isolated_db, notice_no="FALLBACK-005", budget=200_000_000, presmpt=180_000_000
    )

    # 표가 있을 때 조회
    resolutions = attach_base_amount_resolutions(isolated_db, [bid1, bid2])
    assert len(resolutions) == 2
    # 공개 기초금액이 없으므로 예산금액으로 폴백
    assert resolutions[0].source == "budget"
    assert resolutions[0].amount == 100_000_000
    assert resolutions[1].source == "budget"
    assert resolutions[1].amount == 200_000_000

    # 표 삭제
    _drop_basis_table(isolated_db)

    # 표가 없을 때 조회 - OperationalError 가 발생하지만 함수가 잡아서 예산금액 결과 반환
    resolutions = attach_base_amount_resolutions(isolated_db, [bid1, bid2])
    assert len(resolutions) == 2
    assert resolutions[0].source == "budget"
    assert resolutions[0].amount == 100_000_000
    assert resolutions[1].source == "budget"
    assert resolutions[1].amount == 200_000_000

    # 같은 세션으로 다른 쿼리가 여전히 동작하는지 확인
    fetched = isolated_db.get(BidAnnouncement, bid1.id)
    assert fetched is not None


def test_resolve_base_amount_fallback_on_missing_table(isolated_db) -> None:
    """
    resolve_base_amount: 공개 기초금액 조회 실패 시 예산금액으로 폴백하고
    세션이 계속 사용 가능한지 확인한다.
    """
    bid = _create_bid(
        isolated_db, notice_no="FALLBACK-006", budget=150_000_000, presmpt=120_000_000
    )

    # 결정 결과는 공고 객체에 저장되므로, 표가 있을 때의 조회는 다른 공고로 한다
    before_drop = _create_bid(
        isolated_db, notice_no="FALLBACK-006-A", budget=150_000_000, presmpt=120_000_000
    )
    resolution = resolve_base_amount(isolated_db, before_drop)
    assert resolution.source == "budget"
    assert resolution.amount == 150_000_000

    # 표 삭제
    _drop_basis_table(isolated_db)

    # 표가 없을 때 조회 - OperationalError 가 발생하지만 예산금액으로 폴백
    resolution = resolve_base_amount(isolated_db, bid)
    assert resolution.source == "budget"
    assert resolution.amount == 150_000_000

    # 같은 세션으로 다른 쿼리가 여전히 동작하는지 확인
    fetched = isolated_db.get(BidAnnouncement, bid.id)
    assert fetched is not None


def test_session_usable_after_multiple_fallbacks(isolated_db) -> None:
    """
    세 함수 모두 표 삭제 후 호출해도 세션이 손상되지 않고 계속 사용 가능한지 확인한다.
    """
    bid = _create_bid(isolated_db, notice_no="FALLBACK-007", budget=300_000_000)
    _drop_basis_table(isolated_db)

    # 세 함수 연속 호출
    r1 = get_basis_amount(isolated_db, bid.bid_ntce_no, bid.bid_ntce_ord)
    assert r1 is None

    r2 = get_basis_amounts(isolated_db, [(bid.bid_ntce_no, bid.bid_ntce_ord)])
    assert r2[(bid.bid_ntce_no, bid.bid_ntce_ord)] is None

    r3 = attach_base_amount_resolutions(isolated_db, [bid])
    assert r3[0].source == "budget"
    assert r3[0].amount == 300_000_000

    r4 = resolve_base_amount(isolated_db, bid)
    assert r4.source == "budget"
    assert r4.amount == 300_000_000

    # 최종적으로 세션이 살아있는지 확인
    fetched = isolated_db.get(BidAnnouncement, bid.id)
    assert fetched is not None
    # 새로운 공고도 추가 가능한지 확인
    new_bid = _create_bid(isolated_db, notice_no="FALLBACK-008", budget=400_000_000)
    assert new_bid.id is not None


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
