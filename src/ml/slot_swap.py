"""모델 슬롯 하나의 불변 세대 교체와 복구를 처리하는 공용 엔진입니다.

감사 수신자는 같은 audit_key 의 첫 기록만 남겨야 합니다. 감사를 보낸 뒤 기록에서 빼기 전에 중단되면 같은 사건을 다시 보내므로 수신자는 중복을 버려야 합니다. 감사 수신자는 None 또는 정확히 True 만 성공으로 반환해야 하며 그 밖의 반환값과 예외는 AuditRecordingError 로 처리합니다. 승격이나 되돌리기가 끝났는데 감사만 보내지 못한 경우 AuditRecordingError 를 냅니다. `promoted` 와 `rolled_back` 감사 사건은 그 시각의 확인 사실이며 이후 사건이 있으면 최종 상태를 뜻하지 않습니다.

포인터 파일(LIVE, LIVE.local)이나 교체 기록 파일의 읽기·쓰기 오류 때문에 직전 세대로 돌아간 경우는 후보 실패 이력에 넣지 않아 같은 후보를 다시 시도할 수 있습니다. 후보 세대 폴더 안의 파일을 읽지 못한 경우는 후보 실패로 기록합니다."""

# ruff: noqa: SIM905

import hashlib
import inspect
import json
import math
import os
import re
import stat
import uuid
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager, suppress
from datetime import datetime
from pathlib import Path
from typing import Any, NamedTuple, NoReturn

from src.app.core.config import settings
from src.app.core.timeutil import utcnow
from src.ml.model_integrity import (
    MANIFEST_FILENAME,
    MANIFEST_SCHEMA,
    SIGNATURE_ALGORITHM,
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
RECORD_MAX_BYTES = 1024 * 1024
MANIFEST_MAX_BYTES = 1024 * 1024
POINTER_MAX_BYTES = 4096
CODE_COMMIT_RE = re.compile(r"^(?:[0-9a-fA-F]{40}|src-sha256:[0-9a-fA-F]{64})$")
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
HEX64 = re.compile(r"^[0-9a-fA-F]{64}$")
SLOT_ID_RE = re.compile(r"^[0-9a-f]{32}$")
STAGE_EXACT_SEQ = {
    STAGE_IDLE: 0,
    STAGE_INTENT: 1,
    STAGE_PUBLISHED: 2,
    STAGE_ABORTED: 2,
    STAGE_PROMOTED: 3,
}
STAGE_MIN_SEQ = {
    STAGE_ROLLING_BACK: 2,
    STAGE_ROLLED_BACK: 3,
    STAGE_ROLLBACK_FAILED: 3,
}
EVENT_COPY = "previous_generation candidate_generation previous_checksum candidate_checksum evidence_hash".split()


AuditReceiver = Callable[[dict[str, Any]], bool | None]


class _Ctx(NamedTuple):
    slot: Path
    model_name: str
    required_files: tuple[str, ...]
    load: Callable[[Path, str], object]
    audit: AuditReceiver
    clock: Callable[[], str]


class _PointerState(NamedTuple):
    written: str
    resolved: str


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


def _canonical_slot_path(slot: Path | str) -> Path:
    try:
        return Path(slot).resolve()
    except (OSError, RuntimeError) as exc:
        raise SlotSwapError(f"슬롯 경로를 확정할 수 없습니다: {slot}: {exc}") from exc


@contextmanager
def slot_lock(slot: Path | str) -> Iterator[Path]:
    """슬롯 잠금을 잡은 채 슬롯 경로를 넘겨줍니다."""
    slot_path = _canonical_slot_path(slot)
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
    if isinstance(required_files, (str, bytes, bytearray)):
        raise SlotSwapError("필수 파일 이름 목록은 문자열 하나가 아니라 이름의 나열이어야 합니다")
    if not required_files:
        raise SlotSwapError("필수 파일 이름 목록이 비었습니다")
    names: list[str] = []
    seen: set[str] = set()
    seen_fold: set[str] = set()
    for name in required_files:
        bad = not isinstance(name, str) or not name or name in {".", ".."}
        if bad or Path(name).name != name or "/" in name or "\\" in name:
            raise SlotSwapError(f"필수 파일 이름이 올바르지 않습니다: {name!r}")
        if name in seen or name.casefold() in seen_fold:
            raise SlotSwapError(f"필수 파일 이름이 중복됩니다: {name!r}")
        seen.add(name)
        seen_fold.add(name.casefold())
        names.append(name)
    return tuple(names)


def _is_hex64(value: object) -> bool:
    return isinstance(value, str) and HEX64.fullmatch(value) is not None


def _is_generation_name(value: object) -> bool:
    return isinstance(value, str) and GEN_NAME_RE.fullmatch(value) is not None


def _stage_seq_allowed(stage: str, seq: int) -> bool:
    exact = STAGE_EXACT_SEQ.get(stage)
    if exact is not None:
        return seq == exact
    minimum = STAGE_MIN_SEQ.get(stage)
    return minimum is not None and seq >= minimum


def _reject_json_constant(token: str) -> NoReturn:
    raise ValueError(f"비유한 JSON 상수: {token}")


def _unique_json_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"중복 JSON 키: {key!r}")
        result[key] = value
    return result


def _check_json_value(value: Any, depth: int = 0) -> None:
    if depth > 500:
        raise ValueError("JSON 중첩이 깊습니다")
    if isinstance(value, str):
        value.encode("utf-8")
    elif isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("비유한 숫자가 있습니다")
    elif isinstance(value, list):
        for item in value:
            _check_json_value(item, depth + 1)
    elif isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                raise ValueError("JSON 키가 문자열이 아닙니다")
            key.encode("utf-8")
            _check_json_value(item, depth + 1)


def _parse_json_bytes(data: bytes, error_cls: type[Exception], label: str) -> Any:
    try:
        text = data.decode("utf-8")
        value = json.loads(
            text, parse_constant=_reject_json_constant, object_pairs_hook=_unique_json_object
        )
        _check_json_value(value)
    except (UnicodeError, ValueError, RecursionError) as exc:
        raise error_cls(f"{label} JSON 을 해석할 수 없습니다: {exc}") from exc
    return value


def _read_bounded_file(
    path: Path,
    limit: int,
    *,
    error_cls: type[Exception],
    label: str,
    missing_cls: type[Exception] | None = None,
) -> bytes:
    try:
        st = path.lstat()
    except FileNotFoundError as exc:
        raise (missing_cls or error_cls)(f"{label}이 없습니다: {path}") from exc
    except OSError as exc:
        raise error_cls(f"{label} 상태를 볼 수 없습니다: {path}: {exc}") from exc
    if not stat.S_ISREG(st.st_mode):
        raise error_cls(f"{label}이 일반 파일이 아닙니다: {path}")
    try:
        with path.open("rb") as handle:
            if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                raise error_cls(f"{label}이 일반 파일이 아닙니다: {path}")
            data = handle.read(limit + 1)
    except OSError as exc:
        raise error_cls(f"{label}을 읽을 수 없습니다: {path}: {exc}") from exc
    if len(data) > limit:
        raise error_cls(f"{label}이 크기 상한을 넘었습니다: {path}")
    return data


def _canonical_hash(payload: dict[str, Any]) -> str:
    text = json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    )
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _record_hash(payload: dict[str, Any]) -> str:
    try:
        return _canonical_hash(payload)
    except (TypeError, ValueError, RecursionError) as exc:
        raise SwapRecordError(f"교체 기록을 정규화할 수 없습니다: {exc}") from exc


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
    if pending:
        if len({event["model_name"] for event in pending}) != 1:
            raise SwapRecordError("감사 목록의 모델 이름이 서로 다릅니다")
        if pending[-1]["timestamp"] != r["updated_at"]:
            raise SwapRecordError("마지막 감사 사건의 시각이 기록과 다릅니다")
        if (pending[-1]["seq"], pending[-1]["stage"]) != (seq, stage):
            raise SwapRecordError("마지막 감사 사건이 기록과 다릅니다")
    if not _is_hex64(r["record_hash"]) or r["record_hash"] != _record_hash(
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
    data = _read_bounded_file(
        path,
        RECORD_MAX_BYTES,
        error_cls=SwapRecordError,
        label="교체 기록",
        missing_cls=RecordMissingError,
    )
    parsed = _parse_json_bytes(data, SwapRecordError, "교체 기록")
    try:
        return _validate_record(parsed)
    except SwapRecordError:
        raise
    except (TypeError, ValueError, KeyError, RecursionError) as exc:
        raise SwapRecordError(f"교체 기록 내용이 올바르지 않습니다: {exc}") from exc


def _sealed_record(record: dict[str, Any]) -> tuple[dict[str, Any], str]:
    sealed = dict(record)
    sealed["record_hash"] = _record_hash({k: v for k, v in sealed.items() if k != "record_hash"})
    _validate_record(sealed)
    try:
        serialized = (
            json.dumps(sealed, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False) + "\n"
        )
        size = len(serialized.encode("utf-8"))
    except (TypeError, ValueError, RecursionError, UnicodeError) as exc:
        raise SwapRecordError(f"교체 기록을 직렬화할 수 없습니다: {exc}") from exc
    if size > RECORD_MAX_BYTES:
        raise SwapRecordError(f"교체 기록이 크기 상한을 넘습니다: {size} 바이트")
    return sealed, serialized


def _record_exists(slot_path: Path) -> bool:
    try:
        os.lstat(slot_path / SWAP_RECORD_FILENAME)
    except FileNotFoundError:
        return False
    except OSError as exc:
        raise SwapRecordError(f"교체 기록 상태를 확인할 수 없습니다: {exc}") from exc
    return True


def _write_record(slot_path: Path, record: dict[str, Any], *, initial: bool = False) -> None:
    prior_hash = record["record_hash"]
    if initial:
        if _record_exists(slot_path):
            raise SwapRecordError("교체 기록이 이미 있어 새로 만들지 않습니다")
    elif not prior_hash:
        raise SwapRecordError("교체 기록 해시 없이 기존 기록을 덮어쓸 수 없습니다")
    else:
        current = _read_record(slot_path)
        if current["record_hash"] != prior_hash:
            raise SwapRecordError("교체 기록이 디스크 내용과 달라 덮어쓰지 않습니다")
    sealed, serialized = _sealed_record(record)
    record.clear()
    record.update(sealed)
    path = slot_path / SWAP_RECORD_FILENAME
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        with tmp.open("w", encoding="utf-8", newline="\n") as handle:
            handle.write(serialized)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except OSError as exc:
        with suppress(OSError):
            tmp.unlink()
        raise SwapRecordError(f"교체 기록을 쓸 수 없습니다: {path}: {exc}") from exc
    except BaseException:
        with suppress(OSError):
            tmp.unlink()
        raise


def _forecast_swap_records(
    record: dict[str, Any], *, model_name: str, now: str, candidate_checksum: str
) -> list[dict[str, Any]]:
    history = list(record["rolled_back_checksums"])
    history_added = (
        [*history, candidate_checksum]
        if candidate_checksum and candidate_checksum not in history
        else history
    )

    def apply(prev: dict[str, Any], stage: str, hist: list[str]) -> dict[str, Any]:
        nxt = dict(prev)
        nxt["audit_pending"] = [dict(event) for event in prev["audit_pending"]]
        nxt["rolled_back_checksums"] = list(hist)
        nxt["stage"] = stage
        nxt["usage_blocked"] = stage in BLOCKING_STAGES
        nxt["updated_at"] = now
        if stage != STAGE_IDLE:
            seq = int(nxt["audit_seq"]) + 1
            nxt["audit_seq"] = seq
            event = {key: nxt[key] for key in EVENT_COPY}
            event |= {
                "audit_key": f"slot-swap:{nxt['slot_id']}:{nxt['attempt']}:{seq}",
                "attempt": nxt["attempt"],
                "seq": seq,
                "model_name": model_name,
                "stage": stage,
                "timestamp": now,
            }
            nxt["audit_pending"] = [*nxt["audit_pending"], event]
        return nxt

    intent = apply(record, STAGE_INTENT, history)
    aborted = apply(intent, STAGE_ABORTED, history)
    flushed_intent = dict(intent)
    flushed_intent["audit_pending"] = []
    candidate_aborted = apply(flushed_intent, STAGE_ABORTED, history_added)
    published = apply(flushed_intent, STAGE_PUBLISHED, history)
    promoted = apply(published, STAGE_PROMOTED, history)
    states = [intent, aborted, candidate_aborted, published, promoted]
    for base in (flushed_intent, published, promoted):
        rolling = apply(base, STAGE_ROLLING_BACK, history_added)
        rolled = apply(rolling, STAGE_ROLLED_BACK, history_added)
        failed = apply(rolling, STAGE_ROLLBACK_FAILED, history_added)
        failed_after_rolled = apply(rolled, STAGE_ROLLBACK_FAILED, history_added)
        states.extend((rolling, rolled, failed, failed_after_rolled))
        for failed_state in (failed, failed_after_rolled):
            flushed_failed = dict(failed_state)
            flushed_failed["audit_pending"] = []
            recover_rolling = apply(flushed_failed, STAGE_ROLLING_BACK, history_added)
            recover_rolled = apply(recover_rolling, STAGE_ROLLED_BACK, history_added)
            recover_failed = apply(recover_rolling, STAGE_ROLLBACK_FAILED, history_added)
            recover_failed_after_rolled = apply(
                recover_rolled, STAGE_ROLLBACK_FAILED, history_added
            )
            states.extend(
                (
                    recover_rolling,
                    recover_rolled,
                    recover_failed,
                    recover_failed_after_rolled,
                )
            )
    return states


def _ensure_swap_records_fit(
    record: dict[str, Any], *, model_name: str, now: str, candidate_checksum: str
) -> None:
    for state in _forecast_swap_records(
        record, model_name=model_name, now=now, candidate_checksum=candidate_checksum
    ):
        _sealed_record(state)


def _content_checksum(hashes: list[tuple[str, str]]) -> str:
    digest = hashlib.sha256()
    for relative, file_hash in sorted(hashes):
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
        return _verify_generation(_canonical_slot_path(slot), generation_id, required)
    except GenerationVerificationError:
        raise
    except (OSError, ValueError, RuntimeError) as exc:
        raise GenerationVerificationError(f"세대 확인 실패: {generation_id}: {exc}") from exc


def _read_manifest_payload(gen_dir: Path, generation_id: str) -> dict[str, Any]:
    manifest_path = gen_dir / MANIFEST_FILENAME
    try:
        st = manifest_path.lstat()
    except OSError as exc:
        raise GenerationVerificationError(
            f"매니페스트를 읽을 수 없습니다: {generation_id}: {exc}"
        ) from exc
    if not stat.S_ISREG(st.st_mode):
        raise GenerationVerificationError(f"매니페스트가 일반 파일이 아닙니다: {generation_id}")
    data = _read_bounded_file(
        manifest_path,
        MANIFEST_MAX_BYTES,
        error_cls=GenerationVerificationError,
        label="매니페스트",
    )
    payload = _parse_json_bytes(data, GenerationVerificationError, "매니페스트")
    if not isinstance(payload, dict):
        raise GenerationVerificationError(f"매니페스트 형식 오류: {generation_id}")
    if payload.get("schema") != MANIFEST_SCHEMA:
        raise GenerationVerificationError(f"지원하지 않는 매니페스트 형식: {generation_id}")
    signature = payload.get(SIGNATURE_FIELD)
    if not isinstance(signature, dict) or set(signature) != {"alg", "value"}:
        raise GenerationVerificationError(f"매니페스트 서명 형식 오류: {generation_id}")
    value = signature.get("value")
    if signature.get("alg") != SIGNATURE_ALGORITHM or not isinstance(value, str):
        raise GenerationVerificationError(f"매니페스트 서명 형식 오류: {generation_id}")
    if re.fullmatch(r"[0-9a-fA-F]+", value) is None:
        raise GenerationVerificationError(f"매니페스트 서명 값 오류: {generation_id}")
    files = payload.get("files")
    if not isinstance(files, dict) or not files:
        raise GenerationVerificationError(f"매니페스트 파일 목록 오류: {generation_id}")
    for name, entry in files.items():
        if (
            not isinstance(name, str)
            or not name
            or name in {".", ".."}
            or Path(name).name != name
            or "/" in name
            or "\\" in name
        ):
            raise GenerationVerificationError(f"매니페스트 파일 이름 오류: {name!r}")
        if not isinstance(entry, dict) or not _is_hex64(entry.get("sha256")):
            raise GenerationVerificationError(f"매니페스트 항목 오류: {name}")
        size = entry.get("bytes")
        if isinstance(size, bool) or not isinstance(size, int) or size < 0:
            raise GenerationVerificationError(f"매니페스트 파일 크기 오류: {name}")
    return payload


def _verify_generation(slot: Path, generation_id: str, required: tuple[str, ...]) -> dict[str, Any]:
    gen_root = slot / GENERATIONS_DIRNAME
    try:
        root_st = gen_root.lstat()
    except OSError as exc:
        raise GenerationVerificationError(f"세대 폴더 없음: {generation_id}: {exc}") from exc
    if not stat.S_ISDIR(root_st.st_mode):
        raise GenerationVerificationError(f"세대 루트가 일반 폴더가 아닙니다: {generation_id}")
    try:
        root_entries = sorted(gen_root.iterdir())
    except OSError as exc:
        raise GenerationVerificationError(
            f"세대 폴더를 볼 수 없습니다: {generation_id}: {exc}"
        ) from exc
    if generation_id not in {entry.name for entry in root_entries}:
        raise GenerationVerificationError(f"세대 폴더 없음: {generation_id}")
    entry = gen_root / generation_id
    try:
        gen_st = entry.lstat()
    except OSError as exc:
        raise GenerationVerificationError(f"세대 폴더 없음: {generation_id}: {exc}") from exc
    if not stat.S_ISDIR(gen_st.st_mode):
        raise GenerationVerificationError(
            f"세대 폴더가 심볼릭 링크 또는 비폴더입니다: {generation_id}"
        )
    try:
        gen_dir = resolve_artifact_path(gen_root, generation_id)
        expected_dir = entry.resolve()
    except (ModelIntegrityError, OSError, ValueError, RuntimeError) as exc:
        raise GenerationVerificationError(str(exc)) from exc
    if gen_dir != expected_dir:
        raise GenerationVerificationError(f"세대 폴더 경로가 다릅니다: {generation_id}")
    first_manifest = _read_manifest_payload(gen_dir, generation_id)
    key = settings.MODEL_MANIFEST_SIGNING_KEY
    if not isinstance(key, str) or not key:
        raise GenerationVerificationError(f"매니페스트 서명 키 없음: {generation_id}")
    try:
        manifest = load_manifest(gen_dir)
    except (ModelIntegrityError, OSError, ValueError, RecursionError) as exc:
        raise GenerationVerificationError(f"매니페스트 검증 실패: {exc}") from exc
    if manifest is None:
        raise GenerationVerificationError(f"매니페스트 없음: {generation_id}")
    if not isinstance(manifest, dict):
        raise GenerationVerificationError(f"매니페스트 형식 오류: {generation_id}")
    if manifest != first_manifest:
        raise GenerationVerificationError(f"매니페스트가 다시 읽은 값과 다릅니다: {generation_id}")
    files = manifest["files"]
    missing = [name for name in required if name not in files]
    if missing:
        raise GenerationVerificationError(f"매니페스트에 필수 파일 없음: {missing}")
    try:
        entries = sorted(gen_dir.iterdir())
    except OSError as exc:
        raise GenerationVerificationError(
            f"세대 폴더를 볼 수 없습니다: {generation_id}: {exc}"
        ) from exc
    actual_entries: dict[str, Path] = {}
    for entry in entries:
        try:
            entry_st = entry.lstat()
        except OSError as exc:
            raise GenerationVerificationError(f"세대 항목 읽기 실패: {entry.name}: {exc}") from exc
        if not stat.S_ISREG(entry_st.st_mode):
            raise GenerationVerificationError(
                f"세대 항목이 심볼릭 링크 또는 일반 파일이 아닙니다: {entry.name}"
            )
        if entry.name == MANIFEST_FILENAME:
            continue
        actual_entries[entry.name] = entry
    actual_names = set(actual_entries)
    if actual_names != set(files):
        raise GenerationVerificationError(
            f"세대 파일 집합 불일치: {sorted(set(files) - actual_names)} {sorted(actual_names - set(files))}"
        )
    hashes: list[tuple[str, str]] = []
    for name in sorted(files):
        entry = files[name]
        target = resolve_artifact_path(gen_dir, name)
        try:
            actual_hash = sha256_file(target)
        except (ModelIntegrityError, OSError, ValueError, RecursionError) as exc:
            raise GenerationVerificationError(f"세대 파일 읽기 실패: {name}: {exc}") from exc
        if actual_hash != entry["sha256"]:
            raise GenerationVerificationError(f"세대 파일 체크섬 불일치: {name}")
        try:
            actual_size = actual_entries[name].lstat().st_size
        except OSError as exc:
            raise GenerationVerificationError(f"세대 파일 크기 확인 실패: {name}: {exc}") from exc
        if actual_size != entry["bytes"]:
            raise GenerationVerificationError(f"세대 파일 크기 불일치: {name}")
        hashes.append((name, actual_hash))
    return {
        "generation_id": generation_id,
        "content_checksum": _content_checksum(hashes),
        "files": sorted(set(files)),
    }


def _validate_decided_at(value: object) -> None:
    if not isinstance(value, str) or not value.strip():
        raise EvidenceError("교체 증거 판정 시각이 올바르지 않습니다")
    text = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise EvidenceError(f"교체 증거 판정 시각을 해석할 수 없습니다: {exc}") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise EvidenceError("교체 증거 판정 시각에 시간대가 없습니다")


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
    if not _is_hex64(evidence["sample_hash"]):
        raise EvidenceError("교체 증거 표본 해시 오류")
    if (
        not isinstance(evidence["code_commit"], str)
        or CODE_COMMIT_RE.fullmatch(evidence["code_commit"]) is None
    ):
        raise EvidenceError("교체 증거 코드 커밋 오류")
    _validate_decided_at(evidence["decided_at"])
    if evidence["verdict"] != APPROVED_VERDICT:
        raise EvidenceError(f"판정이 통과가 아닙니다: {evidence['verdict']!r}")
    try:
        _check_json_value(evidence)
        return _canonical_hash(evidence)
    except (TypeError, ValueError, RecursionError) as exc:
        raise EvidenceError(f"교체 증거를 정규화할 수 없습니다: {exc}") from exc


def _load_matches(ctx: _Ctx, expected: str) -> bool:
    try:
        loaded = ctx.load(ctx.slot, ctx.model_name)
    except (UnexpectedPointerError, SwapRecordError):
        raise
    except OSError as exc:
        _raise_slot_access_error(ctx.slot, exc)
        return False
    except Exception:
        return False
    return type(loaded) is str and loaded == expected


def _pointer_snapshot(slot_path: Path) -> _PointerState:
    written = _written_pointer_name(slot_path)
    try:
        resolved = active_generation_id(slot_path)
    except (OSError, ValueError, RecursionError) as exc:
        raise UnexpectedPointerError(f"포인터를 해석할 수 없습니다: {exc}") from exc
    return _PointerState(written, resolved)


def _same_path(left: Any, right: Path) -> bool:
    try:
        left_text = os.fspath(left)
    except TypeError:
        return False
    if isinstance(left_text, bytes):
        try:
            left_text = os.fsdecode(left_text)
        except UnicodeError:
            return False
    return os.path.normcase(os.path.abspath(left_text)) == os.path.normcase(
        os.path.abspath(os.fspath(right))
    )


def _raise_slot_access_error(slot_path: Path, cause: OSError) -> None:
    """포인터·교체 기록의 접근 오류를 세대 검증 실패와 분리합니다."""
    for name in (LIVE_FILENAME, LOCAL_LIVE_FILENAME):
        if _same_path(cause.filename, slot_path / name):
            raise UnexpectedPointerError(f"포인터에 접근할 수 없습니다: {cause}") from cause
    if _same_path(cause.filename, slot_path / SWAP_RECORD_FILENAME):
        raise SwapRecordError(f"교체 기록에 접근할 수 없습니다: {cause}") from cause


def _generation_metadata_unreadable(
    slot_path: Path, generation_id: str, cause: OSError | None = None
) -> bool:
    metadata_path = slot_path / GENERATIONS_DIRNAME / generation_id / "metadata.json"
    if cause is not None and cause.filename is not None:
        return _same_path(cause.filename, metadata_path)
    try:
        return not stat.S_ISREG(metadata_path.stat().st_mode)
    except OSError:
        return True


def _assert_verified_pointer(
    slot_path: Path, generation_id: str, *, resuming: bool = False
) -> bool:
    """적힌 포인터 변경과 예상 세대 메타데이터 접근 실패를 구분해 검증 결과를 돌려준다."""
    written = _written_pointer_name(slot_path)
    if written != generation_id:
        raise UnexpectedPointerError(
            f"적재 확인 중 포인터가 확인한 세대와 달라졌습니다: {generation_id!r}, {written!r}"
        )
    try:
        resolved = active_generation_id(slot_path)
    except OSError as exc:
        _raise_slot_access_error(slot_path, exc)
        # 경로 정보가 없는 해석기 오류는 승격 재개 시 기존 복구 규칙을 유지합니다.
        if resuming and exc.filename is None:
            return False
        if _generation_metadata_unreadable(slot_path, generation_id, exc):
            return False
        raise UnexpectedPointerError(f"포인터를 해석할 수 없습니다: {exc}") from exc
    except (ValueError, RecursionError) as exc:
        if resuming:
            return False
        raise UnexpectedPointerError(f"포인터를 해석할 수 없습니다: {exc}") from exc
    if resolved != generation_id:
        # LIVE.local 의 메타데이터가 사라지면 해석기가 LIVE 로 넘어갈 수 있습니다.
        if _generation_metadata_unreadable(slot_path, generation_id):
            return False
        raise UnexpectedPointerError(
            f"적재 확인 중 포인터가 확인한 세대와 달라졌습니다: {generation_id!r}, {written!r}, {resolved!r}"
        )
    return True


def _verified_load(ctx: _Ctx, generation_id: str, checksum: str) -> bool:
    if not _assert_verified_pointer(ctx.slot, generation_id):
        return False
    verified = (
        _generation_info(ctx, generation_id, checksum)
        and _load_matches(ctx, generation_id)
        and _generation_info(ctx, generation_id, checksum)
    )
    return _assert_verified_pointer(ctx.slot, generation_id) and verified


def _generation_info(ctx: _Ctx, generation_id: str, checksum: str) -> bool:
    try:
        info = verify_generation(ctx.slot, generation_id, ctx.required_files)
    except GenerationVerificationError:
        return False
    return info["content_checksum"] == checksum


def _next_transition_record(
    record: dict[str, Any], stage: str, *, model_name: str, now: str
) -> dict[str, Any]:
    if stage not in TRANSITIONS.get(str(record["stage"]), frozenset()):
        raise SwapRecordError(f"허용되지 않은 단계 전이입니다: {record['stage']} -> {stage}")
    nxt = dict(record)
    nxt["stage"] = stage
    nxt["usage_blocked"] = stage in BLOCKING_STAGES
    nxt["updated_at"] = now
    nxt["audit_pending"] = [dict(event) for event in record["audit_pending"]]
    nxt["rolled_back_checksums"] = list(record["rolled_back_checksums"])
    if stage != STAGE_IDLE:
        seq = int(record["audit_seq"]) + 1
        nxt["audit_seq"] = seq
        event = {key: record[key] for key in EVENT_COPY}
        event |= {
            "audit_key": f"slot-swap:{record['slot_id']}:{record['attempt']}:{seq}",
            "attempt": record["attempt"],
            "seq": seq,
            "model_name": model_name,
            "stage": stage,
            "timestamp": now,
        }
        nxt["audit_pending"] = [*nxt["audit_pending"], event]
    return nxt


def _write_transition(ctx: _Ctx, record: dict[str, Any], next_record: dict[str, Any]) -> None:
    _write_record(ctx.slot, next_record)
    record.clear()
    record.update(next_record)


def _transition(ctx: _Ctx, record: dict[str, Any], stage: str) -> None:
    next_record = _next_transition_record(record, stage, model_name=ctx.model_name, now=ctx.clock())
    _write_transition(ctx, record, next_record)


def _record_fits(record: dict[str, Any]) -> bool:
    try:
        _sealed_record(record)
    except SwapRecordError as exc:
        if "크기 상한" not in str(exc):
            raise
        return False
    return True


def _confirm_recovery_state(ctx: _Ctx, record: dict[str, Any]) -> None:
    written = _written_pointer_name(ctx.slot)
    if not _pointer_state_allowed(record, written):
        raise UnexpectedPointerError(f"현재 포인터가 기록 단계와 맞지 않습니다: {written!r}")
    current = _read_record(ctx.slot)
    if current["record_hash"] != record["record_hash"]:
        raise SwapRecordError("교체 기록이 디스크 내용과 달라 복구를 계속할 수 없습니다")


def _recovery_transition(ctx: _Ctx, record: dict[str, Any], stage: str) -> None:
    now = ctx.clock()
    next_record = _next_transition_record(record, stage, model_name=ctx.model_name, now=now)
    if not _record_fits(next_record):
        _confirm_recovery_state(ctx, record)
        _flush_audit(ctx, record)
        next_record = _next_transition_record(record, stage, model_name=ctx.model_name, now=now)
    _write_transition(ctx, record, next_record)


def _flush_audit(ctx: _Ctx, record: dict[str, Any]) -> None:
    """대기 감사 사건을 동기 수신자에게 보낸다. None 또는 정확히 True 만 성공으로 본다."""
    while record["audit_pending"]:
        event = dict(record["audit_pending"][0])
        try:
            accepted: object = ctx.audit(dict(event))
        except Exception as exc:
            raise AuditRecordingError(f"감사 기록에 실패했습니다: {exc}") from exc
        if inspect.isawaitable(accepted):
            if inspect.iscoroutine(accepted):
                with suppress(Exception):
                    accepted.close()
            raise AuditRecordingError("감사 수신자는 비동기 함수가 아니라 동기 함수여야 합니다")
        if accepted is not None and accepted is not True:
            raise AuditRecordingError("감사 수신자는 None 또는 True만 반환해야 합니다")
        record["audit_pending"].pop(0)
        _write_record(ctx.slot, record)


def _pointer_path_exists(path: Path) -> bool:
    try:
        os.lstat(path)
    except FileNotFoundError:
        return False
    except OSError as exc:
        raise UnexpectedPointerError(f"포인터 상태를 확인할 수 없습니다: {path}: {exc}") from exc
    return True


def _written_pointer_name(slot_path: Path) -> str:
    local = slot_path / LOCAL_LIVE_FILENAME
    pointer = local if _pointer_path_exists(local) else slot_path / LIVE_FILENAME
    data = _read_bounded_file(
        pointer,
        POINTER_MAX_BYTES,
        error_cls=UnexpectedPointerError,
        label="포인터",
    )
    try:
        raw = data.decode("utf-8")
    except UnicodeError as exc:
        raise UnexpectedPointerError(f"포인터를 UTF-8 로 읽을 수 없습니다: {exc}") from exc
    name = raw.strip()
    if not _is_generation_name(name):
        raise UnexpectedPointerError(f"포인터 내용이 올바르지 않습니다: {name!r}")
    return name


def _check_pointer_write_path(slot_path: Path) -> None:
    local = slot_path / LOCAL_LIVE_FILENAME
    live = slot_path / LIVE_FILENAME
    write_path = live_pointer_write_path(slot_path)
    if _pointer_path_exists(local):
        if write_path != local:
            raise UnexpectedPointerError(f"LIVE.local 과 포인터 쓰기 경로가 다릅니다: {write_path}")
    elif _pointer_path_exists(live):
        if write_path not in (live, local):
            raise UnexpectedPointerError(f"LIVE 와 포인터 쓰기 경로가 다릅니다: {write_path}")
    else:
        raise UnexpectedPointerError("포인터 파일이 없습니다")


def _change_pointer(slot_path: Path, record: dict[str, Any], target: str) -> None:
    _check_pointer_write_path(slot_path)
    allowed = {record["previous_generation"], record["candidate_generation"]}
    written = _written_pointer_name(slot_path)
    if written not in allowed:
        raise UnexpectedPointerError(f"현재 포인터가 이 시도의 세대 밖입니다: {written!r}")
    if target not in allowed:
        raise UnexpectedPointerError(f"목표 세대가 이 시도의 세대 밖입니다: {target!r}")
    try:
        publish_live(slot_path, target)
    except Exception as exc:
        if isinstance(exc, OSError) and _generation_metadata_unreadable(slot_path, target, exc):
            raise GenerationVerificationError(
                f"공개할 세대의 메타데이터를 확인할 수 없습니다: {target}"
            ) from exc
        raise _PointerWriteError(f"포인터 쓰기에 실패했습니다: {target}: {exc}") from exc
    try:
        after = _pointer_snapshot(slot_path)
    except UnexpectedPointerError as exc:
        cause = exc.__cause__
        if (
            isinstance(cause, OSError)
            and _generation_metadata_unreadable(slot_path, target, cause)
            and _written_pointer_name(slot_path) == target
        ):
            raise GenerationVerificationError(
                f"포인터 변경 뒤 대상 세대 메타데이터를 확인할 수 없습니다: {target}"
            ) from exc
        raise
    if after.written != target:
        raise UnexpectedPointerError(
            f"포인터 변경 뒤 적힌 이름이 목표와 다릅니다: {after.written!r}, {after.resolved!r}"
        )


def _pointer_state_allowed(record: dict[str, Any], pointer_name: str) -> bool:
    stage = record["stage"]
    prev, cand = record["previous_generation"], record["candidate_generation"]
    if stage in (STAGE_INTENT, STAGE_PUBLISHED, STAGE_ROLLING_BACK, STAGE_ROLLBACK_FAILED):
        return pointer_name in (prev, cand)
    if stage == STAGE_PROMOTED:
        return pointer_name == cand
    return pointer_name == prev


def _record_candidate_failure(record: dict[str, Any]) -> None:
    checksum = record["candidate_checksum"]
    history = record["rolled_back_checksums"]
    if checksum and checksum not in history:
        record["rolled_back_checksums"] = [*history, checksum]


def _fail_rollback(ctx: _Ctx, record: dict[str, Any], reason: str) -> NoReturn:
    try:
        _recovery_transition(ctx, record, STAGE_ROLLBACK_FAILED)
    except AuditRecordingError as exc:
        raise RollbackFailedError(f"{reason} (감사 기록 실패: {exc})") from exc
    try:
        _flush_audit(ctx, record)
    except AuditRecordingError as exc:
        raise RollbackFailedError(f"{reason} (감사 기록 실패: {exc})") from exc
    raise RollbackFailedError(reason)


def _perform_rollback(ctx: _Ctx, record: dict[str, Any]) -> None:
    previous, checksum = record["previous_generation"], record["previous_checksum"]
    written = _written_pointer_name(ctx.slot)
    if not _pointer_state_allowed(record, written):
        raise UnexpectedPointerError(f"현재 포인터가 기록 단계와 맞지 않습니다: {written!r}")
    if not _generation_info(ctx, previous, checksum):
        _fail_rollback(ctx, record, "직전 세대 확인에 실패했습니다")
    if written != previous:
        try:
            _change_pointer(ctx.slot, record, previous)
        except (GenerationVerificationError, _PointerWriteError) as exc:
            _fail_rollback(ctx, record, f"직전 세대 포인터 변경에 실패했습니다: {exc}")
    if not _verified_load(ctx, previous, checksum):
        _fail_rollback(ctx, record, "직전 세대 적재 확인에 실패했습니다")
    if not _assert_verified_pointer(ctx.slot, previous):
        _fail_rollback(ctx, record, "복구 확정 전에 직전 세대 메타데이터를 확인할 수 없습니다")
    _recovery_transition(ctx, record, STAGE_ROLLED_BACK)
    if not _generation_info(ctx, previous, checksum):
        _fail_rollback(ctx, record, "되돌리기 기록 뒤 직전 세대 확인에 실패했습니다")
    _flush_audit(ctx, record)


def _rollback_result(
    ctx: _Ctx, record: dict[str, Any], *, record_failure: bool = False
) -> dict[str, Any]:
    _confirm_recovery_state(ctx, record)
    if record["stage"] != STAGE_ROLLING_BACK:
        if record_failure:
            _record_candidate_failure(record)
        _recovery_transition(ctx, record, STAGE_ROLLING_BACK)
    _perform_rollback(ctx, record)
    return record


def initialize_slot(
    slot: Path | str, *, required_files: Sequence[str], clock: Callable[[], str] = _default_clock
) -> dict[str, Any]:
    """교체 기록이 없는 슬롯에 현재 서빙 세대 기준의 idle 기록을 만듭니다.

    교체 기록 부재만으로 첫 설치와 기록 유실을 구분할 수 없으므로 자동화는 이 함수를 부르지 않고 사람의 명시적 초기화 절차에서만 사용합니다.
    """
    required = _require_files(required_files)
    slot_path = _canonical_slot_path(slot)
    with slot_lock(slot_path):
        if _record_exists(slot_path):
            raise SlotSwapError("교체 기록이 이미 있습니다")
        state = _pointer_snapshot(slot_path)
        if not state.resolved:
            raise SlotSwapError("현재 포인터가 가리키는 세대가 없습니다")
        if state.written != state.resolved:
            raise SlotSwapError("적힌 포인터와 해석 결과가 달라 기록을 만들지 않습니다")
        generation = state.resolved
        try:
            info = verify_generation(slot_path, generation, required)
        except GenerationVerificationError as exc:
            raise SlotSwapError(f"현재 세대 확인에 실패했습니다: {exc}") from exc
        prev = (generation, info["content_checksum"])
        record = _new_record(uuid.uuid4().hex, 0, prev, ("", ""), "", [], clock())
        _write_record(slot_path, record, initial=True)
        return record


def swap_generation(
    slot: Path | str,
    *,
    model_name: str,
    evidence: dict[str, Any],
    required_files: Sequence[str],
    load_check: Callable[[Path, str], object],
    record_audit: AuditReceiver,
    clock: Callable[[], str] = _default_clock,
) -> dict[str, Any]:
    """검증된 후보 세대를 불변 세대 교체 절차로 공개하고 승격합니다.

    감사 사건의 promoted 와 rolled_back 은 그 시각의 확인 사실이며 이후 사건이 있으면 최종 상태를 뜻하지 않습니다. 감사 수신자는 None 또는 정확히 True 만 성공으로 반환해야 하며 그 밖의 반환값과 예외는 실패로 다룹니다.
    """
    required = _require_files(required_files)
    slot_path = _canonical_slot_path(slot)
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
        current_id = (
            record["candidate_generation"]
            if record["stage"] == STAGE_PROMOTED
            else record["previous_generation"]
        )
        current_checksum = (
            record["candidate_checksum"]
            if record["stage"] == STAGE_PROMOTED
            else record["previous_checksum"]
        )
        if prev_id != current_id or previous_checksum != current_checksum:
            raise EvidenceError("완료 기록의 현행 세대·체크섬이 증거 기준과 다릅니다")
        state = _pointer_snapshot(slot_path)
        if state.written != prev_id or state.resolved != prev_id:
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
        _ensure_swap_records_fit(
            new_record,
            model_name=ctx.model_name,
            now=str(new_record["updated_at"]),
            candidate_checksum=candidate_checksum,
        )
        _transition(ctx, new_record, STAGE_INTENT)
        try:
            _flush_audit(ctx, new_record)
        except AuditRecordingError:
            _transition(ctx, new_record, STAGE_ABORTED)
            raise
        try:
            _change_pointer(slot_path, new_record, cand_id)
        except (GenerationVerificationError, _PointerWriteError) as exc:
            candidate_failed = isinstance(exc, GenerationVerificationError)
            written = _written_pointer_name(slot_path)
            if written == prev_id and _assert_verified_pointer(slot_path, prev_id):
                if candidate_failed:
                    _record_candidate_failure(new_record)
                _transition(ctx, new_record, STAGE_ABORTED)
                _flush_audit(ctx, new_record)
                return new_record
            if written == cand_id and (
                candidate_failed or _assert_verified_pointer(slot_path, cand_id)
            ):
                return _rollback_result(ctx, new_record, record_failure=candidate_failed)
            raise UnexpectedPointerError(
                f"포인터 쓰기 실패 뒤 상태가 예상 밖입니다: {written!r}"
            ) from exc
        _transition(ctx, new_record, STAGE_PUBLISHED)
        if not _verified_load(ctx, cand_id, candidate_checksum):
            return _rollback_result(ctx, new_record, record_failure=True)
        if not _assert_verified_pointer(slot_path, cand_id):
            return _rollback_result(ctx, new_record, record_failure=True)
        _transition(ctx, new_record, STAGE_PROMOTED)
        if not _generation_info(ctx, cand_id, candidate_checksum):
            return _rollback_result(ctx, new_record, record_failure=True)
        if not _assert_verified_pointer(slot_path, cand_id):
            return _rollback_result(ctx, new_record, record_failure=True)
        _flush_audit(ctx, new_record)
        return new_record


def resume_swap(
    slot: Path | str,
    *,
    model_name: str,
    required_files: Sequence[str],
    load_check: Callable[[Path, str], object],
    record_audit: AuditReceiver,
    clock: Callable[[], str] = _default_clock,
) -> dict[str, Any]:
    """중단된 교체를 기록과 실제 포인터에 맞춰 재개합니다.

    감사 재전송은 같은 audit_key 를 다시 보낼 수 있으며, 완료 사건은 그 시각의 확인 사실입니다. 감사 수신자는 None 또는 정확히 True 만 성공으로 반환해야 하며 그 밖의 반환값과 예외는 AuditRecordingError 로 처리합니다.
    """
    required = _require_files(required_files)
    slot_path = _canonical_slot_path(slot)
    ctx = _Ctx(slot_path, model_name, required, load_check, record_audit, clock)
    with slot_lock(slot_path):
        record = _read_record(slot_path)
        written = _written_pointer_name(slot_path)
        if not _pointer_state_allowed(record, written):
            raise UnexpectedPointerError(f"현재 포인터가 기록 단계와 맞지 않습니다: {written!r}")
        stage = record["stage"]
        previous = record["previous_generation"]
        if stage == STAGE_IDLE:
            state = _pointer_snapshot(slot_path)
            if state.written != previous or state.resolved != previous:
                raise UnexpectedPointerError(
                    f"초기 기록의 포인터가 서빙 세대와 다릅니다: {state.written!r}, {state.resolved!r}"
                )
            if not _generation_info(ctx, previous, record["previous_checksum"]):
                raise GenerationVerificationError("초기 기록의 서빙 세대 확인에 실패했습니다")
            return record
        if stage == STAGE_PROMOTED:
            candidate, checksum = record["candidate_generation"], record["candidate_checksum"]
            if not _generation_info(ctx, candidate, checksum):
                return _rollback_result(ctx, record, record_failure=True)
            if not _assert_verified_pointer(slot_path, candidate, resuming=True):
                return _rollback_result(ctx, record, record_failure=True)
            _flush_audit(ctx, record)
            return record
        if stage in FINAL_STAGES:
            state = _pointer_snapshot(slot_path)
            if state.written != previous or state.resolved != previous:
                raise UnexpectedPointerError(
                    f"완료된 기록의 포인터가 서빙 세대와 다릅니다: {state.written!r}, {state.resolved!r}"
                )
            if not _generation_info(ctx, previous, record["previous_checksum"]):
                raise GenerationVerificationError("완료된 기록의 서빙 세대 확인에 실패했습니다")
            _flush_audit(ctx, record)
            return record
        if stage in (STAGE_ROLLING_BACK, STAGE_ROLLBACK_FAILED):
            return _rollback_result(ctx, record, record_failure=False)
        if stage == STAGE_INTENT and written == previous:
            if not _generation_info(ctx, previous, record["previous_checksum"]):
                raise GenerationVerificationError("중단된 의도의 직전 세대 확인에 실패했습니다")
            _transition(ctx, record, STAGE_ABORTED)
            _flush_audit(ctx, record)
            return record
        return _rollback_result(ctx, record, record_failure=False)


def rollback_to_previous(
    slot: Path | str,
    *,
    model_name: str,
    required_files: Sequence[str],
    load_check: Callable[[Path, str], object],
    record_audit: AuditReceiver,
    clock: Callable[[], str] = _default_clock,
) -> dict[str, Any]:
    """현재 교체 시도를 직전 세대로 되돌립니다.

    rolled_back 감사 사건은 그 시각의 확인 사실이며 이후 사건이 있으면 최종 상태를 뜻하지 않습니다. 복구 실패와 감사 실패가 겹치면 RollbackFailedError 를 원인과 함께 냅니다. 감사 수신자는 None 또는 정확히 True 만 성공으로 반환해야 하며 그 밖의 반환값과 예외는 AuditRecordingError 로 처리합니다.
    """
    required = _require_files(required_files)
    slot_path = _canonical_slot_path(slot)
    ctx = _Ctx(slot_path, model_name, required, load_check, record_audit, clock)
    with slot_lock(slot_path):
        record = _read_record(slot_path)
        written = _written_pointer_name(slot_path)
        if not _pointer_state_allowed(record, written):
            raise UnexpectedPointerError(f"현재 포인터가 기록 단계와 맞지 않습니다: {written!r}")
        stage = record["stage"]
        if stage == STAGE_IDLE:
            raise SlotSwapError("교체 시도 기록이 없어 되돌릴 수 없습니다")
        if stage in (STAGE_ABORTED, STAGE_ROLLED_BACK):
            raise SlotSwapError("이미 끝난 교체 시도는 되돌릴 수 없습니다")
        if stage == STAGE_INTENT and written == record["previous_generation"]:
            if not _generation_info(
                ctx, record["previous_generation"], record["previous_checksum"]
            ):
                raise GenerationVerificationError("중단된 의도의 직전 세대 확인에 실패했습니다")
            _transition(ctx, record, STAGE_ABORTED)
            _flush_audit(ctx, record)
            return record
        return _rollback_result(ctx, record, record_failure=stage == STAGE_PROMOTED)


def _serving_generation(slot_path: Path) -> str:
    try:
        return _pointer_snapshot(slot_path).resolved
    except (SlotSwapError, OSError, ValueError, TypeError, RecursionError):
        return ""


def serving_usability(
    slot: Path | str, *, required_files: Sequence[str], model_name: str = ""
) -> dict[str, Any]:
    """기록과 실제 포인터·세대 상태를 보고 서빙 사용 가능 여부를 판단합니다."""
    del model_name
    required = _require_files(required_files)
    slot_path = _canonical_slot_path(slot)
    try:
        record = _read_record(slot_path)
    except RecordMissingError:
        return {
            "usable": False,
            "reason": "record_missing",
            "generation": _serving_generation(slot_path),
        }
    except SwapRecordError:
        return {
            "usable": False,
            "reason": "record_invalid",
            "generation": _serving_generation(slot_path),
        }
    try:
        state = _pointer_snapshot(slot_path)
    except (SlotSwapError, OSError, ValueError, RecursionError):
        return {"usable": False, "reason": "pointer_mismatch", "generation": ""}
    generation = state.resolved
    stage = record["stage"]
    reasons = {STAGE_ROLLBACK_FAILED: "rollback_failed", STAGE_ROLLING_BACK: "rolling_back"}
    if stage in BLOCKING_STAGES or stage in {STAGE_INTENT, STAGE_PUBLISHED}:
        reason = reasons.get(stage, "swap_in_progress")
        return {"usable": False, "reason": reason, "generation": generation}
    promoted = stage == STAGE_PROMOTED
    expected = record["candidate_generation"] if promoted else record["previous_generation"]
    checksum = record["candidate_checksum"] if promoted else record["previous_checksum"]
    if state.written != expected or state.resolved != expected:
        return {"usable": False, "reason": "pointer_mismatch", "generation": generation}
    try:
        info = verify_generation(slot_path, expected, required)
    except GenerationVerificationError as exc:
        return {"usable": False, "reason": f"generation_invalid: {exc}", "generation": generation}
    except (OSError, ValueError, TypeError, RecursionError) as exc:
        return {"usable": False, "reason": f"generation_invalid: {exc}", "generation": generation}
    if info["content_checksum"] != checksum:
        return {"usable": False, "reason": "checksum_mismatch", "generation": generation}
    try:
        after_record = _read_record(slot_path)
        after_state = _pointer_snapshot(slot_path)
    except (SlotSwapError, OSError, ValueError, RecursionError):
        return {"usable": False, "reason": "swap_in_progress", "generation": generation}
    if after_record["record_hash"] != record["record_hash"] or after_state != state:
        return {"usable": False, "reason": "swap_in_progress", "generation": generation}
    return {"usable": True, "reason": "", "generation": generation}
