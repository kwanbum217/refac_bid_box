"""scripts/orca_launch_worker.py 의 단위 테스트.

실제 orca·docker·git·워크트리·터미널·워커를 만들지 않고 monkeypatch 로 대체합니다.
"""

from __future__ import annotations

import json
import subprocess  # nosec B404
from pathlib import Path

import pytest


def _load_module():
    script = Path(__file__).resolve().parent.parent / "scripts" / "orca_launch_worker.py"
    assert script.is_file(), "scripts/orca_launch_worker.py 가 없습니다"
    from scripts import orca_launch_worker

    return orca_launch_worker


def _completed(argv: list[str], code: int = 0, stdout: str = "", stderr: str = ""):
    return subprocess.CompletedProcess(argv, code, stdout=stdout, stderr=stderr)


def _make_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "main_repo"
    (repo / ".git").mkdir(parents=True)
    for name in ("task_t1", "task_intent1"):
        capsule_dir = repo / ".orca" / "capsules" / name
        capsule_dir.mkdir(parents=True)
        (capsule_dir / "capsule.yaml").write_text(f"task_id: {name}\n", encoding="utf-8")
    return repo


def _base_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ORCA_BIN", "orca")
    monkeypatch.setenv("DOCKER_BIN", "docker")
    monkeypatch.delenv("ORCA_RUN_ID", raising=False)
    monkeypatch.delenv("ORCA_WORKSPACE_ROOT", raising=False)


def test_model_is_required() -> None:
    mod = _load_module()
    with pytest.raises(SystemExit) as exc_info:
        mod.main(["new-wt", "task_t1", "intent1"])
    assert exc_info.value.code == 2


def test_docker_unavailable_returns_exit_code_7(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    mod = _load_module()
    _base_env(monkeypatch)
    monkeypatch.setattr(mod, "check_docker", lambda: False)

    def fail_resolve() -> Path:
        raise AssertionError("Docker 거부 뒤에는 저장소를 조회하지 않아야 합니다")

    monkeypatch.setattr(mod, "resolve_main_repo", fail_resolve)
    code = mod.main(
        [
            "new-wt",
            "task_t1",
            "intent1",
            "--model",
            "provider/model-x",
            "--workspace-root",
            "/tmp/ws",
            "--json",
        ]
    )
    assert code == 7
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert payload["errorCode"] == "docker_unavailable"


def test_dry_run_prints_commands_without_executing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    mod = _load_module()
    _base_env(monkeypatch)
    repo = _make_repo(tmp_path)
    workspace = tmp_path / "workspaces"

    def forbidden(*_args: object, **_kwargs: object):
        raise AssertionError("dry-run 은 외부 명령을 실행하지 않아야 합니다")

    monkeypatch.setattr(mod, "resolve_main_repo", lambda: repo)
    monkeypatch.setattr(mod, "run_command", forbidden)
    monkeypatch.setattr(mod, "check_docker", forbidden)

    code = mod.main(
        [
            "new-wt",
            "task_t1",
            "intent1",
            "--model",
            "provider/model-x",
            "--repo-id",
            "repo-123",
            "--run",
            "run_abc",
            "--workspace-root",
            str(workspace),
            "--dry-run",
            "--json",
        ]
    )
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["dryRun"] is True
    assert payload["worktree"] == str((workspace / "new-wt").resolve())
    assert payload["capsulesToCopy"] == ["task_t1", "task_intent1"]
    assert not (workspace / "new-wt").exists()
    commands = payload["commands"]
    create = commands[0]
    assert create[1:4] == ["worktree", "create", "--name"]
    assert "new-wt" in create
    assert create[create.index("--repo") + 1] == "id:repo-123"
    assert create[create.index("--base-branch") + 1] == "main"
    assert create[create.index("--branch") + 1] == "kwanbum217/new-wt"
    assert create[create.index("--setup") + 1] == "skip"
    assert any("orca_prepare_worktree.py" in arg for cmd in commands for arg in cmd)
    start = commands[-1]
    assert start[1:3] == ["orchestration", "worker-start"]
    assert start[start.index("--task") + 1] == "task_t1"
    assert start[start.index("--agent") + 1] == "pi"
    assert start[start.index("--effort") + 1] == "high"
    assert start[start.index("--model") + 1] == "provider/model-x"
    assert start[start.index("--run") + 1] == "run_abc"
    assert start[start.index("--worktree") + 1] == f"path:{(workspace / 'new-wt').resolve()}"


def test_dry_run_human_output_lists_commands(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    mod = _load_module()
    _base_env(monkeypatch)
    repo = _make_repo(tmp_path)
    monkeypatch.setattr(mod, "resolve_main_repo", lambda: repo)

    code = mod.main(
        [
            "new-wt",
            "task_t1",
            "intent1",
            "--model",
            "provider/model-x",
            "--workspace-root",
            str(tmp_path / "ws"),
            "--dry-run",
        ]
    )
    assert code == 0
    out = capsys.readouterr().out
    assert "[dry-run]" in out
    assert "worktree create" in out
    assert "worker-start" in out


def test_existing_worktree_copies_capsules_prepares_and_starts_worker(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    mod = _load_module()
    _base_env(monkeypatch)
    repo = _make_repo(tmp_path)
    workspace = tmp_path / "workspaces"
    worktree = workspace / "new-wt"
    worktree.mkdir(parents=True)

    calls: list[list[str]] = []
    close_calls: list[tuple[Path, Path, list[str]]] = []

    def fake_close(main_repo: Path, wt: Path, keep_handles: list[str]):
        close_calls.append((main_repo, wt, keep_handles))
        return ([], ["term_shell"], [], ["term_keep"], {"term_keep": "receipt"})

    def fake_run(argv: list[str], **_kwargs: object):
        calls.append(argv)
        if argv[:2] == ["docker", "info"]:
            return _completed(argv)
        if argv[1:3] == ["orchestration", "worker-start"]:
            return _completed(
                argv,
                stdout=json.dumps(
                    {
                        "ok": True,
                        "result": {
                            "dispatchId": "ctx_123",
                            "state": "ready",
                            "terminal": "term_worker",
                        },
                    }
                ),
            )
        if any(str(arg).endswith("orca_prepare_worktree.py") for arg in argv):
            return _completed(argv, stdout=json.dumps({"ok": True}))
        raise AssertionError(f"예상치 못한 명령: {argv}")

    monkeypatch.setattr(mod, "resolve_main_repo", lambda: repo)
    monkeypatch.setattr(mod, "run_command", fake_run)
    monkeypatch.setattr(mod.orca_worktree_prep, "close_worktree_empty_shells", fake_close)

    code = mod.main(
        [
            "new-wt",
            "task_t1",
            "intent1",
            "--model",
            "provider/model-x",
            "--run",
            "run_abc",
            "--workspace-root",
            str(workspace),
            "--json",
        ]
    )
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["dispatchId"] == "ctx_123"
    assert payload["state"] == "ready"
    assert payload["terminal"] == "term_worker"
    assert payload["closed_handles"] == ["term_shell"]
    assert payload["preserved_handles"] == ["term_keep"]
    assert payload["capsulesCopied"] == ["task_t1", "task_intent1"]
    assert (worktree / ".orca" / "capsules" / "task_t1" / "capsule.yaml").is_file()
    assert (worktree / ".orca" / "capsules" / "task_intent1" / "capsule.yaml").is_file()
    assert (worktree / ".orca" / "reports").is_dir()
    assert close_calls == [(repo, worktree.resolve(), [])]

    create_calls = [cmd for cmd in calls if cmd[1:3] == ["worktree", "create"]]
    assert create_calls == []
    prepare = next(
        cmd for cmd in calls if any(str(arg).endswith("orca_prepare_worktree.py") for arg in cmd)
    )
    assert str(worktree.resolve()) in prepare
    assert prepare[prepare.index("--repo") + 1] == str(repo)
    assert prepare[prepare.index("--capsule") + 1] == ".orca/capsules/task_intent1/capsule.yaml"
    start = next(cmd for cmd in calls if cmd[1:3] == ["orchestration", "worker-start"])
    assert start[start.index("--task") + 1] == "task_t1"
    assert start[start.index("--worktree") + 1] == f"path:{worktree.resolve()}"
    assert start[start.index("--run") + 1] == "run_abc"


def test_missing_worktree_is_created_with_repo_id_selection(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    mod = _load_module()
    _base_env(monkeypatch)
    repo = _make_repo(tmp_path)
    workspace = tmp_path / "workspaces"
    worktree = workspace / "new-wt"
    calls: list[list[str]] = []

    def fake_close(*_args: object):
        return ([], [], [], [], {})

    def fake_run(argv: list[str], **_kwargs: object):
        calls.append(argv)
        if argv[:2] == ["docker", "info"]:
            return _completed(argv)
        if argv[1:3] == ["worktree", "create"]:
            worktree.mkdir(parents=True, exist_ok=True)
            return _completed(argv, stdout=json.dumps({"ok": True}))
        if any(str(arg).endswith("orca_prepare_worktree.py") for arg in argv):
            return _completed(argv, stdout=json.dumps({"ok": True}))
        if argv[1:3] == ["orchestration", "worker-start"]:
            return _completed(
                argv,
                stdout=json.dumps(
                    {
                        "ok": True,
                        "dispatchId": "ctx_flat",
                        "state": "starting",
                        "terminal": "term_2",
                    }
                ),
            )
        raise AssertionError(f"예상치 못한 명령: {argv}")

    monkeypatch.setattr(mod, "resolve_main_repo", lambda: repo)
    monkeypatch.setattr(mod, "run_command", fake_run)
    monkeypatch.setattr(mod.orca_worktree_prep, "close_worktree_empty_shells", fake_close)

    code = mod.main(
        [
            "new-wt",
            "task_t1",
            "intent1",
            "--model",
            "provider/model-x",
            "--repo-id",
            "5e5adcaa-test",
            "--workspace-root",
            str(workspace),
            "--json",
        ]
    )
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["dispatchId"] == "ctx_flat"
    assert payload["state"] == "starting"
    assert payload["terminal"] == "term_2"
    create = next(cmd for cmd in calls if cmd[1:3] == ["worktree", "create"])
    assert create[create.index("--repo") + 1] == "id:5e5adcaa-test"
    assert create[create.index("--branch") + 1] == "kwanbum217/new-wt"
    assert create[create.index("--base-branch") + 1] == "main"
    assert create[create.index("--setup") + 1] == "skip"
    assert create[-1] == "--json"


def test_missing_repo_id_uses_main_repo_path_selector(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mod = _load_module()
    _base_env(monkeypatch)
    repo = _make_repo(tmp_path)
    command = mod.build_worktree_create_command("new-wt", repo, None)
    assert command[command.index("--repo") + 1] == f"path:{repo}"


def test_missing_capsule_fails_before_prepare_and_worker_start(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    mod = _load_module()
    _base_env(monkeypatch)
    repo = tmp_path / "main_repo"
    (repo / ".git").mkdir(parents=True)
    workspace = tmp_path / "workspaces"
    (workspace / "new-wt").mkdir(parents=True)
    calls: list[list[str]] = []

    def fake_close(*_args: object):
        return ([], [], [], [], {})

    def fake_run(argv: list[str], **_kwargs: object):
        calls.append(argv)
        if argv[:2] == ["docker", "info"]:
            return _completed(argv)
        raise AssertionError(f"예상치 못한 명령: {argv}")

    monkeypatch.setattr(mod, "resolve_main_repo", lambda: repo)
    monkeypatch.setattr(mod, "run_command", fake_run)
    monkeypatch.setattr(mod.orca_worktree_prep, "close_worktree_empty_shells", fake_close)

    code = mod.main(
        [
            "new-wt",
            "task_missing",
            "intent1",
            "--model",
            "provider/model-x",
            "--workspace-root",
            str(workspace),
            "--json",
        ]
    )
    assert code == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert payload["step"] == "copy_capsules"
    assert not any(cmd[1:3] == ["orchestration", "worker-start"] for cmd in calls)


def test_prepare_failure_stops_before_worker_start(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    mod = _load_module()
    _base_env(monkeypatch)
    repo = _make_repo(tmp_path)
    workspace = tmp_path / "workspaces"
    (workspace / "new-wt").mkdir(parents=True)
    calls: list[list[str]] = []

    def fake_close(*_args: object):
        return ([], [], [], [], {})

    def fake_run(argv: list[str], **_kwargs: object):
        calls.append(argv)
        if argv[:2] == ["docker", "info"]:
            return _completed(argv)
        if any(str(arg).endswith("orca_prepare_worktree.py") for arg in argv):
            return _completed(argv, 1, stderr="prepare boom")
        raise AssertionError(f"예상치 못한 명령: {argv}")

    monkeypatch.setattr(mod, "resolve_main_repo", lambda: repo)
    monkeypatch.setattr(mod, "run_command", fake_run)
    monkeypatch.setattr(mod.orca_worktree_prep, "close_worktree_empty_shells", fake_close)

    code = mod.main(
        [
            "new-wt",
            "task_t1",
            "intent1",
            "--model",
            "provider/model-x",
            "--workspace-root",
            str(workspace),
            "--json",
        ]
    )
    assert code == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["step"] == "prepare_worktree"
    assert "prepare boom" in payload["error"]
    assert not any(cmd[1:3] == ["orchestration", "worker-start"] for cmd in calls)


def test_worker_start_ok_false_returns_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    mod = _load_module()
    _base_env(monkeypatch)
    repo = _make_repo(tmp_path)
    workspace = tmp_path / "workspaces"
    (workspace / "new-wt").mkdir(parents=True)

    def fake_close(*_args: object):
        return ([], [], [], [], {})

    def fake_run(argv: list[str], **_kwargs: object):
        if argv[:2] == ["docker", "info"]:
            return _completed(argv)
        if any(str(arg).endswith("orca_prepare_worktree.py") for arg in argv):
            return _completed(argv, stdout=json.dumps({"ok": True}))
        if argv[1:3] == ["orchestration", "worker-start"]:
            return _completed(
                argv,
                0,
                stdout=json.dumps({"ok": False, "error": {"message": "worker start refused"}}),
            )
        raise AssertionError(f"예상치 못한 명령: {argv}")

    monkeypatch.setattr(mod, "resolve_main_repo", lambda: repo)
    monkeypatch.setattr(mod, "run_command", fake_run)
    monkeypatch.setattr(mod.orca_worktree_prep, "close_worktree_empty_shells", fake_close)

    code = mod.main(
        [
            "new-wt",
            "task_t1",
            "intent1",
            "--model",
            "provider/model-x",
            "--workspace-root",
            str(workspace),
            "--json",
        ]
    )
    assert code == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert payload["step"] == "worker_start"
    assert "worker start refused" in payload["error"]


def test_close_shells_failure_is_warning_and_launch_continues(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    mod = _load_module()
    _base_env(monkeypatch)
    repo = _make_repo(tmp_path)
    workspace = tmp_path / "workspaces"
    (workspace / "new-wt").mkdir(parents=True)

    def failing_close(*_args: object):
        raise mod.orca_worktree_prep.PrepError("terminal list 실패")

    def fake_run(argv: list[str], **_kwargs: object):
        if argv[:2] == ["docker", "info"]:
            return _completed(argv)
        if any(str(arg).endswith("orca_prepare_worktree.py") for arg in argv):
            return _completed(argv, stdout=json.dumps({"ok": True}))
        if argv[1:3] == ["orchestration", "worker-start"]:
            return _completed(
                argv,
                stdout=json.dumps(
                    {
                        "ok": True,
                        "result": {"dispatchId": "ctx_9", "state": "ready", "terminal": "term_9"},
                    }
                ),
            )
        raise AssertionError(f"예상치 못한 명령: {argv}")

    monkeypatch.setattr(mod, "resolve_main_repo", lambda: repo)
    monkeypatch.setattr(mod, "run_command", fake_run)
    monkeypatch.setattr(mod.orca_worktree_prep, "close_worktree_empty_shells", failing_close)

    code = mod.main(
        [
            "new-wt",
            "task_t1",
            "intent1",
            "--model",
            "provider/model-x",
            "--workspace-root",
            str(workspace),
            "--json",
        ]
    )
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["dispatchId"] == "ctx_9"
    assert any("빈 셸 닫기 건너뜀" in item for item in payload["warnings"])


def test_run_defaults_to_orca_run_id_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mod = _load_module()
    _base_env(monkeypatch)
    monkeypatch.setenv("ORCA_RUN_ID", "run_env_42")
    worktree = tmp_path / "ws" / "new-wt"
    command = mod.build_worker_start_command(
        "task_t1",
        "pi",
        "provider/model-x",
        "high",
        worktree,
        "run_env_42",
    )
    assert command[command.index("--run") + 1] == "run_env_42"


def test_workspace_root_inferred_from_orca_worktree_list(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mod = _load_module()
    _base_env(monkeypatch)
    main_repo = tmp_path / "repo" / "refac_bid_box"
    main_repo.mkdir(parents=True)
    expected = tmp_path / "orca" / "workspaces" / "refac_bid_box"
    wt1 = expected / "wt-a"
    wt2 = expected / "wt-b"
    wt1.mkdir(parents=True)
    wt2.mkdir(parents=True)

    def fake_run(argv: list[str], **_kwargs: object):
        assert argv[1:4] == ["worktree", "list", "--json"]
        return _completed(
            argv,
            stdout=json.dumps(
                {
                    "ok": True,
                    "result": {
                        "worktrees": [
                            {"repoId": "r1", "path": str(main_repo)},
                            {"repoId": "r1", "path": str(wt1)},
                            {"repoId": "r1", "path": str(wt2)},
                            {"repoId": "r2", "path": str(tmp_path / "other" / "wt-c")},
                        ]
                    },
                }
            ),
        )

    monkeypatch.setattr(mod, "run_command", fake_run)
    assert mod.resolve_workspace_root(main_repo, None) == expected.resolve()


def test_workspace_root_falls_back_when_orca_config_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mod = _load_module()
    _base_env(monkeypatch)
    monkeypatch.setattr(mod, "run_command", lambda *a, **k: _completed(["orca"], 1, stderr="down"))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    main_repo = tmp_path / "project"
    main_repo.mkdir()
    assert mod.resolve_workspace_root(main_repo, None) == (
        tmp_path / "orca" / "workspaces" / "project"
    )


def test_launcher_reuses_prep_safety_and_has_no_awk_matching() -> None:
    script = Path(__file__).resolve().parent.parent / "scripts" / "orca_launch_worker.py"
    assert script.is_file()
    source = script.read_text(encoding="utf-8")
    assert "close_worktree_empty_shells" in source
    assert "awk" not in source.lower()


def test_prepare_command_options_match_target_script_parser(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import re
    import sys

    mod = _load_module()
    script = Path(__file__).resolve().parent.parent / "scripts" / "orca_prepare_worktree.py"
    assert script.is_file()
    help_proc = subprocess.run(  # noqa: S603  # nosec B603 - 고정 인자로 대상 스크립트 --help 만 실행합니다
        [sys.executable, str(script), "--help"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert help_proc.returncode == 0, help_proc.stderr
    supported = set(re.findall(r"--[a-z0-9][a-z0-9-]*", help_proc.stdout))
    assert {"--repo", "--capsule"} <= supported

    worktree = Path("/tmp/workspaces/new-wt")
    main_repo = Path("/tmp/main_repo")
    command = mod.build_prepare_command(worktree, main_repo, "task_intent1")
    used = {arg for arg in command[2:] if arg.startswith("--")}
    unsupported = sorted(used - supported)
    assert not unsupported, f"orca_prepare_worktree.py 가 지원하지 않는 옵션: {unsupported}"
    assert command[command.index("--capsule") + 1] == ".orca/capsules/task_intent1/capsule.yaml"

    from scripts import orca_prepare_worktree as prepare_module

    captured: dict[str, object] = {}

    def fake_prepare(
        worktree_path: Path,
        main_repo_path: Path | None = None,
        capsule_path: Path | str | None = None,
        check: bool = False,
        with_sources: bool = False,
    ) -> int:
        captured["worktree_path"] = worktree_path
        captured["main_repo_path"] = main_repo_path
        captured["capsule_path"] = capsule_path
        captured["check"] = check
        captured["with_sources"] = with_sources
        return 0

    monkeypatch.setattr(prepare_module, "prepare_worktree", fake_prepare)
    try:
        parsed_code = prepare_module.main(command[2:])
    except SystemExit as exc:
        raise AssertionError(
            f"orca_prepare_worktree.py argparse 가 인자를 거부했습니다: {exc}"
        ) from exc
    assert parsed_code == 0
    assert captured["worktree_path"] == worktree
    assert captured["main_repo_path"] == main_repo
    assert Path(captured["capsule_path"]).as_posix() == ".orca/capsules/task_intent1/capsule.yaml"
    assert captured["check"] is False
    assert captured["with_sources"] is False
