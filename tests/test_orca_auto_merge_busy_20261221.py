"""scripts/orca_auto_merge.py 실행 중 병합 판정 회귀 시험.

ps 출력은 합성 문자열로 주입하고 실제 프로세스 목록에 의존하지 않습니다.
"""

from __future__ import annotations

import importlib
import os
import subprocess


def _module():
    return importlib.import_module("scripts.orca_auto_merge")


def _fake_ps(monkeypatch, module, stdout: str) -> None:
    def fake_run(argv, *args, **kwargs):
        return subprocess.CompletedProcess(argv, 0, stdout, "")

    monkeypatch.setattr(module.subprocess, "run", fake_run)


def test_shell_command_string_with_script_name_is_not_conflicting():
    module = _module()
    command = (
        "/bin/zsh -c uv run python scripts/orca_merge_chain.py --repo . --branch x; "
        "uv run python scripts/orca_auto_merge.py --dry-run"
    )
    assert not module._looks_like_conflicting_process(command)


def test_grep_and_editor_command_lines_are_not_conflicting():
    module = _module()
    assert not module._looks_like_conflicting_process("grep orca_merge_chain.py scripts/")
    assert not module._looks_like_conflicting_process("rg premerge_full_suite_gate.py")
    assert not module._looks_like_conflicting_process("vim scripts/orca_level1_gate.py")
    assert not module._looks_like_conflicting_process(
        "tail -f .cache/merge/orca_merge_chain.py.log"
    )


def test_python_and_uv_executed_scripts_are_conflicting():
    module = _module()
    assert module._looks_like_conflicting_process(
        "/usr/local/bin/python3 scripts/orca_merge_chain.py --repo ."
    )
    assert module._looks_like_conflicting_process(
        "/path/python3.12 /abs/scripts/premerge_full_suite_gate.py"
    )
    assert module._looks_like_conflicting_process("uv run python scripts/orca_level1_gate.py")
    assert module._looks_like_conflicting_process("uv run python scripts/orca_merge_chain.py --x")
    assert module._looks_like_conflicting_process("python3 -u scripts/orca_merge_chain.py")


def test_shell_string_pytest_is_not_conflicting_but_python_pytest_is():
    module = _module()
    assert not module._looks_like_conflicting_process("/bin/zsh -c pytest tests/ -q")
    assert not module._looks_like_conflicting_process("grep -n pytest tests/ docs/")
    assert module._looks_like_conflicting_process(
        "python3 -m pytest tests/ -q -m 'not data_assets'"
    )
    assert module._looks_like_conflicting_process("uv run python -m pytest -q")
    assert module._looks_like_conflicting_process("uv run pytest tests/ -q -m 'not slow'")
    assert not module._looks_like_conflicting_process(
        "python3 -m pytest tests/test_orca_auto_merge_20261221.py -q"
    )


def test_find_busy_processes_ignores_self_ancestors_and_shells(monkeypatch):
    module = _module()
    own_pid = os.getpid()
    parent_pid = 424242
    grandparent_pid = 424243
    merge_pid = 515151
    stdout = "\n".join(
        [
            f"{grandparent_pid} 1 /bin/zsh -c uv run python scripts/orca_merge_chain.py --repo .",
            f"{parent_pid} {grandparent_pid} uv run python scripts/orca_merge_chain.py --repo .",
            f"{own_pid} {parent_pid} python3 -m pytest tests/ -q -m not data_assets",
            f"{merge_pid} 1 /usr/bin/python3 scripts/orca_merge_chain.py --repo .",
        ]
    )
    _fake_ps(monkeypatch, module, stdout)

    busy = module.find_busy_processes()

    assert busy == [f"{merge_pid}:/usr/bin/python3 scripts/orca_merge_chain.py --repo ."]


def test_find_busy_processes_pytest_only_for_real_python_invocation(monkeypatch):
    module = _module()
    shell_pid = 616161
    grep_pid = 616162
    python_pid = 616163
    stdout = "\n".join(
        [
            f"{shell_pid} 1 /bin/zsh -c pytest tests/ -q -m 'not data_assets'",
            f"{grep_pid} 1 grep -n 'pytest tests/' docs/ops/test.md",
            f"{python_pid} 1 python3 -m pytest tests/ -q -m 'not data_assets'",
        ]
    )
    _fake_ps(monkeypatch, module, stdout)

    busy = module.find_busy_processes()

    assert busy == [f"{python_pid}:python3 -m pytest tests/ -q -m 'not data_assets'"]
