"""영향 시험 선택기(2026-12-19) 시험."""

from __future__ import annotations

import importlib.util
import json
import subprocess
from pathlib import Path


def _write(tmp_path: Path, rel: str, content: str) -> None:
    path = tmp_path / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _sample_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    _write(repo, "src/app/core.py", "def value():\n    return 1\n")
    _write(
        repo,
        "src/app/service.py",
        "from src.app.core import value\n\ndef doubled():\n    return value() * 2\n",
    )
    _write(
        repo,
        "tests/test_service.py",
        "from src.app.service import doubled\n\ndef test_doubled():\n    assert doubled() == 2\n",
    )
    _write(repo, "tests/test_other.py", "def test_other():\n    assert True\n")
    _write(repo, "tests/conftest.py", "")
    return repo


def test_impacted_tests_module_exists():
    assert importlib.util.find_spec("scripts.impacted_tests") is not None


def test_select_impacted_tests_follows_import_relation(tmp_path: Path):
    repo = _sample_repo(tmp_path)
    from scripts import impacted_tests as mod

    selected = mod.select_impacted_tests(["src/app/core.py"], repo)
    assert selected == ["tests/test_service.py"]


def test_select_impacted_tests_includes_changed_test_and_conftest(tmp_path: Path):
    repo = _sample_repo(tmp_path)
    from scripts import impacted_tests as mod

    assert mod.select_impacted_tests(["tests/test_other.py"], repo) == ["tests/test_other.py"]
    conftest_selected = mod.select_impacted_tests(["tests/conftest.py"], repo)
    assert "tests/test_service.py" in conftest_selected
    assert "tests/test_other.py" in conftest_selected


def test_empty_selection_falls_back_to_full_suite(tmp_path: Path):
    repo = _sample_repo(tmp_path)
    from scripts import impacted_tests as mod

    assert mod.select_impacted_tests(["docs/readme.md"], repo) == []
    argv = mod.pytest_argv([])
    assert "tests/" in argv
    assert "not data_assets" in argv
    result = mod.build_result(["docs/readme.md"], repo)
    assert result["fallback_full"] is True


def test_cli_json_reports_command(tmp_path: Path):
    repo = _sample_repo(tmp_path)
    from scripts import impacted_tests as mod

    args = mod.parse_arguments(["--repo", str(repo), "--changed", "src/app/core.py", "--json"])
    assert args.json is True
    result = mod.build_result(["src/app/core.py"], repo)
    assert json.dumps(result)
    assert result["impacted_tests"] == ["tests/test_service.py"]


def test_scan_covers_only_git_known_files(tmp_path: Path):
    repo = _sample_repo(tmp_path)
    _write(repo, ".gitignore", "scratch/\n")
    _write(repo, "tests/scratch/test_copy.py", "from src.app.core import value\n")
    _write(repo, "tests/test_removed.py", "from src.app.core import value\n")
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)  # noqa: S607
    subprocess.run(["git", "add", "."], cwd=repo, check=True)  # noqa: S607
    (repo / "tests/test_removed.py").unlink()
    _write(repo, "tests/test_untracked.py", "from src.app.core import value\n")
    from scripts import impacted_tests as mod

    modules, _ = mod.build_import_graph(repo)
    assert "tests.scratch.test_copy" not in modules
    assert "tests.test_removed" not in modules
    assert mod.select_impacted_tests(["src/app/core.py"], repo) == [
        "tests/test_service.py",
        "tests/test_untracked.py",
    ]
