"""모델 슬롯 하나의 불변 세대 교체와 복구를 처리하는 공용 엔진입니다.

감사 수신자는 같은 audit_key 의 첫 기록만 남겨야 합니다. 감사를 보낸 뒤 기록에서 빼기 전에 중단되면 같은 사건을 다시 보내므로 수신자는 중복을 버려야 합니다. 승격이나 되돌리기가 끝났는데 감사만 보내지 못한 경우 AuditRecordingError 를 냅니다."""

# ruff: noqa: SIM905

import hashlib
import json
import os
import re
import uuid
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Any, NamedTuple, NoReturn

from src.app.core.config import settings
from src.app.core.timeutil import utcnow
from src.ml.model_integrity import (
    MANIFEST_FILENAME,
    SIGNATURE_FIELD,
    ModelIntegrityError,
    load_manifest,
    resolve_artifact_path,
    sha256_file,
)
from src.ml.promotion import active_generation_id, live_pointer_write_path, publish_live
from src.ml.serving_tree import GENERATIONS_DIRNAME, LIVE_FILENAME, LOCAL_LIVE_FILENAME

SWAP_RECORD_FILENAME = "slot_swap_record.json"
LOCK_FILENAME = ".slot_swap.lock"
STAGE_IDLE, STAGE_INTENT, STAGE_PUBLISHED = "idle", "intent", "published"
STAGE_PROMOTED, STAGE_ROLLING_BACK, STAGE_ROLLED_BACK = "promoted", "rolling_back", "rolled_back"
STAGE_ABORTED, STAGE_ROLLBACK_FAILED = "aborted", "rollback_failed"
# fmt: off
STAGES = frozenset("idle intent published promoted rolling_back rolled_back aborted rollback_failed".split())
FINAL_STAGES = frozenset(("promoted", "rolled_back", "aborted"))
BLOCKING_STAGES = frozenset(("rolling_back", "rollback_failed"))
SWAP_START_STAGES = frozenset(("idle", "promoted", "rolled_back", "aborted"))
APPROVED_VERDICT = "approved"
TRANSITIONS: dict[str, frozenset[str]] = {
    STAGE_IDLE: frozenset((STAGE_INTENT,)),
    STAGE_INTENT: frozenset((STAGE_ABORTED, STAGE_PUBLISHED, STAGE_ROLLING_BACK)),
    STAGE_PUBLISHED: frozenset((STAGE_PROMOTED, STAGE_ROLLING_BACK)),
    STAGE_PROMOTED: frozenset((STAGE_ROLLING_BACK,)),
    STAGE_ROLLING_BACK: frozenset((STAGE_ROLLED_BACK, STAGE_ROLLBACK_FAILED)),
    STAGE_ROLLED_BACK: frozenset((STAGE_ROLLBACK_FAILED,)),
    STAGE_ROLLBACK_FAILED: frozenset((STAGE_ROLLING_BACK,)),
    STAGE_ABORTED: frozenset(),
}
GEN_NAME_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?$")
EVIDENCE_FIELDS = "champion_generation champion_checksum challenger_generation challenger_checksum sample_hash code_commit decided_at verdict stats_summary".split()
RECORD_KEYS = frozenset("slot_id attempt previous_generation previous_checksum candidate_generation candidate_checksum evidence_hash stage audit_seq audit_pending usage_blocked updated_at rolled_back_checksums record_hash".split())
EVENT_KEYS = frozenset("audit_key attempt seq model_name stage previous_generation candidate_generation previous_checksum candidate_checksum evidence_hash timestamp".split())
# fmt: on
HEX64 = re.compile(r"^[0-9a-f]{64}$")
SLOT_ID_RE = re.compile(r"^[0-9a-f]{32}$")
EVENT_COPY = "previous_generation candidate_generation previous_checksum candidate_checksum evidence_hash".split()


class _Ctx(NamedTuple):
    slot: Path
    model_name: str
    required_files: tuple[str, ...]
    load: Callable[[Path, str], object]
    audit: Callable[[dict[str, Any]], object]
    clock: Callable[[], str]


class SlotSwapError(RuntimeError): ...


class SlotLockError(SlotSwapError): ...


class RecordMissingError(SlotSwapError): ...


class SwapRecordError(SlotSwapError): ...


class GenerationVerificationError(SlotSwapError): ...


class EvidenceError(SlotSwapError): ...


class UnexpectedPointerError(SlotSwapError): ...


class RollbackFailedError(SlotSwapError): ...


class AuditRecordingError(SlotSwapError): ...


class _PointerWriteError(UnexpectedPointerError): ...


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

    fcntl.flock(fd, (fcntl.LOCK_EX | fcntl.LOCK_NB) if acquire else fcntl.LOCK_UN)


@contextmanager
def slot_lock(slot: Path | str) -> Iterator[Path]:
    """슬롯 잠금을 잡은 채 슬롯 경로를 넘겨줍니다."""
    slot_path = Path(slot)
    try:
        slot_path.mkdir(parents=True, exist_ok=True)
        handle = (slot_path / LOCK_FILENAME).open("a+", encoding="utf-8")
    except OSError as exc:
        raise SlotLockError(f"슬롯 잠금 파일을 열 수 없습니다: {slot_path}: {exc}") from exc
    try:
        try:
            _lock_call(handle.fileno(), True)
        except OSError as exc:
            raise SlotLockError(f"슬롯 잠금을 잡지 못했습니다: {slot_path}") from exc
        yield slot_path
    finally:
        with suppress(OSError):
            _lock_call(handle.fileno(), False)
        with suppress(OSError):
            handle.close()


def _require_files(required_files: Sequence[str]) -> tuple[str, ...]:
    if not required_files:
        raise SlotSwapError("필수 파일 이름 목록이 비었습니다")
    names: list[str] = []
    for name in required_files:
        bad = not isinstance(name, str) or not name or name in {".", ".."}
        if bad or Path(name).name != name or "/" in name or "\\" in name:
            raise SlotSwapError(f"필수 파일 이름이 올바르지 않습니다: {name!r}")
        names.append(name)
    return tuple(names)


def _is_hex64(value: object) -> bool:
    return isinstance(value, str) and HEX64.fullmatch(value) is not None


def _is_generation_name(value: object) -> bool:
    return isinstance(value, str) and GEN_NAME_RE.fullmatch(value) is not None


STAGE_MIN_SEQ = {
    STAGE_INTENT: 1,
    STAGE_PUBLISHED: 2,
    STAGE_PROMOTED: 3,
    STAGE_ABORTED: 2,
    STAGE_ROLLING_BACK: 2,
    STAGE_ROLLED_BACK: 3,
    STAGE_ROLLBACK_FAILED: 3,
}


def _stage_seq_allowed(stage: str, seq: int) -> bool:
    if stage == STAGE_INTENT:
        return seq == 1
    minimum = STAGE_MIN_SEQ.get(stage)
    return minimum is not None and seq >= minimum


def _canonical_hash(payload: dict[str, Any]) -> str:
    text = json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str
    )
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _validate_event(event: object, record: dict[str, Any]) -> None:
    if not isinstance(event, dict) or set(event) != EVENT_KEYS:
        raise SwapRecordError("교체 기록의 감사 사건 형식이 올바르지 않습니다")
    attempt, seq = event["attempt"], event["seq"]
    if any(not isinstance(v, int) or isinstance(v, bool) for v in (attempt, seq)):
        raise SwapRecordError("감사 사건의 번호가 올바르지 않습니다")
    if attempt != record["attempt"] or seq < 1 or seq > record["audit_seq"]:
        raise SwapRecordError("감사 사건의 번호가 기록과 다릅니다")
    if event["audit_key"] != f"slot-swap:{record['slot_id']}:{attempt}:{seq}":
        raise SwapRecordError("감사 사건 키가 올바르지 않습니다")
    stage = event["stage"]
    if not isinstance(stage, str) or stage not in STAGES or stage == STAGE_IDLE:
        raise SwapRecordError("감사 사건의 단계가 올바르지 않습니다")
    if not _stage_seq_allowed(stage, seq):
        raise SwapRecordError("감사 사건의 단계와 순번이 맞지 않습니다")
    if not all(isinstance(event[k], str) and event[k].strip() for k in ("model_name", "timestamp")):
        raise SwapRecordError("감사 사건의 문자열 칸이 올바르지 않습니다")
    if any(event[key] != record[key] for key in EVENT_COPY):
        raise SwapRecordError("감사 사건의 세대·해시 칸이 기록과 다릅니다")


def _validate_record(data: object) -> dict[str, Any]:
    if not isinstance(data, dict) or set(data) != RECORD_KEYS:
        raise SwapRecordError("교체 기록 형식이 올바르지 않습니다")
    r: dict[str, Any] = data
    stage = r["stage"]
    att, seq = r["attempt"], r["audit_seq"]
    prev_g, prev_c = r["previous_generation"], r["previous_checksum"]
    cand_g, cand_c, ev = r["candidate_generation"], r["candidate_checksum"], r["evidence_hash"]
    hist, pending = r["rolled_back_checksums"], r["audit_pending"]
    ints_ok = type(att) is int and type(seq) is int and att >= 0 and seq >= 0
    hist_ok = (
        isinstance(hist, list)
        and all(_is_hex64(x) for x in hist)
        and len(set(map(str, hist))) == len(hist)
    )
    empty_cand = pending == [] and cand_g == "" and cand_c == "" and ev == "" and hist == []
    idle_ok = stage != STAGE_IDLE or (att == 0 and seq == 0 and empty_cand)
    prev_ok = _is_generation_name(prev_g)
    cand_ok = prev_ok and _is_generation_name(cand_g) and cand_g.casefold() != prev_g.casefold()
    active_ok = stage == STAGE_IDLE or (ints_ok and att > 0 and seq > 0 and cand_ok)
    active_ok = active_ok and (stage == STAGE_IDLE or (_is_hex64(cand_c) and _is_hex64(ev)))
    seq_ok = (
        isinstance(stage, str)
        and ints_ok
        and (
            (stage == STAGE_IDLE and seq == 0)
            or (stage != STAGE_IDLE and _stage_seq_allowed(stage, seq))
        )
    )
    ub = r["usage_blocked"]
    blocked_ok = (
        isinstance(ub, bool) and isinstance(stage, str) and ub == (stage in BLOCKING_STAGES)
    )
    base_ok = isinstance(stage, str) and stage in STAGES and ints_ok and seq_ok
    slot_ok = isinstance(r["slot_id"], str) and SLOT_ID_RE.fullmatch(r["slot_id"]) is not None
    base_ok = base_ok and slot_ok
    base_ok = base_ok and prev_ok
    base_ok = base_ok and _is_hex64(prev_c) and hist_ok and isinstance(pending, list)
    base_ok = base_ok and idle_ok and active_ok and blocked_ok
    base_ok = base_ok and isinstance(r["updated_at"], str) and bool(r["updated_at"].strip())
    if not base_ok:
        raise SwapRecordError("교체 기록 칸이 올바르지 않습니다")
    seen: set[str] = set()
    for idx, event in enumerate(pending):
        _validate_event(event, record=r)
        if event["audit_key"] in seen:
            raise SwapRecordError("감사 목록에 중복 사건이 있습니다")
        seen.add(event["audit_key"])
        if idx:
            if event["seq"] != pending[idx - 1]["seq"] + 1:
                raise SwapRecordError("감사 사건 번호가 이어지지 않습니다")
            if event["stage"] not in TRANSITIONS.get(pending[idx - 1]["stage"], frozenset()):
                raise SwapRecordError("감사 사건 단계가 전이표에 없습니다")
    if pending and (pending[-1]["seq"], pending[-1]["stage"]) != (seq, stage):
        raise SwapRecordError("마지막 감사 사건이 기록과 다릅니다")
    if not _is_hex64(r["record_hash"]) or r["record_hash"] != _canonical_hash(
        {k: v for k, v in r.items() if k != "record_hash"}
    ):
        raise SwapRecordError("교체 기록 해시가 내용과 맞지 않습니다")
    return r


def _new_record(
    slot_id: str,
    attempt: int,
    previous: tuple[str, str],
    candidate: tuple[str, str],
    evidence_hash: str,
    history: list[str],
    now: str,
) -> dict[str, Any]:
    return {
        "slot_id": slot_id,
        "attempt": attempt,
        "previous_generation": previous[0],
        "previous_checksum": previous[1],
        "candidate_generation": candidate[0],
        "candidate_checksum": candidate[1],
        "evidence_hash": evidence_hash,
        "stage": STAGE_IDLE,
        "audit_seq": 0,
        "audit_pending": [],
        "usage_blocked": False,
        "updated_at": now,
        "rolled_back_checksums": history,
        "record_hash": "",
    }


def _read_record(slot_path: Path) -> dict[str, Any]:
    path = slot_path / SWAP_RECORD_FILENAME
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise RecordMissingError(f"교체 기록이 없습니다: {path}") from exc
    except (OSError, UnicodeDecodeError) as exc:
        raise SwapRecordError(f"교체 기록을 읽을 수 없습니다: {path}: {exc}") from exc
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise SwapRecordError(f"교체 기록이 JSON 이 아닙니다: {path}: {exc}") from exc
    return _validate_record(data)


def _write_record(slot_path: Path, record: dict[str, Any]) -> None:
    prior_hash = record["record_hash"]
    if prior_hash:
        current = _read_record(slot_path)
        if current["record_hash"] != prior_hash:
            raise SwapRecordError("교체 기록이 디스크 내용과 달라 덮어쓰지 않습니다")
    sealed = dict(record)
    sealed["record_hash"] = _canonical_hash({k: v for k, v in sealed.items() if k != "record_hash"})
    _validate_record(sealed)
    record.clear()
    record.update(sealed)
    path = slot_path / SWAP_RECORD_FILENAME
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        with tmp.open("w", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False, indent=2, sort_keys=True) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        with suppress(OSError):
            tmp.unlink()
        raise


def _content_checksum(gen_dir: Path, files: list[Path]) -> str:
    digest = hashlib.sha256()
    for path in sorted(files, key=lambda item: item.relative_to(gen_dir).as_posix()):
        relative = path.relative_to(gen_dir).as_posix()
        try:
            file_hash = sha256_file(path)
        except OSError as exc:
            raise GenerationVerificationError(f"세대 파일 읽기 실패: {path}: {exc}") from exc
        name_bytes = relative.encode("utf-8")
        digest.update(len(name_bytes).to_bytes(4, "big") + name_bytes + bytes.fromhex(file_hash))
    return digest.hexdigest()


def verify_generation(
    slot: Path | str, generation_id: str, required_files: Sequence[str]
) -> dict[str, Any]:
    """세대 폴더의 매니페스트와 필수 파일 무결성을 확인합니다."""
    required = _require_files(required_files)
    if not _is_generation_name(generation_id):
        raise GenerationVerificationError(f"세대 ID 오류: {generation_id!r}")
    try:
        return _verify_generation(Path(slot), generation_id, required)
    except GenerationVerificationError:
        raise
    except (OSError, ValueError) as exc:
        raise GenerationVerificationError(f"세대 확인 실패: {generation_id}: {exc}") from exc


def _verify_generation(slot: Path, generation_id: str, required: tuple[str, ...]) -> dict[str, Any]:
    gen_root = slot / GENERATIONS_DIRNAME
    if generation_id not in {entry.name for entry in gen_root.iterdir()}:
        raise GenerationVerificationError(f"세대 폴더 없음: {generation_id}")
    try:
        gen_dir = resolve_artifact_path(gen_root, generation_id)
    except ModelIntegrityError as exc:
        raise GenerationVerificationError(str(exc)) from exc
    if not gen_dir.is_dir():
        raise GenerationVerificationError(f"세대 폴더 없음: {generation_id}")
    try:
        manifest = load_manifest(gen_dir)
    except ModelIntegrityError as exc:
        raise GenerationVerificationError(f"매니페스트 검증 실패: {exc}") from exc
    if manifest is None:
        raise GenerationVerificationError(f"매니페스트 없음: {generation_id}")
    if not isinstance(manifest, dict):
        raise GenerationVerificationError(f"매니페스트 형식 오류: {generation_id}")
    key = settings.MODEL_MANIFEST_SIGNING_KEY
    if not isinstance(key, str) or not key:
        raise GenerationVerificationError(f"매니페스트 서명 키 없음: {generation_id}")
    if not isinstance(manifest.get(SIGNATURE_FIELD), dict):
        raise GenerationVerificationError(f"매니페스트 서명 없음: {generation_id}")
    files = manifest.get("files")
    if not isinstance(files, dict) or not files:
        raise GenerationVerificationError(f"매니페스트 파일 목록 오류: {generation_id}")
    missing = [name for name in required if name not in files]
    if missing:
        raise GenerationVerificationError(f"매니페스트에 필수 파일 없음: {missing}")
    entries = sorted(gen_dir.iterdir())
    actual_files = [entry for entry in entries if entry.name != MANIFEST_FILENAME]
    actual_names = {entry.name for entry in actual_files}
    if actual_names != set(files):
        raise GenerationVerificationError(
            f"세대 파일 집합 불일치: {sorted(set(files) - actual_names)} {sorted(actual_names - set(files))}"
        )
    for name, entry in files.items():
        if not isinstance(entry, dict) or not _is_hex64(entry.get("sha256")):
            raise GenerationVerificationError(f"매니페스트 항목 오류: {name}")
        try:
            actual_hash = sha256_file(resolve_artifact_path(gen_dir, name))
        except (ModelIntegrityError, OSError, ValueError) as exc:
            raise GenerationVerificationError(f"세대 파일 읽기 실패: {name}: {exc}") from exc
        if actual_hash != entry["sha256"]:
            raise GenerationVerificationError(f"세대 파일 체크섬 불일치: {name}")
    return {
        "generation_id": generation_id,
        "content_checksum": _content_checksum(gen_dir, actual_files),
        "files": sorted(set(files)),
    }


def _validate_evidence(evidence: object) -> str:
    if not isinstance(evidence, dict):
        raise EvidenceError("교체 증거가 사전이 아닙니다")
    for field in EVIDENCE_FIELDS:
        value = evidence.get(field)
        ok = (
            (isinstance(value, dict) and bool(value))
            if field == "stats_summary"
            else (isinstance(value, str) and bool(value.strip()))
        )
        if not ok:
            raise EvidenceError(f"교체 증거 필드가 올바르지 않습니다: {field}")
    for prefix in ("champion", "challenger"):
        if not _is_hex64(evidence[f"{prefix}_checksum"]):
            raise EvidenceError(f"교체 증거 체크섬 오류: {prefix}")
        if not _is_generation_name(evidence[f"{prefix}_generation"]):
            raise EvidenceError(f"교체 증거 세대 이름 오류: {prefix}")
    if evidence["verdict"] != APPROVED_VERDICT:
        raise EvidenceError(f"판정이 통과가 아닙니다: {evidence['verdict']!r}")
    return _canonical_hash(evidence)


def _load_matches(ctx: _Ctx, expected: str) -> bool:
    try:
        loaded = ctx.load(ctx.slot, ctx.model_name)
    except Exception:
        return False
    return type(loaded) is str and loaded == expected


def _verified_load(ctx: _Ctx, generation_id: str, checksum: str) -> bool:
    verified = (
        _generation_info(ctx, generation_id, checksum)
        and _load_matches(ctx, generation_id)
        and _generation_info(ctx, generation_id, checksum)
    )
    if not verified:
        return False
    with suppress(OSError, ValueError):
        written = _written_pointer_name(ctx.slot)
        resolved = active_generation_id(ctx.slot)
        if written == generation_id and resolved == generation_id:
            return True
    raise UnexpectedPointerError(
        f"적재 확인 중 포인터가 확인한 세대와 달라졌습니다: {generation_id}"
    )


def _generation_info(ctx: _Ctx, generation_id: str, checksum: str) -> bool:
    try:
        info = verify_generation(ctx.slot, generation_id, ctx.required_files)
    except GenerationVerificationError:
        return False
    return info["content_checksum"] == checksum


def _transition(ctx: _Ctx, record: dict[str, Any], stage: str) -> None:
    if stage not in TRANSITIONS.get(str(record["stage"]), frozenset()):
        raise SwapRecordError(f"허용되지 않은 단계 전이입니다: {record['stage']} -> {stage}")
    now = ctx.clock()
    record["stage"], record["usage_blocked"], record["updated_at"] = (
        stage,
        stage in BLOCKING_STAGES,
        now,
    )
    if stage != STAGE_IDLE:
        seq = int(record["audit_seq"]) + 1
        record["audit_seq"] = seq
        event = {key: record[key] for key in EVENT_COPY}
        event |= {
            "audit_key": f"slot-swap:{record['slot_id']}:{record['attempt']}:{seq}",
            "attempt": record["attempt"],
            "seq": seq,
            "model_name": ctx.model_name,
            "stage": stage,
            "timestamp": now,
        }
        record["audit_pending"] = [*record["audit_pending"], event]
    _write_record(ctx.slot, record)


def _flush_audit(ctx: _Ctx, record: dict[str, Any]) -> None:
    while record["audit_pending"]:
        event = dict(record["audit_pending"][0])
        try:
            ctx.audit(dict(event))
        except Exception as exc:
            raise AuditRecordingError(f"감사 기록에 실패했습니다: {exc}") from exc
        record["audit_pending"].pop(0)
        _write_record(ctx.slot, record)


def _written_pointer_name(slot_path: Path) -> str:
    local = slot_path / LOCAL_LIVE_FILENAME
    pointer = local if os.path.lexists(local) else slot_path / LIVE_FILENAME
    try:
        return pointer.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        return ""


def _check_pointer_write_path(slot_path: Path) -> None:
    local = slot_path / LOCAL_LIVE_FILENAME
    write_path = live_pointer_write_path(slot_path)
    if os.path.lexists(local) and write_path != local:
        raise UnexpectedPointerError(f"LIVE.local 과 포인터 쓰기 경로가 다릅니다: {write_path}")


def _change_pointer(slot_path: Path, record: dict[str, Any], target: str) -> None:
    _check_pointer_write_path(slot_path)
    allowed = {record["previous_generation"], record["candidate_generation"]}
    current = _written_pointer_name(slot_path)
    if current not in allowed:
        raise UnexpectedPointerError(f"현재 포인터가 이 시도의 세대 밖입니다: {current!r}")
    if target not in allowed:
        raise UnexpectedPointerError(f"목표 세대가 이 시도의 세대 밖입니다: {target!r}")
    try:
        publish_live(slot_path, target)
    except Exception as exc:
        raise _PointerWriteError(f"포인터 쓰기에 실패했습니다: {target}: {exc}") from exc
    written = _written_pointer_name(slot_path)
    resolved = active_generation_id(slot_path)
    if written != target or resolved != target:
        raise UnexpectedPointerError(
            f"포인터 변경 뒤 적힌 이름과 해석 결과가 목표와 다릅니다: {written!r}, {resolved!r}"
        )


def _pointer_allowed(record: dict[str, Any], pointer: str) -> bool:
    stage = record["stage"]
    prev, cand = record["previous_generation"], record["candidate_generation"]
    if stage in (STAGE_INTENT, STAGE_PUBLISHED, STAGE_ROLLING_BACK, STAGE_ROLLBACK_FAILED):
        return pointer in (prev, cand)
    return pointer == (cand if stage == STAGE_PROMOTED else prev)


def _start_rollback(ctx: _Ctx, record: dict[str, Any]) -> None:
    checksum = record["candidate_checksum"]
    history = record["rolled_back_checksums"]
    if checksum and checksum not in history:
        record["rolled_back_checksums"] = [*history, checksum]
    _transition(ctx, record, STAGE_ROLLING_BACK)


def _fail_rollback(ctx: _Ctx, record: dict[str, Any], reason: str) -> NoReturn:
    _transition(ctx, record, STAGE_ROLLBACK_FAILED)
    _flush_audit(ctx, record)
    raise RollbackFailedError(reason)


def _perform_rollback(ctx: _Ctx, record: dict[str, Any]) -> None:
    previous, checksum = record["previous_generation"], record["previous_checksum"]
    if not _generation_info(ctx, previous, checksum):
        _fail_rollback(ctx, record, "직전 세대 확인에 실패했습니다")
    written = _written_pointer_name(ctx.slot)
    if written != previous or active_generation_id(ctx.slot) != previous:
        try:
            _change_pointer(ctx.slot, record, previous)
        except Exception as exc:
            _fail_rollback(ctx, record, f"직전 세대 포인터 변경에 실패했습니다: {exc}")
    if not _verified_load(ctx, previous, checksum):
        _fail_rollback(ctx, record, "직전 세대 적재 확인에 실패했습니다")
    _transition(ctx, record, STAGE_ROLLED_BACK)
    if not _generation_info(ctx, previous, checksum):
        _fail_rollback(ctx, record, "되돌리기 기록 뒤 직전 세대 확인에 실패했습니다")
    _flush_audit(ctx, record)


def _rollback_result(
    ctx: _Ctx, record: dict[str, Any], *, add_history: bool = True
) -> dict[str, Any]:
    if record["stage"] != STAGE_ROLLING_BACK:
        if add_history:
            _start_rollback(ctx, record)
        else:
            _transition(ctx, record, STAGE_ROLLING_BACK)
    _perform_rollback(ctx, record)
    return record


def initialize_slot(
    slot: Path | str, *, required_files: Sequence[str], clock: Callable[[], str] = _default_clock
) -> dict[str, Any]:
    """교체 기록이 없는 슬롯에 현재 서빙 세대 기준의 idle 기록을 만듭니다."""
    required = _require_files(required_files)
    slot_path = Path(slot)
    with slot_lock(slot_path):
        if os.path.lexists(slot_path / SWAP_RECORD_FILENAME):
            raise SlotSwapError("교체 기록이 이미 있습니다")
        generation = active_generation_id(slot_path)
        if not generation:
            raise SlotSwapError("현재 포인터가 가리키는 세대가 없습니다")
        if _written_pointer_name(slot_path) != generation:
            raise SlotSwapError("적힌 포인터와 해석 결과가 달라 기록을 만들지 않습니다")
        try:
            info = verify_generation(slot_path, generation, required)
        except GenerationVerificationError as exc:
            raise SlotSwapError(f"현재 세대 확인에 실패했습니다: {exc}") from exc
        prev = (generation, info["content_checksum"])
        record = _new_record(uuid.uuid4().hex, 0, prev, ("", ""), "", [], clock())
        _write_record(slot_path, record)
        return record


def swap_generation(
    slot: Path | str,
    *,
    model_name: str,
    evidence: dict[str, Any],
    required_files: Sequence[str],
    load_check: Callable[[Path, str], object],
    record_audit: Callable[[dict[str, Any]], object],
    clock: Callable[[], str] = _default_clock,
) -> dict[str, Any]:
    """검증된 후보 세대를 불변 세대 교체 절차로 공개하고 승격합니다."""
    required = _require_files(required_files)
    slot_path = Path(slot)
    ctx = _Ctx(slot_path, model_name, required, load_check, record_audit, clock)
    with slot_lock(slot_path):
        record = _read_record(slot_path)
        if record["audit_pending"]:
            raise SlotSwapError("보내지 않은 감사 기록이 있어 새 교체를 시작할 수 없습니다")
        if record["stage"] not in SWAP_START_STAGES:
            raise SlotSwapError("미완료 교체 시도가 있어 먼저 재개해야 합니다")
        _check_pointer_write_path(slot_path)
        evidence_hash = _validate_evidence(evidence)
        prev_id = str(evidence["champion_generation"])
        cand_id = str(evidence["challenger_generation"])
        previous_checksum = str(evidence["champion_checksum"])
        candidate_checksum = str(evidence["challenger_checksum"])
        if prev_id.casefold() == cand_id.casefold():
            raise EvidenceError("기준 세대와 후보 세대가 같습니다")
        if (
            _written_pointer_name(slot_path) != prev_id
            or active_generation_id(slot_path) != prev_id
        ):
            raise EvidenceError("현재 포인터가 증거의 기준 세대와 다릅니다")
        if not _generation_info(ctx, prev_id, previous_checksum):
            raise EvidenceError("기준 세대 확인에 실패했거나 체크섬이 증거와 다릅니다")
        if not _generation_info(ctx, cand_id, candidate_checksum):
            raise EvidenceError("후보 세대 확인에 실패했거나 체크섬이 증거와 다릅니다")
        if candidate_checksum in record["rolled_back_checksums"]:
            raise EvidenceError("되돌려진 적 있는 후보 체크섬입니다")
        new_record = _new_record(
            record["slot_id"],
            int(record["attempt"]) + 1,
            (prev_id, previous_checksum),
            (cand_id, candidate_checksum),
            evidence_hash,
            list(record["rolled_back_checksums"]),
            clock(),
        )
        new_record["record_hash"] = record["record_hash"]
        _transition(ctx, new_record, STAGE_INTENT)
        try:
            _flush_audit(ctx, new_record)
        except AuditRecordingError:
            _transition(ctx, new_record, STAGE_ABORTED)
            raise
        try:
            _change_pointer(slot_path, new_record, cand_id)
        except Exception as exc:
            published = _written_pointer_name(slot_path) == cand_id and not isinstance(
                exc, _PointerWriteError
            )
            return _rollback_result(ctx, new_record, add_history=published)
        _transition(ctx, new_record, STAGE_PUBLISHED)
        if not _verified_load(ctx, cand_id, candidate_checksum):
            return _rollback_result(ctx, new_record)
        _transition(ctx, new_record, STAGE_PROMOTED)
        if not _generation_info(ctx, cand_id, candidate_checksum):
            return _rollback_result(ctx, new_record)
        _flush_audit(ctx, new_record)
        return new_record


def resume_swap(
    slot: Path | str,
    *,
    model_name: str,
    required_files: Sequence[str],
    load_check: Callable[[Path, str], object],
    record_audit: Callable[[dict[str, Any]], object],
    clock: Callable[[], str] = _default_clock,
) -> dict[str, Any]:
    """중단된 교체를 기록과 실제 포인터에 맞춰 재개합니다."""
    required = _require_files(required_files)
    slot_path = Path(slot)
    ctx = _Ctx(slot_path, model_name, required, load_check, record_audit, clock)
    with slot_lock(slot_path):
        record = _read_record(slot_path)
        stage = record["stage"]
        pointer = _written_pointer_name(slot_path)
        if not _pointer_allowed(record, pointer):
            raise UnexpectedPointerError(f"현재 포인터가 기록 단계와 맞지 않습니다: {pointer!r}")
        if stage == STAGE_IDLE:
            return record
        if stage == STAGE_PROMOTED:
            candidate, checksum = record["candidate_generation"], record["candidate_checksum"]
            if not _generation_info(ctx, candidate, checksum):
                return _rollback_result(ctx, record)
            _flush_audit(ctx, record)
            return record
        if stage in FINAL_STAGES:
            if not _generation_info(
                ctx, record["previous_generation"], record["previous_checksum"]
            ):
                raise GenerationVerificationError("완료된 기록의 서빙 세대 확인에 실패했습니다")
            _flush_audit(ctx, record)
            return record
        if stage in (STAGE_ROLLING_BACK, STAGE_ROLLBACK_FAILED):
            return _rollback_result(ctx, record, add_history=False)
        if stage == STAGE_INTENT and pointer == record["previous_generation"]:
            _transition(ctx, record, STAGE_ABORTED)
            _flush_audit(ctx, record)
            return record
        return _rollback_result(ctx, record, add_history=False)


def rollback_to_previous(
    slot: Path | str,
    *,
    model_name: str,
    required_files: Sequence[str],
    load_check: Callable[[Path, str], object],
    record_audit: Callable[[dict[str, Any]], object],
    clock: Callable[[], str] = _default_clock,
) -> dict[str, Any]:
    """현재 교체 시도를 직전 세대로 되돌립니다."""
    required = _require_files(required_files)
    slot_path = Path(slot)
    ctx = _Ctx(slot_path, model_name, required, load_check, record_audit, clock)
    with slot_lock(slot_path):
        record = _read_record(slot_path)
        stage = record["stage"]
        pointer = _written_pointer_name(slot_path)
        if not _pointer_allowed(record, pointer):
            raise UnexpectedPointerError(f"현재 포인터가 기록 단계와 맞지 않습니다: {pointer!r}")
        if stage == STAGE_IDLE:
            raise SlotSwapError("교체 시도 기록이 없어 되돌릴 수 없습니다")
        if stage in (STAGE_ABORTED, STAGE_ROLLED_BACK):
            raise SlotSwapError("이미 끝난 교체 시도는 되돌릴 수 없습니다")
        if stage == STAGE_INTENT and pointer == record["previous_generation"]:
            _transition(ctx, record, STAGE_ABORTED)
            _flush_audit(ctx, record)
            return record
        return _rollback_result(ctx, record)


def serving_usability(
    slot: Path | str, *, required_files: Sequence[str], model_name: str = ""
) -> dict[str, Any]:
    """기록과 실제 포인터·세대 상태를 보고 서빙 사용 가능 여부를 판단합니다."""
    del model_name
    required = _require_files(required_files)
    slot_path = Path(slot)
    try:
        generation = active_generation_id(slot_path)
    except (OSError, ValueError):
        generation = ""
    try:
        record = _read_record(slot_path)
    except RecordMissingError:
        return {"usable": False, "reason": "record_missing", "generation": generation}
    except SwapRecordError:
        return {"usable": False, "reason": "record_invalid", "generation": generation}
    stage = record["stage"]
    reasons = {STAGE_ROLLBACK_FAILED: "rollback_failed", STAGE_ROLLING_BACK: "rolling_back"}
    if stage in BLOCKING_STAGES or stage in {STAGE_INTENT, STAGE_PUBLISHED}:
        reason = reasons.get(stage, "swap_in_progress")
        return {"usable": False, "reason": reason, "generation": generation}
    promoted = stage == STAGE_PROMOTED
    expected = record["candidate_generation"] if promoted else record["previous_generation"]
    checksum = record["candidate_checksum"] if promoted else record["previous_checksum"]
    if not generation or generation != expected or _written_pointer_name(slot_path) != expected:
        return {"usable": False, "reason": "pointer_mismatch", "generation": generation}
    try:
        info = verify_generation(slot_path, expected, required)
    except GenerationVerificationError as exc:
        return {"usable": False, "reason": f"generation_invalid: {exc}", "generation": generation}
    if info["content_checksum"] != checksum:
        return {"usable": False, "reason": "checksum_mismatch", "generation": generation}
    return {"usable": True, "reason": "", "generation": generation}
