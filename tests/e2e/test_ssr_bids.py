"""tests/e2e/test_ssr_bids.py

SSR 브라우저 E2E 공고 목록 및 상세 화면 검증 테스트.
- 공고 목록 검색어(q) 필터링 검증
- 공고 목록 카테고리(cat) 필터링 검증
- 공고 목록 정렬(sort) 및 지역(region) 필터링 검증
- 공고 목록 페이지네이션(이전/다음) 인터랙션 검증
- 공고 상세 화면 진입 및 AI 최적 투찰가 예측 폼 비동기 호출 및 결과 렌더링 검증
- 기초금액 미공개 공고 진입 시 예측 불가 배지 및 버튼 비활성화 검증
"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest
from playwright.async_api import Page, Route, expect
from sqlalchemy.orm import Session

from src.app.core.timeutil import utcnow
from src.app.models.bid_restrictions import (
    BidAnnouncementLicenseLimit,
    BidAnnouncementParticipationRegion,
)
from src.app.models.bids import BidAnnouncement
from src.app.models.company_profiles import AccountQualificationFact

pytestmark = pytest.mark.usefixtures("restore_e2e_bid_rows")


@pytest.fixture
def seeded_announcements(e2e_db_session: Session) -> list[BidAnnouncement]:
    """공고 목록 및 상세 테스트용 다채로운 공고 데이터를 격리 DB에 시딩합니다."""
    now = utcnow()
    items: list[BidAnnouncement] = []

    # 1. 건설 공고 (서울)
    b1 = BidAnnouncement(
        bid_ntce_no="20260901-CNST-01",
        bid_ntce_ord="00",
        bid_ntce_nm="서울 도심 도로 포장 개선 공사",
        dminstt_nm="서울특별시 도로교통본부",
        ntce_instt_nm="서울특별시",
        category="Cnstwk",
        presmpt_prce=1_200_000_000,
        base_amount=1_180_000_000,
        bid_ntce_dt=now - timedelta(days=2),
        bid_clse_dt=now + timedelta(days=5),
        openg_dt=now + timedelta(days=5, hours=1),
        collected_at=now,
        raw_data={"prearngPrceDcsnMthdNm": "복수예가", "bdgtAmt": 1_180_000_000},
    )
    # 2. 용역 공고 (경기)
    b2 = BidAnnouncement(
        bid_ntce_no="20260901-SERVC-01",
        bid_ntce_ord="00",
        bid_ntce_nm="차세대 인공지능 빅데이터 분석 플랫폼 구축 용역",
        dminstt_nm="경기도청 정보기획관",
        ntce_instt_nm="경기도",
        category="Servc",
        presmpt_prce=450_000_000,
        base_amount=440_000_000,
        bid_ntce_dt=now - timedelta(days=1),
        bid_clse_dt=now + timedelta(days=6),
        openg_dt=now + timedelta(days=6, hours=1),
        collected_at=now,
        raw_data={"prearngPrceDcsnMthdNm": "복수예가", "bdgtAmt": 440_000_000},
    )
    # 3. 물품 공고 (대전)
    b3 = BidAnnouncement(
        bid_ntce_no="20260901-THNG-01",
        bid_ntce_ord="00",
        bid_ntce_nm="업무용 고성능 GPU 서버 및 AI 워크스테이션 구매",
        dminstt_nm="한국과학기술정보연구원",
        ntce_instt_nm="조달청 본청",
        category="Thng",
        presmpt_prce=85_000_000,
        base_amount=83_000_000,
        bid_ntce_dt=now,
        bid_clse_dt=now + timedelta(days=7),
        openg_dt=now + timedelta(days=7, hours=1),
        collected_at=now,
        raw_data={"prearngPrceDcsnMthdNm": "복수예가", "bdgtAmt": 83_000_000},
    )
    # 4. 기초금액 미공개 공고
    b4 = BidAnnouncement(
        bid_ntce_no="20260901-NOAMT-01",
        bid_ntce_ord="00",
        bid_ntce_nm="공공데이터 개방 기획 정책 연구과제",
        dminstt_nm="행정안전부 디지털정부국",
        ntce_instt_nm="행정안전부",
        category="Servc",
        presmpt_prce=None,
        base_amount=None,
        bid_ntce_dt=now,
        bid_clse_dt=now + timedelta(days=10),
        openg_dt=now + timedelta(days=10, hours=1),
        collected_at=now,
        raw_data={"prearngPrceDcsnMthdNm": "비예가"},
    )
    items.extend([b1, b2, b3, b4])

    # 5. 페이지네이션 검증을 위한 추가 22건 (총 26건 -> 20건 초과로 2페이지 생성)
    for i in range(1, 23):
        items.append(
            BidAnnouncement(
                bid_ntce_no=f"20260901-PAGE-{i:03d}",
                bid_ntce_ord="00",
                bid_ntce_nm=f"페이지네이션 테스트용 시설관리 공고 {i:02d}호",
                dminstt_nm="한국시설안전공단",
                ntce_instt_nm="조달청",
                category="Cnstwk",
                presmpt_prce=10_000_000 + i * 1_000_000,
                base_amount=10_000_000 + i * 1_000_000,
                bid_ntce_dt=now - timedelta(hours=i),
                bid_clse_dt=now + timedelta(days=3),
                openg_dt=now + timedelta(days=3, hours=1),
                collected_at=now,
                raw_data={"prearngPrceDcsnMthdNm": "복수예가"},
            )
        )

    for item in items:
        existing = (
            e2e_db_session.query(BidAnnouncement)
            .filter_by(bid_ntce_no=item.bid_ntce_no, bid_ntce_ord=item.bid_ntce_ord)
            .first()
        )
        if existing:
            e2e_db_session.delete(existing)
        # 세션 스코프 격리 DB 라 이전 시험의 제한 행이 남아 유니크 충돌이 날 수 있다.
        e2e_db_session.query(BidAnnouncementLicenseLimit).filter_by(
            bid_ntce_no=item.bid_ntce_no, bid_ntce_ord=item.bid_ntce_ord
        ).delete()
        e2e_db_session.query(BidAnnouncementParticipationRegion).filter_by(
            bid_ntce_no=item.bid_ntce_no, bid_ntce_ord=item.bid_ntce_ord
        ).delete()
    e2e_db_session.commit()

    e2e_db_session.add_all(items)
    e2e_db_session.commit()
    for item in items:
        e2e_db_session.refresh(item)

    # 목록 기본 조건이 4개 업종 합집합이므로 시드 공고에 면허제한 행을 심는다.
    for item in items:
        e2e_db_session.add(
            BidAnnouncementLicenseLimit(
                bid_ntce_no=item.bid_ntce_no,
                bid_ntce_ord=item.bid_ntce_ord,
                lmt_grp_no="1",
                lmt_sno="1",
                lcns_lmt_nm="근로자파견사업/1172",
                collected_at=now,
            )
        )
    # 지역 제한 시험: 서울 공고에만 참가가능지역 행을 심고, 나머지는 행이 없어
    # 지역을 고르면 결과에서 빠진다.
    e2e_db_session.add(
        BidAnnouncementParticipationRegion(
            bid_ntce_no="20260901-CNST-01",
            bid_ntce_ord="00",
            lmt_sno="1",
            prtcpt_psbl_rgn_nm="서울특별시",
            collected_at=now,
        )
    )
    e2e_db_session.commit()
    return items


@pytest.mark.e2e
async def test_ssr_bids_list_search(
    authenticated_page: Page,
    live_server_url: str,
    seeded_announcements: list[BidAnnouncement],
) -> None:
    """공고 목록에서 검색어(q)를 입력하고 필터링된 결과가 노출되는지 검증합니다."""
    await authenticated_page.goto(f"{live_server_url}/bids/")
    await expect(authenticated_page.locator("h1")).to_contain_text("공고 탐색")

    # 검색창 입력 및 제출
    search_input = authenticated_page.locator('input[name="q"]').first
    await search_input.fill("GPU 서버")
    await authenticated_page.locator('button[type="submit"]:has-text("검색")').click()

    await authenticated_page.wait_for_load_state("networkidle")

    # 검색 결과 확인
    await expect(authenticated_page.locator("body")).to_contain_text(
        "업무용 고성능 GPU 서버 및 AI 워크스테이션 구매"
    )
    # 검색어에 해당하지 않는 공고 미노출 확인
    await expect(authenticated_page.locator("body")).not_to_contain_text(
        "서울 도심 도로 포장 개선 공사"
    )


@pytest.mark.e2e
async def test_ssr_bids_list_category_filter(
    authenticated_page: Page,
    live_server_url: str,
    seeded_announcements: list[BidAnnouncement],
) -> None:
    """카테고리(cat) 드롭다운 필터 선택 시 해당 분야 공고만 표시되는지 검증합니다."""
    await authenticated_page.goto(f"{live_server_url}/bids/?cat=Servc")
    await authenticated_page.wait_for_load_state("networkidle")

    # 용역 공고 표시 확인
    await expect(authenticated_page.locator("body")).to_contain_text(
        "차세대 인공지능 빅데이터 분석 플랫폼 구축 용역"
    )
    # 물품 공고 미표시 확인
    await expect(authenticated_page.locator("body")).not_to_contain_text(
        "업무용 고성능 GPU 서버 및 AI 워크스테이션 구매"
    )


@pytest.mark.e2e
async def test_ssr_bids_list_sort_and_region(
    authenticated_page: Page,
    live_server_url: str,
    seeded_announcements: list[BidAnnouncement],
) -> None:
    """정렬(sort) 및 지역 제한(region) 파라미터가 적용된 공고 조회를 검증합니다."""
    await authenticated_page.goto(f"{live_server_url}/bids/?sort=amount&region=seoul")
    await authenticated_page.wait_for_load_state("networkidle")

    # 참가가능지역에 서울이 포함된 공고 표시 확인
    await expect(authenticated_page.locator("body")).to_contain_text(
        "서울 도심 도로 포장 개선 공사"
    )
    # 참가가능지역 행이 없는 공고는 지역을 고르면 빠진다.
    await expect(authenticated_page.locator("body")).not_to_contain_text(
        "페이지네이션 테스트용 시설관리 공고 01호"
    )


@pytest.mark.e2e
async def test_ssr_bids_list_pagination(
    authenticated_page: Page,
    live_server_url: str,
    seeded_announcements: list[BidAnnouncement],
) -> None:
    """20건을 초과하는 공고 목록에서 '다음' 버튼 클릭 시 2페이지로 정상 이동함을 검증합니다."""
    await authenticated_page.goto(f"{live_server_url}/bids/")
    await authenticated_page.wait_for_load_state("networkidle")

    # 페이지네이션 바 확인 및 '다음' 링크 클릭
    next_btn = authenticated_page.locator('a.pagination-btn:has-text("다음")').first
    await expect(next_btn).to_be_visible()
    await next_btn.click()

    await authenticated_page.wait_for_load_state("networkidle")

    # URL 및 페이지 번호 뱃지 검증
    assert "page=2" in authenticated_page.url
    await expect(authenticated_page.locator("body")).to_contain_text("2 페이지")


def _seed_recommend_bid(session: Session) -> BidAnnouncement:
    """조달청 시설분야용역 적격심사 공고. 상세 진입만으로 세 금액이 계산된다."""
    bid = BidAnnouncement(
        bid_ntce_no="E2E-RECOMMEND-001",
        bid_ntce_ord="00",
        bid_ntce_nm="E2E 투찰가 추천 시험 공고",
        dminstt_nm="테스트 수요기관",
        ntce_instt_nm="테스트 공고기관",
        category="Servc",
        presmpt_prce=400_000_000,
        base_amount=400_000_000,
        bid_ntce_dt=utcnow(),
        bid_clse_dt=utcnow() + timedelta(days=7),
        openg_dt=utcnow() + timedelta(days=7, hours=1),
        collected_at=utcnow(),
        raw_data={
            "prearngPrceDcsnMthdNm": "복수예가",
            "sucsfbidMthdNm": "시설분야용역 적격심사 추정가격 5억원 미만",
            "sucsfbidLwltRate": "89.995",
            "srvceDivNm": "일반용역",
            "totPrdprcNum": "12",
            "drwtPrdprcNum": "3",
        },
    )
    session.add(bid)
    session.commit()
    session.refresh(bid)
    return bid


async def _open_price_tab(page: Page) -> None:
    """상세 탭에서 낙찰예상금액 패널을 엽니다(설계 5.6 기본 탭은 공고 정보)."""
    await page.get_by_role("tab", name="낙찰예상금액").click()


@pytest.mark.e2e
async def test_ssr_bid_detail_three_amounts_autofilled(
    authenticated_page: Page,
    live_server_url: str,
    e2e_db_session: Session,
    e2e_test_user: dict,
) -> None:
    """[점수 반영해 다시 계산]을 누르면 회원 정량 원자료가 반영된 최저가·AI 예측가·최상가가 채워짐을 검증합니다."""
    bid = _seed_recommend_bid(e2e_db_session)
    user_id = e2e_test_user["id"]
    prior_facts = [
        {
            column.name: getattr(row, column.name)
            for column in AccountQualificationFact.__table__.columns
        }
        for row in e2e_db_session.query(AccountQualificationFact).filter_by(user_id=user_id).all()
    ]
    try:
        facts = e2e_db_session.query(AccountQualificationFact).filter_by(user_id=user_id).first()
        if facts is None:
            facts = AccountQualificationFact(user_id=user_id)
            e2e_db_session.add(facts)
        facts.credit_grade = "BBB+"
        e2e_db_session.commit()

        await authenticated_page.goto(f"{live_server_url}/bids/{bid.id}/")
        await _open_price_tab(authenticated_page)

        # 진입만으로는 계산하지 않고, 재계산 버튼을 눌러야 세 금액 카드가 채워진다.
        await expect(authenticated_page.locator("#btn-predict")).to_have_count(0)
        await expect(authenticated_page.locator("#prediction-result")).to_be_hidden()
        await authenticated_page.locator("#btn-recalculate").click()
        await expect(authenticated_page.locator("#prediction-result")).to_be_visible(timeout=10000)

        for element_id in ("#res-min-price", "#res-optimal-price", "#res-max-price"):
            amount = authenticated_page.locator(element_id)
            await expect(amount).to_be_visible()
            text = (await amount.text_content()) or ""
            assert "₩" in text, f"{element_id} 금액이 채워지지 않음: {text}"
    finally:
        e2e_db_session.rollback()
        e2e_db_session.query(AccountQualificationFact).filter_by(user_id=user_id).delete()
        if prior_facts:
            e2e_db_session.add_all(AccountQualificationFact(**row) for row in prior_facts)
        e2e_db_session.commit()


@pytest.mark.e2e
async def test_ssr_bid_detail_unsupported_category_notice(
    authenticated_page: Page,
    live_server_url: str,
    seeded_announcements: list[BidAnnouncement],
) -> None:
    """전용 모델이 없는 분야(공사)는 추천 UI 대신 안내를 보여 줌을 검증합니다."""
    cnstwk_bid = next(
        bid
        for bid in seeded_announcements
        if bid.category == "Cnstwk" and bid.base_amount is not None
    )

    await authenticated_page.goto(f"{live_server_url}/bids/{cnstwk_bid.id}/")
    await _open_price_tab(authenticated_page)

    notice = authenticated_page.locator("#recommend-unsupported")
    await expect(notice).to_be_visible(timeout=10000)
    await expect(notice).to_contain_text("검증된 예측 모델이 없어")
    await expect(authenticated_page.locator("#prediction-result")).to_have_count(0)


@pytest.mark.e2e
async def test_ssr_bid_detail_no_amount_shows_blocked_guidance(
    authenticated_page: Page,
    live_server_url: str,
    seeded_announcements: list[BidAnnouncement],
) -> None:
    """기초금액/예정가격이 모두 없는 공고는 계산이 차단되고 사유가 표시됨을 검증합니다."""
    no_amt_bid = next(
        b for b in seeded_announcements if b.base_amount is None and b.presmpt_prce is None
    )

    await authenticated_page.goto(f"{live_server_url}/bids/{no_amt_bid.id}/")
    await _open_price_tab(authenticated_page)
    await authenticated_page.locator("#btn-recalculate").click()

    blocked = authenticated_page.locator("#recommend-blocked")
    await expect(blocked).to_be_visible(timeout=10000)
    await expect(authenticated_page.locator("#recommend-blocked-reason")).to_contain_text(
        "예정가격"
    )


@pytest.mark.e2e
async def test_ssr_bid_detail_restricted_lowest_price_shows_prediction(
    authenticated_page: Page,
    live_server_url: str,
    e2e_db_session: Session,
) -> None:
    """제한적최저가(낙찰하한율) 공고는 차단 응답이어도 AI 예측가와 하한율 안내를 보여 줍니다."""
    notice_no = "20261222-RESTRICTED-LP-01"
    e2e_db_session.query(BidAnnouncement).filter_by(bid_ntce_no=notice_no).delete()
    bid = BidAnnouncement(
        bid_ntce_no=notice_no,
        bid_ntce_ord="000",
        bid_ntce_nm="제한적최저가 낙찰하한율 시험 공고",
        dminstt_nm="테스트 수요기관",
        ntce_instt_nm="테스트 공고기관",
        category="Servc",
        presmpt_prce=400_000_000,
        base_amount=400_000_000,
        bid_ntce_dt=utcnow(),
        bid_clse_dt=utcnow() + timedelta(days=5),
        openg_dt=utcnow() + timedelta(days=5, hours=1),
        collected_at=utcnow(),
        raw_data={
            "prearngPrceDcsnMthdNm": "복수예가",
            "sucsfbidMthdNm": "제한적최저가(낙찰하한율)-제한적최저가(낙찰하한율)",
            "sucsfbidMthdCd": "낙030022",
            "sucsfbidLwltRate": "87.745",
            "srvceDivNm": "일반용역",
            "totPrdprcNum": "12",
            "drwtPrdprcNum": "3",
        },
    )
    e2e_db_session.add(bid)
    e2e_db_session.commit()
    e2e_db_session.refresh(bid)
    bid_id = bid.id

    async def _add_uncertainty_warning(route: Route) -> None:
        payload = route.request.post_data_json or {}
        if not payload.get("with_prediction"):
            await route.continue_()
            return
        response = await route.fetch()
        body = await response.json()
        prediction = body.get("prediction")
        if isinstance(prediction, dict):
            prediction["uncertainty_warning"] = "시험용 불확실성 경고 문장"
            prediction["extreme_prediction_warning"] = True
        await route.fulfill(response=response, json=body)

    await authenticated_page.route("**/api/v1/evaluations/recommend", _add_uncertainty_warning)
    await authenticated_page.goto(f"{live_server_url}/bids/{bid_id}/")
    await _open_price_tab(authenticated_page)
    await authenticated_page.locator("#btn-recalculate").click()

    restricted = authenticated_page.locator("#res-restricted-lowest")
    await expect(restricted).to_be_visible(timeout=10000)
    await expect(authenticated_page.locator("#res-restricted-lwlt")).to_contain_text("87.745%")
    await expect(authenticated_page.locator("#res-restricted-optimal-price")).to_contain_text("₩")
    await expect(authenticated_page.locator("#res-restricted-price-range")).to_contain_text("~")
    await expect(restricted).to_contain_text(
        "나라장터에 제한적최저가(낙찰하한율)로 등록된 공고입니다"
    )
    await expect(restricted).to_contain_text(
        "적격심사 점수 없이, 낙찰하한율 이상으로 투찰한 업체 중 최저가가 낙찰자가 되는 방식"
    )
    await expect(restricted).not_to_contain_text("적격심사가 아닌")
    await expect(authenticated_page.locator("#res-restricted-reclass-notice")).to_be_visible()
    await expect(authenticated_page.locator("#res-prediction-warning")).to_be_visible()
    await expect(authenticated_page.locator("#res-prediction-warning-message")).to_contain_text(
        "시험용 불확실성 경고 문장"
    )
    await expect(authenticated_page.locator("#res-standard-result")).to_be_hidden()
    await expect(authenticated_page.locator("#recommend-blocked")).to_be_hidden()


@pytest.mark.e2e
async def test_ssr_bid_detail_restricted_lowest_price_shows_floor_rule_notice(
    authenticated_page: Page,
    live_server_url: str,
    e2e_db_session: Session,
) -> None:
    """하한 규칙이 적용된 제한적최저가 공고는 3자리 낙찰률과 하한 안내를 보여 줍니다."""
    notice_no = "20261223-RESTRICTED-FLOOR-01"
    e2e_db_session.query(BidAnnouncement).filter_by(bid_ntce_no=notice_no).delete()
    bid = BidAnnouncement(
        bid_ntce_no=notice_no,
        bid_ntce_ord="000",
        bid_ntce_nm="제한적최저가 낙찰하한율 하한 규칙 시험 공고",
        dminstt_nm="테스트 수요기관",
        ntce_instt_nm="테스트 공고기관",
        category="Servc",
        presmpt_prce=333_333_333,
        base_amount=333_333_333,
        bid_ntce_dt=utcnow(),
        bid_clse_dt=utcnow() + timedelta(days=5),
        openg_dt=utcnow() + timedelta(days=5, hours=1),
        collected_at=utcnow(),
        raw_data={
            "prearngPrceDcsnMthdNm": "복수예가",
            "sucsfbidMthdNm": "제한적최저가(낙찰하한율)-제한적최저가(낙찰하한율)",
            "sucsfbidMthdCd": "낙030022",
            "sucsfbidLwltRate": "87.745",
            "srvceDivNm": "일반용역",
            "totPrdprcNum": "12",
            "drwtPrdprcNum": "3",
        },
    )
    e2e_db_session.add(bid)
    e2e_db_session.commit()
    e2e_db_session.refresh(bid)
    bid_id = bid.id

    floor_notice = (
        "모델 계산값 87.6006%(292,483,333원)가 공고 낙찰하한율 87.745%보다 낮아 "
        "하한율을 예측값으로 사용했습니다. 낙찰하한율은 예정가격 기준이므로 실제 하한 금액은 "
        "예정가격이 정해진 뒤 확정되며, 낙찰이나 유효 투찰을 보장하지 않습니다."
    )

    async def _add_floor_rule(route: Route) -> None:
        payload = route.request.post_data_json or {}
        if not payload.get("with_prediction"):
            await route.continue_()
            return
        response = await route.fetch()
        body = await response.json()
        prediction = body.get("prediction")
        if isinstance(prediction, dict):
            prediction["predicted_rate"] = 87.745
            prediction["optimal_price"] = 292_483_334
            prediction["predicted_rate_low"] = 87.745
            prediction["predicted_price_low"] = 292_483_334
            prediction["floor_applied"] = True
            prediction["floor_rate"] = 87.745
            prediction["floor_notice"] = floor_notice
            prediction["floor_interval_notice"] = (
                "모델 예측 범위의 아래쪽을 공고 낙찰하한율 87.745%에 맞췄습니다."
            )
            prediction["floor_price_raised"] = True
            prediction["base_amount"] = 333_333_333
            prediction["base_amount_source"] = "public_basis"
            prediction["base_amount_is_public_basis"] = True
            prediction["base_amount_notice"] = None
            prediction["unit_price_notice"] = None
            prediction["raw_prediction_rate"] = 87.6006
            prediction["raw_optimal_price"] = 292_483_333
        await route.fulfill(response=response, json=body)

    await authenticated_page.route("**/api/v1/evaluations/recommend", _add_floor_rule)
    await authenticated_page.goto(f"{live_server_url}/bids/{bid_id}/")
    await _open_price_tab(authenticated_page)
    await authenticated_page.locator("#btn-recalculate").click()

    restricted = authenticated_page.locator("#res-restricted-lowest")
    await expect(restricted).to_be_visible(timeout=10000)
    await expect(authenticated_page.locator("#res-restricted-prediction-rate")).to_contain_text(
        "87.745%"
    )
    floor_notice_el = authenticated_page.locator("#res-restricted-floor-notice")
    await expect(floor_notice_el).to_be_visible()
    await expect(floor_notice_el).to_contain_text("모델 계산값 87.6006%")
    await expect(floor_notice_el).to_contain_text("87.745%")
    await expect(floor_notice_el).to_contain_text("예정가격")
    await expect(floor_notice_el).to_contain_text("보장하지 않습니다")
    interval_notice_el = authenticated_page.locator("#res-restricted-floor-interval-notice")
    await expect(interval_notice_el).to_be_visible()
    await expect(interval_notice_el).to_contain_text("아래쪽")
    await expect(authenticated_page.locator("#res-restricted-base-label")).to_have_text("기초금액")


@pytest.mark.e2e
async def test_ssr_bid_detail_negotiation_price_prediction_shows_price_eval_prediction(
    authenticated_page: Page,
    live_server_url: str,
    e2e_db_session: Session,
) -> None:
    """협상에의한계약 공고는 가격평가 배점이 AI 예측 항목임을 밝히고 예측가·낙찰률·구간을 보여 줍니다."""
    notice_no = "20261222-NEGO-PRICE-01"
    e2e_db_session.query(BidAnnouncement).filter_by(bid_ntce_no=notice_no).delete()
    bid = BidAnnouncement(
        bid_ntce_no=notice_no,
        bid_ntce_ord="000",
        bid_ntce_nm="협상에의한계약 가격평가 예측 시험 공고",
        dminstt_nm="테스트 수요기관",
        ntce_instt_nm="테스트 공고기관",
        category="Servc",
        presmpt_prce=400_000_000,
        base_amount=400_000_000,
        bid_ntce_dt=utcnow(),
        bid_clse_dt=utcnow() + timedelta(days=5),
        openg_dt=utcnow() + timedelta(days=5, hours=1),
        collected_at=utcnow(),
        raw_data={
            "prearngPrceDcsnMthdNm": "복수예가",
            "sucsfbidMthdNm": "협상에의한계약-협상에 의한 낙찰자 결정",
            "sucsfbidMthdCd": "낙030005",
            "techAbltEvlRt": "70",
            "bidPrceEvlRt": "30",
            "srvceDivNm": "일반용역",
            "totPrdprcNum": "12",
            "drwtPrdprcNum": "3",
        },
    )
    e2e_db_session.add(bid)
    e2e_db_session.commit()
    e2e_db_session.refresh(bid)
    bid_id = bid.id

    await authenticated_page.goto(f"{live_server_url}/bids/{bid_id}/")
    await _open_price_tab(authenticated_page)
    await authenticated_page.locator("#btn-recalculate").click()

    panel = authenticated_page.locator("#res-negotiation-price")
    await expect(panel).to_be_visible(timeout=10000)
    await expect(authenticated_page.locator("#res-negotiation-price-rate")).to_contain_text(
        "가격평가 30점"
    )
    await expect(authenticated_page.locator("#res-negotiation-optimal-price")).to_contain_text("₩")
    await expect(authenticated_page.locator("#res-negotiation-prediction-rate")).to_contain_text(
        "%"
    )
    await expect(authenticated_page.locator("#res-negotiation-price-range")).to_contain_text("~")
    await expect(panel).to_contain_text("제안서 점수")
    await expect(panel).to_contain_text("낙찰을 뜻하지 않습니다")
    await expect(authenticated_page.locator("#negotiation-price-prediction-note")).to_contain_text(
        "가격평가 30점"
    )
    await expect(authenticated_page.locator("#recommend-blocked")).to_be_hidden()


def test_spec_price_no_prediction_detail_renders_type_and_reason_only():
    """규격가격동시입찰 상세는 유형명·이유만 보이고 예측가 요소를 숨기는 계약."""
    source = Path("src/app/templates/bids/detail.html").read_text(encoding="utf-8")
    assert "res-prediction-not-applicable" in source
    assert "res-prediction-not-applicable-family" in source
    assert "res-prediction-not-applicable-message" in source
    assert "prediction_not_applicable" in source
    assert "function renderPredictionNotApplicable" in source
    start = source.index("function renderPredictionNotApplicable(data)")
    end = source.index("function restrictedLowestPriceReady", start)
    block = source[start:end]
    for selector in (
        "#res-standard-result",
        "#res-restricted-lowest",
        "#res-member-recommendation",
        "#res-prediction-warning",
        "#bid-quantile-curve",
    ):
        assert selector in block
    assert "$('#res-prediction-not-applicable').removeClass('hidden')" in block
    assert "$('#res-prediction-not-applicable-family').text(notice.method_family" in block
    assert "$('#res-prediction-not-applicable-message').text(notice.message" in block


def test_floor_miss_risk_detail_renders_next_to_ai_prediction_from_server_values():
    """상세 화면은 AI 예측가 옆에 하한 미달 위험 비율·완화 참고 금액·근거를 서버 값으로 그린다."""
    source = Path("src/app/templates/bids/detail.html").read_text(encoding="utf-8")
    assert 'id="res-floor-miss-risk"' in source
    assert 'id="res-restricted-floor-miss-risk"' in source
    assert "function renderFloorMissRisk(prefix, prediction)" in source
    start = source.index("function renderFloorMissRisk(prefix, prediction)")
    end = source.index("function renderScoreRequirement(data)", start)
    block = source[start:end]
    assert "prediction.floor_miss_risk" in block
    assert "risk.risk_percent" in block
    assert "risk.risk_reduced_amount" in block
    assert "risk.basis" in block
    assert "risk.notice" in block
    assert "risk.reference_amount" in block
    assert "risk.predicted_rate_percent" in block
    assert "risk.risk_reduced_rate_percent" in block
    assert "risk.amounts_hidden" in block
    assert "renderFloorMissRisk('res-floor-miss-risk', prediction)" in source
    assert "renderFloorMissRisk('res-restricted-floor-miss-risk', prediction)" in source
    assert "낙찰하한 미달 위험" in source
    assert "과거 예정가격 변동 반영 위험 완화 참고 금액" in source
    for element_id in (
        "res-floor-miss-risk-predicted-rate",
        "res-floor-miss-risk-predicted-amount",
        "res-floor-miss-risk-rate",
        "res-floor-miss-risk-reference-amount",
        "res-floor-miss-risk-premise",
        "res-restricted-floor-miss-risk-predicted-rate",
        "res-restricted-floor-miss-risk-predicted-amount",
        "res-restricted-floor-miss-risk-rate",
        "res-restricted-floor-miss-risk-reference-amount",
        "res-restricted-floor-miss-risk-premise",
    ):
        assert f'id="{element_id}"' in source
    assert "나라장터에 공개된 기초금액과 같을 때의 금액이며" in source
    assert "공개된 기초금액에 이 비율을 곱해야 합니다" in source


@pytest.mark.e2e
async def test_floor_miss_risk_browser_shows_rates_premise_and_hides_when_unavailable(
    authenticated_page: Page,
    live_server_url: str,
    e2e_db_session: Session,
    core4_journey_bids: dict[str, BidAnnouncement],
) -> None:
    """실제 브라우저에서 위험 비율·비율·금액·표본 근거·전제 문구를 확인하고 숨김 조건을 검증합니다."""
    from decimal import Decimal

    from src.app.models.prearng_prices import InstitutionSajeongRateStat

    visible_bid = core4_journey_bids["dispatch"]
    visible_bid.raw_data = {
        **(visible_bid.raw_data or {}),
        "sucsfbidMthdCd": "낙030001",
        "asignBdgtAmt": 400_000_000,
    }
    thin_bid = core4_journey_bids["security"]
    thin_bid.dminstt_nm = "표본부족기관"
    thin_bid.raw_data = {
        **(thin_bid.raw_data or {}),
        "sucsfbidMthdCd": "낙030001",
        "asignBdgtAmt": 400_000_000,
    }
    no_budget_bid = core4_journey_bids["sanitation"]
    no_budget_raw = dict(no_budget_bid.raw_data or {})
    no_budget_raw.pop("asignBdgtAmt", None)
    no_budget_raw.pop("bdgtAmt", None)
    no_budget_raw["sucsfbidMthdCd"] = "낙030001"
    no_budget_bid.raw_data = no_budget_raw

    stat = InstitutionSajeongRateStat(
        scope="institution",
        institution_name="테스트 수요기관",
        category="Servc",
        window_days=1095,
        sample_count=60,
        min_rate=Decimal("99.8000"),
        max_rate=Decimal("101.4000"),
        p10_rate=Decimal("100.0000"),
        p50_rate=Decimal("100.3000"),
        p90_rate=Decimal("100.8000"),
        rebuilt_at=utcnow(),
    )
    e2e_db_session.add(stat)
    e2e_db_session.commit()
    try:
        await authenticated_page.goto(f"{live_server_url}/bids/{visible_bid.id}/")
        await _open_price_tab(authenticated_page)
        await authenticated_page.locator("#btn-recalculate").click()

        risk = authenticated_page.locator("#res-floor-miss-risk")
        await expect(risk).to_be_visible(timeout=30000)
        await expect(authenticated_page.locator("#res-floor-miss-risk-percent")).to_contain_text(
            "%"
        )
        await expect(
            authenticated_page.locator("#res-floor-miss-risk-predicted-rate")
        ).to_contain_text("%")
        await expect(authenticated_page.locator("#res-floor-miss-risk-rate")).to_contain_text("%")
        await expect(authenticated_page.locator("#res-floor-miss-risk-amount")).to_contain_text("₩")
        await expect(
            authenticated_page.locator("#res-floor-miss-risk-predicted-amount")
        ).to_contain_text("₩")
        premise = authenticated_page.locator("#res-floor-miss-risk-premise")
        await expect(premise).to_contain_text("기준 금액")
        await expect(premise).to_contain_text("나라장터에 공개된 기초금액과 같을 때의 금액이며")
        await expect(premise).to_contain_text("공개된 기초금액에 이 비율을 곱해야 합니다")
        basis = authenticated_page.locator("#res-floor-miss-risk-basis")
        await expect(basis).to_contain_text("60건")
        await expect(basis).to_contain_text("1095")

        await authenticated_page.set_viewport_size({"width": 390, "height": 844})
        overflow = await authenticated_page.evaluate(
            "document.documentElement.scrollWidth - document.documentElement.clientWidth"
        )
        assert overflow <= 1, overflow
        assert await risk.evaluate("el => el.scrollWidth <= el.clientWidth + 1")

        await authenticated_page.goto(f"{live_server_url}/bids/{thin_bid.id}/")
        await _open_price_tab(authenticated_page)
        await authenticated_page.locator("#btn-recalculate").click()
        await expect(authenticated_page.locator("#prediction-result")).to_be_visible(timeout=30000)
        await expect(authenticated_page.locator("#res-floor-miss-risk")).to_be_hidden()

        await authenticated_page.goto(f"{live_server_url}/bids/{no_budget_bid.id}/")
        await _open_price_tab(authenticated_page)
        await authenticated_page.locator("#btn-recalculate").click()
        await expect(authenticated_page.locator("#prediction-result")).to_be_visible(timeout=30000)
        await expect(authenticated_page.locator("#res-floor-miss-risk")).to_be_hidden()
    finally:
        e2e_db_session.delete(stat)
        e2e_db_session.commit()
