"""전량 시험 xdist 병렬 기본값 회귀 시험(2026-12-21).

정본 명령(uv run pytest tests/ -q -m 'not data_assets')은 문자열을 바꾸지 않고
conftest 의 xdist 기본값으로 병렬 실행한다. 단일 파일처럼 수집 대상이 적은
호출은 병렬을 켜지 않아 기동 비용을 물지 않는다.
"""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


def _load_repo_conftest():
    spec = importlib.util.spec_from_file_location(
        "repo_conftest_full_suite_parallel", REPO_ROOT / "tests" / "conftest.py"
    )
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _Option:
    def __init__(self, numprocesses=None, dist="loadfile"):
        self.numprocesses = numprocesses
        self.dist = dist
        self.tx = None


class _Invocation:
    def __init__(self):
        self.args: list[str] = []


class _Config:
    def __init__(self, *, numprocesses=None, dist="loadfile", args=None):
        self.option = _Option(numprocesses=numprocesses, dist=dist)
        self.args = list(args or [])
        self.invocation_params = _Invocation()


def test_default_full_suite_enables_xdist_parallel(monkeypatch):
    monkeypatch.delenv("PYTEST_XDIST_WORKERS", raising=False)
    conftest = _load_repo_conftest()
    config = _Config(args=["tests"])
    expected_workers = min(os.cpu_count() or 1, 4)
    try:
        conftest.pytest_configure(config)
        assert isinstance(config.option.numprocesses, int)
        assert config.option.numprocesses > 0
        assert config.option.numprocesses == expected_workers
        assert config.option.numprocesses <= 4
        assert config.option.tx == ["popen"] * config.option.numprocesses
        assert config.option.dist == "loadfile"
    finally:
        conftest.pytest_unconfigure(config)


def test_worker_cap_can_be_adjusted_by_environment(monkeypatch):
    monkeypatch.setenv("PYTEST_XDIST_WORKERS", "2")
    conftest = _load_repo_conftest()
    config = _Config(args=["tests"])
    try:
        conftest.pytest_configure(config)
        assert config.option.numprocesses == min(os.cpu_count() or 1, 2)
        assert config.option.tx == ["popen"] * config.option.numprocesses
        assert config.option.dist == "loadfile"
    finally:
        conftest.pytest_unconfigure(config)


def test_single_file_execution_skips_parallel():
    conftest = _load_repo_conftest()
    config = _Config(args=["tests/test_full_suite_parallel_20261221.py"])
    try:
        conftest.pytest_configure(config)
        assert config.option.numprocesses in (None, 0)
        assert not config.option.tx
    finally:
        conftest.pytest_unconfigure(config)


def test_explicit_zero_workers_stays_serial():
    conftest = _load_repo_conftest()
    config = _Config(numprocesses=0, args=["tests"])
    try:
        conftest.pytest_configure(config)
        assert config.option.numprocesses == 0
        assert not config.option.tx
    finally:
        conftest.pytest_unconfigure(config)


def test_explicit_worker_count_keeps_loadfile():
    conftest = _load_repo_conftest()
    config = _Config(numprocesses=2, dist="loadgroup", args=["tests"])
    try:
        conftest.pytest_configure(config)
        assert config.option.numprocesses == 2
        assert config.option.dist == "loadfile"
    finally:
        conftest.pytest_unconfigure(config)


def test_default_parallel_actually_runs_workers(tmp_path: Path):
    probe_dir = tmp_path / "probe"
    probe_dir.mkdir()
    for index in range(4):
        (probe_dir / f"test_probe_{index}.py").write_text(
            "import os\n"
            "from pathlib import Path\n\n"
            f"def test_probe_{index}():\n"
            "    Path(os.environ['XDIST_WORKER_PROBE_DIR'], "
            f"'probe_{index}.log').write_text(\n"
            "        os.environ.get('PYTEST_XDIST_WORKER', 'main') + '\\n', encoding='utf-8'\n"
            "    )\n",
            encoding="utf-8",
        )
    worker_dir = tmp_path / "workers"
    worker_dir.mkdir()
    pythonpath_entries = [str(REPO_ROOT / "tests"), str(REPO_ROOT)]
    existing_pythonpath = os.environ.get("PYTHONPATH")
    if existing_pythonpath:
        pythonpath_entries.append(existing_pythonpath)
    env = {key: value for key, value in os.environ.items() if not key.startswith("PYTEST_XDIST_")}
    env.update(
        {
            "XDIST_WORKER_PROBE_DIR": str(worker_dir),
            "PYTEST_XDIST_WORKERS": "2",
            "PYTHONPATH": os.pathsep.join(pythonpath_entries),
        }
    )
    proc = subprocess.run(  # noqa: S603 - 고정 pytest 인자 목록입니다
        [
            sys.executable,
            "-m",
            "pytest",
            str(probe_dir),
            "-q",
            "-c",
            str(REPO_ROOT / "pyproject.toml"),
            "-p",
            "conftest",
            "-p",
            "no:cacheprovider",
        ],
        cwd=str(probe_dir),
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    workers = []
    for path in sorted(worker_dir.glob("probe_*.log")):
        value = path.read_text(encoding="utf-8").strip()
        if value:
            workers.append(value)
    assert len(workers) == 4
    assert any(worker != "main" for worker in workers)
    assert len(set(workers)) == 2
