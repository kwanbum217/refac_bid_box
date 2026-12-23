"""게이트 13 훅 우회 재검사 회귀 시험(2026-12-23).

`git commit --no-verify` 등으로 pre-commit 훅을 건너뛴 커밋도 병합 전에
서식, YAML/TOML 파싱, 병합 표식, 끝 공백/개행, 비밀값(브랜치 전 커밋과
병합 커밋 차이)을 다시 검사해 막아야 합니다. 서식과 비밀값 시험은 실제
ruff 와 실제 gitleaks 실행 파일로 돕니다.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

import pytest

REAL_GITLEAKS = shutil.which("gitleaks")
GITLEAKS_SKIP_REASON = "gitleaks 바이너리가 없는 CI 환경이라 실제 gitleaks 시험을 건너뜁니다"

# Default gitleaks github-pat 규칙이 탐지하는 가짜 값입니다.
MAIN_ORIGIN_LEAK = "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"
MERGE_LEAK = "ghp_" + "Z9y8X7w6V5u4T3s2R1q0P9o8N7m6L5k4J3i2"
HISTORY_LEAK = "ghp_" + "Q1w2E3r4T5y6U7i8O9p0A1s2D3f4G5h6J7k8"

NOOP_GITLEAKS_STUB = """\
import sys
from pathlib import Path

args = sys.argv[1:]
for index, value in enumerate(args):
    if value == "--report-path" and index + 1 < len(args):
        Path(args[index + 1]).write_text("[]", encoding="utf-8")
sys.exit(0)
"""


def _run(
    argv: list[str], cwd: Path, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - 고정 인자 목록으로 시험용 명령만 실행합니다
        argv,
        cwd=str(cwd),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
        check=False,
        env=env,
    )


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    proc = _run(["git", *args], cwd)
    assert proc.returncode == 0, proc.stderr or proc.stdout
    return proc


def _executable(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


def _tool(bin_dir: Path, name: str, body: str) -> Path:
    bin_dir.mkdir(parents=True, exist_ok=True)
    impl = _executable(bin_dir / f"{name}_impl.py", body)
    if os.name == "nt":
        cmd = bin_dir / f"{name}.cmd"
        cmd.write_bytes(f'@"{sys.executable}" "{impl}" %*\r\n'.encode())
        return cmd
    script = bin_dir / name
    script.write_text(f"#!{sys.executable}\n{body}", encoding="utf-8")
    script.chmod(script.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return script


def _real_ruff_path() -> Path:
    candidates = [
        Path(sys.executable).parent / ("ruff.exe" if os.name == "nt" else "ruff"),
        Path(sys.executable).parent / "ruff.exe",
        Path(sys.executable).parent / "ruff",
    ]
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    found = shutil.which("ruff")
    if found:
        return Path(found)
    raise AssertionError("ruff 는 개발 의존성이므로 시험 환경에 반드시 있어야 합니다")


def _install_real_tools(tmp_path: Path, monkeypatch: Any) -> None:
    import scripts.orca_level1_gate as gate

    ruff_dir = _real_ruff_path().parent
    monkeypatch.setenv("PATH", f"{ruff_dir}{os.pathsep}{os.environ.get('PATH', '')}")
    if REAL_GITLEAKS is None:
        noop = _tool(tmp_path / "fallback_bin", "gitleaks", NOOP_GITLEAKS_STUB)
        real_find = gate._precommit_find_tool

        def fallback_find(name: str) -> str | None:
            if name == "gitleaks":
                return str(noop)
            return real_find(name)

        monkeypatch.setattr(gate, "_precommit_find_tool", fallback_find)


def _commit(repo: Path, message: str) -> None:
    _git(repo, "add", ".")
    _git(repo, "commit", "--no-verify", "-m", message)


def _init_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "worker@example.com")
    _git(repo, "config", "user.name", "worker")
    (repo / ".pre-commit-config.yaml").write_text("repos: []\n", encoding="utf-8")
    (repo / "pyproject.toml").write_text(
        '[tool.ruff]\nline-length = 100\nextend-exclude = ["docs"]\n', encoding="utf-8"
    )
    (repo / "scripts").mkdir()
    (repo / "scripts" / "validate_agent_rules.py").write_text(
        "print('검증 통과: 12/12 건.')\n", encoding="utf-8"
    )
    (repo / "docs").mkdir()
    (repo / "docs" / "old.md").write_text("# 지울 문서\n", encoding="utf-8")
    (repo / "docs" / "rename.md").write_text("# 옮길 문서\n", encoding="utf-8")
    (repo / "README.md").write_text("# 기준\n", encoding="utf-8")
    _commit(repo, "chore: 기준 커밋")
    _git(repo, "checkout", "-b", "feature")
    return repo


def _write_capsule(tmp_path: Path, repo: Path) -> Path:
    changed = [
        line.strip()
        for line in _git(repo, "diff", "--name-only", "main...feature").stdout.splitlines()
        if line.strip()
    ]
    capsule = tmp_path / "capsules" / "task_gate13" / "capsule.yaml"
    capsule.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        "schema: ORCA_TASK_CAPSULE_V2",
        "tdd: exempt(훅 우회 재검사 임시 저장소 시험)",
        "allowed_write_files:",
        *[f'  - "{path}"' for path in changed],
        "verification_commands:",
        "  - uv run pytest tests/ -q",
        "  - uv run mypy src",
    ]
    capsule.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return capsule


def _patch_level1_commands(monkeypatch: Any) -> None:
    import scripts.orca_level1_gate as gate

    original = gate.run_command_safe

    def wrapped(cmd: list[str], cwd: Path, timeout: int) -> tuple[int, str, str, bool]:
        parts = [str(part) for part in cmd]
        cmd_str = " ".join(parts)
        if cmd and "git" in Path(str(cmd[0])).name:
            return original(cmd, cwd, timeout)
        is_ruff_format_check = "ruff" in cmd_str and "format" in parts and "--check" in parts
        if "gitleaks" in cmd_str or is_ruff_format_check:
            return original(cmd, cwd, timeout)
        if "validate_agent_rules.py" in cmd_str:
            return 0, "검증 통과: 12/12 건.", "", False
        if "pytest" in cmd_str:
            return 0, "1 passed in 0.01s", "", False
        if "mypy" in cmd_str:
            return 0, "Success: no issues found in 1 source file", "", False
        if "ruff" in cmd_str:
            return 0, "All checks passed!", "", False
        return original(cmd, cwd, timeout)

    monkeypatch.setattr(gate, "run_command_safe", wrapped)


def _run_level1_json(
    tmp_path: Path, repo: Path, monkeypatch: Any
) -> tuple[int, dict[str, Any], str]:
    import scripts.orca_level1_gate as gate

    _patch_level1_commands(monkeypatch)
    capsule = _write_capsule(tmp_path, repo)
    code, output = gate.run_level1_gate(
        base="main",
        branch="feature",
        repo=repo,
        capsule=capsule,
        as_json=True,
    )
    return code, json.loads(output), output


def test_gate13_real_ruff_blocks_unformatted_python(tmp_path: Path, monkeypatch: Any) -> None:
    _install_real_tools(tmp_path, monkeypatch)
    repo = _init_repo(tmp_path)
    target = repo / "tests" / "test_style.py"
    target.parent.mkdir()
    target.write_text("def test_style():\n    value=1\n    assert value == 1\n", encoding="utf-8")
    _commit(repo, "test: 서식 오류 커밋")

    code, data, _ = _run_level1_json(tmp_path, repo, monkeypatch)

    assert code == 1
    assert data["verdict"] == "fail"
    gate13 = data["gates"]["gate13_hook_recheck"]
    assert gate13["status"] == "fail"
    ruff_failures = [item for item in gate13["failures"] if item["check"] == "ruff-format"]
    assert ruff_failures
    assert any("tests/test_style.py" in item["file"] for item in ruff_failures)
    assert "unexpected argument" not in " ".join(item["reason"] for item in ruff_failures)


def test_gate13_real_ruff_uses_temp_cwd_and_force_exclude(tmp_path: Path, monkeypatch: Any) -> None:
    _install_real_tools(tmp_path, monkeypatch)
    repo = _init_repo(tmp_path)
    target = repo / "docs" / "excluded_bad.py"
    target.write_text("value=1\n", encoding="utf-8")
    _commit(repo, "docs: 제외 대상 서식 오류 커밋")

    code, data, _ = _run_level1_json(tmp_path, repo, monkeypatch)

    assert code == 0
    assert data["verdict"] == "pass"
    assert data["gates"]["gate13_hook_recheck"]["status"] == "pass"


def test_gate13_blocks_broken_yaml_commit(tmp_path: Path, monkeypatch: Any) -> None:
    _install_real_tools(tmp_path, monkeypatch)
    repo = _init_repo(tmp_path)
    target = repo / "docs" / "broken.yaml"
    target.write_text("key: [unclosed\n", encoding="utf-8")
    _commit(repo, "docs: 깨진 YAML 커밋")

    code, data, _ = _run_level1_json(tmp_path, repo, monkeypatch)

    assert code == 1
    assert data["verdict"] == "fail"
    gate13 = data["gates"]["gate13_hook_recheck"]
    assert gate13["status"] == "fail"
    assert any(
        item["check"] == "check-yaml" and item["file"] == "docs/broken.yaml"
        for item in gate13["failures"]
    )


def test_gate13_real_ruff_ignores_log_and_markdown_equals_lines(
    tmp_path: Path, monkeypatch: Any
) -> None:
    _install_real_tools(tmp_path, monkeypatch)
    repo = _init_repo(tmp_path)
    (repo / "tests").mkdir()
    (repo / "tests" / "test_logs.py").write_text(
        'def test_log():\n    line = "======= 34 passed ======= "\n    assert line.strip()\n',
        encoding="utf-8",
    )
    (repo / "docs" / "heading.md").write_text(
        "======= 34 passed =======\n제목\n=======\n<<<<<<< only-start\n>>>>>>> only-end\n",
        encoding="utf-8",
    )
    _commit(repo, "docs: 로그와 제목 밑줄 커밋")

    code, data, _ = _run_level1_json(tmp_path, repo, monkeypatch)

    assert code == 0
    assert data["verdict"] == "pass"
    gate13 = data["gates"]["gate13_hook_recheck"]
    assert gate13["status"] == "pass"
    assert not any(item["check"] == "check-merge-conflict" for item in gate13["failures"])


def test_gate13_blocks_real_merge_conflict_marker_commit(tmp_path: Path, monkeypatch: Any) -> None:
    _install_real_tools(tmp_path, monkeypatch)
    repo = _init_repo(tmp_path)
    target = repo / "docs" / "conflict.md"
    target.write_text("<<<<<<< HEAD\nours\n=======\ntheirs\n>>>>>>> feature\n", encoding="utf-8")
    _commit(repo, "docs: 병합 표식 커밋")

    code, data, _ = _run_level1_json(tmp_path, repo, monkeypatch)

    assert code == 1
    assert data["verdict"] == "fail"
    gate13 = data["gates"]["gate13_hook_recheck"]
    assert gate13["status"] == "fail"
    assert any(
        item["check"] == "check-merge-conflict" and item["file"] == "docs/conflict.md"
        for item in gate13["failures"]
    )


def test_gate13_skips_binary_files_without_nul_and_records_them(
    tmp_path: Path, monkeypatch: Any
) -> None:
    _install_real_tools(tmp_path, monkeypatch)
    repo = _init_repo(tmp_path)
    assets = repo / "assets"
    assets.mkdir()
    (assets / "invalid_utf8.bin").write_bytes(b"\xff\xfe\x80\x81")
    (assets / "with_nul.bin").write_bytes(b"abc\x00def")
    _commit(repo, "docs: 이진 자산 추가")

    code, data, _ = _run_level1_json(tmp_path, repo, monkeypatch)

    assert code == 0
    assert data["verdict"] == "pass"
    gate13 = data["gates"]["gate13_hook_recheck"]
    assert gate13["status"] == "pass"
    assert set(gate13["skipped_files"]) == {
        "assets/invalid_utf8.bin",
        "assets/with_nul.bin",
    }
    assert "binary:assets/invalid_utf8.bin" in gate13["skipped_checks"]
    assert "binary:assets/with_nul.bin" in gate13["skipped_checks"]


def test_gate13_preserves_crlf_bytes_and_detects_trailing_space_before_crlf(
    tmp_path: Path, monkeypatch: Any
) -> None:
    _install_real_tools(tmp_path, monkeypatch)
    repo = _init_repo(tmp_path)
    clean_crlf = repo / "docs" / "crlf.md"
    clean_bytes = b"line1\r\nline2\r\n"
    clean_crlf.write_bytes(clean_bytes)
    _commit(repo, "docs: CRLF 문서 커밋")

    code, data, _ = _run_level1_json(tmp_path, repo, monkeypatch)

    assert code == 0
    assert data["verdict"] == "pass"
    assert clean_crlf.read_bytes() == clean_bytes

    _git(repo, "checkout", "-b", "crlf-bad")
    bad_crlf = repo / "docs" / "bad_crlf.md"
    bad_crlf.write_bytes(b"line1 \r\nline2\r\n")
    _commit(repo, "docs: CRLF 끝 공백 커밋")

    import scripts.orca_level1_gate as gate

    result = gate.run_gate13_precommit_recheck(repo, "feature", "crlf-bad", ["docs/bad_crlf.md"])
    assert result.status == "fail"
    assert any(
        item["check"] == "trailing-whitespace" and item["file"] == "docs/bad_crlf.md"
        for item in result.raw_data["failures"]
    )
    assert bad_crlf.read_bytes() == b"line1 \r\nline2\r\n"


@pytest.mark.skipif(REAL_GITLEAKS is None, reason=GITLEAKS_SKIP_REASON)
def test_gate13_real_gitleaks_blocks_secret_removed_in_later_commit_without_echoing_it(
    tmp_path: Path, monkeypatch: Any
) -> None:
    _install_real_tools(tmp_path, monkeypatch)
    repo = _init_repo(tmp_path)
    target = repo / "config" / "notes.txt"
    target.parent.mkdir()
    target.write_text(f"token = {HISTORY_LEAK}\n", encoding="utf-8")
    _commit(repo, "chore: 비밀값 포함 커밋")
    target.write_text("token = redacted\n", encoding="utf-8")
    _commit(repo, "chore: 비밀값 제거 커밋")

    code, data, output = _run_level1_json(tmp_path, repo, monkeypatch)

    assert code == 1
    assert data["verdict"] == "fail"
    gate13 = data["gates"]["gate13_hook_recheck"]
    assert gate13["status"] == "fail"
    assert any(
        item["check"] == "gitleaks"
        and item["file"] == "config/notes.txt"
        and "github-pat" in item["reason"]
        for item in gate13["failures"]
    )
    assert HISTORY_LEAK not in output
    assert HISTORY_LEAK not in json.dumps(data, ensure_ascii=False)


@pytest.mark.skipif(REAL_GITLEAKS is None, reason=GITLEAKS_SKIP_REASON)
def test_gate13_real_gitleaks_blocks_merge_commit_secret_but_not_main_origin(
    tmp_path: Path, monkeypatch: Any
) -> None:
    _install_real_tools(tmp_path, monkeypatch)
    repo = _init_repo(tmp_path)
    _git(repo, "checkout", "main")
    (repo / "main_origin.txt").write_text(f"token = {MAIN_ORIGIN_LEAK}\n", encoding="utf-8")
    _commit(repo, "chore: main 기존 파일 커밋")
    _git(repo, "checkout", "feature")
    (repo / "feature_only.py").write_text("VALUE = 1\n", encoding="utf-8")
    _commit(repo, "feat: 기능 커밋")
    merge_proc = _run(["git", "merge", "--no-commit", "--no-ff", "main"], repo)
    assert merge_proc.returncode == 0, merge_proc.stderr or merge_proc.stdout
    (repo / "merge_secret.txt").write_text(f"token = {MERGE_LEAK}\n", encoding="utf-8")
    _git(repo, "add", "merge_secret.txt")
    _git(repo, "commit", "--no-verify", "-m", "merge: 병합 커밋에 비밀값 추가")
    _git(repo, "rm", "merge_secret.txt")
    _git(repo, "commit", "--no-verify", "-m", "chore: 병합 뒤 비밀값 제거")
    (repo / "docs" / "after_merge.md").write_text("# 병합 후 문서\n", encoding="utf-8")
    _commit(repo, "docs: 병합 후 문서 커밋")

    code, data, output = _run_level1_json(tmp_path, repo, monkeypatch)

    assert code == 1
    assert data["verdict"] == "fail"
    gate13 = data["gates"]["gate13_hook_recheck"]
    assert gate13["status"] == "fail"
    gitleaks_failures = [item for item in gate13["failures"] if item["check"] == "gitleaks"]
    files = {item["file"] for item in gitleaks_failures}
    assert "merge_secret.txt" in files
    assert "main_origin.txt" not in files
    assert any("github-pat" in item["reason"] for item in gitleaks_failures)
    assert MERGE_LEAK not in output
    assert MAIN_ORIGIN_LEAK not in output
    assert MERGE_LEAK not in json.dumps(data, ensure_ascii=False)
    assert MAIN_ORIGIN_LEAK not in json.dumps(data, ensure_ascii=False)


def test_gate13_blocks_when_gitleaks_cannot_execute(tmp_path: Path, monkeypatch: Any) -> None:
    import scripts.orca_level1_gate as gate

    _install_real_tools(tmp_path, monkeypatch)
    real_find = gate._precommit_find_tool

    def missing_gitleaks(name: str) -> str | None:
        if name == "gitleaks":
            return None
        return real_find(name)

    monkeypatch.setattr(gate, "_precommit_find_tool", missing_gitleaks)
    repo = _init_repo(tmp_path)
    (repo / "docs" / "note.md").write_text("# 정상 문서\n", encoding="utf-8")
    _commit(repo, "docs: 정상 문서 커밋")

    code, data, _ = _run_level1_json(tmp_path, repo, monkeypatch)

    assert code == 1
    assert data["verdict"] == "fail"
    gate13 = data["gates"]["gate13_hook_recheck"]
    assert gate13["status"] == "fail"
    assert any(
        item["check"] == "gitleaks" and "실행할 수 없" in item["reason"]
        for item in gate13["failures"]
    )


def test_gate13_real_ruff_passes_clean_branch_without_touching_tree_or_tempdir(
    tmp_path: Path, monkeypatch: Any
) -> None:
    import scripts.orca_level1_gate as gate

    _install_real_tools(tmp_path, monkeypatch)
    repo = _init_repo(tmp_path)
    (repo / "scripts" / "clean.py").write_text("VALUE = 1\n", encoding="utf-8")
    (repo / "docs" / "guide.md").write_text("# 안내\n", encoding="utf-8")
    _commit(repo, "docs: 정상 변경 커밋")
    head_before = _git(repo, "rev-parse", "HEAD").stdout.strip()
    status_before = _git(repo, "status", "--porcelain", "--untracked-files=all").stdout
    temp_before = {path.name for path in Path(tempfile.gettempdir()).glob("orca-precommit-*")}

    assert hasattr(gate, "run_gate13_precommit_recheck")
    result = gate.run_gate13_precommit_recheck(
        repo, "main", "feature", ["scripts/clean.py", "docs/guide.md"]
    )

    assert result.status == "pass"
    assert result.raw_data["failures"] == []
    assert _git(repo, "rev-parse", "HEAD").stdout.strip() == head_before
    assert _git(repo, "status", "--porcelain", "--untracked-files=all").stdout == status_before
    temp_after = {path.name for path in Path(tempfile.gettempdir()).glob("orca-precommit-*")}
    assert temp_after - temp_before == set()


def test_gate13_records_skipped_checks_for_docs_only_change(
    tmp_path: Path, monkeypatch: Any
) -> None:
    import scripts.orca_level1_gate as gate

    _install_real_tools(tmp_path, monkeypatch)
    repo = _init_repo(tmp_path)
    (repo / "docs" / "guide.md").write_text("# 정상 문서\n", encoding="utf-8")
    _commit(repo, "docs: 문서만 변경")

    assert hasattr(gate, "run_gate13_precommit_recheck")
    result = gate.run_gate13_precommit_recheck(repo, "main", "feature", ["docs/guide.md"])

    assert result.status == "pass"
    skipped = result.raw_data["skipped_checks"]
    assert "ruff-format" in skipped
    assert "check-yaml" in skipped
    assert "check-toml" in skipped
    assert any("건너뜀" in item for item in result.details)


def test_gate13_allows_deleted_and_renamed_files(tmp_path: Path, monkeypatch: Any) -> None:
    _install_real_tools(tmp_path, monkeypatch)
    repo = _init_repo(tmp_path)
    _git(repo, "rm", "docs/old.md")
    _git(repo, "mv", "docs/rename.md", "docs/moved.md")
    _commit(repo, "docs: 삭제와 이름 변경 커밋")

    code, data, _ = _run_level1_json(tmp_path, repo, monkeypatch)

    assert code == 0
    assert data["verdict"] == "pass"
    assert data["gates"]["gate13_hook_recheck"]["status"] == "pass"
