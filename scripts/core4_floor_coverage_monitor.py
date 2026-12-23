"""servc_core4_floor_v1 예측 구간 적중률 감시를 한 번 실행하는 운영 도구.

사용:
    ML_CORE4_FLOOR_MODEL_ENABLED=true uv run python scripts/core4_floor_coverage_monitor.py --once --read-only

운영 DB 확인용 수동 실행에서는 `--read-only` 로 세션 트랜잭션을 READ ONLY 로 열어
쓰기를 드라이버 수준에서 막는다. 정기 실행은 Arq 워커의
`core4_floor_coverage_monitor_task` 가 맡는다.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import sys
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from sqlalchemy import create_engine, text  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from src.app.core.config import settings  # noqa: E402
from src.app.core.timeutil import kst_now  # noqa: E402
from src.ml import core4_floor_monitor as monitor  # noqa: E402


@contextlib.contextmanager
def _open_session(read_only: bool) -> Iterator[Session]:
    if not read_only:
        from src.app.core.db import SessionLocal

        session = SessionLocal()
        try:
            yield session
        finally:
            session.close()
        return

    engine = create_engine(settings.DATABASE_URL)
    try:
        with engine.connect() as connection:
            connection.execute(text("SET SESSION TRANSACTION READ ONLY"))
            session = Session(bind=connection)
            try:
                yield session
            finally:
                session.close()
    finally:
        engine.dispose()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="4개 업종 하한율 모델 구간 적중률 감시 1회 실행")
    parser.add_argument("--once", action="store_true", help="지금 한 번 계산해 상태를 기록합니다")
    parser.add_argument(
        "--read-only",
        action="store_true",
        help="DB 세션을 READ ONLY 트랜잭션으로 열어 조회만 합니다",
    )
    parser.add_argument("--state-path", type=Path, default=None, help="상태 JSON 경로")
    parser.add_argument(
        "--measure-window",
        action="store_true",
        help="모델 추론 없이 과거 training_cutoff 로 300건 창 선택 비용만 계측합니다",
    )
    parser.add_argument(
        "--training-cutoff",
        default=None,
        help="--measure-window 용 ISO 시각(KST naive 또는 timezone 포함)",
    )
    args = parser.parse_args(argv)
    if not args.once:
        parser.error("--once 를 지정해야 합니다")

    now = kst_now()
    if args.measure_window:
        if not args.training_cutoff:
            parser.error("--measure-window 에는 --training-cutoff 가 필요합니다")
        cutoff = datetime.fromisoformat(args.training_cutoff.replace("Z", "+00:00"))

        def synthetic_predict(
            session: Any, bid_id: int, overrides: dict[str, Any]
        ) -> dict[str, Any]:
            return {
                "model_id": monitor.CORE4_FLOOR_MODEL_ID,
                "fallback_used": False,
                "prediction_rate": 90.0,
                "rate_low": 88.0,
                "rate_high": 92.0,
            }

        with _open_session(args.read_only) as session:
            result = monitor.evaluate_core4_floor_coverage(
                session,
                now=now,
                training_cutoff=cutoff,
                predict_fn=synthetic_predict,
            )
        print(
            json.dumps(
                {
                    "mode": "measure_window",
                    "training_cutoff": result.get("training_cutoff"),
                    "status": result.get("status"),
                    "sample_count": result.get("sample_count"),
                    "hit_count": result.get("hit_count"),
                    "coverage": result.get("coverage"),
                    "candidate_count": result.get("candidate_count"),
                    "target_count": result.get("target_count"),
                    "non_target_count": result.get("non_target_count"),
                    "excluded_count": result.get("excluded_count"),
                    "excluded_reasons": result.get("excluded_reasons"),
                    "prediction_attempt_count": result.get("prediction_attempt_count"),
                    "prediction_failure_count": result.get("prediction_failure_count"),
                    "scan_elapsed_ms": result.get("scan_elapsed_ms"),
                    "query_elapsed_ms": result.get("query_elapsed_ms"),
                    "applicability_elapsed_ms": result.get("applicability_elapsed_ms"),
                    "asof_elapsed_ms": result.get("asof_elapsed_ms"),
                    "predict_elapsed_ms": result.get("predict_elapsed_ms"),
                    "evaluation_elapsed_ms": result.get("evaluation_elapsed_ms"),
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    with _open_session(args.read_only) as session:
        result = monitor.run_core4_floor_coverage_monitor(
            session,
            now=now,
            state_path=args.state_path or monitor.default_state_path(),
        )
    print(
        json.dumps(
            {
                "status": result.get("status"),
                "reason": result.get("reason"),
                "sample_count": result.get("sample_count"),
                "hit_count": result.get("hit_count"),
                "coverage": result.get("coverage"),
                "threshold": result.get("threshold"),
                "window_size": result.get("window_size"),
                "min_sample_size": result.get("min_sample_size"),
                "model_installed": result.get("model_installed"),
                "training_cutoff": result.get("training_cutoff"),
                "latest_result_opened_at": result.get("latest_result_opened_at"),
                "period": result.get("period"),
                "avg_width": result.get("avg_width"),
                "avg_error": result.get("avg_error"),
                "evaluated_at": result.get("evaluated_at"),
                "alert": result.get("alert"),
                "notified": result.get("notified"),
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
