"""흐름 지표의 git 기간 인자 회귀 시험.

git 은 --since=YYYY-MM-DD 를 그날의 현재 시각으로 해석해, 실행 시각에 따라 시작일 병합이
빠졌습니다(2026-12-21 KST 19시 이후 흐름 지표 시험 3건 실패).
"""

from __future__ import annotations

import subprocess
from datetime import UTC, datetime


def test_git_window_args_carry_time_and_timezone(monkeypatch, tmp_path):
    from scripts import flow_metrics as fm

    calls: list[list[str]] = []

    def fake_run(argv, **kwargs):
        calls.append(list(argv))
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    monkeypatch.setattr(fm, "_run_process", fake_run)
    start = datetime(2026, 10, 20, tzinfo=UTC)
    end = datetime(2026, 10, 28, 23, 59, 59, 999999, tzinfo=UTC)
    fm._git_data(tmp_path, start, end)

    window_args = [
        arg for argv in calls for arg in argv if arg.startswith(("--since=", "--until="))
    ]
    assert "--since=2026-10-20T00:00:00+00:00" in window_args
    assert "--until=2026-10-28T23:59:59+00:00" in window_args
    assert "--until=2026-11-04T23:59:59+00:00" in window_args
    assert all("T" in arg for arg in window_args)


def test_start_day_merge_counted_regardless_of_time_of_day(tmp_path):
    from scripts import flow_metrics as fm

    repo = tmp_path / "repo"
    git = fm.GIT_EXECUTABLE
    assert git is not None

    def run(*args: str, when: str | None = None) -> None:
        env = None
        if when:
            import os

            env = {**os.environ, "GIT_AUTHOR_DATE": when, "GIT_COMMITTER_DATE": when}
        subprocess.run(  # noqa: S603
            [git, "-C", str(repo), *args], check=True, capture_output=True, env=env
        )

    subprocess.run(  # noqa: S603
        [git, "init", "--initial-branch=main", str(repo)], check=True, capture_output=True
    )
    run("config", "user.name", "T")
    run("config", "user.email", "t@example.test")
    (repo / "a.txt").write_text("a", encoding="utf-8")
    run("add", "a.txt")
    run("commit", "-m", "chore: 기준", when="2026-10-01T00:00:00+00:00")
    run("checkout", "-b", "kwanbum217/early")
    (repo / "b.txt").write_text("b", encoding="utf-8")
    run("add", "b.txt")
    run("commit", "-m", "feat: 이른 구현", when="2026-10-20T00:10:00+00:00")
    run("checkout", "main")
    run(
        "merge",
        "--no-ff",
        "-m",
        "merge: 이른 병합",
        "kwanbum217/early",
        when="2026-10-20T00:20:00+00:00",
    )

    data = fm._git_data(
        repo,
        datetime(2026, 10, 20, tzinfo=UTC),
        datetime(2026, 10, 20, 23, 59, 59, 999999, tzinfo=UTC),
    )
    assert [m["subject"] for m in data["merges"]] == ["merge: 이른 병합"]
