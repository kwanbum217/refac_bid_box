"""측정 스크립트 공용 무부하 검사기 시험.

새 심볼은 각 시험 함수 안에서 import 합니다. 기준 코드에는 모듈이 없으므로
파일 맨 위에서 import 하면 수집 오류가 되어 변경 증명이 되지 않습니다.
"""

from __future__ import annotations

import importlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest


def _busy_rows() -> list[dict[str, object]]:
    return [
        {"pid": 1001, "ppid": 1, "command": "python -m pytest tests/ -q"},
        {"pid": 1002, "ppid": 1, "command": "mypy src"},
        {"pid": 1003, "ppid": 1, "command": "node node_modules/.bin/vitest run"},
        {"pid": 1004, "ppid": 1, "command": "python scripts/orca_level1_gate.py"},
    ]


def test_busy_patterns_are_detected() -> None:
    guard = importlib.import_module("scripts.measurement_quiet_guard")
    busy = guard.find_busy_processes(process_rows=_busy_rows())
    assert {item["pid"] for item in busy} == {1001, 1002, 1003, 1004}


def test_self_and_ancestors_are_excluded() -> None:
    guard = importlib.import_module("scripts.measurement_quiet_guard")
    rows = [
        {"pid": os.getpid(), "ppid": os.getppid(), "command": "python -m pytest"},
        {"pid": os.getppid(), "ppid": 1, "command": "mypy src"},
        {"pid": 424242, "ppid": 1, "command": "python -m pytest tests/ -q"},
    ]
    busy = guard.find_busy_processes(process_rows=rows)
    assert [item["pid"] for item in busy] == [424242]


def test_quiet_host_returns_quiet(monkeypatch: pytest.MonkeyPatch) -> None:
    guard = importlib.import_module("scripts.measurement_quiet_guard")
    monkeypatch.setattr(guard, "find_busy_processes", lambda: [])
    result = guard.require_quiet_host()
    assert result["status"] == "quiet"
    assert result["busy"] == []


def test_waits_until_quiet(monkeypatch: pytest.MonkeyPatch) -> None:
    guard = importlib.import_module("scripts.measurement_quiet_guard")
    calls = {"count": 0}

    def fake_find() -> list[dict[str, object]]:
        calls["count"] += 1
        return _busy_rows() if calls["count"] == 1 else []

    monkeypatch.setattr(guard, "find_busy_processes", fake_find)
    monkeypatch.setattr(guard.time, "sleep", lambda _seconds: None)

    result = guard.require_quiet_host(wait_seconds=30)
    assert result["status"] == "waited"
    assert isinstance(result["waited_seconds"], float)


def test_busy_host_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    guard = importlib.import_module("scripts.measurement_quiet_guard")
    monkeypatch.setattr(guard, "find_busy_processes", lambda: _busy_rows())
    with pytest.raises(SystemExit) as exc_info:
        guard.require_quiet_host(wait_seconds=0)
    assert exc_info.value.code == 3


def test_allow_concurrent_load_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    guard = importlib.import_module("scripts.measurement_quiet_guard")
    monkeypatch.setattr(guard, "find_busy_processes", lambda: _busy_rows())
    result = guard.require_quiet_host(allow_concurrent=True)
    assert result["status"] == "overridden"
    assert len(result["busy"]) == 4


def test_process_list_failure_is_fail_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    guard = importlib.import_module("scripts.measurement_quiet_guard")

    def broken() -> list[dict[str, object]]:
        raise RuntimeError("ps unavailable")

    monkeypatch.setattr(guard, "find_busy_processes", broken)
    with pytest.raises(SystemExit) as exc_info:
        guard.require_quiet_host()
    assert exc_info.value.code == 3

    overridden = guard.require_quiet_host(allow_concurrent=True)
    assert overridden["status"] == "unknown_overridden"


def test_conftest_isolation_skips_real_process_scan(monkeypatch: pytest.MonkeyPatch) -> None:
    """다른 워크트리 pytest 가 도는 호스트에서도 시험은 실제 ps 를 읽지 않습니다.

    tests/conftest.py 의 autouse 격리가 _collect_process_rows 를 빈 목록으로
    바꾸므로, 실제 수집기가 불렸다면 예외가 나는 상황에서도 검사기는 quiet 입니다.
    """
    guard = importlib.import_module("scripts.measurement_quiet_guard")

    def fail_on_real_scan(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("시험이 실제 호스트 프로세스 목록을 읽었습니다.")

    monkeypatch.setattr(guard.subprocess, "run", fail_on_real_scan)

    assert guard._collect_process_rows() == []
    assert guard.find_busy_processes() == []
    assert guard.require_quiet_host()["status"] == "quiet"

    # 격리는 수집 경로만 끊습니다. 부하가 확인되면 검사기는 그대로 거부합니다.
    monkeypatch.setattr(guard, "find_busy_processes", lambda: _busy_rows())
    with pytest.raises(SystemExit) as exc_info:
        guard.require_quiet_host(wait_seconds=0)
    assert exc_info.value.code == 3


def test_every_measurement_script_has_guard_or_exemption() -> None:
    guard = importlib.import_module("scripts.measurement_quiet_guard")
    scripts_dir = Path(__file__).resolve().parent.parent / "scripts"

    targets = guard.collect_target_scripts(scripts_dir)
    names = {path.name for path in targets}
    assert names, "측정 스크립트를 찾지 못했습니다."
    assert not guard.is_target_script("_bench_worker_settings.py")

    exempt = guard.QUIET_GUARD_EXEMPT
    assert set(exempt) <= names
    for name, reason in exempt.items():
        assert reason.strip(), f"{name} 면제 사유가 비어 있습니다."

    timed_scripts = {
        "benchmark_latency.py",
        "measure_meili_ranking.py",
        "measure_predict_rss.py",
        "measure_llm_quality.py",
        "measure_kb_retrieval.py",
    }
    assert not (timed_scripts & set(exempt))

    assert guard.unguarded_scripts(scripts_dir) == []


def test_new_unregistered_measurement_script_is_caught(tmp_path: Path) -> None:
    guard = importlib.import_module("scripts.measurement_quiet_guard")
    scripts_dir = tmp_path / "scripts"
    scripts_dir.mkdir()
    (scripts_dir / "benchmark_new_metric.py").write_text("print('unmeasured')\n", encoding="utf-8")
    (scripts_dir / "measure_new_metric.py").write_text(
        "from scripts.measurement_quiet_guard import require_quiet_host\n",
        encoding="utf-8",
    )

    missing = guard.unguarded_scripts(scripts_dir)
    assert missing == ["benchmark_new_metric.py"]


def test_guarded_scripts_import_guard_under_script_execution() -> None:
    """python scripts/<x>.py 와 같은 sys.path[0]=scripts 조건에서 검사기 import 가 성공해야 합니다.

    기준 코드(7e6a8b2b)에서는 저장소 루트를 sys.path 에 넣기 전에 검사기를 import 해
    measure_meili_ranking 이 검사기를 None 으로 두고 호스트 실행을 거부합니다.
    """
    guard = importlib.import_module("scripts.measurement_quiet_guard")
    repo_root = Path(__file__).resolve().parent.parent
    scripts_dir = repo_root / "scripts"
    targets = [
        path
        for path in guard.collect_target_scripts(scripts_dir)
        if path.name not in guard.QUIET_GUARD_EXEMPT
    ]
    assert targets, "검사기를 적용한 측정 스크립트를 찾지 못했습니다."

    probe = (
        "import json, runpy, sys\n"
        "from pathlib import Path\n"
        "script = Path(sys.argv[1]).resolve()\n"
        "sys.path = [str(script.parent)] + [\n"
        "    entry\n"
        "    for entry in sys.path[1:]\n"
        "    if entry and Path(entry).resolve() != script.parent.parent\n"
        "]\n"
        "try:\n"
        "    module = runpy.run_path(str(script), run_name='__quiet_guard_probe__')\n"
        "except BaseException as exc:\n"
        "    print(json.dumps({'available': False, 'detail': type(exc).__name__ + ': ' + str(exc)}))\n"
        "    raise SystemExit(0)\n"
        "print(json.dumps({'available': callable(module.get('require_quiet_host')), 'detail': ''}))\n"
    )

    failures: list[str] = []
    for script in targets:
        completed = subprocess.run(  # noqa: S603 - 고정 인자 목록과 현재 인터프리터만 씁니다
            [sys.executable, "-c", probe, str(script)],
            cwd=repo_root,
            capture_output=True,
            text=True,
            check=False,
        )
        try:
            result = json.loads(completed.stdout.strip().splitlines()[-1])
        except (IndexError, json.JSONDecodeError):
            failures.append(f"{script.name}: 프로브 실행 실패 rc={completed.returncode}")
            continue
        if completed.returncode != 0 or not result.get("available"):
            detail = result.get("detail") or completed.stderr.strip()[-300:]
            failures.append(f"{script.name}: {detail}")

    assert not failures, "실제 실행 조건에서 검사기 import 가 실패했습니다: " + "; ".join(failures)
