from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
NOW = "2026-12-28T01:00:00Z"
RESETS_AT = 1900000000
TEMPLATE_MARKER = "실제로 비교한 선택지를 2개 이상 적습니다."

FAKE_CODEX = """#!/usr/bin/env python3
import json
import sys
from pathlib import Path

here = Path(__file__).resolve().parent
cfg = json.loads((here / "fake_config.json").read_text(encoding="utf-8"))
args = sys.argv[1:]
prompt = sys.stdin.read()
if cfg.get("prompt_file"):
    Path(cfg["prompt_file"]).write_text(prompt, encoding="utf-8")
if cfg.get("args_file"):
    Path(cfg["args_file"]).write_text(json.dumps(args, ensure_ascii=False), encoding="utf-8")
out_path = None
for index, value in enumerate(args):
    if value == "-o" and index + 1 < len(args):
        out_path = Path(args[index + 1])
if out_path is not None:
    if "output_text" in cfg:
        out_path.write_text(cfg["output_text"], encoding="utf-8")
    else:
        out_path.write_text(json.dumps(cfg["output"], ensure_ascii=False), encoding="utf-8")
print(json.dumps({"type": "thread.started", "thread_id": "thread-fake"}))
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


def _make_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir(parents=True)
    _git(repo, "init", "-q")
    _git(repo, "symbolic-ref", "HEAD", "refs/heads/main")
    _git(repo, "config", "user.email", "astra-test@example.invalid")
    _git(repo, "config", "user.name", "Astra Test")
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
    adr_dir = repo / "docs" / "adr"
    adr_dir.mkdir(parents=True)
    (adr_dir / "README.md").write_text("# ADR\n", encoding="utf-8")
    (adr_dir / "0000-template.md").write_text(
        (REPO_ROOT / "docs" / "adr" / "0000-template.md").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    (adr_dir / "0001-adopted.md").write_text(
        "# ADR-0001 기존 결정\n\n> **상태**: 채택\n\nADOPTED_MARKER\n",
        encoding="utf-8",
    )
    (adr_dir / "0002-proposed.md").write_text(
        "# ADR-0002 초안\n\n> **상태**: 제안\n\nPROPOSED_MARKER\n",
        encoding="utf-8",
    )
    (adr_dir / "0005-superseded.md").write_text(
        "# ADR-0005 이전 결정\n\n> **상태**: 대체됨\n\nSUPERSEDED_MARKER\n",
        encoding="utf-8",
    )
    (repo / "src").mkdir()
    (repo / "src" / "app.py").write_text("def value():\n    return 1\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "chore: 기준 커밋")
    _git(repo, "checkout", "-q", "-b", "feature")
    return repo


def _write_seed_session(sessions: Path) -> None:
    day = sessions / "2026" / "12" / "28"
    day.mkdir(parents=True, exist_ok=True)
    payload = {
        "type": "token_count",
        "rate_limits": {
            "limit_id": "codex",
            "plan_type": "team",
            "primary": {"window_minutes": 300, "used_percent": 10.0, "resets_at": RESETS_AT},
            "secondary": {
                "window_minutes": 10080,
                "used_percent": 10.0,
                "resets_at": RESETS_AT,
            },
        },
    }
    line = {
        "timestamp": "2026-12-27T12:00:00Z",
        "type": "event_msg",
        "payload": payload,
    }
    (day / "seed.jsonl").write_text(json.dumps(line) + "\n", encoding="utf-8")


def _make_fake(tmp_path: Path) -> dict[str, Path]:
    fake_dir = tmp_path / "fake"
    fake_dir.mkdir(exist_ok=True)
    script = fake_dir / "fake_codex.py"
    script.write_text(FAKE_CODEX, encoding="utf-8")
    if os.name == "nt":
        executable = fake_dir / "fake_codex.cmd"
        executable.write_text(f'@"{sys.executable}" "{script}" %*', encoding="utf-8")
    else:
        script.chmod(0o755)
    return {
        "bin": fake_dir / "fake_codex.cmd" if os.name == "nt" else script,
        "config": fake_dir / "fake_config.json",
        "prompt_file": tmp_path / "observed_prompt.txt",
        "args_file": tmp_path / "observed_args.json",
    }


def _configure_fake(
    fake: dict[str, Path], output: dict[str, object] | None = None, text: str | None = None
) -> None:
    config: dict[str, object] = {
        "prompt_file": str(fake["prompt_file"]),
        "args_file": str(fake["args_file"]),
    }
    if text is not None:
        config["output_text"] = text
    else:
        config["output"] = output or {}
    fake["config"].write_text(json.dumps(config, ensure_ascii=False), encoding="utf-8")


def _design_markdown(title: str = "# ADR-XXXX 테스트 결정") -> str:
    sections = [
        "## 1. 쟁점\n\n쟁점",
        "## 2. 제약\n\n제약",
        "## 3. 선택지\n\n| 선택지 | 장점 | 단점·비용 |\n| --- | --- | --- |\n| A | 장점 | 단점 |\n| B | 장점 | 단점 |",
        "## 4. 결정\n\n결정",
        "## 5. 기각한 대안과 이유\n\n기각",
        "## 6. 번복 조건\n\n번복",
        "## 7. 이 판정이 틀릴 수 있는 조건\n\n가정",
        "## 8. 관련 파일\n\n- 관련 결정: ADR-0001 참조\n- 정본 코드: `src/app.py`",
        "## 9. 검증과 결과\n\n- 검증 명령·시험: `uv run pytest`",
    ]
    return (
        f"{title}\n\n"
        "> **상태**: 제안\n"
        "> **결정자**: Astra 설계 판정\n\n" + "\n\n".join(sections) + "\n"
    )


def _design_output(markdown: str) -> dict[str, object]:
    return {
        "adr_markdown": markdown,
        "conflicts_with_existing": False,
        "conflict_details": [],
    }


def _request(path: Path) -> Path:
    path.write_text(
        "\n".join(
            [
                "# 설계 판정 요청",
                "",
                "> **요청 id**: `DR-ASTRA-NUMBER`",
                "",
                "## 1. 쟁점",
                "",
                "번호 결정을 시험한다.",
                "",
                "## 2. 선택지",
                "",
                "| 선택지 | 내용 | 장점 | 단점·비용 |",
                "| --- | --- | --- | --- |",
                "| A | 내용 A | 장점 A | 단점 A |",
                "| B | 내용 B | 장점 B | 단점 B |",
                "",
                "## 3. 제약",
                "",
                "- 저장소 규칙: docs/design-principles.md",
                "",
                "## 4. 관련 파일 경로",
                "",
                "- `src/app.py`",
                "",
                "## 5. 기존 ADR",
                "",
                "- ADR-0001",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    return path


def _run_astra(
    repo: Path, fake: dict[str, Path], request: Path, out: Path
) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env.pop("PYTEST_CURRENT_TEST", None)
    env.pop("CODEX_HOME", None)
    test_home = repo.parent / "astra-test-home"
    test_home.mkdir(parents=True, exist_ok=True)
    env["HOME"] = str(test_home)
    env["USERPROFILE"] = str(test_home)
    script = REPO_ROOT / "scripts" / "orchestration" / "astra_run.py"
    args = [
        sys.executable,
        str(script),
        "design",
        "--repo",
        str(repo),
        "--roles",
        str(repo / "docs" / "orchestration" / "roles.yaml"),
        "--sessions-root",
        str(repo.parent / "sessions"),
        "--now",
        NOW,
        "--codex-bin",
        str(fake["bin"]),
        "--request",
        str(request),
        "--out",
        str(out),
    ]
    return subprocess.run(  # noqa: S603
        args,
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30.0,
    )


def _setup(tmp_path: Path) -> tuple[Path, dict[str, Path], Path]:
    repo = _make_repo(tmp_path)
    _write_seed_session(tmp_path / "sessions")
    fake = _make_fake(tmp_path)
    request = _request(tmp_path / "request.md")
    return repo, fake, request


def test_design_prompt_includes_next_number_and_template(tmp_path: Path) -> None:
    repo, fake, request = _setup(tmp_path)
    _configure_fake(fake, output=_design_output(_design_markdown()))
    out = tmp_path / "out-prompt.adr.md"
    result = _run_astra(repo, fake, request, out)
    assert result.returncode == 0, result.stdout + result.stderr
    prompt = fake["prompt_file"].read_text(encoding="utf-8")
    assert "ADR-0006" in prompt
    assert TEMPLATE_MARKER in prompt
    assert "ADR 양식" in prompt


def test_design_placeholder_title_number_is_filled_by_runner(tmp_path: Path) -> None:
    repo, fake, request = _setup(tmp_path)
    _configure_fake(fake, output=_design_output(_design_markdown("# ADR-XXXX 테스트 결정")))
    out = tmp_path / "out-placeholder.adr.md"
    result = _run_astra(repo, fake, request, out)
    assert result.returncode == 0, result.stdout + result.stderr
    assert out.is_file()
    text = out.read_text(encoding="utf-8")
    assert text.startswith("# ADR-0006 테스트 결정")
    assert "ADR-0001 참조" in text
    assert "ADR-XXXX" not in text


def test_design_wrong_title_number_is_replaced_without_touching_body(tmp_path: Path) -> None:
    repo, fake, request = _setup(tmp_path)
    _configure_fake(fake, output=_design_output(_design_markdown("# ADR-0001 테스트 결정")))
    out = tmp_path / "out-wrong.adr.md"
    result = _run_astra(repo, fake, request, out)
    assert result.returncode == 0, result.stdout + result.stderr
    assert out.is_file()
    text = out.read_text(encoding="utf-8")
    assert text.startswith("# ADR-0006 테스트 결정")
    assert "관련 결정: ADR-0001 참조" in text


def test_design_missing_section_is_rejected_and_preserved(tmp_path: Path) -> None:
    repo, fake, request = _setup(tmp_path)
    markdown = _design_markdown().replace("## 7. 이 판정이 틀릴 수 있는 조건\n\n가정\n\n", "")
    assert "## 7." not in markdown
    _configure_fake(fake, output=_design_output(markdown))
    out = tmp_path / "out-missing.adr.md"
    result = _run_astra(repo, fake, request, out)
    assert result.returncode == 2
    assert not out.exists()
    rejected = tmp_path / "out-missing.adr.md.rejected.md"
    assert rejected.is_file()
    assert (
        rejected.read_text(encoding="utf-8").splitlines()[0].split(".")[0].endswith("판정이 아니다")
    )
    assert "ADR 7절" in rejected.read_text(encoding="utf-8")
    assert "ADR-XXXX 테스트 결정" in rejected.read_text(encoding="utf-8")
    assert str(rejected) in result.stdout
    assert "ADR 7절" in result.stdout


def test_design_rejected_file_is_not_overwritten(tmp_path: Path) -> None:
    repo, fake, request = _setup(tmp_path)
    markdown = _design_markdown().replace("> **상태**: 제안", "> **상태**: 채택")
    _configure_fake(fake, output=_design_output(markdown))
    out = tmp_path / "out-existing.adr.md"
    rejected = tmp_path / "out-existing.adr.md.rejected.md"
    rejected.write_text("KEEP_SENTINEL\n", encoding="utf-8")
    result = _run_astra(repo, fake, request, out)
    assert result.returncode == 2
    assert not out.exists()
    assert rejected.read_text(encoding="utf-8") == "KEEP_SENTINEL\n"
    assert str(rejected) in result.stdout
    assert "기존 파일 유지" in result.stdout
