"""Cline(ClinePass) 워커 런처와 감시기 Cline 신호의 계약을 검증합니다.

두 축을 고정합니다.

1. scripts/orca_worker_watch.py 가 Cline TUI 정체 화면(구독 한도 소진, 인증 만료,
   승인 대기 대화창)을 차단으로 보고하고, 정상 진행 화면은 차단으로 오판하지 않습니다.
   화면 문자열은 cline 3.0.76 패키지의 렌더 코드에서 가져왔습니다
   (docs/ops/orca_cline_tui_strings_20261213.md).
2. scripts/orca_cline_launch.py 가 cline -i -P cline-pass -m <id> 형태로 TUI 를
   기동하고, 허용 목록 밖 모델·추론 등급과 워크트리 밖 실행을 거부합니다.

런처 심볼은 시험 함수 안에서 import 합니다. 기준(main) 트리에는 런처 파일이 없어
파일 맨 위에서 import 하면 수집 오류가 되고, 그것은 새 시험이 변경을 증명했다는 근거가
되지 않습니다.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from scripts import orca_worker_watch as watch

CLINE_LIMIT_SCREEN = "\n".join(
    [
        "  > uv run pytest tests/ -q",
        "",
        "* ClinePass limit reached",
        "you have reached your clinepass limit, please try again later.",
        "Switch to Cline usage-based billing and retry with the Cline provider.",
        "Interactive CLI: open the model selector with /model, choose Cline, then retry.",
    ]
)

CLINE_REAUTH_SCREEN = "\n".join(
    [
        "  > git status --short",
        "",
        "Error: Cline account requires re-authentication. Run cline auth cline.",
    ]
)

CLINE_NOT_SUBSCRIBED_SCREEN = "\n".join(
    [
        "* No access to ClinePass subscription models yet.",
        "Subscribe to ClinePass, the low cost open weights model coding plan.",
        "Interactive CLI: open the model selector with /model, choose Cline, then retry.",
    ]
)

CLINE_APPROVAL_DIALOG_SCREEN = "\n".join(
    [
        "  > rm -rf .pytest_cache",
        "",
        "Cline needs permission",
        "Approve tool call?",
        "execute_command",
        "[y] Approve    [n] Deny",
    ]
)

CLINE_WORKING_SCREEN = "\n".join(
    [
        "  > uv run pytest tests/test_orca_cline_launch_20261213.py -q",
        "    Ran 1 shell command",
        "",
        "ClinePass: DeepSeek V4.1 Flash 1017 (high)",
        ">> Auto-approve all enabled",
    ]
)


@pytest.mark.parametrize(
    "screen, expected_fragment",
    [
        (CLINE_LIMIT_SCREEN, "ClinePass 구독 한도 소진"),
        (CLINE_NOT_SUBSCRIBED_SCREEN, "ClinePass 구독 없음"),
        (CLINE_REAUTH_SCREEN, "Cline 인증 만료"),
    ],
)
def test_cline_failure_screens_are_reported_as_failure(screen: str, expected_fragment: str) -> None:
    """구독 한도 소진·구독 없음·인증 만료는 키 입력으로 풀리지 않는 실패 정체입니다."""
    found = watch.detect_block(screen)
    assert found is not None, f"Cline 실패 화면을 차단으로 보고하지 않았습니다: {screen!r}"
    reason, fix, kind = found
    assert expected_fragment in reason
    assert kind == "failure"
    assert fix


def test_cline_approval_dialog_is_reported_as_prompt() -> None:
    """Cline TUI 승인 대화창은 [y] 로 풀리는 승인 대기입니다."""
    found = watch.detect_block(CLINE_APPROVAL_DIALOG_SCREEN)
    assert found is not None, "Cline 승인 대화창을 차단으로 보고하지 않았습니다"
    reason, fix, kind = found
    assert "Cline" in reason
    assert kind == "prompt"
    assert "[y]" in fix


def test_cline_working_screen_is_not_blocked() -> None:
    """정상 진행 중인 Cline 화면(모델 상태줄 + auto-approve 표시)은 차단이 아닙니다."""
    assert watch.detect_block(CLINE_WORKING_SCREEN) is None


def test_cline_limit_signal_evidence_file_is_present() -> None:
    """감시기 신호 문구의 근거 파일이 없으면 다음 사람이 문구를 지어낸 것으로 오해합니다.

    근거는 git 이 추적하는 docs 경로에 둡니다. git 이 무시하는 경로에 두면 깨끗한
    트리 검증에서 파일이 사라져 근거가 없는 것과 같아집니다.
    """
    evidence = Path("docs/ops/orca_cline_tui_strings_20261213.md")
    assert evidence.is_file(), f"근거 파일이 없습니다: {evidence}"


def test_launcher_build_command_uses_tui_argv() -> None:
    """TUI 기동 argv 는 cline -i -P cline-pass -m <id> --hooks-dir <훅> 형태여야 합니다."""
    from scripts.orca_cline_launch import HOOKS_DIR, build_command

    cmd = build_command("cline-pass/deepseek-v4.1-flash-1017", "지시문")
    assert cmd == [
        "cline",
        "-i",
        "-P",
        "cline-pass",
        "-m",
        "cline-pass/deepseek-v4.1-flash-1017",
        "--thinking",
        "high",
        "--hooks-dir",
        str(HOOKS_DIR),
        "지시문",
    ]
    assert Path(cmd[cmd.index("--hooks-dir") + 1]) == HOOKS_DIR


def test_launcher_build_command_can_drop_the_hook_directory() -> None:
    """--no-stall-guard 경로(hooks_dir=None)에서는 --hooks-dir 을 싣지 않습니다."""
    from scripts.orca_cline_launch import build_command

    cmd = build_command("cline-pass/glm-5.3-flash", "지시문", hooks_dir=None)

    assert "--hooks-dir" not in cmd
    assert cmd[-1] == "지시문"


def test_launcher_build_command_pins_worktree_cwd() -> None:
    """-c 로 워크트리 루트를 고정해 하위 디렉터리 기동에서도 범위가 흔들리지 않게 합니다."""
    from scripts.orca_cline_launch import build_command

    cmd = build_command("cline-pass/glm-5.3-flash", "지시문", cwd=Path("/work/tree"))
    assert cmd[:6] == ["cline", "-i", "-P", "cline-pass", "-m", "cline-pass/glm-5.3-flash"]
    index = cmd.index("-c")
    assert cmd[index + 1] == str(Path("/work/tree"))
    assert cmd[-1] == "지시문"


def test_launcher_rejects_model_outside_allowlist() -> None:
    """허용 목록 밖 모델은 기동 시점에 거부해야 합니다."""
    from scripts.orca_cline_launch import build_command

    for model in (
        "openai/gpt-5.6-turbo",
        "cline-pass/no-such-model",
        "deepseek-v4.1-flash-1017",
    ):
        with pytest.raises(ValueError):
            build_command(model, "지시문")


def test_launcher_rejects_thinking_outside_model_support() -> None:
    """모델이 실제로 지원하지 않는 추론 등급은 조용히 버리지 않고 거부합니다."""
    from scripts.orca_cline_launch import build_command, resolve_thinking

    with pytest.raises(ValueError):
        build_command("cline-pass/glm-5.3-flash", "지시문", thinking="medium")
    with pytest.raises(ValueError):
        # qwen3.8-max 는 high 를 지원하지 않으므로 기본값으로 대신 돌리지 않습니다.
        resolve_thinking("cline-pass/qwen3.8-max", None)
    assert resolve_thinking("cline-pass/deepseek-v4-pro", "xhigh") == "xhigh"
    assert resolve_thinking("cline-pass/glm-5.3-flash", "low") == "low"


def test_launcher_rejects_thinking_not_in_cli_flags() -> None:
    """--thinking 은 CLI 가 받는 none|low|medium|high|xhigh 밖의 값을 거부합니다."""
    from scripts.orca_cline_launch import build_command

    for level in ("max", "minimal"):
        with pytest.raises(ValueError):
            build_command("cline-pass/kimi-k3", "지시문", thinking=level)


class _FakeGit:
    """git rev-parse 대역. 마지막 인자(플래그)별 결과를 돌려줍니다."""

    def __init__(
        self,
        *,
        toplevel: str | None = None,
        git_dir: str | None = None,
        common_dir: str | None = None,
    ) -> None:
        self.values = {
            "--show-toplevel": toplevel,
            "--git-dir": git_dir,
            "--git-common-dir": common_dir,
        }
        self.calls: list[list[str]] = []

    def __call__(self, args, **kwargs):
        self.calls.append(list(args))
        value = self.values.get(list(args)[-1])
        if value is None:
            return SimpleNamespace(returncode=128, stdout="", stderr="")
        return SimpleNamespace(returncode=0, stdout=value + "\n", stderr="")


def test_ensure_worktree_accepts_linked_worktree(tmp_path: Path) -> None:
    """git worktree add 로 만든 격리 트리에서는 기동을 허용합니다."""
    from scripts.orca_cline_launch import ensure_worktree

    fake = _FakeGit(
        toplevel=str(tmp_path),
        git_dir="/repo/.git/worktrees/section",
        common_dir="/repo/.git",
    )
    assert ensure_worktree(tmp_path, runner=fake) == tmp_path
    assert ["git", "-C", str(tmp_path), "rev-parse", "--show-toplevel"] in fake.calls


def test_ensure_worktree_rejects_main_worktree(tmp_path: Path) -> None:
    """주 작업 트리에서 띄우면 워커가 사용자 체크아웃과 main 을 직접 건드립니다."""
    from scripts.orca_cline_launch import ensure_worktree

    fake = _FakeGit(toplevel=str(tmp_path), git_dir="/repo/.git", common_dir="/repo/.git")
    with pytest.raises(ValueError, match="주 작업 트리"):
        ensure_worktree(tmp_path, runner=fake)


def test_ensure_worktree_rejects_non_git_directory(tmp_path: Path) -> None:
    """git 저장소 밖에서 띄우면 진척·커밋 감시가 성립하지 않습니다."""
    from scripts.orca_cline_launch import ensure_worktree

    with pytest.raises(ValueError, match="git 작업 트리"):
        ensure_worktree(tmp_path, runner=_FakeGit())


MODEL = "cline-pass/deepseek-v4.1-flash-1017"


def _prepare_launcher(monkeypatch, tmp_path: Path, *, exec_effect=None):
    """main 시험용 대역을 설치하고 (모듈, 관측 기록) 을 돌려줍니다."""
    from scripts import orca_cline_launch as mod

    monkeypatch.setattr(mod, "ensure_worktree", lambda *args, **kwargs: tmp_path)
    observed: dict = {"shell": []}

    def fake_execvpe(binary, cmd, env):
        observed["binary"] = binary
        observed["cmd"] = list(cmd)
        observed["env"] = env
        raise exec_effect if exec_effect is not None else SystemExit(0)

    def fake_shell(env):
        observed["shell"].append(env)

    monkeypatch.setattr(mod.os, "execvpe", fake_execvpe)
    monkeypatch.setattr(mod, "open_interactive_shell", fake_shell)
    return mod, observed


def test_main_execs_tui_with_commit_notice(tmp_path: Path, monkeypatch) -> None:
    """빌더 역할이면 커밋 고지문이 붙은 지시문으로 TUI 를 exec 해야 합니다."""
    from scripts.orca_worker_launch_common import COMMIT_NOTICE, REVIEWER_NOTICE

    mod, observed = _prepare_launcher(monkeypatch, tmp_path)
    preamble = tmp_path / "preamble_task_cline_builder.txt"
    preamble.write_text("빌드 지시문", encoding="utf-8")

    with pytest.raises(SystemExit) as exc:
        mod.main(
            [
                "--model",
                MODEL,
                "--preamble",
                str(preamble),
                "--timeout-sec",
                "1.0",
                "--role",
                "builder",
            ]
        )

    assert exc.value.code == 0
    assert not preamble.exists(), "런처 기동 후 preamble 파일이 삭제되어야 합니다"
    cmd = observed["cmd"]
    assert cmd[:6] == ["cline", "-i", "-P", "cline-pass", "-m", MODEL]
    assert cmd[-1].startswith("빌드 지시문")
    assert COMMIT_NOTICE.strip() in cmd[-1]
    assert REVIEWER_NOTICE.strip() not in cmd[-1]
    assert observed["binary"] == "cline"


def test_main_reviewer_role_forbids_commit(tmp_path: Path, monkeypatch) -> None:
    """리뷰어 역할이면 커밋 금지 고지문이 붙고 커밋 고지문은 붙지 않아야 합니다."""
    from scripts.orca_worker_launch_common import COMMIT_NOTICE, REVIEWER_NOTICE

    mod, observed = _prepare_launcher(monkeypatch, tmp_path)
    preamble = tmp_path / "preamble_task_cline_reviewer.txt"
    preamble.write_text("일반 빌드 작업", encoding="utf-8")

    with pytest.raises(SystemExit):
        mod.main(
            [
                "--model",
                MODEL,
                "--preamble",
                str(preamble),
                "--timeout-sec",
                "1.0",
                "--role",
                "reviewer",
            ]
        )

    prompt = observed["cmd"][-1]
    assert REVIEWER_NOTICE.strip() in prompt
    assert COMMIT_NOTICE.strip() not in prompt


def test_main_no_commit_notice_leaves_prompt_untouched(tmp_path: Path, monkeypatch) -> None:
    """--no-commit-notice 는 역할과 무관하게 어떤 고지문도 붙이지 않습니다."""
    mod, observed = _prepare_launcher(monkeypatch, tmp_path)
    preamble = tmp_path / "preamble_task_cline_bare.txt"
    preamble.write_text("그대로 전달할 지시문", encoding="utf-8")

    with pytest.raises(SystemExit):
        mod.main(
            [
                "--model",
                MODEL,
                "--preamble",
                str(preamble),
                "--timeout-sec",
                "1.0",
                "--no-commit-notice",
            ]
        )

    assert observed["cmd"][-1] == "그대로 전달할 지시문"


def test_main_refuses_outside_worktree(tmp_path: Path, monkeypatch) -> None:
    """워크트리 확인이 실패하면 preamble 을 소비하지 않고 종료 코드 2 로 끝납니다."""
    mod, observed = _prepare_launcher(monkeypatch, tmp_path)

    def refuse(*args, **kwargs):
        raise ValueError("주 작업 트리에서는 워커를 띄우지 않습니다.")

    monkeypatch.setattr(mod, "ensure_worktree", refuse)
    preamble = tmp_path / "preamble_task_cline_outside.txt"
    preamble.write_text("지시문", encoding="utf-8")

    code = mod.main(["--model", MODEL, "--preamble", str(preamble), "--timeout-sec", "1.0"])

    assert code == 2
    assert preamble.exists(), "기동을 거부했는데 preamble 을 소비하면 지시문이 사라집니다"
    assert "cmd" not in observed


def test_main_rejects_unknown_model(tmp_path: Path, monkeypatch) -> None:
    """허용 목록 밖 모델은 기동 전에 argparse 오류(종료 코드 2)로 거부합니다."""
    mod, observed = _prepare_launcher(monkeypatch, tmp_path)
    preamble = tmp_path / "preamble_task_cline_badmodel.txt"
    preamble.write_text("지시문", encoding="utf-8")

    with pytest.raises(SystemExit) as exc:
        mod.main(["--model", "opencode-go/glm-5.3-flash", "--preamble", str(preamble)])

    assert exc.value.code == 2
    assert preamble.exists()
    assert "cmd" not in observed


def test_main_marks_worker_handle_from_preamble_sidecar(tmp_path: Path, monkeypatch) -> None:
    """코디네이터 핸들을 물려받으면 worker_done 이 거부되므로 워커 핸들로 확정합니다."""
    from scripts.orca_worker_launch_common import write_worker_handle

    mod, observed = _prepare_launcher(monkeypatch, tmp_path)
    monkeypatch.setenv("ORCA_TERMINAL_HANDLE", "term_coordinator_should_be_replaced")
    preamble = tmp_path / "preamble_task_cline_handle.txt"
    preamble.write_text("지시문", encoding="utf-8")
    write_worker_handle(preamble, "term_cline_worker")

    with pytest.raises(SystemExit):
        mod.main(["--model", MODEL, "--preamble", str(preamble), "--timeout-sec", "1.0"])

    assert observed["env"]["ORCA_TERMINAL_HANDLE"] == "term_cline_worker"


def test_main_no_keep_open_returns_127_when_cline_missing(tmp_path: Path, monkeypatch) -> None:
    """--no-keep-open 이면 기동 실패 시 셸로 이어받지 않고 종료 코드만 돌려줍니다."""
    mod, _ = _prepare_launcher(monkeypatch, tmp_path, exec_effect=OSError("cline 을 찾을 수 없음"))
    shell = MagicMock()
    monkeypatch.setattr(mod, "open_interactive_shell", shell)
    preamble = tmp_path / "preamble_task_cline_nokeep.txt"
    preamble.write_text("지시문", encoding="utf-8")

    code = mod.main(
        [
            "--model",
            MODEL,
            "--preamble",
            str(preamble),
            "--timeout-sec",
            "1.0",
            "--no-keep-open",
        ]
    )

    assert code == 127
    shell.assert_not_called()


def test_main_keeps_terminal_open_when_cline_missing(tmp_path: Path, monkeypatch) -> None:
    """기본값이면 기동 실패 시 대화형 셸로 이어받아 오류를 읽을 수 있게 합니다."""
    mod, _ = _prepare_launcher(monkeypatch, tmp_path, exec_effect=OSError("cline 을 찾을 수 없음"))
    shell = MagicMock()
    monkeypatch.setattr(mod, "open_interactive_shell", shell)
    preamble = tmp_path / "preamble_task_cline_keep.txt"
    preamble.write_text("지시문", encoding="utf-8")

    code = mod.main(["--model", MODEL, "--preamble", str(preamble), "--timeout-sec", "1.0"])

    assert code == 127
    shell.assert_called_once()


class _FakeProcess:
    """Popen 대역이 돌려주는 최소 프로세스 객체입니다."""

    pid = 4321


def _patch_popen(monkeypatch, mod) -> list:
    """subprocess.Popen 을 기록용 대역으로 바꾸고 호출 기록 목록을 돌려줍니다."""
    calls: list = []

    def fake_popen(cmd, **kwargs):
        calls.append((list(cmd), kwargs))
        return _FakeProcess()

    monkeypatch.setattr(mod.subprocess, "Popen", fake_popen)
    return calls


def test_main_spawns_only_the_stall_supervisor(tmp_path: Path, monkeypatch) -> None:
    """런처는 exec 직전에 정체 감시기 하나만 띄우고 나머지는 exec 로 넘깁니다."""
    from scripts.orca_cline_launch import SUPERVISOR_SCRIPT
    from scripts.orca_worker_launch_common import write_worker_handle

    mod, observed = _prepare_launcher(monkeypatch, tmp_path)
    calls = _patch_popen(monkeypatch, mod)
    preamble = tmp_path / "preamble_task_demo_ctx_abc_7.txt"
    preamble.write_text("지시문", encoding="utf-8")
    write_worker_handle(preamble, "term_cline_smoke")

    with pytest.raises(SystemExit):
        mod.main(["--model", MODEL, "--preamble", str(preamble), "--timeout-sec", "1.0"])

    assert len(calls) == 1, "감시기 말고 다른 자식 프로세스를 띄우면 안 됩니다"
    cmd, kwargs = calls[0]
    assert cmd[1] == str(SUPERVISOR_SCRIPT)
    assert cmd[cmd.index("--terminal") + 1] == "term_cline_smoke"
    assert cmd[cmd.index("--worktree") + 1] == str(tmp_path)
    assert Path(cmd[cmd.index("--log") + 1]) == tmp_path / ".orca" / "cline_supervisor.log"
    assert cmd[cmd.index("--task-id") + 1] == "task_demo"
    assert kwargs["start_new_session"] is True
    assert "--hooks-dir" in observed["cmd"]


def test_main_no_stall_guard_disables_both_layers(tmp_path: Path, monkeypatch) -> None:
    """--no-stall-guard 는 훅 디렉터리와 감시기를 함께 끕니다."""
    from scripts.orca_worker_launch_common import write_worker_handle

    mod, observed = _prepare_launcher(monkeypatch, tmp_path)
    calls = _patch_popen(monkeypatch, mod)
    preamble = tmp_path / "preamble_task_demo_ctx_off_1.txt"
    preamble.write_text("지시문", encoding="utf-8")
    write_worker_handle(preamble, "term_cline_smoke")

    with pytest.raises(SystemExit):
        mod.main(
            [
                "--model",
                MODEL,
                "--preamble",
                str(preamble),
                "--timeout-sec",
                "1.0",
                "--no-stall-guard",
            ]
        )

    assert calls == []
    assert "--hooks-dir" not in observed["cmd"]


def test_main_keeps_launching_without_a_worker_handle(tmp_path: Path, monkeypatch, capsys) -> None:
    """워커 핸들을 모르면 감시기를 띄우지 않고 경고만 남긴 뒤 기동합니다(기동 차단 금지)."""
    mod, observed = _prepare_launcher(monkeypatch, tmp_path)
    calls = _patch_popen(monkeypatch, mod)
    preamble = tmp_path / "preamble_task_demo_ctx_noh_1.txt"
    preamble.write_text("지시문", encoding="utf-8")

    with pytest.raises(SystemExit):
        mod.main(["--model", MODEL, "--preamble", str(preamble), "--timeout-sec", "1.0"])

    assert calls == []
    assert observed["cmd"][0] == "cline"
    assert "정체 감시기를 띄우지 않습니다" in capsys.readouterr().out
