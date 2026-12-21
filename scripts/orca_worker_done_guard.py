#!/usr/bin/env python3
"""
scripts/orca_worker_done_guard.py

worker_done 완료 보고 및 전송 단일 진입점 가드.
Capsule 과 report_path 를 받아 파일 실존, ORCA_WORKER_DONE_V2 필수 필드, task_id 일치,
commit 실존, changed_files 와 실제 diff 일치, allowed_write_files 범위 준수를
엄격히 검사하고, 통과할 때만 orca orchestration send 를 실행합니다.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess  # nosec B404 - 검증 명령 실행용으로만 subprocess 를 가져옵니다
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

try:
    from scripts.orca_contract import (
        ContractError,
        load_capsule,
        load_report,
        parse_capsule_list,
        parse_capsule_scalar,
        string_list,
        verify_changed_files_match,
        verify_commit_exists,
        write_scope_excess,
    )
except (ModuleNotFoundError, ImportError):
    _repo_root = Path(__file__).resolve().parent.parent
    if str(_repo_root) not in sys.path:
        sys.path.insert(0, str(_repo_root))
    from scripts.orca_contract import (
        ContractError,
        load_capsule,
        load_report,
        parse_capsule_list,
        parse_capsule_scalar,
        string_list,
        verify_changed_files_match,
        verify_commit_exists,
        write_scope_excess,
    )

REQUIRED_WORKER_DONE_FIELDS = [
    "schema",
    "version",
    "task_id",
    "status",
    "branch",
    "commit",
    "commit_count",
    "changed_files",
    "read_files",
    "verification",
    "verdict",
    "blocking_issues",
]

FROM_HANDLE_ENV_VAR = "ORCA_TERMINAL_HANDLE"

SUCCESS_STATUSES = frozenset({"succeeded", "completed", "done", "success"})
DONE_GUARD_ATTEMPTS_FILENAME = "done_guard_attempts.json"
ESCALATION_HINT_THRESHOLD = 3
ESCALATION_HINT = "고치지 못하면 status 를 failed 로 바꾸거나 --type escalation 으로 보고하라"
TREE_SHA_PATTERN = re.compile(r"[0-9a-fA-F]{40,64}")

DISPATCH_CAPABILITY_PATTERN = re.compile(r"dcap_[A-Za-z0-9]+")
DISPATCH_CAPABILITY_DIRNAME = "dispatch_capabilities"
DISPATCH_IDENTITY_SUFFIX = ".identity"
CAPSULE_ASSIGNEE_FIELDS = ("assignee_handle", "assignee")
SUPERVISED_WORKER_DISPATCH_STATES = frozenset(
    {
        "starting",
        "ready",
        "start_unknown",
        "stopping",
        "stop_unknown",
        "succeeded",
        "failed",
        "stopped",
        "abandoned",
    }
)


def mask_dispatch_capability(token: str) -> str:
    """토큰 앞 일부만 보여주고 나머지를 가립니다. 전체 토큰을 로그에 남기지 않습니다."""
    text = (token or "").strip()
    if len(text) <= 9:
        return "***"
    return f"{text[:9]}***"


def dispatch_capability_file(repo: str | Path, task_id: str) -> Path:
    """워크트리 안 task 별 capability 기록 파일 경로를 반환합니다 (.orca 아래)."""
    safe_task = re.sub(r"[^A-Za-z0-9_-]", "_", (task_id or "unknown").strip() or "unknown")
    return Path(repo) / ".orca" / DISPATCH_CAPABILITY_DIRNAME / f"{safe_task}.capability"


def dispatch_identity_file(repo: str | Path, task_id: str) -> Path:
    """워크트리 안 task 별 Dispatch 신원 기록 파일 경로를 반환합니다 (.orca 아래)."""
    safe_task = re.sub(r"[^A-Za-z0-9_-]", "_", (task_id or "unknown").strip() or "unknown")
    return (
        Path(repo)
        / ".orca"
        / DISPATCH_CAPABILITY_DIRNAME
        / f"{safe_task}{DISPATCH_IDENTITY_SUFFIX}"
    )


def read_dispatch_identity(
    task_id: str | None,
    repo: str | Path | None = None,
) -> tuple[str, str, Path | None]:
    """Dispatch 시점에 기록한 신원 파일을 읽습니다.

    워커 셸의 ORCA_TERMINAL_HANDLE 은 다른 워커 값을 물려받을 수 있습니다.
    2026-11-29 에 실제로 다른 핸들이 섞여 consumer_fenced 거부가 났습니다.
    그래서 Dispatch 때 기록한 파일을 환경변수보다 먼저 봅니다. 파일이 없거나
    깨졌으면 빈 값을 돌려주고 호출부가 기존 동작으로 내려갑니다.
    """
    tid = (task_id or "").strip()
    if not tid:
        return "", "", None
    identity_file = dispatch_identity_file(repo if repo is not None else Path.cwd(), tid)
    try:
        payload = json.loads(identity_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, ValueError):
        return "", "", identity_file
    if not isinstance(payload, dict):
        return "", "", identity_file
    handle = payload.get("handle")
    dispatch = payload.get("dispatch_id")
    stored_handle = handle.strip() if isinstance(handle, str) else ""
    stored_dispatch = dispatch.strip() if isinstance(dispatch, str) else ""
    return stored_handle, stored_dispatch, identity_file


def resolve_dispatch_capability(
    explicit: str | None = None,
    task_id: str | None = None,
    repo: str | Path | None = None,
) -> tuple[str, list[str]]:
    """dispatch capability 토큰을 해소합니다.

    명시 인자가 기록 파일보다 우선합니다. 미지정 시에만 워크트리 안
    .orca/dispatch_capabilities/<task_id>.capability 파일을 읽습니다.
    토큰을 구하지 못하면 전송하지 않도록 ValueError 로 종료합니다.
    해소했다는 사실만 알리고 토큰 전체는 provenance 에 남기지 않습니다.
    """
    provenance: list[str] = []

    explicit_token = (explicit or "").strip()
    if explicit_token:
        return explicit_token, provenance

    tid = (task_id or "").strip()
    if not tid:
        raise ValueError(
            "--dispatch-capability 미지정이며 task_id 없이 기록 파일도 해소할 수 없어 "
            "capability 토큰을 구하지 못했습니다. --dispatch-capability 로 명시하십시오."
        )
    cap_file = dispatch_capability_file(repo if repo is not None else Path.cwd(), tid)
    try:
        stored = cap_file.read_text(encoding="utf-8").strip().split()[0]
    except (OSError, IndexError):
        raise ValueError(
            "--dispatch-capability 미지정이며 기록 파일에서도 토큰을 해소하지 못했습니다 "
            f"({cap_file}). dispatch 시점에 기록된 capability 가 없으므로 "
            "--dispatch-capability 로 명시하십시오."
        ) from None
    if not DISPATCH_CAPABILITY_PATTERN.fullmatch(stored):
        raise ValueError(
            "--dispatch-capability 미지정이며 기록 파일의 값이 capability 형식이 아니므로 "
            "전송하지 않습니다. --dispatch-capability 로 명시하십시오."
        )
    provenance.append(
        f"--dispatch-capability 값을 기록 파일에서 해소했습니다 "
        f"({cap_file}, 토큰={mask_dispatch_capability(stored)})"
    )
    return stored, provenance


def run_orca_worker_show(dispatch_id: str, timeout: int = 30) -> tuple[int, str, str]:
    """orca orchestration worker-show 로 Dispatch 감독 여부를 조회합니다."""
    binary = os.environ.get("ORCA_BIN") or "orca"
    argv = [binary, "orchestration", "worker-show", "--dispatch", dispatch_id, "--json"]
    try:
        proc = subprocess.run(  # nosec B603 - 고정 인자 목록으로 조회만 합니다
            argv,
            capture_output=True,
            text=True,
            check=False,
            timeout=timeout,
        )
        return proc.returncode, proc.stdout, proc.stderr
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 2, "", str(exc)


def confirm_supervised_worker_dispatch(
    dispatch_id: str,
    *,
    task_id: str | None = None,
    terminal: str | None = None,
) -> tuple[bool, str]:
    """capability 없이도 감독 워커(worker-start) Dispatch 인지 확인합니다.

    orca orchestration worker-show 결과가 감독 워커 상태이고 dispatchId·taskId·terminal 이
    현재 전송 신원과 일치할 때만 확인으로 인정합니다. 조회 실패·해석 불가·unsupervised
    상태·불일치는 모두 확인 불가로 돌려줍니다(fail-closed).
    """
    did = (dispatch_id or "").strip()
    if not did:
        return False, "dispatch_id 가 비어 감독 워커 여부를 확인할 수 없습니다."
    code, stdout, stderr = run_orca_worker_show(did)
    if code != 0:
        detail = (stderr or stdout or "").strip()
        return False, f"worker-show 조회 실패 (exit {code}): {detail}"
    try:
        payload = json.loads(stdout or "")
    except (json.JSONDecodeError, ValueError):
        return False, "worker-show 출력을 JSON 으로 해석하지 못했습니다."
    if not isinstance(payload, dict) or payload.get("ok") is False:
        return False, "worker-show 가 실패 결과를 반환했습니다."
    result = payload.get("result")
    if not isinstance(result, dict):
        return False, "worker-show 결과에 result 객체가 없습니다."
    if str(result.get("dispatchId") or "").strip() != did:
        return False, "worker-show 의 dispatchId 가 현재 Dispatch 와 다릅니다."
    state = str(result.get("state") or "").strip().lower()
    if state not in SUPERVISED_WORKER_DISPATCH_STATES:
        return False, f"감독 워커 Dispatch 상태가 아닙니다 (state={state or '없음'})."
    expected_task = (task_id or "").strip()
    if expected_task:
        reported_task = str(result.get("taskId") or "").strip()
        if reported_task != expected_task:
            return False, "worker-show 의 taskId 가 현재 Task 와 다릅니다."
    expected_terminal = (terminal or "").strip()
    if expected_terminal:
        reported_terminal = str(result.get("terminal") or "").strip()
        if reported_terminal != expected_terminal:
            return (
                False,
                "worker-show 의 terminal 이 현재 전송 신원과 다릅니다.",
            )
    return (
        True,
        "orca orchestration worker-show 로 감독 워커 Dispatch 를 확인했습니다 "
        f"(state={state}, terminal={expected_terminal or '미지정'})",
    )


def read_capsule_assignee(capsule_path: str | Path | None) -> str:
    """Capsule 이 명시한 Dispatch assignee 핸들을 읽습니다. 없거나 깨졌으면 빈 값입니다.

    Dispatch 신원 기록 파일이 없는 경우의 마지막 대조 근거입니다. Capsule 에
    assignee 를 적지 않는 기존 Capsule 은 빈 값을 돌려주고 호출부는 기존 동작을
    유지합니다.
    """
    if capsule_path is None:
        return ""
    path = Path(capsule_path)
    try:
        capsule_text = path.read_text(encoding="utf-8")
    except OSError:
        return ""
    for field in CAPSULE_ASSIGNEE_FIELDS:
        value = parse_capsule_scalar(capsule_text, field)
        handle = (value or "").strip()
        if handle:
            return handle
    return ""


def build_send_env(
    resolved_from: str,
    env: Mapping[str, str] | None = None,
    *,
    stderr=None,
) -> dict[str, str]:
    """orca 자식 프로세스 환경에서 ORCA_TERMINAL_HANDLE 을 발신 신원으로 확정합니다.

    워커 셸의 환경변수는 다른 워커 값을 물려받을 수 있습니다. 2026-11-29 에는
    상주 opencode 서비스가 pi 워커 터미널 환경을 그대로 물려주어, --from 을
    기록 값으로 고쳐도 자식 orca 가 환경변수 쪽 신원을 함께 읽어 거부됐습니다.
    부모 환경은 건드리지 않고 자식에게 넘길 사본만 고칩니다.
    """
    source = env if env is not None else os.environ
    child_env = dict(source)
    inherited = str(child_env.get(FROM_HANDLE_ENV_VAR, "") or "").strip()
    target = (resolved_from or "").strip()
    if not target:
        return child_env
    child_env[FROM_HANDLE_ENV_VAR] = target
    if inherited and inherited != target:
        stream = sys.stderr if stderr is None else stderr
        stream.write(
            f"경고: 상속된 {FROM_HANDLE_ENV_VAR}({inherited}) 대신 발신 신원({target})으로 "
            "orca 자식 프로세스 환경을 덮어씁니다\n"
        )
        if hasattr(stream, "flush"):
            stream.flush()
    return child_env


def resolve_sender_identity(
    from_handle: str | None = None,
    dispatch_id: str | None = None,
    env: Mapping[str, str] | None = None,
    *,
    task_id: str | None = None,
    repo: str | Path | None = None,
    assignee: str | None = None,
) -> tuple[str, str, list[str]]:
    """전송 신원(--from, --dispatch-id)을 해소합니다.

    우선순위는 명시 인자 > Dispatch 신원 기록 파일 > ORCA_TERMINAL_HANDLE
    환경변수(--from 에만 적용) > 오류입니다. 워커 셸의 환경변수는 다른 워커
    핸들을 물려받을 수 있어, Dispatch 때 기록한 신원 파일이 있으면 그 값을
    쓰고 provenance 에 환경변수와 달랐다는 사실을 남깁니다. dispatch-id 는
    환경변수 근거가 없으므로 명시 인자나 신원 기록이 없으면 ValueError 입니다.
    신원 없이 전송하는 경로는 없습니다.

    신원 기록도 없이 환경변수만 있을 때 Capsule assignee 를 알면 두 값을
    대조합니다. 다르면 남의 핸들로 보내는 경로이므로 ValueError 로 거부합니다.
    """
    source = env if env is not None else os.environ
    provenance: list[str] = []

    stored_from, stored_dispatch, identity_file = read_dispatch_identity(
        task_id, repo if repo is not None else Path.cwd()
    )

    explicit_from = (from_handle or "").strip()
    if explicit_from:
        resolved_from = explicit_from
    elif stored_from:
        resolved_from = stored_from
        provenance.append(f"--from 값을 Dispatch 신원 기록에서 해소했습니다 ({identity_file})")
        env_from = str(source.get(FROM_HANDLE_ENV_VAR, "") or "").strip()
        if env_from and env_from != stored_from:
            provenance.append(
                f"{FROM_HANDLE_ENV_VAR} 환경변수 값({env_from})이 Dispatch 신원 기록 값({stored_from})과 "
                "달라 신원 기록을 씁니다."
            )
    else:
        env_from = str(source.get(FROM_HANDLE_ENV_VAR, "") or "").strip()
        if not env_from:
            raise ValueError(
                "--from 미지정이며 ORCA_TERMINAL_HANDLE 환경변수도 비어 있어 "
                "전송자 신원을 해소할 수 없습니다. --from 으로 명시하십시오."
            )
        expected = (assignee or "").strip()
        if expected and env_from != expected:
            raise ValueError(
                f"{FROM_HANDLE_ENV_VAR} 환경변수 값({env_from})이 Capsule assignee({expected})와 "
                "다르고 Dispatch 신원 기록도 없어 전송하지 않습니다. "
                "--from 으로 자기 터미널 핸들을 명시하십시오."
            )
        resolved_from = env_from
        provenance.append(
            f"--from 값을 {FROM_HANDLE_ENV_VAR} 환경변수에서 해소했습니다: {resolved_from}"
        )

    explicit_dispatch = (dispatch_id or "").strip()
    if explicit_dispatch:
        resolved_dispatch = explicit_dispatch
    elif stored_dispatch:
        resolved_dispatch = stored_dispatch
        provenance.append(
            f"--dispatch-id 값을 Dispatch 신원 기록에서 해소했습니다 ({identity_file})"
        )
    else:
        raise ValueError(
            "--dispatch-id 인자가 필요합니다. 워커 터미널 환경에서 "
            "dispatch-id 에 대응하는 환경변수가 확인되지 않았으므로 "
            "--dispatch-id 를 명시하십시오."
        )

    return resolved_from, resolved_dispatch, provenance


def is_success_status(status: Any) -> bool:
    """보고서 status 가 완료 성공 계열인지 판정합니다."""
    return str(status or "").strip().lower() in SUCCESS_STATUSES


def current_head_tree(repo: str | Path) -> str:
    """현재 HEAD 커밋의 tree 해시를 돌려줍니다. git 저장소가 아니면 빈 문자열입니다."""
    try:
        proc = subprocess.run(  # nosec B603 B607 - 고정 인자 목록으로 git 을 실행합니다
            ["git", "rev-parse", "HEAD^{tree}"],
            cwd=str(repo),
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except Exception:
        return ""
    if proc.returncode != 0:
        return ""
    tree = (proc.stdout or "").strip()
    return tree if TREE_SHA_PATTERN.fullmatch(tree) else ""


def evaluate_verification_gate(
    report_data: Mapping[str, Any],
    repo: str | Path,
) -> tuple[list[str], list[str], list[dict[str, Any]]]:
    """성공 계열 보고서의 verification 결과와 tree 신선도를 검사합니다.

    반환: (violations, warnings, failures). 실패·차단 status 보고는 검사하지
    않고 그대로 허용합니다. tree 기록이 없는 옛 형식은 경고만 남깁니다.
    """
    violations: list[str] = []
    warnings: list[str] = []
    failures: list[dict[str, Any]] = []
    if not is_success_status(report_data.get("status")):
        return violations, warnings, failures
    verification = report_data.get("verification")
    if not isinstance(verification, list):
        kind = type(verification).__name__
        violation = f"검증 기록 형식 오류: verification 이 리스트가 아닙니다({kind})"
        violations.append(violation)
        failures.append(
            {
                "index": None,
                "command": "<verification>",
                "exit_code": None,
                "executed": None,
                "result": "",
                "reasons": [violation],
                "tree_mismatch": False,
            }
        )
        return violations, warnings, failures
    head_tree = current_head_tree(repo)
    for idx, item in enumerate(verification):
        if not isinstance(item, Mapping):
            message = f"verification[{idx}] 항목이 객체가 아닙니다: {type(item).__name__}"
            violations.append(message)
            failures.append(
                {
                    "index": idx,
                    "command": f"<verification[{idx}]",
                    "exit_code": None,
                    "executed": None,
                    "result": "",
                    "reasons": ["형식 오류"],
                    "tree_mismatch": False,
                }
            )
            continue
        command = str(item.get("command") or "").strip() or f"<verification[{idx}]>"
        result = str(item.get("result") or "").strip()
        executed = item.get("executed", True)
        raw_exit = item.get("exit_code", 0)
        try:
            exit_code = int(raw_exit) if raw_exit is not None else 0
        except (TypeError, ValueError):
            exit_code = None
        reasons: list[str] = []
        tree_mismatch = False
        if executed is False:
            reasons.append("executed=false")
        if "exit_code" in item and exit_code != 0:
            reasons.append(f"exit_code={raw_exit}")
        recorded_tree = str(item.get("tree") or "").strip()
        if recorded_tree:
            if head_tree and recorded_tree != head_tree:
                tree_mismatch = True
                reasons.append(
                    f"tree 불일치(기록 {recorded_tree[:12]}, 현재 HEAD {head_tree[:12]})"
                )
        else:
            warnings.append(
                f"verification[{idx}] '{command}' 에 tree 기록이 없습니다(옛 형식). "
                "현재 HEAD tree 와 대조하지 못했습니다."
            )
        if reasons:
            failures.append(
                {
                    "index": idx,
                    "command": command,
                    "exit_code": raw_exit,
                    "executed": executed,
                    "result": result,
                    "reasons": reasons,
                    "tree_mismatch": tree_mismatch,
                }
            )
            violations.append(
                f"검증 실패: 명령 '{command}' (exit_code={raw_exit}, executed={executed}, "
                f"result={result or '요약 없음'})"
            )
    return violations, warnings, failures


def guard_attempts_file(repo: str | Path, task_id: str | None) -> Path | None:
    """Task 별 연속 거부 횟수 기록 파일 경로를 반환합니다."""
    tid = (task_id or "").strip()
    if not tid:
        return None
    safe_task = re.sub(r"[^A-Za-z0-9_-]", "_", tid) or "unknown"
    return Path(repo) / ".orca" / "capsules" / safe_task / DONE_GUARD_ATTEMPTS_FILENAME


def load_guard_attempts(path: Path | None) -> int:
    """저장된 연속 거부 횟수를 읽습니다. 없거나 깨졌으면 0 입니다."""
    if path is None:
        return 0
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, ValueError):
        return 0
    if not isinstance(data, dict):
        return 0
    try:
        return max(0, int(data.get("attempts", 0)))
    except (TypeError, ValueError):
        return 0


def record_guard_rejection(repo: str | Path, task_id: str | None) -> int:
    """Task 의 연속 거부 횟수를 하나 늘려 기록하고 새 값을 돌려줍니다."""
    path = guard_attempts_file(repo, task_id)
    attempts = load_guard_attempts(path) + 1
    if path is None:
        return attempts
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(
                {"task_id": (task_id or "").strip(), "attempts": attempts},
                ensure_ascii=False,
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
    except OSError:
        return attempts
    return attempts


def clear_guard_attempts(repo: str | Path, task_id: str | None) -> None:
    """통과한 Task 의 연속 거부 횟수 기록을 지웁니다."""
    path = guard_attempts_file(repo, task_id)
    if path is None:
        return
    try:
        path.unlink()
    except OSError:
        return


def validate_worker_done(
    capsule_path: Path,
    report_path: Path,
    repo: Path,
    base: str = "main",
    branch: str = "HEAD",
) -> tuple[bool, list[str], dict[str, Any]]:
    """worker_done 보고서와 작업 트리의 계약 정합성을 검증합니다."""
    violations: list[str] = []
    details: dict[str, Any] = {
        "capsule": str(capsule_path),
        "report": str(report_path),
        "task_id": None,
        "origin": None,
    }

    # 1. Capsule 파일 확인 및 파싱
    if not capsule_path.is_file():
        violations.append(f"Capsule 파일이 존재하지 않습니다: {capsule_path}")
        details["origin"] = "capsule_spec_error"
        return False, violations, details

    try:
        capsule_text = load_capsule(capsule_path)
    except Exception as exc:
        violations.append(f"Capsule 파일 로드 실패: {exc}")
        details["origin"] = "capsule_spec_error"
        return False, violations, details

    capsule_task_id = parse_capsule_scalar(capsule_text, "task_id")
    details["task_id"] = capsule_task_id
    allowed_write = parse_capsule_list(capsule_text, "allowed_write_files")

    # 2. Report 파일 확인 및 파싱
    if not report_path.is_file():
        violations.append(f"worker_done 보고 파일이 존재하지 않습니다: {report_path}")
        details["origin"] = "worker_scope_violation"
        return False, violations, details

    try:
        report_data = load_report(report_path)
    except ContractError as exc:
        violations.append(f"worker_done 보고서 로드/파싱 실패: {exc}")
        details["origin"] = "worker_scope_violation"
        return False, violations, details

    # 3. 필수 필드 검사
    missing_fields = [f for f in REQUIRED_WORKER_DONE_FIELDS if f not in report_data]
    if missing_fields:
        violations.append(f"ORCA_WORKER_DONE_V2 필수 필드 누락: {missing_fields}")
        details["origin"] = "worker_scope_violation"

    schema_val = report_data.get("schema")
    if schema_val != "ORCA_WORKER_DONE_V2":
        violations.append(f"schema 가 ORCA_WORKER_DONE_V2 가 아닙니다: {schema_val}")
        details["origin"] = "worker_scope_violation"

    # 4. Task ID 대조
    report_task_id = report_data.get("task_id")
    if capsule_task_id and report_task_id != capsule_task_id:
        violations.append(f"task_id 불일치: Capsule({capsule_task_id}) vs Report({report_task_id})")
        details["origin"] = "capsule_spec_error"
        return False, violations, details

    status = report_data.get("status")
    commit_sha = str(report_data.get("commit") or "").strip()
    commit_count = report_data.get("commit_count", 0)
    changed_files = string_list(report_data.get("changed_files"))

    # 5. status == succeeded 일 때의 엄격 검증
    if status == "succeeded":
        # 쓰기 작업인데 커밋이 0인 경우
        if allowed_write and commit_count == 0:
            violations.append(
                "코드 변경 작업에서 commit_count 가 0 입니다 (succeeded 대신 escalation 필요)"
            )
            details["origin"] = "worker_scope_violation"

        # 커밋 SHA 실존성 검증
        if commit_sha:
            ok_commit, msg_commit = verify_commit_exists(repo, commit_sha)
            if not ok_commit:
                violations.append(f"커밋 실존성 검증 실패: {msg_commit}")
                details["origin"] = "worker_scope_violation"

        # diff 와 changed_files 대조
        ok_diff, msg_diff = verify_changed_files_match(repo, base, branch, changed_files)
        if not ok_diff:
            violations.append(f"실제 git diff 와 changed_files 불일치: {msg_diff}")
            details["origin"] = "worker_scope_violation"

        # allowed_write_files 범위 준수 검사
        if not allowed_write:
            if changed_files:
                violations.append(
                    f"읽기 전용 Task 인데 changed_files 가 존재합니다: {changed_files}"
                )
                details["origin"] = "worker_scope_violation"
        else:
            excess = write_scope_excess(changed_files, allowed_write)
            if excess:
                violations.append(
                    f"허용된 쓰기 범위를 벗어난 파일이 보고서에 포함되었습니다: {excess}"
                )
                details["origin"] = "worker_scope_violation"

    return len(violations) == 0, violations, details


def execute_orca_send(
    task_id: str,
    from_handle: str | None = None,
    to_handle: str | None = None,
    dispatch_id: str | None = None,
    dispatch_capability: str | None = None,
    subject: str = "I-F contract enforcement complete",
    body: str = "",
    outcome: str = "succeeded",
    files_modified: str | None = None,
    report_path: str | Path | None = None,
    env: Mapping[str, str] | None = None,
) -> tuple[int, str, str]:
    """orca orchestration send 명령을 실행합니다.

    env 를 주면 부모 셸 환경 대신 그 사본으로 자식을 띄웁니다. 신원 기록에서
    해소한 핸들을 자식 환경에도 넣어, --from 과 환경변수가 다른 워커를 가리키는
    상태를 없앱니다.
    """
    cmd = ["orca", "orchestration", "send", "--type", "worker_done"]
    if from_handle:
        cmd.extend(["--from", from_handle])
    if to_handle:
        cmd.extend(["--to", to_handle])
    if task_id:
        cmd.extend(["--task-id", task_id])
    if dispatch_id:
        cmd.extend(["--dispatch-id", dispatch_id])
    if dispatch_capability:
        cmd.extend(["--dispatch-capability", dispatch_capability])
    if subject:
        cmd.extend(["--subject", subject])
    if body:
        cmd.extend(["--body", body])
    if outcome:
        cmd.extend(["--outcome", outcome])
    if files_modified:
        cmd.extend(["--files-modified", files_modified])
    if report_path:
        cmd.extend(["--report-path", str(report_path)])

    try:
        proc = subprocess.run(  # nosec B603 - 고정 인자 목록으로 검증 명령을 shell 없이 실행합니다
            cmd,
            capture_output=True,
            text=True,
            check=False,
            env=dict(env) if env is not None else None,
        )
        return proc.returncode, proc.stdout, proc.stderr
    except Exception as exc:
        return 2, "", str(exc)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Orca worker_done 검증 및 단일 전송 진입점")
    parser.add_argument("--capsule", required=True, type=Path, help="Task Capsule YAML 경로")
    parser.add_argument(
        "--report",
        "--report-path",
        dest="report",
        required=True,
        type=Path,
        help="worker_done JSON 보고서 경로",
    )
    parser.add_argument("--repo", type=Path, default=Path.cwd(), help="Git 저장소/워크트리 경로")
    parser.add_argument("--base", default="main", help="비교 기준 git ref")
    parser.add_argument("--branch", default="HEAD", help="검증 대상 git ref")
    parser.add_argument(
        "--send", action="store_true", help="검증 통과 시 orca orchestration send 실행"
    )
    parser.add_argument("--from", dest="from_handle", help="전송자 터미널 핸들")
    parser.add_argument("--to", dest="to_handle", help="수신자 (예: run:<run_id>)")
    parser.add_argument("--dispatch-id", help="Dispatch ID")
    parser.add_argument(
        "--dispatch-capability",
        help="Dispatch 능력 토큰 (워커 Dispatch 서문에서 전달된 값)",
    )
    parser.add_argument("--subject", default="Task completed", help="메시지 제목")
    parser.add_argument("--body", default="Task completion report verified.", help="메시지 본문")
    parser.add_argument("--outcome", default="succeeded", help="결과 (succeeded 또는 escalation)")
    parser.add_argument("--files-modified", help="수정된 파일 목록 (쉼표 구분)")
    parser.add_argument("--json", action="store_true", help="JSON 출력")

    args = parser.parse_args(argv)

    capsule_path = args.capsule.resolve()
    report_path = args.report.resolve()
    repo_path = args.repo.resolve()

    ok, violations, details = validate_worker_done(
        capsule_path=capsule_path,
        report_path=report_path,
        repo=repo_path,
        base=args.base,
        branch=args.branch,
    )

    if not ok:
        origin = details.get("origin") or "worker_scope_violation"
        task_id_for_attempts = details.get("task_id")
        attempts = record_guard_rejection(repo_path, task_id_for_attempts)
        sys.stderr.write("오류 [orca_worker_done_guard]: 검증 실패\n")
        for v in violations:
            sys.stderr.write(f"  - {v}\n")
        if attempts >= ESCALATION_HINT_THRESHOLD:
            sys.stderr.write(f"  {ESCALATION_HINT}\n")
        if args.json:
            print(
                json.dumps(
                    {
                        "ok": False,
                        "origin": origin,
                        "violations": violations,
                        "details": details,
                        "attempts": attempts,
                        "exit_code": 1,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
        return 1

    if Path(report_path).is_file():
        try:
            report_data = load_report(report_path)
        except ContractError as exc:
            sys.stderr.write(f"오류 [orca_worker_done_guard]: 보고서 재로드 실패: {exc}\n")
            return 1
    else:
        # validate_worker_done 이 통과했는데 파일이 없는 경우는 단위 시험이
        # 검증 단계를 대체한 경우뿐입니다. 검사할 보고서가 없으면 게이트를 건너뜁니다.
        report_data = {}

    ver_violations, ver_warnings, ver_failures = evaluate_verification_gate(report_data, repo_path)
    for warning in ver_warnings:
        sys.stderr.write(f"경고 [orca_worker_done_guard]: {warning}\n")

    if ver_violations:
        task_id_for_attempts = details.get("task_id")
        attempts = record_guard_rejection(repo_path, task_id_for_attempts)
        sys.stderr.write("오류 [orca_worker_done_guard]: 검증 결과 게이트 거부\n")
        for failure in ver_failures:
            sys.stderr.write(
                "  - 실패 명령: "
                f"{failure.get('command')} / exit_code={failure.get('exit_code')} / "
                f"result={failure.get('result') or '요약 없음'}\n"
            )
            reasons = failure.get("reasons") or []
            if reasons:
                sys.stderr.write(f"    사유: {', '.join(str(r) for r in reasons)}\n")
        if any(failure.get("tree_mismatch") for failure in ver_failures):
            sys.stderr.write(
                "  검증 뒤 HEAD tree 가 바뀌었습니다. "
                "`python3 scripts/orca_run_verification.py` 를 다시 실행해 검증 기록을 갱신하십시오.\n"
            )
        if attempts >= ESCALATION_HINT_THRESHOLD:
            sys.stderr.write(f"  {ESCALATION_HINT}\n")
        if args.json:
            print(
                json.dumps(
                    {
                        "ok": False,
                        "origin": "verification_gate",
                        "violations": ver_violations,
                        "failures": ver_failures,
                        "details": details,
                        "attempts": attempts,
                        "exit_code": 2,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
        return 2

    clear_guard_attempts(repo_path, details.get("task_id"))

    send_result = None
    identity_provenance: list[str] = []
    if args.send:
        task_id = details.get("task_id") or ""
        try:
            resolved_from, resolved_dispatch, identity_provenance = resolve_sender_identity(
                from_handle=args.from_handle,
                dispatch_id=args.dispatch_id,
                task_id=task_id,
                repo=repo_path,
                assignee=read_capsule_assignee(capsule_path),
            )
        except ValueError as exc:
            sys.stderr.write(f"오류 [orca_worker_done_guard]: 전송 신원 해소 실패: {exc}\n")
            if args.json:
                print(
                    json.dumps(
                        {
                            "ok": False,
                            "origin": "identity_missing",
                            "violations": [str(exc)],
                            "details": details,
                            "exit_code": 2,
                        },
                        ensure_ascii=False,
                        indent=2,
                    )
                )
            return 2
        try:
            resolved_capability, capability_provenance = resolve_dispatch_capability(
                explicit=args.dispatch_capability,
                task_id=task_id,
                repo=repo_path,
            )
        except ValueError as exc:
            capability_error = str(exc)
            supervised, supervised_detail = confirm_supervised_worker_dispatch(
                resolved_dispatch,
                task_id=task_id,
                terminal=resolved_from,
            )
            if not supervised:
                reason = f"{capability_error} / 감독 워커 확인 불가: {supervised_detail}"
                sys.stderr.write(
                    f"오류 [orca_worker_done_guard]: dispatch capability 해소 실패: {reason}\n"
                )
                if args.json:
                    print(
                        json.dumps(
                            {
                                "ok": False,
                                "origin": "capability_missing",
                                "violations": [reason],
                                "details": details,
                                "exit_code": 2,
                            },
                            ensure_ascii=False,
                            indent=2,
                        )
                    )
                return 2
            resolved_capability = ""
            capability_provenance = [
                f"dispatch capability 없이 감독 워커 Dispatch 확인으로 전송합니다 ({supervised_detail})"
            ]
        identity_provenance.extend(capability_provenance)
        code, stdout, stderr = execute_orca_send(
            task_id=task_id,
            from_handle=resolved_from,
            to_handle=args.to_handle,
            dispatch_id=resolved_dispatch,
            dispatch_capability=resolved_capability,
            subject=args.subject,
            body=args.body,
            outcome=args.outcome,
            files_modified=args.files_modified,
            report_path=report_path,
            env=build_send_env(resolved_from),
        )
        send_result = {
            "code": code,
            "stdout": stdout.strip(),
            "stderr": stderr.strip(),
        }
        if code != 0:
            sys.stderr.write(f"오류: orca orchestration send 실패 ({code}): {stderr or stdout}\n")
            if args.json:
                print(
                    json.dumps(
                        {
                            "ok": False,
                            "origin": "send_failed",
                            "send_result": send_result,
                            "exit_code": code,
                        },
                        ensure_ascii=False,
                        indent=2,
                    )
                )
            return code

    if args.json:
        print(
            json.dumps(
                {
                    "ok": True,
                    "task_id": details.get("task_id"),
                    "send_executed": args.send,
                    "send_result": send_result,
                    "identity_resolution": identity_provenance,
                    "exit_code": 0,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        print("worker_done 검증 통과!")
        if args.send:
            for note in identity_provenance:
                print(note)
            print("orca orchestration send 전송 완료.")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
