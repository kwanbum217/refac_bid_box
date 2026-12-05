"""판정 규칙 버전 승격 증거 pre-merge 게이트 시험(2026-12-05).

임시 Git 저장소에서 MERGE_HEAD 상태를 재현해 버전 변경이 없을 때의 무동작,
승격 증거 누락·거부·오염·기준 버전 불일치 차단, 정상 증거 통과를 확인합니다.
운영 저장소와 운영 데이터는 변경하지 않습니다.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

SCRIPT = Path(__file__).parents[1] / "scripts" / "premerge_judge_promotion_gate.py"
METHOD_RULE = "src/app/services/method_reclass_rules.py"
RISK_RULE = "src/app/services/copilot/risk_scan.py"


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(  # noqa: S603 - 테스트가 고정된 git 인자를 호출합니다
        ["git", *args],  # noqa: S607 - 테스트용 Git 실행 파일입니다
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()


def _write_rule(repo: Path, relative: str, version: str) -> None:
    path = repo / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f'RULE_VERSION = "{version}"\n', encoding="utf-8")


def _init_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "Gate Test")
    _git(repo, "config", "user.email", "gate@example.com")
    _write_rule(repo, METHOD_RULE, "v1")
    _write_rule(repo, RISK_RULE, "r1")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "기준선")
    return repo


def _evidence(
    repo: Path,
    *,
    domain: str = "method_reclass",
    rule_version: str = "v2",
    base_version: str = "v1",
    result: str = "promoted",
    commit: str,
) -> dict[str, Any]:
    return {
        "schema": "JUDGE_PROMOTION_EVIDENCE_V1",
        "candidate_tree": _git(repo, "rev-parse", f"{commit}^{{tree}}"),
        "version": "1.0.0",
        "domain": domain,
        "rule_version": rule_version,
        "base_version": base_version,
        "branch": "feature",
        "commit": commit,
        "baseline_snapshot_hash": "0" * 64,
        "gold_files": [],
        "checks": [{"id": "synthetic", "result": "ok", "count": 0}],
        "result": result,
        "rejection_reasons": [] if result == "promoted" else ["synthetic"],
    }


def _write_evidence(repo: Path, payload: dict[str, Any]) -> Path:
    domain = str(payload["domain"])
    version = str(payload["rule_version"])
    path = repo / "artifacts" / "judge_promotion" / f"{domain}_{version}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


def _run_gate(repo: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - 테스트가 검증 대상 스크립트를 호출합니다
        [sys.executable, str(SCRIPT)],
        cwd=repo,
        check=False,
        capture_output=True,
        text=True,
    )


def _merge_feature(repo: Path, feature: str = "feature") -> None:
    _git(repo, "checkout", "main")
    _git(repo, "merge", "--no-ff", "--no-commit", feature)


def test_version_unchanged_skips_gate(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    _git(repo, "checkout", "-b", "feature")
    (repo / "README.txt").write_text("변경 없음\n", encoding="utf-8")
    _git(repo, "add", "README.txt")
    _git(repo, "commit", "-m", "무관한 변경")
    _merge_feature(repo)

    result = _run_gate(repo)

    assert result.returncode == 0, result.stderr
    assert "규칙 버전 변경이 없어" in result.stdout


def test_version_change_without_evidence_is_rejected(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    _git(repo, "checkout", "-b", "feature")
    _write_rule(repo, METHOD_RULE, "v2")
    _git(repo, "add", METHOD_RULE)
    _git(repo, "commit", "-m", "규칙 버전 변경")
    _merge_feature(repo)

    result = _run_gate(repo)

    assert result.returncode == 1
    assert "증거" in result.stderr


def test_rejected_evidence_is_rejected(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    _git(repo, "checkout", "-b", "feature")
    _write_rule(repo, METHOD_RULE, "v2")
    _git(repo, "add", METHOD_RULE)
    _git(repo, "commit", "-m", "규칙 버전 변경")
    candidate = _git(repo, "rev-parse", "HEAD")
    _write_evidence(repo, _evidence(repo, result="rejected", commit=candidate))
    _git(repo, "add", "artifacts/judge_promotion/method_reclass_v2.json")
    _git(repo, "commit", "-m", "거부 증거 기록")
    _merge_feature(repo)

    result = _run_gate(repo)

    assert result.returncode == 1
    assert "promoted" in result.stderr


def test_code_change_after_evidence_commit_is_rejected(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    _git(repo, "checkout", "-b", "feature")
    _write_rule(repo, METHOD_RULE, "v2")
    _git(repo, "add", METHOD_RULE)
    _git(repo, "commit", "-m", "규칙 버전 변경")
    candidate = _git(repo, "rev-parse", "HEAD")
    _write_evidence(repo, _evidence(repo, commit=candidate))
    _git(repo, "add", "artifacts/judge_promotion/method_reclass_v2.json")
    _git(repo, "commit", "-m", "승격 증거 기록")
    (repo / "src" / "changed_after_evidence.py").write_text("VALUE = 1\n", encoding="utf-8")
    _git(repo, "add", "src/changed_after_evidence.py")
    _git(repo, "commit", "-m", "증거 이후 코드 변경")
    _merge_feature(repo)

    result = _run_gate(repo)

    assert result.returncode == 1
    assert "평가 이후" in result.stderr


def test_valid_evidence_passes(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    _git(repo, "checkout", "-b", "feature")
    _write_rule(repo, METHOD_RULE, "v2")
    _git(repo, "add", METHOD_RULE)
    _git(repo, "commit", "-m", "규칙 버전 변경")
    candidate = _git(repo, "rev-parse", "HEAD")
    _write_evidence(repo, _evidence(repo, commit=candidate))
    _git(repo, "add", "artifacts/judge_promotion/method_reclass_v2.json")
    _git(repo, "commit", "-m", "승격 증거 기록")
    _merge_feature(repo)

    result = _run_gate(repo)

    assert result.returncode == 0, result.stderr
    assert "method_reclass" in result.stdout


def test_base_version_mismatch_is_rejected(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    _git(repo, "checkout", "-b", "feature")
    _write_rule(repo, METHOD_RULE, "v2")
    _git(repo, "add", METHOD_RULE)
    _git(repo, "commit", "-m", "규칙 버전 변경")
    candidate = _git(repo, "rev-parse", "HEAD")
    _write_evidence(repo, _evidence(repo, base_version="old", commit=candidate))
    _git(repo, "add", "artifacts/judge_promotion/method_reclass_v2.json")
    _git(repo, "commit", "-m", "승격 증거 기록")
    _merge_feature(repo)

    result = _run_gate(repo)

    assert result.returncode == 1
    assert "base_version" in result.stderr


def test_conflict_resolution_version_without_evidence_is_rejected(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    _git(repo, "checkout", "-b", "feature")
    (repo / "README.txt").write_text("병합 대상 변경\n", encoding="utf-8")
    _git(repo, "add", "README.txt")
    _git(repo, "commit", "-m", "병합 대상 변경")
    _merge_feature(repo)
    _write_rule(repo, METHOD_RULE, "v2")
    _git(repo, "add", METHOD_RULE)

    result = _run_gate(repo)

    assert result.returncode == 1
    assert "version_introduced_by_conflict_resolution" in result.stderr


def test_conflict_resolution_version_with_evidence_is_rejected(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    candidate = _git(repo, "rev-parse", "HEAD")
    _git(repo, "checkout", "-b", "feature")
    _write_evidence(repo, _evidence(repo, commit=candidate))
    (repo / "README.txt").write_text("병합 대상 변경\n", encoding="utf-8")
    _git(repo, "add", "artifacts", "README.txt")
    _git(repo, "commit", "-m", "승격 증거와 병합 대상 변경")
    _merge_feature(repo)
    _write_rule(repo, METHOD_RULE, "v2")
    _git(repo, "add", METHOD_RULE)

    result = _run_gate(repo)

    assert result.returncode == 1
    assert "version_introduced_by_conflict_resolution" in result.stderr


def test_merge_head_version_and_index_version_with_valid_evidence_passes(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    _git(repo, "checkout", "-b", "feature")
    _write_rule(repo, METHOD_RULE, "v2")
    _git(repo, "add", METHOD_RULE)
    _git(repo, "commit", "-m", "규칙 버전 변경")
    candidate = _git(repo, "rev-parse", "HEAD")
    _write_evidence(repo, _evidence(repo, commit=candidate))
    _git(repo, "add", "artifacts/judge_promotion/method_reclass_v2.json")
    _git(repo, "commit", "-m", "승격 증거 기록")
    _merge_feature(repo)

    result = _run_gate(repo)

    assert result.returncode == 0, result.stderr
    assert "method_reclass(v1->v2)" in result.stdout


def test_index_code_change_after_evidence_commit_is_rejected(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    _git(repo, "checkout", "-b", "feature")
    _write_rule(repo, METHOD_RULE, "v2")
    _git(repo, "add", METHOD_RULE)
    _git(repo, "commit", "-m", "규칙 버전 변경")
    candidate = _git(repo, "rev-parse", "HEAD")
    _write_evidence(repo, _evidence(repo, commit=candidate))
    _git(repo, "add", "artifacts/judge_promotion/method_reclass_v2.json")
    _git(repo, "commit", "-m", "승격 증거 기록")
    _merge_feature(repo)
    (repo / "src" / "changed_after_evidence.py").write_text("VALUE = 1\n", encoding="utf-8")
    _git(repo, "add", "src/changed_after_evidence.py")

    result = _run_gate(repo)

    assert result.returncode == 1
    assert "평가 이후" in result.stderr


def test_equivalent_rule_version_spelling_is_not_a_version_change(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    _git(repo, "checkout", "-b", "feature")
    rule_path = repo / METHOD_RULE
    rule_path.write_text("RULE_VERSION = 'v1'\n", encoding="utf-8")
    _git(repo, "add", METHOD_RULE)
    _git(repo, "commit", "-m", "규칙 버전 표기 변경")
    _merge_feature(repo)

    result = _run_gate(repo)

    assert result.returncode == 0, result.stderr
    assert "규칙 버전 변경이 없어" in result.stdout


def test_normal_commit_without_merge_head_skips_gate(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)

    result = _run_gate(repo)

    assert result.returncode == 0, result.stderr
    assert "MERGE_HEAD가 없어" in result.stdout


def test_risk_rule_uses_copilot_risk_evidence(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    _git(repo, "checkout", "-b", "feature")
    _write_rule(repo, RISK_RULE, "r2")
    _git(repo, "add", RISK_RULE)
    _git(repo, "commit", "-m", "위험 규칙 버전 변경")
    candidate = _git(repo, "rev-parse", "HEAD")
    _write_evidence(
        repo,
        _evidence(
            repo,
            domain="copilot_risk",
            rule_version="r2",
            base_version="r1",
            commit=candidate,
        ),
    )
    _git(repo, "add", "artifacts/judge_promotion/copilot_risk_r2.json")
    _git(repo, "commit", "-m", "위험 승격 증거 기록")
    _merge_feature(repo)

    result = _run_gate(repo)

    assert result.returncode == 0, result.stderr
    assert "copilot_risk" in result.stdout
