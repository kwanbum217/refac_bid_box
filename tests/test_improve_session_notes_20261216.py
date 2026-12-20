"""scripts/session_notes.py 세션 종료 NOTES 초안 생성기와 메모리 색인 재편안 시험."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SESSION_NOTES_SCRIPT = PROJECT_ROOT / "scripts" / "session_notes.py"
MEMORY_REGROUP_DOC = PROJECT_ROOT / "docs" / "ops" / "memory_index_regroup_20261216.md"

FAKE_ORCA_TEMPLATE = '''#!/usr/bin/env python3
"""시험용 가짜 orca. 같은 이름의 .json 파일에서 응답을 읽는다."""

import json
import sys
from pathlib import Path

args = sys.argv[1:]
payload = json.loads(Path(__file__).with_suffix(".json").read_text(encoding="utf-8"))
if args[:2] == ["orchestration", "run-show"]:
    print(json.dumps(payload["run-show"], ensure_ascii=False))
elif args[:2] == ["orchestration", "task-list"]:
    print(json.dumps(payload["task-list"], ensure_ascii=False))
elif args[:2] == ["orchestration", "run-current"]:
    print(json.dumps(payload["run-current"], ensure_ascii=False))
else:
    print(json.dumps({"ok": False, "error": {"code": "unexpected", "message": " ".join(args)}}))
    sys.exit(1)
'''


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(  # noqa: S603
        [  # noqa: S607
            "git",
            "-c",
            "user.name=session notes test",
            "-c",
            "user.email=session-notes-test@example.com",
            *args,
        ],
        cwd=repo,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert result.returncode == 0, f"git {' '.join(args)} 실패: {result.stderr}"
    return result.stdout.strip()


def _make_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    init = subprocess.run(
        ["git", "init", "-b", "main"],  # noqa: S607
        cwd=repo,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if init.returncode != 0:
        _git(repo, "init")
        _git(repo, "checkout", "-b", "main")
    (repo / "base.txt").write_text("base\n", encoding="utf-8")
    _git(repo, "add", "base.txt")
    _git(repo, "commit", "-m", "chore: 기준 커밋")
    worktree = tmp_path / "wt-alpha"
    _git(repo, "worktree", "add", "-b", "feature/alpha", str(worktree), "main")
    (worktree / "alpha.txt").write_text("alpha\n", encoding="utf-8")
    _git(worktree, "add", "alpha.txt")
    _git(worktree, "commit", "-m", "feat: 알파 기능 추가")
    _git(repo, "merge", "--no-ff", "feature/alpha", "-m", "merge: 알파 기능을 병합한다")
    return repo


def _write_fake_orca(tmp_path: Path, payload: dict) -> Path:
    fake = tmp_path / "fake_orca.py"
    fake.write_text(FAKE_ORCA_TEMPLATE, encoding="utf-8")
    fake.with_suffix(".json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return fake


def _orca_payload(run_id: str = "run_test123", run_current_id: str | None = None) -> dict:
    return {
        "run-show": {
            "ok": True,
            "result": {
                "runId": run_id,
                "objective": "판정엔진 4개 업종 적격심사 커버리지 100%",
                "removedWork": {"tasks": 0, "dispatches": 0, "workers": 0},
            },
        },
        "run-current": {"ok": True, "result": {"runId": run_current_id}},
        "task-list": {
            "ok": True,
            "result": {
                "runId": run_id,
                "tasks": [
                    {
                        "id": "task_done111",
                        "status": "completed",
                        "title": "core4-collect83",
                    },
                    {
                        "id": "task_next222",
                        "status": "dispatched",
                        "title": "improve_session_notes",
                        "deps": '["task_done111"]',
                    },
                    {
                        "id": "task_ready333",
                        "status": "ready",
                        "title": "frontend_verify_env_20261216",
                    },
                ],
            },
        },
    }


def _run_session_notes(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603
        [sys.executable, str(SESSION_NOTES_SCRIPT), *args],
        cwd=repo,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


def _sections(text: str) -> dict[str, str]:
    sections: dict[str, str] = {}
    current: str | None = None
    for line in text.splitlines():
        if line.startswith("## "):
            current = line[3:].strip()
            sections[current] = ""
        elif current is not None:
            sections[current] += line + "\n"
    return sections


def test_notes_draft_contains_four_sections_and_collected_sources(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    fake_orca = _write_fake_orca(tmp_path, _orca_payload())
    out = tmp_path / "draft.md"

    result = _run_session_notes(
        repo,
        "--date",
        "2026-12-20",
        "--run",
        "run_test123",
        "--out",
        str(out),
        "--orca-bin",
        str(fake_orca),
    )

    assert result.returncode == 0, result.stderr
    text = out.read_text(encoding="utf-8")
    merge_sha = _git(repo, "log", "main", "--merges", "-n", "1", "--format=%h")
    sections = _sections(text)

    assert "# 2026-12-20 세션 종료 인수인계" in text
    assert "`run_test123`" in text
    assert "판정엔진 4개 업종 적격심사 커버리지 100%" in text
    assert "1. 목표" in sections
    assert "2. 결정과 이유" in sections
    assert "3. 실패한 시도" in sections
    assert "4. 다음 할 일" in sections
    assert merge_sha in text
    assert "merge: 알파 기능을 병합한다" in text
    assert "feature/alpha" in sections["4. 다음 할 일"]
    assert "task_next222" in sections["4. 다음 할 일"]
    assert "task_ready333" in sections["4. 다음 할 일"]
    assert "frontend_verify_env_20261216" in sections["4. 다음 할 일"]
    assert "| `task_done111` |" not in sections["4. 다음 할 일"]
    assert "core4-collect83" not in sections["4. 다음 할 일"]


def test_cli_json_output_and_default_out_path(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    fake_orca = _write_fake_orca(tmp_path, _orca_payload())

    result = _run_session_notes(
        repo,
        "--date",
        "2026-12-20",
        "--run",
        "run_test123",
        "--json",
        "--orca-bin",
        str(fake_orca),
    )

    assert result.returncode == 0, result.stderr
    data = json.loads(result.stdout)
    payload = _orca_payload()["task-list"]["result"]["tasks"]

    assert data["run"]["run_id"] == "run_test123"
    assert data["run"]["objective"] == "판정엔진 4개 업종 적격심사 커버리지 100%"
    assert data["main_merges"][0]["subject"] == "merge: 알파 기능을 병합한다"
    assert any(item["branch"] == "feature/alpha" for item in data["worktrees"])
    assert {task["id"] for task in data["incomplete_tasks"]} == {
        "task_next222",
        "task_ready333",
    }
    assert data["incomplete_tasks"][0]["deps"] == ["task_done111"]
    assert data["tasks_total"] == len(payload)
    default_out = repo / "docs" / "handoff" / "handoff_20261220_notes_draft.md"
    assert data["output_path"] == str(default_out)
    assert default_out.exists()


def test_cli_uses_run_current_when_run_option_is_omitted(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    fake_orca = _write_fake_orca(
        tmp_path, _orca_payload(run_id="run_current999", run_current_id="run_current999")
    )

    result = _run_session_notes(
        repo,
        "--date",
        "2026-12-20",
        "--json",
        "--orca-bin",
        str(fake_orca),
    )

    assert result.returncode == 0, result.stderr
    data = json.loads(result.stdout)
    assert data["run"]["run_id"] == "run_current999"


def test_cli_reports_error_when_orca_unavailable(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    out = tmp_path / "missing.md"

    result = _run_session_notes(
        repo,
        "--date",
        "2026-12-20",
        "--run",
        "run_test123",
        "--out",
        str(out),
        "--orca-bin",
        str(tmp_path / "no-such-orca"),
    )

    assert result.returncode != 0
    assert "오류" in result.stderr
    assert not out.exists()


def test_memory_index_regroup_doc_lists_five_topic_groups() -> None:
    assert MEMORY_REGROUP_DOC.exists(), f"{MEMORY_REGROUP_DOC} 가 없다"
    text = MEMORY_REGROUP_DOC.read_text(encoding="utf-8")
    for topic in ("워커 운용", "게이트", "판정 엔진 결정", "데이터", "운영 사고"):
        assert topic in text, f"주제 묶음 '{topic}' 이 문서에 없다"
    assert "MEMORY.md" in text
    assert "적용" in text
