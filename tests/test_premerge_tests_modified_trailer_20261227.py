"""병합 커밋의 Tests-Modified 트레일러 자동 기록 시험. 임시 git 저장소만 씁니다."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from scripts import orca_level1_gate

ROOT = Path(__file__).resolve().parent.parent
HOOK = ROOT / "scripts" / "premerge_tests_modified_trailer.py"
MESSAGE = "merge: work\n"


def git(repo: Path, *args: str) -> str:
    return subprocess.run(  # noqa: S603
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],  # noqa: S607
        cwd=repo,
        capture_output=True,
        encoding="utf-8",
        check=True,
    ).stdout.strip()


def write(repo: Path, name: str, text: str) -> None:
    path = repo / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def prepare_merge(tmp_path: Path, declared: list[str], target: str = "main") -> tuple[Path, str]:
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", target)
    for name in ("edit", "delete", "rename", "same"):
        write(repo, f"tests/test_{name}.py", f"{name}\n" * 5)
    git(repo, "add", "tests")
    git(repo, "commit", "-q", "--no-verify", "-m", "init")
    git(repo, "checkout", "-q", "-b", "work")
    write(repo, "tests/test_edit.py", "changed\n")
    write(repo, "tests/test_new.py", "new\n")
    git(repo, "rm", "-q", "tests/test_delete.py")
    git(repo, "mv", "tests/test_rename.py", "tests/test_renamed.py")
    git(repo, "add", "tests")
    git(repo, "commit", "-q", "--no-verify", "-m", "work")
    head = git(repo, "rev-parse", "HEAD")
    git(repo, "checkout", "-q", target)
    git(repo, "merge", "--no-ff", "--no-commit", "work")
    evidence = {
        "schema": "LEVEL1_STRICT_EVIDENCE_V1",
        "commit": head,
        "strict": True,
        "verdict": "pass",
        "tests_modifiable": declared,
    }
    write(repo, ".cache/level1_strict_evidence.json", json.dumps(evidence))
    message = repo / ".git" / "MERGE_MSG"
    message.write_text(MESSAGE, encoding="utf-8")
    return repo, str(message)


def run_hook(repo: Path, message: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603
        [sys.executable, str(HOOK), message],
        cwd=repo,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )


def test_adds_only_declared_files_changed_by_merge(tmp_path: Path) -> None:
    declared = [f"tests/test_{n}.py" for n in ("edit", "delete", "rename", "same", "new")]
    repo, message = prepare_merge(tmp_path, declared)
    result = run_hook(repo, message)
    assert result.returncode == 0, result.stderr
    lines = Path(message).read_text(encoding="utf-8").splitlines()
    assert [line for line in lines if line.startswith("Tests-Modified:")] == [
        "Tests-Modified: tests/test_delete.py",
        "Tests-Modified: tests/test_edit.py",
        "Tests-Modified: tests/test_rename.py",
    ]


@pytest.mark.parametrize(("declared", "target"), [([], "main"), (["tests/test_edit.py"], "dev")])
def test_message_is_unchanged(tmp_path: Path, declared: list[str], target: str) -> None:
    repo, message = prepare_merge(tmp_path, declared, target)
    result = run_hook(repo, message)
    assert result.returncode == 0, result.stderr
    assert Path(message).read_text(encoding="utf-8") == MESSAGE


def test_strict_evidence_records_tests_modifiable(tmp_path: Path) -> None:
    repo, _ = prepare_merge(tmp_path, [])
    capsule = repo / "capsule.yaml"
    capsule.write_text(
        'schema: ORCA_TASK_CAPSULE_V2\ntests_modifiable:\n  - "tests/test_edit.py"\n',
        encoding="utf-8",
    )
    code, note = orca_level1_gate.record_strict_evidence(
        repo=repo, branch="work", base="main", capsule=capsule
    )
    assert code == 0, note
    path = repo / ".cache" / "level1_strict_evidence.json"
    evidence = json.loads(path.read_text(encoding="utf-8"))
    assert evidence.get("tests_modifiable") == ["tests/test_edit.py"]
