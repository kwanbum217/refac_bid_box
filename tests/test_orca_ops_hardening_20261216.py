"""Orca 조율 도구 보강(검증 실행 기록, 리뷰 회차 상한, 세션별 영수증) 시험.

세 가지를 각각 CLI 경계에서 확인합니다. 새 스크립트와 새 함수는 기준 코드에
없으므로 기준 트리에서는 단언 실패로 끝나도록 서브프로세스로 호출합니다. 테스트가
기준 트리 사본에서 실행되어도 경로가 어긋나지 않도록 모든 경로는 이 파일
위치에서 파생합니다.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
RUN_VERIFICATION = REPO_ROOT / "scripts" / "orca_run_verification.py"
TASKCTL = REPO_ROOT / "scripts" / "orca_taskctl.py"


def _run(
    argv: list[str], cwd: Path, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess:
    return subprocess.run(  # noqa: S603 - 고정 인자 목록으로 시험용 명령만 실행합니다
        argv,
        cwd=str(cwd),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=300,
        check=False,
        env=env,
    )


def _git(repo: Path, *args: str) -> None:
    proc = _run(["git", *args], repo)
    assert proc.returncode == 0, proc.stderr


def _probe(tmp_path: Path, name: str, body: str) -> str:
    """인용부호 문제 없이 실행할 명령 한 줄을 만듭니다."""
    script = tmp_path / name
    script.write_text(body, encoding="utf-8")
    return f"{sys.executable} {script}"


def _fake_uv(tmp_path: Path) -> tuple[dict[str, str], Path]:
    """허용 목록이 만든 인자 목록을 확인하려고 `uv` 를 가짜로 바꿉니다.

    실행기가 게이트 3 의 판정(uv run pytest ...)을 그대로 쓰면 인자 목록에 run,
    pytest 가 찍힙니다. PATH 앞에 두어 실제 pytest 를 돌리지 않습니다.
    """
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    log = tmp_path / "uv_argv.jsonl"
    script = bindir / "uv"
    script.write_text(
        "#!/usr/bin/env python3\n"
        "import json, sys\n"
        f"with open({str(log)!r}, 'a', encoding='utf-8') as handle:\n"
        "    handle.write(json.dumps(sys.argv[1:]) + chr(10))\n"
        "if any('fail' in arg for arg in sys.argv[1:]):\n"
        "    print('1 failed, 6 passed in 2.40s')\n"
        "    sys.exit(1)\n"
        "print('7 passed, 2 skipped in 1.20s')\n",
        encoding="utf-8",
    )
    script.chmod(0o755)
    env = dict(os.environ)
    env["PATH"] = f"{bindir}{os.pathsep}{env.get('PATH', '')}"
    return env, log


def _make_git_repo(tmp_path: Path) -> Path:
    """검증 실행기가 changed_files 를 계산할 최소 저장소를 만듭니다."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "worker@example.com")
    _git(repo, "config", "user.name", "worker")
    (repo / ".gitignore").write_text(".orca/evidence/\n", encoding="utf-8")
    (repo / "a.py").write_text("VALUE = 1\n", encoding="utf-8")
    _git(repo, "add", ".gitignore", "a.py")
    _git(repo, "commit", "-m", "chore: 기준 커밋")

    _git(repo, "checkout", "-b", "feat")
    (repo / "b.py").write_text("VALUE = 2\n", encoding="utf-8")
    ignored = repo / ".orca" / "evidence"
    ignored.mkdir(parents=True)
    (ignored / "run.log").write_text("log\n", encoding="utf-8")
    _git(repo, "add", "b.py")
    _git(repo, "add", "-f", ".orca/evidence/run.log")
    _git(repo, "commit", "-m", "feat: 변경 커밋")
    return repo


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="POSIX 셸 가짜 uv 실행기는 Windows 에서 실행할 수 없습니다",
)
def test_run_verification_records_exit_code_and_counts(tmp_path: Path) -> None:
    repo = _make_git_repo(tmp_path)
    env, uv_log = _fake_uv(tmp_path)
    report = tmp_path / "worker_done.json"
    proc = _run(
        [
            sys.executable,
            str(RUN_VERIFICATION),
            "--repo",
            str(repo),
            "--report",
            str(report),
            "--base",
            "main",
            "--branch",
            "HEAD",
            "--command",
            "pytest tests/case_pass.py -q",
            "--command",
            "pytest tests/case_fail.py -q",
            "--json",
        ],
        tmp_path,
        env=env,
    )
    assert proc.returncode == 1, proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["command_count"] == 2
    assert payload["failed_count"] == 1

    passing, failing = payload["verification"]
    assert passing["exit_code"] == 0
    assert passing["passed"] == 7
    assert passing["failed"] == 0
    assert passing["skipped"] == 2
    assert "7 passed" in passing["result"]

    assert failing["exit_code"] == 1
    assert failing["failed"] == 1
    assert "1 failed" in failing["result"]

    # 실행 인자는 게이트 3 의 판정 그대로(uv run pytest)입니다.
    argv_lines = [json.loads(line) for line in uv_log.read_text(encoding="utf-8").splitlines()]
    assert argv_lines == [
        ["run", "pytest", "tests/case_pass.py", "-q"],
        ["run", "pytest", "tests/case_fail.py", "-q"],
    ]

    written = json.loads(report.read_text(encoding="utf-8"))
    assert written["verification"] == payload["verification"]
    # gitignore 대상(.orca/evidence)은 커밋되어 있어도 변경 목록에 넣지 않습니다.
    assert written["changed_files"] == ["b.py"]


def test_run_verification_refuses_command_outside_gate3_allowlist(tmp_path: Path) -> None:
    repo = _make_git_repo(tmp_path)
    marker = tmp_path / "ran.txt"
    probe = tmp_path / "probe.py"
    probe.write_text(
        "import pathlib, sys\npathlib.Path(sys.argv[1]).write_text('ran')\n",
        encoding="utf-8",
    )
    command = f"{sys.executable} {probe} {marker}"
    report = tmp_path / "rejected.json"
    proc = _run(
        [
            sys.executable,
            str(RUN_VERIFICATION),
            "--repo",
            str(repo),
            "--report",
            str(report),
            "--base",
            "main",
            "--branch",
            "HEAD",
            "--command",
            command,
            "--json",
        ],
        tmp_path,
    )
    assert proc.returncode == 1, proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["failed_count"] == 1
    entry = payload["verification"][0]
    # 허용 목록 밖 명령은 실행하지 않고 거부로 기록합니다.
    assert entry["exit_code"] == 126
    assert entry["executed"] is False
    assert "허용 목록" in entry["result"]
    assert not marker.exists()


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="POSIX 셸 가짜 uv 실행기는 Windows 에서 실행할 수 없습니다",
)
def test_run_verification_reads_capsule_commands(tmp_path: Path) -> None:
    repo = _make_git_repo(tmp_path)
    env, _uv_log = _fake_uv(tmp_path)
    allowed = "pytest tests/case_pass.py -q"
    blocked = f"{sys.executable} scripts/lint_me.py"
    capsule = tmp_path / "capsule.yaml"
    capsule.write_text(
        f'task_id: "task_demo"\nverification_commands:\n  - "{allowed}"\n  - "{blocked}"\n',
        encoding="utf-8",
    )
    report = tmp_path / "capsule_report.json"
    proc = _run(
        [
            sys.executable,
            str(RUN_VERIFICATION),
            "--repo",
            str(repo),
            "--capsule",
            str(capsule),
            "--report",
            str(report),
            "--base",
            "main",
            "--branch",
            "HEAD",
        ],
        tmp_path,
        env=env,
    )
    assert proc.returncode == 1, proc.stderr
    written = json.loads(report.read_text(encoding="utf-8"))
    assert [item["command"] for item in written["verification"]] == [allowed, blocked]
    assert written["verification"][0]["exit_code"] == 0
    assert written["verification"][1]["exit_code"] == 126
    assert written["task_id"] == "task_demo"
    assert written["schema"] == "ORCA_WORKER_DONE_V2"


def _fake_orca(tmp_path: Path) -> dict[str, str]:
    """시험이 실제 Orca Run·Task 를 만들지 않도록 orca CLI 를 실패 스텁으로 둡니다."""
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    script = bindir / "orca"
    script.write_text(
        "#!/usr/bin/env python3\n"
        "import sys\n"
        "sys.stderr.write('stub orca: 실제 Task 를 만들지 않습니다\\n')\n"
        "sys.exit(1)\n",
        encoding="utf-8",
    )
    script.chmod(0o755)
    env = dict(os.environ)
    env["PATH"] = f"{bindir}{os.pathsep}{env.get('PATH', '')}"
    return env


def _fake_orca_create_success(tmp_path: Path) -> dict[str, str]:
    """시험 전용 task-create 응답으로 Task 생성 경로를 검증합니다."""
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    script = bindir / "orca"
    script.write_text(
        "#!/usr/bin/env python3\n"
        "import json, sys\n"
        "if sys.argv[1:3] == ['orchestration', 'task-create']:\n"
        "    print(json.dumps({'ok': True, 'result': {'taskId': 'task_b_review_cli'}}))\n"
        "    sys.exit(0)\n"
        "sys.exit(1)\n",
        encoding="utf-8",
    )
    script.chmod(0o755)
    env = dict(os.environ)
    env["PATH"] = f"{bindir}{os.pathsep}{env.get('PATH', '')}"
    return env


def _seed_chain(capsule_dir: Path, names: list[str]) -> None:
    for name in names:
        target = capsule_dir / name
        target.mkdir(parents=True, exist_ok=True)
        (target / "capsule.yaml").write_text(f'task_id: "{name}"\n', encoding="utf-8")
        (target / "rejection.json").write_text("{}\n", encoding="utf-8")


def _seed_review(capsule_dir: Path, name: str, target_task_id: str) -> None:
    """원 빌더 Task 를 가리키는 리뷰 Capsule 을 만듭니다."""
    target = capsule_dir / name
    target.mkdir(parents=True, exist_ok=True)
    (target / "capsule.yaml").write_text(
        f'task_id: "{name}"\nreview_target_task_id: "{target_task_id}"\n',
        encoding="utf-8",
    )


def _review_intent(tmp_path: Path, target_task_id: str) -> Path:
    intent = tmp_path / "review_intent.yaml"
    intent.write_text(
        'role: "reviewer"\n'
        'objective: "변경 검토"\n'
        f'target_task: "{target_task_id}"\n'
        "review_checklist:\n"
        '  - id: "scope"\n'
        '    question: "범위를 넘었는가"\n'
        '    defect_when: "yes"\n'
        '    how: "git diff 확인"\n',
        encoding="utf-8",
    )
    return intent


def test_create_refuses_fourth_review_round(tmp_path: Path) -> None:
    capsule_dir = tmp_path / "capsules"
    _seed_chain(capsule_dir, ["task_b"])
    for round_no in (1, 2, 3):
        _seed_review(capsule_dir, f"task_b_review_{round_no}", "task_b")
    intent = _review_intent(tmp_path, "task_b")
    proc = _run(
        [
            sys.executable,
            str(TASKCTL),
            "create",
            "--intent",
            str(intent),
            "--task-id",
            "task_b_review_4",
            "--capsule-dir",
            str(capsule_dir),
            "--skip-skill-receipt",
            "--json",
        ],
        tmp_path,
        env=_fake_orca(tmp_path),
    )
    assert proc.returncode == 5, proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["status"] == "review_round_limit_exceeded"
    assert payload["round"]["judged_round"] == 4
    assert payload["round"]["original_task_id"] == "task_b"
    assert "--allow-rework-round-exceed" in payload["message"]
    # 거부된 요청은 새 Capsule 을 남기지 않습니다.
    assert not (capsule_dir / "task_b_review_4").exists()


def test_rework_round_cap_refuses_fourth_round(tmp_path: Path) -> None:
    capsule_dir = tmp_path / "capsules"
    _seed_chain(capsule_dir, ["task_a", "task_a_rework", "task_a_rework_rework"])
    proc = _run(
        [
            sys.executable,
            str(TASKCTL),
            "rework",
            "--task-id",
            "task_a_rework_rework",
            "--reason",
            "같은 사유 반복",
            "--capsule-dir",
            str(capsule_dir),
            "--json",
        ],
        tmp_path,
    )
    assert proc.returncode == 5, proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["status"] == "rework_round_limit_exceeded"
    assert payload["round"]["judged_round"] == 4
    assert "--allow-rework-round-exceed" in payload["message"]
    assert "접근" in payload["message"]
    assert not (capsule_dir / "task_a_rework_rework_rework").exists()


def test_rework_round_cap_allows_explicit_override(tmp_path: Path) -> None:
    capsule_dir = tmp_path / "capsules"
    _seed_chain(capsule_dir, ["task_a", "task_a_rework", "task_a_rework_rework"])
    proc = _run(
        [
            sys.executable,
            str(TASKCTL),
            "rework",
            "--task-id",
            "task_a_rework_rework",
            "--reason",
            "승인된 연장",
            "--capsule-dir",
            str(capsule_dir),
            "--allow-rework-round-exceed",
            "--json",
        ],
        tmp_path,
        env=_fake_orca(tmp_path),
    )
    assert proc.returncode == 0, proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["status"] == "rework_created"
    assert payload["rework_round"]["allowed"] is True


GATE12_PROBE = (
    "import json, sys\n"
    "from scripts.orca_level1_gate import run_gate12_rework_round_cap as gate\n"
    "result = {}\n"
    "for label, path, allow in (\n"
    "    ('over', sys.argv[1], False),\n"
    "    ('allowed', sys.argv[1], True),\n"
    "    ('within', sys.argv[2], False),\n"
    "    ('missing', None, False),\n"
    "):\n"
    "    outcome = gate(path, allow_exceed=allow)\n"
    "    result[label] = {'status': outcome.status, 'required': outcome.required}\n"
    "print(json.dumps(result))\n"
)


def test_gate12_reports_round_cap_violation(tmp_path: Path) -> None:
    capsule_dir = tmp_path / "capsules"
    _seed_chain(
        capsule_dir,
        ["task_a", "task_a_rework", "task_a_rework_rework", "task_a_rework_rework_rework"],
    )
    over = capsule_dir / "task_a_rework_rework_rework" / "capsule.yaml"
    within = capsule_dir / "task_a_rework" / "capsule.yaml"
    proc = _run(
        [sys.executable, "-c", GATE12_PROBE, str(over), str(within)],
        REPO_ROOT,
    )
    assert proc.returncode == 0, proc.stderr
    result = json.loads(proc.stdout)
    assert result["over"]["status"] == "fail"
    assert result["over"]["required"] is True
    assert result["allowed"]["status"] == "pass"
    assert result["within"]["status"] == "pass"
    assert result["missing"]["status"] == "skipped"
    assert result["missing"]["required"] is False


REVIEW_ROUND_PROBE = (
    "import json, sys\n"
    "from scripts.orca_level1_gate import review_round_status, run_gate12_rework_round_cap\n"
    "capsule_dir = sys.argv[1]\n"
    "next_round = review_round_status(capsule_dir, 'task_b')\n"
    "second = review_round_status(capsule_dir, 'task_b', task_id='task_b_review_2')\n"
    "overridden = review_round_status(capsule_dir, 'task_b', allow_exceed=True)\n"
    "gate_fourth = run_gate12_rework_round_cap(\n"
    "    capsule_dir + '/task_b_review_4/capsule.yaml', allow_exceed=False\n"
    ")\n"
    "gate_second = run_gate12_rework_round_cap(\n"
    "    capsule_dir + '/task_b_review_2/capsule.yaml', allow_exceed=False\n"
    ")\n"
    "print(json.dumps({\n"
    "    'next_round': {k: next_round[k] for k in ('judged_round', 'exceeded', 'allowed')},\n"
    "    'second': second['judged_round'],\n"
    "    'overridden': {k: overridden[k] for k in ('judged_round', 'exceeded', 'allowed')},\n"
    "    'gate_fourth': gate_fourth.status,\n"
    "    'gate_second': gate_second.status,\n"
    "}))\n"
)


def test_review_round_cap_counts_by_original_builder(tmp_path: Path) -> None:
    capsule_dir = tmp_path / "capsules"
    _seed_chain(capsule_dir, ["task_b"])
    for round_no in (1, 2, 3, 4):
        _seed_review(capsule_dir, f"task_b_review_{round_no}", "task_b")
    proc = _run(
        [sys.executable, "-c", REVIEW_ROUND_PROBE, str(capsule_dir)],
        REPO_ROOT,
    )
    assert proc.returncode == 0, proc.stderr
    result = json.loads(proc.stdout)
    # 다음 리뷰는 다섯번째 회차이므로 거부 대상입니다.
    assert result["next_round"]["judged_round"] == 5
    assert result["next_round"]["exceeded"] is True
    assert result["next_round"]["allowed"] is False
    # 발급된 리뷰 Task 는 이름순 위치가 곧 회차입니다.
    assert result["second"] == 2
    # 명시 플래그가 있으면 상한을 넘어도 허용합니다.
    assert result["overridden"]["allowed"] is True
    # 게이트 12 도 같은 계보로 세므로 _rework 접미사가 없어도 4회차를 잡습니다.
    assert result["gate_fourth"] == "fail"
    assert result["gate_second"] == "pass"


def _review_intent_without_target(tmp_path: Path) -> Path:
    """대상 빌더 Task 를 밝히지 않은 리뷰 Intent 입니다."""
    intent = tmp_path / "review_intent_no_target.yaml"
    intent.write_text(
        'role: "reviewer"\n'
        'objective: "변경 검토"\n'
        "review_checklist:\n"
        '  - id: "scope"\n'
        '    question: "범위를 넘었는가"\n'
        '    defect_when: "yes"\n'
        '    how: "git diff 확인"\n',
        encoding="utf-8",
    )
    return intent


def test_create_refuses_reviewer_intent_without_target(tmp_path: Path) -> None:
    """대상 없는 리뷰 Intent 는 회차를 셀 수 없으므로 create 가 거부해야 합니다.

    거부하지 않으면 review_target_task_id 가 비어 회차 판정이 통째로 건너뛰어져
    새 이름의 리뷰 Task 가 상한 없이 발급됩니다.
    """
    capsule_dir = tmp_path / "capsules"
    _seed_chain(capsule_dir, ["task_b"])
    for round_no in (1, 2, 3):
        _seed_review(capsule_dir, f"task_b_review_{round_no}", "task_b")
    intent = _review_intent_without_target(tmp_path)
    proc = _run(
        [
            sys.executable,
            str(TASKCTL),
            "create",
            "--intent",
            str(intent),
            "--task-id",
            "task_b_review_anon",
            "--capsule-dir",
            str(capsule_dir),
            "--skip-skill-receipt",
            "--json",
        ],
        tmp_path,
        env=_fake_orca(tmp_path),
    )
    assert proc.returncode == 5, proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["status"] == "review_target_missing"
    assert "target_task" in payload["message"]
    assert "deps" in payload["message"]
    # 거부된 요청은 새 Capsule 을 남기지 않습니다.
    assert not (capsule_dir / "task_b_review_anon").exists()


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="POSIX 셸 가짜 orca 실행기는 Windows 에서 실행할 수 없습니다",
)
def test_create_uses_cli_deps_as_reviewer_target(tmp_path: Path) -> None:
    capsule_dir = tmp_path / "capsules"
    _seed_chain(capsule_dir, ["task_b"])
    intent = _review_intent_without_target(tmp_path)
    proc = _run(
        [
            sys.executable,
            str(TASKCTL),
            "create",
            "--intent",
            str(intent),
            "--task-id",
            "task_b_review_cli",
            "--capsule-dir",
            str(capsule_dir),
            "--deps",
            '["task_b"]',
            "--skip-skill-receipt",
            "--json",
        ],
        tmp_path,
        env=_fake_orca_create_success(tmp_path),
    )
    assert proc.returncode == 0, proc.stderr
    capsule = (capsule_dir / "task_b_review_cli" / "capsule.yaml").read_text(encoding="utf-8")
    assert 'review_target_task_id: "task_b"' in capsule


def test_create_rejects_conflicting_intent_and_cli_review_targets(tmp_path: Path) -> None:
    capsule_dir = tmp_path / "capsules"
    _seed_chain(capsule_dir, ["task_b", "task_c"])
    intent = _review_intent(tmp_path, "task_b")
    proc = _run(
        [
            sys.executable,
            str(TASKCTL),
            "create",
            "--intent",
            str(intent),
            "--task-id",
            "task_b_review_conflict",
            "--capsule-dir",
            str(capsule_dir),
            "--deps",
            '["task_c"]',
            "--skip-skill-receipt",
            "--json",
        ],
        tmp_path,
        env=_fake_orca(tmp_path),
    )
    assert proc.returncode == 5, proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["status"] == "review_target_mismatch"
    assert not (capsule_dir / "task_b_review_conflict").exists()


def test_create_cli_deps_still_enforces_fourth_review_round(tmp_path: Path) -> None:
    capsule_dir = tmp_path / "capsules"
    _seed_chain(capsule_dir, ["task_b"])
    for round_no in (1, 2, 3):
        _seed_review(capsule_dir, f"task_b_review_{round_no}", "task_b")
    intent = _review_intent_without_target(tmp_path)
    proc = _run(
        [
            sys.executable,
            str(TASKCTL),
            "create",
            "--intent",
            str(intent),
            "--task-id",
            "task_b_review_cli_4",
            "--capsule-dir",
            str(capsule_dir),
            "--deps",
            '["task_b"]',
            "--skip-skill-receipt",
            "--json",
        ],
        tmp_path,
        env=_fake_orca(tmp_path),
    )
    assert proc.returncode == 5, proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["status"] == "review_round_limit_exceeded"
    assert payload["round"]["judged_round"] == 4
    assert payload["review_target_task_id"] == "task_b"
    assert not (capsule_dir / "task_b_review_cli_4").exists()


GATE12_NO_TARGET_PROBE = (
    "import json, sys\n"
    "from scripts.orca_level1_gate import run_gate12_rework_round_cap as gate\n"
    "capsule_dir = sys.argv[1]\n"
    "anon = gate(capsule_dir + '/task_b_review_anon/capsule.yaml', allow_exceed=False)\n"
    "with_target = gate(capsule_dir + '/task_b_review_1/capsule.yaml', allow_exceed=False)\n"
    "builder = gate(capsule_dir + '/task_b/capsule.yaml', allow_exceed=False)\n"
    "print(json.dumps({\n"
    "    'anon': {'status': anon.status, 'required': anon.required},\n"
    "    'with_target': {'status': with_target.status, 'required': with_target.required},\n"
    "    'builder': {'status': builder.status, 'required': builder.required},\n"
    "}))\n"
)


def test_gate12_fails_reviewer_capsule_without_target(tmp_path: Path) -> None:
    """reviewer Capsule 에 대상이 없으면 게이트 12 는 fail 이어야 합니다."""
    capsule_dir = tmp_path / "capsules"
    _seed_chain(capsule_dir, ["task_b"])
    _seed_review(capsule_dir, "task_b_review_1", "task_b")
    anon = capsule_dir / "task_b_review_anon"
    anon.mkdir(parents=True, exist_ok=True)
    (anon / "capsule.yaml").write_text(
        'task_id: "task_b_review_anon"\nrole: "reviewer"\n', encoding="utf-8"
    )
    proc = _run(
        [sys.executable, "-c", GATE12_NO_TARGET_PROBE, str(capsule_dir)],
        REPO_ROOT,
    )
    assert proc.returncode == 0, proc.stderr
    result = json.loads(proc.stdout)
    assert result["anon"]["status"] == "fail"
    assert result["anon"]["required"] is True
    # 대상이 있는 리뷰는 정상 경로입니다.
    assert result["with_target"]["status"] == "pass"
    # 빌더 Capsule 은 회차 계보 판정으로 남아야 합니다.
    assert result["builder"]["status"] == "pass"


RECEIPT_PROBE = (
    "import json, pathlib, sys\n"
    "import scripts.orca_skill_receipt as receipt\n"
    "receipt_dir = pathlib.Path(sys.argv[1])\n"
    "legacy = pathlib.Path(sys.argv[2])\n"
    "receipt.LEGACY_RECEIPT_PATH = legacy\n"
    "active = {'handle': 'term_A'}\n"
    "receipt.get_orca_app_version = lambda timeout=15, orca_cmd=None: '1.2.3'\n"
    "receipt.get_canonical_skill_content = lambda timeout=15, orca_cmd=None: (\n"
    "    '정본 스킬 본문\\n',\n"
    "    'sha-fixed',\n"
    ")\n"
    "receipt.get_coordinator_handle = lambda timeout=15, orca_cmd=None: active['handle']\n"
    "issued = {}\n"
    "for handle in ('term_A', 'term_B'):\n"
    "    active['handle'] = handle\n"
    "    out = receipt.issue_skill_receipt(receipt_dir=receipt_dir, timeout=1)\n"
    "    issued[handle] = out['path']\n"
    "verify_a = receipt.verify_skill_receipt(\n"
    "    receipt_dir=receipt_dir, current_handle='term_A', timeout=1\n"
    ")\n"
    "verify_b_missing = receipt.verify_skill_receipt(\n"
    "    receipt_dir=receipt_dir / 'empty', current_handle='term_B', timeout=1\n"
    ")\n"
    "legacy.write_text(json.dumps(json.loads(\n"
    "    pathlib.Path(issued['term_A']).read_text(encoding='utf-8')\n"
    ")), encoding='utf-8')\n"
    "verify_b_legacy = receipt.verify_skill_receipt(\n"
    "    receipt_dir=receipt_dir / 'empty2', current_handle='term_B', timeout=1\n"
    ")\n"
    "print(json.dumps({\n"
    "    'issued': issued,\n"
    "    'verify_a_ok': verify_a['ok'],\n"
    "    'verify_a_scope': verify_a.get('receipt_scope'),\n"
    "    'verify_b_missing_error': verify_b_missing.get('error'),\n"
    "    'verify_b_legacy_error': verify_b_legacy.get('error'),\n"
    "}))\n"
)


def test_skill_receipt_is_scoped_per_coordinator_session(tmp_path: Path) -> None:
    receipt_dir = tmp_path / "receipts"
    legacy = tmp_path / "skill_receipt.json"
    proc = _run(
        [sys.executable, "-c", RECEIPT_PROBE, str(receipt_dir), str(legacy)],
        REPO_ROOT,
    )
    assert proc.returncode == 0, proc.stderr
    # issue 는 정본 본문을 표준출력으로 방출하므로 마지막 줄이 결과 JSON 입니다.
    payload = json.loads(proc.stdout.strip().splitlines()[-1])

    path_a = Path(payload["issued"]["term_A"])
    path_b = Path(payload["issued"]["term_B"])
    assert path_a != path_b
    assert path_a.name == "term_A.json"
    assert path_b.name == "term_B.json"
    assert path_a.exists()
    assert path_b.exists()

    # 다른 세션 발급이 앞선 세션 영수증을 덮어쓰지 않았습니다.
    content_a = json.loads(path_a.read_text(encoding="utf-8"))
    assert content_a["coordinator_handle"] == "term_A"
    assert content_a["receipt_scope"] == "session"

    assert payload["verify_a_ok"] is True
    assert payload["verify_a_scope"] == "session"
    # 세션 파일이 없으면 다른 세션 영수증을 집어 오지 않습니다.
    assert payload["verify_b_missing_error"] == "receipt_missing"
    # 기존 단일 파일 호환은 하되 핸들이 다르면 거부합니다.
    assert payload["verify_b_legacy_error"] == "coordinator_handle_mismatch"
