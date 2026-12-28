from __future__ import annotations

import inspect
import json
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "scripts" / "orchestration" / "astra_run.py"
NOW = "2026-12-28T01:00:00Z"
RESETS_AT = 1900000000
SIGNING_KEY = "a" * 64

FAKE_CODEX = r"""#!/usr/bin/env python3
import json
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
cfg = json.loads((HERE / "fake_codex_config.json").read_text(encoding="utf-8"))
if cfg.get("stderr_first"):
    sys.stderr.write(cfg["stderr_first"])
    sys.stderr.flush()
args = sys.argv[1:]
prompt = sys.stdin.read()
if cfg.get("prompt_file"):
    Path(cfg["prompt_file"]).write_text(str(len(prompt)), encoding="utf-8")
thread_id = cfg.get("thread_id")
if thread_id:
    root = Path(cfg["session_root"])
    day = root / "2026" / "12" / "28"
    day.mkdir(parents=True, exist_ok=True)
    session_path = day / f"rollout-2026-12-28T00-00-00-{thread_id}.jsonl"
    lines = [
        json.dumps(
            {
                "timestamp": "2026-12-28T00:00:00Z",
                "type": "session_meta",
                "payload": {"id": thread_id},
            }
        )
    ]
    records = cfg.get("session_records") or [
        {
            "five": 10.0,
            "weekly": 10.0,
            "tokens": {
                "input_tokens": 100,
                "cached_input_tokens": 10,
                "output_tokens": 40,
                "reasoning_output_tokens": 5,
                "total_tokens": 155,
            },
        }
    ]
    for record in records:
        payload = {
            "type": "token_count",
            "rate_limits": {
                "limit_id": "codex",
                "plan_type": "team",
                "primary": {
                    "window_minutes": 300,
                    "used_percent": record["five"],
                    "resets_at": 1900000000,
                },
                "secondary": {
                    "window_minutes": 10080,
                    "used_percent": record["weekly"],
                    "resets_at": 1900000000,
                },
            },
        }
        if record.get("tokens") is not None:
            payload["info"] = {
                "total_token_usage": record["tokens"],
                "last_token_usage": record["tokens"],
            }
        lines.append(
            json.dumps(
                {
                    "timestamp": "2026-12-28T00:00:00Z",
                    "type": "event_msg",
                    "payload": payload,
                }
            )
        )
    session_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    sys.stdout.write(json.dumps({"type": "thread.started", "thread_id": thread_id}) + "\n")
    sys.stdout.flush()
for line in cfg.get("raw_lines") or []:
    sys.stdout.write(line + "\n")
    sys.stdout.flush()
live = cfg.get("live_event")
if live is not None:
    sys.stdout.write(json.dumps(live, ensure_ascii=False) + "\n")
    sys.stdout.flush()
    if cfg.get("ready_file"):
        Path(cfg["ready_file"]).write_text("ready", encoding="utf-8")
    wait_file = cfg.get("wait_file")
    if wait_file:
        deadline = time.monotonic() + 20
        while not Path(wait_file).exists() and time.monotonic() < deadline:
            time.sleep(0.05)
for event in cfg.get("events") or []:
    text = event if isinstance(event, str) else json.dumps(event, ensure_ascii=False)
    sys.stdout.write(text + "\n")
    sys.stdout.flush()
if cfg.get("loop_events"):
    deadline = time.monotonic() + float(cfg.get("loop_seconds", 30))
    while time.monotonic() < deadline:
        sys.stdout.write(
            json.dumps(
                {"type": "item.completed", "item": {"type": "agent_message", "text": "계속 진행"}},
                ensure_ascii=False,
            )
            + "\n"
        )
        sys.stdout.flush()
        time.sleep(0.05)
delay = float(cfg.get("sleep_seconds") or 0)
if delay > 0:
    time.sleep(delay)
out_path = None
for index, value in enumerate(args):
    if value == "-o" and index + 1 < len(args):
        out_path = Path(args[index + 1])
if out_path is not None and cfg.get("write_output", True):
    if "output_text" in cfg:
        out_path.write_text(cfg["output_text"], encoding="utf-8")
    else:
        out_path.write_text(json.dumps(cfg.get("output", {}), ensure_ascii=False), encoding="utf-8")
raise SystemExit(int(cfg.get("exit_code", 0)))
"""


def _git(repo: Path, *args: str) -> str:
    completed = subprocess.run(  # noqa: S603
        ["git", *args],  # noqa: S607
        cwd=repo,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return completed.stdout.strip()


def _make_repo(root: Path) -> dict[str, object]:
    repo = root / "repo"
    repo.mkdir(parents=True)
    _git(repo, "init", "-q")
    _git(repo, "symbolic-ref", "HEAD", "refs/heads/main")
    _git(repo, "config", "user.email", "astra-watch-test@example.invalid")
    _git(repo, "config", "user.name", "Astra Watch Test")
    (repo / "docs" / "orchestration").mkdir(parents=True)
    (repo / "docs" / "orchestration" / "roles.yaml").write_text(
        (REPO_ROOT / "docs" / "orchestration" / "roles.yaml").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    (repo / "docs" / "design-principles.md").write_text(
        (REPO_ROOT / "docs" / "design-principles.md").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    (repo / ".gitignore").write_text(
        (REPO_ROOT / ".gitignore").read_text(encoding="utf-8"), encoding="utf-8"
    )
    (repo / "docs" / "adr").mkdir(parents=True)
    (repo / "docs" / "adr" / "README.md").write_text("# ADR\n", encoding="utf-8")
    (repo / "docs" / "adr" / "0001-adopted.md").write_text(
        "# ADR-0001 기존 결정\n\n> **상태**: 채택\n\nUNIQUE_ADOPTED_ADR_MARKER\n",
        encoding="utf-8",
    )
    (repo / "src").mkdir()
    (repo / "src" / "app.py").write_text(
        "def value():\n    return 1\n\nRELATED_FILE_MARKER = True\n",
        encoding="utf-8",
    )
    (repo / "tests").mkdir()
    (repo / "tests" / "test_app.py").write_text(
        "from src.app import value\n\n\ndef test_value():\n    assert value() == 1\n",
        encoding="utf-8",
    )
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "chore: 기준 커밋")
    main_sha = _git(repo, "rev-parse", "HEAD")
    _git(repo, "checkout", "-q", "-b", "feature")
    (repo / "src" / "app.py").write_text(
        "def value():\n    return 2\n\nRELATED_FILE_MARKER = True\n",
        encoding="utf-8",
    )
    (repo / "tests" / "test_app.py").write_text(
        "from src.app import value\n\n\ndef test_value():\n    assert value() == 2\n",
        encoding="utf-8",
    )
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "feat: 변경")
    commit = _git(repo, "rev-parse", "HEAD")
    return {"repo": repo, "main": main_sha, "commit": commit}


def _write_session(root: Path, name: str) -> Path:
    day = root / "2026" / "12" / "28"
    day.mkdir(parents=True, exist_ok=True)
    path = day / f"{name}.jsonl"
    line = {
        "timestamp": "2026-12-27T12:00:00Z",
        "type": "event_msg",
        "payload": {
            "type": "token_count",
            "rate_limits": {
                "limit_id": "codex",
                "plan_type": "team",
                "primary": {
                    "window_minutes": 300,
                    "used_percent": 10.0,
                    "resets_at": RESETS_AT,
                },
                "secondary": {
                    "window_minutes": 10080,
                    "used_percent": 10.0,
                    "resets_at": RESETS_AT,
                },
            },
        },
    }
    path.write_text(json.dumps(line) + "\n", encoding="utf-8")
    return path


def _make_fake(tmp_path: Path, sessions: Path) -> dict[str, object]:
    fake_dir = tmp_path / "fake"
    fake_dir.mkdir(exist_ok=True)
    script = fake_dir / "fake_codex.py"
    script.write_text(FAKE_CODEX, encoding="utf-8")
    if os.name == "nt":
        executable = fake_dir / "fake_codex.cmd"
        executable.write_text(f'@"{sys.executable}" "{script}" %*', encoding="utf-8")
    else:
        script.chmod(0o755)
        executable = script
    return {
        "dir": fake_dir,
        "bin": str(executable),
        "config": fake_dir / "fake_codex_config.json",
        "session_root": sessions,
        "prompt_file": tmp_path / "observed" / "prompt-len.txt",
    }


def _set_fake(fake: dict[str, object], **overrides: object) -> dict[str, object]:
    Path(str(fake["prompt_file"])).parent.mkdir(parents=True, exist_ok=True)
    config: dict[str, object] = {
        "prompt_file": str(fake["prompt_file"]),
        "session_root": str(fake["session_root"]),
        "thread_id": "thread-watch-0001",
        "write_output": True,
        "exit_code": 0,
        "output": {},
    }
    config.update(overrides)
    Path(str(fake["config"])).write_text(
        json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return fake


def _gate_output(commit: str, **overrides: object) -> dict[str, object]:
    output: dict[str, object] = {
        "reviewed_commit": commit,
        "verdict": "approved",
        "blocking": [],
        "advisory": [],
        "unverified": [],
        "wrong_if": [],
    }
    output.update(overrides)
    return output


def _design_output(**overrides: object) -> dict[str, object]:
    sections = [
        "## 1. 쟁점\n\n쟁점",
        "## 2. 제약\n\n제약",
        "## 3. 선택지\n\n| 선택지 | 장점 | 단점·비용 |\n| --- | --- | --- |\n| A | 장점 | 단점 |\n| B | 장점 | 단점 |",
        "## 4. 결정\n\n결정",
        "## 5. 기각한 대안과 이유\n\n기각",
        "## 6. 번복 조건\n\n번복",
        "## 7. 이 판정이 틀릴 수 있는 조건\n\n가정",
        "## 8. 관련 파일\n\n- 정본 코드: `src/app.py`",
        "## 9. 검증과 결과\n\n- 검증 명령·시험: `uv run pytest`",
    ]
    markdown = (
        "# ADR-0004 테스트 결정\n\n"
        "> **상태**: 제안\n"
        "> **결정자**: Astra 설계 판정\n\n" + "\n\n".join(sections) + "\n"
    )
    output: dict[str, object] = {
        "adr_markdown": markdown,
        "conflicts_with_existing": False,
        "conflict_details": [],
    }
    output.update(overrides)
    return output


def _capsule(tmp_path: Path, objective: str = "RELATED_CHANGE를 안전하게 만든다") -> Path:
    path = tmp_path / "task_astra_watch.yaml"
    path.write_text(
        "\n".join(
            [
                'task_id: "task_astra_watch"',
                f'objective: "{objective}"',
                "acceptance:",
                '  - "기존 동작을 보존한다"',
                "counterexamples:",
                '  - "tests/test_app.py 단언이 약화되면 차단"',
                "preserve_behavior:",
                '  - "value() 공개 계약"',
                "verification_commands:",
                '  - "uv run pytest tests/test_app.py -q"',
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    return path


def _verification(tmp_path: Path) -> Path:
    path = tmp_path / "verification.json"
    path.write_text(
        json.dumps(
            {
                "schema": "ORCA_WORKER_DONE_V2",
                "verification": [
                    {
                        "command": "uv run pytest tests/test_app.py -q",
                        "result": "2 passed",
                        "exit_code": 0,
                        "passed": 2,
                        "failed": 0,
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return path


def _design_request(tmp_path: Path) -> Path:
    path = tmp_path / "design_request.md"
    path.write_text(
        "\n".join(
            [
                "# 설계 판정 요청",
                "",
                "> **요청 id**: `DR-20261228-WATCH`",
                "",
                "## 1. 쟁점",
                "",
                "어떤 구조를 고를지 판단한다.",
                "",
                "## 2. 선택지",
                "",
                "| 선택지 | 내용 | 장점 | 단점·비용 |",
                "| --- | --- | --- | --- |",
                "| A | 내용 0 | 장점 0 | 단점 0 |",
                "| B | 내용 1 | 장점 1 | 단점 1 |",
                "",
                "## 3. 제약",
                "",
                "- 저장소 규칙: docs/design-principles.md",
                "",
                "## 4. 관련 파일 경로",
                "",
                "- `src/app.py`",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    return path


def _astra_env(cwd: Path) -> dict[str, str]:
    env = os.environ.copy()
    env.pop("PYTEST_CURRENT_TEST", None)
    env.pop("CODEX_HOME", None)
    test_home = cwd.parent / "astra-watch-home"
    test_home.mkdir(parents=True, exist_ok=True)
    env["HOME"] = str(test_home)
    env["USERPROFILE"] = str(test_home)
    return env


def _run_astra(
    args: list[str], cwd: Path, *, timeout: float = 30.0
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603
        [sys.executable, str(SCRIPT), *args],
        cwd=cwd,
        env=_astra_env(cwd),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )


def _gate_args(
    repo_data: dict[str, object],
    tmp_path: Path,
    fake: dict[str, object],
    sessions: Path,
    *,
    capsule: Path | None = None,
    extra: list[str] | None = None,
) -> list[str]:
    args = [
        "gate",
        "--repo",
        str(repo_data["repo"]),
        "--roles",
        str(Path(str(repo_data["repo"])) / "docs" / "orchestration" / "roles.yaml"),
        "--sessions-root",
        str(sessions),
        "--now",
        NOW,
        "--codex-bin",
        str(fake["bin"]),
        "--commit",
        str(repo_data["commit"]),
        "--capsule",
        str(capsule or _capsule(tmp_path)),
        "--verification",
        str(_verification(tmp_path)),
        "--base",
        "main",
    ]
    if extra:
        args.extend(extra)
    return args


def _design_args(
    repo_data: dict[str, object],
    tmp_path: Path,
    fake: dict[str, object],
    sessions: Path,
    request: Path,
    out: Path,
    *,
    extra: list[str] | None = None,
) -> list[str]:
    args = [
        "design",
        "--repo",
        str(repo_data["repo"]),
        "--roles",
        str(Path(str(repo_data["repo"])) / "docs" / "orchestration" / "roles.yaml"),
        "--sessions-root",
        str(sessions),
        "--now",
        NOW,
        "--codex-bin",
        str(fake["bin"]),
        "--request",
        str(request),
        "--out",
        str(out),
    ]
    if extra:
        args.extend(extra)
    return args


def _runtime_dir(repo_data: dict[str, object]) -> Path:
    return Path(str(repo_data["repo"])) / "data" / "orchestration"


def _ledger_entries(repo_data: dict[str, object]) -> list[dict[str, object]]:
    ledger = _runtime_dir(repo_data) / "ledger.jsonl"
    return [
        json.loads(line) for line in ledger.read_text(encoding="utf-8").splitlines() if line.strip()
    ]


def test_watch_streams_event_before_codex_finishes(tmp_path: Path) -> None:
    repo_data = _make_repo(tmp_path)
    sessions = tmp_path / "sessions"
    _write_session(sessions, "seed")
    fake = _make_fake(tmp_path, sessions)
    ready_file = tmp_path / "ready.flag"
    wait_file = tmp_path / "release.flag"
    _set_fake(
        fake,
        live_event={
            "type": "item.started",
            "item": {"type": "command_execution", "command": "echo LIVE_MARKER"},
        },
        ready_file=str(ready_file),
        wait_file=str(wait_file),
        events=[{"type": "item.completed", "item": {"type": "agent_message", "text": "보고 완료"}}],
        output=_gate_output(str(repo_data["commit"])),
    )
    args = _gate_args(repo_data, tmp_path, fake, sessions, extra=["--watch"])
    repo = Path(str(repo_data["repo"]))
    proc = subprocess.Popen(  # noqa: S603
        [sys.executable, str(SCRIPT), *args],
        cwd=repo,
        env=_astra_env(repo),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    lines: list[str] = []
    received: queue.Queue[str | None] = queue.Queue()

    def _read_stderr() -> None:
        try:
            assert proc.stderr is not None
            for line in proc.stderr:
                received.put(line)
        finally:
            received.put(None)

    reader = threading.Thread(target=_read_stderr, daemon=True)
    reader.start()
    try:
        found = False
        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline:
            try:
                item = received.get(timeout=max(0.1, deadline - time.monotonic()))
            except queue.Empty:
                break
            if item is None:
                break
            lines.append(item)
            if "echo LIVE_MARKER" in item and "실행 명령" in item:
                found = True
                assert not wait_file.exists()
                break
        assert found, "".join(lines)
        wait_file.write_text("go", encoding="utf-8")
        proc.wait(timeout=20)
        reader.join(timeout=5)
        while True:
            try:
                item = received.get_nowait()
            except queue.Empty:
                break
            if item is not None:
                lines.append(item)
        stdout = proc.stdout.read() if proc.stdout is not None else ""
    finally:
        wait_file.write_text("go", encoding="utf-8")
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)
    stderr = "".join(lines)
    assert proc.returncode == 0, stdout + stderr
    assert "끝" in stderr
    assert "판정=approved" in stderr
    assert "종료 코드=0" in stderr


def test_watch_does_not_change_verdict_exit_code_or_stdout(tmp_path: Path) -> None:
    origin = _make_repo(tmp_path / "origin")
    off_repo = tmp_path / "off"
    on_repo = tmp_path / "on"
    shutil.copytree(Path(str(origin["repo"])), off_repo)
    shutil.copytree(Path(str(origin["repo"])), on_repo)
    for repo in (off_repo, on_repo):
        (repo / ".git" / "orca_verification_records.key").write_text(
            SIGNING_KEY + "\n", encoding="utf-8"
        )
    sessions_off = tmp_path / "sessions_off"
    sessions_on = tmp_path / "sessions_on"
    _write_session(sessions_off, "seed")
    _write_session(sessions_on, "seed")
    fake = _make_fake(tmp_path, sessions_off)
    output = _gate_output(str(origin["commit"]))
    off_data = {"repo": off_repo, "main": origin["main"], "commit": origin["commit"]}
    on_data = {"repo": on_repo, "main": origin["main"], "commit": origin["commit"]}

    _set_fake(fake, output=output)
    off_result = _run_astra(_gate_args(off_data, tmp_path, fake, sessions_off), off_repo)
    assert off_result.returncode == 0, off_result.stdout + off_result.stderr
    assert off_result.stderr == ""

    fake["session_root"] = sessions_on
    _set_fake(fake, output=output)
    on_result = _run_astra(
        _gate_args(on_data, tmp_path, fake, sessions_on, extra=["--watch"]), on_repo
    )
    assert on_result.returncode == 0, on_result.stdout + on_result.stderr
    assert "끝" in on_result.stderr
    assert on_result.stdout.replace(str(on_repo), "<REPO>") == off_result.stdout.replace(
        str(off_repo), "<REPO>"
    )

    commit = str(origin["commit"])
    off_verdict = json.loads(
        (_runtime_dir(off_data) / "verdicts" / f"{commit}.json").read_text(encoding="utf-8")
    )
    on_verdict = json.loads(
        (_runtime_dir(on_data) / "verdicts" / f"{commit}.json").read_text(encoding="utf-8")
    )
    assert on_verdict == off_verdict

    off_entry = _ledger_entries(off_data)[0]
    on_entry = _ledger_entries(on_data)[0]
    off_entry.pop("duration_seconds", None)
    on_entry.pop("duration_seconds", None)
    assert on_entry == off_entry


def test_watch_ignores_broken_lines_unknown_events_and_terminal_controls(
    tmp_path: Path,
) -> None:
    repo_data = _make_repo(tmp_path)
    sessions = tmp_path / "sessions"
    _write_session(sessions, "seed")
    fake = _make_fake(tmp_path, sessions)
    _set_fake(
        fake,
        raw_lines=["not json at all {", "{broken json"],
        events=[
            {"type": "unknown.event", "text": "UNKNOWN_SECRET"},
            {
                "type": "item.started",
                "item": {
                    "type": "command_execution",
                    "command": "echo hi\r\x1b]0;TITLE\x07\x1b[31m\x9b2J",
                },
            },
            {
                "type": "item.completed",
                "item": {
                    "type": "command_execution",
                    "command": "echo hi",
                    "aggregated_output": "OUTPUT_BODY_SECRET\nline2",
                    "exit_code": 0,
                },
            },
            {
                "type": "item.completed",
                "item": {"type": "reasoning", "text": "생각\x1b[2J\x9b31m\x07\r끝"},
            },
            {
                "type": "item.completed",
                "item": {"type": "agent_message", "text": "메시지" + "가" * 500},
            },
            {
                "type": "turn.completed",
                "usage": {
                    "input_tokens": 10,
                    "cached_input_tokens": 2,
                    "output_tokens": 5,
                    "reasoning_output_tokens": 1,
                    "total_tokens": 18,
                },
            },
            {"type": "weird", "foo": "bar"},
        ],
        output=_gate_output(str(repo_data["commit"])),
    )
    result = _run_astra(
        _gate_args(repo_data, tmp_path, fake, sessions, extra=["--watch"]),
        Path(str(repo_data["repo"])),
    )
    assert result.returncode == 0, result.stdout + result.stderr
    stderr = result.stderr
    for label in ("실행 명령", "생각 요약", "메시지", "토큰 사용량", "끝"):
        assert label in stderr
    assert "echo hi" in stderr
    assert "OUTPUT_BODY_SECRET" not in stderr
    assert "UNKNOWN_SECRET" not in stderr
    for forbidden in ("\x1b", "\x07", "\x9b", "\r"):
        assert forbidden not in stderr
    assert all(len(line) <= 200 for line in stderr.splitlines())
    assert "판정=approved" in stderr


def test_watch_display_write_failure_does_not_break_execution(tmp_path: Path) -> None:
    try:
        from scripts.orchestration import astra_run
    except Exception as exc:
        raise AssertionError(f"astra_run 모듈을 불러오지 못했다: {exc}") from exc

    assert "watch" in inspect.signature(astra_run._run_codex_process).parameters
    watch_cls = getattr(astra_run, "_WatchDisplay", None)
    assert watch_cls is not None

    class BrokenStream:
        def write(self, text: str) -> int:
            raise BrokenPipeError("closed")

        def flush(self) -> None:
            raise BrokenPipeError("closed")

    sessions = tmp_path / "sessions"
    fake = _make_fake(tmp_path, sessions)
    _set_fake(
        fake,
        thread_id="",
        events=[{"type": "item.completed", "item": {"type": "reasoning", "text": "생각 유지"}}],
    )
    command = [*astra_run._command_for_executable(str(fake["bin"])), "exec"]
    run = astra_run._run_codex_process(
        command,
        cwd=tmp_path,
        env=os.environ.copy(),
        prompt="prompt",
        timeout_seconds=10,
        watch=watch_cls(stream=BrokenStream()),
    )
    assert run["returncode"] == 0
    assert run["error"] == ""
    assert "생각 유지" in run["stdout"]


def test_watch_handles_large_stdin_with_large_stderr_without_deadlock(tmp_path: Path) -> None:
    repo_data = _make_repo(tmp_path)
    sessions = tmp_path / "sessions"
    _write_session(sessions, "seed")
    fake = _make_fake(tmp_path, sessions)
    _set_fake(
        fake,
        stderr_first="e" * 200000,
        events=[{"type": "item.completed", "item": {"type": "reasoning", "text": "큰 입력 처리"}}],
        output=_gate_output(str(repo_data["commit"])),
    )
    capsule = _capsule(tmp_path, objective="가" * 250000)
    result = _run_astra(
        _gate_args(
            repo_data,
            tmp_path,
            fake,
            sessions,
            capsule=capsule,
            extra=["--watch"],
        ),
        Path(str(repo_data["repo"])),
        timeout=40.0,
    )
    assert result.returncode == 0, result.stdout + result.stderr[-2000:]
    prompt_len = int(Path(str(fake["prompt_file"])).read_text(encoding="utf-8"))
    assert prompt_len > 200000
    assert "계속" not in result.stderr
    assert "끝" in result.stderr
    assert "판정=approved" in result.stderr


@pytest.mark.parametrize("mode", ["silent", "flood"])
def test_watch_enforces_timeout_with_silent_or_continuous_output(tmp_path: Path, mode: str) -> None:
    repo_data = _make_repo(tmp_path)
    sessions = tmp_path / "sessions"
    _write_session(sessions, "seed")
    fake = _make_fake(tmp_path, sessions)
    if mode == "silent":
        _set_fake(fake, thread_id="", sleep_seconds=30)
    else:
        _set_fake(fake, thread_id="", loop_events=True, loop_seconds=30)
    started = time.monotonic()
    result = _run_astra(
        _gate_args(
            repo_data,
            tmp_path,
            fake,
            sessions,
            extra=["--watch", "--timeout-seconds", "0.8"],
        ),
        Path(str(repo_data["repo"])),
        timeout=20.0,
    )
    elapsed = time.monotonic() - started
    assert result.returncode == 3, result.stdout + result.stderr
    assert elapsed < 15.0
    assert "끝" in result.stderr
    assert "판정=undetermined" in result.stderr
    assert "종료 코드=3" in result.stderr
    if mode == "flood":
        assert "메시지" in result.stderr


def test_design_watch_shows_start_events_and_end(tmp_path: Path) -> None:
    repo_data = _make_repo(tmp_path)
    sessions = tmp_path / "sessions"
    _write_session(sessions, "seed")
    fake = _make_fake(tmp_path, sessions)
    _set_fake(
        fake,
        events=[{"type": "item.completed", "item": {"type": "reasoning", "text": "선택지 비교"}}],
        output=_design_output(),
    )
    request = _design_request(tmp_path)
    out = tmp_path / "adr_watch.md"
    result = _run_astra(
        _design_args(repo_data, tmp_path, fake, sessions, request, out, extra=["--watch"]),
        Path(str(repo_data["repo"])),
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert out.is_file()
    stderr = result.stderr
    assert "역할=design" in stderr
    assert "모델=gpt-6.3-astra" in stderr
    assert "effort=medium" in stderr
    assert "요청=DR-20261228-WATCH" in stderr
    assert "생각 요약" in stderr
    assert "판정=proposed" in stderr
    assert "종료 코드=0" in stderr
