"""tests/test_frontend_verify_env_20261216.py

프런트 검증 환경(시드 안전장치·직행 링크 표·문서·실행기·병합 게이트)을 고정하는 시험입니다.
게이트와 실행기 분기는 임시 git 저장소와 모의 pytest 러너로 검증하며 실제 브라우저를 띄우지 않습니다.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
DOC_PATH = REPO_ROOT / "docs" / "ops" / "frontend_verify_env.md"
SKILL_PATH = REPO_ROOT / ".agents" / "skills" / "frontend-verify" / "SKILL.md"
RUNNER_PATH = REPO_ROOT / "scripts" / "frontend_verify.py"
GATE_PATH = REPO_ROOT / "scripts" / "premerge_frontend_verify_gate.py"
PRECOMMIT_PATH = REPO_ROOT / ".pre-commit-config.yaml"
UI_ROUTES_PATH = REPO_ROOT / "src" / "app" / "api" / "ui.py"
APP_TSX_PATH = REPO_ROOT / "frontend" / "src" / "App.tsx"
PACKAGE_JSON_PATH = REPO_ROOT / "frontend" / "package.json"


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - 테스트가 고정된 git 인자를 호출합니다
        ["git", *args],  # noqa: S607 - 테스트용 Git 실행 파일입니다
        cwd=repo,
        capture_output=True,
        text=True,
        check=False,
    )


def _init_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    assert _git(repo, "init", "-b", "main").returncode == 0
    assert _git(repo, "config", "user.email", "verify@test.local").returncode == 0
    assert _git(repo, "config", "user.name", "Verify Test").returncode == 0
    (repo / "README.md").write_text("base\n", encoding="utf-8")
    assert _git(repo, "add", "README.md").returncode == 0
    assert _git(repo, "commit", "-m", "chore: 초기 커밋").returncode == 0
    return repo


def _merge_branch(repo: Path, branch: str, relpath: str) -> str:
    assert _git(repo, "checkout", "-b", branch).returncode == 0
    target = repo / relpath
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("changed\n", encoding="utf-8")
    assert _git(repo, "add", relpath).returncode == 0
    assert _git(repo, "commit", "-m", f"feat: {relpath} 변경").returncode == 0
    assert _git(repo, "checkout", "main").returncode == 0
    merge = _git(repo, "merge", "--no-commit", "--no-ff", branch)
    assert merge.returncode == 0, merge.stderr
    merge_head = _git(repo, "rev-parse", "MERGE_HEAD")
    assert merge_head.returncode == 0
    return merge_head.stdout.strip()


def _write_shared_evidence(
    repo: Path,
    *,
    tree: str,
    exit_code: int = 0,
    worktree_clean: bool = True,
    journeys: list[dict[str, str]] | None = None,
) -> Path:
    path = repo / ".cache" / "frontend_verify_evidence.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    if journeys is None:
        journeys = [
            {
                "nodeid": "tests/e2e/test_react_spa.py::test_react_spa_dashboard_renders",
                "outcome": "passed",
            }
        ]
    path.write_text(
        json.dumps(
            {
                "schema": "FRONTEND_VERIFY_V1",
                "commit": "abc",
                "tree": tree,
                "worktree_clean": worktree_clean,
                "executed_at": "2026-12-20T00:00:00+00:00",
                "journeys": journeys,
                "failure_screenshots": [],
                "exit_code": exit_code,
            }
        ),
        encoding="utf-8",
    )
    return path


def _run_gate(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    msg_file = repo / "COMMIT_EDITMSG"
    msg_file.write_text("merge branch\n", encoding="utf-8")
    return subprocess.run(  # noqa: S603 - 검증 대상 게이트 스크립트를 호출합니다
        [sys.executable, str(GATE_PATH), str(msg_file), *args],
        cwd=repo,
        capture_output=True,
        text=True,
        check=False,
    )


def _seed_env(**overrides: str) -> dict[str, str]:
    env = os.environ.copy()
    env.pop("ALLOW_DEMO_SEED", None)
    env.pop("DEMO_MEMBER_PASSWORD", None)
    env.setdefault("SECRET_KEY", "test-only-secret-key-at-least-32-characters")
    env.update(overrides)
    return env


# ---------------------------------------------------------------------------
# (a) 시드 스크립트 안전장치
# ---------------------------------------------------------------------------


def test_seed_requires_allow_demo_seed_env() -> None:
    proc = subprocess.run(
        [sys.executable, "scripts/seed_demo_member.py", "--password", "test"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
        env=_seed_env(),
    )
    assert proc.returncode == 1
    assert "ALLOW_DEMO_SEED=1" in proc.stdout


def test_seed_requires_password_argument_or_env() -> None:
    proc = subprocess.run(
        [sys.executable, "scripts/seed_demo_member.py"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
        env=_seed_env(ALLOW_DEMO_SEED="1"),
    )
    assert proc.returncode == 1
    assert "비밀번호가 필요합니다" in proc.stdout


def test_seed_rejects_whitespace_password_before_db_session(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import scripts.seed_demo_member as seed

    def _bomb() -> None:
        raise AssertionError("공백 비밀번호로 DB 세션을 열면 안 됩니다")

    monkeypatch.setenv("ALLOW_DEMO_SEED", "1")
    monkeypatch.delenv("DEMO_MEMBER_PASSWORD", raising=False)
    monkeypatch.setattr(seed, "SessionLocal", _bomb)

    rc = seed.main(["--password", "   "])
    captured = capsys.readouterr()

    assert rc == 1
    assert "비밀번호가 필요합니다" in captured.out


# ---------------------------------------------------------------------------
# (b)(c) 문서·스킬 내용과 라우트 정합성
# ---------------------------------------------------------------------------


def test_ops_doc_documents_seed_safety_and_quant_raw_data_procedure() -> None:
    assert DOC_PATH.is_file(), f"문서가 없습니다: {DOC_PATH}"
    text = DOC_PATH.read_text(encoding="utf-8")

    for required in (
        "ALLOW_DEMO_SEED=1",
        "--password",
        "DEMO_MEMBER_PASSWORD",
        "정량평가 원자료",
        "credit_grade",
        "credit_evaluated_on",
        "reputation_items",
        "non_price_quant_score",
        "BBB0",
        "2026-01-15",
        "아직 입력하지 않았습니다",
    ):
        assert required in text, f"문서에 '{required}' 항목이 없습니다"


def test_verify_skill_documents_startup_seed_links_and_evidence() -> None:
    assert SKILL_PATH.is_file(), f"스킬이 없습니다: {SKILL_PATH}"
    text = SKILL_PATH.read_text(encoding="utf-8")

    assert "name: frontend-verify" in text
    assert "docs/ops/frontend_verify_env.md" in text
    for required in (
        "docker compose up -d",
        "ALLOW_DEMO_SEED=1",
        "DEMO_MEMBER_PASSWORD",
        "정량평가 원자료",
        "홈 대시보드",
        "/bids/",
        "React SPA",
        "scripts/frontend_verify.py",
        "--record",
        "scripts/premerge_frontend_verify_gate.py",
    ):
        assert required in text, f"스킬에 '{required}' 절차가 없습니다"


def _documented_ssr_rows() -> list[dict[str, str]]:
    assert DOC_PATH.is_file(), f"문서가 없습니다: {DOC_PATH}"
    text = DOC_PATH.read_text(encoding="utf-8")
    start = text.index("### 2.2 SSR 화면")
    section = text[start:]
    rows: list[dict[str, str]] = []
    for line in section.splitlines():
        if not line.startswith("| "):
            continue
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) < 4 or cells[0] in {"화면", "---"} or set(cells[0]) <= {"-"}:
            continue
        path_match = re.search(r"`(/[^`]*)`", cells[1])
        if not path_match:
            continue
        rows.append(
            {
                "screen": cells[0],
                "path": path_match.group(1),
                "login": cells[2],
                "dom": cells[3],
            }
        )
    return rows


def _ui_route_blocks() -> dict[str, str]:
    source = UI_ROUTES_PATH.read_text(encoding="utf-8")
    starts = [m.start() for m in re.finditer(r"@router\.get\(", source)]
    blocks: dict[str, str] = {}
    for index, start in enumerate(starts):
        end = starts[index + 1] if index + 1 < len(starts) else len(source)
        block = source[start:end]
        path_match = re.search(r'"([^"]+)"', block)
        if path_match:
            blocks[path_match.group(1)] = block
    return blocks


def test_direct_link_table_matches_ssr_route_definitions_and_auth() -> None:
    rows = _documented_ssr_rows()
    assert rows, "SSR 직행 링크 표를 찾지 못했습니다"
    blocks = _ui_route_blocks()

    documented_paths = {row["path"] for row in rows}
    report_paths = {
        path
        for path in blocks
        if path.endswith(("/report", "/report.pdf", "/strategy/print", "/strategy/report.pdf"))
    }
    actual_screen_paths = set(blocks) - report_paths
    assert documented_paths == actual_screen_paths

    for row in rows:
        block = blocks[row["path"]]
        login = row["login"]
        if login.startswith("로그인 필요"):
            assert "_login_redirect" in block, (
                f"{row['path']} 문서는 로그인 필요인데 코드에 리다이렉트가 없습니다"
            )
            assert "user is None" in block
        elif login.startswith("로그인 불필요"):
            assert "_login_redirect" not in block
            assert "RedirectResponse" in block
        else:
            assert "_login_redirect" not in block
            assert "_compat_redirect" in block or "RedirectResponse" in block


def test_react_spa_direct_link_table_matches_frontend_router_definition() -> None:
    assert DOC_PATH.is_file(), f"문서가 없습니다: {DOC_PATH}"
    text = DOC_PATH.read_text(encoding="utf-8")
    start = text.index("### 2.1 React SPA")
    end = text.index("### 2.2 SSR 화면")
    section = text[start:end]

    paths: list[str] = []
    for line in section.splitlines():
        if not line.startswith("| ") or line.startswith("| 화면"):
            continue
        if set(line.replace("|", "").replace("-", "").strip()) == set():
            continue
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) < 4:
            continue
        path_match = re.search(r"`(/[^`]*)`", cells[1])
        if path_match:
            paths.append(path_match.group(1))

    package = json.loads(PACKAGE_JSON_PATH.read_text(encoding="utf-8"))
    dependencies = {**package.get("dependencies", {}), **package.get("devDependencies", {})}
    assert not any("react-router" in name for name in dependencies)
    assert paths
    assert set(paths) == {"/"}

    app_source = APP_TSX_PATH.read_text(encoding="utf-8")
    assert "react-router" not in app_source
    for marker in (
        "입찰 공고 대시보드",
        "AI 낙찰가 예측 시뮬레이터",
        "하이브리드 RAG 챗봇 (SSE 실시간)",
        "AI 최적 사투가 예측 시뮬레이터",
        "AI 최적 사투가 산출 결과",
        "하이브리드 RAG 챗봇 (Ollama gemma4:e4b + ChromaDB)",
        "공고명 또는 수요기관명 검색...",
    ):
        assert marker in app_source, f"App.tsx 에서 '{marker}' 를 찾지 못했습니다"
        assert marker in section, f"문서 SPA 표에서 '{marker}' 를 찾지 못했습니다"


def test_pre_commit_config_registers_frontend_verify_gate() -> None:
    assert GATE_PATH.is_file(), f"게이트 스크립트가 없습니다: {GATE_PATH}"
    config = PRECOMMIT_PATH.read_text(encoding="utf-8")
    block_start = config.find("premerge-frontend-verify-gate")
    assert block_start >= 0, "pre-commit 설정에 게이트 훅이 등록되지 않았습니다"
    block = config[block_start : block_start + 500]
    assert "python3 scripts/premerge_frontend_verify_gate.py" in block
    assert "stages: [prepare-commit-msg]" in block


# ---------------------------------------------------------------------------
# (d) frontend_verify.py 실행기
# ---------------------------------------------------------------------------


def _run_runner_test(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    pytest_output: str,
    pytest_returncode: int,
) -> tuple[int, dict, list[list[str]]]:
    assert RUNNER_PATH.is_file(), f"실행기가 없습니다: {RUNNER_PATH}"
    from scripts.frontend_verify import run_frontend_verify, run_process

    calls: list[list[str]] = []

    def fake_runner(cmd: Sequence[str]) -> subprocess.CompletedProcess[str]:
        cmd_list = list(cmd)
        calls.append(cmd_list)
        if "pytest" in cmd_list:
            return subprocess.CompletedProcess(
                cmd_list, pytest_returncode, stdout=pytest_output, stderr=""
            )
        return run_process(cmd_list)

    monkeypatch.chdir(repo)
    exit_code, evidence, _ = run_frontend_verify(
        evidence_path=repo / ".orca" / "evidence" / "frontend_verify.json",
        record=True,
        runner=fake_runner,
    )
    return exit_code, evidence, calls


def test_runner_records_journeys_screenshots_tree_clean_and_single_attempt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _init_repo(tmp_path)
    fake_output = (
        "tests/e2e/test_core4_journey.py::test_core4_journey_find_detail_verdict_recommended_price[dispatch] PASSED [ 50%]\n"
        "tests/e2e/test_react_spa.py::test_react_spa_dashboard_renders FAILED [100%]\n"
        "FAILED tests/e2e/test_react_spa.py::test_react_spa_dashboard_renders\n"
    )
    exit_code, evidence, calls = _run_runner_test(
        repo, monkeypatch, pytest_output=fake_output, pytest_returncode=1
    )

    head = _git(repo, "rev-parse", "HEAD").stdout.strip()
    tree = _git(repo, "rev-parse", "HEAD^{tree}").stdout.strip()
    pytest_calls = [call for call in calls if "pytest" in call]

    assert exit_code == 1
    assert len(pytest_calls) == 1, "실패한 여정을 재실행하면 안 됩니다"
    assert "tests/e2e" in pytest_calls[0], "pytest 명령에 tests/e2e 디렉터리가 있어야 합니다"
    assert evidence["schema"] == "FRONTEND_VERIFY_V1"
    assert evidence["commit"] == head
    assert evidence["tree"] == tree
    assert evidence["worktree_clean"] is True
    assert evidence["exit_code"] == 1
    assert evidence["executed_at"]
    assert evidence["journeys"] == [
        {
            "nodeid": "tests/e2e/test_core4_journey.py::test_core4_journey_find_detail_verdict_recommended_price[dispatch]",
            "outcome": "passed",
        },
        {
            "nodeid": "tests/e2e/test_react_spa.py::test_react_spa_dashboard_renders",
            "outcome": "failed",
        },
    ]
    assert evidence["failure_screenshots"] == ["test-results/test_react_spa_dashboard_renders.png"]

    local_evidence = repo / ".orca" / "evidence" / "frontend_verify.json"
    assert json.loads(local_evidence.read_text(encoding="utf-8")) == evidence
    shared_evidence = repo / ".cache" / "frontend_verify_evidence.json"
    assert json.loads(shared_evidence.read_text(encoding="utf-8")) == evidence


def test_runner_records_dirty_worktree_as_false(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _init_repo(tmp_path)
    (repo / "dirty.txt").write_text("uncommitted\n", encoding="utf-8")
    output = "tests/e2e/test_react_spa.py::test_react_spa_dashboard_renders PASSED [100%]\n"
    exit_code, evidence, calls = _run_runner_test(
        repo, monkeypatch, pytest_output=output, pytest_returncode=0
    )

    pytest_calls = [call for call in calls if "pytest" in call]
    assert exit_code == 0
    assert evidence["worktree_clean"] is False
    assert evidence["exit_code"] == 0
    assert len(pytest_calls) == 1
    assert "tests/e2e" in pytest_calls[0], "pytest 명령에 tests/e2e 디렉터리가 있어야 합니다"
    assert evidence["journeys"] == [
        {
            "nodeid": "tests/e2e/test_react_spa.py::test_react_spa_dashboard_renders",
            "outcome": "passed",
        }
    ]
    assert evidence["failure_screenshots"] == []


# ---------------------------------------------------------------------------
# (e) premerge_frontend_verify_gate.py
# ---------------------------------------------------------------------------


def test_gate_passes_normal_commit_without_merge() -> None:
    assert GATE_PATH.is_file()
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        repo = _init_repo(Path(tmp))
        proc = _run_gate(repo, "message")
        assert proc.returncode == 0, proc.stderr
        assert "일반 커밋" in proc.stdout


def test_gate_passes_non_main_branch_merge(tmp_path: Path) -> None:
    assert GATE_PATH.is_file()
    repo = _init_repo(tmp_path)
    assert _git(repo, "checkout", "-b", "feature").returncode == 0
    assert _git(repo, "checkout", "-b", "side", "main").returncode == 0
    (repo / "frontend").mkdir()
    (repo / "frontend" / "App.tsx").write_text("changed\n", encoding="utf-8")
    assert _git(repo, "add", "frontend/App.tsx").returncode == 0
    assert _git(repo, "commit", "-m", "feat: 화면 변경").returncode == 0
    assert _git(repo, "checkout", "feature").returncode == 0
    assert _git(repo, "merge", "--no-commit", "--no-ff", "side").returncode == 0

    proc = _run_gate(repo, "merge")
    assert proc.returncode == 0, proc.stderr
    assert "대상 브랜치(main)가 아닌" in proc.stdout


def test_gate_passes_merge_without_screen_changes_without_evidence(tmp_path: Path) -> None:
    assert GATE_PATH.is_file()
    repo = _init_repo(tmp_path)
    _merge_branch(repo, "docs-only", "docs/ops/notes.md")
    proc = _run_gate(repo, "merge")
    assert proc.returncode == 0, proc.stderr
    assert "화면 변경이 없어" in proc.stdout


@pytest.mark.parametrize(
    "changed_path",
    [
        "frontend/src/App.tsx",
        "src/app/templates/index.html",
        "src/app/static/app.css",
        "src/app/api/ui.py",
        "src/app/main.py",
    ],
)
def test_gate_rejects_screen_merge_without_evidence(tmp_path: Path, changed_path: str) -> None:
    assert GATE_PATH.is_file()
    repo = _init_repo(tmp_path)
    _merge_branch(repo, "screen-change", changed_path)
    proc = _run_gate(repo, "merge")
    assert proc.returncode == 1
    assert "증거가 없습니다" in proc.stderr


def test_gate_rejects_evidence_with_different_tree(tmp_path: Path) -> None:
    assert GATE_PATH.is_file()
    repo = _init_repo(tmp_path)
    _merge_branch(repo, "screen-change", "frontend/src/App.tsx")
    _write_shared_evidence(repo, tree="0" * 40)
    proc = _run_gate(repo, "merge")
    assert proc.returncode == 1
    assert "tree 가 MERGE_HEAD tree 와 다릅니다" in proc.stderr


def test_gate_rejects_evidence_with_nonzero_exit_code(tmp_path: Path) -> None:
    assert GATE_PATH.is_file()
    repo = _init_repo(tmp_path)
    merge_head = _merge_branch(repo, "screen-change", "frontend/src/App.tsx")
    tree = _git(repo, "rev-parse", f"{merge_head}^{{tree}}").stdout.strip()
    _write_shared_evidence(repo, tree=tree, exit_code=1)
    proc = _run_gate(repo, "merge")
    assert proc.returncode == 1
    assert "exit_code" in proc.stderr


def test_gate_passes_screen_merge_with_matching_tree_and_zero_exit_code(tmp_path: Path) -> None:
    assert GATE_PATH.is_file()
    repo = _init_repo(tmp_path)
    merge_head = _merge_branch(repo, "screen-change", "frontend/src/App.tsx")
    tree = _git(repo, "rev-parse", f"{merge_head}^{{tree}}").stdout.strip()
    _write_shared_evidence(repo, tree=tree, exit_code=0)
    proc = _run_gate(repo, "merge")
    assert proc.returncode == 0, proc.stderr
    assert "화면 변경 병합 증거 확인 완료" in proc.stdout


@pytest.mark.parametrize("worktree_clean", [False, None, "true", 1])
def test_gate_rejects_evidence_with_unclean_or_missing_worktree_clean(
    tmp_path: Path, worktree_clean: object
) -> None:
    assert GATE_PATH.is_file()
    repo = _init_repo(tmp_path)
    merge_head = _merge_branch(repo, "screen-change", "frontend/src/App.tsx")
    tree = _git(repo, "rev-parse", f"{merge_head}^{{tree}}").stdout.strip()
    _write_shared_evidence(repo, tree=tree, exit_code=0, worktree_clean=worktree_clean)  # type: ignore[arg-type]
    proc = _run_gate(repo, "merge")
    assert proc.returncode == 1
    assert "worktree_clean" in proc.stderr


def test_gate_rejects_evidence_with_empty_journeys(tmp_path: Path) -> None:
    assert GATE_PATH.is_file()
    repo = _init_repo(tmp_path)
    merge_head = _merge_branch(repo, "screen-change", "frontend/src/App.tsx")
    tree = _git(repo, "rev-parse", f"{merge_head}^{{tree}}").stdout.strip()
    _write_shared_evidence(repo, tree=tree, exit_code=0, journeys=[])
    proc = _run_gate(repo, "merge")
    assert proc.returncode == 1
    assert "journeys" in proc.stderr


@pytest.mark.parametrize("outcome", ["skipped", "failed", "error", "xfail"])
def test_gate_rejects_evidence_with_non_passed_journey(tmp_path: Path, outcome: str) -> None:
    assert GATE_PATH.is_file()
    repo = _init_repo(tmp_path)
    merge_head = _merge_branch(repo, "screen-change", "frontend/src/App.tsx")
    tree = _git(repo, "rev-parse", f"{merge_head}^{{tree}}").stdout.strip()
    _write_shared_evidence(
        repo,
        tree=tree,
        exit_code=0,
        journeys=[
            {
                "nodeid": "tests/e2e/test_react_spa.py::test_react_spa_dashboard_renders",
                "outcome": "passed",
            },
            {
                "nodeid": "tests/e2e/test_core4_journey.py::test_core4_journey_seed_restores_state_after_teardown",
                "outcome": outcome,
            },
        ],
    )
    proc = _run_gate(repo, "merge")
    assert proc.returncode == 1
    assert "passed" in proc.stderr


@pytest.mark.parametrize("commit_source", ["message", "none"])
def test_gate_inspects_merge_head_even_when_commit_source_is_not_merge(
    tmp_path: Path, commit_source: str
) -> None:
    assert GATE_PATH.is_file()
    repo = _init_repo(tmp_path)
    _merge_branch(repo, "screen-change", "frontend/src/App.tsx")
    proc = _run_gate(repo, commit_source)
    assert proc.returncode == 1
    assert "증거가 없습니다" in proc.stderr


def test_gate_inspects_merge_head_when_commit_source_is_missing(tmp_path: Path) -> None:
    assert GATE_PATH.is_file()
    repo = _init_repo(tmp_path)
    merge_head = _merge_branch(repo, "screen-change", "frontend/src/App.tsx")
    tree = _git(repo, "rev-parse", f"{merge_head}^{{tree}}").stdout.strip()
    _write_shared_evidence(repo, tree=tree, exit_code=0)
    msg_file = repo / "COMMIT_EDITMSG"
    msg_file.write_text("merge branch\n", encoding="utf-8")
    proc = subprocess.run(  # noqa: S603 - 검증 대상 게이트 스크립트를 호출합니다
        [sys.executable, str(GATE_PATH), str(msg_file)],
        cwd=repo,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert "화면 변경 병합 증거 확인 완료" in proc.stdout


def test_ops_doc_corrects_inline_env_history_guidance() -> None:
    assert DOC_PATH.is_file()
    text = DOC_PATH.read_text(encoding="utf-8")
    assert "인라인 환경변수는 셸 기록에 남지 않는다" not in text
    assert "셸 기록" in text
    assert "read -s" in text
    assert "비공개 파일" in text


# ---------------------------------------------------------------------------
# (f) 병렬(xdist) 결과 파일·0건 실패·요약 불일치
# ---------------------------------------------------------------------------


def _run_xdist_runner(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    pytest_output: str,
    pytest_returncode: int,
    report_journeys: list[dict[str, str]] | None = None,
) -> tuple[int, dict, list[list[str]]]:
    from scripts.frontend_verify import run_frontend_verify, run_process

    calls: list[list[str]] = []

    def fake_runner(cmd: Sequence[str]) -> subprocess.CompletedProcess[str]:
        cmd_list = list(cmd)
        calls.append(cmd_list)
        if "pytest" in cmd_list:
            if report_journeys is not None and "--frontend-verify-report" in cmd_list:
                report_index = cmd_list.index("--frontend-verify-report") + 1
                report_path = Path(cmd_list[report_index])
                report_path.parent.mkdir(parents=True, exist_ok=True)
                report_path.write_text(
                    json.dumps({"journeys": report_journeys}, ensure_ascii=False),
                    encoding="utf-8",
                )
            return subprocess.CompletedProcess(
                cmd_list, pytest_returncode, stdout=pytest_output, stderr=""
            )
        return run_process(cmd_list)

    monkeypatch.chdir(repo)
    exit_code, evidence, _ = run_frontend_verify(
        evidence_path=repo / ".orca" / "evidence" / "frontend_verify.json",
        record=False,
        runner=fake_runner,
    )
    return exit_code, evidence, calls


def test_parse_journey_outcomes_handles_xdist_verbose_lines() -> None:
    from scripts.frontend_verify import parse_journey_outcomes

    output = (
        "[gw0] [ 50%] PASSED tests/e2e/test_react_spa.py::test_dashboard\n"
        "[gw1] [100%] FAILED tests/e2e/test_core4_journey.py::test_journey\n"
    )

    journeys = parse_journey_outcomes(output)

    assert journeys == [
        {"nodeid": "tests/e2e/test_react_spa.py::test_dashboard", "outcome": "passed"},
        {"nodeid": "tests/e2e/test_core4_journey.py::test_journey", "outcome": "failed"},
    ]


def test_serial_and_xdist_outputs_record_the_same_journeys(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    serial = (
        "tests/e2e/test_core4_journey.py::test_journey PASSED [ 50%]\n"
        "tests/e2e/test_react_spa.py::test_dashboard PASSED [100%]\n"
        "====== 2 passed in 1.20s ======\n"
    )
    xdist = (
        "[gw1] [ 50%] PASSED tests/e2e/test_react_spa.py::test_dashboard\n"
        "[gw0] [ 50%] PASSED tests/e2e/test_core4_journey.py::test_journey\n"
        "====== 2 passed in 1.20s ======\n"
    )

    serial_root = tmp_path / "serial"
    serial_root.mkdir()
    xdist_root = tmp_path / "xdist"
    xdist_root.mkdir()
    serial_exit, serial_evidence, _ = _run_xdist_runner(
        _init_repo(serial_root),
        monkeypatch,
        pytest_output=serial,
        pytest_returncode=0,
    )
    xdist_exit, xdist_evidence, _ = _run_xdist_runner(
        _init_repo(xdist_root),
        monkeypatch,
        pytest_output=xdist,
        pytest_returncode=0,
    )

    assert serial_exit == 0
    assert xdist_exit == 0
    assert xdist_evidence["journeys"] == serial_evidence["journeys"]
    assert xdist_evidence["counts"] == {"passed": 2, "failed": 0, "skipped": 0, "other": 0}


def test_runner_prefers_pytest_report_file_over_stdout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    exit_code, evidence, _ = _run_xdist_runner(
        _init_repo(tmp_path),
        monkeypatch,
        pytest_output="====== 1 passed in 0.10s ======\n",
        pytest_returncode=0,
        report_journeys=[
            {
                "nodeid": "tests/e2e/test_react_spa.py::test_dashboard",
                "outcome": "passed",
            }
        ],
    )

    assert exit_code == 0
    assert evidence["journeys"] == [
        {
            "nodeid": "tests/e2e/test_react_spa.py::test_dashboard",
            "outcome": "passed",
        }
    ]


def test_runner_fails_when_zero_journeys_despite_zero_exit_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    exit_code, evidence, _ = _run_xdist_runner(
        _init_repo(tmp_path),
        monkeypatch,
        pytest_output="no tests ran in 0.01s\n",
        pytest_returncode=0,
    )

    assert exit_code != 0
    assert evidence["journeys"] == []
    assert evidence["exit_code"] != 0


def test_runner_fails_when_results_do_not_match_pytest_summary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    output = (
        "tests/e2e/test_core4_journey.py::test_journey PASSED [ 50%]\n"
        "tests/e2e/test_react_spa.py::test_dashboard PASSED [100%]\n"
        "====== 1 passed in 0.12s ======\n"
    )

    exit_code, evidence, _ = _run_xdist_runner(
        _init_repo(tmp_path),
        monkeypatch,
        pytest_output=output,
        pytest_returncode=0,
    )

    assert exit_code != 0
    assert evidence["exit_code"] != 0


def test_runner_fails_on_collection_error_even_with_zero_exit_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    output = (
        "ERROR collecting tests/e2e/test_react_spa.py\n"
        "ImportError: cannot import name 'broken'\n"
        "====== 1 error in 0.12s ======\n"
    )

    exit_code, evidence, _ = _run_xdist_runner(
        _init_repo(tmp_path),
        monkeypatch,
        pytest_output=output,
        pytest_returncode=0,
    )

    assert exit_code != 0
    assert evidence["journeys"] == []
    assert evidence["exit_code"] != 0


def test_runner_fails_when_any_journey_failed_despite_zero_exit_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    output = (
        "tests/e2e/test_core4_journey.py::test_journey PASSED [ 50%]\n"
        "tests/e2e/test_react_spa.py::test_dashboard FAILED [100%]\n"
        "====== 1 passed, 1 failed in 0.20s ======\n"
    )

    exit_code, evidence, _ = _run_xdist_runner(
        _init_repo(tmp_path),
        monkeypatch,
        pytest_output=output,
        pytest_returncode=0,
    )

    assert exit_code != 0
    assert evidence["exit_code"] != 0
    assert evidence["counts"]["failed"] == 1


def test_runner_shows_action_before_pytest_when_frontend_dependencies_missing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from scripts.frontend_verify import main

    repo = _init_repo(tmp_path)
    (repo / "frontend").mkdir()
    (repo / "frontend" / "package.json").write_text("{}", encoding="utf-8")

    calls: list[list[str]] = []

    def fake_runner(cmd: Sequence[str]) -> subprocess.CompletedProcess[str]:
        cmd_list = list(cmd)
        calls.append(cmd_list)
        if "pytest" in cmd_list:
            return subprocess.CompletedProcess(
                cmd_list,
                0,
                stdout="tests/e2e/test_react_spa.py::test_dashboard PASSED [100%]\n",
                stderr="",
            )
        return subprocess.run(  # noqa: S603 - 고정 git 인자 목록을 실행합니다
            cmd_list, capture_output=True, text=True, check=False
        )

    monkeypatch.chdir(repo)
    exit_code = main(
        ["--evidence-path", str(repo / ".orca" / "evidence" / "frontend_verify.json")],
        runner=fake_runner,
    )
    output = capsys.readouterr()

    assert exit_code != 0
    assert "npm --prefix frontend ci" in output.out + output.err
    assert not any("pytest" in call for call in calls)
