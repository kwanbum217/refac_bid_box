"""
tests/test_ci_lint_dependency_group.py

actionlint-py 를 별도 lint 의존성 그룹으로 두는 계약을 정적으로 검증합니다.

  1. pyproject.toml 의 dependency-groups 에 lint 그룹이 있고 actionlint-py 가
     dev 가 아니라 lint 에만 속한다.
  2. [tool.uv].default-groups 에 dev 와 lint 가 함께 있어 로컬 기본 uv sync 는
     지금처럼 actionlint 를 설치한다.
  3. .github/workflows/ci.yml 에서 actionlint 를 실행하는 작업은 기본 uv sync 를
     쓰고, 그 밖의 작업은 --no-group lint 로 설치해 릴리스 바이너리 다운로드
     실패가 시험 작업을 막지 않는다.

워크플로를 실행하지 않고 파일 내용만 대조합니다.
"""

from __future__ import annotations

import tomllib
from pathlib import Path
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
PYPROJECT_PATH = REPO_ROOT / "pyproject.toml"
CI_WORKFLOW_PATH = REPO_ROOT / ".github" / "workflows" / "ci.yml"

LINT_GROUP = "lint"
ACTIONLINT_PACKAGE = "actionlint-py"
ACTIONLINT_COMMAND = "actionlint"
INSTALL_STEP_NAME = "Install dependencies"


def _pyproject() -> dict[str, Any]:
    with PYPROJECT_PATH.open("rb") as file:
        data = tomllib.load(file)
    assert isinstance(data, dict), "pyproject.toml 최상위는 테이블이어야 합니다."
    return data


def _ci_jobs() -> dict[str, Any]:
    data = yaml.safe_load(CI_WORKFLOW_PATH.read_text(encoding="utf-8"))
    assert isinstance(data, dict), "ci.yml 최상위 YAML 은 딕셔너리여야 합니다."
    jobs = data.get("jobs")
    assert isinstance(jobs, dict), "ci.yml 에 jobs 테이블이 있어야 합니다."
    return jobs


def _package_names(entries: list[str]) -> set[str]:
    names = set()
    for entry in entries:
        name = entry.split(";")[0].split("=")[0].split(">")[0].split("<")[0].split("!")[0]
        names.add(name.strip())
    return names


def _job_steps(job: dict[str, Any]) -> list[dict[str, Any]]:
    steps = job.get("steps", [])
    assert isinstance(steps, list), "job steps 는 배열이어야 합니다."
    return [step for step in steps if isinstance(step, dict)]


def _is_install_step(step: dict[str, Any]) -> bool:
    return step.get("name") == INSTALL_STEP_NAME and "uv sync" in str(step.get("run", ""))


def _uses_actionlint(job: dict[str, Any]) -> bool:
    for step in _job_steps(job):
        run = str(step.get("run", ""))
        if ACTIONLINT_COMMAND in run and "uv run actionlint" in run:
            return True
    return False


def test_actionlint_py_lives_in_lint_group_only() -> None:
    pyproject = _pyproject()
    groups = pyproject.get("dependency-groups")
    assert isinstance(groups, dict), "dependency-groups 테이블이 있어야 합니다."
    assert LINT_GROUP in groups, "lint 의존성 그룹이 있어야 합니다."

    lint_names = _package_names(list(groups[LINT_GROUP]))
    assert ACTIONLINT_PACKAGE in lint_names, "lint 그룹에 actionlint-py 가 있어야 합니다."

    for group_name, entries in groups.items():
        if group_name == LINT_GROUP:
            continue
        names = _package_names(list(entries))
        assert ACTIONLINT_PACKAGE not in names, (
            f"{group_name} 그룹에 actionlint-py 가 남아 있습니다. lint 그룹으로만 두어야 합니다."
        )


def test_default_groups_keep_actionlint_locally() -> None:
    pyproject = _pyproject()
    tool = pyproject.get("tool")
    assert isinstance(tool, dict), "[tool] 테이블이 있어야 합니다."
    uv_config = tool.get("uv")
    assert isinstance(uv_config, dict), "[tool.uv] 테이블이 있어야 합니다."
    default_groups = uv_config.get("default-groups")
    assert isinstance(default_groups, list), "[tool.uv] default-groups 는 배열이어야 합니다."
    assert "dev" in default_groups, "default-groups 에 dev 가 있어야 합니다."
    assert LINT_GROUP in default_groups, (
        "default-groups 에 lint 가 있어야 로컬 기본 uv sync 가 actionlint 를 설치합니다."
    )


def test_lint_job_keeps_default_install() -> None:
    actionlint_jobs = {name for name, job in _ci_jobs().items() if _uses_actionlint(job)}
    assert actionlint_jobs, "ci.yml 에 actionlint 를 실행하는 작업이 있어야 합니다."

    for name in sorted(actionlint_jobs):
        steps = [s for s in _job_steps(_ci_jobs()[name]) if _is_install_step(s)]
        assert len(steps) == 1, f"{name} 작업의 의존성 설치 단계 수가 예상과 다릅니다."
        run = str(steps[0]["run"]).strip()
        assert run == "uv sync", (
            f"{name} 작업은 actionlint 를 쓰므로 기본 uv sync(dev+lint)로 설치해야 합니다: {run}"
        )


def test_other_jobs_skip_lint_group() -> None:
    jobs = _ci_jobs()
    checked = 0
    for name, job in sorted(jobs.items()):
        if _uses_actionlint(job):
            continue
        for step in _job_steps(job):
            if not _is_install_step(step):
                continue
            checked += 1
            run = str(step["run"]).strip()
            assert "--no-group lint" in run, (
                f"{name} 작업의 의존성 설치는 --no-group lint 로 actionlint-py 를 제외해야 합니다: {run}"
            )
    assert checked > 0, "ci.yml 에 uv sync 설치 단계가 있어야 합니다."


def test_production_exports_exclude_default_groups() -> None:
    """운영 의존성 내보내기는 --no-default-groups 로 lint 그룹까지 뺀다.

    --no-dev 는 dev 그룹만 빼고 기본 그룹인 lint 는 남겨, actionlint-py(Go 바이너리)가
    운영 이미지와 constraints.txt 에 들어가 Trivy 가 Go stdlib CVE 로 실패했다(2026-12-01).
    """
    dockerfile = (REPO_ROOT / "Dockerfile").read_text(encoding="utf-8")
    export_lines = [line for line in dockerfile.splitlines() if "uv export" in line]
    assert export_lines, "Dockerfile 에 uv export 단계가 있어야 합니다."
    for line in export_lines:
        assert "--no-default-groups" in line, (
            f"운영 이미지 내보내기는 --no-default-groups 여야 합니다: {line}"
        )
        assert "--no-dev" not in line, f"--no-dev 는 lint 그룹을 남깁니다: {line}"

    constraints = (REPO_ROOT / "constraints.txt").read_text(encoding="utf-8").lower()
    assert ACTIONLINT_PACKAGE not in constraints, (
        "운영 constraints.txt 에 actionlint-py 가 있으면 안 됩니다."
    )
