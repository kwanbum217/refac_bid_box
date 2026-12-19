"""코디네이터 수작업 대체 도구(워크트리 준비, 색인 병합, 병합 체인, 공통 Intent 사실) 시험.

새 스크립트와 새 동작은 기준 코드에 없으므로 서브프로세스 호출과 확장 결과 단언으로
기준 트리에서 단언 실패가 나도록 합니다.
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

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = REPO_ROOT / "scripts"
WORKTREE_PREP = SCRIPTS / "orca_worktree_prep.py"
INDEX_MERGE = SCRIPTS / "orca_analysis_index_merge.py"
MERGE_CHAIN = SCRIPTS / "orca_merge_chain.py"


@pytest.fixture(autouse=True)
def _require_new_scripts() -> None:
    """기준 코드에는 새 스크립트가 없으므로 모든 시험이 기준 트리에서 단언 실패합니다."""
    assert WORKTREE_PREP.exists(), WORKTREE_PREP
    assert INDEX_MERGE.exists(), INDEX_MERGE
    assert MERGE_CHAIN.exists(), MERGE_CHAIN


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


def _init_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "worker@example.com")
    _git(repo, "config", "user.name", "worker")


# ---------------------------------------------------------------------------
# (a) 워크트리 준비 단일 명령
# ---------------------------------------------------------------------------


def _fake_orca(tmp_path: Path, terminals: list[dict[str, Any]]) -> tuple[dict[str, str], Path]:
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    log = tmp_path / "orca_calls.jsonl"
    terminals_file = tmp_path / "terminals.json"
    terminals_file.write_text(
        json.dumps({"ok": True, "result": {"terminals": terminals}}), encoding="utf-8"
    )
    script = bindir / "orca"
    payload = str(terminals_file)
    script.write_text(
        "#!/usr/bin/env python3\n"
        "import json, sys\n"
        f"LOG = {str(log)!r}\n"
        f"TERMINALS = {payload!r}\n"
        "args = sys.argv[1:]\n"
        "with open(LOG, 'a', encoding='utf-8') as fh:\n"
        "    fh.write(json.dumps(args) + chr(10))\n"
        "if args[:2] == ['terminal', 'list']:\n"
        "    print(open(TERMINALS, encoding='utf-8').read())\n"
        "    sys.exit(0)\n"
        "if args[:2] == ['terminal', 'close']:\n"
        "    print(json.dumps({'ok': True, 'result': {}}))\n"
        "    sys.exit(0)\n"
        "print(json.dumps({'ok': True, 'result': {}}))\n",
        encoding="utf-8",
    )
    script.chmod(0o755)
    env = dict(os.environ)
    env["PATH"] = f"{bindir}{os.pathsep}{env.get('PATH', '')}"
    return env, log


def _prepare_worktree_fixture(tmp_path: Path) -> dict[str, Any]:
    repo = tmp_path / "repo"
    _init_repo(repo)
    (repo / "README.md").write_text("base\n", encoding="utf-8")
    _git(repo, "add", "README.md")
    _git(repo, "commit", "-m", "chore: 기준 커밋")

    capsule_a = repo / ".orca" / "capsules" / "task_abc123"
    capsule_b = repo / ".orca" / "capsules" / "task_demo_intent"
    capsule_a.mkdir(parents=True)
    capsule_b.mkdir(parents=True)
    (capsule_a / "capsule.yaml").write_text('task_id: "task_abc123"\n', encoding="utf-8")
    (capsule_b / "capsule.yaml").write_text('task_id: "task_demo_intent"\n', encoding="utf-8")

    evidence = repo / ".orca" / "evidence"
    (evidence / "ref_a").mkdir(parents=True)
    (evidence / "ref_a" / "note.txt").write_text("ref evidence\n", encoding="utf-8")
    (evidence / "sample.md").write_text("# sample\n", encoding="utf-8")

    receipts = repo / ".orca" / "dispatch_receipts"
    receipts.mkdir(parents=True)
    (receipts / "task_live.json").write_text(
        json.dumps(
            {
                "schema": "ORCA_UNSUPERVISED_DISPATCH_RECEIPT_V1",
                "task_id": "task_live",
                "handle": "term_receipt",
                "terminal": "term_receipt",
            }
        ),
        encoding="utf-8",
    )

    wt = tmp_path / "wt"
    _git(repo, "worktree", "add", "-b", "feat/wt", str(wt), "main")
    terminals = [
        {
            "handle": "term_shell",
            "worktreePath": str(wt),
            "title": "wt",
            "connected": True,
            "writable": True,
            "verdict": "live",
        },
        {
            "handle": "term_receipt",
            "worktreePath": str(wt),
            "title": "reviewer",
            "connected": True,
            "writable": True,
            "verdict": "live",
        },
        {
            "handle": "term_worker",
            "worktreePath": str(wt),
            "title": "worker-task_x",
            "connected": True,
            "writable": True,
            "agentIdentity": "pi",
            "verdict": "live",
        },
        {
            "handle": "term_other",
            "worktreePath": str(tmp_path / "other-wt"),
            "title": "other",
            "connected": True,
            "writable": True,
            "verdict": "live",
        },
    ]
    env, log = _fake_orca(tmp_path, terminals)
    return {"repo": repo, "wt": wt, "env": env, "log": log, "terminals": terminals}


def test_worktree_prep_copies_capsules_evidence_sets_config_and_closes_only_empty_shell(
    tmp_path: Path,
) -> None:
    fixture = _prepare_worktree_fixture(tmp_path)
    repo = fixture["repo"]
    wt = fixture["wt"]
    env = fixture["env"]
    log = fixture["log"]

    proc = _run(
        [
            sys.executable,
            str(WORKTREE_PREP),
            str(wt),
            "--repo",
            str(repo),
            "--task-id",
            "task_abc123",
            "--intent",
            "demo_intent",
            "--evidence",
            "ref_a",
            "--evidence",
            "sample.md",
            "--json",
        ],
        tmp_path,
        env=env,
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout
    payload = json.loads(proc.stdout)
    assert payload["ok"] is True

    assert (wt / ".orca" / "capsules" / "task_abc123" / "capsule.yaml").read_text(
        encoding="utf-8"
    ) == ('task_id: "task_abc123"\n')
    assert (wt / ".orca" / "capsules" / "task_demo_intent" / "capsule.yaml").exists()
    assert (wt / ".orca" / "evidence" / "ref_a" / "note.txt").read_text(encoding="utf-8") == (
        "ref evidence\n"
    )
    assert (wt / ".orca" / "evidence" / "sample.md").exists()

    configured = _git(wt, "config", "--worktree", "--get", "orca.capsule")
    configured_path = configured.stdout.strip()
    assert configured_path == str(wt / ".orca" / "capsules" / "task_abc123" / "capsule.yaml")

    calls = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    list_calls = [c for c in calls if c[:2] == ["terminal", "list"]]
    assert list_calls == [["terminal", "list", "--worktree", f"path:{wt}", "--json"]]
    close_calls = [c for c in calls if c[:2] == ["terminal", "close"]]
    closed_handles = [c[c.index("--terminal") + 1] for c in close_calls]
    assert closed_handles == ["term_shell"]
    assert payload["closed_handles"] == ["term_shell"]


def test_worktree_prep_fails_loudly_when_evidence_missing(tmp_path: Path) -> None:
    fixture = _prepare_worktree_fixture(tmp_path)
    repo = fixture["repo"]
    wt = fixture["wt"]
    proc = _run(
        [
            sys.executable,
            str(WORKTREE_PREP),
            str(wt),
            "--repo",
            str(repo),
            "--task-id",
            "task_abc123",
            "--evidence",
            "does_not_exist",
            "--json",
        ],
        tmp_path,
        env=fixture["env"],
    )
    assert proc.returncode != 0
    config_proc = _run(["git", "config", "--worktree", "--get", "orca.capsule"], wt)
    assert config_proc.returncode != 0
    assert not (wt / ".orca" / "capsules" / "task_abc123").exists()
    assert not (wt / ".orca" / "evidence" / "does_not_exist").exists()


def test_worktree_prep_no_close_flag_skips_terminal_close(tmp_path: Path) -> None:
    fixture = _prepare_worktree_fixture(tmp_path)
    repo = fixture["repo"]
    wt = fixture["wt"]
    log = fixture["log"]
    proc = _run(
        [
            sys.executable,
            str(WORKTREE_PREP),
            str(wt),
            "--repo",
            str(repo),
            "--task-id",
            "task_abc123",
            "--no-close-shells",
            "--json",
        ],
        tmp_path,
        env=fixture["env"],
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout
    calls = (
        [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
        if log.exists()
        else []
    )
    assert not [c for c in calls if c[:2] == ["terminal", "close"]]


# ---------------------------------------------------------------------------
# (b) docs/analysis/index.yaml 경로 합집합 병합
# ---------------------------------------------------------------------------

CONFLICT_INDEX = """\
schema: analysis-index-v1
documents:
<<<<<<< HEAD
  - path: "docs/analysis/a.md"
    title: "A 분석"
    status: "active"
    topic: "입찰"
  - path: "docs/analysis/shared.md"
    title: "공유 (우리)"
    status: "active"
    topic: "입찰"
=======
  - path: "docs/analysis/b.md"
    title: "B 분석"
    status: "active"
    topic: "낙찰"
  - path: "docs/analysis/shared.md"
    title: "공유 (그들)"
    status: "active"
    topic: "낙찰"
>>>>>>> kwanbum217/feature
"""


def test_analysis_index_merge_unions_by_path_and_dedupes(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    ledger = root / "docs" / "analysis" / "index.yaml"
    ledger.parent.mkdir(parents=True)
    ledger.write_text(CONFLICT_INDEX, encoding="utf-8")

    proc = _run(
        [
            sys.executable,
            str(INDEX_MERGE),
            "--root",
            str(root),
            "--json",
        ],
        tmp_path,
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout
    payload = json.loads(proc.stdout)
    assert payload["merged_paths"] == [
        "docs/analysis/a.md",
        "docs/analysis/b.md",
        "docs/analysis/shared.md",
    ]
    assert payload["duplicates_removed"] == 1

    resolved = ledger.read_text(encoding="utf-8")
    assert "<<<<<<<" not in resolved
    assert "=======" not in resolved
    assert ">>>>>>>" not in resolved

    import yaml

    data = yaml.safe_load(resolved)
    assert data["schema"] == "analysis-index-v1"
    paths = [doc["path"] for doc in data["documents"]]
    assert paths == [
        "docs/analysis/a.md",
        "docs/analysis/b.md",
        "docs/analysis/shared.md",
    ]
    shared = next(doc for doc in data["documents"] if doc["path"] == "docs/analysis/shared.md")
    assert shared["title"] == "공유 (우리)"


def test_analysis_index_merge_handles_diff3_base_marker_and_dry_run(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    ledger = root / "docs" / "analysis" / "index.yaml"
    ledger.parent.mkdir(parents=True)
    text = (
        "schema: analysis-index-v1\n"
        "documents:\n"
        "<<<<<<< HEAD\n"
        '  - path: "docs/analysis/one.md"\n'
        "||||||| base\n"
        '  - path: "docs/analysis/base.md"\n'
        "=======\n"
        '  - path: "docs/analysis/two.md"\n'
        ">>>>>>> feature\n"
    )
    ledger.write_text(text, encoding="utf-8")

    dry = _run(
        [sys.executable, str(INDEX_MERGE), "--root", str(root), "--dry-run", "--json"],
        tmp_path,
    )
    assert dry.returncode == 0, dry.stderr or dry.stdout
    assert ledger.read_text(encoding="utf-8") == text
    dry_payload = json.loads(dry.stdout)
    assert dry_payload["merged_paths"] == [
        "docs/analysis/one.md",
        "docs/analysis/two.md",
    ]

    proc = _run([sys.executable, str(INDEX_MERGE), "--root", str(root)], tmp_path)
    assert proc.returncode == 0, proc.stderr or proc.stdout
    resolved = ledger.read_text(encoding="utf-8")
    assert "<<<<<<<" not in resolved
    assert "base.md" not in resolved


# ---------------------------------------------------------------------------
# (c) 병합 체인
# ---------------------------------------------------------------------------

FAKE_LEVEL1 = """\
#!/usr/bin/env python3
import json, os, sys
from pathlib import Path

args = sys.argv[1:]
log = Path(os.environ["FAKE_LOG"])
with log.open("a", encoding="utf-8") as fh:
    fh.write(json.dumps({"script": "level1", "argv": args, "cwd": os.getcwd()}) + chr(10))
branch = args[args.index("--branch") + 1] if "--branch" in args else ""
fail = os.environ.get("FAKE_LEVEL1_FAIL_BRANCH", "")
if fail and fail == branch:
    print(json.dumps({"verdict": "fail", "gates": {"gate1": {"status": "fail"}}}))
    sys.exit(1)
print(json.dumps({"verdict": "pass", "gates": {}}))
"""

FAKE_FULL_SUITE = """\
#!/usr/bin/env python3
import json, os, sys
from pathlib import Path

args = sys.argv[1:]
log = Path(os.environ["FAKE_LOG"])
with log.open("a", encoding="utf-8") as fh:
    fh.write(json.dumps({"script": "full_suite", "argv": args, "cwd": os.getcwd()}) + chr(10))
if os.environ.get("FAKE_FULL_SUITE_FAIL"):
    print("1 failed, 5 passed in 2.00s")
    sys.exit(1)
print("7 passed in 1.00s")
"""

FAKE_VALIDATE = """\
#!/usr/bin/env python3
import json, os, sys
from pathlib import Path

args = sys.argv[1:]
log = Path(os.environ["FAKE_LOG"])
with log.open("a", encoding="utf-8") as fh:
    fh.write(json.dumps({"script": "validate", "argv": args, "cwd": os.getcwd()}) + chr(10))
if os.environ.get("FAKE_VALIDATE_FAIL"):
    sys.exit(1)
"""


def _merge_fixture(tmp_path: Path) -> dict[str, Any]:
    repo = tmp_path / "repo"
    _init_repo(repo)
    scripts = repo / "scripts"
    scripts.mkdir()
    _executable(scripts / "orca_level1_gate.py", FAKE_LEVEL1)
    _executable(scripts / "premerge_full_suite_gate.py", FAKE_FULL_SUITE)
    _executable(scripts / "validate_agent_rules.py", FAKE_VALIDATE)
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

    hook = remote / "hooks" / "post-receive"
    _executable(
        hook,
        f'#!/bin/sh\necho \'{{"script": "push"}}\' >> {str(log)!r}\n',
    )

    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    orca = bindir / "orca"
    orca.write_text(
        "#!/usr/bin/env python3\n"
        "import json, os, sys\n"
        "from pathlib import Path\n"
        "args = sys.argv[1:]\n"
        "with Path(os.environ['FAKE_LOG']).open('a', encoding='utf-8') as fh:\n"
        "    fh.write(json.dumps({'script': 'orca', 'argv': args}) + chr(10))\n"
        "print(json.dumps({'ok': True, 'result': {}}))\n",
        encoding="utf-8",
    )
    orca.chmod(0o755)
    env["PATH"] = f"{bindir}{os.pathsep}{env.get('PATH', '')}"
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


def test_merge_chain_merges_serially_with_evidence_push_and_cleanup(tmp_path: Path) -> None:
    fixture = _merge_fixture(tmp_path)
    repo = fixture["repo"]
    remote = fixture["remote"]
    env = fixture["env"]
    log = fixture["log"]

    wt_one = tmp_path / "wt_one"
    wt_two = tmp_path / "wt_two"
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
    _add_branch_worktree(
        repo,
        wt_two,
        "feat/two",
        {
            "tests/test_two.py": "def test_two():\n    assert True\n",
            ".orca/capsules/task_demo/capsule.yaml": 'task_id: "task_demo"\n',
        },
        "feat: 두 번째 기능",
    )

    proc = _run(
        [
            sys.executable,
            str(MERGE_CHAIN),
            "--repo",
            str(repo),
            "feat/one",
            "feat/two",
            "--json",
        ],
        tmp_path,
        env=env,
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout
    payload = json.loads(proc.stdout)
    assert payload["ok"] is True
    assert payload["merged"] == ["feat/one", "feat/two"]

    events = _log_events(log)
    sequence = [e["script"] for e in events]
    assert sequence == [
        "level1",
        "full_suite",
        "validate",
        "push",
        "orca",
        "level1",
        "full_suite",
        "validate",
        "push",
        "orca",
    ]

    level1_one = events[0]["argv"]
    assert "--strict" in level1_one
    assert "--record-evidence" in level1_one
    assert "--json" in level1_one
    assert level1_one[level1_one.index("--branch") + 1] == "feat/one"
    assert level1_one[level1_one.index("--base") + 1] == "main"
    assert level1_one[level1_one.index("--repo") + 1] == str(wt_one)
    assert level1_one[level1_one.index("--capsule") + 1] == str(
        wt_one / ".orca" / "capsules" / "task_demo" / "capsule.yaml"
    )
    tests_one = [level1_one[i + 1] for i, tok in enumerate(level1_one) if tok == "--tests"]
    assert tests_one == ["tests/test_one.py"]

    assert events[1]["cwd"] == str(wt_one)
    assert events[1]["argv"] == ["--record"]
    assert events[2]["cwd"] == str(repo)
    assert events[2]["argv"] == ["--quiet"]
    assert events[4]["argv"][:2] == ["worktree", "rm"]
    assert f"path:{wt_one}" in events[4]["argv"]

    # main 에 두 병합 커밋이 --no-ff 로 생겼고 원격에 푸시되었습니다.
    merge_count = _git(repo, "rev-list", "--count", "--merges", "main").stdout.strip()
    assert merge_count == "2"
    subject = _git(repo, "log", "-1", "--format=%s", "main").stdout.strip()
    assert subject == "merge: 두 번째 기능"
    assert (repo / "tests" / "test_one.py").exists()
    assert (repo / "tests" / "test_two.py").exists()
    remote_main = _git(remote, "rev-parse", "main").stdout.strip()
    local_main = _git(repo, "rev-parse", "main").stdout.strip()
    assert remote_main == local_main

    # 워크트리 정리와 증거 복사가 완료되었습니다.
    assert not wt_one.exists()
    assert not wt_two.exists()
    assert _git(repo, "branch", "--list", "feat/one").stdout.strip() == ""
    assert _git(repo, "branch", "--list", "feat/two").stdout.strip() == ""
    copied = repo / ".orca" / "evidence" / "wt_wt_one" / "capsules" / "task_demo" / "capsule.yaml"
    assert copied.exists()


def test_merge_chain_stops_on_level1_failure_without_later_steps(tmp_path: Path) -> None:
    fixture = _merge_fixture(tmp_path)
    repo = fixture["repo"]
    env = dict(fixture["env"])
    env["FAKE_LEVEL1_FAIL_BRANCH"] = "feat/one"
    log = fixture["log"]

    wt_one = tmp_path / "wt_one"
    _add_branch_worktree(
        repo,
        wt_one,
        "feat/one",
        {"tests/test_one.py": "def test_one():\n    assert True\n"},
        "feat: 첫 번째 기능",
    )
    main_before = _git(repo, "rev-parse", "main").stdout.strip()

    proc = _run(
        [sys.executable, str(MERGE_CHAIN), "--repo", str(repo), "feat/one", "--json"],
        tmp_path,
        env=env,
    )
    assert proc.returncode != 0
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False
    assert payload["stopped"]["step"] == "level1_gate"
    assert [e["script"] for e in _log_events(log)] == ["level1"]
    assert _git(repo, "rev-parse", "main").stdout.strip() == main_before
    assert wt_one.exists()


def test_merge_chain_stops_on_full_suite_failure(tmp_path: Path) -> None:
    fixture = _merge_fixture(tmp_path)
    repo = fixture["repo"]
    env = dict(fixture["env"])
    env["FAKE_FULL_SUITE_FAIL"] = "1"
    log = fixture["log"]

    wt_one = tmp_path / "wt_one"
    _add_branch_worktree(
        repo,
        wt_one,
        "feat/one",
        {"tests/test_one.py": "def test_one():\n    assert True\n"},
        "feat: 첫 번째 기능",
    )
    main_before = _git(repo, "rev-parse", "main").stdout.strip()

    proc = _run(
        [sys.executable, str(MERGE_CHAIN), "--repo", str(repo), "feat/one", "--json"],
        tmp_path,
        env=env,
    )
    assert proc.returncode != 0
    payload = json.loads(proc.stdout)
    assert payload["stopped"]["step"] == "full_suite"
    assert [e["script"] for e in _log_events(log)] == ["level1", "full_suite"]
    assert _git(repo, "rev-parse", "main").stdout.strip() == main_before
    assert wt_one.exists()


def test_merge_chain_stops_and_aborts_on_conflict(tmp_path: Path) -> None:
    fixture = _merge_fixture(tmp_path)
    repo = fixture["repo"]
    env = fixture["env"]
    log = fixture["log"]

    wt_one = tmp_path / "wt_one"
    _add_branch_worktree(
        repo,
        wt_one,
        "feat/conflict",
        {
            "shared.txt": "branch\n",
            "tests/test_conflict.py": "def test_conflict():\n    assert True\n",
        },
        "feat: 충돌 변경",
    )
    (repo / "shared.txt").write_text("main\n", encoding="utf-8")
    _git(repo, "add", "shared.txt")
    _git(repo, "commit", "-m", "fix: main 쪽 변경")
    main_before = _git(repo, "rev-parse", "main").stdout.strip()

    proc = _run(
        [sys.executable, str(MERGE_CHAIN), "--repo", str(repo), "feat/conflict", "--json"],
        tmp_path,
        env=env,
    )
    assert proc.returncode != 0
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False
    assert payload["stopped"]["step"] == "merge"
    assert [e["script"] for e in _log_events(log)] == ["level1", "full_suite"]
    assert _git(repo, "rev-parse", "main").stdout.strip() == main_before
    status = _git(repo, "status", "--porcelain").stdout.strip()
    assert status == ""
    assert not (repo / ".git" / "MERGE_HEAD").exists()
    assert wt_one.exists()
    assert _git(repo, "branch", "--list", "feat/conflict").stdout.strip() != ""


def test_merge_chain_stops_on_rules_validation_failure_before_push(tmp_path: Path) -> None:
    fixture = _merge_fixture(tmp_path)
    repo = fixture["repo"]
    remote = fixture["remote"]
    env = dict(fixture["env"])
    env["FAKE_VALIDATE_FAIL"] = "1"
    log = fixture["log"]

    wt_one = tmp_path / "wt_one"
    _add_branch_worktree(
        repo,
        wt_one,
        "feat/one",
        {"tests/test_one.py": "def test_one():\n    assert True\n"},
        "feat: 첫 번째 기능",
    )
    remote_before = _git(remote, "rev-parse", "main").stdout.strip()

    proc = _run(
        [sys.executable, str(MERGE_CHAIN), "--repo", str(repo), "feat/one", "--json"],
        tmp_path,
        env=env,
    )
    assert proc.returncode != 0
    payload = json.loads(proc.stdout)
    assert payload["stopped"]["step"] == "rules"
    assert [e["script"] for e in _log_events(log)] == ["level1", "full_suite", "validate"]
    assert _git(remote, "rev-parse", "main").stdout.strip() == remote_before
    assert wt_one.exists()


def test_merge_chain_stops_when_base_branch_not_checked_out(tmp_path: Path) -> None:
    fixture = _merge_fixture(tmp_path)
    repo = fixture["repo"]
    env = fixture["env"]
    log = fixture["log"]

    wt_one = tmp_path / "wt_one"
    _add_branch_worktree(
        repo,
        wt_one,
        "feat/one",
        {"tests/test_one.py": "def test_one():\n    assert True\n"},
        "feat: 첫 번째 기능",
    )
    _git(repo, "checkout", "-b", "other")

    proc = _run(
        [sys.executable, str(MERGE_CHAIN), "--repo", str(repo), "feat/one", "--json"],
        tmp_path,
        env=env,
    )
    assert proc.returncode != 0
    payload = json.loads(proc.stdout)
    assert payload["stopped"]["step"] == "not_on_base"
    assert _log_events(log) == []


def test_merge_chain_stops_on_push_failure_before_cleanup(tmp_path: Path) -> None:
    fixture = _merge_fixture(tmp_path)
    repo = fixture["repo"]
    env = fixture["env"]
    log = fixture["log"]

    wt_one = tmp_path / "wt_one"
    _add_branch_worktree(
        repo,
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
            str(repo),
            "--remote",
            "missing-remote",
            "feat/one",
            "--json",
        ],
        tmp_path,
        env=env,
    )
    assert proc.returncode != 0
    payload = json.loads(proc.stdout)
    assert payload["stopped"]["step"] == "push"
    assert payload["merged"] == []
    assert [e["script"] for e in _log_events(log)] == ["level1", "full_suite", "validate"]
    assert wt_one.exists()


# ---------------------------------------------------------------------------
# (d) 공통 Intent 사실 자동 삽입
# ---------------------------------------------------------------------------

COMMON_ANCHORS = (
    "작업 트리는 현재 디렉터리이며",
    "git stash, git add -A",
    "너는 pi 워커다",
    "uv run python scripts/db_readonly_query.py",
    "worker_done 이 신원 문제로 거부되면 --type handoff",
)


def _minimal_intent() -> dict[str, Any]:
    return {
        "schema": "ORCA_TASK_INTENT_V1",
        "role": "builder",
        "objective": "공통 사실 자동 삽입을 확인한다.",
        "scope": ["scripts/example.py"],
        "acceptance": ["테스트 통과"],
        "risk": "medium",
    }


def test_expand_injects_common_forbidden_facts_when_intent_omits_them() -> None:
    from scripts.orca_taskctl import expand_intent_to_capsule

    capsule = expand_intent_to_capsule(_minimal_intent(), task_id="task_common", run_id="run_test")
    for anchor in COMMON_ANCHORS:
        assert capsule.count(anchor) == 1, anchor


def test_expand_does_not_duplicate_common_facts_when_intent_already_has_them() -> None:
    from scripts.orca_taskctl import expand_intent_to_capsule

    intent = _minimal_intent()
    intent["ground_truth"] = [
        (
            "재조사 불필요: 작업 트리는 현재 디렉터리이며 그 밖에 쓰면 계약 위반이다. "
            "git stash, git add -A, git config 쓰기, 푸시, --no-verify, pkill, killall 금지. "
            "워크트리에 .env 를 새로 만들거나 고치지 말 것. "
            "실제 Orca Run·Task·워커·운영 DB 쓰기 금지(시험은 모의 객체). "
            "주 저장소 .orca/ 와 ~/.claude 에 쓰지 말 것. 너는 pi 워커다. "
            "명령은 앞에서 끝까지 기다린다. sleep 폴링·pytest 병렬·새 라이브러리 금지. "
            "커밋은 feat:·test:·docs: 한국어 subject, Co-Authored-By 줄 없음. "
            "보고서 verification 은 scripts/orca_run_verification.py(선행 과업 산출물)가 있으면 그것으로 채운다. "
            "worker_done 이 신원 문제로 거부되면 --type handoff 로 보고 경로를 보내고 멈춘다."
        ),
        (
            "재조사 불필요: 워커의 DB 읽기는 `uv run python scripts/db_readonly_query.py <sql> --json` "
            "형태로만 한다. docker exec 로 mysql 을 직접 호출하지 않는다. "
            "`python scripts/db_readonly_query.py`(uv 없이) 와 --json 누락은 거부된다. "
            "지원되지 않는 SQL(sqlite, postgres 전용 구문)은 쓰지 않는다."
        ),
    ]
    capsule = expand_intent_to_capsule(intent, task_id="task_common", run_id="run_test")
    for anchor in COMMON_ANCHORS:
        assert capsule.count(anchor) == 1, anchor
