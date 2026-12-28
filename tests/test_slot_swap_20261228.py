"""슬롯 교체 엔진의 중단 재개, 잠금, 무결성, 복구 시험."""

from __future__ import annotations

import json
import os
import subprocess  # nosec B404 - 시험용 자식 프로세스 실행
import sys
import time
from contextlib import suppress
from pathlib import Path
from typing import Any

import pytest


def _engine() -> Any:
    try:
        from src.ml import slot_swap
    except ImportError as exc:
        raise AssertionError("src/ml/slot_swap.py 구현이 필요합니다") from exc
    return slot_swap


@pytest.fixture
def signing(monkeypatch: pytest.MonkeyPatch) -> Any:
    from src.app.core.config import settings

    monkeypatch.setattr(settings, "MODEL_MANIFEST_SIGNING_KEY", "slot-swap-test-key")
    monkeypatch.setattr(settings, "ENVIRONMENT", "development")
    return settings


def _make_generation(slot: Path, gen_id: str, *, marker: bytes = b"") -> Path:
    from src.ml.model_integrity import write_manifest

    gen_dir = slot / "generations" / gen_id
    gen_dir.mkdir(parents=True, exist_ok=True)
    metadata = {"version": gen_id, "model_name": "servc_core4_floor_v1"}
    (gen_dir / "metadata.json").write_text(json.dumps(metadata), encoding="utf-8")
    (gen_dir / "model.bin").write_bytes(b"point-" + gen_id.encode() + marker)
    (gen_dir / "model_q05.bin").write_bytes(b"quantile-" + gen_id.encode() + marker)
    write_manifest(gen_dir)
    return gen_dir


def _set_pointer(slot: Path, generation: str, *, local: bool) -> None:
    if local:
        (slot / ".gitignore").write_text("LIVE.local\n", encoding="utf-8")
        (slot / "LIVE.local").write_text(f"{generation}\n", encoding="utf-8")
    else:
        (slot / "LIVE").write_text(f"{generation}\n", encoding="utf-8")


def _setup_slot(
    root: Path,
    generations: tuple[str, ...] = ("genA", "genB"),
    *,
    local: bool = False,
) -> Path:
    slot = root / "slot"
    slot.mkdir(parents=True, exist_ok=True)
    for index, gen_id in enumerate(generations):
        _make_generation(slot, gen_id, marker=bytes([index]))
    _set_pointer(slot, generations[0], local=local)
    return slot


def _evidence(slot: Path, previous: str, candidate: str, **overrides: Any) -> dict[str, Any]:
    slot_swap = _engine()
    prev_info = slot_swap.verify_generation(slot, previous)
    cand_info = slot_swap.verify_generation(slot, candidate)
    evidence: dict[str, Any] = {
        "champion_generation": previous,
        "champion_checksum": prev_info["content_checksum"],
        "challenger_generation": candidate,
        "challenger_checksum": cand_info["content_checksum"],
        "sample_hash": "sample-hash",
        "code_commit": "abc123",
        "decided_at": "2026-12-28T00:00:00+00:00",
        "verdict": "approved",
        "stats_summary": {"pairs": 200, "mae": 1.0},
    }
    evidence.update(overrides)
    return evidence


class _Audit:
    def __init__(self) -> None:
        self.entries: dict[str, dict[str, Any]] = {}
        self.calls: list[dict[str, Any]] = []

    def __call__(self, entry: dict[str, Any]) -> None:
        self.calls.append(dict(entry))
        self.entries[str(entry["audit_key"])] = dict(entry)

    def results(self) -> list[str]:
        return sorted(str(entry["result"]) for entry in self.entries.values())


def _constant_clock() -> str:
    return "2026-12-28T00:00:00+00:00"


def _current(slot: Path) -> str:
    from src.ml.promotion import active_generation_id

    return active_generation_id(slot)


def _read_record(slot: Path) -> dict[str, Any]:
    return json.loads((slot / "slot_swap_record.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    ("mode", "local", "write_live"),
    [("local_only", True, False), ("live_only", False, False), ("both", True, True)],
)
def test_pointer_resolution_after_swap(
    signing: Any,
    tmp_path: Path,
    mode: str,
    local: bool,
    write_live: bool,
) -> None:
    slot_swap = _engine()
    from src.ml.serving_tree import resolve_serving_tree

    slot = _setup_slot(tmp_path, local=local)
    if write_live:
        (slot / "LIVE").write_text("genA\n", encoding="utf-8")
    manifest_before = (slot / "generations" / "genB" / "artifact_manifest.json").read_bytes()
    audit = _Audit()
    result = slot_swap.swap_generation(
        slot,
        model_name="servc_core4_floor_v1",
        evidence=_evidence(slot, "genA", "genB"),
        load_check=lambda _slot, _name: "genB",
        record_audit=audit,
        clock=_constant_clock,
    )
    assert result["stage"] == "promoted"
    assert _current(slot) == "genB"
    assert resolve_serving_tree(slot) == slot / "generations" / "genB"
    record = _read_record(slot)
    assert record["stage"] == "promoted"
    assert record["attempt"] == 1
    assert record["audit_recorded"] is True
    assert (
        slot / "generations" / "genB" / "artifact_manifest.json"
    ).read_bytes() == manifest_before
    assert (slot / "generations" / "genA").is_dir()
    assert audit.results() == ["promoted"]
    usability = slot_swap.serving_usability(slot, model_name="servc_core4_floor_v1")
    assert usability["usable"] is True
    assert usability["generation"] == "genB"


def test_swap_rejects_stale_evidence_and_wrong_checksum(signing: Any, tmp_path: Path) -> None:
    slot_swap = _engine()
    slot = _setup_slot(tmp_path, ("genA", "genB", "genC"))
    audit = _Audit()
    slot_swap.swap_generation(
        slot,
        model_name="m",
        evidence=_evidence(slot, "genA", "genB"),
        load_check=lambda _slot, _name: "genB",
        record_audit=audit,
        clock=_constant_clock,
    )
    with pytest.raises(slot_swap.EvidenceError):
        slot_swap.swap_generation(
            slot,
            model_name="m",
            evidence=_evidence(slot, "genA", "genC"),
            load_check=lambda _slot, _name: "genC",
            record_audit=audit,
            clock=_constant_clock,
        )
    assert _current(slot) == "genB"
    wrong = _evidence(slot, "genB", "genC", challenger_checksum="0" * 64)
    with pytest.raises(slot_swap.EvidenceError):
        slot_swap.swap_generation(
            slot,
            model_name="m",
            evidence=wrong,
            load_check=lambda _slot, _name: "genC",
            record_audit=audit,
            clock=_constant_clock,
        )
    assert _current(slot) == "genB"
    assert _read_record(slot)["attempt"] == 1
    assert audit.results() == ["promoted"]


def test_evidence_fields_and_verdict_required(signing: Any, tmp_path: Path) -> None:
    slot_swap = _engine()
    slot = _setup_slot(tmp_path)
    audit = _Audit()
    missing = _evidence(slot, "genA", "genB")
    missing.pop("sample_hash")
    with pytest.raises(slot_swap.EvidenceError):
        slot_swap.swap_generation(
            slot,
            model_name="m",
            evidence=missing,
            load_check=lambda _slot, _name: "genB",
            record_audit=audit,
            clock=_constant_clock,
        )
    rejected = _evidence(slot, "genA", "genB", verdict="rejected")
    with pytest.raises(slot_swap.EvidenceError):
        slot_swap.swap_generation(
            slot,
            model_name="m",
            evidence=rejected,
            load_check=lambda _slot, _name: "genB",
            record_audit=audit,
            clock=_constant_clock,
        )
    assert _current(slot) == "genA"
    assert not (slot / "slot_swap_record.json").exists()
    assert audit.calls == []


def test_two_real_processes_only_one_swaps(signing: Any, tmp_path: Path) -> None:
    slot = _setup_slot(tmp_path)
    evidence_path = tmp_path / "evidence.json"
    evidence_path.write_text(json.dumps(_evidence(slot, "genA", "genB")), encoding="utf-8")
    child_code = """
import json, sys, time
from pathlib import Path
from src.ml import slot_swap
slot = Path(sys.argv[1])
evidence = json.loads(Path(sys.argv[2]).read_text(encoding="utf-8"))
model = sys.argv[3]
out = Path(sys.argv[4])
delay = float(sys.argv[5])
sys.stdin.readline()
def load_check(slot_path, model_name):
    time.sleep(delay)
    return evidence["challenger_generation"]
try:
    result = slot_swap.swap_generation(
        slot,
        model_name=model,
        evidence=evidence,
        load_check=load_check,
        record_audit=lambda entry: None,
        clock=lambda: "2026-12-28T00:00:00+00:00",
    )
    payload = {"status": "ok", "stage": result["stage"]}
except slot_swap.SlotLockError:
    payload = {"status": "locked", "stage": ""}
except Exception as exc:
    payload = {"status": type(exc).__name__, "stage": str(exc)[:120]}
out.write_text(json.dumps(payload), encoding="utf-8")
"""
    root = Path(__file__).resolve().parent.parent
    outs = [tmp_path / "out1.json", tmp_path / "out2.json"]
    procs = [
        subprocess.Popen(  # noqa: S603 - 고정된 시험 스크립트만 실행합니다
            [
                sys.executable,
                "-c",
                child_code,
                str(slot),
                str(evidence_path),
                "m",
                str(out),
                "0.6",
            ],
            cwd=str(root),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for out in outs
    ]
    time.sleep(0.2)
    for proc in procs:
        assert proc.stdin is not None
        proc.stdin.write("go\n")
        proc.stdin.flush()
        proc.stdin.close()
    for proc in procs:
        _stdout, stderr = proc.communicate(timeout=30)
        assert proc.returncode == 0, stderr
    payloads = [json.loads(out.read_text(encoding="utf-8")) for out in outs]
    statuses = sorted(str(item["status"]) for item in payloads)
    assert statuses == ["locked", "ok"], payloads
    assert _current(slot) == "genB"
    assert _read_record(slot)["attempt"] == 1


def test_swap_rolls_back_on_load_check_mismatch_or_exception(
    signing: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    slot_swap = _engine()
    cases = ["other", "previous", "raises"]
    for case in cases:
        slot = _setup_slot(tmp_path / case, ("genA", "genB", "genC"))
        audit = _Audit()

        def load_check(slot_path: Path, model_name: str, case: str = case) -> str:
            del model_name
            current = _current(slot_path)
            if current == "genB":
                if case == "raises":
                    raise RuntimeError("load failed")
                if case == "other":
                    return "genC"
                return "genA"
            return current

        result = slot_swap.swap_generation(
            slot,
            model_name="m",
            evidence=_evidence(slot, "genA", "genB"),
            load_check=load_check,
            record_audit=audit,
            clock=_constant_clock,
        )
        assert result["stage"] == "rolled_back"
        assert _current(slot) == "genA"
        record = _read_record(slot)
        assert record["stage"] == "rolled_back"
        assert record["audit_recorded"] is True
        assert "genB" in record["rolled_back_generations"]
        assert record["rolled_back_candidates"][0]["generation"] == "genB"
        assert audit.results() == ["rolled_back"]
        assert slot_swap.serving_usability(slot)["usable"] is True
        with pytest.raises(slot_swap.EvidenceError):
            slot_swap.swap_generation(
                slot,
                model_name="m",
                evidence=_evidence(slot, "genA", "genB"),
                load_check=lambda _slot, _name: "genB",
                record_audit=audit,
                clock=_constant_clock,
            )
        assert _current(slot) == "genA"
        assert audit.results() == ["rolled_back"]


def test_resume_after_rollback_failed_completes_recovery(signing: Any, tmp_path: Path) -> None:
    slot_swap = _engine()
    slot = _setup_slot(tmp_path)
    audit = _Audit()
    slot_swap.swap_generation(
        slot,
        model_name="m",
        evidence=_evidence(slot, "genA", "genB"),
        load_check=lambda slot_path, _name: _current(slot_path),
        record_audit=audit,
        clock=_constant_clock,
    )
    model_a = slot / "generations" / "genA" / "model.bin"
    original = model_a.read_bytes()
    model_a.unlink()
    with pytest.raises(slot_swap.RollbackFailedError):
        slot_swap.rollback_to_previous(
            slot,
            model_name="m",
            load_check=lambda slot_path, _name: _current(slot_path),
            record_audit=audit,
            clock=_constant_clock,
        )
    record = _read_record(slot)
    assert record["stage"] == "rollback_failed"
    assert record["usage_blocked"] is True
    assert _current(slot) == "genB"
    assert slot_swap.serving_usability(slot)["usable"] is False
    model_a.write_bytes(original)
    resumed = slot_swap.resume_swap(
        slot,
        model_name="m",
        load_check=lambda slot_path, _name: _current(slot_path),
        record_audit=audit,
        clock=_constant_clock,
    )
    assert resumed["stage"] == "rolled_back"
    assert _current(slot) == "genA"
    record = _read_record(slot)
    assert record["stage"] == "rolled_back"
    assert record["audit_recorded"] is True
    assert record["usage_blocked"] is False
    assert slot_swap.serving_usability(slot)["usable"] is True
    calls_after = len(audit.calls)
    again = slot_swap.resume_swap(
        slot,
        model_name="m",
        load_check=lambda slot_path, _name: _current(slot_path),
        record_audit=audit,
        clock=_constant_clock,
    )
    assert again["stage"] == "rolled_back"
    assert len(audit.calls) == calls_after


def test_manual_rollback_returns_to_previous_generation(signing: Any, tmp_path: Path) -> None:
    slot_swap = _engine()
    slot = _setup_slot(tmp_path)
    audit = _Audit()
    slot_swap.swap_generation(
        slot,
        model_name="m",
        evidence=_evidence(slot, "genA", "genB"),
        load_check=lambda slot_path, _name: _current(slot_path),
        record_audit=audit,
        clock=_constant_clock,
    )
    result = slot_swap.rollback_to_previous(
        slot,
        model_name="m",
        load_check=lambda slot_path, _name: _current(slot_path),
        record_audit=audit,
        clock=_constant_clock,
    )
    assert result["stage"] == "rolled_back"
    assert _current(slot) == "genA"
    record = _read_record(slot)
    assert record["stage"] == "rolled_back"
    assert record["audit_recorded"] is True
    assert "genB" in record["rolled_back_generations"]
    assert (slot / "generations" / "genA").is_dir()
    assert (slot / "generations" / "genB").is_dir()
    assert audit.results() == ["promoted", "rolled_back"]
    assert slot_swap.serving_usability(slot)["usable"] is True


def test_audit_failure_marks_unrecorded_and_blocks_new_swap(signing: Any, tmp_path: Path) -> None:
    slot_swap = _engine()
    slot = _setup_slot(tmp_path)
    failing_audit = _Audit()

    def fail_audit(entry: dict[str, Any]) -> None:
        failing_audit(entry)
        raise RuntimeError("audit write failed")

    with pytest.raises(slot_swap.AuditRecordingError):
        slot_swap.swap_generation(
            slot,
            model_name="m",
            evidence=_evidence(slot, "genA", "genB"),
            load_check=lambda _slot, _name: "genB",
            record_audit=fail_audit,
            clock=_constant_clock,
        )
    record = _read_record(slot)
    assert record["stage"] == "promoted"
    assert record["audit_recorded"] is False
    assert _current(slot) == "genB"
    assert slot_swap.serving_usability(slot)["usable"] is False
    with pytest.raises(slot_swap.UnfinishedAttemptError):
        slot_swap.swap_generation(
            slot,
            model_name="m",
            evidence=_evidence(slot, "genA", "genB"),
            load_check=lambda _slot, _name: "genB",
            record_audit=_Audit(),
            clock=_constant_clock,
        )
    audit = _Audit()
    resumed = slot_swap.resume_swap(
        slot,
        model_name="m",
        load_check=lambda _slot, _name: "genB",
        record_audit=audit,
        clock=_constant_clock,
    )
    assert resumed["stage"] == "promoted"
    assert resumed["audit_recorded"] is True
    assert audit.calls[0]["attempt"] == record["attempt"]
    assert len(audit.calls) == 1
    assert slot_swap.serving_usability(slot)["usable"] is True


def test_resume_requires_call_before_new_swap_and_handles_intent_after_publish(
    signing: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    slot_swap = _engine()
    slot = _setup_slot(tmp_path)
    audit = _Audit()
    real_publish = slot_swap.publish_live

    def publish_then_raise(slot_path: Path, generation_id: str) -> None:
        real_publish(slot_path, generation_id)
        raise RuntimeError("crash after pointer write")

    monkeypatch.setattr(slot_swap, "publish_live", publish_then_raise)
    with pytest.raises(RuntimeError):
        slot_swap.swap_generation(
            slot,
            model_name="m",
            evidence=_evidence(slot, "genA", "genB"),
            load_check=lambda _slot, _name: "genB",
            record_audit=audit,
            clock=_constant_clock,
        )
    assert _read_record(slot)["stage"] == "intent"
    assert _current(slot) == "genB"
    monkeypatch.setattr(slot_swap, "publish_live", real_publish)
    with pytest.raises(slot_swap.UnfinishedAttemptError):
        slot_swap.swap_generation(
            slot,
            model_name="m",
            evidence=_evidence(slot, "genA", "genB"),
            load_check=lambda _slot, _name: "genB",
            record_audit=audit,
            clock=_constant_clock,
        )
    resumed = slot_swap.resume_swap(
        slot,
        model_name="m",
        load_check=lambda _slot, _name: "genB",
        record_audit=audit,
        clock=_constant_clock,
    )
    assert resumed["stage"] == "promoted"
    assert _current(slot) == "genB"
    assert _read_record(slot)["audit_recorded"] is True
    assert audit.results() == ["promoted"]


def _make_corruption(kind: str):
    def corrupt(gen_dir: Path) -> None:
        manifest = gen_dir / "artifact_manifest.json"
        if kind == "point_missing":
            (gen_dir / "model.bin").unlink()
        elif kind == "point_changed":
            (gen_dir / "model.bin").write_bytes(b"changed-point")
        elif kind == "quantile_missing":
            (gen_dir / "model_q05.bin").unlink()
        elif kind == "quantile_changed":
            (gen_dir / "model_q05.bin").write_bytes(b"changed-quantile")
        elif kind == "metadata_missing":
            (gen_dir / "metadata.json").unlink()
        elif kind == "metadata_changed":
            (gen_dir / "metadata.json").write_text('{"version": "tampered"}', encoding="utf-8")
        elif kind == "manifest_missing":
            manifest.unlink()
        elif kind == "manifest_unreadable":
            manifest.write_text("{broken", encoding="utf-8")
        elif kind == "manifest_changed":
            payload = json.loads(manifest.read_text(encoding="utf-8"))
            payload["files"]["model.bin"]["sha256"] = "0" * 64
            manifest.write_text(json.dumps(payload), encoding="utf-8")
        elif kind == "signature_missing":
            payload = json.loads(manifest.read_text(encoding="utf-8"))
            payload.pop("signature", None)
            manifest.write_text(json.dumps(payload), encoding="utf-8")
        elif kind == "signature_bad":
            payload = json.loads(manifest.read_text(encoding="utf-8"))
            payload["signature"]["value"] = "0" * 64
            manifest.write_text(json.dumps(payload), encoding="utf-8")
        elif kind == "extra_file":
            (gen_dir / "unlisted.bin").write_bytes(b"extra")
        else:
            raise AssertionError(f"unknown corruption: {kind}")

    return corrupt


CORRUPTIONS = [
    "point_missing",
    "point_changed",
    "quantile_missing",
    "quantile_changed",
    "metadata_missing",
    "metadata_changed",
    "manifest_missing",
    "manifest_unreadable",
    "manifest_changed",
    "signature_missing",
    "signature_bad",
    "extra_file",
]


@pytest.mark.parametrize("kind", CORRUPTIONS)
def test_corrupted_generation_never_swaps_or_rolls_back_successfully(
    signing: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
) -> None:
    slot_swap = _engine()
    if kind == "signature_missing":
        monkeypatch.setattr(signing, "ENVIRONMENT", "production")
    slot = _setup_slot(tmp_path / "swap", ("genA", "genB"))
    evidence = _evidence(slot, "genA", "genB")
    manifest_b = (slot / "generations" / "genB" / "artifact_manifest.json").read_bytes()
    _make_corruption(kind)(slot / "generations" / "genB")
    audit = _Audit()
    with pytest.raises(slot_swap.EvidenceError):
        slot_swap.swap_generation(
            slot,
            model_name="m",
            evidence=evidence,
            load_check=lambda _slot, _name: "genB",
            record_audit=audit,
            clock=_constant_clock,
        )
    assert _current(slot) == "genA"
    assert not (slot / "slot_swap_record.json").exists()
    assert audit.calls == []
    if kind not in (
        "manifest_missing",
        "manifest_unreadable",
        "manifest_changed",
        "signature_missing",
        "signature_bad",
    ):
        assert (slot / "generations" / "genB" / "artifact_manifest.json").read_bytes() == manifest_b

    rollback_slot = _setup_slot(tmp_path / "rollback", ("genA", "genB"))
    rollback_audit = _Audit()
    slot_swap.swap_generation(
        rollback_slot,
        model_name="m",
        evidence=_evidence(rollback_slot, "genA", "genB"),
        load_check=lambda slot_path, _name: _current(slot_path),
        record_audit=rollback_audit,
        clock=_constant_clock,
    )
    if kind == "signature_missing":
        monkeypatch.setattr(signing, "ENVIRONMENT", "production")
    else:
        monkeypatch.setattr(signing, "ENVIRONMENT", "development")
    _make_corruption(kind)(rollback_slot / "generations" / "genA")
    with pytest.raises(slot_swap.RollbackFailedError):
        slot_swap.rollback_to_previous(
            rollback_slot,
            model_name="m",
            load_check=lambda slot_path, _name: _current(slot_path),
            record_audit=rollback_audit,
            clock=_constant_clock,
        )
    assert _current(rollback_slot) == "genB"
    record = _read_record(rollback_slot)
    assert record["stage"] == "rollback_failed"
    assert record["usage_blocked"] is True
    assert slot_swap.serving_usability(rollback_slot)["usable"] is False


def test_unreadable_generation_file_and_record_failures(
    signing: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    slot_swap = _engine()
    slot = _setup_slot(tmp_path / "unreadable", ("genA", "genB"))
    evidence = _evidence(slot, "genA", "genB")
    real_sha = slot_swap.sha256_file

    def fail_model_bin(path: Path) -> str:
        if Path(path).name == "model.bin":
            raise OSError("simulated read failure")
        return real_sha(path)

    monkeypatch.setattr(slot_swap, "sha256_file", fail_model_bin)
    with pytest.raises(slot_swap.EvidenceError):
        slot_swap.swap_generation(
            slot,
            model_name="m",
            evidence=evidence,
            load_check=lambda _slot, _name: "genB",
            record_audit=_Audit(),
            clock=_constant_clock,
        )
    monkeypatch.setattr(slot_swap, "sha256_file", real_sha)
    assert _current(slot) == "genA"

    corrupt_slot = _setup_slot(tmp_path / "corrupt_record", ("genA", "genB"))
    record_path = corrupt_slot / "slot_swap_record.json"
    record_path.write_text("{not-json", encoding="utf-8")
    for call in (
        lambda: slot_swap.swap_generation(
            corrupt_slot,
            model_name="m",
            evidence=_evidence(corrupt_slot, "genA", "genB"),
            load_check=lambda _slot, _name: "genB",
            record_audit=_Audit(),
            clock=_constant_clock,
        ),
        lambda: slot_swap.resume_swap(
            corrupt_slot,
            model_name="m",
            load_check=lambda _slot, _name: "genB",
            record_audit=_Audit(),
            clock=_constant_clock,
        ),
        lambda: slot_swap.rollback_to_previous(
            corrupt_slot,
            model_name="m",
            load_check=lambda _slot, _name: "genB",
            record_audit=_Audit(),
            clock=_constant_clock,
        ),
    ):
        with pytest.raises(slot_swap.SwapRecordError):
            call()
        assert _current(corrupt_slot) == "genA"
        assert record_path.read_text(encoding="utf-8") == "{not-json"
    assert slot_swap.serving_usability(corrupt_slot)["usable"] is False

    unreadable_slot = _setup_slot(tmp_path / "unreadable_record", ("genA", "genB"))
    unreadable_path = unreadable_slot / "slot_swap_record.json"
    unreadable_path.mkdir()
    with pytest.raises(slot_swap.SwapRecordError):
        slot_swap.resume_swap(
            unreadable_slot,
            model_name="m",
            load_check=lambda _slot, _name: "genB",
            record_audit=_Audit(),
            clock=_constant_clock,
        )
    assert _current(unreadable_slot) == "genA"
    assert slot_swap.serving_usability(unreadable_slot)["usable"] is False


def test_rolled_back_target_is_not_chosen_again(signing: Any, tmp_path: Path) -> None:
    slot_swap = _engine()
    slot = _setup_slot(tmp_path, ("genA", "genB", "genC"))
    audit = _Audit()

    def load_b_to_a(slot_path: Path, _name: str) -> str:
        current = _current(slot_path)
        return "genA" if current == "genB" else current

    result = slot_swap.swap_generation(
        slot,
        model_name="m",
        evidence=_evidence(slot, "genA", "genB"),
        load_check=load_b_to_a,
        record_audit=audit,
        clock=_constant_clock,
    )
    assert result["stage"] == "rolled_back"
    assert _read_record(slot)["rolled_back_generations"] == ["genB"]
    slot_swap.publish_live(slot, "genB")
    assert _current(slot) == "genB"
    with pytest.raises(slot_swap.RollbackFailedError):
        slot_swap.swap_generation(
            slot,
            model_name="m",
            evidence=_evidence(slot, "genB", "genC"),
            load_check=lambda slot_path, _name: "genX",
            record_audit=audit,
            clock=_constant_clock,
        )
    record = _read_record(slot)
    assert record["stage"] == "rollback_failed"
    assert record["usage_blocked"] is True
    assert "이미 되돌림" in record["blocked_reason"]
    assert _current(slot) == "genC"
    assert slot_swap.serving_usability(slot)["usable"] is False


@pytest.mark.parametrize("scenario", ["promote", "rollback", "manual"])
def test_every_interruption_point_resumes_to_consistent_state(
    signing: Any,
    tmp_path: Path,
    scenario: str,
) -> None:
    slot_swap = _engine()
    full_slot = _setup_slot(tmp_path / "full" / scenario, ("genA", "genB", "genC"))
    counter = {"value": 0}
    real_replace = os.replace

    def run_action(
        slot: Path,
        load: Any,
        audit_cb: Any,
        clock_cb: Any,
    ) -> None:
        if scenario == "manual":
            slot_swap.rollback_to_previous(
                slot,
                model_name="m",
                load_check=load,
                record_audit=audit_cb,
                clock=clock_cb,
            )
            return
        slot_swap.swap_generation(
            slot,
            model_name="m",
            evidence=_evidence(slot, "genA", "genB"),
            load_check=load,
            record_audit=audit_cb,
            clock=clock_cb,
        )

    def count_only(src: str, dst: str) -> None:
        counter["value"] += 1
        real_replace(src, dst)

    def count_clock() -> str:
        counter["value"] += 1
        return _constant_clock()

    def count_load(slot_path: Path, _name: str) -> str:
        counter["value"] += 1
        if scenario == "promote":
            return "genB"
        if scenario == "rollback":
            return "genC"
        return _current(slot_path)

    def count_audit(entry: dict[str, Any]) -> None:
        del entry
        counter["value"] += 1

    if scenario == "manual":
        slot_swap.swap_generation(
            full_slot,
            model_name="m",
            evidence=_evidence(full_slot, "genA", "genB"),
            load_check=lambda slot_path, _name: _current(slot_path),
            record_audit=lambda _entry: None,
            clock=_constant_clock,
        )
    os.replace = count_only
    try:
        with suppress(Exception):
            run_action(full_slot, count_load, count_audit, count_clock)
    finally:
        os.replace = real_replace
    total = counter["value"]
    assert total > 0
    for index in range(1, total + 1):
        slot = _setup_slot(tmp_path / f"case-{scenario}-{index}", ("genA", "genB", "genC"))
        audit = _Audit()
        if scenario == "manual":
            slot_swap.swap_generation(
                slot,
                model_name="m",
                evidence=_evidence(slot, "genA", "genB"),
                load_check=lambda slot_path, _name: _current(slot_path),
                record_audit=audit,
                clock=_constant_clock,
            )
        events = {"count": 0}
        real_replace = os.replace

        def counted_replace(
            src: str,
            dst: str,
            index: int = index,
            events: dict[str, int] = events,
            replace: Any = real_replace,
        ) -> None:
            events["count"] += 1
            if events["count"] == index:
                raise RuntimeError("injected replace")
            replace(src, dst)

        def counted_clock(index: int = index, events: dict[str, int] = events) -> str:
            events["count"] += 1
            if events["count"] == index:
                raise RuntimeError("injected clock")
            return _constant_clock()

        def load_check(
            slot_path: Path,
            _name: str,
            index: int = index,
            events: dict[str, int] = events,
            scenario: str = scenario,
        ) -> str:
            events["count"] += 1
            if events["count"] == index:
                raise RuntimeError("injected load")
            if scenario == "promote":
                return "genB"
            if scenario == "rollback":
                return "genC"
            return _current(slot_path)

        def counted_audit(
            entry: dict[str, Any],
            index: int = index,
            events: dict[str, int] = events,
            audit: _Audit = audit,
        ) -> None:
            events["count"] += 1
            if events["count"] == index:
                raise RuntimeError("injected audit")
            audit(entry)

        os.replace = counted_replace
        try:
            with suppress(Exception):
                run_action(slot, load_check, counted_audit, counted_clock)
        finally:
            os.replace = real_replace
        first = slot_swap.resume_swap(
            slot,
            model_name="m",
            load_check=lambda slot_path, _name: _current(slot_path),
            record_audit=audit,
            clock=_constant_clock,
        )
        calls_after_first = len(audit.calls)
        second = slot_swap.resume_swap(
            slot,
            model_name="m",
            load_check=lambda slot_path, _name: _current(slot_path),
            record_audit=audit,
            clock=_constant_clock,
        )
        assert first["stage"] == second["stage"]
        assert first["result"] == second["result"]
        assert len(audit.calls) == calls_after_first
        assert first["stage"] in ("", "promoted", "rolled_back", "aborted"), (
            index,
            first,
        )
        if first["stage"] == "":
            assert _current(slot) == "genA"
            assert audit.calls == []
            continue
        record = _read_record(slot)
        assert record["stage"] == first["stage"]
        assert record["audit_recorded"] is True
        expected = "genB" if record["stage"] == "promoted" else "genA"
        assert _current(slot) == expected
        assert audit.entries[f"m:{record['attempt']}"]["result"] == record["stage"]
        assert slot_swap.serving_usability(slot)["usable"] is True
