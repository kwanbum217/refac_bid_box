"""공고 상세의 첨부 재분류 출처·근거 표기 시험.

정본: .orca/capsules/task_q19_detail_reclass_provenance_20261203/capsule.yaml.
원 낙찰방법이 적격심사가 아닌데 첨부 원문 근거로 적격심사에 재분류된 공고에서,
사용자가 왜 적격심사 계산이 나오는지(또는 왜 수동 평가인지)를 상세에서 확인한다.

공개 진입점인 `get_announcement_detail` 과 `/bids/{pk}/` 렌더로 확인합니다.
새 심볼 import 는 시험 함수와 픽스처 안에서 하여, 기준 코드에서 수집 오류가 아니라
단언 실패가 되게 합니다.
"""

from __future__ import annotations

import pytest

FIXED_RULE_KEY = "SERVC_QUAL_POST_20260526_ATTACH_01"
STANDARD_NAME = "조달청 일반용역 적격심사 세부기준"
STANDARD_ISSUER = "기획재정부"
STANDARD_REF = "별표 1"
QUOTE = "정량평가 배점 합계가 85점 이상이면 적격으로 본다."
FILE_NAME = "공고문_적격심사_안내.pdf"
LOCATION = "p.3"
ESCAPE_QUOTE = '<script>alert("x")</script> 정량평가 배점'

BID_KEYS = ("fixed", "manual", "not_qualification", "no_reclass", "escaped")


@pytest.fixture
def provenance_bids(isolated_db, monkeypatch):
    """재분류 다섯 갈래를 심고 공고 id 를 돌려줍니다."""
    from src.app.core.config import settings
    from src.app.core.timeutil import utcnow
    from src.app.models.attachments import BidAttachmentFile
    from src.app.models.bids import BidAnnouncement
    from src.app.models.method_reclass import NoticeMethodReclassification
    from src.app.services.method_reclass_rules import RULE_VERSION

    monkeypatch.setattr(settings, "MEILI_ENABLED", False, raising=False)

    now = utcnow()
    specs = {
        "fixed": ("qualification", FIXED_RULE_KEY, QUOTE),
        "manual": ("qualification", None, "정량평가 기준표는 발주기관이 정한다."),
        "not_qualification": ("not_qualification", None, QUOTE),
        "no_reclass": None,
        "escaped": ("qualification", FIXED_RULE_KEY, ESCAPE_QUOTE),
    }

    ids: dict[str, int] = {}
    for index, key in enumerate(BID_KEYS, start=1):
        spec = specs[key]
        bid = BidAnnouncement(
            bid_ntce_no=f"R26Q19DETAIL{index:03d}",
            bid_ntce_ord="000",
            bid_ntce_nm=f"상세 재분류 출처 시험 공고 {key}",
            dminstt_nm="서울특별시",
            ntce_instt_nm="서울특별시",
            category="Servc",
            base_amount=400_000_000,
            presmpt_prce=400_000_000,
            bid_ntce_dt=now,
            bid_clse_dt=now,
            collected_at=now,
            raw_data={
                "sucsfbidMthdNm": "제한적최저가(낙찰하한율)-제한적최저가(낙찰하한율)",
                "sucsfbidMthdCd": "낙030022",
                "srvceDivNm": "일반용역",
                "presmptPrce": "400000000",
                "bidNtceDt": now.strftime("%Y-%m-%d %H:%M:%S"),
            },
        )
        isolated_db.add(bid)
        isolated_db.flush()
        ids[key] = bid.id

        if spec is None:
            continue
        verdict, rule_key, quote = spec
        attachment = BidAttachmentFile(
            bid_ntce_no=bid.bid_ntce_no,
            bid_ntce_ord=bid.bid_ntce_ord,
            seq=1,
            file_name=FILE_NAME,
            ext="pdf",
            size=1024,
            sha256="0" * 64,
            status="stored",
        )
        isolated_db.add(attachment)
        isolated_db.flush()
        isolated_db.add(
            NoticeMethodReclassification(
                bid_ntce_no=bid.bid_ntce_no,
                bid_ntce_ord=bid.bid_ntce_ord,
                category=bid.category,
                source_method_code="낙030022",
                verdict=verdict,
                standard_name=STANDARD_NAME,
                standard_issuer=STANDARD_ISSUER,
                standard_ref=STANDARD_REF,
                rule_key=rule_key,
                location=LOCATION,
                quote=quote,
                rule_version=RULE_VERSION,
                file_id=attachment.id,
                judged_at=now,
            )
        )

    isolated_db.commit()
    return ids


@pytest.fixture
def auth_client(isolated_db):
    """로그인 쿠키를 가진 상세 렌더용 시험 클라이언트."""
    from fastapi.testclient import TestClient

    from src.app.core.security import SESSION_COOKIE_NAME, create_session, make_password
    from src.app.core.timeutil import utcnow
    from src.app.main import app
    from src.app.models.accounts import CustomUser

    user = CustomUser(
        username="detail_provenance_tester",
        password=make_password("pw-test-1234"),
        email="detail-provenance@example.com",
        nickname="상세 출처 검증",
        is_active=True,
        is_staff=False,
        is_superuser=False,
        date_joined=utcnow(),
    )
    isolated_db.add(user)
    isolated_db.commit()
    token = create_session(user.id, user.username)
    return TestClient(app, cookies={SESSION_COOKIE_NAME: token})


class _QueryRecorder:
    """SQLAlchemy 커넥션에서 실행한 문장을 순서대로 모읍니다."""

    def __init__(self, session):
        self.connection = session.get_bind()
        self.statements: list[str] = []

    def _record(self, conn, cursor, statement, parameters, context, executemany):
        self.statements.append(statement)

    def __enter__(self):
        from sqlalchemy import event

        event.listen(self.connection, "before_cursor_execute", self._record)
        return self

    def __exit__(self, *exc):
        from sqlalchemy import event

        event.remove(self.connection, "before_cursor_execute", self._record)
        return False


def test_detail_exposes_fixed_rule_provenance(provenance_bids, isolated_db):
    """qualification + rule_key 는 기준명·발행처·인용·파일명·위치를 싣는다."""
    from src.app.services import bid_queries

    detail = bid_queries.get_announcement_detail(isolated_db, provenance_bids["fixed"])
    assert detail is not None

    block = detail.get("method_reclass")
    assert block is not None
    assert block["verdict"] == "qualification"
    assert block["rule_fixed"] is True
    assert block["rule_key"] == FIXED_RULE_KEY
    assert block["standard_name"] == STANDARD_NAME
    assert block["standard_issuer"] == STANDARD_ISSUER
    assert block["standard_ref"] == STANDARD_REF
    assert block["quote"] == QUOTE
    assert block["file_name"] == FILE_NAME
    assert block["location"] == LOCATION


def test_detail_marks_manual_evaluation_when_rule_key_missing(
    provenance_bids, isolated_db, auth_client
):
    """qualification 이어도 rule_key 가 없으면 수동 평가로 안내한다."""
    from src.app.services import bid_queries

    detail = bid_queries.get_announcement_detail(isolated_db, provenance_bids["manual"])
    block = detail.get("method_reclass")
    assert block is not None
    assert block["rule_fixed"] is False
    assert block["rule_key"] is None

    body = auth_client.get(f"/bids/{provenance_bids['manual']}/").text
    assert "첨부 근거로 적격심사 재분류" in body
    assert "수동 평가가 필요합니다" in body
    assert "공고일 판 별표로 계산합니다" not in body


def test_detail_omits_block_for_not_qualification_and_missing_row(
    provenance_bids, isolated_db, auth_client
):
    """not_qualification 과 판정이 없는 공고에는 안내를 붙이지 않는다."""
    from src.app.services import bid_queries

    for key in ("not_qualification", "no_reclass"):
        detail = bid_queries.get_announcement_detail(isolated_db, provenance_bids[key])
        assert detail.get("method_reclass") is None

        body = auth_client.get(f"/bids/{provenance_bids[key]}/").text
        assert "첨부 근거로 적격심사 재분류" not in body
        assert 'id="method-reclass-provenance"' not in body


def test_rendered_detail_escapes_quote_html(provenance_bids, auth_client):
    """인용 원문의 HTML 은 이스케이프해 그대로 실행되지 않게 한다."""
    body = auth_client.get(f"/bids/{provenance_bids['escaped']}/").text

    assert "첨부 근거로 적격심사 재분류" in body
    assert "공고일 판 별표로 계산합니다" in body
    assert '<script>alert("x")</script>' not in body
    assert "&lt;script&gt;" in body


def test_detail_adds_at_most_one_query_for_provenance(provenance_bids, isolated_db):
    """재분류 근거 조회는 상세 질의를 1회만 늘리고 재분류 SELECT 도 1회다."""
    from src.app.services import bid_queries

    bids = provenance_bids
    # 테이블 존재 확인 캐시를 먼저 채워 측정에서 PRAGMA 를 제외한다.
    bid_queries.get_announcement_detail(isolated_db, bids["fixed"])

    with _QueryRecorder(isolated_db) as baseline:
        bid_queries.get_announcement_detail(isolated_db, bids["no_reclass"])
    with _QueryRecorder(isolated_db) as with_reclass:
        bid_queries.get_announcement_detail(isolated_db, bids["fixed"])

    assert len(with_reclass.statements) <= len(baseline.statements) + 1
    reclass_statements = [
        statement
        for statement in with_reclass.statements
        if "notice_method_reclassifications" in statement.lower()
    ]
    assert len(reclass_statements) == 1
