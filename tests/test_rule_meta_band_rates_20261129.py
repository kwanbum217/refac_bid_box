"""구간 하한율 규칙 메타 계약 시험.

2026-11-29 병합으로 서울특별시 GENERAL 규칙의 대표 하한율이 None 이 되고, 하한율은
추정가격 구간별 값(87.745/86.745/85.495/77.995/72.995)으로만 남았다. 산식 카드가 그
구간값을 표시할 수 있도록 규칙 메타에 선택 필드 lwlt_band_rates 를 내보내는지 확인한다.

- 대표값이 None 인 서울 GENERAL 규칙: matched_rule 의 lwlt_rate 는 null, 구간값 5개.
- 대표값이 있는 조달청 규칙: 구간값이 없으므로 lwlt_band_rates 는 빈 목록.
- 구간이 중복된 지방 규칙: 중복 제거 후 내림차순.

실물 DB 는 conftest 의 isolated_db (SQLite 인메모리) 위에서 동작한다.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from src.app.api.v1.accounts import get_current_user
from src.app.core.timeutil import utcnow
from src.app.main import app
from src.app.models.bids import BidAnnouncement
from src.app.models.demand_institutions import G2BDemandInstitution
from src.app.services.evaluation_rules import LOCAL_RULES, POST_20260727_RULES

RULES_URL = "/api/v1/evaluations/rules"
TEMPLATE = Path(__file__).resolve().parents[1] / "src/app/templates/bids/detail.html"
SEOUL_GENERAL_ID = "SERVC_LOCAL_SEOUL_20240812_ATTACH_01"
SEOUL_BAND_RATES = ["87.745", "86.745", "85.495", "77.995", "72.995"]
SEOUL_INSTITUTION_CODE = "7000021"
GENERAL_METHOD = "시설분야용역 적격심사 추정가격 5억원 이상"


@pytest.fixture
def as_logged_in_user():
    """bid_id 조회는 로그인을 요구하므로 요청 사용자만 인증 상태로 바꾼다."""

    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(id=7, is_active=True)
    yield
    app.dependency_overrides.pop(get_current_user, None)


def _create_seoul_institution(db) -> None:
    db.add(
        G2BDemandInstitution(
            dminstt_cd=SEOUL_INSTITUTION_CODE,
            dminstt_nm="서울특별시 본청",
            jrsdctn_div_nm="지방자치단체",
            rgn_cd="00000",
            rgn_nm="서울특별시",
            toplvl_instt_cd="0000000",
            toplvl_instt_nm="서울특별시",
            raw_json={},
        )
    )
    db.commit()


def _create_seoul_bid(db) -> BidAnnouncement:
    """서울 공고(하한율 미기재). sucsfbidLwltRate 키가 없어 구간 하한율 경로를 탄다."""
    bid = BidAnnouncement(
        bid_ntce_nm="구간 하한율 규칙 메타 시험 공고",
        bid_ntce_no="EVAL-RULE-BAND-001",
        bid_ntce_ord="000",
        ntce_instt_nm="테스트 공고기관",
        dminstt_nm="서울특별시 본청",
        base_amount=300_000_000,
        presmpt_prce=300_000_000,
        bid_ntce_dt=utcnow(),
        bid_clse_dt=utcnow(),
        openg_dt=utcnow(),
        category="Servc",
        raw_data={
            "prearngPrceDcsnMthdNm": "복수예가",
            "sucsfbidMthdNm": GENERAL_METHOD,
            "srvceDivNm": "일반용역",
            "cntrctCnclsMthdNm": "지방자치단체 제한경쟁",
            "dminsttCd": SEOUL_INSTITUTION_CODE,
            "totPrdprcNum": "12",
            "drwtPrdprcNum": "3",
        },
    )
    db.add(bid)
    db.commit()
    db.refresh(bid)
    return bid


def test_seoul_general_matched_rule_exposes_band_rates(client, isolated_db, as_logged_in_user):
    """서울 GENERAL 규칙은 대표값 null 과 구간 하한율 5개를 함께 내보낸다."""
    _create_seoul_institution(isolated_db)
    bid = _create_seoul_bid(isolated_db)
    seoul_rule = next(rule for rule in LOCAL_RULES if rule.rule_id == SEOUL_GENERAL_ID)
    assert seoul_rule.lwlt_rate is None

    payload = client.get(RULES_URL, params={"bid_id": bid.id}).json()

    matched = payload["matched_rule"]
    assert matched is not None
    assert matched["rule_id"] == SEOUL_GENERAL_ID
    assert matched["lwlt_rate"] is None
    assert matched.get("lwlt_band_rates") == SEOUL_BAND_RATES


def test_rule_without_bands_serializes_empty_band_rates():
    """대표값만 있는 조달청 규칙은 구간값이 없으므로 빈 목록을 낸다."""
    from src.app.api.v1.evaluations import _serialize_rule_meta

    rule = next(rule for rule in POST_20260727_RULES if rule.rule_id.endswith("ATTACH_01"))
    assert rule.price_bands is None

    meta = _serialize_rule_meta(rule)

    assert meta["lwlt_rate"] == "89.995"
    assert meta.get("lwlt_band_rates") == []


def test_band_rates_are_deduplicated_and_descending():
    """중복된 구간값은 한 번만, 내림차순으로 낸다."""
    from src.app.api.v1.evaluations import _serialize_rule_meta

    rule = next(rule for rule in LOCAL_RULES if rule.rule_id == "SERVC_LOCAL_GB_20260108_ATTACH_04")

    meta = _serialize_rule_meta(rule)

    assert meta.get("lwlt_band_rates") == ["87.745", "86.745"]


def test_detail_template_handles_band_lower_bound_warnings():
    """상세 화면 경고 상자가 기본값과 구간값을 구분해 읽는 분기를 갖는다."""
    html = TEMPLATE.read_text(encoding="utf-8")
    start = html.index("function renderLowerBoundWarnings")
    end = html.index("function renderNegotiationDistribution")
    renderer = html[start:end]

    assert "별표 구간 하한율" in renderer
    assert "별표 구간값" in renderer
    assert "lower-bound-default-label" in renderer
    assert "lower-bound-mismatch-label" in renderer
    assert 'id="lower-bound-default-label"' in html
    assert 'id="lower-bound-mismatch-label"' in html
