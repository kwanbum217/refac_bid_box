"""React SPA dist 빌드 경쟁 회귀 시험(2026-12-25).

새 심볼은 시험 함수 안에서 읽어 기준 코드에서 수집 오류가 아니라 단언 실패로
떨어지게 합니다. e2e conftest 는 무거운 앱 모듈을 함께 불러오므로 conftest
원문에서 dist 빌드 도우미 정의만 AST 로 실행해 시험합니다.
"""

from __future__ import annotations

import ast
import contextlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
CONFTEST_PATH = REPO_ROOT / "tests" / "e2e" / "conftest.py"

_DIST_HELPER_NAMES = frozenset(
    {
        "DEFAULT_REACT_DIST_BUILD_TIMEOUT_SECONDS",
        "REACT_DIST_BUILD_TIMEOUT_ENV_VAR",
        "_DIST_BUILD_LOCK_POLL_SECONDS",
        "_DIST_BUILD_OUTPUT_TAIL_CHARS",
        "ReactDistBuildError",
        "ReactDistBuildTimeout",
        "_resolve_react_dist_build_timeout",
        "_tail_build_output",
        "_react_dist_build_lock",
        "_publish_react_dist",
        "ensure_react_dist",
    }
)

_FAKE_NPM_SOURCE = """\
import os
import sys
import time
from pathlib import Path

args = sys.argv[1:]
counter = Path(os.environ["FAKE_NPM_COUNTER"])
with counter.open("a", encoding="utf-8") as handle:
    handle.write(f"{os.getpid()}\\n")
    handle.flush()

# 실제 npm 은 '--' 이전의 모르는 옵션을 "Unknown cli flag" 로 거부하고,
# '--' 이후만 빌드 도구(vite) 인자로 넘긴다. 가짜 npm 도 같은 규칙을 따른다.
if "--" in args:
    npm_args, build_args = args[: args.index("--")], args[args.index("--") + 1 :]
else:
    npm_args, build_args = args, []

index = 0
while index < len(npm_args):
    argument = npm_args[index]
    if argument == "--prefix":
        index += 2
        continue
    if argument == "run":
        index += 1
        continue
    if argument.startswith("-"):
        sys.stderr.write(f"npm error Unknown cli flag: {argument}\\n")
        sys.exit(1)
    index += 1

out_dir = None
if "--outDir" in build_args:
    out_dir = Path(build_args[build_args.index("--outDir") + 1])
else:
    out_dir = Path.cwd() / "dist"
out_dir.mkdir(parents=True, exist_ok=True)
(out_dir / "index.html").write_text("<html>partial</html>", encoding="utf-8")

delay = float(os.environ.get("FAKE_NPM_DELAY", "0"))
if delay > 0:
    time.sleep(delay)

exit_code = int(os.environ.get("FAKE_NPM_EXIT", "0"))
if exit_code:
    sys.stderr.write("fake npm failure tail\\n")
    sys.exit(exit_code)

(out_dir / "index.html").write_text("<html>final</html>", encoding="utf-8")
"""


def _load_dist_helpers() -> dict[str, Any]:
    assert CONFTEST_PATH.is_file(), f"tests/e2e/conftest.py 가 없습니다: {CONFTEST_PATH}"
    tree = ast.parse(CONFTEST_PATH.read_text(encoding="utf-8"))
    selected: list[ast.stmt] = []
    found: set[str] = set()
    for node in tree.body:
        name: str | None = None
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            name = node.name
        elif isinstance(node, ast.Assign) and len(node.targets) == 1:
            target = node.targets[0]
            if isinstance(target, ast.Name):
                name = target.id
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            name = node.target.id
        if name is not None and name in _DIST_HELPER_NAMES:
            selected.append(node)
            found.add(name)

    namespace: dict[str, Any] = {
        "__builtins__": __builtins__,
        "Path": Path,
        "os": os,
        "sys": sys,
        "time": time,
        "shutil": shutil,
        "subprocess": subprocess,
        "tempfile": tempfile,
        "contextlib": contextlib,
        "pytest": pytest,
    }
    future_import = ast.parse("from __future__ import annotations").body[0]
    module = ast.Module(body=[future_import, *selected], type_ignores=[])
    ast.fix_missing_locations(module)
    exec(compile(module, str(CONFTEST_PATH), "exec"), namespace)  # noqa: S102
    namespace["__found__"] = found
    return namespace


def _require(namespace: dict[str, Any], name: str) -> Any:
    assert name in namespace, f"tests/e2e/conftest.py 에 {name} 이 없습니다"
    return namespace[name]


def _write_worker_driver(directory: Path) -> Path:
    driver = directory / "dist_build_worker.py"
    driver.write_text(
        "import sys\n"
        f"sys.path.insert(0, {str(REPO_ROOT / 'tests')!r})\n"
        "import test_e2e_dist_build_race_20261225 as race\n"
        "race._child_main(sys.argv[1:])\n",
        encoding="utf-8",
    )
    return driver


def _child_main(argv: list[str]) -> None:
    mode = argv[0]
    frontend_dir = Path(argv[1])
    namespace = _load_dist_helpers()
    if mode == "build":
        ensure = _require(namespace, "ensure_react_dist")
        ensure(frontend_dir, npm_bin=argv[2], timeout_seconds=float(argv[3]))
        return
    lock_factory = _require(namespace, "_react_dist_build_lock")
    lock_path = frontend_dir / ".cache" / "react_dist_build.lock"
    ready_path = Path(argv[2])
    if mode == "hold":
        with lock_factory(lock_path, 10.0):
            ready_path.write_text(str(os.getpid()), encoding="utf-8")
            time.sleep(float(argv[3]))
        return
    if mode == "crash-lock":
        with lock_factory(lock_path, 10.0):
            ready_path.write_text(str(os.getpid()), encoding="utf-8")
            os._exit(3)
    raise AssertionError(f"알 수 없는 모드입니다: {mode}")


def _make_fake_npm(directory: Path) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    script = directory / "fake_npm.py"
    script.write_text(_FAKE_NPM_SOURCE, encoding="utf-8")
    if os.name == "nt":
        wrapper = directory / "fake_npm.cmd"
        wrapper.write_text(f'@echo off\r\n"{sys.executable}" "{script}" %*\r\n', encoding="utf-8")
        return wrapper
    wrapper = directory / "fake_npm"
    wrapper.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n', encoding="utf-8")
    wrapper.chmod(0o755)
    return wrapper


def _wait_for_file(path: Path, *, timeout: float = 30.0) -> None:
    deadline = time.monotonic() + timeout
    while not path.is_file():
        if time.monotonic() >= deadline:
            raise AssertionError(f"준비 파일을 기다리다 제한 시간을 넘겼습니다: {path}")
        time.sleep(0.05)


def _spawn_build(
    driver: Path, frontend_dir: Path, npm_bin: Path, env: dict[str, str], *, timeout: str
) -> subprocess.Popen[str]:
    return subprocess.Popen(  # noqa: S603 - 고정 인자 목록으로 시험용 빌드만 실행합니다
        [sys.executable, str(driver), "build", str(frontend_dir), str(npm_bin), timeout],
        cwd=str(REPO_ROOT),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


def _terminate(process: subprocess.Popen[str]) -> None:
    process.terminate()
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=10)


def test_conftest_exposes_ensure_react_dist() -> None:
    namespace = _load_dist_helpers()
    assert "ensure_react_dist" in namespace


def test_fake_npm_unknown_option_before_double_dash_is_rejected(tmp_path: Path) -> None:
    frontend_dir = tmp_path / "frontend"
    frontend_dir.mkdir()
    staging_dir = tmp_path / "staging"
    npm_bin = _make_fake_npm(tmp_path / "bin")
    counter = tmp_path / "build_count.txt"
    env = os.environ.copy()
    env["FAKE_NPM_COUNTER"] = str(counter)
    env["FAKE_NPM_DELAY"] = "0"
    env["FAKE_NPM_EXIT"] = "0"

    # 고치기 전 명령: '--' 없이 --outDir 가 npm 옵션으로 보여 실제 npm 처럼 실패해야 한다.
    rejected = subprocess.run(  # noqa: S603 - 고정 인자 목록으로 가짜 npm 동작을 검증합니다
        [
            str(npm_bin),
            "run",
            "build",
            "--prefix",
            str(frontend_dir),
            "--outDir",
            str(staging_dir),
        ],
        env=env,
        capture_output=True,
        text=True,
    )
    assert rejected.returncode != 0, rejected.stderr
    assert "Unknown cli flag: --outDir" in rejected.stderr

    # '--' 구분자를 넣으면 빌드 도구 인자로 전달되어 성공해야 한다.
    accepted = subprocess.run(  # noqa: S603 - 고정 인자 목록으로 가짜 npm 동작을 검증합니다
        [
            str(npm_bin),
            "run",
            "build",
            "--prefix",
            str(frontend_dir),
            "--",
            "--outDir",
            str(staging_dir),
            "--emptyOutDir",
        ],
        env=env,
        capture_output=True,
        text=True,
    )
    assert accepted.returncode == 0, accepted.stderr
    assert (staging_dir / "index.html").read_text(encoding="utf-8") == "<html>final</html>"


def test_ensure_react_dist_uses_double_dash_before_build_options(tmp_path: Path) -> None:
    namespace = _load_dist_helpers()
    ensure = _require(namespace, "ensure_react_dist")
    frontend_dir = tmp_path / "frontend"
    (frontend_dir / "node_modules").mkdir(parents=True)
    npm_bin = _make_fake_npm(tmp_path / "bin")
    counter = tmp_path / "build_count.txt"
    saved = {
        key: os.environ.get(key)
        for key in (
            "FAKE_NPM_COUNTER",
            "FAKE_NPM_DELAY",
            "FAKE_NPM_EXIT",
        )
    }
    os.environ["FAKE_NPM_COUNTER"] = str(counter)
    os.environ["FAKE_NPM_DELAY"] = "0"
    os.environ["FAKE_NPM_EXIT"] = "0"
    try:
        dist_dir = ensure(frontend_dir, npm_bin=str(npm_bin), timeout_seconds=30)
    finally:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
    assert dist_dir == frontend_dir / "dist"
    assert (dist_dir / "index.html").read_text(encoding="utf-8") == "<html>final</html>"
    assert len(counter.read_text(encoding="utf-8").splitlines()) == 1


def test_parallel_first_build_runs_once_five_rounds(tmp_path: Path) -> None:
    namespace = _load_dist_helpers()
    _require(namespace, "ensure_react_dist")
    driver = _write_worker_driver(tmp_path)
    npm_bin = _make_fake_npm(tmp_path / "bin")

    for round_index in range(5):
        round_dir = tmp_path / f"round-{round_index}"
        frontend_dir = round_dir / "frontend"
        (frontend_dir / "node_modules").mkdir(parents=True)
        counter = round_dir / "build_count.txt"
        env = os.environ.copy()
        env["FAKE_NPM_COUNTER"] = str(counter)
        env["FAKE_NPM_DELAY"] = "0.6"
        env["FAKE_NPM_EXIT"] = "0"

        processes = [
            _spawn_build(driver, frontend_dir, npm_bin, env, timeout="60") for _ in range(4)
        ]
        for process in processes:
            stdout, stderr = process.communicate(timeout=90)
            assert process.returncode == 0, (
                f"라운드 {round_index} 병렬 빌드 실패: {stdout}\n{stderr}"
            )

        dist_index = frontend_dir / "dist" / "index.html"
        assert dist_index.is_file(), f"라운드 {round_index}: dist/index.html 이 없습니다"
        assert dist_index.read_text(encoding="utf-8") == "<html>final</html>"
        builds = counter.read_text(encoding="utf-8").splitlines()
        assert len(builds) == 1, f"라운드 {round_index}: 빌드가 {len(builds)}회 실행됐습니다"


def test_existing_dist_is_reused_without_build(tmp_path: Path) -> None:
    namespace = _load_dist_helpers()
    ensure = _require(namespace, "ensure_react_dist")
    frontend_dir = tmp_path / "frontend"
    (frontend_dir / "node_modules").mkdir(parents=True)
    dist_dir = frontend_dir / "dist"
    dist_dir.mkdir()
    (dist_dir / "index.html").write_text("<html>existing</html>", encoding="utf-8")
    counter = tmp_path / "build_count.txt"
    npm_bin = _make_fake_npm(tmp_path / "bin")
    os.environ["FAKE_NPM_COUNTER"] = str(counter)
    try:
        result = ensure(frontend_dir, npm_bin=str(npm_bin), timeout_seconds=30)
    finally:
        os.environ.pop("FAKE_NPM_COUNTER", None)
    assert result == dist_dir
    assert not counter.exists(), "dist 가 이미 있는데 빌드가 실행됐습니다"


def test_missing_env_raises_react_dist_build_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    namespace = _load_dist_helpers()
    ensure = _require(namespace, "ensure_react_dist")
    error_type = _require(namespace, "ReactDistBuildError")

    with_npm_missing = tmp_path / "no-npm"
    (with_npm_missing / "node_modules").mkdir(parents=True)
    monkeypatch.setattr(shutil, "which", lambda name: None)
    with pytest.raises(error_type) as npm_missing:
        ensure(with_npm_missing)
    assert "npm 이 없어" in str(npm_missing.value)

    no_modules = tmp_path / "no-modules"
    no_modules.mkdir()
    npm_bin = _make_fake_npm(tmp_path / "bin")
    monkeypatch.setattr(shutil, "which", lambda name: str(npm_bin))
    with pytest.raises(error_type) as modules_missing:
        ensure(no_modules, npm_bin=str(npm_bin), timeout_seconds=30)
    assert "frontend/node_modules 가 없어" in str(modules_missing.value)


def test_build_failure_raises_with_output_tail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    namespace = _load_dist_helpers()
    ensure = _require(namespace, "ensure_react_dist")
    error_type = _require(namespace, "ReactDistBuildError")
    frontend_dir = tmp_path / "frontend"
    (frontend_dir / "node_modules").mkdir(parents=True)
    npm_bin = _make_fake_npm(tmp_path / "bin")
    monkeypatch.setenv("FAKE_NPM_COUNTER", str(tmp_path / "build_count.txt"))
    monkeypatch.setenv("FAKE_NPM_EXIT", "2")

    with pytest.raises(error_type) as excinfo:
        ensure(frontend_dir, npm_bin=str(npm_bin), timeout_seconds=30)

    message = str(excinfo.value)
    assert "종료 코드 2" in message
    assert "fake npm failure tail" in message
    assert not (frontend_dir / "dist" / "index.html").exists()
    leftovers = list((frontend_dir / ".cache").glob("react-dist-build-*"))
    assert leftovers == [], f"임시 빌드 폴더가 남았습니다: {leftovers}"


def test_lock_timeout_reports_reason(tmp_path: Path) -> None:
    namespace = _load_dist_helpers()
    ensure = _require(namespace, "ensure_react_dist")
    timeout_type = _require(namespace, "ReactDistBuildTimeout")
    frontend_dir = tmp_path / "frontend"
    (frontend_dir / "node_modules").mkdir(parents=True)
    npm_bin = _make_fake_npm(tmp_path / "bin")
    driver = _write_worker_driver(tmp_path)
    ready = tmp_path / "ready"
    holder = subprocess.Popen(  # noqa: S603 - 고정 인자 목록으로 시험용 빌드만 실행합니다
        [sys.executable, str(driver), "hold", str(frontend_dir), str(ready), "30"],
        cwd=str(REPO_ROOT),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        _wait_for_file(ready)
        started = time.monotonic()
        with pytest.raises(timeout_type) as excinfo:
            ensure(frontend_dir, npm_bin=str(npm_bin), timeout_seconds=0.25)
        elapsed = time.monotonic() - started
    finally:
        _terminate(holder)

    message = str(excinfo.value)
    assert "React SPA dist 빌드 잠금" in message
    assert "0.5" in message
    assert "react_dist_build.lock" in message
    assert elapsed >= 0.4
    assert not (frontend_dir / "dist").exists()


def test_dead_builder_releases_lock_and_next_run_rebuilds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    namespace = _load_dist_helpers()
    ensure = _require(namespace, "ensure_react_dist")
    frontend_dir = tmp_path / "frontend"
    (frontend_dir / "node_modules").mkdir(parents=True)
    npm_bin = _make_fake_npm(tmp_path / "bin")
    driver = _write_worker_driver(tmp_path)
    ready = tmp_path / "ready-crash"
    crashed = subprocess.run(  # noqa: S603 - 고정 인자 목록으로 시험용 빌드만 실행합니다
        [sys.executable, str(driver), "crash-lock", str(frontend_dir), str(ready)],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert crashed.returncode == 3, crashed.stderr

    stale = frontend_dir / ".cache" / "react-dist-build-stale"
    stale.mkdir(parents=True, exist_ok=True)
    (stale / "index.html").write_text("<html>partial</html>", encoding="utf-8")
    counter = tmp_path / "build_count.txt"
    monkeypatch.setenv("FAKE_NPM_COUNTER", str(counter))
    monkeypatch.setenv("FAKE_NPM_EXIT", "0")
    monkeypatch.delenv("FAKE_NPM_DELAY", raising=False)

    dist_dir = ensure(frontend_dir, npm_bin=str(npm_bin), timeout_seconds=10)
    assert (dist_dir / "index.html").read_text(encoding="utf-8") == "<html>final</html>"
    assert len(counter.read_text(encoding="utf-8").splitlines()) == 1


def test_build_timeout_stops_npm_and_cleans_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    namespace = _load_dist_helpers()
    ensure = _require(namespace, "ensure_react_dist")
    error_type = _require(namespace, "ReactDistBuildError")
    frontend_dir = tmp_path / "frontend"
    (frontend_dir / "node_modules").mkdir(parents=True)
    npm_bin = _make_fake_npm(tmp_path / "bin")
    monkeypatch.setenv("FAKE_NPM_COUNTER", str(tmp_path / "build_count.txt"))
    monkeypatch.setenv("FAKE_NPM_DELAY", "30")
    monkeypatch.setenv("FAKE_NPM_EXIT", "0")

    with pytest.raises(error_type, match="제한 시간"):
        ensure(frontend_dir, npm_bin=str(npm_bin), timeout_seconds=0.5)

    assert not (frontend_dir / "dist" / "index.html").exists()
    assert list((frontend_dir / ".cache").glob("react-dist-build-*")) == []


def test_build_timeout_decodes_partial_output_and_cleans_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """시간 초과 예외의 출력은 text=True 여도 bytes 로 옵니다.

    실제 프로세스가 제한 시간 안에 글을 냈는지는 장비 속도에 달려 있어 예외를
    직접 만들어 확인합니다.
    """
    namespace = _load_dist_helpers()
    ensure = _require(namespace, "ensure_react_dist")
    error_type = _require(namespace, "ReactDistBuildError")
    frontend_dir = tmp_path / "frontend"
    (frontend_dir / "node_modules").mkdir(parents=True)
    npm_bin = _make_fake_npm(tmp_path / "bin")

    def timed_out(argv: list[str], **kwargs: Any) -> None:
        raise subprocess.TimeoutExpired(
            argv, kwargs["timeout"], output="빌드 중 끝".encode() + b"\xff", stderr=None
        )

    monkeypatch.setattr(subprocess, "run", timed_out)
    with pytest.raises(error_type) as excinfo:
        ensure(frontend_dir, npm_bin=str(npm_bin), timeout_seconds=1)

    assert "빌드 중 끝" in str(excinfo.value)
    assert list((frontend_dir / ".cache").glob("react-dist-build-*")) == []


def test_existing_dist_without_index_is_rebuilt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    namespace = _load_dist_helpers()
    ensure = _require(namespace, "ensure_react_dist")
    frontend_dir = tmp_path / "frontend"
    (frontend_dir / "node_modules").mkdir(parents=True)
    dist_dir = frontend_dir / "dist"
    dist_dir.mkdir()
    (dist_dir / "stale.js").write_text("partial", encoding="utf-8")
    counter = tmp_path / "build_count.txt"
    npm_bin = _make_fake_npm(tmp_path / "bin")
    monkeypatch.setenv("FAKE_NPM_COUNTER", str(counter))
    monkeypatch.setenv("FAKE_NPM_EXIT", "0")
    monkeypatch.delenv("FAKE_NPM_DELAY", raising=False)

    result = ensure(frontend_dir, npm_bin=str(npm_bin), timeout_seconds=30)

    assert result == dist_dir
    assert (dist_dir / "index.html").read_text(encoding="utf-8") == "<html>final</html>"
    assert not (dist_dir / "stale.js").exists()
    assert len(counter.read_text(encoding="utf-8").splitlines()) == 1


def test_real_npm_forwards_build_options(tmp_path: Path) -> None:
    npm_bin = shutil.which("npm")
    if npm_bin is None:
        raise unittest.SkipTest("npm 이 없어 실제 npm 인자 전달을 확인할 수 없습니다.")
    frontend_dir = tmp_path / "frontend"
    (frontend_dir / "node_modules").mkdir(parents=True)
    (frontend_dir / "package.json").write_text(
        '{"name":"npm-args-probe","version":"1.0.0","scripts":{"build":"node build-probe.js"}}',
        encoding="utf-8",
    )
    (frontend_dir / "build-probe.js").write_text(
        "const fs = require('node:fs');\n"
        "const path = require('node:path');\n"
        "const args = process.argv.slice(2);\n"
        "const output = args[args.indexOf('--outDir') + 1];\n"
        "fs.mkdirSync(output, { recursive: true });\n"
        "fs.writeFileSync(path.join(output, 'index.html'), JSON.stringify(args));\n",
        encoding="utf-8",
    )

    namespace = _load_dist_helpers()
    ensure = _require(namespace, "ensure_react_dist")
    dist_dir = ensure(frontend_dir, npm_bin=npm_bin, timeout_seconds=30)

    forwarded = json.loads((dist_dir / "index.html").read_text(encoding="utf-8"))
    assert "--outDir" in forwarded
    assert "--emptyOutDir" in forwarded


def test_waiter_outlasts_a_build_that_ends_just_before_the_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """기다리는 시간은 빌드 제한 시간보다 길어야 합니다."""
    namespace = _load_dist_helpers()
    ensure = _require(namespace, "ensure_react_dist")
    frontend_dir = tmp_path / "frontend"
    (frontend_dir / "node_modules").mkdir(parents=True)
    npm_bin = _make_fake_npm(tmp_path / "bin")
    limits: dict[str, float] = {}

    @contextlib.contextmanager
    def lock(_path: Path, seconds: float):
        limits["wait"] = seconds
        yield

    def run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        limits["build"] = kwargs["timeout"]
        out_dir = Path(argv[argv.index("--outDir") + 1])
        (out_dir / "index.html").write_text("<html></html>", encoding="utf-8")
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setitem(ensure.__globals__, "_react_dist_build_lock", lock)
    monkeypatch.setattr(subprocess, "run", run)
    ensure(frontend_dir, npm_bin=str(npm_bin), timeout_seconds=10)
    assert limits["build"] == 10
    assert limits["wait"] >= limits["build"] * 2
