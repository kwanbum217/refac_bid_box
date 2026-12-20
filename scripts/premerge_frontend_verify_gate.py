#!/usr/bin/env python3
"""
scripts/premerge_frontend_verify_gate.py

main 브랜치에 화면 변경을 병합할 때 FRONTEND_VERIFY_V1 증거가 MERGE_HEAD tree 와
정확히 같은지 검증하는 prepare-commit-msg 게이트입니다. 화면 변경 경로는 frontend/,
src/app/templates/, src/app/static/, 그리고 화면 라우트·정적 마운트를 담은
src/app/api/ui.py 와 src/app/main.py 입니다. 증거는 git 공통 디렉터리의
.cache/frontend_verify_evidence.json 에서 읽으며, 증거가 없거나 tree 가 다르거나
exit_code 가 0 이 아니거나 worktree_clean 이 true 가 아니거나 journeys 가 비어 있거나
passed 가 아닌 여정이 있으면 fail-closed 로 거부합니다. 대상 브랜치가 main 이 아니거나
MERGE_HEAD 가 없는 일반 커밋이거나 화면 변경이 없으면 즉시 통과합니다.
commit source 가 merge 가 아니어도 MERGE_HEAD 가 있으면 병합으로 보고 검사합니다.
"""

from __future__ import annotations

import argparse
import json
import subprocess  # nosec B404 - 고정된 인자 목록으로만 git 을 호출합니다
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

Runner = Callable[[Sequence[str]], subprocess.CompletedProcess[str]]

SCHEMA = "FRONTEND_VERIFY_V1"
DEFAULT_EVIDENCE_PATH = Path(".cache/frontend_verify_evidence.json")
SCREEN_CHANGE_PREFIXES = (
    "frontend/",
    "src/app/templates/",
    "src/app/static/",
)
SCREEN_ROUTE_MODULES = frozenset({"src/app/api/ui.py", "src/app/main.py"})


def run_process(cmd: Sequence[str]) -> subprocess.CompletedProcess[str]:
    """셸 없이 고정 토큰 인자 목록으로 프로세스를 실행합니다."""
    return subprocess.run(  # nosec B603 - 호출부가 고정 토큰 목록을 전달합니다
        list(cmd),
        capture_output=True,
        text=True,
        check=False,
    )


def _git(runner: Runner, args: Sequence[str]) -> subprocess.CompletedProcess[str]:
    return runner(["git", *args])


def is_screen_change(path: str) -> bool:
    """변경 경로가 화면 표시에 영향을 주는지 판정합니다."""
    normalized = path.strip().replace("\\", "/")
    if not normalized:
        return False
    if normalized in SCREEN_ROUTE_MODULES:
        return True
    return any(normalized.startswith(prefix) for prefix in SCREEN_CHANGE_PREFIXES)


def screen_changes(paths: Sequence[str]) -> list[str]:
    return [path for path in paths if is_screen_change(path)]


def resolve_evidence_path(evidence_path: Path | None, runner: Runner) -> Path:
    if evidence_path is not None:
        return Path(evidence_path)
    proc = _git(runner, ["rev-parse", "--git-common-dir"])
    if proc.returncode != 0 or not proc.stdout.strip():
        return DEFAULT_EVIDENCE_PATH
    common_dir = Path(proc.stdout.strip())
    if common_dir.name == ".git":
        return common_dir.parent / DEFAULT_EVIDENCE_PATH
    return common_dir / DEFAULT_EVIDENCE_PATH


def load_evidence(path: Path) -> tuple[dict[str, Any] | None, str]:
    if not path.is_file():
        return None, f"{path} 파일이 없습니다."
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return None, f"{path} 파일을 읽지 못했습니다: {exc}"
    if not isinstance(payload, dict):
        return None, f"{path} 내용이 JSON 객체가 아닙니다."
    return payload, ""


def _merge_head_commit(runner: Runner, source_commit: str | None) -> str | None:
    ref = f"{source_commit}^{{commit}}" if source_commit else "MERGE_HEAD^{commit}"
    proc = _git(runner, ["rev-parse", "--verify", ref])
    if proc.returncode != 0:
        return None
    return proc.stdout.strip()


def _changed_screen_files(runner: Runner, merge_head: str) -> tuple[list[str] | None, str]:
    proc = _git(runner, ["diff", "--name-only", f"HEAD...{merge_head}"])
    if proc.returncode != 0:
        detail = proc.stderr.strip() or proc.stdout.strip()
        return None, f"MERGE_HEAD 대비 변경 파일을 계산하지 못했습니다: {detail}"
    paths = [line.strip() for line in proc.stdout.splitlines() if line.strip()]
    return screen_changes(paths), ""


def verify_premerge_gate(
    *,
    target_branch: str = "main",
    evidence_path: Path | None = None,
    source_commit: str | None = None,
    commit_source: str | None = "merge",
    runner: Runner = run_process,
) -> tuple[int, str]:
    branch_proc = _git(runner, ["rev-parse", "--abbrev-ref", "HEAD"])
    if branch_proc.returncode != 0:
        detail = branch_proc.stderr.strip() or branch_proc.stdout.strip()
        return 1, f"[premerge-frontend-verify] 현재 브랜치를 확인하지 못했습니다: {detail}"
    branch = branch_proc.stdout.strip()
    if branch != target_branch:
        return 0, (
            f"[premerge-frontend-verify] 대상 브랜치({target_branch})가 아닌 "
            f"'{branch}' 커밋이라 통과합니다."
        )

    merge_head = _merge_head_commit(runner, source_commit)
    if merge_head is None:
        return 0, (
            "[premerge-frontend-verify] MERGE_HEAD 가 없어 일반 커밋으로 통과합니다"
            f" (commit source={commit_source or 'missing'})."
        )

    changes, error = _changed_screen_files(runner, merge_head)
    if changes is None:
        return 1, f"[premerge-frontend-verify] {error}"
    if not changes:
        return 0, "[premerge-frontend-verify] 화면 변경이 없어 증거 검사를 생략하고 통과합니다."

    tree_proc = _git(runner, ["rev-parse", f"{merge_head}^{{tree}}"])
    if tree_proc.returncode != 0 or not tree_proc.stdout.strip():
        detail = tree_proc.stderr.strip() or tree_proc.stdout.strip()
        return 1, f"[premerge-frontend-verify] MERGE_HEAD tree 를 확인하지 못했습니다: {detail}"
    merge_tree = tree_proc.stdout.strip()

    resolved_evidence_path = resolve_evidence_path(evidence_path, runner)
    evidence, load_error = load_evidence(resolved_evidence_path)
    if evidence is None:
        return 1, (
            f"[premerge-frontend-verify] 화면 변경 {len(changes)}건이 있으나 "
            f"증거가 없습니다({load_error}). 브랜치 tip 에서 "
            "`uv run python scripts/frontend_verify.py --record` 를 먼저 실행하십시오."
        )

    if evidence.get("schema") != SCHEMA:
        return 1, (
            f"[premerge-frontend-verify] 증거 schema 가 {SCHEMA} 가 아닙니다 "
            f"(schema={evidence.get('schema')!r})."
        )

    evidence_tree = evidence.get("tree")
    if not isinstance(evidence_tree, str) or evidence_tree != merge_tree:
        return 1, (
            "[premerge-frontend-verify] 증거 tree 가 MERGE_HEAD tree 와 다릅니다 "
            f"(evidence={evidence_tree!r}, merge_head={merge_tree!r})."
        )

    exit_code = evidence.get("exit_code")
    if isinstance(exit_code, bool) or exit_code != 0:
        return 1, (
            f"[premerge-frontend-verify] 증거 exit_code 가 0 이 아닙니다 (exit_code={exit_code!r})."
        )

    if evidence.get("worktree_clean") is not True:
        return 1, (
            "[premerge-frontend-verify] 증거 worktree_clean 이 true 가 아닙니다 "
            f"(worktree_clean={evidence.get('worktree_clean')!r})."
        )

    journeys = evidence.get("journeys")
    if not isinstance(journeys, list) or not journeys:
        return 1, (
            "[premerge-frontend-verify] 증거 journeys 가 비어 있어 통과할 수 없습니다 "
            f"(journeys={journeys!r})."
        )
    for journey in journeys:
        if not isinstance(journey, dict):
            return (
                1,
                f"[premerge-frontend-verify] 증거 journeys 항목 형식이 잘못됐습니다: {journey!r}",
            )
        nodeid = journey.get("nodeid")
        outcome = journey.get("outcome")
        if not isinstance(nodeid, str) or not nodeid:
            return (
                1,
                f"[premerge-frontend-verify] 증거 journeys 항목에 nodeid 가 없습니다: {journey!r}",
            )
        if outcome != "passed":
            return 1, (
                "[premerge-frontend-verify] passed 가 아닌 여정이 있어 통과할 수 없습니다 "
                f"(nodeid={nodeid!r}, outcome={outcome!r})."
            )

    return 0, (
        "[premerge-frontend-verify] 화면 변경 병합 증거 확인 완료 "
        f"(tree={merge_tree[:8]}, changes={len(changes)}, journeys={len(journeys)}, "
        f"evidence={resolved_evidence_path})"
    )


def parse_arguments(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="main 화면 변경 병합 시 FRONTEND_VERIFY_V1 증거를 검증하는 게이트"
    )
    parser.add_argument(
        "commit_msg_file",
        nargs="?",
        default=None,
        help="커밋 메시지 파일 경로 (prepare-commit-msg 훅 1번째 인자)",
    )
    parser.add_argument(
        "commit_source",
        nargs="?",
        default=None,
        help="커밋 소스 유형 (prepare-commit-msg 훅 2번째 인자: merge, message 등)",
    )
    parser.add_argument(
        "commit_sha",
        nargs="?",
        default=None,
        help="커밋 SHA (prepare-commit-msg 훅 3번째 인자)",
    )
    parser.add_argument(
        "--target-branch",
        default="main",
        help="게이트를 강제할 대상 브랜치 이름 (기본값: main)",
    )
    parser.add_argument(
        "--evidence-path",
        type=Path,
        default=None,
        help=f"증거 JSON 경로 (기본값: 주 저장소 {DEFAULT_EVIDENCE_PATH})",
    )
    parser.add_argument(
        "--source-commit",
        help="검증할 소스 커밋 SHA (미지정 시 git MERGE_HEAD 사용)",
    )
    parser.add_argument(
        "--commit-source",
        dest="opt_commit_source",
        default=None,
        help="명시적 커밋 소스 지정 (merge, message 등)",
    )
    return parser.parse_args(argv)


def main(
    argv: Sequence[str] | None = None,
    runner: Runner = run_process,
) -> int:
    args = parse_arguments(argv)
    if args.opt_commit_source:
        commit_source: str | None = args.opt_commit_source
    elif args.commit_source:
        commit_source = args.commit_source
    elif args.commit_msg_file:
        commit_source = "none"
    else:
        commit_source = "merge"

    code, message = verify_premerge_gate(
        target_branch=args.target_branch,
        evidence_path=args.evidence_path,
        source_commit=args.source_commit,
        commit_source=commit_source,
        runner=runner,
    )
    stream = sys.stdout if code == 0 else sys.stderr
    print(message, file=stream)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
