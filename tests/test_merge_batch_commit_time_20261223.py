"""묶음 병합 커밋 시각이 실제 병합 시각을 따르는지 확인합니다."""

from __future__ import annotations

import sys
import time
from pathlib import Path

import pytest

from tests.test_merge_batch_suite_20261222 import (
    MERGE_CHAIN,
    _add_branch,
    _batch_fixture,
    _git,
    _run,
)

OLD_COMMIT_DATE = "2026-01-01T00:00:00+00:00"


def test_batch_merge_commits_use_current_time_when_main_is_old(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """직전 main 커밋이 오래됐어도 병합 커밋에는 실제 병합 시각이 남습니다."""
    monkeypatch.setenv("GIT_AUTHOR_DATE", OLD_COMMIT_DATE)
    monkeypatch.setenv("GIT_COMMITTER_DATE", OLD_COMMIT_DATE)
    fixture = _batch_fixture(tmp_path)
    repo = fixture["repo"]
    for index in (1, 2):
        _add_branch(
            repo,
            tmp_path / f"wt_b{index}",
            f"feat/b{index}",
            f"b{index}.txt",
            f"feat: {index}번 브랜치",
        )
    env = {
        key: value
        for key, value in fixture["env"].items()
        if key not in {"GIT_AUTHOR_DATE", "GIT_COMMITTER_DATE"}
    }

    started = int(time.time())
    proc = _run(
        [
            sys.executable,
            str(MERGE_CHAIN),
            "--batch",
            "feat/b1",
            "feat/b2",
            "--repo",
            str(repo),
            "--json",
        ],
        tmp_path,
        env=env,
    )
    finished = int(time.time())

    assert proc.returncode == 0, proc.stderr or proc.stdout
    stamps = [
        int(value) for value in _git(repo, "log", "--merges", "--format=%ct", "main").stdout.split()
    ]
    assert len(stamps) == 2
    assert stamps[0] - stamps[1] == 60
    assert started <= stamps[0] <= finished


@pytest.mark.parametrize(
    ("base_ts", "count", "now", "expected"),
    [(1_000, 3, 100_000, 99_820), (100_000, 3, 100_010, 100_000), (200_000, 1, 100_000, 200_000)],
)
def test_batch_base_timestamp_never_goes_before_base(
    base_ts: int, count: int, now: int, expected: int
) -> None:
    """기준 시각은 직전 main 커밋보다 앞서지 않습니다."""
    from scripts.orca_merge_chain import _batch_base_timestamp

    assert _batch_base_timestamp(base_ts, count, now) == expected
