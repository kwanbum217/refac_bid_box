"""src/rag/kb_index_runner.py

KB 색인 작업을 자식 프로세스로 실행하고 결과를 worker 스텝 형식으로 돌려줍니다.

색인은 벡터 인덱스 메모리를 잡는 작업이므로 worker 프로세스에서 직접 부르지
않습니다. 자식 프로세스가 끝나면 운영체제가 그 프로세스의 메모리를 전부
회수합니다.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
import signal
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

from src.app.services.api_collector import mask_credentials
from src.app.services.automation_orchestrator import STATUS_FAILED, STATUS_SUCCESS
from src.tasks.error_payload import safe_error

logger = logging.getLogger(__name__)

KB_INDEX_MODULE = "src.rag.kb_index_cli"
KB_INDEX_PROJECT_ROOT = Path(__file__).resolve().parents[2]
# 야간 전체 갱신·수동 KB 갱신의 기존 작업 제한(10800초)과 같은 상한을 쓴다.
KB_INDEX_TIMEOUT_SECONDS = 10800
KB_INDEX_TERMINATE_GRACE_SECONDS = 20

_URL_USERINFO_RE = re.compile(r"([A-Za-z][A-Za-z0-9+.-]*://)[^/\s:@]+:[^/\s@]*@")
# Windows subprocess.CREATE_NEW_PROCESS_GROUP 상수와 같은 값이다.
_WINDOWS_CREATE_NEW_PROCESS_GROUP = 0x00000200


def _redact_log_text(text: str) -> str:
    redacted = mask_credentials(text)
    return _URL_USERINFO_RE.sub(r"\1***@", redacted)


def _forward_kb_child_logs(stderr_text: str, *, failed: bool) -> None:
    text = _redact_log_text(stderr_text.strip())
    if not text:
        return
    log = logger.error if failed else logger.info
    for line in text.splitlines():
        if line.strip():
            log("KB 색인 자식: %s", line)


def _request_graceful_stop(process: asyncio.subprocess.Process) -> None:
    if process.returncode is not None:
        return
    if os.name == "nt":
        ctrl_break = getattr(signal, "CTRL_BREAK_EVENT", None)
        if ctrl_break is not None:
            with contextlib.suppress(AttributeError, OSError, ProcessLookupError):
                process.send_signal(ctrl_break)
                return
        with contextlib.suppress(ProcessLookupError, OSError):
            process.terminate()
        return
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError, OSError):
        with contextlib.suppress(ProcessLookupError, OSError):
            process.terminate()


def _force_kill_kb_index_process(process: asyncio.subprocess.Process) -> None:
    if process.returncode is not None:
        return
    if os.name != "nt":
        with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
            os.killpg(process.pid, signal.SIGKILL)
    with contextlib.suppress(ProcessLookupError, OSError):
        process.kill()


async def _terminate_kb_index_process(process: asyncio.subprocess.Process) -> None:
    """SIGTERM 유예 뒤에도 남은 자식 프로세스 그룹만 SIGKILL 로 끝냅니다."""
    if process.returncode is not None:
        return
    _request_graceful_stop(process)
    loop = asyncio.get_running_loop()
    deadline = loop.time() + KB_INDEX_TERMINATE_GRACE_SECONDS
    interrupted = False
    while process.returncode is None and loop.time() < deadline:
        remaining = deadline - loop.time()
        try:
            await asyncio.sleep(min(0.1, max(0.0, remaining)))
        except asyncio.CancelledError:
            interrupted = True
    if process.returncode is None:
        _force_kill_kb_index_process(process)
    while True:
        try:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(process.communicate(), timeout=5)
            break
        except asyncio.CancelledError:
            interrupted = True
            _force_kill_kb_index_process(process)
    if interrupted:
        raise asyncio.CancelledError


def _parse_kb_index_output(stdout: str) -> dict[str, Any] | None:
    text = stdout.strip()
    if not text:
        return None
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        return None
    return payload if isinstance(payload, dict) else None


def _describe_exit_code(returncode: int) -> str:
    if returncode < 0:
        return f"신호 {abs(returncode)}"
    return f"returncode={returncode}"


async def run_kb_index_subprocess(
    execution_id: str = "", collected_since: datetime | None = None
) -> dict[str, Any]:
    """KB 색인을 별도 프로세스에서 실행해 그 프로세스가 끝나면 메모리를 회수합니다."""
    args = [sys.executable, "-m", KB_INDEX_MODULE, "--execution-id", execution_id]
    if collected_since is not None:
        args.extend(["--collected-since", collected_since.isoformat()])
    spawn_kwargs: dict[str, Any] = {
        "stdout": asyncio.subprocess.PIPE,
        "stderr": asyncio.subprocess.PIPE,
        "cwd": str(KB_INDEX_PROJECT_ROOT),
    }
    if os.name == "nt":
        spawn_kwargs["creationflags"] = _WINDOWS_CREATE_NEW_PROCESS_GROUP
    else:
        spawn_kwargs["start_new_session"] = True
    try:
        process = await asyncio.create_subprocess_exec(*args, **spawn_kwargs)
    except Exception as exc:
        error = safe_error(exc)
        logger.error("KB 색인 자식 프로세스 시작 실패: %s", error)
        return {
            "status": STATUS_FAILED,
            "summary": f"KB 색인 자식 프로세스 시작 실패 ({error['error_type']})",
            "metrics": {"reason": "spawn_failed"},
        }

    try:
        stdout_bytes, stderr_bytes = await asyncio.wait_for(
            process.communicate(), timeout=KB_INDEX_TIMEOUT_SECONDS
        )
    except TimeoutError:
        await _terminate_kb_index_process(process)
        logger.error("KB 색인 자식 프로세스가 제한 시간을 넘어 종료되었습니다.")
        return {
            "status": STATUS_FAILED,
            "summary": (
                f"KB 색인 자식 프로세스가 제한 시간({KB_INDEX_TIMEOUT_SECONDS}초)을 "
                "넘어 종료되었습니다."
            ),
            "metrics": {
                "reason": "timeout",
                "timeout_seconds": KB_INDEX_TIMEOUT_SECONDS,
            },
        }
    except asyncio.CancelledError:
        await _terminate_kb_index_process(process)
        raise
    except Exception as exc:
        await _terminate_kb_index_process(process)
        error = safe_error(exc)
        logger.error("KB 색인 자식 프로세스 실행 실패: %s", error)
        return {
            "status": STATUS_FAILED,
            "summary": f"KB 색인 자식 프로세스 실행 실패 ({error['error_type']})",
            "metrics": {"reason": "exec_failed"},
        }
    finally:
        if process.returncode is None:
            await _terminate_kb_index_process(process)

    returncode = int(process.returncode or 0)
    stdout_text = stdout_bytes.decode("utf-8", errors="replace").strip()
    stderr_text = stderr_bytes.decode("utf-8", errors="replace").strip()
    if returncode < 0:
        _forward_kb_child_logs(stderr_text, failed=True)
        logger.error(
            "KB 색인 자식 프로세스가 %s로 종료되었습니다.",
            _describe_exit_code(returncode),
        )
        return {
            "status": STATUS_FAILED,
            "summary": f"KB 색인 자식 프로세스가 {_describe_exit_code(returncode)}로 종료되었습니다.",
            "metrics": {"reason": "signal", "returncode": returncode},
        }
    payload = _parse_kb_index_output(stdout_text)
    payload_status = str(payload.get("status") or "") if payload is not None else ""
    failed = (
        payload is None
        or returncode != 0
        or payload_status not in {STATUS_SUCCESS, "partial_success"}
    )
    _forward_kb_child_logs(stderr_text, failed=failed)
    if payload is None:
        logger.error(
            "KB 색인 자식 프로세스 출력을 해석하지 못했습니다 (%s).",
            _describe_exit_code(returncode),
        )
        return {
            "status": STATUS_FAILED,
            "summary": (
                "KB 색인 자식 프로세스 출력을 해석하지 못했습니다 "
                f"({_describe_exit_code(returncode)})."
            ),
            "metrics": {"reason": "invalid_output", "returncode": returncode},
        }

    status = str(payload.get("status") or "")
    if returncode != 0 and status not in {STATUS_FAILED, "error"}:
        logger.error(
            "KB 색인 자식 프로세스가 비정상 종료했습니다 (%s).",
            _describe_exit_code(returncode),
        )
        return {
            "status": STATUS_FAILED,
            "summary": (
                f"KB 색인 자식 프로세스가 비정상 종료했습니다 ({_describe_exit_code(returncode)})."
            ),
            "metrics": {
                **dict(payload.get("metrics") or {}),
                "reason": "nonzero_exit",
                "returncode": returncode,
            },
        }
    if returncode != 0 and not payload.get("summary"):
        return {
            **payload,
            "status": STATUS_FAILED,
            "summary": (
                f"KB 색인 자식 프로세스가 실패했습니다 ({_describe_exit_code(returncode)})."
            ),
            "metrics": {
                **dict(payload.get("metrics") or {}),
                "reason": "nonzero_exit",
                "returncode": returncode,
            },
        }
    return payload


def outcome_to_step_result(outcome: dict[str, Any]) -> tuple[str, str, dict[str, Any]]:
    """색인 결과를 3요소 스텝 튜플로 정규화합니다.

    rebuild_knowledge_base 의 status 를 버리고 2요소 튜플을 돌려주면 디스패치
    루프가 성공으로 승격하므로 알 수 없는 status 도 실패로 강등합니다.
    """
    metrics = dict(outcome.get("metrics") or {})
    metrics.setdefault("vector_count", metrics.get("source_bid_count", 0))
    status = str(outcome.get("status") or "")
    allowed_statuses = {STATUS_SUCCESS, "partial_success", STATUS_FAILED, "error"}
    if status not in allowed_statuses:
        status = STATUS_FAILED
        summary = (
            "KB 재구축 상태를 알 수 없어 실패 처리했습니다"
            f" (status={outcome.get('status')!r}). {outcome.get('summary', '')}".strip()
        )
        return status, summary, metrics
    summary = str(outcome.get("summary") or "")
    return status, summary, metrics
