"""docs/analysis 상태 원장 스크립트(scripts/analysis_index.py) 시험.

원장과 실제 문서 집합이 어긋나거나, 잘못된 status 또는 없는 superseded_by 대상이
있으면 check 가 실패하는지, build 가 기존 상태를 보존하는지, render 가 결정적인지
확인합니다. 새 심볼 import 는 시험 함수 안에서만 합니다.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "scripts" / "analysis_index.py"

README_TEMPLATE = """# 분석 색인 시험

<!-- ANALYSIS_INDEX_COUNTS_BEGIN -->
<!-- ANALYSIS_INDEX_COUNTS_END -->

<!-- ANALYSIS_INDEX_TABLE_BEGIN -->
<!-- ANALYSIS_INDEX_TABLE_END -->
"""


def _run(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - 고정 인자 목록으로 시험 대상 스크립트를 호출합니다
        [sys.executable, str(SCRIPT), *args, "--root", str(root)],
        capture_output=True,
        text=True,
        cwd=str(root),
        timeout=60,
    )


def _make_repo(tmp_path: Path, names: tuple[str, ...] = ("a.md", "README.md")) -> Path:
    docs = tmp_path / "docs" / "analysis"
    docs.mkdir(parents=True)
    for name in names:
        (docs / name).write_text(f"# {name}\n\n> **작성일**: 2026-01-02\n", encoding="utf-8")
    (docs / "README.md").write_text(README_TEMPLATE, encoding="utf-8")
    return tmp_path


def _ledger(root: Path) -> dict[str, dict[str, str]]:
    data = yaml.safe_load((root / "docs" / "analysis" / "index.yaml").read_text(encoding="utf-8"))
    return {item["path"]: item for item in data["documents"]}


def _write_ledger(root: Path, documents: list[dict[str, str]]) -> None:
    path = root / "docs" / "analysis" / "index.yaml"
    path.write_text(
        yaml.safe_dump(
            {"schema": "analysis-index-v1", "documents": documents},
            allow_unicode=True,
            sort_keys=False,
        ),
        encoding="utf-8",
    )


def test_build_adds_new_documents_and_preserves_status(tmp_path: Path):
    root = _make_repo(tmp_path)
    assert _run(root, "build").returncode == 0

    documents = list(_ledger(root).values())
    for item in documents:
        if item["path"].endswith("a.md"):
            item["status"] = "superseded"
            item["superseded_by"] = "docs/analysis/README.md"
            item["note"] = "시험용 근거"
    _write_ledger(root, documents)
    (root / "docs" / "analysis" / "b.md").write_text("# b\n", encoding="utf-8")

    assert _run(root, "build").returncode == 0
    ledger = _ledger(root)
    assert len(ledger) == 3
    assert ledger["docs/analysis/a.md"]["status"] == "superseded"
    assert ledger["docs/analysis/a.md"]["superseded_by"] == "docs/analysis/README.md"
    assert ledger["docs/analysis/b.md"]["status"] == "active"

    (root / "docs" / "analysis" / "b.md").unlink()
    assert _run(root, "build").returncode == 0
    assert set(_ledger(root)) == {"docs/analysis/a.md", "docs/analysis/README.md"}


def test_check_detects_document_missing_from_ledger(tmp_path: Path):
    root = _make_repo(tmp_path)
    assert _run(root, "build").returncode == 0
    (root / "docs" / "analysis" / "new_doc.md").write_text("# new\n", encoding="utf-8")

    result = _run(root, "check")
    assert result.returncode == 1
    assert "원장에 없는 문서" in (result.stdout + result.stderr)


def test_check_detects_invalid_status(tmp_path: Path):
    root = _make_repo(tmp_path)
    assert _run(root, "build").returncode == 0
    documents = list(_ledger(root).values())
    documents[0]["status"] = "done"
    _write_ledger(root, documents)

    result = _run(root, "check")
    assert result.returncode == 1
    assert "잘못된 status" in (result.stdout + result.stderr)


def test_check_detects_missing_superseded_target(tmp_path: Path):
    root = _make_repo(tmp_path)
    assert _run(root, "build").returncode == 0
    documents = list(_ledger(root).values())
    for item in documents:
        if item["path"].endswith("a.md"):
            item["status"] = "superseded"
            item["superseded_by"] = "docs/analysis/does_not_exist.md"
    _write_ledger(root, documents)

    result = _run(root, "check")
    assert result.returncode == 1
    assert "superseded_by 대상이 없습니다" in (result.stdout + result.stderr)


def test_render_is_deterministic_and_counts_from_ledger(tmp_path: Path):
    root = _make_repo(tmp_path, names=("a.md", "b.md", "README.md"))
    assert _run(root, "build").returncode == 0
    assert _run(root, "render").returncode == 0
    readme = root / "docs" / "analysis" / "README.md"
    first = readme.read_text(encoding="utf-8")
    assert "마크다운 3건" in first
    assert first.count("| [`") == 3

    ledger_path = root / "docs" / "analysis" / "index.yaml"
    data = yaml.safe_load(ledger_path.read_text(encoding="utf-8"))
    data["documents"] = list(reversed(data["documents"]))
    ledger_path.write_text(
        yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )
    assert _run(root, "render").returncode == 0
    assert readme.read_text(encoding="utf-8") == first


def test_validate_agent_rules_registers_ledger_check(tmp_path: Path):
    from scripts.validate_agent_rules import check_analysis_index_ledger, get_all_checks

    result = check_analysis_index_ledger(tmp_path)
    assert result.name == "분석 문서 상태 원장 정합성"
    assert result.ok is False
    source = get_all_checks.__code__.co_names
    assert "check_analysis_index_ledger" in source
