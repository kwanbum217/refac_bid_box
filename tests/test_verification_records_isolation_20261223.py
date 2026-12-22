from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

GIT_BIN = shutil.which("git") or "/usr/bin/git"


def _init_git_repo(repo: Path) -> str:
    from scripts import orca_run_verification as vr

    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(  # noqa: S603
        [GIT_BIN, "init", "-b", "main"],
        cwd=str(repo),
        check=True,
        capture_output=True,
    )
    (repo / "tracked.txt").write_text("base\n", encoding="utf-8")
    subprocess.run(  # noqa: S603
        [GIT_BIN, "add", "tracked.txt"],
        cwd=str(repo),
        check=True,
        capture_output=True,
    )
    subprocess.run(  # noqa: S603
        [GIT_BIN, "-c", "user.email=t@e.com", "-c", "user.name=T", "commit", "-m", "base"],
        cwd=str(repo),
        check=True,
        capture_output=True,
    )
    return vr.current_tree_hash(repo)


def test_conftest_isolates_actual_repo_verification_records():
    from scripts import orca_run_verification as vr

    project_root = Path(__file__).resolve().parents[1]
    override_dir = os.environ.get("ORCA_TEST_VERIFICATION_RECORDS_DIR", "")
    assert override_dir, "검증 기록 격리 픽스처가 활성화되지 않았습니다"
    isolated = vr.verification_records_dir(project_root)
    assert isolated == Path(override_dir)
    assert isolated != project_root / ".cache" / "verification_records"


def test_records_override_keeps_pytest_records_out_of_repo(tmp_path: Path, monkeypatch):
    from scripts import orca_run_verification as vr

    repo = tmp_path / "repo"
    tree = _init_git_repo(repo)
    override_dir = tmp_path / "isolated_records"
    monkeypatch.setenv("ORCA_TEST_VERIFICATION_RECORDS_DIR", str(override_dir))
    monkeypatch.setenv("ORCA_TEST_VERIFICATION_RECORDS_REPO", str(repo))

    vr.record_command_result(
        repo,
        tree=tree,
        command="uv run pytest tests/ -q",
        exit_code=0,
        worktree_clean=True,
        executed_at=vr.utc_now_iso(),
        summary="3 passed in 0.10s",
        passed=3,
    )

    real_path = repo / ".cache" / "verification_records" / f"{tree}.json"
    isolated_path = override_dir / f"{tree}.json"
    assert not real_path.exists()
    assert isolated_path.is_file()


def test_conftest_override_reaches_child_python_process():
    project_root = Path(__file__).resolve().parents[1]
    override_dir = os.environ.get("ORCA_TEST_VERIFICATION_RECORDS_DIR", "")
    assert override_dir
    code = (
        "import sys; from pathlib import Path; "
        "from scripts import orca_run_verification as vr; "
        "print(vr.verification_records_dir(Path(sys.argv[1])))"
    )
    result = subprocess.run(  # noqa: S603
        [sys.executable, "-c", code, str(project_root)],
        cwd=str(project_root),
        env=os.environ.copy(),
        check=True,
        capture_output=True,
        text=True,
    )
    assert Path(result.stdout.strip()) == Path(override_dir)


def test_records_override_is_ignored_outside_pytest_process(tmp_path: Path):
    project_root = Path(__file__).resolve().parents[1]
    repo = tmp_path / "repo"
    tree = _init_git_repo(repo)
    override_dir = tmp_path / "forged_records"
    env = os.environ.copy()
    env.pop("PYTEST_CURRENT_TEST", None)
    env["ORCA_TEST_VERIFICATION_RECORDS_DIR"] = str(override_dir)
    env["ORCA_TEST_VERIFICATION_RECORDS_REPO"] = str(repo)
    code = (
        "import sys; from pathlib import Path; "
        "from scripts import orca_run_verification as vr; "
        "repo = Path(sys.argv[1]); "
        "vr.record_command_result(repo, tree=sys.argv[2], "
        "command='uv run pytest tests/ -q', exit_code=0, worktree_clean=True, "
        "executed_at=vr.utc_now_iso(), summary='3 passed in 0.10s', passed=3)"
    )
    subprocess.run(  # noqa: S603
        [sys.executable, "-c", code, str(repo), tree],
        cwd=str(project_root),
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )
    assert (repo / ".cache" / "verification_records" / f"{tree}.json").is_file()
    assert not (override_dir / f"{tree}.json").exists()


_SEEN_RECORDS_DIRS: set[Path] = set()


def _current_records_dir() -> Path:
    raw = os.environ.get("ORCA_TEST_VERIFICATION_RECORDS_DIR", "")
    assert raw, "검증 기록 격리 픽스처가 활성화되지 않았습니다"
    current = Path(raw).resolve()
    assert current.is_dir(), "검증 기록 임시 폴더가 만들어지지 않았습니다"
    assert current not in _SEEN_RECORDS_DIRS, "시험마다 다른 기록 폴더를 써야 합니다"
    _SEEN_RECORDS_DIRS.add(current)
    return current


def test_conftest_fixture_leaves_test_tmp_path_empty(tmp_path: Path):
    records_dir = _current_records_dir()
    assert list(tmp_path.iterdir()) == []
    assert tmp_path.resolve() not in records_dir.parents
    assert records_dir != tmp_path.resolve()


def test_conftest_fixture_uses_distinct_records_dir_per_test(tmp_path: Path):
    records_dir = _current_records_dir()
    assert list(tmp_path.iterdir()) == []
    assert tmp_path.resolve() not in records_dir.parents
