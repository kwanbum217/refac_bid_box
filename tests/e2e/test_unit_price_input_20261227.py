"""공고 상세 추정가격 줄의 단가·총액 공고 브라우저 여정 시험.

정본: .orca/capsules/task_unit_price_input_ui_20261227/capsule.yaml
- 평가 API 와 배점표는 실제 서버 응답을 쓴다.
- 총 추정가격을 입력해야만 구간이 정해지는 상태는 입력이 없는 응답의 적용 구간만 비워 만든다.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from playwright.async_api import Page, Route, expect
from sqlalchemy.orm import Session

from src.app.core.timeutil import utcnow
from src.app.models.bids import BidAnnouncement
from src.app.models.demand_institutions import G2BDemandInstitution
from src.app.services.evaluation_unit_price import (
    UNIT_PRICE_CEILING,
    UNIT_PRICE_UNRESOLVED_MESSAGE,
)

pytestmark = [pytest.mark.e2e, pytest.mark.usefixtures("restore_e2e_bid_rows")]

RECOMMEND_PATTERN = "**/api/v1/evaluations/recommend"


INSTITUTION_CODE = "E2E-UNIT-INPUT"


@pytest.fixture(autouse=True)
def _institution(e2e_db_session: Session):
    """지방계약 배점표가 잡히도록 시험 동안만 수요기관을 둔다."""
    e2e_db_session.add(
        G2BDemandInstitution(
            dminstt_cd=INSTITUTION_CODE,
            dminstt_nm="인천광역시 본청",
            jrsdctn_div_nm="지방자치단체",
            rgn_cd="00000",
            rgn_nm="인천광역시",
            toplvl_instt_cd="0000000",
            toplvl_instt_nm="인천광역시",
            raw_json={},
        )
    )
    e2e_db_session.commit()
    yield
    e2e_db_session.rollback()
    e2e_db_session.query(G2BDemandInstitution).filter_by(dminstt_cd=INSTITUTION_CODE).delete()
    e2e_db_session.commit()


def _seed(session: Session, notice_no: str, price: int | None) -> int:
    now = utcnow()
    bid = BidAnnouncement(
        bid_ntce_no=notice_no,
        bid_ntce_ord="000",
        bid_ntce_nm=f"추정가격 줄 시험 공고 {notice_no}",
        dminstt_nm="인천광역시 본청",
        ntce_instt_nm="테스트 공고기관",
        category="Servc",
        presmpt_prce=price,
        base_amount=price,
        bid_ntce_dt=now,
        bid_clse_dt=now + timedelta(days=5),
        openg_dt=now + timedelta(days=5, hours=1),
        collected_at=now,
        raw_data={
            "prearngPrceDcsnMthdNm": "복수예가",
            "sucsfbidMthdNm": "시설분야용역 적격심사",
            "sucsfbidLwltRate": "87.745",
            "srvceDivNm": "일반용역",
            "cntrctCnclsMthdNm": "지방자치단체 제한경쟁",
            "totPrdprcNum": "12",
            "drwtPrdprcNum": "3",
            "dminsttCd": INSTITUTION_CODE,
        },
    )
    session.add(bid)
    session.commit()
    return bid.id


async def _require_total(page: Page, source_bid_id: int) -> None:
    """총액을 넣기 전에는 구간이 정해지지 않는 공고의 응답을 만든다."""

    async def _handle(route: Route) -> None:
        payload = route.request.post_data_json
        payload["bid_id"] = source_bid_id
        response = await route.fetch(post_data=payload)
        body = await response.json()
        if not payload["overrides"].get("estimated_price"):
            body["quant_score_table"]["active_band_key"] = None
            body["quant_score_table"]["band_note"] = None
        await route.fulfill(response=response, json=body)

    await page.route(RECOMMEND_PATTERN, _handle)


async def _blocks(
    page: Page,
    source_bid_id: int,
    empty_reason: str | None,
    typed_reason: str | None,
    band_note: str | None = None,
) -> None:
    """구간 없는 응답을 만든다. 총액을 넣기 전과 뒤의 차단 사유를 따로 정한다.

    reason 이 None 이면 배점표 없이 계산이 성공한 응답입니다. band_note 가 있으면
    구간 없는 배점표를 싣습니다. 기준 금액 미만 입력은 서버처럼 넣기 전으로 봅니다.
    """

    async def _handle(route: Route) -> None:
        payload = route.request.post_data_json
        payload["bid_id"] = source_bid_id
        response = await route.fetch(post_data=payload)
        body = await response.json()
        typed = payload["overrides"].get("estimated_price")
        reason = typed_reason if typed and typed >= UNIT_PRICE_CEILING else empty_reason
        body["status"] = "blocked" if reason else "success"
        body["blocked"] = reason is not None
        body["blocked_reason"] = reason
        body["local_quant_input_table"] = None
        if band_note is None:
            body["quant_score_table"] = None
        else:
            body["quant_score_table"]["active_band_key"] = None
            body["quant_score_table"]["band_note"] = band_note
        await route.fulfill(response=response, json=body)

    await page.route(RECOMMEND_PATTERN, _handle)


async def _open(page: Page, url: str) -> None:
    async with page.expect_response(RECOMMEND_PATTERN):
        await page.goto(url)
    await page.get_by_role("tab", name="낙찰예상금액").click()


async def _recalculate(page: Page) -> None:
    async with page.expect_response(RECOMMEND_PATTERN):
        await page.locator("#btn-recalculate").click()
    await expect(page.locator("#btn-recalculate")).to_be_enabled()


async def test_unit_price_notice_with_settled_band_says_unit_price(
    authenticated_page: Page, live_server_url: str, e2e_db_session: Session
) -> None:
    bid_id = _seed(e2e_db_session, "E2E-UNIT-INPUT-AUTO", 270_684)

    await _open(authenticated_page, f"{live_server_url}/bids/{bid_id}/")

    note = authenticated_page.locator("#estimated-price-note")
    applied = authenticated_page.locator("#estimated-price-applied")
    await expect(note).to_contain_text("단가 공고입니다")
    await expect(note).not_to_contain_text("공고 추정가격으로")
    await expect(applied).to_be_visible()
    await expect(applied).not_to_contain_text("270,684")
    await expect(authenticated_page.locator("#input-estimated-price")).to_be_hidden()


@pytest.mark.parametrize(
    ("notice_no", "price"),
    [("E2E-UNIT-INPUT-TOTAL", 270_684), ("E2E-UNIT-INPUT-NOPRICE", None)],
)
async def test_typed_total_stays_editable(
    authenticated_page: Page,
    live_server_url: str,
    e2e_db_session: Session,
    notice_no: str,
    price: int | None,
) -> None:
    source_id = _seed(e2e_db_session, f"{notice_no}-SRC", 270_684)
    bid_id = source_id if price else _seed(e2e_db_session, notice_no, None)
    await _require_total(authenticated_page, source_id)
    await _open(authenticated_page, f"{live_server_url}/bids/{bid_id}/")

    amount = authenticated_page.locator("#input-estimated-price")
    applied = authenticated_page.locator("#estimated-price-applied")
    note = authenticated_page.locator("#estimated-price-note")
    await expect(amount).to_be_visible()
    await expect(applied).to_be_hidden()
    initial_note = await note.inner_text()
    assert ("단가 공고" in initial_note) is (price is not None)

    await amount.fill("300000000")
    await _recalculate(authenticated_page)
    await expect(applied).to_be_visible()
    await expect(amount).to_be_visible()
    await expect(amount).to_have_value("300000000")
    await expect(note).to_contain_text("입력한")
    first_band = await applied.inner_text()

    await amount.fill("700000000")
    await _recalculate(authenticated_page)
    await expect(amount).to_have_value("700000000")
    await expect(applied).not_to_have_text(first_band)

    await amount.fill("")
    await _recalculate(authenticated_page)
    await expect(amount).to_be_visible()
    await expect(applied).to_be_hidden()
    await expect(note).to_have_text(initial_note)


NEEDS_TOTAL = f"MANUAL_EVALUATION: {UNIT_PRICE_UNRESOLVED_MESSAGE}"
MANUAL = "MANUAL_EVALUATION: 수기심사 공고입니다."
NOT_QUALIFICATION = "NOT_QUALIFICATION_METHOD: 적격심사 공고가 아닙니다."
BAND_NOTE = "추정가격 구간을 확정할 수 없습니다."

ASK = "단가 공고입니다. 총 추정가격을 입력해 주십시오."
SMALL = "단가 공고입니다. 입력한 금액은 총액으로 보기에 작습니다. 총 추정가격을 입력해 주십시오."
REJECTED = (
    "단가 공고입니다. 입력한 금액으로는 구간을 정하지 못했습니다. "
    "공고문의 총 추정가격을 다시 확인해 주십시오."
)
NEUTRAL = "단가 공고입니다. 총 추정가격은 적용 구간을 정할 때 씁니다."
NOPRICE = "공고에 추정가격이 없을 때 구간 판정에 사용"


@pytest.mark.parametrize(
    ("case", "price", "empty_reason", "typed_reason", "band_note", "empty", "small", "large"),
    [
        ("NEEDS", 270_684, NEEDS_TOTAL, MANUAL, None, ASK, SMALL, REJECTED),
        (
            "BAND",
            270_684,
            f"QUANT_BAND_UNRESOLVED: {BAND_NOTE}",
            f"QUANT_BAND_UNRESOLVED: {BAND_NOTE}",
            BAND_NOTE,
            BAND_NOTE,
            SMALL,
            REJECTED,
        ),
        ("OTHER", 270_684, NOT_QUALIFICATION, NOT_QUALIFICATION, None, NEUTRAL, NEUTRAL, NEUTRAL),
        ("LATER", 270_684, NEEDS_TOTAL, NOT_QUALIFICATION, None, ASK, SMALL, NEUTRAL),
        ("MANUAL", 270_684, MANUAL, MANUAL, None, NEUTRAL, NEUTRAL, NEUTRAL),
        ("SUCCESS", 270_684, None, None, None, NEUTRAL, NEUTRAL, NEUTRAL),
        ("NOPRICE", None, NOT_QUALIFICATION, NOT_QUALIFICATION, None, NOPRICE, NOPRICE, NOPRICE),
        (
            "NOPRICE-AMOUNT",
            None,
            "LWLT_RATE_UNRESOLVED: 추정가격을 입력해 주십시오.",
            "LWLT_RATE_UNRESOLVED: 추정가격을 입력해 주십시오.",
            None,
            NOPRICE,
            SMALL.removeprefix("단가 공고입니다. "),
            REJECTED.removeprefix("단가 공고입니다. "),
        ),
    ],
)
async def test_unsettled_band_note_follows_submitted_amount(
    authenticated_page: Page,
    live_server_url: str,
    e2e_db_session: Session,
    case: str,
    price: int | None,
    empty_reason: str | None,
    typed_reason: str | None,
    band_note: str | None,
    empty: str,
    small: str,
    large: str,
) -> None:
    source_id = _seed(e2e_db_session, f"E2E-UNIT-INPUT-{case}-SRC", 270_684)
    bid_id = source_id if price else _seed(e2e_db_session, f"E2E-UNIT-INPUT-{case}", None)
    await _blocks(authenticated_page, source_id, empty_reason, typed_reason, band_note)
    await _open(authenticated_page, f"{live_server_url}/bids/{bid_id}/")

    amount = authenticated_page.locator("#input-estimated-price")
    note = authenticated_page.locator("#estimated-price-note")
    await expect(note).to_have_text(empty)

    await amount.fill("5000")
    await expect(note).to_have_text(empty)
    await _recalculate(authenticated_page)
    await expect(note).to_have_text(small)

    await amount.fill("300000000")
    await _recalculate(authenticated_page)
    await expect(note).to_have_text(large)
    await expect(amount).to_be_visible()
    await expect(amount).to_have_value("300000000")

    await amount.fill("")
    await _recalculate(authenticated_page)
    await expect(note).to_have_text(empty)


async def test_total_price_notice_row_is_unchanged(
    authenticated_page: Page, live_server_url: str, e2e_db_session: Session
) -> None:
    bid_id = _seed(e2e_db_session, "E2E-UNIT-INPUT-NORMAL", 300_000_000)

    await _open(authenticated_page, f"{live_server_url}/bids/{bid_id}/")

    applied = authenticated_page.locator("#estimated-price-applied")
    await expect(applied).to_contain_text("300,000,000원 · ")
    await expect(applied).to_have_class("text-sm font-semibold text-slate-800 tabular-nums")
    await expect(authenticated_page.locator("#label-estimated-price")).to_have_text("자동 적용")
    await expect(authenticated_page.locator("#estimated-price-note")).to_have_text(
        "공고 추정가격으로 구간이 정해졌습니다."
    )
    await expect(authenticated_page.locator("#input-estimated-price")).to_be_hidden()
