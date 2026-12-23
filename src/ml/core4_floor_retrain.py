"""코어4 하한율 초과분 모델의 정기 재학습과 자동 세대 교체.

새 후보 세대는 비교 표본과 겹치지 않도록 학습 종료 시각을 기록하고,
두 세대의 운영 경로 예측을 같은 개찰 완료 공고에서 짝 비교합니다.
기준을 모두 통과하면 LIVE 포인터를 원자적으로 바꾸고, 교체 실패나
승격 직후 이상이 보이면 이전 세대 포인터로 되돌린 뒤 알림을 남깁니다.
"""

from __future__ import annotations

import json
import logging
import math
import re
import shutil
import uuid
from collections.abc import Callable, Iterable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pandas as pd

from src.app.core.timeutil import kst_now
from src.ml import promotion
from src.ml.model_integrity import write_manifest
from src.ml.promotion import publish_live

PROJECT_ROOT = Path(__file__).resolve().parents[2]
MODEL_ID = "servc_core4_floor_v1"
DEFAULT_MODEL_FILES_DIR = PROJECT_ROOT / "data" / "model_files"
WORK_DIR_NAME = ".work"

PENDING_MARKER_NAME = ".pending_retrain.json"
STATE_MARKER_NAME = ".retrain_state.json"
LAST_PROMOTION_MARKER_NAME = ".last_promotion.json"
REJECTED_DIR_NAME = ".rejected_generations"
BACKUP_DIR_NAME = ".backups"
RETRAIN_INTERVAL_DAYS = 7
MAX_COMPARISON_RECORDS = 2000
logger = logging.getLogger(__name__)
VERSION_TIMESTAMP_PATTERN = re.compile(r"^v_(\d{8}_\d{6}_\d{3})_")


def default_slot_dir() -> Path:
    try:
        from src.app.core.config import settings

        root = Path(settings.MODEL_FILES_DIR)
    except Exception:
        root = DEFAULT_MODEL_FILES_DIR
    return root / MODEL_ID


def _write_json_atomic(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{uuid.uuid4().hex[:8]}.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, sort_keys=True), encoding="utf-8")
    tmp.replace(path)


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return value if isinstance(value, dict) else None


def _parse_cutoff(value: Any) -> pd.Timestamp:
    timestamp = pd.Timestamp(value)
    if timestamp.tzinfo is not None:
        timestamp = timestamp.tz_convert("Asia/Seoul").tz_localize(None)
    return timestamp


def resolve_comparison_cutoff(base_cutoff: Any, candidate_cutoff: Any) -> pd.Timestamp:
    """두 세대의 학습 종료 시각 중 더 늦은 시각을 비교 표본 하한으로 씁니다."""
    return max(_parse_cutoff(base_cutoff), _parse_cutoff(candidate_cutoff))


def _opened_at(record: Mapping[str, Any]) -> pd.Timestamp | None:
    raw = record.get("opened_at")
    if raw is None:
        raw = record.get("rl_openg_dt")
    if raw is None:
        return None
    try:
        return _parse_cutoff(raw)
    except (TypeError, ValueError):
        return None


def select_comparison_records(
    records: Iterable[Mapping[str, Any]],
    *,
    cutoff: Any,
    excluded_bid_ids: Iterable[int] | None = None,
) -> list[dict[str, Any]]:
    """학습 경계 시각과 같은 시각도 빼고, 학습에 쓰인 공고도 비교에서 제외합니다."""
    cutoff_ts = _parse_cutoff(cutoff)
    excluded = {int(value) for value in (excluded_bid_ids or [])}
    kept: list[dict[str, Any]] = []
    for record in records:
        if not isinstance(record, Mapping):
            continue
        opened = _opened_at(record)
        if opened is None or opened <= cutoff_ts:
            continue
        raw_bid_id = record.get("bid_id")
        if raw_bid_id is None:
            continue
        try:
            bid_id = int(str(raw_bid_id))
        except (TypeError, ValueError):
            continue
        if bid_id in excluded:
            continue
        kept.append(dict(record))
    return kept


def _kst_cutoff_from_now(now: datetime) -> pd.Timestamp:
    utc_naive = now.astimezone(UTC).replace(tzinfo=None) if now.tzinfo is not None else now
    return pd.Timestamp(kst_now(utc_naive))


def _version_timestamp_cutoff(slot_dir: Path, generation_id: str) -> pd.Timestamp | None:
    match = VERSION_TIMESTAMP_PATTERN.match(str(generation_id))
    if not match:
        return None
    try:
        created_utc = datetime.strptime(match.group(1), "%Y%m%d_%H%M%S_%f")
    except ValueError:
        return None
    return pd.Timestamp(kst_now(created_utc))


def generation_metadata(slot_dir: Path, generation_id: str) -> dict[str, Any] | None:
    return _read_json(Path(slot_dir) / "generations" / generation_id / "metadata.json")


def generation_training_cutoff(slot_dir: Path, generation_id: str) -> pd.Timestamp:
    metadata = generation_metadata(slot_dir, generation_id)
    if metadata and metadata.get("training_cutoff"):
        return _parse_cutoff(metadata["training_cutoff"])
    fallback = _version_timestamp_cutoff(slot_dir, generation_id)
    if fallback is not None:
        return fallback
    raise ValueError(f"세대 학습 종료 시각을 찾을 수 없습니다: {generation_id}")


def _pending_path(slot_dir: Path) -> Path:
    return Path(slot_dir) / PENDING_MARKER_NAME


def _state_path(slot_dir: Path) -> Path:
    return Path(slot_dir) / STATE_MARKER_NAME


def _load_pending(slot_dir: Path) -> dict[str, Any] | None:
    pending = _read_json(_pending_path(slot_dir))
    if not pending:
        return None
    if not pending.get("candidate_generation_id") or not pending.get("base_generation_id"):
        return None
    return pending


def _save_pending(slot_dir: Path, pending: Mapping[str, Any]) -> None:
    _write_json_atomic(_pending_path(slot_dir), pending)


def _clear_pending(slot_dir: Path) -> None:
    path = _pending_path(slot_dir)
    if path.exists():
        path.unlink()


def _update_state(slot_dir: Path, **updates: Any) -> None:
    state = _read_json(_state_path(slot_dir)) or {}
    state.update(updates)
    _write_json_atomic(_state_path(slot_dir), state)


def _recently_trained(slot_dir: Path, now: datetime) -> bool:
    state = _read_json(_state_path(slot_dir))
    if not state or not state.get("last_training_at"):
        return False
    try:
        last = _parse_cutoff(state["last_training_at"])
    except (TypeError, ValueError):
        return False
    reference = _kst_cutoff_from_now(now)
    return reference - last < pd.Timedelta(days=RETRAIN_INTERVAL_DAYS)


def _audit(
    *,
    version: str,
    result: str,
    action: str,
    audit_path: Path | str | None = None,
    reasons: Iterable[str] | None = None,
    details: Mapping[str, Any] | None = None,
) -> None:
    from src.ml.auto_promotion import record_core4_floor_retrain_audit

    record_core4_floor_retrain_audit(
        version=version,
        result=result,
        action=action,
        audit_path=audit_path,
        rejection_reasons=list(reasons or []),
        details=dict(details or {}),
    )


def _notification(
    title: str,
    lines: list[str],
    *,
    level: str = "info",
) -> dict[str, Any]:
    return {"title": title, "lines": lines, "level": level}


def _move_rejected(slot_dir: Path, generation_id: str) -> Path | None:
    source = Path(slot_dir) / "generations" / generation_id
    if not source.exists():
        return None
    target_root = Path(slot_dir) / REJECTED_DIR_NAME
    target_root.mkdir(parents=True, exist_ok=True)
    target = target_root / generation_id
    if target.exists():
        target = target_root / f"{generation_id}_{uuid.uuid4().hex[:6]}"
    shutil.move(str(source), str(target))
    return target


def _default_trainer(
    *,
    slot_dir: Path,
    training_cutoff: pd.Timestamp,
    session: Any,
    frame_builder: Callable[..., pd.DataFrame] | None = None,
    train_output_root: Path | None = None,
    **_kwargs: Any,
) -> dict[str, Any]:
    import sys

    if str(PROJECT_ROOT) not in sys.path:
        sys.path.insert(0, str(PROJECT_ROOT))
    from scripts.train_servc_core4_floor_model import train

    if frame_builder is None:
        from src.ml.core4_floor_frame import build_live_training_frame

        frame_builder = build_live_training_frame
    frame = frame_builder(session)
    output_root = (
        Path(train_output_root)
        if train_output_root is not None
        else Path(slot_dir) / WORK_DIR_NAME / "training"
    )
    tag = f"retrain_{training_cutoff.strftime('%Y%m%d_%H%M%S')}"
    return train(
        train_end_value=training_cutoff.isoformat(sep=" "),
        tag=tag,
        output_root=output_root,
        frame=frame,
        slot_dir=Path(slot_dir),
        write_live=False,
    )


def _floor_rate(sample: Mapping[str, Any]) -> float | None:
    from src.app.services.prediction_applicability import lowest_bid_floor_terms

    raw = sample.get("raw_data")
    if not isinstance(raw, Mapping):
        return None
    _code, rate = lowest_bid_floor_terms(dict(raw))
    if rate is None:
        return None
    try:
        value = float(rate)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) and value > 0.0 else None


def _stage_generation_slot(
    root: Path,
    source_slot: Path,
    generation_ids: Iterable[str],
    live_generation_id: str,
) -> Path:
    slot = root / MODEL_ID
    for generation_id in dict.fromkeys(generation_ids):
        source = source_slot / "generations" / generation_id
        if not (source / "metadata.json").is_file():
            raise FileNotFoundError(f"비교할 세대 메타데이터가 없습니다: {source}")
        dest = slot / "generations" / generation_id
        dest.mkdir(parents=True, exist_ok=True)
        for path in source.iterdir():
            if path.is_file():
                shutil.copy2(path, dest / path.name)
    publish_live(slot, live_generation_id)
    return slot


def _predict_request() -> Any:
    from starlette.requests import Request

    return Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/api/v1/predictions/predict-price",
            "headers": [],
        }
    )


def _call_floor_prediction(
    session: Any,
    bid_id: int,
    overrides: Mapping[str, Any] | None,
) -> dict[str, Any] | None:
    from src.app.api.v1 import predictions as predictions_module
    from src.app.core import config as app_config
    from src.app.schemas.predictions import PredictPriceRequest

    module: Any = predictions_module
    original_build = module.build_feature_dict
    original_quota = module.enforce_anonymous_api_quota
    original_flag = app_config.ML_CORE4_FLOOR_MODEL_ENABLED

    def _injected_build(request_data: dict[str, Any], session_arg: Any = None) -> dict[str, Any]:
        payload = {**request_data, **dict(overrides or {})}
        return original_build(payload, session_arg)

    module.build_feature_dict = _injected_build
    module.enforce_anonymous_api_quota = lambda request, user: None
    app_config.ML_CORE4_FLOOR_MODEL_ENABLED = True
    try:
        response = module.predict_price_api(
            PredictPriceRequest(bid_id=int(bid_id), user_price="0", selected_model=MODEL_ID),
            _predict_request(),
            db=session,
        )
    except Exception:
        return None
    finally:
        module.build_feature_dict = original_build
        module.enforce_anonymous_api_quota = original_quota
        app_config.ML_CORE4_FLOOR_MODEL_ENABLED = original_flag
    if getattr(response, "prediction_rate", None) is None:
        return None
    dumped = response.model_dump(mode="json")
    return dumped if isinstance(dumped, dict) else None


def collect_comparison_records(
    *,
    session: Any,
    slot_dir: Path,
    base_generation_id: str,
    candidate_generation_id: str,
    min_cutoff: pd.Timestamp,
    excluded_bid_ids: Iterable[int] | None = None,
    max_records: int = MAX_COMPARISON_RECORDS,
    **_kwargs: Any,
) -> dict[str, Any]:
    """두 세대를 운영 예측 API 로 호출해 학습 경계 뒤 짝 비교 표본을 만듭니다."""
    from src.ml.auto_promotion import (
        ModelRegistry,
        _restore_registry_model_root,
        _set_registry_model_root,
        collect_recent_won_bids,
        resolve_asof_overrides,
    )

    since = _parse_cutoff(min_cutoff).to_pydatetime()
    collected = collect_recent_won_bids(session, since=since, limit=100000)
    eligible = select_comparison_records(
        collected, cutoff=min_cutoff, excluded_bid_ids=excluded_bid_ids
    )
    targets: list[dict[str, Any]] = []
    for sample in eligible:
        if not sample.get("industry_keys"):
            continue
        floor = _floor_rate(sample)
        if floor is None:
            continue
        targets.append({**sample, "floor_rate": floor})
        if len(targets) >= max_records:
            break
    summary: dict[str, Any] = {
        "collected_count": len(collected),
        "eligible_count": len(eligible),
        "target_count": len(targets),
        "missing_by_reason": {},
        "api_error_count": 0,
    }
    if not targets:
        return {"records": [], "summary": summary}

    overrides_by_bid, excluded, reason_counts = resolve_asof_overrides(
        session, targets, category_code="Servc"
    )
    summary["missing_by_reason"].update(reason_counts)
    excluded_ids = {int(item["bid_id"]) for item in excluded}
    staged_targets = [sample for sample in targets if int(sample["bid_id"]) not in excluded_ids]
    if not staged_targets:
        return {"records": [], "summary": summary}

    work_root = Path(slot_dir) / WORK_DIR_NAME / "compare_tmp" / uuid.uuid4().hex[:10]
    work_root.mkdir(parents=True, exist_ok=True)
    base_predictions: dict[int, dict[str, Any]] = {}
    candidate_predictions: dict[int, dict[str, Any]] = {}
    original_root = None
    try:
        _stage_generation_slot(
            work_root,
            Path(slot_dir),
            [base_generation_id, candidate_generation_id],
            base_generation_id,
        )
        original_root = _set_registry_model_root(work_root)
        ModelRegistry.load_all_models(force=True)
        for sample in staged_targets:
            bid_id = int(sample["bid_id"])
            prediction = _call_floor_prediction(session, bid_id, overrides_by_bid.get(bid_id))
            if prediction is not None:
                base_predictions[bid_id] = prediction
        publish_live(work_root / MODEL_ID, candidate_generation_id)
        ModelRegistry.load_all_models(force=True)
        for sample in staged_targets:
            bid_id = int(sample["bid_id"])
            prediction = _call_floor_prediction(session, bid_id, overrides_by_bid.get(bid_id))
            if prediction is not None:
                candidate_predictions[bid_id] = prediction
    finally:
        if original_root is not None:
            try:
                _restore_registry_model_root(original_root)
                ModelRegistry.load_all_models(force=True)
            except Exception as exc:
                logger.warning("임시 모델 루트 복원에 실패했습니다: %s", exc)
        shutil.rmtree(work_root, ignore_errors=True)

    records: list[dict[str, Any]] = []
    api_error_count = 0
    for sample in staged_targets:
        bid_id = int(sample["bid_id"])
        base = base_predictions.get(bid_id)
        candidate = candidate_predictions.get(bid_id)
        if base is None or candidate is None:
            api_error_count += 1
            continue
        records.append(
            {
                "bid_id": bid_id,
                "opened_at": sample.get("opened_at"),
                "actual": float(sample["actual_rate"]),
                "floor_rate": sample["floor_rate"],
                "base": base,
                "new": candidate,
            }
        )
    summary["api_error_count"] = api_error_count
    summary["paired_count"] = len(records)
    return {"records": records, "summary": summary}


def _rollback_to_previous(
    slot_dir: Path,
    *,
    backup_root: Path,
    previous_generation_id: str | None,
    candidate_version: str,
    reason: str,
    audit_path: Path | str | None,
) -> dict[str, Any]:
    """이전 세대 파일은 남긴 채 서빙 포인터를 되돌리고 복구 결과를 기록합니다."""
    try:
        restored_strategy = "previous_generation"
        if (
            previous_generation_id
            and (slot_dir / "generations" / previous_generation_id / "metadata.json").is_file()
        ):
            promotion.publish_live(slot_dir, previous_generation_id)
            restored_version = previous_generation_id
        else:
            restored_strategy = "backup_snapshot"
            rollback_result = promotion.rollback(
                MODEL_ID,
                serving_dir=slot_dir.parent,
                backup_dir=backup_root,
                mark_auto_promoted=True,
            )
            restored_version = str(
                rollback_result.get("restored_version")
                or rollback_result.get("version")
                or previous_generation_id
                or ""
            )
    except Exception as exc:
        _audit(
            version=candidate_version,
            result="rollback_failed",
            action="rollback",
            audit_path=audit_path,
            reasons=[reason, str(exc)],
            details={"reason": reason, "error": str(exc)},
        )
        return {
            "status": "rollback_failed",
            "reason": reason,
            "error": str(exc),
            "notification": _notification(
                "ML 코어4 하한율 재학습 복구 실패",
                [f"버전: {candidate_version}", f"사유: {reason}", f"오류: {exc}"],
                level="error",
            ),
        }
    _audit(
        version=candidate_version,
        result="rolled_back",
        action="rollback",
        audit_path=audit_path,
        reasons=[reason],
        details={
            "reason": reason,
            "restored_version": restored_version,
            "restored_strategy": restored_strategy,
        },
    )
    return {
        "status": "rolled_back",
        "restored_version": restored_version,
        "restored_strategy": restored_strategy,
        "reason": reason,
        "notification": _notification(
            "ML 코어4 하한율 재학습 복구",
            [
                f"되돌린 버전: {restored_version or previous_generation_id or '-'}",
                f"폐기한 후보: {candidate_version}",
                f"사유: {reason}",
            ],
            level="warning",
        ),
    }


def _default_post_promotion_probe(
    *,
    slot_dir: Path,
    base_generation_id: str,
    candidate_generation_id: str,
    records: list[dict[str, Any]] | None = None,
    smoke_limit: int = 5,
    **_kwargs: Any,
) -> dict[str, Any]:
    """승격 직후 포인터·아티팩트·운영 예측 경로를 확인합니다."""
    reasons: list[str] = []
    active = promotion.active_generation_id(slot_dir)
    if active != candidate_generation_id:
        reasons.append("serving_pointer_mismatch")
    generation_dir = Path(slot_dir) / "generations" / candidate_generation_id
    if not (generation_dir / "metadata.json").is_file():
        reasons.append("candidate_metadata_missing")
    if not (generation_dir / "model.bin").is_file():
        reasons.append("candidate_model_missing")
    if reasons:
        return {"anomaly": True, "reasons": reasons}

    try:
        from src.ml.model_integrity import load_manifest, sha256_file

        manifest = load_manifest(generation_dir)
        if manifest is None:
            reasons.append("manifest_missing")
        else:
            files = manifest.get("files") if isinstance(manifest, Mapping) else None
            if not isinstance(files, Mapping) or not files:
                reasons.append("manifest_files_missing")
            else:
                for name, info in files.items():
                    expected = info.get("sha256") if isinstance(info, Mapping) else None
                    artifact = generation_dir / str(name)
                    if not artifact.is_file() or sha256_file(artifact) != expected:
                        reasons.append(f"manifest_hash_mismatch:{name}")
                        break
    except Exception as exc:
        reasons.append(f"manifest_invalid:{type(exc).__name__}")

    smoke_records = list(records or [])[: max(0, int(smoke_limit))]
    if smoke_records:
        try:
            from src.app.core.db import SessionLocal
            from src.ml.model_registry import ModelRegistry

            ModelRegistry.load_all_models(force=True)
            session = SessionLocal()
            try:
                for record in smoke_records:
                    response = _call_floor_prediction(session, int(record["bid_id"]), None)
                    if response is None:
                        reasons.append("smoke_api_error")
                        break
                    if response.get("prediction_rate") is None:
                        reasons.append("smoke_missing_prediction")
                        break
                    response_model_id = str(response.get("model_id") or "")
                    if response_model_id and response_model_id != MODEL_ID:
                        reasons.append("smoke_model_mismatch")
                        break
            finally:
                session.close()
        except Exception as exc:
            reasons.append(f"smoke_error:{type(exc).__name__}")
    return {"anomaly": bool(reasons), "reasons": reasons}


def _reject_pending(
    slot_dir: Path,
    pending: Mapping[str, Any],
    *,
    reasons: list[str],
    audit_path: Path | str | None,
    details: Mapping[str, Any] | None = None,
    move_generation: bool = True,
) -> dict[str, Any]:
    candidate_id = str(pending.get("candidate_generation_id"))
    if move_generation:
        _move_rejected(slot_dir, candidate_id)
    _clear_pending(slot_dir)
    _update_state(
        slot_dir,
        last_evaluated_at=datetime.now(UTC).isoformat(),
        last_outcome="reject",
        last_reason=",".join(reasons),
    )
    _audit(
        version=candidate_id,
        result="rejected",
        action="retrain_evaluate",
        audit_path=audit_path,
        reasons=reasons,
        details=details,
    )
    return {
        "status": "reject",
        "version": candidate_id,
        "reasons": reasons,
        "notification": _notification(
            "ML 코어4 하한율 재학습 후보 기각",
            [f"후보 버전: {candidate_id}", f"사유: {', '.join(reasons)}"],
            level="warning",
        ),
    }


def _live_pointer_generation_names(slot_dir: Path) -> set[str]:
    names: set[str] = set()
    for pointer_name in ("LIVE", "LIVE.local"):
        try:
            value = (slot_dir / pointer_name).read_text(encoding="utf-8").strip()
        except FileNotFoundError:
            continue
        if value:
            names.add(value)
    return names


def _cleanup_failed_generations(
    slot_dir: Path,
    preexisting_names: set[str],
) -> list[str]:
    """이번 실행이 새로 만든 불완전한 세대 폴더만 정리합니다."""
    try:
        generations_dir = slot_dir / "generations"
        if not generations_dir.is_dir():
            return []
        protected = set(preexisting_names) | _live_pointer_generation_names(slot_dir)
        active = promotion.active_generation_id(slot_dir)
        if active:
            protected.add(active)
        children = sorted(generations_dir.iterdir(), key=lambda path: path.name)
    except Exception as exc:
        logger.warning(
            "보호할 세대를 확인하지 못해 실패 세대 정리를 건너뜁니다: %s (%s)",
            slot_dir,
            exc,
            exc_info=True,
        )
        return []
    removed: list[str] = []
    for child in children:
        try:
            if child.name.startswith(".") or child.is_symlink() or not child.is_dir():
                continue
            if child.name in protected:
                continue
            if (child / "metadata.json").is_file():
                continue
            shutil.rmtree(child)
        except Exception as exc:
            logger.warning(
                "실패한 재학습 세대를 정리하지 못했습니다: %s (%s)",
                child,
                exc,
                exc_info=True,
            )
            continue
        removed.append(child.name)
    return removed


def run_core4_floor_retrain(
    *,
    slot_dir: Path | str | None = None,
    session: Any = None,
    enabled: bool | None = None,
    now: datetime | None = None,
    trainer: Callable[..., Mapping[str, Any]] | None = None,
    collector: Callable[..., Mapping[str, Any] | list[dict[str, Any]]] | None = None,
    post_promotion_probe: Callable[..., Mapping[str, Any]] | None = None,
    frame_builder: Callable[..., pd.DataFrame] | None = None,
    train_output_root: Path | str | None = None,
    audit_path: Path | str | None = None,
    force_train: bool = False,
) -> dict[str, Any]:
    """정기 재학습 1회: 후보 학습·대기 또는 기존 후보 짝 비교 승격·기각·복구."""
    if enabled is None:
        from src.app.core import config as app_config

        enabled = bool(app_config.ML_CORE4_FLOOR_MODEL_ENABLED)
    if not enabled:
        return {"status": "disabled", "reason": "ML_CORE4_FLOOR_MODEL_ENABLED=false"}

    slot = Path(slot_dir) if slot_dir is not None else default_slot_dir()
    now_value = now or datetime.now(UTC)
    pending = _load_pending(slot)

    if pending is None:
        if not force_train and _recently_trained(slot, now_value):
            return {"status": "fresh", "reason": "retrain_interval_not_elapsed"}
        base_generation_id = promotion.active_generation_id(slot)
        if not base_generation_id:
            return {"status": "failed", "reason": "serving_generation_missing"}
        training_cutoff = _kst_cutoff_from_now(now_value)
        generations_dir = slot / "generations"
        preexisting_generation_names = (
            {child.name for child in generations_dir.iterdir() if child.is_dir()}
            if generations_dir.is_dir()
            else set()
        )
        trainer_fn = trainer or _default_trainer
        try:
            trained = dict(
                trainer_fn(
                    slot_dir=slot,
                    training_cutoff=training_cutoff,
                    session=session,
                    frame_builder=frame_builder,
                    train_output_root=Path(train_output_root)
                    if train_output_root is not None
                    else slot / WORK_DIR_NAME / "training",
                )
            )
            version = str(trained.get("version") or "")
            if not version:
                raise RuntimeError("재학습 결과에 후보 버전이 없습니다.")
            generation_dir = Path(trained.get("generation_dir") or slot / "generations" / version)
            if not (generation_dir / "metadata.json").is_file():
                raise FileNotFoundError(f"후보 세대 메타데이터가 없습니다: {generation_dir}")
        except Exception:
            try:
                _cleanup_failed_generations(slot, preexisting_generation_names)
            except Exception as exc:
                logger.warning(
                    "실패한 재학습 세대 정리 중 오류가 발생했습니다: %s",
                    exc,
                    exc_info=True,
                )
            raise
        write_manifest(generation_dir)
        candidate_cutoff = generation_training_cutoff(slot, version)

        excluded_ids: list[int] = []
        for value in trained.get("training_bid_ids") or []:
            try:
                excluded_ids.append(int(value))
            except (TypeError, ValueError):
                continue
        pending = {
            "candidate_generation_id": version,
            "candidate_version": version,
            "base_generation_id": base_generation_id,
            "base_training_cutoff": str(generation_training_cutoff(slot, base_generation_id)),
            "candidate_training_cutoff": str(candidate_cutoff),
            "created_at": now_value.isoformat(),
            "training_rows": int(trained.get("training_rows") or 0),
            "excluded_bid_ids": sorted(set(excluded_ids)),
        }
        _save_pending(slot, pending)
        _update_state(
            slot,
            last_training_at=str(training_cutoff),
            last_version=version,
            last_outcome="trained",
        )
        _audit(
            version=version,
            result="trained",
            action="retrain",
            audit_path=audit_path,
            details={
                "base_generation_id": base_generation_id,
                "training_cutoff": str(training_cutoff),
                "training_rows": pending["training_rows"],
            },
        )

    candidate_id = str(pending["candidate_generation_id"])
    base_id = str(pending["base_generation_id"])
    current_base = promotion.active_generation_id(slot)
    if current_base != base_id:
        return _reject_pending(
            slot,
            pending,
            reasons=["base_generation_changed"],
            audit_path=audit_path,
            details={"pending_base": base_id, "current_base": current_base},
        )

    min_cutoff = resolve_comparison_cutoff(
        pending.get("base_training_cutoff") or generation_training_cutoff(slot, base_id),
        pending.get("candidate_training_cutoff") or generation_training_cutoff(slot, candidate_id),
    )
    collector_fn = collector or collect_comparison_records
    collected = collector_fn(
        session=session,
        slot_dir=slot,
        base_generation_id=base_id,
        candidate_generation_id=candidate_id,
        min_cutoff=min_cutoff,
        excluded_bid_ids=pending.get("excluded_bid_ids") or [],
        max_records=MAX_COMPARISON_RECORDS,
    )
    if isinstance(collected, Mapping):
        raw_records = list(collected.get("records") or [])
        collection_summary = dict(collected.get("summary") or {})
    else:
        raw_records = list(collected or [])
        collection_summary = {}
    records = select_comparison_records(
        raw_records,
        cutoff=min_cutoff,
        excluded_bid_ids=pending.get("excluded_bid_ids") or [],
    )

    from src.ml.auto_promotion import evaluate_core4_floor_retrain_gate

    gate = evaluate_core4_floor_retrain_gate(records)
    metrics = dict(gate.get("metrics") or {})
    metrics["comparison_cutoff"] = str(min_cutoff)
    metrics["collection"] = collection_summary
    reasons = list(gate.get("reasons") or [])

    if gate["status"] == "wait":
        _update_state(
            slot,
            last_evaluated_at=now_value.isoformat(),
            last_outcome="wait",
            last_reason=",".join(reasons),
        )
        _audit(
            version=candidate_id,
            result="waiting",
            action="retrain_evaluate",
            audit_path=audit_path,
            reasons=reasons,
            details={"metrics": metrics, "base_generation_id": base_id},
        )
        return {
            "status": "wait",
            "version": candidate_id,
            "base_generation_id": base_id,
            "metrics": metrics,
            "reasons": reasons,
        }

    if gate["status"] == "reject":
        return _reject_pending(
            slot,
            pending,
            reasons=reasons,
            audit_path=audit_path,
            details={"metrics": metrics, "base_generation_id": base_id},
        )

    backup_root = slot / BACKUP_DIR_NAME
    backup_dest = backup_root / slot.name
    try:
        promotion._snapshot_directory(promotion.resolve_serving_tree(slot), backup_dest)
    except Exception as exc:
        return _reject_pending(
            slot,
            pending,
            reasons=[f"backup_failed:{type(exc).__name__}"],
            audit_path=audit_path,
            details={"metrics": metrics, "error": str(exc)},
            move_generation=False,
        )

    try:
        publish_live(slot, candidate_id)
    except Exception as exc:
        rollback = _rollback_to_previous(
            slot,
            backup_root=backup_root,
            previous_generation_id=base_id,
            candidate_version=candidate_id,
            reason=f"swap_failed:{type(exc).__name__}",
            audit_path=audit_path,
        )
        _clear_pending(slot)
        _update_state(
            slot,
            last_evaluated_at=now_value.isoformat(),
            last_outcome=rollback["status"],
            last_reason=str(exc),
        )
        rollback.setdefault("version", candidate_id)
        rollback["version"] = candidate_id
        return rollback

    probe_fn = post_promotion_probe or _default_post_promotion_probe
    try:
        probe_result = dict(
            probe_fn(
                slot_dir=slot,
                base_generation_id=base_id,
                candidate_generation_id=candidate_id,
                records=records,
            )
        )
    except Exception as exc:
        probe_result = {
            "anomaly": True,
            "reasons": [f"probe_error:{type(exc).__name__}"],
            "error": str(exc),
        }
    if probe_result.get("anomaly"):
        anomaly_reasons = [str(item) for item in (probe_result.get("reasons") or [])]
        reason = ",".join(anomaly_reasons) or str(
            probe_result.get("reason") or "post_promotion_anomaly"
        )
        rollback = _rollback_to_previous(
            slot,
            backup_root=backup_root,
            previous_generation_id=base_id,
            candidate_version=candidate_id,
            reason=reason,
            audit_path=audit_path,
        )
        _clear_pending(slot)
        _update_state(
            slot,
            last_evaluated_at=now_value.isoformat(),
            last_outcome=rollback["status"],
            last_reason=reason,
        )
        rollback["version"] = candidate_id
        return rollback

    _clear_pending(slot)
    _write_json_atomic(
        slot / LAST_PROMOTION_MARKER_NAME,
        {
            "previous_generation_id": base_id,
            "promoted_generation_id": candidate_id,
            "promoted_at": now_value.isoformat(),
            "base_training_cutoff": str(pending.get("base_training_cutoff") or ""),
            "candidate_training_cutoff": str(pending.get("candidate_training_cutoff") or ""),
        },
    )
    _update_state(
        slot,
        last_evaluated_at=now_value.isoformat(),
        last_promoted_at=now_value.isoformat(),
        last_promoted_version=candidate_id,
        last_outcome="promoted",
        last_reason="",
    )
    _audit(
        version=candidate_id,
        result="promoted",
        action="retrain_evaluate",
        audit_path=audit_path,
        details={"previous_generation_id": base_id, "metrics": metrics},
    )
    return {
        "status": "promoted",
        "version": candidate_id,
        "serving_version": candidate_id,
        "previous_version": base_id,
        "metrics": metrics,
        "reasons": [],
        "notification": _notification(
            "ML 코어4 하한율 재학습 승격",
            [
                f"이전 세대: {base_id}",
                f"새 세대: {candidate_id}",
                f"비교 표본: {metrics.get('n', 0)}건",
            ],
            level="info",
        ),
    }
