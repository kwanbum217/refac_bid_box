import json
import os
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
GIT_EXECUTABLE = shutil.which("git")
_run_process = subprocess.run


def _run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
    kwargs.setdefault("encoding", "utf-8")
    return _run_process(command, **kwargs)


def _git_repo(path: Path) -> None:
    assert GIT_EXECUTABLE is not None
    _run(
        [GIT_EXECUTABLE, "init", "--initial-branch=main", str(path)],
        check=True,
        capture_output=True,
    )
    _run([GIT_EXECUTABLE, "-C", str(path), "config", "user.name", "Metrics Test"], check=True)
    _run(
        [GIT_EXECUTABLE, "-C", str(path), "config", "user.email", "metrics@example.test"],
        check=True,
    )
    (path / "sample.txt").write_text("sample", encoding="utf-8")
    _run([GIT_EXECUTABLE, "-C", str(path), "add", "sample.txt"], check=True)
    _run(
        [GIT_EXECUTABLE, "-C", str(path), "commit", "-m", "chore: 테스트 자료"],
        check=True,
        capture_output=True,
    )


def test_cli_collects_paired_metrics_and_excludes_judge_votes(tmp_path):
    db = tmp_path / "orca.db"
    connection = sqlite3.connect(db)
    connection.executescript(
        """
        create table tasks(id text, task_title text, deps text, created_at text, completed_at text);
        create table dispatch_contexts(task_id text, dispatched_at text, completed_at text, status text);
        insert into tasks values ('builder', '기능 구현', '[]', '2026-10-20 09:00:00', '2026-10-20 09:20:00');
        insert into tasks values ('review', 'Review 구현', '[\"builder\"]', '2026-10-20 09:20:00', '2026-10-20 09:30:00');
        insert into tasks values ('judge', 'judge-vote 자동 판정', '[]', '2026-10-20 09:00:00', '2026-10-20 09:01:00');
        insert into dispatch_contexts values ('builder', '2026-10-20 09:00:00', '2026-10-20 09:20:00', 'completed');
        insert into dispatch_contexts values ('review', '2026-10-20 09:22:00', '2026-10-20 09:32:00', 'completed');
        insert into dispatch_contexts values ('judge', '2026-10-20 09:00:00', '2026-10-20 09:01:00', 'completed');
        """
    )
    connection.commit()
    connection.close()
    repo = tmp_path / "repo"
    repo.mkdir()
    _git_repo(repo)
    command = [
        sys.executable,
        str(ROOT / "scripts/flow_metrics.py"),
        "--db",
        str(db),
        "--repo",
        str(repo),
        "--reports-dir",
        str(tmp_path / "reports"),
        "--ledger",
        str(tmp_path / "ledger.jsonl"),
        "--since",
        "2026-10-15",
        "--until",
        "2026-12-18",
        "--dry-run",
    ]
    result = _run(command, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    row = json.loads(result.stdout)
    assert row["schema"] == "FLOW_METRICS_ROW_1"
    assert row["speed"]["builder_dispatch_to_complete"]["median_minutes"] == 20
    assert row["speed"]["review_dispatch_to_complete"]["median_minutes"] == 10
    assert row["speed"]["builder_complete_to_review_dispatch"]["median_minutes"] == 2
    assert row["quality"]["judge_vote_tasks"]["count"] == 1
    assert row["quality"]["rework_rate"]["total"] == 2
    assert not (tmp_path / "ledger.jsonl").exists()


def test_cli_dry_run_does_not_append_and_orca_database_is_read_only(tmp_path):
    db = tmp_path / "orca.db"
    connection = sqlite3.connect(db)
    connection.executescript(
        "create table tasks(id text, task_title text, deps text, created_at text, completed_at text);"
        "create table dispatch_contexts(task_id text, dispatched_at text, completed_at text, status text);"
    )
    connection.commit()
    connection.close()
    repo = tmp_path / "repo"
    repo.mkdir()
    _git_repo(repo)
    ledger = tmp_path / "ledger.jsonl"
    result = _run(
        [
            sys.executable,
            str(ROOT / "scripts/flow_metrics.py"),
            "--db",
            str(db),
            "--repo",
            str(repo),
            "--ledger",
            str(ledger),
            "--since",
            "2026-10-15",
            "--until",
            "2026-12-18",
            "--dry-run",
        ],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    connection = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    assert connection.execute("select count(*) from tasks").fetchone()[0] == 0
    connection.close()
    assert not ledger.exists()


def test_installer_defaults_to_print_only(tmp_path):
    result = _run(
        [
            sys.executable,
            str(ROOT / "scripts/install_flow_metrics_launchd.py"),
            "--destination",
            str(tmp_path / "installed.plist"),
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    assert "StartCalendarInterval" in result.stdout
    assert not (tmp_path / "installed.plist").exists()


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="POSIX 셸 가짜 gh 실행기는 Windows 에서 실행할 수 없습니다",
)
def test_ci_metrics_query_only_main_branch(tmp_path):
    db = tmp_path / "orca.db"
    connection = sqlite3.connect(db)
    connection.executescript(
        "create table tasks(id text, task_title text, deps text, created_at text, completed_at text);"
        "create table dispatch_contexts(task_id text, dispatched_at text, completed_at text, status text);"
    )
    connection.commit()
    connection.close()
    repo = tmp_path / "repo"
    repo.mkdir()
    _git_repo(repo)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    args_file = tmp_path / "gh-args"
    gh = bin_dir / "gh"
    gh.write_text(
        "#!/bin/sh\nprintf '%s\\n' \"$@\" > \"$FLOW_METRICS_GH_ARGS\"\nprintf '[]\\n'\n",
        encoding="utf-8",
    )
    gh.chmod(0o755)
    result = _run(
        [
            sys.executable,
            str(ROOT / "scripts/flow_metrics.py"),
            "--db",
            str(db),
            "--repo",
            str(repo),
            "--since",
            "2026-10-15",
            "--until",
            "2026-10-24",
            "--dry-run",
        ],
        cwd=ROOT,
        env={
            **os.environ,
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
            "FLOW_METRICS_GH_ARGS": str(args_file),
        },
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    args = args_file.read_text(encoding="utf-8").splitlines()
    assert args[args.index("--branch") + 1] == "main"


def test_revert_count_excludes_seven_day_followup_window(tmp_path):
    db = tmp_path / "orca.db"
    connection = sqlite3.connect(db)
    connection.executescript(
        "create table tasks(id text, task_title text, deps text, created_at text, completed_at text);"
        "create table dispatch_contexts(task_id text, dispatched_at text, completed_at text, status text);"
    )
    connection.commit()
    connection.close()
    repo = tmp_path / "repo"
    repo.mkdir()
    _git_repo(repo)

    def commit(subject: str, date: str) -> None:
        env = {
            **os.environ,
            "GIT_AUTHOR_DATE": date,
            "GIT_COMMITTER_DATE": date,
        }
        _run(
            [GIT_EXECUTABLE, "-C", str(repo), "commit", "--allow-empty", "-m", subject],
            check=True,
            env=env,
        )

    commit("feat: 기간 내 병합", "2026-10-20T12:00:00+00:00")
    commit('Revert "feat: 기간 내 병합"', "2026-10-26T12:00:00+00:00")
    result = _run(
        [
            sys.executable,
            str(ROOT / "scripts/flow_metrics.py"),
            "--db",
            str(db),
            "--repo",
            str(repo),
            "--since",
            "2026-10-15",
            "--until",
            "2026-10-24",
            "--dry-run",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    row = json.loads(result.stdout)
    assert row["quality"]["revert_commits"] == 0


def test_default_ledger_is_gitignored() -> None:
    """주간 실행이 main 작업 트리를 더럽혀 병합을 막지 않도록 기본 원장은 gitignore 대상이다."""
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "flow_metrics_cli", ROOT / "scripts/flow_metrics.py"
    )
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    ledger = Path(module.DEFAULT_LEDGER).as_posix()
    patterns = [
        line.strip().rstrip("/")
        for line in (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.startswith("#")
    ]
    assert any(ledger.startswith(f"{pattern}/") for pattern in patterns)
