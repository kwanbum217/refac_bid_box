from __future__ import annotations

from pathlib import Path

TEMPLATES = Path(__file__).resolve().parents[1] / "src" / "app" / "templates"


def _line_with(name: str, needle: str) -> str:
    lines = (TEMPLATES / name).read_text(encoding="utf-8").splitlines()
    return next(line for line in lines if needle in line)


def test_past_case_rate_without_value_shows_dash() -> None:
    from src.app.core.templating import templates

    line = _line_with("bids/detail.html", "result.sucsf_bid_rate")
    template = templates.env.from_string(line)

    # 2026-12-06 화면 확인에서 낙찰률이 없는 과거 사례가 'None%' 로 보였다.
    assert "None" not in template.render(result={"sucsf_bid_rate": None})
    assert "-" in template.render(result={"sucsf_bid_rate": None})
    assert "88.0120%" in template.render(result={"sucsf_bid_rate": "88.0120"})


def test_sidebar_role_label_follows_account_permission() -> None:
    from src.app.core.templating import templates

    line = _line_with("base.html", "text-[10px] text-white/40 truncate")
    template = templates.env.from_string(line)

    # 마이페이지 권한이 '관리자' 인데 사이드바는 항상 '회원' 으로 보였다.
    assert "관리자" in template.render(user={"is_superuser": False, "is_staff": True})
    assert "최고 관리자" in template.render(user={"is_superuser": True, "is_staff": True})
    assert ">회원<" in template.render(user={"is_superuser": False, "is_staff": False})
