"""공개 기초금액 사용·단가 기준 안내·낙찰하한 강조 브라우저 여정 시험.

정본: .orca/capsules/task_basis_amount_usage_20261223/capsule.yaml
- 실제 브라우저(authenticated_page)와 격리 SQLite, 공고 상세·목록·보고서 화면을 쓴다.
- 공개 기초금액이 예산금액의 50% 미만이면 목록·상세·보고서·예측 금액 옆에
  "1단위 단가 기준이며 총사업비가 아닙니다"과 예산금액을 함께 보여 준다.
- 낙찰하한 강조 상자는 예측가가 실제로 올라간 경우에만 보이고,
  구간만 바뀐 경우에는 작은 보통 글씨 안내만 보인다.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from playwright.async_api import Page, Route, expect
from sqlalchemy.orm import Session

from src.app.core.timeutil import utcnow
from src.app.models.basis_amounts import BidBasisAmount
from src.app.models.bid_restrictions import BidAnnouncementLicenseLimit
from src.app.models.bids import BidAnnouncement

UNIT_NOTICE_FRAGMENT = "1단위 단가 기준이며 총사업비가 아닙니다"
pytestmark = pytest.mark.usefixtures("restore_e2e_bid_rows")

INTERVAL_NOTICE = "모델 예측 범위의 아래쪽을 공고 낙찰하한율 89.995%에 맞췄습니다."


def _seed_basis_bid(
    session: Session,
    *,
    notice_no: str,
    budget: int,
    basis_amount: int,
    lwlt_rate: str = "87.745",
    method_code: str = "낙030022",
) -> BidAnnouncement:
    session.query(BidBasisAmount).filter_by(bid_ntce_no=notice_no).delete()
    session.query(BidAnnouncementLicenseLimit).filter_by(bid_ntce_no=notice_no).delete()
    session.query(BidAnnouncement).filter_by(bid_ntce_no=notice_no).delete()
    now = utcnow()
    bid = BidAnnouncement(
        bid_ntce_no=notice_no,
        bid_ntce_ord="000",
        bid_ntce_nm=f"공개 기초금액 여정 시험 공고 {notice_no}",
        dminstt_nm="테스트 수요기관",
        ntce_instt_nm="테스트 공고기관",
        category="Servc",
        presmpt_prce=budget,
        base_amount=budget,
        bid_ntce_dt=now,
        bid_clse_dt=now + timedelta(days=5),
        openg_dt=now + timedelta(days=5, hours=1),
        collected_at=now,
        raw_data={
            "prearngPrceDcsnMthdNm": "복수예가",
            "bdgtAmt": budget,
            "sucsfbidMthdNm": "제한적최저가(낙찰하한율)-제한적최저가(낙찰하한율)",
            "sucsfbidMthdCd": method_code,
            "sucsfbidLwltRate": lwlt_rate,
            "srvceDivNm": "일반용역",
            "totPrdprcNum": "12",
            "drwtPrdprcNum": "3",
        },
    )
    session.add(bid)
    session.commit()
    session.refresh(bid)
    session.add(
        BidBasisAmount(
            bid_ntce_no=notice_no,
            bid_ntce_ord="000",
            category="Servc",
            bssamt=basis_amount,
            collected_at=now,
        )
    )
    session.add(
        BidAnnouncementLicenseLimit(
            bid_ntce_no=notice_no,
            bid_ntce_ord="000",
            lmt_grp_no="1",
            lmt_sno="1",
            lcns_lmt_nm="근로자파견사업/1172",
            collected_at=now,
        )
    )
    session.commit()
    return bid


async def _open_price_tab(page: Page) -> None:
    await page.get_by_role("tab", name="낙찰예상금액").click()


@pytest.mark.e2e
async def test_unit_price_public_basis_warns_in_list_detail_report(
    authenticated_page: Page,
    live_server_url: str,
    e2e_db_session: Session,
) -> None:
    notice_no = "R26BK01911625"
    bid = _seed_basis_bid(
        e2e_db_session,
        notice_no=notice_no,
        budget=119_920_000,
        basis_amount=788,
    )
    bid_id = bid.id
    try:
        await authenticated_page.goto(f"{live_server_url}/bids/?q={notice_no}")
        bid_cell = authenticated_page.locator("tbody tr").first
        await expect(bid_cell).to_contain_text("₩788")
        await expect(bid_cell).to_contain_text("기초금액")
        await expect(bid_cell).to_contain_text(UNIT_NOTICE_FRAGMENT)
        await expect(bid_cell).to_contain_text("예산금액 119,920,000원")

        await authenticated_page.goto(f"{live_server_url}/bids/{bid_id}/")
        unit_notice = authenticated_page.locator("#bid-base-unit-price-notice")
        await expect(unit_notice).to_be_visible()
        await expect(unit_notice).to_contain_text(UNIT_NOTICE_FRAGMENT)
        await expect(unit_notice).to_contain_text("예산금액 119,920,000원")
        await expect(authenticated_page.locator("body")).to_contain_text("기초금액")

        await authenticated_page.goto(f"{live_server_url}/bids/{bid_id}/report")
        report_body = authenticated_page.locator("body")
        await expect(report_body).to_contain_text("기초금액")
        await expect(report_body).to_contain_text(UNIT_NOTICE_FRAGMENT)
        await expect(report_body).to_contain_text("119,920,000")
    finally:
        e2e_db_session.query(BidBasisAmount).filter_by(bid_ntce_no=notice_no).delete()
        e2e_db_session.query(BidAnnouncementLicenseLimit).filter_by(bid_ntce_no=notice_no).delete()
        e2e_db_session.query(BidAnnouncement).filter_by(bid_ntce_no=notice_no).delete()
        e2e_db_session.commit()


@pytest.mark.e2e
async def test_interval_only_notice_is_small_and_public_basis_label_is_used(
    authenticated_page: Page,
    live_server_url: str,
    e2e_db_session: Session,
    core4_journey_bids: dict[str, BidAnnouncement],
) -> None:
    bid = core4_journey_bids["dispatch"]
    notice_no = bid.bid_ntce_no
    bid_id = bid.id
    e2e_db_session.query(BidBasisAmount).filter_by(bid_ntce_no=notice_no).delete()
    e2e_db_session.add(
        BidBasisAmount(
            bid_ntce_no=notice_no,
            bid_ntce_ord=bid.bid_ntce_ord,
            category="Servc",
            bssamt=380_000_000,
            collected_at=utcnow(),
        )
    )
    e2e_db_session.commit()

    async def _add_interval_only(route: Route) -> None:
        payload = route.request.post_data_json or {}
        if not payload.get("with_prediction"):
            await route.continue_()
            return
        response = await route.fetch()
        body = await response.json()
        prediction = body.get("prediction")
        if isinstance(prediction, dict):
            prediction["predicted_rate"] = 89.995
            prediction["optimal_price"] = 341_981_000
            prediction["predicted_rate_low"] = 87.745
            prediction["predicted_price_low"] = 333_431_000
            prediction["predicted_rate_high"] = 92.0
            prediction["predicted_price_high"] = 349_600_000
            prediction["floor_applied"] = True
            prediction["floor_rate"] = 89.995
            prediction["floor_notice"] = None
            prediction["floor_interval_notice"] = INTERVAL_NOTICE
            prediction["floor_price_raised"] = False
            prediction["base_amount"] = 380_000_000
            prediction["base_amount_source"] = "public_basis"
            prediction["base_amount_is_public_basis"] = True
            prediction["base_amount_notice"] = None
            prediction["is_unit_price_basis"] = False
            prediction["unit_price_notice"] = None
            prediction["comparison_amount"] = None
            prediction["floor_miss_risk"] = {
                "risk_percent": 1.2,
                "risk_reduced_amount": 342_000_000,
                "risk_reduced_risk_percent": 0.5,
                "target_risk_percent": 0.0,
                "reference_amount": 380_000_000,
                "reference_amount_source": "public_basis",
                "reference_amount_is_public_basis": True,
                "predicted_rate_percent": 89.995,
                "risk_reduced_rate_percent": 90.0,
                "is_unit_price_basis": False,
                "comparison_amount": None,
                "comparison_source": None,
                "unit_price_notice": None,
                "basis": "기준 금액 대비 비율",
                "notice": "",
                "amounts_hidden": False,
            }
        await route.fulfill(response=response, json=body)

    await authenticated_page.route("**/api/v1/evaluations/recommend", _add_interval_only)
    try:
        await authenticated_page.goto(f"{live_server_url}/bids/{bid_id}/")
        await _open_price_tab(authenticated_page)
        await authenticated_page.locator("#btn-recalculate").click()

        await expect(authenticated_page.locator("#prediction-result")).to_be_visible(timeout=10000)
        await expect(authenticated_page.locator("#res-floor-notice")).to_be_hidden()
        interval = authenticated_page.locator("#res-floor-interval-notice")
        await expect(interval).to_be_visible()
        await expect(interval).to_contain_text(INTERVAL_NOTICE)
        await expect(authenticated_page.locator("#res-base-label")).to_have_text("기초금액")
        await expect(authenticated_page.locator("#res-base-notice")).to_be_hidden()
        await expect(authenticated_page.locator("#res-floor-miss-risk-premise")).to_contain_text(
            "나라장터에 공개된 금액이며"
        )
    finally:
        e2e_db_session.query(BidBasisAmount).filter_by(bid_ntce_no=notice_no).delete()
        e2e_db_session.commit()


@pytest.mark.e2e
async def test_unit_price_prediction_shows_warning_and_budget_beside_amount(
    authenticated_page: Page,
    live_server_url: str,
    e2e_db_session: Session,
) -> None:
    notice_no = "E2E-BASIS-UNIT-PRED-001"
    bid = _seed_basis_bid(
        e2e_db_session,
        notice_no=notice_no,
        budget=119_920_000,
        basis_amount=788,
    )
    bid_id = bid.id
    unit_notice = (
        "공개 기초금액 788원은 예산금액 119,920,000원의 50% 미만입니다. "
        "1단위 단가 기준이며 총사업비가 아닙니다."
    )

    async def _add_unit_prediction(route: Route) -> None:
        payload = route.request.post_data_json or {}
        if not payload.get("with_prediction"):
            await route.continue_()
            return
        response = await route.fetch()
        body = await response.json()
        prediction = body.get("prediction")
        if isinstance(prediction, dict):
            prediction["predicted_rate"] = 90.0
            prediction["optimal_price"] = 710
            prediction["floor_applied"] = False
            prediction["floor_rate"] = None
            prediction["floor_notice"] = None
            prediction["floor_interval_notice"] = None
            prediction["floor_price_raised"] = False
            prediction["base_amount"] = 788
            prediction["base_amount_source"] = "public_basis"
            prediction["base_amount_is_public_basis"] = True
            prediction["base_amount_notice"] = None
            prediction["is_unit_price_basis"] = True
            prediction["comparison_amount"] = 119_920_000
            prediction["comparison_source"] = "budget"
            prediction["unit_price_notice"] = unit_notice
        await route.fulfill(response=response, json=body)

    await authenticated_page.route("**/api/v1/evaluations/recommend", _add_unit_prediction)
    try:
        await authenticated_page.goto(f"{live_server_url}/bids/{bid_id}/")
        await _open_price_tab(authenticated_page)
        await authenticated_page.locator("#btn-recalculate").click()

        await expect(authenticated_page.locator("#prediction-result")).to_be_visible(timeout=10000)
        await expect(authenticated_page.locator("#res-restricted-base-label")).to_have_text(
            "기초금액"
        )
        base_notice = authenticated_page.locator("#res-restricted-base-notice")
        await expect(base_notice).to_be_visible()
        await expect(base_notice).to_contain_text(UNIT_NOTICE_FRAGMENT)
        await expect(base_notice).to_contain_text("예산금액 119,920,000원")
    finally:
        e2e_db_session.query(BidBasisAmount).filter_by(bid_ntce_no=notice_no).delete()
        e2e_db_session.query(BidAnnouncementLicenseLimit).filter_by(bid_ntce_no=notice_no).delete()
        e2e_db_session.query(BidAnnouncement).filter_by(bid_ntce_no=notice_no).delete()
        e2e_db_session.commit()
