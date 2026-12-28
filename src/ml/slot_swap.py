"""모델 슬롯 하나의 불변 세대 교체와 복구를 처리하는 공용 엔진입니다.

엔진은 모델 종류를 모르고 슬롯 경로, 모델 이름, 적재 확인 함수, 감사 기록 함수,
시계를 인자로 받습니다. 세대 폴더(slot/generations/<id>)와 포인터(LIVE.local 우선,
LIVE)의 해석·기록 규칙은 serving_tree, promotion, model_integrity 의 기존 함수를
그대로 사용합니다. 세대 폴더를 지우거나 매니페스트를 다시 봉인하지 않습니다.
"""

from __future__ import annotations

import hashlib
import json
import os
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Any, NamedTuple, NoReturn

from src.app.core.timeutil import utcnow
from src.ml.model_integrity import (
    MANIFEST_FILENAME,
    ModelIntegrityError,
    load_manifest,
    resolve_artifact_path,
    sha256_file,
)
from src.ml.promotion import active_generation_id, publish_live
from src.ml.serving_tree import GENERATIONS_DIRNAME

__all__ = [
    "AuditRecordingError",
    "EvidenceError",
    "GenerationVerificationError",
    "RollbackFailedError",
    "RollbackUnavailableError",
    "SlotLockError",
    "SlotSwapError",
    "SwapRecordError",
    "UnexpectedPointerError",
    "UnfinishedAttemptError",
    "resume_swap",
    "rollback_to_previous",
    "serving_usability",
    "slot_lock",
    "swap_generation",
    "verify_generation",
]

SWAP_RECORD_FILENAME = "slot_swap_record.json"
LOCK_FILENAME = ".slot_swap.lock"
RECORD_SCHEMA = "slot_swap_record_v1"

STAGE_INTENT = "intent"
STAGE_PUBLISHED = "published"
STAGE_PROMOTED = "promoted"
STAGE_ROLLED_BACK = "rolled_back"
STAGE_ABORTED = "aborted"
STAGE_ROLLBACK_FAILED = "rollback_failed"
STAGES = frozenset(
    {
        STAGE_INTENT,
        STAGE_PUBLISHED,
        STAGE_PROMOTED,
        STAGE_ROLLED_BACK,
        STAGE_ABORTED,
        STAGE_ROLLBACK_FAILED,
    }
)
FINAL_STAGES = frozenset({STAGE_PROMOTED, STAGE_ROLLED_BACK, STAGE_ABORTED, STAGE_ROLLBACK_FAILED})
UNFINISHED_STAGES = frozenset({STAGE_INTENT, STAGE_PUBLISHED})
APPROVED_VERDICT = "approved"
EVIDENCE_FIELDS = [
    "champion_generation",
    "champion_checksum",
    "challenger_generation",
    "challenger_checksum",
    "sample_hash",
    "code_commit",
    "decided_at",
    "verdict",
    "stats_summary",
]
RECORD_FIELDS = [
    "attempt",
    "previous_generation",
    "previous_checksum",
    "candidate_generation",
    "candidate_checksum",
    "evidence_hash",
    "stage",
    "result",
    "audit_recorded",
    "usage_blocked",
    "created_at",
    "updated_at",
    "rolled_back_candidates",
    "rolled_back_generations",
]

LoadCheck = Callable[[Path, str], str]
AuditRecorder = Callable[[dict[str, Any]], Any]
Clock = Callable[[], str]


class _Ctx(NamedTuple):
    slot: Path
    model: str
    load: LoadCheck
    audit: AuditRecorder
    clock: Clock


class SlotSwapError(RuntimeError):
    """슬롯 교체 엔진의 공통 오류입니다."""


class SlotLockError(SlotSwapError): ...


class GenerationVerificationError(SlotSwapError): ...


class SwapRecordError(SlotSwapError): ...


class EvidenceError(SlotSwapError): ...


class UnfinishedAttemptError(SlotSwapError): ...


class UnexpectedPointerError(SlotSwapError): ...


class RollbackFailedError(SlotSwapError): ...


class RollbackUnavailableError(SlotSwapError): ...


class AuditRecordingError(SlotSwapError): ...


def _default_clock() -> str:
    return utcnow().isoformat()


def _lock_call(fd: int, acquire: bool) -> None:
    if os.name == "nt":
        import msvcrt

        os.lseek(fd, 0, os.SEEK_SET)
        mode = msvcrt.LK_NBLCK if acquire else msvcrt.LK_UNLCK  # type: ignore[attr-defined]
        msvcrt.locking(fd, mode, 1)  # type: ignore[attr-defined]
        return
    import fcntl

    flag = (fcntl.LOCK_EX | fcntl.LOCK_NB) if acquire else fcntl.LOCK_UN
    fcntl.flock(fd, flag)


def _lock_nonblocking(fd: int) -> None:
    try:
        _lock_call(fd, True)
    except OSError as exc:
        raise BlockingIOError(str(exc)) from exc


def _unlock(fd: int) -> None:
    _lock_call(fd, False)


@contextmanager
def slot_lock(slot: Path | str) -> Iterator[Path]:
    """슬롯 하나에 대한 프로세스 간 배타 잠금을 잡습니다."""
    slot_path = Path(slot)
    try:
        slot_path.mkdir(parents=True, exist_ok=True)
        handle = (slot_path / LOCK_FILENAME).open("a+", encoding="utf-8")
    except OSError as exc:
        raise SlotLockError(f"슬롯 잠금 파일을 열 수 없습니다: {slot_path}: {exc}") from exc
    try:
        handle.seek(0)
        _lock_nonblocking(handle.fileno())
        with suppress(OSError):
            handle.seek(0)
            handle.truncate()
            handle.write(f"pid={os.getpid()} started={utcnow().isoformat()}\n")
            handle.flush()
        yield slot_path
    except BlockingIOError as exc:
        raise SlotLockError(f"슬롯 잠금을 잡지 못했습니다: {slot_path}") from exc
    finally:
        with suppress(OSError):
            _unlock(handle.fileno())
        handle.close()


def _record_path(slot_path: Path) -> Path:
    return slot_path / SWAP_RECORD_FILENAME


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        with tmp.open("w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        with suppress(OSError):
            tmp.unlink()
        raise


def _read_record(slot_path: Path) -> dict[str, Any] | None:
    path = _record_path(slot_path)
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError) as exc:
        raise SwapRecordError(f"교체 기록을 읽을 수 없습니다: {path}: {exc}") from exc
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise SwapRecordError(f"교체 기록이 JSON 이 아닙니다: {path}: {exc}") from exc
    if not isinstance(data, dict) or data.get("schema") != RECORD_SCHEMA:
        raise SwapRecordError(f"교체 기록 스키마가 올바르지 않습니다: {path}")
    missing = [field for field in RECORD_FIELDS if field not in data]
    if missing:
        raise SwapRecordError(f"교체 기록 필드가 없습니다: {missing}")
    attempt = data["attempt"]
    if not isinstance(attempt, int) or isinstance(attempt, bool) or attempt < 1:
        raise SwapRecordError("교체 기록의 시도 번호가 올바르지 않습니다")
    if data["stage"] not in STAGES:
        raise SwapRecordError(f"교체 기록의 단계가 올바르지 않습니다: {data['stage']!r}")
    if not all(isinstance(data[key], bool) for key in ("audit_recorded", "usage_blocked")):
        raise SwapRecordError("교체 기록의 불리언 표시가 올바르지 않습니다")
    for key in ("rolled_back_candidates", "rolled_back_generations"):
        if not isinstance(data[key], list):
            raise SwapRecordError("교체 기록의 되돌림 이력 형식이 올바르지 않습니다")
    return data


def _write_record(slot_path: Path, record: dict[str, Any]) -> None:
    _atomic_write_json(_record_path(slot_path), record)


def _is_unfinished(record: dict[str, Any]) -> bool:
    stage = record["stage"]
    return (
        stage in UNFINISHED_STAGES or stage == STAGE_ROLLBACK_FAILED or not record["audit_recorded"]
    )


def _generation_dir(slot_path: Path, generation_id: str) -> Path:
    if not isinstance(generation_id, str) or not generation_id:
        raise GenerationVerificationError("세대 ID 가 비었습니다")
    base = slot_path / GENERATIONS_DIRNAME
    try:
        gen_dir = resolve_artifact_path(base, generation_id)
    except ModelIntegrityError as exc:
        raise GenerationVerificationError(str(exc)) from exc
    if not gen_dir.is_dir():
        raise GenerationVerificationError(f"세대 폴더가 없습니다: {generation_id}")
    return gen_dir


def _content_checksum(gen_dir: Path, files: list[Path]) -> str:
    digest = hashlib.sha256()
    for path in sorted(files, key=lambda item: item.relative_to(gen_dir).as_posix()):
        try:
            relative = path.relative_to(gen_dir).as_posix()
            file_hash = sha256_file(path)
        except OSError as exc:
            raise GenerationVerificationError(
                f"세대 파일을 읽을 수 없습니다: {path}: {exc}"
            ) from exc
        name_bytes = relative.encode("utf-8")
        digest.update(len(name_bytes).to_bytes(4, "big"))
        digest.update(name_bytes)
        digest.update(bytes.fromhex(file_hash))
    return digest.hexdigest()


def verify_generation(slot: Path | str, generation_id: str) -> dict[str, Any]:
    """세대 폴더의 모든 파일이 서명된 매니페스트와 정확히 일치하는지 확인합니다."""
    gen_dir = _generation_dir(Path(slot), generation_id)
    try:
        manifest = load_manifest(gen_dir)
    except ModelIntegrityError as exc:
        raise GenerationVerificationError(f"매니페스트 검증 실패: {exc}") from exc
    files = manifest.get("files") if manifest else None
    if not isinstance(files, dict) or not files or "metadata.json" not in files:
        raise GenerationVerificationError(f"매니페스트가 없거나 올바르지 않습니다: {generation_id}")
    try:
        actual_files = sorted(path for path in gen_dir.rglob("*") if path.is_file())
    except OSError as exc:
        raise GenerationVerificationError(
            f"세대 폴더를 읽을 수 없습니다: {gen_dir}: {exc}"
        ) from exc
    actual_names = {
        rel
        for path in actual_files
        if (rel := path.relative_to(gen_dir).as_posix()) != MANIFEST_FILENAME
    }
    expected_names = set(files)
    if actual_names != expected_names:
        missing = sorted(expected_names - actual_names)
        extra = sorted(actual_names - expected_names)
        raise GenerationVerificationError(
            f"세대 파일 집합이 매니페스트와 다릅니다: missing={missing} extra={extra}"
        )
    for name, entry in files.items():
        if not isinstance(entry, dict) or not isinstance(entry.get("sha256"), str):
            raise GenerationVerificationError(f"매니페스트 항목 형식이 올바르지 않습니다: {name}")
        try:
            actual_hash = sha256_file(resolve_artifact_path(gen_dir, name))
        except (ModelIntegrityError, OSError, ValueError) as exc:
            raise GenerationVerificationError(
                f"세대 파일을 읽을 수 없습니다: {name}: {exc}"
            ) from exc
        if actual_hash != entry["sha256"]:
            raise GenerationVerificationError(f"세대 파일 체크섬이 매니페스트와 다릅니다: {name}")
    return {
        "generation_id": generation_id,
        "content_checksum": _content_checksum(gen_dir, actual_files),
        "files": sorted(expected_names),
    }


def _canonical_hash(payload: dict[str, Any]) -> str:
    canonical = json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def _validate_evidence(evidence: dict[str, Any]) -> str:
    if not isinstance(evidence, dict):
        raise EvidenceError("교체 증거가 사전이 아닙니다")
    for field in EVIDENCE_FIELDS:
        value = evidence.get(field)
        if field == "stats_summary":
            if not value:
                raise EvidenceError("교체 증거 필드가 비었습니다: stats_summary")
            continue
        if not isinstance(value, str) or not value.strip():
            raise EvidenceError(f"교체 증거 필드가 비었습니다: {field}")
    if evidence.get("verdict") != APPROVED_VERDICT:
        raise EvidenceError(f"판정이 통과가 아닙니다: {evidence.get('verdict')!r}")
    return _canonical_hash(evidence)


def _load_matches(ctx: _Ctx, expected: str) -> bool:
    try:
        loaded = ctx.load(ctx.slot, ctx.model)
    except Exception:
        return False
    return str(loaded) == expected


def _audit_entry(record: dict[str, Any], model_name: str, result: str) -> dict[str, Any]:
    return {
        "audit_key": f"{model_name}:{record['attempt']}",
        "model_name": model_name,
        "attempt": record["attempt"],
        "previous_generation": record["previous_generation"],
        "candidate_generation": record["candidate_generation"],
        "previous_checksum": record["previous_checksum"],
        "candidate_checksum": record["candidate_checksum"],
        "evidence_hash": record["evidence_hash"],
        "result": result,
    }


def _record_audit_once(ctx: _Ctx, record: dict[str, Any]) -> None:
    try:
        result = str(record["result"] or record["stage"])
        ctx.audit(_audit_entry(record, ctx.model, result))
    except Exception as exc:
        raise AuditRecordingError(f"감사 기록에 실패했습니다: {exc}") from exc
    record["audit_recorded"] = True
    record["updated_at"] = ctx.clock()
    _write_record(ctx.slot, record)


def _finalize_stage(
    ctx: _Ctx,
    record: dict[str, Any],
    stage: str,
    *,
    blocked: bool = False,
    reason: str = "",
) -> None:
    record["stage"] = stage
    record["result"] = stage
    record["audit_recorded"] = False
    record["usage_blocked"] = blocked
    record["blocked_reason"] = reason
    record["updated_at"] = ctx.clock()
    _write_record(ctx.slot, record)
    _record_audit_once(ctx, record)


def _fail_rollback(ctx: _Ctx, record: dict[str, Any], reason: str) -> NoReturn:
    with suppress(AuditRecordingError):
        _finalize_stage(ctx, record, STAGE_ROLLBACK_FAILED, blocked=True, reason=reason)
    raise RollbackFailedError(reason)


def _mark_candidate_rolled_back(record: dict[str, Any]) -> None:
    candidate = record["candidate_generation"]
    candidate_checksum = record["candidate_checksum"]
    evidence_hash = record["evidence_hash"]
    if candidate not in record["rolled_back_generations"]:
        record["rolled_back_generations"].append(candidate)
    already = any(
        isinstance(entry, dict)
        and entry.get("checksum") == candidate_checksum
        and entry.get("evidence_hash") == evidence_hash
        for entry in record["rolled_back_candidates"]
    )
    if not already:
        record["rolled_back_candidates"].append(
            {
                "generation": candidate,
                "checksum": candidate_checksum,
                "evidence_hash": evidence_hash,
            }
        )


def _rollback(ctx: _Ctx, record: dict[str, Any]) -> None:
    previous = record["previous_generation"]
    previous_checksum = record["previous_checksum"]
    if previous in record["rolled_back_generations"]:
        _fail_rollback(ctx, record, "직전 세대가 이미 되돌림 이력이 있습니다")
    try:
        info = verify_generation(ctx.slot, previous)
    except GenerationVerificationError as exc:
        _fail_rollback(ctx, record, f"직전 세대 확인 실패: {exc}")
    if info["content_checksum"] != previous_checksum:
        _fail_rollback(ctx, record, "직전 세대 체크섬이 기록과 다릅니다")
    if active_generation_id(ctx.slot) != previous:
        publish_live(ctx.slot, previous)
    if not _load_matches(ctx, previous):
        _fail_rollback(ctx, record, "직전 세대 적재 확인에 실패했습니다")
    _mark_candidate_rolled_back(record)
    _finalize_stage(ctx, record, STAGE_ROLLED_BACK)


def _result(record: dict[str, Any], *, resumed: bool) -> dict[str, Any]:
    return {
        "resumed": resumed,
        "attempt": record["attempt"],
        "stage": record["stage"],
        "result": record["result"] or record["stage"],
        "audit_recorded": bool(record["audit_recorded"]),
        "usage_blocked": bool(record["usage_blocked"]),
        "blocked_reason": str(record.get("blocked_reason") or ""),
        "previous_generation": record["previous_generation"],
        "candidate_generation": record["candidate_generation"],
    }


def _check_history_allows(record: dict[str, Any] | None, checksum: str, evidence_hash: str) -> None:
    if record is None:
        return
    for entry in record.get("rolled_back_candidates", []):
        if not isinstance(entry, dict):
            continue
        if entry.get("checksum") == checksum and entry.get("evidence_hash") == evidence_hash:
            raise EvidenceError("되돌려진 적 있는 후보 체크섬과 같은 증거입니다")


def swap_generation(
    slot: Path | str,
    *,
    model_name: str,
    evidence: dict[str, Any],
    load_check: LoadCheck,
    record_audit: AuditRecorder,
    clock: Clock = _default_clock,
) -> dict[str, Any]:
    """증거를 결속해 후보 세대를 공개하고 실제 적재를 확인한 뒤 결과를 기록합니다."""
    slot_path = Path(slot)
    ctx = _Ctx(slot_path, model_name, load_check, record_audit, clock)
    with slot_lock(slot_path):
        record = _read_record(slot_path)
        if record is not None and _is_unfinished(record):
            raise UnfinishedAttemptError("미완료 교체 시도가 있어 먼저 재개해야 합니다")
        evidence_hash = _validate_evidence(evidence)
        previous = str(evidence["champion_generation"])
        candidate = str(evidence["challenger_generation"])
        if previous == candidate:
            raise EvidenceError("기준 세대와 후보 세대가 같습니다")
        current_pointer = active_generation_id(slot_path)
        if not current_pointer:
            raise EvidenceError("현재 서빙 포인터가 가리키는 세대가 없습니다")
        if current_pointer != previous:
            raise EvidenceError("현재 포인터가 증거의 기준 세대와 다릅니다")
        try:
            candidate_info = verify_generation(slot_path, candidate)
        except GenerationVerificationError as exc:
            raise EvidenceError(f"후보 세대 확인 실패: {exc}") from exc
        if candidate_info["content_checksum"] != evidence["challenger_checksum"]:
            raise EvidenceError("후보 세대 체크섬이 증거와 다릅니다")
        try:
            previous_info = verify_generation(slot_path, previous)
        except GenerationVerificationError as exc:
            raise EvidenceError(f"기준 세대 확인 실패: {exc}") from exc
        if previous_info["content_checksum"] != evidence["champion_checksum"]:
            raise EvidenceError("기준 세대 체크섬이 증거와 다릅니다")
        _check_history_allows(record, candidate_info["content_checksum"], evidence_hash)

        now = clock()
        attempt = (int(record["attempt"]) + 1) if record is not None else 1
        new_record: dict[str, Any] = {
            "schema": RECORD_SCHEMA,
            "model_name": model_name,
            "attempt": attempt,
            "previous_generation": previous,
            "previous_checksum": previous_info["content_checksum"],
            "candidate_generation": candidate,
            "candidate_checksum": candidate_info["content_checksum"],
            "evidence_hash": evidence_hash,
            "stage": STAGE_INTENT,
            "result": "",
            "audit_recorded": False,
            "usage_blocked": False,
            "blocked_reason": "",
            "created_at": now,
            "updated_at": now,
            "rolled_back_candidates": list(record["rolled_back_candidates"]) if record else [],
            "rolled_back_generations": list(record["rolled_back_generations"]) if record else [],
        }
        _write_record(slot_path, new_record)
        publish_live(slot_path, candidate)
        new_record["stage"] = STAGE_PUBLISHED
        new_record["updated_at"] = clock()
        _write_record(slot_path, new_record)
        if _load_matches(ctx, candidate):
            _finalize_stage(ctx, new_record, STAGE_PROMOTED)
            return _result(new_record, resumed=False)
        _rollback(ctx, new_record)
        return _result(new_record, resumed=False)


def resume_swap(
    slot: Path | str,
    *,
    model_name: str,
    load_check: LoadCheck,
    record_audit: AuditRecorder,
    clock: Clock = _default_clock,
) -> dict[str, Any]:
    """미완료 교체 시도를 기록과 포인터로 판단해 마무리하거나 되돌립니다."""
    slot_path = Path(slot)
    ctx = _Ctx(slot_path, model_name, load_check, record_audit, clock)
    with slot_lock(slot_path):
        record = _read_record(slot_path)
        if record is None:
            return {
                "resumed": False,
                "attempt": 0,
                "stage": "",
                "result": "",
                "audit_recorded": False,
                "usage_blocked": False,
                "blocked_reason": "",
            }
        stage = record["stage"]
        if stage not in UNFINISHED_STAGES and stage != STAGE_ROLLBACK_FAILED:
            if record["audit_recorded"]:
                return _result(record, resumed=False)
            expected = (
                record["candidate_generation"]
                if stage == STAGE_PROMOTED
                else record["previous_generation"]
            )
            if active_generation_id(slot_path) != expected:
                raise UnexpectedPointerError("완료된 기록의 포인터가 예상 세대와 다릅니다")
            _record_audit_once(ctx, record)
            return _result(record, resumed=True)
        if stage == STAGE_ROLLBACK_FAILED:
            _rollback(ctx, record)
            return _result(record, resumed=True)
        pointer = active_generation_id(slot_path)
        previous = record["previous_generation"]
        candidate = record["candidate_generation"]
        if pointer not in (previous, candidate):
            raise UnexpectedPointerError(
                f"진행 중 기록의 포인터가 기준·후보 세대 밖입니다: {pointer!r}"
            )
        if stage == STAGE_INTENT and pointer == previous:
            _finalize_stage(ctx, record, STAGE_ABORTED)
            return _result(record, resumed=True)
        if pointer == previous:
            _rollback(ctx, record)
            return _result(record, resumed=True)
        candidate_ok = False
        try:
            info = verify_generation(slot_path, candidate)
            candidate_ok = info["content_checksum"] == record["candidate_checksum"]
        except GenerationVerificationError:
            candidate_ok = False
        if candidate_ok and _load_matches(ctx, candidate):
            _finalize_stage(ctx, record, STAGE_PROMOTED)
            return _result(record, resumed=True)
        _rollback(ctx, record)
        return _result(record, resumed=True)


def _begin_manual_recovery(ctx: _Ctx, record: dict[str, Any]) -> None:
    record["stage"] = STAGE_ROLLBACK_FAILED
    record["result"] = STAGE_ROLLBACK_FAILED
    record["audit_recorded"] = False
    record["usage_blocked"] = True
    record["blocked_reason"] = "수동 복구 진행 중"
    record["updated_at"] = ctx.clock()
    _write_record(ctx.slot, record)


def rollback_to_previous(
    slot: Path | str,
    *,
    model_name: str,
    load_check: LoadCheck,
    record_audit: AuditRecorder,
    clock: Clock = _default_clock,
) -> dict[str, Any]:
    """기록에 남은 직전 세대로 수동 복구합니다. 포인터만 바꿉니다."""
    slot_path = Path(slot)
    ctx = _Ctx(slot_path, model_name, load_check, record_audit, clock)
    with slot_lock(slot_path):
        record = _read_record(slot_path)
        if record is None:
            raise RollbackUnavailableError("교체 기록이 없어 직전 세대를 알 수 없습니다")
        stage = record["stage"]
        pointer = active_generation_id(slot_path)
        previous = record["previous_generation"]
        if stage in (STAGE_ROLLED_BACK, STAGE_ABORTED) and pointer == previous:
            if record["audit_recorded"]:
                return _result(record, resumed=False)
            _record_audit_once(ctx, record)
            return _result(record, resumed=True)
        if stage == STAGE_PROMOTED:
            if pointer != record["candidate_generation"]:
                raise UnexpectedPointerError("승격 기록의 포인터가 후보 세대와 다릅니다")
            if not record["audit_recorded"]:
                _record_audit_once(ctx, record)
            record["attempt"] = int(record["attempt"]) + 1
            record["created_at"] = ctx.clock()
            _begin_manual_recovery(ctx, record)
        elif stage in UNFINISHED_STAGES:
            _begin_manual_recovery(ctx, record)
        _rollback(ctx, record)
        return _result(record, resumed=True)


def _unusable(generation: str, reason: str) -> dict[str, Any]:
    return {"usable": False, "reason": reason, "generation": generation}


def serving_usability(slot: Path | str, *, model_name: str = "") -> dict[str, Any]:
    """현재 포인터 세대를 서빙에 써도 되는지 읽기 전용으로 알려줍니다."""
    del model_name
    slot_path = Path(slot)
    generation = active_generation_id(slot_path)
    if not generation:
        return _unusable("", "no_valid_pointer")
    try:
        record = _read_record(slot_path)
    except SwapRecordError:
        return _unusable(generation, "record_unreadable_or_corrupt")
    if record is not None:
        stage = record["stage"]
        if record["usage_blocked"] or stage == STAGE_ROLLBACK_FAILED:
            reason = str(record.get("blocked_reason") or "rollback_failed")
            return _unusable(generation, f"rollback_failed: {reason}")
        if stage in UNFINISHED_STAGES:
            return _unusable(generation, "swap_in_progress")
        if stage == STAGE_PROMOTED and generation != record["candidate_generation"]:
            return _unusable(generation, "pointer_mismatch")
        if (
            stage in (STAGE_ROLLED_BACK, STAGE_ABORTED)
            and generation != record["previous_generation"]
        ):
            return _unusable(generation, "pointer_mismatch")
        if not record["audit_recorded"]:
            return _unusable(generation, "audit_unrecorded")
    try:
        info = verify_generation(slot_path, generation)
    except GenerationVerificationError as exc:
        return _unusable(generation, f"generation_invalid: {exc}")
    if record is not None:
        expected = (
            record["candidate_checksum"]
            if record["stage"] == STAGE_PROMOTED
            else record["previous_checksum"]
        )
        if expected and info["content_checksum"] != expected:
            return _unusable(generation, "checksum_mismatch")
    return {"usable": True, "reason": "", "generation": generation}
