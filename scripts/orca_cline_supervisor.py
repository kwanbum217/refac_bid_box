#!/usr/bin/env python3
"""Cline 워커 정체 감시기.

scripts/orca_cline_launch.py 가 워커 터미널마다 subprocess.Popen(start_new_session=True)
으로 띄웁니다. 60초마다 `orca terminal read` 로 화면 끝을 읽어, 화면 해시가 3회 연속 같으면
정체로 봅니다(마지막 명령의 sleep 여부는 보지 않습니다. 2026-12-15 정체 3건은 sleep 없이
일어났습니다). 정체면 최근 화면에서 찾은 배경 작업 로그(/tmp/*.log)에 결과 줄이 있으면 그
줄을, 없으면 일반 재개 문구를 `orca terminal send --enter` 로 보냅니다. 같은 화면에는 두 번
보내지 않고 깨우기는 최대 6회입니다.

같은 점검에서 `orca orchestration check --all` 로 이 워커에게 온 코디네이터 답장(reply)을
조회해, 화면이 입력 대기이거나 정체일 때 그 본문을 터미널 입력으로 전달합니다(같은 메시지는
한 번만). ask 로 질문한 워커가 답장을 받지 못해 몇 시간 대기한 사례를 막기 위한 것입니다.

워커 프로세스나 터미널이 사라지거나, 보고서 파일이 생기고 화면이 멈추거나, 깨우기 상한에
닿으면 스스로 끝납니다(프로세스 잔류 금지).

감시 로그는 기본값이 <워크트리>/.orca/cline_supervisor.log 입니다. orca 호출은
OrcaRunner 로 주입할 수 있어 시험에서 가짜 함수로 대체합니다.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess  # nosec B404 - 고정 인자 목록으로만 orca 조회·전송을 실행합니다
import sys
import time
from collections.abc import Callable, Sequence
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from scripts.orca_bg_wait import find_summary, log_tail  # noqa: E402

OrcaRunner = Callable[[Sequence[str]], "tuple[int, str]"]

POLL_SECONDS = 60.0
STALL_THRESHOLD = 3
MAX_WAKES = 6
MAX_LIFETIME_SECONDS = 8 * 3600
SCREEN_LINES = 12
PROMPT_MARKERS: tuple[str, ...] = ("\u276f",)  # Cline TUI 입력 프롬프트(U+276F)
EXITED_STATUSES: frozenset[str] = frozenset({"exited", "closed", "dead", "terminated"})
# 화면에서 찾는 배경 로그 경로입니다(절대경로·상대경로 모두). 읽을 수 없거나 결과 줄이
# 없으면 그 후보는 건너뜁니다.
LOG_PATH_RE = re.compile(r"""([A-Za-z]:[\\/][^<>|"'\r\n]*?\.log|[\w./~-]+\.log)""")
CAPSULE_REPORT_RE = re.compile(r"^report_path:\s*(.+)$", re.MULTILINE)
DEFAULT_LOG_RELATIVE = Path(".orca") / "cline_supervisor.log"

PROGRESS = "progress"
SKIPPED_DUPLICATE = "skipped:duplicate"
WAKE_SENT = "wake:sent"
WAKE_FAILED = "wake:failed"
MESSAGE_FORWARDED = "message:forwarded"
STOP_PARENT_EXITED = "stop:parent_exited"
STOP_TERMINAL_GONE = "stop:terminal_gone"
STOP_REPORT_READY = "stop:report_ready"
STOP_MAX_WAKES = "stop:max_wakes"
STOP_LIFETIME = "stop:lifetime"

WAKE_WITH_RESULT = (
    "코디네이터: 워커가 멈춘 것으로 보입니다. 배경 로그 {log} 에 결과가 있습니다: {summary}. "
    "더 기다리지 말고 이 결과로 다음 도구 호출을 이어가십시오. "
    "텍스트만 쓰고 턴을 끝내지 마십시오."
)
WAKE_GENERIC = (
    "코디네이터: 워커가 멈춘 것으로 보입니다. 배경 작업 결과를 지금 확인하고 다음 도구 호출로 이어가십시오. "
    "sleep 이나 기다림 확인으로 턴을 끝내지 마십시오."
)
REPLY_TEMPLATE = "코디네이터 답장(제목: {subject}): {body}"


def run_orca(args: Sequence[str], *, timeout: float = 30.0) -> tuple[int, str]:
    """orca CLI 를 셸 없이 실행하고 (종료 코드, 표준출력) 을 돌려줍니다."""
    try:
        completed = subprocess.run(  # nosec B603 B607 - 호출부가 고정 토큰 목록을 전달합니다
            list(args),
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return 1, ""
    return completed.returncode, completed.stdout or ""


def read_terminal(handle: str, *, orca: OrcaRunner = run_orca) -> tuple[str, list[str]] | None:
    """`orca terminal read --json` 으로 (상태, 화면 줄) 을 읽습니다. 실패하면 None 입니다."""
    code, stdout = orca(["orca", "terminal", "read", "--terminal", handle, "--json"])
    if code != 0 or not stdout.strip():
        return None
    try:
        payload = json.loads(stdout)
    except ValueError:
        return None
    if not isinstance(payload, dict) or payload.get("ok") is False:
        return None
    terminal = (payload.get("result") or {}).get("terminal") or {}
    status = str(terminal.get("status") or "")
    tail = terminal.get("tail")
    if isinstance(tail, list):
        lines = [str(line) for line in tail]
    elif isinstance(tail, str):
        lines = tail.splitlines()
    else:
        lines = []
    return status, lines


def screen_digest(lines: Sequence[str]) -> str:
    """화면 끝부분의 해시를 만듭니다. 같은 화면이 반복되는지 판정하는 데 씁니다."""
    tail = "\n".join(line.rstrip() for line in list(lines)[-SCREEN_LINES:])
    # 무결성 판정이 아니라 화면 동일성 비교용이라 sha1 로 충분합니다.
    return hashlib.sha1(tail.encode("utf-8")).hexdigest()  # noqa: S324  # nosec B324


def looks_idle(lines: Sequence[str]) -> bool:
    """화면 끝이 입력 대기 프롬프트로 보이면 True 입니다."""
    tail = [line for line in list(lines)[-4:] if line.strip()]
    return any(any(marker in line for marker in PROMPT_MARKERS) for line in tail)


def find_log_result(lines: Sequence[str]) -> tuple[str, str] | None:
    """화면에서 배경 로그 경로를 찾아 그 로그의 결과 줄을 돌려줍니다.

    Windows 에서 경로 구분자가 다를 때를 대비해 Path 로 정규화한 뒤 문자열로
    돌려줍니다. 이렇게 하면 테스트에서 str(tmp_path / ...) 와 비교할 때
    플랫폼 네이티브 구분자(백슬래시)로 일치합니다.
    """
    seen: set[str] = set()
    for line in reversed(list(lines)):
        for match in LOG_PATH_RE.finditer(line):
            raw_path = match.group(1)
            if raw_path in seen:
                continue
            seen.add(raw_path)
            normalized_path = str(Path(raw_path))
            summary = find_summary(log_tail(Path(normalized_path)))
            if summary:
                return normalized_path, summary
    return None


def fetch_messages(terminal: str, *, orca: OrcaRunner = run_orca) -> list[dict]:
    """이 워커 터미널에 온 Orca 메시지를 조회합니다(읽음 처리하지 않는 --all).

    `orca orchestration check --all` 은 메시지를 handled 로 바꾸지 않으므로, 감시기가
    먼저 읽어도 워커의 `check` 가 본문을 잃지 않습니다.
    """
    code, stdout = orca(
        ["orca", "orchestration", "check", "--terminal", terminal, "--all", "--json"]
    )
    if code != 0 or not stdout.strip():
        return []
    try:
        payload = json.loads(stdout)
    except ValueError:
        return []
    if not isinstance(payload, dict) or payload.get("ok") is False:
        return []
    messages = (payload.get("result") or {}).get("messages")
    if not isinstance(messages, list):
        return []
    return [message for message in messages if isinstance(message, dict)]


def is_reply_to_worker(message: dict, terminal: str) -> bool:
    """워커에게 온(내가 보낸 것이 아닌) 메시지인지 판정합니다."""
    recipient = str(message.get("to") or message.get("to_handle") or "")
    sender = str(message.get("from") or message.get("from_handle") or "")
    if sender == terminal:
        return False
    return recipient == terminal


def resolve_report_path(task_id: str | None, worktree: Path) -> Path | None:
    """Capsule 의 report_path 를 읽어 절대 경로로 돌려줍니다. 없으면 None 입니다."""
    if not task_id:
        return None
    capsule = Path(worktree) / ".orca" / "capsules" / task_id / "capsule.yaml"
    try:
        text = capsule.read_text(encoding="utf-8")
    except OSError:
        return None
    match = CAPSULE_REPORT_RE.search(text)
    if match is None:
        return None
    raw = match.group(1).strip().strip('"').strip("'")
    if not raw:
        return None
    return Path(worktree) / raw


class StallSupervisor:
    """터미널 하나의 정체를 감시하고 깨웁니다."""

    def __init__(
        self,
        terminal: str,
        *,
        worktree: Path,
        log_path: Path | None = None,
        report_path: Path | None = None,
        poll_seconds: float = POLL_SECONDS,
        stall_threshold: int = STALL_THRESHOLD,
        max_wakes: int = MAX_WAKES,
        max_lifetime: float = MAX_LIFETIME_SECONDS,
        orca: OrcaRunner = run_orca,
        sleep_fn: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        parent_pid: int | None = None,
    ) -> None:
        self.terminal = terminal
        self.worktree = Path(worktree)
        self.log_path = (
            Path(log_path) if log_path is not None else self.worktree / DEFAULT_LOG_RELATIVE
        )
        self.report_path = Path(report_path) if report_path is not None else None
        self.poll_seconds = poll_seconds
        self.stall_threshold = max(1, int(stall_threshold))
        self.max_wakes = max(0, int(max_wakes))
        self.max_lifetime = max_lifetime
        self.orca = orca
        self.sleep_fn = sleep_fn
        self.clock = clock
        self.parent_pid = parent_pid
        self.started = clock()
        self.last_digest = ""
        self.same_count = 0
        self.woke_digest = ""
        self.wakes = 0
        self.forwarded: set[str] = set()

    def log(self, message: str) -> None:
        """감시 로그 한 줄을 남깁니다. 실패해도 감시를 멈추지 않습니다."""
        stamp = time.strftime("%Y-%m-%dT%H:%M:%S")
        try:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            with self.log_path.open("a", encoding="utf-8") as handle:
                handle.write(f"{stamp} {self.terminal} {message}\n")
        except OSError:
            return

    def build_wake_message(self, lines: Sequence[str]) -> str:
        """깨우기 문구를 조립합니다. 로그 결과가 있으면 그 줄을 함께 보냅니다."""
        found = find_log_result(lines)
        if found is None:
            return WAKE_GENERIC
        path, summary = found
        return WAKE_WITH_RESULT.format(log=path, summary=summary)

    def forward_pending_messages(self) -> int:
        """워커에게 온 코디네이터 답장을 터미널로 전달합니다(같은 메시지는 한 번만).

        orca ask 로 질문한 워커가 reply 를 받지 못하고 몇 시간 대기한 사례가 있어,
        감시기가 대신 조회해 본문을 터미널 입력으로 넣습니다. 반환값은 전달 건수입니다.
        """
        forwarded = 0
        for message in fetch_messages(self.terminal, orca=self.orca):
            message_id = str(message.get("id") or "")
            if not message_id or message_id in self.forwarded:
                continue
            if not is_reply_to_worker(message, self.terminal):
                continue
            body = str(message.get("body") or "").strip()
            if not body:
                continue
            subject = str(message.get("subject") or message.get("type") or "답장")
            text = REPLY_TEMPLATE.format(subject=subject, body=body)
            code, _stdout = self.send_text(text)
            if code != 0:
                break
            self.forwarded.add(message_id)
            forwarded += 1
        return forwarded

    def send_text(self, text: str) -> tuple[int, str]:
        """터미널 입력으로 텍스트를 넣고 엔터를 보냅니다."""
        return self.orca(
            [
                "orca",
                "terminal",
                "send",
                "--terminal",
                self.terminal,
                "--text",
                text,
                "--enter",
                "--json",
            ]
        )

    def poll(self) -> str:
        """한 번 점검하고 판정 문자열을 돌려줍니다."""
        if self.parent_pid is not None and os.getppid() != self.parent_pid:
            return STOP_PARENT_EXITED
        if self.clock() - self.started >= self.max_lifetime:
            return STOP_LIFETIME
        read = read_terminal(self.terminal, orca=self.orca)
        if read is None:
            return STOP_TERMINAL_GONE
        status, lines = read
        if status in EXITED_STATUSES:
            return STOP_TERMINAL_GONE
        digest = screen_digest(lines)
        if digest == self.last_digest:
            self.same_count += 1
        else:
            self.last_digest = digest
            self.same_count = 1
        # 정체는 마지막 명령의 종류(sleep 여부)와 무관하게 화면 해시가 3회 연속 같은지로 봅니다.
        # 2026-12-15 에는 sleep 없는 정체도 3건 있었습니다(의도만 쓰고 턴 종료, 명령 표시가
        # 3시간 멈춤, ask 답장을 받지 못해 대기).
        stalled = self.same_count >= self.stall_threshold
        idle = looks_idle(lines)
        if stalled and self.report_path is not None and self.report_path.is_file():
            return STOP_REPORT_READY
        if (stalled or idle) and self.forward_pending_messages():
            return MESSAGE_FORWARDED
        if not stalled:
            return PROGRESS
        if digest == self.woke_digest:
            return SKIPPED_DUPLICATE
        if self.wakes >= self.max_wakes:
            return STOP_MAX_WAKES
        code, _stdout = self.send_text(self.build_wake_message(lines))
        if code != 0:
            return WAKE_FAILED
        self.woke_digest = digest
        self.wakes += 1
        return WAKE_SENT

    def run(self, max_iterations: int | None = None) -> str:
        """점검·대기를 반복하고 종료 사유 문자열을 돌려줍니다."""
        self.log(
            f"start poll={self.poll_seconds:g}s threshold={self.stall_threshold} "
            f"max_wakes={self.max_wakes}"
        )
        decision = PROGRESS
        iterations = 0
        while max_iterations is None or iterations < max_iterations:
            decision = self.poll()
            self.log(f"poll {decision} wakes={self.wakes} same={self.same_count}")
            if decision.startswith("stop:"):
                break
            iterations += 1
            self.sleep_fn(self.poll_seconds)
        self.log(f"exit {decision}")
        return decision


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Cline 워커 정체 감시기")
    parser.add_argument("--terminal", required=True, help="감시할 워커 터미널 핸들")
    parser.add_argument("--worktree", type=Path, default=Path.cwd())
    parser.add_argument("--log", type=Path, default=None)
    parser.add_argument("--report", type=Path, default=None)
    parser.add_argument("--task-id", default=None)
    parser.add_argument("--poll-seconds", type=float, default=POLL_SECONDS)
    parser.add_argument("--stall-threshold", type=int, default=STALL_THRESHOLD)
    parser.add_argument("--max-wakes", type=int, default=MAX_WAKES)
    parser.add_argument("--max-runtime-seconds", type=float, default=MAX_LIFETIME_SECONDS)
    args = parser.parse_args(argv)

    report = (
        args.report if args.report is not None else resolve_report_path(args.task_id, args.worktree)
    )
    supervisor = StallSupervisor(
        args.terminal,
        worktree=args.worktree,
        log_path=args.log,
        report_path=report,
        poll_seconds=args.poll_seconds,
        stall_threshold=args.stall_threshold,
        max_wakes=args.max_wakes,
        max_lifetime=args.max_runtime_seconds,
        parent_pid=os.getppid(),
    )
    decision = supervisor.run()
    return 0 if decision.startswith("stop:") else 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except BaseException:  # 감시기 예외는 워커 터미널을 건드리지 않고 조용히 끝납니다
        raise SystemExit(0) from None
