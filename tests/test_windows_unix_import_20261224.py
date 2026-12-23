"""Windows 에서 유닉스 전용 모듈을 최상위에서 불러오지 않는지 정적으로 검사합니다."""

from __future__ import annotations

import ast
import contextlib
import hashlib
import json
import sys
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

UNIX_ONLY_TOP_LEVEL_MODULES = frozenset(
    {
        "_posixsubprocess",
        "crypt",
        "fcntl",
        "grp",
        "nis",
        "posix",
        "pty",
        "pwd",
        "resource",
        "spwd",
        "syslog",
        "termios",
        "tty",
    }
)
REPO_ROOT = Path(__file__).resolve().parents[1]
_MISSING = object()


def _is_unix_only_module(name: str) -> bool:
    return name.split(".")[0] in UNIX_ONLY_TOP_LEVEL_MODULES


def _exception_names(node: ast.expr | None) -> set[str]:
    if node is None:
        return set()
    if isinstance(node, ast.Name):
        return {node.id}
    if isinstance(node, ast.Attribute):
        return {node.attr}
    if isinstance(node, ast.Tuple | ast.List):
        names: set[str] = set()
        for element in node.elts:
            names |= _exception_names(element)
        return names
    return set()


def _catches_import_error(handler: ast.ExceptHandler) -> bool:
    return bool(_exception_names(handler.type) & {"ImportError", "ModuleNotFoundError"})


def _is_os_guard(test: ast.expr) -> bool:
    for node in ast.walk(test):
        if isinstance(node, ast.Name) and node.id == "TYPE_CHECKING":
            return True
        if isinstance(node, ast.Attribute):
            if node.attr == "TYPE_CHECKING":
                return True
            if isinstance(node.value, ast.Name):
                if node.value.id == "os" and node.attr == "name":
                    return True
                if node.value.id == "sys" and node.attr == "platform":
                    return True
                if node.value.id == "platform" and node.attr in {
                    "mac_ver",
                    "platform",
                    "system",
                    "uname",
                    "win32_ver",
                }:
                    return True
    return False


def _unguarded_unix_only_imports(source: str) -> list[tuple[int, str]]:
    tree = ast.parse(source)
    violations: list[tuple[int, str]] = []

    def visit(nodes: list[ast.stmt], guarded: bool) -> None:
        for node in nodes:
            if isinstance(node, ast.Import):
                if guarded:
                    continue
                for alias in node.names:
                    if _is_unix_only_module(alias.name):
                        violations.append((node.lineno, alias.name))
            elif isinstance(node, ast.ImportFrom):
                if (
                    not guarded
                    and node.level == 0
                    and node.module
                    and _is_unix_only_module(node.module)
                ):
                    violations.append((node.lineno, node.module))
            elif isinstance(node, ast.If):
                branch_guarded = guarded or _is_os_guard(node.test)
                visit(node.body, branch_guarded)
                visit(node.orelse, branch_guarded)
            elif isinstance(node, ast.Try):
                body_guarded = guarded or any(_catches_import_error(h) for h in node.handlers)
                visit(node.body, body_guarded)
                for handler in node.handlers:
                    visit(handler.body, guarded)
                visit(node.orelse, guarded)
                visit(node.finalbody, guarded)
            elif isinstance(node, ast.ClassDef):
                visit(node.body, guarded)
            elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            elif isinstance(node, ast.With | ast.AsyncWith):
                visit(node.body, guarded)
            elif isinstance(node, ast.For | ast.AsyncFor | ast.While):
                visit(node.body, guarded)
                visit(node.orelse, guarded)
            elif isinstance(node, ast.Match):
                for case in node.cases:
                    visit(case.body, guarded)

    visit(tree.body, False)
    return violations


@contextlib.contextmanager
def _without_unix_resource(*module_names: str) -> Iterator[None]:
    saved_modules: dict[str, Any] = {}
    saved_attrs: dict[tuple[str, str], Any] = {}
    for name in module_names:
        parent_name, _, child_name = name.rpartition(".")
        parent = sys.modules.get(parent_name)
        if parent is not None:
            saved_attrs[(parent_name, child_name)] = getattr(parent, child_name, _MISSING)
            if hasattr(parent, child_name):
                delattr(parent, child_name)
        saved_modules[name] = sys.modules.pop(name, _MISSING)
    saved_resource = sys.modules.get("resource", _MISSING)
    sys.modules["resource"] = None  # type: ignore[assignment]
    try:
        yield
    finally:
        for name in module_names:
            sys.modules.pop(name, None)
        for name, module in saved_modules.items():
            if module is not _MISSING:
                sys.modules[name] = module
        for (parent_name, child_name), attr in saved_attrs.items():
            parent = sys.modules.get(parent_name)
            if parent is None:
                continue
            if attr is _MISSING:
                if hasattr(parent, child_name):
                    delattr(parent, child_name)
            else:
                setattr(parent, child_name, attr)
        if saved_resource is _MISSING:
            sys.modules.pop("resource", None)
        else:
            sys.modules["resource"] = saved_resource


def test_src_modules_import_without_unix_resource_module() -> None:
    import importlib

    error: Exception | None = None
    max_rss_mb: Any = "not-called"
    with _without_unix_resource("src.ml.core4_prospective", "src.tasks.worker"):
        try:
            prospective = importlib.import_module("src.ml.core4_prospective")
            worker = importlib.import_module("src.tasks.worker")
            assert worker is not None
            max_rss_mb = prospective._max_rss_mb()
        except Exception as exc:
            error = exc
    assert error is None, f"resource 없이 src 모듈을 불러와야 합니다: {error!r}"
    assert max_rss_mb is None, "측정할 수 없는 최고 메모리는 0 이 아니라 None 이어야 합니다"


def test_max_rss_mb_keeps_existing_megabyte_conversion(monkeypatch: pytest.MonkeyPatch) -> None:
    from src.ml import core4_prospective as prospective

    class Usage:
        def __init__(self, ru_maxrss: int) -> None:
            self.ru_maxrss = ru_maxrss

    fake = ModuleType("resource")
    fake.RUSAGE_SELF = 0  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "resource", fake)

    fake.getrusage = lambda _who: Usage(2_048_000)  # type: ignore[attr-defined]  # Linux KiB
    assert prospective._max_rss_mb() == 2000.0

    fake.getrusage = lambda _who: Usage(2_097_152_000)  # type: ignore[attr-defined]  # macOS bytes
    assert prospective._max_rss_mb() == 2000.0


def test_load_arm_models_reads_metadata_with_unknown_max_rss_mb(tmp_path: Path) -> None:
    import joblib

    from src.ml import core4_prospective as prospective

    for arm in prospective.ARMS:
        arm_dir = tmp_path / arm
        arm_dir.mkdir()
        joblib.dump({"arm": arm}, arm_dir / "model.bin")
        joblib.dump({"arm": arm, "q90": True}, arm_dir / "model_q90.bin")
        metadata = {
            "schema_version": "core4_prospective_model_v1",
            "arm": arm,
            "features": [],
            "conformal_delta": 0.0,
            "max_rss_mb": None,
            "model_sha256": hashlib.sha256((arm_dir / "model.bin").read_bytes()).hexdigest(),
            "q90_sha256": hashlib.sha256((arm_dir / "model_q90.bin").read_bytes()).hexdigest(),
        }
        (arm_dir / "metadata.json").write_text(json.dumps(metadata), encoding="utf-8")

    loaded = prospective.load_arm_models(tmp_path)
    assert {
        arm: loaded[arm]["metadata"]["max_rss_mb"] for arm in prospective.ARMS
    } == dict.fromkeys(prospective.ARMS, None)


@pytest.mark.parametrize(
    "source",
    [
        "import resource\n",
        "import resource as res\n",
        "import os, fcntl\n",
        "from resource import getrusage\n",
        "from resource import getrusage as usage\n",
        "import fcntl.ioctl\n",
        "from pwd.submodule import thing\n",
        "if feature_flag:\n    import resource\n",
        "if True:\n    if feature_flag:\n        import termios\n",
        "class Holder:\n    import pty\n",
        "try:\n    import resource\nexcept ValueError:\n    pass\n",
        "try:\n    import resource\nexcept ImportError:\n    import fcntl\n",
        "with open('x'):\n    import grp\n",
    ],
)
def test_scanner_flags_unprotected_unix_only_imports(source: str) -> None:
    assert _unguarded_unix_only_imports(source)


@pytest.mark.parametrize(
    "source",
    [
        "try:\n    import resource\nexcept ImportError:\n    resource = None\n",
        "try:\n    from fcntl import ioctl\nexcept ModuleNotFoundError:\n    ioctl = None\n",
        "try:\n    import pwd\nexcept (ImportError, OSError):\n    pwd = None\n",
        "if os.name != 'nt':\n    import termios\n",
        "if sys.platform.startswith('linux'):\n    from pwd import getpwnam\n",
        "if platform.system() == 'Linux':\n    import resource\n",
        "if TYPE_CHECKING:\n    import pty\n",
        "if typing.TYPE_CHECKING:\n    from fcntl import ioctl\n",
        "if os.name != 'nt':\n    if TYPE_CHECKING:\n        import fcntl\n",
        "def local_import():\n    import resource\n",
        "async def local_async_import():\n    from grp import getgrnam\n",
        "try:\n    if os.name != 'nt':\n        import fcntl\nexcept ImportError:\n    pass\n",
        "import os\nimport sys\nimport typing\nfrom typing import TYPE_CHECKING\nimport platform\n",
    ],
)
def test_scanner_allows_guarded_and_local_unix_only_imports(source: str) -> None:
    assert _unguarded_unix_only_imports(source) == []


def test_current_src_and_tests_have_no_unprotected_unix_only_top_level_imports() -> None:
    violations: list[str] = []
    for base in ("src", "tests"):
        for path in sorted((REPO_ROOT / base).rglob("*.py")):
            for line, module in _unguarded_unix_only_imports(path.read_text(encoding="utf-8")):
                violations.append(f"{path.relative_to(REPO_ROOT)}:{line} {module}")
    assert violations == [], "\n".join(violations)
