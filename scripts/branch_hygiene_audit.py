#!/usr/bin/env python3
"""origin/<base> 에 병합된 뒤 남아 있는 작업 브랜치를 원격·로컬에서 감사합니다.

병합된 작업 브랜치는 원격·로컬 모두 병합 직후 지웁니다. 미병합 브랜치는 절대
지우지 않으며, main·master·base 브랜치와 다른 워크트리에 체크아웃된 브랜치도
제외합니다. 남은 병합 브랜치가 하나라도 있으면 종료 코드 1 로 보고하므로
자동화(병합 회차 끝, 세션 종료 점검)에서 0 유지 여부를 판정할 수 있습니다.
--fix 는 origin/<base> 에 병합된 것이 확인된 브랜치만 지우고, 로컬 브랜치는
`git branch -d` 로만 삭제합니다(-D 를 쓰지 않습니다).

사용 예:
    python3 scripts/branch_hygiene_audit.py --repo <주 저장소>
    python3 scripts/branch_hygiene_audit.py --repo <주 저장소> --json
    python3 scripts/branch_hygiene_audit.py --repo <주 저장소> --fix --json
"""

from __future__ import annotations

import argparse
import json
import subprocess  # nosec B404 - 고정 인자 목록으로 Git 명령만 실행합니다
import sys
from pathlib import Path
from typing import Any

EXIT_OK = 0
EXIT_LEFTOVER = 1
EXIT_ERROR = 2
PROTECTED_BRANCHES = frozenset({"main", "master"})


class AuditError(RuntimeError):
    """감사를 진행할 수 없게 하는 오류."""


def _tail(text: str, limit: int = 400) -> str:
    cleaned = text.strip()
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[-limit:]


def _run(
    argv: list[str], *, cwd: Path | None = None, timeout: int = 600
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
        raise AuditError(f"명령을 찾을 수 없습니다: {argv[0]}") from exc
    except subprocess.TimeoutExpired as exc:
        raise AuditError(f"명령이 제한 시간({timeout}초)을 초과했습니다: {' '.join(argv)}") from exc


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return _run(["git", "-C", str(repo), *args])


def _git_ok(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    proc = _git(repo, *args)
    if proc.returncode != 0:
        raise AuditError(f"git {' '.join(args)} 실패: {_tail(proc.stderr or proc.stdout)}")
    return proc


def active_worktree_branches(repo: Path) -> set[str]:
    proc = _git_ok(repo, "worktree", "list", "--porcelain")
    active: set[str] = set()
    for line in proc.stdout.splitlines():
        if line.startswith("branch refs/heads/"):
            active.add(line[len("branch refs/heads/") :].strip())
    return active


def _list_refs(repo: Path, prefix: str) -> list[str]:
    proc = _git_ok(repo, "for-each-ref", "--format=%(refname)", prefix)
    return [line.strip() for line in proc.stdout.splitlines() if line.strip()]


def _is_ancestor(repo: Path, ref: str, target: str) -> bool:
    proc = _git(repo, "merge-base", "--is-ancestor", ref, target)
    if proc.returncode in (0, 1):
        return proc.returncode == 0
    raise AuditError(f"{ref} 병합 기준 확인 실패: {_tail(proc.stderr or proc.stdout)}")


def _excluded(name: str, base: str, active: set[str]) -> bool:
    if not name or name == "HEAD" or name == base:
        return True
    if name in PROTECTED_BRANCHES:
        return True
    return name in active


def audit_repository(
    repo: Path, *, base: str = "main", remote: str = "origin", fix: bool = False
) -> dict[str, Any]:
    if not repo.exists():
        raise AuditError(f"저장소 경로가 없습니다: {repo}")
    check = _git(repo, "rev-parse", "--git-dir")
    if check.returncode != 0:
        raise AuditError(f"Git 저장소가 아닙니다: {repo}")

    active = active_worktree_branches(repo)
    fetch = _git(repo, "fetch", "--prune", remote)
    if fetch.returncode != 0:
        raise AuditError(f"{remote} 가져오기 실패: {_tail(fetch.stderr or fetch.stdout)}")
    target = f"refs/remotes/{remote}/{base}"
    if _git(repo, "rev-parse", "--verify", "--quiet", target).returncode != 0:
        raise AuditError(f"{remote}/{base} 참조가 없습니다: {target}")

    remote_prefix = f"refs/remotes/{remote}/"
    merged_remote: list[str] = []
    for ref in _list_refs(repo, remote_prefix):
        name = ref[len(remote_prefix) :]
        if _excluded(name, base, active):
            continue
        if _is_ancestor(repo, ref, target):
            merged_remote.append(name)

    local_prefix = "refs/heads/"
    merged_local: list[str] = []
    for ref in _list_refs(repo, local_prefix):
        name = ref[len(local_prefix) :]
        if _excluded(name, base, active):
            continue
        if _is_ancestor(repo, ref, target):
            merged_local.append(name)

    deleted_local: list[str] = []
    deleted_remote: list[str] = []
    errors: list[dict[str, str]] = []
    if fix:
        for name in merged_local:
            proc = _git(repo, "branch", "-d", name)
            if proc.returncode == 0:
                deleted_local.append(name)
            else:
                errors.append(
                    {
                        "scope": "local",
                        "branch": name,
                        "detail": _tail(proc.stderr or proc.stdout),
                    }
                )
        for name in merged_remote:
            proc = _git(repo, "push", remote, "--delete", name)
            if proc.returncode == 0:
                deleted_remote.append(name)
            else:
                errors.append(
                    {
                        "scope": "remote",
                        "branch": name,
                        "detail": _tail(proc.stderr or proc.stdout),
                    }
                )

    remaining_remote = [name for name in merged_remote if name not in deleted_remote]
    remaining_local = [name for name in merged_local if name not in deleted_local]
    total = len(remaining_remote) + len(remaining_local)
    return {
        "repo": str(repo),
        "base": base,
        "remote": remote,
        "merge_target": target,
        "active_worktree_branches": sorted(active),
        "merged_remote": merged_remote,
        "merged_local": merged_local,
        "deleted_remote": deleted_remote,
        "deleted_local": deleted_local,
        "errors": errors,
        "remaining": {
            "remote": remaining_remote,
            "local": remaining_local,
            "total": total,
        },
        "ok": total == 0,
    }


def _print_text(payload: dict[str, Any]) -> None:
    remote = payload["remote"]
    merged_remote = payload["merged_remote"]
    merged_local = payload["merged_local"]
    if not merged_remote and not merged_local:
        print("병합 후 잔존하는 작업 브랜치가 없습니다")
    if merged_remote:
        print(f"병합됐지만 남아 있는 원격 작업 브랜치 {len(merged_remote)}개")
        for name in merged_remote:
            print(f"  - {remote}/{name}")
    if merged_local:
        print(f"병합됐지만 남아 있는 로컬 작업 브랜치 {len(merged_local)}개")
        for name in merged_local:
            print(f"  - {name}")
    for name in payload["deleted_local"]:
        print(f"DELETED local {name}")
    for name in payload["deleted_remote"]:
        print(f"DELETED {remote}/{name}")
    for error in payload["errors"]:
        print(
            f"DELETE_FAILED {error['scope']} {error['branch']}: {error['detail']}",
            file=sys.stderr,
        )
    print(f"remaining={payload['remaining']['total']}")


def parse_arguments(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="origin/<base> 에 병합된 뒤 남아 있는 작업 브랜치를 원격·로컬에서 감사합니다"
    )
    parser.add_argument("--repo", default=".", help="주 저장소 경로 (기본: 현재 디렉터리)")
    parser.add_argument("--base", default="main", help="병합 기준 브랜치 (기본: main)")
    parser.add_argument("--remote", default="origin", help="비교할 원격 (기본: origin)")
    parser.add_argument(
        "--fix",
        action="store_true",
        help="병합 확인된 브랜치만 삭제합니다(로컬은 git branch -d 만 사용)",
    )
    parser.add_argument("--json", action="store_true", help="결과를 JSON 으로 출력합니다")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_arguments(argv)
    repo = Path(args.repo).expanduser().resolve()
    try:
        payload = audit_repository(repo, base=args.base, remote=args.remote, fix=args.fix)
    except AuditError as exc:
        if args.json:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        else:
            print(f"ERROR: {exc}", file=sys.stderr)
        return EXIT_ERROR
    if args.json:
        print(json.dumps(payload, ensure_ascii=False))
    else:
        _print_text(payload)
    return EXIT_OK if payload["ok"] else EXIT_LEFTOVER


if __name__ == "__main__":
    sys.exit(main())
