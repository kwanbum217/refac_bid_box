"""문서 검사 환경변수 접두사 예외 시험(2026-12-28)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "scripts" / "validate_doc_reality.py"


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _fixture(root: Path, env_name: str) -> None:
    _write(root / ".gitignore", "__pycache__/\n.venv/\n")
    _write(root / "README.md", "# fixture\n")
    _write(
        root / "docs" / "ops" / "runbook.md",
        f"환경 변수 예시: `.env`의 `{env_name}` 설정\n",
    )


def _run(root: Path) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "GIT_CEILING_DIRECTORIES": str(root.parent)}
    env.pop("GIT_DIR", None)
    env.pop("GIT_WORK_TREE", None)
    return subprocess.run(  # noqa: S603
        [sys.executable, str(SCRIPT), "--root", str(root), "--json"],
        text=True,
        capture_output=True,
        check=False,
        env=env,
    )


def test_cline_prefix_is_not_exempt(tmp_path: Path) -> None:
    _fixture(tmp_path, "CLINE_API_KEY")
    proc = _run(tmp_path)
    assert proc.returncode == 1, proc.stderr
    payload = json.loads(proc.stdout)
    targets = {(item["category"], item["target"]) for item in payload["findings"]}
    assert ("env_var", "CLINE_API_KEY") in targets


def test_opencode_prefix_remains_exempt(tmp_path: Path) -> None:
    _fixture(tmp_path, "OPENCODE_API_KEY")
    proc = _run(tmp_path)
    assert proc.returncode == 0, proc.stdout
    payload = json.loads(proc.stdout)
    assert payload["findings"] == []
