from __future__ import annotations

import json
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path

import pytest

UTC = timezone.utc  # noqa: UP017 - Python 3.9 호환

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


def _supervised_watch_repo(
    tmp_path: Path, budget_key: str | None = "40", task_id: str = "task_supervised"
) -> tuple[Path, Path]:
    repo = tmp_path / "repo"
    repo.mkdir()
    worktree = tmp_path / "wt_supervised"
    worktree.mkdir()
    capsule_dir = worktree / ".orca" / "capsules" / task_id
    capsule_dir.mkdir(parents=True)
    capsule_text = 'schema: ORCA_TASK_CAPSULE_V2\nversion: "2.1.0"\nrole: "builder"\n'
    if budget_key is not None:
        capsule_text += f"time_budget_minutes: {budget_key}\n"
    (capsule_dir / "capsule.yaml").write_text(capsule_text, encoding="utf-8")
    return repo, worktree


def _patch_fake_orca(
    monkeypatch: pytest.MonkeyPatch,
    worker_list: object,
    dispatch_show: object | Callable[[str], object],
    calls: list[list[str]],
) -> None:
    def fake_run(args: list[str], timeout: int = 30) -> str:
        calls.append(list(args))
        if args[:3] == ["orca", "orchestration", "worker-list"]:
            response = worker_list
        elif args[:3] == ["orca", "orchestration", "dispatch-show"]:
            task_id = args[args.index("--task") + 1] if "--task" in args else ""
            response = dispatch_show(task_id) if callable(dispatch_show) else dispatch_show
        else:
            return ""
        if isinstance(response, BaseException):
            raise response
        return response if isinstance(response, str) else json.dumps(response)

    monkeypatch.setattr("scripts.orca_worker_watch._run", fake_run)


def test_supervised_worker_start_budget_uses_orca_dispatch_utc(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    import scripts.orca_worker_watch as watch

    repo, worktree = _supervised_watch_repo(tmp_path, "40")
    _patch_watch_worktree(monkeypatch, worktree)
    calls: list[list[str]] = []
    worker_list = {
        "ok": True,
        "result": {
            "workers": [
                {
                    "dispatchId": "ctx_sup",
                    "taskId": "task_supervised",
                    "state": "ready",
                    "outcome": "in_progress",
                    "liveness": "live",
                    "workspace": f"repo-id::{worktree}",
                },
                {
                    "dispatchId": "ctx_done",
                    "taskId": "task_done",
                    "state": "stopped",
                    "liveness": "exited",
                    "workspace": f"repo-id::{worktree}",
                },
            ]
        },
    }
    dispatch_show = {
        "ok": True,
        "result": {
            "dispatch": {
                "id": "ctx_sup",
                "task_id": "task_supervised",
                "status": "dispatched",
                "dispatched_at": "2026-12-23 02:44:10",
            }
        },
    }
    _patch_fake_orca(monkeypatch, worker_list, dispatch_show, calls)
    dispatched_epoch = datetime(2026, 12, 23, 2, 44, 10, tzinfo=UTC).timestamp()
    states = watch.collect(repo, now=dispatched_epoch + 55 * 60)
    assert len(states) == 1
    payload = states[0].as_dict()
    assert payload.get("time_budget_minutes") == 40
    assert payload.get("elapsed_minutes") == pytest.approx(55.0)
    assert payload.get("time_budget_overrun") is True
    assert payload["blocked"] is False
    lines = watch.format_worker_state(states[0])
    assert any("시간 예산" in line and "55.0분 / 40분" in line and "초과" in line for line in lines)
    dispatch_calls = [
        call for call in calls if call[:3] == ["orca", "orchestration", "dispatch-show"]
    ]
    assert len(dispatch_calls) == 1
    assert "task_supervised" in dispatch_calls[0]
    assert "task_done" not in dispatch_calls[0]

    monkeypatch.setattr(watch, "collect", lambda *args, **kwargs: [states[0]])
    assert watch.watch_loop(repo, max_iterations=1, sleep_func=lambda _: None) == 0


def test_orca_lookup_failure_and_timeout_keep_watch_result_and_exit_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    import subprocess

    import scripts.orca_worker_watch as watch

    repo, worktree = _supervised_watch_repo(tmp_path, "40")
    _patch_watch_worktree(monkeypatch, worktree)
    baseline_calls: list[list[str]] = []
    _patch_fake_orca(monkeypatch, "", "", baseline_calls)
    baseline = watch.collect(repo, now=2000.0)[0].as_dict()
    assert baseline.get("time_budget_minutes") is None

    failures: list[object] = [
        "not json",
        {"ok": True, "result": {}},
        subprocess.TimeoutExpired(["orca", "orchestration", "worker-list"], 5),
    ]
    for failure in failures:
        calls: list[list[str]] = []
        _patch_fake_orca(monkeypatch, failure, failure, calls)
        state = watch.collect(repo, now=2000.0)[0]
        assert state.as_dict() == baseline
        original_collect = watch.collect
        monkeypatch.setattr(watch, "collect", lambda *args, _state=state, **kwargs: [_state])
        assert watch.watch_loop(repo, max_iterations=1, sleep_func=lambda _: None) == 0
        monkeypatch.setattr(watch, "collect", original_collect)


def test_watch_uses_more_recent_start_when_receipt_and_orca_both_exist(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    import scripts.orca_worker_watch as watch

    repo, worktree = _supervised_watch_repo(tmp_path, "25", task_id="task_supervised")
    receipt_capsule = repo / ".orca" / "capsules" / "task_receipt"
    receipt_capsule.mkdir(parents=True)
    (receipt_capsule / "capsule.yaml").write_text(
        'schema: ORCA_TASK_CAPSULE_V2\nversion: "2.1.0"\nrole: "builder"\n'
        "time_budget_minutes: 40\n",
        encoding="utf-8",
    )
    receipt_dir = repo / ".orca" / "dispatch_receipts"
    receipt_dir.mkdir(parents=True)
    (receipt_dir / "task_receipt.json").write_text(
        json.dumps({"task_id": "task_receipt", "worktree": str(worktree), "started_at": 1000.0}),
        encoding="utf-8",
    )
    _patch_watch_worktree(monkeypatch, worktree)
    calls: list[list[str]] = []
    worker_list = {
        "ok": True,
        "result": {
            "workers": [
                {
                    "dispatchId": "ctx_sup",
                    "taskId": "task_supervised",
                    "state": "dispatched",
                    "workspace": f"repo-id::{worktree}",
                }
            ]
        },
    }
    dispatch_show = {
        "ok": True,
        "result": {
            "dispatch": {
                "id": "ctx_sup",
                "status": "dispatched",
                "dispatched_at": "2026-12-23 02:44:10",
            }
        },
    }
    _patch_fake_orca(monkeypatch, worker_list, dispatch_show, calls)
    dispatched_epoch = datetime(2026, 12, 23, 2, 44, 10, tzinfo=UTC).timestamp()
    state = watch.collect(repo, now=dispatched_epoch + 10 * 60)[0]
    payload = state.as_dict()
    assert payload.get("time_budget_minutes") == 25
    assert payload.get("elapsed_minutes") == pytest.approx(10.0)
    assert payload.get("time_budget_overrun") is False


def test_other_run_supervised_worker_budget_uses_worktree_capsule(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    import scripts.orca_worker_watch as watch

    task_id = "task_0123456789ab"
    repo, worktree = _supervised_watch_repo(tmp_path, "40", task_id=task_id)
    assert not (repo / ".orca" / "dispatch_receipts").exists()
    _patch_watch_worktree(monkeypatch, worktree)
    calls: list[list[str]] = []
    # worker-list 는 호출한 터미널에 묶인 Run 만 돌려주어 다른 Run 의 워커가 없다.
    worker_list = {"ok": True, "result": {"workers": []}}
    dispatch_show = {
        "ok": True,
        "result": {
            "dispatch": {
                "id": "ctx_other_run",
                "task_id": task_id,
                "status": "dispatched",
                "dispatched_at": "2026-12-23 02:44:10",
            }
        },
    }
    _patch_fake_orca(monkeypatch, worker_list, dispatch_show, calls)
    dispatched_epoch = datetime(2026, 12, 23, 2, 44, 10, tzinfo=UTC).timestamp()
    states = watch.collect(repo, now=dispatched_epoch + 55 * 60)
    assert len(states) == 1
    payload = states[0].as_dict()
    assert payload.get("time_budget_minutes") == 40
    assert payload.get("elapsed_minutes") == pytest.approx(55.0)
    assert payload.get("time_budget_overrun") is True
    assert payload["blocked"] is False
    lines = watch.format_worker_state(states[0])
    assert any("시간 예산" in line and "55.0분 / 40분" in line and "초과" in line for line in lines)
    dispatch_calls = [
        call for call in calls if call[:3] == ["orca", "orchestration", "dispatch-show"]
    ]
    assert len(dispatch_calls) == 1
    assert "--task" in dispatch_calls[0]
    assert task_id in dispatch_calls[0]
    assert "--run" not in dispatch_calls[0]


def test_worker_watch_imports_without_python39_missing_datetime_names():
    import datetime as real_datetime
    import importlib.util
    import sys
    import types

    script = Path(__file__).resolve().parents[1] / "scripts" / "orca_worker_watch.py"
    fake_datetime = types.ModuleType("datetime")
    for name in dir(real_datetime):
        if name != "UTC":
            setattr(fake_datetime, name, getattr(real_datetime, name))
    saved = sys.modules.get("datetime")
    module_name = "orca_worker_watch_py39_probe"
    sys.modules.pop(module_name, None)
    error: Exception | None = None
    module = None
    try:
        sys.modules["datetime"] = fake_datetime
        spec = importlib.util.spec_from_file_location(module_name, script)
        assert spec is not None
        assert spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        sys.modules[module_name] = module
        spec.loader.exec_module(module)
    except Exception as exc:
        error = exc
    finally:
        if saved is not None:
            sys.modules["datetime"] = saved
        else:
            sys.modules.pop("datetime", None)
        sys.modules.pop(module_name, None)
    assert error is None, f"Python 3.9 datetime 환경에서 감시기 import 실패: {error!r}"
    assert module is not None
    parsed = module._parse_orca_dispatched_at("2026-12-23 02:44:10")
    expected = datetime(2026, 12, 23, 2, 44, 10, tzinfo=UTC).timestamp()
    assert parsed == pytest.approx(expected)


def test_worker_watch_help_runs_on_system_python3():
    import subprocess

    interpreter = Path("/usr/bin/python3")
    if not interpreter.exists():
        return
    script = Path(__file__).resolve().parents[1] / "scripts" / "orca_worker_watch.py"
    proc = subprocess.run(  # noqa: S603 - 고정 인자 목록으로 감시기 도움말만 실행합니다
        [str(interpreter), str(script), "--help"],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert "ImportError" not in proc.stderr
    assert proc.returncode == 0, proc.stderr
