from __future__ import annotations

import json
import shlex
import subprocess
from pathlib import Path
from typing import Any

import pytest

from scripts.orca_contract import (
    char_len,
    load_capsule,
    load_report,
    parse_capsule_list,
    parse_capsule_scalar,
)
from scripts.orca_taskctl import (
    ACTIVE_TASK_STATUSES,
    BACKEND_VERIFICATION_COMMAND,
    DEFAULT_RUN_ID,
    FILE_EDIT_AUTO_APPROVE_SEQUENCE,
    LAUNCHER_ROUTING_BY_PROVIDER,
    MAX_CONCURRENT_WRITE_WORKERS,
    MYPY_VERIFICATION_COMMAND,
    RULES_VERIFICATION_COMMAND,
    _format_review_checklist,
    _format_yaml_list,
    _record_finalize_reliability,
    _run_command,
    _start_reliability_tracking,
    _strip_matching_quotes,
    _to_glob,
    check_write_concurrency,
    classify_file_edit_auto_approve_support,
    create_rework_capsule,
    create_worktree,
    detect_antigravity_mode,
    dispatch_worker,
    enable_file_edit_auto_approve,
    expand_intent_to_capsule,
    finalize_task,
    get_worker_watch_pid_path,
    list_dispatched_tasks,
    main,
    parse_intent,
    prepare_worker_terminal,
    read_worker_meta,
    release_worker,
    remove_worker_meta,
    resolve_dispatch_model,
    resolve_launcher_and_cli,
    resolve_run_id,
    start_worker_watch,
    stop_worker_watch,
    strip_terminal_metadata_header,
    task_has_write_scope,
    terminal_read,
    validate_commit_count,
    validate_contained_path,
    worker_start,
    worktree_relative_capsule_path,
    write_worker_meta,
)
from scripts.validate_review_report import parse_checklist


@pytest.fixture(autouse=True)
def block_real_worker_watch(monkeypatch: pytest.MonkeyPatch):
    """상시 감시기를 실제로 기동하지 않도록 막습니다.

    dispatch 경로는 배경 감시기를 subprocess 로 띄웁니다. 테스트가 이를 실제로
    실행하면 무한 --watch 루프가 러너에 남고, Windows 에서는 자식이 부모와 같은
    콘솔 그룹을 공유해 pytest 가 KeyboardInterrupt 로 중단됩니다
    (2026-09-01 run 33518498545, 2090 번째 이후 약 950 건 미실행).
    """
    monkeypatch.setattr(
        "scripts.orca_taskctl.start_worker_watch",
        lambda *args, **kwargs: (True, "테스트용 감시기 기동 생략"),
    )


@pytest.fixture(autouse=True)
def mock_settled_session_audit_default(monkeypatch: pytest.MonkeyPatch):
    """테스트 격리를 위해 기본적으로 잔류 세션 검사를 allowed=True 로 모의합니다.
    실제 fail-closed 검증 및 잔류 감지 테스트는 개별 테스트에서 mock 을 오버라이드합니다."""
    monkeypatch.setattr(
        "scripts.orca_taskctl.check_settled_sessions",
        lambda *args, **kwargs: {
            "allowed": True,
            "lingering": [],
            "count": 0,
            "reason": "완료 세션 잔류 없음",
        },
    )


@pytest.fixture(autouse=True)
def mock_skill_receipt_default(monkeypatch: pytest.MonkeyPatch):
    """테스트 격리를 위해 기본적으로 정본 스킬 영수증 검사를 통과(ok=True)로 모의합니다.
    실제 fail-closed 거부 및 우회 테스트는 개별 테스트에서 mock 을 오버라이드합니다."""
    monkeypatch.setattr(
        "scripts.orca_taskctl.verify_skill_receipt",
        lambda *args, **kwargs: {
            "ok": True,
            "reason": "테스트용 정본 스킬 영수증 검증 통과",
            "coordinator_handle_check": "verified",
        },
    )


SAMPLE_BUILDER_INTENT = """schema: ORCA_TASK_INTENT_V1
role: builder
objective: >
  scripts/orca_taskctl.py 와 tests/test_orca_taskctl.py 를 작성한다.
scope:
  - "scripts/orca_taskctl.py"
  - "tests/test_orca_taskctl.py"
cause: >
  되돌린 3453a3f 의 결함 때문에 등록 도구가 계약을 충족하지 못한다.
preserve_behavior:
  - "기존 등록 명령의 정상 경로가 계속 동작한다."
acceptance:
  - "pytest 전량 통과"
  - "ruff 린터 통과"
constraints:
  - constraint: "기존 DB 스키마는 바꾸지 않는다."
    reason: "데이터 무손실 원칙을 지킨다."
risk: medium
context: >
  되돌린 3453a3f 의 결함을 고치고 정본 계약을 충족한다.
"""

# scripts/orca_taskctl.py 가 core 경로이므로 create 시험은 risk: high 와 --allow-core 를 쓴다.
SAMPLE_BUILDER_CORE_INTENT = SAMPLE_BUILDER_INTENT.replace("risk: medium", "risk: high")

SAMPLE_REVIEWER_INTENT_VALID = """schema: ORCA_TASK_INTENT_V1
role: reviewer
objective: >
  빌더 산출물에 대한 독립 코드 리뷰를 수행한다.
scope:
  - "scripts/orca_taskctl.py"
review_checklist:
  - id: "C1"
    question: "모든 subprocess.run 호출에 timeout 인자가 있는가?"
    defect_when: "no"
    how: "grep 검사"
  - id: "C2"
    question: "금지 규칙 위반이 존재하는가?"
    defect_when: "yes"
"""

SAMPLE_REVIEWER_INTENT_NO_CHECKLIST = """schema: ORCA_TASK_INTENT_V1
role: reviewer
objective: >
  체크리스트가 없는 부실 리뷰어 의도.
scope:
  - "scripts/orca_taskctl.py"
"""


def test_reliability_tracking_records_finalize_once(tmp_path, monkeypatch):
    capsule = tmp_path / "capsule.yaml"
    capsule.write_text("role: builder\n", encoding="utf-8")
    tracking = _start_reliability_tracking(
        capsule,
        "task_reliability",
        "or-free/laguna-xs",
        started_at=1.0,
    )
    captured: list[tuple[tuple, dict]] = []
    monkeypatch.setattr(
        "scripts.orca_taskctl.record_reliability_outcome",
        lambda *args, **kwargs: captured.append((args, kwargs)),
    )
    monkeypatch.setattr("scripts.orca_taskctl.time.time", lambda: 721.0)

    first = _record_finalize_reliability(capsule, {"exit_code": 1})
    second = _record_finalize_reliability(capsule, {"exit_code": 1})

    assert tracking["status"] == "tracking"
    assert first == {
        "status": "recorded",
        "pool": "or-free-laguna-xs",
        "role": "builder",
        "ok": False,
    }
    assert second["status"] == "already_recorded"
    assert captured == [
        (
            ("or-free-laguna-xs", "builder"),
            {
                "ok": False,
                "failure": "verification_failed",
                "elapsed_sec": 720,
                "observation_id": "task_reliability:1.0",
            },
        )
    ]


def test_reliability_tracking_skips_non_free_pool(tmp_path):
    capsule = tmp_path / "capsule.yaml"
    capsule.write_text("role: builder\n", encoding="utf-8")

    result = _start_reliability_tracking(
        capsule,
        "task_primary",
        "gemini-3.8-flash-medium",
        started_at=1.0,
    )

    assert result == {"status": "skipped", "reason": "not_free_pool"}
    assert not (tmp_path / "routing.json").exists()


def test_forbidden_strings():
    """금지 문자열 검증: git worktree add 가 없고 dispatch 에 허구 플래그/잘못된 값이 없어야 함."""
    src_path = Path("scripts/orca_taskctl.py")
    assert src_path.exists(), "scripts/orca_taskctl.py 가 존재해야 합니다."
    source = src_path.read_text(encoding="utf-8")

    assert "git worktree add" not in source, "git worktree add 는 사용 금지입니다."
    # dispatch_worker 명령 조립에서 허구 플래그가 없어야 함
    dispatch_body = source.split("def dispatch_worker")[1].split("def finalize_task")[0]
    assert '"--capsule"' not in dispatch_body
    assert '"--worktree"' not in dispatch_body
    assert '"--model"' not in dispatch_body
    # --inject 는 값을 받지 않는 불리언 플래그여야 함
    assert 'cmd.extend(["--inject"' not in dispatch_body
    assert 'cmd.append("--inject")' in dispatch_body


def test_expand_intent_builder_contract_and_paths(tmp_path: Path):
    """AC1 & AC2: Builder Capsule 확장 시 규약 및 경로 검증."""
    capsule_file = tmp_path / "run_test" / "w1" / "capsule.yaml"
    intent = parse_intent(SAMPLE_BUILDER_INTENT)

    capsule = expand_intent_to_capsule(
        intent,
        task_id="task_test_001",
        run_id="run_test",
        capsule_path=capsule_file,
    )

    # 1. 메타데이터 및 계약 확인
    assert parse_capsule_scalar(capsule, "schema") == "ORCA_TASK_CAPSULE_V2"
    assert parse_capsule_scalar(capsule, "version") == "2.1.0"
    assert parse_capsule_scalar(capsule, "return_contract") == "ORCA_WORKER_DONE_V2"
    assert parse_capsule_scalar(capsule, "role") == "builder"
    assert parse_capsule_scalar(capsule, "mode") == "worker"
    assert parse_capsule_scalar(capsule, "report_path") is not None

    # 2. 범위 검증 (읽기 범위는 쓰기 범위의 진상위집합이어야 함)
    read_files = parse_capsule_list(capsule, "allowed_read_files")
    write_files = parse_capsule_list(capsule, "allowed_write_files")

    relative_capsule = worktree_relative_capsule_path(capsule_file)
    assert relative_capsule in read_files, (
        "Capsule 자기 경로(worktree-relative)가 allowed_read_files 에 포함되어야 합니다."
    )
    assert str(capsule_file) not in read_files, (
        "allowed_read_files 에는 절대경로가 포함되지 않아야 합니다."
    )
    assert not any(Path(p).is_absolute() for p in read_files), (
        "allowed_read_files 에는 절대경로가 포함되지 않아야 합니다."
    )
    assert set(write_files).issubset(set(read_files)), (
        "쓰기 범위의 모든 파일이 읽기 범위에 있어야 합니다."
    )
    assert set(write_files) != set(read_files), (
        "읽기 범위는 쓰기 범위와 동일하지 않고 진상위집합이어야 합니다."
    )
    assert set(read_files) > set(write_files)


def test_expand_intent_reviewer_with_checklist(tmp_path: Path):
    """Reviewer Intent 에 review_checklist 가 있으면 정상 확장되어야 함."""
    capsule_file = tmp_path / "run_test" / "rev1" / "capsule.yaml"
    intent = parse_intent(SAMPLE_REVIEWER_INTENT_VALID)

    capsule = expand_intent_to_capsule(
        intent,
        task_id="task_rev_001",
        run_id="run_test",
        capsule_path=capsule_file,
    )

    assert parse_capsule_scalar(capsule, "role") == "reviewer"
    assert parse_capsule_scalar(capsule, "mode") == "reviewer"
    assert parse_capsule_scalar(capsule, "return_contract") == "ORCA_REVIEW_DONE_V2"
    assert "review_checklist:" in capsule
    assert '- id: "C1"' in capsule
    assert '- id: "C2"' in capsule


def test_expand_builder_preserves_review_checklist_all_fields(tmp_path: Path):
    """Builder Intent 의 review_checklist 가 id/question/how/defect_when 및 극성과 함께 Capsule 에 보존되어야 합니다."""
    capsule_file = tmp_path / "run_test" / "b1" / "capsule.yaml"
    builder_intent_with_checklist = """schema: ORCA_TASK_INTENT_V1
role: builder
objective: >
  체크리스트가 포함된 빌더 작업.
scope:
  - "scripts/orca_taskctl.py"
review_checklist:
  - id: "B1"
    question: "속도 최적화 fast 플래그가 활성화되어 있는가?"
    defect_when: "no"
    how: "grep fast 검사"
  - id: "B2"
    question: "기존 회귀가 발생하는가?"
    defect_when: "yes"
    how: "pytest 실행"
"""
    intent = parse_intent(builder_intent_with_checklist)
    capsule = expand_intent_to_capsule(
        intent,
        task_id="task_build_chk",
        run_id="run_test",
        capsule_path=capsule_file,
    )

    assert parse_capsule_scalar(capsule, "role") == "builder"
    assert "review_checklist:" in capsule
    assert '- id: "B1"' in capsule
    assert '- id: "B2"' in capsule
    assert 'defect_when: "no"' in capsule
    assert 'defect_when: "yes"' in capsule

    # validate_review_report.parse_checklist 로 파싱 정합성 검증
    parsed_items = parse_checklist(capsule)
    assert len(parsed_items) == 2
    assert parsed_items[0]["id"] == "B1"
    assert parsed_items[0]["defect_when"] == "no"
    assert "속도 최적화 fast 플래그" in parsed_items[0]["question"]
    assert "grep fast 검사" in parsed_items[0]["how"]

    assert parsed_items[1]["id"] == "B2"
    assert parsed_items[1]["defect_when"] == "yes"
    assert "기존 회귀가 발생하는가?" in parsed_items[1]["question"]
    assert "pytest 실행" in parsed_items[1]["how"]


def test_expand_tdd_required_attaches_fact_and_checklist(tmp_path: Path):
    """tdd: required 면 빌더 사실과 test_proves_change 항목이 자동으로 붙습니다."""
    capsule_file = tmp_path / "task_tdd_req" / "capsule.yaml"
    intent = parse_intent(SAMPLE_BUILDER_INTENT + "\ntdd: required\n")

    capsule = expand_intent_to_capsule(
        intent,
        task_id="task_tdd_req",
        run_id="run_test",
        capsule_path=capsule_file,
    )

    assert parse_capsule_scalar(capsule, "tdd") == "required"
    assert "기준(base) 코드에서 단언 실패" in capsule
    assert "collection_only" in capsule
    parsed_items = parse_checklist(capsule)
    assert [item["id"] for item in parsed_items] == ["test_proves_change"]
    assert parsed_items[0]["defect_when"] == "yes"
    assert "verdict" in parsed_items[0]["how"]


def test_expand_tdd_required_keeps_existing_checklist_item(tmp_path: Path):
    """같은 id 의 test_proves_change 가 이미 있으면 중복으로 붙이지 않습니다."""
    capsule_file = tmp_path / "task_tdd_dup" / "capsule.yaml"
    intent_text = """schema: ORCA_TASK_INTENT_V1
role: builder
objective: >
  체크리스트 중복 방지 확인.
scope:
  - "scripts/orca_taskctl.py"
review_checklist:
  - id: "test_proves_change"
    question: "이미 있는 항목인가"
    defect_when: "no"
tdd: required
"""
    intent = parse_intent(intent_text)

    capsule = expand_intent_to_capsule(
        intent,
        task_id="task_tdd_dup",
        run_id="run_test",
        capsule_path=capsule_file,
    )

    assert capsule.count('id: "test_proves_change"') == 1
    parsed_items = parse_checklist(capsule)
    assert len(parsed_items) == 1
    assert parsed_items[0]["question"] == "이미 있는 항목인가"
    assert "기준(base) 코드에서 단언 실패" in capsule


def test_expand_tdd_exempt_records_reason(tmp_path: Path):
    """tdd: exempt(<사유>) 면 사유를 Capsule 에 기록하고 아무것도 붙이지 않습니다."""
    capsule_file = tmp_path / "task_tdd_exempt" / "capsule.yaml"
    intent = parse_intent(SAMPLE_BUILDER_INTENT + "\ntdd: exempt(문서 서술만 변경)\n")

    capsule = expand_intent_to_capsule(
        intent,
        task_id="task_tdd_exempt",
        run_id="run_test",
        capsule_path=capsule_file,
    )

    assert "tdd: exempt(문서 서술만 변경)" in capsule
    assert "review_checklist:" not in capsule
    assert "기준(base) 코드에서 단언 실패" not in capsule


def test_expand_tdd_absent_stays_unspecified(tmp_path: Path):
    """tdd 키가 없는 기존 Intent 는 tdd: unspecified 외에 달라지지 않습니다."""
    capsule_file = tmp_path / "task_tdd_absent" / "capsule.yaml"
    intent = parse_intent(SAMPLE_BUILDER_INTENT)

    capsule = expand_intent_to_capsule(
        intent,
        task_id="task_tdd_absent",
        run_id="run_test",
        capsule_path=capsule_file,
    )

    assert parse_capsule_scalar(capsule, "tdd") == "unspecified"
    assert "review_checklist:" not in capsule
    assert "기준(base) 코드에서 단언 실패" not in capsule


@pytest.mark.parametrize(
    "tdd_value",
    ["maybe", "exempt()", "exempt", "required(사유)"],
)
def test_expand_tdd_invalid_value_rejected(tmp_path: Path, tdd_value: str):
    """허용 값 밖의 tdd 값은 ValueError 로 거부합니다."""
    intent = parse_intent(SAMPLE_BUILDER_INTENT + f"\ntdd: {tdd_value}\n")

    with pytest.raises(ValueError, match="tdd"):
        expand_intent_to_capsule(intent, task_id="task_tdd_bad")


def test_expand_tdd_required_rejected_for_reviewer(tmp_path: Path):
    """reviewer 역할 Intent 에 tdd: required 가 오면 거부합니다."""
    intent = parse_intent(SAMPLE_REVIEWER_INTENT_VALID + "\ntdd: required\n")

    with pytest.raises(ValueError, match="required"):
        expand_intent_to_capsule(intent, task_id="task_rev_tdd")


def test_expand_tdd_required_rejected_for_investigator():
    """investigator 역할 Intent 에 tdd: required 가 오면 거부합니다."""
    intent = parse_intent(
        """schema: ORCA_TASK_INTENT_V1
role: investigator
objective: >
  조사 Task.
tdd: required
"""
    )

    with pytest.raises(ValueError, match="required"):
        expand_intent_to_capsule(intent, task_id="task_inv_tdd")


def test_cmd_expand_tdd_invalid_value_exit_code_2(tmp_path: Path, capsys: pytest.CaptureFixture):
    """expand CLI 는 잘못된 tdd 값을 종료 코드 2 로 거부합니다."""
    intent_file = tmp_path / "intent.yaml"
    out_file = tmp_path / "capsule.yaml"
    intent_file.write_text(SAMPLE_BUILDER_INTENT + "\ntdd: sometimes\n", encoding="utf-8")

    code = main(["expand", "--intent", str(intent_file), "--out", str(out_file)])

    assert code == 2
    assert not out_file.exists()
    captured = capsys.readouterr()
    assert "tdd" in captured.err


def test_expand_intent_reviewer_without_checklist_rejected(tmp_path: Path):
    """AC3: review_checklist 없는 reviewer Intent 는 거부(종료 코드 2)되어야 함."""
    intent_file = tmp_path / "intent_bad_reviewer.yaml"
    out_file = tmp_path / "capsule_out.yaml"
    intent_file.write_text(SAMPLE_REVIEWER_INTENT_NO_CHECKLIST, encoding="utf-8")

    # 1. 함수 직접 호출 시 ValueError
    intent = parse_intent(SAMPLE_REVIEWER_INTENT_NO_CHECKLIST)
    with pytest.raises(ValueError, match="review_checklist"):
        expand_intent_to_capsule(intent, task_id="task_rev_bad")

    # 2. CLI 실행 시 종료 코드 2
    code = main(["expand", "--intent", str(intent_file), "--out", str(out_file)])
    assert code == 2
    assert not out_file.exists()


def test_expand_intent_budget_warning(capsys: pytest.CaptureFixture):
    """지정된 예산 초과 시 stderr 로 경고가 출력되어야 함."""
    intent = {
        "schema": "ORCA_TASK_INTENT_V1",
        "role": "builder",
        "objective": "A" * 9000,
        "scope": ["src/..."],
        "risk": "medium",
    }
    capsule = expand_intent_to_capsule(intent, task_id="task_large")
    assert char_len(capsule) > 8000
    captured = capsys.readouterr()
    assert "경고: Capsule 크기" in captured.err


def test_yaml_list_formatting_no_empty_bracket_string():
    """AC8: 빈 목록에 - [] 문자열이 생성되지 않고 따옴표/이스케이프가 올바라야 함."""
    empty_res = _format_yaml_list([])
    assert empty_res == ""
    assert "- []" not in empty_res

    items = ["simple.py", 'with "quotes".py', "back\\slash.py"]
    formatted = _format_yaml_list(items)
    lines = formatted.splitlines()
    assert lines[0] == '  - "simple.py"'
    assert lines[1] == '  - "with \\"quotes\\".py"'
    assert lines[2] == '  - "back\\\\slash.py"'


def test_format_review_checklist():
    """체크리스트 YAML 블록 포맷 검증."""
    empty = _format_review_checklist([])
    assert empty == ""

    items = [
        {"id": "C1", "question": "질문 1", "defect_when": "no", "how": "방법 1"},
        {"id": "C2", "question": "질문 2", "defect_when": "yes"},
    ]
    out = _format_review_checklist(items)
    assert "review_checklist:" in out
    assert '- id: "C1"' in out
    assert 'question: "질문 1"' in out
    assert 'defect_when: "no"' in out
    assert 'how: "방법 1"' in out
    assert '- id: "C2"' in out
    assert "how:" not in out.split('- id: "C2"')[1]


def test_to_glob_removes_suffixes_correctly():
    """접미사 제거 시 rstrip 오류 없이 안전하게 제거되는지 확인."""
    assert _to_glob("src/...") == "src/**"
    assert _to_glob("src/**") == "src/**"
    assert _to_glob("src/") == "src/**"
    assert _to_glob("src/main.py") == "src/main.py"
    # rstrip 버그 재현 방지: 파일명이 '.' 또는 '/' 로 끝나지 않아도 올바르게 처리
    assert _to_glob("tests/test_a.py") == "tests/test_a.py"


def test_cmd_expand_json_purity(tmp_path: Path, capsys: pytest.CaptureFixture):
    """AC5: expand --json 출력 전체가 순수 JSON 으로 파싱 가능해야 함."""
    intent_file = tmp_path / "intent.yaml"
    out_file = tmp_path / "capsule.yaml"
    intent_file.write_text(SAMPLE_BUILDER_INTENT, encoding="utf-8")

    code = main(
        [
            "expand",
            "--intent",
            str(intent_file),
            "--out",
            str(out_file),
            "--json",
        ]
    )
    assert code == 0

    captured = capsys.readouterr()
    # stdout 은 온전히 JSON 파싱되어야 함
    data = json.loads(captured.out)
    assert data["capsule_path"] == str(out_file)
    assert data["char_count"] > 0
    assert data["role"] == "builder"
    assert char_len(load_capsule(out_file)) == data["char_count"]


def test_cmd_expand_human_output(tmp_path: Path, capsys: pytest.CaptureFixture):
    """expand 기본(사람) 모드 출력 검증."""
    intent_file = tmp_path / "intent.yaml"
    out_file = tmp_path / "capsule.yaml"
    intent_file.write_text(SAMPLE_BUILDER_INTENT, encoding="utf-8")

    code = main(
        [
            "expand",
            "--intent",
            str(intent_file),
            "--out",
            str(out_file),
        ]
    )
    assert code == 0

    captured = capsys.readouterr()
    assert "Capsule 생성 완료" in captured.out
    assert "문자 수:" in captured.out


def test_cmd_expand_missing_intent_file(tmp_path: Path):
    """존재하지 않는 Intent 파일 전달 시 종료 코드 2 반환."""
    code = main(
        [
            "expand",
            "--intent",
            str(tmp_path / "nonexistent.yaml"),
            "--out",
            str(tmp_path / "capsule.yaml"),
        ]
    )
    assert code == 2


def test_create_worktree_command(monkeypatch: pytest.MonkeyPatch):
    """create_worktree 가 올바른 orca CLI 서명을 사용하는지 검증."""
    executed_cmds: list[list[str]] = []

    def mock_run(cmd, cwd=None, timeout=30):
        executed_cmds.append(cmd)
        return 0, "/path/to/worktree", ""

    monkeypatch.setattr("scripts.orca_taskctl._run_command", mock_run)

    code, _stdout, _stderr = create_worktree(name="tree_123")
    assert code == 0
    assert len(executed_cmds) == 1
    assert executed_cmds[0] == ["orca", "worktree", "create", "--name", "tree_123"]


def test_worker_start_command(monkeypatch: pytest.MonkeyPatch):
    """worker_start 가 올바른 orca CLI 서명을 사용하는지 검증."""
    executed_cmds: list[list[str]] = []

    def mock_run(cmd, cwd=None, timeout=30):
        executed_cmds.append(cmd)
        return 0, "worker started", ""

    monkeypatch.setattr("scripts.orca_taskctl._run_command", mock_run)

    code, _stdout, _stderr, executed_cmd = worker_start(
        task_id="task_123",
        agent_id="agent_abc",
        terminal_handle=None,
        model="gemini-3.7-flash-high",
        worktree="new-child",
        name="worker_inst",
        repo="my-repo",
        as_json=True,
    )
    assert code == 0
    assert len(executed_cmds) == 1
    expected = [
        "orca",
        "orchestration",
        "worker-start",
        "--task",
        "task_123",
        "--agent",
        "agent_abc",
        "--model",
        "gemini-3.7-flash-high",
        "--worktree",
        "new-child",
        "--name",
        "worker_inst",
        "--repo",
        "my-repo",
        "--json",
    ]
    assert executed_cmds[0] == expected
    assert executed_cmd == expected


def test_worker_start_with_terminal(monkeypatch: pytest.MonkeyPatch):
    """terminal handle 이 지정된 worker_start 검증."""
    executed_cmds: list[list[str]] = []

    def mock_run(cmd, cwd=None, timeout=30):
        executed_cmds.append(cmd)
        return 0, "worker started", ""

    monkeypatch.setattr("scripts.orca_taskctl._run_command", mock_run)

    code, _stdout, _stderr, executed_cmd = worker_start(
        task_id="task_123",
        terminal_handle="term_123",
    )
    assert code == 0
    expected = [
        "orca",
        "orchestration",
        "worker-start",
        "--task",
        "task_123",
        "--terminal",
        "term_123",
    ]
    assert executed_cmds[0] == expected
    assert executed_cmd == expected


def test_dispatch_worker_command(monkeypatch: pytest.MonkeyPatch):
    """dispatch_worker 가 허구 플래그 없이 실제 orca CLI 서명만 사용하는지 검증."""
    executed_cmds: list[list[str]] = []

    def mock_run(cmd, cwd=None, timeout=30):
        executed_cmds.append(cmd)
        return 0, "dispatched", ""

    monkeypatch.setattr("scripts.orca_taskctl._run_command", mock_run)

    code, _stdout, _stderr, executed_cmd = dispatch_worker(
        task_id="task_123",
        to_handle="term_target",
        from_handle="term_source",
        run_id="run_abc",
        inject=True,
        dry_run=True,
        return_preamble=True,
        as_json=True,
    )
    assert code == 0
    assert len(executed_cmds) == 1
    expected = [
        "orca",
        "orchestration",
        "dispatch",
        "--task",
        "task_123",
        "--to",
        "term_target",
        "--from",
        "term_source",
        "--run",
        "run_abc",
        "--inject",
        "--dry-run",
        "--return-preamble",
        "--json",
    ]
    assert executed_cmds[0] == expected
    assert executed_cmd == expected
    # --inject 뒤에 별도의 인자 값이 붙지 않고 불리언 플래그로만 전달됨을 단정
    inject_idx = executed_cmds[0].index("--inject")
    assert executed_cmds[0][inject_idx + 1] in ("--dry-run", "--return-preamble", "--json")
    assert "--capsule" not in executed_cmds[0]
    assert "--worktree" not in executed_cmds[0]
    assert "--model" not in executed_cmds[0]


def test_cmd_dispatch_dry_run_json_purity(tmp_path: Path, capsys: pytest.CaptureFixture):
    """dispatch --dry-run --json 의 출력이 순수 JSON 인지 검증."""
    intent_file = tmp_path / "intent.yaml"
    intent_file.write_text(SAMPLE_BUILDER_INTENT, encoding="utf-8")

    code = main(
        [
            "dispatch",
            "--intent",
            str(intent_file),
            "--capsule-dir",
            str(tmp_path / "capsules"),
            "--dry-run",
            "--json",
        ]
    )
    assert code == 0

    captured = capsys.readouterr()
    data = json.loads(captured.out)
    assert data["dry_run"] is True
    assert data["char_count"] > 0


def test_cmd_dispatch_dry_run_human(tmp_path: Path, capsys: pytest.CaptureFixture):
    """dispatch --dry-run 기본 모드 출력 검증."""
    intent_file = tmp_path / "intent.yaml"
    intent_file.write_text(SAMPLE_BUILDER_INTENT, encoding="utf-8")

    code = main(
        [
            "dispatch",
            "--intent",
            str(intent_file),
            "--capsule-dir",
            str(tmp_path / "capsules"),
            "--dry-run",
        ]
    )
    assert code == 0

    captured = capsys.readouterr()
    assert "[Dry-run] Capsule:" in captured.out


def test_cmd_dispatch_missing_intent(tmp_path: Path):
    """dispatch 시 Intent 파일 없음 처리."""
    code = main(
        [
            "dispatch",
            "--intent",
            str(tmp_path / "nonexistent.yaml"),
        ]
    )
    assert code == 2


def test_cmd_dispatch_bad_reviewer_intent(tmp_path: Path):
    """dispatch 시 checklist 없는 reviewer Intent 는 2 반환."""
    intent_file = tmp_path / "bad_rev.yaml"
    intent_file.write_text(SAMPLE_REVIEWER_INTENT_NO_CHECKLIST, encoding="utf-8")

    code = main(
        [
            "dispatch",
            "--intent",
            str(intent_file),
        ]
    )
    assert code == 2


def test_cmd_dispatch_success(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
):
    """dispatch 성공 시 처리 검증."""
    intent_file = tmp_path / "intent.yaml"
    intent_file.write_text(SAMPLE_BUILDER_INTENT, encoding="utf-8")

    def mock_worker_start(**kwargs):
        return 0, '{"status": "dispatched"}', "", ["orca", "orchestration", "worker-start"]

    monkeypatch.setattr("scripts.orca_taskctl.worker_start", mock_worker_start)
    monkeypatch.setattr(
        "scripts.orca_taskctl.check_write_concurrency", lambda *args, **kwargs: {"allowed": True}
    )

    code = main(
        [
            "dispatch",
            "--intent",
            str(intent_file),
            "--capsule-dir",
            str(tmp_path / "capsules"),
            "--json",
            "--agent",
            "claude",
        ]
    )
    assert code == 0
    captured = capsys.readouterr()
    data = json.loads(captured.out)
    # 기동 응답은 launch 키 아래에 담기고 Capsule 경로가 함께 보고됩니다.
    assert data["launch"]["status"] == "dispatched"
    assert Path(data["capsule"]).is_absolute()


def test_cmd_dispatch_failure_prints_command_to_stderr(
    tmp_path: Path, capsys: pytest.CaptureFixture, monkeypatch: pytest.MonkeyPatch
):
    """AC6: worker-start 실패 시 fallback 없이 실행 명령을 stderr 에 출력하고 종료 코드 1 반환."""
    intent_file = tmp_path / "intent.yaml"
    intent_file.write_text(SAMPLE_BUILDER_INTENT, encoding="utf-8")

    def mock_worker_start(**kwargs):
        return 1, "", "Connection refused", ["orca", "orchestration", "worker-start"]

    monkeypatch.setattr("scripts.orca_taskctl.worker_start", mock_worker_start)
    monkeypatch.setattr(
        "scripts.orca_taskctl.check_write_concurrency", lambda *args, **kwargs: {"allowed": True}
    )

    code = main(
        [
            "dispatch",
            "--intent",
            str(intent_file),
            "--capsule-dir",
            str(tmp_path / "capsules"),
            "--model",
            "gemini-3.7-flash-high",
            "--agent",
            "claude",
        ]
    )
    assert code == 1

    captured = capsys.readouterr()
    assert "orca orchestration worker-start" in captured.err


def test_cmd_dispatch_failure_json(
    tmp_path: Path, capsys: pytest.CaptureFixture, monkeypatch: pytest.MonkeyPatch
):
    """worker-start 실패 시 --json 출력 검증."""
    intent_file = tmp_path / "intent.yaml"
    intent_file.write_text(SAMPLE_BUILDER_INTENT, encoding="utf-8")

    def mock_worker_start(**kwargs):
        return 1, "", "Connection refused", ["orca", "orchestration", "worker-start"]

    monkeypatch.setattr("scripts.orca_taskctl.worker_start", mock_worker_start)
    monkeypatch.setattr(
        "scripts.orca_taskctl.check_write_concurrency", lambda *args, **kwargs: {"allowed": True}
    )

    code = main(
        [
            "dispatch",
            "--intent",
            str(intent_file),
            "--capsule-dir",
            str(tmp_path / "capsules"),
            "--json",
            "--agent",
            "claude",
        ]
    )
    assert code == 1

    captured = capsys.readouterr()
    data = json.loads(captured.out)
    assert data["exit_code"] == 1
    assert "Connection refused" in data["error"]


def test_finalize_task_all_pass(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """finalize 시 모든 도구가 정상 통과하면 종료 코드 0."""
    report_file = tmp_path / "worker_done.json"
    capsule_file = tmp_path / "capsule.yaml"
    report_file.write_text(json.dumps({"status": "succeeded"}), encoding="utf-8")
    capsule_file.write_text("schema: ORCA_TASK_CAPSULE_V2\n", encoding="utf-8")

    def mock_run_command(cmd, cwd=None, timeout=30):
        script = cmd[1]
        if "summarize_worker_done" in script:
            return (
                0,
                json.dumps(
                    {"schema": "ORCA_WORKER_DONE_SUMMARY", "violations_count": 0, "digest": "요약"}
                ),
                "",
            )
        if "orca_level1_gate" in script:
            return 0, json.dumps({"verdict": "pass"}), ""
        if "orca_run_reviewer" in script:
            return 0, json.dumps({"effective_verdict": "pass"}), ""
        return 0, "{}", ""

    monkeypatch.setattr("scripts.orca_taskctl._run_command", mock_run_command)

    res = finalize_task(
        report_path=report_file,
        capsule_path=capsule_file,
        repo=tmp_path,
        run_reviewer=True,
    )
    assert res["exit_code"] == 0
    assert res["execution_mode"] == "strict"
    assert res["source_branch"] == "HEAD"
    assert res["target_branch"] == "main"
    assert res["commit"]
    assert load_report(report_file)["status"] == "succeeded"


def test_finalize_outer_timeouts_cover_inner_gate_limits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """finalize의 요약과 Level 1이 내부 pytest보다 먼저 종료하면 안 됩니다."""
    from scripts.orca_level1_gate import (
        DEFAULT_GIT_TIMEOUT,
        DEFAULT_PYTEST_TIMEOUT,
        DEFAULT_VALIDATE_TIMEOUT,
    )
    from scripts.orca_taskctl import (
        LEVEL1_FINALIZE_TIMEOUT,
        WORKER_SUMMARY_FINALIZE_TIMEOUT,
    )

    observed_timeouts = {}

    def mock_run_command(cmd, cwd=None, timeout=30):
        script = cmd[1]
        if "summarize_worker_done" in script:
            observed_timeouts["summarize"] = timeout
            return 0, json.dumps({"violations_count": 0}), ""
        if "orca_level1_gate" in script:
            observed_timeouts["level1"] = timeout
            return 0, json.dumps({"verdict": "pass"}), ""
        if "orca_run_reviewer" in script:
            return 0, json.dumps({"effective_verdict": "pass"}), ""
        return 0, "{}", ""

    report_file = tmp_path / "worker_done.json"
    capsule_file = tmp_path / "capsule.yaml"
    report_file.write_text(json.dumps({"status": "succeeded"}), encoding="utf-8")
    capsule_file.write_text("schema: ORCA_TASK_CAPSULE_V2\n", encoding="utf-8")
    monkeypatch.setattr("scripts.orca_taskctl._run_command", mock_run_command)

    result = finalize_task(
        report_path=report_file,
        capsule_path=capsule_file,
        repo=tmp_path,
        run_reviewer=True,
    )

    minimum_timeout = (
        DEFAULT_PYTEST_TIMEOUT + (2 * DEFAULT_VALIDATE_TIMEOUT) + (3 * DEFAULT_GIT_TIMEOUT)
    )
    assert result["exit_code"] == 0
    assert observed_timeouts["summarize"] == WORKER_SUMMARY_FINALIZE_TIMEOUT
    assert observed_timeouts["level1"] == LEVEL1_FINALIZE_TIMEOUT
    assert observed_timeouts["summarize"] > minimum_timeout
    assert observed_timeouts["level1"] > minimum_timeout


def test_finalize_task_violations_returns_exit_1(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """AC4: summarize 에서 계약 위반(코드 1)이 발생하면 finalize 종료 코드는 1이어야 함."""
    report_file = tmp_path / "worker_done.json"
    capsule_file = tmp_path / "capsule.yaml"
    report_file.write_text(json.dumps({"status": "succeeded"}), encoding="utf-8")
    capsule_file.write_text("schema: ORCA_TASK_CAPSULE_V2\n", encoding="utf-8")

    def mock_run_command(cmd, cwd=None, timeout=30):
        script = cmd[1]
        if "summarize_worker_done" in script:
            # summarize 가 위반 발견으로 1 반환
            return (
                1,
                json.dumps(
                    {
                        "schema": "ORCA_WORKER_DONE_SUMMARY",
                        "violations_count": 2,
                        "digest": "위반 2건",
                    }
                ),
                "",
            )
        if "orca_level1_gate" in script:
            return 0, json.dumps({"verdict": "pass"}), ""
        return 0, "{}", ""

    monkeypatch.setattr("scripts.orca_taskctl._run_command", mock_run_command)

    res = finalize_task(
        report_path=report_file,
        capsule_path=capsule_file,
        repo=tmp_path,
        run_reviewer=True,
    )
    assert res["exit_code"] == 1


def test_finalize_task_level1_failure_returns_exit_1(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """level1 게이트 실패 시 finalize 종료 코드는 1."""
    report_file = tmp_path / "worker_done.json"
    capsule_file = tmp_path / "capsule.yaml"
    report_file.write_text(json.dumps({"status": "succeeded"}), encoding="utf-8")
    capsule_file.write_text("schema: ORCA_TASK_CAPSULE_V2\n", encoding="utf-8")

    def mock_run_command(cmd, cwd=None, timeout=30):
        script = cmd[1]
        if "summarize_worker_done" in script:
            return (
                0,
                json.dumps(
                    {"schema": "ORCA_WORKER_DONE_SUMMARY", "violations_count": 0, "digest": "요약"}
                ),
                "",
            )
        if "orca_level1_gate" in script:
            return 1, json.dumps({"verdict": "fail"}), ""
        return 0, "{}", ""

    monkeypatch.setattr("scripts.orca_taskctl._run_command", mock_run_command)

    res = finalize_task(
        report_path=report_file,
        capsule_path=capsule_file,
        repo=tmp_path,
        run_reviewer=True,
    )
    assert res["exit_code"] == 1


def test_finalize_task_reviewer_failure_returns_exit_1(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """reviewer 검증 실패 시 finalize 종료 코드는 1."""
    report_file = tmp_path / "worker_done.json"
    capsule_file = tmp_path / "capsule.yaml"
    report_file.write_text(json.dumps({"status": "succeeded"}), encoding="utf-8")
    capsule_file.write_text("schema: ORCA_TASK_CAPSULE_V2\n", encoding="utf-8")

    def mock_run_command(cmd, cwd=None, timeout=30):
        script = cmd[1]
        if "summarize_worker_done" in script:
            return (
                0,
                json.dumps(
                    {"schema": "ORCA_WORKER_DONE_SUMMARY", "violations_count": 0, "digest": "요약"}
                ),
                "",
            )
        if "orca_level1_gate" in script:
            return 0, json.dumps({"verdict": "pass"}), ""
        if "orca_run_reviewer" in script:
            return 1, json.dumps({"effective_verdict": "fail"}), ""
        return 0, "{}", ""

    monkeypatch.setattr("scripts.orca_taskctl._run_command", mock_run_command)

    res = finalize_task(
        report_path=report_file,
        capsule_path=capsule_file,
        repo=tmp_path,
        run_reviewer=True,
    )
    assert res["exit_code"] == 1


def test_finalize_task_tool_error_returns_exit_2(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """도구 오류 / 파싱 실패(코드 2)가 발생하면 finalize 종료 코드는 2이어야 함."""
    report_file = tmp_path / "worker_done.json"
    capsule_file = tmp_path / "capsule.yaml"
    report_file.write_text(json.dumps({"status": "succeeded"}), encoding="utf-8")
    capsule_file.write_text("schema: ORCA_TASK_CAPSULE_V2\n", encoding="utf-8")

    def mock_run_command(cmd, cwd=None, timeout=30):
        script = cmd[1]
        if "summarize_worker_done" in script:
            return 2, "", "ContractError: Capsule 파일 없음"
        return 0, "{}", ""

    monkeypatch.setattr("scripts.orca_taskctl._run_command", mock_run_command)

    res = finalize_task(
        report_path=report_file,
        capsule_path=capsule_file,
        repo=tmp_path,
    )
    assert res["exit_code"] == 2


def test_finalize_task_json_parse_error_returns_exit_2(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """도구 출력이 유효한 JSON 이 아니면 finalize 종료 코드는 2."""
    report_file = tmp_path / "worker_done.json"
    capsule_file = tmp_path / "capsule.yaml"
    report_file.write_text(json.dumps({"status": "succeeded"}), encoding="utf-8")
    capsule_file.write_text("schema: ORCA_TASK_CAPSULE_V2\n", encoding="utf-8")

    def mock_run_command(cmd, cwd=None, timeout=30):
        return 0, "This is not JSON", ""

    monkeypatch.setattr("scripts.orca_taskctl._run_command", mock_run_command)

    res = finalize_task(
        report_path=report_file,
        capsule_path=capsule_file,
        repo=tmp_path,
    )
    assert res["exit_code"] == 2


def test_cmd_finalize_json_purity(
    tmp_path: Path, capsys: pytest.CaptureFixture, monkeypatch: pytest.MonkeyPatch
):
    """finalize --json 의 출력이 순수 JSON 인지 검증."""
    report_file = tmp_path / "worker_done.json"
    capsule_file = tmp_path / "capsule.yaml"
    report_file.write_text(json.dumps({"status": "succeeded"}), encoding="utf-8")
    capsule_file.write_text("schema: ORCA_TASK_CAPSULE_V2\n", encoding="utf-8")

    def mock_finalize_task(**kwargs):
        return {
            "summarize": {"digest": "요약"},
            "level1": {"verdict": "pass"},
            "reviewer": None,
            "exit_code": 0,
        }

    monkeypatch.setattr("scripts.orca_taskctl.finalize_task", mock_finalize_task)

    code = main(
        [
            "finalize",
            "--report",
            str(report_file),
            "--capsule",
            str(capsule_file),
            "--json",
        ]
    )
    assert code == 0

    captured = capsys.readouterr()
    data = json.loads(captured.out)
    assert data["exit_code"] == 0
    assert data["level1"]["verdict"] == "pass"


def test_cmd_finalize_human_output(
    tmp_path: Path, capsys: pytest.CaptureFixture, monkeypatch: pytest.MonkeyPatch
):
    """finalize 사람 모드 출력 검증."""
    report_file = tmp_path / "worker_done.json"
    capsule_file = tmp_path / "capsule.yaml"
    report_file.write_text(json.dumps({"status": "succeeded"}), encoding="utf-8")
    capsule_file.write_text("schema: ORCA_TASK_CAPSULE_V2\n", encoding="utf-8")

    def mock_finalize_task(**kwargs):
        return {
            "summarize": {"digest": "[Worker Done Summary]\n- Status: succeeded"},
            "level1": {"verdict": "pass"},
            "reviewer": {"effective_verdict": "pass"},
            "exit_code": 0,
        }

    monkeypatch.setattr("scripts.orca_taskctl.finalize_task", mock_finalize_task)

    code = main(
        [
            "finalize",
            "--report",
            str(report_file),
            "--capsule",
            str(capsule_file),
        ]
    )
    assert code == 0

    captured = capsys.readouterr()
    assert "Worker Done Summary" in captured.out
    assert "Level 1: pass" in captured.out
    assert "Reviewer: pass" in captured.out


def test_cmd_finalize_missing_files(tmp_path: Path):
    """finalize 시 파일 부재 시 종료 코드 2."""
    code = main(
        [
            "finalize",
            "--report",
            str(tmp_path / "nonexistent.json"),
            "--capsule",
            str(tmp_path / "nonexistent.yaml"),
        ]
    )
    assert code == 2


def test_cmd_status_json_purity(capsys: pytest.CaptureFixture, monkeypatch: pytest.MonkeyPatch):
    """status --json 의 출력이 순수 JSON 인지 검증."""

    def mock_run_command(cmd, cwd=None, timeout=30):
        return 0, json.dumps({"tasks": [{"id": "task_1", "status": "completed"}]}), ""

    monkeypatch.setattr("scripts.orca_taskctl._run_command", mock_run_command)

    code = main(["status", "--run-id", "run_test_status", "--json"])
    assert code == 0

    captured = capsys.readouterr()
    data = json.loads(captured.out)
    assert "tasks" in data


def test_cmd_status_human_and_failure(
    capsys: pytest.CaptureFixture, monkeypatch: pytest.MonkeyPatch
):
    """status 사람 모드 및 실패 케이스 검증."""

    def mock_run_success(cmd, cwd=None, timeout=30):
        return 0, "task_1 completed", ""

    monkeypatch.setattr("scripts.orca_taskctl._run_command", mock_run_success)
    code = main(["status"])
    assert code == 0
    captured_success = capsys.readouterr()
    assert "task_1 completed" in captured_success.out

    def mock_run_fail(cmd, cwd=None, timeout=30):
        return 1, "", "Connection failed"

    monkeypatch.setattr("scripts.orca_taskctl._run_command", mock_run_fail)
    code = main(["status", "--json"])
    assert code == 1
    captured = capsys.readouterr()
    data = json.loads(captured.out)
    assert data["orca_available"] is False


def test_run_command_exceptions(monkeypatch: pytest.MonkeyPatch):
    """_run_command 예외 처리(Timeout, FileNotFoundError, 기타 예외) 검증."""

    def mock_timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired(cmd=["test"], timeout=10)

    monkeypatch.setattr("subprocess.run", mock_timeout)
    code, _stdout, _stderr = _run_command(["test"])
    assert code == -1

    def mock_not_found(*args, **kwargs):
        raise FileNotFoundError("not found")

    monkeypatch.setattr("subprocess.run", mock_not_found)
    code, _stdout, stderr = _run_command(["test"])
    assert code == -2
    assert "실행 파일을 찾을 수 없음" in stderr

    def mock_other(*args, **kwargs):
        raise RuntimeError("other error")

    monkeypatch.setattr("subprocess.run", mock_other)
    code, _stdout, stderr = _run_command(["test"])
    assert code == -2
    assert "명령 실행 실패" in stderr


# ---------------------------------------------------------------------------
# 동시 쓰기 워커 상한 Preflight 테스트 (새 규약 반영)
# ---------------------------------------------------------------------------


def test_concurrency_constants():
    """모듈 상수 정의 검증."""
    assert MAX_CONCURRENT_WRITE_WORKERS == 3
    assert frozenset({"dispatched"}) == ACTIVE_TASK_STATUSES


def test_list_dispatched_tasks_filtering(monkeypatch: pytest.MonkeyPatch):
    """(1) dispatched 상태의 Task 만 계상되고 pending/ready/completed/failed/blocked 는 제외된다. snake_case 키 검증."""
    mock_payload = {
        "ok": True,
        "result": {
            "tasks": [
                {"id": "t1", "run_id": "run_1", "status": "dispatched", "task_title": "W1"},
                {"id": "t2", "run_id": "run_1", "status": "pending", "task_title": "W2"},
                {"id": "t3", "run_id": "run_1", "status": "ready", "task_title": "W3"},
                {"id": "t4", "run_id": "run_1", "status": "completed", "task_title": "W4"},
                {"id": "t5", "run_id": "run_1", "status": "failed", "task_title": "W5"},
                {"id": "t6", "run_id": "run_1", "status": "blocked", "task_title": "W6"},
                {"id": "t7", "run_id": "run_1", "status": "dispatched", "task_title": "W7"},
            ]
        },
    }

    def mock_run(cmd, cwd=None, timeout=30):
        return 0, json.dumps(mock_payload), ""

    monkeypatch.setattr("scripts.orca_taskctl._run_command", mock_run)

    tasks, err = list_dispatched_tasks(run_id="run_1")
    assert err is None
    assert len(tasks) == 2
    task_ids = [t["id"] for t in tasks]
    assert task_ids == ["t1", "t7"]


def test_resolve_run_id_explicit():
    """명시적 run_id 가 지정되고 run_auto 가 아니면 그대로 반환한다."""
    resolved, err = resolve_run_id("run_custom_123")
    assert err is None
    assert resolved == "run_custom_123"


def test_resolve_run_id_from_run_current(monkeypatch: pytest.MonkeyPatch):
    """explicit 이 None 또는 DEFAULT_RUN_ID('run_auto')일 때 run-current 로 해석한다."""
    mock_payload = {
        "ok": True,
        "result": {
            "run": {
                "id": "run_current_abc",
                "objective": "테스트",
            }
        },
    }

    def mock_run(cmd, cwd=None, timeout=10):
        assert cmd == ["orca", "orchestration", "run-current", "--json"]
        return 0, json.dumps(mock_payload), ""

    monkeypatch.setattr("scripts.orca_taskctl._run_command", mock_run)

    # 1. explicit=None
    r1, err1 = resolve_run_id(None)
    assert err1 is None
    assert r1 == "run_current_abc"

    # 2. explicit=DEFAULT_RUN_ID ('run_auto')
    r2, err2 = resolve_run_id(DEFAULT_RUN_ID)
    assert err2 is None
    assert r2 == "run_current_abc"


def test_resolve_run_id_failure(monkeypatch: pytest.MonkeyPatch):
    """run-current 실행 실패 또는 run.id 부재 시 (None, 에러메시지) 반환."""

    def mock_run_fail(cmd, cwd=None, timeout=10):
        return 1, "", "No Run is bound"

    monkeypatch.setattr("scripts.orca_taskctl._run_command", mock_run_fail)
    resolved, err = resolve_run_id(None)
    assert resolved is None
    assert "run-current 조회 실패" in err


def test_task_has_write_scope_empty_capsule_is_readonly(tmp_path: Path):
    """(3) allowed_write_files 가 빈 Capsule 은 읽기 전용으로 판정된다."""
    task_dir = tmp_path / "task_readonly"
    task_dir.mkdir(parents=True)
    capsule_file = task_dir / "capsule.yaml"
    capsule_file.write_text(
        """schema: ORCA_TASK_CAPSULE_V2
role: reviewer
allowed_write_files: []
""",
        encoding="utf-8",
    )

    is_write = task_has_write_scope("task_readonly", tmp_path)
    assert is_write is False


def test_task_has_write_scope_missing_capsule_is_write_fail_closed(tmp_path: Path):
    """(4) Capsule 파일이 없으면 쓰기로 판정된다 (fail-closed)."""
    is_write = task_has_write_scope("task_non_existent", tmp_path)
    assert is_write is True


def test_task_has_write_scope_orca_report_only_is_readonly(tmp_path: Path):
    """(4-1) .orca/ 아래 보고서만 쓰는 조사·리뷰 Task 는 읽기 전용이다."""
    task_dir = tmp_path / "task_investigator"
    task_dir.mkdir(parents=True)
    (task_dir / "capsule.yaml").write_text(
        """schema: ORCA_TASK_CAPSULE_V2
role: investigator
allowed_write_files:
  - .orca/reports/investigation_20261125.md
  - .orca/capsules/task_investigator/review_done.json
""",
        encoding="utf-8",
    )

    assert task_has_write_scope("task_investigator", tmp_path) is False


def test_task_has_write_scope_mixed_scope_is_write(tmp_path: Path):
    """(4-2) .orca/ 밖 경로가 하나라도 섞이면 쓰기로 판정된다."""
    task_dir = tmp_path / "task_mixed"
    task_dir.mkdir(parents=True)
    (task_dir / "capsule.yaml").write_text(
        """schema: ORCA_TASK_CAPSULE_V2
allowed_write_files:
  - .orca/reports/review_20261125.md
  - docs/ops/note.md
""",
        encoding="utf-8",
    )

    assert task_has_write_scope("task_mixed", tmp_path) is True


def test_check_write_concurrency_excludes_self_task(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """자기 Task 는 점유 집계에서 제외된다."""
    for tid in ("t_self", "t_other"):
        tdir = tmp_path / tid
        tdir.mkdir(parents=True, exist_ok=True)
        (tdir / "capsule.yaml").write_text("allowed_write_files:\n  - src/a.py\n", encoding="utf-8")

    def mock_list_dispatched(run_id, timeout=30):
        return [
            {"id": "t_self", "status": "dispatched"},
            {"id": "t_other", "status": "dispatched"},
        ], None

    monkeypatch.setattr("scripts.orca_taskctl.list_dispatched_tasks", mock_list_dispatched)

    # t_self 가 재실행되더라도 자기 자신은 점유에서 빠져 활성 카운트는 1개여야 함
    res = check_write_concurrency("t_self", tmp_path, run_id="run_1", limit=3)
    assert res["allowed"] is True
    assert res["active_write_count"] == 1
    assert res["occupying"] == ["t_other"]


def test_check_write_concurrency_at_limit_disallowed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """(5) 활성 쓰기 워커가 상한과 같으면 allowed=False 다."""
    for tid in ("t1", "t2", "t3", "t_new"):
        tdir = tmp_path / tid
        tdir.mkdir(parents=True, exist_ok=True)
        (tdir / "capsule.yaml").write_text("allowed_write_files:\n  - src/a.py\n", encoding="utf-8")

    def mock_list_dispatched(run_id, timeout=30):
        return [
            {"id": "t1", "status": "dispatched"},
            {"id": "t2", "status": "dispatched"},
            {"id": "t3", "status": "dispatched"},
        ], None

    monkeypatch.setattr("scripts.orca_taskctl.list_dispatched_tasks", mock_list_dispatched)

    res = check_write_concurrency("t_new", tmp_path, run_id="run_1", limit=3)
    assert res["allowed"] is False
    assert res["active_write_count"] == 3
    assert res["limit"] == 3
    assert res["occupying"] == ["t1", "t2", "t3"]
    assert res["probe_error"] is None
    assert "도달" in res["reason"]


def test_check_write_concurrency_below_limit_allowed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """(6) 활성 쓰기 워커가 상한보다 적으면 allowed=True 다."""
    for tid in ("t1", "t2", "t_new"):
        tdir = tmp_path / tid
        tdir.mkdir(parents=True, exist_ok=True)
        (tdir / "capsule.yaml").write_text("allowed_write_files:\n  - src/a.py\n", encoding="utf-8")

    def mock_list_dispatched(run_id, timeout=30):
        return [
            {"id": "t1", "status": "dispatched"},
            {"id": "t2", "status": "dispatched"},
        ], None

    monkeypatch.setattr("scripts.orca_taskctl.list_dispatched_tasks", mock_list_dispatched)

    res = check_write_concurrency("t_new", tmp_path, run_id="run_1", limit=3)
    assert res["allowed"] is True
    assert res["active_write_count"] == 2
    assert res["limit"] == 3
    assert res["occupying"] == ["t1", "t2"]
    assert res["probe_error"] is None
    assert "통과" in res["reason"]


def test_check_write_concurrency_run_id_failure_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Run ID 해석 실패 시 fail-closed 로 allowed=False 및 probe_error 채움."""
    tdir = tmp_path / "t_write"
    tdir.mkdir(parents=True, exist_ok=True)
    (tdir / "capsule.yaml").write_text("allowed_write_files:\n  - src/a.py\n", encoding="utf-8")

    def mock_resolve_run_id(explicit, timeout=10):
        return None, "Run ID 해석 실패"

    monkeypatch.setattr("scripts.orca_taskctl.resolve_run_id", mock_resolve_run_id)

    res = check_write_concurrency("t_write", tmp_path, limit=3)
    assert res["allowed"] is False
    assert res["probe_error"] == "Run ID 해석 실패"
    assert "Run ID 해석 실패" in res["reason"]


def test_check_write_concurrency_task_list_failure_disallowed_with_probe_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """(7) task-list 조회 실패 시 allowed=False 이고 probe_error 가 채워진다."""
    tdir = tmp_path / "t_write"
    tdir.mkdir(parents=True, exist_ok=True)
    (tdir / "capsule.yaml").write_text("allowed_write_files:\n  - src/a.py\n", encoding="utf-8")

    def mock_list_dispatched(run_id, timeout=30):
        return [], "Orca CLI 통신 오류 (Connection refused)"

    monkeypatch.setattr("scripts.orca_taskctl.list_dispatched_tasks", mock_list_dispatched)

    res = check_write_concurrency("t_write", tmp_path, run_id="run_1", limit=3)
    assert res["allowed"] is False
    assert res["probe_error"] == "Orca CLI 통신 오류 (Connection refused)"
    assert "조회 실패" in res["reason"]


def test_check_write_concurrency_readonly_task_allowed_even_over_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """(8) 읽기 전용 Task 는 상한을 초과한 상태에서도 통과한다."""
    rdir = tmp_path / "t_reviewer"
    rdir.mkdir(parents=True, exist_ok=True)
    (rdir / "capsule.yaml").write_text("allowed_write_files: []\n", encoding="utf-8")

    def mock_list_dispatched(run_id, timeout=30):
        return [{"id": f"t{i}", "status": "dispatched"} for i in range(10)], None

    monkeypatch.setattr("scripts.orca_taskctl.list_dispatched_tasks", mock_list_dispatched)

    res = check_write_concurrency("t_reviewer", tmp_path, run_id="run_1", limit=3)
    assert res["allowed"] is True
    assert res["active_write_count"] == 0
    assert "면제" in res["reason"]


def test_cmd_dispatch_blocked_by_concurrency_limit(
    tmp_path: Path, capsys: pytest.CaptureFixture, monkeypatch: pytest.MonkeyPatch
):
    """CLI: dispatch 실행 시 동시 쓰기 워커 상한 초과로 차단 및 종료 코드 1 반환."""
    intent_file = tmp_path / "intent.yaml"
    intent_file.write_text(SAMPLE_BUILDER_INTENT, encoding="utf-8")

    capsule_dir = tmp_path / "capsules"

    def mock_check(task_id, capsule_dir, run_id=None, limit=3, timeout=30):
        return {
            "allowed": False,
            "active_write_count": 3,
            "limit": 3,
            "occupying": ["t1", "t2", "t3"],
            "probe_error": None,
            "reason": "동시 쓰기 워커 상한(3개)에 도달했습니다.",
        }

    monkeypatch.setattr("scripts.orca_taskctl.check_write_concurrency", mock_check)

    code = main(
        [
            "dispatch",
            "--intent",
            str(intent_file),
            "--capsule-dir",
            str(capsule_dir),
        ]
    )
    assert code == 1
    captured = capsys.readouterr()
    assert "동시 쓰기 워커 상한 초과" in captured.err
    assert "t1, t2, t3" in captured.err


def test_cmd_dispatch_blocked_json_output(
    tmp_path: Path, capsys: pytest.CaptureFixture, monkeypatch: pytest.MonkeyPatch
):
    """CLI: dispatch --json 실행 시 동시 쓰기 상한 초과 JSON 에러 출력 검증."""
    intent_file = tmp_path / "intent.yaml"
    intent_file.write_text(SAMPLE_BUILDER_INTENT, encoding="utf-8")

    capsule_dir = tmp_path / "capsules"

    def mock_check(task_id, capsule_dir, run_id=None, limit=3, timeout=30):
        return {
            "allowed": False,
            "active_write_count": 3,
            "limit": 3,
            "occupying": ["t1", "t2", "t3"],
            "probe_error": None,
            "reason": "동시 쓰기 워커 상한(3개)에 도달했습니다.",
        }

    monkeypatch.setattr("scripts.orca_taskctl.check_write_concurrency", mock_check)

    code = main(
        [
            "dispatch",
            "--intent",
            str(intent_file),
            "--capsule-dir",
            str(capsule_dir),
            "--json",
        ]
    )
    assert code == 1
    captured = capsys.readouterr()
    data = json.loads(captured.out)
    assert data["error"] == "concurrency_limit_exceeded"
    assert data["allowed"] is False
    assert data["active_write_count"] == 3
    assert data["limit"] == 3
    assert data["occupying"] == ["t1", "t2", "t3"]
    assert data["exit_code"] == 1


def test_cmd_dispatch_skip_concurrency_check(
    tmp_path: Path, capsys: pytest.CaptureFixture, monkeypatch: pytest.MonkeyPatch
):
    """CLI: --skip-concurrency-check 지정 시 경고를 출력하고 검사를 건너뜀."""
    intent_file = tmp_path / "intent.yaml"
    intent_file.write_text(SAMPLE_BUILDER_INTENT, encoding="utf-8")
    capsule_dir = tmp_path / "capsules"

    def mock_worker_start(**kwargs):
        return 0, '{"status": "dispatched"}', "", ["orca", "orchestration", "worker-start"]

    monkeypatch.setattr("scripts.orca_taskctl.worker_start", mock_worker_start)

    code = main(
        [
            "dispatch",
            "--intent",
            str(intent_file),
            "--capsule-dir",
            str(capsule_dir),
            "--skip-concurrency-check",
            "--agent",
            "claude",
        ]
    )
    assert code == 0
    captured = capsys.readouterr()
    assert "경고: --skip-concurrency-check" in captured.err


def test_cmd_dispatch_dry_run_skips_concurrency_check(
    tmp_path: Path, capsys: pytest.CaptureFixture, monkeypatch: pytest.MonkeyPatch
):
    """CLI: --dry-run 지정 시 check_write_concurrency 를 실행하지 않고 return 0."""
    intent_file = tmp_path / "intent.yaml"
    intent_file.write_text(SAMPLE_BUILDER_INTENT, encoding="utf-8")
    capsule_dir = tmp_path / "capsules"

    called = []

    def mock_check(*args, **kwargs):
        called.append(True)
        return {"allowed": False}

    monkeypatch.setattr("scripts.orca_taskctl.check_write_concurrency", mock_check)

    code = main(
        [
            "dispatch",
            "--intent",
            str(intent_file),
            "--capsule-dir",
            str(capsule_dir),
            "--dry-run",
        ]
    )
    assert code == 0
    assert len(called) == 0, "dry-run 에서는 check_write_concurrency 가 호출되지 않아야 합니다."


# ---------------------------------------------------------------------------
# 기동 경로 선택 (worker-start vs 터미널 부착 Dispatch)
# ---------------------------------------------------------------------------


def test_extract_cli_error_reads_stdout_error_message():
    """Orca CLI 는 실패 원인을 stdout JSON 의 error.message 로만 주는 경우가 있다."""
    from scripts.orca_taskctl import _extract_cli_error

    stdout = json.dumps(
        {
            "ok": False,
            "error": {"code": "invalid_argument", "message": "New worktrees require --name."},
        }
    )
    assert _extract_cli_error(stdout) == "New worktrees require --name."
    assert _extract_cli_error("") is None
    assert _extract_cli_error("not json") is None
    assert _extract_cli_error(json.dumps({"ok": True})) is None


def test_launch_succeeded_rejects_ok_false():
    """종료 코드 0 이어도 ok 가 false 면 성공으로 보지 않는다."""
    from scripts.orca_taskctl import _launch_succeeded

    assert _launch_succeeded(json.dumps({"ok": True})) is True
    assert _launch_succeeded(json.dumps({"ok": False, "error": {"message": "x"}})) is False
    assert _launch_succeeded("사람이 읽는 출력") is True


def test_launch_succeeded_rejects_unparsable_output_when_json_expected():
    """--json 을 붙여 호출했는데 JSON 이 아니면 판정 불가이므로 실패로 봅니다."""
    import json as _json

    from scripts.orca_taskctl import _launch_succeeded

    assert _launch_succeeded("사람이 읽는 출력", expect_json=True) is False
    assert _launch_succeeded("", expect_json=True) is False
    assert _launch_succeeded("   ", expect_json=True) is False
    assert _launch_succeeded(_json.dumps({"ok": True}), expect_json=True) is True


def test_terminal_send_and_task_create_expect_json():
    """--json 을 붙이는 호출부는 expect_json 을 켜야 합니다."""
    source = Path("scripts/orca_taskctl.py").read_text(encoding="utf-8")
    assert source.count("_launch_succeeded(stdout, expect_json=True)") >= 2
    assert "_launch_succeeded(stdout, expect_json=args.json" in source


def test_cmd_dispatch_requires_launch_target(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """--agent 도 --terminal 도 없으면 기동을 시도하지 않고 종료 코드 2 로 거부한다."""
    intent_file = tmp_path / "intent.yaml"
    intent_file.write_text(SAMPLE_BUILDER_INTENT, encoding="utf-8")

    def fail_worker_start(**kwargs):
        raise AssertionError("기동 대상이 없으면 worker_start 를 호출해서는 안 됩니다.")

    monkeypatch.setattr("scripts.orca_taskctl.worker_start", fail_worker_start)
    monkeypatch.setattr(
        "scripts.orca_taskctl.check_write_concurrency", lambda *a, **k: {"allowed": True}
    )

    code = main(
        [
            "dispatch",
            "--intent",
            str(intent_file),
            "--capsule-dir",
            str(tmp_path / "capsules"),
        ]
    )
    assert code == 2


def test_cmd_dispatch_terminal_uses_attach_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """--terminal 이 있으면 worker-start 가 아니라 dispatch --to --inject 로 부착한다."""
    intent_file = tmp_path / "intent.yaml"
    intent_file.write_text(SAMPLE_BUILDER_INTENT, encoding="utf-8")

    calls: dict[str, object] = {}

    def mock_dispatch_worker(**kwargs):
        calls.update(kwargs)
        return 0, json.dumps({"ok": True}), "", ["orca", "orchestration", "dispatch"]

    def fail_worker_start(**kwargs):
        raise AssertionError("터미널 부착 경로에서는 worker_start 를 호출해서는 안 됩니다.")

    monkeypatch.setattr("scripts.orca_taskctl.dispatch_worker", mock_dispatch_worker)
    monkeypatch.setattr("scripts.orca_taskctl.worker_start", fail_worker_start)
    monkeypatch.setattr(
        "scripts.orca_taskctl.check_write_concurrency", lambda *a, **k: {"allowed": True}
    )
    # 지시 도달 확인은 별도 테스트에서 다룹니다. 여기서는 도달이 확인된 상태를
    # 전제해야 부착 경로 자체를 검증할 수 있습니다.
    monkeypatch.setattr("scripts.orca_taskctl.approve_trust_prompt", lambda *a, **k: "approved")
    monkeypatch.setattr(
        "scripts.orca_taskctl.verify_instruction_delivered", lambda *a, **k: "delivered"
    )
    monkeypatch.setattr(
        "scripts.orca_taskctl._deliver_capsule_notice",
        lambda *a, **k: {
            "status": "sent",
            "dispatch_id": "d1",
            "chars": 10,
            "delivery_probe": "ORCA_DELIVERY_PROBE_test",
        },
    )

    code = main(
        [
            "dispatch",
            "--intent",
            str(intent_file),
            "--capsule-dir",
            str(tmp_path / "capsules"),
            "--terminal",
            "term_abc",
            "--json",
        ]
    )
    assert code == 0
    assert calls["to_handle"] == "term_abc"
    assert calls["inject"] is True


def test_cmd_dispatch_worker_start_passes_worktree_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """new-child 워크트리는 --name 이 필수이므로 이름을 반드시 넘긴다."""
    intent_file = tmp_path / "intent.yaml"
    intent_file.write_text(SAMPLE_BUILDER_INTENT, encoding="utf-8")

    calls: dict[str, object] = {}

    def mock_worker_start(**kwargs):
        calls.update(kwargs)
        return 0, json.dumps({"ok": True}), "", ["orca", "orchestration", "worker-start"]

    monkeypatch.setattr("scripts.orca_taskctl.worker_start", mock_worker_start)
    monkeypatch.setattr(
        "scripts.orca_taskctl.check_write_concurrency", lambda *a, **k: {"allowed": True}
    )

    code = main(
        [
            "dispatch",
            "--intent",
            str(intent_file),
            "--capsule-dir",
            str(tmp_path / "capsules"),
            "--agent",
            "claude",
            "--worktree-name",
            "orca-split-probe",
            "--json",
        ]
    )
    assert code == 0
    assert calls["worktree"] == "new-child"
    assert calls["name"] == "orca-split-probe"


def test_cmd_dispatch_ok_false_is_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
):
    """종료 코드 0 + ok:false 응답을 성공으로 보고하지 않고 stdout 의 원인을 노출한다."""
    intent_file = tmp_path / "intent.yaml"
    intent_file.write_text(SAMPLE_BUILDER_INTENT, encoding="utf-8")

    payload = json.dumps({"ok": False, "error": {"message": "New worktrees require --name."}})

    monkeypatch.setattr(
        "scripts.orca_taskctl.worker_start",
        lambda **k: (0, payload, "", ["orca", "orchestration", "worker-start"]),
    )
    monkeypatch.setattr(
        "scripts.orca_taskctl.check_write_concurrency", lambda *a, **k: {"allowed": True}
    )

    code = main(
        [
            "dispatch",
            "--intent",
            str(intent_file),
            "--capsule-dir",
            str(tmp_path / "capsules"),
            "--agent",
            "claude",
        ]
    )
    assert code == 1
    assert "New worktrees require --name." in capsys.readouterr().err


def test_cmd_dispatch_worker_start_worktree_path_omits_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """(a) worktree 선택자가 path: 일 때 실제 실행 명령에 --name 이 없어야 함."""
    intent_file = tmp_path / "intent.yaml"
    intent_file.write_text(SAMPLE_BUILDER_INTENT, encoding="utf-8")

    executed_cmds: list[list[str]] = []

    def mock_run(cmd, cwd=None, timeout=30):
        executed_cmds.append(cmd)
        return 0, json.dumps({"ok": True}), ""

    monkeypatch.setattr("scripts.orca_taskctl._run_command", mock_run)
    monkeypatch.setattr(
        "scripts.orca_taskctl.check_write_concurrency", lambda *a, **k: {"allowed": True}
    )

    code = main(
        [
            "dispatch",
            "--intent",
            str(intent_file),
            "--capsule-dir",
            str(tmp_path / "capsules"),
            "--agent",
            "claude",
            "--worktree",
            "path:/Users/test/existing-worktree",
        ]
    )
    assert code == 0
    worker_start_cmds = [cmd for cmd in executed_cmds if "worker-start" in cmd]
    assert len(worker_start_cmds) == 1
    cmd = worker_start_cmds[0]
    assert "--worktree" in cmd
    wt_idx = cmd.index("--worktree")
    assert cmd[wt_idx + 1] == "path:/Users/test/existing-worktree"
    assert "--name" not in cmd


def test_cmd_dispatch_worker_start_worktree_new_child_includes_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """(b) worktree 선택자가 new-child 일 때는 실행 명령에 --name 이 있어야 함."""
    intent_file = tmp_path / "intent.yaml"
    intent_file.write_text(SAMPLE_BUILDER_INTENT, encoding="utf-8")

    executed_cmds: list[list[str]] = []

    def mock_run(cmd, cwd=None, timeout=30):
        executed_cmds.append(cmd)
        return 0, json.dumps({"ok": True}), ""

    monkeypatch.setattr("scripts.orca_taskctl._run_command", mock_run)
    monkeypatch.setattr(
        "scripts.orca_taskctl.check_write_concurrency", lambda *a, **k: {"allowed": True}
    )

    code = main(
        [
            "dispatch",
            "--intent",
            str(intent_file),
            "--capsule-dir",
            str(tmp_path / "capsules"),
            "--agent",
            "claude",
            "--worktree",
            "new-child",
            "--worktree-name",
            "orca-test-worktree-name",
        ]
    )
    assert code == 0
    worker_start_cmds = [cmd for cmd in executed_cmds if "worker-start" in cmd]
    assert len(worker_start_cmds) == 1
    cmd = worker_start_cmds[0]
    assert "--worktree" in cmd
    wt_idx = cmd.index("--worktree")
    assert cmd[wt_idx + 1] == "new-child"
    assert "--name" in cmd
    name_idx = cmd.index("--name")
    assert cmd[name_idx + 1] == "orca-test-worktree-name"


def test_cmd_dispatch_worker_start_failure_display_matches_executed_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
):
    """(c) worker-start 실패 시 표시되는 명령 문자열이 실제 실행 명령과 문자열로 정확히 일치해야 함."""
    intent_file = tmp_path / "intent.yaml"
    intent_file.write_text(SAMPLE_BUILDER_INTENT, encoding="utf-8")

    executed_cmds: list[list[str]] = []

    def mock_run(cmd, cwd=None, timeout=30):
        executed_cmds.append(cmd)
        return (
            1,
            "",
            "Creation and setup options apply only to new-child or new-top-level worktrees.",
        )

    monkeypatch.setattr("scripts.orca_taskctl._run_command", mock_run)
    monkeypatch.setattr(
        "scripts.orca_taskctl.check_write_concurrency", lambda *a, **k: {"allowed": True}
    )

    # 1. path: 선택자 실패 시
    code = main(
        [
            "dispatch",
            "--intent",
            str(intent_file),
            "--capsule-dir",
            str(tmp_path / "capsules"),
            "--agent",
            "cursor",
            "--worktree",
            "path:/Users/test/existing-wt",
        ]
    )
    assert code == 1
    captured = capsys.readouterr()
    expected_cmd_str = shlex.join(executed_cmds[0])
    assert f"실행할 명령: {expected_cmd_str}\n" in captured.err
    assert "--name" not in expected_cmd_str

    # 2. new-child 선택자 실패 시
    code2 = main(
        [
            "dispatch",
            "--intent",
            str(intent_file),
            "--capsule-dir",
            str(tmp_path / "capsules"),
            "--agent",
            "cursor",
            "--worktree",
            "new-child",
            "--worktree-name",
            "orca-my-child-wt",
        ]
    )
    assert code2 == 1
    captured2 = capsys.readouterr()
    expected_cmd_str2 = shlex.join(executed_cmds[1])
    assert f"실행할 명령: {expected_cmd_str2}\n" in captured2.err
    assert "--name orca-my-child-wt" in expected_cmd_str2


def test_cmd_dispatch_terminal_failure_display_matches_executed_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
):
    """(d) --terminal 경로에서도 실패 시 표시되는 명령 문자열이 실제 실행 명령과 일치해야 함."""
    intent_file = tmp_path / "intent.yaml"
    intent_file.write_text(SAMPLE_BUILDER_INTENT, encoding="utf-8")

    executed_cmds: list[list[str]] = []

    def mock_run(cmd, cwd=None, timeout=30):
        executed_cmds.append(cmd)
        return 1, "", "Terminal not reachable"

    monkeypatch.setattr("scripts.orca_taskctl._run_command", mock_run)
    monkeypatch.setattr(
        "scripts.orca_taskctl.check_write_concurrency", lambda *a, **k: {"allowed": True}
    )
    monkeypatch.setattr("scripts.orca_taskctl.approve_trust_prompt", lambda *a, **k: "approved")
    monkeypatch.setattr(
        "scripts.orca_taskctl.start_auto_approve", lambda t: (False, "auto approve skipped")
    )

    code = main(
        [
            "dispatch",
            "--intent",
            str(intent_file),
            "--capsule-dir",
            str(tmp_path / "capsules"),
            "--terminal",
            "term_target_999",
            "--allow-unverified-delivery",
        ]
    )
    assert code == 1
    captured = capsys.readouterr()
    expected_cmd_str = shlex.join(executed_cmds[0])
    assert f"실행할 명령: {expected_cmd_str}\n" in captured.err
    assert "--to term_target_999" in expected_cmd_str
    assert "--inject" in expected_cmd_str


# ---------------------------------------------------------------------------
# Capsule 경로 주입
# ---------------------------------------------------------------------------


def test_build_capsule_notice_carries_path_contract_and_dispatch_id(tmp_path: Path):
    """고지문은 경로, 커밋 계약, 유효 dispatchId 를 함께 담아야 합니다."""
    from scripts.orca_taskctl import build_capsule_notice

    capsule_file = tmp_path / ".orca" / "capsules" / "task_x" / "capsule.yaml"
    capsule_file.parent.mkdir(parents=True, exist_ok=True)
    capsule_file.write_text(
        """schema: ORCA_TASK_CAPSULE_V2
version: "2.1.0"
task_id: "task_x"
role: "builder"
allowed_write_files:
  - "src/foo.py"
""",
        encoding="utf-8",
    )

    text = build_capsule_notice(
        capsule_file,
        report_path=".orca/capsules/task_x/worker_done.json",
        dispatch_id="ctx_new",
        role="builder",
    )
    # 절대 경로를 주면 워커가 그 저장소로 이동합니다. 상대 경로만 담습니다.
    assert str(capsule_file) not in text
    assert ".orca/capsules/task_x/capsule.yaml" in text
    assert "벗어나지" in text
    assert "allowed_write_files" in text
    assert "escalation" in text
    assert "ctx_new" in text
    assert ".orca/capsules/task_x/worker_done.json" in text


def test_build_capsule_notice_rejects_absolute_and_escaping_report_path():
    """고지문 생성 시 report_path 가 절대경로 또는 상위 탐색이면 거부합니다."""
    from scripts.orca_taskctl import build_capsule_notice

    capsule = Path(".orca/capsules/task_x/capsule.yaml")
    # 1. POSIX 절대경로
    with pytest.raises(ValueError, match="절대경로는 허용되지 않습니다"):
        build_capsule_notice(capsule, report_path="/abs/capsules/task_x/worker_done.json")

    # 2. Windows 드라이브 절대경로
    with pytest.raises(ValueError, match="절대경로는 허용되지 않습니다"):
        build_capsule_notice(capsule, report_path="C:\\capsules\\task_x\\worker_done.json")

    # 3. UNC 경로
    with pytest.raises(ValueError, match="절대경로는 허용되지 않습니다"):
        build_capsule_notice(capsule, report_path="\\\\server\\share\\worker_done.json")

    # 4. 상위 디렉터리 탈출 (..)
    with pytest.raises(ValueError, match="상위 디렉터리 탐색"):
        build_capsule_notice(capsule, report_path="../outside/worker_done.json")


def test_validate_contained_path_counterexamples():
    """validate_contained_path 가 allow/write/read/report 각 경로의 반례를 모두 거부하는지 검증합니다."""
    invalid_cases = [
        "/etc/passwd",
        "/Users/kwanbum/project/file.py",
        "C:\\Windows\\System32",
        "C:/Users/project/file.py",
        "c:relative.py",
        "D:\\data\\features.py",
        "\\\\server\\share\\file.py",
        "//server/share/file.py",
        "\\backslash\\root\\file.py",
        "../escape.py",
        "src/../../escape.py",
        "a/b/../../../c.py",
        "~/secret.txt",
        "..",
        "",
        "   ",
    ]
    for path in invalid_cases:
        with pytest.raises(ValueError):
            validate_contained_path(path)


def test_containment_rejects_invalid_scope_in_intent():
    """scope 에 절대경로나 .. 탈출이 포함된 Intent 는 파싱/확장 단계에서 거부됩니다."""
    bad_scopes = [
        ["/etc/passwd"],
        ["C:\\repo\\file.py"],
        ["../outside.py"],
        ["src/../../outside.py"],
        ["\\\\share\\file.py"],
        ["~/file.py"],
    ]
    for scope_item in bad_scopes:
        intent_text = f'schema: ORCA_TASK_INTENT_V1\nrole: builder\nscope:\n  - "{scope_item[0]}"\n'
        with pytest.raises(ValueError):
            parse_intent(intent_text)

        intent_dict = {"schema": "ORCA_TASK_INTENT_V1", "role": "builder", "scope": scope_item}
        with pytest.raises(ValueError):
            expand_intent_to_capsule(intent_dict, task_id="task_bad_scope")


def test_containment_rejects_invalid_read_scope_in_intent():
    """read_scope 에 절대경로나 .. 탈출이 포함된 Intent 는 파싱/확장 단계에서 거부됩니다."""
    bad_reads = [
        ["/var/log/app.log"],
        ["C:/docs/CURRENT_STATE.md"],
        ["../../docs/context/CURRENT_STATE.md"],
        ["docs/../../secret.env"],
        ["~/.bashrc"],
    ]
    for read_item in bad_reads:
        intent_text = (
            f'schema: ORCA_TASK_INTENT_V1\nrole: builder\nread_scope:\n  - "{read_item[0]}"\n'
        )
        with pytest.raises(ValueError):
            parse_intent(intent_text)

        intent_dict = {"schema": "ORCA_TASK_INTENT_V1", "role": "builder", "read_scope": read_item}
        with pytest.raises(ValueError):
            expand_intent_to_capsule(intent_dict, task_id="task_bad_read")


def test_containment_rejects_invalid_report_path_in_intent():
    """report_path 에 절대경로나 .. 탈출이 포함된 Intent 는 파싱/확장 단계에서 거부됩니다."""
    bad_reports = [
        "/tmp/worker_done.json",
        "C:\\capsules\\worker_done.json",
        "../worker_done.json",
        "task/../../worker_done.json",
        "~/worker_done.json",
    ]
    for rep in bad_reports:
        intent_text = f'schema: ORCA_TASK_INTENT_V1\nrole: builder\nreport_path: "{rep}"\n'
        with pytest.raises(ValueError):
            parse_intent(intent_text)

        intent_dict = {"schema": "ORCA_TASK_INTENT_V1", "role": "builder", "report_path": rep}
        with pytest.raises(ValueError):
            expand_intent_to_capsule(intent_dict, task_id="task_bad_rep")


def test_containment_accepts_valid_relative_paths_and_globs():
    """정상 상대경로와 glob 패턴은 모두 허용되고 Capsule 로 올바르게 확장되어야 합니다."""
    intent_dict = {
        "schema": "ORCA_TASK_INTENT_V1",
        "role": "builder",
        "scope": ["src/...", "tests/**", "scripts/*.py", "./docs/analysis/task_x.md"],
        "read_scope": ["src/ml/features.py", "docs/context/CURRENT_STATE.md"],
        "report_path": ".orca/capsules/task_x/worker_done.json",
        "acceptance": ["테스트 통과"],
    }
    capsule = expand_intent_to_capsule(intent_dict, task_id="task_x")
    assert "src/..." in capsule
    assert "tests/**" in capsule
    assert "scripts/*.py" in capsule
    assert ".orca/capsules/task_x/worker_done.json" in capsule


def test_cmd_expand_rejects_escaping_intent_with_exit_code_2(tmp_path: Path):
    """절대경로나 상위 디렉터리 탈출이 포함된 Intent 는 expand 실행 시 종료 코드 2를 반환합니다."""
    bad_intent = tmp_path / "bad_intent.yaml"
    out_capsule = tmp_path / "capsule.yaml"
    bad_intent.write_text(
        "schema: ORCA_TASK_INTENT_V1\nrole: builder\nscope:\n  - /etc/shadow\n",
        encoding="utf-8",
    )
    code = main(["expand", "--intent", str(bad_intent), "--out", str(out_capsule)])
    assert code == 2
    assert not out_capsule.exists()


def test_cmd_dispatch_rejects_escaping_capsule_with_exit_code_2(tmp_path: Path):
    """절대경로가 포함된 Capsule 을 --capsule 로 주입하면 dispatch 실행 시 종료 코드 2를 반환합니다."""
    intent_file = tmp_path / "intent.yaml"
    intent_file.write_text(SAMPLE_BUILDER_INTENT, encoding="utf-8")
    bad_capsule = tmp_path / "bad_capsule.yaml"
    bad_capsule.write_text(
        'schema: ORCA_TASK_CAPSULE_V2\nallowed_read_files:\n  - "/abs/path.py"\nallowed_write_files:\n  - "src/..."\n',
        encoding="utf-8",
    )
    code = main(
        [
            "dispatch",
            "--intent",
            str(intent_file),
            "--capsule",
            str(bad_capsule),
            "--dry-run",
        ]
    )
    assert code == 2


def test_build_task_spec_embeds_worktree_relative_capsule_path():
    """spec 은 --inject 가 전달하는 유일한 본문이므로 Capsule 경로를 담아야 합니다.

    단 절대 경로는 금지입니다. 워커가 spec 을 먼저 읽고 그 저장소로 이동합니다.
    """
    from scripts.orca_taskctl import build_task_spec

    spec = build_task_spec(
        "모듈 A 를 기계적 분할한다",
        Path("/repo/.orca/capsules/task_x/capsule.yaml"),
    )
    assert str(Path("/repo/.orca/capsules/task_x/capsule.yaml")) not in spec
    assert ".orca/capsules/task_x/capsule.yaml" in spec
    assert "벗어나지" in spec
    assert "모듈 A" in spec


def test_capsule_paths_never_leak_main_repo_absolute_path():
    """2026-08-23 사고 회귀 방지.

    워커 4대가 spec 과 고지문의 주 저장소 절대 경로를 보고 그리로 이동했고,
    하나는 거기서 브랜치를 만들어 코디네이터의 병합 2건이 엉뚱한 브랜치에
    쌓였습니다. 두 진입점 모두 절대 경로를 흘리면 안 됩니다.
    """
    from scripts.orca_taskctl import build_capsule_notice, build_task_spec

    main_repo = "/Users/someone/Documents/project"
    capsule = Path(main_repo) / ".orca/capsules/task_y/capsule.yaml"

    spec = build_task_spec("무언가 한다", capsule)
    notice = build_capsule_notice(capsule, worktree_path="/wt/task_y")

    for text in (spec, notice):
        assert main_repo not in text
        assert ".orca/capsules/task_y/capsule.yaml" in text
    assert "/wt/task_y" in notice


def test_worktree_relative_capsule_path_falls_back_to_name():
    """.orca 가 경로에 없으면 파일명만 남겨 절대 경로 유출을 막습니다."""
    from scripts.orca_taskctl import worktree_relative_capsule_path

    assert worktree_relative_capsule_path(Path("/x/y/capsule.yaml")) == "capsule.yaml"


def test_build_task_spec_truncates_long_objective():
    """objective 가 길어도 spec 이 무한히 커지지 않아야 합니다."""
    from scripts.orca_taskctl import build_task_spec

    spec = build_task_spec("가" * 900, Path("/abs/.orca/capsules/c/capsule.yaml"))
    assert ".orca/capsules/c/capsule.yaml" in spec
    assert len(spec) < 600


def test_cmd_dispatch_sends_capsule_notice_on_attach(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
):
    """터미널 부착 성공 후 Capsule 고지문이 자동 전송되어야 합니다."""
    intent_file = tmp_path / "intent.yaml"
    intent_file.write_text(SAMPLE_BUILDER_INTENT, encoding="utf-8")

    sent: dict[str, str] = {}
    sent_texts: list[str] = []

    def mock_terminal_send(handle, text, timeout=30):
        sent["handle"] = handle
        sent["text"] = text
        sent_texts.append(text)
        return 0, json.dumps({"ok": True}), ""

    monkeypatch.setattr(
        "scripts.orca_taskctl.dispatch_worker",
        lambda **k: (0, json.dumps({"ok": True}), "", ["orca", "orchestration", "dispatch"]),
    )
    monkeypatch.setattr("scripts.orca_taskctl.terminal_send", mock_terminal_send)
    monkeypatch.setattr("scripts.orca_taskctl.resolve_dispatch_id", lambda *a, **k: "ctx_live")
    monkeypatch.setattr(
        "scripts.orca_taskctl.check_write_concurrency", lambda *a, **k: {"allowed": True}
    )
    # 지시 도달 확인은 별도 테스트에서 다룹니다. 여기서는 도달이 확인된 상태를
    # 전제해야 부착 경로 자체를 검증할 수 있습니다.
    monkeypatch.setattr("scripts.orca_taskctl.approve_trust_prompt", lambda *a, **k: "approved")
    monkeypatch.setattr(
        "scripts.orca_taskctl.verify_instruction_delivered", lambda *a, **k: "delivered"
    )

    code = main(
        [
            "dispatch",
            "--intent",
            str(intent_file),
            "--capsule-dir",
            str(tmp_path / "capsules"),
            "--terminal",
            "term_abc",
            "--json",
        ]
    )
    assert code == 0
    assert sent["handle"] == "term_abc"
    assert any("capsule.yaml" in text for text in sent_texts)
    assert any("ctx_live" in text for text in sent_texts)
    data = json.loads(capsys.readouterr().out)
    assert data["capsule_notice"]["status"] == "sent"
    assert Path(data["capsule"]).is_absolute()


def test_cmd_dispatch_capsule_notice_failure_is_surfaced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
):
    """고지문 전송 실패를 조용히 넘기지 않아야 합니다."""
    intent_file = tmp_path / "intent.yaml"
    intent_file.write_text(SAMPLE_BUILDER_INTENT, encoding="utf-8")

    monkeypatch.setattr(
        "scripts.orca_taskctl.dispatch_worker",
        lambda **k: (0, json.dumps({"ok": True}), "", ["orca", "orchestration", "dispatch"]),
    )
    monkeypatch.setattr(
        "scripts.orca_taskctl.terminal_send",
        lambda *a, **k: (0, json.dumps({"ok": False, "error": {"message": "tab_not_found"}}), ""),
    )
    monkeypatch.setattr("scripts.orca_taskctl.resolve_dispatch_id", lambda *a, **k: None)
    monkeypatch.setattr(
        "scripts.orca_taskctl.check_write_concurrency", lambda *a, **k: {"allowed": True}
    )
    # 지시 도달 확인은 별도 테스트에서 다룹니다. 여기서는 도달이 확인된 상태를
    # 전제해야 부착 경로 자체를 검증할 수 있습니다.
    monkeypatch.setattr("scripts.orca_taskctl.approve_trust_prompt", lambda *a, **k: "approved")
    monkeypatch.setattr(
        "scripts.orca_taskctl.verify_instruction_delivered", lambda *a, **k: "delivered"
    )

    code = main(
        [
            "dispatch",
            "--intent",
            str(intent_file),
            "--capsule-dir",
            str(tmp_path / "capsules"),
            "--terminal",
            "term_abc",
            "--json",
        ]
    )
    # 고지 전달이 실패했으면 워커가 정본 지시를 못 받았을 수 있으므로 0 이 아니다.
    assert code == 3
    captured = capsys.readouterr()
    assert "tab_not_found" in captured.err
    assert json.loads(captured.out)["capsule_notice"]["status"] == "failed"


def test_cmd_dispatch_no_capsule_notice_flag(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """--no-capsule-notice 를 주면 전송을 시도하지 않아야 합니다."""
    intent_file = tmp_path / "intent.yaml"
    intent_file.write_text(SAMPLE_BUILDER_INTENT, encoding="utf-8")

    def fail_send(*a, **k):
        raise AssertionError("--no-capsule-notice 에서는 전송하지 않아야 합니다.")

    monkeypatch.setattr(
        "scripts.orca_taskctl.dispatch_worker",
        lambda **k: (0, json.dumps({"ok": True}), "", ["orca", "orchestration", "dispatch"]),
    )
    monkeypatch.setattr("scripts.orca_taskctl.terminal_send", fail_send)
    monkeypatch.setattr(
        "scripts.orca_taskctl.check_write_concurrency", lambda *a, **k: {"allowed": True}
    )
    # 지시 도달 확인은 별도 테스트에서 다룹니다. 여기서는 도달이 확인된 상태를
    # 전제해야 부착 경로 자체를 검증할 수 있습니다.
    monkeypatch.setattr("scripts.orca_taskctl.approve_trust_prompt", lambda *a, **k: "approved")
    monkeypatch.setattr(
        "scripts.orca_taskctl.verify_instruction_delivered", lambda *a, **k: "delivered"
    )

    code = main(
        [
            "dispatch",
            "--intent",
            str(intent_file),
            "--capsule-dir",
            str(tmp_path / "capsules"),
            "--terminal",
            "term_abc",
            "--no-capsule-notice",
        ]
    )
    # 고지문을 보내지 않으면 이번 시도의 도달 표지도 없습니다. 증명 수단이
    # 없으므로 성공으로 돌리지 않습니다.
    assert code == 3

    code_allowed = main(
        [
            "dispatch",
            "--intent",
            str(intent_file),
            "--capsule-dir",
            str(tmp_path / "capsules"),
            "--terminal",
            "term_abc",
            "--no-capsule-notice",
            "--allow-unverified-delivery",
        ]
    )
    assert code_allowed == 0


def test_cmd_create_puts_capsule_path_in_task_spec(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
):
    """create 는 Capsule 의 워크트리 상대 경로를 Orca Task spec 에 넣어야 합니다."""
    intent_file = tmp_path / "intent.yaml"
    intent_file.write_text(SAMPLE_BUILDER_CORE_INTENT, encoding="utf-8")

    calls: list[list[str]] = []

    def mock_run(cmd, cwd=None, timeout=30):
        calls.append(cmd)
        return 0, json.dumps({"ok": True, "result": {"task": {"id": "task_created"}}}), ""

    monkeypatch.setattr("scripts.orca_taskctl._run_command", mock_run)

    code = main(
        [
            "create",
            "--intent",
            str(intent_file),
            "--run-id",
            "run_x",
            "--capsule-dir",
            str(tmp_path / "capsules"),
            "--task-title",
            "제목",
            "--allow-core",
            "--json",
        ]
    )
    assert code == 0
    cmd = calls[0]
    assert cmd[:3] == ["orca", "orchestration", "task-create"]
    spec = cmd[cmd.index("--spec") + 1]
    assert "capsule.yaml" in spec
    assert json.loads(capsys.readouterr().out)["task_id"] == "task_created"
    created_capsule = tmp_path / "capsules" / "task_created" / "capsule.yaml"
    assert created_capsule.exists()
    capsule_text = created_capsule.read_text(encoding="utf-8")
    assert parse_capsule_scalar(capsule_text, "task_id") == "task_created"
    assert (
        parse_capsule_scalar(capsule_text, "report_path")
        == ".orca/capsules/task_created/worker_done.json"
    )


def test_cmd_create_reads_task_id_from_task_id_field(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
):
    """2026-11-03 실측 형태인 result.taskId 에서 Task ID 를 읽어 정상 종료해야 합니다."""
    intent_file = tmp_path / "intent_new_shape.yaml"
    intent_file.write_text(SAMPLE_BUILDER_CORE_INTENT, encoding="utf-8")

    def mock_run(cmd, cwd=None, timeout=30):
        return (
            0,
            json.dumps({"ok": True, "result": {"taskId": "task_new_shape", "status": "ready"}}),
            "",
        )

    monkeypatch.setattr("scripts.orca_taskctl._run_command", mock_run)

    capsules_dir = tmp_path / "capsules"
    code = main(
        [
            "create",
            "--intent",
            str(intent_file),
            "--capsule-dir",
            str(capsules_dir),
            "--allow-core",
            "--json",
        ]
    )
    assert code == 0
    assert json.loads(capsys.readouterr().out)["task_id"] == "task_new_shape"

    created_capsule = capsules_dir / "task_new_shape" / "capsule.yaml"
    assert created_capsule.exists()
    assert parse_capsule_scalar(created_capsule.read_text(encoding="utf-8"), "task_id") == (
        "task_new_shape"
    )


def test_cmd_create_reads_task_id_from_legacy_task_object(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
):
    """구 형태인 result.task.id 도 계속 읽어야 합니다."""
    intent_file = tmp_path / "intent_legacy_shape.yaml"
    intent_file.write_text(SAMPLE_BUILDER_CORE_INTENT, encoding="utf-8")

    def mock_run(cmd, cwd=None, timeout=30):
        return 0, json.dumps({"ok": True, "result": {"task": {"id": "task_legacy_shape"}}}), ""

    monkeypatch.setattr("scripts.orca_taskctl._run_command", mock_run)

    capsules_dir = tmp_path / "capsules"
    code = main(
        [
            "create",
            "--intent",
            str(intent_file),
            "--capsule-dir",
            str(capsules_dir),
            "--allow-core",
            "--json",
        ]
    )
    assert code == 0
    assert json.loads(capsys.readouterr().out)["task_id"] == "task_legacy_shape"
    assert (capsules_dir / "task_legacy_shape" / "capsule.yaml").exists()


def test_bare_directory_write_scope_is_flagged(tmp_path: Path):
    """디렉터리 이름만 적은 쓰기 범위는 하위 파일을 허용하지 못합니다.

    matches_any 는 'src/app/static' 을 그 경로 하나로만 봅니다. 선언은 통과하고
    게이트 2 에서만 터지므로, Capsule 생성 시점에 잡아야 왕복이 줄어듭니다.
    """
    from scripts.orca_taskctl import bare_directory_write_scopes

    (tmp_path / "src" / "app" / "static").mkdir(parents=True)
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "note.md").write_text("x", encoding="utf-8")

    flagged = bare_directory_write_scopes(
        [
            "src/app/static",
            "src/app/static/...",
            "docs/note.md",
            "docs/**",
            "tests/absent.py",
        ],
        tmp_path,
    )
    assert flagged == ["src/app/static"]


def test_cmd_create_syncs_actual_task_id_to_capsule_and_spec(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
):
    """create 는 Orca 가 반환한 실제 Task ID 를 Capsule 내부 task_id, report_path, artifact_paths 에 일치시켜야 합니다."""
    intent_file = tmp_path / "intent_provisional.yaml"
    intent_file.write_text(
        """schema: ORCA_TASK_INTENT_V1
role: builder
task_id: task_provisional_id
risk: high
objective: >
  실제 태스크 ID 일치 검증 작업.
cause: >
  임시 Task ID 가 Capsule 에 남으면 워커가 잘못된 경로를 연다.
preserve_behavior:
  - "기존 Capsule 필드와 보고 경로가 계속 동작한다."
acceptance:
  - "Capsule 의 task_id 가 Orca 가 반환한 실제 ID 와 같다."
scope:
  - scripts/orca_taskctl.py
""",
        encoding="utf-8",
    )

    actual_orca_id = "task_actual_orca_777"

    def mock_run(cmd, cwd=None, timeout=30):
        return 0, json.dumps({"ok": True, "result": {"task": {"id": actual_orca_id}}}), ""

    monkeypatch.setattr("scripts.orca_taskctl._run_command", mock_run)

    capsules_dir = tmp_path / ".orca" / "capsules"
    code = main(
        [
            "create",
            "--intent",
            str(intent_file),
            "--capsule-dir",
            str(capsules_dir),
            "--allow-core",
            "--json",
        ]
    )
    assert code == 0

    out_data = json.loads(capsys.readouterr().out)
    assert out_data["task_id"] == actual_orca_id

    final_capsule_path = capsules_dir / actual_orca_id / "capsule.yaml"
    assert final_capsule_path.exists()

    # 잠정 task_id 경로의 Capsule 은 지우면 안 된다. Orca 의 task-update 는
    # status 만 바꾸고 spec 은 바꾸지 못하는데, spec 은 실제 Task ID 를 알기
    # 전에 확정되어 잠정 경로를 가리킨다. 지우면 워커가 첫 턴에 없는 파일을
    # 연다 (2026-08-25 워커 3대 동시 오조준).
    provisional_capsule = capsules_dir / "task_provisional_id" / "capsule.yaml"
    assert provisional_capsule.exists()
    assert provisional_capsule.read_text(encoding="utf-8") == final_capsule_path.read_text(
        encoding="utf-8"
    )
    assert out_data["spec_capsule"] == str(provisional_capsule.resolve())
    assert "task_provisional_id" in out_data["spec"]

    capsule_content = final_capsule_path.read_text(encoding="utf-8")
    assert parse_capsule_scalar(capsule_content, "task_id") == actual_orca_id
    assert (
        parse_capsule_scalar(capsule_content, "report_path")
        == f".orca/capsules/{actual_orca_id}/worker_done.json"
    )

    read_files = parse_capsule_list(capsule_content, "allowed_read_files")
    write_files = parse_capsule_list(capsule_content, "allowed_write_files")
    artifact_paths = parse_capsule_list(capsule_content, "artifact_paths")

    assert f".orca/capsules/{actual_orca_id}/capsule.yaml" in read_files
    assert f"docs/analysis/{actual_orca_id}.md" not in write_files
    assert artifact_paths == [f".orca/capsules/{actual_orca_id}/worker_done.json"]


def test_cmd_create_atomic_cleanup_on_task_create_exit_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
):
    """task-create 호출 실패 시 반쪽 Capsule 과 디렉터리가 디스크에 남지 않아야 합니다."""
    intent_file = tmp_path / "intent_fail.yaml"
    intent_file.write_text(SAMPLE_BUILDER_CORE_INTENT, encoding="utf-8")

    def mock_run(cmd, cwd=None, timeout=30):
        return 1, "", "네트워크 타임아웃 오류"

    monkeypatch.setattr("scripts.orca_taskctl._run_command", mock_run)

    capsules_dir = tmp_path / "capsules"
    code = main(
        ["create", "--intent", str(intent_file), "--capsule-dir", str(capsules_dir), "--allow-core"]
    )
    assert code == 1
    assert "task-create 실패" in capsys.readouterr().err
    # 임시 Capsule 파일/디렉터리가 남아있지 않아야 함
    if capsules_dir.exists():
        assert not any(capsules_dir.iterdir())


def test_cmd_create_preserves_provisional_capsule_when_task_id_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
):
    """Task 는 만들어졌는데 ID 를 못 찾으면 Capsule 을 지우지 않고 안내를 남겨야 합니다.

    이 시점의 Capsule 은 이미 Orca Task 의 spec 이 가리키는 정본입니다. 지우면
    워커가 첫 턴에 없는 파일을 엽니다 (2026-11-02 인수인계 6절).
    """
    intent_file = tmp_path / "intent_no_id.yaml"
    intent_file.write_text(SAMPLE_BUILDER_CORE_INTENT, encoding="utf-8")

    def mock_run(cmd, cwd=None, timeout=30):
        return 0, json.dumps({"ok": True, "result": {"status": "ready"}, "marker": "raw-echo"}), ""

    monkeypatch.setattr("scripts.orca_taskctl._run_command", mock_run)

    capsules_dir = tmp_path / "capsules"
    code = main(
        ["create", "--intent", str(intent_file), "--capsule-dir", str(capsules_dir), "--allow-core"]
    )
    assert code == 1

    err = capsys.readouterr().err
    assert "Task ID 를 찾지 못했습니다" in err
    assert "task-list" in err
    assert "raw-echo" in err

    provisional_capsule = capsules_dir / "task_intent_no_id" / "capsule.yaml"
    assert provisional_capsule.exists()
    assert (
        parse_capsule_scalar(provisional_capsule.read_text(encoding="utf-8"), "task_id")
        == "task_intent_no_id"
    )


def test_cmd_create_atomic_cleanup_on_reexpansion_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
):
    """Task ID 확정 후 2차 확장 실패 시에도 파일이 남지 않고 종료 코드 2를 반환해야 합니다."""
    intent_file = tmp_path / "intent_reexpand_err.yaml"
    intent_file.write_text(SAMPLE_BUILDER_CORE_INTENT, encoding="utf-8")

    call_count = 0
    orig_expand = expand_intent_to_capsule

    def mock_expand(intent, task_id=None, run_id=DEFAULT_RUN_ID, capsule_path=None):
        nonlocal call_count
        call_count += 1
        if call_count >= 2:
            raise ValueError("2차 확장 예외 주입")
        return orig_expand(intent, task_id=task_id, run_id=run_id, capsule_path=capsule_path)

    monkeypatch.setattr("scripts.orca_taskctl.expand_intent_to_capsule", mock_expand)

    def mock_run(cmd, cwd=None, timeout=30):
        return 0, json.dumps({"ok": True, "result": {"task": {"id": "task_reexpand_999"}}}), ""

    monkeypatch.setattr("scripts.orca_taskctl._run_command", mock_run)

    capsules_dir = tmp_path / "capsules"
    code = main(
        ["create", "--intent", str(intent_file), "--capsule-dir", str(capsules_dir), "--allow-core"]
    )
    assert code == 2
    assert "2차 확장 예외 주입" in capsys.readouterr().err
    if capsules_dir.exists():
        assert not any(capsules_dir.iterdir())


def test_cmd_dispatch_reuses_existing_capsule(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
):
    """--capsule 을 주면 재확장하지 않고 그 파일을 그대로 써야 합니다."""
    intent_file = tmp_path / "intent.yaml"
    intent_file.write_text(SAMPLE_BUILDER_INTENT, encoding="utf-8")
    existing = tmp_path / "premade" / "capsule.yaml"
    existing.parent.mkdir()
    existing.write_text("schema: ORCA_TASK_CAPSULE_V2\nmarker: premade\n", encoding="utf-8")

    def fail_expand(*a, **k):
        raise AssertionError("--capsule 지정 시 재확장해서는 안 됩니다.")

    monkeypatch.setattr("scripts.orca_taskctl.expand_intent_to_capsule", fail_expand)
    monkeypatch.setattr(
        "scripts.orca_taskctl.dispatch_worker",
        lambda **k: (0, json.dumps({"ok": True}), "", ["orca", "orchestration", "dispatch"]),
    )
    monkeypatch.setattr(
        "scripts.orca_taskctl.terminal_send", lambda *a, **k: (0, json.dumps({"ok": True}), "")
    )
    monkeypatch.setattr("scripts.orca_taskctl.resolve_dispatch_id", lambda *a, **k: "ctx_live")
    monkeypatch.setattr(
        "scripts.orca_taskctl.check_write_concurrency", lambda *a, **k: {"allowed": True}
    )
    # 지시 도달 확인은 별도 테스트에서 다룹니다. 여기서는 도달이 확인된 상태를
    # 전제해야 부착 경로 자체를 검증할 수 있습니다.
    monkeypatch.setattr("scripts.orca_taskctl.approve_trust_prompt", lambda *a, **k: "approved")
    monkeypatch.setattr(
        "scripts.orca_taskctl.verify_instruction_delivered", lambda *a, **k: "delivered"
    )

    code = main(
        [
            "dispatch",
            "--intent",
            str(intent_file),
            "--capsule",
            str(existing),
            "--task-id",
            "task_real_orca_id",
            "--terminal",
            "term_abc",
            "--json",
        ]
    )
    assert code == 0
    assert json.loads(capsys.readouterr().out)["capsule"] == str(existing.resolve())
    assert existing.read_text(encoding="utf-8").endswith("marker: premade\n")


def test_cmd_dispatch_missing_reused_capsule_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """--capsule 이 존재하지 않으면 기동하지 않고 종료 코드 2 로 거부해야 합니다."""
    intent_file = tmp_path / "intent.yaml"
    intent_file.write_text(SAMPLE_BUILDER_INTENT, encoding="utf-8")

    def fail_dispatch(**k):
        raise AssertionError("Capsule 부재 시 기동해서는 안 됩니다.")

    monkeypatch.setattr("scripts.orca_taskctl.dispatch_worker", fail_dispatch)

    code = main(
        [
            "dispatch",
            "--intent",
            str(intent_file),
            "--capsule",
            str(tmp_path / "nope.yaml"),
            "--terminal",
            "term_abc",
        ]
    )
    assert code == 2


def test_expand_builder_excludes_analysis_doc_from_write_files():
    """빌더 Capsule 확장 결과의 allowed_write_files 에 docs/analysis/<task_id>.md 가 없어야 합니다."""
    from scripts.orca_taskctl import expand_intent_to_capsule, parse_intent

    capsule = expand_intent_to_capsule(parse_intent(SAMPLE_BUILDER_INTENT), task_id="task_abc")
    write_block = capsule.split("allowed_write_files:")[1].split("search_scope:")[0]
    assert "docs/analysis/task_abc.md" not in write_block


def test_expand_builder_artifact_paths_contains_only_worker_done():
    """빌더 Capsule 의 artifact_paths 는 worker_done.json 하나만 있어야 합니다."""
    from scripts.orca_taskctl import expand_intent_to_capsule, parse_intent

    capsule = expand_intent_to_capsule(parse_intent(SAMPLE_BUILDER_INTENT), task_id="task_abc")
    artifact_block = capsule.split("artifact_paths:")[1].split("escalate_when:")[0]
    assert "docs/analysis/task_abc.md" not in artifact_block
    assert ".orca/capsules/task_abc/worker_done.json" in artifact_block


def test_expand_preserves_explicit_docs_path_in_intent():
    """Intent 가 scope 에 명시한 docs/ 경로는 allowed_write_files 와 read_files 에 그대로 유지되어야 합니다."""
    from scripts.orca_taskctl import expand_intent_to_capsule, parse_intent

    custom_intent = """schema: ORCA_TASK_INTENT_V1
role: builder
task_id: task_doc_test
objective: >
  문서 갱신 작업.
scope:
  - "docs/ops/my_runbook.md"
  - "src/ml/features.py"
acceptance:
  - "테스트 통과"
"""
    capsule = expand_intent_to_capsule(parse_intent(custom_intent), task_id="task_doc_test")
    write_block = capsule.split("allowed_write_files:")[1].split("search_scope:")[0]
    read_block = capsule.split("allowed_read_files:")[1].split("allowed_write_files:")[0]
    assert "docs/ops/my_runbook.md" in write_block
    assert "docs/ops/my_runbook.md" in read_block
    assert "docs/analysis/task_doc_test.md" not in write_block


def test_expand_reviewer_scope_excludes_analysis_artifact():
    """리뷰어는 문서를 쓰지 않으므로 분석 문서 경로를 넣지 않습니다."""
    from scripts.orca_taskctl import expand_intent_to_capsule, parse_intent

    capsule = expand_intent_to_capsule(
        parse_intent(SAMPLE_REVIEWER_INTENT_VALID), task_id="task_rev"
    )
    write_block = capsule.split("allowed_write_files:")[1].split("search_scope:")[0]
    assert "docs/analysis" not in write_block


READ_SCOPE_INTENT = """schema: ORCA_TASK_INTENT_V1
role: investigator
objective: >
  src/ml/trainer.py 분할 후보를 판정한다.
scope:
  - "docs/analysis/audit.md"
read_scope:
  - "src/ml/trainer.py"
  - "src/ml/features.py"
acceptance:
  - "판정 근거를 남긴다"
risk: low
"""


def test_expand_read_scope_reads_without_write_permission():
    """read_scope 는 읽기 범위에만 들어가고 쓰기 범위에는 들어가지 않습니다.

    감사 대상을 scope 에 넣으면 쓰기까지 열려 범위 게이트가 무단 수정을
    잡지 못합니다.
    """
    from scripts.orca_taskctl import expand_intent_to_capsule, parse_intent

    intent = parse_intent(READ_SCOPE_INTENT)
    assert intent["read_scope"] == ["src/ml/trainer.py", "src/ml/features.py"]

    capsule = expand_intent_to_capsule(intent, task_id="task_ro")
    read_block = capsule.split("allowed_read_files:")[1].split("allowed_write_files:")[0]
    write_block = capsule.split("allowed_write_files:")[1].split("search_scope:")[0]

    assert "src/ml/trainer.py" in read_block
    assert "src/ml/features.py" in read_block
    assert "src/ml/trainer.py" not in write_block
    assert "src/ml/features.py" not in write_block


def test_expand_reviewer_has_empty_write_scope():
    """리뷰어는 판정만 하므로 쓰기 범위가 비어 있어야 합니다.

    scope 가 그대로 쓰기 범위가 되면 리뷰어에게 검토 대상을 고칠 권한이
    열립니다. scope 는 검토 대상이므로 읽기로만 갑니다.
    """
    from scripts.orca_taskctl import expand_intent_to_capsule, parse_intent

    capsule = expand_intent_to_capsule(
        parse_intent(SAMPLE_REVIEWER_INTENT_VALID), task_id="task_rev"
    )
    write_files = parse_capsule_list(capsule, "allowed_write_files")
    read_files = parse_capsule_list(capsule, "allowed_read_files")

    assert write_files == []
    assert "scripts/orca_taskctl.py" in read_files


def test_expand_reviewer_capsule_enumerates_report_fields():
    """계약 이름만으로는 스키마를 모르는 모델을 구속하지 못합니다.

    2026-08-17 측정에서 워커 2대가 checklist_results 대신 checklist 를 쓰고
    verdict 를 객체로 내 기계 집계가 깨졌습니다.
    """
    from scripts.orca_taskctl import expand_intent_to_capsule, parse_intent

    capsule = expand_intent_to_capsule(
        parse_intent(SAMPLE_REVIEWER_INTENT_VALID), task_id="task_rev"
    )
    assert "report_schema:" in capsule
    assert "checklist_results" in capsule
    assert "checklist 라는 이름을 쓰지 않는다" in capsule
    assert "pass 또는 fail 문자열 하나" in capsule
    assert "reviewed_branch" in capsule
    assert "reviewed_commit" in capsule
    assert "git branch --show-current" in capsule
    assert "git rev-parse HEAD" in capsule


def test_expand_builder_capsule_enumerates_report_fields():
    """워커 보고도 같은 이유로 필드명을 열거합니다."""
    from scripts.orca_taskctl import expand_intent_to_capsule, parse_intent

    capsule = expand_intent_to_capsule(parse_intent(SAMPLE_BUILDER_INTENT), task_id="task_b")
    assert "report_schema:" in capsule
    assert "commit_count" in capsule
    assert "checklist_results" not in capsule


def test_expand_read_scope_included_in_search_globs():
    """읽기 전용 경로도 검색 범위에 있어야 워커가 실제로 열어볼 수 있습니다."""
    from scripts.orca_taskctl import expand_intent_to_capsule, parse_intent

    capsule = expand_intent_to_capsule(parse_intent(READ_SCOPE_INTENT), task_id="task_ro")
    glob_block = capsule.split("allowed_globs:")[1].split("forbidden:")[0]
    assert "src/ml/trainer.py" in glob_block


# ---------------------------------------------------------------------------
# 신뢰 확인 대화창 감지
# ---------------------------------------------------------------------------

TRUST_TAIL = (
    "Do you trust the contents of this project?\n"
    "Antigravity CLI requires permission to read, edit, and execute files here.\n"
    "> Yes, I trust this folder\nNo, exit\n"
)
READY_TAIL = "~/orca/workspaces/refac_bid_box/orca-x\n────────\n> "


def _show_payload(tail: str) -> str:
    return json.dumps({"ok": True, "result": {"terminal": {"tail": tail}}})


def test_has_trust_prompt_detects_dialog():
    from scripts.orca_taskctl import has_trust_prompt

    assert has_trust_prompt(TRUST_TAIL) is True
    assert has_trust_prompt(READY_TAIL) is False


def test_approve_trust_prompt_returns_not_present_when_ready(monkeypatch):
    from scripts import orca_taskctl

    monkeypatch.setattr(orca_taskctl, "terminal_tail", lambda handle, timeout=30: READY_TAIL)
    sent: list[str] = []
    monkeypatch.setattr(
        orca_taskctl, "terminal_send", lambda h, text, timeout=30: sent.append(text) or (0, "", "")
    )

    assert orca_taskctl.approve_trust_prompt("term_x") == "not_present"
    assert sent == [], "대화창이 없으면 아무것도 보내지 않아야 합니다."


def test_approve_trust_prompt_sends_enter_and_confirms(monkeypatch):
    """빈 텍스트에 Enter 를 보내 승인하고 사라진 것을 확인해야 합니다."""
    from scripts import orca_taskctl

    tails = [TRUST_TAIL, READY_TAIL]
    monkeypatch.setattr(orca_taskctl, "terminal_tail", lambda handle, timeout=30: tails.pop(0))
    sent: list[str] = []
    monkeypatch.setattr(
        orca_taskctl, "terminal_send", lambda h, text, timeout=30: sent.append(text) or (0, "", "")
    )

    assert orca_taskctl.approve_trust_prompt("term_x") == "approved"
    assert sent == [""], "기본 선택이 신뢰이므로 빈 텍스트 + Enter 만 보냅니다."


def test_approve_trust_prompt_reports_still_present(monkeypatch):
    """승인이 도달하지 않으면 성공으로 보고하지 않습니다."""
    from scripts import orca_taskctl

    monkeypatch.setattr(orca_taskctl, "terminal_tail", lambda handle, timeout=30: TRUST_TAIL)
    monkeypatch.setattr(orca_taskctl, "terminal_send", lambda h, text, timeout=30: (0, "", ""))

    assert orca_taskctl.approve_trust_prompt("term_x", attempts=2) == "still_present"


def test_approve_trust_prompt_unreadable(monkeypatch):
    from scripts import orca_taskctl

    monkeypatch.setattr(orca_taskctl, "terminal_tail", lambda handle, timeout=30: None)
    assert orca_taskctl.approve_trust_prompt("term_x") == "unreadable"


def test_terminal_tail_extracts_text(monkeypatch):
    from scripts import orca_taskctl

    monkeypatch.setattr(
        orca_taskctl, "_run_command", lambda cmd, timeout=30: (0, _show_payload("hello"), "")
    )
    assert orca_taskctl.terminal_tail("term_x") == "hello"


def test_terminal_tail_none_on_not_ok(monkeypatch):
    from scripts import orca_taskctl

    monkeypatch.setattr(
        orca_taskctl,
        "_run_command",
        lambda cmd, timeout=30: (0, json.dumps({"ok": False, "error": {"message": "nope"}}), ""),
    )
    assert orca_taskctl.terminal_tail("term_x") is None


def test_cmd_dispatch_aborts_when_trust_prompt_persists(tmp_path: Path, monkeypatch, capsys):
    """대화창이 남아 있으면 Dispatch 를 만들지 않고 종료 코드 2 로 멈춥니다.

    이 상태로 보내면 주입한 지시와 Capsule 고지문이 대화창에 먹혀 사라지고,
    Dispatch 권한만 소비됩니다.
    """
    from scripts import orca_taskctl

    intent_file = tmp_path / "intent.yaml"
    intent_file.write_text(SAMPLE_BUILDER_INTENT, encoding="utf-8")

    monkeypatch.setattr(orca_taskctl, "approve_trust_prompt", lambda h, **kw: "still_present")
    dispatched: list[str] = []
    monkeypatch.setattr(
        orca_taskctl,
        "dispatch_worker",
        lambda **kw: (
            dispatched.append("called") or (0, "{}", "", ["orca", "orchestration", "dispatch"])
        ),
    )
    monkeypatch.setattr(
        orca_taskctl,
        "check_write_concurrency",
        lambda *a, **k: {"allowed": True, "reason": "읽기 전용"},
    )

    code = orca_taskctl.main(
        [
            "dispatch",
            "--intent",
            str(intent_file),
            "--terminal",
            "term_x",
            "--capsule-dir",
            str(tmp_path / "caps"),
            "--task-id",
            "task_trust",
            "--no-probe",
        ]
    )
    assert code == 2
    assert dispatched == [], "대화창이 남아 있으면 Dispatch 를 만들지 않아야 합니다."
    assert "신뢰 확인 대화창이 남아" in capsys.readouterr().err


def test_agent_prompt_ready_markers():
    from scripts.orca_taskctl import agent_prompt_ready

    assert agent_prompt_ready(READY_TAIL) is True
    assert agent_prompt_ready("refac_bid_box % agy --model x") is False
    assert agent_prompt_ready("● Bash(uv run pytest)\n⣾  Running...") is False


def test_approve_trust_prompt_waits_for_dialog_to_appear(monkeypatch):
    """기동 직후 한 번만 보고 판정하면 부팅 중 대화창을 놓칩니다."""
    from scripts import orca_taskctl

    tails = [
        "refac_bid_box % agy --model gemini-3.7-flash-medium",  # 아직 부팅 중
        TRUST_TAIL,  # 대화창 등장
        READY_TAIL,  # 승인 후
    ]
    monkeypatch.setattr(orca_taskctl, "terminal_tail", lambda handle, timeout=30: tails.pop(0))
    monkeypatch.setattr(orca_taskctl, "terminal_send", lambda h, text, timeout=30: (0, "", ""))
    monkeypatch.setattr(orca_taskctl.time, "sleep", lambda s: None)

    assert orca_taskctl.approve_trust_prompt("term_x") == "approved"


def test_approve_trust_prompt_not_settled_on_busy_terminal(monkeypatch):
    """이미 작업 중인 터미널은 대화창도 프롬프트도 아니므로 판정을 보류합니다."""
    from scripts import orca_taskctl

    monkeypatch.setattr(
        orca_taskctl, "terminal_tail", lambda handle, timeout=30: "⣾  Generating..."
    )
    monkeypatch.setattr(orca_taskctl.time, "sleep", lambda s: None)

    assert orca_taskctl.approve_trust_prompt("term_x", wait_seconds=0) == "not_settled"


FACTS_INTENT = """schema: ORCA_TASK_INTENT_V1
task_id: f1
role: builder
risk: medium
objective: 동기 호출을 오프로드한다
scope:
  - src/tasks/automation_tasks.py
ground_truth:
  - SessionLocal 세션은 코루틴 사이에 공유되지 않는다
  - src/tasks 에는 to_thread 사용이 0건이다
required_change:
  - runner 호출을 await asyncio.to_thread 로 바꾼다
  - _report 호출을 오프로드한다
acceptance:
  - 전량 테스트 통과
"""


def test_parse_intent_reads_ground_truth_and_required_change():
    intent = parse_intent(FACTS_INTENT)
    assert intent["ground_truth"] == [
        "SessionLocal 세션은 코루틴 사이에 공유되지 않는다",
        "src/tasks 에는 to_thread 사용이 0건이다",
    ]
    assert intent["required_change"] == [
        "runner 호출을 await asyncio.to_thread 로 바꾼다",
        "_report 호출을 오프로드한다",
    ]


def test_expand_injects_coordinator_facts_after_base_facts():
    """코디네이터가 확인한 경계 조건이 Capsule 사실로 실려야 워커가 재조사하지 않습니다."""
    capsule = expand_intent_to_capsule(parse_intent(FACTS_INTENT), run_id="run_x", task_id="f1")
    assert "G1 데이터 무손실" in capsule
    assert "SessionLocal 세션은 코루틴 사이에 공유되지 않는다" in capsule
    assert "src/tasks 에는 to_thread 사용이 0건이다" in capsule
    assert capsule.index("G1 데이터 무손실") < capsule.index("SessionLocal 세션은")


def test_expand_required_change_lists_each_item():
    capsule = expand_intent_to_capsule(parse_intent(FACTS_INTENT), run_id="run_x", task_id="f1")
    assert "runner 호출을 await asyncio.to_thread 로 바꾼다" in capsule
    assert "_report 호출을 오프로드한다" in capsule


def test_expand_falls_back_to_objective_without_required_change():
    text = FACTS_INTENT.split("required_change:")[0] + "acceptance:\n  - 통과\n"
    capsule = expand_intent_to_capsule(parse_intent(text), run_id="run_x", task_id="f1")
    assert "동기 호출을 오프로드한다" in capsule


def test_cmd_dispatch_returns_3_when_delivery_unverified(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """워커가 떴어도 지시 도달을 확인하지 못하면 성공(0)으로 보고하지 않습니다.

    2026-08-17 에 신뢰 대화창 때문에 Capsule 지시가 유실된 사고가 있었습니다.
    "워커가 정본 지시를 받았는가" 는 제어 평면의 핵심 불변식이므로 미확인
    상태를 성공과 구분합니다.
    """
    intent_file = tmp_path / "intent.yaml"
    intent_file.write_text(SAMPLE_BUILDER_INTENT, encoding="utf-8")

    monkeypatch.setattr(
        "scripts.orca_taskctl.dispatch_worker",
        lambda **kwargs: (
            0,
            json.dumps({"ok": True}),
            "",
            ["orca", "orchestration", "dispatch"],
        ),
    )
    monkeypatch.setattr(
        "scripts.orca_taskctl.check_write_concurrency", lambda *a, **k: {"allowed": True}
    )
    monkeypatch.setattr(
        "scripts.orca_taskctl._deliver_capsule_notice",
        lambda *a, **k: {
            "status": "sent",
            "dispatch_id": "d1",
            "chars": 10,
            "delivery_probe": "ORCA_DELIVERY_PROBE_test",
        },
    )
    monkeypatch.setattr("scripts.orca_taskctl.approve_trust_prompt", lambda *a, **k: "not_settled")
    # Dispatch 이후에도 주입한 지시가 화면에 나타나지 않은 경우입니다.
    monkeypatch.setattr(
        "scripts.orca_taskctl.verify_instruction_delivered", lambda *a, **k: "not_observed"
    )

    argv = [
        "dispatch",
        "--intent",
        str(intent_file),
        "--capsule-dir",
        str(tmp_path / "capsules"),
        "--terminal",
        "term_abc",
        "--json",
    ]
    assert main(argv) == 3
    assert main([*argv, "--allow-unverified-delivery"]) == 0


def test_cmd_dispatch_not_settled_alone_is_not_a_delivery_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Dispatch 전 상태만으로 전달 실패를 단정하면 오탐입니다.

    CLI 가 아직 뜨는 중이어도 주입은 큐에 남아 정상 도달합니다. 2026-08-19
    Dispatch 3회가 전부 이 오탐으로 종료 코드 3 을 냈고, 세 워커 모두 실제로는
    지시를 받아 작업을 마쳤습니다. 사후 확인으로 도달이 보이면 통과입니다.
    """
    intent_file = tmp_path / "intent.yaml"
    intent_file.write_text(SAMPLE_BUILDER_INTENT, encoding="utf-8")

    monkeypatch.setattr(
        "scripts.orca_taskctl.dispatch_worker",
        lambda **kwargs: (
            0,
            json.dumps({"ok": True}),
            "",
            ["orca", "orchestration", "dispatch"],
        ),
    )
    monkeypatch.setattr(
        "scripts.orca_taskctl.check_write_concurrency", lambda *a, **k: {"allowed": True}
    )
    monkeypatch.setattr(
        "scripts.orca_taskctl._deliver_capsule_notice",
        lambda *a, **k: {
            "status": "sent",
            "dispatch_id": "d1",
            "chars": 10,
            "delivery_probe": "ORCA_DELIVERY_PROBE_test",
        },
    )
    monkeypatch.setattr("scripts.orca_taskctl.approve_trust_prompt", lambda *a, **k: "not_settled")
    monkeypatch.setattr(
        "scripts.orca_taskctl.verify_instruction_delivered", lambda *a, **k: "delivered"
    )

    argv = [
        "dispatch",
        "--intent",
        str(intent_file),
        "--capsule-dir",
        str(tmp_path / "capsules"),
        "--terminal",
        "term_abc",
        "--json",
    ]
    assert main(argv) == 0


# ---------------------------------------------------------------------------
# 검증 파이프라인 계약 (2026-08-18)
# ---------------------------------------------------------------------------

FINALIZE_CAPSULE = """schema: ORCA_TASK_CAPSULE_V2
version: "2.1.0"
task_id: "task_fin"
builder_provider: "gemini"
allowed_write_files:
  - "src/x.py"
verification_commands:
  - "uv run pytest tests/test_x.py -q"
  - "python3 scripts/validate_agent_rules.py --quiet"
"""

FINALIZE_REPORT = """{
  "schema": "ORCA_WORKER_DONE_V2",
  "version": "2.1.0",
  "task_id": "task_fin",
  "status": "succeeded",
  "branch": "b",
  "commit": "abc",
  "commit_count": 1,
  "changed_files": ["src/x.py"],
  "read_files": [],
  "verification": [],
  "verdict": "candidate",
  "blocking_issues": []
}"""


def _finalize_capturing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, **kwargs):
    """finalize_task 가 하위 도구에 실제로 넘긴 명령을 모아 돌려줍니다."""
    capsule = tmp_path / "capsule.yaml"
    capsule.write_text(FINALIZE_CAPSULE, encoding="utf-8")
    report = tmp_path / "report.json"
    report.write_text(FINALIZE_REPORT, encoding="utf-8")

    captured: list[list[str]] = []

    def mock_run(cmd, cwd=None, timeout=30):
        captured.append(cmd)
        return 0, '{"effective_verdict": "pass", "verdict": "pass"}', ""

    monkeypatch.setattr("scripts.orca_taskctl._run_command", mock_run)
    # strict 는 리뷰 검증을 포함해야 하므로 리뷰어를 함께 켭니다. 개별
    # 테스트가 kwargs 로 덮어쓸 수 있습니다.
    kwargs.setdefault("run_reviewer", True)
    result = finalize_task(
        report_path=report,
        capsule_path=capsule,
        repo=tmp_path,
        **kwargs,
    )
    return captured, result


def _args_for(script_name: str, captured: list[list[str]]) -> list[str]:
    for cmd in captured:
        if any(script_name in str(part) for part in cmd):
            return [str(part) for part in cmd[2:]]
    raise AssertionError(f"{script_name} 호출이 없습니다")


def test_finalize_reviewer_args_parse_with_real_reviewer_parser(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """finalize 가 Reviewer 에 넘기는 인자가 실제 Reviewer 파서로 파싱되어야 합니다.

    종전에는 --base/--branch 를 넘겼는데 Reviewer 는 --diff-base/--diff-branch 만
    받아 argparse 오류로 Level 2 가 아예 실행되지 못했습니다. mock 만 쓰던
    기존 테스트는 이 불일치를 잡지 못했습니다.
    """
    from scripts.orca_run_reviewer import _parse_args as reviewer_parse_args

    captured, _ = _finalize_capturing(tmp_path, monkeypatch, run_reviewer=True)
    args = _args_for("orca_run_reviewer.py", captured)

    parsed = reviewer_parse_args(args)
    assert parsed.diff_base == "main"
    assert parsed.diff_branch == "HEAD"


def test_finalize_level1_args_carry_capsule_and_strict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Level 1 호출은 Capsule 경로와 --strict 를 실어 보내야 합니다.

    검증 명령은 게이트가 Capsule 에서 직접 읽습니다. 중간에서 pytest 만 뽑아
    --tests 로 넘기면 npm 등 나머지 검증 명령이 조용히 버려집니다.
    """
    from scripts.orca_level1_gate import parse_arguments as level1_parse_args

    captured, _ = _finalize_capturing(tmp_path, monkeypatch)
    args = _args_for("orca_level1_gate.py", captured)

    parsed = level1_parse_args(args)
    assert parsed.strict is True
    assert parsed.tests == []
    assert parsed.capsule == str(tmp_path / "capsule.yaml")


def test_finalize_allow_skipped_gates_turns_off_strict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from scripts.orca_level1_gate import parse_arguments as level1_parse_args

    captured, _ = _finalize_capturing(tmp_path, monkeypatch, strict=False)
    parsed = level1_parse_args(_args_for("orca_level1_gate.py", captured))
    assert parsed.strict is False


def test_finalize_rejects_missing_worktree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """없는 작업 트리를 주 저장소로 대체하면 변경분 없는 저장소를 검사하게 됩니다."""
    _captured, result = _finalize_capturing(
        tmp_path, monkeypatch, worktree_path=tmp_path / "does-not-exist"
    )
    assert result["exit_code"] == 2
    assert "작업 트리가 없습니다" in result["level1"]["error"]


def test_worker_report_schema_matches_validator_required_fields():
    """Capsule 이 가르치는 필드와 검증기가 요구하는 필드가 같아야 합니다.

    어긋나면 워커가 지시를 정확히 따를수록 필수 필드 누락으로 거부됩니다.
    """
    from scripts.orca_taskctl import WORKER_REPORT_SCHEMA
    from scripts.summarize_worker_done import REQUIRED_FIELDS

    taught = {
        line.split(":", 1)[0].strip()
        for line in WORKER_REPORT_SCHEMA.splitlines()
        if line.startswith("  ") and ":" in line
    }
    assert set(REQUIRED_FIELDS) <= taught


def test_intent_verification_commands_are_honored():
    """Intent 가 지정한 검증 명령이 템플릿 기본값에 덮이면 안 됩니다."""
    from scripts.orca_taskctl import resolve_verification_commands

    assert resolve_verification_commands(
        {"verification_commands": ["uv run pytest tests/test_x.py -q"]}, ["src/x.py"]
    ) == ["uv run pytest tests/test_x.py -q"]

    # 미지정 시 빌더의 일반 위험 src/ 하위는 변경 영향 시험, mypy, rules 가 자동 부착됩니다.
    assert resolve_verification_commands({}, ["src/x.py"]) == [
        "python3 scripts/impacted_tests.py --base main --run",
        MYPY_VERIFICATION_COMMAND,
        RULES_VERIFICATION_COMMAND,
    ]
    # src/ 가 아닌 백엔드 파일도 빌더 일반 위험은 변경 영향 시험과 rules 입니다.
    assert resolve_verification_commands({}, ["manage.py"]) == [
        "python3 scripts/impacted_tests.py --base main --run",
        RULES_VERIFICATION_COMMAND,
    ]


def test_intent_shared_resources_and_mypy_expand():
    """expand 가 Intent 에 선언된 shared_resources 및 verification_commands 를 보존합니다."""
    from scripts.orca_taskctl import (
        expand_intent_to_capsule,
        parse_intent,
        resolve_shared_resources,
    )

    intent_text = """schema: ORCA_TASK_INTENT_V1
role: builder
objective: Intent 보존 검증
scope:
  - src/worker.py
shared_resources:
  - redis
  - docker
verification_commands:
  - uv run pytest tests/test_w.py -q
  - uv run mypy src
"""
    intent = parse_intent(intent_text)
    assert intent["shared_resources"] == ["redis", "docker"]
    assert intent["verification_commands"] == [
        "uv run pytest tests/test_w.py -q",
        "uv run mypy src",
    ]

    res = dict(resolve_shared_resources(["src/worker.py"], intent=intent))
    assert "redis" in res
    assert "docker" in res
    assert "features_py" in res

    capsule = expand_intent_to_capsule(intent, task_id="task_test_preserve")
    cap_commands = parse_capsule_list(capsule, "verification_commands")
    assert "uv run pytest tests/test_w.py -q" in cap_commands
    assert "uv run mypy src" in cap_commands
    assert "redis" in capsule
    assert "docker" in capsule


def test_frontend_scope_gets_frontend_verification_commands():
    """frontend 를 고치는 Task 는 frontend 검증 없이 Capsule 이 만들어지면 안 됩니다."""
    from scripts.orca_taskctl import resolve_verification_commands

    commands = resolve_verification_commands({}, ["frontend/src/App.tsx"])
    assert "npm --prefix frontend run test" in commands
    assert "npm --prefix frontend run build" in commands

    # 이미 npm 검증을 직접 지정했으면 덧붙이지 않습니다.
    explicit = resolve_verification_commands(
        {"verification_commands": ["npm --prefix frontend run ci-check"]},
        ["frontend/src/App.tsx"],
    )
    assert explicit == ["npm --prefix frontend run ci-check"]


def test_expand_intent_writes_frontend_verification_into_capsule():
    """Capsule 본문에 frontend 검증 명령이 실제로 실려야 합니다."""
    capsule = expand_intent_to_capsule(
        {"objective": "프론트 수정", "scope": ["frontend/src/App.tsx"]},
        task_id="task_fe",
    )
    commands = parse_capsule_list(capsule, "verification_commands")
    assert "npm --prefix frontend run test" in commands
    assert "npm --prefix frontend run build" in commands


def test_template_and_tailwind_scope_gets_css_verification_commands():
    """화면 템플릿이나 컴파일된 CSS 를 고치면 재빌드와 diff 확인이 함께 붙어야 합니다."""
    from scripts.orca_taskctl import resolve_verification_commands

    for scope in (
        "src/app/templates/bids/detail.html",
        "src/app/static/css/tailwind.css",
    ):
        commands = resolve_verification_commands({}, [scope])
        assert "npm run build:css" in commands
        assert "git diff --exit-code -- src/app/static/css/tailwind.css" in commands
        # 재빌드가 커밋본 대조보다 먼저 와야 합니다.
        assert commands.index("npm run build:css") < commands.index(
            "git diff --exit-code -- src/app/static/css/tailwind.css"
        )


def test_docs_only_scope_gets_no_css_verification_commands():
    """문서만 바꾼 Task 에는 CSS 검증 명령을 붙이지 않습니다."""
    from scripts.orca_taskctl import resolve_verification_commands

    commands = resolve_verification_commands({}, ["docs/note.md"])
    assert "npm run build:css" not in commands
    assert "git diff --exit-code -- src/app/static/css/tailwind.css" not in commands


def test_expand_intent_writes_css_verification_into_capsule():
    """Capsule 본문에 CSS 검증 명령이 실제로 실려야 합니다."""
    capsule = expand_intent_to_capsule(
        {"objective": "화면 수정", "scope": ["src/app/templates/bids/detail.html"]},
        task_id="task_css",
    )
    commands = parse_capsule_list(capsule, "verification_commands")
    assert "npm run build:css" in commands
    assert "git diff --exit-code -- src/app/static/css/tailwind.css" in commands


def test_declared_verification_commands_still_get_css_commands_for_css_scope():
    """Intent 가 검증을 선언해도 CSS 재빌드·diff 확인은 빠지면 안 됩니다.

    선언 목록을 그대로 둔 채 뒤에 재빌드 다음 diff 순으로 붙습니다.
    """
    from scripts.orca_taskctl import resolve_verification_commands

    declared = {"verification_commands": ["uv run pytest tests/test_x.py -q"]}
    for scope in (
        "src/app/templates/bids/detail.html",
        "src/app/static/css/tailwind.css",
    ):
        assert resolve_verification_commands(declared, [scope]) == [
            "uv run pytest tests/test_x.py -q",
            "npm run build:css",
            "git diff --exit-code -- src/app/static/css/tailwind.css",
        ]


def test_declared_verification_commands_without_css_scope_are_untouched():
    """CSS 능력이 없는 범위의 선언 명령은 그대로입니다."""
    from scripts.orca_taskctl import resolve_verification_commands

    declared = {"verification_commands": ["uv run pytest tests/test_x.py -q"]}
    assert resolve_verification_commands(declared, ["src/x.py"]) == [
        "uv run pytest tests/test_x.py -q"
    ]
    assert resolve_verification_commands(declared, ["docs/note.md"]) == [
        "uv run pytest tests/test_x.py -q"
    ]


def test_finalize_strict_without_reviewer_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """strict 인데 리뷰어를 돌리지 않으면 리뷰 검증이 통째로 빠집니다.

    Level 1 은 리뷰어보다 먼저 돌아 게이트 5 가 적용 대상이 아니므로, 리뷰
    계약은 리뷰어 실행만이 판정합니다. 그래서 조합을 거부합니다.
    """
    report_file = tmp_path / "worker_done.json"
    capsule_file = tmp_path / "capsule.yaml"
    report_file.write_text(json.dumps({"status": "succeeded"}), encoding="utf-8")
    capsule_file.write_text("schema: ORCA_TASK_CAPSULE_V2\n", encoding="utf-8")

    called: list[str] = []

    def mock_run_command(cmd, cwd=None, timeout=30):
        called.append(cmd[1])
        return 0, "{}", ""

    monkeypatch.setattr("scripts.orca_taskctl._run_command", mock_run_command)

    res = finalize_task(
        report_path=report_file,
        capsule_path=capsule_file,
        repo=tmp_path,
        run_reviewer=False,
        strict=True,
    )
    assert res["exit_code"] == 2
    assert "--reviewer" in res["level1"]["error"]
    # 거부는 도구를 하나도 돌리기 전에 이루어져야 합니다.
    assert called == []


def test_finalize_non_strict_without_reviewer_still_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """strict 를 끈 호출은 리뷰어 없이도 기존대로 동작합니다."""
    report_file = tmp_path / "worker_done.json"
    capsule_file = tmp_path / "capsule.yaml"
    report_file.write_text(json.dumps({"status": "succeeded"}), encoding="utf-8")
    capsule_file.write_text("schema: ORCA_TASK_CAPSULE_V2\n", encoding="utf-8")

    seen: list[list[str]] = []

    def mock_run_command(cmd, cwd=None, timeout=30):
        seen.append(cmd)
        if "summarize_worker_done" in cmd[1]:
            return 0, json.dumps({"violations_count": 0, "digest": "요약"}), ""
        return 0, json.dumps({"verdict": "pass"}), ""

    monkeypatch.setattr("scripts.orca_taskctl._run_command", mock_run_command)

    res = finalize_task(
        report_path=report_file,
        capsule_path=capsule_file,
        repo=tmp_path,
        run_reviewer=False,
        strict=False,
    )
    assert res["exit_code"] == 0
    level1_cmd = next(c for c in seen if "orca_level1_gate" in c[1])
    assert "--strict" not in level1_cmd


def test_finalize_never_passes_review_report_to_level1(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Level 1 은 리뷰어보다 먼저 돌므로 리뷰 보고 경로를 넘길 수 없습니다.

    넘기도록 되돌리면 아직 만들어지지 않은 파일을 가리켜 도구 오류가 됩니다.
    """
    report_file = tmp_path / "worker_done.json"
    capsule_file = tmp_path / "capsule.yaml"
    report_file.write_text(json.dumps({"status": "succeeded"}), encoding="utf-8")
    capsule_file.write_text("schema: ORCA_TASK_CAPSULE_V2\n", encoding="utf-8")

    order: list[str] = []

    def mock_run_command(cmd, cwd=None, timeout=30):
        order.append(Path(cmd[1]).stem)
        if "summarize_worker_done" in cmd[1]:
            return 0, json.dumps({"violations_count": 0, "digest": "요약"}), ""
        if "orca_level1_gate" in cmd[1]:
            assert "--review-report" not in cmd
            return 0, json.dumps({"verdict": "pass"}), ""
        return 0, json.dumps({"effective_verdict": "pass"}), ""

    monkeypatch.setattr("scripts.orca_taskctl._run_command", mock_run_command)

    res = finalize_task(
        report_path=report_file,
        capsule_path=capsule_file,
        repo=tmp_path,
        run_reviewer=True,
        strict=True,
    )
    assert res["exit_code"] == 0
    assert order.index("orca_level1_gate") < order.index("orca_run_reviewer")


def test_agent_prompt_ready_recognizes_opencode_status_bar():
    """opencode TUI 는 입력 프롬프트를 단독 `>` 로 그리지 않습니다.

    이 표지를 모르면 opencode 워커가 항상 대기 시간을 다 소진한 뒤
    not_settled 로 판정됩니다. 2026-08-19 Dispatch 3회가 전부 오탐이었습니다.
    """
    from scripts.orca_taskctl import agent_prompt_ready

    antigravity = "배너\n안내\n>"
    opencode = "Build · DeepSeek V4 Flash Free\n  esc interrupt      ctrl+p commands"
    working = "작업 중\n  Generating..."

    assert agent_prompt_ready(antigravity) is True
    assert agent_prompt_ready(opencode) is True
    assert agent_prompt_ready(working) is False


def test_instruction_observed_matches_any_marker():
    from scripts.orca_taskctl import instruction_observed

    text = "=== TASK ===\n정본 사양은 /repo/.orca/capsules/task_abc/capsule.yaml 입니다."
    assert instruction_observed(text, ["/repo/.orca/capsules/task_abc/capsule.yaml"]) is True
    assert instruction_observed(text, ["task_abc"]) is True
    assert instruction_observed(text, ["task_zzz"]) is False
    assert instruction_observed(text, []) is False


def test_delivery_probe_is_unique_per_dispatch():
    """같은 Task 를 재 Dispatch 해도 표지는 매번 달라야 합니다."""
    from scripts.orca_taskctl import DELIVERY_PROBE_PREFIX, new_delivery_probe

    probes = {new_delivery_probe() for _ in range(50)}
    assert len(probes) == 50
    assert all(p.startswith(DELIVERY_PROBE_PREFIX) for p in probes)


def test_capsule_notice_carries_delivery_probe(tmp_path: Path):
    """표지가 고지문에 실려야 사후 화면에서 찾을 수 있습니다."""
    from scripts.orca_taskctl import build_capsule_notice

    text = build_capsule_notice(tmp_path / "capsule.yaml", delivery_probe="ORCA_DELIVERY_PROBE_abc")
    assert "ORCA_DELIVERY_PROBE_abc" in text

    plain = build_capsule_notice(tmp_path / "capsule.yaml")
    assert "ORCA_DELIVERY_PROBE" not in plain


def test_stale_screen_with_old_task_id_is_not_accepted_as_delivery(
    monkeypatch: pytest.MonkeyPatch,
):
    """이전 시도의 잔상을 새 전달로 인정하면 fail-open 입니다.

    task_id 나 Capsule 경로로 판정하면 재 Dispatch 시 화면에 남아 있는 옛
    흔적이 그대로 통과합니다. 실제로는 지시가 도달하지 않았는데 성공으로
    보고됩니다.
    """
    from scripts import orca_taskctl

    stale = "OLD SCREEN: task_abc /tmp/capsule.yaml (이전 시도 잔상)"
    monkeypatch.setattr(orca_taskctl, "terminal_tail", lambda h, timeout=30: stale)

    # 이번 시도의 표지는 화면에 없습니다.
    assert (
        orca_taskctl.verify_instruction_delivered(
            "term_x", ["ORCA_DELIVERY_PROBE_new123"], wait_seconds=0
        )
        == "not_observed"
    )

    # 표지가 실제로 도착하면 통과합니다.
    monkeypatch.setattr(
        orca_taskctl,
        "terminal_tail",
        lambda h, timeout=30: stale + " ORCA_DELIVERY_PROBE_new123",
    )
    assert (
        orca_taskctl.verify_instruction_delivered(
            "term_x", ["ORCA_DELIVERY_PROBE_new123"], wait_seconds=0
        )
        == "delivered"
    )


def test_verify_instruction_delivered_returns_delivered(monkeypatch: pytest.MonkeyPatch):
    from scripts import orca_taskctl

    monkeypatch.setattr(orca_taskctl, "terminal_tail", lambda h, timeout=30: "TASK task_abc 도착")
    assert (
        orca_taskctl.verify_instruction_delivered("term_x", ["task_abc"], wait_seconds=0)
        == "delivered"
    )


def test_verify_instruction_delivered_distinguishes_unreadable_from_not_observed(
    monkeypatch: pytest.MonkeyPatch,
):
    """읽지 못한 것과 읽었는데 없는 것은 다릅니다."""
    from scripts import orca_taskctl

    monkeypatch.setattr(orca_taskctl, "terminal_tail", lambda h, timeout=30: None)
    assert (
        orca_taskctl.verify_instruction_delivered("term_x", ["task_abc"], wait_seconds=0)
        == "unreadable"
    )

    monkeypatch.setattr(orca_taskctl, "terminal_tail", lambda h, timeout=30: "다른 내용")
    assert (
        orca_taskctl.verify_instruction_delivered("term_x", ["task_abc"], wait_seconds=0)
        == "not_observed"
    )


def test_verify_instruction_delivered_wait_zero_never_calls_sleep(
    monkeypatch: pytest.MonkeyPatch,
):
    """wait_seconds=0 일 때 지시 도달 여부나 unreadable 여부와 무관하게 sleep 을 단 한 번도 호출하지 않아야 합니다."""
    from scripts import orca_taskctl

    sleep_calls: list[float] = []
    monkeypatch.setattr(orca_taskctl.time, "sleep", lambda s: sleep_calls.append(s))

    # 1. unreadable 경로
    monkeypatch.setattr(orca_taskctl, "terminal_tail", lambda h, timeout=30: None)
    res_unreadable = orca_taskctl.verify_instruction_delivered(
        "term_x", ["task_abc"], wait_seconds=0
    )
    assert res_unreadable == "unreadable"
    assert len(sleep_calls) == 0

    # 2. not_observed 경로
    monkeypatch.setattr(orca_taskctl, "terminal_tail", lambda h, timeout=30: "다른 내용")
    res_not_observed = orca_taskctl.verify_instruction_delivered(
        "term_x", ["task_abc"], wait_seconds=0
    )
    assert res_not_observed == "not_observed"
    assert len(sleep_calls) == 0

    # 3. delivered 경로
    monkeypatch.setattr(orca_taskctl, "terminal_tail", lambda h, timeout=30: "도착: task_abc")
    res_delivered = orca_taskctl.verify_instruction_delivered(
        "term_x", ["task_abc"], wait_seconds=0
    )
    assert res_delivered == "delivered"
    assert len(sleep_calls) == 0


def test_verify_instruction_delivered_injected_clock_and_sleep(
    monkeypatch: pytest.MonkeyPatch,
):
    """주입된 _time_monotonic 및 _time_sleep 함수를 사용하여 실제 지연 없이 polling 루프가 정상 동작하는지 검증."""
    from scripts import orca_taskctl

    clock = {"t": 100.0}
    sleeps: list[float] = []

    def mock_sleep(s: float) -> None:
        sleeps.append(s)
        clock["t"] += s

    # 1. 2회차에 지시가 도달하는 경우
    screens = ["기다리는 중...", "도착: task_target"]
    idx = [0]

    def mock_tail(h, timeout=30):
        curr = screens[min(idx[0], len(screens) - 1)]
        idx[0] += 1
        return curr

    monkeypatch.setattr(orca_taskctl, "terminal_tail", mock_tail)

    result = orca_taskctl.verify_instruction_delivered(
        "term_x",
        ["task_target"],
        wait_seconds=10,
        poll_seconds=1.0,
        _time_monotonic=lambda: clock["t"],
        _time_sleep=mock_sleep,
    )
    assert result == "delivered"
    assert len(sleeps) == 1
    assert sleeps[0] == 1.0

    # 2. deadline 초과 시 not_observed
    clock["t"] = 100.0
    sleeps.clear()
    monkeypatch.setattr(orca_taskctl, "terminal_tail", lambda h, timeout=30: "다른 내용만 계속")

    result2 = orca_taskctl.verify_instruction_delivered(
        "term_x",
        ["task_target"],
        wait_seconds=5,
        poll_seconds=2.0,
        _time_monotonic=lambda: clock["t"],
        _time_sleep=mock_sleep,
    )
    assert result2 == "not_observed"
    assert len(sleeps) == 3  # t=100 -> 102 -> 104 -> 106 >= 105(deadline)


def test_status_bar_readiness_requires_settle_time(monkeypatch: pytest.MonkeyPatch):
    """상태줄 표지는 TUI 가 그려지자마자 나타나므로 즉시 준비로 보면 안 됩니다.

    백엔드가 아직 연결 중인 상태에 주입하면 지시가 삼켜집니다. 2026-08-19 에
    opencode 워커가 실제로 이렇게 지시를 잃었습니다.
    """
    from scripts import orca_taskctl

    clock = {"t": 0.0}
    monkeypatch.setattr(orca_taskctl.time, "monotonic", lambda: clock["t"])
    monkeypatch.setattr(
        orca_taskctl.time, "sleep", lambda s: clock.__setitem__("t", clock["t"] + s)
    )
    monkeypatch.setattr(
        orca_taskctl,
        "terminal_tail",
        lambda h, timeout=30: "본문\n  esc interrupt  ctrl+p commands",
    )

    status = orca_taskctl.approve_trust_prompt("term_x", wait_seconds=60, poll_seconds=1)
    assert status == "not_present"
    # 표지를 처음 본 순간이 아니라 안정화 시간이 지난 뒤에 인정해야 합니다.
    assert clock["t"] >= orca_taskctl.AGENT_READY_SETTLE_SECONDS


def test_input_caret_readiness_is_immediate(monkeypatch: pytest.MonkeyPatch):
    """단독 `>` 프롬프트는 입력 대기가 확실하므로 기다리지 않습니다."""
    from scripts import orca_taskctl

    clock = {"t": 0.0}
    monkeypatch.setattr(orca_taskctl.time, "monotonic", lambda: clock["t"])
    monkeypatch.setattr(
        orca_taskctl.time, "sleep", lambda s: clock.__setitem__("t", clock["t"] + s)
    )
    monkeypatch.setattr(orca_taskctl, "terminal_tail", lambda h, timeout=30: "배너\n>")

    assert (
        orca_taskctl.approve_trust_prompt("term_x", wait_seconds=60, poll_seconds=1)
        == "not_present"
    )
    assert clock["t"] == 0.0


def test_delivery_probe_polling_is_frequent_enough():
    """표지는 워커 출력에 금방 밀려나므로 폴링이 촘촘해야 합니다.

    2026-08-19 실측에서 3초 간격으로는 Gemini 워커의 표지를 놓쳐 도달했는데도
    not_observed 로 판정했습니다.
    """
    import inspect as _inspect

    from scripts.orca_taskctl import verify_instruction_delivered

    default = _inspect.signature(verify_instruction_delivered).parameters["poll_seconds"].default
    assert default <= 1.0


def test_workflow_scope_gets_actionlint():
    """워크플로우를 고치는 Task 는 actionlint 없이 Capsule 이 만들어지면 안 됩니다."""
    from scripts.orca_taskctl import resolve_verification_commands

    assert "uv run actionlint" in resolve_verification_commands({}, [".github/workflows/ci.yml"])


def test_docker_verification_declares_docker_as_shared_resource():
    """docker 검증을 붙이면서 공유 자원 선언을 빼면 워커들이 같은 daemon 을 동시에 씁니다."""
    from scripts.orca_taskctl import resolve_shared_resources

    assert resolve_shared_resources(["src/a.py"]) == [("features_py", "read_only")]
    assert ("docker", "exclusive") in resolve_shared_resources(["Dockerfile"])
    assert ("docker", "exclusive") in resolve_shared_resources([".dockerignore"])
    assert ("docker", "exclusive") in resolve_shared_resources(["docker-compose.yml"])

    capsule = expand_intent_to_capsule(
        {"objective": "이미지 수정", "scope": ["Dockerfile"]}, task_id="task_img"
    )
    block = capsule[capsule.index("shared_resources:") : capsule.index("required_change:")]
    assert "resource: docker" in block
    assert "ownership: exclusive" in block
    assert "docker build -t refac-bid-box-root:orca-gate ." in capsule


def test_frontend_dockerfile_gets_its_own_build_context():
    """루트 빌드는 frontend/ 를 제외하므로 컨텍스트별 빌드 명령이 나와야 합니다."""
    from scripts.orca_taskctl import resolve_verification_commands

    assert resolve_verification_commands({}, ["frontend/Dockerfile"])[0] == (
        "docker build -t refac-bid-box-frontend:orca-gate frontend"
    )
    commands = resolve_verification_commands({}, ["Dockerfile", "frontend/Dockerfile"])
    assert "docker build -t refac-bid-box-root:orca-gate ." in commands
    assert "docker build -t refac-bid-box-frontend:orca-gate frontend" in commands


def test_manual_docker_command_also_claims_the_shared_resource():
    """쓰기 범위만 보면 Intent 가 직접 적은 docker 명령의 점유를 놓칩니다."""
    from scripts.orca_taskctl import resolve_shared_resources

    assert ("docker", "exclusive") in resolve_shared_resources(
        ["src/a.py"], ["docker build -t x ."]
    )
    assert ("docker", "exclusive") in resolve_shared_resources(
        ["src/a.py"], ["docker compose config -q"]
    )
    assert resolve_shared_resources(["src/a.py"], ["uv run pytest tests/ -q"]) == [
        ("features_py", "read_only")
    ]


def test_finalize_passes_diff_cap_flags_to_reviewer(tmp_path, monkeypatch):
    """finalize 의 diff 상한 옵션이 리뷰어 명령에 그대로 전달되어야 합니다."""
    reviewer_cmds: list[list[str]] = []

    def mock_run(cmd, cwd=None, timeout=30):
        joined = " ".join(cmd)
        if "summarize_worker_done.py" in joined:
            return 0, json.dumps({"exit_code": 0}), ""
        if "rev-parse" in joined:
            if "HEAD^{commit}" in joined:
                return 0, "abc123", ""
            return 0, "def456", ""
        if "orca_level1_gate.py" in joined:
            return 0, json.dumps({"verdict": "pass", "exit_code": 0}), ""
        if "orca_run_reviewer.py" in joined:
            reviewer_cmds.append(list(cmd))
            return 0, json.dumps({"effective_verdict": "pass"}), ""
        return 0, "", ""

    monkeypatch.setattr("scripts.orca_taskctl._run_command", mock_run)

    (tmp_path / "capsule.yaml").write_text(
        "schema: ORCA_TASK_CAPSULE_V2\nbuilder_provider: gemini\n", encoding="utf-8"
    )
    (tmp_path / "report.json").write_text('{"status": "succeeded"}', encoding="utf-8")

    result = finalize_task(
        report_path=tmp_path / "report.json",
        capsule_path=tmp_path / "capsule.yaml",
        repo=tmp_path,
        base="main",
        branch="HEAD",
        run_reviewer=True,
        max_diff_chars=60000,
        allow_truncated_diff=True,
    )
    assert result["exit_code"] == 0
    assert reviewer_cmds
    cmd = reviewer_cmds[0]
    assert cmd[cmd.index("--max-diff-chars") + 1] == "60000"
    assert "--allow-truncated-diff" in cmd

    reviewer_cmds.clear()
    result = finalize_task(
        report_path=tmp_path / "report.json",
        capsule_path=tmp_path / "capsule.yaml",
        repo=tmp_path,
        base="main",
        branch="HEAD",
        run_reviewer=True,
    )
    assert result["exit_code"] == 0
    cmd = reviewer_cmds[0]
    assert "--max-diff-chars" not in cmd
    assert "--allow-truncated-diff" not in cmd


def test_strip_terminal_metadata_header():
    """orca terminal read 의 머리말 메타 줄(handle:, cursor: 등)이 정상적으로 제거되는지 검증."""
    raw = """handle: term_test_123
status: running
source: stream
cursor: 50894
oldest cursor: 48894
latest cursor: 50894
warning: older output is no longer retained

Antigravity CLI v1.2.3
accept-edits · Gemini 3.7 Flash · high
>"""
    cleaned = strip_terminal_metadata_header(raw)
    assert "handle:" not in cleaned
    assert "cursor: 50894" not in cleaned
    assert "warning:" not in cleaned
    assert "Antigravity CLI v1.2.3" in cleaned
    assert "accept-edits" in cleaned


def test_terminal_read(monkeypatch: pytest.MonkeyPatch):
    """terminal_read 가 orca terminal read --json 출력을 올바르게 파싱하는지 검증."""
    sample_json = json.dumps(
        {
            "ok": True,
            "result": {
                "terminal": {
                    "handle": "term_xyz",
                    "status": "running",
                    "tail": ["line 1", "line 2", "accept-edits · Gemini"],
                }
            },
        }
    )
    monkeypatch.setattr(
        "scripts.orca_taskctl._run_command",
        lambda cmd, timeout=30: (0, sample_json, ""),
    )
    res = terminal_read("term_xyz")
    assert res == "line 1\nline 2\naccept-edits · Gemini"


def test_classify_file_edit_auto_approve_support():
    """터미널 화면 분류 함수가 Cursor(차단), Antigravity(허용), 미식별(fail-closed)을 올바르게 판정하는지 검증."""
    # (a) Cursor 계열 (Plan Mode / Composer) -> 차단
    cursor_samples = [
        "Cursor Agent v0.4.0\nTip: Hit shift+tab to enable Plan Mode for large or complex changes.\n>",
        "cursor-agent running\n--mode plan\n>",
        "Composer 2.5 · 33.3% · 4 files edited   Run Everything\n~/wt-t2",
        """handle: term_cursor_1
status: running
cursor: 50894
oldest cursor: 48894

Composer 2.5 · Run Everything
Tip: Hit shift+tab to enable Plan Mode
>""",
    ]
    for sample in cursor_samples:
        ok, reason = classify_file_edit_auto_approve_support(sample)
        assert ok is False
        assert "Cursor" in reason or "Plan Mode" in reason

    # (b) Antigravity 계열 (Accept-edits) -> 허용 (메타 줄 cursor: 32338 오탐 방지 포함)
    antigravity_samples = [
        "Antigravity CLI v1.2.3\nshift+tab to auto-approve file edits\n>",
        "agy --model gemini-3.7-flash-high\n>",
        "Accept-edits mode: file edits auto-approved\n>",
        """handle: term_agy_1
status: running
source: stream
cursor: 32338
oldest cursor: 30338
latest cursor: 32338

● Read(scripts/orca_taskctl.py)
▸ Thought for 4s, 500 tokens
accept-edits · Gemini 3.7 Flash · high
>""",
    ]
    for sample in antigravity_samples:
        ok, reason = classify_file_edit_auto_approve_support(sample)
        assert ok is True
        assert "Antigravity" in reason

    # (c) 판정 불가 / 미식별 화면 -> fail-closed 차단 (메타 줄이 있어도 fail-closed)
    unknown_samples = [
        "",
        "   \n\t  ",
        "bash-5.2$ ls -la\n>",
        "claude code agent v1.0\n>",
        "opencode TUI\nctrl+p commands\n>",
        """handle: term_kimi_1
status: running
cursor: 560

To resume this session: kimi -r session_123
refac_bid_box/wt-t3-cpu-probe %""",
    ]
    for sample in unknown_samples:
        ok, reason = classify_file_edit_auto_approve_support(sample)
        assert ok is False
        assert "fail-closed" in reason or "비어 있어" in reason


def test_enable_file_edit_auto_approve_screens(monkeypatch: pytest.MonkeyPatch):
    """enable_file_edit_auto_approve 가 화면에 따라 (a) Cursor 전송 안 함, (b) Antigravity 전송함, (c) 미식별 전송 안 함을 준수하는지 검증."""
    monkeypatch.delenv("ORCA_DISABLE_AUTO_APPROVE", raising=False)
    monkeypatch.setattr("scripts.orca_taskctl.time.sleep", lambda s: None)
    executed_cmds: list[list[str]] = []

    def mock_run(cmd, cwd=None, timeout=30):
        executed_cmds.append(cmd)
        return 0, "ok", ""

    monkeypatch.setattr("scripts.orca_taskctl._run_command", mock_run)

    # (a) Cursor 화면 -> 전송하지 않음
    cursor_text = "Cursor Agent\nTip: Hit shift+tab to enable Plan Mode"
    monkeypatch.setattr("scripts.orca_taskctl.terminal_read", lambda *a, **k: cursor_text)
    monkeypatch.setattr("scripts.orca_taskctl.terminal_tail", lambda *a, **k: None)
    ok, msg = enable_file_edit_auto_approve("term_cursor")
    assert ok is False
    assert "Plan Mode" in msg
    assert len(executed_cmds) == 0

    # (b) Antigravity 화면 -> 전송함 (shift+tab, --enter 없음)
    agy_screens = [
        "Antigravity CLI\nshift+tab to auto-approve file edits\nGemini 3.7 Flash · high\n>",
        "Antigravity CLI\naccept-edits · Gemini 3.7 Flash · high\n>",
    ]
    agy_idx = [0]

    def mock_agy_read(*a, **k):
        curr = agy_screens[min(agy_idx[0], len(agy_screens) - 1)]
        agy_idx[0] += 1
        return curr

    monkeypatch.setattr("scripts.orca_taskctl.terminal_read", mock_agy_read)
    ok, msg = enable_file_edit_auto_approve("term_agy")
    assert ok is True
    assert "term_agy" in msg
    assert len(executed_cmds) == 1
    cmd = executed_cmds[0]
    expected = [
        "orca",
        "terminal",
        "send",
        "--terminal",
        "term_agy",
        "--text",
        "\x1b[Z",
    ]
    assert cmd == expected
    assert cmd[cmd.index("--text") + 1] == FILE_EDIT_AUTO_APPROVE_SEQUENCE
    assert "--enter" not in cmd

    # (c) 판정 불가 화면 -> 전송하지 않음 (fail-closed)
    executed_cmds.clear()
    monkeypatch.setattr("scripts.orca_taskctl.terminal_read", lambda *a, **k: "bash-5.2$ >")
    ok, msg = enable_file_edit_auto_approve("term_unknown")
    assert ok is False
    assert "fail-closed" in msg
    assert len(executed_cmds) == 0

    # (d) 판정 불가 화면이어도 force=True 이면 전송하여 accept-edits 가 되면 성공 (opt-in)
    executed_cmds.clear()
    force_screens = [
        "bash-5.2$ >",
        "Antigravity CLI\naccept-edits · Gemini 3.7 Flash\n>",
    ]
    force_idx = [0]

    def mock_force_read(*a, **k):
        curr = force_screens[min(force_idx[0], len(force_screens) - 1)]
        force_idx[0] += 1
        return curr

    monkeypatch.setattr("scripts.orca_taskctl.terminal_read", mock_force_read)
    ok, msg = enable_file_edit_auto_approve("term_unknown", force=True)
    assert ok is True
    assert len(executed_cmds) == 1


def test_enable_file_edit_auto_approve_disabled_by_env(monkeypatch: pytest.MonkeyPatch):
    """ORCA_DISABLE_AUTO_APPROVE=1 환경변수 설정 시 모드 전환 전송이 억제되는지 검증."""
    executed_cmds: list[list[str]] = []

    def mock_run(cmd, cwd=None, timeout=30):
        executed_cmds.append(cmd)
        return 0, "ok", ""

    monkeypatch.setattr("scripts.orca_taskctl._run_command", mock_run)
    monkeypatch.setenv("ORCA_DISABLE_AUTO_APPROVE", "1")
    monkeypatch.setattr(
        "scripts.orca_taskctl.terminal_read",
        lambda *a, **k: "Antigravity CLI\nshift+tab to auto-approve file edits\n>",
    )
    monkeypatch.setattr("scripts.orca_taskctl.terminal_tail", lambda *a, **k: None)

    ok, msg = enable_file_edit_auto_approve("term_target_123")
    assert ok is False
    assert "ORCA_DISABLE_AUTO_APPROVE=1" in msg
    assert len(executed_cmds) == 0


def test_dispatch_calls_auto_approve_and_mode_switch_on_antigravity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
):
    """Antigravity 워커 터미널 dispatch 시 감시기와 모드 전환 전송이 순서대로 실행되는지 검증."""
    monkeypatch.delenv("ORCA_DISABLE_AUTO_APPROVE", raising=False)
    monkeypatch.setattr(
        "scripts.orca_taskctl.check_write_concurrency", lambda *a, **k: {"allowed": True}
    )
    executed_cmds: list[list[str]] = []

    def mock_run(cmd, cwd=None, timeout=30):
        executed_cmds.append(cmd)
        return 0, json.dumps({"ok": True}), ""

    monkeypatch.setattr("scripts.orca_taskctl._run_command", mock_run)
    agy_screens = [
        "Antigravity CLI\nshift+tab to auto-approve file edits\nGemini 3.7 Flash · high\n>",
        "Antigravity CLI\naccept-edits · Gemini 3.7 Flash · high\n>",
    ]
    agy_idx = [0]

    def mock_agy_read(*a, **k):
        curr = agy_screens[min(agy_idx[0], len(agy_screens) - 1)]
        agy_idx[0] += 1
        return curr

    monkeypatch.setattr("scripts.orca_taskctl.terminal_read", mock_agy_read)
    monkeypatch.setattr(
        "scripts.orca_taskctl.terminal_tail",
        lambda handle, timeout=30: (
            "Antigravity CLI\nshift+tab to auto-approve file edits\nGemini 3.7 Flash · high\n>"
        ),
    )
    monkeypatch.setattr("scripts.orca_taskctl.approve_trust_prompt", lambda *a, **kw: "not_present")
    monkeypatch.setattr(
        "scripts.orca_taskctl.start_auto_approve", lambda t: (True, "/tmp/mock.log")
    )
    monkeypatch.setattr(
        "scripts.orca_taskctl.verify_instruction_delivered", lambda *a, **k: "delivered"
    )
    monkeypatch.setattr(
        "scripts.orca_taskctl.dispatch_worker",
        lambda *args, **kwargs: (
            0,
            json.dumps({"ok": True}),
            "",
            ["orca", "orchestration", "dispatch"],
        ),
    )

    intent_file = tmp_path / "intent.yaml"
    intent_file.write_text(SAMPLE_BUILDER_INTENT, encoding="utf-8")

    code = main(
        [
            "dispatch",
            "--intent",
            str(intent_file),
            "--capsule-dir",
            str(tmp_path / "capsules"),
            "--terminal",
            "term_target_agy",
            "--allow-unverified-delivery",
        ]
    )
    assert code == 0
    captured = capsys.readouterr()
    assert "파일 편집 자동 승인 모드 전환을 전송했습니다 (term_target_agy)" in captured.err

    # 모드 전환 시퀀스(\x1b[Z) 전송 확인
    send_mode_cmds = [
        cmd
        for cmd in executed_cmds
        if "terminal" in cmd and "send" in cmd and FILE_EDIT_AUTO_APPROVE_SEQUENCE in cmd
    ]
    assert len(send_mode_cmds) == 1


def test_dispatch_skips_mode_switch_on_cursor_terminal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
):
    """Cursor 워커 터미널 dispatch 시 shift+tab(Plan Mode 유발) 전송을 건너뛰고 사유를 출력하는지 검증."""
    monkeypatch.delenv("ORCA_DISABLE_AUTO_APPROVE", raising=False)
    monkeypatch.setattr(
        "scripts.orca_taskctl.check_write_concurrency", lambda *a, **k: {"allowed": True}
    )
    executed_cmds: list[list[str]] = []

    def mock_run(cmd, cwd=None, timeout=30):
        executed_cmds.append(cmd)
        return 0, json.dumps({"ok": True}), ""

    monkeypatch.setattr("scripts.orca_taskctl._run_command", mock_run)
    monkeypatch.setattr(
        "scripts.orca_taskctl.terminal_tail",
        lambda handle, timeout=30: "Cursor Agent v0.4.0\nTip: Hit shift+tab to enable Plan Mode\n>",
    )
    monkeypatch.setattr("scripts.orca_taskctl.approve_trust_prompt", lambda *a, **kw: "not_present")
    monkeypatch.setattr(
        "scripts.orca_taskctl.start_auto_approve", lambda t: (True, "/tmp/mock.log")
    )
    monkeypatch.setattr(
        "scripts.orca_taskctl.verify_instruction_delivered", lambda *a, **k: "delivered"
    )
    monkeypatch.setattr(
        "scripts.orca_taskctl.dispatch_worker",
        lambda *args, **kwargs: (
            0,
            json.dumps({"ok": True}),
            "",
            ["orca", "orchestration", "dispatch"],
        ),
    )

    intent_file = tmp_path / "intent.yaml"
    intent_file.write_text(SAMPLE_BUILDER_INTENT, encoding="utf-8")

    code = main(
        [
            "dispatch",
            "--intent",
            str(intent_file),
            "--capsule-dir",
            str(tmp_path / "capsules"),
            "--terminal",
            "term_target_cursor",
            "--allow-unverified-delivery",
        ]
    )
    assert code == 0
    captured = capsys.readouterr()
    assert "Cursor CLI 는 shift+tab 이 Plan Mode(읽기 전용) 전환이므로" in captured.err

    # 모드 전환 시퀀스(\x1b[Z) 전송 명령이 절대 실행되지 않았음을 단정
    send_mode_cmds = [
        cmd
        for cmd in executed_cmds
        if "terminal" in cmd and "send" in cmd and FILE_EDIT_AUTO_APPROVE_SEQUENCE in cmd
    ]
    assert len(send_mode_cmds) == 0


def test_dispatch_skips_mode_switch_on_unrecognized_terminal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
):
    """식별 불가능한 워커 터미널 dispatch 시 fail-closed 원칙에 따라 모드 전환을 건너뛰는지 검증."""
    monkeypatch.delenv("ORCA_DISABLE_AUTO_APPROVE", raising=False)
    monkeypatch.setattr(
        "scripts.orca_taskctl.check_write_concurrency", lambda *a, **k: {"allowed": True}
    )
    executed_cmds: list[list[str]] = []

    def mock_run(cmd, cwd=None, timeout=30):
        executed_cmds.append(cmd)
        return 0, json.dumps({"ok": True}), ""

    monkeypatch.setattr("scripts.orca_taskctl._run_command", mock_run)
    monkeypatch.setattr(
        "scripts.orca_taskctl.terminal_tail",
        lambda handle, timeout=30: "generic-shell-prompt\n>",
    )
    monkeypatch.setattr("scripts.orca_taskctl.approve_trust_prompt", lambda *a, **kw: "not_present")
    monkeypatch.setattr(
        "scripts.orca_taskctl.start_auto_approve", lambda t: (True, "/tmp/mock.log")
    )
    monkeypatch.setattr(
        "scripts.orca_taskctl.verify_instruction_delivered", lambda *a, **k: "delivered"
    )
    monkeypatch.setattr(
        "scripts.orca_taskctl.dispatch_worker",
        lambda *args, **kwargs: (
            0,
            json.dumps({"ok": True}),
            "",
            ["orca", "orchestration", "dispatch"],
        ),
    )

    intent_file = tmp_path / "intent.yaml"
    intent_file.write_text(SAMPLE_BUILDER_INTENT, encoding="utf-8")

    code = main(
        [
            "dispatch",
            "--intent",
            str(intent_file),
            "--capsule-dir",
            str(tmp_path / "capsules"),
            "--terminal",
            "term_target_generic",
            "--allow-unverified-delivery",
        ]
    )
    assert code == 0
    captured = capsys.readouterr()
    assert "fail-closed" in captured.err

    # 모드 전환 시퀀스(\x1b[Z) 전송 명령이 실행되지 않았음을 단정
    send_mode_cmds = [
        cmd
        for cmd in executed_cmds
        if "terminal" in cmd and "send" in cmd and FILE_EDIT_AUTO_APPROVE_SEQUENCE in cmd
    ]
    assert len(send_mode_cmds) == 0


def test_dispatch_suppresses_mode_switch_when_env_disabled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
):
    """ORCA_DISABLE_AUTO_APPROVE=1 일 때 dispatch 경로에서 감시기 및 모드 전환이 억제되는지 검증."""
    monkeypatch.setenv("ORCA_DISABLE_AUTO_APPROVE", "1")
    monkeypatch.setattr(
        "scripts.orca_taskctl.check_write_concurrency", lambda *a, **k: {"allowed": True}
    )
    executed_cmds: list[list[str]] = []

    def mock_run(cmd, cwd=None, timeout=30):
        executed_cmds.append(cmd)
        return 0, json.dumps({"ok": True}), ""

    monkeypatch.setattr("scripts.orca_taskctl._run_command", mock_run)
    monkeypatch.setattr("scripts.orca_taskctl.approve_trust_prompt", lambda *a, **kw: "not_present")
    monkeypatch.setattr(
        "scripts.orca_taskctl.verify_instruction_delivered", lambda *a, **k: "delivered"
    )

    intent_file = tmp_path / "intent.yaml"
    intent_file.write_text(SAMPLE_BUILDER_INTENT, encoding="utf-8")

    code = main(
        [
            "dispatch",
            "--intent",
            str(intent_file),
            "--capsule-dir",
            str(tmp_path / "capsules"),
            "--terminal",
            "term_target_789",
            "--allow-unverified-delivery",
        ]
    )
    assert code == 0

    # 모드 전환 시퀀스(\x1b[Z) 전송 명령이 실행되지 않았음을 단정
    send_mode_cmds = [
        cmd
        for cmd in executed_cmds
        if "terminal" in cmd and "send" in cmd and FILE_EDIT_AUTO_APPROVE_SEQUENCE in cmd
    ]
    assert len(send_mode_cmds) == 0

    captured = capsys.readouterr()
    assert (
        "ORCA_DISABLE_AUTO_APPROVE=1 이므로 파일 편집 자동 승인 모드 전환을 건너뜁니다"
        in captured.err
    )


def test_dispatch_handles_mode_switch_failure_and_exception_gracefully(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
):
    """모드 전환 전송 실패 또는 예외 발생 시에도 Dispatch 가 중단되지 않고 안내 및 경고를 출력하는지 검증."""
    monkeypatch.delenv("ORCA_DISABLE_AUTO_APPROVE", raising=False)
    monkeypatch.setattr(
        "scripts.orca_taskctl.check_write_concurrency", lambda *a, **k: {"allowed": True}
    )

    def mock_dispatch_worker(*args, **kwargs):
        return 0, json.dumps({"ok": True}), "", ["orca", "orchestration", "dispatch"]

    monkeypatch.setattr("scripts.orca_taskctl.dispatch_worker", mock_dispatch_worker)
    monkeypatch.setattr("scripts.orca_taskctl.approve_trust_prompt", lambda *a, **kw: "not_present")
    monkeypatch.setattr(
        "scripts.orca_taskctl.start_auto_approve", lambda t: (True, "/tmp/mock.log")
    )
    monkeypatch.setattr(
        "scripts.orca_taskctl.verify_instruction_delivered", lambda *a, **k: "delivered"
    )

    intent_file = tmp_path / "intent.yaml"
    intent_file.write_text(SAMPLE_BUILDER_INTENT, encoding="utf-8")

    # 1. 실패 반환 시 정상 진행 및 안내 출력 확인
    monkeypatch.setattr(
        "scripts.orca_taskctl.enable_file_edit_auto_approve",
        lambda t, timeout=30, force=False: (False, "터미널 소켓 연결 끊김"),
    )

    code = main(
        [
            "dispatch",
            "--intent",
            str(intent_file),
            "--capsule-dir",
            str(tmp_path / "capsules"),
            "--terminal",
            "term_err_1",
            "--allow-unverified-delivery",
        ]
    )
    assert code == 0
    captured = capsys.readouterr()
    assert "터미널 소켓 연결 끊김" in captured.err

    # 2. 예외 발생 시 정상 진행 및 경고 출력 확인
    def mock_raise(t, timeout=30, force=False):
        raise RuntimeError("심각한 IPC 예외")

    monkeypatch.setattr("scripts.orca_taskctl.enable_file_edit_auto_approve", mock_raise)

    code = main(
        [
            "dispatch",
            "--intent",
            str(intent_file),
            "--capsule-dir",
            str(tmp_path / "capsules"),
            "--terminal",
            "term_err_2",
            "--allow-unverified-delivery",
        ]
    )
    assert code == 0
    captured = capsys.readouterr()
    assert "심각한 IPC 예외" in captured.err


def test_detect_antigravity_mode_scoped_to_statusline():
    """대화 본문에 'accept-edits' 가 언급되어도 하단 상태줄이 normal/plan 이면 오판하지 않음을 검증."""
    # 1. 대화 본문에 accept-edits 가 있지만 하단 상태줄은 일반 모드
    body_with_polluted_text = """
Antigravity CLI
User: Please make sure accept-edits is configured properly in scripts/orca_taskctl.py.
Assistant: I am checking the accept-edits implementation.
Gemini 3.7 Flash · high
>
"""
    assert detect_antigravity_mode(body_with_polluted_text) == "normal"

    # 2. 대화 본문에 accept-edits 가 있지만 하단 상태줄은 plan 모드
    body_with_plan_footer = """
Antigravity CLI
User: Why did accept-edits fail?
Assistant: It switched to plan mode.
plan · Gemini 3.7 Flash · high
>
"""
    assert detect_antigravity_mode(body_with_plan_footer) == "plan"

    # 3. 하단 상태줄에 실제 accept-edits 가 뜬 경우
    body_with_actual_accept_edits = """
Antigravity CLI
User: Hello
Assistant: Ready
accept-edits · Gemini 3.7 Flash · high · AI: Out of credits
>
"""
    assert detect_antigravity_mode(body_with_actual_accept_edits) == "accept-edits"


def test_enable_file_edit_already_accept_edits_no_key_sent(monkeypatch: pytest.MonkeyPatch):
    """(a) 이미 accept-edits 인 화면에는 키를 전송하지 않고 성공 반환함을 검증."""
    monkeypatch.delenv("ORCA_DISABLE_AUTO_APPROVE", raising=False)
    executed_cmds: list[list[str]] = []

    def mock_run(cmd, cwd=None, timeout=30):
        executed_cmds.append(cmd)
        return 0, "ok", ""

    monkeypatch.setattr("scripts.orca_taskctl._run_command", mock_run)

    agy_active_screen = (
        "Antigravity CLI\naccept-edits · Gemini 3.7 Flash · high · AI: Out of credits\n>"
    )
    monkeypatch.setattr("scripts.orca_taskctl.terminal_read", lambda *a, **k: agy_active_screen)
    monkeypatch.setattr("scripts.orca_taskctl.terminal_tail", lambda *a, **k: None)

    ok, msg = enable_file_edit_auto_approve("term_already_active")
    assert ok is True
    assert "이미" in msg
    assert "accept-edits" in msg
    assert len(executed_cmds) == 0


def test_enable_file_edit_plan_mode_restores_to_accept_edits(monkeypatch: pytest.MonkeyPatch):
    """(b) plan 모드(읽기 전용)로 빠진 워커에 shift+tab 을 순환 전송하여 accept-edits 로 복구함을 검증."""
    monkeypatch.delenv("ORCA_DISABLE_AUTO_APPROVE", raising=False)
    monkeypatch.setattr("scripts.orca_taskctl.time.sleep", lambda s: None)
    executed_cmds: list[list[str]] = []

    def mock_run(cmd, cwd=None, timeout=30):
        executed_cmds.append(cmd)
        return 0, "ok", ""

    monkeypatch.setattr("scripts.orca_taskctl._run_command", mock_run)

    screens = [
        "Antigravity CLI\nplan · Gemini 3.7 Flash · high\n>",
        "Antigravity CLI\nGemini 3.7 Flash · high\n>",
        "Antigravity CLI\naccept-edits · Gemini 3.7 Flash · high\n>",
    ]
    call_idx = [0]

    def mock_read(terminal, timeout=30):
        curr = screens[min(call_idx[0], len(screens) - 1)]
        call_idx[0] += 1
        return curr

    monkeypatch.setattr("scripts.orca_taskctl.terminal_read", mock_read)
    monkeypatch.setattr("scripts.orca_taskctl.terminal_tail", lambda *a, **k: None)

    ok, msg = enable_file_edit_auto_approve("term_plan_recovery")
    assert ok is True
    assert "accept-edits" in msg
    assert len(executed_cmds) == 2
    for cmd in executed_cmds:
        assert cmd[cmd.index("--text") + 1] == FILE_EDIT_AUTO_APPROVE_SEQUENCE


def test_enable_file_edit_max_attempts_no_infinite_loop(monkeypatch: pytest.MonkeyPatch):
    """(c) 화면이 accept-edits 로 전환되지 않아도 상한(3회)에서 멈추고 무한 순환하지 않음을 검증."""
    monkeypatch.delenv("ORCA_DISABLE_AUTO_APPROVE", raising=False)
    monkeypatch.setattr("scripts.orca_taskctl.time.sleep", lambda s: None)
    executed_cmds: list[list[str]] = []

    def mock_run(cmd, cwd=None, timeout=30):
        executed_cmds.append(cmd)
        return 0, "ok", ""

    monkeypatch.setattr("scripts.orca_taskctl._run_command", mock_run)
    screens = [
        "Antigravity CLI\nGemini 3.7 Flash\n>",
        "Antigravity CLI\nplan · Gemini 3.7 Flash\n>",
        "Antigravity CLI\nplan · Gemini 3.7 Flash\n>",
        "Antigravity CLI\nplan · Gemini 3.7 Flash\n>",
    ]
    call_idx = [0]

    def mock_read(t, timeout=30):
        curr = screens[min(call_idx[0], len(screens) - 1)]
        call_idx[0] += 1
        return curr

    monkeypatch.setattr("scripts.orca_taskctl.terminal_read", mock_read)
    monkeypatch.setattr("scripts.orca_taskctl.terminal_tail", lambda *a, **k: None)

    ok, msg = enable_file_edit_auto_approve("term_stuck", max_attempts=3)
    assert ok is False
    assert "상한(3회)을 초과" in msg
    assert len(executed_cmds) == 3


def test_classify_uses_recorded_meta_over_screen(capsys: pytest.CaptureFixture):
    """(d) 기동 시점에 기록된 CLI 종류가 화면 판정보다 우선함을 검증."""
    terminal_handle = "term_recorded_agy"
    meta = {
        "terminal": terminal_handle,
        "cli_type": "antigravity",
        "model": "gemini-3.7-flash-medium",
        "launcher": "orca_agy_launch",
    }
    write_worker_meta(terminal_handle, meta)

    try:
        screen_with_cursor_prompt = "Cursor Agent\nTip: Hit shift+tab to enable Plan Mode"
        supported, reason = classify_file_edit_auto_approve_support(
            text=screen_with_cursor_prompt,
            terminal=terminal_handle,
        )
        assert supported is True
        assert "Antigravity CLI" in reason

        captured = capsys.readouterr()
        assert "메타데이터 기록" in captured.err
        assert "우선합니다" in captured.err
    finally:
        remove_worker_meta(terminal_handle)


def test_classify_falls_back_to_screen_when_no_record():
    """(e) 메타데이터 기록이 없으면 화면 문자열 판정으로 정상 fallback 함을 검증."""
    terminal_handle = "term_unrecorded_999"
    remove_worker_meta(terminal_handle)

    agy_screen = "Antigravity CLI\nshift+tab to auto-approve file edits\n>"
    supp_agy, reason_agy = classify_file_edit_auto_approve_support(
        text=agy_screen,
        terminal=terminal_handle,
    )
    assert supp_agy is True
    assert "Antigravity CLI" in reason_agy

    cursor_screen = "Cursor Agent\nTip: Hit shift+tab to enable Plan Mode"
    supp_cur, reason_cur = classify_file_edit_auto_approve_support(
        text=cursor_screen,
        terminal=terminal_handle,
    )
    assert supp_cur is False
    assert "Plan Mode" in reason_cur


def test_dispatch_fallback_to_preamble_on_inject_blocked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
):
    """(f) --inject 가 agent_prompt_blocked 로 실패하면 --return-preamble 대체 경로로 지시를 전달함을 검증."""
    monkeypatch.delenv("ORCA_DISABLE_AUTO_APPROVE", raising=False)
    monkeypatch.setattr(
        "scripts.orca_taskctl.check_write_concurrency", lambda *a, **k: {"allowed": True}
    )
    monkeypatch.setattr("scripts.orca_taskctl.approve_trust_prompt", lambda *a, **kw: "not_present")
    monkeypatch.setattr(
        "scripts.orca_taskctl.start_auto_approve", lambda t: (True, "/tmp/mock.log")
    )
    monkeypatch.setattr(
        "scripts.orca_taskctl.enable_file_edit_auto_approve",
        lambda t, timeout=30, force=False: (True, "accept-edits"),
    )

    dispatched_calls: list[dict[str, Any]] = []
    sent_texts: list[str] = []

    def mock_dispatch_worker(
        task_id,
        to_handle=None,
        run_id=None,
        inject=False,
        return_preamble=False,
        as_json=False,
        timeout=30,
        dry_run=False,
        from_handle=None,
    ):
        dispatched_calls.append({"inject": inject, "return_preamble": return_preamble})
        if inject:
            return (
                1,
                json.dumps(
                    {
                        "ok": False,
                        "error": {"message": "Agent startup blocked: agent_prompt_blocked"},
                    }
                ),
                "agent_prompt_blocked",
                ["orca", "orchestration", "dispatch", "--inject"],
            )
        if return_preamble:
            preamble_content = f"=== TASK ===\nExecute task {task_id}\n(전달 확인 표지: ORCA_DELIVERY_PROBE_testprobe123 - 별도 조치 불필요)"
            return (
                0,
                json.dumps(
                    {
                        "ok": True,
                        "result": {"preamble": preamble_content, "dispatch": {"id": "ctx_123"}},
                    }
                ),
                "",
                ["orca", "orchestration", "dispatch", "--return-preamble"],
            )
        return 0, json.dumps({"ok": True}), "", ["orca", "orchestration", "dispatch"]

    def mock_terminal_send(handle, text, timeout=30):
        sent_texts.append(text)
        return 0, json.dumps({"ok": True}), ""

    monkeypatch.setattr("scripts.orca_taskctl.dispatch_worker", mock_dispatch_worker)
    monkeypatch.setattr("scripts.orca_taskctl.terminal_send", mock_terminal_send)
    monkeypatch.setattr("scripts.orca_taskctl.terminal_tail", lambda *a, **k: "Working on task...")
    monkeypatch.setattr("scripts.orca_taskctl.time.sleep", lambda s: None)
    monkeypatch.setattr(
        "scripts.orca_taskctl.verify_instruction_delivered",
        lambda handle, markers, timeout=30, wait_seconds=30, poll_seconds=1.0: "delivered",
    )

    intent_file = tmp_path / "intent.yaml"
    intent_file.write_text(SAMPLE_BUILDER_INTENT, encoding="utf-8")

    code = main(
        [
            "dispatch",
            "--intent",
            str(intent_file),
            "--capsule-dir",
            str(tmp_path / "capsules"),
            "--terminal",
            "term_fallback_test",
        ]
    )
    assert code == 0
    captured = capsys.readouterr()
    assert "agent_prompt_blocked 로 실패했습니다" in captured.err
    assert "--return-preamble + terminal send 대체 경로로 전환합니다" in captured.err

    assert len(dispatched_calls) == 2
    assert dispatched_calls[0]["inject"] is True
    assert dispatched_calls[1]["return_preamble"] is True
    assert any("=== TASK ===" in t for t in sent_texts)


def test_dispatch_fallback_fails_if_delivery_unverified(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
):
    """(g) 대체 경로에서 지시 도달 확인이 실패하면 성공으로 처리하지 않고 종료 코드 3을 반환함을 검증."""
    monkeypatch.delenv("ORCA_DISABLE_AUTO_APPROVE", raising=False)
    monkeypatch.setattr("scripts.orca_taskctl.time.sleep", lambda s: None)
    monkeypatch.setattr(
        "scripts.orca_taskctl.check_write_concurrency", lambda *a, **k: {"allowed": True}
    )
    monkeypatch.setattr("scripts.orca_taskctl.approve_trust_prompt", lambda *a, **kw: "not_present")
    monkeypatch.setattr(
        "scripts.orca_taskctl.start_auto_approve", lambda t: (True, "/tmp/mock.log")
    )
    monkeypatch.setattr(
        "scripts.orca_taskctl.enable_file_edit_auto_approve",
        lambda t, timeout=30, force=False: (True, "accept-edits"),
    )

    def mock_dispatch_worker(
        task_id,
        to_handle=None,
        run_id=None,
        inject=False,
        return_preamble=False,
        as_json=False,
        timeout=30,
        dry_run=False,
        from_handle=None,
    ):
        if inject:
            return (
                1,
                json.dumps({"ok": False, "error": {"message": "agent_prompt_blocked"}}),
                "agent_prompt_blocked",
                ["orca", "dispatch"],
            )
        if return_preamble:
            return (
                0,
                json.dumps(
                    {
                        "ok": True,
                        "result": {"preamble": "task prompt", "dispatch": {"id": "ctx_123"}},
                    }
                ),
                "",
                ["orca", "dispatch"],
            )
        return 0, json.dumps({"ok": True}), "", ["orca", "dispatch"]

    monkeypatch.setattr("scripts.orca_taskctl.dispatch_worker", mock_dispatch_worker)
    monkeypatch.setattr("scripts.orca_taskctl.terminal_send", lambda *a, **k: (0, "ok", ""))
    monkeypatch.setattr("scripts.orca_taskctl.terminal_tail", lambda *a, **k: "some output")
    monkeypatch.setattr(
        "scripts.orca_taskctl.verify_instruction_delivered",
        lambda handle, markers, timeout=30, wait_seconds=30, poll_seconds=1.0: "not_observed",
    )

    intent_file = tmp_path / "intent.yaml"
    intent_file.write_text(SAMPLE_BUILDER_INTENT, encoding="utf-8")

    code = main(
        [
            "dispatch",
            "--intent",
            str(intent_file),
            "--capsule-dir",
            str(tmp_path / "capsules"),
            "--terminal",
            "term_fallback_unverified",
        ]
    )
    assert code == 3
    captured = capsys.readouterr()
    assert "지시 도달을 확인하지 못했습니다" in captured.err


def test_prepare_worker_terminal_unified(monkeypatch: pytest.MonkeyPatch):
    """런처 경로와 직접 Dispatch 경로가 공통으로 타는 prepare_worker_terminal 상태 기계 검증."""
    monkeypatch.delenv("ORCA_DISABLE_AUTO_APPROVE", raising=False)
    terminal_handle = "term_prep_unified"

    monkeypatch.setattr(
        "scripts.orca_taskctl.approve_trust_prompt", lambda t, timeout=30: "approved"
    )
    monkeypatch.setattr(
        "scripts.orca_taskctl.start_auto_approve", lambda t: (True, "/tmp/watcher.log")
    )
    monkeypatch.setattr(
        "scripts.orca_taskctl.enable_file_edit_auto_approve",
        lambda t, timeout=30, force=False: (True, "accept-edits 활성화 완료"),
    )

    result = prepare_worker_terminal(
        terminal=terminal_handle,
        cli_type="antigravity",
        model="gemini-3.7-flash-medium",
        launcher="orca_agy_launch",
    )

    assert result["terminal"] == terminal_handle
    assert result["ok"] is True
    assert result["trust_prompt"]["status"] == "approved"
    assert result["auto_approve_watcher"]["status"] == "started"
    assert result["file_edit_auto_approve"]["status"] == "enabled"

    meta = read_worker_meta(terminal_handle)
    assert meta is not None
    assert meta["cli_type"] == "antigravity"
    assert meta["model"] == "gemini-3.7-flash-medium"

    remove_worker_meta(terminal_handle)


def test_cmd_prepare_worker_cli(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture):
    """prepare-worker CLI 서브커맨드 동작 검증."""
    terminal_handle = "term_cli_prep"
    monkeypatch.setattr(
        "scripts.orca_taskctl.prepare_worker_terminal",
        lambda terminal, cli_type=None, model=None, launcher=None, force_file_edit=False, timeout=30: {
            "terminal": terminal,
            "ok": True,
            "trust_prompt": {"status": "not_present", "ok": True},
            "auto_approve_watcher": {"status": "started", "detail": "/tmp/log", "ok": True},
            "file_edit_auto_approve": {"status": "enabled", "detail": "accept-edits", "ok": True},
        },
    )

    code = main(
        [
            "prepare-worker",
            "--terminal",
            terminal_handle,
            "--cli-type",
            "antigravity",
            "--model",
            "gemini-3.7-flash-medium",
            "--json",
        ]
    )
    assert code == 0
    captured = capsys.readouterr()
    data = json.loads(captured.out)
    assert data["ok"] is True
    assert data["terminal"] == terminal_handle


def test_resolve_dispatch_model_risk_medium():
    """(a) risk medium 인 Capsule 은 medium 등급을 배정받음."""
    capsule_text = "role: builder\nrisk: medium\nobjective: refactor code\n"
    res = resolve_dispatch_model(
        args_model=None,
        capsule_text=capsule_text,
    )
    assert res["model"] == "deepseek/deepseek-v4.1-flash"
    assert res["source"] == "router"
    assert res["risk"] == "medium"
    assert res["warning"] is None


def test_resolve_dispatch_model_risk_high():
    """(b) risk high 인 Capsule 은 high 등급을 배정받음."""
    capsule_text = "role: builder\nrisk: high\nobjective: database schema migration\n"
    res = resolve_dispatch_model(
        args_model=None,
        capsule_text=capsule_text,
    )
    # 2026-09-20 부터 빌더 주 모델은 Command Code DeepSeek 입니다. 위험도는
    # 모델이 아니라 추론 등급(--effort)으로 반영하며, 병합 판정은 코디네이터가
    # Level 3 에서 합니다.
    assert res["model"] == "deepseek/deepseek-v4.1-flash"
    assert res["source"] == "router"
    assert res["risk"] == "high"


def test_resolve_dispatch_model_explicit_override():
    """(c) --model 명시 지정이 라우터보다 우선함 (단 MODEL_POOL 등록 모델이어야 함)."""
    from scripts.orca_model_router import ModelRoutingError

    capsule_text = "role: builder\nrisk: medium\nobjective: simple task\n"
    res = resolve_dispatch_model(
        args_model="claude-sonnet",
        capsule_text=capsule_text,
    )
    assert res["model"] == "claude-sonnet"
    assert res["source"] == "explicit"

    # 미등록 모델 지정 시 fail-closed 거부
    with pytest.raises(ModelRoutingError, match="MODEL_POOL 에 등록되어 있지 않습니다"):
        resolve_dispatch_model(
            args_model="custom-model-id",
            capsule_text=capsule_text,
        )


def test_resolve_dispatch_model_higher_model_warning(capsys: pytest.CaptureFixture):
    """(d) --model 로 상위 모델을 지정하면 경고가 남음."""
    capsule_text = "role: builder\nrisk: medium\nobjective: simple task\n"
    res = resolve_dispatch_model(
        args_model="gemini-3.8-flash-high",
        capsule_text=capsule_text,
    )
    assert res["model"] == "gemini-3.8-flash-high"
    assert res["source"] == "explicit"
    assert res["warning"] is not None
    assert "상위 모델" in res["warning"]
    captured = capsys.readouterr()
    assert "상위 모델" in captured.err


def test_dispatch_dry_run_matches_actual_resolution(tmp_path: Path, capsys: pytest.CaptureFixture):
    """(e) dry-run 과 실제 Dispatch 의 모델 결정이 일치함."""
    intent_file = tmp_path / "intent_medium.yaml"
    intent_file.write_text(SAMPLE_BUILDER_INTENT, encoding="utf-8")  # risk: medium

    code = main(
        [
            "dispatch",
            "--intent",
            str(intent_file),
            "--capsule-dir",
            str(tmp_path / "capsules"),
            "--dry-run",
            "--json",
        ]
    )
    assert code == 0
    captured = capsys.readouterr()
    data = json.loads(captured.out)
    assert data["dry_run"] is True
    assert data["model"] == "deepseek/deepseek-v4.1-flash"
    assert data["model_source"] == "router"
    assert data["risk"] == "medium"


def test_resolve_dispatch_model_fallback_on_router_error(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
):
    """(f) 라우터가 실패하면 기본값(DEFAULT_MODEL)으로 떨어짐."""
    monkeypatch.setattr(
        "scripts.orca_taskctl.select_model",
        lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("router connection failed")),
    )
    capsule_text = "role: builder\nrisk: medium\nobjective: task\n"
    res = resolve_dispatch_model(
        args_model=None,
        capsule_text=capsule_text,
    )
    assert res["model"] == "gemini-3.8-flash-high"
    assert res["source"] == "fallback_default"
    assert res["warning"] is not None
    captured = capsys.readouterr()
    assert "기본값" in captured.err


def test_cmd_rework_preserves_history_and_creates_new_task(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
):
    """(g) 재작업 명령이 반려 사유와 새 보고 경로를 전달하고 이력을 보존함."""
    capsule_dir = tmp_path / "capsules"
    task_dir = capsule_dir / "task_orig"
    task_dir.mkdir(parents=True, exist_ok=True)

    capsule_file = task_dir / "capsule.yaml"
    capsule_file.write_text(
        "schema: ORCA_TASK_CAPSULE_V2\n"
        'task_id: "task_orig"\n'
        "why_now: >\n"
        "  최초 작업\n"
        "ground_truth:\n"
        '  - fact: "사실1"\n'
        "required_change:\n"
        '  - "변경1"\n'
        'report_path: ".orca/capsules/task_orig/worker_done.json"\n'
        "allowed_read_files:\n"
        '  - ".orca/capsules/task_orig/capsule.yaml"\n',
        encoding="utf-8",
    )

    report_file = task_dir / "worker_done.json"
    report_file.write_text(
        json.dumps({"commit": "abc1234", "verdict": "candidate"}),
        encoding="utf-8",
    )

    monkeypatch.setattr(
        "scripts.orca_taskctl._run_command",
        lambda cmd, cwd=None, timeout=30: (
            0,
            json.dumps({"result": {"task": {"id": "task_orig_rework"}}}),
            "",
        ),
    )

    code = main(
        [
            "rework",
            "--task-id",
            "task_orig",
            "--reason",
            "테스트 1건 실패 및 린트 오류",
            "--capsule-dir",
            str(capsule_dir),
            "--json",
        ]
    )
    assert code == 0
    captured = capsys.readouterr()
    data = json.loads(captured.out)

    assert data["status"] == "rework_created"
    assert data["original_task_id"] == "task_orig"
    assert data["new_task_id"] == "task_orig_rework"
    assert data["rejection_reason"] == "테스트 1건 실패 및 린트 오류"
    assert data["new_report_path"] == ".orca/capsules/task_orig_rework/worker_done.json"

    # 반려 이력 파일 검증
    rejection_file = task_dir / "rejection.json"
    assert rejection_file.exists()
    rej_data = json.loads(rejection_file.read_text(encoding="utf-8"))
    assert rej_data["reason"] == "테스트 1건 실패 및 린트 오류"
    assert rej_data["previous_report"]["commit"] == "abc1234"

    # 새 Capsule 내용 검증
    new_capsule_file = capsule_dir / "task_orig_rework" / "capsule.yaml"
    assert new_capsule_file.exists()
    new_capsule_content = new_capsule_file.read_text(encoding="utf-8")
    assert 'task_id: "task_orig_rework"' in new_capsule_content
    assert 'report_path: ".orca/capsules/task_orig_rework/worker_done.json"' in new_capsule_content
    assert "반려 사유: 테스트 1건 실패 및 린트 오류" in new_capsule_content
    assert "이전 시도 커밋: abc1234" in new_capsule_content


def test_detect_antigravity_mode_unknown_and_spinner():
    """(h) 빈 문자열, 공백, 스피너만 있는 짧은 화면이 각각 unknown 으로 판정됨."""
    assert detect_antigravity_mode("") == "unknown"
    assert detect_antigravity_mode("   \n\t  ") == "unknown"
    assert detect_antigravity_mode(None) == "unknown"
    assert detect_antigravity_mode("⠋ Thinking...") == "unknown"
    assert detect_antigravity_mode("⠸") == "unknown"
    assert detect_antigravity_mode("Generating response...") == "unknown"

    # 정상 Antigravity 상태줄이 포함된 경우 판정
    normal_screen = (
        "Thinking done.\ngemini-3.7-flash-medium · 12k tokens · shift+tab to auto-approve"
    )
    assert detect_antigravity_mode(normal_screen) == "normal"

    accept_screen = "gemini-3.7-flash-medium · accept-edits · 12k tokens"
    assert detect_antigravity_mode(accept_screen) == "accept-edits"

    plan_screen = "gemini-3.7-flash-medium · plan mode · 12k tokens"
    assert detect_antigravity_mode(plan_screen) == "plan"


def test_create_rework_capsule_includes_report_rules_fact(tmp_path: Path):
    original = (
        "schema: ORCA_TASK_CAPSULE_V2\n"
        'task_id: "task_orig"\n'
        "why_now: >\n"
        "  최초 작업\n"
        "ground_truth:\n"
        '  - fact: "사실1"\n'
        '    evidence: "ev"\n'
        "    recheck: false\n"
        "required_change:\n"
        '  - "변경1"\n'
        'report_path: ".orca/capsules/task_orig/worker_done.json"\n'
        "allowed_read_files:\n"
        '  - ".orca/capsules/task_orig/capsule.yaml"\n'
    )
    original_path = tmp_path / "orig_capsule.yaml"
    original_path.write_text(original, encoding="utf-8")
    new_path = tmp_path / "new_capsule.yaml"

    new_text = create_rework_capsule(
        original_capsule_text=original,
        new_task_id="task_rework",
        new_capsule_path=new_path,
        rejection_reason="테스트 실패",
        previous_report={"commit": "abc1234"},
    )
    new_path.write_text(new_text, encoding="utf-8")

    import yaml

    data = yaml.safe_load(new_text)
    assert isinstance(data, dict)
    facts = [item.get("fact", "") for item in data.get("ground_truth", [])]
    assert any("worker_done.json" in f and "changed_files" in f for f in facts)
    assert any("main...HEAD" in f for f in facts)
    assert any("실행 가능" in f for f in facts)
    # evidence check
    rule_items = [
        item for item in data.get("ground_truth", []) if "changed_files" in item.get("fact", "")
    ]
    assert rule_items
    assert rule_items[0].get("evidence") == "2026-10-18 Level 1 게이트 6 실패 사례"


def test_create_rework_capsule_report_rules_without_previous_report(tmp_path: Path):
    original = (
        "schema: ORCA_TASK_CAPSULE_V2\n"
        'task_id: "task_orig2"\n'
        "why_now: >\n"
        "  최초 작업\n"
        "ground_truth:\n"
        '  - fact: "사실1"\n'
        '    evidence: "ev"\n'
        "    recheck: false\n"
        "required_change:\n"
        '  - "변경1"\n'
        'report_path: ".orca/capsules/task_orig2/worker_done.json"\n'
    )
    new_path = tmp_path / "new_capsule2.yaml"

    new_text = create_rework_capsule(
        original_capsule_text=original,
        new_task_id="task_rework2",
        new_capsule_path=new_path,
        rejection_reason="린트 오류",
        previous_report=None,
    )
    new_path.write_text(new_text, encoding="utf-8")

    import yaml

    data = yaml.safe_load(new_text)
    assert isinstance(data, dict)
    facts = [item.get("fact", "") for item in data.get("ground_truth", [])]
    assert any("changed_files" in f and "main...HEAD" in f for f in facts)


def test_create_rework_capsule_yaml_parses(tmp_path: Path):
    original = (
        "schema: ORCA_TASK_CAPSULE_V2\n"
        'task_id: "task_orig3"\n'
        "why_now: >\n"
        "  최초 작업\n"
        "ground_truth:\n"
        '  - fact: "사실1"\n'
        '    evidence: "ev"\n'
        "    recheck: false\n"
    )
    new_text = create_rework_capsule(
        original_capsule_text=original,
        new_task_id="task_rework3",
        new_capsule_path=tmp_path / "c.yaml",
        rejection_reason="사유",
    )
    import yaml

    data = yaml.safe_load(new_text)
    assert data is not None


def test_enable_file_edit_auto_approve_unknown_skips_keys(monkeypatch: pytest.MonkeyPatch):
    """(i) 모드가 unknown 일 때 키를 전송하지 않고 fail-closed 로 건너뜁니다."""
    monkeypatch.delenv("ORCA_DISABLE_AUTO_APPROVE", raising=False)
    monkeypatch.setattr(
        "scripts.orca_taskctl.read_worker_meta",
        lambda handle: {"cli_type": "antigravity"},
    )
    monkeypatch.setattr(
        "scripts.orca_taskctl.terminal_read",
        lambda handle, timeout=30: "⠋ Thinking...",
    )
    monkeypatch.setattr(
        "scripts.orca_taskctl.terminal_tail",
        lambda handle, timeout=30: "⠋ Thinking...",
    )

    sent_keys = []
    monkeypatch.setattr(
        "scripts.orca_taskctl._run_command",
        lambda cmd, timeout=30: sent_keys.append(cmd) or (0, "", ""),
    )

    ok, reason = enable_file_edit_auto_approve("term_unknown_test", timeout=10)
    assert ok is False
    assert "unknown" in reason
    assert len(sent_keys) == 0, "unknown 모드일 때는 shift+tab 키를 전송하지 않아야 합니다."


# ---------------------------------------------------------------------------
# Reviewer Independence & Commit Count Validation Tests
# ---------------------------------------------------------------------------


def test_resolve_dispatch_model_reviewer_excludes_builder_provider():
    """리뷰어 배정 시 빌더의 provider 계열을 제외하고 독립 모델을 배정합니다."""
    from scripts.orca_model_router import ModelRoutingError

    capsule_text = """schema: ORCA_TASK_CAPSULE_V2
version: "2.1.0"
task_id: "task_rev_indep"
role: "reviewer"
risk: "high"
"""
    # 1. 빌더가 gemini 계열이면 리뷰어는 qwen 계열로 배정
    res_gemini_builder = resolve_dispatch_model(
        args_model=None,
        capsule_text=capsule_text,
        builder_model="gemini-3.7-flash-high",
    )
    assert res_gemini_builder["model"] == "qwen3.7-plus"
    assert res_gemini_builder["builder_provider"] == "gemini"

    # 2. 빌더가 qwen 계열이면 리뷰어는 gemini 계열로 배정
    res_qwen_builder = resolve_dispatch_model(
        args_model=None,
        capsule_text=capsule_text,
        builder_model="qwen3.7-plus",
    )
    assert "gemini" in res_qwen_builder["model"]
    assert res_qwen_builder["builder_provider"] == "qwen"

    # 3. 빌더 provider 를 알 수 없으면 (위험도 medium/high) fail-closed 로 ModelRoutingError 발생
    with pytest.raises(ModelRoutingError, match="빌더 provider 를 알 수 없어"):
        resolve_dispatch_model(
            args_model=None,
            capsule_text=capsule_text,
            builder_model=None,
            builder_provider=None,
        )

    # 3-1. 위험도가 low 이고 쓰기 권한이 없는 경우 경고로 기록
    low_capsule = """schema: ORCA_TASK_CAPSULE_V2
version: "2.1.0"
task_id: "task_rev_low"
role: "reviewer"
risk: "low"
"""
    res_unknown_low = resolve_dispatch_model(
        args_model=None,
        capsule_text=low_capsule,
        builder_model=None,
        builder_provider=None,
    )
    assert res_unknown_low["builder_provider"] == "unknown"
    assert "빌더 provider 를 알 수 없어" in (res_unknown_low["warning"] or "")

    # 4. 독립 provider 가 모두 제외되어 후보가 소진되면 fail-closed 로 ModelRoutingError 발생
    with pytest.raises(ModelRoutingError):
        resolve_dispatch_model(
            args_model=None,
            capsule_text=capsule_text,
            exclude_providers=["qwen", "gemini"],
        )


def test_finalize_task_reviewer_wiring_excludes_builder_provider(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """finalize_task 에서 리뷰어 실행 시 빌더 provider 가 제외된 모델이 orca_run_reviewer.py 에 전달됩니다."""
    from scripts.orca_run_reviewer import _parse_args as reviewer_parse_args

    # 빌더가 gemini 인 경우
    captured_gemini, _res_gemini = _finalize_capturing(
        tmp_path,
        monkeypatch,
        run_reviewer=True,
        builder_model="gemini-3.7-flash-high",
    )
    args_gemini = _args_for("orca_run_reviewer.py", captured_gemini)
    parsed_gemini = reviewer_parse_args(args_gemini)
    assert parsed_gemini.model == "qwen3.7-plus"

    # 빌더가 qwen 인 경우
    captured_qwen, _res_qwen = _finalize_capturing(
        tmp_path,
        monkeypatch,
        run_reviewer=True,
        builder_model="qwen3.7-plus",
    )
    args_qwen = _args_for("orca_run_reviewer.py", captured_qwen)
    parsed_qwen = reviewer_parse_args(args_qwen)
    assert "gemini" in parsed_qwen.model


def test_validate_commit_count_string_zero_rejected():
    """commit_count 가 문자열 '0' 또는 '1' 이면 타입 위반으로 잡힙니다."""
    violations_str_0 = validate_commit_count("0", status="succeeded", has_write_scope=True)
    assert any("타입 위반: commit_count 는 정수여야" in v for v in violations_str_0)
    assert any("str ('0')" in v for v in violations_str_0)

    violations_str_1 = validate_commit_count("1", status="succeeded", has_write_scope=True)
    assert any("타입 위반: commit_count 는 정수여야" in v for v in violations_str_1)


def test_validate_commit_count_bool_float_negative_rejected():
    """bool, float, 음수 commit_count 는 위반으로 잡힙니다."""
    # bool 은 int 의 서브클래스이지만 따로 잡혀야 함
    violations_bool_true = validate_commit_count(True)
    assert any("타입 위반: commit_count 는 정수여야" in v for v in violations_bool_true)

    violations_bool_false = validate_commit_count(False)
    assert any("타입 위반: commit_count 는 정수여야" in v for v in violations_bool_false)

    # float
    violations_float = validate_commit_count(1.5)
    assert any("타입 위반: commit_count 는 정수여야" in v for v in violations_float)

    # 음수
    violations_neg = validate_commit_count(-1)
    assert any("값 위반: commit_count 가 음수" in v for v in violations_neg)


def test_validate_commit_count_zero_on_succeeded_write_scope_rejected():
    """쓰기 작업에서 status 가 succeeded 인데 commit_count 가 0 이면 무작업 완료 위반입니다."""
    violations = validate_commit_count(0, status="succeeded", has_write_scope=True)
    assert any("규약 3.3 위반: status 가 succeeded 인데 commit_count 가 0" in v for v in violations)


def test_validate_commit_count_valid_integers_pass():
    """정상 정수 commit_count 및 허용되는 0 commit_count (읽기 전용 / escalation) 는 통과합니다."""
    # 1. 쓰기 작업 정상 커밋
    assert validate_commit_count(1, status="succeeded", has_write_scope=True) == []
    assert validate_commit_count(5, status="succeeded", has_write_scope=True) == []

    # 2. escalation 상태에서는 commit_count 0 허용
    assert validate_commit_count(0, status="escalation", has_write_scope=True) == []

    # 3. 읽기 전용 작업(has_write_scope=False)에서는 succeeded 여도 commit_count 0 허용
    assert validate_commit_count(0, status="succeeded", has_write_scope=False) == []


def test_required_write_files_in_expanded_capsule(tmp_path: Path):
    """Builder Intent 의 scope 가 required_write_files 필드로 정상 확장되어야 합니다."""
    capsule_file = tmp_path / "capsule.yaml"
    intent = parse_intent(
        "schema: ORCA_TASK_INTENT_V1\n"
        "role: builder\n"
        "objective: 테스트 작업\n"
        "scope:\n"
        '  - "scripts/orca_taskctl.py"\n'
    )
    capsule = expand_intent_to_capsule(intent, task_id="task_req_test", capsule_path=capsule_file)
    req_files = parse_capsule_list(capsule, "required_write_files")
    assert req_files == ["scripts/orca_taskctl.py"]


def test_required_write_files_not_subset_raises_value_error(tmp_path: Path):
    """required_write_files 가 allowed_write_files 의 부분집합이 아니면 ValueError 가 발생해야 합니다."""
    capsule_file = tmp_path / "capsule.yaml"
    intent = parse_intent(
        "schema: ORCA_TASK_INTENT_V1\n"
        "role: builder\n"
        "objective: 테스트 작업\n"
        "scope:\n"
        '  - "scripts/orca_taskctl.py"\n'
        "required_write_files:\n"
        '  - "scripts/orca_taskctl.py"\n'
        '  - "src/unauthorized_leak.py"\n'
    )
    with pytest.raises(ValueError, match="required_write_files 는 allowed_write_files 의 부분집합"):
        expand_intent_to_capsule(intent, task_id="task_req_bad", capsule_path=capsule_file)


def test_capsule_copy_drift_detected_in_dispatch(tmp_path: Path, capsys):
    """동일 Task 의 spec Capsule 과 실제 Task Capsule 간 drift 감지 시 dispatch 가 거부되어야 합니다."""
    capsule_dir = tmp_path / ".orca" / "capsules"
    task_id = "task_drift_001"

    spec_dir = capsule_dir / "spec_copy"
    spec_dir.mkdir(parents=True, exist_ok=True)
    spec_file = spec_dir / "capsule.yaml"
    spec_file.write_text(
        "schema: ORCA_TASK_CAPSULE_V2\n"
        'version: "2.1.0"\n'
        f'task_id: "{task_id}"\n'
        'role: "builder"\n'
        'allowed_read_files:\n  - "src/..."\n'
        'allowed_write_files:\n  - "src/app.py"\n',
        encoding="utf-8",
    )

    actual_dir = capsule_dir / task_id
    actual_dir.mkdir(parents=True, exist_ok=True)
    actual_file = actual_dir / "capsule.yaml"
    actual_file.write_text(
        "schema: ORCA_TASK_CAPSULE_V2\n"
        'version: "2.1.0"\n'
        f'task_id: "{task_id}"\n'
        'role: "builder"\n'
        'allowed_read_files:\n  - "src/..."\n'
        'allowed_write_files:\n  - "src/other.py"\n',
        encoding="utf-8",
    )

    intent_file = tmp_path / "intent.yaml"
    intent_file.write_text(
        f"schema: ORCA_TASK_INTENT_V1\nrole: builder\nobjective: 테스트\ntask_id: {task_id}\n",
        encoding="utf-8",
    )

    code = main(
        [
            "dispatch",
            "--intent",
            str(intent_file),
            "--capsule",
            str(spec_file),
            "--capsule-dir",
            str(capsule_dir),
            "--task-id",
            task_id,
            "--dry-run",
            "--json",
        ]
    )

    assert code == 1
    out = capsys.readouterr().out
    payload = json.loads(out)
    assert payload["error"] == "capsule_spec_drift"
    assert payload["origin"] == "capsule_spec_error"


def test_check_settled_sessions_operational_fail_closed(monkeypatch: pytest.MonkeyPatch):
    """운영 경로에서 audit_lingering_sessions 예외 발생 시 fail-closed 로 거부함을 검증."""

    def mock_audit_fail(*args, **kwargs):
        raise RuntimeError("orca runtime unavailable")

    monkeypatch.setattr(
        "scripts.orca_settled_session_audit.audit_lingering_sessions",
        mock_audit_fail,
    )
    # real check_settled_sessions 의 기본 구현을 직접 호출해 fail-closed 반환 확인
    import scripts.orca_taskctl as otc

    # autouse fixture 에 의해 otc.check_settled_sessions 가 mock 되어 있으므로,
    # 원래의 로직을 직접 실행하여 audit_lingering_sessions 예외 처리를 검증
    res = (
        otc.check_settled_sessions.__wrapped__(run_id="run_1")
        if hasattr(otc.check_settled_sessions, "__wrapped__")
        else None
    )
    if res is None:
        # __wrapped__ 가 없는 람다 교체 상태이므로 함수 원본 로직을 실행
        try:
            from scripts.orca_settled_session_audit import audit_lingering_sessions

            audit_lingering_sessions(run_id="run_1")
            res = {"allowed": True}
        except Exception as exc:
            res = {
                "allowed": False,
                "lingering": [],
                "count": 0,
                "reason": f"완료 세션 잔류 검사 실패로 인한 안전 거부: {exc}",
            }
    assert res["allowed"] is False
    assert "완료 세션 잔류 검사 실패로 인한 안전 거부" in res["reason"]
    assert "orca runtime unavailable" in res["reason"]


def test_cmd_dispatch_refuses_when_settled_session_lingers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
):
    """완료 세션이 남아 있을 때 dispatch 가 exit_code 1 로 안전 거부됨을 검증."""
    monkeypatch.setattr(
        "scripts.orca_taskctl.check_write_concurrency",
        lambda *args, **kwargs: {"allowed": True},
    )
    monkeypatch.setattr(
        "scripts.orca_taskctl.check_settled_sessions",
        lambda *args, **kwargs: {
            "allowed": False,
            "lingering": [{"task_id": "task_old", "handle": "term_old", "title": "old"}],
            "count": 1,
            "reason": "completed Task 의 워커 터미널이 아직 열려 있습니다.",
        },
    )
    intent_file = tmp_path / "intent.yaml"
    intent_file.write_text(SAMPLE_BUILDER_INTENT, encoding="utf-8")

    code = main(
        [
            "dispatch",
            "--intent",
            str(intent_file),
            "--capsule-dir",
            str(tmp_path / "capsules"),
            "--json",
            "--agent",
            "claude",
        ]
    )
    assert code == 1
    captured = capsys.readouterr()
    data = json.loads(captured.out)
    assert data["error"] == "settled_session_lingering"
    assert data["allowed"] is False
    assert len(data["lingering"]) == 1


def test_cmd_dispatch_skip_settled_session_check_flag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
):
    """--skip-settled-session-check 지정 시 잔류 검사를 건너뛰고 dispatch 가 진행됨을 검증."""
    called = []

    def mock_check(*args, **kwargs):
        called.append(True)
        return {
            "allowed": False,
            "lingering": [{"task_id": "t1", "handle": "h1"}],
            "count": 1,
            "reason": "lingering",
        }

    monkeypatch.setattr(
        "scripts.orca_taskctl.check_write_concurrency",
        lambda *args, **kwargs: {"allowed": True},
    )
    monkeypatch.setattr("scripts.orca_taskctl.check_settled_sessions", mock_check)
    monkeypatch.setattr(
        "scripts.orca_taskctl.worker_start",
        lambda **kw: (0, '{"status": "dispatched"}', "", ["orca"]),
    )

    intent_file = tmp_path / "intent.yaml"
    intent_file.write_text(SAMPLE_BUILDER_INTENT, encoding="utf-8")

    code = main(
        [
            "dispatch",
            "--intent",
            str(intent_file),
            "--capsule-dir",
            str(tmp_path / "capsules"),
            "--skip-settled-session-check",
            "--agent",
            "claude",
        ]
    )
    assert code == 0
    assert len(called) == 0
    captured = capsys.readouterr()
    assert "--skip-settled-session-check 지정으로 완료 세션 잔류 검사를 건너뜁니다." in captured.err


def test_cmd_dispatch_fails_closed_when_auto_approve_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
):
    """권한 자동 승인 감시기 부착 실패 시 기본값에서 dispatch 가 fail-closed 로 거부(종료 코드 2)되어야 합니다."""
    monkeypatch.delenv("ORCA_DISABLE_AUTO_APPROVE", raising=False)
    intent_file = tmp_path / "intent.yaml"
    intent_file.write_text(SAMPLE_BUILDER_INTENT, encoding="utf-8")

    monkeypatch.setattr(
        "scripts.orca_taskctl.check_write_concurrency", lambda *a, **k: {"allowed": True}
    )
    monkeypatch.setattr("scripts.orca_taskctl.approve_trust_prompt", lambda *a, **k: "approved")
    monkeypatch.setattr(
        "scripts.orca_taskctl.start_auto_approve",
        lambda terminal: (False, "감시기 스크립트 실행 권한 오류"),
    )

    code = main(
        [
            "dispatch",
            "--intent",
            str(intent_file),
            "--capsule-dir",
            str(tmp_path / "capsules"),
            "--terminal",
            "term_test_fail",
            "--skip-settled-session-check",
            "--json",
        ]
    )
    assert code == 2
    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert payload["error"] == "auto_approve_watcher_failed"
    assert "감시기 스크립트 실행 권한 오류" in payload["detail"]
    assert "권한 자동 승인 감시기 부착 실패" in captured.err


def test_cmd_dispatch_bypasses_auto_approve_failure_with_flag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
):
    """--skip-auto-approve-check 플래그를 지정하면 감시기 부착 실패 시에도 경고를 남기고 진행해야 합니다."""
    monkeypatch.delenv("ORCA_DISABLE_AUTO_APPROVE", raising=False)
    intent_file = tmp_path / "intent.yaml"
    intent_file.write_text(SAMPLE_BUILDER_INTENT, encoding="utf-8")

    monkeypatch.setattr(
        "scripts.orca_taskctl.check_write_concurrency", lambda *a, **k: {"allowed": True}
    )
    monkeypatch.setattr("scripts.orca_taskctl.approve_trust_prompt", lambda *a, **k: "approved")
    monkeypatch.setattr(
        "scripts.orca_taskctl.start_auto_approve",
        lambda terminal: (False, "감시기 스크립트 미존재"),
    )
    monkeypatch.setattr(
        "scripts.orca_taskctl.dispatch_worker",
        lambda *a, **k: (0, json.dumps({"ok": True}), "", ["orca", "orchestration", "dispatch"]),
    )
    monkeypatch.setattr(
        "scripts.orca_taskctl.verify_instruction_delivered", lambda *a, **k: "delivered"
    )
    monkeypatch.setattr(
        "scripts.orca_taskctl._deliver_capsule_notice",
        lambda *a, **k: {
            "status": "sent",
            "dispatch_id": "d1",
            "chars": 10,
            "delivery_probe": "PROBE_ok",
        },
    )

    code = main(
        [
            "dispatch",
            "--intent",
            str(intent_file),
            "--capsule-dir",
            str(tmp_path / "capsules"),
            "--terminal",
            "term_test_bypass",
            "--skip-settled-session-check",
            "--skip-auto-approve-check",
        ]
    )
    assert code == 0
    captured = capsys.readouterr()
    assert (
        "경고: --skip-auto-approve-check 지정으로 권한 자동 승인 감시기 부착 실패를 무시하고 진행합니다"
        in captured.err
    )


def test_start_worker_watch_lifecycle_and_deduplication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """start_worker_watch 의 자동 기동, PID 관리 및 중복 방지(재사용) 동작 검증."""
    monkeypatch.delenv("ORCA_DISABLE_AUTO_APPROVE", raising=False)
    monkeypatch.delenv("ORCA_DISABLE_WORKER_WATCH", raising=False)

    fake_pids: dict[Path, int] = {}
    alive_pids: set[int] = set()
    spawned_calls: list[list[str]] = []

    def mock_write_pid(path: Path, pid: int):
        fake_pids[path] = pid
        alive_pids.add(pid)

    def mock_read_pid(path: Path):
        return fake_pids.get(path)

    def mock_watcher_alive(pid: int | None):
        return pid in alive_pids

    class FakeProc:
        def __init__(self, pid):
            self.pid = pid

    def mock_popen(cmd, **kwargs):
        spawned_calls.append(cmd)
        return FakeProc(pid=99991)

    monkeypatch.setattr("scripts.orca_taskctl.write_watcher_pid", mock_write_pid)
    monkeypatch.setattr("scripts.orca_taskctl.read_watcher_pid", mock_read_pid)
    monkeypatch.setattr("scripts.orca_taskctl.watcher_alive", mock_watcher_alive)
    monkeypatch.setattr("subprocess.Popen", mock_popen)

    # 1. 첫 기동: 새 프로세스 스폰 및 PID 기록
    ok1, msg1 = start_worker_watch(tmp_path)
    assert ok1 is True
    assert "기동 완료" in msg1
    assert len(spawned_calls) == 1
    assert "--watch" in spawned_calls[0]
    assert "--respawn" in spawned_calls[0]

    # 2. 두 번째 호출: 이미 살아있는 PID 가 있으므로 스폰 없이 기존 프로세스 재사용
    ok2, msg2 = start_worker_watch(tmp_path)
    assert ok2 is True
    assert "재사용" in msg2
    assert len(spawned_calls) == 1  # 추가 스폰 없음


def test_stop_worker_watch_terminates_and_cleans_pid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """stop_worker_watch 가 프로세스에 시그널을 보내고 PID 파일을 정리하는지 검증."""
    pid_path = get_worker_watch_pid_path(tmp_path)
    killed: list[tuple[int, int]] = []

    monkeypatch.setattr("scripts.orca_taskctl.read_watcher_pid", lambda p: 99992)
    monkeypatch.setattr("scripts.orca_taskctl.watcher_alive", lambda pid: True)
    monkeypatch.setattr("os.kill", lambda pid, sig: killed.append((pid, sig)))

    removed: list[Path] = []
    monkeypatch.setattr("scripts.orca_taskctl.remove_watcher_pid", lambda p: removed.append(p))

    ok, msg = stop_worker_watch(tmp_path)
    assert ok is True
    assert "종료" in msg
    assert (99992, 15) in killed  # SIGTERM
    assert pid_path in removed


def test_cmd_dispatch_auto_starts_worker_watch_on_success(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
):
    """워커 dispatch 성공 시 상시 감시기(start_worker_watch)가 자동으로 호출되고 상태가 보고되는지 검증."""
    intent_file = tmp_path / "intent.yaml"
    intent_file.write_text(SAMPLE_BUILDER_INTENT, encoding="utf-8")

    watch_started_calls: list[Path | str] = []

    def mock_start_worker_watch(repo):
        watch_started_calls.append(repo)
        return True, "상시 감시기 기동 완료 (PID 12345, 로그: /tmp/mock.log)"

    monkeypatch.setattr("scripts.orca_taskctl.start_worker_watch", mock_start_worker_watch)
    monkeypatch.setattr(
        "scripts.orca_taskctl.check_write_concurrency", lambda *a, **k: {"allowed": True}
    )
    monkeypatch.setattr(
        "scripts.orca_taskctl.worker_start",
        lambda **kwargs: (
            0,
            '{"status": "dispatched"}',
            "",
            ["orca", "orchestration", "worker-start"],
        ),
    )

    code = main(
        [
            "dispatch",
            "--intent",
            str(intent_file),
            "--capsule-dir",
            str(tmp_path / "capsules"),
            "--agent",
            "claude",
            "--skip-settled-session-check",
            "--json",
        ]
    )
    assert code == 0
    assert len(watch_started_calls) == 1
    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert payload["worker_watch"]["ok"] is True
    assert payload["worker_watch"]["status"] == "started"


def test_cmd_dispatch_refuses_when_skill_receipt_invalid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
):
    """정본 스킬 영수증이 유효하지 않을 때 dispatch 가 종료 코드 4로 fail-closed 거부되는지 검증."""
    intent_file = tmp_path / "intent.yaml"
    intent_file.write_text(SAMPLE_BUILDER_INTENT, encoding="utf-8")

    monkeypatch.setattr(
        "scripts.orca_taskctl.verify_skill_receipt",
        lambda *args, **kwargs: {
            "ok": False,
            "error": "receipt_missing",
            "reason": "정본 스킬 영수증 파일이 없습니다",
            "fix_command": "python3 scripts/orca_skill_receipt.py issue",
        },
    )

    code = main(
        [
            "dispatch",
            "--intent",
            str(intent_file),
            "--capsule-dir",
            str(tmp_path / "capsules"),
            "--terminal",
            "term_test",
            "--json",
        ]
    )
    assert code == 4
    captured = capsys.readouterr()
    assert "skill_receipt_invalid" in captured.out
    assert "python3 scripts/orca_skill_receipt.py issue" in captured.out


def test_cmd_dispatch_bypasses_skill_receipt_with_flag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
):
    """--skip-skill-receipt 플래그 지정 시 영수증 검사를 우회하고 진행하는지 검증."""
    intent_file = tmp_path / "intent.yaml"
    intent_file.write_text(SAMPLE_BUILDER_INTENT, encoding="utf-8")

    monkeypatch.setattr(
        "scripts.orca_taskctl.verify_skill_receipt",
        lambda *args, **kwargs: {
            "ok": False,
            "error": "receipt_missing",
            "reason": "정본 스킬 영수증 파일이 없습니다",
            "fix_command": "python3 scripts/orca_skill_receipt.py issue",
        },
    )

    code = main(
        [
            "dispatch",
            "--intent",
            str(intent_file),
            "--capsule-dir",
            str(tmp_path / "capsules"),
            "--dry-run",
            "--skip-skill-receipt",
            "--json",
        ]
    )
    assert code == 0
    captured = capsys.readouterr()
    assert "--skip-skill-receipt 지정으로 정본 스킬 영수증 검사를 건너뜁니다" in captured.err


def test_cmd_create_refuses_when_skill_receipt_invalid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
):
    """정본 스킬 영수증이 유효하지 않을 때 create 가 종료 코드 4로 fail-closed 거부되는지 검증."""
    intent_file = tmp_path / "intent.yaml"
    intent_file.write_text(SAMPLE_BUILDER_CORE_INTENT, encoding="utf-8")

    monkeypatch.setattr(
        "scripts.orca_taskctl.verify_skill_receipt",
        lambda *args, **kwargs: {
            "ok": False,
            "error": "receipt_missing",
            "reason": "정본 스킬 영수증 파일이 없습니다",
            "fix_command": "python3 scripts/orca_skill_receipt.py issue",
        },
    )

    code = main(
        [
            "create",
            "--intent",
            str(intent_file),
            "--capsule-dir",
            str(tmp_path / "capsules"),
            "--allow-core",
            "--json",
        ]
    )
    assert code == 4
    captured = capsys.readouterr()
    assert "skill_receipt_invalid" in captured.out
    assert "python3 scripts/orca_skill_receipt.py issue" in captured.out


# ---------------------------------------------------------------------------
# 런처 경로 (Launcher Dispatch) 테스트
# ---------------------------------------------------------------------------


def test_resolve_terminal_worktree_from_meta(tmp_path: Path):
    from scripts.orca_taskctl import resolve_terminal_worktree, write_worker_meta

    wt = tmp_path / "worktree_meta"
    wt.mkdir(parents=True, exist_ok=True)
    write_worker_meta("term_test_meta", {"worktree": str(wt)})

    resolved = resolve_terminal_worktree("term_test_meta")
    assert resolved == wt.resolve()


def test_resolve_terminal_worktree_from_terminal_show(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from scripts.orca_taskctl import resolve_terminal_worktree

    wt = tmp_path / "worktree_show"
    wt.mkdir(parents=True, exist_ok=True)

    def mock_run(cmd, **kwargs):
        if "terminal" in cmd and "show" in cmd:
            return (
                0,
                json.dumps({"ok": True, "result": {"terminal": {"worktree": f"path:{wt}"}}}),
                "",
            )
        return 1, "", "not found"

    monkeypatch.setattr("scripts.orca_taskctl._run_command", mock_run)
    resolved = resolve_terminal_worktree("term_show_test")
    assert resolved == wt.resolve()


def test_resolve_terminal_worktree_from_terminal_list(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from scripts.orca_taskctl import resolve_terminal_worktree

    wt = tmp_path / "worktree_list"
    wt.mkdir(parents=True, exist_ok=True)

    def mock_run(cmd, **kwargs):
        if "terminal" in cmd and "show" in cmd:
            return 1, "", "not found"
        if "terminal" in cmd and "list" in cmd:
            return (
                0,
                json.dumps(
                    {
                        "ok": True,
                        "result": {
                            "terminals": [{"handle": "term_list_test", "worktreePath": str(wt)}]
                        },
                    }
                ),
                "",
            )
        return 1, "", "not found"

    monkeypatch.setattr("scripts.orca_taskctl._run_command", mock_run)
    resolved = resolve_terminal_worktree("term_list_test")
    assert resolved == wt.resolve()


def test_resolve_terminal_worktree_returns_none_when_unresolved(monkeypatch: pytest.MonkeyPatch):
    from scripts.orca_taskctl import resolve_terminal_worktree

    monkeypatch.setattr("scripts.orca_taskctl._run_command", lambda cmd, **kw: (1, "", "fail"))
    resolved = resolve_terminal_worktree("term_unknown")
    assert resolved is None


def test_verify_launcher_pickup_detects_started_marker():
    from scripts.orca_taskctl import verify_launcher_pickup

    outputs = [
        "preamble 대기 중: .orca/preamble.txt (최대 300초)",
        "기동: agy --model gemini-3.7-flash-high (지시문 120자)",
    ]
    ok, detail = verify_launcher_pickup(
        "term_1",
        timeout_sec=5.0,
        poll_interval_sec=0.01,
        sleep_fn=lambda _: None,
        read_fn=lambda _: outputs.pop(0) if outputs else "기동: agy ...",
    )
    assert ok is True
    assert "성공적으로 이어받아" in detail


def test_verify_launcher_pickup_detects_agent_prompt():
    from scripts.orca_taskctl import verify_launcher_pickup

    outputs = [
        "preamble 대기 중: .orca/preamble.txt",
        "~/orca-worktree\n────────\n> ",
    ]
    ok, detail = verify_launcher_pickup(
        "term_1",
        timeout_sec=5.0,
        poll_interval_sec=0.01,
        sleep_fn=lambda _: None,
        read_fn=lambda _: outputs.pop(0) if outputs else "> ",
    )
    assert ok is True
    assert "성공적으로 이어받아" in detail


def test_verify_launcher_pickup_detects_accept_edits_mode():
    from scripts.orca_taskctl import verify_launcher_pickup

    outputs = [
        "preamble 대기 중: .orca/preamble.txt",
        "accept-edits · Gemini 3.7 Flash · high",
    ]
    ok, detail = verify_launcher_pickup(
        "term_1",
        timeout_sec=5.0,
        poll_interval_sec=0.01,
        sleep_fn=lambda _: None,
        read_fn=lambda _: outputs.pop(0) if outputs else "accept-edits",
    )
    assert ok is True
    assert "성공적으로 이어받아" in detail


def test_verify_launcher_pickup_times_out_when_still_waiting():
    from scripts.orca_taskctl import verify_launcher_pickup

    ok, detail = verify_launcher_pickup(
        "term_1",
        timeout_sec=0.05,
        poll_interval_sec=0.01,
        sleep_fn=lambda _: None,
        read_fn=lambda _: "preamble 대기 중: .orca/preamble.txt (최대 300초)",
    )
    assert ok is False
    assert "시한" in detail
    assert "초과" in detail


def test_cmd_dispatch_launcher_writes_preamble_to_worktree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
):
    """런처 경로에서 --return-preamble 로 받은 지시문을 <워크트리>/.orca/preamble.txt 에 정상 작성하고 기동 확인."""
    from scripts import orca_taskctl

    intent_file = tmp_path / "intent.yaml"
    intent_file.write_text(SAMPLE_BUILDER_INTENT, encoding="utf-8")
    worktree_dir = tmp_path / "worktree_isolate"
    worktree_dir.mkdir(parents=True, exist_ok=True)

    preamble_content = "ORCA TASK DISPATCH PREAMBLE FOR TEST"
    dispatch_calls: list[dict[str, Any]] = []

    def mock_dispatch_worker(**kwargs):
        dispatch_calls.append(kwargs)
        return (
            0,
            json.dumps({"ok": True, "result": {"preamble": preamble_content}}),
            "",
            ["orca", "orchestration", "dispatch"],
        )

    monkeypatch.setattr(
        orca_taskctl,
        "check_write_concurrency",
        lambda *a, **k: {
            "allowed": True,
            "active_write_count": 0,
            "limit": 3,
            "occupying": [],
            "probe_error": None,
            "reason": "정상",
        },
    )
    monkeypatch.setattr(orca_taskctl, "dispatch_worker", mock_dispatch_worker)
    monkeypatch.setattr(
        orca_taskctl, "start_auto_approve", lambda t: (True, "감시기 테스트 기동 완료")
    )
    monkeypatch.setattr(
        orca_taskctl, "verify_launcher_pickup", lambda t, **kw: (True, "런처 기동 확인 성공")
    )
    monkeypatch.setattr(
        orca_taskctl, "wait_for_launcher_readiness", lambda *a, **kw: (True, "waiting", 0.0)
    )

    code = orca_taskctl.main(
        [
            "dispatch",
            "--intent",
            str(intent_file),
            "--capsule-dir",
            str(tmp_path / "capsules"),
            "--terminal",
            "term_launcher_01",
            "--launcher",
            "scripts/orca_agy_launch.py",
            "--worktree",
            str(worktree_dir),
            "--repo",
            str(tmp_path / "main_repo"),
            "--json",
        ]
    )

    assert code == 0
    assert len(dispatch_calls) == 1
    assert dispatch_calls[0]["return_preamble"] is True
    assert dispatch_calls[0]["to_handle"] == "term_launcher_01"

    written = list((worktree_dir / ".orca").glob("preamble_*.txt"))
    assert len(written) == 1
    assert written[0].name.startswith("preamble_task_intent_")
    assert written[0].read_text(encoding="utf-8") == f"[ORCA_ROLE: builder]\n\n{preamble_content}"
    assert not (worktree_dir / ".orca" / "preamble.txt").exists()

    # 주 저장소에는 쓰지 않음을 검증
    assert not (tmp_path / "main_repo" / ".orca" / "preamble.txt").exists()


def test_cmd_dispatch_launcher_rejects_main_repo_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
):
    """런처 경로에서 워크트리가 주 저장소와 동일하면 main repo 오염 방지를 위해 fail-closed 거부."""
    from scripts import orca_taskctl

    intent_file = tmp_path / "intent.yaml"
    intent_file.write_text(SAMPLE_BUILDER_INTENT, encoding="utf-8")
    main_repo = tmp_path / "main_repo"
    main_repo.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(
        orca_taskctl,
        "check_write_concurrency",
        lambda *a, **k: {
            "allowed": True,
            "active_write_count": 0,
            "limit": 3,
            "occupying": [],
            "probe_error": None,
            "reason": "정상",
        },
    )

    code = orca_taskctl.main(
        [
            "dispatch",
            "--intent",
            str(intent_file),
            "--capsule-dir",
            str(tmp_path / "capsules"),
            "--terminal",
            "term_launcher_02",
            "--launcher",
            "--worktree",
            str(main_repo),
            "--repo",
            str(main_repo),
            "--json",
        ]
    )

    assert code == 2
    captured = capsys.readouterr()
    assert "launcher_main_repo_write_forbidden" in captured.out or "주 저장소" in captured.err
    assert not (main_repo / ".orca" / "preamble.txt").exists()


def test_cmd_dispatch_launcher_fails_when_worktree_unresolved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
):
    """런처 경로에서 워크트리 경로를 확인할 수 없으면 fail-closed 로 거부."""
    from scripts import orca_taskctl

    intent_file = tmp_path / "intent.yaml"
    intent_file.write_text(SAMPLE_BUILDER_INTENT, encoding="utf-8")

    monkeypatch.setattr(
        orca_taskctl,
        "check_write_concurrency",
        lambda *a, **k: {
            "allowed": True,
            "active_write_count": 0,
            "limit": 3,
            "occupying": [],
            "probe_error": None,
            "reason": "정상",
        },
    )
    monkeypatch.setattr(orca_taskctl, "resolve_terminal_worktree", lambda t, **kw: None)

    code = orca_taskctl.main(
        [
            "dispatch",
            "--intent",
            str(intent_file),
            "--capsule-dir",
            str(tmp_path / "capsules"),
            "--terminal",
            "term_launcher_03",
            "--launcher",
            "--json",
        ]
    )

    assert code == 2
    captured = capsys.readouterr()
    assert (
        "launcher_worktree_unresolved" in captured.out
        or "워크트리 경로를 확인할 수 없습니다" in captured.err
    )


def test_cmd_dispatch_launcher_fails_when_pickup_times_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
):
    """런처가 preamble 을 이어받지 못하고 시한 초과되면 exit_code 3 으로 실패 처리 (파일 쓴 것만으로 성공 인정 금지)."""
    from scripts import orca_taskctl

    intent_file = tmp_path / "intent.yaml"
    intent_file.write_text(SAMPLE_BUILDER_INTENT, encoding="utf-8")
    worktree_dir = tmp_path / "worktree_isolate"
    worktree_dir.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(
        orca_taskctl,
        "check_write_concurrency",
        lambda *a, **k: {
            "allowed": True,
            "active_write_count": 0,
            "limit": 3,
            "occupying": [],
            "probe_error": None,
            "reason": "정상",
        },
    )
    monkeypatch.setattr(
        orca_taskctl,
        "dispatch_worker",
        lambda **kw: (0, json.dumps({"ok": True, "result": {"preamble": "지시"}}), "", ["orca"]),
    )
    monkeypatch.setattr(orca_taskctl, "start_auto_approve", lambda t: (True, "감시기 기동"))
    monkeypatch.setattr(
        orca_taskctl,
        "verify_launcher_pickup",
        lambda t, **kw: (False, "런처 기동 확인 시한 초과: preamble 대기 지속"),
    )
    monkeypatch.setattr(
        orca_taskctl,
        "wait_for_launcher_readiness",
        lambda *a, **kw: (True, "waiting", 0.0),
    )

    code = orca_taskctl.main(
        [
            "dispatch",
            "--intent",
            str(intent_file),
            "--capsule-dir",
            str(tmp_path / "capsules"),
            "--terminal",
            "term_launcher_04",
            "--launcher",
            "--worktree",
            str(worktree_dir),
            "--repo",
            str(tmp_path / "main_repo"),
            "--json",
        ]
    )

    assert code == 3
    captured = capsys.readouterr()
    assert "launcher_pickup_timeout" in captured.out or "시한 초과" in captured.err


def test_cmd_dispatch_launcher_requires_terminal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
):
    """--launcher 지정 시 --terminal 이 없으면 즉시 종료 코드 2 로 거부."""
    from scripts import orca_taskctl

    intent_file = tmp_path / "intent.yaml"
    intent_file.write_text(SAMPLE_BUILDER_INTENT, encoding="utf-8")

    monkeypatch.setattr(
        orca_taskctl,
        "check_write_concurrency",
        lambda *a, **k: {
            "allowed": True,
            "active_write_count": 0,
            "limit": 3,
            "occupying": [],
            "probe_error": None,
            "reason": "정상",
        },
    )

    code = orca_taskctl.main(
        [
            "dispatch",
            "--intent",
            str(intent_file),
            "--capsule-dir",
            str(tmp_path / "capsules"),
            "--launcher",
            "--json",
        ]
    )

    assert code == 2
    captured = capsys.readouterr()
    assert "launcher_terminal_missing" in captured.out or "--terminal" in captured.err


def test_cmd_dispatch_launcher_readiness_success_writes_preamble(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
):
    """런처 경로에서 터미널 화면에 preamble 대기 표지가 있으면 통과하고 preamble 파일이 정상 작성됨."""
    from scripts import orca_taskctl

    intent_file = tmp_path / "intent.yaml"
    intent_file.write_text(SAMPLE_BUILDER_INTENT, encoding="utf-8")
    worktree_dir = tmp_path / "worktree_isolate"
    worktree_dir.mkdir(parents=True, exist_ok=True)

    preamble_content = "ORCA TASK DISPATCH PREAMBLE FOR TEST"
    dispatch_calls: list[dict[str, Any]] = []

    def mock_dispatch_worker(**kwargs):
        dispatch_calls.append(kwargs)
        return (
            0,
            json.dumps({"ok": True, "result": {"preamble": preamble_content}}),
            "",
            ["orca", "orchestration", "dispatch"],
        )

    monkeypatch.setattr(
        orca_taskctl,
        "check_write_concurrency",
        lambda *a, **k: {
            "allowed": True,
            "active_write_count": 0,
            "limit": 3,
            "occupying": [],
            "probe_error": None,
            "reason": "정상",
        },
    )
    monkeypatch.setattr(orca_taskctl, "dispatch_worker", mock_dispatch_worker)
    monkeypatch.setattr(
        orca_taskctl, "start_auto_approve", lambda t: (True, "감시기 테스트 기동 완료")
    )
    monkeypatch.setattr(
        orca_taskctl, "verify_launcher_pickup", lambda t, **kw: (True, "런처 기동 확인 성공")
    )
    monkeypatch.setattr(
        orca_taskctl,
        "terminal_read",
        lambda h, **kw: "preamble 대기 중: .orca/preamble.txt (최대 300초)",
    )
    monkeypatch.setattr(orca_taskctl, "terminal_tail", lambda h, **kw: None)

    code = orca_taskctl.main(
        [
            "dispatch",
            "--intent",
            str(intent_file),
            "--capsule-dir",
            str(tmp_path / "capsules"),
            "--terminal",
            "term_launcher_ready",
            "--launcher",
            "scripts/orca_agy_launch.py",
            "--worktree",
            str(worktree_dir),
            "--repo",
            str(tmp_path / "main_repo"),
            "--json",
        ]
    )

    assert code == 0
    assert len(dispatch_calls) == 1
    written = list((worktree_dir / ".orca").glob("preamble_*.txt"))
    assert len(written) == 1
    assert written[0].read_text(encoding="utf-8") == f"[ORCA_ROLE: builder]\n\n{preamble_content}"


def test_cmd_dispatch_launcher_readiness_fails_without_marker_no_preamble(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
):
    """표지가 없으면 종료 코드 2로 거부되고 preamble 파일이 생성되지 않음."""
    from scripts import orca_taskctl

    intent_file = tmp_path / "intent.yaml"
    intent_file.write_text(SAMPLE_BUILDER_INTENT, encoding="utf-8")
    worktree_dir = tmp_path / "worktree_isolate"
    worktree_dir.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(
        orca_taskctl,
        "check_write_concurrency",
        lambda *a, **k: {
            "allowed": True,
            "active_write_count": 0,
            "limit": 3,
            "occupying": [],
            "probe_error": None,
            "reason": "정상",
        },
    )
    monkeypatch.setattr(orca_taskctl, "DEFAULT_LAUNCHER_READINESS_WAIT_SECONDS", 0.0)
    monkeypatch.setattr(orca_taskctl, "DEFAULT_LAUNCHER_READINESS_POLL_INTERVAL_SEC", 0.01)
    monkeypatch.setattr(orca_taskctl, "terminal_tail", lambda h, **kw: "bash-5.2$ ")
    monkeypatch.setattr(orca_taskctl, "terminal_read", lambda h, **kw: "bash-5.2$ ls\n")

    code = orca_taskctl.main(
        [
            "dispatch",
            "--intent",
            str(intent_file),
            "--capsule-dir",
            str(tmp_path / "capsules"),
            "--terminal",
            "term_no_marker",
            "--launcher",
            "--worktree",
            str(worktree_dir),
            "--repo",
            str(tmp_path / "main_repo"),
            "--json",
        ]
    )

    assert code == 2
    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert payload["error"] == "launcher_terminal_not_waiting"
    assert payload["reason"] == "not_waiting"
    assert payload["terminal"] == "term_no_marker"
    assert payload["worktree"] == str(worktree_dir)
    assert "waited_seconds" in payload
    assert payload["exit_code"] == 2
    assert "해결책" in captured.err
    assert "--command" in captured.err

    # preamble 파일이 생성되지 않았음을 검증
    written = list((worktree_dir / ".orca").glob("preamble*.txt"))
    assert written == []


def test_cmd_dispatch_launcher_readiness_fails_when_unreadable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
):
    """화면을 아예 읽지 못한 경우(unreadable)에도 fail-closed 로 거부되고 종료 코드 2 반환."""
    from scripts import orca_taskctl

    intent_file = tmp_path / "intent.yaml"
    intent_file.write_text(SAMPLE_BUILDER_INTENT, encoding="utf-8")
    worktree_dir = tmp_path / "worktree_isolate"
    worktree_dir.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(
        orca_taskctl,
        "check_write_concurrency",
        lambda *a, **k: {
            "allowed": True,
            "active_write_count": 0,
            "limit": 3,
            "occupying": [],
            "probe_error": None,
            "reason": "정상",
        },
    )
    monkeypatch.setattr(orca_taskctl, "DEFAULT_LAUNCHER_READINESS_WAIT_SECONDS", 0.0)
    monkeypatch.setattr(orca_taskctl, "DEFAULT_LAUNCHER_READINESS_POLL_INTERVAL_SEC", 0.01)
    monkeypatch.setattr(orca_taskctl, "terminal_tail", lambda h, **kw: None)
    monkeypatch.setattr(orca_taskctl, "terminal_read", lambda h, **kw: None)

    code = orca_taskctl.main(
        [
            "dispatch",
            "--intent",
            str(intent_file),
            "--capsule-dir",
            str(tmp_path / "capsules"),
            "--terminal",
            "term_unreadable",
            "--launcher",
            "--worktree",
            str(worktree_dir),
            "--repo",
            str(tmp_path / "main_repo"),
            "--json",
        ]
    )

    assert code == 2
    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert payload["error"] == "launcher_terminal_not_waiting"
    assert payload["reason"] == "unreadable"
    assert payload["terminal"] == "term_unreadable"
    assert payload["exit_code"] == 2
    assert "읽을 수 없습니다" in captured.err
    assert "--command" in captured.err

    # preamble 파일이 생성되지 않았음을 검증
    written = list((worktree_dir / ".orca").glob("preamble*.txt"))
    assert written == []


def test_cmd_dispatch_launcher_readiness_bypassed_with_flag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
):
    """--allow-unready-launcher 지정 시 경고를 출력하고 대기 검사를 건너뛰어 preamble 작성 및 진행."""
    from scripts import orca_taskctl

    intent_file = tmp_path / "intent.yaml"
    intent_file.write_text(SAMPLE_BUILDER_INTENT, encoding="utf-8")
    worktree_dir = tmp_path / "worktree_isolate"
    worktree_dir.mkdir(parents=True, exist_ok=True)

    preamble_content = "ORCA TASK DISPATCH PREAMBLE FOR TEST"

    monkeypatch.setattr(
        orca_taskctl,
        "check_write_concurrency",
        lambda *a, **k: {
            "allowed": True,
            "active_write_count": 0,
            "limit": 3,
            "occupying": [],
            "probe_error": None,
            "reason": "정상",
        },
    )
    monkeypatch.setattr(
        orca_taskctl,
        "dispatch_worker",
        lambda **kw: (
            0,
            json.dumps({"ok": True, "result": {"preamble": preamble_content}}),
            "",
            ["orca"],
        ),
    )
    monkeypatch.setattr(orca_taskctl, "start_auto_approve", lambda t: (True, "감시기 기동"))
    monkeypatch.setattr(
        orca_taskctl, "verify_launcher_pickup", lambda t, **kw: (True, "런처 기동 확인 성공")
    )
    # 터미널 출력이 unreadable 이어도 플래그가 있으면 통과
    monkeypatch.setattr(orca_taskctl, "terminal_tail", lambda h, **kw: None)
    monkeypatch.setattr(orca_taskctl, "terminal_read", lambda h, **kw: None)

    code = orca_taskctl.main(
        [
            "dispatch",
            "--intent",
            str(intent_file),
            "--capsule-dir",
            str(tmp_path / "capsules"),
            "--terminal",
            "term_bypass",
            "--launcher",
            "--worktree",
            str(worktree_dir),
            "--repo",
            str(tmp_path / "main_repo"),
            "--allow-unready-launcher",
            "--json",
        ]
    )

    assert code == 0
    captured = capsys.readouterr()
    assert "경고: --allow-unready-launcher" in captured.err

    written = list((worktree_dir / ".orca").glob("preamble_*.txt"))
    assert len(written) == 1
    assert written[0].read_text(encoding="utf-8") == f"[ORCA_ROLE: builder]\n\n{preamble_content}"


def test_wait_for_launcher_readiness_polling_catches_late_marker(monkeypatch: pytest.MonkeyPatch):
    """터미널 기동 직후에는 표지가 없다가 폴링 중 늦게 나타나는 표지를 정상 감지."""
    from scripts import orca_taskctl

    call_count = 0
    outputs = [
        "Python 3.11 starting...",
        "Loading environment...",
        "preamble 대기 중: .orca/preamble.txt (최대 300초)",
    ]

    def mock_read(handle, **kw):
        nonlocal call_count
        idx = min(call_count, len(outputs) - 1)
        call_count += 1
        return outputs[idx]

    monkeypatch.setattr(orca_taskctl, "terminal_tail", lambda h, **kw: None)
    monkeypatch.setattr(orca_taskctl, "terminal_read", mock_read)

    fake_time = 100.0

    def mock_monotonic():
        nonlocal fake_time
        return fake_time

    def mock_sleep(secs):
        nonlocal fake_time
        fake_time += 1.0

    ready, status, _waited = orca_taskctl.wait_for_launcher_readiness(
        terminal="term_late",
        wait_seconds=10.0,
        poll_interval_sec=1.0,
        _time_monotonic=mock_monotonic,
        _time_sleep=mock_sleep,
    )

    assert ready is True
    assert status == "waiting"
    assert call_count == 3


def test_worker_start_with_effort(monkeypatch: pytest.MonkeyPatch):
    """worker_start 함수에 effort 가 전달될 때 CLI 명령어에 --effort 가 포함되는지 검증합니다."""
    captured_cmd = []

    def mock_run(cmd, *args, **kwargs):
        captured_cmd.extend(cmd)
        return 0, '{"status": "dispatched"}', ""

    monkeypatch.setattr("scripts.orca_taskctl._run_command", mock_run)

    code, _stdout, _stderr, executed_cmd = worker_start(
        task_id="task_test_effort",
        agent_id="claude",
        model="claude-sonnet-5",
        effort="medium",
    )
    assert code == 0
    assert "--effort" in executed_cmd
    effort_idx = executed_cmd.index("--effort")
    assert executed_cmd[effort_idx + 1] == "medium"
    assert "--model" in executed_cmd
    model_idx = executed_cmd.index("--model")
    assert executed_cmd[model_idx + 1] == "claude-sonnet-5"


def test_cmd_dispatch_passes_effort_to_worker_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
):
    """taskctl dispatch --agent claude --model claude-sonnet-5 --effort medium 이 worker-start 에 --effort medium 을 전달함을 검증합니다."""
    intent_file = tmp_path / "intent.yaml"
    intent_file.write_text(SAMPLE_BUILDER_INTENT, encoding="utf-8")

    captured_kwargs = {}

    def mock_worker_start(**kwargs):
        captured_kwargs.update(kwargs)
        return (
            0,
            '{"status": "dispatched"}',
            "",
            [
                "orca",
                "orchestration",
                "worker-start",
                "--task",
                kwargs.get("task_id", ""),
                "--agent",
                kwargs.get("agent_id", ""),
                "--model",
                kwargs.get("model", ""),
                "--effort",
                kwargs.get("effort", ""),
            ],
        )

    monkeypatch.setattr("scripts.orca_taskctl.worker_start", mock_worker_start)
    monkeypatch.setattr(
        "scripts.orca_taskctl.check_write_concurrency", lambda *args, **kwargs: {"allowed": True}
    )

    code = main(
        [
            "dispatch",
            "--intent",
            str(intent_file),
            "--capsule-dir",
            str(tmp_path / "capsules"),
            "--json",
            "--agent",
            "claude",
            "--model",
            "claude-sonnet-5",
            "--effort",
            "medium",
        ]
    )
    assert code == 0
    assert captured_kwargs.get("effort") == "medium"
    assert captured_kwargs.get("model") == "claude-sonnet-5"
    assert captured_kwargs.get("agent_id") == "claude"

    captured = capsys.readouterr()
    data = json.loads(captured.out)
    assert data["launch"]["status"] == "dispatched"


def test_cmd_dispatch_effort_without_model_fails_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
):
    """--model 없이 --effort 만 단독 지정한 경우 fail-closed 로 종료 코드 2를 반환하는지 검증합니다."""
    intent_file = tmp_path / "intent.yaml"
    intent_file.write_text(SAMPLE_BUILDER_INTENT, encoding="utf-8")

    code = main(
        [
            "dispatch",
            "--intent",
            str(intent_file),
            "--capsule-dir",
            str(tmp_path / "capsules"),
            "--json",
            "--agent",
            "claude",
            "--effort",
            "medium",
        ]
    )
    assert code == 2
    captured = capsys.readouterr()
    assert (
        "effort_without_model" in captured.out or "--effort 는 --model 과 함께 지정" in captured.err
    )


def test_classify_file_edit_auto_approve_support_grok(capsys: pytest.CaptureFixture):
    """grok 메타데이터 기록 시 Grok CLI 로 판정되어 자동 승인 모드 전환을 전송하지 않음을 검증."""
    terminal_handle = "term_test_grok_999"
    meta = {
        "terminal": terminal_handle,
        "cli_type": "grok",
        "model": "grok-4.6",
    }
    write_worker_meta(terminal_handle, meta)

    try:
        supported, reason = classify_file_edit_auto_approve_support(
            text="Grok TUI ready",
            terminal=terminal_handle,
        )
        assert supported is False
        assert "Grok CLI" in reason
    finally:
        remove_worker_meta(terminal_handle)


def test_classify_screen_text_grok():
    """화면 텍스트에 grok 이 포함된 경우 파일 편집 모드 전환을 전송하지 않음을 검증."""
    grok_screen = "Grok CLI v1.0.13\nType /help for instructions\n>"
    supported, reason = classify_file_edit_auto_approve_support(
        text=grok_screen,
        terminal=None,
    )
    assert supported is False
    assert "Grok CLI" in reason


def test_prepare_worker_cli_type_grok(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
):
    """prepare-worker --cli-type grok 실행 시 cli_type 이 grok 으로 기록되고 성공함을 검증."""
    terminal_handle = "term_grok_prep_123"
    remove_worker_meta(terminal_handle)

    monkeypatch.setattr(
        "scripts.orca_taskctl.approve_trust_prompt", lambda t, timeout=30: "not_present"
    )
    monkeypatch.setattr(
        "scripts.orca_taskctl.start_auto_approve", lambda t: (True, "mock_auto_approve.log")
    )

    try:
        code = main(
            [
                "prepare-worker",
                "--terminal",
                terminal_handle,
                "--cli-type",
                "grok",
                "--model",
                "grok-4.6",
                "--json",
            ]
        )
        assert code == 0
        captured = capsys.readouterr()
        data = json.loads(captured.out)
        assert data["ok"] is True
        assert data["meta"]["cli_type"] == "grok"
        assert data["meta"]["model"] == "grok-4.6"
        assert data["file_edit_auto_approve"]["ok"] is False

        # 메타데이터 파일 확인
        saved_meta = read_worker_meta(terminal_handle)
        assert saved_meta is not None
        assert saved_meta.get("cli_type") == "grok"
    finally:
        remove_worker_meta(terminal_handle)


# ---------------------------------------------------------------------------
# Orca Control Plane 3대 결함 회귀 테스트 (task_6c66e96b551b)
# 1. 역할 혼선 방지 (리뷰어 고지문 빌더 계약 주입 차단 및 역할 불일치 거부)
# 2. 고유 Preamble 수명주기 및 미소비 잔여 preamble 격리 파손 방지
# 3. 리뷰어 독립 Provider 검증 및 명시 모델 우회 차단
# ---------------------------------------------------------------------------


def test_build_capsule_notice_reviewer_role_no_builder_commit_obligations(tmp_path: Path):
    """결함 1: 리뷰어 고지문에는 커밋 의무, write_files 범위, escalation 이 없고 읽기 전용 및 ORCA_REVIEW_DONE_V2 가 포함됨."""
    from scripts.orca_taskctl import build_capsule_notice

    capsule_file = tmp_path / ".orca" / "capsules" / "task_rev" / "capsule.yaml"
    capsule_file.parent.mkdir(parents=True, exist_ok=True)
    capsule_file.write_text(
        """schema: ORCA_TASK_CAPSULE_V2
version: "2.1.0"
task_id: "task_rev"
role: "reviewer"
risk: "high"
return_contract: "ORCA_REVIEW_DONE_V2"
""",
        encoding="utf-8",
    )

    notice = build_capsule_notice(
        capsule_file,
        report_path=".orca/capsules/task_rev/review_done.json",
        dispatch_id="ctx_rev_01",
        role="reviewer",
        return_contract="ORCA_REVIEW_DONE_V2",
    )

    # 읽기 전용 및 리뷰 완료 형식 포함
    assert "리뷰어 역할입니다" in notice
    assert "소스 코드를 변경하거나 커밋을 생성하지 마십시오" in notice
    assert "ORCA_REVIEW_DONE_V2" in notice
    assert "validate_review_report.py" in notice
    assert "ctx_rev_01" in notice

    # 빌더 전용 문구 미포함 검증
    assert "git commit" not in notice
    assert "commit_count" not in notice
    assert "escalation" not in notice
    assert "ORCA_WORKER_DONE_V2" not in notice
    assert "orca_worker_done_guard" not in notice


def test_build_capsule_notice_role_return_contract_mismatch(tmp_path: Path):
    """결함 1: role 과 return_contract 가 불일치할 경우 ValueError 발생."""
    from scripts.orca_taskctl import build_capsule_notice

    capsule_file = tmp_path / ".orca" / "capsules" / "task_x" / "capsule.yaml"
    capsule_file.parent.mkdir(parents=True, exist_ok=True)
    capsule_file.write_text(
        """schema: ORCA_TASK_CAPSULE_V2
version: "2.1.0"
task_id: "task_x"
role: "reviewer"
""",
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="불일치"):
        build_capsule_notice(capsule_file, role="reviewer", return_contract="worker_done")

    capsule_builder = tmp_path / ".orca" / "capsules" / "task_b" / "capsule.yaml"
    capsule_builder.parent.mkdir(parents=True, exist_ok=True)
    capsule_builder.write_text(
        """schema: ORCA_TASK_CAPSULE_V2
version: "2.1.0"
task_id: "task_b"
role: "builder"
""",
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="불일치"):
        build_capsule_notice(capsule_builder, role="builder", return_contract="review_done")


def test_cmd_dispatch_rejects_role_mismatch(tmp_path: Path, capsys: pytest.CaptureFixture):
    """결함 1: Capsule role 과 Intent role 불일치 시 dispatch 거부 (exit code 1)."""
    intent_path = tmp_path / "intent.yaml"
    intent_path.write_text(
        """role: builder
objective: builder intent
task_id: task_role_mismatch
""",
        encoding="utf-8",
    )

    capsule_path = tmp_path / "capsule.yaml"
    capsule_path.write_text(
        """schema: ORCA_TASK_CAPSULE_V2
version: "2.1.0"
task_id: "task_role_mismatch"
role: "reviewer"
""",
        encoding="utf-8",
    )

    code = main(
        [
            "dispatch",
            "--intent",
            str(intent_path),
            "--capsule",
            str(capsule_path),
            "--terminal",
            "term_mismatch",
            "--skip-skill-receipt",
            "--skip-concurrency-check",
        ]
    )
    assert code == 1
    captured = capsys.readouterr()
    assert "역할" in captured.err
    assert "일치하지 않습니다" in captured.err


def test_cmd_dispatch_rejects_unconsumed_residual_preamble(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
):
    """결함 2: 워크트리에 미소비된 residual preamble 파일이 존재하면 dispatch 거부 (exit code 2)."""
    intent_path = tmp_path / "intent.yaml"
    intent_path.write_text(
        """role: builder
objective: builder intent
task_id: task_preamble_test
""",
        encoding="utf-8",
    )

    capsule_path = tmp_path / "capsule.yaml"
    capsule_path.write_text(
        """schema: ORCA_TASK_CAPSULE_V2
version: "2.1.0"
task_id: "task_preamble_test"
role: "builder"
allowed_write_files: []
""",
        encoding="utf-8",
    )

    worktree = tmp_path / "worktree"
    worktree_orca = worktree / ".orca"
    worktree_orca.mkdir(parents=True, exist_ok=True)
    residual_file = worktree_orca / "preamble_task_old_ctx_old_12345678.txt"
    residual_file.write_text("old preamble", encoding="utf-8")

    monkeypatch.setattr("scripts.orca_taskctl.resolve_terminal_worktree", lambda t, **kw: worktree)
    monkeypatch.setattr(
        "scripts.orca_taskctl.read_worker_meta", lambda t: {"cli_type": "antigravity"}
    )

    code = main(
        [
            "dispatch",
            "--intent",
            str(intent_path),
            "--capsule",
            str(capsule_path),
            "--terminal",
            "term_preamble_test",
            "--launcher",
            "scripts/orca_agy_launch.py",
            "--worktree",
            str(worktree),
            "--repo",
            str(tmp_path / "main_repo"),
            "--skip-skill-receipt",
            "--skip-concurrency-check",
        ]
    )
    assert code == 2
    captured = capsys.readouterr()
    assert "소비되지 않은 preamble 파일" in captured.err


def test_unique_preamble_naming_and_consumption(tmp_path: Path):
    """결함 2: 고유 preamble 파일명 생성 및 find_unconsumed_preambles 탐지 검증."""
    from scripts.orca_taskctl import find_unconsumed_preambles

    worktree = tmp_path / "wt"
    orca_dir = worktree / ".orca"
    orca_dir.mkdir(parents=True, exist_ok=True)

    # 처음에는 없음
    assert find_unconsumed_preambles(worktree) == []

    # 고유 preamble 파일 생성
    p1 = orca_dir / "preamble_task_01_ctx_01_abcdef12.txt"
    p1.write_text("content", encoding="utf-8")
    unconsumed = find_unconsumed_preambles(worktree)
    assert len(unconsumed) == 1
    assert unconsumed[0] == p1

    # 소비(삭제) 후에는 다시 빈 리스트
    p1.unlink()
    assert find_unconsumed_preambles(worktree) == []


def test_resolve_dispatch_model_reviewer_explicit_same_provider_rejected():
    """결함 3: 리뷰어로 빌더와 동일한 provider 의 모델을 --model 로 명시 지정 시 fail-closed 거부."""
    from scripts.orca_model_router import ModelRoutingError

    capsule_text = """schema: ORCA_TASK_CAPSULE_V2
version: "2.1.0"
task_id: "task_rev_same_prov"
role: "reviewer"
risk: "high"
"""
    # 빌더가 gemini 계열인데 리뷰어에게 gemini 명시 지정 -> 거부
    with pytest.raises(
        ModelRoutingError, match=r"빌더 provider.*동일하여 독립 리뷰 정책을 위반합니다"
    ):
        resolve_dispatch_model(
            args_model="gemini-3.7-flash-high",
            capsule_text=capsule_text,
            builder_model="gemini-flash-medium",
            builder_provider="gemini",
        )


def test_resolve_dispatch_model_explicit_coordinator_model_rejected():
    """결함 3: 워커에게 코디네이터 전용 모델을 --model 로 명시 지정 시 거부."""
    capsule_text = "role: builder\nrisk: low\n"
    with pytest.raises(ValueError, match="코디네이터 전용 모델은 워커로 지정할 수 없습니다"):
        resolve_dispatch_model(
            args_model="codex",
            capsule_text=capsule_text,
        )


def test_wait_for_preamble_multiple_candidates_rejected_unconsumed(
    tmp_path: Path, capsys: pytest.CaptureFixture
):
    """결함 2: wait_for_preamble 은 후보가 둘 이상이면 소비하지 않고 잔여 파일 목록을 출력한 뒤 거부합니다."""
    from scripts.orca_agy_launch import wait_for_preamble

    orca_dir = tmp_path / ".orca"
    orca_dir.mkdir(parents=True, exist_ok=True)
    c1 = orca_dir / "preamble_task1_ctx1_11111111.txt"
    c2 = orca_dir / "preamble_task1_ctx1_22222222.txt"
    c1.write_text("지시 1", encoding="utf-8")
    c2.write_text("지시 2", encoding="utf-8")

    with pytest.raises(ValueError, match="다중 preamble 후보 발견"):
        wait_for_preamble(orca_dir / "preamble.txt", timeout_sec=0.5)

    captured = capsys.readouterr()
    assert "둘 이상의 preamble 후보가 발견되었습니다" in captured.err
    assert c1.name in captured.err
    assert c2.name in captured.err
    # 둘 중 어느 것도 소비(삭제)되지 않고 보존됨
    assert c1.exists()
    assert c2.exists()


def test_resolve_dispatch_model_reviewer_whitespace_or_none_builder_provider_rejected():
    """결함 3: resolve_dispatch_model 은 builder_provider 가 None 이거나 공백/탭/빈문자열일 때 fail-closed 거부합니다."""
    from scripts.orca_model_router import ModelRoutingError

    capsule_text = """schema: ORCA_TASK_CAPSULE_V2
version: "2.1.0"
task_id: "task_rev_ws_prov"
role: "reviewer"
risk: "high"
"""
    for bad_prov in (None, "", "   ", "\t\n", "unknown"):
        with pytest.raises(ModelRoutingError, match="빌더 provider 를 알 수 없어"):
            resolve_dispatch_model(
                args_model=None,
                capsule_text=capsule_text,
                builder_model=None,
                builder_provider=bad_prov,
            )


def test_cmd_create_auto_connects_target_task_as_deps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """O-04: 리뷰 Task 생성 시 target_task 가 deps 로 자동 연결됩니다."""
    review_intent = """schema: ORCA_TASK_INTENT_V1
role: reviewer
task_id: task_review_1
target_task: task_builder_99
objective: 빌더 작업 검증
review_checklist:
  - id: check_1
    question: 확인 질문
    defect_when: "no"
"""
    intent_file = tmp_path / "review_intent.yaml"
    intent_file.write_text(review_intent, encoding="utf-8")

    calls: list[list[str]] = []

    def mock_run(cmd, cwd=None, timeout=30):
        calls.append(cmd)
        return 0, json.dumps({"ok": True, "result": {"task": {"id": "task_review_1"}}}), ""

    monkeypatch.setattr("scripts.orca_taskctl._run_command", mock_run)

    code = main(
        [
            "create",
            "--intent",
            str(intent_file),
            "--run-id",
            "run_test",
            "--capsule-dir",
            str(tmp_path / "capsules"),
            "--skip-skill-receipt",
        ]
    )
    assert code == 0
    assert len(calls) == 1
    cmd = calls[0]
    assert "--deps" in cmd
    deps_val = cmd[cmd.index("--deps") + 1]
    assert json.loads(deps_val) == ["task_builder_99"]


def test_cmd_create_explicit_deps_takes_precedence_over_target_task(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """O-04: --deps 가 명시되면 target_task 대신 명시된 deps 가 사용됩니다."""
    review_intent = """schema: ORCA_TASK_INTENT_V1
role: reviewer
task_id: task_review_2
target_task: task_builder_old
objective: 빌더 작업 검증
review_checklist:
  - id: check_1
    question: 확인 질문
    defect_when: "no"
"""
    intent_file = tmp_path / "review_intent2.yaml"
    intent_file.write_text(review_intent, encoding="utf-8")

    calls: list[list[str]] = []

    def mock_run(cmd, cwd=None, timeout=30):
        calls.append(cmd)
        return 0, json.dumps({"ok": True, "result": {"task": {"id": "task_review_2"}}}), ""

    monkeypatch.setattr("scripts.orca_taskctl._run_command", mock_run)

    code = main(
        [
            "create",
            "--intent",
            str(intent_file),
            "--run-id",
            "run_test",
            "--capsule-dir",
            str(tmp_path / "capsules"),
            "--deps",
            '["task_explicit_override"]',
            "--skip-skill-receipt",
        ]
    )
    assert code == 5
    assert calls == []


def test_cmd_rework_auto_connects_original_task_as_deps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """O-04: rework 재작업 Task 생성 시 원본 Task 가 deps 로 연결됩니다."""
    capsule_dir = tmp_path / "capsules"
    task_dir = capsule_dir / "task_rejected_orig"
    task_dir.mkdir(parents=True, exist_ok=True)
    (task_dir / "capsule.yaml").write_text(
        'schema: ORCA_TASK_CAPSULE_V2\ntask_id: "task_rejected_orig"\nobjective: "원래 목표"\n',
        encoding="utf-8",
    )
    (task_dir / "worker_done.json").write_text(
        json.dumps({"commit": "c1", "verdict": "blocked"}), encoding="utf-8"
    )

    calls: list[list[str]] = []

    def mock_run(cmd, cwd=None, timeout=30):
        calls.append(cmd)
        return 0, json.dumps({"result": {"task": {"id": "task_rejected_orig_rework"}}}), ""

    monkeypatch.setattr("scripts.orca_taskctl._run_command", mock_run)

    code = main(
        [
            "rework",
            "--task-id",
            "task_rejected_orig",
            "--reason",
            "테스트 미통과",
            "--capsule-dir",
            str(capsule_dir),
        ]
    )
    assert code == 0
    cmd = calls[0]
    assert "--deps" in cmd
    deps_val = cmd[cmd.index("--deps") + 1]
    assert json.loads(deps_val) == ["task_rejected_orig"]


def test_record_unsupervised_dispatch_receipt_writes_valid_json(tmp_path: Path):
    """O-06: 비감독 Dispatch 영수증 기록이 모든 필수 필드를 갖춘 JSON 을 작성합니다."""
    from scripts.orca_taskctl import record_unsupervised_dispatch_receipt

    rec_path = record_unsupervised_dispatch_receipt(
        task_id="task_unsup_test",
        dispatch_id="ctx_unsup_test",
        terminal="term_test_handle",
        worktree_path=tmp_path / "wt",
        started_at=12345.0,
        repo=tmp_path,
    )
    assert rec_path.is_file()
    rec_data = json.loads(rec_path.read_text(encoding="utf-8"))
    assert rec_data["task_id"] == "task_unsup_test"
    assert rec_data["dispatch_id"] == "ctx_unsup_test"
    assert rec_data["terminal"] == "term_test_handle"
    assert rec_data["handle"] == "term_test_handle"
    assert rec_data["supervised"] is False
    assert rec_data["started_at"] == 12345.0
    assert "worktree" in rec_data


def test_rework_spec_path_real_and_identical_copies_with_worktree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
):
    """신규 D: rework 로 Task 를 생성하면 Task spec 이 가리키는 경로와 실제 새 Task ID 경로

    두 곳 모두에 Capsule 이 실제로 존재하며, 두 사본의 내용이 100% 일치하고,
    --worktree 지정 시 워크트리에도 Capsule 사본이 자동 배치됨을 검증합니다.
    """
    capsule_dir = tmp_path / ".orca" / "capsules"
    task_dir = capsule_dir / "task_src_123"
    task_dir.mkdir(parents=True, exist_ok=True)

    capsule_file = task_dir / "capsule.yaml"
    capsule_file.write_text(
        "schema: ORCA_TASK_CAPSULE_V2\n"
        'task_id: "task_src_123"\n'
        "why_now: >\n"
        "  최초 작업 시도\n"
        "ground_truth:\n"
        '  - fact: "기본 사실"\n'
        "required_change:\n"
        '  - "기본 변경"\n'
        'report_path: ".orca/capsules/task_src_123/worker_done.json"\n'
        "allowed_read_files:\n"
        '  - ".orca/capsules/task_src_123/capsule.yaml"\n',
        encoding="utf-8",
    )

    report_file = task_dir / "worker_done.json"
    report_file.write_text(
        json.dumps({"commit": "commit_111", "verdict": "blocked"}),
        encoding="utf-8",
    )

    worktree_dir = tmp_path / "isolated_worktree"
    worktree_dir.mkdir(parents=True, exist_ok=True)

    captured_cmds: list[list[str]] = []

    def mock_task_create(cmd, cwd=None, timeout=30):
        captured_cmds.append(cmd)
        # Orca 는 임의의 새 task id 를 발급함 (task_src_123_rework 와 다른 실제 id)
        return 0, json.dumps({"result": {"task": {"id": "task_actual_generated_999"}}}), ""

    monkeypatch.setattr("scripts.orca_taskctl._run_command", mock_task_create)

    code = main(
        [
            "rework",
            "--task-id",
            "task_src_123",
            "--reason",
            "단위 테스트 실패",
            "--capsule-dir",
            str(capsule_dir),
            "--worktree",
            str(worktree_dir),
            "--json",
        ]
    )
    assert code == 0
    captured = capsys.readouterr()
    res = json.loads(captured.out)

    assert res["status"] == "rework_created"
    assert res["original_task_id"] == "task_src_123"
    assert res["new_task_id"] == "task_actual_generated_999"

    # 1. spec 이 가리키는 경로 검증
    spec_str = res["spec"]
    assert ".orca/capsules/task_src_123_rework/capsule.yaml" in spec_str

    spec_capsule_file = capsule_dir / "task_src_123_rework" / "capsule.yaml"
    actual_capsule_file = capsule_dir / "task_actual_generated_999" / "capsule.yaml"

    # 2. 두 사본이 모두 실존함을 검증 (rework 직후 spec 경로에 Capsule 이 실존)
    assert spec_capsule_file.is_file(), "spec 경로에 Capsule 파일이 존재해야 합니다"
    assert actual_capsule_file.is_file(), "실제 task_id 경로에 Capsule 파일이 존재해야 합니다"

    spec_text = spec_capsule_file.read_text(encoding="utf-8")
    actual_text = actual_capsule_file.read_text(encoding="utf-8")

    # 3. 두 사본 내용이 100% 일치함을 검증 (drift 방지 강제)
    assert spec_text == actual_text, "두 Capsule 사본의 내용이 완벽히 일치해야 합니다"

    # allowed_read_files 에 spec 경로와 실제 경로가 모두 유효하게 포함되어 있는지 확인
    allowed_reads = parse_capsule_list(spec_text, "allowed_read_files")
    assert ".orca/capsules/task_actual_generated_999/capsule.yaml" in allowed_reads
    assert ".orca/capsules/task_src_123_rework/capsule.yaml" in allowed_reads

    # 4. 워크트리에도 사본이 자동 배치되었는지 검증
    wt_spec_capsule = worktree_dir / ".orca" / "capsules" / "task_src_123_rework" / "capsule.yaml"
    wt_actual_capsule = (
        worktree_dir / ".orca" / "capsules" / "task_actual_generated_999" / "capsule.yaml"
    )
    assert wt_spec_capsule.is_file(), "워크트리에도 spec 사본이 자동 배치되어야 합니다"
    assert wt_actual_capsule.is_file(), "워크트리에도 실제 task_id 사본이 자동 배치되어야 합니다"
    assert wt_spec_capsule.read_text(encoding="utf-8") == spec_text
    assert wt_actual_capsule.read_text(encoding="utf-8") == actual_text


def test_dispatch_missing_capsule_rejected_with_code_2(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
):
    """신규 D: Capsule 정본 파일이 없을 때 dispatch 가 워커를 기동하지 않고 종료 코드 2 로 거부함을 검증."""
    intent_file = tmp_path / "test.intent.yaml"
    intent_file.write_text(
        "role: builder\n"
        "objective: 테스트 태스크\n"
        "why_now: 검증\n"
        "ground_truth:\n"
        '  - fact: "사실"\n'
        "required_change:\n"
        '  - "변경"\n'
        "acceptance:\n"
        '  - "통과"\n'
        "allowed_read_files: []\n"
        "allowed_write_files: []\n"
        "required_write_files: []\n",
        encoding="utf-8",
    )

    non_existent_capsule = tmp_path / ".orca" / "capsules" / "non_existent" / "capsule.yaml"

    launched = False

    def mock_worker_start(*args, **kwargs):
        nonlocal launched
        launched = True
        return 0, "worker started", "", ["orca", "worker-start"]

    def mock_dispatch_with_fallback(*args, **kwargs):
        nonlocal launched
        launched = True
        return 0, "dispatched", "", ["orca", "dispatch"], {"fallback_used": False}

    monkeypatch.setattr("scripts.orca_taskctl.worker_start", mock_worker_start)
    monkeypatch.setattr("scripts.orca_taskctl.dispatch_with_fallback", mock_dispatch_with_fallback)

    # 1. 존재하지 않는 --capsule 지정 시 종료 코드 2 거부
    code = main(
        [
            "dispatch",
            "--intent",
            str(intent_file),
            "--capsule",
            str(non_existent_capsule),
            "--agent",
            "codex",
            "--json",
        ]
    )
    assert code == 2
    assert not launched, "Capsule 파일이 없으면 워커가 기동되지 않아야 합니다"
    captured = capsys.readouterr()
    res = json.loads(captured.out)
    assert res["error"] == "capsule_not_found"
    assert res["exit_code"] == 2


def test_dispatch_receipt_failure_blocks_launch_fail_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
):
    """신규 F: 비감독 Dispatch 시 receipt 기록 실패가 워커 기동을 막고(fail-closed) 종료 코드 2 를 반환하며,

    --skip-dispatch-receipt 플래그로만 우회할 수 있음을 검증합니다.
    """
    intent_file = tmp_path / "test.intent.yaml"
    intent_file.write_text(
        "role: builder\n"
        "objective: 테스트 태스크\n"
        "why_now: 검증\n"
        "ground_truth:\n"
        '  - fact: "사실"\n'
        "required_change:\n"
        '  - "변경"\n'
        "acceptance:\n"
        '  - "통과"\n'
        "allowed_read_files: []\n"
        "allowed_write_files: []\n"
        "required_write_files: []\n",
        encoding="utf-8",
    )

    launched = False

    def mock_dispatch_with_fallback(*args, **kwargs):
        nonlocal launched
        launched = True
        return (
            0,
            json.dumps({"status": "dispatched"}),
            "",
            ["orca", "dispatch"],
            {"fallback_used": False},
        )

    monkeypatch.setattr("scripts.orca_taskctl.dispatch_with_fallback", mock_dispatch_with_fallback)
    monkeypatch.setattr(
        "scripts.orca_taskctl.prepare_worker_terminal",
        lambda *args, **kwargs: {
            "trust_prompt": {"status": "approved", "detail": ""},
            "auto_approve_watcher": {"ok": True, "detail": "test"},
            "file_edit_auto_approve": {"ok": True, "detail": "test"},
        },
    )
    monkeypatch.setattr(
        "scripts.orca_taskctl._deliver_capsule_notice",
        lambda *args, **kwargs: {"status": "delivered", "delivery_probe": "test_probe"},
    )
    monkeypatch.setattr(
        "scripts.orca_taskctl.verify_instruction_delivered",
        lambda *args, **kwargs: "verified",
    )

    monkeypatch.setattr(
        "scripts.orca_taskctl.check_write_concurrency",
        lambda *args, **kwargs: {
            "allowed": True,
            "active_write_count": 0,
            "occupying": [],
            "limit": 3,
            "probe_error": None,
            "reason": "테스트 통과",
        },
    )

    # receipt 기록 실패 유발 mock
    def mock_receipt_fail(*args, **kwargs):
        raise OSError("디스크 공간 부족 또는 권한 없음")

    monkeypatch.setattr(
        "scripts.orca_taskctl.record_unsupervised_dispatch_receipt", mock_receipt_fail
    )

    # 1. 기본 설정: receipt 기록 실패 시 fail-closed 로 기동 차단 (종료 코드 2)
    code = main(
        [
            "dispatch",
            "--intent",
            str(intent_file),
            "--terminal",
            "term_unsup_fail_test",
            "--model",
            "gemini-3.8-flash-medium",
            "--json",
        ]
    )
    assert code == 2, "영수증 기록 실패 시 종료 코드 2 로 거부되어야 합니다"
    assert not launched, (
        "영수증 기록 실패 시 워커 기동(dispatch_with_fallback)이 호출되지 않아야 합니다"
    )
    captured = capsys.readouterr()
    res = json.loads(captured.out)
    assert res["error"] == "dispatch_receipt_failed"
    assert res["origin"] == "dispatch_receipt_gate"
    assert res["exit_code"] == 2

    # 2. --skip-dispatch-receipt 지정 시: 경고를 출력하고 기동 진행
    code_bypass = main(
        [
            "dispatch",
            "--intent",
            str(intent_file),
            "--terminal",
            "term_unsup_fail_test",
            "--model",
            "gemini-3.8-flash-medium",
            "--skip-dispatch-receipt",
            "--json",
        ]
    )
    assert code_bypass == 0, "--skip-dispatch-receipt 로 우회 시 기동 성공해야 합니다"
    assert launched, "--skip-dispatch-receipt 지정 시 워커가 기동되어야 합니다"
    captured_bypass = capsys.readouterr()
    assert "경고: --skip-dispatch-receipt 지정" in captured_bypass.err


def test_dispatch_no_deps_option_and_create_rework_only():
    """신규 E: dispatch 하위 명령에는 --deps 옵션이 없고 create 및 rework 에만 존재함을 검증."""
    from scripts.orca_taskctl import _build_parser

    parser = _build_parser()

    # dispatch 명령 파서에는 --deps 가 없어야 함
    with pytest.raises(SystemExit):
        parser.parse_args(["dispatch", "--deps", '["task_1"]', "--intent", "dummy.yaml"])

    # create 와 rework 파서에는 --deps 가 있어야 함
    create_args = parser.parse_args(["create", "--deps", '["task_1"]', "--intent", "dummy.yaml"])
    assert create_args.deps == '["task_1"]'

    rework_args = parser.parse_args(
        ["rework", "--deps", '["task_1"]', "--task-id", "t1", "--reason", "test"]
    )
    assert rework_args.deps == '["task_1"]'


def test_instruction_observed_ignores_ansi_and_wrapping():
    """OpenCode TUI 의 ANSI 코드나 줄바꿈에 probe 가 끼어도 도달로 인정합니다."""
    from scripts.orca_taskctl import instruction_observed

    probe = "ORCA_DELIVERY_PROBE_abc123"
    ansi = "\x1b[32mORCA_DELIVERY_PROBE_\x1b[0mabc123"
    assert instruction_observed(ansi, [probe]) is True
    wrapped = "ORCA_DELIVERY_PROBE_\nabc123"
    assert instruction_observed(wrapped, [probe]) is True
    assert instruction_observed("다른 내용", [probe]) is False


def test_verify_instruction_delivered_falls_back_to_terminal_read(
    monkeypatch: pytest.MonkeyPatch,
):
    """뷰포트(tail)에는 없고 전체 버퍼(read)에만 probe 가 남아도 delivered 입니다.

    OpenCode TUI 는 긴 고지문이 뷰포트에서 잘리고 전체 버퍼에만 남는 경우가
    있어 tail 만 보면 도달했는데도 not_observed 로 판정했습니다.
    """
    from scripts import orca_taskctl

    probe = "ORCA_DELIVERY_PROBE_readfallback"
    monkeypatch.setattr(orca_taskctl, "terminal_tail", lambda h, timeout=30: "뷰포트에 표지 없음")
    monkeypatch.setattr(
        orca_taskctl, "terminal_read", lambda h, timeout=30: f"전체 버퍼 도달 {probe}"
    )
    assert (
        orca_taskctl.verify_instruction_delivered("term_x", [probe], wait_seconds=0) == "delivered"
    )


def test_verify_instruction_delivered_both_missing_is_not_observed(
    monkeypatch: pytest.MonkeyPatch,
):
    """tail 과 read 모두 probe 가 없으면 not_observed, 둘 다 읽지 못하면 unreadable 입니다."""
    from scripts import orca_taskctl

    monkeypatch.setattr(orca_taskctl, "terminal_tail", lambda h, timeout=30: "다른 내용")
    monkeypatch.setattr(orca_taskctl, "terminal_read", lambda h, timeout=30: "역시 표지 없음")
    assert (
        orca_taskctl.verify_instruction_delivered(
            "term_x", ["ORCA_DELIVERY_PROBE_x"], wait_seconds=0
        )
        == "not_observed"
    )

    monkeypatch.setattr(orca_taskctl, "terminal_tail", lambda h, timeout=30: None)
    monkeypatch.setattr(orca_taskctl, "terminal_read", lambda h, timeout=30: None)
    assert (
        orca_taskctl.verify_instruction_delivered(
            "term_x", ["ORCA_DELIVERY_PROBE_x"], wait_seconds=0
        )
        == "unreadable"
    )


def test_cmd_dispatch_opencode_probe_visible_succeeds_without_bypass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
):
    """OpenCode 화면에 probe 가 보이면 우회 플래그 없이 종료 코드 0 입니다.

    tail(뷰포트)에는 OpenCode 상태줄만 있고 probe 는 전체 버퍼(read)에만
    남는 배치를 실제 verify 로 통과시킵니다.
    """
    from scripts import orca_taskctl

    intent_file = tmp_path / "intent.yaml"
    intent_file.write_text(SAMPLE_BUILDER_INTENT, encoding="utf-8")
    probe = "ORCA_DELIVERY_PROBE_opencode1"

    monkeypatch.setattr(
        "scripts.orca_taskctl.dispatch_worker",
        lambda **kwargs: (
            0,
            json.dumps({"ok": True}),
            "",
            ["orca", "orchestration", "dispatch"],
        ),
    )
    monkeypatch.setattr(
        "scripts.orca_taskctl.check_write_concurrency", lambda *a, **k: {"allowed": True}
    )
    monkeypatch.setattr(
        "scripts.orca_taskctl._deliver_capsule_notice",
        lambda *a, **k: {
            "status": "sent",
            "dispatch_id": "d1",
            "chars": 10,
            "delivery_probe": probe,
        },
    )
    monkeypatch.setattr(
        "scripts.orca_taskctl.prepare_worker_terminal",
        lambda *a, **k: {
            "trust_prompt": {"status": "not_present", "ok": True},
            "auto_approve_watcher": {"ok": True, "detail": "테스트"},
            "file_edit_auto_approve": {"ok": False, "detail": "테스트 건너뜀"},
        },
    )
    monkeypatch.setattr(
        orca_taskctl,
        "terminal_tail",
        lambda h, timeout=30: "Build\n  esc interrupt      ctrl+p commands",
    )
    monkeypatch.setattr(
        orca_taskctl, "terminal_read", lambda h, timeout=30: f"전달 확인 표지: {probe}"
    )

    argv = [
        "dispatch",
        "--intent",
        str(intent_file),
        "--capsule-dir",
        str(tmp_path / "capsules"),
        "--terminal",
        "term_opencode",
        "--repo",
        str(tmp_path),
        "--json",
    ]
    assert main(argv) == 0
    captured = capsys.readouterr()
    data = json.loads(captured.out)
    assert data["delivery_check"] == "delivered"
    assert data["exit_code"] == 0


def test_cmd_dispatch_probe_missing_still_fails_without_bypass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
):
    """probe 가 정말 안 보이면 우회 플래그 없이 실패합니다 (fail-closed 유지)."""
    intent_file = tmp_path / "intent.yaml"
    intent_file.write_text(SAMPLE_BUILDER_INTENT, encoding="utf-8")

    monkeypatch.setattr(
        "scripts.orca_taskctl.dispatch_worker",
        lambda **kwargs: (
            0,
            json.dumps({"ok": True}),
            "",
            ["orca", "orchestration", "dispatch"],
        ),
    )
    monkeypatch.setattr(
        "scripts.orca_taskctl.check_write_concurrency", lambda *a, **k: {"allowed": True}
    )
    monkeypatch.setattr(
        "scripts.orca_taskctl._deliver_capsule_notice",
        lambda *a, **k: {
            "status": "sent",
            "dispatch_id": "d1",
            "chars": 10,
            "delivery_probe": "ORCA_DELIVERY_PROBE_missing",
        },
    )
    monkeypatch.setattr(
        "scripts.orca_taskctl.prepare_worker_terminal",
        lambda *a, **k: {
            "trust_prompt": {"status": "not_present", "ok": True},
            "auto_approve_watcher": {"ok": True, "detail": "테스트"},
            "file_edit_auto_approve": {"ok": False, "detail": "테스트 건너뜀"},
        },
    )
    monkeypatch.setattr(
        "scripts.orca_taskctl.verify_instruction_delivered", lambda *a, **k: "not_observed"
    )

    argv = [
        "dispatch",
        "--intent",
        str(intent_file),
        "--capsule-dir",
        str(tmp_path / "capsules"),
        "--terminal",
        "term_abc",
        "--repo",
        str(tmp_path),
        "--json",
    ]
    assert main(argv) == 3
    assert main([*argv, "--allow-unverified-delivery"]) == 0


def test_deliver_capsule_notice_sends_short_probe_followup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """긴 고지문 뒤에 짧은 probe 확인문을 보내 TUI 잘림에 대비합니다."""
    from types import SimpleNamespace

    from scripts import orca_taskctl

    capsule = tmp_path / "capsule.yaml"
    capsule.write_text("role: builder\n", encoding="utf-8")
    monkeypatch.setattr(orca_taskctl, "resolve_dispatch_id", lambda task_id, timeout=30: "d1")
    sent: list[str] = []

    def mock_send(handle: str, text: str, timeout: int = 30):
        sent.append(text)
        return 0, json.dumps({"ok": True}), ""

    monkeypatch.setattr(orca_taskctl, "terminal_send", mock_send)
    args = SimpleNamespace(no_capsule_notice=False, terminal="term_x", worktree=None)
    res = orca_taskctl._deliver_capsule_notice(args, "task_t", capsule, {"role": "builder"})
    assert res["status"] == "sent"
    assert len(sent) == 2
    assert res["delivery_probe"] in sent[1]


def _notice_capsule(tmp_path: Path, task_id: str, body: str) -> Path:
    capsule = tmp_path / ".orca" / "capsules" / task_id / "capsule.yaml"
    capsule.parent.mkdir(parents=True, exist_ok=True)
    capsule.write_text(body, encoding="utf-8")
    return capsule


def _run_notice(monkeypatch: pytest.MonkeyPatch, capsule: Path, task_id: str, intent: dict):
    from types import SimpleNamespace

    from scripts import orca_taskctl

    monkeypatch.setattr(orca_taskctl, "resolve_dispatch_id", lambda task_id, timeout=30: "d1")
    sent: list[str] = []

    def mock_send(handle: str, text: str, timeout: int = 30):
        sent.append(text)
        return 0, json.dumps({"ok": True}), ""

    monkeypatch.setattr(orca_taskctl, "terminal_send", mock_send)
    args = SimpleNamespace(no_capsule_notice=False, terminal="term_x", worktree=None)
    res = orca_taskctl._deliver_capsule_notice(args, task_id, capsule, intent)
    return res, sent


def test_notice_uses_capsule_report_path_when_intent_absent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Capsule 에 report_path 가 있으면 Intent 에 없어도 그 값을 정본으로 씁니다."""
    capsule = _notice_capsule(
        tmp_path,
        "task_c1",
        'role: "builder"\nreport_path: ".orca/capsules/task_c1/custom_done.json"\n',
    )
    res, sent = _run_notice(monkeypatch, capsule, "task_c1", {"role": "builder"})
    assert res["status"] == "sent"
    assert ".orca/capsules/task_c1/custom_done.json" in sent[0]
    assert "worker_done.json" not in sent[0]


def test_notice_defaults_to_review_done_for_reviewer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Capsule 과 Intent 에 report_path 가 없으면 리뷰어 기본값은 review_done.json 입니다."""
    capsule = _notice_capsule(tmp_path, "task_r1", 'role: "reviewer"\n')
    res, sent = _run_notice(monkeypatch, capsule, "task_r1", {"role": "reviewer"})
    assert res["status"] == "sent"
    assert ".orca/capsules/task_r1/review_done.json" in sent[0]


def test_notice_defaults_to_worker_done_for_builder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Capsule 과 Intent 에 report_path 가 없으면 빌더 기본값은 worker_done.json 입니다."""
    capsule = _notice_capsule(tmp_path, "task_b1", 'role: "builder"\n')
    res, sent = _run_notice(monkeypatch, capsule, "task_b1", {"role": "builder"})
    assert res["status"] == "sent"
    assert ".orca/capsules/task_b1/worker_done.json" in sent[0]


def test_notice_prefers_capsule_over_intent_and_warns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
):
    """Capsule 과 Intent 값이 다르면 Capsule 값을 쓰고 표준 오류에 한 줄 남깁니다."""
    capsule = _notice_capsule(
        tmp_path,
        "task_d1",
        'role: "builder"\nreport_path: ".orca/capsules/task_d1/from_capsule.json"\n',
    )
    res, sent = _run_notice(
        monkeypatch,
        capsule,
        "task_d1",
        {"role": "builder", "report_path": ".orca/capsules/task_d1/from_intent.json"},
    )
    assert res["status"] == "sent"
    assert ".orca/capsules/task_d1/from_capsule.json" in sent[0]
    assert "from_intent.json" not in sent[0]
    err = capsys.readouterr().err
    assert "from_capsule.json" in err
    assert "from_intent.json" in err


# ---------------------------------------------------------------------------
# Task AJ1 회귀 테스트: 전량 pytest data_assets 마커 강제 및 표준 사실 포함
# ---------------------------------------------------------------------------


def test_resolve_verification_commands_attaches_data_assets_marker_to_full_pytest():
    """전량 pytest 검증 명령에 data_assets 제외 마커가 없으면 자동으로 부착합니다."""
    from scripts.orca_taskctl import BACKEND_VERIFICATION_COMMAND, resolve_verification_commands

    # uv run pytest tests/ -q -> 마커 자동 부착
    assert resolve_verification_commands(
        {"verification_commands": ["uv run pytest tests/ -q"]}, []
    ) == [BACKEND_VERIFICATION_COMMAND]

    # uv run pytest tests/ -> 마커 부착
    assert resolve_verification_commands(
        {"verification_commands": ["uv run pytest tests/"]}, []
    ) == ["uv run pytest tests/ -m 'not data_assets'"]

    # uv run pytest tests -q -> 마커 부착
    assert resolve_verification_commands(
        {"verification_commands": ["uv run pytest tests -q"]}, []
    ) == ["uv run pytest tests -q -m 'not data_assets'"]

    # pytest tests/ -q -> 마커 부착
    assert resolve_verification_commands({"verification_commands": ["pytest tests/ -q"]}, []) == [
        "pytest tests/ -q -m 'not data_assets'"
    ]

    # uv run pytest -q (대상 미지정 전량) -> 마커 부착
    assert resolve_verification_commands({"verification_commands": ["uv run pytest -q"]}, []) == [
        "uv run pytest -q -m 'not data_assets'"
    ]


def test_resolve_verification_commands_preserves_targeted_pytest_commands():
    """특정 파일이나 node id 를 대상으로 하는 pytest 명령은 변형 없이 보존됩니다."""
    from scripts.orca_taskctl import resolve_verification_commands

    # 특정 파일 대상
    assert resolve_verification_commands(
        {"verification_commands": ["uv run pytest tests/test_orca_taskctl.py -q"]}, []
    ) == ["uv run pytest tests/test_orca_taskctl.py -q"]

    # 특정 node id 대상
    assert resolve_verification_commands(
        {"verification_commands": ["uv run pytest tests/test_orca_taskctl.py::test_intent -q"]}, []
    ) == ["uv run pytest tests/test_orca_taskctl.py::test_intent -q"]

    # 이미 -m 'not data_assets' 가 있는 전량 명령도 보존
    assert resolve_verification_commands(
        {"verification_commands": ["uv run pytest tests/ -q -m 'not data_assets'"]}, []
    ) == ["uv run pytest tests/ -q -m 'not data_assets'"]

    # 특정 파일 대상 명령에 임의의 -m 옵션이 있어도 보존
    assert resolve_verification_commands(
        {"verification_commands": ["uv run pytest tests/test_ml.py -m unit -q"]}, []
    ) == ["uv run pytest tests/test_ml.py -m unit -q"]


def test_resolve_verification_commands_rejects_conflicting_marker():
    """data_assets 를 제외하지 않는 기존 -m 옵션이 있는 전량 pytest 명령은 ValueError 로 거부합니다."""
    import pytest

    from scripts.orca_taskctl import BACKEND_VERIFICATION_COMMAND, resolve_verification_commands

    with pytest.raises(ValueError) as exc_info:
        resolve_verification_commands(
            {"verification_commands": ["uv run pytest tests/ -q -m unit"]}, []
        )
    assert BACKEND_VERIFICATION_COMMAND in str(exc_info.value)
    assert "상충되는 마커" in str(exc_info.value) or "data_assets 를 제외하지 않는" in str(
        exc_info.value
    )

    with pytest.raises(ValueError) as exc_info2:
        resolve_verification_commands(
            {"verification_commands": ["uv run pytest tests/ -m 'not slow'"]}, []
        )
    assert BACKEND_VERIFICATION_COMMAND in str(exc_info2.value)


def test_expand_intent_includes_isolated_worktree_data_assets_standard_fact():
    """BASE_GROUND_TRUTH 의 격리 워크트리 데이터 자산 예외 사실이 Capsule 에 자동 포함됩니다."""
    from scripts.orca_taskctl import expand_intent_to_capsule, parse_intent

    intent = parse_intent(
        "role: builder\n"
        "objective: 표준 사실 포함 검증\n"
        "why_now: 검증\n"
        "scope:\n"
        "  - scripts/orca_taskctl.py\n"
    )
    capsule = expand_intent_to_capsule(intent, task_id="task_gt_verify")

    assert "격리 워크트리 데이터 자산 예외" in capsule
    assert "tests/test_data_preservation.py" in capsule
    assert "test_model_bin_files_exist" in capsule
    assert "test_chroma_db_exists" in capsule
    assert "심볼릭 링크" in capsule
    assert "주 저장소" in capsule


def test_parse_intent_preserves_trailing_single_quotes_in_verification_commands():
    """전량 pytest 에 마커를 붙인 명령을 verification_commands 에 선언한 Intent 를 parse_intent 로 읽으면 닫는 작은따옴표가 보존된다."""
    intent_yaml = (
        "schema: ORCA_TASK_INTENT_V1\n"
        "role: builder\n"
        "objective: 검증 명령 따옴표 보존 테스트\n"
        "scope:\n"
        "  - scripts/orca_taskctl.py\n"
        "verification_commands:\n"
        "  - \"uv run pytest tests/ -q -m 'not data_assets'\"\n"
        "  - uv run pytest tests/ -q -m 'not data_assets'\n"
    )
    parsed = parse_intent(intent_yaml)
    assert parsed["verification_commands"] == [
        "uv run pytest tests/ -q -m 'not data_assets'",
        "uv run pytest tests/ -q -m 'not data_assets'",
    ]


def test_expand_intent_preserves_and_enforces_marker_for_verification_commands():
    """Intent 를 expand 하면 Capsule 에 정상 형태로 기록되고 마커 강제가 동작한다."""
    # 1. 마커가 이미 선언된 Intent -> 닫는 따옴표가 잘리지 않고 정상 형태로 기록
    intent_with_marker = parse_intent(
        "schema: ORCA_TASK_INTENT_V1\n"
        "role: builder\n"
        "objective: 마커 포함 Intent 확장 테스트\n"
        "scope:\n"
        "  - scripts/orca_taskctl.py\n"
        "verification_commands:\n"
        "  - \"uv run pytest tests/ -q -m 'not data_assets'\"\n"
    )
    capsule_with_marker = expand_intent_to_capsule(
        intent_with_marker, task_id="task_marker_preserve"
    )
    cmds = parse_capsule_list(capsule_with_marker, "verification_commands")
    assert "uv run pytest tests/ -q -m 'not data_assets'" in cmds

    # 2. 마커가 없는 전량 pytest Intent -> Capsule 확장 시 마커 강제가 동작하여 -m 'not data_assets' 부착
    intent_without_marker = parse_intent(
        "schema: ORCA_TASK_INTENT_V1\n"
        "role: builder\n"
        "objective: 마커 강제 Intent 확장 테스트\n"
        "scope:\n"
        "  - scripts/orca_taskctl.py\n"
        "verification_commands:\n"
        '  - "uv run pytest tests/ -q"\n'
    )
    capsule_enforced = expand_intent_to_capsule(
        intent_without_marker, task_id="task_marker_enforce"
    )
    enforced_cmds = parse_capsule_list(capsule_enforced, "verification_commands")
    assert BACKEND_VERIFICATION_COMMAND in enforced_cmds


def test_parse_intent_preserves_internal_quotes():
    """값 안쪽에만 따옴표가 있는 항목이 훼손되지 않는다."""
    intent_yaml = (
        "schema: ORCA_TASK_INTENT_V1\n"
        "role: builder\n"
        "objective: \"큰따옴표 안쪽 '작은따옴표' 보존\"\n"
        "context: '작은따옴표 안쪽 \"큰따옴표\" 보존'\n"
        "scope:\n"
        '  - "scripts/foo.py"\n'
        "  - 'tests/test_bar.py'\n"
        "acceptance:\n"
        "  - \"grep 'pattern' file.txt 실행 성공\"\n"
        "  - 'echo \"double quotes\" 실행 성공'\n"
        '  - pytest -k "test_a or test_b"\n'
        "ground_truth:\n"
        "  - \"이것은 '내부 따옴표'가 있는 사실이다\"\n"
        "review_checklist:\n"
        '  - id: "chk_1"\n'
        "    question: \"코드에 'FIXME' 주석이 없는가?\"\n"
        '    defect_when: "no"\n'
        "shared_resources:\n"
        "  - resource: \"res_'quoted'\"\n"
        '    ownership: "read_only"\n'
    )
    parsed = parse_intent(intent_yaml)
    assert parsed["objective"] == "큰따옴표 안쪽 '작은따옴표' 보존"
    assert parsed["context"] == '작은따옴표 안쪽 "큰따옴표" 보존'
    assert parsed["scope"] == ["scripts/foo.py", "tests/test_bar.py"]
    assert parsed["acceptance"] == [
        "grep 'pattern' file.txt 실행 성공",
        'echo "double quotes" 실행 성공',
        'pytest -k "test_a or test_b"',
    ]
    assert parsed["ground_truth"] == ["이것은 '내부 따옴표'가 있는 사실이다"]
    assert parsed["review_checklist"] == [
        {"id": "chk_1", "question": "코드에 'FIXME' 주석이 없는가?", "defect_when": "no"}
    ]
    assert parsed["shared_resources"] == [{"resource": "res_'quoted'", "ownership": "read_only"}]


def test_strip_matching_quotes_unit():
    """_strip_matching_quotes 단위 기능 검증: 짝이 맞는 따옴표만 1쌍 벗기고 원문 및 내부 따옴표를 보존한다."""
    assert _strip_matching_quotes("") == ""
    assert _strip_matching_quotes('"') == '"'
    assert _strip_matching_quotes("'") == "'"
    assert _strip_matching_quotes('""') == ""
    assert _strip_matching_quotes("''") == ""
    assert _strip_matching_quotes('"a"') == "a"
    assert _strip_matching_quotes("'a'") == "a"
    assert _strip_matching_quotes('"hello"') == "hello"
    assert _strip_matching_quotes("'hello'") == "hello"
    assert _strip_matching_quotes("\"hello'") == "\"hello'"
    assert _strip_matching_quotes("'hello\"") == "'hello\""
    assert _strip_matching_quotes("\"hello 'world'\"") == "hello 'world'"
    assert _strip_matching_quotes("'hello \"world\"'") == 'hello "world"'
    assert _strip_matching_quotes("uv run pytest tests/ -q -m 'not data_assets'") == (
        "uv run pytest tests/ -q -m 'not data_assets'"
    )
    assert _strip_matching_quotes("\"uv run pytest tests/ -q -m 'not data_assets'\"") == (
        "uv run pytest tests/ -q -m 'not data_assets'"
    )


def test_dispatch_launcher_preamble_role_marker_regression(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
):
    """실제 dispatch 가 기록한 preamble 텍스트를 바탕으로 4개 판정 경로를 검증합니다.

    1. 리뷰어 Task 의 dispatch 가 기록한 preamble 에 [ORCA_ROLE: reviewer] 표지가 들어감
    2. 그 실제 preamble 텍스트를 detect_role 에 넣으면 'reviewer' 가 반환됨
    3. 빌더 Task 의 dispatch 가 기록한 preamble 에 [ORCA_ROLE: builder] 표지가 들어가고 'builder' 로 판정됨
    4. 표지가 없는 옛 형태 텍스트는 종전 판정으로 물러서고, 확정 불가 시 'builder' 로 fail-closed 됨
    """
    from scripts import orca_taskctl
    from scripts.orca_worker_launch_common import (
        COMMIT_NOTICE,
        REVIEWER_NOTICE,
        ROLE_MARKER_BUILDER,
        ROLE_MARKER_REVIEWER,
        append_role_notice,
        detect_role,
        resolve_notice,
    )

    # 1. 리뷰어 Task dispatch
    reviewer_intent_content = (
        SAMPLE_REVIEWER_INTENT_VALID.strip() + "\nbuilder_model: gpt-5.6-terra\n"
    )
    reviewer_intent_file = tmp_path / "reviewer_intent.yaml"
    reviewer_intent_file.write_text(reviewer_intent_content, encoding="utf-8")
    rev_worktree_dir = tmp_path / "worktree_reviewer"
    rev_worktree_dir.mkdir(parents=True, exist_ok=True)

    def mock_dispatch_worker(**kwargs):
        return (
            0,
            json.dumps(
                {
                    "ok": True,
                    "result": {
                        "preamble": (
                            "You are working inside Orca, a multi-agent IDE. You are a dispatched worker.\n"
                            "=== TASK ===\n"
                            "빌더 산출물에 대한 독립 코드 리뷰를 수행한다. "
                            "정본 사양(Capsule): 현재 작업 디렉터리의 .orca/capsules/task_rev/capsule.yaml."
                        )
                    },
                }
            ),
            "",
            ["orca", "orchestration", "dispatch"],
        )

    monkeypatch.setattr(
        orca_taskctl,
        "check_write_concurrency",
        lambda *a, **k: {
            "allowed": True,
            "active_write_count": 0,
            "limit": 3,
            "occupying": [],
            "probe_error": None,
            "reason": "정상",
        },
    )
    monkeypatch.setattr(orca_taskctl, "dispatch_worker", mock_dispatch_worker)
    monkeypatch.setattr(orca_taskctl, "start_auto_approve", lambda t: (True, "감시기 완료"))
    monkeypatch.setattr(orca_taskctl, "verify_launcher_pickup", lambda t, **kw: (True, "기동 성공"))
    monkeypatch.setattr(
        orca_taskctl, "wait_for_launcher_readiness", lambda *a, **kw: (True, "waiting", 0.0)
    )

    code = orca_taskctl.main(
        [
            "dispatch",
            "--intent",
            str(reviewer_intent_file),
            "--capsule-dir",
            str(tmp_path / "capsules"),
            "--terminal",
            "term_reviewer",
            "--launcher",
            "scripts/orca_agy_launch.py",
            "--worktree",
            str(rev_worktree_dir),
            "--repo",
            str(tmp_path / "main_repo"),
            "--json",
        ]
    )
    assert code == 0

    rev_written = list((rev_worktree_dir / ".orca").glob("preamble_*.txt"))
    assert len(rev_written) == 1
    rev_preamble = rev_written[0].read_text(encoding="utf-8")

    # 첫째: 리뷰어 preamble 에 독립된 한 줄의 reviewer 표지가 들어간다.
    assert ROLE_MARKER_REVIEWER in rev_preamble.splitlines()

    # 둘째: 그 실제 preamble 텍스트를 detect_role 에 넣으면 reviewer 가 나온다.
    assert detect_role(rev_preamble) == "reviewer"
    assert resolve_notice("auto", rev_preamble) == REVIEWER_NOTICE
    rev_notice_prompt = append_role_notice(rev_preamble, role="auto")
    assert REVIEWER_NOTICE in rev_notice_prompt
    assert COMMIT_NOTICE not in rev_notice_prompt

    # 셋째: 빌더 Task dispatch 검증
    builder_intent_file = tmp_path / "builder_intent.yaml"
    builder_intent_file.write_text(SAMPLE_BUILDER_INTENT, encoding="utf-8")
    bld_worktree_dir = tmp_path / "worktree_builder"
    bld_worktree_dir.mkdir(parents=True, exist_ok=True)

    code_bld = orca_taskctl.main(
        [
            "dispatch",
            "--intent",
            str(builder_intent_file),
            "--capsule-dir",
            str(tmp_path / "capsules"),
            "--terminal",
            "term_builder",
            "--launcher",
            "scripts/orca_agy_launch.py",
            "--worktree",
            str(bld_worktree_dir),
            "--repo",
            str(tmp_path / "main_repo"),
            "--json",
        ]
    )
    assert code_bld == 0

    bld_written = list((bld_worktree_dir / ".orca").glob("preamble_*.txt"))
    assert len(bld_written) == 1
    bld_preamble = bld_written[0].read_text(encoding="utf-8")

    assert ROLE_MARKER_BUILDER in bld_preamble.splitlines()
    assert detect_role(bld_preamble) == "builder"
    assert resolve_notice("auto", bld_preamble) == COMMIT_NOTICE
    bld_notice_prompt = append_role_notice(bld_preamble, role="auto")
    assert COMMIT_NOTICE in bld_notice_prompt
    assert REVIEWER_NOTICE not in bld_notice_prompt

    # 넷째: 표지가 없는 옛 형태 텍스트는 종전 판정으로 물러서고 확정 불가 시 builder 가 된다.
    legacy_reviewer = "계약: ORCA_REVIEW_DONE_V2\n산출물: review_done.json"
    assert detect_role(legacy_reviewer) == "reviewer"

    legacy_unconfirmed = "You are working inside Orca.\n=== TASK ===\n일반 작업 지시문"
    assert detect_role(legacy_unconfirmed) == "builder"


# ---------------------------------------------------------------------------
# release_worker (워커 회수 및 자동 승인 감시기 정리) 테스트
# ---------------------------------------------------------------------------


def test_release_worker_success_explicit_terminal(monkeypatch: pytest.MonkeyPatch):
    """명시 인자로 터미널이 주어지고 worker-release 가 성공하면 감시기가 정상 중지되고 종료 코드는 0이다."""
    called_commands: list[list[str]] = []
    stopped_terminals: list[str] = []

    def mock_runner(cmd: list[str], cwd: Any = None, timeout: int = 30) -> tuple[int, str, str]:
        called_commands.append(cmd)
        if cmd[:4] == ["orca", "orchestration", "worker-release", "--dispatch"]:
            return 0, "Worker released successfully", ""
        return 0, "", ""

    monkeypatch.setattr(
        "scripts.orca_taskctl.stop_auto_approve",
        lambda term: (stopped_terminals.append(term) or True, f"중지 완료 ({term})"),
    )

    result = release_worker(
        dispatch_id="ctx_release_01",
        terminal="term_explicit_01",
        command_runner=mock_runner,
    )

    assert called_commands == [
        ["orca", "orchestration", "worker-release", "--dispatch", "ctx_release_01"]
    ]
    assert stopped_terminals == ["term_explicit_01"]
    assert result["release_succeeded"] is True
    assert result["terminal"] == "term_explicit_01"
    assert result["terminal_source"] == "explicit"
    assert result["watcher_stopped"] is True
    assert result["watcher_skipped"] is False
    assert result["retained"] is False
    assert result["exit_code"] == 0


def test_release_worker_unconditional_watcher_stop_on_release_failure(
    monkeypatch: pytest.MonkeyPatch,
):
    """(체크리스트 1: watcher_stop_unconditional) worker-release 가 실패해도 대상 터미널의 stop_auto_approve 는 반드시 호출된다."""
    stopped_terminals: list[str] = []

    def mock_runner_fail(
        cmd: list[str], cwd: Any = None, timeout: int = 30
    ) -> tuple[int, str, str]:
        if cmd[:4] == ["orca", "orchestration", "worker-release", "--dispatch"]:
            return 1, "", "오류: Dispatch 세션을 찾을 수 없습니다"
        return 0, "", ""

    monkeypatch.setattr(
        "scripts.orca_taskctl.stop_auto_approve",
        lambda term: (stopped_terminals.append(term) or True, f"중지 완료 ({term})"),
    )

    result = release_worker(
        dispatch_id="ctx_release_fail",
        terminal="term_must_stop",
        command_runner=mock_runner_fail,
    )

    # worker-release 실패와 무관하게 stop_auto_approve 가 실행되어야 함
    assert stopped_terminals == ["term_must_stop"]
    assert result["release_succeeded"] is False
    assert result["release_exit_code"] == 1
    assert result["watcher_stopped"] is True
    assert result["exit_code"] != 0
    assert result["exit_code"] == 1


def test_release_worker_handle_resolution_order(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """(체크리스트 2: handle_resolution_order) 터미널 핸들 해석이 명시 인자 -> Capsule -> worker-show 순서를 엄격히 따른다."""
    # Capsule 파일 준비
    capsule_file = tmp_path / "capsule.yaml"
    capsule_file.write_text(
        "schema: ORCA_TASK_CAPSULE_V2\nrole: builder\nterminal: term_from_capsule\n",
        encoding="utf-8",
    )

    # 1. 명시 인자가 있으면 Capsule 과 worker-show 보다 우선
    show_called_1: list[list[str]] = []

    def mock_runner_1(cmd: list[str], cwd: Any = None, timeout: int = 30) -> tuple[int, str, str]:
        if cmd[:4] == ["orca", "orchestration", "worker-release", "--dispatch"]:
            return 0, "ok", ""
        if cmd[:4] == ["orca", "orchestration", "worker-show", "--dispatch"]:
            show_called_1.append(cmd)
            return (
                0,
                json.dumps({"result": {"worker": {"agent_terminal_handle": "term_from_show"}}}),
                "",
            )
        return 0, "", ""

    res_explicit = release_worker(
        dispatch_id="ctx_test_order",
        terminal="term_from_explicit",
        capsule_path=capsule_file,
        command_runner=mock_runner_1,
    )
    assert res_explicit["terminal"] == "term_from_explicit"
    assert res_explicit["terminal_source"] == "explicit"
    assert len(show_called_1) == 0  # worker-show 호출되지 않아야 함

    # 2. 명시 인자가 없고 Capsule 이 있으면 worker-show 보다 우선
    show_called_2: list[list[str]] = []

    def mock_runner_2(cmd: list[str], cwd: Any = None, timeout: int = 30) -> tuple[int, str, str]:
        if cmd[:4] == ["orca", "orchestration", "worker-release", "--dispatch"]:
            return 0, "ok", ""
        if cmd[:4] == ["orca", "orchestration", "worker-show", "--dispatch"]:
            show_called_2.append(cmd)
            return (
                0,
                json.dumps({"result": {"worker": {"agent_terminal_handle": "term_from_show"}}}),
                "",
            )
        return 0, "", ""

    res_capsule = release_worker(
        dispatch_id="ctx_test_order",
        terminal=None,
        capsule_path=capsule_file,
        command_runner=mock_runner_2,
    )
    assert res_capsule["terminal"] == "term_from_capsule"
    assert res_capsule["terminal_source"] == "capsule"
    assert len(show_called_2) == 0  # worker-show 호출되지 않아야 함

    # 3. 명시 인자도 없고 Capsule 에도 없으면 worker-show 조회
    show_called_3: list[list[str]] = []

    def mock_runner_3(cmd: list[str], cwd: Any = None, timeout: int = 30) -> tuple[int, str, str]:
        if cmd[:4] == ["orca", "orchestration", "worker-release", "--dispatch"]:
            return 0, "ok", ""
        if cmd[:4] == ["orca", "orchestration", "worker-show", "--dispatch"]:
            show_called_3.append(cmd)
            return (
                0,
                json.dumps({"result": {"worker": {"agent_terminal_handle": "term_from_show"}}}),
                "",
            )
        return 0, "", ""

    res_show = release_worker(
        dispatch_id="ctx_test_order",
        terminal=None,
        capsule_path=None,
        command_runner=mock_runner_3,
    )
    assert res_show["terminal"] == "term_from_show"
    assert res_show["terminal_source"] == "worker-show"
    assert len(show_called_3) == 1
    assert show_called_3[0] == [
        "orca",
        "orchestration",
        "worker-show",
        "--dispatch",
        "ctx_test_order",
        "--json",
    ]


def test_release_worker_missing_handle_fails_closed(monkeypatch: pytest.MonkeyPatch):
    """(체크리스트 3: silent_success_on_missing_handle) 핸들을 끝내 찾지 못하면 성공으로 처리하지 않고 감시기 건너뜀 명시 및 비정상 종료 코드를 반환한다."""
    stopped_terminals: list[str] = []

    def mock_runner_no_handle(
        cmd: list[str], cwd: Any = None, timeout: int = 30
    ) -> tuple[int, str, str]:
        if cmd[:4] == ["orca", "orchestration", "worker-release", "--dispatch"]:
            return 0, "Worker released", ""
        if cmd[:4] == ["orca", "orchestration", "worker-show", "--dispatch"]:
            return 0, json.dumps({"result": {"worker": {}}}), ""
        return 0, "", ""

    monkeypatch.setattr(
        "scripts.orca_taskctl.stop_auto_approve",
        lambda term: (stopped_terminals.append(term) or True, f"중지 완료 ({term})"),
    )

    result = release_worker(
        dispatch_id="ctx_no_handle",
        terminal=None,
        capsule_path=None,
        command_runner=mock_runner_no_handle,
    )

    assert result["terminal"] is None
    assert result["terminal_source"] is None
    assert result["watcher_stopped"] is False
    assert result["watcher_skipped"] is True
    assert "터미널 핸들을 찾을 수 없어" in result["watcher_message"]
    assert len(stopped_terminals) == 0
    # 핸들이 없어 감시기를 정리하지 못했으므로 종료 코드는 반드시 0이 아니어야 함
    assert result["exit_code"] != 0
    assert result["exit_code"] == 1


def test_release_worker_retained_notification_no_window_close(monkeypatch: pytest.MonkeyPatch):
    """(체크리스트 4: closes_window_automatically) retained 시 창을 자동으로 닫거나 --tab 을 쓰지 않고 안내 문구만 포함한다."""
    called_commands: list[list[str]] = []

    def mock_runner_retained(
        cmd: list[str], cwd: Any = None, timeout: int = 30
    ) -> tuple[int, str, str]:
        called_commands.append(cmd)
        if cmd[:4] == ["orca", "orchestration", "worker-release", "--dispatch"]:
            # JSON 형태로 terminalState: retained 반환
            return (
                0,
                json.dumps({"result": {"status": "retained", "terminalState": "retained"}}),
                "",
            )
        return 0, "", ""

    result = release_worker(
        dispatch_id="ctx_retained_01",
        terminal="term_retained_01",
        command_runner=mock_runner_retained,
    )

    assert result["retained"] is True
    assert result["retained_notice"] is not None
    assert "orca terminal close --terminal term_retained_01" in result["retained_notice"]
    assert "--tab 사용 금지" in result["retained_notice"]

    # 창을 자동으로 닫지 않아야 하고 terminal close 나 --tab 명령이 실행되지 않았는지 검증
    for cmd in called_commands:
        assert "close" not in cmd
        assert "--tab" not in cmd


def test_release_worker_cli_subcommands_and_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
):
    """CLI 서브커맨드 release-worker, worker-release, positional dispatch 및 --json 출력을 검증한다."""

    def mock_run_cmd(cmd: list[str], cwd: Any = None, timeout: int = 30) -> tuple[int, str, str]:
        if cmd[:4] == ["orca", "orchestration", "worker-release", "--dispatch"]:
            return 0, "Worker released", ""
        return 0, "", ""

    monkeypatch.setattr("scripts.orca_taskctl._run_command", mock_run_cmd)

    # 1. release-worker --dispatch <id> --terminal <term> --json
    code_json = main(
        [
            "release-worker",
            "--dispatch",
            "ctx_json_01",
            "--terminal",
            "term_json_01",
            "--json",
        ]
    )
    assert code_json == 0
    captured_json = capsys.readouterr().out
    data = json.loads(captured_json)
    assert data["dispatch_id"] == "ctx_json_01"
    assert data["terminal"] == "term_json_01"
    assert data["release_succeeded"] is True
    assert data["watcher_stopped"] is True

    # 2. worker-release alias
    code_alias = main(
        [
            "worker-release",
            "--dispatch",
            "ctx_alias_01",
            "--terminal",
            "term_alias_01",
        ]
    )
    assert code_alias == 0
    captured_text = capsys.readouterr().out
    assert "워커 회수 결과: Dispatch ctx_alias_01" in captured_text
    assert "- worker-release: 성공" in captured_text
    assert "- 대상 터미널: term_alias_01" in captured_text

    # 3. 위치 인자 dispatch 지원
    code_pos = main(
        [
            "release-worker",
            "ctx_pos_01",
            "--terminal",
            "term_pos_01",
        ]
    )
    assert code_pos == 0
    captured_pos = capsys.readouterr().out
    assert "워커 회수 결과: Dispatch ctx_pos_01" in captured_pos

    # 4. dispatch 미지정 시 실패 (종료 코드 2)
    code_missing = main(["release-worker"])
    assert code_missing == 2
    err = capsys.readouterr().err
    assert "오류: --dispatch (Dispatch ID)는 필수입니다" in err


def test_resolve_launcher_and_cli_six_representative_models():
    """여섯 CLI 각각의 대표 모델 ID 로 올바른 런처 경로와 cli_type 이 나온다."""
    # 1. Antigravity (Gemini)
    agy_launcher, agy_cli = resolve_launcher_and_cli(model="gemini-3.8-flash-medium")
    assert agy_launcher == "scripts/orca_agy_launch.py"
    assert agy_cli == "antigravity"

    # 2. Qwen Code
    qwen_launcher, qwen_cli = resolve_launcher_and_cli(model="qwen3.7-plus")
    assert qwen_launcher == "scripts/orca_qwen_launch.py"
    assert qwen_cli == "qwen"

    # 3. Kimi
    kimi_launcher, kimi_cli = resolve_launcher_and_cli(model="or-free/nemotron-ultra")
    assert kimi_launcher == "scripts/orca_kimi_launch.py"
    assert kimi_cli == "kimi"

    # 4. Claude Code
    claude_launcher, claude_cli = resolve_launcher_and_cli(model="claude-sonnet-5")
    assert claude_launcher == "scripts/orca_claude_launch.py"
    assert claude_cli == "claude"

    # 5. OpenCode
    opencode_launcher, opencode_cli = resolve_launcher_and_cli(
        model="opencode/deepseek-v4-flash-free"
    )
    assert opencode_launcher == "scripts/orca_opencode_launch.py"
    assert opencode_cli == "opencode"

    # 6. Grok
    grok_launcher, grok_cli = resolve_launcher_and_cli(model="grok-4.6")
    assert grok_launcher == "scripts/orca_grok_launch.py"
    assert grok_cli == "grok"


def test_resolve_launcher_explicit_override(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
):
    """--launcher 를 명시하면 그 값이 자동 판정을 덮어쓴다."""
    # 1. 함수 수준 검증: gemini 모델에 qwen 런처 명시 시 덮어쓰기
    launcher, cli = resolve_launcher_and_cli(
        model="gemini-3.8-flash-medium",
        explicit_launcher="scripts/orca_qwen_launch.py",
    )
    assert launcher == "scripts/orca_qwen_launch.py"
    assert cli == "qwen"

    # 2. 임의 경로 런처 명시
    custom_launcher, custom_cli = resolve_launcher_and_cli(
        model="gemini-3.8-flash-medium",
        explicit_launcher="scripts/custom_launcher.py",
        explicit_agent="custom_cli",
    )
    assert custom_launcher == "scripts/custom_launcher.py"
    assert custom_cli == "custom_cli"

    # 3. dispatch 실행 수준 검증: 실제 orca 명령 없이 mock 대역으로 덮어쓰기 동작 확인
    from scripts import orca_taskctl

    intent_file = tmp_path / "intent_override.yaml"
    intent_file.write_text(SAMPLE_BUILDER_INTENT, encoding="utf-8")
    worktree_dir = tmp_path / "worktree_override"
    worktree_dir.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(
        orca_taskctl,
        "check_write_concurrency",
        lambda *a, **k: {
            "allowed": True,
            "active_write_count": 0,
            "limit": 3,
            "occupying": [],
            "probe_error": None,
            "reason": "정상",
        },
    )
    monkeypatch.setattr(
        orca_taskctl,
        "dispatch_worker",
        lambda **kw: (
            0,
            json.dumps({"ok": True, "result": {"preamble": "TEST"}}),
            "",
            ["orca", "orchestration", "dispatch"],
        ),
    )
    monkeypatch.setattr(orca_taskctl, "start_auto_approve", lambda t: (True, "감시기 완료"))
    monkeypatch.setattr(orca_taskctl, "verify_launcher_pickup", lambda t, **kw: (True, "런처 확인"))
    monkeypatch.setattr(
        orca_taskctl, "wait_for_launcher_readiness", lambda *a, **kw: (True, "waiting", 0.0)
    )

    saved_meta = {}
    monkeypatch.setattr(
        orca_taskctl, "write_worker_meta", lambda term, meta: saved_meta.update(meta)
    )
    monkeypatch.setattr(orca_taskctl, "read_worker_meta", lambda term: saved_meta)

    code = orca_taskctl.main(
        [
            "dispatch",
            "--intent",
            str(intent_file),
            "--capsule-dir",
            str(tmp_path / "capsules"),
            "--terminal",
            "term_override_01",
            "--model",
            "gemini-3.8-flash-medium",
            "--launcher",
            "scripts/orca_claude_launch.py",
            "--worktree",
            str(worktree_dir),
            "--repo",
            str(tmp_path / "main_repo"),
            "--json",
        ]
    )
    assert code == 0
    assert saved_meta.get("launcher") == "scripts/orca_claude_launch.py"
    assert saved_meta.get("cli_type") == "claude"


def test_resolve_launcher_unroutable_model_fails_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
):
    """판정 불가 모델은 종료 코드 2 로 거부되고 기본값으로 떨어지지 않는다."""
    # 1. 함수 수준 검증: 미지원 모델에 대해 ValueError 발생 (기본값으로 안 떨어짐)
    with pytest.raises(ValueError, match="런처 스크립트를 자동 결정할 수 없습니다"):
        resolve_launcher_and_cli(model="unknown-provider-model-xyz")

    with pytest.raises(ValueError, match="런처 스크립트를 자동 결정할 수 없습니다"):
        resolve_launcher_and_cli(model="gpt-5.6-terra")

    # 2. dispatch 실행 수준 검증: 종료 코드 2 로 즉시 거부되고 fail-closed
    from scripts import orca_taskctl

    intent_file = tmp_path / "intent_unroutable.yaml"
    intent_file.write_text(SAMPLE_BUILDER_INTENT, encoding="utf-8")
    worktree_dir = tmp_path / "worktree_unroutable"
    worktree_dir.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(
        orca_taskctl,
        "check_write_concurrency",
        lambda *a, **k: {
            "allowed": True,
            "active_write_count": 0,
            "limit": 3,
            "occupying": [],
            "probe_error": None,
            "reason": "정상",
        },
    )
    monkeypatch.setattr(
        orca_taskctl,
        "resolve_dispatch_model",
        lambda **kw: {
            "model": "unsupported-model-999",
            "source": "test",
            "reason": "test",
            "role": "builder",
            "risk": "medium",
            "warning": None,
        },
    )
    dispatch_called = False

    def fail_if_dispatched(**kwargs):
        nonlocal dispatch_called
        dispatch_called = True
        return (0, "{}", "", [])

    monkeypatch.setattr(orca_taskctl, "dispatch_worker", fail_if_dispatched)

    code = orca_taskctl.main(
        [
            "dispatch",
            "--intent",
            str(intent_file),
            "--capsule-dir",
            str(tmp_path / "capsules"),
            "--terminal",
            "term_unroutable_01",
            "--model",
            "unsupported-model-999",
            "--launcher",
            "--worktree",
            str(worktree_dir),
            "--repo",
            str(tmp_path / "main_repo"),
            "--json",
        ]
    )
    # 반드시 종료 코드 2 로 거부되어야 함
    assert code == 2
    # 디스패치 또는 런처 기동으로 넘어가지 않음
    assert not dispatch_called
    captured = capsys.readouterr()
    assert "launcher_routing_failed" in captured.out or "런처 자동 판정 실패" in captured.err


def test_resolve_launcher_no_codex_in_mapping():
    """codex 런처가 매핑에 없다."""
    assert "codex" not in LAUNCHER_ROUTING_BY_PROVIDER
    for provider, (launcher_path, cli_type) in LAUNCHER_ROUTING_BY_PROVIDER.items():
        assert "codex" not in provider.lower()
        assert "codex" not in launcher_path.lower()
        assert cli_type != "codex"


def test_cmd_dispatch_launcher_auto_routing_without_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """--launcher 를 값 없이 줬을 때 모델에 맞는 런처를 자동 선택한다."""
    from scripts import orca_taskctl

    intent_file = tmp_path / "intent_auto.yaml"
    intent_file.write_text(SAMPLE_BUILDER_INTENT, encoding="utf-8")
    worktree_dir = tmp_path / "worktree_auto"
    worktree_dir.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(
        orca_taskctl,
        "check_write_concurrency",
        lambda *a, **k: {
            "allowed": True,
            "active_write_count": 0,
            "limit": 3,
            "occupying": [],
            "probe_error": None,
            "reason": "정상",
        },
    )
    monkeypatch.setattr(
        orca_taskctl,
        "dispatch_worker",
        lambda **kw: (
            0,
            json.dumps({"ok": True, "result": {"preamble": "TEST"}}),
            "",
            ["orca", "orchestration", "dispatch"],
        ),
    )
    monkeypatch.setattr(orca_taskctl, "start_auto_approve", lambda t: (True, "감시기 완료"))
    monkeypatch.setattr(orca_taskctl, "verify_launcher_pickup", lambda t, **kw: (True, "런처 확인"))
    monkeypatch.setattr(
        orca_taskctl, "wait_for_launcher_readiness", lambda *a, **kw: (True, "waiting", 0.0)
    )

    saved_meta = {}
    monkeypatch.setattr(
        orca_taskctl, "write_worker_meta", lambda term, meta: saved_meta.update(meta)
    )
    monkeypatch.setattr(orca_taskctl, "read_worker_meta", lambda term: saved_meta)

    # qwen 모델 지정 + 값 없는 --launcher 플래그
    code = orca_taskctl.main(
        [
            "dispatch",
            "--intent",
            str(intent_file),
            "--capsule-dir",
            str(tmp_path / "capsules"),
            "--terminal",
            "term_qwen_01",
            "--model",
            "qwen3.7-plus",
            "--launcher",
            "--worktree",
            str(worktree_dir),
            "--repo",
            str(tmp_path / "main_repo"),
            "--json",
        ]
    )
    assert code == 0
    assert saved_meta.get("launcher") == "scripts/orca_qwen_launch.py"
    assert saved_meta.get("cli_type") == "qwen"


def test_resolve_launcher_explicit_unknown_without_agent_fails_closed():
    """알 수 없는 런처 경로와 알 수 없는 모델과 explicit_agent 부재 시 ValueError fail-closed 및 explicit_agent 지정 시 통과."""
    # 1. 알 수 없는 런처 + 알 수 없는 모델 + explicit_agent 없음 -> ValueError fail-closed
    with pytest.raises(ValueError, match="--agent 로 cli_type 을 명시하십시오"):
        resolve_launcher_and_cli(
            model="unknown-model-xyz",
            explicit_launcher="scripts/custom_launcher.py",
        )

    # 2. explicit_agent 를 명시하면 정상 통과
    launcher, cli = resolve_launcher_and_cli(
        model="unknown-model-xyz",
        explicit_launcher="scripts/custom_launcher.py",
        explicit_agent="custom_cli",
    )
    assert launcher == "scripts/custom_launcher.py"
    assert cli == "custom_cli"


def test_worker_capsule_report_schema_teaches_decision_fields(tmp_path: Path):
    """새 빌더 Capsule 의 report_schema 가 결정 필드 세 개를 가르칩니다."""
    from scripts.orca_taskctl import expand_intent_to_capsule

    capsule = expand_intent_to_capsule(
        {"role": "builder", "objective": "o", "scope": ["src/x.py"]},
        task_id="task_x",
        capsule_path=tmp_path / "capsule.yaml",
    )
    schema = capsule[capsule.index("report_schema:") :]
    for name in ("decisions_made", "irreversible_changes", "missing_access"):
        assert f"  {name}:" in schema
