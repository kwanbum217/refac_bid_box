"""야간 병합을 막았던 도구 결함과 예열 집계 오류의 재발 방지 시험."""

from __future__ import annotations

import json
import subprocess
import tempfile
from pathlib import Path
from unittest.mock import MagicMock

import pytest


def _git(repo: Path, *args: str) -> str:
    argv = ["git", "-C", str(repo), *args]
    return subprocess.run(argv, check=True, capture_output=True, text=True).stdout.strip()  # noqa: S603


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "user.name", "tester")
    _git(root, "config", "user.email", "tester@example.com")
    _git(root, "commit", "-q", "--allow-empty", "-m", "base")
    _git(root, "switch", "-q", "-c", "work/branch")
    for name in ("a.txt", "b.txt"):
        (root / name).write_text(name, encoding="utf-8")
        _git(root, "add", name)
        _git(root, "commit", "-q", "-m", name)
    return root


@pytest.mark.parametrize("existing", [None, {"branch": "HEAD", "commit": "", "commit_count": 0}])
def test_보고서의_브랜치와_커밋_수는_git_실제_값이다(repo, tmp_path, existing):
    from scripts.orca_run_verification import fill_report

    path = tmp_path / "report.json"
    if existing is not None:
        path.write_text(json.dumps({**existing, "notes": "유지"}), encoding="utf-8")
    report = fill_report(path, repo=repo, commands=[])
    assert report["branch"] == "work/branch"
    assert report["commit"] == _git(repo, "rev-parse", "HEAD")
    assert report["commit_count"] == 2
    assert report["changed_files"] == ["a.txt", "b.txt"]
    assert json.loads(path.read_text(encoding="utf-8"))["commit_count"] == 2
    if existing is not None:
        assert report["notes"] == "유지"


def test_분리된_HEAD_에서는_기존_브랜치_이름을_지우지_않는다(repo, tmp_path):
    from scripts.orca_run_verification import fill_report

    path = tmp_path / "report.json"
    path.write_text(json.dumps({"branch": "work/branch"}), encoding="utf-8")
    _git(repo, "switch", "-q", "--detach")
    report = fill_report(path, repo=repo, commands=[])
    assert report["branch"] == "work/branch"
    assert report["commit_count"] == 2


def test_병합_시험_트리는_시스템_임시_폴더_밖에_만들고_치운다(repo, tmp_path, monkeypatch):
    from scripts import orca_merge_chain

    system_tmp = tmp_path / "system-tmp"
    system_tmp.mkdir()
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(system_tmp))
    monkeypatch.setattr(Path, "home", lambda: home)
    monkeypatch.setattr(orca_merge_chain, "_refresh_state_source_commit", lambda *_: None)

    target = orca_merge_chain._prepare_merge_result_worktree(repo, "main", "work/branch")
    try:
        assert (target / "b.txt").is_file()
        assert target.is_relative_to(home)
        assert list(system_tmp.iterdir()) == []
    finally:
        orca_merge_chain._remove_temp_merge_worktree(repo, target)
    assert not target.parent.exists()


def test_시간_상한에_걸린_예열은_성공으로_세지_않는다(monkeypatch):
    from src.rag.structured_data import QUERY_TIME_LIMIT_HINT
    from src.tasks import rag_stats_warm

    answers = iter(
        [{"insufficiency_hints": [QUERY_TIME_LIMIT_HINT]}, {"insufficiency_hints": ["다른 안내"]}]
    )
    monkeypatch.setattr(rag_stats_warm, "retrieve_structured_data", lambda *_: next(answers))
    outcome = rag_stats_warm.warm_rag_region_stats(
        MagicMock(), questions=rag_stats_warm.warm_questions()[:2]
    )
    assert outcome["status"] == "partial_success"
    assert (outcome["succeeded"], outcome["failed"]) == (1, 1)
    assert outcome["failures"][0]["error_type"] == "QueryTimeLimitExceeded"
