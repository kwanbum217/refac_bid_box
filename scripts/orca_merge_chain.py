#!/usr/bin/env python3
"""브랜치 목록을 Level 1 게이트부터 main 병합·푸시·정리까지 직렬로 처리합니다.

각 브랜치마다 다음을 순서대로 실행하고, 실패나 충돌을 만나면 즉시 멈춥니다.

1. Level 1 strict 게이트 + 통과 증거 기록
2. 전량 시험 실행 + 증거 기록
3. main 브랜치로 `git merge --no-ff`
4. 규칙 검증(`validate_agent_rules.py`)
5. 원격 main 푸시
6. 워크트리 `.orca/` 증거 보관 뒤 워크트리·브랜치 정리
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess  # nosec B404 - 호출부가 고정 인자 목록으로 Git·게이트만 실행합니다
import sys
from pathlib import Path
from typing import Any

GIT_TIMEOUT_SEC = 3600
COMMIT_TITLE_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]*:\s*(.+)$")
DISPOSABLE_CACHE_DIRS = {"__pycache__", ".pytest_cache", ".ruff_cache", ".mypy_cache"}


class ChainError(RuntimeError):
    """병합 체인을 멈추게 하는 실패."""

    def __init__(self, step: str, detail: str) -> None:
        super().__init__(detail)
        self.step = step
        self.detail = detail


def _run(
    argv: list[str],
    *,
    cwd: Path | None = None,
    timeout: int | None = GIT_TIMEOUT_SEC,
) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(  # nosec B603 - shell 없이 고정 인자 목록으로 실행합니다
            argv,
            cwd=str(cwd) if cwd else None,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except FileNotFoundError as exc:
        raise ChainError("command", f"명령을 찾을 수 없습니다: {argv[0]}") from exc
    except subprocess.TimeoutExpired as exc:
        raise ChainError(
            "timeout", f"명령이 제한 시간({timeout}초)을 초과했습니다: {' '.join(argv)}"
        ) from exc


def _tail(text: str, limit: int = 600) -> str:
    cleaned = text.strip()
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[-limit:]


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return _run(["git", "-C", str(repo), *args])


def parse_branches(raw_values: list[str]) -> list[str]:
    branches: list[str] = []
    for value in raw_values:
        for token in value.split(","):
            branch = token.strip()
            if not branch:
                continue
            if branch.startswith("refs/heads/"):
                branch = branch[len("refs/heads/") :]
            if branch in branches:
                raise ChainError("invalid_branch", f"같은 브랜치가 두 번 지정되었습니다: {branch}")
            branches.append(branch)
    if not branches:
        raise ChainError("invalid_branch", "병합할 브랜치를 하나 이상 지정하십시오")
    return branches


def map_branch_worktrees(repo: Path) -> dict[str, Path]:
    proc = _git(repo, "worktree", "list", "--porcelain")
    if proc.returncode != 0:
        raise ChainError("worktree_missing", f"git worktree list 실패: {_tail(proc.stderr)}")
    mapping: dict[str, Path] = {}
    worktree_path: Path | None = None
    for line in proc.stdout.splitlines():
        if line.startswith("worktree "):
            worktree_path = Path(line[len("worktree ") :].strip())
        elif line.startswith("branch "):
            ref = line[len("branch ") :].strip()
            if ref.startswith("refs/heads/") and worktree_path is not None:
                mapping[ref[len("refs/heads/") :]] = worktree_path
        elif not line.strip():
            worktree_path = None
    return mapping


def branch_exists(repo: Path, branch: str) -> bool:
    proc = _git(repo, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}")
    return proc.returncode == 0


def resolve_capsule(worktree: Path, explicit: str | None) -> str:
    if explicit:
        return explicit
    for argv in (
        ["config", "--worktree", "--get", "orca.capsule"],
        ["config", "--get", "orca.capsule"],
    ):
        proc = _git(worktree, *argv)
        if proc.returncode == 0 and proc.stdout.strip():
            value = proc.stdout.strip()
            candidate = Path(value)
            if not candidate.is_absolute():
                candidate = worktree / candidate
            return str(candidate)
    raise ChainError(
        "capsule_missing",
        f"워크트리 orca.capsule 설정이 없습니다: {worktree}. --capsule 로 지정하거나 작업 트리에서 설정하십시오",
    )


def derive_tests(repo: Path, base: str, branch: str, extra_tests: list[str]) -> list[str]:
    tests: list[str] = []
    for item in extra_tests:
        value = item.strip()
        if value and value not in tests:
            tests.append(value)
    proc = _git(
        repo,
        "diff",
        "--diff-filter=ACMR",
        "--name-only",
        f"{base}...{branch}",
        "--",
        "tests/",
    )
    if proc.returncode == 0:
        for line in proc.stdout.splitlines():
            path = line.strip()
            if path.endswith(".py") and path not in tests:
                tests.append(path)
    return tests


def derive_merge_message(repo: Path, branch: str, explicit: str | None) -> str:
    if explicit:
        return explicit
    proc = _git(repo, "log", "-1", "--format=%s", branch)
    subject = proc.stdout.strip() if proc.returncode == 0 else ""
    if not subject:
        return f"merge: {branch} 병합"
    if subject.startswith("merge:"):
        return subject
    match = COMMIT_TITLE_RE.match(subject)
    if match:
        return f"merge: {match.group(1).strip()}"
    return f"merge: {subject}"


def run_level1_gate(
    repo: Path,
    worktree: Path,
    base: str,
    branch: str,
    capsule: str,
    tests: list[str],
    verify: list[str],
) -> str:
    script = repo / "scripts" / "orca_level1_gate.py"
    if not script.exists():
        raise ChainError("level1_gate", f"Level 1 게이트 스크립트가 없습니다: {script}")
    argv = [
        sys.executable,
        str(script),
        "--base",
        base,
        "--branch",
        branch,
        "--repo",
        str(worktree),
        "--capsule",
        capsule,
        "--strict",
        "--record-evidence",
        "--json",
    ]
    for test in tests:
        argv.extend(["--tests", test])
    for command in verify:
        argv.extend(["--verify", command])
    proc = _run(argv, cwd=repo)
    payload: dict[str, Any] | None = None
    if proc.stdout.strip():
        try:
            parsed = json.loads(proc.stdout)
            if isinstance(parsed, dict):
                payload = parsed
        except json.JSONDecodeError:
            payload = None
    if proc.returncode != 0 or payload is None or payload.get("verdict") != "pass":
        failing: list[str] = []
        if payload is not None:
            gates = payload.get("gates")
            if isinstance(gates, dict):
                for name, result in gates.items():
                    if isinstance(result, dict) and result.get("status") == "fail":
                        failing.append(str(name))
        detail_parts = [f"exit={proc.returncode}"]
        if payload is not None:
            detail_parts.append(f"verdict={payload.get('verdict')}")
        if failing:
            detail_parts.append("failing=" + ",".join(failing))
        error_message = (payload or {}).get("error_message")
        if error_message:
            detail_parts.append(str(error_message))
        if payload is None:
            detail_parts.append(_tail(proc.stderr or proc.stdout))
        raise ChainError("level1_gate", "; ".join(part for part in detail_parts if part))
    return f"verdict=pass tests={len(tests)}"


def run_full_suite_gate(repo: Path, worktree: Path) -> str:
    script = repo / "scripts" / "premerge_full_suite_gate.py"
    if not script.exists():
        raise ChainError("full_suite", f"전량 시험 게이트 스크립트가 없습니다: {script}")
    proc = _run([sys.executable, str(script), "--record"], cwd=worktree)
    if proc.returncode != 0:
        combined = (proc.stdout or "") + "\n" + (proc.stderr or "")
        summary = ""
        for line in reversed(combined.splitlines()):
            if any(token in line for token in ("passed", "failed", "error")):
                summary = line.strip()
                break
        raise ChainError(
            "full_suite",
            f"exit={proc.returncode}; {summary or _tail(combined)}",
        )
    return "full_suite_recorded"


def check_on_base(repo: Path, base: str) -> None:
    proc = _git(repo, "branch", "--show-current")
    current = proc.stdout.strip()
    if proc.returncode != 0 or current != base:
        raise ChainError(
            "not_on_base",
            f"현재 브랜치가 {base} 가 아닙니다: {current or '(detached)'}",
        )


def merge_branch(repo: Path, branch: str, message: str) -> str:
    proc = _git(repo, "merge", "--no-ff", branch, "-m", message)
    if proc.returncode != 0:
        combined = (proc.stdout or "") + "\n" + (proc.stderr or "")
        _git(repo, "merge", "--abort")
        raise ChainError("merge", f"merge 실패: {_tail(combined)}")
    merge_head = _resolve_git_path(repo, "MERGE_HEAD")
    if merge_head.exists():
        _git(repo, "merge", "--abort")
        raise ChainError("merge", f"MERGE_HEAD 가 남아 있습니다: {merge_head}")
    head = _git(repo, "rev-parse", "--short", "HEAD")
    return head.stdout.strip() if head.returncode == 0 else ""


def _resolve_git_path(repo: Path, name: str) -> Path:
    proc = _git(repo, "rev-parse", "--git-path", name)
    if proc.returncode != 0 or not proc.stdout.strip():
        return repo / ".git" / name
    path = Path(proc.stdout.strip())
    return path if path.is_absolute() else repo / path


def validate_rules(repo: Path) -> None:
    script = repo / "scripts" / "validate_agent_rules.py"
    if not script.exists():
        raise ChainError("rules", f"규칙 검증 스크립트가 없습니다: {script}")
    proc = _run([sys.executable, str(script), "--quiet"], cwd=repo)
    if proc.returncode != 0:
        combined = (proc.stdout or "") + "\n" + (proc.stderr or "")
        raise ChainError("rules", f"exit={proc.returncode}; {_tail(combined)}")


def push_base(repo: Path, remote: str, base: str) -> None:
    proc = _git(repo, "push", remote, base)
    if proc.returncode != 0:
        combined = (proc.stdout or "") + "\n" + (proc.stderr or "")
        raise ChainError("push", f"push 실패: {_tail(combined)}")


def _is_archived_or_disposable_path(path: str, archive_cache: bool) -> bool:
    for part in path.strip().strip('"').split(" -> "):
        components = [item for item in part.replace("\\", "/").split("/") if item]
        if not components:
            continue
        if components[0] == ".orca":
            return True
        if archive_cache and components[0] == ".cache":
            return True
        if any(item in DISPOSABLE_CACHE_DIRS for item in components):
            return True
    return False


def dirty_worktree_entries(worktree: Path, *, archive_cache: bool = False) -> list[str]:
    """커밋되지 않은 변경·untracked·ignored 항목 중 보존이 필요한 것을 돌려줍니다."""
    plain = _git(worktree, "status", "--porcelain", "--untracked-files=all")
    if plain.returncode != 0:
        raise ChainError(
            "cleanup",
            f"워크트리 상태 확인 실패: {_tail(plain.stderr or plain.stdout)}",
        )
    dirty: list[str] = [line.rstrip() for line in plain.stdout.splitlines() if line.strip()]
    ignored = _git(
        worktree,
        "status",
        "--porcelain=v1",
        "--ignored",
        "--untracked-files=all",
    )
    if ignored.returncode != 0:
        raise ChainError(
            "cleanup",
            f"워크트리 상태 확인 실패: {_tail(ignored.stderr or ignored.stdout)}",
        )
    for line in ignored.stdout.splitlines():
        if not line.strip() or not line.startswith("!! "):
            continue
        entry = line[3:].strip()
        if _is_archived_or_disposable_path(entry, archive_cache):
            continue
        dirty.append(line.rstrip())
    return dirty


def unmerged_commits(repo: Path, base: str, branch: str) -> str:
    proc = _git(repo, "log", "--oneline", f"{base}..{branch}")
    if proc.returncode != 0:
        raise ChainError(
            "cleanup",
            f"미병합 커밋 확인 실패: {_tail(proc.stderr or proc.stdout)}",
        )
    return proc.stdout.strip()


def resolve_orca_bin() -> str:
    configured = os.environ.get("ORCA_BIN") or "orca"
    if os.name != "nt":
        return configured
    return shutil.which(configured) or configured


def cleanup_worktree(
    repo: Path,
    worktree: Path,
    branch: str,
    *,
    base: str = "main",
    archive_cache: bool = False,
) -> str:
    evidence_source = worktree / ".orca"
    evidence_target = repo / ".orca" / "evidence" / f"wt_{worktree.name}"
    try:
        if evidence_source.is_dir():
            evidence_target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copytree(evidence_source, evidence_target, dirs_exist_ok=True)
        cache_source = worktree / ".cache"
        if archive_cache and cache_source.is_dir():
            evidence_target.mkdir(parents=True, exist_ok=True)
            shutil.copytree(cache_source, evidence_target / ".cache", dirs_exist_ok=True)
    except OSError as exc:
        raise ChainError("cleanup", f"워크트리 증거 복사 실패: {exc}") from exc

    if worktree.exists():
        pending = unmerged_commits(repo, base, branch)
        if pending:
            sample = ", ".join(pending.splitlines()[:3])
            raise ChainError(
                "cleanup",
                f"미병합 커밋이 있어 워크트리 제거를 거부합니다(워크트리 보존): {sample}",
            )
        dirty = dirty_worktree_entries(worktree, archive_cache=archive_cache)
        if dirty:
            sample = ", ".join(dirty[:5])
            hint = ""
            if any(".cache" in item for item in dirty):
                hint = " (.cache 는 --archive-cache 를 주면 증거로 보관 뒤 제거합니다)"
            raise ChainError(
                "cleanup",
                "워크트리에 커밋되지 않은 변경·untracked·ignored 파일이 있어 강제 제거를 "
                f"중단했습니다(워크트리 보존){hint}: {sample}",
            )

    orca_bin = resolve_orca_bin()
    orca_proc = _run(
        [orca_bin, "worktree", "rm", "--worktree", f"path:{worktree}", "--force", "--json"],
        timeout=600,
    )
    if orca_proc.returncode != 0 or worktree.exists():
        detail = _tail(orca_proc.stderr or orca_proc.stdout)
        raise ChainError(
            "cleanup",
            f"orca worktree rm 실패(워크트리 보존, git force 우회 없음): {detail or 'worktree 잔존'}",
        )
    _git(repo, "worktree", "prune")

    if branch_exists(repo, branch):
        delete_proc = _git(repo, "branch", "-d", branch)
        if delete_proc.returncode != 0:
            raise ChainError(
                "cleanup",
                f"브랜치 삭제 실패: {_tail(delete_proc.stderr or delete_proc.stdout)}",
            )
    return str(evidence_target)


def run_chain(args: argparse.Namespace) -> dict[str, Any]:
    repo = Path(args.repo).expanduser().resolve()
    if not (repo / ".git").exists():
        raise ChainError("invalid_repo", f"Git 저장소가 아닙니다: {repo}")
    branches = parse_branches(args.branches)
    check_on_base(repo, args.base)
    worktrees = map_branch_worktrees(repo)
    verify = list(args.verify or [])
    extra_tests = list(args.tests or [])

    state: dict[str, Any] = {
        "ok": True,
        "repo": str(repo),
        "base": args.base,
        "remote": args.remote,
        "merged": [],
        "stopped": None,
        "steps": [],
    }
    steps: list[dict[str, Any]] = state["steps"]
    for branch in branches:
        try:
            if not branch_exists(repo, branch):
                raise ChainError("branch_missing", f"브랜치가 없습니다: {branch}")
            worktree = worktrees.get(branch)
            if worktree is None or not worktree.is_dir():
                raise ChainError(
                    "worktree_missing", f"브랜치의 워크트리를 찾을 수 없습니다: {branch}"
                )
            capsule = resolve_capsule(worktree, args.capsule)
            tests = derive_tests(repo, args.base, branch, extra_tests)
            message = derive_merge_message(repo, branch, args.message)

            level1_summary = run_level1_gate(
                repo, worktree, args.base, branch, capsule, tests, verify
            )
            steps.append(
                {"branch": branch, "step": "level1_gate", "status": "ok", "detail": level1_summary}
            )

            full_suite_summary = run_full_suite_gate(repo, worktree)
            steps.append(
                {
                    "branch": branch,
                    "step": "full_suite",
                    "status": "ok",
                    "detail": full_suite_summary,
                }
            )

            check_on_base(repo, args.base)
            merge_head = merge_branch(repo, branch, message)
            steps.append(
                {
                    "branch": branch,
                    "step": "merge",
                    "status": "ok",
                    "detail": f"HEAD={merge_head}",
                }
            )

            validate_rules(repo)
            steps.append({"branch": branch, "step": "rules", "status": "ok", "detail": "quiet"})

            push_base(repo, args.remote, args.base)
            steps.append(
                {
                    "branch": branch,
                    "step": "push",
                    "status": "ok",
                    "detail": f"{args.remote} {args.base}",
                }
            )

            evidence_target = cleanup_worktree(
                repo,
                worktree,
                branch,
                base=args.base,
                archive_cache=bool(getattr(args, "archive_cache", False)),
            )
            steps.append(
                {
                    "branch": branch,
                    "step": "cleanup",
                    "status": "ok",
                    "detail": evidence_target,
                }
            )
        except ChainError as exc:
            state["ok"] = False
            state["stopped"] = {"branch": branch, "step": exc.step, "detail": exc.detail}
            steps.append(
                {"branch": branch, "step": exc.step, "status": "fail", "detail": exc.detail}
            )
            return state
        worktrees.pop(branch, None)
        state["merged"].append(branch)

    return state


def parse_arguments(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="브랜치 목록을 Level 1 증거 -> 전량 시험 -> main 병합 -> 규칙 검증 -> 푸시 -> 정리까지 직렬 처리합니다"
    )
    parser.add_argument("branches", nargs="+", help="병합할 브랜치 목록 (쉼표 구분 가능)")
    parser.add_argument("--repo", default=".", help="주 저장소 경로 (기본: 현재 디렉터리)")
    parser.add_argument("--base", default="main", help="병합 대상 기준 브랜치 (기본: main)")
    parser.add_argument("--remote", default="origin", help="푸시 원격 (기본: origin)")
    parser.add_argument(
        "--tests",
        action="append",
        default=[],
        help="Level 1 게이트에 넘길 --tests 값 (반복 가능, 기본: 변경된 tests/*.py 자동)",
    )
    parser.add_argument(
        "--verify",
        action="append",
        default=[],
        help="Level 1 게이트에 넘길 --verify 명령 (반복 가능)",
    )
    parser.add_argument(
        "--capsule",
        default=None,
        help="워크트리 orca.capsule 설정 대신 사용할 Capsule 경로 (전체 브랜치 공통)",
    )
    parser.add_argument(
        "--message",
        default=None,
        help="병합 커밋 메시지 (기본: 브랜치 tip 제목에서 merge: 로 파생)",
    )
    parser.add_argument(
        "--archive-cache",
        action="store_true",
        help="정리 전 워크트리 .cache 를 주 저장소 .orca/evidence/wt_<이름>/.cache 로 보관합니다",
    )
    parser.add_argument("--json", action="store_true", help="결과를 JSON 으로 출력합니다")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_arguments(argv)
    payload: dict[str, Any]
    try:
        payload = run_chain(args)
    except ChainError as exc:
        payload = {
            "ok": False,
            "repo": str(Path(args.repo).expanduser().resolve()),
            "base": args.base,
            "remote": args.remote,
            "merged": [],
            "stopped": {"step": exc.step, "detail": exc.detail},
            "steps": [],
        }
        if args.json:
            print(json.dumps(payload, ensure_ascii=False))
        else:
            print(f"STOP {exc.step}: {exc.detail}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(payload, ensure_ascii=False))
    elif payload["ok"]:
        for branch in payload["merged"]:
            print(f"MERGED {branch}")
    else:
        stopped = payload.get("stopped") or {}
        print(f"STOP {stopped.get('step')}: {stopped.get('detail')}", file=sys.stderr)
    return 0 if payload["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
