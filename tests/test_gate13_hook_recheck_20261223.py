"""게이트 13 훅 우회 재검사 회귀 시험(2026-12-23).

`git commit --no-verify` 등으로 pre-commit 훅을 건너뛴 커밋도 병합 전에
서식, YAML/TOML 파싱, 병합 표식, 끝 공백/개행, 비밀값(브랜치 전 커밋)을
다시 검사해 막아야 합니다.
"""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

LEAK_MARKER = "FAKE_SECRET_MARKER_ABC123"

RUFF_STUB = """\
import sys
from pathlib import Path

args = sys.argv[1:]
if "format" not in args or "--check" not in args:
    print("All checks passed!")
    sys.exit(0)
files = []
for arg in args:
    if arg.startswith("-"):
        continue
    path = Path(arg)
    if path.suffix in {".py", ".pyi"} and path.is_file():
        files.append(path)
bad = []
for path in files:
    text = path.read_text(encoding="utf-8", errors="replace")
    if "UNFORMATTED_MARKER" in text:
        bad.append(str(path))
if bad:
    for item in bad:
        print(f"Would reformat: {item}")
    sys.exit(1)
sys.exit(0)
"""

GITLEAKS_STUB = """\
import json
import subprocess
import sys
from pathlib import Path

TOKEN = "__MARKER__"
args = sys.argv[1:]
report_path = None
log_opts = None
repo = "."
index = 0
while index < len(args):
    value = args[index]
    if value == "--report-path":
        report_path = args[index + 1]
        index += 2
        continue
    if value == "--log-opts":
        log_opts = args[index + 1]
        index += 2
        continue
    if value in ("--config", "--report-format"):
        index += 2
        continue
    if value.startswith("--"):
        index += 1
        continue
    repo = value
    index += 1
log_args = ["git", "-C", repo, "log", "-p", "--format=commit %H"]
if log_opts:
    log_args.extend(log_opts.split())
proc = subprocess.run(log_args, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)
findings = []
current_file = "(unknown)"
for line in proc.stdout.splitlines():
    if line.startswith("+++ b/"):
        current_file = line[len("+++ b/") :]
    elif line.startswith("+") and not line.startswith("+++") and TOKEN in line:
        findings.append(
            {
                "RuleID": "fake-secret-rule",
                "File": current_file,
                "Secret": line.lstrip("+").strip(),
                "Match": TOKEN,
            }
        )
if findings:
    print(f"leak secret={TOKEN}")
    print(f"leak secret={TOKEN}", file=sys.stderr)
if report_path:
    Path(report_path).write_text(json.dumps(findings), encoding="utf-8")
sys.exit(1 if findings else 0)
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
    (repo / ".gitleaks.toml").write_text('title = "test"\n', encoding="utf-8")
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


def _install_fake_tools(
    tmp_path: Path, monkeypatch: Any, *, missing_gitleaks: bool = False
) -> None:
    import scripts.orca_level1_gate as gate

    ruff_exe = _tool(tmp_path / "bin", "ruff", RUFF_STUB)
    gitleaks_exe = _tool(
        tmp_path / "bin", "gitleaks", GITLEAKS_STUB.replace("__MARKER__", LEAK_MARKER)
    )
    real_find = gate._precommit_find_tool

    def fake_find(name: str) -> str | None:
        if name == "gitleaks":
            return None if missing_gitleaks else str(gitleaks_exe)
        return real_find(name)

    monkeypatch.setattr(gate, "_precommit_find_tool", fake_find, raising=False)
    monkeypatch.setattr(
        gate, "_precommit_ruff_command", lambda repo: [str(ruff_exe)], raising=False
    )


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


def test_gate13_blocks_unformatted_python_commit(tmp_path: Path, monkeypatch: Any) -> None:
    _install_fake_tools(tmp_path, monkeypatch)
    repo = _init_repo(tmp_path)
    target = repo / "tests" / "test_style.py"
    target.parent.mkdir()
    target.write_text("def test_style():\n    assert UNFORMATTED_MARKER == 1\n", encoding="utf-8")
    _commit(repo, "test: 서식 오류 커밋")

    code, data, _ = _run_level1_json(tmp_path, repo, monkeypatch)

    assert code == 1
    assert data["verdict"] == "fail"
    gate13 = data["gates"]["gate13_hook_recheck"]
    assert gate13["status"] == "fail"
    assert any(
        item["check"] == "ruff-format" and "tests/test_style.py" in item["file"]
        for item in gate13["failures"]
    )


def test_gate13_blocks_broken_yaml_commit(tmp_path: Path, monkeypatch: Any) -> None:
    _install_fake_tools(tmp_path, monkeypatch)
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


def test_gate13_blocks_merge_conflict_marker_commit(tmp_path: Path, monkeypatch: Any) -> None:
    _install_fake_tools(tmp_path, monkeypatch)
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


def test_gate13_blocks_secret_removed_in_later_commit_without_echoing_it(
    tmp_path: Path, monkeypatch: Any
) -> None:
    _install_fake_tools(tmp_path, monkeypatch)
    repo = _init_repo(tmp_path)
    target = repo / "config" / "notes.txt"
    target.parent.mkdir()
    target.write_text(f"token = {LEAK_MARKER}\n", encoding="utf-8")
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
        and "fake-secret-rule" in item["reason"]
        for item in gate13["failures"]
    )
    assert LEAK_MARKER not in output
    assert LEAK_MARKER not in json.dumps(data, ensure_ascii=False)


def test_gate13_blocks_when_gitleaks_cannot_execute(tmp_path: Path, monkeypatch: Any) -> None:
    _install_fake_tools(tmp_path, monkeypatch, missing_gitleaks=True)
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


def test_gate13_passes_normal_branch_without_touching_worktree_or_tempdir(
    tmp_path: Path, monkeypatch: Any
) -> None:
    import scripts.orca_level1_gate as gate

    _install_fake_tools(tmp_path, monkeypatch)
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

    _install_fake_tools(tmp_path, monkeypatch)
    repo = _init_repo(tmp_path)
    (repo / "docs" / "guide.md").write_text("# 정상 문서\n", encoding="utf-8")
    _commit(repo, "docs: 문서만 변경")

    result = gate.run_gate13_precommit_recheck(repo, "main", "feature", ["docs/guide.md"])

    assert result.status == "pass"
    skipped = result.raw_data["skipped_checks"]
    assert "ruff-format" in skipped
    assert "check-yaml" in skipped
    assert "check-toml" in skipped
    assert any("건너뜀" in item for item in result.details)


def test_gate13_allows_deleted_and_renamed_files(tmp_path: Path, monkeypatch: Any) -> None:
    _install_fake_tools(tmp_path, monkeypatch)
    repo = _init_repo(tmp_path)
    _git(repo, "rm", "docs/old.md")
    _git(repo, "mv", "docs/rename.md", "docs/moved.md")
    _commit(repo, "docs: 삭제와 이름 변경 커밋")

    code, data, _ = _run_level1_json(tmp_path, repo, monkeypatch)

    assert code == 0
    assert data["verdict"] == "pass"
    assert data["gates"]["gate13_hook_recheck"]["status"] == "pass"
