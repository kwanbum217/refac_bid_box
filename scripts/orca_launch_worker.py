#!/usr/bin/env python3
"""Docker 확인부터 워크트리 생성·준비·워커 기동까지 한 번에 수행합니다.

기존 코디네이터 임시 셸 스크립트를 저장소 도구로 옮긴 런처입니다.
Docker 가 꺼져 있으면 종료 코드 7 로 거부하고, 워크트리가 없으면
`orca worktree create` 로 만든 뒤 Capsule 복사, 워크트리 준비,
`orca orchestration worker-start` 를 차례로 실행합니다.
"""

from __future__ import annotations

import argparse
import json
import os
import shlex
import subprocess  # nosec B404 - shell 없이 고정 인자 목록으로 실행합니다
import sys
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent

if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from scripts import orca_worktree_prep  # noqa: E402

DOCKER_REFUSAL_EXIT_CODE = 7
DEFAULT_AGENT = "pi"
DEFAULT_EFFORT = "high"
BASE_BRANCH = "main"
BRANCH_OWNER = "kwanbum217"
DOCKER_TIMEOUT_SEC = 60
GIT_TIMEOUT_SEC = 60
ORCA_TIMEOUT_SEC = 120
PREPARE_TIMEOUT_SEC = 600
WORKER_START_TIMEOUT_SEC = 180


class LaunchError(RuntimeError):
    """런처 실행 중 복구할 수 없는 오류입니다."""


def run_command(
    argv: list[str],
    *,
    timeout: int = ORCA_TIMEOUT_SEC,
    cwd: Path | None = None,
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
    except FileNotFoundError:
        return subprocess.CompletedProcess(argv, 127, "", f"실행 파일을 찾을 수 없음: {argv[0]}")
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(
            argv, 124, "", f"명령이 제한 시간({timeout}초)을 초과했습니다: {' '.join(argv)}"
        )


def orca_bin() -> str:
    return orca_worktree_prep.resolve_orca_bin()


def docker_bin() -> str:
    return os.environ.get("DOCKER_BIN", "docker")


def check_docker() -> bool:
    proc = run_command([docker_bin(), "info"], timeout=DOCKER_TIMEOUT_SEC)
    return proc.returncode == 0


def resolve_main_repo(script_root: Path | None = None) -> Path:
    """스크립트 위치에서 git 공통 디렉터리를 찾아 주 저장소 경로를 계산합니다."""
    base = (script_root or PROJECT_ROOT).resolve()
    proc = run_command(
        [
            "git",
            "-C",
            str(base),
            "rev-parse",
            "--path-format=absolute",
            "--git-common-dir",
        ],
        timeout=GIT_TIMEOUT_SEC,
    )
    if proc.returncode == 0 and proc.stdout.strip():
        common_dir = Path(proc.stdout.strip()).expanduser()
        if not common_dir.is_absolute():
            common_dir = (base / common_dir).resolve()
        repo = common_dir.parent if common_dir.name == ".git" else common_dir
        return repo.resolve()
    return base


def _parse_worktrees(proc: subprocess.CompletedProcess[str]) -> list[dict[str, Any]]:
    if proc.returncode != 0 or not proc.stdout.strip():
        return []
    try:
        payload = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return []
    if not isinstance(payload, dict):
        return []
    result = payload.get("result")
    worktrees = result.get("worktrees") if isinstance(result, dict) else payload.get("worktrees")
    if not isinstance(worktrees, list):
        return []
    return [item for item in worktrees if isinstance(item, dict)]


def orca_workspace_root_from_config(main_repo: Path) -> Path | None:
    """Orca 가 관리하는 같은 저장소 워크트리들의 공통 부모를 워크트리 루트로 씁니다."""
    proc = run_command([orca_bin(), "worktree", "list", "--json"], timeout=ORCA_TIMEOUT_SEC)
    worktrees = _parse_worktrees(proc)
    if not worktrees:
        return None
    main_resolved = main_repo.resolve()
    repo_ids: set[str] = set()
    for item in worktrees:
        raw_path = item.get("path")
        if not raw_path:
            continue
        try:
            path = Path(str(raw_path)).expanduser().resolve()
        except OSError:
            continue
        if path == main_resolved and item.get("repoId"):
            repo_ids.add(str(item["repoId"]))
    if not repo_ids:
        return None
    sibling_parents: list[str] = []
    for item in worktrees:
        raw_path = item.get("path")
        if not raw_path or str(item.get("repoId") or "") not in repo_ids:
            continue
        try:
            path = Path(str(raw_path)).expanduser().resolve()
        except OSError:
            continue
        if path == main_resolved:
            continue
        sibling_parents.append(str(path.parent))
    if not sibling_parents:
        return None
    try:
        return Path(os.path.commonpath(sibling_parents)).resolve()
    except ValueError:
        return None


def resolve_workspace_root(main_repo: Path, explicit: str | None) -> Path:
    if explicit and explicit.strip():
        return Path(explicit).expanduser().resolve()
    env_root = os.environ.get("ORCA_WORKSPACE_ROOT", "").strip()
    if env_root:
        return Path(env_root).expanduser().resolve()
    configured = orca_workspace_root_from_config(main_repo)
    if configured is not None:
        return configured
    return (Path.home() / "orca" / "workspaces" / main_repo.name).resolve()


def validate_worktree_name(value: str) -> str:
    name = value.strip()
    if not name or name in {".", ".."} or "/" in name or "\\" in name or Path(name).name != name:
        raise LaunchError(f"워크트리 이름이 올바르지 않습니다: {value}")
    return name


def build_worktree_create_command(wt_name: str, main_repo: Path, repo_id: str | None) -> list[str]:
    selector = f"id:{repo_id}" if repo_id and repo_id.strip() else f"path:{main_repo}"
    return [
        orca_bin(),
        "worktree",
        "create",
        "--name",
        wt_name,
        "--repo",
        selector,
        "--base-branch",
        BASE_BRANCH,
        "--branch",
        f"{BRANCH_OWNER}/{wt_name}",
        "--setup",
        "skip",
        "--json",
    ]


def build_prepare_command(worktree: Path, main_repo: Path, intent_capsule_name: str) -> list[str]:
    script = main_repo / "scripts" / "orca_prepare_worktree.py"
    return [
        sys.executable,
        str(script),
        str(worktree),
        "--repo",
        str(main_repo),
        "--capsule",
        f".orca/capsules/{intent_capsule_name}/capsule.yaml",
        "--no-close-shells",
        "--json",
    ]


def build_worker_start_command(
    task_id: str,
    agent: str,
    model: str,
    effort: str,
    worktree: Path,
    run_id: str | None,
) -> list[str]:
    argv = [
        orca_bin(),
        "orchestration",
        "worker-start",
        "--task",
        task_id,
        "--agent",
        agent,
        "--model",
        model,
        "--effort",
        effort,
        "--worktree",
        f"path:{worktree}",
    ]
    if run_id:
        argv.extend(["--run", run_id])
    argv.append("--json")
    return argv


def close_empty_shells(main_repo: Path, worktree: Path, warnings: list[str]) -> dict[str, Any]:
    """orca_worktree_prep 의 안전 판정으로 빈 셸만 닫고 결과를 돌려줍니다."""
    empty: list[str] = []
    closed: list[str] = []
    skipped: list[str] = []
    preserved: list[str] = []
    reasons: dict[str, str] = {}
    try:
        empty, closed, skipped, preserved, reasons = orca_worktree_prep.close_worktree_empty_shells(
            main_repo, worktree, []
        )
    except orca_worktree_prep.PrepError as exc:
        warnings.append(f"빈 셸 닫기 건너뜀: {exc}")
    return {
        "empty_shell_handles": empty,
        "closed_handles": closed,
        "skipped_receipt_handles": skipped,
        "preserved_handles": preserved,
        "preserved_reasons": reasons,
    }


def copy_capsules(main_repo: Path, worktree: Path, capsule_names: list[str]) -> list[str]:
    capsule_sources, evidence_sources = orca_worktree_prep.validate_sources(
        main_repo, capsule_names, []
    )
    (worktree / ".orca" / "capsules").mkdir(parents=True, exist_ok=True)
    (worktree / ".orca" / "reports").mkdir(parents=True, exist_ok=True)
    copied, _evidence_copied = orca_worktree_prep.copy_sources(
        worktree, capsule_sources, evidence_sources
    )
    return copied


def _payload_ok(proc: subprocess.CompletedProcess[str]) -> bool:
    if proc.returncode != 0:
        return False
    if not proc.stdout.strip():
        return True
    try:
        payload = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return True
    return not (isinstance(payload, dict) and payload.get("ok") is False)


def _extract_error_message(payload: Any) -> str:
    if not isinstance(payload, dict):
        return ""
    for source in (payload, payload.get("result")):
        if not isinstance(source, dict):
            continue
        error = source.get("error")
        if isinstance(error, dict):
            message = error.get("message") or error.get("code")
            if message:
                return str(message)
        elif isinstance(error, str) and error:
            return error
        for key in ("message", "detail", "reason"):
            value = source.get(key)
            if isinstance(value, str) and value:
                return value
    return ""


def _command_error(proc: subprocess.CompletedProcess[str], fallback: str) -> str:
    try:
        payload = json.loads(proc.stdout) if proc.stdout.strip() else None
    except json.JSONDecodeError:
        payload = None
    message = _extract_error_message(payload)
    if message:
        return message
    stderr = (proc.stderr or "").strip()
    if stderr:
        return stderr
    stdout = (proc.stdout or "").strip()
    if stdout:
        return stdout
    return fallback


def parse_worker_start_response(
    proc: subprocess.CompletedProcess[str],
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    stdout = (proc.stdout or "").strip()
    payload: Any = None
    if stdout:
        try:
            payload = json.loads(stdout)
        except json.JSONDecodeError:
            payload = None
    if proc.returncode != 0:
        message = _extract_error_message(payload) or (proc.stderr or "").strip() or stdout
        return None, {
            "ok": False,
            "error": message or f"worker-start 실패(exit {proc.returncode})",
            "exitCode": proc.returncode,
        }
    if not isinstance(payload, dict):
        return None, {
            "ok": False,
            "error": f"worker-start 응답을 JSON 으로 해석할 수 없습니다: {stdout or proc.stderr.strip()}",
            "exitCode": proc.returncode,
        }
    if payload.get("ok") is False:
        return None, {
            "ok": False,
            "error": _extract_error_message(payload) or "worker-start 가 ok=false 를 반환했습니다",
            "exitCode": proc.returncode,
        }
    result = payload.get("result") if isinstance(payload.get("result"), dict) else payload
    dispatch_id = (
        result.get("dispatchId")
        or result.get("dispatch_id")
        or payload.get("dispatchId")
        or payload.get("dispatch_id")
        or ""
    )
    summary = {
        "ok": True,
        "dispatchId": str(dispatch_id),
        "state": str(result.get("state") or payload.get("state") or ""),
        "terminal": str(result.get("terminal") or payload.get("terminal") or ""),
    }
    return summary, None


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Docker 확인, 워크트리 생성·준비, 워커 기동을 한 번에 수행합니다"
    )
    parser.add_argument("wt_name", help="워크트리 이름")
    parser.add_argument("task_id", help="복사하고 기동할 Task ID")
    parser.add_argument("intent_slug", help="Capsule Intent 슬러그")
    parser.add_argument("--model", required=True, help="워커 모델 ID (필수)")
    parser.add_argument("--agent", default=DEFAULT_AGENT, help="워커 에이전트 (기본 pi)")
    parser.add_argument("--effort", default=DEFAULT_EFFORT, help="모델 effort (기본 high)")
    parser.add_argument(
        "--run",
        dest="run_id",
        default=None,
        help="Orca Run ID (기본 ORCA_RUN_ID 환경변수)",
    )
    parser.add_argument("--repo-id", default=None, help="orca worktree create 의 --repo id")
    parser.add_argument(
        "--workspace-root",
        default=None,
        help="워크트리 루트 디렉터리 (기본 Orca 설정 또는 홈 기본값)",
    )
    parser.add_argument("--dry-run", action="store_true", help="명령만 출력하고 실행하지 않습니다")
    parser.add_argument("--json", action="store_true", help="결과를 JSON 한 건으로 출력합니다")
    return parser


def _emit_error(args: argparse.Namespace, code: int, message: str, **extra: Any) -> int:
    if args.json:
        payload = {"ok": False, "error": message}
        payload.update(extra)
        print(json.dumps(payload, ensure_ascii=False))
    else:
        print(message, file=sys.stderr)
    return code


def _emit_result(args: argparse.Namespace, result: dict[str, Any]) -> None:
    if args.json:
        print(json.dumps(result, ensure_ascii=False))
        return
    print(f"ok: {str(bool(result.get('ok'))).lower()}")
    for key in ("worktree", "dispatchId", "state", "terminal"):
        if key in result:
            print(f"{key}: {result[key]}")
    for warning in result.get("warnings") or []:
        print(f"warning: {warning}")


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        wt_name = validate_worktree_name(args.wt_name)
        task_capsule_name = orca_worktree_prep.normalize_capsule_name(
            args.task_id, prefix_task=True
        )
        intent_capsule_name = orca_worktree_prep.normalize_capsule_name(
            args.intent_slug, prefix_task=True
        )
    except (LaunchError, orca_worktree_prep.PrepError) as exc:
        return _emit_error(args, 1, str(exc))

    run_id = args.run_id or os.environ.get("ORCA_RUN_ID") or None

    if not args.dry_run and not check_docker():
        return _emit_error(
            args,
            DOCKER_REFUSAL_EXIT_CODE,
            "Docker 가 기동되지 않았습니다.",
            errorCode="docker_unavailable",
        )

    main_repo = resolve_main_repo()
    workspace_root = resolve_workspace_root(main_repo, args.workspace_root)
    worktree = (workspace_root / wt_name).resolve()
    capsule_names: list[str] = [task_capsule_name]
    if intent_capsule_name not in capsule_names:
        capsule_names.append(intent_capsule_name)

    create_command = build_worktree_create_command(wt_name, main_repo, args.repo_id)
    prepare_command = build_prepare_command(worktree, main_repo, intent_capsule_name)
    worker_start_command = build_worker_start_command(
        task_capsule_name, args.agent, args.model, args.effort, worktree, run_id
    )

    if args.dry_run:
        commands: list[list[str]] = []
        if not worktree.is_dir():
            commands.append(create_command)
        commands.append(
            [orca_bin(), "terminal", "list", "--worktree", f"path:{worktree}", "--json"]
        )
        commands.append(prepare_command)
        commands.append(worker_start_command)
        result: dict[str, Any] = {
            "ok": True,
            "dryRun": True,
            "worktree": str(worktree),
            "repo": str(main_repo),
            "commands": commands,
            "capsulesToCopy": capsule_names,
            "task": task_capsule_name,
            "branch": f"{BRANCH_OWNER}/{wt_name}",
        }
        if args.json:
            print(json.dumps(result, ensure_ascii=False))
        else:
            for command in commands:
                print(f"[dry-run] {shlex.join(command)}")
        return 0

    warnings: list[str] = []
    if not worktree.is_dir():
        proc = run_command(create_command, timeout=ORCA_TIMEOUT_SEC)
        if not _payload_ok(proc):
            message = _command_error(proc, "orca worktree create 실패")
            return _emit_error(args, 1, message, step="worktree_create")

    shell_result = close_empty_shells(main_repo, worktree, warnings)

    try:
        copied = copy_capsules(main_repo, worktree, capsule_names)
    except orca_worktree_prep.PrepError as exc:
        return _emit_error(args, 1, str(exc), step="copy_capsules")

    prepare_proc = run_command(prepare_command, timeout=PREPARE_TIMEOUT_SEC, cwd=main_repo)
    if not _payload_ok(prepare_proc):
        message = _command_error(prepare_proc, "orca_prepare_worktree.py 실패")
        return _emit_error(args, 1, message, step="prepare_worktree")

    start_proc = run_command(worker_start_command, timeout=WORKER_START_TIMEOUT_SEC)
    summary, parse_error = parse_worker_start_response(start_proc)
    if parse_error is not None or summary is None:
        error_payload = parse_error or {"ok": False, "error": "worker-start 응답 오류"}
        return _emit_error(
            args,
            1,
            str(error_payload.get("error") or "worker-start 실패"),
            step="worker_start",
            exitCode=error_payload.get("exitCode", start_proc.returncode),
        )

    result = {
        "ok": True,
        "dryRun": False,
        "worktree": str(worktree),
        "repo": str(main_repo),
        "task": task_capsule_name,
        "branch": f"{BRANCH_OWNER}/{wt_name}",
        "capsulesCopied": copied,
        "dispatchId": summary["dispatchId"],
        "state": summary["state"],
        "terminal": summary["terminal"],
        "warnings": warnings,
    }
    result.update(shell_result)
    _emit_result(args, result)
    return 0


if __name__ == "__main__":
    sys.exit(main())
