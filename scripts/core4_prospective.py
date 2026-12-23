#!/usr/bin/env python3
"""4개 업종 학습 범위 비교 실험의 예측 저장·채점·판정 진입점.

사용법:
    uv run python scripts/core4_prospective.py train
    uv run python scripts/core4_prospective.py predict
    uv run python scripts/core4_prospective.py predict --dry-run
    uv run python scripts/core4_prospective.py score
    uv run python scripts/core4_prospective.py report
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.ml import core4_prospective as prospective  # noqa: E402


def _parse_now(value: str | None) -> datetime:
    parsed = prospective.parse_kst(prospective.kst_now() if value is None else value)
    if parsed is None:
        raise ValueError(f"시각을 해석할 수 없습니다: {value}")
    return parsed


def _print(payload: dict[str, Any]) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True, default=str))


def _session():
    from src.app.core.db import SessionLocal

    return SessionLocal()


def _cmd_train(args: argparse.Namespace) -> int:
    summary = prospective.train_all_arms(
        model_root=Path(args.model_root),
        frame_path=Path(args.frame_path),
        dataset_path=Path(args.dataset_path),
    )
    _print({"status": "ok", **summary})
    return 0


def _cmd_predict(args: argparse.Namespace) -> int:
    now = _parse_now(args.now)
    with _session() as session:
        result = prospective.run_predict(
            session,
            now=now,
            model_root=Path(args.model_root),
            data_dir=Path(args.data_dir),
            dry_run=bool(args.dry_run),
            limit=args.limit,
        )
    _print(result)
    return 0


def _cmd_score(args: argparse.Namespace) -> int:
    now = _parse_now(args.now)
    with _session() as session:
        result = prospective.run_score(
            session,
            now=now,
            data_dir=Path(args.data_dir),
        )
    _print(result)
    return 0


def _cmd_report(args: argparse.Namespace) -> int:
    data_dir = Path(args.data_dir)
    scores = prospective.load_scored_records(data_dir)
    paths = prospective.data_paths(data_dir)
    if paths["verdict"].exists():
        verdict = json.loads(paths["verdict"].read_text(encoding="utf-8"))
    else:
        verdict = prospective.evaluate_verdict(scores, data_dir=data_dir)
    payload = {
        "status": "ok",
        "scored_total": len(scores),
        "verdict": verdict,
        "aggregate": prospective.aggregate_scores(scores),
    }
    _print(payload)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--data-dir",
        default=str(prospective.DEFAULT_DATA_DIR),
        help="예측·채점 JSONL 저장 디렉터리",
    )
    parser.add_argument(
        "--model-root",
        default=str(prospective.DEFAULT_MODEL_ROOT),
        help="학습한 세 모델을 저장·조회할 디렉터리",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    train = subparsers.add_parser("train", help="세 방식을 고정 설정으로 한 번 학습합니다")
    train.add_argument("--frame-path", default=str(prospective.DEFAULT_FRAME_PATH))
    train.add_argument("--dataset-path", default=str(prospective.DEFAULT_DATASET_PATH))
    train.set_defaults(func=_cmd_train)

    predict = subparsers.add_parser("predict", help="개찰 전 대상 공고에 세 예측을 저장합니다")
    predict.add_argument("--now", default=None, help="기준 시각 ISO8601 (기본: 현재 KST)")
    predict.add_argument("--dry-run", action="store_true", help="저장하지 않고 요약만 출력합니다")
    predict.add_argument("--limit", type=int, default=None)
    predict.set_defaults(func=_cmd_predict)

    score = subparsers.add_parser("score", help="개찰 결과가 생긴 기록을 자동 채점합니다")
    score.add_argument("--now", default=None, help="기준 시각 ISO8601 (기본: 현재 KST)")
    score.set_defaults(func=_cmd_score)

    report = subparsers.add_parser("report", help="현재 채점 집계와 판정 상태를 출력합니다")
    report.set_defaults(func=_cmd_report)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
