"""병합 체인 정리 단계의 egg-info 디렉터리 무시 회귀 시험(2026-12-21).

패키지 설치 산출물 `<name>.egg-info/` 가 보존 대상 ignored 파일로 오인되어
정리 단계가 종료 코드 3 으로 멈추는 문제를 고정합니다. 경로 구성요소 중
디렉터리가 `.egg-info` 로 끝날 때만 무시하고, 일반 `.env`, untracked 파일,
`notes.egg-info.txt` 같은 일반 파일은 계속 보고되어야 합니다.
"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path
from types import ModuleType

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _load_merge_chain() -> ModuleType:
    path = PROJECT_ROOT / "scripts" / "orca_merge_chain.py"
    spec = importlib.util.spec_from_file_location("orca_merge_chain_under_test", path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _run(argv: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - 고정 인자 목록으로 시험용 git 명령만 실행합니다
        argv,
        cwd=str(cwd),
        capture_output=True,
        text=True,
        check=False,
    )


def _git(cwd: Path, *args: str) -> None:
    proc = _run(["git", *args], cwd)
    assert proc.returncode == 0, proc.stderr or proc.stdout


def _init_repo(path: Path) -> None:
    _git(path, "init", "-q")
    (path / ".gitignore").write_text("*.egg-info/\n.env\n", encoding="utf-8")
    _git(path, "add", ".gitignore")
    _git(
        path,
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@example.com",
        "commit",
        "-q",
        "-m",
        "chore: 초기화",
    )


def test_egg_info_directories_are_ignored(tmp_path: Path) -> None:
    _init_repo(tmp_path)
    for rel in (
        "refac_bid_box.egg-info/PKG-INFO",
        "refac_bid_box.egg-info/SOURCES.txt",
        "src/refac_bid_box.egg-info/PKG-INFO",
    ):
        target = tmp_path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("x\n", encoding="utf-8")

    module = _load_merge_chain()
    assert module.dirty_worktree_entries(tmp_path) == []


def test_preserved_files_are_still_reported(tmp_path: Path) -> None:
    _init_repo(tmp_path)
    (tmp_path / ".env").write_text("SECRET=1\n", encoding="utf-8")
    (tmp_path / "notes.egg-info.txt").write_text("notes\n", encoding="utf-8")
    (tmp_path / "local_scratch.txt").write_text("scratch\n", encoding="utf-8")
    egg = tmp_path / "refac_bid_box.egg-info" / "PKG-INFO"
    egg.parent.mkdir(parents=True, exist_ok=True)
    egg.write_text("x\n", encoding="utf-8")

    module = _load_merge_chain()
    dirty = module.dirty_worktree_entries(tmp_path)

    assert "!! .env" in dirty
    assert "?? notes.egg-info.txt" in dirty or "!! notes.egg-info.txt" in dirty
    assert any("local_scratch.txt" in item for item in dirty)
    assert not any("refac_bid_box.egg-info" in item for item in dirty)
