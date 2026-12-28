"""기능 점검표 병합 전 경고 연동과 주간 실행 등록 시험(2026-12-28)."""

from __future__ import annotations

import importlib.util
import json
import os
import plistlib
import shutil
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
MERGE_CHAIN = ROOT / "scripts" / "orca_merge_chain.py"
CHECKLIST = ROOT / "scripts" / "system_checklist.py"


def _run(
    argv: list[str], cwd: Path, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - 고정 인자 목록으로 시험용 명령만 실행합니다
        argv,
        cwd=str(cwd),
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
        env=env,
    )


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    proc = _run(["git", *args], cwd)
    assert proc.returncode == 0, proc.stderr or proc.stdout
    return proc


def _executable(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


def _checklist_config(command: list[str]) -> dict[str, Any]:
    return {
        "version": 1,
        "items": [
            {
                "id": "cmd-pass",
                "area": "시험",
                "title": "명령 통과",
                "stages": ["pre_merge"],
                "paths": ["src/app.py"],
                "needs": ["none"],
                "kind": "command",
                "command": command,
                "check": "명령이 통과한다.",
                "criteria": "종료 코드 0.",
                "slow": False,
            },
            {
                "id": "http-health",
                "area": "시험",
                "title": "헬스",
                "stages": ["pre_merge", "post_deploy", "weekly"],
                "paths": ["src/app.py"],
                "needs": ["server"],
                "kind": "http",
                "method": "GET",
                "url": "/api/v1/health",
                "auth": False,
                "accept_status": [200],
                "timeout": 1,
                "check": "헬스가 200 이다.",
                "criteria": "상태 200.",
                "slow": False,
            },
            {
                "id": "manual-screen",
                "area": "시험",
                "title": "화면 확인",
                "stages": ["pre_merge", "post_deploy"],
                "paths": ["src/app.py"],
                "needs": ["server"],
                "kind": "manual",
                "command": ["화면", "확인"],
                "check": "화면을 사람이 확인한다.",
                "criteria": "화면 정상.",
                "slow": False,
            },
            {
                "id": "slow-bench",
                "area": "시험",
                "title": "느린 측정",
                "stages": ["pre_merge", "weekly"],
                "paths": ["src/app.py"],
                "needs": ["none"],
                "kind": "command",
                "command": [sys.executable, "-c", "print('slow')"],
                "check": "느린 측정이다.",
                "criteria": "종료 코드 0.",
                "slow": True,
            },
        ],
    }


def _temp_checklist_project(tmp_path: Path, command: list[str]) -> Path:
    project = tmp_path / "project"
    (project / "scripts").mkdir(parents=True)
    (project / "config").mkdir()
    (project / "src").mkdir()
    (project / "src" / "app.py").write_text("print('ok')\n", encoding="utf-8")
    shutil.copy2(CHECKLIST, project / "scripts" / "system_checklist.py")
    config = _checklist_config(command)
    (project / "config" / "system_checklist.yaml").write_text(
        yaml.safe_dump(config, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )
    _git(project, "init", "-b", "main")
    _git(project, "config", "user.email", "worker@example.com")
    _git(project, "config", "user.name", "worker")
    (project / ".gitignore").write_text(".cache/\n", encoding="utf-8")
    _git(project, "add", ".")
    _git(project, "commit", "-m", "chore: 기준 커밋")
    _git(project, "checkout", "-b", "feat/check")
    (project / "src" / "app.py").write_text("print('changed')\n", encoding="utf-8")
    _git(project, "add", "src/app.py")
    _git(project, "commit", "-m", "feat: 변경")
    _git(project, "checkout", "main")
    return project


def test_system_checklist_kinds_filter_runs_only_command_kind(tmp_path: Path) -> None:
    project = _temp_checklist_project(
        tmp_path, [sys.executable, "-c", "import sys; print('ok'); sys.exit(0)"]
    )
    proc = _run(
        [
            sys.executable,
            str(project / "scripts" / "system_checklist.py"),
            "run",
            "--config",
            str(project / "config" / "system_checklist.yaml"),
            "--stage",
            "pre_merge",
            "--files",
            "src/app.py",
            "--kinds",
            "command",
            "--json",
        ],
        project,
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout
    payload = json.loads(proc.stdout)
    assert [item["id"] for item in payload["results"]] == ["cmd-pass"]
    assert payload["results"][0]["status"] == "pass"


def _load_merge_module() -> Any:
    spec = importlib.util.spec_from_file_location("orca_merge_chain_under_test", MERGE_CHAIN)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_merge_checklist_runs_only_command_and_defers_http_manual(tmp_path: Path) -> None:
    project = _temp_checklist_project(tmp_path, [sys.executable, "-c", "import sys; sys.exit(1)"])
    module = _load_merge_module()
    assert hasattr(module, "run_system_checklist_warning")
    result = module.run_system_checklist_warning(
        project, project, "main", "feat/check", "merge_tree"
    )
    assert [item["id"] for item in result["items"]] == ["cmd-pass"]
    assert result["items"][0]["status"] == "fail"
    assert {item["id"] for item in result["post_deploy"]} == {"http-health", "manual-screen"}
    assert any("cmd-pass" in warning for warning in result["warnings"])
    assert any("배포 직후 확인할 항목" in warning for warning in result["warnings"])
    record = project / ".cache" / "system_checklist" / "merge_warnings.jsonl"
    assert record.is_file()
    lines = [line for line in record.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(lines) == 1
    saved = json.loads(lines[0])
    assert saved["branch"] == "feat/check"
    assert saved["items"][0]["id"] == "cmd-pass"
    assert {item["id"] for item in saved["post_deploy"]} == {"http-health", "manual-screen"}
    assert saved["elapsed_seconds"] >= 0
    warning_lines = module.system_checklist_warning_lines(result)
    assert warning_lines
    assert all(line.startswith("WARN") for line in warning_lines)


def _slow_runner_project(tmp_path: Path, sleep_seconds: float) -> Path:
    project = _temp_checklist_project(tmp_path, [sys.executable, "-c", "print('ok')"])
    (project / "scripts" / "system_checklist.py").write_text(
        "import json, time\n"
        f"time.sleep({sleep_seconds})\n"
        "print(json.dumps({'results': [{'id': 'cmd-pass', 'status': 'undetermined',"
        " 'reason': '전체 시간 제한 초과'}]}))\n",
        encoding="utf-8",
    )
    return project


def test_merge_checklist_keeps_results_printed_after_deadline(tmp_path: Path) -> None:
    project = _slow_runner_project(tmp_path, 1.5)
    module = _load_merge_module()
    module.SYSTEM_CHECKLIST_TOTAL_TIMEOUT_SECONDS = 0.5
    result = module.run_system_checklist_warning(
        project, project, "main", "feat/check", "merge_tree"
    )
    assert [(item["id"], item["status"]) for item in result["items"]] == [
        ("cmd-pass", "undetermined")
    ]


def test_merge_checklist_kills_runner_after_grace(tmp_path: Path) -> None:
    project = _slow_runner_project(tmp_path, 60)
    module = _load_merge_module()
    assert hasattr(module, "SYSTEM_CHECKLIST_KILL_GRACE_SECONDS")
    module.SYSTEM_CHECKLIST_TOTAL_TIMEOUT_SECONDS = 0.5
    module.SYSTEM_CHECKLIST_KILL_GRACE_SECONDS = 0.5
    result = module.run_system_checklist_warning(
        project, project, "main", "feat/check", "merge_tree"
    )
    assert result["items"] == []
    assert any("결과 정리" in warning for warning in result["warnings"])
    assert result["elapsed_seconds"] < 30


def test_merge_checklist_missing_runner_warns_and_records(tmp_path: Path) -> None:
    project = _temp_checklist_project(tmp_path, [sys.executable, "-c", "print('ok')"])
    (project / "scripts" / "system_checklist.py").unlink()
    module = _load_merge_module()
    assert hasattr(module, "run_system_checklist_warning")
    result = module.run_system_checklist_warning(
        project, project, "main", "feat/check", "branch_tree"
    )
    assert result["status"] == "warn"
    assert any("실행기 없음" in warning for warning in result["warnings"])
    record = project / ".cache" / "system_checklist" / "merge_warnings.jsonl"
    assert record.is_file()
    saved = json.loads(record.read_text(encoding="utf-8").splitlines()[-1])
    assert any("실행기 없음" in warning for warning in saved["warnings"])


def test_merge_checklist_no_related_items_warns(tmp_path: Path) -> None:
    project = _temp_checklist_project(tmp_path, [sys.executable, "-c", "print('ok')"])
    config_path = project / "config" / "system_checklist.yaml"
    config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    for item in config["items"]:
        item["paths"] = ["src/other.py"]
    (project / "src" / "other.py").write_text("print('other')\n", encoding="utf-8")
    config_path.write_text(
        yaml.safe_dump(config, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )
    module = _load_merge_module()
    assert hasattr(module, "run_system_checklist_warning")
    result = module.run_system_checklist_warning(
        project, project, "main", "feat/check", "branch_tree"
    )
    assert result["status"] == "warn"
    assert any("이어진 항목 없음" in warning for warning in result["warnings"])


def test_weekly_plist_and_docs_have_schedule_and_commands() -> None:
    plist_path = ROOT / "ops" / "launchd" / "com.refacbidbox.system-checklist.plist"
    assert plist_path.is_file()
    data = plistlib.loads(plist_path.read_bytes())
    assert data["Label"] == "com.refacbidbox.system-checklist"
    args = list(data["ProgramArguments"])
    assert args[0] == "__UV__"
    assert args[1:] == [
        "run",
        "python",
        "scripts/system_checklist.py",
        "run",
        "--stage",
        "weekly",
        "--all",
        "--json",
    ]
    interval = data["StartCalendarInterval"]
    assert interval["Weekday"] == 1
    assert interval["Hour"] == 10
    assert interval["Minute"] == 0
    assert ".cache/system_checklist/" in data["StandardOutPath"]
    assert ".cache/system_checklist/" in data["StandardErrorPath"]
    docs = (ROOT / "docs" / "ops" / "system_checklist.md").read_text(encoding="utf-8")
    assert "launchctl bootstrap" in docs
    assert "launchctl bootout" in docs
    assert "pre_merge" in docs
    assert "post_deploy" in docs
    assert "weekly" in docs
    assert "merge_warnings.jsonl" in docs
    assert "경고에서 차단" in docs
    plutil = shutil.which("plutil")
    if plutil:
        lint = _run([plutil, "-lint", str(plist_path)], ROOT)
        assert lint.returncode == 0, lint.stderr or lint.stdout


FULL_SUITE_OK_STUB = """\
#!/usr/bin/env python3
import json
import subprocess
import sys
from pathlib import Path

argv = sys.argv[1:]
if "--batch-plan" in argv and "--evidence-path" in argv:
    plan_path = Path(argv[argv.index("--batch-plan") + 1])
    evidence_path = Path(argv[argv.index("--evidence-path") + 1])
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    head = subprocess.run(
        ["git", "rev-parse", "HEAD"], capture_output=True, text=True, check=False
    ).stdout.strip()
    evidence = {
        "kind": "batch",
        "suite": "full",
        "target": "tests/",
        "command": "uv run pytest tests/ -q -m not data_assets",
        "base": plan.get("base", "main"),
        "base_tree": plan["base_tree"],
        "branches": plan["branches"],
        "steps": plan["steps"],
        "final_tree": plan["final_tree"],
        "tree": plan["final_tree"],
        "commit": head,
        "branch": "main",
        "worktree_clean": True,
        "exit_code": 0,
        "summary": "1 passed in 0.10s",
    }
    evidence_path.write_text(json.dumps(evidence), encoding="utf-8")
print("1 passed in 0.10s")
"""

LEVEL1_OK_STUB = """\
#!/usr/bin/env python3
import json

print(json.dumps({"verdict": "pass", "gates": {}}))
"""

VALIDATE_OK_STUB = """\
#!/usr/bin/env python3
print("통과")
"""

ORCA_REMOVE_STUB = """\
#!/usr/bin/env python3
import subprocess
import sys

args = sys.argv[1:]
target = ""
for index, value in enumerate(args):
    if value == "--worktree" and index + 1 < len(args):
        target = args[index + 1]
if target.startswith("path:"):
    target = target[len("path:") :]
proc = subprocess.run(
    ["git", "-C", "REPO_PLACEHOLDER", "worktree", "remove", "--force", target],
    capture_output=True,
    text=True,
)
if proc.returncode != 0:
    sys.stderr.write(proc.stderr or proc.stdout)
    sys.exit(proc.returncode)
print('{"removed": true}')
"""


def _merge_checklist_fixture(
    tmp_path: Path,
    branches: list[tuple[str, str]],
    *,
    mode: str = "ok",
) -> dict[str, Any]:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "worker@example.com")
    _git(repo, "config", "user.name", "worker")
    _executable(repo / "scripts" / "orca_level1_gate.py", LEVEL1_OK_STUB)
    _executable(repo / "scripts" / "premerge_full_suite_gate.py", FULL_SUITE_OK_STUB)
    _executable(repo / "scripts" / "validate_agent_rules.py", VALIDATE_OK_STUB)
    (repo / ".gitignore").write_text(".cache/\n.orca/\n__pycache__/\n.venv/\n", encoding="utf-8")
    (repo / "shared.txt").write_text("base\n", encoding="utf-8")
    (repo / "notes").mkdir()
    (repo / "notes" / "base.md").write_text("base\n", encoding="utf-8")
    if mode not in ("none", "missing_runner"):
        shutil.copy2(CHECKLIST, repo / "scripts" / "system_checklist.py")
    if mode not in ("none", "missing_config"):
        items: list[dict[str, Any]] = []
        if mode == "timeout":
            first_rel = branches[0][1]
            for index in range(250):
                items.append(
                    {
                        "id": f"cmd-timeout-{index}",
                        "area": "시험",
                        "title": f"명령 timeout {index}",
                        "stages": ["pre_merge"],
                        "paths": [first_rel],
                        "needs": ["none"],
                        "kind": "command",
                        "command": [sys.executable, "-c", "pass"],
                        "check": "명령이 통과한다.",
                        "criteria": "종료 코드 0.",
                        "slow": False,
                    }
                )
        else:
            for _branch, changed_rel in branches:
                stem = changed_rel.replace("/", "-")
                for index in (1, 2):
                    if mode == "fail":
                        command = [sys.executable, "-c", "import sys; sys.exit(1)"]
                    elif mode == "undetermined":
                        command = [sys.executable, "-c", "import sys; sys.exit(42)"]
                    else:
                        command = [
                            sys.executable,
                            "-c",
                            (
                                "import pathlib, sys; "
                                f"sys.exit(0 if pathlib.Path({changed_rel!r}).exists() else 1)"
                            ),
                        ]
                    item: dict[str, Any] = {
                        "id": f"cmd-{stem}-{index}",
                        "area": "시험",
                        "title": f"명령 {stem} {index}",
                        "stages": ["pre_merge"],
                        "paths": [changed_rel],
                        "needs": ["none"],
                        "kind": "command",
                        "command": command,
                        "check": "명령이 통과한다.",
                        "criteria": "종료 코드 0.",
                        "slow": False,
                    }
                    if mode == "undetermined":
                        item["undetermined_exit_codes"] = [42]
                    items.append(item)
        config = {"version": 1, "items": items}
        (repo / "config").mkdir()
        (repo / "config" / "system_checklist.yaml").write_text(
            yaml.safe_dump(config, allow_unicode=True, sort_keys=False), encoding="utf-8"
        )
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "chore: 기준 커밋")

    remote = tmp_path / "remote.git"
    _git(tmp_path, "init", "--bare", str(remote))
    _git(repo, "remote", "add", "origin", str(remote))
    _git(repo, "push", "-u", "origin", "main")

    branch_names: list[str] = []
    for index, (branch, changed_rel) in enumerate(branches):
        worktree = tmp_path / f"wt{index}"
        _git(repo, "worktree", "add", "-b", branch, str(worktree), "main")
        changed = worktree / changed_rel
        changed.parent.mkdir(parents=True, exist_ok=True)
        changed.write_text(f"changed {branch}\n", encoding="utf-8")
        _git(worktree, "add", changed_rel)
        _git(worktree, "commit", "-m", f"feat: {branch} 변경")
        _git(repo, "push", "origin", branch)
        branch_names.append(branch)

    capsule = tmp_path / "capsules" / "task_x" / "capsule.yaml"
    capsule.parent.mkdir(parents=True)
    allowed = "\n".join(f'  - "{rel}"' for _, rel in branches)
    capsule.write_text(
        f"schema: ORCA_TASK_CAPSULE_V2\nallowed_write_files:\n{allowed}\n",
        encoding="utf-8",
    )
    orca_body = ORCA_REMOVE_STUB.replace("REPO_PLACEHOLDER", str(repo).replace("\\", "\\\\"))
    orca_bin = _executable(tmp_path / "bin" / "orca", orca_body)
    return {
        "repo": repo,
        "remote": remote,
        "branches": branch_names,
        "capsule": capsule,
        "orca_bin": orca_bin,
    }


def _run_merge_cli(
    monkeypatch: Any,
    capsys: Any,
    fixture: dict[str, Any],
    *,
    batch: bool,
    timeout_budget: float | None = None,
) -> tuple[int, dict[str, Any], str]:
    import scripts.orca_merge_chain as chain

    monkeypatch.setenv("ORCA_BIN", str(fixture["orca_bin"]))
    if timeout_budget is not None:
        monkeypatch.setattr(chain, "SYSTEM_CHECKLIST_TOTAL_TIMEOUT_SECONDS", timeout_budget)
        monkeypatch.setattr(chain, "SYSTEM_CHECKLIST_ITEM_TIMEOUT_SECONDS", timeout_budget)
    argv = [
        "--repo",
        str(fixture["repo"]),
        "--base",
        "main",
        "--remote",
        "origin",
        "--capsule",
        str(fixture["capsule"]),
        "--json",
    ]
    if batch:
        argv.append("--batch")
    argv.extend(fixture["branches"])
    code = chain.main(argv)
    captured = capsys.readouterr()
    payload = json.loads(captured.out) if captured.out.strip() else {}
    return code, payload, captured.err


@pytest.mark.parametrize("path_kind", ["single", "batch"])
@pytest.mark.parametrize(
    "mode", ["none", "ok", "fail", "undetermined", "timeout", "missing_runner", "missing_config"]
)
def test_merge_paths_checklist_warns_without_blocking(
    tmp_path: Path,
    monkeypatch: Any,
    capsys: Any,
    path_kind: str,
    mode: str,
) -> None:
    if path_kind == "single":
        branches = [("feat/check", "notes/change.md")]
        batch = False
    else:
        branches = [("feat/a", "notes/a.md"), ("feat/b", "notes/b.md")]
        batch = True
    fixture = _merge_checklist_fixture(tmp_path, branches, mode=mode)
    budget = 2.0 if mode == "timeout" else None
    code, payload, stderr = _run_merge_cli(
        monkeypatch, capsys, fixture, batch=batch, timeout_budget=budget
    )

    assert code == 0
    assert payload["ok"] is True
    info = payload["system_checklist"]
    assert isinstance(info, dict)
    assert "WARN 기능 점검표:" not in stderr or info["warnings"]
    if batch:
        assert info["branches"] == [branch for branch, _ in branches]
    else:
        assert info["branch"] == "feat/check"

    record = fixture["repo"] / ".cache" / "system_checklist" / "merge_warnings.jsonl"
    lines = [line for line in record.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(lines) == 1
    saved = json.loads(lines[0])
    assert set(saved) == set(info)
    for legacy in (
        "time",
        "timestamp",
        "results",
        "post_deploy_items",
        "elapsed_ms",
        "commit",
        "merge_commit",
        "tree",
        "record_path",
    ):
        assert legacy not in info
        assert legacy not in saved

    if mode == "ok":
        assert info["status"] == "ok"
        assert info["items"]
        assert all(item["status"] == "pass" for item in info["items"])
        if batch:
            assert len(info["items"]) == 4
            assert "notes/a.md" not in info["warnings"]
            assert "WARN 기능 점검표:" not in stderr
    elif mode in ("fail", "undetermined", "timeout"):
        assert info["status"] == "warn"
        assert "WARN 기능 점검표:" in stderr
    if mode == "timeout":
        assert info["items"]
        statuses = [item["status"] for item in info["items"]]
        assert "undetermined" in statuses
        first_undetermined = statuses.index("undetermined")
        assert all(status == "undetermined" for status in statuses[first_undetermined:])
        assert any("전체 시간 제한 초과" in item.get("reason", "") for item in info["items"])
        assert any("undetermined" in line for line in stderr.splitlines())
        assert [item["status"] for item in saved["items"]] == statuses
        assert [item.get("reason", "") for item in saved["items"]] == [
            item.get("reason", "") for item in info["items"]
        ]


def test_merge_checklist_record_uses_branch_commit_and_merge_tree(tmp_path: Path) -> None:
    project = _temp_checklist_project(tmp_path, [sys.executable, "-c", "print('ok')"])
    module = _load_merge_module()
    result = module.run_system_checklist_warning(
        project, project, "main", "feat/check", "merge_tree"
    )
    branch_commit = _git(project, "rev-parse", "feat/check").stdout.strip()
    merge_tree = _git(project, "write-tree").stdout.strip()
    assert result["branch_commit"] == branch_commit
    assert result["merge_tree"] == merge_tree
    record = project / ".cache" / "system_checklist" / "merge_warnings.jsonl"
    saved = json.loads(record.read_text(encoding="utf-8").splitlines()[-1])
    assert set(saved) == set(result)
    assert saved["branch_commit"] == branch_commit
    assert saved["merge_tree"] == merge_tree


def test_install_system_checklist_launchd_dry_run_fills_absolute_paths(
    tmp_path: Path,
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    fake_uv = _executable(fake_bin / "uv", "#!/usr/bin/env python3\n")
    marker = tmp_path / "launchctl.called"
    _executable(
        fake_bin / "launchctl",
        "#!/usr/bin/env python3\n"
        "from pathlib import Path\n"
        f"Path({str(marker)!r}).write_text('called', encoding='utf-8')\n",
    )
    env = dict(os.environ)
    env["PATH"] = f"{fake_bin}{os.pathsep}{env.get('PATH', '')}"
    script = ROOT / "scripts" / "install_system_checklist_launchd.py"
    proc = _run(
        [sys.executable, str(script), "--repo", str(project), "--dry-run"],
        ROOT,
        env=env,
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout
    data = plistlib.loads(proc.stdout.encode())
    assert data["ProgramArguments"][0] == str(fake_uv)
    assert data["WorkingDirectory"] == str(project.resolve())
    assert data["StandardOutPath"].startswith(str(project.resolve()) + "/")
    assert data["StandardErrorPath"].startswith(str(project.resolve()) + "/")
    assert "__UV__" not in proc.stdout
    assert "__REPO_ROOT__" not in proc.stdout
    assert (project / ".cache" / "system_checklist").is_dir()
    assert not marker.exists()
