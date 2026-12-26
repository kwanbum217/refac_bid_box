"""자동 병합 반복 실패 차단과 화면 증거 사전 검사 시험.

임시 git 저장소와 합성 Orca DB 로만 시험하고 병합 체인 호출은 가짜로 바꿉니다.
"""

from __future__ import annotations

import json
import subprocess
from datetime import timedelta

import pytest

from tests.test_orca_auto_merge_20261221 import (
    _branch_head,
    _builder_task,
    _git,
    _init_repo,
    _make_branch,
    _make_db,
    _pass_report,
    _review_task,
    _run,
    _update_builder_report_commit,
    _write_builder_capsule,
    _write_report,
    _write_review_capsule,
)
from tests.test_orca_auto_merge_20261221 import (
    clean_env as _clean_env_fixture,
)

clean_env = _clean_env_fixture
SCREEN = "frontend/src/app.js"


def _setup(tmp_path, specs):
    """specs: (브랜치, 파일 사전) 목록. 리뷰 완료 순서는 목록 순서입니다."""
    repo = _init_repo(tmp_path)
    tasks = []
    for index, (branch, files) in enumerate(specs, start=1):
        builder, review = f"task_builder{index}", f"task_review{index}"
        _make_branch(repo, branch, f"feat: 시험 {index}", files)
        _write_builder_capsule(repo, builder, branch)
        rel = _write_review_capsule(repo, review, builder)
        _write_report(repo, rel, _pass_report(review, branch, _branch_head(repo, branch)))
        tasks.append(_builder_task(builder, f".orca/capsules/{builder}/capsule.yaml"))
        tasks.append(_review_task(review, f"2026-12-21T0{index}:00:00Z"))
    return repo, _make_db(tmp_path, tasks)


class _Chain:
    """실패 브랜치를 지정할 수 있는 가짜 병합 체인입니다."""

    def __init__(self, module, monkeypatch, step="merge", detail="merge 실패: CONFLICT"):
        self.calls: list[str] = []
        self.notices: list[str] = []
        self.failing: set[str] = set()
        self.step = step
        self.detail = detail
        monkeypatch.setattr(module, "run_merge_chain", self.merge)
        monkeypatch.setattr(module, "send_notification", self.notify)

    def merge(self, repo, branch, **kwargs):
        self.calls.append(branch)
        if branch not in self.failing:
            return subprocess.CompletedProcess(["merge"], 0, '{"ok": true}', "")
        stopped = {"branch": branch, "step": self.step, "detail": self.detail}
        return subprocess.CompletedProcess(["merge"], 1, json.dumps({"stopped": stopped}), "")

    def notify(self, notify, subject, body, run_id=None):
        self.notices.append(subject)
        return {"ok": True, "body": body}


def _reasons(payload):
    return [item.get("reason") for item in payload["skipped"]]


def _advance(repo, branch, path, content):
    _git(repo, "checkout", branch)
    (repo / path).parent.mkdir(parents=True, exist_ok=True)
    (repo / path).write_text(content, encoding="utf-8")
    _git(repo, "add", path)
    _git(repo, "commit", "-m", "fix: 추가")
    _git(repo, "checkout", "main")


def _rereview(repo, branch, index=1):
    _update_builder_report_commit(repo, f"task_builder{index}", branch)
    review = f"task_review{index}"
    _write_report(
        repo,
        f".orca/reports/{review}.json",
        _pass_report(review, branch, _branch_head(repo, branch)),
    )


def _write_evidence(repo, branch):
    tree = _git(repo, "rev-parse", f"{branch}^{{tree}}").stdout.strip()
    _write_report(
        repo,
        ".cache/frontend_verify_evidence.json",
        {
            "schema": "FRONTEND_VERIFY_V1",
            "tree": tree,
            "exit_code": 0,
            "worktree_clean": True,
            "journeys": [{"nodeid": "tests/e2e.py::test_a", "outcome": "passed"}],
        },
    )


def test_deterministic_failure_is_not_retried_and_notified_once(tmp_path, clean_env, monkeypatch):
    branch = "kwanbum217/conflict"
    repo, db = _setup(tmp_path, [(branch, None)])
    chain = _Chain(clean_env, monkeypatch)
    chain.failing.add(branch)

    _run(clean_env, repo, db, "--notify", "term_c")
    second, code = _run(clean_env, repo, db, "--notify", "term_c")
    sent = len(chain.notices)
    _run(clean_env, repo, db, "--notify", "term_c")

    assert chain.calls == [branch]
    assert code == 0
    assert _reasons(second) == ["repeat_failure_held"]
    assert second["skipped"][0]["release_condition"]
    assert len([s for s in chain.notices if "보류" in s]) == 1
    assert len([s for s in chain.notices if "병합 실패" in s]) == 1
    assert len(chain.notices) == sent


@pytest.mark.parametrize("change", ["branch_commit", "base_commit", "retry_option"])
def test_held_branch_is_retried_when_released(tmp_path, clean_env, monkeypatch, change):
    branch = "kwanbum217/retry"
    repo, db = _setup(tmp_path, [(branch, None)])
    chain = _Chain(clean_env, monkeypatch)
    chain.failing.add(branch)
    _run(clean_env, repo, db)
    held, _ = _run(clean_env, repo, db)
    assert chain.calls == [branch]
    assert _reasons(held) == ["repeat_failure_held"]

    extra: tuple[str, ...] = ()
    if change == "branch_commit":
        _advance(repo, branch, "src/more.py", "x = 1\n")
        _rereview(repo, branch)
    elif change == "base_commit":
        _advance(repo, "main", "src/base.py", "y = 1\n")
    else:
        extra = ("--retry-branch", branch)
    _run(clean_env, repo, db, *extra)

    assert chain.calls == [branch, branch]


def test_consecutive_failures_stop_at_three_even_if_base_moves(tmp_path, clean_env, monkeypatch):
    branch = "kwanbum217/cap"
    repo, db = _setup(tmp_path, [(branch, None)])
    chain = _Chain(clean_env, monkeypatch)
    chain.failing.add(branch)

    for index in range(5):
        _run(clean_env, repo, db)
        _advance(repo, "main", f"src/base{index}.py", "y = 1\n")

    assert len(chain.calls) == 3


def test_transient_failure_retries_after_delay(tmp_path, clean_env, monkeypatch):
    branch = "kwanbum217/transient"
    repo, db = _setup(tmp_path, [(branch, None)])
    chain = _Chain(clean_env, monkeypatch, step="push", detail="push 실패: network")
    chain.failing.add(branch)
    _run(clean_env, repo, db)
    _run(clean_env, repo, db)
    assert chain.calls == [branch]

    later = clean_env._now_utc() + timedelta(minutes=31)
    monkeypatch.setattr(clean_env, "_now_utc", lambda: later)
    _run(clean_env, repo, db)

    assert chain.calls == [branch, branch]


def test_corrupt_state_file_means_no_record(tmp_path, clean_env, monkeypatch):
    branch = "kwanbum217/corrupt"
    repo, db = _setup(tmp_path, [(branch, None)])
    chain = _Chain(clean_env, monkeypatch)
    chain.failing.add(branch)
    _run(clean_env, repo, db)
    state = repo / ".cache" / "orca_auto_merge" / "state" / "failures.json"
    assert state.is_file()
    state.write_text("{broken", encoding="utf-8")

    _run(clean_env, repo, db)

    assert chain.calls == [branch, branch]


def test_screen_change_without_evidence_skips_chain_and_merges_next(
    tmp_path, clean_env, monkeypatch
):
    screen, other = "kwanbum217/screen", "kwanbum217/other"
    repo, db = _setup(tmp_path, [(screen, {SCREEN: "a\n"}), (other, None)])
    chain = _Chain(clean_env, monkeypatch)

    payload, code = _run(clean_env, repo, db, "--once", "--notify", "term_c")

    assert code == 0
    assert chain.calls == [other]
    assert "frontend_evidence_missing" in _reasons(payload)
    _write_evidence(repo, screen)
    _run(clean_env, repo, db, "--once")
    assert chain.calls[1] == screen


def test_evidence_rejection_is_released_by_new_evidence(tmp_path, clean_env, monkeypatch):
    branch = "kwanbum217/hook"
    repo, db = _setup(tmp_path, [(branch, {SCREEN: "a\n"})])
    _write_evidence(repo, branch)
    chain = _Chain(clean_env, monkeypatch, detail="[premerge-frontend-verify] 증거 거부")
    chain.failing.add(branch)
    _run(clean_env, repo, db)
    held, _ = _run(clean_env, repo, db)
    assert chain.calls == [branch]
    assert _reasons(held) == ["repeat_failure_held"]

    evidence = repo / ".cache" / "frontend_verify_evidence.json"
    evidence.write_text(evidence.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    _run(clean_env, repo, db)

    assert chain.calls == [branch, branch]


def test_held_branch_does_not_block_later_candidate(tmp_path, clean_env, monkeypatch):
    bad, good = "kwanbum217/bad", "kwanbum217/good"
    repo, db = _setup(tmp_path, [(bad, None), (good, {"src/good.py": "g = 1\n"})])
    calls: list[str] = []

    def fake_batch(repo_path, branch, **kwargs):
        calls.append(branch)
        if branch == bad:
            proc = subprocess.CompletedProcess(["merge"], 1, "충돌", "충돌")
            proc.merge_skipped_reason = "merge_conflict"
            proc.merge_skipped_detail = "CONFLICT"
            return proc
        return subprocess.CompletedProcess(["merge"], 0, "", "")

    monkeypatch.setattr(clean_env, "run_merge_chain", fake_batch)
    _run(clean_env, repo, db)
    calls.clear()

    payload, _ = _run(clean_env, repo, db)

    assert calls == [good]
    assert "repeat_failure_held" in _reasons(payload)


def test_transient_failure_is_never_held_forever(tmp_path, clean_env, monkeypatch):
    branch = "kwanbum217/long-transient"
    repo, db = _setup(tmp_path, [(branch, None)])
    chain = _Chain(clean_env, monkeypatch, step="push", detail="push 실패: network")
    chain.failing.add(branch)
    clock = [clean_env._now_utc()]
    monkeypatch.setattr(clean_env, "_now_utc", lambda: clock[0])
    monkeypatch.setattr(clean_env, "_now_iso", lambda: clock[0].strftime("%Y-%m-%dT%H:%M:%SZ"))

    def run_after(delta):
        clock[0] += delta
        _run(clean_env, repo, db)
        return len(chain.calls)

    assert run_after(timedelta(0)) == 1
    assert run_after(timedelta(minutes=31)) == 2
    assert run_after(timedelta(minutes=31)) == 3
    assert run_after(timedelta(minutes=31)) == 3
    assert run_after(timedelta(hours=6)) == 4
    assert run_after(timedelta(minutes=31)) == 4
    assert run_after(timedelta(hours=6)) == 5


def test_transient_history_does_not_use_up_deterministic_cap(tmp_path, clean_env, monkeypatch):
    branch = "kwanbum217/mixed"
    repo, db = _setup(tmp_path, [(branch, None)])
    chain = _Chain(clean_env, monkeypatch, step="push", detail="push 실패: network")
    chain.failing.add(branch)
    clock = [clean_env._now_utc()]
    monkeypatch.setattr(clean_env, "_now_utc", lambda: clock[0])
    monkeypatch.setattr(clean_env, "_now_iso", lambda: clock[0].strftime("%Y-%m-%dT%H:%M:%SZ"))
    for _ in range(3):
        _run(clean_env, repo, db)
        clock[0] += timedelta(minutes=31)

    chain.step, chain.detail = "merge", "merge 실패: CONFLICT"
    clock[0] += timedelta(hours=6)
    for index in range(5):
        _run(clean_env, repo, db)
        _advance(repo, "main", f"src/base{index}.py", "y = 1\n")

    assert len(chain.calls) == 6


@pytest.mark.parametrize(
    ("step", "detail"),
    [
        (
            "merge",
            "merge 실패: fatal: Unable to create '/r/.git/index.lock': File exists.\n"
            "Another git process seems to be running in this repository",
        ),
        (
            "merge_conflict",
            "fatal: Unable to create '/r/.git/index.lock': File exists.",
        ),
        (
            "merge",
            "merge 실패: error: Your local changes to the following files would be "
            "overwritten by merge:\n\tsrc/a.py",
        ),
        (
            "merge",
            "merge 실패: error: The following untracked working tree files would be "
            "overwritten by merge:\n\tsrc/a.py",
        ),
        ("evidence", "묶음 전량 시험 작업 트리가 깨끗하지 않습니다 (worktree_clean)."),
        ("full_suite", "exit=1; 묶음 증거의 worktree_clean 이 참이 아닙니다."),
        ("dirty_worktree", "작업 트리가 dirty 합니다:  M src/a.py"),
    ],
)
def test_repository_state_failure_is_transient(clean_env, step, detail):
    assert clean_env.classify_failure(step, detail) == "transient"


@pytest.mark.parametrize(
    "detail",
    [
        "exit=1; 1 failed, 9 passed\nfatal: Unable to create '/r/.git/index.lock': File exists.",
        "merge 실패: CONFLICT (content): Merge conflict in src/a.py",
    ],
)
def test_test_failure_and_conflict_stay_deterministic(clean_env, detail):
    assert clean_env.classify_failure("merge", detail) == "deterministic"


@pytest.mark.parametrize("signature", ["unknown", "same-as-failure"])
def test_uncertain_evidence_retries_until_cap(tmp_path, clean_env, monkeypatch, signature):
    branch = "kwanbum217/uncertain"
    repo, db = _setup(tmp_path, [(branch, {SCREEN: "a\n"})])
    monkeypatch.setattr(
        clean_env, "check_frontend_evidence", lambda *args: (None, signature), raising=False
    )
    chain = _Chain(clean_env, monkeypatch, detail="[premerge-frontend-verify] 증거 거부")
    chain.failing.add(branch)

    _run(clean_env, repo, db)
    _run(clean_env, repo, db)
    assert chain.calls == [branch, branch]

    for _ in range(3):
        payload, _code = _run(clean_env, repo, db)

    assert chain.calls == [branch, branch, branch]
    assert _reasons(payload) == ["repeat_failure_held"]
