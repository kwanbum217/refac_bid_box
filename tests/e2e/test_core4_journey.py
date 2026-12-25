"""tests/e2e/test_core4_journey.py

4개 업종(근로자파견사업·경비업·건물위생관리업·직업소개사업) 공고의 핵심 사용자 여정을
실제 브라우저로 고정합니다.

여정: 목록에서 업종으로 공고 찾기 -> 상세에서 적격심사 판정 배지와 근거 확인 -> 추천가 표시.
선택자는 라벨·역할·문구 기반(get_by_role, get_by_label, get_by_text)만 씁니다.
"""

from __future__ import annotations

import re
from typing import Any

import pytest
from playwright.async_api import Page, expect

from src.app.models.bids import BidAnnouncement

pytestmark = pytest.mark.usefixtures("restore_e2e_bid_rows")

INDUSTRY_JOURNEYS = (
    pytest.param("dispatch", "근로자파견사업", "1172", id="dispatch"),
    pytest.param("security", "경비업", "1164", id="security"),
    pytest.param("sanitation", "건물위생관리업", "1162", id="sanitation"),
    pytest.param("job_placement", "직업소개사업", "5603", id="job_placement"),
)


async def _search_bid_in_list(
    page: Page, live_server_url: str, industry_label: str, bid: BidAnnouncement
) -> None:
    """목록에서 업종 체크박스와 적격심사 필터, 검색 버튼으로 공고 한 건을 찾습니다."""
    await page.goto(f"{live_server_url}/bids/")
    await page.get_by_label(industry_label).check()
    await page.get_by_label("적격심사").select_option(label="적격심사 전체")
    await page.get_by_role("button", name="검색", exact=True).click()
    await page.wait_for_load_state("networkidle")

    title = page.get_by_text(bid.bid_ntce_nm, exact=True)
    await expect(title).to_be_visible()
    await expect(page.get_by_text(f"{bid.bid_ntce_no}-{bid.bid_ntce_ord}")).to_be_visible()
    await expect(page.get_by_text("적격심사 분석", exact=True).first).to_be_visible()


async def _open_detail_and_check_qualification_verdict(
    page: Page, bid: BidAnnouncement, industry_label: str, license_code: str
) -> None:
    """목록 행을 눌러 상세로 이동한 뒤 AI 입찰 전략 탭에서 적격심사 판정과 근거를 확인합니다."""
    await page.get_by_text(bid.bid_ntce_nm, exact=True).click()
    await page.wait_for_url(re.compile(rf"/bids/{bid.id}/?$"))

    await expect(page.get_by_role("heading", name=bid.bid_ntce_nm)).to_be_visible()
    await expect(page.get_by_text("적격심사", exact=True).first).to_be_visible()

    await page.get_by_role("tab", name="AI 입찰 전략").click()
    await expect(page.get_by_role("heading", name="01 참가자격")).to_be_visible()
    await expect(
        page.get_by_text(re.compile(r"면허·지역 충족 · 나라장터 근거 \d+건"))
    ).to_be_visible(timeout=15000)
    await expect(page.get_by_text("면허·지역 충족", exact=True).first).to_be_visible()

    evidence_toggle = page.get_by_role("button", name=re.compile(r"^근거 \d+건 보기$")).first
    await expect(evidence_toggle).to_be_visible()
    await expect(evidence_toggle).to_have_attribute("aria-expanded", "false")
    await evidence_toggle.click()
    await expect(
        page.get_by_text(f"나라장터 면허 제한 · {industry_label}/{license_code}")
    ).to_be_visible()


async def _recalculate_and_check_recommended_price(page: Page) -> None:
    """낙찰예상금액 탭에서 다시 계산을 누르면 AI 예측가와 내 조건 추천가가 표시됩니다."""
    await page.get_by_role("tab", name="낙찰예상금액").click()
    await page.get_by_role("button", name="점수 반영해 다시 계산").click()
    await expect(page.locator("#prediction-result")).to_be_visible(timeout=30000)

    await expect(page.locator("#res-optimal-price")).to_contain_text("₩")
    await expect(page.get_by_text("내 조건 추천 투찰가")).to_be_visible()
    await expect(page.locator("#res-member-price")).to_contain_text("₩")


@pytest.mark.e2e
@pytest.mark.parametrize(("industry_key", "industry_label", "license_code"), INDUSTRY_JOURNEYS)
async def test_core4_journey_find_detail_verdict_recommended_price(
    authenticated_page: Page,
    live_server_url: str,
    core4_journey_bids: dict[str, BidAnnouncement],
    industry_key: str,
    industry_label: str,
    license_code: str,
) -> None:
    """업종 공고를 목록에서 찾고 상세 판정·근거를 확인한 뒤 추천가까지 도달하는지 검증합니다."""
    bid = core4_journey_bids[industry_key]

    await _search_bid_in_list(authenticated_page, live_server_url, industry_label, bid)
    for other_key, other_bid in core4_journey_bids.items():
        if other_key == industry_key:
            continue
        await expect(
            authenticated_page.get_by_text(other_bid.bid_ntce_nm, exact=True)
        ).to_have_count(0)

    await _open_detail_and_check_qualification_verdict(
        authenticated_page, bid, industry_label, license_code
    )
    await _recalculate_and_check_recommended_price(authenticated_page)


def test_core4_journey_seed_restores_state_after_teardown(
    e2e_db_session: Any, e2e_test_user: dict[str, Any]
) -> None:
    """시드 종료 뒤 공고·면허 제한·회원 자격 원자료가 시드 이전 상태로 복구되는지 검증합니다."""
    from src.app.models.bid_restrictions import BidAnnouncementLicenseLimit
    from src.app.models.company_profiles import AccountQualificationFact
    from src.app.models.copilot import AccountHeldLicense
    from tests.e2e.conftest import CORE4_JOURNEY_INDUSTRIES, core4_journey_seed

    user_id = e2e_test_user["id"]
    bid_nos = [f"E2E-CORE4-{code}" for _key, _label, code in CORE4_JOURNEY_INDUSTRIES]
    try:
        e2e_db_session.add(
            AccountHeldLicense(user_id=user_id, license_code="0001", license_name="기존 보유 면허")
        )
        e2e_db_session.add(AccountQualificationFact(user_id=user_id, credit_grade="A0"))
        e2e_db_session.commit()

        with core4_journey_seed(e2e_db_session, user_id) as bids:
            assert len(bids) == 4
            assert e2e_db_session.query(AccountHeldLicense).filter_by(user_id=user_id).count() == 4
            assert (
                e2e_db_session.query(BidAnnouncement)
                .filter(BidAnnouncement.bid_ntce_no.in_(bid_nos))
                .count()
                == 4
            )
            assert (
                e2e_db_session.query(BidAnnouncementLicenseLimit)
                .filter(BidAnnouncementLicenseLimit.bid_ntce_no.in_(bid_nos))
                .count()
                == 4
            )

        e2e_db_session.expire_all()
        assert (
            e2e_db_session.query(BidAnnouncement)
            .filter(BidAnnouncement.bid_ntce_no.in_(bid_nos))
            .count()
            == 0
        )
        assert (
            e2e_db_session.query(BidAnnouncementLicenseLimit)
            .filter(BidAnnouncementLicenseLimit.bid_ntce_no.in_(bid_nos))
            .count()
            == 0
        )
        licenses = e2e_db_session.query(AccountHeldLicense).filter_by(user_id=user_id).all()
        assert [(row.license_code, row.license_name) for row in licenses] == [
            ("0001", "기존 보유 면허")
        ]
        facts = e2e_db_session.query(AccountQualificationFact).filter_by(user_id=user_id).one()
        assert facts.credit_grade == "A0"
    finally:
        e2e_db_session.rollback()
        e2e_db_session.query(AccountHeldLicense).filter_by(user_id=user_id).delete()
        e2e_db_session.query(AccountQualificationFact).filter_by(user_id=user_id).delete()
        e2e_db_session.commit()
