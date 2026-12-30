"""모델 슬롯 교체·복구 엔진(src/ml/slot_swap.py)의 동작과 장애 복구를 검증합니다."""

from __future__ import annotations

import builtins
import errno
import io
import json
import os
import shutil
import subprocess
import sys
from contextlib import suppress
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from src.app.core.config import settings
from src.ml.model_integrity import MANIFEST_FILENAME, ModelIntegrityError, write_manifest
from src.ml.promotion import active_generation_id, live_pointer_write_path, publish_live

SIGNING_KEY = "slot-swap-test-signing-key"
MODEL_NAME = "servic"
TS = "2026-12-28T00:00:00+00:00"
REQUIRED = ("model.bin", "model_q05.bin", "metadata.json")
RECORD_NAME = "slot_swap_record.json"


@pytest.fixture(autouse=True)
def _signed_manifest_settings(monkeypatch):
    monkeypatch.setattr(settings, "MODEL_MANIFEST_SIGNING_KEY", SIGNING_KEY)
    monkeypatch.setattr(settings, "ENVIRONMENT", "development")


@pytest.fixture(autouse=True)
def _isolate_slot_git_markers(tmp_path, monkeypatch):
    """작업 트리 안의 임시 슬롯도 시험이 만든 Git 표시만 보도록 합니다."""
    if not tmp_path.is_relative_to(Path(__file__).resolve().parents[1]):
        return
    markers = {parent / name for parent in tmp_path.parents for name in (".git", ".gitignore")}
    exists = Path.exists

    def isolated_exists(path, *args, **kwargs):
        return path not in markers and exists(path, *args, **kwargs)

    monkeypatch.setattr(Path, "exists", isolated_exists)


def _ss() -> Any:
    try:
        import src.ml.slot_swap as slot_swap
    except ImportError as exc:
        raise AssertionError("src/ml/slot_swap.py 구현이 필요합니다") from exc
    return slot_swap


class Recorder:
    """감사 수신자 대역. 같은 audit_key 는 처음 것만 남긴다."""

    def __init__(self, *, fail_on_call: int | None = None, fail_from: int | None = None):
        self.events: list[dict[str, Any]] = []
        self.calls: list[dict[str, Any]] = []
        self.by_key: dict[str, dict[str, Any]] = {}
        self.fail_on_call = fail_on_call
        self.fail_from = fail_from
        self.call_count = 0

    def __call__(self, event: dict[str, Any]) -> None:
        self.call_count += 1
        if self.fail_on_call is not None and self.call_count == self.fail_on_call:
            raise RuntimeError("audit unavailable")
        if self.fail_from is not None and self.call_count >= self.fail_from:
            raise RuntimeError("audit unavailable")
        self.calls.append(dict(event))
        key = event["audit_key"]
        if key not in self.by_key:
            self.by_key[key] = dict(event)
            self.events.append(dict(event))

    @property
    def duplicate_calls(self) -> int:
        return len(self.calls) - len(self.events)

    def stages(self) -> list[str]:
        return [event["stage"] for event in self.events]


def _make_generation(
    slot: Path, gid: str, *, q05: bool = True, meta: bool = True, extra: str | None = None
) -> Path:
    gen_dir = slot / "generations" / gid
    gen_dir.mkdir(parents=True, exist_ok=True)
    (gen_dir / "model.bin").write_bytes(f"{gid}-point".encode())
    if q05:
        (gen_dir / "model_q05.bin").write_bytes(f"{gid}-quantile".encode())
    if meta:
        (gen_dir / "metadata.json").write_text(
            json.dumps({"name": MODEL_NAME, "version": gid, "model_file": "model.bin"}),
            encoding="utf-8",
        )
    write_manifest(gen_dir)
    if extra:
        (gen_dir / extra).write_bytes(b"extra")
    return gen_dir


def _setup(
    root: Path,
    *,
    gens: tuple[str, ...] = ("A", "B"),
    pointer: str = "A",
    git_marker: bool = True,
    initialize: bool = True,
) -> SimpleNamespace:
    slot_swap = _ss()
    root.mkdir(parents=True, exist_ok=True)
    slot = root / "slot"
    slot.mkdir(parents=True, exist_ok=True)
    if git_marker:
        (slot / ".gitignore").write_text("LIVE.local\n", encoding="utf-8")
    dirs: dict[str, Path] = {}
    infos: dict[str, dict[str, Any]] = {}
    for gid in gens:
        dirs[gid] = _make_generation(slot, gid)
        infos[gid] = slot_swap.verify_generation(slot, gid, REQUIRED)
    if pointer:
        publish_live(slot, pointer)
    if initialize:
        slot_swap.initialize_slot(slot, required_files=REQUIRED, clock=lambda: TS)
    return SimpleNamespace(slot=slot, dirs=dirs, infos=infos, root=root)


def _setup_pointer_layout(root: Path, layout: str) -> SimpleNamespace:
    if layout == "local_only":
        return _setup(root, git_marker=True)
    if layout == "live_only":
        return _setup(root, git_marker=False)
    env = _setup(root, git_marker=True)
    (env.slot / "LIVE").write_text("A\n", encoding="utf-8")
    return env


def _evidence(
    env: SimpleNamespace, prev: str = "A", cand: str = "B", **overrides: Any
) -> dict[str, Any]:
    evidence: dict[str, Any] = {
        "champion_generation": prev,
        "champion_checksum": env.infos.get(prev, {}).get("content_checksum", "0" * 64),
        "challenger_generation": cand,
        "challenger_checksum": env.infos.get(cand, {}).get("content_checksum", "0" * 64),
        "sample_hash": "a" * 64,
        "code_commit": "0123456789abcdef0123456789abcdef01234567",
        "decided_at": TS,
        "verdict": "approved",
        "stats_summary": {"n": 25, "auc": 0.81},
    }
    evidence.update(overrides)
    return evidence


def _default_load(slot: Path, model_name: str) -> str:
    del model_name
    return active_generation_id(slot)


def _swap(
    env: SimpleNamespace,
    recorder: Recorder,
    *,
    evidence: dict[str, Any] | None = None,
    load: Any = None,
    required: Any = REQUIRED,
) -> dict[str, Any]:
    slot_swap = _ss()
    return slot_swap.swap_generation(
        env.slot,
        model_name=MODEL_NAME,
        evidence=_evidence(env) if evidence is None else evidence,
        required_files=required,
        load_check=_default_load if load is None else load,
        record_audit=recorder,
        clock=lambda: TS,
    )


def _resume(
    env: SimpleNamespace,
    recorder: Recorder,
    *,
    load: Any = None,
    required: Any = REQUIRED,
) -> dict[str, Any]:
    slot_swap = _ss()
    return slot_swap.resume_swap(
        env.slot,
        model_name=MODEL_NAME,
        required_files=required,
        load_check=_default_load if load is None else load,
        record_audit=recorder,
        clock=lambda: TS,
    )


def _rollback(
    env: SimpleNamespace,
    recorder: Recorder,
    *,
    load: Any = None,
    required: Any = REQUIRED,
) -> dict[str, Any]:
    slot_swap = _ss()
    return slot_swap.rollback_to_previous(
        env.slot,
        model_name=MODEL_NAME,
        required_files=required,
        load_check=_default_load if load is None else load,
        record_audit=recorder,
        clock=lambda: TS,
    )


def _record(env: SimpleNamespace) -> dict[str, Any]:
    slot_swap = _ss()
    return slot_swap._read_record(env.slot)


def _reseal(record: dict[str, Any]) -> dict[str, Any]:
    slot_swap = _ss()
    record["record_hash"] = slot_swap._canonical_hash(
        {key: value for key, value in record.items() if key != "record_hash"}
    )
    return record


def _write_raw_record(env: SimpleNamespace, record: dict[str, Any]) -> None:
    (env.slot / RECORD_NAME).write_text(
        json.dumps(record, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def _prepare_published(env: SimpleNamespace, recorder: Recorder | None = None) -> Recorder:
    slot_swap = _ss()
    rec = Recorder(fail_on_call=2) if recorder is None else recorder
    with pytest.raises(slot_swap.AuditRecordingError):
        _swap(env, rec)
    record = _record(env)
    assert record["stage"] == "promoted"
    assert active_generation_id(env.slot) == "B"
    assert [e["stage"] for e in record["audit_pending"]] == ["published", "promoted"]
    return rec


# ---------------------------------------------------------------- 기본 흐름


def test_initialize_idle_and_duplicate_rejection(tmp_path):
    slot_swap = _ss()
    env = _setup(tmp_path)
    record = _record(env)
    assert record["stage"] == "idle"
    assert record["attempt"] == 0
    assert record["previous_generation"] == "A"
    assert record["previous_checksum"] == env.infos["A"]["content_checksum"]
    assert record["candidate_generation"] == ""
    assert record["audit_pending"] == []
    raw = (env.slot / RECORD_NAME).read_text(encoding="utf-8")
    with pytest.raises(slot_swap.SlotSwapError):
        slot_swap.initialize_slot(env.slot, required_files=REQUIRED, clock=lambda: TS)
    assert (env.slot / RECORD_NAME).read_text(encoding="utf-8") == raw


def test_initialize_without_valid_pointer_creates_nothing(tmp_path):
    slot_swap = _ss()
    slot = tmp_path / "slot"
    slot.mkdir()
    (slot / ".gitignore").write_text("LIVE.local\n", encoding="utf-8")
    with pytest.raises(slot_swap.SlotSwapError):
        slot_swap.initialize_slot(slot, required_files=REQUIRED, clock=lambda: TS)
    assert not (slot / RECORD_NAME).exists()


def test_successful_swap_orders_start_audit_before_pointer_change(tmp_path):
    slot_swap = _ss()
    env = _setup(tmp_path)
    seen: list[tuple[str, str]] = []
    rec = Recorder()

    def audit(event: dict[str, Any]) -> None:
        seen.append((event["stage"], active_generation_id(env.slot)))
        rec(event)

    result = slot_swap.swap_generation(
        env.slot,
        model_name=MODEL_NAME,
        evidence=_evidence(env),
        required_files=REQUIRED,
        load_check=_default_load,
        record_audit=audit,
        clock=lambda: TS,
    )
    assert result["stage"] == "promoted"
    assert active_generation_id(env.slot) == "B"
    assert seen == [("intent", "A"), ("published", "B"), ("promoted", "B")]
    record = _record(env)
    assert record["stage"] == "promoted"
    assert record["attempt"] == 1
    assert record["usage_blocked"] is False
    assert record["audit_pending"] == []
    assert rec.stages() == ["intent", "published", "promoted"]
    assert len({e["audit_key"] for e in rec.events}) == 3
    assert [e["seq"] for e in rec.events] == [1, 2, 3]
    usage = slot_swap.serving_usability(env.slot, required_files=REQUIRED)
    assert usage == {"usable": True, "reason": "", "generation": "B"}


@pytest.mark.parametrize("mode", ["local_only", "live_only", "both"])
def test_pointer_modes_resolve_candidate_after_swap(tmp_path, mode):
    git_marker = mode in {"local_only", "both"}
    env = _setup(tmp_path, git_marker=git_marker)
    if mode == "both":
        (env.slot / "LIVE").write_text("A\n", encoding="utf-8")
    if mode == "live_only":
        assert not (env.slot / "LIVE.local").exists()
        assert live_pointer_write_path(env.slot) == env.slot / "LIVE"
    assert active_generation_id(env.slot) == "A"
    rec = Recorder()
    result = _swap(env, rec)
    assert result["stage"] == "promoted"
    pointer = live_pointer_write_path(env.slot)
    assert pointer.read_text(encoding="utf-8").strip() == "B"
    assert active_generation_id(env.slot) == "B"
    if mode == "both":
        assert (env.slot / "LIVE.local").read_text(encoding="utf-8").strip() == "B"


def test_evidence_fields_verdict_and_champion_checksum_required(tmp_path):
    slot_swap = _ss()
    env = _setup(tmp_path)
    rec = Recorder()
    before = (env.slot / RECORD_NAME).read_text(encoding="utf-8")
    missing = _evidence(env)
    missing.pop("sample_hash")
    with pytest.raises(slot_swap.EvidenceError):
        _swap(env, rec, evidence=missing)
    rejected = _evidence(env, verdict="rejected")
    with pytest.raises(slot_swap.EvidenceError):
        _swap(env, rec, evidence=rejected)
    wrong_champion = _evidence(env, champion_checksum="0" * 64)
    with pytest.raises(slot_swap.EvidenceError):
        _swap(env, rec, evidence=wrong_champion)
    assert active_generation_id(env.slot) == "A"
    assert (env.slot / RECORD_NAME).read_text(encoding="utf-8") == before
    assert rec.calls == []
    assert _record(env)["stage"] == "idle"


def test_swap_rejects_stale_or_mismatched_evidence(tmp_path):
    slot_swap = _ss()
    env = _setup(tmp_path)
    rec = Recorder()
    _swap(env, rec)
    before = (env.slot / RECORD_NAME).read_text(encoding="utf-8")
    stale = _evidence(env, "A", "B")
    with pytest.raises(slot_swap.EvidenceError):
        _swap(env, Recorder(), evidence=stale)
    assert active_generation_id(env.slot) == "B"
    assert (env.slot / RECORD_NAME).read_text(encoding="utf-8") == before
    bad_checksum = _evidence(env, "B", "C", challenger_checksum="0" * 64)
    with pytest.raises(slot_swap.EvidenceError):
        _swap(env, Recorder(), evidence=bad_checksum)
    assert active_generation_id(env.slot) == "B"
    assert (env.slot / RECORD_NAME).read_text(encoding="utf-8") == before


def test_pointer_write_path_mismatch_with_local_live_rejected_before_start(tmp_path):
    slot_swap = _ss()
    slot = tmp_path / "nogit" / "slot"
    slot.mkdir(parents=True)
    assert live_pointer_write_path(slot) == slot / "LIVE"
    _make_generation(slot, "A")
    _make_generation(slot, "B")
    infos = {gid: slot_swap.verify_generation(slot, gid, REQUIRED) for gid in ("A", "B")}
    (slot / "LIVE.local").write_text("A\n", encoding="utf-8")
    slot_swap.initialize_slot(slot, required_files=REQUIRED, clock=lambda: TS)
    before = (slot / RECORD_NAME).read_text(encoding="utf-8")
    env = SimpleNamespace(slot=slot, infos=infos)
    rec = Recorder()
    with pytest.raises(slot_swap.UnexpectedPointerError):
        _swap(env, rec)
    assert active_generation_id(slot) == "A"
    assert (slot / RECORD_NAME).read_text(encoding="utf-8") == before
    assert rec.calls == []


def test_manual_rollback_and_promoted_state_usability(tmp_path):
    slot_swap = _ss()
    env = _setup(tmp_path)
    _swap(env, Recorder())
    rec = Recorder()
    result = _rollback(env, rec)
    assert result["stage"] == "rolled_back"
    assert active_generation_id(env.slot) == "A"
    record = _record(env)
    assert record["stage"] == "rolled_back"
    assert record["usage_blocked"] is False
    assert env.infos["B"]["content_checksum"] in record["rolled_back_checksums"]
    assert rec.stages()[-2:] == ["rolling_back", "rolled_back"]
    assert slot_swap.serving_usability(env.slot, required_files=REQUIRED)["usable"] is True
    usage = slot_swap.serving_usability(env.slot, required_files=REQUIRED)
    assert usage["generation"] == "A"


def test_empty_and_invalid_required_files_rejected(tmp_path):
    slot_swap = _ss()
    env = _setup(tmp_path)
    rec = Recorder()
    for required in ((), ["../model.bin"], ["a/b"], ["a\\b"]):
        with pytest.raises(slot_swap.SlotSwapError):
            slot_swap.verify_generation(env.slot, "A", required)
        with pytest.raises(slot_swap.SlotSwapError):
            slot_swap.initialize_slot(env.slot, required_files=required, clock=lambda: TS)
        with pytest.raises(slot_swap.SlotSwapError):
            _swap(env, rec, required=required)
        with pytest.raises(slot_swap.SlotSwapError):
            _resume(env, rec, required=required)
        with pytest.raises(slot_swap.SlotSwapError):
            _rollback(env, rec, required=required)
        with pytest.raises(slot_swap.SlotSwapError):
            slot_swap.serving_usability(env.slot, required_files=required)
    assert rec.calls == []


def test_required_file_missing_from_manifest_rejected(tmp_path):
    slot_swap = _ss()
    env = _setup(tmp_path)
    missing_dir = env.slot / "generations" / "M"
    missing_dir.mkdir(parents=True)
    (missing_dir / "model.bin").write_bytes(b"M-point")
    (missing_dir / "metadata.json").write_text(
        json.dumps({"name": MODEL_NAME, "version": "M", "model_file": "model.bin"}),
        encoding="utf-8",
    )
    write_manifest(missing_dir)
    with pytest.raises(slot_swap.GenerationVerificationError):
        slot_swap.verify_generation(env.slot, "M", REQUIRED)
    evidence = _evidence(env, "A", "M", challenger_checksum="0" * 64)
    with pytest.raises(slot_swap.EvidenceError):
        _swap(env, Recorder(), evidence=evidence)
    assert active_generation_id(env.slot) == "A"
    assert _record(env)["stage"] == "idle"


def test_extra_file_not_in_manifest_rejected(tmp_path):
    slot_swap = _ss()
    env = _setup(tmp_path)
    (env.dirs["B"] / "rogue.bin").write_bytes(b"rogue")
    with pytest.raises(slot_swap.GenerationVerificationError):
        slot_swap.verify_generation(env.slot, "B", REQUIRED)
    with pytest.raises(slot_swap.EvidenceError):
        _swap(env, Recorder())
    assert active_generation_id(env.slot) == "A"


# ---------------------------------------------------------------- 감사와 복구


def test_start_audit_failure_aborts_without_pointer_change(tmp_path):
    slot_swap = _ss()
    env = _setup(tmp_path)
    failing = Recorder(fail_from=1)
    with pytest.raises(slot_swap.AuditRecordingError):
        _swap(env, failing)
    record = _record(env)
    assert record["stage"] == "aborted"
    assert record["attempt"] == 1
    assert record["audit_pending"]
    assert active_generation_id(env.slot) == "A"
    with pytest.raises(slot_swap.SlotSwapError):
        _swap(env, Recorder())
    rec = Recorder()
    result = _resume(env, rec)
    assert result["stage"] == "aborted"
    assert _record(env)["audit_pending"] == []
    assert rec.stages() == ["intent", "aborted"]
    result = _swap(env, rec)
    assert result["stage"] == "promoted"
    assert _record(env)["attempt"] == 2
    attempt_two_events = [e for e in rec.events if e["attempt"] == 2]
    assert [e["stage"] for e in attempt_two_events] == ["intent", "published", "promoted"]


def test_published_audit_failure_resumes_same_attempt(tmp_path):
    slot_swap = _ss()
    env = _setup(tmp_path)
    rec = Recorder(fail_on_call=2)
    with pytest.raises(slot_swap.AuditRecordingError):
        _swap(env, rec)
    record = _record(env)
    assert record["stage"] == "promoted"
    assert active_generation_id(env.slot) == "B"
    assert [e["stage"] for e in record["audit_pending"]] == ["published", "promoted"]
    usage = slot_swap.serving_usability(env.slot, required_files=REQUIRED)
    assert usage["usable"] is True
    before = (env.slot / RECORD_NAME).read_text(encoding="utf-8")
    with pytest.raises(slot_swap.SlotSwapError):
        _swap(env, Recorder())
    assert active_generation_id(env.slot) == "B"
    assert (env.slot / RECORD_NAME).read_text(encoding="utf-8") == before
    result = _resume(env, rec)
    assert result["stage"] == "promoted"
    assert _record(env)["attempt"] == 1
    assert _record(env)["audit_pending"] == []
    assert rec.stages() == ["intent", "published", "promoted"]
    assert len({e["audit_key"] for e in rec.events}) == 3


@pytest.mark.parametrize("variant", ["other", "previous", "raises"])
def test_load_check_failures_roll_back_to_previous(tmp_path, variant):
    slot_swap = _ss()
    env = _setup(tmp_path / variant, gens=("A", "B", "C"))

    def load(slot: Path, model_name: str) -> str:
        del model_name
        current = active_generation_id(slot)
        if current == "B":
            if variant == "raises":
                raise RuntimeError("load failed")
            return "C" if variant == "other" else "A"
        return current

    rec = Recorder()
    result = _swap(env, rec, load=load)
    assert result["stage"] == "rolled_back"
    record = _record(env)
    assert record["stage"] == "rolled_back"
    assert active_generation_id(env.slot) == "A"
    assert env.infos["B"]["content_checksum"] in record["rolled_back_checksums"]
    assert rec.stages()[-2:] == ["rolling_back", "rolled_back"]
    assert slot_swap.serving_usability(env.slot, required_files=REQUIRED)["usable"] is True


def test_rollback_failed_then_recovery_after_cause_removed(tmp_path):
    slot_swap = _ss()
    env = _setup(tmp_path)
    _swap(env, Recorder())
    original = (env.dirs["A"] / "model.bin").read_bytes()
    (env.dirs["A"] / "model.bin").write_bytes(b"corrupt")
    with pytest.raises(slot_swap.RollbackFailedError):
        _rollback(env, Recorder())
    record = _record(env)
    assert record["stage"] == "rollback_failed"
    assert record["usage_blocked"] is True
    assert active_generation_id(env.slot) == "B"
    usage = slot_swap.serving_usability(env.slot, required_files=REQUIRED)
    assert usage["usable"] is False
    assert usage["reason"] == "rollback_failed"
    (env.dirs["A"] / "model.bin").write_bytes(original)
    rec = Recorder()
    result = _resume(env, rec)
    assert result["stage"] == "rolled_back"
    record = _record(env)
    assert record["usage_blocked"] is False
    assert active_generation_id(env.slot) == "A"
    assert rec.stages()[-2:] == ["rolling_back", "rolled_back"]
    assert slot_swap.serving_usability(env.slot, required_files=REQUIRED)["usable"] is True
    calls_after = rec.call_count
    again = _resume(env, rec)
    assert again["stage"] == "rolled_back"
    assert rec.call_count == calls_after


def test_rollback_pointer_guard_refuses_external_pointer(tmp_path):
    slot_swap = _ss()
    env = _setup(tmp_path, gens=("A", "B", "C"))
    _swap(env, Recorder())
    original = (env.dirs["A"] / "model.bin").read_bytes()
    (env.dirs["A"] / "model.bin").write_bytes(b"corrupt")
    with pytest.raises(slot_swap.RollbackFailedError):
        _rollback(env, Recorder())
    assert _record(env)["stage"] == "rollback_failed"
    (env.dirs["A"] / "model.bin").write_bytes(original)
    publish_live(env.slot, "C")
    assert active_generation_id(env.slot) == "C"
    with pytest.raises(slot_swap.UnexpectedPointerError):
        _resume(env, Recorder())
    assert active_generation_id(env.slot) == "C"
    assert _record(env)["stage"] == "rollback_failed"
    assert _record(env)["usage_blocked"] is True


def test_rolled_back_candidate_rejected_but_previous_with_history_allowed(tmp_path):
    slot_swap = _ss()
    env = _setup(tmp_path, gens=("A", "B", "C"))
    _swap(env, Recorder())
    _rollback(env, Recorder())
    before = (env.slot / RECORD_NAME).read_text(encoding="utf-8")
    fresh = _evidence(env, "A", "B", sample_hash="b" * 64)
    with pytest.raises(slot_swap.EvidenceError):
        _swap(env, Recorder(), evidence=fresh)
    assert active_generation_id(env.slot) == "A"
    assert (env.slot / RECORD_NAME).read_text(encoding="utf-8") == before
    publish_live(env.slot, "B")
    with pytest.raises(slot_swap.EvidenceError):
        _swap(env, Recorder(), evidence=_evidence(env, "B", "C"))
    assert active_generation_id(env.slot) == "B"
    assert (env.slot / RECORD_NAME).read_text(encoding="utf-8") == before
    publish_live(env.slot, "A")
    rec = Recorder()
    result = _swap(env, rec, evidence=_evidence(env, "A", "C"))
    assert result["stage"] == "promoted"
    assert active_generation_id(env.slot) == "C"
    assert env.infos["B"]["content_checksum"] in _record(env)["rolled_back_checksums"]


def test_resume_intent_with_pointer_at_candidate_rolls_back(tmp_path, monkeypatch):
    slot_swap = _ss()
    env = _setup(tmp_path)
    probe = Probe()
    _install_probe(monkeypatch, probe)
    rec = Recorder()
    probe.begin(crash_label="pointer_after")
    with pytest.raises(_Crash):
        _swap_with_probe(env, rec, probe)
    probe.active = False
    assert _record(env)["stage"] == "intent"
    assert active_generation_id(env.slot) == "B"
    before = (env.slot / RECORD_NAME).read_text(encoding="utf-8")
    with pytest.raises(slot_swap.SlotSwapError):
        _swap(env, Recorder())
    assert active_generation_id(env.slot) == "B"
    assert (env.slot / RECORD_NAME).read_text(encoding="utf-8") == before
    result = _resume(env, rec)
    assert result["stage"] == "rolled_back"
    assert active_generation_id(env.slot) == "A"
    assert _record(env)["stage"] == "rolled_back"


# ---------------------------------------------------------------- 손상·누락·읽기 실패


def _break_record(env: SimpleNamespace, mode: str) -> None:
    path = env.slot / RECORD_NAME
    if mode == "missing":
        path.unlink()
    elif mode == "changed":
        record = json.loads(path.read_text(encoding="utf-8"))
        record["attempt"] = int(record["attempt"]) + 3
        path.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    else:
        path.unlink()
        path.mkdir()


def _break_generation(
    gen_dir: Path, resource: str, mode: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    slot_swap = _ss()
    manifest_path = gen_dir / MANIFEST_FILENAME
    if resource == "manifest":
        if mode == "missing":
            manifest_path.unlink()
        elif mode == "changed":
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            manifest["files"]["model.bin"]["sha256"] = "0" * 64
            manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        else:
            orig = slot_swap.load_manifest

            def broken(target: Path, *args: Any, **kwargs: Any) -> Any:
                if Path(target) == gen_dir:
                    raise ModelIntegrityError("manifest unreadable")
                return orig(target, *args, **kwargs)

            monkeypatch.setattr(slot_swap, "load_manifest", broken)
        return
    if resource == "signature":
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if mode == "missing":
            manifest.pop("signature", None)
        elif mode == "changed":
            manifest["signature"]["value"] = "0" * 64
        else:
            manifest["signature"] = ["unreadable"]
        manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        return
    target = gen_dir / resource
    if mode == "missing":
        target.unlink()
    elif mode == "changed":
        target.write_bytes(b"tampered-bytes")
    else:
        orig_hash = slot_swap.sha256_file

        def broken_hash(path: Path, *args: Any, **kwargs: Any) -> str:
            if Path(path).parent == gen_dir and Path(path).name == resource:
                raise PermissionError("unreadable")
            return orig_hash(path, *args, **kwargs)

        monkeypatch.setattr(slot_swap, "sha256_file", broken_hash)


@pytest.mark.parametrize(
    ("resource", "gen_resource"),
    [
        ("model.bin", True),
        ("model_q05.bin", True),
        ("metadata.json", True),
        ("manifest", True),
        ("signature", True),
        ("record", False),
    ],
)
@pytest.mark.parametrize("mode", ["missing", "changed", "unreadable"])
@pytest.mark.parametrize("operation", ["swap", "resume", "rollback"])
def test_missing_changed_unreadable_resources_prevent_success(
    tmp_path, monkeypatch, resource: str, gen_resource: bool, mode: str, operation: str
):
    slot_swap = _ss()
    env = _setup(tmp_path / f"{operation}_{resource}_{mode}")
    target_gid = "A"
    if operation == "resume":
        _prepare_published(env)
        target_gid = "B"
    elif operation == "rollback":
        _swap(env, Recorder())
        target_gid = "A"
    else:
        target_gid = "B"
    manifest_path = env.dirs[target_gid] / MANIFEST_FILENAME
    manifest_before = manifest_path.read_bytes() if gen_resource else b""
    if gen_resource:
        _break_generation(env.dirs[target_gid], resource, mode, monkeypatch)
    else:
        _break_record(env, mode)
        record_path = env.slot / RECORD_NAME
        raw_after = record_path.read_text(encoding="utf-8") if mode == "changed" else ""
    rec = Recorder()
    if operation == "swap":
        if resource == "record":
            exc_type = (
                slot_swap.RecordMissingError if mode == "missing" else slot_swap.SwapRecordError
            )
            with pytest.raises(exc_type):
                _swap(env, rec)
        else:
            with pytest.raises(slot_swap.EvidenceError):
                _swap(env, rec)
        assert active_generation_id(env.slot) == "A"
        if resource != "record":
            assert _record(env)["stage"] == "idle"
            assert rec.calls == []
        elif mode == "changed":
            assert (env.slot / RECORD_NAME).read_text(encoding="utf-8") == raw_after
        elif mode == "unreadable":
            assert (env.slot / RECORD_NAME).is_dir()
        if gen_resource and resource in {"model.bin", "model_q05.bin", "metadata.json"}:
            assert manifest_path.read_bytes() == manifest_before
    elif operation == "resume":
        if resource == "record":
            exc_type = (
                slot_swap.RecordMissingError if mode == "missing" else slot_swap.SwapRecordError
            )
            with pytest.raises(exc_type):
                _resume(env, rec)
            assert active_generation_id(env.slot) == "B"
        else:
            result = _resume(env, rec)
            assert result["stage"] == "rolled_back"
            assert active_generation_id(env.slot) == "A"
            assert _record(env)["stage"] == "rolled_back"
        if resource == "record" and mode == "changed":
            assert (env.slot / RECORD_NAME).read_text(encoding="utf-8") == raw_after
        if gen_resource and resource in {"model.bin", "model_q05.bin", "metadata.json"}:
            assert manifest_path.read_bytes() == manifest_before
    else:
        if resource == "record":
            exc_type = (
                slot_swap.RecordMissingError if mode == "missing" else slot_swap.SwapRecordError
            )
            with pytest.raises(exc_type):
                _rollback(env, rec)
            assert active_generation_id(env.slot) == "B"
        else:
            with pytest.raises(slot_swap.RollbackFailedError):
                _rollback(env, rec)
            record = _record(env)
            assert record["stage"] == "rollback_failed"
            assert record["usage_blocked"] is True
            assert active_generation_id(env.slot) == "B"
            assert slot_swap.serving_usability(env.slot, required_files=REQUIRED)["usable"] is False
        if resource == "record" and mode == "changed":
            assert (env.slot / RECORD_NAME).read_text(encoding="utf-8") == raw_after
        if gen_resource and resource in {"model.bin", "model_q05.bin", "metadata.json"}:
            assert manifest_path.read_bytes() == manifest_before


@pytest.mark.parametrize("layout", ["local_only", "live_only", "both"])
@pytest.mark.parametrize("resource", ["model.bin", "model_q05.bin", "metadata.json", "manifest"])
@pytest.mark.parametrize("mode", ["missing", "changed", "unreadable"])
@pytest.mark.parametrize("operation", ["resume", "rollback"])
def test_corrupted_candidate_rolls_back_in_all_pointer_layouts(
    tmp_path, monkeypatch, layout: str, resource: str, mode: str, operation: str
):
    slot_swap = _ss()
    env = _setup_pointer_layout(tmp_path / f"{layout}_{operation}_{resource}_{mode}", layout)
    if operation == "resume":
        _prepare_published(env)
    else:
        _swap(env, Recorder())
    assert active_generation_id(env.slot) == "B"
    _break_generation(env.dirs["B"], resource, mode, monkeypatch)
    rec = Recorder()
    result = _resume(env, rec) if operation == "resume" else _rollback(env, rec)
    assert result["stage"] == "rolled_back"
    record = _record(env)
    assert record["stage"] == "rolled_back"
    assert active_generation_id(env.slot) == "A"
    assert slot_swap.serving_usability(env.slot, required_files=REQUIRED)["usable"] is True


def test_candidate_metadata_vanishing_after_publish_rolls_back(tmp_path, monkeypatch):
    slot_swap = _ss()
    env = _setup(tmp_path)
    original_publish = slot_swap.publish_live

    def publish_then_break(slot: Path, generation: str) -> None:
        original_publish(slot, generation)
        if generation == "B":
            (env.dirs["B"] / "metadata.json").unlink()

    monkeypatch.setattr(slot_swap, "publish_live", publish_then_break)
    result = _swap(env, Recorder())
    assert result["stage"] == "rolled_back"
    record = _record(env)
    assert record["stage"] == "rolled_back"
    assert active_generation_id(env.slot) == "A"
    assert env.infos["B"]["content_checksum"] in record["rolled_back_checksums"]
    assert slot_swap.serving_usability(env.slot, required_files=REQUIRED)["usable"] is True


@pytest.mark.parametrize("operation", ["resume", "rollback"])
def test_published_stage_with_pointer_at_previous_finishes_rollback(
    tmp_path, monkeypatch, operation: str
):
    slot_swap = _ss()
    env = _setup(tmp_path / operation)
    probe = Probe()
    _install_probe(monkeypatch, probe)
    rec = Recorder()
    probe.begin(crash_label="load")
    with pytest.raises(_Crash):
        _swap_with_probe(env, rec, probe)
    probe.active = False
    assert _record(env)["stage"] == "published"
    assert active_generation_id(env.slot) == "B"
    publish_live(env.slot, "A")
    assert active_generation_id(env.slot) == "A"
    result = _resume(env, rec) if operation == "resume" else _rollback(env, rec)
    assert result["stage"] == "rolled_back"
    record = _record(env)
    assert record["stage"] == "rolled_back"
    assert active_generation_id(env.slot) == "A"
    assert env.infos["B"]["content_checksum"] not in record["rolled_back_checksums"]
    assert slot_swap.serving_usability(env.slot, required_files=REQUIRED)["usable"] is True


def test_swap_start_rejects_when_written_pointer_differs_from_resolved(tmp_path):
    slot_swap = _ss()
    env = _setup(tmp_path, gens=("A", "B", "C"), git_marker=True)
    (env.slot / "LIVE").write_text("A\n", encoding="utf-8")
    (env.slot / "LIVE.local").write_text("B\n", encoding="utf-8")
    (env.dirs["B"] / "metadata.json").unlink()
    assert active_generation_id(env.slot) == "A"
    with pytest.raises(slot_swap.EvidenceError):
        _swap(env, Recorder(), evidence=_evidence(env, "A", "C"))
    assert _record(env)["stage"] == "idle"
    assert (env.slot / "LIVE.local").read_text(encoding="utf-8") == "B\n"
    assert active_generation_id(env.slot) == "A"


def test_record_missing_and_corrupt_distinguished(tmp_path):
    slot_swap = _ss()
    env = _setup(tmp_path)
    record_path = env.slot / RECORD_NAME
    raw = record_path.read_text(encoding="utf-8")
    record_path.write_text(raw.replace('"stage": "idle"', '"stage": "bogus"'), encoding="utf-8")
    assert slot_swap.serving_usability(env.slot, required_files=REQUIRED) == {
        "usable": False,
        "reason": "record_invalid",
        "generation": "A",
    }
    with pytest.raises(slot_swap.SwapRecordError):
        _swap(env, Recorder())
    record_path.write_text("{not-json", encoding="utf-8")
    assert slot_swap.serving_usability(env.slot, required_files=REQUIRED) == {
        "usable": False,
        "reason": "record_invalid",
        "generation": "A",
    }
    for action in (
        lambda: _swap(env, Recorder()),
        lambda: _resume(env, Recorder()),
        lambda: _rollback(env, Recorder()),
    ):
        with pytest.raises(slot_swap.SwapRecordError):
            action()
        assert record_path.read_text(encoding="utf-8") == "{not-json"
    assert active_generation_id(env.slot) == "A"
    record_path.unlink()
    usage = slot_swap.serving_usability(env.slot, required_files=REQUIRED)
    assert usage == {"usable": False, "reason": "record_missing", "generation": "A"}
    with pytest.raises(slot_swap.RecordMissingError):
        _swap(env, Recorder())
    with pytest.raises(slot_swap.RecordMissingError):
        _resume(env, Recorder())
    with pytest.raises(slot_swap.RecordMissingError):
        _rollback(env, Recorder())
    assert active_generation_id(env.slot) == "A"


@pytest.mark.parametrize(
    "mutator",
    [
        lambda r: r.update({"extra": 1}),
        lambda r: r.pop("updated_at"),
        lambda r: r.update({"stage": "bogus"}),
        lambda r: r.update({"attempt": -1}),
        lambda r: r.update({"attempt": "1"}),
        lambda r: r.update({"audit_seq": -1}),
        lambda r: r.update({"usage_blocked": 1}),
        lambda r: r.update({"usage_blocked": not r["usage_blocked"]}),
        lambda r: r.update({"updated_at": ""}),
        lambda r: r.update({"previous_generation": "../A"}),
        lambda r: r.update({"previous_generation": 123}),
        lambda r: r.update({"rolled_back_checksums": 5}),
        lambda r: r.update({"previous_checksum": "xyz"}),
        lambda r: r.update({"candidate_generation": "B/../C"}),
        lambda r: r.update({"candidate_generation": r["previous_generation"]}),
        lambda r: r.update({"candidate_checksum": "0" * 63}),
        lambda r: r.update({"evidence_hash": "nothex"}),
        lambda r: r.update({"rolled_back_checksums": ["0" * 63]}),
        lambda r: r.update({"rolled_back_checksums": [r["candidate_checksum"]] * 2}),
        lambda r: r.update({"audit_pending": {}}),
        lambda r: r.update({"record_hash": "0" * 64}),
    ],
)
def test_record_field_validation_rejects_tampering(tmp_path, mutator):
    slot_swap = _ss()
    env = _setup(tmp_path)
    _swap(env, Recorder())
    raw = json.loads((env.slot / RECORD_NAME).read_text(encoding="utf-8"))
    mutator(raw)
    if "record_hash" not in raw or raw["record_hash"] != "0" * 64:
        _reseal(raw)
    _write_raw_record(env, raw)
    before = (env.slot / RECORD_NAME).read_text(encoding="utf-8")
    with pytest.raises(slot_swap.SwapRecordError):
        _resume(env, Recorder())
    assert (env.slot / RECORD_NAME).read_text(encoding="utf-8") == before
    assert active_generation_id(env.slot) == "B"


@pytest.mark.parametrize(
    "mutator",
    [
        lambda e, r: e.update({"seq": 99}),
        lambda e, r: e.update({"audit_key": "wrong-key"}),
        lambda e, r: e.update({"model_name": ""}),
        lambda e, r: e.update({"stage": "idle"}),
        lambda e, r: e.update({"candidate_checksum": "0" * 64}),
        lambda e, r: e.update({"attempt": 99}),
        lambda e, r: e.update({"seq": 1, "stage": "published"}),
    ],
)
def test_pending_event_validation_rejects_tampering(tmp_path, mutator):
    slot_swap = _ss()
    env = _setup(tmp_path)
    _prepare_published(env)
    raw = json.loads((env.slot / RECORD_NAME).read_text(encoding="utf-8"))
    assert raw["audit_pending"]
    mutator(raw["audit_pending"][0], raw)
    _reseal(raw)
    _write_raw_record(env, raw)
    rec = Recorder()
    with pytest.raises(slot_swap.SwapRecordError):
        _resume(env, rec)
    assert rec.calls == []
    assert active_generation_id(env.slot) == "B"


def test_verify_failure_after_pointer_never_promotes_on_retry(tmp_path):
    slot_swap = _ss()
    env = _setup(tmp_path)
    rec = Recorder(fail_on_call=2)
    with pytest.raises(slot_swap.AuditRecordingError):
        _swap(env, rec)
    corrupt = b"corrupt-b"
    (env.dirs["B"] / "model.bin").write_bytes(corrupt)
    result = _resume(env, rec)
    assert result["stage"] == "rolled_back"
    assert active_generation_id(env.slot) == "A"
    assert env.infos["B"]["content_checksum"] in _record(env)["rolled_back_checksums"]
    (env.dirs["B"] / "model.bin").write_bytes(b"B-point")
    result = _resume(env, rec)
    assert result["stage"] == "rolled_back"
    assert active_generation_id(env.slot) == "A"
    assert slot_swap.serving_usability(env.slot, required_files=REQUIRED)["usable"] is True


def test_pointer_mismatch_and_corrupted_serving_generation(tmp_path):
    slot_swap = _ss()
    env = _setup(tmp_path)
    _swap(env, Recorder())
    publish_live(env.slot, "A")
    usage = slot_swap.serving_usability(env.slot, required_files=REQUIRED)
    assert usage["usable"] is False
    assert usage["reason"] == "pointer_mismatch"
    with pytest.raises(slot_swap.UnexpectedPointerError):
        _resume(env, Recorder())
    publish_live(env.slot, "B")
    (env.dirs["B"] / "metadata.json").write_text(
        json.dumps({"name": MODEL_NAME, "version": "B", "model_file": "model.bin", "x": 1}),
        encoding="utf-8",
    )
    usage = slot_swap.serving_usability(env.slot, required_files=REQUIRED)
    assert usage["usable"] is False
    assert usage["reason"].startswith("generation_invalid")
    result = _resume(env, Recorder())
    assert result["stage"] == "rolled_back"
    assert active_generation_id(env.slot) == "A"


# ---------------------------------------------------------------- 중단 지점 전수 시험


class _Crash(BaseException):
    pass


class Probe:
    def __init__(self) -> None:
        self.active = False
        self.crash_at: int | None = None
        self.crash_label: str | None = None
        self.count = 0
        self.labels: list[str] = []

    def reset(self) -> None:
        self.count = 0
        self.labels = []

    def begin(self, crash_at: int | None = None, *, crash_label: str | None = None) -> None:
        self.reset()
        self.crash_at = crash_at
        self.crash_label = crash_label
        self.active = True

    def point(self, label: str) -> None:
        if not self.active:
            return
        self.count += 1
        self.labels.append(label)
        if self.crash_label is not None and label == self.crash_label:
            self.crash_label = None
            raise _Crash(f"{label}#{self.count}")
        if self.crash_at is not None and self.count == self.crash_at:
            raise _Crash(f"{label}#{self.count}")


class _Handle:
    def __init__(self, handle: Any, probe: Probe):
        self._handle = handle
        self._probe = probe

    def write(self, data: str) -> int:
        self._probe.point("write_before")
        written = self._handle.write(data)
        self._probe.point("write_after")
        return written

    def flush(self) -> None:
        self._probe.point("flush_before")
        self._handle.flush()
        self._probe.point("flush_after")

    def __enter__(self) -> _Handle:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> Any:
        if exc_type is None:
            self._probe.point("close_before")
        result = self._handle.__exit__(exc_type, exc, tb)
        if exc_type is None:
            self._probe.point("close_after")
        return result

    def __getattr__(self, name: str) -> Any:
        return getattr(self._handle, name)


def _install_probe(monkeypatch: pytest.MonkeyPatch, probe: Probe) -> None:
    slot_swap = _ss()
    orig_open = Path.open
    orig_fsync = os.fsync
    orig_replace = os.replace
    orig_publish = slot_swap.publish_live
    orig_verify = slot_swap.verify_generation
    orig_active = slot_swap.active_generation_id
    orig_pointer_path = slot_swap.live_pointer_write_path
    orig_written = slot_swap._written_pointer_name

    def patched_open(self: Path, *args: Any, **kwargs: Any) -> Any:
        mode = str(args[0] if args else kwargs.get("mode", "r"))
        handle = orig_open(self, *args, **kwargs)
        if probe.active and any(flag in mode for flag in "wax+"):
            try:
                probe.point("file_open")
            except BaseException:
                handle.close()
                raise
            return _Handle(handle, probe)
        return handle

    def patched_fsync(fd: int) -> None:
        if probe.active:
            probe.point("fsync_before")
        orig_fsync(fd)
        if probe.active:
            probe.point("fsync_after")

    def patched_replace(src: Any, dst: Any) -> None:
        if probe.active:
            probe.point("replace_before")
        orig_replace(src, dst)
        if probe.active:
            probe.point("replace_after")

    def patched_publish(slot: Any, generation: str) -> None:
        if probe.active:
            probe.point("pointer_before")
        orig_publish(slot, generation)
        if probe.active:
            probe.point("pointer_after")

    def patched_verify(*args: Any, **kwargs: Any) -> Any:
        if probe.active:
            probe.point("verify")
        return orig_verify(*args, **kwargs)

    def patched_active(slot: Any) -> str:
        if probe.active:
            probe.point("active_generation_id")
        return orig_active(slot)

    def patched_pointer_path(slot: Any) -> Any:
        if probe.active:
            probe.point("live_pointer_write_path")
        return orig_pointer_path(slot)

    def patched_written(slot: Any) -> str:
        if probe.active:
            probe.point("written_pointer")
        return orig_written(slot)

    monkeypatch.setattr(Path, "open", patched_open)
    monkeypatch.setattr(slot_swap.os, "fsync", patched_fsync)
    monkeypatch.setattr(slot_swap.os, "replace", patched_replace)
    monkeypatch.setattr(slot_swap, "publish_live", patched_publish)
    monkeypatch.setattr(slot_swap, "verify_generation", patched_verify)
    monkeypatch.setattr(slot_swap, "active_generation_id", patched_active)
    monkeypatch.setattr(slot_swap, "live_pointer_write_path", patched_pointer_path)
    monkeypatch.setattr(slot_swap, "_written_pointer_name", patched_written)


def _swap_with_probe(
    env: SimpleNamespace,
    recorder: Recorder,
    probe: Probe,
    *,
    fail_load: bool = False,
    corrupt_candidate: bool = False,
) -> dict[str, Any]:
    slot_swap = _ss()

    def load(slot: Path, model_name: str) -> str:
        del model_name
        probe.point("load")
        current = active_generation_id(slot)
        if fail_load and current == "B":
            return "A"
        if corrupt_candidate and current == "B":
            with suppress(OSError):
                (slot / "generations" / "B" / "metadata.json").unlink()
        return current

    def audit(event: dict[str, Any]) -> None:
        recorder(event)
        probe.point("audit")

    def clock() -> str:
        probe.point("clock")
        return TS

    return slot_swap.swap_generation(
        env.slot,
        model_name=MODEL_NAME,
        evidence=_evidence(env),
        required_files=REQUIRED,
        load_check=load,
        record_audit=audit,
        clock=clock,
    )


def _resume_with_probe(
    env: SimpleNamespace, recorder: Recorder, probe: Probe, *, fail_load: bool = False
) -> dict[str, Any]:
    slot_swap = _ss()

    def load(slot: Path, model_name: str) -> str:
        del model_name
        probe.point("load")
        current = active_generation_id(slot)
        if fail_load and current == "B":
            raise RuntimeError("load failed")
        return current

    def audit(event: dict[str, Any]) -> None:
        recorder(event)
        probe.point("audit")

    def clock() -> str:
        probe.point("clock")
        return TS

    return slot_swap.resume_swap(
        env.slot,
        model_name=MODEL_NAME,
        required_files=REQUIRED,
        load_check=load,
        record_audit=audit,
        clock=clock,
    )


def _assert_terminal_consistent(
    env: SimpleNamespace, recorder: Recorder, allowed: set[str]
) -> None:
    slot_swap = _ss()
    record = _record(env)
    assert record["stage"] in allowed
    pointer = active_generation_id(env.slot)
    if record["stage"] == "promoted":
        assert pointer == record["candidate_generation"]
    elif record["stage"] != "idle":
        assert pointer == record["previous_generation"]
    else:
        assert pointer == record["previous_generation"]
    assert record["audit_pending"] == []
    keys = [event["audit_key"] for event in recorder.events]
    assert len(keys) == len(set(keys))
    if record["stage"] == "idle":
        assert recorder.events == []
    else:
        assert recorder.events
        assert recorder.events[-1]["stage"] == record["stage"]
        assert recorder.events[-1]["attempt"] == record["attempt"]
    usage = slot_swap.serving_usability(env.slot, required_files=REQUIRED)
    assert usage["usable"] is True
    assert usage["generation"] == pointer


def test_crash_at_every_interruption_point_success_scenario(tmp_path, monkeypatch):
    probe = Probe()
    _install_probe(monkeypatch, probe)
    baseline_env = _setup(tmp_path / "baseline")
    baseline_rec = Recorder()
    probe.begin()
    _swap_with_probe(baseline_env, baseline_rec, probe)
    total = probe.count
    probe.active = False
    assert total > 10
    saw_duplicate = False
    for index in range(1, total + 1):
        env = _setup(tmp_path / f"case{index}")
        rec = Recorder()
        probe.begin(index)
        with pytest.raises(_Crash):
            _swap_with_probe(env, rec, probe)
        probe.active = False
        before = _record(env)["stage"]
        _resume_with_probe(env, rec, probe)
        first = (
            _record(env)["stage"],
            active_generation_id(env.slot),
            rec.call_count,
            (env.slot / RECORD_NAME).read_text(encoding="utf-8"),
        )
        _resume_with_probe(env, rec, probe)
        second = (
            _record(env)["stage"],
            active_generation_id(env.slot),
            rec.call_count,
            (env.slot / RECORD_NAME).read_text(encoding="utf-8"),
        )
        assert first == second
        if before != "promoted":
            assert _record(env)["stage"] != "promoted"
        _assert_terminal_consistent(env, rec, {"promoted", "aborted", "rolled_back", "idle"})
        if rec.duplicate_calls > 0:
            saw_duplicate = True
    assert saw_duplicate


def test_crash_at_every_interruption_point_rollback_scenario(tmp_path, monkeypatch):
    probe = Probe()
    _install_probe(monkeypatch, probe)
    baseline_env = _setup(tmp_path / "baseline")
    baseline_rec = Recorder()
    probe.begin()
    result = _swap_with_probe(baseline_env, baseline_rec, probe, fail_load=True)
    assert result["stage"] == "rolled_back"
    total = probe.count
    probe.active = False
    assert total > 10
    for index in range(1, total + 1):
        env = _setup(tmp_path / f"case{index}")
        rec = Recorder()
        probe.begin(index)
        with pytest.raises(_Crash):
            _swap_with_probe(env, rec, probe, fail_load=True)
        probe.active = False
        before = _record(env)["stage"]
        result = _resume_with_probe(env, rec, probe, fail_load=True)
        first = (
            _record(env)["stage"],
            active_generation_id(env.slot),
            rec.call_count,
            (env.slot / RECORD_NAME).read_text(encoding="utf-8"),
        )
        _resume_with_probe(env, rec, probe, fail_load=True)
        second = (
            _record(env)["stage"],
            active_generation_id(env.slot),
            rec.call_count,
            (env.slot / RECORD_NAME).read_text(encoding="utf-8"),
        )
        assert first == second
        if before != "promoted":
            assert _record(env)["stage"] != "promoted"
        assert result["stage"] in {"aborted", "rolled_back", "idle"}
        assert active_generation_id(env.slot) == "A"
        _assert_terminal_consistent(env, rec, {"aborted", "rolled_back", "idle"})


def _rollback_with_probe(
    env: SimpleNamespace,
    recorder: Recorder,
    probe: Probe,
    *,
    fail_load_previous: bool = False,
    fail_verify_after_rolled_back: bool = False,
) -> dict[str, Any]:
    slot_swap = _ss()
    previous = _record(env)["previous_generation"]
    original_verify = slot_swap.verify_generation

    def verify_after_rolled_back(
        slot: Path | str, generation_id: str, required_files: Any
    ) -> dict[str, Any]:
        if fail_verify_after_rolled_back and generation_id == previous:
            current = slot_swap._read_record(Path(slot))
            if current["stage"] == "rolled_back":
                raise slot_swap.GenerationVerificationError("post-rolled-back verify failed")
        return original_verify(slot, generation_id, required_files)

    def load(slot: Path, model_name: str) -> str:
        del model_name
        probe.point("load")
        current = active_generation_id(slot)
        if fail_load_previous and current == "A":
            raise RuntimeError("load failed")
        return current

    def audit(event: dict[str, Any]) -> None:
        recorder(event)
        probe.point("audit")

    def clock() -> str:
        probe.point("clock")
        return TS

    if fail_verify_after_rolled_back:
        slot_swap.verify_generation = verify_after_rolled_back
    try:
        return slot_swap.rollback_to_previous(
            env.slot,
            model_name=MODEL_NAME,
            required_files=REQUIRED,
            load_check=load,
            record_audit=audit,
            clock=clock,
        )
    finally:
        if fail_verify_after_rolled_back:
            slot_swap.verify_generation = original_verify


def test_crash_at_every_interruption_point_manual_rollback_scenario(tmp_path, monkeypatch):
    probe = Probe()
    _install_probe(monkeypatch, probe)
    baseline = _setup(tmp_path / "baseline")
    baseline_rec = Recorder()
    _swap(baseline, baseline_rec)
    probe.begin()
    _rollback_with_probe(baseline, baseline_rec, probe)
    total = probe.count
    probe.active = False
    assert total > 10
    for index in range(1, total + 1):
        env = _setup(tmp_path / f"case{index}")
        rec = Recorder()
        _swap(env, rec)
        probe.begin(index)
        with pytest.raises(_Crash):
            _rollback_with_probe(env, rec, probe)
        probe.active = False
        _resume_with_probe(env, rec, probe)
        first = (_record(env)["stage"], active_generation_id(env.slot), rec.call_count)
        _resume_with_probe(env, rec, probe)
        second = (_record(env)["stage"], active_generation_id(env.slot), rec.call_count)
        assert first == second
        _assert_terminal_consistent(env, rec, {"promoted", "rolled_back"})


# ---------------------------------------------------------------- 잠금과 동시성


def test_slot_lock_translates_only_lock_acquisition_failure(tmp_path):
    slot_swap = _ss()
    slot = tmp_path / "slot"
    with slot_swap.slot_lock(slot):
        with pytest.raises(slot_swap.SlotLockError), slot_swap.slot_lock(slot):
            pass
        with pytest.raises(BlockingIOError, match="inner"):
            raise BlockingIOError("inner")


def test_two_real_processes_concurrent_swap_only_one_changes(tmp_path):
    slot_swap = _ss()
    env = _setup(tmp_path)
    repo_root = Path(__file__).resolve().parents[1]
    gate = tmp_path / "gate"
    script = """
import json
import sys
import time
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from src.ml.slot_swap import swap_generation
slot = Path(sys.argv[2])
evidence = json.loads(sys.argv[3])
gate = Path(sys.argv[4])
while not gate.exists():
    time.sleep(0.01)
def load(s, m):
    time.sleep(0.4)
    return s.joinpath("LIVE.local").read_text(encoding="utf-8").strip()
def audit(event):
    pass
try:
    result = swap_generation(
        slot,
        model_name="servic",
        evidence=evidence,
        required_files=("model.bin", "model_q05.bin", "metadata.json"),
        load_check=load,
        record_audit=audit,
        clock=lambda: "2026-12-28T00:00:00+00:00",
    )
    print(json.dumps(result, ensure_ascii=False))
    sys.exit(0 if result["stage"] == "promoted" else 2)
except Exception as exc:
    print(type(exc).__name__, str(exc))
    sys.exit(1)
"""
    env_vars = dict(os.environ)
    env_vars.update(
        {
            "PYTHONPATH": str(repo_root),
            "ENVIRONMENT": "development",
            "MODEL_MANIFEST_SIGNING_KEY": SIGNING_KEY,
        }
    )
    args = [
        sys.executable,
        "-c",
        script,
        str(repo_root),
        str(env.slot),
        json.dumps(_evidence(env)),
        str(gate),
    ]
    first = subprocess.Popen(  # noqa: S603
        args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env_vars
    )
    second = subprocess.Popen(  # noqa: S603
        args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env_vars
    )
    gate.write_text("go\n", encoding="utf-8")
    out_first, _ = first.communicate(timeout=30)
    out_second, _ = second.communicate(timeout=30)
    codes = sorted([first.returncode, second.returncode])
    assert codes == [0, 1], (out_first, out_second)
    assert active_generation_id(env.slot) == "B"
    record = _record(env)
    assert record["stage"] == "promoted"
    assert record["attempt"] == 1
    loser = out_first if first.returncode else out_second
    assert ("SlotLockError" in loser) or ("EvidenceError" in loser) or ("SlotSwapError" in loser)
    stale = _evidence(env, "A", "B")
    with pytest.raises(slot_swap.EvidenceError):
        _swap(env, Recorder(), evidence=stale)
    assert active_generation_id(env.slot) == "B"


def test_old_delivery_resume_rules_preserved(tmp_path):
    # 기록이 없으면 사용 판단은 record_missing 이고 나머지는 기록 없음 오류다.
    slot_swap = _ss()
    env = _setup(tmp_path)
    (env.slot / RECORD_NAME).unlink()
    usage = slot_swap.serving_usability(env.slot, required_files=REQUIRED)
    assert usage["usable"] is False
    assert usage["reason"] == "record_missing"
    with pytest.raises(slot_swap.RecordMissingError):
        _swap(env, Recorder())
    assert active_generation_id(env.slot) == "A"


# ---------------------------------------------------------------- 규칙 A~D 회귀 시험


def test_audit_outage_after_start_rolls_back_failed_candidate_then_sends_in_order(tmp_path):
    slot_swap = _ss()
    env = _setup(tmp_path)
    audit = Recorder(fail_from=2)

    def bad_load(slot: Path, model_name: str) -> str:
        del model_name
        return "wrong" if active_generation_id(slot) == "B" else active_generation_id(slot)

    with pytest.raises(slot_swap.AuditRecordingError):
        _swap(env, audit, load=bad_load)
    record = _record(env)
    assert active_generation_id(env.slot) == "A"
    assert record["stage"] == "rolled_back"
    assert env.infos["B"]["content_checksum"] in record["rolled_back_checksums"]
    assert [e["stage"] for e in record["audit_pending"]] == [
        "published",
        "rolling_back",
        "rolled_back",
    ]
    assert audit.stages() == ["intent"]

    before = (env.slot / RECORD_NAME).read_text(encoding="utf-8")
    with pytest.raises(slot_swap.AuditRecordingError):
        _resume(env, audit)
    assert active_generation_id(env.slot) == "A"
    assert (env.slot / RECORD_NAME).read_text(encoding="utf-8") == before

    audit.fail_from = None
    result = _resume(env, audit)
    assert result["stage"] == "rolled_back"
    assert _record(env)["audit_pending"] == []
    assert audit.stages() == ["intent", "published", "rolling_back", "rolled_back"]
    assert len({e["audit_key"] for e in audit.events}) == 4

    before = (env.slot / RECORD_NAME).read_text(encoding="utf-8")
    with pytest.raises(slot_swap.SlotSwapError):
        _rollback(env, Recorder())
    assert (env.slot / RECORD_NAME).read_text(encoding="utf-8") == before


def test_promoted_pending_audit_manual_rollback_survives_audit_outage(tmp_path):
    slot_swap = _ss()
    env = _setup(tmp_path, gens=("A", "B", "C"))
    audit = Recorder(fail_on_call=3)
    with pytest.raises(slot_swap.AuditRecordingError):
        _swap(env, audit)
    record = _record(env)
    assert record["stage"] == "promoted"
    assert active_generation_id(env.slot) == "B"
    assert [e["stage"] for e in record["audit_pending"]] == ["promoted"]

    outage = Recorder(fail_from=1)
    with pytest.raises(slot_swap.AuditRecordingError):
        _rollback(env, outage)
    record = _record(env)
    assert active_generation_id(env.slot) == "A"
    assert record["stage"] == "rolled_back"
    assert [e["stage"] for e in record["audit_pending"]] == [
        "promoted",
        "rolling_back",
        "rolled_back",
    ]

    outage.fail_from = None
    audit.fail_from = None
    result = _resume(env, audit)
    assert result["stage"] == "rolled_back"
    assert _record(env)["audit_pending"] == []
    assert audit.stages() == [
        "intent",
        "published",
        "promoted",
        "rolling_back",
        "rolled_back",
    ]


def test_resume_and_rollback_check_pointer_before_pending_audit_send(tmp_path):
    slot_swap = _ss()
    env = _setup(tmp_path, gens=("A", "B", "C"))
    audit = Recorder(fail_on_call=3)
    with pytest.raises(slot_swap.AuditRecordingError):
        _swap(env, audit)
    record = _record(env)
    assert record["stage"] == "promoted"
    assert [e["stage"] for e in record["audit_pending"]] == ["promoted"]
    publish_live(env.slot, "C")
    before = (env.slot / RECORD_NAME).read_text(encoding="utf-8")
    rec = Recorder()
    with pytest.raises(slot_swap.UnexpectedPointerError):
        _resume(env, rec)
    with pytest.raises(slot_swap.UnexpectedPointerError):
        _rollback(env, rec)
    assert rec.calls == []
    assert (env.slot / RECORD_NAME).read_text(encoding="utf-8") == before
    assert _record(env)["stage"] == "promoted"
    assert active_generation_id(env.slot) == "C"


def test_audit_keys_are_unique_across_slots_and_reinitialization(tmp_path):
    slot_swap = _ss()
    shared = Recorder()
    first = _setup(tmp_path / "first")
    second = _setup(tmp_path / "second", gens=("A", "B", "C"))
    _swap(first, shared)
    _swap(second, shared)
    assert shared.duplicate_calls == 0
    assert len(shared.by_key) == 6
    assert len({e["audit_key"] for e in shared.events}) == 6

    (second.slot / RECORD_NAME).unlink()
    slot_swap.initialize_slot(second.slot, required_files=REQUIRED)
    result = _swap(second, shared, evidence=_evidence(second, "B", "C"))
    assert result["stage"] == "promoted"
    assert shared.duplicate_calls == 0
    assert len(shared.by_key) == 9
    assert len({e["audit_key"] for e in shared.events}) == 9


def test_manual_rollback_of_unpublished_intent_aborts_without_history(tmp_path, monkeypatch):
    slot_swap = _ss()
    probe = Probe()
    _install_probe(monkeypatch, probe)
    env = _setup(tmp_path)
    rec = Recorder()
    probe.begin(crash_label="pointer_before")
    with pytest.raises(_Crash):
        _swap_with_probe(env, rec, probe)
    probe.active = False
    record = _record(env)
    assert record["stage"] == "intent"
    assert active_generation_id(env.slot) == "A"
    assert record["rolled_back_checksums"] == []
    assert record["audit_pending"] == []

    result = _rollback(env, rec)
    assert result["stage"] == "aborted"
    assert active_generation_id(env.slot) == "A"
    assert result["rolled_back_checksums"] == []
    assert result["audit_pending"] == []
    assert rec.stages() == ["intent", "aborted"]

    before = (env.slot / RECORD_NAME).read_text(encoding="utf-8")
    with pytest.raises(slot_swap.SlotSwapError):
        _rollback(env, Recorder())
    assert (env.slot / RECORD_NAME).read_text(encoding="utf-8") == before

    retry = _swap(env, Recorder(), evidence=_evidence(env, "A", "B"))
    assert retry["stage"] == "promoted"
    assert active_generation_id(env.slot) == "B"


def test_serving_usability_returns_record_invalid_for_unreadable_record(tmp_path, monkeypatch):
    slot_swap = _ss()
    env = _setup(tmp_path)
    record_path = env.slot / RECORD_NAME
    original_open = Path.open

    def broken_open(self: Path, *args: Any, **kwargs: Any) -> Any:
        if self == record_path:
            raise PermissionError("record unreadable")
        return original_open(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", broken_open)
    assert slot_swap.serving_usability(env.slot, required_files=REQUIRED) == {
        "usable": False,
        "reason": "record_invalid",
        "generation": "A",
    }


_OUTAGE_ORDER = {
    "intent": 0,
    "published": 1,
    "promoted": 2,
    "rolling_back": 3,
    "rolled_back": 4,
    "aborted": 5,
}


def _assert_audit_order(recorder: Recorder) -> None:
    stages = recorder.stages()
    assert len(stages) == len(set(stages))
    assert [(_OUTAGE_ORDER[stage]) for stage in stages] == sorted(
        _OUTAGE_ORDER[stage] for stage in stages
    )


def test_crash_with_audit_outage_after_start_success_scenario(tmp_path, monkeypatch):
    slot_swap = _ss()
    probe = Probe()
    _install_probe(monkeypatch, probe)
    baseline = _setup(tmp_path / "baseline")
    probe.begin()
    _swap_with_probe(baseline, Recorder(), probe)
    total = probe.count
    probe.active = False
    assert total > 10
    for index in range(1, total + 1):
        env = _setup(tmp_path / f"case{index}")
        rec = Recorder(fail_from=2)
        probe.begin(index)
        try:
            _swap_with_probe(env, rec, probe)
        except (_Crash, slot_swap.AuditRecordingError):
            pass
        else:
            raise AssertionError("crash or audit failure expected")
        probe.active = False
        for _ in range(2):
            with suppress(slot_swap.AuditRecordingError):
                _resume_with_probe(env, rec, probe)
        record = _record(env)
        pointer = active_generation_id(env.slot)
        if record["stage"] == "promoted":
            assert pointer == "B"
        else:
            assert pointer == "A"
        rec.fail_from = None
        _resume_with_probe(env, rec, probe)
        assert _record(env)["audit_pending"] == []
        _assert_terminal_consistent(env, rec, {"promoted", "aborted", "rolled_back", "idle"})
        _assert_audit_order(rec)


def test_crash_with_audit_outage_after_start_rollback_scenario(tmp_path, monkeypatch):
    slot_swap = _ss()
    probe = Probe()
    _install_probe(monkeypatch, probe)
    baseline = _setup(tmp_path / "baseline")
    probe.begin()
    assert _swap_with_probe(baseline, Recorder(), probe, fail_load=True)["stage"] == "rolled_back"
    total = probe.count
    probe.active = False
    assert total > 10
    for index in range(1, total + 1):
        env = _setup(tmp_path / f"case{index}")
        rec = Recorder(fail_from=2)
        probe.begin(index)
        try:
            _swap_with_probe(env, rec, probe, fail_load=True)
        except (_Crash, slot_swap.AuditRecordingError):
            pass
        else:
            raise AssertionError("crash or audit failure expected")
        probe.active = False
        for _ in range(2):
            with suppress(slot_swap.AuditRecordingError):
                _resume_with_probe(env, rec, probe, fail_load=True)
        assert active_generation_id(env.slot) == "A"
        rec.fail_from = None
        _resume_with_probe(env, rec, probe, fail_load=True)
        assert _record(env)["audit_pending"] == []
        _assert_terminal_consistent(env, rec, {"aborted", "rolled_back", "idle"})
        _assert_audit_order(rec)


def test_crash_with_audit_outage_after_start_manual_rollback_scenario(tmp_path, monkeypatch):
    slot_swap = _ss()
    probe = Probe()
    _install_probe(monkeypatch, probe)
    baseline = _setup(tmp_path / "baseline")
    _swap(baseline, Recorder())
    probe.begin()
    _rollback_with_probe(baseline, Recorder(), probe)
    total = probe.count
    probe.active = False
    assert total > 10
    for index in range(1, total + 1):
        env = _setup(tmp_path / f"case{index}")
        rec = Recorder(fail_on_call=3)
        with pytest.raises(slot_swap.AuditRecordingError):
            _swap(env, rec)
        assert _record(env)["stage"] == "promoted"
        assert [e["stage"] for e in _record(env)["audit_pending"]] == ["promoted"]
        rec.fail_from = rec.call_count + 1
        probe.begin(index)
        try:
            _rollback_with_probe(env, rec, probe)
        except (_Crash, slot_swap.AuditRecordingError):
            pass
        else:
            raise AssertionError("crash or audit failure expected")
        probe.active = False
        for _ in range(2):
            with suppress(slot_swap.AuditRecordingError):
                _resume_with_probe(env, rec, probe)
        record = _record(env)
        pointer = active_generation_id(env.slot)
        if record["stage"] == "promoted":
            assert pointer == "B"
        else:
            assert pointer == "A"
        rec.fail_from = None
        _resume_with_probe(env, rec, probe)
        assert _record(env)["audit_pending"] == []
        _assert_terminal_consistent(env, rec, {"promoted", "rolled_back"})
        _assert_audit_order(rec)


def _snapshot(env: SimpleNamespace, rec: Recorder) -> tuple[Any, ...]:
    return (
        _record(env)["stage"],
        active_generation_id(env.slot),
        rec.call_count,
        (env.slot / RECORD_NAME).read_text(encoding="utf-8"),
    )


def _resume_with_failing_load(env: SimpleNamespace, rec: Recorder) -> str:
    slot_swap = _ss()

    def failing_load(slot: Path, model_name: str) -> str:
        del slot, model_name
        raise RuntimeError("load unavailable")

    with suppress(slot_swap.RollbackFailedError):
        slot_swap.resume_swap(
            env.slot,
            model_name=MODEL_NAME,
            required_files=REQUIRED,
            load_check=failing_load,
            record_audit=rec,
            clock=lambda: TS,
        )
    return _record(env)["stage"]


def _interrupted_published_env(root: Path, probe: Probe) -> tuple[SimpleNamespace, Recorder]:
    env = _setup(root)
    rec = Recorder()
    probe.begin(crash_label="load")
    with pytest.raises(_Crash):
        _swap_with_probe(env, rec, probe)
    probe.active = False
    assert _record(env)["stage"] == "published"
    assert active_generation_id(env.slot) == "B"
    return env, rec


def _rollback_failed_env(root: Path, probe: Probe) -> tuple[SimpleNamespace, Recorder]:
    slot_swap = _ss()
    env = _setup(root)
    rec = Recorder()
    _swap(env, rec)
    generations = env.slot / "generations"
    backup = env.slot / "A.backup"
    (generations / "A").rename(backup)
    try:
        with pytest.raises(slot_swap.RollbackFailedError):
            _rollback(env, rec)
    finally:
        backup.rename(generations / "A")
    assert _record(env)["stage"] == "rollback_failed"
    assert active_generation_id(env.slot) == "B"
    return env, rec


def test_crash_at_every_interruption_point_corrupt_candidate_scenario(tmp_path, monkeypatch):
    probe = Probe()
    _install_probe(monkeypatch, probe)
    baseline = _setup(tmp_path / "baseline")
    probe.begin()
    result = _swap_with_probe(baseline, Recorder(), probe, corrupt_candidate=True)
    assert result["stage"] == "rolled_back"
    total = probe.count
    probe.active = False
    assert total > 10
    for index in range(1, total + 1):
        env = _setup(tmp_path / f"case{index}")
        rec = Recorder()
        probe.begin(index)
        with pytest.raises(_Crash):
            _swap_with_probe(env, rec, probe, corrupt_candidate=True)
        probe.active = False
        before = _record(env)["stage"]
        _resume_with_probe(env, rec, probe)
        first = _snapshot(env, rec)
        _resume_with_probe(env, rec, probe)
        second = _snapshot(env, rec)
        assert first == second
        if before != "promoted":
            assert _record(env)["stage"] != "promoted"
        assert active_generation_id(env.slot) == "A"
        _assert_terminal_consistent(env, rec, {"rolled_back", "aborted", "idle"})


def test_crash_at_every_interruption_point_resume_itself_scenario(tmp_path, monkeypatch):
    probe = Probe()
    _install_probe(monkeypatch, probe)
    base_env, base_rec = _interrupted_published_env(tmp_path / "baseline", probe)
    probe.begin()
    result = _resume_with_probe(base_env, base_rec, probe)
    assert result["stage"] == "rolled_back"
    total = probe.count
    probe.active = False
    assert total > 10
    for index in range(1, total + 1):
        env, rec = _interrupted_published_env(tmp_path / f"case{index}", probe)
        probe.begin(index)
        with pytest.raises(_Crash):
            _resume_with_probe(env, rec, probe)
        probe.active = False
        before = _record(env)["stage"]
        _resume_with_probe(env, rec, probe)
        first = _snapshot(env, rec)
        _resume_with_probe(env, rec, probe)
        second = _snapshot(env, rec)
        assert first == second
        if before != "promoted":
            assert _record(env)["stage"] != "promoted"
        assert active_generation_id(env.slot) == "A"
        _assert_terminal_consistent(env, rec, {"rolled_back", "aborted"})


def test_crash_at_every_interruption_point_after_rollback_failure_scenario(tmp_path, monkeypatch):
    probe = Probe()
    _install_probe(monkeypatch, probe)
    base_env, base_rec = _rollback_failed_env(tmp_path / "baseline", probe)
    probe.begin()
    result = _resume_with_probe(base_env, base_rec, probe)
    assert result["stage"] == "rolled_back"
    total = probe.count
    probe.active = False
    assert total > 10
    for index in range(1, total + 1):
        env, rec = _rollback_failed_env(tmp_path / f"case{index}", probe)
        probe.begin(index)
        with pytest.raises(_Crash):
            _resume_with_probe(env, rec, probe)
        probe.active = False
        before = _record(env)["stage"]
        _resume_with_probe(env, rec, probe)
        first = _snapshot(env, rec)
        _resume_with_probe(env, rec, probe)
        second = _snapshot(env, rec)
        assert first == second
        if before != "promoted":
            assert _record(env)["stage"] != "promoted"
        assert active_generation_id(env.slot) == "A"
        _assert_terminal_consistent(env, rec, {"rolled_back"})


def test_crash_at_every_interruption_point_resume_load_failure_then_recovery(tmp_path, monkeypatch):
    probe = Probe()
    _install_probe(monkeypatch, probe)
    baseline = _setup(tmp_path / "baseline")
    probe.begin()
    assert _swap_with_probe(baseline, Recorder(), probe, fail_load=True)["stage"] == ("rolled_back")
    total = probe.count
    probe.active = False
    assert total > 10
    for index in range(1, total + 1):
        env = _setup(tmp_path / f"case{index}")
        rec = Recorder()
        probe.begin(index)
        with pytest.raises(_Crash):
            _swap_with_probe(env, rec, probe, fail_load=True)
        probe.active = False
        first_stage = _resume_with_failing_load(env, rec)
        assert first_stage in {"rolled_back", "rollback_failed", "aborted", "idle"}
        _resume_with_probe(env, rec, probe)
        first = _snapshot(env, rec)
        _resume_with_probe(env, rec, probe)
        second = _snapshot(env, rec)
        assert first == second
        assert active_generation_id(env.slot) == "A"
        _assert_terminal_consistent(env, rec, {"rolled_back", "aborted", "idle"})


def test_resume_never_promotes_interrupted_swap_and_keeps_history_clean(tmp_path, monkeypatch):
    probe = Probe()
    _install_probe(monkeypatch, probe)
    env = _setup(tmp_path / "intent")
    rec = Recorder()
    probe.begin(crash_label="pointer_after")
    with pytest.raises(_Crash):
        _swap_with_probe(env, rec, probe)
    probe.active = False
    assert _record(env)["stage"] == "intent"
    assert active_generation_id(env.slot) == "B"
    result = _resume_with_probe(env, rec, probe)
    assert result["stage"] == "rolled_back"
    assert active_generation_id(env.slot) == "A"
    assert env.infos["B"]["content_checksum"] not in _record(env)["rolled_back_checksums"]
    env2, rec2 = _interrupted_published_env(tmp_path / "published", probe)
    result2 = _resume_with_probe(env2, rec2, probe)
    assert result2["stage"] == "rolled_back"
    assert active_generation_id(env2.slot) == "A"
    assert env2.infos["B"]["content_checksum"] not in _record(env2)["rolled_back_checksums"]


def test_rollback_rechecks_previous_after_load_and_after_record(tmp_path, monkeypatch):
    slot_swap = _ss()
    env = _setup(tmp_path / "load")
    rec = Recorder()
    assert _swap(env, rec)["stage"] == "promoted"

    def corrupting_load(slot: Path, model_name: str) -> str:
        del slot, model_name
        with suppress(OSError):
            (env.dirs["A"] / "metadata.json").unlink()
        return "A"

    with pytest.raises(slot_swap.RollbackFailedError):
        _rollback(env, rec, load=corrupting_load)
    assert _record(env)["stage"] == "rollback_failed"

    env2 = _setup(tmp_path / "record")
    rec2 = Recorder()
    assert _swap(env2, rec2)["stage"] == "promoted"
    orig_verify = slot_swap.verify_generation
    calls = {"n": 0}

    def failing_last(*args: Any, **kwargs: Any) -> Any:
        calls["n"] += 1
        if calls["n"] >= 4:
            raise slot_swap.GenerationVerificationError("late failure")
        return orig_verify(*args, **kwargs)

    monkeypatch.setattr(slot_swap, "verify_generation", failing_last)
    with pytest.raises(slot_swap.RollbackFailedError):
        _rollback(env2, rec2)
    assert _record(env2)["stage"] == "rollback_failed"


def test_generation_name_regex_and_directory_entry_match(tmp_path):
    slot_swap = _ss()
    env = _setup(tmp_path / "base")
    for bad in ("B.", " B", "B "):
        _make_generation(env.slot, bad)
        with pytest.raises(slot_swap.GenerationVerificationError):
            slot_swap.verify_generation(env.slot, bad, REQUIRED)
    with pytest.raises(slot_swap.GenerationVerificationError):
        slot_swap.verify_generation(env.slot, "b", REQUIRED)
    with pytest.raises(slot_swap.GenerationVerificationError):
        slot_swap.verify_generation(env.slot, "B\n", REQUIRED)


def test_record_rejects_generation_names_outside_pattern(tmp_path):
    slot_swap = _ss()
    env = _setup(tmp_path)
    _prepare_published(env)
    _resume(env, Recorder())
    base = _record(env)
    assert base["stage"] == "promoted"
    assert base["audit_pending"] == []
    for bad in ("B.", " B", "B ", "B\n", "한글B"):
        record = json.loads(json.dumps(base))
        record["candidate_generation"] = bad
        _reseal(record)
        _write_raw_record(env, record)
        with pytest.raises(slot_swap.SwapRecordError):
            _record(env)


def test_case_only_generation_names_rejected_as_pair(tmp_path, monkeypatch):
    slot_swap = _ss()
    env = _setup(tmp_path)
    accepted = {
        "generation_id": "A",
        "content_checksum": env.infos["A"]["content_checksum"],
        "files": list(REQUIRED),
    }
    monkeypatch.setattr(slot_swap, "verify_generation", lambda *args, **kwargs: accepted)
    evidence = _evidence(
        env,
        prev="A",
        cand="a",
        challenger_checksum=env.infos["A"]["content_checksum"],
    )
    with pytest.raises(slot_swap.EvidenceError):
        _swap(env, Recorder(), evidence=evidence)
    assert _record(env)["stage"] == "idle"


def test_load_check_result_must_be_exact_str(tmp_path):
    slot_swap = _ss()

    class StrSub(str):
        pass

    env = _setup(tmp_path / "swap")

    def subclass_candidate_load(slot: Path, name: str) -> str:
        del name
        current = active_generation_id(slot)
        return StrSub(current) if current == "B" else current

    result = _swap(env, Recorder(), load=subclass_candidate_load)
    assert result["stage"] == "rolled_back"
    assert active_generation_id(env.slot) == "A"
    assert env.infos["B"]["content_checksum"] in _record(env)["rolled_back_checksums"]
    env2 = _setup(tmp_path / "rollback")
    _swap(env2, Recorder())
    with pytest.raises(slot_swap.RollbackFailedError):
        _rollback(env2, Recorder(), load=lambda slot, name: StrSub("A"))
    assert _record(env2)["stage"] == "rollback_failed"


def test_record_rejects_audit_event_stage_and_seq_checks(tmp_path):
    slot_swap = _ss()
    env = _setup(tmp_path / "chain")
    _prepare_published(env)
    record = _record(env)
    assert [event["stage"] for event in record["audit_pending"]] == [
        "published",
        "promoted",
    ]
    record["audit_pending"][0]["stage"] = "promoted"
    _reseal(record)
    _write_raw_record(env, record)
    with pytest.raises(slot_swap.SwapRecordError):
        _record(env)

    env2 = _setup(tmp_path / "gap")
    _prepare_published(env2)
    record2 = _record(env2)
    record2["audit_seq"] = 4
    second = record2["audit_pending"][1]
    second["seq"] = 4
    second["audit_key"] = f"slot-swap:{record2['slot_id']}:{record2['attempt']}:4"
    _reseal(record2)
    _write_raw_record(env2, record2)
    with pytest.raises(slot_swap.SwapRecordError):
        _record(env2)

    env3 = _setup(tmp_path / "last_seq")
    _prepare_published(env3)
    record3 = _record(env3)
    record3["audit_seq"] = 9
    _reseal(record3)
    _write_raw_record(env3, record3)
    with pytest.raises(slot_swap.SwapRecordError):
        _record(env3)


def test_transition_rejects_edges_outside_single_table(tmp_path):
    slot_swap = _ss()
    env = _setup(tmp_path)
    _prepare_published(env)
    record = _record(env)
    before = (env.slot / RECORD_NAME).read_text(encoding="utf-8")
    ctx = slot_swap._Ctx(env.slot, MODEL_NAME, REQUIRED, _default_load, Recorder(), lambda: TS)
    with pytest.raises(slot_swap.SwapRecordError):
        slot_swap._transition(ctx, record, "aborted")
    assert (env.slot / RECORD_NAME).read_text(encoding="utf-8") == before


def test_rollback_skips_pointer_write_when_pointer_already_previous(tmp_path, monkeypatch):
    slot_swap = _ss()
    probe = Probe()
    _install_probe(monkeypatch, probe)
    env, rec = _interrupted_published_env(tmp_path / "published", probe)
    publish_live(env.slot, "A")
    calls: list[str] = []
    installed_publish = slot_swap.publish_live

    def counting_publish(slot: Any, generation: str) -> None:
        calls.append(generation)
        installed_publish(slot, generation)

    monkeypatch.setattr(slot_swap, "publish_live", counting_publish)
    result = _resume_with_probe(env, rec, probe)
    assert result["stage"] == "rolled_back"
    assert calls == []
    assert active_generation_id(env.slot) == "A"

    env2 = _setup(tmp_path / "rollback_failed")
    rec2 = Recorder()
    _swap(env2, rec2)

    def failing_load(slot: Path, model_name: str) -> str:
        del slot, model_name
        raise RuntimeError("load failed")

    with pytest.raises(slot_swap.RollbackFailedError):
        _rollback(env2, rec2, load=failing_load)
    assert _record(env2)["stage"] == "rollback_failed"
    assert active_generation_id(env2.slot) == "A"
    calls.clear()
    result2 = _resume(env2, rec2)
    assert result2["stage"] == "rolled_back"
    assert calls == []


def test_missing_signing_key_rejects_verification_initialize_and_swap(tmp_path, monkeypatch):
    slot_swap = _ss()
    env = _setup(tmp_path / "verify")
    fresh = tmp_path / "fresh" / "slot"
    fresh.mkdir(parents=True)
    _make_generation(fresh, "A")
    publish_live(fresh, "A")
    env2 = _setup(tmp_path / "swap")
    monkeypatch.setattr(settings, "MODEL_MANIFEST_SIGNING_KEY", "")
    with pytest.raises(slot_swap.GenerationVerificationError):
        slot_swap.verify_generation(env.slot, "A", REQUIRED)
    with pytest.raises(slot_swap.SlotSwapError):
        slot_swap.initialize_slot(fresh, required_files=REQUIRED, clock=lambda: TS)
    assert not (fresh / RECORD_NAME).exists()
    with pytest.raises(slot_swap.EvidenceError):
        _swap(env2, Recorder(), evidence=_evidence(env2))
    assert active_generation_id(env2.slot) == "A"


def test_development_unsigned_manifest_rejected(tmp_path, monkeypatch):
    slot_swap = _ss()
    slot = tmp_path / "slot"
    slot.mkdir(parents=True)
    monkeypatch.setattr(settings, "ENVIRONMENT", "development")
    monkeypatch.setattr(settings, "MODEL_MANIFEST_SIGNING_KEY", "")
    _make_generation(slot, "A")
    publish_live(slot, "A")
    with pytest.raises(slot_swap.GenerationVerificationError):
        slot_swap.verify_generation(slot, "A", REQUIRED)
    with pytest.raises(slot_swap.SlotSwapError):
        slot_swap.initialize_slot(slot, required_files=REQUIRED, clock=lambda: TS)
    assert not (slot / RECORD_NAME).exists()


def test_serving_usability_rejects_corrupted_live_local_with_healthy_live(tmp_path):
    slot_swap = _ss()
    env = _setup(tmp_path)
    _swap(env, Recorder())
    (env.slot / "LIVE").write_text("B\n", encoding="utf-8")
    (env.slot / "LIVE.local").write_text("Ghost\n", encoding="utf-8")
    assert active_generation_id(env.slot) == "B"
    assert slot_swap._written_pointer_name(env.slot) == "Ghost"
    assert slot_swap.serving_usability(env.slot, required_files=REQUIRED) == {
        "usable": False,
        "reason": "pointer_mismatch",
        "generation": "B",
    }


# ---------------------------------------------------------------- 20261229 재작업 검증


def _pointer_load_switching_to(pointer_name: str, value: str) -> Any:
    def load(slot: Path, model_name: str) -> str:
        del model_name
        current = active_generation_id(slot)
        (slot / pointer_name).write_text(f"{value}\n", encoding="utf-8")
        return current

    return load


@pytest.mark.parametrize(
    ("layout", "pointer_name"),
    [("live_only", "LIVE"), ("local_only", "LIVE.local")],
)
def test_pointer_change_during_promotion_load_stops(tmp_path, layout, pointer_name):
    slot_swap = _ss()
    env = _setup_pointer_layout(tmp_path, layout)
    rec = Recorder()
    with pytest.raises(slot_swap.UnexpectedPointerError):
        _swap(env, rec, load=_pointer_load_switching_to(pointer_name, "A"))
    record = _record(env)
    assert record["stage"] == "published"
    assert active_generation_id(env.slot) == "A"
    assert slot_swap._written_pointer_name(env.slot) == "A"
    assert rec.stages() == ["intent"]


@pytest.mark.parametrize(
    ("layout", "pointer_name"),
    [("live_only", "LIVE"), ("local_only", "LIVE.local")],
)
def test_pointer_change_during_rollback_load_stops(tmp_path, layout, pointer_name):
    slot_swap = _ss()
    env = _setup_pointer_layout(tmp_path, layout)
    assert _swap(env, Recorder())["stage"] == "promoted"
    rec = Recorder()
    with pytest.raises(slot_swap.UnexpectedPointerError):
        _rollback(env, rec, load=_pointer_load_switching_to(pointer_name, "B"))
    record = _record(env)
    assert record["stage"] == "rolling_back"
    assert active_generation_id(env.slot) == "B"
    assert rec.stages() == []


@pytest.mark.parametrize(
    ("layout", "pointer_name"),
    [("live_only", "LIVE"), ("local_only", "LIVE.local")],
)
def test_pointer_change_during_resume_load_stops(tmp_path, monkeypatch, layout, pointer_name):
    slot_swap = _ss()
    probe = Probe()
    _install_probe(monkeypatch, probe)
    env = _setup_pointer_layout(tmp_path, layout)
    rec = Recorder()
    probe.begin(crash_label="load")
    with pytest.raises(_Crash):
        _swap_with_probe(env, rec, probe)
    probe.active = False
    assert _record(env)["stage"] == "published"
    before_events = len(rec.events)
    with pytest.raises(slot_swap.UnexpectedPointerError):
        _resume(env, rec, load=_pointer_load_switching_to(pointer_name, "B"))
    record = _record(env)
    assert record["stage"] == "rolling_back"
    assert active_generation_id(env.slot) == "B"
    assert len(rec.events) == before_events


def _tamper_payload(env: SimpleNamespace, mode: str) -> str | None:
    if mode == "missing":
        return None
    if mode == "invalid_json":
        return "{not-json"
    base = _record(env)
    other = json.loads(json.dumps(base))
    other["updated_at"] = "2020-01-01T00:00:00+00:00"
    _reseal(other)
    return json.dumps(other, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def _record_tamper_scenario(kind: str, root: Path) -> tuple[SimpleNamespace, Any]:
    slot_swap = _ss()
    env = _setup(root)
    if kind == "swap_success":
        rec = Recorder()
        return env, lambda: _swap(env, rec)
    if kind == "swap_rollback":
        rec = Recorder()
        return env, lambda: _swap(env, rec, load=lambda slot, name: "A")
    if kind == "audit_abort":
        rec = Recorder(fail_on_call=2)
        return env, lambda: _swap(env, rec)
    if kind == "rollback_success":
        _swap(env, Recorder())
        rec = Recorder()
        return env, lambda: _rollback(env, rec)
    if kind == "rollback_failure":
        _swap(env, Recorder())
        rec = Recorder()
        (env.slot / "generations" / "A").rename(env.slot / "A.backup")
        return env, lambda: _rollback(env, rec)
    _swap(env, Recorder())

    def failing_load(slot: Path, name: str) -> str:
        del slot, name
        raise RuntimeError("load failed")

    with pytest.raises(slot_swap.RollbackFailedError):
        _rollback(env, Recorder(), load=failing_load)
    assert _record(env)["stage"] == "rollback_failed"
    rec = Recorder()
    return env, lambda: _resume(env, rec)


@pytest.mark.parametrize(
    "kind",
    [
        "swap_success",
        "swap_rollback",
        "audit_abort",
        "rollback_success",
        "rollback_failure",
        "resume_rollback_failed",
    ],
)
def test_record_write_guard_detects_tampering_before_every_write(tmp_path, kind):
    slot_swap = _ss()
    original = slot_swap._write_record
    counts = {"n": 0}

    def counting(slot_path: Path, record: dict[str, Any]) -> None:
        counts["n"] += 1
        original(slot_path, record)

    _, baseline_run = _record_tamper_scenario(kind, tmp_path / "baseline")
    slot_swap._write_record = counting
    try:
        with suppress(Exception):
            baseline_run()
    finally:
        slot_swap._write_record = original
    total = counts["n"]
    assert total >= 3
    expected = {
        "missing": slot_swap.RecordMissingError,
        "invalid_json": slot_swap.SwapRecordError,
        "other": slot_swap.SwapRecordError,
    }
    for mode in ("missing", "invalid_json", "other"):
        for index in range(1, total + 1):
            env, run = _record_tamper_scenario(kind, tmp_path / f"{kind}-{mode}-{index}")
            payload = _tamper_payload(env, mode)
            calls = {"n": 0}

            def tampered(
                slot_path: Path,
                record: dict[str, Any],
                _index: int = index,
                _payload: str | None = payload,
                _calls: dict[str, int] = calls,
            ) -> None:
                _calls["n"] += 1
                if _calls["n"] == _index:
                    path = Path(slot_path) / RECORD_NAME
                    if _payload is None:
                        path.unlink()
                    else:
                        path.write_text(_payload, encoding="utf-8")
                original(slot_path, record)

            slot_swap._write_record = tampered
            try:
                with pytest.raises(expected[mode]):
                    run()
            finally:
                slot_swap._write_record = original
            path = env.slot / RECORD_NAME
            if payload is None:
                assert not path.exists()
            else:
                assert path.read_text(encoding="utf-8") == payload


def _patch_generation_permission_error(
    monkeypatch: pytest.MonkeyPatch,
    op: str,
    gen_dir: Path,
    *,
    armed: Any = None,
) -> None:
    targets = {
        "stat": gen_dir / MANIFEST_FILENAME,
        "iterdir": gen_dir,
        "open": gen_dir / "model.bin",
        "read": gen_dir / MANIFEST_FILENAME,
    }
    target = targets[op]
    target_paths = {Path(str(target)), target.resolve()}

    def hit(path: Path) -> bool:
        if armed is not None and not armed():
            return False
        return Path(str(path)) in target_paths or path in target_paths

    if op == "stat":
        original_stat = Path.stat

        def patched_stat(self: Path, *args: Any, **kwargs: Any) -> Any:
            if hit(self):
                raise PermissionError(str(self))
            return original_stat(self, *args, **kwargs)

        monkeypatch.setattr(Path, "stat", patched_stat)
        return
    if op == "iterdir":
        original_iterdir = Path.iterdir

        def patched_iterdir(self: Path) -> Any:
            if hit(self):
                raise PermissionError(str(self))
            return original_iterdir(self)

        monkeypatch.setattr(Path, "iterdir", patched_iterdir)
        return
    if op == "open":
        original_open = Path.open

        def patched_open(self: Path, *args: Any, **kwargs: Any) -> Any:
            if hit(self):
                raise PermissionError(str(self))
            return original_open(self, *args, **kwargs)

        monkeypatch.setattr(Path, "open", patched_open)
        return
    original_read_text = Path.read_text

    def patched_read_text(self: Path, *args: Any, **kwargs: Any) -> Any:
        if hit(self):
            raise PermissionError(str(self))
        return original_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", patched_read_text)


def _patch_metadata_stat_permission_error(
    monkeypatch: pytest.MonkeyPatch,
    metadata_path: Path,
    armed: Any,
) -> None:
    target_paths = {Path(str(metadata_path)), metadata_path.resolve()}
    original_stat = Path.stat

    def patched_stat(self: Path, *args: Any, **kwargs: Any) -> Any:
        if armed() and (Path(str(self)) in target_paths or self in target_paths):
            raise PermissionError(str(self))
        return original_stat(self, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", patched_stat)


@pytest.mark.parametrize("op", ["stat", "iterdir", "open", "read"])
@pytest.mark.parametrize("gen", ["A", "B"])
def test_verify_generation_converts_permission_error(tmp_path, monkeypatch, op, gen):
    slot_swap = _ss()
    env = _setup(tmp_path)
    _patch_generation_permission_error(monkeypatch, op, env.dirs[gen])
    with pytest.raises(slot_swap.GenerationVerificationError):
        slot_swap.verify_generation(env.slot, gen, REQUIRED)


@pytest.mark.parametrize("op", ["stat", "iterdir", "open", "read"])
def test_candidate_permission_error_after_publish_rolls_back(tmp_path, monkeypatch, op):
    env = _setup(tmp_path)
    armed = {"value": False}

    def load(slot: Path, name: str) -> str:
        del name
        current = active_generation_id(slot)
        if current == "B":
            armed["value"] = True
        return current

    _patch_generation_permission_error(monkeypatch, op, env.dirs["B"], armed=lambda: armed["value"])
    result = _swap(env, Recorder(), load=load)
    record = _record(env)
    assert result["stage"] == "rolled_back"
    assert record["stage"] == "rolled_back"
    assert active_generation_id(env.slot) == "A"
    assert env.infos["B"]["content_checksum"] in record["rolled_back_checksums"]


def test_candidate_metadata_stat_permission_error_after_load_rolls_back_with_history(
    tmp_path, monkeypatch
):
    slot_swap = _ss()
    env = _setup(tmp_path)
    armed = {"value": False}
    _patch_metadata_stat_permission_error(
        monkeypatch, env.dirs["B"] / "metadata.json", lambda: armed["value"]
    )

    def load(slot: Path, name: str) -> str:
        del name
        current = active_generation_id(slot)
        if current == "B":
            armed["value"] = True
        return current

    recorder = Recorder()
    result = _swap(env, recorder, load=load)
    record = _record(env)
    assert result["stage"] == "rolled_back"
    assert record["stage"] == "rolled_back"
    assert active_generation_id(env.slot) == "A"
    assert recorder.stages() == ["intent", "published", "rolling_back", "rolled_back"]
    assert env.infos["B"]["content_checksum"] in record["rolled_back_checksums"]
    armed["value"] = False
    with pytest.raises(slot_swap.EvidenceError, match="되돌려진 적 있는 후보 체크섬"):
        _swap(env, Recorder())


def test_previous_metadata_stat_permission_error_after_rollback_load_fails_and_recovers(
    tmp_path, monkeypatch
):
    slot_swap = _ss()
    env = _setup(tmp_path)
    assert _swap(env, Recorder())["stage"] == "promoted"
    armed = {"value": False}
    _patch_metadata_stat_permission_error(
        monkeypatch, env.dirs["A"] / "metadata.json", lambda: armed["value"]
    )

    def load(slot: Path, name: str) -> str:
        del name
        current = active_generation_id(slot)
        if current == "A":
            armed["value"] = True
        return current

    recorder = Recorder()
    with pytest.raises(slot_swap.RollbackFailedError):
        slot_swap.rollback_to_previous(
            env.slot,
            model_name=MODEL_NAME,
            required_files=REQUIRED,
            load_check=load,
            record_audit=recorder,
            clock=lambda: TS,
        )
    record = _record(env)
    assert record["stage"] == "rollback_failed"
    assert slot_swap._written_pointer_name(env.slot) == "A"
    assert recorder.stages() == ["rolling_back", "rollback_failed"]
    assert env.infos["B"]["content_checksum"] in record["rolled_back_checksums"]
    armed["value"] = False
    resumed = _resume(env, recorder)
    assert resumed["stage"] == "rolled_back"
    assert active_generation_id(env.slot) == "A"
    restored = _record(env)
    assert restored["stage"] == "rolled_back"
    assert restored["audit_pending"] == []
    assert recorder.stages() == [
        "rolling_back",
        "rollback_failed",
        "rolling_back",
        "rolled_back",
    ]
    assert env.infos["B"]["content_checksum"] in restored["rolled_back_checksums"]
    usage = slot_swap.serving_usability(env.slot, required_files=REQUIRED)
    assert usage == {"usable": True, "reason": "", "generation": "A"}


@pytest.mark.parametrize("op", ["stat", "iterdir", "open", "read"])
def test_previous_permission_error_during_rollback_fails(tmp_path, monkeypatch, op):
    slot_swap = _ss()
    env = _setup(tmp_path)
    assert _swap(env, Recorder())["stage"] == "promoted"
    _patch_generation_permission_error(monkeypatch, op, env.dirs["A"])
    with pytest.raises(slot_swap.RollbackFailedError):
        _rollback(env, Recorder())
    record = _record(env)
    assert record["stage"] == "rollback_failed"
    assert active_generation_id(env.slot) == "B"


@pytest.mark.parametrize(
    ("stage", "seq"),
    [
        ("intent", 2),
        ("intent", 0),
        ("published", 1),
        ("published", 3),
        ("promoted", 2),
        ("promoted", 4),
        ("aborted", 1),
        ("aborted", 3),
        ("rolling_back", 1),
        ("rolled_back", 2),
        ("rollback_failed", 2),
    ],
)
def test_record_rejects_impossible_stage_seq_combos(tmp_path, stage, seq):
    slot_swap = _ss()
    env = _setup(tmp_path)
    _swap(env, Recorder())
    record = _record(env)
    record["stage"] = stage
    record["audit_seq"] = seq
    record["audit_pending"] = []
    record["usage_blocked"] = stage in slot_swap.BLOCKING_STAGES
    _reseal(record)
    _write_raw_record(env, record)
    with pytest.raises(slot_swap.SwapRecordError):
        _record(env)


@pytest.mark.parametrize(
    ("stage", "seq"),
    [
        ("intent", 1),
        ("published", 2),
        ("promoted", 3),
        ("aborted", 2),
        ("rolling_back", 2),
        ("rolled_back", 3),
        ("rollback_failed", 3),
        ("rolling_back", 4),
        ("rolled_back", 5),
        ("rollback_failed", 5),
    ],
)
def test_record_accepts_minimal_stage_seq_combos(tmp_path, stage, seq):
    slot_swap = _ss()
    env = _setup(tmp_path)
    _swap(env, Recorder())
    base = _record(env)
    record = json.loads(json.dumps(base))
    record["stage"] = stage
    record["audit_seq"] = seq
    record["audit_pending"] = []
    record["usage_blocked"] = stage in slot_swap.BLOCKING_STAGES
    _reseal(record)
    _write_raw_record(env, record)
    assert _record(env)["stage"] == stage


def test_pending_first_event_rejects_impossible_stage_seq(tmp_path):
    slot_swap = _ss()
    env = _setup(tmp_path)
    _prepare_published(env)
    record = _record(env)
    template = record["audit_pending"][0]
    slot_id = record["slot_id"]
    attempt = record["attempt"]
    first = dict(template)
    first.update(
        {
            "stage": "intent",
            "seq": 2,
            "audit_key": f"slot-swap:{slot_id}:{attempt}:2",
        }
    )
    second = dict(template)
    second.update(
        {
            "stage": "published",
            "seq": 3,
            "audit_key": f"slot-swap:{slot_id}:{attempt}:3",
        }
    )
    record["audit_pending"] = [first, second]
    record["stage"] = "published"
    record["audit_seq"] = 3
    record["usage_blocked"] = False
    _reseal(record)
    _write_raw_record(env, record)
    with pytest.raises(slot_swap.SwapRecordError):
        _record(env)


def test_initialize_requires_written_pointer_matches_resolved(tmp_path):
    slot_swap = _ss()
    slot = tmp_path / "slot"
    slot.mkdir(parents=True)
    _make_generation(slot, "A")
    (slot / "LIVE.local").write_text("Ghost\n", encoding="utf-8")
    (slot / "LIVE").write_text("A\n", encoding="utf-8")
    assert active_generation_id(slot) == "A"
    assert slot_swap._written_pointer_name(slot) == "Ghost"
    with pytest.raises(slot_swap.SlotSwapError):
        slot_swap.initialize_slot(slot, required_files=REQUIRED, clock=lambda: TS)
    assert not (slot / RECORD_NAME).exists()


def test_pointer_write_failure_rolls_back_without_history(tmp_path, monkeypatch):
    slot_swap = _ss()
    env = _setup(tmp_path)
    installed_publish = slot_swap.publish_live

    def failing_publish(slot: Path, generation: str) -> None:
        installed_publish(slot, generation)
        if generation == "B":
            raise OSError("pointer write failed")

    monkeypatch.setattr(slot_swap, "publish_live", failing_publish)
    result = _swap(env, Recorder())
    record = _record(env)
    assert result["stage"] == "rolled_back"
    assert record["stage"] == "rolled_back"
    assert active_generation_id(env.slot) == "A"
    assert env.infos["B"]["content_checksum"] not in record["rolled_back_checksums"]


def test_crash_at_every_interruption_point_rollback_failure_recording_scenario(
    tmp_path, monkeypatch
):
    slot_swap = _ss()
    probe = Probe()
    _install_probe(monkeypatch, probe)
    baseline = _setup(tmp_path / "baseline")
    baseline_rec = Recorder()
    _swap(baseline, baseline_rec)
    probe.begin()
    with pytest.raises(slot_swap.RollbackFailedError):
        _rollback_with_probe(baseline, baseline_rec, probe, fail_load_previous=True)
    total = probe.count
    probe.active = False
    assert total > 10
    for index in range(1, total + 1):
        env = _setup(tmp_path / f"case{index}")
        rec = Recorder()
        _swap(env, rec)
        probe.begin(index)
        with pytest.raises(_Crash):
            _rollback_with_probe(env, rec, probe, fail_load_previous=True)
        probe.active = False
        result = _resume_with_probe(env, rec, probe)
        first = _snapshot(env, rec)
        _resume_with_probe(env, rec, probe)
        second = _snapshot(env, rec)
        assert first == second
        assert result["stage"] in {"promoted", "rolled_back"}
        assert active_generation_id(env.slot) in {"A", "B"}
        _assert_terminal_consistent(env, rec, {"promoted", "rolled_back"})


# --- DR-20261229-02 rework test additions below ---


def _boundary_target(env: SimpleNamespace, kind: str) -> Path:
    if kind == "record":
        return env.slot / RECORD_NAME
    if kind == "manifest":
        return env.dirs["A"] / MANIFEST_FILENAME
    return env.slot / "LIVE.local"


def _corrupt_boundary(
    kind: str, case: str, env: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> Path:
    target = _boundary_target(env, kind)
    raw = target.read_bytes() if target.is_file() and not target.is_symlink() else b""
    if case == "missing":
        target.unlink()
        return target
    if case == "folder":
        if target.is_symlink() or target.is_file():
            target.unlink()
        target.mkdir()
        return target
    if case == "symlink":
        if os.name == "nt":
            pytest.skip("symlink creation is not guaranteed on Windows")
        outside = env.root / f"outside_{kind}_{target.name}"
        outside.write_bytes(raw)
        target.unlink()
        target.symlink_to(outside)
        return target
    if case == "permission":
        original_open = Path.open

        def broken_open(self: Path, *args: Any, **kwargs: Any) -> Any:
            if self == target:
                raise PermissionError("boundary unreadable")
            return original_open(self, *args, **kwargs)

        monkeypatch.setattr(Path, "open", broken_open)
        return target
    if case == "empty":
        target.write_bytes(b"")
        return target
    if case == "truncated":
        if kind == "pointer":
            target.write_bytes(b"-\n")
        else:
            target.write_bytes(raw[: max(1, len(raw) // 2)])
        return target
    if case == "bad_utf8":
        target.write_bytes(b"\xff\xfe")
        return target
    if case == "nul":
        if kind == "pointer":
            target.write_bytes(b"A\x00\n")
        else:
            target.write_bytes(b"\x00" + raw)
        return target
    if case == "surrogate":
        if kind == "pointer":
            target.write_bytes(b"\xed\xa0\x80")
        else:
            payload = json.loads(raw.decode("utf-8"))
            if kind == "record":
                payload["updated_at"] = "2026-12-28T00:00:00+\ud800"
            else:
                payload["note"] = "\ud800"
            target.write_bytes(json.dumps(payload, ensure_ascii=True).encode("utf-8"))
        return target
    if case == "huge_int":
        if kind == "record":
            body = raw.decode("utf-8").replace('"attempt": 0', '"attempt": 1' + "0" * 5000, 1)
            target.write_bytes(body.encode("utf-8"))
        elif kind == "manifest":
            body = raw.decode("utf-8").rstrip()
            assert body.endswith("}")
            body = body[:-1] + ', "note": 1' + "0" * 5000 + "}\n"
            target.write_bytes(body.encode("utf-8"))
        else:
            target.write_bytes(b"1" * 5000 + b"\n")
        return target
    if case == "deep":
        if kind == "pointer":
            target.write_bytes(b"[" * 2000 + b"A" + b"]" * 2000 + b"\n")
        else:
            nested = "[" * 1500 + "0" + "]" * 1500
            text = raw.decode("utf-8").rstrip()
            assert text.endswith("}")
            target.write_bytes((text[:-1] + ', "note": ' + nested + "}\n").encode("utf-8"))
        return target
    if case == "duplicate":
        if kind == "record":
            text = raw.decode("utf-8")
            pos = text.index("{") + 1
            body = text[:pos] + '"stage": "idle", ' + text[pos:]
            target.write_bytes(body.encode("utf-8"))
        elif kind == "manifest":
            payload = json.loads(raw.decode("utf-8"))
            schema = payload["schema"]
            text = raw.decode("utf-8")
            pos = text.index("{") + 1
            body = text[:pos] + '"schema": "' + schema + '", ' + text[pos:]
            target.write_bytes(body.encode("utf-8"))
        else:
            target.write_bytes(b"A\nA\n")
        return target
    if case == "nonfinite":
        if kind == "record":
            body = raw.decode("utf-8").replace('"attempt": 0', '"attempt": NaN', 1)
            target.write_bytes(body.encode("utf-8"))
        elif kind == "manifest":
            body = raw.decode("utf-8").rstrip()
            body = body[:-1] + ', "note": NaN}\n'
            target.write_bytes(body.encode("utf-8"))
        else:
            target.write_bytes(b"NaN\n")
        return target
    if case == "oversized":
        limit = 4096 if kind == "pointer" else 1024 * 1024
        target.write_bytes(raw + b" " * (limit + 1))
        return target
    if case == "growing":
        original_open = Path.open

        class Growing:
            def __init__(self, handle: Any) -> None:
                self.handle = handle

            def __enter__(self) -> Any:
                return self

            def __exit__(self, *args: Any) -> None:
                self.handle.close()

            def fileno(self) -> int:
                return self.handle.fileno()

            def read(self, size: int = -1) -> Any:
                chunk = self.handle.read(size)
                if size and size > 0:
                    pad = b"x" * size if isinstance(chunk, bytes) else "x" * size
                    return chunk + pad
                return chunk

        def growing_open(self: Path, *args: Any, **kwargs: Any) -> Any:
            handle = original_open(self, *args, **kwargs)
            if self == target:
                return Growing(handle)
            return handle

        monkeypatch.setattr(Path, "open", growing_open)
        return target
    raise AssertionError(f"unknown case {case}")


@pytest.mark.parametrize(
    "case",
    [
        "missing",
        "empty",
        "truncated",
        "bad_utf8",
        "nul",
        "surrogate",
        "huge_int",
        "deep",
        "duplicate",
        "nonfinite",
        "oversized",
        "folder",
        "symlink",
        "permission",
        "growing",
    ],
)
def test_boundary_corruption_matrix_record(tmp_path, monkeypatch, case):
    slot_swap = _ss()
    env = _setup(tmp_path)
    _corrupt_boundary("record", case, env, monkeypatch)
    usage = slot_swap.serving_usability(env.slot, required_files=REQUIRED)
    assert usage["usable"] is False
    expected_reason = "record_missing" if case == "missing" else "record_invalid"
    assert usage["reason"] == expected_reason
    expected_error = (
        slot_swap.RecordMissingError if case == "missing" else slot_swap.SwapRecordError
    )
    with pytest.raises(expected_error):
        _resume(env, Recorder())


@pytest.mark.parametrize(
    "case",
    [
        "missing",
        "empty",
        "truncated",
        "bad_utf8",
        "nul",
        "surrogate",
        "huge_int",
        "deep",
        "duplicate",
        "nonfinite",
        "oversized",
        "folder",
        "symlink",
        "permission",
    ],
)
def test_boundary_corruption_matrix_manifest(tmp_path, monkeypatch, case):
    slot_swap = _ss()
    env = _setup(tmp_path)
    _corrupt_boundary("manifest", case, env, monkeypatch)
    usage = slot_swap.serving_usability(env.slot, required_files=REQUIRED)
    assert usage["usable"] is False
    assert usage["reason"].startswith("generation_invalid:")
    with pytest.raises(slot_swap.GenerationVerificationError):
        slot_swap.verify_generation(env.slot, "A", REQUIRED)
    with pytest.raises(slot_swap.GenerationVerificationError):
        _resume(env, Recorder())


@pytest.mark.parametrize(
    "case",
    [
        "missing",
        "empty",
        "truncated",
        "bad_utf8",
        "nul",
        "surrogate",
        "huge_int",
        "deep",
        "duplicate",
        "nonfinite",
        "oversized",
        "folder",
        "symlink",
        "permission",
    ],
)
def test_boundary_corruption_matrix_pointer(tmp_path, monkeypatch, case):
    slot_swap = _ss()
    env = _setup(tmp_path)
    _corrupt_boundary("pointer", case, env, monkeypatch)
    usage = slot_swap.serving_usability(env.slot, required_files=REQUIRED)
    assert usage["usable"] is False
    assert usage["reason"] == "pointer_mismatch"
    with pytest.raises(slot_swap.UnexpectedPointerError):
        _resume(env, Recorder())


@pytest.mark.parametrize(
    "case",
    [
        "missing",
        "empty",
        "truncated",
        "bad_utf8",
        "nul",
        "oversized",
        "folder",
        "symlink",
        "permission",
    ],
)
def test_pointer_boundary_rejects_bad_reads(tmp_path, monkeypatch, case):
    slot_swap = _ss()
    env = _setup(tmp_path)
    _corrupt_boundary("pointer", case, env, monkeypatch)
    with pytest.raises(slot_swap.UnexpectedPointerError):
        slot_swap._written_pointer_name(env.slot)


def test_record_write_rejects_oversized_and_write_error(tmp_path, monkeypatch):
    slot_swap = _ss()
    env = _setup(tmp_path)
    before = _record(env)
    oversized = json.loads(json.dumps(before))
    oversized["updated_at"] = "x" * (1024 * 1024 + 10)
    with pytest.raises(slot_swap.SwapRecordError):
        slot_swap._write_record(env.slot, oversized)
    assert _record(env) == before

    def failing_replace(src: Any, dst: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(slot_swap.os, "replace", failing_replace)
    changed = json.loads(json.dumps(before))
    changed["updated_at"] = "2026-12-29T00:00:00+00:00"
    with pytest.raises(slot_swap.SwapRecordError):
        slot_swap._write_record(env.slot, changed)
    assert _record(env) == before
    assert not list(env.slot.glob(f".{RECORD_NAME}.*.tmp"))


def test_manifest_reread_mismatch_rejected(tmp_path, monkeypatch):
    slot_swap = _ss()
    env = _setup(tmp_path)
    original = slot_swap.load_manifest

    def altered(target: Path) -> Any:
        manifest = original(target)
        if manifest is not None and Path(target) == env.dirs["A"]:
            manifest = dict(manifest)
            manifest["extra"] = "changed"
        return manifest

    monkeypatch.setattr(slot_swap, "load_manifest", altered)
    with pytest.raises(slot_swap.GenerationVerificationError):
        slot_swap.verify_generation(env.slot, "A", REQUIRED)


def test_generation_required_files_and_single_read(tmp_path, monkeypatch):
    slot_swap = _ss()
    env = _setup(tmp_path)
    for required in ("modelbin", ("model.bin", "model.bin"), ("model.bin", "MODEL.BIN")):
        with pytest.raises(slot_swap.SlotSwapError) as exc:
            slot_swap.verify_generation(env.slot, "A", required)
        assert type(exc.value) is slot_swap.SlotSwapError
    original_hash = slot_swap.sha256_file
    calls = {"n": 0}

    def counting_hash(path: Path, *args: Any, **kwargs: Any) -> str:
        calls["n"] += 1
        return original_hash(path, *args, **kwargs)

    monkeypatch.setattr(slot_swap, "sha256_file", counting_hash)
    info = slot_swap.verify_generation(env.slot, "A", REQUIRED)
    assert calls["n"] == len(info["files"])


def test_generation_rejects_symlink_entry_and_bad_schema(tmp_path):
    slot_swap = _ss()
    if os.name == "nt":
        pytest.skip("symlink creation is not guaranteed on Windows")
    env = _setup(tmp_path / "sym")
    original = (env.dirs["A"] / "model.bin").read_bytes()
    outside = env.root / "model.bin.copy"
    outside.write_bytes(original)
    (env.dirs["A"] / "model.bin").unlink()
    (env.dirs["A"] / "model.bin").symlink_to(outside)
    with pytest.raises(slot_swap.GenerationVerificationError):
        slot_swap.verify_generation(env.slot, "A", REQUIRED)

    from src.ml.model_integrity import compute_manifest_signature

    env2 = _setup(tmp_path / "schema")
    manifest_path = env2.dirs["A"] / MANIFEST_FILENAME
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["schema"] = "unknown_schema"
    manifest.pop("signature", None)
    key = slot_swap.settings.MODEL_MANIFEST_SIGNING_KEY
    manifest["signature"] = {
        "alg": "hmac-sha256",
        "value": compute_manifest_signature(manifest, key),
    }
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    with pytest.raises(slot_swap.GenerationVerificationError):
        slot_swap.verify_generation(env2.slot, "A", REQUIRED)


def test_idle_resume_verifies_previous_generation(tmp_path, monkeypatch):
    slot_swap = _ss()
    env = _setup(tmp_path)
    monkeypatch.setattr(slot_swap.settings, "MODEL_MANIFEST_SIGNING_KEY", "")
    with pytest.raises(slot_swap.GenerationVerificationError):
        _resume(env, Recorder())


@pytest.mark.parametrize("operation", ["resume", "rollback"])
def test_intent_abort_verifies_previous_generation(tmp_path, operation, monkeypatch):
    slot_swap = _ss()
    base = _setup(tmp_path)
    probe = Probe()
    _install_probe(monkeypatch, probe)
    rec = Recorder()
    probe.begin(crash_label="pointer_before")
    with pytest.raises(_Crash):
        _swap_with_probe(base, rec, probe)
    probe.active = False
    assert _record(base)["stage"] == "intent"
    (base.dirs["A"] / "model.bin").write_bytes(b"tampered")
    with pytest.raises(slot_swap.GenerationVerificationError):
        _resume(base, Recorder()) if operation == "resume" else _rollback(base, Recorder())
    assert _record(base)["stage"] == "intent"
    assert active_generation_id(base.slot) == "A"


def test_swap_start_requires_record_pointer_and_evidence_generation_match(tmp_path):
    slot_swap = _ss()
    env = _setup(tmp_path / "checksum", gens=("A", "B"))
    record = _record(env)
    record["previous_checksum"] = env.infos["B"]["content_checksum"]
    _reseal(record)
    _write_raw_record(env, record)
    before = (env.slot / RECORD_NAME).read_text(encoding="utf-8")
    with pytest.raises(slot_swap.EvidenceError):
        _swap(env, Recorder(), evidence=_evidence(env, "A", "B"))
    assert active_generation_id(env.slot) == "A"
    assert (env.slot / RECORD_NAME).read_text(encoding="utf-8") == before

    env2 = _setup(tmp_path / "generation", gens=("A", "B", "C"))
    record2 = _record(env2)
    record2["previous_generation"] = "C"
    record2["previous_checksum"] = env2.infos["C"]["content_checksum"]
    _reseal(record2)
    _write_raw_record(env2, record2)
    before2 = (env2.slot / RECORD_NAME).read_text(encoding="utf-8")
    with pytest.raises(slot_swap.EvidenceError):
        _swap(env2, Recorder(), evidence=_evidence(env2, "A", "B"))
    assert active_generation_id(env2.slot) == "A"
    assert (env2.slot / RECORD_NAME).read_text(encoding="utf-8") == before2


def test_verified_load_checks_pointer_before_and_after_failures(tmp_path):
    slot_swap = _ss()
    env = _setup(tmp_path / "before")
    ctx = slot_swap._Ctx(
        env.slot,
        MODEL_NAME,
        REQUIRED,
        lambda slot, model_name: active_generation_id(slot),
        Recorder(),
        lambda: TS,
    )
    with pytest.raises(slot_swap.UnexpectedPointerError):
        slot_swap._verified_load(ctx, "B", env.infos["B"]["content_checksum"])

    env2 = _setup(tmp_path / "after")
    publish_live(env2.slot, "B")

    def changing_load(slot: Path, model_name: str) -> str:
        del model_name
        publish_live(slot, "A")
        return "A"

    ctx2 = slot_swap._Ctx(env2.slot, MODEL_NAME, REQUIRED, changing_load, Recorder(), lambda: TS)
    with pytest.raises(slot_swap.UnexpectedPointerError):
        slot_swap._verified_load(ctx2, "B", env2.infos["B"]["content_checksum"])


def test_in_progress_rollback_does_not_rewrite_pointer_when_written_previous(tmp_path, monkeypatch):
    slot_swap = _ss()
    probe = Probe()
    _install_probe(monkeypatch, probe)
    env, rec = _interrupted_published_env(tmp_path, probe)
    publish_live(env.slot, "A")
    monkeypatch.setattr(slot_swap, "active_generation_id", lambda slot: "B")
    calls: list[str] = []
    original_publish = slot_swap.publish_live

    def counting_publish(slot: Path, generation: str) -> None:
        calls.append(generation)
        original_publish(slot, generation)

    monkeypatch.setattr(slot_swap, "publish_live", counting_publish)
    with pytest.raises(slot_swap.UnexpectedPointerError):
        _resume(env, rec, load=lambda slot, model_name: "A")
    assert calls == []
    assert _record(env)["stage"] == "rolling_back"


@pytest.mark.parametrize("operation", ["resume", "rollback"])
def test_unpublished_and_published_recovery_never_adds_new_history(
    tmp_path, operation, monkeypatch
):
    _ss()
    probe = Probe()
    _install_probe(monkeypatch, probe)
    env, _ = _interrupted_published_env(tmp_path, probe)
    before = list(_record(env)["rolled_back_checksums"])
    assert before == []
    assert _record(env)["stage"] == "published"
    if operation == "rollback":
        _rollback(env, Recorder())
    else:
        _resume(env, Recorder())
    record = _record(env)
    assert record["stage"] == "rolled_back"
    assert record["rolled_back_checksums"] == before


def test_rollback_failed_manual_recovery_preserves_history(tmp_path, monkeypatch):
    slot_swap = _ss()
    probe = Probe()
    _install_probe(monkeypatch, probe)
    env = _setup(tmp_path)
    _swap(env, Recorder())
    generations = env.slot / "generations"
    backup = env.slot / "A.backup"
    (generations / "A").rename(backup)
    try:
        with pytest.raises(slot_swap.RollbackFailedError):
            _rollback(env, Recorder())
    finally:
        backup.rename(generations / "A")
    record = _record(env)
    assert record["stage"] == "rollback_failed"
    history = list(record["rolled_back_checksums"])
    _rollback(env, Recorder())
    record = _record(env)
    assert record["stage"] == "rolled_back"
    assert record["rolled_back_checksums"] == history


def test_record_rejects_pending_event_inconsistent_model_or_timestamp(tmp_path):
    slot_swap = _ss()
    for mode in ("model", "timestamp"):
        env = _setup(tmp_path / mode)
        _prepare_published(env)
        record = _record(env)
        if mode == "model":
            record["audit_pending"][0]["model_name"] = "another-model"
        else:
            record["audit_pending"][-1]["timestamp"] = "2026-12-28T00:00:05+00:00"
        _reseal(record)
        _write_raw_record(env, record)
        with pytest.raises(slot_swap.SwapRecordError):
            _record(env)


@pytest.mark.parametrize(
    ("code_commit", "sample_hash"),
    [
        ("a" * 40, "b" * 64),
        ("src-sha256:" + "c" * 64, "d" * 64),
    ],
)
def test_evidence_accepts_valid_commit_and_sample_hash(tmp_path, code_commit, sample_hash):
    _ss()
    env = _setup(tmp_path)
    evidence = _evidence(env, code_commit=code_commit, sample_hash=sample_hash)
    result = _swap(env, Recorder(), evidence=evidence)
    assert result["stage"] == "promoted"


@pytest.mark.parametrize(
    "overrides",
    [
        {"code_commit": "0123456789abcdef"},
        {"code_commit": "a" * 39},
        {"code_commit": "z" * 40},
        {"code_commit": "src-sha256:" + "a" * 63},
        {"sample_hash": "a" * 63},
        {"sample_hash": "z" * 64},
        {"decided_at": "2026-12-28T00:00:00"},
        {"decided_at": "not-a-time"},
    ],
)
def test_evidence_rejects_bad_commit_sample_hash_and_time(tmp_path, overrides):
    slot_swap = _ss()
    env = _setup(tmp_path)
    before = (env.slot / RECORD_NAME).read_text(encoding="utf-8")
    with pytest.raises(slot_swap.EvidenceError):
        _swap(env, Recorder(), evidence=_evidence(env, **overrides))
    assert active_generation_id(env.slot) == "A"
    assert (env.slot / RECORD_NAME).read_text(encoding="utf-8") == before


def test_evidence_rejects_unserializable_and_nonfinite_stats(tmp_path):
    slot_swap = _ss()
    from datetime import UTC, datetime

    cases = [
        {"stats": {"when": datetime(2026, 12, 28, tzinfo=UTC)}},
        {"stats": {"auc": float("nan")}},
        {"stats": {"auc": float("inf")}},
        {"stats": {"text": "\ud800"}},
        {"stats": {"bad": {1, 2}}},
    ]
    for index, stats in enumerate(cases):
        env = _setup(tmp_path / f"case{index}")
        before = (env.slot / RECORD_NAME).read_text(encoding="utf-8")
        with pytest.raises(slot_swap.EvidenceError):
            _swap(env, Recorder(), evidence=_evidence(env, stats_summary=stats))
        assert active_generation_id(env.slot) == "A"
        assert (env.slot / RECORD_NAME).read_text(encoding="utf-8") == before


def test_audit_false_return_and_combined_rollback_audit_failure(tmp_path):
    slot_swap = _ss()
    env = _setup(tmp_path / "false")
    recorded = Recorder()

    def audit_false(event: dict[str, Any]) -> bool:
        recorded(event)
        return False

    with pytest.raises(slot_swap.AuditRecordingError):
        slot_swap.swap_generation(
            env.slot,
            model_name=MODEL_NAME,
            evidence=_evidence(env),
            required_files=REQUIRED,
            load_check=_default_load,
            record_audit=audit_false,
            clock=lambda: TS,
        )
    assert _record(env)["stage"] == "aborted"

    env2 = _setup(tmp_path / "combined")
    _swap(env2, Recorder())
    (env2.dirs["A"] / "model.bin").write_bytes(b"tampered")
    failing_recorder = Recorder(fail_from=1)
    with pytest.raises(slot_swap.RollbackFailedError) as exc:
        _rollback(env2, failing_recorder)
    assert isinstance(exc.value.__cause__, slot_swap.AuditRecordingError)
    assert _record(env2)["stage"] == "rollback_failed"


@pytest.mark.parametrize("mode", ["record", "pointer"])
def test_serving_usability_detects_concurrent_record_or_pointer_change(tmp_path, monkeypatch, mode):
    slot_swap = _ss()
    env = _setup(tmp_path)
    _swap(env, Recorder())
    original_verify = slot_swap.verify_generation
    changed = {"done": False}

    def mutating_verify(*args: Any, **kwargs: Any) -> Any:
        info = original_verify(*args, **kwargs)
        if not changed["done"]:
            changed["done"] = True
            if mode == "record":
                record = _record(env)
                record["updated_at"] = "2026-12-29T00:00:00+00:00"
                _reseal(record)
                _write_raw_record(env, record)
            else:
                publish_live(env.slot, "A")
        return info

    monkeypatch.setattr(slot_swap, "verify_generation", mutating_verify)
    usage = slot_swap.serving_usability(env.slot, required_files=REQUIRED)
    assert usage == {
        "usable": False,
        "reason": "swap_in_progress",
        "generation": "B",
    }


def test_initialize_docstring_requires_manual_human_procedure():
    slot_swap = _ss()
    doc = slot_swap.initialize_slot.__doc__ or ""
    assert "자동화" in doc
    assert "사람" in doc
    assert "첫 설치" in doc
    assert "기록 유실" in doc


def _run_pointer_matrix_lifecycle(env: SimpleNamespace) -> str:
    slot_swap = _ss()
    recorder = Recorder()
    try:
        initialized = slot_swap.initialize_slot(env.slot, required_files=REQUIRED, clock=lambda: TS)
        assert initialized["stage"] == "idle"
        usage = slot_swap.serving_usability(env.slot, required_files=REQUIRED)
        assert usage == {"usable": True, "reason": "", "generation": "A"}
        swapped = _swap(env, recorder)
        assert swapped["stage"] == "promoted"
        usage = slot_swap.serving_usability(env.slot, required_files=REQUIRED)
        assert usage == {"usable": True, "reason": "", "generation": "B"}
        resumed = _resume(env, recorder)
        assert resumed["stage"] == "promoted"
        rolled_back = _rollback(env, recorder)
        assert rolled_back["stage"] == "rolled_back"
        usage = slot_swap.serving_usability(env.slot, required_files=REQUIRED)
        assert usage == {"usable": True, "reason": "", "generation": "A"}
        assert active_generation_id(env.slot) == "A"
    except Exception as exc:
        return f"{type(exc).__name__}: {exc}"
    return "ok"


@pytest.mark.parametrize(
    ("git_managed", "pointer_layout", "path_mode"),
    [
        (git_managed, pointer_layout, path_mode)
        for git_managed in (True, False)
        for pointer_layout in ("live_only", "local_only", "both")
        for path_mode in ("absolute", "relative", "parent_symlink")
    ],
)
def test_pointer_layout_git_and_path_matrix_lifecycle(
    tmp_path,
    monkeypatch,
    git_managed,
    pointer_layout,
    path_mode,
):
    slot_swap = _ss()
    root = tmp_path.resolve()
    real_slot = root / "real" / "slot"
    real_slot.mkdir(parents=True)
    if git_managed:
        (real_slot / ".gitignore").write_text("LIVE.local\n", encoding="utf-8")
    for gid in ("A", "B"):
        _make_generation(real_slot, gid)
    infos = {gid: slot_swap.verify_generation(real_slot, gid, REQUIRED) for gid in ("A", "B")}
    if pointer_layout in ("live_only", "both"):
        (real_slot / "LIVE").write_text("A\n", encoding="utf-8")
    if pointer_layout in ("local_only", "both"):
        (real_slot / "LIVE.local").write_text("A\n", encoding="utf-8")

    if path_mode == "absolute":
        slot_arg = real_slot
    elif path_mode == "relative":
        monkeypatch.chdir(root)
        slot_arg = Path("real/slot")
    else:
        if os.name == "nt":
            pytest.skip("symlink creation is not guaranteed on Windows")
        alias = root / "alias"
        alias.symlink_to(real_slot.parent, target_is_directory=True)
        slot_arg = alias / "slot"

    env = SimpleNamespace(slot=slot_arg, infos=infos, dirs={}, root=root)
    if not git_managed and pointer_layout in ("local_only", "both"):
        initialized = slot_swap.initialize_slot(slot_arg, required_files=REQUIRED, clock=lambda: TS)
        assert initialized["stage"] == "idle"
        assert slot_swap.serving_usability(slot_arg, required_files=REQUIRED) == {
            "usable": True,
            "reason": "",
            "generation": "A",
        }
        with pytest.raises(slot_swap.UnexpectedPointerError):
            _swap(env, Recorder())
        assert _record(env)["stage"] == "idle"
        assert slot_swap.serving_usability(slot_arg, required_files=REQUIRED) == {
            "usable": True,
            "reason": "",
            "generation": "A",
        }
        return

    outcome = _run_pointer_matrix_lifecycle(env)
    assert outcome == "ok", outcome


# ---------------------------------------------------------------- DR-20261228-02 보강


@pytest.mark.parametrize("when", ["before_load", "after_load", "before_promotion"])
def test_load_checks_require_candidate_pointer_resolution(tmp_path, monkeypatch, when):
    slot_swap = _ss()
    env = _setup(tmp_path)
    original_active = slot_swap.active_generation_id
    original_publish = slot_swap.publish_live
    state = {"flipped": False, "after_load_calls": 0}

    def fake_active(slot: Path) -> str:
        if when in ("before_load", "after_load"):
            if state["flipped"]:
                return "A"
            return original_active(slot)
        if state["flipped"]:
            state["after_load_calls"] += 1
            if state["after_load_calls"] >= 2:
                return "A"
        return original_active(slot)

    def fake_publish(slot: Path, generation: str) -> None:
        original_publish(slot, generation)
        if generation == "B" and when == "before_load":
            state["flipped"] = True

    def load(slot: Path, model_name: str) -> str:
        del model_name
        current = active_generation_id(slot)
        if when in ("after_load", "before_promotion") and current == "B":
            state["flipped"] = True
        return current

    monkeypatch.setattr(slot_swap, "active_generation_id", fake_active)
    monkeypatch.setattr(slot_swap, "publish_live", fake_publish)
    rec = Recorder()
    with pytest.raises(slot_swap.UnexpectedPointerError):
        _swap(env, rec, load=load)
    record = _record(env)
    assert record["stage"] == "published"
    assert record["candidate_generation"] == "B"
    assert rec.stages() == ["intent"]
    assert slot_swap._written_pointer_name(env.slot) == "B"


def _candidate_resolver_permission_error(
    monkeypatch: pytest.MonkeyPatch, slot_swap: Any, candidate: str = "B"
) -> None:
    original = slot_swap.active_generation_id

    def failing(slot: Path) -> str:
        if slot_swap._written_pointer_name(slot) == candidate:
            raise PermissionError("candidate generation unreadable")
        return original(slot)

    monkeypatch.setattr(slot_swap, "active_generation_id", failing)


@pytest.mark.parametrize("operation", ["resume", "rollback"])
def test_candidate_resolution_permission_error_rolls_back(tmp_path, monkeypatch, operation):
    slot_swap = _ss()
    env = _setup(tmp_path)
    rec = Recorder()
    assert _swap(env, rec)["stage"] == "promoted"
    _candidate_resolver_permission_error(monkeypatch, slot_swap)
    result = _resume(env, rec) if operation == "resume" else _rollback(env, rec)
    record = _record(env)
    assert result["stage"] == "rolled_back"
    assert record["stage"] == "rolled_back"
    assert active_generation_id(env.slot) == "A"
    assert env.infos["B"]["content_checksum"] in record["rolled_back_checksums"]
    assert slot_swap.serving_usability(env.slot, required_files=REQUIRED)["usable"] is True


@pytest.mark.parametrize("operation", ["resume", "rollback"])
def test_candidate_metadata_stat_permission_error_rolls_back(tmp_path, monkeypatch, operation):
    env = _setup(tmp_path)
    rec = Recorder()
    assert _swap(env, rec)["stage"] == "promoted"
    target = env.dirs["B"] / "metadata.json"
    target_paths = {Path(str(target)), target.resolve()}
    original_stat = Path.stat

    def patched_stat(self: Path, *args: Any, **kwargs: Any) -> Any:
        if Path(str(self)) in target_paths or self in target_paths:
            raise PermissionError(str(self))
        return original_stat(self, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", patched_stat)
    result = _resume(env, rec) if operation == "resume" else _rollback(env, rec)
    record = _record(env)
    assert result["stage"] == "rolled_back"
    assert record["stage"] == "rolled_back"
    assert active_generation_id(env.slot) == "A"
    assert env.infos["B"]["content_checksum"] in record["rolled_back_checksums"]


def test_published_resume_with_candidate_resolution_error_rolls_back(tmp_path, monkeypatch):
    slot_swap = _ss()
    probe = Probe()
    _install_probe(monkeypatch, probe)
    env, rec = _interrupted_published_env(tmp_path, probe)
    _candidate_resolver_permission_error(monkeypatch, slot_swap)
    result = _resume(env, rec)
    record = _record(env)
    assert result["stage"] == "rolled_back"
    assert record["stage"] == "rolled_back"
    assert active_generation_id(env.slot) == "A"
    assert env.infos["B"]["content_checksum"] not in record["rolled_back_checksums"]


@pytest.mark.parametrize("exc_type", [RuntimeError, OSError])
def test_generation_resolution_errors_become_verification_error(tmp_path, monkeypatch, exc_type):
    slot_swap = _ss()
    env = _setup(tmp_path)
    original_resolve = Path.resolve

    def patched_resolve(self: Path, *args: Any, **kwargs: Any) -> Any:
        if Path(self).name == "B" and Path(self).parent.name == "generations":
            raise exc_type("Symlink loop")
        return original_resolve(self, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", patched_resolve)
    with pytest.raises(slot_swap.GenerationVerificationError):
        slot_swap.verify_generation(env.slot, "B", REQUIRED)


def test_generation_symlink_loop_rejected_before_resolve(tmp_path, monkeypatch):
    slot_swap = _ss()
    if sys.platform == "win32":
        pytest.skip("symlink creation is not guaranteed on Windows")
    env = _setup(tmp_path)
    target = env.dirs["B"]
    for child in target.iterdir():
        child.unlink()
    target.rmdir()
    target.symlink_to(target)
    original_resolve = Path.resolve
    calls: list[Path] = []

    def patched_resolve(self: Path, *args: Any, **kwargs: Any) -> Any:
        if Path(self).name == "B" and Path(self).parent.name == "generations":
            calls.append(Path(self))
            raise RuntimeError("Symlink loop")
        return original_resolve(self, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", patched_resolve)
    with pytest.raises(slot_swap.GenerationVerificationError):
        slot_swap.verify_generation(env.slot, "B", REQUIRED)
    assert calls == []


def test_resume_rolls_back_when_candidate_resolve_raises_runtime_error(tmp_path, monkeypatch):
    env = _setup(tmp_path)
    rec = Recorder()
    assert _swap(env, rec)["stage"] == "promoted"
    original_resolve = Path.resolve

    def patched_resolve(self: Path, *args: Any, **kwargs: Any) -> Any:
        if Path(self).name == "B" and Path(self).parent.name == "generations":
            raise RuntimeError("Symlink loop")
        return original_resolve(self, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", patched_resolve)
    result = _resume(env, rec)
    record = _record(env)
    assert result["stage"] == "rolled_back"
    assert record["stage"] == "rolled_back"
    assert active_generation_id(env.slot) == "A"
    assert env.infos["B"]["content_checksum"] in record["rolled_back_checksums"]


def test_swap_rejects_record_capacity_overflow_before_pointer_change(tmp_path):
    slot_swap = _ss()
    env = _setup(tmp_path, gens=("A", "B", "C"))
    rec = Recorder()
    assert _swap(env, rec)["stage"] == "promoted"
    assert _rollback(env, rec)["stage"] == "rolled_back"
    base_record = _record(env)
    candidate_checksum = env.infos["C"]["content_checksum"]
    target_size = slot_swap.RECORD_MAX_BYTES - 1600

    def serialized_size(count: int) -> int:
        history = [f"1{i:063x}" for i in range(1, count + 1)]
        trial = dict(base_record)
        trial["rolled_back_checksums"] = history
        _reseal(trial)
        raw = json.dumps(trial, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
        return len(raw.encode("utf-8"))

    low, high = 0, 30000
    while low < high:
        mid = (low + high + 1) // 2
        if serialized_size(mid) <= target_size:
            low = mid
        else:
            high = mid - 1
    assert candidate_checksum not in {f"1{i:063x}" for i in range(1, low + 1)}
    record = dict(base_record)
    record["rolled_back_checksums"] = [f"1{i:063x}" for i in range(1, low + 1)]
    _reseal(record)
    _write_raw_record(env, record)
    before = (env.slot / RECORD_NAME).read_bytes()
    assert len(before) <= slot_swap.RECORD_MAX_BYTES
    swap_rec = Recorder()
    with pytest.raises(slot_swap.SwapRecordError):
        _swap(env, swap_rec, evidence=_evidence(env, "A", "C"))
    assert (env.slot / RECORD_NAME).read_bytes() == before
    assert active_generation_id(env.slot) == "A"
    assert slot_swap._written_pointer_name(env.slot) == "A"
    assert _record(env)["stage"] == "rolled_back"
    assert swap_rec.calls == []


def test_crash_at_every_interruption_point_first_audit_failure_aborted_record(
    tmp_path, monkeypatch
):
    slot_swap = _ss()
    probe = Probe()
    _install_probe(monkeypatch, probe)
    baseline = _setup(tmp_path / "baseline")
    baseline_rec = Recorder(fail_from=1)
    probe.begin()
    with pytest.raises(slot_swap.AuditRecordingError):
        _swap_with_probe(baseline, baseline_rec, probe)
    total = probe.count
    baseline_labels = list(probe.labels)
    probe.active = False
    assert total > 10
    assert _record(baseline)["stage"] == "aborted"
    assert [event["stage"] for event in _record(baseline)["audit_pending"]] == [
        "intent",
        "aborted",
    ]
    assert baseline_labels.count("replace_after") >= 2
    for index in range(1, total + 1):
        env = _setup(tmp_path / f"case{index}")
        recovering = Recorder()
        probe.begin(index)
        with pytest.raises(_Crash):
            _swap_with_probe(env, Recorder(fail_from=1), probe)
        probe.active = False
        _resume_with_probe(env, recovering, probe)
        first = _snapshot(env, recovering)
        _resume_with_probe(env, recovering, probe)
        second = _snapshot(env, recovering)
        assert first == second
        _assert_terminal_consistent(env, recovering, {"idle", "aborted"})
        if _record(env)["stage"] == "aborted":
            assert recovering.stages() == ["intent", "aborted"]
            _assert_audit_order(recovering)


def test_crash_at_every_interruption_point_pointer_write_failure_unpublished_exit(
    tmp_path, monkeypatch
):
    slot_swap = _ss()
    probe = Probe()
    real_publish = publish_live

    def failing_publish(slot: Path, generation: str) -> None:
        if generation == "B":
            raise OSError("pointer write failed before replace")
        real_publish(slot, generation)

    monkeypatch.setattr(slot_swap, "publish_live", failing_publish)
    _install_probe(monkeypatch, probe)
    baseline = _setup(tmp_path / "baseline")
    baseline_rec = Recorder()
    probe.begin()
    result = _swap_with_probe(baseline, baseline_rec, probe)
    total = probe.count
    baseline_labels = list(probe.labels)
    probe.active = False
    assert result["stage"] == "aborted"
    assert _record(baseline)["stage"] == "aborted"
    assert baseline_rec.stages() == ["intent", "aborted"]
    assert total > 10
    pointer_at = baseline_labels.index("pointer_before")
    assert baseline_labels[pointer_at - 1] == "written_pointer"
    assert "write_before" in baseline_labels[pointer_at:]
    assert "audit" in baseline_labels[pointer_at:]
    for index in range(1, total + 1):
        env = _setup(tmp_path / f"case{index}")
        rec = Recorder()
        probe.begin(index)
        with pytest.raises(_Crash):
            _swap_with_probe(env, rec, probe)
        probe.active = False
        _resume_with_probe(env, rec, probe)
        first = _snapshot(env, rec)
        _resume_with_probe(env, rec, probe)
        second = _snapshot(env, rec)
        assert first == second
        _assert_terminal_consistent(env, rec, {"idle", "aborted"})
        if _record(env)["stage"] == "aborted":
            assert rec.stages() == ["intent", "aborted"]
            _assert_audit_order(rec)


# ---------------------------------------------------------------- 반려 지적 회귀 시험


def test_slot_path_representation_uses_same_pointer_write_target(tmp_path, monkeypatch):
    slot_swap = _ss()
    project = tmp_path / "project"
    project.mkdir()
    (project / ".gitignore").write_text("LIVE.local\n", encoding="utf-8")
    registry = project / "registry"
    env = _setup(registry, gens=("A", "B", "C"), git_marker=False)
    assert active_generation_id(env.slot) == "A"
    assert (env.slot / "LIVE.local").read_text(encoding="utf-8").strip() == "A"
    assert not (env.slot / "LIVE").exists()

    def interrupted_load(slot: Path, model_name: str) -> str:
        del slot, model_name
        raise _Crash("interrupted after publish")

    with pytest.raises(_Crash):
        slot_swap.swap_generation(
            env.slot.resolve(),
            model_name=MODEL_NAME,
            evidence=_evidence(env),
            required_files=REQUIRED,
            load_check=interrupted_load,
            record_audit=Recorder(),
            clock=lambda: TS,
        )
    assert _record(env)["stage"] == "published"
    assert active_generation_id(env.slot) == "B"
    monkeypatch.chdir(registry)
    resume_rec = Recorder()
    first_result = slot_swap.resume_swap(
        Path("slot"),
        model_name=MODEL_NAME,
        required_files=REQUIRED,
        load_check=_default_load,
        record_audit=resume_rec,
        clock=lambda: TS,
    )
    assert first_result["stage"] == "rolled_back"
    assert active_generation_id(env.slot) == "A"
    assert (env.slot / "LIVE.local").read_text(encoding="utf-8").strip() == "A"
    first = (
        _record(env)["stage"],
        active_generation_id(env.slot),
        resume_rec.call_count,
        (env.slot / RECORD_NAME).read_text(encoding="utf-8"),
    )
    second_result = slot_swap.resume_swap(
        Path("slot"),
        model_name=MODEL_NAME,
        required_files=REQUIRED,
        load_check=_default_load,
        record_audit=resume_rec,
        clock=lambda: TS,
    )
    second = (
        _record(env)["stage"],
        active_generation_id(env.slot),
        resume_rec.call_count,
        (env.slot / RECORD_NAME).read_text(encoding="utf-8"),
    )
    assert second_result["stage"] == "rolled_back"
    assert first == second

    project2 = tmp_path / "project2"
    project2.mkdir()
    registry2 = project2 / "registry"
    env2 = _setup(registry2, gens=("A", "B"), git_marker=False)
    assert (env2.slot / "LIVE").read_text(encoding="utf-8").strip() == "A"
    (project2 / ".gitignore").write_text("LIVE.local\n", encoding="utf-8")
    monkeypatch.chdir(registry2)
    swap_rec = Recorder()
    swapped = slot_swap.swap_generation(
        Path("slot"),
        model_name=MODEL_NAME,
        evidence=_evidence(env2),
        required_files=REQUIRED,
        load_check=_default_load,
        record_audit=swap_rec,
        clock=lambda: TS,
    )
    assert swapped["stage"] == "promoted"
    assert (env2.slot / "LIVE").read_text(encoding="utf-8").strip() == "A"
    assert (env2.slot / "LIVE.local").read_text(encoding="utf-8").strip() == "B"
    assert active_generation_id(env2.slot) == "B"


def test_async_audit_receiver_is_rejected_before_pending_removed(tmp_path):
    slot_swap = _ss()
    for kind in ("async_def", "coroutine_return"):
        env = _setup(tmp_path / kind, gens=("A", "B"))
        if kind == "async_def":

            async def async_receiver(event: dict[str, Any]) -> None:
                del event

            receiver: Any = async_receiver
        else:

            def coroutine_receiver(event: dict[str, Any]) -> Any:
                del event

                async def never_run() -> None:
                    return None

                return never_run()

            receiver = coroutine_receiver
        with pytest.raises(slot_swap.AuditRecordingError):
            _swap(env, receiver)
        assert active_generation_id(env.slot) == "A"
        assert slot_swap._written_pointer_name(env.slot) == "A"
        record = _record(env)
        assert record["stage"] == "aborted"
        assert [event["stage"] for event in record["audit_pending"]] == ["intent", "aborted"]
        normal = Recorder()
        resumed = _resume(env, normal)
        assert resumed["stage"] == "aborted"
        assert normal.stages() == ["intent", "aborted"]
        assert _record(env)["audit_pending"] == []
        _assert_terminal_consistent(env, normal, {"aborted"})


def test_generator_audit_receivers_are_rejected_before_pending_removed(tmp_path):
    slot_swap = _ss()
    for kind in ("async_generator", "generator"):
        env = _setup(tmp_path / kind, gens=("A", "B"))
        entered = {"value": False}
        if kind == "async_generator":

            async def receiver(event: dict[str, Any], _entered: dict[str, bool] = entered) -> Any:
                del event
                _entered["value"] = True
                yield True

        else:

            def receiver(event: dict[str, Any], _entered: dict[str, bool] = entered) -> Any:
                del event
                _entered["value"] = True
                yield True

        with pytest.raises(slot_swap.AuditRecordingError):
            _swap(env, receiver)
        assert entered["value"] is False
        assert active_generation_id(env.slot) == "A"
        assert slot_swap._written_pointer_name(env.slot) == "A"
        record = _record(env)
        assert record["stage"] == "aborted"
        assert [event["stage"] for event in record["audit_pending"]] == ["intent", "aborted"]
        normal = Recorder()
        resumed = _resume(env, normal)
        assert resumed["stage"] == "aborted"
        assert normal.stages() == ["intent", "aborted"]
        assert _record(env)["audit_pending"] == []
        second = _resume(env, normal)
        assert second["stage"] == "aborted"
        assert normal.stages() == ["intent", "aborted"]
        _assert_terminal_consistent(env, normal, {"aborted"})


def test_audit_receiver_accepts_only_none_or_true(tmp_path):
    slot_swap = _ss()
    for index, returned in enumerate((False, {}, 1, 0, "ok", [])):
        env = _setup(tmp_path / f"case{index}", gens=("A", "B"))

        def receiver(event: dict[str, Any], value: Any = returned) -> Any:
            del event
            return value

        with pytest.raises(slot_swap.AuditRecordingError):
            _swap(env, receiver)
        record = _record(env)
        assert record["stage"] == "aborted"
        assert active_generation_id(env.slot) == "A"
        assert [event["stage"] for event in record["audit_pending"]] == ["intent", "aborted"]
    accepted_env = _setup(tmp_path / "true", gens=("A", "B"))

    def accepting(event: dict[str, Any]) -> bool:
        del event
        return True

    assert _swap(accepted_env, accepting)["stage"] == "promoted"
    assert _record(accepted_env)["audit_pending"] == []


def _assert_event_sequence_ordered(recorder: Recorder) -> None:
    pairs = [(event["attempt"], event["seq"]) for event in recorder.events]
    assert pairs == sorted(pairs)
    by_attempt: dict[int, list[int]] = {}
    for attempt, seq in pairs:
        by_attempt.setdefault(attempt, []).append(seq)
    for seqs in by_attempt.values():
        assert seqs == list(range(1, len(seqs) + 1))


def _recovery_snapshot(env: SimpleNamespace, recorder: Recorder) -> tuple[Any, ...]:
    slot_swap = _ss()
    record = _record(env)
    return (
        slot_swap._written_pointer_name(env.slot),
        active_generation_id(env.slot),
        record["stage"],
        (env.slot / RECORD_NAME).read_text(encoding="utf-8"),
        [(event["attempt"], event["seq"], event["stage"]) for event in recorder.events],
        slot_swap.serving_usability(env.slot, required_files=REQUIRED),
    )


def test_repeated_recovery_frees_pending_audit_before_next_transition(tmp_path):
    slot_swap = _ss()
    env = _setup(tmp_path, gens=("A", "B", "C"))
    setup_rec = Recorder()
    assert _swap(env, setup_rec)["stage"] == "promoted"
    assert _rollback(env, setup_rec)["stage"] == "rolled_back"
    base_record = _record(env)
    candidate_checksum = env.infos["C"]["content_checksum"]
    target_size = slot_swap.RECORD_MAX_BYTES - 5600

    def serialized_size(count: int) -> int:
        history = [f"1{i:063x}" for i in range(1, count + 1)]
        trial = dict(base_record)
        trial["rolled_back_checksums"] = history
        _reseal(trial)
        raw = json.dumps(trial, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
        return len(raw.encode("utf-8"))

    low, high = 0, 30000
    while low < high:
        mid = (low + high + 1) // 2
        if serialized_size(mid) <= target_size:
            low = mid
        else:
            high = mid - 1
    history = [f"1{i:063x}" for i in range(1, low + 1)]
    assert candidate_checksum not in set(history)
    record = dict(base_record)
    record["rolled_back_checksums"] = history
    _reseal(record)
    _write_raw_record(env, record)

    recorder = Recorder()
    audit_down = {"on": False}

    def receiver(event: dict[str, Any]) -> None:
        if audit_down["on"]:
            raise RuntimeError("audit unavailable")
        recorder(event)

    def flaky_load(slot: Path, model_name: str) -> str:
        current = _default_load(slot, model_name)
        if current == "A":
            return "B"
        return current

    promoted = slot_swap.swap_generation(
        env.slot,
        model_name=MODEL_NAME,
        evidence=_evidence(env, "A", "C"),
        required_files=REQUIRED,
        load_check=flaky_load,
        record_audit=receiver,
        clock=lambda: TS,
    )
    assert promoted["stage"] == "promoted"
    audit_down["on"] = True
    for attempt in range(5):
        action = slot_swap.rollback_to_previous if attempt == 0 else slot_swap.resume_swap
        with pytest.raises(slot_swap.RollbackFailedError):
            action(
                env.slot,
                model_name=MODEL_NAME,
                required_files=REQUIRED,
                load_check=flaky_load,
                record_audit=receiver,
                clock=lambda: TS,
            )
    preserved = _record(env)
    assert preserved["stage"] in {"rolling_back", "rollback_failed"}
    assert preserved["rolled_back_checksums"][: len(history)] == history
    assert candidate_checksum in preserved["rolled_back_checksums"]
    assert preserved["audit_pending"]
    assert len((env.slot / RECORD_NAME).read_bytes()) <= slot_swap.RECORD_MAX_BYTES

    audit_down["on"] = False
    recovered = slot_swap.resume_swap(
        env.slot,
        model_name=MODEL_NAME,
        required_files=REQUIRED,
        load_check=_default_load,
        record_audit=receiver,
        clock=lambda: TS,
    )
    assert recovered["stage"] == "rolled_back"
    assert active_generation_id(env.slot) == "A"
    final_record = _record(env)
    assert final_record["stage"] == "rolled_back"
    assert final_record["audit_pending"] == []
    assert final_record["rolled_back_checksums"][: len(history)] == history
    assert candidate_checksum in final_record["rolled_back_checksums"]
    assert len((env.slot / RECORD_NAME).read_bytes()) <= slot_swap.RECORD_MAX_BYTES
    usage = slot_swap.serving_usability(env.slot, required_files=REQUIRED)
    assert usage["usable"] is True
    assert usage["generation"] == "A"
    _assert_event_sequence_ordered(recorder)
    first = _recovery_snapshot(env, recorder)
    again = slot_swap.resume_swap(
        env.slot,
        model_name=MODEL_NAME,
        required_files=REQUIRED,
        load_check=_default_load,
        record_audit=receiver,
        clock=lambda: TS,
    )
    assert again["stage"] == "rolled_back"
    second = _recovery_snapshot(env, recorder)
    assert first == second


def _prepare_capacity_limit_recovery_state(
    root: Path,
) -> tuple[SimpleNamespace, Recorder, list[str]]:
    slot_swap = _ss()
    env = _setup(root, gens=("A", "B", "C"))
    setup_rec = Recorder()
    assert _swap(env, setup_rec)["stage"] == "promoted"
    assert _rollback(env, setup_rec)["stage"] == "rolled_back"
    base_record = _record(env)
    target_size = slot_swap.RECORD_MAX_BYTES - 5600

    def serialized_size(count: int) -> int:
        history = [f"1{i:063x}" for i in range(1, count + 1)]
        trial = dict(base_record)
        trial["rolled_back_checksums"] = history
        _reseal(trial)
        raw = json.dumps(trial, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
        return len(raw.encode("utf-8"))

    low, high = 0, 30000
    while low < high:
        mid = (low + high + 1) // 2
        if serialized_size(mid) <= target_size:
            low = mid
        else:
            high = mid - 1
    history = [f"1{i:063x}" for i in range(1, low + 1)]
    record = dict(base_record)
    record["rolled_back_checksums"] = history
    _reseal(record)
    _write_raw_record(env, record)

    recorder = Recorder()
    audit_down = {"on": False}

    def receiver(event: dict[str, Any]) -> None:
        if audit_down["on"]:
            raise RuntimeError("audit unavailable")
        recorder(event)

    def flaky_load(slot: Path, model_name: str) -> str:
        current = _default_load(slot, model_name)
        if current == "A":
            return "B"
        return current

    promoted = slot_swap.swap_generation(
        env.slot,
        model_name=MODEL_NAME,
        evidence=_evidence(env, "A", "C"),
        required_files=REQUIRED,
        load_check=flaky_load,
        record_audit=receiver,
        clock=lambda: TS,
    )
    assert promoted["stage"] == "promoted"
    audit_down["on"] = True
    for attempt in range(5):
        action = slot_swap.rollback_to_previous if attempt == 0 else slot_swap.resume_swap
        with pytest.raises(slot_swap.RollbackFailedError):
            action(
                env.slot,
                model_name=MODEL_NAME,
                required_files=REQUIRED,
                load_check=flaky_load,
                record_audit=receiver,
                clock=lambda: TS,
            )
    prepared = _record(env)
    assert prepared["stage"] in {"rolling_back", "rollback_failed"}
    assert prepared["audit_pending"]
    assert len((env.slot / RECORD_NAME).read_bytes()) <= slot_swap.RECORD_MAX_BYTES
    return env, recorder, history


def _clone_slot_env(template_env: SimpleNamespace, root: Path) -> SimpleNamespace:
    slot = root / "slot"
    shutil.copytree(template_env.slot, slot)
    return SimpleNamespace(
        slot=slot,
        dirs={gid: slot / "generations" / gid for gid in ("A", "B", "C")},
        infos=template_env.infos,
        root=root,
    )


def test_crash_at_every_capacity_preflush_interruption_point(tmp_path, monkeypatch):
    slot_swap = _ss()
    probe = Probe()
    _install_probe(monkeypatch, probe)
    preflush_calls = {"count": 0}
    original_flush = slot_swap._flush_audit

    def observing_flush(ctx: Any, record: Any) -> None:
        if sys._getframe(1).f_code.co_name == "_recovery_transition":
            preflush_calls["count"] += 1
        return original_flush(ctx, record)

    monkeypatch.setattr(slot_swap, "_flush_audit", observing_flush)
    template_env, template_rec, history = _prepare_capacity_limit_recovery_state(
        tmp_path / "template"
    )
    prepared_record = _record(template_env)
    expected_history = list(prepared_record["rolled_back_checksums"])
    assert history == expected_history[: len(history)]
    assert template_env.infos["C"]["content_checksum"] == expected_history[-1]
    prepared_events = list(template_rec.events)

    baseline_env = _clone_slot_env(template_env, tmp_path / "baseline")
    baseline_rec = Recorder()
    for event in prepared_events:
        baseline_rec(event)
    preflush_calls["count"] = 0
    probe.begin()
    baseline_result = _resume_with_probe(baseline_env, baseline_rec, probe)
    total = probe.count
    probe.active = False
    assert preflush_calls["count"] >= 1
    assert total > 10
    assert baseline_result["stage"] == "rolled_back"
    baseline_record = _record(baseline_env)
    assert baseline_record["audit_pending"] == []
    assert baseline_record["rolled_back_checksums"] == expected_history
    assert [event["seq"] for event in baseline_rec.events] == list(
        range(1, baseline_record["audit_seq"] + 1)
    )
    baseline_snapshot = _recovery_snapshot(baseline_env, baseline_rec)

    for index in range(1, total + 1):
        env = _clone_slot_env(template_env, tmp_path / f"case{index}")
        rec = Recorder()
        for event in prepared_events:
            rec(event)
        probe.begin(index)
        with pytest.raises(_Crash):
            _resume_with_probe(env, rec, probe)
        probe.active = False
        first_result = _resume_with_probe(env, rec, probe)
        first = _recovery_snapshot(env, rec)
        second_result = _resume_with_probe(env, rec, probe)
        second = _recovery_snapshot(env, rec)
        assert first_result["stage"] == "rolled_back"
        assert second_result["stage"] == "rolled_back"
        assert first == baseline_snapshot
        assert second == baseline_snapshot
        record = _record(env)
        assert record["stage"] == "rolled_back"
        assert record["audit_pending"] == []
        assert record["rolled_back_checksums"] == expected_history
        assert active_generation_id(env.slot) == "A"
        usage = slot_swap.serving_usability(env.slot, required_files=REQUIRED)
        assert usage == {"usable": True, "reason": "", "generation": "A"}
        _assert_event_sequence_ordered(rec)
        assert [event["seq"] for event in rec.events] == list(range(1, record["audit_seq"] + 1))
        keys = [event["audit_key"] for event in rec.events]
        assert len(keys) == len(set(keys))


def test_crash_at_every_interruption_point_rollback_failed_after_rolled_back(tmp_path, monkeypatch):
    slot_swap = _ss()
    probe = Probe()
    _install_probe(monkeypatch, probe)
    baseline, baseline_rec = _interrupted_published_env(tmp_path / "baseline", probe)
    probe.begin()
    with pytest.raises(slot_swap.RollbackFailedError):
        _rollback_with_probe(baseline, baseline_rec, probe, fail_verify_after_rolled_back=True)
    total = probe.count
    probe.active = False
    assert total > 10
    assert _record(baseline)["stage"] == "rollback_failed"
    baseline_stages = baseline_rec.stages()
    assert baseline_stages[-2:] == ["rolled_back", "rollback_failed"]

    for index in range(1, total + 1):
        env, rec = _interrupted_published_env(tmp_path / f"case{index}", probe)
        probe.begin(index)
        with pytest.raises(_Crash):
            _rollback_with_probe(env, rec, probe, fail_verify_after_rolled_back=True)
        probe.active = False
        _resume_with_probe(env, rec, probe)
        first = _recovery_snapshot(env, rec)
        _resume_with_probe(env, rec, probe)
        second = _recovery_snapshot(env, rec)
        assert first == second
        record = _record(env)
        assert record["stage"] == "rolled_back"
        assert active_generation_id(env.slot) == "A"
        assert record["audit_pending"] == []
        usage = slot_swap.serving_usability(env.slot, required_files=REQUIRED)
        assert usage["usable"] is True
        assert usage["generation"] == "A"
        _assert_event_sequence_ordered(rec)
        _assert_terminal_consistent(env, rec, {"rolled_back"})


# ---------------------------------------------------------------- 전수 주입 시험


def _fault_path_key(path: object) -> str | None:
    if isinstance(path, int):
        return None
    try:
        raw = os.fspath(path)
    except TypeError:
        return None
    if isinstance(raw, bytes):
        try:
            raw = os.fsdecode(raw)
        except UnicodeDecodeError:
            return None
    return os.path.normcase(os.path.abspath(raw))


class _SlotFaultInjector:
    """슬롯 안 파일 접근을 한 지점씩 실패시키는 시험용 주입기입니다."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self._state: dict[str, Any] = {
            "on": False,
            "n": 0,
            "at": -1,
            "slot": "",
            "hit": None,
            "bad": None,
            "mode": "once",
            "errno": errno.EIO,
        }
        originals = {
            name: getattr(os, name)
            for name in ("stat", "lstat", "open", "listdir", "scandir", "replace")
        }
        original_io_open = io.open
        for name, original in originals.items():
            monkeypatch.setattr(os, name, self._os_wrapper(name, original))

        def wrapped_open(path: object = ".", *args: Any, **kwargs: Any) -> Any:
            self._maybe_fail("open", path)
            return original_io_open(path, *args, **kwargs)

        monkeypatch.setattr(io, "open", wrapped_open)
        monkeypatch.setattr(builtins, "open", wrapped_open)

    def _os_wrapper(self, name: str, original: Any) -> Any:
        def wrapper(path: object = ".", *args: Any, **kwargs: Any) -> Any:
            self._maybe_fail(name, path)
            return original(path, *args, **kwargs)

        return wrapper

    def _maybe_fail(self, kind: str, path: object) -> None:
        state = self._state
        if not state["on"]:
            return
        key = _fault_path_key(path)
        if key is None or not key.startswith(state["slot"] + os.sep):
            return
        if state["bad"] == key:
            raise OSError(state["errno"], "주입", key)
        index = state["n"]
        state["n"] += 1
        if index != state["at"]:
            return
        frame = sys._getframe(2)
        location = "?"
        while frame is not None:
            parts = Path(frame.f_code.co_filename).parts
            if len(parts) >= 3 and parts[-3:-1] == ("src", "ml"):
                location = f"{Path(frame.f_code.co_filename).name}:{frame.f_lineno}"
                break
            frame = frame.f_back
        state["hit"] = (kind, key, location)
        if state["mode"] == "path":
            state["bad"] = key
        raise OSError(state["errno"], "주입", key)

    def arm(self, slot: Path, *, index: int, mode: str, error: int) -> None:
        self._state.update(
            on=True,
            n=0,
            at=index,
            slot=os.path.normcase(os.path.abspath(str(slot))),
            hit=None,
            bad=None,
            mode=mode,
            errno=error,
        )

    def disarm(self) -> None:
        self._state.update(on=False, bad=None)

    @property
    def hit(self) -> tuple[str, str, str] | None:
        return self._state["hit"]


class _PathErrorPatch:
    """지정한 파일에 대한 os 함수 호출만 장애로 바꿉니다."""

    def __init__(
        self,
        monkeypatch: pytest.MonkeyPatch,
        name: str,
        target: Path,
        *,
        error: int = errno.EIO,
    ) -> None:
        self.calls = 0
        self.enabled = True
        self._original = getattr(os, name)
        self._target = _fault_path_key(target)
        self._error = error

        def wrapper(path: object = ".", *args: Any, **kwargs: Any) -> Any:
            if self.enabled and _fault_path_key(path) == self._target:
                self.calls += 1
                raw = os.fspath(path) if not isinstance(path, int) else str(path)
                raise OSError(error, "주입", raw)
            return self._original(path, *args, **kwargs)

        monkeypatch.setattr(os, name, wrapper)

    def disable(self) -> None:
        self.enabled = False


def _fault_relative_parts(slot: Path, hit_path: str) -> tuple[str, ...]:
    slot_text = os.path.normcase(os.path.abspath(str(slot)))
    relative = os.path.relpath(hit_path, slot_text)
    return Path(relative).parts


def _is_pointer_or_record_fault(slot: Path, hit_path: str) -> bool:
    parts = _fault_relative_parts(slot, hit_path)
    if len(parts) != 1:
        return False
    name = parts[0]
    if name in ("LIVE", "LIVE.local", RECORD_NAME):
        return True
    if name.startswith(".LIVE") and name.endswith(".tmp"):
        return True
    return name.startswith(f".{RECORD_NAME}.") and name.endswith(".tmp")


def _is_generation_folder_fault(slot: Path, hit_path: str, generation: str) -> bool:
    parts = _fault_relative_parts(slot, hit_path)
    return len(parts) >= 3 and parts[0] == "generations" and parts[1] == generation


def _prepare_fault_work_env(template: SimpleNamespace, work_root: Path) -> SimpleNamespace:
    work_root.mkdir(parents=True, exist_ok=True)
    slot = work_root / "slot"
    shutil.copytree(template.slot, slot)
    return SimpleNamespace(
        slot=slot,
        dirs={gid: slot / "generations" / gid for gid in template.dirs},
        infos=template.infos,
        root=work_root,
    )


def _reset_fault_slot(template: SimpleNamespace, env: SimpleNamespace) -> None:
    for entry in list(env.slot.iterdir()):
        if entry.name == "generations":
            continue
        if entry.is_dir():
            shutil.rmtree(entry)
        else:
            entry.unlink()
    for entry in template.slot.iterdir():
        if entry.name == "generations":
            continue
        destination = env.slot / entry.name
        if entry.is_dir():
            shutil.copytree(entry, destination)
        else:
            shutil.copyfile(entry, destination)


def _template_mid_crash(template: SimpleNamespace) -> None:
    slot_swap = _ss()
    original_change = slot_swap._change_pointer

    def crash_after_change(*args: Any, **kwargs: Any) -> None:
        original_change(*args, **kwargs)
        raise _Crash

    template_slot_swap = slot_swap
    template_slot_swap._change_pointer = crash_after_change
    try:
        with pytest.raises(_Crash):
            _swap(template, Recorder())
    finally:
        template_slot_swap._change_pointer = original_change
    record = _record(template)
    assert record["stage"] == "intent"
    assert active_generation_id(template.slot) == "B"


@pytest.mark.parametrize("scenario", ["swap", "rollback", "resume", "init"])
@pytest.mark.parametrize("git_marker", [False, True], ids=["plain", "git"])
@pytest.mark.parametrize("mode", ["once", "path"])
@pytest.mark.parametrize("error_name", ["EIO", "EACCES"])
def test_fault_injection_every_file_access_point(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    scenario: str,
    git_marker: bool,
    mode: str,
    error_name: str,
) -> None:
    slot_swap = _ss()
    error = getattr(errno, error_name)
    base = tmp_path.resolve()
    injector = _SlotFaultInjector(monkeypatch)

    template = _setup(base / "template", git_marker=git_marker)
    if scenario == "rollback":
        _swap(template, Recorder())
        assert _record(template)["stage"] == "promoted"
    elif scenario == "resume":
        _template_mid_crash(template)
    elif scenario == "init":
        _swap(template, Recorder())
        _rollback(template, Recorder())
        assert _record(template)["stage"] == "rolled_back"

    def run_operation(env: SimpleNamespace, recorder: Recorder) -> None:
        if scenario == "swap":
            _swap(env, recorder)
        elif scenario == "rollback":
            _rollback(env, recorder)
        elif scenario == "resume":
            _resume(env, recorder)
        else:
            slot_swap.initialize_slot(env.slot, required_files=REQUIRED, clock=lambda: TS)

    env = _prepare_fault_work_env(template, base / "work")
    record_path = env.slot / RECORD_NAME
    index = 0
    points = 0
    while True:
        assert index < 5000, "주입 지점 탐색이 끝나지 않았습니다"
        _reset_fault_slot(template, env)
        before_bytes = record_path.read_bytes()
        before_record = json.loads(before_bytes)
        history_before = len(before_record["rolled_back_checksums"])
        recorder = Recorder()
        injector.arm(env.slot, index=index, mode=mode, error=error)
        try:
            with suppress(Exception):
                run_operation(env, recorder)
        finally:
            injector.disarm()
        hit = injector.hit
        if hit is None:
            break
        points += 1
        index += 1

        if scenario == "init":
            assert record_path.read_bytes() == before_bytes, (
                f"초기화가 기존 기록을 바꿨습니다: {hit}"
            )
            with pytest.raises(slot_swap.SlotSwapError):
                slot_swap.initialize_slot(env.slot, required_files=REQUIRED, clock=lambda: TS)
            assert record_path.read_bytes() == before_bytes
        else:
            first = _resume(env, recorder)
            second = _resume(env, recorder)
            record = _record(env)
            assert first == second, f"두 번째 재개 결과가 다릅니다: {hit}"
            assert record["audit_pending"] == [], f"대기 감사가 남았습니다: {hit}"
            usage = slot_swap.serving_usability(env.slot, required_files=REQUIRED)
            assert usage["usable"] is True, f"장애 제거 뒤 서빙이 막혔습니다: {hit} {usage}"
            expected_generation = "B" if record["stage"] == "promoted" else "A"
            assert active_generation_id(env.slot) == expected_generation, (
                f"기록 단계와 실제 세대가 다릅니다: {hit} {record['stage']}"
            )
            if (
                record["stage"] == "rolled_back"
                and len(record["rolled_back_checksums"]) == history_before
            ):
                if _is_generation_folder_fault(
                    env.slot, hit[1], str(record["candidate_generation"])
                ):
                    pytest.fail(f"후보 세대 파일 실패가 이력 없이 복귀했습니다: {hit}")
                if scenario != "resume":
                    assert _is_pointer_or_record_fault(env.slot, hit[1]), (
                        f"이력 없이 이전 세대로 돌아간 실패 파일이 포인터나 기록이 아닙니다: {hit}"
                    )

    assert points > 0, "주입된 지점이 없습니다"
    assert injector.hit is None
    if scenario == "init":
        fresh = _setup(base / "fresh", git_marker=git_marker, initialize=False)
        created = slot_swap.initialize_slot(fresh.slot, required_files=REQUIRED, clock=lambda: TS)
        assert created["stage"] == "idle"


def test_pointer_lstat_io_error_is_not_treated_as_missing_pointer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    slot_swap = _ss()
    env = _setup(tmp_path, git_marker=True)
    recorder = Recorder()
    original_change = slot_swap._change_pointer

    def crash_after_change(*args: Any, **kwargs: Any) -> None:
        original_change(*args, **kwargs)
        raise _Crash

    monkeypatch.setattr(slot_swap, "_change_pointer", crash_after_change)
    with pytest.raises(_Crash):
        _swap(env, recorder)
    monkeypatch.setattr(slot_swap, "_change_pointer", original_change)
    assert _record(env)["stage"] == "intent"
    assert active_generation_id(env.slot) == "B"
    (env.slot / "LIVE").write_text("A\n", encoding="utf-8")

    patch = _PathErrorPatch(monkeypatch, "lstat", env.slot / "LIVE.local")
    before = (env.slot / RECORD_NAME).read_bytes()
    for operation in (_resume, _rollback):
        with pytest.raises(slot_swap.UnexpectedPointerError):
            operation(env, recorder)
        assert patch.calls >= 1
        assert (env.slot / RECORD_NAME).read_bytes() == before
        assert _record(env)["stage"] == "intent"
        assert active_generation_id(env.slot) == "B"
        patch.disable()  # 첫 번째 시도 뒤 장애를 없애 두 번째 함수 확인
        patch.enabled = True
    patch.disable()
    result = _resume(env, recorder)
    assert result["stage"] == "rolled_back"
    assert active_generation_id(env.slot) == "A"
    assert slot_swap.serving_usability(env.slot, required_files=REQUIRED)["usable"] is True


@pytest.mark.parametrize("state", ["rolled_back", "published_with_pending_audit"])
def test_initialize_slot_record_lstat_io_error_keeps_existing_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, state: str
) -> None:
    slot_swap = _ss()
    env = _setup(tmp_path / "slot", git_marker=True)
    if state == "rolled_back":
        _swap(env, Recorder())
        _rollback(env, Recorder())
    else:
        _prepare_published(env)
    record_path = env.slot / RECORD_NAME
    before_bytes = record_path.read_bytes()
    before = json.loads(before_bytes)
    assert before["attempt"] >= 0

    patch = _PathErrorPatch(monkeypatch, "lstat", record_path)
    with pytest.raises(slot_swap.SwapRecordError):
        slot_swap.initialize_slot(env.slot, required_files=REQUIRED, clock=lambda: TS)
    patch.disable()
    assert patch.calls >= 1
    assert record_path.read_bytes() == before_bytes
    after = json.loads(record_path.read_bytes())
    assert after["slot_id"] == before["slot_id"]
    assert after["attempt"] == before["attempt"]
    assert after["rolled_back_checksums"] == before["rolled_back_checksums"]
    assert after["audit_pending"] == before["audit_pending"]
    with pytest.raises(slot_swap.SlotSwapError):
        slot_swap.initialize_slot(env.slot, required_files=REQUIRED, clock=lambda: TS)
    assert record_path.read_bytes() == before_bytes

    fresh = _setup(tmp_path / "fresh", git_marker=True, initialize=False)
    created = slot_swap.initialize_slot(fresh.slot, required_files=REQUIRED, clock=lambda: TS)
    assert created["stage"] == "idle"
    empty_hash = dict(before)
    empty_hash["attempt"] = before["attempt"] + 1
    empty_hash["record_hash"] = ""
    with pytest.raises(slot_swap.SwapRecordError):
        slot_swap._write_record(env.slot, empty_hash)
    assert record_path.read_bytes() == before_bytes


def test_candidate_metadata_io_error_records_failure_history(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    slot_swap = _ss()
    env = _setup(tmp_path, git_marker=True)
    metadata_path = env.dirs["B"] / "metadata.json"
    original_stat = os.stat
    state = {"on": False}

    def failing_stat(path: object = ".", *args: Any, **kwargs: Any) -> Any:
        if state["on"] and _fault_path_key(path) == _fault_path_key(metadata_path):
            raw = os.fspath(path) if not isinstance(path, int) else str(path)
            raise OSError(errno.EIO, "주입", raw)
        return original_stat(path, *args, **kwargs)

    monkeypatch.setattr(os, "stat", failing_stat)

    def load_after_arming(slot: Path, model_name: str) -> str:
        resolved = _default_load(slot, model_name)
        if resolved == "B":
            state["on"] = True
        return resolved

    recorder = Recorder()
    result = _swap(env, recorder, load=load_after_arming)
    assert result["stage"] == "rolled_back"
    candidate_checksum = env.infos["B"]["content_checksum"]
    assert candidate_checksum in result["rolled_back_checksums"]
    assert "rolled_back" in recorder.stages()
    assert active_generation_id(env.slot) == "A"
    assert _record(env)["audit_pending"] == []
    assert slot_swap.serving_usability(env.slot, required_files=REQUIRED)["usable"] is True
    state["on"] = False
    with pytest.raises(slot_swap.EvidenceError):
        _swap(env, recorder, load=_default_load)


def test_previous_metadata_io_error_marks_rollback_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    slot_swap = _ss()
    env = _setup(tmp_path, git_marker=True)
    _swap(env, Recorder())
    metadata_path = env.dirs["A"] / "metadata.json"
    original_stat = os.stat
    state = {"on": False}

    def failing_stat(path: object = ".", *args: Any, **kwargs: Any) -> Any:
        if state["on"] and _fault_path_key(path) == _fault_path_key(metadata_path):
            raw = os.fspath(path) if not isinstance(path, int) else str(path)
            raise OSError(errno.EIO, "주입", raw)
        return original_stat(path, *args, **kwargs)

    monkeypatch.setattr(os, "stat", failing_stat)

    def load_after_arming(slot: Path, model_name: str) -> str:
        resolved = _default_load(slot, model_name)
        if resolved == "A":
            state["on"] = True
        return resolved

    recorder = Recorder()
    with pytest.raises(slot_swap.RollbackFailedError):
        _rollback(env, recorder, load=load_after_arming)
    failed_record = _record(env)
    assert failed_record["stage"] == "rollback_failed"
    assert "rollback_failed" in recorder.stages()
    assert "rolled_back" not in recorder.stages()
    state["on"] = False
    resumed = _resume(env, recorder)
    assert resumed["stage"] == "rolled_back"
    assert env.infos["B"]["content_checksum"] in resumed["rolled_back_checksums"]
    assert active_generation_id(env.slot) == "A"
    assert _record(env)["audit_pending"] == []
    assert slot_swap.serving_usability(env.slot, required_files=REQUIRED)["usable"] is True


def _assert_failed_candidate_preserved(env: SimpleNamespace, rec: Recorder) -> None:
    slot_swap = _ss()
    _assert_terminal_consistent(env, rec, {"rolled_back"})
    assert _record(env)["rolled_back_checksums"] == [env.infos["B"]["content_checksum"]]
    assert slot_swap._written_pointer_name(env.slot) == "A"
    assert active_generation_id(env.slot) == "A"
    _assert_event_sequence_ordered(rec)
    before = _snapshot(env, rec)
    with pytest.raises(slot_swap.EvidenceError):
        _swap(env, rec)
    assert _resume(env, rec) == _resume(env, rec) == _record(env)
    assert _snapshot(env, rec) == before


def test_metadata_loss_with_both_pointers_after_load(tmp_path):
    slot_swap = _ss()
    env = _setup_pointer_layout(tmp_path, "both")
    rec = Recorder()
    metadata = env.dirs["B"] / "metadata.json"
    original = metadata.read_bytes()
    observed = []

    def load(slot: Path, model_name: str) -> str:
        current = _default_load(slot, model_name)
        if current == "B":
            metadata.unlink()
            observed.append((slot_swap._written_pointer_name(slot), active_generation_id(slot)))
        return current

    try:
        result = _swap(env, rec, load=load)
    except slot_swap.UnexpectedPointerError as exc:
        raise AssertionError("후보 메타데이터 소실을 포인터 변경으로 처리했습니다") from exc
    assert observed == [("B", "A")]
    assert result["stage"] == "rolled_back"
    assert rec.stages() == ["intent", "published", "rolling_back", "rolled_back"]
    metadata.write_bytes(original)
    _assert_failed_candidate_preserved(env, rec)


@pytest.mark.parametrize("error", [errno.EIO, errno.EACCES])
@pytest.mark.parametrize("generation", ["A", "B"])
def test_final_metadata_stat_error(tmp_path, monkeypatch, generation, error):
    slot_swap = _ss()
    env = _setup_pointer_layout(tmp_path, "both")
    rec = Recorder()
    rollback = generation == "A"
    if rollback:
        assert _swap(env, rec)["stage"] == "promoted"
    stage = "rolling_back" if rollback else "promoted"
    check_name = "_verified_load" if rollback else "_generation_info"
    original_check = getattr(slot_swap, check_name)
    original_stat = Path.stat
    metadata = (env.dirs[generation] / "metadata.json").resolve()
    armed = False
    hits = []

    def arm_after_check(ctx, generation_id, checksum):
        nonlocal armed
        ok = original_check(ctx, generation_id, checksum)
        if ok and generation_id == generation and _record(env)["stage"] == stage:
            armed = True
        return ok

    def fail_once(path: Path, *args: Any, **kwargs: Any):
        if armed and not hits and path == metadata:
            hits.append(path)
            raise OSError(error, "최종 확인 장애", os.fspath(path))
        return original_stat(path, *args, **kwargs)

    monkeypatch.setattr(slot_swap, check_name, arm_after_check)
    monkeypatch.setattr(Path, "stat", fail_once)
    try:
        if rollback:
            with pytest.raises(slot_swap.RollbackFailedError):
                _rollback(env, rec)
        else:
            assert _swap(env, rec)["stage"] == "rolled_back"
    except slot_swap.UnexpectedPointerError as exc:
        raise AssertionError("최종 메타데이터 접근 오류를 포인터 변경으로 처리했습니다") from exc
    assert hits == [metadata]
    stages = ["intent", "published", "promoted", "rolling_back"]
    if rollback:
        failed = _record(env)
        assert failed["stage"] == "rollback_failed"
        assert failed["audit_pending"] == []
        assert rec.stages() == [*stages, "rollback_failed"]
        assert slot_swap.serving_usability(env.slot, required_files=REQUIRED)["usable"] is False
        assert _resume(env, rec)["stage"] == "rolled_back"
        stages.extend(["rollback_failed", "rolling_back"])
    assert rec.stages() == [*stages, "rolled_back"]
    _assert_failed_candidate_preserved(env, rec)


def _inject_slot_io_once(monkeypatch, env, boundary, target, error):
    """실제 공개·해석 함수 내부에서 지정한 파일 접근만 한 번 실패시킵니다."""
    slot_swap = _ss()
    original = getattr(slot_swap, boundary)
    slot = env.slot.resolve()
    temporary = target == ".LIVE_*.tmp"
    operation = "write_text" if temporary else "stat"
    access = getattr(Path, operation)
    hits = []

    def fail_once(path, *args, **kwargs):
        matches = path.parent == slot and path.match(target) if temporary else path == slot / target
        if not hits and matches:
            hits.append(path)
            raise OSError(error, "슬롯 파일 접근 실패", os.fspath(path))
        return access(path, *args, **kwargs)

    def invoke(*args, **kwargs):
        with monkeypatch.context() as patch:
            patch.setattr(Path, operation, fail_once)
            return original(*args, **kwargs)

    monkeypatch.setattr(slot_swap, boundary, invoke)
    return hits


@pytest.mark.parametrize("error", [errno.EIO, errno.EACCES])
@pytest.mark.parametrize("temporary", [False, True])
def test_publish_live_io_failure_before_replace(tmp_path, monkeypatch, temporary, error):
    slot_swap = _ss()
    env = _setup_pointer_layout(tmp_path, "both")
    rec = Recorder()
    target = ".LIVE_*.tmp" if temporary else Path("generations", "B", "metadata.json")
    hits = _inject_slot_io_once(monkeypatch, env, "publish_live", target, error)
    result = _swap(env, rec)
    assert len(hits) == 1
    assert result == _record(env)
    assert result["stage"] == "aborted"
    assert result["rolled_back_checksums"] == (
        [] if temporary else [env.infos["B"]["content_checksum"]]
    )
    assert slot_swap._written_pointer_name(env.slot) == active_generation_id(env.slot) == "A"
    assert rec.stages() == ["intent", "aborted"]
    _assert_terminal_consistent(env, rec, {"aborted"})
    before = _snapshot(env, rec)
    assert _resume(env, rec) == _resume(env, rec) == result
    assert _snapshot(env, rec) == before
    if temporary:
        assert _swap(env, rec)["stage"] == "promoted"
        _assert_terminal_consistent(env, rec, {"promoted"})
    else:
        with pytest.raises(slot_swap.EvidenceError):
            _swap(env, rec)
        assert _snapshot(env, rec) == before


@pytest.mark.parametrize("error", [errno.EIO, errno.EACCES])
@pytest.mark.parametrize(
    "target", ["LIVE", "LIVE.local", Path("generations", "B", "metadata.json")]
)
@pytest.mark.parametrize("pending", [False, True])
def test_promoted_resume_resolver_io_failure(tmp_path, monkeypatch, pending, target, error):
    slot_swap = _ss()
    env = _setup_pointer_layout(tmp_path, "live_only" if target == "LIVE" else "both")
    rec = Recorder(fail_on_call=2 if pending else None)
    if pending:
        with pytest.raises(slot_swap.AuditRecordingError):
            _swap(env, rec)
    else:
        assert _swap(env, rec)["stage"] == "promoted"
    assert bool(_record(env)["audit_pending"]) == pending
    before = _snapshot(env, rec)
    hits = _inject_slot_io_once(monkeypatch, env, "active_generation_id", target, error)
    if target in ("LIVE", "LIVE.local"):
        with pytest.raises(slot_swap.UnexpectedPointerError):
            _resume(env, rec)
        assert len(hits) == 1
        assert _snapshot(env, rec) == before
        assert _record(env)["rolled_back_checksums"] == []
        assert _resume(env, rec)["stage"] == "promoted"
        after = _snapshot(env, rec)
        assert _resume(env, rec) == _record(env)
        assert _snapshot(env, rec) == after
        assert rec.stages() == ["intent", "published", "promoted"]
        _assert_terminal_consistent(env, rec, {"promoted"})
    else:
        assert _resume(env, rec)["stage"] == "rolled_back"
        assert len(hits) == 1
        assert rec.stages() == ["intent", "published", "promoted", "rolling_back", "rolled_back"]
        _assert_failed_candidate_preserved(env, rec)


@pytest.mark.parametrize("error", [errno.EIO, errno.EACCES])
@pytest.mark.parametrize("target", ["LIVE", "LIVE.local", RECORD_NAME, "explicit"])
def test_load_check_slot_io_failure(tmp_path, target, error):
    slot_swap = _ss()
    env = _setup_pointer_layout(tmp_path, "both")
    rec = Recorder()

    def load(slot, model_name):
        current = _default_load(slot, model_name)
        if current == "B":
            if target == "explicit":
                raise slot_swap.UnexpectedPointerError("포인터 접근 실패")
            raise OSError(error, "슬롯 접근 실패", os.fspath(slot / target))
        return current

    expected = (
        slot_swap.SwapRecordError if target == RECORD_NAME else slot_swap.UnexpectedPointerError
    )
    with pytest.raises(expected):
        _swap(env, rec, load=load)
    assert _record(env)["stage"] == "published"
    assert _resume(env, rec)["stage"] == "rolled_back"
    before = _snapshot(env, rec)
    assert _resume(env, rec)["rolled_back_checksums"] == []
    assert _snapshot(env, rec) == before
    assert _swap(env, rec)["stage"] == "promoted"
    _assert_terminal_consistent(env, rec, {"promoted"})
