"""기능 점검표 병합 전 경고 연동과 주간 실행 등록 시험(2026-12-28)."""

from __future__ import annotations

import importlib.util
import json
import plistlib
import shutil
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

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
