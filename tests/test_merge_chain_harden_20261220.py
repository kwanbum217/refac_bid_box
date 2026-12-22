"""병합 체인 강화(2026-12-20 네 번의 중단 원인 제거) 시험.

기준 코드에는 없는 동작만 단언하므로 새 동작이 없으면 단언 실패가 납니다.
모든 시험은 임시 Git 저장소와 가짜 스크립트로만 실행합니다.
"""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = REPO_ROOT / "scripts"
MERGE_CHAIN = SCRIPTS / "orca_merge_chain.py"
WORKER_ENV_HEADER = "# 워커 워크트리 최소 .env (scripts/orca_worker_env.py 자동 생성)"

FAKE_LEVEL1 = """\
#!/usr/bin/env python3
import json, os, sys
from pathlib import Path

args = sys.argv[1:]
with Path(os.environ["FAKE_LOG"]).open("a", encoding="utf-8") as fh:
    fh.write(json.dumps({"script": "level1", "argv": args, "cwd": os.getcwd()}) + chr(10))
print(json.dumps({"verdict": "pass", "gates": {}}))
"""

FAKE_FULL_SUITE = """\
#!/usr/bin/env python3
import json, os, sys
from pathlib import Path

args = sys.argv[1:]
with Path(os.environ["FAKE_LOG"]).open("a", encoding="utf-8") as fh:
    fh.write(json.dumps({"script": "full_suite", "argv": args, "cwd": os.getcwd()}) + chr(10))
print("7 passed in 1.00s")
"""

FAKE_VALIDATE = """\
#!/usr/bin/env python3
import json, os, sys
from pathlib import Path

args = sys.argv[1:]
with Path(os.environ["FAKE_LOG"]).open("a", encoding="utf-8") as fh:
    fh.write(json.dumps({"script": "validate", "argv": args, "cwd": os.getcwd()}) + chr(10))
if os.environ.get("FAKE_VALIDATE_LAG"):
    print("[FAIL] CURRENT_STATE 필수 필드")
    print("       source_commit aaaaaaaa 이 HEAD 보다 7 커밋 뒤처짐 (허용 5). CURRENT_STATE.md 를 갱신하십시오")
    print("검증 실패: 1/23 건. 커밋을 중단합니다.")
    sys.exit(1)
if os.environ.get("FAKE_VALIDATE_FAIL"):
    print("[FAIL] 다른 검사")
    print("       이 실패는 source_commit 과 무관합니다")
    print("검증 실패: 1/23 건. 커밋을 중단합니다.")
    sys.exit(1)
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
        launcher = bindir / "orca.cmd"
        launcher.write_text(f'@"{sys.executable}" "{script}" %*\r\n', encoding="utf-8")
        return
    script = bindir / "orca"
    script.write_text(body, encoding="utf-8")
    script.chmod(0o755)


def _init_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "worker@example.com")
    _git(repo, "config", "user.name", "worker")


def _merge_fixture(tmp_path: Path) -> dict[str, Any]:
    repo = tmp_path / "repo"
    _init_repo(repo)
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
        ".env\n.venv/\n.hypothesis/\nnode_modules/\n",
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
    for key in ("FAKE_VALIDATE_LAG", "FAKE_VALIDATE_FAIL"):
        env.pop(key, None)

    hook = remote / "hooks" / "post-receive"
    _executable(
        hook,
        f'#!/bin/sh\necho \'{{"script": "push"}}\' >> {str(log)!r}\n',
    )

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


def _add_branch_worktree(
    repo: Path,
    wt: Path,
    branch: str,
    files: dict[str, str],
    message: str,
) -> None:
    _git(repo, "worktree", "add", "-b", branch, str(wt), "main")
    for rel, content in files.items():
        target = wt / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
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


def _log_events(log: Path) -> list[dict[str, Any]]:
    if not log.exists():
        return []
    return [
        json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line.strip()
    ]


def _state_source_commit(repo: Path, rev: str = "main") -> str:
    text = _git(repo, "show", f"{rev}:docs/context/CURRENT_STATE.md").stdout
    for line in text.splitlines():
        if "source_commit" in line:
            return line.split("`")[1]
    raise AssertionError("CURRENT_STATE 에서 source_commit 을 찾지 못했습니다")


def test_allow_rework_round_exceed_flag_reaches_level1_gate(tmp_path: Path) -> None:
    plain_case = tmp_path / "plain"
    plain_fixture = _merge_fixture(plain_case)
    plain_wt = plain_case / "wt_one"
    _add_branch_worktree(
        plain_fixture["repo"],
        plain_wt,
        "feat/one",
        {"tests/test_one.py": "def test_one():\n    assert True\n"},
        "feat: 첫 번째 기능",
    )
    plain_proc = _run(
        [
            sys.executable,
            str(MERGE_CHAIN),
            "--repo",
            str(plain_fixture["repo"]),
            "feat/one",
            "--json",
        ],
        plain_case,
        env=plain_fixture["env"],
    )
    assert plain_proc.returncode == 0, plain_proc.stderr or plain_proc.stdout
    plain_level1 = next(e for e in _log_events(plain_fixture["log"]) if e["script"] == "level1")
    assert "--allow-rework-round-exceed" not in plain_level1["argv"]

    case = tmp_path / "with_flag"
    fixture = _merge_fixture(case)
    wt_one = case / "wt_one"
    _add_branch_worktree(
        fixture["repo"],
        wt_one,
        "feat/one",
        {"tests/test_one.py": "def test_one():\n    assert True\n"},
        "feat: 첫 번째 기능",
    )
    proc = _run(
        [
            sys.executable,
            str(MERGE_CHAIN),
            "--repo",
            str(fixture["repo"]),
            "--allow-rework-round-exceed",
            "feat/one",
            "--json",
        ],
        case,
        env=fixture["env"],
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout
    events = _log_events(fixture["log"])
    level1 = next(e for e in events if e["script"] == "level1")
    assert "--allow-rework-round-exceed" in level1["argv"]


def test_merge_commit_refreshes_state_source_commit_with_pre_merge_head(tmp_path: Path) -> None:
    fixture = _merge_fixture(tmp_path)
    repo = fixture["repo"]
    env = fixture["env"]

    wt_one = tmp_path / "wt_one"
    _add_branch_worktree(
        repo,
        wt_one,
        "feat/one",
        {"tests/test_one.py": "def test_one():\n    assert True\n"},
        "feat: 첫 번째 기능",
    )
    (repo / "shared.txt").write_text("main advance\n", encoding="utf-8")
    _git(repo, "add", "shared.txt")
    _git(repo, "commit", "-m", "chore: main 전진")
    h0 = _git(repo, "rev-parse", "--short=8", "HEAD").stdout.strip()
    commits_before = _git(repo, "rev-list", "--first-parent", "--count", "main").stdout.strip()

    proc = _run(
        [sys.executable, str(MERGE_CHAIN), "--repo", str(repo), "feat/one", "--json"],
        tmp_path,
        env=env,
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout
    payload = json.loads(proc.stdout)
    assert payload["ok"] is True
    assert payload["merged"] == ["feat/one"]

    # source_commit 갱신이 병합 커밋 안에서 끝나야 합니다(별도 커밋 금지).
    commits_after = _git(repo, "rev-list", "--first-parent", "--count", "main").stdout.strip()
    assert int(commits_after) == int(commits_before) + 1
    parents = _git(repo, "rev-list", "--parents", "-n", "1", "main").stdout.split()
    assert len(parents) == 3
    changed = _git(repo, "show", "--name-only", "--format=", "main").stdout.splitlines()
    assert "docs/context/CURRENT_STATE.md" in [item.strip() for item in changed]
    assert _state_source_commit(repo, "main") == h0


def test_promotion_branch_keeps_state_and_requires_state_refresh(tmp_path: Path) -> None:
    case = tmp_path / "promotion"
    fixture = _merge_fixture(case)
    repo = fixture["repo"]
    remote = fixture["remote"]
    env = dict(fixture["env"])
    env["FAKE_VALIDATE_LAG"] = "1"
    remote_before = _git(remote, "rev-parse", "main").stdout.strip()
    state_before = _git(repo, "show", "main:docs/context/CURRENT_STATE.md").stdout

    wt_one = case / "wt_one"
    _add_branch_worktree(
        repo,
        wt_one,
        "judge/promotion",
        {
            "artifacts/judge_promotion/evidence.json": '{"promoted": true}\n',
            "tests/test_promotion.py": "def test_promotion():\n    assert True\n",
        },
        "feat: 판정 승격",
    )

    proc = _run(
        [sys.executable, str(MERGE_CHAIN), "--repo", str(repo), "judge/promotion", "--json"],
        case,
        env=env,
    )
    assert proc.returncode != 0
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False
    assert payload["stopped"]["step"] == "state_refresh_required"
    assert (
        "CURRENT_STATE" in payload["stopped"]["detail"]
        or "source_commit" in payload["stopped"]["detail"]
    )

    # 승격 브랜치 병합 커밋은 CURRENT_STATE 를 건드리지 않습니다.
    merge_commit = _git(repo, "rev-parse", "main").stdout.strip()
    changed = _git(repo, "show", "--name-only", "--format=", merge_commit).stdout.splitlines()
    assert "docs/context/CURRENT_STATE.md" not in [item.strip() for item in changed]
    assert _git(repo, "show", "main:docs/context/CURRENT_STATE.md").stdout == state_before
    # 규칙 검증 실패에서는 push 하지 않습니다.
    assert _git(remote, "rev-parse", "main").stdout.strip() == remote_before
    assert [e for e in _log_events(fixture["log"]) if e["script"] == "push"] == []
    assert wt_one.exists()

    other_case = tmp_path / "other_rules"
    other_fixture = _merge_fixture(other_case)
    other_repo = other_fixture["repo"]
    other_remote = other_fixture["remote"]
    other_env = dict(other_fixture["env"])
    other_env["FAKE_VALIDATE_FAIL"] = "1"
    other_remote_before = _git(other_remote, "rev-parse", "main").stdout.strip()
    other_wt = other_case / "wt_one"
    _add_branch_worktree(
        other_repo,
        other_wt,
        "judge/promotion",
        {
            "artifacts/judge_promotion/evidence.json": '{"promoted": true}\n',
            "tests/test_promotion.py": "def test_promotion():\n    assert True\n",
        },
        "feat: 판정 승격",
    )
    other_proc = _run(
        [sys.executable, str(MERGE_CHAIN), "--repo", str(other_repo), "judge/promotion", "--json"],
        other_case,
        env=other_env,
    )
    assert other_proc.returncode != 0
    other_payload = json.loads(other_proc.stdout)
    assert other_payload["stopped"]["step"] == "rules"
    assert _git(other_remote, "rev-parse", "main").stdout.strip() == other_remote_before

    plain_case = tmp_path / "plain_lag"
    plain_fixture = _merge_fixture(plain_case)
    plain_repo = plain_fixture["repo"]
    plain_env = dict(plain_fixture["env"])
    plain_env["FAKE_VALIDATE_LAG"] = "1"
    plain_wt = plain_case / "wt_one"
    _add_branch_worktree(
        plain_repo,
        plain_wt,
        "feat/one",
        {"tests/test_one.py": "def test_one():\n    assert True\n"},
        "feat: 첫 번째 기능",
    )
    plain_proc = _run(
        [sys.executable, str(MERGE_CHAIN), "--repo", str(plain_repo), "feat/one", "--json"],
        plain_case,
        env=plain_env,
    )
    assert plain_proc.returncode != 0
    plain_payload = json.loads(plain_proc.stdout)
    assert plain_payload["stopped"]["step"] == "rules"


def test_cleanup_allows_prep_tool_ignored_files_but_blocks_others(tmp_path: Path) -> None:
    case = tmp_path / "prep_ignored"
    fixture = _merge_fixture(case)
    repo = fixture["repo"]
    wt_one = case / "wt_one"
    _add_branch_worktree(
        repo,
        wt_one,
        "feat/one",
        {
            "tests/test_one.py": "def test_one():\n    assert True\n",
            ".orca/capsules/task_demo/capsule.yaml": 'task_id: "task_demo"\n',
        },
        "feat: 첫 번째 기능",
    )
    (wt_one / ".env").write_text(f"{WORKER_ENV_HEADER}\nSECRET_KEY=abcdef\n", encoding="utf-8")
    (wt_one / ".venv" / "lib").mkdir(parents=True)
    (wt_one / ".venv" / "lib" / "marker.txt").write_text("venv\n", encoding="utf-8")
    (wt_one / ".hypothesis").mkdir()
    (wt_one / ".hypothesis" / "examples").write_text("h\n", encoding="utf-8")
    (wt_one / "node_modules" / "pkg").mkdir(parents=True)
    (wt_one / "node_modules" / "pkg" / "index.js").write_text("x\n", encoding="utf-8")
    (wt_one / ".mypy_cache").mkdir()
    (wt_one / ".mypy_cache" / "cache.json").write_text("{}", encoding="utf-8")

    proc = _run(
        [sys.executable, str(MERGE_CHAIN), "--repo", str(repo), "feat/one", "--json"],
        case,
        env=fixture["env"],
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout
    payload = json.loads(proc.stdout)
    assert payload["ok"] is True
    assert not wt_one.exists()
    assert _git(repo, "branch", "--list", "feat/one").stdout.strip() == ""

    other_case = tmp_path / "foreign_ignored"
    other_fixture = _merge_fixture(other_case)
    other_repo = other_fixture["repo"]
    other_wt = other_case / "wt_one"
    _add_branch_worktree(
        other_repo,
        other_wt,
        "feat/one",
        {
            ".gitignore": (
                ".orca/\n.cache/\n__pycache__/\n.env\n.venv/\n.hypothesis/\n"
                "node_modules/\nlocal_secret.dat\n"
            ),
            "tests/test_one.py": "def test_one():\n    assert True\n",
            ".orca/capsules/task_demo/capsule.yaml": 'task_id: "task_demo"\n',
        },
        "feat: 첫 번째 기능",
    )
    (other_wt / "local_secret.dat").write_text("keep\n", encoding="utf-8")
    other_proc = _run(
        [sys.executable, str(MERGE_CHAIN), "--repo", str(other_repo), "feat/one", "--json"],
        other_case,
        env=other_fixture["env"],
    )
    assert other_proc.returncode != 0
    other_payload = json.loads(other_proc.stdout)
    assert other_payload["stopped"]["step"] == "cleanup"
    assert "local_secret.dat" in other_payload["stopped"]["detail"]
    assert other_wt.exists()
    assert (other_wt / "local_secret.dat").read_text(encoding="utf-8") == "keep\n"


def _ignore_frontend_dist(repo: Path) -> None:
    gitignore = repo / ".gitignore"
    gitignore.write_text(
        gitignore.read_text(encoding="utf-8") + "frontend/dist/\n", encoding="utf-8"
    )
    _git(repo, "add", ".gitignore")
    _git(repo, "commit", "-m", "chore: 화면 빌드 산출물 무시")


def test_ignored_frontend_dist_does_not_block_cleanup(tmp_path: Path) -> None:
    fixture = _merge_fixture(tmp_path)
    repo = fixture["repo"]
    _ignore_frontend_dist(repo)
    wt_one = tmp_path / "wt_one"
    _add_branch_worktree(
        repo,
        wt_one,
        "feat/one",
        {"tests/test_one.py": "def test_one():\n    assert True\n"},
        "feat: 첫 번째 기능",
    )
    assets = wt_one / "frontend" / "dist" / "assets"
    assets.mkdir(parents=True)
    (assets / "app.js").write_text("console.log('ok')\n", encoding="utf-8")
    (wt_one / "frontend" / "dist" / "index.html").write_text("<html></html>\n", encoding="utf-8")

    proc = _run(
        [sys.executable, str(MERGE_CHAIN), "--repo", str(repo), "feat/one", "--json"],
        tmp_path,
        env=fixture["env"],
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout
    payload = json.loads(proc.stdout)
    assert payload["ok"] is True
    assert not wt_one.exists()
    cleanup = [step for step in payload["steps"] if step["step"] == "cleanup"]
    assert cleanup
    assert cleanup[0]["status"] == "ok"


def test_non_ignored_frontend_dist_still_blocks_cleanup(tmp_path: Path) -> None:
    fixture = _merge_fixture(tmp_path)
    repo = fixture["repo"]
    wt_one = tmp_path / "wt_one"
    _add_branch_worktree(
        repo,
        wt_one,
        "feat/one",
        {"tests/test_one.py": "def test_one():\n    assert True\n"},
        "feat: 첫 번째 기능",
    )
    assets = wt_one / "frontend" / "dist" / "assets"
    assets.mkdir(parents=True)
    (assets / "app.js").write_text("console.log('ok')\n", encoding="utf-8")

    proc = _run(
        [sys.executable, str(MERGE_CHAIN), "--repo", str(repo), "feat/one", "--json"],
        tmp_path,
        env=fixture["env"],
    )
    assert proc.returncode != 0
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False
    assert payload["cleanup_pending"]
    assert wt_one.exists()


def test_ignored_frontend_dist_does_not_hide_other_unarchived_files(tmp_path: Path) -> None:
    fixture = _merge_fixture(tmp_path)
    repo = fixture["repo"]
    _ignore_frontend_dist(repo)
    wt_one = tmp_path / "wt_one"
    _add_branch_worktree(
        repo,
        wt_one,
        "feat/one",
        {"tests/test_one.py": "def test_one():\n    assert True\n"},
        "feat: 첫 번째 기능",
    )
    assets = wt_one / "frontend" / "dist" / "assets"
    assets.mkdir(parents=True)
    (assets / "app.js").write_text("console.log('ok')\n", encoding="utf-8")
    (wt_one / "notes.txt").write_text("keep\n", encoding="utf-8")

    proc = _run(
        [sys.executable, str(MERGE_CHAIN), "--repo", str(repo), "feat/one", "--json"],
        tmp_path,
        env=fixture["env"],
    )
    assert proc.returncode != 0
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False
    assert "notes.txt" in payload["stopped"]["detail"]
    assert wt_one.exists()
