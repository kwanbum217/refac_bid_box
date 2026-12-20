"""병합 체인 정리 실패 보고와 catboost_info 오염 회귀 시험(2026-12-21).

첫 실사용에서 병합·규칙·푸시가 끝난 뒤 정리 단계만 실패했는데도 JSON 결과가
`"merged": []` 로 보여 병합이 안 된 것처럼 읽혔습니다. push 까지 성공한 브랜치는
`merged` 에 남기고 정리 실패는 `cleanup_pending` 으로 구분하며 종료 코드 3 을
돌려주는지 확인합니다. 시험 실행이 저장소 루트에 `catboost_info/` 를 남기지
않는지도 함께 고정합니다. 모든 병합 시험은 임시 Git 저장소와 가짜 스크립트로만
실행합니다.
"""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[1]
MERGE_CHAIN = PROJECT_ROOT / "scripts" / "orca_merge_chain.py"

FAKE_LEVEL1 = """\
#!/usr/bin/env python3
import json, os, sys
from pathlib import Path

with Path(os.environ["FAKE_LOG"]).open("a", encoding="utf-8") as fh:
    fh.write(json.dumps({"script": "level1", "argv": sys.argv[1:]}) + chr(10))
print(json.dumps({"verdict": "pass", "gates": {}}))
"""

FAKE_FULL_SUITE = """\
#!/usr/bin/env python3
import json, os, sys
from pathlib import Path

with Path(os.environ["FAKE_LOG"]).open("a", encoding="utf-8") as fh:
    fh.write(json.dumps({"script": "full_suite", "argv": sys.argv[1:]}) + chr(10))
print("7 passed in 1.00s")
"""

FAKE_VALIDATE = """\
#!/usr/bin/env python3
import json, os, sys
from pathlib import Path

with Path(os.environ["FAKE_LOG"]).open("a", encoding="utf-8") as fh:
    fh.write(json.dumps({"script": "validate", "argv": sys.argv[1:]}) + chr(10))
"""


def _run(
    argv: list[str], cwd: Path, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - 고정 인자 목록으로 시험용 명령만 실행합니다
        argv,
        cwd=str(cwd),
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
        env=env,
    )


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    proc = _run(["git", *args], cwd)
    assert proc.returncode == 0, proc.stderr or proc.stdout
    return proc


def _executable(path: Path, body: str) -> Path:
    path.write_text(body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


def _write_fake_orca(bindir: Path, body: str) -> None:
    if os.name == "nt":
        script = bindir / "orca_impl.py"
        script.write_text(body, encoding="utf-8")
        (bindir / "orca.cmd").write_text(f'@"{sys.executable}" "{script}" %*\r\n', encoding="utf-8")
        return
    script = bindir / "orca"
    script.write_text(body, encoding="utf-8")
    script.chmod(0o755)


def _merge_fixture(tmp_path: Path) -> dict[str, Any]:
    repo = tmp_path / "repo"
    repo.mkdir(parents=True)
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "worker@example.com")
    _git(repo, "config", "user.name", "worker")
    scripts = repo / "scripts"
    scripts.mkdir()
    _executable(scripts / "orca_level1_gate.py", FAKE_LEVEL1)
    _executable(scripts / "premerge_full_suite_gate.py", FAKE_FULL_SUITE)
    _executable(scripts / "validate_agent_rules.py", FAKE_VALIDATE)
    state = repo / "docs" / "context" / "CURRENT_STATE.md"
    state.parent.mkdir(parents=True)
    state.write_text(
        "# 현재 상태\n\n> **updated_at**: 2026-12-20\n> **source_commit**: `aaaaaaaa`\n",
        encoding="utf-8",
    )
    (repo / "shared.txt").write_text("base\n", encoding="utf-8")
    (repo / ".gitignore").write_text(
        ".orca/\n.cache/\n.pytest_cache/\n__pycache__/\n.ruff_cache/\n.mypy_cache/\n"
        ".env\n.venv/\n.hypothesis/\nnode_modules/\ncatboost_info/\n",
        encoding="utf-8",
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "chore: 기준 커밋")

    remote = tmp_path / "remote.git"
    _run(["git", "init", "--bare", str(remote)], tmp_path)
    _git(repo, "remote", "add", "origin", str(remote))
    _git(repo, "push", "origin", "main")

    log = tmp_path / "fake.log"
    env = dict(os.environ)
    env["FAKE_LOG"] = str(log)
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    _write_fake_orca(
        bindir,
        "#!/usr/bin/env python3\n"
        "import json, os, subprocess, sys\n"
        "from pathlib import Path\n"
        "args = sys.argv[1:]\n"
        "with Path(os.environ['FAKE_LOG']).open('a', encoding='utf-8') as fh:\n"
        "    fh.write(json.dumps({'script': 'orca', 'argv': args}) + chr(10))\n"
        "if args[:2] == ['worktree', 'rm']:\n"
        "    selector = args[args.index('--worktree') + 1] if '--worktree' in args else ''\n"
        "    wt = selector[5:] if selector.startswith('path:') else selector\n"
        "    if wt:\n"
        "        subprocess.run(\n"
        "            ['git', '-C', os.environ['FAKE_REPO'], 'worktree', 'remove', '--force', wt],\n"
        "            check=False,\n"
        "        )\n"
        "    print(json.dumps({'ok': True, 'result': {'removed': True}}))\n"
        "    sys.exit(0)\n"
        "print(json.dumps({'ok': True, 'result': {}}))\n",
    )
    env["PATH"] = f"{bindir}{os.pathsep}{env.get('PATH', '')}"
    env["FAKE_REPO"] = str(repo)
    return {"repo": repo, "remote": remote, "log": log, "env": env}


def _add_branch_worktree(repo: Path, wt: Path, branch: str, message: str) -> None:
    _git(repo, "worktree", "add", "-b", branch, str(wt), "main")
    target = wt / "tests" / "test_one.py"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("def test_one():\n    assert True\n", encoding="utf-8")
    _git(wt, "add", ".")
    _git(wt, "commit", "-m", message)
    _git(wt, "config", "extensions.worktreeConfig", "true")
    _git(
        wt,
        "config",
        "--worktree",
        "orca.capsule",
        str(wt / ".orca" / "capsules" / "task_demo" / "capsule.yaml"),
    )


def test_cleanup_only_failure_reports_merged_and_exit_code_3(tmp_path: Path) -> None:
    fixture = _merge_fixture(tmp_path)
    repo = fixture["repo"]
    remote = fixture["remote"]
    wt_one = tmp_path / "wt_one"
    _add_branch_worktree(repo, wt_one, "feat/one", "feat: 첫 번째 기능")

    stale = wt_one / "catboost_info" / "catboost_training.json"
    stale.parent.mkdir(parents=True)
    stale.write_text("{}", encoding="utf-8")

    proc = _run(
        [sys.executable, str(MERGE_CHAIN), "--repo", str(repo), "feat/one", "--json"],
        tmp_path,
        env=fixture["env"],
    )

    assert proc.returncode == 3, proc.stderr or proc.stdout
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False
    assert payload["merged"] == ["feat/one"]
    assert payload["stopped"]["step"] == "cleanup"
    assert payload["stopped"]["branch"] == "feat/one"
    assert "catboost_info" in payload["stopped"]["detail"]
    cleanup_pending = payload.get("cleanup_pending")
    assert isinstance(cleanup_pending, list)
    assert [item["branch"] for item in cleanup_pending] == ["feat/one"]
    assert cleanup_pending[0]["step"] == "cleanup"
    assert _git(repo, "log", "-1", "--format=%s", "main").stdout.strip() == "merge: 첫 번째 기능"
    assert (
        _git(repo, "rev-parse", "main").stdout.strip()
        == _git(remote, "rev-parse", "main").stdout.strip()
    )
    assert wt_one.exists()
    assert _git(repo, "branch", "--list", "feat/one").stdout.strip() != ""


def test_push_failure_keeps_exit_code_1_and_is_not_merged(tmp_path: Path) -> None:
    fixture = _merge_fixture(tmp_path)
    repo = fixture["repo"]
    wt_one = tmp_path / "wt_one"
    _add_branch_worktree(repo, wt_one, "feat/one", "feat: 첫 번째 기능")

    proc = _run(
        [
            sys.executable,
            str(MERGE_CHAIN),
            "--repo",
            str(repo),
            "--remote",
            "missing-remote",
            "feat/one",
            "--json",
        ],
        tmp_path,
        env=fixture["env"],
    )

    assert proc.returncode == 1, proc.stderr or proc.stdout
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False
    assert payload["stopped"]["step"] == "push"
    assert payload["merged"] == []
    assert payload.get("cleanup_pending") == []


def test_cleanup_success_reports_empty_cleanup_pending(tmp_path: Path) -> None:
    fixture = _merge_fixture(tmp_path)
    repo = fixture["repo"]
    wt_one = tmp_path / "wt_one"
    _add_branch_worktree(repo, wt_one, "feat/one", "feat: 첫 번째 기능")

    proc = _run(
        [sys.executable, str(MERGE_CHAIN), "--repo", str(repo), "feat/one", "--json"],
        tmp_path,
        env=fixture["env"],
    )

    assert proc.returncode == 0, proc.stderr or proc.stdout
    payload = json.loads(proc.stdout)
    assert payload["ok"] is True
    assert payload["merged"] == ["feat/one"]
    assert payload.get("cleanup_pending") == []


def test_catboost_training_does_not_create_catboost_info_in_repo_root() -> None:
    catboost = pytest.importorskip("catboost")
    pandas = pytest.importorskip("pandas")

    root_info = PROJECT_ROOT / "catboost_info"
    assert not root_info.exists(), f"저장소 루트에 catboost_info 가 남아 있습니다: {root_info}"

    frame = pandas.DataFrame({"f1": [0.0, 1.0, 0.0, 1.0], "f2": [1.0, 0.0, 1.0, 0.0]})
    model = catboost.CatBoostRegressor(iterations=2, verbose=False)
    model.fit(frame, [1.0, 2.0, 1.5, 2.5])

    assert not root_info.exists()
    assert not (Path.cwd() / "catboost_info").exists()
