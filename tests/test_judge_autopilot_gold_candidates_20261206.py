from __future__ import annotations

import json
from pathlib import Path


def _gold_record(key: str, code: str, quotes: list[str]) -> dict:
    return {
        "code": code,
        "domain": "method_reclass",
        "invalidated": False,
        "key": key,
        "quotes": quotes,
        "rule_version_at_creation": "r14-20261204",
        "voters": ["a", "b", "c"],
    }


GOLD_RECORDS = [
    _gold_record(
        "n-1",
        "not_qualification",
        [
            "별도의 이행능력 평가는 실시하지 않습니다",
            "가. 별도의 이행능력 평가는 실시하지 않습니다",
        ],
    ),
    _gold_record("n-2", "not_qualification", ["별도의 이행능력 평가는 실시하지 않습니다"]),
    _gold_record("n-3", "qualification", ["조달청 일반용역 적격심사"]),
    _gold_record("n-4", "qualification", ["최저가 2회 견적"]),
    _gold_record("n-5", "not_qualification", ["최저가 3회 견적"]),
]


def test_gold_rule_candidates_group_shortest_quotes_with_one_conclusion() -> None:
    from src.app.services.judge.llm_review import gold_rule_candidates

    candidates = gold_rule_candidates(GOLD_RECORDS, domain="method_reclass")

    assert [item["normalized_phrase"] for item in candidates] == [
        "별도의이행능력평가는실시하지않습니다"
    ]
    assert candidates[0]["conclusion"] == "not_qualification"
    assert candidates[0]["notice_keys"] == ["n-1", "n-2"]
    assert candidates[0]["source"] == "gold"


def test_gold_rule_candidates_respect_key_filter_and_invalidation() -> None:
    from src.app.services.judge.llm_review import gold_rule_candidates

    invalidated = dict(GOLD_RECORDS[1], invalidated=True)
    records = [GOLD_RECORDS[0], invalidated]

    assert gold_rule_candidates(records, domain="method_reclass") == []
    assert gold_rule_candidates(GOLD_RECORDS, domain="method_reclass", keys={"n-1"}) == []


def test_candidates_stage_uses_gold_quotes_when_llm_candidates_lack_gold(tmp_path: Path) -> None:
    from scripts.judge_autopilot import NoWorkError
    from tests.test_judge_autopilot_20261205 import _autopilot

    autopilot = _autopilot(tmp_path)
    llm_candidates = [
        {
            "normalized_phrase": "개찰장소",
            "conclusion": "qualification",
            "count": 5,
            "notice_keys": ["x-1", "x-2"],
        }
    ]
    cases = [
        {"key": key, "expected": code, "actual": "undetermined"}
        for key, code in (("n-1", "not_qualification"), ("n-2", "not_qualification"))
    ]
    for name, payload in (("candidates", llm_candidates), ("gold_results", {"cases": cases})):
        path = autopilot.paths[name]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    store = autopilot.paths["gold_store"] / "auto_method_reclass.jsonl"
    store.parent.mkdir(parents=True, exist_ok=True)
    store.write_text(
        "".join(json.dumps(record, ensure_ascii=False) + "\n" for record in GOLD_RECORDS),
        encoding="utf-8",
    )

    try:
        autopilot._stage_candidates()
    except NoWorkError:
        selected: list = []
    else:
        selected = autopilot.context["selected_candidates"]

    assert [item["normalized_phrase"] for item in selected] == [
        "별도의이행능력평가는실시하지않습니다"
    ]
    assert autopilot.context["candidate_sources"] == {"gold": 1, "llm": 1}
