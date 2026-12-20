"""RAG 실사용 질문 회귀 명령(scripts/rag_regression.py)과 연결 게이트 시험.

기본 실행은 스택·Ollama 없이 스키마 검사와 dry-run 만 수행하고, 실측 모드는
질문 세트·모델 라벨·결과 JSON 경로를 인자로 받는다. 실측은 운영 스택이 필요하므로
여기서는 측정기를 대체한 가짜 실행기로 결과 스키마와 기준 대비 하락 판정만 고정한다.
새 스크립트 심볼은 시험 함수 안에서 import 해 기준 코드에서 수집 오류를내지 않는다.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = PROJECT_ROOT / "scripts" / "rag_regression.py"
DOC_PATH = PROJECT_ROOT / "docs" / "ops" / "rag_regression_command.md"
QUESTIONS = PROJECT_ROOT / "data" / "benchmarks" / "chat_user_questions_v1.json"


def _load_rag_regression() -> Any:
    assert SCRIPT_PATH.is_file(), "scripts/rag_regression.py 가 없습니다."
    if str(PROJECT_ROOT) not in sys.path:
        sys.path.insert(0, str(PROJECT_ROOT))
    from scripts import rag_regression

    return rag_regression


def _run_cli(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603
        [sys.executable, str(SCRIPT_PATH), *args],
        cwd=PROJECT_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )


def test_default_cli_runs_schema_and_dry_run_without_stack():
    result = _run_cli()

    assert result.returncode == 0, result.stderr[-600:]
    assert "dry-run" in result.stdout
    assert "선택 문항" in result.stdout


def test_missing_question_set_fails_default_run():
    result = _run_cli("--questions", "data/benchmarks/없는_질문세트.json")

    assert result.returncode != 0
    assert "찾지 못했습니다" in result.stderr


def test_invalid_question_set_schema_fails_dry_run(tmp_path: Path):
    rag = _load_rag_regression()
    broken = tmp_path / "broken_questions.json"
    broken.write_text(
        json.dumps({"split": "public", "items": [{"id": "broken", "category": "stats"}]}),
        encoding="utf-8",
    )

    assert rag.run_dry_run(broken) != 0


def test_measure_mode_requires_questions_model_label_and_out():
    missing_questions = _run_cli("--measure", "--model-label", "e2b", "--out", ".cache/x.json")
    missing_label = _run_cli("--measure", "--questions", str(QUESTIONS), "--out", ".cache/x.json")

    assert missing_questions.returncode != 0
    assert "--questions" in missing_questions.stderr
    assert missing_label.returncode != 0
    assert "--model-label" in missing_label.stderr


def test_result_schema_and_baseline_regression(tmp_path: Path):
    rag = _load_rag_regression()
    out_path = tmp_path / "rag_regression_result.json"
    calls: list[tuple[Path, Path]] = []

    def fake_measurer(question_path: Path, raw_result_path: Path, passed: int) -> int:
        calls.append((question_path, raw_result_path))
        raw_result_path.parent.mkdir(parents=True, exist_ok=True)
        raw_result_path.write_text(
            json.dumps(
                {
                    "schema": "CHAT_USER_QUESTIONS_MEASURE_V1",
                    "overall": {"passed": passed, "total": 56},
                }
            ),
            encoding="utf-8",
        )
        return 0

    first = rag.run_measurement(
        QUESTIONS,
        "gemma4:e2b",
        out_path,
        measurer=lambda q, r: fake_measurer(q, r, 50),
    )
    first_payload = json.loads(out_path.read_text(encoding="utf-8"))

    assert first == 0
    assert len(calls) == 1
    assert calls[0][0] == QUESTIONS
    assert first_payload["schema"] == rag.RESULT_SCHEMA
    assert first_payload["question_set"] == str(QUESTIONS)
    assert first_payload["model_label"] == "gemma4:e2b"
    assert first_payload["passed"] == 50
    assert first_payload["failed"] == 6
    assert first_payload["total"] == 56
    assert first_payload["baseline"] is None
    assert first_payload["regressed"] is False

    second = rag.run_measurement(
        QUESTIONS,
        "gemma4:e2b",
        out_path,
        measurer=lambda q, r: fake_measurer(q, r, 40),
    )
    second_payload = json.loads(out_path.read_text(encoding="utf-8"))

    assert second == rag.EXIT_REGRESSED
    assert second_payload["passed"] == 40
    assert second_payload["failed"] == 16
    assert second_payload["baseline"]["passed"] == 50
    assert second_payload["regressed"] is True


def test_baseline_file_argument_overrides_previous_result(tmp_path: Path):
    rag = _load_rag_regression()
    baseline_path = tmp_path / "baseline.json"
    out_path = tmp_path / "out.json"
    baseline_path.write_text(
        json.dumps(
            {
                "schema": rag.RESULT_SCHEMA,
                "question_set": str(QUESTIONS),
                "model_label": "gemma4:e2b",
                "passed": 55,
                "failed": 1,
                "total": 56,
                "pass_rate": 0.9821,
                "baseline": None,
                "regressed": False,
            }
        ),
        encoding="utf-8",
    )

    def fake_measurer(_question_path: Path, raw_result_path: Path) -> int:
        raw_result_path.write_text(
            json.dumps(
                {
                    "schema": "CHAT_USER_QUESTIONS_MEASURE_V1",
                    "overall": {"passed": 50, "total": 56},
                }
            ),
            encoding="utf-8",
        )
        return 0

    exit_code = rag.run_measurement(
        QUESTIONS,
        "gemma4:e2b",
        out_path,
        baseline_path=baseline_path,
        measurer=fake_measurer,
    )
    payload = json.loads(out_path.read_text(encoding="utf-8"))

    assert exit_code == rag.EXIT_REGRESSED
    assert payload["baseline"]["path"] == str(baseline_path)
    assert payload["baseline"]["passed"] == 55
    assert payload["regressed"] is True


def test_result_schema_matches_docs():
    rag = _load_rag_regression()
    assert DOC_PATH.is_file(), "docs/ops/rag_regression_command.md 가 없습니다."
    docs = DOC_PATH.read_text(encoding="utf-8")
    payload = rag.build_result_payload(
        question_path=QUESTIONS,
        model_label="gemma4:e2b",
        passed=56,
        failed=0,
        baseline=None,
    )

    assert payload["schema"] in docs
    for key in (
        "question_set",
        "model_label",
        "passed",
        "failed",
        "regressed",
        "baseline",
    ):
        assert key in payload
        assert key in docs


def test_makefile_exposes_rag_regression_target():
    makefile = (PROJECT_ROOT / "Makefile").read_text(encoding="utf-8")

    assert "\nrag-regression:" in f"\n{makefile}"
    assert ".PHONY:" in makefile
    phony_line = next(line for line in makefile.splitlines() if line.startswith(".PHONY:"))
    assert "rag-regression" in phony_line
    assert "scripts/rag_regression.py" in makefile


def test_makefile_check_all_wires_split_gate():
    makefile = (PROJECT_ROOT / "Makefile").read_text(encoding="utf-8")
    check_all_line = next(line for line in makefile.splitlines() if line.startswith("check-all:"))
    target_block = makefile.split("check-chat-gold-split:", 1)

    assert "check-chat-gold-split" in check_all_line
    assert len(target_block) == 2
    assert "scripts/check_chat_gold_measurer_split.py" in target_block[1][:300]


def test_split_gate_fails_when_gold_and_measurer_change_together():
    script = PROJECT_ROOT / "scripts" / "check_chat_gold_measurer_split.py"
    assert script.is_file()
    both = subprocess.run(  # noqa: S603
        [
            sys.executable,
            str(script),
            "scripts/measure_chat_user_questions.py",
            "data/benchmarks/chat_user_questions_v1.json",
        ],
        cwd=PROJECT_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    only_measurer = subprocess.run(  # noqa: S603
        [sys.executable, str(script), "scripts/measure_chat_user_questions.py"],
        cwd=PROJECT_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )

    assert both.returncode == 1
    assert only_measurer.returncode == 0


def test_ci_runs_only_offline_schema_dry_run_and_split_gate():
    workflow = (PROJECT_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")

    assert "scripts/check_chat_gold_measurer_split.py" in workflow
    assert "scripts/rag_regression.py" in workflow
    assert "--measure" not in workflow
