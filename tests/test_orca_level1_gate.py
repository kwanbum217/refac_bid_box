from __future__ import annotations

import datetime
import json
import shutil
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from scripts.orca_contract import verify_verification_truth
from scripts.orca_level1_gate import (
    check_command_reality,
    format_failed_nodes,
    format_human_output,
    get_git_changed_files,
    get_git_deleted_files,
    get_gitignored_committed_files,
    parse_arguments,
    parse_pytest_output,
    parse_validate_agent_rules_output,
    parse_verification_command,
    required_capabilities,
    requires_test_verification,
    run_gate1_changed_files,
    run_gate2_scope,
    run_gate3_tests,
    run_gate4_rules,
    run_gate4b_lint,
    run_gate5_review_report,
    run_gate6_worker_done,
    run_gate7_gitignored,
    run_gate8_commit_message,
    run_level1_gate,
)

GIT_BIN = shutil.which("git") or "/usr/bin/git"


@pytest.fixture(autouse=True)
def mock_subprocesses(monkeypatch):
    """비-git 하위 프로세스 호출(pytest, validate_agent_rules, ruff)을 mock 하여 Level 1 게이트 테스트 속도를 대폭 높입니다."""
    from scripts import orca_level1_gate

    orig_run_command_safe = orca_level1_gate.run_command_safe

    def mock_run_command_safe(cmd, cwd, timeout):
        cmd_str = " ".join(str(c) for c in cmd)
        if cmd and "git" in Path(str(cmd[0])).name:
            return orig_run_command_safe(cmd, cwd, timeout)

        if "ruff" in cmd_str:
            # ruff lint 시뮬레이션: cwd에 tests/test_x.py에 import json 이 있으면 위반 검출
            test_x = Path(cwd) / "tests" / "test_x.py"
            if test_x.exists() and "import json" in test_x.read_text(encoding="utf-8"):
                return 1, "tests/test_x.py:1:1: F401 `json` imported but unused", "", False
            return 0, "All checks passed!", "", False

        if "validate_agent_rules.py" in cmd_str:
            return 0, "검증 통과: 12/12 건.", "", False

        if "pytest" in cmd_str:
            return 0, "1 passed in 0.01s", "", False

        if "mypy" in cmd_str:
            return 0, "Success: no issues found in 24 source files", "", False

        return orig_run_command_safe(cmd, cwd, timeout)

    monkeypatch.setattr(orca_level1_gate, "run_command_safe", mock_run_command_safe)


def _init_git_repo(tmp_path: Path) -> tuple[Path, str, str]:
    """테스트용 임시 git 저장소를 생성합니다.

    main 과 feature 브랜치가 서로 다른 신규/수정 파일을 가지도록 구성합니다.
    """
    repo = tmp_path / "repo"
    repo.mkdir()

    subprocess.run(  # noqa: S603
        [GIT_BIN, "init", "-b", "main"],
        cwd=str(repo),
        check=True,
        capture_output=True,
    )

    # 1. Base 커밋 생성
    scripts_dir = repo / "scripts"
    scripts_dir.mkdir()
    (scripts_dir / "validate_agent_rules.py").write_text(
        "print('검증 통과: 12/12 건.')\n", encoding="utf-8"
    )
    (repo / "base.txt").write_text("base content\n", encoding="utf-8")
    (repo / "common.txt").write_text("common line 1\n", encoding="utf-8")
    subprocess.run(  # noqa: S603
        [GIT_BIN, "add", "."],
        cwd=str(repo),
        check=True,
        capture_output=True,
    )
    subprocess.run(  # noqa: S603
        [
            GIT_BIN,
            "-c",
            "user.email=test@example.com",
            "-c",
            "user.name=Test",
            "commit",
            "-m",
            "chore: 초기 베이스 커밋",
        ],
        cwd=str(repo),
        check=True,
        capture_output=True,
    )

    # 2. 작업 브랜치 생성 및 변경
    branch = "feature-branch"
    subprocess.run(  # noqa: S603
        [GIT_BIN, "checkout", "-b", branch],
        cwd=str(repo),
        check=True,
        capture_output=True,
    )
    (repo / "common.txt").write_text("common line 1\nmodified line 2\n", encoding="utf-8")
    (repo / "unique_new.txt").write_text("new file on branch\n", encoding="utf-8")
    subprocess.run(  # noqa: S603
        [GIT_BIN, "add", "."],
        cwd=str(repo),
        check=True,
        capture_output=True,
    )
    subprocess.run(  # noqa: S603
        [
            GIT_BIN,
            "-c",
            "user.email=test@example.com",
            "-c",
            "user.name=Test",
            "commit",
            "-m",
            "feat: 브랜치 변경 사항 반영",
        ],
        cwd=str(repo),
        check=True,
        capture_output=True,
    )

    # 3. main 브랜치에도 별도 커밋 추가
    subprocess.run(  # noqa: S603
        [GIT_BIN, "checkout", "main"],
        cwd=str(repo),
        check=True,
        capture_output=True,
    )
    (repo / "main_only.txt").write_text("main exclusive\n", encoding="utf-8")
    subprocess.run(  # noqa: S603
        [GIT_BIN, "add", "."],
        cwd=str(repo),
        check=True,
        capture_output=True,
    )
    subprocess.run(  # noqa: S603
        [
            GIT_BIN,
            "-c",
            "user.email=test@example.com",
            "-c",
            "user.name=Test",
            "commit",
            "-m",
            "chore: main extra commit",
        ],
        cwd=str(repo),
        check=True,
        capture_output=True,
    )

    return repo, "main", branch


def test_git_changed_files_distinguishes_changed_and_unique_new(tmp_path: Path):
    """(1) changed_files(merge-base diff)와 unique_new_files(차집합)의 구분을 검증합니다."""
    repo, base, branch = _init_git_repo(tmp_path)

    changed, unique, renames = get_git_changed_files(repo, base, branch)
    assert renames == []

    # common.txt 는 수정되었으므로 changed 에 포함되지만 base 에도 있으므로 unique 엔 없음
    assert "common.txt" in changed
    assert "unique_new.txt" in changed
    assert "unique_new.txt" in unique
    assert "common.txt" not in unique
    assert "main_only.txt" not in unique

    # 게이트 1 실행 결과 확인
    g1 = run_gate1_changed_files(repo, base, branch)
    assert g1.status == "pass"
    assert g1.raw_data["changed_files"] == changed
    assert g1.raw_data["unique_new_files"] == unique


def test_gate2_detects_scope_excess(tmp_path: Path):
    """(2) Capsule allowed_write_files 초과 파일이 정확히 검출되는지 검증합니다."""
    capsule = tmp_path / "capsule.yaml"
    capsule.write_text(
        """schema: ORCA_TASK_CAPSULE_V2
version: "2.1.0"
mode: worker
task_id: "task_test"
allowed_write_files:
  - "scripts/allowed.py"
  - "tests/..."
""",
        encoding="utf-8",
    )

    # 허용 범위 내 변경
    g_pass = run_gate2_scope(["scripts/allowed.py", "tests/test_foo.py"], capsule)
    assert g_pass.status == "pass"
    assert g_pass.raw_data["excess_files"] == []

    # 허용 범위 외 변경 포함
    g_fail = run_gate2_scope(
        ["scripts/allowed.py", "src/ml/unauthorized.py", "README.md"],
        capsule,
    )
    assert g_fail.status == "fail"
    assert "src/ml/unauthorized.py" in g_fail.raw_data["excess_files"]
    assert "README.md" in g_fail.raw_data["excess_files"]
    assert "scripts/allowed.py" not in g_fail.raw_data["excess_files"]


def test_gate2_skipped_when_capsule_not_specified():
    """(3) Capsule 미지정 시 게이트 2가 skipped 처리되며 pass 로 계산되지 않음을 검증합니다."""
    g = run_gate2_scope(["any_file.py"], None)
    assert g.status == "skipped"
    assert g.raw_data["excess_files"] == []


def test_pytest_output_parser_and_node_truncation():
    """(4) pytest 실패 시 요약 줄과 실패 노드(최대 5개 + 외 N건) 파싱을 검증합니다."""
    pytest_fail_output = """
.F..F.F.F.F.F.F.                                                      [100%]
=================================== FAILURES ===================================
__________________________________ test_fail1 __________________________________
FAILED tests/test_demo.py::test_one - AssertionError: 1 != 2
FAILED tests/test_demo.py::test_two - AssertionError: 2 != 3
FAILED tests/test_demo.py::test_three - AssertionError: 3 != 4
FAILED tests/test_demo.py::test_four - AssertionError: 4 != 5
FAILED tests/test_demo.py::test_five - AssertionError: 5 != 6
FAILED tests/test_demo.py::test_six - AssertionError: 6 != 7
FAILED tests/test_demo.py::test_seven - AssertionError: 7 != 8
=========================== 7 failed, 9 passed in 0.12s ===========================
"""
    summary, failed_nodes = parse_pytest_output(pytest_fail_output, "")
    assert summary == "7 failed, 9 passed in 0.12s"
    assert len(failed_nodes) == 7
    assert failed_nodes[0] == "tests/test_demo.py::test_one"

    formatted = format_failed_nodes(failed_nodes, max_show=5)
    assert "tests/test_demo.py::test_one" in formatted
    assert "tests/test_demo.py::test_five" in formatted
    assert "(외 2건)" in formatted
    assert "tests/test_demo.py::test_six" not in formatted


def test_gate3_handles_test_failure_exit_code_and_skipped(tmp_path: Path):
    """(4) Gate 3 실행 시 실패 및 미지정(skipped)을 검증합니다."""
    # 1. 미지정 시 skipped
    g_skip = run_gate3_tests([], tmp_path)
    assert g_skip.status == "skipped"

    # 2. 실행 실패 모의
    with patch("scripts.orca_level1_gate.run_command_safe") as mock_cmd:
        mock_cmd.return_value = (
            1,
            "FAILED tests/test_a.py::test_bad\n1 failed in 0.01s",
            "",
            False,
        )
        g_fail = run_gate3_tests(["tests/test_a.py"], tmp_path)
        assert g_fail.status == "fail"
        assert g_fail.raw_data["results"][0]["failed_nodes"] == ["tests/test_a.py::test_bad"]


def test_human_output_never_exceeds_max_chars(tmp_path: Path):
    """(5) 대량의 출력이 발생해도 사람이 읽는 출력이 --max-chars 이하로 절단됨을 검증합니다."""
    repo, base, branch = _init_git_repo(tmp_path)

    # 100자 상한으로 실행
    _code, output = run_level1_gate(
        base=base,
        branch=branch,
        repo=repo,
        max_chars=100,
        as_json=False,
    )
    assert len(output) <= 100
    assert output.endswith("...(잘림)")


def test_timeout_reported_as_tool_error(tmp_path: Path):
    """(6) subprocess 타임아웃 발생 시 도구 오류(종료 코드 2)로 처리됨을 검증합니다."""
    repo, base, branch = _init_git_repo(tmp_path)

    with patch("scripts.orca_level1_gate.run_command_safe") as mock_cmd:
        # 타임아웃 플래그 True 반환 모의
        mock_cmd.return_value = (-1, "", "Command timed out", True)

        code, output = run_level1_gate(
            base=base,
            branch=branch,
            repo=repo,
            as_json=False,
        )
        assert code == 2
        assert "타임아웃" in output or "도구 오류" in output


def test_json_output_is_valid_and_contains_all_gate_keys(tmp_path: Path):
    """(7) --json 출력이 유효한 JSON 이고 모든 게이트 상태를 담고 있음을 검증합니다."""
    repo, base, branch = _init_git_repo(tmp_path)

    code, output = run_level1_gate(
        base=base,
        branch=branch,
        repo=repo,
        as_json=True,
    )
    assert code == 0
    data = json.loads(output)
    assert data["verdict"] == "pass"
    assert data["exit_code"] == 0
    assert "summary" in data
    assert data["summary"]["total"] == 8
    assert data["summary"]["passed"] >= 1

    gates = data["gates"]
    assert "gate1_changed_files" in gates
    assert "gate2_scope" in gates
    assert "gate3_tests" in gates
    assert "gate4_rules" in gates
    assert "gate4b_lint" in gates
    assert "gate5_review_report" in gates
    assert "gate7_gitignored" in gates
    assert "gate8_commit_message" in gates
    assert gates["gate1_changed_files"]["status"] == "pass"
    assert gates["gate2_scope"]["status"] == "skipped"
    assert gates["gate7_gitignored"]["status"] == "pass"
    assert gates["gate8_commit_message"]["status"] == "skipped"

    # 키가 실제 게이트를 가리키는지 확인합니다. 키 목록이 append 순서보다
    # 짧으면 뒤 게이트가 한 칸씩 밀려 gate_6 으로 흘러나갑니다.
    assert data["summary"]["total"] == len(gates)
    assert not [k for k in gates if k.startswith("gate_")], sorted(gates)
    assert gates["gate4_rules"]["name"] == "게이트 4 규칙 검증"
    assert gates["gate4b_lint"]["name"] == "게이트 4b 린터"
    assert gates["gate5_review_report"]["name"] == "게이트 5 리뷰 보고"
    assert gates["gate8_commit_message"]["name"] == "게이트 8 커밋 메시지"


def test_validate_agent_rules_output_parser():
    """Gate 4 validate_agent_rules 출력 파서 동작을 검증합니다."""
    stdout = """
============================================================
다중 에이전트 규칙 정합성 검증 (pre-commit / v2)
============================================================
[PASS] CLAUDE.md thin pointer
------------------------------------------------------------
검증 통과: 12/12 건.
"""
    summary = parse_validate_agent_rules_output(stdout, "")
    assert summary == "검증 통과: 12/12 건."


def test_gate4_rules_execution(tmp_path: Path):
    """Gate 4 validate_agent_rules 실행 성공/실패 동작을 검증합니다."""
    repo = tmp_path / "fake_repo"
    repo.mkdir()
    scripts_dir = repo / "scripts"
    scripts_dir.mkdir()
    script = scripts_dir / "validate_agent_rules.py"
    script.write_text("print('검증 통과: 12/12 건.')\n", encoding="utf-8")

    g_pass = run_gate4_rules(repo)
    assert g_pass.status == "pass"
    assert g_pass.summary == "검증 통과: 12/12 건."


def test_gate5_review_report_pass_and_fail(tmp_path: Path):
    """Gate 5 리뷰 보고서 통과 및 실패 케이스를 검증합니다."""
    capsule = tmp_path / "capsule.yaml"
    capsule.write_text(
        """schema: ORCA_TASK_CAPSULE_V2
review_checklist:
  - id: check_1
    question: "위반이 없는가?"
    defect_when: "no"
""",
        encoding="utf-8",
    )

    pass_report = tmp_path / "pass_report.json"
    pass_report.write_text(
        json.dumps(
            {
                "reviewed_branch": "kwanbum217/test-branch",
                "reviewed_commit": "a" * 40,
                "verdict": "pass",
                "checklist_results": [{"id": "check_1", "answer": "yes", "evidence": "good"}],
                "blocking_issues": [],
            }
        ),
        encoding="utf-8",
    )

    fail_report = tmp_path / "fail_report.json"
    fail_report.write_text(
        json.dumps(
            {
                "reviewed_branch": "kwanbum217/test-branch",
                "reviewed_commit": "a" * 40,
                "verdict": "pass",
                "checklist_results": [
                    {"id": "check_1", "answer": "no", "evidence": "defect found"}
                ],
                "blocking_issues": [],
            }
        ),
        encoding="utf-8",
    )

    g_pass = run_gate5_review_report(pass_report, capsule)
    assert g_pass.status == "pass"

    g_fail = run_gate5_review_report(fail_report, capsule)
    assert g_fail.status == "fail"


def test_cli_argument_parsing():
    """CLI 인자 파싱 및 기본값을 검증합니다."""
    args = parse_arguments(
        [
            "--base",
            "origin/main",
            "--branch",
            "my-feat",
            "--tests",
            "tests/test_a.py",
            "--tests",
            "tests/test_b.py",
            "--max-chars",
            "1500",
            "--json",
        ]
    )
    assert args.base == "origin/main"
    assert args.branch == "my-feat"
    assert args.tests == ["tests/test_a.py", "tests/test_b.py"]
    assert args.max_chars == 1500
    assert args.json is True


def test_format_human_output_structure():
    """사람용 텍스트 출력 형식을 검증합니다."""
    from scripts.orca_level1_gate import GateResult

    gates = [
        GateResult("게이트 1", "pass", "1건 변경"),
        GateResult("게이트 2", "skipped", "미지정"),
        GateResult("게이트 3", "fail", "1건 실패", details=["실패 상세"]),
    ]
    out = format_human_output(gates, "fail", 1, 1, 1)
    assert "[PASS]     게이트 1" in out
    assert "[SKIPPED]  게이트 2" in out
    assert "[FAIL]     게이트 3" in out
    assert "최종 판정: FAIL (통과 1 / 건너뜀 1 / 실패 1)" in out


def test_gate4b_lint_detects_repo_wide_violation(tmp_path: Path):
    """게이트 4b 는 워커가 지정하지 않은 경로의 위반도 잡아야 합니다."""
    repo = tmp_path / "lint_repo"
    (repo / "tests").mkdir(parents=True)
    (repo / "pyproject.toml").write_text(
        '[tool.ruff]\nline-length = 120\n[tool.ruff.lint]\nselect = ["F"]\n',
        encoding="utf-8",
    )
    (repo / "src.py").write_text("x = 1\n", encoding="utf-8")
    # 워커가 src 만 검사했다면 놓쳤을 위치에 미사용 import 를 둔다
    (repo / "tests" / "test_x.py").write_text("import json\n", encoding="utf-8")

    g_fail = run_gate4b_lint(repo)
    assert g_fail.status == "fail"
    assert any("test_x.py" in line for line in g_fail.details)

    (repo / "tests" / "test_x.py").write_text("x = 2\n", encoding="utf-8")
    g_pass = run_gate4b_lint(repo)
    assert g_pass.status == "pass"


def test_strict_mode_treats_skipped_gates_as_failure(tmp_path: Path):
    """건너뛴 게이트는 검증하지 않았다는 뜻이므로 --strict 에서 통과가 아닙니다.

    Capsule, 테스트, 리뷰 보고를 전부 생략하면 3개 게이트가 skipped 인데
    기본 모드는 이를 통과로 계산합니다. 병합 판정에는 --strict 를 씁니다.
    """
    repo, base, branch = _init_git_repo(tmp_path)

    code, output = run_level1_gate(base=base, branch=branch, repo=repo, as_json=True)
    data = json.loads(output)
    assert code == 0
    assert data["verdict"] == "pass"
    assert data["summary"]["skipped"] >= 1

    strict_code, strict_output = run_level1_gate(
        base=base, branch=branch, repo=repo, as_json=True, strict=True
    )
    strict_data = json.loads(strict_output)
    assert strict_code == 1
    assert strict_data["verdict"] == "fail"
    assert strict_data["summary"]["failed"] == 0
    assert strict_data["summary"]["skipped"] == data["summary"]["skipped"]


def _write_passing_test(repo: Path) -> None:
    """임시 저장소에 항상 통과하는 pytest 파일을 만듭니다."""
    tests_dir = repo / "tests"
    tests_dir.mkdir(exist_ok=True)
    (tests_dir / "test_ok.py").write_text("def test_ok():\n    assert True\n", encoding="utf-8")


def _write_capsule(tmp_path: Path, write_files: list[str]) -> Path:
    """allowed_write_files 만 지정한 최소 Capsule 을 만듭니다."""
    lines = ["schema: ORCA_TASK_CAPSULE_V2", "allowed_write_files:"]
    lines += [f'  - "{entry}"' for entry in write_files]
    tmp_path.mkdir(parents=True, exist_ok=True)
    path = tmp_path / "capsule.yaml"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def test_gate5_is_not_required_when_review_report_absent(tmp_path: Path):
    """리뷰 보고를 넘기지 않은 호출에서 게이트 5 는 적용 대상이 아닙니다.

    finalize 는 Level 1 을 먼저 돌리고 리뷰어를 그 뒤에 돌리므로, 이 시점에
    보고서는 존재할 수 없습니다. 이를 필수 건너뜀으로 세면 --strict 가 어떤
    입력에도 fail 을 냅니다.
    """
    capsule = _write_capsule(tmp_path, ["src/a.py"])

    result = run_gate5_review_report(None, capsule)
    assert result.status == "skipped"
    assert result.required is False


def test_strict_passes_when_only_non_required_gate_is_skipped(tmp_path: Path):
    """필수 게이트가 전부 검증되면 게이트 5 건너뜀만으로 strict 가 실패하지 않습니다.

    이것이 finalize --strict 가 어떤 입력에도 exit 1 을 내던 조합 회귀의
    재발 방지 테스트입니다.
    """
    repo, base, branch = _init_git_repo(tmp_path)
    capsule = _write_capsule(tmp_path, ["docs/note.md", "common.txt", "unique_new.txt"])
    _write_passing_test(repo)

    code, output = run_level1_gate(
        base=base,
        branch=branch,
        repo=repo,
        capsule=capsule,
        tests=["tests/test_ok.py -q"],
        as_json=True,
        strict=True,
    )
    data = json.loads(output)
    assert data["gates"]["gate3_tests"]["status"] == "pass"
    assert data["gates"]["gate5_review_report"]["status"] == "skipped"
    assert data["gates"]["gate5_review_report"]["required"] is False
    assert data["summary"]["blocking_skipped"] == []
    assert data["verdict"] == "pass"
    assert code == 0


def test_strict_still_fails_when_code_capsule_runs_no_tests(tmp_path: Path):
    """코드를 고치는 Task 가 테스트 없이 strict 를 통과하면 원래의 fail-open 입니다."""
    repo, base, branch = _init_git_repo(tmp_path)
    capsule = _write_capsule(tmp_path, ["src/a.py", "common.txt", "unique_new.txt"])

    code, output = run_level1_gate(
        base=base,
        branch=branch,
        repo=repo,
        capsule=capsule,
        as_json=True,
        strict=True,
    )
    data = json.loads(output)
    assert data["gates"]["gate3_tests"]["status"] == "skipped"
    assert data["gates"]["gate3_tests"]["required"] is True
    assert "게이트 3 테스트" in data["summary"]["blocking_skipped"]
    assert data["verdict"] == "fail"
    assert code == 1


def test_requires_test_verification_exempts_only_documents():
    """코드 확장자를 나열하면 목록에 없는 형식이 조용히 면제됩니다.

    2026-08-19 까지 `.py` 만 코드로 보아 `.ts`, `.tsx`, Dockerfile 변경이
    테스트 없이 strict 를 통과했습니다. 기본은 검증 필요이고 문서만 바뀐 것이
    증명될 때만 면제합니다.
    """
    assert requires_test_verification(["src/a.py"]) is True
    assert requires_test_verification(["frontend/src/page.tsx"]) is True
    assert requires_test_verification(["frontend/src/api.ts"]) is True
    assert requires_test_verification(["frontend/Dockerfile"]) is True
    assert requires_test_verification(["config/settings.json"]) is True

    assert requires_test_verification(["docs/a.md"]) is False
    assert requires_test_verification(["README.rst", "docs/b.adoc"]) is False

    # 하나라도 문서가 아니면 필수입니다.
    assert requires_test_verification(["docs/a.md", "src/a.py"]) is True

    # 변경이 없으면 검증할 대상도 없습니다. 무작업 완료는 commit_count 검사가 막습니다.
    assert requires_test_verification([]) is False


def test_frontend_change_without_tests_fails_strict(tmp_path: Path):
    """프론트엔드 코드를 고치고 테스트를 하나도 돌리지 않으면 strict 는 통과가 아닙니다."""
    repo, base, branch = _init_git_repo(tmp_path)
    # 이 임시 저장소의 실제 변경 파일은 .txt 이므로 문서 면제 대상이 아닙니다.
    capsule = _write_capsule(tmp_path, ["common.txt", "unique_new.txt"])

    code, output = run_level1_gate(
        base=base, branch=branch, repo=repo, capsule=capsule, as_json=True, strict=True
    )
    data = json.loads(output)
    assert data["gates"]["gate3_tests"]["required"] is True
    assert "게이트 3 테스트" in data["summary"]["blocking_skipped"]
    assert code == 1


def test_gate5_requires_capsule_when_review_report_given(tmp_path: Path):
    """보고서를 명시했는데 Capsule 이 없으면 N/A 가 아니라 호출 오류입니다.

    N/A 로 처리하면 리뷰를 요구한 호출이 조용히 검증 없이 통과합니다.
    """
    from scripts.orca_level1_gate import GateToolError

    report = tmp_path / "review.json"
    report.write_text(json.dumps({"verdict": "pass"}), encoding="utf-8")

    with pytest.raises(GateToolError, match="capsule"):
        run_gate5_review_report(report, None)

    # 보고서를 아예 안 준 호출은 종전대로 적용 대상이 아닙니다.
    assert run_gate5_review_report(None, None).required is False


# ---------------------------------------------------------------------------
# 검증 명령 일반화와 rename 판정 (2026-08-19)
# ---------------------------------------------------------------------------


def _git(repo: Path, *args: str) -> None:
    subprocess.run(  # noqa: S603
        [GIT_BIN, *args], cwd=str(repo), check=True, capture_output=True
    )


def test_rename_to_document_suffix_does_not_exempt_verification(tmp_path: Path):
    """코드 파일을 문서 확장자로 옮긴 변경이 문서 전용 면제를 받으면 안 됩니다.

    --name-only 는 rename 의 새 경로만 알려 주므로 `a.py` -> `docs.md` 가
    문서 변경으로 보였습니다. 원본 경로까지 판정에 넣습니다.
    """
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    (repo / "a.py").write_text("def f():\n    return 1\n", encoding="utf-8")
    _git(repo, "add", "a.py")
    _git(repo, "-c", "user.email=t@example.com", "-c", "user.name=t", "commit", "-m", "base")
    _git(repo, "checkout", "-b", "feature")
    _git(repo, "mv", "a.py", "docs.md")
    _git(repo, "-c", "user.email=t@example.com", "-c", "user.name=t", "commit", "-m", "rename")

    changed, _unique, renames = get_git_changed_files(repo, "main", "feature")
    assert changed == ["docs.md"]
    assert renames == ["a.py"]

    # 새 경로만 보면 면제되지만, 원본을 함께 보면 backend 검증이 필요합니다.
    assert requires_test_verification(changed) is False
    assert required_capabilities(changed + renames) == {"backend_pytest"}

    g1 = run_gate1_changed_files(repo, "main", "feature")
    assert g1.raw_data["rename_sources"] == ["a.py"]


def test_required_capabilities_separates_change_kinds():
    """영역 하나로 묶으면 그 영역의 아무 명령이나 하나로 덮인 것이 됩니다."""
    assert required_capabilities(["src/a.py"]) == {"backend_pytest", "backend_mypy"}
    assert required_capabilities(["frontend/src/App.tsx"]) == {"frontend_test", "frontend_build"}
    assert required_capabilities(["frontend/README.md"]) == set()

    # infra 변경을 backend pytest 가 덮으면 안 됩니다.
    assert required_capabilities(["Dockerfile"]) == {"docker_build:."}
    # 빌드 컨텍스트를 정하는 파일이라 잘못 고치면 pytest 는 통과하고 빌드만 깨집니다.
    assert required_capabilities([".dockerignore"]) == {"docker_build:."}

    # 컨텍스트가 다르면 다른 능력입니다. 루트 .dockerignore 가 frontend/ 를
    # 제외하므로 `docker build .` 은 frontend/Dockerfile 을 읽지도 않습니다.
    assert required_capabilities(["frontend/Dockerfile"]) == {"docker_build:frontend"}
    assert required_capabilities(["frontend/.dockerignore"]) == {"docker_build:frontend"}
    assert required_capabilities(["frontend/Dockerfile"]) == {"docker_build:frontend"}
    assert required_capabilities(["docker-compose.yml"]) == {"compose_config"}
    assert required_capabilities(["docker-compose.restore.yml"]) == {"compose_config"}

    # 워크플로우는 pytest 가 검증하지 않습니다. actionlint 가 덮습니다.
    assert required_capabilities([".github/workflows/ci.yml"]) == {"workflow_lint"}
    assert required_capabilities([".github/workflows/x.yaml"]) == {"workflow_lint"}
    # .github 아래라도 워크플로우가 아니면 해당 없음입니다.
    assert required_capabilities([".github/dependabot.yml"]) == {"backend_pytest"}

    assert required_capabilities(["src/a.py", "frontend/src/App.tsx"]) == {
        "backend_pytest",
        "backend_mypy",
        "frontend_test",
        "frontend_build",
    }


def test_template_and_tailwind_css_require_build_and_diff_capabilities():
    """화면 템플릿만 바꾸고 CSS 재빌드를 빠뜨린 CI 실패를 게이트가 잡아야 합니다.

    재빌드(css_build)와 커밋본 대조(css_diff)를 한 능력으로 묶으면 둘 중 하나만
    붙은 Capsule 도 덮인 것으로 보입니다.
    """
    css_caps = {"backend_pytest", "css_build", "css_diff"}
    assert required_capabilities(["src/app/templates/bids/detail.html"]) == css_caps
    assert required_capabilities(["src/app/templates/base.html"]) == css_caps
    assert required_capabilities(["src/app/static/css/tailwind.css"]) == css_caps

    # 컴파일 대상이 아닌 정적 파일과 문서는 종전 판정을 유지합니다.
    assert required_capabilities(["src/app/static/css/other.css"]) == {"backend_pytest"}
    assert required_capabilities(["src/app/static/js/app.js"]) == {"backend_pytest"}
    assert required_capabilities(["docs/note.md"]) == set()


def test_parse_verification_command_allows_css_build_and_diff():
    """CSS 검증 두 명령이 허용 목록에 있어야 게이트 3 이 Capsule 을 거부하지 않습니다."""
    build = parse_verification_command("npm run build:css")
    assert build.argv == ["npm", "run", "build:css"]
    assert build.cwd is None
    assert build.provides == frozenset({"css_build"})

    diff = parse_verification_command("git diff --exit-code -- src/app/static/css/tailwind.css")
    assert diff.kind == "raw"
    assert diff.provides == frozenset({"css_diff"})

    # CSS 검증으로 위장할 수 있는 다른 git 명령과 경로는 거부합니다.
    for rejected in (
        "git status",
        "git diff --stat",
        "git diff --exit-code src/app/static/css/tailwind.css",
        "git diff --exit-code --",
        "git diff --exit-code -- ../outside.css",
        "git diff --exit-code -- /abs/tailwind.css",
        "git diff --exit-code -- src/app/static/css/tailwind.css src/app/other.css",
        "git checkout -- src/app/static/css/tailwind.css",
    ):
        with pytest.raises(ValueError):
            parse_verification_command(rejected)


def test_parse_verification_command_allows_only_known_runners():
    """Capsule 문자열을 셸에 넘기면 임의 명령 실행 통로가 됩니다."""
    pytest_cmd = parse_verification_command("uv run pytest tests/test_x.py -q")
    assert pytest_cmd.argv == ["uv", "run", "pytest", "tests/test_x.py", "-q"]
    assert pytest_cmd.provides == frozenset({"backend_pytest"})

    mypy_cmd = parse_verification_command("uv run mypy src")
    assert mypy_cmd.argv == ["uv", "run", "mypy", "src"]
    assert mypy_cmd.provides == frozenset({"backend_mypy"})

    npm_cmd = parse_verification_command("npm --prefix frontend run build")
    assert npm_cmd.argv == ["npm", "run", "build"]
    assert npm_cmd.cwd == "frontend"
    assert npm_cmd.provides == frozenset({"frontend_build"})

    assert parse_verification_command("uv run actionlint").provides == frozenset({"workflow_lint"})

    docker_cmd = parse_verification_command("docker build -t x .")
    assert docker_cmd.provides == frozenset({"docker_build:."})
    assert parse_verification_command("docker build -t y ./frontend").provides == frozenset(
        {"docker_build:frontend"}
    )
    # 마지막 토큰을 그냥 쓰면 태그를 컨텍스트로 읽습니다.
    assert parse_verification_command(
        "docker build --build-arg A=1 -t y ./frontend"
    ).provides == frozenset({"docker_build:frontend"})
    assert parse_verification_command("docker compose config -q").provides == frozenset(
        {"compose_config"}
    )

    # 게이트 4 가 이미 수행하므로 실행하지 않고 인식만 합니다.
    assert parse_verification_command("python3 scripts/validate_agent_rules.py --quiet").argv == []

    for rejected in (
        "rm -rf /",
        "bash -c 'curl example.com'",
        "npm run build && rm -rf .",
        "npm install",
        "npm --prefix ../../etc run build",
        "docker run --rm alpine sh",
        "docker compose up -d",
        "docker build -t x",
        "docker build -t x . extra",
        "docker build -t x ../outside",
    ):
        with pytest.raises(ValueError):
            parse_verification_command(rejected)


def test_gate3_blocks_frontend_change_verified_only_by_backend_pytest(tmp_path: Path):
    """무관한 backend pytest 통과로 frontend 변경이 게이트를 넘으면 안 됩니다."""
    with patch("scripts.orca_level1_gate.run_command_safe") as mock_cmd:
        mock_cmd.return_value = (0, "3 passed in 0.10s", "", False)
        g = run_gate3_tests(
            [],
            tmp_path,
            commands=["uv run pytest tests/ -q"],
            capabilities={"backend_pytest", "frontend_test"},
        )

    assert g.status == "skipped"
    assert g.required is True
    assert g.raw_data["uncovered_capabilities"] == ["frontend_test"]


def test_gate3_passes_when_every_required_domain_is_covered(tmp_path: Path):
    (tmp_path / "frontend").mkdir()
    with patch("scripts.orca_level1_gate.run_command_safe") as mock_cmd:
        mock_cmd.return_value = (0, "ok", "", False)
        g = run_gate3_tests(
            [],
            tmp_path,
            commands=["uv run pytest tests/ -q", "npm --prefix frontend run test"],
            capabilities={"backend_pytest", "frontend_test"},
        )

    assert g.status == "pass"
    assert g.raw_data["uncovered_capabilities"] == []
    assert len(g.raw_data["results"]) == 2


def test_gate3_rejects_unknown_verification_command(tmp_path: Path):
    """인식하지 못한 명령을 조용히 버리면 검증한 적 없는 Task 가 통과합니다."""
    g = run_gate3_tests([], tmp_path, commands=["make lint"], capabilities={"backend_pytest"})
    assert g.status == "fail"
    assert g.raw_data["invalid_commands"]


def test_frontend_lint_alone_does_not_cover_test_and_build(tmp_path: Path):
    """영역이 아니라 능력으로 봐야 lint 하나가 test 와 build 를 대신하지 못합니다."""
    (tmp_path / "frontend").mkdir()
    assert parse_verification_command("npm --prefix frontend run lint").provides == frozenset()

    with patch("scripts.orca_level1_gate.run_command_safe") as mock_cmd:
        mock_cmd.return_value = (0, "lint ok", "", False)
        g = run_gate3_tests(
            [],
            tmp_path,
            commands=["npm --prefix frontend run lint"],
            capabilities={"frontend_test", "frontend_build"},
        )

    assert g.status == "skipped"
    assert g.required is True
    assert g.raw_data["uncovered_capabilities"] == ["frontend_build", "frontend_test"]


def test_dockerfile_change_is_not_covered_by_backend_pytest(tmp_path: Path):
    """infra 변경을 무관한 backend pytest 통과로 넘기면 안 됩니다."""
    with patch("scripts.orca_level1_gate.run_command_safe") as mock_cmd:
        mock_cmd.return_value = (0, "5 passed in 1s", "", False)
        g = run_gate3_tests(
            [],
            tmp_path,
            commands=["uv run pytest tests/ -q"],
            capabilities=required_capabilities(["Dockerfile"]),
        )

    assert g.status == "skipped"
    assert g.raw_data["uncovered_capabilities"] == ["docker_build:."]


def test_workflow_change_is_not_covered_by_backend_pytest(tmp_path: Path):
    """워크플로우 변경을 pytest 통과로 넘기면 안 됩니다."""
    with patch("scripts.orca_level1_gate.run_command_safe") as mock_cmd:
        mock_cmd.return_value = (0, "5 passed in 1s", "", False)
        g = run_gate3_tests(
            [],
            tmp_path,
            commands=["uv run pytest tests/ -q"],
            capabilities=required_capabilities([".github/workflows/ci.yml"]),
        )

    assert g.status == "skipped"
    assert g.raw_data["uncovered_capabilities"] == ["workflow_lint"]


def test_root_docker_build_does_not_cover_frontend_dockerfile(tmp_path: Path):
    """루트 .dockerignore 가 frontend/ 를 제외하므로 루트 빌드는 그 파일을 읽지 않습니다."""
    with patch("scripts.orca_level1_gate.run_command_safe") as mock_cmd:
        mock_cmd.return_value = (0, "Successfully built", "", False)
        g = run_gate3_tests(
            [],
            tmp_path,
            commands=["docker build -t refac-bid-box-root:orca-gate ."],
            capabilities=required_capabilities(["frontend/Dockerfile"]),
        )

    assert g.status == "skipped"
    assert g.raw_data["uncovered_capabilities"] == ["docker_build:frontend"]

    with patch("scripts.orca_level1_gate.run_command_safe") as mock_cmd:
        mock_cmd.return_value = (0, "Successfully built", "", False)
        g_ok = run_gate3_tests(
            [],
            tmp_path,
            commands=["docker build -t refac-bid-box-frontend:orca-gate frontend"],
            capabilities=required_capabilities(["frontend/Dockerfile"]),
        )

    assert g_ok.status == "pass"


def test_gate3_blocks_template_change_without_css_commands(tmp_path: Path):
    """템플릿 변경을 pytest 만으로 덮으면 안 됩니다. CSS 재빌드와 diff 확인이 필요합니다."""
    required = required_capabilities(["src/app/templates/bids/detail.html"])
    with patch("scripts.orca_level1_gate.run_command_safe") as mock_cmd:
        mock_cmd.return_value = (0, "5 passed in 1s", "", False)
        g = run_gate3_tests(
            [],
            tmp_path,
            commands=["uv run pytest tests/ -q"],
            capabilities=required,
        )

    assert g.status == "skipped"
    assert g.required is True
    assert set(g.raw_data["uncovered_capabilities"]) == {"css_build", "css_diff"}


def test_gate3_passes_when_css_build_and_diff_cover_css_capabilities(tmp_path: Path):
    """재빌드와 diff 확인이 함께 있으면 두 CSS 능력이 모두 덮입니다."""
    (tmp_path / "src" / "app" / "static" / "css").mkdir(parents=True)
    with patch("scripts.orca_level1_gate.run_command_safe") as mock_cmd:
        mock_cmd.return_value = (0, "ok", "", False)
        g = run_gate3_tests(
            [],
            tmp_path,
            commands=[
                "npm run build:css",
                "git diff --exit-code -- src/app/static/css/tailwind.css",
            ],
            capabilities={"css_build", "css_diff"},
        )

    assert g.status == "pass"
    assert g.raw_data["uncovered_capabilities"] == []
    assert [r["target"] for r in g.raw_data["results"]] == [
        "npm run build:css",
        "git diff --exit-code -- src/app/static/css/tailwind.css",
    ]


def test_gate3_build_css_alone_is_not_enough(tmp_path: Path):
    """재빌드만 있고 커밋본 대조가 없으면 css_diff 가 미검증으로 남습니다."""
    with patch("scripts.orca_level1_gate.run_command_safe") as mock_cmd:
        mock_cmd.return_value = (0, "ok", "", False)
        g = run_gate3_tests(
            [],
            tmp_path,
            commands=["npm run build:css"],
            capabilities={"css_build", "css_diff"},
        )

    assert g.status == "skipped"
    assert g.raw_data["uncovered_capabilities"] == ["css_diff"]


# ---------------------------------------------------------------------------
# 건수 불일치 게이트 실패 전파 회귀 테스트
# ---------------------------------------------------------------------------


def test_count_mismatch_propagates_to_gate6_failure(tmp_path: Path):
    """건수 불일치가 gate6 (worker_done 보고) 실패로 전파됩니다.

    verify_verification_truth 가 건수 불일치를 violations 로 반환하면
    summarize_worker_report 가 이를 violations 에 포함시키고
    gate6 가 fail 로 판정합니다. 이 경로의 회귀를 고정합니다.
    """
    # 실제 43 passed 인데 보고서가 500 passed 라고 기재한 경우
    actual_output = "43 passed in 1.0s"
    verification = [
        {
            "command": "uv run pytest tests/ -q",
            "result": "500 passed in 9.9s",
        }
    ]

    with patch("scripts.orca_contract.run_process_tree") as mock_run:

        class _Proc:
            returncode = 0
            stdout = actual_output
            stderr = ""
            timed_out = False

        mock_run.return_value = _Proc()
        ok, violations, details = verify_verification_truth(str(tmp_path), verification)

    # Level 1 게이트 기준: violations 가 있으면 fail
    assert not ok, "건수 불일치가 있으면 verify_verification_truth 는 False 여야 합니다"
    assert len(violations) >= 1
    assert any("건수 불일치" in v or "passed" in v.lower() for v in violations)
    assert details[0]["status"] == "fail"
    assert details[0]["count_match"] is False


def _make_clean_feature_repo(tmp_path: Path) -> tuple[Path, str, str]:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run([GIT_BIN, "init", "-b", "main"], cwd=str(repo), check=True, capture_output=True)  # noqa: S603
    scripts_dir = repo / "scripts"
    scripts_dir.mkdir()
    (scripts_dir / "validate_agent_rules.py").write_text(
        "print('검증 통과: 12/12 건.')\n", encoding="utf-8"
    )
    (repo / "base.txt").write_text("base\n", encoding="utf-8")
    subprocess.run([GIT_BIN, "add", "."], cwd=str(repo), check=True, capture_output=True)  # noqa: S603
    subprocess.run(  # noqa: S603
        [GIT_BIN, "-c", "user.email=t@e.com", "-c", "user.name=T", "commit", "-m", "chore: base"],
        cwd=str(repo),
        check=True,
        capture_output=True,
    )
    subprocess.run(  # noqa: S603
        [GIT_BIN, "checkout", "-b", "feature"], cwd=str(repo), check=True, capture_output=True
    )
    return repo, "main", "feature"


def test_src_change_without_mypy_fails_strict(tmp_path: Path):
    """src/ 파이썬 변경 시 mypy 검증 명령이 없으면 Gate 3 skipped 및 strict=True 시 전체 실패."""
    repo, base, branch = _make_clean_feature_repo(tmp_path)
    (repo / "src").mkdir()
    (repo / "src" / "worker.py").write_text("def run(): pass\n", encoding="utf-8")
    subprocess.run(  # noqa: S603
        [GIT_BIN, "add", "src/worker.py"], cwd=str(repo), check=True, capture_output=True
    )
    subprocess.run(  # noqa: S603
        [GIT_BIN, "-c", "user.email=t@e.com", "-c", "user.name=T", "commit", "-m", "add worker"],
        cwd=str(repo),
        check=True,
        capture_output=True,
    )

    # pytest만 제공하는 명령 전달
    g3 = run_gate3_tests(
        ["src/worker.py"],
        repo,
        commands=["uv run pytest tests/ -q"],
        capabilities=required_capabilities(["src/worker.py"]),
    )
    assert g3.status == "skipped"
    assert "backend_mypy" in g3.raw_data["uncovered_capabilities"]

    # strict 모드 실행 시 Gate 3 skipped 때문에 전체 결과 실패 (exit_code == 1)
    capsule = repo / "capsule.yaml"
    capsule.write_text(
        "allowed_write_files:\n  - src/worker.py\nverification_commands:\n  - uv run pytest tests/ -q\n",
        encoding="utf-8",
    )
    exit_code, output = run_level1_gate(
        repo=repo,
        base=base,
        branch=branch,
        capsule=capsule,
        strict=True,
        allow_missing_report=True,
    )
    assert exit_code == 1
    assert "backend_mypy" in output


def test_scripts_python_change_requires_mypy():
    """scripts/ 파이썬 변경도 mypy 능력을 요구해야 합니다.

    CI 의 `uv run mypy src/` 는 src 가 import 하는 scripts 모듈까지 따라가
    검사하므로, scripts/ 파이썬만 고친 Task 도 mypy 를 돌려야 합니다.
    """
    assert required_capabilities(["scripts/backup_recovery_core.py"]) == {
        "backend_pytest",
        "backend_mypy",
    }
    assert required_capabilities(["scripts/nested/orca_helper.py"]) == {
        "backend_pytest",
        "backend_mypy",
    }


def test_non_python_scripts_and_tests_do_not_require_mypy():
    """scripts/ 의 비파이썬 파일과 tests/ 파일의 판정은 그대로입니다."""
    assert required_capabilities(["scripts/run.sh"]) == {"backend_pytest"}
    assert required_capabilities(["scripts/config.yaml"]) == {"backend_pytest"}
    assert required_capabilities(["tests/test_x.py"]) == {"backend_pytest"}


def test_scripts_python_change_without_mypy_fails_strict(tmp_path: Path):
    """scripts/ 파이썬 변경 시 mypy 검증 명령이 없으면 Gate 3 skipped 및 strict=True 시 전체 실패."""
    repo, base, branch = _make_clean_feature_repo(tmp_path)
    (repo / "scripts" / "backup_recovery_core.py").write_text("def run(): pass\n", encoding="utf-8")
    subprocess.run(  # noqa: S603
        [GIT_BIN, "add", "scripts/backup_recovery_core.py"],
        cwd=str(repo),
        check=True,
        capture_output=True,
    )
    subprocess.run(  # noqa: S603
        [GIT_BIN, "-c", "user.email=t@e.com", "-c", "user.name=T", "commit", "-m", "add script"],
        cwd=str(repo),
        check=True,
        capture_output=True,
    )

    # pytest만 제공하는 명령 전달
    g3 = run_gate3_tests(
        ["scripts/backup_recovery_core.py"],
        repo,
        commands=["uv run pytest tests/ -q"],
        capabilities=required_capabilities(["scripts/backup_recovery_core.py"]),
    )
    assert g3.status == "skipped"
    assert "backend_mypy" in g3.raw_data["uncovered_capabilities"]

    # strict 모드 실행 시 Gate 3 skipped 때문에 전체 결과 실패 (exit_code == 1)
    capsule = repo / "capsule.yaml"
    capsule.write_text(
        "allowed_write_files:\n  - scripts/backup_recovery_core.py\n"
        "verification_commands:\n  - uv run pytest tests/ -q\n",
        encoding="utf-8",
    )
    exit_code, output = run_level1_gate(
        repo=repo,
        base=base,
        branch=branch,
        capsule=capsule,
        strict=True,
        allow_missing_report=True,
    )
    assert exit_code == 1
    assert "backend_mypy" in output


def test_gate6_multi_report_union_diff_success_and_failure(tmp_path: Path):
    """다중 worker_done 보고서의 changed_files 합집합이 git diff와 일치하면 통과, 누락 시 실패합니다."""
    repo, base, branch = _make_clean_feature_repo(tmp_path)
    src_dir = repo / "src"
    src_dir.mkdir(exist_ok=True)
    (src_dir / "mod_a.py").write_text("A = 1\n", encoding="utf-8")
    (src_dir / "mod_b.py").write_text("B = 2\n", encoding="utf-8")
    subprocess.run([GIT_BIN, "add", "src/"], cwd=str(repo), check=True, capture_output=True)  # noqa: S603
    subprocess.run(  # noqa: S603
        [
            GIT_BIN,
            "-c",
            "user.email=t@e.com",
            "-c",
            "user.name=T",
            "commit",
            "-m",
            "add mod_a and mod_b",
        ],
        cwd=str(repo),
        check=True,
        capture_output=True,
    )

    commit_sha = subprocess.run(  # noqa: S603
        [GIT_BIN, "rev-parse", "HEAD"],
        cwd=str(repo),
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()

    report_a = tmp_path / "report_a.json"
    report_a.write_text(
        json.dumps(
            {
                "schema": "ORCA_WORKER_DONE_V2",
                "version": "2.1.0",
                "task_id": "task_a",
                "dispatch_id": "ctx_a",
                "status": "succeeded",
                "branch": branch,
                "commit": commit_sha,
                "commit_count": 1,
                "changed_files": ["src/mod_a.py"],
                "read_files": ["src/mod_a.py"],
                "verification": [
                    {
                        "command": "uv run pytest tests/test_a.py -q",
                        "result": "1 passed in 0.01s",
                    }
                ],
                "verdict": "pass",
                "blocking_issues": [],
            }
        ),
        encoding="utf-8",
    )

    report_b = tmp_path / "report_b.json"
    report_b.write_text(
        json.dumps(
            {
                "schema": "ORCA_WORKER_DONE_V2",
                "version": "2.1.0",
                "task_id": "task_b",
                "dispatch_id": "ctx_b",
                "status": "succeeded",
                "branch": branch,
                "commit": commit_sha,
                "commit_count": 1,
                "changed_files": ["src/mod_b.py"],
                "read_files": ["src/mod_b.py"],
                "verification": [
                    {
                        "command": "uv run pytest tests/test_b.py -q",
                        "result": "1 passed in 0.01s",
                    }
                ],
                "verdict": "pass",
                "blocking_issues": [],
            }
        ),
        encoding="utf-8",
    )

    class _Proc:
        returncode = 0
        stdout = "1 passed in 0.01s"
        stderr = ""
        timed_out = False

    orig_run = subprocess.run

    def mock_run(cmd, *args, **kwargs):
        cmd_list = [str(c) for c in (cmd if isinstance(cmd, list) else [cmd])]
        if cmd_list and "git" in Path(cmd_list[0]).name:
            return orig_run(cmd, *args, **kwargs)
        return _Proc()

    with patch("scripts.orca_contract.run_process_tree", side_effect=mock_run):
        # 1. 두 보고서를 모두 전달 -> 합집합(mod_a.py, mod_b.py)이 diff와 일치하여 PASS
        g6_multi = run_gate6_worker_done(
            repo_path=repo,
            base=base,
            branch=branch,
            reports=[report_a, report_b],
        )
        assert g6_multi.status == "pass"
        assert len(g6_multi.raw_data["reports"]) == 2
        assert set(g6_multi.raw_data["union_changed_files"]) == {"src/mod_a.py", "src/mod_b.py"}

        # 2. 하나의 보고서만 전달 -> mod_b.py가 누락되어 diff 불일치로 FAIL
        g6_single = run_gate6_worker_done(
            repo_path=repo,
            base=base,
            branch=branch,
            report_path=report_a,
        )
        assert g6_single.status == "fail"
        assert any("changed_files 불일치" in d for d in g6_single.details)


# ---------------------------------------------------------------------------
# 게이트 7 gitignore 검증 (2026-09-06)
# ---------------------------------------------------------------------------


def _make_gitignore_repo(tmp_path: Path) -> tuple[Path, str, str]:
    """gitignore 규칙과 강제 커밋을 재현하는 임시 저장소를 만듭니다."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    (repo / "scripts").mkdir()
    (repo / "scripts" / "validate_agent_rules.py").write_text(
        "print('검증 통과: 12/12 건.')\n", encoding="utf-8"
    )
    (repo / ".gitignore").write_text("ignored_dir/\n*.ignored\n", encoding="utf-8")
    (repo / "base.txt").write_text("base\n", encoding="utf-8")
    _git(repo, "add", ".gitignore", "base.txt")
    _git(
        repo,
        "-c",
        "user.email=t@e.com",
        "-c",
        "user.name=T",
        "commit",
        "-m",
        "chore: base with gitignore",
    )
    _git(repo, "checkout", "-b", "feature")
    return repo, "main", "feature"


def _commit(repo: Path, message: str) -> None:
    _git(
        repo,
        "-c",
        "user.email=t@e.com",
        "-c",
        "user.name=T",
        "commit",
        "-m",
        message,
    )


def test_gate7_fails_on_committed_gitignored_file(tmp_path: Path):
    """위반 있음: 강제 add 로 커밋된 gitignore 대상을 fail 로 잡고 전부 나열합니다."""
    repo, base, branch = _make_gitignore_repo(tmp_path)
    (repo / "ignored_dir").mkdir()
    (repo / "ignored_dir" / "note.txt").write_text("forced\n", encoding="utf-8")
    (repo / "extra.ignored").write_text("forced\n", encoding="utf-8")
    (repo / "ok.txt").write_text("clean\n", encoding="utf-8")
    _git(repo, "add", "-f", "ignored_dir/note.txt", "extra.ignored", "ok.txt")
    _commit(repo, "feat: forced ignored files")

    changed, _unique, _renames = get_git_changed_files(repo, base, branch)
    assert "ignored_dir/note.txt" in changed
    assert "extra.ignored" in changed

    violated = get_gitignored_committed_files(repo, changed)
    assert sorted(violated) == ["extra.ignored", "ignored_dir/note.txt"]

    g7 = run_gate7_gitignored(repo, changed)
    assert g7.status == "fail"
    assert g7.raw_data["violated_files"] == ["extra.ignored", "ignored_dir/note.txt"]
    assert "ok.txt" not in g7.raw_data["violated_files"]

    code, output = run_level1_gate(base=base, branch=branch, repo=repo, as_json=True)
    data = json.loads(output)
    assert code == 1
    assert data["verdict"] == "fail"
    assert data["gates"]["gate7_gitignored"]["status"] == "fail"


def test_gate7_passes_when_nothing_ignored(tmp_path: Path):
    """위반 없음: 무시 대상이 없으면 check-ignore 종료 코드 1 을 정상으로 봅니다."""
    repo, base, branch = _make_gitignore_repo(tmp_path)
    (repo / "ok.txt").write_text("clean\n", encoding="utf-8")
    _git(repo, "add", "ok.txt")
    _commit(repo, "feat: clean file")

    changed, _unique, _renames = get_git_changed_files(repo, base, branch)
    assert changed == ["ok.txt"]
    assert get_gitignored_committed_files(repo, changed) == []

    g7 = run_gate7_gitignored(repo, changed)
    assert g7.status == "pass"
    assert g7.raw_data["violated_files"] == []

    assert run_gate7_gitignored(repo, []).status == "pass"


def test_gate7_ignores_untracked_files(tmp_path: Path):
    """미추적 파일 무시: 커밋되지 않은 무시 대상이 작업 트리에 있어도 통과합니다."""
    repo, base, branch = _make_gitignore_repo(tmp_path)
    (repo / "ok.txt").write_text("clean\n", encoding="utf-8")
    _git(repo, "add", "ok.txt")
    _commit(repo, "feat: clean file")

    # 커밋 후 작업 트리에만 두는 미추적 무시 대상 파일
    (repo / "stray.ignored").write_text("untracked\n", encoding="utf-8")
    assert (repo / "stray.ignored").exists()

    changed, _unique, _renames = get_git_changed_files(repo, base, branch)
    assert "stray.ignored" not in changed

    g7 = run_gate7_gitignored(repo, changed)
    assert g7.status == "pass"
    assert g7.raw_data["violated_files"] == []


# ---------------------------------------------------------------------------
# docker compose -f/--file 허용 (2026-09-06)
# ---------------------------------------------------------------------------


def test_compose_file_option_is_allowed():
    """-f 와 --file 로 compose 파일을 지정한 config 형태가 허용됩니다."""
    short = parse_verification_command("docker compose -f docker-compose.prod.yml config -q")
    assert short.provides == frozenset({"compose_config"})

    long = parse_verification_command("docker compose --file docker-compose.prod.yml config")
    assert long.provides == frozenset({"compose_config"})

    equals = parse_verification_command("docker compose --file=docker-compose.prod.yml config")
    assert equals.provides == frozenset({"compose_config"})

    multi = parse_verification_command(
        "docker compose -f docker-compose.yml -f docker-compose.prod.yml config"
    )
    assert multi.provides == frozenset({"compose_config"})

    plain = parse_verification_command("docker compose config -q")
    assert plain.provides == frozenset({"compose_config"})


def test_compose_file_option_rejects_absolute_and_escape():
    """절대 경로와 상위 디렉터리 탈출은 거부됩니다."""
    for rejected in (
        "docker compose -f /abs/docker-compose.yml config",
        "docker compose --file /abs/docker-compose.yml config",
        "docker compose --file=/abs/docker-compose.yml config",
        "docker compose -f ../outside.yml config",
        "docker compose --file ../outside.yml config",
        "docker compose -f sub/../../outside.yml config",
        "docker compose -f docker-compose.yml config",
    ):
        if rejected == "docker compose -f docker-compose.yml config":
            assert parse_verification_command(rejected).provides == frozenset({"compose_config"})
            continue
        with pytest.raises(ValueError):
            parse_verification_command(rejected)


def test_compose_file_option_same_capability_regardless_of_flag(tmp_path: Path):
    """-f 유무와 무관하게 같은 compose_config 능력을 덮습니다."""
    plain = parse_verification_command("docker compose config")
    flagged = parse_verification_command("docker compose -f docker-compose.prod.yml config")
    assert plain.provides == flagged.provides == frozenset({"compose_config"})

    with patch("scripts.orca_level1_gate.run_command_safe") as mock_cmd:
        mock_cmd.return_value = (0, "ok", "", False)
        g = run_gate3_tests(
            [],
            tmp_path,
            commands=["docker compose -f docker-compose.prod.yml config -q"],
            capabilities=required_capabilities(["docker-compose.prod.yml"]),
        )
    assert g.status == "pass"
    assert g.raw_data["uncovered_capabilities"] == []


def test_compose_rejects_options_outside_allowlist():
    """허용 목록 밖 옵션은 여전히 거부됩니다."""
    for rejected in (
        "docker compose --profile foo config",
        "docker compose -p myproject config",
        "docker compose --project-name foo config",
        "docker compose -f",
        "docker compose --file= config",
        "docker compose -f docker-compose.yml up -d",
        "docker compose up -d",
    ):
        with pytest.raises(ValueError):
            parse_verification_command(rejected)


# ---------------------------------------------------------------------------
# 게이트 3 pytest 실패 노드 단독 재시도 (2026-09-06)
# ---------------------------------------------------------------------------


def test_gate3_retries_failed_nodes_once_and_passes_on_flake(tmp_path: Path):
    """첫 실패 후 실패 노드만 한 번 재실행해 통과하면 게이트는 통과한다."""
    from scripts.orca_level1_gate import build_pytest_retry_argv

    assert build_pytest_retry_argv(["tests/test_a.py::test_bad"]) == [
        "uv",
        "run",
        "pytest",
        "tests/test_a.py::test_bad",
        "-q",
    ]

    with patch("scripts.orca_level1_gate.run_command_safe") as mock_cmd:
        mock_cmd.side_effect = [
            (1, "FAILED tests/test_a.py::test_bad\n1 failed in 0.01s", "", False),
            (0, "1 passed in 0.01s", "", False),
        ]
        g = run_gate3_tests(["tests/test_a.py"], tmp_path)

    assert g.status == "pass"
    assert "오탐" in g.summary
    assert mock_cmd.call_count == 2
    retry_argv = mock_cmd.call_args_list[1].args[0]
    assert retry_argv == ["uv", "run", "pytest", "tests/test_a.py::test_bad", "-q"]
    entry = g.raw_data["results"][0]
    assert entry["retried"] is True
    assert entry["retry_passed"] is True
    assert entry["exit_code"] == 0
    assert entry["first_run"]["exit_code"] == 1
    assert entry["first_run"]["failed_nodes"] == ["tests/test_a.py::test_bad"]
    assert entry["retry"]["exit_code"] == 0
    assert any("재시도 통과" in line for line in g.details)


def test_gate3_retry_failure_keeps_fail(tmp_path: Path):
    """단독 재실행도 실패하면 게이트는 실패를 유지한다."""
    with patch("scripts.orca_level1_gate.run_command_safe") as mock_cmd:
        mock_cmd.side_effect = [
            (1, "FAILED tests/test_a.py::test_bad\n1 failed in 0.01s", "", False),
            (1, "FAILED tests/test_a.py::test_bad\n1 failed in 0.01s", "", False),
        ]
        g = run_gate3_tests(["tests/test_a.py"], tmp_path)

    assert g.status == "fail"
    assert mock_cmd.call_count == 2
    entry = g.raw_data["results"][0]
    assert entry["retried"] is True
    assert entry["retry_passed"] is False
    assert entry["first_run"]["exit_code"] == 1
    assert entry["retry"]["exit_code"] == 1
    assert any("재시도 실패" in line for line in g.details)


def test_gate3_no_retry_without_failed_nodes(tmp_path: Path):
    """실패 노드를 못 구하면 원 명령을 다시 돌리지 않고 실패로 남긴다."""
    with patch("scripts.orca_level1_gate.run_command_safe") as mock_cmd:
        mock_cmd.return_value = (1, "1 failed in 0.01s", "", False)
        g = run_gate3_tests(["tests/test_a.py"], tmp_path)

    assert g.status == "fail"
    assert mock_cmd.call_count == 1
    assert g.raw_data["results"][0].get("retried") is not True


def test_gate3_non_pytest_command_is_not_retried(tmp_path: Path):
    """pytest 가 아닌 검증 명령은 실패해도 재시도하지 않는다."""
    with patch("scripts.orca_level1_gate.run_command_safe") as mock_cmd:
        mock_cmd.return_value = (1, "mypy error", "", False)
        g = run_gate3_tests(
            [],
            tmp_path,
            commands=["uv run mypy src"],
            capabilities={"backend_mypy"},
        )

    assert g.status == "fail"
    assert mock_cmd.call_count == 1
    assert g.raw_data["results"][0].get("retried") is not True


# ---------------------------------------------------------------------------
# 게이트 8: 커밋 메시지 제목 한국어 규약 검증 테스트
# ---------------------------------------------------------------------------


def test_gate8_pass_with_korean_commit_message(tmp_path: Path):
    """게이트 8: 한국어 제목 커밋이 있으면 pass 로 판정합니다."""
    repo, base, branch = _init_git_repo(tmp_path)
    capsule = _write_capsule(tmp_path, ["common.txt", "unique_new.txt"])

    g = run_gate8_commit_message(repo, base, branch, capsule_path=capsule)
    assert g.status == "pass"
    assert g.name == "게이트 8 커밋 메시지"
    assert g.required is True
    assert g.raw_data["total_commits"] == 1
    assert g.raw_data["violated_commits"] == []
    assert "통과" in g.summary


def test_gate8_fail_with_english_commit_message(tmp_path: Path):
    """게이트 8: 영어 제목 커밋이 포함되어 있으면 fail 로 판정하고 위반 상세를 기록합니다."""
    repo, base, branch = _init_git_repo(tmp_path)
    capsule = _write_capsule(tmp_path, ["common.txt", "unique_new.txt", "extra.txt"])
    subprocess.run([GIT_BIN, "checkout", branch], cwd=str(repo), check=True, capture_output=True)  # noqa: S603
    (repo / "extra.txt").write_text("extra\n", encoding="utf-8")
    subprocess.run([GIT_BIN, "add", "."], cwd=str(repo), check=True, capture_output=True)  # noqa: S603
    subprocess.run(  # noqa: S603
        [
            GIT_BIN,
            "-c",
            "user.email=t@e.com",
            "-c",
            "user.name=T",
            "commit",
            "-m",
            "fix: verify block signals from rendered screen",
        ],
        cwd=str(repo),
        check=True,
        capture_output=True,
    )

    g = run_gate8_commit_message(repo, base, branch, capsule_path=capsule)
    assert g.status == "fail"
    assert g.name == "게이트 8 커밋 메시지"
    assert g.required is True
    assert g.raw_data["total_commits"] == 2
    assert len(g.raw_data["violated_commits"]) == 1
    violation = g.raw_data["violated_commits"][0]
    assert violation["subject"] == "fix: verify block signals from rendered screen"
    assert "한국어" in violation["reason"]
    assert any("fix: verify block signals" in d for d in g.details)


def test_gate8_not_applicable_when_capsule_is_none_or_missing(tmp_path: Path):
    """게이트 8: Capsule 이 지정되지 않거나 없으면 N/A(skipped, required=False)로 처리합니다."""
    repo, base, branch = _init_git_repo(tmp_path)

    g_none = run_gate8_commit_message(repo, base, branch, capsule_path=None)
    assert g_none.status == "skipped"
    assert g_none.required is False
    assert "적용 대상이 아님" in g_none.summary

    missing_capsule = tmp_path / "non_existent_capsule.yaml"
    g_missing = run_gate8_commit_message(repo, base, branch, capsule_path=missing_capsule)
    assert g_missing.status == "skipped"
    assert g_missing.required is False
    assert "적용 대상이 아님" in g_missing.summary


def test_gate8_not_applicable_when_base_equals_branch(tmp_path: Path):
    """게이트 8: base 와 branch 가 같으면 N/A(skipped, required=False)로 처리합니다."""
    repo, base, _branch = _init_git_repo(tmp_path)
    capsule = _write_capsule(tmp_path, ["common.txt"])

    g = run_gate8_commit_message(repo, base, base, capsule_path=capsule)
    assert g.status == "skipped"
    assert g.required is False
    assert "적용 대상이 아님" in g.summary


def test_gate8_in_run_level1_gate_outputs(tmp_path: Path):
    """Level 1 게이트 전체 실행 시 Gate 8 이 JSON 및 사람 출력 양쪽에 정상 반영되는지 확인합니다."""
    repo, base, branch = _init_git_repo(tmp_path)
    capsule = _write_capsule(tmp_path, ["docs/note.md", "common.txt", "unique_new.txt"])
    _write_passing_test(repo)

    # 1. 정상 통과 케이스
    code, json_out = run_level1_gate(
        base=base,
        branch=branch,
        repo=repo,
        capsule=capsule,
        tests=["tests/test_ok.py -q"],
        as_json=True,
    )
    assert code == 0
    data = json.loads(json_out)
    assert "gate8_commit_message" in data["gates"]
    assert data["gates"]["gate8_commit_message"]["status"] == "pass"

    _code_h, human_out = run_level1_gate(
        base=base,
        branch=branch,
        repo=repo,
        capsule=capsule,
        tests=["tests/test_ok.py -q"],
        as_json=False,
    )
    assert "게이트 8 커밋 메시지" in human_out
    assert "[PASS]     게이트 8 커밋 메시지" in human_out

    # 2. 커밋 메시지 위반 추가 시 게이트 실패 확인
    subprocess.run([GIT_BIN, "checkout", branch], cwd=str(repo), check=True, capture_output=True)  # noqa: S603
    (repo / "bad.txt").write_text("bad\n", encoding="utf-8")
    subprocess.run([GIT_BIN, "add", "."], cwd=str(repo), check=True, capture_output=True)  # noqa: S603
    subprocess.run(  # noqa: S603
        [
            GIT_BIN,
            "-c",
            "user.email=t@e.com",
            "-c",
            "user.name=T",
            "commit",
            "-m",
            "feat: english only title without korean",
        ],
        cwd=str(repo),
        check=True,
        capture_output=True,
    )

    code_fail, json_fail_out = run_level1_gate(
        base=base,
        branch=branch,
        repo=repo,
        capsule=capsule,
        tests=["tests/test_ok.py -q"],
        as_json=True,
    )
    assert code_fail == 1
    fail_data = json.loads(json_fail_out)
    assert fail_data["gates"]["gate8_commit_message"]["status"] == "fail"
    assert fail_data["verdict"] == "fail"


# ---------------------------------------------------------------------------
# 게이트 10: compose 전역 옵션과 범위 표기 (2026-09-23)
# ---------------------------------------------------------------------------

# 실제 docker 를 부르지 않도록 도움말 대조를 결정적으로 만들기 위한 가짜 도움말입니다.
# 키는 실행기와 사슬을 공백으로 이은 문자열입니다(예: "docker compose up").
COMPOSE_HELP_CACHE: dict[str, str] = {
    "docker compose": (
        "Usage:  docker compose [OPTIONS] COMMAND\n"
        "Options:\n"
        "      --ansi string              Control when to print ANSI control characters\n"
        "      --env-file stringArray     Specify an alternate environment file\n"
        "  -f, --file stringArray         Compose configuration files\n"
        "      --parallel int             Control max parallelism\n"
        "      --profile stringArray      Specify a profile to enable\n"
        "      --progress string          Set type of progress output\n"
        "  -p, --project-name string      Project name\n"
        "      --project-directory string Specify an alternate working directory\n"
    ),
    "docker compose up": (
        "Usage:  docker compose up [OPTIONS] [SERVICE...]\n"
        "Options:\n"
        "  -d, --detach       Detached mode\n"
        "      --no-deps      Don't start linked services\n"
    ),
}


def _command_doc_repo(tmp_path: Path, lines: list[str]) -> Path:
    """게이트 10 이 검사할 표본 문서를 가진 임시 저장소를 만듭니다."""
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "doc.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return repo


def test_gate10_compose_range_notation_is_not_an_option(tmp_path: Path):
    """(a) '-f/--file' 같은 범위 표기를 옵션 하나로 세면 없는 옵션 오탐이 됩니다.

    2026-09-06 주석이 이 오탐으로 게이트 10 에 걸려 command-reality-ignore 표지로
    우회했었습니다. 실행기 경로가 옵션 형태가 아닌 토큰에서 수집을 멈춰야 합니다.
    """
    repo = _command_doc_repo(tmp_path, ["# docker compose -f/--file 허용 (2026-09-06)"])

    violations, _warnings, _skipped, checked = check_command_reality(
        repo, ["doc.md"], help_cache=dict(COMPOSE_HELP_CACHE)
    )

    assert violations == []
    assert checked == 0


def test_gate10_compose_global_options_reveal_subcommand_flags(tmp_path: Path):
    """(b)~(f) compose 전역 옵션 뒤 하위 명령 검사와 전역 옵션 자체 대조를 고정합니다.

    전역 옵션이 하위 명령 앞에 오면 사슬이 비어 하위 명령 옵션을 통째로 놓쳤습니다.
    2026-09-19 에 병합된 `docker compose up -d -e VAR=x app` 이 -f 를 앞에 붙이면
    그대로 통과하던 구멍을 막습니다.
    """
    repo = _command_doc_repo(
        tmp_path,
        [
            "docker compose -f docker-compose.yml up -e X=1 app",
            "docker compose --file=docker-compose.yml up -d",
            "docker compose -p proj --env-file .env up -d --no-deps app",
            "docker compose --bogus up -d",
            "docker compose up -d -e VAR=x app",
        ],
    )

    violations, warnings, skipped, checked = check_command_reality(
        repo, ["doc.md"], help_cache=dict(COMPOSE_HELP_CACHE)
    )

    def refs(lineno: int) -> list[str]:
        return [v for v in violations if v.startswith(f"doc.md:{lineno} ")]

    # (b) 전역 옵션 뒤에 오는 하위 명령 옵션 -e 를 검사합니다.
    assert refs(1) == ["doc.md:1 `docker compose up` 에 없는 옵션: -e"]
    # (c) '--file=값' 처럼 붙은 형태는 값을 소비하지 않습니다.
    assert refs(2) == []
    # (d) 값을 먹는 전역 옵션이 여럿이어도 하위 명령을 놓치지 않습니다.
    assert refs(3) == []
    # (e) 전역 옵션 자체도 docker compose 도움말과 대조합니다.
    assert refs(4) == ["doc.md:4 `docker compose` 에 없는 옵션: --bogus"]
    # (f) 기존 사례는 전역 옵션이 없어도 여전히 잡힙니다.
    assert refs(5) == ["doc.md:5 `docker compose up` 에 없는 옵션: -e"]

    assert warnings == []
    assert skipped == []
    assert checked == 5


# ---------------------------------------------------------------------------
# Level 1 strict 통과 증거 기록 (--record-evidence)
# ---------------------------------------------------------------------------


def test_record_evidence_requires_strict(tmp_path: Path):
    """--record-evidence 는 --strict 없이 호출되면 거부되고 아무것도 기록하지 않습니다.

    진단 호출이 통과 증거를 남기면 병합 훅이 검증되지 않은 판정을 통과로 오인합니다.
    """
    repo, base, branch = _init_git_repo(tmp_path)

    code, output = run_level1_gate(
        base=base,
        branch=branch,
        repo=repo,
        as_json=True,
        record_evidence=True,
    )

    data = json.loads(output)
    assert code == 2
    assert data["verdict"] == "error"
    assert "--strict" in data["error"]
    assert not (repo / ".cache" / "level1_strict_evidence.json").exists()


def test_record_evidence_not_written_on_fail(tmp_path: Path):
    """판정이 fail 이면 증거를 기록하지 않고 기존 증거도 건드리지 않습니다."""
    repo, base, branch = _init_git_repo(tmp_path)
    capsule = _write_capsule(tmp_path, ["src/a.py", "common.txt", "unique_new.txt"])
    evidence_path = repo / ".cache" / "level1_strict_evidence.json"
    evidence_path.parent.mkdir(parents=True, exist_ok=True)
    previous = '{"schema": "PREVIOUS_EVIDENCE", "commit": "deadbeef"}\n'
    evidence_path.write_text(previous, encoding="utf-8")

    code, output = run_level1_gate(
        base=base,
        branch=branch,
        repo=repo,
        capsule=capsule,
        as_json=True,
        strict=True,
        record_evidence=True,
    )

    data = json.loads(output)
    assert code == 1
    assert data["verdict"] == "fail"
    assert data["evidence"]["recorded"] is False
    assert "기록하지 않았습니다" in data["evidence"]["note"]
    assert evidence_path.read_text(encoding="utf-8") == previous


def test_record_evidence_written_on_strict_pass(tmp_path: Path):
    """--strict 판정이 pass 이면 공통 경로에 증거를 기록하고 필수 필드를 남깁니다."""
    from scripts.orca_level1_gate import LEVEL1_STRICT_EVIDENCE_SCHEMA

    repo, base, branch = _init_git_repo(tmp_path)
    capsule = _write_capsule(tmp_path, ["common.txt", "unique_new.txt"])
    _write_passing_test(repo)

    code, output = run_level1_gate(
        base=base,
        branch=branch,
        repo=repo,
        capsule=capsule,
        tests=["tests/test_ok.py -q"],
        as_json=True,
        strict=True,
        record_evidence=True,
    )

    data = json.loads(output)
    assert code == 0
    assert data["verdict"] == "pass"
    assert data["evidence"]["recorded"] is True

    evidence_path = repo / ".cache" / "level1_strict_evidence.json"
    evidence = json.loads(evidence_path.read_text(encoding="utf-8"))
    expected_commit = subprocess.run(  # noqa: S603
        [GIT_BIN, "rev-parse", branch],
        cwd=str(repo),
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()

    assert evidence["schema"] == LEVEL1_STRICT_EVIDENCE_SCHEMA
    assert evidence["commit"] == expected_commit
    assert evidence["branch"] == branch
    assert evidence["base"] == base
    assert evidence["capsule"] == str(Path(capsule).resolve())
    assert evidence["strict"] is True
    assert evidence["verdict"] == "pass"
    assert datetime.datetime.fromisoformat(evidence["recorded_at"]).tzinfo is not None


def test_strict_fails_when_gate11_not_proven_and_writes_no_evidence(tmp_path: Path):
    """(f) 게이트 11 fail 은 --strict 병합 판정을 막고 통과 증거도 남기지 않습니다.

    기준 코드에서도 통과하는 시험만 추가한 커밋은 변경을 잡는 증명이 아니므로
    not_proven 이고, required=True 인 fail 이라 증거 기록 경로에 도달하지 않습니다.
    """
    repo, base, branch = _init_git_repo(tmp_path)
    capsule = _write_capsule(tmp_path, ["common.txt", "unique_new.txt", "tests/test_ok.py"])
    subprocess.run(  # noqa: S603
        [GIT_BIN, "checkout", branch], cwd=str(repo), check=True, capture_output=True
    )
    _write_passing_test(repo)
    subprocess.run(  # noqa: S603
        [GIT_BIN, "add", "tests/test_ok.py"], cwd=str(repo), check=True, capture_output=True
    )
    subprocess.run(  # noqa: S603
        [
            GIT_BIN,
            "-c",
            "user.email=t@e.com",
            "-c",
            "user.name=T",
            "commit",
            "-m",
            "test: 항상 통과하는 시험을 추가한다",
        ],
        cwd=str(repo),
        check=True,
        capture_output=True,
    )

    code, output = run_level1_gate(
        base=base,
        branch=branch,
        repo=repo,
        capsule=capsule,
        tests=["tests/test_ok.py -q"],
        as_json=True,
        strict=True,
        record_evidence=True,
    )

    data = json.loads(output)
    gate11 = data["gates"]["gate11_fail_pass"]
    assert gate11["status"] == "fail"
    assert gate11["required"] is True
    assert gate11["verdict"] == "not_proven"
    assert data["verdict"] == "fail"
    assert code == 1
    assert data["evidence"]["recorded"] is False
    assert not (repo / ".cache" / "level1_strict_evidence.json").exists()


def test_gate7_passes_when_tracked_ignored_file_is_untracked(tmp_path: Path):
    """무시 대상인데 과거에 추적된 파일을 git rm --cached 로 빼는 정리는 위반이 아닙니다."""
    repo, base, branch = _make_gitignore_repo(tmp_path)
    _git(repo, "checkout", base)
    (repo / "old.ignored").write_text("legacy\n", encoding="utf-8")
    _git(repo, "add", "-f", "old.ignored")
    _commit(repo, "chore: legacy tracked ignored file")
    _git(repo, "checkout", "-B", branch)
    _git(repo, "rm", "--cached", "old.ignored")
    _commit(repo, "chore: untrack ignored file")

    changed, _unique, _renames = get_git_changed_files(repo, base, branch)
    assert "old.ignored" in changed
    assert get_git_deleted_files(repo, base, branch) == ["old.ignored"]

    _code, output = run_level1_gate(base=base, branch=branch, repo=repo, as_json=True)
    data = json.loads(output)
    assert data["gates"]["gate7_gitignored"]["status"] == "pass"

    (repo / "new.ignored").write_text("forced\n", encoding="utf-8")
    _git(repo, "add", "-f", "new.ignored")
    _commit(repo, "feat: forced new ignored file")
    _code, output = run_level1_gate(base=base, branch=branch, repo=repo, as_json=True)
    data = json.loads(output)
    assert data["gates"]["gate7_gitignored"]["status"] == "fail"
    details = " ".join(data["gates"]["gate7_gitignored"]["details"])
    assert "new.ignored" in details
    assert "old.ignored" not in details
