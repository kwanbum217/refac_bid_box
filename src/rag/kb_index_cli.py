"""src/rag/kb_index_cli.py

일일 갱신의 KB 색인을 별도 프로세스에서 실행하는 진입점.

색인은 벡터 인덱스 메모리를 잡는 작업이므로 worker 프로세스에서 직접 부르지
않습니다. 이 프로세스가 끝나면 운영체제가 색인 메모리를 전부 회수합니다.
작업 중 표준출력은 표준오류로 돌리고, 원래 표준출력에는 결과 JSON 한 줄만
돌려줍니다. 실패하면 0 이 아닌 코드로 끝납니다.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import logging
import os
import signal
import sys
from datetime import datetime
from typing import Any, TextIO

logger = logging.getLogger(__name__)


class _IndexTerminationRequested(BaseException):
    """SIGTERM/SIGBREAK 처리기에서 색인 작업 정리를 위해 올리는 예외."""


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m src.rag.kb_index_cli")
    parser.add_argument("--execution-id", default="")
    parser.add_argument("--collected-since", default="")
    return parser.parse_args(argv)


def _parse_collected_since(raw: str) -> datetime | None:
    text = raw.strip()
    if not text:
        return None
    return datetime.fromisoformat(text)


def _redirect_stdout_to_stderr() -> tuple[int | None, TextIO]:
    """작업 중 라이브러리 표준출력이 결과 JSON 을 오염시키지 않게 막습니다."""
    result_stream = sys.stdout
    try:
        stdout_fd = result_stream.fileno()
        stderr_fd = sys.stderr.fileno()
        result_stream.flush()
        result_fd = os.dup(stdout_fd)
        os.dup2(stderr_fd, stdout_fd)
        sys.stdout = sys.stderr
        return result_fd, result_stream
    except (AttributeError, OSError, ValueError):
        return None, result_stream


def _write_result_json(
    result_fd: int | None, fallback_stream: TextIO, payload: dict[str, Any]
) -> None:
    line = json.dumps(payload, ensure_ascii=False, default=str) + "\n"
    if result_fd is not None:
        with contextlib.suppress(Exception):
            sys.stderr.flush()
        with os.fdopen(result_fd, "wb") as out:
            out.write(line.encode("utf-8"))
            out.flush()
        return
    fallback_stream.write(line)
    fallback_stream.flush()


def _configure_child_logging() -> None:
    try:
        from src.app.core.logging_config import configure_logging

        configure_logging()
    except Exception:
        logging.basicConfig(stream=sys.stderr, level=logging.INFO)


def _handle_termination(signum: int, _frame: Any) -> None:
    raise _IndexTerminationRequested(signum)


def _install_termination_handlers() -> None:
    for name in ("SIGTERM", "SIGBREAK"):
        sig = getattr(signal, name, None)
        if sig is None:
            continue
        with contextlib.suppress(ValueError, OSError):
            signal.signal(sig, _handle_termination)


def _safe_error_type(exc: BaseException) -> str:
    from src.tasks.error_payload import safe_error

    return str(safe_error(exc)["error_type"])


def _run_rebuild(execution_id: str, collected_since: datetime | None) -> dict[str, Any]:
    from src.app.core.db import SessionLocal
    from src.app.services.kb_builder import rebuild_knowledge_base

    db = SessionLocal()
    try:
        return rebuild_knowledge_base(
            db, pipeline_run_id=execution_id, collected_since=collected_since
        )
    except Exception as exc:
        with contextlib.suppress(Exception):
            db.rollback()
        return {
            "status": "failed",
            "summary": f"KB 색인 작업 실패 ({_safe_error_type(exc)})",
            "metrics": {},
        }
    finally:
        with contextlib.suppress(Exception):
            db.close()


def main(argv: list[str] | None = None) -> int:
    result_fd, result_stream = _redirect_stdout_to_stderr()
    _install_termination_handlers()
    try:
        _configure_child_logging()
        args = _parse_args(argv)
        collected_since = _parse_collected_since(args.collected_since)
        outcome = _run_rebuild(args.execution_id, collected_since)
    except _IndexTerminationRequested:
        logger.warning("KB 색인 작업이 종료 신호를 받아 정리하고 종료합니다.")
        outcome = {
            "status": "failed",
            "summary": "KB 색인 자식 프로세스가 종료 신호를 받았습니다.",
            "metrics": {"reason": "terminated"},
        }
    except Exception as exc:
        logger.error("KB 색인 작업 실패 (%s)", _safe_error_type(exc))
        outcome = {
            "status": "failed",
            "summary": f"KB 색인 작업 실패 ({_safe_error_type(exc)})",
            "metrics": {},
        }

    payload = dict(outcome) if isinstance(outcome, dict) else {}
    payload.setdefault("status", "failed")
    payload.setdefault("summary", "")
    payload.setdefault("metrics", {})
    _write_result_json(result_fd, result_stream, payload)
    return 0 if payload.get("status") in {"success", "partial_success"} else 1


if __name__ == "__main__":
    sys.exit(main())
