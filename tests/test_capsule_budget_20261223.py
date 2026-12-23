from __future__ import annotations

import json
from pathlib import Path

import pytest

IMPACTED_COMMAND = "python3 scripts/impacted_tests.py --base main --run"
FULL_COMMAND = "uv run pytest tests/ -q -m 'not data_assets'"
REWORK_FIXED_FACT = (
    "반려 사유로 표시하지 않은 부분은 그대로 두고, 합격 기준 목록은 이전 시도와 동일하다."
)


def _capsule_budget(intent: dict, task_id: str) -> int:
    from scripts.orca_taskctl import expand_intent_to_capsule, parse_capsule_scalar

    text = expand_intent_to_capsule(intent, task_id=task_id, run_id="run_test")
    raw = parse_capsule_scalar(text, "time_budget_minutes")
    assert raw is not None
    return int(raw)


def test_time_budget_defaults_and_explicit_value():
    from scripts.orca_taskctl import parse_intent

    assert _capsule_budget({"role": "builder", "scope": ["src/app/services/x.py"]}, "task_b") == 40
    assert _capsule_budget({"role": "investigator", "scope": ["docs/note.md"]}, "task_i") == 40
    reviewer_intent = {
        "role": "reviewer",
        "scope": ["src/app/services/x.py"],
        "review_checklist": [{"id": "r1", "question": "q", "defect_when": "yes", "how": "read"}],
    }
    assert _capsule_budget(reviewer_intent, "task_r") == 25
    assert _capsule_budget({"role": "builder", "time_budget_minutes": 30}, "task_e") == 30
    parsed = parse_intent("role: builder\ntime_budget_minutes: 45\n")
    assert parsed.get("time_budget_minutes") == 45


@pytest.mark.parametrize("bad", ["0", "-5", "abc", "1.5", ""])
def test_time_budget_invalid_values_rejected(bad: str):
    from scripts.orca_taskctl import expand_intent_to_capsule, parse_intent

    with pytest.raises(ValueError):
        parse_intent(f"role: builder\ntime_budget_minutes: {bad}\n")
    with pytest.raises(ValueError):
        expand_intent_to_capsule(
            {"role": "builder", "time_budget_minutes": bad}, task_id="task_bad", run_id="run_t"
        )


def test_builder_default_pytest_uses_impacted_tests_for_normal_risk():
    from scripts.orca_taskctl import resolve_verification_commands

    commands = resolve_verification_commands({}, ["src/app/services/x.py"])
    assert IMPACTED_COMMAND in commands
    assert FULL_COMMAND not in commands

    for risk in ("low", "medium"):
        cmds = resolve_verification_commands({"risk": risk}, ["src/app/services/x.py"])
        assert IMPACTED_COMMAND in cmds
        assert FULL_COMMAND not in cmds


@pytest.mark.parametrize(
    "intent,scope",
    [
        ({"risk": "high"}, ["src/app/services/x.py"]),
        ({"risk": "medium"}, ["src/ml/features.py"]),
        ({"risk": "medium"}, ["src/app/services/method_reclass_rules.py"]),
        ({"risk": "medium"}, ["src/app/migrations/0001_initial.py"]),
    ],
)
def test_high_risk_and_core_floor_keep_full_pytest(intent, scope):
    from scripts.orca_taskctl import resolve_verification_commands

    commands = resolve_verification_commands(intent, scope)
    assert FULL_COMMAND in commands
    assert IMPACTED_COMMAND not in commands


def test_non_builder_roles_keep_full_pytest_and_explicit_commands_win():
    from scripts.orca_taskctl import resolve_verification_commands

    for role in ("reviewer", "investigator", "benchmarker", "documenter"):
        cmds = resolve_verification_commands({"role": role}, ["src/app/services/x.py"], role=role)
        assert FULL_COMMAND in cmds
        assert IMPACTED_COMMAND not in cmds

    explicit = resolve_verification_commands(
        {"verification_commands": [IMPACTED_COMMAND]}, ["src/app/services/x.py"]
    )
    assert explicit == [IMPACTED_COMMAND]


def test_level1_gate_accepts_only_exact_impacted_command():
    import sys

    from scripts.orca_level1_gate import CAP_BACKEND_PYTEST, parse_verification_command

    spec = parse_verification_command(IMPACTED_COMMAND)
    assert spec.provides == frozenset({CAP_BACKEND_PYTEST})
    assert spec.argv == [sys.executable, "scripts/impacted_tests.py", "--base", "main", "--run"]
    assert spec.kind == "raw"

    variants = [
        "python3 scripts/impacted_tests.py --base main --run -q",
        "python3 scripts/impacted_tests.py --base dev --run",
        "python3 scripts/impacted_tests.py --base main",
        "uv run python3 scripts/impacted_tests.py --base main --run",
        "python3 other/impacted_tests.py --base main --run",
    ]
    for variant in variants:
        with pytest.raises(ValueError):
            parse_verification_command(variant)


def test_rework_capsule_attaches_fixed_scope_fact_once_and_keeps_acceptance(tmp_path: Path):
    from scripts.orca_contract import parse_capsule_list
    from scripts.orca_taskctl import create_rework_capsule, expand_intent_to_capsule

    original = expand_intent_to_capsule(
        {
            "role": "builder",
            "scope": ["src/app/services/x.py"],
            "acceptance": ["기존 합격 기준 하나", "기존 합격 기준 둘"],
        },
        task_id="task_orig",
        run_id="run_test",
    )
    acceptance_before = parse_capsule_list(original, "acceptance")
    rework = create_rework_capsule(
        original,
        new_task_id="task_rework",
        new_capsule_path=tmp_path / "capsule.yaml",
        rejection_reason="시험 누락",
        run_id="run_test",
    )
    assert rework.count(REWORK_FIXED_FACT) == 1
    assert parse_capsule_list(rework, "acceptance") == acceptance_before

    second = create_rework_capsule(
        rework,
        new_task_id="task_rework2",
        new_capsule_path=tmp_path / "capsule2.yaml",
        rejection_reason="다시 반려",
        run_id="run_test",
    )
    assert second.count(REWORK_FIXED_FACT) == 1


def _watch_repo(tmp_path: Path, budget_key: str | None) -> tuple[Path, Path]:
    repo = tmp_path / "repo"
    repo.mkdir()
    worktree = tmp_path / "wt"
    worktree.mkdir()
    capsule_dir = repo / ".orca" / "capsules" / "task_budget"
    capsule_dir.mkdir(parents=True)
    capsule_text = 'schema: ORCA_TASK_CAPSULE_V2\nversion: "2.1.0"\nrole: "builder"\n'
    if budget_key is not None:
        capsule_text += f"time_budget_minutes: {budget_key}\n"
    (capsule_dir / "capsule.yaml").write_text(capsule_text, encoding="utf-8")
    receipt_dir = repo / ".orca" / "dispatch_receipts"
    receipt_dir.mkdir(parents=True)
    (receipt_dir / "task_budget.json").write_text(
        json.dumps(
            {
                "task_id": "task_budget",
                "worktree": str(worktree),
                "started_at": 1000.0,
            }
        ),
        encoding="utf-8",
    )
    return repo, worktree


def _patch_watch_worktree(monkeypatch: pytest.MonkeyPatch, worktree: Path) -> None:
    import scripts.orca_worker_watch as watch

    monkeypatch.setattr(watch, "list_worktrees", lambda repo: [("wt", str(worktree), "b")])
    monkeypatch.setattr(watch, "worktree_progress", lambda path, base, lines: (1, 0))
    monkeypatch.setattr(watch, "terminal_map", lambda: {})
    monkeypatch.setattr(watch, "find_forbidden_lockfiles", lambda path, lines: [])
    monkeypatch.setattr(watch, "collect_lingering_sessions", lambda: [])
    monkeypatch.setattr(watch, "collect_unanswered_questions", lambda: [])


def test_watcher_shows_budget_overrun_without_blocking(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    import scripts.orca_worker_watch as watch

    repo, worktree = _watch_repo(tmp_path, "40")
    _patch_watch_worktree(monkeypatch, worktree)
    states = watch.collect(repo, now=1000.0 + 55 * 60)
    assert len(states) == 1
    state = states[0]
    payload = state.as_dict()
    assert payload.get("time_budget_minutes") == 40
    assert payload.get("time_budget_overrun") is True
    assert payload["blocked"] is False
    lines = watch.format_worker_state(state)
    assert any("시간 예산" in line and "초과" in line for line in lines)

    monkeypatch.setattr(watch, "collect", lambda *args, **kwargs: [state])
    assert watch.watch_loop(repo, max_iterations=1, sleep_func=lambda _: None) == 0


def test_watcher_ignores_legacy_capsule_without_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    import scripts.orca_worker_watch as watch

    repo, worktree = _watch_repo(tmp_path, None)
    _patch_watch_worktree(monkeypatch, worktree)
    states = watch.collect(repo, now=1000.0 + 55 * 60)
    payload = states[0].as_dict()
    assert "time_budget_minutes" in payload
    assert payload["time_budget_minutes"] is None
    assert payload["time_budget_overrun"] is False
