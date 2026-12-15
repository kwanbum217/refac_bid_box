"""Cline CLI(ClinePass 구독) 워커를 Orca 감독 경로에 붙이는 런처.

Cline CLI 3.0.76 을 Orca 워커로 씁니다. 터미널을 런처를 명령으로 지정해 먼저 만들고,
런처는 preamble 파일이 나타날 때까지 기다렸다가 cline -i(TUI) 로 기동합니다.
계약(인자, preamble 대기, 역할별 고지문, os.execvpe 인계)은
scripts/orca_opencode_launch.py 와 같으며 공통 부분은 그 모듈 대신
scripts/orca_worker_launch_common.py 의 함수를 재사용합니다.

    orca terminal create --worktree path:<워크트리> --title "<섹션명>" \\
      --command "uv run python scripts/orca_cline_launch.py \\
        --model cline-pass/deepseek-v4.1-flash-1017 --role builder"
    orca orchestration dispatch --task <task_id> --to <handle> --return-preamble --json

공급자는 cline-pass 로 고정합니다(OpenCode Go 월간 한도 소진 뒤 사용자 결정
2026-12-13). --model 은 CLINE_PASS_MODELS 허용 목록만 받습니다. Cline CLI 는 모르는
모델 ID 도 기동 시점에는 받아들이고 호출 시점에 실패하므로 런처가 먼저 거부합니다.
--thinking 은 CLI 가 받는 none|low|medium|high|xhigh 중에서 고르되, 모델별
reasoningOptions(cline 3.0.76 패키지 카탈로그)에 없는 값은 조용히 버리지 않고
거부합니다. 생략하면 high 이고, high 를 지원하지 않는 모델은 값을 요구합니다.

워크트리 밖 실행은 거부합니다. 런처는 current working directory 가 연결 워크트리
(git worktree add 로 만든 격리 트리) 안에 있어야 기동하며, 주 작업 트리나 git 저장소
밖에서는 즉시 종료 코드 2 로 끝납니다. Cline 에는 -c 로 그 워크트리 루트를
넘겨 하위 디렉터리에서 시작해도 작업 범위가 흔들리지 않게 합니다.

Cline TUI 는 상태줄에 'ClinePass: <모델 이름> (<등급>)' 과 auto-approve 상태를
표시하고 승인 대화창을 직접 처리합니다. shift+tab 으로 파일 편집 모드를 바꾸는 CLI 가
아니므로 orca_taskctl 의 승인 준비 4단계는 예약하지 않습니다. 승인 대화창, 구독 한도
소진, 인증 만료는 scripts/orca_worker_watch.py 가 화면에서 차단으로 보고합니다.

정체 방지는 두 겹입니다(docs/ops/cline_stall_guard.md).

1. PreToolUse 훅: --hooks-dir 로 scripts/orca_cline_hooks 를 넘겨, 워커의
   `sleep N; grep ... /tmp/x.log` 확인을 `scripts/orca_bg_wait.py` 블로킹 대기로
   바꿉니다. 로그에 결과가 나오면 즉시, 아니면 25초 뒤에 상태와 안내를 돌려주므로
   워커가 "기다리겠다"며 턴을 끝내지 않습니다.
2. 정체 감시기: scripts/orca_cline_supervisor.py 를 워커마다 새 세션으로 띄워,
   화면이 3회 연속 그대로이고 입력 대기면 배경 로그 결과와 함께 깨웁니다.

--no-stall-guard 로 두 겹을 함께 끌 수 있습니다.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess  # nosec B404 - 코디네이터가 만든 고정 인자 목록으로만 git 과 cline 을 조회·실행합니다
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from scripts import orca_cline_supervisor as supervisor  # noqa: E402
from scripts import orca_worker_launch_common as common  # noqa: E402

DEFAULT_PREAMBLE = common.DEFAULT_PREAMBLE
DEFAULT_SHELL = "/bin/bash"
COMMIT_NOTICE = common.COMMIT_NOTICE
REVIEWER_NOTICE = common.REVIEWER_NOTICE

BINARY = "cline"
PROVIDER = "cline-pass"
DEFAULT_THINKING = "high"

# Cline PreToolUse 훅 디렉터리입니다(scripts/orca_cline_hooks/PreToolUse.py). --hooks-dir 로
# 넘겨 워커의 sleep 확인 명령을 블로킹 대기로 바꿉니다.
HOOKS_DIR = Path(__file__).resolve().parent / "orca_cline_hooks"
SUPERVISOR_SCRIPT = Path(__file__).resolve().parent / "orca_cline_supervisor.py"
SUPERVISOR_LOG_RELATIVE = Path(".orca") / "cline_supervisor.log"
PREAMBLE_TASK_RE = re.compile(r"^preamble_(task_[0-9A-Za-z]+)_")


# cline --help 가 받는 --thinking 값입니다. 이 밖의 값은 CLI 가 조용히 무시할 수
# 있으므로 런처가 먼저 거부합니다.
SUPPORTED_THINKING: tuple[str, ...] = ("none", "low", "medium", "high", "xhigh")

# ClinePass 구독 모델 목록입니다. cline 3.0.76 패키지
# (node_modules/@cline/cli-darwin-arm64/bin/cline)의 cline-pass 카탈로그에서 확인한
# ID 만 적습니다. 목록 밖 ID 는 호출 시점에야 실패하므로 기동 전에 거부합니다.
CLINE_PASS_MODELS: tuple[str, ...] = (
    "cline-pass/deepseek-v4.1-flash-1017",
    "cline-pass/deepseek-v4-pro",
    "cline-pass/glm-5.3",
    "cline-pass/glm-5.3-flash",
    "cline-pass/kimi-k3",
    "cline-pass/kimi-k3.1-pro",
    "cline-pass/qwen3.8-max",
    "cline-pass/minimax-m3.1-flash",
    "cline-pass/muse-spark-1.3-contributor",
)

# 모델별로 실제 지원하는 추론 등급입니다. cline 3.0.76 카탈로그의 reasoningOptions 중
# CLI --thinking 이 받는 값만 남겼습니다(max, minimal 은 CLI 플래그에 없습니다).
# deepseek-v4-pro 에는 medium 이 없고, qwen3.8-max 에는 high 가 없습니다.
CLINE_PASS_THINKING: dict[str, tuple[str, ...]] = {
    "cline-pass/deepseek-v4.1-flash-1017": ("none", "low", "high"),
    "cline-pass/deepseek-v4-pro": ("none", "high", "xhigh"),
    "cline-pass/glm-5.3": ("low", "high"),
    "cline-pass/glm-5.3-flash": ("low", "high"),
    "cline-pass/kimi-k3": ("none", "low", "high"),
    "cline-pass/kimi-k3.1-pro": ("none", "low", "high"),
    "cline-pass/qwen3.8-max": ("low", "medium", "xhigh"),
    "cline-pass/minimax-m3.1-flash": ("low", "medium", "high", "xhigh"),
    "cline-pass/muse-spark-1.3-contributor": ("low", "medium", "high", "xhigh"),
}

wait_for_preamble = common.wait_for_preamble


def validate_model(model: str) -> str:
    """--model 을 ClinePass 허용 목록과 대조해 돌려줍니다. 목록 밖 값은 거부합니다."""
    text = (model or "").strip()
    if text not in CLINE_PASS_MODELS:
        raise ValueError(
            "ClinePass 워커 모델은 허용 목록 중 하나여야 합니다: "
            f"{', '.join(CLINE_PASS_MODELS)} (지정값: {model})"
        )
    return text


def resolve_thinking(model: str, thinking: str | None) -> str:
    """추론 등급을 확정합니다. 모델이 지원하지 않는 값은 조용히 버리지 않고 거부합니다.

    생략하면 DEFAULT_THINKING(high)을 씁니다. 그 모델이 high 를 지원하지 않으면
    기본값으로 대신 돌리지 않고, 지원 등급을 알려 주며 거부합니다.
    """
    allowed = CLINE_PASS_THINKING.get(model, SUPPORTED_THINKING)
    if thinking is None or not thinking.strip():
        level = DEFAULT_THINKING
    else:
        level = thinking.strip().lower()
    if level not in allowed:
        raise ValueError(
            f"{model} 의 추론 등급은 {', '.join(allowed)} 중 하나여야 합니다 (지정값: {level})"
        )
    return level


def build_command(
    model: str,
    prompt: str,
    *,
    thinking: str | None = None,
    cwd: str | Path | None = None,
    hooks_dir: str | Path | None = HOOKS_DIR,
) -> list[str]:
    """cline TUI 기동 명령 배열을 조립합니다.

    실측(2026-12-13)한 형태는 `cline -i -P cline-pass -m <id> "<preamble 전문>"` 이며,
    프롬프트를 위치 인자로 주면 TUI 가 뜨면서 첫 지시로 실행됩니다. -i 는 TUI,
    -P 는 공급자, -m 은 모델 ID 입니다. --thinking 은 모델이 지원하는 등급만 싣고,
    cwd 를 알면 -c 로 워크트리 루트를 고정합니다. hooks_dir 를 주면 --hooks-dir 로
    정체 방지 훅 디렉터리를 넘깁니다(경로 비교는 Windows CI 를 위해 str(Path(...))).
    """
    resolved_model = validate_model(model)
    level = resolve_thinking(resolved_model, thinking)
    cmd = [BINARY, "-i", "-P", PROVIDER, "-m", resolved_model, "--thinking", level]
    if hooks_dir is not None:
        cmd.extend(["--hooks-dir", str(Path(hooks_dir))])
    if cwd is not None:
        cmd.extend(["-c", str(cwd)])
    cmd.append(prompt)
    return cmd


def task_id_from_preamble(preamble_path: Path | None) -> str | None:
    """preamble 파일 이름에서 Task id 를 꺼냅니다.

    taskctl 은 `.orca/preamble_<task_id>_<dispatch_id>_<nonce>.txt` 로 씁니다. 이름이
    그 규칙이 아니면 None 이고, 그때는 감시기가 보고서 경로 조건 없이 동작합니다.
    """
    if preamble_path is None:
        return None
    match = PREAMBLE_TASK_RE.match(Path(preamble_path).name)
    return match.group(1) if match else None


def build_supervisor_command(
    *,
    terminal: str,
    worktree: Path,
    log_path: Path,
    task_id: str | None = None,
    report_path: Path | None = None,
) -> list[str]:
    """정체 감시기 기동 명령 배열을 조립합니다(셸을 거치지 않습니다)."""
    cmd = [
        sys.executable,
        str(SUPERVISOR_SCRIPT),
        "--terminal",
        terminal,
        "--worktree",
        str(worktree),
        "--log",
        str(log_path),
    ]
    if task_id:
        cmd.extend(["--task-id", task_id])
    if report_path is not None:
        cmd.extend(["--report", str(report_path)])
    return cmd


def spawn_supervisor(
    *,
    terminal: str,
    worktree: Path,
    log_path: Path,
    task_id: str | None = None,
    report_path: Path | None = None,
) -> subprocess.Popen[str]:
    """정체 감시기를 새 세션으로 띄웁니다.

    부모(런처)는 곧 exec 로 cline 이 되므로, 감시기는 start_new_session 으로 따로 떨어져
    워커 터미널이 살아 있는 동안만 돕니다. 작업 트리를 벗어나지 않도록 감시 로그는
    <워크트리>/.orca 아래에 씁니다.
    """
    cmd = build_supervisor_command(
        terminal=terminal,
        worktree=worktree,
        log_path=log_path,
        task_id=task_id,
        report_path=report_path,
    )
    return subprocess.Popen(  # nosec B603 - 고정 인자 목록으로만 실행합니다
        cmd,
        cwd=str(worktree),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
        close_fds=True,
    )


def start_supervisor(
    *,
    worktree: Path,
    worker_handle: str,
    task_id: str | None = None,
) -> subprocess.Popen[str] | None:
    """정체 감시기를 띄우고 실패해도 기동을 막지 않습니다.

    런처는 곧 exec 로 cline 이 되므로, 감시기 프로세스가 워커 터미널을 대신 지켜봅니다.
    워커 핸들을 모르면 orca terminal read/send 를 할 수 없으니 띄우지 않고 경고만 남깁니다.
    """
    log_path = Path(worktree) / SUPERVISOR_LOG_RELATIVE
    if not worker_handle:
        print("경고: 워커 터미널 핸들을 확인하지 못해 정체 감시기를 띄우지 않습니다.", flush=True)
        return None
    report_path = supervisor.resolve_report_path(task_id, Path(worktree))
    try:
        process = spawn_supervisor(
            terminal=worker_handle,
            worktree=Path(worktree),
            log_path=log_path,
            task_id=task_id,
            report_path=report_path,
        )
    except (OSError, subprocess.SubprocessError) as err:
        print(f"경고: 정체 감시기를 띄우지 못했습니다: {err}", flush=True)
        return None
    print(f"정체 감시기 기동: pid {process.pid} (로그 {log_path})", flush=True)
    return process


def git_toplevel(cwd: Path, *, runner=None) -> Path | None:
    """cwd 가 속한 git 작업 트리 루트를 돌려줍니다. 저장소가 아니면 None 입니다."""
    run = subprocess.run if runner is None else runner  # nosec B603 B607 - 고정 인자 목록으로 git 만 조회합니다
    try:
        completed = run(
            ["git", "-C", str(cwd), "rev-parse", "--show-toplevel"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if completed.returncode != 0:
        return None
    value = (completed.stdout or "").strip()
    return Path(value) if value else None


def ensure_worktree(cwd: Path | None = None, *, runner=None) -> Path:
    """워커를 띄울 수 있는 격리 워크트리 루트를 확인해 돌려줍니다.

    두 가지를 봅니다. git 작업 트리 안이어야 하고, 주 작업 트리(git worktree add 로
    만든 연결 워크트리가 아닌 원본 체크아웃)이면 거부합니다. 런처가 주 저장소에서
    기동되면 워커가 사용자 작업 트리를 그대로 건드리게 되고, 1인 작업 규칙(main 직접
    작업 금지)도 깨집니다. 판정할 수 없으면 common.is_main_worktree 가 fail-safe 로
    주 작업 트리로 보므로 안전한 쪽으로 막힙니다.
    """
    base = Path(cwd) if cwd is not None else Path.cwd()
    toplevel = git_toplevel(base, runner=runner)
    if toplevel is None:
        raise ValueError(f"git 작업 트리 안에서 실행해야 합니다: {base}")
    if common.is_main_worktree(toplevel, runner=runner):
        raise ValueError(
            "주 작업 트리에서는 워커를 띄우지 않습니다. "
            f"격리 워크트리로 이동해 실행하십시오: {toplevel}"
        )
    return toplevel


def resolve_shell(env: dict[str, str]) -> str:
    return env.get("SHELL") or DEFAULT_SHELL


def open_interactive_shell(env: dict[str, str]) -> None:
    """대화형 셸로 프로세스를 대체해 터미널 창을 유지합니다."""
    shell = resolve_shell(env)
    os.execvpe(shell, [shell], env)  # noqa: S606  # nosec B606 - 터미널 유지를 위한 대화형 셸 교체 호출입니다


def build_completion_message(exit_code: int, model: str) -> str:
    """cline 기동 실패 뒤 터미널에 남길 안내 문구를 조립합니다."""
    return f"\n---\nCline 기동 실패 (종료 코드: {exit_code}, 모델 {model})\n---\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Cline(ClinePass) 워커 런처")
    parser.add_argument(
        "--model",
        required=True,
        help="ClinePass 모델 ID. 허용 목록: " + ", ".join(CLINE_PASS_MODELS),
    )
    parser.add_argument(
        "--thinking",
        default=None,
        help="추론 등급 (none, low, medium, high, xhigh 중 모델이 지원하는 값. 기본 high)",
    )
    parser.add_argument("--preamble", type=Path, default=DEFAULT_PREAMBLE)
    parser.add_argument("--timeout-sec", type=float, default=300.0)
    parser.add_argument(
        "--role",
        choices=["auto", "builder", "reviewer"],
        default="auto",
        help="워커 역할 (auto, builder, reviewer. 기본 auto)",
    )
    parser.add_argument(
        "--no-commit-notice",
        action="store_true",
        help="커밋 고지문을 붙이지 않습니다.",
    )
    parser.add_argument(
        "--no-keep-open",
        action="store_true",
        help=(
            "cline 기동에 실패했을 때 셸로 이어받지 않고 종료 코드를 그대로 반환합니다. "
            "정상 기동은 exec 로 제어권을 넘기므로 이 인자는 실패 경로에서만 쓰입니다."
        ),
    )
    parser.add_argument(
        "--hooks-dir",
        type=Path,
        default=HOOKS_DIR,
        help=f"Cline --hooks-dir 로 넘길 훅 디렉터리 (기본 {HOOKS_DIR})",
    )
    parser.add_argument(
        "--no-stall-guard",
        action="store_true",
        help="정체 방지 두 겹(PreToolUse 훅, 정체 감시기)을 모두 끕니다.",
    )
    parser.add_argument(
        "--task-id",
        default=None,
        help="감시기가 보고서 경로(Capsule report_path)를 찾을 때 쓸 Task id. 생략하면 preamble 이름에서 읽습니다.",
    )
    args = parser.parse_args(argv)

    # 허용 목록과 추론 등급은 워크트리 확인보다 먼저 봅니다. 잘못된 모델로 TUI 를 띄우면
    # 오류가 호출 시점에야 나와 워커가 빈 화면에 갇힙니다.
    try:
        args.model = validate_model(args.model)
        args.thinking = resolve_thinking(args.model, args.thinking)
    except ValueError as err:
        parser.error(str(err))

    try:
        worktree = ensure_worktree()
    except ValueError as err:
        sys.stderr.write(f"오류: {err}\n")
        return 2
    print(f"워크트리 확인: {worktree}", flush=True)

    print(f"preamble 대기 중: {args.preamble} (최대 {args.timeout_sec:.0f}초)", flush=True)
    consumed: list[Path] = []
    try:
        prompt = wait_for_preamble(
            args.preamble,
            args.timeout_sec,
            1.0,
            on_consume=consumed.append,
        )
    except (TimeoutError, ValueError) as err:
        sys.stderr.write(f"오류: {err}\n")
        return 2
    # preamble 옆 같은 nonce 의 워커 핸들 파일을 읽고 지웁니다(공통 계약과 같습니다).
    worker_handle = common.read_worker_handle(consumed[0]) if consumed else ""

    prompt = common.append_role_notice(
        prompt,
        role=args.role,
        no_commit_notice=args.no_commit_notice,
    )

    # 상속된 코디네이터 핸들을 그대로 쓰면 worker_done 과 escalation 이 거부됩니다.
    env = common.apply_worker_handle(dict(os.environ), worker_handle)
    hooks_dir = None if args.no_stall_guard else args.hooks_dir
    cmd = build_command(
        args.model,
        prompt,
        thinking=args.thinking,
        cwd=worktree,
        hooks_dir=hooks_dir,
    )

    print(
        f"기동: cline -i -P {PROVIDER} -m {args.model} --thinking {args.thinking} "
        f"(TUI, 역할 {args.role}, 지시문 {len(prompt)}자)",
        flush=True,
    )

    if not args.no_stall_guard:
        start_supervisor(
            worktree=worktree,
            worker_handle=worker_handle,
            task_id=args.task_id or task_id_from_preamble(consumed[0] if consumed else None),
        )

    try:
        os.execvpe(cmd[0], cmd, env)  # noqa: S606  # nosec B606 - 셸을 거치지 않고 코디네이터가 만든 인자로 교체합니다
    except OSError as err:
        sys.stderr.write(f"오류: cline 을 기동하지 못했습니다: {err}\n")
        if args.no_keep_open:
            return 127
        print(build_completion_message(127, args.model), end="", flush=True)
        open_interactive_shell(env)
        return 127
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
