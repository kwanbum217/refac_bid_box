#!/usr/bin/env python3
"""
scripts/orca_taskctl.py

Orca Control Plane 자동화 도구. 코디네이터가 Task Intent 만 작성하면
Capsule 확장, 모델 라우팅, Worktree 관리, Worker 기동, 완료 검증까지
한 번에 처리합니다.

주요 기능:
  1. expand   -- Task Intent(YAML)를 규약 준수 ORCA_TASK_CAPSULE_V2 로 확장합니다.
  2. dispatch -- Task Intent -> Capsule -> Worker 기동(worker-start) 파이프라인.
  3. finalize -- worker_done -> summarize -> Level1 -> Reviewer -> 최종 판정.
  4. status   -- Task / Run 상태를 조회합니다.
"""

from __future__ import annotations

import argparse
import contextvars
import hashlib
import json
import os
import re
import shlex
import signal
import subprocess  # nosec B404 - 개발 스크립트가 고정 인자 목록으로만 외부 도구를 호출합니다
import sys
import tempfile
import time
import uuid
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

try:
    from scripts.orca_level1_gate import (
        CAP_BACKEND_MYPY,
        CAP_BACKEND_PYTEST,
        CAP_COMPOSE_CONFIG,
        CAP_CSS_BUILD,
        CAP_CSS_DIFF,
        CAP_DOCKER_BUILD,
        CAP_FRONTEND_BUILD,
        CAP_FRONTEND_TEST,
        CAP_WORKFLOW_LINT,
        DEFAULT_GIT_TIMEOUT,
        DEFAULT_PYTEST_TIMEOUT,
        DEFAULT_VALIDATE_TIMEOUT,
        REWORK_ROUND_EXCEED_HINT,
        parse_verification_command,
        required_capabilities,
        review_round_status,
        rework_round_status,
    )
except (ModuleNotFoundError, ImportError):
    _repo_root = Path(__file__).resolve().parent.parent
    if str(_repo_root) not in sys.path:
        sys.path.insert(0, str(_repo_root))
    from scripts.orca_level1_gate import (
        CAP_BACKEND_MYPY,
        CAP_BACKEND_PYTEST,
        CAP_COMPOSE_CONFIG,
        CAP_CSS_BUILD,
        CAP_CSS_DIFF,
        CAP_DOCKER_BUILD,
        CAP_FRONTEND_BUILD,
        CAP_FRONTEND_TEST,
        CAP_WORKFLOW_LINT,
        DEFAULT_GIT_TIMEOUT,
        DEFAULT_PYTEST_TIMEOUT,
        DEFAULT_VALIDATE_TIMEOUT,
        REWORK_ROUND_EXCEED_HINT,
        parse_verification_command,
        required_capabilities,
        review_round_status,
        rework_round_status,
    )

try:
    from scripts.orca_contract import (
        char_len,
        load_capsule,
        load_report,
        parse_capsule_list,
        parse_capsule_scalar,
        render_capsule_declared_schema_lines,
        render_worker_report_schema,
        truncate,
        write_scope_excess,
    )
except (ModuleNotFoundError, ImportError):
    _repo_root = Path(__file__).resolve().parent.parent
    if str(_repo_root) not in sys.path:
        sys.path.insert(0, str(_repo_root))
    from scripts.orca_contract import (
        char_len,
        load_capsule,
        load_report,
        parse_capsule_list,
        parse_capsule_scalar,
        render_capsule_declared_schema_lines,
        render_worker_report_schema,
        truncate,
        write_scope_excess,
    )

try:
    from scripts.orca_model_router import (
        MODEL_POOL,
        UNKNOWN_PROVIDER,
        ModelRoutingError,
        capsule_has_write_scope,
        classify_from_capsule,
        classify_risk,
        is_coordinator_model,
        model_family,
        normalize_provider_hint,
        pool_for_model,
        provider_for_model,
        record_reliability_outcome,
        select_model,
    )
except (ModuleNotFoundError, ImportError):
    _repo_root = Path(__file__).resolve().parent.parent
    if str(_repo_root) not in sys.path:
        sys.path.insert(0, str(_repo_root))
    from scripts.orca_model_router import (
        MODEL_POOL,
        UNKNOWN_PROVIDER,
        ModelRoutingError,
        capsule_has_write_scope,
        classify_from_capsule,
        classify_risk,
        is_coordinator_model,
        model_family,
        normalize_provider_hint,
        pool_for_model,
        provider_for_model,
        record_reliability_outcome,
        select_model,
    )

try:
    from scripts.orca_skill_receipt import verify_skill_receipt
except (ModuleNotFoundError, ImportError):
    _repo_root = Path(__file__).resolve().parent.parent
    if str(_repo_root) not in sys.path:
        sys.path.insert(0, str(_repo_root))
    from scripts.orca_skill_receipt import verify_skill_receipt

try:
    from scripts.orca_worker_launch_common import (
        inject_role_marker,
        write_worker_handle,
    )
except (ModuleNotFoundError, ImportError):
    _repo_root = Path(__file__).resolve().parent.parent
    if str(_repo_root) not in sys.path:
        sys.path.insert(0, str(_repo_root))
    from scripts.orca_worker_launch_common import (
        inject_role_marker,
        write_worker_handle,
    )

try:
    from scripts.orca_risk_tier import (
        get_tier_policy,
        tier_floor_from_scope,
        tier_value,
        validate_intent_risk_tier,
    )

    RISK_TIER_AVAILABLE = True
except (ModuleNotFoundError, ImportError):
    RISK_TIER_AVAILABLE = False

    def validate_intent_risk_tier(
        intent: dict[str, Any], run_id: str | None = None
    ) -> tuple[bool, str, dict[str, Any]]:
        return True, "위험 등급 검증 모듈 없음 (건너뜀)", {}

    def get_tier_policy(tier: str) -> dict[str, Any]:
        return {}

    def tier_floor_from_scope(scope: list[str]) -> str:
        return "routine"

    def tier_value(tier: str) -> int:
        return {"explore": 1, "routine": 2, "core": 3}.get(tier, 2)

# ---------------------------------------------------------------------------
# 상수
# ---------------------------------------------------------------------------

CAPSULE_BUDGET = 8000
COMPLEX_CAPSULE_BUDGET = 12000
DEFAULT_MODEL = "gemini-3.8-flash-high"
DEFAULT_RUN_ID = "run_auto"
CAPSULE_VERSION = "2.1.0"
MAX_CONCURRENT_WRITE_WORKERS = 3
ROUTING_STATE_FILENAME = "routing.json"
FILE_EDIT_AUTO_APPROVE_SEQUENCE = "\x1b[Z"

MODEL_TIER_RANK: dict[str, int] = {
    "gemini-3.8-flash-low": 1,
    "gemini-3.7-flash-low": 1,
    "gemini-flash-low": 1,
    "gemini-3.8-flash-medium": 2,
    "gemini-3.7-flash-medium": 2,
    "gemini-flash-medium": 2,
    "gemini-3.8-flash-high": 3,
    "gemini-3.7-flash-high": 3,
    "gemini-flash-high": 3,
    "claude-sonnet-4-6": 4,
    "claude-sonnet": 4,
    "claude-opus-4-6-thinking": 5,
    "claude-opus-thinking": 5,
    "claude-opus-5": 5,
    "claude-opus": 5,
    "gpt-5.6-terra": 6,
    "codex": 6,
}

# Level 1은 전체 pytest, 규칙 검증, ruff, Git 검사를 자체 상한으로 순차 실행합니다.
# finalize의 바깥 상한은 그 합보다 짧아서는 안 됩니다.
LEVEL1_FINALIZE_TIMEOUT = (
    DEFAULT_PYTEST_TIMEOUT + (2 * DEFAULT_VALIDATE_TIMEOUT) + (3 * DEFAULT_GIT_TIMEOUT) + 60
)
WORKER_SUMMARY_FINALIZE_TIMEOUT = LEVEL1_FINALIZE_TIMEOUT


# 검증 명령 기본값. Capsule 이 선언한 명령을 Level 1 게이트 3 이 그대로 실행하므로
# 여기 적히지 않은 검증은 아무도 실행하지 않습니다. 반대로 변경과 무관한 검증을
# 넣으면 문서만 고친 Task 도 전량 pytest 를 돌립니다. 쓰기 범위 성격에 맞춰 붙입니다.
RULES_VERIFICATION_COMMAND = "python3 scripts/validate_agent_rules.py --quiet"
BACKEND_VERIFICATION_COMMAND = "uv run pytest tests/ -q -m 'not data_assets'"
# 변경 영향 시험만 브랜치에서 돌리는 기본 명령입니다. 선택 결과가 비면
# scripts/impacted_tests.py 가 스스로 전량 시험으로 넘어갑니다.
IMPACTED_TESTS_VERIFICATION_COMMAND = "python3 scripts/impacted_tests.py --base main --run"
MYPY_VERIFICATION_COMMAND = "uv run mypy src"
DEFAULT_VERIFICATION_COMMANDS = [BACKEND_VERIFICATION_COMMAND, RULES_VERIFICATION_COMMAND]

# 시간 예산(분). 키가 없는 기존 Capsule 은 예산 없음으로 보고 그대로 동작합니다.
TIME_BUDGET_FIELD = "time_budget_minutes"
DEFAULT_TIME_BUDGET_MINUTES = {"builder": 40, "investigator": 40, "reviewer": 25}

# 화면 템플릿이나 컴파일된 Tailwind CSS 를 고치는 Task 의 CSS 검증입니다. 재빌드가
# 먼저, 커밋본과의 일치 확인이 다음입니다. 재빌드만 하고 결과를 커밋하지 않으면
# CI 재현성 검사가 실패하므로 두 명령을 항상 함께 붙입니다. CI 의
# 'Verify Tailwind CSS Reproducibility' 스텝과 같은 명령을 씁니다.
CSS_BUILD_VERIFICATION_COMMAND = "npm run build:css"
CSS_DIFF_VERIFICATION_COMMAND = "git diff --exit-code -- src/app/static/css/tailwind.css"
CSS_VERIFICATION_COMMANDS = [CSS_BUILD_VERIFICATION_COMMAND, CSS_DIFF_VERIFICATION_COMMAND]

# 검증 능력과 그것을 덮는 명령의 대응. 순서가 Capsule 에 적히는 순서입니다.
# docker_build 는 빌드 컨텍스트별로 갈리므로 여기 두지 않고 따로 만듭니다.
CAPABILITY_COMMANDS = [
    (CAP_BACKEND_PYTEST, BACKEND_VERIFICATION_COMMAND),
    (CAP_BACKEND_MYPY, MYPY_VERIFICATION_COMMAND),
    (CAP_FRONTEND_TEST, "npm --prefix frontend run test"),
    (CAP_FRONTEND_BUILD, "npm --prefix frontend run build"),
    (CAP_COMPOSE_CONFIG, "docker compose config -q"),
    (CAP_WORKFLOW_LINT, "uv run actionlint"),
]


def _docker_build_command(capability: str) -> str:
    """`docker_build:<context>` 능력을 덮는 빌드 명령을 만듭니다.

    컨텍스트마다 이미지가 다르므로 태그도 나눕니다. 루트 빌드 하나로 모든
    Dockerfile 을 덮으면 루트 `.dockerignore` 가 제외한 경로는 검증되지 않습니다.
    """
    context = capability.split(":", 1)[1]
    slug = "root" if context == "." else context.replace("/", "-")
    return f"docker build -t refac-bid-box-{slug}:orca-gate {context}"


# docker 를 점유하는 검증을 붙이면서 공유 자원 선언을 빼면, 세 워커가 동시에
# 같은 daemon 과 빌드 캐시를 쓰게 됩니다. 검증 부착과 자원 선언은 같은 판정에서
# 함께 나와야 합니다. resource 와 ownership 값은 Capsule v2 규약의 열거형입니다.
BASE_SHARED_RESOURCES = [("features_py", "read_only")]

ACTIVE_TASK_STATUSES = frozenset({"dispatched"})

# 기본 Capsule 템플릿
CAPSULE_TEMPLATE = """\
schema: ORCA_TASK_CAPSULE_V2
version: "{version}"
mode: {mode}
run_id: "{run_id}"
task_id: "{task_id}"
role: "{role}"
time_budget_minutes: {time_budget_minutes}
{review_target_block}

objective: >
  {objective}

why_now: >
  {why_now}

{intent_spec_block}tdd: {tdd}

industry_scope: "{industry_scope}"

ground_truth:
{ground_truth}

{exclude_common_rules_block}allowed_read_files:
{allowed_read_files}

allowed_write_files:
{allowed_write_files}

required_write_files:
{required_write_files}

{tests_modifiable_block}search_scope:
  mode: deny_by_default
  allowed_globs:
{allowed_globs}

forbidden:
  - "README.md 전체 재독 금지"
  - "SKILLS.md 전체 재독 금지"
  - "AGENTS.md 전체 재독 금지"
  - "docs/design/REFACTORING_DESIGN.md 전체 재독 금지"
  - "DB 스키마 및 원본 데이터 변경 금지"
  - "main 브랜치 직접 수정 및 커밋 금지"
  - "Pull Request 생성 금지"
  - "이모지 사용 금지 (주석, 커밋 메시지, 문서)"
  - "패키지 관리자 교체 금지 (프런트엔드는 npm 을 쓴다. pnpm, yarn 실행 및 잠금 파일 생성 금지)"

shared_resources:
{shared_resources}

required_change:
{required_change}

acceptance:
{acceptance}

verification_commands:
{verification_commands}

artifact_paths:
{artifact_paths}

escalate_when:
{escalate_when_block}

report_path: "{report_path}"
return_contract: {return_contract}
{report_schema}"""

CAPSULE_CONTRACT_SCALAR_FIELDS = (
    "schema",
    "version",
    "role",
    "mode",
    "return_contract",
    "report_path",
)

CAPSULE_CONTRACT_LIST_FIELDS = (
    "allowed_write_files",
    "allowed_read_files",
    "required_write_files",
    "required_change",
    "acceptance",
    "forbidden",
    "verification_commands",
)


def compute_capsule_contract_digest(capsule_text: str) -> str:
    """Capsule 의 핵심 계약 필드들을 정규화하여 SHA256 digest 를 산출합니다."""
    payload: dict[str, Any] = {}
    for f in CAPSULE_CONTRACT_SCALAR_FIELDS:
        val = parse_capsule_scalar(capsule_text, f)
        payload[f] = val.strip() if val else ""
    for f in CAPSULE_CONTRACT_LIST_FIELDS:
        items = parse_capsule_list(capsule_text, f)
        payload[f] = sorted(item.strip() for item in items if item.strip())
    canonical_json = json.dumps(payload, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(canonical_json.encode("utf-8")).hexdigest()


def compare_capsule_contracts(cap1_text: str, cap2_text: str) -> tuple[bool, str]:
    """두 Capsule 간의 핵심 계약 필드 일치 여부를 비교합니다."""
    mismatches: list[str] = []
    for f in CAPSULE_CONTRACT_SCALAR_FIELDS:
        v1 = (parse_capsule_scalar(cap1_text, f) or "").strip()
        v2 = (parse_capsule_scalar(cap2_text, f) or "").strip()
        if v1 != v2:
            mismatches.append(f"{f}: '{v1}' vs '{v2}'")
    for f in CAPSULE_CONTRACT_LIST_FIELDS:
        l1 = sorted(item.strip() for item in parse_capsule_list(cap1_text, f) if item.strip())
        l2 = sorted(item.strip() for item in parse_capsule_list(cap2_text, f) if item.strip())
        if l1 != l2:
            mismatches.append(f"{f}: {l1} vs {l2}")
    if mismatches:
        return False, "; ".join(mismatches)
    return True, "계약 일치"


REVIEW_REPORT_SCHEMA = """report_schema:
  schema: "ORCA_REVIEW_DONE_V2"
  version: "2.1.0"
  reviewed_branch: "문자열. 실제로 검토한 브랜치 이름. git branch --show-current 로 확인"
  reviewed_commit: "문자열. 실제로 검토한 전체 40자리(또는 64자리) 소문자 커밋 SHA. git rev-parse HEAD 로 확인"
  verdict: "pass 또는 fail 문자열 하나. 객체나 배열로 쓰지 않는다"
  checklist_results: "배열. 각 항목은 id, answer, evidence 키를 가진다. checklist 라는 이름을 쓰지 않는다"
  blocking_issues: "배열. 결함 항목마다 id, file, description"
  unverified_claims: "배열"
  missing_tests: "배열"
"""

# 필수 필드 정본(scripts/orca_contract.py)에서 직접 파생
WORKER_REPORT_SCHEMA = render_worker_report_schema()


# ---------------------------------------------------------------------------
# 유틸리티
# ---------------------------------------------------------------------------


def _run_command(
    cmd: list[str],
    cwd: Path | None = None,
    timeout: int = 30,
) -> tuple[int, str, str]:
    """subprocess.run 래퍼로 (returncode, stdout, stderr) 를 반환합니다."""
    try:
        proc = subprocess.run(  # nosec B603 - shell 없이 고정 인자 목록으로 호출합니다
            cmd,
            cwd=str(cwd) if cwd else None,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=timeout,
            check=False,
        )
        return proc.returncode, proc.stdout, proc.stderr
    except subprocess.TimeoutExpired as exc:
        stdout = exc.stdout or ""
        stderr = exc.stderr or ""
        if isinstance(stdout, bytes):
            stdout = stdout.decode("utf-8", errors="replace")
        if isinstance(stderr, bytes):
            stderr = stderr.decode("utf-8", errors="replace")
        return -1, stdout, stderr
    except FileNotFoundError as exc:
        return -2, "", f"실행 파일을 찾을 수 없음 ({cmd[0]}): {exc}"
    except Exception as exc:
        return -2, "", f"명령 실행 실패 ({' '.join(cmd)}): {exc}"


def _format_yaml_list(items: list[str], indent: str = "  - ") -> str:
    """리스트의 모든 항목을 따옴표로 감싸고 내부 따옴표를 이스케이프하여 YAML 로 포맷합니다."""
    if not items:
        return ""
    lines = []
    for item in items:
        escaped = item.replace("\\", "\\\\").replace('"', '\\"')
        lines.append(f'{indent}"{escaped}"')
    return "\n".join(lines)


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        temporary.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def _start_reliability_tracking(
    capsule_path: Path,
    task_id: str,
    model: str,
    started_at: float,
) -> dict[str, Any]:
    """무료 풀 Dispatch의 모델·역할·시작 시각을 Finalize용으로 보존합니다."""
    pool_name = pool_for_model(model)
    if pool_name is None or MODEL_POOL[pool_name]["tier"] != "free":
        return {"status": "skipped", "reason": "not_free_pool"}

    role = parse_capsule_scalar(capsule_path.read_text(encoding="utf-8"), "role") or "builder"
    state = {
        "schema": "ORCA_RELIABILITY_DISPATCH_V1",
        "task_id": task_id,
        "pool": pool_name,
        "role": role,
        "started_at": started_at,
        "observation_id": f"{task_id}:{started_at}",
    }
    state_path = capsule_path.parent / ROUTING_STATE_FILENAME
    _write_json_atomic(state_path, state)
    return {"status": "tracking", "pool": pool_name, "role": role, "path": str(state_path)}


def _record_finalize_reliability(
    capsule_path: Path,
    result: dict[str, Any],
) -> dict[str, Any]:
    """검증 성공·실패를 한 번만 rolling reliability 이력에 반영합니다."""
    state_path = capsule_path.parent / ROUTING_STATE_FILENAME
    if not state_path.exists():
        return {"status": "skipped", "reason": "tracking_state_missing"}
    try:
        state = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return {"status": "error", "reason": f"tracking_state_invalid: {exc}"}
    if not isinstance(state, dict):
        return {"status": "error", "reason": "tracking_state_not_object"}
    if state.get("recorded_at"):
        return {
            "status": "already_recorded",
            "pool": state.get("pool"),
            "role": state.get("role"),
        }

    exit_code = int(result.get("exit_code", 2))
    if exit_code not in (0, 1):
        return {"status": "skipped", "reason": "verification_inconclusive"}

    pool_name = str(state.get("pool") or "")
    role = str(state.get("role") or "")
    if pool_name not in MODEL_POOL or MODEL_POOL[pool_name]["tier"] != "free" or not role:
        return {"status": "error", "reason": "tracking_identity_invalid"}

    started_at = state.get("started_at")
    elapsed_sec = None
    if isinstance(started_at, (int, float)):
        elapsed_sec = max(0, int(time.time() - started_at))
    ok = exit_code == 0
    record_reliability_outcome(
        pool_name,
        role,
        ok=ok,
        failure=None if ok else "verification_failed",
        elapsed_sec=elapsed_sec,
        observation_id=str(state.get("observation_id") or "") or None,
    )
    state["recorded_at"] = time.time()
    state["outcome"] = "succeeded" if ok else "failed"
    _write_json_atomic(state_path, state)
    return {"status": "recorded", "pool": pool_name, "role": role, "ok": ok}


def _uses_docker(capabilities: set[str]) -> bool:
    """docker daemon 을 점유하는 능력이 있는지 봅니다."""
    return any(
        capability == CAP_COMPOSE_CONFIG or capability.startswith(f"{CAP_DOCKER_BUILD}:")
        for capability in capabilities
    )


def _parse_shared_resource_item(item: Any) -> tuple[str, str] | None:
    """공유 자원 선언 항목을 (resource, ownership) 튜플로 파싱합니다."""
    if isinstance(item, dict):
        res = str(item.get("resource", "")).strip()
        own = str(item.get("ownership", "exclusive")).strip()
        if res:
            return (res, own)
    elif isinstance(item, (list, tuple)) and len(item) >= 2:
        res = str(item[0]).strip()
        own = str(item[1]).strip()
        if res:
            return (res, own)
    elif isinstance(item, str) and item.strip():
        raw = item.strip()
        if ":" in raw:
            parts = raw.split(":", 1)
            return (parts[0].strip(), parts[1].strip())
        return (raw, "exclusive")
    return None


def resolve_shared_resources(
    write_files: list[str],
    verification_commands: list[str] | None = None,
    intent: dict[str, Any] | None = None,
) -> list[tuple[str, str]]:
    """점유하는 공유 자원과 소유권 수준을 정합니다.

    Intent 에 선언된 shared_resources 와 쓰기 범위/검증 명령에서 도출된
    공유 자원(docker, features_py)을 합치되 계산이 요구하는 공유 자원 점유는
    반드시 유지합니다.
    """
    paths = [str(path).strip() for path in write_files if str(path).strip()]
    capabilities = set(required_capabilities(paths))
    for command in verification_commands or []:
        try:
            capabilities |= set(parse_verification_command(command).provides)
        except ValueError:
            # 허용 목록 밖 명령은 게이트 3 이 거부합니다. 여기서는 무시합니다.
            continue

    resource_map: dict[str, str] = {}
    for resource, ownership in BASE_SHARED_RESOURCES:
        resource_map[resource] = ownership

    if intent:
        raw_declared = intent.get("shared_resources", [])
        if isinstance(raw_declared, list):
            for item in raw_declared:
                parsed = _parse_shared_resource_item(item)
                if parsed:
                    resource_map[parsed[0]] = parsed[1]

    if _uses_docker(capabilities):
        resource_map["docker"] = "exclusive"

    return list(resource_map.items())


def _format_shared_resources(resources: list[tuple[str, str]]) -> str:
    """shared_resources 를 Capsule YAML 블록으로 포맷합니다."""
    lines = []
    for resource, ownership in resources:
        lines.append(f"  - resource: {resource}")
        lines.append(f"    ownership: {ownership}")
    return "\n".join(lines)


def _strip_matching_quotes(text: str) -> str:
    """값 양끝의 따옴표가 동일한 종류의 짝('...' 또는 "...")일 때만 한 쌍을 벗깁니다."""
    s = str(text).strip()
    if len(s) >= 2 and (
        (s.startswith('"') and s.endswith('"')) or (s.startswith("'") and s.endswith("'"))
    ):
        return s[1:-1]
    return s


def _normalize_declared_pytest_command(cmd: str) -> str:
    """선언된 검증 명령 중 전량 pytest 명령의 data_assets 제외 마커를 검증/보정합니다.

    1. tests 디렉터리 전량을 대상으로 하는 pytest 명령에 data_assets 제외 마커가 없으면 자동으로 붙입니다.
    2. 특정 파일 또는 node id 를 대상으로 하는 pytest 명령은 변경 없이 보존합니다.
    3. -m 옵션이 이미 있는데 data_assets 를 제외하지 않는 전량 pytest 명령은 ValueError 로 거부하며,
       정본 형태를 제시합니다.
    """
    raw_cmd = cmd.strip()
    if not raw_cmd:
        return raw_cmd

    try:
        tokens = shlex.split(raw_cmd)
    except ValueError:
        tokens = raw_cmd.split()

    if not tokens or "pytest" not in tokens:
        return raw_cmd

    pytest_idx = tokens.index("pytest")
    if (
        pytest_idx == 0
        or (pytest_idx == 2 and tokens[0] == "uv" and tokens[1] == "run")
        or (pytest_idx == 2 and tokens[0] in ("python", "python3") and tokens[1] == "-m")
    ):
        pass
    else:
        return raw_cmd

    args = tokens[pytest_idx + 1 :]
    options_with_arg = {
        "-m",
        "--marker",
        "-k",
        "-o",
        "--override-ini",
        "-c",
        "-p",
        "-r",
        "--rootdir",
        "--maxfail",
        "--tb",
        "--color",
        "--capture",
        "--junit-xml",
        "--ignore",
        "--deselect",
    }

    targets: list[str] = []
    has_marker = False
    marker_val: str | None = None

    i = 0
    while i < len(args):
        arg = args[i]
        if arg in ("-m", "--marker"):
            has_marker = True
            if i + 1 < len(args):
                marker_val = args[i + 1]
                i += 2
            else:
                i += 1
        elif arg.startswith("-m=") or arg.startswith("--marker="):
            has_marker = True
            marker_val = arg.split("=", 1)[1]
            i += 1
        elif arg.startswith("-") and "=" in arg:
            i += 1
        elif arg in options_with_arg:
            if i + 1 < len(args):
                i += 2
            else:
                i += 1
        elif arg.startswith("-"):
            i += 1
        else:
            targets.append(arg)
            i += 1

    def _is_full_test_target(target: str) -> bool:
        cleaned = target.strip().rstrip("/")
        return cleaned in ("tests", "./tests", ".", "")

    is_full_tests = (len(targets) == 0) or all(_is_full_test_target(t) for t in targets)

    if not is_full_tests:
        return raw_cmd

    if has_marker:
        marker_str = _strip_matching_quotes(str(marker_val or ""))
        if "not data_assets" in marker_str:
            return raw_cmd
        raise ValueError(
            f"전량 pytest 검증 명령에 data_assets 를 제외하지 않는 -m 마커가 이미 선언되어 있습니다: '{raw_cmd}'. "
            f"격리 워크트리에서는 모델 바이너리와 ChromaDB 가 없어 tests/test_data_preservation.py 가 실패하므로 "
            f"data_assets 제외 마커가 필수입니다. 정본 형태는 '{BACKEND_VERIFICATION_COMMAND}' 입니다."
        )

    return f"{raw_cmd} -m 'not data_assets'"


def parse_time_budget_minutes(raw: Any) -> int:
    """time_budget_minutes 값을 양의 정수로 검증해 돌려줍니다."""
    if isinstance(raw, bool):
        raise ValueError(f"{TIME_BUDGET_FIELD} 는 양의 정수여야 합니다: {raw!r}")
    if isinstance(raw, int):
        value = raw
    elif isinstance(raw, str):
        text = raw.strip()
        if not re.fullmatch(r"[0-9]+", text):
            raise ValueError(f"{TIME_BUDGET_FIELD} 는 양의 정수여야 합니다: {raw!r}")
        value = int(text)
    else:
        raise ValueError(f"{TIME_BUDGET_FIELD} 는 양의 정수여야 합니다: {raw!r}")
    if value <= 0:
        raise ValueError(f"{TIME_BUDGET_FIELD} 는 양의 정수여야 합니다: {raw!r}")
    return value


def resolve_time_budget_minutes(intent: dict[str, Any], role: str | None = None) -> int:
    """Intent 의 시간 예산을 검증하고 없으면 역할별 기본값을 돌려줍니다."""
    raw = intent.get(TIME_BUDGET_FIELD)
    if TIME_BUDGET_FIELD in intent and raw is not None:
        return parse_time_budget_minutes(raw)
    resolved_role = str(role or intent.get("role") or "builder").strip()
    return DEFAULT_TIME_BUDGET_MINUTES.get(resolved_role, DEFAULT_TIME_BUDGET_MINUTES["builder"])


def should_use_impacted_tests(
    intent: dict[str, Any],
    write_files: list[str],
    role: str | None = None,
) -> bool:
    """기본 pytest 검증을 변경 영향 시험 명령으로 바꿀지 판정합니다."""
    resolved_role = str(role or intent.get("role") or "builder").strip()
    if resolved_role != "builder":
        return False
    risk = str(intent.get("risk") or "medium").strip().lower()
    if risk != "low" and risk != "medium":
        return False
    paths = [str(path).strip() for path in write_files if str(path).strip()]
    return tier_floor_from_scope(paths) != "core"


def resolve_verification_commands(
    intent: dict[str, Any],
    write_files: list[str],
    role: str | None = None,
) -> list[str]:
    """Task Intent 와 쓰기 범위로부터 Capsule 의 verification_commands 를 정합니다.

    Intent 가 명시하면 전량 pytest 명령의 data_assets 제외 마커를 보정/검증한 뒤
    보존합니다. 명시가 없으면 쓰기 범위가 요구하는 검증 능력(src/ 변경 시 mypy 포함)을
    게이트와 같은 함수로 구해 그 능력을 덮는 명령 목록을 계산하여 반환합니다.
    어느 경로든 쓰기 범위가 CSS 재빌드·diff 능력을 요구하면 두 명령을 선언/계산된
    목록 뒤에 재빌드 다음 diff 순으로 덧붙입니다. Intent 가 이미 선언했으면 중복되지
    않습니다.
    """
    declared = [
        str(item).strip() for item in intent.get("verification_commands", []) if str(item).strip()
    ]
    paths = [str(path).strip() for path in write_files if str(path).strip()]
    needed = required_capabilities(paths)
    use_impacted = should_use_impacted_tests(intent, paths, role=role)
    # 재빌드와 diff 확인은 한 쌍입니다. 하나만 붙으면 게이트 3 이 나머지 능력을
    # 미검증으로 보아 Capsule 이 통과하지 못합니다.
    css_needed = bool(needed & {CAP_CSS_BUILD, CAP_CSS_DIFF})

    if declared:
        normalized = [_normalize_declared_pytest_command(cmd) for cmd in declared]
        commands = list(dict.fromkeys(item for item in normalized if item))
        if css_needed:
            commands += CSS_VERIFICATION_COMMANDS
        return list(dict.fromkeys(commands))

    commands = [
        (
            IMPACTED_TESTS_VERIFICATION_COMMAND
            if capability == CAP_BACKEND_PYTEST and use_impacted
            else command
        )
        for capability, command in CAPABILITY_COMMANDS
        if capability in needed
    ]
    commands += [
        _docker_build_command(capability)
        for capability in sorted(needed)
        if capability.startswith(f"{CAP_DOCKER_BUILD}:")
    ]
    if css_needed:
        commands += CSS_VERIFICATION_COMMANDS
    commands.append(RULES_VERIFICATION_COMMAND)
    return list(dict.fromkeys(commands))


def _format_review_checklist(items: list[dict[str, str]]) -> str:
    """review_checklist 항목들을 YAML 블록으로 포맷합니다."""
    if not items:
        return ""
    lines = ["review_checklist:"]
    for item in items:
        c_id = item.get("id", "").replace("\\", "\\\\").replace('"', '\\"')
        q = item.get("question", "").replace("\\", "\\\\").replace('"', '\\"')
        d = item.get("defect_when", "").replace("\\", "\\\\").replace('"', '\\"')
        h = item.get("how", "").replace("\\", "\\\\").replace('"', '\\"')
        lines.append(f'  - id: "{c_id}"')
        lines.append(f'    question: "{q}"')
        lines.append(f'    defect_when: "{d}"')
        if h:
            lines.append(f'    how: "{h}"')
    return "\n".join(lines)


def _to_glob(path_str: str) -> str:
    """경로 문자열을 glob 패턴으로 변환합니다 (removesuffix 로 안전하게 접미사 제거)."""
    for suffix in ("/...", "/**", "/"):
        if path_str.endswith(suffix):
            base = path_str[: -len(suffix)]
            return f"{base}/**"
    return path_str


def _strip_leading_dot_slash(value: str) -> str:
    """선행 `./` 만 제거합니다. `.env` 같은 dotfile 은 그대로 둡니다."""
    while value.startswith("./"):
        value = value[2:]
    return value.lstrip("/") if value.startswith("/") else value


def validate_contained_path(path_str: str | Path, field_name: str = "경로") -> str:
    """경로가 워크트리 내부 상대 경로인지 검증합니다.

    절대경로(POSIX /, Windows C:, UNC //), 상위 디렉터리 탈출(..),
    홈 디렉터리(~) 참조를 fail-closed 로 거부합니다.
    """
    raw = str(path_str).strip()
    if not raw:
        raise ValueError(f"{field_name} 에 빈 경로는 허용되지 않습니다.")

    normalized = raw.replace("\\", "/")

    # 1. 절대경로, UNC, 드라이브 레터, 홈 디렉터리 접두사 거부
    if (
        normalized.startswith("/")
        or normalized.startswith("//")
        or raw.startswith("\\")
        or raw.startswith("\\\\")
        or bool(re.match(r"^[a-zA-Z]:", raw))
        or raw.startswith("~")
        or PurePosixPath(normalized).is_absolute()
        or PureWindowsPath(raw).is_absolute()
        or PureWindowsPath(raw).drive != ""
    ):
        raise ValueError(f"{field_name} 에 절대경로는 허용되지 않습니다: {raw}")

    # 2. 상위 디렉터리 탐색(..) 거부
    parts = normalized.split("/")
    if ".." in parts:
        raise ValueError(f"{field_name} 에 상위 디렉터리 탐색(..)은 허용되지 않습니다: {raw}")

    # 3. 선행 ./ 제거 후 빈 문자열 거부
    cleaned = _strip_leading_dot_slash(normalized)
    if not cleaned:
        raise ValueError(f"{field_name} 에 빈 경로는 허용되지 않습니다: {raw}")

    return raw


def validate_commit_count(
    commit_count: Any,
    status: str = "succeeded",
    has_write_scope: bool = True,
) -> list[str]:
    """commit_count 의 타입과 값을 검증하여 위반 목록을 반환합니다.

    - 정수만 허용 (bool 제외, 문자열 제외, float 제외)
    - 음수 금지 (< 0)
    - status == 'succeeded' 이고 쓰기 범위가 있는 작업에서 0 이면 무작업 위반
    """
    violations: list[str] = []
    if isinstance(commit_count, bool) or not isinstance(commit_count, int):
        violations.append(
            f"타입 위반: commit_count 는 정수여야 하는데 "
            f"{type(commit_count).__name__} ({commit_count!r})"
        )
    elif commit_count < 0:
        violations.append(f"값 위반: commit_count 가 음수 ({commit_count})")
    elif commit_count == 0 and status == "succeeded" and has_write_scope:
        violations.append(
            "규약 3.3 위반: status 가 succeeded 인데 commit_count 가 0 (무작업 완료 보고)"
        )
    return violations


# ---------------------------------------------------------------------------
# Task Intent 파싱
# ---------------------------------------------------------------------------


BASE_GROUND_TRUTH: tuple[tuple[str, str], ...] = (
    ("G1 데이터 무손실: DB 스키마 및 행 수 100% 보존", "docs/context/CURRENT_STATE.md"),
    ("Train/Serve 특징 단일화: src/ml/features.py 만 사용", "src/ml/features.py"),
    ("1인 작업: Pull Request 생성 금지, main 직접 커밋 금지", "AGENTS.md"),
    (
        "격리 워크트리 데이터 자산 예외: data/model_files 및 chroma_db 부재로 인한 "
        "tests/test_data_preservation.py 2건(test_model_bin_files_exist, test_chroma_db_exists) "
        "실패는 정상이며, 주 저장소에서 자산을 심볼릭 링크나 복사로 끌어오거나 주 저장소 경로를 건드리지 말 것",
        "tests/test_data_preservation.py",
    ),
    (
        "토큰 절약: 스텝마다 대화 전체를 다시 읽으므로 셸 명령은 묶어서 실행하고 출력은 "
        "tail·grep 으로 필요한 줄만 받는다. 전량 시험은 배경이 아니라 앞에서 한 번만 돌려 "
        "결과를 기다리고, 끝나면 같은 턴에 이어서 마무리한다(대기 턴을 만들지 말 것). "
        "sleep·pgrep·ps·processlist·orca orchestration check 를 반복해 진행을 확인하지 않는다. "
        "큰 파일은 grep -n 으로 위치를 먼저 찾고 필요한 구간을 한 번에 읽는다. 편집이 실패하면 "
        "그 구간을 다시 읽은 뒤 고친다. DB 측정 질의는 한 셸 호출에 2~3건씩 묶는다. "
        "완료 보고 JSON 은 Capsule 계약 필드를 한 번에 채워 한 번만 쓰고 완료 통보는 한 번만 보낸다",
        "docs/ops/orca_worker_model_pool.md",
    ),
    (
        "토큰 절약(탐색 배칭·확인 회차 상한): 큰 파일은 sed -n 이나 head 로 수십 줄씩 여러 번 "
        "나눠 읽지 말고 grep -n 으로 필요한 위치를 모두 찾은 뒤 한 번에 필요한 구간을 읽는다"
        "(2026-11-25 빌더 토큰의 41% 가 분절 탐색). 대상 시험·git status·git diff 확인은 "
        "수정 묶음마다 한 번씩만 하고, 같은 확인을 연달아 반복하지 않는다",
        "docs/ops/orca_worker_model_pool.md",
    ),
)

# TDD 증명 요구. Intent 의 tdd 값이 required 이면 빌더 사실과 리뷰 체크리스트
# 항목을 자동으로 붙이고, exempt(<사유>) 이면 사유를 Capsule 에 기록합니다.
# 키가 없으면 아무것도 붙이지 않고 tdd 를 unspecified 로 남깁니다(하위 호환).
TDD_FIELD = "tdd"
TDD_REQUIRED = "required"
TDD_UNSPECIFIED = "unspecified"
TDD_EXEMPT_PREFIX = "exempt("
TDD_ROLES_DENIED_REQUIRED = frozenset({"reviewer", "investigator"})
TDD_REVIEW_ITEM_ID = "test_proves_change"
TDD_REQUIRED_FACT: str = (
    "새·수정 시험은 기준(base) 코드에서 단언 실패(assert)로 떨어지고 브랜치 코드에서 "
    "통과해야 한다. Level 1 게이트 11 이 git archive 로 푼 기준 트리에서 이를 확인한다. "
    "새 함수·클래스를 시험 파일 맨 위에서 직접 import 하면 기준 코드에서 수집 오류"
    "(collection_only)가 되어 증명으로 세지 않는다. 공개 진입점(라우트, 기존 서비스 함수, "
    "CLI)으로 동작을 시험하거나, 새 심볼 import 를 시험 함수 안에서 하라."
)
# Intent 마다 반복해 적던 금지 조항이다. expand 가 Capsule ground_truth 에
# 자동 삽입하므로 Intent 에서는 생략할 수 있고, 이미 적힌 항목은 규칙 신호로
# 감지해 중복 삽입하지 않습니다. 작성자가 반대 규칙을 적은 경우에도 넣지 않습니다.
BUILDER_ONLY_ROLES = frozenset({"builder"})


@dataclass(frozen=True)
class CommonGroundTruthRule:
    rule_id: str
    label: str
    fact: str
    presence_groups: tuple[tuple[str, ...], ...]
    roles: frozenset[str] | None = None
    conflict_patterns: tuple[re.Pattern[str], ...] = ()


BUILDER_REPORT_DECLARATION_FACT: str = (
    "재조사 불필요: 보고서는 report_path 이름 그대로 저장하고 branch 칸에는 "
    "git branch --show-current 값을 적으며 notes 는 600자 이내다. "
    "verification 은 scripts/orca_run_verification.py 로 채우고 "
    "완료 전송은 scripts/orca_worker_done_guard.py --send 로 한다."
)

MAIN_MERGE_CONFLICT_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"(?is)(?:main|메인)[^.\n]{0,60}(?:merge|병합|합치|머지|합병)[^.\n]{0,40}"
        r"(?:하지\s*않|하지\s*말|하지\s*마|말라|말고|말\s*것|마라|금지|않는다|"
        r"안\s*한다|안\s*된다|안\s*함|필요\s*없|불필요|없이)"
    ),
    re.compile(
        r"(?is)(?:merge|병합|합치|머지|합병)[^.\n]{0,60}(?:main|메인)[^.\n]{0,40}"
        r"(?:하지\s*않|하지\s*말|하지\s*마|말라|말고|말\s*것|마라|금지|않는다|"
        r"안\s*한다|안\s*된다|안\s*함|필요\s*없|불필요|없이)"
    ),
    re.compile(
        r"(?is)\b(?:do\s+not|don't|dont|never|no)\b[^.\n]{0,40}\bmerge\b[^.\n]{0,40}\bmain\b"
    ),
    re.compile(
        r"(?is)\bmain\b[^.\n]{0,40}\b(?:not|never|no|must\s+not|should\s+not)\b[^.\n]{0,40}\bmerge[d]?\b"
    ),
)

COMMIT_CONFLICT_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"(?:커밋(?:을|은|이|도)?|git\s+commit(?:을|은|이|도)?)\s*"
        r"(?:하지\s*(?:않|말|마)|금지|안\s*(?:한다|된다)|만들지\s*않|"
        r"생성하지\s*않|남기지\s*않|필요\s*없|불필요)"
    ),
)

REPORT_CONFLICT_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"(?:보고서|report_path|worker_done|완료\s*전송|완료\s*통보)[^.\n]{0,20}?"
        r"(?:쓰지\s*않|사용하지\s*않|작성하지\s*않|보내지\s*않|전송하지\s*않|"
        r"금지|필요\s*없|불필요|하지\s*말|하지\s*않|안\s*한다|않는다)"
    ),
)

QUESTION_CONFLICT_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?:질문하지\s*말|질문\s*금지|묻지\s*말|ask\s*(?:하지\s*않|금지))", re.I),
)

COMMON_GROUND_TRUTH_FACTS: tuple[CommonGroundTruthRule, ...] = (
    CommonGroundTruthRule(
        rule_id="worktree_boundary",
        label="작업 트리 경계",
        fact=(
            "재조사 불필요: 작업 트리는 현재 디렉터리이며 그 밖에 쓰면 계약 위반이다. "
            "워크트리에 .env 를 새로 만들거나 고치지 말 것. "
            "주 저장소 .orca/ 와 ~/.claude 에 쓰지 말 것."
        ),
        presence_groups=(("그 밖에 쓰면 계약 위반",),),
    ),
    CommonGroundTruthRule(
        rule_id="git_safety",
        label="위험한 git 명령 금지",
        fact=(
            "재조사 불필요: git stash, git add -A, git config 쓰기, 푸시, --no-verify, pkill, killall 금지. "
            "실제 Orca Run·Task·워커·운영 DB 쓰기 금지(시험은 모의 객체)."
        ),
        presence_groups=(
            ("git stash, git add -A",),
            ("git config 쓰기",),
            ("--no-verify",),
        ),
    ),
    CommonGroundTruthRule(
        rule_id="worker_behavior",
        label="pi 워커 실행 규칙",
        fact=(
            "재조사 불필요: 너는 pi 워커다. 명령은 앞에서 끝까지 기다린다. "
            "sleep 폴링·pytest 병렬·새 라이브러리 금지."
        ),
        presence_groups=(
            ("너는 pi 워커다",),
            ("명령은 앞에서 끝까지 기다린다",),
        ),
    ),
    CommonGroundTruthRule(
        rule_id="commit_format",
        label="커밋 형식",
        fact=(
            "재조사 불필요: 커밋 형식은 feat:·test:·docs: 한국어 제목이고 "
            "Co-Authored-By 줄을 넣지 않는다."
        ),
        presence_groups=(
            ("한국어 subject", "한국어 제목", "커밋 형식", "커밋 메시지"),
            ("feat:",),
            ("Co-Authored-By",),
        ),
        roles=BUILDER_ONLY_ROLES,
        conflict_patterns=COMMIT_CONFLICT_PATTERNS,
    ),
    CommonGroundTruthRule(
        rule_id="report_declaration",
        label="보고서 작성·전송",
        fact=BUILDER_REPORT_DECLARATION_FACT,
        presence_groups=(
            (
                "report_path 이름 그대로",
                "report_path 에 저장",
                "report_path 로 저장",
                "report_path 경로에 저장",
            ),
            ("git branch --show-current",),
            ("orca_run_verification.py",),
            ("orca_worker_done_guard.py --send",),
        ),
        roles=BUILDER_ONLY_ROLES,
        conflict_patterns=REPORT_CONFLICT_PATTERNS,
    ),
    CommonGroundTruthRule(
        rule_id="main_merge",
        label="main 병합 시점",
        fact="재조사 불필요: 최종 검증 직전 git merge --no-edit main 한 번 수행한다.",
        presence_groups=(
            ("git merge --no-edit main",),
            ("한 번", "수행한다", "실행한다"),
        ),
        roles=BUILDER_ONLY_ROLES,
        conflict_patterns=MAIN_MERGE_CONFLICT_PATTERNS,
    ),
    CommonGroundTruthRule(
        rule_id="db_read",
        label="DB 읽기 전용 조회",
        fact=(
            "재조사 불필요: 워커의 DB 읽기는 `uv run python scripts/db_readonly_query.py <sql> --json` "
            "형태로만 한다. docker exec 로 mysql 을 직접 호출하지 않는다. "
            "`python scripts/db_readonly_query.py`(uv 없이) 와 --json 누락은 거부된다. "
            "지원되지 않는 SQL(sqlite, postgres 전용 구문)은 쓰지 않는다."
        ),
        presence_groups=(
            ("uv run python scripts/db_readonly_query.py",),
            ("--json",),
            ("형태로만",),
        ),
    ),
    CommonGroundTruthRule(
        rule_id="worker_done_handoff",
        label="신원 오류 handoff",
        fact="재조사 불필요: worker_done 이 신원 문제로 거부되면 --type handoff 로 보고 경로를 보내고 멈춘다.",
        presence_groups=(
            ("worker_done 이 신원 문제로 거부되면",),
            ("--type handoff",),
        ),
    ),
)


BUILDER_PRECONDITION_FACT: str = (
    "구현 전에 합격 기준이 제약 아래에서 달성 가능한지 먼저 확인하고, "
    "불가능하면 구현을 시작하지 말고 바로 질문(orca orchestration ask)으로 알린다."
)
BUILDER_SUGGESTION_GUIDANCE_FACT: str = (
    "참고 제안은 따르지 않아도 되며, 다르게 구현하면 보고서 notes 에 이유를 적는다."
)
BUILDER_ROLE_FACTS: tuple[CommonGroundTruthRule, ...] = (
    CommonGroundTruthRule(
        rule_id="builder_precondition_check",
        label="합격 기준 사전 확인",
        fact=BUILDER_PRECONDITION_FACT,
        presence_groups=(
            ("합격 기준",),
            ("달성 가능한지",),
            ("질문", "orca orchestration ask"),
        ),
        roles=BUILDER_ONLY_ROLES,
        conflict_patterns=QUESTION_CONFLICT_PATTERNS,
    ),
    CommonGroundTruthRule(
        rule_id="builder_suggestion_guidance",
        label="참고 제안 안내",
        fact=BUILDER_SUGGESTION_GUIDANCE_FACT,
        presence_groups=(
            ("참고 제안", "제안은"),
            ("따르지 않아도",),
            ("notes",),
        ),
        roles=BUILDER_ONLY_ROLES,
    ),
)


def _normalize_fact(text: str) -> str:
    return " ".join(str(text).split())


def _rule_applies_to_role(rule: CommonGroundTruthRule, role: str) -> bool:
    return rule.roles is None or role in rule.roles


def _rule_conflicts(normalized_facts: list[str], rule: CommonGroundTruthRule) -> bool:
    if not rule.conflict_patterns:
        return False
    corpus = "\n".join(normalized_facts)
    return any(pattern.search(corpus) for pattern in rule.conflict_patterns)


def _rule_present(normalized_facts: list[str], rule: CommonGroundTruthRule) -> bool:
    corpus = "\n".join(normalized_facts)
    if _normalize_fact(rule.fact) in corpus:
        return True
    return all(any(option in corpus for option in group) for group in rule.presence_groups)


COMMON_RULE_EXCLUSION_FIELD = "exclude_common_rules"
ALL_COMMON_RULES: tuple[CommonGroundTruthRule, ...] = COMMON_GROUND_TRUTH_FACTS + BUILDER_ROLE_FACTS
COMMON_RULES_BY_ID: dict[str, CommonGroundTruthRule] = {
    rule.rule_id: rule for rule in ALL_COMMON_RULES
}


def _conflict_warning(rule: CommonGroundTruthRule) -> str:
    return (
        f"경고: ground_truth 의 자유 문장 표현이 공통 규칙 '{rule.rule_id}'({rule.label})와 "
        "충돌하는지 확인이 필요합니다. 규칙은 그대로 넣었습니다. "
        f"정말 빼려면 Intent 의 {COMMON_RULE_EXCLUSION_FIELD} 에 "
        f"rule: {rule.rule_id} 와 reason 을 적으십시오.\n"
    )


def normalize_common_rule_exclusions(intent: dict[str, Any]) -> list[dict[str, str]]:
    """Intent 의 제외 칸을 검증된 (rule, label, reason) 기록으로 정리합니다."""
    raw = intent.get(COMMON_RULE_EXCLUSION_FIELD)
    if raw in (None, ""):
        return []
    if isinstance(raw, dict):
        raw = [raw]
    if not isinstance(raw, list):
        return []
    exclusions: list[dict[str, str]] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, dict):
            continue
        rule_id = str(item.get("rule") or item.get("rule_id") or "").strip()
        reason = " ".join(str(item.get("reason") or "").split()).strip()
        if (
            not rule_id
            or rule_id not in COMMON_RULES_BY_ID
            or rule_id in seen
            or _is_placeholder_text(reason)
        ):
            continue
        seen.add(rule_id)
        rule = COMMON_RULES_BY_ID[rule_id]
        exclusions.append({"rule": rule_id, "label": rule.label, "reason": reason})
    return exclusions


def validate_common_rule_exclusions(intent: dict[str, Any]) -> list[str]:
    """제외 칸은 알려진 규칙 id 와 비어 있지 않은 이유를 함께 요구합니다."""
    raw = intent.get(COMMON_RULE_EXCLUSION_FIELD)
    if raw is None:
        return []
    if not isinstance(raw, list):
        return [f"{COMMON_RULE_EXCLUSION_FIELD} 칸은 목록이어야 합니다"]
    problems: list[str] = []
    for index, item in enumerate(raw):
        prefix = f"{COMMON_RULE_EXCLUSION_FIELD}[{index}]"
        if not isinstance(item, dict):
            problems.append(f"{prefix}: rule 과 reason 이 있는 매핑이어야 합니다")
            continue
        rule_id = str(item.get("rule") or item.get("rule_id") or "").strip()
        reason = str(item.get("reason") or "").strip()
        if not rule_id:
            problems.append(f"{prefix}: rule 이 비어 있습니다")
            continue
        if rule_id not in COMMON_RULES_BY_ID:
            allowed = ", ".join(COMMON_RULES_BY_ID)
            problems.append(
                f"{prefix}: 알 수 없는 공통 규칙 '{rule_id}' 입니다 (가능한 값: {allowed})"
            )
            continue
        if _is_placeholder_text(reason):
            problems.append(
                f"{prefix} ({rule_id}): reason 이 비어 있거나 뜻 없는 자리표시 문장입니다. "
                "제외 이유를 적으십시오"
            )
    return problems


def _inject_common_ground_truth(
    extra_facts: list[str],
    role: str = "builder",
    excluded_rule_ids: frozenset[str] | set[str] = frozenset(),
    warnings: list[str] | None = None,
) -> list[str]:
    """Intent 에 없는 공통 규칙을 역할 범위 안에서 ground_truth 에 덧붙입니다.

    자유 문장의 우연한 표현만으로 규칙을 빼지 않습니다. 작성자가 제외 칸에서
    분명히 밝힌 규칙만 빼고, 충돌 의심 표현은 규칙을 넣은 채 경고로 남깁니다.
    """
    facts = list(extra_facts)
    normalized = [_normalize_fact(fact) for fact in facts]
    for rule in COMMON_GROUND_TRUTH_FACTS:
        if not _rule_applies_to_role(rule, role):
            continue
        if rule.rule_id in excluded_rule_ids or _rule_present(normalized, rule):
            continue
        if _rule_conflicts(normalized, rule) and warnings is not None:
            warnings.append(_conflict_warning(rule))
        facts.append(rule.fact)
    return facts


def _inject_builder_facts(
    extra_facts: list[str],
    role: str,
    excluded_rule_ids: frozenset[str] | set[str] = frozenset(),
    warnings: list[str] | None = None,
) -> list[str]:
    """빌더 Capsule 에만 필요한 공통 지시를 중복 없이 덧붙입니다."""
    facts = list(extra_facts)
    normalized = [_normalize_fact(fact) for fact in facts]
    for rule in BUILDER_ROLE_FACTS:
        if not _rule_applies_to_role(rule, role):
            continue
        if rule.rule_id in excluded_rule_ids or _rule_present(normalized, rule):
            continue
        if _rule_conflicts(normalized, rule) and warnings is not None:
            warnings.append(_conflict_warning(rule))
        facts.append(rule.fact)
    return facts


TDD_REVIEW_ITEM: dict[str, str] = {
    "id": TDD_REVIEW_ITEM_ID,
    "question": (
        "새·수정 시험이 기준 코드에서 단언 실패하지 않거나(not_proven) 수집 오류로만 "
        "멈추는가(collection_only)"
    ),
    "defect_when": "yes",
    "how": (
        "게이트 11 raw_data 의 verdict 와 기준 failed 수를 보고, 없으면 시험이 바뀐 동작을 "
        "단언하는지 읽는다"
    ),
}

# 재작업 Capsule ground_truth 에 고정으로 붙는 worker_done 보고 작성 규칙.
# Level 1 게이트 6 이 changed_files 를 git diff main...HEAD 와, verification 의
# command 를 문자 그대로 재실행해 대조하므로 보고 작성 규칙을 상수로 못박는다.
REWORK_REPORT_RULES_FACT: str = (
    "worker_done.json 의 changed_files 는 git diff --name-only main...HEAD 결과 그대로"
    "(이전 시도 커밋 포함 main 대비 누적) 적되, 손으로 적지 말고"
    " python3 scripts/orca_run_verification.py --capsule <capsule> --report <report> 로"
    " 채우며, verification 의 각 command 는 그대로 셸에서 실행 가능한 한 줄로 적고"
    " (x20) 같은 꼬리말을 붙이지 않으며, 각 항목의 exit_code 와 통과·실패·건너뜀 건수는"
    " 실행기 출력에서 나온 값을 고치지 않고 그대로 옮긴다."
)


# 재작업 Capsule 에 항상 붙는 요구 변경 고정 문구.
REWORK_SCOPE_PRESERVATION_FACT: str = (
    "반려 사유로 표시하지 않은 부분은 그대로 두고, 합격 기준 목록은 이전 시도와 동일하다."
)


def _format_ground_truth(extra_facts: list[str]) -> str:
    """기본 사실 뒤에 Intent 가 주입한 사실을 덧붙입니다.

    코디네이터가 이미 확인한 경계 조건을 사실로 못박지 않으면 워커가 같은
    것을 다시 조사하거나, 조사하지 않고 잘못된 가정으로 고칩니다.
    """
    lines = []
    for fact, evidence in BASE_GROUND_TRUTH:
        lines.append(f'  - fact: "{_escape(fact)}"')
        lines.append(f'    evidence: "{_escape(evidence)}"')
        lines.append("    recheck: false")
    for fact in extra_facts:
        lines.append(f'  - fact: "{_escape(fact)}"')
        lines.append('    evidence: "코디네이터 확인 사실"')
        lines.append("    recheck: false")
    return "\n".join(lines)


def _format_common_rule_exclusions_block(exclusions: list[dict[str, str]]) -> str:
    if not exclusions:
        return ""
    lines = [f"{COMMON_RULE_EXCLUSION_FIELD}:"]
    for item in exclusions:
        lines.append(f'  - rule: "{_escape(item["rule"])}"')
        lines.append(f'    label: "{_escape(item.get("label", ""))}"')
        lines.append(f'    reason: "{_escape(item.get("reason", ""))}"')
    return "\n".join(lines) + "\n\n"


def _emit_common_rule_warnings(warnings: list[str]) -> None:
    for warning in warnings:
        sys.stderr.write(warning if warning.endswith("\n") else warning + "\n")


def _escape(text: str) -> str:
    return str(text).replace("\\", "\\\\").replace('"', '\\"')


def _attach_tdd_review_item(items: list[dict[str, str]]) -> list[dict[str, str]]:
    """tdd: required 의 리뷰 체크리스트 항목을 중복 없이 붙입니다.

    리뷰 Capsule 의 체크리스트 id 가 빌더 Capsule 과 같아야 Level 1 게이트 5 가
    통과하므로, 리뷰 Intent 작성자가 그대로 옮길 수 있게 빌더 Capsule 에 둡니다.
    """
    existing_ids = {str(item.get("id", "")).strip() for item in items if isinstance(item, dict)}
    if TDD_REVIEW_ITEM_ID in existing_ids:
        return list(items)
    return [*items, dict(TDD_REVIEW_ITEM)]


# 서비스 핵심 업종 범위. AGENTS.md 1장의 4개 업종(파견·경비·위생관리·유료직업소개)이
# 과업 우선순위의 기준이므로, 구현·조사 Intent 는 대상 업종 범위를 밝혀야 합니다.
# 2026-12-08 에 차단 공고 전체 빈도로 기술용역·폐기물·정보통신 과업을 배정했다가
# 사용자 지적으로 중단한 일이 반복되어, 문서 조항이 아니라 종료 코드로 강제합니다.
INDUSTRY_SCOPE_FIELD = "industry_scope"
INDUSTRY_SCOPE_CORE = "core4"
INDUSTRY_SCOPE_REQUIRED_ROLES = frozenset({"builder", "investigator"})
INDUSTRY_SCOPE_PREFIXES = ("all(", "other(")
CORE_INDUSTRIES = ("파견", "경비", "위생관리", "유료직업소개")


def is_operational_intent_path(intent_path: Path) -> bool:
    """코디네이터가 실제 Task 를 만드는 운영 Intent 폴더(.orca/intents/)인지 봅니다."""
    parts = intent_path.resolve().parts
    return any(parts[i] == ".orca" and parts[i + 1] == "intents" for i in range(len(parts) - 1))


def resolve_industry_scope(intent: dict[str, Any], *, required: bool = False) -> str:
    """Intent 의 industry_scope 를 검증하고 Capsule 에 적을 값을 반환합니다.

    허용 값은 core4, all(<사유>), other(<사유>) 세 형태입니다. required 이면
    builder 와 investigator 는 키가 없을 때 거부합니다. create·expand 는 운영
    Intent 폴더(.orca/intents/)의 Intent 에 required 를 겁니다. 값이 있으면
    폴더와 관계없이 형식을 검사합니다.
    """
    raw = intent.get(INDUSTRY_SCOPE_FIELD)
    role = str(intent.get("role") or "builder").strip()
    if raw is None or not str(raw).strip():
        if required and role in INDUSTRY_SCOPE_REQUIRED_ROLES:
            raise ValueError(
                "industry_scope 가 없습니다. 서비스 핵심 4개 업종("
                + "·".join(CORE_INDUSTRIES)
                + ")이 과업 우선순위의 기준입니다(AGENTS.md 1장). "
                "core4, all(<4개 업종에도 적용되는 이유>), other(<사용자 승인 근거>) 중 하나를 적으십시오."
            )
        return ""
    value = str(raw).strip()
    if value == INDUSTRY_SCOPE_CORE:
        return value
    for prefix in INDUSTRY_SCOPE_PREFIXES:
        if value.startswith(prefix) and value.endswith(")"):
            if value[len(prefix) : -1].strip():
                return value
            raise ValueError(f"industry_scope: {prefix}<사유>) 의 사유가 비어 있습니다.")
    raise ValueError(
        f"industry_scope 값이 올바르지 않습니다: {value!r}. "
        "허용 값은 'core4', 'all(<사유>)', 'other(<사유>)' 입니다."
    )


def format_tdd_value(mode: str, reason: str = "") -> str:
    """Capsule 에 적을 tdd 단일값을 만듭니다."""
    if mode == "exempt":
        return f"{TDD_EXEMPT_PREFIX}{reason})"
    return mode


def resolve_tdd(intent: dict[str, Any]) -> tuple[str, str]:
    """Intent 의 tdd 값을 검증하고 (mode, exempt_reason) 을 반환합니다.

    허용 값은 required 와 exempt(<사유>) 두 형태뿐입니다. 키가 없으면
    (unspecified, "") 을 반환해 아무것도 붙이지 않습니다(하위 호환). 그 밖의
    값은 ValueError 로 거부하며 cmd_expand 가 종료 코드 2 로 바꿉니다.
    """
    raw = intent.get(TDD_FIELD)
    if raw is None:
        return TDD_UNSPECIFIED, ""
    value = str(raw).strip()
    role = str(intent.get("role") or "builder").strip()
    if value == TDD_REQUIRED:
        if role in TDD_ROLES_DENIED_REQUIRED:
            raise ValueError(
                f"tdd: required 는 {role} 역할 Intent 에 쓸 수 없습니다. "
                "시험 증명은 구현을 바꾸는 builder Task 의 요구입니다."
            )
        return TDD_REQUIRED, ""
    if value.startswith(TDD_EXEMPT_PREFIX) and value.endswith(")"):
        reason = value[len(TDD_EXEMPT_PREFIX) : -1].strip()
        if reason:
            return "exempt", reason
        raise ValueError("tdd: exempt(<사유>) 의 사유가 비어 있습니다.")
    raise ValueError(
        f"tdd 값이 올바르지 않습니다: {value!r}. 허용 값은 'required' 또는 'exempt(<사유>)' 입니다."
    )


def parse_intent(text: str) -> dict[str, Any]:
    """Task Intent YAML 을 정규식 기반으로 파싱합니다."""
    result: dict[str, Any] = {
        "schema": "ORCA_TASK_INTENT_V1",
        "role": "builder",
        "objective": "",
        "cause": "",
        "scope": [],
        "read_scope": [],
        "preserve_behavior": [],
        "acceptance": [],
        "counterexamples": [],
        "design_decisions": [],
        "constraints": [],
        "exclude_common_rules": [],
        "suggestions": [],
        "escalate_when": [],
        "risk": "medium",
        "context": "",
        "ground_truth": [],
        "required_change": [],
        "review_checklist": [],
        "shared_resources": [],
        "verification_commands": [],
        "tests_modifiable": [],
    }

    lines = text.splitlines()
    total_lines = len(lines)
    i = 0

    while i < total_lines:
        line = lines[i]
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            i += 1
            continue

        # review_checklist 특별 처리
        if re.match(r"^review_checklist:\s*(?:#.*)?$", stripped):
            checklist: list[dict[str, str]] = []
            i += 1
            current_item: dict[str, str] = {}
            while i < total_lines:
                raw_sub = lines[i]
                if raw_sub and not raw_sub[0].isspace() and not raw_sub.startswith("#"):
                    break
                sub_stripped = raw_sub.strip()
                if not sub_stripped or sub_stripped.startswith("#"):
                    i += 1
                    continue

                if sub_stripped.startswith("- "):
                    if current_item:
                        checklist.append(current_item)
                        current_item = {}
                    sub_content = sub_stripped[2:].strip()
                    m = re.match(r"^([a-z_]+):\s*(.*)$", sub_content)
                    if m:
                        k, v = m.group(1), _strip_matching_quotes(m.group(2))
                        current_item[k] = v
                else:
                    m = re.match(r"^([a-z_]+):\s*(.*)$", sub_stripped)
                    if m:
                        k, v = m.group(1), _strip_matching_quotes(m.group(2))
                        current_item[k] = v
                i += 1

            if current_item:
                checklist.append(current_item)
            result["review_checklist"] = checklist
            continue

        # constraints 특별 처리
        if re.match(r"^constraints:\s*(?:\[\]\s*)?(?:#.*)?$", stripped):
            if re.match(r"^constraints:\s*\[\]\s*(?:#.*)?$", stripped):
                result["constraints"] = []
                i += 1
                continue
            constraints: list[Any] = []
            i += 1
            current_constraint: dict[str, str] = {}
            while i < total_lines:
                raw_sub = lines[i]
                if raw_sub and not raw_sub[0].isspace() and not raw_sub.startswith("#"):
                    break
                sub_stripped = raw_sub.strip()
                if not sub_stripped or sub_stripped.startswith("#"):
                    i += 1
                    continue

                if sub_stripped.startswith("- "):
                    if current_constraint:
                        constraints.append(current_constraint)
                        current_constraint = {}
                    sub_content = sub_stripped[2:].strip()
                    dash_indent = len(raw_sub) - len(raw_sub.lstrip())
                    key_indent = dash_indent + 2
                    m = re.match(r"^([a-z_]+):\s*(.*)$", sub_content)
                    if m:
                        k, v = m.group(1), m.group(2).strip()
                        if v in (">", "|", ">-", "|-"):
                            i += 1
                            parts: list[str] = []
                            while i < total_lines:
                                raw_cont = lines[i]
                                if not raw_cont.strip():
                                    i += 1
                                    continue
                                cont_indent = len(raw_cont) - len(raw_cont.lstrip())
                                if cont_indent <= key_indent:
                                    break
                                parts.append(raw_cont.strip())
                                i += 1
                            current_constraint[k] = " ".join(parts).strip()
                            continue
                        current_constraint[k] = _strip_matching_quotes(v)
                    else:
                        constraints.append(_strip_matching_quotes(sub_content))
                else:
                    key_indent = len(raw_sub) - len(raw_sub.lstrip())
                    m = re.match(r"^([a-z_]+):\s*(.*)$", sub_stripped)
                    if m:
                        k, v = m.group(1), m.group(2).strip()
                        if v in (">", "|", ">-", "|-"):
                            i += 1
                            parts = []
                            while i < total_lines:
                                raw_cont = lines[i]
                                if not raw_cont.strip():
                                    i += 1
                                    continue
                                cont_indent = len(raw_cont) - len(raw_cont.lstrip())
                                if cont_indent <= key_indent:
                                    break
                                parts.append(raw_cont.strip())
                                i += 1
                            current_constraint[k] = " ".join(parts).strip()
                            continue
                        current_constraint[k] = _strip_matching_quotes(v)
                i += 1

            if current_constraint:
                constraints.append(current_constraint)
            result["constraints"] = constraints
            continue

        # exclude_common_rules 특별 처리
        if re.match(r"^exclude_common_rules:\s*(?:\[\]\s*)?(?:#.*)?$", stripped):
            if re.match(r"^exclude_common_rules:\s*\[\]\s*(?:#.*)?$", stripped):
                result["exclude_common_rules"] = []
                i += 1
                continue
            exclusions: list[Any] = []
            i += 1
            current_exclusion: dict[str, str] = {}
            while i < total_lines:
                raw_sub = lines[i]
                if raw_sub and not raw_sub[0].isspace() and not raw_sub.startswith("#"):
                    break
                sub_stripped = raw_sub.strip()
                if not sub_stripped or sub_stripped.startswith("#"):
                    i += 1
                    continue

                if sub_stripped.startswith("- "):
                    if current_exclusion:
                        exclusions.append(current_exclusion)
                        current_exclusion = {}
                    sub_content = sub_stripped[2:].strip()
                    dash_indent = len(raw_sub) - len(raw_sub.lstrip())
                    key_indent = dash_indent + 2
                    m = re.match(r"^([a-z_]+):\s*(.*)$", sub_content)
                    if m:
                        k, v = m.group(1), m.group(2).strip()
                        if v in (">", "|", ">-", "|-"):
                            i += 1
                            parts: list[str] = []
                            while i < total_lines:
                                raw_cont = lines[i]
                                if not raw_cont.strip():
                                    i += 1
                                    continue
                                cont_indent = len(raw_cont) - len(raw_cont.lstrip())
                                if cont_indent <= key_indent:
                                    break
                                parts.append(raw_cont.strip())
                                i += 1
                            current_exclusion[k] = " ".join(parts).strip()
                            continue
                        current_exclusion[k] = _strip_matching_quotes(v)
                    else:
                        exclusions.append(_strip_matching_quotes(sub_content))
                else:
                    key_indent = len(raw_sub) - len(raw_sub.lstrip())
                    m = re.match(r"^([a-z_]+):\s*(.*)$", sub_stripped)
                    if m:
                        k, v = m.group(1), m.group(2).strip()
                        if v in (">", "|", ">-", "|-"):
                            i += 1
                            parts = []
                            while i < total_lines:
                                raw_cont = lines[i]
                                if not raw_cont.strip():
                                    i += 1
                                    continue
                                cont_indent = len(raw_cont) - len(raw_cont.lstrip())
                                if cont_indent <= key_indent:
                                    break
                                parts.append(raw_cont.strip())
                                i += 1
                            current_exclusion[k] = " ".join(parts).strip()
                            continue
                        current_exclusion[k] = _strip_matching_quotes(v)
                i += 1

            if current_exclusion:
                exclusions.append(current_exclusion)
            result["exclude_common_rules"] = exclusions
            continue

        # shared_resources 특별 처리
        if re.match(r"^shared_resources:\s*(?:#.*)?$", stripped):
            shared_res: list[Any] = []
            i += 1
            current_res: dict[str, str] = {}
            while i < total_lines:
                raw_sub = lines[i]
                if raw_sub and not raw_sub[0].isspace() and not raw_sub.startswith("#"):
                    break
                sub_stripped = raw_sub.strip()
                if not sub_stripped or sub_stripped.startswith("#"):
                    i += 1
                    continue

                if sub_stripped.startswith("- "):
                    if current_res:
                        shared_res.append(current_res)
                        current_res = {}
                    sub_content = sub_stripped[2:].strip()
                    m = re.match(r"^([a-z_]+):\s*(.*)$", sub_content)
                    if m:
                        k, v = m.group(1), _strip_matching_quotes(m.group(2))
                        current_res[k] = v
                    else:
                        shared_res.append(_strip_matching_quotes(sub_content))
                else:
                    m = re.match(r"^([a-z_]+):\s*(.*)$", sub_stripped)
                    if m:
                        k, v = m.group(1), _strip_matching_quotes(m.group(2))
                        current_res[k] = v
                i += 1

            if current_res:
                shared_res.append(current_res)
            result["shared_resources"] = shared_res
            continue

        # 최상위 키: 값 파싱
        match = re.match(r"^([a-z_]+):\s*(.*)$", stripped)
        if match:
            key = match.group(1)
            val = match.group(2).strip()

            if key in (
                "scope",
                "read_scope",
                "preserve_behavior",
                "acceptance",
                "counterexamples",
                "design_decisions",
                "suggestions",
                "escalate_when",
                "ground_truth",
                "required_change",
                "required_write_files",
                "deps",
                "target_tasks",
                "verification_commands",
                "tests_modifiable",
            ):
                items: list[str] = []
                if val and val != "[]":
                    items.append(_strip_matching_quotes(val))
                i += 1
                while i < total_lines:
                    raw_sub = lines[i]
                    if raw_sub and not raw_sub[0].isspace() and not raw_sub.startswith("#"):
                        break
                    sub_stripped = raw_sub.strip()
                    if sub_stripped and sub_stripped.startswith("- "):
                        item_val = sub_stripped[2:].strip()
                        if item_val in (">", "|", ">-", "|-"):
                            dash_indent = len(raw_sub) - len(raw_sub.lstrip())
                            i += 1
                            parts: list[str] = []
                            while i < total_lines:
                                raw_cont = lines[i]
                                if not raw_cont.strip():
                                    i += 1
                                    continue
                                cont_indent = len(raw_cont) - len(raw_cont.lstrip())
                                if cont_indent <= dash_indent:
                                    break
                                parts.append(raw_cont.strip())
                                i += 1
                            items.append(" ".join(parts))
                            continue
                        items.append(_strip_matching_quotes(item_val))
                    i += 1
                result[key] = items
                continue

            if val in (">", "|", ">-", "|-"):
                folded_lines: list[str] = []
                i += 1
                while i < total_lines:
                    raw_sub = lines[i]
                    if raw_sub and not raw_sub[0].isspace() and not raw_sub.startswith("#"):
                        break
                    sub_stripped = raw_sub.strip()
                    if sub_stripped and not sub_stripped.startswith("#"):
                        folded_lines.append(sub_stripped)
                    i += 1
                result[key] = " ".join(folded_lines).strip()
                continue

            # 일반 단일값
            clean_val = _strip_matching_quotes(re.sub(r"\s+#.*$", "", val))
            result[key] = clean_val
            i += 1
            continue

        i += 1

    if not result.get("cause") and result.get("root_cause"):
        result["cause"] = result["root_cause"]

    for item in result.get("scope", []):
        validate_contained_path(item, field_name="scope")
    for item in result.get("read_scope", []):
        validate_contained_path(item, field_name="read_scope")
    for item in result.get("required_write_files", []):
        validate_contained_path(item, field_name="required_write_files")
    for item in result.get("tests_modifiable", []):
        validate_contained_path(item, field_name="tests_modifiable")
    if result.get("report_path"):
        validate_contained_path(result["report_path"], field_name="report_path")
    if TIME_BUDGET_FIELD in result:
        result[TIME_BUDGET_FIELD] = parse_time_budget_minutes(result[TIME_BUDGET_FIELD])

    return result


BUILDER_FIELD_LABELS: dict[str, str] = {
    "cause": "원인(cause)",
    "preserve_behavior": "지켜야 할 동작(preserve_behavior)",
    "acceptance": "합격 기준(acceptance)",
    "constraints": "이유가 붙은 제약(constraints)",
}

_PLACEHOLDER_TEXTS = frozenset(
    {
        "todo",
        "tbd",
        "n/a",
        "na",
        "none",
        "null",
        "placeholder",
        "xxx",
        "...",
        "미정",
        "미기재",
        "작성 예정",
        "추후 작성",
        "추후 기재",
        "채운다",
        "작성한다",
        "테스트 통과",
        "규칙 검증 통과",
        "작업 목표 미지정",
        "(작업 목표 참조)",
        "구체적 완료 조건 및 기능/성능 만족 기준",
        "요구되는 구체적 코드 또는 문서 변경 사항",
        "요구되는 구체적 코드 또는 문서 변경 사항 1",
        "확정된 운영 지표 또는 아키텍처 사실",
        "예시",
        "샘플",
        "기본 문구",
        "자리표시",
        "원인",
        "지켜야 할 동작",
        "합격 기준",
        "제약",
        "이유",
        "제안",
        "지금 동작이 잘못된 원인을 사실로 적습니다. 구현 방법은 적지 않습니다",
        "이번 변경으로 깨지면 안 되는 기존 동작을 적습니다",
        "지켜야 하는 제약을 적습니다",
        "그 제약이 필요한 이유를 적습니다",
        "구현 방법에 대한 참고 제안을 선택적으로 적습니다",
        "요구되는 구체적 코드 또는 문서 변경 사항 2",
    }
)


def _is_placeholder_text(value: Any) -> bool:
    if not isinstance(value, str):
        return True
    text = " ".join(value.split()).strip().strip("\"'`")
    if len(text) < 2 or not re.search(r"[0-9A-Za-z가-힣]", text):
        return True
    normalized = text.rstrip(".!?。").strip().lower()
    if normalized in _PLACEHOLDER_TEXTS:
        return True
    return any(
        normalized.startswith(prefix)
        for prefix in (
            "todo",
            "tbd",
            "placeholder",
            "작성 예정",
            "추후 작성",
            "추후 기재",
            "미정",
            "미기재",
            "작성 필요",
            "기재 필요",
        )
    )


def validate_builder_intent(intent: dict[str, Any]) -> list[str]:
    """새 빌더 Intent 의 필수 칸과 이유 있는 제약을 검사합니다."""
    role = str(intent.get("role") or "builder").strip()
    if role != "builder":
        return []
    problems: list[str] = []
    cause = intent.get("cause")
    if _is_placeholder_text(cause):
        problems.append(
            f"{BUILDER_FIELD_LABELS['cause']} 칸이 비어 있거나 뜻 없는 자리표시 문장입니다"
        )
    for field in ("preserve_behavior", "acceptance"):
        items = intent.get(field)
        if not isinstance(items, list) or not items:
            problems.append(
                f"{BUILDER_FIELD_LABELS[field]} 칸이 비어 있거나 뜻 없는 자리표시 문장입니다"
            )
            continue
        if any(_is_placeholder_text(str(item)) for item in items):
            problems.append(f"{BUILDER_FIELD_LABELS[field]} 칸에 뜻 없는 자리표시 문장이 있습니다")
    constraints = intent.get("constraints")
    if constraints is not None:
        if not isinstance(constraints, list):
            problems.append(f"{BUILDER_FIELD_LABELS['constraints']} 칸은 목록이어야 합니다")
        else:
            for index, item in enumerate(constraints, 1):
                if isinstance(item, dict):
                    constraint_text = (
                        item.get("constraint") or item.get("rule") or item.get("text") or ""
                    )
                    reason_text = item.get("reason") or ""
                elif isinstance(item, str):
                    if "::" in item:
                        constraint_text, reason_text = item.split("::", 1)
                    elif " — " in item:
                        constraint_text, reason_text = item.split(" — ", 1)
                    else:
                        constraint_text, reason_text = item, ""
                else:
                    constraint_text, reason_text = "", ""
                if _is_placeholder_text(str(constraint_text)) or _is_placeholder_text(
                    str(reason_text)
                ):
                    problems.append(
                        f"{BUILDER_FIELD_LABELS['constraints']} {index}번째 항목에 "
                        "제약 문장이나 이유(reason)가 비어 있거나 뜻 없는 자리표시 문장입니다"
                    )
    return problems


_NONE_DECLARATION_RE = re.compile(r"^none\b\s*(?P<rest>.*)$", re.IGNORECASE | re.DOTALL)


_CONTENTLESS_REPORT_TEXTS = frozenset(
    {
        "없음",
        "없다",
        "해당없음",
        "해당사항없음",
        "사유",
        "이유",
        "reason",
    }
)


def _is_contentless_report_text(value: str) -> bool:
    """자리표시이거나 양식 문구·"해당 없음"처럼 내용이 없는 값인지 봅니다."""
    remainder = value
    while (stripped := re.sub(r"<[^<>]*>", "", remainder)) != remainder:
        remainder = stripped
    key = re.sub(r"[\W_]+", "", remainder).lower()
    return not key or key in _CONTENTLESS_REPORT_TEXTS or _is_placeholder_text(value)


def _intent_items(intent: dict[str, Any], field: str) -> list[str]:
    """Intent 목록 칸을 문자열 목록으로 읽습니다. 접은 문단(`>`)은 한 항목입니다."""
    raw = intent.get(field) or []
    if isinstance(raw, str):
        raw = [raw]
    return [str(item).strip() for item in raw if str(item).strip()]


def _report_contract_item_problem(item: str, *, allow_none: bool) -> str:
    """합격 기준·반례·설계 결정 항목 하나가 뜻 있는 값인지 봅니다."""
    text = re.sub(r"(^|\s+)#.*$", "", item).strip().strip("\"'`").strip()
    if text.startswith("[") and text.endswith("]"):
        return "한 줄 배열 대신 '- ' 블록 목록으로 적으십시오"
    match = _NONE_DECLARATION_RE.match(text)
    if match:
        if not allow_none:
            return "none 선언은 쓸 수 없습니다"
        rest = match.group("rest").rstrip(" .")
        if not (rest.startswith("(") and rest.endswith(")")) or _is_contentless_report_text(
            rest[1:-1]
        ):
            return "none(<이유>) 의 이유가 비어 있습니다. none(<이유>) 에 실제 이유를 적으십시오"
        return ""
    if _is_contentless_report_text(text):
        problem = "비어 있거나 뜻 없는 자리표시 문장입니다"
        if allow_none:
            problem += ". 해당이 없으면 none(<이유>) 에 실제 이유를 적으십시오"
        return problem
    return ""


def validate_report_contract_intent(intent: dict[str, Any]) -> list[str]:
    """운영 builder Intent 의 합격 기준·반례·설계 결정 필수 칸을 검사합니다."""
    if str(intent.get("role") or "builder").strip() != "builder":
        return []
    rules = [
        (
            "acceptance",
            False,
            "완료를 판정할 수 있는 기준을 '- ' 목록으로 한 줄에 하나씩 적으십시오",
        ),
        (
            "counterexamples",
            True,
            "하면 안 되는 결과나 경계 사례를 '- ' 목록으로 한 줄에 하나씩 적고, "
            "해당이 없으면 none(<이유>) 를 적으십시오",
        ),
    ]
    if str(intent.get("risk") or "").strip().lower() == "high":
        rules.append(
            (
                "design_decisions",
                True,
                "착수 전에 사용자와 정한 설계 결정을 '- ' 목록으로 적고, "
                "물을 것이 없었으면 none(<이유>) 를 적으십시오",
            )
        )
    problems: list[str] = []
    for field, allow_none, guide in rules:
        items = _intent_items(intent, field)
        if not items:
            problems.append(f"{field} 칸이 비어 있습니다. {guide}")
            continue
        for index, item in enumerate(items, 1):
            reason = _report_contract_item_problem(item, allow_none=allow_none)
            if reason:
                problems.append(f"{field} {index}번째 항목: {reason}. {guide}")
    return problems


def resolve_intent_deps(intent: dict[str, Any]) -> str | None:
    """Intent 에서 대상/선행 Task ID 를 추출하여 JSON 배열 문자열로 반환합니다.

    리뷰 Intent 의 target_task(또는 target_task_id, builder_task 등)나
    일반 Intent 의 deps 필드로부터 선행 Task 의존성을 도출합니다.
    """
    raw = (
        intent.get("target_task")
        or intent.get("target_task_id")
        or intent.get("builder_task")
        or intent.get("builder_task_id")
        or intent.get("target_tasks")
        or intent.get("deps")
    )
    if not raw:
        return None
    if isinstance(raw, list):
        items = [str(x).strip() for x in raw if str(x).strip()]
        return json.dumps(items) if items else None
    cleaned = str(raw).strip()
    if cleaned.startswith("[") and cleaned.endswith("]"):
        try:
            parsed = json.loads(cleaned)
            if isinstance(parsed, list):
                items = [str(x).strip() for x in parsed if str(x).strip()]
                return json.dumps(items) if items else None
        except Exception:  # nosec B110 - JSON 배열 파싱 실패는 정상 흐름이라 무시합니다  # noqa: S110
            pass
    return json.dumps([cleaned]) if cleaned else None


def intent_review_target(intent: dict[str, Any]) -> str:
    """리뷰 Intent 가 가리키는 원 빌더 Task ID 를 하나 골라 돌려줍니다.

    리뷰 회차 상한을 원 빌더 기준으로 세려면 새 Capsule 에 그 대상이 남아야
    합니다. target_task 계열 필드가 있으면 그것을, 없으면 deps 첫 항목을 씁니다.
    """
    raw = (
        intent.get("target_task")
        or intent.get("target_task_id")
        or intent.get("builder_task")
        or intent.get("builder_task_id")
        or intent.get("target_tasks")
        or intent.get("deps")
    )
    if isinstance(raw, list):
        candidates = [str(item).strip() for item in raw]
    else:
        cleaned = str(raw or "").strip()
        candidates = [cleaned]
        if cleaned.startswith("[") and cleaned.endswith("]"):
            try:
                parsed = json.loads(cleaned)
            except (TypeError, ValueError):
                parsed = None
            if isinstance(parsed, list):
                candidates = [str(item).strip() for item in parsed]
    for candidate in candidates:
        if candidate:
            return candidate
    return ""


# ---------------------------------------------------------------------------
# Intent -> Capsule 확장
# ---------------------------------------------------------------------------


def role_default_report_path(capsule_dir: str, role: str | None) -> str:
    """역할별 기본 보고 경로를 정합니다.

    리뷰어는 review_done.json, 그 밖의 역할은 worker_done.json 입니다. Capsule
    생성 경로와 기동 고지 경로가 같은 기준을 쓰도록 한 곳에 모읍니다.
    2026-09-21 고지가 리뷰어에게도 worker_done.json 을 가리켜 리뷰어 세 대가
    보고서를 잘못된 경로에 썼습니다. 그 원인을 여기서 막습니다.
    """
    filename = "review_done.json" if role == "reviewer" else "worker_done.json"
    base = str(capsule_dir).rstrip("/")
    if not base or base == ".":
        return filename
    return f"{base}/{filename}"


DEFAULT_ESCALATE_WHEN: tuple[str, ...] = (
    "allowed_write_files 범위를 벗어난 파일 수정이 필요한 경우",
    "ground_truth와 실제 코드/동작이 충돌하는 경우",
    "새로운 외부 패키지/의존성 추가가 필요한 경우",
    "DB 스키마 변경 또는 데이터 삭제가 필요한 경우",
    "테스트 실패 원인이 Task 범위 밖의 레거시 결함인 경우",
)


def _indent_folded(text: str) -> str:
    lines = [line.strip() for line in str(text).splitlines() if line.strip()]
    if not lines:
        return ""
    return "\n".join(f"  {line}" for line in lines)


def _format_intent_spec_block(intent: dict[str, Any], role: str) -> str:
    blocks: list[str] = []
    cause = str(intent.get("cause") or intent.get("root_cause") or "").strip()
    if cause:
        blocks.append("cause: >\n" + _indent_folded(cause))
    preserve_behavior = [
        str(item).strip() for item in intent.get("preserve_behavior", []) if str(item).strip()
    ]
    if preserve_behavior:
        blocks.append("preserve_behavior:\n" + _format_yaml_list(preserve_behavior))
    for field in ("counterexamples", "design_decisions"):
        items = _intent_items(intent, field)
        if items:
            blocks.append(f"{field}:\n" + _format_yaml_list(items))
    constraints = intent.get("constraints") or []
    if isinstance(constraints, list) and constraints:
        lines = ["constraints:"]
        for item in constraints:
            if isinstance(item, dict):
                constraint_text = (
                    item.get("constraint") or item.get("rule") or item.get("text") or ""
                )
                reason_text = item.get("reason") or ""
            elif isinstance(item, str):
                if "::" in item:
                    constraint_text, reason_text = item.split("::", 1)
                elif " — " in item:
                    constraint_text, reason_text = item.split(" — ", 1)
                else:
                    constraint_text, reason_text = item, ""
            else:
                constraint_text, reason_text = "", ""
            lines.append(f'  - constraint: "{_escape(str(constraint_text).strip())}"')
            lines.append(f'    reason: "{_escape(str(reason_text).strip())}"')
        blocks.append("\n".join(lines))
    suggestions = [str(item).strip() for item in intent.get("suggestions", []) if str(item).strip()]
    if role == "builder" or suggestions:
        lines = ["suggestions:"]
        for item in suggestions:
            lines.append(f'  - "{_escape(item)}"')
        blocks.append("\n".join(lines))
    return ("\n\n".join(blocks) + "\n\n") if blocks else ""


def _format_escalate_when(intent: dict[str, Any]) -> str:
    custom = [str(item).strip() for item in intent.get("escalate_when", []) if str(item).strip()]
    items = list(dict.fromkeys(list(DEFAULT_ESCALATE_WHEN) + custom))
    return _format_yaml_list(items)


_COMMON_RULE_DIAGNOSTICS: contextvars.ContextVar[dict[str, Any] | None] = contextvars.ContextVar(
    "orca_common_rule_diagnostics", default=None
)


def expand_intent_to_capsule(
    intent: dict[str, Any],
    task_id: str | None = None,
    run_id: str = DEFAULT_RUN_ID,
    capsule_path: str | Path | None = None,
) -> str:
    """Task Intent 를 규약 준수 ORCA_TASK_CAPSULE_V2 로 확장합니다."""
    if task_id is None:
        task_id = intent.get("task_id") or f"task_{uuid.uuid4().hex[:12]}"

    if intent.get("_report_contract_required"):
        contract_problems = validate_report_contract_intent(intent)
        if contract_problems:
            raise ValueError("; ".join(contract_problems))

    exclusion_problems = validate_common_rule_exclusions(intent)
    if exclusion_problems:
        raise ValueError(
            f"{COMMON_RULE_EXCLUSION_FIELD} 칸이 올바르지 않습니다: "
            + "; ".join(exclusion_problems)
        )
    exclusions = normalize_common_rule_exclusions(intent)
    excluded_rule_ids = frozenset(item["rule"] for item in exclusions)
    rule_warnings: list[str] = []

    role = intent.get("role", "builder")
    is_reviewer = role == "reviewer"

    time_budget_minutes = resolve_time_budget_minutes(intent, role)

    # TDD 증명 요구. tdd 키가 없으면 아무것도 붙이지 않고 unspecified 로 남깁니다.
    tdd_mode, tdd_reason = resolve_tdd(intent)
    tdd_value = format_tdd_value(tdd_mode, tdd_reason)
    industry_scope = resolve_industry_scope(
        intent, required=bool(intent.get("_industry_scope_required"))
    )

    # Reviewer 인 경우 review_checklist 필수 검증 (결함 3 해결)
    review_checklist = intent.get("review_checklist", [])
    if tdd_mode == TDD_REQUIRED:
        review_checklist = _attach_tdd_review_item(review_checklist)
    if is_reviewer and not review_checklist:
        raise ValueError("리뷰어(reviewer) Intent 에는 review_checklist 가 1개 이상 필요합니다.")

    objective = intent.get("objective") or "(작업 목표 미지정)"
    context = intent.get("context", "")
    risk = intent.get("risk", "medium")
    scope = intent.get("scope", [])
    acceptance = intent.get("acceptance", [])

    why_now = context if context else f"위험도 {risk} 작업. {role} 역할 수행."

    # 쓰기 범위와 읽기 범위 분리 (결함 2 해결: 읽기 범위는 쓰기 범위의 진상위집합)
    # 리뷰어는 판정만 하므로 쓰기 범위가 없습니다. scope 는 검토 대상이라 읽기로만
    # 갑니다. 예전에는 scope 가 그대로 쓰기 범위가 되어 리뷰어에게 검토 대상을
    # 고칠 권한이 열렸습니다.
    if is_reviewer:
        write_files: list[str] = []
    else:
        write_files = list(scope) if scope else ["src/...", "tests/..."]

    for path_item in write_files:
        validate_contained_path(path_item, field_name="scope")

    # required_write_files: Intent scope 또는 required_write_files 에서 도출
    if is_reviewer:
        required_write_files: list[str] = []
    else:
        raw_req_write = intent.get("required_write_files")
        if raw_req_write is not None and isinstance(raw_req_write, list):
            required_write_files = [str(item) for item in raw_req_write if str(item).strip()]
        elif intent.get("scope"):
            required_write_files = list(intent["scope"])
        else:
            required_write_files = ["src/...", "tests/..."]

    for item in required_write_files:
        validate_contained_path(item, field_name="required_write_files")

    # required_write_files 가 allowed_write_files 의 부분집합인지 엄격 검증
    excess_req = write_scope_excess(required_write_files, write_files)
    if excess_req:
        raise ValueError(
            f"required_write_files 는 allowed_write_files 의 부분집합이어야 합니다 (초과 항목: {', '.join(excess_req)})"
        )

    # 기존 시험을 고칠 수 있다고 선언한 파일. 쓰기 범위 밖 선언은 등록 단계에서 거부합니다.
    tests_modifiable = [
        str(item) for item in intent.get("tests_modifiable", []) if str(item).strip()
    ]
    for item in tests_modifiable:
        validate_contained_path(item, field_name="tests_modifiable")
    excess_tests = write_scope_excess(tests_modifiable, write_files)
    if excess_tests:
        raise ValueError(
            f"tests_modifiable 은 allowed_write_files 의 부분집합이어야 합니다 (초과 항목: {', '.join(excess_tests)})"
        )

    # 읽기만 필요한 경로. 감사나 조사 작업은 대상 파일을 읽어야 하지만 고쳐서는
    # 안 됩니다. read_scope 가 없으면 대상을 scope 에 넣어야 하고 그러면 쓰기까지
    # 열려 범위 게이트가 무단 수정을 잡지 못합니다.
    extra_read = [str(item) for item in intent.get("read_scope", []) if str(item).strip()]
    for path_item in extra_read:
        validate_contained_path(path_item, field_name="read_scope")
    if is_reviewer:
        extra_read = list(scope) + extra_read

    self_capsule_str = (
        worktree_relative_capsule_path(Path(capsule_path))
        if capsule_path
        else f".orca/capsules/{task_id}/capsule.yaml"
    )
    validate_contained_path(self_capsule_str, field_name="capsule_path")
    reference_files = [self_capsule_str, "docs/context/CURRENT_STATE.md"]
    read_files = list(dict.fromkeys(reference_files + write_files + extra_read))

    allowed_read_formatted = _format_yaml_list(read_files)
    allowed_write_formatted = _format_yaml_list(write_files)
    required_write_formatted = _format_yaml_list(required_write_files)

    globs = [_to_glob(s) for s in list(dict.fromkeys(write_files + extra_read))]
    allowed_globs_formatted = _format_yaml_list(globs, indent="    - ")

    # required_change
    req_items = [str(item) for item in intent.get("required_change", []) if str(item).strip()]
    if not req_items:
        req_items = [objective[:120]] if objective else ["(작업 목표 참조)"]
    required_change_formatted = _format_yaml_list(req_items)

    # acceptance
    acc_items = list(acceptance) if acceptance else ["테스트 통과", "규칙 검증 통과"]
    acceptance_formatted = _format_yaml_list(acc_items)

    # artifact_paths & report_path
    default_report = role_default_report_path(f".orca/capsules/{task_id}", role)
    if is_reviewer:
        report_path = str(intent.get("report_path") or default_report)
        validate_contained_path(report_path, field_name="report_path")
        return_contract = "ORCA_REVIEW_DONE_V2"
        mode = "reviewer"
        artifact_paths_formatted = _format_yaml_list([report_path])
    else:
        report_path = str(intent.get("report_path") or default_report)
        validate_contained_path(report_path, field_name="report_path")
        return_contract = "ORCA_WORKER_DONE_V2"
        mode = intent.get("mode", "worker")
        artifact_paths_formatted = _format_yaml_list([report_path])

    # 계약 이름만 적으면 스키마를 모르는 모델이 필드명을 제 마음대로 바꿉니다.
    # 2026-08-17 측정에서 Claude 계열 워커 2대가 checklist_results 대신 checklist 를
    # 쓰고 verdict 를 객체로 냈습니다. 기계 집계가 깨지므로 필드명을 열거합니다.
    report_schema = (
        REVIEW_REPORT_SCHEMA
        if is_reviewer
        else WORKER_REPORT_SCHEMA + render_capsule_declared_schema_lines()
    )

    verification_commands = resolve_verification_commands(intent, write_files, role=role)

    extra_facts = [str(item) for item in intent.get("ground_truth", []) if str(item).strip()]
    if tdd_mode == TDD_REQUIRED and TDD_REQUIRED_FACT not in extra_facts:
        extra_facts.append(TDD_REQUIRED_FACT)
    budget_fact = (
        f"시간 예산은 {time_budget_minutes}분이다. 예산을 넘기면 현황을 보고하고 계속 진행한다."
    )
    if budget_fact not in extra_facts:
        extra_facts.append(budget_fact)
    author_facts = list(extra_facts)
    extra_facts = _inject_common_ground_truth(author_facts, role, excluded_rule_ids, rule_warnings)
    extra_facts.extend(
        fact
        for fact in _inject_builder_facts(author_facts, role, excluded_rule_ids, rule_warnings)
        if fact not in extra_facts
    )
    diagnostics = _COMMON_RULE_DIAGNOSTICS.get()
    if diagnostics is not None:
        diagnostics[COMMON_RULE_EXCLUSION_FIELD] = exclusions
        diagnostics["common_rule_warnings"] = rule_warnings
    else:
        _emit_common_rule_warnings(rule_warnings)

    review_target = intent_review_target(intent) if is_reviewer else ""
    review_target_block = (
        f'review_target_task_id: "{_escape(review_target)}"\n' if review_target else ""
    )

    capsule = CAPSULE_TEMPLATE.format(
        version=CAPSULE_VERSION,
        mode=mode,
        run_id=run_id,
        task_id=task_id,
        role=role,
        time_budget_minutes=time_budget_minutes,
        review_target_block=review_target_block,
        objective=objective,
        why_now=why_now,
        intent_spec_block=_format_intent_spec_block(intent, role),
        tdd=tdd_value,
        industry_scope=_escape(industry_scope),
        allowed_read_files=allowed_read_formatted,
        allowed_write_files=allowed_write_formatted,
        required_write_files=required_write_formatted,
        tests_modifiable_block=(
            f"tests_modifiable:\n{_format_yaml_list(tests_modifiable)}\n\n"
            if tests_modifiable
            else ""
        ),
        allowed_globs=allowed_globs_formatted,
        ground_truth=_format_ground_truth(extra_facts),
        exclude_common_rules_block=_format_common_rule_exclusions_block(exclusions),
        required_change=required_change_formatted,
        acceptance=acceptance_formatted,
        shared_resources=_format_shared_resources(
            resolve_shared_resources(write_files, verification_commands, intent=intent)
        ),
        verification_commands=_format_yaml_list(verification_commands),
        artifact_paths=artifact_paths_formatted,
        escalate_when_block=_format_escalate_when(intent),
        report_path=report_path,
        return_contract=return_contract,
        report_schema=report_schema,
    )

    if review_checklist:
        checklist_block = _format_review_checklist(review_checklist)
        capsule += "\n" + checklist_block + "\n"

    # 예산 검증 (char_len 사용)
    capsule_len = char_len(capsule)
    budget = COMPLEX_CAPSULE_BUDGET if risk == "high" else CAPSULE_BUDGET
    if capsule_len > budget:
        sys.stderr.write(f"경고: Capsule 크기 {capsule_len}자가 예산 {budget}자를 초과합니다.\n")

    return capsule


# ---------------------------------------------------------------------------
# 동시성 제어 및 쓰기 워커 판별 (Preflight)
# ---------------------------------------------------------------------------


def resolve_run_id(
    explicit: str | None,
    timeout: int = 10,
) -> tuple[str | None, str | None]:
    """Run ID 를 해석합니다.

    explicit 이 있고 자리표시자 DEFAULT_RUN_ID('run_auto')가 아니면 그것을 씁니다.
    그렇지 않으면 orca orchestration run-current --json 을 호출해 result.run.id 를 씁니다.
    어느 쪽도 얻지 못하면 (None, 오류메시지) 를 반환합니다.
    """
    if explicit and explicit != DEFAULT_RUN_ID:
        return explicit, None

    cmd = ["orca", "orchestration", "run-current", "--json"]
    code, stdout, stderr = _run_command(cmd, timeout=timeout)
    if code != 0:
        err_msg = stderr.strip() or stdout.strip() or "명령 실행 실패"
        return None, f"run-current 조회 실패 (종료 코드 {code}): {err_msg}"

    try:
        data = json.loads(stdout)
    except Exception as exc:
        return None, f"run-current JSON 파싱 실패: {exc}"

    run_id = None
    if isinstance(data, dict):
        if "result" in data and isinstance(data["result"], dict):
            run_obj = data["result"].get("run", {})
            if isinstance(run_obj, dict):
                run_id = run_obj.get("id")
        elif "run" in data and isinstance(data["run"], dict):
            run_id = data["run"].get("id")

    if not run_id:
        return None, "run-current 결과에서 run.id 를 찾을 수 없습니다."

    return str(run_id), None


def list_dispatched_tasks(
    run_id: str,
    timeout: int = 30,
) -> tuple[list[dict[str, Any]], str | None]:
    """orca orchestration task-list --run <run_id> --json 을 호출해 dispatched 상태의 태스크 목록과 오류 메시지를 반환합니다."""
    cmd = ["orca", "orchestration", "task-list", "--run", run_id, "--json"]
    code, stdout, stderr = _run_command(cmd, timeout=timeout)
    if code != 0:
        err_msg = stderr.strip() or stdout.strip() or "명령 실행 실패"
        return [], f"task-list 조회 실패 (종료 코드 {code}): {err_msg}"

    try:
        data = json.loads(stdout)
    except Exception as exc:
        return [], f"task-list JSON 파싱 실패: {exc}"

    if isinstance(data, dict):
        if "result" in data and isinstance(data["result"], dict):
            raw_tasks = data["result"].get("tasks", [])
        else:
            raw_tasks = data.get("tasks", [])
    elif isinstance(data, list):
        raw_tasks = data
    else:
        raw_tasks = []

    dispatched_tasks: list[dict[str, Any]] = []
    for t in raw_tasks:
        if not isinstance(t, dict):
            continue
        status = str(t.get("status", "")).lower()
        if status in ACTIVE_TASK_STATUSES:
            dispatched_tasks.append(t)

    return dispatched_tasks, None


ORCA_INTERNAL_WRITE_ROOT = ".orca/"


def _is_orca_internal_write_path(path: str) -> bool:
    """.orca/ 아래 보고서·Capsule 산출물 경로인지 판정합니다."""
    normalized = str(path).strip().replace("\\", "/")
    while normalized.startswith("./"):
        normalized = normalized[2:]
    normalized = normalized.lstrip("/")
    return normalized == ".orca" or normalized.startswith(ORCA_INTERNAL_WRITE_ROOT)


def task_has_write_scope(task_id: str, capsule_dir: Path) -> bool:
    """<capsule_dir>/<task_id>/capsule.yaml 의 allowed_write_files 로 쓰기 여부를 판정합니다.

    allowed_write_files 가 비어 있으면 읽기 전용입니다. 항목이 모두 .orca/ 아래
    보고서·Capsule 산출물뿐이면(조사·리뷰 Task) 코드나 문서를 고칠 수 없으므로
    읽기 전용으로 봅니다. .orca/ 밖 경로가 하나라도 있으면 쓰기로 셉니다.

    파일이 없거나 읽을 수 없으면 fail-closed 로 True 를 반환합니다.
    다른 Run 의 Capsule 은 이 저장소의 capsule_dir 밑에 없어서 파일 부재로
    fail-closed 쓰기로 계상되며, 이는 동시성 상한을 보수적으로 만드는 방향이라 안전합니다.
    """
    if not task_id:
        return True

    capsule_path = capsule_dir / task_id / "capsule.yaml"
    if not capsule_path.exists():
        return True

    try:
        capsule_text = load_capsule(capsule_path)
        write_files = [
            str(item).strip()
            for item in parse_capsule_list(capsule_text, "allowed_write_files")
            if str(item).strip()
        ]
    except Exception:
        return True

    if not write_files:
        return False
    return any(not _is_orca_internal_write_path(item) for item in write_files)


def check_write_concurrency(
    task_id: str,
    capsule_dir: Path,
    run_id: str | None = None,
    limit: int = MAX_CONCURRENT_WRITE_WORKERS,
    timeout: int = 30,
) -> dict[str, Any]:
    """동시 쓰기 워커 상한(기본 3)을 검사합니다."""
    # 이번 Task 가 읽기 전용인지 확인
    is_write = task_has_write_scope(task_id, capsule_dir)
    if not is_write:
        return {
            "allowed": True,
            "active_write_count": 0,
            "limit": limit,
            "occupying": [],
            "probe_error": None,
            "reason": f"Task {task_id}는 읽기 전용(allowed_write_files 가 비었거나 .orca/ 아래 산출물뿐)이므로 동시 쓰기 상한 검사를 면제합니다.",
        }

    # Run ID 해석
    resolved_run_id, run_err = resolve_run_id(run_id, timeout=timeout)
    if run_err is not None or not resolved_run_id:
        err_msg = run_err or "Run ID 해석 실패"
        return {
            "allowed": False,
            "active_write_count": 0,
            "limit": limit,
            "occupying": [],
            "probe_error": err_msg,
            "reason": f"Run ID 해석 실패로 인한 안전 거부 (fail-closed): {err_msg}",
        }

    # dispatched 태스크 목록 조회
    dispatched_tasks, probe_error = list_dispatched_tasks(run_id=resolved_run_id, timeout=timeout)
    if probe_error is not None:
        return {
            "allowed": False,
            "active_write_count": 0,
            "limit": limit,
            "occupying": [],
            "probe_error": probe_error,
            "reason": f"dispatched 태스크 목록 조회 실패로 인한 안전 거부 (fail-closed): {probe_error}",
        }

    occupying_tasks: list[str] = []
    for t in dispatched_tasks:
        other_task_id = t.get("id") or ""
        # 자기 Task 는 점유 집계에서 제외
        if other_task_id == task_id:
            continue
        if task_has_write_scope(other_task_id, capsule_dir):
            occupying_tasks.append(other_task_id or "unknown")

    active_write_count = len(occupying_tasks)
    if active_write_count >= limit:
        return {
            "allowed": False,
            "active_write_count": active_write_count,
            "limit": limit,
            "occupying": occupying_tasks,
            "probe_error": None,
            "reason": f"동시 쓰기 워커 상한({limit}개)에 도달했습니다. 현재 점유: {active_write_count}개 ({', '.join(occupying_tasks)})",
        }

    return {
        "allowed": True,
        "active_write_count": active_write_count,
        "limit": limit,
        "occupying": occupying_tasks,
        "probe_error": None,
        "reason": f"동시 쓰기 워커 상한 검사 통과 (현재 활성: {active_write_count}/{limit}개)",
    }


def check_settled_sessions(
    run_id: str | None = None,
    timeout: int = 30,
) -> dict[str, Any]:
    """실측으로 완료 세션 잔류를 검사합니다."""
    try:
        from scripts.orca_settled_session_audit import audit_lingering_sessions
    except (ModuleNotFoundError, ImportError):
        try:
            from orca_settled_session_audit import audit_lingering_sessions
        except (ModuleNotFoundError, ImportError):
            _repo_root = Path(__file__).resolve().parent.parent
            if str(_repo_root) not in sys.path:
                sys.path.insert(0, str(_repo_root))
            from scripts.orca_settled_session_audit import audit_lingering_sessions

    try:
        return audit_lingering_sessions(run_id=run_id, timeout=timeout)
    except Exception as exc:
        return {
            "allowed": False,
            "lingering": [],
            "count": 0,
            "reason": f"완료 세션 잔류 검사 실패로 인한 안전 거부: {exc}",
        }


# ---------------------------------------------------------------------------
# Worktree 및 Worker 시작 (결함 6 해결: 실제 CLI 서명만 사용)
# ---------------------------------------------------------------------------


def create_worktree(
    name: str,
    cwd: Path | None = None,
) -> tuple[int, str, str]:
    """orca worktree create --name <name> 을 실행합니다."""
    cmd = ["orca", "worktree", "create", "--name", name]
    return _run_command(cmd, cwd=cwd)


def worker_start(
    task_id: str,
    agent_id: str | None = None,
    terminal_handle: str | None = None,
    model: str | None = None,
    worktree: str | None = None,
    name: str | None = None,
    repo: str | None = None,
    as_json: bool = False,
    timeout: int = 30,
    effort: str | None = None,
) -> tuple[int, str, str, list[str]]:
    """orca orchestration worker-start 명령을 실행합니다."""
    cmd = ["orca", "orchestration", "worker-start", "--task", task_id]
    if agent_id:
        cmd.extend(["--agent", agent_id])
    elif terminal_handle:
        cmd.extend(["--terminal", terminal_handle])

    if model:
        cmd.extend(["--model", model])
    if effort:
        cmd.extend(["--effort", effort])
    if worktree:
        cmd.extend(["--worktree", worktree])
    if name:
        cmd.extend(["--name", name])
    if repo:
        cmd.extend(["--repo", repo])
    if as_json:
        cmd.append("--json")

    code, stdout, stderr = _run_command(cmd, timeout=timeout)
    return code, stdout, stderr, cmd


def _extract_cli_error(stdout: str) -> str | None:
    """Orca CLI 의 stdout JSON 에서 error.message 를 꺼냅니다.

    실패가 stderr 가 아니라 stdout 의 JSON 본문으로만 오는 경로가 있어
    stderr 만 읽으면 원인이 사라집니다.
    """
    if not stdout or not stdout.strip():
        return None
    try:
        payload = json.loads(stdout)
    except (json.JSONDecodeError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    err = payload.get("error")
    if isinstance(err, dict):
        message = err.get("message")
        return str(message) if message else None
    if isinstance(err, str) and err:
        return err
    return None


def _launch_succeeded(stdout: str, expect_json: bool = False) -> bool:
    """종료 코드 0 이어도 ok 가 false 인 응답을 성공으로 보지 않습니다.

    `--json` 을 붙여 호출한 명령은 JSON 을 돌려주기로 되어 있습니다. 그런데도
    파싱되지 않거나 비어 있으면 응답을 판정할 수 없는 상태이며, 이를 성공으로
    보면 미확인이 SUCCESS 로 승격됩니다. `expect_json` 은 그 경우를 실패로
    돌립니다. JSON 을 요구하지 않은 호출은 사람이 읽는 출력이 정상이므로
    종전대로 관대하게 봅니다.
    """
    if not stdout or not stdout.strip():
        return not expect_json
    try:
        payload = json.loads(stdout)
    except (json.JSONDecodeError, ValueError):
        return not expect_json
    return not (isinstance(payload, dict) and payload.get("ok") is False)


def dispatch_worker(
    task_id: str,
    to_handle: str | None = None,
    from_handle: str | None = None,
    run_id: str | None = None,
    inject: bool = False,
    dry_run: bool = False,
    return_preamble: bool = False,
    as_json: bool = False,
    timeout: int = 30,
) -> tuple[int, str, str, list[str]]:
    """orca orchestration dispatch 명령을 실행합니다."""
    cmd = ["orca", "orchestration", "dispatch", "--task", task_id]
    if to_handle:
        cmd.extend(["--to", to_handle])
    if from_handle:
        cmd.extend(["--from", from_handle])
    if run_id:
        cmd.extend(["--run", run_id])
    if inject:
        cmd.append("--inject")
    if dry_run:
        cmd.append("--dry-run")
    if return_preamble:
        cmd.append("--return-preamble")
    if as_json:
        cmd.append("--json")

    code, stdout, stderr = _run_command(cmd, timeout=timeout)
    return code, stdout, stderr, cmd


def terminal_send(handle: str, text: str, timeout: int = 30) -> tuple[int, str, str]:
    """orca terminal send 로 터미널에 지시를 직접 투입합니다.

    `--enter` 를 빠뜨리면 텍스트가 입력창에 남기만 하고 전달되지 않습니다.
    """
    cmd = [
        "orca",
        "terminal",
        "send",
        "--terminal",
        handle,
        "--text",
        text,
        "--enter",
        "--json",
    ]
    return _run_command(cmd, timeout=timeout)


TRUST_PROMPT_MARKERS: tuple[str, ...] = (
    "trust the contents",
    "i trust this folder",
    "do you trust",
)


def terminal_tail(handle: str, timeout: int = 30) -> str | None:
    """터미널의 최근 출력을 읽습니다. 조회에 실패하면 None 을 돌려줍니다."""
    cmd = ["orca", "terminal", "show", "--terminal", handle, "--json"]
    code, stdout, _stderr = _run_command(cmd, timeout=timeout)
    if code != 0 or not stdout.strip():
        return None
    try:
        payload = json.loads(stdout)
    except (json.JSONDecodeError, ValueError):
        return None
    if not isinstance(payload, dict) or payload.get("ok") is False:
        return None
    terminal = (payload.get("result") or {}).get("terminal") or {}
    text = terminal.get("tail") or terminal.get("preview") or ""
    return str(text)


def terminal_read(handle: str, timeout: int = 30) -> str | None:
    """터미널의 전체 화면/버퍼 출력을 읽습니다 (orca terminal read). 조회에 실패하면 None 을 돌려줍니다."""
    cmd = ["orca", "terminal", "read", "--terminal", handle, "--json"]
    code, stdout, _stderr = _run_command(cmd, timeout=timeout)
    if code != 0 or not stdout.strip():
        return None
    try:
        payload = json.loads(stdout)
    except (json.JSONDecodeError, ValueError):
        return None
    if not isinstance(payload, dict) or payload.get("ok") is False:
        return None
    terminal = (payload.get("result") or {}).get("terminal") or {}
    tail = terminal.get("tail")
    if isinstance(tail, list):
        return "\n".join(str(line) for line in tail)
    if isinstance(tail, str):
        return tail
    return None


def strip_terminal_metadata_header(text: str) -> str:
    """orca terminal read 의 머리말 메타 줄(handle:, cursor: 등)을 제외합니다."""
    meta_prefixes = (
        "handle:",
        "status:",
        "source:",
        "cursor:",
        "oldest cursor:",
        "latest cursor:",
        "next cursor:",
        "warning:",
    )
    cleaned_lines = []
    for line in text.splitlines():
        stripped = line.strip().lower()
        if any(stripped.startswith(prefix) for prefix in meta_prefixes):
            continue
        cleaned_lines.append(line)
    return "\n".join(cleaned_lines)


def has_trust_prompt(text: str) -> bool:
    """워크스페이스 신뢰 확인 대화창이 떠 있는지 판정합니다."""
    lowered = text.lower()
    return any(marker in lowered for marker in TRUST_PROMPT_MARKERS)


# opencode TUI 는 입력 프롬프트를 단독 `>` 로 그리지 않고 하단 상태줄에 조작
# 안내를 남깁니다. 이 표지를 모르면 opencode 워커가 항상 대기 시간을 다
# 소진한 뒤 not_settled 로 판정됩니다. 2026-08-19 Dispatch 3회가 전부
# 그렇게 오탐이었습니다.
AGENT_READY_MARKERS = (
    "esc interrupt",
    "ctrl+p commands",
    "ctrl+p menu",
    "shift+tab",
)


# 상태줄 표지는 TUI 가 그려지자마자 나타나므로, 백엔드가 아직 연결 중이어도
# 준비로 보입니다. 그 상태로 주입하면 지시가 삼켜집니다. 2026-08-19 에 opencode
# 워커가 실제로 이렇게 지시를 잃었습니다. 표지가 이 시간만큼 계속 보여야
# 준비로 인정합니다. 단독 `>` 프롬프트는 입력 대기가 확실하므로 즉시 인정합니다.
AGENT_READY_SETTLE_SECONDS = 6


def agent_prompt_ready(text: str) -> bool:
    """CLI 입력 프롬프트가 준비된 상태인지 판정합니다.

    Antigravity CLI 는 배너를 그린 뒤 마지막 줄에 단독 `>` 를 남깁니다.
    작업 중이면 진행 표시가 남으므로 준비로 보지 않습니다. opencode 는
    `>` 대신 하단 상태줄 표지로 판정합니다.
    """
    lines = [line.rstrip() for line in text.splitlines() if line.strip()]
    if lines and lines[-1] == ">":
        return True
    lowered = text.lower()
    return any(marker in lowered for marker in AGENT_READY_MARKERS)


def agent_prompt_is_input_caret(text: str) -> bool:
    """단독 `>` 입력 프롬프트인지 판정합니다. 이 형태는 즉시 준비로 봅니다."""
    lines = [line.rstrip() for line in text.splitlines() if line.strip()]
    return bool(lines) and lines[-1] == ">"


ANSI_ESCAPE_PATTERN = re.compile(
    r"\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07]*\x07|\x1b[()][0-9A-Za-z]|\x1b[=>MEHc7-8]"
)


def strip_ansi_sequences(text: str) -> str:
    """터미널 화면의 ANSI 이스케이프를 걷어냅니다.

    OpenCode TUI 는 색상·커서 제어 코드를 화면에 함께 남깁니다. 그대로 두면
    도달 표지 문자열이 코드 사이에 끼어 단순 포함 검사에서 빗나갑니다.
    """
    if not text:
        return ""
    cleaned = ANSI_ESCAPE_PATTERN.sub("", text)
    return "".join(ch for ch in cleaned if ch == "\n" or ch == "\t" or ord(ch) >= 32)


def instruction_observed(text: str, markers: list[str]) -> bool:
    """주입한 지시가 터미널에 실제로 도달했는지 판정합니다.

    ANSI 코드를 걷은 뒤 대소문자 무시 포함 검사를 합니다. 그래도 없으면
    공백을 모두 지운 형태로 한 번 더 봅니다. OpenCode TUI 는 긴 줄을
    뷰포트 너비에 맞춰 자르거나 개행하므로 probe 중간에 개행이 끼어도
    도달로 인정해야 합니다.
    """
    if not markers:
        return False
    cleaned = strip_ansi_sequences(text or "")
    lowered = cleaned.lower()
    for marker in markers:
        if marker and marker.lower() in lowered:
            return True
    compact = re.sub(r"\s+", "", lowered)
    for marker in markers:
        if not marker:
            continue
        marker_compact = re.sub(r"\s+", "", marker.lower())
        if marker_compact and marker_compact in compact:
            return True
    return False


def verify_instruction_delivered(
    handle: str,
    markers: list[str],
    timeout: int = 30,
    wait_seconds: int = 30,
    poll_seconds: float = 1.0,
    *,
    _time_monotonic: Any = None,
    _time_sleep: Any = None,
) -> str:
    """Dispatch 이후 지시가 워커 터미널에 도달했는지 확인합니다.

    Dispatch 전의 준비 상태 판정만으로 전달 실패를 단정하면 오탐이 납니다.
    CLI 가 아직 뜨는 중이어도 주입은 큐에 남아 정상 도달하기 때문입니다.
    실제 도달 여부는 주입한 문자열이 화면에 나타나는지로만 알 수 있습니다.

    **폴링은 촘촘해야 합니다.** 표지는 터미널 뷰포트에 잠깐 머물다 워커가
    출력을 쏟아내면 밀려납니다. 2026-08-19 실측에서 3초 간격으로는 Gemini 워커의
    표지를 놓쳐 도달했는데도 not_observed 로 판정했습니다.

    OpenCode TUI 는 긴 고지문이 뷰포트(tail)에서 잘리거나 전체 버퍼(read)에만
    남는 경우가 있습니다. 그래서 매 회차 tail 을 먼저 보고 없으면 read 로
    전체 버퍼까지 봅니다. 둘 중 어디에도 없으면 not_observed, 둘 다 읽지
    못하면 unreadable 입니다.

    반환값: delivered | not_observed | unreadable
    """
    get_time = _time_monotonic if _time_monotonic is not None else time.monotonic
    sleep_fn = _time_sleep if _time_sleep is not None else time.sleep
    deadline = get_time() + max(0, wait_seconds)
    unreadable_only = True
    while True:
        text = terminal_tail(handle, timeout=timeout)
        if text is not None:
            unreadable_only = False
            if instruction_observed(text, markers):
                return "delivered"
        full_text = None
        try:
            full_text = terminal_read(handle, timeout=timeout)
        except Exception:
            full_text = None
        if full_text is not None and full_text != text:
            unreadable_only = False
            if instruction_observed(full_text, markers):
                return "delivered"
        if wait_seconds <= 0 or get_time() >= deadline:
            return "unreadable" if unreadable_only else "not_observed"
        sleep_fn(max(0.2, poll_seconds))


def get_watcher_pid_path(terminal: str) -> Path:
    """터미널 핸들에 대응하는 PID 파일 경로를 반환합니다."""
    return Path(tempfile.gettempdir()) / "orca_auto_approve" / f"{terminal}.pid"


def get_watcher_log_path(terminal: str) -> Path:
    """터미널 핸들에 대응하는 로그 파일 경로를 반환합니다."""
    return Path(tempfile.gettempdir()) / "orca_auto_approve" / f"{terminal}.log"


def get_worker_meta_path(terminal: str) -> Path:
    """터미널 핸들에 대응하는 워커 메타데이터 파일 경로를 반환합니다."""
    return Path(tempfile.gettempdir()) / "orca_auto_approve" / f"{terminal}.meta.json"


def read_worker_meta(terminal: str) -> dict[str, Any] | None:
    """터미널 핸들에 대응하는 워커 메타데이터를 안전하게 읽습니다."""
    path = get_worker_meta_path(terminal)
    try:
        if not path.exists():
            return None
        content = path.read_text(encoding="utf-8").strip()
        if not content:
            return None
        payload = json.loads(content)
        return payload if isinstance(payload, dict) else None
    except Exception:
        return None


def write_worker_meta(terminal: str, meta: dict[str, Any]) -> None:
    """터미널 핸들에 대응하는 워커 메타데이터를 저장합니다."""
    path = get_worker_meta_path(terminal)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        pass


def remove_worker_meta(terminal: str) -> None:
    """터미널 핸들에 대응하는 워커 메타데이터를 삭제합니다."""
    path = get_worker_meta_path(terminal)
    try:
        if path.exists():
            path.unlink(missing_ok=True)
    except OSError:
        pass


UNSUPERVISED_RECEIPT_DIR = Path(".orca") / "dispatch_receipts"


def record_unsupervised_dispatch_receipt(
    task_id: str,
    dispatch_id: str,
    terminal: str,
    worktree_path: str | Path | None,
    started_at: float | None = None,
    capsule_dir: Path | None = None,
    repo: str | Path | None = None,
    extra: dict[str, Any] | None = None,
) -> Path:
    """비감독 Dispatch 영수증(receipt)을 기계 판독 가능한 JSON 파일로 기록합니다."""
    repo_root = Path(repo).resolve() if repo else Path.cwd()
    receipt_dir = repo_root / UNSUPERVISED_RECEIPT_DIR
    receipt_dir.mkdir(parents=True, exist_ok=True)
    receipt_file = receipt_dir / f"{task_id}.json"

    started_time = started_at if started_at is not None else time.time()
    worktree_str = str(Path(worktree_path).resolve()) if worktree_path else str(repo_root)

    record: dict[str, Any] = {
        "schema": "ORCA_UNSUPERVISED_DISPATCH_RECEIPT_V1",
        "task_id": task_id,
        "dispatch_id": dispatch_id,
        "terminal": terminal,
        "handle": terminal,
        "worktree": worktree_str,
        "worktree_path": worktree_str,
        "started_at": started_time,
        "supervised": False,
    }
    if extra:
        record.update(extra)

    _write_json_atomic(receipt_file, record)

    if capsule_dir is not None:
        cap_task_dir = Path(capsule_dir) / task_id
        if cap_task_dir.is_dir():
            cap_receipt = cap_task_dir / "dispatch_receipt.json"
            _write_json_atomic(cap_receipt, record)

    return receipt_file


def read_watcher_pid(path: Path) -> int | None:
    """PID 파일을 안전하게 읽어 유효한 정수 PID 를 반환합니다. 빈 파일이나 손상된 내용은 None."""
    try:
        if not path.exists():
            return None
        content = path.read_text(encoding="utf-8").strip()
        if not content:
            return None
        pid = int(content)
        return pid if pid > 0 else None
    except Exception:
        return None


def watcher_alive(pid: int | None) -> bool:
    """주어진 PID 프로세스가 실제로 살아 있는지 확인합니다."""
    if pid is None or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def write_watcher_pid(path: Path, pid: int) -> None:
    """PID 파일을 생성하고 PID 를 기록합니다."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"{pid}\n", encoding="utf-8")
    except OSError:
        pass


def remove_watcher_pid(path: Path) -> None:
    """PID 파일을 안전하게 삭제합니다."""
    try:
        if path.exists():
            path.unlink(missing_ok=True)
    except OSError:
        pass


def start_auto_approve(terminal: str) -> tuple[bool, str]:
    """워커 터미널에 권한 프롬프트 자동 승인 감시기를 단일 인스턴스로 붙인다.

    이미 살아 있는 감시기가 있으면 새로 띄우지 않고 기존 로그 경로를 돌려줍니다.
    붙이지 않으면 셸 명령 승인 대화창마다 워커가 멈춥니다.
    """
    if os.environ.get("ORCA_DISABLE_AUTO_APPROVE") == "1":
        return False, "ORCA_DISABLE_AUTO_APPROVE=1 이므로 자동 승인 감시기를 띄우지 않았습니다"
    script = Path(__file__).resolve().parent / "orca_auto_approve.py"
    if not script.exists():
        return False, f"자동 승인 감시기를 찾지 못했습니다: {script}"

    pid_path = get_watcher_pid_path(terminal)
    log_path = get_watcher_log_path(terminal)
    log_dir = log_path.parent

    # 1. 기존 PID 생존 여부 확인 (단일 인스턴스 보장)
    existing_pid = read_watcher_pid(pid_path)
    if existing_pid is not None and watcher_alive(existing_pid):
        return True, str(log_path)

    # 2. 없거나 죽어 있으면 새로 기동하고 PID 기록
    try:
        log_dir.mkdir(parents=True, exist_ok=True)
        with log_path.open("ab") as log_file:
            proc = subprocess.Popen(  # nosec B603  고정된 스크립트 경로와 터미널 핸들만 넘깁니다
                [sys.executable, str(script), terminal],
                stdout=log_file,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                start_new_session=True,
            )
            pid = getattr(proc, "pid", None)
            if pid is not None:
                write_watcher_pid(pid_path, pid)
    except OSError as exc:
        return False, f"자동 승인 감시기 기동 실패: {exc}"
    return True, str(log_path)


def stop_auto_approve(terminal: str) -> tuple[bool, str]:
    """워커 터미널에 붙은 권한 자동 승인 감시기를 명시적으로 중지하고 PID 파일 및 메타데이터를 정리합니다."""
    pid_path = get_watcher_pid_path(terminal)
    pid = read_watcher_pid(pid_path)
    if pid is not None and watcher_alive(pid):
        with suppress(OSError):
            os.kill(pid, signal.SIGTERM)
    remove_watcher_pid(pid_path)
    return True, f"자동 승인 감시기 중지 완료 ({terminal})"


def get_worker_watch_pid_path(repo: Path | str | None = None) -> Path:
    """주 저장소 경로에 대응하는 상시 감시기 PID 파일 경로를 반환합니다."""
    repo_key = hashlib.sha256(str(Path(repo or ".").resolve()).encode("utf-8")).hexdigest()[:12]
    return Path(tempfile.gettempdir()) / "orca_worker_watch" / f"watcher_{repo_key}.pid"


def get_worker_watch_log_path(repo: Path | str | None = None) -> Path:
    """주 저장소 경로에 대응하는 상시 감시기 로그 파일 경로를 반환합니다."""
    repo_key = hashlib.sha256(str(Path(repo or ".").resolve()).encode("utf-8")).hexdigest()[:12]
    return Path(tempfile.gettempdir()) / "orca_worker_watch" / f"watcher_{repo_key}.log"


def start_worker_watch(repo: Path | str = ".") -> tuple[bool, str]:
    """상시 워커 감시기(orca_worker_watch.py --watch)를 단일 인스턴스로 배경에 기동합니다.

    이미 살아 있는 감시기가 있으면 새로 띄우지 않고 기존 프로세스를 재사용합니다.
    """
    if (
        os.environ.get("ORCA_DISABLE_AUTO_APPROVE") == "1"
        or os.environ.get("ORCA_DISABLE_WORKER_WATCH") == "1"
    ):
        return False, "ORCA_DISABLE_AUTO_APPROVE=1 이므로 상시 감시기를 띄우지 않았습니다"
    script = Path(__file__).resolve().parent / "orca_worker_watch.py"
    if not script.exists():
        return False, f"워커 감시 스크립트를 찾지 못했습니다: {script}"

    repo_path = Path(repo).resolve()
    pid_path = get_worker_watch_pid_path(repo_path)
    log_path = get_worker_watch_log_path(repo_path)

    # 1. 기존 PID 생존 여부 확인 (단일 인스턴스 보장 / 중복 방지)
    existing_pid = read_watcher_pid(pid_path)
    if existing_pid is not None and watcher_alive(existing_pid):
        return True, f"기존 상시 감시기 재사용 (PID {existing_pid}, 로그: {log_path})"

    # 2. 없거나 죽어 있으면 새로 기동하고 PID 기록
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with log_path.open("ab") as log_file:
            # start_new_session 은 POSIX 전용이라 Windows 에서는 무시됩니다. 분리하지
            # 않으면 감시기가 부모와 같은 콘솔 그룹에 남아 Ctrl+C 가 서로 전파됩니다.
            detach_kwargs: dict[str, object] = {"start_new_session": True}
            if sys.platform == "win32":
                detach_kwargs = {
                    "creationflags": subprocess.CREATE_NEW_PROCESS_GROUP
                    | subprocess.DETACHED_PROCESS
                }
            proc = subprocess.Popen(  # nosec B603  고정된 스크립트 경로와 인자만 넘깁니다
                [
                    sys.executable,
                    str(script),
                    "--repo",
                    str(repo_path),
                    "--watch",
                    "--respawn",
                ],
                stdout=log_file,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                **detach_kwargs,  # type: ignore[arg-type]
            )
            pid = getattr(proc, "pid", None)
            if pid is not None:
                write_watcher_pid(pid_path, pid)
    except OSError as exc:
        return False, f"상시 감시기 기동 실패: {exc}"
    return True, f"상시 감시기 기동 완료 (PID {pid}, 로그: {log_path})"


def stop_worker_watch(repo: Path | str = ".") -> tuple[bool, str]:
    """상시 워커 감시기를 중지하고 PID 파일을 정리합니다."""
    repo_path = Path(repo).resolve()
    pid_path = get_worker_watch_pid_path(repo_path)
    pid = read_watcher_pid(pid_path)
    if pid is None:
        remove_watcher_pid(pid_path)
        return False, "실행 중인 상시 감시기가 없습니다"
    try:
        if watcher_alive(pid):
            # SIGKILL 은 POSIX 전용입니다. Windows 에는 없어 참조만으로 AttributeError
            # 가 나므로, 그 환경에서는 SIGTERM(내부적으로 TerminateProcess) 로 끝냅니다.
            force_signal = getattr(signal, "SIGKILL", signal.SIGTERM)
            os.kill(pid, signal.SIGTERM)
            time.sleep(0.1)
            if watcher_alive(pid):
                os.kill(pid, force_signal)
        remove_watcher_pid(pid_path)
        return True, f"상시 감시기 종료 (PID {pid})"
    except ProcessLookupError:
        remove_watcher_pid(pid_path)
        return True, f"상시 감시기 프로세스가 이미 종료되었습니다 (PID {pid})"
    except OSError as exc:
        return False, f"상시 감시기 종료 실패 (PID {pid}): {exc}"


CURSOR_PLAN_MODE_MARKERS: tuple[str, ...] = (
    "cursor-agent",
    "cursor agent",
    "composer",
    "plan mode",
    "enable plan mode",
    "hit shift+tab to enable plan mode",
    "run everything",
    "cursoragent@",
)

# 판정 근거는 CLI 가 상태줄에 스스로 그리는 문자열로만 좁힙니다. 도구 호출 표기나
# 사고 과정 표기 같은 범용 형식은 여러 CLI 가 공유하므로 쓰지 않습니다. 화면에는
# 코디네이터가 보낸 지시문도 남으므로, 넓은 마커는 대화 내용에 오염됩니다.
ACCEPT_EDITS_CLI_MARKERS: tuple[str, ...] = (
    "accept-edits",
    "auto-approve file edits",
    "shift+tab to auto-approve",
    "antigravity cli",
    "agy --model",
)

ANTIGRAVITY_STATUS_LINE_MARKERS: tuple[str, ...] = (
    "accept-edits",
    "plan",
    "shift+tab",
    "gemini",
    "claude",
    "flash",
    "·",
    "out of credits",
    "antigravity cli",
    "auto-approve",
    "agy --model",
)


def detect_antigravity_mode(text: str | None) -> str:
    """Antigravity CLI 터미널 화면의 하단 상태줄을 분석하여 현재 모드를 감지합니다.

    대화 본문(본문 텍스트나 사용자 지시문)에 'accept-edits' 또는 'plan' 단어가
    포함되어도 오판하지 않도록 화면 하단(최근 5줄)의 각 상태줄 단위로 판정합니다.

    반환값:
    - 'accept-edits': 파일 편집 자동 승인 모드 활성화 상태
    - 'plan': Plan Mode(읽기 전용 계획 수립 모드) 활성화 상태
    - 'normal': 기본 대화 모드 (상태줄이 확인되었으나 모드 전환되지 않은 상태)
    - 'unknown': 화면이 비어 있거나 상태줄을 식별할 수 없는 상태 (스피너만 있는 경우 등)
    """
    if not text or not text.strip():
        return "unknown"

    cleaned = strip_terminal_metadata_header(text)
    lines = [line.strip().lower() for line in cleaned.splitlines() if line.strip()]
    if not lines:
        return "unknown"

    footer_lines = lines[-5:] if len(lines) >= 5 else lines

    # 가장 최근 상태줄(아래쪽 줄)부터 역순으로 상태 표지 검사
    has_status_line = False
    for line in reversed(footer_lines):
        # 1. accept-edits 모드 판정
        if (
            "accept-edits ·" in line
            or "· accept-edits" in line
            or "accept-edits mode" in line
            or "file edits auto-approved" in line
            or (
                "accept-edits" in line
                and any(
                    m in line
                    for m in (
                        "gemini",
                        "claude",
                        "flash",
                        "high",
                        "medium",
                        "low",
                        "out of credits",
                        "·",
                    )
                )
            )
        ):
            return "accept-edits"

        # 2. plan 모드 판정
        if (
            "plan ·" in line
            or "· plan" in line
            or "plan mode" in line
            or "enable plan mode" in line
            or "hit shift+tab to enable plan mode" in line
            or (
                "plan" in line
                and any(
                    m in line
                    for m in (
                        "gemini",
                        "claude",
                        "flash",
                        "high",
                        "medium",
                        "low",
                        "out of credits",
                        "·",
                    )
                )
            )
        ):
            return "plan"

        if any(marker in line for marker in ANTIGRAVITY_STATUS_LINE_MARKERS):
            has_status_line = True

    if has_status_line:
        return "normal"

    if any(any(m in line for m in ANTIGRAVITY_STATUS_LINE_MARKERS) for line in lines):
        return "normal"

    return "unknown"


def _classify_from_screen_text(text: str | None) -> tuple[bool, str]:
    """화면 문자열을 기반으로 CLI 종류를 판정합니다."""
    if not text or not text.strip():
        return False, "터미널 화면이 비어 있어 CLI 종류를 판정할 수 없습니다 (fail-closed)"

    cleaned = strip_terminal_metadata_header(text)
    lowered = cleaned.lower()

    has_agy = any(marker in lowered for marker in ACCEPT_EDITS_CLI_MARKERS)
    has_cursor = any(marker in lowered for marker in CURSOR_PLAN_MODE_MARKERS)
    has_grok = any(marker in lowered for marker in ("grok", "grok cli"))

    if has_agy:
        return True, "Antigravity CLI 가 확인되어 파일 편집 자동 승인 모드 전환을 지원합니다"

    if has_cursor:
        return (
            False,
            "Cursor CLI 는 shift+tab 이 Plan Mode(읽기 전용) 전환이므로 파일 편집 모드 전환을 전송하지 않습니다",
        )

    if has_grok:
        return (
            False,
            "Grok CLI 는 shift+tab 을 파일 편집 모드 전환으로 해석하지 않으므로 전송하지 않습니다",
        )

    return (
        False,
        "shift+tab 을 accept-edits 로 해석하는 CLI 가 아니므로 파일 편집 모드 전환을 전송하지 않습니다 (fail-closed)",
    )


def classify_file_edit_auto_approve_support(
    text: str | None = None,
    terminal: str | None = None,
) -> tuple[bool, str]:
    """워커의 CLI 종류를 판정하여 shift+tab 이 파일 편집 자동 승인(accept-edits)으로 동작하는지 여부를 반환합니다.

    1. 터미널 핸들(terminal)이 주어지면 기동 시점에 기록된 메타데이터를 우선 신뢰합니다.
    2. 기록된 메타데이터와 화면 판정 결과가 다르면 기록을 우선하되 경고를 출력합니다.
    3. 메타데이터가 없으면 화면 문자열(text) 판정으로 fallback 합니다.
    4. 판정할 수 없는 알 수 없는 CLI 는 fail-closed 원칙에 따라 False 를 반환합니다.
    """
    # 1. 메타데이터 기록 확인
    meta = read_worker_meta(terminal) if terminal else None
    if meta and isinstance(meta, dict):
        cli_type = str(meta.get("cli_type") or meta.get("agent") or "").lower().strip()
        launcher = str(meta.get("launcher") or "").lower().strip()
        model = str(meta.get("model") or "").lower().strip()

        is_agy_record = (
            "antigravity" in cli_type
            or "agy" in cli_type
            or "agy" in launcher
            or (not cli_type and "gemini" in model)
        )
        is_cursor_record = "cursor" in cli_type or (not cli_type and "cursor" in model)
        # Qwen Code 는 기동 시점부터 Auto mode 이고 shift+tab 은 그 모드를 벗어나는
        # 순환 키입니다. 보내면 오히려 자동 승인을 끄게 되므로 전송하지 않습니다.
        is_qwen_record = "qwen" in cli_type or (
            not cli_type and any(tag in model for tag in ("qwen", "deepseek-v4", "glm-5"))
        )
        is_grok_record = "grok" in cli_type or (not cli_type and "grok" in model)

        record_supported: bool | None = None
        record_reason: str | None = None

        if is_qwen_record:
            record_supported = False
            record_reason = (
                f"기록된 메타데이터(cli={cli_type or 'qwen'})에 따라 Qwen Code 로 판정되어 "
                "모드 전환을 전송하지 않습니다. Qwen Code 는 Auto mode 로 기동하며 "
                "shift+tab 은 그 모드를 벗어나는 순환 키입니다"
            )
        elif is_cursor_record:
            record_supported = False
            record_reason = (
                f"기록된 메타데이터(cli={cli_type or 'cursor'})에 따라 Cursor CLI 로 판정되어 "
                "파일 편집 모드 전환을 전송하지 않습니다"
            )
        elif is_grok_record:
            record_supported = False
            record_reason = (
                f"기록된 메타데이터(cli={cli_type or 'grok'})에 따라 Grok CLI 로 판정되어 "
                "파일 편집 모드 전환을 전송하지 않습니다"
            )
        elif is_agy_record:
            record_supported = True
            record_reason = (
                f"기록된 메타데이터(cli={cli_type or 'antigravity'})에 따라 Antigravity CLI 로 판정되어 "
                "파일 편집 자동 승인 모드 전환을 지원합니다"
            )
        elif cli_type in ("opencode", "claude", "codex", "kimi", "qwen", "grok", "cmd"):
            record_supported = False
            record_reason = (
                f"기록된 메타데이터(cli={cli_type})에 따라 shift+tab 을 accept-edits 로 "
                "해석하는 CLI 가 아니므로 모드 전환을 전송하지 않습니다"
            )

        if record_supported is not None and record_reason is not None:
            # 화면 문자열도 있으면 대조하여 불일치 시 경고 출력
            if text and text.strip():
                screen_supp, _ = _classify_from_screen_text(text)
                if screen_supp != record_supported:
                    sys.stderr.write(
                        f"경고: CLI 화면 판정({screen_supp})과 메타데이터 기록({record_supported})이 "
                        f"일치하지 않아 기록({cli_type or model})을 우선합니다.\n"
                    )
            return record_supported, record_reason

    # 2. 메타데이터가 없으면 화면 문자열(text) 판정으로 fallback
    return _classify_from_screen_text(text)


def enable_file_edit_auto_approve(
    terminal: str,
    timeout: int = 30,
    force: bool = False,
    max_attempts: int = 3,
) -> tuple[bool, str]:
    """워커 터미널에 파일 편집 자동 승인 모드(accept-edits)를 안전하게 확보합니다.

    현재 모드를 먼저 읽어 이미 accept-edits 면 아무 키도 보내지 않습니다.
    plan 이나 normal 이면 accept-edits 가 될 때까지 필요한 횟수(최대 max_attempts 회)만
    shift+tab(ESC [ Z) 시퀀스를 전송하고 매 전송 후 화면으로 모드를 재확인합니다.
    force=True 지정 시 CLI 미식별 상태에서도 모드 확보를 시도하되 현재 모드 확인과 상한은 동일하게 준수합니다.
    모드가 실제로 accept-edits 로 확인되지 않으면 성공으로 처리하지 않고 실패(False)를 반환합니다.
    """
    if os.environ.get("ORCA_DISABLE_AUTO_APPROVE") == "1":
        return (
            False,
            "ORCA_DISABLE_AUTO_APPROVE=1 이므로 파일 편집 자동 승인 모드 전환을 건너뜁니다",
        )

    text = terminal_read(terminal, timeout=timeout) or terminal_tail(terminal, timeout=timeout)

    if not force:
        if text is None:
            return (
                False,
                f"터미널 {terminal} 출력을 읽을 수 없어 파일 편집 모드 전환을 건너뜁니다 (fail-closed)",
            )
        supported, reason = classify_file_edit_auto_approve_support(text, terminal=terminal)
        if not supported:
            return False, reason

    if text is None:
        text = ""

    # 1. 현재 모드 확인: 이미 accept-edits 이면 키 전송 없이 즉시 반환
    current_mode = detect_antigravity_mode(text)
    if current_mode == "accept-edits":
        return True, f"이미 파일 편집 자동 승인(accept-edits) 모드입니다 ({terminal})"
    if not force and current_mode == "unknown":
        return (
            False,
            f"터미널 {terminal} 의 화면에서 상태줄을 식별하지 못해(모드: unknown) "
            "파일 편집 모드 전환을 건너뜁니다 (fail-closed)",
        )

    # 2. 실물 순환 전송 루프: 매 전송 후 화면에서 accept-edits 모드가 확인될 때만 성공 반환
    attempts = 0
    while attempts < max_attempts:
        cmd = [
            "orca",
            "terminal",
            "send",
            "--terminal",
            terminal,
            "--text",
            FILE_EDIT_AUTO_APPROVE_SEQUENCE,
        ]
        code, stdout, stderr = _run_command(cmd, timeout=timeout)
        if code != 0:
            err = (stderr or stdout).strip() or f"종료 코드 {code}"
            return False, f"파일 편집 자동 승인 모드 전환 전송 실패: {err}"
        attempts += 1

        time.sleep(0.3)
        after_text = terminal_read(terminal, timeout=timeout) or terminal_tail(
            terminal, timeout=timeout
        )
        if after_text:
            new_mode = detect_antigravity_mode(after_text)
            if new_mode == "accept-edits":
                return (
                    True,
                    f"파일 편집 자동 승인(accept-edits) 모드로 전환했습니다 ({terminal}, 시도 {attempts}회)",
                )

    return (
        False,
        f"파일 편집 자동 승인 모드 전환 시도 상한({max_attempts}회)을 초과했으나 accept-edits 모드가 확인되지 않았습니다 ({terminal})",
    )


def approve_trust_prompt(
    handle: str,
    attempts: int = 2,
    timeout: int = 30,
    wait_seconds: int = 40,
    poll_seconds: int = 2,
) -> str:
    """신뢰 확인 대화창이 뜨면 승인합니다. 뜰 때까지 기다립니다.

    Antigravity CLI 는 새 워크트리마다 신뢰 확인 대화창을 띄웁니다. 그 상태로
    지시를 보내면 대화창이 입력을 삼켜 워커가 작업을 시작하지 못합니다.
    2026-08-17 에 Capsule 고지문이 이렇게 소실됐습니다. 기본 선택이 신뢰이므로
    빈 텍스트에 Enter 만 보내면 승인됩니다.

    **기동 직후에 한 번만 보고 판정하면 안 됩니다.** CLI 가 아직 부팅 중이면
    대화창이 없어 통과시키고, 그 직후 대화창이 떠서 지시를 먹습니다. 대화창이
    뜨거나 입력 프롬프트가 준비될 때까지 기다립니다.

    반환값: not_present | approved | still_present | unreadable | not_settled
    """
    deadline = time.monotonic() + max(0, wait_seconds)
    ready_since: float | None = None
    while True:
        text = terminal_tail(handle, timeout=timeout)
        if text is None:
            return "unreadable"

        if has_trust_prompt(text):
            for _ in range(max(1, attempts)):
                terminal_send(handle, "", timeout=timeout)
                after = terminal_tail(handle, timeout=timeout)
                if after is None:
                    return "unreadable"
                if not has_trust_prompt(after):
                    return "approved"
            return "still_present"

        if agent_prompt_ready(text):
            if agent_prompt_is_input_caret(text):
                return "not_present"
            # 상태줄 표지만 본 경우입니다. 백엔드가 아직 연결 중일 수 있으므로
            # 표지가 계속 보이는지 확인한 뒤에 준비로 인정합니다.
            if ready_since is None:
                ready_since = time.monotonic()
            elif time.monotonic() - ready_since >= AGENT_READY_SETTLE_SECONDS:
                return "not_present"
        else:
            ready_since = None

        if time.monotonic() >= deadline:
            return "not_settled"
        time.sleep(max(1, poll_seconds))


def prepare_worker_terminal(
    terminal: str,
    cli_type: str | None = None,
    model: str | None = None,
    launcher: str | None = None,
    force_file_edit: bool = False,
    timeout: int = 30,
) -> dict[str, Any]:
    """워커 기동 후 준비 절차를 순서대로 수행하는 통합 상태 기계입니다.

    1. 메타데이터 기록 (워커 종류, 모델, 런처 등)
    2. 신뢰 확인 대화창 승인 (approve_trust_prompt)
    3. 권한 자동 승인 감시기 부착 (start_auto_approve)
    4. 파일 편집 자동 승인 모드 확보 (enable_file_edit_auto_approve)

    직접 Dispatch 경로와 런처 기동 경로가 모두 이 함수를 공통으로 호출합니다.
    """
    # 1. 메타데이터 기록 갱신 (명시된 정보만 기록)
    meta = read_worker_meta(terminal) or {}
    if cli_type:
        meta["cli_type"] = cli_type
    if model:
        meta["model"] = model
    if launcher:
        meta["launcher"] = launcher
    if cli_type or model or launcher or not meta:
        meta["terminal"] = terminal
        meta["updated_at"] = time.time()
        write_worker_meta(terminal, meta)

    # 2. 신뢰 확인 대화창 승인
    try:
        trust_status = approve_trust_prompt(terminal, timeout=timeout)
    except Exception:
        trust_status = "unreadable"
    trust_ok = trust_status in ("approved", "not_present")

    # 3. 권한 자동 승인 감시기 부착
    try:
        approve_started, approve_detail = start_auto_approve(terminal)
    except Exception as exc:
        approve_started, approve_detail = False, f"자동 승인 감시기 기동 중 예외 발생 ({exc})"

    # 4. 파일 편집 자동 승인 모드 확보 (shift+tab 안전 순환)
    try:
        mode_ok, mode_detail = enable_file_edit_auto_approve(
            terminal,
            timeout=timeout,
            force=force_file_edit,
        )
    except Exception as exc:
        mode_ok, mode_detail = False, f"파일 편집 자동 승인 모드 전환 중 예외 발생 ({exc})"

    overall_ok = (trust_status != "still_present") and approve_started

    return {
        "terminal": terminal,
        "ok": overall_ok,
        "meta": meta,
        "trust_prompt": {
            "status": trust_status,
            "ok": trust_ok,
        },
        "auto_approve_watcher": {
            "status": "started" if approve_started else "failed",
            "detail": approve_detail,
            "ok": approve_started,
        },
        "file_edit_auto_approve": {
            "status": "enabled" if mode_ok else "skipped_or_failed",
            "detail": mode_detail,
            "ok": mode_ok,
        },
    }


def resolve_dispatch_id(task_id: str, timeout: int = 30) -> str | None:
    """Task 의 현재 유효한 Dispatch ID 를 조회합니다.

    재 Dispatch 하면 새 권한이 발급되는데 워커는 자기 문맥에 남은 옛 ID 로
    보고해 `capability is revoked` 로 거부됩니다. 유효 ID 를 워커에게 명시
    전달하기 위해 씁니다.
    """
    cmd = ["orca", "orchestration", "dispatch-show", "--task", task_id, "--json"]
    code, stdout, _stderr = _run_command(cmd, timeout=timeout)
    if code != 0 or not stdout.strip():
        return None
    try:
        payload = json.loads(stdout)
    except (json.JSONDecodeError, ValueError):
        return None
    if not isinstance(payload, dict) or payload.get("ok") is False:
        return None
    dispatch = (payload.get("result") or {}).get("dispatch") or {}
    dispatch_id = dispatch.get("id")
    return str(dispatch_id) if dispatch_id else None


DELIVERY_PROBE_PREFIX = "ORCA_DELIVERY_PROBE_"


def new_delivery_probe() -> str:
    """이번 Dispatch 만 식별하는 도달 증명 표지를 만듭니다.

    task_id 나 Capsule 경로로 도달을 판정하면, 같은 Task 를 재 Dispatch 할 때
    화면에 남아 있는 이전 시도의 잔상이 그대로 통과합니다. 실제로는 지시가
    도달하지 않았는데 성공으로 보고되므로 fail-open 입니다. 매 시도마다 새
    표지를 만들어 그것만 찾습니다.
    """
    return f"{DELIVERY_PROBE_PREFIX}{uuid.uuid4().hex[:12]}"


CAPSULE_ASSIGNEE_FIELD = "assignee"


def set_capsule_assignee(capsule_text: str, handle: str) -> str:
    """Capsule 최상위 assignee 값을 추가하거나 바꿉니다. 빈 핸들이면 그대로 둡니다."""
    value = (handle or "").strip()
    if not value:
        return capsule_text
    newline = f'{CAPSULE_ASSIGNEE_FIELD}: "{value}"'
    lines = capsule_text.splitlines()
    pattern = re.compile(rf"^{re.escape(CAPSULE_ASSIGNEE_FIELD)}:[ \t]*.*$")
    for index, line in enumerate(lines):
        if pattern.match(line):
            if line == newline:
                return capsule_text
            lines[index] = newline
            return "\n".join(lines) + ("\n" if capsule_text.endswith("\n") else "")
    separator = "" if capsule_text.endswith("\n") or not capsule_text else "\n"
    return f"{capsule_text}{separator}{newline}\n"


def record_capsule_assignee(capsule_path: Path, handle: str) -> Path | None:
    """Dispatch 시점의 assignee 핸들을 Capsule 에 기록합니다.

    guard 는 Dispatch 신원 기록 파일이 없을 때 이 값과 워커 셸의
    ORCA_TERMINAL_HANDLE 을 대조해 다른 워커 핸들로 보내는 경로를 거부합니다.
    기록 실패는 Dispatch 자체를 막지 않고 경고만 남깁니다.
    """
    target = Path(capsule_path)
    try:
        original = target.read_text(encoding="utf-8")
        updated = set_capsule_assignee(original, handle)
        if updated != original:
            target.write_text(updated, encoding="utf-8")
    except OSError as exc:
        sys.stderr.write(f"경고: Capsule assignee 기록 실패: {target} ({exc})\n")
        return None
    return target


def worktree_relative_capsule_path(capsule_path: Path) -> str:
    """워커에게 줄 Capsule 경로를 워크트리 상대 경로로 바꿉니다.

    절대 경로를 주면 워커가 그 경로의 저장소로 `cd` 해서 일합니다. 2026-08-23 에
    워커 4대가 이 경로를 보고 주 저장소로 이동했고, 그중 하나는 거기서 브랜치까지
    만들어 코디네이터의 병합 2건이 엉뚱한 브랜치에 쌓였습니다. Capsule 은 각
    워크트리에 같은 상대 경로로 복사되므로 상대 경로가 어느 트리에서나 맞습니다.
    """
    parts = capsule_path.parts
    if ".orca" in parts:
        # Capsule 경로는 YAML 에 적혀 어느 플랫폼에서든 같은 문자열로 대조되므로
        # 구분자를 POSIX 로 고정합니다. Windows 에서 str(Path(...)) 는 역슬래시를
        # 내어 워커와 게이트가 같은 경로를 다른 문자열로 읽습니다.
        return Path(*parts[parts.index(".orca") :]).as_posix()
    return capsule_path.name


def build_capsule_notice(
    capsule_path: Path,
    report_path: str | None = None,
    dispatch_id: str | None = None,
    delivery_probe: str | None = None,
    worktree_path: str | None = None,
    *,
    role: str | None = None,
    return_contract: str | None = None,
    capsule_text: str | None = None,
    assignee_handle: str | None = None,
) -> str:
    """Capsule 정본 경로 고지문을 만듭니다.

    `dispatch --inject` 는 Orca Task 의 spec 만 주입하며 Capsule 경로도 내용도
    전달하지 않습니다. 이 고지문 없이는 워커가 한두 문장 요약만 보고 일하며,
    2026-08-17 에 워커 3대 전부가 파일명과 보고 계약을 위반했습니다.

    경로는 반드시 워크트리 상대 경로로 줍니다. 절대 경로를 주면 워커가 그
    저장소로 이동합니다 (2026-08-23, `worktree_relative_capsule_path` 참조).

    역할(role)과 반환 계약(return_contract)에 따라 고지문 내용이 분기됩니다:
      - reviewer: 소스 변경 금지, 커밋 금지 명시, ORCA_REVIEW_DONE_V2 및 validate_review_report.py 안내.
      - builder: allowed_write_files 가 비어있지 않을 때만 커밋 의무 및 ORCA_WORKER_DONE_V2/guard 안내.
    """
    relative_capsule = worktree_relative_capsule_path(capsule_path)
    validate_contained_path(relative_capsule, field_name="capsule_path")

    raw_capsule = capsule_text
    if raw_capsule is None and capsule_path.is_file():
        raw_capsule = capsule_path.read_text(encoding="utf-8")

    capsule_role = parse_capsule_scalar(raw_capsule, "role") if raw_capsule else None
    capsule_contract = parse_capsule_scalar(raw_capsule, "return_contract") if raw_capsule else None
    allowed_write = parse_capsule_list(raw_capsule, "allowed_write_files") if raw_capsule else []

    if role is not None and capsule_role is not None and role != capsule_role:
        raise ValueError(f"Capsule 역할({capsule_role})과 고지문 역할({role})이 일치하지 않습니다.")

    eff_role = role or capsule_role or "builder"
    eff_contract = return_contract or capsule_contract

    # 역할과 완료 계약 불일치 검증
    if eff_role == "reviewer" and eff_contract in ("ORCA_WORKER_DONE_V2", "worker_done"):
        raise ValueError(f"리뷰어 역할({eff_role})과 완료 계약({eff_contract})이 불일치합니다.")
    if eff_role == "builder" and eff_contract in ("ORCA_REVIEW_DONE_V2", "review_done"):
        raise ValueError(f"빌더 역할({eff_role})과 완료 계약({eff_contract})이 불일치합니다.")

    if not eff_contract:
        eff_contract = "ORCA_REVIEW_DONE_V2" if eff_role == "reviewer" else "ORCA_WORKER_DONE_V2"

    parts = [
        f"정본 사양은 현재 작업 디렉터리 기준 {relative_capsule} 입니다.",
        "지금 그 파일을 읽고 이 작업의 유일한 정본으로 삼으십시오.",
    ]
    if worktree_path:
        parts.append(
            f"당신의 작업 트리는 {worktree_path} 이며 그 밖의 파일을 읽거나 쓰면 계약 위반입니다."
        )
    parts.extend(
        [
            "현재 작업 디렉터리가 당신의 격리 작업 트리입니다. 절대 벗어나지 마십시오.",
            "cd 로 다른 저장소로 이동하지 말고 모든 경로를 상대 경로로 다루십시오.",
            "objective, acceptance, allowed_write_files, forbidden 을 그대로 지킵니다.",
            "allowed_write_files 에 없는 파일명을 새로 만들지 마십시오.",
            "README, AGENTS.md, SKILLS.md, 설계서는 읽지 않습니다.",
        ]
    )

    if eff_role == "reviewer":
        parts.append("리뷰어 역할입니다. 소스 코드를 변경하거나 커밋을 생성하지 마십시오.")
        parts.append("파일 수정 없이 검토 및 판정 보고서만 작성합니다.")
        parts.append(
            "리뷰 보고에는 `reviewed_branch` 와 `reviewed_commit`(전체 40자리 커밋 SHA)을 "
            "넣으십시오. `git branch --show-current` 와 `git rev-parse HEAD` 로 실제로 "
            "검토한 브랜치와 커밋을 확인하십시오."
        )
        if report_path:
            validate_contained_path(report_path, field_name="report_path")
            parts.append(f"보고 JSON 은 {report_path} 에 {eff_contract} 계약으로 씁니다.")
            parts.append(
                f"완료 보고 전송 전 `python3 scripts/validate_review_report.py --capsule {relative_capsule} --report {report_path}` "
                "검증을 실행하십시오."
            )
        if dispatch_id:
            parts.append(f"review_done 전송 시 dispatchId 는 {dispatch_id} 입니다.")
    else:
        if allowed_write:
            parts.append(
                "코드 변경 작업은 커밋해야 완료입니다. commit_count 가 0 이면 succeeded 대신 escalation 을 보냅니다."
            )
        if report_path:
            validate_contained_path(report_path, field_name="report_path")
            parts.append(f"보고 JSON 은 {report_path} 에 {eff_contract} 계약으로 씁니다.")
            if eff_contract == "ORCA_WORKER_DONE_V2":
                guard_args = f"--capsule {relative_capsule} --report {report_path} --send"
                # 워커 셸의 ORCA_TERMINAL_HANDLE 은 다른 워커 값을 물려받을 수
                # 있고, dispatchId 는 환경변수에 없습니다. 고지문 명령에 실제
                # 값을 넣어 워커가 값을 추측하거나 빠뜨리지 않게 합니다.
                explicit_handle = (assignee_handle or "").strip()
                if explicit_handle and dispatch_id:
                    guard_args += f" --from {explicit_handle} --dispatch-id {dispatch_id}"
                parts.append(
                    f"보고서의 verification 과 changed_files 는 손으로 쓰지 말고 "
                    f"`python3 scripts/orca_run_verification.py --capsule {relative_capsule} "
                    f"--report {report_path}` 를 먼저 실행해 Capsule 의 verification_commands "
                    "실행 기록으로 채운 뒤, 출력된 값을 임의로 고치지 말고 그대로 쓰십시오."
                )
                parts.append(
                    "최종 검증 직전 `git merge --no-edit main` 을 한 번 실행한 뒤 "
                    "`python3 scripts/orca_run_verification.py` 를 돌려라. "
                    "병합 결과 tree 가 브랜치 tree 와 같아지면 premerge 전량 시험이 "
                    "같은 tree 의 실행 기록을 재사용한다."
                )
                parts.append(
                    f"완료 보고 전송 시에는 직접 orca orchestration send 를 실행하지 말고 "
                    f"`python3 scripts/orca_worker_done_guard.py {guard_args}` "
                    "단일 검증 진입점 명령을 실행하십시오."
                )
                parts.append(
                    "가드가 거부되면 stderr 의 실패를 고친 뒤 orca_run_verification.py 를 "
                    "다시 실행하고 가드를 다시 실행하라."
                )
        if dispatch_id:
            parts.append(f"worker_done 전송 시 dispatchId 는 {dispatch_id} 입니다.")

    if delivery_probe:
        # 코디네이터가 이번 시도의 도달을 확인하는 표지입니다. 워커는 아무
        # 조치도 하지 않아도 되며, 화면에 남는 것만으로 목적을 다합니다.
        parts.append(f"(전달 확인 표지: {delivery_probe} - 별도 조치 불필요)")
    return " ".join(parts)


def bare_directory_write_scopes(allowed_write: list[str], repo_root: Path) -> list[str]:
    """하위를 포함하지 못하는 디렉터리 항목을 찾아냅니다.

    `matches_any` 는 `src/app/static` 을 그 경로 하나로만 봅니다. 하위까지
    허용하려면 `src/app/static/...` 으로 적어야 하는데, 디렉터리 이름만 쓰면
    선언은 통과하고 게이트 2 에서만 터집니다. 2026-08-25 에 CDN 자산 로컬화
    Task 가 이 형태로 26건을 범위 초과로 맞았습니다. 워커 산출물은 의도 안에
    있었고 Capsule 표기만 틀린 경우였습니다.
    """
    suspicious: list[str] = []
    for entry in allowed_write:
        cleaned = entry.strip().rstrip("/")
        if not cleaned or cleaned.endswith(("...", "**", "*")):
            continue
        if (repo_root / cleaned).is_dir():
            suspicious.append(cleaned)
    return suspicious


def build_task_spec(objective: str, capsule_path: Path) -> str:
    """Orca Task 의 spec 에 Capsule 의 워크트리 상대 경로를 함께 넣습니다.

    spec 은 `dispatch --inject` 가 워커에게 실제로 전달하는 유일한 본문입니다.
    경로를 여기에 넣으면 워커가 첫 턴부터 정본을 찾을 수 있습니다.

    절대 경로를 넣으면 안 됩니다. 워커는 spec 을 가장 먼저 읽고 그 경로가 가리키는
    저장소로 이동합니다 (2026-08-23 사고, `worktree_relative_capsule_path` 참조).
    """
    summary = objective.strip().replace("\n", " ")
    if char_len(summary) > 400:
        summary = truncate(summary, 400)
    relative_capsule = worktree_relative_capsule_path(capsule_path)
    validate_contained_path(relative_capsule, field_name="capsule_path")
    return (
        f"{summary} 정본 사양(Capsule): 현재 작업 디렉터리의 {relative_capsule}. "
        "현재 작업 디렉터리를 벗어나지 마십시오."
    )


# ---------------------------------------------------------------------------
# Finalize (결함 4 해결: 정확한 종료 코드 산출)
# ---------------------------------------------------------------------------


def finalize_task(
    report_path: Path,
    capsule_path: Path,
    repo: Path,
    worktree_path: Path | None = None,
    base: str = "main",
    branch: str = "HEAD",
    run_reviewer: bool = False,
    reviewer_model: str | None = None,
    strict: bool = True,
    max_diff_chars: int | None = None,
    allow_truncated_diff: bool = False,
    terminal: str | None = None,
    builder_model: str | None = None,
    builder_provider: str | None = None,
) -> dict[str, Any]:
    """worker_done 보고를 검증하고 Level 1/Reviewer 검증 파이프라인을 실행합니다."""
    # 자동 승인 감시기 중지 (Task 종료 시 명시적으로 내림)
    target_terminal = terminal
    if not target_terminal and capsule_path.exists():
        with suppress(Exception):
            cap_data = load_capsule(capsule_path)
            if isinstance(cap_data, dict):
                target_terminal = cap_data.get("terminal") or cap_data.get("terminal_handle")
    if target_terminal:
        stop_auto_approve(target_terminal)

    scripts_dir = Path(__file__).resolve().parent
    result: dict[str, Any] = {
        "execution_mode": "strict" if strict else "allow_skipped_gates",
        "source_branch": branch,
        "target_branch": base,
        "commit": None,
        "target_commit": None,
        "summarize": None,
        "level1": None,
        "reviewer": None,
        "exit_code": 0,
    }

    tool_error = False
    gate_fail = False
    target_repo = worktree_path if worktree_path else repo

    # Level 1 은 리뷰어보다 먼저 돌므로 그 시점에는 리뷰 보고서가 존재할 수
    # 없습니다. 그래서 게이트 5 는 이 호출의 적용 대상이 아니며, 리뷰 계약은
    # 뒤이어 도는 orca_run_reviewer 가 같은 evaluate() 로 판정합니다.
    # 따라서 strict 인데 리뷰어를 돌리지 않으면 리뷰가 통째로 빠집니다.
    # 병합 판정에 쓰는 호출이므로 조용히 통과시키지 않고 거부합니다.
    if strict and not run_reviewer:
        result["level1"] = {
            "error": (
                "strict 모드는 리뷰 검증을 포함해야 합니다. --reviewer 를 함께 지정하거나 "
                "--allow-skipped-gates 로 strict 를 끄십시오."
            ),
            "exit_code": 2,
        }
        result["exit_code"] = 2
        return result

    # 1. summarize_worker_done.py 실행
    summarize_cmd = [
        sys.executable,
        str(scripts_dir / "summarize_worker_done.py"),
        "--report",
        str(report_path),
        "--capsule",
        str(capsule_path),
        "--repo",
        str(target_repo),
        "--json",
    ]
    code_summ, stdout_summ, stderr_summ = _run_command(
        summarize_cmd, timeout=WORKER_SUMMARY_FINALIZE_TIMEOUT
    )
    if code_summ == 2:
        tool_error = True
        result["summarize"] = {
            "error": truncate(stderr_summ.strip() or "요약 도구 오류", 200),
            "exit_code": 2,
        }
    else:
        if code_summ == 1:
            gate_fail = True
        try:
            result["summarize"] = json.loads(stdout_summ)
        except json.JSONDecodeError:
            tool_error = True
            result["summarize"] = {
                "error": "요약 JSON 파싱 실패",
                "raw": truncate(stdout_summ, 200),
                "exit_code": 2,
            }

    # 2. orca_level1_gate.py 실행
    # 명시된 작업 트리가 없으면 검증 대상이 없는 것입니다. 주 저장소로 대체하면
    # 워커 변경분 대신 깨끗한 기본 저장소를 검사해 통과가 조작됩니다.
    if worktree_path is not None and not worktree_path.exists():
        result["level1"] = {
            "error": f"지정된 작업 트리가 없습니다: {worktree_path}",
            "exit_code": 2,
        }
        result["exit_code"] = 2
        return result

    # 검증 명령은 게이트가 Capsule 에서 직접 읽습니다. 여기서 pytest 만 뽑아
    # 넘기던 종전 방식은 npm 등 나머지 검증을 조용히 버렸습니다.
    commit_cmd = ["git", "rev-parse", "--verify", f"{branch}^{{commit}}"]
    code_commit, stdout_commit, stderr_commit = _run_command(
        commit_cmd, cwd=target_repo, timeout=30
    )
    if code_commit != 0 or not stdout_commit.strip():
        result["commit_error"] = truncate(
            stderr_commit.strip() or "검증 대상 commit을 확인할 수 없습니다.", 200
        )
        result["exit_code"] = 2
        return result
    result["commit"] = stdout_commit.strip()

    target_commit_cmd = ["git", "rev-parse", "--verify", f"{base}^{{commit}}"]
    code_target_commit, stdout_target_commit, stderr_target_commit = _run_command(
        target_commit_cmd, cwd=target_repo, timeout=30
    )
    if code_target_commit != 0 or not stdout_target_commit.strip():
        result["target_commit_error"] = truncate(
            stderr_target_commit.strip() or "검증 대상 target commit을 확인할 수 없습니다.", 200
        )
        result["exit_code"] = 2
        return result
    result["target_commit"] = stdout_target_commit.strip()

    level1_cmd = [
        sys.executable,
        str(scripts_dir / "orca_level1_gate.py"),
        "--base",
        base,
        "--branch",
        branch,
        "--repo",
        str(target_repo),
        "--capsule",
        str(capsule_path),
        "--report",
        str(report_path),
        "--json",
    ]
    if strict:
        level1_cmd.append("--strict")
    code_l1, stdout_l1, stderr_l1 = _run_command(level1_cmd, timeout=LEVEL1_FINALIZE_TIMEOUT)
    if code_l1 == 2:
        tool_error = True
        result["level1"] = {
            "error": truncate(stderr_l1.strip() or "Level 1 게이트 도구 오류", 200),
            "exit_code": 2,
        }
    else:
        if code_l1 == 1:
            gate_fail = True
        try:
            result["level1"] = json.loads(stdout_l1)
        except json.JSONDecodeError:
            tool_error = True
            result["level1"] = {
                "error": "Level 1 JSON 파싱 실패",
                "raw": truncate(stdout_l1, 200),
                "exit_code": 2,
            }

    # summarize 결과의 changed_files 와 Level 1 게이트 1 의 git diff 결과 대조
    if isinstance(result.get("summarize"), dict) and isinstance(result.get("level1"), dict):
        summ_data = result["summarize"]
        l1_data = result["level1"]
        summ_changed = summ_data.get("changed_files")
        l1_gates = l1_data.get("gates", {})
        l1_gate1 = l1_gates.get("gate1_changed_files", {})
        l1_changed = l1_gate1.get("changed_files")
        if isinstance(summ_changed, list) and isinstance(l1_changed, list):
            norm_summ = {
                p.strip().lstrip("./").lstrip("/")
                for p in summ_changed
                if isinstance(p, str) and p.strip()
            }
            norm_l1 = {
                p.strip().lstrip("./").lstrip("/")
                for p in l1_changed
                if isinstance(p, str) and p.strip()
            }
            if norm_summ != norm_l1:
                gate_fail = True
                missing = sorted(norm_l1 - norm_summ)
                phantom = sorted(norm_summ - norm_l1)
                result["changed_files_mismatch"] = {
                    "error": "worker_done 보고의 changed_files 가 실제 git diff 와 일치하지 않습니다.",
                    "missing_in_report": missing,
                    "phantom_in_report": phantom,
                }

    # 3. orca_run_reviewer.py 실행 (선택)
    if run_reviewer:
        # 리뷰어 모델 결정 (독립 provider 강제)
        actual_reviewer_model: str | None = None
        if reviewer_model is not None:
            actual_reviewer_model = reviewer_model
        else:
            # 빌더의 provider 파악
            b_provider = builder_provider
            if not b_provider and builder_model:
                try:
                    b_provider = provider_for_model(builder_model, strict=False)
                except Exception:
                    b_provider = None
            if not b_provider and target_terminal:
                meta = read_worker_meta(target_terminal)
                if meta and meta.get("model"):
                    try:
                        b_provider = provider_for_model(meta["model"], strict=False)
                    except Exception:
                        b_provider = None
            if not b_provider and capsule_path.exists():
                with suppress(Exception):
                    cap_data = load_capsule(capsule_path)
                    b_model_cap = parse_capsule_scalar(
                        cap_data, "builder_model"
                    ) or parse_capsule_scalar(cap_data, "model")
                    if b_model_cap:
                        b_provider = provider_for_model(b_model_cap, strict=False)
                    if not b_provider:
                        b_provider = parse_capsule_scalar(cap_data, "builder_provider")
            if not b_provider and report_path.exists():
                with suppress(Exception):
                    rep_data = load_report(report_path)
                    if isinstance(rep_data, dict) and rep_data.get("model"):
                        b_provider = provider_for_model(rep_data["model"], strict=False)

            # 위험도 및 쓰기 범위 파악
            risk = "medium"
            has_write_scope = False
            if capsule_path.exists():
                with suppress(Exception):
                    cap_data = load_capsule(capsule_path)
                    risk = classify_from_capsule(capsule_path).get("risk", "medium")
                    has_write_scope = bool(parse_capsule_list(cap_data, "allowed_write_files"))

            # 독립 리뷰어 모델 라우팅
            if normalize_provider_hint(b_provider) != UNKNOWN_PROVIDER:
                try:
                    routed = select_model(
                        role="reviewer",
                        risk=risk,
                        has_write_scope=has_write_scope,
                        builder_provider=b_provider,
                        exclude_providers=[b_provider],
                    )
                    actual_reviewer_model = routed["primary_model"]
                except ModelRoutingError as exc:
                    tool_error = True
                    result["reviewer"] = {
                        "error": truncate(f"독립 리뷰어 모델 라우팅 실패: {exc}", 400),
                        "exit_code": 2,
                    }
                    result["exit_code"] = 2
                    return result
            else:
                try:
                    routed = select_model(
                        role="reviewer",
                        risk=risk,
                        has_write_scope=has_write_scope,
                    )
                    actual_reviewer_model = routed["primary_model"]
                except ModelRoutingError as exc:
                    tool_error = True
                    result["reviewer"] = {
                        "error": truncate(f"리뷰어 모델 라우팅 실패: {exc}", 400),
                        "exit_code": 2,
                    }
                    result["exit_code"] = 2
                    return result
                result["reviewer_warning"] = (
                    "빌더 provider 를 알 수 없어 독립 provider 제외를 적용하지 못했습니다."
                )

        reviewer_out = report_path.parent / f"{report_path.stem}_review.json"
        reviewer_cmd = [
            sys.executable,
            str(scripts_dir / "orca_run_reviewer.py"),
            "--capsule",
            str(capsule_path),
            "--out",
            str(reviewer_out),
            "--diff-base",
            base,
            "--diff-branch",
            branch,
            "--repo",
            str(target_repo),
            "--model",
            actual_reviewer_model,
            "--json",
        ]
        if max_diff_chars is not None:
            reviewer_cmd += ["--max-diff-chars", str(max_diff_chars)]
        if allow_truncated_diff:
            reviewer_cmd.append("--allow-truncated-diff")
        code_rev, stdout_rev, stderr_rev = _run_command(reviewer_cmd, timeout=600)
        if code_rev == 2:
            tool_error = True
            # 리뷰어는 진단 메시지를 stdout JSON 의 error 필드로 내보낸다.
            # stderr 만 읽으면 원인을 알 수 없는 "리뷰어 도구 오류" 만 남는다.
            detail = stderr_rev.strip()
            if not detail:
                try:
                    detail = str(json.loads(stdout_rev).get("error") or "").strip()
                except json.JSONDecodeError:
                    detail = stdout_rev.strip()
            result["reviewer"] = {
                "error": truncate(detail or "리뷰어 도구 오류", 400),
                "exit_code": 2,
            }
        else:
            if code_rev == 1:
                gate_fail = True
            try:
                result["reviewer"] = json.loads(stdout_rev)
            except json.JSONDecodeError:
                tool_error = True
                result["reviewer"] = {
                    "error": "리뷰어 JSON 파싱 실패",
                    "raw": truncate(stdout_rev, 200),
                    "exit_code": 2,
                }

    # 종합 종료 코드 결정 (규칙: 도구오류/파싱실패 2, 게이트실패/계약위반 1, 전부 깨끗 0)
    if tool_error:
        final_exit_code = 2
    elif gate_fail:
        final_exit_code = 1
    else:
        final_exit_code = 0

    result["exit_code"] = final_exit_code
    return result


# ---------------------------------------------------------------------------
# Worker Release (워커 회수 및 감시기 정리)
# ---------------------------------------------------------------------------


def release_worker(
    dispatch_id: str,
    terminal: str | None = None,
    capsule_path: Path | None = None,
    task_id: str | None = None,
    capsule_dir: Path | str | None = None,
    command_runner: Callable[..., tuple[int, str, str]] | None = None,
) -> dict[str, Any]:
    """워커를 회수하고 대상 터미널의 자동 승인 감시기를 함께 중지합니다.

    절차:
    1. orca orchestration worker-release --dispatch <dispatch_id> 실행
    2. worker-release 성공/실패 여부와 무관하게 대상 터미널의 stop_auto_approve 실행
    3. 터미널 핸들 해석 순서: 명시 인자 -> Capsule -> worker-show
    4. 핸들을 끝내 찾지 못하면 감시기 정리를 건너뛰고 비정상 종료 코드 반환
    5. retained 시 안내 문구 포함 (창은 자동으로 닫지 않으며 --tab 사용 금지)
    """
    runner = command_runner if command_runner is not None else _run_command

    # 1. worker-release 실행
    cmd_rel = ["orca", "orchestration", "worker-release", "--dispatch", dispatch_id]
    code_rel, stdout_rel, stderr_rel = runner(cmd_rel)

    # retained 감지 (문자열 또는 JSON 파싱)
    is_retained = False
    stdout_lower = (stdout_rel or "").lower()
    if "retained" in stdout_lower or "no_owned_resource" in stdout_lower:
        is_retained = True
    else:
        with suppress(Exception):
            rel_json = json.loads(stdout_rel)
            if isinstance(rel_json, dict):
                res_obj = rel_json.get("result", rel_json)
                if isinstance(res_obj, dict) and (
                    res_obj.get("terminalState") == "retained"
                    or res_obj.get("retained") is True
                    or res_obj.get("status") == "retained"
                ):
                    is_retained = True

    # 2. 대상 터미널 핸들 해석 (우선순위: 명시 인자 -> Capsule -> worker-show)
    target_terminal: str | None = terminal.strip() if terminal and terminal.strip() else None
    terminal_source: str | None = "explicit" if target_terminal else None

    # (2) Capsule 에서 탐색
    if not target_terminal:
        resolved_capsule_path: Path | None = None
        if capsule_path:
            cpath = Path(capsule_path)
            if cpath.is_file():
                resolved_capsule_path = cpath
            elif (cpath / "capsule.yaml").is_file():
                resolved_capsule_path = cpath / "capsule.yaml"
        if not resolved_capsule_path and task_id:
            cdir = Path(capsule_dir or ".orca/capsules")
            for cand in (cdir / task_id / "capsule.yaml", cdir / f"{task_id}.yaml"):
                if cand.is_file():
                    resolved_capsule_path = cand
                    break
        if not resolved_capsule_path:
            cdir = Path(capsule_dir or ".orca/capsules")
            cand_direct = cdir / dispatch_id / "capsule.yaml"
            if cand_direct.is_file():
                resolved_capsule_path = cand_direct
            elif cdir.is_dir():
                for cand in cdir.glob("*/capsule.yaml"):
                    with suppress(Exception):
                        data = load_capsule(cand)
                        t_id = (
                            data.get("task_id")
                            if isinstance(data, dict)
                            else parse_capsule_scalar(str(data), "task_id")
                        )
                        d_id = (
                            data.get("dispatch_id")
                            if isinstance(data, dict)
                            else parse_capsule_scalar(str(data), "dispatch_id")
                        )
                        if t_id == dispatch_id or d_id == dispatch_id:
                            resolved_capsule_path = cand
                            break

        if resolved_capsule_path and resolved_capsule_path.is_file():
            with suppress(Exception):
                cap_data = load_capsule(resolved_capsule_path)
                cand_term = None
                if isinstance(cap_data, dict):
                    cand_term = cap_data.get("terminal") or cap_data.get("terminal_handle")
                elif isinstance(cap_data, str):
                    cand_term = parse_capsule_scalar(cap_data, "terminal") or parse_capsule_scalar(
                        cap_data, "terminal_handle"
                    )
                if cand_term and str(cand_term).strip():
                    target_terminal = str(cand_term).strip()
                    terminal_source = "capsule"

    # (3) worker-show 에서 탐색
    if not target_terminal:
        cmd_show = ["orca", "orchestration", "worker-show", "--dispatch", dispatch_id, "--json"]
        code_show, stdout_show, _ = runner(cmd_show)
        if code_show == 0 and stdout_show:
            with suppress(Exception):
                show_data = json.loads(stdout_show)
                if isinstance(show_data, dict):
                    res = show_data.get("result", show_data)
                    worker_obj = (
                        res.get("worker")
                        if isinstance(res, dict) and isinstance(res.get("worker"), dict)
                        else None
                    )
                    if not worker_obj and isinstance(show_data.get("worker"), dict):
                        worker_obj = show_data["worker"]
                    if isinstance(worker_obj, dict):
                        cand_handle = worker_obj.get("agent_terminal_handle")
                        if cand_handle and str(cand_handle).strip():
                            target_terminal = str(cand_handle).strip()
                            terminal_source = "worker-show"

    # retained 안내 문구 작성 (창 단위 수동 종료 권고, --tab 사용 금지)
    retained_notice: str | None = None
    if is_retained:
        handle_placeholder = target_terminal or "<handle>"
        retained_notice = (
            f"터미널이 유지(retained)되었습니다. 재사용된 터미널이므로 창이 자동으로 닫히지 않습니다. "
            f"창을 종료하려면 다음 명령을 사용하십시오: orca terminal close --terminal {handle_placeholder} (--tab 사용 금지)"
        )

    # 3. 자동 승인 감시기 중지 (worker-release 성공/실패 여부와 무관하게 핸들이 있으면 반드시 실행)
    watcher_stopped = False
    watcher_skipped = False
    watcher_message = ""

    if target_terminal:
        success, msg = stop_auto_approve(target_terminal)
        remove_worker_meta(target_terminal)
        watcher_stopped = success
        watcher_message = msg
    else:
        watcher_stopped = False
        watcher_skipped = True
        watcher_message = "터미널 핸들을 찾을 수 없어 감시기 정리를 건너뛰었습니다."

    # 4. 종료 코드 결정 (핸들 미확인 시 비정상 종료 코드 필수, release 실패 시에도 비정상 종료)
    if target_terminal is None:
        exit_code = 1
    elif code_rel != 0:
        exit_code = code_rel if code_rel > 0 else 1
    else:
        exit_code = 0

    return {
        "dispatch_id": dispatch_id,
        "terminal": target_terminal,
        "terminal_source": terminal_source,
        "release_exit_code": code_rel,
        "release_stdout": stdout_rel,
        "release_stderr": stderr_rel,
        "release_succeeded": code_rel == 0,
        "retained": is_retained,
        "retained_notice": retained_notice,
        "watcher_stopped": watcher_stopped,
        "watcher_skipped": watcher_skipped,
        "watcher_message": watcher_message,
        "exit_code": exit_code,
    }


# ---------------------------------------------------------------------------
# CLI 명령어 핸들러
# ---------------------------------------------------------------------------


def cmd_expand(args: argparse.Namespace) -> int:
    intent_path = Path(args.intent)
    if not intent_path.exists():
        sys.stderr.write(f"오류: Intent 파일 없음: {intent_path}\n")
        return 2

    intent_text = intent_path.read_text(encoding="utf-8")
    try:
        intent = parse_intent(intent_text)
    except ValueError as err:
        sys.stderr.write(f"오류: {err}\n")
        return 2
    if is_operational_intent_path(intent_path):
        intent["_industry_scope_required"] = True
        intent["_report_contract_required"] = True

    out_path = Path(args.out)
    diagnostics: dict[str, Any] = {}
    diag_token = _COMMON_RULE_DIAGNOSTICS.set(diagnostics)
    try:
        capsule = expand_intent_to_capsule(
            intent,
            task_id=args.task_id,
            run_id=args.run_id,
            capsule_path=out_path,
        )
    except ValueError as err:
        sys.stderr.write(f"오류: {err}\n")
        return 2
    finally:
        _COMMON_RULE_DIAGNOSTICS.reset(diag_token)
    _emit_common_rule_warnings(diagnostics.get("common_rule_warnings", []))
    excluded_rules = diagnostics.get(COMMON_RULE_EXCLUSION_FIELD, [])

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(capsule, encoding="utf-8")

    parsed_task_id = (
        parse_capsule_scalar(capsule, "task_id") or intent.get("task_id") or "auto-generated"
    )
    parsed_role = parse_capsule_scalar(capsule, "role") or intent.get("role", "builder")
    write_files = parse_capsule_list(capsule, "allowed_write_files")

    if args.json:
        data = {
            "capsule_path": str(out_path),
            "char_count": char_len(capsule),
            "task_id": parsed_task_id,
            "risk": intent.get("risk", "medium"),
            "role": parsed_role,
            "write_files_count": len(write_files),
            COMMON_RULE_EXCLUSION_FIELD: excluded_rules,
            "common_rule_warnings": diagnostics.get("common_rule_warnings", []),
        }
        print(json.dumps(data, ensure_ascii=False, indent=2))
    else:
        print(f"Capsule 생성 완료: {out_path}")
        print(f"  문자 수: {char_len(capsule)}")
        print(f"  위험도:  {intent.get('risk', 'medium')}")
        print(f"  역할:    {parsed_role}")
        print(f"  쓰기 범위: {len(write_files)}개 항목")
        if excluded_rules:
            print(f"  제외한 공통 규칙: {len(excluded_rules)}개")
            for item in excluded_rules:
                print(f"    - {item['rule']} ({item['label']}): {item['reason']}")

    return 0


# 코디네이터가 워커 없이 직접 쓴 브랜치의 최소 Capsule 입니다. Orca Task 를 만들지
# 않고 명령행 인자만으로 Intent 를 구성하므로, 게이트 2(쓰기 범위)와 게이트 3(검증
# 능력)을 --strict 로 강제할 근거 파일을 워커 Dispatch 없이도 만들 수 있습니다.
COORDINATOR_SLUG_RE = re.compile(r"^[a-z0-9-]+$")
COORDINATOR_GROUND_TRUTH = "코디네이터 직접 작성 브랜치의 게이트 2·3 판정용 최소 Capsule 이다"
COORDINATOR_REVIEW_CHECKLIST: tuple[dict[str, str], ...] = (
    {
        "id": "scope_expanded",
        "question": "allowed_write_files 범위 밖 파일이 변경됐는가",
        "defect_when": "yes",
        "how": "git diff --name-only main...HEAD 를 허용 범위와 대조한다",
    },
)


def strip_worker_report_declaration(capsule: str) -> str:
    """Capsule 에서 워커 보고 선언 줄을 제거합니다.

    코디네이터가 직접 쓴 브랜치에는 원리상 워커 보고가 없습니다. 그런데
    expand_intent_to_capsule 은 역할 기본 보고 경로로 report_path 를 채우고,
    게이트 6 은 Capsule 에 report_path 가 있으면 보고 파일을 요구하므로
    --strict 가 'worker_done 보고 파일 없음' 으로 실패합니다. expand 의 기존
    호출자(expand, create, dispatch, rework) 출력은 그대로 두고 이 경로에서만
    보고 선언 세 곳, 곧 report_path 줄과 return_contract 줄, artifact_paths
    목록의 보고 파일 경로 항목과 도구가 넣은 보고 작성 fact 한 줄만 지웁니다.
    작성자가 적은 report_path·전송 도구 언급 fact 는 건드리지 않습니다.
    """
    report_path = parse_capsule_scalar(capsule, "report_path")
    if not report_path:
        return capsule

    injected_report_line = f'- fact: "{_escape(BUILDER_REPORT_DECLARATION_FACT)}"'
    report_item = f'- "{report_path}"'
    kept: list[str] = []
    in_artifact_paths = False
    for line in capsule.splitlines():
        stripped = line.strip()
        if in_artifact_paths:
            if stripped.startswith("- "):
                if stripped != report_item:
                    kept.append(line)
                continue
            in_artifact_paths = False
        if stripped.startswith("artifact_paths:"):
            in_artifact_paths = True
            kept.append(line)
            continue
        if stripped.startswith(("report_path:", "return_contract:")):
            continue
        if stripped == injected_report_line:
            continue
        kept.append(line)
    return "\n".join(kept) + "\n"


def cmd_coordinator_capsule(args: argparse.Namespace) -> int:
    """워커 없이 코디네이터가 직접 쓴 브랜치용 최소 Capsule 을 만듭니다.

    Orca Task 를 만들지 않고 orca CLI 를 호출하지도 않습니다. 명령행 인자만으로
    메모리에서 최소 Intent 를 구성해 expand_intent_to_capsule 로 Capsule 을
    생성하므로, 워커 Dispatch 없이도 게이트 2(쓰기 범위)와 게이트 3(검증 능력)을
    --strict 로 강제할 근거 파일이 생깁니다.
    """
    slug = str(args.slug or "").strip()
    if not COORDINATOR_SLUG_RE.fullmatch(slug):
        sys.stderr.write(f"오류: --slug 는 영문 소문자·숫자·하이픈만 허용합니다: '{args.slug}'\n")
        return 2

    scope = [str(item).strip() for item in (args.scope or []) if str(item).strip()]
    if not scope:
        sys.stderr.write("오류: --scope 는 1개 이상 필요합니다.\n")
        return 2

    task_id = f"coord_{slug}"
    out_path = (
        Path(args.out)
        if getattr(args, "out", None)
        else Path(f".orca/capsules/{task_id}/capsule.yaml")
    )
    if out_path.exists():
        sys.stderr.write(f"오류: --out 파일이 이미 존재합니다. 덮어쓰지 않습니다: {out_path}\n")
        return 2

    intent: dict[str, Any] = {
        "schema": "ORCA_TASK_INTENT_V1",
        "role": "builder",
        "risk": "low",
        "objective": args.objective,
        "scope": scope,
        "ground_truth": [COORDINATOR_GROUND_TRUTH],
        "review_checklist": [dict(item) for item in COORDINATOR_REVIEW_CHECKLIST],
        "industry_scope": "all(코디네이터 직접 변경의 병합 범위 선언이며 업종 과업 배정이 아님)",
    }

    try:
        capsule = expand_intent_to_capsule(
            intent,
            task_id=task_id,
            capsule_path=out_path,
        )
    except ValueError as err:
        sys.stderr.write(f"오류: {err}\n")
        return 2

    capsule = strip_worker_report_declaration(capsule)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(capsule, encoding="utf-8")

    allowed_write = parse_capsule_list(capsule, "allowed_write_files")
    verification_commands = parse_capsule_list(capsule, "verification_commands")

    if getattr(args, "json", False):
        print(
            json.dumps(
                {
                    "capsule_path": str(out_path),
                    "task_id": task_id,
                    "allowed_write_files": allowed_write,
                    "verification_commands": verification_commands,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        print(f"Capsule 생성 완료: {out_path}")
        print(f"  task_id: {task_id}")
        print("  allowed_write_files:")
        for item in allowed_write:
            print(f"    - {item}")
        print("  verification_commands:")
        for item in verification_commands:
            print(f"    - {item}")

    return 0


def _maybe_json(text: str) -> Any:
    """JSON 이면 파싱해서, 아니면 원문 문자열로 돌려줍니다."""
    if not text or not text.strip():
        return None
    try:
        return json.loads(text)
    except (json.JSONDecodeError, ValueError):
        return text.strip()


def extract_created_task_id(payload: Any) -> str | None:
    """task-create 응답에서 Task ID 를 꺼냅니다.

    Orca 응답 형태는 바뀌어 왔습니다. 2026-11-03 실측은
    `{"ok": true, "result": {"taskId": "task_...", "status": "ready"}}` 이고,
    그 이전 형태는 `{"result": {"task": {"id": "task_..."}}}` 입니다. 한 형태만
    읽으면 Task 가 실제로 만들어진 뒤에도 ID 를 못 찾아 실패로 처리합니다.
    후보를 순서대로 보고 처음으로 비어 있지 않은 문자열을 씁니다.
    """
    if not isinstance(payload, dict):
        return None

    candidates: list[Any] = []
    result = payload.get("result")
    if isinstance(result, dict):
        candidates.append(result.get("taskId"))
        candidates.append(result.get("task_id"))
        task = result.get("task")
        if isinstance(task, dict):
            candidates.append(task.get("id"))
            candidates.append(task.get("taskId"))
    candidates.append(payload.get("taskId"))
    candidates.append(payload.get("task_id"))
    top_task = payload.get("task")
    if isinstance(top_task, dict):
        candidates.append(top_task.get("id"))

    for candidate in candidates:
        if isinstance(candidate, str) and candidate.strip():
            return candidate.strip()
    return None


def _deliver_capsule_notice(
    args: argparse.Namespace,
    task_id: str,
    capsule_path: Path,
    intent: dict[str, Any],
) -> dict[str, Any]:
    """기동 직후 Capsule 정본 경로를 워커 터미널에 투입합니다.

    터미널 부착 경로에서만 가능합니다. worker-start 로 기동한 감독 워커는
    핸들을 즉시 알 수 없으므로 건너뛰고 그 사실을 상태로 남깁니다.
    """
    if getattr(args, "no_capsule_notice", False):
        return {"status": "skipped", "reason": "no_capsule_notice"}
    if not args.terminal:
        return {"status": "skipped", "reason": "no_terminal_handle"}

    dispatch_id = resolve_dispatch_id(task_id)
    role = intent.get("role")
    rel_capsule = worktree_relative_capsule_path(capsule_path)
    # Windows 에서 str(Path) 는 역슬래시를 써 Capsule 의 '/' 경로와 어긋납니다.
    rel_parent = Path(rel_capsule).parent.as_posix()

    # 보고 경로 정본 순서는 Capsule 파일, Intent, 역할별 기본값입니다. Capsule 을
    # 읽지 못해도 고지 자체는 보내야 하므로 예외를 삼키고 다음 순서로 넘어갑니다.
    capsule_report_path: str | None = None
    try:
        if capsule_path.is_file():
            capsule_report_path = parse_capsule_scalar(
                capsule_path.read_text(encoding="utf-8"), "report_path"
            )
    except (OSError, UnicodeDecodeError):
        capsule_report_path = None

    intent_report_path = str(intent.get("report_path") or "").strip() or None
    if capsule_report_path and intent_report_path and capsule_report_path != intent_report_path:
        sys.stderr.write(
            f"경고: Capsule report_path({capsule_report_path})와 Intent report_path({intent_report_path})가 "
            "달라 Capsule 값을 씁니다.\n"
        )
    report_path = (
        capsule_report_path or intent_report_path or role_default_report_path(rel_parent, role)
    )
    delivery_probe = new_delivery_probe()
    try:
        text = build_capsule_notice(
            capsule_path,
            report_path=str(report_path),
            dispatch_id=dispatch_id,
            delivery_probe=delivery_probe,
            worktree_path=getattr(args, "worktree", None),
            role=role,
            assignee_handle=args.terminal,
        )
    except ValueError as err:
        sys.stderr.write(f"경고: Capsule 고지문 작성 실패: {err}\n")
        return {"status": "failed", "reason": str(err), "dispatch_id": dispatch_id}

    code, stdout, stderr = terminal_send(args.terminal, text)
    if code == 0 and _launch_succeeded(stdout, expect_json=True):
        # 긴 고지문은 OpenCode TUI 뷰포트에서 잘리거나 줄바꿈으로 밀려날 수
        # 있습니다. 짧은 probe 확인문을 뒤이어 보내 도달 표지가 화면에 남도록
        # 합니다. 실패해도 본문 전송 자체는 성립하므로 경고만 남깁니다.
        try:
            probe_code, probe_out, probe_err = terminal_send(
                args.terminal, f"전달 확인 표지: {delivery_probe}", timeout=30
            )
            if probe_code != 0 or not _launch_succeeded(probe_out, expect_json=True):
                detail = (
                    (probe_err or "").strip() or _extract_cli_error(probe_out) or "알 수 없는 오류"
                )
                sys.stderr.write(f"경고: 도달 표지 확인문 전송 실패: {detail}\n")
        except Exception as exc:
            sys.stderr.write(f"경고: 도달 표지 확인문 전송 중 예외 발생: {exc}\n")
        return {
            "status": "sent",
            "dispatch_id": dispatch_id,
            "chars": char_len(text),
            "delivery_probe": delivery_probe,
        }

    reason = stderr.strip() or _extract_cli_error(stdout) or "알 수 없는 오류"
    sys.stderr.write(
        f"경고: Capsule 고지 전송 실패: {reason}\n"
        f"워커가 Capsule 을 읽지 못한 상태로 작업할 수 있습니다. 수동 전달이 필요합니다.\n"
    )
    return {"status": "failed", "reason": reason, "dispatch_id": dispatch_id}


def cmd_create(args: argparse.Namespace) -> int:
    """Intent 를 Capsule 로 확장하고 그 경로를 담은 Orca Task 를 만듭니다.

    Task 의 spec 은 `dispatch --inject` 가 워커에게 전달하는 유일한 본문이라,
    Capsule 경로를 여기에 넣어야 워커가 첫 턴부터 정본을 찾습니다.
    Orca 가 반환한 실제 Task ID 로 Capsule 내부 task_id 및 디렉터리를 확정합니다.
    """
    intent_path = Path(args.intent)
    if not intent_path.exists():
        sys.stderr.write(f"오류: Intent 파일 없음: {intent_path}\n")
        return 2

    intent_text = intent_path.read_text(encoding="utf-8")
    try:
        intent = parse_intent(intent_text)
    except ValueError as err:
        sys.stderr.write(f"오류: {err}\n")
        return 2
    if is_operational_intent_path(intent_path):
        intent["_industry_scope_required"] = True
        intent["_report_contract_required"] = True
    task_id = args.task_id or intent.get("task_id") or f"task_{intent_path.stem}"

    # 위험 등급 정책 검증 (게이트 0: 위험 등급 하한 및 Run 바인딩)
    # --skip-risk-tier 로 건너뛸 수 있으나 운영 Intent 에서는 권장하지 않음
    if not getattr(args, "skip_risk_tier", False):
        tier_intent = dict(intent)
        risk_explicit = bool(re.search(r"(?m)^\s*risk\s*:", intent_text))
        # risk 미기재 Intent 는 core 경로가 걸릴 때만 보수적으로 high 로 간주해
        # 명시 승인(--allow-core)을 요구한다. 일반 경로는 기본 medium 으로 둔다.
        if not risk_explicit and tier_floor_from_scope(intent.get("scope", [])) == "core":
            tier_intent["risk"] = "high"
        ok, msg, detail = validate_intent_risk_tier(tier_intent, run_id=args.run_id)
        if not ok and detail.get("binding_failed") and args.run_id == DEFAULT_RUN_ID:
            sys.stderr.write(
                f"경고: Run 바인딩을 확인하지 못했습니다({msg}). "
                "비-Orca/시험 환경으로 간주하고 계속 진행합니다.\n"
            )
            detail["run_binding"] = f"skipped:{msg}"
            ok = True
        if not ok:
            sys.stderr.write(f"오류 [risk_tier_gate]: {msg}\n")
            if getattr(args, "json", False):
                print(
                    json.dumps(
                        {
                            "error": "risk_tier_rejected",
                            "status": "risk_tier_rejected",
                            "task_id": task_id,
                            "message": msg,
                            "detail": detail,
                            "exit_code": 6,
                        },
                        ensure_ascii=False,
                        indent=2,
                    )
                )
            else:
                sys.stderr.write(f"  바닥 등급: {detail.get('floor_tier')}\n")
                sys.stderr.write(
                    f"  Intent 등급: {detail.get('intent_tier')} (risk={detail.get('intent_risk')})\n"
                )
                sys.stderr.write(f"  쓰기 범위: {', '.join(detail.get('scope', [])) or '(없음)'}\n")
                sys.stderr.write(f"  Run 바인딩: {detail.get('run_binding')}\n")
            return 6

        effective_tier = detail.get("floor_tier", "explore")
        intent_tier = detail.get("intent_tier", effective_tier)
        if tier_value(intent_tier) > tier_value(effective_tier):
            effective_tier = intent_tier
        tier_policy = get_tier_policy(effective_tier)
        approval_level = tier_policy.get("approval_level", "auto")
        allow_core = bool(getattr(args, "allow_core", False))
        if approval_level == "explicit" and not allow_core:
            # risk 를 생략한 Intent 도 high/core 로 간주했으므로 예외 없이 거부한다.
            risk_note = "" if risk_explicit else " (risk 미기재 Intent)"
            message = (
                f"{effective_tier} 등급{risk_note}은 명시적 승인(approval_level={approval_level})이 필요합니다. "
                "Intent 의 risk 를 상향하거나 --allow-core 로 명시 승인하십시오."
            )
            sys.stderr.write(f"오류 [core_approval_required]: {message}\n")
            if getattr(args, "json", False):
                print(
                    json.dumps(
                        {
                            "error": "core_approval_required",
                            "status": "core_approval_required",
                            "task_id": task_id,
                            "tier": effective_tier,
                            "approval_level": approval_level,
                            "message": message,
                            "exit_code": 6,
                        },
                        ensure_ascii=False,
                        indent=2,
                    )
                )
            return 6
        elif approval_level == "explicit" and allow_core:
            sys.stderr.write("알림: --allow-core 명시 승인으로 core 작업을 진행합니다.\n")

        min_model_tier = tier_policy.get("min_model_tier")
        intent_model = str(intent.get("model") or intent.get("worker_model") or "")
        if min_model_tier:
            if not intent_model:
                sys.stderr.write(
                    f"경고: {effective_tier} 등급 권장 최소 모델 tier={min_model_tier} 이지만 Intent 에 모델 정보가 없습니다.\n"
                )
            else:
                model_rank = MODEL_TIER_RANK.get(intent_model)
                if model_rank is not None and model_rank < int(min_model_tier):
                    sys.stderr.write(
                        f"경고: Intent 모델 {intent_model}(tier {model_rank}) 이 {effective_tier} 등급 최소 모델 tier={min_model_tier} 보다 낮습니다.\n"
                    )
        if getattr(args, "json", False) and detail:
            sys.stderr.write(
                f"위험 등급 검증 통과: floor={detail.get('floor_tier')}, intent={detail.get('intent_tier')}, run={detail.get('run_binding')}\n"
            )
    else:
        sys.stderr.write("경고: --skip-risk-tier 지정으로 위험 등급 검증을 건너뜁니다.\n")

    # 리뷰 회차 상한 (게이트 12 와 같은 판정). Task ID 접미사가 아니라 원 빌더
    # Task 를 기준으로 세므로 이름을 새로 붙여 만든 리뷰 Task 도 상한에 걸립니다.
    intent_target = intent_review_target(intent) if intent.get("role") == "reviewer" else ""
    cli_target = (
        intent_review_target({"deps": args.deps})
        if intent.get("role") == "reviewer" and getattr(args, "deps", None)
        else ""
    )
    if intent_target and cli_target and intent_target != cli_target:
        message = (
            "reviewer Intent 의 대상 빌더 Task 와 --deps 의 첫 Task 가 다릅니다. "
            f"Intent 대상: {intent_target}, CLI 대상: {cli_target}. 하나의 원 빌더 Task 로 맞추십시오."
        )
        sys.stderr.write(f"오류 [review_target_mismatch]: {message}\n")
        if getattr(args, "json", False):
            print(
                json.dumps(
                    {
                        "error": "review_target_mismatch",
                        "status": "review_target_mismatch",
                        "task_id": task_id,
                        "role": "reviewer",
                        "intent_review_target_task_id": intent_target,
                        "cli_review_target_task_id": cli_target,
                        "message": message,
                        "exit_code": 5,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
        return 5
    review_target = cli_target or intent_target
    capsule_intent = intent
    if cli_target and intent.get("role") == "reviewer":
        capsule_intent = dict(intent)
        capsule_intent["target_task"] = cli_target
    review_round: dict[str, Any] | None = None
    if intent.get("role") == "reviewer" and not review_target:
        # 대상을 밝히지 않은 리뷰는 몇 회차인지 셀 수 없습니다. 그대로 발급하면
        # 회차 판정과 게이트 12 집계가 모두 건너뛰어져 상한이 무의미해집니다.
        message = (
            "reviewer Intent 에 대상 빌더 Task 가 없습니다. "
            "target_task(또는 target_task_id, builder_task, deps, CLI --deps)로 원 빌더 Task 를 밝혀야 "
            "리뷰 회차 상한을 셀 수 있습니다. "
            f"{REWORK_ROUND_EXCEED_HINT}"
        )
        sys.stderr.write(f"오류 [review_target_missing]: {message}\n")
        if getattr(args, "json", False):
            print(
                json.dumps(
                    {
                        "error": "review_target_missing",
                        "status": "review_target_missing",
                        "task_id": task_id,
                        "role": "reviewer",
                        "message": message,
                        "exit_code": 5,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
        return 5
    if review_target:
        review_round = review_round_status(
            Path(args.capsule_dir),
            review_target,
            allow_exceed=bool(getattr(args, "allow_rework_round_exceed", False)),
        )
        if not review_round["allowed"]:
            message = (
                f"원 빌더 Task {review_round['original_task_id']} 의 "
                f"{review_round['judged_round']}회차 리뷰 - 상한 {review_round['limit']} 초과. "
                f"{review_round['hint']}"
            )
            sys.stderr.write(f"오류 [review_round_limit]: {message}\n")
            if getattr(args, "json", False):
                print(
                    json.dumps(
                        {
                            "error": "review_round_limit_exceeded",
                            "status": "review_round_limit_exceeded",
                            "task_id": task_id,
                            "review_target_task_id": review_target,
                            "round": review_round,
                            "message": message,
                            "exit_code": 5,
                        },
                        ensure_ascii=False,
                        indent=2,
                    )
                )
            return 5

    # 정본 스킬 영수증 게이트 (2층 검증)
    if getattr(args, "skip_skill_receipt", False):
        sys.stderr.write(
            "경고: --skip-skill-receipt 지정으로 정본 스킬 영수증 검사를 건너뜁니다.\n"
        )
    else:
        receipt_check = verify_skill_receipt()
        if not receipt_check["ok"]:
            err_msg = receipt_check["reason"]
            fix_cmd = receipt_check.get(
                "fix_command", "python3 scripts/orca_skill_receipt.py issue"
            )
            sys.stderr.write(f"오류 [skill_receipt_gate]: {err_msg}\n")
            sys.stderr.write(f"해소 명령: {fix_cmd}\n")
            if getattr(args, "json", False):
                print(
                    json.dumps(
                        {
                            "error": "skill_receipt_invalid",
                            "origin": "skill_receipt_gate",
                            "task_id": task_id,
                            "reason": err_msg,
                            "fix_command": fix_cmd,
                            "exit_code": 4,
                        },
                        ensure_ascii=False,
                        indent=2,
                    )
                )
            return 4

    builder_problems = validate_builder_intent(capsule_intent)
    if capsule_intent.get("_report_contract_required"):
        builder_problems += validate_report_contract_intent(capsule_intent)
    if builder_problems:
        message = "빌더 Intent 필수 칸이 빠졌거나 뜻 없는 자리표시 문장입니다: " + "; ".join(
            builder_problems
        )
        sys.stderr.write(f"오류 [intent_fields]: {message}\n")
        if getattr(args, "json", False):
            print(
                json.dumps(
                    {
                        "error": "intent_fields_rejected",
                        "status": "intent_fields_rejected",
                        "task_id": task_id,
                        "problems": builder_problems,
                        "message": message,
                        "exit_code": 2,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
        return 2

    exclusion_problems = validate_common_rule_exclusions(capsule_intent)
    if exclusion_problems:
        message = f"{COMMON_RULE_EXCLUSION_FIELD} 칸이 올바르지 않습니다: " + "; ".join(
            exclusion_problems
        )
        sys.stderr.write(f"오류 [common_rule_exclusion]: {message}\n")
        if getattr(args, "json", False):
            print(
                json.dumps(
                    {
                        "error": "common_rule_exclusion_rejected",
                        "status": "common_rule_exclusion_rejected",
                        "task_id": task_id,
                        "problems": exclusion_problems,
                        "message": message,
                        "exit_code": 2,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
        return 2

    capsule_dir = Path(args.capsule_dir)
    task_capsule_dir = capsule_dir / task_id
    task_capsule_dir.mkdir(parents=True, exist_ok=True)
    capsule_path = (task_capsule_dir / "capsule.yaml").resolve()

    diagnostics: dict[str, Any] = {}
    diag_token = _COMMON_RULE_DIAGNOSTICS.set(diagnostics)
    try:
        capsule = expand_intent_to_capsule(
            capsule_intent,
            task_id=task_id,
            run_id=args.run_id,
            capsule_path=capsule_path,
        )
    except ValueError as err:
        sys.stderr.write(f"오류: {err}\n")
        return 2
    finally:
        _COMMON_RULE_DIAGNOSTICS.reset(diag_token)
    _emit_common_rule_warnings(diagnostics.get("common_rule_warnings", []))
    excluded_rules = diagnostics.get(COMMON_RULE_EXCLUSION_FIELD, [])
    capsule_path.write_text(capsule, encoding="utf-8")

    bare_dirs = bare_directory_write_scopes(
        parse_capsule_list(capsule, "allowed_write_files"), Path.cwd()
    )
    if bare_dirs:
        sys.stderr.write(
            "경고: allowed_write_files 에 디렉터리 이름만 적힌 항목이 있습니다. "
            "하위 파일은 허용되지 않아 게이트 2 에서 범위 초과로 잡힙니다. "
            f"'<경로>/...' 형태로 고치십시오: {', '.join(bare_dirs)}\n"
        )

    spec = build_task_spec(intent.get("objective", ""), capsule_path)
    cmd = [
        "orca",
        "orchestration",
        "task-create",
        "--run",
        args.run_id,
        "--spec",
        spec,
        "--json",
    ]
    if args.task_title:
        cmd.extend(["--task-title", args.task_title])
    if args.display_name:
        cmd.extend(["--display-name", args.display_name])
    effective_deps = args.deps or resolve_intent_deps(intent)
    if effective_deps:
        cmd.extend(["--deps", effective_deps])
    # task-create 는 호출한 Orca 터미널을 요구한다. launchd·일반 셸에서 뜼
    # 호출기도 쓸 수 있도록 sender 핸들을 그대로 넘긴다.
    from_handle = getattr(args, "from_handle", None)
    if from_handle:
        cmd.extend(["--from", from_handle])

    code, stdout, stderr = _run_command(cmd)
    if code != 0 or not _launch_succeeded(stdout, expect_json=True):
        capsule_path.unlink(missing_ok=True)
        with suppress(OSError):
            task_capsule_dir.rmdir()
        reason = stderr.strip() or _extract_cli_error(stdout) or "알 수 없는 오류"
        sys.stderr.write(f"오류: task-create 실패: {reason}\n")
        return 1

    created_id = extract_created_task_id(_maybe_json(stdout))

    if not created_id:
        # 여기까지 왔다면 Orca 는 Task 를 만들었다고 응답했습니다. Capsule 을
        # 지우면 실제 Task 의 spec 이 가리키는 정본이 사라져 워커가 첫 턴에
        # 없는 파일을 엽니다. 잠정 경로 Capsule 은 남기고, 사람이 응답 원문과
        # task-list 로 실제 ID 를 찾아 디렉터리를 맞추게 합니다.
        snippet = stdout.strip()[:400] or "(빈 응답)"
        sys.stderr.write(
            "오류: task-create 는 성공했지만 응답에서 Task ID 를 찾지 못했습니다.\n"
            f"잠정 Capsule 을 보존했습니다: {capsule_path}\n"
            f"응답 원문(일부): {snippet}\n"
            "orca orchestration task-list 로 실제 Task ID 를 찾아 잠정 Capsule 디렉터리 "
            "이름을 실제 Task ID 로 맞추십시오.\n"
        )
        return 1

    actual_task_id = str(created_id)
    actual_capsule_dir = capsule_dir / actual_task_id
    actual_capsule_dir.mkdir(parents=True, exist_ok=True)
    actual_capsule_path = (actual_capsule_dir / "capsule.yaml").resolve()

    final_diagnostics: dict[str, Any] = {}
    diag_token = _COMMON_RULE_DIAGNOSTICS.set(final_diagnostics)
    try:
        final_capsule = expand_intent_to_capsule(
            capsule_intent,
            task_id=actual_task_id,
            run_id=args.run_id,
            capsule_path=actual_capsule_path,
        )
    except ValueError as err:
        if capsule_path != actual_capsule_path:
            actual_capsule_path.unlink(missing_ok=True)
            with suppress(OSError):
                actual_capsule_dir.rmdir()
        capsule_path.unlink(missing_ok=True)
        with suppress(OSError):
            task_capsule_dir.rmdir()
        sys.stderr.write(f"오류: {err}\n")
        return 2
    finally:
        _COMMON_RULE_DIAGNOSTICS.reset(diag_token)

    actual_capsule_path.write_text(final_capsule, encoding="utf-8")

    # Orca 의 task-update 는 status 만 바꾸고 spec 은 바꾸지 못합니다. spec 은
    # 실제 Task ID 를 알기 전에 확정되므로 잠정 경로를 가리키고, 그 경로의
    # Capsule 을 지우면 워커가 첫 턴에 없는 파일을 엽니다. 두 경로를 모두
    # 남겨 spec 이 가리키는 곳과 도구가 task_id 로 찾는 곳이 함께 성립하게
    # 합니다 (2026-08-25 워커 3대 동시 오조준).
    if capsule_path != actual_capsule_path:
        capsule_path.write_text(final_capsule, encoding="utf-8")

    final_spec = build_task_spec(intent.get("objective", ""), actual_capsule_path)
    spec_capsule = worktree_relative_capsule_path(capsule_path)

    if args.json:
        print(
            json.dumps(
                {
                    "task_id": actual_task_id,
                    "capsule": str(actual_capsule_path),
                    "spec_capsule": str(capsule_path),
                    "spec_capsule_relative": spec_capsule,
                    "spec": spec,
                    "canonical_spec": final_spec,
                    "char_count": char_len(final_capsule),
                    "review_round": review_round,
                    COMMON_RULE_EXCLUSION_FIELD: final_diagnostics.get(
                        COMMON_RULE_EXCLUSION_FIELD, excluded_rules
                    ),
                    "common_rule_warnings": final_diagnostics.get(
                        "common_rule_warnings", diagnostics.get("common_rule_warnings", [])
                    ),
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        print(f"Task 생성 완료: {actual_task_id}")
        print(f"Capsule: {actual_capsule_path}")
        if capsule_path != actual_capsule_path:
            print(f"spec 이 가리키는 Capsule 사본: {capsule_path}")
        shown_exclusions = final_diagnostics.get(COMMON_RULE_EXCLUSION_FIELD, excluded_rules)
        if shown_exclusions:
            print(f"제외한 공통 규칙: {len(shown_exclusions)}개")
            for item in shown_exclusions:
                print(f"  - {item['rule']} ({item['label']}): {item['reason']}")
    if capsule_path != actual_capsule_path:
        sys.stderr.write(
            "안내: 워크트리에는 .orca/capsules/ 전체를 복사하십시오. "
            f"spec 은 {spec_capsule} 를 가리킵니다.\n"
        )
    return 0


def _extract_preamble(stdout: str) -> str | None:
    """orca orchestration dispatch --return-preamble 결과 JSON 에서 preamble 을 추출합니다."""
    if not stdout or not stdout.strip():
        return None
    try:
        payload = json.loads(stdout)
    except (json.JSONDecodeError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    res = payload.get("result")
    if isinstance(res, dict) and "preamble" in res:
        return str(res["preamble"])
    if "preamble" in payload:
        return str(payload["preamble"])
    return None


DISPATCH_CAPABILITY_PATTERN = re.compile(r"dcap_[A-Za-z0-9]+")
DISPATCH_CAPABILITY_DIRNAME = "dispatch_capabilities"


def mask_dispatch_capability(token: str) -> str:
    """토큰 앞 일부만 보여주고 나머지를 가립니다. 전체 토큰을 로그에 남기지 않습니다."""
    text = (token or "").strip()
    if len(text) <= 9:
        return "***"
    return f"{text[:9]}***"


def dispatch_capability_file(worktree_path: str | Path, task_id: str) -> Path:
    """워크트리 안 task 별 capability 기록 파일 경로를 반환합니다 (.orca 아래)."""
    safe_task = re.sub(r"[^A-Za-z0-9_-]", "_", (task_id or "unknown").strip() or "unknown")
    return Path(worktree_path) / ".orca" / DISPATCH_CAPABILITY_DIRNAME / f"{safe_task}.capability"


def extract_dispatch_capability(text: str | None) -> str | None:
    """preamble 텍스트에서 dcap_ 토큰을 추출합니다. 없으면 None 을 돌려줍니다."""
    if not text:
        return None
    match = DISPATCH_CAPABILITY_PATTERN.search(text)
    return match.group(0) if match else None


def _dispatch_worktree_from_stdout(stdout: str | None) -> Path | None:
    """worker-start 응답 JSON 에서 새 워크트리 경로를 찾습니다. 없으면 None 입니다."""
    if not stdout or not stdout.strip():
        return None
    try:
        payload = json.loads(stdout)
    except (json.JSONDecodeError, ValueError):
        return None
    candidates: list[Any] = []
    if isinstance(payload, dict):
        result = payload.get("result")
        if isinstance(result, dict):
            for key in ("worktree", "worktree_path", "path", "worktreePath"):
                candidates.append(result.get(key))
            terminal = result.get("terminal")
            if isinstance(terminal, dict):
                candidates.append(terminal.get("worktree_path"))
        for key in ("worktree", "worktree_path", "path"):
            candidates.append(payload.get(key))
    for candidate in candidates:
        if isinstance(candidate, str) and candidate:
            path = Path(candidate)
            if path.is_dir():
                return path
    return None


def _dispatch_handle_from_stdout(stdout: str | None) -> str | None:
    """worker-start 응답 JSON 에서 워커 터미널 핸들을 찾습니다. 없으면 None 입니다."""
    if not stdout or not stdout.strip():
        return None
    try:
        payload = json.loads(stdout)
    except (json.JSONDecodeError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    candidates: list[Any] = []
    result = payload.get("result")
    if isinstance(result, dict):
        candidates.append(result.get("handle"))
        candidates.append(result.get("terminal_handle"))
        candidates.append(result.get("agent_terminal_handle"))
        for key in ("terminal", "worker"):
            nested = result.get(key)
            if isinstance(nested, dict):
                candidates.append(nested.get("handle"))
                candidates.append(nested.get("terminal_handle"))
                candidates.append(nested.get("agent_terminal_handle"))
    for candidate in candidates:
        if isinstance(candidate, str) and candidate.strip():
            return candidate.strip()
    return None


def record_dispatch_capability(
    worktree_path: str | Path | None,
    task_id: str,
    *texts: str | None,
) -> Path | None:
    """preamble 텍스트에서 토큰을 추출해 워크트리 안 파일에 task 별로 기록합니다.

    소비 후 삭제되는 preamble 파일에 의존하지 않고 dispatch 시점에 별도 파일로
    기록합니다. 기록 실패는 Dispatch 자체를 막지 않고 경고만 남깁니다.
    토큰 전체는 로그에 남기지 않습니다.
    """
    if worktree_path is None:
        return None
    token: str | None = None
    for text in texts:
        token = extract_dispatch_capability(text)
        if token:
            break
    if not token:
        return None
    try:
        dest = dispatch_capability_file(worktree_path, task_id)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(token + "\n", encoding="utf-8")
        with suppress(OSError):
            os.chmod(dest, 0o600)
        sys.stderr.write(
            f"안내: dispatch capability 기록 완료: {dest} "
            f"(task={task_id}, 토큰={mask_dispatch_capability(token)})\n"
        )
        return dest
    except Exception as exc:
        sys.stderr.write(f"경고: dispatch capability 기록 실패: {exc}\n")
        return None


def dispatch_identity_file(worktree_path: str | Path, task_id: str) -> Path:
    """워크트리 안 task 별 Dispatch 신원 기록 파일 경로를 반환합니다 (.orca 아래)."""
    safe_task = re.sub(r"[^A-Za-z0-9_-]", "_", (task_id or "unknown").strip() or "unknown")
    return Path(worktree_path) / ".orca" / DISPATCH_CAPABILITY_DIRNAME / f"{safe_task}.identity"


def record_dispatch_identity(
    worktree_path: str | Path | None,
    task_id: str,
    handle: str | None,
    dispatch_id: str | None,
) -> Path | None:
    """Dispatch 때 확정한 워커 핸들과 Dispatch ID 를 워크트리에 기록합니다.

    워커 셸의 ORCA_TERMINAL_HANDLE 은 부모나 다른 워커 값을 물려받을 수 있어
    완료 보고가 다른 핸들로 나가거나 dispatchId 가 빠져 거부됩니다. 그래서
    Dispatch 시점에 권위 있는 값을 파일로 남기고 guard 가 그 파일을 먼저 읽게
    합니다. 기록 실패는 Dispatch 자체를 막지 않고 경고만 남깁니다.
    """
    if worktree_path is None:
        return None
    clean_handle = (handle or "").strip()
    clean_dispatch = (dispatch_id or "").strip()
    if not clean_handle or not clean_dispatch:
        return None
    try:
        dest = dispatch_identity_file(worktree_path, task_id)
        dest.parent.mkdir(parents=True, exist_ok=True)
        payload = {"handle": clean_handle, "dispatch_id": clean_dispatch}
        dest.write_text(json.dumps(payload, ensure_ascii=False) + "\n", encoding="utf-8")
        with suppress(OSError):
            os.chmod(dest, 0o600)
        sys.stderr.write(
            f"안내: dispatch 신원 기록 완료: {dest} (task={task_id}, handle={clean_handle})\n"
        )
        return dest
    except Exception as exc:
        sys.stderr.write(f"경고: dispatch 신원 기록 실패: {exc}\n")
        return None


def dispatch_with_fallback(
    task_id: str,
    terminal: str,
    run_id: str | None = None,
    as_json: bool = False,
    timeout: int = 30,
    record_worktree: str | Path | None = None,
) -> tuple[int, str, str, list[str], dict[str, Any]]:
    """orca orchestration dispatch 를 실행하되, --inject 가 agent_prompt_blocked 로 실패하면
    --return-preamble 로 지시문을 받아 terminal send 로 직접 투입하는 대체 경로를 실행합니다.
    """
    code, stdout, stderr, executed_cmd = dispatch_worker(
        task_id=task_id,
        to_handle=terminal,
        run_id=run_id,
        inject=True,
        as_json=as_json,
        timeout=timeout,
    )

    fallback_info: dict[str, Any] = {
        "fallback_used": False,
        "reason": None,
    }

    err_msg = stderr.strip() or _extract_cli_error(stdout) or ""
    is_blocked = (
        "agent_prompt_blocked" in err_msg.lower()
        or "agent_prompt_blocked" in (stdout or "").lower()
        or "agent_prompt_blocked" in (stderr or "").lower()
    )

    if (code != 0 or not _launch_succeeded(stdout, expect_json=as_json)) and is_blocked:
        sys.stderr.write(
            "경고: orca orchestration dispatch --inject 가 agent_prompt_blocked 로 실패했습니다. "
            "--return-preamble + terminal send 대체 경로로 전환합니다.\n"
        )
        code_p, stdout_p, stderr_p, executed_cmd_p = dispatch_worker(
            task_id=task_id,
            to_handle=terminal,
            run_id=run_id,
            return_preamble=True,
            as_json=True,
            timeout=timeout,
        )
        if code_p == 0 and _launch_succeeded(stdout_p, expect_json=True):
            preamble = _extract_preamble(stdout_p)
            if preamble:
                record_dispatch_capability(record_worktree, task_id, preamble, stdout_p)
                record_dispatch_identity(
                    record_worktree, task_id, terminal, resolve_dispatch_id(task_id)
                )
                send_code, send_out, send_err = terminal_send(terminal, preamble, timeout=timeout)
                if send_code != 0:
                    fallback_info["error"] = f"terminal_send_failed: {send_err or send_out}"
                    return send_code, send_out, send_err, executed_cmd_p, fallback_info

                time.sleep(1.0)
                tail_text = terminal_tail(terminal, timeout=timeout) or ""
                if agent_prompt_is_input_caret(tail_text):
                    terminal_send(terminal, "", timeout=timeout)

                fallback_info["fallback_used"] = True
                fallback_info["reason"] = "agent_prompt_blocked"
                fallback_info["preamble_char_len"] = len(preamble)
                return 0, stdout_p, "", executed_cmd_p, fallback_info
            else:
                fallback_info["error"] = "preamble_extraction_failed"
        else:
            fallback_info["error"] = f"return_preamble_failed: {stderr_p or stdout_p}"

    return code, stdout, stderr, executed_cmd, fallback_info


LAUNCHER_WAIT_MARKERS: tuple[str, ...] = (
    "preamble 대기 중",
    "preamble 대기 중:",
    "wait_for_preamble",
)

LAUNCHER_STARTED_MARKERS: tuple[str, ...] = (
    "기동: agy",
    "기동: opencode",
    "기동: kimi",
    "기동:",
    "preamble 소비 완료",
)

DEFAULT_LAUNCHER_READINESS_WAIT_SECONDS: float = 20.0
DEFAULT_LAUNCHER_READINESS_POLL_INTERVAL_SEC: float = 1.0


def find_unconsumed_preambles(worktree_path: Path) -> list[Path]:
    """워크트리 내에 소비되지 않고 남아있는 preamble 파일 목록을 반환합니다."""
    orca_dir = worktree_path / ".orca"
    if not orca_dir.is_dir():
        return []
    unconsumed: list[Path] = []
    legacy = orca_dir / "preamble.txt"
    if legacy.is_file():
        unconsumed.append(legacy)
    for p in sorted(orca_dir.glob("preamble_*.txt")):
        if p.is_file():
            unconsumed.append(p)
    return unconsumed


def resolve_terminal_worktree(terminal: str, repo: Path | str = ".") -> Path | None:
    """터미널이 속한 워크트리 경로를 확인합니다.

    1. 터미널 메타데이터 ({terminal}.meta.json) 에서 worktree 조회
    2. orca terminal show --terminal <handle> --json 에서 worktree/worktreePath/cwd 조회
    3. orca terminal list --json 에서 handle 일치 항목의 worktree/worktreePath/cwd 조회
    """
    meta = read_worker_meta(terminal)
    if meta and meta.get("worktree"):
        return Path(meta["worktree"]).resolve()

    code, stdout, _stderr = _run_command(
        ["orca", "terminal", "show", "--terminal", terminal, "--json"],
        timeout=10,
    )
    if code == 0 and stdout.strip():
        try:
            payload = json.loads(stdout)
            term_obj = (payload.get("result") or {}).get("terminal") or {}
            wt = (
                term_obj.get("worktree")
                or term_obj.get("worktreePath")
                or term_obj.get("worktree_path")
                or term_obj.get("cwd")
            )
            if wt and isinstance(wt, str) and wt.strip():
                cleaned = wt.strip()
                if cleaned.startswith("path:"):
                    cleaned = cleaned[5:]
                return Path(cleaned).resolve()
        except (json.JSONDecodeError, ValueError):
            pass

    code, stdout, _stderr = _run_command(
        ["orca", "terminal", "list", "--json"],
        timeout=10,
    )
    if code == 0 and stdout.strip():
        try:
            payload = json.loads(stdout)
            items = (payload.get("result") or {}).get("terminals") or []
            if isinstance(items, list):
                for item in items:
                    if isinstance(item, dict) and (
                        item.get("handle") == terminal
                        or item.get("id") == terminal
                        or item.get("terminal") == terminal
                    ):
                        wt = (
                            item.get("worktree")
                            or item.get("worktreePath")
                            or item.get("worktree_path")
                            or item.get("cwd")
                        )
                        if wt and isinstance(wt, str) and wt.strip():
                            cleaned = wt.strip()
                            if cleaned.startswith("path:"):
                                cleaned = cleaned[5:]
                            return Path(cleaned).resolve()
        except (json.JSONDecodeError, ValueError):
            pass

    return None


def resolve_worktree_root(path: Path | str | None) -> Path | None:
    """경로에서 위로 올라가며 .git(파일 또는 디렉터리)을 가진 가장 가까운 조상을 워크트리 루트로 돌려줍니다.

    resolve_terminal_worktree 는 cwd 폴백 때문에 워크트리 하위 디렉터리를 돌려줄 수
    있으므로, 소속 판정은 이 루트 정규화를 거친 값끼리 비교해야 합니다. 조상 중
    .git 이 하나도 없으면 None 입니다.
    """
    if path is None:
        return None
    try:
        current = Path(path).resolve()
    except OSError:
        return None
    for candidate in (current, *current.parents):
        if (candidate / ".git").exists():
            return candidate
    return None


def wait_for_launcher_readiness(
    terminal: str,
    wait_seconds: float = DEFAULT_LAUNCHER_READINESS_WAIT_SECONDS,
    poll_interval_sec: float = DEFAULT_LAUNCHER_READINESS_POLL_INTERVAL_SEC,
    *,
    timeout: int = 30,
    _time_monotonic: Any = None,
    _time_sleep: Any = None,
) -> tuple[bool, str, float]:
    """런처가 preamble 대기 상태가 될 때까지 폴링하며 대기합니다.

    반환값: (ready: bool, status: "waiting" | "not_waiting" | "unreadable", waited_seconds: float)
    """
    get_time = _time_monotonic if _time_monotonic is not None else time.monotonic
    sleep_fn = _time_sleep if _time_sleep is not None else time.sleep

    start_time = get_time()
    deadline = start_time + max(0.0, wait_seconds)
    any_readable = False

    while True:
        tail_text = terminal_tail(terminal, timeout=timeout)
        read_text = None
        try:
            read_text = terminal_read(terminal, timeout=timeout)
        except Exception:
            read_text = None

        if tail_text is not None or read_text is not None:
            any_readable = True
            markers = list(LAUNCHER_WAIT_MARKERS)
            if (tail_text and instruction_observed(tail_text, markers)) or (
                read_text and instruction_observed(read_text, markers)
            ):
                now = get_time()
                waited = max(0.0, now - start_time)
                return True, "waiting", waited

        now = get_time()
        if wait_seconds <= 0 or now >= deadline:
            waited = max(0.0, now - start_time)
            status = "not_waiting" if any_readable else "unreadable"
            return False, status, waited

        sleep_fn(max(0.1, poll_interval_sec))


def verify_launcher_pickup(
    terminal: str,
    timeout_sec: float = 30.0,
    poll_interval_sec: float = 0.5,
    sleep_fn=time.sleep,
    read_fn=None,
    preamble_file: Path | None = None,
) -> tuple[bool, str]:
    """런처가 preamble 파일을 읽고 실제 CLI 를 기동했는지 확인합니다.

    1. 터미널 출력에서 'preamble 대기 중' 대기 상태가 해소되었는지 확인
    2. '기동:' 문구 또는 에이전트 프롬프트/신뢰 확인 대화창/모드 표지 출현 확인
    3. preamble_file 이 지정된 경우 소비(삭제)되었는지 확인
    4. 시한(timeout_sec) 초과 시 실패(False) 반환
    """
    if read_fn is None:

        def _default_read(h: str) -> str | None:
            return terminal_read(h) or terminal_tail(h)

        read_fn = _default_read

    deadline = time.monotonic() + max(0.0, timeout_sec)
    last_text = ""
    while True:
        text = read_fn(terminal)
        preamble_consumed = bool(preamble_file and not preamble_file.exists())
        if text:
            last_text = text
            lowered = text.lower()
            has_started = (
                any(marker in text for marker in LAUNCHER_STARTED_MARKERS) or preamble_consumed
            )
            has_agent = (
                agent_prompt_ready(text)
                or has_trust_prompt(text)
                or detect_antigravity_mode(text) in ("accept-edits", "normal", "plan")
                or "gemini" in lowered
                or "antigravity" in lowered
            )
            is_still_waiting = (
                any(marker in text for marker in LAUNCHER_WAIT_MARKERS)
                and not has_started
                and not has_agent
            )

            if (has_started or has_agent) and not is_still_waiting:
                if preamble_consumed:
                    return (
                        True,
                        f"런처가 고유 preamble 을 성공적으로 소비하고 에이전트를 기동했습니다 ({terminal})",
                    )
                return (
                    True,
                    f"런처가 preamble 을 성공적으로 이어받아 에이전트를 기동했습니다 ({terminal})",
                )

        if time.monotonic() >= deadline:
            break
        sleep_fn(poll_interval_sec)

    return (
        False,
        f"런처 기동 확인 시한({timeout_sec:.0f}초) 초과: 터미널 {terminal} 에서 preamble 이어받기가 확인되지 않았습니다 (최근 출력: {truncate(last_text, 100)!r})",
    )


LAUNCHER_ROUTING_BY_PROVIDER: dict[str, tuple[str, str]] = {
    "gemini": ("scripts/orca_agy_launch.py", "antigravity"),
    "qwen": ("scripts/orca_qwen_launch.py", "qwen"),
    "kimi": ("scripts/orca_kimi_launch.py", "kimi"),
    "kimi-openrouter": ("scripts/orca_kimi_launch.py", "kimi"),
    "claude": ("scripts/orca_claude_launch.py", "claude"),
    "opencode": ("scripts/orca_opencode_launch.py", "opencode"),
    # OpenRouter 는 제공자가 별개지만 실행기는 OpenCode CLI 를 그대로 씁니다.
    "openrouter": ("scripts/orca_opencode_launch.py", "opencode"),
    "grok": ("scripts/orca_grok_launch.py", "grok"),
    # Command Code CLI(cmd). 2026-09-20 빌더 기본 경로입니다.
    "cmd": ("scripts/orca_cmd_launch.py", "cmd"),
}

LAUNCHER_PATH_TO_CLI: dict[str, str] = dict(LAUNCHER_ROUTING_BY_PROVIDER.values())


def resolve_launcher_and_cli(
    model: str | None = None,
    explicit_launcher: str | None = None,
    explicit_agent: str | None = None,
) -> tuple[str, str]:
    """모델 또는 명시 인자로부터 런처 스크립트 경로와 cli_type 을 함께 판정합니다.

    1. 사람이 --launcher 를 직접 주면 그 값이 언제나 최우선이며 자동 판정을 건너뜁니다.
       이때 cli_type 은 explicit_agent, 런처 경로 역매핑, 모델 제공자 판정 순으로 채웁니다.
    2. --launcher 가 지정되지 않았거나 빈 문자열인 경우 모델 기반 자동 판정을 수행합니다:
       - provider_for_model(model, strict=False) 로 제공자를 확인합니다.
       - LAUNCHER_ROUTING_BY_PROVIDER 매핑에서 (launcher_path, cli_type) 을 함께 가져옵니다.
       - 판정에 실패하거나(UNKNOWN_PROVIDER) 매핑에 없는 경우(예: codex, 미지원 모델)
         조용히 기본값으로 떨어지지 않고 ValueError 를 발생시킵니다.
    """
    clean_launcher = (
        explicit_launcher.strip()
        if isinstance(explicit_launcher, str) and explicit_launcher.strip()
        else None
    )

    if clean_launcher:
        cli = (
            explicit_agent.strip()
            if isinstance(explicit_agent, str) and explicit_agent.strip()
            else LAUNCHER_PATH_TO_CLI.get(clean_launcher)
        )
        if not cli and model and isinstance(model, str) and model.strip():
            prov = provider_for_model(model.strip(), strict=False)
            if prov in LAUNCHER_ROUTING_BY_PROVIDER:
                cli = LAUNCHER_ROUTING_BY_PROVIDER[prov][1]
        if not cli:
            raise ValueError(
                f"런처 '{clean_launcher}'의 cli_type을 자동 판정할 수 없습니다. "
                f"--agent 로 cli_type 을 명시하십시오."
            )
        return clean_launcher, cli

    if not model or not isinstance(model, str) or not model.strip():
        raise ValueError(
            "런처 자동 판정을 위한 모델 ID가 지정되지 않았습니다. --launcher 로 런처 경로를 명시하십시오."
        )

    provider = provider_for_model(model.strip(), strict=False)
    if provider == UNKNOWN_PROVIDER or provider not in LAUNCHER_ROUTING_BY_PROVIDER:
        raise ValueError(
            f"모델 '{model}' (제공자: {provider})에 맞는 런처 스크립트를 자동 결정할 수 없습니다. "
            f"--launcher 로 런처 스크립트 경로를 명시하십시오."
        )

    launcher_path, cli_type = LAUNCHER_ROUTING_BY_PROVIDER[provider]
    detected_cli = (
        explicit_agent.strip()
        if isinstance(explicit_agent, str) and explicit_agent.strip()
        else cli_type
    )
    return launcher_path, detected_cli


def resolve_dispatch_model(
    args_model: str | None,
    capsule_text: str,
    capsule_path: Path | str | None = None,
    intent: dict[str, Any] | None = None,
    builder_model: str | None = None,
    builder_provider: str | None = None,
    exclude_providers: list[str] | None = None,
) -> dict[str, Any]:
    """Dispatch 시 사용할 모델, 배정 근거, 경고 등을 판정합니다.

    우선순위:
      1. args_model (명시 지정) -> 그대로 사용하되 상위 모델 지정 시 경고.
      2. orca_model_router.select_model(role, risk) -> 배정표 기반 최적 모델 선택.
      3. 실패 시 DEFAULT_MODEL 로 fallback. (단, 리뷰어 독립성/provider 제외 실패는 fail-closed)
    """
    role = (
        (intent.get("role") if intent else None)
        or parse_capsule_scalar(capsule_text, "role")
        or "builder"
    )
    risk = (intent.get("risk") if intent else None) or parse_capsule_scalar(capsule_text, "risk")
    if not risk:
        if capsule_path and Path(capsule_path).is_file():
            try:
                classified = classify_from_capsule(capsule_path)
                risk = classified.get("risk")
            except Exception:
                risk = None
        if not risk:
            risk = classify_risk(capsule_text)

    if risk not in ("low", "medium", "high"):
        risk = "medium"

    has_write = (
        capsule_has_write_scope(capsule_path)
        if (capsule_path and Path(capsule_path).is_file())
        else len(parse_capsule_list(capsule_text, "allowed_write_files")) > 0
    )

    recommended_pool: str | None = None
    recommended_model: str | None = None
    router_error: str | None = None

    # Reviewer 역할인 경우 빌더 provider 제외 적용
    effective_exclude_providers: list[str] = list(exclude_providers) if exclude_providers else []
    builder_prov_unknown = False
    resolved_builder_provider: str | None = None
    resolved_builder_model: str | None = builder_model

    if role == "reviewer":
        if not resolved_builder_model and intent:
            resolved_builder_model = intent.get("builder_model")
        if not resolved_builder_model:
            with suppress(Exception):
                resolved_builder_model = parse_capsule_scalar(capsule_text, "builder_model")
        b_prov = builder_provider
        if not b_prov and builder_model:
            try:
                b_prov = provider_for_model(builder_model, strict=False)
            except Exception:
                b_prov = None
        if not b_prov and intent:
            b_model = intent.get("builder_model")
            if b_model:
                try:
                    b_prov = provider_for_model(b_model, strict=False)
                except Exception:
                    b_prov = None
            if not b_prov:
                b_prov = intent.get("builder_provider")
        if not b_prov and capsule_path and Path(capsule_path).is_file():
            with suppress(Exception):
                cap_txt = load_capsule(capsule_path)
                b_model = parse_capsule_scalar(cap_txt, "builder_model")
                if b_model:
                    b_prov = provider_for_model(b_model, strict=False)
                if not b_prov:
                    b_prov = parse_capsule_scalar(cap_txt, "builder_provider")
        if not b_prov:
            with suppress(Exception):
                b_model = parse_capsule_scalar(capsule_text, "builder_model")
                if b_model:
                    b_prov = provider_for_model(b_model, strict=False)
                if not b_prov:
                    b_prov = parse_capsule_scalar(capsule_text, "builder_provider")

        b_prov = normalize_provider_hint(b_prov)
        if b_prov == UNKNOWN_PROVIDER:
            b_prov = None
            if not b_prov:
                b_prov = None

        resolved_builder_provider = b_prov
        builder_prov_missing = not b_prov or b_prov == "unknown"
        if builder_prov_missing:
            builder_prov_unknown = True
            if risk in ("high", "medium") or has_write:
                raise ModelRoutingError(
                    f"리뷰어 모델 선택 실패: 빌더 provider 를 알 수 없어 독립성을 보장할 수 없습니다 "
                    f"(role={role}, risk={risk}). "
                    "위험도가 medium 이상인 리뷰어 Task 에서는 빌더 provider 가 필수입니다.",
                    role=role,
                    risk=risk,
                )
        else:
            if b_prov not in effective_exclude_providers:
                effective_exclude_providers.append(b_prov)

    try:
        routed = select_model(
            role=role,
            risk=risk,
            allow_free=False,
            has_write_scope=has_write,
            builder_provider=resolved_builder_provider,
            exclude_providers=effective_exclude_providers if effective_exclude_providers else None,
        )
        recommended_pool = routed.get("primary_pool")
        recommended_model = routed.get("primary_model")
    except Exception as exc:
        router_error = str(exc)
        if not args_model and (role == "reviewer" or exclude_providers):
            # 독립 provider 제외 실패 시 같은 계열로 fallback 하지 않고 fail-closed
            raise

    warning: str | None = None
    if args_model:
        pool_name = pool_for_model(args_model)
        if not pool_name:
            raise ModelRoutingError(
                f"명시 지정 모델({args_model})이 MODEL_POOL 에 등록되어 있지 않습니다.",
                role=role,
                risk=risk,
            )
        if is_coordinator_model(args_model):
            raise ValueError(f"코디네이터 전용 모델은 워커로 지정할 수 없습니다: {args_model}")
        if role == "reviewer":
            explicit_prov = provider_for_model(args_model, strict=False)
            if resolved_builder_provider and resolved_builder_provider != "unknown":
                reviewer_family = model_family(args_model)
                builder_family = model_family(resolved_builder_model)
                # 같은 실행기(provider)라도 모델 계열이 다르면 route() 와 같이 독립 리뷰로 인정합니다.
                family_independent = bool(
                    reviewer_family and builder_family and reviewer_family != builder_family
                )
                if explicit_prov == resolved_builder_provider and not family_independent:
                    raise ModelRoutingError(
                        f"리뷰어 명시 지정 모델({args_model}, provider={explicit_prov})이 "
                        f"빌더 provider({resolved_builder_provider})와 동일하여 독립 리뷰 정책을 위반합니다.",
                        role=role,
                        risk=risk,
                    )
            elif risk in ("medium", "high"):
                raise ModelRoutingError(
                    f"리뷰어 명시 모델({args_model}) 지정 시 위험도 {risk} 에서는 "
                    "빌더 provider 가 확인되어야 합니다.",
                    role=role,
                    risk=risk,
                )

        model = args_model
        source = "explicit"
        reason = f"명시 지정: {args_model} (선언 role={role}, risk={risk})"
        if recommended_model:
            model_rank = MODEL_TIER_RANK.get(args_model, 0)
            rec_rank = MODEL_TIER_RANK.get(recommended_model, 0)
            if model_rank > rec_rank:
                warning = (
                    f"배정표 기준 권장 모델({recommended_model}, role={role}, risk={risk})보다 "
                    f"상위 모델({args_model})이 명시 지정되었습니다."
                )
                sys.stderr.write(f"경고: {warning}\n")
    else:
        if recommended_model:
            model = recommended_model
            source = "router"
            reason = (
                f"라우터 자동 배정: {model} (role={role}, risk={risk}, pool={recommended_pool})"
            )
        else:
            model = DEFAULT_MODEL
            source = "fallback_default"
            reason = (
                f"라우터 호출 실패({router_error})로 기본 모델({DEFAULT_MODEL}) 배정 "
                f"(role={role}, risk={risk})"
            )
            warning = f"모델 라우팅 실패로 기본값({DEFAULT_MODEL})으로 대체합니다: {router_error}"
            sys.stderr.write(f"경고: {warning}\n")

    if role == "reviewer" and builder_prov_unknown:
        unknown_warn = "빌더 provider 를 알 수 없어 독립 provider 제외를 적용하지 못했습니다."
        warning = f"{warning}; {unknown_warn}" if warning else unknown_warn

    return {
        "model": model,
        "source": source,
        "role": role,
        "risk": risk,
        "reason": reason,
        "warning": warning,
        "builder_provider": resolved_builder_provider
        or ("unknown" if role == "reviewer" else None),
        "recommended_model": recommended_model,
        "recommended_pool": recommended_pool,
    }


def create_rework_capsule(
    original_capsule_text: str,
    new_task_id: str,
    new_capsule_path: Path,
    rejection_reason: str,
    previous_report: dict[str, Any] | None = None,
    run_id: str = DEFAULT_RUN_ID,
) -> str:
    """기존 Capsule 과 반려 사유를 바탕으로 재작업용 Capsule YAML 을 생성합니다."""
    # 1. task_id 교체
    new_text = re.sub(
        r'task_id:\s*"?[^"\n]+"?',
        f'task_id: "{new_task_id}"',
        original_capsule_text,
        count=1,
    )
    if run_id:
        new_text = re.sub(
            r'run_id:\s*"?[^"\n]+"?',
            f'run_id: "{run_id}"',
            new_text,
            count=1,
        )

    # 2. report_path 교체 (새 Task ID 에 맞게)
    new_report_rel = f".orca/capsules/{new_task_id}/worker_done.json"
    new_text = re.sub(
        r'report_path:\s*"?[^"\n]+"?',
        f'report_path: "{new_report_rel}"',
        new_text,
        count=1,
    )

    # 3. why_now 블록에 반려 사유 추가
    orig_id = parse_capsule_scalar(original_capsule_text, "task_id") or "이전 시도"
    rework_why_now = (
        f"\n  이전 시도(task_id: {orig_id})가 반려되었습니다. 반려 사유: {rejection_reason}"
    )
    if "why_now: >" in new_text:
        new_text = new_text.replace(
            "why_now: >",
            f"why_now: >{rework_why_now}",
            1,
        )
    elif "why_now:" in new_text:
        new_text = re.sub(
            r"(why_now:\s*>[^\n]*\n)",
            rf"\1  {rework_why_now.strip()}\n",
            new_text,
            count=1,
        )

    # 4. ground_truth 에 반려 사실 추가
    escaped_reason = _escape(rejection_reason)
    gt_addition = (
        f'  - fact: "이전 시도({orig_id}) 반려 사유: {escaped_reason}"\n'
        f'    evidence: "코디네이터 반려 기록"\n'
        f"    recheck: false\n"
    )
    if previous_report and isinstance(previous_report, dict):
        prev_commit = previous_report.get("commit") or ""
        if prev_commit:
            gt_addition += (
                f'  - fact: "이전 시도 커밋: {prev_commit}"\n'
                f'    evidence: "이전 worker_done 보고서"\n'
                f"    recheck: false\n"
            )

    # worker_done 보고 작성 규칙은 previous_report 유무와 무관하게 항상 고정 항목으로 붙인다.
    gt_addition += (
        f'  - fact: "{_escape(REWORK_REPORT_RULES_FACT)}"\n'
        f'    evidence: "{_escape("2026-10-18 Level 1 게이트 6 실패 사례")}"\n'
        f"    recheck: false\n"
    )
    # 요구 변경 고정 문구. 이미 같은 문구가 있으면 중복으로 붙이지 않는다.
    preservation_fact_line = f'  - fact: "{_escape(REWORK_SCOPE_PRESERVATION_FACT)}"'
    if preservation_fact_line not in original_capsule_text:
        gt_addition += (
            f'  - fact: "{_escape(REWORK_SCOPE_PRESERVATION_FACT)}"\n'
            f'    evidence: "{_escape("재작업 요구 범위 고정")}"\n'
            f"    recheck: false\n"
        )

    if "ground_truth:\n" in new_text:
        new_text = new_text.replace("ground_truth:\n", f"ground_truth:\n{gt_addition}", 1)

    # 5. required_change 에 반려 사유 해결 지시 추가
    rc_addition = f'  - "반려 사유 해결: {escaped_reason}"\n'
    if "required_change:\n" in new_text:
        new_text = new_text.replace("required_change:\n", f"required_change:\n{rc_addition}", 1)

    # 6. allowed_read_files 에 새 capsule.yaml 경로 추가
    new_relative_capsule = worktree_relative_capsule_path(new_capsule_path)
    old_read_files = parse_capsule_list(original_capsule_text, "allowed_read_files")
    if new_relative_capsule not in old_read_files and "allowed_read_files:\n" in new_text:
        new_text = new_text.replace(
            "allowed_read_files:\n",
            f'allowed_read_files:\n  - "{new_relative_capsule}"\n',
            1,
        )

    return new_text


REWORK_ROUND_EXCEED_EXIT_CODE = 5


def cmd_rework(args: argparse.Namespace) -> int:
    task_id = args.task_id
    if not task_id:
        sys.stderr.write("오류: --task-id 는 필수입니다.\n")
        return 2

    reason = (args.reason or "").strip()
    if not reason:
        sys.stderr.write("오류: --reason (반려 사유)는 필수입니다.\n")
        return 2

    capsule_dir = Path(args.capsule_dir)
    new_task_id = args.new_task_id or f"{task_id}_rework"

    # 리뷰·재작업 상한을 먼저 봅니다. 반려 기록과 Capsule 을 쓰기 전에 판정해야
    # 거부된 요청이 절반짜리 상태를 남기지 않습니다.
    round_status = rework_round_status(
        capsule_dir,
        task_id,
        allow_exceed=bool(getattr(args, "allow_rework_round_exceed", False)),
        next_round=True,
    )
    round_status["new_task_id"] = new_task_id
    if not round_status["allowed"]:
        message = (
            f"재작업 회차 상한 초과: 원 Task {round_status['original_task_id']} 의 "
            f"{round_status['judged_round']}번째 리뷰 Task({new_task_id})는 발급하지 않습니다 "
            f"(상한 {round_status['limit']}). {REWORK_ROUND_EXCEED_HINT}"
        )
        if getattr(args, "json", False):
            print(
                json.dumps(
                    {
                        "status": "rework_round_limit_exceeded",
                        "error": "rework_round_limit_exceeded",
                        "message": message,
                        "round": round_status,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
        sys.stderr.write(f"오류 [rework_round_limit]: {message}\n")
        return REWORK_ROUND_EXCEED_EXIT_CODE

    capsule_path = (
        Path(args.capsule).resolve()
        if args.capsule
        else (capsule_dir / task_id / "capsule.yaml").resolve()
    )
    if not capsule_path.is_file():
        sys.stderr.write(f"오류: 기존 Capsule 파일을 찾을 수 없습니다: {capsule_path}\n")
        return 2

    capsule_text = load_capsule(capsule_path)

    report_path = (
        Path(args.report).resolve()
        if args.report
        else (capsule_dir / task_id / "worker_done.json").resolve()
    )
    prev_report = None
    if report_path.is_file():
        try:
            prev_report = load_report(report_path)
        except Exception:
            prev_report = None

    rejection_record = {
        "task_id": task_id,
        "rejected_at": time.time(),
        "reason": reason,
        "report_path": str(report_path) if report_path.is_file() else None,
        "previous_report": prev_report,
    }
    rejection_file = capsule_path.parent / "rejection.json"
    _write_json_atomic(rejection_file, rejection_record)

    new_task_dir = capsule_dir / new_task_id
    new_task_dir.mkdir(parents=True, exist_ok=True)
    new_capsule_path = (new_task_dir / "capsule.yaml").resolve()

    new_capsule_text = create_rework_capsule(
        original_capsule_text=capsule_text,
        new_task_id=new_task_id,
        new_capsule_path=new_capsule_path,
        rejection_reason=reason,
        previous_report=prev_report,
        run_id=args.run_id,
    )
    new_capsule_path.write_text(new_capsule_text, encoding="utf-8")

    spec = build_task_spec(
        parse_capsule_scalar(new_capsule_text, "objective") or "", new_capsule_path
    )
    cmd = [
        "orca",
        "orchestration",
        "task-create",
        "--run",
        args.run_id,
        "--spec",
        spec,
        "--json",
    ]
    if args.task_title:
        cmd.extend(["--task-title", args.task_title])
    elif args.task_id:
        cmd.extend(["--task-title", f"재작업: {args.task_id} ({reason[:30]})"])
    if args.display_name:
        cmd.extend(["--display-name", args.display_name])
    rework_deps = getattr(args, "deps", None)
    if not rework_deps:
        rework_deps = json.dumps([task_id])
    cmd.extend(["--deps", rework_deps])

    code, stdout, _stderr = _run_command(cmd)
    actual_task_id = new_task_id
    actual_capsule_path = new_capsule_path
    final_capsule_text = new_capsule_text

    if code == 0:
        created_id = extract_created_task_id(_maybe_json(stdout))
        if created_id and str(created_id) != new_task_id:
            actual_task_id = str(created_id)
            actual_capsule_dir = capsule_dir / actual_task_id
            actual_capsule_dir.mkdir(parents=True, exist_ok=True)
            actual_capsule_path = (actual_capsule_dir / "capsule.yaml").resolve()
            final_capsule_text = create_rework_capsule(
                original_capsule_text=capsule_text,
                new_task_id=actual_task_id,
                new_capsule_path=actual_capsule_path,
                rejection_reason=reason,
                previous_report=prev_report,
                run_id=args.run_id,
            )
            # spec 이 가리키는 경로도 allowed_read_files 에 추가하여 워커가 spec 경로로 읽어도 허용
            spec_rel = worktree_relative_capsule_path(new_capsule_path)
            allowed_reads = parse_capsule_list(final_capsule_text, "allowed_read_files")
            if spec_rel not in allowed_reads and "allowed_read_files:\n" in final_capsule_text:
                final_capsule_text = final_capsule_text.replace(
                    "allowed_read_files:\n",
                    f'allowed_read_files:\n  - "{spec_rel}"\n',
                    1,
                )
            actual_capsule_path.write_text(final_capsule_text, encoding="utf-8")
            if new_capsule_path != actual_capsule_path:
                new_capsule_path.write_text(final_capsule_text, encoding="utf-8")

    # 워크트리 인자가 전달되었으면 워크트리에도 Capsule 사본을 자동 배치 (손으로 cp 방지)
    worktree_capsule_paths: list[str] = []
    worktree_raw = getattr(args, "worktree", None)
    if worktree_raw:
        wt_dir = Path(worktree_raw).resolve()
        wt_actual_capsule = wt_dir / worktree_relative_capsule_path(actual_capsule_path)
        wt_actual_capsule.parent.mkdir(parents=True, exist_ok=True)
        wt_actual_capsule.write_text(final_capsule_text, encoding="utf-8")
        worktree_capsule_paths.append(str(wt_actual_capsule))
        if new_capsule_path != actual_capsule_path:
            wt_spec_capsule = wt_dir / worktree_relative_capsule_path(new_capsule_path)
            wt_spec_capsule.parent.mkdir(parents=True, exist_ok=True)
            wt_spec_capsule.write_text(final_capsule_text, encoding="utf-8")
            worktree_capsule_paths.append(str(wt_spec_capsule))

    new_report_rel = (
        parse_capsule_scalar(final_capsule_text, "report_path")
        or f".orca/capsules/{actual_task_id}/worker_done.json"
    )

    result_payload: dict[str, Any] = {
        "status": "rework_created",
        "original_task_id": task_id,
        "new_task_id": actual_task_id,
        "rejection_reason": reason,
        "rejection_record": str(rejection_file),
        "capsule": str(actual_capsule_path),
        "spec_capsule": str(new_capsule_path),
        "spec_capsule_relative": worktree_relative_capsule_path(new_capsule_path),
        "spec": spec,
        "new_report_path": new_report_rel,
        "rework_round": round_status,
        "exit_code": 0,
    }
    if worktree_capsule_paths:
        result_payload["worktree_capsules"] = worktree_capsule_paths

    if args.json:
        print(json.dumps(result_payload, ensure_ascii=False, indent=2))
    else:
        print(f"재작업 Task 생성 완료: {actual_task_id} (원래 Task: {task_id})")
        print(f"반려 사유: {reason}")
        print(f"반려 기록 저장: {rejection_file}")
        print(f"새 Capsule (정본): {actual_capsule_path}")
        if new_capsule_path != actual_capsule_path:
            print(f"새 Capsule (Spec 경로): {new_capsule_path}")
        if worktree_capsule_paths:
            print(f"워크트리 Capsule 배치: {', '.join(worktree_capsule_paths)}")
        print(f"새 보고 경로: {new_report_rel}")

    return 0


def cmd_dispatch(args: argparse.Namespace) -> int:
    intent_path = Path(args.intent)
    if not intent_path.exists():
        sys.stderr.write(f"오류: Intent 파일 없음: {intent_path}\n")
        return 2

    intent_text = intent_path.read_text(encoding="utf-8")
    try:
        intent = parse_intent(intent_text)
    except ValueError as err:
        sys.stderr.write(f"오류: {err}\n")
        return 2
    if is_operational_intent_path(intent_path):
        intent["_industry_scope_required"] = True
    task_id = args.task_id or intent.get("task_id") or f"task_{intent_path.stem}"

    if getattr(args, "effort", None) and not getattr(args, "model", None):
        err_msg = (
            "오류: --effort 는 --model 과 함께 지정해야 합니다 (모델 없는 effort 단독 지정 불가)."
        )
        sys.stderr.write(f"{err_msg}\n")
        if getattr(args, "json", False):
            print(
                json.dumps(
                    {
                        "error": "effort_without_model",
                        "origin": "dispatch_arg_error",
                        "task_id": task_id,
                        "exit_code": 2,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
        return 2

    # 정본 스킬 영수증 게이트 (2층 검증)
    if getattr(args, "skip_skill_receipt", False):
        sys.stderr.write(
            "경고: --skip-skill-receipt 지정으로 정본 스킬 영수증 검사를 건너뜁니다.\n"
        )
    else:
        receipt_check = verify_skill_receipt()
        if not receipt_check["ok"]:
            err_msg = receipt_check["reason"]
            fix_cmd = receipt_check.get(
                "fix_command", "python3 scripts/orca_skill_receipt.py issue"
            )
            sys.stderr.write(f"오류 [skill_receipt_gate]: {err_msg}\n")
            sys.stderr.write(f"해소 명령: {fix_cmd}\n")
            if getattr(args, "json", False):
                print(
                    json.dumps(
                        {
                            "error": "skill_receipt_invalid",
                            "origin": "skill_receipt_gate",
                            "task_id": task_id,
                            "reason": err_msg,
                            "fix_command": fix_cmd,
                            "exit_code": 4,
                        },
                        ensure_ascii=False,
                        indent=2,
                    )
                )
            return 4

    capsule_dir = Path(args.capsule_dir)
    if args.capsule:
        # create 가 이미 만든 Capsule 을 그대로 쓴다. 재확장하면 같은 Task 에
        # Capsule 이 두 벌 생기고 Task spec 이 가리키는 쪽과 어긋난다.
        capsule_path = Path(args.capsule).resolve()
        if not capsule_path.is_file():
            sys.stderr.write(f"오류: Capsule 파일 없음: {capsule_path}\n")
            if getattr(args, "json", False):
                print(
                    json.dumps(
                        {
                            "error": "capsule_not_found",
                            "origin": "capsule_spec_error",
                            "task_id": task_id,
                            "capsule": str(capsule_path),
                            "exit_code": 2,
                        },
                        ensure_ascii=False,
                        indent=2,
                    )
                )
            return 2
        capsule = capsule_path.read_text(encoding="utf-8")
        capsule_task_id = parse_capsule_scalar(capsule, "task_id")
        if capsule_task_id:
            task_id = capsule_task_id
        try:
            for p in parse_capsule_list(capsule, "allowed_read_files"):
                validate_contained_path(p, field_name="allowed_read_files")
            for p in parse_capsule_list(capsule, "allowed_write_files"):
                validate_contained_path(p, field_name="allowed_write_files")
            for p in parse_capsule_list(capsule, "required_write_files"):
                validate_contained_path(p, field_name="required_write_files")
            rep_p = parse_capsule_scalar(capsule, "report_path")
            if rep_p:
                validate_contained_path(rep_p, field_name="report_path")
        except ValueError as err:
            sys.stderr.write(f"오류: {err}\n")
            return 2

        # 동일 Task 의 실제 Task Capsule 사본과 spec Capsule 사본 간의 drift 검사
        actual_task_capsule_path = (capsule_dir / task_id / "capsule.yaml").resolve()
        if (
            actual_task_capsule_path != capsule_path
            and actual_task_capsule_path.is_file()
            and capsule_path.is_file()
        ):
            actual_capsule_text = actual_task_capsule_path.read_text(encoding="utf-8")
            matched, diff_detail = compare_capsule_contracts(capsule, actual_capsule_text)
            if not matched:
                err_msg = f"동일 Task Capsule 사본 간 계약 불일치 (drift 감지): {diff_detail}"
                sys.stderr.write(f"오류 [capsule_spec_error]: {err_msg}\n")
                if args.json:
                    print(
                        json.dumps(
                            {
                                "error": "capsule_spec_drift",
                                "origin": "capsule_spec_error",
                                "task_id": task_id,
                                "reason": err_msg,
                                "spec_capsule": str(capsule_path),
                                "actual_capsule": str(actual_task_capsule_path),
                                "exit_code": 1,
                            },
                            ensure_ascii=False,
                            indent=2,
                        )
                    )
                return 1

    else:
        task_capsule_dir = capsule_dir / task_id
        task_capsule_dir.mkdir(parents=True, exist_ok=True)
        # 워커는 다른 워크트리에서 돌기 때문에 상대 경로로는 Capsule 을 찾지 못합니다.
        capsule_path = (task_capsule_dir / "capsule.yaml").resolve()

        # Intent 파일명 기반 사본과 실제 task_id 사본 간 drift 검사
        intent_stem_capsule = (capsule_dir / intent_path.stem / "capsule.yaml").resolve()
        if (
            intent_stem_capsule != capsule_path
            and intent_stem_capsule.is_file()
            and capsule_path.is_file()
        ):
            stem_text = intent_stem_capsule.read_text(encoding="utf-8")
            task_text = capsule_path.read_text(encoding="utf-8")
            matched, diff_detail = compare_capsule_contracts(stem_text, task_text)
            if not matched:
                err_msg = f"동일 Task Capsule 사본 간 계약 불일치 (drift 감지): {diff_detail}"
                sys.stderr.write(f"오류 [capsule_spec_error]: {err_msg}\n")
                if args.json:
                    print(
                        json.dumps(
                            {
                                "error": "capsule_spec_drift",
                                "origin": "capsule_spec_error",
                                "task_id": task_id,
                                "reason": err_msg,
                                "spec_capsule": str(intent_stem_capsule),
                                "actual_capsule": str(capsule_path),
                                "exit_code": 1,
                            },
                            ensure_ascii=False,
                            indent=2,
                        )
                    )
                return 1

        try:
            capsule = expand_intent_to_capsule(
                intent,
                task_id=task_id,
                run_id=args.run_id,
                capsule_path=capsule_path,
            )
        except ValueError as err:
            sys.stderr.write(f"오류 [capsule_spec_error]: {err}\n")
            if args.json:
                print(
                    json.dumps(
                        {
                            "error": "capsule_expand_error",
                            "origin": "capsule_spec_error",
                            "task_id": task_id,
                            "reason": str(err),
                            "exit_code": 2,
                        },
                        ensure_ascii=False,
                        indent=2,
                    )
                )
            return 2

        capsule_path.write_text(capsule, encoding="utf-8")

    # required_write_files 가 allowed_write_files 의 부분집합인지 재확인 (fail-closed)
    req_write_parsed = parse_capsule_list(capsule, "required_write_files")
    all_write_parsed = parse_capsule_list(capsule, "allowed_write_files")
    excess_req_parsed = write_scope_excess(req_write_parsed, all_write_parsed)
    if excess_req_parsed:
        err_msg = f"required_write_files 가 allowed_write_files 의 부분집합이 아닙니다: {', '.join(excess_req_parsed)}"
        sys.stderr.write(f"오류 [capsule_spec_error]: {err_msg}\n")
        if args.json:
            print(
                json.dumps(
                    {
                        "error": "required_write_files_not_subset",
                        "origin": "capsule_spec_error",
                        "task_id": task_id,
                        "violations": excess_req_parsed,
                        "exit_code": 1,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
        return 1

    capsule_role = parse_capsule_scalar(capsule, "role") or "builder"
    intent_role = intent.get("role")
    if intent_role and capsule_role != intent_role:
        err_msg = (
            f"Capsule 역할({capsule_role})과 Intent/고지문 역할({intent_role})이 일치하지 않습니다."
        )
        sys.stderr.write(f"오류 [capsule_spec_error]: {err_msg}\n")
        if args.json:
            print(
                json.dumps(
                    {
                        "error": "capsule_role_mismatch",
                        "origin": "capsule_spec_error",
                        "task_id": task_id,
                        "reason": err_msg,
                        "capsule_role": capsule_role,
                        "intent_role": intent_role,
                        "exit_code": 1,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
        return 1

    model_resolution = resolve_dispatch_model(
        args_model=args.model,
        capsule_text=capsule,
        capsule_path=capsule_path,
        intent=intent,
    )
    model = model_resolution["model"]

    if args.dry_run:
        if args.json:
            print(
                json.dumps(
                    {
                        "dry_run": True,
                        "capsule": str(capsule_path),
                        "model": model,
                        "model_source": model_resolution["source"],
                        "model_reason": model_resolution["reason"],
                        "role": model_resolution["role"],
                        "risk": model_resolution["risk"],
                        "warning": model_resolution["warning"],
                        "task_id": task_id,
                        "char_count": char_len(capsule),
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
        else:
            print(f"[Dry-run] Capsule: {capsule_path}")
            print(f"[Dry-run] Model:   {model} ({model_resolution['source']})")
            print(f"[Dry-run] Role:    {model_resolution['role']}")
            print(f"[Dry-run] Risk:    {model_resolution['risk']}")
            print(f"[Dry-run] Reason:  {model_resolution['reason']}")
            if model_resolution["warning"]:
                print(f"[Dry-run] 경고:    {model_resolution['warning']}")
            print(f"[Dry-run] 문자 수: {char_len(capsule)}")
        return 0

    # 동시 쓰기 워커 상한 Preflight 검사 (worker-start 호출 직전)
    if getattr(args, "skip_concurrency_check", False):
        sys.stderr.write(
            "경고: --skip-concurrency-check 지정으로 동시 쓰기 워커 상한 검사를 건너뜁니다.\n"
        )
    else:
        limit = getattr(args, "max_write_workers", MAX_CONCURRENT_WRITE_WORKERS)
        concurrency = check_write_concurrency(
            task_id=task_id,
            capsule_dir=capsule_dir,
            run_id=args.run_id,
            limit=limit,
        )
        if not concurrency["allowed"]:
            active_count = concurrency["active_write_count"]
            occupying = concurrency["occupying"]
            limit_val = concurrency["limit"]
            reason = concurrency["reason"]
            occupying_str = ", ".join(occupying) if occupying else "없음"
            err_msg = (
                f"동시 쓰기 워커 상한 초과: {reason} "
                f"(현재 활성 쓰기 워커: {active_count}개, 상한: {limit_val}개, 점유: {occupying_str})"
            )
            sys.stderr.write(f"오류: {err_msg}\n")
            if args.json:
                print(
                    json.dumps(
                        {
                            "error": "concurrency_limit_exceeded"
                            if not concurrency["probe_error"]
                            else "concurrency_probe_failed",
                            "allowed": False,
                            "task_id": task_id,
                            "active_write_count": active_count,
                            "limit": limit_val,
                            "occupying": occupying,
                            "probe_error": concurrency["probe_error"],
                            "reason": reason,
                            "exit_code": 1,
                        },
                        ensure_ascii=False,
                        indent=2,
                    )
                )
            return 1

    if getattr(args, "skip_settled_session_check", False):
        sys.stderr.write(
            "경고: --skip-settled-session-check 지정으로 완료 세션 잔류 검사를 건너뜁니다.\n"
        )
    else:
        settled = check_settled_sessions(run_id=args.run_id)
        if not settled.get("allowed"):
            lingering = settled.get("lingering") or []
            occupying = [
                f"{item.get('task_id')}@{item.get('handle')}"
                for item in lingering
                if isinstance(item, dict)
            ]
            err_msg = str(settled.get("reason") or "completed 워커 터미널이 남아 있습니다")
            sys.stderr.write(f"오류: {err_msg}\n")
            if occupying:
                sys.stderr.write(f"잔류: {', '.join(occupying)}\n")
            if args.json:
                print(
                    json.dumps(
                        {
                            "error": "settled_session_lingering",
                            "allowed": False,
                            "task_id": task_id,
                            "lingering": lingering,
                            "reason": err_msg,
                            "exit_code": 1,
                        },
                        ensure_ascii=False,
                        indent=2,
                    )
                )
            return 1

    # 기동 경로 선택. --terminal 이 있으면 이미 떠 있는 터미널에 Dispatch 로 부착하고,
    # 없으면 worker-start 로 새 워커를 감독 기동한다. worker-start --agent 는
    # claude, codex, cursor 만 받으므로 Antigravity 계열은 터미널 부착 경로만 쓸 수 있다.
    delivery_unverified: list[str] = []
    pre_dispatch_warnings: list[str] = []
    dispatch_started_at = time.time()
    fallback_info: dict[str, Any] = {"fallback_used": False}
    launcher_mode = getattr(args, "launcher", None) is not None
    worktree_path: Path | None = None
    preamble_file: Path | None = None
    launcher_pickup_detail: str | None = None
    repo_root = Path(args.repo).resolve()
    preflight_receipt_path: Path | None = None

    if args.terminal:
        # 워커 터미널의 워크트리 경로 확인
        if getattr(args, "worktree", None) and args.worktree != "new-child":
            wt_raw = args.worktree.strip()
            if wt_raw.startswith("path:"):
                wt_raw = wt_raw[5:]
            worktree_path = Path(wt_raw).resolve()
            # 터미널이 실제로 속한 워크트리와 --worktree 값이 어긋나면
            # preamble 과 .handle 을 쓰기 전에 거부한다.
            actual_worktree = resolve_terminal_worktree(args.terminal, repo=args.repo)
            # 해석 경로는 cwd 폴백으로 워크트리 하위 디렉터리일 수 있으므로 양쪽을
            # .git 을 가진 가장 가까운 조상으로 정규화해 비교한다. 해석 경로의 조상
            # 중 .git 이 하나도 없거나 해석 결과가 None 일 때만 판정 불가로 본다.
            actual_root = resolve_worktree_root(actual_worktree)
            target_root = resolve_worktree_root(worktree_path) or worktree_path
            if actual_root is None:
                resolved_detail = (
                    f" (해석된 경로: {actual_worktree})" if actual_worktree is not None else ""
                )
                sys.stderr.write(
                    f"경고: 터미널 {args.terminal} 의 워크트리를 확인하지 못했습니다"
                    f"{resolved_detail}. "
                    f"지정된 워크트리({worktree_path})로 Dispatch 를 계속 진행합니다.\n"
                )
            elif actual_root != target_root:
                sys.stderr.write(
                    f"오류: 터미널 {args.terminal} 이 속한 워크트리({actual_root})와 "
                    f"--worktree 값({target_root})이 다릅니다. Dispatch 를 중단합니다.\n"
                )
                return 2
        elif launcher_mode:
            worktree_path = resolve_terminal_worktree(args.terminal, repo=args.repo)

        # 워크트리가 주 저장소와 다른 격리 워크트리인 경우 Capsule 실존 검사 및 자동 배치
        if worktree_path and worktree_path != repo_root and worktree_path.is_dir():
            rel_cap = worktree_relative_capsule_path(capsule_path)
            wt_capsule_path = worktree_path / rel_cap
            if not wt_capsule_path.is_file() and capsule_path.is_file():
                try:
                    wt_capsule_path.parent.mkdir(parents=True, exist_ok=True)
                    wt_capsule_path.write_text(capsule, encoding="utf-8")
                    sys.stderr.write(f"안내: 워크트리에 Capsule 자동 배치: {wt_capsule_path}\n")
                except Exception as exc:
                    sys.stderr.write(f"경고: 워크트리 Capsule 자동 배치 실패: {exc}\n")

            # 추가로 spec 잠정 사본이 존재하는 경우 워크트리에도 동기화
            spec_candidate = capsule_dir / f"{task_id}_rework" / "capsule.yaml"
            if spec_candidate.is_file():
                wt_spec_candidate = worktree_path / f".orca/capsules/{task_id}_rework/capsule.yaml"
                if not wt_spec_candidate.is_file():
                    with suppress(Exception):
                        wt_spec_candidate.parent.mkdir(parents=True, exist_ok=True)
                        wt_spec_candidate.write_text(
                            spec_candidate.read_text(encoding="utf-8"), encoding="utf-8"
                        )

            if not wt_capsule_path.is_file():
                err_msg = f"워크트리 내에 Capsule 정본 파일이 존재하지 않습니다: {wt_capsule_path}"
                sys.stderr.write(f"오류 [capsule_missing]: {err_msg}\n")
                if args.json:
                    print(
                        json.dumps(
                            {
                                "error": "capsule_not_found_in_worktree",
                                "origin": "capsule_missing",
                                "task_id": task_id,
                                "worktree": str(worktree_path),
                                "capsule": str(wt_capsule_path),
                                "exit_code": 2,
                            },
                            ensure_ascii=False,
                            indent=2,
                        )
                    )
                return 2

        # Dispatch 시점의 assignee 를 워크트리 Capsule 사본에 남깁니다. 신원
        # 기록 파일이 없는 워커에서도 guard 가 환경 핸들과 대조해 남의 핸들
        # 전송을 거부합니다. 코디네이터가 준 정본 파일은 건드리지 않습니다.
        if worktree_path and worktree_path != repo_root:
            worktree_capsule = worktree_path / worktree_relative_capsule_path(capsule_path)
            if worktree_capsule.is_file() and worktree_capsule.resolve() != capsule_path:
                record_capsule_assignee(worktree_capsule, args.terminal)

        # 비감독 Dispatch 영수증(receipt) 기동 전 preflight fail-closed 검증 및 기록 (신규 F)
        skip_receipt = getattr(args, "skip_dispatch_receipt", False)
        eff_disp_id = f"pending_{uuid.uuid4().hex[:12]}"
        eff_wt = worktree_path or repo_root
        try:
            preflight_receipt_path = record_unsupervised_dispatch_receipt(
                task_id=task_id,
                dispatch_id=eff_disp_id,
                terminal=args.terminal,
                worktree_path=eff_wt,
                started_at=dispatch_started_at,
                capsule_dir=capsule_dir,
                repo=args.repo,
            )
        except Exception as exc:
            if skip_receipt:
                sys.stderr.write(
                    f"경고: --skip-dispatch-receipt 지정으로 비감독 Dispatch 영수증 기록 실패를 무시하고 진행합니다: {exc}\n"
                )
            else:
                err_msg = (
                    f"비감독 Dispatch 영수증 기록 실패: {exc}. "
                    "기본값에서 fail-closed 로 Dispatch 를 중단합니다 (워커 미기동). "
                    "의도적으로 우회하려면 --skip-dispatch-receipt 를 사용하십시오."
                )
                sys.stderr.write(f"오류 [dispatch_receipt_gate]: {err_msg}\n")
                if args.json:
                    print(
                        json.dumps(
                            {
                                "error": "dispatch_receipt_failed",
                                "origin": "dispatch_receipt_gate",
                                "task_id": task_id,
                                "reason": str(exc),
                                "terminal": args.terminal,
                                "exit_code": 2,
                            },
                            ensure_ascii=False,
                            indent=2,
                        )
                    )
                return 2

    # 기동 직전 Capsule 정본 파일 최종 실존 확인
    if not capsule_path.is_file():
        sys.stderr.write(f"오류: Capsule 정본 파일 없음: {capsule_path}\n")
        if getattr(args, "json", False):
            print(
                json.dumps(
                    {
                        "error": "capsule_not_found",
                        "origin": "capsule_spec_error",
                        "task_id": task_id,
                        "capsule": str(capsule_path),
                        "exit_code": 2,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
        return 2

    if args.terminal and launcher_mode:
        # 런처 경로: --return-preamble 로 지시문을 받아 <워크트리>/.orca/preamble.txt 에 쓴 뒤 기동 확인
        try:
            launcher_val, detected_cli = resolve_launcher_and_cli(
                model=model,
                explicit_launcher=args.launcher,
                explicit_agent=args.agent,
            )
        except ValueError as exc:
            err_msg = f"런처 자동 판정 실패: {exc}"
            sys.stderr.write(f"오류: {err_msg}\n")
            if args.json:
                print(
                    json.dumps(
                        {
                            "error": "launcher_routing_failed",
                            "task_id": task_id,
                            "model": model,
                            "reason": str(exc),
                            "exit_code": 2,
                        },
                        ensure_ascii=False,
                        indent=2,
                    )
                )
            return 2

        if worktree_path is None:
            err_msg = (
                f"런처 기동 실패: 워커 터미널 {args.terminal} 의 워크트리 경로를 확인할 수 없습니다. "
                "--worktree 로 워크트리 경로를 명시하십시오."
            )
            sys.stderr.write(f"오류: {err_msg}\n")
            if args.json:
                print(
                    json.dumps(
                        {
                            "error": "launcher_worktree_unresolved",
                            "task_id": task_id,
                            "capsule": str(capsule_path),
                            "terminal": args.terminal,
                            "exit_code": 2,
                        },
                        ensure_ascii=False,
                        indent=2,
                    )
                )
            return 2

        if worktree_path == repo_root:
            err_msg = (
                f"런처 기동 실패: 주 저장소({repo_root})에는 preamble.txt 를 쓸 수 없습니다. "
                "격리 워크트리 경로를 지정하십시오."
            )
            sys.stderr.write(f"오류: {err_msg}\n")
            if args.json:
                print(
                    json.dumps(
                        {
                            "error": "launcher_main_repo_write_forbidden",
                            "task_id": task_id,
                            "capsule": str(capsule_path),
                            "terminal": args.terminal,
                            "worktree": str(worktree_path),
                            "exit_code": 2,
                        },
                        ensure_ascii=False,
                        indent=2,
                    )
                )
            return 2

        unconsumed = find_unconsumed_preambles(worktree_path)
        if unconsumed:
            file_names = ", ".join(p.name for p in unconsumed)
            err_msg = (
                f"런처 기동 실패: 워크트리({worktree_path})에 소비되지 않은 preamble 파일이 남아 있습니다: {file_names}. "
                "이전 지시문 격리 파손을 방지하기 위해 새 Dispatch 를 거부합니다."
            )
            sys.stderr.write(f"오류: {err_msg}\n")
            if args.json:
                print(
                    json.dumps(
                        {
                            "error": "unconsumed_preamble_exists",
                            "task_id": task_id,
                            "capsule": str(capsule_path),
                            "terminal": args.terminal,
                            "worktree": str(worktree_path),
                            "unconsumed_files": [str(p) for p in unconsumed],
                            "exit_code": 2,
                        },
                        ensure_ascii=False,
                        indent=2,
                    )
                )
            return 2

        if getattr(args, "allow_unready_launcher", False):
            sys.stderr.write(
                "경고: --allow-unready-launcher 지정으로 런처 preamble 대기 상태 검사를 건너뜁니다.\n"
            )
        else:
            ready, status, waited_seconds = wait_for_launcher_readiness(
                args.terminal,
                wait_seconds=DEFAULT_LAUNCHER_READINESS_WAIT_SECONDS,
                poll_interval_sec=DEFAULT_LAUNCHER_READINESS_POLL_INTERVAL_SEC,
            )
            if not ready:
                if status == "unreadable":
                    err_msg = (
                        f"런처 기동 실패: 대상 터미널 {args.terminal} 의 화면 출력을 읽을 수 없습니다 "
                        f"({waited_seconds:.1f}초 대기). 터미널이 비정상 종료되었거나 접근할 수 없습니다. "
                        "해결책: 터미널을 생성할 때 --command 로 런처를 지정해야 합니다. "
                        "예시: orca terminal create --worktree path:<워크트리> "
                        f"--command 'uv run python {launcher_val} --model {model}'"
                    )
                else:
                    err_msg = (
                        f"런처 기동 실패: 대상 터미널 {args.terminal} 에서 preamble 대기 표지를 확인하지 못했습니다 "
                        f"({waited_seconds:.1f}초 대기). 대상 터미널이 런처를 실행 중인 상태가 아닙니다. "
                        "해결책: 터미널을 생성할 때 --command 로 런처를 지정해야 합니다. "
                        "예시: orca terminal create --worktree path:<워크트리> "
                        f"--command 'uv run python {launcher_val} --model {model}'"
                    )
                sys.stderr.write(f"오류: {err_msg}\n")
                if args.json:
                    print(
                        json.dumps(
                            {
                                "error": "launcher_terminal_not_waiting",
                                "task_id": task_id,
                                "capsule": str(capsule_path),
                                "terminal": args.terminal,
                                "worktree": str(worktree_path),
                                "waited_seconds": round(waited_seconds, 2),
                                "reason": status,
                                "exit_code": 2,
                            },
                            ensure_ascii=False,
                            indent=2,
                        )
                    )
                return 2

        meta = read_worker_meta(args.terminal) or {}
        meta["cli_type"] = detected_cli
        meta["model"] = model
        meta["launcher"] = launcher_val
        meta["worktree"] = str(worktree_path)
        meta["terminal"] = args.terminal
        meta["updated_at"] = time.time()
        write_worker_meta(args.terminal, meta)

        skip_auto_approve = (
            getattr(args, "skip_auto_approve_check", False)
            or os.environ.get("ORCA_DISABLE_AUTO_APPROVE") == "1"
        )
        approve_started, approve_detail = start_auto_approve(args.terminal)
        if approve_started:
            sys.stderr.write(f"권한 자동 승인 감시기를 붙였습니다. 로그: {approve_detail}\n")
        elif skip_auto_approve:
            if getattr(args, "skip_auto_approve_check", False):
                sys.stderr.write(
                    f"경고: --skip-auto-approve-check 지정으로 권한 자동 승인 감시기 부착 실패를 무시하고 진행합니다: {approve_detail}\n"
                )
            else:
                sys.stderr.write(
                    f"안내: ORCA_DISABLE_AUTO_APPROVE=1 지정으로 권한 자동 승인 감시기 부착을 건너뜁니다: {approve_detail}\n"
                )
        else:
            err_msg = (
                f"권한 자동 승인 감시기 부착 실패: {approve_detail}. "
                "기본값에서 fail-closed 로 Dispatch 를 중단합니다. "
                "의도적으로 우회하려면 --skip-auto-approve-check 를 사용하십시오."
            )
            sys.stderr.write(f"오류: {err_msg}\n")
            if args.json:
                print(
                    json.dumps(
                        {
                            "error": "auto_approve_watcher_failed",
                            "task_id": task_id,
                            "capsule": str(capsule_path),
                            "terminal": args.terminal,
                            "detail": approve_detail,
                            "exit_code": 2,
                        },
                        ensure_ascii=False,
                        indent=2,
                    )
                )
            return 2

        sys.stderr.write(
            f"런처 경로 Dispatch 중... (task={task_id}, terminal={args.terminal}, worktree={worktree_path})\n"
        )
        code, stdout, stderr, executed_cmd = dispatch_worker(
            task_id=task_id,
            to_handle=args.terminal,
            run_id=args.run_id if args.run_id != DEFAULT_RUN_ID else None,
            return_preamble=True,
            as_json=True,
        )
        launch_cmd = shlex.join(executed_cmd)
        if code != 0 or not _launch_succeeded(stdout, expect_json=True):
            err_msg = stderr.strip() or _extract_cli_error(stdout) or "알 수 없는 오류"
            sys.stderr.write(f"오류: 런처 Dispatch 실패 (종료 코드 {code}): {err_msg}\n")
            if args.json:
                print(
                    json.dumps(
                        {
                            "error": "launcher_dispatch_failed",
                            "task_id": task_id,
                            "detail": err_msg,
                            "exit_code": code or 2,
                        },
                        ensure_ascii=False,
                        indent=2,
                    )
                )
            return code or 2

        preamble = _extract_preamble(stdout)
        if not preamble:
            err_msg = f"런처 Dispatch 결과에서 preamble 추출 실패: {stdout}"
            sys.stderr.write(f"오류: {err_msg}\n")
            if args.json:
                print(
                    json.dumps(
                        {
                            "error": "preamble_extraction_failed",
                            "task_id": task_id,
                            "detail": err_msg,
                            "exit_code": 2,
                        },
                        ensure_ascii=False,
                        indent=2,
                    )
                )
            return 2

        dispatch_id = resolve_dispatch_id(task_id)
        nonce = uuid.uuid4().hex[:8]
        preamble_file = worktree_path / ".orca" / f"preamble_{task_id}_{dispatch_id}_{nonce}.txt"
        preamble_file.parent.mkdir(parents=True, exist_ok=True)
        effective_role = "reviewer" if capsule_role == "reviewer" else "builder"
        preamble_with_marker = inject_role_marker(preamble, effective_role)
        # 런처가 부모(코디네이터) 셸의 ORCA_TERMINAL_HANDLE 을 물려받지 않도록,
        # 권위 있는 워커 터미널 핸들을 preamble 과 같은 nonce 의 옆 파일에 먼저 씁니다.
        # preamble 보다 먼저 써야 런처가 preamble 을 소비하는 순간 핸들을 읽을 수 있습니다.
        worker_handle_file = write_worker_handle(preamble_file, args.terminal)
        if worker_handle_file is None:
            sys.stderr.write(
                "경고: 워커 터미널 핸들 파일을 쓰지 못했습니다. 런처는 상속된 "
                "ORCA_TERMINAL_HANDLE 을 비우고 기동합니다.\n"
            )
        preamble_file.write_text(preamble_with_marker, encoding="utf-8")
        sys.stderr.write(
            f"고유 preamble 작성 완료: {preamble_file} ({len(preamble_with_marker)}자, nonce={nonce}, role={effective_role})\n"
        )
        # preamble 파일은 런처가 소비 후 삭제하므로, 별도 capability 파일에
        # dispatch 시점에 토큰을 기록합니다. guard 가 worker_done 전송 시 해소합니다.
        record_dispatch_capability(worktree_path, task_id, preamble_with_marker, stdout)
        record_dispatch_identity(worktree_path, task_id, args.terminal, dispatch_id)

        pickup_ok, launcher_pickup_detail = verify_launcher_pickup(
            args.terminal, timeout_sec=30.0, preamble_file=preamble_file
        )
        if not pickup_ok:
            sys.stderr.write(f"오류: {launcher_pickup_detail}\n")
            if args.json:
                print(
                    json.dumps(
                        {
                            "error": "launcher_pickup_timeout",
                            "task_id": task_id,
                            "terminal": args.terminal,
                            "detail": launcher_pickup_detail,
                            "exit_code": 3,
                        },
                        ensure_ascii=False,
                        indent=2,
                    )
                )
            return 3

        sys.stderr.write(f"{launcher_pickup_detail}\n")

    elif args.terminal:
        meta_existing = read_worker_meta(args.terminal) or {}
        detected_cli = (
            args.agent
            or meta_existing.get("cli_type")
            or (
                "antigravity"
                if (args.model and "gemini" in args.model.lower())
                else (
                    "grok"
                    if (args.model and "grok" in args.model.lower())
                    else (
                        "cmd"
                        if (args.model and provider_for_model(args.model, strict=False) == "cmd")
                        else None
                    )
                )
            )
        )
        prep = prepare_worker_terminal(
            terminal=args.terminal,
            cli_type=detected_cli,
            model=args.model,
            force_file_edit=getattr(args, "enable_file_edit_auto_approve", False),
        )

        trust_status = prep["trust_prompt"]["status"]
        if trust_status == "approved":
            sys.stderr.write("신뢰 확인 대화창을 승인했습니다.\n")
        elif trust_status == "still_present":
            sys.stderr.write(
                "오류: 신뢰 확인 대화창이 남아 있어 Dispatch 를 중단했습니다. "
                f"터미널 {args.terminal} 을 직접 확인하십시오. 이 상태로 보내면 "
                "지시가 대화창에 먹혀 사라집니다.\n"
            )
            return 2
        elif trust_status in ("unreadable", "not_settled"):
            pre_dispatch_warnings.append(
                "trust_prompt_unreadable"
                if trust_status == "unreadable"
                else "terminal_not_settled"
            )
            sys.stderr.write(
                f"경고: 터미널 {args.terminal} 의 Dispatch 전 상태가 {trust_status} 입니다. "
                "Dispatch 이후 도달을 확인합니다.\n"
            )

        skip_auto_approve = (
            getattr(args, "skip_auto_approve_check", False)
            or os.environ.get("ORCA_DISABLE_AUTO_APPROVE") == "1"
        )
        if prep["auto_approve_watcher"]["ok"]:
            sys.stderr.write(
                f"권한 자동 승인 감시기를 붙였습니다. 로그: {prep['auto_approve_watcher']['detail']}\n"
            )
        elif skip_auto_approve:
            if getattr(args, "skip_auto_approve_check", False):
                sys.stderr.write(
                    f"경고: --skip-auto-approve-check 지정으로 권한 자동 승인 감시기 부착 실패를 무시하고 진행합니다: {prep['auto_approve_watcher']['detail']}\n"
                )
            else:
                sys.stderr.write(
                    f"안내: ORCA_DISABLE_AUTO_APPROVE=1 지정으로 권한 자동 승인 감시기 부착을 건너뜁니다: {prep['auto_approve_watcher']['detail']}\n"
                )
        else:
            err_msg = (
                f"권한 자동 승인 감시기 부착 실패: {prep['auto_approve_watcher']['detail']}. "
                "기본값에서 fail-closed 로 Dispatch 를 중단합니다. "
                "의도적으로 우회하려면 --skip-auto-approve-check 를 사용하십시오."
            )
            sys.stderr.write(f"오류: {err_msg}\n")
            if args.json:
                print(
                    json.dumps(
                        {
                            "error": "auto_approve_watcher_failed",
                            "task_id": task_id,
                            "capsule": str(capsule_path),
                            "terminal": args.terminal,
                            "detail": prep["auto_approve_watcher"]["detail"],
                            "exit_code": 2,
                        },
                        ensure_ascii=False,
                        indent=2,
                    )
                )
            return 2

        if prep["file_edit_auto_approve"]["ok"]:
            sys.stderr.write(f"파일 편집 자동 승인 모드 전환을 전송했습니다 ({args.terminal}).\n")
        else:
            sys.stderr.write(
                f"파일 편집 자동 승인 모드 전환 건너뜀: {prep['file_edit_auto_approve']['detail']}\n"
            )

        sys.stderr.write(f"터미널 부착 Dispatch 중... (task={task_id}, terminal={args.terminal})\n")
        code, stdout, stderr, executed_cmd, fallback_info = dispatch_with_fallback(
            task_id=task_id,
            terminal=args.terminal,
            run_id=args.run_id if args.run_id != DEFAULT_RUN_ID else None,
            as_json=args.json,
            record_worktree=worktree_path,
        )
        launch_cmd = shlex.join(executed_cmd)
        if fallback_info.get("fallback_used"):
            sys.stderr.write(
                "안내: --inject 실패로 --return-preamble 대체 경로를 통해 지시를 투입했습니다.\n"
            )
    else:
        if launcher_mode:
            sys.stderr.write(
                "오류: --launcher 는 --terminal 과 함께 사용해야 합니다. "
                "런처가 실행 중인 터미널 핸들을 --terminal 로 지정하십시오.\n"
            )
            if args.json:
                print(
                    json.dumps(
                        {
                            "error": "launcher_terminal_missing",
                            "task_id": task_id,
                            "capsule": str(capsule_path),
                            "exit_code": 2,
                        },
                        ensure_ascii=False,
                        indent=2,
                    )
                )
            return 2

        if not args.agent:
            sys.stderr.write(
                "오류: --agent 또는 --terminal 중 하나가 필요합니다. "
                "worker-start --agent 는 claude, codex, cursor 만 받으므로 "
                "Antigravity/OpenCode 워커는 terminal create 로 띄운 뒤 --terminal 로 부착하십시오.\n"
            )
            if args.json:
                print(
                    json.dumps(
                        {
                            "error": "launch_target_missing",
                            "task_id": task_id,
                            "capsule": str(capsule_path),
                        },
                        ensure_ascii=False,
                        indent=2,
                    )
                )
            return 2

        worktree_name = args.worktree_name or f"orca-{task_id}"
        sys.stderr.write(f"워커 기동 시작 중... (task={task_id}, model={model})\n")
        code, stdout, stderr, executed_cmd = worker_start(
            task_id=task_id,
            agent_id=args.agent,
            model=model,
            effort=getattr(args, "effort", None),
            worktree=args.worktree,
            name=worktree_name if args.worktree.startswith("new-") else None,
            repo=args.repo,
            as_json=args.json,
        )
        launch_cmd = shlex.join(executed_cmd)

    if code == 0 and _launch_succeeded(stdout, expect_json=args.json or launcher_mode):
        unsupervised_receipt: str | None = (
            str(preflight_receipt_path) if preflight_receipt_path else None
        )
        if args.terminal:
            eff_disp_id = resolve_dispatch_id(task_id) or f"ctx_{uuid.uuid4().hex[:12]}"
            eff_wt = (
                worktree_path
                or resolve_terminal_worktree(args.terminal, repo=args.repo)
                or Path(args.repo).resolve()
            )
            try:
                rec_path = record_unsupervised_dispatch_receipt(
                    task_id=task_id,
                    dispatch_id=eff_disp_id,
                    terminal=args.terminal,
                    worktree_path=eff_wt,
                    started_at=dispatch_started_at,
                    capsule_dir=capsule_dir,
                    repo=args.repo,
                )
                unsupervised_receipt = str(rec_path)
            except Exception as exc:
                if not getattr(args, "skip_dispatch_receipt", False):
                    sys.stderr.write(f"경고: 비감독 Dispatch 영수증 갱신 실패: {exc}\n")
            # --inject 경로 등 preamble 원문을 손에 쥐지 못한 경우에도 dispatch
            # 응답 안에 토큰이 있으면 기록합니다. 없으면 무시하고 넘어갑니다.
            record_dispatch_capability(eff_wt, task_id, stdout, stderr)
            record_dispatch_identity(eff_wt, task_id, args.terminal, eff_disp_id)
        else:
            # worker-start 경로는 새 워크트리가 생기므로 응답에서 워크트리 경로를
            # 찾아 기록하고, 못 찾으면 주 저장소에 남깁니다.
            start_worktree = _dispatch_worktree_from_stdout(stdout) or repo_root
            record_dispatch_capability(start_worktree, task_id, stdout, stderr)
            record_dispatch_identity(
                start_worktree,
                task_id,
                _dispatch_handle_from_stdout(stdout),
                resolve_dispatch_id(task_id),
            )

        try:
            reliability_tracking = _start_reliability_tracking(
                capsule_path,
                task_id,
                model,
                dispatch_started_at,
            )
        except Exception as exc:
            reliability_tracking = {"status": "error", "reason": str(exc)}

        # 상시 감시기(orca_worker_watch --watch) 자동 배경 기동
        try:
            watch_started, watch_detail = start_worker_watch(args.repo)
            worker_watch_info = {
                "status": "started" if watch_started else "skipped_or_failed",
                "detail": watch_detail,
                "ok": watch_started,
            }
        except Exception as exc:
            worker_watch_info = {"status": "error", "detail": str(exc), "ok": False}

        if launcher_mode:
            notice = {
                "status": "launcher_preamble_delivered",
                "preamble_file": str(preamble_file),
            }
            delivery_check = "verified_launcher_pickup"
        else:
            notice = _deliver_capsule_notice(args, task_id, capsule_path, intent)
            if notice["status"] == "failed":
                delivery_unverified.append("capsule_notice_failed")

            # 사후 확인: 주입한 문자열이 실제로 화면에 나타났는지 본다. Dispatch
            # 전의 준비 상태 판정만으로 실패를 단정하면 오탐이 난다. 도달을
            # 확인하면 사전 경고는 해소된 것으로 본다.
            delivery_check = "skipped"
            probe = notice.get("delivery_probe")
            if args.terminal and probe:
                # 이번 시도의 표지만 찾습니다. task_id 나 Capsule 경로로 찾으면
                # 재 Dispatch 시 화면에 남은 이전 시도의 잔상이 그대로 통과합니다.
                delivery_check = verify_instruction_delivered(args.terminal, [probe])
                if delivery_check == "not_observed":
                    delivery_unverified.append("instruction_not_observed")
                elif delivery_check == "unreadable":
                    delivery_unverified.append("terminal_unreadable_after_dispatch")
            elif args.terminal:
                # 표지가 없으면 이번 시도의 도달을 증명할 수단이 없습니다. 고지문
                # 전송 실패나 --no-capsule-notice 가 여기 해당합니다. 증명 없음을
                # 성공으로 돌리면 검증 자체가 성립하지 않습니다.
                delivery_check = "no_probe"
                delivery_unverified.append("delivery_probe_missing")
            elif pre_dispatch_warnings:
                # worker-start 경로는 핸들을 즉시 알 수 없어 사후 확인을 못 한다.
                # 이때만 사전 경고를 그대로 미확인으로 승계한다.
                delivery_unverified.extend(pre_dispatch_warnings)

        # 워커 기동 성공만으로 0 을 돌려주면 "정본 지시가 워커에게 도달했는가"
        # 라는 제어 평면의 핵심 불변식이 검증되지 않은 채 성공으로 보고된다.
        # 2026-08-17 에 신뢰 대화창 때문에 지시가 유실된 사고가 실제로 있었다.
        unverified = delivery_unverified and not args.allow_unverified_delivery
        exit_code = 3 if unverified else 0

        if args.json:
            payload: dict[str, Any] = {"launch": _maybe_json(stdout)}
            payload["capsule"] = str(capsule_path)
            payload["model"] = model
            payload["model_source"] = model_resolution["source"]
            payload["model_reason"] = model_resolution["reason"]
            payload["role"] = model_resolution["role"]
            payload["risk"] = model_resolution["risk"]
            payload["model_warning"] = model_resolution["warning"]
            payload["capsule_notice"] = notice
            payload["pre_dispatch_warnings"] = pre_dispatch_warnings
            payload["delivery_check"] = delivery_check
            payload["delivery_unverified"] = delivery_unverified
            payload["dispatch_fallback"] = fallback_info
            payload["reliability_tracking"] = reliability_tracking
            payload["worker_watch"] = worker_watch_info
            if launcher_mode:
                payload["launcher"] = {
                    "used": True,
                    "launcher": launcher_val if "launcher_val" in locals() else str(args.launcher),
                    "worktree": str(worktree_path) if worktree_path else None,
                    "preamble_file": str(preamble_file) if preamble_file else None,
                    "pickup": launcher_pickup_detail,
                }
            if unsupervised_receipt:
                payload["unsupervised_receipt"] = unsupervised_receipt
            payload["exit_code"] = exit_code
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        else:
            print(f"워커 기동 완료:\n{stdout}")
            print(
                f"모델 배정: {model} ({model_resolution['source']}, {model_resolution['reason']})"
            )
            print(f"Capsule 고지: {notice['status']}")
            if launcher_mode and launcher_pickup_detail:
                print(f"런처 기동: {launcher_pickup_detail}")
            if reliability_tracking["status"] == "tracking":
                print(f"신뢰도 추적: {reliability_tracking['pool']}/{reliability_tracking['role']}")
            if worker_watch_info.get("ok"):
                print(f"상시 감시: {worker_watch_info['detail']}")
        if unverified:
            sys.stderr.write(
                "오류: 워커는 기동했으나 지시 도달을 확인하지 못했습니다 "
                f"({', '.join(delivery_unverified)}). 워커가 정본 지시를 받았는지 "
                "직접 확인한 뒤 진행하십시오. 확인 없이 진행하려면 "
                "--allow-unverified-delivery 를 쓰십시오.\n"
            )
        return exit_code

    if preflight_receipt_path and preflight_receipt_path.is_file():
        with suppress(Exception):
            preflight_receipt_path.unlink(missing_ok=True)

    # Orca CLI 는 실패를 stdout JSON 의 error.message 로 내보내면서 stderr 를 비워
    # 두는 경우가 있다. stderr 만 읽으면 원인이 사라지므로 stdout 도 함께 본다.
    err_msg = stderr.strip() or _extract_cli_error(stdout) or "알 수 없는 오류"
    sys.stderr.write(f"오류: 워커 기동 실패 (종료 코드 {code}): {err_msg}\n")
    if "Task not found" in err_msg:
        # Orca 는 Task ID 를 스스로 발급하므로 Intent 파일명에서 만든 잠정 ID 로는
        # 찾을 수 없다. create 를 먼저 돌리고 그 ID 를 --task-id 로 넘겨야 한다.
        sys.stderr.write(
            f"안내: Task {task_id} 는 Orca 에 없습니다. Task ID 는 Orca 가 발급하므로 "
            "Intent 파일명으로 유추할 수 없습니다. "
            f"먼저 `orca_taskctl.py create --intent {intent_path} --run-id {args.run_id}` 를 "
            "돌리고, 그 결과의 task_id 와 capsule 을 "
            "`--task-id`, `--capsule` 로 넘겨 다시 Dispatch 하십시오.\n"
        )
    sys.stderr.write(f"실행할 명령: {launch_cmd}\n")
    if args.json:
        print(
            json.dumps(
                {
                    "error": err_msg,
                    "task_id": task_id,
                    "capsule": str(capsule_path),
                    "code": code,
                    "model": model,
                    "model_source": model_resolution["source"],
                    "model_reason": model_resolution["reason"],
                    "role": model_resolution["role"],
                    "risk": model_resolution["risk"],
                    "model_warning": model_resolution["warning"],
                    "stdout": stdout.strip(),
                    "stderr": stderr.strip(),
                    "command": launch_cmd,
                    "exit_code": 1,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    return 1


def cmd_prepare_worker(args: argparse.Namespace) -> int:
    """워커 터미널의 준비 절차(신뢰 대화창, 감시기 부착, 파일 편집 승인)를 실행합니다."""
    prep = prepare_worker_terminal(
        terminal=args.terminal,
        cli_type=args.cli_type,
        model=args.model,
        launcher=args.launcher,
        force_file_edit=getattr(args, "enable_file_edit_auto_approve", False),
    )
    if args.json:
        print(json.dumps(prep, ensure_ascii=False, indent=2))
    else:
        print(f"워커 터미널 준비 결과 ({args.terminal}):")
        print(f"  - 신뢰 대화창: {prep['trust_prompt']['status']}")
        print(
            f"  - 승인 감시기: {prep['auto_approve_watcher']['status']} ({prep['auto_approve_watcher']['detail']})"
        )
        print(
            f"  - 파일 편집 승인: {prep['file_edit_auto_approve']['status']} ({prep['file_edit_auto_approve']['detail']})"
        )
        print(f"  - 종합 상태: {'성공' if prep['ok'] else '실패/주의'}")

    return 0 if prep["ok"] else 1


def cmd_finalize(args: argparse.Namespace) -> int:
    report_path = Path(args.report)
    capsule_path = Path(args.capsule)
    repo = Path(args.repo).resolve()
    worktree_path = Path(args.worktree).resolve() if args.worktree else None

    for p in (report_path, capsule_path):
        if not p.exists():
            sys.stderr.write(f"오류: 파일 없음: {p}\n")
            return 2

    # 파싱 유효성 사전 검사 (orca_contract 함수 활용)
    try:
        load_report(report_path)
        load_capsule(capsule_path)
    except Exception as exc:
        sys.stderr.write(f"오류: 파일 검증 실패 ({exc})\n")
        return 2

    sys.stderr.write("검증 파이프라인 실행 중...\n")
    terminal = getattr(args, "terminal", None)
    result = finalize_task(
        report_path=report_path,
        capsule_path=capsule_path,
        repo=repo,
        worktree_path=worktree_path,
        base=args.base,
        branch=args.branch,
        run_reviewer=args.reviewer,
        reviewer_model=args.reviewer_model,
        strict=not args.allow_skipped_gates,
        max_diff_chars=args.max_diff_chars,
        allow_truncated_diff=args.allow_truncated_diff,
        terminal=terminal,
    )
    if terminal:
        remove_worker_meta(terminal)
    try:
        result["reliability"] = _record_finalize_reliability(capsule_path, result)
    except Exception as exc:
        result["reliability"] = {"status": "error", "reason": str(exc)}

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        summ = result.get("summarize")
        if isinstance(summ, dict):
            digest = summ.get("digest", "")
            if digest:
                print(truncate(digest, 1500))
            else:
                verdict = summ.get("effective_verdict", summ.get("declared_verdict", "?"))
                violations = summ.get("violations_count", 0)
                print(f"요약: verdict={verdict}, violations={violations}")
        else:
            print(f"요약 정보 없음: {summ}")

        l1 = result.get("level1")
        if isinstance(l1, dict):
            print(f"\nLevel 1: {l1.get('verdict', '?')}")

        rev = result.get("reviewer")
        if isinstance(rev, dict):
            rev_verdict = rev.get("effective_verdict", rev.get("declared_verdict", "?"))
            print(f"Reviewer: {rev_verdict}")

    return int(result["exit_code"])


def cmd_release_worker(args: argparse.Namespace) -> int:
    dispatch_id = getattr(args, "dispatch_id", None) or getattr(args, "dispatch_pos", None)
    if not dispatch_id:
        sys.stderr.write("오류: --dispatch (Dispatch ID)는 필수입니다.\n")
        return 2

    capsule_path = Path(args.capsule) if getattr(args, "capsule", None) else None
    result = release_worker(
        dispatch_id=dispatch_id,
        terminal=getattr(args, "terminal", None),
        capsule_path=capsule_path,
        task_id=getattr(args, "task_id", None),
        capsule_dir=getattr(args, "capsule_dir", None),
    )

    if getattr(args, "json", False):
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(f"워커 회수 결과: Dispatch {dispatch_id}")
        rel_status = (
            "성공"
            if result["release_succeeded"]
            else f"실패 (종료 코드 {result['release_exit_code']})"
        )
        print(f"- worker-release: {rel_status}")
        if result["retained"]:
            print("- 터미널 상태: retained (유지됨)")
            if result.get("retained_notice"):
                print(f"  안내: {result['retained_notice']}")
        if result["terminal"]:
            print(f"- 대상 터미널: {result['terminal']} (출처: {result['terminal_source']})")
        else:
            print("- 대상 터미널: 미확인 (핸들 부재)")
        if result["watcher_stopped"]:
            print(f"- 감시기 중지: 완료 ({result['watcher_message']})")
        else:
            print(f"- 감시기 중지: 건너뜀 ({result['watcher_message']})")

    return int(result["exit_code"])


def cmd_status(args: argparse.Namespace) -> int:
    cmd = ["orca", "orchestration", "task-list", "--run", args.run_id]
    if args.json:
        cmd.append("--json")

    code, stdout, stderr = _run_command(cmd, timeout=10)
    if args.json:
        if code == 0:
            print(stdout)
        else:
            print(
                json.dumps(
                    {
                        "run_id": args.run_id,
                        "task_id": args.task_id,
                        "orca_available": False,
                        "error": stderr.strip(),
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
    else:
        if code == 0:
            print(stdout)
        else:
            sys.stderr.write(f"Orca CLI 상태 조회 실패: {stderr.strip()}\n")
    return code if code == 0 else 1


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="orca_taskctl",
        description="Orca Control Plane 자동화 도구",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # expand
    exp = sub.add_parser("expand", help="Task Intent 를 전체 Capsule 로 확장합니다.")
    exp.add_argument("--intent", required=True, help="Task Intent YAML 파일 경로")
    exp.add_argument("--out", required=True, help="출력 Capsule YAML 경로")
    exp.add_argument("--task-id", help="Task ID (미지정 시 자동 생성)")
    exp.add_argument("--run-id", default=DEFAULT_RUN_ID, help="Run ID")
    exp.add_argument("--json", action="store_true", help="JSON 출력")

    # prepare-worker
    prp = sub.add_parser(
        "prepare-worker",
        help="워커 터미널 준비 절차(신뢰 대화창, 승인 감시기, accept-edits) 실행",
    )
    prp.add_argument("--terminal", required=True, help="워커 터미널 핸들")
    prp.add_argument(
        "--cli-type",
        help="CLI 종류 (antigravity, cursor, opencode, claude, codex, kimi, grok, cmd)",
    )
    prp.add_argument("--model", help="워커 모델 ID")
    prp.add_argument("--launcher", help="런처 스크립트/방법")
    prp.add_argument(
        "--enable-file-edit-auto-approve",
        action="store_true",
        help="CLI 식별 여부와 무관하게 accept-edits 모드 확보를 시도합니다.",
    )
    prp.add_argument("--json", action="store_true", help="JSON 출력")

    # dispatch
    dsp = sub.add_parser("dispatch", help="Task Intent -> Capsule -> Dispatch 파이프라인")
    dsp.add_argument("--intent", required=True, help="Task Intent YAML 파일 경로")
    dsp.add_argument("--repo", default=".", help="저장소 루트 경로")
    dsp.add_argument("--model", help="모델 ID (미지정 시 자동 선택)")
    dsp.add_argument(
        "--effort",
        help="워커 추론 등급 (low, medium, high 등. worker-start 에 전달. --model 지정 필수)",
    )
    dsp.add_argument("--task-id", help="Task ID")
    dsp.add_argument("--run-id", default=DEFAULT_RUN_ID, help="Run ID")
    dsp.add_argument("--capsule-dir", default=".orca/capsules", help="Capsule 저장 디렉터리")
    dsp.add_argument(
        "--capsule",
        help="이미 만들어 둔 Capsule 경로. 지정하면 재확장하지 않고 그 파일을 그대로 씁니다 "
        "(create 로 만든 Capsule 을 재사용할 때).",
    )
    dsp.add_argument(
        "--agent",
        help="워커 agent ID (worker-start 경로: claude, codex, cursor. terminal 경로: CLI 종류 힌트)",
    )
    dsp.add_argument("--terminal", help="워커 터미널 핸들 (터미널 부착 Dispatch 경로)")
    dsp.add_argument(
        "--worktree",
        default="new-child",
        help="worker-start 의 워크트리 선택자 (기본: new-child)",
    )
    dsp.add_argument(
        "--worktree-name",
        help="새 워크트리 이름. new-child 및 new-top-level 에는 필수이며 미지정 시 orca-<task_id>",
    )
    dsp.add_argument("--no-probe", action="store_true", help="모델 probe 생략")
    dsp.add_argument("--dry-run", action="store_true", help="기동 없이 Capsule 생성까지만")
    dsp.add_argument(
        "--max-write-workers",
        type=int,
        default=MAX_CONCURRENT_WRITE_WORKERS,
        help=f"동시 쓰기 워커 최대 허용 수 (기본: {MAX_CONCURRENT_WRITE_WORKERS})",
    )
    dsp.add_argument(
        "--skip-concurrency-check",
        action="store_true",
        help="동시 쓰기 워커 상한 검사를 건너뜁니다 (경고 출력).",
    )
    dsp.add_argument(
        "--skip-settled-session-check",
        action="store_true",
        help="완료 세션 잔류 검사를 건너뜁니다 (경고 출력).",
    )
    dsp.add_argument(
        "--no-capsule-notice",
        action="store_true",
        help="기동 직후 Capsule 정본 경로 고지문 전송을 생략합니다 (권장하지 않음).",
    )
    dsp.add_argument(
        "--enable-file-edit-auto-approve",
        action="store_true",
        help="CLI 화면 감지와 무관하게 파일 편집 자동 승인 모드 전환(shift+tab)을 강제 전송합니다.",
    )
    dsp.add_argument(
        "--launcher",
        nargs="?",
        const="",
        default=None,
        help="런처 경로 사용 (지정 시 --return-preamble 로 받은 지시문을 <워크트리>/.orca/preamble.txt 에 기록하고 런처 기동을 확인합니다. 생략 시 모델에 맞는 런처를 자동 선택합니다)",
    )
    dsp.add_argument(
        "--allow-unverified-delivery",
        action="store_true",
        help="지시 도달을 확인하지 못해도 종료 코드 0 으로 처리합니다 (권장하지 않음).",
    )
    dsp.add_argument(
        "--allow-unready-launcher",
        action="store_true",
        default=False,
        help="런처의 preamble 대기 상태가 확인되지 않아도 경고 후 Dispatch 를 계속 진행합니다 (권장하지 않음).",
    )
    dsp.add_argument(
        "--skip-auto-approve-check",
        "--allow-no-auto-approve",
        action="store_true",
        dest="skip_auto_approve_check",
        help="권한 자동 승인 감시기 부착 실패 시에도 Dispatch 를 계속 진행합니다 (권장하지 않음, 경고 출력).",
    )
    dsp.add_argument(
        "--skip-skill-receipt",
        action="store_true",
        help="정본 스킬 영수증 검증을 건너뜁니다 (경고 출력).",
    )
    dsp.add_argument(
        "--skip-dispatch-receipt",
        action="store_true",
        help="비감독 Dispatch 영수증 기록 실패 시에도 Dispatch 를 계속 진행합니다 (권장하지 않음, 경고 출력).",
    )
    dsp.add_argument("--json", action="store_true", help="JSON 출력")

    # create
    crt = sub.add_parser("create", help="Intent -> Capsule -> Orca Task 생성")
    crt.add_argument("--intent", required=True, help="Task Intent YAML 파일 경로")
    crt.add_argument("--run-id", default=DEFAULT_RUN_ID, help="Run ID")
    crt.add_argument("--task-id", help="Task ID")
    crt.add_argument("--capsule-dir", default=".orca/capsules", help="Capsule 저장 디렉터리")
    crt.add_argument("--task-title", help="Task 제목")
    crt.add_argument("--display-name", help="워커 행에 표시할 이름")
    crt.add_argument("--deps", help="선행 Task ID JSON 배열")
    crt.add_argument("--from", dest="from_handle", help="task-create 를 호출하는 Orca 터미널 핸들")
    crt.add_argument(
        "--skip-skill-receipt",
        action="store_true",
        help="정본 스킬 영수증 검증을 건너뜁니다 (경고 출력).",
    )
    crt.add_argument(
        "--skip-risk-tier",
        action="store_true",
        help="위험 등급 정책 검증(바닥 등급 및 Run 바인딩)을 건너뜁니다 (경고 출력).",
    )
    crt.add_argument(
        "--allow-core",
        action="store_true",
        help="core 등급(explicit 승인 필요) 작업을 명시적으로 승인합니다.",
    )
    crt.add_argument(
        "--allow-rework-round-exceed",
        action="store_true",
        help=(
            "같은 원 빌더 Task 의 리뷰 회차 상한(3) 초과를 승인하고 리뷰 Task 를 발급"
            " (기본값: 4번째 리뷰 Task 부터 거부)"
        ),
    )
    crt.add_argument("--json", action="store_true", help="JSON 출력")

    # rework
    rwk = sub.add_parser("rework", help="반려 후 재작업 Task 를 발급하고 이력을 보존합니다.")
    rwk.add_argument("--task-id", required=True, help="반려 대상 기존 Task ID")
    rwk.add_argument("--reason", required=True, help="반려 사유")
    rwk.add_argument("--capsule", help="기존 Capsule YAML 경로 (미지정 시 자동 탐색)")
    rwk.add_argument("--report", help="기존 worker_done JSON 보고서 경로 (미지정 시 자동 탐색)")
    rwk.add_argument("--new-task-id", help="새로 발급할 재작업 Task ID")
    rwk.add_argument("--run-id", default=DEFAULT_RUN_ID, help="Run ID")
    rwk.add_argument("--capsule-dir", default=".orca/capsules", help="Capsule 저장 디렉터리")
    rwk.add_argument("--task-title", help="새 Task 제목")
    rwk.add_argument("--display-name", help="워커 행에 표시할 이름")
    rwk.add_argument("--deps", help="선행 Task ID JSON 배열 (미지정 시 반려 대상 Task ID)")
    rwk.add_argument(
        "--allow-rework-round-exceed",
        action="store_true",
        help=(
            "같은 원 Task 의 리뷰 회차 상한(3) 초과를 승인하고 재작업 Task 를 발급"
            " (기본값: 4번째 리뷰 Task 부터 거부)"
        ),
    )
    rwk.add_argument(
        "--worktree", help="워크트리 경로 (지정 시 해당 워크트리에도 Capsule 사본 자동 배치)"
    )
    rwk.add_argument("--json", action="store_true", help="JSON 출력")

    # finalize
    fin = sub.add_parser("finalize", help="worker_done -> 검증 파이프라인 실행")
    fin.add_argument("--report", required=True, help="worker_done 보고 JSON 경로")
    fin.add_argument("--capsule", required=True, help="Task Capsule YAML 경로")
    fin.add_argument("--repo", default=".", help="저장소 루트 경로")
    fin.add_argument("--worktree", help="작업 트리 경로")
    fin.add_argument("--base", default="main", help="비교 기준 git ref")
    fin.add_argument("--branch", default="HEAD", help="검증 대상 git ref")
    fin.add_argument("--reviewer", action="store_true", help="Level 2 Reviewer 실행")
    fin.add_argument(
        "--reviewer-model",
        default=None,
        help="Reviewer 모델 ID (미지정 시 빌더와 독립된 provider 계열로 자동 라우팅)",
    )
    fin.add_argument(
        "--max-diff-chars",
        type=int,
        default=None,
        help="리뷰어 diff 본문 상한 (기본: 리뷰어 도구 기본값 20000)",
    )
    fin.add_argument(
        "--allow-truncated-diff",
        action="store_true",
        help="diff 가 절단되어도 리뷰어 판정을 받아들임",
    )
    fin.add_argument(
        "--allow-skipped-gates",
        action="store_true",
        help="건너뛴 Level 1 게이트를 실패로 보지 않습니다 (기본은 실패 처리)",
    )
    fin.add_argument("--terminal", help="워커 터미널 핸들 (지정 시 종료 시 자동 승인 감시기 중지)")
    fin.add_argument("--json", action="store_true", help="JSON 출력")

    # release-worker (aliases: worker-release, release)
    rel = sub.add_parser(
        "release-worker",
        aliases=["worker-release", "release"],
        help="워커를 회수하고 대상 터미널의 자동 승인 감시기를 함께 중지합니다.",
    )
    rel.add_argument("--dispatch", "--dispatch-id", dest="dispatch_id", help="회수할 Dispatch ID")
    rel.add_argument(
        "dispatch_pos",
        nargs="?",
        default=None,
        help="회수할 Dispatch ID (위치 인자)",
    )
    rel.add_argument(
        "--terminal", help="워커 터미널 핸들 (미지정 시 Capsule/worker-show 자동 해석)"
    )
    rel.add_argument("--capsule", help="Task Capsule YAML 경로")
    rel.add_argument("--task-id", help="Task ID (Capsule 자동 탐색용)")
    rel.add_argument("--capsule-dir", default=".orca/capsules", help="Capsule 저장 디렉터리")
    rel.add_argument("--json", action="store_true", help="JSON 출력")

    # status
    sts = sub.add_parser("status", help="Task / Run 상태를 조회합니다.")
    sts.add_argument("--run-id", default=DEFAULT_RUN_ID, help="Run ID")
    sts.add_argument("--task-id", help="Task ID")
    sts.add_argument("--json", action="store_true", help="JSON 출력")

    # coordinator-capsule
    ccp = sub.add_parser(
        "coordinator-capsule",
        help="워커 없이 코디네이터가 직접 쓴 브랜치용 최소 Capsule 을 만듭니다 (Orca Task 미생성).",
    )
    ccp.add_argument("--slug", required=True, help="Capsule 식별자 (영문 소문자·숫자·하이픈만)")
    ccp.add_argument("--objective", required=True, help="작업 목표")
    ccp.add_argument(
        "--scope",
        action="append",
        required=True,
        help="쓰기 허용 경로 (저장소 상대 경로, 반복 지정 가능)",
    )
    ccp.add_argument(
        "--out",
        help="출력 Capsule 경로 (기본: .orca/capsules/coord_<slug>/capsule.yaml)",
    )
    ccp.add_argument("--json", action="store_true", help="JSON 출력")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.command == "expand":
        return cmd_expand(args)
    if args.command == "coordinator-capsule":
        return cmd_coordinator_capsule(args)
    if args.command in ("prepare-worker", "prepare"):
        return cmd_prepare_worker(args)
    if args.command == "create":
        return cmd_create(args)
    if args.command == "rework":
        return cmd_rework(args)
    if args.command == "dispatch":
        return cmd_dispatch(args)
    if args.command == "finalize":
        return cmd_finalize(args)
    if args.command in ("release-worker", "worker-release", "release"):
        return cmd_release_worker(args)
    if args.command == "status":
        return cmd_status(args)
    return 1


if __name__ == "__main__":
    sys.exit(main())
