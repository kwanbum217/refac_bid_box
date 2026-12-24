"""
src/tasks/run_mode_matrix.py

실행 모드별 스텝 순서 (원본 apps/pipelines/services/run_mode_matrix.py 1:1 이식).
"""

from __future__ import annotations

from src.app.core.config import settings

RUN_MODE_STEP_ORDER: dict[str, tuple[str, ...]] = {
    "preflight_only": (),
    "collect_only": ("collect",),
    "kb_only": ("rag",),
    "predict_only": ("predict",),
    "refresh_data": ("collect", "search", "rag", "inspect"),
    "manual_full": ("collect", "search", "rag", "predict", "inspect"),
    "retrain_only": ("retrain",),
    "nightly_schedule": ("collect", "search", "rag", "predict", "inspect"),
    "push_deploy": ("inspect",),
}


def get_run_mode_steps(run_mode: str) -> tuple[str, ...]:
    try:
        steps = RUN_MODE_STEP_ORDER[run_mode]
    except KeyError as exc:
        raise ValueError(f"Unsupported run mode: {run_mode}") from exc
    if not settings.CHATBOT_BACKGROUND_ENABLED:
        steps = tuple(step for step in steps if step != "rag")
    return steps


def should_run_step(run_mode: str, step: str) -> bool:
    return step in get_run_mode_steps(run_mode)


# 실행 모드와 별개로 worker cron 이 직접 돌리는 정기 수집 태스크입니다.
# 과거 구간 재수집은 scripts/backfill_basis_amounts.py 가 맡습니다.
SCHEDULED_COLLECTION_TASKS: tuple[str, ...] = (
    "basis_amount_collect",
    "basis_amount_hourly",
    "basis_amount_daily",
)
