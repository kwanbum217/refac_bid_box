"""전량 시험 슬롯 회귀 시험(2026-12-22).

새 심볼은 시험 함수 안에서 import 해 기준 코드에서 수집 오류가 아니라 단언 실패로
떨어지게 합니다. conftest 통합 시험은 임시 git 저장소와 실제 pytest 하위 프로세스로만
돌리고 실제 저장소 작업 트리는 건드리지 않습니다.
"""

from __future__ import annotations

import importlib.util
import io
import json
import os
import subprocess
import sys
import time
import types
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
SLOT_SCRIPT = REPO_ROOT / "scripts" / "full_suite_slot.py"
ENV_HELD = "FULL_SUITE_SLOT_HELD"
ENV_TIMEOUT = "FULL_SUITE_SLOT_TIMEOUT_SECONDS"
ENV_MIN_AVAILABLE_MEMORY = "FULL_SUITE_SLOT_MIN_AVAILABLE_MEMORY_BYTES"

_PROBE_PLUGIN = """\
import json
import os
import time
from pathlib import Path

import pytest


def _log(payload):
    path = os.environ.get("PROBE_LOG")
    if not path:
        return
    with Path(path).open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(payload) + "\\n")


@pytest.hookimpl(tryfirst=True)
def pytest_configure(config):
    ready = os.environ.get("PROBE_READY")
    go = os.environ.get("PROBE_GO")
    if ready:
        Path(ready).write_text(str(os.getpid()), encoding="utf-8")
    if go:
        while not Path(go).is_file():
            time.sleep(0.02)


def pytest_sessionstart(session):
    _log({
        "event": "start",
        "t": time.time(),
        "pid": os.getpid(),
        "held": os.environ.get("FULL_SUITE_SLOT_HELD"),
    })


def pytest_sessionfinish(session, exitstatus):
    _log({
        "event": "finish",
        "t": time.time(),
        "pid": os.getpid(),
        "held": os.environ.get("FULL_SUITE_SLOT_HELD"),
        "exitstatus": int(exitstatus),
    })
"""


class _Option:
    def __init__(self, collectonly: bool = False) -> None:
        self.collectonly = collectonly


class _Config:
    def __init__(self, args: list[str], collectonly: bool = False) -> None:
        self.args = list(args)
        self.option = _Option(collectonly)


def _load_slot_module() -> Any:
    assert SLOT_SCRIPT.is_file(), f"scripts/full_suite_slot.py 가 없습니다: {SLOT_SCRIPT}"
    spec = importlib.util.spec_from_file_location("repo_full_suite_slot_test", SLOT_SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _make_git_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(
        ["git", "init", "-q", "-b", "main"],  # noqa: S607 - git 실행 파일은 PATH 에서 찾습니다
        cwd=str(repo),
        capture_output=True,
        text=True,
        check=True,
    )
    return repo


def _write_probe_suite(directory: Path, *, count: int = 100, sleep_seconds: float = 0.0) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    for index in range(count - 1):
        (directory / f"test_probe_{index:03d}.py").write_text(
            "def test_ok():\n    pass\n", encoding="utf-8"
        )
    (directory / "test_probe_sleep.py").write_text(
        f"import time\n\n\ndef test_probe_sleep():\n    time.sleep({sleep_seconds})\n",
        encoding="utf-8",
    )
    return directory


def _write_probe_plugin(directory: Path) -> None:
    (directory / "slot_probe_plugin.py").write_text(_PROBE_PLUGIN, encoding="utf-8")


def _pytest_cmd(suite_dir: Path, *extra: str) -> list[str]:
    return [
        sys.executable,
        "-m",
        "pytest",
        str(suite_dir),
        "-q",
        "-n",
        "0",
        "-c",
        str(REPO_ROOT / "pyproject.toml"),
        "-p",
        "conftest",
        "-p",
        "slot_probe_plugin",
        "-p",
        "no:cacheprovider",
        *extra,
    ]


def _pytest_env(plugin_dir: Path, log_path: Path, **overrides: str) -> dict[str, str]:
    env = {key: value for key, value in os.environ.items() if not key.startswith("PYTEST_XDIST_")}
    env.pop(ENV_HELD, None)
    env.pop(ENV_TIMEOUT, None)
    env[ENV_MIN_AVAILABLE_MEMORY] = "0"
    entries = [str(plugin_dir), str(REPO_ROOT / "tests"), str(REPO_ROOT)]
    existing = env.get("PYTHONPATH")
    if existing:
        entries.append(existing)
    env["PYTHONPATH"] = os.pathsep.join(entries)
    env["PROBE_LOG"] = str(log_path)
    env.update(overrides)
    return env


def _read_events(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    events: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            events.append(json.loads(line))
    return events


def _wait_for_file(path: Path, proc: subprocess.Popen[str] | None = None) -> None:
    while True:
        if path.is_file():
            return
        if proc is not None and proc.poll() is not None:
            out, err = proc.communicate()
            raise AssertionError(
                f"파일이 생성되지 않았습니다: {path} (종료 코드 {proc.returncode})\n{out}{err}"
            )
        time.sleep(0.05)


def _wait_for_event(
    path: Path, event_name: str, proc: subprocess.Popen[str] | None = None
) -> dict[str, Any]:
    while True:
        for event in _read_events(path):
            if event.get("event") == event_name:
                return event
        if proc is not None and proc.poll() is not None:
            out, err = proc.communicate()
            raise AssertionError(
                f"{event_name} 이벤트가 기록되지 않았습니다: {path} "
                f"(종료 코드 {proc.returncode})\n{out}{err}"
            )
        time.sleep(0.05)


def _stop_process(proc: subprocess.Popen[str]) -> None:
    if proc.poll() is None:
        proc.kill()
        proc.wait()


def test_acquire_for_pytest_locks_git_common_dir_and_sets_child_env(tmp_path, monkeypatch):
    module = _load_slot_module()
    repo = _make_git_repo(tmp_path)
    suite = _write_probe_suite(repo / "tests", count=100)
    monkeypatch.chdir(repo)
    monkeypatch.delenv(ENV_HELD, raising=False)
    monkeypatch.delenv("PYTEST_XDIST_WORKER", raising=False)
    monkeypatch.delenv(ENV_TIMEOUT, raising=False)
    monkeypatch.setenv(ENV_MIN_AVAILABLE_MEMORY, "0")

    handle = module.acquire_for_pytest(_Config([str(suite)]))
    assert handle is not None
    try:
        common_dir = module.git_common_dir()
        assert common_dir == (repo / ".git").resolve()
        assert (common_dir / module.LOCK_FILENAME).is_file()
        assert os.environ.get(ENV_HELD) == "1"
        info = (common_dir / module.INFO_FILENAME).read_text(encoding="utf-8")
        assert info.startswith(f"pid={os.getpid()} ")
        assert "path=" in info
        assert "started=" in info
    finally:
        handle.release()
    assert ENV_HELD not in os.environ


def test_second_holder_waits_then_times_out_with_holder_details(tmp_path):
    module = _load_slot_module()
    repo = _make_git_repo(tmp_path)
    runtime = (repo / ".git").resolve()
    stream = io.StringIO()

    first = module.acquire_slot(runtime, timeout=5.0, holder_path=str(repo), stream=stream)
    assert first is not None
    try:
        started = time.monotonic()
        with pytest.raises(module.FullSuiteSlotTimeout) as excinfo:
            module.acquire_slot(runtime, timeout=0.5, holder_path=str(repo), stream=stream)
        elapsed = time.monotonic() - started
        message = str(excinfo.value)
        assert elapsed >= 0.3
        assert f"pid={os.getpid()}" in message
        assert "path=" in message
        assert "started=" in message
        waiting = stream.getvalue()
        assert "기다립니다" in waiting
        assert f"pid={os.getpid()}" in waiting
    finally:
        first.release()

    second = module.acquire_slot(runtime, timeout=1.0, holder_path=str(repo), stream=stream)
    assert second is not None
    second.release()


def test_slot_skips_workers_collect_only_and_small_runs(tmp_path, monkeypatch):
    module = _load_slot_module()
    repo = _make_git_repo(tmp_path)
    suite = _write_probe_suite(repo / "tests", count=100)
    small = _write_probe_suite(repo / "small", count=3)
    monkeypatch.chdir(repo)
    monkeypatch.delenv(ENV_HELD, raising=False)
    monkeypatch.delenv("PYTEST_XDIST_WORKER", raising=False)
    monkeypatch.delenv(ENV_TIMEOUT, raising=False)

    worker_config = _Config([str(suite)])
    worker_config.workerinput = {"workerid": "gw0"}
    assert module.acquire_for_pytest(worker_config) is None

    monkeypatch.setenv("PYTEST_XDIST_WORKER", "gw0")
    assert module.acquire_for_pytest(_Config([str(suite)])) is None
    monkeypatch.delenv("PYTEST_XDIST_WORKER")

    assert module.acquire_for_pytest(_Config([str(suite)], collectonly=True)) is None
    assert module.acquire_for_pytest(_Config([str(small)])) is None
    assert module.count_target_test_files([str(small)]) < 100
    assert module.count_target_test_files([str(suite)]) >= 100

    handle = module.acquire_for_pytest(_Config([str(suite)]))
    assert handle is not None
    handle.release()


def test_windows_lock_and_unlock_use_same_offset(tmp_path, monkeypatch):
    module = _load_slot_module()
    events: list[tuple[str, int]] = []
    locked: dict[int, int] = {}
    fake = types.ModuleType("msvcrt")
    fake.LK_NBLCK = 2  # type: ignore[attr-defined]
    fake.LK_UNLCK = 0  # type: ignore[attr-defined]

    def locking(fd: int, mode: int, nbytes: int) -> None:
        position = os.lseek(fd, 0, os.SEEK_CUR)
        if mode == fake.LK_UNLCK:
            events.append(("unlock", position))
            if locked.get(fd) != position:
                raise PermissionError(13, "Permission denied")
            locked.pop(fd)
            return
        events.append(("lock", position))
        if position in locked.values():
            raise OSError(36, "Resource deadlock avoided")
        locked[fd] = position

    fake.locking = locking  # type: ignore[attr-defined]
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setitem(sys.modules, "msvcrt", fake)

    handle = module.acquire_slot(tmp_path / "runtime", timeout=1.0, holder_path=str(tmp_path))
    assert handle is not None
    handle.release()
    assert events == [("lock", 0), ("unlock", 0)]
    assert locked == {}


def test_two_full_suite_runs_do_not_overlap(tmp_path):
    repo = _make_git_repo(tmp_path)
    _write_probe_plugin(tmp_path)
    suite = _write_probe_suite(repo / "tests", count=100, sleep_seconds=1.5)
    ready_one = tmp_path / "ready_one"
    ready_two = tmp_path / "ready_two"
    go = tmp_path / "go"
    log_one = tmp_path / "events_one.jsonl"
    log_two = tmp_path / "events_two.jsonl"
    env_one = _pytest_env(tmp_path, log_one, PROBE_READY=str(ready_one), PROBE_GO=str(go))
    env_two = _pytest_env(tmp_path, log_two, PROBE_READY=str(ready_two), PROBE_GO=str(go))
    cmd = _pytest_cmd(suite)

    proc_one = subprocess.Popen(  # noqa: S603 - 고정 pytest 인자 목록입니다
        cmd,
        cwd=str(repo),
        env=env_one,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    proc_two: subprocess.Popen[str] | None = None
    try:
        proc_two = subprocess.Popen(  # noqa: S603 - 고정 pytest 인자 목록입니다
            cmd,
            cwd=str(repo),
            env=env_two,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        _wait_for_file(ready_one, proc_one)
        _wait_for_file(ready_two, proc_two)
        go.write_text("go\n", encoding="utf-8")
        out_one, err_one = proc_one.communicate()
        out_two, err_two = proc_two.communicate()
    finally:
        _stop_process(proc_one)
        if proc_two is not None:
            _stop_process(proc_two)

    assert proc_one.returncode == 0, out_one + err_one
    assert proc_two.returncode == 0, out_two + err_two
    events_one = _read_events(log_one)
    events_two = _read_events(log_two)
    starts_one = [e for e in events_one if e.get("event") == "start"]
    starts_two = [e for e in events_two if e.get("event") == "start"]
    assert starts_one
    assert starts_one[0].get("held") == "1"
    assert starts_two
    assert starts_two[0].get("held") == "1"

    def interval(events: list[dict[str, Any]]) -> tuple[float, float]:
        start = min(e["t"] for e in events if e.get("event") == "start")
        finish = max(e["t"] for e in events if e.get("event") == "finish")
        return float(start), float(finish)

    intervals = sorted([interval(events_one), interval(events_two)])
    assert intervals[0][1] <= intervals[1][0] + 0.05


def test_killed_lock_holder_does_not_block_next_run(tmp_path):
    repo = _make_git_repo(tmp_path)
    _write_probe_plugin(tmp_path)
    slow_suite = _write_probe_suite(repo / "slow", count=100, sleep_seconds=30.0)
    fast_suite = _write_probe_suite(repo / "fast", count=100)
    slow_log = tmp_path / "slow_events.jsonl"
    slow_env = _pytest_env(tmp_path, slow_log)
    proc = subprocess.Popen(  # noqa: S603 - 고정 pytest 인자 목록입니다
        _pytest_cmd(slow_suite),
        cwd=str(repo),
        env=slow_env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        start_event = _wait_for_event(slow_log, "start", proc)
        assert start_event.get("held") == "1"
        proc.kill()
        proc.wait()
    finally:
        _stop_process(proc)

    lock_path = repo / ".git" / "full_suite_slot.lock"
    assert lock_path.is_file()

    fast_log = tmp_path / "fast_events.jsonl"
    fast_env = _pytest_env(tmp_path, fast_log, **{ENV_TIMEOUT: "5"})
    result = subprocess.run(  # noqa: S603 - 고정 pytest 인자 목록입니다
        _pytest_cmd(fast_suite),
        cwd=str(repo),
        env=fast_env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    fast_events = _read_events(fast_log)
    assert fast_events
    assert fast_events[0].get("held") == "1"


def test_lock_timeout_exits_nonzero_and_prints_holder(tmp_path):
    repo = _make_git_repo(tmp_path)
    _write_probe_plugin(tmp_path)
    slow_suite = _write_probe_suite(repo / "slow", count=100, sleep_seconds=30.0)
    fast_suite = _write_probe_suite(repo / "fast", count=100)
    slow_log = tmp_path / "slow_events.jsonl"
    slow_env = _pytest_env(tmp_path, slow_log)
    holder = subprocess.Popen(  # noqa: S603 - 고정 pytest 인자 목록입니다
        _pytest_cmd(slow_suite),
        cwd=str(repo),
        env=slow_env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        start_event = _wait_for_event(slow_log, "start", holder)
        assert start_event.get("held") == "1"
        holder_pid = start_event["pid"]

        fast_log = tmp_path / "fast_events.jsonl"
        fast_env = _pytest_env(tmp_path, fast_log, **{ENV_TIMEOUT: "1"})
        result = subprocess.run(  # noqa: S603 - 고정 pytest 인자 목록입니다
            _pytest_cmd(fast_suite),
            cwd=str(repo),
            env=fast_env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode != 0, result.stdout + result.stderr
        combined = result.stdout + result.stderr
        assert "[full_suite_slot]" in combined
        assert f"pid={holder_pid}" in combined
        assert _read_events(fast_log) == []
    finally:
        _stop_process(holder)


def test_small_and_collect_only_runs_do_not_wait_for_slot(tmp_path):
    repo = _make_git_repo(tmp_path)
    _write_probe_plugin(tmp_path)
    slow_suite = _write_probe_suite(repo / "slow", count=100, sleep_seconds=30.0)
    small_suite = _write_probe_suite(repo / "small", count=3)
    collect_suite = _write_probe_suite(repo / "collect", count=100)
    slow_log = tmp_path / "slow_events.jsonl"
    slow_env = _pytest_env(tmp_path, slow_log)
    holder = subprocess.Popen(  # noqa: S603 - 고정 pytest 인자 목록입니다
        _pytest_cmd(slow_suite),
        cwd=str(repo),
        env=slow_env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        start_event = _wait_for_event(slow_log, "start", holder)
        assert start_event.get("held") == "1"

        small_log = tmp_path / "small_events.jsonl"
        small_env = _pytest_env(tmp_path, small_log, **{ENV_TIMEOUT: "1"})
        small_result = subprocess.run(  # noqa: S603 - 고정 pytest 인자 목록입니다
            _pytest_cmd(small_suite),
            cwd=str(repo),
            env=small_env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert small_result.returncode == 0, small_result.stdout + small_result.stderr
        assert holder.poll() is None, "소수 파일 실행이 슬롯 점유자가 끝날 때까지 기다렸습니다"
        small_events = _read_events(small_log)
        assert small_events
        assert small_events[0].get("held") is None

        collect_log = tmp_path / "collect_events.jsonl"
        collect_env = _pytest_env(tmp_path, collect_log, **{ENV_TIMEOUT: "1"})
        collect_result = subprocess.run(  # noqa: S603 - 고정 pytest 인자 목록입니다
            _pytest_cmd(collect_suite, "--collect-only"),
            cwd=str(repo),
            env=collect_env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert collect_result.returncode == 0, collect_result.stdout + collect_result.stderr
        collect_events = _read_events(collect_log)
        if collect_events:
            assert collect_events[0].get("held") is None
    finally:
        _stop_process(holder)


def test_child_pytest_of_locked_run_does_not_wait(tmp_path):
    repo = _make_git_repo(tmp_path)
    _write_probe_plugin(tmp_path)
    nested_suite = _write_probe_suite(repo / "nested", count=100)
    outer_suite = _write_probe_suite(repo / "outer", count=100)
    nested_log = tmp_path / "nested_events.jsonl"
    outer_log = tmp_path / "outer_events.jsonl"
    outer_suite.joinpath("test_nested_child.py").write_text(
        "import os\n"
        "import subprocess\n"
        "import sys\n"
        "\n"
        "\n"
        "def test_spawns_nested_full_suite():\n"
        "    env = dict(os.environ)\n"
        f"    env['PROBE_LOG'] = {str(nested_log)!r}\n"
        "    cmd = [\n"
        "        sys.executable,\n"
        "        '-m',\n"
        "        'pytest',\n"
        f"        {str(nested_suite)!r},\n"
        "        '-q',\n"
        "        '-n',\n"
        "        '0',\n"
        "        '-c',\n"
        f"        {str(REPO_ROOT / 'pyproject.toml')!r},\n"
        "        '-p',\n"
        "        'conftest',\n"
        "        '-p',\n"
        "        'slot_probe_plugin',\n"
        "        '-p',\n"
        "        'no:cacheprovider',\n"
        "    ]\n"
        "    result = subprocess.run(\n"
        "        cmd,\n"
        f"        cwd={str(repo)!r},\n"
        "        env=env,\n"
        "        capture_output=True,\n"
        "        text=True,\n"
        "    )\n"
        "    assert result.returncode == 0, result.stdout + result.stderr\n",
        encoding="utf-8",
    )
    outer_env = _pytest_env(tmp_path, outer_log, **{ENV_TIMEOUT: "3"})
    result = subprocess.run(  # noqa: S603 - 고정 pytest 인자 목록입니다
        _pytest_cmd(outer_suite),
        cwd=str(repo),
        env=outer_env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    outer_events = _read_events(outer_log)
    nested_events = _read_events(nested_log)
    assert outer_events
    assert outer_events[0].get("held") == "1"
    nested_starts = [e for e in nested_events if e.get("event") == "start"]
    assert nested_starts
    assert nested_starts[0].get("held") == "1"


def test_lower_priority_nices_only_outside_windows_and_ci(monkeypatch):
    module = _load_slot_module()
    assert hasattr(module, "lower_priority"), "우선순위 낮추기 함수가 없습니다"
    calls: list[int] = []
    for env_name in ("CI", "GITHUB_ACTIONS", "GITLAB_CI", "BUILDKITE"):
        monkeypatch.delenv(env_name, raising=False)
    monkeypatch.setattr(module.sys, "platform", "darwin")
    monkeypatch.setattr(
        module.os,
        "nice",
        lambda increment: calls.append(increment) or 10 + increment,
        raising=False,
    )

    assert module.lower_priority() == 20
    assert calls
    assert calls[0] > 0

    monkeypatch.setattr(module.sys, "platform", "win32")
    assert module.lower_priority() is None
    assert len(calls) == 1

    monkeypatch.setattr(module.sys, "platform", "darwin")
    monkeypatch.setenv("CI", "true")
    assert module.lower_priority() is None
    assert len(calls) == 1


def test_memory_headroom_insufficient_prints_reason_and_times_out(monkeypatch):
    module = _load_slot_module()
    assert hasattr(module, "wait_for_memory_headroom"), "메모리 여유 대기 함수가 없습니다"
    assert hasattr(module, "ENV_MIN_AVAILABLE_MEMORY"), "메모리 기준 환경변수가 없습니다"
    for env_name in ("CI", "GITHUB_ACTIONS", "GITLAB_CI", "BUILDKITE"):
        monkeypatch.delenv(env_name, raising=False)
    monkeypatch.setattr(module.sys, "platform", "darwin")
    monkeypatch.setenv(module.ENV_MIN_AVAILABLE_MEMORY, "1073741824")
    monkeypatch.setattr(module, "available_memory_bytes", lambda: 123456)
    stream = io.StringIO()

    started = time.monotonic()
    with pytest.raises(module.FullSuiteSlotTimeout) as excinfo:
        module.wait_for_memory_headroom(timeout=0.4, stream=stream, poll_interval=0.05)
    elapsed = time.monotonic() - started
    assert elapsed >= 0.3
    assert "메모리 여유가 부족" in stream.getvalue()
    assert "123456" in stream.getvalue()
    assert "123456" in str(excinfo.value)


def test_memory_headroom_sufficient_and_windows_ci_skip(monkeypatch):
    module = _load_slot_module()
    assert hasattr(module, "available_memory_bytes"), "가용 메모리 조회 함수가 없습니다"
    for env_name in ("CI", "GITHUB_ACTIONS", "GITLAB_CI", "BUILDKITE"):
        monkeypatch.delenv(env_name, raising=False)
    monkeypatch.setattr(module.sys, "platform", "darwin")
    monkeypatch.setenv(module.ENV_MIN_AVAILABLE_MEMORY, "1073741824")
    monkeypatch.setattr(module, "available_memory_bytes", lambda: 10**12)
    stream = io.StringIO()
    module.wait_for_memory_headroom(timeout=0.2, stream=stream, poll_interval=0.01)
    assert stream.getvalue() == ""

    def _must_not_be_called() -> int:
        raise AssertionError("Windows 나 CI 에서 메모리 여유를 확인하면 안 됩니다")

    monkeypatch.setattr(module, "available_memory_bytes", _must_not_be_called)
    monkeypatch.setattr(module.sys, "platform", "win32")
    module.wait_for_memory_headroom(timeout=0.2, stream=stream, poll_interval=0.01)
    monkeypatch.setattr(module.sys, "platform", "darwin")
    monkeypatch.setenv("CI", "true")
    module.wait_for_memory_headroom(timeout=0.2, stream=stream, poll_interval=0.01)
