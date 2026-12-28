"""
scripts/orca_level1_gate.py

코디네이터가 워커 산출물을 검증할 때 수행하는 Level 1 기계 검증 단일 게이트 스크립트입니다.
6개 게이트(변경 파일, 범위, 테스트, 규칙, 린터, 리뷰 보고)를 실행하고 고정된 상한 안으로 요약합니다.
"""

from __future__ import annotations

import argparse
import ast
import datetime
import json
import re
import shlex
import shutil
import subprocess  # nosec B404 - 개발 스크립트가 고정 인자 목록으로만 외부 도구를 호출합니다
import sys
import tempfile
import time
import xml.etree.ElementTree as ET  # nosec B405 - 로컬 pytest 가 만든 junit xml 만 읽습니다
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

try:
    from scripts._strict_json import dump_strict_json
    from scripts.orca_contract import (
        load_capsule,
        load_report,
        normalized_subprocess_env,
        parse_capsule_list,
        parse_capsule_scalar,
        truncate,
        verification_reuse_disabled,
        verify_changed_files_match,
        write_scope_excess,
    )
    from scripts.orca_forbidden_artifacts import FORBIDDEN_PACKAGE_MANAGER_ARTIFACTS
    from scripts.orca_process_tree import run_process_tree
    from scripts.summarize_worker_done import summarize_worker_report
    from scripts.test_integrity_check import get_capsule_tests_modifiable
    from scripts.validate_commit_message import validate_commit_subject
    from scripts.validate_review_report import evaluate, parse_checklist
except ModuleNotFoundError:
    _repo_root = Path(__file__).resolve().parent.parent
    if str(_repo_root) not in sys.path:
        sys.path.insert(0, str(_repo_root))
    from scripts._strict_json import dump_strict_json
    from scripts.orca_contract import (
        load_capsule,
        load_report,
        normalized_subprocess_env,
        parse_capsule_list,
        parse_capsule_scalar,
        truncate,
        verification_reuse_disabled,
        verify_changed_files_match,
        write_scope_excess,
    )
    from scripts.orca_forbidden_artifacts import FORBIDDEN_PACKAGE_MANAGER_ARTIFACTS
    from scripts.orca_process_tree import run_process_tree
    from scripts.summarize_worker_done import summarize_worker_report
    from scripts.test_integrity_check import get_capsule_tests_modifiable
    from scripts.validate_commit_message import validate_commit_subject
    from scripts.validate_review_report import evaluate, parse_checklist

# 타임아웃 기본 상한 (초)
DEFAULT_GIT_TIMEOUT = 10
DEFAULT_PYTEST_TIMEOUT = 900
DEFAULT_VALIDATE_TIMEOUT = 30
DEFAULT_MAX_CHARS = 2000

# 게이트 11 은 차단 모드입니다. 대상 커밋(src/ 변경이 있거나 커밋 type 이 면제
# type 이 아닌 경우)의 시험은 기준 코드에서 실패하고 브랜치에서 통과해야 합니다.
# proven 만 status pass 이고, not_proven·collection_only·branch_failed·error 와
# 대상 시험 없는 src 변경(no_tests)은 required=True 인 fail 이라 --strict 병합
# 판정을 막습니다. 면제 type 만 있는 커밋과 Capsule 의 tdd: exempt(<사유>) 선언만
# required=False 인 skipped 로 통과합니다.
GATE11_GATE_NAME = "게이트 11 실패→통과 증명"
GATE11_TIMEOUT_SECONDS = 600
GATE11_MAX_FAILED_IDS = 20
GATE11_EXEMPT_COMMIT_TYPES = frozenset({"docs", "chore", "refactor", "test"})
GATE11_COMMIT_TYPE_RE = re.compile(r"^([a-z]+):")
GATE11_E2E_PREFIX = "tests/e2e/"
GATE11_EXEMPT_PREFIX = "exempt("
GATE11_TDD_UNSPECIFIED = "unspecified"
GATE11_TDD_REQUIRED = "required"
GATE11_FAIL_VERDICTS = frozenset(
    {"not_proven", "collection_only", "branch_failed", "error", "no_tests"}
)

# 게이트 11 은 대상 시험을 기준·브랜치 트리에서 따로 실행합니다. 그런데 실행
# 파이썬이 워크트리 venv 이면 site-packages 의 editable finder(.pth 가 설치한
# __editable__ meta_path finder 와 네임스페이스 path hook)가 임시 트리 밖의
# 워크트리 src 를 import 경로에 더합니다. src 아래가 __init__.py 없는 네임스페이스
# 패키지라 두 경로가 합쳐지고, 기준 트리에 없는 새 하위 패키지가 브랜치 사본에서
# 발견되어 기준 실행이 통과해 버립니다(2026-12-01 not_proven 오판).
#
# 그래서 pytest 를 `-m` 이 아니라 `-c` 부트스트랩으로 띄웁니다. 부트스트랩은
# editable finder·path hook·sys.path 자리표시자·import 캐시만 걷어내고 site 는
# 그대로 둡니다. -S, -I 로 site 를 끄면 서드파티 패키지와 pytest 플러그인이 함께
# 사라지므로 쓰지 않습니다. junit xml 경로와 pytest 인자는 호출자가 그대로 넘깁니다.
GATE11_ISOLATED_PYTEST_BOOTSTRAP = (
    "import importlib, sys\n"
    "\n"
    "\n"
    "def _editable(obj):\n"
    "    names = (getattr(obj, '__module__', ''), getattr(type(obj), '__module__', ''))\n"
    "    return any('__editable__' in (name or '') for name in names)\n"
    "\n"
    "\n"
    "sys.meta_path[:] = [finder for finder in sys.meta_path if not _editable(finder)]\n"
    "sys.path_hooks[:] = [\n"
    "    hook for hook in sys.path_hooks if not _editable(getattr(hook, '__func__', hook))\n"
    "]\n"
    "sys.path[:] = [entry for entry in sys.path if '__editable__' not in entry]\n"
    "for cached in [key for key in sys.path_importer_cache if '__editable__' in str(key)]:\n"
    "    sys.path_importer_cache.pop(cached, None)\n"
    "for stale in [name for name in list(sys.modules) if name == 'src' or name.startswith('src.')]:\n"
    "    sys.modules.pop(stale, None)\n"
    "importlib.invalidate_caches()\n"
    "import pytest\n"
    "sys.exit(pytest.main(sys.argv[1:]))\n"
)

# 병합 판정(--strict) 통과 증거입니다. premerge_full_suite_gate 와 같은 규칙으로
# 주 저장소 공통 .cache/ 에 기록해 main 병합 훅이 워크트리 기록을 그대로 읽습니다.
LEVEL1_STRICT_EVIDENCE_SCHEMA = "LEVEL1_STRICT_EVIDENCE_V1"
DEFAULT_LEVEL1_EVIDENCE_PATH = Path(".cache/level1_strict_evidence.json")
LEVEL1_COMMIT_EVIDENCE_DIRNAME = "level1_strict_evidence"
GATE11_LEDGER_FILENAME = "gate11_verdicts.jsonl"
GATE11_LEDGER_SCHEMA = "GATE11_VERDICT_LEDGER_V1"
UTC_TZ = getattr(datetime, "UTC", datetime.timezone.utc)  # noqa: UP017


class GateToolError(Exception):
    """도구 자체 오류 (git 오류, 경로 부재, 타임아웃 등)."""


@dataclass
class GateResult:
    """개별 게이트의 검증 결과."""

    name: str
    status: str  # "pass", "fail", "skipped"
    summary: str
    details: list[str] = field(default_factory=list)
    raw_data: dict[str, Any] = field(default_factory=dict)
    # 건너뜀이 곧 fail-open 인 게이트와, 이 호출에서 애초에 적용 대상이 아닌
    # 게이트를 구분합니다. --strict 는 전자만 실패로 봅니다. 둘을 묶으면
    # 리뷰를 요청하지 않은 호출까지 무조건 fail 이 되고, 그것을 뚫으려고
    # 건너뜀 허용 옵션을 상시로 켜면 테스트 게이트까지 함께 열립니다.
    required: bool = True


def run_command_safe(
    cmd: list[str],
    cwd: Path,
    timeout: int,
) -> tuple[int, str, str, bool]:
    """프로세스 묶음으로 명령을 실행하고 (returncode, stdout, stderr, timed_out) 을 반환합니다."""
    try:
        result = run_process_tree(
            cmd,
            cwd=cwd,
            timeout=timeout,
            env=normalized_subprocess_env(),
        )
        if result.timed_out:
            return -1, result.stdout, result.stderr, True
        return result.returncode, result.stdout, result.stderr, False
    except FileNotFoundError as exc:
        raise GateToolError(f"실행 파일을 찾을 수 없음 ({cmd[0]}): {exc}") from exc
    except Exception as exc:
        raise GateToolError(f"명령 실행 실패 ({' '.join(cmd)}): {exc}") from exc


def parse_name_status_z(raw: str) -> tuple[list[str], list[str]]:
    """git diff --name-status -z 출력에서 (변경 경로, rename/copy 원본 경로) 를 나눕니다.

    -z 는 필드를 NUL 로 구분하므로 공백이나 비ASCII 경로가 따옴표로 감싸지지
    않습니다. rename(R)/copy(C) 항목만 경로 필드를 둘 소비합니다.
    """
    fields = raw.split("\0")
    changed: list[str] = []
    sources: list[str] = []
    idx = 0
    while idx < len(fields):
        status = fields[idx].strip()
        idx += 1
        if not status:
            continue
        if status[0] in {"R", "C"}:
            if idx + 1 >= len(fields):
                break
            sources.append(fields[idx])
            changed.append(fields[idx + 1])
            idx += 2
            continue
        if idx >= len(fields):
            break
        changed.append(fields[idx])
        idx += 1
    return [p for p in changed if p], [p for p in sources if p]


def get_git_changed_files(
    repo: Path,
    base: str,
    branch: str,
    timeout: int = DEFAULT_GIT_TIMEOUT,
) -> tuple[list[str], list[str], list[str]]:
    """git diff 와 git ls-tree 로 변경 파일, 고유 신규 파일, rename 원본을 구합니다.

    - changed_files: merge-base 기준 변경 파일 (rename 은 새 경로)
    - unique_new_files: <branch> 에만 있고 <base> 에는 없는 고유 신규 파일
    - rename_sources: rename/copy 로 사라지거나 복사된 원본 경로

    --name-only 는 rename 의 새 경로만 알려 주므로 `a.py` 를 `docs.md` 로 옮긴
    변경이 문서 전용 변경으로 보였습니다. --name-status 로 원본 경로까지 받아
    확장자 판정에 함께 넣습니다.
    """
    # 1. changed_files, rename_sources (3-dot diff)
    diff_cmd = ["git", "diff", "--name-status", "-z", "-M", f"{base}...{branch}"]
    code, stdout, stderr, timed_out = run_command_safe(diff_cmd, repo, timeout)
    if timed_out:
        raise GateToolError(f"git diff 타임아웃 ({timeout}초)")
    if code != 0:
        raise GateToolError(f"git diff 실패 (종료 코드 {code}): {stderr.strip()}")

    changed_files, rename_sources = parse_name_status_z(stdout)

    # 2. branch 파일 목록
    ls_branch_cmd = ["git", "ls-tree", "-r", "--name-only", branch]
    code, stdout, stderr, timed_out = run_command_safe(ls_branch_cmd, repo, timeout)
    if timed_out:
        raise GateToolError(f"git ls-tree {branch} 타임아웃 ({timeout}초)")
    if code != 0:
        raise GateToolError(f"git ls-tree {branch} 실패 (종료 코드 {code}): {stderr.strip()}")

    branch_files = {line.strip() for line in stdout.splitlines() if line.strip()}

    # 3. base 파일 목록
    ls_base_cmd = ["git", "ls-tree", "-r", "--name-only", base]
    code, stdout, stderr, timed_out = run_command_safe(ls_base_cmd, repo, timeout)
    if timed_out:
        raise GateToolError(f"git ls-tree {base} 타임아웃 ({timeout}초)")
    if code != 0:
        raise GateToolError(f"git ls-tree {base} 실패 (종료 코드 {code}): {stderr.strip()}")

    base_files = {line.strip() for line in stdout.splitlines() if line.strip()}

    unique_new_files = sorted(branch_files - base_files)
    return changed_files, unique_new_files, rename_sources


# 검증을 면제해도 되는 문서 전용 확장자입니다. 코드 확장자를 나열하는 방식은
# 목록에 없는 형식이 조용히 면제되므로 쓰지 않습니다. 2026-08-19 까지 `.py` 만
# 코드로 보아 `.ts`, `.tsx`, Dockerfile 변경이 테스트 없이 strict 를 통과했습니다.
# 기본은 "검증 필요" 이고 문서만 바뀐 것이 증명될 때만 면제합니다.
DOC_ONLY_SUFFIXES = frozenset({".md", ".rst", ".adoc"})


# 변경 성격별로 무엇을 확인해야 하는지 나눈 검증 능력(capability) 입니다.
# "영역" 하나로 묶으면 그 영역의 아무 명령이나 하나만 통과해도 덮인 것으로 봅니다.
# 2026-08-19 측정에서 frontend 를 영역으로만 두니 `npm run lint` 하나가 test 와
# build 를 대신했고, Dockerfile 변경이 backend pytest 통과로 덮였습니다.
CAP_BACKEND_PYTEST = "backend_pytest"
CAP_BACKEND_MYPY = "backend_mypy"
CAP_MYPY = CAP_BACKEND_MYPY
CAP_FRONTEND_TEST = "frontend_test"
CAP_FRONTEND_BUILD = "frontend_build"
CAP_DOCKER_BUILD = "docker_build"
CAP_COMPOSE_CONFIG = "compose_config"
CAP_WORKFLOW_LINT = "workflow_lint"
CAP_SECURITY_BANDIT = "security_bandit"
# 화면 템플릿과 컴파일된 Tailwind CSS. 재빌드와 diff 확인은 서로 다른 실패를
# 잡습니다(빌드 자체 실패, 커밋본과의 불일치). 한 능력으로 묶으면 둘 중 하나만
# 붙은 Capsule 도 덮인 것으로 보이므로 나눠 둡니다.
CAP_CSS_BUILD = "css_build"
CAP_CSS_DIFF = "css_diff"

FRONTEND_PATH_PREFIXES = ("frontend/",)
TEMPLATE_PATH_PREFIX = "src/app/templates/"
CSS_STATIC_DIR = "src/app/static/css/"
CSS_SOURCE_PATH = f"{CSS_STATIC_DIR}tailwind.css"
WORKFLOW_PATH_PREFIX = ".github/workflows/"
COMPOSE_NAME_RE = re.compile(r"^(?:docker-)?compose[.\w-]*\.ya?ml$", re.IGNORECASE)


def normalize_build_context(context: str) -> str:
    """docker build 컨텍스트 경로를 저장소 기준 상대 경로로 정규화합니다."""
    cleaned = PurePosixPath(context.strip() or ".").as_posix()
    if cleaned.startswith("./"):
        cleaned = cleaned[2:]
    return cleaned.rstrip("/") or "."


def docker_build_capability(context: str) -> str:
    """빌드 컨텍스트별 docker_build 능력 이름을 만듭니다.

    컨텍스트를 구분하지 않으면 루트 빌드 하나가 모든 Dockerfile 을 검증한 것이
    됩니다. 루트 `.dockerignore` 는 `frontend/` 를 제외하므로, `docker build .`
    은 `frontend/Dockerfile` 을 아예 읽지 않습니다.
    """
    return f"{CAP_DOCKER_BUILD}:{normalize_build_context(context)}"


def _path_capabilities(path: str) -> set[str]:
    """경로 하나가 요구하는 검증 능력을 판정합니다."""
    cleaned = path.strip()
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    name = Path(cleaned).name
    if cleaned.startswith(WORKFLOW_PATH_PREFIX) and Path(cleaned).suffix.lower() in {
        ".yml",
        ".yaml",
    }:
        return {CAP_WORKFLOW_LINT}
    # .dockerignore 는 빌드 컨텍스트를 정합니다. 여기서 src/ 를 제외해 버리면
    # pytest 는 그대로 통과하면서 이미지 빌드만 깨집니다.
    if name == ".dockerignore" or name == "Dockerfile" or name.startswith("Dockerfile."):
        parent = PurePosixPath(cleaned).parent.as_posix()
        return {docker_build_capability(parent)}
    if COMPOSE_NAME_RE.match(name):
        return {CAP_COMPOSE_CONFIG}
    if cleaned.startswith(FRONTEND_PATH_PREFIXES):
        return {CAP_FRONTEND_TEST, CAP_FRONTEND_BUILD}
    # 템플릿에 Tailwind 유틸리티를 새로 쓰면 커밋된 tailwind.css 가 낡습니다.
    # 템플릿만 바꾸고 재빌드를 빼면 CI 재현성 검사가 실패하므로 두 능력을 함께
    # 요구합니다. 파이썬이 아니어도 템플릿 렌더링은 pytest 가 덮으므로 유지합니다.
    if cleaned.startswith(TEMPLATE_PATH_PREFIX) or cleaned == CSS_SOURCE_PATH:
        return {CAP_BACKEND_PYTEST, CAP_CSS_BUILD, CAP_CSS_DIFF}
    if cleaned.startswith("src/") and (
        Path(cleaned).suffix.lower() == ".py"
        or cleaned.endswith("/...")
        or cleaned.endswith("/**")
        or cleaned == "src/..."
    ):
        return {CAP_BACKEND_PYTEST, CAP_BACKEND_MYPY}
    # CI 의 `uv run mypy src/` 는 src 가 import 하는 scripts 모듈까지 따라가
    # 검사합니다. 2026-09-22 에 scripts/backup_recovery_core.py 만 바꾼 Task 가
    # mypy 명령 없이 이 게이트를 통과했고, 그 타입 오류로 CI 가 세 번 실패했습니다.
    # 도달 가능한 모듈을 추적하는 대신 scripts/ 파이썬 변경 전체에 mypy 를 요구합니다.
    if cleaned.startswith("scripts/") and Path(cleaned).suffix.lower() == ".py":
        return {CAP_BACKEND_PYTEST, CAP_BACKEND_MYPY}
    return {CAP_BACKEND_PYTEST}


def required_capabilities(paths: list[str]) -> set[str]:
    """변경 경로들이 요구하는 검증 능력 집합을 구합니다.

    셸 스크립트(`.sh`)는 이 저장소에 파일이 없어 별도 능력을 두지 않습니다.
    러너 없는 능력을 먼저 만들면 첫 파일이 생기는 순간 게이트가 교착합니다.
    """
    capabilities: set[str] = set()
    for raw in paths:
        path = raw.strip()
        if not path:
            continue
        if Path(path).suffix.lower() in DOC_ONLY_SUFFIXES:
            continue
        capabilities |= _path_capabilities(path)
    return capabilities


def requires_test_verification(changed_files: list[str]) -> bool:
    """실제 변경 파일을 근거로 테스트 게이트 필수 여부를 정합니다.

    Capsule 의 allowed_write_files 는 "고쳐도 되는 범위" 선언이고, 실제로 무엇을
    고쳤는지는 Gate 1 이 구한 변경 목록만이 안다. 선언을 근거로 판정하면 범위를
    넓게 잡아 둔 Task 가 실제로는 문서만 고쳐도 테스트를 요구받고, 반대로 좁게
    적어 둔 Task 는 코드를 고쳐도 면제된다.

    변경이 없으면 검증할 대상도 없으므로 필수가 아니다. 무작업 완료 보고는
    summarize_worker_done 의 commit_count 검사가 따로 막는다.
    """
    return bool(required_capabilities(changed_files))


def run_gate1_changed_files(
    repo: Path,
    base: str,
    branch: str,
    timeout: int = DEFAULT_GIT_TIMEOUT,
) -> GateResult:
    """게이트 1: 변경 파일 및 고유 신규 파일 확인."""
    changed_files, unique_new_files, rename_sources = get_git_changed_files(
        repo, base, branch, timeout
    )

    summary = f"changed_files {len(changed_files)}건, unique_new_files {len(unique_new_files)}건"
    details: list[str] = [
        f"changed_files: {', '.join(changed_files) if changed_files else '(없음)'}",
        f"unique_new_files: {', '.join(unique_new_files) if unique_new_files else '(없음)'}",
    ]
    if rename_sources:
        details.append(f"rename_sources: {', '.join(rename_sources)}")
    return GateResult(
        name="게이트 1 변경 파일",
        status="pass",
        summary=summary,
        details=details,
        raw_data={
            "changed_files": changed_files,
            "unique_new_files": unique_new_files,
            "rename_sources": rename_sources,
        },
    )


def run_gate2_scope(
    changed_files: list[str],
    capsule_path: Path | None,
) -> GateResult:
    """게이트 2: Task Capsule allowed_write_files 범위 검증."""
    if capsule_path is None:
        return GateResult(
            name="게이트 2 범위 검증",
            status="skipped",
            summary="--capsule 미지정으로 건너뜀",
            details=[],
            raw_data={"excess_files": []},
        )

    if not capsule_path.exists():
        raise GateToolError(f"Capsule 파일 없음: {capsule_path}")

    capsule_text = load_capsule(capsule_path)
    allowed_write = parse_capsule_list(capsule_text, "allowed_write_files")
    excess = write_scope_excess(changed_files, allowed_write)

    if excess:
        return GateResult(
            name="게이트 2 범위 검증",
            status="fail",
            summary=f"허용 범위 초과 파일 {len(excess)}건 감지",
            details=[f"초과 목록: {', '.join(excess)}"],
            raw_data={
                "allowed_write_files": allowed_write,
                "excess_files": excess,
            },
        )

    return GateResult(
        name="게이트 2 범위 검증",
        status="pass",
        summary="allowed_write_files 범위 내 (초과 0건)",
        details=[],
        raw_data={
            "allowed_write_files": allowed_write,
            "excess_files": [],
        },
    )


def get_gitignored_committed_files(
    repo: Path,
    changed_files: list[str],
    timeout: int = DEFAULT_GIT_TIMEOUT,
) -> list[str]:
    """base..branch 변경 목록 중 gitignore 무시 대상을 가려냅니다.

    판정은 오직 `git check-ignore` 에 묻습니다. 스크립트에 경로 패턴을
    하드코딩하지 않으므로 .gitignore 가 바뀌면 검사도 따라 바뀝니다.
    작업 트리의 미커밋/미추적 파일은 호출자가 전달한 목록에 없으므로
    검사 대상이 될 수 없습니다. 커밋에 들어간 것만 봅니다.
    """
    targets = [p for p in (changed_files or []) if p and str(p).strip()]
    if not targets:
        return []
    # --no-index: 검사 대상은 이미 커밋되어 추적 중인 파일이므로, 기본 동작은
    # 추적 파일을 보고하지 않고 종료 코드 1 을 냅니다. 규칙 순수 매칭으로
    # 판정하기 위해 인덱스를 보지 않습니다.
    cmd = ["git", "check-ignore", "--no-index", "--", *targets]
    code, stdout, stderr, timed_out = run_command_safe(cmd, repo, timeout)
    if timed_out:
        raise GateToolError(f"git check-ignore 타임아웃 ({timeout}초)")
    if code == 0:
        return [line for line in (stdout.splitlines()) if line.strip()]
    if code == 1:
        return []
    raise GateToolError(f"git check-ignore 실패 (종료 코드 {code}): {stderr.strip()}")


def get_git_deleted_files(
    repo: Path,
    base: str,
    branch: str,
    timeout: int = DEFAULT_GIT_TIMEOUT,
) -> list[str]:
    """base...branch 에서 삭제된 경로만 구합니다.

    gitignore 대상인데 과거에 추적된 파일을 `git rm --cached` 로 빼는 정리는
    게이트 7 이 막으려는 무시 대상 커밋이 아니라 그 반대입니다. 2026-10-11 에
    Chroma 백업 tar 의 추적 해제가 게이트 7 위반으로 잡혔습니다.
    """
    cmd = ["git", "diff", "--name-only", "-z", "--diff-filter=D", f"{base}...{branch}"]
    code, stdout, stderr, timed_out = run_command_safe(cmd, repo, timeout)
    if timed_out:
        raise GateToolError(f"git diff --diff-filter=D 타임아웃 ({timeout}초)")
    if code != 0:
        raise GateToolError(f"git diff --diff-filter=D 실패 (종료 코드 {code}): {stderr.strip()}")
    return [p for p in stdout.split("\0") if p]


def run_gate7_gitignored(
    repo: Path,
    changed_files: list[str],
    timeout: int = DEFAULT_GIT_TIMEOUT,
) -> GateResult:
    """게이트 7: 커밋된 변경 중 gitignore 무시 대상 검증."""
    violated = get_gitignored_committed_files(repo, changed_files, timeout)
    if violated:
        ordered = sorted(dict.fromkeys(violated))
        return GateResult(
            name="게이트 7 gitignore 검증",
            status="fail",
            summary=f"gitignore 대상 커밋 {len(ordered)}건 감지",
            details=[f"위반 목록: {', '.join(ordered)}"],
            raw_data={"violated_files": ordered},
        )
    return GateResult(
        name="게이트 7 gitignore 검증",
        status="pass",
        summary=f"gitignore 대상 커밋 없음 (검사 {len([p for p in (changed_files or []) if p and str(p).strip()])}건)",
        details=[],
        raw_data={"violated_files": []},
    )


def run_gate8_commit_message(
    repo: Path,
    base: str,
    branch: str,
    capsule_path: Path | None = None,
    timeout: int = DEFAULT_GIT_TIMEOUT,
) -> GateResult:
    """게이트 8: 커밋 메시지 제목 한국어 규약 검증."""
    if capsule_path is None or not capsule_path.exists():
        return GateResult(
            name="게이트 8 커밋 메시지",
            status="skipped",
            summary="Capsule 미지정으로 이 호출의 적용 대상이 아님",
            details=[],
            raw_data={},
            required=False,
        )

    if base == branch:
        return GateResult(
            name="게이트 8 커밋 메시지",
            status="skipped",
            summary="브랜치가 base 와 같아 이 호출의 적용 대상이 아님",
            details=[],
            raw_data={},
            required=False,
        )

    cmd = ["git", "log", "--format=%H%x00%P%x00%s", f"{base}..{branch}"]
    code, stdout, stderr, timed_out = run_command_safe(cmd, repo, timeout)
    if timed_out:
        raise GateToolError(f"git log 타임아웃 ({timeout}초)")
    if code != 0:
        raise GateToolError(f"git log 실패 (종료 코드 {code}): {stderr.strip()}")

    raw_lines = [line.strip() for line in stdout.splitlines() if line.strip()]
    if not raw_lines:
        return GateResult(
            name="게이트 8 커밋 메시지",
            status="pass",
            summary="검사 대상 커밋 없음 (0건)",
            details=[],
            raw_data={"total_commits": 0, "violated_commits": []},
        )

    commits: list[tuple[str, str, str]] = []
    for line in raw_lines:
        parts = line.split("\x00", 2)
        commit_hash = parts[0]
        parents = parts[1] if len(parts) > 1 else ""
        subject = parts[2] if len(parts) > 2 else ""
        commits.append((commit_hash, parents, subject))

    violations: list[dict[str, str]] = []
    for commit_hash, _parents, subject in commits:
        short_hash = commit_hash[:8]
        ok, reason = validate_commit_subject(subject)
        if not ok:
            violations.append(
                {
                    "commit": commit_hash,
                    "short_commit": short_hash,
                    "subject": subject,
                    "reason": reason,
                }
            )

    if violations:
        details = [f"{v['short_commit']} {v['subject']} -> {v['reason']}" for v in violations]
        return GateResult(
            name="게이트 8 커밋 메시지",
            status="fail",
            summary=f"커밋 메시지 규약 위반 {len(violations)}건 감지 (총 {len(commits)}건)",
            details=details,
            raw_data={
                "total_commits": len(commits),
                "violated_commits": violations,
            },
        )

    return GateResult(
        name="게이트 8 커밋 메시지",
        status="pass",
        summary=f"커밋 메시지 규약 통과 (검사 {len(commits)}건)",
        details=[],
        raw_data={
            "total_commits": len(commits),
            "violated_commits": [],
        },
    )


def find_forbidden_lockfiles(repo: Path) -> list[str]:
    """작업 트리의 금지된 패키지 관리자 산출물 경로를 반환합니다.

    커밋 여부와 무관하게 현재 파일 시스템을 확인하며, node_modules 아래의
    서드파티 산출물은 저장소 정책 대상이 아니므로 제외합니다.
    """
    if not repo.is_dir():
        raise GateToolError(f"저장소 경로가 존재하지 않거나 디렉터리가 아님: {repo}")

    found: list[str] = []
    for path in repo.rglob("*"):
        if not path.is_file() or "node_modules" in path.relative_to(repo).parts:
            continue
        if path.name in FORBIDDEN_PACKAGE_MANAGER_ARTIFACTS:
            found.append(path.relative_to(repo).as_posix())
    return sorted(found)


def run_gate9_forbidden_lockfiles(repo: Path) -> GateResult:
    """게이트 9: 금지된 패키지 관리자 산출물의 작업 트리 존재 검증."""
    violated = find_forbidden_lockfiles(repo)
    if violated:
        return GateResult(
            name="게이트 9 금지 lockfile 검증",
            status="fail",
            summary=f"금지된 패키지 관리자 산출물 {len(violated)}건 감지",
            details=[f"위반 목록: {', '.join(violated)}"],
            raw_data={"forbidden_files": violated},
        )
    return GateResult(
        name="게이트 9 금지 lockfile 검증",
        status="pass",
        summary="금지된 패키지 관리자 산출물 없음",
        details=[],
        raw_data={"forbidden_files": []},
    )


ANSI_ESCAPE_RE = re.compile(r"\x1b(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~])")


# 게이트 10 이 검사하는 실행기와 하위 명령 최대 깊이입니다. 도움말을 안전하게
# 얻을 수 있고(페이저를 띄우지 않고) 이 저장소의 문서·스크립트가 실제로 부르는
# 것만 담습니다. git 은 `git <sub> --help` 가 man 페이지를 띄우므로 제외합니다.
COMMAND_REALITY_EXECUTABLES: dict[str, int] = {
    "docker": 2,
    "npm": 1,
    "gh": 2,
    "uv": 1,
}

COMMAND_REALITY_SUFFIXES = {".md", ".py", ".sh", ".yml", ".yaml"}

# `docker compose` 의 하위 명령보다 앞에 오는 전역 옵션 중 값을 하나 더 먹는
# 것들입니다. `docker compose --help` 의 해당 항목과 2026-09-23 에 대조했습니다.
# 이 목록 밖의 전역 옵션은 값 소비 여부를 알 수 없어 그 줄의 하위 명령 검사를
# 멈춥니다(오탐보다 누락이 낫다). 목록에 있으면 전역 옵션 자체도 도움말과
# 대조하므로, 없는 옵션이면 위반으로 보고됩니다.
DOCKER_COMPOSE_GLOBAL_VALUE_FLAGS = frozenset(
    {
        "-f",
        "--file",
        "-p",
        "--project-name",
        "--project-directory",
        "--env-file",
        "--profile",
        "--ansi",
        "--progress",
        "--parallel",
    }
)

# 줄 앞의 마크다운 장식(인용, 목록, 코드 펜스)과 환경변수 대입을 걷어낸 뒤
# 알려진 실행기로 시작하는 줄만 후보로 봅니다.
_COMMAND_LINE_RE = re.compile(
    r"^[\s>*\-+|`$#]*(?:[A-Za-z_][A-Za-z0-9_]*=\S*\s+)*"
    r"(?P<exe>" + "|".join(COMMAND_REALITY_EXECUTABLES) + r")\s+(?P<rest>.+)$"
)

_SCRIPT_PATH_RE = re.compile(r"(?<![\w./-])(scripts/[\w./-]+\.(?:py|sh))")

# 문서가 "이렇게 쓰면 안 된다" 는 반례를 일부러 적는 경우가 있습니다. 같은 줄이나
# 바로 앞 줄에 이 표시를 두면 그 줄을 검사하지 않습니다.
COMMAND_REALITY_IGNORE = "command-reality-ignore"


def _help_text(argv: list[str]) -> str | None:
    """명령의 도움말을 가져옵니다. 실행기가 없으면 None 을 돌려줍니다."""
    try:
        proc = subprocess.run(  # nosec B603 - 실행기 도움말을 shell 없이 고정 인자로 조회합니다
            [*argv, "--help"],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
            env=normalized_subprocess_env(),
        )
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        return None
    return strip_ansi((proc.stdout or "") + "\n" + (proc.stderr or ""))


def _flag_in_help(flag: str, help_text: str) -> bool:
    """도움말 본문에 해당 플래그가 선언돼 있는지 확인합니다."""
    return re.search(r"(?<![\w-])" + re.escape(flag) + r"(?![\w-])", help_text) is not None


def _parse_command(rest: str) -> tuple[list[str], list[str]] | None:
    """하위 명령 사슬과 검사 대상 플래그를 분리합니다.

    하위 명령보다 먼저 플래그가 나오면(예: `npm --prefix x run y`) 전역 플래그와
    하위 명령 플래그를 구분할 수 없으므로 검사하지 않습니다.
    """
    try:
        tokens = shlex.split(rest.replace("`", " "), comments=True)
    except ValueError:
        return None
    if not tokens:
        return None
    return tokens, []


# 저장소 파이썬 스크립트 호출은 실행기 도움말이 아니라 스크립트 자신의 argparse
# 정의와 대조합니다. 줄 이음을 합치지 않으면 `--rounds 3 \` 다음 줄에 놓인 옵션을
# 보지 못하고, `uv run python` 은 python 을 위치 인자로 보아 검사를 멈춥니다.
# 2026-09-21 에 `uv run python scripts/benchmark_offload_loop_lag.py --rounds 3 \`
# 다음 줄 `--json ...` 이 그 두 구멍으로 게이트·독립 리뷰·코디네이터 검토를 모두
# 통과했습니다. 두 하니스에는 --json 이 없고 --output 이 있습니다.
_PY_SCRIPT_COMMAND_RE = re.compile(
    r"^[\s>*\-+|`$#]*(?:[A-Za-z_][A-Za-z0-9_]*=\S*\s+)*"
    r"(?P<prefix>uv\s+run\s+python|python3|python)\s+"
    r"(?P<script>scripts/[\w./-]+\.py)(?P<rest>.*)$"
)

# argparse 가 스스로 제공하므로 어떤 스크립트에도 선언이 없습니다.
PY_SCRIPT_ALWAYS_ALLOWED_OPTIONS = frozenset({"-h", "--help"})

# 파이프·리다이렉션 뒤의 토큰은 다음 프로그램의 것이므로 이 명령의 옵션이 아닙니다.
# `python3 scripts/x.py --json | tail -25` 의 -25 를 x.py 의 옵션으로 세면 없는
# 옵션 오탐이 됩니다. 기존 docker 검사도 첫 위치 인자에서 같은 이유로 멈춥니다.
_SHELL_SEPARATOR_RE = re.compile(r"^(?:\||\|\||&&|;|&|>>?|<|\d+[<>])")

# 셸 명령 치환의 시작(`$(...)` 또는 토큰 머리의 백틱)입니다. 안쪽 명령의 플래그는
# 이 명령의 것이 아닙니다. 문서가 인라인 코드를 닫는 백틱은 토큰 끝에 붙으므로
# 시작으로 보지 않고, 그 백틱만 떼고 옵션으로 계속 봅니다. 시작으로 보면 인라인
# 코드로 적은 명령의 마지막 옵션을 통째로 놓칩니다.
_COMMAND_SUBSTITUTION_START_RE = re.compile(r"\$\(|^`")

# 옵션 이름은 `-` 또는 `--` 뒤에 영문자로 시작합니다. 문장 부호가 붙은 `--quiet:`,
# 화살표 `->`, 범위 표기 `-f/--file`, `tail -25` 의 -25 를 걸러냅니다.
_SCRIPT_FLAG_RE = re.compile(r"^--?[A-Za-z][A-Za-z0-9_-]*$")


def join_continuation_lines(lines: list[str]) -> list[tuple[int, str]]:
    """줄 끝 백슬래시로 이어진 줄을 하나의 명령으로 합칩니다.

    돌려주는 값은 (명령이 시작된 1기준 줄 번호, 합쳐진 텍스트) 목록입니다.
    위반 보고는 합쳐진 줄이 아니라 시작 줄 번호로 합니다. 문서 독자가 찾아야
    하는 위치는 명령이 시작된 줄이기 때문입니다.
    """
    joined: list[tuple[int, str]] = []
    idx = 0
    while idx < len(lines):
        start = idx
        text = lines[idx].rstrip()
        while text.endswith("\\") and idx + 1 < len(lines):
            text = text[:-1].rstrip() + " " + lines[idx + 1].strip()
            idx += 1
        joined.append((start + 1, text))
        idx += 1
    return joined


def collect_script_options(script_path: Path) -> tuple[frozenset[str], str]:
    """스크립트를 실행하거나 import 하지 않고 ast 로 argparse 옵션을 모읍니다.

    돌려주는 값은 (옵션 집합, 건너뛴 사유) 입니다. 사유가 비어 있지 않으면 옵션을
    확정할 수 없다는 뜻이므로 위반으로 판정하지 않습니다. 파일이 없거나, 구문
    오류이거나, add_argument 가 없거나, add_subparsers 로 하위 명령을 나누거나,
    옵션 이름이 문자열 상수가 아니면 확정할 수 없습니다.
    """
    try:
        source = script_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return frozenset(), "스크립트 파일 없음"
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return frozenset(), "구문 오류"

    options: set[str] = set()
    calls = 0
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
            continue
        if node.func.attr == "add_subparsers":
            return frozenset(), "add_subparsers 사용"
        if node.func.attr != "add_argument":
            continue
        calls += 1
        for arg in node.args:
            if not (isinstance(arg, ast.Constant) and isinstance(arg.value, str)):
                return frozenset(), "옵션 이름이 문자열 상수가 아님"
            if arg.value.startswith("-"):
                options.add(arg.value)
    if calls == 0:
        return frozenset(), "add_argument 없음"
    return frozenset(options), ""


def check_command_reality(
    repo: Path,
    changed_files: list[str],
    help_cache: dict[str, str | None] | None = None,
    python_stats: dict[str, int] | None = None,
) -> tuple[list[str], list[str], list[str], int]:
    """변경 파일이 쓰는 명령의 플래그와 스크립트 경로가 실재하는지 검사합니다.

    돌려주는 값은 (위반 목록, 경고 목록, 건너뛴 실행기 목록, 검사한 명령 수) 입니다.
    위반은 실재하지 않는 옵션이고, 경고는 없는 스크립트 경로와 argparse 축약
    옵션입니다. 문서에는 예시용 가짜 경로가 정당하게 등장하므로 경로 누락으로
    병합을 막지 않습니다.

    검사는 두 갈래입니다. docker·npm·gh·uv 는 실행기 도움말과 대조하고,
    `uv run python`·`python3`·`python` 뒤에 `scripts/*.py` 가 오는 명령은 줄 이음을
    합친 뒤 그 스크립트의 argparse 옵션과 대조합니다. `docker compose` 는 하위 명령
    앞의 전역 옵션을 건너뛴 뒤 하위 명령 사슬과 그 옵션을 대조합니다. 파이프·리다이렉션·명령 치환
    뒤의 토큰과 옵션 형태가 아닌 토큰은 다른 프로그램의 것이므로 검사하지 않습니다.
    파이썬 스크립트 검사 수와 건너뛴 수는 python_stats 에 담아 돌려줍니다(선택).
    """
    cache: dict[str, str | None] = {} if help_cache is None else help_cache
    violations: list[str] = []
    warnings: list[str] = []
    skipped: set[str] = set()
    checked = 0
    script_option_cache: dict[str, tuple[frozenset[str], str]] = {}
    python_checked = 0
    python_skipped = 0

    for rel in changed_files:
        path = repo / rel
        if path.suffix not in COMMAND_REALITY_SUFFIXES or not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue

        lines = text.splitlines()
        for lineno, raw_line in enumerate(lines, start=1):
            previous = lines[lineno - 2] if lineno >= 2 else ""
            if COMMAND_REALITY_IGNORE in raw_line or COMMAND_REALITY_IGNORE in previous:
                continue
            for script_rel in _SCRIPT_PATH_RE.findall(raw_line):
                if not (repo / script_rel).exists():
                    warnings.append(f"{rel}:{lineno} 없는 스크립트 경로: {script_rel}")

            match = _COMMAND_LINE_RE.match(raw_line)
            if match is None:
                continue
            exe = match.group("exe")
            parsed = _parse_command(match.group("rest"))
            if parsed is None:
                continue
            tokens = parsed[0]

            depth = COMMAND_REALITY_EXECUTABLES[exe]
            chain: list[str] = []
            global_checks: list[tuple[str, str]] = []
            idx = 0
            # compose 하위 명령보다 앞에 전역 옵션이 올 수 있습니다. 전역 옵션을
            # 건너뛰지 않으면 그 뒤 하위 명령의 옵션을 통째로 놓칩니다.
            in_compose_prefix = False
            while idx < len(tokens) and len(chain) < depth:
                token = tokens[idx]
                if not token.startswith("-"):
                    chain.append(token)
                    idx += 1
                    in_compose_prefix = exe == "docker" and chain == ["compose"]
                    continue
                if not in_compose_prefix:
                    break
                flag = token.split("=", 1)[0]
                # `-f/--file` 같은 범위 표기는 옵션이 아닙니다. 그 자리부터는
                # 산문일 가능성이 크므로 옵션 수집을 멈춥니다.
                if not _SCRIPT_FLAG_RE.match(flag):
                    break
                global_checks.append((" ".join([exe, *chain]), flag))
                idx += 1
                if flag not in DOCKER_COMPOSE_GLOBAL_VALUE_FLAGS:
                    # 값 소비 여부를 알 수 없는 전역 옵션 뒤로는 사슬을 잇지 않습니다.
                    break
                if "=" not in token:
                    idx += 1
                continue
            if not chain:
                # 하위 명령보다 플래그가 먼저 나온 형태는 검사하지 않습니다.
                continue

            flags: list[str] = []
            while idx < len(tokens):
                arg = tokens[idx]
                if arg == "--":
                    break
                if arg.startswith("-") and arg != "-":
                    flag = arg.split("=", 1)[0]
                    # 범위 표기처럼 옵션 형태가 아닌 토큰은 세지 않고 멈춥니다.
                    if not _SCRIPT_FLAG_RE.match(flag):
                        break
                    flags.append(flag)
                    idx += 1
                    continue
                # 첫 위치 인자 뒤의 플래그는 다른 프로그램의 것입니다.
                break
            if not flags and not global_checks:
                continue

            key = " ".join([exe, *chain])
            check_keys: list[str] = []
            for global_key, _global_flag in global_checks:
                if global_key not in check_keys:
                    check_keys.append(global_key)
            if flags and key not in check_keys:
                check_keys.append(key)
            for check_key in check_keys:
                if check_key not in cache:
                    cache[check_key] = _help_text(check_key.split())
            if any(cache[check_key] is None for check_key in check_keys):
                skipped.add(exe)
                continue

            checked += 1
            for global_key, flag in global_checks:
                if not _flag_in_help(flag, cache[global_key] or ""):
                    violations.append(f"{rel}:{lineno} `{global_key}` 에 없는 옵션: {flag}")
            if flags:
                chain_help = cache[key] or ""
                for flag in flags:
                    if not _flag_in_help(flag, chain_help):
                        violations.append(f"{rel}:{lineno} `{key}` 에 없는 옵션: {flag}")

        for start_lineno, joined in join_continuation_lines(lines):
            previous = lines[start_lineno - 2] if start_lineno >= 2 else ""
            if COMMAND_REALITY_IGNORE in joined or COMMAND_REALITY_IGNORE in previous:
                continue
            script_match = _PY_SCRIPT_COMMAND_RE.match(joined)
            if script_match is None:
                continue
            script_rel = script_match.group("script")
            try:
                tokens = shlex.split(script_match.group("rest"), comments=True)
            except ValueError:
                continue
            script_flags: list[str] = []
            for arg in tokens:
                if arg == "--":
                    break
                if _SHELL_SEPARATOR_RE.match(arg) or _COMMAND_SUBSTITUTION_START_RE.search(arg):
                    break
                flag = arg.rstrip("`").split("=", 1)[0]
                if _SCRIPT_FLAG_RE.match(flag):
                    script_flags.append(flag)
            script_flags = [
                flag for flag in script_flags if flag not in PY_SCRIPT_ALWAYS_ALLOWED_OPTIONS
            ]
            if not script_flags:
                continue

            if script_rel not in script_option_cache:
                script_option_cache[script_rel] = collect_script_options(repo / script_rel)
            options, skip_reason = script_option_cache[script_rel]
            if skip_reason:
                python_skipped += 1
                continue

            python_checked += 1
            checked += 1
            for flag in script_flags:
                if flag in options:
                    continue
                # argparse 는 긴 옵션의 고유 접두사를 허용합니다. 접두사가 정확히
                # 하나일 때만 통과시키고, 그 사실을 경고로 남깁니다.
                candidates = sorted(opt for opt in options if opt.startswith(flag))
                if flag.startswith("--") and len(candidates) == 1:
                    warnings.append(
                        f"{rel}:{start_lineno} `{script_rel}` 축약 옵션 {flag} -> {candidates[0]}"
                    )
                    continue
                violations.append(f"{rel}:{start_lineno} `{script_rel}` 에 없는 옵션: {flag}")

    if python_stats is not None:
        python_stats["python_checked"] = python_checked
        python_stats["python_skipped"] = python_skipped
    return violations, warnings, sorted(skipped), checked


def run_gate10_command_reality(repo: Path, changed_files: list[str]) -> GateResult:
    """게이트 10: 변경 파일이 쓰는 명령과 경로의 실재성 검증.

    2026-09-19 에 `docker compose up -d -e VAR=x app` 이 게이트·리뷰·코디네이터
    검토를 모두 통과해 병합됐습니다. `docker compose up` 에는 -e 옵션이 없어
    A/B 측정 하니스가 실행되지 않는 상태였습니다. 이 게이트는 그 부류를 잡습니다.
    저장소 파이썬 스크립트 호출은 줄 이음을 합친 뒤 그 스크립트의 argparse 옵션과
    대조합니다.
    """
    name = "게이트 10 명령 실재성"
    python_stats: dict[str, int] = {}
    violations, warnings, skipped, checked = check_command_reality(
        repo, changed_files, python_stats=python_stats
    )
    details: list[str] = []
    if warnings:
        details.append(f"경고(차단 아님) {len(warnings)}건: {warnings[0]}")
    if skipped:
        details.append(f"실행기 미설치로 건너뜀: {', '.join(skipped)}")
    if python_stats.get("python_skipped"):
        details.append(
            f"파이썬 스크립트 옵션을 확정할 수 없어 건너뜀 {python_stats['python_skipped']}건"
        )
    raw = {
        "violations": violations,
        "warnings": warnings,
        "skipped_executables": skipped,
        "checked": checked,
        "python_script_checked": python_stats.get("python_checked", 0),
        "python_script_skipped": python_stats.get("python_skipped", 0),
    }
    if violations:
        return GateResult(
            name=name,
            status="fail",
            summary=f"실재하지 않는 명령 옵션 {len(violations)}건",
            details=violations[:20] + details,
            raw_data=raw,
        )
    return GateResult(
        name=name,
        status="pass",
        summary=f"명령 {checked}건 검사, 실재하지 않는 옵션 없음",
        details=details,
        raw_data=raw,
    )


@dataclass
class Gate11RunCounts:
    """기준/브랜치 트리에서 pytest 를 한 번 돌린 집계입니다."""

    passed: int = 0
    failed: int = 0
    errors: int = 0
    skipped: int = 0
    failed_ids: list[str] = field(default_factory=list)
    error_ids: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """JSON 에 남길 수치와 실패 시험 id 를 만듭니다."""
        return {
            "passed": self.passed,
            "failed": self.failed,
            "errors": self.errors,
            "skipped": self.skipped,
            "failed_test_ids": self.failed_ids[:GATE11_MAX_FAILED_IDS],
            "error_test_ids": self.error_ids[:GATE11_MAX_FAILED_IDS],
        }


def _gate11_git_text(
    repo: Path,
    args: list[str],
    timeout: int = DEFAULT_GIT_TIMEOUT,
) -> str:
    """게이트 11 의 텍스트 git 호출을 실행합니다."""
    code, stdout, stderr, timed_out = run_command_safe(["git", *args], repo, timeout)
    if timed_out:
        raise GateToolError(f"git {' '.join(args)} 타임아웃 ({timeout}초)")
    if code != 0:
        raise GateToolError(f"git {' '.join(args)} 실패 (종료 코드 {code}): {stderr.strip()}")
    return stdout


def _gate11_git_bytes(repo: Path, args: list[str], timeout: int) -> bytes:
    """tar 스트림처럼 바이트가 필요한 git 호출을 실행합니다."""
    try:
        proc = subprocess.run(  # nosec B603 B607 - shell 없이 고정 인자 목록으로 호출합니다
            ["git", "-C", str(repo), *args],
            capture_output=True,
            timeout=timeout,
            check=False,
            env=normalized_subprocess_env(),
        )
    except subprocess.TimeoutExpired as exc:
        raise GateToolError(f"git {' '.join(args)} 타임아웃 ({timeout}초)") from exc
    except FileNotFoundError as exc:
        raise GateToolError(f"git 실행 파일을 찾을 수 없음: {exc}") from exc
    if proc.returncode != 0:
        stderr = proc.stderr.decode("utf-8", errors="replace").strip()
        raise GateToolError(f"git {' '.join(args)} 실패 (종료 코드 {proc.returncode}): {stderr}")
    return proc.stdout


def get_gate11_target_test_files(
    repo: Path,
    base: str,
    branch: str,
    timeout: int = DEFAULT_GIT_TIMEOUT,
) -> list[str]:
    """base...branch 에서 추가·수정된 tests/**/test_*.py 경로를 반환합니다.

    시험 함수 단위로 좁히지 않고 파일 단위로 돌립니다. 삭제된 시험과
    브라우저 E2E(tests/e2e/)는 대상에서 뺍니다.
    """
    stdout = _gate11_git_text(
        repo,
        [
            "diff",
            "--name-only",
            "-z",
            "--diff-filter=AM",
            f"{base}...{branch}",
            "--",
            "tests/",
        ],
        timeout,
    )
    files: list[str] = []
    for raw in stdout.split("\0"):
        rel = raw.strip()
        if not rel or rel.startswith(GATE11_E2E_PREFIX):
            continue
        path = PurePosixPath(rel)
        if path.suffix != ".py" or not path.name.startswith("test_"):
            continue
        files.append(rel)
    return sorted(dict.fromkeys(files))


def get_gate11_commit_types(
    repo: Path,
    base: str,
    branch: str,
    timeout: int = DEFAULT_GIT_TIMEOUT,
) -> list[str]:
    """base..branch 의 비병합 커밋 type 목록을 반환합니다."""
    stdout = _gate11_git_text(
        repo,
        ["log", "--no-merges", "--format=%s", f"{base}..{branch}"],
        timeout,
    )
    types: list[str] = []
    for subject in stdout.splitlines():
        cleaned = subject.strip()
        if not cleaned:
            continue
        match = GATE11_COMMIT_TYPE_RE.match(cleaned)
        types.append(match.group(1) if match else "unknown")
    return types


def gate11_has_src_changes(
    repo: Path,
    base: str,
    branch: str,
    timeout: int = DEFAULT_GIT_TIMEOUT,
) -> bool:
    """base...branch 에 src/ 변경이 있는지 확인합니다."""
    stdout = _gate11_git_text(
        repo,
        ["diff", "--name-only", f"{base}...{branch}", "--", "src/"],
        timeout,
    )
    return bool(stdout.strip())


def _gate11_capsule_tdd_raw(capsule_text: str) -> str | None:
    """Capsule 원문에서 tdd 값을 찾아 원문 그대로 돌려줍니다.

    Capsule 은 tdd 를 최상위 키로 둘 수도 있고 ORCA_TASK_CAPSULE_V2 루트
    아래에 들여쓰기해 둘 수도 있습니다. 들여쓰기 값은 가장 가까운 0열 키가
    루트일 때만 인정해 다른 중첩 키의 tdd 를 잘못 읽지 않습니다.
    """
    lines = capsule_text.splitlines()
    for idx, line in enumerate(lines):
        match = re.match(r"^([ \t]*)tdd:[ \t]*(.*)$", line)
        if not match:
            continue
        value = re.sub(r"\s+#.*$", "", match.group(2)).strip()
        value = value.strip("\"'").strip()
        if not match.group(1):
            return value
        if _gate11_tdd_under_root(lines, idx):
            return value
    return None


def _gate11_tdd_under_root(lines: list[str], idx: int) -> bool:
    """들여쓰기된 tdd 줄의 가장 가까운 0열 키가 Capsule 루트인지 확인합니다."""
    for prev in range(idx - 1, -1, -1):
        line = lines[prev]
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if line[0].isspace():
            continue
        match = re.match(r"^([A-Za-z_][\w-]*):[ \t]*(?:#.*)?$", line)
        return bool(match and match.group(1) == "ORCA_TASK_CAPSULE_V2")
    return False


def parse_gate11_tdd(capsule_text: str) -> tuple[str, str]:
    """Capsule 의 tdd 선언을 (mode, reason) 으로 해석합니다.

    허용 값은 required 와 exempt(<사유>) 뿐입니다. 키가 없거나 형식이 다르면
    unspecified 로 두어 같은 차단 판정을 받게 합니다.
    """
    raw_value = _gate11_capsule_tdd_raw(capsule_text)
    if raw_value is None or raw_value in ("", GATE11_TDD_UNSPECIFIED):
        return GATE11_TDD_UNSPECIFIED, ""
    if raw_value == GATE11_TDD_REQUIRED:
        return GATE11_TDD_REQUIRED, ""
    if raw_value.startswith(GATE11_EXEMPT_PREFIX) and raw_value.endswith(")"):
        reason = raw_value[len(GATE11_EXEMPT_PREFIX) : -1].strip()
        if reason:
            return "exempt", reason
    return GATE11_TDD_UNSPECIFIED, ""


def _gate11_extract_tree(repo: Path, ref: str, destination: Path, timeout: int) -> None:
    """git archive 로 ref 의 트리를 임시 디렉터리에 풉니다.

    git worktree 를 쓰지 않습니다. worktree 등록이 저장소에 남고, 워커가
    쓸 수 없는 명령이기 때문입니다.
    """
    archive = _gate11_git_bytes(repo, ["archive", "--format=tar", ref], timeout)
    try:
        proc = subprocess.run(  # nosec B603 B607 - shell 없이 고정 인자 목록으로 호출합니다
            ["tar", "-x", "-C", str(destination)],
            input=archive,
            capture_output=True,
            timeout=timeout,
            check=False,
            env=normalized_subprocess_env(),
        )
    except subprocess.TimeoutExpired as exc:
        raise GateToolError(f"{ref} 트리 압축 해제 타임아웃 ({timeout}초)") from exc
    if proc.returncode != 0:
        stderr = proc.stderr.decode("utf-8", errors="replace").strip()
        raise GateToolError(f"{ref} 트리 압축 해제 실패 (종료 코드 {proc.returncode}): {stderr}")


def _gate11_overlay_test_files(
    repo: Path,
    ref: str,
    destination: Path,
    target_files: list[str],
    timeout: int,
) -> None:
    """기준 트리의 대상 시험 파일을 브랜치 판으로 덮어씁니다."""
    for rel in target_files:
        parts = PurePosixPath(rel).parts
        if PurePosixPath(rel).is_absolute() or ".." in parts:
            raise GateToolError(f"대상 시험 경로가 저장소 밖을 가리킴: {rel}")
        content = _gate11_git_bytes(repo, ["show", f"{ref}:{rel}"], timeout)
        path = destination.joinpath(*parts)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)


def _gate11_parse_junit(xml_path: Path) -> Gate11RunCounts:
    """junit xml 에서 단언 실패(failure)와 수집·설정 오류(error)를 구분해 셉니다."""
    try:
        root = ET.parse(xml_path).getroot()  # noqa: S314  # nosec B314 - pytest 가 만든 로컬 XML 만 읽습니다
    except (ET.ParseError, OSError) as exc:
        raise GateToolError(f"junit xml 파싱 실패: {exc}") from exc

    counts = Gate11RunCounts()
    suites = [root] if root.tag == "testsuite" else list(root.iter("testsuite"))
    for suite in suites:
        for case in suite.findall("testcase"):
            classname = case.get("classname", "")
            testname = case.get("name", "")
            node_id = f"{classname}::{testname}" if classname else testname
            if case.find("failure") is not None:
                counts.failed += 1
                counts.failed_ids.append(node_id)
            elif case.find("error") is not None:
                counts.errors += 1
                counts.error_ids.append(node_id)
            elif case.find("skipped") is not None:
                counts.skipped += 1
            else:
                counts.passed += 1
    return counts


def _gate11_run_tree(
    repo: Path,
    ref: str,
    test_ref: str,
    destination: Path,
    target_files: list[str],
    python_executable: str,
    timeout: int,
) -> Gate11RunCounts:
    """ref 트리를 풀고 대상 시험 파일을 test_ref 판으로 덮어 실행합니다.

    실행 파이썬이 워크트리 venv 이면 editable finder 가 임시 트리 밖의 src 를
    import 경로에 섞습니다. pytest 를 `-m` 대신 `-c` 부트스트랩으로 띄워 그
    finder 만 걷어내고, 사설 패키지 경로(site)는 그대로 둡니다.
    """
    _gate11_extract_tree(repo, ref, destination, timeout)
    _gate11_overlay_test_files(repo, test_ref, destination, target_files, timeout)

    env_file = repo / ".env"
    if env_file.is_file():
        shutil.copy2(env_file, destination / ".env")

    xml_path = destination / "gate11_junit.xml"
    cmd = [
        python_executable,
        "-c",
        GATE11_ISOLATED_PYTEST_BOOTSTRAP,
        "-q",
        "-m",
        "not data_assets and not e2e",
        "-p",
        "no:cacheprovider",
        f"--junitxml={xml_path}",
        *target_files,
    ]
    try:
        result = run_process_tree(
            cmd,
            cwd=destination,
            timeout=timeout,
            env=normalized_subprocess_env(),
        )
    except FileNotFoundError as exc:
        raise GateToolError(f"실행 파이썬을 찾을 수 없음 ({python_executable}): {exc}") from exc
    except Exception as exc:
        raise GateToolError(f"{ref} pytest 실행 실패 ({exc})") from exc
    if result.timed_out:
        raise GateToolError(f"{ref} pytest 타임아웃 ({timeout}초)")

    if not xml_path.is_file():
        tail = strip_ansi((result.stdout + "\n" + result.stderr).strip())[-300:]
        raise GateToolError(
            f"{ref} pytest junit xml 미생성 (종료 코드 {result.returncode}): {tail}"
        )
    return _gate11_parse_junit(xml_path)


def run_gate11_fail_pass(
    repo: Path,
    base: str,
    branch: str,
    python_executable: str | None = None,
    timeout: int = GATE11_TIMEOUT_SECONDS,
    capsule_path: Path | None = None,
) -> GateResult:
    """게이트 11: 새 시험이 기준 코드에서는 실패하고 브랜치에서는 통과하는지 확인합니다.

    차단 모드입니다. proven 은 pass, not_proven·collection_only·branch_failed·
    error·no_tests 는 required=True 인 fail 입니다. 면제 type 만 있는 커밋과
    Capsule 의 tdd: exempt(<사유>) 선언은 required=False 인 skipped 입니다.
    """
    started = time.monotonic()
    repo_path = Path(repo).resolve()
    raw: dict[str, Any] = {
        "base": base,
        "branch": branch,
        "target_files": [],
        "commit_types": [],
        "src_changed": False,
        "tdd": GATE11_TDD_UNSPECIFIED,
        "tdd_reason": "",
        "verdict": "error",
    }
    temp_dir: Path | None = None

    def build(verdict: str, summary: str, details: list[str] | None = None) -> GateResult:
        raw["verdict"] = verdict
        raw["duration_seconds"] = round(time.monotonic() - started, 2)
        if verdict == "proven":
            status, required = "pass", True
        elif verdict in GATE11_FAIL_VERDICTS:
            status, required = "fail", True
        else:
            status, required = "skipped", False
        return GateResult(
            name=GATE11_GATE_NAME,
            status=status,
            summary=f"[차단 모드] {summary}",
            details=details or [],
            raw_data=raw,
            required=required,
        )

    try:
        tdd_mode, tdd_reason = GATE11_TDD_UNSPECIFIED, ""
        if capsule_path is not None and Path(capsule_path).exists():
            tdd_mode, tdd_reason = parse_gate11_tdd(load_capsule(capsule_path))
        raw["tdd"] = tdd_mode
        raw["tdd_reason"] = tdd_reason
        if tdd_mode == "exempt":
            return build(
                "exempt_declared",
                f"Capsule tdd: exempt({tdd_reason}) 로 면제 선언됨",
                [f"면제 사유: {tdd_reason}"],
            )

        target_files = get_gate11_target_test_files(repo_path, base, branch)
        raw["target_files"] = target_files
        commit_types = get_gate11_commit_types(repo_path, base, branch)
        raw["commit_types"] = commit_types
        raw["src_changed"] = gate11_has_src_changes(repo_path, base, branch)

        exempt_commits_only = (
            bool(commit_types)
            and not raw["src_changed"]
            and all(commit_type in GATE11_EXEMPT_COMMIT_TYPES for commit_type in commit_types)
        )
        if exempt_commits_only:
            kinds = ", ".join(sorted(set(commit_types)))
            return build(
                "exempt",
                f"문서·정리·리팩터링·시험 커밋만 있고 src/ 변경 없음 (커밋 type {kinds})",
            )
        if not target_files:
            if raw["src_changed"]:
                return build(
                    "no_tests",
                    "src/ 변경이 있으나 대상 시험 파일이 없음 (tests/ 추가·수정 0건)",
                    [
                        "src/ 를 바꾼 Task 는 기준 코드에서 실패하는 시험을 함께 커밋해야 합니다.",
                        "불가피하면 Capsule 에 tdd: exempt(<사유>) 를 선언하세요.",
                    ],
                )
            return build("exempt", "대상 시험 파일 없음 (src/ 변경 없음)")

        if python_executable is None:
            venv_python = repo_path / ".venv" / "bin" / "python"
            python_executable = str(venv_python) if venv_python.is_file() else sys.executable
        executable = python_executable
        if not Path(executable).is_file():
            raise GateToolError(f"실행 파이썬이 없습니다: {executable}")

        temp_dir = Path(tempfile.mkdtemp(prefix="orca_gate11_"))
        base_dir = temp_dir / "base"
        branch_dir = temp_dir / "branch"
        base_dir.mkdir()
        branch_dir.mkdir()

        base_counts = _gate11_run_tree(
            repo_path, base, branch, base_dir, target_files, executable, timeout
        )
        branch_counts = _gate11_run_tree(
            repo_path, branch, branch, branch_dir, target_files, executable, timeout
        )
        raw["base_counts"] = base_counts.to_dict()
        raw["branch_counts"] = branch_counts.to_dict()

        details = [
            f"기준({base}): 통과 {base_counts.passed} / 단언 실패 {base_counts.failed} / 오류 {base_counts.errors}",
            f"브랜치({branch}): 통과 {branch_counts.passed} / 단언 실패 {branch_counts.failed} / 오류 {branch_counts.errors}",
        ]
        if base_counts.failed_ids:
            details.append(f"기준 실패 시험: {', '.join(base_counts.failed_ids[:5])}")
        if branch_counts.failed_ids:
            details.append(f"브랜치 실패 시험: {', '.join(branch_counts.failed_ids[:5])}")

        if branch_counts.failed or branch_counts.errors:
            return build(
                "branch_failed",
                f"브랜치에서 단언 실패 {branch_counts.failed}건·오류 {branch_counts.errors}건",
                details,
            )
        if base_counts.failed:
            return build(
                "proven",
                "기준 코드에서 단언 실패 "
                f"{base_counts.failed}건, 브랜치에서 전부 통과 (시험 파일 {len(target_files)}개)",
                details,
            )
        if base_counts.errors:
            return build(
                "collection_only",
                f"기준 코드에서 수집·import 오류 {base_counts.errors}건만 발생, 단언 실패 0건",
                details,
            )
        return build(
            "not_proven",
            f"기준 코드에서도 실패 없음 (통과 {base_counts.passed}건) - 변경을 잡는 시험 미증명",
            details,
        )
    except Exception as exc:  # 차단 모드에서 도구 오류도 fail 로 남깁니다
        message = str(exc) or exc.__class__.__name__
        return build(
            "error",
            "도구 오류: "
            f"{message[:300]} - Capsule 에 tdd: exempt(<사유>) 를 선언하거나 도구 오류를 해결하세요.",
        )
    finally:
        if temp_dir is not None:
            shutil.rmtree(temp_dir, ignore_errors=True)


# 리뷰·재작업 회차 상한. 같은 원 Task 에 대한 리뷰 회차가 이 값을 넘으면
# (4번째 리뷰 Task 부터) 기본 거부하고 접근 재검토를 요구합니다. 반복 반려는
# 대개 같은 접근을 되풀이하는 신호이며, 그 상태로 병합까지 가면 비용만 늘어납니다.
REWORK_ROUND_LIMIT = 3
REWORK_SUFFIX = "_rework"
GATE12_GATE_NAME = "게이트 12 리뷰 회차 상한"
GATE13_GATE_NAME = "게이트 13 훅 우회 재검사"
GATE13_TIMEOUT_SECONDS = 300
GATE14_GATE_NAME = "게이트 14 Astra 리뷰"
REWORK_ROUND_EXCEED_HINT = (
    "접근을 재검토하십시오. 같은 반려를 되풀이하면 회차만 늘어납니다. "
    "설계를 바꾸거나 범위를 나눠 새 Task 로 시작하고, 그래도 같은 Task 를 "
    "이어야 한다면 --allow-rework-round-exceed 로 의식적 승인을 남기십시오."
)


def rework_base_task_id(task_id: str) -> str:
    """재작업 접미사를 모두 떼어 원 Task ID 를 돌려줍니다."""
    base = (task_id or "").strip()
    while base.endswith(REWORK_SUFFIX):
        base = base[: -len(REWORK_SUFFIX)]
    return base


def rework_round_of_task_id(task_id: str) -> int:
    """Task ID 의 재작업 접미사 개수로 회차를 셉니다. 원 Task 는 1회차입니다."""
    stripped = (task_id or "").strip()
    depth = 0
    while stripped.endswith(REWORK_SUFFIX):
        stripped = stripped[: -len(REWORK_SUFFIX)]
        depth += 1
    return depth + 1


def count_rework_rounds(
    capsule_dir: str | Path,
    task_id: str,
) -> dict[str, Any]:
    """같은 원 Task 계보에서 이미 발급된 재작업 회차를 셉니다.

    두 근거를 함께 봅니다. Capsule 디렉터리 이름의 재작업 접미사 개수는 요청한
    Task ID 가 몇 회차인지를 말해 주고, rejection.json 이 있는 디렉터리는 실제로
    반려가 일어난 회차를 말해 줍니다. 이름 규칙을 우회한 발급이 있어도 반려
    기록이 남아 있으면 회차가 줄어들지 않습니다.
    """
    base = rework_base_task_id(task_id)
    directory = Path(capsule_dir)
    prior_tasks: list[str] = []
    rework_count = 0
    max_depth = 0
    if base and directory.is_dir():
        for child in sorted(directory.iterdir()):
            if not child.is_dir() or rework_base_task_id(child.name) != base:
                continue
            depth = rework_round_of_task_id(child.name) - 1
            max_depth = max(max_depth, depth)
            if (child / "rejection.json").is_file():
                prior_tasks.append(child.name)
                # 원 Task 의 반려는 재작업 회차가 아닙니다. 재작업 Task 의
                # 반려만 다음 회차를 하나 더 쓴 것으로 셀니다.
                if depth > 0:
                    rework_count += 1
    return {
        "original_task_id": base,
        "task_id": (task_id or "").strip(),
        "prior_rework_count": rework_count,
        "prior_rework_tasks": prior_tasks,
        "chain_depth": max_depth,
        # 회차의 기준은 이 Task ID 자신의 접미사 개수입니다. 같은 디렉터리에 더
        # 깊은 계보가 있어도 이 Task 의 회차는 올라가지 않습니다. 접미사가 전혀
        # 없는 ID(이름을 새로 붙여 재발급한 경우)만 반려 이력을 하한으로 씁니다.
        "current_round": (
            rework_round_of_task_id(task_id)
            if rework_round_of_task_id(task_id) > 1
            else max(1, rework_count + 1)
        ),
        "limit": REWORK_ROUND_LIMIT,
    }


# 리뷰 Task 가 원 빌더 Task 를 가리키는 Capsule 필드입니다. 리뷰 회차를 Task ID
# 접미사로만 세면 이름을 새로 붙인 리뷰 Task 가 상한을 우회합니다. 발급 시 이
# 연결을 남기고, 회차는 연결을 따라 원 빌더 Task 기준으로 셉니다.
REVIEW_TARGET_FIELD = "review_target_task_id"


def review_target_of_capsule(capsule_text: str) -> str:
    """Capsule 이 밝힌 리뷰 대상(원 빌더) Task ID 입니다. 없으면 빈 문자열입니다."""
    raw = parse_capsule_scalar(capsule_text, REVIEW_TARGET_FIELD)
    return str(raw or "").strip()


def _capsule_review_target(capsule_file: Path) -> str:
    """Capsule 파일에서 리뷰 대상을 읽습니다. 읽을 수 없으면 빈 문자열입니다."""
    if not capsule_file.is_file():
        return ""
    try:
        return review_target_of_capsule(load_capsule(capsule_file))
    except Exception:  # nosec BLE001 - 손상된 Capsule 하나 때문에 전체 집계를 포기하지 않습니다
        return ""


def _capsule_task_id(capsule_file: Path) -> str:
    """Capsule 파일에서 task_id 를 읽습니다. 읽을 수 없으면 빈 문자열입니다."""
    if not capsule_file.is_file():
        return ""
    try:
        return str(parse_capsule_scalar(load_capsule(capsule_file), "task_id") or "").strip()
    except Exception:  # nosec BLE001 - 손상된 Capsule 하나 때문에 전체 집계를 포기하지 않습니다
        return ""


def list_review_tasks(capsule_dir: str | Path, builder_task_id: str) -> list[str]:
    """원 빌더 Task 를 대상으로 발급된 리뷰 Task ID 를 이름순으로 돌려줍니다.

    Capsule 디렉터리를 훑어 review_target_task_id 가 같은 원 Task 를 가리키는
    Capsule 만 모읍니다. 재작업 접미사가 붙은 빌더 Task 도 같은 계보로 봅니다.
    같은 리뷰 Task 에 Capsule 폴더가 둘 이상 남아 있어도 capsule.yaml 의
    task_id 로 묶어 한 건으로 셉니다. task_id 가 없거나 읽을 수 없는 Capsule 은
    폴더 하나를 한 건으로 셉니다.
    """
    base = rework_base_task_id(builder_task_id)
    directory = Path(capsule_dir)
    reviews: set[str] = set()
    if not base or not directory.is_dir():
        return []
    for child in sorted(directory.iterdir()):
        if not child.is_dir():
            continue
        capsule_file = child / "capsule.yaml"
        if not capsule_file.is_file():
            continue
        target = _capsule_review_target(capsule_file)
        if not target or rework_base_task_id(target) != base:
            continue
        reviews.add(_capsule_task_id(capsule_file) or child.name)
    return sorted(reviews)


def review_round_status(
    capsule_dir: str | Path,
    builder_task_id: str,
    limit: int = REWORK_ROUND_LIMIT,
    allow_exceed: bool = False,
    task_id: str | None = None,
) -> dict[str, Any]:
    """원 빌더 Task 기준으로 리뷰 회차를 판정합니다.

    발급 직전 판정(create)은 기존 리뷰 수 + 1 을 그 리뷰의 회차로 봅니다.
    이미 발급된 리뷰 Task 를 판정할 때(task_id 지정)는 그 Task 의 이름순 위치를
    회차로 씁니다. 어느 쪽이든 접미사 규칙에 기대지 않으므로 이름을 새로 붙인
    리뷰 Task 도 같은 계보에서 회차를 셉니다.
    """
    reviews = list_review_tasks(capsule_dir, builder_task_id)
    current_task = str(task_id or "").strip()
    if current_task and current_task in reviews:
        current_round = reviews.index(current_task) + 1
        basis = "task_position"
    else:
        current_round = len(reviews) + 1
        basis = "next_task"
    status: dict[str, Any] = {
        "original_task_id": rework_base_task_id(builder_task_id),
        "task_id": current_task,
        "review_target_task_id": str(builder_task_id or "").strip(),
        "review_tasks": reviews,
        "prior_review_count": len(reviews),
        "round_basis": basis,
        "current_round": current_round,
        "next_round": current_round,
        "judged_round": current_round,
        "limit": int(limit),
    }
    exceeded = current_round > int(limit)
    status["exceeded"] = exceeded
    status["allow_exceed"] = bool(allow_exceed)
    status["allowed"] = (not exceeded) or bool(allow_exceed)
    status["hint"] = REWORK_ROUND_EXCEED_HINT if exceeded else ""
    return status


def rework_round_status(
    capsule_dir: str | Path,
    task_id: str,
    limit: int = REWORK_ROUND_LIMIT,
    allow_exceed: bool = False,
    next_round: bool = False,
) -> dict[str, Any]:
    """이 회차가 상한 안인지 판정합니다.

    next_round 를 켜면 지금 Task 가 아니라 지금 Task 를 반려해 새로 만들
    재작업 Task 의 회차를 판정합니다. 발급 직전 거부는 이 형태입니다.
    """
    status = count_rework_rounds(capsule_dir, task_id)
    status["limit"] = int(limit)
    # 생성될 재작업 Task 는 지금 Task 보다 한 회차 뒤입니다.
    status["next_round"] = int(status["current_round"]) + 1
    judged = int(status["next_round"]) if next_round else int(status["current_round"])
    status["judged_round"] = judged
    exceeded = judged > int(limit)
    status["exceeded"] = exceeded
    status["allow_exceed"] = bool(allow_exceed)
    status["allowed"] = (not exceeded) or bool(allow_exceed)
    status["hint"] = REWORK_ROUND_EXCEED_HINT if exceeded else ""
    return status


def run_gate12_rework_round_cap(
    capsule_path: str | Path | None,
    allow_exceed: bool = False,
) -> GateResult:
    """게이트 12: 같은 원 Task 의 리뷰·재작업 회차가 상한을 넘지 않았는지 봅니다.

    Capsule 이 없으면 이 호출의 적용 대상이 아니므로 required=False 인
    건너뜀입니다. Capsule 이 있으면 회차를 세고, 상한을 넘은 Task 는
    접근 재검토를 요구하는 fail 입니다. 승인은 --allow-rework-round-exceed
    로만 남깁니다.
    """
    raw: dict[str, Any] = {
        "limit": REWORK_ROUND_LIMIT,
        "allow_exceed": bool(allow_exceed),
        "task_id": "",
        "current_round": 0,
        "next_round": 0,
        "prior_rework_tasks": [],
    }
    if capsule_path is None:
        return GateResult(
            name=GATE12_GATE_NAME,
            status="skipped",
            summary="Capsule 미지정 - 리뷰 회차 상한 검사 대상 아님",
            raw_data=raw,
            required=False,
        )

    path = Path(capsule_path)
    if not path.is_file():
        return GateResult(
            name=GATE12_GATE_NAME,
            status="skipped",
            summary=f"Capsule 파일 없음: {path}",
            raw_data=raw,
            required=False,
        )

    capsule_text = load_capsule(path)
    task_id = str(parse_capsule_scalar(capsule_text, "task_id") or "").strip()
    raw["task_id"] = task_id
    if not task_id:
        return GateResult(
            name=GATE12_GATE_NAME,
            status="skipped",
            summary="Capsule 에 task_id 가 없어 회차를 셀 수 없음",
            raw_data=raw,
            required=False,
        )

    # 리뷰 Task 는 원 빌더 Task 기준으로 세야 이름을 새로 붙여도 회차가 늘어납니다.
    review_target = review_target_of_capsule(capsule_text)
    role = str(parse_capsule_scalar(capsule_text, "role") or "").strip()
    raw["role"] = role
    if role == "reviewer" and not review_target:
        # 대상 없는 reviewer Capsule 은 회차를 셀 수 없습니다. 계보 접미사로
        # 대신 세면 새 이름의 리뷰 Task 가 상한을 그대로 통과합니다(2026-12-16 사례).
        return GateResult(
            name=GATE12_GATE_NAME,
            status="fail",
            summary="reviewer Capsule 에 리뷰 대상(원 빌더 Task)이 없어 회차를 셀 수 없음",
            details=[
                "Capsule 에 review_target_task_id 를 넣어 원 빌더 Task 를 밝히십시오.",
                REWORK_ROUND_EXCEED_HINT,
            ],
            raw_data=raw,
            required=True,
        )
    if review_target:
        raw["review_target_task_id"] = review_target
        raw["round_basis"] = "review_target"
        status = review_round_status(
            path.parent.parent,
            review_target,
            allow_exceed=allow_exceed,
            task_id=task_id,
        )
    else:
        raw["round_basis"] = "rework_suffix"
        status = rework_round_status(
            path.parent.parent,
            task_id,
            allow_exceed=allow_exceed,
        )
    raw.update(status)

    if status["allowed"]:
        return GateResult(
            name=GATE12_GATE_NAME,
            status="pass",
            summary=(
                f"원 Task {status['original_task_id']} 의 "
                f"{status['judged_round']}회차 (상한 {status['limit']})"
            ),
            details=(
                ["--allow-rework-round-exceed 로 승인된 회차입니다."] if status["exceeded"] else []
            ),
            raw_data=raw,
            required=True,
        )

    return GateResult(
        name=GATE12_GATE_NAME,
        status="fail",
        summary=(
            f"원 Task {status['original_task_id']} 의 {status['judged_round']}회차 - "
            f"리뷰 회차 상한 {status['limit']} 초과"
        ),
        details=[REWORK_ROUND_EXCEED_HINT],
        raw_data=raw,
        required=True,
    )


def strip_ansi(text: str) -> str:
    """터미널 ANSI 제어/색상 코드를 제거합니다."""
    return ANSI_ESCAPE_RE.sub("", text)


def parse_pytest_output(stdout: str, stderr: str) -> tuple[str, list[str]]:
    """pytest -q 출력에서 요약 줄과 실패한 테스트 node id 목록을 추출합니다."""
    text = strip_ansi((stdout + "\n" + stderr).strip())
    if not text:
        return "출력 없음", []

    lines = [line.strip() for line in text.splitlines() if line.strip()]

    failed_nodes: list[str] = []
    for line in lines:
        if line.startswith("FAILED "):
            match = re.match(r"^FAILED\s+([^\s:]+(?:::[^\s:]+)*)", line)
            if match:
                node = match.group(1).strip()
                if node not in failed_nodes:
                    failed_nodes.append(node)

    summary_line = ""
    for line in reversed(lines):
        if "Docs: https://docs.pytest.org" in line or line.startswith("---"):
            continue
        cleaned = re.sub(r"^=+|=+$", "", line).strip()
        if re.search(
            r"\b(?:passed|failed|skipped|error|errors|warning|warnings)\b.*\bin\b",
            cleaned,
            re.IGNORECASE,
        ) or re.search(r"\b(?:passed|failed|skipped|error|errors)\b", cleaned, re.IGNORECASE):
            summary_line = cleaned
            break

    if not summary_line:
        summary_line = re.sub(r"^=+|=+$", "", lines[-1]).strip()

    return summary_line, failed_nodes


def format_failed_nodes(nodes: list[str], max_show: int = 5) -> str:
    """실패한 node id 목록을 최대 max_show 개수까지 나열하고 나머지는 건수로 표기합니다."""
    if not nodes:
        return ""
    shown = nodes[:max_show]
    remainder = len(nodes) - max_show
    out = ", ".join(shown)
    if remainder > 0:
        out += f" (외 {remainder}건)"
    return out


NPM_SCRIPT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9:_-]*$")

# npm 스크립트 이름과 그것이 실제로 덮는 검증 능력의 대응입니다. 여기 없는
# 스크립트는 실행은 되지만 아무 능력도 덮지 않습니다. `npm run lint` 하나로
# test 와 build 를 대신할 수 없어야 합니다. test 와 build 를 모두 수행하는
# 통합 스크립트를 쓰려면 그 이름을 여기 명시적으로 등록합니다.
NPM_SCRIPT_CAPABILITIES = {
    "test": frozenset({CAP_FRONTEND_TEST}),
    "build": frozenset({CAP_FRONTEND_BUILD}),
}

# 루트 package.json 의 스크립트입니다. 컴파일된 CSS 산출물을 만들므로 별도
# 능력에 대응합니다. `--prefix` 없이 부르는 형태가 정본입니다.
NPM_ROOT_SCRIPT_CAPABILITIES = {
    "build:css": frozenset({CAP_CSS_BUILD}),
}


@dataclass
class VerificationCommand:
    """게이트 3 이 실행할 수 있는 형태로 해석된 검증 명령."""

    source: str
    argv: list[str]
    cwd: str | None = None
    provides: frozenset[str] = frozenset()
    kind: str = "pytest"


def _parse_npm_command(source: str, tokens: list[str]) -> VerificationCommand:
    """npm 검증 명령을 해석합니다. `npm ci` 와 `npm run <script>` 만 허용합니다."""
    prefix: str | None = None
    rest: list[str] = []
    idx = 1
    while idx < len(tokens):
        arg = tokens[idx]
        if arg == "--prefix":
            if idx + 1 >= len(tokens):
                raise ValueError("--prefix 뒤에 경로가 없습니다")
            prefix = tokens[idx + 1]
            idx += 2
            continue
        if arg.startswith("--prefix="):
            prefix = arg.split("=", 1)[1]
            idx += 1
            continue
        rest.append(arg)
        idx += 1

    if prefix is not None:
        prefix_path = Path(prefix)
        if prefix_path.is_absolute() or ".." in prefix_path.parts:
            raise ValueError("--prefix 는 저장소 안의 상대 경로여야 합니다")
        prefix = prefix_path.as_posix()

    if rest == ["ci"]:
        # 설치는 검증이 아니므로 어느 능력도 덮지 않습니다.
        return VerificationCommand(source, ["npm", "ci"], prefix, frozenset(), "npm")
    if len(rest) == 2 and rest[0] == "run" and NPM_SCRIPT_RE.match(rest[1]):
        if prefix is None:
            # 루트 package.json 의 스크립트. 프런트엔드 빌드와 능력을 섞지 않습니다.
            provides = NPM_ROOT_SCRIPT_CAPABILITIES.get(rest[1], frozenset())
        elif prefix.startswith("frontend"):
            provides = NPM_SCRIPT_CAPABILITIES.get(rest[1], frozenset())
        else:
            provides = frozenset()
        return VerificationCommand(source, ["npm", "run", rest[1]], prefix, provides, "npm")
    raise ValueError("허용되는 npm 명령은 'npm ci' 와 'npm run <script>' 뿐입니다")


# 값을 하나 더 먹는 docker build 옵션들입니다. 목록에 없는 `--flag` 는 불리언으로
# 봅니다. 값을 먹는 옵션을 빠뜨리면 그 값이 위치 인자로 세어져 위치 인자가 둘이
# 되고, 아래 판정이 거부합니다. 조용히 잘못된 컨텍스트를 고르지는 않습니다.
DOCKER_BUILD_VALUE_FLAGS = frozenset(
    {
        "-t",
        "--tag",
        "-f",
        "--file",
        "--build-arg",
        "--target",
        "--platform",
        "--label",
        "--network",
        "--cache-from",
        "--cache-to",
        "--output",
        "-o",
        "--progress",
        "--secret",
        "--ssh",
        "--add-host",
        "--iidfile",
        "--shm-size",
        "--memory",
        "-m",
        "--memory-swap",
        "--cpu-shares",
        "--ulimit",
        "--allow",
        "--attest",
        "--provenance",
        "--sbom",
        "--metadata-file",
        "--builder",
    }
)


def _docker_build_context(tokens: list[str]) -> str:
    """`docker build` 인자에서 빌드 컨텍스트(유일한 위치 인자)를 뽑습니다.

    마지막 토큰을 그냥 쓰면 `docker build -t x` 의 태그를 컨텍스트로 읽습니다.
    옵션이 먹는 값을 건너뛰고 남은 위치 인자가 정확히 하나여야 합니다.
    """
    positionals: list[str] = []
    idx = 2  # docker build 다음부터
    while idx < len(tokens):
        arg = tokens[idx]
        if arg.startswith("-"):
            if arg in DOCKER_BUILD_VALUE_FLAGS:
                idx += 2
                continue
            idx += 1
            continue
        positionals.append(arg)
        idx += 1

    if len(positionals) != 1:
        raise ValueError("docker build 는 빌드 컨텍스트 경로를 정확히 하나 받아야 합니다")
    context = positionals[0]
    context_path = PurePosixPath(context)
    if context_path.is_absolute() or ".." in context_path.parts:
        raise ValueError("빌드 컨텍스트는 저장소 안의 상대 경로여야 합니다")
    return context


def _validate_compose_file_value(value: str) -> None:
    """compose -f/--file 값이 저장소 안의 상대 경로인지 검증합니다."""
    if not value or not value.strip():
        raise ValueError("compose 파일 경로가 비어 있습니다")
    cleaned = value.strip()
    path = PurePosixPath(cleaned)
    if path.is_absolute() or ".." in path.parts:
        raise ValueError("compose 파일은 저장소 안의 상대 경로여야 합니다")


def _parse_docker_command(source: str, tokens: list[str]) -> VerificationCommand:
    """docker 검증 명령을 해석합니다. `docker build` 와 `docker compose config` 만 허용합니다.

    docker 는 AGENTS.md 4장의 공유 자원입니다. 이 명령을 검증에 넣는 Task 는
    shared_resources 에 docker 를 선언해야 다른 섹션과 겹치지 않습니다.

    compose 형태는 `docker compose config` 외에 compose 와 config 사이에
    `-f <파일>` 또는 `--file <파일>` (또는 `--file=<파일>`) 만 추가로 받습니다.
    그 밖의 옵션은 거부합니다. 파일 값은 저장소 안의 상대 경로여야 하며
    절대 경로와 상위 디렉터리 탈출(..)을 거부합니다. 능력은 -f 유무와 무관하게
    compose_config 하나로 계산합니다.
    """
    if tokens[1:2] == ["build"]:
        context = _docker_build_context(tokens)
        return VerificationCommand(
            source, list(tokens), None, frozenset({docker_build_capability(context)}), "raw"
        )
    if tokens[1:2] == ["compose"]:
        idx = 2
        while idx < len(tokens):
            arg = tokens[idx]
            if arg in ("-f", "--file"):
                if idx + 1 >= len(tokens):
                    raise ValueError("compose 파일 옵션 뒤에 경로가 없습니다")
                _validate_compose_file_value(tokens[idx + 1])
                idx += 2
                continue
            if arg.startswith("--file="):
                _validate_compose_file_value(arg.split("=", 1)[1])
                idx += 1
                continue
            break
        if tokens[idx : idx + 1] == ["config"]:
            return VerificationCommand(
                source, list(tokens), None, frozenset({CAP_COMPOSE_CONFIG}), "raw"
            )
    raise ValueError("허용되는 docker 명령은 'docker build' 와 'docker compose config' 뿐입니다")


def _parse_git_command(source: str, tokens: list[str]) -> VerificationCommand:
    """`git diff --exit-code -- <컴파일된 CSS>` 형태만 검증 명령으로 허용합니다.

    재빌드한 tailwind.css 가 커밋본과 같은지 확인하는 용도 하나만 엽니다.
    그 밖의 git 하위 명령은 저장소 상태를 바꾸거나(`commit`, `checkout`) 검증과
    무관하므로 거부합니다. 경로도 컴파일 대상 디렉터리 안으로 제한해, 무관한
    파일의 diff 를 CSS 검증으로 위장하지 못하게 합니다.

    diff 가 있으면 종료 코드 1 이므로 게이트 3 이 실패로 판정합니다.
    """
    if tokens[1:3] != ["diff", "--exit-code"]:
        raise ValueError("허용되는 git 명령은 'git diff --exit-code' 뿐입니다")
    rest = tokens[3:]
    if rest[:1] != ["--"]:
        raise ValueError("'git diff --exit-code' 뒤에는 '--' 와 경로가 필요합니다")
    paths = rest[1:]
    if not paths:
        raise ValueError("'git diff --exit-code --' 뒤에 경로가 없습니다")
    for raw in paths:
        path = PurePosixPath(raw)
        if path.is_absolute() or ".." in path.parts:
            raise ValueError("git diff 경로는 저장소 안의 상대 경로여야 합니다")
        if not path.as_posix().startswith(CSS_STATIC_DIR):
            raise ValueError(f"git diff 경로는 {CSS_STATIC_DIR} 안이어야 합니다")
    return VerificationCommand(source, list(tokens), None, frozenset({CAP_CSS_DIFF}), "raw")


def _parse_bandit_command(command: str, tokens: list[str]) -> VerificationCommand:
    args = tokens[1:]
    if args.count("-q") > 1:
        raise ValueError("bandit 검증 명령의 -q 는 한 번만 허용합니다")
    normalized = [arg for arg in args if arg != "-q"]
    if normalized != ["-c", "pyproject.toml", "-r", "src/", "scripts/"]:
        raise ValueError(
            "bandit 검증 명령은 'uv run bandit [-q] -c pyproject.toml -r src/ scripts/' 형태만 허용합니다"
        )
    return VerificationCommand(
        command,
        ["uv", "run", "bandit", *args],
        None,
        frozenset({CAP_SECURITY_BANDIT}),
        "raw",
    )


def parse_verification_command(command: str) -> VerificationCommand:
    """Capsule 의 검증 명령 문자열을 허용 목록에 대조해 실행 사양으로 바꿉니다.

    임의 문자열을 셸에 넘기면 Capsule 을 쓰는 쪽이 코디네이터 권한으로 아무
    명령이나 실행시킬 수 있습니다. 허용된 실행기만 고정 인자 목록으로 만들고
    나머지는 거부합니다. 인식하지 못한 명령을 조용히 버리면 검증한 적 없는
    Task 가 통과하므로, 거부는 게이트 3 실패로 드러냅니다.
    """
    try:
        tokens = shlex.split(command)
    except ValueError as exc:
        raise ValueError(f"명령 파싱 실패: {exc}") from exc
    if not tokens:
        raise ValueError("빈 명령")
    had_uv_run = tokens[:2] == ["uv", "run"]
    if had_uv_run:
        tokens = tokens[2:]
    if not tokens:
        raise ValueError("실행 대상이 없는 명령")

    head = tokens[0]
    if head == "pytest":
        return VerificationCommand(
            command,
            ["uv", "run", "pytest", *tokens[1:]],
            None,
            frozenset({CAP_BACKEND_PYTEST}),
        )
    if head == "mypy":
        return VerificationCommand(
            command,
            ["uv", "run", "mypy", *tokens[1:]],
            None,
            frozenset({CAP_BACKEND_MYPY}),
            "raw",
        )
    if head == "npm":
        return _parse_npm_command(command, tokens)
    if head == "docker":
        return _parse_docker_command(command, tokens)
    if head == "git":
        return _parse_git_command(command, tokens)
    if head == "actionlint":
        return VerificationCommand(
            command, ["uv", "run", "actionlint", *tokens[1:]], None, frozenset({CAP_WORKFLOW_LINT})
        )
    if head == "bandit":
        return _parse_bandit_command(command, tokens)
    if (
        not had_uv_run
        and head in {"python", "python3", sys.executable}
        and len(tokens) > 1
        and Path(tokens[1]).name == "impacted_tests.py"
    ):
        if tokens[1:] != ["scripts/impacted_tests.py", "--base", "main", "--run"]:
            raise ValueError(
                "영향 시험 명령은 'python3 scripts/impacted_tests.py --base main --run' 형태만 허용합니다"
            )
        return VerificationCommand(
            command,
            [sys.executable, "scripts/impacted_tests.py", "--base", "main", "--run"],
            None,
            frozenset({CAP_BACKEND_PYTEST}),
            "raw",
        )
    if (
        head in {"python", "python3", sys.executable}
        and len(tokens) > 1
        and Path(tokens[1]).name == "validate_agent_rules.py"
    ):
        # 게이트 4 가 이미 같은 검사를 수행하므로 중복 실행하지 않습니다.
        return VerificationCommand(command, [], None, frozenset(), "noop")
    raise ValueError(f"허용 목록에 없는 검증 명령: {head}")


def summarize_command_output(stdout: str, stderr: str) -> str:
    """pytest 가 아닌 검증 명령의 출력에서 마지막 의미 있는 줄을 뽑습니다."""
    text = strip_ansi((stdout + "\n" + stderr).strip())
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return truncate(lines[-1], 200) if lines else "출력 없음"


def build_pytest_retry_argv(failed_nodes: list[str]) -> list[str]:
    """실패한 pytest 노드만 단독 재실행하는 고정 인자 목록을 만듭니다.

    부하 오탐과 실제 실패를 가르는 용도이며 최대 1회만 호출합니다.
    원 명령의 선택지(마커, 경로, 병렬도)를 계승하지 않고 노드 목록만
    `-q` 로 돌립니다. 전량 재실행은 오탐 비용을 키우므로 하지 않습니다.
    """
    return ["uv", "run", "pytest", *failed_nodes, "-q"]


def run_gate3_tests(
    tests: list[str],
    repo: Path,
    timeout: int = DEFAULT_PYTEST_TIMEOUT,
    required: bool = True,
    commands: list[str] | None = None,
    capabilities: set[str] | None = None,
    no_reuse: bool = False,
    records_dir: Path | None = None,
) -> GateResult:
    """게이트 3: Capsule 이 지정한 검증 명령을 허용 목록 안에서 실행합니다.

    tests 는 pytest 인자만 받던 종전 경로이고, commands 는 Capsule 의
    verification_commands 원문입니다. 실행 대상이 하나도 없거나 변경이 요구하는
    검증 능력을 덮는 명령이 없으면 --strict 에서 실패합니다. pytest 만 실행하던
    시절에는 frontend 변경이 무관한 backend pytest 통과로 이 게이트를 넘었습니다.
    records_dir 는 기본 기록 위치를 명시적으로 덮어쓸 때만 쓰며 재사용 조건은
    바꾸지 않습니다.
    """
    if capabilities is None:
        capabilities = {CAP_BACKEND_PYTEST} if required else set()

    specs: list[VerificationCommand] = []
    invalid: list[str] = []
    for test_spec in tests:
        args = shlex.split(test_spec)
        argv = ["uv", "run", "pytest", *args]
        if "-q" not in args and "--quiet" not in args:
            argv.append("-q")
        specs.append(VerificationCommand(test_spec, argv, None, frozenset({CAP_BACKEND_PYTEST})))
    for command in commands or []:
        try:
            specs.append(parse_verification_command(command))
        except ValueError as exc:
            invalid.append(f"{command}: {exc}")

    executable = [spec for spec in specs if spec.argv]
    covered: set[str] = set()
    for spec in specs:
        covered |= spec.provides
    uncovered = sorted(capabilities - covered)

    try:
        from scripts import orca_run_verification as verification_records
    except Exception:
        verification_records = None

    results: list[dict[str, Any]] = []
    details: list[str] = []
    all_passed = True

    def save_record(
        tree_value: str,
        clean_before_value: bool,
        executed_at_value: str,
        source: str,
        exit_code_value: int,
        summary_value: str,
    ) -> None:
        if verification_records is None or not tree_value:
            return
        clean_after = verification_records.worktree_is_clean(repo)
        verification_records.record_command_result(
            repo,
            tree=tree_value,
            command=source,
            exit_code=exit_code_value,
            worktree_clean=bool(clean_before_value and clean_after),
            executed_at=executed_at_value,
            summary=summary_value,
            records_dir=records_dir,
        )

    for spec in executable:
        cwd = repo / spec.cwd if spec.cwd else repo
        if not cwd.is_dir():
            all_passed = False
            details.append(f"{spec.source}: 실행 디렉터리 없음 ({cwd})")
            results.append({"target": spec.source, "exit_code": 2, "summary": "실행 디렉터리 없음"})
            continue

        tree = ""
        clean_before = False
        executed_at = ""
        if verification_records is not None:
            tree = verification_records.current_tree_hash(repo)
            clean_before = verification_records.worktree_is_clean(repo) if tree else False
            executed_at = verification_records.utc_now_iso()

        reuse_allowed = (
            spec.kind == "pytest"
            and verification_records is not None
            and verification_records.is_full_suite_pytest_command(spec.source)
        )
        if not no_reuse and reuse_allowed and tree and clean_before:
            reused_record = verification_records.find_reusable_record(
                repo, tree=tree, command=spec.source, records_dir=records_dir
            )
            if reused_record is not None:
                summary_line = str(reused_record.get("summary") or "reused result")
                reused_at = str(reused_record.get("executed_at") or "")
                results.append(
                    {
                        "target": spec.source,
                        "exit_code": 0,
                        "summary": summary_line,
                        "failed_nodes": [],
                        "reused": True,
                        "reused_at": reused_at,
                        "tree": tree,
                    }
                )
                details.append(f"{spec.source}: {summary_line} | reused {reused_at}")
                continue

        code, stdout, stderr, timed_out = run_command_safe(spec.argv, cwd, timeout)
        if timed_out:
            raise GateToolError(f"검증 명령 타임아웃 ({timeout}초): {spec.source}")

        if spec.kind == "pytest":
            summary_line, failed_nodes = parse_pytest_output(stdout, stderr)
        else:
            summary_line, failed_nodes = summarize_command_output(stdout, stderr), []
        if spec.kind == "pytest" and code != 0 and failed_nodes:
            retry_argv = build_pytest_retry_argv(failed_nodes)
            retry_code, retry_stdout, retry_stderr, retry_timed_out = run_command_safe(
                retry_argv, cwd, timeout
            )
            if retry_timed_out:
                raise GateToolError(f"검증 명령 타임아웃 ({timeout}초): {spec.source} (재시도)")
            retry_summary, retry_failed = parse_pytest_output(retry_stdout, retry_stderr)
            retry_passed = retry_code == 0
            if not retry_passed:
                all_passed = False
            results.append(
                {
                    "target": spec.source,
                    "exit_code": retry_code,
                    "summary": retry_summary,
                    "failed_nodes": retry_failed if not retry_passed else failed_nodes,
                    "retried": True,
                    "retry_passed": retry_passed,
                    "first_run": {
                        "exit_code": code,
                        "summary": summary_line,
                        "failed_nodes": failed_nodes,
                    },
                    "retry": {
                        "argv": retry_argv,
                        "exit_code": retry_code,
                        "summary": retry_summary,
                        "failed_nodes": retry_failed,
                    },
                }
            )
            if retry_passed:
                detail_line = (
                    f"{spec.source}: {summary_line} | 실패: "
                    f"{format_failed_nodes(failed_nodes, max_show=5)} "
                    f"=> 단독 재시도 통과 (오탐): {retry_summary}"
                )
            else:
                detail_line = (
                    f"{spec.source}: {summary_line} | 실패: "
                    f"{format_failed_nodes(failed_nodes, max_show=5)} "
                    f"=> 단독 재시도 실패: {retry_summary}"
                )
                if retry_failed:
                    detail_line += (
                        f" | 재시도 실패: {format_failed_nodes(retry_failed, max_show=5)}"
                    )
            details.append(detail_line)
            save_record(tree, clean_before, executed_at, spec.source, code, summary_line)
            continue
        if code != 0:
            all_passed = False

        results.append(
            {
                "target": spec.source,
                "exit_code": code,
                "summary": summary_line,
                "failed_nodes": failed_nodes,
            }
        )
        detail_line = f"{spec.source}: {summary_line}"
        if failed_nodes:
            detail_line += f" | 실패: {format_failed_nodes(failed_nodes, max_show=5)}"
        details.append(detail_line)
        save_record(tree, clean_before, executed_at, spec.source, code, summary_line)

    flaky_passes = sum(1 for r in results if r.get("retried") and r.get("retry_passed"))
    retried_count = sum(1 for r in results if r.get("retried"))
    reused_count = sum(1 for r in results if r.get("reused"))
    raw_data = {
        "results": results,
        "required_capabilities": sorted(capabilities),
        "covered_capabilities": sorted(covered),
        "uncovered_capabilities": uncovered,
        "invalid_commands": invalid,
        "retried_count": retried_count,
        "flaky_pass_count": flaky_passes,
        "reused_count": reused_count,
    }

    if invalid:
        return GateResult(
            name="게이트 3 테스트",
            status="fail",
            summary=f"허용되지 않은 검증 명령 {len(invalid)}건",
            details=details + [f"거부: {item}" for item in invalid],
            raw_data=raw_data,
            required=bool(capabilities),
        )

    if not all_passed:
        return GateResult(
            name="게이트 3 테스트",
            status="fail",
            summary=f"검증 명령 {len(executable)}건 실행: 실패 발생",
            details=details,
            raw_data=raw_data,
            required=bool(capabilities),
        )

    if uncovered:
        return GateResult(
            name="게이트 3 테스트",
            status="skipped",
            summary=f"미검증 능력: {', '.join(uncovered)}",
            details=details,
            raw_data=raw_data,
            required=True,
        )

    if not executable:
        return GateResult(
            name="게이트 3 테스트",
            status="skipped",
            summary="실행할 검증 명령 없음",
            details=details,
            raw_data=raw_data,
            required=bool(capabilities),
        )

    summary = f"검증 명령 {len(executable)}건 실행: 전체 통과"
    if flaky_passes:
        summary += f" (pytest 오탐 {flaky_passes}건 단독 재시도 통과)"
    if reused_count:
        summary += f" (실행 기록 재사용 {reused_count}건)"
    return GateResult(
        name="게이트 3 테스트",
        status="pass",
        summary=summary,
        details=details,
        raw_data=raw_data,
        required=bool(capabilities),
    )


def parse_validate_agent_rules_output(stdout: str, stderr: str) -> str:
    """validate_agent_rules.py 출력에서 마지막 요약 줄을 추출합니다."""
    text = strip_ansi((stdout + "\n" + stderr).strip())
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    for line in reversed(lines):
        if line.startswith("검증 통과") or line.startswith("검증 실패"):
            return line
    return lines[-1] if lines else "결과 없음"


def run_gate4_rules(
    repo: Path,
    timeout: int = DEFAULT_VALIDATE_TIMEOUT,
) -> GateResult:
    """게이트 4: 다중 에이전트 규칙 검증 (validate_agent_rules.py)."""
    script_path = repo / "scripts" / "validate_agent_rules.py"
    if not script_path.exists():
        raise GateToolError(f"규칙 검증 스크립트 없음: {script_path}")

    cmd = [sys.executable, str(script_path), "--quiet"]
    code, stdout, stderr, timed_out = run_command_safe(cmd, repo, timeout)
    if timed_out:
        raise GateToolError(f"validate_agent_rules.py 타임아웃 ({timeout}초)")

    summary_line = parse_validate_agent_rules_output(stdout, stderr)
    status = "pass" if code == 0 else "fail"
    details = [] if code == 0 else [f"종료 코드: {code}"]

    return GateResult(
        name="게이트 4 규칙 검증",
        status=status,
        summary=summary_line,
        details=details,
        raw_data={
            "exit_code": code,
            "summary": summary_line,
        },
    )


def run_gate4b_lint(
    repo: Path,
    timeout: int = DEFAULT_VALIDATE_TIMEOUT,
) -> GateResult:
    """게이트 4b: 저장소 전체 ruff 검사.

    워커의 "린터 통과" 보고는 그 워커가 지정한 경로에 대한 것일 뿐입니다.
    2026-08-17 에 워커가 src 만 검사하고 자기가 만든 테스트 파일을 빼놓아
    병합 후 main 에서 오류 4건이 나왔습니다. 범위를 저장소 전체로 못박습니다.
    """
    cmd = ["uv", "run", "ruff", "check", ".", "--output-format", "concise"]
    code, stdout, stderr, timed_out = run_command_safe(cmd, repo, timeout)
    if timed_out:
        raise GateToolError(f"ruff check 타임아웃 ({timeout}초)")

    combined = f"{stdout}\n{stderr}".strip()
    if code == 0:
        return GateResult(
            name="게이트 4b 린터",
            status="pass",
            summary="ruff check . 통과 (저장소 전체)",
            details=[],
            raw_data={"exit_code": code},
        )

    offenders = [ln for ln in combined.splitlines() if ln.strip() and ":" in ln][:10]
    return GateResult(
        name="게이트 4b 린터",
        status="fail",
        summary=f"ruff check . 실패 (종료 코드 {code})",
        details=offenders,
        raw_data={"exit_code": code, "offenders": offenders},
    )


def run_gate5_review_report(
    review_report_path: Path | None,
    capsule_path: Path | None,
) -> GateResult:
    """게이트 5: 리뷰 보고서 계약 판정 (validate_review_report)."""
    if review_report_path is None:
        # 리뷰 보고를 넘기지 않은 호출은 이 단계에서 리뷰를 검증하지 않겠다는
        # 뜻입니다. finalize 는 Level 1 을 먼저 돌리고 리뷰어를 그 뒤에 돌리므로
        # 이 시점에는 보고서가 존재할 수 없습니다. 이를 필수 건너뜀으로 세면
        # --strict 가 어떤 입력에도 fail 을 냅니다. 리뷰 결과 자체는 리뷰어
        # 종료 코드로 finalize 가 따로 판정합니다.
        return GateResult(
            name="게이트 5 리뷰 보고",
            status="skipped",
            summary="--review-report 미지정으로 이 호출의 적용 대상이 아님",
            details=[],
            raw_data={},
            required=False,
        )

    if capsule_path is None:
        # 보고서를 명시했는데 Capsule 이 없으면 체크리스트를 대조할 정본이
        # 없습니다. 이를 "리뷰를 요청하지 않은 호출" 과 같은 N/A 로 처리하면
        # 리뷰를 요구한 호출이 조용히 검증 없이 통과합니다. 호출 오류입니다.
        raise GateToolError("--review-report 검증에는 --capsule 이 필요합니다")

    if not review_report_path.exists():
        raise GateToolError(f"리뷰 보고 파일 없음: {review_report_path}")
    if not capsule_path.exists():
        raise GateToolError(f"Capsule 파일 없음: {capsule_path}")

    capsule_text = load_capsule(capsule_path)
    checklist = parse_checklist(capsule_text)
    report = load_report(review_report_path)
    eval_res = evaluate(checklist, report)

    effective_verdict = eval_res.get("effective_verdict", "unknown")
    violations = eval_res.get("violations", [])
    ok = eval_res.get("ok", False)

    status = "pass" if ok else "fail"
    summary = f"실효 verdict '{effective_verdict}', 위반 {len(violations)}건"
    details = [f"위반: {'; '.join(violations)}"] if violations else []

    return GateResult(
        name="게이트 5 리뷰 보고",
        status=status,
        summary=summary,
        details=details,
        raw_data=eval_res,
    )


GATE6_REACT_SPA_FIXTURE = "react_spa_url"
GATE6_REACT_SPA_E2E_DIR = "tests/e2e"
GATE6_REACT_SPA_TIMEOUT_SECONDS = 180


def _react_spa_test_node_ids(repo: Path) -> list[str] | None:
    """tests/e2e 에서 react_spa_url 픽스처를 직접 쓰는 시험 노드 id 를 돌려줍니다.

    노드를 정적으로 특정할 수 없으면(파싱 실패, 파라미터화 등) None 을 돌려줍니다.
    """
    e2e_dir = repo / GATE6_REACT_SPA_E2E_DIR
    if not e2e_dir.is_dir():
        return None
    nodes: list[str] = []

    def uses_fixture(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
        args = [*fn.args.posonlyargs, *fn.args.args, *fn.args.kwonlyargs]
        return any(arg.arg == GATE6_REACT_SPA_FIXTURE for arg in args)

    def is_parametrized(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
        for deco in fn.decorator_list:
            target = deco.func if isinstance(deco, ast.Call) else deco
            if isinstance(target, ast.Attribute) and target.attr == "parametrize":
                return True
            if isinstance(target, ast.Name) and target.id == "parametrize":
                return True
        return False

    for path in sorted(e2e_dir.rglob("test*.py")):
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except (OSError, SyntaxError, UnicodeDecodeError):
            return None
        rel = path.relative_to(repo).as_posix()
        for top in tree.body:
            if isinstance(top, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if uses_fixture(top):
                    if is_parametrized(top):
                        return None
                    nodes.append(f"{rel}::{top.name}")
            elif isinstance(top, ast.ClassDef) and top.name.startswith("Test"):
                for item in top.body:
                    if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and uses_fixture(
                        item
                    ):
                        if is_parametrized(item):
                            return None
                        nodes.append(f"{rel}::{top.name}::{item.name}")
    return nodes or None


def _react_spa_junit_outcomes(xml_path: Path, nodes: list[str]) -> dict[str, str] | None:
    lookup: dict[tuple[str, str], str] = {}
    for node in nodes:
        path_part, _, rest = node.partition("::")
        module_part = path_part[:-3] if path_part.endswith(".py") else path_part
        dotted = module_part.replace("/", ".")
        parts = rest.split("::")
        if len(parts) == 1:
            classname = dotted
            name = parts[0]
        else:
            classname = f"{dotted}.{'.'.join(parts[:-1])}"
            name = parts[-1]
        lookup[(classname, name)] = node
    try:
        root = ET.parse(xml_path).getroot()  # noqa: S314  # nosec B314 - 로컬 junit XML 만 읽습니다
    except (ET.ParseError, OSError):
        return None
    suites = [root] if root.tag == "testsuite" else list(root.iter("testsuite"))
    outcomes: dict[str, str] = {}
    for suite in suites:
        for case in suite.findall("testcase"):
            node = lookup.get((case.get("classname", ""), case.get("name", "")))
            if node is None:
                continue
            if case.find("failure") is not None:
                status = "FAILED"
            elif case.find("error") is not None:
                status = "ERROR"
            elif case.find("skipped") is not None:
                status = "SKIPPED"
            else:
                status = "PASSED"
            outcomes[node] = status
    return outcomes


def _run_react_spa_nodes(repo: Path, nodes: list[str]) -> dict[str, str] | None:
    """react_spa_url 노드만 -n 0 으로 단독 실행해 junit xml 에서 노드별 결과를 돌려줍니다."""
    with tempfile.TemporaryDirectory(prefix="gate6_react_junit_") as temp_dir:
        xml_path = Path(temp_dir) / "react_spa_junit.xml"
        cmd = [
            sys.executable,
            "-m",
            "pytest",
            "-o",
            "addopts=",
            "-p",
            "no:base_url",
            "-p",
            "no:cacheprovider",
            "-n",
            "0",
            "-q",
            f"--junitxml={xml_path}",
            *nodes,
        ]
        try:
            result = run_process_tree(
                cmd,
                cwd=repo,
                timeout=GATE6_REACT_SPA_TIMEOUT_SECONDS,
                env=normalized_subprocess_env(),
            )
        except OSError:
            return None
        if result.timed_out:
            return None
        if not xml_path.is_file():
            return None
        return _react_spa_junit_outcomes(xml_path, nodes)


def _react_spa_transition_delta(detail: dict[str, Any]) -> tuple[int, int] | None:
    """건수 불일치가 passed/skipped 전환만으로 이뤄졌으면 (delta_passed, delta_skipped) 를 돌려줍니다."""
    if detail.get("status") != "fail":
        return None
    if not str(detail.get("reason", "")).startswith("건수 불일치:"):
        return None
    if detail.get("actual_exit_code") != 0:
        return None
    if "pytest" not in str(detail.get("command", "")):
        return None
    actual = detail.get("actual_counts")
    reported = detail.get("reported_counts")
    if not isinstance(actual, dict) or not isinstance(reported, dict):
        return None
    if int(actual.get("failed", 0) or 0) != 0 or int(reported.get("failed", 0) or 0) != 0:
        return None
    if int(actual.get("errors", 0) or 0) != 0 or int(reported.get("errors", 0) or 0) != 0:
        return None
    allowed_keys = {"passed", "skipped", "failed", "errors", "warning"}
    for key in set(actual) | set(reported):
        if key in allowed_keys or key in ("xfailed", "xpassed", "deselected"):
            continue
        if int(actual.get(key, 0) or 0) != int(reported.get(key, 0) or 0):
            return None
    for key in ("xfailed", "xpassed", "deselected"):
        if int(actual.get(key, 0) or 0) != int(reported.get(key, 0) or 0):
            return None
    actual_passed = int(actual.get("passed", 0) or 0)
    reported_passed = int(reported.get("passed", 0) or 0)
    actual_skipped = int(actual.get("skipped", 0) or 0)
    reported_skipped = int(reported.get("skipped", 0) or 0)
    if actual_passed + actual_skipped != reported_passed + reported_skipped:
        return None
    delta_passed = actual_passed - reported_passed
    delta_skipped = actual_skipped - reported_skipped
    if delta_passed == 0 or delta_passed != -delta_skipped:
        return None
    return delta_passed, delta_skipped


def _confirm_react_spa_transition(
    repo: Path,
    detail: dict[str, Any],
    delta: tuple[int, int],
) -> tuple[bool, str]:
    delta_passed, delta_skipped = delta
    nodes = _react_spa_test_node_ids(repo)
    if not nodes:
        return False, "react_spa_url 노드를 특정할 수 없음"
    expected_delta = abs(delta_passed)
    if len(nodes) != expected_delta:
        return (
            False,
            f"건수 차이 {expected_delta}건이 react_spa_url 노드 {len(nodes)}건과 일치하지 않음",
        )
    outcomes = _run_react_spa_nodes(repo, nodes)
    if outcomes is None:
        return False, "react_spa_url 노드 단독 실행 결과를 확인할 수 없음"
    expected_status = "PASSED" if delta_passed > 0 else "SKIPPED"
    if any(outcomes.get(node) != expected_status for node in nodes):
        return False, f"react_spa_url 노드가 모두 {expected_status} 상태가 아님"
    command = detail.get("command", "")
    direction = "skip->pass" if delta_passed > 0 else "pass->skip"
    actual = detail.get("actual_counts") or {}
    passed_after = int(actual.get("passed", 0) or 0)
    passed_before = passed_after - delta_passed
    skipped_after = int(actual.get("skipped", 0) or 0)
    skipped_before = skipped_after - delta_skipped
    note = (
        f"React E2E 건수 차이 허용: '{command}' passed {passed_before}->{passed_after}, "
        f"skipped {skipped_before}->{skipped_after}, react_spa_url 노드 {len(nodes)}건 "
        f"{direction} 확인 ({', '.join(nodes)})"
    )
    return True, note


def _apply_react_spa_transition_allowance(
    summ: dict[str, Any],
    repo: Path,
) -> list[str]:
    """게이트 6 요약에서 react_spa_url E2E 전환으로만 설명되는 건수 불일치를 허용합니다."""
    details = summ.get("verification_details")
    if not isinstance(details, list):
        return []
    notes: list[str] = []
    for detail in details:
        if not isinstance(detail, dict):
            continue
        delta = _react_spa_transition_delta(detail)
        if delta is None:
            continue
        confirmed, note = _confirm_react_spa_transition(repo, detail, delta)
        if not confirmed:
            continue
        reason = str(detail.get("reason", ""))
        violations = summ.get("violations")
        if not isinstance(violations, list) or reason not in violations:
            continue
        violations.remove(reason)
        nodes = _react_spa_test_node_ids(repo) or []
        delta_passed, delta_skipped = delta
        detail["status"] = "pass"
        detail["reason"] = note
        detail["react_spa_transition"] = {
            "allowed": True,
            "direction": "skip->pass" if delta_passed > 0 else "pass->skip",
            "nodes": nodes,
            "delta_passed": delta_passed,
            "delta_skipped": delta_skipped,
        }
        notes.append(note)
    if notes and isinstance(summ.get("violations"), list):
        summ["violations_count"] = len(summ["violations"])
        declared = str(summ.get("declared_verdict", ""))
        if not summ["violations"] and declared in ("pass", "candidate"):
            summ["effective_verdict"] = declared
            summ["exit_code"] = 0
    return notes


def run_gate6_worker_done(
    report_path: Path | str | list[Path | str] | None = None,
    capsule_path: Path | None = None,
    repo_path: Path = Path("."),
    base: str = "main",
    branch: str = "HEAD",
    allow_missing: bool = False,
    reports: list[Path | str] | None = None,
    no_reuse: bool = False,
) -> GateResult:
    """게이트 6: 워커 완료 보고(worker_done) 진실성 및 계약 검증.

    단일 보고 또는 복수 보고를 지원합니다. 복수 보고가 주어지면 changed_files 는
    합집합으로 브랜치 diff 와 대조하고, 나머지 진실성 검사(계약 필드, 검증 명령 건수,
    verdict)는 각 보고별로 개별 수행합니다. 어느 보고 하나라도 위반이면 fail 로 판정합니다.
    """
    raw_inputs: list[Path | str] = []
    if reports is not None:
        if isinstance(reports, (list, tuple)):
            raw_inputs.extend(reports)
        else:
            raw_inputs.append(reports)
    if report_path is not None:
        if isinstance(report_path, (list, tuple)):
            raw_inputs.extend(report_path)
        else:
            raw_inputs.append(report_path)

    candidate_reports: list[Path] = []
    for item in raw_inputs:
        if isinstance(item, str) and "," in item:
            for sub in item.split(","):
                if sub.strip():
                    candidate_reports.append(Path(sub.strip()))
        elif isinstance(item, (str, Path)) and str(item).strip():
            candidate_reports.append(Path(item))

    capsule_has_report_decl = False
    if capsule_path is not None and capsule_path.exists():
        capsule_text = load_capsule(capsule_path)
        reported_path_str = parse_capsule_scalar(capsule_text, "report_path")
        if reported_path_str:
            capsule_has_report_decl = True
            if not candidate_reports:
                candidate_reports.append(repo_path / reported_path_str)

    if not candidate_reports and not capsule_has_report_decl:
        return GateResult(
            name="게이트 6 worker_done 보고",
            status="skipped",
            summary="Capsule 에 report_path 미지정으로 이 호출의 적용 대상이 아님",
            details=[],
            raw_data={},
            required=False,
        )

    if not candidate_reports and capsule_has_report_decl:
        if allow_missing:
            return GateResult(
                name="게이트 6 worker_done 보고",
                status="skipped",
                summary="--allow-missing-report 명시로 보고서 검증 건너뜀",
                details=[],
                raw_data={},
                required=False,
            )
        return GateResult(
            name="게이트 6 worker_done 보고",
            status="fail",
            summary="worker_done 보고 파일 없음: (미지정)",
            details=["worker_done.json 이 없으면 Level 1 판정이 PASS 될 수 없습니다."],
            raw_data={},
            required=True,
        )

    resolved_reports: list[Path] = []
    missing_reports: list[str] = []
    for p in candidate_reports:
        resolved = p if p.is_absolute() else (repo_path / p).resolve()
        if not resolved.exists():
            missing_reports.append(str(p))
        else:
            resolved_reports.append(resolved)

    if missing_reports:
        if allow_missing:
            return GateResult(
                name="게이트 6 worker_done 보고",
                status="skipped",
                summary="--allow-missing-report 명시로 보고서 검증 건너뜀",
                details=[],
                raw_data={},
                required=False,
            )
        missing_str = ", ".join(missing_reports)
        return GateResult(
            name="게이트 6 worker_done 보고",
            status="fail",
            summary=f"worker_done 보고 파일 없음: {missing_str}",
            details=["worker_done.json 이 없으면 Level 1 판정이 PASS 될 수 없습니다."],
            raw_data={"missing_reports": missing_reports},
            required=True,
        )

    summaries: list[dict[str, Any]] = []
    all_violations: list[str] = []
    react_spa_notes: list[str] = []
    is_multi = len(resolved_reports) > 1

    with verification_reuse_disabled(no_reuse):
        for resolved in resolved_reports:
            try:
                summ = summarize_worker_report(
                    report_path=resolved,
                    capsule_path=capsule_path,
                    repo_path=repo_path,
                )
            except Exception as exc:
                return GateResult(
                    name="게이트 6 worker_done 보고",
                    status="fail",
                    summary=f"worker_done 보고서 파싱/요약 실패 ({resolved.name}): {exc}",
                    details=[str(exc)],
                    raw_data={"error": str(exc)},
                    required=True,
                )
            report_prefix = f"[{resolved.name}] " if is_multi else ""
            for note in _apply_react_spa_transition_allowance(summ, Path(repo_path)):
                react_spa_notes.append(f"{report_prefix}{note}")
            summaries.append(summ)
            for v in summ.get("violations", []):
                all_violations.append(f"{report_prefix}{v}")
            eff_verdict = summ.get("effective_verdict", "")
            if eff_verdict == "blocked":
                all_violations.append(f"{report_prefix}verdict 가 blocked 상태임")
            elif summ.get("exit_code") != 0 and not summ.get("violations"):
                all_violations.append(f"{report_prefix}보고서 요약 종료 코드가 0이 아님")

    # changed_files 실제 git diff 대조 (여러 보고인 경우 합집합으로 판정)
    union_changed_files = list(
        dict.fromkeys(
            f for summ in summaries for f in summ.get("changed_files", []) if f and str(f).strip()
        )
    )
    diff_ok, diff_reason = verify_changed_files_match(repo_path, base, branch, union_changed_files)
    if not diff_ok:
        all_violations.append(diff_reason)

    effective_verdict = summaries[0].get("effective_verdict", "")

    if all_violations:
        raw_data = {
            **summaries[0],
            "diff_match": diff_ok,
            "diff_reason": diff_reason,
            "violations": all_violations,
        }
        if is_multi:
            raw_data["reports"] = summaries
            raw_data["union_changed_files"] = union_changed_files
        return GateResult(
            name="게이트 6 worker_done 보고",
            status="fail",
            summary=f"worker_done 보고 진실성/계약 검증 실패 (위반 {len(all_violations)}건)",
            details=[*all_violations, *react_spa_notes],
            raw_data=raw_data,
            required=True,
        )

    summary_text = (
        f"worker_done 보고 {len(resolved_reports)}건 진실성 검증 통과 (합집합 파일 대조 일치)"
        if is_multi
        else f"worker_done 보고 진실성 검증 통과 (실효 verdict: {effective_verdict})"
    )
    raw_data = {
        **summaries[0],
        "diff_match": True,
    }
    if react_spa_notes:
        raw_data["react_spa_transition_notes"] = react_spa_notes
    if is_multi:
        raw_data["reports"] = summaries
        raw_data["union_changed_files"] = union_changed_files

    return GateResult(
        name="게이트 6 worker_done 보고",
        status="pass",
        summary=summary_text,
        details=react_spa_notes,
        raw_data=raw_data,
        required=True,
    )


def format_human_output(
    gates: list[GateResult],
    verdict: str,
    passed_count: int,
    skipped_count: int,
    failed_count: int,
    error_message: str = "",
) -> str:
    """사람이 읽기 좋은 정형 텍스트 블록을 생성합니다."""
    lines = [
        "=" * 60,
        "Orca Level 1 기계 검증 게이트",
        "=" * 60,
    ]
    for g in gates:
        tag = f"[{g.status.upper()}]"
        if g.status == "skipped" and not g.required:
            tag = "[N/A]"
        lines.append(f"{tag:<10} {g.name}")
        if g.summary:
            lines.append(f"           {g.summary}")
        for d in g.details:
            lines.append(f"           {d}")
    lines.append("-" * 60)
    if error_message:
        lines.append(f"도구 오류: {error_message}")
        lines.append("-" * 60)
    lines.append(
        f"최종 판정: {verdict.upper()} (통과 {passed_count} / 건너뜀 {skipped_count} / 실패 {failed_count})"
    )
    blocking = [g.name for g in gates if g.status == "skipped" and g.required]
    if blocking:
        lines.append(f"필수인데 건너뛴 게이트: {', '.join(blocking)}")
    return "\n".join(lines)


def build_json_output(
    gates: list[GateResult],
    verdict: str,
    exit_code: int,
    passed_count: int,
    skipped_count: int,
    failed_count: int,
    error_message: str = "",
) -> dict[str, Any]:
    """기계용 JSON 구조를 생성합니다."""
    # 게이트 6 은 Capsule/report 지정이 없을 때 생략되므로 인덱스 대응은
    # 뒤 게이트의 키를 한 칸씩 밀어 버립니다. 게이트 이름으로 키를 찾아
    # 기존 키 대응을 고정하고, 새 게이트(게이트 7)는 끝에만 추가합니다.
    gate_key_by_name = {
        "게이트 1 변경 파일": "gate1_changed_files",
        "게이트 2 범위 검증": "gate2_scope",
        "게이트 3 테스트": "gate3_tests",
        "게이트 4 규칙 검증": "gate4_rules",
        "게이트 4b 린터": "gate4b_lint",
        "게이트 5 리뷰 보고": "gate5_review_report",
        "게이트 6 worker_done 보고": "gate6_worker_done",
        "게이트 7 gitignore 검증": "gate7_gitignored",
        "게이트 8 커밋 메시지": "gate8_commit_message",
        "게이트 9 금지 lockfile 검증": "gate9_forbidden_lockfiles",
        "게이트 10 명령 실재성": "gate10_command_reality",
        "게이트 11 실패→통과 증명": "gate11_fail_pass",
        GATE12_GATE_NAME: "gate12_rework_round_cap",
        GATE13_GATE_NAME: "gate13_hook_recheck",
        GATE14_GATE_NAME: "gate14_astra_review",
    }
    gates_dict: dict[str, Any] = {}
    fallback_idx = 0
    for i, g in enumerate(gates):
        key = gate_key_by_name.get(g.name)
        if key is None:
            key = f"gate_{i + 1}"
            while key in gates_dict:
                fallback_idx += 1
                key = f"gate_extra_{fallback_idx}"
        gates_dict[key] = {
            **g.raw_data,
            "name": g.name,
            "status": g.status,
            "required": g.required,
            "summary": g.summary,
            "details": g.details,
        }

    return {
        "verdict": verdict,
        "exit_code": exit_code,
        "summary": {
            "total": len(gates),
            "passed": passed_count,
            "skipped": skipped_count,
            "failed": failed_count,
            "blocking_skipped": [g.name for g in gates if g.status == "skipped" and g.required],
        },
        "gates": gates_dict,
        "error": error_message or None,
    }


def resolve_level1_evidence_path(repo: Path) -> Path:
    """Level 1 strict 증거 파일의 주 저장소 공통 경로를 해소합니다.

    premerge_full_suite_gate 와 같은 규칙입니다. git rev-parse --git-common-dir 을
    기준으로 .cache/ 를 찾으므로 워크트리에서 기록한 증거를 주 저장소의 병합 훅이
    그대로 읽습니다.
    """
    code, stdout, _stderr, timed_out = run_command_safe(
        ["git", "rev-parse", "--git-common-dir"], repo, DEFAULT_GIT_TIMEOUT
    )
    if not timed_out and code == 0 and stdout.strip():
        common_dir = Path(stdout.strip())
        common_dir = (
            common_dir.resolve() if common_dir.is_absolute() else (repo / common_dir).resolve()
        )
        if common_dir.name == ".git":
            return common_dir.parent / DEFAULT_LEVEL1_EVIDENCE_PATH
        return common_dir / DEFAULT_LEVEL1_EVIDENCE_PATH

    return (repo / DEFAULT_LEVEL1_EVIDENCE_PATH).resolve()


def resolve_level1_commit_evidence_path(repo: Path, commit_sha: str) -> Path:
    """커밋별 Level 1 strict 증거 파일 경로를 기존 단일 증거 옆 디렉터리에서 풉니다."""
    return (
        resolve_level1_evidence_path(repo).parent
        / LEVEL1_COMMIT_EVIDENCE_DIRNAME
        / f"{commit_sha}.json"
    )


def get_git_commit_sha(repo: Path, branch: str) -> str:
    """검증 대상 ref 의 전체 커밋 SHA 를 조회합니다."""
    code, stdout, stderr, timed_out = run_command_safe(
        ["git", "rev-parse", "--verify", f"{branch}^{{commit}}"], repo, DEFAULT_GIT_TIMEOUT
    )
    if timed_out:
        raise GateToolError(f"git rev-parse {branch} 타임아웃 ({DEFAULT_GIT_TIMEOUT}초)")
    if code != 0 or not stdout.strip():
        raise GateToolError(f"검증 대상 커밋({branch})을 확인할 수 없습니다: {stderr.strip()}")
    return stdout.strip()


def resolve_gate11_ledger_path(repo: Path) -> Path:
    """게이트 11 판정 원장 경로를 증거 파일과 같은 .cache 디렉터리에서 풉니다."""
    return resolve_level1_evidence_path(repo).with_name(GATE11_LEDGER_FILENAME)


def append_gate11_verdict(
    *,
    repo: Path,
    branch: str,
    commit: str,
    base: str,
    capsule: Path | None,
    gate11: GateResult | None,
) -> tuple[bool, str]:
    """게이트 11 판정을 원장 파일에 한 줄 덧붙입니다.

    strict pass 판정의 부산물이므로 실패해도 판정·증거 기록 결과를 바꾸지 않습니다.
    게이트 11 이 돌지 않았으면(capsule 없음 등) verdict 를 not_run 으로 남깁니다.
    """
    raw = gate11.raw_data if gate11 is not None else {}
    base_counts = raw.get("base_counts") or {}
    entry = {
        "schema": GATE11_LEDGER_SCHEMA,
        "recorded_at": datetime.datetime.now(UTC_TZ).isoformat(),
        "branch": branch,
        "commit": commit,
        "base": base,
        "capsule": str(capsule) if capsule is not None else None,
        "tdd": raw.get("tdd", GATE11_TDD_UNSPECIFIED),
        "verdict": raw.get("verdict", "not_run") if gate11 is not None else "not_run",
        "base_failed": base_counts.get("failed"),
        "base_errors": base_counts.get("errors"),
        "target_files": len(raw.get("target_files") or []),
        "status": gate11.status if gate11 is not None else "not_run",
    }
    target_path = resolve_gate11_ledger_path(repo)
    try:
        target_path.parent.mkdir(parents=True, exist_ok=True)
        with target_path.open("a", encoding="utf-8") as fp:
            fp.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except OSError as exc:
        return False, f"[gate11-ledger] 원장 기록 실패 ({target_path}): {exc}"
    return True, f"[gate11-ledger] 판정 원장 기록 완료: {target_path}"


def record_strict_evidence(
    *,
    repo: Path,
    branch: str,
    base: str,
    capsule: Path | None,
    gate11: GateResult | None = None,
    gate14: GateResult | None = None,
) -> tuple[int, str]:
    """--strict 판정 pass 의 증거를 주 저장소 공통 .cache/ 에 기록합니다.

    verdict 판정이 끝난 뒤 pass 일 때만 호출합니다. fail 판정에서는 호출하지 않으므로
    기존 증거를 덮어쓰지 않습니다. 증거 기록이 성공하면 게이트 11 판정 원장도 덧붙입니다.
    """
    try:
        commit_sha = get_git_commit_sha(repo, branch)
    except GateToolError as exc:
        return 2, f"[level1-evidence] {exc}"

    target_path = resolve_level1_evidence_path(repo)
    commit_path = resolve_level1_commit_evidence_path(repo, commit_sha)
    evidence_data = {
        "schema": LEVEL1_STRICT_EVIDENCE_SCHEMA,
        "commit": commit_sha,
        "branch": branch,
        "base": base,
        "capsule": str(capsule) if capsule is not None else None,
        "tests_modifiable": (
            get_capsule_tests_modifiable(capsule, repo) if capsule is not None else []
        ),
        "strict": True,
        "verdict": "pass",
        "recorded_at": datetime.datetime.now(UTC_TZ).isoformat(),
    }
    if gate14 is not None:
        evidence_data["astra_review"] = {
            "status": gate14.status,
            "required": gate14.required,
            "summary": gate14.summary,
            "details": gate14.details,
            "raw_data": gate14.raw_data,
        }
        waiver = gate14.raw_data.get("waiver")
        if waiver:
            evidence_data["astra_waiver"] = waiver
    payload = json.dumps(evidence_data, indent=2, ensure_ascii=False) + "\n"

    try:
        commit_path.parent.mkdir(parents=True, exist_ok=True)
        commit_path.write_text(payload, encoding="utf-8")
        target_path.parent.mkdir(parents=True, exist_ok=True)
        target_path.write_text(payload, encoding="utf-8")
    except OSError as exc:
        return 2, f"[level1-evidence] 증거 파일 작성 실패 ({target_path}): {exc}"

    ledger_ok, ledger_note = append_gate11_verdict(
        repo=repo,
        branch=branch,
        commit=commit_sha,
        base=base,
        capsule=capsule,
        gate11=gate11,
    )
    note = (
        f"[level1-evidence] Level 1 strict 통과 증거 기록 완료\n"
        f"  commit: {commit_sha[:8]}\n"
        f"  file: {target_path}\n"
        f"  commit_file: {commit_path}"
    )
    if not ledger_ok:
        # 원장은 추이 관측용 부산물이므로 실패를 경고로만 남깁니다.
        note = f"{note}\n  {ledger_note}"
    return 0, note


PRECOMMIT_CONFIG_RELPATH = ".pre-commit-config.yaml"
PRECOMMIT_GLOBAL_EXCLUDE_RE = re.compile(r"^(data/|chroma_db/|ml_registry/|migrations/|\.venv/)")
PRECOMMIT_TAIL_LOG_RE = re.compile(r"^benchmarks/free_workers/.*\.tail\.log$")


def _precommit_find_tool(name: str) -> str | None:
    return shutil.which(name)


def _precommit_ruff_command(repo: Path) -> list[str] | None:
    for candidate in (
        repo / ".venv" / "bin" / "ruff",
        repo / ".venv" / "Scripts" / "ruff.exe",
    ):
        if candidate.is_file():
            return [str(candidate)]
    direct = _precommit_find_tool("ruff")
    if direct:
        return [direct]
    uv = _precommit_find_tool("uv")
    if uv:
        return [uv, "run", "--offline", "--no-sync", "ruff"]
    return None


def _precommit_git_has_path(repo: Path, ref: str, relpath: str, timeout: int) -> bool:
    code, _, _, timed_out = run_command_safe(
        ["git", "cat-file", "-e", f"{ref}:{relpath}"], repo, timeout
    )
    if timed_out:
        raise GateToolError(f"git cat-file 타임아웃 ({timeout}초)")
    return code == 0


def _precommit_read_blob_bytes(repo: Path, ref: str, relpath: str, timeout: int) -> bytes | None:
    try:
        proc = subprocess.run(  # nosec B603 B607 - 고정 인자로 git 만 실행합니다
            ["git", "show", f"{ref}:{relpath}"],
            cwd=str(repo),
            capture_output=True,
            timeout=timeout,
            check=False,
            env=normalized_subprocess_env(),
        )
    except subprocess.TimeoutExpired as exc:
        raise GateToolError(f"git show {relpath} 타임아웃 ({timeout}초)") from exc
    except OSError as exc:
        raise GateToolError(f"git show {relpath} 실행 실패: {exc}") from exc
    if proc.returncode != 0:
        return None
    return proc.stdout


def _precommit_decode_text(data: bytes) -> str | None:
    if b"\x00" in data:
        return None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


def _precommit_find_merge_conflict_line(content: str) -> int | None:
    start_line: int | None = None
    saw_separator = False
    for lineno, line in enumerate(content.splitlines(), 1):
        if line.startswith("<<<<<<< "):
            start_line = lineno
            saw_separator = False
        elif start_line is not None and not saw_separator and line == "=======":
            saw_separator = True
        elif start_line is not None and saw_separator and line.startswith(">>>>>>> "):
            return start_line
    return None


def _precommit_eof_violation(content: str) -> bool:
    if not content:
        return False
    if content.endswith("\r\n"):
        before_last_newline = content[:-2]
        return before_last_newline.endswith(("\n", "\r"))
    if content.endswith("\n"):
        return content.endswith("\n\n")
    return True


def _precommit_failure(check: str, file: str, reason: str) -> dict[str, str]:
    return {"check": check, "file": file, "reason": reason}


def _precommit_gitleaks_config(repo: Path, base: str, branch: str, timeout: int) -> str | None:
    for ref in (base, branch):
        raw = _precommit_read_blob_bytes(repo, ref, ".gitleaks.toml", timeout)
        if raw is not None:
            return raw.decode("utf-8", errors="replace")
    return None


def _precommit_merge_guard_line(
    repo: Path, commit: str, rel_file: str, start_line: int | None, timeout: int
) -> str | None:
    if start_line is None or start_line < 1:
        return None
    raw = _precommit_read_blob_bytes(repo, commit, rel_file, timeout)
    if raw is None:
        return None
    try:
        lines = raw.decode("utf-8").splitlines()
    except UnicodeDecodeError:
        return None
    if start_line > len(lines):
        return None
    return lines[start_line - 1]


def _precommit_finding_from_base(
    repo: Path,
    base: str,
    commit: str,
    rel_file: str,
    start_line: int | None,
    timeout: int,
) -> bool:
    """병합 커밋 finding 이 기준 브랜치(main)에 이미 있던 내용인지 판정합니다."""
    offending_line = _precommit_merge_guard_line(repo, commit, rel_file, start_line, timeout)
    if offending_line is None:
        return False
    base_raw = _precommit_read_blob_bytes(repo, base, rel_file, timeout)
    if base_raw is None:
        return False
    try:
        base_lines = base_raw.decode("utf-8").splitlines()
    except UnicodeDecodeError:
        return False
    return offending_line in base_lines


def _precommit_commit_is_merge(repo: Path, commit: str, timeout: int) -> bool:
    code, stdout, _, timed_out = run_command_safe(
        ["git", "rev-list", "--parents", "-n", "1", commit], repo, timeout
    )
    if timed_out or code != 0:
        return False
    return len(stdout.split()) > 2


def run_gate13_precommit_recheck(
    repo: Path,
    base: str,
    branch: str,
    changed_files: list[str],
    timeout: int = GATE13_TIMEOUT_SECONDS,
) -> GateResult:
    """게이트 13: pre-commit 단계의 읽기 전용 검사를 브랜치 변경 전체에 다시 돌립니다.

    워커가 --no-verify 로 커밋 훅을 건너뛰어도 병합 전에 같은 검사를 다시
    실행해 main 에 들어가지 않게 합니다. 작업 트리와 HEAD 는 바꾸지 않으며,
    비밀값 검사는 마지막 파일 내용이 아니라 브랜치의 모든 커밋을 봅니다.
    """
    base_has_config = _precommit_git_has_path(repo, base, PRECOMMIT_CONFIG_RELPATH, timeout)
    branch_has_config = _precommit_git_has_path(repo, branch, PRECOMMIT_CONFIG_RELPATH, timeout)
    if not base_has_config and not branch_has_config:
        return GateResult(
            name=GATE13_GATE_NAME,
            status="skipped",
            summary="pre-commit 설정 파일이 없어 훅 재검사 대상이 아님",
            details=[],
            raw_data={
                "skipped_checks": {"pre-commit": "설정 파일 없음"},
                "failures": [],
            },
            required=False,
        )

    if base_has_config and not branch_has_config:
        failure = _precommit_failure(
            "pre-commit-config",
            PRECOMMIT_CONFIG_RELPATH,
            "기준 브랜치에 있던 pre-commit 설정 파일이 브랜치에서 삭제됨",
        )
        return GateResult(
            name=GATE13_GATE_NAME,
            status="fail",
            summary="훅 우회 재검사 실패 1건 (pre-commit-config)",
            details=[f"{failure['check']}: {failure['file']} - {failure['reason']}"],
            raw_data={"failures": [failure], "skipped_checks": {}},
            required=True,
        )

    failures: list[dict[str, str]] = []
    skipped: dict[str, str] = {}
    skipped_binary_files: list[str] = []
    targets = [p for p in changed_files if p]
    common_targets = [p for p in targets if not PRECOMMIT_GLOBAL_EXCLUDE_RE.match(p)]

    blob_bytes: dict[str, bytes] = {}
    text_contents: dict[str, str] = {}
    for rel in common_targets:
        raw = _precommit_read_blob_bytes(repo, branch, rel, timeout)
        if raw is None:
            failures.append(
                _precommit_failure("파일 읽기", rel, "브랜치에서 파일 내용을 읽을 수 없음")
            )
            continue
        blob_bytes[rel] = raw
        decoded = _precommit_decode_text(raw)
        if decoded is None:
            skipped_binary_files.append(rel)
            skipped[f"binary:{rel}"] = "이진 파일이라 텍스트 검사에서 제외"
            continue
        text_contents[rel] = decoded

    yaml_targets = [
        p for p in common_targets if p.lower().endswith((".yaml", ".yml")) and p in text_contents
    ]
    toml_targets = [p for p in common_targets if p.lower().endswith(".toml") and p in text_contents]
    py_targets = [
        p for p in common_targets if p.lower().endswith((".py", ".pyi")) and p in text_contents
    ]

    if yaml_targets:
        try:
            import yaml
        except ModuleNotFoundError:
            failures.append(
                _precommit_failure(
                    "check-yaml", ", ".join(yaml_targets), "실행할 수 없음 (PyYAML 없음)"
                )
            )
        else:
            for rel in yaml_targets:
                try:
                    yaml.safe_load(text_contents[rel])
                except Exception as exc:
                    problem = str(getattr(exc, "problem", "") or exc)[:160]
                    mark = getattr(exc, "problem_mark", None)
                    location = ""
                    if mark is not None:
                        location = f" (line {mark.line + 1}, col {mark.column + 1})"
                    failures.append(
                        _precommit_failure(
                            "check-yaml", rel, f"YAML 파싱 실패: {problem}{location}"
                        )
                    )
    else:
        skipped["check-yaml"] = "YAML 변경 없음"

    if toml_targets:
        try:
            import tomllib as toml_parser
        except ModuleNotFoundError:
            try:
                import tomli as toml_parser
            except ModuleNotFoundError:
                toml_parser = None
        if toml_parser is None:
            failures.append(
                _precommit_failure(
                    "check-toml",
                    ", ".join(toml_targets),
                    "실행할 수 없음 (TOML 파서 없음)",
                )
            )
        else:
            for rel in toml_targets:
                try:
                    toml_parser.loads(text_contents[rel])
                except Exception as exc:
                    failures.append(
                        _precommit_failure("check-toml", rel, f"TOML 파싱 실패: {str(exc)[:160]}")
                    )
    else:
        skipped["check-toml"] = "TOML 변경 없음"

    for rel, content in text_contents.items():
        conflict_line = _precommit_find_merge_conflict_line(content)
        if conflict_line is not None:
            failures.append(
                _precommit_failure(
                    "check-merge-conflict", rel, f"{conflict_line}행에 병합 표식이 남아 있음"
                )
            )
        if PRECOMMIT_TAIL_LOG_RE.match(rel):
            continue
        for lineno, line in enumerate(content.splitlines(), 1):
            if line.endswith((" ", "\t")):
                failures.append(
                    _precommit_failure("trailing-whitespace", rel, f"{lineno}행 끝에 공백이 있음")
                )
                break
        if _precommit_eof_violation(content):
            failures.append(
                _precommit_failure("end-of-file-fixer", rel, "파일 끝 개행이 정확히 한 줄이 아님")
            )

    with tempfile.TemporaryDirectory(prefix="orca-precommit-") as tmp_dir:
        tmp_root = Path(tmp_dir)
        materialized: list[str] = []
        if not py_targets:
            skipped["ruff-format"] = "파이썬 변경 없음"
        else:
            ruff_cmd = _precommit_ruff_command(repo)
            if ruff_cmd is None:
                failures.append(
                    _precommit_failure(
                        "ruff-format",
                        ", ".join(py_targets),
                        "실행할 수 없음 (ruff/uv 를 찾지 못함)",
                    )
                )
            else:
                for rel in py_targets:
                    dest = tmp_root / rel
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    dest.write_bytes(blob_bytes[rel])
                    materialized.append(rel)
                argv = [*ruff_cmd, "format", "--check", "--force-exclude", "--no-cache"]
                pyproject = repo / "pyproject.toml"
                if pyproject.is_file():
                    argv += ["--config", str(pyproject)]
                argv += materialized
                code, stdout, stderr, timed_out = run_command_safe(argv, tmp_root, timeout)
                if timed_out:
                    failures.append(
                        _precommit_failure(
                            "ruff-format",
                            ", ".join(materialized),
                            f"제한 시간 초과 ({timeout}초)",
                        )
                    )
                elif code != 0:
                    raw_lines = [
                        ln.strip() for ln in f"{stdout}\n{stderr}".splitlines() if ln.strip()
                    ]
                    reason_lines = [
                        ln.replace(str(tmp_root), "").lstrip("/\\")[:200] for ln in raw_lines[:5]
                    ]
                    reason = "; ".join(reason_lines) or f"종료 코드 {code}"
                    failures.append(
                        _precommit_failure("ruff-format", ", ".join(materialized), reason)
                    )

        gitleaks = _precommit_find_tool("gitleaks")
        if gitleaks is None:
            failures.append(
                _precommit_failure(
                    "gitleaks",
                    "(브랜치 커밋)",
                    "실행할 수 없음 (gitleaks 바이너리를 찾지 못함)",
                )
            )
        else:
            report_path = tmp_root / "gitleaks-report.json"
            argv = [
                gitleaks,
                "git",
                "--no-banner",
                "--redact",
                "--report-format",
                "json",
                "--report-path",
                str(report_path),
                "--log-opts",
                f"{base}..{branch} -m",
            ]
            gitleaks_config = _precommit_gitleaks_config(repo, base, branch, timeout)
            if gitleaks_config is not None:
                config_path = tmp_root / ".gitleaks.toml"
                config_path.write_text(gitleaks_config, encoding="utf-8")
                argv += ["--config", str(config_path)]
            argv.append(str(repo))
            code, _, _, timed_out = run_command_safe(argv, repo, timeout)
            if timed_out:
                failures.append(
                    _precommit_failure("gitleaks", "(브랜치 커밋)", f"제한 시간 초과 ({timeout}초)")
                )
            elif code == 0:
                pass
            elif code == 1:
                findings: list[dict[str, str]] = []
                if report_path.is_file():
                    try:
                        report_data = json.loads(report_path.read_text(encoding="utf-8"))
                    except (OSError, ValueError):
                        report_data = None
                    if isinstance(report_data, list):
                        seen: set[tuple[str, str]] = set()
                        for item in report_data:
                            if not isinstance(item, dict):
                                continue
                            rule = str(
                                item.get("RuleID")
                                or item.get("RuleId")
                                or item.get("rule_id")
                                or "unknown-rule"
                            )
                            rel_file = str(item.get("File") or item.get("file") or "(알 수 없음)")
                            commit = str(item.get("Commit") or item.get("commit") or "")
                            start_line_raw = item.get("StartLine") or item.get("startLine")
                            start_line = (
                                int(start_line_raw)
                                if isinstance(start_line_raw, (int, str))
                                and str(start_line_raw).isdigit()
                                else None
                            )
                            if (
                                commit
                                and _precommit_commit_is_merge(repo, commit, timeout)
                                and _precommit_finding_from_base(
                                    repo,
                                    base,
                                    commit,
                                    rel_file,
                                    start_line,
                                    timeout,
                                )
                            ):
                                continue
                            key = (rule, rel_file)
                            if key in seen:
                                continue
                            seen.add(key)
                            findings.append(
                                _precommit_failure(
                                    "gitleaks",
                                    rel_file,
                                    f"비밀값 규칙 {rule} 탐지",
                                )
                            )
                if findings:
                    failures.extend(findings)
                else:
                    failures.append(
                        _precommit_failure(
                            "gitleaks",
                            "(브랜치 커밋)",
                            "비밀값 탐지 (종료 코드 1)",
                        )
                    )
            else:
                failures.append(
                    _precommit_failure(
                        "gitleaks",
                        "(브랜치 커밋)",
                        f"실행 실패 (종료 코드 {code})",
                    )
                )

    details = [f"{item['check']}: {item['file']} - {item['reason']}" for item in failures]
    if failures:
        failed_checks = ", ".join(sorted({item["check"] for item in failures}))
        return GateResult(
            name=GATE13_GATE_NAME,
            status="fail",
            summary=f"훅 우회 재검사 실패 {len(failures)}건 ({failed_checks})",
            details=details,
            raw_data={
                "failures": failures,
                "targets": common_targets,
                "skipped_checks": skipped,
                "skipped_files": skipped_binary_files,
            },
            required=True,
        )

    skipped_notes = [f"건너뜀: {name} ({reason})" for name, reason in skipped.items()]
    return GateResult(
        name=GATE13_GATE_NAME,
        status="pass",
        summary=(
            f"pre-commit 읽기 전용 검사 통과 (대상 {len(common_targets)}개, "
            f"건너뜀 {len(skipped)}개)"
        ),
        details=skipped_notes,
        raw_data={
            "failures": [],
            "targets": common_targets,
            "skipped_checks": skipped,
            "skipped_files": skipped_binary_files,
        },
        required=True,
    )


def run_gate14_astra_review(
    repo: Path,
    base: str,
    branch: str,
    changed_files: list[str],
    rename_sources: list[str] | None = None,
    waiver: str | None = None,
) -> GateResult:
    """게이트 14: DB·ML·인증 대상 경로 변경에 Astra 승인 판정을 요구합니다."""
    try:
        try:
            from scripts.orchestration import astra_gate_check
        except ModuleNotFoundError:
            _repo_root = Path(__file__).resolve().parent.parent
            if str(_repo_root) not in sys.path:
                sys.path.insert(0, str(_repo_root))
            from scripts.orchestration import astra_gate_check
        outcome = astra_gate_check.evaluate_astra_merge_gate(
            repo=repo,
            base=base,
            branch=branch,
            changed_files=changed_files,
            rename_sources=rename_sources,
            waiver=waiver,
        )
    except Exception as exc:
        return GateResult(
            name=GATE14_GATE_NAME,
            status="fail",
            summary="Astra 리뷰 게이트 도구 오류로 병합할 수 없음",
            details=[
                f"사유: {exc}",
                "다음 명령: uv run python scripts/orchestration/astra_run.py gate",
            ],
            raw_data={
                "reason": str(exc),
                "targets": [],
                "matched_files": [],
                "next_command": "uv run python scripts/orchestration/astra_run.py gate",
            },
            required=True,
        )
    return GateResult(
        name=GATE14_GATE_NAME,
        status=str(outcome.get("status", "fail")),
        summary=str(outcome.get("summary", "")),
        details=[str(item) for item in outcome.get("details", [])],
        raw_data=dict(outcome.get("raw_data", {})),
        required=bool(outcome.get("required", True)),
    )


def parse_arguments(argv: list[str] | None = None) -> argparse.Namespace:
    """CLI 인자를 파싱합니다."""
    parser = argparse.ArgumentParser(
        description="Orca Level 1 기계 검증 단일 게이트",
    )
    parser.add_argument("--base", default="main", help="비교 기준 git ref (기본: main)")
    parser.add_argument("--branch", default="HEAD", help="검증 대상 git ref (기본: HEAD)")
    parser.add_argument("--repo", default=".", help="저장소 루트 경로 (기본: 현재 디렉터리)")
    parser.add_argument(
        "--tests",
        action="append",
        default=[],
        help="실행할 pytest 인자 문자열 (반복 지정 가능)",
    )
    parser.add_argument(
        "--verify",
        action="append",
        default=[],
        help="실행할 검증 명령 문자열 (허용 목록: pytest, npm. 반복 지정 가능)",
    )
    parser.add_argument("--capsule", default=None, help="Task Capsule 파일 경로")
    parser.add_argument("--review-report", default=None, help="리뷰 보고서 JSON 파일 경로")
    parser.add_argument(
        "--report",
        action="append",
        default=[],
        help="worker_done 보고서 JSON 파일 경로 (반복 지정 가능, 쉼표 구분 가능)",
    )
    parser.add_argument(
        "--reports",
        action="append",
        default=[],
        help="worker_done 보고서 JSON 파일 경로 (반복 지정 가능, 쉼표 구분 가능)",
    )
    parser.add_argument(
        "--allow-missing-report",
        action="store_true",
        help="worker_done 보고서 부재 허용 (기본값: 차단)",
    )
    parser.add_argument(
        "--allow-rework-round-exceed",
        action="store_true",
        help=(
            "같은 원 Task 의 리뷰 회차 상한 초과를 의식적으로 승인"
            " (게이트 12, 기본값: 상한 초과 차단)"
        ),
    )
    parser.add_argument(
        "--astra-waiver",
        default=None,
        help=(
            "게이트 14 Astra 리뷰를 우회할 사유 (사용자 승인을 받은 경우에만 사용하며 "
            "사유는 결과와 통과 증거에 기록)"
        ),
    )
    parser.add_argument(
        "--max-chars",
        type=int,
        default=DEFAULT_MAX_CHARS,
        help="사람 출력 최대 문자 수 상한 (기본: 2000)",
    )
    parser.add_argument("--json", action="store_true", help="결과를 JSON 으로 출력")
    parser.add_argument(
        "--strict",
        action="store_true",
        help="건너뛴 게이트를 실패로 간주 (병합 판정용)",
    )
    parser.add_argument(
        "--record-evidence",
        action="store_true",
        help=(
            "--strict 판정이 pass 일 때만 주 저장소 공통 "
            f"{DEFAULT_LEVEL1_EVIDENCE_PATH} 에 통과 증거를 기록 (--strict 필수)"
        ),
    )
    parser.add_argument(
        "--no-reuse",
        action="store_true",
        help="같은 tree 의 검증 실행 기록이 있어도 재사용하지 않고 다시 실행합니다.",
    )
    return parser.parse_args(argv)


def run_level1_gate(
    base: str = "main",
    branch: str = "HEAD",
    repo: str | Path = ".",
    tests: list[str] | None = None,
    verify: list[str] | None = None,
    capsule: str | Path | None = None,
    review_report: str | Path | None = None,
    report: str | Path | list[str | Path] | None = None,
    allow_missing_report: bool = False,
    allow_rework_round_exceed: bool = False,
    astra_waiver: str | None = None,
    max_chars: int = DEFAULT_MAX_CHARS,
    as_json: bool = False,
    strict: bool = False,
    record_evidence: bool = False,
    reports: list[str | Path] | None = None,
    no_reuse: bool = False,
) -> tuple[int, str]:
    """Level 1 게이트 전체를 실행하고 (exit_code, output_text) 를 반환합니다.

    strict 를 켜면 건너뛴 게이트가 하나라도 있을 때 fail 로 판정합니다.
    record_evidence 는 strict 판정이 pass 일 때만 통과 증거를 기록합니다.
    """
    # 증거는 병합 판정의 산출물입니다. --strict 없는 진단 호출이 증거를 남기면
    # 병합 훅이 검증되지 않은 판정을 통과 증거로 오인합니다.
    if record_evidence and not strict:
        error_msg = (
            "[level1-evidence] --record-evidence 는 --strict 와 함께일 때만 유효합니다. "
            "병합 판정이 아닌 호출은 통과 증거를 남길 수 없습니다."
        )
        if as_json:
            data = build_json_output([], "error", 2, 0, 0, 0, error_message=error_msg)
            return 2, dump_strict_json(data, indent=2)
        out = format_human_output([], "error", 0, 0, 0, error_message=error_msg)
        return 2, truncate(out, max_chars)

    if tests is None:
        tests = []
    if verify is None:
        verify = []
    repo_path = Path(repo).resolve()
    capsule_path = Path(capsule).resolve() if capsule else None
    review_report_path = Path(review_report).resolve() if review_report else None

    raw_reports: list[str | Path] = []
    if reports is not None:
        if isinstance(reports, (list, tuple)):
            raw_reports.extend(reports)
        else:
            raw_reports.append(reports)
    if report is not None:
        if isinstance(report, (list, tuple)):
            raw_reports.extend(report)
        else:
            raw_reports.append(report)

    resolved_report_paths: list[Path] = []
    for r in raw_reports:
        if isinstance(r, str) and "," in r:
            for sub in r.split(","):
                if sub.strip():
                    resolved_report_paths.append(Path(sub.strip()).resolve())
        elif r and str(r).strip():
            resolved_report_paths.append(Path(r).resolve())

    if not repo_path.exists() or not repo_path.is_dir():
        error_msg = f"저장소 경로가 존재하지 않거나 디렉터리가 아님: {repo_path}"
        if as_json:
            data = build_json_output([], "error", 2, 0, 0, 0, error_message=error_msg)
            return 2, dump_strict_json(data, indent=2)
        out = format_human_output([], "error", 0, 0, 0, error_message=error_msg)
        return 2, truncate(out, max_chars)

    gates: list[GateResult] = []
    try:
        # 게이트 1: 변경 파일
        g1 = run_gate1_changed_files(repo_path, base, branch)
        gates.append(g1)
        changed_files = g1.raw_data.get("changed_files", [])

        # 게이트 2: 범위
        g2 = run_gate2_scope(changed_files, capsule_path)
        gates.append(g2)

        # 게이트 3: 검증 명령
        # 호출자가 명시한 것이 없으면 Capsule 의 verification_commands 를 정본으로
        # 씁니다. 코디네이터가 지정한 검증을 실제로 실행하는 경로가 여기 하나뿐이라
        # 중간에서 pytest 만 뽑아내면 나머지는 선언만 남고 실행되지 않습니다.
        commands = list(verify)
        if not commands and not tests and capsule_path is not None and capsule_path.exists():
            commands = parse_capsule_list(load_capsule(capsule_path), "verification_commands")
        # rename 원본까지 넣어야 코드 파일을 문서 확장자로 옮긴 변경이 면제되지 않습니다.
        rename_sources = g1.raw_data.get("rename_sources", [])
        g3 = run_gate3_tests(
            tests,
            repo_path,
            commands=commands,
            capabilities=required_capabilities(list(changed_files) + list(rename_sources)),
            no_reuse=no_reuse,
        )
        gates.append(g3)

        # 게이트 4: 규칙
        g4 = run_gate4_rules(repo_path)
        gates.append(g4)

        # 게이트 4b: 린터 (저장소 전체)
        g4b = run_gate4b_lint(repo_path)
        gates.append(g4b)

        # 게이트 5: 리뷰 보고
        g5 = run_gate5_review_report(review_report_path, capsule_path)
        gates.append(g5)

        # 게이트 6: worker_done 보고 (진실성 검증)
        if capsule_path is not None or resolved_report_paths or allow_missing_report:
            g6 = run_gate6_worker_done(
                report_path=resolved_report_paths
                if len(resolved_report_paths) > 1
                else (resolved_report_paths[0] if resolved_report_paths else None),
                capsule_path=capsule_path,
                repo_path=repo_path,
                base=base,
                branch=branch,
                allow_missing=allow_missing_report,
                reports=resolved_report_paths if len(resolved_report_paths) > 1 else None,
                no_reuse=no_reuse,
            )
            gates.append(g6)

        # 게이트 7: gitignore 무시 대상 커밋 검증. 기존 게이트 번호를 밀지
        # 않기 위해 끝에만 추가합니다. 중간에 끼우면 gate_keys 대응이 밀려
        # 뒤 게이트가 잘못된 키로 보고됩니다. 입력은 게이트 1 의 변경 목록
        # 뿐이며 작업 트리 미커밋/미추적 파일은 보지 않습니다. 삭제된 경로는
        # 무시 대상의 추적 해제이므로 검사에서 뺍니다.
        deleted_files = set(get_git_deleted_files(repo_path, base, branch))
        g7 = run_gate7_gitignored(repo_path, [p for p in changed_files if p not in deleted_files])
        gates.append(g7)

        # 게이트 8: 커밋 메시지 규약 검증
        g8 = run_gate8_commit_message(repo_path, base, branch, capsule_path=capsule_path)
        gates.append(g8)

        # 게이트 9: 커밋 여부와 무관한 작업 트리의 금지 산출물 검증.
        # Level 1 병합 판정은 Capsule을 받는 호출이므로 해당 경로에서 적용한다.
        # Capsule 없는 기존 진단 호출의 게이트 집계 호환성은 유지한다.
        if capsule_path is not None:
            g9 = run_gate9_forbidden_lockfiles(repo_path)
            gates.append(g9)

            # 게이트 10: 변경 파일이 쓰는 명령 옵션과 스크립트 경로의 실재성.
            # 게이트 9 와 같은 이유로 Capsule 을 받는 병합 판정 호출에서만 돕니다.
            g10 = run_gate10_command_reality(repo_path, changed_files)
            gates.append(g10)

            # 게이트 11: 새 시험이 기준 코드의 결함을 실제로 잡는지 차단 모드로
            # 확인합니다. proven 이 아니면 required=True 인 fail 이므로
            # --strict 병합 판정과 통과 증거 기록을 막습니다.
            g11 = run_gate11_fail_pass(repo_path, base, branch, capsule_path=capsule_path)
            gates.append(g11)

            # 게이트 12: 같은 원 Task 의 리뷰 반복 상한. 반려를 되푸리하면
            # 회차만 늘고 판단 기준은 바뀌지 않으므로, 상한을 넘으면 접근
            # 재검토를 요구합니다. 기존 게이트 번호를 밀지 않기 위해 끝에
            # 추가하고, Capsule 이 있을 때만 돕니다.
            g12 = run_gate12_rework_round_cap(capsule_path, allow_exceed=allow_rework_round_exceed)
            gates.append(g12)

            # 게이트 13: pre-commit 훅을 건너뛴 커밋(--no-verify 등)도 병합 전에
            # 같은 읽기 전용 검사를 브랜치 변경 전체에 다시 돌립니다. 실패나
            # 도구 미실행은 병합을 막고 검사 이름과 파일을 결과에 남깁니다.
            g13 = run_gate13_precommit_recheck(
                repo_path,
                base,
                branch,
                [p for p in changed_files if p not in deleted_files],
            )
            gates.append(g13)

            # 게이트 14: DB 스키마·데이터 변환, ML 피처·모델 교체, 인증·보안
            # 대상 경로를 바꾼 브랜치는 Astra 승인 판정이 있어야 병합합니다.
            # 삭제와 이름 바꾸기도 대상이므로 rename 원본까지 넘깁니다.
            g14 = run_gate14_astra_review(
                repo_path,
                base,
                branch,
                list(changed_files) + list(rename_sources),
                waiver=astra_waiver,
            )
            gates.append(g14)

    except GateToolError as exc:
        error_msg = str(exc)
        passed_count = sum(1 for g in gates if g.status == "pass")
        failed_count = sum(1 for g in gates if g.status == "fail")
        skipped_count = sum(1 for g in gates if g.status == "skipped")
        if as_json:
            data = build_json_output(
                gates,
                "error",
                2,
                passed_count,
                skipped_count,
                failed_count,
                error_message=error_msg,
            )
            return 2, dump_strict_json(data, indent=2)
        out = format_human_output(
            gates, "error", passed_count, skipped_count, failed_count, error_message=error_msg
        )
        return 2, truncate(out, max_chars)

    passed_count = sum(1 for g in gates if g.status == "pass")
    failed_count = sum(1 for g in gates if g.status == "fail")
    skipped_count = sum(1 for g in gates if g.status == "skipped")

    # 건너뛴 게이트는 검증하지 않았다는 뜻이지 통과했다는 뜻이 아닙니다.
    # 병합 판정처럼 전부 검증되어야 하는 호출은 --strict 로 이를 강제합니다.
    # 다만 이 호출의 적용 대상이 아닌 게이트(required=False)까지 실패로 세면
    # --strict 가 어떤 입력에도 fail 을 냅니다. 필수 건너뜀만 셉니다.
    blocking_skips = [g.name for g in gates if g.status == "skipped" and g.required]
    verdict = "pass" if failed_count == 0 and not (strict and blocking_skips) else "fail"
    exit_code = 0 if verdict == "pass" else 1

    evidence_recorded = False
    evidence_note = ""
    if record_evidence:
        if verdict != "pass":
            evidence_note = (
                "[level1-evidence] 최종 판정이 pass 가 아니므로 증거를 기록하지 않았습니다. "
                "기존 증거는 유지됩니다."
            )
        else:
            evidence_code, evidence_note = record_strict_evidence(
                repo=repo_path,
                branch=branch,
                base=base,
                capsule=capsule_path,
                gate11=next(
                    (g for g in gates if g.name == GATE11_GATE_NAME),
                    None,
                ),
                gate14=next(
                    (g for g in gates if g.name == GATE14_GATE_NAME),
                    None,
                ),
            )
            if evidence_code != 0:
                # 기록 실패를 pass 로 넘기면 병합 훅이 증거 부재로 막을 때까지
                # 아무도 모릅니다. 도구 오류(2)로 즉시 알립니다.
                if as_json:
                    data = build_json_output(
                        gates,
                        "error",
                        2,
                        passed_count,
                        skipped_count,
                        failed_count,
                        error_message=evidence_note,
                    )
                    return 2, dump_strict_json(data, indent=2)
                out = format_human_output(
                    gates,
                    "error",
                    passed_count,
                    skipped_count,
                    failed_count,
                    error_message=evidence_note,
                )
                return 2, truncate(out, max_chars)
            evidence_recorded = True

    if as_json:
        data = build_json_output(
            gates, verdict, exit_code, passed_count, skipped_count, failed_count
        )
        if record_evidence:
            data["evidence"] = {"recorded": evidence_recorded, "note": evidence_note}
        return exit_code, dump_strict_json(data, indent=2)

    human_text = format_human_output(gates, verdict, passed_count, skipped_count, failed_count)
    if evidence_note:
        human_text += "\n" + evidence_note
    return exit_code, truncate(human_text, max_chars)


def main(argv: list[str] | None = None) -> int:
    """CLI 진입점."""
    args = parse_arguments(argv)
    all_reports: list[str] = []
    for r in args.report or []:
        for sub in r.split(","):
            if sub.strip():
                all_reports.append(sub.strip())
    for r in args.reports or []:
        for sub in r.split(","):
            if sub.strip():
                all_reports.append(sub.strip())

    code, output = run_level1_gate(
        base=args.base,
        branch=args.branch,
        repo=args.repo,
        tests=args.tests,
        verify=args.verify,
        capsule=args.capsule,
        review_report=args.review_report,
        report=all_reports or None,
        allow_missing_report=args.allow_missing_report,
        allow_rework_round_exceed=args.allow_rework_round_exceed,
        astra_waiver=args.astra_waiver,
        max_chars=args.max_chars,
        as_json=args.json,
        strict=args.strict,
        record_evidence=args.record_evidence,
        no_reuse=args.no_reuse,
    )
    print(output)
    return code


if __name__ == "__main__":
    sys.exit(main())
