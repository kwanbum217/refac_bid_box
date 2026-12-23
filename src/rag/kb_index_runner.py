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
import signal
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

from src.app.services.automation_orchestrator import STATUS_FAILED, STATUS_SUCCESS

logger = logging.getLogger(__name__)

KB_INDEX_MODULE = "src.rag.kb_index_cli"
KB_INDEX_PROJECT_ROOT = Path(__file__).resolve().parents[2]
KB_INDEX_TIMEOUT_SECONDS = 3600


def _signal_kb_index_process(process: asyncio.subprocess.Process) -> None:
    """색인 자식 프로세스와 그 자식들을 함께 종료합니다."""
    if process.returncode is not None:
        return
    if os.name != "nt":
        with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
            os.killpg(process.pid, signal.SIGKILL)
    with contextlib.suppress(ProcessLookupError, OSError):
        process.kill()


async def _terminate_kb_index_process(process: asyncio.subprocess.Process) -> None:
    _signal_kb_index_process(process)
    with contextlib.suppress(Exception):
        await asyncio.wait_for(process.communicate(), timeout=5)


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
    if os.name != "nt":
        spawn_kwargs["start_new_session"] = True
    try:
        process = await asyncio.create_subprocess_exec(*args, **spawn_kwargs)
    except Exception as exc:
        logger.exception("KB 색인 자식 프로세스 시작 실패")
        return {
            "status": STATUS_FAILED,
            "summary": f"KB 색인 자식 프로세스 시작 실패: {exc}",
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
        logger.exception("KB 색인 자식 프로세스 실행 실패")
        return {
            "status": STATUS_FAILED,
            "summary": f"KB 색인 자식 프로세스 실행 실패: {exc}",
            "metrics": {"reason": "exec_failed"},
        }
    finally:
        if process.returncode is None:
            await _terminate_kb_index_process(process)

    returncode = int(process.returncode or 0)
    stdout_text = stdout_bytes.decode("utf-8", errors="replace").strip()
    stderr_text = stderr_bytes.decode("utf-8", errors="replace").strip()
    if returncode < 0:
        logger.error(
            "KB 색인 자식 프로세스가 %s로 종료되었습니다: %s",
            _describe_exit_code(returncode),
            stderr_text[-1000:],
        )
        return {
            "status": STATUS_FAILED,
            "summary": (
                f"KB 색인 자식 프로세스가 {_describe_exit_code(returncode)}로 종료되었습니다. "
                f"{stderr_text[-500:]}"
            ).strip(),
            "metrics": {"reason": "signal", "returncode": returncode},
        }
    payload = _parse_kb_index_output(stdout_text)
    if payload is None:
        logger.error(
            "KB 색인 자식 프로세스 출력을 해석하지 못했습니다 (%s): %s",
            _describe_exit_code(returncode),
            stderr_text[-1000:],
        )
        return {
            "status": STATUS_FAILED,
            "summary": (
                "KB 색인 자식 프로세스 출력을 해석하지 못했습니다 "
                f"({_describe_exit_code(returncode)}). {stderr_text[-500:]}"
            ).strip(),
            "metrics": {"reason": "invalid_output", "returncode": returncode},
        }

    status = str(payload.get("status") or "")
    if returncode != 0 and status not in {STATUS_FAILED, "error"}:
        logger.error(
            "KB 색인 자식 프로세스가 비정상 종료했습니다 (%s): %s",
            _describe_exit_code(returncode),
            stderr_text[-1000:],
        )
        return {
            "status": STATUS_FAILED,
            "summary": (
                "KB 색인 자식 프로세스가 비정상 종료했습니다 "
                f"({_describe_exit_code(returncode)}). {payload.get('summary', '')}"
            ).strip(),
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
