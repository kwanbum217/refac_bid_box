#!/usr/bin/env python3
"""Cline PreToolUse 훅: sleep 확인 명령을 블로킹 대기로 바꿉니다.

Cline CLI 3.0.76 은 훅 파일 이름이 이벤트명인 실행 파일을 `--hooks-dir` 디렉터리에서
찾아 실행합니다(@cline/core dist/index.js 의 zi/r7). 이 파일은 이름이 PreToolUse.py 라
`tool_call` 이벤트로 등록되고, 표준입력으로 아래 payload 를 받습니다.

    {
      "hookName": "tool_call",
      "tool_call": {"id": ..., "name": "run_commands", "input": <원래 입력>},
      "preToolUse": {"toolName": "run_commands", "parameters": {...}}
    }

표준출력은 제어 JSON 한 덩어리여야 합니다(@cline/core D9). 이 훅은
{"overrideInput": <도구 입력>} 만 출력합니다. cancel 은 실행 전체를 멈추므로 절대
쓰지 않고, 어떤 예외에서도 아무것도 출력하지 않고 종료 코드 0 으로 끝나 원래 명령이
그대로 실행되게 합니다(훅 실패가 워커를 막지 않는다).

바꾸는 규칙:

1. 맨 앞이나 ; && || 개행 뒤의 sleep N(N>=5) 이고 그 뒤에 확인 명령
   (grep/tail/cat/head/ls/wc/test/stat/pgrep/ps/kill/find)이 오면, 그 sleep 을
   `python3 <이 저장소>/scripts/orca_bg_wait.py --max-seconds min(N,25) [--log <로그>]`
   로 바꿉니다. 로그 경로는 명령에서 /tmp 등 절대경로 *.log 를 찾습니다.
   대기 스크립트는 훅 파일 위치에서 위로 올라가며 orca_bg_wait.py 와
   scripts/orca_bg_wait.py 를 찾습니다(--hooks-dir 를 scripts/orca_cline_hooks 로
   주든 .clinerules/hooks 로 주든 같은 스크립트를 가리키게 하기 위함).
   스크립트를 찾지 못하면 없는 파일을 부르는 명령으로 바꾸지 않고, 아무것도
   출력하지 않아 원래 명령이 그대로 실행되게 합니다.
2. 확인 명령이 없고 N 이 25 를 넘으면 `sleep 25` 로 줄이고 "턴을 끝내지 말라"는
   안내 echo 를 뒤에 붙입니다.
3. for/while/until 루프가 있는 명령은 재시도 간격일 수 있으므로 sleep 을 건드리지
   않습니다.
4. `tail -f` / `tail --follow` 는 `tail -n 50` 으로 바꿉니다(무한 대기 방지).
5. sleep 이 없는 명령은 손대지 않고 아무것도 출력하지 않습니다.

ORCA_CLINE_HOOK_DUMP 환경변수를 파일 경로로 두면 표준입력 원문을 그 파일에 덧붙입니다
(훅 payload 표본 채집용, 표준출력은 그대로 JSON 입니다).
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

BG_WAIT_RELATIVE = Path("scripts") / "orca_bg_wait.py"
DUMP_ENV_VAR = "ORCA_CLINE_HOOK_DUMP"
TOOL_NAME = "run_commands"
MAX_WAIT_SECONDS = 25
MIN_SLEEP_SECONDS = 5.0

# 문장 경계(맨 앞, ; && || 개행) 뒤의 sleep N. 파이프(|) 뒤는 값 전달일 수 있어 뺍니다.
SLEEP_RE = re.compile(r"(?:^|;|&&|\|\||\n)[ \t]*sleep[ \t]+(\d+(?:\.\d+)?)")
LOG_PATH_RE = re.compile(r"((?:/tmp|/private/tmp|/var/tmp|/dev/shm)/[^\s'\"`();|&<>]+\.log)")
CHECK_COMMAND_RE = re.compile(r"\b(?:grep|tail|cat|head|ls|wc|test|stat|pgrep|ps|kill|find)\b")
LOOP_RE = re.compile(r"\b(?:for|while|until)\s")
FOLLOW_RE = re.compile(r"\btail[ \t]+(?:-[A-Za-z0-9_]*[fF][A-Za-z0-9_]*|--follow(?:=[A-Za-z]+)?)")

GUIDANCE_ECHO = (
    "'배경 작업 결과를 기다리며 턴을 끝내지 마십시오. 확인은 같은 명령을 다시 실행하십시오.'"
)


def find_bg_wait(hook_dir: Path | None = None) -> Path | None:
    """대기 스크립트(orca_bg_wait.py) 위치를 찾습니다. 없으면 None 입니다.

    훅은 --hooks-dir 로 넘긴 scripts/orca_cline_hooks 처럼 스크립트 옆에 있을 수도
    있고, Cline 기본 프로젝트 훅 디렉터리인 .clinerules/hooks 에 복사돼 있을 수도
    있습니다. 그래서 훅 파일 위치에서 위로 올라가며 <기준>/orca_bg_wait.py 와
    <기준>/scripts/orca_bg_wait.py 를 차례로 확인합니다. 찾지 못하면 없는 파일을
    부르는 명령으로 바꾸지 않도록 None 을 돌려줍니다.
    """
    base = Path(hook_dir) if hook_dir is not None else Path(__file__).resolve().parent
    for start in (base.resolve(), *base.resolve().parents):
        for candidate in (start / "orca_bg_wait.py", start / BG_WAIT_RELATIVE):
            if candidate.is_file():
                return candidate
    return None


BG_WAIT_PATH = find_bg_wait()


def dump_payload(raw: str) -> None:
    """ORCA_CLINE_HOOK_DUMP 가 있으면 payload 원문을 그 파일에 덧붙입니다."""
    target = os.environ.get(DUMP_ENV_VAR, "").strip()
    if not target:
        return
    try:
        path = Path(target)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(raw.rstrip("\n") + "\n")
    except OSError:
        return


def python_command(script: Path) -> str:
    """워커 셸에서 실행할 파이썬 호출 문자열을 만듭니다(경로는 큰따옴표로 감쌉니다)."""
    interpreter = sys.executable or "python3"
    return f'"{interpreter}" "{script}"'


def rewrite_follow(command: str) -> str:
    """`tail -f` 류 무한 대기를 `tail -n 50` 으로 바꿉니다."""
    return FOLLOW_RE.sub("tail -n 50", command)


def rewrite_command(command: str) -> str:
    """명령 문자열 하나를 훅 규칙대로 바꿉니다. 바꿀 것이 없으면 원문 그대로입니다."""
    if not command.strip():
        return command
    updated = rewrite_follow(command)
    if LOOP_RE.search(updated):
        return updated

    pieces: list[str] = []
    cursor = 0
    changed = False
    for match in SLEEP_RE.finditer(updated):
        seconds = float(match.group(1))
        if seconds < MIN_SLEEP_SECONDS:
            continue
        capped = int(min(seconds, MAX_WAIT_SECONDS))
        rest = updated[match.end() :]
        if CHECK_COMMAND_RE.search(rest):
            if BG_WAIT_PATH is None:
                # 대기 스크립트가 없으면 원래 sleep 확인 명령을 그대로 둡니다.
                continue
            call = f"{python_command(BG_WAIT_PATH)} --max-seconds {capped}"
            log = LOG_PATH_RE.search(updated)
            if log is not None:
                call = f"{call} --log {log.group(1)}"
            replacement = call
        elif seconds > MAX_WAIT_SECONDS:
            replacement = f"sleep {MAX_WAIT_SECONDS}; echo {GUIDANCE_ECHO}"
        else:
            continue
        pieces.append(updated[cursor : match.start()])
        pieces.append(replacement)
        cursor = match.end()
        changed = True
    if not changed:
        return updated
    pieces.append(updated[cursor:])
    return "".join(pieces)


def rewrite_list(commands: list) -> tuple[list, bool]:
    """명령 배열을 제자리에서 바꾸고 (배열, 바뀌었는지) 를 돌려줍니다."""
    changed = False
    for index, item in enumerate(commands):
        if not isinstance(item, str):
            continue
        updated = rewrite_command(item)
        if updated != item:
            commands[index] = updated
            changed = True
    return commands, changed


def rewrite_input(value: object) -> object | None:
    """도구 입력을 원래 형태(문자열·배열·{commands}·{command,args}) 그대로 바꿉니다.

    바꿀 것이 없으면 None 입니다. 형태를 보존해야 overrideInput 이 도구 스키마
    검증을 통과합니다(@cline/core wl/Gj 는 네 형태를 모두 받습니다).
    """
    if isinstance(value, str):
        updated = rewrite_command(value)
        return None if updated == value else updated
    if isinstance(value, list):
        commands, changed = rewrite_list(list(value))
        return commands if changed else None
    if isinstance(value, dict):
        result = dict(value)
        commands = result.get("commands")
        if isinstance(commands, list):
            rewritten, changed = rewrite_list(list(commands))
            result["commands"] = rewritten
            return result if changed else None
        if isinstance(commands, str):
            rewritten = rewrite_command(commands)
            if rewritten == commands:
                return None
            result["commands"] = rewritten
            return result
        command = result.get("command")
        if isinstance(command, str) and "args" not in result:
            rewritten = rewrite_command(command)
            if rewritten == command:
                return None
            result["command"] = rewritten
            return result
        cmd = result.get("cmd")
        if isinstance(cmd, str):
            rewritten = rewrite_command(cmd)
            if rewritten == cmd:
                return None
            result["cmd"] = rewritten
            return result
    return None


def tool_name_of(payload: dict) -> str:
    """payload 에서 도구 이름을 꺼냅니다."""
    tool_call = payload.get("tool_call")
    if isinstance(tool_call, dict) and isinstance(tool_call.get("name"), str):
        return tool_call["name"]
    pre = payload.get("preToolUse")
    if isinstance(pre, dict) and isinstance(pre.get("toolName"), str):
        return pre["toolName"]
    return ""


def input_of(payload: dict) -> object | None:
    """payload 에서 도구 입력 원본을 꺼냅니다."""
    tool_call = payload.get("tool_call")
    if isinstance(tool_call, dict) and "input" in tool_call:
        return tool_call["input"]
    pre = payload.get("preToolUse")
    if isinstance(pre, dict):
        parameters = pre.get("parameters")
        if isinstance(parameters, dict):
            for key in ("commands", "command"):
                raw = parameters.get(key)
                if isinstance(raw, str):
                    try:
                        return {key: json.loads(raw)}
                    except ValueError:
                        return {key: raw}
    return None


def main(argv: list[str] | None = None) -> int:
    del argv  # 표준입력만 씁니다
    raw = sys.stdin.read()
    dump_payload(raw)
    if not raw.strip():
        return 0
    payload = json.loads(raw)
    if not isinstance(payload, dict):
        return 0
    hook_name = payload.get("hookName")
    if isinstance(hook_name, str) and hook_name != "tool_call":
        return 0
    if tool_name_of(payload) != TOOL_NAME:
        return 0
    updated = rewrite_input(input_of(payload))
    if updated is None:
        return 0
    sys.stdout.write(json.dumps({"overrideInput": updated}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except BaseException:  # 훅 실패는 원래 명령 실행을 막지 않습니다(cancel 미사용)
        raise SystemExit(0) from None
