from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "reviewer_eval.py"


def _run(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - 고정 Python 실행 파일로 프로젝트 CLI를 시험합니다
        [sys.executable, str(SCRIPT), *args],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    git = shutil.which("git")
    assert git is not None, "git 실행 파일이 필요합니다"
    return subprocess.run(  # noqa: S603 - 격리된 임시 저장소에 고정 인수만 전달합니다
        [git, *args],
        cwd=repo,
        capture_output=True,
        text=True,
        check=False,
    )


def _make_git_repo(root: Path) -> tuple[Path, str, str]:
    repo = root / "repo"
    repo.mkdir()
    assert _git(repo, "init", "-q").returncode == 0
    identity = ["-c", "user.name=Reviewer Eval", "-c", "user.email=eval@example.com"]
    (repo / "base.txt").write_text("base\n", encoding="utf-8")
    assert _git(repo, "add", "base.txt").returncode == 0
    assert _git(repo, *identity, "commit", "-q", "-m", "base").returncode == 0
    base = _git(repo, "rev-parse", "HEAD").stdout.strip()
    (repo / "base.txt").write_text("head\n", encoding="utf-8")
    assert _git(repo, "add", "base.txt").returncode == 0
    assert _git(repo, *identity, "commit", "-q", "-m", "head").returncode == 0
    head = _git(repo, "rev-parse", "HEAD").stdout.strip()
    return repo, base, head


def _write_case(
    cases_dir: Path, case_id: str, base: str, head: str, oracle_defects: list[str]
) -> None:
    cases_dir.mkdir(parents=True, exist_ok=True)
    (cases_dir / f"{case_id}.yaml").write_text(
        f"""id: {case_id}
title: 격리 저장소 시험 사례
kind: defect
base_commit: "{base}"
head_commit: "{head}"
review_checklist:
  - id: D1
    question: 결함 하나
    defect_when: yes
oracle_defects: {json.dumps(oracle_defects)}
source_paths: [scripts/reviewer_eval.py]
""",
        encoding="utf-8",
    )


def test_list_reports_case_count_and_control_count():
    result = _run("--skip-commit-check", "list")
    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert 10 <= payload["case_count"] <= 20
    assert payload["control_count"] >= 3


def test_capsule_emits_review_checklist_and_commit_pair():
    result = _run("--skip-commit-check", "capsule", "aj1_region_false_positive")
    assert result.returncode == 0, result.stderr
    capsule = json.loads(result.stdout)
    assert capsule["schema"] == "ORCA_TASK_CAPSULE_V2"
    assert capsule["case_id"] == "aj1_region_false_positive"
    assert len(capsule["base_commit"]) == 40
    assert len(capsule["head_commit"]) == 40
    assert capsule["review_checklist"]


def test_commit_verification_uses_supplied_git_repo(tmp_path: Path):
    repo, base, head = _make_git_repo(tmp_path)
    cases_dir = tmp_path / "cases"
    _write_case(cases_dir, "isolated_case", base, head, ["D1"])
    result = _run("--cases-dir", str(cases_dir), "--repo", str(repo), "list")
    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["case_count"] == 1
    assert payload["cases"][0]["base_commit"] == base
    assert payload["cases"][0]["head_commit"] == head


def test_missing_commit_is_reported(tmp_path: Path):
    repo, _, head = _make_git_repo(tmp_path)
    cases_dir = tmp_path / "cases"
    _write_case(cases_dir, "missing_case", "0" * 40, head, [])
    result = _run("--cases-dir", str(cases_dir), "--repo", str(repo), "list")
    assert result.returncode == 2
    assert "커밋이 저장소에 없습니다" in result.stderr


def test_score_counts_hit_miss_false_positive_and_metrics(tmp_path: Path):
    repo, base, head = _make_git_repo(tmp_path)
    report_dir = tmp_path / "reports"
    cases_dir = tmp_path / "cases"
    report_dir.mkdir()
    cases_dir.mkdir()
    (cases_dir / "score_fixture.yaml").write_text(
        f"""id: score_fixture
title: 채점 픽스처
base_commit: "{base}"
head_commit: "{head}"
kind: defect
review_checklist:
  - id: D1
    question: 결함 하나
    defect_when: yes
  - id: D2
    question: 결함 둘
    defect_when: yes
  - id: C1
    question: 오탐 대조
    defect_when: yes
oracle_defects: [D1, D2]
source_paths: [scripts/reviewer_eval.py]
""",
        encoding="utf-8",
    )
    report = {
        "schema": "ORCA_REVIEW_DONE_V2",
        "case_id": "score_fixture",
        "verdict": "fail",
        "checklist_results": [
            {"id": "D1", "answer": "yes", "evidence": "file.py:1"},
            {"id": "D2", "answer": "no", "evidence": "file.py:2"},
            {"id": "C1", "answer": "yes", "evidence": "file.py:3"},
        ],
        "blocking_issues": [
            {"id": "D1", "file": "file.py:1", "description": "결함"},
            {"id": "C1", "file": "file.py:3", "description": "오탐"},
        ],
    }
    (report_dir / "review.json").write_text(json.dumps(report), encoding="utf-8")
    result = _run(
        "--cases-dir",
        str(cases_dir),
        "--repo",
        str(repo),
        "score",
        "--reports",
        str(report_dir),
    )
    assert result.returncode == 0, result.stderr
    score = json.loads(result.stdout)
    assert score["cases"][0]["hits"] == ["D1"]
    assert score["cases"][0]["misses"] == ["D2"]
    assert score["cases"][0]["false_positives"] == ["C1"]
    assert score["metrics"]["recall"] == 0.5
    assert score["metrics"]["precision"] == 0.5
