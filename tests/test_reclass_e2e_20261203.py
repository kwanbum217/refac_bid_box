"""
tests/test_reclass_e2e_20261203.py

첨부 재분류(`notice_method_reclassifications`) 결과 한 묶음이 사용자 화면·API·색인까지
같은 결론으로 흐르는지 끝에서 끝까지 확인합니다.

검증 경로:
1. 목록 필터(`qual=1`) - 적격심사 재분류 공고 포함
2. 공고 상세 표기 - 재분류 출처·근거 문구
3. 홈 화면 집계 - 목록과 같은 적격심사 집합
4. 평가 API(`/api/v1/evaluations/analyze`) - 판별 결과와 별표 고정
5. Meilisearch 색인 문서의 `qualification_analyzable` 필드

실제 운영 DB·Redis·Meilisearch 에 접속하지 않습니다. SQLite 인메모리 DB 와
색인 문서 생성 함수 출력만 씁니다. 운영 코드 결함이 드러난 경로는 고치지 않고
`pytest.mark.xfail(strict=True)` 로 남겨 보고서에 적습니다.

새 모듈·새 심볼 import 는 시험 함수와 픽스처 안에서 합니다. 기준 코드에서 수집
오류가 아니라 단언 실패가 되게 하기 위해서입니다.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import Any

import pytest

# 재분류 판정값과 규칙 키. 판정기·저장소 계약과 같은 문자열입니다.
RECLASS_QUALIFICATION = "qualification"
RECLASS_NOT_QUALIFICATION = "not_qualification"
PPS_FACILITY_RULE_KEY = "SERVC_QUAL_POST_20260526_ATTACH_01"
PRE_20230501_FACILITY = "SERVC_QUAL_PRE_20230501_ATTACH_01"
POST_20260526_FACILITY = "SERVC_QUAL_POST_20260526_ATTACH_01"

RECLASS_BASIS_MARKER = "첨부 문구 재분류로 적격심사제 적용"
RECLASS_STANDARD_NAME = "조달청 일반용역 적격심사 세부기준"
RECLASS_QUOTE = "정량평가 배점 합계가 85점 이상이면 적격으로 본다."
MANUAL_EVALUATION = "MANUAL_EVALUATION"
NOT_QUALIFICATION_METHOD = "NOT_QUALIFICATION_METHOD"

LICENSE_NAME = "건물위생관리업/1162"

NON_QUALIFICATION_METHOD_NAME = "제한적최저가(낙찰하한율)-제한적최저가(낙찰하한율)"
QUALIFICATION_METHOD_NAME = "적격심사제-시설분야용역 적격심사 추정가격 5억원 미만"
# 원래 적격심사 코드지만 별표를 확정하지 못해 판별이 차단되는 낙찰방법명입니다.
BLOCKED_QUALIFICATION_METHOD_NAME = "적격심사제-존재하지않는분야 적격심사"

BID_KEYS = {
    "a_pre": "R26BK81000001",
    "a_post": "R26BK81000002",
    "b_manual": "R26BK81000003",
    "c_not_qualification": "R26BK81000004",
    "control_qualification": "R26BK81000005",
    "control_no_reclass": "R26BK81000006",
    "control_blocked_qualification": "R26BK81000007",
}


def _general_raw(
    announced: str,
    *,
    method_code: str = "낙030022",
    method_name: str = NON_QUALIFICATION_METHOD_NAME,
    institution: str = "서울특별시",
    presmpt_prce: str = "400000000",
) -> dict[str, Any]:
    """운영 재분류 양성 공고와 같은 모양의 일반용역 raw_data 를 만듭니다."""
    return {
        "prearngPrceDcsnMthdNm": "복수예가",
        "sucsfbidMthdNm": method_name,
        "sucsfbidMthdCd": method_code,
        "srvceDivNm": "일반용역",
        "sucsfbidLwltRate": "87.745",
        "bidNtceDt": announced,
        "ntceInsttNm": institution,
        "dminsttNm": institution,
        "presmptPrce": presmpt_prce,
    }


@pytest.fixture
def seeded_reclass_bids(isolated_db, monkeypatch):
    """여섯 갈래 공고를 한 번에 심고 id 로 돌려줍니다.

    (a) 재분류 qualification + 조달청 별표 rule_key (공고일 2025-06 판과 2026-07 판)
    (b) 재분류 qualification + rule_key 없음(수동 평가)
    (c) 재분류 not_qualification
    대조군: 원래 적격심사 공고, 판별이 차단되는 원래 적격심사 공고,
    재분류 행이 없는 비적격 공고
    """
    from src.app.core.config import settings
    from src.app.core.timeutil import utcnow
    from src.app.models.bid_restrictions import BidAnnouncementLicenseLimit
    from src.app.models.bids import BidAnnouncement
    from src.app.models.method_reclass import NoticeMethodReclassification

    monkeypatch.setattr(settings, "MEILI_ENABLED", False, raising=False)

    now = utcnow()
    collected = now

    def add_bid(
        key: str,
        announced: datetime,
        raw_data: dict[str, Any],
    ) -> BidAnnouncement:
        bid = BidAnnouncement(
            bid_ntce_no=BID_KEYS[key],
            bid_ntce_ord="000",
            bid_ntce_nm=f"재분류 연결 시험 공고 {key}",
            dminstt_nm=str(raw_data.get("dminsttNm") or "테스트 수요기관"),
            ntce_instt_nm=str(raw_data.get("ntceInsttNm") or "테스트 공고기관"),
            category="Servc",
            base_amount=400_000_000,
            presmpt_prce=400_000_000,
            bid_ntce_dt=announced,
            bid_clse_dt=announced + timedelta(days=7),
            collected_at=collected,
            raw_data=raw_data,
        )
        isolated_db.add(bid)
        isolated_db.flush()
        isolated_db.add(
            BidAnnouncementLicenseLimit(
                bid_ntce_no=bid.bid_ntce_no,
                bid_ntce_ord=bid.bid_ntce_ord,
                lmt_grp_no="1",
                lmt_sno="1",
                lcns_lmt_nm=LICENSE_NAME,
                collected_at=collected,
            )
        )
        return bid

    bids = {
        "a_pre": add_bid(
            "a_pre",
            datetime(2025, 6, 10, 10, 0, 0),
            _general_raw("2025-06-10 10:00:00"),
        ),
        "a_post": add_bid(
            "a_post",
            datetime(2026, 7, 10, 10, 0, 0),
            _general_raw("2026-07-10 10:00:00"),
        ),
        "b_manual": add_bid(
            "b_manual",
            datetime(2026, 7, 10, 10, 0, 0),
            _general_raw("2026-07-10 10:00:00"),
        ),
        "c_not_qualification": add_bid(
            "c_not_qualification",
            datetime(2026, 7, 10, 10, 0, 0),
            _general_raw("2026-07-10 10:00:00"),
        ),
        "control_qualification": add_bid(
            "control_qualification",
            datetime(2026, 7, 10, 10, 0, 0),
            _general_raw(
                "2026-07-10 10:00:00",
                method_code="낙030001",
                method_name=QUALIFICATION_METHOD_NAME,
                institution="조달청",
            ),
        ),
        "control_no_reclass": add_bid(
            "control_no_reclass",
            datetime(2026, 7, 10, 10, 0, 0),
            _general_raw("2026-07-10 10:00:00"),
        ),
        "control_blocked_qualification": add_bid(
            "control_blocked_qualification",
            datetime(2026, 7, 10, 10, 0, 0),
            _general_raw(
                "2026-07-10 10:00:00",
                method_code="낙030001",
                method_name=BLOCKED_QUALIFICATION_METHOD_NAME,
                institution="조달청",
            ),
        ),
    }

    def add_reclass(
        key: str,
        verdict: str,
        rule_key: str | None,
    ) -> None:
        bid = bids[key]
        isolated_db.add(
            NoticeMethodReclassification(
                bid_ntce_no=bid.bid_ntce_no,
                bid_ntce_ord=bid.bid_ntce_ord,
                category=bid.category,
                source_method_code="낙030022",
                verdict=verdict,
                standard_name=RECLASS_STANDARD_NAME,
                standard_issuer="기획재정부",
                standard_ref="별표 1",
                rule_key=rule_key,
                location="p.3",
                quote=RECLASS_QUOTE,
                rule_version="r1-20261203",
                judged_at=datetime(2026, 12, 3, 9, 0, 0),
            )
        )

    add_reclass("a_pre", RECLASS_QUALIFICATION, PPS_FACILITY_RULE_KEY)
    add_reclass("a_post", RECLASS_QUALIFICATION, PPS_FACILITY_RULE_KEY)
    add_reclass("b_manual", RECLASS_QUALIFICATION, None)
    add_reclass("c_not_qualification", RECLASS_NOT_QUALIFICATION, None)

    isolated_db.commit()
    for bid in bids.values():
        isolated_db.refresh(bid)
    # 요청마다 get_db 대역이 세션을 닫아 ORM 객체가 만료되므로, 시험은 만료되지 않는
    # 정수 id 만 씁니다.
    return {key: bid.id for key, bid in bids.items()}


def _list_qualification_ids(db: Any) -> set[int]:
    from src.app.services import bid_queries

    page = bid_queries.list_announcements(db, qualification_only=True, page=1)
    return {bid.id for bid in page.object_list}


def _all_bids(db: Any) -> list[Any]:
    from sqlalchemy import select

    from src.app.models.bids import BidAnnouncement

    return list(db.execute(select(BidAnnouncement).order_by(BidAnnouncement.id)).scalars().all())


# --------------------------------------------------------------------------- #
# (1) 목록 필터
# --------------------------------------------------------------------------- #


def test_qualification_filter_includes_reclassified_and_native_qualification(
    seeded_reclass_bids, isolated_db
):
    """재분류 (a)와 대조 적격심사 공고가 qual=1 목록에 나온다."""
    bids = seeded_reclass_bids
    ids = _list_qualification_ids(isolated_db)

    assert bids["a_pre"] in ids
    assert bids["a_post"] in ids
    assert bids["control_qualification"] in ids


def test_qualification_filter_excludes_not_qualification_and_unreclassified(
    seeded_reclass_bids, isolated_db
):
    """재분류 not_qualification 과 재분류 행이 없는 비적격 공고는 빠진다."""
    bids = seeded_reclass_bids
    ids = _list_qualification_ids(isolated_db)

    assert bids["c_not_qualification"] not in ids
    assert bids["control_no_reclass"] not in ids


def test_qualification_filter_lists_all_fixture_bids_without_filter(
    seeded_reclass_bids, isolated_db
):
    """필터를 끄면 같은 묶음이 모두 보여 픽스처 자체가 목록에서 누락되지 않았음을 확인한다."""
    from src.app.services import bid_queries

    page = bid_queries.list_announcements(isolated_db, page=1)
    assert {bid.id for bid in page.object_list} == set(seeded_reclass_bids.values())


def test_qualification_filter_excludes_manual_reclassified_bid(seeded_reclass_bids, isolated_db):
    """수동 평가 재분류 공고는 적격심사 필터에서 빠지고, 규칙이 고정된 재분류는 남는다.

    적격심사 분석 공고만 보여 주는 필터이므로, 점수와 입찰가격 보완을 규칙으로
    계산할 수 없는 수동 평가 공고는 재분류가 적격심사여도 빠진다. 같은 이유로
    원래 적격심사 공고라도 별표 판별이 차단되면 빠지는 것을 함께 확인한다.
    """
    bids = seeded_reclass_bids
    ids = _list_qualification_ids(isolated_db)

    assert bids["b_manual"] not in ids
    assert bids["control_blocked_qualification"] not in ids
    # 규칙이 고정된 재분류 공고는 같은 필터에 남는다.
    assert bids["a_pre"] in ids
    assert bids["a_post"] in ids


# --------------------------------------------------------------------------- #
# (2) 공고 상세 표기
# --------------------------------------------------------------------------- #


@pytest.mark.xfail(
    strict=True,
    reason=("기능 부재: 상세에 재분류 출처·근거 표기 없음(bid_queries.py:1455-1477), Q-19 예정"),
)
def test_detail_context_shows_reclass_source_and_evidence(seeded_reclass_bids, isolated_db):
    """상세 문맥(detail.html 이 쓰는 dict)에 재분류 출처와 근거 문구가 실려야 한다."""
    from src.app.services import bid_queries

    detail = bid_queries.get_announcement_detail(isolated_db, seeded_reclass_bids["a_post"])
    assert detail is not None

    payload = json.dumps(detail, ensure_ascii=False, default=str)
    assert "재분류" in payload or "RECLASS_ATTACHMENT" in payload
    assert RECLASS_STANDARD_NAME in payload or RECLASS_QUOTE in payload


# --------------------------------------------------------------------------- #
# (3) 홈 화면 집계
# --------------------------------------------------------------------------- #


def test_home_qualification_aggregate_matches_list(seeded_reclass_bids, isolated_db):
    """홈 집계의 적격심사 id 집합이 목록 필터와 같아야 한다."""
    from src.app.services import home_context

    context = home_context.get_home_page_context(isolated_db)
    assert set(context["qualification_ids"]) == _list_qualification_ids(isolated_db)
    assert seeded_reclass_bids["a_post"] in context["qualification_ids"]


# --------------------------------------------------------------------------- #
# (4) 평가 API 판별 결과
# --------------------------------------------------------------------------- #


@pytest.fixture
def as_user():
    from src.app.api.v1.evaluations import require_current_user
    from src.app.main import app

    app.dependency_overrides[require_current_user] = lambda: __import__("types").SimpleNamespace(
        id=7
    )
    yield
    app.dependency_overrides.pop(require_current_user, None)


@pytest.fixture
def stub_prediction(monkeypatch):
    from src.app.api.v1 import evaluations
    from src.app.schemas.predictions import PredictPriceResponse

    def _fake_predict(payload, request, db):
        return PredictPriceResponse(
            status="success",
            optimal_price=360_000_000,
            prediction_rate=87.5,
            model_name="테스트 대역 모델",
            model_id=payload.selected_model or "default-model",
            requested_model=payload.selected_model or "default-model",
            fallback_used=False,
            fallback_reason=None,
            message="테스트용 예측 대역 응답",
        )

    monkeypatch.setattr(evaluations, "predict_price_api", _fake_predict)


def _analyze(client: Any, bid_id: int) -> dict[str, Any]:
    response = client.post(
        "/api/v1/evaluations/analyze",
        json={
            "bid_id": bid_id,
            "candidate_bid_amount": 360_000_000,
            "qualification_input": {},
        },
    )
    assert response.status_code == 200, response.text
    return response.json()


def test_evaluation_api_pins_reclass_rule_by_announcement_vintage(
    client, seeded_reclass_bids, as_user, stub_prediction
):
    """재분류 (a) 두 판은 공고일 판의 같은 별표로 고정되고 규칙 ID 가 서로 다르다."""
    pre = _analyze(client, seeded_reclass_bids["a_pre"])
    post = _analyze(client, seeded_reclass_bids["a_post"])

    assert pre["rule_id"] == PRE_20230501_FACILITY
    assert post["rule_id"] == POST_20260526_FACILITY
    assert pre["rule_id"] != post["rule_id"]
    assert NOT_QUALIFICATION_METHOD not in (pre.get("blocked_reason") or "")
    assert NOT_QUALIFICATION_METHOD not in (post.get("blocked_reason") or "")
    assert RECLASS_BASIS_MARKER in (post.get("rule_basis") or "")


def test_evaluation_api_reports_manual_reclass_as_manual_evaluation(
    client, seeded_reclass_bids, as_user, stub_prediction
):
    """재분류 (b) 인용 근거가 없으면 수동 평가 상태로 남고 출처 문구가 실린다."""
    payload = _analyze(client, seeded_reclass_bids["b_manual"])

    assert payload["blocked"] is True
    assert MANUAL_EVALUATION in (payload.get("blocked_reason") or "")
    assert RECLASS_BASIS_MARKER in (payload.get("rule_basis") or "")


def test_evaluation_api_keeps_not_qualification_verdict(
    client, seeded_reclass_bids, as_user, stub_prediction
):
    """재분류 not_qualification 과 재분류 없는 비적격 공고는 원래 방식대로 막힌다."""
    reclassified = _analyze(client, seeded_reclass_bids["c_not_qualification"])
    plain = _analyze(client, seeded_reclass_bids["control_no_reclass"])

    assert reclassified["blocked"] is True
    assert NOT_QUALIFICATION_METHOD in (reclassified.get("blocked_reason") or "")
    assert plain["blocked"] is True
    assert NOT_QUALIFICATION_METHOD in (plain.get("blocked_reason") or "")


def test_evaluation_api_native_qualification_still_resolves(
    client, seeded_reclass_bids, as_user, stub_prediction
):
    """대조군 원래 적격심사 공고는 재분류 없이도 규칙이 확정된다."""
    payload = _analyze(client, seeded_reclass_bids["control_qualification"])

    assert payload["rule_id"]
    assert NOT_QUALIFICATION_METHOD not in (payload.get("blocked_reason") or "")


# --------------------------------------------------------------------------- #
# (5) Meilisearch 색인 문서 필드
# --------------------------------------------------------------------------- #


def test_index_documents_match_list_filter(seeded_reclass_bids, isolated_db):
    """색인 문서의 qualification_analyzable 집합이 목록 필터 결과와 같다."""
    from src.app.services.search_index import _build_announcement_batch

    docs = _build_announcement_batch(isolated_db, _all_bids(isolated_db))
    indexed = {int(doc["source_id"]) for doc in docs if doc["qualification_analyzable"] is True}
    assert indexed == _list_qualification_ids(isolated_db)


def test_index_documents_carry_reclass_result_fields(seeded_reclass_bids, isolated_db):
    """재분류 (a)는 색인에서 적격심사 대상, (c)와 미재분류 공고는 아니다."""
    from src.app.services.search_index import _build_announcement_batch

    bids = seeded_reclass_bids
    docs = {
        int(doc["source_id"]): doc
        for doc in _build_announcement_batch(isolated_db, _all_bids(isolated_db))
    }

    assert docs[bids["a_pre"]]["qualification_analyzable"] is True
    assert docs[bids["a_post"]]["qualification_analyzable"] is True
    assert docs[bids["control_qualification"]]["qualification_analyzable"] is True
    assert docs[bids["c_not_qualification"]]["qualification_analyzable"] is False
    assert docs[bids["control_no_reclass"]]["qualification_analyzable"] is False


def test_index_documents_exclude_manual_reclassified_bid(seeded_reclass_bids, isolated_db):
    """색인 적격 필드도 수동 평가 재분류 공고를 빼고 규칙 고정 재분류는 남긴다.

    색인은 목록 필터와 같은 is_qualification_analyzable 판정을 쓰므로, 차단된
    원래 적격심사 공고를 빼는 대조까지 목록과 같은 집합이어야 한다.
    """
    from src.app.services.search_index import _build_announcement_batch

    bids = seeded_reclass_bids
    docs = {
        int(doc["source_id"]): doc
        for doc in _build_announcement_batch(isolated_db, _all_bids(isolated_db))
    }

    assert docs[bids["b_manual"]]["qualification_analyzable"] is False
    assert docs[bids["control_blocked_qualification"]]["qualification_analyzable"] is False
    assert docs[bids["a_pre"]]["qualification_analyzable"] is True
    assert docs[bids["a_post"]]["qualification_analyzable"] is True
