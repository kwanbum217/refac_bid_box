"""웹 화면 3단계(문구·상태·접근성) 수정을 고정하는 정적 시험.

정본: .orca/capsules/task_ui_unslop_copy_a11y_20261213/capsule.yaml.
 - alert() 대신 인라인 오류(원인 + 다음 행동)를 쓴다.
 - 아이콘만 있는 버튼에는 한국어 접근성 이름(aria-label)이 있다.
 - 장식용 AI 아이콘(fa-robot, fa-wand-magic-sparkles, fa-star)을 쓰지 않는다.
 - 스크립트의 글자 크기 유틸리티는 12px 미만을 쓰지 않는다.
 - 실패 화면에는 재시도 행동이 있다.
"""

from __future__ import annotations

import re
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
TEMPLATES = PROJECT_ROOT / "src/app/templates"
SCRIPTS = PROJECT_ROOT / "src/app/static/js"
FRONTEND = PROJECT_ROOT / "frontend/src"

FORBIDDEN_DECORATIVE_ICONS = ("fa-robot", "fa-wand-magic-sparkles", "fa-star")
SUB_12PX = re.compile(r"text-\[(\d+(?:\.\d+)?)px\]")
BUTTON = re.compile(r"<button\b([^>]*)>(.*?)</button>", re.DOTALL | re.IGNORECASE)
JINJA = re.compile(r"\{\{.*?\}\}|\{%.*?%\}", re.DOTALL)
TAG = re.compile(r"<[^>]+>")


def _html_files() -> list[Path]:
    return sorted(TEMPLATES.rglob("*.html"))


def _js_files() -> list[Path]:
    return sorted(SCRIPTS.glob("*.js"))


def test_no_alert_calls_remain() -> None:
    offenders = []
    for path in _html_files() + _js_files():
        if "alert(" in path.read_text(encoding="utf-8"):
            offenders.append(str(path.relative_to(PROJECT_ROOT)))
    assert offenders == [], f"alert() 호출이 남았습니다: {offenders}"


def test_icon_only_buttons_have_accessibility_name() -> None:
    offenders = []
    for path in _html_files():
        for match in BUTTON.finditer(path.read_text(encoding="utf-8")):
            attrs, body = match.group(1), match.group(2)
            if "aria-label" in attrs or "aria-labelledby" in attrs:
                continue
            visible_text = JINJA.sub("", TAG.sub("", body)).strip()
            if visible_text:
                continue
            line = path.read_text(encoding="utf-8")[: match.start()].count("\n") + 1
            offenders.append(f"{path.relative_to(PROJECT_ROOT)}:{line}")
    assert offenders == [], f"접근성 이름이 없는 버튼이 남았습니다: {offenders}"


def test_no_decorative_ai_icons() -> None:
    sources = {path: path.read_text(encoding="utf-8") for path in _html_files() + _js_files()}
    offenders = {
        str(path.relative_to(PROJECT_ROOT)): [
            icon for icon in FORBIDDEN_DECORATIVE_ICONS if icon in source
        ]
        for path, source in sources.items()
    }
    offenders = {path: icons for path, icons in offenders.items() if icons}
    assert offenders == {}, f"장식용 AI 아이콘이 남았습니다: {offenders}"


def test_scripts_do_not_use_text_below_12px() -> None:
    offenders = []
    for path in _js_files():
        for match in SUB_12PX.finditer(path.read_text(encoding="utf-8")):
            if float(match.group(1)) < 12:
                offenders.append(f"{path.relative_to(PROJECT_ROOT)}: {match.group(0)}")
    assert offenders == [], f"12px 미만 글자 유틸리티가 남았습니다: {offenders}"


def test_login_and_signup_render_inline_error_with_next_action() -> None:
    login = (TEMPLATES / "accounts/login.html").read_text(encoding="utf-8")
    signup = (TEMPLATES / "accounts/signup.html").read_text(encoding="utf-8")

    for name, source in (("login", login), ("signup", signup)):
        assert f'id="{name}-error"' in source, f"{name} 인라인 오류 영역이 없습니다"
        assert 'role="alert"' in source, f"{name} 인라인 오류에 role=alert 가 없습니다"
        assert "다시" in source, f"{name} 오류에 다음 행동 안내가 없습니다"
        assert "text-slate-400" not in source, f"{name} 에 저대비 회색 글자가 남았습니다"


def test_failure_states_expose_retry_actions() -> None:
    detail = (TEMPLATES / "bids/detail.html").read_text(encoding="utf-8")
    compare = (TEMPLATES / "bids/compare.html").read_text(encoding="utf-8")
    chat = (SCRIPTS / "chat.js").read_text(encoding="utf-8")
    autofill = (SCRIPTS / "doc-autofill.js").read_text(encoding="utf-8")
    app = (FRONTEND / "App.tsx").read_text(encoding="utf-8")

    assert 'id="recommend-retry"' in detail
    assert "다시 시도" in detail
    assert 'id="compareRetry"' in compare
    assert "다시 불러오기" in compare
    assert 'data-chat-error-action="resend"' in chat
    assert 'data-chat-error-action="reload"' in chat
    assert "HTTP " in chat
    assert "서버에 연결하지 못했습니다" in autofill
    assert "다시 시도" in app
    assert 'role="alert"' in app
    assert "알 수 없는 오류" not in chat


def test_autofill_network_failure_does_not_invent_a_cause() -> None:
    autofill = (SCRIPTS / "doc-autofill.js").read_text(encoding="utf-8")
    blocks = re.findall(r"\.catch\(function \(\) \{(.*?)\}\)", autofill, re.DOTALL)
    assert blocks, "doc-autofill.js 에 fetch 실패 처리 .catch() 가 없습니다"
    failure_block = blocks[-1]
    assert "서버에 연결하지 못했습니다" in failure_block, "연결 실패 안내가 없습니다"
    assert "다시 시도" in failure_block, "연결 실패에 재시도 행동 안내가 없습니다"
    for invented in ("파싱", "HWP", "형식"):
        assert invented not in failure_block, (
            f"네트워크 실패에 서버가 주지 않은 원인을 지어냈습니다: {invented}"
        )
