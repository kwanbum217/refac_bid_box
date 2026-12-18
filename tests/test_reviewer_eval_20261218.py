from __future__ import annotations

import json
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


def test_list_reports_case_count_and_control_count():
    result = _run("list")
    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["case_count"] >= 10
    assert payload["control_count"] >= 3


def test_capsule_emits_review_checklist_and_commit_pair():
    result = _run("capsule", "aj1_region_false_positive")
    assert result.returncode == 0, result.stderr
    capsule = json.loads(result.stdout)
    assert capsule["schema"] == "ORCA_TASK_CAPSULE_V2"
    assert capsule["case_id"] == "aj1_region_false_positive"
    assert capsule["base_commit"]
    assert capsule["head_commit"]
    assert capsule["review_checklist"]


def test_score_counts_hit_miss_false_positive_and_metrics(tmp_path: Path):
    report_dir = tmp_path / "reports"
    cases_dir = tmp_path / "cases"
    report_dir.mkdir()
    cases_dir.mkdir()
    (cases_dir / "score_fixture.yaml").write_text(
        """id: score_fixture
title: 채점 픽스처
base_commit: 45d496f1ede644ed7fe7874d5b89e01f8d244c84
head_commit: 45d496f1ede644ed7fe7874d5b89e01f8d244c84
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
    result = _run("--cases-dir", str(cases_dir), "score", "--reports", str(report_dir))
    assert result.returncode == 0, result.stderr
    score = json.loads(result.stdout)
    assert score["cases"][0]["hits"] == ["D1"]
    assert score["cases"][0]["misses"] == ["D2"]
    assert score["cases"][0]["false_positives"] == ["C1"]
    assert score["metrics"]["recall"] == 0.5
    assert score["metrics"]["precision"] == 0.5
