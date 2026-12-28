"""Astra 의 검토·설계·점검이 코디네이터와 같은 맥락을 받는지 확인합니다."""

from __future__ import annotations

from pathlib import Path

from tests import test_astra_audit_20261228 as audit_kit
from tests import test_astra_run_20261228 as run_kit

CONTEXT_PATH = "docs/orchestration/shared_context.md"
MAIN_MARKER = "MAIN_SHARED_DECISION"
BRANCH_MARKER = "BRANCH_TAMPERED_DECISION"


def _commit_context_on_main(repo: Path, text: str) -> None:
    current = run_kit._git(repo, "rev-parse", "--abbrev-ref", "HEAD")
    run_kit._git(repo, "checkout", "-q", "main")
    (repo / CONTEXT_PATH).write_text(text, encoding="utf-8")
    run_kit._git(repo, "add", CONTEXT_PATH)
    run_kit._git(repo, "commit", "-q", "-m", "docs: 공통 맥락")
    run_kit._git(repo, "checkout", "-q", current)


def _run_gate(tmp_path: Path, *, with_context: bool) -> tuple[str, str]:
    repo_data = run_kit._make_repo(tmp_path)
    repo = Path(str(repo_data["repo"]))
    if with_context:
        _commit_context_on_main(repo, f"{MAIN_MARKER}\n")
        (repo / CONTEXT_PATH).write_text(f"{BRANCH_MARKER}\n", encoding="utf-8")
    sessions = tmp_path / "sessions"
    run_kit._write_session(sessions, "seed", five=10.0, weekly=10.0)
    fake = run_kit._set_fake(
        run_kit._make_fake(tmp_path, sessions),
        output=run_kit._gate_output(str(repo_data["commit"])),
        thread_id="thread-context",
    )
    done = run_kit._run_astra(run_kit._gate_args(repo_data, tmp_path, fake, sessions), repo)
    assert done.returncode == 0, done.stdout + done.stderr
    return Path(str(fake["prompt_file"])).read_text(encoding="utf-8"), done.stdout


def test_gate_receives_main_context_not_branch_content(tmp_path: Path) -> None:
    prompt, stdout = _run_gate(tmp_path, with_context=True)
    assert "코디네이터의 조언자" in prompt
    assert MAIN_MARKER in prompt
    assert BRANCH_MARKER not in prompt
    assert prompt.index(MAIN_MARKER) < prompt.index("Capsule 명세 (JSON")
    assert "공통 맥락 포함: sha256=" in stdout


def test_gate_without_context_file_still_runs_and_says_so(tmp_path: Path) -> None:
    prompt, stdout = _run_gate(tmp_path, with_context=False)
    assert "SHARED_CONTEXT" not in prompt
    assert "공통 맥락 없음" in stdout


def test_design_receives_shared_context(tmp_path: Path) -> None:
    repo_data = run_kit._make_repo(tmp_path)
    repo = Path(str(repo_data["repo"]))
    _commit_context_on_main(repo, f"{MAIN_MARKER}\n")
    sessions = tmp_path / "sessions"
    run_kit._write_session(sessions, "seed", five=10.0, weekly=10.0)
    fake = run_kit._set_fake(
        run_kit._make_fake(tmp_path, sessions),
        output=run_kit._design_output(),
        thread_id="thread-context-design",
    )
    request = run_kit._design_request(tmp_path, choices=2, related=["src/app.py"])
    done = run_kit._run_astra(
        run_kit._design_args(
            repo_data, tmp_path, fake, sessions, request, tmp_path / "adr-0004.md"
        ),
        repo,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    prompt = Path(str(fake["prompt_file"])).read_text(encoding="utf-8")
    assert MAIN_MARKER in prompt
    assert prompt.index(MAIN_MARKER) < prompt.index("## 요청 파일")


def test_audit_receives_shared_context(tmp_path: Path) -> None:
    repo_data = audit_kit._make_repo(tmp_path)
    repo = Path(str(repo_data["repo"]))
    _commit_context_on_main(repo, f"{MAIN_MARKER}\n")
    sessions = tmp_path / "sessions"
    audit_kit._write_session(sessions, "seed", five=10.0, weekly=10.0)
    fake = audit_kit._set_fake(
        audit_kit._make_fake(tmp_path),
        sessions,
        output=audit_kit._audit_output(files_reviewed=["src/app.py"], findings=[]),
    )
    done = audit_kit._run_astra(
        audit_kit._audit_args(repo_data, fake, sessions, paths=["src/app.py"]), repo
    )
    assert done.returncode == 0, done.stdout + done.stderr
    prompt = Path(str(fake["prompt_file"])).read_text(encoding="utf-8")
    assert MAIN_MARKER in prompt
    assert prompt.index(MAIN_MARKER) < prompt.index("## 1. 대상 파일")


def test_repository_context_file_has_decisions_and_no_private_data() -> None:
    text = (Path(__file__).resolve().parents[1] / CONTEXT_PATH).read_text(encoding="utf-8")
    for heading in ("사용자 결정", "사용자가 요청하지 않으면 하지 않는 일", "되풀이된 함정"):
        assert heading in text
    assert "@" not in text
