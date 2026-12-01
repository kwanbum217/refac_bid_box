"""CHATBOT_UI_ENABLED 토글의 화면·경로 차단 동작을 검증합니다.

설계서 docs/design/ai_bid_copilot_stages_design_20261130.md 5.1 절 기준입니다.
기본값 True 에서는 기존 화면이 그대로 보이고, False 에서는 관리자(is_staff)만
메뉴와 화면·API 에 접근할 수 있어야 합니다.
"""

from __future__ import annotations

PASSWORD = "StrongPass123!!"  # noqa: S105 - 시험용 계정 비밀번호이며 실제 비밀값이 아님

SIGNUP_PAYLOAD = {
    "password1": PASSWORD,
    "password2": PASSWORD,
    "nickname": "토글 테스터",
    "birth_date": "1999-05-17",
    "gender": "F",
    "agree_terms": True,
    "agree_privacy": True,
}


def _signup_and_login(client, username: str) -> int:
    payload = {**SIGNUP_PAYLOAD, "username": username, "email": f"{username}@example.com"}
    signup = client.post("/api/v1/accounts/signup", json=payload)
    assert signup.status_code == 200, signup.text
    login = client.post(
        "/api/v1/accounts/login",
        json={"username": username, "password": PASSWORD},
    )
    assert login.status_code == 200, login.text
    return int(signup.json()["id"])


def _promote_staff(db, user_id: int) -> None:
    from src.app.models.accounts import CustomUser

    user = db.get(CustomUser, user_id)
    assert user is not None
    user.is_staff = True
    db.commit()


def _set_toggle(monkeypatch, enabled: bool) -> None:
    """기준 코드에는 없는 설정이라 raising=False 로 두어 단언까지 진행합니다."""
    from src.app.core.config import settings

    monkeypatch.setattr(settings, "CHATBOT_UI_ENABLED", enabled, raising=False)


def test_menu_and_shortcut_visible_when_enabled(client, isolated_db, monkeypatch):
    _set_toggle(monkeypatch, True)
    _signup_and_login(client, "toggle-on-user")

    response = client.get("/")

    assert response.status_code == 200
    assert "AI 어드바이저" in response.text
    assert "/chatbot/" in response.text


def test_menu_and_shortcut_hidden_when_disabled(client, isolated_db, monkeypatch):
    _signup_and_login(client, "toggle-off-user")
    _set_toggle(monkeypatch, False)

    response = client.get("/")

    assert response.status_code == 200
    assert "AI 어드바이저" not in response.text
    assert "/chatbot/" not in response.text


def test_chat_pages_blocked_when_disabled(client, monkeypatch):
    _set_toggle(monkeypatch, False)

    assert client.get("/chatbot/").status_code == 404
    assert client.get("/chat/").status_code == 404


def test_chatbot_api_blocked_when_disabled(client, monkeypatch):
    _set_toggle(monkeypatch, False)

    assert client.post("/api/v1/chatbot/session/new").status_code == 404


def test_staff_keeps_access_when_disabled(client, isolated_db, monkeypatch):
    user_id = _signup_and_login(client, "toggle-staff-user")
    _promote_staff(isolated_db, user_id)
    _set_toggle(monkeypatch, False)

    home = client.get("/")
    assert home.status_code == 200
    assert "AI 어드바이저" in home.text

    page = client.get("/chatbot/")
    assert page.status_code != 404
    assert page.status_code == 200

    api = client.post("/api/v1/chatbot/session/new")
    assert api.status_code == 200
