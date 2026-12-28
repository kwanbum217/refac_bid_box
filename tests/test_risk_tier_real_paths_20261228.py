#!/usr/bin/env python3
"""
tests/test_risk_tier_real_paths_20261228.py

실제 저장소 경로 기준 위험 등급 정책 시험.
- DB 스키마, 인증과 보안, 공개 API 의 실제 경로와 폴더 형태가 core 로 판정되는지 본다.
- 정책의 모든 패턴이 git 추적 파일과 하나 이상 대응하는지 보고, 대응하지 않는 패턴은
  사유가 적힌 예외만 허용한다. 예외에 남은 패턴이 실제로 대응하면 실패한다.
- git 저장소가 아닌 트리(게이트 11 의 git archive 기준 트리)에서는 파일 시스템을
  훑어 경로 목록을 만들고, 죽은 패턴 검출 시험은 고정 경로 목록으로 돈다.
"""

from __future__ import annotations

import fnmatch
import os
import subprocess
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent

# 기존 시험이 옛 경로의 core 판정을 단언하고 있어 유지하는 패턴과, Git 미추적 경로 예외.
DEAD_PATTERN_EXCEPTIONS = {
    "alembic/**": "기존 시험이 옛 alembic 경로 판정을 단언한다. 실제 마이그레이션은 migrations/ 를 쓴다.",
    "src/app/auth*": "기존 인증 경로 패턴이다. 실제 인증 코드는 src/app/services/auth_forms.py 와 automation_tokens.py 를 쓴다.",
    "src/db/**": "기존 DB 경로 패턴이다. 실제 DB 코드는 src/app/models/, src/app/core/db.py, migrations/ 를 쓴다.",
    "**/migrations/**": "기존 마이그레이션 패턴이다. 루트 migrations/ 경로는 별도 패턴으로 판정한다.",
    "src/api/**": "기존 공개 API 경로 패턴이다. 실제 공개 API 는 src/app/api/v1/ 을 쓴다.",
    ".orca/**": "Orca 캡슐과 보고서는 .gitignore 로 제외된 런타임 산출물이라 추적 파일이 없다.",
}

# 죽은 패턴 검출 시험 전용 고정 경로 목록. git 저장소 밖에서도 돌아야 한다.
FIXED_TRACKED_FILES = [
    "src/app/models/bids.py",
    "src/app/core/db.py",
    "src/app/api/v1/bids.py",
    "docs/README.md",
]

CORE_REAL_PATHS = [
    "migrations/versions/abc.py",
    "migrations/env.py",
    "src/app/models/bids.py",
    "src/app/core/db.py",
    "src/app/api/v1/bids.py",
    "src/app/core/security.py",
    "src/app/core/origin_guard.py",
    "src/app/services/automation_tokens.py",
    "src/app/services/auth_forms.py",
    "migrations",
    "migrations/",
    "migrations/versions",
    "migrations/versions/",
    "src/app/models",
    "src/app/models/",
    "src/app/api/v1",
    "src/app/api/v1/",
]

UNCHANGED_ROUTINE_PATHS = [
    "src/app/services",
    "src/app/services/",
    "src/app/services/other_service.py",
    "src/app/templates",
    "src/app/templates/",
    "src/app/templates/example.html",
    "src/app/core/config.py",
    "src/app/api/",
    "src/app/api/ui.py",
    "src/utils/helpers.py",
    "unknown/file.xyz",
]


def _floor(path: str) -> str:
    from scripts import orca_risk_tier

    return orca_risk_tier.tier_floor_from_scope([path])


def _policy() -> dict:
    policy_path = REPO_ROOT / ".agents" / "policies" / "risk_tiers.yaml"
    with policy_path.open("r", encoding="utf-8") as f:
        return yaml.safe_load(f)


# git 사본을 파일 시스템으로 훑을 때 제외할 런타임·도구 폴더
EXCLUDED_WALK_DIRS = {
    ".git",
    ".venv",
    ".orca",
    "node_modules",
    "__pycache__",
    ".pytest_cache",
    ".cache",
}


def _walk_repo_files() -> list[str]:
    paths = []
    for root, dirnames, filenames in os.walk(REPO_ROOT, followlinks=False):
        root_path = Path(root)
        dirnames[:] = [
            name
            for name in dirnames
            if name not in EXCLUDED_WALK_DIRS and not (root_path / name).is_symlink()
        ]
        for name in filenames:
            paths.append((root_path / name).relative_to(REPO_ROOT).as_posix())
    return paths


def _tracked_files() -> list[str]:
    if not (REPO_ROOT / ".git").exists():
        return _walk_repo_files()
    result = subprocess.run(
        ["git", "ls-files", "-z"],  # noqa: S607 - PATH 의 git 을 호출합니다
        cwd=REPO_ROOT,
        capture_output=True,
        check=True,
    )
    return [path for path in result.stdout.decode("utf-8").split("\0") if path]


def _pattern_exists(pattern: str, tracked: list[str]) -> bool:
    normalized = pattern.rstrip("/")
    if any(fnmatch.fnmatch(path, pattern) or fnmatch.fnmatch(path, normalized) for path in tracked):
        return True
    if any(ch in normalized for ch in "*?["):
        return False
    prefix = f"{normalized}/"
    return any(path.startswith(prefix) for path in tracked)


def _pattern_errors(
    patterns: list[str], tracked: list[str], exceptions: dict[str, str]
) -> list[str]:
    errors = []
    for pattern in patterns:
        if not pattern:
            continue
        exists = _pattern_exists(pattern, tracked)
        if exists and pattern in exceptions:
            errors.append(f"맞는 패턴이 예외 목록에 남아 있음: {pattern}")
        if not exists:
            if pattern not in exceptions:
                errors.append(f"추적 파일과 맞지 않는 패턴: {pattern}")
            elif not str(exceptions[pattern]).strip():
                errors.append(f"예외 사유가 비어 있음: {pattern}")
    return errors


@pytest.mark.parametrize("path", CORE_REAL_PATHS)
def test_approved_real_paths_are_core(path):
    assert _floor(path) == "core"


@pytest.mark.parametrize("path", UNCHANGED_ROUTINE_PATHS)
def test_unapproved_paths_stay_routine(path):
    assert _floor(path) == "routine"


def test_docs_only_stays_explore():
    assert _floor("docs/README.md") == "explore"


def test_policy_patterns_match_tracked_files_or_documented_exception():
    tracked = _tracked_files()
    patterns = [entry.get("pattern", "") for entry in _policy()["scope_tier_floor"]]
    errors = _pattern_errors(patterns, tracked, DEAD_PATTERN_EXCEPTIONS)
    assert errors == []


def test_dead_pattern_detection_rejects_new_nonexistent_pattern():
    errors = _pattern_errors(["src/app/does_not_exist/**"], FIXED_TRACKED_FILES, {})
    assert any("does_not_exist" in error for error in errors)


def test_dead_pattern_detection_rejects_matched_pattern_in_exceptions():
    errors = _pattern_errors(
        ["src/app/models/bids.py"],
        FIXED_TRACKED_FILES,
        {"src/app/models/bids.py": "reason"},
    )
    assert any("예외 목록" in error for error in errors)


def test_dead_pattern_detection_requires_exception_reason():
    errors = _pattern_errors(
        ["missing/path/**"],
        FIXED_TRACKED_FILES,
        {"missing/path/**": "   "},
    )
    assert any("사유" in error for error in errors)
