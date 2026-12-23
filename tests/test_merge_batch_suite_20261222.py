"""묶음 병합 전량 시험 회귀 시험(2026-12-22).

리뷰 통과 브랜치 여러 개를 --batch 로 묶으면 브랜치별 Level 1 게이트와
--no-ff 병합 커밋은 유지하면서 전량 시험은 최종 결과 트리에서 한 번만 실행합니다.
실패한 브랜치나 충돌 브랜치는 빼고 통과분만 병합하며, 시험하지 않은 트리는
푸시하지 않습니다.
"""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[1]
MERGE_CHAIN = PROJECT_ROOT / "scripts" / "orca_merge_chain.py"

FAKE_LEVEL1 = """\
#!/usr/bin/env python3
import json, os, sys
argv = sys.argv[1:]
branch = argv[argv.index("--branch") + 1] if "--branch" in argv else ""
if os.environ.get("FAKE_FAIL_BRANCH") == branch:
    print(json.dumps({"verdict": "fail", "gates": {}}))
    sys.exit(1)
print(json.dumps({"verdict": "pass", "gates": {}}))
"""

FAKE_FULL_SUITE = """\
#!/usr/bin/env python3
import json, os, subprocess, sys
from pathlib import Path

argv = sys.argv[1:]
files = sorted(p.name for p in Path(".").glob("*.txt"))
with Path(os.environ["FAKE_LOG"]).open("a", encoding="utf-8") as fh:
    fh.write(json.dumps({"script": "full_suite", "argv": argv, "cwd": os.getcwd(), "files": files}) + chr(10))
exit_code = 0
fail_file = os.environ.get("FAKE_FAIL_FILE")
if fail_file and Path(fail_file).exists():
    exit_code = 1
if "--batch-plan" in argv and "--evidence-path" in argv:
    plan_path = Path(argv[argv.index("--batch-plan") + 1])
    evidence_path = Path(argv[argv.index("--evidence-path") + 1])
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    head = subprocess.run(
        ["git", "rev-parse", "HEAD"], capture_output=True, text=True, check=False
    ).stdout.strip()
    evidence = {
        "kind": "batch",
        "suite": "full",
        "target": "tests/",
        "command": "uv run pytest tests/ -q -m not data_assets",
        "base": plan.get("base", "main"),
        "base_tree": plan["base_tree"],
        "branches": plan["branches"],
        "steps": plan["steps"],
        "final_tree": plan["final_tree"],
        "tree": plan["final_tree"],
        "commit": head,
        "branch": "main",
        "worktree_clean": os.environ.get("FAKE_EVIDENCE_DIRTY") != "1",
        "exit_code": exit_code,
        "summary": "7 passed in 1.00s" if exit_code == 0 else "1 failed, 2 passed in 1.00s",
    }
    if os.environ.get("FAKE_EVIDENCE_MISSING") != "1":
        evidence_path.write_text(json.dumps(evidence), encoding="utf-8")
if exit_code != 0:
    print("1 failed, 2 passed in 1.00s")
    sys.exit(1)
print("7 passed in 1.00s")
"""

FAKE_VALIDATE = """\
#!/usr/bin/env python3
print("통과")
"""

FAKE_ORCA_BODY = (
    "#!/usr/bin/env python3\n"
    "import json, os, subprocess, sys\n"
    "args = sys.argv[1:]\n"
    "if args[:2] == ['worktree', 'rm']:\n"
    "    selector = args[args.index('--worktree') + 1] if '--worktree' in args else ''\n"
    "    wt = selector[5:] if selector.startswith('path:') else selector\n"
    "    if wt:\n"
    "        subprocess.run(['git', '-C', os.environ['FAKE_REPO'], 'worktree', 'remove', '--force', wt], check=False)\n"
    "    print(json.dumps({'ok': True, 'result': {'removed': True}}))\n"
    "    sys.exit(0)\n"
    "print(json.dumps({'ok': True, 'result': {}}))\n"
)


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


def _batch_fixture(tmp_path: Path) -> dict[str, Any]:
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
        ".env\n.venv/\n.hypothesis/\ncatboost_info/\n",
        encoding="utf-8",
    )
    state_dir = repo / "docs" / "context"
    state_dir.mkdir(parents=True)
    (state_dir / "CURRENT_STATE.md").write_text(
        "# 현재 상태\n\n- **source_commit**: `00000000`\n",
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
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    if os.name == "nt":
        impl = _executable(bindir / "orca_impl.py", FAKE_ORCA_BODY)
        orca = bindir / "orca.cmd"
        orca.write_text(f'@"{sys.executable}" "{impl}" %*\r\n', encoding="utf-8")
    else:
        orca = _executable(bindir / "orca", FAKE_ORCA_BODY)
    env["PATH"] = f"{orca.parent}{os.pathsep}{env.get('PATH', '')}"
    env["ORCA_BIN"] = str(orca)
    env["FAKE_REPO"] = str(repo)
    return {"repo": repo, "remote": remote, "log": log, "env": env}


def _add_branch(repo: Path, wt: Path, branch: str, filename: str, message: str) -> None:
    _git(repo, "worktree", "add", "-b", branch, str(wt), "main")
    (wt / filename).write_text(f"{branch}\n", encoding="utf-8")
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


def _events(log: Path, script: str) -> list[dict[str, Any]]:
    if not log.exists():
        return []
    rows = [
        json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line.strip()
    ]
    return [row for row in rows if row.get("script") == script]


def test_batch_three_branches_runs_full_suite_once_and_merges_all(tmp_path: Path) -> None:
    fixture = _batch_fixture(tmp_path)
    repo = fixture["repo"]
    for index in (1, 2, 3):
        _add_branch(
            repo,
            tmp_path / f"wt_b{index}",
            f"feat/b{index}",
            f"b{index}.txt",
            f"feat: {index}번 브랜치",
        )

    proc = _run(
        [
            sys.executable,
            str(MERGE_CHAIN),
            "--batch",
            "feat/b1",
            "feat/b2",
            "feat/b3",
            "--repo",
            str(repo),
            "--json",
        ],
        tmp_path,
        env=fixture["env"],
    )

    assert proc.returncode == 0, proc.stderr or proc.stdout
    payload = json.loads(proc.stdout)
    assert payload["ok"] is True
    assert payload["merged"] == ["feat/b1", "feat/b2", "feat/b3"]
    full_suite_events = _events(fixture["log"], "full_suite")
    assert len(full_suite_events) == 1
    assert "--batch-plan" in full_suite_events[0]["argv"]
    assert {"b1.txt", "b2.txt", "b3.txt"}.issubset(set(full_suite_events[0]["files"]))

    merges = _git(repo, "log", "--merges", "--format=%s", "main").stdout.splitlines()
    assert len(merges) == 3
    assert _git(repo, "rev-parse", "main^{tree}").stdout.strip() == payload["batch"]["final_tree"]
    remote_tree = _git(repo, "ls-remote", "origin", "refs/heads/main").stdout.split()[0]
    local_head = _git(repo, "rev-parse", "main").stdout.strip()
    assert remote_tree == local_head

    evidence_path = repo / ".cache" / "premerge_full_suite_evidence.batch.json"
    evidence = json.loads(evidence_path.read_text(encoding="utf-8"))
    assert evidence["kind"] == "batch"
    assert evidence["exit_code"] == 0
    assert [step["branch"] for step in evidence["steps"]] == ["feat/b1", "feat/b2", "feat/b3"]
    assert evidence["final_tree"] == payload["batch"]["final_tree"]


def test_batch_drops_level1_failing_branch_and_merges_rest(tmp_path: Path) -> None:
    fixture = _batch_fixture(tmp_path)
    repo = fixture["repo"]
    for index in (1, 2, 3):
        _add_branch(
            repo,
            tmp_path / f"wt_b{index}",
            f"feat/b{index}",
            f"b{index}.txt",
            f"feat: {index}번 브랜치",
        )
    env = dict(fixture["env"])
    env["FAKE_FAIL_BRANCH"] = "feat/b2"

    proc = _run(
        [
            sys.executable,
            str(MERGE_CHAIN),
            "--batch",
            "feat/b1",
            "feat/b2",
            "feat/b3",
            "--repo",
            str(repo),
            "--json",
        ],
        tmp_path,
        env=env,
    )

    assert proc.returncode == 0, proc.stderr or proc.stdout
    payload = json.loads(proc.stdout)
    assert payload["ok"] is True
    assert payload["merged"] == ["feat/b1", "feat/b3"]
    assert any(
        item.get("branch") == "feat/b2" and item.get("reason") == "level1_gate"
        for item in payload["skipped"]
    )
    assert len(_events(fixture["log"], "full_suite")) == 1
    assert not (repo / "b2.txt").exists()
    assert (repo / "b1.txt").exists()
    assert (repo / "b3.txt").exists()


def test_batch_full_suite_failure_bisects_and_merges_passing_branches(tmp_path: Path) -> None:
    fixture = _batch_fixture(tmp_path)
    repo = fixture["repo"]
    for index in (1, 2, 3):
        _add_branch(
            repo,
            tmp_path / f"wt_b{index}",
            f"feat/b{index}",
            f"b{index}.txt",
            f"feat: {index}번 브랜치",
        )
    # feat/b2 가 culprit.txt 를 추가하고, 가짜 전량 시험은 culprit.txt 가 있으면 실패합니다.
    wt_b2 = tmp_path / "wt_b2"
    (wt_b2 / "culprit.txt").write_text("bad\n", encoding="utf-8")
    _git(wt_b2, "add", "culprit.txt")
    _git(wt_b2, "commit", "-m", "test: 실패 유발 파일")
    env = dict(fixture["env"])
    env["FAKE_FAIL_FILE"] = "culprit.txt"

    proc = _run(
        [
            sys.executable,
            str(MERGE_CHAIN),
            "--batch",
            "feat/b1",
            "feat/b2",
            "feat/b3",
            "--repo",
            str(repo),
            "--json",
        ],
        tmp_path,
        env=env,
    )

    assert proc.returncode == 0, proc.stderr or proc.stdout
    payload = json.loads(proc.stdout)
    assert payload["ok"] is True
    assert payload["merged"] == ["feat/b1", "feat/b3"]
    assert any(
        item.get("branch") == "feat/b2" and item.get("reason") == "full_suite_failed"
        for item in payload["skipped"]
    )
    assert not (repo / "culprit.txt").exists()
    assert (repo / "b1.txt").exists()
    assert (repo / "b3.txt").exists()
    evidence = json.loads(
        (repo / ".cache" / "premerge_full_suite_evidence.batch.json").read_text(encoding="utf-8")
    )
    assert evidence["exit_code"] == 0
    assert evidence["branches"] == ["feat/b1", "feat/b3"]


def test_premerge_gate_accepts_only_exact_batch_step(tmp_path: Path, monkeypatch) -> None:
    from scripts.premerge_full_suite_gate import verify_premerge_gate

    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "worker@example.com")
    _git(repo, "config", "user.name", "worker")
    (repo / "base.txt").write_text("base\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "chore: 기준")
    base_tree = _git(repo, "rev-parse", "main^{tree}").stdout.strip()
    for name in ("b1", "b2"):
        _git(repo, "checkout", "-b", name, "main")
        (repo / f"{name}.txt").write_text(f"{name}\n", encoding="utf-8")
        _git(repo, "add", ".")
        _git(repo, "commit", "-m", f"feat: {name}")
        _git(repo, "checkout", "main")
    b1_sha = _git(repo, "rev-parse", "b1").stdout.strip()
    b2_sha = _git(repo, "rev-parse", "b2").stdout.strip()

    _git(repo, "merge", "--no-ff", "--no-commit", "b1")
    b1_tree = _git(repo, "write-tree").stdout.strip()
    _git(repo, "merge", "--abort")

    _git(repo, "merge", "--no-ff", "--no-commit", "b2")
    b2_tree = _git(repo, "write-tree").stdout.strip()
    _git(repo, "merge", "--abort")

    evidence_path = repo / ".cache" / "premerge_full_suite_evidence.batch.json"
    evidence_path.parent.mkdir(parents=True)
    base_evidence = {
        "kind": "batch",
        "suite": "full",
        "target": "tests/",
        "command": "uv run pytest tests/ -q -m not data_assets",
        "base": "main",
        "base_tree": base_tree,
        "branches": ["b1"],
        "steps": [{"branch": "b1", "merge_head": b1_sha, "tree": b1_tree}],
        "final_tree": b1_tree,
        "tree": b1_tree,
        "commit": b1_sha,
        "exit_code": 0,
        "worktree_clean": True,
    }
    evidence_path.write_text(json.dumps(base_evidence), encoding="utf-8")

    def runner(argv: list[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.run(  # noqa: S603 - 시험용 git 명령만 실행합니다
            list(argv), capture_output=True, text=True, check=False
        )

    monkeypatch.chdir(repo)
    _git(repo, "merge", "--no-ff", "--no-commit", "b1")
    code, message = verify_premerge_gate(
        target_branch="main",
        source_commit=b1_sha,
        runner=runner,
        no_reuse=True,
    )
    assert code == 0, message

    # 기록에 없는 트리는 거부합니다.
    bad_tree_evidence = dict(base_evidence)
    bad_tree_evidence["steps"] = [{"branch": "b1", "merge_head": b1_sha, "tree": "0" * 40}]
    bad_tree_evidence["final_tree"] = "0" * 40
    bad_tree_evidence["tree"] = "0" * 40
    evidence_path.write_text(json.dumps(bad_tree_evidence), encoding="utf-8")
    code, _ = verify_premerge_gate(
        target_branch="main",
        source_commit=b1_sha,
        runner=runner,
        no_reuse=True,
    )
    assert code == 1

    # 다른 병합 순서(앞선 단계 트리가 현재 HEAD 트리와 다름)는 거부합니다.
    wrong_order = dict(base_evidence)
    wrong_order["branches"] = ["b2", "b1"]
    wrong_order["steps"] = [
        {"branch": "b2", "merge_head": b2_sha, "tree": b2_tree},
        {"branch": "b1", "merge_head": b1_sha, "tree": b1_tree},
    ]
    wrong_order["final_tree"] = b1_tree
    wrong_order["tree"] = b1_tree
    evidence_path.write_text(json.dumps(wrong_order), encoding="utf-8")
    code, _ = verify_premerge_gate(
        target_branch="main",
        source_commit=b1_sha,
        runner=runner,
        no_reuse=True,
    )
    assert code == 1

    # 최종 시험이 실패한 묶음 기록은 거부합니다.
    failed_batch = dict(base_evidence)
    failed_batch["exit_code"] = 1
    evidence_path.write_text(json.dumps(failed_batch), encoding="utf-8")
    code, _ = verify_premerge_gate(
        target_branch="main",
        source_commit=b1_sha,
        runner=runner,
        no_reuse=True,
    )
    assert code == 1

    # 작업 트리가 깨끗하지 않은 묶음 기록은 거부합니다.
    dirty_batch = dict(base_evidence)
    dirty_batch["worktree_clean"] = False
    evidence_path.write_text(json.dumps(dirty_batch), encoding="utf-8")
    code, _ = verify_premerge_gate(
        target_branch="main",
        source_commit=b1_sha,
        runner=runner,
        no_reuse=True,
    )
    assert code == 1

    missing_clean = dict(base_evidence)
    missing_clean.pop("worktree_clean")
    evidence_path.write_text(json.dumps(missing_clean), encoding="utf-8")
    code, _ = verify_premerge_gate(
        target_branch="main",
        source_commit=b1_sha,
        runner=runner,
        no_reuse=True,
    )
    assert code == 1


def test_auto_merge_scripts_expose_batch_path() -> None:
    import scripts.orca_auto_merge as auto_merge
    import scripts.orca_merge_chain as merge_chain

    assert callable(getattr(auto_merge, "_run_batch_merge_chain_step", None))
    args = merge_chain.parse_arguments(["--batch", "feat/b1", "feat/b2"])
    assert args.batch is True


def test_merge_tip_branch_uses_latest_non_merge_commit_title(tmp_path: Path) -> None:
    fixture = _batch_fixture(tmp_path)
    repo = fixture["repo"]
    wt = tmp_path / "wt_merge_tip"
    _add_branch(
        repo,
        wt,
        "feat/merge-tip",
        "tip.txt",
        "feat: 기능 추가",
    )
    # main 을 앞선 뒤 브랜치에 main 을 병합해 tip 을 git 자동 병합 커밋으로 만듭니다.
    (repo / "main_change.txt").write_text("main\n", encoding="utf-8")
    _git(repo, "add", "main_change.txt")
    _git(repo, "commit", "-m", "chore: 메인 변경")
    _git(repo, "push", "origin", "main")
    _git(wt, "merge", "main", "-m", "Merge branch 'main' into feat/merge-tip")

    proc = _run(
        [
            sys.executable,
            str(MERGE_CHAIN),
            "--repo",
            str(repo),
            "feat/merge-tip",
            "--json",
        ],
        tmp_path,
        env=fixture["env"],
    )

    assert proc.returncode == 0, proc.stderr or proc.stdout
    payload = json.loads(proc.stdout)
    assert payload["ok"] is True
    subject = _git(repo, "log", "-1", "--format=%s", "main").stdout.strip()
    assert subject == "merge: 기능 추가"
    assert len(_events(fixture["log"], "full_suite")) == 1


def test_invalid_merge_title_stops_before_full_suite_single_and_batch(tmp_path: Path) -> None:
    fixture = _batch_fixture(tmp_path)
    repo = fixture["repo"]
    _add_branch(repo, tmp_path / "wt_en", "feat/en-title", "en.txt", "fix: english only")
    head_before = _git(repo, "rev-parse", "main").stdout.strip()

    proc = _run(
        [
            sys.executable,
            str(MERGE_CHAIN),
            "--repo",
            str(repo),
            "feat/en-title",
            "--json",
        ],
        tmp_path,
        env=fixture["env"],
    )
    assert proc.returncode == 1
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False
    assert payload["stopped"]["step"] == "commit_message"
    assert _events(fixture["log"], "full_suite") == []
    assert _git(repo, "rev-parse", "main").stdout.strip() == head_before

    _add_branch(repo, tmp_path / "wt_ok", "feat/ok-title", "ok.txt", "feat: 정상 제목")
    proc_batch = _run(
        [
            sys.executable,
            str(MERGE_CHAIN),
            "--batch",
            "feat/ok-title",
            "feat/en-title",
            "--repo",
            str(repo),
            "--json",
        ],
        tmp_path,
        env=fixture["env"],
    )
    assert proc_batch.returncode == 1
    payload_batch = json.loads(proc_batch.stdout)
    assert payload_batch["ok"] is False
    assert payload_batch["stopped"]["step"] == "commit_message"
    assert _events(fixture["log"], "full_suite") == []
    assert _git(repo, "rev-parse", "main").stdout.strip() == head_before


def _batch_plan_fixture(tmp_path: Path) -> tuple[Path, dict[str, Any]]:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "worker@example.com")
    _git(repo, "config", "user.name", "worker")
    (repo / "base.txt").write_text("base\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "chore: 기준")
    base_tree = _git(repo, "rev-parse", "main^{tree}").stdout.strip()
    final_tree = _git(repo, "rev-parse", "main^{tree}").stdout.strip()
    step = {"branch": "feat/b1", "merge_head": "1" * 40, "tree": final_tree}
    plan_evidence = {
        "base": "main",
        "base_tree": base_tree,
        "branches": ["feat/b1"],
        "steps": [step],
        "final_tree": final_tree,
    }
    evidence = {
        "kind": "batch",
        "suite": "full",
        "target": "tests/",
        "command": "uv run pytest tests/ -q -m not data_assets",
        "base": "main",
        "base_tree": base_tree,
        "branches": ["feat/b1"],
        "steps": [step],
        "final_tree": final_tree,
        "tree": final_tree,
        "exit_code": 0,
        "worktree_clean": True,
        "summary": "7 passed in 1.00s",
    }
    plan = {
        "steps": [{"commit": "2" * 40}],
        "evidence_plan": plan_evidence,
        "evidence": evidence,
    }
    return repo, plan


def test_publish_batch_evidence_rejects_missing_or_bad_evidence(tmp_path: Path) -> None:
    from scripts.orca_merge_chain import ChainError, _publish_batch_evidence

    repo, plan = _batch_plan_fixture(tmp_path)
    published = _publish_batch_evidence(repo, plan)
    data = json.loads(Path(published).read_text(encoding="utf-8"))
    assert data["exit_code"] == 0
    assert data["worktree_clean"] is True

    cases: list[dict[str, Any]] = []
    missing = dict(plan)
    missing["evidence"] = None
    cases.append(missing)
    exit_failed = dict(plan)
    exit_failed["evidence"] = {**plan["evidence"], "exit_code": 1}
    cases.append(exit_failed)
    tree_mismatch = dict(plan)
    tree_mismatch["evidence"] = {**plan["evidence"], "final_tree": "0" * 40}
    cases.append(tree_mismatch)
    dirty = dict(plan)
    dirty["evidence"] = {**plan["evidence"], "worktree_clean": False}
    cases.append(dirty)
    clean_missing = dict(plan)
    clean_missing["evidence"] = {
        key: value for key, value in plan["evidence"].items() if key != "worktree_clean"
    }
    cases.append(clean_missing)

    for bad_plan in cases:
        import pytest

        with pytest.raises(ChainError) as exc_info:
            _publish_batch_evidence(repo, bad_plan)
        assert exc_info.value.step == "evidence"


def test_batch_stops_before_merge_when_evidence_is_dirty(tmp_path: Path) -> None:
    fixture = _batch_fixture(tmp_path)
    repo = fixture["repo"]
    for index in (1, 2):
        _add_branch(
            repo,
            tmp_path / f"wt_b{index}",
            f"feat/b{index}",
            f"b{index}.txt",
            f"feat: {index}번 브랜치",
        )
    base_head = _git(repo, "rev-parse", "main").stdout.strip()
    env = dict(fixture["env"])
    env["FAKE_EVIDENCE_DIRTY"] = "1"

    proc = _run(
        [
            sys.executable,
            str(MERGE_CHAIN),
            "--batch",
            "feat/b1",
            "feat/b2",
            "--repo",
            str(repo),
            "--json",
        ],
        tmp_path,
        env=env,
    )

    assert proc.returncode == 1, proc.stderr or proc.stdout
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False
    assert payload["stopped"]["step"] == "evidence"
    assert payload["merged"] == []
    assert _git(repo, "rev-parse", "main").stdout.strip() == base_head
    assert _git(repo, "log", "--merges", "--format=%s", "main").stdout.strip() == ""
    assert not (repo / "b1.txt").exists()
    assert not (repo / "b2.txt").exists()
    remote_head = _git(repo, "ls-remote", "origin", "refs/heads/main").stdout.split()[0]
    assert remote_head == base_head


def test_batch_commit_failure_rolls_back_to_base_head_and_preserves_files(tmp_path: Path) -> None:
    fixture = _batch_fixture(tmp_path)
    repo = fixture["repo"]
    (repo / "notes.txt").write_text("base notes\n", encoding="utf-8")
    _git(repo, "add", "notes.txt")
    _git(repo, "commit", "-m", "docs: 메모 기준")
    _git(repo, "push", "origin", "main")
    for index in (1, 2):
        _add_branch(
            repo,
            tmp_path / f"wt_b{index}",
            f"feat/b{index}",
            f"b{index}.txt",
            f"feat: {index}번 브랜치",
        )
    base_head = _git(repo, "rev-parse", "main").stdout.strip()
    hook = repo / ".git" / "hooks" / "pre-commit"
    _executable(
        hook,
        """#!/bin/sh
branch="$(git symbolic-ref --short HEAD 2>/dev/null || true)"
if [ "$branch" = "main" ] && git diff --cached --name-only | grep -qx "b2.txt"; then
  echo "커밋 거부 시험" >&2
  exit 1
fi
exit 0
""",
    )
    (repo / "unrelated-untracked.txt").write_text("keep\n", encoding="utf-8")
    (repo / "notes.txt").write_text("local edit\n", encoding="utf-8")

    proc = _run(
        [
            sys.executable,
            str(MERGE_CHAIN),
            "--batch",
            "feat/b1",
            "feat/b2",
            "--repo",
            str(repo),
            "--json",
        ],
        tmp_path,
        env=fixture["env"],
    )

    assert proc.returncode == 1, proc.stderr or proc.stdout
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False
    assert payload["stopped"]["step"] == "merge"
    assert payload["rollback"]["reason"] == "rolled_back"
    assert payload["rolled_back"] == ["feat/b1"]
    assert payload["rollback"]["rolled_back"] == ["feat/b1"]
    assert any(
        item.get("branch") == "feat/b1" and item.get("status") == "rolled_back"
        for item in payload["steps"]
    )
    assert _git(repo, "rev-parse", "main").stdout.strip() == base_head
    assert _git(repo, "log", "--merges", "--format=%s", "main").stdout.strip() == ""
    assert not (repo / "b1.txt").exists()
    assert (repo / "unrelated-untracked.txt").read_text(encoding="utf-8") == "keep\n"
    assert (repo / "notes.txt").read_text(encoding="utf-8") == "local edit\n"
    remote_head = _git(repo, "ls-remote", "origin", "refs/heads/main").stdout.split()[0]
    assert remote_head == base_head


def test_auto_merge_once_runs_batch_chain_once_for_all_candidates(
    tmp_path: Path, monkeypatch
) -> None:
    import importlib
    import importlib.util

    module = importlib.import_module("scripts.orca_auto_merge")
    spec = importlib.util.spec_from_file_location(
        "_auto_merge_helpers", Path(__file__).with_name("test_orca_auto_merge_20261221.py")
    )
    assert spec is not None
    assert spec.loader is not None
    helpers = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helpers)

    repo = helpers._init_repo(tmp_path)
    helpers._make_branch(repo, "kwanbum217/first", "feat: 첫 번째")
    helpers._make_branch(repo, "kwanbum217/second", "feat: 두 번째")
    helpers._write_builder_capsule(repo, "task_b1", "kwanbum217/first")
    helpers._write_builder_capsule(repo, "task_b2", "kwanbum217/second")
    helpers._write_report(
        repo,
        helpers._write_review_capsule(repo, "task_r1", "task_b1"),
        helpers._pass_report(
            "task_r1", "kwanbum217/first", helpers._branch_head(repo, "kwanbum217/first")
        ),
    )
    helpers._write_report(
        repo,
        helpers._write_review_capsule(repo, "task_r2", "task_b2"),
        helpers._pass_report(
            "task_r2", "kwanbum217/second", helpers._branch_head(repo, "kwanbum217/second")
        ),
    )
    db_path = helpers._make_db(
        tmp_path,
        [
            helpers._builder_task("task_b1", ".orca/capsules/task_b1/capsule.yaml"),
            helpers._builder_task("task_b2", ".orca/capsules/task_b2/capsule.yaml"),
            helpers._review_task("task_r1", "2026-12-21T01:00:00Z"),
            helpers._review_task("task_r2", "2026-12-21T02:00:00Z"),
        ],
    )
    monkeypatch.setattr(module, "check_docker", lambda: True)
    monkeypatch.setattr(module, "find_busy_processes", lambda: [])
    if hasattr(module, "check_heavy_operation_conflicts"):
        monkeypatch.setattr(module, "check_heavy_operation_conflicts", lambda now=None: [])
    monkeypatch.setattr(
        module, "check_main_ci_failures", lambda base="main", workflow="ci.yml": (False, "")
    )

    chain_calls: list[list[str]] = []
    real_run = subprocess.run

    def fake_run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if any(str(part).endswith("orca_merge_chain.py") for part in argv) and "--batch" in argv:
            chain_calls.append([str(part) for part in argv])
            start = argv.index("--batch") + 1
            branches: list[str] = []
            for part in argv[start:]:
                if str(part).startswith("--"):
                    break
                branches.append(str(part))
            payload = {
                "ok": True,
                "merged": branches,
                "skipped": [],
                "cleanup_pending": [],
            }
            return subprocess.CompletedProcess(argv, 0, json.dumps(payload), "")
        return real_run(argv, **kwargs)

    monkeypatch.setattr(module.subprocess, "run", fake_run)

    payload, exit_code = helpers._run(module, repo, db_path, "--once")

    assert exit_code == 0
    assert len(chain_calls) == 1
    assert [item["branch"] for item in payload["merged"]] == [
        "kwanbum217/first",
        "kwanbum217/second",
    ]
    assert payload["failures"] == []
