#!/usr/bin/env python3
"""
tests/test_risk_tier_parent_scope_20261228.py

상위 폴더 scope 가 그 안의 핵심 경로 등급을 따르는지 검증한다.
"""

from __future__ import annotations

import pytest

CORE_PARENT_FOLDERS = [
    "src",
    "src/app",
    "src/app/api",
    "src/app/services",
    "src/app/core",
    "scripts",
]

FOLDER_NOTATION_VARIANTS = [
    "./src/app/api",
    "./src/app/api/",
    "src/app/api/*",
    "src/app/api/**",
    ".",
]


def _floor(scope: list[str]) -> str:
    from scripts import orca_risk_tier

    return orca_risk_tier.tier_floor_from_scope(scope)


@pytest.mark.parametrize("folder", CORE_PARENT_FOLDERS)
@pytest.mark.parametrize("trailing_slash", ["", "/"])
def test_core_parent_folders_raise_to_core(folder, trailing_slash):
    assert _floor([f"{folder}{trailing_slash}"]) == "core"


@pytest.mark.parametrize("path", FOLDER_NOTATION_VARIANTS)
def test_folder_notation_variants_raise_to_core(path):
    assert _floor([path]) == "core"


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("src/app/templates", "routine"),
        ("src/app/templates/", "routine"),
        ("docs/", "explore"),
        ("tests/", "routine"),
        ("frontend", "routine"),
        ("frontend/", "routine"),
        ("src/app/api_old", "routine"),
        ("src/app/api_old/", "routine"),
        ("src/app/models_backup", "routine"),
        ("src/app/models_backup/", "routine"),
    ],
)
def test_folders_without_core_paths_keep_tier(path, expected):
    assert _floor([path]) == expected


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("src/ml/", "core"),
        ("migrations/", "core"),
        ("src/app/api/v1/", "core"),
        ("src/app/models/", "core"),
    ],
)
def test_folder_scope_does_not_lower_existing_core(path, expected):
    assert _floor([path]) == expected


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("src/app/api/v1/bids.py", "core"),
        ("src/app/services/automation_tokens.py", "core"),
        ("src/app/core/db.py", "core"),
        ("frontend/Dockerfile", "core"),
        ("src/app/services/other_service.py", "routine"),
        ("src/app/core/config.py", "routine"),
        ("src/app/templates/example.html", "routine"),
        ("src/utils/helpers.py", "routine"),
        ("tests/test_example.py", "routine"),
        ("docs/README.md", "explore"),
    ],
)
def test_individual_file_scopes_stay_unchanged(path, expected):
    assert _floor([path]) == expected


def test_empty_scope_stays_explore():
    assert _floor([]) == "explore"


def test_mixed_scope_uses_highest_tier():
    assert _floor(["docs/", "src/app/services/"]) == "core"
