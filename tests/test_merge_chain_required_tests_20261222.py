"""자동 병합 시험 선택 보완(2026-12-22) 시험.

시험 파일 변경이 없는 브랜치가 backend_pytest 를 요구할 때 Capsule 의 pytest
대상 시험 파일, 없으면 impacted_tests 선택 결과를 Level 1 게이트로 넘기는지
확인합니다. Capsule 문자열 해석은 게이트 파서를 그대로 쓰고, 저장소에 실제로
있는 tests/ 아래 시험 파일만 받습니다.
"""

from __future__ import annotations

import importlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REAL_MERGE_CHAIN = Path(__file__).resolve().parents[1] / "scripts" / "orca_merge_chain.py"


def _git(repo: Path, *args: str) -> None:
    proc = subprocess.run(  # noqa: S603 - 고정 인자 목록으로 시험용 git 만 실행합니다
        ["git", *args],  # noqa: S607 - PATH 의 git 을 호출합니다
        cwd=str(repo),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout


def _make_repo(tmp_path: Path, files: dict[str, str]) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "worker@example.com")
    _git(repo, "config", "user.name", "worker")
    for rel, content in files.items():
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    _git(repo, "add", "--", ".")
    _git(repo, "commit", "-q", "-m", "chore: 기준 커밋")
    return repo


def _commit_branch(repo: Path, branch: str, changes: dict[str, str]) -> None:
    _git(repo, "checkout", "-q", "-b", branch)
    for rel, content in changes.items():
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    _git(repo, "add", "--", *changes)
    _git(repo, "commit", "-q", "-m", "docs: 시험 브랜치 변경")
    _git(repo, "checkout", "-q", "main")


def _write_capsule(tmp_path: Path, name: str, commands: list[str]) -> Path:
    capsule = tmp_path / "capsules" / name / "capsule.yaml"
    capsule.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        "schema: ORCA_TASK_CAPSULE_V2",
        "allowed_write_files:",
        '  - "docs/analysis/index.yaml"',
    ]
    if commands:
        lines.append("verification_commands:")
        for command in commands:
            escaped = command.replace("\\", "\\\\").replace('"', '\\"')
            lines.append(f'  - "{escaped}"')
    capsule.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return capsule


def test_docs_yaml_change_uses_capsule_pytest_target_files(tmp_path: Path) -> None:
    module = importlib.import_module("scripts.orca_merge_chain")
    repo = _make_repo(
        tmp_path,
        {
            "docs/analysis/index.yaml": "version: 1\n",
            "tests/test_alpha.py": "def test_alpha():\n    assert True\n",
            "tests/test_beta.py": "def test_beta():\n    assert True\n",
        },
    )
    _commit_branch(repo, "feat/docs", {"docs/analysis/index.yaml": "version: 2\n"})
    capsule = _write_capsule(
        tmp_path,
        "task_docs",
        [
            "uv run pytest tests/test_beta.py tests/test_alpha.py -q",
            "uv run mypy src",
            "uv run pytest tests/ -q -m ''not data_assets''",
        ],
    )

    selected = module.derive_tests(repo, "main", "feat/docs", [], capsule=capsule)

    assert selected == ["tests/test_beta.py", "tests/test_alpha.py"]


def test_capsule_pytest_targets_reject_outside_and_missing_paths(tmp_path: Path) -> None:
    module = importlib.import_module("scripts.orca_merge_chain")
    repo = _make_repo(
        tmp_path,
        {
            "docs/analysis/index.yaml": "version: 1\n",
            "escape.py": "VALUE = 1\n",
            "tests/test_real.py": "def test_real():\n    assert True\n",
            "tests/helpers.py": "VALUE = 1\n",
            "scripts/test_outside.py": "def test_outside():\n    assert True\n",
        },
    )
    _commit_branch(repo, "feat/docs", {"docs/analysis/index.yaml": "version: 2\n"})
    marker = tmp_path / "injected_marker"
    capsule = _write_capsule(
        tmp_path,
        "task_safety",
        [
            "uv run pytest tests/test_missing.py tests/../escape.py "
            f"scripts/test_outside.py tests/helpers.py $(touch {marker}) -q",
            "uv run pytest tests/test_real.py -q",
        ],
    )

    selected = module.derive_tests(repo, "main", "feat/docs", [], capsule=capsule)

    assert selected == ["tests/test_real.py"]
    assert not marker.exists()


def test_capsule_without_target_files_falls_back_to_impacted_tests(tmp_path: Path) -> None:
    module = importlib.import_module("scripts.orca_merge_chain")
    repo = _make_repo(
        tmp_path,
        {
            "scripts/feature.py": "VALUE = 1\n",
            "tests/test_feature.py": (
                "from scripts.feature import VALUE\n\ndef test_value():\n    assert VALUE == 1\n"
            ),
        },
    )
    _commit_branch(repo, "feat/script", {"scripts/feature.py": "VALUE = 2\n"})
    capsule = _write_capsule(
        tmp_path,
        "task_script",
        [
            "uv run pytest tests/ -q -m ''not data_assets''",
            "uv run mypy src",
        ],
    )

    selected = module.derive_tests(repo, "main", "feat/script", [], capsule=capsule)

    assert selected == ["tests/test_feature.py"]


def test_no_related_test_keeps_gate_without_tests(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = importlib.import_module("scripts.orca_merge_chain")
    argv_file = tmp_path / "argv.json"
    repo = _make_repo(
        tmp_path,
        {
            "docs/analysis/index.yaml": "version: 1\n",
            "tests/test_alpha.py": "def test_alpha():\n    assert True\n",
            "scripts/orca_level1_gate.py": (
                "import json, os, sys\n"
                "from pathlib import Path\n"
                "Path(os.environ['FAKE_GATE_ARGV']).write_text(\n"
                "    json.dumps(sys.argv[1:]), encoding='utf-8'\n"
                ")\n"
                "print(json.dumps({'verdict': 'fail', 'gates': {}}))\n"
                "sys.exit(1)\n"
            ),
        },
    )
    _commit_branch(repo, "feat/docs", {"docs/analysis/index.yaml": "version: 2\n"})
    capsule = _write_capsule(
        tmp_path,
        "task_no_tests",
        [
            "uv run pytest tests/ -q -m ''not data_assets''",
            "uv run mypy src",
        ],
    )

    selected = module.derive_tests(repo, "main", "feat/docs", [], capsule=capsule)
    assert selected == []

    monkeypatch.setenv("FAKE_GATE_ARGV", str(argv_file))
    with pytest.raises(module.ChainError):
        module.run_level1_gate(
            repo,
            repo,
            "main",
            "feat/docs",
            str(capsule),
            selected,
            ["uv run mypy src"],
        )
    argv = json.loads(argv_file.read_text(encoding="utf-8"))
    assert "--tests" not in argv
    assert "--verify" in argv


def test_other_required_capabilities_are_filled_from_capsule(tmp_path: Path) -> None:
    module = importlib.import_module("scripts.orca_merge_chain")
    repo = _make_repo(
        tmp_path,
        {
            "scripts/feature.py": "VALUE = 1\n",
            "tests/test_feature.py": (
                "from scripts.feature import VALUE\n\ndef test_value():\n    assert VALUE == 1\n"
            ),
        },
    )
    _commit_branch(repo, "feat/script", {"scripts/feature.py": "VALUE = 2\n"})
    capsule = _write_capsule(
        tmp_path,
        "task_mypy",
        [
            "uv run pytest tests/test_feature.py -q",
            "uv run mypy src",
        ],
    )

    tests = module.derive_tests(repo, "main", "feat/script", [], capsule=capsule)
    assert tests == ["tests/test_feature.py"]
    assert module.derive_verify_commands(repo, "main", "feat/script", capsule, tests, []) == [
        "uv run mypy src"
    ]
    assert module.derive_verify_commands(
        repo, "main", "feat/script", capsule, tests, ["uv run mypy src"]
    ) == ["uv run mypy src"]

    _commit_branch(repo, "feat/frontend", {"frontend/src/App.tsx": "export default 1\n"})
    frontend_capsule = _write_capsule(
        tmp_path,
        "task_frontend",
        [
            "npm --prefix frontend run test",
            "npm --prefix frontend run build",
            "uv run mypy src",
        ],
    )
    frontend_tests = module.derive_tests(
        repo, "main", "feat/frontend", [], capsule=frontend_capsule
    )
    assert frontend_tests == []
    assert (
        module.derive_verify_commands(
            repo, "main", "feat/frontend", frontend_capsule, frontend_tests, []
        )
        == []
    )
    assert module.derive_verify_commands(
        repo,
        "main",
        "feat/frontend",
        frontend_capsule,
        frontend_tests,
        ["uv run mypy src"],
    ) == [
        "uv run mypy src",
        "npm --prefix frontend run test",
        "npm --prefix frontend run build",
    ]


def test_run_chain_passes_derived_tests_to_level1_gate(tmp_path: Path) -> None:
    repo = _make_repo(
        tmp_path,
        {
            "docs/analysis/index.yaml": "version: 1\n",
            "tests/test_alpha.py": "def test_alpha():\n    assert True\n",
            "tests/test_beta.py": "def test_beta():\n    assert True\n",
            "scripts/orca_level1_gate.py": (
                "import json, os, sys\n"
                "from pathlib import Path\n"
                "Path(os.environ['FAKE_GATE_ARGV']).write_text(\n"
                "    json.dumps(sys.argv[1:]), encoding='utf-8'\n"
                ")\n"
                "print(json.dumps({'verdict': 'fail', 'gates': {}}))\n"
                "sys.exit(1)\n"
            ),
        },
    )
    worktree = tmp_path / "wt_docs"
    _git(repo, "worktree", "add", "-q", "-b", "feat/docs", str(worktree), "main")
    (worktree / "docs" / "analysis" / "index.yaml").write_text("version: 2\n", encoding="utf-8")
    _git(worktree, "add", "--", "docs/analysis/index.yaml")
    _git(worktree, "commit", "-q", "-m", "docs: 문서 수정")
    capsule = _write_capsule(
        tmp_path,
        "task_chain",
        [
            "uv run pytest tests/test_beta.py tests/test_alpha.py -q",
            "uv run pytest tests/ -q -m ''not data_assets''",
        ],
    )
    argv_file = tmp_path / "chain_gate_argv.json"
    env = dict(os.environ)
    env["FAKE_GATE_ARGV"] = str(argv_file)
    proc = subprocess.run(  # noqa: S603 - 고정 인자 목록으로 병합 체인을 실행합니다
        [
            sys.executable,
            str(REAL_MERGE_CHAIN),
            "--repo",
            str(repo),
            "--base",
            "main",
            "--capsule",
            str(capsule),
            "feat/docs",
            "--json",
        ],
        cwd=str(repo),
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
        env=env,
    )

    assert proc.returncode == 1, proc.stderr or proc.stdout
    argv = json.loads(argv_file.read_text(encoding="utf-8"))
    tests = [argv[index + 1] for index, value in enumerate(argv) if value == "--tests"]
    assert tests == ["tests/test_beta.py", "tests/test_alpha.py"]
    assert "tests/" not in tests
