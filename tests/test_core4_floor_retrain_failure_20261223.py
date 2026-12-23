"""코어4 하한율 재학습 실패 세대 정리와 백업 스냅숏 복구 검증."""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from pathlib import Path


def _write_generation(
    slot: Path,
    version: str,
    *,
    model_bytes: bytes = b"fake-model",
    cutoff: str = "2026-11-16T13:34:45",
) -> Path:
    gen = slot / "generations" / version
    gen.mkdir(parents=True, exist_ok=True)
    (gen / "model.bin").write_bytes(model_bytes)
    (gen / "metadata.json").write_text(
        json.dumps(
            {
                "model_name": "servc_core4_floor_v1",
                "version": version,
                "type": "floor_excess_joblib",
                "model_file": "model.bin",
                "training_cutoff": cutoff,
                "training_rows": 10,
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return gen


def _make_slot(tmp_path: Path, *, base_version: str = "v_base") -> Path:
    from src.ml import promotion

    slot = tmp_path / "servc_core4_floor_v1"
    _write_generation(slot, base_version)
    promotion.publish_live(slot, base_version)
    return slot


def _slot_snapshot(slot: Path) -> dict[str, bytes]:
    return {
        path.relative_to(slot).as_posix(): path.read_bytes()
        for path in sorted(slot.rglob("*"))
        if path.is_file()
    }


def test_trainer_failure_removes_only_new_partial_generation_and_keeps_existing_tree(tmp_path):
    import pytest

    from src.ml.core4_floor_retrain import run_core4_floor_retrain

    slot = _make_slot(tmp_path)
    _write_generation(slot, "v_other_complete", model_bytes=b"other-complete")
    existing_partial = slot / "generations" / "v_existing_partial"
    existing_partial.mkdir(parents=True)
    (existing_partial / "model.bin").write_bytes(b"existing-partial")
    before = _slot_snapshot(slot)

    partial = slot / "generations" / "v_new_partial"

    def trainer(**kwargs):
        partial.mkdir(parents=True, exist_ok=True)
        (partial / "model.bin").write_bytes(b"new-partial")
        raise RuntimeError("train crashed")

    with pytest.raises(RuntimeError, match="train crashed"):
        run_core4_floor_retrain(
            slot_dir=slot,
            enabled=True,
            now=datetime(2026, 12, 23, 8, 30, tzinfo=UTC),
            session=object(),
            trainer=trainer,
            collector=lambda **_kwargs: {},
        )

    assert not partial.exists()
    assert existing_partial.exists()
    assert _slot_snapshot(slot) == before


def test_trainer_without_metadata_cleans_generation_and_keeps_existing_tree(tmp_path):
    import pytest

    from src.ml.core4_floor_retrain import run_core4_floor_retrain

    slot = _make_slot(tmp_path)
    before = _slot_snapshot(slot)
    partial = slot / "generations" / "v_missing_metadata"

    def trainer(**kwargs):
        partial.mkdir(parents=True, exist_ok=True)
        (partial / "model.bin").write_bytes(b"model-without-metadata")
        return {
            "version": "v_missing_metadata",
            "generation_dir": partial,
            "training_rows": 10,
        }

    with pytest.raises(FileNotFoundError, match="메타데이터"):
        run_core4_floor_retrain(
            slot_dir=slot,
            enabled=True,
            now=datetime(2026, 12, 23, 8, 30, tzinfo=UTC),
            session=object(),
            trainer=trainer,
            collector=lambda **_kwargs: {},
        )

    assert not partial.exists()
    assert _slot_snapshot(slot) == before


def test_cleanup_failure_preserves_original_training_exception_and_logs(
    tmp_path, monkeypatch, caplog
):
    import pytest

    from src.ml import core4_floor_retrain
    from src.ml.core4_floor_retrain import run_core4_floor_retrain

    slot = _make_slot(tmp_path)
    partial = slot / "generations" / "v_cleanup_fails"

    class BrokenShutil:
        @staticmethod
        def rmtree(path, *args, **kwargs):
            raise OSError(f"cannot remove {path}")

    monkeypatch.setattr(core4_floor_retrain, "shutil", BrokenShutil)
    caplog.set_level(logging.WARNING, logger=core4_floor_retrain.__name__)

    def trainer(**kwargs):
        partial.mkdir(parents=True, exist_ok=True)
        (partial / "model.bin").write_bytes(b"partial")
        raise ValueError("training exploded")

    with pytest.raises(ValueError, match="training exploded") as excinfo:
        run_core4_floor_retrain(
            slot_dir=slot,
            enabled=True,
            now=datetime(2026, 12, 23, 8, 30, tzinfo=UTC),
            session=object(),
            trainer=trainer,
            collector=lambda **_kwargs: {},
        )

    assert str(excinfo.value) == "training exploded"
    assert partial.exists()
    assert any(
        "정리하지 못했습니다" in record.getMessage() and "cannot remove" in record.getMessage()
        for record in caplog.records
    )


def test_rollback_without_previous_generation_restores_backup_snapshot_content(tmp_path):
    from src.ml import core4_floor_retrain, promotion

    model_root = tmp_path / "model_files"
    slot = model_root / "servc_core4_floor_v1"
    backup_root = slot / ".backups"
    backup = backup_root / "servc_core4_floor_v1"
    base_version = "v_backup_base"
    candidate_version = "v_candidate"

    _write_generation(slot, candidate_version, model_bytes=b"candidate-model")
    promotion.publish_live(slot, candidate_version)

    backup.mkdir(parents=True)
    (backup / "metadata.json").write_text(
        json.dumps(
            {
                "model_name": "servc_core4_floor_v1",
                "version": base_version,
                "type": "floor_excess_joblib",
                "model_file": "model.bin",
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (backup / "model.bin").write_bytes(b"backup-model-bytes")
    audit_path = tmp_path / "audit.jsonl"

    result = core4_floor_retrain._rollback_to_previous(
        slot,
        backup_root=backup_root,
        previous_generation_id=base_version,
        candidate_version=candidate_version,
        reason="post_promotion_anomaly",
        audit_path=audit_path,
    )

    assert result["status"] == "rolled_back"
    assert result["restored_strategy"] == "backup_snapshot"
    assert result["restored_version"] == base_version

    restored_id = promotion.active_generation_id(slot)
    assert restored_id
    assert restored_id != base_version
    assert restored_id != candidate_version
    restored_dir = slot / "generations" / restored_id
    assert (restored_dir / "model.bin").read_bytes() == b"backup-model-bytes"
    restored_metadata = json.loads((restored_dir / "metadata.json").read_text(encoding="utf-8"))
    assert restored_metadata["version"] == base_version
    assert (slot / "generations" / candidate_version / "model.bin").read_bytes() == (
        b"candidate-model"
    )
    assert (backup / "model.bin").read_bytes() == b"candidate-model"
    audit_entries = [
        json.loads(line) for line in audit_path.read_text(encoding="utf-8").splitlines() if line
    ]
    assert any(
        entry.get("details", {}).get("restored_strategy") == "backup_snapshot"
        for entry in audit_entries
    )
