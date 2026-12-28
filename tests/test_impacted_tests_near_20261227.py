"""영향 시험 선택기의 --near 선택지(2026-12-27) 시험."""

from __future__ import annotations

import json
from pathlib import Path

IMPORT_CORE = "from src.app.core import value\n"


def _repo(tmp_path: Path) -> Path:
    files = {
        "src/app/core.py": "def value():\n    return 1\n",
        "src/app/middle.py": IMPORT_CORE,
        "src/app/outer.py": "from src.app.middle import value\n",
        "tests/test_direct.py": IMPORT_CORE,
        "tests/test_two_steps.py": "from src.app.middle import value\n",
        "tests/test_three_steps.py": "from src.app.outer import value\n",
        "tests/e2e/test_screen.py": IMPORT_CORE,
        "tests/mysql_real/test_db.py": IMPORT_CORE,
    }
    for rel, content in files.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    return tmp_path


def _run(repo: Path, capsys, *changed: str) -> tuple[dict, str]:
    from scripts import impacted_tests as mod

    argv = ["--repo", str(repo), "--near", "--json"]
    for item in changed:
        argv += ["--changed", item]
    try:
        code = mod.main(argv)
    except SystemExit as exc:
        code = exc.code
    assert code == 0, "--near 선택지가 동작해야 합니다"
    captured = capsys.readouterr()
    return json.loads(captured.out), captured.err


def test_near_drops_far_and_slow_tests_and_reports_count(tmp_path: Path, capsys):
    result, err = _run(_repo(tmp_path), capsys, "src/app/core.py")

    assert result["impacted_tests"] == ["tests/test_direct.py", "tests/test_two_steps.py"]
    assert result["omitted_tests"] == 3
    assert "3개를 뺐습니다" in err


def test_near_keeps_changed_e2e_test_itself(tmp_path: Path, capsys):
    result, _ = _run(_repo(tmp_path), capsys, "tests/e2e/test_screen.py")

    assert result["impacted_tests"] == ["tests/e2e/test_screen.py"]
    assert result["omitted_tests"] == 0


def test_near_with_conftest_change_omits_only_slow_folders(tmp_path: Path, capsys):
    result, _ = _run(_repo(tmp_path), capsys, "tests/conftest.py")

    assert result["impacted_tests"] == [
        "tests/test_direct.py",
        "tests/test_three_steps.py",
        "tests/test_two_steps.py",
    ]
    assert result["omitted_tests"] == 2


def test_near_without_selection_falls_back_to_full_suite(tmp_path: Path, capsys):
    result, err = _run(_repo(tmp_path), capsys, "docs/readme.md")

    assert result["fallback_full"] is True
    assert "tests/" in result["command"]
    assert "전량 시험" in err


def test_near_when_all_selected_tests_are_omitted_falls_back_to_full_suite(tmp_path: Path, capsys):
    repo = tmp_path
    files = {
        "src/app/screen.py": "def draw():\n    return 1\n",
        "tests/e2e/test_screen.py": "from src.app.screen import draw\n",
    }
    for rel, content in files.items():
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    result, err = _run(repo, capsys, "src/app/screen.py")

    assert result["impacted_tests"] == []
    assert result["omitted_tests"] == 1
    assert result["fallback_full"] is True
    assert "tests/" in result["command"]
    assert "전량 시험" in err
