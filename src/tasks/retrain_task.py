"""
src/tasks/retrain_task.py

Arq 비동기 재학습 태스크.

AGENTS.md 의 비협상 원칙 "신규 모델은 champion 을 성능으로 압도할 때만 승격,
즉시 롤백 가능" 을 이 파일이 집행합니다. 판정 자체는 기존 모듈
(`validate_model.compare_champion_vs_challenger`)에 위임하고, 여기서는 순서와
이력 기록을 담당합니다.

**승격은 자동으로 이뤄지지 않습니다.** 챌린저를 registry 에 남기고 권고만
기록합니다. champion 교체는 담당자가 결과를 보고 판단합니다.
"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pandas as pd
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from src.app.core.config import settings
from src.app.core.db import SessionLocal
from src.app.core.observability import traced_worker_task
from src.app.core.timeutil import kst_now, utcnow
from src.app.models.bids import BidResult
from src.app.models.predictions import RetrainLog
from src.ml.dataset import build_training_dataset
from src.ml.trainer import ModelTrainer, trainer
from src.ml.training_config import CATEGORY_MODEL_NAMES
from src.ml.validate_model import compare_champion_vs_challenger
from src.tasks.error_payload import summarize_error
from src.tasks.notifier import (
    notify_empty_training_data,
    notify_retrain_result,
    notify_retrain_skipped_low_memory,
    notify_retrain_skipped_stale_data,
    notify_task_failure,
)

logger = logging.getLogger(__name__)

# 데이터셋 parquet 캐시 위치는 설정값을 씁니다 (src/app/core/config.py).
DEFAULT_FEATURE_STORE_DIR = settings.FEATURE_STORE_DIR

# 비교 대상을 찾지 못했을 때의 표시입니다. 예전에는 여기에 rmse=inf 를 두어
# **어떤 챌린저든 자동으로 이기게** 되어 있었습니다. 주석은 "무조건 승격되지
# 않도록" 이라 적혀 있었으나 동작은 정반대였습니다. 비교할 대상이 없으면
# 승격을 권할 근거도 없으므로, 자동 승격이 아니라 기각으로 처리합니다.
NO_CHAMPION = "__no_champion__"


def _serving_metrics(
    model_name: str,
    serving_dir: str | Path | None = None,
) -> tuple[str, dict] | None:
    """실제 서빙 중인 모델의 버전과 지표를 읽습니다.

    **레지스트리가 아니라 서빙 슬롯을 봅니다.** 재학습이 레지스트리의 최신
    버전을 champion 으로 삼으면, 승격된 적 없는 실험 아티팩트와 비교하게
    됩니다. 2026-08-06 에 quantum_leap_v25_pro 가 실제로 그 상태였습니다.
    서빙본은 25.1 인데 비교 대상은 표본 2개짜리 R2 -35999 버전이었고,
    그 결과 어떤 챌린저든 승격 권고를 받았습니다.

    serving_dir 을 주면 대체 서빙 루트를 봅니다. 재현·시험이 운영 슬롯을
    읽지 않게 하기 위한 인자입니다.
    """
    from src.ml.promotion import load_serving_metrics

    version, metrics = load_serving_metrics(model_name, serving_dir=serving_dir)
    if not version and not metrics:
        return None
    return version, metrics


def _load_champion_metrics(
    model_name: str,
    registry_dir: str | None = None,
    serving_dir: str | Path | None = None,
) -> tuple[str, dict]:
    """현재 서빙 중인 모델의 지표를 읽습니다.

    서빙본에 지표가 없으면 비교가 불가능하다는 뜻이며, 레지스트리의 다른
    버전으로 대체하지 않습니다. 대체하면 서빙본과 무관한 근거로 승격을
    권하게 됩니다.
    """
    serving = _serving_metrics(model_name, serving_dir=serving_dir)
    if serving is not None:
        version, metrics = serving
        if metrics:
            return version, metrics
        # 서빙본은 있는데 지표가 없습니다. 원본에서 이식한 가중치가 이렇습니다.
        return version or NO_CHAMPION, {}

    base = Path(registry_dir or settings.MODEL_REGISTRY_DIR) / model_name
    if not base.exists():
        return NO_CHAMPION, {}

    versions = sorted((p for p in base.iterdir() if p.is_dir()), reverse=True)
    for version_dir in versions:
        meta_path = version_dir / "metadata.json"
        if not meta_path.exists():
            continue
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        if meta.get("status") == "champion" and meta.get("metrics"):
            return str(meta.get("version") or version_dir.name), meta["metrics"]

    # champion 표시가 명시된 버전만 씁니다. "지표를 가진 최신 버전" 으로
    # 대체하면 승격된 적 없는 실험 아티팩트가 비교 대상이 됩니다.
    return NO_CHAMPION, {}


def _record(
    db: Session | None = None,
    *,
    trigger_source: str,
    champion: str,
    challenger: str,
    status: str,
    summary: dict,
) -> None:
    """재학습 이력을 남깁니다. 지금까지 retrain_logs 는 비어 있었습니다."""
    if db is None:
        session = SessionLocal()
        own_session = True
    else:
        session = db
        own_session = False
    try:
        session.add(
            RetrainLog(
                trigger_source=trigger_source,
                champion_version=champion or "-",
                challenger_version=challenger or "-",
                status=status,
                metrics_summary=summary,
            )
        )
        session.commit()
    finally:
        if own_session:
            session.close()


TRAINED_RETRAIN_STATUSES = ("PROMOTE_CHALLENGER", "REJECT_CHALLENGER")
FRESHNESS_SKIP_STATUS = "skipped_freshness"
FRESHNESS_REASON_NO_NEW = "no_new_bid_results"
FRESHNESS_REASON_STALE = "stale_bid_results"
FRESHNESS_REASON_FAILED = "freshness_check_failed"
MEMORY_SKIP_STATUS = "skipped_memory"
MEMORY_REASON_LOW = "insufficient_memory"
PROC_MEMINFO_PATH = "/proc/meminfo"
PROC_SELF_STATUS_PATH = "/proc/self/status"
CGROUP_MEMORY_MAX_PATH = "/sys/fs/cgroup/memory.max"
CGROUP_MEMORY_CURRENT_PATH = "/sys/fs/cgroup/memory.current"
DRIFT_RETRAIN_MAX_RETRIES = 3
DRIFT_RETRAIN_RETRY_DELAY_SECONDS = 60 * 60


def _isoformat_or_none(value: datetime | None) -> str | None:
    return value.isoformat() if isinstance(value, datetime) else None


def _assess_retrain_freshness(
    category_code: str,
    *,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    """직전 재학습 이후 새 낙찰 표본과 최근 개찰일을 한 세션으로 점검합니다.

    bid_results 본문(raw_data)은 읽지 않고 category·rl_openg_dt 인덱스 조건만
    사용합니다. 직전 재학습 이력이 없으면 기준 시각이 없으므로 막지 않습니다.
    """
    max_age_days = max(int(settings.ML_RETRAIN_FRESHNESS_MAX_AGE_DAYS), 1)
    now = now_utc or utcnow()
    session = SessionLocal()
    try:
        rows = session.execute(
            select(RetrainLog.created_at, RetrainLog.metrics_summary)
            .where(RetrainLog.trigger_source != "drift_monitor")
            .where(RetrainLog.status.in_(TRAINED_RETRAIN_STATUSES))
            .order_by(RetrainLog.created_at.desc())
            .limit(1000)
        ).all()
        last_retrain_at: datetime | None = None
        for created_at, summary in rows:
            if not isinstance(created_at, datetime):
                continue
            if isinstance(summary, dict) and summary.get("category") == category_code:
                last_retrain_at = created_at
                break

        if last_retrain_at is None:
            return {
                "category": category_code,
                "should_skip": False,
                "reason": "no_previous_retrain",
                "new_sample_count": None,
                "latest_opening_at": None,
                "last_retrain_at": None,
                "max_age_days": max_age_days,
                "threshold_at": None,
            }

        last_retrain_kst = kst_now(last_retrain_at)
        now_kst = kst_now(now)
        # 미래 개찰일 행은 아직 존재하지 않는 표본이므로 최신 개찰일·신규 건수에서 제외합니다.
        latest_opening_raw = session.execute(
            select(func.max(BidResult.rl_openg_dt)).where(
                BidResult.category == category_code,
                BidResult.rl_openg_dt <= now_kst,
            )
        ).scalar()
        latest_opening = latest_opening_raw if isinstance(latest_opening_raw, datetime) else None
        new_count_raw = session.execute(
            select(func.count())
            .select_from(BidResult)
            .where(
                BidResult.category == category_code,
                BidResult.rl_openg_dt > last_retrain_kst,
                BidResult.rl_openg_dt <= now_kst,
            )
        ).scalar()
        new_sample_count = int(new_count_raw) if isinstance(new_count_raw, (int, float)) else 0
        threshold_at = now_kst - timedelta(days=max_age_days)
        stale = latest_opening is None or latest_opening < threshold_at
        no_new = new_sample_count <= 0
        reasons: list[str] = []
        if no_new:
            reasons.append(FRESHNESS_REASON_NO_NEW)
        if stale:
            reasons.append(FRESHNESS_REASON_STALE)
        reason = reasons[0] if reasons else "fresh"
        return {
            "category": category_code,
            "should_skip": bool(reasons),
            "reason": reason,
            "reasons": reasons,
            "new_sample_count": new_sample_count,
            "latest_opening_at": _isoformat_or_none(latest_opening),
            "last_retrain_at": _isoformat_or_none(last_retrain_at),
            "max_age_days": max_age_days,
            "threshold_at": _isoformat_or_none(threshold_at),
        }
    finally:
        session.close()


def _read_meminfo_mb(path: str | None = None) -> dict[str, int | None]:
    """리눅스 /proc/meminfo 에서 진단용 지표를 MB(내림)로 읽습니다."""
    names = ("MemTotal", "MemAvailable", "AnonPages", "Cached", "SwapFree")
    values: dict[str, int | None] = dict.fromkeys(names)
    target = path or PROC_MEMINFO_PATH
    try:
        text = Path(target).read_text(encoding="utf-8")
    except OSError:
        return values
    for line in text.splitlines():
        name, _, rest = line.partition(":")
        name = name.strip()
        if name not in values:
            continue
        parts = rest.split()
        if not parts:
            continue
        try:
            kb = int(parts[0])
        except ValueError:
            continue
        values[name] = kb // 1024
    return values


def _read_available_memory_mb(path: str | None = None) -> int | None:
    """리눅스 /proc/meminfo 의 MemAvailable 을 MB 단위로 읽습니다.

    파일이 없거나 형식이 다른 환경(macOS, Windows)에서는 None 을 돌려줍니다.
    """
    return _read_meminfo_mb(path)["MemAvailable"]


def _read_cgroup_memory_mb(
    max_path: str | None = None,
    current_path: str | None = None,
) -> dict[str, int | None]:
    """cgroup v2 메모리 한도·사용량·남은 한도를 MB(내림)로 읽습니다.

    memory.max 가 없거나 "max" 이면 한도가 없는 것으로 봅니다. 파일이 없는
    환경(macOS, Windows, cgroup v2 미사용)에서는 모두 None 을 돌려줍니다.
    """
    result: dict[str, int | None] = {
        "limit_mb": None,
        "current_mb": None,
        "available_mb": None,
    }
    try:
        raw_limit = Path(max_path or CGROUP_MEMORY_MAX_PATH).read_text(encoding="utf-8").strip()
        raw_current = (
            Path(current_path or CGROUP_MEMORY_CURRENT_PATH).read_text(encoding="utf-8").strip()
        )
    except OSError:
        return result
    if raw_limit == "max":
        return result
    try:
        limit_bytes = int(raw_limit)
        current_bytes = int(raw_current)
    except ValueError:
        return result
    if limit_bytes < 0 or current_bytes < 0:
        return result
    limit_mb = limit_bytes // (1024 * 1024)
    current_mb = current_bytes // (1024 * 1024)
    result["limit_mb"] = limit_mb
    result["current_mb"] = current_mb
    result["available_mb"] = max(limit_mb - current_mb, 0)
    return result


def _read_worker_rss_mb(path: str | None = None) -> int | None:
    """현재 worker 프로세스의 상주 메모리(VmRSS)를 MB(내림)로 읽습니다."""
    target = path or PROC_SELF_STATUS_PATH
    try:
        text = Path(target).read_text(encoding="utf-8")
    except OSError:
        return None
    for line in text.splitlines():
        if not line.startswith("VmRSS:"):
            continue
        parts = line.split()
        if len(parts) < 2:
            return None
        try:
            kb = int(parts[1])
        except ValueError:
            return None
        return kb // 1024
    return None


def _format_drift_retry_note(retry_count: int) -> str:
    if retry_count >= DRIFT_RETRAIN_MAX_RETRIES:
        return (
            f"마지막 시도였습니다 (재시도 {DRIFT_RETRAIN_MAX_RETRIES}/{DRIFT_RETRAIN_MAX_RETRIES})."
        )
    next_at = kst_now(utcnow() + timedelta(seconds=DRIFT_RETRAIN_RETRY_DELAY_SECONDS))
    return (
        f"다음 시도 예정: {next_at:%Y-%m-%d %H:%M} KST "
        f"(재시도 {retry_count + 1}/{DRIFT_RETRAIN_MAX_RETRIES})."
    )


def _assess_retrain_memory() -> dict[str, Any]:
    """재학습을 시작하기 전에 VM 전체 가용 메모리가 필요량 이상인지 봅니다.

    설정이 0 이하이거나 MemAvailable 을 읽을 수 없으면 막지 않습니다.
    정확히 필요량과 같으면 진행합니다. 진단용 worker 상주 메모리와 meminfo
    지표는 읽지 못하면 None 이며 재학습 여부를 막지 않습니다.
    """
    meminfo = _read_meminfo_mb()
    cgroup_memory = _read_cgroup_memory_mb()
    diagnostics: dict[str, Any] = {
        "worker_rss_mb": _read_worker_rss_mb(),
        "mem_total_mb": meminfo["MemTotal"],
        "anon_pages_mb": meminfo["AnonPages"],
        "cached_mb": meminfo["Cached"],
        "swap_free_mb": meminfo["SwapFree"],
        "cgroup_memory_limit_mb": cgroup_memory["limit_mb"],
        "cgroup_memory_current_mb": cgroup_memory["current_mb"],
        "cgroup_memory_available_mb": cgroup_memory["available_mb"],
    }
    required_mb = int(settings.ML_RETRAIN_MIN_AVAILABLE_MEMORY_MB)
    if required_mb <= 0:
        return {
            "should_skip": False,
            "reason": "memory_check_disabled",
            "available_memory_mb": None,
            "required_memory_mb": required_mb,
            **diagnostics,
        }
    available_mb = meminfo["MemAvailable"]
    cgroup_available_mb = cgroup_memory["available_mb"]
    if cgroup_available_mb is not None:
        available_mb = (
            cgroup_available_mb if available_mb is None else min(available_mb, cgroup_available_mb)
        )
    if available_mb is None:
        logger.warning(
            "MemAvailable 을 읽지 못해 재학습 메모리 확인을 건너뜁니다 (필요량 %dMB).",
            required_mb,
        )
        return {
            "should_skip": False,
            "reason": "memory_unavailable",
            "available_memory_mb": None,
            "required_memory_mb": required_mb,
            **diagnostics,
        }
    low = available_mb < required_mb
    return {
        "should_skip": low,
        "reason": MEMORY_REASON_LOW if low else "enough_memory",
        "available_memory_mb": available_mb,
        "required_memory_mb": required_mb,
        **diagnostics,
    }


def _build_training_dataset_thread(
    category_code: str,
    output_dir: str,
    require_announcement: bool,
) -> pd.DataFrame:
    """스레드 전용 세션에서 학습 데이터셋을 빌드합니다."""
    db = SessionLocal()
    try:
        return build_training_dataset(
            db,
            category_code=category_code,
            output_dir=output_dir,
            require_announcement=require_announcement,
        )
    finally:
        db.close()


@traced_worker_task
async def run_retrain_pipeline_task(
    ctx: dict[str, Any],
    trigger_source: str = "manual",
    category_code: str | None = None,
    require_announcement: bool = True,
    output_dir: str = DEFAULT_FEATURE_STORE_DIR,
    skip_freshness_check: bool = False,
    retry_attempt: int = 0,
) -> dict[str, Any]:
    """재학습 전 주기: 데이터셋 빌드 -> 학습 -> 홀드아웃 평가 -> 승격 판정 -> 이력 기록.

    output_dir 을 노출하는 이유는 테스트 때문입니다. 기본값으로 두면 테스트가
    소량 픽스처로 만든 프레임이 운영 feature store 의 parquet 을 덮어씁니다.
    """
    code = (category_code or "").strip()
    if not code or code not in CATEGORY_MODEL_NAMES:
        registered = sorted(CATEGORY_MODEL_NAMES.keys())
        raise ValueError(
            f"재학습 파이프라인에는 유효한 카테고리 코드가 필수입니다: {category_code!r}. "
            f"CATEGORY_MODEL_NAMES 에 등록된 카테고리를 지정하십시오 (등록됨: {registered})"
        )

    try:
        if not skip_freshness_check:
            try:
                freshness = await asyncio.to_thread(_assess_retrain_freshness, code)
            except Exception as exc:
                try:
                    await asyncio.to_thread(
                        _record,
                        trigger_source=trigger_source,
                        champion="",
                        challenger="",
                        status="failed",
                        summary={
                            "category": code,
                            "reason": FRESHNESS_REASON_FAILED,
                            "error": summarize_error(exc),
                        },
                    )
                except Exception:
                    logger.exception("재학습 신선도 점검 실패 이력 기록 실패 (%s)", code)
                raise
            if freshness["should_skip"]:
                await asyncio.to_thread(
                    _record,
                    trigger_source=trigger_source,
                    champion="",
                    challenger="",
                    status=FRESHNESS_SKIP_STATUS,
                    summary=freshness,
                )
                await notify_retrain_skipped_stale_data(
                    trigger_source,
                    code,
                    reason=freshness["reason"],
                    new_sample_count=freshness["new_sample_count"],
                    latest_opening_at=freshness["latest_opening_at"],
                    max_age_days=freshness["max_age_days"],
                )
                return {
                    "status": "skipped",
                    "reason": freshness["reason"],
                    "category": code,
                    "new_sample_count": freshness["new_sample_count"],
                    "latest_opening_at": freshness["latest_opening_at"],
                    "max_age_days": freshness["max_age_days"],
                }

        memory = await asyncio.to_thread(_assess_retrain_memory)
        if memory["should_skip"]:
            await asyncio.to_thread(
                _record,
                trigger_source=trigger_source,
                champion="",
                challenger="",
                status=MEMORY_SKIP_STATUS,
                summary={
                    "category": code,
                    "reason": memory["reason"],
                    "available_memory_mb": memory["available_memory_mb"],
                    "required_memory_mb": memory["required_memory_mb"],
                    "worker_rss_mb": memory["worker_rss_mb"],
                    "mem_total_mb": memory["mem_total_mb"],
                    "anon_pages_mb": memory["anon_pages_mb"],
                    "cached_mb": memory["cached_mb"],
                    "swap_free_mb": memory["swap_free_mb"],
                },
            )
            notify_kwargs: dict[str, Any] = {}
            if trigger_source == "drift_monitor_request":
                notify_kwargs = {
                    "worker_rss_mb": memory["worker_rss_mb"],
                    "include_worker_rss": True,
                    "retry_note": _format_drift_retry_note(retry_attempt),
                }
            await notify_retrain_skipped_low_memory(
                trigger_source,
                code,
                reason=memory["reason"],
                available_memory_mb=memory["available_memory_mb"],
                required_memory_mb=memory["required_memory_mb"],
                **notify_kwargs,
            )
            return {
                "status": "skipped",
                "reason": memory["reason"],
                "category": code,
                "available_memory_mb": memory["available_memory_mb"],
                "required_memory_mb": memory["required_memory_mb"],
                "worker_rss_mb": memory["worker_rss_mb"],
            }

        df_train = await asyncio.to_thread(
            _build_training_dataset_thread,
            category_code=code,
            output_dir=output_dir,
            require_announcement=require_announcement,
        )
        if df_train.empty:
            await asyncio.to_thread(
                _record,
                trigger_source=trigger_source,
                champion="",
                challenger="",
                status="skipped",
                summary={"reason": "학습 데이터가 비었습니다.", "category": code},
            )
            await notify_empty_training_data(trigger_source, code)
            return {"status": "skipped", "reason": "no_training_data", "category": code}

        # 카테고리 전용 학습기를 씁니다. 분기가 없으면 용역 재학습이 물품
        # 디렉터리에 저장되고 물품 champion 과 비교됩니다.
        category_trainer = ModelTrainer.for_category(code, registry_dir=str(trainer.registry_dir))

        # champion 지표는 학습 **전에** 읽습니다. 학습 후에 읽으면 방금 저장한
        # 챌린저가 최신 버전으로 잡혀 자기 자신과 비교하게 됩니다.
        # 레지스트리 경로는 학습기와 반드시 같아야 합니다. 다르면 엉뚱한 모델과 비교합니다.
        champion_version, champion_metrics = await asyncio.to_thread(
            _load_champion_metrics,
            category_trainer.model_name,
            registry_dir=str(category_trainer.registry_dir),
        )

        metadata = await asyncio.to_thread(
            category_trainer.train_and_register,
            df_train,
        )
        challenger_metrics = metadata["metrics"]

        if champion_metrics:
            verdict = compare_champion_vs_challenger(champion_metrics, challenger_metrics)
        else:
            # 비교 대상이 없으면 승격을 권할 근거도 없습니다. 최초 승격은
            # 담당자가 지표를 확인하고 명시적으로 수행합니다.
            verdict = {
                "champion_metrics": {},
                "challenger_metrics": challenger_metrics,
                "recommendation": "REJECT_CHALLENGER",
                "rejected_reason": (
                    "서빙 중인 모델에 지표가 없어 비교할 수 없습니다. "
                    "최초 승격은 담당자가 직접 판단하십시오."
                ),
                "champion_comparable": False,
            }

        # 홀드아웃을 뗄 수 없었던 학습의 지표는 학습 구간을 그대로 잰 값이라
        # 항상 좋게 나옵니다. 그 값으로 승격시키면 게이트가 무의미해집니다.
        if metadata.get("holdout_is_overfit"):
            verdict["recommendation"] = "REJECT_CHALLENGER"
            verdict["rejected_reason"] = (
                "표본이 적어 홀드아웃 분리 실패. 지표를 신뢰할 수 없습니다."
            )

        # 성공 기록에도 category 를 남깁니다. verdict 는 그대로 두고 사본에만
        # 담아, 주간 따라잡기가 카테고리별로 슬롯 이후 이력을 확인할 수 있게 합니다.
        summary = {**verdict, "category": code}
        await asyncio.to_thread(
            _record,
            trigger_source=trigger_source,
            champion=champion_version,
            challenger=metadata["version"],
            status=verdict["recommendation"],
            summary=summary,
        )

        logger.info(
            "재학습 완료 (%s) 표본 %d, 판정 %s",
            metadata["version"],
            metadata["samples_count"],
            verdict["recommendation"],
        )
        # 승격이 수동이므로 권고가 사람에게 닿아야 고리가 이어집니다.
        await notify_retrain_result(
            trigger_source=trigger_source,
            recommendation=verdict["recommendation"],
            champion_version=champion_version,
            challenger_version=metadata["version"],
            champion_metrics=champion_metrics,
            challenger_metrics=challenger_metrics,
            samples=metadata["samples_count"],
            category=code,
            holdout_is_overfit=bool(metadata.get("holdout_is_overfit")),
            champion_comparable=verdict.get("champion_comparable", True),
        )
        return {
            "status": "success",
            "trigger_source": trigger_source,
            "category": code,
            "version": metadata["version"],
            "champion_version": champion_version,
            "samples": metadata["samples_count"],
            "metrics": challenger_metrics,
            "recommendation": verdict["recommendation"],
        }
    except Exception as exc:
        # 알리기만 하고 그대로 올립니다. 여기서 삼키면 호출부가 성공으로 오인합니다.
        await notify_task_failure(
            "재학습 파이프라인",
            summarize_error(exc),
            detail=f"대상 {category_code or '미지정'} / 트리거 {trigger_source}",
        )
        raise
