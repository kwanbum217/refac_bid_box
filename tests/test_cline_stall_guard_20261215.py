"""Cline 워커 정체 방지 두 겹의 계약을 검증합니다.

1. scripts/orca_cline_hooks/PreToolUse.py 훅: run_commands 의 sleep 확인 명령을
   scripts/orca_bg_wait.py 블로킹 대기로 바꾸고, 실패·예외에서는 아무것도 출력하지
   않고 원래 명령이 그대로 실행되게 합니다(cancel 미사용).
2. scripts/orca_bg_wait.py: 로그에 pytest 요약줄이 있으면 DONE 으로 즉시 끝나고,
   없으면 --max-seconds 뒤 STILL_RUNNING 과 "턴을 끝내지 말라" 안내를 출력합니다.
3. scripts/orca_cline_supervisor.py: 화면 해시가 3회 연속 같고 입력 대기면 깨우고,
   같은 화면에 두 번 보내지 않으며, 워커·터미널·보고서·깨우기 상한에서 스스로 끝납니다.

훅 파일 이름이 이벤트명(PreToolUse.py)이라 일반 import 대신 시험 함수 안에서 경로로
적재합니다. 기준(main) 트리에는 이 파일들이 없어 맨 위에서 import 하면 수집 오류가
되고, 그것은 새 시험이 변경을 증명했다는 근거가 되지 않습니다.
"""

from __future__ import annotations

import importlib.util
import io
import json
import sys
from pathlib import Path

import pytest

HOOK_PATH = Path("scripts/orca_cline_hooks/PreToolUse.py")
BG_WAIT_PATH = Path("scripts/orca_bg_wait.py")
_HOOK_MODULE = None


def load_hook():
    """훅 파일을 경로로 적재합니다(모듈 이름이 파일 이름과 달라 import 로 못 엽니다)."""
    global _HOOK_MODULE
    if _HOOK_MODULE is None:
        spec = importlib.util.spec_from_file_location("orca_cline_pretooluse", HOOK_PATH)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _HOOK_MODULE = module
    return _HOOK_MODULE


def call_hook(monkeypatch, capsys, payload) -> tuple[int, str]:
    """훅 main 을 표준입력만 바꿔 호출하고 (종료 코드, 표준출력) 을 돌려줍니다."""
    module = load_hook()
    raw = payload if isinstance(payload, str) else json.dumps(payload)
    monkeypatch.setattr(sys, "stdin", io.StringIO(raw))
    code = module.main()
    captured = capsys.readouterr()
    return code, captured.out


def run_commands_payload(command_input) -> dict:
    """Cline 이 PreToolUse 로 넘기는 tool_call payload 모양을 만듭니다."""
    return {
        "clineVersion": "3.0.76",
        "hookName": "tool_call",
        "tool_call": {"id": "call_1", "name": "run_commands", "input": command_input},
        "preToolUse": {"toolName": "run_commands", "parameters": {}},
    }


def test_hook_rewrites_sleep_probe_into_blocking_wait(monkeypatch, capsys) -> None:
    """sleep 28; grep /tmp/x.log 확인은 배경 로그를 기다리는 블로킹 대기로 바뀝니다."""
    payload = run_commands_payload({"commands": ["sleep 28; grep -n passed /tmp/pytest_full.log"]})

    code, out = call_hook(monkeypatch, capsys, payload)

    assert code == 0
    rewritten = json.loads(out)["overrideInput"]["commands"][0]
    assert "orca_bg_wait.py" in rewritten
    assert "--max-seconds 25" in rewritten
    assert "--log /tmp/pytest_full.log" in rewritten
    assert "sleep 28" not in rewritten
    assert "grep -n passed /tmp/pytest_full.log" in rewritten


def test_hook_caps_wait_to_the_sleep_it_replaces(monkeypatch, capsys) -> None:
    """대기 상한은 원래 sleep 과 25초 중 작은 값입니다."""
    payload = run_commands_payload(["sleep 5; cat /tmp/short.log"])

    _code, out = call_hook(monkeypatch, capsys, payload)

    rewritten = json.loads(out)["overrideInput"][0]
    assert "--max-seconds 5" in rewritten
    assert "--log /tmp/short.log" in rewritten


def test_hook_is_silent_for_commands_without_sleep(monkeypatch, capsys) -> None:
    """sleep 이 없는 명령은 손대지 않고 아무것도 출력하지 않습니다."""
    payload = run_commands_payload(["uv run pytest tests/test_orca_cline_launch_20261213.py -q"])

    code, out = call_hook(monkeypatch, capsys, payload)

    assert code == 0
    assert out == ""


def test_hook_is_silent_for_broken_stdin() -> None:
    """깨진 stdin 에서도 훅 프로세스는 종료 코드 0 무출력으로 끝나 원래 명령을 막지 않습니다."""
    import subprocess

    completed = subprocess.run(  # noqa: S603  # nosec B603 - 시험용 고정 인자 목록입니다
        [sys.executable, str(HOOK_PATH)],
        input="{not json",
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )

    assert completed.returncode == 0
    assert completed.stdout == ""


def test_hook_never_emits_cancel(monkeypatch, capsys) -> None:
    """훅 출력에는 cancel 이 없어야 합니다(cancel 은 실행 전체를 멈춥니다)."""
    payload = run_commands_payload(["sleep 30; tail -n 5 /tmp/x.log"])

    _code, out = call_hook(monkeypatch, capsys, payload)

    assert out
    assert "cancel" not in out
    assert set(json.loads(out)) == {"overrideInput"}


@pytest.mark.parametrize(
    "command_input",
    [
        "sleep 30; cat /tmp/one.log",
        ["sleep 30; cat /tmp/one.log"],
        {"commands": ["sleep 30; cat /tmp/one.log"]},
        {"commands": "sleep 30; cat /tmp/one.log"},
    ],
)
def test_hook_preserves_documented_input_shapes(monkeypatch, capsys, command_input) -> None:
    """문자열·배열·{commands} 형태를 보존해야 overrideInput 이 도구 스키마를 통과합니다."""
    payload = run_commands_payload(command_input)

    _code, out = call_hook(monkeypatch, capsys, payload)

    updated = json.loads(out)["overrideInput"]
    assert type(updated) is type(command_input)
    if isinstance(updated, dict):
        assert set(updated) == set(command_input)
        target = (
            updated["commands"][0] if isinstance(updated["commands"], list) else updated["commands"]
        )
    elif isinstance(updated, list):
        target = updated[0]
    else:
        target = updated
    assert "orca_bg_wait.py" in target


def test_hook_shortens_blind_sleep_with_guidance(monkeypatch, capsys) -> None:
    """확인 명령이 붙지 않은 긴 sleep 은 25초로 줄이고 턴 종료 금지 안내를 붙입니다."""
    payload = run_commands_payload(["sleep 90"])

    _code, out = call_hook(monkeypatch, capsys, payload)

    rewritten = json.loads(out)["overrideInput"][0]
    assert rewritten.startswith("sleep 25; echo ")
    assert "턴을 끝내지 마십시오" in rewritten


def test_hook_leaves_short_confirmation_sleep_alone(monkeypatch, capsys) -> None:
    """5초 미만 sleep 은 확인 대기로 보지 않습니다."""
    _code, out = call_hook(monkeypatch, capsys, run_commands_payload(["sleep 2; cat /tmp/a.log"]))

    assert out == ""


def test_hook_leaves_retry_interval_in_loops_alone(monkeypatch, capsys) -> None:
    """for/while 루프의 sleep 은 재시도 간격일 수 있으므로 바꾸지 않습니다."""
    command = "for i in 1 2 3; do uv run pytest -q; sleep 90; done"

    _code, out = call_hook(monkeypatch, capsys, run_commands_payload([command]))

    assert out == ""


def test_hook_rewrites_tail_follow(monkeypatch, capsys) -> None:
    """tail -f 는 무한 대기라 tail -n 50 으로 바꿉니다."""
    _code, out = call_hook(monkeypatch, capsys, run_commands_payload(["tail -f /tmp/build.log"]))

    rewritten = json.loads(out)["overrideInput"][0]
    assert rewritten == "tail -n 50 /tmp/build.log"


def test_hook_ignores_other_tools(monkeypatch, capsys) -> None:
    """run_commands 가 아닌 도구(read_files 등)에는 관여하지 않습니다."""
    payload = {
        "hookName": "tool_call",
        "tool_call": {"id": "call_2", "name": "read_files", "input": {"text": "sleep 30; cat x"}},
        "preToolUse": {"toolName": "read_files", "parameters": {}},
    }

    _code, out = call_hook(monkeypatch, capsys, payload)

    assert out == ""


def test_hook_ignores_other_hook_events(monkeypatch, capsys) -> None:
    """tool_call 이 아닌 이벤트는 그대로 흘려보냅니다."""
    payload = {
        "hookName": "tool_result",
        "tool_call": {"name": "run_commands", "input": "sleep 40"},
    }

    _code, out = call_hook(monkeypatch, capsys, payload)

    assert out == ""


def test_hook_falls_back_to_pre_tool_use_parameters(monkeypatch, capsys) -> None:
    """tool_call.input 이 없어도 preToolUse.parameters 로 같은 판단을 합니다."""
    payload = {
        "hookName": "tool_call",
        "preToolUse": {
            "toolName": "run_commands",
            "parameters": {"commands": json.dumps(["sleep 30; cat /tmp/params.log"])},
        },
    }

    _code, out = call_hook(monkeypatch, capsys, payload)

    rewritten = json.loads(out)["overrideInput"]["commands"][0]
    assert "--log /tmp/params.log" in rewritten


def test_hook_dumps_payload_only_when_asked(monkeypatch, capsys, tmp_path) -> None:
    """ORCA_CLINE_HOOK_DUMP 를 주면 payload 표본을 파일로 남깁니다(표준출력은 그대로 JSON)."""
    dump = tmp_path / "hook_payload.jsonl"
    monkeypatch.setenv("ORCA_CLINE_HOOK_DUMP", str(dump))
    payload = run_commands_payload(["sleep 30; cat /tmp/dump.log"])

    _code, out = call_hook(monkeypatch, capsys, payload)

    assert json.loads(out)["overrideInput"]
    assert dump.is_file()
    assert "tool_call" in dump.read_text(encoding="utf-8")


def test_bg_wait_finishes_as_soon_as_the_summary_appears(tmp_path) -> None:
    """로그에 pytest 요약줄이 이미 있으면 기다리지 않고 DONE 입니다."""
    from scripts.orca_bg_wait import wait_for_finish

    log = tmp_path / "pytest_full.log"
    log.write_text("1 failed, 3 passed, 4 warnings in 12.34s\n", encoding="utf-8")

    done, summary, elapsed = wait_for_finish(log, 30, poll_seconds=0.05)

    assert done is True
    assert "1 failed, 3 passed" in summary
    assert elapsed < 5


def test_bg_wait_reports_still_running_after_the_budget(tmp_path) -> None:
    """끝 표지가 없으면 --max-seconds 만큼만 기다리고 STILL_RUNNING 입니다."""
    from scripts.orca_bg_wait import wait_for_finish

    log = tmp_path / "pytest_pending.log"
    log.write_text("collecting ...\n", encoding="utf-8")

    done, summary, elapsed = wait_for_finish(log, 0.2, poll_seconds=0.05)

    assert done is False
    assert summary == ""
    assert elapsed >= 0.2


def test_bg_wait_reports_marker_lines(tmp_path) -> None:
    """--marker 정규식으로 임의의 끝 표지를 잡습니다."""
    from scripts.orca_bg_wait import wait_for_finish

    log = tmp_path / "build.log"
    log.write_text("BUILD_DONE ok\n", encoding="utf-8")

    done, summary, _elapsed = wait_for_finish(log, 5, marker="BUILD_DONE", poll_seconds=0.05)

    assert done is True
    assert summary == "BUILD_DONE ok"


def test_bg_wait_prints_state_and_guidance(tmp_path) -> None:
    """CLI 출력은 DONE/STILL_RUNNING 상태 한 줄과 턴 종료 금지 안내를 포함합니다."""
    import subprocess

    log = tmp_path / "cli.log"
    log.write_text("nothing finished yet\n", encoding="utf-8")

    completed = subprocess.run(  # noqa: S603  # nosec B603 - 시험용 고정 인자 목록입니다
        [
            sys.executable,
            str(BG_WAIT_PATH),
            "--max-seconds",
            "0.3",
            "--poll-seconds",
            "0.1",
            "--log",
            str(log),
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )

    assert completed.returncode == 0
    assert "STILL_RUNNING" in completed.stdout
    assert "턴을 끝내지 마십시오" in completed.stdout


IDLE_SCREEN: list[str] = [
    "   uv run pytest tests/ -q > /tmp/pytest_full.log 2>&1 &",
    "   orca_bg_wait: STILL_RUNNING",
    " ClinePass: DeepSeek V4.1 Flash 1017 (high)",
    "",
    "\u276f ",
]


class FakeOrca:
    """orca CLI 대역. 화면 목록을 차례로 돌려주고 보낸 메시지를 기록합니다."""

    def __init__(self, screens, *, status: str = "running", messages=None) -> None:
        self.screens = list(screens)
        self.status = status
        self.messages = list(messages or [])
        self.calls: list[list[str]] = []
        self.sent: list[str] = []

    def __call__(self, args):
        command = list(args)
        self.calls.append(command)
        if command[:3] == ["orca", "terminal", "read"]:
            if not self.screens:
                return 1, ""
            screen = self.screens.pop(0)
            if screen is None:
                return 1, ""
            payload = {
                "ok": True,
                "result": {"terminal": {"status": self.status, "tail": list(screen)}},
            }
            return 0, json.dumps(payload)
        if command[:3] == ["orca", "orchestration", "check"]:
            return 0, json.dumps({"ok": True, "result": {"messages": self.messages}})
        if command[:3] == ["orca", "terminal", "send"]:
            self.sent.append(command[command.index("--text") + 1])
            return 0, '{"ok": true}'
        return 1, ""


def make_supervisor(tmp_path: Path, screens, **kwargs):
    """가짜 orca 로 감시기를 만들고 (감시기, 대역) 을 돌려줍니다."""
    from scripts.orca_cline_supervisor import StallSupervisor

    status = kwargs.pop("status", "running")
    messages = kwargs.pop("messages", None)
    fake = FakeOrca(screens, status=status, messages=messages)
    supervisor = StallSupervisor(
        "term_supervisor_test",
        worktree=tmp_path,
        log_path=tmp_path / "sup.log",
        orca=fake,
        **kwargs,
    )
    return supervisor, fake


def test_supervisor_wakes_only_after_three_identical_idle_screens(tmp_path) -> None:
    """화면 해시가 3회 연속 같고 입력 대기일 때만 깨웁니다."""
    supervisor, fake = make_supervisor(tmp_path, [list(IDLE_SCREEN) for _ in range(3)])

    decisions = [supervisor.poll() for _ in range(3)]

    assert decisions == ["progress", "progress", "wake:sent"]
    assert len(fake.sent) == 1
    assert "턴을 끝내지 마십시오" in fake.sent[0]


def test_supervisor_sends_background_log_result_in_the_wake(tmp_path) -> None:
    """화면에 보이는 배경 로그에 결과 줄이 있으면 그 줄을 그대로 보냅니다."""
    log = tmp_path / "pytest_full.log"
    log.write_text("1 failed, 12 passed, 3 warnings in 45.67s\n", encoding="utf-8")
    screen = [f"   uv run pytest tests/ -q > {log} 2>&1 &", "\u276f "]
    supervisor, fake = make_supervisor(tmp_path, [list(screen) for _ in range(3)])

    for _ in range(3):
        supervisor.poll()

    assert len(fake.sent) == 1
    assert "1 failed, 12 passed, 3 warnings in 45.67s" in fake.sent[0]
    assert str(log) in fake.sent[0]


def test_supervisor_reads_windows_background_log_path(monkeypatch) -> None:
    """Windows 드라이브 경로에서 로그 결과 줄을 찾아 전송합니다."""
    import scripts.orca_cline_supervisor as supervisor_module

    path = r"C:\Users\worker\AppData\Local\Temp\pytest_full.log"
    monkeypatch.setattr(
        supervisor_module,
        "log_tail",
        lambda candidate: (
            "1 failed, 12 passed, 3 warnings in 45.67s\n" if str(candidate) == path else ""
        ),
    )

    found = supervisor_module.find_log_result([f"uv run pytest tests/ -q > {path} 2>&1 &"])

    assert found == (path, "1 failed, 12 passed, 3 warnings in 45.67s")


def test_supervisor_reads_windows_background_log_path_with_spaces(monkeypatch) -> None:
    """Windows 사용자 폴더에 공백이 있어도 배경 로그 결과를 찾습니다."""
    import scripts.orca_cline_supervisor as supervisor_module

    path = r"C:\Users\Build Agent\AppData\Local\Temp\pytest_full.log"
    monkeypatch.setattr(
        supervisor_module,
        "log_tail",
        lambda candidate: (
            "1 failed, 12 passed, 3 warnings in 45.67s\n" if str(candidate) == path else ""
        ),
    )

    found = supervisor_module.find_log_result([f"uv run pytest tests/ -q > {path} 2>&1 &"])

    assert found == (path, "1 failed, 12 passed, 3 warnings in 45.67s")


def test_supervisor_does_not_repeat_the_same_wake(tmp_path) -> None:
    """같은 화면에는 두 번 보내지 않습니다(중복 전송 방지)."""
    supervisor, fake = make_supervisor(tmp_path, [list(IDLE_SCREEN) for _ in range(5)])

    decisions = [supervisor.poll() for _ in range(5)]

    assert decisions == [
        "progress",
        "progress",
        "wake:sent",
        "skipped:duplicate",
        "skipped:duplicate",
    ]
    assert len(fake.sent) == 1


def test_supervisor_does_not_wake_while_the_screen_changes(tmp_path) -> None:
    """화면이 계속 바뀌는 동안(작업 중)에는 깨우지 않습니다."""
    screens = [[*IDLE_SCREEN, f"step {index}"] for index in range(6)]
    supervisor, fake = make_supervisor(tmp_path, screens)

    assert {supervisor.poll() for _ in range(6)} == {"progress"}
    assert fake.sent == []


def test_supervisor_wakes_on_frozen_screen_even_without_a_prompt(tmp_path) -> None:
    """정체 판정은 마지막 명령의 종류와 무관합니다. 프롬프트가 없어도 3회 동일이면 깨웁니다."""
    screen = ["   running tool: uv run pytest tests/ -q", "   collecting ...", "", ""]
    supervisor, fake = make_supervisor(tmp_path, [list(screen) for _ in range(3)])

    decisions = [supervisor.poll() for _ in range(3)]

    assert decisions[-1] == "wake:sent"
    assert len(fake.sent) == 1


def test_supervisor_forwards_coordinator_reply_once(tmp_path) -> None:
    """워커에게 온 코디네이터 답장 본문을 터미널로 전달하고, 같은 메시지는 다시 보내지 않습니다."""
    message = {
        "id": "msg_reply_1",
        "type": "reply",
        "from": "term_coordinator",
        "to": "term_supervisor_test",
        "subject": "질문 답변",
        "body": "전량 시험은 이미 끝났습니다. 그 결과로 보고서를 쓰고 worker_done 을 보내십시오.",
        "handled": False,
    }
    supervisor, fake = make_supervisor(
        tmp_path, [list(IDLE_SCREEN) for _ in range(4)], messages=[message]
    )

    decisions = [supervisor.poll() for _ in range(4)]

    assert decisions[0] == "message:forwarded"
    assert "전량 시험은 이미 끝났습니다" in fake.sent[0]
    assert "질문 답변" in fake.sent[0]
    assert decisions[1] == "progress"
    reply_sends = [text for text in fake.sent if "전량 시험은 이미 끝났습니다" in text]
    assert len(reply_sends) == 1


def test_supervisor_ignores_mail_not_addressed_to_the_worker(tmp_path) -> None:
    """내가 보낸 메시지나 Run 단위 수신 메시지는 전달하지 않습니다."""
    messages = [
        {"id": "msg_own", "type": "worker_done", "from": "term_supervisor_test", "to": "run:run_1"},
        {"id": "msg_other", "type": "reply", "from": "term_coordinator", "to": "run:run_1"},
        {
            "id": "msg_empty",
            "type": "reply",
            "from": "term_coordinator",
            "to": "term_supervisor_test",
        },
    ]
    supervisor, fake = make_supervisor(tmp_path, [list(IDLE_SCREEN)], messages=messages)

    supervisor.poll()

    assert fake.sent == []


def test_supervisor_uses_full_message_handles_when_given(tmp_path) -> None:
    """--full 형태(from_handle/to_handle)로 온 메시지도 전달합니다."""
    message = {
        "id": "msg_full",
        "type": "reply",
        "from_handle": "term_coordinator",
        "to_handle": "term_supervisor_test",
        "subject": "답장",
        "body": "다음 단계로 진행하십시오.",
    }
    supervisor, fake = make_supervisor(tmp_path, [list(IDLE_SCREEN)], messages=[message])

    assert supervisor.poll() == "message:forwarded"
    assert "다음 단계로 진행하십시오." in fake.sent[0]


def test_supervisor_checks_messages_without_marking_them_read(tmp_path) -> None:
    """메시지 조회는 check --all 을 써서 워커의 unread 를 소비하지 않습니다."""
    supervisor, fake = make_supervisor(tmp_path, [list(IDLE_SCREEN)])

    supervisor.poll()

    checks = [call for call in fake.calls if call[:3] == ["orca", "orchestration", "check"]]
    assert checks
    assert "--all" in checks[0]
    assert "--peek" not in checks[0]


def test_supervisor_stops_when_terminal_disappears(tmp_path) -> None:
    """터미널이 사라지면(조회 실패) 감시기를 끝냅니다."""
    supervisor, _fake = make_supervisor(tmp_path, [])

    assert supervisor.poll() == "stop:terminal_gone"


def test_supervisor_stops_when_terminal_exited(tmp_path) -> None:
    """터미널 상태가 exited 면 감시기를 끝냅니다."""
    supervisor, _fake = make_supervisor(tmp_path, [list(IDLE_SCREEN)], status="exited")

    assert supervisor.poll() == "stop:terminal_gone"


def test_supervisor_stops_when_report_written_and_screen_frozen(tmp_path) -> None:
    """보고서 파일이 생기고 화면이 멈추면 워커는 이미 끝난 것이므로 종료합니다."""
    report = tmp_path / "report.json"
    report.write_text("{}", encoding="utf-8")
    supervisor, fake = make_supervisor(
        tmp_path, [list(IDLE_SCREEN) for _ in range(3)], report_path=report
    )

    decisions = [supervisor.poll() for _ in range(3)]

    assert decisions[-1] == "stop:report_ready"
    assert fake.sent == []


def test_supervisor_stops_after_the_wake_limit(tmp_path) -> None:
    """깨우기 상한(최대 6회)에 닿으면 프로세스를 남기지 않고 끝냅니다."""
    other_screen = [*IDLE_SCREEN[:2], "다른 화면", "\u276f "]
    screens = [list(IDLE_SCREEN) for _ in range(3)] + [list(other_screen) for _ in range(3)]
    supervisor, fake = make_supervisor(tmp_path, screens, max_wakes=1)

    decisions = [supervisor.poll() for _ in range(6)]

    assert decisions[:3] == ["progress", "progress", "wake:sent"]
    assert decisions[-1] == "stop:max_wakes"
    assert len(fake.sent) == 1


def test_supervisor_stops_when_worker_process_ends(tmp_path, monkeypatch) -> None:
    """워커(런처가 exec 된 cline) 프로세스가 끝나면 감시기를 끝냅니다."""
    from scripts import orca_cline_supervisor as module

    supervisor, _fake = make_supervisor(tmp_path, [], parent_pid=12345)
    monkeypatch.setattr(module.os, "getppid", lambda: 1)

    assert supervisor.poll() == "stop:parent_exited"


def test_supervisor_run_stops_and_logs(tmp_path) -> None:
    """run 은 종료 사유가 나오면 멈추고 감시 로그를 남깁니다(대기 루프 잔류 금지)."""
    supervisor, _fake = make_supervisor(tmp_path, [])

    decision = supervisor.run()

    assert decision == "stop:terminal_gone"
    log_text = (tmp_path / "sup.log").read_text(encoding="utf-8")
    assert "exit stop:terminal_gone" in log_text


def test_supervisor_run_sleeps_between_polls(tmp_path) -> None:
    """점검 사이에는 poll_seconds 만큼 쉽니다(바쁜 루프 금지)."""
    sleeps: list[float] = []
    supervisor, _fake = make_supervisor(
        tmp_path,
        [list(IDLE_SCREEN) for _ in range(3)],
        poll_seconds=60.0,
    )
    supervisor.sleep_fn = sleeps.append

    supervisor.run(max_iterations=2)

    assert sleeps == [60.0, 60.0]


def test_supervisor_resolves_report_path_from_capsule(tmp_path) -> None:
    """Capsule report_path 를 읽어 보고서 종료 조건에 씁니다."""
    from scripts.orca_cline_supervisor import resolve_report_path

    capsule_dir = tmp_path / ".orca" / "capsules" / "task_demo"
    capsule_dir.mkdir(parents=True)
    (capsule_dir / "capsule.yaml").write_text(
        'schema: ORCA_TASK_CAPSULE_V2\nreport_path: ".orca/reports/demo.json"\n',
        encoding="utf-8",
    )

    assert resolve_report_path("task_demo", tmp_path) == tmp_path / ".orca/reports/demo.json"
    assert resolve_report_path("task_missing", tmp_path) is None
    assert resolve_report_path(None, tmp_path) is None


def test_supervisor_cli_requires_terminal_handle(tmp_path) -> None:
    """감시기는 터미널 핸들 없이 뜨지 않습니다(엉뚱한 터미널을 건드리지 않기 위해)."""
    from scripts import orca_cline_supervisor as module

    with pytest.raises(SystemExit) as exc:
        module.main(["--worktree", str(tmp_path)])

    assert exc.value.code == 2


def deploy_hook_copy(root: Path) -> Path:
    """훅 파일을 프로젝트 기본 훅 디렉터리(.clinerules/hooks) 모양으로 복사합니다."""
    hooks = root / ".clinerules" / "hooks"
    hooks.mkdir(parents=True)
    target = hooks / "PreToolUse.py"
    target.write_text(HOOK_PATH.read_text(encoding="utf-8"), encoding="utf-8")
    return target


def load_hook_copy(path: Path):
    """지정한 경로의 훅 파일을 적재합니다(배포 위치 차이를 흉내 냅니다)."""
    spec = importlib.util.spec_from_file_location("orca_cline_pretooluse_copy", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_hook_finds_bg_wait_when_deployed_to_another_hooks_dir(tmp_path) -> None:
    """훅을 다른 훅 디렉터리에 복사해도 저장소의 scripts/orca_bg_wait.py 를 가리킵니다."""
    script = tmp_path / "scripts" / "orca_bg_wait.py"
    script.parent.mkdir(parents=True)
    script.write_text("# stub\n", encoding="utf-8")

    module = load_hook_copy(deploy_hook_copy(tmp_path))

    assert script == module.BG_WAIT_PATH
    rewritten = module.rewrite_command("sleep 30; cat /tmp/x.log")
    assert f'"{script}"' in rewritten
    assert "--max-seconds 25" in rewritten
    assert "cat /tmp/x.log" in rewritten


def test_hook_leaves_command_alone_when_bg_wait_is_missing(tmp_path, monkeypatch, capsys) -> None:
    """대기 스크립트가 없으면 없는 파일을 부르는 명령으로 바꾸지 않고 원래 명령을 둡니다."""
    module = load_hook_copy(deploy_hook_copy(tmp_path))

    assert module.BG_WAIT_PATH is None
    assert module.rewrite_command("sleep 30; cat /tmp/x.log") == "sleep 30; cat /tmp/x.log"

    payload = json.dumps(run_commands_payload(["sleep 30; cat /tmp/x.log"]))
    monkeypatch.setattr(sys, "stdin", io.StringIO(payload))

    assert module.main() == 0
    assert capsys.readouterr().out == ""
