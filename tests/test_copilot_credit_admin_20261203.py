"""코파일럿 크레딧 관리자 지급·조정·조회 API 와 운영 지급 스크립트 시험.

설계 정본: `docs/design/copilot_credit_plan_20261203.md` 3.2·3.8·7.3·8.3.

기준 코드에는 관리자 크레딧 라우트와 스크립트가 없으므로 각 시험이 404 또는
파일 부재 단언으로 실패합니다(수집 오류 아님). SQLite 인메모리 DB 만 쓰고
운영 DB·MySQL·Redis·Docker 에 붙지 않습니다.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import sessionmaker

from src.app.core.security import SESSION_COOKIE_NAME, create_session, make_password
from src.app.core.timeutil import utcnow
from src.app.main import app
from src.app.models.accounts import CustomUser
from src.app.models.copilot import BillingCreditLedger

SCRIPT_PATH = Path(__file__).resolve().parents[1] / "scripts" / "copilot_grant_credits.py"
HISTORY_URL = "/api/v1/copilot/admin/credits"
GRANT_URL = "/api/v1/copilot/admin/credits/grant"
ADJUST_URL = "/api/v1/copilot/admin/credits/adjust"


def _make_user(
    db: Any,
    username: str,
    *,
    is_staff: bool = False,
    is_active: bool = True,
) -> tuple[int, str]:
    user = CustomUser(
        username=username,
        password=make_password("pw-credit-1234"),
        email=f"{username}@example.com",
        nickname=username,
        is_active=is_active,
        is_staff=is_staff,
        is_superuser=False,
        date_joined=utcnow(),
    )
    db.add(user)
    db.commit()
    return int(user.id), user.username


def _login(user_id: int, username: str) -> TestClient:
    token = create_session(user_id, username)
    return TestClient(app, cookies={SESSION_COOKIE_NAME: token})


@pytest.fixture
def admin_client(isolated_db: Any) -> tuple[TestClient, int, int]:
    staff_id, staff_name = _make_user(isolated_db, "credit-staff", is_staff=True)
    member_id, _ = _make_user(isolated_db, "credit-member")
    return _login(staff_id, staff_name), staff_id, member_id


def _ledger_rows(db: Any) -> int:
    rows = int(db.scalar(select(func.count()).select_from(BillingCreditLedger)) or 0)
    db.rollback()
    return rows


def _grant_payload(user_id: int, *, units: int = 5, key: str = "grant-key-1") -> dict[str, Any]:
    return {
        "user_id": user_id,
        "units": units,
        "memo": "시험 지급",
        "idempotency_key": key,
    }


def _adjust_payload(user_id: int, *, delta: int = 3, key: str = "adjust-key-1") -> dict[str, Any]:
    return {
        "user_id": user_id,
        "delta": delta,
        "memo": "시험 조정",
        "idempotency_key": key,
    }


def _load_script() -> ModuleType:
    assert SCRIPT_PATH.is_file(), f"지급 스크립트가 없습니다: {SCRIPT_PATH}"
    spec = importlib.util.spec_from_file_location("copilot_grant_credits_under_test", SCRIPT_PATH)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_admin_requires_staff(isolated_db: Any) -> None:
    """비로그인 401, 일반 회원 403, 비활성 staff 401 이고 원장 행은 0 이다."""
    member_id, member_name = _make_user(isolated_db, "credit-plain")

    anonymous = TestClient(app)
    assert anonymous.get(HISTORY_URL, params={"user_id": member_id}).status_code == 401
    assert anonymous.post(GRANT_URL, json=_grant_payload(member_id)).status_code == 401
    assert anonymous.post(ADJUST_URL, json=_adjust_payload(member_id)).status_code == 401

    member_client = _login(member_id, member_name)
    assert member_client.get(HISTORY_URL, params={"user_id": member_id}).status_code == 403
    assert member_client.post(GRANT_URL, json=_grant_payload(member_id)).status_code == 403
    assert member_client.post(ADJUST_URL, json=_adjust_payload(member_id)).status_code == 403

    inactive_id, inactive_name = _make_user(
        isolated_db, "credit-inactive-staff", is_staff=True, is_active=False
    )
    inactive_client = _login(inactive_id, inactive_name)
    assert inactive_client.get(HISTORY_URL, params={"user_id": member_id}).status_code == 401
    assert _ledger_rows(isolated_db) == 0


def test_admin_grant_and_history(admin_client: tuple[TestClient, int, int]) -> None:
    """staff 가 지급하면 잔액과 내역이 원장과 일치한다."""
    client, staff_id, member_id = admin_client
    response = client.post(GRANT_URL, json=_grant_payload(member_id, units=5))
    assert response.status_code == 200
    body = response.json()
    assert body["duplicated"] is False
    assert body["balance"] == 5
    entry = body["entry"]
    assert entry["kind"] == "grant"
    assert entry["delta"] == 5
    assert entry["memo"] == "시험 지급"

    history = client.get(HISTORY_URL, params={"user_id": member_id})
    assert history.status_code == 200
    payload = history.json()
    assert payload["user_id"] == member_id
    assert payload["balance"] == 5
    assert [item["id"] for item in payload["entries"]] == [entry["id"]]
    assert set(payload["entries"][0]) == {
        "id",
        "kind",
        "delta",
        "feature",
        "bid_ntce_no",
        "bid_ntce_ord",
        "memo",
        "created_at",
    }

    stored = client.get(HISTORY_URL, params={"user_id": staff_id}).json()
    assert stored["balance"] == 0
    assert stored["entries"] == []


def test_admin_grant_duplicate_key(
    admin_client: tuple[TestClient, int, int], isolated_db: Any
) -> None:
    """같은 멱등 키 재요청은 원장 행을 늘리지 않고 기존 entry 를 돌려준다."""
    client, _, member_id = admin_client
    first = client.post(GRANT_URL, json=_grant_payload(member_id, units=4, key="dup-grant"))
    second = client.post(GRANT_URL, json=_grant_payload(member_id, units=4, key="dup-grant"))
    assert first.status_code == 200
    assert second.status_code == 200
    assert second.json()["duplicated"] is True
    assert second.json()["entry"]["id"] == first.json()["entry"]["id"]
    assert second.json()["balance"] == 4
    assert _ledger_rows(isolated_db) == 1


def test_admin_grant_conflicting_key(
    admin_client: tuple[TestClient, int, int], isolated_db: Any
) -> None:
    """같은 키에 다른 units 를 보내면 409 이고 행은 1개다."""
    client, _, member_id = admin_client
    assert (
        client.post(GRANT_URL, json=_grant_payload(member_id, units=4, key="conflict")).status_code
        == 200
    )
    response = client.post(GRANT_URL, json=_grant_payload(member_id, units=9, key="conflict"))
    assert response.status_code == 409
    assert _ledger_rows(isolated_db) == 1


def test_admin_adjust_and_duplicate_key(
    admin_client: tuple[TestClient, int, int], isolated_db: Any
) -> None:
    """조정 +3 뒤 같은 키 재요청은 1행, 같은 키에 -3 은 409 다."""
    client, _, member_id = admin_client
    first = client.post(ADJUST_URL, json=_adjust_payload(member_id, delta=3, key="adj"))
    assert first.status_code == 200
    assert first.json()["balance"] == 3
    assert first.json()["entry"]["kind"] == "adjust"

    duplicate = client.post(ADJUST_URL, json=_adjust_payload(member_id, delta=3, key="adj"))
    assert duplicate.status_code == 200
    assert duplicate.json()["duplicated"] is True
    assert duplicate.json()["entry"]["id"] == first.json()["entry"]["id"]

    conflict = client.post(ADJUST_URL, json=_adjust_payload(member_id, delta=-3, key="adj"))
    assert conflict.status_code == 409
    assert _ledger_rows(isolated_db) == 1


def test_admin_adjust_negative_rejected(
    admin_client: tuple[TestClient, int, int], isolated_db: Any
) -> None:
    """잔액 1 에서 -2 조정은 422 이고 행이 늘지 않는다."""
    client, _, member_id = admin_client
    assert (
        client.post(GRANT_URL, json=_grant_payload(member_id, units=1, key="g-neg")).status_code
        == 200
    )
    response = client.post(ADJUST_URL, json=_adjust_payload(member_id, delta=-2, key="a-neg"))
    assert response.status_code == 422
    assert _ledger_rows(isolated_db) == 1


def test_admin_adjust_zero_rejected(admin_client: tuple[TestClient, int, int]) -> None:
    """delta 0 은 422 다."""
    client, _, member_id = admin_client
    response = client.post(ADJUST_URL, json=_adjust_payload(member_id, delta=0))
    assert response.status_code == 422


def test_admin_range_rejected(admin_client: tuple[TestClient, int, int], isolated_db: Any) -> None:
    """units 1~1000, delta -1000~1000 밖은 422 이다."""
    client, _, member_id = admin_client
    assert client.post(GRANT_URL, json=_grant_payload(member_id, units=0)).status_code == 422
    assert client.post(GRANT_URL, json=_grant_payload(member_id, units=1001)).status_code == 422
    assert client.post(ADJUST_URL, json=_adjust_payload(member_id, delta=1001)).status_code == 422
    assert client.post(ADJUST_URL, json=_adjust_payload(member_id, delta=-1001)).status_code == 422
    assert _ledger_rows(isolated_db) == 0


def test_admin_unknown_member_404(admin_client: tuple[TestClient, int, int]) -> None:
    """없는 회원 지급·조정·조회는 404 다."""
    client, _, _ = admin_client
    assert client.get(HISTORY_URL, params={"user_id": 999_999}).status_code == 404
    assert client.post(GRANT_URL, json=_grant_payload(999_999)).status_code == 404
    assert client.post(ADJUST_URL, json=_adjust_payload(999_999)).status_code == 404


def test_grant_script_dry_run(isolated_db: Any, capsys: pytest.CaptureFixture[str]) -> None:
    """스크립트는 기본 dry-run 이며 DB 행을 만들지 않는다."""
    module = _load_script()
    member_id, _ = _make_user(isolated_db, "credit-script-dry")
    code = module.main(
        [
            "--user-id",
            str(member_id),
            "--units",
            "10",
            "--memo",
            "시험 지급",
            "--idempotency-key",
            "script-dry",
        ]
    )
    assert code == 0
    assert "[dry-run]" in capsys.readouterr().out
    assert _ledger_rows(isolated_db) == 0


def test_grant_script_execute(
    isolated_db: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """--execute 때만 1행을 쓰고, 같은 키 재실행은 행을 늘리지 않는다."""
    module = _load_script()
    member_id, _ = _make_user(isolated_db, "credit-script-exec")
    monkeypatch.setattr(
        module,
        "SessionLocal",
        sessionmaker(bind=isolated_db.get_bind()),
    )
    args = [
        "--user-id",
        str(member_id),
        "--units",
        "10",
        "--memo",
        "시험 지급",
        "--idempotency-key",
        "script-exec",
        "--execute",
    ]
    assert module.main(args) == 0
    isolated_db.expire_all()
    assert _ledger_rows(isolated_db) == 1
    assert module.main(args) == 0
    isolated_db.expire_all()
    assert _ledger_rows(isolated_db) == 1


def test_admin_history_default_limit_matches_design() -> None:
    from src.app.api.v1 import copilot as copilot_api

    assert copilot_api.ADMIN_CREDIT_HISTORY_DEFAULT_LIMIT == 20
