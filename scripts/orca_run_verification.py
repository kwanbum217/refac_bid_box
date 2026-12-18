#!/usr/bin/env python3
"""Capsule 의 verification_commands 를 실제로 실행해 worker_done 보고서를 채웁니다.

손으로 적은 검증 결과(기억이나 추정)를 없애는 것이 목적입니다. 이 도구는
Capsule 이 선언한 명령을 순서대로 실행하고, 각 항목의 exit_code 와 출력 요약
줄, 통과/실패/건너뜀 건수를 보고서의 verification 배열에 그대로 기록합니다.
changed_files 도 git diff 로 계산해 채우므로 워커가 목록을 지어낼 여지가
없습니다. gitignore 대상(.orca/evidence 등)은 목록에서 제외합니다.

사용 예:
    python3 scripts/orca_run_verification.py \
        --capsule .orca/capsules/task_x/capsule.yaml \
        --report .orca/reports/task_x.json

기록 형식은 scripts/orca_contract.py 의 verify_verification_truth 가 대조하는
형식과 같습니다. command, result, exit_code, passed, failed, skipped 를 씁니다.
"""

from __future__ import annotations

import argparse
import json
import re
import shlex
import subprocess  # nosec B404 - Capsule 이 선언한 고정 명령만 쉘 없이 실행합니다
import sys
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent

try:
    from scripts.orca_contract import (
        load_capsule,
        parse_capsule_list,
        parse_capsule_scalar,
        parse_pytest_summary,
    )
    from scripts.orca_level1_gate import parse_pytest_output, parse_verification_command
except ImportError:
    if str(PROJECT_ROOT) not in sys.path:
        sys.path.insert(0, str(PROJECT_ROOT))
    from scripts.orca_contract import (
        load_capsule,
        parse_capsule_list,
        parse_capsule_scalar,
        parse_pytest_summary,
    )
    from scripts.orca_level1_gate import parse_pytest_output, parse_verification_command

SCHEMA_NAME = "ORCA_WORKER_DONE_V2"
SCHEMA_VERSION = "2.1.0"
DEFAULT_TIMEOUT_SECONDS = 1800
# 이 도구도 게이트 3 과 같은 허용 판정을 거칩니다. 허용 밖 명령은 실행하지 않고
# 거부로 기록하며, 보고서에는 exit 126 으로 남깁니다.
REJECTED_EXIT_CODE = 126
RESULT_MAX_CHARS = 300
# parse_pytest_output 이 지우지 못하는 잔여 제어 시퀀스(`ESC ( B` 등)를 한 번 더
# 정리합니다. 보고서에 이상한 바이트가 섞이면 대조와 가독성이 모두 나빠집니다.
RESIDUAL_CONTROL_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b\([A-Za-z0-9]|\x1b[=>]")


# 보고서 항목에 그대로 옮기는 건수 범주. 계약(orca_contract.verify_verification_truth)
# 이 대조하는 이름과 같아야 합니다.
COUNT_KEYS = ("passed", "failed", "skipped")


def _run(argv: list[str], cwd: Path, timeout: int) -> tuple[int, str, str]:
    """쉘 없이 argv 를 실행하고 (exit code, stdout, stderr) 를 돌려줍니다."""
    try:
        proc = subprocess.run(  # nosec B603 - 쉘 없이 고정 인자 목록으로 실행합니다
            argv,
            cwd=str(cwd),
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except FileNotFoundError:
        return 127, "", f"실행 파일을 찾을 수 없음: {argv[0]}"
    except subprocess.TimeoutExpired:
        return 124, "", f"시간 초과({timeout}초): {' '.join(argv)}"
    return proc.returncode, proc.stdout or "", proc.stderr or ""


def summarize_result(stdout: str, stderr: str) -> str:
    """출력에서 요약 줄 하나를 뽑습니다. 없으면 마지막 비어 있지 않은 줄입니다."""
    summary_line, _ = parse_pytest_output(stdout, stderr)
    text = RESIDUAL_CONTROL_RE.sub("", summary_line or "").strip()
    if not text:
        return "출력 없음"
    return text[:RESULT_MAX_CHARS]


def extract_counts(stdout: str, stderr: str) -> dict[str, int]:
    """pytest 요약에서 통과/실패/건너뜀 건수를 뽑습니다. 없으면 빈 사전입니다."""
    counts = parse_pytest_summary((stdout or "") + "\n" + (stderr or "")) or {}
    return {key: int(counts.get(key, 0)) for key in COUNT_KEYS}


def build_verification_entry(
    command: str, exit_code: int, stdout: str, stderr: str
) -> dict[str, Any]:
    """명령 하나의 실행 기록을 보고서 항목 하나로 만듭니다."""
    entry: dict[str, Any] = {
        "command": command,
        "result": summarize_result(stdout, stderr),
        "exit_code": int(exit_code),
        "passed": 0,
        "failed": 0,
        "skipped": 0,
    }
    counts = extract_counts(stdout, stderr)
    if counts:
        entry.update(counts)
    return entry


def plan_verification_command(command: str, repo: Path) -> dict[str, Any]:
    """게이트 3 과 같은 함수로 이 명령의 실행 여부와 인자 목록을 정합니다.

    parse_verification_command 는 게이트 3 이 쓰는 유일한 허용 판정입니다.
    같은 함수를 쓰지 않으면 이 도구만 셸 명령을 받아 주는 구멍이 됩니다.
    """
    try:
        spec = parse_verification_command(command)
    except ValueError as exc:
        return {"allowed": False, "argv": [], "cwd": repo, "reason": str(exc)}
    argv = list(spec.argv) or shlex.split(command)
    cwd = repo / spec.cwd if spec.cwd else repo
    return {"allowed": bool(argv), "argv": argv, "cwd": cwd, "reason": ""}


def rejected_entry(command: str, reason: str) -> dict[str, Any]:
    """허용 목록에서 거부되어 실행하지 않은 명령의 기록 항목입니다."""
    return {
        "command": command,
        "result": f"게이트 3 허용 목록 거부 - 실행하지 않음: {reason}",
        "exit_code": REJECTED_EXIT_CODE,
        "passed": 0,
        "failed": 0,
        "skipped": 0,
        "executed": False,
    }


def run_verification_commands(
    commands: list[str],
    repo: Path,
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
) -> list[dict[str, Any]]:
    """Capsule 의 검증 명령을 순서대로 실행하고 항목 목록을 돌려줍니다.

    허용 목록 밖 명령은 실행하지 않고 거부로 기록합니다. 실행 여부는 게이트 3 과
    같은 판정 함수가 정하므로 게이트가 통과시킨 명령만 실행됩니다. 거부든 실패든
    멈추지 않습니다. 보고서에는 실제로 일어난 일을 그대로 남겨야 합니다.
    """
    entries: list[dict[str, Any]] = []
    for command in commands:
        plan = plan_verification_command(command, repo)
        if not plan["allowed"]:
            entries.append(rejected_entry(command, plan["reason"]))
            continue
        exit_code, stdout, stderr = _run(plan["argv"], plan["cwd"], timeout)
        entries.append(build_verification_entry(command, exit_code, stdout, stderr))
    return entries


def filter_gitignored(repo: Path, paths: list[str]) -> list[str]:
    """gitignore 대상 경로를 걸러냅니다. 보고서 changed_files 는 커밋 대상만 담습니다.

    `--no-index` 를 줘야 강제로 add 된 무시 대상 파일도 걸러집니다.
    """
    if not paths:
        return []
    try:
        # 저장소 로컬 git 을 고정 인자로만 실행합니다.
        proc = subprocess.run(  # nosec B603 B607
            ["git", "check-ignore", "--no-index", "--stdin"],
            cwd=str(repo),
            input="\n".join(paths) + "\n",
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return list(paths)
    ignored = {line.strip() for line in (proc.stdout or "").splitlines() if line.strip()}
    return [path for path in paths if path not in ignored]


def git_changed_files(repo: Path, base: str = "main", branch: str = "HEAD") -> list[str]:
    """base...branch 사이의 변경 파일 목록을 gitignore 대상 없이 돌려줍니다."""
    argv = ["git", "diff", "--name-only", f"{base}...{branch}"]
    code, stdout, stderr = _run(argv, repo, 120)
    if code != 0:
        raise RuntimeError(f"git diff 실패 ({base}...{branch}): {stderr.strip()}")
    paths = [line.strip() for line in stdout.splitlines() if line.strip()]
    return filter_gitignored(repo, paths)


def skeleton_report(
    capsule_path: Path | None, repo: Path, base: str, branch: str
) -> dict[str, Any]:
    """보고서가 없을 때 계약 필수 항목을 채운 뼈대를 만듭니다."""
    task_id = ""
    if capsule_path is not None and capsule_path.is_file():
        task_id = str(parse_capsule_scalar(load_capsule(capsule_path), "task_id") or "")
    report: dict[str, Any] = {
        "schema": SCHEMA_NAME,
        "version": SCHEMA_VERSION,
        "task_id": task_id,
        "dispatch_id": "",
        "status": "succeeded",
        "branch": branch,
        "commit": "",
        "commit_count": 0,
        "changed_files": [],
        "read_files": [],
        "verification": [],
        "metrics": {"before": None, "after": None},
        "verdict": "candidate",
        "blocking_issues": [],
        "remaining_risks": [],
        "artifacts": [],
        "reproduce": [],
    }
    code, stdout, _stderr = _run(["git", "rev-parse", branch], repo, 60)
    if code == 0 and stdout.strip():
        report["commit"] = stdout.strip()
    return report


def fill_report(
    report_path: Path,
    capsule_path: Path | None = None,
    repo: Path = PROJECT_ROOT,
    base: str = "main",
    branch: str = "HEAD",
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
    commands: list[str] | None = None,
) -> dict[str, Any]:
    """검증을 실제로 실행해 보고서 파일을 채우고, 기록한 내용을 돌려줍니다."""
    repo_path = Path(repo).resolve()
    report_file = Path(report_path)

    if commands is None:
        if capsule_path is None:
            raise ValueError("검증 명령을 알 수 없습니다. --capsule 또는 --commands 가 필요합니다.")
        commands = parse_capsule_list(load_capsule(capsule_path), "verification_commands")

    if report_file.is_file():
        try:
            report = json.loads(report_file.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise ValueError(f"기존 보고서를 읽을 수 없습니다: {exc}") from exc
        if not isinstance(report, dict):
            raise ValueError("기존 보고서의 최상위 구조가 객체가 아닙니다.")
    else:
        report = skeleton_report(
            Path(capsule_path) if capsule_path else None, repo_path, base, branch
        )

    entries = run_verification_commands(commands, repo_path, timeout=timeout)
    report["verification"] = entries
    report["changed_files"] = git_changed_files(repo_path, base=base, branch=branch)
    if not report.get("commit"):
        code, stdout, _stderr = _run(["git", "rev-parse", branch], repo_path, 60)
        if code == 0 and stdout.strip():
            report["commit"] = stdout.strip()

    report_file.parent.mkdir(parents=True, exist_ok=True)
    report_file.write_text(
        json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    return report


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Capsule 의 verification_commands 를 실행해 worker_done 보고서를 채웁니다.",
    )
    parser.add_argument("--capsule", type=Path, default=None, help="Task Capsule YAML 경로")
    parser.add_argument("--report", type=Path, required=True, help="채울 worker_done 보고서 경로")
    parser.add_argument("--repo", type=Path, default=PROJECT_ROOT, help="저장소 루트")
    parser.add_argument("--base", default="main", help="changed_files 계산 기준 ref")
    parser.add_argument("--branch", default="HEAD", help="changed_files 계산 대상 ref")
    parser.add_argument(
        "--timeout",
        type=int,
        default=DEFAULT_TIMEOUT_SECONDS,
        help="명령 하나의 시간 제한(초)",
    )
    parser.add_argument(
        "--command",
        dest="extra_commands",
        action="append",
        default=None,
        help="Capsule 대신 실행할 명령(반복 지정 가능)",
    )
    parser.add_argument("--json", action="store_true", help="결과를 JSON 으로 출력")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    commands = list(args.extra_commands) if args.extra_commands else None
    try:
        report = fill_report(
            report_path=args.report,
            capsule_path=args.capsule,
            repo=args.repo,
            base=args.base,
            branch=args.branch,
            timeout=args.timeout,
            commands=commands,
        )
    except (ValueError, RuntimeError) as exc:
        sys.stderr.write(f"오류 [run_verification]: {exc}\n")
        return 2

    entries = report.get("verification") or []
    failures = [entry for entry in entries if int(entry.get("exit_code", 0)) != 0]
    if args.json:
        print(
            json.dumps(
                {
                    "schema": "ORCA_VERIFICATION_RECORD",
                    "report_path": str(args.report),
                    "command_count": len(entries),
                    "failed_count": len(failures),
                    "changed_file_count": len(report.get("changed_files") or []),
                    "verification": entries,
                    "changed_files": report.get("changed_files") or [],
                },
                indent=2,
                ensure_ascii=False,
            )
        )
    else:
        print(f"검증 실행 기록: {len(entries)}건 (실패 {len(failures)}건)")
        for entry in entries:
            print(
                f"  exit={entry.get('exit_code')} passed={entry.get('passed')} "
                f"failed={entry.get('failed')} skipped={entry.get('skipped')} "
                f"{entry.get('command')}"
            )
            print(f"    {entry.get('result')}")
        print(f"보고서: {args.report}")
        print(f"changed_files: {len(report.get('changed_files') or [])}건")
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())
