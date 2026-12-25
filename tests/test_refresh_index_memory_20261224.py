"""일일 갱신 색인 단계의 별도 프로세스 격리 회귀 테스트.

색인은 worker 프로세스 밖에서 실행되어야 하며, 끝나면 그 프로세스가 점유한
벡터 인덱스 메모리가 운영체제로 돌아가야 합니다. 자식 프로세스의 실패는
색인 단계 실패로 드러나고 자식은 남지 않아야 합니다.
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import logging
import os
import socket
import sys
from datetime import datetime
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest

_SITECUSTOMIZE = """
import functools
import hashlib


class _DeterministicEmbedding:
    def __call__(self, input):
        vectors = []
        for text in input:
            digest = hashlib.sha256(str(text).encode("utf-8")).digest()
            vectors.append([round(digest[index] / 255.0, 6) for index in range(32)])
        return vectors


_FAKE = _DeterministicEmbedding()


def _install():
    from chromadb.api.client import Client

    def wrap(original):
        @functools.wraps(original)
        def wrapper(self, *args, **kwargs):
            print("child stdout noise")
            import logging

            logging.getLogger("src.app.services.kb_builder").info("kb index updated 2 docs")
            if kwargs.get("embedding_function") is None:
                kwargs["embedding_function"] = _FAKE
            return original(self, *args, **kwargs)

        return wrapper

    for name in ("get_collection", "get_or_create_collection", "create_collection"):
        original = getattr(Client, name, None)
        if original is not None:
            setattr(Client, name, wrap(original))
    from chromadb.utils.embedding_functions.onnx_mini_lm_l6_v2 import ONNXMiniLM_L6_V2

    def forbidden(*_args, **_kwargs):
        raise AssertionError("자식 프로세스가 chromadb 기본 ONNX 임베딩을 호출했습니다")

    ONNXMiniLM_L6_V2.__call__ = forbidden
    ONNXMiniLM_L6_V2._download_model_if_not_exists = forbidden
    ONNXMiniLM_L6_V2._download = forbidden


_install()
"""


def _assert_async_subprocess_step() -> None:
    from src.tasks import automation_steps

    assert inspect.iscoroutinefunction(automation_steps._step_rag), (
        "색인 단계는 자식 프로세스를 비동기로 기다려야 합니다"
    )


async def _run_step_rag(db: Any, **kwargs: Any) -> tuple[Any, ...]:
    from src.tasks.automation_steps import _step_rag

    result = _step_rag(db, **kwargs)
    if inspect.isawaitable(result):
        result = await result
    return result


def _seed_file_db(path: Path) -> None:
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from src.app.core.db import Base
    from src.app.models.bids import BidAnnouncement

    engine = create_engine(f"sqlite:///{path}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    fixed = datetime(2026, 12, 20, 3, 0, 0)
    for index in range(2):
        session.add(
            BidAnnouncement(
                bid_ntce_no=f"2026{index:06d}",
                bid_ntce_ord="00",
                bid_ntce_nm=f"공고 {index}",
                dminstt_nm="테스트기관",
                category="Servc",
                bid_ntce_dt=fixed,
                collected_at=fixed,
            )
        )
    session.commit()
    session.close()
    engine.dispose()


def _open_file_session(path: Path) -> Any:
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    engine = create_engine(f"sqlite:///{path}")
    return engine, sessionmaker(bind=engine)()


def _pid_alive(pid: int) -> bool:
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.windll.kernel32
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.GetExitCodeProcess.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(wintypes.DWORD),
        ]
        kernel32.GetExitCodeProcess.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        handle = kernel32.OpenProcess(0x1000, False, pid)
        if not handle:
            return False
        try:
            exit_code = wintypes.DWORD()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return False
            return exit_code.value == 259
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


async def _assert_pid_gone(pid: int) -> None:
    loop = asyncio.get_running_loop()
    # 조건이 끝내고, 상한은 무한 대기 방지용 안전 장치입니다(기존 최대 5초와 같음).
    deadline = loop.time() + 5.0
    while _pid_alive(pid):
        assert loop.time() < deadline, f"자식 프로세스 {pid} 가 종료되지 않고 남아 있습니다"
        await asyncio.sleep(0.05)


async def _run_step_rag_with_script(
    script: str, *, timeout: float | None = None, grace: float | None = None
) -> tuple[tuple[Any, ...], dict[str, Any]]:
    real_exec = asyncio.create_subprocess_exec
    recorded: dict[str, Any] = {}

    async def fake_exec(*args: Any, **kwargs: Any) -> Any:
        recorded["args"] = list(args)
        recorded["kwargs"] = dict(kwargs)
        child_kwargs: dict[str, Any] = {}
        for key in ("stdout", "stderr", "cwd", "creationflags"):
            if key in kwargs:
                child_kwargs[key] = kwargs[key]
        if kwargs.get("start_new_session"):
            child_kwargs["start_new_session"] = True
        process = await real_exec(sys.executable, "-c", script, **child_kwargs)
        recorded["pid"] = process.pid
        return process

    stack = contextlib.ExitStack()
    try:
        stack.enter_context(
            patch("asyncio.create_subprocess_exec", new=AsyncMock(side_effect=fake_exec))
        )
        if timeout is not None or grace is not None:
            from src.rag import kb_index_runner

            if timeout is not None:
                stack.enter_context(
                    patch.object(kb_index_runner, "KB_INDEX_TIMEOUT_SECONDS", timeout)
                )
            if grace is not None:
                stack.enter_context(
                    patch.object(kb_index_runner, "KB_INDEX_TERMINATE_GRACE_SECONDS", grace)
                )
        result = await _run_step_rag(None, execution_id="exec-script")
    finally:
        stack.close()
    return result, recorded


@pytest.mark.asyncio
async def test_real_child_indexes_temp_chroma_and_parent_has_no_client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """실제 자식 프로세스가 임시 색인을 갱신하고 부모는 Chroma 클라이언트를 열지 않는다."""
    _assert_async_subprocess_step()
    import chromadb

    from src.app.core.config import settings
    from src.app.services import kb_builder

    db_a = tmp_path / "old.sqlite3"
    db_b = tmp_path / "child.sqlite3"
    chroma_a = tmp_path / "chroma_old"
    chroma_b = tmp_path / "chroma_child"
    _seed_file_db(db_a)
    _seed_file_db(db_b)

    monkeypatch.setenv("KB_MAX_DOCUMENTS", "50")
    monkeypatch.setattr(settings, "EMBEDDING_PROVIDER", "default")
    monkeypatch.setattr(settings, "CHROMA_DB_PATH", str(chroma_a))
    engine_a, session_a = _open_file_session(db_a)
    try:
        expected = kb_builder.rebuild_knowledge_base(session_a, pipeline_run_id="exec-compare")
    finally:
        session_a.close()
        engine_a.dispose()

    site_dir = tmp_path / "sitecustomize_dir"
    site_dir.mkdir()
    (site_dir / "sitecustomize.py").write_text(_SITECUSTOMIZE, encoding="utf-8")
    existing_pythonpath = os.environ.get("PYTHONPATH", "")
    child_pythonpath = str(site_dir)
    if existing_pythonpath:
        child_pythonpath = child_pythonpath + os.pathsep + existing_pythonpath
    monkeypatch.setenv("PYTHONPATH", child_pythonpath)
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_b}")
    monkeypatch.setenv("CHROMA_DB_PATH", str(chroma_b))
    monkeypatch.setenv("EMBEDDING_PROVIDER", "default")

    with (
        caplog.at_level(logging.INFO, logger="src.rag.kb_index_runner"),
        patch(
            "chromadb.PersistentClient",
            side_effect=AssertionError("부모 프로세스가 Chroma 클라이언트를 열었습니다"),
        ),
    ):
        status, summary, metrics = await _run_step_rag(None, execution_id="exec-compare")

    assert status == "success"
    assert "[INFO] src.app.services.kb_builder: kb index updated 2 docs" in caplog.text
    assert "child stdout noise" in caplog.text
    assert summary == expected["summary"]
    expected_metrics = dict(expected["metrics"])
    expected_metrics.setdefault("vector_count", expected_metrics.get("source_bid_count", 0))
    assert "last_embedding_at" in metrics
    assert "last_embedding_at" in expected_metrics
    comparable_metrics = dict(metrics)
    comparable_metrics.pop("last_embedding_at")
    expected_metrics.pop("last_embedding_at")
    assert comparable_metrics == expected_metrics

    client_a = chromadb.PersistentClient(path=str(chroma_a))
    client_b = chromadb.PersistentClient(path=str(chroma_b))
    data_a = client_a.get_collection(kb_builder.COLLECTION_NAME).get(
        include=["documents", "metadatas"]
    )
    data_b = client_b.get_collection(kb_builder.COLLECTION_NAME).get(
        include=["documents", "metadatas"]
    )
    assert sorted(data_b["ids"]) == sorted(data_a["ids"]) == ["bid_1", "bid_2"]
    assert dict(zip(data_b["ids"], data_b["documents"], strict=True)) == dict(
        zip(data_a["ids"], data_a["documents"], strict=True)
    )
    assert dict(zip(data_b["ids"], data_b["metadatas"], strict=True)) == dict(
        zip(data_a["ids"], data_a["metadatas"], strict=True)
    )


@pytest.mark.asyncio
async def test_step_rag_passes_execution_and_collected_since_to_child() -> None:
    _assert_async_subprocess_step()
    from src.tasks import automation_steps

    since = datetime(2026, 12, 23, 4, 30, 0)
    script = 'print(\'{"status": "success", "summary": "ok", "metrics": {"source_bid_count": 2}}\')'
    real_exec = asyncio.create_subprocess_exec
    recorded: dict[str, Any] = {}
    pids: list[int] = []

    async def fake_exec(*args: Any, **kwargs: Any) -> Any:
        recorded["args"] = list(args)
        recorded["kwargs"] = dict(kwargs)
        child_kwargs = {
            key: kwargs[key]
            for key in ("stdout", "stderr", "cwd", "creationflags")
            if key in kwargs
        }
        if kwargs.get("start_new_session"):
            child_kwargs["start_new_session"] = True
        process = await real_exec(sys.executable, "-c", script, **child_kwargs)
        pids.append(process.pid)
        return process

    with patch("asyncio.create_subprocess_exec", new=AsyncMock(side_effect=fake_exec)):
        status, _summary, _metrics = await _run_step_rag(
            None, execution_id="exec-args", collected_since=since
        )

    assert status == "success"
    args = recorded["args"]
    assert args[:3] == [sys.executable, "-m", "src.rag.kb_index_cli"]
    assert args[args.index("--execution-id") + 1] == "exec-args"
    assert args[args.index("--collected-since") + 1] == since.isoformat()
    assert recorded["kwargs"]["cwd"] == str(Path(automation_steps.__file__).resolve().parents[2])
    await _assert_pid_gone(pids[0])


@pytest.mark.asyncio
async def test_child_timeout_fails_and_leaves_no_child() -> None:
    _assert_async_subprocess_step()

    started = asyncio.get_running_loop().time()
    (status, summary, metrics), recorded = await _run_step_rag_with_script(
        "import time; time.sleep(60)", timeout=0.5, grace=0.5
    )
    elapsed = asyncio.get_running_loop().time() - started

    assert elapsed < 10
    assert status == "failed"
    assert "제한 시간" in summary
    assert metrics["reason"] == "timeout"
    await _assert_pid_gone(recorded["pid"])


@pytest.mark.asyncio
async def test_cancelled_step_rag_kills_child() -> None:
    _assert_async_subprocess_step()
    from src.rag import kb_index_runner
    from src.tasks.automation_steps import _step_rag

    real_exec = asyncio.create_subprocess_exec
    spawned = asyncio.Event()
    pids: list[int] = []

    async def fake_exec(*_args: Any, **kwargs: Any) -> Any:
        child_kwargs = {
            key: kwargs[key]
            for key in ("stdout", "stderr", "cwd", "creationflags")
            if key in kwargs
        }
        if kwargs.get("start_new_session"):
            child_kwargs["start_new_session"] = True
        process = await real_exec(
            sys.executable, "-c", "import time; time.sleep(60)", **child_kwargs
        )
        pids.append(process.pid)
        spawned.set()
        return process

    with (
        patch("asyncio.create_subprocess_exec", new=AsyncMock(side_effect=fake_exec)),
        patch.object(kb_index_runner, "KB_INDEX_TERMINATE_GRACE_SECONDS", 1.0),
    ):
        task = asyncio.create_task(_step_rag(None))
        await asyncio.wait_for(spawned.wait(), timeout=5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    await _assert_pid_gone(pids[0])


@pytest.mark.asyncio
async def test_nonzero_exit_is_failed_even_with_success_payload(
    caplog: pytest.LogCaptureFixture,
) -> None:
    _assert_async_subprocess_step()
    script = (
        'import json, sys; print(json.dumps({"status": "success", "summary": "가짜 성공", '
        '"metrics": {}})); print("password=supersecret /internal/path", file=sys.stderr); '
        "sys.exit(3)"
    )
    with caplog.at_level(logging.INFO, logger="src.rag.kb_index_runner"):
        (status, summary, metrics), recorded = await _run_step_rag_with_script(script)

    assert status == "failed"
    assert "returncode=3" in summary
    assert "가짜 성공" not in summary
    assert "supersecret" not in summary
    assert "/internal/path" not in summary
    assert metrics["reason"] == "nonzero_exit"
    assert "supersecret" not in caplog.text
    assert "password=***" in caplog.text
    await _assert_pid_gone(recorded["pid"])


@pytest.mark.asyncio
async def test_failed_payload_nonzero_preserves_summary() -> None:
    _assert_async_subprocess_step()
    script = (
        'import json, sys; print(json.dumps({"status": "failed", "summary": "색인 실패", '
        '"metrics": {"source_bid_count": 0}})); sys.exit(1)'
    )
    (status, summary, metrics), recorded = await _run_step_rag_with_script(script)

    assert status == "failed"
    assert summary == "색인 실패"
    assert metrics["source_bid_count"] == 0
    await _assert_pid_gone(recorded["pid"])


@pytest.mark.asyncio
async def test_broken_child_output_is_failed(caplog: pytest.LogCaptureFixture) -> None:
    _assert_async_subprocess_step()
    script = "import sys; print('this is not json'); print('api_key=supersecret', file=sys.stderr)"
    with caplog.at_level(logging.INFO, logger="src.rag.kb_index_runner"):
        (status, summary, metrics), recorded = await _run_step_rag_with_script(script)

    assert status == "failed"
    assert "해석하지 못했습니다" in summary
    assert "supersecret" not in summary
    assert metrics["reason"] == "invalid_output"
    assert "supersecret" not in caplog.text
    assert "api_key=***" in caplog.text
    await _assert_pid_gone(recorded["pid"])


@pytest.mark.asyncio
async def test_spawn_failure_is_structured_failure(caplog: pytest.LogCaptureFixture) -> None:
    _assert_async_subprocess_step()
    error = RuntimeError("connect serviceKey=supersecret /internal/path failed")
    with (
        caplog.at_level(logging.INFO, logger="src.rag.kb_index_runner"),
        patch(
            "asyncio.create_subprocess_exec",
            new=AsyncMock(side_effect=error),
        ),
    ):
        status, summary, metrics = await _run_step_rag(None)

    assert status == "failed"
    assert "시작 실패" in summary
    assert "RuntimeError" in summary
    assert "supersecret" not in summary
    assert "/internal/path" not in summary
    assert metrics["reason"] == "spawn_failed"
    assert "supersecret" not in caplog.text
    assert "/internal/path" not in caplog.text


@pytest.mark.asyncio
async def test_signal_death_is_failed_and_leaves_no_child(
    caplog: pytest.LogCaptureFixture,
) -> None:
    _assert_async_subprocess_step()
    if os.name == "nt":
        script = (
            "import json, sys; print(json.dumps({'status': 'success', 'summary': 'ok', "
            "'metrics': {}})); print('token=supersecret', file=sys.stderr); sys.exit(9)"
        )
    else:
        script = (
            "import os, signal, sys; print('token=supersecret', file=sys.stderr); "
            "os.kill(os.getpid(), signal.SIGKILL)"
        )
    with caplog.at_level(logging.INFO, logger="src.rag.kb_index_runner"):
        (status, summary, metrics), recorded = await _run_step_rag_with_script(script)

    assert status == "failed"
    assert "supersecret" not in summary
    assert "supersecret" not in caplog.text
    if os.name == "nt":
        assert "returncode=9" in summary
        assert metrics["reason"] == "nonzero_exit"
    else:
        assert "신호" in summary
        assert metrics["reason"] == "signal"
    await _assert_pid_gone(recorded["pid"])


@pytest.mark.asyncio
async def test_sigterm_grace_allows_child_cleanup(tmp_path: Path) -> None:
    _assert_async_subprocess_step()
    marker = tmp_path / "cleanup.txt"
    script = f"""
import signal, sys, time

def handle(signum, frame):
    with open({str(marker)!r}, "w", encoding="utf-8") as handle_file:
        handle_file.write("handled")
    sys.exit(7)

signal.signal(signal.SIGTERM, handle)
if hasattr(signal, "SIGBREAK"):
    signal.signal(signal.SIGBREAK, handle)
time.sleep(60)
"""
    started = asyncio.get_running_loop().time()
    grace = 0.5 if os.name == "nt" else 5.0
    (status, _summary, metrics), recorded = await _run_step_rag_with_script(
        script, timeout=0.3, grace=grace
    )
    elapsed = asyncio.get_running_loop().time() - started

    assert status == "failed"
    assert metrics["reason"] == "timeout"
    if os.name != "nt":
        assert marker.read_text(encoding="utf-8") == "handled"
    assert elapsed < 4.0
    await _assert_pid_gone(recorded["pid"])


@pytest.mark.asyncio
async def test_sigterm_ignored_child_is_force_killed_after_grace() -> None:
    _assert_async_subprocess_step()
    script = "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(60)"
    started = asyncio.get_running_loop().time()
    (status, _summary, metrics), recorded = await _run_step_rag_with_script(
        script, timeout=0.2, grace=0.5
    )
    elapsed = asyncio.get_running_loop().time() - started

    assert status == "failed"
    assert metrics["reason"] == "timeout"
    if os.name != "nt":
        assert elapsed >= 0.5
    assert elapsed < 10.0
    await _assert_pid_gone(recorded["pid"])


@pytest.mark.asyncio
async def test_second_cancellation_during_grace_still_kills_child() -> None:
    _assert_async_subprocess_step()
    from src.rag import kb_index_runner
    from src.tasks.automation_steps import _step_rag

    real_exec = asyncio.create_subprocess_exec
    spawned = asyncio.Event()
    pids: list[int] = []
    script = (
        "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); "
        "hasattr(signal, 'SIGBREAK') and signal.signal(signal.SIGBREAK, signal.SIG_IGN); "
        "time.sleep(60)"
    )

    async def fake_exec(*_args: Any, **kwargs: Any) -> Any:
        child_kwargs = {
            key: kwargs[key]
            for key in ("stdout", "stderr", "cwd", "creationflags")
            if key in kwargs
        }
        if kwargs.get("start_new_session"):
            child_kwargs["start_new_session"] = True
        process = await real_exec(sys.executable, "-c", script, **child_kwargs)
        pids.append(process.pid)
        spawned.set()
        return process

    with (
        patch("asyncio.create_subprocess_exec", new=AsyncMock(side_effect=fake_exec)),
        patch.object(kb_index_runner, "KB_INDEX_TIMEOUT_SECONDS", 0.2),
        patch.object(kb_index_runner, "KB_INDEX_TERMINATE_GRACE_SECONDS", 0.8),
    ):
        task = asyncio.create_task(_step_rag(None))
        await asyncio.wait_for(spawned.wait(), timeout=5)
        await asyncio.sleep(0.3)
        task.cancel()
        await asyncio.sleep(0.1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    await _assert_pid_gone(pids[0])


@pytest.mark.asyncio
async def test_cli_sigterm_handler_cleans_up_inflight_rebuild(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _assert_async_subprocess_step()
    marker = tmp_path / "cli_cleanup.txt"
    site_dir = tmp_path / "site_sigterm"
    site_dir.mkdir()
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    started_port = server.getsockname()[1]

    def _accept_started() -> None:
        try:
            server.settimeout(30.0)
            connection, _ = server.accept()
            connection.close()
        finally:
            server.close()

    sitecustomize = f"""
import os, socket, sys, time
sys.path.insert(0, os.getcwd())
from src.app.services import kb_builder

MARKER = {str(marker)!r}

def slow_rebuild(db, pipeline_run_id="", collected_since=None, **kwargs):
    try:
        with open(MARKER, "w", encoding="utf-8") as handle_file:
            handle_file.write("started")
        with socket.create_connection(("127.0.0.1", {started_port}), timeout=5):
            pass
        if os.name == "nt":
            time.sleep(60)
        else:
            # 잠들기 직전에 온 신호는 잠을 깨우지 못하므로 짧게 나눠 자야 처리기가 돕니다.
            deadline = time.monotonic() + 60
            while time.monotonic() < deadline:
                time.sleep(0.05)
    finally:
        with open(MARKER, "w", encoding="utf-8") as handle_file:
            handle_file.write("cleaned")

kb_builder.rebuild_knowledge_base = slow_rebuild
"""
    (site_dir / "sitecustomize.py").write_text(sitecustomize, encoding="utf-8")
    existing_pythonpath = os.environ.get("PYTHONPATH", "")
    child_pythonpath = str(site_dir)
    if existing_pythonpath:
        child_pythonpath = child_pythonpath + os.pathsep + existing_pythonpath
    monkeypatch.setenv("PYTHONPATH", child_pythonpath)
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'cli.sqlite3'}")
    monkeypatch.setenv("CHROMA_DB_PATH", str(tmp_path / "cli_chroma"))
    monkeypatch.setenv("EMBEDDING_PROVIDER", "default")

    real_exec = asyncio.create_subprocess_exec
    pids: list[int] = []

    async def record_exec(*args: Any, **kwargs: Any) -> Any:
        process = await real_exec(*args, **kwargs)
        pids.append(process.pid)
        return process

    grace = 0.5 if os.name == "nt" else None
    if grace is not None:
        from src.rag import kb_index_runner

        monkeypatch.setattr(kb_index_runner, "KB_INDEX_TERMINATE_GRACE_SECONDS", grace)

    startup = asyncio.create_task(asyncio.to_thread(_accept_started))
    try:
        with patch("asyncio.create_subprocess_exec", new=AsyncMock(side_effect=record_exec)):
            task = asyncio.create_task(_run_step_rag(None, execution_id="exec-sigterm"))
            # 자식이 표지를 쓴 직후 접속을 보내므로 대기는 사건으로 끝나고, 상한은 무한 대기 방지용입니다.
            await asyncio.wait_for(asyncio.shield(startup), timeout=35.0)
            assert marker.read_text(encoding="utf-8") == "started"
            task.cancel()
        started = asyncio.get_running_loop().time()
        with pytest.raises(asyncio.CancelledError):
            await task
        elapsed = asyncio.get_running_loop().time() - started

        if os.name != "nt":
            assert marker.read_text(encoding="utf-8") == "cleaned"
            assert elapsed < 4.0
        else:
            assert grace is not None
            assert elapsed >= grace
            assert elapsed < 4.0
            assert marker.read_text(encoding="utf-8") == "started"
        await _assert_pid_gone(pids[0])
    finally:
        startup.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await startup
