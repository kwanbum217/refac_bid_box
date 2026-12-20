"""병합 체인 시험 선택과 Level 1 게이트 실패 요약 시험(2026-12-21).

기준 코드에서는 conftest.py 같은 비시험 모듈이 자동 선택에 섞이고,
--tests 명시 시에도 자동 목록이 덧붙으며, 게이트 실패 detail 에 원인이
빠집니다. 모든 시험은 임시 Git 저장소와 가짜 게이트 스크립트로만 실행합니다.
"""

from __future__ import annotations

import importlib
import json
import subprocess
from pathlib import Path

import pytest


def _git(repo: Path, *args: str) -> None:
    proc = subprocess.run(  # noqa: S603 - 고정 인자 목록으로 시험용 git 만 실행합니다
        ["git", *args],  # noqa: S607 - PATH 의 git 을 호출합니다
        cwd=str(repo),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr


def _init_repo_with_branch(tmp_path: Path, branch: str, files: dict[str, str]) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "worker@example.com")
    _git(repo, "config", "user.name", "worker")
    (repo / "README.md").write_text("base\n", encoding="utf-8")
    _git(repo, "add", "--", "README.md")
    _git(repo, "commit", "-q", "-m", "chore: 기준 커밋")
    _git(repo, "checkout", "-q", "-b", branch)
    for rel, content in files.items():
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    _git(repo, "add", "--", "tests/")
    _git(repo, "commit", "-q", "-m", "test: 시험 파일 추가")
    return repo


def test_derive_tests_selects_only_test_modules(tmp_path: Path) -> None:
    module = importlib.import_module("scripts.orca_merge_chain")
    repo = _init_repo_with_branch(
        tmp_path,
        "feature",
        {
            "tests/conftest.py": "import pytest\n",
            "tests/__init__.py": "",
            "tests/helpers.py": "VALUE = 1\n",
            "tests/test_alpha.py": "def test_ok():\n    assert True\n",
            "tests/sub/test_beta_test.py": "def test_ok():\n    assert True\n",
        },
    )
    base = "main"
    selected = module.derive_tests(repo, base, "feature", [])
    assert sorted(selected) == ["tests/sub/test_beta_test.py", "tests/test_alpha.py"]


def test_derive_tests_explicit_tests_disable_auto_selection(tmp_path: Path) -> None:
    module = importlib.import_module("scripts.orca_merge_chain")
    repo = _init_repo_with_branch(
        tmp_path,
        "feature",
        {
            "tests/test_alpha.py": "def test_ok():\n    assert True\n",
            "tests/test_explicit.py": "def test_ok():\n    assert True\n",
        },
    )
    base = "main"
    selected = module.derive_tests(repo, base, "feature", ["tests/test_explicit.py"])
    assert selected == ["tests/test_explicit.py"]


def test_conftest_only_change_passes_no_tests_and_keeps_verify(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = importlib.import_module("scripts.orca_merge_chain")
    repo = _init_repo_with_branch(tmp_path, "feature", {"tests/conftest.py": "import pytest\n"})
    base = "main"
    assert module.derive_tests(repo, base, "feature", []) == []

    scripts = repo / "scripts"
    scripts.mkdir()
    argv_file = tmp_path / "argv.json"
    fake_level1 = scripts / "orca_level1_gate.py"
    fake_level1.write_text(
        "import json, os, sys\n"
        "from pathlib import Path\n"
        "Path(os.environ['FAKE_ARGV_FILE']).write_text(json.dumps(sys.argv[1:]), encoding='utf-8')\n"
        "print(json.dumps({'verdict': 'pass', 'gates': {}}))\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("FAKE_ARGV_FILE", str(argv_file))
    module.run_level1_gate(
        repo,
        repo,
        base,
        "feature",
        "capsule.yaml",
        [],
        ["uv run pytest tests/conftest.py -q"],
    )
    argv = json.loads(argv_file.read_text(encoding="utf-8"))
    assert "--tests" not in argv
    assert "--verify" in argv
    assert "uv run pytest tests/conftest.py -q" in argv


def test_level1_failure_detail_includes_summary_and_failed_targets(
    tmp_path: Path,
) -> None:
    module = importlib.import_module("scripts.orca_merge_chain")
    repo = tmp_path / "repo"
    scripts = repo / "scripts"
    scripts.mkdir(parents=True)
    payload = {
        "verdict": "fail",
        "gates": {
            "gate3_tests": {
                "name": "게이트 3 테스트",
                "status": "fail",
                "summary": "검증 명령 1건 실행: 실패 발생",
                "results": [
                    {
                        "target": "tests/conftest.py",
                        "exit_code": 5,
                        "failed_nodes": [f"tests/conftest.py::case_{index}" for index in range(7)],
                    }
                ],
            }
        },
    }
    (scripts / "orca_level1_gate.py").write_text(
        f"import json\nprint(json.dumps({payload!r}))\n",
        encoding="utf-8",
    )
    with pytest.raises(module.ChainError) as exc_info:
        module.run_level1_gate(
            repo,
            repo,
            "main",
            "feature",
            "capsule.yaml",
            [],
            [],
        )
    detail = exc_info.value.detail
    assert "검증 명령 1건 실행: 실패 발생" in detail
    assert "tests/conftest.py" in detail
    assert "exit=5" in detail
    assert "tests/conftest.py::case_0" in detail
    assert "tests/conftest.py::case_4" in detail
    assert "tests/conftest.py::case_6" not in detail
