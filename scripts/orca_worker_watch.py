"""
scripts/orca_worker_watch.py

활성 Orca 워커의 진척과 차단 상태를 한 번에 점검하거나 상시 감시합니다.

코디네이터가 Dispatch 후 감시를 잊지 않도록, 워커별 커밋 수·미커밋 변경 수와
터미널 화면의 차단 신호(신뢰 대화창, 설문, 인증 정체, 권한 요청)를 한 명령으로
모아 보여줍니다. 감시를 지침으로만 두면 지켜지지 않습니다. 2026-08-26 세션에서
워커가 CLI 설문 프롬프트에 막혀 있었고, 부팅이 'not signed in' 에서 멈춘 사례가
세 번 있었습니다.

사용법:
    # 1회 점검 (기본)
    uv run python scripts/orca_worker_watch.py
    uv run python scripts/orca_worker_watch.py --json

    # 상시 감시 루프 (차단이 나와도 종료하지 않음. dispatch 가 --respawn 과 함께 붙임)
    uv run python scripts/orca_worker_watch.py --watch
    uv run python scripts/orca_worker_watch.py --watch --interval 10 --max-iterations 30
    uv run python scripts/orca_worker_watch.py --watch --min-commits 1

종료 코드:
    0  모든 워커가 정상 진행 중이거나 감시 대상 없음, 또는 완료 조건(min-commits) 충족, 또는 최대 반복 완료
    1  1회 점검이거나 --max-iterations 가 있는 반복에서 차단 신호가 감지됨
    2  도구 오류

무제한 --watch (max-iterations 없음) 는 차단을 출력한 뒤에도 종료하지 않습니다.
한 워커의 회수 대기·승인 대기가 다른 워커 감시를 끊지 않게 하기 위함입니다.
"""

from __future__ import annotations

import argparse
import json
import logging
import re
import subprocess  # nosec B404  고정된 git·orca 명령만 실행하며 사용자 입력을 받지 않습니다
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

try:
    from scripts.orca_forbidden_artifacts import FORBIDDEN_PACKAGE_MANAGER_ARTIFACTS
except ModuleNotFoundError:
    _repo_root = Path(__file__).resolve().parent.parent
    if str(_repo_root) not in sys.path:
        sys.path.insert(0, str(_repo_root))
    from scripts.orca_forbidden_artifacts import FORBIDDEN_PACKAGE_MANAGER_ARTIFACTS

# 기본 주기 및 정체 후보 판정 기준 시간 (초 단위)
DEFAULT_INTERVAL_SECONDS: float = 10.0
DEFAULT_STALL_THRESHOLD_SECONDS: float = 300.0

# fallback 경로 재확인 설정 (상수로 주입 가능, 기본 간격 3초)
DEFAULT_FALLBACK_RECHECK_DELAY_SECONDS: float = 3.0
FALLBACK_RECHECK_DELAY_SECONDS: float = DEFAULT_FALLBACK_RECHECK_DELAY_SECONDS
FALLBACK_RECHECK_ENABLED: bool = True

# Antigravity 파일 편집/생성 승인 대화창 신호 상수 (단일 진실 원천)
FILE_EDIT_DIALOG_SIGNALS: tuple[str, ...] = (
    "Accept this file edit?",
    "Allow creation of this file?",
)

LOGGER = logging.getLogger(__name__)


def _decode_git_status_path(raw_path: str) -> str | None:
    """git status 의 C 스타일 인용 경로를 실제 경로 문자열로 복원합니다."""
    if not (raw_path.startswith('"') and raw_path.endswith('"')):
        return raw_path

    encoded = raw_path[1:-1]
    decoded = bytearray()
    index = 0
    escapes = {
        "a": b"\a",
        "b": b"\b",
        "f": b"\f",
        "n": b"\n",
        "r": b"\r",
        "t": b"\t",
        "v": b"\v",
        "\\": b"\\",
        '"': b'"',
    }
    try:
        while index < len(encoded):
            char = encoded[index]
            if char != "\\":
                decoded.extend(char.encode("utf-8"))
                index += 1
                continue
            index += 1
            if index >= len(encoded):
                raise ValueError("끝난 백슬래시")
            char = encoded[index]
            if char in escapes:
                decoded.extend(escapes[char])
                index += 1
                continue
            if char not in "01234567":
                raise ValueError(f"지원하지 않는 이스케이프: \\{char}")
            end = index + 1
            while end < len(encoded) and end < index + 3 and encoded[end] in "01234567":
                end += 1
            decoded.append(int(encoded[index:end], 8))
            index = end
        return decoded.decode("utf-8")
    except (UnicodeDecodeError, ValueError):
        LOGGER.warning("git status 경로를 디코딩하지 못해 건너뜁니다: %s", raw_path)
        return None


def find_forbidden_lockfiles(worktree: Path, status_lines: list[str]) -> list[str]:
    """git status 결과에서 워커 워크트리의 금지 산출물 경로를 반환합니다.

    워크트리 전체를 다시 순회하지 않고 collect()가 이미 실행한 git status 결과를
    재사용합니다. 따라서 gitignore 대상 산출물은 untracked 목록에 나오지 않아
    감시기 검출에서 빠질 수 있습니다. node_modules 아래 경로는 제외합니다.
    """
    if not worktree.is_dir():
        return []
    found: list[str] = []
    for line in status_lines:
        if not line.startswith("?? "):
            continue
        decoded_path = _decode_git_status_path(line[3:])
        if decoded_path is None:
            continue
        relative = Path(decoded_path)
        if "node_modules" in relative.parts:
            continue
        if relative.name in FORBIDDEN_PACKAGE_MANAGER_ARTIFACTS:
            found.append(relative.as_posix())
    return sorted(found)


def normalize_text(text: str) -> str:
    """대소문자와 공백(줄바꿈, 연속 공백)을 정규화합니다."""
    return " ".join(text.lower().split())


# 정체 신호 분류: prompt 는 키 입력으로 풀리는 승인 대기, failure 는 지시 재전송이 필요한 실패 정체.
BlockKind = str  # "prompt" | "failure" | "reclaim" | "answer_pending"

FAILURE_REDEPLOY_FIX = (
    "코디네이터가 동일 Task 지시를 재전송(dispatch)하거나 워커 터미널을 재기동하십시오"
)

# 터미널 화면에서 워커가 사람 개입을 기다리고 있음을 뜻하는 신호.
# 값은 (needle, 사유, 해제 방법, 분류) 이며 코디네이터가 바로 조치할 수 있게 적습니다.
BLOCK_SIGNALS: list[tuple[str, str, str, BlockKind]] = [
    # 실패 정체: 키 입력으로 풀리지 않음. detect_block 은 failure 를 prompt 보다 우선합니다.
    ("network error", "네트워크 오류로 턴 종료", FAILURE_REDEPLOY_FIX, "failure"),
    ("connection error", "네트워크 연결 오류", FAILURE_REDEPLOY_FIX, "failure"),
    ("fetch failed", "네트워크 요청 실패", FAILURE_REDEPLOY_FIX, "failure"),
    ("rate limit", "API rate limit", FAILURE_REDEPLOY_FIX, "failure"),
    ("http 429", "HTTP 429 rate limit", FAILURE_REDEPLOY_FIX, "failure"),
    ("error 429", "HTTP 429 rate limit", FAILURE_REDEPLOY_FIX, "failure"),
    ("status 429", "HTTP 429 rate limit", FAILURE_REDEPLOY_FIX, "failure"),
    ("status code 429", "HTTP 429 rate limit", FAILURE_REDEPLOY_FIX, "failure"),
    ("quota exceeded", "API quota 초과", FAILURE_REDEPLOY_FIX, "failure"),
    ("authentication failed", "인증 실패", FAILURE_REDEPLOY_FIX, "failure"),
    ("unauthorized", "인증 만료 또는 권한 없음", FAILURE_REDEPLOY_FIX, "failure"),
    ("token expired", "토큰 만료", FAILURE_REDEPLOY_FIX, "failure"),
    ("model not found", "모델을 찾을 수 없음", FAILURE_REDEPLOY_FIX, "failure"),
    ("upstream error", "업스트림 서버 오류", FAILURE_REDEPLOY_FIX, "failure"),
    ("http 502", "HTTP 502 업스트림 오류", FAILURE_REDEPLOY_FIX, "failure"),
    ("error 502", "HTTP 502 업스트림 오류", FAILURE_REDEPLOY_FIX, "failure"),
    ("status 502", "HTTP 502 업스트림 오류", FAILURE_REDEPLOY_FIX, "failure"),
    ("status code 502", "HTTP 502 업스트림 오류", FAILURE_REDEPLOY_FIX, "failure"),
    ("bad gateway", "HTTP 502 업스트림 오류", FAILURE_REDEPLOY_FIX, "failure"),
    # cmd 공급자 포화: 2026-11-04 z-ai/glm-5.3-flash 가 화면에 이 문구를 남기고 멈췄습니다.
    ("concurrent requests", "공급자 동시 요청 한도 초과", FAILURE_REDEPLOY_FIX, "failure"),
    ("reached its limit", "공급자 동시 요청 한도 초과", FAILURE_REDEPLOY_FIX, "failure"),
    ("http 500", "HTTP 500 서버 오류", FAILURE_REDEPLOY_FIX, "failure"),
    ("error 500", "HTTP 500 서버 오류", FAILURE_REDEPLOY_FIX, "failure"),
    ("status 500", "HTTP 500 서버 오류", FAILURE_REDEPLOY_FIX, "failure"),
    ("status code 500", "HTTP 500 서버 오류", FAILURE_REDEPLOY_FIX, "failure"),
    ("http 503", "HTTP 503 서비스 불가", FAILURE_REDEPLOY_FIX, "failure"),
    ("error 503", "HTTP 503 서비스 불가", FAILURE_REDEPLOY_FIX, "failure"),
    ("status 503", "HTTP 503 서비스 불가", FAILURE_REDEPLOY_FIX, "failure"),
    ("status code 503", "HTTP 503 서비스 불가", FAILURE_REDEPLOY_FIX, "failure"),
    # Cline(ClinePass) 정체: 2026-12-13 cline 3.0.76 패키지 문자열로 확인했습니다.
    # 화면 문구는 node_modules/@cline/cli-darwin-arm64/bin/cline 안의 TUI 렌더 코드가
    # 그대로 출력합니다(근거: docs/ops/orca_cline_tui_strings_20261213.md).
    (
        "clinepass limit reached",
        "ClinePass 구독 한도 소진",
        "모델을 바꾸거나 Cline 사용량 기반 과금으로 전환한 뒤 재기동하십시오. 키 입력으로 풀리지 않습니다",
        "failure",
    ),
    (
        "requires re-authentication",
        "Cline 인증 만료 (Cline account requires re-authentication)",
        "워커를 닫고 터미널에서 cline auth 로 재인증한 뒤 같은 Task 를 재전송하십시오",
        "failure",
    ),
    (
        "no access to clinepass subscription models yet",
        "ClinePass 구독 없음",
        "구독 상태를 확인하고 워커 모델을 다른 공급자로 바꿔 재기동하십시오",
        "failure",
    ),
    # 승인 대기: 키 입력으로 해제 가능
    (
        "Do you trust",
        "Antigravity 폴더 신뢰 대화창",
        "terminal send --enter --text '' (기본 선택이 신뢰)",
        "prompt",
    ),
    (
        "Trust this workspace",
        "Cursor 워크스페이스 신뢰 대화창",
        "terminal send --text 'a'",
        "prompt",
    ),
    (
        "not signed in",
        "Antigravity 부팅이 인증 단계에서 정체",
        "터미널을 닫고 재기동. --model 플래그 없이 agy 로 띄울 것",
        "prompt",
    ),
    (
        "How's the CLI experience",
        "CLI 만족도 설문 프롬프트",
        "terminal send --text '0' (Skip)",
        "prompt",
    ),
    (
        "Accept this file edit?",
        "Antigravity 파일 편집 승인 대화창",
        "화면을 읽고 승인 여부를 판단. shift+tab(ESC [ Z)으로 auto-approve 전환 가능",
        "prompt",
    ),
    (
        "Allow creation of this file?",
        "Antigravity 파일 생성 승인 대화창",
        "화면을 읽고 승인 여부를 판단. shift+tab(ESC [ Z)으로 auto-approve 전환 가능",
        "prompt",
    ),
    (
        "Allow this",
        "도구 실행 권한 요청",
        "화면을 읽고 승인 여부를 판단. shift+tab 으로 auto-approve 전환 가능",
        "prompt",
    ),
    ("Do you want to proceed", "진행 확인 프롬프트", "화면을 읽고 승인 여부를 판단", "prompt"),
    (
        "Run this command?",
        "명령 실행 승인 프롬프트",
        "화면을 읽고 승인 여부를 판단",
        "prompt",
    ),
    # Cline TUI 승인 대화창입니다. 렌더 코드(cline 3.0.76)가 제목 'Cline needs permission'
    # 과 본문 'Approve tool call?', 선택지 '[y] Approve' / '[n] Deny' 를 그립니다.
    # 근거는 위 Cline 실패 신호와 같은 evidence 파일입니다. Cline 은 --auto-approve 기본값이
    # true 라 이 대화창이 뜨는 경우는 auto-approve 가 꺼졌거나 보류된 도구가 있을 때입니다.
    (
        "Cline needs permission",
        "Cline 도구 승인 대화창",
        "화면을 읽고 [y] 로 승인하거나 [n] 으로 거부하십시오",
        "prompt",
    ),
    (
        "Approve tool call?",
        "Cline 도구 승인 대화창 (Approve tool call?)",
        "화면을 읽고 [y] 로 승인하거나 [n] 으로 거부하십시오",
        "prompt",
    ),
    # Command Code(cmd) CLI 는 확인 문구 대신 본문에 실행할 명령을 문장으로 적고
    # 번호 선택지를 띄웁니다. 표지는 orca_auto_approve.py 의 CMD_EXEC_MARKER 와 같습니다.
    (
        "Command Code needs to execute",
        "Command Code 도구 승인 대화창",
        "자동 승인 감시기가 보류한 명령일 수 있음. 터미널 끝을 읽고 승인 여부를 판단",
        "prompt",
    ),
]

# 재시도 횟수처럼 숫자가 가변이라 부분 문자열로 고정할 수 없는 실패 신호.
FAILURE_PATTERNS: list[tuple[re.Pattern[str], str, str, BlockKind]] = [
    (
        re.compile(r"\bfailed after \d+ attempts?\b"),
        "공급자 재시도 소진",
        FAILURE_REDEPLOY_FIX,
        "failure",
    ),
]

BLOCK_KIND_LABELS: dict[BlockKind, str] = {
    "answer_pending": "답변 대기",
    "prompt": "승인 대기",
    "failure": "실패 정체",
    "reclaim": "회수 대기",
}

PROMPT_BLOCK_NOTE = (
    "감시 신호와 실제 원인이 다를 수 있으니(네트워크 오류로 인한 턴 종료 등) "
    "터미널을 직접 확인하십시오"
)
FAILURE_BLOCK_NOTE = (
    "키 입력으로 풀리지 않습니다. 코디네이터가 Task 지시를 재전송(dispatch)해야 합니다"
)

ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


@dataclass
class WorkerState:
    name: str
    path: str
    branch: str
    commits: int
    dirty: int
    terminal: str | None = None
    blocked_reason: str | None = None
    blocked_fix: str | None = None
    blocked_kind: BlockKind | None = None
    blocked_source: str | None = None
    forbidden_lockfiles: list[str] = field(default_factory=list)
    stall_candidate: bool = False
    unchanged_seconds: float = 0.0
    time_budget_minutes: int | None = None
    elapsed_minutes: float | None = None
    time_budget_overrun: bool = False
    notes: list[str] = field(default_factory=list)

    @property
    def blocked(self) -> bool:
        return self.blocked_reason is not None

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "path": self.path,
            "branch": self.branch,
            "commits": self.commits,
            "dirty": self.dirty,
            "terminal": self.terminal,
            "blocked": self.blocked,
            "blocked_kind": self.blocked_kind,
            "blocked_reason": self.blocked_reason,
            "blocked_fix": self.blocked_fix,
            "blocked_source": self.blocked_source,
            "forbidden_lockfiles": list(self.forbidden_lockfiles),
            "stall_candidate": self.stall_candidate,
            "unchanged_seconds": round(self.unchanged_seconds, 1),
            "time_budget_minutes": self.time_budget_minutes,
            "elapsed_minutes": (
                round(self.elapsed_minutes, 1) if self.elapsed_minutes is not None else None
            ),
            "time_budget_overrun": self.time_budget_overrun,
            "notes": list(self.notes),
        }


def format_worker_state(s: WorkerState) -> list[str]:
    """워커 상태를 터미널 출력용 문자열 줄 목록으로 변환합니다."""
    lines: list[str] = []
    if s.blocked:
        kind_label = BLOCK_KIND_LABELS.get(s.blocked_kind or "", s.blocked_kind or "")
        mark = f"차단:{kind_label}"
    elif s.stall_candidate:
        mark = "정체후보"
    else:
        mark = "진행"
    lines.append(f"[{mark}] {s.name}  branch={s.branch}  commits={s.commits}  dirty={s.dirty}")
    if s.terminal:
        lines.append(f"        터미널: {s.terminal}")
    if s.time_budget_minutes is not None and s.elapsed_minutes is not None:
        overrun_mark = " 초과" if s.time_budget_overrun else ""
        lines.append(
            f"        시간 예산: {s.elapsed_minutes:.1f}분 / {s.time_budget_minutes}분{overrun_mark}"
        )
    if s.blocked:
        kind_label = BLOCK_KIND_LABELS.get(s.blocked_kind or "", s.blocked_kind or "")
        lines.append(f"        분류: {kind_label}")
        lines.append(f"        사유: {s.blocked_reason}")
        lines.append(f"        조치: {s.blocked_fix}")
        if s.blocked_source == "screen":
            lines.append("        근거: 화면")
        elif s.blocked_source == "stream_fallback":
            lines.append("        근거: 누적 출력 fallback (화면 아님, 2회 연속 관측)")
    for note in s.notes:
        lines.append(f"        참고: {note}")
    return lines


def _run(args: list[str], timeout: int = 30) -> str:
    try:
        # 호출부가 고정 인자 배열만 넘기고 shell 을 쓰지 않습니다.
        proc = subprocess.run(  # nosec B603 - 호출부가 넘긴 고정 인자 배열로 shell 없이 실행합니다
            args, capture_output=True, text=True, timeout=timeout
        )
        return proc.stdout
    except Exception:
        return ""


def list_worktrees(repo: Path) -> list[tuple[str, str, str]]:
    """(이름, 절대경로, 브랜치) 목록. 주 저장소는 제외합니다."""
    out = _run(["git", "-C", str(repo), "worktree", "list", "--porcelain"])
    entries: list[tuple[str, str, str]] = []
    path = branch = ""
    for line in out.splitlines():
        if line.startswith("worktree "):
            path = line.split(" ", 1)[1].strip()
        elif line.startswith("branch "):
            branch = line.split(" ", 1)[1].strip().replace("refs/heads/", "")
        elif not line.strip() and path:
            if Path(path).resolve() != repo.resolve():
                entries.append((Path(path).name, path, branch))
            path = branch = ""
    if path and Path(path).resolve() != repo.resolve():
        entries.append((Path(path).name, path, branch))
    return entries


def worktree_progress(
    path: str, base: str = "main", status_lines: list[str] | None = None
) -> tuple[int, int]:
    commits = _run(["git", "-C", path, "log", "--oneline", f"{base}..HEAD"])
    dirty = _run(["git", "-C", path, "status", "--short"])
    if status_lines is not None:
        status_lines.extend(dirty.splitlines())
    return (
        len([x for x in commits.splitlines() if x.strip()]),
        len([x for x in dirty.splitlines() if x.strip()]),
    )


# 차단 신호는 화면 끝부분에서만 찾습니다. 이미 승인하고 지나간 대화창이
# 스크롤백에 남아 있어, 전체를 훑으면 정상 작업 중인 워커를 차단으로 오판합니다.
TAIL_LINES = 15


def is_shell_default_title(title: Any) -> bool:
    """워커 터미널로 볼 근거가 없는 제목이면 True.

    셸 기본 제목(예: Terminal 1)과 제목이 없는 터미널이 여기 해당합니다. CLI 워커는
    코디네이터가 준 제목을 갖거나 CLI 가 제목을 갱신하므로, 제목이 비어 있다는 것은
    아무 명령 없이 열린 셸이라는 뜻입니다. 2026-08-28 에 실제로 제목이 없는 셸이
    같은 워크트리에 함께 있었고, 이를 워커 후보로 보면 핸들 정렬 우연에 따라
    엉뚱한 터미널이 선택됩니다.
    """
    if not isinstance(title, str) or not title.strip():
        return True
    return title.startswith("Terminal")


def select_worker_terminal(
    candidates: list[dict[str, Any]],
) -> tuple[dict[str, Any] | None, list[str]]:
    """후보 중 워커 터미널을 고릅니다. (선택 항목, note 목록)."""
    notes: list[str] = []
    if not candidates:
        return None, notes

    if len(candidates) == 1:
        return candidates[0], notes

    worker_likes = [c for c in candidates if not is_shell_default_title(c.get("title"))]
    if worker_likes:
        chosen = sorted(worker_likes, key=lambda c: str(c.get("handle") or ""))[0]
        handle = chosen.get("handle")
        notes.append(f"워크트리에 터미널 {len(candidates)}개. 선택: {handle}")
        return chosen, notes

    chosen = candidates[0]
    handle = chosen.get("handle")
    notes.append(
        f"워크트리에 터미널 {len(candidates)}개. 모두 셸 기본 제목이어서 첫 항목 사용: {handle}"
    )
    return chosen, notes


def terminal_map() -> dict[str, list[dict[str, Any]]]:
    """워크트리 경로 -> 터미널 후보 목록. orca 를 쓸 수 없으면 빈 딕셔너리."""
    raw = _run(["orca", "terminal", "list", "--json"], timeout=60)
    try:
        payload = json.loads(raw)
    except Exception:
        return {}
    result = payload.get("result") or {}
    terminals = result.get("terminals") or result.get("sessions") or []
    mapping: dict[str, list[dict[str, Any]]] = {}
    for item in terminals:
        path = item.get("worktreePath")
        if path:
            mapping.setdefault(str(path), []).append(item)
    return mapping


def read_terminal_screen(handle: str) -> tuple[str, str] | None:
    """orca terminal read --screen --json 을 호출하여 터미널의 렌더링된 화면을 조회합니다.

    반환값:
        (source, content) 튜플:
        - source: "screen", "screen-unavailable", "stream", 또는 "" (source 필드가 없는 경우)
        - content: 렌더링된 줄들을 개행으로 합친 텍스트 (ANSI escape 제거)
        호출 실패나 JSON 파싱 실패 시 None 을 반환합니다.
    """
    raw = _run(
        ["orca", "terminal", "read", "--terminal", handle, "--screen", "--json"],
        timeout=60,
    )
    if not raw:
        return None
    try:
        payload = json.loads(raw)
    except Exception:
        return None
    if not isinstance(payload, dict) or payload.get("ok") is False:
        return None
    term = (payload.get("result") or {}).get("terminal") or {}
    source = term.get("source")
    if source is None:
        source = ""
    tail = term.get("tail")
    if tail is None:
        return None
    content = "\n".join(str(line) for line in tail) if isinstance(tail, list) else str(tail)
    return str(source), ANSI_RE.sub("", content)


def read_terminal_stream_tail(handle: str, lines: int = TAIL_LINES) -> str:
    """터미널의 누적 스트림 출력의 마지막 N 줄을 읽습니다.

    기존 누적 출력 fallback 및 레거시 인터페이스를 보존합니다.
    """
    detail = ANSI_RE.sub("", _run(["orca", "terminal", "read", "--terminal", handle], timeout=60))
    return "\n".join(detail.splitlines()[-lines:])


def inspect_terminal_block(
    handle: str,
    worktree_path: str | None = None,
    repo: Path | None = None,
    sleep_func: Callable[[float], None] | None = None,
) -> tuple[tuple[str, str, BlockKind], str] | None:
    """워커 터미널의 차단 상태를 점검합니다.

    기본 경로는 렌더링된 화면(--screen)입니다.
    화면을 얻지 못할 때(screen-unavailable, source 부재, 호출 실패 등)만
    누적 출력으로 fallback 하되, 그때는 짧은 간격을 두고 2회 연속 지속을 요구합니다.

    반환값:
        ((reason, fix, kind), evidence_source) | None
        evidence_source: "screen" | "stream_fallback"
    """
    screen_res = read_terminal_screen(handle)
    if screen_res is not None:
        source, screen_content = screen_res
        if source == "screen":
            # 기본 경로: 렌더링된 화면만으로 detect_block 수행
            # 지나간 출력은 검사 대상이 아닙니다 (Fact 36).
            found = detect_block(screen_content, worktree_path=worktree_path, repo=repo)
            if found is not None:
                return found, "screen"
            return None

    # Fallback 경로: 화면을 얻지 못함 (screen-unavailable, source 부재, 호출 실패 등)
    if screen_res is not None and screen_res[1]:
        stream_tail_1 = "\n".join(screen_res[1].splitlines()[-TAIL_LINES:])
    else:
        stream_tail_1 = read_terminal_stream_tail(handle, lines=TAIL_LINES)

    found1 = detect_block(stream_tail_1, worktree_path=worktree_path, repo=repo)
    if found1 is None:
        # 신호가 없으면 재확인 호출을 하지 않습니다 (루프 지연 방지, Fact 54).
        return None

    # 1회 신호 관측 -> 2회 연속 지속 확인 (Fact 39)
    if not FALLBACK_RECHECK_ENABLED:
        return found1, "stream_fallback"

    do_sleep = sleep_func or time.sleep
    if FALLBACK_RECHECK_DELAY_SECONDS > 0:
        do_sleep(FALLBACK_RECHECK_DELAY_SECONDS)

    stream_tail_2 = read_terminal_stream_tail(handle, lines=TAIL_LINES)
    found2 = detect_block(stream_tail_2, worktree_path=worktree_path, repo=repo)
    if found2 is not None and found2[0] == found1[0]:
        return found2, "stream_fallback"

    return None


def strip_preamble(terminal_text: str) -> str:
    """Dispatch preamble 구간('=== CLI COMMANDS ===' ~ '=== TASK ===')을 제거합니다.

    화면에 표시된 지시문 템플릿이 차단 신호 탐지 대상이 되지 않도록 제외합니다.
    """
    return re.sub(
        r"[ \t]*=== CLI COMMANDS ===.*?(?:[ \t]*=== TASK ===[^\n]*\n?|$)",
        "",
        terminal_text,
        flags=re.DOTALL,
    )


def join_continuation_lines(text: str) -> list[str]:
    """백슬래시(\\)로 이어지는 여러 줄 명령을 하나의 논리적 줄로 합칩니다."""
    raw_lines = text.splitlines()
    joined_lines: list[str] = []
    accum: list[str] = []
    for line in raw_lines:
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.endswith("\\"):
            accum.append(stripped[:-1].rstrip())
        else:
            if accum:
                accum.append(stripped)
                joined_lines.append(" ".join(accum))
                accum = []
            else:
                joined_lines.append(stripped)
    if accum:
        joined_lines.append(" ".join(accum))
    return joined_lines


def is_placeholder_value(val: str) -> bool:
    """꺾쇠 자리표시자(<...>) 형태인지 확인합니다."""
    return bool(re.search(r"<[^>]+>", val))


def is_placeholder_command(cmd: str) -> bool:
    """명령 문자열에 꺾쇠 자리표시자(<...>)가 포함되어 템플릿/예시 명령인지 확인합니다."""
    return bool(re.search(r"<[^>]+>", cmd))


def is_worker_done_signal_line(line: str) -> bool:
    """줄이 실제 worker_done 전송 명령이나 완료 신호인지 판별합니다.

    일반 대화나 작업 설명에 'worker_done' 단어가 포함된 경우를 오탐하지 않습니다.
    """
    line_lower = line.lower()
    return bool(
        re.search(r"--type[=\s]+[\"']?worker_done[\"']?", line_lower)
        or re.search(r'["\']?type["\']?\s*:\s*["\']worker_done["\']', line_lower)
        or "worker_done_guard" in line_lower
        or ("send" in line_lower and "worker_done" in line_lower)
    )


def check_worker_done_report(
    terminal_text: str,
    worktree_path: str | None = None,
    repo: Path | None = None,
) -> tuple[str, str, BlockKind] | None:
    """worker_done 전송/완료 신호가 있으나 reportPath 가 없거나 보고 파일이 존재하지 않는 경우 차단으로 판정합니다.

    입력 텍스트(terminal_text)는 렌더링된 화면 또는 누적 스트림 출력일 수 있습니다.
    """
    cleaned_text = strip_preamble(terminal_text)
    norm = normalize_text(cleaned_text)
    if "worker_done" not in norm and "orchestration send" not in norm:
        return None

    # 줄 바꿈 백슬래시(\) 연결 후 분리
    lines = join_continuation_lines(cleaned_text)
    done_lines = [line for line in lines if is_worker_done_signal_line(line)]
    if not done_lines:
        return None

    # 꺾쇠 자리표시자(<...>)를 포함한 템플릿/예시 명령은 제외
    real_done_lines = [line for line in done_lines if not is_placeholder_command(line)]
    if not real_done_lines:
        return None

    # report_path / --report-path / reportPath 탐색
    target_path = None
    for line in real_done_lines:
        m_flag = re.search(
            r"--report(?:-path)?\s+(?:\"([^\"]+)\"|'([^']+)'|([^\s\"']+))",
            line,
        )
        if m_flag:
            val = (m_flag.group(1) or m_flag.group(2) or m_flag.group(3)).strip()
            if not is_placeholder_value(val):
                target_path = val
                break
        m_json = re.search(r'["\']?report(?:_p|P)ath["\']?\s*:\s*["\']([^"\']+)["\']', line)
        if m_json:
            val = m_json.group(1).strip()
            if not is_placeholder_value(val):
                target_path = val
                break

    if not target_path:
        return (
            "worker_done 완료 메시지에 reportPath 가 누락됨",
            "worker_done_guard 를 통해 report_path 를 지정하여 전송하십시오",
            "failure",
        )

    # 보고 파일 존재 여부 확인
    base_dir = Path(worktree_path) if worktree_path else (repo or Path.cwd())
    resolved_file = Path(target_path)
    if not resolved_file.is_absolute():
        resolved_file = base_dir / resolved_file

    if not resolved_file.is_file():
        return (
            f"worker_done 보고 파일이 존재하지 않음 ({target_path})",
            f"보고 JSON 파일({target_path})을 생성한 후 worker_done_guard 로 전송하십시오",
            "failure",
        )

    return None


def detect_block(
    terminal_text: str,
    worktree_path: str | None = None,
    repo: Path | None = None,
) -> tuple[str, str, BlockKind] | None:
    """터미널 텍스트(화면 또는 누적 스트림 출력)에서 워커 차단 신호를 탐지합니다."""
    cleaned_text = strip_preamble(terminal_text)
    done_block = check_worker_done_report(cleaned_text, worktree_path, repo)
    if done_block:
        return done_block

    norm_text = normalize_text(cleaned_text)
    # 숫자가 가변인 실패 신호를 먼저 봅니다. failure 우선 규칙을 유지합니다.
    for pattern, reason, fix, kind in FAILURE_PATTERNS:
        if kind == "failure" and pattern.search(norm_text):
            return reason, fix, kind
    prompt_match: tuple[str, str, BlockKind] | None = None
    for needle, reason, fix, kind in BLOCK_SIGNALS:
        if normalize_text(needle) not in norm_text:
            continue
        match = (reason, fix, kind)
        if kind == "failure":
            return match
        if prompt_match is None:
            prompt_match = match
    return prompt_match


def update_history(
    states: list[WorkerState],
    history: dict[str, dict[str, Any]],
    now: float,
    stall_threshold: float = DEFAULT_STALL_THRESHOLD_SECONDS,
) -> None:
    """워커 상태 목록의 변화 이력을 갱신하고 정체 후보 여부를 판정합니다."""
    for s in states:
        key = s.path or s.name
        entry = history.get(key)
        if entry is None:
            history[key] = {
                "commits": s.commits,
                "dirty": s.dirty,
                "last_change_time": now,
                "first_seen_time": now,
            }
            s.unchanged_seconds = 0.0
        else:
            if s.commits != entry["commits"] or s.dirty != entry["dirty"]:
                entry["commits"] = s.commits
                entry["dirty"] = s.dirty
                entry["last_change_time"] = now
                s.unchanged_seconds = 0.0
            else:
                s.unchanged_seconds = max(0.0, now - entry["last_change_time"])

        if s.unchanged_seconds >= stall_threshold and not s.blocked:
            s.stall_candidate = True
            stall_sec = int(s.unchanged_seconds)
            stall_note = (
                f"정체 후보: {stall_sec}초 동안 커밋/미커밋 변화가 없습니다 "
                f"(임계값 {int(stall_threshold)}초). 터미널을 확인하십시오"
            )
            s.notes = [n for n in s.notes if not n.startswith("커밋 0 · 미커밋 0")]
            if stall_note not in s.notes:
                s.notes.append(stall_note)


def collect_lingering_sessions() -> list[dict[str, Any]]:
    """완료 세션 잔류 목록을 돌려줍니다.

    `collect()` 안에서 직접 import 하고 부르면 **테스트가 대체할 지점이 없습니다.**
    그 결과 `list_worktrees` 를 mock 한 단위 테스트가 실제 Orca 런타임에 붙어,
    개발 머신에 워크트리가 몇 개 열려 있느냐에 따라 통과 여부가 갈렸습니다
    (2026-09-01 실측: `assert 1 == 4`, 워크트리를 줄이면 `assert 1 == 2`).
    CI 는 워크트리가 없어 통과하므로 로컬에서만 깨져 더 헷갈립니다.

    모듈 수준 함수로 두면 단위 테스트가 이 이름 하나만 대체하면 됩니다.
    """
    try:
        from scripts.orca_settled_session_audit import audit_lingering_sessions
    except (ModuleNotFoundError, ImportError):
        from orca_settled_session_audit import audit_lingering_sessions
    return audit_lingering_sessions().get("lingering") or []


def collect_unanswered_questions(limit: int = 60) -> list[dict[str, Any]]:
    """코디네이터 답변을 기다리는 question·escalation 을 돌려줍니다.

    **화면 신호만으로는 이 차단을 잡을 수 없습니다.** 2026-09-03 에 cursor 워커가
    `orca orchestration ask` 로 7분 40초 동안 막혀 있었는데, 화면에는 CLI 마다 다른
    문구("Waiting ... for shell")만 나오고 git 상태는 미커밋이 늘고 있어 정상 진행으로
    보였습니다. 코디네이터의 `check` 배달 소진에도 그 질문이 나오지 않아, 결국
    사용자가 먼저 발견했습니다.

    답변 여부는 화면이 아니라 기록으로 판정합니다. 답변 메시지는 원 질문의 id 를
    `thread_id` 로 가리키므로, 스레드에 답이 없는 질문이 곧 차단입니다.
    """
    raw = _run(["orca", "orchestration", "inbox", "--limit", str(limit), "--full", "--json"])
    if not raw:
        return []
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        return []
    result = payload.get("result") or {}
    messages = result.get("messages") or result.get("items") or []
    if not isinstance(messages, list):
        return []

    answered_threads = {
        str(m.get("thread_id"))
        for m in messages
        if isinstance(m, dict) and m.get("thread_id") not in (None, "None", "")
    }
    pending: list[dict[str, Any]] = []
    for m in messages:
        if not isinstance(m, dict):
            continue
        if m.get("type") not in ("question", "escalation"):
            continue
        msg_id = str(m.get("id") or "")
        if not msg_id or msg_id in answered_threads:
            continue
        pending.append(
            {
                "id": msg_id,
                "type": m.get("type"),
                "from_handle": m.get("from_handle") or "",
                "subject": m.get("subject") or "",
                "body": (m.get("body") or "")[:200],
                "created_at": m.get("created_at") or "",
            }
        )
    return pending


def _parse_capsule_time_budget(capsule_path: Path) -> int | None:
    try:
        text = capsule_path.read_text(encoding="utf-8")
    except OSError:
        return None
    for line in text.splitlines():
        if not line.startswith("time_budget_minutes:"):
            continue
        raw = line.split(":", 1)[1].strip().strip("\"'")
        if not raw.isdigit():
            return None
        value = int(raw)
        return value if value > 0 else None
    return None


def load_worktree_budgets(
    repo: Path, worktree_paths: set[Path] | None = None
) -> dict[Path, tuple[int, float]]:
    """워크트리별 (예산 분, 시작 시각) 을 Capsule 과 Dispatch 근거에서 읽습니다.

    비감독 Dispatch 영수증과 worker-start 로 띄운 감독 워커의 Orca dispatch
    기록을 모두 읽습니다. Capsule 에 time_budget_minutes 키가 없는 기존 Task 는
    건너집니다. Orca 조회가 실패하거나 형식이 달라도 예산 표시만 생략합니다.
    """
    root = Path(repo)
    budgets: dict[Path, tuple[int, float]] = {}

    def consider(worktree_path: Path, budget: int, started_at: float) -> None:
        previous = budgets.get(worktree_path)
        if previous is None or started_at >= previous[1]:
            budgets[worktree_path] = (budget, started_at)

    receipt_files: list[Path] = []
    receipt_files.extend((root / ".orca" / "dispatch_receipts").glob("*.json"))
    capsule_dir = root / ".orca" / "capsules"
    if capsule_dir.is_dir():
        receipt_files.extend(capsule_dir.glob("*/dispatch_receipt.json"))
    for receipt_path in receipt_files:
        try:
            record = json.loads(receipt_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(record, dict):
            continue
        task_id = str(record.get("task_id") or "").strip()
        worktree = str(record.get("worktree") or record.get("worktree_path") or "").strip()
        started_at = record.get("started_at")
        if not task_id or not worktree or not isinstance(started_at, (int, float)):
            continue
        candidates = [
            root / ".orca" / "capsules" / task_id / "capsule.yaml",
            Path(worktree) / ".orca" / "capsules" / task_id / "capsule.yaml",
            receipt_path.parent / "capsule.yaml",
        ]
        budget: int | None = None
        for candidate in candidates:
            if candidate.is_file():
                budget = _parse_capsule_time_budget(candidate)
                if budget is not None:
                    break
        if budget is None:
            continue
        consider(Path(worktree).resolve(), budget, float(started_at))

    try:
        orca_entries = _load_orca_worktree_budgets(root, worktree_paths)
    except Exception:
        orca_entries = []
    for worktree_path, budget, started_at in orca_entries:
        consider(worktree_path, budget, started_at)
    return budgets


ORCA_QUERY_TIMEOUT_SECONDS = 5
TASK_ID_DIRECTORY_RE = re.compile(r"^task_[0-9a-f]{12}$")
INACTIVE_WORKER_STATES = frozenset(
    {
        "stopped",
        "succeeded",
        "failed",
        "completed",
        "exited",
        "cancelled",
        "canceled",
        "archived",
    }
)


def _read_orca_json(args: list[str]) -> Any:
    try:
        out = _run(args, timeout=ORCA_QUERY_TIMEOUT_SECONDS)
    except Exception:
        return None
    if not out:
        return None
    try:
        return json.loads(out)
    except ValueError:
        return None


def _is_in_progress_worker(worker: dict[str, Any]) -> bool:
    state = str(worker.get("state") or "").strip().lower()
    if state in INACTIVE_WORKER_STATES:
        return False
    outcome = str(worker.get("outcome") or "").strip().lower()
    if outcome == "in_progress":
        return True
    if state in {"dispatched", "ready", "running", "starting", "active"}:
        return True
    liveness = str(worker.get("liveness") or "").strip().lower()
    return liveness == "live"


def _worktree_from_workspace(workspace: Any) -> Path | None:
    if not isinstance(workspace, str) or "::" not in workspace:
        return None
    _, _, raw_path = workspace.partition("::")
    raw_path = raw_path.strip()
    if not raw_path:
        return None
    path = Path(raw_path)
    if not path.is_absolute():
        return None
    return path.resolve()


def _parse_orca_dispatched_at(raw: Any) -> float | None:
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)  # noqa: UP017 - Python 3.9 호환
    return parsed.timestamp()


def _find_task_budget(root: Path, worktree_path: Path, task_id: str) -> int | None:
    for candidate in (
        Path(root) / ".orca" / "capsules" / task_id / "capsule.yaml",
        worktree_path / ".orca" / "capsules" / task_id / "capsule.yaml",
    ):
        if candidate.is_file():
            budget = _parse_capsule_time_budget(candidate)
            if budget is not None:
                return budget
    return None


def _load_orca_worktree_budgets(
    root: Path, worktree_paths: set[Path] | None = None
) -> list[tuple[Path, int, float]]:
    entries: list[tuple[Path, int, float]] = []
    seen: set[tuple[str, Path]] = set()

    def add_entry(worktree_path: Path, task_id: str, budget: int) -> None:
        key = (task_id, worktree_path)
        if key in seen:
            return
        seen.add(key)
        detail = _read_orca_json(
            ["orca", "orchestration", "dispatch-show", "--task", task_id, "--json"]
        )
        if not isinstance(detail, dict):
            return
        detail_result = detail.get("result")
        dispatch = detail_result.get("dispatch") if isinstance(detail_result, dict) else None
        if not isinstance(dispatch, dict):
            return
        status = dispatch.get("status")
        if status is not None and str(status).strip().lower() != "dispatched":
            return
        started_at = _parse_orca_dispatched_at(dispatch.get("dispatched_at"))
        if started_at is None:
            return
        entries.append((worktree_path, budget, started_at))

    payload = _read_orca_json(["orca", "orchestration", "worker-list", "--json"])
    result = payload.get("result") if isinstance(payload, dict) else None
    workers = result.get("workers") if isinstance(result, dict) else None
    if isinstance(workers, list):
        for worker in workers:
            if not isinstance(worker, dict) or not _is_in_progress_worker(worker):
                continue
            task_id = str(worker.get("taskId") or "").strip()
            worktree_path = _worktree_from_workspace(worker.get("workspace"))
            if not task_id or worktree_path is None:
                continue
            if worktree_paths is not None and worktree_path not in worktree_paths:
                continue
            budget = _find_task_budget(root, worktree_path, task_id)
            if budget is None:
                continue
            add_entry(worktree_path, task_id, budget)

    # worker-list 는 호출한 터미널에 묶인 Run 만 돌려주므로, 다른 Run 의
    # worker-start 워커는 감시 대상 워크트리의 Capsule 에서 찾는다.
    for worktree_path in sorted(worktree_paths or ()):
        capsules_dir = worktree_path / ".orca" / "capsules"
        if not capsules_dir.is_dir():
            continue
        try:
            capsule_dirs = sorted(capsules_dir.iterdir())
        except OSError:
            continue
        for capsule_dir in capsule_dirs:
            if not TASK_ID_DIRECTORY_RE.match(capsule_dir.name) or not capsule_dir.is_dir():
                continue
            capsule_path = capsule_dir / "capsule.yaml"
            if not capsule_path.is_file():
                continue
            budget = _parse_capsule_time_budget(capsule_path)
            if budget is None:
                continue
            add_entry(worktree_path, capsule_dir.name, budget)
    return entries


def collect(
    repo: Path,
    base: str = "main",
    history: dict[str, dict[str, Any]] | None = None,
    now: float | None = None,
    stall_threshold: float = DEFAULT_STALL_THRESHOLD_SECONDS,
    sleep_func: Callable[[float], None] | None = None,
) -> list[WorkerState]:
    terminals = terminal_map()
    states: list[WorkerState] = []
    worktrees = list_worktrees(repo)
    budgets = load_worktree_budgets(repo, {Path(path).resolve() for _, path, _ in worktrees})
    current_time = time.time() if now is None else now
    for name, path, branch in worktrees:
        status_lines: list[str] = []
        commits, dirty = worktree_progress(path, base, status_lines)
        state = WorkerState(name=name, path=path, branch=branch, commits=commits, dirty=dirty)
        budget_info = budgets.get(Path(path).resolve())
        if budget_info is not None:
            budget_minutes, started_at = budget_info
            elapsed_minutes = max(0.0, (current_time - started_at) / 60.0)
            state.time_budget_minutes = budget_minutes
            state.elapsed_minutes = elapsed_minutes
            state.time_budget_overrun = elapsed_minutes > budget_minutes
            if state.time_budget_overrun:
                state.notes.append("시간 예산 초과: 워커는 현황을 보고하고 계속 진행합니다")
        state.forbidden_lockfiles = find_forbidden_lockfiles(Path(path), status_lines)
        if state.forbidden_lockfiles:
            state.notes.append(
                "경고: 금지된 패키지 관리자 산출물 "
                f"{len(state.forbidden_lockfiles)}건 감지 "
                f"({', '.join(state.forbidden_lockfiles)})"
            )
        candidates = terminals.get(path, [])
        info, select_notes = select_worker_terminal(candidates)
        state.notes.extend(select_notes)
        if info:
            state.terminal = info.get("handle")
            if state.terminal:
                blocked_res = inspect_terminal_block(
                    state.terminal,
                    worktree_path=path,
                    repo=repo,
                    sleep_func=sleep_func,
                )
                if blocked_res:
                    found, evidence_source = blocked_res
                    state.blocked_reason, state.blocked_fix, state.blocked_kind = found
                    state.blocked_source = evidence_source
                    if evidence_source == "stream_fallback":
                        state.notes.append(
                            "차단 근거: 화면 미제공으로 인한 누적 출력 fallback (2회 연속 관측)"
                        )
                    if state.blocked_kind == "failure":
                        state.notes.append(FAILURE_BLOCK_NOTE)
                    else:
                        state.notes.append(PROMPT_BLOCK_NOTE)
        else:
            state.notes.append(
                "연결된 터미널이 없습니다. 워커가 종료됐거나 아직 기동되지 않았습니다"
            )
        if commits == 0 and dirty == 0 and not state.blocked:
            state.notes.append(
                "커밋 0 · 미커밋 0. 조사 단계이거나 정체일 수 있으니 터미널을 확인하십시오"
            )
        states.append(state)

    try:
        lingering = collect_lingering_sessions()
    except Exception:
        lingering = []
    lingering_by_handle = {item.get("handle"): item for item in lingering if item.get("handle")}
    for state in states:
        item = lingering_by_handle.get(state.terminal or "")
        if not item:
            continue
        state.blocked_reason = (
            f"completed Task {item.get('task_id')} 의 워커 터미널이 아직 열려 있습니다"
        )
        state.blocked_fix = (
            "worker-release 후 terminal close 로 회수하고, 병합된 워크트리만 제거하십시오"
        )
        state.blocked_kind = "reclaim"
    seen_handles = {s.terminal for s in states if s.terminal}
    for item in lingering:
        handle = item.get("handle") or ""
        if handle in seen_handles:
            continue
        extra = WorkerState(
            name=item.get("task_id") or "settled-session",
            path="",
            branch="",
            commits=0,
            dirty=0,
            terminal=handle,
            blocked_reason=(
                f"completed Task {item.get('task_id')} 의 워커 터미널이 아직 열려 있습니다"
            ),
            blocked_fix=(
                "worker-release 후 terminal close 로 회수하고, 병합된 워크트리만 제거하십시오"
            ),
            blocked_kind="reclaim",
        )
        states.append(extra)

    try:
        pending_questions = collect_unanswered_questions()
    except Exception:
        pending_questions = []
    # 살아 있는 터미널의 질문만 차단입니다. 종료된 워커의 질문은 답해도 도착하지
    # 않으므로 조치 대상이 아니고, 남겨 두면 매 순회마다 오탐으로 뜹니다.
    # thread_id 로 답을 걸지 않은 옛 회신(send --type status)도 여기서 걸러집니다.
    live_handles = {
        info.get("handle")
        for infos in terminals.values()
        for info in infos
        if isinstance(info, dict) and info.get("handle")
    }
    pending_by_handle: dict[str, dict[str, Any]] = {}
    for item in pending_questions:
        handle = str(item.get("from_handle") or "")
        if handle and handle in live_handles and handle not in pending_by_handle:
            pending_by_handle[handle] = item
    for state in states:
        item = pending_by_handle.pop(state.terminal or "", None)
        if not item:
            continue
        # 답변 대기는 실패 정체나 회수 대기보다 먼저 풀어야 합니다. 워커가 그 자리에서
        # 멈춰 있고, 코디네이터의 한 번의 reply 로 즉시 재개되기 때문입니다.
        state.blocked_reason = (
            f"{item.get('type')} 에 코디네이터 답변이 없습니다: {item.get('subject')}"
        )
        state.blocked_fix = (
            f"orca orchestration reply --id {item.get('id')} --run <run_id> --body '<답변>'"
        )
        state.blocked_kind = "answer_pending"
        state.notes.append(f"질문 요지: {item.get('body')}")
    for handle, item in pending_by_handle.items():
        states.append(
            WorkerState(
                name=item.get("id") or "unanswered",
                path="",
                branch="",
                commits=0,
                dirty=0,
                terminal=handle,
                blocked_reason=(
                    f"{item.get('type')} 에 코디네이터 답변이 없습니다: {item.get('subject')}"
                ),
                blocked_fix=(
                    f"orca orchestration reply --id {item.get('id')} --run <run_id> --body '<답변>'"
                ),
                blocked_kind="answer_pending",
            )
        )

    if history is not None:
        current_time = time.time() if now is None else now
        update_history(states, history, current_time, stall_threshold)

    return states


def watch_loop(
    repo: Path,
    base: str = "main",
    interval: float = DEFAULT_INTERVAL_SECONDS,
    max_iterations: int | None = 1,
    min_commits: int | None = None,
    stall_threshold: float = DEFAULT_STALL_THRESHOLD_SECONDS,
    json_output: bool = False,
    time_func: Callable[[], float] | None = None,
    sleep_func: Callable[[float], None] | None = None,
) -> int:
    """워커 상태를 주기적으로 감시하고 차단 또는 완료 조건을 판정합니다."""
    get_time = time_func or time.time
    do_sleep = sleep_func or time.sleep

    history: dict[str, dict[str, Any]] = {}
    prev_signatures: dict[str, tuple[Any, ...]] = {}
    iteration = 0

    while True:
        now = get_time()
        states = collect(
            repo,
            base=base,
            history=history,
            now=now,
            stall_threshold=stall_threshold,
            sleep_func=do_sleep,
        )
        if history and not any(s.unchanged_seconds > 0 or s.stall_candidate for s in states):
            update_history(states, history, now, stall_threshold)

        current_signatures = {
            s.path or s.name: (
                s.name,
                s.branch,
                s.commits,
                s.dirty,
                s.terminal,
                s.blocked,
                s.blocked_kind,
                s.blocked_reason,
                s.blocked_source,
                tuple(s.forbidden_lockfiles),
                s.stall_candidate,
                s.time_budget_minutes,
                s.time_budget_overrun,
            )
            for s in states
        }

        has_changes = iteration == 0 or current_signatures != prev_signatures

        if has_changes:
            if json_output:
                print(json.dumps([s.as_dict() for s in states], ensure_ascii=False, indent=2))
            else:
                if iteration == 0:
                    if not states:
                        print("감시 대상 워커 워크트리가 없습니다.")
                    for s in states:
                        for line in format_worker_state(s):
                            print(line)
                else:
                    for s in states:
                        key = s.path or s.name
                        if (
                            key not in prev_signatures
                            or prev_signatures[key] != current_signatures[key]
                        ):
                            for line in format_worker_state(s):
                                print(line)

        prev_signatures = current_signatures

        # 1. 차단 신호: 1회 점검과 --max-iterations 가 있는 반복만 즉시 종료한다.
        # 무제한 --watch 는 출력만 하고 계속 돈다. 한 워커의 회수 대기·승인 대기가
        # 프로세스를 죽여 다른 워커 감시가 끊기는 일을 막는다.
        if any(s.blocked for s in states) and max_iterations is not None:
            return 1

        # 2. 지정된 최소 커밋 수 도달 완료 조건 충족 시 정상 종료
        if min_commits is not None and states and all(s.commits >= min_commits for s in states):
            return 0

        # 3. 최대 반복 횟수 도달 확인
        iteration += 1
        if max_iterations is not None and iteration >= max_iterations:
            return 1 if any(s.blocked for s in states) else 0

        do_sleep(interval)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Orca 워커 진척·차단 감시")
    parser.add_argument("--repo", type=Path, default=Path.cwd(), help="주 저장소 경로")
    parser.add_argument("--base", default="main", help="진척 비교 기준 브랜치")
    parser.add_argument("--json", action="store_true", help="기계 판독 출력")
    parser.add_argument("--watch", action="store_true", help="상시 감시 모드 활성화")
    parser.add_argument(
        "--respawn",
        action="store_true",
        help="무제한 --watch 가 비정상 종료하면 재기동한다. dispatch 부착 경로가 붙인다",
    )
    parser.add_argument(
        "--interval",
        "--interval-sec",
        dest="interval",
        type=float,
        default=None,
        help="감시 주기 (초 단위, 기본 10초)",
    )
    parser.add_argument(
        "--max-iterations",
        "--max-iter",
        dest="max_iterations",
        type=int,
        default=None,
        help="최대 감시 반복 횟수 (기본: 1회, --watch 시 무제한)",
    )
    parser.add_argument(
        "--min-commits",
        type=int,
        default=None,
        help="모든 워크트리가 도달해야 하는 최소 커밋 수 (도달 시 0 종료)",
    )
    parser.add_argument(
        "--stall-threshold",
        "--stall-sec",
        dest="stall_threshold",
        type=float,
        default=DEFAULT_STALL_THRESHOLD_SECONDS,
        help="정체 후보 판정 기준 시간(초, 기본 300초)",
    )
    args = parser.parse_args(argv)

    if (
        args.watch
        or args.interval is not None
        or args.min_commits is not None
        or args.max_iterations is not None
    ):
        max_iterations = args.max_iterations
        interval = args.interval if args.interval is not None else DEFAULT_INTERVAL_SECONDS
    else:
        max_iterations = 1
        interval = DEFAULT_INTERVAL_SECONDS

    stall_threshold = args.stall_threshold
    unbounded = bool(args.watch and max_iterations is None)
    respawn = bool(args.respawn and unbounded)

    while True:
        try:
            code = watch_loop(
                repo=args.repo,
                base=args.base,
                interval=interval,
                max_iterations=max_iterations,
                min_commits=args.min_commits,
                stall_threshold=stall_threshold,
                json_output=args.json,
            )
        except KeyboardInterrupt:
            return 0
        except Exception as exc:
            print(f"감시 실패: {exc}", file=sys.stderr)
            code = 2
        if not respawn or code == 0:
            return code
        print(
            f"상시 감시기가 종료 코드 {code} 로 끝나 재기동합니다",
            file=sys.stderr,
        )
        time.sleep(interval)


if __name__ == "__main__":
    raise SystemExit(main())
