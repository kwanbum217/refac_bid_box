"""판정 엔진 무인 승격 CLI 시험(2026-12-05).

실제 DB, 네트워크, 하위 프로세스는 사용하지 않고 임시 체크아웃과 가짜 실행 결과만으로
승격·기각·실행 오류 경로를 확인한다.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest


@pytest.fixture(autouse=True)
def _git_identity(monkeypatch: pytest.MonkeyPatch) -> None:
    # 임시 저장소를 clone 한 사본은 로컬 user 설정을 물려받지 않는다. CI 러너에는 전역
    # 신원이 없어 commit 이 실패하므로 환경 변수로 신원을 고정한다.
    for key in ("GIT_AUTHOR", "GIT_COMMITTER"):
        monkeypatch.setenv(f"{key}_NAME", "Test")
        monkeypatch.setenv(f"{key}_EMAIL", "test@test")


def _repo(root: Path, version: str) -> Path:
    repo = root / f"repo_{version}"
    source = repo / "src/app/services/method_reclass_rules.py"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text(f'RULE_VERSION = "{version}"\n', encoding="utf-8")
    (repo / "scripts").mkdir(parents=True, exist_ok=True)
    (repo / "scripts/eval_method_reclass_rules.py").write_text("", encoding="utf-8")
    (repo / "scripts/judge_snapshot_diff.py").write_text("", encoding="utf-8")
    (repo / "scripts/copilot_risk_snapshot_diff.py").write_text("", encoding="utf-8")
    risk_source = repo / "src/app/services/copilot/risk_scan.py"
    risk_source.parent.mkdir(parents=True, exist_ok=True)
    risk_source.write_text(f'RULE_VERSION = "{version}"\n', encoding="utf-8")
    return repo


def _fake_process(
    monkeypatch: Any,
    *,
    candidate_errors: int = 0,
    base_errors: int = 0,
    drop_engine_label: bool = False,
    unexpected: int = 0,
    changed_files: list[str] | None = None,
) -> None:
    import scripts.judge_promote as module

    if changed_files is None:
        changed_files = []

    def fake_run(command: list[str], **kwargs: Any) -> Any:
        import subprocess

        cwd = str(kwargs.get("cwd", ""))
        is_base = "repo_r14" in cwd
        is_candidate = "repo_r15" in cwd

        if command[0] == "git":
            if command[1:3] == ["rev-parse", "--abbrev-ref"]:
                return subprocess.CompletedProcess(command, 0, stdout="candidate\n", stderr="")
            if command[1:3] == ["rev-parse", "HEAD"]:
                return subprocess.CompletedProcess(command, 0, stdout="abc123\n", stderr="")
            if command[-1].endswith("^{tree}"):
                return subprocess.CompletedProcess(command, 0, stdout="tree123\n", stderr="")
            if command[1:3] == ["status", "--porcelain"]:
                return subprocess.CompletedProcess(command, 0, stdout="", stderr="")
            if len(command) >= 4 and command[1:4] == ["merge-base", "HEAD", "base"]:
                return subprocess.CompletedProcess(command, 0, stdout="base_commit\n", stderr="")
            if len(command) >= 3 and command[1:3] == ["diff", "--name-only"]:
                stdout = "\n".join(changed_files) + ("\n" if changed_files else "")
                return subprocess.CompletedProcess(command, 0, stdout=stdout, stderr="")
            # New git commands for _git_changed_files
            if len(command) >= 4 and command[1:4] == ["rev-parse", "--verify", "HEAD^{commit}"]:
                sha = "base_sha123" if is_base else "cand_sha456"
                return subprocess.CompletedProcess(command, 0, stdout=f"{sha}\n", stderr="")
            if len(command) >= 3 and command[1:3] == ["cat-file", "-e"]:
                # Return code 0 means object exists
                return subprocess.CompletedProcess(command, 0, stdout="", stderr="")
            if len(command) >= 3 and command[1:3] == ["merge-base", "--is-ancestor"]:
                # Check that base is ancestor of candidate (return code 0 = is ancestor)
                return subprocess.CompletedProcess(command, 0, stdout="", stderr="")
            if len(command) >= 5 and command[1:5] == [
                "diff",
                "--name-only",
                "--no-renames",
            ]:
                # New diff command without --diff-filter=D
                stdout = "\n".join(changed_files) + ("\n" if changed_files else "")
                return subprocess.CompletedProcess(command, 0, stdout=stdout, stderr="")
            raise AssertionError(command)

        script = command[3]
        if script.endswith("eval_method_reclass_rules.py"):
            out = Path(command[command.index("--out") + 1])
            is_candidate = "candidate" in out.name
            n_errors = candidate_errors if is_candidate else base_errors
            # Build confusion matrix consistent with errors
            # Gold has 5 cases: 3 positive (R0, R1, R2), 2 negative (R3, R4)
            # Errors are positive->negative for first n_errors positive cases
            pos_correct = 3 - n_errors
            pos_wrong = n_errors
            neg_correct = 2
            errors = [
                {
                    "code": "R",
                    "bid_no": f"R{index}",
                    "ord": "1",
                    "gold_label": "positive",
                    "engine_label": "negative",
                }
                for index in range(n_errors)
            ]
            if drop_engine_label and is_candidate:
                for entry in errors:
                    entry.pop("engine_label")
            payload = {
                "counts": {"records": 5, "dev": 3, "holdout": 2},
                "splits": {
                    "all": {
                        "records": 5,
                        "confusion": {
                            "positive": {"positive": pos_correct, "negative": pos_wrong, "hold": 0},
                            "negative": {"positive": 0, "negative": neg_correct, "hold": 0},
                            "hold": {"positive": 0, "negative": 0, "hold": 0},
                        },
                    }
                },
                "errors": errors,
            }
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(json.dumps(payload), encoding="utf-8")
            return subprocess.CompletedProcess(command, 0, stdout="ok", stderr="")
        if script.endswith("judge_snapshot_diff.py") and "dump" in command:
            output = Path(command[command.index("--output") + 1])
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text("snapshot", encoding="utf-8")
            return subprocess.CompletedProcess(command, 0, stdout="ok", stderr="")
        if script.endswith("judge_snapshot_diff.py"):
            unexpected_items = ["R1"] if unexpected else []
            payload = {
                "counts": {"changed_notices": len(unexpected_items)},
                "changed_notices": unexpected_items,
                "expect": {
                    "matched": not unexpected_items,
                    "expected_count": 1,
                    "changed_count": len(unexpected_items),
                    "missing": [],
                    "unexpected": unexpected_items,
                },
            }
            return subprocess.CompletedProcess(command, 0, stdout=json.dumps(payload), stderr="")
        if script.endswith("copilot_risk_snapshot_diff.py") and "dump" in command:
            output = Path(command[command.index("--output") + 1])
            keys = Path(command[command.index("--keys-output") + 1])
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text("snapshot", encoding="utf-8")
            keys.write_text("bid_ntce_no\tbid_ntce_ord\nR1\t1\n", encoding="utf-8")
            return subprocess.CompletedProcess(command, 0, stdout="ok", stderr="")
        if script.endswith("copilot_risk_snapshot_diff.py"):
            payload = {
                "input_keys": {
                    "matched": True,
                    "before_count": 1,
                    "after_count": 1,
                    "only_before": [],
                    "only_after": [],
                },
                "expect": {
                    "provided": True,
                    "expected_keys": 1,
                    "intended": 0,
                    "unintended": [],
                    "unintended_count": 0,
                },
            }
            return subprocess.CompletedProcess(command, 0, stdout=json.dumps(payload), stderr="")
        raise AssertionError(command)

    monkeypatch.setattr(module.subprocess, "run", fake_run)


def _inputs(tmp_path: Path) -> tuple[Path, Path, Path, Path]:
    base = _repo(tmp_path, "r14")
    candidate = _repo(tmp_path, "r15")
    # 골드는 신뢰 저장소(base) 안에 두어야 승격 게이트가 입력을 신뢰한다.
    gold = base / "data/judge_expect/raw_results.json"
    gold.parent.mkdir(parents=True, exist_ok=True)
    gold.write_text(
        json.dumps(
            [
                {
                    "code": "R",
                    "bid_no": f"R{index}",
                    "ord": "1",
                    "verdict": "qualification",
                    "source": "human",
                }
                for index in range(5)
            ]
        ),
        encoding="utf-8",
    )
    (gold.parent / "texts").mkdir()
    expect = tmp_path / "expect.txt"
    expect.write_text("R1\n", encoding="utf-8")
    return base, candidate, gold, expect


def _run_cli(args: list[str]) -> int:
    from scripts.judge_promote import main

    return main(args)


def test_all_gates_pass_writes_evidence_and_audit(tmp_path: Path, monkeypatch: Any) -> None:
    import scripts.judge_promote as module

    base, candidate, gold, expect = _inputs(tmp_path)
    _fake_process(monkeypatch)
    artifacts = tmp_path / "artifacts"
    audit = tmp_path / "audit.log"
    monkeypatch.setattr(module, "ARTIFACT_DIR", artifacts)
    monkeypatch.setattr(module, "AUDIT_LOG_PATH", audit)

    code = _run_cli(
        [
            "--domain",
            "method_reclass",
            "--base-repo",
            str(base),
            "--candidate-repo",
            str(candidate),
            "--expect",
            str(expect),
            "--gold",
            str(gold),
            "--work-dir",
            str(tmp_path / "work"),
            "--json",
        ]
    )

    assert code == 0
    evidence = json.loads((artifacts / "method_reclass_r15.json").read_text(encoding="utf-8"))
    assert evidence["result"] == "promoted"
    assert evidence["candidate_tree"] == "tree123"
    assert evidence["expect_file_sha256"]
    audit_lines = audit.read_text(encoding="utf-8").splitlines()
    assert len(audit_lines) == 1
    assert json.loads(audit_lines[0])["result"] == "promoted"
    comparison = json.loads(
        (tmp_path / "work" / "method_gold_comparison_0.json").read_text(encoding="utf-8")
    )
    assert all(case["source"] == "human" for case in comparison["cases"])


def test_ambiguous_eval_output_is_rejected(tmp_path: Path, monkeypatch: Any) -> None:
    import subprocess

    import scripts.judge_promote as module

    base, candidate, gold, expect = _inputs(tmp_path)
    _fake_process(monkeypatch)
    original_run = module.subprocess.run

    def fake_run(command: list[str], **kwargs: Any) -> Any:
        if command[0] == "uv" and command[3].endswith("eval_method_reclass_rules.py"):
            return subprocess.CompletedProcess(command, 0, stdout="not-json", stderr="")
        return original_run(command, **kwargs)

    monkeypatch.setattr(module.subprocess, "run", fake_run)
    monkeypatch.setattr(module, "ARTIFACT_DIR", tmp_path / "artifacts")
    monkeypatch.setattr(module, "AUDIT_LOG_PATH", tmp_path / "audit.log")

    code = _run_cli(
        [
            "--domain",
            "method_reclass",
            "--base-repo",
            str(base),
            "--candidate-repo",
            str(candidate),
            "--expect",
            str(expect),
            "--gold",
            str(gold),
            "--work-dir",
            str(tmp_path / "work"),
        ]
    )

    assert code == 2
    evidence = json.loads(
        (tmp_path / "artifacts" / "method_reclass_r15.json").read_text(encoding="utf-8")
    )
    assert evidence["result"] == "rejected"
    assert evidence["rejection_reasons"] == ["subprocess_failed"]


def test_copilot_risk_all_gates_pass(tmp_path: Path, monkeypatch: Any) -> None:
    import scripts.judge_promote as module

    base, candidate, _gold, expect = _inputs(tmp_path)
    _fake_process(monkeypatch)
    monkeypatch.setattr(module, "ARTIFACT_DIR", tmp_path / "artifacts")
    monkeypatch.setattr(module, "AUDIT_LOG_PATH", tmp_path / "audit.log")

    code = _run_cli(
        [
            "--domain",
            "copilot_risk",
            "--base-repo",
            str(base),
            "--candidate-repo",
            str(candidate),
            "--expect",
            str(expect),
            "--work-dir",
            str(tmp_path / "work"),
        ]
    )

    assert code == 0
    evidence = json.loads(
        (tmp_path / "artifacts" / "copilot_risk_r15.json").read_text(encoding="utf-8")
    )
    assert evidence["result"] == "promoted"


def test_copilot_risk_malformed_diff_is_rejected(tmp_path: Path, monkeypatch: Any) -> None:
    import subprocess

    import scripts.judge_promote as module

    base, candidate, _gold, expect = _inputs(tmp_path)
    _fake_process(monkeypatch)
    original_run = module.subprocess.run

    def fake_run(command: list[str], **kwargs: Any) -> Any:
        if (
            command[0] == "uv"
            and command[3].endswith("copilot_risk_snapshot_diff.py")
            and "dump" not in command
        ):
            return subprocess.CompletedProcess(command, 0, stdout="{}", stderr="")
        return original_run(command, **kwargs)

    monkeypatch.setattr(module.subprocess, "run", fake_run)
    monkeypatch.setattr(module, "ARTIFACT_DIR", tmp_path / "artifacts")
    monkeypatch.setattr(module, "AUDIT_LOG_PATH", tmp_path / "audit.log")

    code = _run_cli(
        [
            "--domain",
            "copilot_risk",
            "--base-repo",
            str(base),
            "--candidate-repo",
            str(candidate),
            "--expect",
            str(expect),
            "--work-dir",
            str(tmp_path / "work"),
        ]
    )

    assert code == 2
    evidence = json.loads(
        (tmp_path / "artifacts" / "copilot_risk_r15.json").read_text(encoding="utf-8")
    )
    assert evidence["result"] == "rejected"
    assert evidence["rejection_reasons"] == ["malformed_diff"]


def test_gold_regression_is_rejected(tmp_path: Path, monkeypatch: Any) -> None:
    import scripts.judge_promote as module

    base, candidate, gold, expect = _inputs(tmp_path)
    _fake_process(monkeypatch, candidate_errors=1)
    monkeypatch.setattr(module, "ARTIFACT_DIR", tmp_path / "artifacts")
    monkeypatch.setattr(module, "AUDIT_LOG_PATH", tmp_path / "audit.log")

    code = _run_cli(
        [
            "--domain",
            "method_reclass",
            "--base-repo",
            str(base),
            "--candidate-repo",
            str(candidate),
            "--expect",
            str(expect),
            "--gold",
            str(gold),
            "--work-dir",
            str(tmp_path / "work"),
        ]
    )

    assert code == 1
    evidence = json.loads(
        (tmp_path / "artifacts" / "method_reclass_r15.json").read_text(encoding="utf-8")
    )
    assert evidence["result"] == "rejected"
    assert "gold_regression" in evidence["rejection_reasons"]


def test_unexpected_snapshot_change_is_rejected(tmp_path: Path, monkeypatch: Any) -> None:
    import scripts.judge_promote as module

    base, candidate, gold, expect = _inputs(tmp_path)
    _fake_process(monkeypatch, unexpected=1)
    monkeypatch.setattr(module, "ARTIFACT_DIR", tmp_path / "artifacts")
    monkeypatch.setattr(module, "AUDIT_LOG_PATH", tmp_path / "audit.log")

    code = _run_cli(
        [
            "--domain",
            "method_reclass",
            "--base-repo",
            str(base),
            "--candidate-repo",
            str(candidate),
            "--expect",
            str(expect),
            "--gold",
            str(gold),
            "--work-dir",
            str(tmp_path / "work"),
        ]
    )

    assert code == 1
    evidence = json.loads(
        (tmp_path / "artifacts" / "method_reclass_r15.json").read_text(encoding="utf-8")
    )
    assert "snapshot_unexpected" in evidence["rejection_reasons"]


def test_unchanged_rule_version_is_rejected(tmp_path: Path, monkeypatch: Any) -> None:
    import scripts.judge_promote as module

    base, candidate, gold, expect = _inputs(tmp_path)
    candidate_source = candidate / "src/app/services/method_reclass_rules.py"
    candidate_source.write_text('RULE_VERSION = "r14"\n', encoding="utf-8")
    _fake_process(monkeypatch)
    monkeypatch.setattr(module, "ARTIFACT_DIR", tmp_path / "artifacts")
    monkeypatch.setattr(module, "AUDIT_LOG_PATH", tmp_path / "audit.log")

    code = _run_cli(
        [
            "--domain",
            "method_reclass",
            "--base-repo",
            str(base),
            "--candidate-repo",
            str(candidate),
            "--expect",
            str(expect),
            "--gold",
            str(gold),
            "--work-dir",
            str(tmp_path / "work"),
        ]
    )

    assert code == 1
    evidence = json.loads(
        (tmp_path / "artifacts" / "method_reclass_r14.json").read_text(encoding="utf-8")
    )
    assert evidence["rejection_reasons"] == ["rule_version_not_bumped"]


def test_dirty_candidate_is_rejected(tmp_path: Path, monkeypatch: Any) -> None:
    import subprocess

    import scripts.judge_promote as module

    base, candidate, gold, expect = _inputs(tmp_path)
    _fake_process(monkeypatch)
    original_run = module.subprocess.run

    def fake_run(command: list[str], **kwargs: Any) -> Any:
        if command[0] == "git" and command[1:3] == ["status", "--porcelain"]:
            return subprocess.CompletedProcess(command, 0, stdout=" M changed.py\n", stderr="")
        return original_run(command, **kwargs)

    monkeypatch.setattr(module.subprocess, "run", fake_run)
    monkeypatch.setattr(module, "ARTIFACT_DIR", tmp_path / "artifacts")
    monkeypatch.setattr(module, "AUDIT_LOG_PATH", tmp_path / "audit.log")

    code = _run_cli(
        [
            "--domain",
            "method_reclass",
            "--base-repo",
            str(base),
            "--candidate-repo",
            str(candidate),
            "--expect",
            str(expect),
            "--gold",
            str(gold),
            "--work-dir",
            str(tmp_path / "work"),
        ]
    )

    assert code == 1
    evidence = json.loads(
        (tmp_path / "artifacts" / "method_reclass_r15.json").read_text(encoding="utf-8")
    )
    assert evidence["rejection_reasons"] == ["dirty_candidate"]


def test_subprocess_failure_writes_rejected_evidence_and_returns_two(
    tmp_path: Path, monkeypatch: Any
) -> None:
    import subprocess

    import scripts.judge_promote as module

    base, candidate, gold, expect = _inputs(tmp_path)
    _fake_process(monkeypatch)
    original_run = module.subprocess.run

    def fake_run(command: list[str], **kwargs: Any) -> Any:
        if command[0] == "uv":
            return subprocess.CompletedProcess(command, 2, stdout="", stderr="실패")
        return original_run(command, **kwargs)

    monkeypatch.setattr(module.subprocess, "run", fake_run)
    monkeypatch.setattr(module, "ARTIFACT_DIR", tmp_path / "artifacts")
    monkeypatch.setattr(module, "AUDIT_LOG_PATH", tmp_path / "audit.log")

    code = _run_cli(
        [
            "--domain",
            "method_reclass",
            "--base-repo",
            str(base),
            "--candidate-repo",
            str(candidate),
            "--expect",
            str(expect),
            "--gold",
            str(gold),
            "--work-dir",
            str(tmp_path / "work"),
        ]
    )

    assert code == 2
    evidence = json.loads(
        (tmp_path / "artifacts" / "method_reclass_r15.json").read_text(encoding="utf-8")
    )
    assert evidence["result"] == "rejected"
    assert evidence["rejection_reasons"] == ["subprocess_failed"]


def test_empty_method_diff_is_rejected(tmp_path: Path, monkeypatch: Any) -> None:
    import subprocess

    import scripts.judge_promote as module

    base, candidate, gold, expect = _inputs(tmp_path)
    _fake_process(monkeypatch)
    original_run = module.subprocess.run

    def fake_run(command: list[str], **kwargs: Any) -> Any:
        if (
            command[0] == "uv"
            and command[3].endswith("judge_snapshot_diff.py")
            and "dump" not in command
        ):
            return subprocess.CompletedProcess(command, 0, stdout="{}", stderr="")
        return original_run(command, **kwargs)

    monkeypatch.setattr(module.subprocess, "run", fake_run)
    monkeypatch.setattr(module, "ARTIFACT_DIR", tmp_path / "artifacts")
    monkeypatch.setattr(module, "AUDIT_LOG_PATH", tmp_path / "audit.log")

    code = _run_cli(
        [
            "--domain",
            "method_reclass",
            "--base-repo",
            str(base),
            "--candidate-repo",
            str(candidate),
            "--expect",
            str(expect),
            "--gold",
            str(gold),
            "--work-dir",
            str(tmp_path / "work"),
        ]
    )

    assert code != 0
    evidence = json.loads(
        (tmp_path / "artifacts" / "method_reclass_r15.json").read_text(encoding="utf-8")
    )
    assert evidence["result"] == "rejected"
    assert evidence["rejection_reasons"] == ["malformed_diff"]


def test_missing_eval_errors_is_rejected(tmp_path: Path, monkeypatch: Any) -> None:
    import subprocess

    import scripts.judge_promote as module

    base, candidate, gold, expect = _inputs(tmp_path)
    _fake_process(monkeypatch)
    original_run = module.subprocess.run

    def fake_run(command: list[str], **kwargs: Any) -> Any:
        if command[0] == "uv" and command[3].endswith("eval_method_reclass_rules.py"):
            output = Path(command[command.index("--out") + 1])
            payload = {
                "counts": {"records": 5, "dev": 3, "holdout": 2},
                "splits": {
                    "all": {
                        "records": 5,
                        "confusion": {
                            "positive": {"positive": 3, "negative": 0, "hold": 0},
                            "negative": {"positive": 0, "negative": 2, "hold": 0},
                            "hold": {"positive": 0, "negative": 0, "hold": 0},
                        },
                    }
                },
            }
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text(json.dumps(payload), encoding="utf-8")
            return subprocess.CompletedProcess(command, 0, stdout="ok", stderr="")
        return original_run(command, **kwargs)

    monkeypatch.setattr(module.subprocess, "run", fake_run)
    monkeypatch.setattr(module, "ARTIFACT_DIR", tmp_path / "artifacts")
    monkeypatch.setattr(module, "AUDIT_LOG_PATH", tmp_path / "audit.log")

    code = _run_cli(
        [
            "--domain",
            "method_reclass",
            "--base-repo",
            str(base),
            "--candidate-repo",
            str(candidate),
            "--expect",
            str(expect),
            "--gold",
            str(gold),
            "--work-dir",
            str(tmp_path / "work"),
        ]
    )

    assert code != 0
    evidence = json.loads(
        (tmp_path / "artifacts" / "method_reclass_r15.json").read_text(encoding="utf-8")
    )
    assert evidence["result"] == "rejected"
    assert evidence["rejection_reasons"] == ["malformed_eval"]


def test_eval_sample_count_mismatch_is_rejected(tmp_path: Path, monkeypatch: Any) -> None:
    import subprocess

    import scripts.judge_promote as module

    base, candidate, gold, expect = _inputs(tmp_path)
    _fake_process(monkeypatch)
    original_run = module.subprocess.run

    def fake_run(command: list[str], **kwargs: Any) -> Any:
        if command[0] == "uv" and command[3].endswith("eval_method_reclass_rules.py"):
            output = Path(command[command.index("--out") + 1])
            records = 4 if "candidate" in output.name else 5
            payload = {
                "counts": {"records": records, "dev": 3, "holdout": records - 3},
                "splits": {
                    "all": {
                        "records": records,
                        "confusion": {
                            "positive": {"positive": 2, "negative": 0, "hold": 0},
                            "negative": {"positive": 0, "negative": 2, "hold": 0},
                            "hold": {"positive": 0, "negative": 0, "hold": 0},
                        },
                    }
                },
                "errors": [],
            }
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text(json.dumps(payload), encoding="utf-8")
            return subprocess.CompletedProcess(command, 0, stdout="ok", stderr="")
        return original_run(command, **kwargs)

    monkeypatch.setattr(module.subprocess, "run", fake_run)
    monkeypatch.setattr(module, "ARTIFACT_DIR", tmp_path / "artifacts")
    monkeypatch.setattr(module, "AUDIT_LOG_PATH", tmp_path / "audit.log")

    code = _run_cli(
        [
            "--domain",
            "method_reclass",
            "--base-repo",
            str(base),
            "--candidate-repo",
            str(candidate),
            "--expect",
            str(expect),
            "--gold",
            str(gold),
            "--work-dir",
            str(tmp_path / "work"),
        ]
    )

    assert code != 0
    evidence = json.loads(
        (tmp_path / "artifacts" / "method_reclass_r15.json").read_text(encoding="utf-8")
    )
    assert evidence["result"] == "rejected"
    assert evidence["rejection_reasons"] == ["sample_mismatch"]


def test_empty_gold_is_rejected(tmp_path: Path, monkeypatch: Any) -> None:
    import scripts.judge_promote as module

    base, candidate, gold, expect = _inputs(tmp_path)
    gold.write_text("[]", encoding="utf-8")
    _fake_process(monkeypatch)
    monkeypatch.setattr(module, "ARTIFACT_DIR", tmp_path / "artifacts")
    monkeypatch.setattr(module, "AUDIT_LOG_PATH", tmp_path / "audit.log")

    code = _run_cli(
        [
            "--domain",
            "method_reclass",
            "--base-repo",
            str(base),
            "--candidate-repo",
            str(candidate),
            "--expect",
            str(expect),
            "--gold",
            str(gold),
            "--work-dir",
            str(tmp_path / "work"),
        ]
    )

    assert code != 0
    evidence = json.loads(
        (tmp_path / "artifacts" / "method_reclass_r15.json").read_text(encoding="utf-8")
    )
    assert evidence["result"] == "rejected"
    assert evidence["rejection_reasons"] == ["empty_gold"]


def test_missing_diff_unexpected_key_is_rejected(tmp_path: Path, monkeypatch: Any) -> None:
    import subprocess

    import scripts.judge_promote as module

    base, candidate, gold, expect = _inputs(tmp_path)
    _fake_process(monkeypatch)
    original_run = module.subprocess.run

    def fake_run(command: list[str], **kwargs: Any) -> Any:
        if (
            command[0] == "uv"
            and command[3].endswith("judge_snapshot_diff.py")
            and "dump" not in command
        ):
            payload = {"expect": {"missing": []}}
            return subprocess.CompletedProcess(command, 0, stdout=json.dumps(payload), stderr="")
        return original_run(command, **kwargs)

    monkeypatch.setattr(module.subprocess, "run", fake_run)
    monkeypatch.setattr(module, "ARTIFACT_DIR", tmp_path / "artifacts")
    monkeypatch.setattr(module, "AUDIT_LOG_PATH", tmp_path / "audit.log")

    code = _run_cli(
        [
            "--domain",
            "method_reclass",
            "--base-repo",
            str(base),
            "--candidate-repo",
            str(candidate),
            "--expect",
            str(expect),
            "--gold",
            str(gold),
            "--work-dir",
            str(tmp_path / "work"),
        ]
    )

    assert code == 1
    evidence = json.loads(
        (tmp_path / "artifacts" / "method_reclass_r15.json").read_text(encoding="utf-8")
    )
    assert evidence["rejection_reasons"] == ["malformed_diff"]


def test_non_list_diff_unexpected_is_rejected(tmp_path: Path, monkeypatch: Any) -> None:
    import subprocess

    import scripts.judge_promote as module

    base, candidate, gold, expect = _inputs(tmp_path)
    _fake_process(monkeypatch)
    original_run = module.subprocess.run

    def fake_run(command: list[str], **kwargs: Any) -> Any:
        if (
            command[0] == "uv"
            and command[3].endswith("judge_snapshot_diff.py")
            and "dump" not in command
        ):
            payload = {"expect": {"unexpected": "R1", "missing": []}}
            return subprocess.CompletedProcess(command, 0, stdout=json.dumps(payload), stderr="")
        return original_run(command, **kwargs)

    monkeypatch.setattr(module.subprocess, "run", fake_run)
    monkeypatch.setattr(module, "ARTIFACT_DIR", tmp_path / "artifacts")
    monkeypatch.setattr(module, "AUDIT_LOG_PATH", tmp_path / "audit.log")

    code = _run_cli(
        [
            "--domain",
            "method_reclass",
            "--base-repo",
            str(base),
            "--candidate-repo",
            str(candidate),
            "--expect",
            str(expect),
            "--gold",
            str(gold),
            "--work-dir",
            str(tmp_path / "work"),
        ]
    )

    assert code == 1
    evidence = json.loads(
        (tmp_path / "artifacts" / "method_reclass_r15.json").read_text(encoding="utf-8")
    )
    assert evidence["rejection_reasons"] == ["malformed_diff"]


def test_gold_changed_during_gate_is_rejected(tmp_path: Path, monkeypatch: Any) -> None:
    import scripts.judge_promote as module

    base, candidate, gold, expect = _inputs(tmp_path)
    _fake_process(monkeypatch)
    original_run = module.subprocess.run

    def fake_run(command: list[str], **kwargs: Any) -> Any:
        result = original_run(command, **kwargs)
        if command[0] == "uv" and command[3].endswith("eval_method_reclass_rules.py"):
            gold.write_text(gold.read_text(encoding="utf-8").replace("qualification", "negative"))
        return result

    monkeypatch.setattr(module.subprocess, "run", fake_run)
    monkeypatch.setattr(module, "ARTIFACT_DIR", tmp_path / "artifacts")
    monkeypatch.setattr(module, "AUDIT_LOG_PATH", tmp_path / "audit.log")

    code = _run_cli(
        [
            "--domain",
            "method_reclass",
            "--base-repo",
            str(base),
            "--candidate-repo",
            str(candidate),
            "--expect",
            str(expect),
            "--gold",
            str(gold),
            "--work-dir",
            str(tmp_path / "work"),
        ]
    )

    assert code == 1
    evidence = json.loads(
        (tmp_path / "artifacts" / "method_reclass_r15.json").read_text(encoding="utf-8")
    )
    assert evidence["rejection_reasons"] == ["gold_changed"]


def test_force_argument_is_rejected(tmp_path: Path) -> None:
    import pytest

    with pytest.raises(SystemExit) as exc:
        _run_cli(["--force"])

    assert exc.value.code == 2


def test_protected_path_changed_in_candidate_is_rejected(tmp_path: Path, monkeypatch: Any) -> None:
    """후보 브랜치가 보호된 경로(예: evaluate.py)를 변경하면 승격이 기각된다."""
    import scripts.judge_promote as module

    base, candidate, gold, expect = _inputs(tmp_path)

    # 후보 저장소에서 보호된 파일(evaluate.py) 변경
    protected_file = candidate / "src/app/services/judge/evaluate.py"
    protected_file.parent.mkdir(parents=True, exist_ok=True)
    protected_file.write_text("# tampered\n", encoding="utf-8")

    # Git diff를 시뮬레이션하기 위해 fake_run에서 merge-base와 diff 명령 처리

    def fake_run(command: list[str], **kwargs: Any) -> Any:
        import subprocess

        cwd = str(kwargs.get("cwd", ""))
        is_base = "repo_r14" in cwd

        if command[0] == "git":
            if command[1:3] == ["rev-parse", "--abbrev-ref"]:
                return subprocess.CompletedProcess(command, 0, stdout="candidate\n", stderr="")
            if command[1:3] == ["rev-parse", "HEAD"]:
                return subprocess.CompletedProcess(command, 0, stdout="abc123\n", stderr="")
            if command[-1].endswith("^{tree}"):
                return subprocess.CompletedProcess(command, 0, stdout="tree123\n", stderr="")
            if command[1:3] == ["status", "--porcelain"]:
                return subprocess.CompletedProcess(command, 0, stdout="", stderr="")
            if len(command) >= 4 and command[1:4] == ["merge-base", "HEAD", "base"]:
                return subprocess.CompletedProcess(command, 0, stdout="base_commit\n", stderr="")
            if command[1:3] == ["diff", "--name-only"]:
                # 보호된 파일이 변경되었다고 시뮬레이션
                return subprocess.CompletedProcess(
                    command, 0, stdout="src/app/services/judge/evaluate.py\n", stderr=""
                )
            # New git commands for _git_changed_files
            if len(command) >= 4 and command[1:4] == ["rev-parse", "--verify", "HEAD^{commit}"]:
                sha = "base_sha123" if is_base else "cand_sha456"
                return subprocess.CompletedProcess(command, 0, stdout=f"{sha}\n", stderr="")
            if len(command) >= 3 and command[1:3] == ["cat-file", "-e"]:
                # Return code 0 means object exists
                return subprocess.CompletedProcess(command, 0, stdout="", stderr="")
            if len(command) >= 3 and command[1:3] == ["merge-base", "--is-ancestor"]:
                return subprocess.CompletedProcess(command, 0, stdout="", stderr="")
            if len(command) >= 5 and command[1:5] == [
                "diff",
                "--name-only",
                "--no-renames",
            ]:
                return subprocess.CompletedProcess(
                    command, 0, stdout="src/app/services/judge/evaluate.py\n", stderr=""
                )
            raise AssertionError(f"Unexpected git command: {command}")

        # 게이트 스크립트 호출은 하지 않음 (사전 검증에서 기각되어야 함)
        raise AssertionError(f"Gate script should not be called: {command}")

    monkeypatch.setattr(module.subprocess, "run", fake_run)

    artifacts = tmp_path / "artifacts"
    audit = tmp_path / "audit.log"
    monkeypatch.setattr(module, "ARTIFACT_DIR", artifacts)
    monkeypatch.setattr(module, "AUDIT_LOG_PATH", audit)

    code = _run_cli(
        [
            "--domain",
            "method_reclass",
            "--base-repo",
            str(base),
            "--candidate-repo",
            str(candidate),
            "--expect",
            str(expect),
            "--gold",
            str(gold),
        ]
    )
    assert code == 1

    evidence = json.loads((artifacts / "method_reclass_r15.json").read_text(encoding="utf-8"))
    assert evidence["result"] == "rejected"
    assert "protected_changed" in evidence["rejection_reasons"]


def test_disallowed_change_in_candidate_is_rejected(tmp_path: Path, monkeypatch: Any) -> None:
    """후보 브랜치가 허용 목록에 없는 파일을 변경하면 승격이 기각된다."""
    import scripts.judge_promote as module

    base, candidate, gold, expect = _inputs(tmp_path)

    # 후보 저장소에서 허용되지 않은 파일 변경
    disallowed_file = candidate / "src/app/services/unrelated.py"
    disallowed_file.parent.mkdir(parents=True, exist_ok=True)
    disallowed_file.write_text("# unrelated change\n", encoding="utf-8")

    def fake_run(command: list[str], **kwargs: Any) -> Any:
        import subprocess

        cwd = str(kwargs.get("cwd", ""))
        is_base = "repo_r14" in cwd

        if command[0] == "git":
            if command[1:3] == ["rev-parse", "--abbrev-ref"]:
                return subprocess.CompletedProcess(command, 0, stdout="candidate\n", stderr="")
            if command[1:3] == ["rev-parse", "HEAD"]:
                return subprocess.CompletedProcess(command, 0, stdout="abc123\n", stderr="")
            if command[-1].endswith("^{tree}"):
                return subprocess.CompletedProcess(command, 0, stdout="tree123\n", stderr="")
            if command[1:3] == ["status", "--porcelain"]:
                return subprocess.CompletedProcess(command, 0, stdout="", stderr="")
            if len(command) >= 4 and command[1:4] == ["merge-base", "HEAD", "base"]:
                return subprocess.CompletedProcess(command, 0, stdout="base_commit\n", stderr="")
            if command[1:3] == ["diff", "--name-only"]:
                # 허용되지 않은 파일이 변경되었다고 시뮬레이션
                return subprocess.CompletedProcess(
                    command, 0, stdout="src/app/services/unrelated.py\n", stderr=""
                )
            # New git commands for _git_changed_files
            if len(command) >= 4 and command[1:4] == ["rev-parse", "--verify", "HEAD^{commit}"]:
                sha = "base_sha123" if is_base else "cand_sha456"
                return subprocess.CompletedProcess(command, 0, stdout=f"{sha}\n", stderr="")
            if len(command) >= 3 and command[1:3] == ["cat-file", "-e"]:
                # Return code 0 means object exists
                return subprocess.CompletedProcess(command, 0, stdout="", stderr="")
            if len(command) >= 3 and command[1:3] == ["merge-base", "--is-ancestor"]:
                return subprocess.CompletedProcess(command, 0, stdout="", stderr="")
            if len(command) >= 5 and command[1:5] == [
                "diff",
                "--name-only",
                "--no-renames",
            ]:
                return subprocess.CompletedProcess(
                    command, 0, stdout="src/app/services/unrelated.py\n", stderr=""
                )
            raise AssertionError(f"Unexpected git command: {command}")

        raise AssertionError(f"Gate script should not be called: {command}")

    monkeypatch.setattr(module.subprocess, "run", fake_run)

    artifacts = tmp_path / "artifacts"
    audit = tmp_path / "audit.log"
    monkeypatch.setattr(module, "ARTIFACT_DIR", artifacts)
    monkeypatch.setattr(module, "AUDIT_LOG_PATH", audit)

    code = _run_cli(
        [
            "--domain",
            "method_reclass",
            "--base-repo",
            str(base),
            "--candidate-repo",
            str(candidate),
            "--expect",
            str(expect),
            "--gold",
            str(gold),
        ]
    )
    assert code == 1

    evidence = json.loads((artifacts / "method_reclass_r15.json").read_text(encoding="utf-8"))
    assert evidence["result"] == "rejected"
    assert "disallowed_change" in evidence["rejection_reasons"]


def test_allowlisted_changes_pass(tmp_path: Path, monkeypatch: Any) -> None:
    """후보 브랜치가 허용 목록 내의 파일만 변경하면 사전 검증을 통과한다."""
    import scripts.judge_promote as module

    base, candidate, gold, expect = _inputs(tmp_path)

    # 후보 저장소에서 허용된 파일(플러그인) 변경
    plugin_file = candidate / "src/app/services/judge/plugins/custom_plugin.py"
    plugin_file.parent.mkdir(parents=True, exist_ok=True)
    plugin_file.write_text("# custom plugin\n", encoding="utf-8")

    def fake_run(command: list[str], **kwargs: Any) -> Any:
        import subprocess

        cwd = str(kwargs.get("cwd", ""))
        is_base = "repo_r14" in cwd

        if command[0] == "git":
            if command[1:3] == ["rev-parse", "--abbrev-ref"]:
                return subprocess.CompletedProcess(command, 0, stdout="candidate\n", stderr="")
            if command[1:3] == ["rev-parse", "HEAD"]:
                return subprocess.CompletedProcess(command, 0, stdout="abc123\n", stderr="")
            if command[-1].endswith("^{tree}"):
                return subprocess.CompletedProcess(command, 0, stdout="tree123\n", stderr="")
            if command[1:3] == ["status", "--porcelain"]:
                return subprocess.CompletedProcess(command, 0, stdout="", stderr="")
            if len(command) >= 4 and command[1:4] == ["merge-base", "HEAD", "base"]:
                return subprocess.CompletedProcess(command, 0, stdout="base_commit\n", stderr="")
            if command[1:3] == ["diff", "--name-only"]:
                # 허용된 파일이 변경되었다고 시뮬레이션
                return subprocess.CompletedProcess(
                    command,
                    0,
                    stdout="src/app/services/judge/plugins/custom_plugin.py\n",
                    stderr="",
                )
            # New git commands for _git_changed_files
            if len(command) >= 4 and command[1:4] == ["rev-parse", "--verify", "HEAD^{commit}"]:
                sha = "base_sha123" if is_base else "cand_sha456"
                return subprocess.CompletedProcess(command, 0, stdout=f"{sha}\n", stderr="")
            if len(command) >= 3 and command[1:3] == ["cat-file", "-e"]:
                # Return code 0 means object exists
                return subprocess.CompletedProcess(command, 0, stdout="", stderr="")
            if len(command) >= 3 and command[1:3] == ["merge-base", "--is-ancestor"]:
                return subprocess.CompletedProcess(command, 0, stdout="", stderr="")
            if len(command) >= 5 and command[1:5] == [
                "diff",
                "--name-only",
                "--no-renames",
            ]:
                return subprocess.CompletedProcess(
                    command,
                    0,
                    stdout="src/app/services/judge/plugins/custom_plugin.py\n",
                    stderr="",
                )
            raise AssertionError(f"Unexpected git command: {command}")

        # 게이트 스크립트 호출 시뮬레이션 (기존 _fake_process 로직 사용)
        script = command[3]
        if script.endswith("eval_method_reclass_rules.py"):
            out = Path(command[command.index("--out") + 1])
            n_errors = 0
            pos_correct = 3 - n_errors
            pos_wrong = n_errors
            neg_correct = 2
            payload = {
                "counts": {"records": 5, "dev": 3, "holdout": 2},
                "splits": {
                    "all": {
                        "records": 5,
                        "confusion": {
                            "positive": {"positive": pos_correct, "negative": pos_wrong, "hold": 0},
                            "negative": {"positive": 0, "negative": neg_correct, "hold": 0},
                            "hold": {"positive": 0, "negative": 0, "hold": 0},
                        },
                    }
                },
                "errors": [],
            }
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(json.dumps(payload), encoding="utf-8")
            return subprocess.CompletedProcess(command, 0, stdout="ok", stderr="")
        if script.endswith("judge_snapshot_diff.py") and "dump" in command:
            output = Path(command[command.index("--output") + 1])
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text("snapshot", encoding="utf-8")
            return subprocess.CompletedProcess(command, 0, stdout="ok", stderr="")
        if script.endswith("judge_snapshot_diff.py"):
            payload = {
                "counts": {"changed_notices": 0},
                "changed_notices": [],
                "expect": {
                    "matched": True,
                    "expected_count": 1,
                    "changed_count": 0,
                    "missing": [],
                    "unexpected": [],
                },
            }
            return subprocess.CompletedProcess(command, 0, stdout=json.dumps(payload), stderr="")
        raise AssertionError(f"Unexpected command: {command}")

    monkeypatch.setattr(module.subprocess, "run", fake_run)

    artifacts = tmp_path / "artifacts"
    audit = tmp_path / "audit.log"
    monkeypatch.setattr(module, "ARTIFACT_DIR", artifacts)
    monkeypatch.setattr(module, "AUDIT_LOG_PATH", audit)

    code = _run_cli(
        [
            "--domain",
            "method_reclass",
            "--base-repo",
            str(base),
            "--candidate-repo",
            str(candidate),
            "--expect",
            str(expect),
            "--gold",
            str(gold),
        ]
    )
    evidence = json.loads((artifacts / "method_reclass_r15.json").read_text(encoding="utf-8"))
    assert code == 0
    assert evidence["result"] == "promoted"


# === 회귀 시험: 실제 git 저장소로 기준 SHA 비교 검증 ===


def _git_init(repo: Path) -> None:
    """임시 디렉터리를 git 저장소로 초기화하고 기본 커밋을 만듭니다."""
    import shutil
    import subprocess

    git_path = shutil.which("git")
    subprocess.run([git_path, "init"], cwd=repo, check=True, capture_output=True)  # noqa: S603
    subprocess.run([git_path, "config", "user.email", "test@test"], cwd=repo, check=True)  # noqa: S603
    subprocess.run([git_path, "config", "user.name", "Test"], cwd=repo, check=True)  # noqa: S603
    (repo / ".gitignore").write_text("*.pyc\n__pycache__/\n", encoding="utf-8")
    subprocess.run([git_path, "add", "."], cwd=repo, check=True)  # noqa: S603
    subprocess.run([git_path, "commit", "-m", "initial"], cwd=repo, check=True, capture_output=True)  # noqa: S603


def _git_clone(src: Path, dst: Path) -> None:
    """src 저장소를 dst로 복제합니다."""
    import shutil
    import subprocess

    git_path = shutil.which("git")
    subprocess.run([git_path, "clone", str(src), str(dst)], check=True, capture_output=True)  # noqa: S603


def _git_commit(repo: Path, message: str) -> None:
    """저장소의 모든 변경사항을 커밋합니다."""
    import shutil
    import subprocess

    git_path = shutil.which("git")
    subprocess.run([git_path, "add", "."], cwd=repo, check=True)  # noqa: S603
    subprocess.run([git_path, "commit", "-m", message], cwd=repo, check=True, capture_output=True)  # noqa: S603


def _git_branch(repo: Path, name: str, commit: str | None = None) -> None:
    """브랜치를 생성합니다."""
    import shutil
    import subprocess

    git_path = shutil.which("git")
    if commit:
        subprocess.run([git_path, "branch", name, commit], cwd=repo, check=True)  # noqa: S603
    else:
        subprocess.run([git_path, "branch", name], cwd=repo, check=True)  # noqa: S603


def _setup_base_and_candidate(tmp_path: Path) -> tuple[Path, Path, Path, Path]:
    """기준 저장소와 후보 저장소를 설정하고 필요한 파일들을 생성합니다."""
    base = tmp_path / "base_repo"
    candidate = tmp_path / "candidate_repo"
    # 골드는 기준 저장소에 커밋해 후보도 같은 상대 경로를 갖게 한다.
    gold = base / "data/judge_expect/raw_results.json"
    expect = tmp_path / "expect.txt"

    # 기준 저장소 생성
    base.mkdir(parents=True)
    (base / "src/app/services/judge").mkdir(parents=True)
    (base / "src/app/services/judge/plugins").mkdir(parents=True)
    (base / "scripts").mkdir(parents=True)
    (base / "config").mkdir(parents=True)
    (base / "src/app/services/method_reclass_rules.py").write_text(
        'RULE_VERSION = "r14"\n', encoding="utf-8"
    )
    (base / "src/app/services/judge/evaluate.py").write_text("# evaluate\n", encoding="utf-8")
    (base / "scripts/eval_method_reclass_rules.py").write_text("", encoding="utf-8")
    (base / "scripts/judge_snapshot_diff.py").write_text("", encoding="utf-8")
    (base / "scripts/copilot_risk_snapshot_diff.py").write_text("", encoding="utf-8")
    (base / "config/judge_autopilot.json").write_text("{}", encoding="utf-8")

    # 골드 및 expect 파일 생성 (골드는 기준 저장소 최초 커밋에 포함)
    gold.parent.mkdir(parents=True)
    gold.write_text(
        json.dumps(
            [
                {
                    "code": "R",
                    "bid_no": f"R{index}",
                    "ord": "1",
                    "verdict": "qualification",
                    "source": "human",
                }
                for index in range(5)
            ]
        ),
        encoding="utf-8",
    )
    (gold.parent / "texts").mkdir()
    (gold.parent / "texts" / "notice_1.txt").write_text("notice", encoding="utf-8")
    expect.write_text("R1\n", encoding="utf-8")

    _git_init(base)

    # 후보 저장소를 기준에서 복제
    _git_clone(base, candidate)

    return base, candidate, gold, expect


def test_protected_file_changed_and_base_moved_to_head_is_rejected(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """후보가 evaluate.py를 바꾸고 후보 쪽 base 브랜치를 HEAD로 옮기면 protected_changed로 기각된다."""
    import scripts.judge_promote as module

    base, candidate, gold, expect = _setup_base_and_candidate(tmp_path)

    # 후보에서 evaluate.py 변경
    (candidate / "src/app/services/judge/evaluate.py").write_text("# tampered\n", encoding="utf-8")
    _git_commit(candidate, "change evaluate")

    # 후보 저장소에서 base 브랜치를 현재 HEAD로 이동 (공격 시나리오)
    _git_branch(candidate, "base")

    artifacts = tmp_path / "artifacts"
    audit = tmp_path / "audit.log"
    monkeypatch.setattr(module, "ARTIFACT_DIR", artifacts)
    monkeypatch.setattr(module, "AUDIT_LOG_PATH", audit)
    # 게이트 스크립트 모킹 필요
    import subprocess

    original_run = subprocess.run

    def fake_run(command: list[str], **kwargs: Any) -> Any:
        import subprocess as sp

        cwd = str(kwargs.get("cwd", ""))
        is_base = "base_repo" in cwd or "repo_r14" in cwd

        if command[0] == "git":
            # New git commands for _git_changed_files
            if len(command) >= 4 and command[1:4] == ["rev-parse", "--verify", "HEAD^{commit}"]:
                sha = "base_sha123" if is_base else "cand_sha456"
                return sp.CompletedProcess(command, 0, stdout=f"{sha}\n", stderr="")
            if len(command) >= 3 and command[1:3] == ["cat-file", "-e"]:
                return sp.CompletedProcess(command, 0, stdout="", stderr="")
            if len(command) >= 3 and command[1:3] == ["merge-base", "--is-ancestor"]:
                return sp.CompletedProcess(command, 0, stdout="", stderr="")
            if len(command) >= 6 and command[1:4] == ["diff", "--name-only", "--no-renames"]:
                return sp.CompletedProcess(
                    command, 0, stdout="src/app/services/judge/evaluate.py\n", stderr=""
                )
        if command[0] == "uv":
            script = command[3]
            if script.endswith("eval_method_reclass_rules.py"):
                out = Path(command[command.index("--out") + 1])
                payload = {
                    "counts": {"records": 5, "dev": 3, "holdout": 2},
                    "splits": {
                        "all": {
                            "records": 5,
                            "confusion": {
                                "positive": {"positive": 3, "negative": 0, "hold": 0},
                                "negative": {"positive": 0, "negative": 2, "hold": 0},
                                "hold": {"positive": 0, "negative": 0, "hold": 0},
                            },
                        }
                    },
                    "errors": [],
                }
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_text(json.dumps(payload), encoding="utf-8")
                return sp.CompletedProcess(command, 0, stdout="ok", stderr="")
            if script.endswith("judge_snapshot_diff.py") and "dump" in command:
                output = Path(command[command.index("--output") + 1])
                output.parent.mkdir(parents=True, exist_ok=True)
                output.write_text("snapshot", encoding="utf-8")
                return sp.CompletedProcess(command, 0, stdout="ok", stderr="")
            if script.endswith("judge_snapshot_diff.py"):
                payload = {
                    "counts": {"changed_notices": 0},
                    "changed_notices": [],
                    "expect": {
                        "matched": True,
                        "expected_count": 1,
                        "changed_count": 0,
                        "missing": [],
                        "unexpected": [],
                    },
                }
                return sp.CompletedProcess(command, 0, stdout=json.dumps(payload), stderr="")
        return original_run(command, **kwargs)

    monkeypatch.setattr(module.subprocess, "run", fake_run)

    code = _run_cli(
        [
            "--domain",
            "method_reclass",
            "--base-repo",
            str(base),
            "--candidate-repo",
            str(candidate),
            "--expect",
            str(expect),
            "--gold",
            str(gold),
            "--work-dir",
            str(tmp_path / "work"),
        ]
    )
    assert code == 1
    evidence = json.loads((artifacts / "method_reclass_r14.json").read_text(encoding="utf-8"))
    assert evidence["result"] == "rejected"
    assert "protected_changed" in evidence["rejection_reasons"]


def test_protected_file_renamed_is_rejected(tmp_path: Path, monkeypatch: Any) -> None:
    """후보가 보호 파일을 이름 변경하면 기각된다."""
    import scripts.judge_promote as module

    base, candidate, gold, expect = _setup_base_and_candidate(tmp_path)

    # 후보에서 evaluate.py를 rename (삭제 + 새 파일 생성)
    (candidate / "src/app/services/judge/evaluate.py").unlink()
    (candidate / "src/app/services/judge/evaluate_new.py").write_text(
        "# renamed\n", encoding="utf-8"
    )
    _git_commit(candidate, "rename evaluate")

    artifacts = tmp_path / "artifacts"
    audit = tmp_path / "audit.log"
    monkeypatch.setattr(module, "ARTIFACT_DIR", artifacts)
    monkeypatch.setattr(module, "AUDIT_LOG_PATH", audit)
    import subprocess

    original_run = subprocess.run

    def fake_run(command: list[str], **kwargs: Any) -> Any:
        if command[0] == "uv":
            script = command[3]
            if script.endswith("eval_method_reclass_rules.py"):
                out = Path(command[command.index("--out") + 1])
                payload = {
                    "counts": {"records": 5, "dev": 3, "holdout": 2},
                    "splits": {
                        "all": {
                            "records": 5,
                            "confusion": {
                                "positive": {"positive": 3, "negative": 0, "hold": 0},
                                "negative": {"positive": 0, "negative": 2, "hold": 0},
                                "hold": {"positive": 0, "negative": 0, "hold": 0},
                            },
                        }
                    },
                    "errors": [],
                }
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_text(json.dumps(payload), encoding="utf-8")
                return subprocess.CompletedProcess(command, 0, stdout="ok", stderr="")
            if script.endswith("judge_snapshot_diff.py") and "dump" in command:
                output = Path(command[command.index("--output") + 1])
                output.parent.mkdir(parents=True, exist_ok=True)
                output.write_text("snapshot", encoding="utf-8")
                return subprocess.CompletedProcess(command, 0, stdout="ok", stderr="")
            if script.endswith("judge_snapshot_diff.py"):
                payload = {
                    "counts": {"changed_notices": 0},
                    "changed_notices": [],
                    "expect": {
                        "matched": True,
                        "expected_count": 1,
                        "changed_count": 0,
                        "missing": [],
                        "unexpected": [],
                    },
                }
                return subprocess.CompletedProcess(
                    command, 0, stdout=json.dumps(payload), stderr=""
                )
        return original_run(command, **kwargs)

    monkeypatch.setattr(module.subprocess, "run", fake_run)

    code = _run_cli(
        [
            "--domain",
            "method_reclass",
            "--base-repo",
            str(base),
            "--candidate-repo",
            str(candidate),
            "--expect",
            str(expect),
            "--gold",
            str(gold),
            "--work-dir",
            str(tmp_path / "work"),
        ]
    )
    assert code == 1
    evidence = json.loads((artifacts / "method_reclass_r14.json").read_text(encoding="utf-8"))
    assert evidence["result"] == "rejected"
    assert "protected_changed" in evidence["rejection_reasons"]


def test_protected_file_deleted_is_rejected(tmp_path: Path, monkeypatch: Any) -> None:
    """후보가 보호 파일을 삭제하면 기각된다."""
    import scripts.judge_promote as module

    base, candidate, gold, expect = _setup_base_and_candidate(tmp_path)

    # 후보에서 evaluate.py 삭제
    (candidate / "src/app/services/judge/evaluate.py").unlink()
    _git_commit(candidate, "delete evaluate")

    artifacts = tmp_path / "artifacts"
    audit = tmp_path / "audit.log"
    monkeypatch.setattr(module, "ARTIFACT_DIR", artifacts)
    monkeypatch.setattr(module, "AUDIT_LOG_PATH", audit)
    import subprocess

    original_run = subprocess.run

    def fake_run(command: list[str], **kwargs: Any) -> Any:
        if command[0] == "uv":
            script = command[3]
            if script.endswith("eval_method_reclass_rules.py"):
                out = Path(command[command.index("--out") + 1])
                payload = {
                    "counts": {"records": 5, "dev": 3, "holdout": 2},
                    "splits": {
                        "all": {
                            "records": 5,
                            "confusion": {
                                "positive": {"positive": 3, "negative": 0, "hold": 0},
                                "negative": {"positive": 0, "negative": 2, "hold": 0},
                                "hold": {"positive": 0, "negative": 0, "hold": 0},
                            },
                        }
                    },
                    "errors": [],
                }
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_text(json.dumps(payload), encoding="utf-8")
                return subprocess.CompletedProcess(command, 0, stdout="ok", stderr="")
            if script.endswith("judge_snapshot_diff.py") and "dump" in command:
                output = Path(command[command.index("--output") + 1])
                output.parent.mkdir(parents=True, exist_ok=True)
                output.write_text("snapshot", encoding="utf-8")
                return subprocess.CompletedProcess(command, 0, stdout="ok", stderr="")
            if script.endswith("judge_snapshot_diff.py"):
                payload = {
                    "counts": {"changed_notices": 0},
                    "changed_notices": [],
                    "expect": {
                        "matched": True,
                        "expected_count": 1,
                        "changed_count": 0,
                        "missing": [],
                        "unexpected": [],
                    },
                }
                return subprocess.CompletedProcess(
                    command, 0, stdout=json.dumps(payload), stderr=""
                )
        return original_run(command, **kwargs)

    monkeypatch.setattr(module.subprocess, "run", fake_run)

    code = _run_cli(
        [
            "--domain",
            "method_reclass",
            "--base-repo",
            str(base),
            "--candidate-repo",
            str(candidate),
            "--expect",
            str(expect),
            "--gold",
            str(gold),
            "--work-dir",
            str(tmp_path / "work"),
        ]
    )
    assert code == 1
    evidence = json.loads((artifacts / "method_reclass_r14.json").read_text(encoding="utf-8"))
    assert evidence["result"] == "rejected"
    assert "protected_changed" in evidence["rejection_reasons"]


def test_candidate_not_descendant_is_rejected(tmp_path: Path, monkeypatch: Any) -> None:
    """후보가 기준의 자손이 아니면 candidate_not_descendant로 기각된다."""
    import shutil
    import subprocess

    import scripts.judge_promote as module

    base, candidate, gold, expect = _setup_base_and_candidate(tmp_path)

    # 후보 저장소의 히스토리를 기준으로부터 분리 (새로운 루트 커밋 만들기)
    git_path = shutil.which("git")
    subprocess.run(  # noqa: S603
        [git_path, "checkout", "--orphan", "new_root"],
        cwd=candidate,
        check=True,
        capture_output=True,
    )
    subprocess.run(  # noqa: S603
        [git_path, "rm", "-rf", "."],
        cwd=candidate,
        check=True,
        capture_output=True,
    )
    # 디렉터리 구조 재생성
    (candidate / "src/app/services/judge").mkdir(parents=True)
    (candidate / "src/app/services/judge/plugins").mkdir(parents=True)
    (candidate / "scripts").mkdir(parents=True)
    (candidate / "config").mkdir(parents=True)
    (candidate / "src/app/services/method_reclass_rules.py").write_text(
        'RULE_VERSION = "r15"\n', encoding="utf-8"
    )
    (candidate / "src/app/services/judge/evaluate.py").write_text("# evaluate\n", encoding="utf-8")
    (candidate / "scripts/eval_method_reclass_rules.py").write_text("", encoding="utf-8")
    (candidate / "scripts/judge_snapshot_diff.py").write_text("", encoding="utf-8")
    (candidate / "scripts/copilot_risk_snapshot_diff.py").write_text("", encoding="utf-8")
    (candidate / "config/judge_autopilot.json").write_text("{}", encoding="utf-8")
    subprocess.run([git_path, "add", "."], cwd=candidate, check=True)  # noqa: S603
    subprocess.run(  # noqa: S603
        [git_path, "commit", "-m", "new root"],
        cwd=candidate,
        check=True,
        capture_output=True,
    )

    artifacts = tmp_path / "artifacts"
    audit = tmp_path / "audit.log"
    monkeypatch.setattr(module, "ARTIFACT_DIR", artifacts)
    monkeypatch.setattr(module, "AUDIT_LOG_PATH", audit)
    # evaluate 함수가 호출될 때 uv 스크립트 모킹
    original_run = subprocess.run

    def fake_run(command: list[str], **kwargs: Any) -> Any:
        import subprocess as sp

        if command[0] == "uv":
            script = command[3]
            if script.endswith("eval_method_reclass_rules.py"):
                out = Path(command[command.index("--out") + 1])
                payload = {
                    "counts": {"records": 5, "dev": 3, "holdout": 2},
                    "splits": {
                        "all": {
                            "records": 5,
                            "confusion": {
                                "positive": {"positive": 3, "negative": 0, "hold": 0},
                                "negative": {"positive": 0, "negative": 2, "hold": 0},
                                "hold": {"positive": 0, "negative": 0, "hold": 0},
                            },
                        }
                    },
                    "errors": [],
                }
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_text(json.dumps(payload), encoding="utf-8")
                return sp.CompletedProcess(command, 0, stdout="ok", stderr="")
            if script.endswith("judge_snapshot_diff.py") and "dump" in command:
                output = Path(command[command.index("--output") + 1])
                output.parent.mkdir(parents=True, exist_ok=True)
                output.write_text("snapshot", encoding="utf-8")
                return sp.CompletedProcess(command, 0, stdout="ok", stderr="")
            if script.endswith("judge_snapshot_diff.py"):
                payload = {
                    "counts": {"changed_notices": 0},
                    "changed_notices": [],
                    "expect": {
                        "matched": True,
                        "expected_count": 1,
                        "changed_count": 0,
                        "missing": [],
                        "unexpected": [],
                    },
                }
                return sp.CompletedProcess(command, 0, stdout=json.dumps(payload), stderr="")
        return original_run(command, **kwargs)

    monkeypatch.setattr(module.subprocess, "run", fake_run)

    code = _run_cli(
        [
            "--domain",
            "method_reclass",
            "--base-repo",
            str(base),
            "--candidate-repo",
            str(candidate),
            "--expect",
            str(expect),
            "--gold",
            str(gold),
            "--work-dir",
            str(tmp_path / "work"),
        ]
    )
    assert code == 1
    evidence = json.loads((artifacts / "method_reclass_r15.json").read_text(encoding="utf-8"))
    assert evidence["result"] == "rejected"
    assert "candidate_not_descendant" in evidence["rejection_reasons"]


def test_base_commit_not_in_candidate_is_rejected(tmp_path: Path, monkeypatch: Any) -> None:
    """기준 커밋이 후보에 없으면 base_not_found로 기각된다."""
    import shutil
    import subprocess

    import scripts.judge_promote as module

    # 완전히 독립된 두 저장소 생성
    base = tmp_path / "base_repo"
    candidate = tmp_path / "candidate_repo"
    gold = base / "data/judge_expect/raw_results.json"
    expect = tmp_path / "expect.txt"

    base.mkdir(parents=True)
    (base / "src/app/services/judge").mkdir(parents=True)
    (base / "src/app/services/judge/plugins").mkdir(parents=True)
    (base / "scripts").mkdir(parents=True)
    (base / "config").mkdir(parents=True)
    (base / "src/app/services/method_reclass_rules.py").write_text(
        'RULE_VERSION = "r14"\n', encoding="utf-8"
    )
    (base / "src/app/services/judge/evaluate.py").write_text("# evaluate\n", encoding="utf-8")
    (base / "scripts/eval_method_reclass_rules.py").write_text("", encoding="utf-8")
    (base / "scripts/judge_snapshot_diff.py").write_text("", encoding="utf-8")
    (base / "scripts/copilot_risk_snapshot_diff.py").write_text("", encoding="utf-8")
    (base / "config/judge_autopilot.json").write_text("{}", encoding="utf-8")
    git_path = shutil.which("git")
    subprocess.run([git_path, "init"], cwd=base, check=True, capture_output=True)  # noqa: S603
    subprocess.run([git_path, "config", "user.email", "test@test"], cwd=base, check=True)  # noqa: S603
    subprocess.run([git_path, "config", "user.name", "Test"], cwd=base, check=True)  # noqa: S603
    subprocess.run([git_path, "add", "."], cwd=base, check=True)  # noqa: S603
    subprocess.run([git_path, "commit", "-m", "initial"], cwd=base, check=True, capture_output=True)  # noqa: S603

    candidate.mkdir(parents=True)
    (candidate / "src/app/services/judge").mkdir(parents=True)
    (candidate / "src/app/services/judge/plugins").mkdir(parents=True)
    (candidate / "scripts").mkdir(parents=True)
    (candidate / "config").mkdir(parents=True)
    (candidate / "src/app/services/method_reclass_rules.py").write_text(
        'RULE_VERSION = "r15"\n', encoding="utf-8"
    )
    (candidate / "src/app/services/judge/evaluate.py").write_text("# evaluate\n", encoding="utf-8")
    (candidate / "scripts/eval_method_reclass_rules.py").write_text("", encoding="utf-8")
    (candidate / "scripts/judge_snapshot_diff.py").write_text("", encoding="utf-8")
    (candidate / "scripts/copilot_risk_snapshot_diff.py").write_text("", encoding="utf-8")
    (candidate / "config/judge_autopilot.json").write_text("{}", encoding="utf-8")
    subprocess.run([git_path, "init"], cwd=candidate, check=True, capture_output=True)  # noqa: S603
    subprocess.run([git_path, "config", "user.email", "test@test"], cwd=candidate, check=True)  # noqa: S603
    subprocess.run([git_path, "config", "user.name", "Test"], cwd=candidate, check=True)  # noqa: S603
    subprocess.run([git_path, "add", "."], cwd=candidate, check=True)  # noqa: S603
    subprocess.run(  # noqa: S603
        [git_path, "commit", "-m", "initial"],
        cwd=candidate,
        check=True,
        capture_output=True,
    )

    gold.parent.mkdir(parents=True)
    gold.write_text(
        json.dumps(
            [
                {
                    "code": "R",
                    "bid_no": f"R{index}",
                    "ord": "1",
                    "verdict": "qualification",
                    "source": "human",
                }
                for index in range(5)
            ]
        ),
        encoding="utf-8",
    )
    (gold.parent / "texts").mkdir()
    expect.write_text("R1\n", encoding="utf-8")

    artifacts = tmp_path / "artifacts"
    audit = tmp_path / "audit.log"
    monkeypatch.setattr(module, "ARTIFACT_DIR", artifacts)
    monkeypatch.setattr(module, "AUDIT_LOG_PATH", audit)
    import subprocess

    original_run = subprocess.run

    def fake_run(command: list[str], **kwargs: Any) -> Any:
        import subprocess as sp

        if command[0] == "uv":
            script = command[3]
            if script.endswith("eval_method_reclass_rules.py"):
                out = Path(command[command.index("--out") + 1])
                payload = {
                    "counts": {"records": 5, "dev": 3, "holdout": 2},
                    "splits": {
                        "all": {
                            "records": 5,
                            "confusion": {
                                "positive": {"positive": 3, "negative": 0, "hold": 0},
                                "negative": {"positive": 0, "negative": 2, "hold": 0},
                                "hold": {"positive": 0, "negative": 0, "hold": 0},
                            },
                        }
                    },
                    "errors": [],
                }
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_text(json.dumps(payload), encoding="utf-8")
                return sp.CompletedProcess(command, 0, stdout="ok", stderr="")
            if script.endswith("judge_snapshot_diff.py") and "dump" in command:
                output = Path(command[command.index("--output") + 1])
                output.parent.mkdir(parents=True, exist_ok=True)
                output.write_text("snapshot", encoding="utf-8")
                return sp.CompletedProcess(command, 0, stdout="ok", stderr="")
            if script.endswith("judge_snapshot_diff.py"):
                payload = {
                    "counts": {"changed_notices": 0},
                    "changed_notices": [],
                    "expect": {
                        "matched": True,
                        "expected_count": 1,
                        "changed_count": 0,
                        "missing": [],
                        "unexpected": [],
                    },
                }
                return sp.CompletedProcess(command, 0, stdout=json.dumps(payload), stderr="")
        return original_run(command, **kwargs)

    monkeypatch.setattr(module.subprocess, "run", fake_run)

    code = _run_cli(
        [
            "--domain",
            "method_reclass",
            "--base-repo",
            str(base),
            "--candidate-repo",
            str(candidate),
            "--expect",
            str(expect),
            "--gold",
            str(gold),
            "--work-dir",
            str(tmp_path / "work"),
        ]
    )
    assert code == 1
    evidence = json.loads((artifacts / "method_reclass_r15.json").read_text(encoding="utf-8"))
    assert evidence["result"] == "rejected"
    assert "base_not_found" in evidence["rejection_reasons"]


def test_no_change_is_rejected(tmp_path: Path, monkeypatch: Any) -> None:
    """기준과 후보가 동일하면 no_change로 기각된다."""
    import scripts.judge_promote as module

    base, candidate, gold, expect = _setup_base_and_candidate(tmp_path)

    # 후보에서 아무 변경도 하지 않음 (base와 동일)
    artifacts = tmp_path / "artifacts"
    audit = tmp_path / "audit.log"
    monkeypatch.setattr(module, "ARTIFACT_DIR", artifacts)
    monkeypatch.setattr(module, "AUDIT_LOG_PATH", audit)

    code = _run_cli(
        [
            "--domain",
            "method_reclass",
            "--base-repo",
            str(base),
            "--candidate-repo",
            str(candidate),
            "--expect",
            str(expect),
            "--gold",
            str(gold),
            "--work-dir",
            str(tmp_path / "work"),
        ]
    )
    assert code == 1
    evidence = json.loads((artifacts / "method_reclass_r14.json").read_text(encoding="utf-8"))
    assert evidence["result"] == "rejected"
    assert "no_change" in evidence["rejection_reasons"]


def test_allowlisted_rules_change_passes(tmp_path: Path, monkeypatch: Any) -> None:
    """규칙 표(allowlisted)만 변경하면 사전 검증을 통과한다."""
    import scripts.judge_promote as module

    base, candidate, gold, expect = _setup_base_and_candidate(tmp_path)

    # 후보에서 허용된 규칙 파일만 변경
    (candidate / "src/app/services/method_reclass_rules.py").write_text(
        'RULE_VERSION = "r15"\n', encoding="utf-8"
    )
    _git_commit(candidate, "update rules")

    artifacts = tmp_path / "artifacts"
    audit = tmp_path / "audit.log"
    monkeypatch.setattr(module, "ARTIFACT_DIR", artifacts)
    monkeypatch.setattr(module, "AUDIT_LOG_PATH", audit)
    import subprocess

    original_run = subprocess.run

    def fake_run(command: list[str], **kwargs: Any) -> Any:
        if command[0] == "uv":
            script = command[3]
            if script.endswith("eval_method_reclass_rules.py"):
                out = Path(command[command.index("--out") + 1])
                payload = {
                    "counts": {"records": 5, "dev": 3, "holdout": 2},
                    "splits": {
                        "all": {
                            "records": 5,
                            "confusion": {
                                "positive": {"positive": 3, "negative": 0, "hold": 0},
                                "negative": {"positive": 0, "negative": 2, "hold": 0},
                                "hold": {"positive": 0, "negative": 0, "hold": 0},
                            },
                        }
                    },
                    "errors": [],
                }
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_text(json.dumps(payload), encoding="utf-8")
                return subprocess.CompletedProcess(command, 0, stdout="ok", stderr="")
            if script.endswith("judge_snapshot_diff.py") and "dump" in command:
                output = Path(command[command.index("--output") + 1])
                output.parent.mkdir(parents=True, exist_ok=True)
                output.write_text("snapshot", encoding="utf-8")
                return subprocess.CompletedProcess(command, 0, stdout="ok", stderr="")
            if script.endswith("judge_snapshot_diff.py"):
                payload = {
                    "counts": {"changed_notices": 0},
                    "changed_notices": [],
                    "expect": {
                        "matched": True,
                        "expected_count": 1,
                        "changed_count": 0,
                        "missing": [],
                        "unexpected": [],
                    },
                }
                return subprocess.CompletedProcess(
                    command, 0, stdout=json.dumps(payload), stderr=""
                )
        return original_run(command, **kwargs)

    monkeypatch.setattr(module.subprocess, "run", fake_run)

    code = _run_cli(
        [
            "--domain",
            "method_reclass",
            "--base-repo",
            str(base),
            "--candidate-repo",
            str(candidate),
            "--expect",
            str(expect),
            "--gold",
            str(gold),
            "--work-dir",
            str(tmp_path / "work"),
        ]
    )
    evidence = json.loads((artifacts / "method_reclass_r15.json").read_text(encoding="utf-8"))
    assert code == 0
    assert evidence["result"] == "promoted"


def _patch_gate_scripts(monkeypatch: Any) -> None:
    """uv 로 실행하는 게이트 스크립트만 가짜 결과로 바꾸고 git 은 실제로 실행합니다."""
    import subprocess

    import scripts.judge_promote as module

    original_run = subprocess.run

    def fake_run(command: list[str], **kwargs: Any) -> Any:
        if command[0] != "uv":
            return original_run(command, **kwargs)
        script = command[3]
        if script.endswith("eval_method_reclass_rules.py"):
            out = Path(command[command.index("--out") + 1])
            payload = {
                "counts": {"records": 5, "dev": 3, "holdout": 2},
                "splits": {
                    "all": {
                        "records": 5,
                        "confusion": {
                            "positive": {"positive": 3, "negative": 0, "hold": 0},
                            "negative": {"positive": 0, "negative": 2, "hold": 0},
                            "hold": {"positive": 0, "negative": 0, "hold": 0},
                        },
                    }
                },
                "errors": [],
            }
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(json.dumps(payload), encoding="utf-8")
            return subprocess.CompletedProcess(command, 0, stdout="ok", stderr="")
        if script.endswith("judge_snapshot_diff.py") and "dump" in command:
            output = Path(command[command.index("--output") + 1])
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text("snapshot", encoding="utf-8")
            return subprocess.CompletedProcess(command, 0, stdout="ok", stderr="")
        if script.endswith("judge_snapshot_diff.py"):
            payload = {
                "counts": {"changed_notices": 0},
                "changed_notices": [],
                "expect": {
                    "matched": True,
                    "expected_count": 1,
                    "changed_count": 0,
                    "missing": [],
                    "unexpected": [],
                },
            }
            return subprocess.CompletedProcess(command, 0, stdout=json.dumps(payload), stderr="")
        raise AssertionError(command)

    monkeypatch.setattr(module.subprocess, "run", fake_run)


def test_protected_script_content_change_is_rejected(tmp_path: Path, monkeypatch: Any) -> None:
    """보호 스크립트를 삭제하지 않고 내용만 수정해도 protected_changed 로 기각된다."""
    import scripts.judge_promote as module

    base, candidate, gold, expect = _setup_base_and_candidate(tmp_path)

    (candidate / "src/app/services/method_reclass_rules.py").write_text(
        'RULE_VERSION = "r15"\n', encoding="utf-8"
    )
    (candidate / "scripts/eval_method_reclass_rules.py").write_text(
        "# 보호 스크립트 내용 수정\n", encoding="utf-8"
    )
    _git_commit(candidate, "modify protected script")

    artifacts = tmp_path / "artifacts"
    audit = tmp_path / "audit.log"
    monkeypatch.setattr(module, "ARTIFACT_DIR", artifacts)
    monkeypatch.setattr(module, "AUDIT_LOG_PATH", audit)
    _patch_gate_scripts(monkeypatch)

    code = _run_cli(
        [
            "--domain",
            "method_reclass",
            "--base-repo",
            str(base),
            "--candidate-repo",
            str(candidate),
            "--expect",
            str(expect),
            "--gold",
            str(gold),
            "--work-dir",
            str(tmp_path / "work"),
        ]
    )

    assert code == 1
    evidence = json.loads((artifacts / "method_reclass_r15.json").read_text(encoding="utf-8"))
    assert evidence["result"] == "rejected"
    assert "protected_changed" in evidence["rejection_reasons"]


def test_added_file_under_src_api_is_rejected(tmp_path: Path, monkeypatch: Any) -> None:
    """허용 목록 밖 신규 파일(src/app/api) 추가는 disallowed_change 로 기각된다."""
    import scripts.judge_promote as module

    base, candidate, gold, expect = _setup_base_and_candidate(tmp_path)

    (candidate / "src/app/services/method_reclass_rules.py").write_text(
        'RULE_VERSION = "r15"\n', encoding="utf-8"
    )
    api_dir = candidate / "src/app/api"
    api_dir.mkdir(parents=True, exist_ok=True)
    (api_dir / "new_endpoint.py").write_text("# 신규 엔드포인트\n", encoding="utf-8")
    _git_commit(candidate, "add api endpoint")

    artifacts = tmp_path / "artifacts"
    audit = tmp_path / "audit.log"
    monkeypatch.setattr(module, "ARTIFACT_DIR", artifacts)
    monkeypatch.setattr(module, "AUDIT_LOG_PATH", audit)
    _patch_gate_scripts(monkeypatch)

    code = _run_cli(
        [
            "--domain",
            "method_reclass",
            "--base-repo",
            str(base),
            "--candidate-repo",
            str(candidate),
            "--expect",
            str(expect),
            "--gold",
            str(gold),
            "--work-dir",
            str(tmp_path / "work"),
        ]
    )

    assert code == 1
    evidence = json.loads((artifacts / "method_reclass_r15.json").read_text(encoding="utf-8"))
    assert evidence["result"] == "rejected"
    assert "disallowed_change" in evidence["rejection_reasons"]


# === 회귀 시험: 오답 항목 필수 필드(engine_label 포함) 누락·빈 값·타입 불일치 거부 ===


def test_missing_engine_label_in_gold_comparison_is_rejected(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """후보 오답 항목에 engine_label 이 없으면 조용히 건너뛰지 않고 기각한다.

    기준 코드에서는 해당 항목이 건너뛰어져 actual 이 expected 로 대체되고,
    기준·후보 오답 수가 같아 혼동표 게이트도 통과해 promoted 가 된다.
    """
    import scripts.judge_promote as module

    base, candidate, gold, expect = _inputs(tmp_path)
    _fake_process(
        monkeypatch,
        candidate_errors=1,
        base_errors=1,
        drop_engine_label=True,
    )
    monkeypatch.setattr(module, "ARTIFACT_DIR", tmp_path / "artifacts")
    monkeypatch.setattr(module, "AUDIT_LOG_PATH", tmp_path / "audit.log")

    code = _run_cli(
        [
            "--domain",
            "method_reclass",
            "--base-repo",
            str(base),
            "--candidate-repo",
            str(candidate),
            "--expect",
            str(expect),
            "--gold",
            str(gold),
            "--work-dir",
            str(tmp_path / "work"),
        ]
    )

    assert code != 0
    evidence = json.loads(
        (tmp_path / "artifacts" / "method_reclass_r15.json").read_text(encoding="utf-8")
    )
    assert evidence["result"] == "rejected"
    assert evidence["result"] != "promoted"
    assert evidence["rejection_reasons"]


def test_eval_report_error_entry_without_engine_label_is_rejected(tmp_path: Path) -> None:
    """평가 결과 오답 항목의 engine_label 이 없으면 evaluate 가 기각한다."""
    from src.app.services.judge.evaluate import PromotionRequest, evaluate

    gold_cases = [
        {"code": "R", "bid_no": "R0", "ord": "1", "verdict": "positive"},
        {"code": "R", "bid_no": "R1", "ord": "1", "verdict": "negative"},
    ]
    gold = tmp_path / "gold.json"
    gold.write_text(json.dumps(gold_cases), encoding="utf-8")
    comparison = tmp_path / "comparison.json"
    comparison.write_text(
        json.dumps(
            {
                "cases": [
                    {"key": "R|R0|1", "expected": "qualification", "actual": "qualification"},
                    {
                        "key": "R|R1|1",
                        "expected": "not_qualification",
                        "actual": "not_qualification",
                    },
                ]
            }
        ),
        encoding="utf-8",
    )
    confusion = {
        "positive": {"positive": 0, "negative": 1, "hold": 0},
        "negative": {"positive": 0, "negative": 1, "hold": 0},
        "hold": {"positive": 0, "negative": 0, "hold": 0},
    }
    eval_report = tmp_path / "eval.json"
    eval_report.write_text(
        json.dumps(
            {
                "counts": {"records": 2, "dev": 2, "holdout": 0},
                "splits": {"all": {"records": 2, "confusion": confusion}},
                "errors": [{"code": "R", "bid_no": "R0", "ord": "1", "gold_label": "positive"}],
            }
        ),
        encoding="utf-8",
    )
    baseline = tmp_path / "baseline.tsv"
    baseline.write_text("bid_ntce_no\tverdict\n", encoding="utf-8")
    snapshot = tmp_path / "diff.json"
    snapshot.write_text(json.dumps({"expect": {"missing": [], "unexpected": []}}), encoding="utf-8")

    evidence = evaluate(
        PromotionRequest(
            domain="method_reclass",
            rule_version="r15",
            base_version="r14",
            branch="b",
            commit="c",
            baseline_snapshot=baseline,
            gold_paths=(gold,),
            gold_comparison_paths=(comparison,),
            eval_report_paths=((eval_report, eval_report),),
            snapshot_diff=snapshot,
        )
    )

    assert evidence["result"] == "rejected"
    assert "malformed_eval" in evidence["rejection_reasons"]


def _gold_payload(verdict: str = "qualification") -> str:
    """골드 파일 본문을 만듭니다."""
    return json.dumps(
        [
            {
                "code": "R",
                "bid_no": f"R{index}",
                "ord": "1",
                "verdict": verdict,
                "source": "human",
            }
            for index in range(5)
        ]
    )


def _patch_artifact_paths(monkeypatch: Any, tmp_path: Path) -> Path:
    """산출물·감사 로그 경로를 임시 디렉터리로 돌립니다."""
    import scripts.judge_promote as module

    monkeypatch.setattr(module, "ARTIFACT_DIR", tmp_path / "artifacts")
    monkeypatch.setattr(module, "AUDIT_LOG_PATH", tmp_path / "audit.log")
    return tmp_path / "artifacts"


def _run_method_cli(base: Path, candidate: Path, gold: Path, expect: Path, tmp_path: Path) -> int:
    return _run_cli(
        [
            "--domain",
            "method_reclass",
            "--base-repo",
            str(base),
            "--candidate-repo",
            str(candidate),
            "--expect",
            str(expect),
            "--gold",
            str(gold),
            "--work-dir",
            str(tmp_path / "work"),
        ]
    )


def test_gold_inside_candidate_repo_is_rejected(tmp_path: Path, monkeypatch: Any) -> None:
    """후보 체크아웃 안의 골드를 --gold 로 넘기면 gold_outside_base 로 기각된다."""
    base, candidate, _gold, expect = _setup_base_and_candidate(tmp_path)
    candidate_gold = candidate / "data/judge_expect/raw_results.json"
    candidate_gold.write_text(_gold_payload("negative"), encoding="utf-8")
    artifacts = _patch_artifact_paths(monkeypatch, tmp_path)

    code = _run_method_cli(base, candidate, candidate_gold, expect, tmp_path)

    evidence = json.loads((artifacts / "method_reclass_r14.json").read_text(encoding="utf-8"))
    assert code == 1
    assert evidence["result"] == "rejected"
    assert evidence["rejection_reasons"] == ["gold_outside_base"]


def test_gold_symlink_to_candidate_repo_is_rejected(tmp_path: Path, monkeypatch: Any) -> None:
    """후보 저장소를 가리키는 심볼릭 링크를 --gold 로 넘기면 gold_outside_base 로 기각된다."""
    base, candidate, _gold, expect = _setup_base_and_candidate(tmp_path)
    candidate_gold = candidate / "data/judge_expect/raw_results.json"
    candidate_gold.write_text(_gold_payload("negative"), encoding="utf-8")
    link = tmp_path / "gold_link.json"
    link.symlink_to(candidate_gold)
    artifacts = _patch_artifact_paths(monkeypatch, tmp_path)

    code = _run_method_cli(base, candidate, link, expect, tmp_path)

    evidence = json.loads((artifacts / "method_reclass_r14.json").read_text(encoding="utf-8"))
    assert code == 1
    assert evidence["result"] == "rejected"
    assert evidence["rejection_reasons"] == ["gold_outside_base"]


def test_gold_outside_base_repo_is_rejected(tmp_path: Path, monkeypatch: Any) -> None:
    """기준 저장소 밖의 골드를 --gold 로 넘기면 gold_outside_base 로 기각된다."""
    base, candidate, _gold, expect = _setup_base_and_candidate(tmp_path)
    outside_gold = tmp_path / "outside" / "raw_results.json"
    outside_gold.parent.mkdir(parents=True)
    outside_gold.write_text(_gold_payload(), encoding="utf-8")
    (outside_gold.parent / "texts").mkdir()
    artifacts = _patch_artifact_paths(monkeypatch, tmp_path)

    code = _run_method_cli(base, candidate, outside_gold, expect, tmp_path)

    evidence = json.loads((artifacts / "method_reclass_r14.json").read_text(encoding="utf-8"))
    assert code == 1
    assert evidence["result"] == "rejected"
    assert evidence["rejection_reasons"] == ["gold_outside_base"]


def test_candidate_gold_path_change_is_rejected(tmp_path: Path, monkeypatch: Any) -> None:
    """후보가 기준 저장소 기준 골드 상대 경로를 바꾸면 protected_changed 로 기각된다."""
    base, candidate, gold, expect = _setup_base_and_candidate(tmp_path)
    (candidate / "data/judge_expect/raw_results.json").write_text(
        _gold_payload("negative"), encoding="utf-8"
    )
    _git_commit(candidate, "change gold")
    artifacts = _patch_artifact_paths(monkeypatch, tmp_path)

    code = _run_method_cli(base, candidate, gold, expect, tmp_path)

    evidence = json.loads((artifacts / "method_reclass_r14.json").read_text(encoding="utf-8"))
    assert code == 1
    assert evidence["result"] == "rejected"
    assert "protected_changed" in evidence["rejection_reasons"]


def test_candidate_gold_texts_change_is_rejected(tmp_path: Path, monkeypatch: Any) -> None:
    """후보가 골드 texts 디렉터리 하위 파일을 바꾸면 protected_changed 로 기각된다."""
    base, candidate, gold, expect = _setup_base_and_candidate(tmp_path)
    (candidate / "data/judge_expect/texts/notice_1.txt").write_text("tampered", encoding="utf-8")
    _git_commit(candidate, "change gold texts")
    artifacts = _patch_artifact_paths(monkeypatch, tmp_path)

    code = _run_method_cli(base, candidate, gold, expect, tmp_path)

    evidence = json.loads((artifacts / "method_reclass_r14.json").read_text(encoding="utf-8"))
    assert code == 1
    assert evidence["result"] == "rejected"
    assert "protected_changed" in evidence["rejection_reasons"]


def test_every_domain_rule_source_is_allowlisted() -> None:
    from scripts import judge_promote

    for domain, rule_source in judge_promote.RULE_SOURCES.items():
        assert judge_promote._is_allowlisted(rule_source), domain
