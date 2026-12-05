"""판정 엔진 무인 승격 CLI 시험(2026-12-05).

실제 DB, 네트워크, 하위 프로세스는 사용하지 않고 임시 체크아웃과 가짜 실행 결과만으로
승격·기각·실행 오류 경로를 확인한다.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any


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


def _fake_process(monkeypatch: Any, *, candidate_errors: int = 0, unexpected: int = 0) -> None:
    import scripts.judge_promote as module

    def fake_run(command: list[str], **kwargs: Any) -> Any:
        import subprocess

        if command[0] == "git":
            if command[1:3] == ["rev-parse", "--abbrev-ref"]:
                return subprocess.CompletedProcess(command, 0, stdout="candidate\n", stderr="")
            if command[1:3] == ["rev-parse", "HEAD"]:
                return subprocess.CompletedProcess(command, 0, stdout="abc123\n", stderr="")
            if command[-1].endswith("^{tree}"):
                return subprocess.CompletedProcess(command, 0, stdout="tree123\n", stderr="")
            if command[1:3] == ["status", "--porcelain"]:
                return subprocess.CompletedProcess(command, 0, stdout="", stderr="")
            raise AssertionError(command)

        script = command[3]
        if script.endswith("eval_method_reclass_rules.py"):
            out = Path(command[command.index("--out") + 1])
            errors = [
                {
                    "code": "c",
                    "bid_no": f"candidate-{index}",
                    "ord": "1",
                    "gold_label": "positive",
                    "engine_label": "negative",
                }
                for index in range(candidate_errors if "candidate" in out.name else 0)
            ]
            payload = {
                "splits": {
                    "all": {
                        "confusion": {
                            "positive": {"positive": 3, "negative": 0, "hold": 0},
                            "negative": {"positive": 0, "negative": 2, "hold": 0},
                            "hold": {"positive": 0, "negative": 0, "hold": 0},
                        }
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
            payload = {
                "expect": {
                    "unexpected": ["R1"] if unexpected else [],
                    "missing": [],
                }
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
                "expect": {
                    "unintended": [],
                    "unintended_count": 0,
                }
            }
            return subprocess.CompletedProcess(command, 0, stdout=json.dumps(payload), stderr="")
        raise AssertionError(command)

    monkeypatch.setattr(module.subprocess, "run", fake_run)


def _inputs(tmp_path: Path) -> tuple[Path, Path, Path, Path]:
    base = _repo(tmp_path, "r14")
    candidate = _repo(tmp_path, "r15")
    gold = tmp_path / "gold" / "raw_results.json"
    gold.parent.mkdir(parents=True, exist_ok=True)
    gold.write_text("[]", encoding="utf-8")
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


def test_force_argument_is_rejected(tmp_path: Path) -> None:
    import pytest

    with pytest.raises(SystemExit) as exc:
        _run_cli(["--force"])

    assert exc.value.code == 2
