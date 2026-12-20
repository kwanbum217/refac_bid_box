"""RAG 실사용 질문 회귀 명령의 표준 진입점.

이미 있는 평가 자산(질문 세트, 측정기)을 재사용해 스키마 검사·dry-run·실측을
한 명령으로 묶습니다.

- 기본 실행(인자 없음): 스키마 검사와 dry-run 만 수행합니다. HTTP·DB·Ollama 를
  호출하지 않으므로 스택 없이도 실패를 조기에 잡습니다.
- 실측 모드: `--questions`, `--model-label`, `--out` 을 모두 인자로 받습니다.
  결과 JSON 에 질문 세트 파일, 모델 라벨, 통과·실패 문항 수, 기준 대비 하락
  여부를 남깁니다.

사용 예:

    python scripts/rag_regression.py
    python scripts/rag_regression.py --measure \\
        --questions data/benchmarks/chat_user_questions_v1.json \\
        --model-label gemma4:e2b --out .cache/rag_regression_result.json
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess  # nosec B404 - 기존 측정기를 자식 프로세스로 실행합니다
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

DEFAULT_QUESTIONS = PROJECT_ROOT / "data" / "benchmarks" / "chat_user_questions_v1.json"
MEASURER_SCRIPT = PROJECT_ROOT / "scripts" / "measure_chat_user_questions.py"

RESULT_SCHEMA = "RAG_REGRESSION_V1"
RAW_RESULT_SCHEMA = "CHAT_USER_QUESTIONS_MEASURE_V1"

EXIT_OK = 0
EXIT_REGRESSED = 1
EXIT_INVALID = 2
# dry-run 은 DB·HTTP 를 쓰지 않아 Settings 필수 키에 일회성 자리표시자만 준다.
OFFLINE_SETTINGS_KEY_PLACEHOLDER = (
    "ci-rag-regression-placeholder-value-not-a-real-secret-0123456789"
)


def check_question_set(question_path: Path) -> list[str]:
    """질문 세트 파일의 존재와 스키마 오류 목록을 돌려줍니다."""
    if not question_path.is_file():
        return [f"질문 세트 파일을 찾지 못했습니다: {question_path}"]
    try:
        json.loads(question_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        return [f"질문 세트를 JSON 으로 읽지 못했습니다: {question_path}: {exc}"]
    from scripts import measure_chat_user_questions as measure

    _, errors = measure.load_fixtures([question_path])
    return list(errors)


def _prepare_offline_settings() -> None:
    """dry-run 이 비밀값 설정 없이도 Settings 를 만들 수 있게 자리표시자를 채웁니다."""
    if not os.environ.get("SECRET_KEY"):
        os.environ["SECRET_KEY"] = OFFLINE_SETTINGS_KEY_PLACEHOLDER


def run_dry_run(question_path: Path) -> int:
    """스택·Ollama 없이 질문 세트 스키마와 placeholder 만 검사합니다."""
    _prepare_offline_settings()
    errors = check_question_set(question_path)
    if errors:
        for error in errors:
            print(f"질문 세트 오류: {error}", file=sys.stderr)
        return EXIT_INVALID
    from scripts import measure_chat_user_questions as measure

    print("RAG 회귀 dry-run: 스키마 검사와 placeholder 검사만 수행합니다(HTTP·DB·Ollama 미호출).")
    return measure.run_dry_run([question_path], None, 0)


def question_set_sha256(question_path: Path) -> str:
    return hashlib.sha256(question_path.read_bytes()).hexdigest()


def detect_regression(
    passed: int,
    total: int,
    baseline: dict[str, Any] | None,
) -> bool:
    """기준 결과의 통과율보다 낮아졌으면 True 입니다."""
    if not baseline:
        return False
    base_passed = baseline.get("passed")
    base_total = baseline.get("total")
    if not isinstance(base_passed, int) or not isinstance(base_total, int):
        return False
    if base_total <= 0:
        return False
    if total <= 0:
        return base_passed > 0
    return passed * base_total < base_passed * total


def build_result_payload(
    *,
    question_path: Path,
    model_label: str,
    passed: int,
    failed: int,
    baseline: dict[str, Any] | None,
    raw_result_path: Path | None = None,
) -> dict[str, Any]:
    """회귀 실행 결과 JSON 의 최소 스키마를 만듭니다."""
    total = passed + failed
    payload: dict[str, Any] = {
        "schema": RESULT_SCHEMA,
        "mode": "measure",
        "question_set": str(question_path),
        "question_set_sha256": question_set_sha256(question_path),
        "model_label": model_label,
        "total": total,
        "passed": passed,
        "failed": failed,
        "pass_rate": round(passed / total, 4) if total else 0.0,
        "baseline": baseline,
        "regressed": detect_regression(passed, total, baseline),
        "generated_at": datetime.now(UTC).isoformat(),
    }
    if raw_result_path is not None:
        payload["raw_result_path"] = str(raw_result_path)
    return payload


def load_baseline(path: Path) -> dict[str, Any]:
    """기준 결과 JSON 을 읽어 비교에 필요한 값만 요약합니다."""
    payload = json.loads(path.read_text(encoding="utf-8"))
    if payload.get("schema") != RESULT_SCHEMA:
        raise ValueError(f"기준 결과 스키마가 {RESULT_SCHEMA} 가 아닙니다: {path}")
    for key in ("question_set", "passed", "failed", "total"):
        if key not in payload:
            raise ValueError(f"기준 결과에 {key} 필드가 없습니다: {path}")
    return {
        "path": str(path),
        "question_set": payload["question_set"],
        "model_label": payload.get("model_label"),
        "total": payload["total"],
        "passed": payload["passed"],
        "failed": payload["failed"],
        "pass_rate": payload.get("pass_rate"),
    }


def build_measurer_command(
    question_path: Path,
    raw_result_path: Path,
    python_executable: str | None = None,
) -> list[str]:
    return [
        python_executable or sys.executable,
        str(MEASURER_SCRIPT),
        "--fixture",
        str(question_path),
        "--out",
        str(raw_result_path),
    ]


def run_measurer(question_path: Path, raw_result_path: Path) -> int:
    completed = subprocess.run(  # nosec B603 - 고정 인자 목록으로 측정기를 실행합니다
        build_measurer_command(question_path, raw_result_path),
        cwd=PROJECT_ROOT,
        check=False,
    )
    return completed.returncode


def _read_overall(raw_result_path: Path) -> tuple[int, int]:
    payload = json.loads(raw_result_path.read_text(encoding="utf-8"))
    if payload.get("schema") != RAW_RESULT_SCHEMA:
        raise ValueError(f"측정기 결과 스키마가 {RAW_RESULT_SCHEMA} 가 아닙니다.")
    overall = payload.get("overall")
    if not isinstance(overall, dict):
        raise ValueError("측정기 결과에 overall 객체가 없습니다.")
    passed = overall.get("passed")
    total = overall.get("total")
    if not isinstance(passed, int) or not isinstance(total, int) or passed > total:
        raise ValueError("측정기 결과의 overall passed/total 이 올바르지 않습니다.")
    return passed, total


def run_measurement(
    question_path: Path,
    model_label: str,
    out_path: Path,
    baseline_path: Path | None = None,
    measurer: Any | None = None,
) -> int:
    """기존 측정기를 실행하고 최소 스키마 결과 JSON 을 남깁니다."""
    errors = check_question_set(question_path)
    if errors:
        for error in errors:
            print(f"질문 세트 오류: {error}", file=sys.stderr)
        return EXIT_INVALID

    baseline: dict[str, Any] | None = None
    baseline_source = baseline_path if baseline_path is not None else out_path
    if baseline_path is not None and not baseline_path.is_file():
        print(f"기준 결과 파일을 찾지 못했습니다: {baseline_path}", file=sys.stderr)
        return EXIT_INVALID
    if baseline_source.is_file():
        try:
            baseline = load_baseline(baseline_source)
        except (OSError, json.JSONDecodeError, ValueError) as exc:
            print(f"기준 결과를 읽지 못했습니다: {exc}", file=sys.stderr)
            return EXIT_INVALID

    out_path.parent.mkdir(parents=True, exist_ok=True)
    raw_result_path = out_path.with_name(f"{out_path.stem}.raw.json")
    runner = measurer or run_measurer
    exit_code = runner(question_path, raw_result_path)
    if exit_code != 0:
        print(f"측정기 실행이 실패했습니다(종료 코드 {exit_code}).", file=sys.stderr)
        return exit_code

    try:
        passed, total = _read_overall(raw_result_path)
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        print(f"측정기 결과를 해석하지 못했습니다: {exc}", file=sys.stderr)
        return EXIT_INVALID

    payload = build_result_payload(
        question_path=question_path,
        model_label=model_label,
        passed=passed,
        failed=total - passed,
        baseline=baseline,
        raw_result_path=raw_result_path,
    )
    out_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(
        f"RAG 회귀 결과: passed={payload['passed']} failed={payload['failed']} "
        f"total={payload['total']} model_label={payload['model_label']}"
    )
    print(f"기준 대비 하락: {'예' if payload['regressed'] else '아니오'}")
    print(f"결과 저장: {out_path}")
    return EXIT_REGRESSED if payload["regressed"] else EXIT_OK


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="RAG 실사용 질문 회귀 명령 (기본: 스키마 검사 + dry-run)",
    )
    parser.add_argument(
        "--questions",
        type=Path,
        default=None,
        help="질문 세트 JSON 경로 (기본: data/benchmarks/chat_user_questions_v1.json)",
    )
    parser.add_argument(
        "--model-label",
        default=None,
        help="측정 대상 모델 라벨 (실측 모드 필수, 기록용)",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=None,
        help="회귀 결과 JSON 경로 (실측 모드 필수)",
    )
    parser.add_argument(
        "--baseline",
        type=Path,
        default=None,
        help="비교할 기준 결과 JSON 경로 (기본: --out 기존 파일)",
    )
    parser.add_argument(
        "--measure",
        action="store_true",
        help="실측 모드로 실행합니다. --questions, --model-label, --out 이 필요합니다.",
    )
    args = parser.parse_args(argv)

    measure_mode = args.measure or bool(args.model_label or args.out or args.baseline)
    if not measure_mode:
        question_path = args.questions or DEFAULT_QUESTIONS
        return run_dry_run(question_path)

    missing = [
        name
        for name, value in (
            ("--questions", args.questions),
            ("--model-label", args.model_label),
            ("--out", args.out),
        )
        if not value
    ]
    if missing:
        print(
            f"실측 모드에는 {', '.join(missing)} 인자가 필요합니다.",
            file=sys.stderr,
        )
        return EXIT_INVALID
    return run_measurement(
        args.questions,
        args.model_label,
        args.out,
        baseline_path=args.baseline,
    )


if __name__ == "__main__":
    raise SystemExit(main())
