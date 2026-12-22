"""Orca 섹션 협업 스킬 크기 상한과 복제본 일치 검증 (2026-12-22)."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import validate_agent_rules as rules

SKILL_CHAR_BUDGET = 20000
SKILL_PARTS = (".agents", "skills", "orca-section-coordination", "SKILL.md")


def _skill_path(root: Path) -> Path:
    return root.joinpath(*SKILL_PARTS)


def _write_prereqs(tmp_path: Path) -> None:
    (tmp_path / "AGENTS.md").write_text("# agents\n", encoding="utf-8")
    context = tmp_path / "docs" / "context"
    context.mkdir(parents=True, exist_ok=True)
    (context / "CURRENT_STATE.md").write_text("# state\n", encoding="utf-8")


def test_repo_orca_skill_within_char_budget():
    text = rules.read_text(_skill_path(ROOT))
    assert len(text) <= SKILL_CHAR_BUDGET


def test_skill_mirrors_match_and_within_budget():
    copies = [
        ROOT / ".agents" / "skills" / "orca-section-coordination" / "SKILL.md",
        ROOT / ".claude" / "skills" / "orca-section-coordination" / "SKILL.md",
        ROOT / ".opencode" / "skills" / "orca-section-coordination" / "SKILL.md",
    ]
    texts = [rules.read_text(path) for path in copies]
    assert len(set(texts)) == 1
    assert all(len(text) <= SKILL_CHAR_BUDGET for text in texts)


def test_context_budgets_fails_when_skill_over(tmp_path: Path):
    _write_prereqs(tmp_path)
    skill = _skill_path(tmp_path)
    skill.parent.mkdir(parents=True, exist_ok=True)
    skill.write_text("가" * (SKILL_CHAR_BUDGET + 1), encoding="utf-8")

    result = rules.check_context_budgets(tmp_path)

    assert not result.ok
    assert "SKILL.md" in result.detail


def test_context_budgets_passes_when_skill_within(tmp_path: Path):
    _write_prereqs(tmp_path)
    skill = _skill_path(tmp_path)
    skill.parent.mkdir(parents=True, exist_ok=True)
    skill.write_text("가" * SKILL_CHAR_BUDGET, encoding="utf-8")

    result = rules.check_context_budgets(tmp_path)

    assert result.ok
    assert "SKILL.md" in result.detail
