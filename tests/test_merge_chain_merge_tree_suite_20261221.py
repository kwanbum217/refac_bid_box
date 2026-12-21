"""병합 결과 트리 전량 시험 회귀 시험(2026-12-21).

main 이 앞선 브랜치는 빌더 워크트리를 건드리지 않고 임시 분리 워크트리에서 main 을
병합한 결과 트리로 전량 시험을 실행·기록해야 합니다. 브랜치가 이미 main 을 포함하면
기존처럼 브랜치 워크트리 기록 재사용 경로를 유지합니다. 실제 전량 시험은 돌리지 않고
가짜 게이트 스크립트와 가짜 uv 실행 파일로 하위 명령만 대체합니다.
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
PREMERGE_GATE = PROJECT_ROOT / "scripts" / "premerge_full_suite_gate.py"

FAKE_LEVEL1 = """\
#!/usr/bin/env python3
import json

print(json.dumps({"verdict": "pass", "gates": {}}))
"""

FAKE_FULL_SUITE = """\
#!/usr/bin/env python3
import json, os, sys
from pathlib import Path

with Path(os.environ["FAKE_LOG"]).open("a", encoding="utf-8") as fh:
    fh.write(
        json.dumps(
            {
                "script": "full_suite",
                "argv": sys.argv[1:],
                "cwd": os.getcwd(),
                "has_main_only": Path("main_only.txt").exists(),
                "has_feature": Path("feature.txt").exists(),
                "builder_has_main_only": Path(
                    os.environ["FAKE_BUILDER_WT"], "main_only.txt"
                ).exists(),
            }
        )
        + chr(10)
    )
if os.environ.get("FAKE_FULL_SUITE_REUSED") == "1":
    print("[premerge-gate] 전량 테스트 통과 및 증거 기록 완료 (reused 2026-12-21T00:00:00+00:00)")
else:
    print("7 passed in 1.00s")
"""

FAKE_VALIDATE = """\
#!/usr/bin/env python3
print("통과")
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


def _write_fake_orca(bindir: Path) -> None:
    if os.name == "nt":
        script = bindir / "orca_impl.py"
        script.write_text(FAKE_ORCA_BODY, encoding="utf-8")
        (bindir / "orca.cmd").write_text(f'@"{sys.executable}" "{script}" %*\r\n', encoding="utf-8")
        return
    _executable(
        bindir / "orca",
        FAKE_ORCA_BODY,
    )


FAKE_ORCA_BODY = (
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
    "print(json.dumps({'ok': True, 'result': {}}))\n"
)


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
    (repo / ".gitignore").write_text(
        ".orca/\n.cache/\n.pytest_cache/\n__pycache__/\n.ruff_cache/\n.mypy_cache/\n"
        ".env\n.venv/\n.hypothesis/\nnode_modules/\ncatboost_info/\n",
        encoding="utf-8",
    )
    (repo / "shared.txt").write_text("base\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "chore: 기준 커밋")

    remote = tmp_path / "remote.git"
    _run(["git", "init", "--bare", str(remote)], tmp_path)
    _git(repo, "remote", "add", "origin", str(remote))
    _git(repo, "push", "origin", "main")

    log = tmp_path / "fake.log"
    env = dict(os.environ)
    env["FAKE_LOG"] = str(log)
    env.pop("FAKE_FULL_SUITE_REUSED", None)

    hook = remote / "hooks" / "post-receive"
    _executable(hook, f'#!/bin/sh\necho \'{{"script": "push"}}\' >> {str(log)!r}\n')

    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    _write_fake_orca(bindir)
    env["PATH"] = f"{bindir}{os.pathsep}{env.get('PATH', '')}"
    env["FAKE_REPO"] = str(repo)
    return {"repo": repo, "remote": remote, "log": log, "env": env}


def _add_branch_worktree(repo: Path, wt: Path, branch: str, message: str) -> None:
    _git(repo, "worktree", "add", "-b", branch, str(wt), "main")
    (wt / "feature.txt").write_text("feature\n", encoding="utf-8")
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


def _advance_main(repo: Path) -> None:
    (repo / "main_only.txt").write_text("main change\n", encoding="utf-8")
    _git(repo, "add", "main_only.txt")
    _git(repo, "commit", "-m", "feat: main 전진")
    _git(repo, "push", "origin", "main")


def _log_events(log: Path) -> list[dict[str, Any]]:
    if not log.exists():
        return []
    return [
        json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line.strip()
    ]


def test_behind_branch_runs_full_suite_in_merge_result_worktree(tmp_path: Path) -> None:
    fixture = _merge_fixture(tmp_path)
    repo = fixture["repo"]
    wt = tmp_path / "wt_behind"
    _add_branch_worktree(repo, wt, "feat/behind", "feat: 뒤처진 브랜치")
    _advance_main(repo)
    env = dict(fixture["env"])
    env["FAKE_BUILDER_WT"] = str(wt)

    proc = _run(
        [sys.executable, str(MERGE_CHAIN), "--repo", str(repo), "feat/behind", "--json"],
        tmp_path,
        env=env,
    )

    assert proc.returncode == 0, proc.stderr or proc.stdout
    payload = json.loads(proc.stdout)
    assert payload["ok"] is True
    assert payload["timings"].get("premerge_tree") == "merge_tree"
    assert payload["reused"].get("premerge_tree") == "merge_tree"
    full_suite_events = [e for e in _log_events(fixture["log"]) if e["script"] == "full_suite"]
    assert len(full_suite_events) == 1
    event = full_suite_events[0]
    assert event["has_main_only"] is True
    assert event["has_feature"] is True
    assert event["builder_has_main_only"] is False
    assert Path(event["cwd"]).resolve() != wt.resolve()
    assert "--merge-result-tree" in event["argv"]
    worktrees = _git(repo, "worktree", "list", "--porcelain").stdout
    assert len([line for line in worktrees.splitlines() if line.startswith("worktree ")]) == 1


def test_branch_containing_main_reuses_branch_tree_record(tmp_path: Path) -> None:
    fixture = _merge_fixture(tmp_path)
    repo = fixture["repo"]
    wt = tmp_path / "wt_current"
    _add_branch_worktree(repo, wt, "feat/current", "feat: 현재 브랜치")
    env = dict(fixture["env"])
    env["FAKE_BUILDER_WT"] = str(wt)
    env["FAKE_FULL_SUITE_REUSED"] = "1"

    proc = _run(
        [sys.executable, str(MERGE_CHAIN), "--repo", str(repo), "feat/current", "--json"],
        tmp_path,
        env=env,
    )

    assert proc.returncode == 0, proc.stderr or proc.stdout
    payload = json.loads(proc.stdout)
    assert payload["ok"] is True
    assert payload["reused"].get("premerge") is True
    assert payload["timings"].get("premerge_tree") == "branch_tree"
    assert payload["reused"].get("premerge_tree") == "branch_tree"
    full_suite_events = [e for e in _log_events(fixture["log"]) if e["script"] == "full_suite"]
    assert len(full_suite_events) == 1
    event = full_suite_events[0]
    assert Path(event["cwd"]).resolve() == wt.resolve()
    assert event["has_main_only"] is False
    assert event["argv"] == ["--record"]


@pytest.mark.skipif(
    os.name == "nt", reason="PATH 의 가짜 uv 셸 스크립트는 Windows CreateProcess 가 찾지 못한다"
)
def test_record_merge_result_tree_marks_merge_tree(tmp_path: Path) -> None:
    fixture = _merge_fixture(tmp_path)
    repo = fixture["repo"]
    wt = tmp_path / "wt_source"
    _add_branch_worktree(repo, wt, "feat/source", "feat: 원본 브랜치")
    _advance_main(repo)

    branch_tree = _git(repo, "rev-parse", "feat/source^{tree}").stdout.strip()
    merge_wt = tmp_path / "merge_wt"
    _git(repo, "worktree", "add", "--detach", str(merge_wt), "feat/source")
    _git(merge_wt, "merge", "--no-commit", "--no-ff", "main")
    merge_tree = _git(merge_wt, "write-tree").stdout.strip()
    assert merge_tree != branch_tree

    bindir = tmp_path / "uvbin"
    bindir.mkdir()
    _executable(bindir / "uv", "#!/usr/bin/env python3\nprint('7 passed in 1.00s')\n")
    env = dict(os.environ)
    env["PATH"] = f"{bindir}{os.pathsep}{env.get('PATH', '')}"
    env.pop("VIRTUAL_ENV", None)

    proc = _run(
        [sys.executable, str(PREMERGE_GATE), "--record", "--merge-result-tree"],
        merge_wt,
        env=env,
    )

    assert proc.returncode == 0, proc.stderr or proc.stdout
    evidence_path = repo / ".cache" / "premerge_full_suite_evidence.json"
    evidence = json.loads(evidence_path.read_text(encoding="utf-8"))
    assert evidence["tree"] == merge_tree
    assert evidence["tree"] != branch_tree
    assert evidence["commit"] == _git(repo, "rev-parse", "feat/source").stdout.strip()
    assert evidence["worktree_clean"] is True
    records_dir = repo / ".cache" / "verification_records"
    assert (records_dir / f"{merge_tree}.json").is_file()
    assert not (records_dir / f"{branch_tree}.json").exists()
