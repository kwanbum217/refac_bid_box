"""
src/tasks/notifier.py

MLOps 알림 발신. 설계는 `docs/design/mlops_notification_20260805.md`.

실행 백엔드를 Arq 로 옮기면서 Harness 대시보드가 주던 운영 가시성이 사라졌습니다.
재학습이 실패해도, 승격할 만한 챌린저가 나와도 아무 데로도 전달되지 않습니다.
승격이 수동인 이상 그 사실이 사람에게 닿아야 고리가 이어집니다.

**알림 실패가 본 작업을 되돌리면 안 됩니다.** 웹훅이 죽었다고 재학습 결과가
날아가면 본말전도이므로, 이 모듈의 모든 발신은 예외를 삼키고 로그만 남깁니다.
원본 기록은 `retrain_logs` 에 남으므로 재시도도 두지 않습니다.
"""

from __future__ import annotations

import logging
from typing import Any

from src.app.core.config import settings

logger = logging.getLogger(__name__)

WEBHOOK_TIMEOUT_SECONDS = 10.0

LEVEL_PREFIX = {
    "info": "[알림]",
    "warning": "[경고]",
    "action": "[조치 필요]",
}

# 승격 권고 알림에 반드시 따라붙는 문구입니다. 2026-08-05 에 홀드아웃 개선이
# 운영 쌍대 비교에서 세 번 연속 재현되지 않았으므로, 알림이 곧바로 승격을
# 권하는 문구가 되면 안 됩니다.
PAIRED_CHECK_HINT = (
    "승격 전 운영 경로 쌍대 비교를 거치십시오.\n"
    "  uv run python scripts/compare_servc_models_paired.py\n"
    "  uv run python scripts/promote_model.py status\n"
    "  uv run python scripts/promote_model.py promote --model <이름> --apply"
)


def _format_message(title: str, lines: list[str], level: str) -> str:
    prefix = LEVEL_PREFIX.get(level, LEVEL_PREFIX["info"])
    body = "\n".join(f"  {line}" for line in lines)
    return f"{prefix} {title}\n{body}" if body else f"{prefix} {title}"


async def notify(title: str, lines: list[str], *, level: str = "info") -> None:
    """웹훅으로 한 건 보냅니다. URL 이 비어 있으면 아무 일도 하지 않습니다."""
    webhook_url = settings.MLOPS_WEBHOOK_URL
    if not webhook_url:
        return

    text = _format_message(title, lines, level)
    try:
        import httpx

        async with httpx.AsyncClient(timeout=WEBHOOK_TIMEOUT_SECONDS) as client:
            response = await client.post(webhook_url, json={"text": text})
            response.raise_for_status()
    # 알림은 부가 기능입니다. 어떤 실패도 호출부로 전파시키지 않습니다.
    except Exception as exc:
        logger.warning("MLOps 알림 발신 실패: %s", exc)


def _format_metrics(metrics: dict[str, Any] | None) -> str:
    if not metrics:
        return "지표 없음"
    parts = []
    for key in ("r2", "rmse", "mape"):
        value = metrics.get(key)
        if value is None:
            continue
        try:
            parts.append(f"{key.upper()} {float(value):.4f}")
        except (TypeError, ValueError):
            continue
    return " / ".join(parts) if parts else "지표 없음"


async def notify_retrain_result(
    *,
    trigger_source: str,
    recommendation: str,
    champion_version: str,
    challenger_version: str,
    champion_metrics: dict[str, Any] | None,
    challenger_metrics: dict[str, Any] | None,
    samples: int,
    category: str | None = None,
    holdout_is_overfit: bool = False,
    champion_comparable: bool = True,
) -> None:
    """재학습 판정 결과를 알립니다.

    `REJECT_CHALLENGER` 는 **보내지 않습니다.** 대부분의 재학습이 기각으로
    끝나므로 그것까지 보내면 알림이 소음이 되고, 소음이 되면 정작 중요한
    승격 권고를 사람이 읽지 않게 됩니다.

    다만 홀드아웃 분리 실패로 기각된 경우는 예외입니다. 정상 기각이 아니라
    지표 자체를 믿을 수 없다는 신호이며, 표본 부족은 수집 쪽 문제입니다.
    """
    label = f"{category or '전체'} 모델"

    # 비교 대상이 없어 기각된 것은 정상 기각이 아닙니다. 게이트가 판단을
    # 못 한 상태이며, 담당자가 직접 봐야 진도가 나갑니다.
    if not champion_comparable:
        await notify(
            f"{label} 재학습 승격 판정 불가",
            [
                "서빙 중인 모델에 지표가 없어 챌린저와 비교할 수 없습니다.",
                f"challenger {challenger_version}  {_format_metrics(challenger_metrics)}",
                f"표본 {samples:,} / 트리거 {trigger_source}",
                "",
                "  uv run python scripts/promote_model.py status",
            ],
            level="warning",
        )
        return

    if holdout_is_overfit:
        await notify(
            f"{label} 재학습 지표 신뢰 불가",
            [
                "표본이 적어 홀드아웃 분리에 실패했습니다. 승격 판정을 신뢰할 수 없습니다.",
                f"표본 {samples:,} / 트리거 {trigger_source}",
            ],
            level="warning",
        )
        return

    if recommendation != "PROMOTE_CHALLENGER":
        return

    await notify(
        f"{label} 승격 권고",
        [
            f"champion   {champion_version or '없음'}  {_format_metrics(champion_metrics)}",
            f"challenger {challenger_version}  {_format_metrics(challenger_metrics)}",
            f"표본 {samples:,} / 트리거 {trigger_source}",
            "",
            *PAIRED_CHECK_HINT.split("\n"),
        ],
        level="action",
    )


async def notify_collection_window_clamped(event: dict[str, Any]) -> None:
    """수집 창이 자동 회수 상한으로 클램프되어 이전 구간이 누락될 때 발신합니다.

    클램프된 구간은 자동으로 회수되지 않으므로 사람이 백필을 실행해야 합니다.
    event 는 resolve_collection_window 가 기록한
    {days_missing, max_catchup_days, lost_start, lost_end, recovered_start} 입니다.
    """
    await notify(
        "수집 창 클램프: 이전 구간 영구 누락 위험",
        [
            f"수집 공백 {event.get('days_missing', '?')}일이 자동 회수 상한"
            f"({event.get('max_catchup_days', '?')}일)을 초과했습니다.",
            f"누락 구간: {event.get('lost_start', '?')} ~ {event.get('lost_end', '?')}",
            f"자동 회수 구간: {event.get('recovered_start', '?')} ~",
            "",
            "누락 구간은 자동으로 회수되지 않습니다. 수동 백필을 실행하십시오.",
            "  uv run python scripts/backfill_from_g2b.py",
        ],
        level="action",
    )


async def notify_collection_partial_failure(failed_ranges: list[dict[str, Any]]) -> None:
    """수집 부분 실패로 남은 재수집 대상 구간을 알립니다.

    체크포인트가 MAX(date) 기준이라 실패 구간이 중간에 끼면 다음 실행이 그
    구간을 다시 보지 않습니다. 자동 회수 범위(MAX_CATCHUP_DAYS) 밖으로 밀리면
    영구 누락이므로, 실패 구간은 로그가 아니라 사람에게 닿아야 합니다.
    원문 응답이나 서비스 키는 담지 않고 분류·종류·구간·건수만 남깁니다.
    """
    if not failed_ranges:
        return

    max_lines = 20
    lines = [f"자동 회수되지 않는 실패 구간이 {len(failed_ranges)}건 있습니다."]
    for item in failed_ranges[:max_lines]:
        lines.append(
            f"{item.get('kind', 'unknown')} / {item.get('category') or '공통'}: "
            f"{item.get('start_date', '?')} ~ {item.get('end_date', '?')}"
        )
    if len(failed_ranges) > max_lines:
        lines.append(f"외 {len(failed_ranges) - max_lines}건")
    lines.extend(
        [
            "",
            "체크포인트가 최신일 기준이라 다음 실행에서 이 구간을 다시 보지 않습니다.",
            "  uv run python scripts/backfill_from_g2b.py",
        ]
    )
    await notify("수집 부분 실패: 재수집이 필요한 구간이 있습니다", lines, level="warning")


async def notify_collection_gap(elapsed_hours: float, latest_collected_at: str | None) -> None:
    """수집 실행 공백이 알림 임계(72시간) 이상일 때 발신합니다."""
    lines = [f"마지막 수집 후 {elapsed_hours:.1f}시간 경과했습니다."]
    if latest_collected_at:
        lines.append(f"마지막 수집 시각: {latest_collected_at}")
    lines.append("수집 스케줄과 워커 상태를 확인하십시오.")
    await notify("수집 실행 공백 감지", lines, level="warning")


async def notify_task_failure(task_name: str, error: str, *, detail: str = "") -> None:
    """스케줄·태스크 실패를 알립니다."""
    lines = [f"사유: {error}"]
    if detail:
        lines.append(detail)
    await notify(f"{task_name} 실패", lines, level="warning")


async def notify_followup_failures(failed_keys: list[str], *, detail: str = "") -> None:
    """야간 파이프라인은 성공했지만 파생 집계가 낡은 채 남았음을 알립니다.

    결과 상태를 partial_success 로 바꾸는 것만으로는 담당자에게 닿지 않습니다.
    """
    await notify_task_failure(
        "nightly_followups",
        f"후속 집계 실패: {', '.join(failed_keys)}",
        detail=detail,
    )


async def notify_empty_training_data(trigger_source: str, category: str | None) -> None:
    """학습 데이터가 비었음을 알립니다. 수집 파이프라인 이상 신호입니다."""
    await notify(
        "재학습 건너뜀: 학습 데이터 없음",
        [
            f"대상 {category or '전체'} / 트리거 {trigger_source}",
            "수집 파이프라인을 확인하십시오.",
        ],
        level="warning",
    )


async def notify_retrain_skipped_stale_data(
    trigger_source: str,
    category: str | None,
    *,
    reason: str,
    new_sample_count: int | None,
    latest_opening_at: str | None,
    max_age_days: int,
) -> None:
    """새 낙찰 표본 부족이나 개찰일 노후로 재학습을 건너뛰었음을 알립니다."""
    samples_text = "알 수 없음" if new_sample_count is None else f"{new_sample_count}건"
    await notify(
        "재학습 건너뜀: 새 낙찰 데이터 부족",
        [
            f"대상 {category or '전체'} / 트리거 {trigger_source}",
            f"사유 {reason}",
            f"직전 재학습 이후 신규 표본 {samples_text}",
            f"최근 개찰일 {latest_opening_at or '없음'}",
            f"신선도 기준 {max_age_days}일",
        ],
        level="warning",
    )


async def notify_retrain_skipped_low_memory(
    trigger_source: str,
    category: str | None,
    *,
    reason: str,
    available_memory_mb: int | None,
    required_memory_mb: int,
    worker_rss_mb: int | None = None,
    include_worker_rss: bool = False,
    retry_note: str | None = None,
) -> None:
    """가용 메모리 부족으로 재학습을 시작하지 않았음을 알립니다."""
    available_text = "알 수 없음" if available_memory_mb is None else f"{available_memory_mb}MB"
    worker_text = "알 수 없음" if worker_rss_mb is None else f"{worker_rss_mb}MB"
    lines = [
        f"대상 {category or '전체'} / 트리거 {trigger_source}",
        f"사유 {reason}",
        f"가용 메모리 {available_text} / 필요 메모리 {required_memory_mb}MB",
        "메모리를 확보한 뒤 재실행하거나 ML_RETRAIN_MIN_AVAILABLE_MEMORY_MB 를 조정하십시오.",
    ]
    if include_worker_rss or worker_rss_mb is not None:
        lines.append(f"worker 상주 메모리 {worker_text}")
    if retry_note:
        lines.append(retry_note)
    await notify(
        "재학습 건너뜀: 가용 메모리 부족",
        lines,
        level="warning",
    )


async def notify_drift_detected(
    *,
    model_name: str,
    model_version: str,
    drift_features: list[dict[str, Any]],
    total_features_checked: int,
    evaluation_window_days: int,
    baseline_version: str,
    recent_samples: int,
    drift_by_subgroup: dict[str, Any] | None = None,
    drift_subgroup_type: str | None = None,
) -> None:
    """PSI 드리프트 감지 시 조치 필요 알림을 발신합니다.

    자동 재학습이나 자동 승격으로 이어지지 않으며, 사람이 데이터 품질 및
    시장 변화를 검토한 뒤 수동 재학습 여부를 결정하도록 권고합니다.
    missing_lwlt 단독 미달 시 '결측 집단 드리프트' 라벨로 알림을 차별화합니다.
    """
    if drift_subgroup_type == "missing_lwlt_only":
        title = f"{model_name} 결측 집단 드리프트 감지 (missing_lwlt)"
    elif drift_subgroup_type == "with_lwlt_only":
        title = f"{model_name} 낙찰하한율 보유 집단 드리프트 감지 (with_lwlt)"
    elif drift_subgroup_type == "both":
        title = f"{model_name} 전체·결측 집단 드리프트 감지"
    else:
        title = f"{model_name} 드리프트 감지"

    lines = [
        f"모델: {model_name} (v{model_version})",
        f"기준 분포: {baseline_version}",
        f"평가 윈도우: 최근 {evaluation_window_days}일 / 표본 {recent_samples:,}건",
    ]

    if drift_by_subgroup:
        lines.append("집단별 모니터링 현황:")
        for grp_key, grp_data in drift_by_subgroup.items():
            grp_name = "with_lwlt (정상 보유)" if grp_key == "0.0" else "missing_lwlt (하한율 결측)"
            grp_samples = grp_data.get("recent_samples", grp_data.get("samples", 0))
            grp_status = grp_data.get("status", "UNKNOWN")
            grp_thresh = grp_data.get("threshold", 0.2)
            grp_drift_cnt = grp_data.get("drift_feature_count", 0)
            lines.append(
                f"  - {grp_name}: 상태={grp_status}, 표본={grp_samples:,}건, 임계={grp_thresh}, 드리프트특징={grp_drift_cnt}개"
            )

    lines.append(
        f"전체 특징 {total_features_checked}개 중 {len(drift_features)}개에서 드리프트 감지"
    )
    lines.append("")

    for feat in drift_features:
        feat_name = feat.get("feature", "unknown")
        psi_val = float(feat.get("psi", 0.0))
        sample_size = int(feat.get("sample_size", recent_samples))
        subgrp_label = f" [{feat.get('subgroup')}]" if feat.get("subgroup") else ""
        lines.append(f"  - {feat_name}{subgrp_label}: PSI={psi_val:.4f} (표본 {sample_size:,})")

    lines.extend(
        [
            "",
            "권장 조치:",
            "  1. 수집 파이프라인 데이터 품질 확인",
            "  2. 제도 변경·시장 환경 변화 여부 검토 (수의계약·협상 비율 변동 등)",
            "  3. 필요 시 수동 재학습 실행: uv run python scripts/retrain.py --category <코드>",
        ]
    )
    await notify(title, lines, level="action")


async def notify_schedule_catchup_failure(
    *,
    target_task: str,
    status: str,
    reason: str,
    error: str,
    consecutive_failures: int,
    repeat_every: int,
    details: dict[str, Any] | None = None,
) -> None:
    """야간 스케줄 따라잡기 실패·취소를 운영 경고로 알립니다.

    같은 실패가 매 실행마다 반복 발신되지 않도록 연속 실패 횟수는 호출부가
    판정하고, 이 함수는 판정된 1건의 알림 본문만 만듭니다.
    """
    lines = [
        f"대상 작업: {target_task}",
        f"상태: {status} ({reason})",
        f"원인: {error}",
        f"연속 실패 {consecutive_failures}회 (재알림 주기 {repeat_every}회)",
    ]
    if details:
        elapsed_hours = details.get("elapsed_hours")
        latest_collected_at = details.get("latest_collected_at")
        if elapsed_hours is not None:
            lines.append(f"마지막 수집 후 경과: {elapsed_hours}시간")
        if latest_collected_at:
            lines.append(f"마지막 수집 시각: {latest_collected_at}")
    lines.append("catch-up 원장과 schedule_run_log 실행 이력에서 상세 원인을 확인하십시오.")
    await notify("스케줄 따라잡기 실패", lines, level="warning")
