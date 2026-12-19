#!/usr/bin/env python3
"""변경 파일에서 import 관계로 영향 테스트를 골라 빠른 빌더 루프를 돕습니다.

게이트와 병합 증거는 여전히 전량 시험을 기준으로 합니다. 이 도구는 빌더가
반복 개발 중 관련 시험만 빠르게 돌리기 위한 보조 명령이며, 선택 결과가
비어 있으면 전량 시험 명령으로 넘어갑니다.

사용 예:
    python3 scripts/impacted_tests.py --base main
    python3 scripts/impacted_tests.py --base main --run
"""

from __future__ import annotations

import argparse
import ast
import json
import subprocess  # nosec B404 - 고정된 git/pytest 인자만 실행합니다
import sys
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
FULL_SUITE_CMD = ["uv", "run", "pytest", "tests/", "-q", "-m", "not data_assets"]
SKIP_DIRS = {
    ".git",
    ".venv",
    "venv",
    "node_modules",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".cache",
    "dist",
    "build",
}


def module_name_for_path(path: Path, repo: Path) -> str:
    """저장소 루트 기준 상대 경로를 점 표기 모듈 이름으로 바꿉니다."""
    rel = path.resolve().relative_to(repo.resolve())
    parts = list(rel.with_suffix("").parts)
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def _iter_python_files(repo: Path) -> list[Path]:
    files: list[Path] = []
    for path in repo.rglob("*.py"):
        rel_parts = path.relative_to(repo).parts
        if any(part in SKIP_DIRS for part in rel_parts):
            continue
        files.append(path)
    return sorted(files)


def _resolve_relative_module(
    current_module: str, is_package: bool, level: int, module: str | None
) -> str:
    parts = current_module.split(".") if current_module else []
    package_parts = parts if is_package else parts[:-1]
    drop = max(level - 1, 0)
    if drop:
        package_parts = package_parts[:-drop]
    base = ".".join(package_parts)
    if module:
        return f"{base}.{module}" if base else module
    return base


def collect_imports(path: Path, repo: Path) -> set[str]:
    """파일 하나의 import 대상 모듈 이름을 수집합니다."""
    try:
        source = path.read_text(encoding="utf-8", errors="ignore")
        tree = ast.parse(source, filename=str(path))
    except (OSError, SyntaxError):
        return set()
    module = module_name_for_path(path, repo)
    is_package = path.name == "__init__.py"
    imports: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imports.add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = _resolve_relative_module(module, is_package, node.level, node.module)
            else:
                base = node.module or ""
            if base:
                imports.add(base)
            for alias in node.names:
                if alias.name == "*":
                    continue
                target = f"{base}.{alias.name}" if base else alias.name
                imports.add(target)
    return imports


def build_import_graph(repo: Path) -> tuple[dict[str, Path], dict[str, set[str]]]:
    """모듈 이름 -> 파일, 파일 모듈 -> 의존 모듈 집합 그래프를 만듭니다."""
    module_to_path: dict[str, Path] = {}
    dependencies: dict[str, set[str]] = {}
    for path in _iter_python_files(repo):
        module = module_name_for_path(path, repo)
        if not module:
            continue
        module_to_path[module] = path
        dependencies[module] = collect_imports(path, repo)
    return module_to_path, dependencies


def _changed_module_names(changed_files: list[str]) -> set[str]:
    modules: set[str] = set()
    for raw in changed_files:
        path = Path(raw)
        if path.suffix != ".py":
            continue
        parts = list(path.with_suffix("").parts)
        if parts and parts[-1] == "__init__":
            parts = parts[:-1]
        if parts:
            modules.add(".".join(parts))
    return modules


def _test_files(repo: Path, module_to_path: dict[str, Path]) -> dict[str, Path]:
    tests: dict[str, Path] = {}
    for module, path in module_to_path.items():
        rel = path.relative_to(repo).as_posix()
        name = path.name
        if rel.startswith("tests/") and (name.startswith("test_") or name.endswith("_test.py")):
            tests[module] = path
    return tests


def select_impacted_tests(changed_files: list[str], repo: Path) -> list[str]:
    """변경 파일에서 import 관계로 영향을 받는 시험 파일 경로를 고릅니다."""
    repo = Path(repo).resolve()
    module_to_path, dependencies = build_import_graph(repo)
    tests = _test_files(repo, module_to_path)
    if not changed_files:
        return []

    changed_paths = [item.strip().replace("\\", "/") for item in changed_files if item.strip()]
    if any(Path(item).name == "conftest.py" for item in changed_paths):
        return sorted(path.relative_to(repo).as_posix() for path in tests.values())

    changed_modules = _changed_module_names(changed_paths)
    changed_test_modules: set[str] = set()
    for item in changed_paths:
        path = Path(item)
        if path.suffix != ".py":
            continue
        module = module_name_for_path(repo / path, repo)
        if module in tests:
            changed_test_modules.add(module)
        # 파일이 삭제되었거나 이동했어도 경로 기반 모듈 이름으로 시험을 찾습니다.
        changed_modules.add(module)

    reverse: dict[str, set[str]] = {}
    for importer, deps in dependencies.items():
        for dep in deps:
            reverse.setdefault(dep, set()).add(importer)
            # from pkg import sub 형태로 상위 모듈만 적힌 경우도 하위 변경에 반응하게 합니다.
            dep_parts = dep.split(".")
            for idx in range(1, len(dep_parts)):
                reverse.setdefault(".".join(dep_parts[:idx]), set()).add(importer)

    stack = list(changed_modules)
    visited: set[str] = set()
    impacted_modules: set[str] = set()
    while stack:
        current = stack.pop()
        if current in visited:
            continue
        visited.add(current)
        impacted_modules.add(current)
        for dependent in reverse.get(current, set()):
            if dependent not in visited:
                stack.append(dependent)

    impacted: set[str] = set()
    for module in impacted_modules | changed_test_modules:
        if module in tests:
            impacted.add(tests[module].relative_to(repo).as_posix())
    for item in changed_paths:
        path = Path(item)
        if (
            path.suffix == ".py"
            and item.startswith("tests/")
            and (path.name.startswith("test_") or path.name.endswith("_test.py"))
            and (repo / item).exists()
        ):
            impacted.add(item)
    return sorted(impacted)


def git_changed_files(repo: Path, base: str = "main") -> list[str]:
    """git diff --name-only <base> 로 변경 파일 목록을 가져옵니다."""
    proc = subprocess.run(  # nosec B603 B607
        ["git", "diff", "--name-only", base],
        cwd=str(repo),
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip() or f"git diff 실패 (base={base})")
    return [line.strip() for line in proc.stdout.splitlines() if line.strip()]


def pytest_argv(impacted_tests: list[str]) -> list[str]:
    """선택 결과가 비면 전량 시험 명령으로 넘어갑니다."""
    if impacted_tests:
        return ["uv", "run", "pytest", *impacted_tests, "-q"]
    return list(FULL_SUITE_CMD)


def build_result(changed_files: list[str], repo: Path) -> dict[str, Any]:
    impacted = select_impacted_tests(changed_files, repo)
    return {
        "schema": "IMPACTED_TESTS_V1",
        "changed_files": changed_files,
        "impacted_tests": impacted,
        "fallback_full": not impacted,
        "command": pytest_argv(impacted),
    }


def parse_arguments(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="변경 파일의 import 관계로 영향 테스트를 골라 빠른 루프 명령을 만듭니다."
    )
    parser.add_argument("--repo", type=Path, default=PROJECT_ROOT, help="저장소 루트")
    parser.add_argument("--base", default="main", help="비교 기준 git ref (기본: main)")
    parser.add_argument(
        "--changed",
        action="append",
        default=None,
        help="git 대신 직접 지정할 변경 파일 경로(반복 가능)",
    )
    parser.add_argument("--json", action="store_true", help="결과를 JSON 으로 출력")
    parser.add_argument("--run", action="store_true", help="선택한 pytest 명령을 실제로 실행")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_arguments(argv)
    repo = args.repo.resolve()
    try:
        changed = list(args.changed) if args.changed else git_changed_files(repo, args.base)
    except (OSError, RuntimeError) as exc:
        sys.stderr.write(f"오류 [impacted_tests]: {exc}\n")
        return 2
    result = build_result(changed, repo)
    if args.json:
        print(json.dumps(result, indent=2, ensure_ascii=False))
    else:
        print(" ".join(result["command"]))
    if args.run:
        return subprocess.run(result["command"], cwd=str(repo), check=False).returncode  # nosec B603
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
