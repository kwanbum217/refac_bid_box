"""일괄 병합 이분 탐색이 같은 브랜치 조합을 다시 시험하지 않는지 확인합니다."""

from __future__ import annotations

import itertools
import subprocess
from pathlib import Path
from typing import Any

import pytest

from scripts import orca_merge_chain as chain

CALL_LIMIT = 40


def _run_plan(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    branches: list[str],
    failing: set[frozenset[str]],
) -> tuple[dict[str, Any] | None, list[dict[str, Any]], list[tuple[str, ...]]]:
    calls: list[tuple[str, ...]] = []

    def simulate(repo, base, base_head, base_tree, base_ts, infos):
        names = [info["branch"] for info in infos]
        return {
            "tmp_root": tmp_path,
            "steps": [
                {"branch": name, "merge_head": f"head-{name}", "tree": f"tree-{name}"}
                for name in names
            ],
            "conflicts": [],
            "final_tree": "+".join(names),
        }

    def gate(repo, attempt, plan_evidence):
        names = tuple(plan_evidence["branches"])
        calls.append(names)
        assert len(calls) <= CALL_LIMIT, f"전량 시험이 끝없이 반복됩니다: {calls[-6:]}"
        code = 1 if frozenset(names) in failing else 0
        return subprocess.CompletedProcess([], code, "", ""), tmp_path / "missing.json"

    monkeypatch.setattr(chain, "_simulate_batch_attempt", simulate)
    monkeypatch.setattr(chain, "_run_batch_full_suite_gate", gate)
    monkeypatch.setattr(chain, "_cleanup_batch_attempt", lambda repo, attempt: None)
    plan, dropped, _ = chain._attempt_batch_plan(
        tmp_path,
        "main",
        "base-head",
        "base-tree",
        0,
        {name: {"branch": name} for name in branches},
        branches,
        {"timings": {"premerge": 0.0}},
    )
    return plan, dropped, calls


def test_interaction_failure_of_two_branches_ends(monkeypatch, tmp_path):
    plan, dropped, calls = _run_plan(monkeypatch, tmp_path, ["a", "b"], {frozenset("ab")})

    assert plan is None
    assert calls == [("a", "b"), ("a",), ("b",)]
    assert {(item["branch"], item["reason"]) for item in dropped} == {
        ("a", "batch_full_suite_interaction"),
        ("b", "batch_full_suite_interaction"),
    }


@pytest.mark.parametrize("size", [2, 3])
def test_no_combination_is_tested_twice(monkeypatch, tmp_path, size):
    branches = list("abc")[:size]
    subsets = [
        frozenset(combo)
        for length in range(1, size + 1)
        for combo in itertools.combinations(branches, length)
    ]
    for mask in range(2 ** len(subsets)):
        failing = {subset for index, subset in enumerate(subsets) if mask >> index & 1}

        plan, _, calls = _run_plan(monkeypatch, tmp_path, branches, failing)

        assert len(calls) == len(set(calls)), (failing, calls)
        if plan is not None:
            assert frozenset(plan["evidence_plan"]["branches"]) not in failing
