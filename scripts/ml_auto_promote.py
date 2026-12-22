#!/usr/bin/env python3
"""재학습 후보 자동 승격 엔진 CLI.

기본은 예행(dry-run)이며 어떤 파일도 쓰지 않습니다. --apply 와 --enabled 를
함께 넘겼을 때만 실제 승격·복구를 수행합니다. 스케줄 연결은 후속 과업입니다.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.ml.auto_promotion import (  # noqa: E402
    DEFAULT_CATEGORY_CODE,
    DEFAULT_MODEL_NAME,
    MAX_ASOF_EXCLUSION_RATIO,
    MAX_EVAL_SAMPLES,
    MIN_EVAL_SAMPLES,
    MIN_INDUSTRY_SAMPLES,
    PAIRED_T_THRESHOLD,
    POST_PROMOTION_MIN_SAMPLES,
    run_auto_promotion,
)

SUCCESS_STATUSES = {
    "promoted",
    "would_promote",
    "held",
    "rejected",
    "no_candidate",
    "rolled_back",
    "would_rollback",
    "pending",
}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="재학습 후보 자동 승격 엔진")
    parser.add_argument("--apply", action="store_true", help="실제 승격을 수행합니다 (기본 예행)")
    parser.add_argument(
        "--enabled",
        action="store_true",
        help="ML_AUTO_PROMOTION_ENABLED 스위치 값. 꺼져 있으면 --apply 를 거부합니다",
    )
    parser.add_argument("--model-name", default=DEFAULT_MODEL_NAME)
    parser.add_argument("--category", default=DEFAULT_CATEGORY_CODE)
    parser.add_argument("--min-eval-samples", type=int, default=MIN_EVAL_SAMPLES)
    parser.add_argument("--min-industry-samples", type=int, default=MIN_INDUSTRY_SAMPLES)
    parser.add_argument("--t-threshold", type=float, default=PAIRED_T_THRESHOLD)
    parser.add_argument("--max-samples", type=int, default=MAX_EVAL_SAMPLES)
    parser.add_argument(
        "--post-promotion-min-samples", type=int, default=POST_PROMOTION_MIN_SAMPLES
    )
    parser.add_argument("--max-asof-exclusion-ratio", type=float, default=MAX_ASOF_EXCLUSION_RATIO)
    parser.add_argument("--registry-dir", default=None)
    parser.add_argument("--serving-dir", default=None)
    parser.add_argument("--backup-dir", default=None)
    parser.add_argument("--audit-log", default=None)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.apply and not args.enabled:
        result = {
            "status": "disabled",
            "apply": True,
            "enabled": False,
            "writes": False,
            "message": "ML_AUTO_PROMOTION_ENABLED 가 꺼져 있어 --apply 를 거부합니다.",
        }
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 2

    from src.app.core.db import SessionLocal

    session = SessionLocal()
    try:
        result = run_auto_promotion(
            model_name=args.model_name,
            category_code=args.category,
            apply=args.apply,
            enabled=args.enabled,
            session=session,
            registry_dir=args.registry_dir,
            serving_dir=args.serving_dir,
            backup_dir=args.backup_dir,
            audit_log_path=args.audit_log,
            min_eval_samples=args.min_eval_samples,
            min_industry_samples=args.min_industry_samples,
            t_threshold=args.t_threshold,
            max_eval_samples=args.max_samples,
            post_promotion_min_samples=args.post_promotion_min_samples,
            max_asof_exclusion_ratio=args.max_asof_exclusion_ratio,
        )
    except Exception as exc:
        result = {
            "status": "error",
            "error": str(exc),
            "apply": args.apply,
        }
        print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
        return 1
    finally:
        session.close()

    print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
    return 0 if result.get("status") in SUCCESS_STATUSES else 1


if __name__ == "__main__":
    raise SystemExit(main())
