#!/usr/bin/env python3
"""
scripts/test_outcome_compare.py

CI 가 남긴 시험별 실행 기록을 비교해, 기준에서 통과한 시험이 사라지거나 건너뛰어지면 실패합니다.
소스 코드는 해석하지 않습니다. docs/ops/test_integrity.md 참고.

- compare: 내려받은 두 기록 폴더를 비교합니다.
- ci: 기준 실행을 골라 내려받고 승인 트레일러를 적용합니다.
  main push 는 실패시키고 그 밖의 이벤트는 경고만 냅니다.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess  # nosec B404 - 셸 없이 고정 토큰 인자 목록만 실행합니다
import sys
import tempfile
from collections.abc import Callable, Sequence
from pathlib import Path

_repo_root = Path(__file__).resolve().parent.parent
if str(_repo_root) not in sys.path:
    sys.path.insert(0, str(_repo_root))

from scripts.ci_shard_tests import CROSS_PLATFORM_SHARD_IDS, normalize_node_id  # noqa: E402

WORKFLOW = "ci.yml"
ARTIFACT_PATTERN = "shard-result-ubuntu-latest-*"
RESULT_GLOB = "shard-result-*.json"
OUTCOMES = frozenset({"passed", "failed", "error", "skipped", "xfailed"})
LOST_OUTCOMES = frozenset({"skipped", "xfailed"})
APPROVE_KEY = "Tests-Modified"
RESET_KEY = "Tests-Baseline-Reset"
RUN_LIST_LIMIT = 200

Runner = Callable[[Sequence[str], Path], "subprocess.CompletedProcess[str]"]


class CheckError(Exception):
    """기록이나 기준을 신뢰할 수 없어 비교할 수 없는 상태입니다."""


def run_process(cmd: Sequence[str], cwd: Path, stdin: str | None = None):
    return subprocess.run(  # nosec B603 - 셸을 쓰지 않는 인자 목록입니다
        list(cmd),
        cwd=cwd,
        input=stdin,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )


def _clean(text: str) -> str:
    """로그에 워크플로 명령이 새 줄로 끼어들지 못하게 제어 문자를 없앱니다."""
    return "".join(ch if ch.isprintable() else " " for ch in str(text))


def load_records(
    directory: Path, shard_ids: Sequence[str] = CROSS_PLATFORM_SHARD_IDS
) -> dict[str, str]:
    """폴더 아래의 조각 결과를 읽어 nodeid 별 결과를 돌려줍니다. 불완전하면 CheckError 입니다."""
    records: dict[str, str] = {}
    seen: set[str] = set()
    problems: list[str] = []
    for path in sorted(Path(directory).rglob(RESULT_GLOB)):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            shard = payload["shard"]
            tests = payload["tests"]
            if not isinstance(shard, str) or not isinstance(tests, list):
                raise ValueError("shard 또는 tests 형식 오류")
            if payload.get("complete") is not True:
                problems.append(f"{shard} 조각이 완료되지 않았습니다(complete != true)")
            if not tests:
                problems.append(f"{shard} 조각의 시험이 0건입니다")
            if shard in seen:
                problems.append(f"{shard} 조각 결과가 두 번 있습니다")
            seen.add(shard)
            for item in tests:
                node_id = normalize_node_id(item["nodeid"])
                outcome = item["outcome"]
                if not node_id or outcome not in OUTCOMES:
                    raise ValueError(f"항목 형식 오류: {outcome!r}")
                if node_id in records:
                    problems.append(f"중복 기록된 시험: {node_id}")
                records[node_id] = outcome
        except (OSError, ValueError, KeyError, TypeError) as exc:
            problems.append(f"{path.name} 을 읽을 수 없습니다: {exc}")

    missing = [shard for shard in shard_ids if shard not in seen]
    if missing:
        problems.append("빠진 조각: " + ", ".join(missing))
    if not records:
        problems.append("시험이 0건입니다")
    if problems:
        raise CheckError("; ".join(_clean(p) for p in problems[:10]))
    return records


def compare(
    baseline: dict[str, str], current: dict[str, str]
) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    """(사라지거나 건너뛴 시험, 실패로 바뀐 시험) 을 돌려줍니다. 이름은 짝짓지 않습니다."""
    lost: list[tuple[str, str]] = []
    broken: list[tuple[str, str]] = []
    for node_id in sorted(n for n, outcome in baseline.items() if outcome == "passed"):
        now = current.get(node_id, "missing")
        if now == "missing" or now in LOST_OUTCOMES:
            lost.append((node_id, now))
        elif now != "passed":
            broken.append((node_id, now))
    return lost, broken


def _git(repo: Path, *args: str, stdin: str | None = None) -> str:
    proc = run_process(["git", *args], repo, stdin)
    if proc.returncode != 0:
        raise CheckError(f"git {args[0]} 실패: {_clean(proc.stderr.strip())}")
    return proc.stdout


def trailer_values(repo: Path, commit: str, key: str) -> list[str]:
    message = _git(repo, "log", "-1", "--format=%B", commit)
    parsed = _git(repo, "interpret-trailers", "--parse", "--no-divider", stdin=message)
    values = []
    for line in parsed.splitlines():
        name, separator, value = line.partition(":")
        if separator and name.strip().lower() == key.lower() and value.strip():
            values.append(value.strip())
    return values


def approved_paths(repo: Path, base_sha: str) -> set[str]:
    """기준 다음부터 HEAD 까지 첫 부모 이력의 병합 커밋이 승인한 시험 파일입니다."""
    merges = _git(repo, "rev-list", "--first-parent", "--merges", f"{base_sha}..HEAD").split()
    return {
        value
        for sha in merges
        for value in trailer_values(repo, sha, APPROVE_KEY)
        if value.startswith("tests/")
    }


def reset_reason(repo: Path) -> str | None:
    parents = _git(repo, "rev-list", "--parents", "-n", "1", "HEAD").split()[1:]
    if len(parents) < 2:
        return None
    values = trailer_values(repo, "HEAD", RESET_KEY)
    return values[0] if values else None


def choose_baseline(repo: Path, runs: list[dict], *, first_parent: bool) -> dict | None:
    """HEAD 를 뺀 이력에서 가장 가까운, main push 로 성공한 실행을 고릅니다."""
    by_sha: dict[str, dict] = {}
    for run in runs:
        kind = (run.get("conclusion"), run.get("event"), run.get("headBranch"))
        if kind == ("success", "push", "main"):
            by_sha.setdefault(run.get("headSha", ""), run)
    order = ["--first-parent"] if first_parent else ["--topo-order"]
    head, *history = _git(repo, "rev-list", *order, "HEAD").split()
    return next((by_sha[sha] for sha in history if sha != head and sha in by_sha), None)


def fetch_baseline(repo: Path, *, first_parent: bool, gh: Runner) -> tuple[dict, dict[str, str]]:
    listed = gh(
        [
            "gh", "run", "list",
            "--workflow", WORKFLOW,
            "--branch", "main",
            "--event", "push",
            "--status", "success",
            "--limit", str(RUN_LIST_LIMIT),
            "--json", "databaseId,headSha,headBranch,event,conclusion",
        ],
        repo,
    )  # fmt: skip
    if listed.returncode != 0:
        raise CheckError(f"gh run list 실패: {_clean(listed.stderr.strip())}")
    try:
        run = choose_baseline(repo, json.loads(listed.stdout), first_parent=first_parent)
    except (ValueError, TypeError, AttributeError) as exc:
        raise CheckError(f"gh run list 결과를 읽을 수 없습니다: {exc}") from exc
    if run is None:
        raise CheckError("이력에서 성공한 main 실행을 찾지 못했습니다")

    with tempfile.TemporaryDirectory() as directory:
        downloaded = gh(
            [
                "gh", "run", "download", str(int(run["databaseId"])),
                "--pattern", ARTIFACT_PATTERN,
                "--dir", directory,
            ],
            repo,
        )  # fmt: skip
        if downloaded.returncode != 0:
            raise CheckError(
                f"실행 {run['databaseId']} 의 기록을 받지 못했습니다(보관 기간 90일): "
                f"{_clean(downloaded.stderr.strip())}"
            )
        return run, load_records(Path(directory))


def _print_tests(title: str, items: list[tuple[str, str]]) -> None:
    if items:
        print(f"{title} ({len(items)}건):")
        for node_id, now in items:
            print(f"  - {_clean(node_id)} [{now}]")


def _judge(repo: Path, current_dir: Path, *, enforce: bool, gh: Runner) -> str | None:
    """실패 사유를 돌려줍니다. 통과면 None 입니다."""
    current = load_records(current_dir)
    try:
        run, baseline = fetch_baseline(repo, first_parent=enforce, gh=gh)
    except CheckError as exc:
        reason = reset_reason(repo)
        if reason:
            print(f"기준 없음을 {RESET_KEY} 트레일러로 통과시킵니다: {_clean(reason)} ({exc})")
            return None
        return (
            f"기준 기록이 없습니다: {exc}. 일시 오류면 작업을 다시 실행하고, 기록이 만료됐거나 "
            f"복구할 수 없으면 HEAD 병합 커밋 메시지 끝에 '{RESET_KEY}: <이유>' 를 적으십시오."
        )

    base_sha = run["headSha"]
    print(f"기준: 실행 {run['databaseId']} (커밋 {base_sha[:8]}), 시험 {len(baseline)}건")
    print(f"현재: 시험 {len(current)}건")
    lost, broken = compare(baseline, current)
    approved = approved_paths(repo, base_sha)
    allowed = [item for item in lost if item[0].split("::", 1)[0] in approved]
    violations = [item for item in lost if item not in allowed]
    _print_tests("실패로 바뀐 시험(시험 단계가 판정합니다)", broken)
    _print_tests(f"{APPROVE_KEY} 로 승인되어 통과", allowed)
    _print_tests("사라지거나 건너뛴 시험", violations)
    if not violations:
        return None
    files = sorted({node_id.split("::", 1)[0] for node_id, _ in violations})
    return (
        f"통과하던 시험 {len(violations)}건이 사라지거나 건너뛰어졌습니다. 승인된 수정이면 "
        "main 병합 커밋 메시지 끝에 다음을 적으십시오: "
        + ", ".join(f"'{APPROVE_KEY}: {_clean(path)}'" for path in files)
    )


def run_ci(repo: Path, current_dir: Path, *, enforce: bool, gh: Runner = run_process) -> int:
    try:
        failure = _judge(repo, current_dir, enforce=enforce, gh=gh)
    except (CheckError, OSError, KeyError, ValueError) as exc:
        failure = f"비교할 수 없습니다: {_clean(exc)}"
    if failure is None:
        print("시험 실행 기록 비교: 통과")
        return 0
    escaped = failure.replace("%", "%25")
    print(f"::{'error' if enforce else 'warning'}::{escaped}")
    return 1 if enforce else 0


def is_main_push(environ: dict[str, str]) -> bool:
    """이벤트 정보가 없는 로컬 실행은 main 과 같이 엄격하게 판정합니다."""
    event = environ.get("GITHUB_EVENT_NAME")
    if not event:
        return True
    return event == "push" and environ.get("GITHUB_REF") == "refs/heads/main"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="시험 실행 기록 비교")
    commands = parser.add_subparsers(dest="command", required=True)
    pair = commands.add_parser("compare")
    pair.add_argument("--baseline", type=Path, required=True)
    pair.add_argument("--current", type=Path, required=True)
    ci = commands.add_parser("ci")
    ci.add_argument("--current", type=Path, required=True)
    ci.add_argument("--repo", type=Path, default=Path("."))
    args = parser.parse_args(argv)

    if args.command == "ci":
        return run_ci(args.repo, args.current, enforce=is_main_push(dict(os.environ)))

    try:
        lost, broken = compare(load_records(args.baseline), load_records(args.current))
    except CheckError as exc:
        print(f"비교할 수 없습니다: {exc}")
        return 1
    _print_tests("실패로 바뀐 시험", broken)
    _print_tests("사라지거나 건너뛴 시험", lost)
    print(f"위반 {len(lost)}건")
    return 1 if lost else 0


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    raise SystemExit(main())
