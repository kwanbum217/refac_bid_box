"""일일 갱신 색인 단계의 별도 프로세스 격리 회귀 테스트.

색인은 worker 프로세스 밖에서 실행되어야 하며, 끝나면 그 프로세스가 점유한
벡터 인덱스 메모리가 운영체제로 돌아가야 합니다. 자식 프로세스의 실패는
색인 단계 실패로 드러나고 자식은 남지 않아야 합니다.
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import os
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

        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(0x1000, False, pid)
        if not handle:
            return False
        kernel32.CloseHandle(handle)
        return True
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


async def _assert_pid_gone(pid: int) -> None:
    for _ in range(100):
        if not _pid_alive(pid):
            return
        await asyncio.sleep(0.05)
    assert not _pid_alive(pid), f"자식 프로세스 {pid} 가 종료되지 않고 남아 있습니다"


async def _run_step_rag_with_script(
    script: str, *, timeout: float | None = None
) -> tuple[tuple[Any, ...], dict[str, Any]]:
    real_exec = asyncio.create_subprocess_exec
    recorded: dict[str, Any] = {}

    async def fake_exec(*args: Any, **kwargs: Any) -> Any:
        recorded["args"] = list(args)
        recorded["kwargs"] = dict(kwargs)
        child_kwargs: dict[str, Any] = {}
        for key in ("stdout", "stderr", "cwd"):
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
        if timeout is not None:
            from src.rag import kb_index_runner

            stack.enter_context(patch.object(kb_index_runner, "KB_INDEX_TIMEOUT_SECONDS", timeout))
        result = await _run_step_rag(None, execution_id="exec-script")
    finally:
        stack.close()
    return result, recorded


@pytest.mark.asyncio
async def test_real_child_indexes_temp_chroma_and_parent_has_no_client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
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

    with patch(
        "chromadb.PersistentClient",
        side_effect=AssertionError("부모 프로세스가 Chroma 클라이언트를 열었습니다"),
    ):
        status, summary, metrics = await _run_step_rag(None, execution_id="exec-compare")

    assert status == "success"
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
        child_kwargs = {key: kwargs[key] for key in ("stdout", "stderr", "cwd") if key in kwargs}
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
        "import time; time.sleep(60)", timeout=0.5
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
    from src.tasks.automation_steps import _step_rag

    real_exec = asyncio.create_subprocess_exec
    spawned = asyncio.Event()
    pids: list[int] = []

    async def fake_exec(*_args: Any, **kwargs: Any) -> Any:
        child_kwargs = {key: kwargs[key] for key in ("stdout", "stderr", "cwd") if key in kwargs}
        if kwargs.get("start_new_session"):
            child_kwargs["start_new_session"] = True
        process = await real_exec(
            sys.executable, "-c", "import time; time.sleep(60)", **child_kwargs
        )
        pids.append(process.pid)
        spawned.set()
        return process

    with patch("asyncio.create_subprocess_exec", new=AsyncMock(side_effect=fake_exec)):
        task = asyncio.create_task(_step_rag(None))
        await asyncio.wait_for(spawned.wait(), timeout=5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    await _assert_pid_gone(pids[0])


@pytest.mark.asyncio
async def test_nonzero_exit_is_failed_even_with_success_payload() -> None:
    _assert_async_subprocess_step()
    script = (
        'import json, sys; print(json.dumps({"status": "success", "summary": "가짜 성공", '
        '"metrics": {}})); sys.exit(3)'
    )
    (status, summary, metrics), recorded = await _run_step_rag_with_script(script)

    assert status == "failed"
    assert "returncode=3" in summary
    assert metrics["reason"] == "nonzero_exit"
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
async def test_broken_child_output_is_failed() -> None:
    _assert_async_subprocess_step()
    (status, summary, metrics), recorded = await _run_step_rag_with_script(
        "print('this is not json')"
    )

    assert status == "failed"
    assert "해석하지 못했습니다" in summary
    assert metrics["reason"] == "invalid_output"
    await _assert_pid_gone(recorded["pid"])


@pytest.mark.asyncio
async def test_spawn_failure_is_structured_failure() -> None:
    _assert_async_subprocess_step()
    with patch(
        "asyncio.create_subprocess_exec",
        new=AsyncMock(side_effect=OSError("spawn boom")),
    ):
        status, summary, metrics = await _run_step_rag(None)

    assert status == "failed"
    assert "시작 실패" in summary
    assert metrics["reason"] == "spawn_failed"


@pytest.mark.skipif(os.name == "nt", reason="신호 종료 코드 해석은 POSIX 기준입니다")
@pytest.mark.asyncio
async def test_signal_death_is_failed_and_leaves_no_child() -> None:
    _assert_async_subprocess_step()
    script = "import os, signal; os.kill(os.getpid(), signal.SIGKILL)"
    (status, summary, metrics), recorded = await _run_step_rag_with_script(script)

    assert status == "failed"
    assert "신호" in summary
    assert metrics["reason"] == "signal"
    await _assert_pid_gone(recorded["pid"])
