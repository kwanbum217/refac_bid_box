from __future__ import annotations

import json
import sys
from pathlib import Path
from unittest.mock import patch

from scripts.orca_contract import char_len
from scripts.summarize_worker_done import (
    REQUIRED_FIELDS,
    main,
    summarize_worker_report,
    summarize_worker_reports,
)

SAMPLE_CAPSULE = """schema: ORCA_TASK_CAPSULE_V2
version: "2.1.0"
mode: worker
task_id: "task_123"

allowed_read_files:
  - "scripts/orca_contract.py"
  - "docs/ops/..."

allowed_write_files:
  - "scripts/summarize_worker_done.py"
  - "tests/test_summarize_worker_done.py"
"""

SAMPLE_VALID_REPORT = {
    "schema": "ORCA_WORKER_DONE_V2",
    "version": "2.1.0",
    "task_id": "task_123",
    "dispatch_id": "ctx_456",
    "status": "succeeded",
    "branch": "kwanbum217/test-branch",
    "commit": "abc1234567890",
    "commit_count": 1,
    "changed_files": [
        "scripts/summarize_worker_done.py",
        "tests/test_summarize_worker_done.py",
    ],
    "read_files": [
        "scripts/orca_contract.py",
        "docs/ops/orca_task_capsule_v2.md",
    ],
    "verification": [
        {
            "command": "uv run pytest tests/test_summarize_worker_done.py -q",
            "result": "9 passed",
        }
    ],
    "verdict": "pass",
    "blocking_issues": [],
}


def _write_report(path: Path, data: dict) -> Path:
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def _write_capsule(path: Path, text: str = SAMPLE_CAPSULE) -> Path:
    path.write_text(text, encoding="utf-8")
    return path


def test_valid_report_returns_zero_violations_and_exit_code_zero(tmp_path: Path):
    """(1) 완전한 보고는 위반 0과 종료 코드 0을 반환합니다."""
    report_file = _write_report(tmp_path / "report.json", SAMPLE_VALID_REPORT)
    capsule_file = _write_capsule(tmp_path / "capsule.yaml")

    result = summarize_worker_report(report_file, capsule_file)
    assert result["violations_count"] == 0
    assert result["violations"] == []
    assert result["exit_code"] == 0
    assert result["declared_verdict"] == "pass"
    assert result["effective_verdict"] == "pass"
    assert char_len(result["digest"]) <= 1200


def test_missing_required_fields_detected_individually(tmp_path: Path):
    """(2) 필수 필드 누락이 각각 위반으로 검출됩니다."""
    for field in REQUIRED_FIELDS:
        data = dict(SAMPLE_VALID_REPORT)
        del data[field]
        report_file = _write_report(tmp_path / f"missing_{field}.json", data)
        result = summarize_worker_report(report_file)
        assert result["exit_code"] == 1
        assert any(f"필수 필드 누락: {field}" in v for v in result["violations"]), (
            f"필드 누락 미검출: {field}"
        )

    # schema 불일치 검증
    bad_schema = dict(SAMPLE_VALID_REPORT, schema="WRONG_SCHEMA")
    bad_schema_file = _write_report(tmp_path / "bad_schema.json", bad_schema)
    res_schema = summarize_worker_report(bad_schema_file)
    assert res_schema["exit_code"] == 1
    assert any("schema 불일치" in v for v in res_schema["violations"])

    # version 비어있음 검증
    empty_version = dict(SAMPLE_VALID_REPORT, version="")
    empty_version_file = _write_report(tmp_path / "empty_version.json", empty_version)
    res_ver = summarize_worker_report(empty_version_file)
    assert res_ver["exit_code"] == 1
    assert any("version 값" in v for v in res_ver["violations"])


def test_succeeded_with_zero_commits_and_changed_files_violates_rule_3_3(tmp_path: Path):
    """(3) status 가 succeeded 인데 commit_count 0 이면 changed_files 유무와 무관하게 위반입니다."""
    data = dict(SAMPLE_VALID_REPORT, status="succeeded", commit_count=0)
    report_file = _write_report(tmp_path / "zero_commit.json", data)

    result = summarize_worker_report(report_file)
    assert result["exit_code"] == 1
    assert any("규약 3.3 위반" in v for v in result["violations"])

    # changed_files 가 비어 있어도 무작업 succeeded 는 위반 (fail-open 구멍 수정)
    no_change_data = dict(SAMPLE_VALID_REPORT, status="succeeded", commit_count=0, changed_files=[])
    no_change_file = _write_report(tmp_path / "no_change.json", no_change_data)
    res_no_change = summarize_worker_report(no_change_file)
    assert res_no_change["exit_code"] == 1
    assert any("규약 3.3 위반" in v for v in res_no_change["violations"])


def test_succeeded_zero_commit_readonly_capsule_not_violation(tmp_path: Path):
    """(3a) allowed_write_files 가 빈 Capsule(읽기 전용)의 commit_count 0 succeeded 보고는 규약 3.3 위반이 아닙니다."""
    readonly_capsule = tmp_path / "readonly_capsule.yaml"
    readonly_capsule.write_text(
        """schema: ORCA_TASK_CAPSULE_V2
version: "2.1.0"
mode: worker
task_id: "task_123"

allowed_read_files:
  - "scripts/orca_contract.py"

allowed_write_files:
  # 읽기 전용 Task: 빈 허용 목록
""",
        encoding="utf-8",
    )

    data = dict(SAMPLE_VALID_REPORT, status="succeeded", commit_count=0, changed_files=[])
    report_file = _write_report(tmp_path / "readonly_zero_commit.json", data)

    result = summarize_worker_report(report_file, readonly_capsule)
    assert not any("규약 3.3 위반" in v for v in result["violations"])
    assert result["exit_code"] == 0


def test_succeeded_zero_commit_write_capsule_still_violation(tmp_path: Path):
    """(3b) allowed_write_files 가 있는 Capsule 이면 commit_count 0 succeeded 는 여전히 규약 3.3 위반입니다."""
    data = dict(SAMPLE_VALID_REPORT, status="succeeded", commit_count=0, changed_files=[])
    report_file = _write_report(tmp_path / "write_capsule_zero_commit.json", data)
    capsule_file = _write_capsule(tmp_path / "capsule.yaml")

    result = summarize_worker_report(report_file, capsule_file)
    assert any("규약 3.3 위반" in v for v in result["violations"])
    assert result["exit_code"] == 1


def test_read_scope_excess_reported_without_failing(tmp_path: Path):
    """(4) read_files 초과가 read_scope_excess 로 나오되 그것만으로는 위반으로 세지 않습니다."""
    data = dict(
        SAMPLE_VALID_REPORT,
        read_files=[
            "scripts/orca_contract.py",
            "unauthorized_dir/secret.py",
        ],
    )
    report_file = _write_report(tmp_path / "read_excess.json", data)
    capsule_file = _write_capsule(tmp_path / "capsule.yaml")

    result = summarize_worker_report(report_file, capsule_file)
    assert result["read_scope_excess"] == ["unauthorized_dir/secret.py"]
    assert result["violations_count"] == 0
    assert result["exit_code"] == 0


def test_write_scope_excess_counted_as_violation(tmp_path: Path):
    """(5) changed_files 초과는 위반으로 셉니다."""
    data = dict(
        SAMPLE_VALID_REPORT,
        changed_files=[
            "scripts/summarize_worker_done.py",
            "forbidden_directory/test.py",
        ],
    )
    report_file = _write_report(tmp_path / "write_excess.json", data)
    capsule_file = _write_capsule(tmp_path / "capsule.yaml")

    result = summarize_worker_report(report_file, capsule_file)
    assert result["write_scope_excess"] == ["forbidden_directory/test.py"]
    assert any("allowed_write_files 범위 초과" in v for v in result["violations"])
    assert result["exit_code"] == 1


def test_verdict_pass_or_candidate_with_blocking_issues_demoted_to_blocked(tmp_path: Path):
    """(6) verdict pass/candidate 에 blocking_issues 가 있으면 실효 verdict 가 blocked 이고 종료 코드 1입니다."""
    # pass 케이스
    data_pass = dict(
        SAMPLE_VALID_REPORT,
        verdict="pass",
        blocking_issues=["심각한 결함 발견"],
    )
    report_pass = _write_report(tmp_path / "demote_pass.json", data_pass)
    res_pass = summarize_worker_report(report_pass)
    assert res_pass["declared_verdict"] == "pass"
    assert res_pass["effective_verdict"] == "blocked"
    assert res_pass["exit_code"] == 1
    assert any("verdict 격하" in v for v in res_pass["violations"])

    # candidate 케이스
    data_cand = dict(
        SAMPLE_VALID_REPORT,
        verdict="candidate",
        blocking_issues=[{"id": "C1", "reason": "테스트 실패"}],
    )
    report_cand = _write_report(tmp_path / "demote_cand.json", data_cand)
    res_cand = summarize_worker_report(report_cand)
    assert res_cand["declared_verdict"] == "candidate"
    assert res_cand["effective_verdict"] == "blocked"
    assert res_cand["exit_code"] == 1
    assert any("verdict 격하" in v for v in res_cand["violations"])


def test_giant_report_with_huge_log_respects_max_chars_cap(tmp_path: Path):
    """(7) verification 에 10만자 로그를 넣은 거대 보고를 줘도 다이제스트가 --max-chars 이하입니다."""
    huge_log = "ERROR: detail line\n" * 5000  # 10만자 초과
    data = dict(
        SAMPLE_VALID_REPORT,
        verification=[
            {
                "command": "uv run pytest tests/ -v",
                "result": huge_log,
            }
        ],
    )
    report_file = _write_report(tmp_path / "huge_report.json", data)

    max_limit = 1200
    result = summarize_worker_report(report_file, max_chars=max_limit, field_max_chars=600)
    assert char_len(result["digest"]) <= max_limit
    assert any("계약 비대" in v for v in result["violations"])
    assert result["exit_code"] == 1


def test_invalid_json_or_missing_file_returns_exit_code_2(tmp_path: Path, monkeypatch):
    """(8) 잘못된 JSON 및 누락된 파일은 종료 코드 2를 반환합니다."""
    # 1. 파일 없음
    monkeypatch.setattr(
        sys,
        "argv",
        ["summarize_worker_done.py", "--report", str(tmp_path / "nonexistent.json")],
    )
    assert main() == 2

    # 2. JSON 파싱 오류
    bad_json = tmp_path / "invalid.json"
    bad_json.write_text("invalid json {", encoding="utf-8")
    monkeypatch.setattr(
        sys,
        "argv",
        ["summarize_worker_done.py", "--report", str(bad_json)],
    )
    assert main() == 2


def test_json_output_flag_outputs_valid_json(tmp_path: Path, monkeypatch, capsys):
    """(9) --json 출력이 유효한 JSON이고 모든 메타데이터를 포함합니다."""
    report_file = _write_report(tmp_path / "report.json", SAMPLE_VALID_REPORT)
    capsule_file = _write_capsule(tmp_path / "capsule.yaml")

    monkeypatch.setattr(
        sys,
        "argv",
        [
            "summarize_worker_done.py",
            "--report",
            str(report_file),
            "--capsule",
            str(capsule_file),
            "--json",
        ],
    )
    exit_code = main()
    assert exit_code == 0

    captured = capsys.readouterr()
    parsed = json.loads(captured.out)
    assert parsed["schema"] == "ORCA_WORKER_DONE_SUMMARY"
    assert parsed["task_id"] == "task_123"
    assert parsed["status"] == "succeeded"
    assert parsed["declared_verdict"] == "pass"
    assert parsed["effective_verdict"] == "pass"
    assert parsed["short_commit"] == "abc12345"
    assert parsed["commit_count"] == 1
    assert parsed["read_files_count"] == 2
    assert parsed["violations_count"] == 0
    assert "digest" in parsed


def test_violations_prioritized_over_verification_under_budget(tmp_path: Path):
    """(10) 위반이 여러 건이고 verification 이 많은 보고에서 violations 가 전부 남고 verification 이 먼저 줄어듭니다."""
    # 4개 필수 필드 누락 (4건 위반) + 10개 verification
    data = dict(
        SAMPLE_VALID_REPORT,
        verification=[
            {"command": f"test_cmd_{i}.py", "result": f"result detail {i}" * 5} for i in range(10)
        ],
    )
    del data["version"]
    del data["branch"]
    del data["commit_count"]
    del data["blocking_issues"]

    report_file = _write_report(tmp_path / "priority_test.json", data)
    capsule_file = _write_capsule(tmp_path / "capsule.yaml")

    # max_chars 를 700 으로 제한
    result = summarize_worker_report(report_file, capsule_file, max_chars=700)
    digest = result["digest"]

    # 4개 위반이 모두 digest 에 온전히 포함되어야 함
    assert "필수 필드 누락: version" in digest
    assert "필수 필드 누락: branch" in digest
    assert "필수 필드 누락: commit_count" in digest
    assert "필수 필드 누락: blocking_issues" in digest

    # verification 은 예산 부족으로 생략 표기가 발생해야 함
    assert "생략" in digest
    assert char_len(digest) <= 700


def test_violations_count_preserved_even_under_small_max_chars(tmp_path: Path):
    """(11) max_chars 를 작게 주었을 때도 위반 총건수 숫자가 출력에 남습니다."""
    data = dict(SAMPLE_VALID_REPORT)
    del data["version"]
    del data["branch"]
    del data["commit_count"]

    report_file = _write_report(tmp_path / "small_max_chars.json", data)
    result = summarize_worker_report(report_file, max_chars=250)
    digest = result["digest"]

    assert "Violations (3건)" in digest
    assert char_len(digest) <= 250


def test_omission_count_explicitly_marked_when_omitted(tmp_path: Path):
    """(12) 항목 생략이 발생할 때 정확한 생략 건수가 명시됩니다."""
    # 15개의 bloated 문자열 생성으로 15건의 위반 유발
    data = dict(SAMPLE_VALID_REPORT)
    for i in range(15):
        data[f"extra_bloated_{i}"] = "A" * 700  # field_max_chars(600) 초과

    report_file = _write_report(tmp_path / "omission_test.json", data)
    result = summarize_worker_report(report_file, max_chars=600, field_max_chars=600)
    digest = result["digest"]

    assert result["violations_count"] == 15
    assert "외 " in digest
    assert "건 생략" in digest
    assert char_len(digest) <= 600


def test_commit_count_string_zero_does_not_bypass_zero_work_check(tmp_path: Path):
    """문자열 "0" 은 정수 0 검사를 그대로 지나갑니다.

    필드 존재 여부만 보고 타입을 보지 않으면 무작업 완료 보고가 통과합니다.
    외부 워커가 항상 올바른 타입을 만든다는 보장이 없습니다.
    """
    data = dict(SAMPLE_VALID_REPORT, status="succeeded", commit_count="0", changed_files=[])
    report = tmp_path / "report.json"
    report.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    result = summarize_worker_report(report)
    assert result["exit_code"] == 1
    assert any("commit_count 는 정수여야" in v for v in result["violations"])


def test_boolean_commit_count_is_rejected(tmp_path: Path):
    """bool 은 int 의 하위형이라 True 가 1 로 통과합니다."""
    data = dict(SAMPLE_VALID_REPORT, commit_count=True)
    report = tmp_path / "report.json"
    report.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    result = summarize_worker_report(report)
    assert any("commit_count 는 정수여야" in v for v in result["violations"])


def test_unknown_status_and_verdict_are_rejected(tmp_path: Path):
    """계약 밖의 status 나 verdict 를 조용히 받아들이면 판정 어휘가 무너집니다."""
    data = dict(SAMPLE_VALID_REPORT, status="done", verdict="ok")
    report = tmp_path / "report.json"
    report.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    result = summarize_worker_report(report)
    assert any("status 는" in v for v in result["violations"])
    assert any("verdict 는" in v for v in result["violations"])


def test_non_list_collection_fields_are_rejected(tmp_path: Path):
    """배열이어야 하는 필드에 문자열이 오면 원소 단위 검사가 무의미해집니다."""
    data = dict(SAMPLE_VALID_REPORT, changed_files="src/a.py", verification="통과")
    report = tmp_path / "report.json"
    report.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    result = summarize_worker_report(report)
    assert any("changed_files 는 배열" in v for v in result["violations"])
    assert any("verification 는 배열" in v for v in result["violations"])


def test_valid_report_passes_type_checks(tmp_path: Path):
    """정상 보고는 새 타입 검사에 걸리지 않아야 합니다."""
    report = tmp_path / "report.json"
    report.write_text(json.dumps(SAMPLE_VALID_REPORT, ensure_ascii=False), encoding="utf-8")

    result = summarize_worker_report(report)
    assert not [v for v in result["violations"] if "타입 위반" in v or "값 위반" in v]


def test_summarize_worker_report_full_pytest_uses_extended_timeout(tmp_path: Path):
    """전량 pytest 형태의 검증 명령이 30초가 아닌 900초 타임아웃을 적용받아 정상 통과합니다."""
    data = dict(
        SAMPLE_VALID_REPORT,
        verification=[
            {
                "command": "uv run pytest tests/ -q",
                "result": "2495 passed, 6 skipped, 3 deselected in 117.47s",
            }
        ],
    )
    report_file = _write_report(tmp_path / "full_pytest_report.json", data)
    capsule_file = _write_capsule(tmp_path / "capsule.yaml")

    class _MockProc:
        returncode = 0
        stdout = "2495 passed, 6 skipped, 3 deselected in 117.47s"
        stderr = ""
        timed_out = False

    with (
        patch("scripts.orca_contract.run_process_tree") as mock_run,
        patch("scripts.orca_contract._run_git_command", return_value=(0, "ok", "")),
    ):
        mock_run.return_value = _MockProc()
        result = summarize_worker_report(report_file, capsule_file, repo_path=tmp_path)

    # 1. subprocess.run 에 전달된 timeout 이 30 이 아니라 900 임을 검증
    assert mock_run.call_args.kwargs["timeout"] == 900
    assert result["exit_code"] == 0
    assert result["violations_count"] == 0
    assert result["effective_verdict"] == "pass"


def test_summarize_worker_reports_multi_union_and_failure(tmp_path: Path):
    """summarize_worker_reports 가 복수 보고서의 changed_files 를 합집합으로 집계하고 위반을 누적합니다."""
    report1_data = dict(
        SAMPLE_VALID_REPORT,
        task_id="task_1",
        changed_files=["src/a.py"],
    )
    report2_data = dict(
        SAMPLE_VALID_REPORT,
        task_id="task_2",
        changed_files=["src/b.py"],
    )
    r1 = _write_report(tmp_path / "r1.json", report1_data)
    r2 = _write_report(tmp_path / "r2.json", report2_data)

    class _MockProc:
        returncode = 0
        stdout = "9 passed"
        stderr = ""
        timed_out = False

    with (
        patch("scripts.orca_contract.run_process_tree", return_value=_MockProc()),
        patch("scripts.orca_contract._run_git_command", return_value=(0, "ok", "")),
    ):
        # 1. 정상 보고서 2건 -> exit_code 0, effective_verdict pass, changed_files 합집합
        result = summarize_worker_reports([r1, r2], repo_path=tmp_path)
        assert result["exit_code"] == 0
        assert result["violations_count"] == 0
        assert result["effective_verdict"] == "pass"
        assert set(result["changed_files"]) == {"src/a.py", "src/b.py"}
        assert len(result["reports"]) == 2

        # 2. 하나의 보고서에 위반(필수 필드 누락) 포함 -> exit_code 1, blocked
        bad_data = dict(SAMPLE_VALID_REPORT, task_id="task_bad")
        del bad_data["status"]
        r_bad = _write_report(tmp_path / "r_bad.json", bad_data)

        bad_result = summarize_worker_reports([r1, r_bad], repo_path=tmp_path)
        assert bad_result["exit_code"] == 1
        assert bad_result["effective_verdict"] == "blocked"
        assert any("필수 필드 누락: status" in v for v in bad_result["violations"])

        # 3. CLI main() 다중 --report 지원 검증
        exit_code = main(["--report", str(r1), "--report", str(r2)])
        assert exit_code == 0


def test_multi_report_digest_shows_irreversible_changes(tmp_path: Path):
    """여러 보고를 합친 요약에도 되돌리기 어려운 변경이 보입니다."""
    paths = [
        _write_report(tmp_path / "a.json", dict(SAMPLE_VALID_REPORT)),
        _write_report(
            tmp_path / "b.json",
            dict(SAMPLE_VALID_REPORT, irreversible_changes=["표 삭제, 백업에서 복원"]),
        ),
    ]
    result = summarize_worker_reports(paths)
    assert "표 삭제, 백업에서 복원" in result["digest"]
