"""첨부 수집·추출 손실 지표 시험(R-18 후속, 2026-12-03).

수집에 성공했지만 텍스트가 0건인 파일을 사유별로 나누어 세고, 공고 단위
'텍스트 있는 첨부가 하나도 없는 공고' 수와 기간 경계·관리자 권한·질의 수를
고정합니다. 스키마는 바꾸지 않으므로 기존 첨부 테이블 행만 픽스처로 넣습니다.

기준 코드의 `/api/v1/copilot/admin/metrics` 응답에는 `attachments` 키와 집계
모듈이 없어, 첨부 지표 시험은 키 부재 단언 실패로 떨어집니다(수집 오류 없이).
"""

from __future__ import annotations

import hashlib
from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event

from src.app.core.security import SESSION_COOKIE_NAME, create_session, make_password
from src.app.core.timeutil import utcnow
from src.app.main import app
from src.app.models.accounts import CustomUser
from src.app.models.attachments import BidAttachmentFile, BidAttachmentText

METRICS_URL = "/api/v1/copilot/admin/metrics"

UNSUPPORTED_ERROR = "지원하지 않는 형식(xlsx)이라 텍스트를 추출하지 않았습니다."
CORRUPT_ERROR = "텍스트를 추출하지 못했습니다: 손상된 PDF 입니다."
OTHER_ERROR = "알 수 없는 저장 오류"


def _make_user(db: Any, username: str, *, staff: bool) -> str:
    user = CustomUser(
        username=username,
        password=make_password("pw-attach-ops-1234"),
        email=f"{username}@example.com",
        nickname="첨부지표시험",
        is_active=True,
        is_staff=staff,
        is_superuser=False,
        date_joined=utcnow(),
    )
    db.add(user)
    db.commit()
    return create_session(user.id, user.username)


@pytest.fixture(autouse=True)
def _no_redis(monkeypatch: pytest.MonkeyPatch) -> None:
    """첨부 지표 시험이 외부 Redis 에 붙지 않게 요청 지표는 비활성으로 둡니다."""
    from src.app.services.copilot import metrics as copilot_metrics

    monkeypatch.setattr(copilot_metrics, "get_metrics_redis", lambda: None)


@pytest.fixture
def user_clients(isolated_db: Any) -> dict[str, TestClient]:
    staff_token = _make_user(isolated_db, "attach-ops-staff", staff=True)
    regular_token = _make_user(isolated_db, "attach-ops-regular", staff=False)
    return {
        "anonymous": TestClient(app),
        "staff": TestClient(app, cookies={SESSION_COOKIE_NAME: staff_token}),
        "regular": TestClient(app, cookies={SESSION_COOKIE_NAME: regular_token}),
    }


def _add_file(
    db: Any,
    *,
    notice_no: str,
    seq: int,
    status: str,
    fetched_at: Any,
    error: str | None = None,
    texts: int = 0,
    ordinal: str = "000",
) -> None:
    """첨부 파일 1건과 선택한 수만큼 텍스트 행을 넣습니다."""
    row = BidAttachmentFile(
        bid_ntce_no=notice_no,
        bid_ntce_ord=ordinal,
        seq=seq,
        file_name=f"{seq}.pdf",
        ext="pdf",
        size=1024,
        sha256=hashlib.sha256(f"{notice_no}-{seq}".encode()).hexdigest(),
        status=status,
        stored_path=f"{notice_no}/{ordinal}/{seq}.pdf" if status == "stored" else None,
        fetched_at=fetched_at,
        error=error,
    )
    db.add(row)
    db.flush()
    for index in range(texts):
        db.add(
            BidAttachmentText(
                file_id=row.id,
                page_or_para=index + 1,
                text=f"{notice_no} 본문 {index + 1}",
                extractor="pdfplumber",
                extracted_at=fetched_at,
            )
        )
    db.flush()


def _seed_mixed_period(db: Any) -> None:
    """분류 4종·수집 실패·공고 단위·기간 밖 파일을 한 번에 넣습니다."""
    now = utcnow()

    # N1: 텍스트 있는 첨부 1건 + 사유 3종 추출 손실 3건.
    _add_file(db, notice_no="R26BK00000001", seq=1, status="stored", fetched_at=now, texts=2)
    _add_file(
        db,
        notice_no="R26BK00000001",
        seq=2,
        status="stored",
        fetched_at=now,
        error=UNSUPPORTED_ERROR,
    )
    _add_file(
        db,
        notice_no="R26BK00000001",
        seq=3,
        status="stored",
        fetched_at=now,
        error=CORRUPT_ERROR,
    )
    _add_file(db, notice_no="R26BK00000001", seq=4, status="stored", fetched_at=now)

    # N2: 텍스트 있는 첨부가 하나도 없는 공고.
    _add_file(
        db,
        notice_no="R26BK00000002",
        seq=1,
        status="stored",
        fetched_at=now,
        error=OTHER_ERROR,
    )

    # N3: 수집 실패. 운영 경로(store.collect_notice)와 같이 마지막 시도 시각을
    # fetched_at 에 남긴 행이라 기간 집계에 들어갑니다.
    _add_file(db, notice_no="R26BK00000003", seq=1, status="failed", fetched_at=now)

    # 기간 밖(30일 전 저장)은 어떤 분류에도 들어가지 않습니다.
    _add_file(
        db,
        notice_no="R26BK00000004",
        seq=1,
        status="stored",
        fetched_at=now - timedelta(days=30),
        texts=1,
    )
    db.commit()


def _get_staff(user_clients: dict[str, TestClient], params: dict[str, Any] | None = None) -> Any:
    return user_clients["staff"].get(METRICS_URL, params=params or {})


def test_classifies_counts_reasons_and_notices(
    isolated_db: Any, user_clients: dict[str, TestClient]
) -> None:
    _seed_mixed_period(isolated_db)

    response = _get_staff(user_clients, {"days": 7})

    assert response.status_code == 200
    payload = response.json()
    attachments = payload.get("attachments")
    assert attachments is not None
    files = attachments["files"]
    assert files["total"] == 6
    assert files["stored"] == 5
    assert files["stored_with_text"] == 1
    assert files["stored_no_text"] == 4
    assert files["failed"] == 1
    assert files["failed_all_time"] == 1
    assert files["failed_untimed"] == 0
    assert files["extract_loss_rate"] == 0.8
    assert attachments["stored_no_text_reasons"] == {
        "unsupported_format": 1,
        "corrupt": 1,
        "empty_text": 1,
        "other": 1,
    }
    assert attachments["notices"]["with_stored"] == 2
    assert attachments["notices"]["without_text"] == 1
    assert attachments["notices"]["without_text_rate"] == 0.5


def test_days_filter_excludes_older_files(
    isolated_db: Any, user_clients: dict[str, TestClient]
) -> None:
    now = utcnow()
    _add_file(db=isolated_db, notice_no="R26BK00000010", seq=1, status="stored", fetched_at=now)
    _add_file(
        db=isolated_db,
        notice_no="R26BK00000011",
        seq=1,
        status="stored",
        fetched_at=now - timedelta(days=3),
        texts=1,
    )
    isolated_db.commit()

    one_day = _get_staff(user_clients, {"days": 1}).json()
    seven_days = _get_staff(user_clients, {"days": 7}).json()

    one_day_attachments = one_day.get("attachments")
    seven_day_attachments = seven_days.get("attachments")
    assert one_day_attachments is not None
    assert seven_day_attachments is not None
    assert one_day_attachments["files"]["stored"] == 1
    assert one_day_attachments["files"]["stored_no_text"] == 1
    assert seven_day_attachments["files"]["stored"] == 2
    assert seven_day_attachments["files"]["stored_with_text"] == 1


def test_period_boundary_includes_exact_edge(
    isolated_db: Any, user_clients: dict[str, TestClient]
) -> None:
    now = utcnow()
    _add_file(
        db=isolated_db,
        notice_no="R26BK00000020",
        seq=1,
        status="stored",
        fetched_at=now - timedelta(days=7) + timedelta(hours=1),
        texts=1,
    )
    _add_file(
        db=isolated_db,
        notice_no="R26BK00000021",
        seq=1,
        status="stored",
        fetched_at=now - timedelta(days=7) - timedelta(hours=1),
        texts=1,
    )
    isolated_db.commit()

    attachments = _get_staff(user_clients, {"days": 7}).json().get("attachments")

    assert attachments is not None
    assert attachments["files"]["stored"] == 1
    assert attachments["notices"]["with_stored"] == 1


def test_stored_file_with_zero_text_rows_is_separate_from_failures(
    isolated_db: Any, user_clients: dict[str, TestClient]
) -> None:
    now = utcnow()
    _add_file(
        db=isolated_db,
        notice_no="R26BK00000030",
        seq=1,
        status="stored",
        fetched_at=now,
    )
    _add_file(
        db=isolated_db,
        notice_no="R26BK00000030",
        seq=2,
        status="failed",
        fetched_at=now,
    )
    isolated_db.commit()

    attachments = _get_staff(user_clients, {"days": 7}).json().get("attachments")

    assert attachments is not None
    files = attachments["files"]
    assert files["stored"] == 1
    assert files["stored_no_text"] == 1
    assert files["failed"] == 1


def test_legacy_failed_without_timestamp_is_exposed_cumulatively(
    isolated_db: Any, user_clients: dict[str, TestClient]
) -> None:
    """시각이 없는 과거 실패 행도 누적 필드에서 사라지지 않습니다."""
    _add_file(
        db=isolated_db,
        notice_no="R26BK00000031",
        seq=1,
        status="failed",
        fetched_at=None,
    )
    isolated_db.commit()

    attachments = _get_staff(user_clients, {"days": 7}).json().get("attachments")

    assert attachments is not None
    files = attachments["files"]
    assert files["failed"] == 0
    assert files.get("failed_all_time") == 1
    assert files.get("failed_untimed") == 1


def test_operating_failure_path_is_counted_in_period(
    isolated_db: Any, user_clients: dict[str, TestClient], tmp_path: Any
) -> None:
    """store.collect_notice 가 만든 실패 행을 기간 지표가 셉니다."""
    import httpx

    from src.app.services.attachments.store import collect_notice

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, content=b"boom")

    raw_data = {"ntceSpecDocUrl1": "https://www.g2b.go.kr/files/1", "ntceSpecFileNm1": "공고문.pdf"}
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        result = collect_notice(
            isolated_db,
            bid_ntce_no="R26BK00000032",
            bid_ntce_ord="000",
            raw_data=raw_data,
            client=client,
            storage_root=tmp_path,
            now=utcnow(),
        )

    assert result.failed == (1,)
    attachments = _get_staff(user_clients, {"days": 1}).json().get("attachments")

    assert attachments is not None
    files = attachments["files"]
    assert files["failed"] == 1
    assert files["failed_all_time"] == 1
    assert files["failed_untimed"] == 0


def test_requires_authentication(user_clients: dict[str, TestClient]) -> None:
    assert user_clients["anonymous"].get(METRICS_URL).status_code == 401


def test_rejects_non_staff(user_clients: dict[str, TestClient]) -> None:
    assert user_clients["regular"].get(METRICS_URL).status_code == 403


@pytest.mark.parametrize("days", [0, 36])
def test_rejects_days_out_of_range(user_clients: dict[str, TestClient], days: int) -> None:
    assert user_clients["staff"].get(METRICS_URL, params={"days": days}).status_code == 422


def test_aggregation_uses_two_attachment_queries(
    isolated_db: Any, user_clients: dict[str, TestClient]
) -> None:
    _seed_mixed_period(isolated_db)
    bind = isolated_db.get_bind()
    statements: list[str] = []

    def _capture(conn: Any, cursor: Any, statement: str, *args: Any) -> None:
        if "bid_attachment_files" in statement:
            statements.append(statement)

    event.listen(bind, "before_cursor_execute", _capture)
    try:
        response = _get_staff(user_clients, {"days": 7})
    finally:
        event.remove(bind, "before_cursor_execute", _capture)

    assert response.status_code == 200
    assert len(statements) == 2
