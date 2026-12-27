"""서비스 핵심 4개 업종 범위 선언 게이트 시험 (2026-12-08)."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

BASE = (
    "schema: ORCA_TASK_INTENT_V1\n"
    "role: {role}\n"
    "objective: 대상 과업\n"
    "scope:\n"
    "  - src/app/services/x.py\n"
    "acceptance:\n"
    "  - 대상 동작이 시험으로 확인된다.\n"
    "counterexamples:\n"
    "  - 다른 경로의 판정이 바뀌면 안 된다.\n"
)


def _write(dir_: Path, role: str = "builder", extra: str = "") -> Path:
    dir_.mkdir(parents=True, exist_ok=True)
    path = dir_ / "intent.yaml"
    path.write_text(BASE.format(role=role) + extra, encoding="utf-8")
    return path


def _expand(intent_path: Path, out: Path) -> int:
    import orca_taskctl

    return orca_taskctl.main(["expand", "--intent", str(intent_path), "--out", str(out)])


def test_operational_intent_without_scope_is_rejected(tmp_path, capsys):
    path = _write(tmp_path / ".orca" / "intents")
    assert _expand(path, tmp_path / "cap.yaml") == 2
    err = capsys.readouterr().err
    assert "industry_scope" in err
    assert "파견" in err
    assert not (tmp_path / "cap.yaml").exists()


@pytest.mark.parametrize("role", ["builder", "investigator"])
def test_operational_core4_is_written_to_capsule(tmp_path, role):
    path = _write(tmp_path / ".orca" / "intents", role, 'industry_scope: "core4"\n')
    out = tmp_path / "cap.yaml"
    assert _expand(path, out) == 0
    assert 'industry_scope: "core4"' in out.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "value",
    ["all(판정 엔진 공통 경로라 4개 업종도 같은 코드를 탄다)", "other(사용자 승인 2026-12-08)"],
)
def test_operational_reasoned_scopes_pass(tmp_path, value):
    path = _write(tmp_path / ".orca" / "intents", extra=f'industry_scope: "{value}"\n')
    out = tmp_path / "cap.yaml"
    assert _expand(path, out) == 0
    assert value in out.read_text(encoding="utf-8")


@pytest.mark.parametrize("value", ["all()", "other( )", "전체", "core5"])
def test_malformed_scope_is_rejected_anywhere(tmp_path, value):
    path = _write(tmp_path / "elsewhere", extra=f'industry_scope: "{value}"\n')
    assert _expand(path, tmp_path / "cap.yaml") == 2


def test_operational_reviewer_may_omit_scope(tmp_path):
    extra = "review_checklist:\n  - id: a\n    question: q\n    defect_when: yes\n    how: h\n"
    path = _write(tmp_path / ".orca" / "intents", "reviewer", extra)
    assert _expand(path, tmp_path / "cap.yaml") == 0


def test_non_operational_intent_may_omit_scope(tmp_path):
    path = _write(tmp_path / "fixtures")
    assert _expand(path, tmp_path / "cap.yaml") == 0


def _dispatch_dry_run(intent_path: Path, tmp_path: Path) -> int:
    import orca_taskctl

    return orca_taskctl.main(
        [
            "dispatch",
            "--intent",
            str(intent_path),
            "--capsule-dir",
            str(tmp_path / "capsules"),
            "--dry-run",
            "--json",
            "--skip-skill-receipt",
        ]
    )


def test_operational_dispatch_without_scope_is_rejected(tmp_path, capsys):
    path = _write(tmp_path / ".orca" / "intents")
    assert _dispatch_dry_run(path, tmp_path) == 2
    assert "industry_scope" in capsys.readouterr().err


def test_operational_dispatch_with_core4_passes(tmp_path):
    path = _write(tmp_path / ".orca" / "intents", extra='industry_scope: "core4"\n')
    assert _dispatch_dry_run(path, tmp_path) == 0


def test_coordinator_capsule_declares_reasoned_scope(tmp_path):
    import orca_taskctl

    out = tmp_path / "coord.yaml"
    code = orca_taskctl.main(
        [
            "coordinator-capsule",
            "--slug",
            "core4-test",
            "--objective",
            "병합 범위",
            "--scope",
            "scripts/orca_taskctl.py",
            "--out",
            str(out),
        ]
    )
    assert code == 0
    text = out.read_text(encoding="utf-8")
    assert 'industry_scope: "all(' in text
    assert 'industry_scope: ""' not in text
