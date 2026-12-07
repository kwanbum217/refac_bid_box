from __future__ import annotations

import hashlib
from pathlib import Path

import pytest


def _setup(tmp_path: Path):
    from test_judge_autopilot_20261205 import (
        _autopilot,
        _merge_fact_runner,
        _write_merge_evidence,
    )

    autopilot = _autopilot(tmp_path)
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    autopilot.context["builder"] = {
        "branch": "judge/autopilot/test",
        "worktree": str(candidate),
    }
    autopilot.context["merge"] = {"commit": "merge0001"}
    autopilot._runner = _merge_fact_runner(
        [], worktree=candidate, candidate="cand0001", main="main0001"
    )
    _write_merge_evidence(tmp_path, "cand0001")
    return autopilot, _write_merge_evidence


def test_deploy_verifies_snapshot_after_shared_evidence_is_overwritten(tmp_path: Path):
    autopilot, write_evidence = _setup(tmp_path)
    snapshot = autopilot._snapshot_premerge_evidence("cand0001", "run-one")
    autopilot.context["merge"]["premerge_evidence_snapshot"] = snapshot
    write_evidence(tmp_path, "other-commit")

    facts = autopilot._verify_merge_facts()

    assert facts["candidate_commit"] == "cand0001"


def test_deploy_rejects_modified_snapshot(tmp_path: Path):
    from scripts.judge_autopilot import AutopilotError

    autopilot, _ = _setup(tmp_path)
    snapshot = autopilot._snapshot_premerge_evidence("cand0001", "run-one")
    autopilot.context["merge"]["premerge_evidence_snapshot"] = snapshot
    record = snapshot["files"][".cache/level1_strict_evidence.json"]
    snapshot_path = Path(record["path"])
    with snapshot_path.open("ab") as evidence_file:
        evidence_file.write(b" ")
    assert hashlib.sha256(snapshot_path.read_bytes()).hexdigest() != record["sha256"]

    with pytest.raises(AutopilotError, match="SHA-256"):
        autopilot._verify_merge_facts()


def test_old_merge_state_falls_back_to_shared_evidence(tmp_path: Path):
    autopilot, _ = _setup(tmp_path)

    facts = autopilot._verify_merge_facts()

    assert facts["candidate_commit"] == "cand0001"
