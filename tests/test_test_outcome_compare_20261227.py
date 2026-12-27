"""시험 실행 기록 비교(scripts/test_outcome_compare.py) 시험. 네트워크를 쓰지 않습니다."""

from __future__ import annotations

import importlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "test_outcome_compare.py"
SHARDS = ("unit-0", "unit-1", "unit-2", "unit-3", "unit-4", "unit-5", "mysql")


def write_records(directory: Path, tests: dict[str, str], *, skip_shard=None, complete=True):
    directory.mkdir(parents=True, exist_ok=True)
    for index, shard in enumerate(SHARDS):
        if shard == skip_shard:
            continue
        items = [{"nodeid": f"tests/test_base.py::test_{shard}", "outcome": "passed"}]
        if index == 0:
            items += [{"nodeid": name, "outcome": outcome} for name, outcome in tests.items()]
        payload = {"shard": shard, "complete": complete, "tests": items}
        (directory / f"shard-result-{shard}.json").write_text(json.dumps(payload), encoding="utf-8")
    return directory


def run_compare(tmp_path: Path, baseline: dict, current: dict, **current_options):
    old = write_records(tmp_path / "old", baseline)
    new = write_records(tmp_path / "new", current, **current_options)
    return subprocess.run(  # noqa: S603
        [sys.executable, str(SCRIPT), "compare", "--baseline", str(old), "--current", str(new)],
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )


TARGET = "tests/test_a.py::test_one"


@pytest.mark.parametrize("now", [None, "skipped", "xfailed"])
def test_lost_passing_test_is_violation(tmp_path: Path, now: str | None) -> None:
    current = {} if now is None else {TARGET: now}
    result = run_compare(tmp_path, {TARGET: "passed"}, current)
    assert result.returncode == 1, result.stderr
    assert TARGET in result.stdout


def test_rename_is_violation(tmp_path: Path) -> None:
    result = run_compare(tmp_path, {TARGET: "passed"}, {"tests/test_a.py::test_two": "passed"})
    assert result.returncode == 1, result.stderr


def test_legitimate_changes_pass(tmp_path: Path) -> None:
    baseline = {"tests/a.py::skip": "skipped", "tests/a.py::fixed": "skipped"}
    current = {
        "tests/a.py::skip": "skipped",
        "tests/a.py::fixed": "passed",
        "tests/a.py::new": "passed",
        "tests/a.py::new_skip": "skipped",
        "tests/test_base.py::test_unit-3": "passed",
    }
    old = write_records(tmp_path / "old", baseline)
    new = write_records(tmp_path / "new", current, skip_shard=None)
    # 통과하던 시험이 다른 조각으로 옮겨가도 위반이 아닙니다.
    moved = json.loads((new / "shard-result-unit-3.json").read_text(encoding="utf-8"))
    moved["tests"] = [{"nodeid": "tests/a.py::other", "outcome": "passed"}]
    (new / "shard-result-unit-3.json").write_text(json.dumps(moved), encoding="utf-8")
    result = subprocess.run(  # noqa: S603
        [sys.executable, str(SCRIPT), "compare", "--baseline", str(old), "--current", str(new)],
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    assert result.returncode == 0, result.stdout


@pytest.mark.parametrize("options", [{"skip_shard": "mysql"}, {"complete": False}])
def test_incomplete_current_fails(tmp_path: Path, options: dict) -> None:
    result = run_compare(tmp_path, {}, {}, **options)
    assert result.returncode == 1, result.stderr


# --------------------------------------------------------------------------- #
# ci 모드: 임시 git 저장소와 gh 대역
# --------------------------------------------------------------------------- #


def load_tool():
    assert SCRIPT.is_file(), "scripts/test_outcome_compare.py 가 없습니다"
    return importlib.import_module("scripts.test_outcome_compare")


def git(repo: Path, *args: str) -> str:
    return subprocess.run(  # noqa: S603
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],  # noqa: S607
        cwd=repo,
        capture_output=True,
        encoding="utf-8",
        check=True,
    ).stdout.strip()


def commit(repo: Path, message: str) -> str:
    git(repo, "commit", "--allow-empty", "--no-verify", "-m", message)
    return git(repo, "rev-parse", "HEAD")


def merge(repo: Path, branch: str, message: str, *, branch_message="work") -> str:
    git(repo, "checkout", "-q", "-b", branch)
    commit(repo, branch_message)
    git(repo, "checkout", "-q", "main")
    git(repo, "merge", "--no-ff", "--no-verify", "-m", message, branch)
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    path = tmp_path / "repo"
    path.mkdir()
    git(path, "init", "-q", "-b", "main")
    commit(path, "init")
    return path


def fake_gh(records: Path | None, *runs: tuple[str, str, str]):
    """runs 는 (커밋, 결론, 이벤트) 입니다. 내려받은 실행 번호를 downloaded 에 남깁니다."""

    downloaded: list[str] = []

    def gh(cmd, cwd):
        if cmd[2] == "list":
            listed = [
                {
                    "databaseId": index,
                    "headSha": sha,
                    "headBranch": "main",
                    "conclusion": conclusion,
                    "event": event,
                }
                for index, (sha, conclusion, event) in enumerate(runs)
            ]
            return subprocess.CompletedProcess(cmd, 0, json.dumps(listed), "")
        downloaded.append(cmd[3])
        if records is None:
            return subprocess.CompletedProcess(cmd, 1, "", "expired")
        target = Path(cmd[cmd.index("--dir") + 1])
        for source in records.iterdir():
            folder = target / f"shard-result-ubuntu-latest-{source.stem}"
            folder.mkdir()
            (folder / source.name).write_bytes(source.read_bytes())
        return subprocess.CompletedProcess(cmd, 0, "", "")

    gh.downloaded = downloaded
    return gh


LOST_A = "tests/test_a.py::test_one"
LOST_B = "tests/test_b.py::test_two"


@pytest.fixture
def records(tmp_path: Path) -> tuple[Path, Path]:
    return (
        write_records(tmp_path / "base", {LOST_A: "passed", LOST_B: "passed"}),
        write_records(tmp_path / "current", {}),
    )


def test_merge_trailer_approves_only_that_file(repo, records, capsys) -> None:
    tool = load_tool()
    base_records, current = records
    base = git(repo, "rev-parse", "HEAD")
    merge(repo, "w1", "merge: a\n\nTests-Modified: tests/test_a.py")
    gh = fake_gh(base_records, (base, "success", "push"))
    assert tool.run_ci(repo, current, enforce=True, gh=gh) == 1
    error = capsys.readouterr().out.split("::error::")[1]
    assert "tests/test_b.py" in error
    assert "tests/test_a.py" not in error

    merge(repo, "w2", "merge: b\n\nTests-Modified: tests/test_b.py")
    assert tool.run_ci(repo, current, enforce=True, gh=gh) == 0


def test_non_merge_and_branch_trailers_are_ignored(repo, records) -> None:
    tool = load_tool()
    base_records, current = records
    base = git(repo, "rev-parse", "HEAD")
    trailers = "\n\nTests-Modified: tests/test_a.py\nTests-Modified: tests/test_b.py"
    commit(repo, "plain" + trailers)
    merge(repo, "w1", "merge: a", branch_message="work" + trailers)
    gh = fake_gh(base_records, (base, "success", "push"))
    assert tool.run_ci(repo, current, enforce=True, gh=gh) == 1


def test_baseline_is_nearest_successful_main_push(repo, records) -> None:
    tool = load_tool()
    base_records, current = records
    oldest = git(repo, "rev-parse", "HEAD")
    wanted = commit(repo, "second")
    failed = commit(repo, "failed")
    manual = commit(repo, "manual")
    git(repo, "checkout", "-q", "-b", "side")
    unrelated = commit(repo, "not an ancestor")
    git(repo, "checkout", "-q", "main")
    head = commit(repo, "head")
    gh = fake_gh(
        base_records,
        (head, "success", "push"),
        (unrelated, "success", "push"),
        (manual, "success", "workflow_dispatch"),
        (failed, "cancelled", "push"),
        (oldest, "success", "push"),
        (wanted, "success", "push"),
    )
    tool.run_ci(repo, current, enforce=True, gh=gh)
    assert gh.downloaded == ["5"]


def test_missing_baseline_needs_reset_trailer(repo, records) -> None:
    tool = load_tool()
    _, current = records
    base = git(repo, "rev-parse", "HEAD")
    commit(repo, "plain\n\nTests-Baseline-Reset: not a merge")
    gh = fake_gh(None, (base, "success", "push"))
    assert tool.run_ci(repo, current, enforce=True, gh=gh) == 1
    assert tool.run_ci(repo, current, enforce=False, gh=gh) == 0
    merge(repo, "w1", "merge: reset\n\nTests-Baseline-Reset: expired")
    assert tool.run_ci(repo, current, enforce=True, gh=gh) == 0


def test_reset_trailer_has_no_effect_with_baseline(repo, records) -> None:
    tool = load_tool()
    base_records, current = records
    base = git(repo, "rev-parse", "HEAD")
    merge(repo, "w1", "merge: reset\n\nTests-Baseline-Reset: no effect")
    gh = fake_gh(base_records, (base, "success", "push"))
    assert tool.run_ci(repo, current, enforce=True, gh=gh) == 1


def test_incomplete_baseline_fails_and_work_branch_only_warns(repo, records, capsys) -> None:
    tool = load_tool()
    base_records, current = records
    base = git(repo, "rev-parse", "HEAD")
    commit(repo, "head")
    gh = fake_gh(base_records, (base, "success", "push"))
    assert tool.run_ci(repo, current, enforce=False, gh=gh) == 0
    assert "::warning::" in capsys.readouterr().out
    (base_records / "shard-result-mysql.json").unlink()
    write_records(current, {LOST_A: "passed", LOST_B: "passed"})
    assert tool.run_ci(repo, current, enforce=True, gh=gh) == 1


@pytest.mark.parametrize(
    ("environ", "enforced"),
    [
        ({"GITHUB_EVENT_NAME": "push", "GITHUB_REF": "refs/heads/main"}, True),
        ({"GITHUB_EVENT_NAME": "push", "GITHUB_REF": "refs/heads/work"}, False),
        ({"GITHUB_EVENT_NAME": "pull_request", "GITHUB_REF": "refs/pull/1/merge"}, False),
    ],
)
def test_only_main_push_is_enforced(environ: dict, enforced: bool) -> None:
    assert load_tool().is_main_push(environ) is enforced


def test_ci_workflow_runs_comparison_with_narrow_permissions() -> None:
    text = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    job = text.split("  cross-platform-test-verify:\n", 1)[1]
    assert "test_outcome_compare.py ci" in job
    assert job.index("ci_shard_tests.py verify") < job.index("test_outcome_compare.py ci")
    assert "actions: read\n      contents: read\n" in job
    assert "fetch-depth: 0" in job
